"""HAPS Battery Lab - live monitor, recorder and analysis GUI."""
from __future__ import annotations

import math
import os
import subprocess
import sys
import time
from pathlib import Path

from PySide6.QtCore import QSettings, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QPalette
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox,
    QDoubleSpinBox, QFileDialog, QFormLayout, QFrame, QGridLayout, QGroupBox, QHBoxLayout,
    QHeaderView, QLabel, QLineEdit, QMainWindow, QMessageBox, QPlainTextEdit, QPushButton,
    QScrollArea, QSplitter, QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget,
)
import pyqtgraph as pg
from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg, NavigationToolbar2QT
from matplotlib.figure import Figure

from . import analysis, plots, serial_io
from .protocol import BAT_STATES, HTR_MODES
from .storage import (META_FIELDS, RawLogger, SessionWriter, default_data_dir, list_sessions,
                      read_meta, write_meta)

APP_NAME = "HAPS Battery Lab"
# dark-surface categorical slots (validated) + chrome
D_BLUE, D_ORANGE, D_AQUA = "#338ced", "#e76624", "#00a888"
D_SURF, D_PAGE, D_INK, D_INK2, D_GRID = "#191919", "#0b0b0b", "#efefef", "#9c9c9c", "#303030"
S_GOOD, S_WARN, S_CRIT = "#0aac23", "#fbb315", "#dc3c3d"
MIN_MA = 20.0


def apply_dark_theme(app: QApplication):
    app.setStyle("Fusion")
    p = QPalette()
    p.setColor(QPalette.Window, QColor(D_PAGE))
    p.setColor(QPalette.WindowText, QColor(D_INK))
    p.setColor(QPalette.Base, QColor(D_SURF))
    p.setColor(QPalette.AlternateBase, QColor("#222222"))
    p.setColor(QPalette.Text, QColor(D_INK))
    p.setColor(QPalette.Button, QColor("#262626"))
    p.setColor(QPalette.ButtonText, QColor(D_INK))
    p.setColor(QPalette.Highlight, QColor(D_BLUE))
    p.setColor(QPalette.HighlightedText, QColor("#ffffff"))
    p.setColor(QPalette.ToolTipBase, QColor(D_SURF))
    p.setColor(QPalette.ToolTipText, QColor(D_INK))
    p.setColor(QPalette.PlaceholderText, QColor("#6a6a6a"))
    app.setPalette(p)
    app.setStyleSheet(f"""
        QGroupBox {{ border: 1px solid {D_GRID}; border-radius: 6px; margin-top: 14px; padding-top: 6px; }}
        QGroupBox::title {{ subcontrol-origin: margin; left: 8px; color: {D_INK2}; }}
        QPushButton {{ padding: 5px 10px; border-radius: 4px; border: 1px solid #3a3a3a; }}
        QPushButton:hover {{ border-color: {D_BLUE}; }}
        QPushButton#primary {{ background: {D_BLUE}; color: white; border: none; font-weight: bold; }}
        QPushButton#danger {{ background: {S_CRIT}; color: white; border: none; font-weight: bold; }}
        QTabBar::tab {{ padding: 8px 18px; }}
        QTableWidget {{ gridline-color: {D_GRID}; }}
    """)


# ---------------------------------------------------------------------------
class Tile(QFrame):
    def __init__(self, title, unit="", accent=D_INK2):
        super().__init__()
        self.setStyleSheet(f"Tile {{ background: {D_SURF}; border: 1px solid {D_GRID};"
                           f" border-left: 3px solid {accent}; border-radius: 6px; }}")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 6, 10, 6)
        lay.setSpacing(0)
        self.t = QLabel(title.upper())
        self.t.setStyleSheet(f"color:{D_INK2}; font-size:9pt; letter-spacing:1px;")
        self.v = QLabel("—")
        f = QFont()
        f.setPointSize(20)
        f.setBold(True)
        self.v.setFont(f)
        self.v.setStyleSheet(f"color:{D_INK};")
        self.u = QLabel(unit)
        self.u.setStyleSheet(f"color:{D_INK2}; font-size:9pt;")
        lay.addWidget(self.t)
        lay.addWidget(self.v)
        lay.addWidget(self.u)

    def set(self, text, color=None, sub=None):
        self.v.setText(text)
        self.v.setStyleSheet(f"color:{color or D_INK};")
        if sub is not None:
            self.u.setText(sub)


def fmt(v, nd=2):
    return "—" if v is None or (isinstance(v, float) and not math.isfinite(v)) else f"{v:.{nd}f}"


class MetaForm(QWidget):
    def __init__(self):
        super().__init__()
        lay = QFormLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.w = {}
        for key, label, default in META_FIELDS:
            if isinstance(default, bool):
                w = QCheckBox()
                w.setChecked(default)
            else:
                w = QLineEdit(str(default))
            self.w[key] = w
            lay.addRow(label, w)
        self.w["chamber_C"].setPlaceholderText("e.g. -40")
        self.w["heater_setpoint_C"].setPlaceholderText("only for heated tests")

    def get(self) -> dict:
        out = {}
        for k, w in self.w.items():
            out[k] = w.isChecked() if isinstance(w, QCheckBox) else w.text().strip()
        return out

    def set(self, meta: dict):
        for k, w in self.w.items():
            v = meta.get(k, "")
            if isinstance(w, QCheckBox):
                w.setChecked(bool(v))
            else:
                w.setText("" if v is None else str(v))


class PortPanel(QGroupBox):
    def __init__(self, title, default_role, default_baud="115200"):
        super().__init__(title)
        lay = QGridLayout(self)
        self.port = QComboBox()
        self.port.setMinimumWidth(240)
        self.refresh = QPushButton("⟳")
        self.refresh.setFixedWidth(34)
        self.baud = QComboBox()
        self.baud.addItems(["115200", "9600", "57600", "38400"])
        self.baud.setCurrentText(default_baud)
        self.role = QComboBox()
        self.role.addItems(["battery", "heater"])
        self.role.setCurrentText(default_role)
        self.role.setToolTip("Only used for the legacy (multi-line) firmware output.\n"
                             "New firmware identifies itself ($BAT / $HTR).")
        self.btn = QPushButton("Connect")
        self.dot = QLabel("●")
        self.dot.setStyleSheet(f"color:{D_INK2}; font-size:16pt;")
        lay.addWidget(self.port, 0, 0, 1, 3)
        lay.addWidget(self.refresh, 0, 3)
        lay.addWidget(QLabel("Baud"), 1, 0)
        lay.addWidget(self.baud, 1, 1)
        lay.addWidget(QLabel("Role (legacy fw)"), 1, 2)
        lay.addWidget(self.role, 1, 3)
        lay.addWidget(self.dot, 0, 4)
        lay.addWidget(self.btn, 1, 4)
        self.worker = None
        self.fill()
        self.refresh.clicked.connect(self.fill)

    def fill(self):
        cur = self.port.currentData()
        self.port.clear()
        for dev, desc in serial_io.describe_ports().items():
            self.port.addItem(desc, dev)
        if cur is not None:
            i = self.port.findData(cur)
            if i >= 0:
                self.port.setCurrentIndex(i)

    def set_connected(self, on: bool):
        self.dot.setStyleSheet(f"color:{S_GOOD if on else D_INK2}; font-size:16pt;")
        self.btn.setText("Disconnect" if on else "Connect")
        for w in (self.port, self.baud, self.role, self.refresh):
            w.setEnabled(not on)


# ---------------------------------------------------------------------------
class LiveTab(QWidget):
    def __init__(self, main):
        super().__init__()
        self.main = main
        self.session: SessionWriter | None = None
        self.raw: RawLogger | None = None
        self.finished_at = None
        self._reset_buffers()

        root = QHBoxLayout(self)
        # ---------- left control column ----------
        left = QVBoxLayout()
        self.p1 = PortPanel("Battery logger", "battery")
        self.p2 = PortPanel("Heater controller", "heater", "9600")
        n_real = self.p1.port.count() - 2
        self.p1.port.setCurrentIndex(0 if n_real >= 1 else self.p1.port.findData(serial_io.SIM_BAT))
        self.p2.port.setCurrentIndex(1 if n_real >= 2 else self.p2.port.findData(serial_io.SIM_HTR))
        self.heater_port = None
        for p in (self.p1, self.p2):
            p.btn.clicked.connect(lambda _=False, pp=p: self.toggle_port(pp))
        left.addWidget(self.p1)
        left.addWidget(self.p2)

        sim = QGroupBox("Simulator (testing without hardware)")
        sl = QHBoxLayout(sim)
        self.sim_amb = QDoubleSpinBox()
        self.sim_amb.setRange(-80, 40)
        self.sim_amb.setValue(-30)
        self.sim_amb.setSuffix(" °C")
        self.sim_speed = QComboBox()
        self.sim_speed.addItems(["x1", "x10", "x60", "x300"])
        self.sim_speed.setCurrentText("x60")
        sl.addWidget(QLabel("Ambient"))
        sl.addWidget(self.sim_amb)
        sl.addWidget(QLabel("Speed"))
        sl.addWidget(self.sim_speed)
        left.addWidget(sim)

        tg = QGroupBox("Test setup (saved with the data)")
        tl = QVBoxLayout(tg)
        self.meta = MetaForm()
        tl.addWidget(self.meta)
        row = QHBoxLayout()
        self.btn_rec = QPushButton("●  START RECORDING")
        self.btn_rec.setObjectName("primary")
        self.btn_rec.clicked.connect(self.toggle_recording)
        row.addWidget(self.btn_rec)
        tl.addLayout(row)
        self.autostop = QCheckBox("Auto-stop recording 10 min after FINISHED (keeps rest-voltage recovery)")
        self.autostop.setChecked(True)
        tl.addWidget(self.autostop)
        self.rec_label = QLabel("Not recording - live data is still saved to the raw log.")
        self.rec_label.setWordWrap(True)
        self.rec_label.setStyleSheet(f"color:{D_INK2};")
        tl.addWidget(self.rec_label)
        mrow = QHBoxLayout()
        self.marker = QLineEdit()
        self.marker.setPlaceholderText("Marker text, e.g. 'chamber reached -40 °C'")
        self.marker.returnPressed.connect(self.add_marker)
        b = QPushButton("Add marker")
        b.clicked.connect(self.add_marker)
        mrow.addWidget(self.marker)
        mrow.addWidget(b)
        tl.addLayout(mrow)
        left.addWidget(tg)

        hg = QGroupBox("Heater control (only with optional HeaterController_PCsetpoint firmware)")
        hl = QHBoxLayout(hg)
        self.h_set = QDoubleSpinBox()
        self.h_set.setRange(-40, 45)
        self.h_set.setValue(20)
        self.h_set.setSuffix(" °C")
        self.h_hyst = QDoubleSpinBox()
        self.h_hyst.setRange(0.2, 10)
        self.h_hyst.setValue(2.0)
        self.h_hyst.setPrefix("±/2 ")
        self.h_hyst.setSuffix(" K")
        bs = QPushButton("Send")
        bs.clicked.connect(self.send_heater)
        bon = QPushButton("Thermostat ON")
        bon.clicked.connect(lambda: self.heater_cmd("M1"))
        boff = QPushButton("Heater OFF")
        boff.clicked.connect(lambda: self.heater_cmd("M0"))
        for w in (QLabel("Set"), self.h_set, QLabel("Hyst"), self.h_hyst, bs, bon, boff):
            hl.addWidget(w)
        left.addWidget(hg)

        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(2000)
        self.log.setPlaceholderText("Messages")
        left.addWidget(self.log, 1)

        lw = QWidget()
        lw.setLayout(left)
        scroll = QScrollArea()
        scroll.setWidget(lw)
        scroll.setWidgetResizable(True)
        scroll.setMinimumWidth(470)
        scroll.setMaximumWidth(560)
        root.addWidget(scroll)

        # ---------- right: tiles + plots ----------
        right = QVBoxLayout()
        tiles = QGridLayout()
        self.t = {
            "V": Tile("Cell voltage", "V", D_BLUE), "I": Tile("Current", "mA", D_BLUE),
            "P": Tile("Battery power", "W", D_BLUE), "T": Tile("Cell temp", "°C", D_BLUE),
            "Q": Tile("Capacity", "mAh", D_BLUE), "E": Tile("Battery energy", "Wh", D_BLUE),
            "time": Tile("Discharge time", "h:mm:ss", D_INK2), "state": Tile("Test state", "", D_INK2),
            "HP": Tile("Heater power", "W", D_ORANGE), "HE": Tile("Heater energy", "Wh", D_ORANGE),
            "relay": Tile("Heater relay", "", D_ORANGE), "HT": Tile("Control temp", "°C", D_ORANGE),
            "net": Tile("Net energy", "Wh  (battery − heater)", D_AQUA),
            "amb": Tile("Ambient / aux", "°C", D_AQUA),
        }
        order = ["V", "I", "P", "T", "Q", "E", "time", "state", "HP", "HE", "relay", "HT", "net", "amb"]
        for i, k in enumerate(order):
            tiles.addWidget(self.t[k], i // 7, i % 7)
        right.addLayout(tiles)

        pg.setConfigOptions(antialias=True, background=D_SURF, foreground=D_INK2)
        grid = pg.GraphicsLayoutWidget()
        self.plots = {}

        def mk(key, title, ylab, row, col, xlab="Time [min]"):
            p = grid.addPlot(row=row, col=col, title=f"<span style='color:{D_INK}'>{title}</span>")
            p.showGrid(x=True, y=True, alpha=0.15)
            p.setLabel("left", ylab)
            p.setLabel("bottom", xlab)
            p.setClipToView(True)
            p.setDownsampling(auto=True, mode="peak")
            self.plots[key] = p
            return p

        pV = mk("V", "Cell voltage", "V", 0, 0)
        pI = mk("I", "Discharge current", "mA", 0, 1)
        pT = mk("T", "Temperatures", "°C", 0, 2)
        pP = mk("P", "Power", "W", 1, 0)
        pE = mk("E", "Cumulative energy", "Wh", 1, 1)
        pD = mk("D", "Discharge curve", "V", 1, 2, xlab="Capacity [mAh]")
        for p in (pT, pP, pE):
            p.addLegend(offset=(-5, 5), labelTextColor=D_INK2, brush=pg.mkBrush(25, 25, 25, 215))
        for p in (pI, pT, pP, pE):
            p.setXLink(pV)

        def pen(c, style=Qt.SolidLine, w=2):
            return pg.mkPen(c, width=w, style=style)

        self.c = {
            "V": pV.plot(pen=pen(D_BLUE)),
            "I": pI.plot(pen=pen(D_BLUE)),
            "Tc": pT.plot(pen=pen(D_BLUE), name="Cell"),
            "Ta": pT.plot(pen=pen(D_AQUA), name="Ambient/aux"),
            "Th": pT.plot(pen=pen(D_ORANGE), name="Heater ctrl sensor"),
            "Ts": pT.plot(pen=pen(D_INK2, Qt.DashLine, 1), name="Setpoint"),
            "Pb": pP.plot(pen=pen(D_BLUE), name="Battery"),
            "Ph": pP.plot(pen=pen(D_ORANGE, w=1.5), name="Heater"),
            "Eb": pE.plot(pen=pen(D_BLUE), name="Battery delivered"),
            "Eh": pE.plot(pen=pen(D_ORANGE), name="Heater consumed"),
            "D": pD.plot(pen=pen(D_BLUE)),
        }
        right.addWidget(grid, 1)
        bar = QHBoxLayout()
        bclr = QPushButton("Clear live view")
        bclr.clicked.connect(self.clear_view)
        self.ratelbl = QLabel("")
        self.ratelbl.setStyleSheet(f"color:{D_INK2};")
        bar.addWidget(self.ratelbl)
        bar.addStretch(1)
        bar.addWidget(bclr)
        right.addLayout(bar)
        rw = QWidget()
        rw.setLayout(right)
        root.addWidget(rw, 1)

        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh_plots)
        self.timer.start(500)

    # ---------------- buffers / integration ----------------
    def _reset_buffers(self):
        self.b = {k: [] for k in ("t", "V", "I", "P", "Tc", "Ta", "Q", "E", "dQ", "dV")}
        self.h = {k: [] for k in ("t", "P", "Th", "Ts", "E", "relay")}
        self.t_ref = None
        self.Q = self.E = self.EH = 0.0
        self.dis_time = 0.0
        self._prev_b = None
        self._prev_h = None
        self.last_state = None
        self.n_samples = 0
        self.dirty = True

    def clear_view(self):
        self._reset_buffers()
        for c in self.c.values():
            c.setData([], [])
        for tile in self.t.values():
            tile.set("—")
        self.t["HT"].set("—", sub="°C")

    @staticmethod
    def _dt(prev, d):
        if prev is None:
            return 0.0
        a, b = prev.get("t_dev_ms", math.nan), d.get("t_dev_ms", math.nan)
        if math.isfinite(a) and math.isfinite(b) and b >= a:
            return (b - a) / 1000.0
        return max(0.0, d["t_host"] - prev["t_host"])

    def on_sample(self, kind, d):
        if self.session:
            self.session.add(kind, d)
        if self.t_ref is None:
            self.t_ref = d["t_host"]
        tm = (d["t_host"] - self.t_ref) / 60.0
        self.n_samples += 1
        if kind == "bat":
            dt = self._dt(self._prev_b, d)
            I, V = d["I_mA"], d["V"]
            if self._prev_b and I > MIN_MA and self._prev_b["I_mA"] > MIN_MA and dt < 600:
                Ip, Vp = self._prev_b["I_mA"], self._prev_b["V"]
                self.Q += 0.5 * (I + Ip) * dt / 3600.0
                self.E += 0.5 * (V * I + Vp * Ip) / 1000.0 * dt / 3600.0
                self.dis_time += dt
            self._prev_b = d
            for k, v in (("t", tm), ("V", V), ("I", I), ("P", V * max(I, 0) / 1000.0),
                         ("Tc", d["T_cell"]), ("Ta", d["T_aux"]), ("Q", self.Q), ("E", self.E)):
                self.b[k].append(v)
            if I > MIN_MA:                       # discharge curve: loaded samples only
                self.b["dQ"].append(self.Q)
                self.b["dV"].append(V)
            st = d.get("state")
            if st is not None and math.isfinite(st):
                st = int(st)
                if st != self.last_state:
                    self.msg(f"Battery logger state: {BAT_STATES.get(st, st)}")
                    if self.session:
                        self.session.event("state", BAT_STATES.get(st, str(st)), d["t_host"])
                self.last_state = st
                if st == 3 and self.session and self.finished_at is None:
                    self.finished_at = d["t_host"]
                if (self.session and self.autostop.isChecked() and self.finished_at
                        and d["t_host"] - self.finished_at >= 600):
                    self.msg("Auto-stop: 10 min after FINISHED")
                    self.stop_recording()
        else:
            self.heater_port = d.get("port")
            dt = self._dt(self._prev_h, d)
            if self._prev_h is not None and dt < 600:
                Pp = self._prev_h["P_W"]
                self.EH += max(Pp if math.isfinite(Pp) else 0.0, 0.0) * dt / 3600.0
            self._prev_h = d
            for k, v in (("t", tm), ("P", max(d["P_W"], 0) if math.isfinite(d["P_W"]) else math.nan),
                         ("Th", d["T_ctrl"]), ("Ts", d["setpoint"]), ("E", self.EH),
                         ("relay", d["relay"])):
                self.h[k].append(v)
        self.dirty = True

    def refresh_plots(self):
        if not self.dirty:
            return
        self.dirty = False
        b, h = self.b, self.h
        if b["t"]:
            self.c["V"].setData(b["t"], b["V"], connect="finite")
            self.c["I"].setData(b["t"], b["I"], connect="finite")
            self.c["Tc"].setData(b["t"], b["Tc"], connect="finite")
            self.c["Ta"].setData(b["t"], b["Ta"], connect="finite")
            self.c["Pb"].setData(b["t"], b["P"], connect="finite")
            self.c["Eb"].setData(b["t"], b["E"], connect="finite")
            self.c["D"].setData(b["dQ"], b["dV"], connect="finite")
            V, I, T = b["V"][-1], b["I"][-1], b["Tc"][-1]
            self.t["V"].set(fmt(V, 3), S_CRIT if (math.isfinite(V) and V <= 3.0 and I > MIN_MA) else None)
            self.t["I"].set(fmt(I, 1))
            self.t["P"].set(fmt(b["P"][-1], 3))
            self.t["T"].set(fmt(T, 1))
            self.t["amb"].set(fmt(b["Ta"][-1], 1))
            self.t["Q"].set(fmt(self.Q, 1))
            self.t["E"].set(fmt(self.E, 3))
            s = int(self.dis_time)
            self.t["time"].set(f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}")
            st = self.last_state
            col = {1: S_GOOD, 3: D_BLUE, 4: S_CRIT, 2: S_WARN}.get(st, D_INK2)
            self.t["state"].set({0: "WAITING", 1: "RUNNING", 2: "PAUSED", 3: "FINISHED",
                                 4: "⚠ LOW V"}.get(st, "—"), col)
        if h["t"]:
            self.c["Th"].setData(h["t"], h["Th"], connect="finite")
            self.c["Ts"].setData(h["t"], h["Ts"], connect="finite")
            self.c["Ph"].setData(h["t"], h["P"], connect="finite")
            self.c["Eh"].setData(h["t"], h["E"], connect="finite")
            self.t["HP"].set(fmt(h["P"][-1], 2))
            self.t["HE"].set(fmt(self.EH, 3))
            r = h["relay"][-1]
            if math.isfinite(r):
                self.t["relay"].set("● ON" if r >= 0.5 else "○ OFF", D_ORANGE if r >= 0.5 else D_INK2)
            sp = h["Ts"][-1]
            self.t["HT"].set(fmt(h["Th"][-1], 1), sub=f"°C   (set {fmt(sp, 1)})")
        self.t["net"].set(fmt(self.E - self.EH, 3),
                          S_GOOD if self.E - self.EH >= 0 else S_CRIT)
        self.ratelbl.setText(f"{self.n_samples} samples received")

    # ---------------- ports ----------------
    def toggle_port(self, panel: PortPanel):
        if panel.worker is not None:
            panel.worker.stop()
            panel.worker.wait(2000)
            panel.worker = None
            panel.set_connected(False)
            return
        port = panel.port.currentData()
        if not port:
            return
        serial_io.SIM_SETTINGS["ambient"] = self.sim_amb.value()
        serial_io.SIM_SETTINGS["speed"] = float(self.sim_speed.currentText()[1:])
        if self.raw is None:
            self.raw = RawLogger(self.main.data_dir)
        w = serial_io.SerialWorker(port, int(panel.baud.currentText()), panel.role.currentText())
        w.sample.connect(self.on_sample)
        w.info.connect(lambda p, m: (self.msg(f"[{p}] {m}"),
                                     self.session.event("firmware", m) if self.session else None))
        w.raw.connect(lambda p, line: self.raw.write(p, line) if self.raw else None)
        w.status.connect(lambda p, ok, m, pp=panel, ww=w: self._status(pp, ww, ok, m))
        panel.worker = w
        panel.set_connected(True)
        w.start()

    def _status(self, panel, worker, ok, msg):
        self.msg(msg)
        if not ok and panel.worker is worker:
            panel.worker = None
            panel.set_connected(False)

    def heater_worker(self):
        workers = [p.worker for p in (self.p1, self.p2) if p.worker is not None]
        for w in workers:                       # the port that actually sends $HTR data
            if w.port == self.heater_port:
                return w
        for w in workers:                       # fallback: role selection
            if w.role == "heater":
                return w
        return None

    def heater_cmd(self, cmd):
        w = self.heater_worker()
        if w is None:
            self.msg("No heater port connected.")
            return
        w.send(cmd)
        self.msg(f"→ heater: {cmd}")
        if self.session:
            self.session.event("command", cmd)

    def send_heater(self):
        self.heater_cmd(f"S{self.h_set.value():.1f}")
        self.heater_cmd(f"H{self.h_hyst.value():.1f}")

    # ---------------- recording ----------------
    def toggle_recording(self):
        if self.session:
            self.stop_recording()
        else:
            self.start_recording()

    def start_recording(self):
        meta = self.meta.get()
        if not meta["chamber_C"]:
            r = QMessageBox.question(self, APP_NAME, "Chamber temperature is empty.\n"
                                     "The analysis groups tests by it. Start anyway?")
            if r != QMessageBox.Yes:
                return
        if meta["heated"] and not meta["heater_setpoint_C"]:
            meta["heater_setpoint_C"] = f"{self.h_set.value():.1f}"
            self.meta.set(meta)
        try:
            self.session = SessionWriter(self.main.data_dir, meta)
        except OSError as e:
            QMessageBox.critical(self, APP_NAME, f"Cannot create session folder:\n{e}")
            return
        self.finished_at = None
        self.clear_view()
        self.btn_rec.setText("■  STOP RECORDING")
        self.btn_rec.setObjectName("danger")
        self.btn_rec.setStyle(self.btn_rec.style())
        self.rec_label.setText(f"Recording to:\n{self.session.path}")
        self.rec_label.setStyleSheet(f"color:{S_GOOD};")
        self.msg(f"Recording started: {self.session.path.name}")

    def stop_recording(self):
        if not self.session:
            return
        p = self.session.path
        self.session.close()
        self.session = None
        self.btn_rec.setText("●  START RECORDING")
        self.btn_rec.setObjectName("primary")
        self.btn_rec.setStyle(self.btn_rec.style())
        self.rec_label.setText(f"Saved: {p}")
        self.rec_label.setStyleSheet(f"color:{D_INK2};")
        self.msg(f"Recording stopped: {p.name}")
        self.main.analysis.refresh()

    def add_marker(self):
        txt = self.marker.text().strip()
        if not txt:
            return
        if self.session:
            self.session.event("user", txt)
        self.msg(f"Marker: {txt}" + ("" if self.session else " (not recording - not saved)"))
        self.marker.clear()

    def msg(self, text):
        self.log.appendPlainText(time.strftime("%H:%M:%S ") + text)

    def shutdown(self):
        for p in (self.p1, self.p2):
            if p.worker:
                p.worker.stop()
                p.worker.wait(2000)
        if self.session:
            self.stop_recording()
        if self.raw:
            self.raw.close()


# ---------------------------------------------------------------------------
class MetaDialog(QDialog):
    def __init__(self, meta, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Edit test metadata")
        lay = QVBoxLayout(self)
        self.form = MetaForm()
        self.form.set(meta)
        lay.addWidget(self.form)
        bb = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)


def df_to_table(table: QTableWidget, df, cols=None, digits=4):
    table.clear()
    if df is None or df.empty:
        table.setRowCount(0)
        table.setColumnCount(0)
        return
    cols = [c for c in (cols or list(df.columns)) if c in df.columns]
    table.setColumnCount(len(cols))
    table.setRowCount(len(df))
    table.setHorizontalHeaderLabels(cols)
    for i, (_, row) in enumerate(df.iterrows()):
        for j, c in enumerate(cols):
            v = row[c]
            if isinstance(v, float):
                s = "" if not math.isfinite(v) else f"{v:.{digits}g}"
            else:
                s = str(v)
            it = QTableWidgetItem(s)
            if c == "verdict":
                it.setForeground(QColor(S_GOOD if s == "NET GAIN" else S_CRIT if s == "NET LOSS" else D_INK2))
            table.setItem(i, j, it)
    table.resizeColumnsToContents()


SUMMARY_COLS = ["label", "Q_main_mAh", "E_main_Wh", "duration_total_min", "V_mean", "I_mean_mA",
                "T_cell_start_C", "T_cell_mean_C", "R_dc_mOhm", "OCV_pre_V", "V_rest_end_V",
                "E_heater_preheat_Wh", "E_heater_discharge_Wh", "E_heater_discharge_fw_Wh", "heater_duty", "E_net_incl_preheat_Wh",
                "R_th_est_K_per_W", "fw_mAh_final", "status", "session"]
BAL_COLS = ["chamber_C", "heater_setpoint_C", "cell_id", "E_unheated_Wh", "E_heated_Wh",
            "dE_from_heating_Wh", "E_heater_preheat_Wh", "E_heater_discharge_Wh", "net_gain_Wh",
            "net_gain_pct_of_unheated", "verdict", "heated_session", "reference_session"]


class AnalysisTab(QWidget):
    def __init__(self, main):
        super().__init__()
        self.main = main
        self.results: list[analysis.EvalResult] = []
        self.balance = None
        root = QVBoxLayout(self)

        top = QHBoxLayout()
        self.dir_lbl = QLabel()
        bdir = QPushButton("Change data folder…")
        bdir.clicked.connect(self.change_dir)
        bref = QPushButton("Refresh list")
        bref.clicked.connect(self.refresh)
        bimp = QPushButton("Open folder")
        bimp.clicked.connect(lambda: open_path(self.main.data_dir))
        top.addWidget(QLabel("Data folder:"))
        top.addWidget(self.dir_lbl, 1)
        for w in (bdir, bimp, bref):
            top.addWidget(w)
        root.addLayout(top)

        split = QSplitter(Qt.Horizontal)
        # left: session list + settings
        lw = QWidget()
        ll = QVBoxLayout(lw)
        ll.setContentsMargins(0, 0, 0, 0)
        self.list = QTableWidget()
        self.list.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.list.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.list.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.list.verticalHeader().setVisible(False)
        self.list.doubleClicked.connect(lambda *_: self.evaluate())
        ll.addWidget(QLabel("Recorded tests (Ctrl/Shift-click to select several):"))
        ll.addWidget(self.list, 1)
        brow = QHBoxLayout()
        bev = QPushButton("Evaluate selected")
        bev.setObjectName("primary")
        bev.clicked.connect(self.evaluate)
        bmeta = QPushButton("Edit metadata…")
        bmeta.clicked.connect(self.edit_meta)
        brow.addWidget(bev)
        brow.addWidget(bmeta)
        ll.addLayout(brow)
        sg = QGroupBox("Evaluation settings")
        sf = QFormLayout(sg)
        self.cutoffs = QLineEdit("3.0")
        self.cutoffs.setToolTip("Comma separated, e.g. '3.0, 2.8, 2.5'. Lowest = main result.\n"
                                "Only cutoffs at or above the hardware cutoff are meaningful.")
        self.rlead = QDoubleSpinBox()
        self.rlead.setDecimals(3)
        self.rlead.setRange(0, 1)
        self.rlead.setSingleStep(0.005)
        self.rlead.setSuffix(" Ω")
        self.rlead.setToolTip("Resistance of the wiring between cell terminals and INA219 (both leads).\n"
                              "V_cell = V_measured + I·R_lead. Measure it once (see README).")
        self.minI = QDoubleSpinBox()
        self.minI.setRange(1, 500)
        self.minI.setValue(MIN_MA)
        self.minI.setSuffix(" mA")
        self.step = QDoubleSpinBox()
        self.step.setRange(0.5, 600)
        self.step.setValue(10)
        self.step.setSuffix(" s")
        sf.addRow("Cutoff voltage(s) [V]", self.cutoffs)
        sf.addRow("Lead resistance", self.rlead)
        sf.addRow("Discharge threshold", self.minI)
        sf.addRow("Time-series CSV step", self.step)
        ll.addWidget(sg)
        eg = QGroupBox("Export")
        el = QGridLayout(eg)
        exports = [
            ("Summary CSV", self.export_summary), ("Energy balance CSV", self.export_balance),
            ("Time-series CSV(s)", self.export_timeseries), ("Discharge curves CSV", self.export_curves),
            ("Current figure", self.export_current_fig), ("Full report folder", self.export_report),
        ]
        for i, (t, f) in enumerate(exports):
            b = QPushButton(t)
            b.clicked.connect(f)
            el.addWidget(b, i // 2, i % 2)
        ll.addWidget(eg)
        split.addWidget(lw)

        # right: figure + tables
        rw = QWidget()
        rl = QVBoxLayout(rw)
        rl.setContentsMargins(0, 0, 0, 0)
        fr = QHBoxLayout()
        self.figsel = QComboBox()
        self.figsel.addItems(list(plots.FIGURES))
        self.figsel.currentIndexChanged.connect(self.redraw)
        fr.addWidget(QLabel("Figure:"))
        fr.addWidget(self.figsel, 1)
        rl.addLayout(fr)
        self.fig = Figure(figsize=(7, 4.5), facecolor="white")
        self.canvas = FigureCanvasQTAgg(self.fig)
        rl.addWidget(NavigationToolbar2QT(self.canvas, self))
        rsplit = QSplitter(Qt.Vertical)
        rsplit.addWidget(self.canvas)
        self.tabs = QTabWidget()
        self.sum_tbl = QTableWidget()
        self.bal_tbl = QTableWidget()
        for t in (self.sum_tbl, self.bal_tbl):
            t.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.tabs.addTab(self.sum_tbl, "Summary")
        self.tabs.addTab(self.bal_tbl, "Energy balance (heated vs unheated)")
        rsplit.addWidget(self.tabs)
        rsplit.setSizes([520, 240])
        rl.addWidget(rsplit, 1)
        split.addWidget(rw)
        split.setSizes([480, 1000])
        root.addWidget(split, 1)
        self.refresh()

    # ---------- list ----------
    def refresh(self):
        self.dir_lbl.setText(str(self.main.data_dir))
        sessions = list_sessions(self.main.data_dir)
        cols = ["Folder", "Name", "Cell", "Chamber °C", "Heated", "Set °C", "Samples B/H"]
        self.list.setColumnCount(len(cols))
        self.list.setHorizontalHeaderLabels(cols)
        self.list.setRowCount(len(sessions))
        for i, p in enumerate(sessions):
            try:
                m = read_meta(p)
            except Exception:
                m = {}
            vals = [p.name, m.get("name", ""), m.get("cell_id", ""), str(m.get("chamber_C", "")),
                    "yes" if m.get("heated") else "no", str(m.get("heater_setpoint_C", "")),
                    f"{m.get('n_battery_samples', '?')}/{m.get('n_heater_samples', '?')}"]
            for j, v in enumerate(vals):
                it = QTableWidgetItem(v)
                if j == 0:
                    it.setData(Qt.UserRole, str(p))
                self.list.setItem(i, j, it)
        self.list.resizeColumnsToContents()
        self.list.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)

    def selected_paths(self) -> list[Path]:
        rows = sorted({i.row() for i in self.list.selectedIndexes()})
        return [Path(self.list.item(r, 0).data(Qt.UserRole)) for r in rows]

    def change_dir(self):
        d = QFileDialog.getExistingDirectory(self, "Data folder", str(self.main.data_dir))
        if d:
            self.main.set_data_dir(Path(d))
            self.refresh()

    def edit_meta(self):
        ps = self.selected_paths()
        if len(ps) != 1:
            QMessageBox.information(self, APP_NAME, "Select exactly one test.")
            return
        meta = read_meta(ps[0])
        dlg = MetaDialog(meta, self)
        if dlg.exec():
            meta.update(dlg.form.get())
            write_meta(ps[0], meta)
            self.refresh()

    # ---------- evaluation ----------
    def _cutoffs(self):
        try:
            c = [float(x) for x in self.cutoffs.text().replace(";", ",").split(",") if x.strip()]
            return c or [3.0]
        except ValueError:
            QMessageBox.warning(self, APP_NAME, "Cutoffs must be numbers separated by commas.")
            return [3.0]

    def evaluate(self):
        ps = self.selected_paths()
        if not ps:
            QMessageBox.information(self, APP_NAME, "Select one or more tests in the list.")
            return
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            self.results = []
            cut = self._cutoffs()
            for p in ps:
                try:
                    s = analysis.load_session(p)
                    self.results.append(analysis.evaluate(s, cut, self.rlead.value(), self.minI.value()))
                except Exception as e:  # noqa: BLE001
                    QMessageBox.warning(self, APP_NAME, f"{p.name}: {e}")
            self.balance = analysis.energy_balance(self.results)
            df_to_table(self.sum_tbl, analysis.summary_table(self.results), SUMMARY_COLS)
            df_to_table(self.bal_tbl, self.balance, BAL_COLS)
            self.redraw()
        finally:
            QApplication.restoreOverrideCursor()

    def redraw(self):
        self.fig.clear()
        self.fig.set_layout_engine("constrained")
        if self.results:
            plots.FIGURES[self.figsel.currentText()](self.results, self.balance, self.fig)
        else:
            ax = self.fig.add_subplot(111)
            ax.text(0.5, 0.5, "Select tests and press 'Evaluate selected'", ha="center", va="center",
                    color="#666666")
            ax.set_axis_off()
        self.canvas.draw_idle()

    # ---------- export ----------
    def _need(self):
        if not self.results:
            QMessageBox.information(self, APP_NAME, "Evaluate some tests first.")
            return False
        return True

    def _save_path(self, title, name, filt="CSV (*.csv)"):
        p, _ = QFileDialog.getSaveFileName(self, title, str(self.main.data_dir / name), filt)
        return Path(p) if p else None

    def export_summary(self):
        if self._need() and (p := self._save_path("Summary CSV", "summary.csv")):
            analysis.summary_table(self.results).to_csv(p, index=False, float_format="%.6g")
            self.main.status(f"Saved {p}")

    def export_balance(self):
        if self._need() and (p := self._save_path("Energy balance CSV", "energy_balance.csv")):
            self.balance.to_csv(p, index=False, float_format="%.6g")
            self.main.status(f"Saved {p}")

    def _write_timeseries(self, folder: Path):
        out = []
        for r in self.results:
            df = analysis.resampled_timeseries(r.session, self.step.value(), self.rlead.value(), self.minI.value())
            p = folder / f"timeseries_{r.session.name}.csv"
            df.to_csv(p, index=False, float_format="%.6g")
            out.append(p)
        return out

    def _write_curves(self, p: Path):
        import pandas as pd
        frames = []
        for r in self.results:
            c = r.curve.copy()
            c.insert(0, "label", r.session.label)
            c.insert(0, "session", r.session.name)
            c.insert(2, "chamber_C", r.session.chamber_C)
            c.insert(3, "heated", r.session.heated)
            frames.append(c)
        pd.concat(frames, ignore_index=True).to_csv(p, index=False, float_format="%.6g")

    def export_timeseries(self):
        if not self._need():
            return
        d = QFileDialog.getExistingDirectory(self, "Folder for time-series CSVs", str(self.main.data_dir))
        if d:
            ps = self._write_timeseries(Path(d))
            self.main.status(f"Saved {len(ps)} file(s) to {d}")

    def export_curves(self):
        if self._need() and (p := self._save_path("Discharge curves CSV", "discharge_curves.csv")):
            self._write_curves(p)
            self.main.status(f"Saved {p}")

    def export_current_fig(self):
        if not self._need():
            return
        p = self._save_path("Export figure", "figure.png", "PNG + PDF + SVG (*.png)")
        if p:
            name = self.figsel.currentText()
            fig = plots.FIGURES[name](self.results, self.balance, None)
            plots.save_figure(fig, p)
            self.main.status(f"Saved {p.with_suffix('')} (.png/.pdf/.svg)")

    def export_report(self):
        if not self._need():
            return
        d = QFileDialog.getExistingDirectory(self, "Report folder", str(self.main.data_dir))
        if not d:
            return
        d = Path(d) / time.strftime("report_%Y%m%d_%H%M%S")
        (d / "figures").mkdir(parents=True)
        (d / "timeseries").mkdir()
        analysis.summary_table(self.results).to_csv(d / "summary.csv", index=False, float_format="%.6g")
        self.balance.to_csv(d / "energy_balance.csv", index=False, float_format="%.6g")
        self._write_curves(d / "discharge_curves.csv")
        self._write_timeseries(d / "timeseries")
        for i, (name, f) in enumerate(plots.FIGURES.items(), 1):
            if name.startswith("Time history"):
                for r in self.results:
                    plots.save_figure(plots.fig_timeseries(r), d / "figures" / f"timehistory_{r.session.name}")
                continue
            fig = f(self.results, self.balance, None)
            slug = "".join(ch if ch.isalnum() else "_" for ch in name.lower()).strip("_")
            plots.save_figure(fig, d / "figures" / f"{i:02d}_{slug}")
        with open(d / "settings.txt", "w", encoding="utf-8") as fh:
            fh.write(f"cutoffs_V = {self._cutoffs()}\nr_lead_ohm = {self.rlead.value()}\n"
                     f"discharge_threshold_mA = {self.minI.value()}\n"
                     f"sessions = {[r.session.name for r in self.results]}\n")
        self.main.status(f"Report written to {d}")
        open_path(d)


def open_path(p: Path):
    try:
        if sys.platform.startswith("win"):
            os.startfile(str(p))  # noqa: S606
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(p)])
        else:
            subprocess.Popen(["xdg-open", str(p)])
    except Exception:
        pass


# ---------------------------------------------------------------------------
class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(APP_NAME + " — battery heating study")
        self.settings = QSettings("Straton", "HAPSBatteryLab")
        self.data_dir = Path(self.settings.value("data_dir", str(default_data_dir())))
        self.data_dir.mkdir(parents=True, exist_ok=True)
        tabs = QTabWidget()
        self.live = LiveTab(self)
        self.analysis = AnalysisTab(self)
        tabs.addTab(self.live, "  LIVE  ")
        tabs.addTab(self.analysis, "  ANALYSIS  ")
        self.setCentralWidget(tabs)
        self.resize(1600, 950)

    def set_data_dir(self, d: Path):
        self.data_dir = d
        self.settings.setValue("data_dir", str(d))
        if self.live.raw:
            self.live.raw.close()
            self.live.raw = RawLogger(d)

    def status(self, text):
        self.statusBar().showMessage(text, 10000)

    def closeEvent(self, e):
        if self.live.session:
            r = QMessageBox.question(self, APP_NAME, "A recording is running. Stop it and quit?")
            if r != QMessageBox.Yes:
                e.ignore()
                return
        self.live.shutdown()
        e.accept()


def main():
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    apply_dark_theme(app)
    w = MainWindow()
    w.show()
    sys.exit(app.exec())
