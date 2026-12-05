@echo off
setlocal
set SCRIPT_DIR=%~dp0
pushd .
cd /d "%SCRIPT_DIR%
python mot_crc_sign.py ../../ActargoMCU/HardwareDebug/ActargoMCU.mot  ../../ActargoMCU/HardwareDebug/ActargoMCU.map --out_mot ../../ActargoMCU/HardwareDebug/ActargoMCU_signed.mot || exit /b 1
python ngct_ftdi_programmer.py --mot ../../ActargoMCU/HardwareDebug/ActargoMCU_signed.mot
popd