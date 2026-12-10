import io
import os
import queue
import sqlite3
import subprocess
import sys
import threading
import time
import tkinter as tk
import unittest
import uuid
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pycli import CommonEnums, McuResponseMsg, Result
from service_tool.app import ConnectionConfig, ServiceToolApp, parse_args, parse_tcp_endpoint
from service_tool.digest_worker import (
    DigestWorker,
    _open_stream,
    detect_usb_debug_port,
    detect_usb_mcu_port,
    preflight_usb_ports,
)
from service_tool.hardware_info import BoardDefaults, HardwareOperations, HardwareValues, SharedRegister
from service_tool.hardware_info_tab import HardwareInfoTab
from service_tool.usb_handshake import UNKNOWN_BASELINE, UsbHandshakeError, UsbHandshakeJournal
from service_tool.usb_stream import SelectedUsbStream
from cli_motor_controller_bin import BinaryMotorController, McuDebugUsbStream
from service_tool_test_support import (
    clear_tk_traces, collect_tk_objects, join_worker, modal_guard, provision_recovered_test_journal,
    require_workers_stopped, stop_workers, wait_worker_event, worker_scope,
)


def setUpModule():
    global _modal_guard
    _modal_guard = modal_guard()
    _modal_guard.start()


def tearDownModule():
    _modal_guard.stop()


def reply(result=Result.RESULT_OK, data=None):
    return SimpleNamespace(result=result, data=data)


class WorkerLifecycleSupportTest(unittest.TestCase):
    def test_waits_for_exact_event_and_stops_before_cleanup(self):
        release = threading.Event()
        started = threading.Event()
        events = queue.Queue()

        class Worker:
            def __init__(self):
                self.ui_queue = events
                self._thread = threading.Thread(target=self.run)

            @property
            def connected(self):
                return self._thread.is_alive()

            def request_disconnect(self):
                release.set()

            def run(self):
                started.set()
                release.wait()
                events.put(("status", False, "recovering", 7))
                events.put(("usb_recovery_required", 7, ("token", None), "COM7"))

        worker = Worker()
        self.addCleanup(stop_workers, [worker])
        worker._thread.start()
        self.assertTrue(started.wait(5))
        with self.assertRaisesRegex(AssertionError, "still running"):
            require_workers_stopped([worker])
        release.set()
        event = wait_worker_event(worker, "usb_recovery_required", session=7)
        self.assertEqual(event[2:], (("token", None), "COM7"))
        join_worker(worker)
        require_workers_stopped([worker])


class RegisterConsentTest(unittest.TestCase):
    def setUp(self):
        self.path = "service_consent_" + uuid.uuid4().hex + ".db"
        with open(self.path, "x", encoding="utf-8"):
            pass
        self.addCleanup(self.cleanup_files)
        self.register = SharedRegister(db_path=self.path)
        self.register.prepare()
        self.ops = HardwareOperations(self.register)
        self.board = BoardDefaults("MCU", "A", "N/A", 0, CommonEnums.HardwareType.HARDWARE_TYPE_MCU)
        self.values = HardwareValues("MC000001", "A", "MC000001", "7")
        self.commands = []
        test = self
        class Controller:
            def send_get_hardware_info(self, command):
                test.commands.append("GET")
                return reply(data=McuResponseMsg.GET_HARDWARE_INFO_Response())
            def send_set_hardware_info(self, command):
                test.commands.append(("SET", command.serial))
                return reply(data=McuResponseMsg.SET_HARDWARE_INFO_Response())
        self.cli = Controller()

    def cleanup_files(self):
        for suffix in ("", "-journal", "-wal", "-shm", ".service-tool.guard.db",
                       ".service-tool.guard.db-journal"):
            if os.path.exists(self.path + suffix):
                os.remove(self.path + suffix)

    def metadata(self):
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute(
                "SELECT firmware_behavior, write_status, write_reservation FROM issued_serial WHERE \"ManufacturingSN\"=?",
                (self.values.serial,),
            ).fetchone()

    def test_write_needs_external_tool_acknowledgement(self):
        update = self.ops.update(self.cli, self.board, self.values)
        auto = self.ops.auto(self.cli, self.board, self.values)
        self.assertIn("legacy reference GUI", update.detail)
        self.assertIn("no command", auto.detail.lower())
        self.assertEqual(self.commands, [])
        self.assertIsNone(self.metadata())

    def test_uncertain_requires_board_specific_consent_and_no_token_change_without_it(self):
        self.register.record_uncertain("MCU", self.values.serial)
        previous = self.metadata()
        result = self.ops.update(self.cli, self.board, self.values, external_tools_acknowledged=True)
        self.assertEqual(result.status, "confirmation_required")
        self.assertEqual((result.confirmation.board, result.confirmation.serial), ("MCU", "MC000001"))
        self.assertIn("original board", result.detail)
        self.assertEqual(self.metadata(), previous)
        self.assertEqual(self.commands, ["GET"])
        result = self.ops.update(self.cli, self.board, self.values, external_tools_acknowledged=True,
                                 consent=result.confirmation)
        self.assertEqual(result.status, "assigned")
        self.assertEqual(self.metadata(), (7, "confirmed", None))
        self.assertEqual(self.commands, ["GET", "GET", ("SET", "MC000001")])

    def test_changed_token_after_consent_is_rejected_without_write(self):
        self.register.record_uncertain("MCU", self.values.serial)
        pending = self.ops.update(self.cli, self.board, self.values, external_tools_acknowledged=True)
        with self.register.operation_guard():
            self.register.record_uncertain("MCU", self.values.serial)
        newer = self.metadata()
        result = self.ops.update(self.cli, self.board, self.values, external_tools_acknowledged=True,
                                 consent=pending.confirmation)
        self.assertEqual(result.status, "failed")
        self.assertIn("changed after confirmation", result.detail)
        self.assertEqual(self.metadata(), newer)
        self.assertEqual(self.commands, ["GET", "GET"])

    def test_confirmation_does_not_authorize_another_serial(self):
        self.register.record_uncertain("MCU", self.values.serial)
        pending = self.ops.update(self.cli, self.board, self.values, external_tools_acknowledged=True)
        other = HardwareValues("MC000002", "A", "", "7")
        result = self.ops.update(self.cli, self.board, other, external_tools_acknowledged=True,
                                 consent=pending.confirmation)
        self.assertEqual(result.status, "failed")
        self.assertEqual(self.commands, ["GET", "GET"])


class UiConsentTest(unittest.TestCase):
    def test_write_warning_defaults_to_no_and_queues_nothing(self):
        tab = HardwareInfoTab.__new__(HardwareInfoTab)
        tab._connected = True
        tab._busy = False
        tab._message = SimpleNamespace(set=lambda _message: None)
        tab.worker = SimpleNamespace(session=1)
        with patch("service_tool.hardware_info_tab.messagebox.askyesno", return_value=False) as prompt:
            tab._start("update", [])
        self.assertEqual(prompt.call_args.kwargs["default"], "no")
        self.assertIn("do not honor", prompt.call_args.args[1])
        self.assertFalse(tab._busy)

    def test_disconnect_during_acknowledgement_cancels_the_write(self):
        tab = HardwareInfoTab.__new__(HardwareInfoTab)
        tab._connected = True
        tab._busy = False
        messages = []
        tab._message = SimpleNamespace(set=messages.append)
        tab.worker = SimpleNamespace(session=1, hardware_session_active=lambda _session: True)
        def reconnect(*_args, **_kwargs):
            tab.worker.session = 2
            return True
        with patch("service_tool.hardware_info_tab.messagebox.askyesno", side_effect=reconnect):
            tab._start("update", [])
        self.assertIn("connection changed", messages[-1])
        self.assertFalse(tab._busy)

    def test_uncertain_prompt_identifies_original_board_and_defaults_to_no(self):
        from service_tool.hardware_info import HardwareResult, ReconciliationConsent
        tab = HardwareInfoTab.__new__(HardwareInfoTab)
        tab._busy = True
        tab._session = 2
        tab.worker = SimpleNamespace(session=2, hardware_session_active=lambda _session: True)
        tab._results = []
        tab._batch = []
        tab._message = SimpleNamespace(set=lambda _message: None)
        tab._finish = lambda: None
        tab._enqueue = lambda *_args: self.fail("no update may be queued")
        consent = ReconciliationConsent("MCU", "MC000001", None, "token")
        result = HardwareResult("MCU", "update", "confirmation_required", "uncertain",
                                HardwareValues("MC000001", "A", "MC000001", "7"), confirmation=consent)
        with patch("service_tool.hardware_info_tab.messagebox.askyesno", return_value=False) as prompt:
            tab.apply_result(2, result)
        text = prompt.call_args.args[1]
        self.assertEqual(prompt.call_args.kwargs["default"], "no")
        for phrase in ("MCU", "MC000001", "UNCERTAIN", "ORIGINAL board", "pending write", "different physical board"):
            self.assertIn(phrase, text)


class TkReconciliationTest(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk display unavailable: {exc}")
        self.addCleanup(self.cleanup_tk)
        self.root.withdraw()
        self.path = "service_ui_consent_" + uuid.uuid4().hex + ".db"
        with open(self.path, "x", encoding="utf-8"):
            pass
        self.addCleanup(self.cleanup_files)
        self.register = SharedRegister(db_path=self.path)
        self.register.prepare()
        self.board = BoardDefaults("MCU", "A", "N/A", 0, CommonEnums.HardwareType.HARDWARE_TYPE_MCU)
        self.values = HardwareValues("MC000001", "A", "MC000001", "7")
        self.register.record_uncertain("MCU", self.values.serial)
        class Worker:
            session = 1
            service_mode_verified = True
            def __init__(self):
                self.pending = []
            def hardware_session_active(self, session):
                return session == self.session
            def enqueue_hardware(self, session, command):
                self.pending.append((session, command))
                return True
        self.worker = Worker()
        self.commands = []
        test = self
        class Controller:
            def send_set_hardware_info(self, command):
                test.commands.append(command.serial)
                return reply(data=McuResponseMsg.SET_HARDWARE_INFO_Response())
        self.cli = Controller()
        with patch("service_tool.hardware_info_tab.load_defaults", return_value=(self.board,)), \
             patch("service_tool.hardware_info_tab.HardwareOperations",
                   return_value=HardwareOperations(self.register)):
            self.tab = HardwareInfoTab(self.root, self.worker)
        self.root.update_idletasks()
        self.tab.set_connection(True, "usb")
        for variable, value in zip(self.tab._rows["MCU"], (
                self.values.serial, self.values.revision, self.values.manufacture_serial,
                self.values.firmware_behavior)):
            variable.set(value)

    def cleanup_files(self):
        for suffix in ("", "-journal", ".service-tool.guard.db", ".service-tool.guard.db-journal"):
            if os.path.exists(self.path + suffix):
                os.remove(self.path + suffix)

    def cleanup_tk(self):
        if self.root is None:
            return
        if hasattr(self, "worker"):
            self.worker.pending.clear()
        clear_tk_traces(self.root)
        self.root.destroy()
        self.tab = None
        self.cli = None
        self.root = None
        collect_tk_objects()

    def token(self):
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute("SELECT write_reservation FROM issued_serial WHERE \"ManufacturingSN\"=?",
                              (self.values.serial,)).fetchone()[0]

    def deliver(self):
        session, command = self.worker.pending.pop(0)
        result = command(self.cli)
        self.tab.apply_result(session, result)
        return result

    def test_denial_never_queues_set_or_changes_token(self):
        token = self.token()
        with patch("service_tool.hardware_info_tab.messagebox.askyesno", side_effect=[True, False]) as prompt:
            self.tab._start("update", [self.board])
            result = self.deliver()
        self.assertEqual(result.status, "confirmation_required")
        self.assertEqual(self.commands, [])
        self.assertEqual(self.worker.pending, [])
        self.assertEqual(self.token(), token)
        self.assertEqual(prompt.call_args_list[1].kwargs["default"], "no")

    def test_yes_rechecks_under_guard_and_rejects_changed_token(self):
        calls = 0
        def prompt(*_args, **_kwargs):
            nonlocal calls
            calls += 1
            if calls == 2:
                with self.register.operation_guard():
                    self.register.record_uncertain("MCU", self.values.serial)
            return True
        with patch("service_tool.hardware_info_tab.messagebox.askyesno", side_effect=prompt), \
             patch("service_tool.hardware_info_tab.messagebox.showerror"):
            self.tab._start("update", [self.board])
            self.assertEqual(self.deliver().status, "confirmation_required")
            latest = self.token()
            result = self.deliver()
        self.assertEqual(result.status, "failed")
        self.assertIn("changed after confirmation", result.detail)
        self.assertEqual(self.commands, [])
        self.assertEqual(self.token(), latest)

    def test_yes_reconciles_only_after_second_worker_operation(self):
        with patch("service_tool.hardware_info_tab.messagebox.askyesno", side_effect=[True, True]):
            self.tab._start("update", [self.board])
            self.assertEqual(self.deliver().status, "confirmation_required")
            self.assertEqual(self.commands, [])
            result = self.deliver()
        self.assertEqual(result.status, "assigned")
        self.assertEqual(self.commands, ["MC000001"])
        self.assertIsNone(self.token())


class UsbPortTest(unittest.TestCase):
    def setUp(self):
        self.opened = []
        self.writes = []
        opened, writes = self.opened, self.writes
        class FakeSerial:
            def __init__(self, *, port, timeout, write_timeout, **_kwargs):
                opened.append(port)
                self.port = port
                self.timeout = timeout
                self.write_timeout = write_timeout
                self.in_waiting = 0
                self.out_waiting = 0
            def write(self, payload):
                writes.append((self.port, bytes(payload)))
                return len(payload)
            def read(self, size):
                return b"x" * size
            def reset_input_buffer(self):
                pass
            def close(self):
                pass
        self.fake = FakeSerial

    def ports(self):
        return [SimpleNamespace(device="COM1"), SimpleNamespace(device="COM2")]

    def test_selected_nonfirst_port_is_only_opened_and_written(self):
        with patch("service_tool.usb_stream.list_ports.comports", return_value=self.ports()), \
             patch("service_tool.usb_stream.serial.Serial", self.fake):
            stream = SelectedUsbStream()
            stream.open(port="COM2")
            stream.set_read_timeout(1.5)
            self.assertEqual(stream._serial.timeout, 1.5)
            stream.write(b"x" * 64, 64)
            self.assertEqual(stream.read(2), b"xx")
            stream.close()
        self.assertEqual(self.opened, ["COM2"])
        self.assertEqual([port for port, _ in self.writes], ["COM2", "COM2"])
        self.assertEqual([len(data) for _, data in self.writes], [63, 1])

    def test_unchanged_timeouts_do_not_reconfigure_port(self):
        assignments = []
        class CountingSerial(self.fake):
            def __setattr__(self, name, value):
                if name in ("timeout", "write_timeout") and name in vars(self):
                    assignments.append((name, value))
                super().__setattr__(name, value)
        with patch("service_tool.usb_stream.list_ports.comports", return_value=self.ports()), \
             patch("service_tool.usb_stream.serial.Serial", CountingSerial):
            stream = SelectedUsbStream()
            stream.open(port="COM2")
            for _ in range(3):
                stream.set_read_timeout(SelectedUsbStream.DEFAULT_READ_TIMEOUT)
                stream.set_write_timeout(SelectedUsbStream.DEFAULT_WRITE_TIMEOUT)
            self.assertEqual(assignments, [])
            stream.set_read_timeout(0.5)
            stream.set_read_timeout(0.5)
            self.assertEqual(assignments, [("timeout", 0.5)])
            stream.close()

    def test_missing_or_unavailable_selection_opens_no_port(self):
        with patch("service_tool.usb_stream.list_ports.comports", return_value=self.ports()), \
             patch("service_tool.usb_stream.serial.Serial", self.fake), \
             patch("service_tool.digest_worker.list_serial_ports", return_value=[]):
            for port in ("", "COM3"):
                with self.subTest(port=port), self.assertRaises(ValueError):
                    SelectedUsbStream().open(port=port)
            with self.assertRaisesRegex(ValueError, "No MCU USB Serial Device"):
                _open_stream("usb", "", None, ".")
            with self.assertRaises(ValueError):
                _open_stream("invalid", "", "COM1", ".")
        self.assertEqual(self.opened, [])
        self.assertEqual(self.writes, [])

    def test_detect_usb_mcu_port_uses_first_match(self):
        with patch("service_tool.digest_worker.list_serial_ports",
                   return_value=["COM1  (USB Serial Device)", "COM2  (USB Serial Device)"]):
            self.assertEqual(detect_usb_mcu_port(), "COM1")

    def test_detect_usb_mcu_port_errors_when_missing(self):
        with patch("service_tool.digest_worker.list_serial_ports", return_value=[]):
            with self.assertRaisesRegex(ValueError, "No MCU USB Serial Device"):
                detect_usb_mcu_port()

    def test_detect_usb_mcu_port_darwin_selects_usbmodem_only(self):
        ports = [
            SimpleNamespace(device="/dev/cu.usbmodem00000000000011", description="n/a"),
            SimpleNamespace(device="/dev/cu.usbserial-B003G0IB", description="NGCT"),
            SimpleNamespace(device="/dev/cu.usbserial-AV0LTPR0", description="USB-RS485"),
        ]
        with patch("service_tool.digest_worker.platform.system", return_value="Darwin"), \
             patch("service_tool.digest_worker.list_ports.comports", return_value=ports):
            self.assertEqual(detect_usb_mcu_port(), "/dev/cu.usbmodem00000000000011")

    def test_detect_usb_mcu_port_darwin_excludes_usbserial(self):
        ports = [
            SimpleNamespace(device="/dev/cu.usbserial-B003G0IB", description="NGCT"),
            SimpleNamespace(device="/dev/cu.usbserial-AV0LTPR0", description="USB-RS485"),
        ]
        with patch("service_tool.digest_worker.platform.system", return_value="Darwin"), \
             patch("service_tool.digest_worker.list_ports.comports", return_value=ports):
            with self.assertRaisesRegex(ValueError, "No MCU USB Serial Device"):
                detect_usb_mcu_port()

    def test_detect_usb_mcu_port_linux_matches_cdc_description(self):
        ports = [
            SimpleNamespace(device="/dev/ttyACM0", description="STM32 Virtual COM Port CDC"),
            SimpleNamespace(device="/dev/ttyUSB0", description="FTDI USB Serial Device"),
        ]
        with patch("service_tool.digest_worker.platform.system", return_value="Linux"), \
             patch("service_tool.digest_worker.list_ports.comports", return_value=ports):
            self.assertEqual(detect_usb_mcu_port(), "/dev/ttyACM0")
        ftdi_only = [SimpleNamespace(device="/dev/ttyUSB0", description="FTDI USB Serial Device")]
        with patch("service_tool.digest_worker.platform.system", return_value="Linux"), \
             patch("service_tool.digest_worker.list_ports.comports", return_value=ftdi_only):
            with self.assertRaisesRegex(ValueError, "No MCU USB Serial Device"):
                detect_usb_mcu_port()

    def test_detect_usb_mcu_port_windows_matches_usb_serial_device(self):
        ports = [
            SimpleNamespace(device="COM3", description="USB Serial Device (COM3)"),
            SimpleNamespace(device="COM4", description="USB Serial Port"),
        ]
        with patch("service_tool.digest_worker.platform.system", return_value="Windows"), \
             patch("service_tool.digest_worker.list_ports.comports", return_value=ports):
            self.assertEqual(detect_usb_mcu_port(), "COM3")

    class _FakeComport:
        """ListPortInfo-like object sortable by ``device`` (``sorted(comports())``)."""

        def __init__(self, **kwargs):
            for key, value in kwargs.items():
                setattr(self, key, value)

        def __lt__(self, other):
            return self.device < other.device

    @classmethod
    def _fake_comport(cls, **kwargs):
        return cls._FakeComport(**kwargs)

    @staticmethod
    def _d2xx_ngct_module(serial=b"B003G0IB", device_id=0x04036001):
        """Fake ftd2xx module with one NGCT device (description exact match)."""
        ftdi = MagicMock()
        ftdi.createDeviceInfoList.return_value = 1
        ftdi.getDeviceInfoDetail.return_value = {
            "description": b"NGCT",
            "serial": serial,
            "id": device_id,
        }
        return ftdi

    def _run_find_mcu_debug_port(self, system, ports, *, ftdi):
        with patch.dict(sys.modules, {"ftd2xx": ftdi}), \
             patch("cli_motor_controller_bin.platform.system", return_value=system), \
             patch("cli_motor_controller_bin.list_ports.comports", return_value=ports):
            return BinaryMotorController.find_mcu_debug_port()

    def test_find_mcu_debug_port_d2xx_correlates_darwin_device(self):
        ports = [
            self._fake_comport(
                device="/dev/cu.usbmodem00000000000011",
                description="n/a",
                product=None,
                serial_number=None,
                hwid="",
                name=None,
            ),
            self._fake_comport(
                device="/dev/cu.usbserial-B003G0IB",
                description="NGCT",
                product="NGCT",
                serial_number="B003G0IB",
                hwid="USB VID:PID=0403:6001 SER=B003G0IB",
                name="cu.usbserial-B003G0IB",
            ),
            self._fake_comport(
                device="/dev/cu.usbserial-AV0LTPR0",
                description="USB-RS485",
                product="USB-RS485",
                serial_number="AV0LTPR0",
                # Unrelated FTDI node: different serial; omit shared VID:PID so
                # correlation cannot treat RS485 as the NGCT VCP.
                hwid="USB VID:PID=0403:6015 SER=AV0LTPR0",
                name="cu.usbserial-AV0LTPR0",
            ),
        ]
        found = self._run_find_mcu_debug_port("Darwin", ports, ftdi=self._d2xx_ngct_module())
        self.assertEqual(found, "/dev/cu.usbserial-B003G0IB")
        self.assertNotEqual(found, "/dev/cu.usbserial-AV0LTPR0")

    def test_find_mcu_debug_port_d2xx_correlates_windows_com_name(self):
        ports = [
            self._fake_comport(
                device="COM9",
                description="NGCT",
                product="NGCT",
                serial_number="B003G0IB",
                hwid="USB VID:PID=0403:6001 SER=B003G0IB",
                name="COM9",
            ),
            self._fake_comport(
                device="COM8",
                description="USB-RS485",
                product="USB-RS485",
                serial_number="AV0LTPR0",
                hwid="USB VID:PID=0403:6015 SER=AV0LTPR0",
                name="COM8",
            ),
        ]
        found = self._run_find_mcu_debug_port("Windows", ports, ftdi=self._d2xx_ngct_module())
        self.assertEqual(found, "COM9")
        self.assertNotEqual(found, "COM8")

    def test_find_mcu_debug_port_d2xx_rejects_serial_match_without_ngct_description(self):
        """Serial-correlated VCP with product NGCT but description USB-RS485 must not select."""
        ports = [
            self._fake_comport(
                device="/dev/cu.usbserial-B003G0IB",
                description="USB-RS485",
                product="NGCT",
                serial_number="B003G0IB",
                hwid="USB VID:PID=0403:6001 SER=B003G0IB",
                name="cu.usbserial-B003G0IB",
            ),
        ]
        with self.assertRaisesRegex(ValueError, r"D2xxHelper|no VCP serial node"):
            self._run_find_mcu_debug_port("Darwin", ports, ftdi=self._d2xx_ngct_module())

    def test_find_mcu_debug_port_windows_generic_ftdi_description(self):
        ports = [
            self._fake_comport(
                device="COM3", name="COM3",
                description="Intel(R) Active Management Technology - SOL (COM3)",
                serial_number=None, hwid="PCI\\VEN_8086&DEV_7A6B",
            ),
            self._fake_comport(
                device="COM4", name="COM4",
                description="USB Serial Device (COM4)",
                serial_number="0000000000001",
                hwid="USB VID:PID=0000:0002 SER=0000000000001",
            ),
            self._fake_comport(
                device="COM5", name="COM5",
                description="USB Serial Port (COM5)",
                serial_number="AV0LTPR0A",
                hwid="USB VID:PID=0403:6001 SER=AV0LTPR0A",
            ),
            self._fake_comport(
                device="COM26", name="COM26",
                description="USB Serial Port (COM26)",
                serial_number="B003G0IBA",
                hwid="USB VID:PID=0403:6001 SER=B003G0IBA",
            ),
        ]
        self.assertEqual(
            self._run_find_mcu_debug_port("Windows", ports, ftdi=self._d2xx_ngct_module()),
            "COM26",
        )

    def test_find_mcu_debug_port_windows_generic_requires_serial_and_vid_pid(self):
        for serial, hwid in (
            ("AV0LTPR0A", "USB VID:PID=0403:6001 SER=AV0LTPR0A"),
            ("B003G0IBA", "USB VID:PID=0000:0002 SER=B003G0IBA"),
            ("B003G0IBA", "PCI\\B003G0IBA"),
            ("B003G0IBAX", "USB VID:PID=0403:6001 SER=B003G0IBAX"),
            (None, "USB VID:PID=0403:6001 SER=B003G0IBAX"),
        ):
            with self.subTest(serial=serial, hwid=hwid):
                ports = [self._fake_comport(
                    device="COM26", name="COM26",
                    description="USB Serial Port (COM26)",
                    serial_number=serial, hwid=hwid,
                )]
                with self.assertRaises(ValueError):
                    self._run_find_mcu_debug_port(
                        "Windows", ports, ftdi=self._d2xx_ngct_module()
                    )

    def test_find_mcu_debug_port_windows_generic_exact_or_hwid_serial(self):
        for serial in ("B003G0IB", None):
            with self.subTest(serial=serial):
                ports = [self._fake_comport(
                    device="COM26", name="COM26", description="USB Serial Port",
                    serial_number=serial,
                    hwid="USB VID:PID=0403:6001 SER=B003G0IBA",
                )]
                self.assertEqual(
                    self._run_find_mcu_debug_port(
                        "Windows", ports, ftdi=self._d2xx_ngct_module()
                    ),
                    "COM26",
                )

    def test_find_mcu_debug_port_empty_or_import_error_falls_back_to_ngct_on_darwin(self):
        """Empty D2XX / ImportError on Darwin → pyserial exact NGCT description."""
        ngct_looking_ports = [
            self._fake_comport(
                device="/dev/cu.usbserial-B003G0IB",
                description="NGCT",
                product="NGCT",
                serial_number="B003G0IB",
                hwid="USB VID:PID=0403:6001 SER=B003G0IB",
                name="cu.usbserial-B003G0IB",
            ),
        ]
        # ImportError: ftd2xx unavailable — Darwin/Linux pyserial exact-NGCT fallback.
        with patch.dict(sys.modules, {"ftd2xx": None}), \
             patch("cli_motor_controller_bin.platform.system", return_value="Darwin"), \
             patch("cli_motor_controller_bin.list_ports.comports", return_value=ngct_looking_ports):
            self.assertEqual(
                BinaryMotorController.find_mcu_debug_port(),
                "/dev/cu.usbserial-B003G0IB",
            )
        # D2XX present but no NGCT devices — same Darwin fallback.
        empty = MagicMock()
        empty.createDeviceInfoList.return_value = 0
        self.assertEqual(
            self._run_find_mcu_debug_port("Darwin", ngct_looking_ports, ftdi=empty),
            "/dev/cu.usbserial-B003G0IB",
        )

    def test_find_mcu_debug_port_empty_d2xx_fallback_requires_exact_ngct_description(self):
        """Darwin/Linux empty-D2XX fallback: product NGCT alone must not match."""
        product_only = [
            self._fake_comport(
                device="/dev/cu.usbserial-B003G0IB",
                description="USB Serial",
                product="NGCT",
                serial_number="B003G0IB",
                hwid="USB VID:PID=0403:6001 SER=B003G0IB",
                name="cu.usbserial-B003G0IB",
            ),
        ]
        exact_description = [
            self._fake_comport(
                device="/dev/cu.usbserial-B003G0IB",
                description="NGCT",
                product="NGCT",
                serial_number="B003G0IB",
                hwid="USB VID:PID=0403:6001 SER=B003G0IB",
                name="cu.usbserial-B003G0IB",
            ),
        ]
        empty = MagicMock()
        empty.createDeviceInfoList.return_value = 0
        for system in ("Darwin", "Linux"):
            with self.subTest(system=system, case="product_only"):
                self.assertEqual(
                    self._run_find_mcu_debug_port(system, product_only, ftdi=empty),
                    "",
                )
            with self.subTest(system=system, case="exact_description"):
                self.assertEqual(
                    self._run_find_mcu_debug_port(system, exact_description, ftdi=empty),
                    "/dev/cu.usbserial-B003G0IB",
                )

    def test_find_mcu_debug_port_empty_d2xx_returns_empty_on_windows(self):
        """Windows has no pyserial NGCT fallback when D2XX is empty or missing."""
        ngct_looking_ports = [
            self._fake_comport(
                device="COM9",
                description="NGCT",
                product="NGCT",
                serial_number="B003G0IB",
                hwid="USB VID:PID=0403:6001 SER=B003G0IB",
                name="COM9",
            ),
        ]
        with patch.dict(sys.modules, {"ftd2xx": None}), \
             patch("cli_motor_controller_bin.platform.system", return_value="Windows"), \
             patch("cli_motor_controller_bin.list_ports.comports", return_value=ngct_looking_ports):
            self.assertEqual(BinaryMotorController.find_mcu_debug_port(), "")
        empty = MagicMock()
        empty.createDeviceInfoList.return_value = 0
        self.assertEqual(
            self._run_find_mcu_debug_port("Windows", ngct_looking_ports, ftdi=empty),
            "",
        )

    def test_find_mcu_debug_port_d2xx_ngct_without_vcp_raises(self):
        ftdi = self._d2xx_ngct_module()
        rs485_only = [
            self._fake_comport(
                device="/dev/cu.usbserial-AV0LTPR0",
                description="USB-RS485",
                product="USB-RS485",
                serial_number="AV0LTPR0",
                hwid="USB VID:PID=0403:6015 SER=AV0LTPR0",
                name="cu.usbserial-AV0LTPR0",
            ),
        ]
        # Same FTDI chip family as NGCT (0403:6001) but different serial — must
        # not correlate by VID:PID alone (real user bug: picked RS485 AV0LTPR0).
        rs485_same_vid_pid = [
            self._fake_comport(
                device="/dev/cu.usbserial-AV0LTPR0",
                description="USB-RS485",
                product="USB-RS485",
                serial_number="AV0LTPR0",
                hwid="USB VID:PID=0403:6001 SER=AV0LTPR0",
                name="cu.usbserial-AV0LTPR0",
            ),
        ]
        for ports in ([], rs485_only, rs485_same_vid_pid):
            with self.subTest(ports=[p.device for p in ports] if ports else []):
                with self.assertRaisesRegex(ValueError, r"D2xxHelper|no VCP serial node"):
                    self._run_find_mcu_debug_port("Darwin", ports, ftdi=ftdi)

    def test_detect_usb_debug_port_propagates_no_vcp_value_error(self):
        ftdi = self._d2xx_ngct_module()
        with patch.dict(sys.modules, {"ftd2xx": ftdi}), \
             patch("cli_motor_controller_bin.platform.system", return_value="Darwin"), \
             patch("cli_motor_controller_bin.list_ports.comports", return_value=[]):
            with self.assertRaisesRegex(ValueError, r"D2xxHelper|no VCP serial node"):
                detect_usb_debug_port()

    def test_detect_usb_debug_port_empty_find_raises_missing_message(self):
        with patch(
            "service_tool.digest_worker.BinaryMotorController.find_mcu_debug_port",
            return_value="",
        ):
            with self.assertRaisesRegex(ValueError, "No MCU FTDI NGCT debug port found"):
                detect_usb_debug_port()

    def test_preflight_usb_requires_debug_port(self):
        with patch("service_tool.digest_worker.detect_usb_mcu_port", return_value="COM1"), \
             patch("service_tool.digest_worker.detect_usb_debug_port",
                   side_effect=ValueError("No MCU FTDI NGCT debug port found")):
            with self.assertRaisesRegex(ValueError, "debug port"):
                preflight_usb_ports()

    def test_parse_tcp_endpoint_and_args(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from service_tool.app import TOOL_VERSION, default_output_dir
        from service_tool.serial_allocator import default_db_dir

        self.assertEqual(parse_tcp_endpoint("192.168.1.1:500"), ("192.168.1.1", "500"))
        with self.assertRaises(Exception):
            parse_tcp_endpoint("no-port")
        with TemporaryDirectory() as tmp:
            out = str(Path(tmp) / "out")
            db = str(Path(tmp) / "db")
            with patch("service_tool.app.preflight_usb_ports", return_value=("COM1", "COM9")):
                usb = parse_args(["--output_dir", out, "--db_dir", db])
            self.assertEqual(usb.connection, ConnectionConfig("usb", port="COM1", debug_port="COM9"))
            self.assertEqual(usb.output_dir, out)
            self.assertEqual(usb.db_dir, db)
            self.assertTrue((Path(db) / "hardware_info_defaults.json").is_file())
            self.assertTrue((Path(db) / "plot_config.json").is_file())
            self.assertTrue((Path(db) / "protocol_library.json").is_file())
            (Path(db) / "plot_config.json").unlink()
            with patch("service_tool.app.preflight_usb_ports", return_value=("COM1", "COM9")):
                parse_args(["--output_dir", out, "--db_dir", db])
            self.assertTrue((Path(db) / "plot_config.json").is_file())
            tcp = parse_args(["--tcp", "127.0.0.1:5555", "--output_dir", out, "--db_dir", db])
            self.assertEqual(tcp.connection, ConnectionConfig("tcp", host="127.0.0.1", port="5555", debug_port="5556"))
        with TemporaryDirectory() as home:
            home_path = Path(home)
            expected_out = str(home_path / "actargo_service_tool" / TOOL_VERSION)
            expected_db = str(home_path / "actargo_service_tool" / "db")
            with patch("service_tool.app.Path.home", return_value=home_path), \
                 patch("service_tool.serial_allocator.os.path.expanduser", return_value=str(home_path)), \
                 patch("service_tool.app.preflight_usb_ports", return_value=("COM1", "COM9")):
                self.assertEqual(default_output_dir(), expected_out)
                self.assertEqual(default_db_dir(), expected_db)
                launch = parse_args([])
            self.assertEqual(launch.output_dir, expected_out)
            self.assertEqual(launch.db_dir, expected_db)
            self.assertTrue((Path(launch.db_dir) / "hardware_info_defaults.json").is_file())
            self.assertTrue((Path(launch.db_dir) / "plot_config.json").is_file())
            self.assertTrue((Path(launch.db_dir) / "protocol_library.json").is_file())
            # Existing defaults files are not overwritten.
            dest = Path(launch.db_dir) / "hardware_info_defaults.json"
            dest.write_text('{"boards":[]}', encoding="utf-8")
            plot_dest = Path(launch.db_dir) / "plot_config.json"
            plot_dest.write_text('{"graphs":[]}', encoding="utf-8")
            lib_dest = Path(launch.db_dir) / "protocol_library.json"
            lib_dest.write_text('[]', encoding="utf-8")
            with patch("service_tool.app.Path.home", return_value=home_path), \
                 patch("service_tool.serial_allocator.os.path.expanduser", return_value=str(home_path)), \
                 patch("service_tool.app.preflight_usb_ports", return_value=("COM1", "COM9")):
                parse_args([])
            self.assertEqual(dest.read_text(encoding="utf-8"), '{"boards":[]}')
            self.assertEqual(plot_dest.read_text(encoding="utf-8"), '{"graphs":[]}')
            self.assertEqual(lib_dest.read_text(encoding="utf-8"), '[]')

    def test_seed_reads_pyinstaller_package_data(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from service_tool.app import ensure_db_dir

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            meipass = root / "_MEI"
            pkg = meipass / "service_tool" / "defaults"
            pkg.mkdir(parents=True)
            (pkg / "hardware_info_defaults.json").write_text('{"boards":["from-exe"]}', encoding="utf-8")
            (pkg / "plot_config_default.json").write_text('{"x":"from-exe"}', encoding="utf-8")
            (pkg / "protocol_library_default.json").write_text('[{"name":"x","protocol":"inject_arm 0,1,1,1,1 0,0,0 0,0,0 0,0,0 0,0,0 0,0,0 0,0,0"}]', encoding="utf-8")
            db = root / "db"
            with patch("service_tool.app.sys.frozen", True, create=True), \
                 patch("service_tool.app.sys._MEIPASS", str(meipass), create=True):
                ensure_db_dir(str(db))
            self.assertEqual((db / "hardware_info_defaults.json").read_text(encoding="utf-8"),
                             '{"boards":["from-exe"]}')
            self.assertEqual((db / "plot_config.json").read_text(encoding="utf-8"),
                             '{"x":"from-exe"}')
            self.assertIn('"name":"x"', (db / "protocol_library.json").read_text(encoding="utf-8"))

    def test_usb_debug_stream_opens_resolved_port(self):
        worker = DigestWorker(".")
        opened = []
        cli = SimpleNamespace(
            open_debug_stream=lambda stream_type, host, port, output_dir=None: opened.append(
                (stream_type, host, port, output_dir)) or SimpleNamespace(set_read_timeout=lambda *_a: None),
            get_output_dir=lambda: ".",
        )
        worker._start_debug_stream(cli, "usb", "", None, "COM9")
        self.assertEqual(opened, [("usb", "", "COM9", ".")])
        worker._stop_debug_stream()

    def test_tcp_debug_stream_uses_binary_port_plus_one(self):
        worker = DigestWorker(".")
        opened = []
        cli = SimpleNamespace(
            open_debug_stream=lambda stream_type, host, port, output_dir=None: opened.append(
                (stream_type, host, port, output_dir)) or SimpleNamespace(set_read_timeout=lambda *_a: None),
            get_output_dir=lambda: ".",
        )
        worker._start_debug_stream(cli, "tcp", "127.0.0.1", "500", None)
        self.assertEqual(opened, [("tcp", "127.0.0.1", "501", ".")])
        worker._stop_debug_stream()

    def test_serial_logging_preserves_timeout_and_records_traffic(self):
        log = io.StringIO()
        open_mock = MagicMock(return_value=log)
        with patch("service_tool.usb_stream.list_ports.comports", return_value=self.ports()), \
             patch("service_tool.usb_stream.serial.Serial", self.fake), \
             patch("builtins.open", open_mock):
            stream = SelectedUsbStream()
            stream.open(port="COM2", output_dir=".")
            stream.set_read_timeout(0.7)
            stream.write(b"abc", 3)
            stream.read(1)
            self.assertEqual(stream._serial.timeout, 0.7)
            body = log.getvalue()
            # Binary MCU USB stream must remain hex (FTDI debug log is text/repr).
            self.assertIn("write 616263", body)
            self.assertIn("read 1->1", body)
            self.assertNotIn("write 'abc'", body)
            log_path = open_mock.call_args.args[0]
            self.assertRegex(os.path.basename(log_path), r"^mcu_serial_log_\d{8}_\d{6}\.txt$")
            stream.close()

    def test_ftdi_debug_stream_logs_non_empty_traffic(self):
        log = io.StringIO()
        open_mock = MagicMock(return_value=log)
        with patch("cli_motor_controller_bin.serial.Serial", self.fake), \
             patch("builtins.open", open_mock):
            stream = McuDebugUsbStream()
            stream.open(port="COM9", output_dir=".")
            stream.set_read_timeout(0.05)
            stream.write(b"HELP\r", 5)
            serial_port = stream._McuUsbStream__serial_port
            serial_port.read = MagicMock(side_effect=[b"ok\r\n", b"", b"\xffOK"])
            self.assertEqual(stream.read(4096, wanted_exception_on_error=False), b"ok\r\n")
            self.assertEqual(stream.read(4096, wanted_exception_on_error=False), b"")
            self.assertEqual(stream.read(4096, wanted_exception_on_error=False), b"\xffOK")
            self.assertEqual(serial_port.timeout, 0.05)
            body = log.getvalue()
            self.assertIn("Opened FTDI debug port COM9", body)
            # Readable UTF-8/repr text — not hex dumps (binary MCU log stays hex).
            self.assertIn("write 'HELP\\r' -> 5", body)
            self.assertIn("read 4096->4: 'ok\\r\\n'", body)
            self.assertNotIn("48454c500d", body)
            self.assertNotIn("6f6b0d0a", body)
            self.assertNotIn("read 4096->0", body)
            # Invalid UTF-8 must not crash logging; replacement chars via repr.
            self.assertIn("\ufffdOK", body)
            self.assertNotIn("ff4f4b", body)
            log_path = open_mock.call_args.args[0]
            self.assertRegex(os.path.basename(log_path), r"^mcu_debug_serial_log_\d{8}_\d{6}\.txt$")
            stream.close()


class DebugConsoleRxTest(unittest.TestCase):
    def test_debug_reader_logs_and_queues_ftdi_rx(self):
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as tmp:
            worker = DigestWorker(tmp)
            chunks = [b"line1\r\n", b"line2\r\n", b""]

            class FakeStream:
                def __init__(self):
                    self._i = 0

                def set_read_timeout(self, _timeout):
                    return None

                def read(self, _n, wanted_exception_on_error=False):
                    if self._i >= len(chunks):
                        worker._stop.set()
                        return b""
                    data = chunks[self._i]
                    self._i += 1
                    return data

                def write(self, data, n, need_flush=False):
                    return n

                def close(self):
                    return None

            stream = FakeStream()
            cli = SimpleNamespace(
                open_debug_stream=lambda *args, **kwargs: stream,
                get_output_dir=lambda: tmp,
            )
            worker._start_debug_stream(cli, "usb", "", None, "COM9")
            deadline = time.monotonic() + 2.0
            texts = []
            log_path = None
            while time.monotonic() < deadline and len(texts) < 2:
                try:
                    kind, payload = worker.ui_queue.get(timeout=0.05)
                except queue.Empty:
                    continue
                if kind == "debug_log":
                    log_path = payload
                elif kind == "debug":
                    texts.append(payload)
            worker._stop.set()
            worker._stop_debug_stream()
            self.assertEqual(texts, ["line1\r\n", "line2\r\n"])
            self.assertIsNotNone(log_path)
            self.assertTrue(os.path.isfile(log_path))
            self.assertEqual(Path(log_path).read_bytes(), b"line1\r\nline2\r\n")

    def test_send_debug_text_appends_tx_to_console_log(self):
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as tmp:
            worker = DigestWorker(tmp)
            writes = []

            class FakeStream:
                def set_read_timeout(self, _timeout):
                    return None

                def read(self, _n, wanted_exception_on_error=False):
                    worker._stop.set()
                    return b""

                def write(self, data, n, need_flush=False):
                    writes.append(bytes(data[:n]))
                    return n

                def close(self):
                    return None

            cli = SimpleNamespace(
                open_debug_stream=lambda *args, **kwargs: FakeStream(),
                get_output_dir=lambda: tmp,
            )
            worker._start_debug_stream(cli, "usb", "", None, "COM9")
            deadline = time.monotonic() + 2.0
            log_path = None
            while time.monotonic() < deadline and log_path is None:
                try:
                    kind, payload = worker.ui_queue.get(timeout=0.05)
                except queue.Empty:
                    continue
                if kind == "debug_log":
                    log_path = payload
            worker.send_debug_text("STATUS")
            worker._stop.set()
            worker._stop_debug_stream()
            self.assertEqual(writes, [b"STATUS\r"])
            self.assertIsNotNone(log_path)
            self.assertIn("TX: STATUS\n", Path(log_path).read_text(encoding="utf-8"))


class DigestLogRotateTest(unittest.TestCase):
    def test_new_digest_file_closes_current_and_opens_another(self):
        worker = DigestWorker(".")
        existing = set()

        def full_path(name):
            return os.path.join(".", name)

        cli = SimpleNamespace(get_output_full_path=full_path)
        created = []

        class FakeLogger:
            def __init__(self, path):
                created.append(path)
                existing.add(path)
                self.closed = False

            def close(self):
                self.closed = True

        with patch("service_tool.digest_worker.DigestLogger", FakeLogger), \
             patch("service_tool.digest_worker.os.path.exists", side_effect=lambda p: p in existing):
            first = worker._sync_logger(cli, None)
            self.assertEqual(len(created), 1)
            worker.new_digest_file()
            second = worker._sync_logger(cli, first)
            self.assertTrue(first.closed)
            self.assertIsNot(first, second)
            self.assertEqual(len(created), 2)
            self.assertNotEqual(created[0], created[1])
            paths = []
            while True:
                try:
                    msg = worker.ui_queue.get_nowait()
                except queue.Empty:
                    break
                if msg[0] == "digest_log":
                    paths.append(msg[1])
            self.assertEqual(paths, created)


class HandshakePersistenceTest(unittest.TestCase):
    def setUp(self):
        self.path = "service_usb_state_" + uuid.uuid4().hex + ".db"
        self.paths = [self.path, self.path + ".shared"]
        self.workers = []
        self.children = []
        self.addCleanup(self.cleanup_files)
        self.addCleanup(self.stop_workers)
        provision_recovered_test_journal(self.path)
        provision_recovered_test_journal(self.path + ".shared")

    def cleanup_files(self):
        require_workers_stopped(self.workers)
        if any(child.poll() is None for child in self.children):
            raise AssertionError("Child is still running; refusing to remove its test files")
        for base in self.paths:
            for suffix in ("", "-journal", "-wal", "-shm", ".lock.sqlite3",
                           ".lock.sqlite3-journal"):
                if os.path.exists(base + suffix):
                    os.remove(base + suffix)

    def stop_workers(self):
        stop_workers(self.workers)

    def worker(self):
        worker = DigestWorker(".", handshake_path=self.path)
        worker._start_debug_stream = lambda *_args: None
        worker._stop_debug_stream = lambda: None
        self.workers.append(worker)
        return worker

    def pending(self):
        journal = UsbHandshakeJournal(self.path)
        with journal.locked():
            return journal.pending()

    def crash_handshake_process(self):
        code = """
import os, sys
from unittest.mock import patch
from service_tool.digest_worker import DigestWorker
class Stream:
    def close(self): pass
class Controller:
    def __init__(self, *args): pass
    def send_set_service_mode(self, cmd): os._exit(47)
worker = DigestWorker(".", handshake_path=sys.argv[1])
with patch("service_tool.digest_worker._open_stream", return_value=Stream()), \\
     patch("service_tool.digest_worker.BinaryMotorController", Controller):
    worker.connect("usb", "", "COM2")
    worker._thread.join(timeout=15)
os._exit(48)
"""
        scripts = Path(__file__).resolve().parents[1]
        env = os.environ.copy()
        env["PYTHONPATH"] = os.pathsep.join((str(scripts), str(scripts / "service_tool"), env.get("PYTHONPATH", "")))
        child = subprocess.run([sys.executable, "-B", "-c", code, self.path], env=env, timeout=20)
        self.assertEqual(child.returncode, 47)

    def test_crash_and_renumbering_require_attestation_before_any_open(self):
        self.crash_handshake_process()
        token, old_port = self.pending()
        self.assertTrue(token)
        self.assertEqual(old_port, "COM2")
        shared = UsbHandshakeJournal(self.path + ".shared")
        with shared.locked():
            shared_token, shared_port = shared.pending()
        self.assertTrue(shared_token)
        self.assertEqual(shared_port, "COM2")
        worker = self.worker()
        opened = []
        class Controller:
            def __init__(self, *_args):
                pass
            def send_set_service_mode(self, cmd):
                opened.append("SET_SERVICE_MODE")
                return reply(Result.RESULT_INVALID_COMMAND, McuResponseMsg.SET_SERVICE_MODE_Response())
            def update_digest(self, **_kwargs):
                # None avoids an immediate digest-log path that would tear down the
                # session before hardware_session_active can be observed.
                return None
            def get_output_full_path(self, name):
                return name
        with patch("service_tool.digest_worker._open_stream",
                   side_effect=lambda *args: opened.append(args[2]) or SimpleNamespace(close=lambda: None)), \
             patch("service_tool.digest_worker.BinaryMotorController", Controller), worker_scope(worker):
            worker.connect("usb", "", "COM7")
            recovery = wait_worker_event(worker, "usb_recovery_required", session=worker.session)
            join_worker(worker)
            self.assertEqual(recovery[2:], ((token, shared_token), "COM2"))
            self.assertEqual(opened, [])
            self.assertEqual(self.pending(), (token, "COM2"))
            worker.attest_usb_recovery("wrong-token")
            worker.connect("usb", "", "COM7")
            wait_worker_event(worker, "usb_recovery_required", session=worker.session)
            join_worker(worker)
            self.assertEqual(opened, [])
            worker.attest_usb_recovery((token, shared_token))
            worker.connect("usb", "", "COM7")
            status = wait_worker_event(worker, "status")
            self.assertTrue(status[1], status[2])
            self.assertTrue(worker.hardware_session_active(worker.session))
            self.assertFalse(worker.service_mode_verified)
            self.assertEqual(opened[:2], ["COM7", "SET_SERVICE_MODE"])
            self.assertEqual(self.pending(), (None, None))

    def test_shared_register_marker_blocks_another_machine_store(self):
        self.crash_handshake_process()
        machine_b = self.path + ".machine-b"
        self.paths.append(machine_b)
        provision_recovered_test_journal(machine_b)
        worker = DigestWorker(".", handshake_path=machine_b,
                              shared_handshake_path_override=self.path + ".shared")
        self.workers.append(worker)
        with patch("service_tool.digest_worker._open_stream") as opened, worker_scope(worker):
            worker.connect("usb", "", "COM7")
            event = wait_worker_event(worker, "usb_recovery_required", session=worker.session)
            join_worker(worker)
        opened.assert_not_called()
        self.assertIsNone(event[2][0])
        self.assertTrue(event[2][1])
        self.assertEqual(event[3], "COM2")

    def test_machine_marker_blocks_another_register_store(self):
        self.crash_handshake_process()
        shared_b = self.path + ".other-register"
        self.paths.append(shared_b)
        provision_recovered_test_journal(shared_b)
        worker = DigestWorker(".", handshake_path=self.path, shared_handshake_path_override=shared_b)
        self.workers.append(worker)
        with patch("service_tool.digest_worker._open_stream") as opened, worker_scope(worker):
            worker.connect("usb", "", "COM7")
            event = wait_worker_event(worker, "usb_recovery_required", session=worker.session)
            join_worker(worker)
        opened.assert_not_called()
        self.assertTrue(event[2][0])
        self.assertIsNone(event[2][1])

    def test_marker_write_error_sends_no_handshake(self):
        worker = self.worker()
        opened = []
        class Controller:
            def __init__(self, *_args):
                pass
            def send_set_service_mode(self, cmd):
                opened.append("SET")
        with patch("service_tool.digest_worker._open_stream", return_value=SimpleNamespace(close=lambda: None)), \
             patch("service_tool.digest_worker.BinaryMotorController", Controller), \
             patch.object(worker._handshake_journal, "begin", side_effect=UsbHandshakeError("disk error")), \
             worker_scope(worker):
            worker.connect("usb", "", "COM2")
            join_worker(worker)
        self.assertEqual(opened, [])
        self.assertFalse(worker.hardware_session_active(worker.session))

    def test_invalid_state_file_fails_before_opening_any_port(self):
        with open(self.path, "wb") as file:
            file.write(b"not a sqlite database")
        worker = self.worker()
        with patch("service_tool.digest_worker._open_stream") as opened, worker_scope(worker):
            worker.connect("usb", "", "COM2")
            join_worker(worker)
        opened.assert_not_called()
        self.assertFalse(worker.hardware_session_active(worker.session))
        with open(self.path, "rb") as file:
            self.assertEqual(file.read(), b"not a sqlite database")

    def test_missing_state_file_with_existing_lock_fails_closed(self):
        journal = UsbHandshakeJournal(self.path)
        with journal.locked():
            journal.begin("COM2")
        saved = self.path + ".saved"
        os.rename(self.path, saved)
        self.paths.append(saved)
        worker = self.worker()
        with patch("service_tool.digest_worker._open_stream") as opened, worker_scope(worker):
            worker.connect("usb", "", "COM7")
            join_worker(worker)
        opened.assert_not_called()
        self.assertFalse(worker.hardware_session_active(worker.session))
        self.assertFalse(os.path.exists(self.path))

    def test_cross_process_handshake_lock_blocks_other_ports_before_open(self):
        code = """
import sys
from types import SimpleNamespace
from unittest.mock import patch
from pycli import McuResponseMsg, Result
from service_tool.digest_worker import DigestWorker
class Controller:
    def __init__(self, *args): pass
    def send_set_service_mode(self, cmd):
        print("IN_FLIGHT", flush=True)
        sys.stdin.readline()
        return SimpleNamespace(result=Result.RESULT_OK, data=McuResponseMsg.SET_SERVICE_MODE_Response())
    def update_digest(self, **kwargs): return object()
worker = DigestWorker(".", handshake_path=sys.argv[1])
worker._start_debug_stream = lambda *args: None
with patch("service_tool.digest_worker._open_stream", return_value=SimpleNamespace(close=lambda: None)), \\
     patch("service_tool.digest_worker.BinaryMotorController", Controller):
    worker.connect("usb", "", "COM2")
    while not worker.hardware_session_active(worker.session) and worker.connected:
        import time
        time.sleep(0.01)
    worker.request_disconnect()
    worker._thread.join(timeout=10)
"""
        scripts = Path(__file__).resolve().parents[1]
        env = os.environ.copy()
        env["PYTHONPATH"] = os.pathsep.join((str(scripts), str(scripts / "service_tool"), env.get("PYTHONPATH", "")))
        child = subprocess.Popen([sys.executable, "-B", "-u", "-c", code, self.path], stdin=subprocess.PIPE,
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env)
        self.children.append(child)
        lines = queue.Queue()
        reader = threading.Thread(target=lambda: [lines.put(line.strip()) for line in child.stdout], daemon=True)
        reader.start()
        def cleanup():
            if child.poll() is None:
                try:
                    child.stdin.write("continue\n")
                    child.stdin.flush()
                except (BrokenPipeError, OSError):
                    pass
                child.wait(timeout=10)
            child.stdin.close()
            reader.join(timeout=5)
            child.stdout.close()
        self.addCleanup(cleanup)
        self.assertEqual(lines.get(timeout=10), "IN_FLIGHT")
        worker = self.worker()
        with patch("service_tool.digest_worker._open_stream") as opened, worker_scope(worker):
            worker.connect("usb", "", "COM7")
            join_worker(worker)
        opened.assert_not_called()
        self.assertFalse(worker.hardware_session_active(worker.session))
        child.stdin.write("continue\n")
        child.stdin.flush()
        self.assertEqual(child.wait(timeout=10), 0)
        self.assertEqual(self.pending(), (None, None))

    def test_marker_clear_error_stops_before_digest_and_keeps_marker(self):
        worker = self.worker()
        calls = []
        class Controller:
            def __init__(self, *_args):
                pass
            def send_set_service_mode(self, cmd):
                calls.append("SET")
                return reply(data=McuResponseMsg.SET_SERVICE_MODE_Response())
            def update_digest(self, **_kwargs):
                calls.append("DIGEST")
        with patch("service_tool.digest_worker._open_stream", return_value=SimpleNamespace(close=lambda: None)), \
             patch("service_tool.digest_worker.BinaryMotorController", Controller), \
             patch.object(worker._handshake_journal, "complete", side_effect=UsbHandshakeError("disk error")), \
             worker_scope(worker):
            worker.connect("usb", "", "COM2")
            join_worker(worker)
        self.assertEqual(calls, ["SET"])
        self.assertIsNotNone(self.pending()[0])
        self.assertFalse(worker.hardware_session_active(worker.session))

    def test_recovery_prompt_defaults_to_no_and_does_not_attest(self):
        app = ServiceToolApp.__new__(ServiceToolApp)
        app._closing = False
        app._worker = SimpleNamespace(ui_queue=queue.Queue(), session=2,
                                      attest_usb_recovery=lambda _token: self.fail("must not attest"))
        app.root = SimpleNamespace(after=lambda *_args: None)
        app._worker.ui_queue.put(("usb_recovery_required", 2, "token", "COM2"))
        with patch("service_tool.app.messagebox.askyesno", return_value=False) as prompt:
            app._poll_ui()
        self.assertEqual(prompt.call_args.kwargs["default"], "no")
        self.assertIn("ORIGINAL MCU", prompt.call_args.args[1])
        self.assertIn("cannot verify", prompt.call_args.args[1])

    def test_recovery_prompt_yes_attests_exact_pending_token(self):
        approved = []
        reconnects = []
        app = ServiceToolApp.__new__(ServiceToolApp)
        app._closing = False
        app._worker = SimpleNamespace(ui_queue=queue.Queue(), session=2, attest_usb_recovery=approved.append)
        app._status = SimpleNamespace(set=lambda _message: None)
        app.root = SimpleNamespace(after=lambda *_args: None)
        app.auto_connect = lambda: reconnects.append("reconnect")
        app._worker.ui_queue.put(("usb_recovery_required", 2, "token-for-original", "COM2"))
        with patch("service_tool.app.messagebox.askyesno", return_value=True):
            app._poll_ui()
        self.assertEqual(approved, ["token-for-original"])
        self.assertEqual(reconnects, ["reconnect"])


class HandshakeFirstUseTest(unittest.TestCase):
    def setUp(self):
        self.path = "service_usb_first_use_" + uuid.uuid4().hex + ".db"
        self.addCleanup(self.cleanup_files)
        self.workers = []
        self.addCleanup(self.stop_workers)

    def stop_workers(self):
        stop_workers(self.workers)

    def cleanup_files(self):
        require_workers_stopped(self.workers)
        for base in (self.path, self.path + ".shared", self.path + ".transaction"):
            for suffix in ("", "-journal", "-wal", "-shm", ".lock.sqlite3",
                           ".lock.sqlite3-journal"):
                if os.path.exists(base + suffix):
                    os.remove(base + suffix)

    def worker(self):
        worker = DigestWorker(".", handshake_path=self.path)
        worker._start_debug_stream = lambda *_args: None
        worker._stop_debug_stream = lambda: None
        self.workers.append(worker)
        return worker

    def pending(self, path):
        journal = UsbHandshakeJournal(path)
        with journal.locked():
            return journal.pending()

    def create_legacy_journal(self, path, token=None, port=None, marked=False):
        with closing(sqlite3.connect(path + ".lock.sqlite3")) as lock:
            if marked:
                lock.execute("CREATE TABLE usb_handshake_lock (id INTEGER PRIMARY KEY, initialized INTEGER)")
                lock.execute("INSERT INTO usb_handshake_lock VALUES (1, 1)")
                lock.commit()
        with closing(sqlite3.connect(path)) as state:
            state.execute(
                "CREATE TABLE usb_handshake_state (id INTEGER PRIMARY KEY, pending_token TEXT, port TEXT)"
            )
            state.execute("INSERT INTO usb_handshake_state VALUES (1, ?, ?)", (token, port))
            state.commit()

    def assert_legacy_recovery(self, machine_state, shared_state, *, marked=False):
        self.create_legacy_journal(self.path, *machine_state, marked=marked)
        self.create_legacy_journal(self.path + ".shared", *shared_state, marked=marked)
        worker = self.worker()
        with patch("service_tool.digest_worker._open_stream") as opened, \
             patch("service_tool.digest_worker.BinaryMotorController") as controller, worker_scope(worker):
            worker.connect("usb", "", "COM7")
            event = wait_worker_event(worker, "usb_recovery_required", session=worker.session)
            join_worker(worker)
            opened.assert_not_called()
            controller.assert_not_called()

        tokens = event[2]
        for path, old_state, token in zip((self.path, self.path + ".shared"),
                                          (machine_state, shared_state), tokens):
            self.assertTrue(token)
            expected = old_state if old_state[0] is not None else (token, UNKNOWN_BASELINE)
            self.assertEqual(self.pending(path), expected)

        worker.attest_usb_recovery(("wrong-token", tokens[1]))
        with patch("service_tool.digest_worker._open_stream") as opened, \
             patch("service_tool.digest_worker.BinaryMotorController") as controller, worker_scope(worker):
            worker.connect("usb", "", "COM7")
            again = wait_worker_event(worker, "usb_recovery_required", session=worker.session)
            join_worker(worker)
            opened.assert_not_called()
            controller.assert_not_called()
        self.assertEqual(again[2], tokens)

        calls = []
        class Controller:
            def __init__(self, *_args):
                pass
            def send_set_service_mode(self, _command):
                calls.append("SET_SERVICE_MODE")
                return reply(data=McuResponseMsg.SET_SERVICE_MODE_Response())
            def update_digest(self, **_kwargs):
                return object()
        worker.attest_usb_recovery(tokens)
        with patch("service_tool.digest_worker._open_stream",
                   return_value=SimpleNamespace(close=lambda: None)) as opened, \
             patch("service_tool.digest_worker.BinaryMotorController", Controller), worker_scope(worker):
            worker.connect("usb", "", "COM7")
            status = wait_worker_event(worker, "status")
            self.assertTrue(status[1], status[2])
            self.assertTrue(worker.hardware_session_active(worker.session))
            opened.assert_called_once()
            self.assertEqual(calls, ["SET_SERVICE_MODE"])
        self.assertEqual(self.pending(self.path), (None, None))
        self.assertEqual(self.pending(self.path + ".shared"), (None, None))

    def test_two_clean_legacy_journals_require_operator_attestation(self):
        self.assert_legacy_recovery((None, None), (None, None))

    def test_pending_legacy_token_is_preserved_and_also_requires_attestation(self):
        self.assert_legacy_recovery(("old-token", "COM4"), (None, None))

    def test_previously_migrated_clean_journals_also_require_attestation(self):
        self.assert_legacy_recovery((None, None), (None, None), marked=True)

    def test_previously_migrated_pending_token_is_preserved(self):
        self.assert_legacy_recovery(("old-token", "COM4"), (None, None), marked=True)

    def test_crash_after_legacy_state_migration_preserves_unknown_baseline(self):
        code = """
import os, sqlite3, sys
from service_tool.usb_handshake import UsbHandshakeJournal
original_connect = sqlite3.connect
class LockConnection:
    def __init__(self, connection):
        self.connection = connection
    def execute(self, sql, *args):
        if sql.startswith("CREATE TABLE usb_handshake_baseline"):
            os._exit(47)
        return self.connection.execute(sql, *args)
    def close(self):
        self.connection.close()
def connect(path, *args, **kwargs):
    connection = original_connect(path, *args, **kwargs)
    return LockConnection(connection) if str(path).endswith(".lock.sqlite3") else connection
sqlite3.connect = connect
with UsbHandshakeJournal(sys.argv[1]).locked():
    pass
"""
        scripts = Path(__file__).resolve().parents[1]
        env = os.environ.copy()
        env["PYTHONPATH"] = os.pathsep.join((str(scripts), str(scripts / "service_tool"), env.get("PYTHONPATH", "")))
        for path, marked in ((self.path, False), (self.path + ".transaction", True)):
            with self.subTest(marked=marked):
                self.create_legacy_journal(path, marked=marked)
                child = subprocess.run([sys.executable, "-B", "-c", code, path], env=env, timeout=20)
                self.assertEqual(child.returncode, 47)
                with closing(sqlite3.connect(path)) as state:
                    before = state.execute("SELECT pending_token, port FROM usb_handshake_state").fetchone()
                self.assertTrue(before[0])
                self.assertEqual(before[1], UNKNOWN_BASELINE)
                self.assertEqual(self.pending(path), before)

    def test_baseline_marker_without_lock_marker_fails_closed(self):
        self.create_legacy_journal(self.path)
        with closing(sqlite3.connect(self.path + ".lock.sqlite3")) as lock:
            lock.execute("CREATE TABLE usb_handshake_baseline (id INTEGER PRIMARY KEY, version INTEGER)")
            lock.execute("INSERT INTO usb_handshake_baseline VALUES (1, 1)")
            lock.commit()
        worker = self.worker()
        with patch("service_tool.digest_worker._open_stream") as opened, worker_scope(worker):
            worker.connect("usb", "", "COM7")
            status = wait_worker_event(worker, "status")
            join_worker(worker)
        opened.assert_not_called()
        self.assertIn("inconsistent", status[2])
        with closing(sqlite3.connect(self.path)) as state:
            self.assertEqual(state.execute("SELECT pending_token, port FROM usb_handshake_state").fetchone(),
                             (None, None))

    def test_first_use_blocks_before_open_and_persists_until_exact_attestation(self):
        worker = self.worker()
        with patch("service_tool.digest_worker._open_stream") as opened, worker_scope(worker):
            worker.connect("usb", "", "COM2")
            event = wait_worker_event(worker, "usb_recovery_required", session=worker.session)
            join_worker(worker)
            opened.assert_not_called()
        tokens = event[2]
        self.assertEqual(event[3], UNKNOWN_BASELINE)
        self.assertEqual(self.pending(self.path), (tokens[0], UNKNOWN_BASELINE))
        self.assertEqual(self.pending(self.path + ".shared"), (tokens[1], UNKNOWN_BASELINE))

        restarted = self.worker()
        restarted.attest_usb_recovery(("wrong", tokens[1]))
        with patch("service_tool.digest_worker._open_stream") as opened, worker_scope(restarted):
            restarted.connect("usb", "", "COM7")
            event = wait_worker_event(restarted, "usb_recovery_required", session=restarted.session)
            join_worker(restarted)
            opened.assert_not_called()
        self.assertEqual(event[2], tokens)
        self.assertEqual(self.pending(self.path)[0], tokens[0])

        calls = []
        class Controller:
            def __init__(self, *_args):
                pass
            def send_set_service_mode(self, _command):
                calls.append("SET_SERVICE_MODE")
                return reply(Result.RESULT_INVALID_COMMAND, McuResponseMsg.SET_SERVICE_MODE_Response())
            def update_digest(self, **_kwargs):
                return object()
        restarted.attest_usb_recovery(tokens)
        with patch("service_tool.digest_worker._open_stream",
                   return_value=SimpleNamespace(close=lambda: None)) as opened, \
             patch("service_tool.digest_worker.BinaryMotorController", Controller), worker_scope(restarted):
            restarted.connect("usb", "", "COM7")
            status = wait_worker_event(restarted, "status")
            self.assertTrue(status[1], status[2])
            self.assertTrue(restarted.hardware_session_active(restarted.session))
            self.assertFalse(restarted.service_mode_verified)
            self.assertEqual(calls, ["SET_SERVICE_MODE"])
            opened.assert_called_once()
            restarted.request_disconnect()
            join_worker(restarted)
        self.assertEqual(self.pending(self.path), (None, None))
        self.assertEqual(self.pending(self.path + ".shared"), (None, None))

    def test_busy_shared_lock_leaves_machine_pair_recoverable_on_retry(self):
        provision_recovered_test_journal(self.path + ".shared")
        blocker = sqlite3.connect(self.path + ".shared.lock.sqlite3", timeout=0, isolation_level=None)
        self.addCleanup(blocker.close)
        blocker.execute("BEGIN IMMEDIATE")
        worker = self.worker()
        try:
            with patch("service_tool.digest_worker._open_stream") as opened, worker_scope(worker):
                worker.connect("usb", "", "COM2")
                status = wait_worker_event(worker, "status")
                join_worker(worker)
                opened.assert_not_called()
            self.assertTrue(os.path.exists(self.path))
            self.assertEqual(self.pending(self.path)[1], UNKNOWN_BASELINE)
            self.assertIn("lock", status[2].lower())
        finally:
            blocker.execute("ROLLBACK")
        with patch("service_tool.digest_worker._open_stream") as opened, worker_scope(worker):
            worker.connect("usb", "", "COM2")
            event = wait_worker_event(worker, "usb_recovery_required", session=worker.session)
            join_worker(worker)
            opened.assert_not_called()
        self.assertEqual(event[2], (self.pending(self.path)[0], None))
        self.assertEqual(event[3], UNKNOWN_BASELINE)

    def test_crash_during_initialization_retries_as_unknown_not_clear(self):
        code = """
import os, sqlite3, sys
from service_tool.usb_handshake import UsbHandshakeJournal
def crash(journal):
    if sys.argv[2] == "empty":
        open(journal.path, "wb").close()
    if sys.argv[2] == "transaction":
        connection = sqlite3.connect(journal.path, isolation_level=None)
        connection.execute("BEGIN IMMEDIATE")
        connection.execute("CREATE TABLE usb_handshake_state (id INTEGER PRIMARY KEY, pending_token TEXT, port TEXT)")
        connection.execute("INSERT INTO usb_handshake_state VALUES (1, 'not-committed', 'COM2')")
    os._exit(47)
UsbHandshakeJournal._create_unknown_state = crash
with UsbHandshakeJournal(sys.argv[1]).locked():
    pass
"""
        scripts = Path(__file__).resolve().parents[1]
        env = os.environ.copy()
        env["PYTHONPATH"] = os.pathsep.join((str(scripts), str(scripts / "service_tool"), env.get("PYTHONPATH", "")))
        for mode in ("missing", "empty", "transaction"):
            with self.subTest(mode=mode):
                path = (self.path if mode == "missing" else
                        self.path + ".shared" if mode == "empty" else self.path + ".transaction")
                child = subprocess.run([sys.executable, "-B", "-c", code, path, mode], env=env, timeout=20)
                self.assertEqual(child.returncode, 47)
                token, port = self.pending(path)
                self.assertTrue(token)
                self.assertEqual(port, UNKNOWN_BASELINE)

    def test_unmarked_lock_without_state_fails_closed(self):
        sqlite3.connect(self.path + ".lock.sqlite3").close()
        worker = self.worker()
        with patch("service_tool.digest_worker._open_stream") as opened, worker_scope(worker):
            worker.connect("usb", "", "COM2")
            status = wait_worker_event(worker, "status")
            join_worker(worker)
        opened.assert_not_called()
        self.assertFalse(os.path.exists(self.path))
        self.assertIn("existing lock", status[2])

    def test_existing_legacy_pair_is_migrated_without_clearing_pending(self):
        self.create_legacy_journal(self.path, "old-token", "COM4")
        self.assertEqual(self.pending(self.path), ("old-token", "COM4"))
        with closing(sqlite3.connect(self.path + ".lock.sqlite3")) as lock:
            self.assertEqual(lock.execute("SELECT initialized FROM usb_handshake_lock").fetchone(), (1,))

    def test_first_use_prompt_explains_older_tools_and_defaults_to_no(self):
        app = ServiceToolApp.__new__(ServiceToolApp)
        app._closing = False
        app._worker = SimpleNamespace(ui_queue=queue.Queue(), session=2,
                                      attest_usb_recovery=lambda _token: self.fail("must not attest"))
        app.root = SimpleNamespace(after=lambda *_args: None)
        app._worker.ui_queue.put(("usb_recovery_required", 2, ("one", "two"), UNKNOWN_BASELINE))
        with patch("service_tool.app.messagebox.askyesno", return_value=False) as prompt:
            app._poll_ui()
        text = prompt.call_args.args[1]
        self.assertEqual(prompt.call_args.kwargs["default"], "no")
        for phrase in ("unknown", "older tool", "ALL affected ORIGINAL MCUs", "reconciled", "cannot verify"):
            self.assertIn(phrase, text)


if __name__ == "__main__":
    unittest.main()
