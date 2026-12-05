import csv
import os
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from service_tool.db_export import DbExportError, export_db_to_csv, export_db_to_sql
from service_tool.hardware_info import SharedRegister


class DbExportTest(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.db_path = os.path.join(self._temp.name, "serial_numbers.db")
        self.register = SharedRegister(db_path=self.db_path)
        self.register.prepare()
        with closing(sqlite3.connect(self.db_path)) as connection:
            connection.execute(
                "INSERT INTO serial_counter (prefix, next_value) VALUES (?, ?)",
                ("PA1901-VV1-WVTR-", 42),
            )
            connection.execute(
                "INSERT INTO issued_serial "
                '("ManufacturingSN", "SubSystemSN", board_type, issued_at, host, source, '
                "firmware_behavior, write_status, write_reservation) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                ("PA1901-VV1-WVTR-000041", "PA1901-VV1-WVTR-000041", "FLUSH_AD",
                 "2026-01-02 03:04:05", "testhost", "auto", 3, "confirmed", "token-1"),
            )
            connection.commit()

    def test_export_db_to_csv_writes_headers_and_rows(self):
        destination = Path(self._temp.name) / "csv_out"
        destination.mkdir()
        written = export_db_to_csv(self.db_path, destination)
        names = {Path(path).name for path in written}
        self.assertEqual(names, {"issued_serial.csv", "serial_counter.csv"})

        with (destination / "serial_counter.csv").open(newline="", encoding="utf-8") as handle:
            rows = list(csv.reader(handle))
        self.assertEqual(rows[0], ["prefix", "next_value"])
        self.assertEqual(rows[1], ["PA1901-VV1-WVTR-", "42"])

        with (destination / "issued_serial.csv").open(newline="", encoding="utf-8") as handle:
            rows = list(csv.reader(handle))
        self.assertEqual(
            rows[0],
            [
                "ManufacturingSN",
                "SubSystemSN",
                "board_type",
                "issued_at",
                "host",
                "source",
                "firmware_behavior",
                "write_status",
                "write_reservation",
            ],
        )
        self.assertEqual(
            rows[1],
            ["PA1901-VV1-WVTR-000041", "PA1901-VV1-WVTR-000041", "FLUSH_AD",
             "2026-01-02 03:04:05", "testhost", "auto", "3", "confirmed", "token-1"],
        )

    def test_export_db_to_sql_reconstructs_register(self):
        dump_path = Path(self._temp.name) / "serial_numbers.sql"
        written = export_db_to_sql(self.db_path, dump_path)
        self.assertEqual(written, os.fspath(dump_path))
        self.assertTrue(dump_path.is_file())

        restored = Path(self._temp.name) / "restored.db"
        with dump_path.open(encoding="utf-8") as handle:
            script = handle.read()
        with closing(sqlite3.connect(restored)) as connection:
            connection.executescript(script)
            counters = connection.execute(
                "SELECT prefix, next_value FROM serial_counter ORDER BY prefix"
            ).fetchall()
            issued = connection.execute(
                'SELECT "ManufacturingSN", "SubSystemSN", board_type, host, source, '
                'firmware_behavior, write_status, write_reservation '
                'FROM issued_serial ORDER BY "ManufacturingSN"'
            ).fetchall()
        self.assertEqual(counters, [("PA1901-VV1-WVTR-", 42)])
        self.assertEqual(issued, [("PA1901-VV1-WVTR-000041", "PA1901-VV1-WVTR-000041", "FLUSH_AD", "testhost", "auto", 3, "confirmed", "token-1")])

    def test_missing_database_raises(self):
        missing = os.path.join(self._temp.name, "missing.db")
        with self.assertRaises(DbExportError):
            export_db_to_csv(missing, self._temp.name)
        with self.assertRaises(DbExportError):
            export_db_to_sql(missing, os.path.join(self._temp.name, "out.sql"))

    def test_csv_destination_must_be_directory(self):
        not_a_dir = Path(self._temp.name) / "file.txt"
        not_a_dir.write_text("x", encoding="utf-8")
        with self.assertRaises(DbExportError):
            export_db_to_csv(self.db_path, not_a_dir)


if __name__ == "__main__":
    unittest.main()
