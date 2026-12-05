import argparse
import os
import queue
import shutil
import sys
import time
import tkinter as tk
from dataclasses import dataclass
from pathlib import Path
from tkinter import messagebox, ttk

from mcu_tcp_stream import McuTcpStream

from service_tool.alerts_tab import AlertsTab
from service_tool.calibration_tab import CalibrationTab
from service_tool.debug_console_tab import DebugConsoleTab
from service_tool.digest_worker import DigestWorker, preflight_usb_ports
from service_tool.fcm_tab import FcmTab
from service_tool.firmware_upgrade_window import FirmwareUpgradeFrame
from service_tool.hardware_info_tab import HardwareInfoTab
from service_tool.injection_tab import (
    PROTOCOL_LIBRARY_DEFAULT_FILENAME,
    PROTOCOL_LIBRARY_FILENAME,
    InjectionTab,
)
from service_tool.live_panel import LivePanel
from service_tool.motor_tab import MotorTab
from service_tool.plot_tab import (
    PLOT_CONFIG_DEFAULT_FILENAME,
    PLOT_CONFIG_FILENAME,
    PlotTab,
)
from service_tool.serial_allocator import SERIAL_DB_FILENAME, default_db_dir
from service_tool.simulator_tab import SimulatorTab
from service_tool.temperature_tab import TemperatureTab
from pycli import CommonEnums, MCU_CLI_VERSION

MCU_CLI_MINOR_VERSION = CommonEnums.ConstantDefinitions.MCU_CLI_MINOR_VERSION

CLOSE_WARNING_DELAY_S = 5.0
TOOL_VERSION = "0.1.0"
HARDWARE_DEFAULTS_FILENAME = "hardware_info_defaults.json"


@dataclass(frozen=True)
class ConnectionConfig:
    stream_type: str  # "usb" | "tcp"
    host: str = ""
    port: str | None = None
    debug_port: str | None = None

    def summary(self) -> str:
        if self.stream_type == "usb":
            return f"USB {self.port}" + (f" debug {self.debug_port}" if self.debug_port else "")
        host = self.host or McuTcpStream.DEFAULT_HOST
        port = self.port or str(McuTcpStream.DEFAULT_PORT)
        return f"TCP {host}:{port}"


@dataclass(frozen=True)
class LaunchConfig:
    connection: ConnectionConfig
    output_dir: str
    db_dir: str

    @property
    def db_path(self) -> str:
        return os.path.join(self.db_dir, SERIAL_DB_FILENAME)

    @property
    def defaults_path(self) -> str:
        return os.path.join(self.db_dir, HARDWARE_DEFAULTS_FILENAME)

    @property
    def plot_config_path(self) -> str:
        return os.path.join(self.db_dir, PLOT_CONFIG_FILENAME)

    @property
    def protocol_library_path(self) -> str:
        return os.path.join(self.db_dir, PROTOCOL_LIBRARY_FILENAME)


def default_output_dir() -> str:
    return str(Path.home() / "actargo_service_tool" / TOOL_VERSION)


def shared_handshake_sidecar(db_path: str) -> str:
    return os.path.realpath(os.path.abspath(db_path)) + ".service-tool.usb-handshake.sqlite3"


def package_data_path(filename: str) -> Path:
    """Resolve a shipped seed under service_tool/defaults/ (source tree or PyInstaller)."""
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            bundled = Path(meipass) / "service_tool" / "defaults" / filename
            if bundled.is_file():
                return bundled
            legacy = Path(meipass) / "service_tool" / filename
            if legacy.is_file():
                return legacy
    defaults = Path(__file__).resolve().parent / "defaults" / filename
    if defaults.is_file():
        return defaults
    return Path(__file__).with_name(filename)


def _seed_db_file(db_dir: Path, dest_name: str, shipped_name: str) -> None:
    dest = db_dir / dest_name
    if dest.exists():
        return
    shutil.copy2(package_data_path(shipped_name), dest)


def ensure_db_dir(db_dir: str) -> None:
    """Create db_dir and seed hardware / plot / protocol library defaults when missing."""
    path = Path(db_dir)
    os.makedirs(path, exist_ok=True)
    _seed_db_file(path, HARDWARE_DEFAULTS_FILENAME, HARDWARE_DEFAULTS_FILENAME)
    _seed_db_file(path, PLOT_CONFIG_FILENAME, PLOT_CONFIG_DEFAULT_FILENAME)
    _seed_db_file(path, PROTOCOL_LIBRARY_FILENAME, PROTOCOL_LIBRARY_DEFAULT_FILENAME)


def parse_tcp_endpoint(value: str) -> tuple[str, str]:
    host, sep, port_text = value.rpartition(":")
    if not sep or not host.strip() or not port_text.strip():
        raise argparse.ArgumentTypeError(
            f"expected HOST:PORT (example 127.0.0.1:5555), got {value!r}"
        )
    try:
        port = int(port_text, 10)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"TCP port must be an integer: {port_text!r}") from exc
    if not 1 <= port <= 65535:
        raise argparse.ArgumentTypeError(f"TCP port out of range: {port}")
    return host.strip(), str(port)


def parse_args(argv: list[str] | None = None) -> LaunchConfig:
    parser = argparse.ArgumentParser(
        description=f"MCU Service Tool {TOOL_VERSION} (CLI {MCU_CLI_VERSION}.{MCU_CLI_MINOR_VERSION})"
    )
    parser.add_argument(
        "--tcp",
        metavar="HOST:PORT",
        type=parse_tcp_endpoint,
        help="Use TCP mode at HOST:PORT (debug uses PORT+1). Default is USB with auto-detected ports.",
    )
    parser.add_argument(
        "--output_dir",
        type=str,
        default="",
        help=f"Digest/USB log directory. Default: {default_output_dir()}",
    )
    parser.add_argument(
        "--db_dir",
        type=str,
        default="",
        help=f"Serial register, hardware defaults, and plot config directory. Default: {default_db_dir()}",
    )
    args = parser.parse_args(argv)
    output_dir = args.output_dir.strip() or default_output_dir()
    db_dir = args.db_dir.strip() or default_db_dir()
    os.makedirs(output_dir, exist_ok=True)
    ensure_db_dir(db_dir)
    if args.tcp is not None:
        host, port = args.tcp
        connection = ConnectionConfig("tcp", host=host, port=port, debug_port=str(int(port) + 1))
    else:
        mcu_port, debug_port = preflight_usb_ports()
        connection = ConnectionConfig("usb", port=mcu_port, debug_port=debug_port)
    return LaunchConfig(connection, output_dir, db_dir)


class ServiceToolApp:
    def __init__(self, root: tk.Tk, launch: LaunchConfig):
        self.root = root
        self.root.title(f"MCU Service Tool {TOOL_VERSION} (CLI {MCU_CLI_VERSION}.{MCU_CLI_MINOR_VERSION})")
        self.root.resizable(True, True)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self._icon_images = self._apply_app_icon()
        self._launch = launch
        self._connection = launch.connection
        self._output_dir = launch.output_dir
        self._db_dir = launch.db_dir

        self._worker = DigestWorker(
            self._output_dir,
            shared_handshake_path_override=shared_handshake_sidecar(launch.db_path),
        )
        self._connected_type: str | None = None
        self._pending_transport: str | None = None
        self._closing = False
        self._close_started = 0.0
        self._close_warning_shown = False
        self._last_mcu_diagnostic = ""

        self._endpoint = tk.StringVar(value=self._connection.summary())
        self._status = tk.StringVar(value="Disconnected")
        self._build_menubar()
        self._build_status_bar()
        self._build_body()
        self._build_simulator_window()
        self._build_alerts_window()
        self._build_simulate_alert_window()
        self._build_firmware_upgrade_window()
        self._digest_tabs = (
            self._sim, self._live, self._temperature, self._fcm, self._cal, self._alerts,
        )
        self._set_connected(False)
        self._fit_window()
        self._poll_ui()

    def _apply_app_icon(self) -> list[tk.PhotoImage]:
        """Set the window/taskbar icon (wrench + dual-syringe). Keep PhotoImage refs alive."""
        icon_dir = Path(__file__).resolve().parent
        ico = icon_dir / "service_tool_icon.ico"
        if ico.is_file():
            try:
                self.root.iconbitmap(default=str(ico))
            except tk.TclError:
                try:
                    self.root.iconbitmap(str(ico))
                except tk.TclError:
                    pass
        images: list[tk.PhotoImage] = []
        for name in ("service_tool_icon_32.png", "service_tool_icon_64.png", "service_tool_icon.png"):
            path = icon_dir / name
            if path.is_file():
                images.append(tk.PhotoImage(file=str(path)))
        if images:
            self.root.iconphoto(True, *images)
        return images

    def _build_menubar(self):
        menubar = tk.Menu(self.root)
        self.root.config(menu=menubar)

        file_menu = tk.Menu(menubar, tearoff=0)
        menubar.add_cascade(label="File", menu=file_menu)
        file_menu.add_command(label="New digest file", command=self._new_digest_file)
        file_menu.add_separator()
        file_menu.add_command(label="Firmware upgrade", command=self._show_firmware_upgrade)

        self._view_menu = tk.Menu(menubar, tearoff=0)
        menubar.add_cascade(label="View", menu=self._view_menu)
        self._view_menu.add_command(label="View Alerts", command=self._show_alerts)
        self._view_menu.add_command(label="Simulator", command=self._show_simulator, state=tk.DISABLED)
        self._sim_menu_index = 1
        self._view_menu.add_command(label="Simulate Alert", command=self._show_simulate_alert, state=tk.DISABLED)
        self._simulate_alert_menu_index = 2

    def _new_digest_file(self):
        if not self._worker.connected:
            self._status.set("Connect before starting a new digest file")
            return
        self._worker.new_digest_file()
        self._status.set("Starting new digest file…")

    def _build_status_bar(self):
        bar = ttk.Frame(self.root, padding=(8, 4))
        bar.pack(fill=tk.X, side=tk.BOTTOM)
        ttk.Label(bar, textvariable=self._endpoint).pack(side=tk.LEFT, padx=(0, 12))
        ttk.Label(bar, textvariable=self._status).pack(side=tk.LEFT)

    def _build_body(self):
        body = ttk.Frame(self.root)
        body.pack(fill=tk.BOTH, expand=True)

        left = ttk.Frame(body)
        left.pack(side=tk.LEFT, fill=tk.Y, expand=False)
        right = ttk.Frame(body)
        right.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        self._left_nb = ttk.Notebook(left)
        self._left_nb.pack(fill=tk.BOTH, expand=True, padx=(6, 4), pady=(0, 6))
        self._motor = MotorTab(self._left_nb, self._worker)
        self._fcm = FcmTab(self._left_nb, self._worker)
        self._cal = CalibrationTab(self._left_nb, self._worker)
        self._inject = InjectionTab(self._left_nb, self._worker, self._launch.protocol_library_path)
        self._hardware = HardwareInfoTab(
            self._left_nb,
            self._worker,
            defaults_path=self._launch.defaults_path,
            db_path=self._launch.db_path,
        )
        self._plot = PlotTab(
            self._left_nb,
            output_dir=self._output_dir,
            config_path=self._launch.plot_config_path,
        )
        self._left_nb.add(self._motor, text="Motor")
        self._left_nb.add(self._fcm, text="FCM")
        self._left_nb.add(self._cal, text="Calibration")
        self._left_nb.add(self._inject, text="Injection")
        self._left_nb.add(self._hardware, text="Hardware Info")
        self._left_nb.add(self._plot, text="Plot")

        self._right_nb = ttk.Notebook(right)
        self._right_nb.pack(fill=tk.BOTH, expand=True, padx=(0, 6), pady=(0, 6))
        self._live = LivePanel(self._right_nb)
        self._temperature = TemperatureTab(self._right_nb)
        self._debug = DebugConsoleTab(self._right_nb, self._worker)
        self._right_nb.add(self._live, text="Live")
        self._right_nb.add(self._temperature, text="Temperature/Others")
        self._right_nb.add(self._debug, text="Debug Console")
        self._hardware.set_log_sink(self._debug.append_output)

    def _build_simulator_window(self):
        self._sim_win = tk.Toplevel(self.root)
        self._sim_win.title("Simulator")
        self._sim_win.transient(self.root)
        self._sim_win.resizable(True, True)
        self._sim_win.protocol("WM_DELETE_WINDOW", self._hide_simulator)
        self._sim = SimulatorTab(self._sim_win, self._worker)
        self._sim.pack(fill=tk.BOTH, expand=True)
        self._sim_win.update_idletasks()
        sim_w = self._sim_win.winfo_reqwidth()
        sim_h = self._sim_win.winfo_reqheight()
        self._sim_win.minsize(sim_w, sim_h)
        self._sim_win.geometry(f"{sim_w}x{sim_h}")
        self._sim_win.withdraw()

    def _build_alerts_window(self):
        self._alerts_win = tk.Toplevel(self.root)
        self._alerts_win.title("View Alerts")
        self._alerts_win.transient(self.root)
        self._alerts_win.resizable(True, True)
        self._alerts_win.protocol("WM_DELETE_WINDOW", self._hide_alerts)
        self._alerts = AlertsTab(self._alerts_win)
        self._alerts.pack(fill=tk.BOTH, expand=True)
        self._alerts_win.update_idletasks()
        alerts_w = self._alerts_win.winfo_reqwidth()
        alerts_h = self._alerts_win.winfo_reqheight()
        self._alerts_win.minsize(alerts_w, alerts_h)
        self._alerts_win.geometry(f"{alerts_w}x{alerts_h}")
        self._alerts_win.withdraw()

    def _build_simulate_alert_window(self):
        self._simulate_alert_win = tk.Toplevel(self.root)
        self._simulate_alert_win.title("Simulate Alert")
        self._simulate_alert_win.transient(self.root)
        self._simulate_alert_win.resizable(True, True)
        self._simulate_alert_win.protocol("WM_DELETE_WINDOW", self._hide_simulate_alert)
        self._simulate_alert = AlertsTab(self._simulate_alert_win, self._worker, enabled=True)
        self._simulate_alert.pack(fill=tk.BOTH, expand=True)
        self._simulate_alert_win.update_idletasks()
        simulate_w = self._simulate_alert_win.winfo_reqwidth()
        simulate_h = self._simulate_alert_win.winfo_reqheight()
        self._simulate_alert_win.minsize(simulate_w, simulate_h)
        self._simulate_alert_win.geometry(f"{simulate_w}x{simulate_h}")
        self._simulate_alert_win.withdraw()

    def _tcp_session(self) -> bool:
        return self._connected_type == "tcp" and self._worker.connected

    def _update_sim_menu(self):
        if not hasattr(self, "_view_menu"):
            return
        state = tk.NORMAL if self._tcp_session() else tk.DISABLED
        self._view_menu.entryconfig(self._sim_menu_index, state=state)
        self._view_menu.entryconfig(self._simulate_alert_menu_index, state=state)
        if state == tk.DISABLED:
            self._hide_simulator()
            self._hide_simulate_alert()

    def _show_simulator(self):
        self._sim_win.deiconify()
        self._sim_win.lift()
        self._sim_win.focus_force()

    def _hide_simulator(self):
        if hasattr(self, "_sim_win"):
            self._sim_win.withdraw()

    def _show_alerts(self):
        self._alerts_win.deiconify()
        self._alerts_win.lift()
        self._alerts_win.focus_force()
        self._alerts.apply_pending()

    def _hide_alerts(self):
        if hasattr(self, "_alerts_win"):
            self._alerts_win.withdraw()

    def _show_simulate_alert(self):
        self._simulate_alert_win.deiconify()
        self._simulate_alert_win.lift()
        self._simulate_alert_win.focus_force()

    def _hide_simulate_alert(self):
        if hasattr(self, "_simulate_alert_win"):
            self._simulate_alert_win.withdraw()

    def _build_firmware_upgrade_window(self):
        self._fw_win = tk.Toplevel(self.root)
        self._fw_win.title("Firmware upgrade")
        self._fw_win.transient(self.root)
        self._fw_win.resizable(True, True)
        self._fw_win.protocol("WM_DELETE_WINDOW", self._hide_firmware_upgrade)
        self._fw = FirmwareUpgradeFrame(
            self._fw_win,
            prepare_ports=self._prepare_ports_for_firmware_upgrade,
            restore_ports=self._restore_ports_after_firmware_upgrade,
            status_sink=self._status.set,
        )
        self._fw.pack(fill=tk.BOTH, expand=True)
        self._fw_win.update_idletasks()
        fw_w = max(self._fw_win.winfo_reqwidth(), 640)
        fw_h = max(self._fw_win.winfo_reqheight(), 420)
        self._fw_win.minsize(fw_w, fw_h)
        self._fw_win.geometry(f"{fw_w}x{fw_h}")
        self._fw_win.withdraw()

    def _show_firmware_upgrade(self):
        self._fw_win.deiconify()
        self._fw_win.lift()
        self._fw_win.focus_force()

    def _hide_firmware_upgrade(self):
        if hasattr(self, "_fw_win"):
            self._fw_win.withdraw()

    def _prepare_ports_for_firmware_upgrade(self) -> None:
        """Close debug + MCU ports so FTDI D2XX can own NGCT during flash."""
        self._status.set("Firmware upgrade: closing debug and MCU ports…")
        self._set_connected(False)
        if self._worker.connected:
            self._worker.disconnect()
        # Drain any late status messages from the disconnect.
        deadline = time.monotonic() + 3.0
        while self._worker.connected and time.monotonic() < deadline:
            self.root.update_idletasks()
            time.sleep(0.05)
        if self._worker.connected:
            raise RuntimeError("Timed out waiting for Service Tool ports to close")
        self._status.set("Firmware upgrade: ports closed")

    def _restore_ports_after_firmware_upgrade(self) -> None:
        """Reopen MCU + debug ports after flash completes."""
        if self._closing:
            return
        if self._worker.connected:
            self._worker.disconnect()
        conn = self._connection
        if conn.stream_type == "usb":
            mcu_port, debug_port = preflight_usb_ports()
            self._connection = ConnectionConfig("usb", port=mcu_port, debug_port=debug_port)
            self._endpoint.set(self._connection.summary())
        self._status.set("Firmware upgrade: reconnecting…")
        self.auto_connect()

    def _fit_window(self):
        left_sel = self._left_nb.select()
        right_sel = self._right_nb.select()
        min_w = 0
        min_h = 0
        try:
            for left_tab in self._left_nb.tabs():
                self._left_nb.select(left_tab)
                for right_tab in self._right_nb.tabs():
                    self._right_nb.select(right_tab)
                    self.root.update_idletasks()
                    min_w = max(min_w, self.root.winfo_reqwidth())
                    min_h = max(min_h, self.root.winfo_reqheight())
        finally:
            self._left_nb.select(left_sel)
            self._right_nb.select(right_sel)

        self.root.minsize(min_w, min_h)
        self.root.geometry(f"{min_w}x{min_h}")

    def auto_connect(self):
        if self._closing:
            return
        self._status.set(f"Connecting ({self._connection.summary()})...")
        try:
            self._worker.connect(
                self._connection.stream_type,
                self._connection.host,
                self._connection.port,
                self._connection.debug_port,
            )
            self._pending_transport = self._connection.stream_type
        except Exception as exc:
            self._status.set(f"Connect failed: {exc}")

    def _set_connected(self, connected: bool):
        if connected:
            self._connected_type = self._pending_transport
        else:
            self._connected_type = None
        if hasattr(self, "_hardware"):
            self._hardware.set_connection(connected, self._connected_type)
        if hasattr(self, "_sim"):
            self._sim.set_enabled(self._tcp_session())
        self._update_sim_menu()

    def _forward_mcu_diagnostic(self, digest) -> None:
        text = (digest.mcu_diagnostic or "").strip()
        if text == self._last_mcu_diagnostic:
            return
        self._last_mcu_diagnostic = text
        if not text:
            return
        self._debug.append_output(f"MCU diagnostic: {text}\n")

    def _poll_ui(self):
        while True:
            try:
                msg = self._worker.ui_queue.get_nowait()
            except queue.Empty:
                break
            kind = msg[0]
            if self._closing and kind in ("digest", "debug"):
                continue
            if kind == "digest":
                digest = msg[1]
                self._forward_mcu_diagnostic(digest)
                for tab in self._digest_tabs:
                    tab.update_digest(digest)
            elif kind == "command_result":
                _kind, label, ok, text = msg
                prefix = "" if ok else "Error: "
                self._status.set(f"{prefix}{label}: {text}")
                self._cal.set_command_result(label, ok, text)
                self._sim.set_command_result(label, ok, text)
            elif kind == "status":
                _kind, connected, text, session = msg
                if session != self._worker.session:
                    continue
                self._set_connected(connected)
                self._status.set(text)
            elif kind == "hardware_result":
                self._hardware.apply_result(msg[1], msg[2])
            elif kind == "hardware_error":
                self._hardware.apply_error(msg[1], msg[2])
            elif kind == "hardware_handshake_uncertain":
                messagebox.showwarning("USB protocol recovery", msg[1], parent=self.root)
            elif kind == "usb_recovery_required":
                _kind, session, token, original_port = msg
                if session != self._worker.session or self._closing:
                    continue
                approved = messagebox.askyesno(
                    "USB handshake history: operator recovery",
                    f"USB handshake history is unknown or interrupted ({original_port}). An older tool may "
                    "have left a delayed response, and an original MCU may now have a different COM port.\n\n"
                    "Have you physically power-cycled ALL affected ORIGINAL MCUs and inspected and reconciled "
                    "the serial register and affected boards? This tool cannot verify the power cycle.\n\n"
                    "Choose No unless both steps are complete.",
                    default=messagebox.NO, parent=self.root,
                )
                if approved and session == self._worker.session and not self._closing:
                    # Attestation is in-process only; reconnect here — a restart would drop it.
                    self._worker.attest_usb_recovery(token)
                    self._status.set("Recovery attested. Reconnecting...")
                    self.auto_connect()
            elif kind in ("hardware_quarantine", "hardware_quarantine_error"):
                _kind, old_session, disconnected_session, result = msg
                if disconnected_session == self._worker.session:
                    self._set_connected(False)
                    self._status.set("USB hardware session disconnected for reconciliation.")
                if kind == "hardware_quarantine":
                    self._hardware.apply_quarantined_result(old_session, result)
                else:
                    self._hardware.apply_error(old_session, result)
            elif kind == "debug":
                self._debug.append_output(msg[1])
            elif kind == "debug_log":
                self._status.set(f"Debug console log: {msg[1]}")
            elif kind == "digest_log":
                path = msg[1]
                self._status.set(f"DIGEST CSV: {path}")
                if hasattr(self, "_plot"):
                    self._plot.set_csv_path(path)
        if self._closing:
            if not self._worker.connected and self._worker.ui_queue.empty():
                self.root.destroy()
                return
            if not self._close_warning_shown and time.monotonic() - self._close_started >= CLOSE_WARNING_DELAY_S:
                self._close_warning_shown = True
                self._show_close_warning()
        self.root.after(50, self._poll_ui)

    def _show_close_warning(self):
        self._status.set("Still waiting for the worker. Do not terminate; a hardware operation may be in progress.")
        notice = tk.Toplevel(self.root)
        notice.title("Waiting for hardware operation")
        notice.transient(self.root)
        ttk.Label(
            notice,
            text="The worker is still stopping. The window will remain open and responsive until its "
                 "in-flight operation finishes and any hardware outcome is displayed. Do not terminate "
                 "the process: a board write or serial registration may still be in progress.",
            wraplength=460,
            padding=12,
        ).pack()
        ttk.Button(notice, text="OK", command=notice.destroy).pack(pady=(0, 12))

    def _on_close(self):
        if self._closing:
            return
        self._closing = True
        self._close_started = time.monotonic()
        self._worker.request_disconnect()
        self._set_connected(False)
        self._status.set("Closing: waiting for the worker and any in-flight hardware outcome.")


def main(argv: list[str] | None = None):
    try:
        launch = parse_args(argv)
    except SystemExit:
        raise
    except Exception as exc:
        print(f"service_tool: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    print("Output dir:", launch.output_dir)
    print("DB dir:", launch.db_dir)
    root = tk.Tk()
    style = ttk.Style(root)
    if "vista" in style.theme_names():
        style.theme_use("vista")
    app = ServiceToolApp(root, launch)
    app.auto_connect()
    root.mainloop()
