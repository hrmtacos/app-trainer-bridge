# Trainer Bridge

**macOS only. Speed only.**

Reads **Rouvy's speed** off your Mac's screen and broadcasts it as a standard
**Bluetooth speed sensor** that a Garmin Edge (or another head unit) can pair
with. Power and cadence come from your trainer, paired to the Edge as a power
meter.

**Why:** paired as a power meter, a smart trainer like the Wahoo KICKR BIKE
gives the Edge power and cadence but **no speed**. Paired as a trainer, the
Edge gets the trainer's own speed estimate, which doesn't match Rouvy's
virtual speed, and the Edge can fight Rouvy for control of the trainer.
Trainer Bridge gives the Edge Rouvy's exact speed, so its distance matches
Rouvy's.

> Not affiliated with or endorsed by ROUVY, Garmin, or Wahoo. All trademarks
> belong to their owners. The app only reads your own screen; it doesn't
> modify Rouvy or your trainer. Use at your own risk.

**Looking for the older full version** (power, cadence, heart rate, Windows,
ANT+)? It's on the [`v1-full` branch](https://github.com/hrmtacos/app-trainer-bridge/tree/v1-full).

## Quick start
```bash
bash mac-setup.command        # once; needs Python 3.10+ from python.org
bash mac-simulate.command     # pairing test: broadcasts a fake 20 mph
bash mac-check.command        # finds Rouvy's speed on screen and prints readings
bash mac-run.command          # ride
```

## Contents
1. [What you need](#what-you-need)
2. [Install](#install)
3. [Step 1: Pairing test](#step-1-pairing-test)
4. [Step 2: Check the speed reading](#step-2-check-the-speed-reading)
5. [Step 3: Ride](#step-3-ride)
6. [Commands](#commands)
7. [Rouvy on a TV or second screen](#rouvy-on-a-tv-or-second-screen)
8. [Speed units (mph / km/h)](#speed-units-mph--kmh)
9. [Ride logs](#ride-logs)
10. [Settings](#settings)
11. [Troubleshooting](#troubleshooting)
12. [Uninstall](#uninstall)
13. [How it works](#how-it-works)

## What you need
- A Mac running Rouvy (Apple Silicon or Intel, macOS 12 or newer)
- Python 3.10 or newer from [python.org](https://www.python.org/downloads/macos/)
  (Apple's built-in Python is too old)
- A head unit that pairs with Bluetooth speed sensors (tested: Garmin Edge 1060)

## Install
1. Download this repository (green **Code** button → **Download ZIP**) and unzip it.
2. Open **Terminal**, type `cd ` (with a space), drag the unzipped folder into
   the Terminal window, and press Return.
3. Run `bash mac-setup.command`. It creates a private Python environment in
   the folder (`.venv-mac`) and installs what the app needs.
4. Give Terminal two permissions in **System Settings → Privacy & Security**:
   - **Screen & System Audio Recording:** turn on **Terminal**. If Terminal
     isn't listed, click **+**, go to **Applications → Utilities**, and add it.
   - **Bluetooth:** turn on **Terminal** (macOS asks the first time you run
     the app).

   Then **quit Terminal completely (Cmd+Q) and reopen it**. Permission
   changes only apply to a freshly started Terminal.

Run every command from inside the app folder.

## Step 1: Pairing test
1. Run `bash mac-simulate.command`. It broadcasts a steady ~20 mph.
2. On the Edge: **Menu → Sensors → Add Sensor → Search All**, and add
   **TrainerBridge**. It shows as a **speed sensor**.
3. Start an indoor ride on the Edge. Speed should show about 20 mph.

The status line says `Edge connected` once the Edge is receiving. Press
**Ctrl+C** to stop.

If the speed is off by a steady percentage, open the sensor's settings on the
Edge and set **Wheel Size → Manual → 2096 mm**. The app does its math with
2096 mm.

## Step 2: Check the speed reading
1. Start a Rouvy ride so the dashboard (speed, power, cadence) is showing.
2. Run `bash mac-check.command` and switch to Rouvy within 5 seconds.

It runs a quick text-recognition self-test, finds the speed on screen, saves
its position, and prints readings for 20 seconds. Compare them with Rouvy:

```
  speed: found above its 'MI/H' label
  speed box: left 112, top 1630, 96 x 46 (saved)
  units: mph (auto) (label read as 'MI/H')

Reading for 20 s (compare with Rouvy):
  23.8 mph       (read as '23.8', image: clean, 48 ms)
```

Images of what it captured are saved in the `debug` folder.

You don't have to run this before every ride: `mac-run.command` finds the
speed by itself. It's for checking that everything works, and for
troubleshooting.

## Step 3: Ride
1. **On the Edge, pair your trainer as a power meter, not as a trainer:**
   Sensors → Add Sensor → **Power** (ANT+ worked best on the KICKR BIKE).
   If the trainer is also paired as an **Indoor Trainer**, remove it, so the
   Edge doesn't try to control it or take speed from it.
2. Start the Rouvy ride.
3. Run `bash mac-run.command`. It keeps the Mac and display awake until you
   stop it.
4. Start recording on the Edge.

Within a few seconds, the app finds Rouvy's speed and the Edge shows it.
Press **Ctrl+C** after the ride.

```
Speed  23.8 mph (auto) | read in  48 ms | Edge connected
```

If Rouvy's layout changes mid-ride (you resize the window or change its
interface size), the app notices after 10 seconds without a reading and
finds the speed again.

## Commands
| Command | What it does |
|---|---|
| `bash mac-setup.command` | Install (once, and after Python upgrades) |
| `bash mac-simulate.command` | Broadcast a fake 20 mph to test pairing (`--mph 25` for another speed) |
| `bash mac-check.command` | Find the speed on screen and print readings (`--seconds 60` to read longer) |
| `bash mac-run.command` | Ride: read Rouvy's speed and broadcast it |
| `bash mac-monitors.command` | List screens and their numbers |
| `bash mac-uninstall.command` | Remove what setup installed |

`mac-run.command` and `mac-check.command` also take `--monitor N` and
`--units auto|mph|kmh`. Both are saved, so you only need them once.

## Rouvy on a TV or second screen
List your screens with `bash mac-monitors.command`, then add `--monitor N`
once, e.g. `bash mac-run.command --monitor 2`. Switching screens clears the
saved speed position, and the app finds it again on the new screen.

## Speed units (mph / km/h)
By default the app reads the `MI/H` or `KM/H` label under Rouvy's speed and
follows it, even if you switch units mid-ride. To fix the units instead:
`bash mac-run.command --units kmh` (or `mph`, or `auto` to go back).

## Ride logs
Each ride writes `logs/ride_<date>_<time>.csv` with 4 rows a second: the
time (UTC), what the app read, the value it accepted, the speed it sent, and
a note for anything unusual (a rejected reading, a reading it couldn't
parse, the speed found again). Images of rejected or unreadable readings go
in a `_snapshots` folder next to it (up to 100 per ride). Logs older than 30
days are deleted automatically.

To compare a ride, send the log along with the Edge's FIT file and the
Rouvy ride from Strava.

## Settings
Saved in `config.json` in the app folder (created on first run).

| Setting | Default | Meaning |
|---|---|---|
| `monitor` | `1` | Screen Rouvy is on (1 = main display) |
| `speed_units` | `"auto"` | `"auto"`, `"mph"` or `"kmh"` |
| `wheel_circumference_mm` | `2096` | Must match the Edge's wheel size for the sensor |
| `read_hz` / `send_hz` | `4` / `4` | Screen reads and Bluetooth updates per second |
| `stale_seconds` | `3.0` | Send 0 after this long without a good reading |
| `redetect_seconds` | `10.0` | Look for the speed again after this long without a reading |
| `max_mph` | `80` | Readings above this are rejected |
| `max_jump_mph` | `15` | A bigger change must repeat on the next read before it's accepted |
| `log_rides` / `log_keep_days` | `true` / `30` | Ride logs |
| `speed_box` / `units_box` | found automatically | Where the speed and its label are on screen |

## Troubleshooting

**The Edge doesn't find TrainerBridge**
- Make sure `mac-simulate.command` or `mac-run.command` is running and says
  it's broadcasting.
- Bluetooth permission: System Settings → Privacy & Security → Bluetooth →
  turn on Terminal, then quit and reopen Terminal.
- Look for it under **Search All** or **Speed** sensors, not Indoor Trainer.
  It doesn't show as a trainer or power meter.

**The Edge finds it but speed stays at 0**
- Check the status line: if it says `looking for Rouvy's speed`, the app
  hasn't found it yet. Make sure a Rouvy ride is showing and Rouvy is in front.
- Make sure the trainer isn't also paired as an **Indoor Trainer** on the
  Edge. The Edge then takes speed from the trainer instead.

**Speed is off by a constant percentage**
On the Edge, set the TrainerBridge sensor's wheel size to **Manual → 2096 mm**.

**`looking for Rouvy's speed` never goes away**
- Rouvy must be visible, in front, and on the screen set with `--monitor`.
- Run `bash mac-check.command` and look at the `debug` images: they show
  what the app saw.
- If the screenshots are blank or show only your wallpaper, Screen Recording
  permission isn't active: turn it on for Terminal, then quit (Cmd+Q) and
  reopen Terminal.

**Readings are wrong or flicker**
Run `bash mac-check.command` and compare its readings with Rouvy. Send the
output and the `debug` folder's images if they don't match.

**`mac-setup.command` says Python 3.10 or newer is needed**
Install the latest Python from
[python.org](https://www.python.org/downloads/macos/), then run
`bash mac-setup.command` again.

**Double-clicking a `.command` file does nothing or says it can't be opened**
macOS blocks scripts downloaded from the internet. Run them from Terminal
with `bash` instead, as shown above.

## Uninstall
Run `bash mac-uninstall.command`. It removes the app's Python environment
(`.venv-mac`) and the `debug` folder, and asks before deleting your settings
and ride logs. Then you can delete the folder. Python itself and the macOS
permissions stay; you can turn off Terminal's Screen Recording and Bluetooth
permissions in System Settings if you like.

## How it works
1. **Find the speed:** Apple's built-in text recognition (Vision) reads the
   lower-left part of the screen, where Rouvy's dashboard is. The speed is
   the number just above the `MI/H` or `KM/H` label (or, if the label can't
   be read, the number with one decimal). If it isn't in the lower left, the
   app reads the whole screen.
2. **Read it:** 4 times a second, the app captures just that number, cleans
   up the image (bigger, black on white) and reads it. Rouvy always shows one
   decimal, so a missed decimal point is put back (`238` → `23.8`).
   Impossible values are rejected, and a sudden big change must show up
   twice in a row before it's accepted.
3. **Broadcast it:** the Mac's Bluetooth advertises a standard Cycling Speed
   and Cadence sensor (0x1816) with wheel data, plus the control point the
   Edge requires before it connects. Speed is sent as wheel revolutions of a
   2096 mm wheel, 4 times a second.

## License
GPL-3.0. See [LICENSE](LICENSE).
