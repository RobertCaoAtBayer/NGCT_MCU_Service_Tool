import json
import os
import queue
import runpy
import sqlite3
import sys
import threading
import time
import unittest
import uuid
from contextlib import closing, nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pycli import CommonEnums, McuResponseMsg, Result
from service_tool.app import ServiceToolApp
from service_tool.digest_worker import DigestWorker
from service_tool.hardware_info import (
    BoardDefaults, HardwareOperations, HardwareResult, HardwareValues, SharedRegister,
    load_allocator_module, load_defaults, validate_values,
)
from service_tool.hardware_info_tab import HardwareInfoTab
from service_tool_test_support import (
    join_worker, modal_guard, provision_recovered_test_journal, require_workers_stopped, stop_workers, worker_scope,
)


def setUpModule():
    global _modal_guard
    _modal_guard = modal_guard()
    _modal_guard.start()


def tearDownModule():
    _modal_guard.stop()


class _Widget:
    def __init__(self):
        self.value = None

    def configure(self, **kwargs):
        self.value = kwargs

    def set(self, value):
        self.value = value


class _Variable:
    def __init__(self, value):
        self.value = value

    def get(self):
        return self.value

    def set(self, value):
        self.value = value


class _Root:
    def __init__(self):
        self.destroyed = False
        self.scheduled = []

    def after(self, delay, callback):
        self.scheduled.append((delay, callback))

    def destroy(self):
        self.destroyed = True


class _Worker:
    def __init__(self):
        self.ui_queue = queue.Queue()
        self.session = 1
        self.running = True
        self.disconnect_requested = False
        self.on_connected_check = None

    @property
    def connected(self):
        if self.on_connected_check:
            callback, self.on_connected_check = self.on_connected_check, None
            callback()
        return self.running

    def request_disconnect(self):
        self.disconnect_requested = True
        self.session += 1


class ShutdownTest(unittest.TestCase):
    def make_app(self):
        app = ServiceToolApp.__new__(ServiceToolApp)
        app.root = _Root()
        app._worker = _Worker()
        app._closing = False
        app._close_warning_shown = False
        app._status = _Widget()
        app._connection = SimpleNamespace(summary=lambda: "USB COM1", stream_type="usb",
                                          host="", port="COM1", debug_port="COM9")
        app._set_connected = lambda connected: None
        app.results = []
        app._hardware = SimpleNamespace(
            apply_result=lambda session, result: app.results.append((session, result)),
            apply_quarantined_result=lambda session, result: app.results.append((session, result)),
            apply_error=lambda session, error: app.results.append((session, error)),
        )
        return app

    def test_close_waits_asynchronously_and_drains_late_result(self):
        app = self.make_app()
        app._on_close()
        self.assertTrue(app._worker.disconnect_requested)
        self.assertFalse(app.root.destroyed)
        app.auto_connect()
        app._poll_ui()
        self.assertFalse(app.root.destroyed)
        self.assertTrue(app.root.scheduled)

        # A completion can arrive after the initial queue drain but before the
        # worker-dead check; it must be handled before destroying the window.
        result = SimpleNamespace(action="auto", status="failed", detail="registration failed")
        def finish():
            app._worker.ui_queue.put(("hardware_result", 1, result))
            app._worker.running = False
        app._worker.on_connected_check = finish
        app._poll_ui()
        self.assertFalse(app.root.destroyed)
        app._poll_ui()
        self.assertEqual(app.results, [(1, result)])
        self.assertTrue(app.root.destroyed)

    def test_slow_worker_warns_without_destroying_window(self):
        app = self.make_app()
        app._on_close()
        app._close_started = time.monotonic() - 10
        with patch.object(app, "_show_close_warning") as warning:
            app._poll_ui()
            app._poll_ui()
        warning.assert_called_once()
        self.assertFalse(app.root.destroyed)

    def test_disconnect_request_invalidates_and_clears_queued_work(self):
        worker = DigestWorker(".")
        worker._session = 1
        worker._stream_type = "usb"
        worker._ready_session = 1
        self.assertTrue(worker.enqueue_hardware(1, lambda _cli: "write"))
        worker.request_disconnect()
        self.assertFalse(worker.hardware_session_active(1))
        self.assertFalse(worker.enqueue_hardware(1, lambda _cli: "write"))
        self.assertIsNone(worker._pop_command())

    def test_quarantine_event_disconnects_only_matching_session(self):
        app = self.make_app()
        changes = []
        app._set_connected = changes.append
        app._worker.session = 2
        result = SimpleNamespace(action="read", detail="GET timeout")
        app._worker.ui_queue.put(("hardware_quarantine", 1, 2, result))
        app._poll_ui()
        self.assertEqual(changes, [False])
        self.assertEqual(app.results, [(1, result)])
        app._worker.session = 3
        app._worker.ui_queue.put(("hardware_quarantine", 1, 2, result))
        app._poll_ui()
        self.assertEqual(changes, [False])
        self.assertEqual(len(app.results), 2)


class HardwareDisconnectTest(unittest.TestCase):
    def test_disconnect_restores_defaults_and_stale_results_do_not_restore_old_identity(self):
        board = BoardDefaults("MCU", "Aa.0", "N/A", 3, 0)
        tab = HardwareInfoTab.__new__(HardwareInfoTab)
        tab.defaults = (board,)
        tab._connected = True
        tab._setting = False
        tab._busy = True
        tab._batch = ["pending"]
        tab._session = 1
        tab._rows = {"MCU": [_Variable(value) for value in ("old", "old", "old", "9")]}
        tab._templates = {"MCU": ["edited", "edited", "edited", "9"]}
        tab.operations = object()
        tab._message = _Widget()
        tab._refresh_state = lambda: None
        tab.worker = SimpleNamespace(session=2)
        warnings = []
        tab._late_outcome = lambda session, text: warnings.append((session, text))

        tab.set_connection(False, None)
        initial = ["", "Aa.0", "N/A", "3"]
        self.assertEqual([v.get() for v in tab._rows["MCU"]], initial)
        self.assertEqual(tab._templates["MCU"], initial)
        self.assertFalse(tab._busy)
        self.assertEqual(tab._batch, [])
        tab.set_connection(True, "usb")
        late = HardwareResult("MCU", "auto", "failed", "registration failed",
                              HardwareValues("OLD", "old", "old", "9"))
        tab.apply_result(1, late)
        self.assertEqual([v.get() for v in tab._rows["MCU"]], initial)
        self.assertEqual(tab._templates["MCU"], initial)
        self.assertEqual(len(warnings), 1)
        tab.apply_quarantined_result(1, HardwareResult("MCU", "read", "failed", "GET timeout"))
        self.assertEqual(len(warnings), 2)
        self.assertEqual([v.get() for v in tab._rows["MCU"]], initial)


class WorkerQuarantineTest(unittest.TestCase):
    def test_quarantine_stops_pending_work_before_next_device_command(self):
        path = "service_handshake_" + uuid.uuid4().hex + ".db"
        workers = []
        def cleanup():
            require_workers_stopped(workers)
            for base in (path, path + ".shared"):
                for suffix in ("", ".lock.sqlite3"):
                    if os.path.exists(base + suffix):
                        os.remove(base + suffix)
        self.addCleanup(cleanup)
        self.addCleanup(stop_workers, workers)
        provision_recovered_test_journal(path)
        provision_recovered_test_journal(path + ".shared")
        worker = DigestWorker(".", handshake_path=path)
        workers.append(worker)
        worker._start_debug_stream = lambda *args: None
        worker._stop_debug_stream = lambda: None
        started = threading.Event()
        release = threading.Event()
        quarantine_returned = threading.Event()
        self.addCleanup(release.set)
        seen = []

        class Stream:
            def close(self):
                pass

        class Controller:
            def __init__(self, *args):
                pass

            def send_set_service_mode(self, *args):
                return SimpleNamespace(result=Result.RESULT_OK, data=McuResponseMsg.SET_SERVICE_MODE_Response())

            def update_digest(self, **kwargs):
                if quarantine_returned.is_set():
                    seen.append("digest after quarantine")
                return object()

        def first(_cli):
            started.set()
            release.wait(5)
            quarantine_returned.set()
            return HardwareResult("MCU", "read", "failed", "GET timeout",
                                  halt_batch=True, quarantine_session=True)

        with patch("service_tool.digest_worker._open_stream", return_value=Stream()), \
             patch("service_tool.digest_worker.BinaryMotorController", Controller), worker_scope(worker):
            worker.connect("usb", "", "COM2")
            session = worker.session
            deadline = time.monotonic() + 5
            while not worker.hardware_session_active(session) and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertTrue(worker.enqueue_hardware(session, first))
            self.assertTrue(started.wait(5))
            self.assertTrue(worker.enqueue_hardware(session, lambda _cli: seen.append("write")))
            release.set()
            join_worker(worker)
            self.assertFalse(worker.connected)
        self.assertEqual(seen, [])
        self.assertFalse(worker.hardware_session_active(session))
        messages = []
        while not worker.ui_queue.empty():
            messages.append(worker.ui_queue.get_nowait())
        quarantines = [message for message in messages if message[0] == "hardware_quarantine"]
        self.assertEqual(len(quarantines), 1)
        self.assertEqual(quarantines[0][1:3], (session, worker.session))


class _Allocator:
    def __init__(self):
        self.calls = 0

    def allocate(self, board, *, serial_prefix, reserve_uncertain, reservation_token, subsystem_sn=None):
        self.calls += 1
        assert serial_prefix
        assert reserve_uncertain
        assert reservation_token
        assert subsystem_sn == ""
        return "N/A000001"


class _Register:
    def __init__(self):
        self.allocator = _Allocator()

    def prepare(self):
        pass

    def operation_guard(self):
        return nullcontext()

    def snapshot_reconciliation(self, *args):
        return None, None, None

    def update_behavior(self, *args, **kwargs):
        pass


class _Controller:
    def __init__(self, result, data, set_response=None, digest_ok=True):
        self.response = SimpleNamespace(result=result, data=data)
        if set_response is None:
            self._set_responses = None
            self.set_response = SimpleNamespace(
                result=Result.RESULT_OK, data=McuResponseMsg.SET_HARDWARE_INFO_Response()
            )
        elif isinstance(set_response, list):
            self._set_responses = list(set_response)
            self.set_response = None
        else:
            self._set_responses = None
            self.set_response = set_response
        self.digest_ok = digest_ok
        self.reads = 0
        self.writes = 0
        self.digests = 0
        self.write_commands = []

    def send_get_hardware_info(self, command):
        self.reads += 1
        return self.response

    def send_digest(self, command):
        self.digests += 1
        if self.digest_ok:
            return SimpleNamespace(result=Result.RESULT_OK, data=McuResponseMsg.DIGEST_Response())
        return SimpleNamespace(result=Result.RESULT_FAIL, data=None)

    def send_set_hardware_info(self, command):
        self.writes += 1
        self.write_commands.append(command)
        if self._set_responses is not None:
            return self._set_responses.pop(0)
        return self.set_response


class _AcknowledgedOperations(HardwareOperations):
    def auto(self, *args, **kwargs):
        return super().auto(*args, **kwargs, external_tools_acknowledged=True)

    def update(self, *args, **kwargs):
        result = super().update(*args, **kwargs, external_tools_acknowledged=True)
        if result.confirmation is not None:
            return super().update(*args, **kwargs, external_tools_acknowledged=True, consent=result.confirmation)
        return result


class ProtocolResultTest(unittest.TestCase):
    def setUp(self):
        self.board = BoardDefaults("MCU", "Aa.0", "N/A", 1, CommonEnums.HardwareType.HARDWARE_TYPE_MCU)
        self.values = HardwareValues("", "Aa.0", "N/A", "1")
        self.register = _Register()
        self.operations = _AcknowledgedOperations(self.register)

    def test_rejected_get_never_allocates_or_writes(self):
        for result in (Result.RESULT_INVALID_COMMAND, Result.RESULT_INVALID_STATE,
                       Result.RESULT_INVALID_PARAMETER, Result.RESULT_INVALID_CONFIGURATION,
                       Result.RESULT_HELP, Result.RESULT_REPEATED_OUTPUT):
            with self.subTest(result=Result.Name(result)):
                cli = _Controller(result, McuResponseMsg.GET_HARDWARE_INFO_Response())
                outcome = self.operations.auto(cli, self.board, self.values)
                self.assertEqual(outcome.status, "failed")
                self.assertIn(Result.Name(result), outcome.detail)
                self.assertEqual(cli.reads, 1)
                self.assertEqual(cli.writes, 0)
                self.assertEqual(self.register.allocator.calls, 0)
                read_outcome = self.operations.read(cli, self.board)
                self.assertEqual(read_outcome.status, "failed")
                self.assertIn(Result.Name(result), read_outcome.detail)

    def test_get_fail_never_allocates_even_with_typed_response(self):
        # data=None / no matched GET reply: still no probe write and no allocate.
        cli = _Controller(Result.RESULT_FAIL, None)
        outcome = self.operations.auto(cli, self.board, self.values)
        self.assertEqual(outcome.status, "failed")
        self.assertFalse(outcome.quarantine_session)
        self.assertFalse(outcome.halt_batch)
        self.assertEqual(cli.reads, 1)
        self.assertEqual(cli.writes, 0)
        self.assertEqual(self.register.allocator.calls, 0)

        # Typed RESULT_FAIL: Auto may empty-SET probe (± assign). Successful probe + assign uses two SETs.
        cli = _Controller(Result.RESULT_FAIL, McuResponseMsg.GET_HARDWARE_INFO_Response())
        outcome = self.operations.auto(cli, self.board, self.values)
        self.assertEqual(outcome.status, "assigned", outcome.detail)
        self.assertEqual(cli.writes, 2)
        self.assertEqual(self.register.allocator.calls, 1)
        self.assertEqual(
            (cli.write_commands[0].serial, cli.write_commands[0].revision,
             cli.write_commands[0].manufacture_serial),
            ("", "", ""),
        )
        self.assertEqual(
            (cli.write_commands[1].serial, cli.write_commands[1].manufacture_serial),
            ("", "N/A000001"),
        )
        self.assertIn("Accepted Auto-only risk", outcome.detail)
        self.assertFalse(outcome.quarantine_session)

        # Blank GET OK still allocates with a single assign SET (no empty probe).
        self.register = _Register()
        self.operations = _AcknowledgedOperations(self.register)
        cli = _Controller(Result.RESULT_OK, McuResponseMsg.GET_HARDWARE_INFO_Response())
        outcome = self.operations.auto(cli, self.board, self.values)
        self.assertEqual(outcome.status, "assigned")
        self.assertEqual(cli.writes, 1)
        self.assertEqual(self.register.allocator.calls, 1)

    def test_missing_or_malformed_get_response_fails_without_disconnect(self):
        for data in (None, SimpleNamespace(serial="x")):
            with self.subTest(data=data):
                cli = _Controller(Result.RESULT_OK, data)
                result = self.operations.auto(cli, self.board, self.values)
                self.assertEqual(result.status, "failed")
                self.assertFalse(result.halt_batch or result.quarantine_session)
                self.assertEqual(cli.reads, 1)
                self.assertEqual(cli.writes, 0)
                self.assertEqual(self.register.allocator.calls, 0)
                read = self.operations.read(cli, self.board)
                self.assertEqual(read.status, "failed")
                self.assertFalse(read.halt_batch or read.quarantine_session)
        cli = _Controller(Result.RESULT_INVALID_STATE, None)
        result = self.operations.auto(cli, self.board, self.values)
        self.assertFalse(result.quarantine_session)
        self.assertEqual(cli.reads, 1)

    def test_no_response_get_resynchronizes_before_continuing(self):
        cli = _Controller(Result.RESULT_FAIL, None)
        for outcome in (self.operations.read(cli, self.board), self.operations.auto(cli, self.board, self.values)):
            self.assertEqual(outcome.status, "failed")
            self.assertIn("resynchronized", outcome.detail)
            self.assertFalse(outcome.halt_batch or outcome.quarantine_session)
        self.assertEqual(cli.digests, 2)
        self.assertEqual(cli.writes, 0)
        self.assertEqual(self.register.allocator.calls, 0)

    def test_no_response_get_halts_batch_without_disconnect_when_sync_fails(self):
        cli = _Controller(Result.RESULT_FAIL, None, digest_ok=False)
        for outcome in (self.operations.read(cli, self.board), self.operations.auto(cli, self.board, self.values)):
            self.assertEqual(outcome.status, "failed")
            self.assertTrue(outcome.halt_batch)
            self.assertFalse(outcome.quarantine_session)
        self.assertEqual(cli.digests, 2 * HardwareOperations.SYNC_ATTEMPTS)
        self.assertEqual(cli.writes, 0)

    def test_received_fail_or_malformed_reply_needs_no_resync(self):
        for result, data in ((Result.RESULT_FAIL, McuResponseMsg.GET_HARDWARE_INFO_Response()),
                             (Result.RESULT_OK, SimpleNamespace(serial="x"))):
            with self.subTest(result=Result.Name(result)):
                cli = _Controller(result, data)
                outcome = self.operations.read(cli, self.board)
                self.assertEqual(outcome.status, "failed")
                self.assertFalse(outcome.halt_batch or outcome.quarantine_session)
                self.assertEqual(cli.digests, 0)

    def test_set_failure_never_disconnects(self):
        get_ok = McuResponseMsg.GET_HARDWARE_INFO_Response()
        rejected = SimpleNamespace(result=Result.RESULT_FAIL, data=McuResponseMsg.SET_HARDWARE_INFO_Response())
        silent = SimpleNamespace(result=Result.RESULT_FAIL, data=None)
        for set_response, digest_ok, halt, digests in ((rejected, True, False, 0), (silent, True, False, 1),
                                                        (silent, False, True, HardwareOperations.SYNC_ATTEMPTS)):
            with self.subTest(data=set_response.data, digest_ok=digest_ok):
                cli = _Controller(Result.RESULT_OK, get_ok, set_response, digest_ok=digest_ok)
                outcome = self.operations.auto(cli, self.board, self.values)
                self.assertEqual(outcome.status, "failed")
                self.assertFalse(outcome.quarantine_session)
                self.assertEqual(outcome.halt_batch, halt)
                self.assertEqual(cli.writes, 1)
                self.assertEqual(cli.digests, digests)
                self.assertIn("USB session kept open", outcome.detail)

    def test_mcu_serial_byte_limit(self):
        self.assertEqual(validate_values(self.board, HardwareValues("a" * 31, "A", "N/A", "1")).serial, "a" * 31)
        for serial in ("a" * 32, "é" * 16):
            with self.subTest(serial=serial), self.assertRaises(ValueError):
                validate_values(self.board, HardwareValues(serial, "A", "N/A", "1"))

    def test_mp_is_rejected_in_config(self):
        from io import StringIO
        document = {"boards": [{"board": "MP", "revision": "A", "manufacture_serial": "N/A",
                                "firmware_behavior_id": 1}]}
        with patch("builtins.open", return_value=StringIO(json.dumps(document))):
            with self.assertRaisesRegex(ValueError, "no-ops"):
                load_defaults("mock.json")

    def test_local_allocator_and_home_db_default_path(self):
        allocator = load_allocator_module()
        expected = Path(__file__).resolve().parents[1] / "service_tool" / "serial_allocator.py"
        self.assertEqual(Path(allocator.__file__).resolve(), expected)
        db_dir = Path(allocator.default_db_dir())
        self.assertEqual(Path(allocator.default_db_path()), db_dir / allocator.SERIAL_DB_FILENAME)
        self.assertEqual(db_dir.parts[-2:], ("actargo_service_tool", "db"))


class RegisterSafetyTest(unittest.TestCase):
    def setUp(self):
        self.path = "hardware_safety_" + uuid.uuid4().hex + ".db"
        with open(self.path, "x", encoding="utf-8"):
            pass
        self.addCleanup(self._remove_database)
        self.register = SharedRegister(db_path=self.path)
        self.register.prepare()
        self.ops = _AcknowledgedOperations(self.register)
        self.board = BoardDefaults("MCU", "Aa.0", "N/A", 1, CommonEnums.HardwareType.HARDWARE_TYPE_MCU)
        self.values = HardwareValues("", "Aa.0", "N/A", "1")

    def _remove_database(self):
        for suffix in ("", ".service-tool.guard.db", ".service-tool.guard.db-journal"):
            if os.path.exists(self.path + suffix):
                os.remove(self.path + suffix)

    def row(self, serial):
        with closing(sqlite3.connect(self.path)) as connection:
            return connection.execute(
                "SELECT board_type, source, firmware_behavior, write_status FROM issued_serial WHERE \"ManufacturingSN\"=?",
                (serial,),
            ).fetchone()

    def cli(self, response):
        return _Controller(Result.RESULT_OK, McuResponseMsg.GET_HARDWARE_INFO_Response(), response)

    def test_auto_uncertainty_survives_and_reference_allocator_skips_it(self):
        serials = []
        for response in (
            SimpleNamespace(result=Result.RESULT_FAIL, data=McuResponseMsg.SET_HARDWARE_INFO_Response()),
            SimpleNamespace(result=Result.RESULT_FAIL, data=None),
        ):
            with self.subTest(response=response):
                cli = self.cli(response)
                result = self.ops.auto(cli, self.board, self.values)
                self.assertEqual(result.status, "failed")
                self.assertFalse(result.quarantine_session)
                self.assertEqual(cli.writes, 1)
                self.assertIn("reserved with uncertain status", result.detail)
                serial = result.allocated_serial
                self.assertEqual(result.values.serial, "")
                self.assertEqual(result.values.manufacture_serial, serial)
                self.assertIn(serial, result.detail)
                serials.append(serial)
                self.assertEqual(self.row(serial), ("MCU", "auto", None, "uncertain"))
                reopened = SharedRegister(db_path=self.path)
                reopened.prepare()
                self.assertEqual(reopened.snapshot_metadata("MCU", serial), (None, "uncertain"))

        configured = _Controller(Result.RESULT_OK, McuResponseMsg.GET_HARDWARE_INFO_Response(
            serial=serials[0], manufacture_serial=serials[0]))
        result = self.ops.auto(configured, self.board, self.values)
        self.assertEqual(result.status, "failed")
        self.assertTrue(result.halt_batch)
        self.assertIn("flagged uncertain", result.detail)
        self.assertEqual(configured.writes, 0)
        confirmed = self.ops.update(self.cli(None), self.board, HardwareValues(serials[0], "A", serials[0], "0"))
        self.assertEqual(confirmed.status, "assigned")
        self.assertEqual(self.row(serials[0]), ("MCU", "auto", 0, "confirmed"))

    def test_manual_uncertainty_and_later_confirmation_preserve_metadata(self):
        serial = "MC000020"
        failed = SimpleNamespace(result=Result.RESULT_FAIL, data=None)
        cli = self.cli(failed)
        result = self.ops.update(cli, self.board, HardwareValues(serial, "A", serial, "9"))
        self.assertFalse(result.quarantine_session)
        self.assertEqual(cli.writes, 1)
        self.assertEqual(self.row(serial), ("MCU", "manual", None, "uncertain"))
        with closing(sqlite3.connect(self.path)) as connection:
            original = connection.execute(
                "SELECT issued_at, host, source FROM issued_serial WHERE \"ManufacturingSN\"=?", (serial,)
            ).fetchone()
            counter = connection.execute(
                'SELECT next_value FROM serial_counter WHERE prefix=?', (serial[:-6],)
            ).fetchone()
        cli = self.cli(None)
        result = self.ops.update(cli, self.board, HardwareValues(serial, "A", serial, "42"))
        self.assertEqual(result.status, "assigned")
        self.assertEqual(self.row(serial), ("MCU", "manual", 42, "confirmed"))
        cli = self.cli(SimpleNamespace(result=Result.RESULT_FAIL, data=McuResponseMsg.SET_HARDWARE_INFO_Response()))
        result = self.ops.update(cli, self.board, HardwareValues(serial, "A", serial, "99"))
        self.assertFalse(result.quarantine_session)
        self.assertFalse(result.halt_batch)
        self.assertEqual(self.row(serial), ("MCU", "manual", 42, "uncertain"))
        with closing(sqlite3.connect(self.path)) as connection:
            self.assertEqual(connection.execute(
                "SELECT issued_at, host, source FROM issued_serial WHERE \"ManufacturingSN\"=?", (serial,)
            ).fetchone(), original)
            self.assertEqual(connection.execute(
                'SELECT next_value FROM serial_counter WHERE prefix=?', (serial[:-6],)
            ).fetchone(), counter)
        self.register.record("FLUSH_AD", "AD000011")
        self.register.update_behavior("FLUSH_AD", "AD000011", 17, None, None)
        with self.assertRaises(ValueError):
            self.register.record_uncertain("MCU", "AD000011")
        self.assertEqual(self.row("AD000011"), ("FLUSH_AD", "manual", 17, "confirmed"))

    def test_confirmation_does_not_clear_newer_uncertainty(self):
        serial = "MC000030"
        self.register.record("MCU", serial)
        register = self.register
        class ConcurrentController(_Controller):
            def send_set_hardware_info(self, command):
                register.record_uncertain("MCU", command.manufacture_serial or command.serial)
                return SimpleNamespace(result=Result.RESULT_OK, data=McuResponseMsg.SET_HARDWARE_INFO_Response())
        cli = ConcurrentController(Result.RESULT_OK, McuResponseMsg.GET_HARDWARE_INFO_Response())
        result = self.ops.update(cli, self.board, HardwareValues(serial, "A", serial, "7"))
        self.assertEqual(result.status, "failed")
        self.assertTrue(result.halt_batch)
        self.assertIn("concurrently", result.detail)
        self.assertEqual(self.row(serial), ("MCU", "manual", None, "uncertain"))

    def test_failed_reservation_commit_is_reported_without_set(self):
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
        cli = self.cli(SimpleNamespace(result=Result.RESULT_FAIL, data=None))
        with patch.object(self.register.allocator, "_connect", return_value=FailCommit()):
            result = self.ops.auto(cli, self.board, self.values)
        self.assertFalse(result.quarantine_session)
        self.assertTrue(result.halt_batch)
        self.assertEqual(cli.writes, 0)
        self.assertIn("SET was not sent", result.detail)
        self.assertIn("could not be confirmed", result.detail)
        self.assertIsNone(self.row("N/A000001"))

    def test_manual_reservation_commit_failure_and_cross_board_conflict(self):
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
        cli = self.cli(SimpleNamespace(result=Result.RESULT_FAIL, data=None))
        with patch.object(self.register.allocator, "_connect", return_value=FailCommit()):
            result = self.ops.update(cli, self.board, HardwareValues("MANUAL", "A", "MANUAL", "1"))
        self.assertFalse(result.quarantine_session)
        self.assertTrue(result.halt_batch)
        self.assertEqual(cli.writes, 0)
        self.assertIn("SET was not sent", result.detail)
        self.assertIn("could not be confirmed", result.detail)
        self.assertIsNone(self.row("MANUAL"))

        self.register.record("FLUSH_AD", "COLLISION")
        cli = self.cli(None)
        result = self.ops.update(cli, self.board, HardwareValues("COLLISION", "A", "COLLISION", "1"))
        self.assertFalse(result.quarantine_session)
        self.assertEqual(cli.writes, 0)
        self.assertIn("already registered", result.detail)
        self.assertEqual(self.row("COLLISION"), ("FLUSH_AD", "manual", None, None))

    def test_cancel_after_reservation_before_set_keeps_reservation(self):
        calls = 0
        def active():
            nonlocal calls
            calls += 1
            return calls < 3
        cli = self.cli(None)
        result = self.ops.auto(cli, self.board, self.values, active)
        self.assertEqual(result.status, "failed")
        self.assertFalse(result.quarantine_session)
        self.assertEqual(cli.writes, 0)
        self.assertIn("remains reserved with uncertain status", result.detail)
        self.assertEqual(self.row("N/A000001"), ("MCU", "auto", None, "uncertain"))

    def test_old_schema_migrates_concurrently_without_fabricating_metadata(self):
        old_path = "hardware_old_schema_" + uuid.uuid4().hex + ".db"
        with open(old_path, "x", encoding="utf-8"):
            pass
        self.addCleanup(lambda: os.remove(old_path) if os.path.exists(old_path) else None)
        with closing(sqlite3.connect(old_path)) as connection:
            connection.executescript(load_allocator_module().SCHEMA)
            connection.execute(
                'INSERT INTO issued_serial("ManufacturingSN","SubSystemSN",board_type,host,source) '
                "VALUES('OLD','OLD','MCU','host','manual')"
            )
            connection.commit()
        errors = []
        def migrate():
            try:
                SharedRegister(db_path=old_path).prepare()
            except Exception as exc:
                errors.append(exc)
        threads = [threading.Thread(target=migrate) for _ in range(3)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        self.assertEqual(SharedRegister(db_path=old_path).snapshot_metadata("MCU", "OLD"), (None, None))

    def test_incompatible_status_schema_is_rejected_without_partial_migration(self):
        path = "hardware_incompatible_" + uuid.uuid4().hex + ".db"
        with open(path, "x", encoding="utf-8"):
            pass
        self.addCleanup(lambda: os.remove(path) if os.path.exists(path) else None)
        with closing(sqlite3.connect(path)) as connection:
            connection.executescript(load_allocator_module().SCHEMA)
            connection.execute("ALTER TABLE issued_serial ADD COLUMN write_status INTEGER")
            connection.commit()
        with self.assertRaisesRegex(ValueError, "write_status"):
            SharedRegister(db_path=path).prepare()
        with closing(sqlite3.connect(path)) as connection:
            columns = {row[1] for row in connection.execute("PRAGMA table_info(issued_serial)")}
        self.assertNotIn("firmware_behavior", columns)

    def test_metadata_columns_with_nonnull_defaults_are_rejected(self):
        for column, definition in (("write_status", "TEXT DEFAULT 'confirmed'"),
                                   ("firmware_behavior", "INTEGER DEFAULT 1")):
            path = "hardware_incompatible_" + uuid.uuid4().hex + ".db"
            with open(path, "x", encoding="utf-8"):
                pass
            self.addCleanup(lambda path=path: os.remove(path) if os.path.exists(path) else None)
            with closing(sqlite3.connect(path)) as connection:
                connection.executescript(load_allocator_module().SCHEMA)
                connection.execute(f"ALTER TABLE issued_serial ADD COLUMN {column} {definition}")
                connection.commit()
            with self.subTest(column=column), self.assertRaisesRegex(ValueError, column):
                SharedRegister(db_path=path).prepare()


if __name__ == "__main__":
    unittest.main()
