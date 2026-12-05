import json
import re
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk

from pycli import McuCommandMsg

from service_tool.digest_worker import (
    DigestWorker,
    send_disarm,
    send_inject_arm,
    send_inject_hold,
    send_inject_jump,
    send_inject_start,
)

PROTOCOL_LIBRARY_FILENAME = "protocol_library.json"
PROTOCOL_LIBRARY_DEFAULT_FILENAME = "protocol_library_default.json"

_INJECT_ARM_RE = re.compile(r"^inject_arm\s+", re.IGNORECASE)


class InjectionTab(ttk.Frame):
    def __init__(self, parent, worker: DigestWorker, protocol_library_path: str | None = None):
        super().__init__(parent, padding=8)
        self._worker = worker
        self._library_path = Path(protocol_library_path) if protocol_library_path else None
        self._library: list[dict[str, str]] = []
        self._selected_index: int | None = None

        left = ttk.Frame(self)
        left.pack(side=tk.LEFT, anchor=tk.NW)

        proto = ttk.LabelFrame(left, text="Protocol", padding=8)
        proto.pack(side=tk.TOP, anchor=tk.NW)

        self._phase_count = tk.IntVar(value=1)
        self._max_pressure = tk.StringVar(value="2000")
        self._flow_reduction = tk.StringVar(value="40")
        self._pressure_sens = tk.StringVar(value="50")
        self._test_inject = tk.BooleanVar(value=False)
        self._library_choice = tk.StringVar(value="")
        self._library_name = tk.StringVar(value="")

        ttk.Label(proto, text="Phases").grid(row=0, column=0, sticky="e", padx=4, pady=3)
        ttk.Spinbox(proto, from_=1, to=6, textvariable=self._phase_count, width=6, command=self._sync_phases).grid(
            row=0, column=1, sticky="w", padx=4, pady=3
        )
        ttk.Label(proto, text="Max pressure (kPa)").grid(row=1, column=0, sticky="e", padx=4, pady=3)
        ttk.Entry(proto, textvariable=self._max_pressure, width=8).grid(row=1, column=1, sticky="w", padx=4, pady=3)
        ttk.Label(proto, text="Flow reduction %").grid(row=2, column=0, sticky="e", padx=4, pady=3)
        ttk.Entry(proto, textvariable=self._flow_reduction, width=8).grid(row=2, column=1, sticky="w", padx=4, pady=3)
        ttk.Label(proto, text="Pressure limit sensitivity %").grid(row=3, column=0, sticky="e", padx=4, pady=3)
        ttk.Entry(proto, textvariable=self._pressure_sens, width=8).grid(row=3, column=1, sticky="w", padx=4, pady=3)
        ttk.Checkbutton(proto, text="Test injection", variable=self._test_inject).grid(
            row=4, column=0, columnspan=2, sticky="w", padx=4, pady=3
        )

        ttk.Label(proto, text="Phase").grid(row=5, column=0, padx=4, pady=(10, 2))
        ttk.Label(proto, text="Flow (ml/s)").grid(row=5, column=1, padx=4, pady=(10, 2))
        ttk.Label(proto, text="Volume (ml)").grid(row=5, column=2, padx=4, pady=(10, 2))
        ttk.Label(proto, text="Mix %").grid(row=5, column=3, padx=4, pady=(10, 2))

        self._phases = []
        defaults = (("3.0", "50.0", "100"), ("3.0", "30.0", "0"), ("2.0", "20.0", "50"),
                    ("2.0", "20.0", "100"), ("1.0", "10.0", "0"), ("1.0", "10.0", "100"))
        for i, (flow, vol, mix) in enumerate(defaults):
            ttk.Label(proto, text=str(i)).grid(row=6 + i, column=0, padx=4, pady=2)
            flow_var = tk.StringVar(value=flow)
            vol_var = tk.StringVar(value=vol)
            mix_var = tk.StringVar(value=mix)
            flow_entry = ttk.Entry(proto, textvariable=flow_var, width=8)
            vol_entry = ttk.Entry(proto, textvariable=vol_var, width=8)
            mix_entry = ttk.Entry(proto, textvariable=mix_var, width=8)
            flow_entry.grid(row=6 + i, column=1, padx=4, pady=2)
            vol_entry.grid(row=6 + i, column=2, padx=4, pady=2)
            mix_entry.grid(row=6 + i, column=3, padx=4, pady=2)
            self._phases.append((flow_var, vol_var, mix_var, flow_entry, vol_entry, mix_entry))

        buttons = ttk.Frame(proto)
        buttons.grid(row=12, column=0, columnspan=4, pady=10)
        for text, cmd in (
            ("Arm", self._on_arm),
            ("Start", self._on_start),
            ("Hold", self._on_hold),
            ("Jump", self._on_jump),
            ("Disarm", self._on_disarm),
        ):
            ttk.Button(buttons, text=text, command=cmd, width=10).pack(side=tk.LEFT, padx=4)

        library_holder = tk.Frame(left)
        library_holder.pack(side=tk.TOP, anchor=tk.NW, pady=(8, 0))
        library = ttk.LabelFrame(library_holder, text="Library", padding=8)
        library.pack(fill=tk.BOTH, expand=True)

        ttk.Label(library, text="Protocol").grid(row=0, column=0, sticky="e", padx=4, pady=3)
        self._library_combo = ttk.Combobox(
            library, textvariable=self._library_choice, state="readonly", width=36
        )
        self._library_combo.grid(row=0, column=1, columnspan=2, sticky="ew", padx=4, pady=3)
        self._library_combo.bind("<<ComboboxSelected>>", self._on_library_selected)

        ttk.Label(library, text="Name").grid(row=1, column=0, sticky="e", padx=4, pady=3)
        ttk.Entry(library, textvariable=self._library_name, width=36).grid(
            row=1, column=1, columnspan=2, sticky="ew", padx=4, pady=3
        )

        actions = ttk.Frame(library)
        actions.grid(row=2, column=0, columnspan=3, pady=(8, 0))
        ttk.Button(actions, text="Save/Update", command=self._on_library_save, width=12).pack(
            side=tk.LEFT, padx=4
        )
        ttk.Button(actions, text="Delete", command=self._on_library_delete, width=10).pack(
            side=tk.LEFT, padx=4
        )

        self._sync_phases()
        self._load_library()
        self.update_idletasks()
        library_holder.configure(width=proto.winfo_reqwidth(), height=library_holder.winfo_reqheight())
        library_holder.pack_propagate(False)

    def _load_library(self) -> None:
        self._library = []
        if self._library_path and self._library_path.is_file():
            try:
                data = json.loads(self._library_path.read_text(encoding="utf-8"))
                if isinstance(data, list):
                    for item in data:
                        if not isinstance(item, dict):
                            continue
                        name = str(item.get("name", "")).strip()
                        protocol = str(item.get("protocol", "")).strip()
                        if name and protocol:
                            self._library.append({"name": name, "protocol": protocol})
            except (OSError, json.JSONDecodeError, TypeError, ValueError):
                self._library = []
        self._refresh_library_combo()

    def _refresh_library_combo(self, select_name: str | None = None) -> None:
        names = [entry["name"] for entry in self._library]
        self._library_combo.configure(values=names)
        if select_name and select_name in names:
            self._library_choice.set(select_name)
            self._selected_index = names.index(select_name)
            self._library_name.set(select_name)
        else:
            self._library_choice.set("")
            self._selected_index = None

    def _persist_library(self) -> None:
        if self._library_path is None:
            return
        self._library_path.parent.mkdir(parents=True, exist_ok=True)
        self._library_path.write_text(
            json.dumps(self._library, indent=2) + "\n",
            encoding="utf-8",
        )

    def _on_library_selected(self, _event=None) -> None:
        name = self._library_choice.get()
        for index, entry in enumerate(self._library):
            if entry["name"] == name:
                self._selected_index = index
                self._library_name.set(entry["name"])
                try:
                    self._apply_protocol_string(entry["protocol"])
                except ValueError as exc:
                    messagebox.showerror("Protocol library", str(exc), parent=self)
                return
        self._selected_index = None

    def _on_library_save(self) -> None:
        name = self._library_name.get().strip()
        if not name:
            messagebox.showwarning("Protocol library", "Name is required.", parent=self)
            return
        try:
            protocol = self._serialize_protocol_string()
        except ValueError as exc:
            messagebox.showerror("Protocol library", str(exc), parent=self)
            return

        entry = {"name": name, "protocol": protocol}
        if self._selected_index is not None and 0 <= self._selected_index < len(self._library):
            self._library[self._selected_index] = entry
        else:
            for index, existing in enumerate(self._library):
                if existing["name"] == name:
                    self._library[index] = entry
                    self._selected_index = index
                    break
            else:
                self._library.append(entry)
                self._selected_index = len(self._library) - 1

        self._persist_library()
        self._refresh_library_combo(select_name=name)

    def _on_library_delete(self) -> None:
        if self._selected_index is None or not (0 <= self._selected_index < len(self._library)):
            messagebox.showinfo("Protocol library", "Select a protocol to delete.", parent=self)
            return
        name = self._library[self._selected_index]["name"]
        if not messagebox.askyesno(
            "Protocol library",
            f"Delete protocol '{name}'?",
            parent=self,
        ):
            return
        del self._library[self._selected_index]
        self._selected_index = None
        self._library_name.set("")
        self._persist_library()
        self._refresh_library_combo()

    def _apply_protocol_string(self, protocol: str) -> None:
        values = self._parse_inject_arm_values(protocol)
        if len(values) < 5:
            raise ValueError("inject_arm string is too short")
        test, max_kpa, phase_count, flow_red, press_sens = values[:5]
        phase_count = int(phase_count)
        if phase_count < 1 or phase_count > 6:
            raise ValueError(f"phase_count out of range: {phase_count}")
        triples = values[5:]
        while len(triples) < phase_count * 3:
            triples.append(0)

        self._test_inject.set(bool(int(test)))
        self._max_pressure.set(str(int(max_kpa)))
        self._phase_count.set(phase_count)
        self._flow_reduction.set(str(int(flow_red)))
        self._pressure_sens.set(str(int(press_sens)))

        for i, (flow_var, vol_var, mix_var, *_rest) in enumerate(self._phases):
            if i < phase_count:
                base = i * 3
                flow_var.set(f"{triples[base] / 10:.1f}")
                vol_var.set(f"{triples[base + 1] / 10:.1f}")
                mix_var.set(str(int(triples[base + 2])))
            else:
                flow_var.set("0.0")
                vol_var.set("0.0")
                mix_var.set("0")
        self._sync_phases()

    def _serialize_protocol_string(self) -> str:
        phase_count = int(self._phase_count.get())
        if phase_count < 1 or phase_count > 6:
            raise ValueError(f"phase_count out of range: {phase_count}")
        parts = [
            "0" if not self._test_inject.get() else "1",
            str(int(self._max_pressure.get())),
            str(phase_count),
            str(int(self._flow_reduction.get())),
            str(int(self._pressure_sens.get())),
        ]
        triples: list[str] = []
        for i, (flow_var, vol_var, mix_var, *_rest) in enumerate(self._phases):
            if i < phase_count:
                flow_x10 = int(round(float(flow_var.get()) * 10))
                vol_x10 = int(round(float(vol_var.get()) * 10))
                mix = int(mix_var.get())
            else:
                flow_x10 = vol_x10 = mix = 0
            triples.append(f"{flow_x10},{vol_x10},{mix}")
        while len(triples) < 6:
            triples.append("0,0,0")
        header = ",".join(parts)
        return f"inject_arm {header} " + " ".join(triples)

    @staticmethod
    def _parse_inject_arm_values(protocol: str) -> list[float]:
        text = protocol.strip()
        text = _INJECT_ARM_RE.sub("", text)
        if "#" in text:
            text = text.split("#", 1)[0]
        text = text.replace(",", " ")
        values: list[float] = []
        for token in text.split():
            values.append(float(token))
        return values

    def _sync_phases(self):
        count = int(self._phase_count.get())
        for i, (_f, _v, _m, flow_e, vol_e, mix_e) in enumerate(self._phases):
            state = "normal" if i < count else "disabled"
            for entry in (flow_e, vol_e, mix_e):
                entry.configure(state=state)

    def _build_arm_command(self):
        cmd = McuCommandMsg.INJECT_ARM_Command()
        cmd.is_test_injection = self._test_inject.get()
        cmd.max_pressure_in_kpa = int(self._max_pressure.get())
        cmd.phase_count = int(self._phase_count.get())
        cmd.flow_reduction_percentage = int(self._flow_reduction.get())
        cmd.pressure_limit_sensitivity_percentage = int(self._pressure_sens.get())
        for i, (flow_var, vol_var, mix_var, *_rest) in enumerate(self._phases):
            if i >= cmd.phase_count:
                break
            setattr(cmd, f"phase_{i}_flow_rate_x10", int(round(float(flow_var.get()) * 10)))
            setattr(cmd, f"phase_{i}_volume_x10", int(round(float(vol_var.get()) * 10)))
            setattr(cmd, f"phase_{i}_mix_pc", int(mix_var.get()))
        return cmd

    def _on_arm(self):
        self._worker.enqueue("INJECT_ARM", send_inject_arm(self._build_arm_command()))

    def _on_start(self):
        self._worker.enqueue("INJECT_START", send_inject_start())

    def _on_hold(self):
        self._worker.enqueue("INJECT_HOLD", send_inject_hold())

    def _on_jump(self):
        self._worker.enqueue("INJECT_JUMP", send_inject_jump())

    def _on_disarm(self):
        self._worker.enqueue("DISARM", send_disarm())
