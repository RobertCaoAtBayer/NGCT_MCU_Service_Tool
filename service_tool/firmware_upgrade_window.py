"""Service Tool firmware upgrade window — MOT select + FTDI NGCT flash."""

from __future__ import annotations

import json
import os
import queue
import sys
import threading
import tkinter as tk
from collections.abc import Callable
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from service_tool.command_history import app_data_dir

RECENT_FILENAME = "firmware_upgrade_recent.json"
RECENT_MAX = 10


def _firmware_upgrade_dir_candidates() -> tuple[Path, ...]:
    """Repo-local vendor copy, then PyInstaller onefile extract dir when frozen."""
    candidates: list[Path] = [
        # service_tool/ → repo root / firmware_upgrade/
        Path(__file__).resolve().parents[1] / "firmware_upgrade",
    ]
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / "firmware_upgrade")
    return tuple(candidates)


def _ensure_programmer_path() -> Path | None:
    for candidate in _firmware_upgrade_dir_candidates():
        if candidate.is_dir() and (candidate / "ngct_ftdi_programmer.py").is_file():
            path = str(candidate)
            if path not in sys.path:
                sys.path.insert(0, path)
            return candidate
    # Frozen / adjacent packaging: modules may already be importable.
    return None


def _import_programmer():
    _ensure_programmer_path()
    from ngct_ftdi_programmer import do_mcu_or_fcm_mot_upgrade, open_ftdi_device

    return do_mcu_or_fcm_mot_upgrade, open_ftdi_device


def default_recent_path() -> str:
    return os.path.join(app_data_dir(), RECENT_FILENAME)


PreparePortsFn = Callable[[], None]
RestorePortsFn = Callable[[], None]


class FirmwareUpgradeFrame(ttk.Frame):
    def __init__(
        self,
        parent,
        *,
        prepare_ports: PreparePortsFn | None = None,
        restore_ports: RestorePortsFn | None = None,
        recent_path: str | None = None,
        status_sink: Callable[[str], None] | None = None,
    ):
        super().__init__(parent, padding=8)
        self._prepare_ports = prepare_ports
        self._restore_ports = restore_ports
        self._recent_path = recent_path or default_recent_path()
        self._status_sink = status_sink
        self._file_path = tk.StringVar(value="")
        self._progress = tk.DoubleVar(value=0.0)
        self._ftdi_status = tk.StringVar(value="FTDI: not checked")
        self._upgrade_in_progress = False
        self._alive = True
        self._drain_after_id: str | None = None
        self._ui_queue: queue.Queue = queue.Queue()
        self._recent_files: list[str] = []
        self._load_recent_files()
        self._build_ui()
        self.bind("<Destroy>", self._on_destroy, add="+")
        self._drain_after_id = self.after(50, self._drain_ui_queue)

    def _on_destroy(self, _event=None) -> None:
        self._alive = False
        if self._drain_after_id is not None:
            try:
                self.after_cancel(self._drain_after_id)
            except tk.TclError:
                pass
            self._drain_after_id = None

    def _build_ui(self) -> None:
        row = ttk.Frame(self)
        row.pack(fill=tk.X, pady=(0, 6))
        row.columnconfigure(1, weight=1)
        ttk.Button(row, text="Select MOT", command=self._browse_mot, width=12).grid(
            row=0, column=0, padx=(0, 4)
        )
        self._recent_var = tk.StringVar(value="Recent MOT files")
        self._recent_menu = ttk.OptionMenu(row, self._recent_var, self._recent_var.get())
        self._recent_menu.grid(row=0, column=1, sticky="ew", padx=(0, 4))
        self._upgrade_btn = ttk.Button(row, text="Upgrade", command=self._on_upgrade, width=10)
        self._upgrade_btn.grid(row=0, column=2)
        self._refresh_recent_menu()

        ttk.Label(self, textvariable=self._file_path, wraplength=520, anchor="w").pack(
            fill=tk.X, pady=(0, 4)
        )
        ttk.Label(self, textvariable=self._ftdi_status, anchor="w").pack(fill=tk.X, pady=(0, 4))

        prog = ttk.Frame(self)
        prog.pack(fill=tk.X, pady=(0, 6))
        prog.columnconfigure(1, weight=1)
        ttk.Label(prog, text="Progress:").grid(row=0, column=0, sticky="w", padx=(0, 6))
        ttk.Progressbar(prog, variable=self._progress, maximum=100).grid(
            row=0, column=1, sticky="ew"
        )

        log_frame = ttk.Frame(self)
        log_frame.pack(fill=tk.BOTH, expand=True)
        self._log = tk.Text(log_frame, height=16, wrap="word", state="disabled")
        scroll = ttk.Scrollbar(log_frame, orient=tk.VERTICAL, command=self._log.yview)
        self._log.configure(yscrollcommand=scroll.set)
        self._log.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scroll.pack(side=tk.RIGHT, fill=tk.Y)

    def _set_status(self, text: str) -> None:
        if self._status_sink is not None:
            self._status_sink(text)

    def _append_log(self, text: str) -> None:
        self._log.configure(state="normal")
        self._log.insert(tk.END, text)
        if not text.endswith("\n"):
            self._log.insert(tk.END, "\n")
        self._log.see(tk.END)
        self._log.configure(state="disabled")

    def _browse_mot(self) -> None:
        path = filedialog.askopenfilename(
            parent=self,
            title="Select MOT firmware",
            filetypes=[("MOT files", "*.mot"), ("All files", "*.*")],
        )
        if path:
            self._select_mot(path)

    def _select_mot(self, path: str) -> None:
        path = path.strip()
        if not path:
            return
        self._file_path.set(path)
        self._remember_recent(path)
        self._append_log(f"Selected: {path}")

    def _remember_recent(self, path: str) -> None:
        if path in self._recent_files:
            self._recent_files.remove(path)
        self._recent_files.insert(0, path)
        self._recent_files = self._recent_files[:RECENT_MAX]
        self._refresh_recent_menu()
        self._save_recent_files()

    def _refresh_recent_menu(self) -> None:
        menu = self._recent_menu["menu"]
        menu.delete(0, "end")
        if not self._recent_files:
            menu.add_command(label="(none)", state="disabled")
            return
        for path in self._recent_files:
            menu.add_command(label=path, command=lambda p=path: self._select_mot(p))

    def _load_recent_files(self) -> None:
        self._recent_files = []
        try:
            with open(self._recent_path, encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, json.JSONDecodeError):
            return
        if isinstance(data, dict):
            items = data.get("recent_files") or []
        elif isinstance(data, list):
            items = data
        else:
            return
        self._recent_files = [str(item) for item in items if str(item).strip()][:RECENT_MAX]

    def _save_recent_files(self) -> None:
        parent = os.path.dirname(self._recent_path)
        try:
            if parent:
                os.makedirs(parent, exist_ok=True)
            with open(self._recent_path, "w", encoding="utf-8") as handle:
                json.dump({"recent_files": self._recent_files}, handle, indent=2)
                handle.write("\n")
        except OSError:
            return

    def _set_ui_busy(self, busy: bool) -> None:
        state = tk.DISABLED if busy else tk.NORMAL
        self._upgrade_btn.configure(state=state)
        self._recent_menu.configure(state=state)
        if not busy:
            self._progress.set(0)

    def _on_upgrade(self) -> None:
        if self._upgrade_in_progress:
            return
        mot = self._file_path.get().strip()
        if not mot or not os.path.isfile(mot):
            messagebox.showerror("Firmware upgrade", "Select a valid MOT file first.", parent=self)
            return
        if not messagebox.askokcancel(
            "Confirm firmware upgrade",
            f"Load {os.path.basename(mot)}?\n\n"
            "Service Tool will close the debug and MCU ports, flash over FTDI, "
            "then reopen all ports.",
            parent=self,
        ):
            return
        self._set_ui_busy(True)
        self._upgrade_in_progress = True
        self.after(50, lambda: self._start_upgrade(mot))

    def _start_upgrade(self, mot: str) -> None:
        self._append_log(f"Preparing ports for upgrade: {mot}")
        self._set_status("Firmware upgrade: closing debug and MCU ports…")
        try:
            if self._prepare_ports is not None:
                self._prepare_ports()
        except Exception as exc:
            self._append_log(f"ERROR: failed to close ports: {exc}")
            self._set_status(f"Firmware upgrade aborted: {exc}")
            # Prepare may have already closed ports; always try to restore.
            try:
                if self._restore_ports is not None:
                    self._restore_ports()
            except Exception as restore_exc:
                self._append_log(f"ERROR: failed to reopen ports: {restore_exc}")
            self._upgrade_in_progress = False
            self._set_ui_busy(False)
            return

        thread = threading.Thread(
            target=self._upgrade_worker,
            args=(mot,),
            name="service-tool-firmware-upgrade",
            daemon=True,
        )
        thread.start()

    def _upgrade_worker(self, mot: str) -> None:
        ftdi = None
        ok = False
        try:
            do_upgrade, open_ftdi = _import_programmer()
            self._ui_queue.put(("log", "Opening FTDI NGCT device…"))
            ftdi = open_ftdi()
            self._ui_queue.put(("ftdi", "FTDI: NGCT open"))
            self._ui_queue.put(("log", "Starting MOT upgrade…"))
            ok = bool(
                do_upgrade(
                    mot,
                    ftdi_file_handle=ftdi,
                    device_description=None,
                    verify=False,
                    update_function=self._queue_progress,
                    dump_extract_filename=None,
                )
            )
            self._ui_queue.put(("log", "Upgrade finished OK." if ok else "Upgrade finished with errors."))
        except Exception as exc:
            self._ui_queue.put(("log", f"ERROR: firmware upgrade failed: {exc}"))
            self._ui_queue.put(("ftdi", f"FTDI: error ({exc})"))
        finally:
            if ftdi is not None:
                try:
                    ftdi.close()
                except Exception:
                    pass
            self._ui_queue.put(("done", ok))

    def _queue_progress(self, current_value: int, max_value: int) -> None:
        if max_value > 0:
            current_value = int(current_value / max_value * 100)
        self._ui_queue.put(("progress", current_value))

    def _drain_ui_queue(self) -> None:
        if not self._alive:
            return
        finished = False
        ok = False
        while True:
            try:
                kind, payload = self._ui_queue.get_nowait()
            except queue.Empty:
                break
            if kind == "progress":
                self._progress.set(float(payload))
            elif kind == "log":
                self._append_log(str(payload))
            elif kind == "ftdi":
                self._ftdi_status.set(str(payload))
            elif kind == "done":
                finished = True
                ok = bool(payload)
        if finished:
            self._on_upgrade_finished(ok)
        if self._alive:
            self._drain_after_id = self.after(50, self._drain_ui_queue)

    def _on_upgrade_finished(self, ok: bool) -> None:
        self._append_log("Reopening all ports…")
        self._set_status("Firmware upgrade: reopening all ports…")
        try:
            if self._restore_ports is not None:
                self._restore_ports()
        except Exception as exc:
            self._append_log(f"ERROR: failed to reopen ports: {exc}")
            self._set_status(f"Firmware upgrade ports restore failed: {exc}")
        else:
            self._set_status(
                "Firmware upgrade complete; ports reopened."
                if ok
                else "Firmware upgrade ended with errors; ports reopened."
            )
        self._upgrade_in_progress = False
        self._set_ui_busy(False)
        self._ftdi_status.set("FTDI: released")
