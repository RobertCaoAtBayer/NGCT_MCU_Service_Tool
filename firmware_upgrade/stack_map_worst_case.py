"""Extract compact worst-case ISR stack numbers from a CCRX -stack map file.

Usage examples:
    python stack_map_worst_case.py ActargoMCU_stack.map
    python stack_map_worst_case.py ActargoMCU_stack.map --symbol _SomeSymbol --json
    python stack_map_worst_case.py ActargoMCU_stack.map --markdown
"""

from __future__ import annotations

import argparse
import json
import re
from dataclasses import dataclass
from pathlib import Path

# Default symbols from the NGCT motor ISR path.
DEFAULT_SYMBOLS = (
    "_HAL_motor_interrupt_update_linear_position_with_incremental_decoder",
    "_HAL_motor_adjust_incremental_decoder_index_position",
)

SYMBOL_LINE_PATTERN = re.compile(r"^\s*(_[A-Za-z0-9_]+)\s*$")
CALL_PATH_VALUE_PATTERN = re.compile(r"\b(\d{3,4})\([0-9A-Fa-f]+:P\)")


@dataclass(frozen=True)
class SymbolOccurrence:
    line_number: int
    call_path_values: tuple[int, ...]


@dataclass(frozen=True)
class SymbolReport:
    symbol: str
    occurrence_count: int
    call_path_entry_count: int
    worst_case: int | None
    min_case: int | None
    unique_values: tuple[int, ...]
    source_lines: tuple[int, ...]


def _collect_symbol_occurrence(lines: list[str], index: int) -> SymbolOccurrence:
    values: list[int] = []

    for next_index in range(index + 1, len(lines)):
        line = lines[next_index]
        if next_index > index + 1 and SYMBOL_LINE_PATTERN.match(line):
            break
        if line.startswith("FILE=") or line.startswith("SECTION="):
            break

        for match in CALL_PATH_VALUE_PATTERN.finditer(line):
            values.append(int(match.group(1)))

    return SymbolOccurrence(line_number=index + 1, call_path_values=tuple(values))


def find_symbol_reports(map_text: str, symbols: list[str]) -> list[SymbolReport]:
    lines = map_text.splitlines()
    reports: list[SymbolReport] = []

    for symbol in symbols:
        occurrences: list[SymbolOccurrence] = []
        for index, line in enumerate(lines):
            if line.strip() == symbol:
                occurrences.append(_collect_symbol_occurrence(lines, index))

        all_values: list[int] = []
        source_lines: list[int] = []
        for occurrence in occurrences:
            if occurrence.call_path_values:
                all_values.extend(occurrence.call_path_values)
                source_lines.append(occurrence.line_number)

        unique_values = tuple(sorted(set(all_values)))
        reports.append(
            SymbolReport(
                symbol=symbol,
                occurrence_count=len(occurrences),
                call_path_entry_count=len(all_values),
                worst_case=max(all_values) if all_values else None,
                min_case=min(all_values) if all_values else None,
                unique_values=unique_values,
                source_lines=tuple(source_lines),
            )
        )

    return reports


def _render_table(reports: list[SymbolReport]) -> str:
    headers = [
        "Symbol",
        "Worst",
        "Min",
        "CallEntries",
        "Occurrences",
        "MapLines",
        "UniqueValues",
    ]
    rows = [headers]

    for report in reports:
        rows.append(
            [
                report.symbol,
                "-" if report.worst_case is None else str(report.worst_case),
                "-" if report.min_case is None else str(report.min_case),
                str(report.call_path_entry_count),
                str(report.occurrence_count),
                "-" if not report.source_lines else ",".join(map(str, report.source_lines)),
                "-"
                if not report.unique_values
                else ",".join(str(value) for value in report.unique_values),
            ]
        )

    widths = [max(len(row[column]) for row in rows) for column in range(len(headers))]

    def format_row(row: list[str]) -> str:
        return " | ".join(
            value.ljust(widths[column]) for column, value in enumerate(row)
        )

    separator = "-+-".join("-" * width for width in widths)
    lines = [format_row(rows[0]), separator]
    lines.extend(format_row(row) for row in rows[1:])
    return "\n".join(lines)


def _render_markdown_table(reports: list[SymbolReport]) -> str:
    lines = [
        "| Symbol | Worst | Min | CallEntries | Occurrences | MapLines | UniqueValues |",
        "|---|---:|---:|---:|---:|---|---|",
    ]

    for report in reports:
        map_lines = (
            "-" if not report.source_lines else ",".join(map(str, report.source_lines))
        )
        unique_values = (
            "-" if not report.unique_values else ",".join(str(value) for value in report.unique_values)
        )
        worst = "-" if report.worst_case is None else str(report.worst_case)
        min_case = "-" if report.min_case is None else str(report.min_case)

        lines.append(
            "| "
            f"{report.symbol} | {worst} | {min_case} | "
            f"{report.call_path_entry_count} | {report.occurrence_count} | "
            f"{map_lines} | {unique_values} |"
        )

    return "\n".join(lines)


def _load_symbols(args: argparse.Namespace) -> list[str]:
    selected_symbols = list(args.symbol)

    if args.symbols_file is not None:
        for raw_line in args.symbols_file.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw_line.strip()
            if line and not line.startswith("#"):
                selected_symbols.append(line)

    deduplicated: list[str] = []
    seen: set[str] = set()
    for symbol in selected_symbols:
        if symbol not in seen:
            deduplicated.append(symbol)
            seen.add(symbol)
    return deduplicated


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Parse CCRX stack map call-path numbers into a compact worst-case table."
    )
    parser.add_argument("map_file", type=Path, help="Path to ActargoMCU_stack.map")
    parser.add_argument(
        "--symbol",
        action="append",
        default=list(DEFAULT_SYMBOLS),
        help="Symbol to include (repeatable). Defaults to motor ISR symbols.",
    )
    parser.add_argument(
        "--symbols-file",
        type=Path,
        default=None,
        help="Optional text file of symbols (one per line; '#' comments supported).",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Optional output file path. Use '-' for stdout. When omitted, output is printed to stdout.",
    )
    output_group = parser.add_mutually_exclusive_group()
    output_group.add_argument(
        "--json",
        action="store_true",
        help="Emit JSON instead of plain table output.",
    )
    output_group.add_argument(
        "--markdown",
        action="store_true",
        help="Emit a Markdown table (useful for PR comments/reports).",
    )
    args = parser.parse_args()

    try:
        symbols = _load_symbols(args)
        map_text = args.map_file.read_text(encoding="utf-8", errors="replace")
    except OSError as error:
        parser.error(str(error))

    reports = find_symbol_reports(map_text, symbols)

    if args.json:
        payload = [
            {
                "symbol": report.symbol,
                "worst_case": report.worst_case,
                "min_case": report.min_case,
                "call_path_entry_count": report.call_path_entry_count,
                "occurrence_count": report.occurrence_count,
                "source_lines": list(report.source_lines),
                "unique_values": list(report.unique_values),
            }
            for report in reports
        ]
        content = json.dumps(payload, indent=2)
    elif args.markdown:
        content = _render_markdown_table(reports)
    else:
        content = _render_table(reports)

    try:
        if args.output is None or str(args.output) == "-":
            print(content)
        else:
            args.output.write_text(content + "\n", encoding="utf-8")
    except OSError as error:
        parser.error(str(error))

    missing = [report.symbol for report in reports if report.worst_case is None]
    return 1 if missing else 0


if __name__ == "__main__":
    raise SystemExit(main())
