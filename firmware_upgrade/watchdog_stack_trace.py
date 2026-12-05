"""Reconstruct a best-effort watchdog call trace from an NGCT watchdog log.

usage example:
    python watchdog_stack_trace.py watch_dog_error.txt ActargoMCU.mot ActargoMCU.map
Task: "Heater_task"
"""

from __future__ import annotations

import argparse
import bisect
import re
from dataclasses import dataclass
from pathlib import Path


STACK_HEADER_PATTERN = re.compile(
    r"\[WDT_STACK\]\s+(?:(ISP|USP)\s+)?SP=0x([0-9A-Fa-f]{8})\s+WORDS=(\d+)"
)
STACK_WORD_PATTERN = re.compile(
    r"\[WDT_STACK\]\s+(?:(ISP|USP)\s+)?0x([0-9A-Fa-f]{8}):\s+0x([0-9A-Fa-f]{8})"
)
TIMEOUT_PATTERN = re.compile(
    r'timeout task "([^"]*)", TCB 0x([0-9A-Fa-f]{8}), '
    r"SP 0x([0-9A-Fa-f]{8}), PC 0x([0-9A-Fa-f]{8})"
    r"(?:, PSW 0x([0-9A-Fa-f]{8}))?"
)
FAULT_PATTERN = re.compile(
    r'\[WATCHDOG FAULT\]\s+reason=(\S+)\s+task="([^"]*)"\s+'
    r"TCB 0x([0-9A-Fa-f]{8})\s+extra=(\d+)"
)
LOW_STACK_PATTERN = re.compile(
    r'\[WATCHDOG STACK\]\s+lowest headroom task="([^"]*)"\s+words=(\d+)'
)
SYMBOL_DETAIL_PATTERN = re.compile(
    r"^\s*([0-9A-Fa-f]{8})\s+([0-9A-Fa-f]+)\s+(?:func|entry)\s*,[gl]\b"
)

# Words captured before the tagged ISP/USP format existed are treated as USP.
LEGACY_STACK_TAG = "USP"

# On-chip RAM bounds used by ActargoMCU/src/HAL/HAL_WDT.c stack snapshots.
WATCHDOG_RAM_END_ADDRESS = 0x0007FFFF
# NMI capture helpers in HAL_WDT.c; a PC here is a false exception-frame match.
WATCHDOG_DIAGNOSTIC_SYMBOL_PREFIXES = (
    "_watchdog_diagnostic_",
    "_watchdog_timeout_callback",
)


@dataclass(frozen=True)
class Symbol:
    name: str
    address: int
    size: int

    @property
    def end(self) -> int:
        return self.address + self.size


@dataclass(frozen=True)
class WatchdogFault:
    reason: str
    task_name: str
    task_handle: int
    extra: int


@dataclass(frozen=True)
class WatchdogCapture:
    task_name: str
    task_handle: int
    stack_pointer: int
    program_counter: int
    program_status_word: int | None
    stack_words: tuple[tuple[int, int], ...]
    interrupt_stack_pointer: int | None
    interrupt_stack_words: tuple[tuple[int, int], ...]
    fault: WatchdogFault | None
    low_stack_task_name: str | None
    low_stack_words: int | None


class MotImage:
    def __init__(self) -> None:
        self._bytes: dict[int, int] = {}

    @classmethod
    def load(cls, path: Path) -> MotImage:
        image = cls()
        with path.open(encoding="ascii") as stream:
            for line_number, raw_line in enumerate(stream, start=1):
                line = raw_line.strip()
                if not line or line[:2] not in {"S1", "S2", "S3"}:
                    continue
                image._parse_data_record(line, line_number)
        return image

    def _parse_data_record(self, line: str, line_number: int) -> None:
        try:
            record = bytes.fromhex(line[2:])
        except ValueError as error:
            raise ValueError(f"Invalid MOT hex at line {line_number}") from error

        address_length = {"1": 2, "2": 3, "3": 4}[line[1]]
        if len(record) < address_length + 2 or record[0] != len(record) - 1:
            raise ValueError(f"Invalid MOT record length at line {line_number}")
        if (sum(record) & 0xFF) != 0xFF:
            raise ValueError(f"Invalid MOT checksum at line {line_number}")

        address = int.from_bytes(record[1 : 1 + address_length], byteorder="big")
        data = record[1 + address_length : -1]
        for offset, value in enumerate(data):
            self._bytes[address + offset] = value

    def contains(self, address: int) -> bool:
        return address in self._bytes


def load_symbols(path: Path) -> list[Symbol]:
    symbols: list[Symbol] = []
    pending_name: str | None = None

    with path.open(encoding="utf-8", errors="replace") as stream:
        for raw_line in stream:
            stripped = raw_line.strip()
            detail = SYMBOL_DETAIL_PATTERN.match(raw_line)
            if detail and pending_name:
                symbols.append(
                    Symbol(
                        name=pending_name,
                        address=int(detail.group(1), 16),
                        size=int(detail.group(2), 16),
                    )
                )
                pending_name = None
            elif stripped.startswith("_") and " " not in stripped:
                pending_name = stripped
            elif stripped:
                pending_name = None

    if not symbols:
        raise ValueError(f"No function symbols found in {path}")
    return sorted(symbols, key=lambda symbol: symbol.address)


def load_capture(path: Path) -> WatchdogCapture:
    text = path.read_text(encoding="utf-8", errors="replace")
    timeout_match = TIMEOUT_PATTERN.search(text)
    headers = STACK_HEADER_PATTERN.findall(text)
    if not timeout_match or not headers:
        raise ValueError("Log does not contain watchdog timeout and WDT_STACK headers")

    declared: dict[str, tuple[int, int]] = {}
    for tag, pointer, word_count in headers:
        declared[tag or LEGACY_STACK_TAG] = (int(pointer, 16), int(word_count))

    collected: dict[str, list[tuple[int, int]]] = {"ISP": [], "USP": []}
    for match in STACK_WORD_PATTERN.finditer(text):
        tag = match.group(1) or LEGACY_STACK_TAG
        collected[tag].append((int(match.group(2), 16), int(match.group(3), 16)))

    for tag, (_, expected_words) in declared.items():
        if len(collected[tag]) != expected_words:
            raise ValueError(
                f"{tag} stack log declares {expected_words} words "
                f"but contains {len(collected[tag])}"
            )

    stack_pointer = int(timeout_match.group(3), 16)
    if LEGACY_STACK_TAG not in declared:
        raise ValueError("Log does not contain a USP (task) stack window")
    if stack_pointer != declared[LEGACY_STACK_TAG][0]:
        raise ValueError("Timeout and stack-header SP values do not match")

    fault_match = FAULT_PATTERN.search(text)
    fault = (
        WatchdogFault(
            reason=fault_match.group(1),
            task_name=fault_match.group(2),
            task_handle=int(fault_match.group(3), 16),
            extra=int(fault_match.group(4)),
        )
        if fault_match
        else None
    )

    low_stack_match = LOW_STACK_PATTERN.search(text)
    program_status_word = timeout_match.group(5)

    return WatchdogCapture(
        task_name=timeout_match.group(1),
        task_handle=int(timeout_match.group(2), 16),
        stack_pointer=stack_pointer,
        program_counter=int(timeout_match.group(4), 16),
        program_status_word=(
            int(program_status_word, 16) if program_status_word else None
        ),
        stack_words=tuple(collected[LEGACY_STACK_TAG]),
        interrupt_stack_pointer=declared["ISP"][0] if "ISP" in declared else None,
        interrupt_stack_words=tuple(collected["ISP"]),
        fault=fault,
        low_stack_task_name=low_stack_match.group(1) if low_stack_match else None,
        low_stack_words=int(low_stack_match.group(2)) if low_stack_match else None,
    )


def resolve_symbol(
    address: int, symbols: list[Symbol], symbol_addresses: list[int]
) -> Symbol | None:
    index = bisect.bisect_right(symbol_addresses, address) - 1
    if index < 0:
        return None
    symbol = symbols[index]
    return symbol if symbol.address <= address < symbol.end else None


def is_valid_user_stack_pointer(stack_pointer: int) -> bool:
    """Match HAL_WDT.c: 32-bit aligned and inside on-chip RAM."""
    return (
        0 <= stack_pointer <= WATCHDOG_RAM_END_ADDRESS
        and (stack_pointer % 4) == 0
    )


def is_watchdog_diagnostic_symbol(symbol_name: str) -> bool:
    """True when the symbol is part of the WDT NMI capture path in HAL_WDT.c."""
    return symbol_name.startswith(WATCHDOG_DIAGNOSTIC_SYMBOL_PREFIXES)


def reconstruct_trace(
    capture: WatchdogCapture, symbols: list[Symbol], image: MotImage
) -> list[tuple[str, int, Symbol, int | None]]:
    symbol_addresses = [symbol.address for symbol in symbols]
    frames: list[tuple[str, int, Symbol, int | None]] = []

    pc_symbol = resolve_symbol(capture.program_counter, symbols, symbol_addresses)
    if pc_symbol:
        frames.append(("PC", capture.program_counter, pc_symbol, None))

    seen = {capture.program_counter}
    # The NMI exception frame lives on the interrupt stack, so scan it first.
    for source, words in (
        ("ISP", capture.interrupt_stack_words),
        ("USP", capture.stack_words),
    ):
        for stack_address, word in words:
            symbol = resolve_symbol(word, symbols, symbol_addresses)
            if symbol and image.contains(word) and word not in seen:
                frames.append((source, word, symbol, stack_address))
                seen.add(word)
    return frames


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Resolve an NGCT watchdog stack snapshot using matching MOT and MAP files."
    )
    parser.add_argument("log_filename", type=Path, help="Saved MCU watchdog console log")
    parser.add_argument("mot_filename", type=Path, help="Exact firmware MOT file")
    parser.add_argument("map_filename", type=Path, help="Matching CCRX linker MAP file")
    args = parser.parse_args()

    try:
        capture = load_capture(args.log_filename)
        symbols = load_symbols(args.map_filename)
        image = MotImage.load(args.mot_filename)
        frames = reconstruct_trace(capture, symbols, image)
    except (OSError, ValueError) as error:
        parser.error(str(error))

    usp_valid = is_valid_user_stack_pointer(capture.stack_pointer)
    pc_frame = next((frame for frame in frames if frame[0] == "PC"), None)
    pc_in_diagnostic = (
        pc_frame is not None and is_watchdog_diagnostic_symbol(pc_frame[2].name)
    )

    print(f'Task: "{capture.task_name}"')
    print(f"TCB:  0x{capture.task_handle:08X}")
    print(f"SP:   0x{capture.stack_pointer:08X}")
    print(f"PC:   0x{capture.program_counter:08X}")
    if capture.program_status_word is not None:
        print(f"PSW:  0x{capture.program_status_word:08X}")
    if capture.interrupt_stack_pointer is not None:
        print(f"ISP:  0x{capture.interrupt_stack_pointer:08X}")
    if capture.fault is not None:
        print(
            f'Fault: {capture.fault.reason} in task "{capture.fault.task_name}" '
            f"(TCB 0x{capture.fault.task_handle:08X}, extra={capture.fault.extra})"
        )
    if capture.low_stack_task_name is not None:
        print(
            f'Lowest stack headroom: "{capture.low_stack_task_name}" '
            f"{capture.low_stack_words} words"
        )
    if not usp_valid:
        print(
            "Warning: USP is corrupt (outside on-chip RAM or unaligned); "
            "task stack window is unusable."
        )
    if pc_in_diagnostic:
        print(
            "Warning: PC resolves into watchdog_diagnostic_* / "
            "watchdog_timeout_callback; treat it as a false exception-frame "
            "match and prefer raw ISP words."
        )
    print()
    print("Best-effort call trace:")
    if not frames:
        print("  No function addresses could be resolved.")
        return 1

    for frame_index, (source, address, symbol, stack_address) in enumerate(frames):
        location = (
            f"{source} stack 0x{stack_address:08X}"
            if stack_address is not None
            else source
        )
        print(
            f"  #{frame_index:02d} 0x{address:08X} "
            f"{symbol.name}+0x{address - symbol.address:X} ({location})"
        )

    print()
    print(
        "Note: stack frames are candidate code addresses found in raw stack data; "
        "optimized code may prevent a complete or exact unwind."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
