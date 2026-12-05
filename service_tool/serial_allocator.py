"""
Unique hardware serial number allocation backed by a local SQLite database.

Serial format: manufacture template from Hardware Info defaults + 6-digit zero-padded counter,
e.g. "PA1900-VV1-WVTR-000001". Boards that share a template (e.g. flush and contrast air detectors)
share one counter. Rows are stored in `issued_serial` with `ManufacturingSN` as the primary key and
`SubSystemSN` recording the SubSystemSN written to or read from the board.

With a `write_to_device` callback, successful writes commit normally; uncertain write outcomes commit
a reservation so the ManufacturingSN cannot be reused. Failures known to occur before a write roll
the allocation back.

Each row has a `source`: 'auto' for serials allocated here, 'manual' for serials typed in by hand or
discovered already configured on a board and recorded with `record_manual()`, and 'removed' for a
serial that Hardware Info cleared with an empty SET (`mark_removed()`). Removed serials stay in the
table so they are never reissued; recording one again for the same board type restores 'manual'.
Auto allocation skips any ManufacturingSN already present, and a manual auto-format value moves its
prefix counter past itself so auto never duplicates it.

The default database is ``~/actargo_service_tool/db/serial_numbers.db``. The Service Tool passes an
explicit path from ``--db_dir``. Allocation runs in a `BEGIN IMMEDIATE` transaction, which takes
the database write lock, so concurrent GUI instances sharing the same file cannot issue the same
serial. Hardware Info reserves before SET and uses a token to compare-and-swap confirmation.
"""
import os
import socket
import sqlite3
import uuid
from dataclasses import dataclass
from typing import Callable

SERIAL_NUMBER_DIGITS = 6
SERIAL_MAX_VALUE = 10 ** SERIAL_NUMBER_DIGITS - 1
SERIAL_DB_FILENAME = "serial_numbers.db"

# Optional sink for Service Tool Debug Console; stdout is always used.
_sql_log_sink: Callable[[str], None] | None = None


def set_sql_log_sink(sink: Callable[[str], None] | None) -> None:
    """Route rendered SQL write logs to `sink(text)` (in addition to stdout)."""
    global _sql_log_sink
    _sql_log_sink = sink


def _sql_literal(value) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    return "'" + str(value).replace("'", "''") + "'"


def format_sql(sql: str, params=()) -> str:
    """Render SQL with bound parameters substituted as literals (for operator logging)."""
    compact = " ".join(str(sql).split())
    if not params:
        return compact
    parts = []
    values = iter(params)
    for chunk in compact.split("?"):
        parts.append(chunk)
        try:
            parts.append(_sql_literal(next(values)))
        except StopIteration:
            break
    return "".join(parts)


def log_sql_write(sql: str, params=()) -> None:
    """Print the exact write query to the console (and optional Debug Console sink)."""
    rendered = format_sql(sql, params)
    print(f"SQL {rendered}", flush=True)
    sink = _sql_log_sink
    if sink is not None:
        try:
            sink(rendered)
        except Exception:
            pass


def execute_write(connection: sqlite3.Connection, sql: str, params=()):
    """Execute a mutating SQL statement and log the exact expanded query."""
    log_sql_write(sql, params)
    return connection.execute(sql, params)

SOURCE_AUTO = "auto"
SOURCE_MANUAL = "manual"
SOURCE_REMOVED = "removed"
SOURCE_CHECK = "CHECK (source IN ('auto', 'manual', 'removed'))"

SCHEMA = """
CREATE TABLE IF NOT EXISTS serial_counter (
    prefix     TEXT    NOT NULL PRIMARY KEY CHECK (length(prefix) >= 0),
    next_value INTEGER NOT NULL CHECK (next_value >= 1)
);
CREATE TABLE IF NOT EXISTS issued_serial (
    "ManufacturingSN" TEXT NOT NULL PRIMARY KEY CHECK (length("ManufacturingSN") BETWEEN 1 AND 32),
    "SubSystemSN"     TEXT,
    board_type        TEXT NOT NULL,
    issued_at         TEXT NOT NULL DEFAULT (datetime('now')),
    host              TEXT NOT NULL,
    source            TEXT NOT NULL DEFAULT 'auto' CHECK (source IN ('auto', 'manual', 'removed'))
);
"""

# Record result codes for record_manual().
RECORD_RECORDED = "recorded"
RECORD_EXISTS = "exists"
RECORD_CONFLICT = "conflict"


class SerialAllocationError(Exception):
    pass


class SerialWriteError(SerialAllocationError):
    """The serial could not be written to the device; the allocation was rolled back."""
    pass


WRITE_UNCERTAIN = object()


class SerialWriteUncertain(SerialAllocationError):
    """The serial was reserved, but the device write requires reconciliation."""

    def __init__(self, serial: str, board_type: str):
        self.serial = serial
        self.board_type = board_type
        super().__init__("Serial %s for board %s was reserved with uncertain write status" % (serial, board_type))


def format_serial(prefix: str, value: int) -> str:
    return "%s%0*d" % (prefix, SERIAL_NUMBER_DIGITS, value)


def _subsystem_value(subsystem_sn: str | None, serial: str) -> str | None:
    """SubSystemSN to store: None defaults to the ManufacturingSN; an explicit blank stores NULL."""
    if subsystem_sn is None:
        return serial
    return subsystem_sn.strip() or None


def format_counter(value: int) -> str:
    """Zero-padded counter digits only."""
    return "%0*d" % (SERIAL_NUMBER_DIGITS, value)


def counter_digits(serial: str) -> str:
    """Trailing counter digits from a full ManufacturingSN (or any template+digits string)."""
    parsed = parse_serial(serial)
    if parsed is not None:
        return format_counter(parsed[1])
    if len(serial) >= SERIAL_NUMBER_DIGITS and serial[-SERIAL_NUMBER_DIGITS:].isdigit():
        return serial[-SERIAL_NUMBER_DIGITS:]
    return serial


def default_db_dir() -> str:
    return os.path.join(os.path.expanduser("~"), "actargo_service_tool", "db")


def default_db_path() -> str:
    return os.path.join(default_db_dir(), SERIAL_DB_FILENAME)


def parse_serial(serial: str) -> tuple[str, int] | None:
    """Return (prefix, value) if serial ends with SERIAL_NUMBER_DIGITS ASCII digits and a nonempty prefix."""
    if len(serial) <= SERIAL_NUMBER_DIGITS:
        return None
    digits = serial[-SERIAL_NUMBER_DIGITS:]
    prefix = serial[:-SERIAL_NUMBER_DIGITS]
    if not prefix or not (digits.isdigit() and digits.isascii()):
        return None
    return prefix, int(digits)


@dataclass(frozen=True)
class ManualRecordResult:
    status: str  # RECORD_RECORDED, RECORD_EXISTS or RECORD_CONFLICT
    recorded_board_type: str | None = None  # board type already holding the serial (EXISTS/CONFLICT)
    previous_firmware_behavior: int | None = None
    reservation_token: str | None = None


class SerialAllocator:
    def __init__(self, db_path: str | None = None, timeout_sec: float = 5.0):
        self._db_path = db_path or default_db_path()
        self._timeout_sec = timeout_sec

    @property
    def db_path(self) -> str:
        return self._db_path

    def _connect(self) -> sqlite3.Connection:
        # isolation_level=None: transactions are controlled explicitly with BEGIN IMMEDIATE / COMMIT.
        connection = sqlite3.connect(self._db_path, timeout=self._timeout_sec, isolation_level=None)
        try:
            connection.executescript(SCHEMA)
        except Exception:
            connection.close()
            raise
        return connection

    def allocate(self, board_type: str, write_to_device: Callable[[str], object] | None = None,
                 *, serial_prefix: str, reserve_uncertain: bool = False, reservation_token: str | None = None,
                 subsystem_sn: str | None = None) -> str:
        """
        Allocate the next ManufacturingSN for board_type using serial_prefix (manufacture template).

        If write_to_device is given it is called with the new ManufacturingSN while the transaction is
        still open. Returning True commits the allocation. If it returns False or raises, the
        transaction is rolled back and SerialWriteError is raised. WRITE_UNCERTAIN commits the row and
        its uncertain status together and raises SerialWriteUncertain after commit. reserve_uncertain
        commits a reservation and the caller's unique reservation_token before any device write; it
        cannot be combined with a write callback. SubSystemSN defaults to the allocated ManufacturingSN;
        an explicit blank subsystem_sn is stored as NULL.
        """
        if reserve_uncertain and write_to_device is not None:
            raise ValueError("A pre-reservation cannot include a device write callback")
        if reserve_uncertain and not reservation_token:
            raise ValueError("A pre-reservation requires a unique reservation token")
        if serial_prefix is None:
            raise SerialAllocationError("Cannot allocate without a manufacture serial prefix for board type '%s'"
                                        % board_type)
        prefix = serial_prefix  # May be empty; format_serial then yields digits-only ManufacturingSN.
        connection = self._connect()
        uncertain = False
        try:
            connection.execute("BEGIN IMMEDIATE")
            try:
                execute_write(connection,
                              "INSERT OR IGNORE INTO serial_counter (prefix, next_value) VALUES (?, 1)", (prefix,))
                value = connection.execute(
                    "SELECT next_value FROM serial_counter WHERE prefix = ?", (prefix,)).fetchone()[0]
                # Skip numbers already issued (manual entries or a hand-edited counter) so auto never duplicates.
                while value <= SERIAL_MAX_VALUE and connection.execute(
                        'SELECT 1 FROM issued_serial WHERE "ManufacturingSN" = ?',
                        (format_serial(prefix, value),)).fetchone():
                    value += 1
                if value > SERIAL_MAX_VALUE:
                    raise SerialAllocationError("Serial numbers exhausted for prefix '%s'" % prefix)
                serial = format_serial(prefix, value)
                subsystem = _subsystem_value(subsystem_sn, serial)
                execute_write(connection, "UPDATE serial_counter SET next_value = ? WHERE prefix = ?",
                              (value + 1, prefix))
                execute_write(
                    connection,
                    'INSERT INTO issued_serial ("ManufacturingSN", "SubSystemSN", board_type, host, source) '
                    "VALUES (?, ?, ?, ?, ?)",
                    (serial, subsystem, board_type, socket.gethostname(), SOURCE_AUTO),
                )
                if reserve_uncertain:
                    cursor = execute_write(
                        connection,
                        'UPDATE issued_serial SET write_status = \'uncertain\', write_reservation = ? '
                        'WHERE "ManufacturingSN" = ? AND board_type = ?',
                        (reservation_token, serial, board_type),
                    )
                    if cursor.rowcount != 1:
                        raise SerialAllocationError("Unable to reserve uncertain status for serial %s" % serial)
                if write_to_device is not None:
                    try:
                        written = write_to_device(serial)
                    except Exception as e:
                        raise SerialWriteError("Failed to write serial %s to board %s: %s" % (serial, board_type, e)) from e
                    if written is WRITE_UNCERTAIN:
                        try:
                            cursor = execute_write(
                                connection,
                                'UPDATE issued_serial SET write_status = \'uncertain\' '
                                'WHERE "ManufacturingSN" = ? AND board_type = ?',
                                (serial, board_type),
                            )
                        except sqlite3.Error as e:
                            raise SerialAllocationError(
                                "Unable to record uncertain status for serial %s: %s" % (serial, e)) from e
                        if cursor.rowcount != 1:
                            raise SerialAllocationError("Unable to record uncertain status for serial %s" % serial)
                        uncertain = True
                    elif not written:
                        raise SerialWriteError("Failed to write serial %s to board %s" % (serial, board_type))
            except Exception:
                connection.execute("ROLLBACK")
                raise
            try:
                connection.execute("COMMIT")
            except sqlite3.Error as e:
                if reserve_uncertain:
                    raise SerialAllocationError(
                        "Reservation of serial %s for board %s could not be confirmed in %s: %s; "
                        "inspect the register before retrying" % (serial, board_type, self._db_path, e)) from e
                if uncertain:
                    raise SerialAllocationError(
                        "Serial %s for board %s may have been written but its uncertain reservation could not be "
                        "committed in %s: %s" % (serial, board_type, self._db_path, e)) from e
                if write_to_device is not None:
                    raise SerialAllocationError(
                        "Serial %s was written to board %s but could not be recorded in %s: %s"
                        % (serial, board_type, self._db_path, e)) from e
                raise
            if uncertain:
                raise SerialWriteUncertain(serial, board_type)
            return serial
        except sqlite3.IntegrityError as e:
            raise SerialAllocationError("Serial already issued for prefix '%s': %s" % (prefix, e)) from e
        except sqlite3.Error as e:
            raise SerialAllocationError("Serial database error (%s): %s" % (self._db_path, e)) from e
        finally:
            connection.close()

    def record_manual(self, board_type: str, serial: str, write_uncertain: bool = False,
                      *, subsystem_sn: str | None = None) -> ManualRecordResult:
        """
        Record a ManufacturingSN written by hand or discovered on a configured board (source 'manual').

        - Already recorded for the same board type: refresh SubSystemSN (and revive removed→manual);
          RECORD_EXISTS. write_uncertain also reserves write_status/write_reservation.
        - Already recorded for a different board type: no change, RECORD_CONFLICT.
        - Otherwise inserted, RECORD_RECORDED. If the value is template+digits and at or beyond that
          prefix's counter, the counter is moved past it. SubSystemSN defaults to ManufacturingSN;
          an explicit blank subsystem_sn is stored as NULL.
        """
        serial = serial.strip()
        if not serial:
            raise SerialAllocationError("Cannot record an empty serial for board type '%s'" % board_type)
        subsystem = _subsystem_value(subsystem_sn, serial)
        reservation_token = uuid.uuid4().hex if write_uncertain else None
        try:
            connection = self._connect()
        except sqlite3.Error as e:
            raise SerialAllocationError("Serial database error (%s): %s" % (self._db_path, e)) from e
        try:
            connection.execute("BEGIN IMMEDIATE")
            try:
                query = ('SELECT board_type, firmware_behavior FROM issued_serial WHERE "ManufacturingSN" = ?'
                         if write_uncertain else
                         'SELECT board_type FROM issued_serial WHERE "ManufacturingSN" = ?')
                row = connection.execute(query, (serial,)).fetchone()
                if row is not None:
                    status = RECORD_EXISTS if row[0] == board_type else RECORD_CONFLICT
                    if status == RECORD_EXISTS:
                        # Keep ManufacturingSN (PK); refresh SubSystemSN and revive removed rows so Write can
                        # update identity fields when the serial is already registered.
                        execute_write(
                            connection,
                            'UPDATE issued_serial SET source = CASE WHEN source = ? THEN ? ELSE source END, '
                            '"SubSystemSN" = ? '
                            'WHERE "ManufacturingSN" = ? AND board_type = ?',
                            (SOURCE_REMOVED, SOURCE_MANUAL, subsystem, serial, board_type),
                        )
                        if write_uncertain:
                            cursor = execute_write(
                                connection,
                                'UPDATE issued_serial SET write_status = \'uncertain\', write_reservation = ? '
                                'WHERE "ManufacturingSN" = ? AND board_type = ?',
                                (reservation_token, serial, board_type),
                            )
                            if cursor.rowcount != 1:
                                raise SerialAllocationError("Unable to record uncertain status for serial %s" % serial)
                        connection.execute("COMMIT")
                    else:
                        connection.execute("ROLLBACK")
                    return ManualRecordResult(status, row[0], row[1] if write_uncertain else None,
                                              reservation_token if status == RECORD_EXISTS else None)
                execute_write(
                    connection,
                    'INSERT INTO issued_serial ("ManufacturingSN", "SubSystemSN", board_type, host, source) '
                    "VALUES (?, ?, ?, ?, ?)",
                    (serial, subsystem, board_type, socket.gethostname(), SOURCE_MANUAL),
                )
                if write_uncertain:
                    cursor = execute_write(
                        connection,
                        'UPDATE issued_serial SET write_status = \'uncertain\', write_reservation = ? '
                        'WHERE "ManufacturingSN" = ? AND board_type = ?',
                        (reservation_token, serial, board_type),
                    )
                    if cursor.rowcount != 1:
                        raise SerialAllocationError("Unable to record uncertain status for serial %s" % serial)
                parsed = parse_serial(serial)
                if parsed is not None:
                    prefix, value = parsed
                    execute_write(
                        connection,
                        "INSERT INTO serial_counter (prefix, next_value) VALUES (?, ?) "
                        "ON CONFLICT(prefix) DO UPDATE SET next_value = max(next_value, excluded.next_value)",
                        (prefix, value + 1),
                    )
                connection.execute("COMMIT")
            except Exception:
                if connection.in_transaction:
                    connection.execute("ROLLBACK")
                raise
            return ManualRecordResult(RECORD_RECORDED, reservation_token=reservation_token)
        except sqlite3.Error as e:
            raise SerialAllocationError("Serial database error (%s): %s" % (self._db_path, e)) from e
        finally:
            connection.close()

    def mark_removed(self, board_type: str, serial: str) -> bool:
        """Mark a registered ManufacturingSN as removed from its board (source 'removed').

        Returns True if the row was marked and False if it is not registered. A value registered for a
        different board type is left unchanged and raises SerialAllocationError. The row is kept, so the
        ManufacturingSN is never reissued.
        """
        serial = serial.strip()
        if not serial:
            raise SerialAllocationError("Cannot mark an empty serial removed for board type '%s'" % board_type)
        try:
            connection = self._connect()
        except sqlite3.Error as e:
            raise SerialAllocationError("Serial database error (%s): %s" % (self._db_path, e)) from e
        try:
            connection.execute("BEGIN IMMEDIATE")
            try:
                row = connection.execute(
                    'SELECT board_type FROM issued_serial WHERE "ManufacturingSN" = ?', (serial,)
                ).fetchone()
                if row is None:
                    connection.execute("ROLLBACK")
                    return False
                if row[0] != board_type:
                    raise SerialAllocationError("Serial %s is registered for %s, not %s" % (serial, row[0], board_type))
                execute_write(
                    connection,
                    'UPDATE issued_serial SET source = ? WHERE "ManufacturingSN" = ? AND board_type = ?',
                    (SOURCE_REMOVED, serial, board_type))
                connection.execute("COMMIT")
                return True
            except Exception:
                if connection.in_transaction:
                    connection.execute("ROLLBACK")
                raise
        except sqlite3.Error as e:
            raise SerialAllocationError("Serial database error (%s): %s" % (self._db_path, e)) from e
        finally:
            connection.close()
