import tkinter as tk
from tkinter import ttk

from pycli import PinchIndex, ValvePosition

from service_tool.digest_worker import DigestWorker, send_fcm_home_cal, send_fcm_move_all, send_fcm_step

VALVES = (
    ("Flush fill", PinchIndex.PINCH_FLUSH_FILL, "Flush.TButton"),
    ("Flush patient", PinchIndex.PINCH_FLUSH_PATIENT, "Flush.TButton"),
    ("Contrast fill", PinchIndex.PINCH_CONTRAST_FILL, "Contrast.TButton"),
    ("Contrast patient", PinchIndex.PINCH_CONTRAST_PATIENT, "Contrast.TButton"),
)

POSITIONS = (
    ("UNKNOWN", ValvePosition.VALVE_POSITION_UNKNOWN),
    ("HOME", ValvePosition.VALVE_POSITION_HOME),
    ("PINCHED", ValvePosition.VALVE_POSITION_PINCHED),
    ("PINCH_SHALLOW", ValvePosition.VALVE_POSITION_PINCH_SHALLOW),
    ("PINCH_READY", ValvePosition.VALVE_POSITION_PINCH_READY),
    ("OPEN", ValvePosition.VALVE_POSITION_OPEN),
)


VALVE_LABEL_WIDTH = max(len(name) for name, *_ in VALVES)
TARGET_WIDTH = max(len(name) for name, _ in POSITIONS)
ACTION_WIDTH = len("Home Cal")


class FcmTab(ttk.Frame):
    def __init__(self, parent, worker: DigestWorker):
        super().__init__(parent, padding=8)
        self._worker = worker
        self._targets: list[tk.StringVar] = []
        self._steps = tk.StringVar(value="100")

        controls = ttk.LabelFrame(self, text="Commands", padding=8)
        controls.pack(side=tk.LEFT, anchor="nw")

        header = ("Valve", "Target", "Home Cal", "Step")
        for col, text in enumerate(header):
            ttk.Label(controls, text=text, font=("Segoe UI", 9, "bold")).grid(row=0, column=col, padx=4, pady=4)

        for i, (name, pinch, btn_style) in enumerate(VALVES, start=1):
            ttk.Label(controls, text=name, width=VALVE_LABEL_WIDTH).grid(row=i, column=0, sticky="w", padx=4, pady=2)
            target = tk.StringVar(value="OPEN")
            ttk.Combobox(
                controls, textvariable=target, values=[n for n, _ in POSITIONS], state="readonly", width=TARGET_WIDTH
            ).grid(row=i, column=1, padx=2, pady=1)
            ttk.Button(
                controls, text="Home Cal", style=btn_style, width=ACTION_WIDTH, command=lambda p=pinch: self._home_cal(p)
            ).grid(row=i, column=2, sticky="ew", padx=2, pady=1)
            ttk.Button(
                controls, text="Step", style=btn_style, width=ACTION_WIDTH, command=lambda p=pinch: self._step(p)
            ).grid(row=i, column=3, sticky="ew", padx=2, pady=1)
            self._targets.append(target)

        ttk.Button(controls, text="FCM Move", style="Motor.TButton", width=TARGET_WIDTH, command=self._move_all).grid(
            row=5, column=1, sticky="ew", padx=2, pady=8
        )
        steps_row = ttk.Frame(controls)
        steps_row.grid(row=5, column=2, columnspan=2, padx=2, pady=8, sticky="e")
        ttk.Label(steps_row, text="Steps").pack(side=tk.LEFT, padx=(0, 4))
        ttk.Entry(steps_row, textvariable=self._steps, width=5).pack(side=tk.LEFT)

    def _position(self, name: str) -> ValvePosition:
        for label, value in POSITIONS:
            if label == name:
                return value
        return ValvePosition.VALVE_POSITION_UNKNOWN

    def _home_cal(self, pinch: PinchIndex):
        self._worker.enqueue("FCM_HOME_CAL", send_fcm_home_cal(pinch))

    def _step(self, pinch: PinchIndex):
        self._worker.enqueue("FCM_STEP", send_fcm_step(pinch, int(self._steps.get())))

    def _move_all(self):
        positions = [self._position(var.get()) for var in self._targets]
        self._worker.enqueue("FCM_MOVE", send_fcm_move_all(*positions))

    def update_digest(self, _digest) -> None:
        return
