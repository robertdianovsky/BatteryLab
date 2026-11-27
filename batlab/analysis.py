"""Offline evaluation of recorded sessions.

Capacity and energy are recomputed here from raw V/I/t (the firmware totals are
kept only as a cross-check), so cutoff voltage and lead resistance can be changed
after the test.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd

from .storage import read_meta


@dataclass
class Session:
    path: Path
    meta: dict
    bat: pd.DataFrame
    htr: pd.DataFrame
    events: pd.DataFrame

    @property
    def chamber_C(self) -> float:
        try:
            return float(self.meta.get("chamber_C"))
        except (TypeError, ValueError):
            return math.nan

    @property
    def heated(self) -> bool:
        return bool(self.meta.get("heated"))

    @property
    def label(self) -> str:
        parts = []
        if not math.isnan(self.chamber_C):
            parts.append(f"{self.chamber_C:+.0f} °C")
        parts.append("heated" if self.heated else "unheated")
        if self.heated and self.meta.get("heater_setpoint_C") not in (None, ""):
            parts[-1] += f" (set {float(self.meta['heater_setpoint_C']):+.0f} °C)"
        cid = self.meta.get("cell_id")
        if cid:
            parts.append(str(cid))
        return ", ".join(parts)

    @property
    def name(self) -> str:
        return self.path.name


def _read_csv(p: Path) -> pd.DataFrame:
    if not p.exists() or p.stat().st_size == 0:
        return pd.DataFrame()
    try:
        return pd.read_csv(p)
    except pd.errors.EmptyDataError:
        return pd.DataFrame()


def _time_base(df: pd.DataFrame, t0: float) -> tuple[pd.DataFrame, float]:
    """Adds column t_s (seconds since session start). Uses the device clock when it
    is available and monotonic (less jitter than USB host timestamps), anchored to
    the first host timestamp. Returns (df, clock deviation in ppm or nan)."""
    if df.empty:
        return df, math.nan
    df = df.sort_values("t_host").reset_index(drop=True)
    ms = df["t_dev_ms"].to_numpy(dtype=float) if "t_dev_ms" in df else np.full(len(df), np.nan)
    host = df["t_host"].to_numpy(dtype=float)
    ppm = math.nan
    if np.isfinite(ms).all() and len(ms) > 1 and np.all(np.diff(ms) >= 0):
        t_abs = host[0] + (ms - ms[0]) / 1000.0
        dev_span = (ms[-1] - ms[0]) / 1000.0
        if dev_span > 600:
            ppm = ((host[-1] - host[0]) - dev_span) / dev_span * 1e6
    else:
        t_abs = host
    df["t_s"] = t_abs - t0
    return df, ppm


def load_session(path: Path) -> Session:
    path = Path(path)
    meta = read_meta(path)
    bat = _read_csv(path / "battery.csv")
    htr = _read_csv(path / "heater.csv")
    ev = _read_csv(path / "events.csv")
    t0 = float(meta.get("start_unix") or (bat["t_host"].min() if not bat.empty else 0.0))
    bat, ppm_b = _time_base(bat, t0)
    htr, ppm_h = _time_base(htr, t0)
    if not ev.empty:
        ev["t_s"] = ev["t_host"] - t0
    meta["_clock_ppm_battery"] = ppm_b
    meta["_clock_ppm_heater"] = ppm_h
    return Session(path, meta, bat, htr, ev)


@dataclass
class EvalResult:
    session: Session
    metrics: dict
    curve: pd.DataFrame            # discharge window: t_s, V_cell, I_mA, Q_mAh, E_Wh, T_cell
    cutoffs: list = field(default_factory=list)


def _cum_trapz(y, t):
    out = np.zeros_like(y, dtype=float)
    if len(y) > 1:
        out[1:] = np.cumsum(0.5 * (y[1:] + y[:-1]) * np.diff(t))
    return out


def _heater_energy(htr: pd.DataFrame, t_from: float, t_to: float) -> tuple[float, float, float]:
    """Left-rectangle integration (relay state holds until the next sample).
    Returns (energy Wh, duty cycle, mean power W) for t_from <= t < t_to."""
    if htr.empty or not math.isfinite(t_from) or not math.isfinite(t_to) or t_to <= t_from:
        return 0.0 if htr.empty else math.nan, math.nan, math.nan
    t = htr["t_s"].to_numpy(float)
    P = np.nan_to_num(htr["P_W"].to_numpy(float), nan=0.0)
    P = np.clip(P, 0, None)
    dt = np.diff(t, append=t[-1])
    med = np.median(dt[dt > 0]) if np.any(dt > 0) else 1.0
    dt = np.minimum(dt, 5 * med)       # don't bridge logging gaps with a stale state
    m = (t >= t_from) & (t < t_to)
    if not m.any():
        return math.nan, math.nan, math.nan
    E = float(np.sum(P[m] * dt[m]) / 3600.0)
    span = float(np.sum(dt[m]))
    relay = htr["relay"].to_numpy(float)[m] if "relay" in htr else np.array([np.nan])
    duty = float(np.nansum(relay * dt[m]) / span) if np.isfinite(relay).any() and span > 0 else math.nan
    return E, duty, (E * 3600.0 / span if span > 0 else math.nan)


def evaluate(s: Session, cutoffs=(3.0,), r_lead_ohm: float = 0.0,
             min_current_mA: float = 20.0) -> EvalResult:
    cutoffs = sorted({float(c) for c in cutoffs}, reverse=True)
    m: dict = {
        "session": s.name, "label": s.label, "cell_id": s.meta.get("cell_id", ""),
        "chamber_C": s.chamber_C, "heated": s.heated,
        "heater_setpoint_C": s.meta.get("heater_setpoint_C", ""),
        "r_lead_ohm": r_lead_ohm,
    }
    bat = s.bat
    empty_curve = pd.DataFrame(columns=["t_s", "V_cell", "I_mA", "Q_mAh", "E_Wh", "T_cell"])
    if bat.empty or "I_mA" not in bat:
        m["status"] = "no battery data"
        return EvalResult(s, m, empty_curve, cutoffs)

    t = bat["t_s"].to_numpy(float)
    I = np.nan_to_num(bat["I_mA"].to_numpy(float), nan=0.0)
    V = bat["V"].to_numpy(float)
    Vc = V + (I / 1000.0) * r_lead_ohm
    dis = I > min_current_mA
    if not dis.any():
        m["status"] = "no discharge detected"
        return EvalResult(s, m, empty_curve, cutoffs)

    i0 = int(np.argmax(dis))
    i_last = int(len(dis) - 1 - np.argmax(dis[::-1]))
    # integrate only across intervals where both ends are discharging
    Ieff = np.where(dis, I, 0.0)
    Peff = np.where(dis, Vc * I / 1000.0, 0.0)
    both = np.zeros(len(t), bool)
    both[1:] = dis[1:] & dis[:-1]
    dQ = np.zeros(len(t))
    dE = np.zeros(len(t))
    dQ[1:] = np.where(both[1:], 0.5 * (Ieff[1:] + Ieff[:-1]) * np.diff(t) / 3600.0, 0.0)
    dE[1:] = np.where(both[1:], 0.5 * (Peff[1:] + Peff[:-1]) * np.diff(t) / 3600.0, 0.0)
    cQ, cE = np.cumsum(dQ), np.cumsum(dE)

    t_start = t[i0]
    m["t_discharge_start_s"] = t_start
    m["Q_total_mAh"] = cQ[i_last]
    m["E_total_Wh"] = cE[i_last]
    m["duration_total_min"] = (t[i_last] - t_start) / 60.0

    t_end_main = t[i_last]
    for k, c in enumerate(cutoffs):
        idx = np.where(dis & (Vc <= c) & (np.arange(len(t)) > i0))[0]
        if len(idx):
            i = int(idx[0])
            v1, v2 = Vc[i - 1], Vc[i]
            f = (v1 - c) / (v1 - v2) if v1 != v2 else 1.0
            f = min(max(f, 0.0), 1.0)
            Qc = cQ[i - 1] + f * (cQ[i] - cQ[i - 1])
            Ec = cE[i - 1] + f * (cE[i] - cE[i - 1])
            tc = t[i - 1] + f * (t[i] - t[i - 1])
            reached = True
        else:
            Qc, Ec, tc, reached = cQ[i_last], cE[i_last], t[i_last], False
        tag = f"@{c:.2f}V"
        m[f"Q_mAh{tag}"] = Qc
        m[f"E_Wh{tag}"] = Ec
        m[f"duration_min{tag}"] = (tc - t_start) / 60.0
        m[f"cutoff_reached{tag}"] = reached
        if k == len(cutoffs) - 1:     # lowest cutoff defines main window
            t_end_main = tc
    main_tag = f"@{min(cutoffs):.2f}V"
    m["Q_main_mAh"] = m[f"Q_mAh{main_tag}"]
    m["E_main_Wh"] = m[f"E_Wh{main_tag}"]
    m["main_cutoff_V"] = min(cutoffs)

    w = (t >= t_start) & (t <= t_end_main) & dis
    m["V_mean"] = float(np.nanmean(Vc[w])) if w.any() else math.nan
    m["I_mean_mA"] = float(np.mean(I[w])) if w.any() else math.nan
    Tc = bat["T_cell"].to_numpy(float) if "T_cell" in bat else np.full(len(t), np.nan)
    Ta = bat["T_aux"].to_numpy(float) if "T_aux" in bat else np.full(len(t), np.nan)
    with np.errstate(all="ignore"):
        m["T_cell_start_C"] = float(Tc[i0]) if np.isfinite(Tc[i0]) else math.nan
        m["T_cell_mean_C"] = float(np.nanmean(Tc[w])) if np.isfinite(Tc[w]).any() else math.nan
        m["T_cell_min_C"] = float(np.nanmin(Tc[w])) if np.isfinite(Tc[w]).any() else math.nan
        m["T_cell_max_C"] = float(np.nanmax(Tc[w])) if np.isfinite(Tc[w]).any() else math.nan
        m["T_aux_mean_C"] = float(np.nanmean(Ta[w])) if np.isfinite(Ta[w]).any() else math.nan

    # open-circuit voltage before load and ~1 s DC resistance
    pre = np.where(~dis[:i0])[0]
    if len(pre):
        ocv = float(np.median(V[pre[-10:]]))
        m["OCV_pre_V"] = ocv
        if I[i0] > 0:
            m["R_dc_mOhm"] = ((ocv - V[i0]) / (I[i0] / 1000.0) - r_lead_ohm) * 1000.0
    else:
        m["OCV_pre_V"] = math.nan
        m["R_dc_mOhm"] = math.nan
    post = np.where(~dis[i_last + 1:])[0]
    m["V_rest_end_V"] = float(V[i_last + 1 + post[-1]]) if len(post) else math.nan
    m["rest_after_end_min"] = (t[-1] - t[i_last]) / 60.0 if len(post) else 0.0

    m["fw_mAh_final"] = float(bat["fw_mAh"].dropna().iloc[-1]) if "fw_mAh" in bat and bat["fw_mAh"].notna().any() else math.nan
    m["fw_Wh_final"] = float(bat["fw_Wh"].dropna().iloc[-1]) if "fw_Wh" in bat and bat["fw_Wh"].notna().any() else math.nan
    dts = np.diff(t)
    m["max_gap_s"] = float(dts.max()) if len(dts) else math.nan
    m["clock_ppm_battery"] = s.meta.get("_clock_ppm_battery", math.nan)

    # heater
    h = s.htr
    if not h.empty:
        E_win, duty, P_mean = _heater_energy(h, t_start, t_end_main)
        E_pre, _, _ = _heater_energy(h, -1e12, t_start)
        E_all, _, _ = _heater_energy(h, -1e12, 1e12)
        m["E_heater_discharge_Wh"] = E_win
        m["E_heater_discharge_fw_Wh"] = math.nan       # firmware counter, cross-check
        if "fw_Wh" in h and h["fw_Wh"].notna().sum() > 1:
            hf = h[h["fw_Wh"].notna()]
            fw = np.interp([t_start, t_end_main], hf["t_s"], hf["fw_Wh"])
            m["E_heater_discharge_fw_Wh"] = float(fw[1] - fw[0])
        m["E_heater_preheat_Wh"] = 0.0 if not math.isfinite(E_pre) else E_pre
        m["E_heater_total_Wh"] = E_all
        m["heater_duty"] = duty
        m["P_heater_mean_W"] = P_mean
        hw = (h["t_s"] >= t_start) & (h["t_s"] <= t_end_main)
        Tctl = h.loc[hw, "T_ctrl"] if "T_ctrl" in h else pd.Series(dtype=float)
        m["T_ctrl_mean_C"] = float(Tctl.mean()) if Tctl.notna().any() else math.nan
        T_amb = m["T_aux_mean_C"] if math.isfinite(m["T_aux_mean_C"]) else s.chamber_C
        if math.isfinite(P_mean) and P_mean > 0.05 and math.isfinite(T_amb) and math.isfinite(m["T_ctrl_mean_C"]):
            m["R_th_est_K_per_W"] = (m["T_ctrl_mean_C"] - T_amb) / P_mean
        else:
            m["R_th_est_K_per_W"] = math.nan
        Eh = E_win if math.isfinite(E_win) else 0.0
        m["E_net_Wh"] = m["E_main_Wh"] - Eh
        m["E_net_incl_preheat_Wh"] = m["E_main_Wh"] - Eh - m["E_heater_preheat_Wh"]
    else:
        for k in ("E_heater_discharge_Wh", "E_heater_preheat_Wh", "E_heater_total_Wh"):
            m[k] = 0.0
        for k in ("heater_duty", "P_heater_mean_W", "T_ctrl_mean_C", "R_th_est_K_per_W"):
            m[k] = math.nan
        m["E_net_Wh"] = m["E_main_Wh"]
        m["E_net_incl_preheat_Wh"] = m["E_main_Wh"]
    m["status"] = "ok"

    sl = slice(i0, int(np.searchsorted(t, t_end_main, side="right")))
    curve = pd.DataFrame({
        "t_s": t[sl] - t_start, "V_cell": Vc[sl], "I_mA": I[sl],
        "Q_mAh": cQ[sl], "E_Wh": cE[sl], "T_cell": Tc[sl],
    })
    curve = curve[dis[sl]].reset_index(drop=True)
    return EvalResult(s, m, curve, cutoffs)


def summary_table(results: list[EvalResult]) -> pd.DataFrame:
    return pd.DataFrame([r.metrics for r in results])


def energy_balance(results: list[EvalResult]) -> pd.DataFrame:
    """Pairs each heated test with an unheated reference at the same chamber
    temperature (same cell preferred) and computes the net benefit of heating."""
    rows = []
    ok = [r for r in results if r.metrics.get("status") == "ok"]
    refs = [r for r in ok if not r.session.heated]
    for h in [r for r in ok if r.session.heated]:
        Tch = h.session.chamber_C
        cands = [r for r in refs if math.isfinite(Tch) and math.isfinite(r.session.chamber_C)
                 and abs(r.session.chamber_C - Tch) <= 0.5]
        same = [r for r in cands if r.metrics["cell_id"] == h.metrics["cell_id"]]
        ref = (same or cands or [None])[0]
        mh = h.metrics
        row = {
            "chamber_C": Tch, "heated_session": h.session.name,
            "heater_setpoint_C": mh.get("heater_setpoint_C"),
            "cell_id": mh["cell_id"], "cutoff_V": mh["main_cutoff_V"],
            "E_heated_Wh": mh["E_main_Wh"], "Q_heated_mAh": mh["Q_main_mAh"],
            "E_heater_discharge_Wh": mh["E_heater_discharge_Wh"],
            "E_heater_preheat_Wh": mh["E_heater_preheat_Wh"],
        }
        if ref is not None:
            mr = ref.metrics
            dE = mh["E_main_Wh"] - mr["E_main_Wh"]
            cost = (mh["E_heater_discharge_Wh"] or 0) + (mh["E_heater_preheat_Wh"] or 0)
            row.update({
                "reference_session": ref.session.name,
                "E_unheated_Wh": mr["E_main_Wh"], "Q_unheated_mAh": mr["Q_main_mAh"],
                "dE_from_heating_Wh": dE,
                "dQ_from_heating_mAh": mh["Q_main_mAh"] - mr["Q_main_mAh"],
                "net_gain_Wh": dE - cost,
                "net_gain_pct_of_unheated": (dE - cost) / mr["E_main_Wh"] * 100 if mr["E_main_Wh"] > 0 else math.nan,
                "verdict": "NET GAIN" if dE - cost > 0 else "NET LOSS",
            })
        else:
            row.update({"reference_session": "", "verdict": "no unheated reference at this temperature"})
        rows.append(row)
    return pd.DataFrame(rows)


def resampled_timeseries(s: Session, step_s: float = 1.0, r_lead_ohm: float = 0.0,
                         min_current_mA: float = 20.0) -> pd.DataFrame:
    """Battery + heater data merged on one common time grid."""
    ends = [df["t_s"].max() for df in (s.bat, s.htr) if not df.empty]
    starts = [df["t_s"].min() for df in (s.bat, s.htr) if not df.empty]
    if not ends:
        return pd.DataFrame()
    grid = np.arange(math.floor(min(starts)), max(ends) + step_s / 2, step_s)
    out = pd.DataFrame({"t_s": grid, "t_min": grid / 60.0})
    if not s.bat.empty:
        b = s.bat
        tb = b["t_s"].to_numpy(float)
        I = np.nan_to_num(b["I_mA"].to_numpy(float))
        V = b["V"].to_numpy(float) + I / 1000.0 * r_lead_ohm
        dis = I > min_current_mA
        P = np.where(dis, V * I / 1000.0, 0.0)
        cQ = _cum_trapz(np.where(dis, I, 0.0), tb) / 3600.0
        cE = _cum_trapz(P, tb) / 3600.0
        inside = (grid >= tb[0]) & (grid <= tb[-1])
        for col, y in (("V_cell", V), ("I_mA", I), ("P_bat_W", P), ("Q_mAh", cQ), ("E_bat_Wh", cE),
                       ("T_cell", b["T_cell"].to_numpy(float) if "T_cell" in b else None),
                       ("T_aux", b["T_aux"].to_numpy(float) if "T_aux" in b else None)):
            if y is None:
                continue
            ok = np.isfinite(y)
            out[col] = np.where(inside, np.interp(grid, tb[ok], y[ok]) if ok.sum() > 1 else np.nan, np.nan)
    if not s.htr.empty:
        h = s.htr
        th = h["t_s"].to_numpy(float)
        inside = (grid >= th[0]) & (grid <= th[-1])
        idx = np.clip(np.searchsorted(th, grid, side="right") - 1, 0, len(th) - 1)
        for col, src in (("P_heater_W", "P_W"), ("relay", "relay"), ("T_ctrl", "T_ctrl"),
                         ("setpoint_C", "setpoint")):
            if src in h:
                y = h[src].to_numpy(float)[idx]
                out[col] = np.where(inside, y, np.nan)
        Ph = np.clip(np.nan_to_num(out.get("P_heater_W", pd.Series(0, index=out.index)).to_numpy(float)), 0, None)
        out["E_heater_Wh"] = np.cumsum(Ph * step_s) / 3600.0
    return out
