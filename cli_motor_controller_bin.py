import csv
import platform
import time
from datetime import datetime
import os.path
from typing import Optional

import serial
from serial.tools import list_ports

from mcu_tcp_stream import McuTcpStream

# noinspection PyUnusedImports
from pycli import McuCli, NgctCliStream, MotorIndex, Result, HardwareSignal, McuAlert, FcmMotorAlert, McuMotorAlert, \
    SyringeType, PlungerState, SyringeState, MessageToDict, McuResponseMsg, McuCommandMsg, NgctRepeatHandler, \
    NgctCliEncoding, \
    NgctReadError, \
    message_to_dict, \
    McuUsbStream, NgctCliLogger, CommonEnums # for other modules to use

InjectProgress = CommonEnums.InjectProgress
AdaptiveFlowState = CommonEnums.AdaptiveFlowState
ValveState = CommonEnums.ValveState
PinchIndex = CommonEnums.PinchIndex
ValvePosition = CommonEnums.ValvePosition
ArmFailStatus = CommonEnums.ArmFailStatus
FluidType = CommonEnums.FluidType
SystemConfiguration = CommonEnums.SystemConfiguration
AutoPrimeMethod = CommonEnums.AutoPrimeMethod

# noinspection PyUnresolvedReferences
DIGEST_Command = McuCommandMsg.DIGEST_Command
# noinspection PyUnresolvedReferences
DIGEST_Response = McuResponseMsg.DIGEST_Response
# noinspection PyUnresolvedReferences
INJECT_DIGEST_Response = McuResponseMsg.INJECT_DIGEST_Response

INJECT_ARM_Command = McuCommandMsg.INJECT_ARM_Command
INJECT_ARM_Response = McuResponseMsg.INJECT_ARM_Response

class InjectDigestLogger:
    def __init__(self, filename: str, verbose: bool = False, use_integers_for_enums=False):
        self.filename = filename
        self._fh = open(filename, "w", newline="", encoding="utf-8")
        self._writer = csv.writer(self._fh)
        print("Creating inject_digest csv log file:", filename)
        self._field_names = [x.name for x in INJECT_DIGEST_Response.DESCRIPTOR.fields]
        self._writer.writerow(self._field_names)
        self.verbose = verbose
        self._use_integers_for_enums = use_integers_for_enums
        self._last_response_time = -1

        if self.verbose:
            print(",".join(self._field_names))

    def write(self, id_response: INJECT_DIGEST_Response):
        message_dict = message_to_dict(id_response, use_integers_for_enums=self._use_integers_for_enums)
        row_data = [message_dict[x] for x in self._field_names]
        if self._fh:
            self._writer.writerow(row_data)
        if self.verbose:
            print(",".join(str(x) for x in row_data))

    def flush(self):
        self._fh.flush()

    def close(self):
        self._fh.close()
        self._fh = None
        self._writer = None

    # noinspection PyBroadException
    def __del__(self):
        fh = getattr(self, "_fh", None)
        if fh is not None:
            try:
                # noinspection PyUnresolvedReferences
                fh.close()
            except Exception:
                pass

class DigestLogger:
    def __init__(self, filename: str, verbose: bool = False, use_integers_for_enums=False):
        self.filename = filename
        self._fh = open(filename, "w", newline="", encoding="utf-8")
        self._writer = csv.writer(self._fh)
        self._field_names = [x.name for x in DIGEST_Response.DESCRIPTOR.fields]

        print("Creating digest log file:", filename)
        self._writer.writerow(self._field_names)
        self._fh.flush()
        self.verbose = verbose
        self._use_integers_for_enums = use_integers_for_enums
        self._last_digest_time = -1
        if self.verbose:
            print(",".join(self._field_names))

    def get_digest_headers(self):
        """return an array of digest field names"""
        return self._field_names

    def write(self, digest_response: DIGEST_Response):
        message_dict = message_to_dict(digest_response, use_integers_for_enums=self._use_integers_for_enums)
        row_data = [message_dict[x] for x in self._field_names]
        if self._last_digest_time > 0:
            dt = digest_response.time_in_ms - self._last_digest_time
            if dt > 1000:
                print("Digest time in dt:", dt)
        self._last_digest_time = digest_response.time_in_ms

        if self._fh:
            self._writer.writerow(row_data)
        if self.verbose:
            print(",".join(str(x) for x in row_data))

    def flush(self):
        self._fh.flush()

    def close(self):
        self._fh.close()
        self._fh = None
        self._writer = None

    # noinspection PyBroadException
    def __del__(self):
        fh = getattr(self, "_fh", None)
        if fh is not None:
            try:
                # noinspection PyUnresolvedReferences
                fh.close()
            except Exception:
                pass


class McuDebugUsbStream(McuUsbStream):
    """USB serial stream for the FTDI NGCT debug port (115200 8N1).

    When ``output_dir`` is supplied to :meth:`open`, traffic is appended to a
    timestamped ``mcu_debug_serial_log_*.txt`` as readable UTF-8 text (control
    characters shown via ``repr`` so each write/read stays one log line).
    Empty timeout polls are not logged so the Debug Console reader does not
    flood the file.
    """

    def __init__(self, logging: NgctCliLogger = None, read_timeout: float = None,
                 write_timeout: float = None):
        kwargs = {}
        if logging is not None:
            kwargs["logging"] = logging
        if read_timeout is not None:
            kwargs["read_timeout"] = read_timeout
        if write_timeout is not None:
            kwargs["write_timeout"] = write_timeout
        super().__init__(**kwargs)
        self._log_file = None
        self._last_log = time.monotonic()

    @staticmethod
    def _format_payload(data: bytes) -> str:
        return repr(data.decode("utf-8", errors="replace"))

    def _log(self, text: str) -> None:
        if self._log_file is None:
            return
        now = time.monotonic()
        self._log_file.write(f"[{int((now - self._last_log) * 1000000):6}]{text}\n")
        self._log_file.flush()
        self._last_log = now

    def open(self, **connectParams) -> None:
        device = connectParams.get("port")
        if not device:
            raise ValueError("No FTDI debug port specified")
        logging = connectParams.get("logging")
        if logging:
            self.log = logging
        self.device = str(device)
        output_dir = connectParams.get("output_dir")
        if output_dir is not None:
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            path = os.path.join(str(output_dir), f"mcu_debug_serial_log_{stamp}.txt")
            self._log_file = open(path, "a", encoding="utf-8", newline="")
            print("Creating", path)
        serial_port = serial.Serial(
            port=self.device,
            baudrate=self.DEFAULT_BAUDRATE,
            parity=self.DEFAULT_PARITY,
            stopbits=self.DEFAULT_STOPBITS,
            bytesize=self.DEFAULT_DATABITS,
            timeout=self.DEFAULT_READ_TIMEOUT,
            write_timeout=self.DEFAULT_WRITE_TIMEOUT,
            dsrdtr=False,
            rtscts=False,
        )
        self._McuUsbStream__serial_port = serial_port
        serial_port.write_timeout = self._McuUsbStream__write_timeout
        serial_port.timeout = self._McuUsbStream__read_timeout
        self._log(f"Opened FTDI debug port {self.device}")

    def set_read_timeout(self, timeout: float):
        self._McuUsbStream__read_timeout = timeout
        serial_port = self._McuUsbStream__serial_port
        if serial_port is not None:
            serial_port.timeout = timeout
        self._log(f"set timeout {timeout}")

    def write(self, bytes_buffer: bytes, bytes_to_write: int, need_flush: bool = False):
        super().write(bytes_buffer, bytes_to_write, need_flush=need_flush)
        if bytes_to_write:
            payload = self._format_payload(bytes_buffer[:bytes_to_write])
            self._log(f"write {payload} -> {bytes_to_write}")

    def read(self, bytes_to_read: int, wanted_exception_on_error=True) -> bytes:
        data = super().read(bytes_to_read, wanted_exception_on_error=wanted_exception_on_error)
        if data:
            self._log(f"read {bytes_to_read}->{len(data)}: {self._format_payload(data)}")
        return data

    def close(self) -> None:
        serial_port = self._McuUsbStream__serial_port
        self._McuUsbStream__serial_port = None
        try:
            self._log("Closing FTDI debug stream")
            if serial_port is not None:
                try:
                    flush = getattr(serial_port, "flushOutput", None) or getattr(serial_port, "reset_output_buffer", None)
                    if callable(flush):
                        flush()
                except Exception:
                    pass
                try:
                    serial_port.close()
                except Exception:
                    pass
        finally:
            log_file, self._log_file = self._log_file, None
            if log_file is not None:
                try:
                    log_file.close()
                except Exception:
                    pass


class BinaryMotorController(McuCli):
    def __init__(self, output_dir, stream: NgctCliStream, logging=None, received_delay: float = 0.005):
        # no delay
        super().__init__(stream, encoding_type=NgctCliEncoding.DELIMITED, logging=logging, thread_lock=None)
        # noinspection PyUnresolvedReferences
        self._info = {}
        self._version: McuResponseMsg.GET_VERSION_Response | None = None
        self.last_digest: DIGEST_Response | None = None
        if not os.path.exists(output_dir):
            os.makedirs(output_dir, exist_ok=True)
        self._output_dir = os.path.abspath(output_dir)
        self.set_receive_delay(received_delay) # should be 0.005 seconds
        self.digest_id = 0

    @staticmethod
    def open_stream(stream_type: str = "usb", host: str = "127.0.0.1", port: str | None = None,
                    output_dir: str | None = None) -> NgctCliStream:
        if stream_type == "usb":
            stream = McuUsbStream()
            open_kwargs = {"useMCUPort": True}
            if output_dir:
                open_kwargs["output_dir"] = output_dir
            if port:
                open_kwargs["port"] = port
            stream.open(**open_kwargs)
            return stream
        if stream_type == "tcp":
            tcp_port = McuTcpStream.DEFAULT_PORT if not port else int(port)
            stream = McuTcpStream()
            stream.open(host=host or McuTcpStream.DEFAULT_HOST, port=tcp_port)
            return stream
        raise ValueError(f"Invalid stream type: {stream_type}")

    @staticmethod
    def find_mcu_debug_port() -> str:
        """Locate the serial port name of the MCU's FTDI debug interface.

        Prefer D2XX (``ftd2xx``): find description exactly ``NGCT``, then
        correlate against ``list_ports`` by FTDI serial number (``sn`` equal /
        prefix, or serial present in ``hwid`` as ``SER=...``) **and**
        ``info.description`` exactly ``NGCT``. Windows also accepts the
        driver's generic ``USB Serial Port`` description when VID:PID matches
        D2XX and the serial is exact (optionally with FTDI's ``A`` suffix).
        Product or VID:PID alone is not enough (avoids selecting USB-RS485).

        If D2XX is unavailable (``ImportError``) or finds no NGCT device,
        Darwin/Linux fall back to the first ``list_ports`` entry whose
        description is exactly ``NGCT`` (AppleUSBFTDI VCP case). Windows has
        no pyserial fallback.

        Returns:
            str: The port identifier for the matched device -- the port name
            (e.g. ``COM5``) on Windows, or the device path (e.g.
            ``/dev/cu.usbserial-...``) on other platforms. Empty string if no
            NGCT debug port can be resolved.

        Raises:
            ValueError: If D2XX sees NGCT but no serial-correlated VCP node is
            present (typical with D2xxHelper / AppleUSBFTDI blocked). Does not
            fall back to pyserial or select USB-RS485.
        """
        is_windows = platform.system().lower().startswith("win")

        def _pyserial_exact_ngct() -> str:
            if is_windows:
                return ""
            for info in sorted(list_ports.comports()):
                if (info.description or "") == "NGCT":
                    return info.device
            return ""

        try:
            import ftd2xx as ftdi
        except ImportError:
            return _pyserial_exact_ngct()

        saw_ngct = False
        for i in range(ftdi.createDeviceInfoList()):
            device_info = ftdi.getDeviceInfoDetail(i)
            if "description" not in device_info or device_info["description"] != b"NGCT":
                continue
            saw_ngct = True
            print("Found NGCT", device_info)
            ftdi_serial = device_info["serial"]
            if isinstance(ftdi_serial, bytes):
                ftdi_serial = ftdi_serial.decode(errors="ignore")
            if not ftdi_serial:
                continue
            for info in sorted(list_ports.comports()):
                sn = info.serial_number or ""
                hwid = info.hwid or ""
                print(info, ftdi_serial, sn, hwid)
                sn_match = (
                    sn == ftdi_serial
                    or sn.startswith(ftdi_serial)
                    or ftdi_serial in hwid
                )
                description_match = (info.description or "") == "NGCT"
                if is_windows:
                    serials = (ftdi_serial, ftdi_serial + "A")
                    hwid_tokens = hwid.split()
                    sn_match = sn in serials or (
                        not sn and any(f"SER={serial}" in hwid_tokens for serial in serials)
                    )
                    device_id = device_info.get("id")
                    generic_description = (info.description or "") in (
                        "USB Serial Port",
                        f"USB Serial Port ({info.name})",
                    )
                    if generic_description and isinstance(device_id, int):
                        vid_pid = f"VID:PID={device_id >> 16:04X}:{device_id & 0xFFFF:04X}"
                        description_match = vid_pid in hwid.upper().split()
                if sn_match and description_match:
                    if is_windows:
                        return info.name
                    return info.device

        if saw_ngct:
            raise ValueError(
                "NGCT is visible to D2XX but no matching VCP serial node was found "
                "(check the FTDI VCP driver on Windows; on macOS, "
                "D2xxHelper / AppleUSBFTDI may block VCP); "
                "Debug Console cannot open."
            )
        return _pyserial_exact_ngct()

    @staticmethod
    def open_debug_stream(stream_type: str = "usb", host: str = "127.0.0.1",
                          port: str | None = None, output_dir: str | None = None) -> NgctCliStream:
        if stream_type == "tcp":
            tcp_port = McuTcpStream.DEFAULT_DEBUG_PORT if not port else int(port)
            stream = McuTcpStream()
            stream.open(host=host or McuTcpStream.DEFAULT_HOST, port=tcp_port)
            return stream
        if stream_type == "usb":
            device = port or BinaryMotorController.find_mcu_debug_port()
            if not device:
                raise ValueError("No MCU FTDI debug port found")
            stream = McuDebugUsbStream()
            open_kwargs = {"port": device}
            if output_dir:
                open_kwargs["output_dir"] = output_dir
            stream.open(**open_kwargs)
            return stream
        raise ValueError(f"Invalid stream type: {stream_type}")


    def get_output_full_path(self, filename: str, check_duplicate=False):
        # noinspection PyTypeChecker
        filename = str(os.path.join(self._output_dir, filename))
        if check_duplicate and os.path.exists(filename):
            prefix, sufix = os.path.splitext(filename)
            counter = 1
            while True:
                new_filename = f"{prefix}_{counter}{sufix}"
                if not os.path.exists(new_filename):
                    filename = new_filename
                    break
                counter += 1

        return filename

    def get_output_dir(self):
        return self._output_dir

    def set_output_dir(self, output_dir: str):
        self._output_dir = os.path.abspath(output_dir)
        if not os.path.exists(self._output_dir):
            os.makedirs(self._output_dir, exist_ok=True)

    @staticmethod
    def get_datetime_string() -> str:
        return datetime.now().strftime("%Y%m%d_%H%M%S")

    @staticmethod
    def check_system_alert(system_alert_bitmap: int):
        print(f"System Alert Bitmap: 0x{system_alert_bitmap:08x}")
        for i, key in enumerate(McuAlert.DESCRIPTOR.values):
            if system_alert_bitmap & (1 << i):
                print("    ", "_".join(key.name.split("_")[2:]))

    @staticmethod
    def check_motor_alert(alert_bitmap: int):
        print(f"Motor Alert Bitmap: 0x{alert_bitmap:08x}")
        for i, key in enumerate(McuMotorAlert.DESCRIPTOR.values):
            if alert_bitmap & (1 << i):
                print("    ", "_".join(key.name.split("_")[2:]))

    @staticmethod
    def check_fcm_motor_alert(alert_bitmap: int):
        print(f"FCM Alert Bitmap:0x{alert_bitmap:08x}")
        for i, key in enumerate(FcmMotorAlert.DESCRIPTOR.values):
            if alert_bitmap & (1 << i):
                print("    ", "_".join(key.name.split("_")[2:]))

    @staticmethod
    def check_hardware_signal_bitmaps(bitmap: int):
        print(f"Hardware signal: 0x{bitmap:08x}")
        for i, key in enumerate(CommonEnums.HardwareSignal.DESCRIPTOR.values):
            if bitmap & (1 << i):
                print("    ", "_".join(key.name.split("_")[1:]))

    def check_alerts(self, update_digest: bool = False) -> bool:
        if update_digest:
            digest = self.update_digest()
            if digest is None:
                print("check_alerts: no digest available")
                return False
        else:
            if not self.ensure_valid_digest():
                print("check_alerts: no digest available")
                return False
        if self.last_digest is None:
            return False
        if self.last_digest.system_alerts != 0:
            self.check_system_alert(self.last_digest.system_alerts)
        for i, motor_alert in enumerate([self.last_digest.flush_motor_alerts, self.last_digest.contrast_motor_alerts]):
            if motor_alert != 0:
                self.check_motor_alert(motor_alert)

        for i, fcm_alerts in enumerate([self.last_digest.flush_fill_valve_alerts, self.last_digest.flush_patient_valve_alerts, self.last_digest.contrast_fill_valve_alerts, self.last_digest.contrast_patient_valve_alerts]):
            if fcm_alerts != 0:
                print(f"[{i}]FCM alerts: {fcm_alerts:08x}")
                self.check_fcm_motor_alert(fcm_alerts)
        return True


    def initial_update(self, verbose=True) -> dict:
        info = self.get_injector_info()
        for motor_index in [MotorIndex.MOTOR_FLUSH, MotorIndex.MOTOR_CONTRAST]:
            fluid_type = FluidType.FLUID_TYPE_FLUSH if motor_index == MotorIndex.MOTOR_FLUSH else FluidType.FLUID_TYPE_CONTRAST
            self.set_fluid_type(motor_index, fluid_type)
            time.sleep(0.1)

        if verbose:
            for key, value in info.items():
                print(f"MCU: {key}: {value}")
        return info

    def set_fluid_type(self, motor_index: MotorIndex, fluid_type: FluidType):
        cmd = McuCommandMsg.SET_FLUID_TYPE_Command()
        cmd.motor_index = motor_index
        cmd.fluid_type = fluid_type
        response = self.send_set_fluid_type(cmd)
        if response.result != Result.RESULT_OK:
            print("set_fluid_type error for motor", motor_index, "result:", response.result)
            return False
        return True

    def get_system_config(self) -> SystemConfiguration:
        command = McuCommandMsg.GET_SYSTEM_CONFIG_Command()
        McuResponseMsg.GET_SYSTEM_CONFIG_Response()
        response = self.send_get_system_config(command)
        if response.result == Result.RESULT_OK:
            return response.data.system_config
        return SystemConfiguration.SYSTEM_CONFIG_UNKNOWN

    def is_act_1(self) -> bool:
        info = self.get_injector_info()
        return info["system_config"] == SystemConfiguration.SYSTEM_CONFIG_ACT1

    def is_act_2(self) -> bool:
        info = self.get_injector_info()
        return info["system_config"] == SystemConfiguration.SYSTEM_CONFIG_ACT2

    def get_injector_info(self) -> dict:
        if len(self._info) != 0:
            return self._info

        version = self.get_mcu_version()
        if version is None:
            version = "Unknown_MCU_version"
        else:
            version = message_to_dict(version)

        mcu_serial = self.get_mcu_serial()
        flush_mm_sn = self.get_motor_module_serial(MotorIndex.MOTOR_FLUSH)
        contrast_mm_sn = self.get_motor_module_serial(MotorIndex.MOTOR_CONTRAST)

        flush_ad_sn = self.ad_get_serial(MotorIndex.MOTOR_FLUSH)
        contrast_ad_sn = self.ad_get_serial(MotorIndex.MOTOR_CONTRAST)

        flush_pressure_cal = self.get_pressure_coefficients(MotorIndex.MOTOR_FLUSH)
        if flush_pressure_cal is not None:
            flush_pressure_cal = message_to_dict(flush_pressure_cal)
        contrast_pressure_cal = self.get_pressure_coefficients(MotorIndex.MOTOR_CONTRAST)
        if contrast_pressure_cal is not None:
            contrast_pressure_cal = message_to_dict(contrast_pressure_cal)

        if mcu_serial is None:
            mcu_serial = "NA_MCU"
        if flush_mm_sn is None:
            flush_mm_sn = "NA_FLUSH_MM"
        if contrast_mm_sn is None:
            contrast_mm_sn = "NA_CONTRAST_MM"

        self._info = {
            "mcu_serial": mcu_serial,
            "version": version,
            "flush_mm_sn": flush_mm_sn,
            "contrast_mm_sn": contrast_mm_sn,
            "flush_ad_sn": flush_ad_sn,
            "contrast_ad_sn": contrast_ad_sn,
            "flush_pressure_cal": flush_pressure_cal,
            "contrast_pressure_cal": contrast_pressure_cal,
            'system_config': self.get_system_config()
        }
        return self._info

    def decode_response_message_from_buffer(self, buffer: bytes):
        # noinspection PyUnresolvedReferences
        response_message_container = McuResponseMsg.InjResponseMsg()
        self.__decode(buffer, response_message_container)   # call NgctCli.__decode. todo NgctCli to public a decode function
        return response_message_container

    def find_plunger(self, motor: MotorIndex) -> bool:
        command = McuCommandMsg.FIND_PLUNGER_Command()
        command.motor = motor
        response = self.send_find_plunger(command)
        return response.result == Result.RESULT_OK

    # noinspection DuplicatedCode
    def leds(self, group, flash, red, green, blue, alpha):
        cmd = McuCommandMsg.LED_Command()
        cmd.led_bitmap = group
        cmd.flashing_rate = flash
        cmd.red = red
        cmd.green = green
        cmd.blue = blue
        cmd.alpha = alpha
        response = self.send_led(cmd)
        return response.result == Result.RESULT_OK

    def ensure_valid_digest(self, update_digest: bool = False) -> bool:
        if update_digest:
            self.update_digest()
        if self.last_digest is None:
            # noinspection PyBroadException
            try:
                self.update_digest()
            except Exception:
                return False
        if self.last_digest is None:
            return False            # cannot read digest, assume button is not pressed
        return True

    # noinspection PyUnresolvedReferences
    def get_motor_position(self, motor_index: MotorIndex) -> int:
        if not self.ensure_valid_digest(update_digest=True):
            return -1
        if motor_index == MotorIndex.MOTOR_FLUSH:
            return self.last_digest.flush_motor_pos
        elif motor_index == MotorIndex.MOTOR_CONTRAST:
            return self.last_digest.contrast_motor_pos
        else:
            return -1

    def piston(self, motor_index: MotorIndex, volume_x10: int, speed_x10: int, wait_until_done: bool = True) -> bool:
        command = McuCommandMsg.PISTON_Command()
        command.motor = motor_index
        command.volume_x10 = volume_x10
        command.speed_x10 = speed_x10
        response = self.send_piston(command)
        if response is None or response.result != Result.RESULT_OK:
            return False
        if not wait_until_done:
            return True

        return self.wait_until_done(motor_index)

    # noinspection PyUnresolvedReferences
    def is_any_prime_button_pressed(self, update_digest: bool = False) -> bool:
        """Check if any prime button is pressed."""
        if not self.ensure_valid_digest(update_digest=update_digest):
            return False
        prime_button_hardware_bits = (1 << int(HardwareSignal.HW_ADVANCE_FLUSH_BUTTON)) | (1 << int(HardwareSignal.HW_ADVANCE_CONTRAST_BUTTON))
        if self.last_digest.hardware_signal_bitmap & prime_button_hardware_bits:
            return True
        return False

    # noinspection PyUnresolvedReferences
    def is_stop_button_pressed(self, update_digest: bool = False) -> bool:
        if not self.ensure_valid_digest(update_digest=update_digest):
            return False
        stop_button_hardware_bits = 1 << int(HardwareSignal.HW_ALL_STOP_BUTTON)
        return (self.last_digest.hardware_signal_bitmap & stop_button_hardware_bits) == stop_button_hardware_bits

    # noinspection PyUnresolvedReferences
    def is_prime_button_pressed(self, motor_index: MotorIndex, update_digest: bool = False) -> bool:
        if not self.ensure_valid_digest(update_digest=update_digest):
            return False
        if motor_index == MotorIndex.MOTOR_FLUSH:
            prime_button_hardware_bits = (1 << int(HardwareSignal.HW_ADVANCE_FLUSH_BUTTON))
        elif motor_index == MotorIndex.MOTOR_CONTRAST:
            prime_button_hardware_bits = (1 << int(HardwareSignal.HW_ADVANCE_CONTRAST_BUTTON))
        else:
            # assume ALL means both buttons pressed
            prime_button_hardware_bits = (1 << int(HardwareSignal.HW_ADVANCE_FLUSH_BUTTON)) | (1 << int(HardwareSignal.HW_ADVANCE_CONTRAST_BUTTON))
        if (self.last_digest.hardware_signal_bitmap & prime_button_hardware_bits) == prime_button_hardware_bits:
            return True
        return False

    def get_mcu_version(self):
        if self._version is None:
            cmd = McuCommandMsg.GET_VERSION_Command()
            response = self.send_get_version(cmd, timeout=0.5)
            if response.result == Result.RESULT_OK:
                self._version = response.data
        return self._version

    def ad_get_serial(self, motor_index: MotorIndex):
        cmd = McuCommandMsg.GET_AD_SERIAL_Command()
        cmd.motor = motor_index
        response = self.send_get_ad_serial(cmd)
        if response.result == Result.RESULT_OK:
            return response.data.serial
        else:
            return None

    def get_compliance_volume(self, pressure_kpa: int, volume_x10: int) -> int:
        """ Get compliance volume in uL for given pressure and volume. Return -1 if error."""
        cmd = McuCommandMsg.TEST_COMPLIANCE_EQUATION_Command()
        cmd.pressure_kpa = pressure_kpa
        cmd.volume_x10 = volume_x10
        response = self.send_test_compliance_equation(cmd)
        if response.result == Result.RESULT_OK:
            return response.data.compliance_volume_ul
        else:
            return -1

    def get_pinch_valve_absolute_position(self, pinch_index: PinchIndex) -> int:
        fcm_digest_cmd = McuCommandMsg.FCM_DIGEST_Command()
        fcm_digest_cmd.delay_in_ms = 0
        response = self.send_fcm_digest(fcm_digest_cmd, response_delay=0.01)
        if response.result != Result.RESULT_OK:
            return 0xffffFFFF # todo check
        data: McuResponseMsg.FCM_DIGEST_Response = response.data
        if pinch_index == PinchIndex.PINCH_CONTRAST_FILL:
            return data.contrast_fill_absolute_pos
        elif pinch_index == PinchIndex.PINCH_CONTRAST_PATIENT:
            return data.contrast_patient_absolute_pos
        elif pinch_index == PinchIndex.PINCH_FLUSH_FILL:
            return data.flush_fill_absolute_pos
        elif pinch_index == PinchIndex.PINCH_FLUSH_PATIENT:
            return data.flush_patient_absolute_pos
        else:
            return 0xffffFFFF

    def fcm_get_last_move_time(self, pinch_index: PinchIndex) -> int:
        move_time_cmd = McuCommandMsg.FCM_GET_MOVE_TIME_Command()
        move_time_cmd.pinch_index = pinch_index
        response = self.send_fcm_get_move_time(move_time_cmd, response_delay=0.01)
        if response.result != Result.RESULT_OK:
            return -1
        data: McuResponseMsg.FCM_GET_MOVE_TIME_Response = response.data
        return data.last_move_duration_ms

    def fcm_step(self, pinch_index: PinchIndex, steps: int) -> bool:
        if steps == 0:
            return True
        step_command = McuCommandMsg.FCM_STEP_Command()
        step_command.steps = steps
        step_command.pinched_index = pinch_index
        response = self.send_fcm_step(step_command, response_delay=0.1)
        return response.result == Result.RESULT_OK

    def get_motor_module_serial(self, motor_index: MotorIndex):
        cmd = McuCommandMsg.GET_MOTOR_MODULE_SERIAL_Command()
        cmd.motor_index = motor_index
        response = self.send_get_motor_module_serial(cmd)
        if response.result == Result.RESULT_OK:
            return response.data.serial
        else:
            return None

    def set_motor_module_serial(self, motor_index: MotorIndex, serial: str):
        cmd = McuCommandMsg.SET_MOTOR_MODULE_SERIAL_Command()
        cmd.motor_index = motor_index
        cmd.serial = serial
        response = self.send_set_motor_module_serial(cmd)
        return response.result == Result.RESULT_OK

    def get_mcu_serial(self):
        cmd = McuCommandMsg.GET_MCU_SERIAL_Command()
        response = self.send_get_mcu_serial(cmd)
        if response.result == Result.RESULT_OK:
            return response.data.serial
        else:
            return None

    def set_mcu_serial(self, serial: str):
        cmd = McuCommandMsg.SET_MCU_SERIAL_Command()
        cmd.serial = serial
        response = self.send_set_mcu_serial(cmd)
        return response.result == Result.RESULT_OK

    def reset_timer(self) -> bool:
        cmd = McuCommandMsg.RESET_TIMER_Command()
        response = self.send_reset_timer(cmd)
        return response.result == Result.RESULT_OK

    def pressure_port_connected(self):
        """# PA1900 REV2 or later, J15 pressure port"""
        digest = self.update_digest()
        if digest is None:
            return False
        pressure_port_hardware_bit = 1 << int(HardwareSignal.HW_PRESSURE_TRANSDUCER_SENSOR_J15_DETECTED)
        value = digest.hardware_signal_bitmap & pressure_port_hardware_bit
        return value == pressure_port_hardware_bit

    def pressure_port_j16_connected(self):
        # PA1900 REV3 or later
        digest = self.update_digest()
        if digest is None:
            return False
        pressure_port_hardware_bit = 1 << int(HardwareSignal.HW_PRESSURE_TRANSDUCER_SENSOR_J16_DETECTED)
        value = digest.hardware_signal_bitmap & pressure_port_hardware_bit
        return value == pressure_port_hardware_bit

    def pressure_port_j17_connected(self):
        # PA1900 REV3 or later
        digest = self.update_digest()
        if digest is None:
            return False
        pressure_port_hardware_bit = 1 << int(HardwareSignal.HW_PRESSURE_TRANSDUCER_SENSOR_J17_DETECTED)
        value = digest.hardware_signal_bitmap & pressure_port_hardware_bit
        return value == pressure_port_hardware_bit

    def is_armed(self, force_update: bool = True) -> bool:
        if force_update:
            self.update_digest()
        if self.last_digest is None:
            return False
        return self.last_digest.inject_progress == InjectProgress.INJECT_PROGRESS_ARMED

    def update_digest(self, retry_on_error: int = 5, raise_on_error: bool = False) -> Optional[DIGEST_Response]:
        last_error = None
        if retry_on_error <= 0:
            retry_on_error = 1

        for attempt in range(retry_on_error + 1):
            digest = McuCommandMsg.DIGEST_Command()
            digest.delay_in_ms = 0
            self.digest_id += 1

            try:
                response = self.send_digest(digest)
            except NgctReadError as exc:
                last_error = exc
            except Exception as exc:
                last_error = exc
            else:
                if response.result == Result.RESULT_OK:
                    self.last_digest = response.data
                    return response.data
                last_error = RuntimeError(
                    f"update_digest failed with result={response.result}"
                )

            if attempt < retry_on_error:
                time.sleep(0.1)

        if last_error is not None:
            self.last_digest = None
        if raise_on_error and last_error is not None:
            raise last_error
        return None

    # noinspection PyUnresolvedReferences
    def get_syringe_type(self, motor: MotorIndex, update_digest: bool = False) -> SyringeType:
        if not self.ensure_valid_digest(update_digest=update_digest):
            return SyringeType.SYRINGE_UNKNOWN

        # SyringeType contrast_syringe_type
        if motor == MotorIndex.MOTOR_FLUSH:
            return self.last_digest.flush_syringe_type
        elif motor == MotorIndex.MOTOR_CONTRAST:
            return self.last_digest.contrast_syringe_type
        else:
            raise ValueError("Invalid syringe type %d" % motor)

    # noinspection PyUnresolvedReferences
    def plunger_engaged(self, motor: MotorIndex, update_digest: bool = False) -> bool:
        if not self.ensure_valid_digest(update_digest=update_digest):
            return False  # default not engaged

        # PlungerState contrast_plunger_state
        if motor == MotorIndex.MOTOR_FLUSH:
            return self.last_digest.flush_plunger_state == PlungerState.PLUNGER_ENGAGED
        elif motor == MotorIndex.MOTOR_CONTRAST:
            return self.last_digest.contrast_plunger_state == PlungerState.PLUNGER_ENGAGED
        else:
            return (self.last_digest.flush_plunger_state == PlungerState.PLUNGER_ENGAGED or
                    self.last_digest.contrast_plunger_state == PlungerState.PLUNGER_ENGAGED)

    # noinspection PyUnresolvedReferences
    def syringe_state_user_abort(self, motor: MotorIndex, update_digest: bool = False) -> bool:
        if not self.ensure_valid_digest(update_digest=update_digest):
            return False  # default false

        # SyringeState contrast_syringe_state
        if motor == MotorIndex.MOTOR_FLUSH:
            return self.last_digest.flush_syringe_state == SyringeState.SYRINGE_STATE_USER_ABORT
        elif motor == MotorIndex.MOTOR_CONTRAST:
            return self.last_digest.contrast_syringe_state == SyringeState.SYRINGE_STATE_USER_ABORT
        else:
            return (self.last_digest.flush_syringe_state == SyringeState.SYRINGE_STATE_USER_ABORT or
                    self.last_digest.contrast_syringe_state == SyringeState.SYRINGE_STATE_USER_ABORT)

    # noinspection PyUnresolvedReferences
    def get_syringe_state(self, motor: MotorIndex, update_digest: bool = False) -> SyringeState:
        if not self.ensure_valid_digest(update_digest=update_digest):
            return SyringeState.SYRINGE_STATE_COMPLETED
        if motor == MotorIndex.MOTOR_FLUSH:
            return self.last_digest.flush_syringe_state
        elif motor == MotorIndex.MOTOR_CONTRAST:
            return self.last_digest.contrast_syringe_state
        else:
            raise ValueError("Invalid syringe state %d" % motor)

    # noinspection DuplicatedCode
    # noinspection PyUnresolvedReferences
    def syringe_state_busy(self, motor: MotorIndex, update_digest=False) -> bool:
        if not self.ensure_valid_digest(update_digest=update_digest):
            return True  # conservative default: unknown digest state must not be treated as idle

        if motor == MotorIndex.MOTOR_FLUSH:
            return self.last_digest.flush_syringe_state == SyringeState.SYRINGE_STATE_PROCESSING
        elif motor == MotorIndex.MOTOR_CONTRAST:
            return self.last_digest.contrast_syringe_state == SyringeState.SYRINGE_STATE_PROCESSING
        else:
            return (self.last_digest.flush_syringe_state == SyringeState.SYRINGE_STATE_PROCESSING or
                    self.last_digest.contrast_syringe_state == SyringeState.SYRINGE_STATE_PROCESSING)

    def fcm_home_cal(self, pv_index: PinchIndex) -> bool:
        cmd = McuCommandMsg.FCM_HOME_CAL_Command()

        if pv_index == PinchIndex.PINCH_CONTRAST_FILL:
            cmd.wanted_contrast_fill = True
        elif pv_index == PinchIndex.PINCH_CONTRAST_PATIENT:
            cmd.wanted_contrast_patient = True
        elif pv_index == PinchIndex.PINCH_FLUSH_FILL:
            cmd.wanted_flush_fill = True
        elif pv_index == PinchIndex.PINCH_FLUSH_PATIENT:
            cmd.wanted_flush_patient = True
        elif pv_index == PinchIndex.PINCH_ALL:
            cmd.wanted_contrast_fill = True
            cmd.wanted_contrast_patient = True
            cmd.wanted_flush_fill = True
            cmd.wanted_flush_patient = True
        else:
            print("unknown pv_index for fcm_home_cal", pv_index)
            return False

        response = self.send_fcm_home_cal(cmd)
        if response.result != Result.RESULT_OK:
            print("fcm_home_cal error:", response.result)
            return False
        self.wait_until_pinch_valve_idle(pv_index)
        return True

    # noinspection PyUnresolvedReferences
    def pinch_valve_state_busy(self, pv_index: PinchIndex, update_digest=False) -> bool:
        if not self.ensure_valid_digest(update_digest=update_digest):
            return True  # default True

        if pv_index == PinchIndex.PINCH_CONTRAST_FILL:
            return self.last_digest.contrast_fill_valve_state == ValveState.VALVE_STATE_MOVING
        elif pv_index == PinchIndex.PINCH_CONTRAST_PATIENT:
            return self.last_digest.contrast_patient_valve_state == ValveState.VALVE_STATE_MOVING
        elif pv_index == PinchIndex.PINCH_FLUSH_FILL:
            return self.last_digest.flush_fill_valve_state == ValveState.VALVE_STATE_MOVING
        elif pv_index == PinchIndex.PINCH_FLUSH_PATIENT:
            return self.last_digest.flush_patient_valve_state == ValveState.VALVE_STATE_MOVING
        else:
            return (self.last_digest.contrast_fill_valve_state == ValveState.VALVE_STATE_MOVING or
                    self.last_digest.contrast_patient_valve_state == ValveState.VALVE_STATE_MOVING or
                    self.last_digest.flush_fill_valve_state == ValveState.VALVE_STATE_MOVING or
                    self.last_digest.flush_patient_valve_state == ValveState.VALVE_STATE_MOVING)

    def wait_until_done(self, motor: MotorIndex) -> bool:
        """
        Wait until the specified motor is no longer busy.

        This loop is intentionally unbounded. On the real system, a timeout is not
        valid because the host must remain synchronized with the MCU state machine
        and must not abort this wait prematurely.
        """
        while True:
            self.update_digest()
            if not self.syringe_state_busy(motor):
                return True
            time.sleep(0.1)

    def wait_until_pinch_valve_idle(self, pv_index: PinchIndex) -> bool:
        # Intentionally no timeout:
        # on the real system this operation must block until the MCU reaches the
        # expected state; timing out here is not safe.
        while True:
            self.update_digest(retry_on_error=3)
            if not self.pinch_valve_state_busy(pv_index):
                return True
            time.sleep(0.1)

    def injector_busy(self, update_digest: bool = False) -> bool:
        if not self.ensure_valid_digest(update_digest=update_digest):
            return True  # default true
        # noinspection PyUnresolvedReferences
        return self.last_digest.inject_progress != InjectProgress.INJECT_PROGRESS_IDLE

    def wait_until_injector_idle(self) -> bool:
        """wait until both motors are idle and no injection in progress"""
        if not self.ensure_valid_digest(update_digest=True):
            return False  # default

        # Intentionally no timeout:
        # on the real system this operation must block until the MCU reaches the
        # expected state; timing out here is not safe.
        while True:
            self.update_digest()
            # noinspection PyUnresolvedReferences
            if self.last_digest.inject_progress != InjectProgress.INJECT_PROGRESS_IDLE:
                time.sleep(0.1)
                continue
            if (not self.syringe_state_busy(MotorIndex.MOTOR_FLUSH) and
                not self.syringe_state_busy(MotorIndex.MOTOR_CONTRAST)):
                return True
            time.sleep(0.1)
        return False    # not reached

    # noinspection DuplicatedCode
    # noinspection PyUnresolvedReferences
    def get_max_fill_volume_x10(self, motor: MotorIndex) -> int:
        if not self.ensure_valid_digest():
            return 1250        # default 125 ml

        if motor == MotorIndex.MOTOR_FLUSH:
            sls_type = self.last_digest.flush_syringe_type
        elif motor == MotorIndex.MOTOR_CONTRAST:
            sls_type = self.last_digest.contrast_syringe_type
        else:
            raise ValueError("Invalid motor index for get_max_fill_volume")

        if sls_type == SyringeType.SYRINGE_200ML:
            return 2000
        elif sls_type == SyringeType.SYRINGE_150ML:
            return 1500
        elif sls_type == SyringeType.SYRINGE_125ML:
            return 1250
        else:
            print("ERROR: Invalid syringe type %d in get_max_fill_volume_x10() return 150ml" % sls_type)
            return 1500

    def do_engage_plunger(self, motor: MotorIndex = MotorIndex.MOTOR_ALL) -> bool:
        if self.plunger_engaged(motor):
            return True

        command = McuCommandMsg.FIND_PLUNGER_Command()
        command.motor = motor
        response = self.send_find_plunger(command)
        if response.result != Result.RESULT_OK:
            print("do_engage_plunger error:", response.result)
            return False
        return self.wait_until_done(motor)

    def do_fill(self,
                motor_index: MotorIndex = MotorIndex.MOTOR_ALL,
                volume_x10: int = -1,
                speed_x10: int = 40,
                auto_load_purge_volume_x10: int = 0,
                output_csv_path: str | None = None,
                use_repeat_digest: bool = False,
                delay_in_ms: int = 20) -> bool:
        """Perform fill command and wait until done."""
        fill = McuCommandMsg.FILL_Command()
        fill.motor = motor_index
        fill.volume_x10 = volume_x10
        fill.speed_x10 = speed_x10
        fill.auto_load_purge_volume_x10 = auto_load_purge_volume_x10

        response = self.send_fill(fill)
        if response.result != Result.RESULT_OK:
            print("do_fill error:", response.result)
            return False
        if output_csv_path is not None:
            logger = DigestLogger(output_csv_path)
        else:
            logger = None
        try:
            result = self.digest_until_not_busy(motor_index, logger=logger, delay_in_ms=delay_in_ms, use_repeat_digest=use_repeat_digest)
        finally:
            if logger:
                logger.close()
        return result

    # noinspection PyPep8Naming
    def do_injection(self, command: INJECT_ARM_Command) -> bool:
        print("do_injection:", message_to_dict(command))
        response = self.send_inject_arm(command)
        if response.result != Result.RESULT_OK:
            print("do_injection error:", response.result)
            return False
        self.wait_until_done(MotorIndex.MOTOR_ALL)
        return True

    # noinspection DuplicatedCode
    def do_pressure_ready(self, motor: MotorIndex) -> bool:
        self.update_digest()
        if not self.pressure_port_connected():
            print("do_pressure_ready: the pressure is dis-connected. Aborted", self.pressure_port_connected())
            return False

        volume_x10 = self.get_syringe_volume_x10(motor)
        other_vol_x10 = self.get_syringe_volume_x10(self.get_other_motor_index(motor))

        if volume_x10 < 100 or other_vol_x10 < 100:
            print(f"do_pressure_ready: volume too low {volume_x10} and {other_vol_x10}. Skip pressure ready.")
            return True

        max_fill_vol_x10 = self.get_max_fill_volume_x10(motor)
        volume_x10 = min(volume_x10 + other_vol_x10, max_fill_vol_x10)

        command = McuCommandMsg.PRESSURE_READY_Command()
        command.motor = motor
        command.volume_x10 = volume_x10
        print("PRESSURE_READY:", message_to_dict(command))
        response = self.send_pressure_ready(command)
        if response.result != Result.RESULT_OK:
            print("do_pressure_ready error:", response.result)
            return False
        self.wait_until_done(motor)
        return True

    # noinspection PyUnresolvedReferences
    def get_syringe_volume_x10(self, _motor: MotorIndex, update_digest=False) -> int:
        if not self.ensure_valid_digest(update_digest):
            return 0  # default 0

        if _motor == MotorIndex.MOTOR_FLUSH:
            return self.last_digest.flush_volume_x10
        elif _motor == MotorIndex.MOTOR_CONTRAST:
            return self.last_digest.contrast_volume_x10
        else:
            return self.last_digest.contrast_volume_x10 + self.last_digest.flush_volume_x10

    def do_auto_prime(self,logger: DigestLogger | None = None, delay_in_ms=10, use_repeat_digest=False) -> bool:
        auto_prime = McuCommandMsg.AUTO_PRIME_Command()
        auto_prime.prime_method                 = AutoPrimeMethod.PRIME_METHOD_5
        auto_prime.vacuum_volume_x10            = 200
        auto_prime.vacuum_delay_ms              = 2000
        auto_prime.vacuum_move_pull_flow_x10    = 0
        auto_prime.vacuum_move_push_flow_x10    = 0
        auto_prime.vacuum_move_pulse_time_ms    = 0
        auto_prime.push_until_liquid_volume_x10 = 12
        auto_prime.push_until_liquid_speed_x10  = 20
        auto_prime.volume_1_x10                 = 5
        auto_prime.speed_1_x10                  = 5
        auto_prime.volume_2_x10                 = 5
        auto_prime.speed_2_x10                  = 30
        auto_prime.volume_3_x10                 = 100
        auto_prime.speed_3_x10                  = 60
        auto_prime.push_to_prime_cap_volume_x10 = 70
        auto_prime.push_to_prime_cap_speed_x10  = 40
        auto_prime.enable_prime_cap             = False
        auto_prime.initial_push_maximum_volume_x10 = 500
        response = self.send_auto_prime(auto_prime)
        if response.result != Result.RESULT_OK:
            print("auto_prime error:", response.result)
            return False
        return self.digest_until_injector_idle(logger=logger, delay_in_ms=delay_in_ms, use_repeat_digest=use_repeat_digest)

    def prime(self, motor_index: MotorIndex, volume_x10: int, speed_x10, logger: DigestLogger | None = None, delay_in_ms=10, use_repeat_digest=False) -> bool:
        # after refill let prime for 5ml to remove all the slack
        prime = McuCommandMsg.PRIME_Command()
        prime.volume_x10 = volume_x10
        prime.speed_x10 = speed_x10
        prime.motor = motor_index
        response = self.send_prime(prime)
        if response.result != Result.RESULT_OK:
            print("prime error:", response.result)
            return False

        return self.digest_until_not_busy(motor_index, logger=logger, delay_in_ms=delay_in_ms, use_repeat_digest=use_repeat_digest)

    def do_syringe_air_check(self, motor_index: MotorIndex, logger: DigestLogger | None = None, delay_in_ms=10, use_repeat_digest=False) -> bool:
        command = McuCommandMsg.SYRINGE_AIR_CHECK_Command()
        command.motor_index = motor_index
        response = self.send_syringe_air_check(command)
        if response.result != Result.RESULT_OK:
            print("syringe_air_check command failed:", response.result)
            return False
        result = self.digest_until_not_busy(motor_index, logger=logger, delay_in_ms=delay_in_ms, use_repeat_digest=use_repeat_digest)
        if not result:
            return False
        if motor_index != MotorIndex.MOTOR_ALL:
            print("syringe_air_check execution result:", self.get_syringe_state(motor_index))
            return self.get_syringe_state(motor_index) == SyringeState.SYRINGE_STATE_COMPLETED
        else:
            print("syringe_air_check execution results: FLUSH",
                  self.get_syringe_state(MotorIndex.MOTOR_FLUSH),
                  "CONTRAST",
                  self.get_syringe_state(MotorIndex.MOTOR_CONTRAST))
            return (self.get_syringe_state(MotorIndex.MOTOR_FLUSH) == SyringeState.SYRINGE_STATE_COMPLETED
                    and self.get_syringe_state(MotorIndex.MOTOR_CONTRAST) == SyringeState.SYRINGE_STATE_COMPLETED)

    def stop_motor(self, motor_index: MotorIndex = MotorIndex.MOTOR_ALL) -> bool:
        for i in range(3):  # retry 3 times
            command = McuCommandMsg.STOP_MOTOR_Command()
            command.motor = motor_index
            responses = self.send_stop_motor(command)
            if responses.result == Result.RESULT_OK:
                return True
            print("WARNING send_stop_motor failed:", responses)
            time.sleep(0.1)
        print("stop error: failed to stop after 3 attempts")
        return False

    def inject_arm(self, arm_command: INJECT_ARM_Command) -> bool:
        print("ARM:", MessageToDict(arm_command, preserving_proto_field_name=True, use_integers_for_enums=False, always_print_fields_with_no_presence=True))
        response = self.send_inject_arm(arm_command, response_delay=1)    # the arm response take longer time to come back
        if response.result != Result.RESULT_OK:
            print("ARM error:", response.result, message_to_dict(response.data) if response.data else "no data")
            return False
        return True

    def inject_start(self):
        inject_start = McuCommandMsg.INJECT_START_Command()
        response = self.send_inject_start(inject_start)
        if response.result != Result.RESULT_OK:
            print("inject_start error:", response.result)
            return False
        return True

    def start_injection(self, arm_command: INJECT_ARM_Command) -> bool:
        if not self.inject_arm(arm_command):
            return False
        return self.inject_start()

    def inject_hold(self) -> bool:
        cmd = McuCommandMsg.INJECT_HOLD_Command()
        response = self.send_inject_hold(cmd)
        return response.result == Result.RESULT_OK

    def disarm(self) -> bool:
        cmd = McuCommandMsg.DISARM_Command()
        response = self.send_disarm(cmd)
        return response.result == Result.RESULT_OK

    def set_air_detector_thresholds(self, motor_index: MotorIndex, pd1_low, pd1_high, pd2_low) -> bool:
        ad_threshold_command = McuCommandMsg.AD_SET_THRESHOLDS_Command()
        ad_threshold_command.motor_index = motor_index
        ad_threshold_command.pd1_low = pd1_low
        ad_threshold_command.pd1_high = pd1_high
        ad_threshold_command.pd2_low = pd2_low
        response = self.send_ad_set_thresholds(ad_threshold_command, response_delay=0.1)
        return response.result == Result.RESULT_OK

    @staticmethod
    def get_other_motor_index(motor: MotorIndex) -> MotorIndex:
        if motor == MotorIndex.MOTOR_FLUSH:
            return MotorIndex.MOTOR_CONTRAST
        elif motor == MotorIndex.MOTOR_CONTRAST:
            return MotorIndex.MOTOR_FLUSH
        else:
            raise ValueError("Invalid motor index for get_other_motor_index")

    def repeat_digest(self, delay_in_ms=20, repeat_count: int = 10, use_repeat_digest=True) -> bool:
        handler = DigestRepeatHandler(self, repeat_count=repeat_count)
        return handler.read_digests_until_done(delay_in_ms, use_repeat_digest)

    # INJECT_DIGEST ----------------------------------------------------------------------------------------------------

    def inject_digest_until_injector_idle_or_timeout(self, logger: InjectDigestLogger | None = None, min_samples: int = 10, max_duration_in_seconds: int = 0, delay_in_ms=20, use_repeat_digest=False) -> bool:
        handler = InjectDigestRepeatHandler(
            self,
            min_samples=min_samples,
            motor_index=None,
            digest_logger=logger,
            injector_not_busy=True,
            duration_in_seconds=max_duration_in_seconds
        )
        return handler.read_inject_digests_until_done(delay_in_ms=delay_in_ms, use_repeat_digest=use_repeat_digest)

    def inject_digest_until_injector_idle(self, logger: InjectDigestLogger | None = None, min_samples: int = 10, delay_in_ms: int = 20, use_repeat_digest=False) -> bool:
        handler = InjectDigestRepeatHandler(
            self,
            min_samples=min_samples,
            motor_index=None,
            digest_logger=logger,
            injector_not_busy=True
        )
        return handler.read_inject_digests_until_done(delay_in_ms=delay_in_ms, use_repeat_digest=use_repeat_digest)

    def inject_digest_until_timeout(self, logger: InjectDigestLogger | None = None, min_samples: int = 10, max_duration_in_seconds: int = 0, delay_in_ms=20, use_repeat_digest=False) -> bool:
        handler = InjectDigestRepeatHandler(
            self,
            min_samples=min_samples,
            motor_index=None,
            digest_logger=logger,
            injector_not_busy=False,
            duration_in_seconds=max_duration_in_seconds
        )
        return handler.read_inject_digests_until_done(delay_in_ms=delay_in_ms, use_repeat_digest=use_repeat_digest)

    # DIGEST -----------------------------------------------------------------------------------------------------------

    # noinspection DuplicatedCode
    def digest_until_volume_meet(
            self,
            motor_index: MotorIndex,
            target_volume_x10: int,
            volume_tolerance_x10: int = 5,
            delay_in_ms: int = 20,
            logger: DigestLogger | None = None,
            use_repeat_digest = True
    ) -> bool:
        handler = DigestRepeatHandler(
            self,
            motor_index=motor_index,
            target_volume_x10=target_volume_x10,
            target_volume_tolerance_x10=volume_tolerance_x10,
            digest_logger=logger
        )
        return handler.read_digests_until_done(delay_in_ms, use_repeat_digest)

    def digest_until_injector_idle_or_timeout(self, logger: DigestLogger | None = None, max_duration_in_seconds: int = 0, delay_in_ms=20, use_repeat_digest=False) -> bool:
        handler = DigestRepeatHandler(
            self,
            motor_index=None,
            target_volume_x10=None,
            target_volume_tolerance_x10=None,
            digest_logger=logger,
            injector_not_busy=True,
            duration_in_seconds=max_duration_in_seconds
        )
        return handler.read_digests_until_done(delay_in_ms=delay_in_ms, use_repeat_digest=use_repeat_digest)

    def digest_until_timeout(self, logger: DigestLogger | None = None, max_duration_in_seconds: int = 0, delay_in_ms=20, use_repeat_digest=False) -> bool:
        handler = DigestRepeatHandler(
            self,
            motor_index=None,
            target_volume_x10=None,
            target_volume_tolerance_x10=None,
            digest_logger=logger,
            injector_not_busy=False,
            duration_in_seconds=max_duration_in_seconds
        )
        return handler.read_digests_until_done(delay_in_ms=delay_in_ms, use_repeat_digest=use_repeat_digest)

    def digest_until_injector_idle(self, logger: DigestLogger | None = None, delay_in_ms=20, use_repeat_digest=False) -> bool:
        handler = DigestRepeatHandler(
            self,
            motor_index=None,
            target_volume_x10=None,
            target_volume_tolerance_x10=None,
            digest_logger=logger,
            injector_not_busy=True
        )
        return handler.read_digests_until_done(delay_in_ms=delay_in_ms, use_repeat_digest=use_repeat_digest)

    # noinspection DuplicatedCode
    def digest_until_counts(
            self,
            counts: int,
            delay_in_ms: int = 20,
            logger: DigestLogger | None = None,
            use_repeat_digest=False
    ) -> bool:
        handler = DigestRepeatHandler(
            self,
            repeat_count=counts,
            digest_logger=logger
        )
        return handler.read_digests_until_done(delay_in_ms, use_repeat_digest)
    # noinspection DuplicatedCode
    def digest_until_not_busy(
            self,
            motor_index: MotorIndex,
            delay_in_ms: int = 20,
            logger: DigestLogger | None = None,
            use_repeat_digest=True
    ) -> bool:
        handler = DigestRepeatHandler(self, motor_index=motor_index, digest_logger=logger)
        return handler.read_digests_until_done(delay_in_ms, use_repeat_digest)

    # noinspection DuplicatedCode
    def perform_pull_pressure_cal(
            self,
            pull_motor: MotorIndex,
            speed_mlps: float,
            pressure_in_psi: float,
            max_pressure_in_psi: float,
            max_volume_ml: float,
            log_filename: str | None = None,
            delay_in_ms: int = 10,
            use_repeat_digest: bool = False,
            maximum_stroke_duration_seconds=20,
    ) -> bool:

        self.update_digest()
        total_time = max_volume_ml / speed_mlps
        if total_time > maximum_stroke_duration_seconds:
            # trim down the maximum volume base on time + 5ml extra
            new_max_volume_ml = maximum_stroke_duration_seconds * speed_mlps + 5
            if new_max_volume_ml < max_volume_ml:
                max_volume_ml = new_max_volume_ml

        max_volume_x10 = int(max_volume_ml * 10)
        start_vol_x10 = self.get_syringe_volume_x10(pull_motor)
        end_volume_x10 = max_volume_x10 + start_vol_x10

        if self.syringe_state_busy(MotorIndex.MOTOR_ALL):
            print("perform_pull_pressure_cal: motor is busy")
            return False

        if not self.pressure_port_connected():
            print("perform_pull_pressure_cal: pressure port not connected")
            return False

        if not self.plunger_engaged(MotorIndex.MOTOR_FLUSH) or not self.plunger_engaged(MotorIndex.MOTOR_CONTRAST):
            print("perform_pull_pressure_cal: plunger disengaged", self.plunger_engaged(MotorIndex.MOTOR_FLUSH), self.plunger_engaged(MotorIndex.MOTOR_CONTRAST))
            return False

        if log_filename is not None:
            logger = DigestLogger(log_filename)
        else:
            logger = None

        cmd = McuCommandMsg.PULL_PRESSURE_CAL_Command()
        cmd.motor = pull_motor
        cmd.speed_x10 = int(speed_mlps * 10)
        cmd.pressure_psi_x10 = int(pressure_in_psi * 10)
        cmd.max_pressure_psi_x10 = int(max_pressure_in_psi * 10)

        print("pull_pressure_cal:", message_to_dict(cmd))

        for _ in range(3):
            response = self.send_pull_pressure_cal(cmd)
            if response.result == Result.RESULT_OK:
                print("perform_pull_pressure_cal: started")
                break
            # seem like the result can be failed, but it might still work!!! why???
            print("perform_pull_pressure_cal: error retry with result", response.result)
            for _ in range(3):
                # check the syringe state
                self.update_digest(retry_on_error=10)
                if not self.syringe_state_busy(MotorIndex.MOTOR_ALL):
                    time.sleep(delay_in_ms / 1000.0)
                    print("perform_pull_pressure_cal: motor is not busy")
                    continue
                else:
                    print("perform_pull_pressure_cal okay, motor is busy")
                    break #  it is good
            if self.syringe_state_busy(MotorIndex.MOTOR_ALL):
                break # it is busy, let it run
        self.update_digest(retry_on_error=10)

        # wait until volume meet at the fastest possible speed
        try:
            self.digest_until_volume_meet(pull_motor, end_volume_x10, delay_in_ms=delay_in_ms, logger=logger, use_repeat_digest=use_repeat_digest)
            if self.syringe_state_busy(pull_motor):
                self.stop_motor()
                while self.syringe_state_busy(pull_motor, update_digest=True):
                    time.sleep(0.2)
        finally:
            if logger is not None:
                logger.close()
        return True

    def set_pressure_equation_test(self) -> Result:
        # set pressure equation
        # SET_PRESSURE_COEFFICIENTS CONTRAST -180415,-656424, -762874,-637575, -1345332,-618725, -1927791,-599876, -2510249,-581026, -2937149,-550931, -3364049,-520836, -3643068,-487280, -3922088,-453724, -4081551,-423763, -4241015,-393802
        cmd = McuCommandMsg.SET_PRESSURE_COEFFICIENTS_Command()
        cmd.motor_index = MotorIndex.MOTOR_CONTRAST
        cmd.intercept_0, cmd.slope_0 = -180415, -656424
        cmd.intercept_1, cmd.slope_1 = -762874, -637575
        cmd.intercept_2, cmd.slope_2 = -1345332, -618725
        cmd.intercept_3, cmd.slope_3 = -1927791, -599876
        cmd.intercept_4, cmd.slope_4 = -2510249, -581026
        cmd.intercept_5, cmd.slope_5 = -2937149, -550931
        cmd.intercept_6, cmd.slope_6 = -3364049, -520836
        cmd.intercept_7, cmd.slope_7 = -3643068, -487280
        cmd.intercept_8, cmd.slope_8 = -3922088, -453724
        cmd.intercept_9, cmd.slope_9 = -4081551, -423763
        cmd.intercept_10, cmd.slope_10 = -4241015, -393802
        response = self.send_set_pressure_coefficients(cmd)
        return response.result

    def get_pressure_coefficients(self, motor: MotorIndex):
        cmd = McuCommandMsg.GET_PRESSURE_COEFFICIENTS_Command()
        cmd.motor_index = motor
        response = self.send_get_pressure_coefficients(cmd)
        if response.result == Result.RESULT_OK:
            return response.data
        else:
            print("ERROR: get_pressure_coefficients failed.")
            return None

    def fcm_move_pv(self, pv_index, target_position: ValvePosition) -> bool:
        """
        Move the specified pinch valve (pv_index) to the given target_position.
        Returns the response from send_fcm_move.
        """
        cmd = McuCommandMsg.FCM_MOVE_Command()
        cmd.flush_fill_pos = ValvePosition.VALVE_POSITION_UNKNOWN
        cmd.contrast_fill_pos = ValvePosition.VALVE_POSITION_UNKNOWN
        cmd.flush_patient_pos = ValvePosition.VALVE_POSITION_UNKNOWN
        cmd.contrast_patient_pos = ValvePosition.VALVE_POSITION_UNKNOWN
        if pv_index == PinchIndex.PINCH_FLUSH_FILL:
            cmd.flush_fill_pos = target_position
        elif pv_index == PinchIndex.PINCH_FLUSH_PATIENT:
            cmd.flush_patient_pos = target_position
        elif pv_index == PinchIndex.PINCH_CONTRAST_FILL:
            cmd.contrast_fill_pos = target_position
        elif pv_index == PinchIndex.PINCH_CONTRAST_PATIENT:
            cmd.contrast_patient_pos = target_position
        else:
            cmd.flush_fill_pos = target_position
            cmd.contrast_fill_pos = target_position
            cmd.flush_patient_pos = target_position
            cmd.contrast_patient_pos = target_position
        response = self.send_fcm_move(cmd, response_delay=0.1)
        return response.result == Result.RESULT_OK


class DigestRepeatHandler(NgctRepeatHandler):
    def __init__(
            self,
            cli: BinaryMotorController,
            repeat_count: Optional[int] = None,
            motor_index: Optional[MotorIndex] = None,
            target_volume_x10: Optional[int] = None,
            target_volume_tolerance_x10: Optional[int] = None,
            digest_logger: Optional[DigestLogger] = None,
            injector_not_busy: Optional[bool] = None,
            duration_in_seconds: Optional[int] = None
    ):
        super().__init__()
        self.cli = cli
        self._count = 0
        self._max_count = repeat_count
        self._motor_index: MotorIndex | None = motor_index
        self._target_volume_x10 = target_volume_x10
        self._volume_tolerance_x10 = target_volume_tolerance_x10
        self._digest_logger = digest_logger
        self._delay_between_digest_seconds = 0
        self._injector_not_busy = injector_not_busy
        if duration_in_seconds is not None:
            self._duration_in_seconds = duration_in_seconds
        else:
            self._duration_in_seconds = 0
        self._start_time = time.time()

        if self._target_volume_x10 is not None and self._volume_tolerance_x10 is None:
            self._volume_tolerance_x10 = 5

        if self._target_volume_x10 is not None and motor_index is None:
            raise ValueError("motor_index is required when target_volume_x10 is set")

    def __del__(self):
        if self._digest_logger:
            # don't close it because the parent might want to continue use it. Just flush the content and set it to None
            self._digest_logger = None

    def read_digests_until_done(self, delay_in_ms, use_repeat_digest) -> bool:
        self._delay_between_digest_seconds = delay_in_ms / 1000.0
        if use_repeat_digest:
            self.cli.set_repeat_handler(self)
            digest = McuCommandMsg.DIGEST_Command()
            digest.delay_in_ms = delay_in_ms
            response = self.cli.send_digest(digest, response_delay=delay_in_ms / 1000.0)
            result = response.result == Result.RESULT_OK
            self.cli.set_repeat_handler(None)
            return result
        else:
            while True:
                self.cli.update_digest(retry_on_error=20)
                if not self.process_repeat_response(self.cli.last_digest):
                    print("read_digests_until_done: stop repeat handler criteria met")
                    break
            return True

    def process_repeat_response(self, digest_response) -> bool:
        # update the digest with the new digest response
        self.cli.last_digest = digest_response
        self._count += 1
        if self._digest_logger:
            self._digest_logger.write(digest_response)

        if self._count % 100 == 0:
            message_dict = MessageToDict(
                digest_response,
                always_print_fields_with_no_presence=True,
                preserving_proto_field_name=True,
                use_integers_for_enums=False)
            row_data = [str(message_dict[x.name]) for x in DIGEST_Response.DESCRIPTOR.fields]
            line = ",".join(row_data)
            print("Repeat", self._count, line)

            if self._digest_logger: # update the digest logger once in a while
                self._digest_logger.flush()

        time.sleep(self._delay_between_digest_seconds)

        if self._duration_in_seconds > 0:
            elapsed_time = time.time() - self._start_time
            if elapsed_time >= self._duration_in_seconds:
                # print(f"Duration {self._duration_in_seconds} seconds reached, stopping repeat handler.")
                return False

        if self._max_count is not None:
            if self._count >= self._max_count:
                return False

        if self._injector_not_busy and not self.cli.injector_busy():
            return False

        if self._motor_index is not None:
            if not self.cli.syringe_state_busy(self._motor_index):
                return False

            if self._target_volume_x10 is not None:
                volume_x10 = self.cli.get_syringe_volume_x10(self._motor_index)
                if abs(volume_x10 - self._target_volume_x10) < self._volume_tolerance_x10:
                    return False
        return True


class InjectDigestRepeatHandler(NgctRepeatHandler):
    def __init__(
            self,
            cli: BinaryMotorController,
            min_samples: int = 100,
            repeat_count: Optional[int] = None,
            motor_index: Optional[MotorIndex] = None,
            digest_logger: Optional[InjectDigestLogger] = None,
            injector_not_busy: Optional[bool] = None,
            duration_in_seconds: Optional[int] = None
    ):
        super().__init__()
        self.cli = cli
        self._count = 0
        self._min_samples = min_samples
        self._max_count = repeat_count
        self._motor_index: MotorIndex | None = motor_index
        self._digest_logger = digest_logger
        self._delay_between_digest_seconds = 0
        self._injector_not_busy = injector_not_busy
        if duration_in_seconds is not None:
            self._duration_in_seconds = duration_in_seconds
        else:
            self._duration_in_seconds = 0
        self._start_time = time.time()


    def __del__(self):
        if self._digest_logger:
            # don't close it because the parent might want to continue use it. Just flush the content and set it to None
            self._digest_logger = None

    def read_inject_digests_until_done(self, delay_in_ms, use_repeat_digest) -> bool:
        self._delay_between_digest_seconds = delay_in_ms / 1000.0
        if use_repeat_digest:
            self.cli.set_repeat_handler(self)
            digest = McuCommandMsg.INJECT_DIGEST_Command()
            digest.delay_in_ms = delay_in_ms
            response = self.cli.send_inject_digest(digest, response_delay=delay_in_ms / 1000.0)
            result = response.result == Result.RESULT_OK
            self.cli.set_repeat_handler(None)
            return result
        else:
            want_to_stop = False
            while not want_to_stop:
                ok = False
                for i in range(10):  # allow 10 time retries
                    inject_digest = McuCommandMsg.INJECT_DIGEST_Command()
                    inject_digest.delay_in_ms = 0
                    response = self.cli.send_inject_digest(inject_digest, response_delay=delay_in_ms / 1000.0)
                    if response.result == Result.RESULT_OK:
                        ok = True
                        if not self.process_repeat_response(response.data):
                            print("read_inject_digests_until_done: stop repeat handler criteria met")
                            want_to_stop = True
                            break # break the for loop
                    else:
                        time.sleep(0.1)  # wait a bit before retrying
                if not ok:
                    print("Stop repeat handler early due to inject_digest error")
                    break

            return True

    def process_repeat_response(self, id_response: INJECT_DIGEST_Response) -> bool:
        # update the digest with the new digest response
        self._count += 1
        if self._digest_logger:
            self._digest_logger.write(id_response)

        if self._count % 100 == 0:
            # show the user some data
            message_dict = message_to_dict(id_response)
            row_data = [str(message_dict[x.name]) for x in INJECT_DIGEST_Response.DESCRIPTOR.fields]
            line = ",".join(row_data)
            print(f"INJECT_DIGEST[{self._count}]: {line}")

            if self._digest_logger: # update the digest logger once in a while
                self._digest_logger.flush()

        if self._delay_between_digest_seconds:
            time.sleep(self._delay_between_digest_seconds)

        if self._count <= self._min_samples:
            # not checking other condition until the minimum sample reached.
            return True

        if self._duration_in_seconds > 0:
            elapsed_time = time.time() - self._start_time
            if elapsed_time >= self._duration_in_seconds:
                print(f"Duration {self._duration_in_seconds} seconds reached, stopping repeat handler.")
                return False

        if self._max_count is not None:
            if self._count >= self._max_count:
                return False

        if id_response.inject_progress != InjectProgress.INJECT_PROGRESS_IDLE:
            # if it is not idle, then keep waiting
            return True

        if self._motor_index is not None:
            if self._motor_index == MotorIndex.MOTOR_FLUSH:
                if id_response.flush_syringe_state == SyringeState.SYRINGE_STATE_PROCESSING:
                    return True
            elif self._motor_index == MotorIndex.MOTOR_CONTRAST:
                if id_response.contrast_syringe_state == SyringeState.SYRINGE_STATE_PROCESSING:
                    return True
            else:
                if id_response.contrast_syringe_state == SyringeState.SYRINGE_STATE_PROCESSING:
                    return True
                if id_response.flush_syringe_state == SyringeState.SYRINGE_STATE_PROCESSING:
                    return True
        return False




def bitmaps_translation_main():
    import argparse
    parser = argparse.ArgumentParser(description='Motor controller bin bitmap alert interpretation')
    parser.add_argument('--system', type=int, default=0, help='System alert bitmap')
    parser.add_argument('--motor', type=int, default=0, help='Motor  alert bitmap')
    parser.add_argument('--fcm', type=int, default=0, help='FCM alert bitmap')
    parser.add_argument('--hardware', type=int, default=0, help='Hardware bitmap')
    args = parser.parse_args()

    if args.system != 0:
        BinaryMotorController.check_system_alert(args.system)
    if args.motor != 0:
        BinaryMotorController.check_motor_alert(args.motor)
    if args.fcm != 0:
        BinaryMotorController.check_fcm_motor_alert(args.fcm)
    if args.hardware:
        BinaryMotorController.check_hardware_signal_bitmaps(args.hardware)

if __name__ == '__main__':
    bitmaps_translation_main()
