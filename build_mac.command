#!/bin/bash
# Double-click on a Mac to build dist/HAPS Battery Lab.app (for the Mac you build on: Apple Silicon or Intel).
cd "$(dirname "$0")" || exit 1
[ -x .venv/bin/python ] || python3 -m venv .venv || exit 1
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install -r requirements.txt pyinstaller || exit 1
.venv/bin/pyinstaller --noconfirm --clean --distpath dist --workpath build packaging/HAPSBatteryLab.spec || exit 1
echo "DONE: $(pwd)/dist/HAPS Battery Lab.app  (drag it to Applications)"
read -n 1 -s -r -p "Press any key to close"
