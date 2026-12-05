import tkinter as tk
from tkinter import ttk

from pycli import (
    AdaptiveFlowState,
    InjectCompleteState,
    InjectProgress,
    PlungerState,
    SyringeState,
    SyringeType,
    TubeState,
    ValvePosition,
    ValveState,
)
from pycli import CommonEnums

from service_tool.widgets import (
    CONTRAST_COLOR,
    FLUSH_COLOR,
    VALUE_WIDTH,
    LiveLabel,
    LiveValue,
    short_enum,
)

PresenceState = CommonEnums.PresenceState

STATUS_ROWS = (
    ("volume", "Volume (ml)"),
    ("flow", "Flow (ml/s)"),
    ("speed", "Actual speed (ml/s)"),
    ("syringe_type", "Syringe type"),
    ("syringe", "Syringe state"),
    ("plunger", "Plunger"),
    ("pressure", "Pressure (kPa)"),
    ("pos", "Motor pos"),
    ("motor_pid", "Motor PID"),
    ("motor_current_adc", "Motor current ADC"),
    ("plunger_adc", "Plunger ADC"),
    ("air_speed", "Air speed (ml/s)"),
    ("air_volume", "Air volume (ml)"),
    ("air_pd1_adc", "Air PD1 ADC"),
    ("air_pd2_adc", "Air PD2 ADC"),
    ("tube_state", "Tube state"),
    ("stored_compliance", "Stored compliance"),
    ("phase_compliance", "Phase compliance"),
    ("pv_fill_pos", "PV Fill Pos"),
    ("pv_fill_state", "PV Fill State"),
    ("pv_patient_pos", "PV Patient Pos"),
    ("pv_patient_state", "PV Patient State"),
)


class LivePanel(ttk.Frame):
    def __init__(self, parent):
        super().__init__(parent, padding=8)
        style = ttk.Style()
        style.configure("Flush.TLabel", foreground=FLUSH_COLOR)
        style.configure("Contrast.TLabel", foreground=CONTRAST_COLOR)

        status = ttk.LabelFrame(self, text="Live status", padding=8)
        status.pack(side=tk.LEFT, fill=tk.Y, padx=(0, 8))
        live = ttk.LabelFrame(self, text="Live inject", padding=8)
        live.pack(side=tk.LEFT, fill=tk.Y)

        ttk.Label(status, text="").grid(row=0, column=0, sticky="e", padx=(8, 4), pady=2)
        ttk.Label(status, text="Flush", style="Flush.TLabel", anchor="center").grid(
            row=0, column=1, sticky="w", padx=4, pady=2
        )
        ttk.Label(status, text="Contrast", style="Contrast.TLabel", anchor="center").grid(
            row=0, column=2, sticky="w", padx=4, pady=2
        )

        self._flush: dict[str, LiveValue] = {}
        self._contrast: dict[str, LiveValue] = {}
        for i, (key, title) in enumerate(STATUS_ROWS, start=1):
            ttk.Label(status, text=title).grid(row=i, column=0, sticky="e", padx=(8, 4), pady=2)
            self._flush[key] = LiveValue(status, i, 1, width=VALUE_WIDTH, style="Flush.TLabel")
            self._contrast[key] = LiveValue(status, i, 2, width=VALUE_WIDTH, style="Contrast.TLabel")

        self._live = {
            "time": LiveLabel(live, 0, 0, "time_in_ms", width=VALUE_WIDTH),
            "progress": LiveLabel(live, 1, 0, "Progress", width=VALUE_WIDTH),
            "phase": LiveLabel(live, 2, 0, "Phase", width=VALUE_WIDTH),
            "complete": LiveLabel(live, 3, 0, "Complete", width=VALUE_WIDTH),
            "phase_time": LiveLabel(live, 4, 0, "Phase time (ms)", width=VALUE_WIDTH),
            "delivered_time": LiveLabel(live, 5, 0, "Delivered time (ms)", width=VALUE_WIDTH),
            "expected_vol": LiveLabel(live, 6, 0, "Expected vol (ml)", width=VALUE_WIDTH),
            "delivered_vol": LiveLabel(live, 7, 0, "Delivered vol (ml)", width=VALUE_WIDTH),
            "contrast_vol": LiveLabel(live, 8, 0, "Contrast delivered (ml)", width=VALUE_WIDTH),
            "flush_vol": LiveLabel(live, 9, 0, "Flush delivered (ml)", width=VALUE_WIDTH),
            "inject_p": LiveLabel(live, 10, 0, "Inject pressure (kPa)", width=VALUE_WIDTH),
            "contrast_p": LiveLabel(live, 11, 0, "Contrast pressure (kPa)", width=VALUE_WIDTH),
            "flush_p": LiveLabel(live, 12, 0, "Flush pressure (kPa)", width=VALUE_WIDTH),
            "adaptive_flow": LiveLabel(live, 13, 0, "Adaptive flow", width=VALUE_WIDTH),
            "inject_flow": LiveLabel(live, 14, 0, "Inject flow (ml/s)", width=VALUE_WIDTH),
            "primed": LiveLabel(live, 15, 0, "Primed", width=VALUE_WIDTH),
            "prevent_backflow": LiveLabel(live, 16, 0, "Prevent backflow", width=VALUE_WIDTH),
            "prime_cap_tube": LiveLabel(live, 17, 0, "Prime cap tube", width=VALUE_WIDTH),
            "distal_end": LiveLabel(live, 18, 0, "Distal end", width=VALUE_WIDTH),
        }

    def update_digest(self, digest) -> None:
        self._update_side(
            self._flush,
            digest.flush_volume_x10, digest.flush_flow_x100, digest.flush_actual_speed_x100,
            digest.flush_syringe_type, digest.flush_syringe_state, digest.flush_plunger_state,
            digest.flush_pressure_kpa, digest.flush_motor_pos,
            digest.flush_motor_pid, digest.flush_motor_current_adc, digest.flush_plunger_adc,
            digest.flush_air_speed_x100, digest.flush_air_volume_x100,
            digest.flush_air_pd1_adc, digest.flush_air_pd2_adc, digest.flush_tube_state,
            digest.flush_stored_compliance, digest.flush_phase_compliance,
            digest.flush_fill_valve_pos, digest.flush_fill_valve_state,
            digest.flush_patient_valve_pos, digest.flush_patient_valve_state,
        )
        self._update_side(
            self._contrast,
            digest.contrast_volume_x10, digest.contrast_flow_x100, digest.contrast_actual_speed_x100,
            digest.contrast_syringe_type, digest.contrast_syringe_state, digest.contrast_plunger_state,
            digest.contrast_pressure_kpa, digest.contrast_motor_pos,
            digest.contrast_motor_pid, digest.contrast_motor_current_adc, digest.contrast_plunger_adc,
            digest.contrast_air_speed_x100, digest.contrast_air_volume_x100,
            digest.contrast_air_pd1_adc, digest.contrast_air_pd2_adc, digest.contrast_tube_state,
            digest.contrast_stored_compliance, digest.contrast_phase_compliance,
            digest.contrast_fill_valve_pos, digest.contrast_fill_valve_state,
            digest.contrast_patient_valve_pos, digest.contrast_patient_valve_state,
        )
        self._live["time"].set(digest.time_in_ms)
        self._live["progress"].set(short_enum(InjectProgress, digest.inject_progress, "INJECT_PROGRESS_"))
        self._live["phase"].set(digest.inject_phase)
        self._live["complete"].set(short_enum(InjectCompleteState, digest.inject_complete_state, "INJECT_COMPLETE_STATE_"))
        self._live["phase_time"].set(digest.inject_phase_time_ms)
        self._live["delivered_time"].set(digest.inject_phase_time_delivered_ms)
        self._live["expected_vol"].set(f"{digest.inject_phase_expected_volume_x10 / 10:.1f}")
        self._live["delivered_vol"].set(f"{digest.inject_phase_volume_delivered_x10 / 10:.1f}")
        self._live["contrast_vol"].set(f"{digest.inject_phase_contrast_volume_delivered_x10 / 10:.1f}")
        self._live["flush_vol"].set(f"{digest.inject_phase_flush_volume_delivered_x10 / 10:.1f}")
        self._live["inject_p"].set(digest.inject_pressure_kpa)
        self._live["contrast_p"].set(digest.contrast_pressure_kpa)
        self._live["flush_p"].set(digest.flush_pressure_kpa)
        self._live["adaptive_flow"].set(short_enum(AdaptiveFlowState, digest.inject_adaptive_flow, "AF_"))
        self._live["inject_flow"].set(f"{digest.inject_flow_x10 / 10:.1f}")
        self._live["primed"].set(bool(digest.is_primed))
        self._live["prevent_backflow"].set(bool(digest.is_prevent_backflow))
        self._live["prime_cap_tube"].set(short_enum(TubeState, digest.prime_cap_tube_state, "TUBE_STATE_"))
        self._live["distal_end"].set(short_enum(PresenceState, digest.distal_end_state, "PRESENCE_"))

    @staticmethod
    def _update_side(
        labels, volume_x10, flow_x100, speed_x100, syringe_type, syringe, plunger, pressure, pos,
        motor_pid, motor_current_adc, plunger_adc,
        air_speed_x100, air_volume_x100, air_pd1_adc, air_pd2_adc, tube_state,
        stored_compliance, phase_compliance,
        fill_pos, fill_state, patient_pos, patient_state,
    ):
        labels["volume"].set(f"{volume_x10 / 10:.1f}")
        labels["flow"].set(f"{flow_x100 / 100:.2f}")
        labels["speed"].set(f"{speed_x100 / 100:.2f}")
        labels["syringe_type"].set(short_enum(SyringeType, syringe_type, "SYRINGE_"))
        labels["syringe"].set(short_enum(SyringeState, syringe, "SYRINGE_STATE_"))
        labels["plunger"].set(short_enum(PlungerState, plunger, "PLUNGER_"))
        labels["pressure"].set(pressure)
        labels["pos"].set(pos)
        labels["motor_pid"].set(motor_pid)
        labels["motor_current_adc"].set(motor_current_adc)
        labels["plunger_adc"].set(plunger_adc)
        labels["air_speed"].set(f"{air_speed_x100 / 100:.2f}")
        labels["air_volume"].set(f"{air_volume_x100 / 100:.2f}")
        labels["air_pd1_adc"].set(air_pd1_adc)
        labels["air_pd2_adc"].set(air_pd2_adc)
        labels["tube_state"].set(short_enum(TubeState, tube_state, "TUBE_STATE_"))
        labels["stored_compliance"].set(stored_compliance)
        labels["phase_compliance"].set(phase_compliance)
        labels["pv_fill_pos"].set(short_enum(ValvePosition, fill_pos, "VALVE_POSITION_"))
        labels["pv_fill_state"].set(short_enum(ValveState, fill_state, "VALVE_STATE_"))
        labels["pv_patient_pos"].set(short_enum(ValvePosition, patient_pos, "VALVE_POSITION_"))
        labels["pv_patient_state"].set(short_enum(ValveState, patient_state, "VALVE_STATE_"))
