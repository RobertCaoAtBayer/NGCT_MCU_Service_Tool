"""TCP NgctCliStream for talking to mcu_simulator over the binary CLI port."""

import select
import socket
import time

from pycli import NgctCliLogger, NgctCliStream, NgctReadError, NgctWriteError


class McuTcpStream(NgctCliStream):
    """NgctCliStream that connects to mcu_simulator as a TCP client.

    Default endpoint is 127.0.0.1:5555 (binary nanopb CLI). The debug text CLI
    is 5556 (`DEFAULT_DEBUG_PORT`).

    Usage:
        stream = McuTcpStream()
        stream.open(host="127.0.0.1", port=5555)
    """

    DEFAULT_HOST = "127.0.0.1"
    DEFAULT_PORT = 5555
    DEFAULT_DEBUG_PORT = 5556
    DEFAULT_READ_TIMEOUT = 0.1
    DEFAULT_WRITE_TIMEOUT = 0.1
    DEFAULT_CONNECT_TIMEOUT = 5.0
    _PEEK_SIZE = 65536

    def __init__(self, logging: NgctCliLogger = None, read_timeout: float = DEFAULT_READ_TIMEOUT,
                 write_timeout: float = DEFAULT_WRITE_TIMEOUT, host: str = DEFAULT_HOST,
                 port: int = DEFAULT_PORT, connect_timeout: float = DEFAULT_CONNECT_TIMEOUT):
        super().__init__(logging, write_timeout, read_timeout)
        self.__sock: socket.socket | None = None
        self.__host = host
        self.__port = int(port)
        self.__read_timeout = read_timeout
        self.__write_timeout = write_timeout
        self.__connect_timeout = connect_timeout

    @property
    def host(self) -> str:
        return self.__host

    @property
    def port(self) -> int:
        return self.__port

    def write(self, bytes_buffer: bytes, bytes_to_write: int, need_flush: bool = False):
        """Write bytes to the MCU simulator TCP socket.
        :param bytes_buffer: buffer containing bytes to write
        :param bytes_to_write: int number of bytes to write
        :param need_flush: if True, discard unread RX data before writing
        :raises NgctWriteError: if write failed
        """
        sock = self._require_socket("write")
        if need_flush:
            self._drain_rx()

        if bytes_to_write == 0:
            return

        payload = bytes_buffer[0:bytes_to_write]
        self._apply_timeout(self.__write_timeout)
        try:
            sock.sendall(payload)
        except (TimeoutError, socket.timeout):
            error_msg = "TCP write timeout occurred."
            self.log.log_error("McuTcpStream write - " + error_msg)
            raise NgctWriteError(error_msg)
        except OSError as exc:
            error_msg = f"TCP write failed: {exc}"
            self.log.log_error("McuTcpStream write - " + error_msg)
            raise NgctWriteError(error_msg) from exc

        self.log.log_debug(str(bytes_to_write))

    def read(self, bytes_to_read: int, wanted_exception_on_error=True) -> bytes:
        """Read bytes from the MCU simulator TCP socket.
        :param bytes_to_read: number of bytes to read
        :param wanted_exception_on_error: if True, raise exception on short read
        :return: bytes read
        :rtype: bytes
        :raises NgctReadError: if read failed
        """
        sock = self._require_socket("read")
        previous_timeout = sock.gettimeout()
        chunks = bytearray()
        remaining = bytes_to_read
        deadline = None if self.__read_timeout is None else (time.monotonic() + self.__read_timeout)

        try:
            while remaining > 0:
                if deadline is not None:
                    leftover = deadline - time.monotonic()
                    if leftover <= 0:
                        break
                    sock.settimeout(leftover)
                else:
                    sock.settimeout(None)
                try:
                    data = sock.recv(remaining)
                except (TimeoutError, socket.timeout):
                    break
                except OSError as exc:
                    error_msg = f"TCP read failed: {exc}"
                    self.log.log_error("McuTcpStream read - " + error_msg)
                    if wanted_exception_on_error:
                        raise NgctReadError(error_msg) from exc
                    break
                if not data:
                    break
                chunks.extend(data)
                remaining -= len(data)
        finally:
            sock.settimeout(previous_timeout)

        bytes_read = bytes(chunks)
        number_bytes_read = len(bytes_read)
        if number_bytes_read != bytes_to_read:
            error_msg = (f"Comms error read bytes {number_bytes_read} does not match "
                         f"number of bytes to read {bytes_to_read} ")
            if wanted_exception_on_error:
                self.log.log_error("McuTcpStream read - " + error_msg)
                raise NgctReadError(error_msg)

        return bytes_read

    def flush(self):
        return None

    def calc_crc(self, data: bytes, data_size: int) -> int:
        return super().calc_crc(data, data_size)

    def open(self, **connectParams) -> None:
        """Open a TCP connection to mcu_simulator.

        :param connectParams: host/ip/address: simulator IPv4/IPv6/hostname
        :param connectParams: port: TCP port (default 5555, binary CLI)
        :param connectParams: connect_timeout: seconds to wait for accept
        :param connectParams: logging: NgctCliLogger
        """
        logging = connectParams.get("logging")
        if logging:
            self.log = logging

        host = connectParams.get("host")
        if host is None:
            host = connectParams.get("ip")
        if host is None:
            host = connectParams.get("address")
        if host is None:
            host = self.__host

        port = connectParams.get("port", self.__port)
        connect_timeout = connectParams.get("connect_timeout", self.__connect_timeout)

        self.close()
        self.__host = str(host)
        self.__port = int(port)
        self.__connect_timeout = connect_timeout

        try:
            sock = socket.create_connection((self.__host, self.__port), timeout=self.__connect_timeout)
        except OSError as exc:
            error_msg = f"Failed to connect to MCU simulator at {self.__host}:{self.__port}: {exc}"
            self.log.log_error("McuTcpStream open - " + error_msg)
            raise ConnectionError(error_msg) from exc

        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.__sock = sock
        self._apply_timeout(self.__read_timeout)
        self.log.log_info(f"Connected to MCU simulator at {self.__host}:{self.__port}")

    def stream_available(self) -> bool:
        sock = self.__sock
        if sock is None:
            return False
        try:
            readable, _, errored = select.select([sock], [], [sock], 0)
            if errored:
                return False
            if not readable:
                return True
            peeked = sock.recv(1, socket.MSG_PEEK)
            return len(peeked) > 0
        except OSError:
            return False

    def close(self) -> None:
        sock = self.__sock
        self.__sock = None
        if sock is None:
            return
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            sock.close()
        except OSError:
            pass

    def get_bytes_available(self) -> int:
        sock = self.__sock
        if sock is None:
            return 0
        previous = sock.gettimeout()
        try:
            readable, _, _ = select.select([sock], [], [], 0)
            if not readable:
                return 0
            sock.settimeout(0)
            peeked = sock.recv(self._PEEK_SIZE, socket.MSG_PEEK)
            return len(peeked)
        except (BlockingIOError, InterruptedError, TimeoutError, OSError):
            return 0
        finally:
            try:
                sock.settimeout(previous)
            except OSError:
                pass

    def get_read_timeout(self):
        if self.__sock is None:
            return self.__read_timeout
        return self.__sock.gettimeout()

    def set_read_timeout(self, timeout: float):
        self.__read_timeout = timeout
        self._apply_timeout(timeout)

    def get_write_timeout(self):
        return self.__write_timeout

    def set_write_timeout(self, timeout: float):
        self.__write_timeout = timeout

    def _require_socket(self, action: str) -> socket.socket:
        sock = self.__sock
        if sock is None:
            error_msg = "TCP socket is not open"
            if action == "write":
                self.log.log_error("McuTcpStream write - " + error_msg)
                raise NgctWriteError(error_msg)
            self.log.log_error("McuTcpStream read - " + error_msg)
            raise NgctReadError(error_msg)
        return sock

    def _apply_timeout(self, timeout: float | None):
        if self.__sock is not None:
            self.__sock.settimeout(timeout)

    def _drain_rx(self):
        sock = self.__sock
        if sock is None:
            return
        previous = sock.gettimeout()
        try:
            sock.settimeout(0)
            while True:
                try:
                    data = sock.recv(4096)
                except (BlockingIOError, TimeoutError, socket.timeout):
                    break
                if not data:
                    break
        finally:
            sock.settimeout(previous)

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass
