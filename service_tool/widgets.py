import tkinter as tk
from tkinter import ttk


def enum_name(enum_cls, value) -> str:
    if value is None:
        return ""
    try:
        return enum_cls.Name(int(value))
    except Exception:
        name = getattr(value, "name", None)
        return name if name else str(value)


def short_enum(enum_cls, value, prefix: str) -> str:
    name = enum_name(enum_cls, value)
    if name.startswith(prefix):
        return name[len(prefix):]
    return name


VALUE_WIDTH = 18
FLUSH_COLOR = "#1e4fa0"
CONTRAST_COLOR = "#1a7a3a"

GENERAL_SIGNALS = (
    ("HW_ALL_STOP_BUTTON", "ALL_STOP_BUTTON"),
    ("HW_POWER_BUTTON", "POWER_BUTTON"),
    ("HW_START_PAUSE_BUTTON", "START_PAUSE_BUTTON"),
    ("HW_FCM_DOOR_LOCKED_SENSOR", "FCM_DOOR_LOCKED_SENSOR"),
    ("HW_PRIME_CONTAINER_SENSOR", "PRIME_CONTAINER_SENSOR"),
    ("HW_MULTI_PATIENT_SENSOR", "MULTI_PATIENT_SENSOR"),
    ("HW_PRESSURE_TRANSDUCER_SENSOR_J15_DETECTED", "Pressure Transducer Present"),
    ("HW_FLUSH_LOCKING_RING_STATE", "FLUSH_LOCKING_RING_STATE"),
    ("HW_BASE_FET_CHARGE_MODE", "BASE_FET_CHARGE_MODE"),
)

MOTOR_PAIRS = (
    ("ADVANCE_BUTTON", "HW_ADVANCE_FLUSH_BUTTON", "HW_ADVANCE_CONTRAST_BUTTON"),
    ("DOCKING_SENSOR", "HW_FLUSH_DOCKING_SENSOR", "HW_CONTRAST_DOCKING_SENSOR"),
    ("LOCKING_RING_SENSOR", "HW_FLUSH_LOCKING_RING_SENSOR", "HW_CONTRAST_LOCKING_RING_SENSOR"),
    ("HOME_SENSOR", "HW_FLUSH_HOME_SENSOR", "HW_CONTRAST_HOME_SENSOR"),
    ("HEATER_DETECTED", "HW_FLUSH_HEATER_DETECTED", "HW_CONTRAST_HEATER_DETECTED"),
    ("HM_OVER_TEMP", "HW_FLUSH_HM_OVER_TEMP", "HW_CONTRAST_HM_OVER_TEMP"),
)

CHECK_SIZE = 20
CHECK_FACE = "#f7f7f7"
CHECK_BORDER = "#555555"


class LargeCheck:
    """Larger checkbox with a light face so the tick stays visible."""

    def __init__(self, parent, var: tk.BooleanVar, *, color: str = CHECK_BORDER, enabled: bool = True, on_toggle=None):
        self.var = var
        self._color = color
        self._enabled = enabled
        self._on_toggle = on_toggle
        self.canvas = tk.Canvas(
            parent, width=CHECK_SIZE, height=CHECK_SIZE, highlightthickness=0, bd=0, cursor="hand2"
        )
        self.canvas.bind("<Button-1>", self._click)
        var.trace_add("write", lambda *_: self._draw())
        self._draw()

    def grid(self, **kwargs):
        self.canvas.grid(**kwargs)

    def set_enabled(self, enabled: bool) -> None:
        self._enabled = enabled
        self.canvas.configure(cursor="hand2" if enabled else "")
        self._draw()

    def _click(self, _event):
        if not self._enabled:
            return
        self.var.set(not self.var.get())
        if self._on_toggle:
            self._on_toggle()

    def _draw(self):
        self.canvas.delete("all")
        color = self._color if self._enabled else "#9a9a9a"
        self.canvas.create_rectangle(
            2, 2, CHECK_SIZE - 2, CHECK_SIZE - 2, outline=color, width=2, fill=CHECK_FACE
        )
        if self.var.get():
            self.canvas.create_line(
                5, 10, 9, 15, 16, 5, fill=color, width=2, capstyle=tk.ROUND, joinstyle=tk.ROUND
            )


class HardwareSignalPanel(ttk.Frame):
    """General + motor hardware-signal checkboxes shared by Simulator and Data tabs."""

    def __init__(self, parent, title: str, *, enabled: bool = True, on_toggle=None):
        super().__init__(parent)
        from pycli import HardwareSignal

        self.vars: dict[int, tk.BooleanVar] = {}
        self._checks: list[LargeCheck] = []
        self._enabled = enabled
        self._on_toggle = on_toggle
        self._hw = HardwareSignal

        outer = ttk.LabelFrame(self, text=title, padding=4)
        outer.pack(fill=tk.BOTH, expand=True)
        general = ttk.LabelFrame(outer, text="General", padding=4)
        motor = ttk.LabelFrame(outer, text="Motor", padding=4)
        general.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(0, 4))
        motor.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        for row, (enum_name, label) in enumerate(GENERAL_SIGNALS):
            ttk.Label(general, text=label).grid(row=row, column=0, sticky="w", padx=4, pady=2)
            self._add_check(general, enum_name, row=row, column=1)

        tk.Label(motor, text="").grid(row=0, column=0)
        tk.Label(motor, text="Flush", fg=FLUSH_COLOR).grid(row=0, column=1, padx=4)
        tk.Label(motor, text="Contrast", fg=CONTRAST_COLOR).grid(row=0, column=2, padx=4)
        for row, (label, flush_name, contrast_name) in enumerate(MOTOR_PAIRS, start=1):
            ttk.Label(motor, text=label).grid(row=row, column=0, sticky="w", padx=4, pady=2)
            self._add_check(motor, flush_name, row=row, column=1, color=FLUSH_COLOR)
            self._add_check(motor, contrast_name, row=row, column=2, color=CONTRAST_COLOR)

    def _add_check(self, parent, enum_name: str, *, row: int, column: int, color: str | None = None):
        var = tk.BooleanVar(value=False)
        short_name = enum_name.removeprefix("HW_")
        on_toggle = None
        if self._on_toggle:
            on_toggle = lambda name=short_name, v=var: self._on_toggle(name, v)
        check = LargeCheck(
            parent, var, color=color or CHECK_BORDER, enabled=self._enabled, on_toggle=on_toggle
        )
        check.grid(row=row, column=column, padx=4, pady=2)
        self._checks.append(check)
        self.vars[int(getattr(self._hw, enum_name))] = var

    def set_enabled(self, enabled: bool) -> None:
        self._enabled = enabled
        for check in self._checks:
            check.set_enabled(enabled)

    def set_bitmap(self, bitmap: int) -> None:
        for number, var in self.vars.items():
            var.set(bool(bitmap & (1 << number)))


class LiveValue:
    def __init__(self, parent, row: int, column: int, width: int = VALUE_WIDTH, style: str | None = None):
        self.var = tk.StringVar(value="—")
        kwargs = {}
        if style:
            kwargs["style"] = style
        ttk.Label(
            parent,
            textvariable=self.var,
            width=min(width, VALUE_WIDTH),
            relief="sunken",
            anchor="w",
            **kwargs,
        ).grid(row=row, column=column, sticky="w", padx=4, pady=2)

    def set(self, value) -> None:
        self.var.set("—" if value is None else str(value))


class LiveLabel:
    def __init__(self, parent, row: int, column: int, title: str, width: int = VALUE_WIDTH):
        ttk.Label(parent, text=title).grid(row=row, column=column, sticky="e", padx=(8, 4), pady=2)
        self.var = tk.StringVar(value="—")
        ttk.Label(parent, textvariable=self.var, width=min(width, VALUE_WIDTH), relief="sunken", anchor="w").grid(
            row=row, column=column + 1, sticky="w", padx=(0, 8), pady=2
        )

    def set(self, value) -> None:
        self.var.set("—" if value is None else str(value))
