"""Start HAPS Battery Lab:  python run_batlab.py
Headless self-test (simulated heated + unheated run, evaluation, full export):
    python run_batlab.py --selftest <output folder>
"""
import sys


def selftest(out_dir):
    import time
    from pathlib import Path
    from batlab import analysis, plots
    from batlab.protocol import parse_new_line
    from batlab.serial_io import SimRig
    from batlab.storage import SessionWriter
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    results = []
    for heated in (False, True):
        rig = SimRig(ambient_C=-20.0, speed=1.0)
        rig.heater_enabled = heated
        sw = SessionWriter(out, {"name": f"selftest_{'heated' if heated else 'cold'}", "cell_id": "sim",
                                 "chamber_C": "-20", "heated": heated,
                                 "heater_setpoint_C": "20" if heated else ""})
        t0 = sw.start
        for _ in range(6 * 3600):
            rig._step(1.0)
            rig.t += 1.0
            for kind, line in (("bat", rig.bat_line()), ("htr", rig.htr_line() if heated else None)):
                if line:
                    k, d = parse_new_line(line)
                    d["t_host"] = t0 + rig.t
                    sw.add(k, d)
            if rig.cut and rig.t > 600 and rig.Q_bat_mAh > 0:
                break
        sw.close()
        results.append(analysis.evaluate(analysis.load_session(sw.path), [3.0, 3.3]))
    bal = analysis.energy_balance(results)
    analysis.summary_table(results).to_csv(out / "summary.csv", index=False)
    bal.to_csv(out / "energy_balance.csv", index=False)
    for i, (name, f) in enumerate(plots.FIGURES.items()):
        plots.save_figure(f(results, bal, None), out / f"fig{i}")
    analysis.resampled_timeseries(results[1].session, 10).to_csv(out / "ts.csv", index=False)
    for r in results:
        print(r.session.label, round(r.metrics["Q_main_mAh"], 1), "mAh", round(r.metrics["E_main_Wh"], 3), "Wh")
    print("net gain Wh:", float(bal["net_gain_Wh"].iloc[0]))
    print("SELFTEST OK", time.strftime("%H:%M:%S"))


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "--selftest":
        selftest(sys.argv[2])
    else:
        from batlab.gui import main
        main()
