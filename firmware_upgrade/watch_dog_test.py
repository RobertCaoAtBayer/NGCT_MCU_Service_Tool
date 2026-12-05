"""Trigger watchdog diagnostics over debug UART and verify each captured dump.

The script starts a reader thread that continuously drains the debug port and
writes all received text into ``--output``. For each watchdog command, it also
extracts a command-local slice and validates that slice with
``watchdog_stack_trace.py``.

Example usage:
python watch_dog_test.py --mot ..\..\ActargoMCU\HardwareDebug\ActargoMCU.mot --map ..\..\ActargoMCU\HardwareDebug\ActargoMCU.map --port COM4 --output .

"""

from __future__ import annotations

import argparse
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path

try:
    import serial
except ImportError as import_error:  # pragma: no cover
    serial = None
    SERIAL_IMPORT_ERROR = import_error
else:
    SERIAL_IMPORT_ERROR = None


COMMANDS = (
    "watchdog",
    "debug_string task_assert",
    "debug_string  TASK_MALLOC",
)

WATCHDOG_MARKER = "[WATCHDOG DIAGNOSTIC]"
WDT_STACK_MARKER = "[WDT_STACK]"
RESET_MARKER = "Detected watch-dog reset"
DEFAULT_OUTPUT_FILENAME = "watchdog_full.log"


@dataclass(frozen=True)
class CommandResult:
    command: str
    log_file: Path
    verifier_return_code: int
    verifier_stdout: str
    verifier_stderr: str
    has_watchdog_marker: bool
    has_stack_marker: bool
    has_reset_marker: bool


class TextCollector:
    def __init__(self) -> None:
        self._condition = threading.Condition()
        self._text = ""

    def append(self, text: str) -> None:
        with self._condition:
            self._text += text
            self._condition.notify_all()

    def length(self) -> int:
        with self._condition:
            return len(self._text)

    def slice(self, start: int, end: int | None = None) -> str:
        with self._condition:
            return self._text[start:end]

    def wait_for(self, start: int, marker: str, timeout_s: float) -> bool:
        end_time = time.monotonic() + timeout_s
        with self._condition:
            while marker not in self._text[start:]:
                remaining = end_time - time.monotonic()
                if remaining <= 0:
                    return False
                self._condition.wait(timeout=remaining)
            return True


class ReaderThread(threading.Thread):
    def __init__(
        self,
        serial_port: serial.Serial,
        collector: TextCollector,
        output_file: Path,
    ) -> None:
        super().__init__(daemon=True)
        self._serial_port = serial_port
        self._collector = collector
        self._output_file = output_file
        self._stop_event = threading.Event()
        self._error: Exception | None = None

    @property
    def error(self) -> Exception | None:
        return self._error

    def stop(self) -> None:
        self._stop_event.set()

    def run(self) -> None:
        try:
            self._output_file.parent.mkdir(parents=True, exist_ok=True)
            with self._output_file.open("w", encoding="utf-8", newline="") as stream:
                while not self._stop_event.is_set():
                    chunk = self._serial_port.read(self._serial_port.in_waiting or 1)
                    if not chunk:
                        continue
                    text = chunk.decode("utf-8", errors="replace")
                    stream.write(text)
                    stream.flush()
                    self._collector.append(text)
        except Exception as error:  # pragma: no cover
            self._error = error


def command_slug(command: str) -> str:
    values = []
    for char in command.strip():
        if char.isalnum():
            values.append(char.lower())
        elif char in {" ", "_", "-"}:
            values.append("_")
    slug = "".join(values).strip("_")
    while "__" in slug:
        slug = slug.replace("__", "_")
    return slug or "command"


def command_log_path(output: Path, command_index: int, command: str) -> Path:
    slug = command_slug(command)
    return output.with_name(f"{output.stem}.cmd{command_index:02d}.{slug}.log")


def resolve_output_file(output: Path) -> Path:
    # Allow users to pass a directory (for example --output .) and use a default filename.
    if output.exists() and output.is_dir():
        return output / DEFAULT_OUTPUT_FILENAME
    return output


def run_verifier(
    python_executable: Path,
    verifier_script: Path,
    log_file: Path,
    mot_file: Path,
    map_file: Path,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            str(python_executable),
            str(verifier_script),
            str(log_file),
            str(mot_file),
            str(map_file),
        ],
        capture_output=True,
        text=True,
        check=False,
    )


def execute_commands(
    serial_port: serial.Serial,
    collector: TextCollector,
    output: Path,
    mot_file: Path,
    map_file: Path,
    verifier_script: Path,
    python_executable: Path,
    command_timeout_s: float,
    settle_s: float,
) -> list[CommandResult]:
    results: list[CommandResult] = []

    for command_index, command in enumerate(COMMANDS, start=1):
        print(f"Running command {command_index}/{len(COMMANDS)}: {command}")
        start = collector.length()
        serial_port.write((command + "\r\n").encode("ascii"))
        serial_port.flush()

        # Wait until firmware reports reset, then take a short tail window.
        reset_seen = collector.wait_for(start, RESET_MARKER, command_timeout_s)
        if not reset_seen:
            print(
                f"Warning: did not see '{RESET_MARKER}' within {command_timeout_s:.1f}s for command '{command}'."
            )
        time.sleep(settle_s)

        end = collector.length()
        segment = collector.slice(start, end)
        log_file = command_log_path(output, command_index, command)
        log_file.write_text(segment, encoding="utf-8")

        completed = run_verifier(
            python_executable=python_executable,
            verifier_script=verifier_script,
            log_file=log_file,
            mot_file=mot_file,
            map_file=map_file,
        )
        results.append(
            CommandResult(
                command=command,
                log_file=log_file,
                verifier_return_code=completed.returncode,
                verifier_stdout=completed.stdout,
                verifier_stderr=completed.stderr,
                has_watchdog_marker=WATCHDOG_MARKER in segment,
                has_stack_marker=WDT_STACK_MARKER in segment,
                has_reset_marker=RESET_MARKER in segment,
            )
        )

    return results


def print_summary(results: list[CommandResult]) -> None:
    print("Watchdog command verification summary:")
    for result in results:
        status = "PASS" if result.verifier_return_code == 0 else "FAIL"
        print(f"- [{status}] {result.command}")
        print(f"  log: {result.log_file}")
        print(
            "  markers: "
            f"diagnostic={result.has_watchdog_marker} "
            f"stack={result.has_stack_marker} "
            f"reset={result.has_reset_marker}"
        )
        if result.verifier_return_code != 0:
            if result.verifier_stdout.strip():
                print("  verifier stdout:")
                for line in result.verifier_stdout.strip().splitlines():
                    print(f"    {line}")
            if result.verifier_stderr.strip():
                print("  verifier stderr:")
                for line in result.verifier_stderr.strip().splitlines():
                    print(f"    {line}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Send watchdog commands and verify each stack dump with watchdog_stack_trace.py."
    )
    parser.add_argument("--port", required=True, help="Debug UART port (for example COM9)")
    parser.add_argument(
        "--baud",
        type=int,
        default=115200,
        help="UART baud rate (default: 115200)",
    )
    parser.add_argument(
        "--output",
        type=Path,
        required=True,
        help="Output file for full debug-stream capture",
    )
    parser.add_argument(
        "--mot",
        type=Path,
        required=True,
        help="Firmware MOT passed to watchdog_stack_trace.py",
    )
    parser.add_argument(
        "--map",
        type=Path,
        required=True,
        help="Matching linker MAP passed to watchdog_stack_trace.py",
    )
    parser.add_argument(
        "--verifier-script",
        type=Path,
        default=Path(__file__).with_name("watchdog_stack_trace.py"),
        help="Path to watchdog_stack_trace.py",
    )
    parser.add_argument(
        "--python-exe",
        type=Path,
        default=Path(sys.executable),
        help="Python executable used to run verifier",
    )
    parser.add_argument(
        "--command-timeout-s",
        type=float,
        default=45.0,
        help="Per-command timeout while waiting for reset marker",
    )
    parser.add_argument(
        "--settle-s",
        type=float,
        default=1.0,
        help="Extra capture delay after reset marker",
    )
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()

    if SERIAL_IMPORT_ERROR is not None:
        parser.error(
            "pyserial is required. Install with: pip install pyserial "
            f"(import error: {SERIAL_IMPORT_ERROR})"
        )

    for required_file in (args.mot, args.map, args.verifier_script):
        if not required_file.exists():
            parser.error(f"Missing required file: {required_file}")

    output_file = resolve_output_file(args.output)
    print(f"Capturing debug stream to: {output_file}")

    collector = TextCollector()
    try:
        with serial.Serial(
            args.port,
            baudrate=args.baud,
            timeout=0.1,
            write_timeout=1.0,
        ) as serial_port:
            reader = ReaderThread(serial_port, collector, output_file)
            reader.start()
            time.sleep(0.5)

            results = execute_commands(
                serial_port=serial_port,
                collector=collector,
                output=output_file,
                mot_file=args.mot,
                map_file=args.map,
                verifier_script=args.verifier_script,
                python_executable=args.python_exe,
                command_timeout_s=args.command_timeout_s,
                settle_s=args.settle_s,
            )

            reader.stop()
            reader.join(timeout=2.0)
            if reader.error is not None:
                raise reader.error
    except OSError as error:
        parser.error(str(error))

    print_summary(results)
    return 0 if all(result.verifier_return_code == 0 for result in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
