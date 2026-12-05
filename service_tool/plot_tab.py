"""Plot tab: DIGEST CSV → pandas, named graphs, combined shortcuts, matplotlib draw."""
from __future__ import annotations

import json
import os
import tkinter as tk
from dataclasses import asdict, dataclass, field
from tkinter import filedialog, ttk
from typing import Any

import pandas as pd

PLOT_CONFIG_FILENAME = "plot_config.json"
PLOT_CONFIG_DEFAULT_FILENAME = "plot_config_default.json"
MAX_COMBINED = 5
NONE_LABEL = "(none)"
DEFAULT_X = "time_in_ms"


@dataclass
class GraphDef:
    name: str
    y: list[str] = field(default_factory=list)
    secondary: list[str] = field(default_factory=list)
    title: str = ""
    x_label: str = ""
    y_label: str = ""
    secondary_ylabel: str = ""
    y_scale: float = 1.0
    secondary_y_scale: float = 1.0


@dataclass
class ShortcutDef:
    name: str
    x: str
    combined: list[str] = field(default_factory=list)
    x_label: str = ""
    x_scale: float = 1.0


Y_COLORS = ("#1e4fa0", "#c62828", "#6a1b9a", "#00838f", "#ef6c00", "#4527a0")
SECONDARY_COLORS = ("#1a7a3a", "#558b2f", "#00695c", "#9e9d24", "#2e7d32", "#33691e")


def _as_str(value: Any) -> str:
    return str(value).strip() if value is not None else ""


def _as_scale(value: Any) -> float:
    """Coerce a scale factor; empty / invalid / non-finite → 1.0."""
    if value is None:
        return 1.0
    if isinstance(value, str) and not value.strip():
        return 1.0
    try:
        scale = float(value)
    except (TypeError, ValueError):
        return 1.0
    if scale != scale or scale in (float("inf"), float("-inf")):  # NaN / inf
        return 1.0
    return scale


def _as_field_list(value: Any) -> list[str]:
    """Normalize config field values; accept legacy single-string form."""
    if value is None:
        return []
    if isinstance(value, str):
        text = value.strip()
        return [text] if text else []
    if isinstance(value, (list, tuple)):
        out: list[str] = []
        for item in value:
            text = _as_str(item)
            if text and text not in out:
                out.append(text)
        return out
    return []


def _series_as_str(series: pd.Series) -> pd.Series:
    return series.map(lambda v: "" if pd.isna(v) else str(v).strip())


def _is_mostly_numeric(series: pd.Series) -> bool:
    if pd.api.types.is_bool_dtype(series):
        return False
    if pd.api.types.is_numeric_dtype(series):
        return True
    numeric = pd.to_numeric(series, errors="coerce")
    non_empty = _series_as_str(series) != ""
    if not non_empty.any():
        return True
    return bool(numeric[non_empty].notna().mean() >= 0.9)


def _scaled_series(series: pd.Series, scale: float) -> pd.Series:
    numeric = pd.to_numeric(series, errors="coerce")
    return numeric * _as_scale(scale)


def _categorical_codes(series: pd.Series, categories: list[str]) -> pd.Series:
    mapping = {name: index for index, name in enumerate(categories)}
    labels = _series_as_str(series)
    codes = labels.map(mapping)
    return codes.where(labels != "")


def _series_for_plot(
    series: pd.Series, scale: float, *, categories: list[str] | None = None
) -> tuple[pd.Series, list[str] | None]:
    """Return plottable values and optional categorical tick labels."""
    if _is_mostly_numeric(series):
        return _scaled_series(series, scale), None
    labels = _series_as_str(series)
    if categories is None:
        categories = sorted({label for label in labels if label})
    return _categorical_codes(series, categories), list(categories)


def _collect_categories(df: pd.DataFrame, fields: list[str]) -> list[str]:
    names: set[str] = set()
    for field in fields:
        if field not in df.columns or _is_mostly_numeric(df[field]):
            continue
        names.update(label for label in _series_as_str(df[field]) if label)
    return sorted(names)


MAX_CATEGORY_XTICKS = 12
COMPACT_TICK_LABEL_LEN = 16


def _compact_tick_label(text: str, max_len: int = COMPACT_TICK_LABEL_LEN) -> str:
    text = str(text)
    if len(text) <= max_len:
        return text
    return text[: max_len - 1] + "…"


def _apply_category_ticks(ax, categories: list[str]) -> None:
    if not categories:
        return
    ax.set_yticks(range(len(categories)))
    ax.set_yticklabels([_compact_tick_label(name) for name in categories], fontsize=8)


def _category_tick_indexes(count: int, limit: int = MAX_CATEGORY_XTICKS) -> list[int]:
    if count <= 0:
        return []
    if count <= limit:
        return list(range(count))
    step = (count - 1) / (limit - 1)
    return sorted({int(round(i * step)) for i in range(limit)})


def _apply_category_xticks(ax, categories: list[str]) -> None:
    """Place a compact, non-overlapping set of categorical X ticks."""
    if not categories:
        return
    indexes = _category_tick_indexes(len(categories))
    ax.set_xticks(indexes)
    ax.set_xticklabels(
        [_compact_tick_label(categories[i]) for i in indexes],
        rotation=30,
        ha="right",
        fontsize=8,
    )
    ax.tick_params(axis="x", pad=2, length=3)
    ax.margins(x=0.02)


def _make_multi_list(parent, *, height: int = 5) -> tuple[ttk.Frame, tk.Listbox]:
    frame = ttk.Frame(parent)
    listbox = tk.Listbox(frame, selectmode=tk.EXTENDED, exportselection=False, height=height)
    scroll = ttk.Scrollbar(frame, orient=tk.VERTICAL, command=listbox.yview)
    listbox.configure(yscrollcommand=scroll.set)
    listbox.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
    scroll.pack(side=tk.RIGHT, fill=tk.Y)
    return frame, listbox


class PlotTab(ttk.Frame):
    def __init__(self, parent, *, output_dir: str = "", config_path: str | None = None):
        super().__init__(parent, padding=8)
        self._output_dir = output_dir or os.getcwd()
        self._config_path = config_path or os.path.join(self._output_dir, PLOT_CONFIG_FILENAME)
        self._df: pd.DataFrame | None = None
        self._graphs: list[GraphDef] = []
        self._shortcuts: list[ShortcutDef] = []
        self._combined_names: list[str] = []
        self._active_shortcut = ""
        self._suppress_save = False
        self._figure = None
        self._graph_dialog: tk.Toplevel | None = None
        self._graph_list: tk.Listbox | None = None
        self._y_list: tk.Listbox | None = None
        self._secondary_list: tk.Listbox | None = None
        self._status = tk.StringVar(value="")
        self._csv_path = tk.StringVar(value="")
        self._x = tk.StringVar(value="")
        self._graph_name = tk.StringVar(value="")
        self._graph_title = tk.StringVar(value="")
        self._graph_y_label = tk.StringVar(value="")
        self._graph_secondary_ylabel = tk.StringVar(value="")
        self._graph_y_scale = tk.StringVar(value="1")
        self._graph_secondary_y_scale = tk.StringVar(value="1")
        self._combined_x_label = tk.StringVar(value="")
        self._combined_x_scale = tk.StringVar(value="1")
        self._shortcut_name = tk.StringVar(value="")
        self._slot_vars = [tk.StringVar(value=NONE_LABEL) for _ in range(MAX_COMBINED)]

        self._build_ui()
        self._load_config()
        self._refresh_shortcut_list()
        self._apply_combined_to_slots()
        self._refresh_column_combos()
        self._combined_x_label.trace_add("write", self._on_combined_x_changed)
        self._combined_x_scale.trace_add("write", self._on_combined_x_changed)

    # --- UI -----------------------------------------------------------------

    def _build_ui(self) -> None:
        csv_row = ttk.Frame(self)
        csv_row.pack(fill=tk.X, pady=(0, 6))
        csv_row.columnconfigure(1, weight=1)
        ttk.Label(csv_row, text="CSV :").grid(row=0, column=0, sticky="w", padx=(0, 6))
        ttk.Entry(csv_row, textvariable=self._csv_path, state="readonly").grid(
            row=0, column=1, sticky="ew", padx=(0, 4)
        )
        ttk.Button(csv_row, text="...", width=3, command=self._browse_csv).grid(row=0, column=2)

        time_box = ttk.LabelFrame(self, text="Time / graphs", padding=6)
        time_box.pack(fill=tk.X, pady=(0, 6))
        time_box.columnconfigure(1, weight=1)
        ttk.Button(time_box, text="Build a graph", command=self._open_graph_builder, width=14).grid(
            row=0, column=0, columnspan=2, sticky="w"
        )
        ttk.Label(time_box, text="Shortcut:").grid(row=1, column=0, sticky="w", padx=(0, 6), pady=(6, 2))
        sc_row = ttk.Frame(time_box)
        sc_row.grid(row=1, column=1, sticky="ew", pady=(6, 2))
        sc_row.columnconfigure(0, weight=1)
        self._shortcut_combo = ttk.Combobox(sc_row, textvariable=self._shortcut_name, state="readonly")
        self._shortcut_combo.grid(row=0, column=0, sticky="ew")
        self._shortcut_combo.bind("<<ComboboxSelected>>", self._on_shortcut_selected)

        combined = ttk.LabelFrame(self, text="Combined", padding=6)
        combined.pack(fill=tk.X, pady=(0, 6))
        combined.columnconfigure(1, weight=1)
        ttk.Label(combined, text="Name:").grid(row=0, column=0, sticky="w", padx=(0, 6), pady=(0, 4))
        self._shortcut_name_entry = ttk.Entry(combined)
        self._shortcut_name_entry.grid(row=0, column=1, sticky="ew", pady=(0, 4))
        self._slot_combos: list[ttk.Combobox] = []
        for i, var in enumerate(self._slot_vars):
            ttk.Label(combined, text=f"Slot {i + 1}:").grid(
                row=i + 1, column=0, sticky="w", padx=(0, 6), pady=1
            )
            combo = ttk.Combobox(combined, textvariable=var, state="readonly")
            combo.grid(row=i + 1, column=1, sticky="ew", pady=1)
            combo.bind("<<ComboboxSelected>>", self._on_slot_changed)
            self._slot_combos.append(combo)
        row = MAX_COMBINED + 1
        ttk.Label(combined, text="X (shared):").grid(
            row=row, column=0, sticky="w", padx=(0, 6), pady=(6, 1)
        )
        self._x_combo = ttk.Combobox(combined, textvariable=self._x, state="readonly", width=36)
        self._x_combo.grid(row=row, column=1, sticky="ew", pady=(6, 1))
        self._x_combo.bind("<<ComboboxSelected>>", self._on_x_changed)
        ttk.Label(combined, text="X label:").grid(row=row + 1, column=0, sticky="w", padx=(0, 6), pady=1)
        ttk.Entry(combined, textvariable=self._combined_x_label).grid(
            row=row + 1, column=1, sticky="ew", pady=1
        )
        ttk.Label(combined, text="X scale:").grid(row=row + 2, column=0, sticky="w", padx=(0, 6), pady=1)
        ttk.Entry(combined, textvariable=self._combined_x_scale, width=12).grid(
            row=row + 2, column=1, sticky="w", pady=1
        )
        save_row = ttk.Frame(combined)
        save_row.grid(row=row + 3, column=0, columnspan=2, sticky="w", pady=(6, 0))
        ttk.Button(save_row, text="Save / Update", command=self._save_shortcut, width=14).pack(
            side=tk.LEFT, padx=(0, 4)
        )
        ttk.Button(save_row, text="Delete", command=self._delete_shortcut, width=8).pack(side=tk.LEFT)

        plot_row = ttk.Frame(self)
        plot_row.pack(fill=tk.X, pady=(0, 4))
        ttk.Button(plot_row, text="Reload CSV", command=self.reload_csv, width=12).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(plot_row, text="Plot", command=self.plot, width=10).pack(side=tk.LEFT)
        ttk.Label(plot_row, textvariable=self._status).pack(side=tk.LEFT, padx=8)

    def _open_graph_builder(self) -> None:
        if self._graph_dialog is not None and self._graph_dialog.winfo_exists():
            self._graph_dialog.deiconify()
            self._graph_dialog.lift()
            self._graph_dialog.focus_force()
            self._refresh_graph_list()
            self._refresh_field_lists()
            return

        dialog = tk.Toplevel(self)
        dialog.title("Build a graph")
        dialog.transient(self.winfo_toplevel())
        dialog.resizable(True, True)
        dialog.protocol("WM_DELETE_WINDOW", self._close_graph_builder)
        self._graph_dialog = dialog

        body = ttk.Frame(dialog, padding=8)
        body.pack(fill=tk.BOTH, expand=True)
        body.columnconfigure(1, weight=1)

        list_row = ttk.Frame(body)
        list_row.grid(row=0, column=0, columnspan=3, sticky="ew", pady=(0, 4))
        list_row.columnconfigure(0, weight=1)
        self._graph_list = tk.Listbox(list_row, height=6, exportselection=False)
        self._graph_list.grid(row=0, column=0, sticky="ew")
        self._graph_list.bind("<<ListboxSelect>>", self._on_graph_selected)
        scroll = ttk.Scrollbar(list_row, orient=tk.VERTICAL, command=self._graph_list.yview)
        scroll.grid(row=0, column=1, sticky="ns")
        self._graph_list.configure(yscrollcommand=scroll.set)

        ttk.Label(body, text="Name:").grid(row=1, column=0, sticky="nw", padx=(0, 6), pady=2)
        ttk.Entry(body, textvariable=self._graph_name).grid(row=1, column=1, columnspan=2, sticky="ew", pady=2)
        ttk.Label(body, text="Y:").grid(row=2, column=0, sticky="nw", padx=(0, 6), pady=2)
        y_frame, self._y_list = _make_multi_list(body, height=6)
        y_frame.grid(row=2, column=1, columnspan=2, sticky="nsew", pady=2)
        ttk.Label(body, text="Secondary:").grid(row=3, column=0, sticky="nw", padx=(0, 6), pady=2)
        sec_frame, self._secondary_list = _make_multi_list(body, height=6)
        sec_frame.grid(row=3, column=1, columnspan=2, sticky="nsew", pady=2)
        body.rowconfigure(2, weight=1)
        body.rowconfigure(3, weight=1)
        ttk.Label(body, text="Ctrl/Shift-click to select multiple fields; Secondary optional.").grid(
            row=4, column=1, columnspan=2, sticky="w", pady=(0, 2)
        )
        ttk.Label(body, text="Title:").grid(row=5, column=0, sticky="w", padx=(0, 6), pady=2)
        ttk.Entry(body, textvariable=self._graph_title).grid(row=5, column=1, columnspan=2, sticky="ew", pady=2)
        ttk.Label(body, text="Y label:").grid(row=6, column=0, sticky="w", padx=(0, 6), pady=2)
        ttk.Entry(body, textvariable=self._graph_y_label).grid(row=6, column=1, columnspan=2, sticky="ew", pady=2)
        ttk.Label(body, text="Secondary Y label:").grid(row=7, column=0, sticky="w", padx=(0, 6), pady=2)
        ttk.Entry(body, textvariable=self._graph_secondary_ylabel).grid(
            row=7, column=1, columnspan=2, sticky="ew", pady=2
        )
        ttk.Label(body, text="Y scale:").grid(row=8, column=0, sticky="w", padx=(0, 6), pady=2)
        ttk.Entry(body, textvariable=self._graph_y_scale, width=12).grid(row=8, column=1, sticky="w", pady=2)
        ttk.Label(body, text="Secondary Y scale:").grid(row=9, column=0, sticky="w", padx=(0, 6), pady=2)
        ttk.Entry(body, textvariable=self._graph_secondary_y_scale, width=12).grid(
            row=9, column=1, sticky="w", pady=2
        )
        btns = ttk.Frame(body)
        btns.grid(row=10, column=0, columnspan=3, sticky="e", pady=(4, 0))
        ttk.Button(btns, text="Add / Update", command=self._save_graph, width=14).pack(side=tk.LEFT, padx=2)
        ttk.Button(btns, text="Delete", command=self._delete_graph, width=8).pack(side=tk.LEFT, padx=2)
        ttk.Button(btns, text="Close", command=self._close_graph_builder, width=8).pack(side=tk.LEFT, padx=2)

        self._refresh_graph_list()
        self._refresh_field_lists()
        dialog.update_idletasks()
        dialog.minsize(dialog.winfo_reqwidth(), dialog.winfo_reqheight())

    def _close_graph_builder(self) -> None:
        dialog = self._graph_dialog
        self._graph_dialog = None
        self._graph_list = None
        self._y_list = None
        self._secondary_list = None
        if dialog is not None:
            try:
                dialog.destroy()
            except tk.TclError:
                pass
        self._refresh_slot_values()

    def _graph_builder_open(self) -> bool:
        return (
            self._graph_dialog is not None
            and self._graph_dialog.winfo_exists()
            and self._graph_list is not None
            and self._y_list is not None
            and self._secondary_list is not None
        )

    # --- CSV ----------------------------------------------------------------

    def set_csv_path(self, path: str) -> None:
        path = _as_str(path)
        self._csv_path.set(path)
        if path:
            self._load_dataframe(path)

    def reload_csv(self) -> None:
        path = _as_str(self._csv_path.get())
        if not path:
            self._status.set("No CSV path selected.")
            return
        self._load_dataframe(path)

    def _browse_csv(self) -> None:
        path = filedialog.askopenfilename(
            parent=self,
            title="Select DIGEST CSV",
            initialdir=self._output_dir,
            filetypes=[("CSV files", "*.csv"), ("All files", "*.*")],
        )
        if path:
            self.set_csv_path(path)

    def _load_dataframe(self, path: str) -> None:
        try:
            df = pd.read_csv(path)
        except Exception as exc:
            self._status.set(f"CSV load failed: {exc}")
            return
        self._df = df
        self._status.set(f"Loaded {len(df)} rows, {len(df.columns)} columns.")
        self._ensure_x_default()
        self._refresh_column_combos()
        self._prune_invalid_fields()
        self._refresh_slot_values()

    def _columns(self) -> list[str]:
        if self._df is None:
            return []
        return [str(c) for c in self._df.columns]

    def _y_columns(self) -> list[str]:
        x = _as_str(self._x.get())
        return [c for c in self._columns() if c != x]

    def _refresh_column_combos(self) -> None:
        self._x_combo["values"] = self._columns()
        self._refresh_field_lists()

    def _refresh_field_lists(self) -> None:
        if not self._graph_builder_open():
            return
        y_cols = self._y_columns()
        selected_y = self._selected_fields(self._y_list)
        selected_sec = self._selected_fields(self._secondary_list)
        self._fill_field_list(self._y_list, y_cols, selected_y)
        self._fill_field_list(self._secondary_list, y_cols, selected_sec)

    @staticmethod
    def _fill_field_list(listbox: tk.Listbox, values: list[str], selected: list[str]) -> None:
        listbox.delete(0, tk.END)
        for value in values:
            listbox.insert(tk.END, value)
        valid = set(values)
        for value in selected:
            if value in valid:
                listbox.selection_set(values.index(value))

    @staticmethod
    def _selected_fields(listbox: tk.Listbox) -> list[str]:
        return [listbox.get(i) for i in listbox.curselection()]

    def _ensure_x_default(self) -> None:
        cols = self._columns()
        if not cols:
            self._x.set("")
            return
        current = _as_str(self._x.get())
        if current in cols:
            return
        if DEFAULT_X in cols:
            self._x.set(DEFAULT_X)
        else:
            self._x.set(cols[0])

    def _on_x_changed(self, _event=None) -> None:
        self._refresh_column_combos()
        self._prune_invalid_fields()
        self._persist()

    def _prune_invalid_fields(self) -> None:
        cols = set(self._y_columns())
        for graph in self._graphs:
            graph.y = [f for f in graph.y if f in cols]
            graph.secondary = [f for f in graph.secondary if f in cols]
        self._persist()

    # --- Graph library ------------------------------------------------------

    def _graph_by_name(self, name: str) -> GraphDef | None:
        name = _as_str(name)
        for graph in self._graphs:
            if graph.name == name:
                return graph
        return None

    def _refresh_graph_list(self) -> None:
        if self._graph_builder_open():
            self._graph_list.delete(0, tk.END)
            for graph in self._graphs:
                self._graph_list.insert(tk.END, graph.name)
        self._refresh_slot_values()

    def _on_graph_selected(self, _event=None) -> None:
        if not self._graph_builder_open():
            return
        selection = self._graph_list.curselection()
        if not selection:
            return
        name = self._graph_list.get(selection[0])
        graph = self._graph_by_name(name)
        if graph is None:
            return
        self._graph_name.set(graph.name)
        self._graph_title.set(graph.title)
        self._graph_y_label.set(graph.y_label)
        self._graph_secondary_ylabel.set(graph.secondary_ylabel)
        self._graph_y_scale.set(str(graph.y_scale))
        self._graph_secondary_y_scale.set(str(graph.secondary_y_scale))
        y_cols = self._y_columns()
        self._fill_field_list(self._y_list, y_cols, graph.y)
        self._fill_field_list(self._secondary_list, y_cols, graph.secondary)

    def _save_graph(self) -> None:
        if not self._graph_builder_open():
            self._status.set("Open Build a graph to edit graphs.")
            return
        name = _as_str(self._graph_name.get())
        y = self._selected_fields(self._y_list)
        secondary = self._selected_fields(self._secondary_list)
        if not name:
            self._status.set("Graph name is required.")
            return
        if not y:
            self._status.set("Select at least one Y field.")
            return
        title = _as_str(self._graph_title.get())
        y_label = _as_str(self._graph_y_label.get())
        secondary_ylabel = _as_str(self._graph_secondary_ylabel.get())
        y_scale = _as_scale(self._graph_y_scale.get())
        secondary_y_scale = _as_scale(self._graph_secondary_y_scale.get())
        self._graph_y_scale.set(str(y_scale))
        self._graph_secondary_y_scale.set(str(secondary_y_scale))
        existing = self._graph_by_name(name)
        if existing is not None:
            existing.y = y
            existing.secondary = secondary
            existing.title = title
            existing.y_label = y_label
            existing.secondary_ylabel = secondary_ylabel
            existing.y_scale = y_scale
            existing.secondary_y_scale = secondary_y_scale
        else:
            self._graphs.append(
                GraphDef(
                    name=name,
                    y=y,
                    secondary=secondary,
                    title=title,
                    y_label=y_label,
                    secondary_ylabel=secondary_ylabel,
                    y_scale=y_scale,
                    secondary_y_scale=secondary_y_scale,
                )
            )
        self._refresh_graph_list()
        self._persist()
        self._status.set(f"Saved graph '{name}'.")

    def _delete_graph(self) -> None:
        if not self._graph_builder_open():
            return
        name = _as_str(self._graph_name.get())
        if not name:
            selection = self._graph_list.curselection()
            if selection:
                name = self._graph_list.get(selection[0])
        if not name:
            return
        self._graphs = [g for g in self._graphs if g.name != name]
        self._combined_names = [n for n in self._combined_names if n != name]
        for shortcut in self._shortcuts:
            shortcut.combined = [n for n in shortcut.combined if n != name]
        self._apply_combined_to_slots()
        self._refresh_graph_list()
        self._persist()
        self._status.set(f"Deleted graph '{name}'.")

    # --- Combined slots -----------------------------------------------------

    def _graph_names(self) -> list[str]:
        return [g.name for g in self._graphs]

    def _refresh_slot_values(self) -> None:
        names = [NONE_LABEL] + self._graph_names()
        for combo in self._slot_combos:
            combo["values"] = names
        for var in self._slot_vars:
            if _as_str(var.get()) not in names:
                var.set(NONE_LABEL)

    def _slots_to_combined(self) -> list[str]:
        seen: set[str] = set()
        out: list[str] = []
        for var in self._slot_vars:
            name = _as_str(var.get())
            if not name or name == NONE_LABEL:
                continue
            if name in seen:
                continue
            if name not in self._graph_names():
                continue
            seen.add(name)
            out.append(name)
            if len(out) >= MAX_COMBINED:
                break
        return out

    def _apply_combined_to_slots(self) -> None:
        self._suppress_save = True
        try:
            names = list(self._combined_names)[:MAX_COMBINED]
            for i, var in enumerate(self._slot_vars):
                var.set(names[i] if i < len(names) else NONE_LABEL)
            self._refresh_slot_values()
        finally:
            self._suppress_save = False

    def _on_slot_changed(self, _event=None) -> None:
        if self._suppress_save:
            return
        self._combined_names = self._slots_to_combined()
        self._persist()

    def _on_combined_x_changed(self, *_args) -> None:
        if self._suppress_save:
            return
        self._persist()

    def _combined_x_label_value(self) -> str:
        return _as_str(self._combined_x_label.get())

    def _combined_x_scale_value(self) -> float:
        return _as_scale(self._combined_x_scale.get())

    # --- Shortcuts ----------------------------------------------------------

    def _shortcut_by_name(self, name: str) -> ShortcutDef | None:
        name = _as_str(name)
        for item in self._shortcuts:
            if item.name == name:
                return item
        return None

    def _on_shortcut_selected(self, _event=None) -> None:
        self._load_shortcut()

    def _refresh_shortcut_list(self) -> None:
        names = [s.name for s in self._shortcuts]
        self._shortcut_combo["values"] = names
        if self._active_shortcut in names:
            self._shortcut_name.set(self._active_shortcut)
            self._shortcut_name_entry.delete(0, tk.END)
            self._shortcut_name_entry.insert(0, self._active_shortcut)
        elif names and not _as_str(self._shortcut_name.get()):
            self._shortcut_name.set(names[0])

    def _save_shortcut(self) -> None:
        name = _as_str(self._shortcut_name_entry.get()) or _as_str(self._shortcut_name.get())
        if not name:
            self._status.set("Shortcut name is required.")
            return
        combined = self._slots_to_combined()
        if not combined:
            self._status.set("Combined slots are empty.")
            return
        x = _as_str(self._x.get())
        x_label = self._combined_x_label_value()
        x_scale = self._combined_x_scale_value()
        self._combined_x_scale.set(str(x_scale))
        existing = self._shortcut_by_name(name)
        if existing is not None:
            existing.x = x
            existing.combined = combined
            existing.x_label = x_label
            existing.x_scale = x_scale
        else:
            self._shortcuts.append(
                ShortcutDef(name=name, x=x, combined=combined, x_label=x_label, x_scale=x_scale)
            )
        self._active_shortcut = name
        self._combined_names = combined
        self._refresh_shortcut_list()
        self._persist()
        self._status.set(f"Saved shortcut '{name}'.")

    def _load_shortcut(self) -> None:
        name = _as_str(self._shortcut_name.get()) or _as_str(self._shortcut_name_entry.get())
        shortcut = self._shortcut_by_name(name)
        if shortcut is None:
            self._status.set("Shortcut not found.")
            return
        missing = [n for n in shortcut.combined if n not in self._graph_names()]
        kept = [n for n in shortcut.combined if n in self._graph_names()]
        self._combined_names = kept[:MAX_COMBINED]
        self._suppress_save = True
        try:
            if shortcut.x and (self._df is None or shortcut.x in self._columns()):
                self._x.set(shortcut.x)
            elif self._df is not None:
                self._ensure_x_default()
            self._combined_x_label.set(shortcut.x_label)
            self._combined_x_scale.set(str(_as_scale(shortcut.x_scale)))
        finally:
            self._suppress_save = False
        self._active_shortcut = shortcut.name
        self._shortcut_name_entry.delete(0, tk.END)
        self._shortcut_name_entry.insert(0, shortcut.name)
        self._apply_combined_to_slots()
        self._refresh_column_combos()
        self._persist()
        if missing:
            self._status.set(f"Loaded '{shortcut.name}'; skipped missing: {', '.join(missing)}")
        else:
            self._status.set(f"Loaded shortcut '{shortcut.name}'.")

    def _delete_shortcut(self) -> None:
        name = _as_str(self._shortcut_name.get()) or _as_str(self._shortcut_name_entry.get())
        if not name:
            return
        self._shortcuts = [s for s in self._shortcuts if s.name != name]
        if self._active_shortcut == name:
            self._active_shortcut = ""
        self._refresh_shortcut_list()
        self._persist()
        self._status.set(f"Deleted shortcut '{name}'.")

    # --- Config persistence -------------------------------------------------

    def _load_config(self) -> None:
        self._suppress_save = True
        try:
            try:
                with open(self._config_path, encoding="utf-8") as handle:
                    data = json.load(handle)
            except (OSError, json.JSONDecodeError):
                return
            if not isinstance(data, dict):
                return
            self._x.set(_as_str(data.get("x")))
            self._combined_x_label.set(_as_str(data.get("x_label")))
            self._combined_x_scale.set(str(_as_scale(data.get("x_scale", 1.0))))
            graphs = []
            for item in data.get("graphs") or []:
                if not isinstance(item, dict):
                    continue
                name = _as_str(item.get("name"))
                y = _as_field_list(item.get("y"))
                if not name or not y:
                    continue
                secondary_y_scale = item.get("secondary_y_scale", item.get("secondary_scale", 1.0))
                graphs.append(
                    GraphDef(
                        name=name,
                        y=y,
                        secondary=_as_field_list(item.get("secondary")),
                        title=_as_str(item.get("title")),
                        x_label=_as_str(item.get("x_label")),
                        y_label=_as_str(item.get("y_label")),
                        secondary_ylabel=_as_str(item.get("secondary_ylabel")),
                        y_scale=_as_scale(item.get("y_scale", 1.0)),
                        secondary_y_scale=_as_scale(secondary_y_scale),
                    )
                )
            self._graphs = graphs
            combined = []
            for name in data.get("combined") or []:
                name = _as_str(name)
                if name:
                    combined.append(name)
            self._combined_names = combined[:MAX_COMBINED]
            shortcuts = []
            for item in data.get("shortcuts") or []:
                if not isinstance(item, dict):
                    continue
                name = _as_str(item.get("name"))
                if not name:
                    continue
                names = [_as_str(n) for n in (item.get("combined") or []) if _as_str(n)]
                shortcuts.append(
                    ShortcutDef(
                        name=name,
                        x=_as_str(item.get("x")),
                        combined=names[:MAX_COMBINED],
                        x_label=_as_str(item.get("x_label")),
                        x_scale=_as_scale(item.get("x_scale", 1.0)),
                    )
                )
            self._shortcuts = shortcuts
            self._active_shortcut = _as_str(data.get("active_shortcut"))
        finally:
            self._suppress_save = False

    def _persist(self) -> None:
        if self._suppress_save:
            return
        payload = {
            "x": _as_str(self._x.get()),
            "x_label": self._combined_x_label_value(),
            "x_scale": self._combined_x_scale_value(),
            "graphs": [asdict(g) for g in self._graphs],
            "combined": self._slots_to_combined() or list(self._combined_names)[:MAX_COMBINED],
            "shortcuts": [asdict(s) for s in self._shortcuts],
            "active_shortcut": self._active_shortcut,
        }
        parent = os.path.dirname(self._config_path)
        try:
            if parent:
                os.makedirs(parent, exist_ok=True)
            with open(self._config_path, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, indent=2)
                handle.write("\n")
        except OSError:
            return

    def plot_config(self) -> dict[str, Any]:
        return {
            "x": _as_str(self._x.get()),
            "x_label": self._combined_x_label_value(),
            "x_scale": self._combined_x_scale_value(),
            "graphs": [asdict(g) for g in self._graphs],
            "combined": self._slots_to_combined(),
            "shortcuts": [asdict(s) for s in self._shortcuts],
            "active_shortcut": self._active_shortcut,
        }

    @property
    def dataframe(self) -> pd.DataFrame | None:
        return self._df

    # --- Draw ---------------------------------------------------------------

    def plot(self) -> None:
        if self._df is None or self._df.empty:
            path = _as_str(self._csv_path.get())
            if not path:
                self._status.set("Load a CSV before plotting.")
                return
            self._load_dataframe(path)
            if self._df is None or self._df.empty:
                if self._df is not None and self._df.empty:
                    self._status.set("CSV has no rows to plot.")
                return
        x = _as_str(self._x.get())
        if not x or x not in self._df.columns:
            self._status.set("Select a valid shared X column.")
            return
        combined = self._slots_to_combined()
        panels: list[tuple[GraphDef, list[str], list[str]]] = []
        for name in combined:
            graph = self._graph_by_name(name)
            if graph is None:
                continue
            y_fields = [f for f in graph.y if f in self._df.columns]
            sec_fields = [f for f in graph.secondary if f in self._df.columns]
            if not y_fields:
                continue
            panels.append((graph, y_fields, sec_fields))
        if not panels:
            self._status.set("No valid combined graphs to plot.")
            return

        import matplotlib.pyplot as plt

        if self._figure is not None:
            plt.close(self._figure)
            self._figure = None

        fig, axes = plt.subplots(
            len(panels), 1, sharex=True, squeeze=False, figsize=(8, 2.4 * len(panels)), dpi=100
        )
        df = self._df
        x_scale = self._combined_x_scale_value()
        x_categories = None if _is_mostly_numeric(df[x]) else _collect_categories(df, [x])
        x_values, _ = _series_for_plot(df[x], x_scale, categories=x_categories)
        for ax, (graph, y_fields, sec_fields) in zip((axes[i][0] for i in range(len(panels))), panels):
            y_scale = _as_scale(graph.y_scale)
            secondary_y_scale = _as_scale(graph.secondary_y_scale)
            y_categories = _collect_categories(df, y_fields)
            y_all_categorical = bool(y_categories) and all(
                not _is_mostly_numeric(df[field]) for field in y_fields
            )
            for i, field_name in enumerate(y_fields):
                y_values, _ = _series_for_plot(
                    df[field_name], y_scale, categories=y_categories or None
                )
                ax.plot(
                    x_values,
                    y_values,
                    label=field_name,
                    color=Y_COLORS[i % len(Y_COLORS)],
                    drawstyle="steps-post" if y_all_categorical else "default",
                )
            auto_y = ", ".join(y_fields) if len(y_fields) <= 2 else "Y"
            ax.set_ylabel(graph.y_label or auto_y)
            ax.set_title(graph.title or graph.name)
            ax.legend(loc="upper left", fontsize=8)
            if y_all_categorical:
                _apply_category_ticks(ax, y_categories)
            if sec_fields:
                ax2 = ax.twinx()
                sec_categories = _collect_categories(df, sec_fields)
                sec_all_categorical = bool(sec_categories) and all(
                    not _is_mostly_numeric(df[field]) for field in sec_fields
                )
                for i, field_name in enumerate(sec_fields):
                    sec_values, _ = _series_for_plot(
                        df[field_name], secondary_y_scale, categories=sec_categories or None
                    )
                    ax2.plot(
                        x_values,
                        sec_values,
                        label=field_name,
                        color=SECONDARY_COLORS[i % len(SECONDARY_COLORS)],
                        drawstyle="steps-post" if sec_all_categorical else "default",
                    )
                auto_sec = ", ".join(sec_fields) if len(sec_fields) <= 2 else "Secondary"
                ax2.set_ylabel(graph.secondary_ylabel or auto_sec)
                ax2.legend(loc="upper right", fontsize=8)
                if sec_all_categorical:
                    _apply_category_ticks(ax2, sec_categories)
            ax.grid(True, alpha=0.3)
        bottom = panels[-1][0]
        bottom_ax = axes[-1][0]
        bottom_ax.set_xlabel(self._combined_x_label_value() or bottom.x_label or x)
        if x_categories:
            _apply_category_xticks(bottom_ax, x_categories)
        else:
            from matplotlib.ticker import MaxNLocator

            # Keep shared numeric X readable under categorical panels.
            bottom_ax.xaxis.set_major_locator(MaxNLocator(nbins=8, prune="both"))
        fig.tight_layout()
        self._figure = fig
        # Non-blocking so the Service Tool Tk loop stays responsive.
        plt.show(block=False)
        self._status.set(f"Plotted {len(panels)} panel(s).")
