from __future__ import annotations

import os
import platform
import queue
import threading
import time
from collections import deque
from contextlib import ExitStack
from datetime import datetime
from typing import Callable, Optional

from serial.tools import list_ports

from cli_motor_controller_bin import BinaryMotorController, DigestLogger
from mcu_tcp_stream import McuTcpStream
from pycli import (
    CalibrationType,
    McuCommandMsg,
    McuResponseMsg,
    McuUsbStream,
    MotorIndex,
    PinchIndex,
    Result,
    ValvePosition,
)
from service_tool.usb_handshake import UsbHandshakeError, UsbHandshakeJournal, UsbRecoveryRequired, shared_handshake_path
from service_tool.usb_stream import SelectedUsbStream

CommandFn = Callable[[BinaryMotorController], object]
DIGEST_PERIOD_S = 0.100
MAX_DIGEST_FAILURES = 5


def _is_mcu_pcdc_port(info) -> bool:
    """True if *info* matches the MCU PCDC port for this OS (McuUsbStream needles)."""
    system = platform.system()
    if system == "Windows":
        return McuUsbStream.MCU_USB_NAME_WINDOWS in (info.description or "")
    if system == "Darwin":
        # Path-only: cu.usbmodem… (PCDC); never cu.usbserial-* (FTDI debug).
        return McuUsbStream.MCU_USB_NAME_MACOS in (info.device or "")
    return McuUsbStream.MCU_USB_NAME_LINUX in (info.description or "")


def get_ports_by_name(name: str) -> list[str]:
    ports = []
    for info in sorted(list_ports.comports(), key=lambda item: item.device):
        if name in (info.description or ""):
            ports.append(info.device)
    return ports


def list_serial_ports(name: str = "") -> list[str]:
    """List MCU PCDC ports for this OS. Non-empty *name* further filters by description."""
    ports = []
    for info in sorted(list_ports.comports(), key=lambda item: item.device):
        if not _is_mcu_pcdc_port(info):
            continue
        if name and name not in (info.description or ""):
            continue
        label = info.device
        if info.description:
            label = f"{info.device}  ({info.description})"
        ports.append(label)
    return ports


def port_device(label: str) -> str:
    return label.split("  (", 1)[0].strip()


def detect_usb_mcu_port() -> str:
    """Return the first USB Serial Device MCU port, or raise if none are present."""
    ports = list_serial_ports()
    if not ports:
        raise ValueError("No MCU USB Serial Device found. Connect the MCU USB port and retry.")
    return port_device(ports[0])


def detect_usb_debug_port() -> str:
    """Return the NGCT FTDI debug port, or raise if it cannot be resolved.

    Propagates ``ValueError`` from ``find_mcu_debug_port`` when D2XX sees NGCT
    but no VCP node correlates. Empty string becomes the generic missing-port
    message.
    """
    device = BinaryMotorController.find_mcu_debug_port()
    if not device:
        raise ValueError("No MCU FTDI NGCT debug port found. Connect the debug cable and retry.")
    return device


def preflight_usb_ports() -> tuple[str, str]:
    """Resolve MCU + debug USB ports before GUI startup. Raises ValueError if either is missing."""
    return detect_usb_mcu_port(), detect_usb_debug_port()


def _result_text(response) -> str:
    if response is None:
        return "no response"
    result = getattr(response, "result", None)
    if result is None:
        return str(response)
    try:
        return Result.Name(result)
    except Exception:
        return str(result)


def _open_stream(stream_type: str, host: str, port: str | None, output_dir: str):
    if stream_type == "tcp":
        stream = McuTcpStream()
        tcp_port = McuTcpStream.DEFAULT_PORT if not port else int(port)
        stream.open(host=host or McuTcpStream.DEFAULT_HOST, port=tcp_port)
        return stream

    if stream_type != "usb":
        raise ValueError(f"Unsupported transport: {stream_type}")
    if not port:
        port = detect_usb_mcu_port()
    stream = SelectedUsbStream()
    stream.open(port=port, output_dir=output_dir)
    return stream


class DigestWorker:
    def __init__(self, output_root: str, *, handshake_path: str | None = None,
                 shared_handshake_path_override: str | None = None):
        self.output_root = output_root
        self.ui_queue: queue.Queue = queue.Queue()
        self._cmd_lock = threading.Lock()
        self._cmds: deque[tuple[str, CommandFn, int | None]] = deque()
        self._thread: threading.Thread | None = None
        self._debug_thread: threading.Thread | None = None
        self._debug_stream = None
        self._debug_write_lock = threading.Lock()
        self._debug_log_file = None
        self._debug_log_lock = threading.Lock()
        self._stop = threading.Event()
        self._cli: BinaryMotorController | None = None
        self._session = 0
        self._stream_type: str | None = None
        self._ready_session: int | None = None
        self._service_mode_verified = False
        self._handshake_journal = UsbHandshakeJournal(handshake_path)
        self._shared_handshake_path_override = shared_handshake_path_override
        self._handshake_path_override = handshake_path
        self._recovery_attestation = None
        self._rotate_digest_log = False

    @property
    def connected(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def enqueue(self, label: str, fn: CommandFn, urgent: bool = False) -> None:
        with self._cmd_lock:
            if urgent:
                self._cmds.appendleft((label, fn, None))
            else:
                self._cmds.append((label, fn, None))

    @property
    def session(self) -> int:
        with self._cmd_lock:
            return self._session

    @property
    def service_mode_verified(self) -> bool:
        with self._cmd_lock:
            return self._service_mode_verified and self._ready_session == self._session and not self._stop.is_set()

    def hardware_session_active(self, session: int) -> bool:
        with self._cmd_lock:
            return (session == self._session and self._stream_type == "usb"
                    and self._ready_session == session and not self._stop.is_set())

    def enqueue_hardware(self, session: int, fn: CommandFn) -> bool:
        with self._cmd_lock:
            if (session != self._session or self._stream_type != "usb"
                    or self._ready_session != session or self._stop.is_set()):
                return False
            self._cmds.append(("hardware", fn, session))
            return True

    def connect(self, stream_type: str, host: str, port: str | None, debug_port: str | None = None) -> None:
        if self.connected:
            raise RuntimeError("Already connected")
        if stream_type not in ("usb", "tcp"):
            raise ValueError(f"Unsupported transport: {stream_type}")
        if stream_type == "usb":
            port = (port.strip() if isinstance(port, str) and port.strip() else detect_usb_mcu_port())
            if isinstance(debug_port, str) and debug_port.strip():
                debug_port = debug_port.strip()
            else:
                debug_port = None
        with self._cmd_lock:
            self._session += 1
            session = self._session
            self._stream_type = stream_type
            self._ready_session = None
            self._service_mode_verified = False
            self._stop.clear()
            attestation = self._recovery_attestation
            self._recovery_attestation = None
        self._thread = threading.Thread(
            target=self._run,
            args=(stream_type, host, port, debug_port, session, attestation),
            name="digest-worker",
            daemon=True,
        )
        self._thread.start()

    def attest_usb_recovery(self, token) -> None:
        with self._cmd_lock:
            self._recovery_attestation = token

    def request_disconnect(self) -> None:
        with self._cmd_lock:
            self._stop.set()
            self._session += 1
            self._stream_type = None
            self._ready_session = None
            self._service_mode_verified = False
            self._recovery_attestation = None
            self._rotate_digest_log = False
            self._cmds.clear()

    def disconnect(self) -> None:
        self.request_disconnect()
        thread = self._thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=2.0)
        self._stop_debug_stream()

    def send_debug_text(self, text: str) -> None:
        command = text.rstrip("\r\n")
        payload = (command + "\r").encode("utf-8")
        with self._debug_write_lock:
            stream = self._debug_stream
            if stream is None:
                raise RuntimeError("Debug stream is not open")
            stream.write(payload, len(payload))
        self._write_debug_console_log(f"TX: {command}\n")

    def new_digest_file(self) -> None:
        """Close the current live DIGEST CSV (if any) and open a new stamped file."""
        with self._cmd_lock:
            self._rotate_digest_log = True

    def _pop_command(self) -> Optional[tuple[str, CommandFn, int | None]]:
        with self._cmd_lock:
            if not self._cmds:
                return None
            return self._cmds.popleft()

    def _clear_commands(self) -> None:
        with self._cmd_lock:
            self._cmds.clear()

    def _run(self, stream_type: str, host: str, port: str | None, debug_port: str | None,
             session: int, attestation) -> None:
        stream = None
        logger: DigestLogger | None = None
        cli: BinaryMotorController | None = None
        handshake_lock = ExitStack()
        try:
            if stream_type == "usb":
                shared_path = self._shared_handshake_path_override
                if shared_path is None:
                    shared_path = (os.fspath(self._handshake_path_override) + ".shared" if self._handshake_path_override
                                   else shared_handshake_path())
                shared_journal = UsbHandshakeJournal(shared_path)
                if os.path.normcase(os.path.realpath(shared_journal.path)) == os.path.normcase(
                        os.path.realpath(self._handshake_journal.path)):
                    raise UsbHandshakeError("Machine-wide and shared-register handshake stores must differ.")
                handshake_lock.enter_context(self._handshake_journal.locked())
                handshake_lock.enter_context(shared_journal.locked())
                states = (self._handshake_journal.pending(), shared_journal.pending())
                pending = tuple(state[0] for state in states)
                if any(pending) and pending != attestation:
                    ports = ", ".join(dict.fromkeys(state[1] for state in states if state[0] is not None))
                    raise UsbRecoveryRequired(pending, ports)
            os.makedirs(self.output_root, exist_ok=True)
            stream = _open_stream(stream_type, host, port, self.output_root)
            cli = BinaryMotorController(self.output_root, stream)
            self._cli = cli

            with self._cmd_lock:
                cancelled = session != self._session or self._stop.is_set()
            if cancelled:
                handshake_lock.close()
                self._close(cli, stream, logger)
                self._cli = None
                return
            svc = McuCommandMsg.SET_SERVICE_MODE_Command()
            svc.enable = True
            if stream_type == "usb":
                approved = attestation if isinstance(attestation, tuple) and len(attestation) == 2 else (None, None)
                marker = self._handshake_journal.begin(port, approved[0])
                shared_marker = shared_journal.begin(port, approved[1])
            try:
                response = cli.send_set_service_mode(svc)
            except Exception as exc:
                if stream_type == "usb":
                    self._uncertain_service_handshake(f"SET_SERVICE_MODE transport error: {exc}")
                raise
            print("SET_SERVICE_MODE response: ", response)
            typed = (response is not None and type(getattr(response, "result", None)) is int
                     and isinstance(getattr(response, "data", None), McuResponseMsg.SET_SERVICE_MODE_Response))
            # Any typed SET_SERVICE_MODE reply is a sync boundary; only RESULT_OK means service mode is on.
            if stream_type == "usb" and not typed:
                self._uncertain_service_handshake(
                    f"SET_SERVICE_MODE returned a missing or unexpected response ({_result_text(response)})"
                )
                raise RuntimeError("USB service-mode response was ambiguous; recovery is required")
            if stream_type == "usb":
                self._handshake_journal.complete(marker)
                shared_journal.complete(shared_marker)
            handshake_lock.close()
            verified = typed and response.result == Result.RESULT_OK
            boundary_only = stream_type == "usb" and typed and not verified

            with self._cmd_lock:
                ready = session == self._session and not self._stop.is_set()
                if ready and (verified or boundary_only):
                    self._ready_session = session
                    self._service_mode_verified = verified
            if not ready:
                self._close(cli, stream, logger)
                self._cli = None
                return
            mode = ("Service mode verified." if verified else
                    f"Service mode unavailable ({_result_text(response)}); Hardware Info enabled using "
                    "the response as a synchronization boundary only." if boundary_only else
                    f"Service mode unavailable ({_result_text(response)}); Hardware Info disabled.")
            endpoint = port if stream_type == "usb" else f"{host or McuTcpStream.DEFAULT_HOST}:{port or McuTcpStream.DEFAULT_PORT}"
            self.ui_queue.put(("status", True, f"Connected ({stream_type} {endpoint}). {mode}", session))
            self._start_debug_stream(cli, stream_type, host, port, debug_port)
        except Exception as exc:
            handshake_lock.close()
            with self._cmd_lock:
                if self._ready_session == session:
                    self._ready_session = None
            self._clear_commands()
            self.ui_queue.put(("status", False, f"Connect failed: {exc}", session))
            if isinstance(exc, UsbRecoveryRequired):
                self.ui_queue.put(("usb_recovery_required", session, exc.token, exc.port))
            self._close(cli, stream, logger)
            self._cli = None
            return

        failures = 0
        next_digest = time.monotonic()
        try:
            while not self._stop.is_set():
                item = self._pop_command()
                if item is not None:
                    label, fn, command_session = item
                    try:
                        if command_session is not None and not self.hardware_session_active(command_session):
                            continue
                        result = fn(cli)
                        if command_session is not None:
                            if getattr(result, "quarantine_session", False):
                                self.request_disconnect()
                                self.ui_queue.put(("hardware_quarantine", command_session, self.session, result))
                                continue
                            if not self.hardware_session_active(command_session):
                                print(f"Hardware operation completed after disconnect: {result}")
                            self.ui_queue.put(("hardware_result", command_session, result))
                        else:
                            self.ui_queue.put(("command_result", label, True, str(result)))
                    except Exception as exc:
                        if command_session is not None:
                            self.request_disconnect()
                            self.ui_queue.put(("hardware_quarantine_error", command_session, self.session, str(exc)))
                        else:
                            self.ui_queue.put(("command_result", label, False, f"{label}: {exc}"))

                if self._stop.is_set():
                    break
                now = time.monotonic()
                if now >= next_digest:
                    digest = cli.update_digest(retry_on_error=0)
                    if digest is None:
                        failures += 1
                        if failures >= MAX_DIGEST_FAILURES:
                            raise RuntimeError("DIGEST failed repeatedly; connection lost")
                    else:
                        failures = 0
                        logger = self._sync_logger(cli, logger)
                        if logger is not None:
                            logger.write(digest)
                        self.ui_queue.put(("digest", digest))
                    next_digest = now + DIGEST_PERIOD_S
                else:
                    time.sleep(0.01)
        except Exception as exc:
            self.ui_queue.put(("status", False, f"Disconnected: {exc}", session))
        finally:
            with self._cmd_lock:
                if self._ready_session == session:
                    self._ready_session = None
            self._clear_commands()
            self._stop_debug_stream()
            self._close(cli, stream, logger)
            self._cli = None
            self.ui_queue.put(("status", False, "Disconnected", session))

    def _uncertain_service_handshake(self, reason: str) -> None:
        # Firmware receives, executes, and responds sequentially on one ordered handler. A typed
        # SET_SERVICE_MODE response is a boundary only under that single-handler/stream assumption. After an
        # ambiguous handshake, a later same-type response cannot be correlated without a request ID.
        with self._cmd_lock:
            self._ready_session = None
        self.ui_queue.put((
            "hardware_handshake_uncertain",
            f"{reason}. The durable USB recovery marker remains set. Power-cycle the original MCU, "
            "inspect and reconcile the register, then reconnect and explicitly attest recovery. "
            "Reconnecting or restarting without the reset does not establish a safe boundary.",
        ))

    def _start_debug_stream(self, cli: BinaryMotorController, stream_type: str, host: str,
                            binary_port: str | None, debug_port: str | None) -> None:
        try:
            if stream_type == "tcp":
                tcp_binary = McuTcpStream.DEFAULT_PORT if not binary_port else int(binary_port)
                debug_port = str(tcp_binary + 1) if not debug_port else debug_port
            elif stream_type == "usb" and not debug_port:
                debug_port = detect_usb_debug_port()
            self._debug_stream = cli.open_debug_stream(
                stream_type, host, debug_port, output_dir=cli.get_output_dir()
            )
        except Exception as exc:
            self._debug_stream = None
            self.ui_queue.put(("debug", f"[debug stream not open] {exc}\n"))
            return
        try:
            self._debug_stream.set_read_timeout(0.05)
        except Exception:
            pass
        log_path = self._open_debug_console_log(cli.get_output_dir())
        if log_path:
            self.ui_queue.put(("debug_log", log_path))
        self._debug_thread = threading.Thread(
            target=self._debug_reader,
            name="debug-port-reader",
            daemon=True,
        )
        self._debug_thread.start()

    def _open_debug_console_log(self, output_dir: str | None) -> str | None:
        self._close_debug_console_log()
        if not output_dir:
            return None
        try:
            os.makedirs(output_dir, exist_ok=True)
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            name = f"mcu_debug_console_{stamp}.log"
            path = os.path.join(output_dir, name)
            suffix = 1
            while os.path.exists(path):
                name = f"mcu_debug_console_{stamp}_{suffix}.log"
                path = os.path.join(output_dir, name)
                suffix += 1
            with self._debug_log_lock:
                # newline="" keeps MCU \r\n bytes intact on Windows.
                self._debug_log_file = open(path, "a", encoding="utf-8", newline="")
            return path
        except Exception as exc:
            self.ui_queue.put(("debug", f"[debug console log not open] {exc}\n"))
            return None

    def _write_debug_console_log(self, text: str) -> None:
        if not text:
            return
        with self._debug_log_lock:
            log_file = self._debug_log_file
            if log_file is None:
                return
            try:
                log_file.write(text)
                log_file.flush()
            except Exception:
                pass

    def _close_debug_console_log(self) -> None:
        with self._debug_log_lock:
            log_file, self._debug_log_file = self._debug_log_file, None
        if log_file is not None:
            try:
                log_file.close()
            except Exception:
                pass

    def _debug_reader(self) -> None:
        stream = self._debug_stream
        failures = 0
        while not self._stop.is_set() and stream is not None:
            try:
                # Timeout-based chunk read. Do not poll get_bytes_available():
                # TCP MSG_PEEK plus a leftover socket timeout can report 0 forever
                # while bytes are still in the receive buffer.
                data = stream.read(4096, wanted_exception_on_error=False)
                failures = 0
                if data:
                    text = data.decode("utf-8", errors="replace")
                    self._write_debug_console_log(text)
                    self.ui_queue.put(("debug", text))
            except Exception as exc:
                if self._stop.is_set():
                    break
                failures += 1
                if failures == 1 or failures % 40 == 0:
                    self.ui_queue.put(("debug", f"[debug read error] {exc}\n"))
                time.sleep(0.05)

    def _join_debug_reader(self) -> None:
        thread = self._debug_thread
        self._debug_thread = None
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=2.0)

    def _stop_debug_stream(self) -> None:
        self._join_debug_reader()
        with self._debug_write_lock:
            stream = self._debug_stream
            self._debug_stream = None
        if stream is not None:
            try:
                stream.close()
            except Exception:
                pass
        self._close_debug_console_log()

    def _sync_logger(self, cli: BinaryMotorController, logger: DigestLogger | None) -> DigestLogger | None:
        with self._cmd_lock:
            rotate = self._rotate_digest_log
            if rotate:
                self._rotate_digest_log = False
        if rotate and logger is not None:
            try:
                logger.close()
            except Exception:
                pass
            logger = None
        if logger is None:
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            name = f"digest-live-{stamp}.csv"
            path = cli.get_output_full_path(name)
            suffix = 1
            while os.path.exists(path):
                name = f"digest-live-{stamp}-{suffix}.csv"
                path = cli.get_output_full_path(name)
                suffix += 1
            logger = DigestLogger(path)
            try:
                logger.flush()
            except Exception:
                pass
            self.ui_queue.put(("digest_log", path))
        return logger

    @staticmethod
    def _close(cli, stream, logger) -> None:
        if logger is not None:
            try:
                logger.close()
            except Exception:
                pass
        if stream is not None:
            try:
                stream.close()
            except Exception:
                pass
        del cli


def send_fill(motor: MotorIndex, volume_x10: int, speed_x10: int) -> CommandFn:
    def _fn(cli: BinaryMotorController):
        cmd = McuCommandMsg.FILL_Command()
        cmd.motor = motor
        cmd.volume_x10 = volume_x10
        cmd.speed_x10 = speed_x10
        cmd.auto_load_purge_volume_x10 = 0
        return _result_text(cli.send_fill(cmd))
    return _fn


def send_find_plunger(motor: MotorIndex) -> CommandFn:
    def _fn(cli: BinaryMotorController):
        cmd = McuCommandMsg.FIND_PLUNGER_Command()
        cmd.motor = motor
        return _result_text(cli.send_find_plunger(cmd))
    return _fn


def send_disengage(motor: MotorIndex) -> CommandFn:
    def _fn(cli: BinaryMotorController):
        cmd = McuCommandMsg.DISENGAGE_Command()
        cmd.motor = motor
        return _result_text(cli.send_disengage(cmd))
    return _fn


def send_piston(motor: MotorIndex, volume_x10: int, speed_x10: int) -> CommandFn:
    def _fn(cli: BinaryMotorController):
        cmd = McuCommandMsg.PISTON_Command()
        cmd.motor = motor
        cmd.volume_x10 = volume_x10
        cmd.speed_x10 = speed_x10
        return _result_text(cli.send_piston(cmd))
    return _fn


def send_prime(motor: MotorIndex, volume_x10: int, speed_x10: int) -> CommandFn:
    def _fn(cli: BinaryMotorController):
        cmd = McuCommandMsg.PRIME_Command()
        cmd.motor = motor
        cmd.volume_x10 = volume_x10
        cmd.speed_x10 = speed_x10
        return _result_text(cli.send_prime(cmd))
    return _fn


def send_purge(motor: MotorIndex) -> CommandFn:
    def _fn(cli: BinaryMotorController):
        cmd = McuCommandMsg.PURGE_Command()
        cmd.motor = motor
        return _result_text(cli.send_purge(cmd))
    return _fn


def send_stop_motor(motor: MotorIndex = MotorIndex.MOTOR_ALL) -> CommandFn:
    def _fn(cli: BinaryMotorController):
        cmd = McuCommandMsg.STOP_MOTOR_Command()
        cmd.motor = motor
        return _result_text(cli.send_stop_motor(cmd))
    return _fn


def send_fcm_move_one(pinch: PinchIndex, position: ValvePosition) -> CommandFn:
    def _fn(cli: BinaryMotorController):
        return "RESULT_OK" if cli.fcm_move_pv(pinch, position) else "RESULT_FAIL"
    return _fn


def send_fcm_move_all(
    flush_fill: ValvePosition,
    flush_patient: ValvePosition,
    contrast_fill: ValvePosition,
    contrast_patient: ValvePosition,
) -> CommandFn:
    def _fn(cli: BinaryMotorController):
        cmd = McuCommandMsg.FCM_MOVE_Command()
        cmd.flush_fill_pos = flush_fill
        cmd.flush_patient_pos = flush_patient
        cmd.contrast_fill_pos = contrast_fill
        cmd.contrast_patient_pos = contrast_patient
        return _result_text(cli.send_fcm_move(cmd, response_delay=0.1))
    return _fn


def send_fcm_home_cal(pinch: PinchIndex) -> CommandFn:
    def _fn(cli: BinaryMotorController):
        cmd = McuCommandMsg.FCM_HOME_CAL_Command()
        cmd.wanted_flush_fill = pinch in (PinchIndex.PINCH_FLUSH_FILL, PinchIndex.PINCH_ALL)
        cmd.wanted_flush_patient = pinch in (PinchIndex.PINCH_FLUSH_PATIENT, PinchIndex.PINCH_ALL)
        cmd.wanted_contrast_fill = pinch in (PinchIndex.PINCH_CONTRAST_FILL, PinchIndex.PINCH_ALL)
        cmd.wanted_contrast_patient = pinch in (PinchIndex.PINCH_CONTRAST_PATIENT, PinchIndex.PINCH_ALL)
        return _result_text(cli.send_fcm_home_cal(cmd))
    return _fn


def send_fcm_step(pinch: PinchIndex, steps: int) -> CommandFn:
    def _fn(cli: BinaryMotorController):
        cmd = McuCommandMsg.FCM_STEP_Command()
        cmd.pinched_index = pinch
        cmd.steps = steps
        return _result_text(cli.send_fcm_step(cmd))
    return _fn


def send_sensor_cal(cal_type: CalibrationType) -> CommandFn:
    def _fn(cli: BinaryMotorController):
        cmd = McuCommandMsg.SENSOR_CAL_Command()
        cmd.calibration_type = cal_type
        return _result_text(cli.send_sensor_cal(cmd))
    return _fn


def send_inject_arm(command) -> CommandFn:
    def _fn(cli: BinaryMotorController):
        return _result_text(cli.send_inject_arm(command, response_delay=1))
    return _fn


def send_inject_start() -> CommandFn:
    def _fn(cli: BinaryMotorController):
        return _result_text(cli.send_inject_start(McuCommandMsg.INJECT_START_Command()))
    return _fn


def send_inject_hold() -> CommandFn:
    def _fn(cli: BinaryMotorController):
        return _result_text(cli.send_inject_hold(McuCommandMsg.INJECT_HOLD_Command()))
    return _fn


def send_inject_jump() -> CommandFn:
    def _fn(cli: BinaryMotorController):
        return _result_text(cli.send_inject_jump(McuCommandMsg.INJECT_JUMP_Command()))
    return _fn


def send_disarm() -> CommandFn:
    def _fn(cli: BinaryMotorController):
        return _result_text(cli.send_disarm(McuCommandMsg.DISARM_Command()))
    return _fn


def send_debug_string(option: str) -> CommandFn:
    def _fn(cli: BinaryMotorController):
        cmd = McuCommandMsg.DEBUG_STRING_Command()
        cmd.option = option
        return _result_text(cli.send_debug_string(cmd))
    return _fn
