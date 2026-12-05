# Agent guide — MCU Service Tool

Standalone Tkinter tool for USB/TCP control of the Actargo MCU or simulator.
This is **not** ActargoS (no host/kiosk/firmware App tree). Do not invent MCU
product semantics; the CLI/protobuf contract comes from `submodules/cli_api`.

## Repository map

| Path | Role |
|------|------|
| `service_tool/` | GUI package (tabs, digest worker, USB/TCP connect, Hardware Info) |
| `cli_motor_controller_bin.py` | Binary CLI helper + FTDI `McuDebugUsbStream` |
| `mcu_tcp_stream.py` | TCP stream to simulator binary/debug ports |
| `firmware_upgrade/` | Vendored FTDI programmer snapshot (not a submodule) |
| `submodules/cli_api/` | `BRD_GxP_NGCT_MCU_API` — CLI/protobuf source of truth |
| `pycli/` | Local junction/symlink → `submodules/cli_api/ngctcli/ngctcli` |
| `tests/` | `unittest` suite |

Setup, run, and EXE build: `README.md`. Create `pycli` with `setup-pycli.cmd`.

## Source of truth

- CLI/protobuf: `submodules/cli_api/specification/mcu_cli_specification.json`.
  Do **not** hand-edit generated `*_pb2.py` / pycli under the submodule.
  Bump the submodule pointer (prefer matching the firmware nest) when the API
  must change; regenerate lives on the API/firmware side.
- FTDI debug text CLI and USB PCDC binary CLI are separate ports. Debug Console
  RX from FTDI must appear in the UI and in `mcu_debug_console_*.log` under
  `--output_dir`; low-level FTDI traffic may also go to `mcu_debug_serial_log_*.txt`.
- Right / contrast motor is contrast-only (see `.cursor/rules/fluid-sides.mdc`).
- Hardware Info / serial register / USB handshake safety: do not weaken recovery
  attestation, quarantine, or register reservation behavior.

## Agent routing

Role defs: `.cursor/agents/`. Rails: `.cursor/rules/service-tool-railguard.mdc`.

| Work | Delegate |
|------|----------|
| Unclear ownership or MCU/CLI meaning | `architect` |
| Implement a planned change | `developer` |
| Tests for new observables | `tester` (same change) |
| After implementation | `rail-reviewer` (read-only) |

## Never

- Treat this repo as ActargoS host/kiosk/firmware; do not add those trees here.
- Hand-edit generated CLI/proto under `submodules/cli_api` or `pycli`.
- Assign saline/`FLUSH` to the right / contrast motor.
- Weaken USB handshake / serial-register safety assertions.
- Commit unless the user asked.
