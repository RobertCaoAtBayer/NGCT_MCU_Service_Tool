"""Path-resolution coverage for default_handshake_path (Darwin / Linux / Windows)."""
import os
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from service_tool.usb_handshake import (
    UsbHandshakeError,
    UsbHandshakeJournal,
    default_handshake_path,
)


class DefaultHandshakePathTest(unittest.TestCase):
    def test_darwin_uses_application_support_under_home(self):
        with TemporaryDirectory() as home:
            with patch("service_tool.usb_handshake.os.name", "posix"), \
                 patch("service_tool.usb_handshake.sys.platform", "darwin"), \
                 patch("service_tool.usb_handshake.os.path.expanduser", return_value=home):
                path = default_handshake_path()
            self.assertEqual(
                path,
                os.path.join(
                    home, "Library", "Application Support", "Actargo", "ServiceTool",
                    "usb_handshake_state.sqlite3",
                ),
            )

    def test_linux_uses_xdg_data_home_when_set(self):
        with TemporaryDirectory() as root:
            xdg = os.path.join(root, "xdg-data")
            with patch("service_tool.usb_handshake.os.name", "posix"), \
                 patch("service_tool.usb_handshake.sys.platform", "linux"), \
                 patch.dict(os.environ, {"XDG_DATA_HOME": xdg}, clear=False):
                path = default_handshake_path()
            self.assertEqual(
                path,
                os.path.join(xdg, "Actargo", "ServiceTool", "usb_handshake_state.sqlite3"),
            )

    def test_linux_falls_back_to_local_share_when_xdg_unset(self):
        with TemporaryDirectory() as home:
            environ = {k: v for k, v in os.environ.items() if k != "XDG_DATA_HOME"}
            with patch("service_tool.usb_handshake.os.name", "posix"), \
                 patch("service_tool.usb_handshake.sys.platform", "linux"), \
                 patch("service_tool.usb_handshake.os.path.expanduser", return_value=home), \
                 patch.dict(os.environ, environ, clear=True):
                path = default_handshake_path()
            self.assertEqual(
                path,
                os.path.join(
                    home, ".local", "share", "Actargo", "ServiceTool",
                    "usb_handshake_state.sqlite3",
                ),
            )

    def test_windows_uses_programdata(self):
        buffer = MagicMock()
        buffer.value = r"C:\ProgramData"
        windll = MagicMock()
        windll.shell32.SHGetFolderPathW.return_value = 0
        with patch("service_tool.usb_handshake.os.name", "nt"), \
             patch("service_tool.usb_handshake.ctypes.create_unicode_buffer", return_value=buffer), \
             patch("service_tool.usb_handshake.ctypes.windll", windll, create=True):
            path = default_handshake_path()
        self.assertEqual(
            path,
            os.path.join(r"C:\ProgramData", "Actargo", "ServiceTool", "usb_handshake_state.sqlite3"),
        )
        windll.shell32.SHGetFolderPathW.assert_called_once()

    def test_default_journal_locked_creates_state_and_lock_under_temp_home(self):
        with TemporaryDirectory() as home:
            with patch("service_tool.usb_handshake.os.name", "posix"), \
                 patch("service_tool.usb_handshake.sys.platform", "darwin"), \
                 patch("service_tool.usb_handshake.os.path.expanduser", return_value=home):
                journal = UsbHandshakeJournal()
                expected = os.path.abspath(
                    os.path.join(
                        home, "Library", "Application Support", "Actargo", "ServiceTool",
                        "usb_handshake_state.sqlite3",
                    )
                )
                self.assertEqual(journal.path, expected)
                with journal.locked():
                    token, port = journal.pending()
                self.assertTrue(token)
                self.assertTrue(port)
                self.assertTrue(os.path.isfile(expected))
                self.assertTrue(os.path.isfile(expected + ".lock.sqlite3"))

    def test_unresolved_home_raises_usb_handshake_error(self):
        for bad_home in ("", "~"):
            with self.subTest(home=bad_home):
                with patch("service_tool.usb_handshake.os.name", "posix"), \
                     patch("service_tool.usb_handshake.sys.platform", "darwin"), \
                     patch("service_tool.usb_handshake.os.path.expanduser", return_value=bad_home):
                    with self.assertRaises(UsbHandshakeError) as ctx:
                        default_handshake_path()
                self.assertIn("home", str(ctx.exception).lower())

    def test_linux_unresolved_home_when_xdg_unset_raises(self):
        environ = {k: v for k, v in os.environ.items() if k != "XDG_DATA_HOME"}
        with patch("service_tool.usb_handshake.os.name", "posix"), \
             patch("service_tool.usb_handshake.sys.platform", "linux"), \
             patch("service_tool.usb_handshake.os.path.expanduser", return_value="~"), \
             patch.dict(os.environ, environ, clear=True):
            with self.assertRaises(UsbHandshakeError) as ctx:
                default_handshake_path()
        self.assertIn("home", str(ctx.exception).lower())


if __name__ == "__main__":
    unittest.main()
