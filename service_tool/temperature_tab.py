import tkinter as tk
from tkinter import ttk

from pycli import BatteryLevel, CommonEnums, PowerSource

from service_tool.widgets import VALUE_WIDTH, HardwareSignalPanel, LiveLabel, LiveValue, short_enum

HeatMaintainerState = CommonEnums.HeatMaintainerState

TEMP_ROWS = (
    ("hm_temp", "HM temp (C)"),
    ("lr_temp", "LR temp (C)"),
    ("hm_state", "HM state"),
)


class TemperatureTab(ttk.Frame):
    def __init__(self, parent):
        super().__init__(parent, padding=8)

        top = ttk.Frame(self)
        top.pack(fill=tk.X, anchor="nw")

        left = ttk.Frame(top)
        left.pack(side=tk.LEFT, fill=tk.Y, padx=(0, 8))
        sides = ttk.LabelFrame(left, text="Heat maintainer / locking ring", padding=8)
        sides.pack(fill=tk.X, pady=(0, 8))
        sensors = ttk.LabelFrame(left, text="FD Sensors", padding=8)
        sensors.pack(fill=tk.X)
        env = ttk.LabelFrame(top, text="Environment", padding=8)
        env.pack(side=tk.LEFT, fill=tk.Y)

        ttk.Label(sides, text="").grid(row=0, column=0, sticky="e", padx=(8, 4), pady=2)
        ttk.Label(sides, text="Flush", style="Flush.TLabel", anchor="center").grid(
            row=0, column=1, sticky="w", padx=4, pady=2
        )
        ttk.Label(sides, text="Contrast", style="Contrast.TLabel", anchor="center").grid(
            row=0, column=2, sticky="w", padx=4, pady=2
        )

        self._flush: dict[str, LiveValue] = {}
        self._contrast: dict[str, LiveValue] = {}
        for i, (key, title) in enumerate(TEMP_ROWS, start=1):
            ttk.Label(sides, text=title).grid(row=i, column=0, sticky="e", padx=(8, 4), pady=2)
            self._flush[key] = LiveValue(sides, i, 1, width=VALUE_WIDTH, style="Flush.TLabel")
            self._contrast[key] = LiveValue(sides, i, 2, width=VALUE_WIDTH, style="Contrast.TLabel")

        self._env = {
            "battery_temp": LiveLabel(env, 0, 0, "Battery temp (C)", width=VALUE_WIDTH),
            "mcu_temp": LiveLabel(env, 1, 0, "MCU temp (C)", width=VALUE_WIDTH),
            "humidity": LiveLabel(env, 2, 0, "MCU humidity (%RH)", width=VALUE_WIDTH),
            "power": LiveLabel(env, 3, 0, "Power source", width=VALUE_WIDTH),
            "battery": LiveLabel(env, 4, 0, "Battery", width=VALUE_WIDTH),
            "battery_pc": LiveLabel(env, 5, 0, "Battery %", width=VALUE_WIDTH),
        }
        self._sensors = {
            "pressure_adc": LiveLabel(sensors, 0, 0, "Pressure ADC J15", width=VALUE_WIDTH),
            "pressure_adc_j16": LiveLabel(sensors, 1, 0, "Pressure ADC J16", width=VALUE_WIDTH),
            "pressure_adc_j17": LiveLabel(sensors, 2, 0, "Pressure ADC J17", width=VALUE_WIDTH),
            "flow_adc": LiveLabel(sensors, 3, 0, "Flow ADC", width=VALUE_WIDTH),
        }

        self._signals = HardwareSignalPanel(self, "Hardware signals", enabled=False)
        self._signals.pack(fill=tk.BOTH, expand=True, pady=(8, 0))

    def update_digest(self, digest) -> None:
        self._flush["hm_temp"].set(f"{digest.temp_flush_hm_x10 / 10:.1f}")
        self._flush["lr_temp"].set(f"{digest.temp_flush_lr_x10 / 10:.1f}")
        self._flush["hm_state"].set(
            short_enum(HeatMaintainerState, digest.flush_hm_state, "HEAT_MAINTAINER_STATE_")
        )
        self._contrast["hm_temp"].set(f"{digest.temp_contrast_hm_x10 / 10:.1f}")
        self._contrast["lr_temp"].set(f"{digest.temp_contrast_lr_x10 / 10:.1f}")
        self._contrast["hm_state"].set(
            short_enum(HeatMaintainerState, digest.contrast_hm_state, "HEAT_MAINTAINER_STATE_")
        )
        self._env["battery_temp"].set(f"{digest.battery_temperature_x10 / 10:.1f}")
        self._env["mcu_temp"].set(f"{digest.temp_mcu_x10 / 10:.1f}")
        self._env["humidity"].set(f"{digest.mcu_relative_humidity_x10 / 10:.1f}")
        self._env["power"].set(short_enum(PowerSource, digest.power_source, "POWER_"))
        self._env["battery"].set(short_enum(BatteryLevel, digest.battery_level, "BATTERY_"))
        self._env["battery_pc"].set(digest.battery_level_pc)
        self._sensors["pressure_adc"].set(digest.pressure_adc)
        self._sensors["pressure_adc_j16"].set(digest.pressure_adc_j16)
        self._sensors["pressure_adc_j17"].set(digest.pressure_adc_j17)
        self._sensors["flow_adc"].set(digest.flow_adc)
        self._signals.set_bitmap(digest.hardware_signal_bitmap)
