import tkinter as tk
from tkinter import ttk

from service_tool.command_history import CommandHistory
from service_tool.digest_worker import DigestWorker

FONT_FAMILY = "Consolas"
FONT_SIZE_DEFAULT = 12
FONT_SIZE_MIN = 6
FONT_SIZE_MAX = 24
_LOG_NAV_KEYS = frozenset(
    {
        "Left",
        "Right",
        "Up",
        "Down",
        "Home",
        "End",
        "Prior",
        "Next",
        "Shift_L",
        "Shift_R",
        "Control_L",
        "Control_R",
        "Alt_L",
        "Alt_R",
        "Escape",
    }
)
_FONT_SIZE_KEYS = frozenset({"plus", "equal", "minus", "KP_Add", "KP_Subtract"})

_LIGHT_THEME = {
    "bg": "#ffffff",
    "fg": "#1c1c1c",
    "tx": "#0087bd",
    "select_bg": "#cce8ff",
    "select_fg": "#1c1c1c",
}
_DARK_THEME = {
    "bg": "#1e1e1e",
    "fg": "#d4d4d4",
    "tx": "#4fc3f7",
    "select_bg": "#264f78",
    "select_fg": "#ffffff",
}


class DebugConsoleTab(ttk.Frame):
    def __init__(self, parent, worker: DigestWorker):
        super().__init__(parent, padding=8)
        self._worker = worker
        self._history = CommandHistory()
        self._font_size = FONT_SIZE_DEFAULT
        self._dark = tk.BooleanVar(value=True)

        row = ttk.Frame(self)
        row.pack(fill=tk.X, pady=(0, 6))
        row.columnconfigure(1, weight=1)

        ttk.Checkbutton(row, text="Dark", variable=self._dark, command=self._apply_theme).grid(
            row=0, column=0, sticky="w", padx=(0, 8)
        )
        self._entry = ttk.Entry(row)
        self._entry.grid(row=0, column=1, sticky="ew", padx=(0, 8))
        self._entry.bind("<Return>", self._on_send)
        self._entry.bind("<Up>", self._on_history_up)
        self._entry.bind("<Down>", self._on_history_down)
        ttk.Button(row, text="Send", command=self._on_send, width=12).grid(row=0, column=2, sticky="e")
        self._history_btn = ttk.Button(row, text="...", command=self._show_history, width=3)
        self._history_btn.grid(row=0, column=3, sticky="ns", padx=(8, 0))

        log_frame = ttk.Frame(self)
        log_frame.pack(fill=tk.BOTH, expand=True)
        self._log = tk.Text(log_frame, wrap=tk.WORD, font=self._log_font(), undo=False)
        scroll = ttk.Scrollbar(log_frame, orient=tk.VERTICAL, command=self._log.yview)
        self._log.configure(yscrollcommand=scroll.set)
        self._log.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scroll.pack(side=tk.RIGHT, fill=tk.Y)
        self._apply_theme()
        self._bind_log_clipboard()
        self._bind_font_shortcuts()

    def _on_send(self, _event=None):
        text = self._entry.get()
        try:
            self._worker.send_debug_text(text)
        except Exception as exc:
            self.append_output(f"[send failed] {exc}\n")
            return
        command = text.rstrip("\r\n")
        self.append_output(f"TX: {command}\n", "tx")
        self._history.record(command)
        self._set_entry("")

    def _set_entry(self, text: str) -> None:
        self._entry.delete(0, tk.END)
        if text:
            self._entry.insert(0, text)

    def _on_history_up(self, _event=None):
        recalled = self._history.recall_older(self._entry.get())
        if recalled is not None:
            self._set_entry(recalled)
        return "break"

    def _on_history_down(self, _event=None):
        recalled = self._history.recall_newer(self._entry.get())
        if recalled is not None:
            self._set_entry(recalled)
        return "break"

    def _show_history(self) -> None:
        menu = tk.Menu(self, tearoff=0)
        commands = self._history.newest_first()
        if not commands:
            menu.add_command(label="No history", state=tk.DISABLED)
        else:
            for command in commands:
                menu.add_command(label=command, command=lambda c=command: self._on_history_selected(c))
        self.update_idletasks()
        x = self._history_btn.winfo_rootx()
        y = self._history_btn.winfo_rooty() + self._history_btn.winfo_height()
        try:
            menu.tk_popup(x, y)
        finally:
            menu.grab_release()

    def _on_history_selected(self, command: str) -> None:
        self._history.reset_recall()
        self._set_entry(command)
        self._entry.icursor(tk.END)
        self._entry.focus_set()

    def _bind_log_clipboard(self) -> None:
        self._log.bind("<Key>", self._on_log_key)
        self._log.bind("<<Paste>>", self._ignore_log_edit)
        self._log.bind("<<Cut>>", self._ignore_log_edit)
        self._log.bind("<<Clear>>", self._ignore_log_edit)
        self._log.bind("<Control-a>", self._select_all_log)
        self._log.bind("<Control-A>", self._select_all_log)
        self._log.bind("<Control-c>", self._copy_log_selection)
        self._log.bind("<Control-C>", self._copy_log_selection)
        self._log.bind("<<Copy>>", self._copy_log_selection)
        self._log.bind("<Button-3>", self._on_log_context_menu)
        for widget in (self, self._log):
            widget.bind("<Control-x>", self._clear_log)
            widget.bind("<Control-X>", self._clear_log)

    def _on_log_key(self, event):
        ctrl = bool(event.state & 0x4)
        if ctrl and event.keysym.lower() in ("c", "a", "x"):
            return
        if ctrl and event.keysym in _FONT_SIZE_KEYS:
            return
        if event.keysym in _LOG_NAV_KEYS:
            return
        return "break"

    def _ignore_log_edit(self, _event=None):
        return "break"

    def _select_all_log(self, _event=None):
        self._log.tag_add(tk.SEL, "1.0", tk.END)
        self._log.mark_set(tk.INSERT, tk.END)
        return "break"

    def _clear_log(self, _event=None):
        self._log.delete("1.0", tk.END)
        return "break"

    def _copy_log_selection(self, _event=None):
        try:
            text = self._log.selection_get()
        except tk.TclError:
            return "break"
        self.clipboard_clear()
        self.clipboard_append(_normalize_log_text(text))
        return "break"

    def _on_log_context_menu(self, event):
        menu = tk.Menu(self, tearoff=0)
        try:
            self._log.selection_get()
            has_sel = True
        except tk.TclError:
            has_sel = False
        menu.add_command(
            label="Copy",
            command=self._copy_log_selection,
            state=tk.NORMAL if has_sel else tk.DISABLED,
        )
        menu.add_command(label="Select All", command=self._select_all_log)
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()
        return "break"

    def _log_font(self) -> tuple[str, int]:
        return (FONT_FAMILY, self._font_size)

    def _bind_font_shortcuts(self) -> None:
        targets = (self, self._log, self._entry)
        for sequence in ("<Control-plus>", "<Control-equal>", "<Control-KP_Add>"):
            for widget in targets:
                widget.bind(sequence, self._increase_font)
        for sequence in ("<Control-minus>", "<Control-KP_Subtract>"):
            for widget in targets:
                widget.bind(sequence, self._decrease_font)

    def _increase_font(self, _event=None):
        self._set_font_size(self._font_size + 1)
        return "break"

    def _decrease_font(self, _event=None):
        self._set_font_size(self._font_size - 1)
        return "break"

    def _set_font_size(self, size: int) -> None:
        self._font_size = max(FONT_SIZE_MIN, min(FONT_SIZE_MAX, size))
        self._log.configure(font=self._log_font())

    def _apply_theme(self) -> None:
        theme = _DARK_THEME if self._dark.get() else _LIGHT_THEME
        self._log.configure(
            background=theme["bg"],
            foreground=theme["fg"],
            insertbackground=theme["fg"],
            selectbackground=theme["select_bg"],
            selectforeground=theme["select_fg"],
        )
        self._log.tag_configure("tx", foreground=theme["tx"])

    def append_output(self, text: str, tag: str | None = None) -> None:
        text = _normalize_log_text(text)
        if not text:
            return
        if tag:
            self._log.insert(tk.END, text, tag)
        else:
            self._log.insert(tk.END, text)
        self._log.see(tk.END)


def _normalize_log_text(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")
