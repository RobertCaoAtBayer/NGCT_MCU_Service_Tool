"""Lock Fill always enqueueing ARG_VOLUME_TO_MAX (-1), independent of Volume/Max UI."""

import sys
import tkinter as tk
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pycli import ARG_VOLUME_TO_MAX, MotorIndex
from service_tool.motor_tab import MotorTab
from service_tool_test_support import clear_tk_traces, collect_tk_objects


class RecordingWorker:
    def __init__(self):
        self.calls = []

    def enqueue(self, label, fn, urgent=False):
        self.calls.append((label, fn, urgent))


class MotorTabFillTest(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk display unavailable: {exc}")
        self.root.withdraw()
        self.worker = RecordingWorker()
        self.tab = MotorTab(self.root, self.worker)
        self.root.update_idletasks()

    def tearDown(self):
        if getattr(self, "root", None) is None:
            return
        clear_tk_traces(self.root)
        self.root.destroy()
        self.tab = None
        self.root = None
        collect_tk_objects()

    def _fill_volume_x10(self, motor: MotorIndex) -> int:
        self.worker.calls.clear()
        self.tab._on_fill(motor)
        self.assertEqual(len(self.worker.calls), 1)
        label, fn, urgent = self.worker.calls[0]
        self.assertEqual(label, "FILL")
        self.assertFalse(urgent)

        captured = []

        def send_fill(cmd):
            captured.append(cmd)
            return SimpleNamespace(result=0, data=None)

        fn(SimpleNamespace(send_fill=send_fill))
        self.assertEqual(len(captured), 1)
        self.assertEqual(captured[0].motor, motor)
        return captured[0].volume_x10

    def test_fill_always_uses_arg_volume_to_max_when_volume_entry_set(self):
        """Fill ignores Volume entry / Max checkbox; always volume_x10=-1."""
        self.tab._volume.set("50.0")
        self.tab._max_volume.set(False)
        self.assertEqual(self.tab._volume_x10(), 500)
        self.assertEqual(ARG_VOLUME_TO_MAX, -1)

        for motor in (
            MotorIndex.MOTOR_FLUSH,
            MotorIndex.MOTOR_CONTRAST,
            MotorIndex.MOTOR_ALL,
        ):
            with self.subTest(motor=motor):
                self.assertEqual(self._fill_volume_x10(motor), ARG_VOLUME_TO_MAX)

    def test_fill_still_max_when_max_checkbox_checked(self):
        self.tab._volume.set("12.5")
        self.tab._max_volume.set(True)
        self.assertEqual(self.tab._volume_x10(), ARG_VOLUME_TO_MAX)
        self.assertEqual(
            self._fill_volume_x10(MotorIndex.MOTOR_FLUSH),
            ARG_VOLUME_TO_MAX,
        )


if __name__ == "__main__":
    unittest.main()
