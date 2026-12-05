import tkinter as tk
from tkinter import ttk

from pycli import ARG_VOLUME_TO_MAX, MotorIndex

from service_tool.digest_worker import (
    DigestWorker,
    send_disengage,
    send_fill,
    send_find_plunger,
    send_piston,
    send_prime,
    send_purge,
    send_stop_motor,
)

MOTOR_COLUMNS = (
    ("Flush", MotorIndex.MOTOR_FLUSH, "Flush.TButton", "Flush.TLabel"),
    ("Contrast", MotorIndex.MOTOR_CONTRAST, "Contrast.TButton", "Contrast.TLabel"),
    ("All", MotorIndex.MOTOR_ALL, "Motor.TButton", "Motor.TLabel"),
)

VOLUME_MIN = 0.0
VOLUME_MAX = 200.0
SPEED_MIN = 0.1
SPEED_MAX = 10.0


class MotorTab(ttk.Frame):
    def __init__(self, parent, worker: DigestWorker):
        super().__init__(parent, padding=8)
        self._worker = worker
        self._configure_styles()

        self._volume = tk.StringVar(value="50.0")
        self._speed = tk.StringVar(value="4.0")
        self._max_volume = tk.BooleanVar(value=False)
        self._volume_scale_var = tk.DoubleVar(value=50.0)
        self._speed_scale_var = tk.DoubleVar(value=4.0)
        self._syncing = False

        row = ttk.Frame(self)
        row.pack(side=tk.TOP, anchor=tk.NW)

        controls = ttk.LabelFrame(row, text="Commands", padding=8)
        controls.pack(side=tk.LEFT)

        tk.Button(
            controls,
            text="⏹ Stop",
            command=self._on_stop_motor,
            bg="#e53935",
            fg="white",
            activebackground="#c62828",
            activeforeground="white",
            font=("Segoe UI", 10, "bold"),
            relief=tk.RAISED,
            bd=2,
        ).grid(row=0, column=0, columnspan=3, sticky="nsew", padx=2, pady=(0, 4), ipady=6)

        for col, (title, _motor, _btn_style, label_style) in enumerate(MOTOR_COLUMNS):
            ttk.Label(controls, text=title, style=label_style, anchor="center").grid(
                row=1, column=col, sticky="ew", padx=4, pady=(8, 4)
            )
            controls.columnconfigure(col, weight=1)

        actions = (
            ("⏏ Disengage", self._on_disengage),
            ("🔎 Find Plunger", self._on_find_plunger),
            ("Purge", self._on_purge),
            ("📥 Fill", self._on_fill),
            ("💧 Prime", self._on_prime),
            ("⬆ UP", self._on_piston),
            ("⬇ DOWN", self._on_piston_down),
        )
        for action_row, (label, handler) in enumerate(actions, start=2):
            for col, (_title, motor, btn_style, _label_style) in enumerate(MOTOR_COLUMNS):
                ttk.Button(
                    controls, text=label, style=btn_style,
                    command=lambda m=motor, h=handler: h(m),
                ).grid(row=action_row, column=col, sticky="nsew", padx=2, pady=1)

        volume_holder, volume_strip, self._volume_entry, self._volume_scale = self._build_value_strip(
            row,
            title="Volume(ml)",
            string_var=self._volume,
            scale_var=self._volume_scale_var,
            from_=VOLUME_MAX,
            to=VOLUME_MIN,
            trough="#c5d8f5",
            active="#1e4fa0",
            show_max=True,
        )
        speed_holder, speed_strip, self._speed_entry, self._speed_scale = self._build_value_strip(
            row,
            title="Speed(ml/s)",
            string_var=self._speed,
            scale_var=self._speed_scale_var,
            from_=SPEED_MAX,
            to=SPEED_MIN,
            trough="#c8e6d0",
            active="#1a7a3a",
            show_max=False,
        )

        self._max_volume.trace_add("write", lambda *_: self._on_max_volume_changed())
        self.update_idletasks()
        height = controls.winfo_reqheight()
        for holder, strip in ((volume_holder, volume_strip), (speed_holder, speed_strip)):
            # pack_propagate(False) without width collapses the strip; lock both axes.
            width = max(strip.winfo_reqwidth(), holder.winfo_reqwidth())
            holder.configure(width=width, height=height)
            holder.pack_propagate(False)

    def _build_value_strip(
        self,
        parent,
        *,
        title: str,
        string_var: tk.StringVar,
        scale_var: tk.DoubleVar,
        from_: float,
        to: float,
        trough: str,
        active: str,
        show_max: bool,
    ):
        # Plain tk.Frame owns size; ttk widgets often ignore width/height.
        holder = tk.Frame(parent)
        holder.pack(side=tk.LEFT, padx=(8, 0))

        strip = ttk.LabelFrame(holder, text=title, padding=6)
        strip.pack(fill=tk.BOTH, expand=True)

        entry = ttk.Entry(strip, textvariable=string_var, width=10, justify=tk.CENTER)
        entry.pack(pady=(2, 2))

        if show_max:
            ttk.Checkbutton(strip, text="Max", variable=self._max_volume).pack(anchor=tk.CENTER)

        # Vertical Scale: from_ is top, to is bottom (high value on top).
        scale = tk.Scale(
            strip,
            variable=scale_var,
            from_=from_,
            to=to,
            resolution=0.1,
            orient=tk.VERTICAL,
            showvalue=0,
            width=18,
            sliderlength=22,
            troughcolor=trough,
            activebackground=active,
            highlightthickness=0,
            bd=0,
        )
        scale.pack(fill=tk.Y, expand=True, pady=(4, 0))

        lo, hi = (to, from_) if from_ > to else (from_, to)
        scale_var.trace_add(
            "write",
            lambda *_args, sv=string_var, sc=scale_var: self._on_scale_changed(sv, sc),
        )
        string_var.trace_add(
            "write",
            lambda *_args, sv=string_var, sc=scale_var, a=lo, b=hi: self._on_entry_changed(
                sv, sc, a, b
            ),
        )
        return holder, strip, entry, scale

    def _on_scale_changed(self, string_var: tk.StringVar, scale_var: tk.DoubleVar):
        if self._syncing:
            return
        self._syncing = True
        try:
            string_var.set(f"{scale_var.get():.1f}")
        finally:
            self._syncing = False

    def _on_entry_changed(
        self, string_var: tk.StringVar, scale_var: tk.DoubleVar, lo: float, hi: float
    ):
        if self._syncing:
            return
        try:
            value = float(string_var.get())
        except ValueError:
            return
        if value < lo or value > hi:
            return
        self._syncing = True
        try:
            scale_var.set(value)
        finally:
            self._syncing = False

    def _on_max_volume_changed(self):
        state = tk.DISABLED if self._max_volume.get() else tk.NORMAL
        self._volume_entry.configure(state=state)
        self._volume_scale.configure(state=state)

    @staticmethod
    def _configure_styles():
        style = ttk.Style()
        pad = (6, 8)
        style.configure("Motor.TButton", padding=pad)
        style.configure("Flush.TButton", padding=pad, foreground="#1e4fa0")
        style.configure("Contrast.TButton", padding=pad, foreground="#1a7a3a")
        style.configure("Flush.TLabel", foreground="#1e4fa0")
        style.configure("Contrast.TLabel", foreground="#1a7a3a")
        style.configure("Motor.TLabel")

    def _volume_x10(self) -> int:
        if self._max_volume.get():
            return -1
        return int(round(float(self._volume.get()) * 10))

    def _speed_x10(self) -> int:
        return int(round(float(self._speed.get()) * 10))

    def _on_disengage(self, motor: MotorIndex):
        self._worker.enqueue("DISENGAGE", send_disengage(motor))

    def _on_find_plunger(self, motor: MotorIndex):
        self._worker.enqueue("FIND_PLUNGER", send_find_plunger(motor))

    def _on_purge(self, motor: MotorIndex):
        self._worker.enqueue("PURGE", send_purge(motor))

    def _on_fill(self, motor: MotorIndex):
        # FILL always uses ARG_VOLUME_TO_MAX; Volume/Max UI still apply to Prime/Piston.
        self._worker.enqueue(
            "FILL", send_fill(motor, ARG_VOLUME_TO_MAX, self._speed_x10())
        )

    def _on_piston(self, motor: MotorIndex):
        self._worker.enqueue("PISTON", send_piston(motor, self._volume_x10(), self._speed_x10()))

    def _on_piston_down(self, motor: MotorIndex):
        self._worker.enqueue("PISTON", send_piston(motor, self._volume_x10(), -self._speed_x10()))

    def _on_prime(self, motor: MotorIndex):
        self._worker.enqueue("PRIME", send_prime(motor, self._volume_x10(), self._speed_x10()))

    def _on_stop_motor(self):
        self._worker.enqueue("STOP_MOTOR", send_stop_motor(MotorIndex.MOTOR_ALL), urgent=True)
