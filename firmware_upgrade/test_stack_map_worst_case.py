"""Tests for stack_map_worst_case parser."""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from firmware_upgrade.stack_map_worst_case import _render_markdown_table, find_symbol_reports


MAP_TEXT = """
FILE=.\\src\\HAL\\HAL_Motor.obj
  _HAL_motor_adjust_incremental_decoder_index_position
                                  ffe683ad        44   func ,g         2
  _HAL_motor_interrupt_update_linear_position_with_incremental_decoder
                                  ffe6f9b9       12d   func ,g         1
                 _HAL_motor_adjust_incremental_decoder_index_position
                                 ffe683ad 0288(ffe692f4:P)
                                          0288(ffe693f5:P)
                 _HAL_motor_interrupt_update_linear_position_with_incremental_decoder
                                 ffe6f9b9 0373(ffe80dd5:P)
""".strip()


class TestStackMapWorstCase(unittest.TestCase):
    def test_extracts_worst_case_values(self) -> None:
        reports = find_symbol_reports(
            MAP_TEXT,
            [
                "_HAL_motor_interrupt_update_linear_position_with_incremental_decoder",
                "_HAL_motor_adjust_incremental_decoder_index_position",
            ],
        )

        interrupt = reports[0]
        adjust = reports[1]

        self.assertEqual(interrupt.worst_case, 373)
        self.assertEqual(interrupt.min_case, 373)
        self.assertEqual(interrupt.call_path_entry_count, 1)
        self.assertEqual(interrupt.occurrence_count, 2)
        self.assertEqual(interrupt.unique_values, (373,))

        self.assertEqual(adjust.worst_case, 288)
        self.assertEqual(adjust.min_case, 288)
        self.assertEqual(adjust.call_path_entry_count, 2)
        self.assertEqual(adjust.occurrence_count, 2)
        self.assertEqual(adjust.unique_values, (288,))

    def test_handles_missing_symbol(self) -> None:
        reports = find_symbol_reports(MAP_TEXT, ["_SymbolNotFound"])

        report = reports[0]
        self.assertEqual(report.symbol, "_SymbolNotFound")
        self.assertIsNone(report.worst_case)
        self.assertEqual(report.call_path_entry_count, 0)
        self.assertEqual(report.occurrence_count, 0)

    def test_renders_markdown_table(self) -> None:
        reports = find_symbol_reports(
            MAP_TEXT,
            ["_HAL_motor_interrupt_update_linear_position_with_incremental_decoder"],
        )

        markdown = _render_markdown_table(reports)

        self.assertIn("| Symbol | Worst | Min | CallEntries | Occurrences | MapLines | UniqueValues |", markdown)
        self.assertIn("_HAL_motor_interrupt_update_linear_position_with_incremental_decoder", markdown)
        self.assertIn("| 373 | 373 | 1 | 2 |", markdown)

    def test_cli_writes_output_file(self) -> None:
        with tempfile.TemporaryDirectory() as directory_name:
            directory = Path(directory_name)
            map_path = directory / "sample.map"
            output_path = directory / "stack-report.md"
            map_path.write_text(MAP_TEXT, encoding="utf-8")

            script_path = (
                Path(__file__).resolve().parent / "stack_map_worst_case.py"
            )
            command = [
                sys.executable,
                str(script_path),
                str(map_path),
                "--markdown",
                "--output",
                str(output_path),
            ]
            result = subprocess.run(
                command,
                capture_output=True,
                text=True,
                check=False,
            )

            self.assertEqual(result.returncode, 0)
            self.assertTrue(output_path.exists())
            output_text = output_path.read_text(encoding="utf-8")
            self.assertIn("| Symbol | Worst | Min |", output_text)
            self.assertIn("_HAL_motor_interrupt_update_linear_position_with_incremental_decoder", output_text)

    def test_cli_output_dash_writes_stdout(self) -> None:
        with tempfile.TemporaryDirectory() as directory_name:
            directory = Path(directory_name)
            map_path = directory / "sample.map"
            map_path.write_text(MAP_TEXT, encoding="utf-8")

            script_path = Path(__file__).resolve().parent / "stack_map_worst_case.py"
            command = [
                sys.executable,
                str(script_path),
                str(map_path),
                "--markdown",
                "--output",
                "-",
            ]
            result = subprocess.run(
                command,
                capture_output=True,
                text=True,
                check=False,
                cwd=directory,
            )

            self.assertEqual(result.returncode, 0)
            self.assertIn("| Symbol | Worst | Min |", result.stdout)
            self.assertFalse((directory / "-").exists())


if __name__ == "__main__":
    unittest.main()
