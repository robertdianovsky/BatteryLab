# PyInstaller spec - used by build_windows.bat, build_mac.command and the GitHub workflow.
import os
import sys
ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))

a = Analysis(
    [os.path.join(ROOT, "run_batlab.py")],
    pathex=[ROOT],
    hiddenimports=["matplotlib.backends.backend_qtagg", "matplotlib.backends.backend_pdf",
                   "matplotlib.backends.backend_svg", "serial.tools.list_ports"],
    excludes=["tkinter", "scipy", "PyQt5", "PyQt6", "PySide2", "IPython", "jupyter", "pytest",
              "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets", "PySide6.Qt3DCore",
              "PySide6.QtMultimedia", "PySide6.QtQuick", "PySide6.QtQml", "PySide6.QtPdf"],
    noarchive=False,
)
pyz = PYZ(a.pure)

if sys.platform == "darwin":
    exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="HAPS Battery Lab",
              console=False, upx=False)
    coll = COLLECT(exe, a.binaries, a.datas, name="HAPS Battery Lab", upx=False)
    app = BUNDLE(coll, name="HAPS Battery Lab.app", bundle_identifier="sk.straton.hapsbatterylab",
                 info_plist={"NSHighResolutionCapable": True})
else:
    # single-file executable (Windows / Linux)
    exe = EXE(pyz, a.scripts, a.binaries, a.datas, [], name="HAPSBatteryLab",
              console=False, upx=False, runtime_tmpdir=None)
