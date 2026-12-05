import sys
import tempfile
import threading
import time
import tkinter as tk
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from service_tool.app import ConnectionConfig, LaunchConfig, ServiceToolApp
from service_tool.firmware_upgrade_window import FirmwareUpgradeFrame
from service_tool_test_support import clear_tk_traces, collect_tk_objects


class FirmwareUpgradeFrameTest(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk display unavailable: {exc}")
        self.root.withdraw()
        self.addCleanup(self._cleanup_tk)
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.recent_path = str(Path(self.dir.name) / "recent.json")
        self.mot_path = Path(self.dir.name) / "fw.mot"
        self.mot_path.write_text("S0040000FF\n", encoding="utf-8")
        self.prepare = MagicMock()
        self.restore = MagicMock()
        self.status = []
        self.frame = FirmwareUpgradeFrame(
            self.root,
            prepare_ports=self.prepare,
            restore_ports=self.restore,
            recent_path=self.recent_path,
            status_sink=self.status.append,
        )
        self.frame.pack(fill=tk.BOTH, expand=True)

    def _cleanup_tk(self):
        try:
            self.root.after_cancel("all")
        except tk.TclError:
            pass
        clear_tk_traces(self.root)
        collect_tk_objects()
        try:
            self.root.destroy()
        except tk.TclError:
            pass

    def _pump(self, seconds: float = 0.4) -> None:
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            self.root.update()
            time.sleep(0.02)

    def test_upgrade_closes_ports_then_restores(self):
        self.frame._file_path.set(str(self.mot_path))
        opened = MagicMock()
        do_upgrade = MagicMock(return_value=True)

        def fake_import():
            return do_upgrade, MagicMock(return_value=opened)

        with patch("tkinter.messagebox.askokcancel", return_value=True), patch(
            "service_tool.firmware_upgrade_window._import_programmer", side_effect=fake_import
        ):
            self.frame._on_upgrade()
            self._pump(1.0)

        self.prepare.assert_called_once()
        do_upgrade.assert_called_once()
        args, kwargs = do_upgrade.call_args
        self.assertEqual(args[0], str(self.mot_path))
        self.assertIs(kwargs.get("ftdi_file_handle"), opened)
        self.restore.assert_called_once()
        self.assertFalse(self.frame._upgrade_in_progress)
        self.assertTrue(any("reopen" in s.lower() or "complete" in s.lower() for s in self.status))

    def test_upgrade_restores_ports_after_failure(self):
        self.frame._file_path.set(str(self.mot_path))

        def boom():
            raise RuntimeError("no FTDI")

        def fake_import():
            return MagicMock(), boom

        with patch("tkinter.messagebox.askokcancel", return_value=True), patch(
            "service_tool.firmware_upgrade_window._import_programmer", side_effect=fake_import
        ):
            self.frame._on_upgrade()
            self._pump(1.0)

        self.prepare.assert_called_once()
        self.restore.assert_called_once()
        self.assertFalse(self.frame._upgrade_in_progress)

    def test_prepare_failure_skips_flash_but_restores(self):
        self.frame._file_path.set(str(self.mot_path))
        self.prepare.side_effect = RuntimeError("still connected")
        with patch("tkinter.messagebox.askokcancel", return_value=True), patch(
            "service_tool.firmware_upgrade_window._import_programmer"
        ) as importer:
            self.frame._on_upgrade()
            self._pump(0.5)
        importer.assert_not_called()
        self.restore.assert_called_once()
        self.assertFalse(self.frame._upgrade_in_progress)


class FirmwareUpgradeAppMenuTest(unittest.TestCase):
    def test_menu_and_window_exist(self):
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk display unavailable: {exc}")
        root.withdraw()
        self.addCleanup(lambda: clear_tk_traces(root))
        launch = LaunchConfig(
            ConnectionConfig("usb", port="COM1", debug_port="COM9"),
            output_dir=tempfile.mkdtemp(),
            db_dir=tempfile.mkdtemp(),
        )
        with patch.object(ServiceToolApp, "auto_connect", lambda self: None), patch(
            "service_tool.app.DigestWorker"
        ) as worker_cls:
            worker = worker_cls.return_value
            worker.connected = False
            worker.ui_queue = __import__("queue").Queue()
            worker.session = 0
            app = ServiceToolApp(root, launch)
        self.addCleanup(root.destroy)
        self.assertTrue(hasattr(app, "_fw_win"))
        self.assertTrue(hasattr(app, "_fw"))
        labels = []
        menubar = root.nametowidget(root["menu"])
        file_menu = None
        for i in range(menubar.index("end") + 1):
            if menubar.type(i) != "cascade":
                continue
            if menubar.entrycget(i, "label") == "File":
                file_menu = root.nametowidget(menubar.entrycget(i, "menu"))
                break
        self.assertIsNotNone(file_menu)
        for i in range(file_menu.index("end") + 1):
            if file_menu.type(i) == "command":
                labels.append(file_menu.entrycget(i, "label"))
        self.assertIn("Firmware upgrade", labels)
        self.assertIsInstance(app._fw, FirmwareUpgradeFrame)
        # Show path should not raise (parent root is withdrawn in tests).
        app._show_firmware_upgrade()

    def test_prepare_and_restore_ports(self):
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk display unavailable: {exc}")
        root.withdraw()
        launch = LaunchConfig(
            ConnectionConfig("usb", port="COM1", debug_port="COM9"),
            output_dir=tempfile.mkdtemp(),
            db_dir=tempfile.mkdtemp(),
        )
        with patch.object(ServiceToolApp, "auto_connect", lambda self: None), patch(
            "service_tool.app.DigestWorker"
        ) as worker_cls:
            worker = worker_cls.return_value
            worker.connected = True
            worker.ui_queue = __import__("queue").Queue()
            worker.session = 1
            worker.disconnect = MagicMock(
                side_effect=lambda: setattr(worker, "connected", False)
            )
            app = ServiceToolApp(root, launch)
            app._worker = worker
            app.auto_connect = MagicMock()
            with patch(
                "service_tool.app.preflight_usb_ports", return_value=("COM2", "COM10")
            ):
                app._prepare_ports_for_firmware_upgrade()
                worker.disconnect.assert_called()
                app._restore_ports_after_firmware_upgrade()
        self.addCleanup(root.destroy)
        self.assertEqual(app._connection.port, "COM2")
        self.assertEqual(app._connection.debug_port, "COM10")
        app.auto_connect.assert_called_once()


if __name__ == "__main__":
    unittest.main()
