import json
import sys
import tempfile
import tkinter as tk
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pandas as pd

from service_tool.plot_tab import (
    DEFAULT_X,
    PlotTab,
    _as_scale,
    _category_tick_indexes,
    _compact_tick_label,
    _scaled_series,
    _series_for_plot,
)
from service_tool_test_support import clear_tk_traces, collect_tk_objects


def _write_csv(path: Path, columns: list[str], rows: list[list]) -> None:
    path.write_text(
        ",".join(columns) + "\n" + "\n".join(",".join(str(v) for v in row) for row in rows) + "\n",
        encoding="utf-8",
    )


def _select_fields(listbox: tk.Listbox, names: list[str]) -> None:
    listbox.selection_clear(0, tk.END)
    values = list(listbox.get(0, tk.END))
    for name in names:
        listbox.selection_set(values.index(name))


class PlotTabTest(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk display unavailable: {exc}")
        self.root.withdraw()
        self._tmpdir = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmpdir.name)
        self.config_path = self.dir / "plot_config.json"
        self.csv_path = self.dir / "digest-live.csv"
        _write_csv(
            self.csv_path,
            [DEFAULT_X, "flush_pressure_kpa", "flush_volume_x10", "contrast_pressure_kpa"],
            [[0, 10, 100, 20], [100, 11, 101, 21], [200, 12, 102, 22]],
        )
        self.tab = PlotTab(self.root, output_dir=str(self.dir), config_path=str(self.config_path))

    def tearDown(self):
        if getattr(self, "tab", None) is not None:
            self.tab._close_graph_builder()
        clear_tk_traces(self.root)
        self.root.destroy()
        self._tmpdir.cleanup()
        collect_tk_objects()

    def _open_builder(self):
        self.tab._open_graph_builder()
        self.assertTrue(self.tab._graph_builder_open())

    def test_load_csv_defaults_x_to_time_in_ms(self):
        self.tab.set_csv_path(str(self.csv_path))
        self.assertEqual(self.tab._x.get(), DEFAULT_X)
        self.assertIsNotNone(self.tab.dataframe)
        self.assertEqual(len(self.tab.dataframe), 3)
        self._open_builder()
        y_cols = list(self.tab._y_list.get(0, tk.END))
        self.assertNotIn(DEFAULT_X, y_cols)
        self.assertIn("flush_pressure_kpa", y_cols)

    def test_reload_picks_up_new_columns(self):
        self.tab.set_csv_path(str(self.csv_path))
        self._open_builder()
        _write_csv(
            self.csv_path,
            [DEFAULT_X, "flush_pressure_kpa", "new_signal"],
            [[0, 1, 9], [1, 2, 8]],
        )
        self.tab.reload_csv()
        self.assertIn("new_signal", list(self.tab._y_list.get(0, tk.END)))
        self.assertEqual(len(self.tab.dataframe), 2)

    def test_named_graph_and_shortcut_persist(self):
        self.tab.set_csv_path(str(self.csv_path))
        self._open_builder()
        self.tab._graph_name.set("Flush pressure")
        _select_fields(self.tab._y_list, ["flush_pressure_kpa", "flush_volume_x10"])
        _select_fields(self.tab._secondary_list, ["contrast_pressure_kpa"])
        self.tab._save_graph()
        self.tab._graph_name.set("Contrast pressure")
        _select_fields(self.tab._y_list, ["contrast_pressure_kpa"])
        self.tab._secondary_list.selection_clear(0, tk.END)
        self.tab._save_graph()
        self.tab._slot_vars[0].set("Flush pressure")
        self.tab._slot_vars[1].set("Contrast pressure")
        self.tab._on_slot_changed()
        self.tab._shortcut_name_entry.insert(0, "Pressures")
        self.tab._save_shortcut()

        data = json.loads(self.config_path.read_text(encoding="utf-8"))
        self.assertEqual(data["x"], DEFAULT_X)
        self.assertEqual(len(data["graphs"]), 2)
        self.assertEqual(data["graphs"][0]["y"], ["flush_pressure_kpa", "flush_volume_x10"])
        self.assertEqual(data["graphs"][0]["secondary"], ["contrast_pressure_kpa"])
        self.assertEqual(data["graphs"][1]["y"], ["contrast_pressure_kpa"])
        self.assertEqual(data["graphs"][1]["secondary"], [])
        self.assertEqual(data["combined"], ["Flush pressure", "Contrast pressure"])
        self.assertEqual(data["shortcuts"][0]["name"], "Pressures")

        clear_tk_traces(self.root)
        self.root.destroy()
        collect_tk_objects()
        self.root = tk.Tk()
        self.root.withdraw()
        restored = PlotTab(self.root, output_dir=str(self.dir), config_path=str(self.config_path))
        self.tab = restored
        restored.set_csv_path(str(self.csv_path))
        cfg = restored.plot_config()
        self.assertEqual(cfg["graphs"][0]["y"], ["flush_pressure_kpa", "flush_volume_x10"])
        self.assertEqual(cfg["graphs"][0]["secondary"], ["contrast_pressure_kpa"])
        self.assertEqual(cfg["graphs"][1]["secondary"], [])

    def test_load_shortcut_skips_missing_graphs(self):
        self.tab.set_csv_path(str(self.csv_path))
        self._open_builder()
        self.tab._graph_name.set("Flush pressure")
        _select_fields(self.tab._y_list, ["flush_pressure_kpa"])
        self.tab._save_graph()
        self.tab._shortcuts = []
        from service_tool.plot_tab import ShortcutDef

        self.tab._shortcuts.append(
            ShortcutDef(name="Pressures", x=DEFAULT_X, combined=["Flush pressure", "Gone"])
        )
        self.tab._refresh_shortcut_list()
        self.tab._shortcut_name.set("Pressures")
        self.tab._load_shortcut()
        self.assertEqual(self.tab._slots_to_combined(), ["Flush pressure"])
        self.assertIn("skipped missing", self.tab._status.get())

    def test_shortcut_dropdown_loads_combined(self):
        self.tab.set_csv_path(str(self.csv_path))
        self._open_builder()
        self.tab._graph_name.set("Flush pressure")
        _select_fields(self.tab._y_list, ["flush_pressure_kpa"])
        self.tab._save_graph()
        self.tab._graph_name.set("Contrast pressure")
        _select_fields(self.tab._y_list, ["contrast_pressure_kpa"])
        self.tab._save_graph()
        from service_tool.plot_tab import ShortcutDef

        self.tab._shortcuts = [
            ShortcutDef(
                name="Pressures",
                x=DEFAULT_X,
                combined=["Flush pressure", "Contrast pressure"],
                x_label="Time (s)",
                x_scale=0.001,
            )
        ]
        self.tab._refresh_shortcut_list()
        self.tab._shortcut_name.set("Pressures")
        self.tab._on_shortcut_selected()
        self.assertEqual(
            self.tab._slots_to_combined(), ["Flush pressure", "Contrast pressure"]
        )
        self.assertEqual(self.tab._combined_x_label.get(), "Time (s)")
        self.assertEqual(self.tab._combined_x_scale_value(), 0.001)
        self.assertEqual(self.tab._shortcut_name_entry.get(), "Pressures")

    def test_secondary_empty_list_in_plot_config(self):
        self.tab.set_csv_path(str(self.csv_path))
        self._open_builder()
        self.tab._graph_name.set("Only Y")
        _select_fields(self.tab._y_list, ["flush_pressure_kpa"])
        self.tab._secondary_list.selection_clear(0, tk.END)
        self.tab._save_graph()
        self.tab._slot_vars[0].set("Only Y")
        self.tab._on_slot_changed()
        cfg = self.tab.plot_config()
        self.assertEqual(cfg["graphs"][0]["y"], ["flush_pressure_kpa"])
        self.assertEqual(cfg["graphs"][0]["secondary"], [])

    def test_legacy_string_fields_load(self):
        self.config_path.write_text(
            json.dumps(
                {
                    "x": DEFAULT_X,
                    "graphs": [
                        {"name": "Legacy", "y": "flush_pressure_kpa", "secondary": "flush_volume_x10"}
                    ],
                    "combined": ["Legacy"],
                    "shortcuts": [],
                }
            ),
            encoding="utf-8",
        )
        clear_tk_traces(self.root)
        self.root.destroy()
        collect_tk_objects()
        self.root = tk.Tk()
        self.root.withdraw()
        self.tab = PlotTab(self.root, output_dir=str(self.dir), config_path=str(self.config_path))
        cfg = self.tab.plot_config()
        self.assertEqual(cfg["graphs"][0]["y"], ["flush_pressure_kpa"])
        self.assertEqual(cfg["graphs"][0]["secondary"], ["flush_volume_x10"])

    def test_plot_builds_figure(self):
        self.tab.set_csv_path(str(self.csv_path))
        self._open_builder()
        self.tab._graph_name.set("Flush pressure")
        _select_fields(self.tab._y_list, ["flush_pressure_kpa", "flush_volume_x10"])
        _select_fields(self.tab._secondary_list, ["contrast_pressure_kpa"])
        self.tab._save_graph()
        self.tab._slot_vars[0].set("Flush pressure")
        self.tab._on_slot_changed()
        with patch("matplotlib.pyplot.show") as show:
            self.tab.plot()
            show.assert_called_once_with(block=False)
        self.assertIsNotNone(self.tab._figure)
        self.assertIn("Plotted 1", self.tab._status.get())

    def test_plot_categorical_y(self):
        path = self.dir / "categorical.csv"
        _write_csv(
            path,
            ["time_in_ms", "state"],
            [[0, "IDLE"], [10, "RUN"], [20, "IDLE"]],
        )
        self.tab.set_csv_path(str(path))
        self._open_builder()
        self.tab._graph_name.set("State")
        _select_fields(self.tab._y_list, ["state"])
        self.tab._graph_y_scale.set("50")
        self.tab._save_graph()
        self.tab._slot_vars[0].set("State")
        self.tab._on_slot_changed()
        with patch("matplotlib.pyplot.show") as show:
            self.tab.plot()
            show.assert_called_once_with(block=False)
        self.assertIsNotNone(self.tab._figure)
        ax = self.tab._figure.axes[0]
        ydata = ax.lines[0].get_ydata()
        self.assertEqual(list(ydata), [0.0, 1.0, 0.0])
        self.assertEqual([t.get_text() for t in ax.get_yticklabels()], ["IDLE", "RUN"])

    def test_plot_loads_csv_when_dataframe_missing(self):
        self.tab._csv_path.set(str(self.csv_path))
        self.tab._df = None
        self._open_builder()
        self.tab._graph_name.set("Flush pressure")
        # Builder field lists need columns; load once for graph setup then clear again.
        self.tab._load_dataframe(str(self.csv_path))
        _select_fields(self.tab._y_list, ["flush_pressure_kpa"])
        self.tab._save_graph()
        self.tab._slot_vars[0].set("Flush pressure")
        self.tab._on_slot_changed()
        self.tab._df = None
        with patch("matplotlib.pyplot.show") as show:
            self.tab.plot()
            show.assert_called_once_with(block=False)
        self.assertIsNotNone(self.tab._df)
        self.assertFalse(self.tab._df.empty)
        self.assertIsNotNone(self.tab._figure)
        self.assertIn("Plotted 1", self.tab._status.get())

    def test_labels_and_scales_persist(self):
        self.tab.set_csv_path(str(self.csv_path))
        self._open_builder()
        self.tab._graph_name.set("Scaled")
        _select_fields(self.tab._y_list, ["flush_pressure_kpa"])
        _select_fields(self.tab._secondary_list, ["flush_volume_x10"])
        self.tab._graph_title.set("Flush panel")
        self.tab._graph_y_label.set("Pressure")
        self.tab._graph_secondary_ylabel.set("Volume")
        self.tab._graph_y_scale.set("0.1")
        self.tab._graph_secondary_y_scale.set("2")
        self.tab._save_graph()
        self.tab._combined_x_label.set("Combined time")
        self.tab._combined_x_scale.set("0.001")

        data = json.loads(self.config_path.read_text(encoding="utf-8"))
        graph = data["graphs"][0]
        self.assertEqual(graph["title"], "Flush panel")
        self.assertEqual(graph["y_label"], "Pressure")
        self.assertEqual(graph["secondary_ylabel"], "Volume")
        self.assertEqual(graph["y_scale"], 0.1)
        self.assertEqual(graph["secondary_y_scale"], 2.0)
        self.assertNotIn("secondary_scale", graph)
        self.assertEqual(data["x_label"], "Combined time")
        self.assertEqual(data["x_scale"], 0.001)

        clear_tk_traces(self.root)
        self.root.destroy()
        collect_tk_objects()
        self.root = tk.Tk()
        self.root.withdraw()
        restored = PlotTab(self.root, output_dir=str(self.dir), config_path=str(self.config_path))
        self.tab = restored
        cfg = restored.plot_config()
        self.assertEqual(cfg["graphs"][0]["title"], "Flush panel")
        self.assertEqual(cfg["graphs"][0]["y_scale"], 0.1)
        self.assertEqual(cfg["graphs"][0]["secondary_y_scale"], 2.0)
        self.assertEqual(cfg["x_label"], "Combined time")
        self.assertEqual(cfg["x_scale"], 0.001)

    def test_legacy_secondary_scale_alias_and_invalid_scale(self):
        self.config_path.write_text(
            json.dumps(
                {
                    "x": DEFAULT_X,
                    "graphs": [
                        {
                            "name": "LegacyScale",
                            "y": ["flush_pressure_kpa"],
                            "secondary": [],
                            "secondary_scale": 3,
                            "y_scale": "bad",
                        }
                    ],
                    "combined": [],
                    "shortcuts": [],
                }
            ),
            encoding="utf-8",
        )
        clear_tk_traces(self.root)
        self.root.destroy()
        collect_tk_objects()
        self.root = tk.Tk()
        self.root.withdraw()
        self.tab = PlotTab(self.root, output_dir=str(self.dir), config_path=str(self.config_path))
        graph = self.tab.plot_config()["graphs"][0]
        self.assertEqual(graph["y_scale"], 1.0)
        self.assertEqual(graph["secondary_y_scale"], 3.0)


class ScaleHelperTest(unittest.TestCase):
    def test_as_scale_defaults(self):
        self.assertEqual(_as_scale(None), 1.0)
        self.assertEqual(_as_scale(""), 1.0)
        self.assertEqual(_as_scale("x"), 1.0)
        self.assertEqual(_as_scale(float("nan")), 1.0)
        self.assertEqual(_as_scale(2.5), 2.5)

    def test_scaled_series(self):
        series = pd.Series([10.0, 20.0])
        out = _scaled_series(series, 0.1)
        self.assertEqual(list(out), [1.0, 2.0])

    def test_series_for_plot_scales_numeric_strings(self):
        series = pd.Series(["10", "20"], dtype="string")
        out, categories = _series_for_plot(series, 0.1)
        self.assertIsNone(categories)
        self.assertEqual(list(out), [1.0, 2.0])

    def test_series_for_plot_skips_scale_for_categorical(self):
        series = pd.Series(["RUN", "IDLE", "RUN"], dtype="string")
        out, categories = _series_for_plot(series, 100.0)
        self.assertEqual(categories, ["IDLE", "RUN"])
        # Codes are category indices; scale must not be applied.
        self.assertEqual(list(out), [1.0, 0.0, 1.0])

    def test_category_xticks_are_compact(self):
        self.assertEqual(_category_tick_indexes(5), [0, 1, 2, 3, 4])
        indexes = _category_tick_indexes(30, limit=12)
        self.assertEqual(indexes[0], 0)
        self.assertEqual(indexes[-1], 29)
        self.assertLessEqual(len(indexes), 12)
        self.assertEqual(_compact_tick_label("short"), "short")
        self.assertTrue(_compact_tick_label("x" * 40).endswith("…"))
        self.assertLessEqual(len(_compact_tick_label("x" * 40)), 16)


if __name__ == "__main__":
    unittest.main()
