import csv
import os
import sys
import threading
import tkinter as tk
import unittest
import uuid
import weakref
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pycli import CommonEnums, McuResponseMsg, Result
from service_tool.app import ServiceToolApp
from service_tool.hardware_info import BoardDefaults, HardwareOperations, HardwareResult, HardwareValues, SharedRegister
from service_tool.hardware_info_tab import HardwareInfoTab, board_label
from service_tool_test_support import clear_tk_traces, collect_tk_objects


class BoardLabelTest(unittest.TestCase):
    def test_encoder_abbreviations_and_passthrough(self):
        self.assertEqual(board_label("FCM_FLUSH_PATIENT_ENCODER"), "FP_ENCODER")
        self.assertEqual(board_label("FCM_CONTRAST_PATIENT_ENCODER"), "CP_ENCODER")
        self.assertEqual(board_label("FCM_FLUSH_FILL_ENCODER"), "FF_ENCODER")
        self.assertEqual(board_label("FCM_CONTRAST_FILL_ENCODER"), "CF_ENCODER")
        self.assertEqual(board_label("FLUSH_HEAT_MAINTAINER"), "FLUSH_HM")
        self.assertEqual(board_label("CONTRAST_HEAT_MAINTAINER"), "CONTRAST_HM")
        self.assertEqual(board_label("FLUSH_AD"), "FLUSH_AD")


class FakeWorker:
    def __init__(self):
        self.session = 1
        self.pending = []

    def hardware_session_active(self, session):
        return session == self.session

    def enqueue_hardware(self, session, execute):
        if not self.hardware_session_active(session):
            return False
        self.pending.append((session, execute))
        return True


class FakeController:
    def __init__(self):
        self.writes = []

    def send_get_hardware_info(self, _command):
        return SimpleNamespace(result=Result.RESULT_OK, data=McuResponseMsg.GET_HARDWARE_INFO_Response())

    def send_set_hardware_info(self, command):
        self.writes.append(command)
        return SimpleNamespace(result=Result.RESULT_OK, data=McuResponseMsg.SET_HARDWARE_INFO_Response())


class HardwareInfoTabTest(unittest.TestCase):
    def setUp(self):
        modal = patch("tkinter.messagebox._show", side_effect=AssertionError("Unexpected modal dialog"))
        modal.start()
        self.addCleanup(modal.stop)
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk display unavailable: {exc}")
        self.path = "service_hardware_tab_" + uuid.uuid4().hex + ".db"
        self.addCleanup(self.cleanup_files)
        self.addCleanup(self.cleanup_tk)
        self.root.withdraw()
        self.worker = FakeWorker()
        register = SharedRegister(db_path=self.path)
        defaults = tuple(
            BoardDefaults(name, "Aa.0", prefix, 1,
                          CommonEnums.HardwareType.Value("HARDWARE_TYPE_" + name))
            for name, prefix in (
                ("FLUSH_AD", "PA1901-VV1-WVTR-"),
                ("MCU", "PA1900-VV1-WVTR-"),
                ("BASE", "PA1904-VV1-WVTR-"),
            )
        )
        with patch("service_tool.hardware_info_tab.HardwareOperations", return_value=HardwareOperations(register)), \
                patch("service_tool.hardware_info_tab.load_defaults", return_value=defaults):
            self.tab = HardwareInfoTab(self.root, self.worker)
        self.root.update_idletasks()
        self.assertIsNotNone(self.tab.operations, self.tab._message.get())
        self.board = defaults[0]
        self.controller = FakeController()

    def cleanup_files(self):
        for suffix in ("", "-journal", "-wal", "-shm", ".service-tool.guard.db",
                       ".service-tool.guard.db-journal"):
            path = self.path + suffix
            if os.path.exists(path):
                os.remove(path)

    def cleanup_tk(self):
        if self.root is None:
            return
        if hasattr(self, "worker"):
            self.worker.pending.clear()
        clear_tk_traces(self.root)
        self.root.destroy()
        self.tab = None
        self.root = None
        collect_tk_objects()

    def test_tk_variables_are_finalized_on_main_thread_during_cleanup(self):
        finalized = []
        expected = 0
        for variables in self.tab._rows.values():
            for variable in variables:
                weakref.finalize(variable, lambda: finalized.append(threading.get_ident()))
                expected += 1
        del variables, variable
        self.cleanup_tk()
        self.assertEqual(len(finalized), expected)
        self.assertEqual(set(finalized), {threading.main_thread().ident})

    def deliver_next(self):
        session, execute = self.worker.pending.pop(0)
        self.tab.apply_result(session, execute(self.controller))

    def test_initial_rows_and_connection_gating(self):
        self.assertEqual(list(self.tab._rows), [row.board for row in self.tab.defaults])
        self.assertEqual(self.tab.HEADERS, (
            "Board", "SubSystemSN", "Revision", "ManufacturingSN", "FW", "Write", "Auto"
        ))
        self.assertEqual(self.tab.WIDTHS, (20, 8, 20, 2))
        self.assertTrue(self.tab._read_button.instate(["disabled"]))
        self.tab.set_connection(True, "tcp")
        self.assertTrue(self.tab._read_button.instate(["disabled"]))
        self.tab.set_connection(True, "usb")
        self.assertFalse(self.tab._read_button.instate(["disabled"]))
        row = self.tab._rows[self.board.board]
        write_button, auto_button = self.tab._buttons[self.board.board]
        self.assertEqual([var.get() for var in row], [
            "", self.board.revision, self.board.manufacture_serial, str(self.board.firmware_behavior_id)
        ])
        self.assertEqual(str(write_button.cget("state")), "disabled")
        self.assertNotEqual(str(auto_button.cget("state")), "disabled")
        row[0].set("AD000999")
        self.assertNotEqual(str(write_button.cget("state")), "disabled")
        self.assertEqual(str(auto_button.cget("state")), "disabled")

    def test_write_button_tracks_any_field_edit_and_clears_after_apply(self):
        self.tab.set_connection(True, "usb")
        row = self.tab._rows[self.board.board]
        write_button = self.tab._buttons[self.board.board][0]
        baseline = [variable.get() for variable in row]
        self.assertEqual(str(write_button.cget("state")), "disabled")

        for index, value in enumerate(("AD000123", "Bb.1", "EXAMPLE", "12")):
            row[index].set(value)
            self.assertNotEqual(str(write_button.cget("state")), "disabled",
                                f"field {index} should enable Write")
            row[index].set(baseline[index])
            self.assertEqual(str(write_button.cget("state")), "disabled",
                             f"reverting field {index} should disable Write")

        for variable, value in zip(row, ("AD000123", "Bb.1", "EXAMPLE", "12")):
            variable.set(value)
        self.assertNotEqual(str(write_button.cget("state")), "disabled")
        self.tab._start("update", [self.board])
        self.deliver_next()
        self.assertEqual([variable.get() for variable in row],
                         ["AD000123", "Bb.1", "EXAMPLE", "12"])
        self.assertEqual(self.tab._templates[self.board.board],
                         ["AD000123", "Bb.1", "EXAMPLE", "12"])
        self.assertEqual(str(write_button.cget("state")), "disabled")

        self.tab._start("read", [self.board])
        self.deliver_next()
        self.assertEqual(str(write_button.cget("state")), "disabled")
        row[1].set("Zz.9")
        self.assertNotEqual(str(write_button.cget("state")), "disabled")

    def test_auto_uses_loaded_defaults_ignoring_operator_values_after_readback(self):
        self.tab.set_connection(True, "usb")
        row = self.tab._rows[self.board.board]
        row[1].set("Bb.1")
        row[2].set("EXAMPLE")
        row[3].set("12")
        self.tab._start("read", [self.board])
        self.deliver_next()
        self.assertEqual([var.get() for var in row], ["", "", "", "0"])
        self.tab._start("auto", [self.board])
        self.deliver_next()
        self.assertEqual(len(self.controller.writes), 1)
        command = self.controller.writes[0]
        self.assertEqual((command.serial, command.revision, command.manufacture_serial, command.firmware_behavior_id),
                         ("", "Aa.0", "PA1901-VV1-WVTR-000001", 1))
        self.assertEqual([var.get() for var in row],
                         ["", "Aa.0", "PA1901-VV1-WVTR-000001", "1"])
        self.assertEqual(str(self.tab._buttons[self.board.board][0].cget("state")), "disabled")

    def test_auto_all_programs_loaded_defaults_despite_edits_and_previous_auto(self):
        self.tab.set_connection(True, "usb")
        for variables in self.tab._rows.values():
            for variable, value in zip(variables, ("", "?", "?", "-1")):
                variable.set(value)
        for attempt in range(2):
            with patch("service_tool.hardware_info_tab.messagebox.askyesno", return_value=True) as prompts:
                self.tab._auto_all()
            self.assertEqual(prompts.call_count, 1)
            self.assertIn("allocated full serial", prompts.call_args_list[0].args[1])
            for board in self.tab.defaults:
                self.deliver_next()
                # FakeController GET stays blank, so Auto reallocates; each board has its own prefix counter.
                allocated = board.manufacture_serial + f"{attempt + 1:06d}"
                values = [variable.get() for variable in self.tab._rows[board.board]]
                self.assertEqual(values, ["", board.revision, allocated, str(board.firmware_behavior_id)])
        self.assertEqual(len(self.controller.writes), 6)

    def test_manual_update_still_submits_operator_fields(self):
        self.tab.set_connection(True, "usb")
        for variable, value in zip(self.tab._rows[self.board.board], ("AD000123", "Bb.1", "EXAMPLE", "12")):
            variable.set(value)
        with patch("service_tool.hardware_info_tab.messagebox.askyesno", return_value=True):
            self.tab._start("update", [self.board])
        self.deliver_next()
        command = self.controller.writes[0]
        self.assertEqual((command.serial, command.revision, command.manufacture_serial, command.firmware_behavior_id),
                         ("AD000123", "Bb.1", "EXAMPLE", 12))

    def test_cancel_auto_all_enqueues_nothing(self):
        self.tab.set_connection(True, "usb")
        with patch("service_tool.hardware_info_tab.messagebox.askyesno", return_value=False) as prompt:
            self.tab._auto_all()
        prompt.assert_called_once()
        self.assertFalse(self.worker.pending)

    def test_auto_all_continues_and_shows_one_mixed_summary(self):
        boards = self.tab.defaults[:3]
        statuses = iter(("assigned", "failed", "skipped"))
        acknowledgments = []

        def fake_auto(_cli, board, _values, _active, *, external_tools_acknowledged):
            acknowledgments.append(external_tools_acknowledged)
            return HardwareResult(board.board, "auto", next(statuses), "example")

        self.tab.operations = SimpleNamespace(
            auto=fake_auto
        )
        self.tab.set_connection(True, "usb")
        console = []
        self.tab.set_log_sink(console.append)
        self.tab._start("auto", boards, summary=True)
        for _ in boards:
            self.deliver_next()
        self.assertEqual(acknowledgments, [True] * len(boards))
        summary = "".join(console)
        self.assertTrue(all(line.startswith("INFO ") for line in summary.splitlines()))
        self.assertIn("INFO Assigned (1)", summary)
        self.assertIn("INFO Skipped (1)", summary)
        self.assertIn("INFO Failed (1)", summary)

    def test_failed_read_clears_stale_row(self):
        self.tab.set_connection(True, "usb")
        self.tab._rows[self.board.board][0].set("AD000099")
        self.controller.send_get_hardware_info = lambda _command: SimpleNamespace(
            result=Result.RESULT_FAIL, data=McuResponseMsg.GET_HARDWARE_INFO_Response()
        )
        console = []
        self.tab.set_log_sink(console.append)
        self.tab._start("read", [self.board])
        self.deliver_next()
        self.assertEqual([var.get() for var in self.tab._rows[self.board.board]], ["", "", "", ""])
        self.assertIn(f"INFO {self.board.board}: GET failed", "".join(console))
        self.assertTrue(self.tab.is_marked_failed(self.board.board))
        self.tab._start("read", [self.board])
        self.assertFalse(self.tab.is_marked_failed(self.board.board))

    def test_failed_set_marks_only_that_row_and_disconnect_clears_it(self):
        self.tab.set_connection(True, "usb")
        self.controller.send_set_hardware_info = lambda _command, response_delay=None: SimpleNamespace(
            result=Result.RESULT_FAIL, data=McuResponseMsg.SET_HARDWARE_INFO_Response()
        )
        with patch("service_tool.hardware_info_tab.messagebox.askyesno", return_value=True):
            self.tab._start("auto", self.tab.defaults[:2], summary=True)
            self.deliver_next()
            self.assertTrue(self.tab.is_marked_failed(self.board.board))
            self.controller.send_set_hardware_info = FakeController().send_set_hardware_info
            self.deliver_next()
        self.assertTrue(self.tab.is_marked_failed(self.board.board))
        self.assertFalse(self.tab.is_marked_failed(self.tab.defaults[1].board))
        self.assertTrue(self.tab.is_marked_succeeded(self.tab.defaults[1].board))
        self.tab.set_connection(False, None)
        self.assertFalse(self.tab.is_marked_failed(self.board.board))
        self.assertFalse(self.tab.is_marked_succeeded(self.tab.defaults[1].board))

    def test_successful_get_marks_row_green(self):
        self.tab.set_connection(True, "usb")
        self.tab._start("read", [self.board])
        self.deliver_next()
        self.assertTrue(self.tab.is_marked_succeeded(self.board.board))
        self.assertFalse(self.tab.is_marked_failed(self.board.board))
        self.tab._start("read", [self.board])
        self.assertFalse(self.tab.is_marked_succeeded(self.board.board))

    def test_invalid_configuration_disables_tab_with_message(self):
        with patch("service_tool.hardware_info_tab.load_defaults", side_effect=ValueError("broken JSON")):
            tab = HardwareInfoTab(self.root, self.worker)
        self.assertIsNone(tab.operations)
        self.assertIn("broken JSON", tab._message.get())
        console = []
        tab.set_log_sink(console.append)
        self.assertIn("INFO ", "".join(console))
        self.assertIn("broken JSON", "".join(console))
        tab.set_connection(True, "usb")
        self.assertFalse(self.worker.pending)

    def test_disconnected_session_ignores_stale_result(self):
        self.tab.set_connection(True, "usb")
        self.tab._start("read", [self.board])
        session, execute = self.worker.pending.pop()
        result = execute(self.controller)
        self.tab.set_connection(False, None)
        self.worker.session += 1
        self.tab.apply_result(session, result)
        self.assertEqual(self.tab._rows[self.board.board][1].get(), self.board.revision)
        self.assertFalse(self.worker.pending)

    def test_disconnect_resets_values_and_new_entry_templates(self):
        self.tab.set_connection(True, "usb")
        for variable, value in zip(self.tab._rows[self.board.board], ("AD000555", "Bb.0", "CHANGED", "6")):
            variable.set(value)
        self.tab.set_connection(False, None)
        expected = ["", self.board.revision, self.board.manufacture_serial, str(self.board.firmware_behavior_id)]
        self.assertEqual([var.get() for var in self.tab._rows[self.board.board]], expected)
        self.assertEqual(self.tab._templates[self.board.board], expected)
        self.assertTrue(self.tab._read_button.instate(["disabled"]))

    def test_late_write_result_warns_without_changing_new_session(self):
        self.tab.set_connection(True, "usb")
        self.tab._start("auto", [self.board])
        session, execute = self.worker.pending.pop()
        result = execute(self.controller)
        self.tab.set_connection(False, None)
        self.worker.session += 1
        self.tab.set_connection(True, "usb")
        console = []
        self.tab.set_log_sink(console.append)
        self.tab.apply_result(session, result)
        late = "".join(console)
        self.assertIn("INFO ", late)
        self.assertIn("PA1901-VV1-WVTR-000001", late)
        self.assertEqual(self.tab._rows[self.board.board][0].get(), "")

    def test_quarantined_auto_reports_explicit_key_when_wire_serial_is_blank(self):
        console = []
        self.tab.set_log_sink(console.append)
        result = HardwareResult(self.board.board, "auto", "failed", "confirmation failed",
                                HardwareValues("", "Aa.0", "PA1901-VV1-WVTR-000001", "1"),
                                quarantine_session=True, allocated_serial="PA1901-VV1-WVTR-000001")
        self.tab.apply_quarantined_result(0, result)
        self.assertIn("(serial PA1901-VV1-WVTR-000001)", "".join(console))
        self.assertEqual(self.tab._rows[self.board.board][0].get(), "")

    def test_export_buttons_available_when_disconnected_and_disabled_while_busy(self):
        self.assertFalse(self.tab._save_sn_button.instate(["disabled"]))
        self.assertFalse(self.tab._export_csv_button.instate(["disabled"]))
        self.assertFalse(self.tab._export_sql_button.instate(["disabled"]))
        self.tab._busy = True
        self.tab._refresh_state()
        self.assertTrue(self.tab._save_sn_button.instate(["disabled"]))
        self.assertTrue(self.tab._export_csv_button.instate(["disabled"]))
        self.assertTrue(self.tab._export_sql_button.instate(["disabled"]))
        self.tab._busy = False
        self.tab._refresh_state()
        self.assertFalse(self.tab._save_sn_button.instate(["disabled"]))
        self.assertFalse(self.tab._export_csv_button.instate(["disabled"]))
        self.assertFalse(self.tab._export_sql_button.instate(["disabled"]))

    def test_export_dialogs_cancel_without_calling_helpers(self):
        with patch("service_tool.hardware_info_tab.filedialog.askdirectory", return_value="") as ask_dir, \
                patch("service_tool.hardware_info_tab.export_db_to_csv") as export_csv:
            self.tab._export_db_csv()
        ask_dir.assert_called_once()
        export_csv.assert_not_called()

        with patch("service_tool.hardware_info_tab.filedialog.asksaveasfilename", return_value="") as ask_sql, \
                patch("service_tool.hardware_info_tab.export_db_to_sql") as export_sql:
            self.tab._export_db_sql()
        ask_sql.assert_called_once()
        export_sql.assert_not_called()

    def test_export_dialogs_invoke_helpers_and_report_destination(self):
        self.tab.operations.register.prepare()
        destination = Path(self.path).resolve().parent / ("export_" + uuid.uuid4().hex)
        destination.mkdir()

        def cleanup_export():
            for path in destination.glob("*"):
                path.unlink()
            if destination.exists():
                destination.rmdir()

        self.addCleanup(cleanup_export)

        with patch("service_tool.hardware_info_tab.filedialog.askdirectory", return_value=str(destination)):
            self.tab._export_db_csv()
        self.assertIn("Exported CSV", self.tab._message.get())
        self.assertTrue((destination / "issued_serial.csv").is_file())
        self.assertTrue((destination / "serial_counter.csv").is_file())

        sql_path = destination / "serial_numbers.sql"
        with patch("service_tool.hardware_info_tab.filedialog.asksaveasfilename",
                   return_value=str(sql_path)):
            self.tab._export_db_sql()
        self.assertIn("Exported SQL dump", self.tab._message.get())
        self.assertTrue(sql_path.is_file())

    def test_save_sn_writes_table_csv_named_from_mcu_manufacturing_sn(self):
        destination = Path(self.path).resolve().parent / ("save_sn_" + uuid.uuid4().hex)
        destination.mkdir()

        def cleanup_export():
            for path in destination.glob("*"):
                path.unlink()
            if destination.exists():
                destination.rmdir()

        self.addCleanup(cleanup_export)

        mcu_sn = "PA1900-VV1-WVTR-000042"
        self.tab._rows["MCU"][0].set("MCU000042")
        self.tab._rows["MCU"][2].set(mcu_sn)
        self.tab._rows["FLUSH_AD"][0].set("AD000001")
        self.tab._rows["FLUSH_AD"][2].set("PA1901-VV1-WVTR-000001")
        self.tab._rows["BASE"][0].set("BASE0001")
        self.tab._rows["BASE"][2].set("PA1904-VV1-WVTR-000007")

        with patch("service_tool.hardware_info_tab.filedialog.askdirectory", return_value=str(destination)):
            self.tab._save_sn()

        csv_path = destination / f"export_serial_{mcu_sn}.csv"
        self.assertTrue(csv_path.is_file())
        self.assertIn(str(csv_path), self.tab._message.get())
        with csv_path.open(encoding="utf-8", newline="") as handle:
            rows = list(csv.reader(handle))
        self.assertEqual(rows[0], ["Board", "SubSystemSN", "Revision", "ManufacturingSN", "FW"])
        self.assertEqual(rows[1:], [
            ["FLUSH_AD", "AD000001", "Aa.0", "PA1901-VV1-WVTR-000001", "1"],
            ["MCU", "MCU000042", "Aa.0", mcu_sn, "1"],
            ["BASE", "BASE0001", "Aa.0", "PA1904-VV1-WVTR-000007", "1"],
        ])

    def test_save_sn_rejects_empty_mcu_manufacturing_sn(self):
        self.tab._rows["MCU"][2].set("")
        with patch("service_tool.hardware_info_tab.filedialog.askdirectory") as ask_dir, \
                patch("service_tool.hardware_info_tab.messagebox.showerror") as show_error:
            self.tab._save_sn()
        ask_dir.assert_not_called()
        show_error.assert_called_once()
        self.assertIn("unconfigured", show_error.call_args.args[1].lower())


class ServiceToolHardwareIntegrationTest(unittest.TestCase):
    def test_tab_follows_injection_in_running_app(self):
        from service_tool.digest_worker import DigestWorker

        modal = patch("tkinter.messagebox._show", side_effect=AssertionError("Unexpected modal dialog"))
        modal.start()
        self.addCleanup(modal.stop)
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk display unavailable: {exc}")
        root.withdraw()
        app = None
        try:
            prefix = "service_hardware_app_" + uuid.uuid4().hex
            from service_tool.app import ConnectionConfig, LaunchConfig
            launch = LaunchConfig(
                ConnectionConfig("usb", port="COM1", debug_port="COM9"),
                output_dir=".",
                db_dir=".",
            )
            with patch("service_tool.app.DigestWorker",
                       return_value=DigestWorker(".", handshake_path=prefix + ".machine",
                                                 shared_handshake_path_override=prefix + ".shared")), \
                    patch("service_tool.hardware_info_tab.HardwareOperations",
                          return_value=HardwareOperations(SharedRegister(db_path=prefix + ".db"))):
                app = ServiceToolApp(root, launch)
            root.update_idletasks()
            notebook = app._left_nb
            labels = [notebook.tab(tab, "text") for tab in notebook.tabs()]
            self.assertEqual(labels[labels.index("Injection") + 1], "Hardware Info")
            self.assertEqual(labels[labels.index("Hardware Info") + 1], "Plot")
            self.assertFalse(app._hardware._connected)
        finally:
            if app is None:
                clear_tk_traces(root)
                root.destroy()
            else:
                app._on_close()
                clear_tk_traces(root)
                app._poll_ui()
            app = None
            notebook = None
            root = None
            collect_tk_objects()


if __name__ == "__main__":
    unittest.main()
