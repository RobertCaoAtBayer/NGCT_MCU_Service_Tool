import json
import os
import sqlite3
import sys
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pycli import CommonEnums, McuCommandMsg, McuResponseMsg, Result
from service_tool.hardware_info import (
    BoardDefaults,
    HardwareOperations,
    HardwareValues,
    SharedRegister,
    load_defaults,
    validate_values,
)


class FakeController:
    def __init__(self, read_response=None, write_responses=None, digest_ok=True, receive_delay=0.1):
        self.read_response = read_response or SimpleNamespace(
            result=Result.RESULT_OK, data=McuResponseMsg.GET_HARDWARE_INFO_Response()
        )
        self.write_responses = list(write_responses or [
            SimpleNamespace(result=Result.RESULT_OK, data=McuResponseMsg.SET_HARDWARE_INFO_Response())
        ])
        self.digest_ok = digest_ok
        self.receive_delay = receive_delay
        self.read_commands = []
        self.write_commands = []
        self.write_response_delays = []
        self.digest_commands = []

    def get_receive_delay(self):
        return self.receive_delay

    def send_get_hardware_info(self, command):
        self.read_commands.append(command)
        return self.read_response

    def send_set_hardware_info(self, command, response_delay=None):
        self.write_commands.append(command)
        self.write_response_delays.append(response_delay)
        return self.write_responses.pop(0)

    def send_digest(self, command):
        self.digest_commands.append(command)
        if self.digest_ok:
            return SimpleNamespace(result=Result.RESULT_OK, data=McuResponseMsg.DIGEST_Response())
        return SimpleNamespace(result=Result.RESULT_FAIL, data=None)


class HardwareOperationsTest(unittest.TestCase):
    def setUp(self):
        self.prefix = "service_hardware_ops_" + uuid.uuid4().hex
        self.path = self.prefix + ".db"
        self.addCleanup(self.cleanup_files)
        self.register = SharedRegister(db_path=self.path)
        self.ops = HardwareOperations(self.register)
        self.board = BoardDefaults(
            "FLUSH_AD", "Aa.0", "MANUFACTURER", 1,
            CommonEnums.HardwareType.Value("HARDWARE_TYPE_FLUSH_AD"),
        )
        self.values = HardwareValues("", "Aa.0", "MANUFACTURER", "1")

    def cleanup_files(self):
        for suffix in ("", "-journal", "-wal", "-shm", ".service-tool.guard.db",
                       ".service-tool.guard.db-journal"):
            path = self.path + suffix
            if os.path.exists(path):
                os.remove(path)
        defaults = self.prefix + "_defaults.json"
        if os.path.exists(defaults):
            os.remove(defaults)

    def row(self, serial):
        with closing(sqlite3.connect(self.path)) as connection:
            return connection.execute(
                "SELECT board_type, source, firmware_behavior FROM issued_serial WHERE \"ManufacturingSN\" = ?", (serial,)
            ).fetchone()

    def test_auto_uses_binary_messages_and_records_behavior(self):
        cli = FakeController()
        result = self.ops.auto(cli, self.board, self.values, external_tools_acknowledged=True)
        self.assertEqual(result.status, "assigned")
        self.assertEqual(result.values.serial, "")
        self.assertEqual(result.values.manufacture_serial, "MANUFACTURER000001")
        self.assertEqual(result.allocated_serial, "MANUFACTURER000001")
        self.assertIsInstance(cli.read_commands[0], McuCommandMsg.GET_HARDWARE_INFO_Command)
        command = cli.write_commands[0]
        self.assertIsInstance(command, McuCommandMsg.SET_HARDWARE_INFO_Command)
        self.assertEqual(
            (command.hardware_type, command.serial, command.revision,
             command.manufacture_serial, command.firmware_behavior_id),
            (self.board.hardware_type, "", "Aa.0", "MANUFACTURER000001", 1),
        )
        self.assertEqual(self.row("MANUFACTURER000001"), ("FLUSH_AD", "auto", 1))
        with closing(sqlite3.connect(self.path)) as connection:
            subsystem = connection.execute(
                'SELECT "SubSystemSN" FROM issued_serial WHERE "ManufacturingSN" = ?', ("MANUFACTURER000001",)
            ).fetchone()[0]
        self.assertIsNone(subsystem)
        self.assertIsNone(self.row(""))
        self.assertEqual(self.register.snapshot_metadata("FLUSH_AD", result.allocated_serial), (1, "confirmed"))

    def test_set_uses_nvm_extra_response_delay(self):
        cli = FakeController(receive_delay=0.1)
        result = self.ops.auto(cli, self.board, self.values, external_tools_acknowledged=True)
        self.assertEqual(result.status, "assigned", result.detail)
        self.assertEqual(
            cli.write_response_delays,
            [0.1 + HardwareOperations.NVM_WRITE_EXTRA_RESPONSE_DELAY_S],
        )

    def test_set_omits_response_delay_when_cli_has_no_receive_delay(self):
        cli = FakeController()
        cli.get_receive_delay = None  # instance shadows class method; not callable → no response_delay kwarg
        result = self.ops.auto(cli, self.board, self.values, external_tools_acknowledged=True)
        self.assertEqual(result.status, "assigned", result.detail)
        self.assertEqual(cli.write_response_delays, [None])

    def test_set_omits_response_delay_when_cli_receive_delay_invalid(self):
        for bad_delay in (-1, True, "not-a-number"):
            with self.subTest(bad_delay=bad_delay):
                cli = FakeController()
                cli.receive_delay = bad_delay
                result = self.ops.auto(cli, self.board, self.values, external_tools_acknowledged=True)
                self.assertEqual(result.status, "assigned", result.detail)
                self.assertEqual(cli.write_response_delays, [None])

    def test_nvm_write_response_delay_computes_extra_from_cli(self):
        cli = SimpleNamespace()
        self.assertIsNone(HardwareOperations._nvm_write_response_delay(cli))
        cli.get_receive_delay = lambda: 2.5
        self.assertEqual(
            HardwareOperations._nvm_write_response_delay(cli),
            2.5 + HardwareOperations.NVM_WRITE_EXTRA_RESPONSE_DELAY_S,
        )

    def test_set_sends_only_revision_text_after_semicolon(self):
        cli = FakeController()
        board = replace(self.board, revision="HWVER1;Aa.0")
        result = self.ops.auto(cli, board, self.values, external_tools_acknowledged=True)
        self.assertEqual(result.status, "assigned", result.detail)
        self.assertEqual(cli.write_commands[0].revision, "Aa.0")
        self.assertEqual(result.values.revision, "HWVER1;Aa.0")

    def test_validate_checks_only_the_revision_sent_to_mcu(self):
        values = validate_values(self.board, HardwareValues("", "HWVERSION1;Aa.0", "MANUFACTURER", "1"))
        self.assertEqual(values.revision, "HWVERSION1;Aa.0")
        with self.assertRaises(ValueError):
            validate_values(self.board, HardwareValues("", "HWVER1;ABCDEFGHI", "MANUFACTURER", "1"))

    def test_auto_ignores_all_operator_values_and_readback_fields(self):
        data = McuResponseMsg.GET_HARDWARE_INFO_Response(
            serial="NA_BOARD", revision="OLD", manufacture_serial="", firmware_behavior_id=42)
        cli = FakeController(read_response=SimpleNamespace(result=Result.RESULT_OK, data=data))
        board = replace(self.board, manufacture_serial="PA1901-VV1-WVTR-", firmware_behavior_id=0)
        result = self.ops.auto(cli, board, HardwareValues("BAD SERIAL", "?", "?", "-1"),
                               external_tools_acknowledged=True)
        self.assertEqual(result.status, "assigned", result.detail)
        self.assertEqual(result.values, HardwareValues(
            "", "Aa.0", "PA1901-VV1-WVTR-000001", "0"))
        self.assertEqual(cli.write_commands[0].manufacture_serial, result.values.manufacture_serial)
        self.assertEqual(cli.write_commands[0].serial, "")
        self.assertEqual(self.row("PA1901-VV1-WVTR-000001"), ("FLUSH_AD", "auto", 0))

    def test_auto_skips_when_manufacture_serial_already_present(self):
        data = McuResponseMsg.GET_HARDWARE_INFO_Response(
            serial="NA_BOARD", revision="Aa.0", manufacture_serial="PA1901-VV1-WVTR-000001",
            firmware_behavior_id=1)
        cli = FakeController(read_response=SimpleNamespace(result=Result.RESULT_OK, data=data))
        with patch.object(self.register.allocator, "allocate") as allocate:
            result = self.ops.auto(cli, self.board, self.values, external_tools_acknowledged=True)
        self.assertEqual(result.status, "skipped")
        self.assertIn("ManufacturingSN already present", result.detail)
        self.assertIn("missing from the register", result.detail)
        self.assertEqual(result.values.manufacture_serial, "PA1901-VV1-WVTR-000001")
        self.assertEqual(result.allocated_serial, "PA1901-VV1-WVTR-000001")
        self.assertFalse(cli.write_commands)
        allocate.assert_not_called()
        self.assertEqual(self.row("PA1901-VV1-WVTR-000001"), ("FLUSH_AD", "manual", None))

    def test_auto_records_existing_manufacture_serial_only_when_absent_from_register(self):
        self.register.prepare()
        self.register.record("FLUSH_AD", "PA1901-VV1-WVTR-000001")
        data = McuResponseMsg.GET_HARDWARE_INFO_Response(
            serial="NA_BOARD", revision="Aa.0", manufacture_serial="PA1901-VV1-WVTR-000001",
            firmware_behavior_id=1)
        cli = FakeController(read_response=SimpleNamespace(result=Result.RESULT_OK, data=data))
        with patch.object(self.register.allocator, "allocate") as allocate:
            result = self.ops.auto(cli, self.board, self.values, external_tools_acknowledged=True)
        self.assertEqual(result.status, "skipped")
        self.assertIn("already in the register", result.detail)
        self.assertEqual(result.allocated_serial, "PA1901-VV1-WVTR-000001")
        self.assertFalse(cli.write_commands)
        allocate.assert_not_called()
        self.assertEqual(self.row("PA1901-VV1-WVTR-000001"), ("FLUSH_AD", "manual", None))

    def test_auto_rejects_invalid_manufacture_serial_without_allocating(self):
        data = McuResponseMsg.GET_HARDWARE_INFO_Response(
            serial="NA_BOARD", revision="Aa.0", manufacture_serial="BAD SERIAL",
            firmware_behavior_id=1)
        cli = FakeController(read_response=SimpleNamespace(result=Result.RESULT_OK, data=data))
        with patch.object(self.register.allocator, "allocate") as allocate:
            result = self.ops.auto(cli, self.board, self.values, external_tools_acknowledged=True)
        self.assertEqual(result.status, "failed")
        self.assertIn("Invalid ManufacturingSN", result.detail)
        self.assertFalse(cli.write_commands)
        allocate.assert_not_called()
        self.assertIsNone(self.row("MANUFACTURER000001"))

    def test_auto_concatenates_literal_prefixes_including_empty_and_na(self):
        for prefix in ("", "N/A", "é" * 12):
            with self.subTest(prefix=prefix):
                cli = FakeController()
                result = self.ops.auto(cli, replace(self.board, manufacture_serial=prefix), self.values,
                                       external_tools_acknowledged=True)
                self.assertEqual(result.status, "assigned", result.detail)
                allocated = prefix + "000001"
                self.assertEqual(result.values.serial, "")
                self.assertEqual(result.values.manufacture_serial, allocated)
                self.assertEqual(cli.write_commands[0].serial, "")
                self.assertEqual(cli.write_commands[0].manufacture_serial, allocated)
                self.assertLessEqual(len(cli.write_commands[0].manufacture_serial.encode("utf-8")), 32)

    def test_auto_rejects_predictable_manufacturing_overflow_before_allocation(self):
        # Counter digits are 6 bytes; prefixes must leave less than that headroom under 32.
        for prefix in ("A" * 27, "é" * 14):
            with self.subTest(prefix=prefix), patch.object(self.register.allocator, "allocate") as allocate:
                cli = FakeController()
                result = self.ops.auto(cli, replace(self.board, manufacture_serial=prefix), self.values,
                                       external_tools_acknowledged=True)
                self.assertEqual(result.status, "failed")
                self.assertIn("32", result.detail)
                self.assertEqual(len(cli.read_commands), 1)
                self.assertFalse(cli.write_commands)
                allocate.assert_not_called()
                self.assertIsNone(self.row("MANUFACTURER000001"))

    def test_auto_validates_actual_allocation_before_set_without_releasing_it(self):
        cli = FakeController()
        # Fits SQLite ManufacturingSN CHECK (32) but exceeds the 32-byte ManufacturingSN UTF-8 limit after allocate.
        serial = "é" * 17  # 34 UTF-8 bytes
        with patch.object(self.register.module, "format_serial", return_value=serial):
            result = self.ops.auto(cli, replace(self.board, manufacture_serial="OK"), self.values,
                                   external_tools_acknowledged=True)
        self.assertEqual(result.status, "failed")
        self.assertTrue(result.halt_batch)
        self.assertFalse(cli.write_commands)
        self.assertEqual(result.allocated_serial, serial)
        self.assertIn(result.allocated_serial, result.detail)
        self.assertEqual(self.register.snapshot_metadata("FLUSH_AD", serial), (None, "uncertain"))

    def test_blank_firmware_readback_allows_repeated_auto_to_allocate_again(self):
        for serial in ("MANUFACTURER000001", "MANUFACTURER000002"):
            result = self.ops.auto(FakeController(), self.board, self.values, external_tools_acknowledged=True)
            self.assertEqual(result.status, "assigned")
            self.assertEqual(result.allocated_serial, serial)
            self.assertEqual(result.values.serial, "")
            self.assertEqual(result.values.manufacture_serial, serial)
            self.assertEqual(self.row(serial), ("FLUSH_AD", "auto", 1))

    def test_auto_uses_shipped_json_mapping_and_rejects_unresolved_battery(self):
        for board in load_defaults():
            with self.subTest(board=board.board):
                cli = FakeController()
                result = self.ops.auto(cli, board, HardwareValues("", "", "", ""),
                                       external_tools_acknowledged=True)
                if "?" in board.revision or "?" in board.manufacture_serial:
                    self.assertEqual(result.status, "failed")
                    self.assertFalse(cli.write_commands)
                    self.assertIsNone(result.allocated_serial)
                    continue
                self.assertEqual(result.status, "assigned", result.detail)
                digits = self.register.module.counter_digits(result.allocated_serial)
                self.assertEqual(result.values, HardwareValues(
                    "", board.revision, board.manufacture_serial + digits,
                    str(board.firmware_behavior_id)))
                command = cli.write_commands[0]
                self.assertEqual((command.serial, command.revision, command.manufacture_serial,
                                  command.firmware_behavior_id),
                                 ("", board.revision, result.values.manufacture_serial,
                                  board.firmware_behavior_id))
                self.assertEqual(result.allocated_serial, result.values.manufacture_serial)
                self.assertEqual(self.row(result.allocated_serial), (board.board, "auto", board.firmware_behavior_id))
                self.assertIsNone(self.row(""))

    def test_auto_activity_error_after_allocation_reports_raw_reserved_key(self):
        calls = 0
        def active():
            nonlocal calls
            calls += 1
            if calls == 3:
                raise RuntimeError("session inspection failed")
            return True
        cli = FakeController()
        result = self.ops.auto(cli, self.board, self.values, active, external_tools_acknowledged=True)
        self.assertEqual(result.status, "failed")
        self.assertTrue(result.halt_batch)
        self.assertFalse(cli.write_commands)
        self.assertEqual(result.allocated_serial, "MANUFACTURER000001")
        self.assertEqual(result.values.serial, "")
        self.assertIn("serial MANUFACTURER000001 remains reserved", result.detail)
        self.assertEqual(self.register.snapshot_metadata("FLUSH_AD", "MANUFACTURER000001"), (None, "uncertain"))

    def test_manual_update_records_latest_submitted_uint32(self):
        first = FakeController()
        self.assertEqual(
            self.ops.update(first, self.board, HardwareValues("AD000123", "Aa.0", "AD000123", "0"),
                            external_tools_acknowledged=True).status,
            "assigned",
        )
        self.assertEqual(first.write_commands[0].manufacture_serial, "AD000123")
        self.assertEqual(self.row("AD000123"), ("FLUSH_AD", "manual", 0))
        second = FakeController()
        self.assertEqual(
            self.ops.update(second, self.board, HardwareValues("AD000123", "Aa.0", "AD000123", "4294967295"),
                            external_tools_acknowledged=True).status,
            "assigned",
        )
        self.assertEqual(self.row("AD000123"), ("FLUSH_AD", "manual", 4294967295))

    def reading(self, serial, manufacture_serial=None):
        return SimpleNamespace(result=Result.RESULT_OK,
                               data=McuResponseMsg.GET_HARDWARE_INFO_Response(
                                   serial=serial, revision="Aa.0",
                                   manufacture_serial=serial if manufacture_serial is None else manufacture_serial))

    def clear(self, cli):
        return self.ops.update(cli, self.board, HardwareValues("", "", "", ""), external_tools_acknowledged=True)

    def test_empty_update_clears_board_and_marks_old_serial_removed(self):
        self.register.prepare()
        self.register.record("FLUSH_AD", "AD000050")
        cli = FakeController(read_response=self.reading("AD000050"))
        result = self.clear(cli)
        self.assertEqual(result.status, "assigned", result.detail)
        self.assertIn("AD000050 marked removed", result.detail)
        self.assertEqual(len(cli.read_commands), 1)
        command = cli.write_commands[0]
        self.assertEqual((command.serial, command.revision, command.manufacture_serial), ("", "", ""))
        self.assertEqual(self.row("AD000050"), ("FLUSH_AD", "removed", None))
        self.register.record("FLUSH_AD", "AD000050")
        self.assertEqual(self.row("AD000050"), ("FLUSH_AD", "manual", None))

    def test_empty_update_with_unregistered_or_blank_old_serial(self):
        for serial, text in (("AD000077", "was not in the register"), ("", "no configured serial")):
            with self.subTest(serial=serial):
                cli = FakeController(read_response=self.reading(serial))
                result = self.clear(cli)
                self.assertEqual(result.status, "assigned")
                self.assertIn(text, result.detail)
                self.assertEqual(len(cli.write_commands), 1)
                self.assertIsNone(self.row("AD000077"))

    def test_empty_update_sends_no_set_when_old_serial_cannot_be_read(self):
        failed = SimpleNamespace(result=Result.RESULT_FAIL, data=McuResponseMsg.GET_HARDWARE_INFO_Response())
        cli = FakeController(read_response=failed)
        result = self.clear(cli)
        self.assertEqual(result.status, "failed")
        self.assertIn("SET was not sent", result.detail)
        self.assertFalse(cli.write_commands)

    def test_empty_update_clears_hardware_even_when_serial_registered_for_another_board(self):
        self.register.prepare()
        self.register.record("MCU", "AD000088")
        cli = FakeController(read_response=self.reading("AD000088"))
        result = self.clear(cli)
        self.assertEqual(result.status, "assigned", result.detail)
        self.assertEqual(len(cli.write_commands), 1)
        self.assertEqual(
            (cli.write_commands[0].serial, cli.write_commands[0].revision, cli.write_commands[0].manufacture_serial),
            ("", "", ""),
        )
        self.assertIn("remains registered for MCU", result.detail)
        self.assertEqual(self.row("AD000088"), ("MCU", "manual", None))

    def test_empty_update_set_failure_leaves_old_serial(self):
        self.register.prepare()
        self.register.record("FLUSH_AD", "AD000060")
        rejected = SimpleNamespace(result=Result.RESULT_FAIL, data=McuResponseMsg.SET_HARDWARE_INFO_Response())
        result = self.clear(FakeController(read_response=self.reading("AD000060"), write_responses=[rejected]))
        self.assertEqual(result.status, "failed")
        self.assertFalse(result.quarantine_session)
        self.assertEqual(self.row("AD000060"), ("FLUSH_AD", "manual", None))

    def test_prepare_migrates_legacy_source_check_and_keeps_rows(self):
        with closing(sqlite3.connect(self.path)) as connection:
            connection.executescript("""
                CREATE TABLE serial_counter (
                    prefix TEXT NOT NULL PRIMARY KEY CHECK (length(prefix) = 2),
                    next_value INTEGER NOT NULL CHECK (next_value >= 1));
                CREATE TABLE issued_serial (
                    serial TEXT NOT NULL PRIMARY KEY CHECK (length(serial) BETWEEN 1 AND 32),
                    board_type TEXT NOT NULL,
                    issued_at TEXT NOT NULL DEFAULT (datetime('now')),
                    host TEXT NOT NULL,
                    source TEXT NOT NULL DEFAULT 'auto' CHECK (source IN ('auto', 'manual')));
                ALTER TABLE issued_serial ADD COLUMN firmware_behavior INTEGER;
                CREATE INDEX issued_serial_board ON issued_serial(board_type);
                INSERT INTO issued_serial (serial, board_type, issued_at, host, source, firmware_behavior)
                    VALUES ('AD000001', 'FLUSH_AD', '2025-01-01 00:00:00', 'legacy-host', 'auto', 3);
            """)
        self.register.prepare()
        self.register.prepare()
        with closing(sqlite3.connect(self.path)) as connection:
            sql = connection.execute("SELECT sql FROM sqlite_master WHERE name = 'issued_serial'").fetchone()[0]
            self.assertIn("'removed'", sql)
            self.assertIn("ManufacturingSN", sql)
            self.assertEqual(connection.execute(
                'SELECT issued_at, host, source, firmware_behavior FROM issued_serial').fetchall(),
                [("2025-01-01 00:00:00", "legacy-host", "auto", 3)])
            self.assertIsNotNone(connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = 'issued_serial_board'").fetchone())
            self.assertIsNone(connection.execute(
                "SELECT 1 FROM sqlite_master WHERE name = 'issued_serial_migrating'").fetchone())
        self.assertTrue(self.register.mark_removed("FLUSH_AD", "AD000001"))
        self.assertEqual(self.row("AD000001"), ("FLUSH_AD", "removed", 3))
        self.assertEqual(
            self.register.allocator.allocate("FLUSH_AD", serial_prefix="AD"), "AD000002")

    def test_auto_discovers_configured_board_without_overwriting_behavior(self):
        self.register.prepare()
        self.register.record("FLUSH_AD", "AD000011")
        self.register.update_behavior("FLUSH_AD", "AD000011", 7, None)
        data = McuResponseMsg.GET_HARDWARE_INFO_Response(serial="AD000011", revision="Aa.0")
        cli = FakeController(read_response=SimpleNamespace(result=Result.RESULT_OK, data=data))
        result = self.ops.auto(cli, self.board, self.values, external_tools_acknowledged=True)
        self.assertEqual(result.status, "skipped")
        self.assertFalse(cli.write_commands)
        self.assertEqual(self.row("AD000011"), ("FLUSH_AD", "manual", 7))

    def test_auto_reports_cross_board_serial_conflict_without_write(self):
        self.register.prepare()
        self.register.record("CONTRAST_AD", "AD000011")
        data = McuResponseMsg.GET_HARDWARE_INFO_Response(serial="AD000011", revision="Aa.0")
        cli = FakeController(read_response=SimpleNamespace(result=Result.RESULT_OK, data=data))
        result = self.ops.auto(cli, self.board, self.values, external_tools_acknowledged=True)
        self.assertEqual(result.status, "failed")
        self.assertIn("CONTRAST_AD", result.detail)
        self.assertFalse(cli.write_commands)
        self.assertEqual(self.row("AD000011"), ("CONTRAST_AD", "manual", None))

    def test_configured_invalid_serial_is_never_overwritten(self):
        data = McuResponseMsg.GET_HARDWARE_INFO_Response(serial="HAS SPACE", revision="Aa.0")
        cli = FakeController(read_response=SimpleNamespace(result=Result.RESULT_OK, data=data))
        result = self.ops.auto(cli, self.board, self.values, external_tools_acknowledged=True)
        self.assertEqual(result.status, "failed")
        self.assertFalse(cli.write_commands)

    def test_missing_get_response_never_allocates(self):
        cli = FakeController(read_response=SimpleNamespace(result=Result.RESULT_FAIL, data=None))
        result = self.ops.auto(cli, self.board, self.values, external_tools_acknowledged=True)
        self.assertEqual(result.status, "failed")
        self.assertFalse(cli.write_commands)
        self.assertIsNone(self.row("MANUFACTURER000001"))

    def test_protocol_rejection_never_allocates_or_overwrites(self):
        response = SimpleNamespace(
            result=Result.RESULT_INVALID_STATE, data=McuResponseMsg.GET_HARDWARE_INFO_Response()
        )
        cli = FakeController(read_response=response)
        result = self.ops.auto(cli, self.board, self.values, external_tools_acknowledged=True)
        self.assertEqual(result.status, "failed")
        self.assertFalse(cli.write_commands)
        self.assertIsNone(self.row("MANUFACTURER000001"))

    def test_missing_set_response_warns_that_board_may_have_written(self):
        cli = FakeController(
            write_responses=[SimpleNamespace(result=Result.RESULT_FAIL, data=None)],
            digest_ok=False,
        )
        result = self.ops.auto(cli, self.board, self.values, external_tools_acknowledged=True)
        self.assertEqual(result.status, "failed")
        self.assertTrue(result.halt_batch)
        self.assertIn("may have been written", result.detail)
        self.assertEqual(result.allocated_serial, "MANUFACTURER000001")
        self.assertEqual(result.values.serial, "")
        self.assertEqual(result.values.manufacture_serial, "MANUFACTURER000001")
        self.assertIn("Serial MANUFACTURER000001 remains reserved", result.detail)
        self.assertEqual(self.row("MANUFACTURER000001"), ("FLUSH_AD", "auto", None))

    def test_explicit_write_failure_warns_and_continues_batch_without_disconnect(self):
        failed = SimpleNamespace(result=Result.RESULT_FAIL, data=McuResponseMsg.SET_HARDWARE_INFO_Response())
        cli = FakeController(write_responses=[failed, failed])
        result = self.ops.auto(cli, self.board, self.values, external_tools_acknowledged=True)
        self.assertEqual(result.status, "failed")
        self.assertEqual(len(cli.write_commands), 1)
        self.assertFalse(result.halt_batch or result.quarantine_session)
        self.assertIn("board", result.detail.lower())
        self.assertEqual(result.allocated_serial, "MANUFACTURER000001")
        self.assertIn("Serial MANUFACTURER000001 remains reserved", result.detail)
        self.assertEqual(self.row("MANUFACTURER000001"), ("FLUSH_AD", "auto", None))

    def _typed_get_fail(self):
        return SimpleNamespace(
            result=Result.RESULT_FAIL, data=McuResponseMsg.GET_HARDWARE_INFO_Response()
        )

    def test_auto_get_fail_probe_set_rejected_does_not_allocate(self):
        rejected = SimpleNamespace(result=Result.RESULT_FAIL, data=McuResponseMsg.SET_HARDWARE_INFO_Response())
        cli = FakeController(read_response=self._typed_get_fail(), write_responses=[rejected])
        result = self.ops.auto(cli, self.board, self.values, external_tools_acknowledged=True)
        self.assertEqual(result.status, "failed")
        self.assertEqual(len(cli.write_commands), 1)
        probe = cli.write_commands[0]
        self.assertEqual(
            (probe.serial, probe.revision, probe.manufacture_serial, probe.firmware_behavior_id),
            ("", "", "", 1),
        )
        self.assertFalse(result.halt_batch or result.quarantine_session)
        self.assertIsNone(result.allocated_serial)
        self.assertIsNone(self.row("MANUFACTURER000001"))
        self.assertIn("presence probe SET rejected", result.detail)
        self.assertNotIn("Accepted Auto-only risk", result.detail)

    def test_auto_get_fail_probe_ok_then_allocates_and_assigns(self):
        ok = SimpleNamespace(result=Result.RESULT_OK, data=McuResponseMsg.SET_HARDWARE_INFO_Response())
        cli = FakeController(read_response=self._typed_get_fail(), write_responses=[ok, ok])
        original_allocate = self.register.allocator.allocate

        def allocate_after_probe(*args, **kwargs):
            self.assertEqual(len(cli.write_commands), 1)
            self.assertIsNone(self.row("MANUFACTURER000001"))
            return original_allocate(*args, **kwargs)

        self.register.allocator.allocate = allocate_after_probe
        result = self.ops.auto(cli, self.board, self.values, external_tools_acknowledged=True)
        self.assertEqual(result.status, "assigned", result.detail)
        self.assertEqual(len(cli.write_commands), 2)
        probe, assign = cli.write_commands
        self.assertEqual(
            (probe.serial, probe.revision, probe.manufacture_serial, probe.firmware_behavior_id),
            ("", "", "", 1),
        )
        self.assertEqual(
            (assign.serial, assign.revision, assign.manufacture_serial, assign.firmware_behavior_id),
            ("", "Aa.0", "MANUFACTURER000001", 1),
        )
        self.assertEqual(result.allocated_serial, "MANUFACTURER000001")
        self.assertEqual(self.row("MANUFACTURER000001"), ("FLUSH_AD", "auto", 1))
        self.assertIn("Accepted Auto-only risk", result.detail)

    def test_auto_get_fail_probe_set_unknown_sync_rules_no_allocate(self):
        silent = SimpleNamespace(result=Result.RESULT_FAIL, data=None)
        for digest_ok, halt in ((True, False), (False, True)):
            with self.subTest(digest_ok=digest_ok):
                cli = FakeController(
                    read_response=self._typed_get_fail(),
                    write_responses=[silent],
                    digest_ok=digest_ok,
                )
                result = self.ops.auto(cli, self.board, self.values, external_tools_acknowledged=True)
                self.assertEqual(result.status, "failed")
                self.assertEqual(len(cli.write_commands), 1)
                self.assertEqual(
                    (cli.write_commands[0].serial, cli.write_commands[0].manufacture_serial),
                    ("", ""),
                )
                self.assertEqual(result.halt_batch, halt)
                self.assertFalse(result.quarantine_session)
                self.assertIsNone(result.allocated_serial)
                self.assertIsNone(self.row("MANUFACTURER000001"))
                self.assertIn("may have been cleared", result.detail)
                self.assertIn("no serial was allocated", result.detail)
                self.assertNotIn("Accepted Auto-only risk", result.detail)
                if digest_ok:
                    self.assertEqual(len(cli.digest_commands), 1)
                    self.assertIn("Link resynchronized", result.detail)
                else:
                    self.assertEqual(len(cli.digest_commands), HardwareOperations.SYNC_ATTEMPTS)

    def test_auto_get_fail_probe_ok_assign_fail_leaves_uncertain(self):
        ok = SimpleNamespace(result=Result.RESULT_OK, data=McuResponseMsg.SET_HARDWARE_INFO_Response())
        rejected = SimpleNamespace(result=Result.RESULT_FAIL, data=McuResponseMsg.SET_HARDWARE_INFO_Response())
        cli = FakeController(read_response=self._typed_get_fail(), write_responses=[ok, rejected])
        result = self.ops.auto(cli, self.board, self.values, external_tools_acknowledged=True)
        self.assertEqual(result.status, "failed")
        self.assertEqual(len(cli.write_commands), 2)
        self.assertEqual(
            (cli.write_commands[0].serial, cli.write_commands[0].manufacture_serial),
            ("", ""),
        )
        self.assertEqual(
            (cli.write_commands[1].serial, cli.write_commands[1].manufacture_serial),
            ("", "MANUFACTURER000001"),
        )
        self.assertEqual(result.allocated_serial, "MANUFACTURER000001")
        self.assertEqual(self.register.snapshot_metadata("FLUSH_AD", "MANUFACTURER000001"), (None, "uncertain"))
        self.assertFalse(result.halt_batch or result.quarantine_session)
        self.assertIn("Accepted Auto-only risk", result.detail)

    def test_read_get_fail_does_not_send_empty_set(self):
        cli = FakeController(read_response=self._typed_get_fail())
        result = self.ops.read(cli, self.board)
        self.assertEqual(result.status, "failed")
        self.assertFalse(cli.write_commands)
        self.assertFalse(result.halt_batch or result.quarantine_session)
        self.assertIn("RESULT_FAIL", result.detail)
        self.assertIn("manual Update", result.detail)

    def test_post_write_metadata_failure_is_reported_without_releasing_serial(self):
        with patch.object(self.register, "update_behavior", side_effect=sqlite3.OperationalError("disk error")):
            result = self.ops.auto(FakeController(), self.board, self.values, external_tools_acknowledged=True)
        self.assertEqual(result.status, "failed")
        self.assertIn("SET success", result.detail)
        self.assertIn("confirmation could not be recorded", result.detail)
        self.assertEqual(result.allocated_serial, "MANUFACTURER000001")
        self.assertEqual(result.values.serial, "")
        self.assertTrue(result.halt_batch and result.quarantine_session)
        self.assertIn("serial MANUFACTURER000001", result.detail)
        self.assertEqual(self.row("MANUFACTURER000001"), ("FLUSH_AD", "auto", None))

    def test_auto_confirmation_does_not_clear_newer_raw_key_reservation(self):
        cli = FakeController()
        def concurrent(command, response_delay=None):
            self.assertEqual(command.serial, "")
            self.assertEqual(command.manufacture_serial, "MANUFACTURER000001")
            self.assertEqual(response_delay, 0.1 + HardwareOperations.NVM_WRITE_EXTRA_RESPONSE_DELAY_S)
            # Simulate another tool re-reserving the same ManufacturingSN with a new token after our SET.
            self.register.record_uncertain("FLUSH_AD", "MANUFACTURER000001")
            return SimpleNamespace(result=Result.RESULT_OK, data=McuResponseMsg.SET_HARDWARE_INFO_Response())
        cli.send_set_hardware_info = concurrent
        result = self.ops.auto(cli, self.board, self.values, external_tools_acknowledged=True)
        self.assertEqual(result.status, "failed")
        self.assertTrue(result.halt_batch and result.quarantine_session)
        self.assertEqual(result.allocated_serial, "MANUFACTURER000001")
        self.assertIn("concurrently", result.detail)
        self.assertEqual(self.register.snapshot_metadata("FLUSH_AD", "MANUFACTURER000001"), (None, "uncertain"))
        self.assertIsNone(self.row(""))

    def test_manual_set_failure_reserves_serial_for_reconciliation(self):
        failed = SimpleNamespace(result=Result.RESULT_FAIL, data=McuResponseMsg.SET_HARDWARE_INFO_Response())
        cli = FakeController(write_responses=[failed])
        result = self.ops.update(cli, self.board, HardwareValues("AD000001", "Aa.0", "AD000001", "1"),
                                 external_tools_acknowledged=True)
        self.assertEqual(result.status, "failed")
        self.assertEqual(self.row("AD000001"), ("FLUSH_AD", "manual", None))

    def test_manual_update_marks_previous_serial_removed_when_replaced(self):
        self.register.prepare()
        self.register.record("FLUSH_AD", "AD000001")
        cli = FakeController(read_response=self.reading("AD000001"))
        result = self.ops.update(cli, self.board, HardwareValues("AD000002", "Aa.0", "AD000002", "1"),
                                 external_tools_acknowledged=True)
        self.assertEqual(result.status, "assigned", result.detail)
        self.assertIn("Old serial AD000001 marked removed", result.detail)
        self.assertEqual(self.row("AD000001"), ("FLUSH_AD", "removed", None))
        self.assertEqual(self.row("AD000002"), ("FLUSH_AD", "manual", 1))
        self.assertEqual(len(cli.read_commands), 1)
        self.assertEqual(cli.write_commands[0].serial, "AD000002")

    def test_manual_update_same_serial_does_not_mark_removed(self):
        self.register.prepare()
        self.register.record("FLUSH_AD", "AD000001")
        cli = FakeController(read_response=self.reading("AD000001"))
        result = self.ops.update(cli, self.board, HardwareValues("AD000001", "Bb.1", "AD000001", "3"),
                                 external_tools_acknowledged=True)
        self.assertEqual(result.status, "assigned", result.detail)
        self.assertNotIn("marked removed", result.detail)
        self.assertEqual(self.row("AD000001"), ("FLUSH_AD", "manual", 3))

    def test_manual_update_refreshes_subsystem_when_manufacturing_sn_already_registered(self):
        self.register.prepare()
        self.register.record("FLUSH_AD", "AD000001", subsystem_sn="OLD_SUB")
        with closing(sqlite3.connect(self.path)) as connection:
            self.assertEqual(
                connection.execute(
                    'SELECT "SubSystemSN", firmware_behavior FROM issued_serial WHERE "ManufacturingSN" = ?',
                    ("AD000001",),
                ).fetchone(),
                ("OLD_SUB", None),
            )
        cli = FakeController(read_response=self.reading("OLD_SUB", manufacture_serial="AD000001"))
        result = self.ops.update(
            cli, self.board, HardwareValues("NEW_SUB", "Bb.1", "AD000001", "5"),
            external_tools_acknowledged=True,
        )
        self.assertEqual(result.status, "assigned", result.detail)
        self.assertEqual(cli.write_commands[0].serial, "NEW_SUB")
        self.assertEqual(cli.write_commands[0].manufacture_serial, "AD000001")
        self.assertEqual(cli.write_commands[0].firmware_behavior_id, 5)
        self.assertEqual(self.row("AD000001"), ("FLUSH_AD", "manual", 5))
        with closing(sqlite3.connect(self.path)) as connection:
            self.assertEqual(
                connection.execute(
                    'SELECT "SubSystemSN", firmware_behavior, write_status FROM issued_serial '
                    'WHERE "ManufacturingSN" = ?',
                    ("AD000001",),
                ).fetchone(),
                ("NEW_SUB", 5, "confirmed"),
            )

    def test_manual_update_leaves_other_board_registration_when_replacing_on_device_serial(self):
        self.register.prepare()
        self.register.record("MCU", "AD000001")
        cli = FakeController(read_response=self.reading("AD000001"))
        result = self.ops.update(cli, self.board, HardwareValues("AD000002", "Aa.0", "AD000002", "1"),
                                 external_tools_acknowledged=True)
        self.assertEqual(result.status, "assigned", result.detail)
        self.assertIn("remains registered for MCU", result.detail)
        self.assertEqual(self.row("AD000001"), ("MCU", "manual", None))
        self.assertEqual(self.row("AD000002"), ("FLUSH_AD", "manual", 1))

    def test_uncertain_manual_update_preserves_previous_behavior_and_can_be_reconciled(self):
        serial = "AD000123"
        initial = self.ops.update(FakeController(), self.board, HardwareValues(serial, "Aa.0", serial, "7"),
                                  external_tools_acknowledged=True)
        self.assertEqual(initial.status, "assigned")
        failed = SimpleNamespace(result=Result.RESULT_FAIL, data=McuResponseMsg.SET_HARDWARE_INFO_Response())
        result = self.ops.update(
            FakeController(write_responses=[failed]), self.board, HardwareValues(serial, "Aa.0", serial, "9"),
            external_tools_acknowledged=True
        )
        self.assertEqual(result.status, "failed")
        self.assertEqual(self.row(serial), ("FLUSH_AD", "manual", 7))
        with closing(sqlite3.connect(self.path)) as connection:
            status = connection.execute(
                "SELECT write_status FROM issued_serial WHERE \"ManufacturingSN\" = ?", (serial,)
            ).fetchone()[0]
        self.assertEqual(status, "uncertain")
        previous = self.register.snapshot_reconciliation(self.board.board, serial)
        cli = FakeController()
        values = HardwareValues(serial, "Aa.0", serial, "9")
        pending = self.ops.update(cli, self.board, values, external_tools_acknowledged=True)
        self.assertEqual(pending.status, "confirmation_required")
        self.assertEqual((pending.confirmation.board, pending.confirmation.serial), (self.board.board, serial))
        self.assertFalse(cli.write_commands)
        self.assertEqual(self.row(serial), ("FLUSH_AD", "manual", 7))
        self.assertEqual(self.register.snapshot_reconciliation(self.board.board, serial), previous)
        resolved = self.ops.update(cli, self.board, values, external_tools_acknowledged=True,
                                   consent=pending.confirmation)
        self.assertEqual(resolved.status, "assigned")
        self.assertEqual(self.row(serial), ("FLUSH_AD", "manual", 9))
        with closing(sqlite3.connect(self.path)) as connection:
            status = connection.execute(
                "SELECT write_status FROM issued_serial WHERE \"ManufacturingSN\" = ?", (serial,)
            ).fetchone()[0]
        self.assertNotEqual(status, "uncertain")

    def test_unresolved_defaults_fail_without_write_or_allocation(self):
        for board in (replace(self.board, revision="?"), replace(self.board, manufacture_serial="?")):
            with self.subTest(board=board), patch.object(self.register.allocator, "allocate") as allocate:
                cli = FakeController()
                result = self.ops.auto(cli, board, self.values, external_tools_acknowledged=True)
                self.assertEqual(result.status, "failed")
                self.assertFalse(cli.write_commands)
                allocate.assert_not_called()
                self.assertIsNone(self.row("MANUFACTURER000001"))
        self.assertEqual(validate_values(self.board, HardwareValues("SN", "N/A", "N/A", "")).firmware_behavior,
                         str(self.board.firmware_behavior_id))

    def test_validation_enforces_byte_lengths_and_uint32(self):
        invalid = (
            HardwareValues("A" * 33, "Aa.0", "M", "1"),
            HardwareValues("SN", "é" * 5, "M", "1"),
            HardwareValues("SN", "Aa.0", "M" * 33, "1"),
            HardwareValues("SN", "Aa.0", "has space", "1"),
            HardwareValues("SN", "Aa.0", "SN", "-1"),
            HardwareValues("SN", "Aa.0", "SN", "4294967296"),
        )
        for values in invalid:
            with self.subTest(values=values), self.assertRaises(ValueError):
                validate_values(self.board, values)
        self.assertEqual(validate_values(self.board, HardwareValues("SN", "Aa.0", "SN", "0")).firmware_behavior, "0")

    def test_mcu_serial_cannot_exceed_firmware_storage(self):
        board = BoardDefaults(
            "MCU", "Aa.0", "M", 1, CommonEnums.HardwareType.Value("HARDWARE_TYPE_MCU")
        )
        self.assertEqual(validate_values(board, HardwareValues("A" * 31, "Aa.0", "M", "1")).serial, "A" * 31)
        with self.assertRaises(ValueError):
            validate_values(board, HardwareValues("A" * 32, "Aa.0", "M", "1"))

    def test_database_path_argument_is_used(self):
        register = SharedRegister(db_path=self.path)
        self.assertEqual(register.path, self.path)

    def test_allocator_is_local_and_default_register_is_under_home_db_dir(self):
        from service_tool import serial_allocator

        scripts_dir = Path(__file__).resolve().parents[1]
        self.assertEqual(Path(serial_allocator.__file__).resolve().parent, scripts_dir / "service_tool")
        self.assertEqual(
            Path(serial_allocator.default_db_path()),
            Path(serial_allocator.default_db_dir()) / serial_allocator.SERIAL_DB_FILENAME,
        )
        self.assertEqual(
            Path(serial_allocator.default_db_dir()).name,
            "db",
        )
        self.assertEqual(
            Path(serial_allocator.default_db_dir()).parent.name,
            "actargo_service_tool",
        )

    def test_migration_preserves_existing_rows_and_is_repeatable(self):
        self.register.allocator.record_manual("FLUSH_AD", "AD000005")
        self.register.prepare()
        self.register.prepare()
        self.assertEqual(self.row("AD000005"), ("FLUSH_AD", "manual", None))

    def test_concurrent_migration(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(SharedRegister(db_path=self.path).prepare) for _ in range(2)]
            for future in futures:
                future.result()
        self.register.record("FLUSH_AD", "AD000006")
        self.assertEqual(self.row("AD000006"), ("FLUSH_AD", "manual", None))

    def test_incompatible_register_is_reported_before_device_write(self):
        with closing(sqlite3.connect(self.path)) as connection:
            connection.execute("CREATE TABLE issued_serial (\"ManufacturingSN\" TEXT PRIMARY KEY)")
            connection.commit()
        cli = FakeController()
        result = self.ops.update(cli, self.board, HardwareValues("AD000001", "Aa.0", "AD000001", "1"),
                                 external_tools_acknowledged=True)
        self.assertEqual(result.status, "failed")
        self.assertIn("incompatible", result.detail)
        self.assertFalse(cli.write_commands)

    def test_metadata_update_detects_intervening_changes(self):
        self.register.prepare()
        self.register.record("FLUSH_AD", "AD000001")
        previous = self.register.snapshot("FLUSH_AD", "AD000001")
        self.register.update_behavior("FLUSH_AD", "AD000001", 7, previous)
        with self.assertRaisesRegex(RuntimeError, "concurrently"):
            self.register.update_behavior("FLUSH_AD", "AD000001", 8, previous)
        self.assertEqual(self.row("AD000001"), ("FLUSH_AD", "manual", 7))

    def test_json_duplicate_keys_and_invalid_values_are_rejected(self):
        path = Path(self.prefix + "_defaults.json")
        for text in (
            '{"boards": [], "boards": []}',
            '{"boards": [{"board": "FLUSH_AD", "revision": "Aa.0", '
            '"manufacture_serial": "M", "firmware_behavior_id": true}]}',
            '{"boards": [{"board": "NOT_A_BOARD", "revision": "Aa.0", '
            '"manufacture_serial": "M", "firmware_behavior_id": 1}]}',
            '{"boards": [{"board": "MP", "revision": "Aa.0", '
            '"manufacture_serial": "M", "firmware_behavior_id": 1}]}',
        ):
            with self.subTest(text=text):
                path.write_text(text, encoding="utf-8")
                with self.assertRaises(ValueError):
                    load_defaults(path)

    def test_missing_config_reports_path(self):
        path = Path(self.prefix + "_missing.json")
        with self.assertRaisesRegex(ValueError, "missing.json"):
            load_defaults(path)

    def test_json_board_order_and_behavior_are_configurable(self):
        path = Path(self.prefix + "_defaults.json")
        rows = [
            {"board": "BASE", "revision": "Aa.0", "manufacture_serial": "BS", "firmware_behavior_id": 5},
            {"board": "MCU", "revision": "Ba.0", "manufacture_serial": "MC", "firmware_behavior_id": 0},
        ]
        path.write_text(json.dumps({"boards": rows}), encoding="utf-8")
        boards = load_defaults(path)
        self.assertEqual([board.board for board in boards], ["BASE", "MCU"])
        self.assertEqual([board.firmware_behavior_id for board in boards], [5, 0])
        self.assertEqual(
            validate_values(boards[0], HardwareValues("SN", "Aa.0", "BS", "")).firmware_behavior, "5"
        )


if __name__ == "__main__":
    unittest.main()
