# -*- mode: python ; coding: utf-8 -*-
import os
import sys

from PyInstaller.utils.hooks import collect_data_files

spec_dir = os.path.dirname(os.path.abspath(SPEC))
if spec_dir not in sys.path:
    sys.path.insert(0, spec_dir)
firmware_upgrade_dir = os.path.normpath(os.path.join(spec_dir, 'firmware_upgrade'))

# Seed JSON lives in the service_tool package; collect_data_files picks it up for the onefile exe.
a = Analysis(
    [os.path.join('service_tool', '__main__.py')],
    pathex=[spec_dir, firmware_upgrade_dir],
    binaries=[],
    datas=[
        ('pycli', 'pycli'),
        (os.path.join('firmware_upgrade', 'ngct_ftdi_programmer.py'), 'firmware_upgrade'),
        (os.path.join('firmware_upgrade', 'mot_crc_sign.py'), 'firmware_upgrade'),
        (os.path.join('service_tool', 'defaults', 'hardware_info_defaults.json'),
         os.path.join('service_tool', 'defaults')),
        (os.path.join('service_tool', 'defaults', 'plot_config_default.json'),
         os.path.join('service_tool', 'defaults')),
        (os.path.join('service_tool', 'defaults', 'protocol_library_default.json'),
         os.path.join('service_tool', 'defaults')),
    ] + collect_data_files('service_tool'),
    hiddenimports=[
        'google.protobuf',
        'google.protobuf.descriptor',
        'google.protobuf.json_format',
        'pycli',
        'serial',
        'serial.tools',
        'serial.tools.list_ports',
        'cli_motor_controller_bin',
        'mcu_tcp_stream',
        'sqlite3',
        '_sqlite3',
        'service_tool',
        'service_tool.app',
        'service_tool.alerts_tab',
        'service_tool.calibration_tab',
        'service_tool.command_history',
        'service_tool.db_export',
        'service_tool.debug_console_tab',
        'service_tool.digest_worker',
        'service_tool.fcm_tab',
        'service_tool.firmware_upgrade_window',
        'service_tool.hardware_info',
        'service_tool.hardware_info_tab',
        'service_tool.injection_tab',
        'service_tool.live_panel',
        'service_tool.motor_tab',
        'service_tool.plot_tab',
        'service_tool.serial_allocator',
        'service_tool.simulator_tab',
        'service_tool.temperature_tab',
        'service_tool.usb_handshake',
        'service_tool.usb_stream',
        'service_tool.widgets',
        'ngct_ftdi_programmer',
        'mot_crc_sign',
        'tqdm',
        'numpy',
        'pandas',
        'matplotlib',
        'matplotlib.pyplot',
        # matplotlib.colors imports PIL at import time.
        'PIL',
        'PIL.Image',
        'Pillow',
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    # Keep ftd2xx and sqlite3/_sqlite3 available (do not list them here).
    # pandas/numpy/matplotlib/Pillow are required by the Plot tab.
    # tqdm is required by ngct_ftdi_programmer import.
    excludes=[
        'pandas_stubs',
        'scipy',
        'sklearn',
        'scikit-learn',
        'seaborn',
        'pyarrow',
        'IPython',
        'jupyter',
        'notebook',
        'pytest',
        'parameterized',
        'yaml',
        'pyyaml',
    ],
    noarchive=False,
    optimize=2,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='ServiceTool',
    debug=False,
    bootloader_ignore_signals=False,
    strip=True,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
