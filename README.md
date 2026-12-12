# Trainer Bridge

Reads **power, cadence and speed** off the Rouvy screen on a Windows PC and
broadcasts them as standard Bluetooth sensors that a Garmin Edge (or any
head unit) can pair with.

**Why:** if your trainer is connected to Rouvy (wired or wireless), pairing
your head unit to the trainer as well can cause power/speed dropouts, two
devices fighting over resistance, and a speed that doesn't match Rouvy's
virtual speed. With Trainer Bridge, the head unit pairs only to the bridge,
records Rouvy's own numbers, and never sees a controllable trainer.

> Not affiliated with or endorsed by ROUVY, Garmin, or Wahoo. All trademarks
> belong to their owners. The app only reads your own screen; it doesn't
> modify Rouvy or your trainer. Use at your own risk.

---

## Contents
1. [What you need](#what-you-need)
2. [Install](#install)
3. [Step 1: Test pairing with fake data](#step-1-test-pairing-with-fake-data)
4. [Step 2: Mark the numbers on screen (calibrate)](#step-2-mark-the-numbers-on-screen-calibrate)
5. [Step 3: Check the readings](#step-3-check-the-readings)
6. [Step 4: Ride](#step-4-ride)
7. [Speed units (mph / km/h)](#speed-units-mph--kmh)
8. [Settings](#settings)
9. [Troubleshooting](#troubleshooting)
10. [How it works](#how-it-works)

---

## What you need
- **Windows 10 (version 1803 or later) or Windows 11**, running Rouvy
- **Bluetooth that can act as a sensor** ("peripheral role"). Most built-in
  Intel and Realtek Bluetooth from the last several years can. The app checks
  on startup and tells you if yours can't; a USB Bluetooth 5.x adapter fixes it.
- **Python 3.12** from [python.org](https://www.python.org/downloads/).
  During install, tick **"Add python.exe to PATH"**.
- **A head unit** that pairs with Bluetooth power and speed sensors
  (tested target: Garmin Edge 1050 / 1060)

## Install
1. On the GitHub page, click **Code → Download ZIP**, and unzip it somewhere
   permanent, e.g. `C:\TrainerBridge`. (Or `git clone` it.)
2. Double-click **`setup.bat`**. It creates a private Python environment in
   the folder and installs what the app needs. Takes about a minute.

You only do this once. To update later, download the new ZIP over the old
folder (your `config.json` is kept) and run `setup.bat` again.

## Step 1: Test pairing with fake data
Do this first, without Rouvy, to confirm your PC's Bluetooth and your head
unit get along.

1. Double-click **`simulate.bat`**. It broadcasts made-up numbers:
   about 200 W, 90 rpm, 20 mph.
2. On the Edge, **remove your trainer** from the sensor list
   (Menu → Sensors → the trainer → Remove). Otherwise the Edge keeps
   connecting to the trainer directly.
3. On the Edge: **Menu → Sensors → Add Sensor → Search All.**
   Two sensors appear, named after your PC's Bluetooth name:
   - a **Power** sensor → add it
   - a **Speed** sensor → add it
4. Open the Speed sensor's settings and set **Wheel Size → Manual → 2096 mm**.
   (The bridge does its speed math with 2096 mm; if the Edge uses a
   different size, your speed will be off by the same ratio.)
5. Start an indoor ride on the Edge. Power should swing between about
   160 and 240 W, cadence about 85–95 rpm, speed 20 mph.

The window shows `Power: connected | Speed: connected` once the Edge is
paired. Close the window to stop.

## Step 2: Mark the numbers on screen (calibrate)
The app needs to know where on the screen Rouvy shows each number.

1. Start a ride in Rouvy so the dashboard numbers are showing. Run Rouvy
   full screen or maximized, the way you normally ride.
2. Double-click **`calibrate.bat`**. You have **5 seconds** to switch to Rouvy.
3. The screen freezes on a screenshot. Drag a box around each number, in
   this order: **POWER → CADENCE → SPEED**. The banner at the top tells
   you which one is next.
4. Press **Enter** to save. **Backspace** redoes the last box,
   **Esc** cancels.

The app immediately reads each box once and prints what it got. If all
three match the screen, you're done.

### Where to draw the boxes
![Where to draw the boxes](docs/calibration-example.png)

- **Power:** the big number. Start just right of the lightning bolt and stop
  before **AVG**. Leave room on the left for 3–4 digits (e.g. `1000 W`); the
  `W` inside the box is fine.
- **Speed:** start just right of the speedometer icon and stop before the
  heart icon. Leave room for `25.0`. Don't include the `MI/H` label below.
- **Cadence:** start just right of the cadence icon. Leave room for `110`.
  Don't include the `RPM` label below.

**The one rule: no icons inside a box.** In testing, a speed box that
included the speedometer icon read `13.6` as `713.8`. Extra empty space
around the number is fine.

Your boxes are saved in `config.json`. Re-run calibrate if you change screen
resolution, display scaling, which monitor Rouvy is on, or if a Rouvy update
moves the dashboard.

## Step 3: Check the readings
1. Start riding in Rouvy.
2. Double-click **`test-ocr.bat`**. For 30 seconds it prints what it reads,
   twice a second, without using Bluetooth:
   ```
   power=245.0  cadence=88.0  speed=21.4    [raw: power='245W'  cadence='88'  speed='21.4']  31 ms
   ```
3. Compare against Rouvy. If one is wrong, re-run calibrate with a better
   box for that number.

It also saves what it sees to the `debug` folder: `*_raw.png` is the screen
crop, `*_ocr.png` is the cleaned-up image the text reader gets.

## Step 4: Ride
1. Double-click **`run.bat`**.
2. Turn on the Edge and start an indoor ride. It connects to the bridge
   automatically, the same as any saved sensor.
3. Ride in Rouvy as usual.

The window shows a live status line:
```
P  245 W | C  88 rpm | S  21.4 mph | Power: connected | Speed: connected | OCR  31 ms
```

**Keep Rouvy visible.** The app reads pixels, so another window on top of
Rouvy, a minimized Rouvy, a screensaver or a locked screen means no
readings. After 3 seconds without a good reading it sends zeros, so the Edge
shows 0 instead of a frozen number.

**Avoid double uploads:** if both Rouvy and the Edge upload to Strava or
Garmin Connect, you'll get the ride twice. Pick one to keep.

## Speed units (mph / km/h)
**mph is the default.** If Rouvy shows **km/h**, tell the app once:

- Run calibrate with the option: open a Command Prompt in the folder and run
  `calibrate.bat --units kmh` (this saves it), **or**
- Edit `config.json` and set `"speed_units": "kmh"`.

To switch back, use `--units mph` or set `"speed_units": "mph"`. The Edge
displays speed in whatever units the Edge itself is set to; this setting only
tells the bridge how to read Rouvy's number.

## Settings
`config.json` is created on first run. Close the app before editing it.

| Setting | Default | What it does |
|---|---|---|
| `speed_units` | `"mph"` | Units Rouvy shows: `"mph"` or `"kmh"` |
| `mode` | `"cps_csc"` | Bluetooth sensors to show (see below) |
| `wheel_circumference_mm` | `2096` | Must match the speed sensor's wheel size on the Edge |
| `ocr_hz` | `4` | Screen reads per second |
| `notify_hz` | `2` | Bluetooth updates per second |
| `stale_seconds` | `3.0` | Send zeros after this long without a good reading |
| `regions` | set by calibrate | Screen boxes for each number |
| `monitor` | `1` | Which display Rouvy is on (1 = primary) |

**Modes** (also available as `run.bat --mode ...`):
- `cps_csc` (default): a **Power** sensor (power + cadence) and a **Speed**
  sensor.
- `cps_only`: just the Power sensor (no speed).
- `ftms`: one **smart trainer** sensor with power, cadence and speed
  together. Use this if your head unit won't take speed from a separate
  sensor indoors. Pair it on the Edge as a trainer. Any resistance commands
  the Edge sends are acknowledged and ignored, so it can't affect Rouvy.

**Rouvy on a second monitor:** run `calibrate.bat --monitor 2`.

## Troubleshooting

**"This Bluetooth adapter can't act as a sensor"**
Your Bluetooth hardware doesn't support the peripheral role. Use a USB
Bluetooth 5.x adapter that lists peripheral/advertising support, and disable
the built-in one in Device Manager if Windows keeps using it.

**The Edge doesn't find the sensors**
- Make sure `simulate.bat` or `run.bat` is running and shows no error.
- Turn Bluetooth off and on in Windows settings, then restart the app.
- On the Edge, use **Search All**, not a specific sensor type.
- Keep the Edge within a few metres of the PC.

**The Edge finds them but the numbers don't move**
The Edge may still be connected to the trainer directly. Remove the trainer
from the Edge's sensors.

**Speed is wrong by a steady percentage**
The Edge's wheel size for the speed sensor isn't 2096 mm. Set it to
**Manual, 2096**.

**A reading is wrong, jumps around, or shows 0**
Run `test-ocr.bat` and look at the `debug\*_raw.png` crops. Usually the box
includes an icon or label, or Rouvy's layout changed. Re-run calibrate.
Single-frame glitches (like a sudden 2,000 W) are filtered out automatically.

**Calibration boxes don't line up with the numbers**
Usually caused by display scaling (125% / 150%). The app handles this, but
if you changed scaling or resolution since calibrating, run calibrate again.

**"Windows OCR is not available"**
Install the English language pack: Settings → Time & language → Language &
region → Add a language → English (United States), with "Optical character
recognition" included.

**Power on the Edge looks smoother than usual**
The bridge sends whatever number Rouvy displays. If Rouvy averages its
displayed power, the Edge records that average.

## How it works
1. Captures the screen boxes you marked, about 4 times a second.
2. Cleans each crop (enlarges it, boosts contrast, makes it black text on
   white) and reads it with Windows' built-in text recognition.
3. Throws out impossible values and single-frame jumps.
4. Advertises standard Bluetooth LE sensors from your PC:
   - **Cycling Power Service** (0x1818): power + cadence
   - **Cycling Speed and Cadence** (0x1816): speed, sent as wheel turns on a
     2096 mm wheel
   - or, in `ftms` mode, **Fitness Machine Service** (0x1826) with all three

## License
GPL-3.0. See [LICENSE](LICENSE).
