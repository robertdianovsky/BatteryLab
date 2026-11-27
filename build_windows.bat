@echo off
REM Builds dist\HAPSBatteryLab.exe (single file). Needs Python 3.10+ from python.org on PATH (py launcher).
cd /d "%~dp0"
if not exist .venv (
    py -3 -m venv .venv || goto :err
)
.venv\Scripts\python -m pip install --upgrade pip || goto :err
.venv\Scripts\python -m pip install -r requirements.txt pyinstaller || goto :err
.venv\Scripts\pyinstaller --noconfirm --clean --distpath dist --workpath build packaging\HAPSBatteryLab.spec || goto :err
echo.
echo DONE: %~dp0dist\HAPSBatteryLab.exe
pause
exit /b 0
:err
echo BUILD FAILED
pause
exit /b 1
