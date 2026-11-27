"""Session storage. One folder per test:

  data/<YYYYmmdd_HHMMSS>_<name>/
      meta.json      test metadata (cell, chamber temperature, heated, ...)
      battery.csv    battery logger samples (flushed every line)
      heater.csv     heater controller samples
      events.csv     user markers / firmware messages
  data/_raw/<date>_<port>.log   every raw serial line, always on (safety net)
"""
from __future__ import annotations

import csv
import json
import math
import re
import time
from datetime import datetime
from pathlib import Path

from .protocol import BAT_COLUMNS, HTR_COLUMNS

META_FIELDS = [
    # key, label, default
    ("name", "Test name", ""),
    ("cell_id", "Cell ID", "cell-01"),
    ("cell_model", "Cell model", ""),
    ("nominal_mAh", "Nominal capacity [mAh]", ""),
    ("chamber_C", "Chamber setpoint [°C]", ""),
    ("heated", "Heated test", False),
    ("heater_setpoint_C", "Heater setpoint [°C]", ""),
    ("load_ohm", "Load resistor [Ω]", "5.1"),
    ("cutoff_hw_V", "HW cutoff [V]", "3.0"),
    ("soak_min", "Cold soak before start [min]", ""),
    ("operator", "Operator", ""),
    ("notes", "Notes", ""),
]


def default_data_dir() -> Path:
    return Path.home() / "HAPS_BatteryLab_data"


def _slug(s: str) -> str:
    s = re.sub(r"[^A-Za-z0-9_.+-]+", "_", s.strip())
    return s.strip("_")[:60] or "test"


class RawLogger:
    def __init__(self, data_dir: Path):
        self.dir = Path(data_dir) / "_raw"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.files = {}

    def write(self, port: str, line: str):
        key = (_slug(port), datetime.now().strftime("%Y%m%d"))
        f = self.files.get(key)
        if f is None:
            f = open(self.dir / f"{key[1]}_{key[0]}.log", "a", encoding="utf-8")
            self.files[key] = f
        f.write(f"{time.time():.3f}\t{line}\n")
        f.flush()

    def close(self):
        for f in self.files.values():
            f.close()
        self.files.clear()


class SessionWriter:
    def __init__(self, data_dir: Path, meta: dict):
        self.start = time.time()
        stamp = datetime.fromtimestamp(self.start).strftime("%Y%m%d_%H%M%S")
        self.path = Path(data_dir) / f"{stamp}_{_slug(meta.get('name') or 'test')}"
        self.path.mkdir(parents=True, exist_ok=False)
        self.meta = dict(meta)
        self.meta["start_unix"] = self.start
        self.meta["start_iso"] = datetime.fromtimestamp(self.start).isoformat(timespec="seconds")
        self.meta["software"] = "HAPS Battery Lab 1.0"
        self.save_meta()
        self._fb = open(self.path / "battery.csv", "w", newline="", encoding="utf-8")
        self._fh = open(self.path / "heater.csv", "w", newline="", encoding="utf-8")
        self._fe = open(self.path / "events.csv", "w", newline="", encoding="utf-8")
        self.wb = csv.writer(self._fb)
        self.wh = csv.writer(self._fh)
        self.we = csv.writer(self._fe)
        self.wb.writerow(BAT_COLUMNS)
        self.wh.writerow(HTR_COLUMNS)
        self.we.writerow(["t_host", "source", "text"])
        self.n_bat = self.n_htr = 0

    @staticmethod
    def _fmt(v):
        if isinstance(v, float):
            return "" if math.isnan(v) else f"{v:.6g}" if abs(v) < 1e5 else f"{v:.3f}"
        return v

    def add(self, kind: str, d: dict):
        if kind == "bat":
            self.wb.writerow([self._fmt(d.get(c, math.nan)) for c in BAT_COLUMNS])
            self._fb.flush()
            self.n_bat += 1
        elif kind == "htr":
            self.wh.writerow([self._fmt(d.get(c, math.nan)) for c in HTR_COLUMNS])
            self._fh.flush()
            self.n_htr += 1

    def event(self, source: str, text: str, t=None):
        self.we.writerow([f"{(t or time.time()):.3f}", source, text])
        self._fe.flush()

    def save_meta(self):
        with open(self.path / "meta.json", "w", encoding="utf-8") as f:
            json.dump(self.meta, f, indent=2, ensure_ascii=False)

    def close(self):
        self.meta["stop_unix"] = time.time()
        self.meta["stop_iso"] = datetime.now().isoformat(timespec="seconds")
        self.meta["n_battery_samples"] = self.n_bat
        self.meta["n_heater_samples"] = self.n_htr
        self.save_meta()
        for f in (self._fb, self._fh, self._fe):
            f.close()


def list_sessions(data_dir: Path) -> list[Path]:
    d = Path(data_dir)
    if not d.exists():
        return []
    return sorted([p for p in d.iterdir() if p.is_dir() and (p / "meta.json").exists()],
                  reverse=True)


def read_meta(path: Path) -> dict:
    with open(Path(path) / "meta.json", encoding="utf-8") as f:
        return json.load(f)


def write_meta(path: Path, meta: dict):
    with open(Path(path) / "meta.json", "w", encoding="utf-8") as f:
        json.dump(meta, f, indent=2, ensure_ascii=False)
