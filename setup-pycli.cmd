@echo off
setlocal
set SCRIPT_DIR=%~dp0
pushd "%SCRIPT_DIR%"

if exist "pycli\" (
  echo pycli already exists at "%SCRIPT_DIR%pycli"
  echo Remove it first if you need to recreate the junction.
  goto :end
)

if not exist "submodules\cli_api\ngctcli\ngctcli\__init__.py" (
  echo Error: submodules\cli_api is missing or incomplete.
  echo Clone with: git clone --recurse-submodules ^<repo-url^>
  echo Or run:     git submodule update --init --recursive
  goto :end
)

echo Creating junction: pycli -^> submodules\cli_api\ngctcli\ngctcli
mklink /J pycli submodules\cli_api\ngctcli\ngctcli
if errorlevel 1 (
  echo Failed to create junction. Try an elevated Command Prompt, or on Linux:
  echo   ln -s submodules/cli_api/ngctcli/ngctcli pycli
)

:end
popd
endlocal
