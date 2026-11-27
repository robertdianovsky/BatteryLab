#!/bin/bash
# Double-click to start HAPS Battery Lab on a Mac (runs from source).
# First run creates a private Python environment in .venv (needs internet, ~2 min).
cd "$(dirname "$0")" || exit 1
PY=python3
if ! command -v $PY >/dev/null 2>&1; then
  echo "Python 3 not found. Install it from https://www.python.org/downloads/macos/ and run this again."
  read -n 1 -s -r -p "Press any key to close"; exit 1
fi
if [ ! -x .venv/bin/python ]; then
  echo "First start: installing packages..."
  $PY -m venv .venv && .venv/bin/python -m pip install --upgrade pip && \
  .venv/bin/python -m pip install -r requirements.txt || { echo "Install failed"; read -n 1 -s; exit 1; }
fi
.venv/bin/python run_batlab.py
