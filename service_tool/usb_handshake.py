"""Machine-wide durable recovery state for USB service-mode handshakes."""
from __future__ import annotations

import ctypes
import os
import sqlite3
import sys
import uuid
from contextlib import closing, contextmanager

UNKNOWN_BASELINE = "unknown prior USB history"


class UsbHandshakeError(RuntimeError):
    pass


class UsbRecoveryRequired(UsbHandshakeError):
    def __init__(self, token, port):
        self.token = token
        self.port = port
        super().__init__(f"USB handshake history ({port}) requires operator recovery.")


def default_handshake_path():
    if os.name == "nt":
        buffer = ctypes.create_unicode_buffer(32768)
        if ctypes.windll.shell32.SHGetFolderPathW(None, 35, None, 0, buffer) != 0 or not buffer.value:
            raise UsbHandshakeError("Cannot locate the machine-wide ProgramData directory.")
        return os.path.join(buffer.value, "Actargo", "ServiceTool", "usb_handshake_state.sqlite3")

    def _resolved_home():
        home = os.path.expanduser("~")
        if not home or home == "~":
            raise UsbHandshakeError("Cannot locate the user home directory for the USB handshake store.")
        return home

    if sys.platform == "darwin":
        return os.path.join(
            _resolved_home(), "Library", "Application Support", "Actargo", "ServiceTool",
            "usb_handshake_state.sqlite3",
        )

    xdg = os.environ.get("XDG_DATA_HOME")
    if xdg:
        root = xdg
    else:
        root = os.path.join(_resolved_home(), ".local", "share")
    if not root:
        raise UsbHandshakeError("Cannot locate the user data directory for the USB handshake store.")
    return os.path.join(root, "Actargo", "ServiceTool", "usb_handshake_state.sqlite3")


def shared_handshake_path():
    from service_tool.serial_allocator import default_db_path
    path = default_db_path()
    if path == ":memory:" or path.lower().startswith("file:"):
        raise UsbHandshakeError("USB recovery requires a shared filesystem serial-register path.")
    try:
        if os.stat(path).st_nlink > 1:
            raise UsbHandshakeError("The serial register has multiple hard links; USB recovery cannot be coordinated.")
    except FileNotFoundError:
        pass
    except OSError as exc:
        raise UsbHandshakeError(f"Cannot inspect the shared serial-register path: {exc}") from exc
    return os.path.realpath(os.path.abspath(path)) + ".service-tool.usb-handshake.sqlite3"


class UsbHandshakeJournal:
    def __init__(self, path=None):
        self._path = path

    @property
    def path(self):
        return os.path.abspath(self._path if self._path is not None else default_handshake_path())

    @contextmanager
    def locked(self):
        path = self.path
        connection = None
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            lock_path = path + ".lock.sqlite3"
            state_existed = os.path.exists(path)
            lock_existed = os.path.exists(lock_path)
            if state_existed and not lock_existed:
                raise UsbHandshakeError(
                    "USB handshake state or its lock file is missing. Do not reconnect; inspect and recover "
                    "the affected MCUs and register before repairing the recovery store."
                )
            connection = sqlite3.connect(lock_path, timeout=0, isolation_level=None)
            connection.execute("PRAGMA synchronous=FULL")
            connection.execute("BEGIN IMMEDIATE")
            has_marker = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='usb_handshake_lock'"
            ).fetchone()
            if not has_marker:
                if connection.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='usb_handshake_baseline'"
                ).fetchone():
                    raise UsbHandshakeError("USB handshake lock state is inconsistent; recovery is required.")
                if lock_existed and not state_existed:
                    raise UsbHandshakeError(
                        "USB handshake state is missing for an existing lock. Inspect and recover the affected "
                        "MCUs and register before repairing the recovery store."
                    )
                connection.execute(
                    "CREATE TABLE usb_handshake_lock (id INTEGER PRIMARY KEY CHECK(id=1), "
                    "initialized INTEGER NOT NULL CHECK(initialized IN (0, 1)))"
                )
                connection.execute("INSERT INTO usb_handshake_lock VALUES (1, ?)", (int(state_existed),))
            rows = connection.execute("SELECT id, initialized FROM usb_handshake_lock").fetchall()
            if len(rows) != 1 or rows[0][0] != 1 or rows[0][1] not in (0, 1):
                raise UsbHandshakeError("USB handshake lock state is invalid; recovery is required.")
            has_baseline_marker = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='usb_handshake_baseline'"
            ).fetchone()
            if not has_baseline_marker:
                if rows[0][1] == 1:
                    # The conservative state must commit before its lock-database version marker.
                    with closing(self._open_state()) as state:
                        state.execute("BEGIN IMMEDIATE")
                        token, _ = self._pending(state)
                        if token is None:
                            state.execute(
                                "UPDATE usb_handshake_state SET pending_token=?, port=? WHERE id=1",
                                (uuid.uuid4().hex, UNKNOWN_BASELINE),
                            )
                        state.execute("COMMIT")
                connection.execute(
                    "CREATE TABLE usb_handshake_baseline (id INTEGER PRIMARY KEY CHECK(id=1), "
                    "version INTEGER NOT NULL CHECK(version=1))"
                )
                connection.execute("INSERT INTO usb_handshake_baseline VALUES (1, 1)")
                connection.execute("COMMIT")
                connection.execute("BEGIN IMMEDIATE")
                rows = connection.execute("SELECT id, initialized FROM usb_handshake_lock").fetchall()
                if len(rows) != 1 or rows[0][0] != 1 or rows[0][1] not in (0, 1):
                    raise UsbHandshakeError("USB handshake lock state is invalid; recovery is required.")
            baseline_rows = connection.execute("SELECT id, version FROM usb_handshake_baseline").fetchall()
            if baseline_rows != [(1, 1)]:
                raise UsbHandshakeError("USB handshake baseline marker is invalid; recovery is required.")
            if rows[0][1] == 0:
                if os.path.exists(path):
                    with closing(sqlite3.connect(path, timeout=0, isolation_level=None)) as state:
                        objects = state.execute(
                            "SELECT name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"
                        ).fetchall()
                else:
                    objects = []
                if not objects:
                    self._create_unknown_state()
                with closing(self._open_state()) as state:
                    token, port = self._pending(state)
                if token is None or port != UNKNOWN_BASELINE:
                    raise UsbHandshakeError("USB handshake initialization is inconsistent; recovery is required.")
                connection.execute("UPDATE usb_handshake_lock SET initialized=1 WHERE id=1")
                connection.execute("COMMIT")
                connection.execute("BEGIN IMMEDIATE")
            elif not os.path.exists(path):
                raise UsbHandshakeError(
                    "USB handshake state is missing for an established lock. Inspect and recover the affected "
                    "MCUs and register before repairing the recovery store."
                )
        except Exception as exc:
            if connection is not None:
                connection.close()
            if isinstance(exc, (OSError, sqlite3.Error)):
                raise UsbHandshakeError(f"Cannot acquire or initialize the USB handshake lock: {exc}") from exc
            raise
        try:
            yield self
        finally:
            connection.close()

    def _create_unknown_state(self):
        path = self.path
        with closing(sqlite3.connect(path, timeout=0, isolation_level=None)) as connection:
            connection.execute("PRAGMA synchronous=FULL")
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                "CREATE TABLE usb_handshake_state (id INTEGER PRIMARY KEY CHECK(id=1), "
                "pending_token TEXT, port TEXT)"
            )
            connection.execute("INSERT INTO usb_handshake_state VALUES (1, ?, ?)",
                               (uuid.uuid4().hex, UNKNOWN_BASELINE))
            connection.execute("COMMIT")

    def _open_state(self):
        if not os.path.exists(self.path):
            raise UsbHandshakeError("USB handshake state is missing; recovery is required.")
        connection = sqlite3.connect(self.path, timeout=0, isolation_level=None)
        try:
            connection.execute("PRAGMA synchronous=FULL")
            return connection
        except Exception:
            connection.close()
            raise

    @staticmethod
    def _pending(connection):
        rows = connection.execute("SELECT id, pending_token, port FROM usb_handshake_state").fetchall()
        if len(rows) != 1 or rows[0][0] != 1:
            raise UsbHandshakeError("USB handshake state is invalid; recovery is required.")
        token, port = rows[0][1:]
        if ((token is None) != (port is None) or
                (token is not None and (not isinstance(token, str) or not token or
                                        not isinstance(port, str) or not port))):
            raise UsbHandshakeError("USB handshake state is invalid; recovery is required.")
        return token, port

    def pending(self):
        try:
            with closing(self._open_state()) as connection:
                return self._pending(connection)
        except (OSError, sqlite3.Error) as exc:
            raise UsbHandshakeError(f"Cannot read durable USB handshake state: {exc}") from exc

    def begin(self, port, attestation=None):
        try:
            with closing(self._open_state()) as connection:
                connection.execute("BEGIN IMMEDIATE")
                token, old_port = self._pending(connection)
                if token is not None and token != attestation:
                    raise UsbRecoveryRequired(token, old_port)
                token = uuid.uuid4().hex
                connection.execute("UPDATE usb_handshake_state SET pending_token=?, port=? WHERE id=1", (token, port))
                connection.execute("COMMIT")
                return token
        except (OSError, sqlite3.Error) as exc:
            raise UsbHandshakeError(f"Cannot persist the USB handshake marker; no command was sent: {exc}") from exc

    def complete(self, token):
        try:
            with closing(self._open_state()) as connection:
                connection.execute("BEGIN IMMEDIATE")
                cursor = connection.execute(
                    "UPDATE usb_handshake_state SET pending_token=NULL, port=NULL WHERE id=1 AND pending_token=?",
                    (token,),
                )
                if cursor.rowcount != 1:
                    raise UsbHandshakeError("USB handshake marker changed unexpectedly; recovery is required.")
                connection.execute("COMMIT")
        except (OSError, sqlite3.Error) as exc:
            raise UsbHandshakeError(f"Cannot confirm the USB handshake marker: {exc}") from exc
