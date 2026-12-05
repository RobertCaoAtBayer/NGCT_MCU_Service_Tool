"""Tests for watchdog stack-log reconstruction."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from watchdog_stack_trace import (
    MotImage,
    is_valid_user_stack_pointer,
    is_watchdog_diagnostic_symbol,
    load_capture,
    load_symbols,
    reconstruct_trace,
)


def s3_record(address: int, data: bytes) -> str:
    body = address.to_bytes(4, byteorder="big") + data
    count = len(body) + 1
    checksum = (~(count + sum(body))) & 0xFF
    return f"S3{count:02X}{body.hex().upper()}{checksum:02X}\n"


class TestWatchdogStackTrace(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.directory = Path(self.temporary_directory.name)

    def tearDown(self) -> None:
        self.temporary_directory.cleanup()

    def test_load_capture_and_reconstruct_trace(self) -> None:
        log_path = self.directory / "watchdog.log"
        log_path.write_text(
            "\n".join(
                [
                    '[WATCHDOG FAULT] reason=STACK_OVERFLOW task="LED_task" '
                    "TCB 0x0000F1D8 extra=0",
                    '[WATCHDOG STACK] lowest headroom task="LED_task" words=12',
                    '[WATCHDOG DIAGNOSTIC] timeout task "Injector_ta", '
                    "TCB 0x00012340, SP 0x00020000, PC 0xFFE00004, PSW 0x00010000",
                    "[WDT_STACK] ISP SP=0x0001F000 WORDS=2",
                    "[WDT_STACK] ISP 0x0001F000: 0xFFE00008",
                    "[WDT_STACK] ISP 0x0001F004: 0x00010000",
                    "[WDT_STACK] USP SP=0x00020000 WORDS=3",
                    "[WDT_STACK] USP 0x00020000: 0x12345678",
                    "[WDT_STACK] USP 0x00020004: 0xFFE00012",
                    "[WDT_STACK] USP 0x00020008: 0xFFE00044",
                ]
            ),
            encoding="utf-8",
        )

        map_path = self.directory / "firmware.map"
        map_path.write_text(
            "\n".join(
                [
                    "_first_function",
                    "                                  ffe00000        20   func ,g         *",
                    "_second_function",
                    "                                  ffe00040        20   func ,l         *",
                ]
            ),
            encoding="utf-8",
        )

        mot_path = self.directory / "firmware.mot"
        mot_path.write_text(
            s3_record(0xFFE00000, bytes(range(0x60))),
            encoding="ascii",
        )

        capture = load_capture(log_path)
        symbols = load_symbols(map_path)
        image = MotImage.load(mot_path)
        frames = reconstruct_trace(capture, symbols, image)

        self.assertEqual(capture.task_name, "Injector_ta")
        self.assertEqual(capture.stack_pointer, 0x00020000)
        self.assertEqual(capture.program_status_word, 0x00010000)
        self.assertEqual(capture.interrupt_stack_pointer, 0x0001F000)
        self.assertIsNotNone(capture.fault)
        self.assertEqual(capture.fault.reason, "STACK_OVERFLOW")
        self.assertEqual(capture.fault.task_name, "LED_task")
        self.assertEqual(capture.low_stack_task_name, "LED_task")
        self.assertEqual(capture.low_stack_words, 12)
        self.assertEqual(
            [(frame[0], frame[1], frame[2].name) for frame in frames],
            [
                ("PC", 0xFFE00004, "_first_function"),
                ("ISP", 0xFFE00008, "_first_function"),
                ("USP", 0xFFE00012, "_first_function"),
                ("USP", 0xFFE00044, "_second_function"),
            ],
        )

    def test_load_capture_accepts_legacy_untagged_log(self) -> None:
        log_path = self.directory / "watchdog.log"
        log_path.write_text(
            "\n".join(
                [
                    '[WATCHDOG DIAGNOSTIC] timeout task "Task", '
                    "TCB 0x00012340, SP 0x00020000, PC 0xFFE00004",
                    "[WDT_STACK] SP=0x00020000 WORDS=1",
                    "[WDT_STACK] 0x00020000: 0xFFE00012",
                ]
            ),
            encoding="utf-8",
        )

        capture = load_capture(log_path)

        self.assertEqual(capture.stack_words, ((0x00020000, 0xFFE00012),))
        self.assertEqual(capture.interrupt_stack_words, ())
        self.assertIsNone(capture.program_status_word)
        self.assertIsNone(capture.fault)

    def test_rejects_incomplete_stack_log(self) -> None:
        log_path = self.directory / "watchdog.log"
        log_path.write_text(
            "\n".join(
                [
                    '[WATCHDOG DIAGNOSTIC] timeout task "Task", '
                    "TCB 0x00012340, SP 0x00020000, PC 0xFFE00004",
                    "[WDT_STACK] USP SP=0x00020000 WORDS=2",
                    "[WDT_STACK] USP 0x00020000: 0xFFE00012",
                ]
            ),
            encoding="utf-8",
        )

        with self.assertRaisesRegex(ValueError, "declares 2 words"):
            load_capture(log_path)

    def test_rejects_invalid_mot_checksum(self) -> None:
        mot_path = self.directory / "firmware.mot"
        mot_path.write_text(
            s3_record(0xFFE00000, b"\x01\x02")[:-3] + "00\n",
            encoding="ascii",
        )

        with self.assertRaisesRegex(ValueError, "checksum"):
            MotImage.load(mot_path)

    def test_user_stack_pointer_validation(self) -> None:
        self.assertTrue(is_valid_user_stack_pointer(0x00020000))
        self.assertFalse(is_valid_user_stack_pointer(0xFFFFFF51))
        self.assertFalse(is_valid_user_stack_pointer(0x00020001))
        self.assertFalse(is_valid_user_stack_pointer(0x00080000))

    def test_watchdog_diagnostic_symbol_detection(self) -> None:
        self.assertTrue(
            is_watchdog_diagnostic_symbol("_watchdog_diagnostic_copy_task_name")
        )
        self.assertTrue(is_watchdog_diagnostic_symbol("_watchdog_timeout_callback"))
        self.assertFalse(is_watchdog_diagnostic_symbol("_HAL_motor_interrupt_update"))

    def test_load_capture_accepts_corrupt_usp_zero_word_window(self) -> None:
        log_path = self.directory / "watchdog.log"
        log_path.write_text(
            "\n".join(
                [
                    '[WATCHDOG DIAGNOSTIC] timeout task "LED_task", '
                    "TCB 0x0000F1D8, SP 0xFFFFFF51, PC 0xFFE798D7, PSW 0x0E030005",
                    "[WDT_STACK] ISP SP=0x00001FA0 WORDS=1",
                    "[WDT_STACK] ISP 0x00001FA0: 0xFFE00008",
                    "[WDT_STACK] USP SP=0xFFFFFF51 WORDS=0",
                ]
            ),
            encoding="utf-8",
        )

        capture = load_capture(log_path)

        self.assertEqual(capture.stack_pointer, 0xFFFFFF51)
        self.assertEqual(capture.stack_words, ())
        self.assertFalse(is_valid_user_stack_pointer(capture.stack_pointer))


if __name__ == "__main__":
    unittest.main()
