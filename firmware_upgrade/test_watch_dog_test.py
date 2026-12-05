"""Tests for watch_dog_test.py without hardware access."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from .watch_dog_test import (
    COMMANDS,
    CommandResult,
    TextCollector,
    command_log_path,
    command_slug,
    print_summary,
    resolve_output_file,
)


class TestWatchDogTest(unittest.TestCase):
    def test_command_slug_collapses_spacing(self) -> None:
        self.assertEqual(command_slug("watchdog"), "watchdog")
        self.assertEqual(command_slug("debug_string task_assert"), "debug_string_task_assert")
        self.assertEqual(command_slug("debug_string  TASK_MALLOC"), "debug_string_task_malloc")

    def test_command_log_path_includes_index_and_slug(self) -> None:
        output = Path("watchdog.log")
        path = command_log_path(output, 1, COMMANDS[0])
        self.assertEqual(path.name, "watchdog.cmd01.watchdog.log")

    def test_text_collector_wait_for_and_slice(self) -> None:
        collector = TextCollector()
        collector.append("abc")
        collector.append("[WDT_STACK]\n")

        start = 0
        self.assertTrue(collector.wait_for(start, "[WDT_STACK]", 0.01))
        self.assertEqual(collector.slice(0), "abc[WDT_STACK]\n")

    def test_print_summary_smoke(self) -> None:
        with tempfile.TemporaryDirectory() as directory_name:
            log_path = Path(directory_name) / "sample.log"
            log_path.write_text("test", encoding="utf-8")
            results = [
                CommandResult(
                    command="watchdog",
                    log_file=log_path,
                    verifier_return_code=0,
                    verifier_stdout="",
                    verifier_stderr="",
                    has_watchdog_marker=True,
                    has_stack_marker=True,
                    has_reset_marker=True,
                )
            ]
            print_summary(results)

    def test_resolve_output_file_for_directory(self) -> None:
        with tempfile.TemporaryDirectory() as directory_name:
            directory = Path(directory_name)
            resolved = resolve_output_file(directory)
            self.assertEqual(resolved, directory / "watchdog_full.log")

    def test_resolve_output_file_for_file_path(self) -> None:
        output = Path("watchdog_capture.log")
        self.assertEqual(resolve_output_file(output), output)


if __name__ == "__main__":
    unittest.main()
