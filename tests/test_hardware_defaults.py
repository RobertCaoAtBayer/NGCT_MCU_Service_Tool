import json
import sys
import unittest
from pathlib import Path


DEFAULTS_PATH = Path(__file__).resolve().parents[1] / "service_tool" / "defaults" / "hardware_info_defaults.json"


class HardwareDefaultsTest(unittest.TestCase):
    def test_board_defaults_have_expected_types(self):
        with DEFAULTS_PATH.open(encoding="utf-8") as file:
            data = json.load(file)

        self.assertEqual(list(data), ["boards"])
        self.assertTrue(data["boards"])
        self.assertEqual(len(data["boards"]), len({row["board"] for row in data["boards"]}))
        for row in data["boards"]:
            with self.subTest(board=row["board"]):
                self.assertEqual(
                    set(row), {"board", "revision", "manufacture_serial", "firmware_behavior_id"}
                )
                self.assertIsInstance(row["board"], str)
                self.assertIsInstance(row["revision"], str)
                self.assertIsInstance(row["manufacture_serial"], str)
                self.assertLessEqual(len(row["revision"].encode("utf-8")), 8)
                self.assertLessEqual(len(row["manufacture_serial"].encode("utf-8")), 32)
                for field in ("revision", "manufacture_serial"):
                    self.assertFalse(any(char.isspace() or char == "," for char in row[field]))
                self.assertIs(type(row["firmware_behavior_id"]), int)
                self.assertGreaterEqual(row["firmware_behavior_id"], 0)
                self.assertLessEqual(row["firmware_behavior_id"], 0xFFFFFFFF)

    def test_configured_boards_have_protocol_values_and_manufacture_templates(self):
        scripts_dir = DEFAULTS_PATH.parent.parent
        sys.path.insert(0, str(scripts_dir))
        try:
            from pycli import CommonEnums

            with DEFAULTS_PATH.open(encoding="utf-8") as file:
                boards = json.load(file)["boards"]
            for entry in boards:
                with self.subTest(board=entry["board"]):
                    self.assertIn("HARDWARE_TYPE_" + entry["board"], CommonEnums.HardwareType.keys())
                    self.assertTrue(entry["manufacture_serial"].strip())
        finally:
            del sys.path[0]


if __name__ == "__main__":
    unittest.main()
