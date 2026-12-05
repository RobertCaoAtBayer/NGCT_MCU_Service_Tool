import tkinter as tk
from tkinter import ttk

from pycli import FcmMotorAlert, McuAlert, McuMotorAlert

from service_tool.digest_worker import DigestWorker, send_debug_string
from service_tool.widgets import CHECK_BORDER, CONTRAST_COLOR, FLUSH_COLOR, LargeCheck

FCM_COLUMNS = (
    ("Flush fill", FLUSH_COLOR, "FLUSH_FILL"),
    ("Flush patient", FLUSH_COLOR, "FLUSH_PATIENT"),
    ("Contrast fill", CONTRAST_COLOR, "CONTRAST_FILL"),
    ("Contrast patient", CONTRAST_COLOR, "CONTRAST_PATIENT"),
)


def _enum_bits(enum_cls, prefix: str) -> list[tuple[int, str]]:
    bits: list[tuple[int, str]] = []
    for value in enum_cls.DESCRIPTOR.values:
        name = value.name
        if name.startswith(prefix):
            name = name[len(prefix) :]
        bits.append((value.number, name))
    return bits


def _add_check(
    parent,
    vars_map: dict[int, tk.BooleanVar],
    number: int,
    *,
    row: int,
    column: int,
    color: str | None = None,
    enabled: bool = False,
    on_toggle=None,
):
    var = tk.BooleanVar(value=False)
    toggle = (lambda v=var: on_toggle(v)) if on_toggle else None
    LargeCheck(parent, var, color=color or CHECK_BORDER, enabled=enabled, on_toggle=toggle).grid(
        row=row, column=column, padx=4, pady=2
    )
    vars_map[number] = var


def _set_bitmap(vars_map: dict[int, tk.BooleanVar], bitmap: int) -> None:
    for number, var in vars_map.items():
        on = bool(bitmap & (1 << number))
        if var.get() != on:
            var.set(on)


class AlertsTab(ttk.Frame):
    def __init__(self, parent, worker: DigestWorker | None = None, *, enabled: bool = False):
        super().__init__(parent, padding=8)
        self._worker = worker
        self._enabled = enabled
        self._system: dict[int, tk.BooleanVar] = {}
        self._flush_motor: dict[int, tk.BooleanVar] = {}
        self._contrast_motor: dict[int, tk.BooleanVar] = {}
        self._fcm = [{}, {}, {}, {}]
        self._pending: tuple[int, ...] | None = None
        self._applied: tuple[int, ...] | None = None

        left = ttk.Frame(self)
        left.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(0, 4))
        system = ttk.LabelFrame(left, text="System", padding=4)
        fcm = ttk.LabelFrame(left, text="FCM", padding=4)
        system.pack(fill=tk.BOTH, expand=True, pady=(0, 4))
        fcm.pack(fill=tk.BOTH, expand=True)

        motor = ttk.LabelFrame(self, text="Motor", padding=4)
        motor.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        bits = _enum_bits(McuAlert, "MCU_ALERT_")
        mid = (len(bits) + 1) // 2
        for i, (number, label) in enumerate(bits):
            col = 0 if i < mid else 2
            row = i if i < mid else i - mid
            ttk.Label(system, text=label).grid(row=row, column=col, sticky="w", padx=4, pady=2)
            _add_check(
                system,
                self._system,
                number,
                row=row,
                column=col + 1,
                enabled=enabled,
                on_toggle=lambda var, name=label: self._on_system(name, var),
            )

        tk.Label(motor, text="").grid(row=0, column=0)
        tk.Label(motor, text="Flush", fg=FLUSH_COLOR).grid(row=0, column=1, padx=4)
        tk.Label(motor, text="Contrast", fg=CONTRAST_COLOR).grid(row=0, column=2, padx=4)
        for row, (number, label) in enumerate(_enum_bits(McuMotorAlert, "MCU_MOTOR_ALERT_"), start=1):
            ttk.Label(motor, text=label).grid(row=row, column=0, sticky="w", padx=4, pady=2)
            _add_check(
                motor,
                self._flush_motor,
                number,
                row=row,
                column=1,
                color=FLUSH_COLOR,
                enabled=enabled,
                on_toggle=lambda var, name=label: self._on_motor("FLUSH", name, var),
            )
            _add_check(
                motor,
                self._contrast_motor,
                number,
                row=row,
                column=2,
                color=CONTRAST_COLOR,
                enabled=enabled,
                on_toggle=lambda var, name=label: self._on_motor("CONTRAST", name, var),
            )

        tk.Label(fcm, text="").grid(row=0, column=0)
        for col, (title, color, _pinch) in enumerate(FCM_COLUMNS, start=1):
            tk.Label(fcm, text=title, fg=color).grid(row=0, column=col, padx=4)
        for row, (number, label) in enumerate(_enum_bits(FcmMotorAlert, "FCM_MOTOR_ALERT_"), start=1):
            ttk.Label(fcm, text=label).grid(row=row, column=0, sticky="w", padx=4, pady=2)
            for col, (_title, color, pinch) in enumerate(FCM_COLUMNS, start=1):
                _add_check(
                    fcm,
                    self._fcm[col - 1],
                    number,
                    row=row,
                    column=col,
                    color=color,
                    enabled=enabled,
                    on_toggle=lambda var, index=pinch, name=label: self._on_motor(index, name, var),
                )

    def _send(self, option: str) -> None:
        if self._worker is None or not self._enabled:
            return
        self._worker.enqueue(f"DEBUG_STRING {option}", send_debug_string(option))

    def _on_system(self, name: str, var: tk.BooleanVar) -> None:
        self._send(f"FAKE_SYSTEM_ALERT {name} {'TRUE' if var.get() else 'FALSE'}")

    def _on_motor(self, index: str, name: str, var: tk.BooleanVar) -> None:
        self._send(f"FAKE_MOTOR_ALERT {index} {name} {'TRUE' if var.get() else 'FALSE'}")

    def update_digest(self, digest) -> None:
        self._pending = (
            int(digest.system_alerts or 0),
            int(digest.flush_motor_alerts or 0),
            int(digest.contrast_motor_alerts or 0),
            int(digest.flush_fill_valve_alerts or 0),
            int(digest.flush_patient_valve_alerts or 0),
            int(digest.contrast_fill_valve_alerts or 0),
            int(digest.contrast_patient_valve_alerts or 0),
        )
        if self.winfo_viewable():
            self.apply_pending()

    def apply_pending(self) -> None:
        bits = self._pending
        if bits is None or bits == self._applied:
            return
        prev = self._applied
        groups = (
            self._system,
            self._flush_motor,
            self._contrast_motor,
            self._fcm[0],
            self._fcm[1],
            self._fcm[2],
            self._fcm[3],
        )
        for i, vars_map in enumerate(groups):
            if prev is None or bits[i] != prev[i]:
                _set_bitmap(vars_map, bits[i])
        self._applied = bits
