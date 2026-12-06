# MCU Service Tool

Standalone Tkinter desktop tool for USB or TCP control of the Actargo MCU / simulator.

Cursor agents: see [`AGENTS.md`](AGENTS.md) and `.cursor/rules/` / `.cursor/agents/`.

## Clone and setup

```
git clone --recurse-submodules <this-repo-url>
cd NGCT_MCU_Service_Tool
```

If the clone already exists without submodules:

```
git submodule update --init --recursive
```

### pycli (CLI protobuf transport)

`pycli` comes from the `BRD_GxP_NGCT_MCU_API` git submodule at `submodules/cli_api`. Create a local junction (Windows) or symlink (Linux) named `pycli`:

```
setup-pycli.cmd
```

Equivalent manually:

```
mklink /J pycli submodules\cli_api\ngctcli\ngctcli
```

Linux: `ln -s submodules/cli_api/ngctcli/ngctcli pycli`

**Notes:**
- Run Command Prompt as Administrator if `mklink` fails.
- Do not hand-edit generated `*_pb2.py` under the submodule. To bump the CLI API, update the `submodules/cli_api` pointer (prefer matching the firmware nest used by your MCU build).

### Python deps

```
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
```

On Windows, launch with `python -m service_tool` from the activated environment;
`python3` may resolve to the Microsoft Store alias instead. Debug USB detection
uses D2XX's exact `NGCT` description to identify the FTDI device. Its Windows VCP
may be named `USB Serial Port (COM26)` rather than `NGCT`: the tool accepts that
generic description only with a matching D2XX VID/PID and serial number
(optionally suffixed with `A` by the FTDI driver). Unrelated FTDI adapters are
not selected.

### Firmware upgrade scripts

`firmware_upgrade/` is a **vendored snapshot** of MCU `python_scripts/firmware_upgrade` (`ngct_ftdi_programmer`, `mot_crc_sign`, …). Sync that tree from `BRD_GxP_NGCT_MCU` when programmer behavior changes; it is not a submodule.

### macOS: FTDI D2XX (required for firmware upgrade)

The Python package `ftd2xx` (in `requirements.txt`) is not enough on its own. Firmware upgrade uses D2XX CBUS bit-bang on the **NGCT** FTDI; that needs FTDI’s native `libftd2xx` and a free USB claim (Apple’s VCP must not own the device).

**1. Install the D2XX library** (from [FTDI D2XX Drivers](https://ftdichip.com/drivers/d2xx-drivers/), macOS package — currently 1.4.36):

```bash
# Mount the DMG (path may vary), then:
sudo mkdir -p /usr/local/lib /usr/local/include
sudo cp /Volumes/dmg/release/build/libftd2xx.1.4.36.dylib /usr/local/lib/
sudo ln -sf /usr/local/lib/libftd2xx.1.4.36.dylib /usr/local/lib/libftd2xx.dylib
sudo cp /Volumes/dmg/release/ftd2xx.h /Volumes/dmg/release/WinTypes.h /usr/local/include/
```

Confirm: `/usr/local/lib/libftd2xx.dylib` exists and `python -c "import ftd2xx; print(ftd2xx.getLibraryVersion())"` works in the Service Tool venv.

**2. Free NGCT from AppleUSBFTDI** — otherwise `ftd2xx.createDeviceInfoList()` returns `0` even with the library installed. Apple’s DriverKit VCP (`AppleUSBFTDI`) matches FTDI VID/PID `0403:6001` and creates `/dev/cu.usbserial-*`.

- Preferred (survives reboot): install FTDI **D2xxHelper** from the same D2XX download page, reboot, reconnect the NGCT cable.
- Temporary (until reboot; often fails on recent macOS DriverKit):  
  `sudo kextunload -b com.apple.driver.AppleUSBFTDI`

**3. Verify D2XX sees NGCT** (description must be exactly `NGCT`; do not use a USB-RS485 cable):

```bash
python -c "import ftd2xx as f; n=f.createDeviceInfoList(); print('count', n);
[print(f.getDeviceInfoDetail(i)) for i in range(n)]"
```

**Notes:**
- Debug Console prefers D2XX (`NGCT`) then serial-number correlation to a VCP node (`/dev/cu.usbserial-…`) that also has description exactly `NGCT`. If D2XX sees no NGCT (e.g. AppleUSBFTDI owns the device), Darwin/Linux fall back to the first VCP whose description is exactly `NGCT`. D2xxHelper may remove `cu.usbserial` nodes so Debug Console preflight fails until VCP is restored; firmware flash still uses D2XX after Service Tool closes the ports.
- MCU binary CLI (PCDC) is separate: `/dev/cu.usbmodem…` (product `ACTARGO MOTOR CONTROLLER`). It does not use D2XX.

## Run

From the repo root, with `pycli` linked and deps installed:

```
python -m service_tool
python -m service_tool --tcp 127.0.0.1:5555
python -m service_tool --output_dir D:\logs --db_dir D:\register
```

### Build Windows EXE

From the repository root, activate the virtual environment with the project
dependencies installed (including PyInstaller), then run:

```
make-exe.cmd
```

The script uses the active virtual environment's Python. If no virtual
environment is active, it looks for
`%LOCALAPPDATA%\Programs\Python\Python313\python.exe`. PyInstaller writes
`ServiceTool.exe` to `..\build\dist\` and temporary build files to
`..\build\work\` (both relative to the repository root). The onefile build
excludes unused scientific packages from the shared venv to keep size down;
`sqlite3` and `ftd2xx` remain available.

- **USB** (default): before the GUI starts, requires an MCU PCDC port (Windows: `USB Serial Device`; macOS: `/dev/cu.usbmodem…`) and an NGCT FTDI debug port (D2XX `NGCT` with serial-correlated VCP; on Darwin/Linux, exact-`NGCT` VCP if D2XX is empty). If either is missing, the process prints an error to stderr and exits without opening the GUI. On success it auto-connects both streams. Firmware upgrade on macOS also needs D2XX — see **macOS: FTDI D2XX** above.
- **TCP** (`--tcp HOST:PORT`): binary CLI to that endpoint; debug CLI to `HOST:(PORT+1)` (example `--tcp 127.0.0.1:5555` → debug `5556`). Start the simulator first. The **Simulator** tab appears for a live TCP session and sends `DEBUG_STRING` actions (install syringe, find-plunger position, motor volume, fluid type, hardware signals).
- **`--output_dir`**: digest CSV and USB serial logs. Empty/omitted defaults to `~/actargo_service_tool/<tool_version>/` (currently `0.1.0`).
- **`--db_dir`**: serial register (`serial_numbers.db`), Hardware Info defaults, plot config, and protocol library JSON. Empty/omitted defaults to `~/actargo_service_tool/db/` (shared across tool versions). On first use package seeds under `service_tool/defaults/` are copied here if missing; the tool always loads the copies under `--db_dir`.
- Auto-connect requests service mode and starts DIGEST every 100 ms. The checked-out firmware reports service mode as unsupported. Use Disconnect before closing the window if another client needs the port; restart the tool to reconnect.

### Tests

```
python -m unittest discover -s tests -p "test_*.py"
```

## Hardware Info

The **Hardware Info** tab provides Read All, per-board Update and Auto, and Auto All for a USB-connected MCU. Commands use the binary protobuf protocol. Hardware info is unavailable over TCP because the current simulator handlers do not persist it.

New-row defaults and display order are configured in `hardware_info_defaults.json` under `--db_dir` (seeded from `service_tool\defaults\hardware_info_defaults.json` when absent). The `boards` array contains entries with `board`, `revision`, `manufacture_serial`, and `firmware_behavior_id` keys; every shipped firmware behavior ID is `1`. SubSystemSN starts blank. Board names must exist in the protocol and the serial allocator; the JSON does not change allocator prefixes or column layout. Restart the tool after editing the file under `--db_dir`. Invalid or missing configuration is reported and disables this tab. The literal `N/A` can be written; replace any `?` value before programming that row.

`MP` is not supported because its firmware identity handler does not persist data. MCU serial numbers are limited to 31 UTF-8 bytes to match firmware storage.

Disconnecting clears the rows and restores the loaded defaults, preventing values from one MCU being carried over to another.

Auto and Auto All still GET each board, skip boards that already have a configured SubSystemSN or a non-empty ManufacturingSN, allocate a serial in the existing register, and immediately USB SET blank boards after the operator safety acknowledgement. They ignore edited entry templates and empty/readback fields: SubSystemSN is submitted and displayed **empty**, Revision and FirmwareBehavior come exactly from the startup-loaded JSON, and ManufacturingSN is the literal JSON `manufacture_serial` prefix concatenated with the allocated counter digits only (the 2-letter allocator family prefix is omitted). For example, FLUSH_AD submits `PA1901-VV1-WVTR-000001`; `N/A` is also concatenated literally (DOOR: `N/A000001`), as is an empty prefix. Unresolved `?` defaults are rejected. The complete ManufacturingSN must fit 32 UTF-8 bytes: predictable overflow is rejected before allocation, and the actual payload is checked again before SET. Manual Update still uses the entered fields.

The raw allocation (for example, `AD000001`) remains the `issued_serial.serial` database key and the explicit reservation, confirmation, and failure/late-outcome reporting key; the empty SubSystemSN is never reserved or confirmed as that key. Invalid payloads discovered after allocation leave the raw key reserved as uncertain and do not send SET.

The service tool uses its local copy of `serial_allocator.py` and `serial_numbers.db` under `--db_dir` (default `~/actargo_service_tool/db/`). Use the same database directory for all Service Tool instances assigning serials: uniqueness is limited to serials known to that register. Auto reads the board before writing and skips boards with a configured SubSystemSN or non-empty ManufacturingSN. Successful writes are registered. A manual Update first reads the current SubSystemSN. An empty Update clears the board; a non-blank Update that changes the on-device serial to a different value SETs the new serial and, on success, marks the previous serial `source='removed'` only when it is registered for the same board type. If the previous on-device serial is registered for a different board type, the hardware is still updated and that other registration is left unchanged. Replacing with the same serial does not mark it removed. The tool migrates the shared `issued_serial.source` constraint to accept `removed` automatically; re-registering a removed serial for the same board type restores it as `manual`.

Service Tool instances coordinate through a SQLite sidecar named `<canonical-register-path>.service-tool.guard.db`. The register must use a shared filesystem path with reliable SQLite locking, not an in-memory database, SQLite URI, or multiply hard-linked file. Do not remove or replace the sidecar while the tool is running. The legacy reference GUI does not use this guard and is being retired; until then, operators must not run it or other uncoordinated serial-writing tools concurrently. The tool asks for this acknowledgment before each write action.

The register identifies a serial by board type, not by physical board. A manual update using a serial already registered for the same board type cannot distinguish the original board from another board of that type; the operator must verify the identity.

An unsuccessful GET cannot distinguish a blank board from a faulty configured board. Auto stops for that board; inspect it and use manual Update if appropriate. Auto and manual Update reserve the affected serial as uncertain before SET, so a failed response or process interruption cannot silently release it for reuse. After an interrupted or failed write, inspect and reconcile the board and register before assigning another serial. A transport timeout requires disconnecting and reconnecting before further hardware operations. Hardware Info requires a correctly typed USB `SET_SERVICE_MODE` response. `RESULT_OK` means service mode is verified; any other typed result is accepted only as a synchronization boundary (service mode was not enabled; the checked-out firmware's hardware-info handlers do not depend on it). This boundary assumes firmware processes commands and responses sequentially on the same ordered stream.

Before the first USB connection with this recovery mechanism, and after an interrupted or ambiguous service-mode handshake, the operator must power-cycle each affected original MCU, inspect and reconcile the boards and register, and explicitly confirm recovery before connecting. The tool cannot verify a physical power cycle. Durable handshake state and lock files are stored under Windows ProgramData in `Actargo\ServiceTool`, on macOS under `~/Library/Application Support/Actargo/ServiceTool` (per-user), on Linux under `$XDG_DATA_HOME/Actargo/ServiceTool` or `~/.local/share/Actargo/ServiceTool` (per-user), and alongside the shared register. Do not remove or replace them while the tool is in use. Recovery coordination requires reliable SQLite locking and either the same machine or the same shared register; different machines using different registers are not coordinated.

The service tool adds nullable `issued_serial.firmware_behavior`, `issued_serial.write_status`, and `issued_serial.write_reservation` columns to the shared database if needed. Existing or discovered records have `NULL` when a value is unknown. An uncertain write is marked `uncertain`; a manual Update of that same board type and serial requires confirmation that the original board was inspected and any pending write stopped. A successful manual Update then clears that status for its submitted SubSystemSN; this is not a way to verify persistence of an Auto manufacturing assignment. For uncertain Auto assignments, inspect the original board and register using the reported raw allocation key, stop pending writes, and reconcile the manufacturing assignment before retrying; do not treat an empty GET serial or manual SubSystemSN write as manufacturing persistence confirmation. A successful write records the latest submitted behavior in a separate database transaction after serial registration; a failure is reported because the board and register may then disagree. Other tools can still create records with `NULL`. Concurrent writers are not guaranteed atomic ordering for this follow-up update. A device write and database commit cannot be atomic with each other, so an abrupt process or power loss can also require reconciliation.

**Accepted host-only limitation:** current firmware GET/SET handlers persist only SubSystemSN and revision, not ManufacturingSN or firmware behavior. Auto's blank SubSystemSN therefore makes a subsequent GET appear unconfigured, and a subsequent Auto can allocate another serial, even after SET success. SET success and database `confirmed` status mean command acceptance/registration, not persistence verification. The database field records what was submitted, not what the MCU retained. No firmware or protocol change accompanies this mapping. These tools are for engineering use and are not a validated manufacturing system of record.
