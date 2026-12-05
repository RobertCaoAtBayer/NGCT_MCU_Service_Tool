@echo off
setlocal EnableExtensions
set "SCRIPT_DIR=%~dp0"
if "%SCRIPT_DIR:~-1%"=="\" set "SCRIPT_DIR=%SCRIPT_DIR:~0,-1%"

for %%I in ("%SCRIPT_DIR%\..") do set "PARENT=%%~fI"
set "VENV_DIR=%PARENT%\.venv_ngct_tools"
set "REQ=%SCRIPT_DIR%\requirements.txt"

set "PY_CMD="
where py >nul 2>&1
if not errorlevel 1 (
  py -3.14 -c "import sys" >nul 2>&1 && set "PY_CMD=py -3.14" && goto :have_py
  py -3.13 -c "import sys" >nul 2>&1 && set "PY_CMD=py -3.13" && goto :have_py
  py -3.12 -c "import sys" >nul 2>&1 && set "PY_CMD=py -3.12" && goto :have_py
)
where python >nul 2>&1
if errorlevel 1 (
  echo Error: Need Python 3.12+ on PATH. Install Python 3.12+ or use the py launcher.
  exit /b 1
)
python -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 12) else 1)" >nul 2>&1
if errorlevel 1 (
  echo Error: Need Python 3.12+ on PATH. Current python is too old.
  exit /b 1
)
set "PY_CMD=python"

:have_py
if exist "%VENV_DIR%\Scripts\activate.bat" (
  echo Using existing venv: %VENV_DIR%
  goto :activate
)

echo Creating venv: %VENV_DIR% (with %PY_CMD%)
%PY_CMD% -m venv "%VENV_DIR%"
if errorlevel 1 (
  echo Error: python -m venv failed.
  exit /b 1
)
"%VENV_DIR%\Scripts\python.exe" -m pip install --upgrade pip
if errorlevel 1 (
  echo Error: pip upgrade failed.
  exit /b 1
)
"%VENV_DIR%\Scripts\pip.exe" install -r "%REQ%"
if errorlevel 1 (
  echo Error: pip install -r requirements.txt failed.
  exit /b 1
)

:activate
if not exist "%VENV_DIR%\Scripts\activate.bat" (
  echo Error: Missing "%VENV_DIR%\Scripts\activate.bat"
  exit /b 1
)

rem Persist activation in the calling cmd session after setlocal ends.
endlocal & call "%VENV_DIR%\Scripts\activate.bat" && "%VENV_DIR%\Scripts\python.exe" --version && echo Activated: %VENV_DIR%
exit /b 0
