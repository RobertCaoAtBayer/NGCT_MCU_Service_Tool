# watch_dog_test.py

Runs watchdog trigger commands over the debug UART, captures output in a reader thread, and verifies each command-local capture with `watchdog_stack_trace.py`.

## Commands sent

1. `watchdog`
2. `debug_string task_assert`
3. `debug_string  TASK_MALLOC`

## Outputs

- `--output` stores the full debug stream.
  - If `--output` points to an existing directory (for example `--output .`), the script writes to `watchdog_full.log` in that directory.
- Per-command capture files are emitted beside it:
  - `<stem>.cmd01.watchdog.log`
  - `<stem>.cmd02.debug_string_task_assert.log`
  - `<stem>.cmd03.debug_string_task_malloc.log`

## Example

```bat
python python_scripts\firmware_upgrade\watch_dog_test.py --port COM9 --baud 115200 --mot ActargoMCU\HardwareDebug\ActargoMCU.mot --map ActargoMCU\HardwareDebug\ActargoMCU.map --output .\watchdog_full.log
```
