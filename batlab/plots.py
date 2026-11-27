"""Publication-style matplotlib figures (PNG 300 dpi + PDF + SVG export)."""
from __future__ import annotations

import math
from pathlib import Path

import matplotlib as mpl
import numpy as np
from matplotlib.colors import LinearSegmentedColormap
from matplotlib.figure import Figure

# validated categorical slots (light surface) + chart chrome
C_BLUE, C_ORANGE, C_AQUA = "#257de0", "#f47230", "#00b894"
INK, INK2, GRID, AXIS = "#191919", "#666666", "#e7e7e7", "#c2c2c2"
BLUE_RAMP = ["#84b9f3", "#519ced", "#257de0", "#1b64be", "#0f4a96", "#0e3d7e"]
ORANGE_RAMP = ["#f9b48f", "#f6915c", "#f47230", "#d65a1c", "#ad4512", "#83330c"]
CM_UNHEATED = LinearSegmentedColormap.from_list("unheated", BLUE_RAMP[::-1])  # cold = dark
CM_HEATED = LinearSegmentedColormap.from_list("heated", ORANGE_RAMP[::-1])

STYLE = {
    "font.family": "DejaVu Sans", "font.size": 9, "axes.titlesize": 10,
    "axes.labelsize": 9, "legend.fontsize": 8, "xtick.labelsize": 8, "ytick.labelsize": 8,
    "axes.edgecolor": AXIS, "axes.labelcolor": INK, "text.color": INK,
    "xtick.color": INK2, "ytick.color": INK2, "axes.grid": True, "grid.color": GRID,
    "grid.linewidth": 0.6, "axes.spines.top": False, "axes.spines.right": False,
    "xtick.direction": "out", "ytick.direction": "out", "lines.linewidth": 1.5,
    "legend.frameon": False, "axes.axisbelow": True, "figure.dpi": 100, "savefig.dpi": 300,
    "savefig.bbox": "tight", "pdf.fonttype": 42, "svg.fonttype": "none",
}


def _fig(w=6.5, h=4.0, **kw) -> Figure:
    with mpl.rc_context(STYLE):
        f = Figure(figsize=(w, h), layout="constrained", **kw)
    return f


def _styled(func):
    def wrap(*a, **k):
        with mpl.rc_context(STYLE):
            return func(*a, **k)
    wrap.__name__ = func.__name__
    wrap.__doc__ = func.__doc__
    return wrap


def _temp_color(results):
    """Colour each result by chamber temperature: blue ramp unheated, orange ramp heated."""
    temps = [r.session.chamber_C for r in results if math.isfinite(r.session.chamber_C)]
    lo, hi = (min(temps), max(temps)) if temps else (0, 1)
    span = (hi - lo) or 1.0
    out = []
    for i, r in enumerate(results):
        T = r.session.chamber_C
        x = 0.85 * (T - lo) / span if math.isfinite(T) else (i / max(len(results) - 1, 1))
        cm = CM_HEATED if r.session.heated else CM_UNHEATED
        out.append(cm(0.1 + x * 0.85))
    return out


def _empty(fig, msg):
    ax = fig.add_subplot(111)
    ax.text(0.5, 0.5, msg, ha="center", va="center", color=INK2, transform=ax.transAxes)
    ax.set_axis_off()
    return fig


@_styled
def fig_discharge(results, x="Q", fig=None):
    """Overlay of discharge curves: cell voltage vs delivered capacity (or energy)."""
    fig = fig or _fig()
    res = [r for r in results if len(r.curve)]
    if not res:
        return _empty(fig, "No discharge data in selection")
    ax = fig.add_subplot(111)
    res = sorted(res, key=lambda r: (-(r.session.chamber_C if math.isfinite(r.session.chamber_C) else 99), r.session.heated))
    for r, c in zip(res, _temp_color(res)):
        xx = r.curve["Q_mAh"] if x == "Q" else r.curve["E_Wh"]
        ax.plot(xx, r.curve["V_cell"], color=c, lw=1.5,
                ls="--" if r.session.heated else "-", label=r.session.label)
    for cut in sorted({r.metrics.get("main_cutoff_V") for r in res if r.metrics.get("main_cutoff_V")}):
        ax.axhline(cut, color=INK2, lw=0.8, ls=":")
        ax.text(0.01, cut, f"cutoff {cut:.2f} V", va="bottom", ha="left", color=INK2, fontsize=7,
                transform=ax.get_yaxis_transform())
    ax.set_xlabel("Delivered capacity [mAh]" if x == "Q" else "Delivered energy [Wh]")
    ax.set_ylabel("Cell voltage [V]")
    ax.set_title("Discharge curves" + (" vs capacity" if x == "Q" else " vs energy"), loc="left")
    ax.set_xlim(left=0)
    ax.legend(loc="upper right", ncols=1 if len(res) < 8 else 2, handlelength=2.5)
    return fig


@_styled
def fig_timeseries(r, fig=None):
    """Time history of one test: voltage, current, temperatures, heater power."""
    fig = fig or _fig(6.5, 6.5)
    s = r.session
    has_h = not s.htr.empty
    n = 4 if has_h else 3
    axs = fig.subplots(n, 1, sharex=True)
    b = s.bat
    if b.empty:
        return fig
    tm = b["t_s"] / 60.0
    rl = r.metrics.get("r_lead_ohm", 0.0) or 0.0
    axs[0].plot(tm, b["V"] + b["I_mA"].fillna(0) / 1000 * rl, color=C_BLUE, lw=1.2)
    axs[0].set_ylabel("Cell voltage\n[V]")
    axs[1].plot(tm, b["I_mA"], color=C_BLUE, lw=1.2)
    axs[1].set_ylabel("Discharge\ncurrent [mA]")
    if "T_cell" in b and b["T_cell"].notna().any():
        axs[2].plot(tm, b["T_cell"], color=C_BLUE, lw=1.2, label="Cell (logger)")
    if "T_aux" in b and b["T_aux"].notna().any():
        axs[2].plot(tm, b["T_aux"], color=C_AQUA, lw=1.2, label="Ambient / aux")
    if has_h:
        h = s.htr
        th = h["t_s"] / 60.0
        if h["T_ctrl"].notna().any():
            axs[2].plot(th, h["T_ctrl"], color=C_ORANGE, lw=1.2, label="Heater control sensor")
        if "setpoint" in h and h["setpoint"].notna().any():
            axs[2].plot(th, h["setpoint"], color=INK2, lw=0.9, ls="--", label="Setpoint")
        axs[3].step(th, h["P_W"].clip(lower=0), where="post", color=C_ORANGE, lw=1.0)
        axs[3].set_ylabel("Heater\npower [W]")
    axs[2].set_ylabel("Temperature\n[°C]")
    if len(axs[2].lines) > 1:
        axs[2].legend(loc="best", ncols=2)
    t0 = r.metrics.get("t_discharge_start_s")
    if t0 is not None and math.isfinite(t0):
        t1 = t0 + r.metrics.get(f"duration_min@{r.metrics['main_cutoff_V']:.2f}V", 0) * 60
        for ax in axs:
            ax.axvspan(t0 / 60, t1 / 60, color=GRID, alpha=0.5, lw=0, zorder=0)
    if not s.events.empty:
        for _, e in s.events[s.events["source"] == "user"].iterrows():
            for ax in axs:
                ax.axvline(e["t_s"] / 60, color=INK2, lw=0.7, ls=":")
            axs[0].annotate(str(e["text"])[:24], (e["t_s"] / 60, 1), xycoords=("data", "axes fraction"),
                            rotation=90, va="top", ha="right", fontsize=6, color=INK2)
    axs[-1].set_xlabel("Time since recording start [min]")
    fig.suptitle(s.label, x=0.02, ha="left", fontsize=10)
    return fig


@_styled
def fig_vs_temperature(results, fig=None):
    """Delivered capacity and energy versus chamber temperature, heated vs unheated."""
    fig = fig or _fig(6.5, 3.2)
    res = [r for r in results if r.metrics.get("status") == "ok" and math.isfinite(r.session.chamber_C)]
    if not res:
        return _empty(fig, "Need evaluated tests with a chamber temperature set")
    a1, a2 = fig.subplots(1, 2)
    for heated, col, mk, lab in ((False, C_BLUE, "o", "Unheated"), (True, C_ORANGE, "s", "Heated")):
        g = sorted([r for r in res if r.session.heated == heated], key=lambda r: r.session.chamber_C)
        if not g:
            continue
        T = [r.session.chamber_C for r in g]
        a1.plot(T, [r.metrics["Q_main_mAh"] for r in g], color=col, marker=mk, ms=6, lw=1.5, label=lab)
        a2.plot(T, [r.metrics["E_main_Wh"] for r in g], color=col, marker=mk, ms=6, lw=1.5, label=lab)
        if heated:
            a2.plot(T, [r.metrics["E_net_incl_preheat_Wh"] for r in g], color=col, marker=mk, ms=6,
                    lw=1.2, ls="--", mfc="white", label="Heated, net of heater energy")
    cut = res[0].metrics["main_cutoff_V"]
    a1.set_xlabel("Chamber temperature [°C]")
    a2.set_xlabel("Chamber temperature [°C]")
    a1.set_ylabel(f"Capacity to {cut:.2f} V [mAh]")
    a2.set_ylabel(f"Energy to {cut:.2f} V [Wh]")
    a1.set_title("Capacity", loc="left")
    a2.set_title("Energy", loc="left")
    a1.set_ylim(bottom=0)
    a2.set_ylim(bottom=min(0, a2.get_ylim()[0]))
    a2.axhline(0, color=AXIS, lw=0.8)
    a2.legend(loc="lower right")
    return fig


@_styled
def fig_energy_balance(balance, fig=None):
    """Grouped bars per chamber temperature: energy gained by heating vs heater energy."""
    fig = fig or _fig(6.5, 3.6)
    if balance is None or balance.empty or "dE_from_heating_Wh" not in balance:
        return _empty(fig, "Need heated tests paired with unheated tests at the same chamber temperature")
    b = balance.dropna(subset=["dE_from_heating_Wh"]).sort_values("chamber_C").reset_index(drop=True)
    ax = fig.add_subplot(111)
    x = np.arange(len(b))
    w = 0.36
    cost = b["E_heater_discharge_Wh"].fillna(0) + b["E_heater_preheat_Wh"].fillna(0)
    ax.bar(x - w / 2 - 0.01, b["dE_from_heating_Wh"], w, color=C_BLUE, label="Extra energy delivered thanks to heating")
    ax.bar(x + w / 2 + 0.01, cost, w, color=C_ORANGE, label="Heater energy used (preheat + discharge)")
    ax.axhline(0, color=AXIS, lw=0.8)
    for i, row in b.iterrows():
        top = max(row["dE_from_heating_Wh"], cost.iloc[i], 0)
        ax.annotate(f"net {row['net_gain_Wh']:+.2f} Wh", (x[i], top), textcoords="offset points",
                    xytext=(0, 4), ha="center", fontsize=8, color=INK)
    labels = []
    for _, row in b.iterrows():
        sp = row.get("heater_setpoint_C")
        labels.append(f"{row['chamber_C']:+.0f} °C" + (f"\nset {float(sp):+.0f} °C" if sp not in (None, "") and str(sp) != "nan" else ""))
    ax.set_xticks(x, labels)
    ax.set_xlabel("Chamber temperature")
    ax.set_ylabel("Energy [Wh]")
    ax.set_title("Energy balance of battery heating", loc="left")
    ax.margins(y=0.15)
    if len(b) < 3:
        ax.set_xlim(-1.2, len(b) + 0.2)
    ax.legend(loc="upper center", bbox_to_anchor=(0.5, -0.25), ncols=2)
    ax.grid(axis="x", visible=False)
    return fig


@_styled
def fig_resistance(results, fig=None):
    """~1 s DC resistance at discharge start vs cell temperature at start."""
    fig = fig or _fig(4.5, 3.4)
    res = [r for r in results if math.isfinite(r.metrics.get("R_dc_mOhm", math.nan))]
    if not res:
        return _empty(fig, "No OCV-before-load data (start logging before the load connects)")
    ax = fig.add_subplot(111)
    for heated, col, mk, lab in ((False, C_BLUE, "o", "Unheated"), (True, C_ORANGE, "s", "Heated")):
        g = [r for r in res if r.session.heated == heated]
        if not g:
            continue
        T = [r.metrics["T_cell_start_C"] if math.isfinite(r.metrics["T_cell_start_C"]) else r.session.chamber_C for r in g]
        ax.plot(T, [r.metrics["R_dc_mOhm"] for r in g], ls="none", marker=mk, ms=7, color=col, label=lab)
    ax.set_xlabel("Cell temperature at discharge start [°C]")
    ax.set_ylabel("DC resistance (~1 s) [mΩ]")
    ax.set_title("Cell resistance vs temperature", loc="left")
    if len(ax.lines) > 1:
        ax.legend()
    return fig


FIGURES = {
    "Discharge curves - V vs capacity": lambda rs, bal, fig=None: fig_discharge(rs, "Q", fig),
    "Discharge curves - V vs energy": lambda rs, bal, fig=None: fig_discharge(rs, "E", fig),
    "Time history (first selected test)": lambda rs, bal, fig=None: fig_timeseries(rs[0], fig) if rs else None,
    "Capacity & energy vs temperature": lambda rs, bal, fig=None: fig_vs_temperature(rs, fig),
    "Energy balance of heating": lambda rs, bal, fig=None: fig_energy_balance(bal, fig),
    "DC resistance vs temperature": lambda rs, bal, fig=None: fig_resistance(rs, fig),
}


def save_figure(fig: Figure, base: Path, formats=("png", "pdf", "svg")) -> list[Path]:
    base = Path(base)
    base.parent.mkdir(parents=True, exist_ok=True)
    out = []
    with mpl.rc_context(STYLE):
        for ext in formats:
            p = base.with_suffix("." + ext)
            fig.savefig(p, dpi=300, facecolor="white")
            out.append(p)
    return out
