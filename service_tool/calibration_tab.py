from tkinter import ttk

from pycli import CalibrationType

from service_tool.digest_worker import DigestWorker, send_sensor_cal

SYRINGE_ROWS = (
    ("AIR_DETECTOR", "CAL_FLUSH_AIR_DETECTOR", "CAL_CONTRAST_AIR_DETECTOR"),
    ("SLACK", "CAL_FLUSH_SLACK", "CAL_CONTRAST_SLACK"),
    ("OFFSET", "CAL_BLDC_FLUSH_OFFSET", "CAL_BLDC_CONTRAST_OFFSET"),
    ("SYRINGE", "CAL_FLUSH_SYRINGE", "CAL_CONTRAST_SYRINGE"),
)

INDIVIDUAL_ROWS = (
    ("SLS", "CAL_FLUSH_SLS", "CAL_CONTRAST_SLS"),
    ("DOCKING", "CAL_FLUSH_DOCKING", "CAL_CONTRAST_DOCKING"),
    ("LOCKING", "CAL_FLUSH_LOCKING", "CAL_CONTRAST_LOCKING"),
    ("HOME", "CAL_FLUSH_HOME", "CAL_CONTRAST_HOME"),
)

PAIR_BUTTON_WIDTH = max(len(label) for label, *_ in (*SYRINGE_ROWS, *INDIVIDUAL_ROWS))

PV_ROWS = (
    ("PV_HOME_FILL", "CAL_PV_HOME_FLUSH_FILL", "CAL_PV_HOME_CONTRAST_FILL"),
    ("PV_HOME_PATIENT", "CAL_PV_HOME_FLUSH_PATIENT", "CAL_PV_HOME_CONTRAST_PATIENT"),
)

GENERAL_CALS = (
    "CAL_FCM_DOOR",
    "CAL_PRIME_CAP_MISSING",
    "CAL_PRIME_CAP_LIQUID",
    "CAL_PRIME_CAP_AIR",
    "CAL_DISTAL_END",
)


class CalibrationTab(ttk.Frame):
    def __init__(self, parent, worker: DigestWorker):
        super().__init__(parent, padding=8)
        self._worker = worker

        left = ttk.Frame(self)
        left.grid(row=0, column=0, sticky="nw", padx=4)

        general = ttk.LabelFrame(left, text="General", padding=6)
        general.pack(fill="x", pady=(0, 4))
        for i, enum_name in enumerate(GENERAL_CALS):
            short = enum_name.removeprefix("CAL_")
            ttk.Button(general, text=short, style="Motor.TButton", command=lambda n=enum_name: self._run(n)).grid(
                row=i // 2, column=i % 2, sticky="ew", padx=2, pady=1
            )

        pv = ttk.LabelFrame(left, text="PV Home", padding=6)
        pv.pack(fill="x")
        pv.columnconfigure(0, weight=1)
        pv.columnconfigure(1, weight=1)
        ttk.Button(pv, text="PV_HOME_ALL", style="Motor.TButton", command=lambda: self._run("CAL_PV_HOME_ALL")).grid(
            row=0, column=0, columnspan=2, sticky="ew", padx=2, pady=(0, 6)
        )
        self._headers(pv, row=1)
        for row, (label, flush_name, contrast_name) in enumerate(PV_ROWS, start=2):
            self._pair_row(pv, row, label, flush_name, contrast_name)

        right = ttk.Frame(self)
        right.grid(row=0, column=1, sticky="nw", padx=8)

        syringe = ttk.LabelFrame(right, text="Syringe", padding=0)
        syringe.pack(fill="x")
        syringe.columnconfigure(0, weight=1)
        syringe.columnconfigure(1, weight=1)
        self._headers(syringe)
        for row, (label, flush_name, contrast_name) in enumerate(SYRINGE_ROWS, start=1):
            self._pair_row(syringe, row, label, flush_name, contrast_name, width=PAIR_BUTTON_WIDTH)

        individual = ttk.LabelFrame(right, padding=6)
        individual.pack(fill="x")
        individual.columnconfigure(0, weight=1)
        individual.columnconfigure(1, weight=1)
        self._headers(individual)
        for row, (label, flush_name, contrast_name) in enumerate(INDIVIDUAL_ROWS, start=1):
            self._pair_row(individual, row, label, flush_name, contrast_name, width=PAIR_BUTTON_WIDTH)

    @staticmethod
    def _headers(parent, row: int = 0):
        ttk.Label(parent, text="Flush", style="Flush.TLabel").grid(row=row, column=0, padx=4)
        ttk.Label(parent, text="Contrast", style="Contrast.TLabel").grid(row=row, column=1, padx=4)

    def _pair_row(self, parent, row: int, label: str, flush_name: str, contrast_name: str, width: int | None = None):
        ttk.Button(
            parent, text=label, style="Flush.TButton", width=width, command=lambda: self._run(flush_name)
        ).grid(row=row, column=0, padx=2, pady=1, sticky="ew")
        ttk.Button(
            parent, text=label, style="Contrast.TButton", width=width, command=lambda: self._run(contrast_name)
        ).grid(row=row, column=1, padx=2, pady=1, sticky="ew")

    def _run(self, enum_name: str):
        cal_type = getattr(CalibrationType, enum_name)
        self._worker.enqueue(f"SENSOR_CAL {enum_name}", send_sensor_cal(cal_type))

    def set_command_result(self, _label: str, _ok: bool, _text: str) -> None:
        return

    def update_digest(self, _digest) -> None:
        return
