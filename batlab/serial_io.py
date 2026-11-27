"""Serial reader threads and a built-in rig simulator (for testing without hardware)."""
from __future__ import annotations

import math
import queue
import sys
import threading
import time

from PySide6.QtCore import QThread, Signal

from .protocol import LegacyBlockParser, legacy_to_role, parse_new_line

SIM_BAT = "SIMULATOR: battery"
SIM_HTR = "SIMULATOR: heater"


def _visible(ports):
    """On macOS every USB serial device appears twice (/dev/cu.* and /dev/tty.*).
    Opening tty.* can block waiting for carrier detect, so only cu.* is shown."""
    if sys.platform == "darwin":
        return [p for p in ports if not p.device.startswith("/dev/tty.")
                and "Bluetooth-Incoming-Port" not in p.device]
    return list(ports)


def list_ports() -> list[str]:
    try:
        from serial.tools import list_ports as lp
        ports = [p.device for p in _visible(lp.comports())]
    except Exception:
        ports = []
    return ports + [SIM_BAT, SIM_HTR]


def describe_ports() -> dict[str, str]:
    out = {}
    try:
        from serial.tools import list_ports as lp
        for p in _visible(lp.comports()):
            out[p.device] = f"{p.device} - {p.description}"
    except Exception:
        pass
    out[SIM_BAT] = SIM_BAT
    out[SIM_HTR] = SIM_HTR
    return out


# --------------------------------------------------------------------------
# Simulator: crude 18650 + insulated box + thermostat model.
# Physics are illustrative only - good enough to exercise the software.
# --------------------------------------------------------------------------
class SimRig:
    def __init__(self, ambient_C=-30.0, speed=60.0):
        self.lock = threading.Lock()
        self.speed = speed
        self.ambient = ambient_C
        self.t0_wall = time.time()
        self.t0_mono = time.monotonic()
        self.t = 0.0                    # simulated seconds
        self.cap_Ah_nom = 3.0
        self.q_used_Ah = 0.0
        self.T = ambient_C              # cell temperature
        self.C_th = 45.0                # J/K
        self.R_th = 8.0                 # K/W cell+box to ambient
        self.R_load = 5.1
        self.load_on = False
        self.cut = False
        self.relay = 0
        self.heater_enabled = False     # becomes True when heater port connected
        self.mode = 1
        self.setpoint = 20.0
        self.hyst = 2.0
        self.P_heater_nom = 10.0
        self.V_heater_supply = 12.0
        self.E_heater_Wh = 0.0
        self.E_bat_Wh = 0.0
        self.Q_bat_mAh = 0.0
        self._I = 0.0
        self._V = 0.0

    # model pieces
    def cap_factor(self, T):
        return 0.05 + 0.95 / (1.0 + math.exp(-(T + 22.0) / 10.0))

    def r_int(self, T):
        return 0.05 * math.exp((25.0 - T) / 22.0)

    def ocv(self, soc):
        soc = min(max(soc, 0.0), 1.0)
        return 3.15 + 0.75 * soc + 0.30 * soc ** 4 - 0.25 * math.exp(-soc * 25.0)

    def _step(self, dt):
        cap = self.cap_Ah_nom * self.cap_factor(self.T)
        soc = 1.0 - self.q_used_Ah / max(cap, 1e-6)
        r = self.r_int(self.T)
        if self.t > 20.0 and not self.cut:
            self.load_on = True
        if self.load_on and not self.cut:
            I = self.ocv(soc) / (self.R_load + r)
            V = self.ocv(soc) - I * r
            if V <= 3.0:
                self.cut, self.load_on, I, V = True, False, 0.0, self.ocv(soc)
        else:
            I, V = 0.0, self.ocv(soc)
        self._I, self._V = I, V
        self.q_used_Ah += I * dt / 3600.0
        self.Q_bat_mAh += I * 1000 * dt / 3600.0
        self.E_bat_Wh += V * I * dt / 3600.0
        # thermostat
        if self.heater_enabled and self.mode == 1:
            if self.T < self.setpoint - self.hyst / 2:
                self.relay = 1
            elif self.T > self.setpoint + self.hyst / 2:
                self.relay = 0
        else:
            self.relay = 0
        P_h = self.P_heater_nom if self.relay else 0.0
        self.E_heater_Wh += P_h * dt / 3600.0
        P_self = I * I * r
        self.T += dt * (P_h + P_self - (self.T - self.ambient) / self.R_th) / self.C_th

    def update(self):
        with self.lock:
            target = (time.monotonic() - self.t0_mono) * self.speed
            while self.t < target:
                dt = min(1.0, target - self.t)
                self._step(dt)
                self.t += dt

    def bat_line(self):
        with self.lock:
            noise = math.sin(self.t * 1.7) * 0.002
            state = 3 if self.cut else (1 if self.load_on else 0)
            return (f"$BAT,{int(self.t*1000)},{self._V+noise:.3f},{self._I*1000:.1f},"
                    f"{self._V*self._I:.4f},{self.T+noise*20:.2f},{self.ambient:.2f},"
                    f"{self.Q_bat_mAh:.2f},{self.E_bat_Wh:.5f},{state}")

    def htr_line(self):
        with self.lock:
            I = (self.P_heater_nom / self.V_heater_supply) if self.relay else 0.0
            return (f"$HTR,{int(self.t*1000)},{self.V_heater_supply - 0.05*self.relay:.3f},"
                    f"{I*1000:.1f},{self.V_heater_supply*I:.4f},{self.T:.2f},{self.relay},"
                    f"{self.setpoint:.1f},{self.hyst:.1f},{self.E_heater_Wh:.5f},{self.mode}")

    def host_time(self):
        return self.t0_wall + self.t

    def command(self, cmd: str):
        cmd = cmd.strip().upper()
        with self.lock:
            try:
                if cmd.startswith("S"):
                    self.setpoint = float(cmd[1:])
                elif cmd.startswith("H"):
                    self.hyst = float(cmd[1:])
                elif cmd.startswith("M"):
                    self.mode = int(cmd[1:])
            except ValueError:
                pass


_sim_rig: SimRig | None = None
_sim_users = 0
_sim_lock = threading.Lock()
SIM_SETTINGS = {"ambient": -30.0, "speed": 60.0}


def _acquire_rig() -> SimRig:
    global _sim_rig, _sim_users
    with _sim_lock:
        if _sim_rig is None:
            _sim_rig = SimRig(SIM_SETTINGS["ambient"], SIM_SETTINGS["speed"])
        _sim_users += 1
        return _sim_rig


def _release_rig():
    global _sim_rig, _sim_users
    with _sim_lock:
        _sim_users -= 1
        if _sim_users <= 0:
            _sim_rig, _sim_users = None, 0


# --------------------------------------------------------------------------
class SerialWorker(QThread):
    """Reads one port. role: 'battery' | 'heater' (used for legacy-format lines)."""
    sample = Signal(str, dict)       # kind ('bat'/'htr'), data incl. t_host
    info = Signal(str, str)          # port, message
    raw = Signal(str, str)           # port, raw line
    status = Signal(str, bool, str)  # port, connected, message

    def __init__(self, port: str, baud: int, role: str, parent=None):
        super().__init__(parent)
        self.port, self.baud, self.role = port, baud, role
        self._stop = threading.Event()
        self._cmds: queue.Queue[str] = queue.Queue()

    def stop(self):
        self._stop.set()

    def send(self, cmd: str):
        self._cmds.put(cmd)

    def _emit_line(self, line, legacy, t_host):
        self.raw.emit(self.port, line)
        parsed = parse_new_line(line)
        if parsed is None:
            blk = legacy.feed(line)
            if blk is not None:
                parsed = legacy_to_role(blk, self.role)
        if parsed is None:
            return
        kind, data = parsed
        if kind == "info":
            self.info.emit(self.port, data)
            return
        data["t_host"] = t_host
        data["port"] = self.port
        self.sample.emit(kind, data)

    def run(self):
        legacy = LegacyBlockParser()
        if self.port in (SIM_BAT, SIM_HTR):
            self._run_sim(legacy)
            return
        try:
            import serial
            ser = serial.Serial(self.port, self.baud, timeout=0.2)
        except Exception as e:  # noqa: BLE001
            self.status.emit(self.port, False, f"Cannot open {self.port}: {e}")
            return
        self.status.emit(self.port, True, f"Connected {self.port} @ {self.baud}")
        buf = b""
        try:
            while not self._stop.is_set():
                while not self._cmds.empty():
                    ser.write((self._cmds.get() + "\n").encode())
                chunk = ser.read(ser.in_waiting or 1)
                if not chunk:
                    continue
                buf += chunk
                while b"\n" in buf:
                    raw, buf = buf.split(b"\n", 1)
                    line = raw.decode("utf-8", errors="replace").strip("\r")
                    self._emit_line(line, legacy, time.time())
        except Exception as e:  # noqa: BLE001
            self.status.emit(self.port, False, f"{self.port} error: {e}")
            return
        finally:
            try:
                ser.close()
            except Exception:
                pass
        self.status.emit(self.port, False, f"Disconnected {self.port}")

    def _run_sim(self, legacy):
        rig = _acquire_rig()
        is_htr = self.port == SIM_HTR
        if is_htr:
            rig.heater_enabled = True
        self.status.emit(self.port, True, f"{self.port} running (x{rig.speed:g} speed)")
        self._emit_line("# simulated rig - not real data", legacy, rig.host_time())
        try:
            last = -1.0
            while not self._stop.is_set():
                while not self._cmds.empty():
                    rig.command(self._cmds.get())
                rig.update()
                if rig.t - last >= 1.0:
                    last = rig.t
                    line = rig.htr_line() if is_htr else rig.bat_line()
                    self._emit_line(line, legacy, rig.host_time())
                time.sleep(max(0.02, 1.0 / rig.speed))
        finally:
            if is_htr:
                rig.heater_enabled = False
            _release_rig()
        self.status.emit(self.port, False, f"{self.port} stopped")
