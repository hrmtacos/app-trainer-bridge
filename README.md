# Trainer Bridge

Reads power, cadence and speed off the Rouvy screen on a Windows PC and
broadcasts them as standard Bluetooth sensors that a Garmin Edge (or any
head unit) can pair with.

Why: if your trainer talks to Rouvy over a wired or app connection, pairing
the head unit to the trainer as well can cause dropouts, control conflicts,
and a speed that doesn't match Rouvy's. With this bridge the head unit pairs
only to the bridge, gets Rouvy's own numbers, and never sees a controllable
trainer.

> Not affiliated with or endorsed by ROUVY, Garmin, or Wahoo. All trademarks
> belong to their owners. The app only reads your own screen; it doesn't
> modify Rouvy or your trainer. Use at your own risk.

## How it works
1. Captures the screen areas you mark, about 4 times a second.
2. Reads the numbers with Windows' built-in OCR, throwing out obvious misreads.
3. Advertises Bluetooth LE sensors:
   - **Cycling Power** (0x1818): power + cadence
   - **Cycling Speed & Cadence** (0x1816): speed
   - or, with `--mode ftms`, one **FTMS** smart trainer (0x1826) carrying all
     three. Resistance commands are acknowledged and ignored.

## Requirements
- Windows 10 (1803+) or 11
- Bluetooth adapter that supports the peripheral role (the app checks)
- Python 3.12 from python.org (tick "Add python.exe to PATH")
- English OCR language (installed by default on English Windows)

## Setup
1. Download or clone this repo, e.g. to `C:\TrainerBridge`.
2. Double-click `setup.bat`.

## Use
1. **Pairing test:** run `simulate.bat` (fake data, about 200 W, 90 rpm,
   20 mph). On the Edge, remove the trainer from Sensors, then
   Sensors > Add Sensor > Search All and add the **Power** and **Speed**
   sensors (listed under your PC's Bluetooth name). Set the speed sensor's
   wheel size to **Manual, 2096 mm**.
2. **Calibrate:** start a Rouvy ride, run `calibrate.bat`, switch to Rouvy
   within 5 seconds, and drag a tight box around POWER, CADENCE, then SPEED.
   Enter saves.
3. **Check:** run `test-ocr.bat` during a ride. It prints readings and saves
   crops to `debug\`.
4. **Ride:** run `run.bat`, then start your Rouvy ride.

## Settings (`config.json`, created on first run)
| Key | Default | Meaning |
|---|---|---|
| `speed_units` | `mph` | Units Rouvy shows: `mph` or `kmh` |
| `mode` | `cps_csc` | `cps_csc`, `cps_only`, or `ftms` |
| `wheel_circumference_mm` | `2096` | Must match the wheel size set on the head unit |
| `ocr_hz` | `4` | Screen reads per second |
| `notify_hz` | `2` | Bluetooth updates per second |
| `stale_seconds` | `3.0` | Send zeros after this long without a good read |

## Notes
- Rouvy must stay visible. A covering window, minimized Rouvy, or locked
  screen means no readings.
- The power value is whatever Rouvy displays. If Rouvy smooths it, the head
  unit records the smoothed value.

## License
GPL-3.0. See [LICENSE](LICENSE).
