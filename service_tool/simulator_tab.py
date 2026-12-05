import tkinter as tk
from tkinter import ttk

from pycli import PowerSource, SyringeType

from service_tool.digest_worker import DigestWorker, send_debug_string
from service_tool.widgets import HardwareSignalPanel, short_enum

MOTORS = (
    ("Flush", "FLUSH"),
    ("Contrast", "CONTRAST"),
    ("All", "ALL"),
)

# CLI string_to_value uses short names (200ML), not proto names (SYRINGE_200ML).
SYRINGE_TYPES = [value.name.removeprefix("SYRINGE_") for value in SyringeType.DESCRIPTOR.values]
POWER_SOURCES = [value.name.removeprefix("POWER_") for value in PowerSource.DESCRIPTOR.values]


class SimulatorTab(ttk.Frame):
    """TCP-only DEBUG_STRING controls for the MCU simulator."""

    def __init__(self, parent, worker: DigestWorker):
        super().__init__(parent, padding=4)
        self._worker = worker
        self._syncing_signals = False
        self._syncing_battery = False

        self._note = tk.StringVar(value="Connect over TCP to send DEBUG_STRING commands.")
        ttk.Label(self, textvariable=self._note).pack(anchor="w", pady=(0, 4))

        self._body = ttk.Frame(self)
        self._body.pack(fill=tk.BOTH, expand=True)

        self._build_syringe_rows(self._body)
        self._build_battery_rows(self._body)
        self._build_hardware_signals(self._body)
        self._build_raw_row(self._body)
        self.set_enabled(False)

    def _build_syringe_rows(self, parent):
        box = ttk.LabelFrame(parent, text="Syringe DEBUG_STRING", padding=4)
        box.pack(fill=tk.X, pady=(0, 4))

        self._install_motor = tk.StringVar(value="All")
        self._install_type = tk.StringVar(value="150ML")
        self._add_row(
            box, 0, "INSTALL_SYRINGE",
            (
                ("Motor", self._combo(box, self._install_motor, [n for n, _ in MOTORS], 10)),
                ("Type", self._combo(box, self._install_type, SYRINGE_TYPES, 12)),
            ),
            self._on_install_syringe,
        )

        self._plunger_motor = tk.StringVar(value="All")
        self._plunger_vol = tk.StringVar(value="170.0")
        self._add_row(
            box, 1, "SET_NEXT_FIND_PLUNGER",
            (
                ("Motor", self._combo(box, self._plunger_motor, [n for n, _ in MOTORS], 10)),
                ("ml", ttk.Entry(box, textvariable=self._plunger_vol, width=6)),
            ),
            self._on_find_plunger_pos,
        )

        self._volume_motor = tk.StringVar(value="All")
        self._volume_ml = tk.StringVar(value="50.0")
        self._add_row(
            box, 2, "SET_MOTOR_VOLUME",
            (
                ("Motor", self._combo(box, self._volume_motor, [n for n, _ in MOTORS], 10)),
                ("ml", ttk.Entry(box, textvariable=self._volume_ml, width=6)),
            ),
            self._on_set_volume,
        )

        self._fluid_motor = tk.StringVar(value="All")
        self._fluid_type = tk.StringVar(value="FLUSH")
        self._add_row(
            box, 3, "SET_FLUID_TYPE",
            (
                ("Motor", self._combo(box, self._fluid_motor, [n for n, _ in MOTORS], 10)),
                ("Type", self._combo(box, self._fluid_type, ["NONE", "FLUSH", "CONTRAST", "USED"], 12)),
            ),
            self._on_set_fluid_type,
        )

    def _build_battery_rows(self, parent):
        box = ttk.LabelFrame(parent, text="Battery DEBUG_STRING", padding=4)
        box.pack(fill=tk.X, pady=(0, 4))

        self._battery_soc = tk.StringVar(value="30")
        self._add_row(
            box, 0, "SET_BATTERY_LEVEL",
            (("Percent", ttk.Entry(box, textvariable=self._battery_soc, width=6)),),
            self._on_set_battery_level,
        )

        self._power_source = tk.StringVar(value="AC")
        self._add_row(
            box, 1, "SET_POWER_SOURCE",
            (("Attribute", self._combo(box, self._power_source, POWER_SOURCES, 12)),),
            self._on_set_power_source,
        )

    def _build_hardware_signals(self, parent):
        self._signals = HardwareSignalPanel(
            parent, "SET_HARDWARE_SIGNAL", enabled=True, on_toggle=self._on_signal
        )
        self._signals.pack(fill=tk.BOTH, expand=True, pady=(0, 4))

    def _build_raw_row(self, parent):
        box = ttk.LabelFrame(parent, text="Raw DEBUG_STRING", padding=4)
        box.pack(fill=tk.X)
        self._raw = tk.StringVar(value="INSTALL_SYRINGE ALL 150ML")
        ttk.Entry(box, textvariable=self._raw, width=48).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 6))
        ttk.Button(box, text="Send", command=self._on_raw, width=8).pack(side=tk.LEFT)

    @staticmethod
    def _combo(parent, var, values, width):
        return ttk.Combobox(parent, textvariable=var, values=values, state="readonly", width=width)

    def _add_row(self, parent, row, title, fields, command):
        ttk.Label(parent, text=title, width=22).grid(row=row, column=0, sticky="w", padx=2, pady=2)
        col = 1
        for label, widget in fields:
            ttk.Label(parent, text=label).grid(row=row, column=col, sticky="e", padx=(6, 2))
            widget.grid(row=row, column=col + 1, sticky="w", padx=2)
            col += 2
        ttk.Button(parent, text="Apply", command=command, width=8).grid(row=row, column=col, padx=4)

    @staticmethod
    def _motor_token(label: str) -> str:
        for name, token in MOTORS:
            if name == label:
                return token
        return "MOTOR_FLUSH"

    def _send(self, option: str):
        self._note.set(f"Queued: {option}")
        self._worker.enqueue(f"DEBUG_STRING {option}", send_debug_string(option))

    def _on_install_syringe(self):
        self._send(f"INSTALL_SYRINGE {self._motor_token(self._install_motor.get())} {self._install_type.get()}")

    def _on_find_plunger_pos(self):
        volume_x10 = int(round(float(self._plunger_vol.get()) * 10))
        self._send(f"SET_NEXT_FIND_PLUNGER_POSITION {self._motor_token(self._plunger_motor.get())} {volume_x10}")

    def _on_set_volume(self):
        volume_x10 = int(round(float(self._volume_ml.get()) * 10))
        self._send(f"SET_MOTOR_VOLUME {self._motor_token(self._volume_motor.get())} {volume_x10}")

    def _on_set_fluid_type(self):
        self._send(f"SET_FLUID_TYPE {self._motor_token(self._fluid_motor.get())} {self._fluid_type.get()}")

    def _on_set_battery_level(self):
        if self._syncing_battery:
            return
        soc = int(round(float(self._battery_soc.get())))
        self._send(f"SET_BATTERY_LEVEL {soc}")

    def _on_set_power_source(self):
        if self._syncing_battery:
            return
        self._send(f"SET_POWER_SOURCE {self._power_source.get()}")

    def _on_signal(self, name: str, var: tk.BooleanVar):
        if self._syncing_signals:
            return
        self._send(f"SET_HARDWARE_SIGNAL {name} {'TRUE' if var.get() else 'FALSE'}")

    def _on_raw(self):
        option = self._raw.get().strip()
        if option:
            self._send(option)

    def set_enabled(self, enabled: bool) -> None:
        state = "normal" if enabled else "disabled"
        for child in self._walk(self._body):
            if isinstance(child, (ttk.Button, ttk.Entry, ttk.Combobox, ttk.Checkbutton, tk.Checkbutton)):
                try:
                    child.configure(state=state if not isinstance(child, ttk.Combobox) else ("readonly" if enabled else "disabled"))
                except tk.TclError:
                    pass
        self._signals.set_enabled(enabled)
        if enabled:
            self._note.set("DEBUG_STRING actions are sent to the simulator over TCP.")
        else:
            self._note.set("Connect over TCP to send DEBUG_STRING commands.")

    def set_command_result(self, label: str, ok: bool, text: str) -> None:
        if label.startswith("DEBUG_STRING"):
            self._note.set(f"{label}: {text}" if ok else f"{label} failed: {text}")

    def update_digest(self, digest) -> None:
        self._syncing_signals = True
        self._syncing_battery = True
        try:
            self._signals.set_bitmap(digest.hardware_signal_bitmap)
            self._battery_soc.set(str(int(digest.battery_level_pc)))
            self._power_source.set(short_enum(PowerSource, digest.power_source, "POWER_"))
        finally:
            self._syncing_signals = False
            self._syncing_battery = False

    @staticmethod
    def _walk(widget):
        yield widget
        for child in widget.winfo_children():
            yield from SimulatorTab._walk(child)
