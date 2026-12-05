"""Explicit-port USB stream for the service tool."""
from __future__ import annotations

import os
import time
from datetime import datetime

import serial
from serial.tools import list_ports

from pycli import NgctCliStream, NgctReadError, NgctWriteError


class SelectedUsbStream(NgctCliStream):
    DEFAULT_READ_TIMEOUT = 0.1
    DEFAULT_WRITE_TIMEOUT = 0
    FLUSH_WAIT = 0.002

    def __init__(self):
        super().__init__(read_timeout=self.DEFAULT_READ_TIMEOUT, write_timeout=self.DEFAULT_WRITE_TIMEOUT)
        self.device = None
        self._serial = None
        self._log_file = None
        self._last_log = time.monotonic()
        self._read_timeout = self.DEFAULT_READ_TIMEOUT
        self._write_timeout = self.DEFAULT_WRITE_TIMEOUT

    def _log(self, text):
        if self._log_file is not None:
            now = time.monotonic()
            self._log_file.write(f"[{int((now - self._last_log) * 1000000):6}]{text}\n")
            self._log_file.flush()
            self._last_log = now

    def open(self, *, port, output_dir=None):
        if not isinstance(port, str) or not port.strip():
            raise ValueError("Select the MCU USB port explicitly before connecting.")
        selected = port.strip()
        matches = [info for info in list_ports.comports() if info.device.casefold() == selected.casefold()]
        if len(matches) != 1:
            raise ValueError(f"Selected USB port {selected} is unavailable or ambiguous; no port was opened.")
        device = matches[0].device
        if output_dir is not None:
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            self._log_file = open(
                os.path.join(output_dir, f"mcu_serial_log_{stamp}.txt"), "a", encoding="utf-8"
            )
        try:
            self._serial = serial.Serial(port=device, baudrate=115200, parity=serial.PARITY_NONE,
                                         stopbits=serial.STOPBITS_ONE, bytesize=serial.EIGHTBITS,
                                         timeout=self._read_timeout, write_timeout=self._write_timeout)
            self.device = device
            self._log(f"Opened selected port {device}")
        except Exception:
            self.close()
            raise

    def write(self, bytes_buffer, bytes_to_write, need_flush=False):
        if self._serial is None:
            raise NgctWriteError("USB stream is not open")
        try:
            if need_flush:
                time.sleep(self.FLUSH_WAIT)
                self._serial.reset_input_buffer()
                self._log("reset_input_buffer")
            if bytes_to_write == 0:
                return
            payload = bytes_buffer[:bytes_to_write]
            if bytes_to_write % 64 == 0:
                count = self._serial.write(payload[:-1])
                if count != bytes_to_write - 1:
                    raise NgctWriteError("USB serial write was incomplete")
                count += self._serial.write(payload[-1:])
            else:
                count = self._serial.write(payload)
            self._log(f"write {payload.hex()} -> {count}")
            if count != bytes_to_write:
                raise NgctWriteError("USB serial write was incomplete")
        except (serial.SerialException, OSError) as exc:
            raise NgctWriteError(f"USB serial write failed: {exc}") from exc

    def read(self, bytes_to_read, wanted_exception_on_error=True):
        if self._serial is None:
            raise NgctReadError("USB stream is not open")
        try:
            data = self._serial.read(bytes_to_read)
            self._log(f"read {bytes_to_read}->{len(data)}: {data.hex()}")
        except (serial.SerialException, OSError) as exc:
            if wanted_exception_on_error:
                raise NgctReadError(f"USB serial read failed: {exc}") from exc
            return b""
        if len(data) != bytes_to_read and wanted_exception_on_error:
            raise NgctReadError(f"USB serial read returned {len(data)} of {bytes_to_read} bytes")
        return data

    def get_bytes_available(self):
        return self._serial.in_waiting if self._serial is not None else 0

    def flush(self):
        if self._serial is not None:
            while self._serial.out_waiting:
                time.sleep(0.001)

    def stream_available(self):
        return self._serial is not None and any(
            info.device.casefold() == self.device.casefold() for info in list_ports.comports()
        )

    def get_read_timeout(self):
        return self._read_timeout

    # pycli sets the timeout before every command. pyserial applies each assignment with a full port
    # reconfigure (Get/SetCommState → USB control requests), which blocks in the driver indefinitely when the
    # MCU stops servicing USB, so only reconfigure when the value actually changes.
    def set_read_timeout(self, timeout):
        if timeout == self._read_timeout and (self._serial is None or self._serial.timeout == timeout):
            return
        self._read_timeout = timeout
        if self._serial is not None:
            self._serial.timeout = timeout
        self._log(f"set timeout {timeout}")

    def get_write_timeout(self):
        return self._write_timeout

    def set_write_timeout(self, timeout):
        if timeout == self._write_timeout and (self._serial is None or self._serial.write_timeout == timeout):
            return
        self._write_timeout = timeout
        if self._serial is not None:
            self._serial.write_timeout = timeout
        self._log(f"set write_timeout {timeout}")

    def close(self):
        serial_port, self._serial = self._serial, None
        if serial_port is not None:
            try:
                self._log("Closing stream")
                serial_port.close()
            finally:
                if self._log_file is not None:
                    self._log_file.close()
                    self._log_file = None
        elif self._log_file is not None:
            self._log_file.close()
            self._log_file = None
