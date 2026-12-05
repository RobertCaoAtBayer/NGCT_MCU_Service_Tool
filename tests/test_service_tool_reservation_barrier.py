import os
import queue
import runpy
import sqlite3
import subprocess
import sys
import threading
import time
import unittest
import uuid
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pycli import CommonEnums, McuResponseMsg, Result
from service_tool.app import ServiceToolApp
from service_tool.digest_worker import DigestWorker
from service_tool.hardware_info import BoardDefaults, HardwareOperations, HardwareValues, SharedRegister
from service_tool.hardware_info_tab import HardwareInfoTab
from service_tool_test_support import (
    join_worker, modal_guard, provision_recovered_test_journal,
    require_workers_stopped, stop_workers, wait_worker_event, worker_scope,
)


def setUpModule():
    global _modal_guard
    _modal_guard = modal_guard()
    _modal_guard.start()


def tearDownModule():
    _modal_guard.stop()


def response(result=Result.RESULT_OK, data=None):
    return SimpleNamespace(result=result, data=data)


class _AcknowledgedOperations(HardwareOperations):
    def auto(self, *args, **kwargs):
        return super().auto(*args, **kwargs, external_tools_acknowledged=True)

    def update(self, *args, **kwargs):
        result = super().update(*args, **kwargs, external_tools_acknowledged=True)
        if result.confirmation is not None:
            return super().update(*args, **kwargs, external_tools_acknowledged=True, consent=result.confirmation)
        return result


class RegisterTest(unittest.TestCase):
    def setUp(self):
        self.path = "service_reservation_" + uuid.uuid4().hex + ".db"
        with open(self.path, "x", encoding="utf-8"):
            pass
        self.addCleanup(self.cleanup_database)
        self.register = SharedRegister(db_path=self.path)
        self.register.prepare()
        self.ops = _AcknowledgedOperations(self.register)
        self.board = BoardDefaults("MCU", "A", "N/A", 0, CommonEnums.HardwareType.HARDWARE_TYPE_MCU)
        self.values = HardwareValues("", "A", "N/A", "7")
        repo_root = Path(__file__).resolve().parents[1]
        ngct = repo_root.parent
        reference_candidates = (
            # Sibling MCU checkout next to this repo
            ngct / "BRD_GxP_NGCT_MCU" / "python_scripts" / "gui" / "serial_allocator.py",
            # ActargoS firmware nest (common local layout)
            ngct / "ActargoS" / "BRD_GxP_NGCT_MCU" / "python_scripts" / "gui" / "serial_allocator.py",
        )
        reference = next((path for path in reference_candidates if path.exists()), None)
        if reference is None:
            self.skipTest("firmware reference allocator is unavailable")
        self.reference = runpy.run_path(str(reference))["SerialAllocator"](self.path)

    def cleanup_database(self):
        for suffix in ("", "-journal", "-wal", "-shm", ".service-tool.guard.db",
                       ".service-tool.guard.db-journal"):
            if os.path.exists(self.path + suffix):
                os.remove(self.path + suffix)

    def row(self, serial):
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute(
                "SELECT board_type, source, firmware_behavior, write_status, write_reservation "
                "FROM issued_serial WHERE \"ManufacturingSN\" = ?", (serial,)
            ).fetchone()

    @staticmethod
    def controller(set_callback):
        class Controller:
            def send_get_hardware_info(self, command):
                return response(data=McuResponseMsg.GET_HARDWARE_INFO_Response())

            def send_set_hardware_info(self, command):
                return set_callback(command)
        return Controller()

    def test_manual_is_committed_before_set_and_reference_skips_it(self):
        def write(command):
            board, source, behavior, status, token = self.row(command.serial)
            self.assertEqual((board, source, behavior, status), ("MCU", "manual", None, "uncertain"))
            self.assertTrue(token)
            return response(data=McuResponseMsg.SET_HARDWARE_INFO_Response())

        result = self.ops.update(self.controller(write), self.board, HardwareValues("N/A000001", "A", "", "7"))
        self.assertEqual(result.status, "assigned")
        self.assertEqual(self.row("N/A000001"), ("MCU", "manual", 7, "confirmed", None))

    def test_auto_reservation_is_committed_before_set(self):
        def write(command):
            self.assertEqual(command.serial, "")
            self.assertEqual(command.manufacture_serial, "N/A000001")
            self.assertEqual(command.firmware_behavior_id, self.board.firmware_behavior_id)
            self.assertEqual(self.row("N/A000001")[:4], ("MCU", "auto", None, "uncertain"))
            return response(data=McuResponseMsg.SET_HARDWARE_INFO_Response())
        result = self.ops.auto(self.controller(write), self.board, self.values)
        self.assertEqual(result.status, "assigned")
        self.assertEqual(result.allocated_serial, "N/A000001")
        self.assertEqual(self.row("N/A000001"), ("MCU", "auto", 0, "confirmed", None))

    def test_process_interruption_during_set_leaves_durable_reservation(self):
        code = """
import os, sys
from types import SimpleNamespace
from pycli import CommonEnums, McuResponseMsg, Result
from service_tool.hardware_info import BoardDefaults, HardwareOperations, HardwareValues, SharedRegister
class Controller:
    def send_get_hardware_info(self, cmd):
        return SimpleNamespace(result=Result.RESULT_OK, data=McuResponseMsg.GET_HARDWARE_INFO_Response())
    def send_set_hardware_info(self, cmd):
        os._exit(47)
board = BoardDefaults("MCU", "A", "N/A", 0, CommonEnums.HardwareType.HARDWARE_TYPE_MCU)
HardwareOperations(SharedRegister(db_path=sys.argv[1])).auto(
    Controller(), board, HardwareValues("", "A", "", "1"), external_tools_acknowledged=True)
os._exit(48)
"""
        scripts = Path(__file__).resolve().parents[1]
        env = os.environ.copy()
        env["PYTHONPATH"] = os.pathsep.join(
            (str(scripts), str(scripts / "service_tool"), env.get("PYTHONPATH", ""))
        )
        child = subprocess.run([sys.executable, "-B", "-c", code, self.path], env=env, timeout=20, check=False)
        self.assertEqual(child.returncode, 47)
        reopened = SharedRegister(db_path=self.path)
        reopened.prepare()
        self.assertEqual(reopened.snapshot_metadata("MCU", "N/A000001"), (None, "uncertain"))
        self.assertTrue(self.row("N/A000001")[4])

    def test_cancel_after_reservation_keeps_serial_and_does_not_send(self):
        calls = 0
        def active():
            nonlocal calls
            calls += 1
            return calls < 3
        cli = self.controller(lambda _cmd: self.fail("SET must not be sent"))
        result = self.ops.auto(cli, self.board, self.values, active)
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.allocated_serial, "N/A000001")
        self.assertEqual(result.values.serial, "")
        self.assertEqual(result.values.manufacture_serial, "N/A000001")
        self.assertIn("remains reserved with uncertain status", result.detail)
        self.assertEqual(self.row("N/A000001")[:4], ("MCU", "auto", None, "uncertain"))

    def test_existing_manual_failure_retains_last_behavior_and_can_be_confirmed(self):
        self.register.record("MCU", "MC000010")
        self.register.update_behavior("MCU", "MC000010", 12, None, None)
        def failed(command):
            self.assertEqual(self.row(command.serial)[2:4], (12, "uncertain"))
            return response(Result.RESULT_FAIL, None)
        values = HardwareValues("MC000010", "A", "", "20")
        result = self.ops.update(self.controller(failed), self.board, values)
        self.assertFalse(result.quarantine_session)
        self.assertIn("may have been written", result.detail)
        self.assertEqual(self.row(values.serial)[2:4], (12, "uncertain"))
        result = self.ops.update(
            self.controller(lambda _cmd: response(data=McuResponseMsg.SET_HARDWARE_INFO_Response())),
            self.board, values,
        )
        self.assertEqual(result.status, "assigned")
        self.assertEqual(self.row(values.serial)[2:], (20, "confirmed", None))

    def test_confirmation_does_not_clear_newer_uncertain_reservation(self):
        def concurrent(command):
            original = self.row(command.serial)[4]
            self.register.record_uncertain("MCU", command.serial)
            self.assertNotEqual(original, self.row(command.serial)[4])
            return response(data=McuResponseMsg.SET_HARDWARE_INFO_Response())
        result = self.ops.update(self.controller(concurrent), self.board, HardwareValues("N/A000001", "A", "", "7"))
        self.assertEqual(result.status, "failed")
        self.assertTrue(result.quarantine_session)
        self.assertIn("concurrently", result.detail)
        self.assertEqual(self.row("N/A000001")[2:4], (None, "uncertain"))

    def test_failed_reservation_commit_never_sends_set(self):
        for action in ("auto", "update"):
            with self.subTest(action=action):
                connection = self.register.allocator._connect()
                class FailCommit:
                    def execute(self, statement, *args):
                        if statement == "COMMIT":
                            raise sqlite3.OperationalError("injected commit failure")
                        return connection.execute(statement, *args)
                    def close(self):
                        connection.close()
                    def __getattr__(self, name):
                        return getattr(connection, name)
                cli = self.controller(lambda _cmd: self.fail("SET must not be sent"))
                with patch.object(self.register.allocator, "_connect", return_value=FailCommit()):
                    result = (self.ops.auto(cli, self.board, self.values) if action == "auto" else
                              self.ops.update(cli, self.board, HardwareValues("N/A000001", "A", "", "7")))
                self.assertEqual(result.status, "failed")
                self.assertIn("SET was not sent", result.detail)
                self.assertIn("could not be confirmed", result.detail)
                self.assertTrue(result.halt_batch)
                self.assertIsNone(self.row("N/A000001"))

    def test_commit_acknowledgement_lost_may_leave_reservation_but_never_sends(self):
        for action, serial in (("auto", "N/A000001"), ("update", "N/A000003")):
            with self.subTest(action=action):
                connection = self.register.allocator._connect()
                class LostCommitAck:
                    def execute(self, statement, *args):
                        result = connection.execute(statement, *args)
                        if statement == "COMMIT":
                            raise sqlite3.OperationalError("injected lost commit acknowledgement")
                        return result
                    def close(self):
                        connection.close()
                    def __getattr__(self, name):
                        return getattr(connection, name)
                cli = self.controller(lambda _cmd: self.fail("SET must not be sent"))
                with patch.object(self.register.allocator, "_connect", return_value=LostCommitAck()):
                    result = (self.ops.auto(cli, self.board, self.values) if action == "auto" else
                              self.ops.update(cli, self.board, HardwareValues(serial, "A", "", "7")))
                self.assertIn("SET was not sent", result.detail)
                self.assertIn("could not be confirmed", result.detail)
                self.assertEqual(self.row(serial)[2:4], (None, "uncertain"))

    def test_uncertain_confirmation_requires_reservation_token(self):
        self.register.record_uncertain("MCU", "N/A000001")
        with self.assertRaisesRegex(ValueError, "reservation token"):
            self.register.update_behavior("MCU", "N/A000001", 7, None, "uncertain")
        self.assertEqual(self.row("N/A000001")[2:4], (None, "uncertain"))

    def test_cross_board_conflict_does_not_send_set(self):
        self.register.record("FLUSH_AD", "SHARED")
        cli = self.controller(lambda _cmd: self.fail("SET must not be sent"))
        result = self.ops.update(cli, self.board, HardwareValues("SHARED", "A", "", "7"))
        self.assertEqual(result.status, "failed")
        self.assertIn("already registered", result.detail)
        self.assertEqual(self.row("SHARED")[:4], ("FLUSH_AD", "manual", None, None))

    def start_blocked_auto(self):
        code = """
import os, sys
from types import SimpleNamespace
from pycli import CommonEnums, McuResponseMsg, Result
from service_tool.hardware_info import BoardDefaults, HardwareOperations, HardwareValues, SharedRegister
def barrier(stage):
    print(stage, flush=True)
    if sys.stdin.readline().strip() != "continue":
        os._exit(47)
register = SharedRegister(db_path=sys.argv[1])
confirm = register.update_behavior
def update_behavior(*args, **kwargs):
    barrier("before-confirm")
    return confirm(*args, **kwargs)
register.update_behavior = update_behavior
class Controller:
    def send_get_hardware_info(self, cmd):
        return SimpleNamespace(result=Result.RESULT_OK, data=McuResponseMsg.GET_HARDWARE_INFO_Response())
    def send_set_hardware_info(self, cmd):
        barrier("in-set")
        return SimpleNamespace(result=Result.RESULT_OK, data=McuResponseMsg.SET_HARDWARE_INFO_Response())
calls = 0
def active():
    global calls
    calls += 1
    if calls == 3:
        barrier("before-set")
    return True
board = BoardDefaults("MCU", "A", "N/A", 0, CommonEnums.HardwareType.HARDWARE_TYPE_MCU)
result = HardwareOperations(register).auto(
    Controller(), board, HardwareValues("", "A", "", "7"), active, external_tools_acknowledged=True)
print("result:" + result.status, flush=True)
"""
        scripts = Path(__file__).resolve().parents[1]
        env = os.environ.copy()
        env["PYTHONPATH"] = os.pathsep.join(
            (str(scripts), str(scripts / "service_tool"), env.get("PYTHONPATH", ""))
        )
        child = subprocess.Popen([sys.executable, "-B", "-u", "-c", code, self.path],
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                 text=True, env=env)
        lines = queue.Queue()
        def read_lines():
            for line in child.stdout:
                lines.put(line.strip())
        reader = threading.Thread(target=read_lines, daemon=True)
        reader.start()
        def cleanup():
            if child.poll() is None:
                try:
                    child.stdin.write("crash\n")
                    child.stdin.flush()
                except (BrokenPipeError, OSError):
                    pass
                child.wait(timeout=10)
            child.stdin.close()
            reader.join(timeout=5)
            child.stdout.close()
        self.addCleanup(cleanup)
        return child, lines

    def expect_stage(self, lines, stage):
        try:
            actual = lines.get(timeout=10)
        except queue.Empty:
            self.fail(f"child did not reach {stage}")
        self.assertEqual(actual, stage)

    @staticmethod
    def resume(child, command="continue"):
        child.stdin.write(command + "\n")
        child.stdin.flush()

    def assert_contender_is_blocked(self):
        calls = []
        class Contender:
            def send_get_hardware_info(self, cmd):
                calls.append("GET")
                return response(data=McuResponseMsg.GET_HARDWARE_INFO_Response())
            def send_set_hardware_info(self, cmd):
                calls.append("SET")
                return response(data=McuResponseMsg.SET_HARDWARE_INFO_Response())
        other = _AcknowledgedOperations(SharedRegister(db_path=os.path.abspath(self.path)))
        previous = self.row("N/A000001")
        started = time.monotonic()
        for action in ("read", "auto", "update"):
            if action == "read":
                result = other.read(Contender(), self.board)
            elif action == "auto":
                result = other.auto(Contender(), self.board, self.values)
            else:
                result = other.update(Contender(), self.board, HardwareValues("N/A000001", "A", "", "9"))
            self.assertEqual(result.status, "failed")
            self.assertTrue(result.halt_batch)
            self.assertIn("Another Service Tool", result.detail)
            self.assertIn("no command was sent", result.detail)
        self.assertLess(time.monotonic() - started, 2)
        self.assertEqual(calls, [])
        self.assertEqual(self.row("N/A000001"), previous)

    def test_cross_process_guard_spans_reservation_set_and_confirmation(self):
        child, lines = self.start_blocked_auto()
        for stage in ("before-set", "in-set", "before-confirm"):
            self.expect_stage(lines, stage)
            self.assertEqual(self.row("N/A000001")[2:4], (None, "uncertain"))
            self.assert_contender_is_blocked()
            self.resume(child)
        self.expect_stage(lines, "result:assigned")
        self.assertEqual(child.wait(timeout=10), 0)
        self.assertEqual(self.row("N/A000001")[2:4], (0, "confirmed"))

    def test_guard_releases_on_process_crash_before_set_and_allows_reconciliation(self):
        child, lines = self.start_blocked_auto()
        self.expect_stage(lines, "before-set")
        self.assert_contender_is_blocked()
        self.resume(child, "crash")
        self.assertEqual(child.wait(timeout=10), 47)
        self.assertEqual(self.row("N/A000001")[2:4], (None, "uncertain"))
        result = self.ops.update(
            self.controller(lambda _cmd: response(data=McuResponseMsg.SET_HARDWARE_INFO_Response())),
            self.board, HardwareValues("N/A000001", "A", "", "9"),
        )
        self.assertEqual(result.status, "assigned")
        self.assertEqual(self.row("N/A000001")[2:4], (9, "confirmed"))

    def test_guard_releases_on_process_crash_during_set(self):
        child, lines = self.start_blocked_auto()
        self.expect_stage(lines, "before-set")
        self.resume(child)
        self.expect_stage(lines, "in-set")
        self.assert_contender_is_blocked()
        self.resume(child, "crash")
        self.assertEqual(child.wait(timeout=10), 47)
        self.assertEqual(self.row("N/A000001")[2:4], (None, "uncertain"))
        result = self.ops.update(
            self.controller(lambda _cmd: response(data=McuResponseMsg.SET_HARDWARE_INFO_Response())),
            self.board, HardwareValues("N/A000001", "A", "", "9"),
        )
        self.assertEqual(result.status, "assigned")

    def test_guard_open_failure_sends_no_command(self):
        cli = self.controller(lambda _cmd: self.fail("SET must not be sent"))
        with patch("service_tool.hardware_info.sqlite3.connect", side_effect=sqlite3.OperationalError("denied")):
            result = self.ops.update(cli, self.board, HardwareValues("N/A000001", "A", "", "7"))
        self.assertEqual(result.status, "failed")
        self.assertIn("no command was sent", result.detail)
        self.assertIn("Cannot lock", result.detail)
        self.assertTrue(result.halt_batch)
        self.assertIsNone(self.row("N/A000001"))

    def test_in_memory_and_uri_register_paths_are_rejected_without_opening_a_file(self):
        for path in (":memory:", "file:shared?mode=memory&cache=shared"):
            with self.subTest(path=path):
                ops = _AcknowledgedOperations(SharedRegister(db_path=path))
                cli = self.controller(lambda _cmd: self.fail("SET must not be sent"))
                with patch("service_tool.hardware_info.sqlite3.connect") as connect:
                    result = ops.update(cli, self.board, HardwareValues("N/A000001", "A", "", "7"))
                connect.assert_not_called()
                self.assertIn("filesystem database path", result.detail)
                self.assertIn("no command was sent", result.detail)

    def test_multiple_hard_links_are_rejected_before_any_command(self):
        alias = self.path + ".hardlink"
        try:
            os.link(self.path, alias)
        except OSError as exc:
            self.skipTest(f"hard links unavailable: {exc}")
        self.addCleanup(lambda: os.remove(alias) if os.path.exists(alias) else None)
        cli = self.controller(lambda _cmd: self.fail("SET must not be sent"))
        result = self.ops.update(cli, self.board, HardwareValues("N/A000001", "A", "", "7"))
        self.assertIn("multiple hard links", result.detail)
        self.assertIn("no command was sent", result.detail)
        self.assertIsNone(self.row("N/A000001"))


class _TestWorker(DigestWorker):
    def connect(self, stream_type, host, port, debug_port=None):
        return super().connect(stream_type, host, port or "COM2", debug_port)


class HandshakeTest(unittest.TestCase):
    def setUp(self):
        self.path = "service_handshake_" + uuid.uuid4().hex + ".db"
        self.paths = [self.path]
        self.workers = []
        self.addCleanup(self.cleanup_paths)
        self.addCleanup(self.stop_worker)
        # Keep the digest loop alive: real DigestLogger.write requires a protobuf DESCRIPTOR.
        digest_logger = patch("service_tool.digest_worker.DigestLogger")
        fake_logger = digest_logger.start()
        self.addCleanup(digest_logger.stop)
        fake_logger.return_value.write = lambda *_args, **_kwargs: None
        fake_logger.return_value.close = lambda *_args, **_kwargs: None
        provision_recovered_test_journal(self.path)
        provision_recovered_test_journal(self.path + ".shared")
        self.worker = _TestWorker(".", handshake_path=self.path)
        self.workers.append(self.worker)
        self.worker._start_debug_stream = lambda *args: None
        self.worker._stop_debug_stream = lambda: None

    def cleanup_paths(self):
        require_workers_stopped(self.workers)
        for path in self.paths:
            self.cleanup_path(path)

    @staticmethod
    def cleanup_path(path):
        for base in (path, path + ".shared"):
            for suffix in ("", ".lock.sqlite3", "-journal", ".lock.sqlite3-journal"):
                if os.path.exists(base + suffix):
                    os.remove(base + suffix)

    def stop_worker(self):
        stop_workers(self.workers)

    def wait_for(self, predicate):
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if predicate():
                return
            time.sleep(0.01)
        self.fail("worker did not reach expected state")

    def events(self):
        result = []
        while not self.worker.ui_queue.empty():
            result.append(self.worker.ui_queue.get_nowait())
        return result

    def controller(self, handshake, seen):
        class Controller:
            def __init__(self, *args):
                pass
            def send_set_service_mode(self, command):
                seen.append("handshake")
                return handshake(command)
            def update_digest(self, **kwargs):
                seen.append("digest")
                return object()
            def get_output_full_path(self, name):
                return name
        return Controller

    def stream(self):
        return SimpleNamespace(close=lambda: None)

    def test_typed_success_enables_usb_hardware(self):
        seen = []
        cli = self.controller(lambda cmd: response(data=McuResponseMsg.SET_SERVICE_MODE_Response()), seen)
        with patch("service_tool.digest_worker._open_stream", return_value=self.stream()), \
             patch("service_tool.digest_worker.BinaryMotorController", cli), worker_scope(self.worker):
            self.worker.connect("usb", "", None)
            session = self.worker.session
            self.wait_for(lambda: self.worker.hardware_session_active(session))
            self.assertTrue(self.worker.service_mode_verified)
            self.assertTrue(self.worker.enqueue_hardware(session, lambda _cli: "ok"))
            self.wait_for(lambda: any(item[0] == "hardware_result" for item in list(self.worker.ui_queue.queue)))

    def test_invalid_command_enables_hardware_only_as_boundary(self):
        seen = []
        cli = self.controller(
            lambda cmd: response(Result.RESULT_INVALID_COMMAND, McuResponseMsg.SET_SERVICE_MODE_Response()), seen
        )
        with patch("service_tool.digest_worker._open_stream", return_value=self.stream()), \
             patch("service_tool.digest_worker.BinaryMotorController", cli), worker_scope(self.worker):
            self.worker.connect("usb", "", None)
            session = self.worker.session
            self.wait_for(lambda: self.worker.hardware_session_active(session))
            self.assertFalse(self.worker.service_mode_verified)
            self.assertTrue(self.worker.enqueue_hardware(session, lambda _cli: "ok"))
            self.wait_for(lambda: any(item[0] == "status" for item in list(self.worker.ui_queue.queue)))
            events = self.events()
            status = next(item[2] for item in events if item[0] == "status")
            self.assertIn("Service mode unavailable", status)
            self.assertIn("RESULT_INVALID_COMMAND", status)
            self.assertIn("synchronization boundary only", status)
            self.assertNotIn("Service mode verified", status)
            self.assertFalse(any(item[0] == "hardware_handshake_uncertain" for item in events))
            with self.worker._handshake_journal.locked():
                self.assertIsNone(self.worker._handshake_journal.pending()[0])

    def test_other_typed_rejections_enable_hardware_as_boundary_only(self):
        # Any typed SET_SERVICE_MODE reply is a sync boundary; only RESULT_OK verifies service mode.
        for result in (Result.RESULT_INVALID_STATE, Result.RESULT_FAIL):
            with self.subTest(result=Result.Name(result)):
                path = "service_handshake_" + uuid.uuid4().hex + ".db"
                self.paths.append(path)
                provision_recovered_test_journal(path)
                provision_recovered_test_journal(path + ".shared")
                worker = _TestWorker(".", handshake_path=path)
                self.workers.append(worker)
                worker._start_debug_stream = lambda *args: None
                worker._stop_debug_stream = lambda: None
                seen = []
                cli = self.controller(
                    lambda cmd, rejected=result: response(rejected, McuResponseMsg.SET_SERVICE_MODE_Response()),
                    seen,
                )
                with patch("service_tool.digest_worker._open_stream", return_value=self.stream()), \
                     patch("service_tool.digest_worker.BinaryMotorController", cli), worker_scope(worker):
                    worker.connect("usb", "", None)
                    session = worker.session
                    self.wait_for(lambda: worker.hardware_session_active(session))
                    self.assertFalse(worker.service_mode_verified)
                    self.assertTrue(worker.enqueue_hardware(session, lambda _cli: "ok"))
                    self.wait_for(lambda: any(item[0] == "status" for item in list(worker.ui_queue.queue)))
                    events = []
                    while not worker.ui_queue.empty():
                        events.append(worker.ui_queue.get_nowait())
                    status = next(item[2] for item in events if item[0] == "status")
                    self.assertIn("Service mode unavailable", status)
                    self.assertIn(Result.Name(result), status)
                    self.assertIn("synchronization boundary only", status)
                    self.assertNotIn("Service mode verified", status)
                    self.assertFalse(any(item[0] == "hardware_handshake_uncertain" for item in events))
                    self.assertEqual(seen[0], "handshake")
                    with worker._handshake_journal.locked():
                        self.assertIsNone(worker._handshake_journal.pending()[0])

    def test_ambiguous_handshake_blocks_commands_and_future_late_success(self):
        for bad in (response(Result.RESULT_FAIL, None),
                    response(Result.RESULT_OK, McuResponseMsg.GET_HARDWARE_INFO_Response()),
                    response(Result.RESULT_INVALID_COMMAND, None),
                    response(Result.RESULT_INVALID_COMMAND, McuResponseMsg.GET_HARDWARE_INFO_Response()),
                    response(False, McuResponseMsg.SET_SERVICE_MODE_Response())):
            with self.subTest(bad=bad):
                path = "service_handshake_" + uuid.uuid4().hex + ".db"
                self.paths.append(path)
                provision_recovered_test_journal(path)
                provision_recovered_test_journal(path + ".shared")
                worker = _TestWorker(".", handshake_path=path)
                self.workers.append(worker)
                worker._start_debug_stream = lambda *args: None
                worker._stop_debug_stream = lambda: None
                seen = []
                responses = iter((bad, response(data=McuResponseMsg.SET_SERVICE_MODE_Response())))
                cli = self.controller(lambda cmd: next(responses), seen)
                with patch("service_tool.digest_worker._open_stream", return_value=self.stream()) as opened, \
                     patch("service_tool.digest_worker.BinaryMotorController", cli), worker_scope(worker):
                    worker.connect("usb", "", None)
                    wait_worker_event(worker, "hardware_handshake_uncertain")
                    join_worker(worker)
                    self.assertFalse(worker.connected)
                    self.assertEqual(seen, ["handshake"])
                    worker.connect("usb", "", None)
                    wait_worker_event(worker, "usb_recovery_required", session=worker.session)
                    join_worker(worker)
                    self.assertFalse(worker.hardware_session_active(worker.session))
                    self.assertEqual(opened.call_count, 1)
                    self.assertEqual(seen, ["handshake"])

    def test_late_ambiguous_handshake_is_reported_after_disconnect(self):
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        seen = []
        def handshake(_command):
            entered.set()
            release.wait(5)
            return response(Result.RESULT_FAIL, None)
        cli = self.controller(handshake, seen)
        with patch("service_tool.digest_worker._open_stream", return_value=self.stream()), \
             patch("service_tool.digest_worker.BinaryMotorController", cli), worker_scope(self.worker):
            self.worker.connect("usb", "", None)
            self.assertTrue(entered.wait(5))
            self.worker.request_disconnect()
            release.set()
            join_worker(self.worker)
            events = self.events()
            self.assertEqual(seen, ["handshake"])
            self.assertTrue(any(item[0] == "hardware_handshake_uncertain" for item in events))
            with self.worker._handshake_journal.locked():
                self.assertIsNotNone(self.worker._handshake_journal.pending()[0])

    def test_late_success_does_not_enable_old_session(self):
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        seen = []
        def handshake(_command):
            entered.set()
            release.wait(5)
            return response(data=McuResponseMsg.SET_SERVICE_MODE_Response())
        cli = self.controller(handshake, seen)
        with patch("service_tool.digest_worker._open_stream", return_value=self.stream()), \
             patch("service_tool.digest_worker.BinaryMotorController", cli), worker_scope(self.worker):
            self.worker.connect("usb", "", None)
            session = self.worker.session
            self.assertTrue(entered.wait(5))
            self.worker.request_disconnect()
            release.set()
            join_worker(self.worker)
            self.assertFalse(self.worker.hardware_session_active(session))
            self.assertEqual(seen, ["handshake"])
            self.worker.connect("usb", "", None)
            current = self.worker.session
            self.wait_for(lambda: self.worker.hardware_session_active(current))
            self.assertFalse(self.worker.hardware_session_active(session))

    def test_verified_reconnect_after_quarantine_does_not_run_old_queue(self):
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        seen = []
        cli = self.controller(lambda _cmd: response(data=McuResponseMsg.SET_SERVICE_MODE_Response()), seen)
        def quarantine(_cli):
            entered.set()
            release.wait(5)
            return SimpleNamespace(quarantine_session=True)
        with patch("service_tool.digest_worker._open_stream", return_value=self.stream()), \
             patch("service_tool.digest_worker.BinaryMotorController", cli), worker_scope(self.worker):
            self.worker.connect("usb", "", None)
            old = self.worker.session
            self.wait_for(lambda: self.worker.hardware_session_active(old))
            self.assertTrue(self.worker.enqueue_hardware(old, quarantine))
            self.assertTrue(entered.wait(5))
            self.assertTrue(self.worker.enqueue_hardware(old, lambda _cli: seen.append("old write")))
            release.set()
            join_worker(self.worker)
            self.assertNotIn("old write", seen)
            self.worker.connect("usb", "", None)
            current = self.worker.session
            self.wait_for(lambda: self.worker.hardware_session_active(current))
            self.assertFalse(self.worker.enqueue_hardware(old, lambda _cli: None))
            self.assertNotIn("old write", seen)

    def test_tab_disables_unverified_usb_and_resets_even_when_not_ready(self):
        class Variable:
            def __init__(self, value):
                self.value = value
            def set(self, value):
                self.value = value
            def get(self):
                return self.value
        board = BoardDefaults("MCU", "A", "N/A", 3, 0)
        tab = HardwareInfoTab.__new__(HardwareInfoTab)
        tab.worker = SimpleNamespace(session=1, hardware_session_active=lambda _session: False)
        tab._connected = tab._usb_connected = False
        tab._setting = tab._busy = False
        tab._batch = []
        tab._session = None
        tab.defaults = (board,)
        tab._rows = {"MCU": [Variable("edited") for _ in range(4)]}
        tab._templates = {"MCU": ["edited"] * 4}
        tab.operations = object()
        tab._message = Variable("")
        tab._refresh_state = lambda: None
        tab.set_connection(True, "usb")
        self.assertFalse(tab._connected)
        self.assertIn("not verified", tab._message.get())
        tab.set_connection(False, None)
        self.assertEqual(tab._templates["MCU"], ["", "A", "N/A", "3"])
        self.assertEqual([v.get() for v in tab._rows["MCU"]], ["", "A", "N/A", "3"])

    def test_tab_logs_unavailable_service_mode_notice_once(self):
        class Variable:
            def __init__(self):
                self.value = None
            def set(self, value):
                self.value = value
        tab = HardwareInfoTab.__new__(HardwareInfoTab)
        tab.worker = SimpleNamespace(session=1, hardware_session_active=lambda _session: True,
                                     service_mode_verified=False)
        tab._connected = tab._usb_connected = tab._busy = False
        tab._batch = []
        tab._session = None
        tab.operations = object()
        tab._message = Variable()
        console = []
        tab.set_log_sink(console.append)
        tab._refresh_state = lambda: None
        tab.set_connection(True, "usb")
        self.assertTrue(tab._connected)
        notes = [text for text in console if text.startswith("NOTE ")]
        self.assertEqual(len(notes), 1)
        self.assertIn("Service mode is unavailable", notes[0])
        self.assertIn("SET_SERVICE_MODE response is used only as a synchronization boundary", notes[0])
        tab.set_connection(True, "usb")
        self.assertEqual(len([text for text in console if text.startswith("NOTE ")]), 1)
        self.assertFalse(hasattr(tab, "_service_note"))

    def test_app_shows_stale_handshake_warning(self):
        app = ServiceToolApp.__new__(ServiceToolApp)
        app._closing = False
        app._worker = SimpleNamespace(ui_queue=queue.Queue(), session=99)
        app.root = SimpleNamespace(after=lambda *_args: None)
        app._worker.ui_queue.put(("hardware_handshake_uncertain", "Power-cycle and reconcile"))
        with patch("service_tool.app.messagebox.showwarning") as warning:
            app._poll_ui()
        warning.assert_called_once()
        self.assertIn("Power-cycle", warning.call_args.args[1])


if __name__ == "__main__":
    unittest.main()
