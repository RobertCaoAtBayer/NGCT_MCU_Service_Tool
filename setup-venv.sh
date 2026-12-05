#!/usr/bin/env bash
# Create a sibling venv (../.venv_ngct_tools) if missing, install requirements, then activate.
# Usage:  source ./setup-venv.sh
#         . ./setup-venv.sh

_setup_venv_is_sourced=0
if [ -n "${ZSH_EVAL_CONTEXT:-}" ]; then
  case $ZSH_EVAL_CONTEXT in *:file*) _setup_venv_is_sourced=1 ;; esac
elif [ -n "${BASH_SOURCE:-}" ]; then
  # shellcheck disable=SC2128
  if [ "${BASH_SOURCE[0]}" != "$0" ]; then
    _setup_venv_is_sourced=1
  fi
fi

_setup_venv_die() {
  echo "Error: $*" >&2
  if [ "${_setup_venv_is_sourced:-0}" -eq 1 ]; then
    return 1
  fi
  exit 1
}

_setup_venv_python_ok() {
  # Service Tool needs Tk; Homebrew Python often needs python-tk@X.Y separately.
  "$1" -c 'import sys; import tkinter; raise SystemExit(0 if sys.version_info >= (3, 12) else 1)' 2>/dev/null
}

# Resolve script path when sourced or executed (bash + zsh).
if [ -n "${BASH_SOURCE:-}" ]; then
  _SCRIPT_PATH="${BASH_SOURCE[0]}"
elif [ -n "${ZSH_VERSION:-}" ]; then
  _SCRIPT_PATH="${(%):-%x}"
else
  _SCRIPT_PATH="$0"
fi

REPO_ROOT="$(cd "$(dirname "$_SCRIPT_PATH")" && pwd)"
VENV_DIR="$(dirname "$REPO_ROOT")/.venv_ngct_tools"

_py=""
for cand in python3.14 python3.13 python3.12 python3; do
  if command -v "$cand" >/dev/null 2>&1 && _setup_venv_python_ok "$cand"; then
    _py="$(command -v "$cand")"
    break
  fi
done

if [ -z "$_py" ]; then
  _setup_venv_die "Need Python 3.12+ with tkinter (tried python3.14/3.13/3.12/python3). On Homebrew: brew install python@3.14 python-tk@3.14" || return 1
fi

if [ ! -d "$VENV_DIR" ]; then
  echo "Creating venv: $VENV_DIR (with $_py)"
  "$_py" -m venv "$VENV_DIR" || { _setup_venv_die "python -m venv failed"; return 1; }
  "$VENV_DIR/bin/pip" install --upgrade pip || { _setup_venv_die "pip upgrade failed"; return 1; }
  "$VENV_DIR/bin/pip" install -r "$REPO_ROOT/requirements.txt" || { _setup_venv_die "pip install -r requirements.txt failed"; return 1; }
else
  echo "Using existing venv: $VENV_DIR"
fi

if [ ! -f "$VENV_DIR/bin/activate" ]; then
  _setup_venv_die "Missing $VENV_DIR/bin/activate" || return 1
fi

if [ "$_setup_venv_is_sourced" -eq 1 ]; then
  # shellcheck disable=SC1091
  . "$VENV_DIR/bin/activate"
  echo "Activated: $VENV_DIR ($("$VENV_DIR/bin/python" --version 2>&1))"
else
  echo "Venv ready: $VENV_DIR ($("$VENV_DIR/bin/python" --version 2>&1))"
  echo "Activate with:  source \"$REPO_ROOT/setup-venv.sh\""
fi

unset -f _setup_venv_die _setup_venv_python_ok 2>/dev/null
unset _setup_venv_is_sourced _SCRIPT_PATH _py 2>/dev/null
# Leave REPO_ROOT / VENV_DIR set when sourced for convenience.
