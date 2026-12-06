@echo off
setlocal enabledelayedexpansion
pushd .
echo === Building Service Tool with PyInstaller (CMD) ===

if "%VIRTUAL_ENV%"=="" (
  echo Warning: No virtual environment detected. Ensure you have the required dependencies installed globally or activate your venv before running this script.
  rem assume python+PyInstaller are installed globally if no venv is active
  set "PYTHON_EXE=%LOCALAPPDATA%\Programs\Python\Python313\python.exe"
) else (
  echo Using virtual environment at %VIRTUAL_ENV%
  set "PYTHON_EXE=%VIRTUAL_ENV%\Scripts\python.exe"
)
echo Using Python executable at: %PYTHON_EXE%
if not exist "%PYTHON_EXE%" (
  echo Error: Python executable not found at %PYTHON_EXE%. Activate the correct venv or install Python.
  goto :end
)

"%PYTHON_EXE%" -c "import PyInstaller" 1>nul 2>nul
if errorlevel 1 (
  echo Error: PyInstaller is not installed for "%PYTHON_EXE%".
  echo Install with: "%PYTHON_EXE%" -m pip install pyinstaller
  goto :end
)

set SCRIPT_DIR=%~dp0
echo SCRIPT_DIR=%SCRIPT_DIR%

if not exist "%SCRIPT_DIR%pycli" (
  echo Error: pycli junction not found at "%SCRIPT_DIR%pycli".
  echo Run setup-pycli.cmd first ^(after git submodule update --init^).
  goto :end
)

if not exist "%SCRIPT_DIR%firmware_upgrade\ngct_ftdi_programmer.py" (
  echo Error: vendored firmware_upgrade missing at "%SCRIPT_DIR%firmware_upgrade".
  goto :end
)

set BASE_DIR=%SCRIPT_DIR%
rem convert base dir to absolute path without trailing backslash
for %%I in ("%BASE_DIR%.") do set "BASE_DIR=%%~fI"
rem and outside the repository, we want to put the build/dist in a sibling directory, so go up one level
set BASE_DIR=%BASE_DIR%\..
echo Base directory for dist/build: %BASE_DIR%

set EXTRA_ARGS=--distpath "%BASE_DIR%\build\dist" --workpath "%BASE_DIR%\build\work"

pushd "%SCRIPT_DIR%"
"%PYTHON_EXE%" -m PyInstaller service_tool.spec %EXTRA_ARGS%
popd

:end
popd
echo Done.
endlocal
