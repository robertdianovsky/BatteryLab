# BatteryLab - HAPS Battery Lab

A PC app that logs, displays, stores and evaluates the 18650 battery heating experiment
(battery discharge logger + relay-thermostat heater, two Arduinos with INA219).

## Getting the app running

### Download (no install)
Get the latest build from the repository's **Releases** page:
`BatteryLab-windows.exe`, `BatteryLab-mac-apple-silicon.zip` or `BatteryLab-mac-intel.zip`.
On a Mac, unzip the file and drag the app to Applications. The app isn't signed, so on the first
start right-click it, choose **Open**, then **Open** again.
Builds are also made on every push to `main`, under **Actions** → latest run → *Artifacts*.

### Windows
* **Run from source:** double-click `run_windows.bat`. The first start installs packages into `.venv`.
  You need Python 3.10+ from python.org.
* **Build a standalone .exe:** double-click `build_windows.bat`. It takes about 3–5 min, and the
  result is `dist\HAPSBatteryLab.exe` (single file, ~130 MB). The PC it runs on doesn't need Python.
  Start-up takes a few seconds while it unpacks.

### macOS (Apple Silicon or Intel)
1. Install Python 3.12 from https://www.python.org/downloads/macos/ (the standard installer).
2. Unzip this folder and double-click `run_mac.command`. The first start installs packages (~2 min).
   If macOS says it "cannot be opened because it is from an unidentified developer", right-click it,
   choose **Open**, then **Open** again.
3. Optional: double-click `build_mac.command` to build `dist/HAPS Battery Lab.app` and drag it to
   Applications. The app isn't signed, so the first start also needs right-click, then **Open**.
* On a Mac the Arduino appears as `/dev/cu.usbmodem…` (original Uno/Nano Every) or
  `/dev/cu.usbserial…` / `/dev/cu.wchusbserial…` (CH340 clones). If a clone board doesn't show up
  at all, install the WCH CH34x driver.

### Building new versions
`.github/workflows/build.yml` builds the Windows .exe and both Mac apps on GitHub's machines whenever
the app code on `main` changes. Publishing a new Release on GitHub (e.g. `v1.1`) builds the files and attaches them to it.

### Try it without hardware
Pick `SIMULATOR: battery` / `SIMULATOR: heater` as the ports. The simulator models the cell, box and
thermostat only roughly. It exists to test the software and says nothing about real cells.
`python run_batlab.py --selftest <folder>` runs a headless check of the whole analysis and export chain.

## Firmware

| Sketch | Role | Baud | Notes |
|---|---|---|---|
| `firmware/BatteryLogger` | discharge logger (replaces Tester.ino) | 115200 | one `$BAT,...` line per sample with Arduino timestamps |
| `firmware/Vyhrevanie_v2` | heater thermostat (her Vyhrevanie.ok.ino + 2 fixes) | 9600 | same output as her original |
| `firmware/original/Tester`, `firmware/original/Vyhrevanie_ok` | her original sketches (backup) | 9600 | still read by the app; `Vyhrevanie.ok.ino` was renamed to `Vyhrevanie_ok.ino` because the Arduino IDE needs the folder name to match the sketch name |
| `firmware/optional/HeaterController_PCsetpoint` | heater, setpoint and hysteresis set from the app | 115200 | only if you want setpoint sweeps without reflashing |

* The app reads all of these, and the original Tester.ino / Vyhrevanie.ok.ino as well. It recognises
  battery and heater output by content, so the *Role* selector only matters as a fallback. **Set the
  baud rate to match the sketch.** The defaults are 115200 for the battery logger and 9600 for the heater.
* Changes in `Vyhrevanie_v2` compared with her original (each marked `v2` in the code):
  1. **Hysteresis (±0.5 K).** Her loop runs every ~200 ms with a hard 25.0 °C threshold, so sensor
     noise around 25 °C makes the relay click on and off several times a second.
  2. **Lower sensor limit changed from −40 °C to −80 °C.** With −40 °C, a cell cold-soaked below
     −40 °C counts as "sensor error" and the heater never switches on. A disconnected sensor still
     reads NAN, so the heater stays OFF in that case.
* With the KY-013's 10 kΩ resistor, the thermistor reaches the end of the ADC range at about −70 °C
  and then reads NAN, so the heater would stay off. For the −55/−70 °C heated runs, either keep the
  thermostat running during the cold soak (the cell then never gets that cold), or fit a ~100 kΩ
  series resistor and set `R_FIXED` to its measured value.
* `BatteryLogger` and `HeaterController_PCsetpoint` have **not been compiled yet**. Build them once in
  the Arduino IDE.

## Workflow

1. **LIVE tab:** connect both ports and fill in *Test setup*. **Chamber setpoint** and **Heated**
   are required for the evaluation, because tests are paired by them.
2. Press **START RECORDING** *before* you connect the load. The few seconds of open-circuit voltage
   are used for the DC-resistance estimate.
3. Use **Add marker** for events such as "chamber stable" or "door opened".
4. Recording auto-stops 10 min after the logger reports FINISHED, so the rest-voltage recovery is captured.
5. Every raw serial line is also written to `_raw/` from the moment a port connects, even when
   you're not recording. If someone forgets to press START, the data is still there.
6. **ANALYSIS tab:** select tests, set cutoff(s) and lead resistance, then click **Evaluate**. You can
   then switch between figures and use the export buttons. *Full report folder* writes all CSVs and
   all figures as PNG (300 dpi), PDF and SVG.

## Data layout

```
<data folder>/20261201_093000_<name>/
    meta.json  battery.csv  heater.csv  events.csv
<data folder>/_raw/<date>_<port>.log
```
CSV columns: `t_host` = PC unix time, `t_dev_ms` = Arduino millis(), plus the raw readings.
Use *Edit metadata…* if a test was labelled wrong.

## How the numbers are computed

* **Capacity and energy** are recomputed from raw V, I and t using trapezoidal integration over
  intervals where I > the threshold (default 20 mA). Integration stops at the first sample below the
  cutoff voltage, with linear interpolation for the crossing point. You can enter several cutoffs
  (`3.0, 3.3`); the lowest one is the "main" result. A cutoff below the hardware cutoff has no
  effect, because the data stops there.
* **Lead resistance:** `V_cell = V_measured + I·R_lead`. To measure R_lead, put a multimeter on the
  cell terminals while the load is on, compare it with the app's voltage, and divide the difference
  by the current.
* **Time base:** the Arduino clock (less jitter) is anchored to the PC time of the first sample.
  `clock_ppm_battery` reports how far millis() drifted from the PC clock over the test.
* **R_dc:** (OCV before load − first loaded V) / I − R_lead. This is a ~1 s resistance and still
  includes contact resistance.
* **Heater energy** uses left-rectangle integration (the relay state is held until the next sample).
  It is split into *preheat* (before discharge start) and *discharge*. `E_heater_discharge_fw_Wh` is
  the heater Arduino's own counter over the same window, kept as a cross-check. Her sketch integrates
  every ~200 ms, so it also catches relay switching between the 1 s printouts.
* **R_th_est:** (mean control temperature − ambient) / mean heater power during discharge. This is a
  rough enclosure figure because it ignores the cell's self-heating.
* **Energy balance:** each heated test is paired with an unheated test at the same chamber
  temperature (the same cell is preferred).
  `net_gain = (E_heated − E_unheated) − (E_heater_preheat + E_heater_discharge)`.
