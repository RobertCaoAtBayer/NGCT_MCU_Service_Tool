"""Hardware identity operations and the shared serial-register extension."""
from __future__ import annotations

import json
import os
import re
import sqlite3
import uuid
from contextlib import ExitStack, closing, contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable

from pycli import CommonEnums, McuCommandMsg, Result


def load_allocator_module():
    try:
        from service_tool import serial_allocator
    except ImportError as exc:
        raise RuntimeError(f"Cannot load the local service-tool serial allocator: {exc}") from exc
    return serial_allocator


@dataclass(frozen=True)
class BoardDefaults:
    board: str
    revision: str
    manufacture_serial: str
    firmware_behavior_id: int
    hardware_type: int


@dataclass(frozen=True)
class HardwareValues:
    serial: str
    revision: str
    manufacture_serial: str
    firmware_behavior: str


@dataclass(frozen=True)
class ReconciliationConsent:
    board: str
    serial: str
    firmware_behavior: int | None
    reservation_token: str | None


@dataclass(frozen=True)
class HardwareResult:
    board: str
    action: str
    status: str
    detail: str
    values: HardwareValues | None = None
    halt_batch: bool = False
    quarantine_session: bool = False
    confirmation: ReconciliationConsent | None = None
    allocated_serial: str | None = None


class HardwareProtocolError(RuntimeError):
    """A definite protocol rejection, rather than an unconfigured board."""


class HardwareGetResultFail(HardwareProtocolError):
    """GET returned RESULT_FAIL with typed response data (unconfigured vs faulty ambiguous)."""


class HardwareReadTransportError(OSError):
    """A read with an uncertain transport or response state."""


class HardwareReadNoResponse(HardwareReadTransportError):
    """GET produced no matched reply; a late reply may still arrive on the stream."""


class HardwareSetRejected(RuntimeError):
    """A SET response reported failure and may have partially changed a board."""


class HardwareGuardError(RuntimeError):
    """The register operation guard could not be acquired."""


# Auto-only: typed GET FAIL + successful empty SET can clear a previously configured board, then allocate.
_AUTO_EMPTY_PROBE_RISK = (
    " Accepted Auto-only risk: typed GET FAIL + successful empty SET can clear a board that was "
    "configured but returned FAIL on GET, then issue a new serial."
)


_STATUS_UNCHECKED = object()


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key {key!r}")
        result[key] = value
    return result


def _check_string(board: str, field: str, value: str, limit: int, *, template: bool = False):
    if not isinstance(value, str):
        raise ValueError(f"{board}: {field} must be a string")
    if any(c.isspace() or c == "," or c == "\x00" for c in value):
        raise ValueError(f"{board}: {field} cannot contain whitespace, commas, or NUL")
    if len(value) > limit or len(value.encode("utf-8")) > limit:
        raise ValueError(f"{board}: {field} exceeds {limit} characters/UTF-8 bytes")
    if not template and "?" in value:
        raise ValueError(f"{board}: replace unresolved '?' in {field} before programming")


def mcu_revision(revision: str) -> str:
    """Revision text sent to the MCU: everything after the last ';' (the MCU prepends its own hardware version)."""
    return revision.rpartition(";")[2]


def load_defaults(path: Path | None = None, allocator_module=None) -> tuple[BoardDefaults, ...]:
    path = path or (Path(__file__).resolve().parent / "defaults" / "hardware_info_defaults.json")
    allocator_module = allocator_module or load_allocator_module()
    try:
        with open(path, encoding="utf-8") as file:
            document = json.load(file, object_pairs_hook=_unique_pairs)
        if not isinstance(document, dict) or set(document) != {"boards"}:
            raise ValueError("expected an object containing only 'boards'")
        rows = document["boards"]
        if not isinstance(rows, list) or not rows:
            raise ValueError("'boards' must be a nonempty array")
        result, seen = [], set()
        for row in rows:
            if not isinstance(row, dict) or set(row) != {
                "board", "revision", "manufacture_serial", "firmware_behavior_id"
            }:
                raise ValueError("each board must contain exactly board, revision, manufacture_serial and firmware_behavior_id")
            board = row["board"]
            if not isinstance(board, str) or not board:
                raise ValueError("board must be a nonempty string")
            if board in seen:
                raise ValueError(f"duplicate board {board}")
            seen.add(board)
            if board == "MP":
                raise ValueError("MP cannot be used: firmware hardware identity GET/SET are no-ops")
            try:
                hardware_type = CommonEnums.HardwareType.Value("HARDWARE_TYPE_" + board)
            except ValueError as exc:
                raise ValueError(f"unknown protocol board {board}") from exc
            if not isinstance(row["manufacture_serial"], str) or not row["manufacture_serial"].strip():
                raise ValueError(f"{board}: manufacture_serial template must be a nonempty string")
            _check_string(board, "Revision", row["revision"], 8, template=True)
            _check_string(board, "ManufacturingSN", row["manufacture_serial"], 32, template=True)
            behavior = row["firmware_behavior_id"]
            if type(behavior) is not int or not 0 <= behavior <= 0xFFFFFFFF:
                raise ValueError(f"{board}: firmware_behavior_id must be a UInt32")
            result.append(BoardDefaults(board, row["revision"], row["manufacture_serial"], behavior, hardware_type))
        return tuple(result)
    except (OSError, ValueError, UnicodeError) as exc:
        raise ValueError(f"Hardware Info configuration {path}: {exc}. Correct the file and restart.") from exc


def is_unconfigured(serial: str) -> bool:
    serial = serial.strip()
    return (not serial or serial == "TODO-MCU-SN" or serial.startswith("NA_")
            or re.fullmatch(r"HW-\d+-SN-TODO", serial) is not None)


def serial_from_manufacture_serial(board: str, manufacture_serial: str, allocator_module=None) -> str | None:
    """Return ManufacturingSN when it parses as template + counter digits (register identity)."""
    del board  # Board type no longer maps through a short-prefix table.
    module = allocator_module or load_allocator_module()
    msn = manufacture_serial.strip()
    if module.parse_serial(msn) is None:
        return None
    return msn


def validate_values(defaults: BoardDefaults, values: HardwareValues, *, auto: bool = False) -> HardwareValues:
    serial = values.serial
    _check_string(defaults.board, "SubSystemSN", serial, 31 if defaults.board == "MCU" else 32)
    # An empty SubSystemSN is allowed for Update: it clears the board and marks its old serial removed.
    if serial and not auto and is_unconfigured(serial):
        raise ValueError(f"{defaults.board}: enter a configured SubSystemSN, or leave it empty to clear the board")
    _check_string(defaults.board, "Revision", mcu_revision(values.revision), 8)
    _check_string(defaults.board, "ManufacturingSN", values.manufacture_serial, 32)
    text = values.firmware_behavior
    if any(c.isspace() or c == "," for c in text):
        raise ValueError(f"{defaults.board}: FirmwareBehavior cannot contain whitespace or commas")
    try:
        behavior = int(text, 0) if text else defaults.firmware_behavior_id
    except ValueError as exc:
        raise ValueError(f"{defaults.board}: FirmwareBehavior must be a UInt32") from exc
    if not 0 <= behavior <= 0xFFFFFFFF:
        raise ValueError(f"{defaults.board}: FirmwareBehavior must be a UInt32")
    return HardwareValues(serial, values.revision, values.manufacture_serial, str(behavior))


def _result_name(value):
    try:
        return Result.Name(value)
    except (TypeError, ValueError):
        return str(value)


class SharedRegister:
    def __init__(self, allocator_module=None, db_path: str | None = None):
        self.module = allocator_module or load_allocator_module()
        self.allocator = self.module.SerialAllocator(db_path)
        self.path = self.allocator.db_path

    @contextmanager
    def operation_guard(self):
        """Fail fast unless the same sidecar can be exclusively locked for the whole operation.

        All participating tools must resolve the register to the same path on a filesystem with reliable
        SQLite locking; reference tools do not take this guard. Do not remove or replace the sidecar while
        a tool is running.
        """
        path = os.fspath(self.path)
        if path == ":memory:" or path.lower().startswith("file:"):
            raise HardwareGuardError("Use a shared filesystem database path, not an in-memory or SQLite URI path.")
        try:
            if os.stat(path).st_nlink > 1:
                raise HardwareGuardError("The register has multiple hard links; use a single canonical database path.")
        except FileNotFoundError:
            pass
        except OSError as exc:
            raise HardwareGuardError(f"Cannot inspect the register path {path}: {exc}") from exc
        guard_path = os.path.realpath(os.path.abspath(path)) + ".service-tool.guard.db"
        connection = None
        try:
            connection = sqlite3.connect(guard_path, timeout=0, isolation_level=None)
            connection.execute("BEGIN IMMEDIATE")
        except (OSError, sqlite3.Error) as exc:
            if connection is not None:
                connection.close()
            code = getattr(exc, "sqlite_errorcode", None)
            if code is not None and (code & 0xff) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                raise HardwareGuardError(
                    "Another Service Tool operation is using this register. Wait for it to finish, "
                    "then inspect the board and refresh the request before retrying."
                ) from exc
            raise HardwareGuardError(
                f"Cannot lock the register guard {guard_path}: {exc}. Check the path, permissions and filesystem."
            ) from exc
        try:
            yield
        finally:
            connection.close()

    def prepare(self):
        connection = sqlite3.connect(self.path, timeout=5, isolation_level=None)
        try:
            connection.execute("BEGIN IMMEDIATE")
            for statement in self.module.SCHEMA.split(";"):
                if statement.strip():
                    connection.execute(statement)
            self._widen_counter_prefix(connection)
            self._migrate_issued_serial_identity(connection)
            expected = {
                "issued_serial": {"ManufacturingSN": ("TEXT", 1, 1), "SubSystemSN": ("TEXT", 0, 0),
                                  "board_type": ("TEXT", 1, 0), "issued_at": ("TEXT", 1, 0),
                                  "host": ("TEXT", 1, 0), "source": ("TEXT", 1, 0)},
                "serial_counter": {"prefix": ("TEXT", 1, 1), "next_value": ("INTEGER", 1, 0)},
            }
            for table, columns in expected.items():
                actual = {row[1]: row for row in connection.execute(f"PRAGMA table_info({table})")}
                for name, (kind, notnull, primary) in columns.items():
                    row = actual.get(name)
                    if row is None or row[2].upper() != kind or row[3] != notnull or row[5] != primary:
                        raise ValueError(f"incompatible serial register: {table}.{name}")
                if table == "issued_serial" and actual["issued_at"][4] is None:
                    raise ValueError("incompatible serial register: issued_serial.issued_at requires a default")
                for name, row in actual.items():
                    if name not in columns and name not in ("firmware_behavior", "write_status", "write_reservation") and row[3] and row[4] is None:
                        raise ValueError(f"incompatible serial register: required extra column {table}.{name}")
                if table == "issued_serial":
                    row = actual.get("firmware_behavior")
                    if row is None:
                        connection.execute("ALTER TABLE issued_serial ADD COLUMN firmware_behavior INTEGER")
                    elif (row[2].upper() != "INTEGER" or row[3] or row[5]
                          or (row[4] is not None and row[4].strip().upper() != "NULL")):
                        raise ValueError("incompatible serial register: issued_serial.firmware_behavior must be nullable INTEGER with a NULL default")
                    row = actual.get("write_status")
                    if row is None:
                        connection.execute("ALTER TABLE issued_serial ADD COLUMN write_status TEXT")
                    elif (row[2].upper() != "TEXT" or row[3] or row[5]
                          or (row[4] is not None and row[4].strip().upper() != "NULL")):
                        raise ValueError("incompatible serial register: issued_serial.write_status must be nullable TEXT with a NULL default")
                    row = actual.get("write_reservation")
                    if row is None:
                        connection.execute("ALTER TABLE issued_serial ADD COLUMN write_reservation TEXT")
                    elif (row[2].upper() != "TEXT" or row[3] or row[5]
                          or (row[4] is not None and row[4].strip().upper() != "NULL")):
                        raise ValueError("incompatible serial register: issued_serial.write_reservation must be nullable TEXT with a NULL default")
            connection.execute("COMMIT")
        except Exception:
            if connection.in_transaction:
                connection.execute("ROLLBACK")
            raise
        finally:
            connection.close()

    _LEGACY_SOURCE_CHECK = re.compile(
        r"CHECK\s*\(\s*source\s+IN\s*\(\s*'auto'\s*,\s*'manual'\s*\)\s*\)", re.IGNORECASE)
    _REMOVED_SOURCE_CHECK = re.compile(
        r"CHECK\s*\(\s*source\s+IN\s*\(\s*'auto'\s*,\s*'manual'\s*,\s*'removed'\s*\)\s*\)", re.IGNORECASE)
    _LEGACY_PREFIX_LENGTH = re.compile(r"length\s*\(\s*prefix\s*\)\s*=\s*2", re.IGNORECASE)
    _WIDE_PREFIX_LENGTH = re.compile(r"length\s*\(\s*prefix\s*\)\s*>=\s*[01]", re.IGNORECASE)
    _COUNTER_TABLE_NAME = re.compile(
        r"^(\s*CREATE\s+TABLE\s+)(\"serial_counter\"|`serial_counter`|\[serial_counter\]|serial_counter)",
        re.IGNORECASE)

    @classmethod
    def _widen_counter_prefix(cls, connection):
        """Rebuild serial_counter when it still requires a 2-character prefix."""
        row = connection.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'serial_counter'").fetchone()
        if row is None:
            return
        sql = row[0]
        if cls._WIDE_PREFIX_LENGTH.search(sql) and not cls._LEGACY_PREFIX_LENGTH.search(sql):
            return
        if not cls._LEGACY_PREFIX_LENGTH.search(sql) or not cls._COUNTER_TABLE_NAME.match(sql):
            if cls._WIDE_PREFIX_LENGTH.search(sql):
                return
            raise ValueError("incompatible serial register: serial_counter.prefix CHECK cannot be widened")
        migrated = cls._LEGACY_PREFIX_LENGTH.sub("length(prefix) >= 0", sql)
        migrated = cls._COUNTER_TABLE_NAME.sub(r"\1serial_counter_migrating", migrated, count=1)
        connection.execute("DROP TABLE IF EXISTS serial_counter_migrating")
        connection.execute(migrated)
        connection.execute("INSERT INTO serial_counter_migrating SELECT * FROM serial_counter")
        connection.execute("DROP TABLE serial_counter")
        connection.execute("PRAGMA legacy_alter_table = ON")
        try:
            connection.execute("ALTER TABLE serial_counter_migrating RENAME TO serial_counter")
        finally:
            connection.execute("PRAGMA legacy_alter_table = OFF")

    @classmethod
    def _migrate_issued_serial_identity(cls, connection):
        """Rename legacy serial → ManufacturingSN, add SubSystemSN, and allow source 'removed'."""
        actual = {row[1]: row for row in connection.execute("PRAGMA table_info(issued_serial)")}
        if not actual:
            raise ValueError("incompatible serial register: issued_serial is missing")
        has_legacy_serial = "serial" in actual
        has_msn = "ManufacturingSN" in actual
        has_subsystem = "SubSystemSN" in actual
        sql = connection.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'issued_serial'").fetchone()[0]
        needs_source = not cls._REMOVED_SOURCE_CHECK.search(sql)
        if has_msn and has_subsystem and not has_legacy_serial and not needs_source:
            return
        if has_msn and has_subsystem and not has_legacy_serial and needs_source:
            if len(cls._LEGACY_SOURCE_CHECK.findall(sql)) != 1:
                raise ValueError(
                    "incompatible serial register: issued_serial.source CHECK cannot be migrated to allow 'removed'")
            # Source-only rebuild keeping ManufacturingSN / SubSystemSN names.
            migrated = cls._LEGACY_SOURCE_CHECK.sub(
                "CHECK (source IN ('auto', 'manual', 'removed'))", sql)
            migrated = re.sub(
                r"^(\s*CREATE\s+TABLE\s+)(\"issued_serial\"|`issued_serial`|\[issued_serial\]|issued_serial)",
                r"\1issued_serial_migrating", migrated, count=1, flags=re.IGNORECASE)
            dependents = connection.execute(
                "SELECT sql FROM sqlite_master WHERE tbl_name = 'issued_serial' AND type IN ('index', 'trigger') "
                "AND sql IS NOT NULL").fetchall()
            connection.execute("DROP TABLE IF EXISTS issued_serial_migrating")
            connection.execute(migrated)
            connection.execute("INSERT INTO issued_serial_migrating SELECT * FROM issued_serial")
            connection.execute("DROP TABLE issued_serial")
            connection.execute("PRAGMA legacy_alter_table = ON")
            try:
                connection.execute("ALTER TABLE issued_serial_migrating RENAME TO issued_serial")
            finally:
                connection.execute("PRAGMA legacy_alter_table = OFF")
            for (statement,) in dependents:
                connection.execute(statement)
            return
        if has_msn and not has_subsystem and not has_legacy_serial:
            connection.execute('ALTER TABLE issued_serial ADD COLUMN "SubSystemSN" TEXT')
            if needs_source:
                # Recurse after ADD COLUMN so source CHECK can be rebuilt with current columns.
                cls._migrate_issued_serial_identity(connection)
            return
        if not has_legacy_serial and not has_msn:
            raise ValueError("incompatible serial register: issued_serial lacks ManufacturingSN")
        # Rebuild from legacy `serial` PK (and optional extras) into ManufacturingSN + SubSystemSN.
        extras = []
        for name in ("firmware_behavior", "write_status", "write_reservation"):
            if name in actual:
                extras.append(name)
        create = '''
CREATE TABLE issued_serial_migrating (
    "ManufacturingSN" TEXT NOT NULL PRIMARY KEY CHECK (length("ManufacturingSN") BETWEEN 1 AND 32),
    "SubSystemSN"     TEXT,
    board_type        TEXT NOT NULL,
    issued_at         TEXT NOT NULL DEFAULT (datetime('now')),
    host              TEXT NOT NULL,
    source            TEXT NOT NULL DEFAULT 'auto' CHECK (source IN ('auto', 'manual', 'removed'))
'''
        for name in extras:
            if name == "firmware_behavior":
                create += ",\n    firmware_behavior INTEGER"
            else:
                create += f",\n    {name} TEXT"
        create += "\n)"
        dependents = connection.execute(
            "SELECT sql FROM sqlite_master WHERE tbl_name = 'issued_serial' AND type IN ('index', 'trigger') "
            "AND sql IS NOT NULL").fetchall()
        connection.execute("DROP TABLE IF EXISTS issued_serial_migrating")
        connection.execute(create)
        pk_col = "serial" if has_legacy_serial else "ManufacturingSN"
        select_cols = [f'"{pk_col}"', "NULL" if not has_subsystem else '"SubSystemSN"',
                       "board_type", "issued_at", "host", "source"] + extras
        # When rebuilding from ManufacturingSN-only (no SubSystemSN) pk_col is already ManufacturingSN.
        if has_legacy_serial:
            select_cols[0] = "serial"
        insert_cols = ['"ManufacturingSN"', '"SubSystemSN"', "board_type", "issued_at", "host", "source"] + extras
        connection.execute(
            f"INSERT INTO issued_serial_migrating ({', '.join(insert_cols)}) "
            f"SELECT {', '.join(select_cols)} FROM issued_serial")
        connection.execute("DROP TABLE issued_serial")
        connection.execute("PRAGMA legacy_alter_table = ON")
        try:
            connection.execute("ALTER TABLE issued_serial_migrating RENAME TO issued_serial")
        finally:
            connection.execute("PRAGMA legacy_alter_table = OFF")
        for (statement,) in dependents:
            # Skip dependents that still reference the legacy PK column name as a column, not the table name.
            if statement and re.search(r"(?<!issued_)(?<!_)serial(?!_)", statement, re.IGNORECASE) and (
                    "ManufacturingSN" not in statement):
                continue
            connection.execute(statement)

    def snapshot(self, board: str, serial: str):
        return self.snapshot_metadata(board, serial)[0]

    def registered_board(self, serial: str) -> str | None:
        """Return the board type owning ManufacturingSN, or None if it is not in the register."""
        with closing(sqlite3.connect(self.path, timeout=5)) as connection:
            row = connection.execute(
                'SELECT board_type FROM issued_serial WHERE "ManufacturingSN" = ?', (serial,)
            ).fetchone()
        return row[0] if row else None

    def snapshot_metadata(self, board: str, serial: str):
        with closing(sqlite3.connect(self.path, timeout=5)) as connection:
            row = connection.execute(
                'SELECT board_type, firmware_behavior, write_status FROM issued_serial '
                'WHERE "ManufacturingSN" = ?', (serial,)
            ).fetchone()
        if row and row[0] != board:
            raise ValueError(f"serial {serial} is already registered for {row[0]}")
        return (row[1], row[2]) if row else (None, None)

    def snapshot_reconciliation(self, board: str, serial: str):
        with closing(sqlite3.connect(self.path, timeout=5)) as connection:
            row = connection.execute(
                'SELECT board_type, firmware_behavior, write_status, write_reservation '
                'FROM issued_serial WHERE "ManufacturingSN" = ?', (serial,)
            ).fetchone()
        if row and row[0] != board:
            raise ValueError(f"serial {serial} is already registered for {row[0]}")
        return (row[1], row[2], row[3]) if row else (None, None, None)

    def record(self, board: str, serial: str, *, subsystem_sn: str | None = None):
        result = self.allocator.record_manual(board, serial, subsystem_sn=subsystem_sn)
        if result.status == self.module.RECORD_CONFLICT:
            raise ValueError(f"serial {serial} is already registered for {result.recorded_board_type}")
        return result

    def record_uncertain(self, board: str, serial: str, *, subsystem_sn: str | None = None):
        result = self.allocator.record_manual(board, serial, write_uncertain=True, subsystem_sn=subsystem_sn)
        if result.status == self.module.RECORD_CONFLICT:
            raise ValueError(f"serial {serial} is already registered for {result.recorded_board_type}")
        return result

    def mark_removed(self, board: str, serial: str) -> bool:
        return self.allocator.mark_removed(board, serial)

    def update_behavior(self, board: str, serial: str, behavior: int, previous, previous_status=_STATUS_UNCHECKED,
                        reservation_token=_STATUS_UNCHECKED, *, subsystem_sn: str | None = None):
        """Check the reservation token as well as metadata; reference tools cannot participate in this CAS.

        When subsystem_sn is provided, refresh SubSystemSN in the same confirmed update so a Write of an
        already-registered ManufacturingSN keeps other identity fields current.
        """
        if previous_status == "uncertain" and reservation_token is _STATUS_UNCHECKED:
            raise ValueError("confirming an uncertain serial requires its reservation token")
        subsystem = None if subsystem_sn is None else (subsystem_sn.strip() or None)
        subsystem_sql = ', "SubSystemSN" = ? ' if subsystem is not None else " "
        execute_write = self.module.execute_write
        with closing(sqlite3.connect(self.path, timeout=5)) as connection:
            with connection:
                if reservation_token is not _STATUS_UNCHECKED:
                    params = ((behavior, subsystem, serial, board, previous, previous_status, reservation_token)
                              if subsystem is not None else
                              (behavior, serial, board, previous, previous_status, reservation_token))
                    cursor = execute_write(
                        connection,
                        'UPDATE issued_serial SET firmware_behavior = ?, write_status = \'confirmed\', '
                        'write_reservation = NULL' + subsystem_sql +
                        'WHERE "ManufacturingSN" = ? AND board_type = ? AND firmware_behavior IS ? '
                        'AND write_status IS ? AND write_reservation IS ?',
                        params,
                    )
                elif previous_status is _STATUS_UNCHECKED:
                    params = ((behavior, subsystem, serial, board, previous)
                              if subsystem is not None else
                              (behavior, serial, board, previous))
                    cursor = execute_write(
                        connection,
                        'UPDATE issued_serial SET firmware_behavior = ?' + subsystem_sql +
                        'WHERE "ManufacturingSN" = ? AND board_type = ? AND firmware_behavior IS ?',
                        params,
                    )
                else:
                    params = ((behavior, subsystem, serial, board, previous, previous_status)
                              if subsystem is not None else
                              (behavior, serial, board, previous, previous_status))
                    cursor = execute_write(
                        connection,
                        'UPDATE issued_serial SET firmware_behavior = ?, write_status = \'confirmed\'' + subsystem_sql +
                        'WHERE "ManufacturingSN" = ? AND board_type = ? AND firmware_behavior IS ? '
                        'AND write_status IS ?',
                        params,
                    )
                if cursor.rowcount != 1:
                    raise RuntimeError("serial metadata changed concurrently or the matching registration disappeared")


class HardwareOperations:
    # EEPROM/NVM programming on SET_HARDWARE_INFO can outlast the normal command response delay.
    NVM_WRITE_EXTRA_RESPONSE_DELAY_S = 0.2

    def __init__(self, register: SharedRegister | None = None):
        self.register = register or SharedRegister()

    def _guarded(self, board, action, operation):
        with ExitStack() as stack:
            try:
                stack.enter_context(self.register.operation_guard())
            except HardwareGuardError as exc:
                return HardwareResult(board.board, action, "failed",
                                      f"Hardware operation not started; no command was sent. {exc}", halt_batch=True)
            return operation()

    @staticmethod
    def _read(cli, board: BoardDefaults):
        try:
            response = cli.send_get_hardware_info(McuCommandMsg.GET_HARDWARE_INFO_Command(hardware_type=board.hardware_type))
        except Exception as exc:
            raise HardwareReadNoResponse(f"GET transport error: {exc}") from exc
        if response is None or not hasattr(response, "result"):
            raise HardwareReadNoResponse("GET returned no protocol response")
        data = getattr(response, "data", None)
        if data is None:
            raise HardwareReadNoResponse("GET returned no response data (transport or timeout)")
        if response.result not in (Result.RESULT_OK, Result.RESULT_FAIL):
            raise HardwareProtocolError(f"GET rejected by MCU: {_result_name(response.result)}")
        if response.result == Result.RESULT_FAIL:
            raise HardwareGetResultFail(
                "GET returned RESULT_FAIL; an unconfigured board cannot be distinguished from a faulty configured board. "
                "Inspect the board and use manual Update if appropriate."
            )
        try:
            serial, revision, manufacture = data.serial, data.revision, data.manufacture_serial
            behavior = data.firmware_behavior_id
            if (not all(isinstance(value, str) for value in (serial, revision, manufacture))
                    or type(behavior) is not int or not 0 <= behavior <= 0xFFFFFFFF):
                raise ValueError("invalid field types or firmware behavior")
            return HardwareValues(serial, revision, manufacture, str(behavior))
        except (AttributeError, TypeError, ValueError) as exc:
            raise HardwareReadTransportError(f"GET returned malformed hardware data: {exc}") from exc

    @staticmethod
    def _empty_identity_values(board: BoardDefaults) -> HardwareValues:
        """Validated empty SubSystemSN/ManufacturingSN/revision payload (same wire shape as empty Update)."""
        return validate_values(board, HardwareValues("", "", "", ""))

    @staticmethod
    def _nvm_write_response_delay(cli):
        """Response delay for a serial NVM write: the CLI's current receive delay plus NVM_WRITE_EXTRA_RESPONSE_DELAY_S."""
        getter = getattr(cli, "get_receive_delay", None)
        if not callable(getter):
            return None
        base = getter()
        if isinstance(base, bool) or not isinstance(base, (int, float)) or base < 0:
            return None
        return float(base) + HardwareOperations.NVM_WRITE_EXTRA_RESPONSE_DELAY_S

    @staticmethod
    def _set(cli, board: BoardDefaults, values: HardwareValues):
        command = McuCommandMsg.SET_HARDWARE_INFO_Command(
            hardware_type=board.hardware_type, serial=values.serial, revision=mcu_revision(values.revision),
            manufacture_serial=values.manufacture_serial or values.serial,
            firmware_behavior_id=int(values.firmware_behavior),
        )
        timeout = HardwareOperations._nvm_write_response_delay(cli)
        if timeout is None:
            response = cli.send_set_hardware_info(command)
        else:
            response = cli.send_set_hardware_info(command, response_delay=timeout)
        if response is None or not hasattr(response, "result"):
            raise OSError("SET returned no protocol response")
        if getattr(response, "data", None) is None:
            raise OSError("SET returned no response data (transport or timeout)")
        if response.result != Result.RESULT_OK:
            raise HardwareSetRejected(f"SET returned {_result_name(response.result)}")
        return True

    SYNC_ATTEMPTS = 3

    @classmethod
    def _synchronize(cls, cli) -> bool:
        """Barrier after a GET without a matched reply, keeping the USB session open.

        The MCU answers commands in order and pycli rejects and flushes a reply for a different command, so
        a matched DIGEST reply proves any late GET reply has already been consumed and cannot be taken as
        the response to a later hardware command.
        """
        for _ in range(cls.SYNC_ATTEMPTS):
            try:
                response = cli.send_digest(McuCommandMsg.DIGEST_Command(delay_in_ms=0))
            except Exception:
                continue
            if (response is not None and getattr(response, "data", None) is not None
                    and getattr(response, "result", None) == Result.RESULT_OK):
                return True
        return False

    def _read_failure(self, cli, board, action, exc, suffix=""):
        reason = str(exc).rstrip(".")
        if not isinstance(exc, HardwareReadNoResponse):
            return HardwareResult(board.board, action, "failed", f"GET failed: {reason}.{suffix}")
        if self._synchronize(cli):
            return HardwareResult(board.board, action, "failed",
                                  f"GET failed: {reason}. Link resynchronized; USB session kept open.{suffix}")
        return HardwareResult(board.board, action, "failed",
                              f"GET failed: {reason}. The link could not be resynchronized, so the remaining boards "
                              f"were not processed; USB session kept open. Retry once the MCU responds.{suffix}",
                              halt_batch=True)

    def read(self, cli, board: BoardDefaults, active: Callable[[], bool] = lambda: True) -> HardwareResult:
        return self._guarded(board, "read", lambda: self._read_operation(cli, board, active))

    def _read_operation(self, cli, board, active):
        try:
            if not active():
                raise RuntimeError("connection closed before GET")
            values = self._read(cli, board)
            return HardwareResult(board.board, "read", "read", "Read from MCU", values)
        except Exception as exc:
            # A board without NVM may not answer GET or may return FAIL; never disconnect USB for a GET.
            return self._read_failure(cli, board, "read", exc)

    def update(self, cli, board: BoardDefaults, values: HardwareValues, active: Callable[[], bool] = lambda: True,
               *, external_tools_acknowledged: bool = False, consent: ReconciliationConsent | None = None):
        if external_tools_acknowledged is not True:
            return HardwareResult(board.board, "update", "failed",
                                  "No command was sent: acknowledge that the legacy reference GUI and other "
                                  "non-cooperating serial tools must not run concurrently.", halt_batch=True)
        return self._guarded(board, "update", lambda: self._update_operation(cli, board, values, active, consent))

    def _update_operation(self, cli, board, values, active, consent):
        try:
            values = validate_values(board, values)
            if not values.serial:
                return self._clear_operation(cli, board, values, active)
            values = replace(values, manufacture_serial=values.manufacture_serial or values.serial)
            register_key = values.manufacture_serial
            self.register.prepare()
            if not active():
                raise RuntimeError("connection closed before GET")
            try:
                old_read = self._read(cli, board)
                old = old_read.serial.strip()
                old_key = (old_read.manufacture_serial.strip() or old)
            except Exception as exc:
                return self._read_failure(cli, board, "update", exc,
                                          " SET was not sent because the current serial could not be read.")
            if not active():
                raise RuntimeError("connection closed before SET")
            behavior, status, token = self.register.snapshot_reconciliation(board.board, register_key)
            expected = ReconciliationConsent(board.board, register_key, behavior, token)
            if status == "uncertain" and consent is None:
                return HardwareResult(
                    board.board, "update", "confirmation_required",
                    f"Serial {register_key} for {board.board} is uncertain. Confirm that the original board was "
                    "inspected, any pending write stopped, and the serial is not assigned to a different physical board.",
                    values, confirmation=expected)
            if (status == "uncertain" and consent != expected) or (status != "uncertain" and consent is not None):
                return HardwareResult(
                    board.board, "update", "failed",
                    "The register state changed after confirmation; no SET was sent. Inspect the original board "
                    "and serial registration again before retrying.", values, halt_batch=True)
            try:
                reservation = self.register.record_uncertain(
                    board.board, register_key, subsystem_sn=values.serial)
            except Exception as exc:
                return HardwareResult(
                    board.board, "update", "failed",
                    f"SET was not sent; reservation of serial {register_key} could not be confirmed: {exc}. "
                    "Inspect the register before retrying.", values, halt_batch=True)
            previous = reservation.previous_firmware_behavior
            try:
                ready = active()
            except Exception as exc:
                return HardwareResult(
                    board.board, "update", "failed",
                    f"SET was not sent ({exc}); serial {register_key} remains reserved with uncertain status. "
                    "Inspect and reconcile the register before retrying.", values, halt_batch=True)
            if not ready:
                return HardwareResult(
                    board.board, "update", "failed",
                    f"Connection closed before SET; serial {register_key} remains reserved with uncertain status. "
                    "Inspect and reconcile the register before retrying.", values, halt_batch=True)
            try:
                self._set(cli, board, values)
            except HardwareSetRejected as exc:
                return self._reserved_failure(cli, board, "update", values,
                                              f"{exc}; the board may be partially changed",
                                              allocated_serial=register_key)
            except Exception as exc:
                return self._reserved_failure(cli, board, "update", values,
                                              f"SET outcome unknown ({exc}); the board may have been written",
                                              no_response=True, allocated_serial=register_key)
            result = self._after_write(board, "update", values, previous, reservation.reservation_token,
                                       allocated_serial=register_key)
            if result.status != "assigned":
                return result
            return self._retire_replaced_serial(board, old_key, register_key, result)
        except Exception as exc:
            return HardwareResult(board.board, "update", "failed", str(exc))

    def _retire_replaced_serial(self, board, old: str, new_serial: str, result: HardwareResult) -> HardwareResult:
        """After a successful non-blank Update, mark the previous on-device serial removed when appropriate."""
        if not old or is_unconfigured(old) or old == new_serial:
            return result
        try:
            owner = self.register.registered_board(old)
        except Exception as exc:
            return HardwareResult(
                board.board, "update", "failed",
                f"{result.detail} New serial {new_serial} is confirmed, but the register could not be inspected for "
                f"old serial {old}: {exc}. Update the register manually.", result.values, halt_batch=True,
                quarantine_session=result.quarantine_session, allocated_serial=result.allocated_serial)
        if owner is None:
            return replace(result, detail=f"{result.detail} Old serial {old} was not in the register.")
        if owner != board.board:
            return replace(
                result,
                detail=f"{result.detail} Old serial {old} remains registered for {owner} (not marked removed).",
            )
        try:
            marked = self.register.mark_removed(board.board, old)
        except Exception as exc:
            return HardwareResult(
                board.board, "update", "failed",
                f"{result.detail} New serial {new_serial} is confirmed, but old serial {old} could not be marked "
                f"removed: {exc}. Update the register manually.", result.values, halt_batch=True,
                quarantine_session=result.quarantine_session, allocated_serial=result.allocated_serial)
        note = (f" Old serial {old} marked removed in the register." if marked else
                f" Old serial {old} was not in the register.")
        return replace(result, detail=result.detail + note)

    def _clear_operation(self, cli, board, values, active):
        """SET an empty SubSystemSN; mark the prior ManufacturingSN removed only when it belongs to this board type."""
        self.register.prepare()
        if not active():
            raise RuntimeError("connection closed before GET")
        try:
            old_read = self._read(cli, board)
            old = old_read.serial.strip()
            old_key = old_read.manufacture_serial.strip() or old
        except Exception as exc:
            return self._read_failure(cli, board, "update", exc,
                                      " SET was not sent because the current serial could not be read.")
        if not active():
            raise RuntimeError("connection closed before SET")
        configured = bool(old) and not is_unconfigured(old)
        keep = f" Old serial {old_key} left unchanged in the register." if configured else ""
        try:
            self._set(cli, board, values)
        except HardwareSetRejected as exc:
            return HardwareResult(board.board, "update", "failed",
                                  f"{exc}; the board may be partially changed.{keep} USB session kept open.", values)
        except Exception as exc:
            halt = not self._synchronize(cli)
            link = (" The link could not be resynchronized, so the remaining boards were not processed." if halt
                    else " Link resynchronized.")
            return HardwareResult(board.board, "update", "failed",
                                  f"SET outcome unknown ({exc}); the board may have been cleared.{keep}{link} "
                                  "USB session kept open.", values, halt_batch=halt)
        if not configured:
            return HardwareResult(board.board, "update", "assigned",
                                  "Board cleared; it had no configured serial, so the register was not changed.", values)
        try:
            owner = self.register.registered_board(old_key)
        except Exception as exc:
            return HardwareResult(board.board, "update", "failed",
                                  f"Board cleared, but the register could not be inspected for old serial {old_key}: "
                                  f"{exc}. Update the register manually.", values, halt_batch=True)
        if owner is None:
            return HardwareResult(board.board, "update", "assigned",
                                  f"Board cleared; old serial {old_key} was not in the register.", values)
        if owner != board.board:
            return HardwareResult(
                board.board, "update", "assigned",
                f"Board cleared; old serial {old_key} remains registered for {owner} (not marked removed).", values)
        try:
            marked = self.register.mark_removed(board.board, old_key)
        except Exception as exc:
            return HardwareResult(board.board, "update", "failed",
                                  f"Board cleared, but old serial {old_key} could not be marked removed in the register: "
                                  f"{exc}. Update the register manually.", values, halt_batch=True)
        detail = (f"Board cleared; old serial {old_key} marked removed in the register." if marked else
                  f"Board cleared; old serial {old_key} was not in the register.")
        return HardwareResult(board.board, "update", "assigned", detail, values)

    def _reserved_failure(self, cli, board, action, values, reason, *, no_response=False, allocated_serial=None):
        # A board without NVM may reject or not answer SET; never disconnect USB for a SET failure.
        halt = no_response and not self._synchronize(cli)
        link = (" The link could not be resynchronized, so the remaining boards were not processed." if halt else
                " Link resynchronized." if no_response else "")
        return HardwareResult(board.board, action, "failed",
                              f"{reason}. Serial {allocated_serial or values.serial} remains reserved with uncertain status. "
                              "Inspect and reconcile the board and register before retrying this board."
                              f"{link} USB session kept open.", values, halt_batch=halt,
                              allocated_serial=allocated_serial)

    def _after_write(self, board, action, values, previous, reservation_token, *, allocated_serial=None):
        serial = allocated_serial if allocated_serial is not None else values.serial
        try:
            self.register.update_behavior(board.board, serial, int(values.firmware_behavior), previous,
                                          "uncertain", reservation_token, subsystem_sn=values.serial)
        except Exception as exc:
            return HardwareResult(board.board, action, "failed",
                                  f"Board reported SET success for serial {serial}, but register confirmation "
                                  f"could not be recorded: {exc}. "
                                  "Inspect and reconcile the board and register before issuing serials; "
                                  "the USB session is being disconnected.", values, True, True,
                                  allocated_serial=allocated_serial)
        return HardwareResult(board.board, action, "assigned",
                              f"Board reported SET success; serial {serial} registration succeeded; confirmed status and "
                              "last submitted firmware behavior recorded (not a persistence readback).", values,
                              allocated_serial=allocated_serial)

    def auto(self, cli, board: BoardDefaults, values: HardwareValues, active: Callable[[], bool] = lambda: True,
             *, external_tools_acknowledged: bool = False):
        """Program loaded board defaults; caller entry values are retained only for API compatibility.

        Auto only assigns ManufacturingSN: the allocated serial goes to ManufacturingSN and SubSystemSN is
        submitted (and registered) blank.
        """
        if external_tools_acknowledged is not True:
            return HardwareResult(board.board, "auto", "failed",
                                  "No command was sent: acknowledge that the legacy reference GUI and other "
                                  "non-cooperating serial tools must not run concurrently.", halt_batch=True)
        return self._guarded(board, "auto", lambda: self._auto_operation(cli, board, values, active))

    def _auto_operation(self, cli, board, values, active):
        serial = None
        submitted = None
        presence_probed = False
        try:
            self.register.prepare()
            if not active():
                raise RuntimeError("connection closed before GET")
            try:
                read = self._read(cli, board)
            except HardwareReadTransportError as exc:
                return self._read_failure(cli, board, "auto", exc, " Board was not written.")
            except HardwareGetResultFail:
                # Auto-only presence probe: typed GET FAIL may mean unconfigured NVM. Do not allocate /
                # record / mark_removed on the probe; do not re-GET or call _clear_operation.
                if not active():
                    return HardwareResult(
                        board.board, "auto", "failed",
                        "Connection closed before empty-serial presence probe; board was not written.")
                empty = self._empty_identity_values(board)
                try:
                    self._set(cli, board, empty)
                except HardwareSetRejected as exc:
                    return HardwareResult(
                        board.board, "auto", "failed",
                        f"Empty-serial presence probe SET rejected ({exc}); board was not written and no "
                        "serial was allocated. USB session kept open.")
                except Exception as exc:
                    halt = not self._synchronize(cli)
                    link = (" The link could not be resynchronized, so the remaining boards were not processed."
                            if halt else " Link resynchronized.")
                    return HardwareResult(
                        board.board, "auto", "failed",
                        f"Empty-serial presence probe SET outcome unknown ({exc}); the board may have been "
                        f"cleared and no serial was allocated.{link} USB session kept open.",
                        halt_batch=halt)
                # Probe SET OK → treat as unconfigured blank and fall through to allocate/assign.
                read = HardwareValues("", "", "", "")
                presence_probed = True
            configured = read is not None and not is_unconfigured(read.serial)
            if configured:
                try:
                    _check_string(board.board, "SubSystemSN", read.serial, 31 if board.board == "MCU" else 32)
                except ValueError as exc:
                    return HardwareResult(board.board, "auto", "failed",
                                          f"Invalid non-placeholder serial readback; board was not written: {exc}", read)
            if configured:
                register_key = read.manufacture_serial.strip() or read.serial
                self.register.record(board.board, register_key, subsystem_sn=read.serial)
                _, write_status = self.register.snapshot_metadata(board.board, register_key)
                if write_status == "uncertain":
                    return HardwareResult(
                        board.board, "auto", "failed",
                        "The configured serial is flagged uncertain in the register. Inspect and reconcile the board; "
                        "use manual Update to confirm a successful write.", read, halt_batch=True)
                return HardwareResult(board.board, "auto", "skipped",
                                      "Already configured; serial registered without changing firmware behavior.", read)
            if read is not None and read.manufacture_serial.strip():
                msn = read.manufacture_serial.strip()
                try:
                    _check_string(board.board, "ManufacturingSN", msn, 32)
                except ValueError as exc:
                    return HardwareResult(
                        board.board, "auto", "failed",
                        f"Invalid ManufacturingSN readback; board was not written: {exc}", read)
                module = getattr(self.register, "module", None) or load_allocator_module()
                derived = serial_from_manufacture_serial(board.board, msn, module)
                if derived is None:
                    return HardwareResult(
                        board.board, "auto", "skipped",
                        "ManufacturingSN already present; skipped without allocating a serial "
                        "(cannot map to a register serial).", read)
                recorded = self.register.record(board.board, derived, subsystem_sn=read.serial.strip())
                _, write_status = self.register.snapshot_metadata(board.board, derived)
                if write_status == "uncertain":
                    return HardwareResult(
                        board.board, "auto", "failed",
                        f"ManufacturingSN maps to serial {derived}, which is flagged uncertain in the register. "
                        "Inspect and reconcile the board; use manual Update to confirm a successful write.",
                        read, halt_batch=True, allocated_serial=derived)
                if recorded.status == module.RECORD_RECORDED:
                    detail = (f"ManufacturingSN already present; serial {derived} was missing from the register "
                              "and has been recorded without allocating.")
                else:
                    detail = (f"ManufacturingSN already present; serial {derived} already in the register; "
                              "skipped without allocating a serial.")
                return HardwareResult(board.board, "auto", "skipped", detail, read, allocated_serial=derived)

            def _finish(result: HardwareResult) -> HardwareResult:
                if presence_probed:
                    return replace(result, detail=result.detail + _AUTO_EMPTY_PROBE_RISK)
                return result

            module = getattr(self.register, "module", None) or load_allocator_module()
            # Probe length with the first counter so Auto fails before reservation if the template is too long.
            probe = board.manufacture_serial + module.format_counter(1)
            validate_values(board, HardwareValues(probe, board.revision, probe, str(board.firmware_behavior_id)),
                            auto=True)
            if not active():
                raise RuntimeError("connection closed before allocation")
            reservation_token = uuid.uuid4().hex
            try:
                serial = self.register.allocator.allocate(
                    board.board, serial_prefix=board.manufacture_serial, reserve_uncertain=True,
                    reservation_token=reservation_token, subsystem_sn="")
            except Exception as exc:
                return _finish(HardwareResult(
                    board.board, "auto", "failed",
                    f"SET was not sent; serial reservation could not be confirmed: {exc}. "
                    "Inspect the register before retrying.", halt_batch=True))
            submitted = HardwareValues("", board.revision, serial, str(board.firmware_behavior_id))
            try:
                submitted = validate_values(board, submitted, auto=True)
            except Exception as exc:
                return _finish(HardwareResult(
                    board.board, "auto", "failed",
                    f"SET was not sent: {exc}. Serial {serial} remains reserved with uncertain status. "
                    "Inspect and reconcile the board and register before retrying.", submitted, halt_batch=True,
                    allocated_serial=serial))
            try:
                ready = active()
            except Exception as exc:
                return _finish(HardwareResult(
                    board.board, "auto", "failed",
                    f"SET was not sent ({exc}); serial {serial} remains reserved with uncertain status. "
                    "Inspect and reconcile the register before retrying.", submitted, halt_batch=True,
                    allocated_serial=serial))
            if not ready:
                return _finish(HardwareResult(
                    board.board, "auto", "failed",
                    f"Connection closed before SET; serial {serial} remains reserved with uncertain status. "
                    "Inspect and reconcile the register before retrying.", submitted, halt_batch=True,
                    allocated_serial=serial))
            try:
                self._set(cli, board, submitted)
            except HardwareSetRejected as exc:
                return _finish(self._reserved_failure(
                    cli, board, "auto", submitted,
                    f"{exc}; the board may be partially changed", allocated_serial=serial))
            except Exception as exc:
                return _finish(self._reserved_failure(
                    cli, board, "auto", submitted,
                    f"SET outcome unknown ({exc}); the board may have been written",
                    no_response=True, allocated_serial=serial))
            return _finish(self._after_write(board, "auto", submitted, None, reservation_token,
                                             allocated_serial=serial))
        except Exception as exc:
            if serial is not None:
                detail = (f"{exc}. Serial {serial} remains reserved with uncertain status. "
                          "Inspect and reconcile the board and register before retrying.")
                if presence_probed:
                    detail += _AUTO_EMPTY_PROBE_RISK
                return HardwareResult(
                    board.board, "auto", "failed", detail, submitted, halt_batch=True,
                    allocated_serial=serial)
            detail = str(exc)
            if presence_probed:
                detail += _AUTO_EMPTY_PROBE_RISK
            return HardwareResult(board.board, "auto", "failed", detail)
