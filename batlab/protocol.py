"""Serial line parsers.

Two input formats are supported:

1. NEW firmware (BatteryLogger.ino / HeaterController.ino, 115200 baud)
   one machine-readable line per sample:
     $BAT,ms,V,mA,W,T1_C,T2_C,fw_mAh,fw_Wh,state
     $HTR,ms,V,mA,W,T_C,relay,setpoint_C,hyst_C,fw_Wh,mode
   Lines starting with '#' are info/warning messages.

2. LEGACY firmware (the original Tester.ino / Vyhrevanie.ino, 9600 baud)
   multi-line human readable blocks between '===== BATTERY TEST =====' and
   '========================'. No device timestamp -> host time is used.
"""
from __future__ import annotations

import math

BAT_STATES = {0: "WAITING", 1: "RUNNING", 2: "PAUSED (no load)", 3: "FINISHED", 4: "BELOW CUTOFF"}
HTR_MODES = {0: "OFF", 1: "THERMOSTAT"}

BAT_COLUMNS = ["t_host", "t_dev_ms", "V", "I_mA", "P_W", "T_cell", "T_aux",
               "fw_mAh", "fw_Wh", "state"]
HTR_COLUMNS = ["t_host", "t_dev_ms", "V", "I_mA", "P_W", "T_ctrl", "relay",
               "setpoint", "hyst", "fw_Wh", "mode"]


def _f(s: str) -> float:
    try:
        v = float(s)
        return v
    except (ValueError, TypeError):
        return math.nan  # 'nan', 'ovf', 'inf' from Arduino Print, garbage


def parse_new_line(line: str):
    """Return (kind, dict) for a $BAT/$HTR line, ('info', text) for '#', else None."""
    line = line.strip()
    if not line:
        return None
    if line.startswith("#"):
        return ("info", line[1:].strip())
    if line.startswith("$BAT,"):
        p = line.split(",")
        if len(p) < 10:
            return None
        return ("bat", {
            "t_dev_ms": _f(p[1]), "V": _f(p[2]), "I_mA": _f(p[3]), "P_W": _f(p[4]),
            "T_cell": _f(p[5]), "T_aux": _f(p[6]), "fw_mAh": _f(p[7]),
            "fw_Wh": _f(p[8]), "state": _f(p[9]),
        })
    if line.startswith("$HTR,"):
        p = line.split(",")
        if len(p) < 11:
            return None
        return ("htr", {
            "t_dev_ms": _f(p[1]), "V": _f(p[2]), "I_mA": _f(p[3]), "P_W": _f(p[4]),
            "T_ctrl": _f(p[5]), "relay": _f(p[6]), "setpoint": _f(p[7]),
            "hyst": _f(p[8]), "fw_Wh": _f(p[9]), "mode": _f(p[10]),
        })
    return None


def _is_rule(s: str) -> bool:
    return len(s) >= 5 and set(s) == {"="}


class LegacyBlockParser:
    """Assembles the original sketches' multi-line output into samples.

    Handles both legacy formats:
      * Tester.ino:          '===== BATTERY TEST =====' ... '========================'
      * Vyhrevanie(.ok).ino: '========================' ... '========================'
    A rule line opens a block if none is open (or the open one is still empty) and
    closes it otherwise, so the parser resynchronises if it starts mid-stream.
    """

    def __init__(self):
        self.block = None

    def feed(self, line: str):
        """Feed one line. Returns a dict when a full block is complete, else None."""
        s = line.strip()
        if s.startswith("===== BATTERY TEST"):
            self.block = {}
            return None
        if _is_rule(s):
            if self.block:                       # open and has fields -> close
                b, self.block = self.block, None
                return b if "V" in b else None
            self.block = {}                      # open (or restart an empty one)
            return None
        if self.block is None:
            return None
        if ":" in s:
            key, rest = s.split(":", 1)
            key = key.strip().lower()
            parts = rest.split()
            val = _f(parts[0]) if parts else math.nan
            unit = parts[1] if len(parts) > 1 else ""
            if key == "voltage":
                self.block["V"] = val
            elif key == "current":
                self.block["I_mA"] = val * 1000.0 if unit.upper() == "A" else val
            elif key == "power":
                self.block["P_W"] = val
            elif key == "capacity":
                self.block["fw_mAh"] = val
            elif key == "energy":
                self.block["fw_Wh"] = val
            elif key == "temperature":
                self.block["T"] = val            # 'SENSOR ERROR' -> nan
            elif key == "relay":
                self.block["relay"] = 1 if rest.strip().upper().startswith("ON") else 0
        else:
            up = s.upper()
            if "TEST FINISHED" in up:
                self.block["state"] = 3
            elif "WAITING FOR DISCHARGE" in up:
                self.block["state"] = 0
            elif "WAITING FOR LOAD" in up:
                self.block["state"] = 2
            elif "TEST RUNNING" in up:
                self.block["state"] = 1
        return None


def legacy_to_role(block: dict, role: str) -> tuple[str, dict]:
    """Map a legacy block to a battery or heater sample. The block content decides
    when it can (relay line = heater sketch, capacity line = battery sketch);
    otherwise the port role chosen in the GUI is used."""
    if "relay" in block:
        role = "heater"
    elif "fw_mAh" in block:
        role = "battery"
    if role == "heater":
        return ("htr", {
            "t_dev_ms": math.nan, "V": block.get("V", math.nan),
            "I_mA": block.get("I_mA", math.nan), "P_W": block.get("P_W", math.nan),
            "T_ctrl": block.get("T", math.nan), "relay": block.get("relay", math.nan),
            "setpoint": math.nan, "hyst": math.nan,
            "fw_Wh": block.get("fw_Wh", math.nan), "mode": math.nan,
        })
    return ("bat", {
        "t_dev_ms": math.nan, "V": block.get("V", math.nan),
        "I_mA": block.get("I_mA", math.nan), "P_W": block.get("P_W", math.nan),
        "T_cell": block.get("T", math.nan), "T_aux": math.nan,
        "fw_mAh": block.get("fw_mAh", math.nan), "fw_Wh": block.get("fw_Wh", math.nan),
        "state": block.get("state", math.nan),
    })
