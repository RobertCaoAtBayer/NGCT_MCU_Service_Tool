# stack_map_worst_case.py

Parses CCRX `-stack` map output and prints a compact per-symbol table of call-path values and worst-case value.

## Quick use

```bat
python python_scripts\firmware_upgrade\stack_map_worst_case.py ActargoMCU\HardwareDebug\ActargoMCU_stack.map
```

JSON output:

```bat
python python_scripts\firmware_upgrade\stack_map_worst_case.py ActargoMCU\HardwareDebug\ActargoMCU_stack.map --json
```

Markdown table output:

```bat
python python_scripts\firmware_upgrade\stack_map_worst_case.py ActargoMCU\HardwareDebug\ActargoMCU_stack.map --markdown
```

Write report to a file:

```bat
python python_scripts\firmware_upgrade\stack_map_worst_case.py ActargoMCU\HardwareDebug\ActargoMCU_stack.map --markdown --output .\stack-report.md
python python_scripts\firmware_upgrade\stack_map_worst_case.py ActargoMCU\HardwareDebug\ActargoMCU_stack.map --json --output .\stack-report.json
```

Force stdout explicitly:

```bat
python python_scripts\firmware_upgrade\stack_map_worst_case.py ActargoMCU\HardwareDebug\ActargoMCU_stack.map --markdown --output -
```

Add custom symbols:

```bat
python python_scripts\firmware_upgrade\stack_map_worst_case.py ActargoMCU\HardwareDebug\ActargoMCU_stack.map --symbol _my_isr_symbol
```

Use a symbol list file:

```bat
python python_scripts\firmware_upgrade\stack_map_worst_case.py ActargoMCU\HardwareDebug\ActargoMCU_stack.map --symbols-file symbols.txt
```
