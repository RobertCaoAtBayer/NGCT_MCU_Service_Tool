"""USB hardware identity editor. All widget operations run on the Tk thread."""
from __future__ import annotations

import csv
import re
import sys
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from service_tool.db_export import DbExportError, export_db_to_csv, export_db_to_sql
from service_tool.hardware_info import (
    HardwareOperations, HardwareResult, HardwareValues, SharedRegister, is_unconfigured, load_defaults,
)

_INVALID_FILENAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')

# Display-only abbreviations for long protocol board ids.
_ENCODER_PREFIXES = (
    ("FLUSH_PATIENT", "FP"),
    ("CONTRAST_PATIENT", "CP"),
    ("FLUSH_FILL", "FF"),
    ("CONTRAST_FILL", "CF"),
)
_BOARD_LABELS = {
    "FLUSH_HEAT_MAINTAINER": "FLUSH_HM",
    "CONTRAST_HEAT_MAINTAINER": "CONTRAST_HM",
}


def board_label(name: str) -> str:
    """Compact Hardware Info row label; protocol/board keys stay full."""
    if name in _BOARD_LABELS:
        return _BOARD_LABELS[name]
    if not name.endswith("_ENCODER"):
        return name
    label = name.removeprefix("FCM_")
    for full, short in _ENCODER_PREFIXES:
        if label.startswith(full + "_") or label == full + "_ENCODER":
            return short + label[len(full):]
    return label


class HardwareInfoTab(ttk.Frame):
    HEADERS = ("Board", "SubSystemSN", "Revision", "ManufacturingSN", "FW", "Write", "Auto")
    WIDTHS = (20, 8, 20, 2)
    FW_COLUMN = 4  # 1-based grid column of the firmware-behavior entry

    def __init__(self, parent, worker, *, defaults_path=None, db_path=None):
        super().__init__(parent)
        self.worker = worker
        self._connected = False
        self._usb_connected = False
        self._busy = False
        self._batch = []
        self._results = []
        self._session = None
        self._setting = False
        self._rows = {}
        self._templates = {}
        self._entries = []
        self._borders = {}
        self._buttons = {}
        self._message = tk.StringVar(value="Connect via USB to read or program hardware identity.")
        self._log_sink = None
        self._pending_log = []
        self._message.trace_add("write", lambda *_args: self._info(self._message.get()))
        self._service_note_shown = False
        try:
            self.defaults = load_defaults(Path(defaults_path) if defaults_path else None)
            # Pass None so unit tests that mock HardwareOperations never open a real register.
            register = SharedRegister(db_path=db_path) if db_path is not None else None
            self.operations = HardwareOperations(register)
        except Exception as exc:
            self.defaults = ()
            self.operations = None
            self._message.set(str(exc))
            ttk.Label(self, textvariable=self._message, wraplength=500, foreground="red").pack(padx=8, pady=8)
            return

        strip = ttk.Frame(self)
        strip.pack(side=tk.TOP, fill=tk.X, padx=4, pady=4)
        self._read_button = ttk.Button(strip, text="Read All", command=self._read_all)
        self._read_button.pack(side=tk.LEFT, padx=(0, 4))
        self._auto_all_button = ttk.Button(strip, text="Auto All", command=self._auto_all)
        self._auto_all_button.pack(side=tk.LEFT, padx=(0, 4))
        self._save_sn_button = ttk.Button(strip, text="Save SN", command=self._save_sn)
        self._save_sn_button.pack(side=tk.LEFT, padx=(0, 4))
        self._export_csv_button = ttk.Button(strip, text="Export db to CSV", command=self._export_db_csv)
        self._export_csv_button.pack(side=tk.LEFT, padx=(0, 4))
        self._export_sql_button = ttk.Button(strip, text="Export db", command=self._export_db_sql)
        self._export_sql_button.pack(side=tk.LEFT)
        area = ttk.Frame(self)
        area.pack(side=tk.TOP, fill=tk.BOTH, expand=True)
        canvas = tk.Canvas(area, width=620, height=400, highlightthickness=0)
        horizontal = ttk.Scrollbar(area, orient=tk.HORIZONTAL, command=canvas.xview)
        vertical = ttk.Scrollbar(area, orient=tk.VERTICAL, command=canvas.yview)
        canvas.configure(xscrollcommand=horizontal.set, yscrollcommand=vertical.set)
        canvas.grid(row=0, column=0, sticky="nsew")
        vertical.grid(row=0, column=1, sticky="ns")
        horizontal.grid(row=1, column=0, sticky="ew")
        area.columnconfigure(0, weight=1)
        area.rowconfigure(0, weight=1)
        table = ttk.Frame(canvas)
        canvas.create_window((0, 0), window=table, anchor="nw")
        def fit(_event=None):
            canvas.configure(scrollregion=canvas.bbox("all"))
            needed = table.winfo_reqheight()
            if int(canvas.cget("height")) != needed:
                canvas.configure(height=needed)
            if canvas.winfo_ismapped() and canvas.winfo_height() < needed:
                vertical.grid()
            else:
                vertical.grid_remove()

        table.bind("<Configure>", fit)
        canvas.bind("<Configure>", fit, add="+")
        style = ttk.Style(self)
        self._normal_border = style.lookup("TFrame", "background") or self.winfo_toplevel().cget("background")
        row_button_font = ("Consolas" if sys.platform == "win32" else "Menlo", 9, "bold")
        for col, header in enumerate(self.HEADERS):
            ttk.Label(table, text=header, font=("TkDefaultFont", 9, "bold")).grid(
                row=0, column=col, padx=2, pady=2, sticky="e" if col == 0 else "w")
        for row_index, board in enumerate(self.defaults, 1):
            ttk.Label(table, text=board_label(board.board)).grid(
                row=row_index, column=0, padx=2, pady=1, sticky="e")
            initial = ("", board.revision, board.manufacture_serial, str(board.firmware_behavior_id))
            self._templates[board.board] = list(initial)
            variables = [tk.StringVar(value=value) for value in initial]
            self._rows[board.board] = variables
            borders = []
            for col, (variable, width) in enumerate(zip(variables, self.WIDTHS), 1):
                border = tk.Frame(table, highlightthickness=2, bd=0, highlightbackground=self._normal_border,
                                  highlightcolor=self._normal_border, background=self._normal_border)
                border.grid(row=row_index, column=col, padx=1, pady=0, sticky="ew")
                entry_opts = {"textvariable": variable, "width": width}
                if col == self.FW_COLUMN:
                    entry_opts["validate"] = "key"
                    entry_opts["validatecommand"] = (self.register(self._digits_only), "%P")
                entry = ttk.Entry(border, **entry_opts)
                entry.pack(fill=tk.X)
                borders.append(border)
                self._entries.append(entry)
                variable.trace_add("write", lambda *_args, b=board.board, i=col - 1: self._edited(b, i))
            self._borders[board.board] = borders
            update = tk.Button(table, text="...", width=1, padx=0, pady=0, highlightthickness=0,
                               font=row_button_font, command=lambda b=board: self._start("update", [b]))
            auto = tk.Button(table, text="Auto", width=5, padx=2, pady=0, highlightthickness=0,
                             font=row_button_font, command=lambda b=board: self._start("auto", [b]))
            update.grid(row=row_index, column=5, padx=2, pady=1)
            auto.grid(row=row_index, column=6, padx=2, pady=1)
            self._buttons[board.board] = (update, auto)
        table.update_idletasks()
        fit()
        self._refresh_state()

    def set_log_sink(self, sink):
        """Route Hardware Info output to `sink(text)` (the Debug Console); flushes earlier output."""
        self._log_sink = sink
        pending, self._pending_log = vars(self).get("_pending_log", []), []
        for text in pending:
            sink(text)

    def _info(self, text: str, prefix: str = "INFO"):
        lines = [line for line in str(text).replace("\r\n", "\n").split("\n") if line.strip()]
        if not lines:
            return
        output = "".join(f"{prefix} {line}\n" for line in lines)
        sink = vars(self).get("_log_sink")
        if sink is None:
            vars(self).setdefault("_pending_log", []).append(output)
        else:
            sink(output)

    ERROR_BORDER = "red"
    SUCCESS_BORDER = "green"
    # "skipped" from Auto means GET succeeded and the board was already configured.
    SUCCESS_STATUSES = ("read", "assigned", "skipped")

    def _mark(self, board, color=None):
        borders = vars(self).get("_borders", {}).get(board, ())
        color = color or getattr(self, "_normal_border", "")
        for border in borders:
            border.configure(highlightbackground=color, highlightcolor=color, background=color)

    def _mark_result(self, result: HardwareResult):
        self._mark(result.board, self.ERROR_BORDER if result.status == "failed" else
                   self.SUCCESS_BORDER if result.status in self.SUCCESS_STATUSES else None)

    def _border_is(self, board, color) -> bool:
        return any(str(border.cget("highlightbackground")) == color for border in self._borders.get(board, ()))

    def is_marked_failed(self, board) -> bool:
        return self._border_is(board, self.ERROR_BORDER)

    def is_marked_succeeded(self, board) -> bool:
        return self._border_is(board, self.SUCCESS_BORDER)

    @staticmethod
    def _digits_only(proposed: str) -> bool:
        return proposed == "" or proposed.isdigit()

    def _edited(self, _board, _index):
        # Programmatic sets use `_setting` so baselines (`_templates`) stay put; operator edits
        # only refresh button enablement (Write = dirty row, Auto = blank SubSystemSN).
        if not self._setting:
            self._refresh_state()

    def _row_dirty(self, board) -> bool:
        current = [variable.get() for variable in self._rows[board]]
        return current != self._templates.get(board, current)

    def _refresh_state(self):
        if not self.operations:
            return
        enabled = self._connected and not self._busy
        state = "normal" if enabled else "disabled"
        self._read_button.configure(state=state)
        self._auto_all_button.configure(state=state)
        export_state = "disabled" if self._busy else "normal"
        self._save_sn_button.configure(state=export_state)
        self._export_csv_button.configure(state=export_state)
        self._export_sql_button.configure(state=export_state)
        for entry in self._entries:
            entry.configure(state="disabled" if self._busy else "normal")
        for board, (update, auto) in self._buttons.items():
            update.configure(state="normal" if enabled and self._row_dirty(board) else "disabled")
            auto.configure(state="normal" if enabled and is_unconfigured(self._rows[board][0].get()) else "disabled")

    @staticmethod
    def _safe_csv_filename(manufacturing_sn: str) -> str | None:
        name = manufacturing_sn.strip().rstrip(". ")
        if not name or _INVALID_FILENAME_CHARS.search(name):
            return None
        return f"export_serial_{name}.csv"

    def _save_sn(self):
        if not self.operations or self._busy:
            return
        mcu_row = self._rows.get("MCU")
        if mcu_row is None:
            messagebox.showerror("Save SN", "MCU row is missing from the hardware table.", parent=self)
            return
        manufacturing_sn = mcu_row[2].get().strip()
        if is_unconfigured(manufacturing_sn):
            messagebox.showerror(
                "Save SN", "MCU ManufacturingSN is empty or unconfigured; read or assign it first.", parent=self
            )
            return
        filename = self._safe_csv_filename(manufacturing_sn)
        if filename is None:
            messagebox.showerror(
                "Save SN", f"MCU ManufacturingSN is not a valid filename: {manufacturing_sn!r}", parent=self
            )
            return
        destination = filedialog.askdirectory(parent=self, title="Save machine serial numbers CSV")
        if not destination:
            return
        path = Path(destination) / filename
        headers = ("Board", "SubSystemSN", "Revision", "ManufacturingSN", "FW")
        try:
            with path.open("w", encoding="utf-8", newline="") as handle:
                writer = csv.writer(handle)
                writer.writerow(headers)
                for board in self.defaults:
                    values = [var.get() for var in self._rows[board.board]]
                    writer.writerow((board_label(board.board), *values))
        except OSError as exc:
            messagebox.showerror("Save SN", f"Cannot write {path}: {exc}", parent=self)
            return
        self._message.set(f"Saved serial numbers to {path}")

    def _export_db_csv(self):
        if not self.operations or self._busy:
            return
        destination = filedialog.askdirectory(parent=self, title="Export serial register to CSV")
        if not destination:
            return
        try:
            written = export_db_to_csv(self.operations.register.path, destination)
        except DbExportError as exc:
            messagebox.showerror("Export db to CSV", str(exc), parent=self)
            return
        names = ", ".join(Path(path).name for path in written) or "(no tables)"
        self._message.set(f"Exported CSV to {destination}: {names}")

    def _export_db_sql(self):
        if not self.operations or self._busy:
            return
        destination = filedialog.asksaveasfilename(
            parent=self,
            title="Export serial register SQL dump",
            defaultextension=".sql",
            filetypes=[("SQL dump", "*.sql"), ("All files", "*.*")],
        )
        if not destination:
            return
        try:
            written = export_db_to_sql(self.operations.register.path, destination)
        except DbExportError as exc:
            messagebox.showerror("Export db", str(exc), parent=self)
            return
        self._message.set(f"Exported SQL dump to {written}")

    def set_connection(self, connected: bool, stream_type: str | None):
        was_usb = getattr(self, "_usb_connected", self._connected)
        self._usb_connected = connected and stream_type == "usb"
        active = getattr(self.worker, "hardware_session_active", lambda _session: False)
        self._connected = self._usb_connected and active(self.worker.session)
        show_note = self._connected and not getattr(self.worker, "service_mode_verified", True)
        if show_note and not vars(self).get("_service_note_shown", False):
            self._info("Service mode is unavailable; its SET_SERVICE_MODE response is used only as "
                       "a synchronization boundary.", prefix="NOTE")
        self._service_note_shown = show_note
        if was_usb and not self._usb_connected:
            self._reset_rows()
        if not self._connected:
            self._busy = False
            self._batch = []
            self._session = None
            if self.operations:
                self._message.set(
                    "USB connected, but Hardware Info is disabled because service mode was not verified."
                    if self._usb_connected else
                    "Hardware identity is USB only; TCP simulator handlers do not store identity."
                    if connected else "Connect via USB to read or program hardware identity."
                )
        elif self.operations:
            self._message.set("USB connected. Read, update or assign hardware identity.")
        self._refresh_state()

    def _reset_rows(self):
        self._setting = True
        try:
            for board in self.defaults:
                self._mark(board.board)
                initial = ["", board.revision, board.manufacture_serial, str(board.firmware_behavior_id)]
                self._templates[board.board] = initial.copy()
                for variable, value in zip(self._rows[board.board], initial):
                    variable.set(value)
        finally:
            self._setting = False

    def _read_all(self):
        self._start("read", self.defaults)

    def _auto_all(self):
        if messagebox.askyesno("Auto All", "Read every board and program manufacturing identity into each "
                               "unconfigured board using loaded JSON defaults?\n"
                               "ManufacturingSN is programmed with the allocated full serial and SubSystemSN is left blank; "
                               "operator edits are ignored. Configured boards are skipped.",
                               parent=self):
            self._start("auto", self.defaults, summary=True)

    def _start(self, action, boards, summary=False):
        if not self._connected or self._busy:
            return
        initial_session = self.worker.session
        """ no need to ask for confirmation. This should be the only tool used.
        if action in ("auto", "update") and not messagebox.askyesno(
            "Serial register safety",
            "The legacy firmware reference GUI and other non-cooperating serial tools do not honor this "
            "Service Tool's guard. Stop them and do not run them concurrently while assigning or updating "
            "hardware serials.\n\nDo you confirm they are stopped and will remain stopped?",
            default=messagebox.NO, parent=self,
        ):
            self._message.set("Hardware write cancelled: concurrent-tool acknowledgement was not given.")
            return
        """
        if (initial_session != self.worker.session or not self._connected
                or not self.worker.hardware_session_active(initial_session)):
            self._message.set("Hardware operation cancelled: the USB connection changed.")
            return
        self._session = initial_session
        self._action = action
        self._summary = summary or len(boards) > 1
        self._results = []
        self._stopped_count = 0
        self._batch = []
        for board in boards:
            fields = ["", board.revision, board.manufacture_serial, str(board.firmware_behavior_id)] if action == "auto" else [
                v.get() for v in self._rows[board.board]
            ]
            self._batch.append((board, HardwareValues(*fields)))
        self._busy = True
        self._refresh_state()
        self._next()

    def _next(self):
        if not self._batch:
            self._finish()
            return
        board, values = self._batch.pop(0)
        self._current_board = board.board
        self._mark(board.board)
        session = self._session
        action = self._action
        self._enqueue(board, values, session, action)

    def _enqueue(self, board, values, session, action, consent=None):
        active = lambda: self.worker.hardware_session_active(session)

        def execute(cli):
            try:
                if action == "read":
                    return self.operations.read(cli, board, active)
                if action == "auto":
                    return self.operations.auto(cli, board, values, active, external_tools_acknowledged=True)
                return self.operations.update(cli, board, values, active,
                                              external_tools_acknowledged=True, consent=consent)
            except Exception as exc:
                detail = f"Unexpected hardware error: {exc}"
                if action != "read":
                    detail += ". If SET was sent, inspect and reconcile the board and register before issuing serials."
                return HardwareResult(board.board, action, "failed", detail,
                                      halt_batch=True, quarantine_session=True)

        if not self.worker.enqueue_hardware(session, execute):
            self._busy = False
            self._batch = []
            self._message.set("Hardware operation cancelled: USB connection closed.")
            self._refresh_state()

    def apply_result(self, session: int, result: HardwareResult):
        if not self._busy or session != self._session or session != self.worker.session:
            if result.action in ("auto", "update"):
                self.apply_quarantined_result(session, result)
            return
        if result.confirmation is not None:
            confirmation = result.confirmation
            approved = messagebox.askyesno(
                "Uncertain serial: original board confirmation",
                f"Board type: {confirmation.board}\nSerial: {confirmation.serial}\n\n"
                "This serial is marked UNCERTAIN. It may already have been written to a physical board.\n\n"
                "Have you inspected the ORIGINAL board, stopped any pending write, and verified that this "
                "serial is not still assigned to a different physical board (or verified that this is "
                "the original board)?\n\nChoose No unless all of these are true.",
                default=messagebox.NO, parent=self,
            )
            if approved and session == self.worker.session and self.worker.hardware_session_active(session):
                board = next(board for board in self.defaults if board.board == confirmation.board)
                self._enqueue(board, result.values, session, "update", confirmation)
            elif session == self.worker.session:
                self._results.append(HardwareResult(result.board, "update", "skipped",
                                                    "Reconciliation was not confirmed; no SET was sent."))
                self._message.set("Reconciliation was not confirmed; no SET was sent.")
                self._batch = []
                self._finish()
            return
        if result.values is not None or result.action == "read":
            values = result.values or HardwareValues("", "", "", "")
            applied = [
                values.serial, values.revision, values.manufacture_serial, values.firmware_behavior
            ]
            self._setting = True
            try:
                for variable, value in zip(self._rows[result.board], applied):
                    variable.set(value)
            finally:
                self._setting = False
            # Keep Write gated on operator edits: any applied GET/SET result becomes the new baseline.
            self._templates[result.board] = list(applied)
        self._mark_result(result)
        self._results.append(result)
        self._message.set(f"{result.board}: {result.detail}")
        if result.halt_batch and self._batch:
            self._stopped_count = len(self._batch)
            self._batch = []
        self._next()

    def apply_error(self, session: int, message: str):
        if self._busy and session == self._session and session == self.worker.session:
            if self._action != "read":
                message += "\nIf SET was sent, inspect and reconcile the board and register before issuing serials."
            self.apply_result(session, HardwareResult(self._current_board, self._action, "failed", message, halt_batch=True))
        else:
            self._late_outcome(session, f"Hardware worker error: {message}\n"
                               "If SET was sent, inspect and reconcile the board and register before issuing serials.")

    def apply_quarantined_result(self, session: int, result: HardwareResult):
        key = result.allocated_serial or (result.values.serial if result.values else "")
        serial = f" (serial {key})" if key else ""
        self._late_outcome(session, f"{result.board}{serial}: {result.detail}")

    def _late_outcome(self, session: int, detail: str):
        self._info(f"Hardware Info: an operation from connection {session} completed after disconnect or "
                   f"reconnection. The current session's table was not changed.\n{detail}")

    def _finish(self):
        self._busy = False
        self._refresh_state()
        if self._summary:
            if self._action == "auto":
                sections = []
                for status, title in (("assigned", "Assigned"), ("skipped", "Skipped"), ("failed", "Failed")):
                    rows = [f"{r.board}: {r.detail}" for r in self._results if r.status == status]
                    sections.append(f"{title} ({len(rows)}):\n" + ("\n".join(rows) or "-"))
                text = "\n\n".join(sections)
            else:
                failed = [f"{r.board}: {r.detail}" for r in self._results if r.status == "failed"]
                text = "Read All complete." if not failed else "Read failures:\n" + "\n".join(failed)
            if self._stopped_count:
                text += f"\n\nBatch stopped; {self._stopped_count} rows not attempted."
            self._message.set(text)
