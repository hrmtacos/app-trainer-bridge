# Trainer Bridge

**Runs on Windows and macOS.**

Reads **power, cadence and speed** (and optionally heart rate) off the
Rouvy screen and broadcasts them as standard sensors that a Garmin Edge (or
any head unit) can pair with: over **Bluetooth** from a Mac or PC, or over
**ANT+** from a USB ANT+ stick.

**Why:** if your trainer is connected to Rouvy (wired or wireless), pairing
your head unit to the trainer as well can cause power/speed dropouts, two
devices fighting over resistance, and a speed that doesn't match Rouvy's
virtual speed. With Trainer Bridge, the head unit pairs only to the bridge,
records Rouvy's own numbers, and never sees a controllable trainer.

> Not affiliated with or endorsed by ROUVY, Garmin, or Wahoo. All trademarks
> belong to their owners. The app only reads your own screen; it doesn't
> modify Rouvy or your trainer. Use at your own risk.

## Which setup should I use?

| Rouvy runs on | Head unit | Use | Status |
|---|---|---|---|
| **Mac** | Garmin Edge | [Mac version](#mac-version) (Bluetooth) | ✅ Tested on Edge 1060: power, cadence, speed |
| **Windows** | Garmin Edge | [ANT+ USB stick](#ant-output-usb-stick) | Built; Edge test pending |
| **Windows** | Garmin Edge | Windows Bluetooth | ❌ Edge doesn't list Windows sensors ([why](#windows-bluetooth-and-garmin-edge)) |
| **Windows** | Garmin Edge, no ANT+ stick | Windows reads, Mac broadcasts ([relay](#relay-mode-rouvy-on-windows-bluetooth-from-a-mac)) | Should work: Mac side tested, full relay not yet |
| Windows | Other head units | Windows Bluetooth | Untested; may work |

### Quick start
**Mac** (details in [Mac version](#mac-version)):
```bash
bash mac-setup.command        # once; needs Python 3.10+ from python.org
bash mac-simulate.command     # pairing test with fake data
bash mac-run.command          # ride: finds Rouvy's numbers automatically
```

**Windows** (details in [Install](#install)): run `setup.bat` once, then
`simulate.bat` to test pairing and `run.bat` to ride. With an ANT+ stick:
`run.bat --output ant`.

---

## Contents
1. [What you need](#what-you-need)
2. [Commands at a glance](#commands-at-a-glance)
3. [Install](#install)
4. [Step 1: Test pairing with fake data](#step-1-test-pairing-with-fake-data)
5. [Step 2: Finding the numbers (automatic)](#step-2-finding-the-numbers-automatic)
6. [Step 3: Check the readings](#step-3-check-the-readings)
7. [Step 4: Ride](#step-4-ride)
8. [Speed units (mph / km/h)](#speed-units-mph--kmh)
9. [Heart rate](#heart-rate)
10. [ANT+ output (USB stick)](#ant-output-usb-stick)
11. [Mac version](#mac-version)
12. [Ride logs](#ride-logs)
13. [Settings](#settings)
14. [Troubleshooting](#troubleshooting)
15. [macOS troubleshooting](#macos-troubleshooting)
16. [How it works](#how-it-works)

---

## What you need

**Both platforms**
- Rouvy, with your trainer connected to it as usual
- A head unit that pairs with Bluetooth or ANT+ power and speed sensors
  (tested: Garmin Edge 1060)

**Mac**
- macOS 11 or later (Apple Silicon or Intel)
- **Python 3.10 or newer from [python.org](https://www.python.org/downloads/macos/)**.
  macOS's built-in Python 3.9 can't show the calibration screen.

**Windows**
- Windows 10 (version 1803 or later) or Windows 11
- Python 3.12 or newer from [python.org](https://www.python.org/downloads/).
  During install, tick **"Add python.exe to PATH"**.
- **For Garmin Edge: a USB ANT+ stick** (Garmin, Wahoo, CYCPLUS and most
  others work). Garmin Edge units don't list Bluetooth sensors from Windows
  ([why](#windows-bluetooth-and-garmin-edge)); see
  [ANT+ output](#ant-output-usb-stick).
- For Bluetooth output to other head units: Bluetooth that can act as a
  sensor ("peripheral role"). The app checks and tells you if yours can't.

## Commands at a glance

| What | Mac (in Terminal) | Windows (double-click, or in a Command Prompt) |
|---|---|---|
| Set up (once) | `bash mac-setup.command` | `setup.bat` |
| Pairing test with fake data | `bash mac-simulate.command` | `simulate.bat` (ANT+: `simulate.bat --output ant`) |
| Ride | `bash mac-run.command` | `run.bat` (ANT+: `run.bat --output ant`) |
| Check the readings | `bash mac-test-ocr.command` | `test-ocr.bat` |
| Find the numbers again | `bash mac-autodetect.command` | `autodetect.bat` |
| Mark the numbers by hand | `bash mac-calibrate.command` | `calibrate.bat` |
| Check the ANT+ stick | | `ant-check.bat` |
| Uninstall | `bash mac-uninstall.command` | `uninstall.bat` |
| List screens (for a TV or second display) | `bash mac-monitors.command` | `monitors.bat` |

**Mac:** open **Terminal**, type `cd ` (with a space), drag the app folder
into the window, and press Return; then type the commands. Double-clicking
`.command` files is usually blocked by macOS for downloaded files.

**Windows:** double-click the `.bat` file. For options like `--output ant`,
open a Command Prompt in the folder (type `cmd` in File Explorer's address
bar and press Enter) and type the command.

## Install
1. On the GitHub page, click **Code → Download ZIP** and unzip it somewhere
   permanent (Mac: e.g. your Documents folder; Windows: e.g.
   `C:\TrainerBridge`). Or `git clone` it.
2. Run setup:
   - **Mac:** `bash mac-setup.command`
   - **Windows:** double-click **`setup.bat`**

   It creates a private Python environment inside the folder and installs
   what the app needs (about a minute). If you skip it, the other commands
   run it for you the first time.
3. **Mac only: permissions.** macOS asks the first time; if it doesn't, set
   them yourself:
   - **Bluetooth** for Terminal: click Allow (or System Settings → Privacy &
     Security → Bluetooth → turn on Terminal).
   - **Screen Recording** for Terminal: System Settings → Privacy & Security
     → Screen & System Audio Recording. If Terminal isn't listed, click
     **+**, go to **Applications → Utilities**, and add **Terminal**. Turn it
     on, then **quit Terminal completely (Cmd+Q) and reopen it**. Without
     this, the app only sees your wallpaper.
4. **Windows with an ANT+ stick:** install its driver once with Zadig; see
   [ANT+ output](#ant-output-usb-stick).

**Updating:** download the new ZIP and unzip it over the old folder. Your
settings (`config.json`) and setup are kept, and new libraries install
automatically the next time you run any command.

## Step 1: Test pairing with fake data
Do this first, without Rouvy, to confirm your computer and your head unit
get along.

1. Start the test:
   - **Mac:** `bash mac-simulate.command`
   - **Windows (ANT+ stick):** `simulate.bat --output ant`
   - **Windows (Bluetooth, non-Garmin head units):** `simulate.bat`

   It broadcasts made-up numbers: about 200 W, 90 rpm, 20 mph.
2. On the Edge, **remove your trainer** from the sensor list
   (Menu → Sensors → the trainer → Remove). Otherwise the Edge keeps
   connecting to the trainer directly.
3. On the Edge: **Menu → Sensors → Add Sensor → Search All**, and add:
   - **Mac:** **TrainerBridge**. It shows as a power meter, and carries
     power, cadence and speed in one sensor. Don't look for it as a smart
     trainer: the Edge doesn't list trainer (FTMS) sensors from a Mac, and
     you don't need one to get speed.
   - **Windows:** the **Power** sensor and the **Speed** sensor (ANT+: listed
     with sensor numbers; Bluetooth: named after your PC).
4. **Windows only:** open the Speed sensor's settings and set **Wheel Size →
   Manual → 2096 mm**. The app does its speed math with 2096 mm; a different
   size makes speed off by the same ratio.
5. Start an indoor ride on the Edge. Power should swing between about
   160 and 240 W, cadence about 85–95 rpm, speed about 20 mph.

The status line shows when the Edge is connected (Mac: `subs 1` or more;
Windows Bluetooth: `Power: connected`). Press **Ctrl+C** (or close the
window) to stop.

## Step 2: Finding the numbers (automatic)
**There's normally nothing to do.** When you start a ride command
(`bash mac-run.command` or `run.bat`) with a Rouvy ride on screen, the app
reads the lower-left part of the screen and finds the numbers itself:

- **Power:** the biggest number, the one followed by `W`
- **Speed:** the decimal number (confirmed by the `MI/H` or `KM/H` label)
- **Cadence:** the number above `RPM` (or the rightmost number in the speed row)

It works at any Rouvy interface size. If the numbers move mid-ride (you
resize Rouvy or change its interface size), the app notices after about 10
seconds of no readings and finds them again.

To re-detect on purpose, run `bash mac-autodetect.command` (Windows:
`autodetect.bat`), switch to Rouvy within 5 seconds, and it prints what it
found and reads each number once to confirm.

### Manual calibration (fallback)
If automatic detection can't find a number, mark the boxes by hand:

1. Start a ride in Rouvy so the dashboard numbers are showing.
2. Run `bash mac-calibrate.command` (Windows: `calibrate.bat`). You have
   **5 seconds** to switch to Rouvy.
3. The screen freezes on a screenshot. Drag a box around each number, in
   this order: **POWER → CADENCE → SPEED** (then **HEART RATE** if heart
   rate is turned on). The banner at the top tells you which is next.
4. Press **Enter** to save. **Backspace** redoes the last box,
   **Esc** cancels.

The app immediately reads each box once and prints what it got. Saved boxes
are used until you run autodetect again.

### Where to draw the boxes
![Where to draw the boxes](docs/calibration-example.png)

- **Power:** the big number. Start just right of the lightning bolt and
  include the **`W`**: the app reads the number directly in front of the W,
  so it ignores AVG even if the box reaches it. Rouvy's power display grows
  with the number of digits, so leave room on the left for `1000 W`.
- **Speed:** start just right of the speedometer icon and stop before the
  heart icon. Leave room for `25.0`. Don't include the `MI/H` label below.
- **Cadence:** start just right of the cadence icon. Leave room for `110`.
  Don't include the `RPM` label below.
- **Heart rate (only if turned on):** start just right of the heart icon.
  Leave room for `180`. Don't include the `BPM` label below.

**The one rule: no icons inside a box.** In testing, a speed box that
included the speedometer icon read `13.6` as `713.8`. Extra empty space
around the number is fine.

## Step 3: Check the readings
1. Start riding in Rouvy.
2. Run `bash mac-test-ocr.command` (Windows: `test-ocr.bat`), then **click
   Rouvy so it's in front**: the app reads what's on screen, so the Terminal
   or command window must not cover the numbers. For 30 seconds it prints
   what it reads, twice a second, without broadcasting anything:
   ```
   power=245.0  cadence=88.0  speed=21.4  units=mph (auto)    [raw: ...]  31 ms
   ```
   Add `--seconds 60` for more time.
3. Compare against Rouvy. If a number is wrong, run autodetect again, or
   calibrate by hand.

It also saves what it sees to the `debug` folder: `*_raw.png` is the screen
crop, `*_ocr.png` is the cleaned-up image the text reader gets.

## Step 4: Ride
1. Start a Rouvy ride.
2. Run the ride command, then click Rouvy so it's in front:
   - **Mac:** `bash mac-run.command` (also keeps the Mac awake while it runs)
   - **Windows (ANT+ stick):** `run.bat --output ant`, or set
     `"output": "ant"` in `config.json` once and just use `run.bat`
   - **Windows (Bluetooth):** `run.bat`
3. Turn on the Edge and start an indoor ride. It reconnects to the saved
   sensors automatically.
4. Ride in Rouvy as usual. Stop with **Ctrl+C** (or close the window).

The window shows a live status line, for example:
```
P  245 W | C  88 rpm | S  21.4 mph (auto) | subs 1 | OCR  60 ms
```

**Keep Rouvy visible.** The app reads pixels, so another window on top of
Rouvy, a minimized Rouvy, a screen saver or a locked screen means no
readings. After 3 seconds without a good reading it sends zeros, so the Edge
shows 0 instead of a frozen number.

**Avoid double uploads:** if both Rouvy and the Edge upload to Strava or
Garmin Connect, you'll get the ride twice. Pick one to keep.

## Speed units (mph / km/h)
**Automatic by default.** The app reads the label under the speed number
(`MI/H` or `KM/H`) when it starts and every 5 seconds after that, and
adjusts on its own. If you switch units in Rouvy mid-ride, the bridge
follows within about 5 seconds. Until it reads the label for the first
time, it assumes mph.

The status line shows `mph (auto)` or `km/h (auto)` so you can see what it
detected. The label box is worked out from your speed box (right below
it), so there's nothing extra to calibrate.

**To force one unit** (if auto ever guesses wrong):
- Mac: `bash mac-calibrate.command --units mph` (or `kmh`); Windows:
  `calibrate.bat --units mph` (or `kmh`). The choice is saved. Or
- set `"speed_units"` in `config.json` to `"mph"` or `"kmh"`.

Use `--units auto` or `"speed_units": "auto"` to go back to automatic.

The Edge shows speed in whatever units the Edge itself is set to; this
setting only tells the bridge how to read Rouvy's number.

## Heart rate
**Off by default.** Pair your heart-rate strap to the head unit directly:
that's better data, and on Garmin Edge units the Mac version can only send
one sensor anyway.

To turn it on, set `"broadcast_hr": true` in `config.json`. The app then
also reads Rouvy's heart-rate number and broadcasts a standard **Heart Rate**
sensor (Windows Bluetooth, ANT+, or the Mac with `--all`).

**When to use it, and when not to:**
- **Use it** if your strap only allows one Bluetooth connection and Rouvy
  is using it.
- **Pair the strap directly instead** if it does ANT+ or multiple Bluetooth
  connections (most Garmin, Wahoo and Polar straps do). The strap sends
  beat-to-beat (R-R) timing that the bridge can't send, which some Garmin features use (such as
  HRV logging). Screen reading also adds up to a second of delay.

If Rouvy shows no heart rate (`--` or blank), the bridge sends nothing, so
the Edge shows no heart rate rather than a wrong one.

Either way, the app **reads and logs** Rouvy's heart rate whenever it's on
screen (columns `heart_rate_raw` and `heart_rate_read` in the
[ride log](#ride-logs)), for troubleshooting. `heart_rate_sent` stays blank
unless broadcasting is turned on.

## ANT+ output (USB stick)
Every Garmin Edge accepts ANT+ power, speed and heart-rate sensors, and
ANT+ sensors simply broadcast, so there's nothing for the head unit to
reject. If your Edge doesn't find the Bluetooth sensors, use this.

### One-time setup
1. **Plug in the ANT+ stick.** Use a USB extension cable if you can, so the
   stick sits in the open within a few feet of the Edge.
2. **Install the WinUSB driver with Zadig** (Windows needs this so the app
   can talk to the stick):
   1. Download Zadig from [zadig.akeo.ie](https://zadig.akeo.ie/) and run it.
   2. Menu **Options → List All Devices**.
   3. In the dropdown, choose the ANT stick. It's usually called
      **"ANT USBStick2"**, **"ANT USB-m Stick"** or similar, with USB ID
      **0FCF 1008** or **0FCF 1009**.
   4. Make sure the target driver (right of the green arrow) is **WinUSB**.
   5. Click **Replace Driver** (or **Install Driver**) and wait for it to
      finish.
   6. Unplug the stick and plug it back in.
3. Run **`setup.bat`** again (adds the ANT+ libraries).
4. Run **`ant-check.bat`**. It should say `ANT+ stick ready: ...`.

> Zadig replaces the stick's driver. Apps that used the stick through
> Garmin's driver (for example Garmin Express) may stop seeing it. To undo:
> Device Manager → the stick → Uninstall device (tick "delete driver"),
> then replug.

### Use
- Test: `simulate.bat --output ant`
- Ride: `run.bat --output ant`
- To make ANT+ the default, set `"output": "ant"` in `config.json`.
  `"both"` sends ANT+ and Bluetooth at the same time.

On the Edge: remove the trainer from Sensors, then **Add Sensor → Search
All**. Add the **Power**, **Speed** and (if you want it) **Heart Rate**
sensors. Set the Speed sensor's wheel size to **Manual, 2096 mm**. The
sensor numbers stay the same between runs (saved in `config.json`), so
the Edge reconnects automatically next time.

## Mac version
On a Mac, the whole app runs on one machine: Rouvy, screen reading (Apple's
built-in Vision text recognition) and the Bluetooth sensor. **Confirmed
working on a Garmin Edge 1060:** power, cadence and speed. Setup and use are
covered in the steps above; this section has the Mac-specific details.

### Why one sensor
The Edge picks only one sensor per Bluetooth device when searching (with
power, speed and heart rate advertised together, it chose heart rate). So
by default the Mac sends a single **power meter that also carries cadence
and speed** (wheel data inside the power sensor, plus the control point the
Bluetooth spec requires for it). Pair your heart-rate strap to the Edge
directly.

Options for `mac-run.command` and `mac-simulate.command`:
- `--all`: separate power, speed and heart-rate sensors (for head units
  that handle multiple sensors per device)
- `--only power|speed|hr`: one sensor, for testing
- `--ftms`: one smart-trainer (Fitness Machine) sensor, plus heart rate
  unless `--no-hr`. **The Garmin Edge doesn't list it from a Mac:** it
  shows only the heart-rate sensor, or nothing with `--no-hr`. The Edge
  appears to need trainer details inside the Bluetooth advertisement, and
  macOS doesn't let apps add them. Use the default sensor instead. Kept for
  testing with other apps and head units.

### Relay mode (Rouvy on Windows, Bluetooth from a Mac)
If Rouvy stays on a Windows PC, a Mac nearby can do just the Bluetooth part:
1. On the Mac: `bash mac-relay.command`. It prints the Mac's IP address.
2. On Windows: `run.bat --output relay --relay-host 192.168.x.x`

Both must be on the same network (UDP port 47800). If no data arrives, see
[macOS troubleshooting](#macos-troubleshooting).

## Experimental: Wahoo Direct Connect
Wahoo trainers connected by Ethernet or Wi-Fi (Direct Connect) share their
power and cadence data over the network. Reading power and cadence straight
from the trainer would be exact, with no screen reading, leaving only
Rouvy's speed to read off the screen.

**Step one is a read-only test** to see whether the trainer accepts a second
connection while Rouvy is connected:

1. Start a Rouvy ride with the trainer on Direct Connect as usual.
2. Run `dircon-check.bat` (Mac: `bash mac-dircon-check.command`). It lists
   the Wahoo trainers it finds on your network. **With more than one, it asks
   which is yours** and remembers the choice. Other ways to choose:
   - `--name 50A4`: the trainer whose name contains `50A4` (the last
     characters shown in the Wahoo app or the list)
   - `--pick`: forget the saved choice and ask again
   - `--host 192.168.x.x`: connect by IP address if it isn't found
3. Pedal for 30 seconds and watch both the printed power/cadence **and
   Rouvy**: does Rouvy stay connected the whole time?

The test never writes anything to the trainer: it only subscribes to data.

## Ride logs
Every ride writes a log to the `logs` folder, for comparing against the
Rouvy and Garmin files afterwards and for tracking down bugs:

- **`ride_<date>_<time>.csv`**: four rows a second. For each number:
  `_raw` (what the screen reader saw), `_read` (what the app understood) and
  `_sent` (what went to the head unit). Times are UTC (`time_utc`, `unix`),
  so they line up with Garmin and Rouvy files. The `note` column records
  rejected misreads (`power held: lost digits? (2 after 142)`), unreadable
  frames, and layout re-detection.
- **`ride_<date>_<time>_snapshots/`**: the screen crop for each rejected or
  unreadable reading (up to 100 per ride), named by seconds into the ride.

Logs older than 30 days are deleted automatically. Turn logging off with
`"log_rides": false`, or change `"log_keep_days"`. When reporting a problem,
attach the CSV and the snapshots folder.

## Settings
`config.json` is created on first run. Close the app before editing it.

| Setting | Default | What it does |
|---|---|---|
| `speed_units` | `"auto"` | `"auto"` (read from screen), `"mph"`, or `"kmh"` |
| `broadcast_hr` | `false` | Also read and broadcast heart rate (see [Heart rate](#heart-rate)) |
| `auto_detect` | `true` | Find Rouvy's numbers again if they move mid-ride |
| `output` | `"ble"` | `"ble"` (Bluetooth), `"ant"` (USB ANT+ stick), `"both"`, or `"relay"` (to a Mac) |
| `relay_host` | `""` | The Mac's IP address for relay output |
| `mode` | `"cps_csc"` | Bluetooth sensors to show (see below) |
| `wheel_circumference_mm` | `2096` | Must match the speed sensor's wheel size on the Edge |
| `ocr_hz` | `4` | Screen reads per second |
| `notify_hz` | `4` | Bluetooth updates per second (ANT+ is always 4, Mac always 4) |
| `stale_seconds` | `3.0` | Send zeros after this long without a good reading |
| `log_rides` | `true` | Write a [ride log](#ride-logs) to `logs/` |
| `log_keep_days` | `30` | Delete ride logs older than this |
| `regions` | found automatically | Screen boxes for each number |
| `monitor` | `1` | Which display Rouvy is on (1 = primary) |

**Windows Bluetooth modes** (also available as `run.bat --mode ...`; the
Mac has its own options, see [Mac version](#mac-version)):
- `cps_csc` (default): a **Power** sensor (power + cadence) and a **Speed**
  sensor.
- `cps_only`: just the Power sensor (no speed).
- `ftms`: one **smart trainer** sensor with power, cadence and speed
  together. Use this if your head unit won't take speed from a separate
  sensor indoors. Pair it on the Edge as a trainer. Any resistance commands
  the Edge sends are acknowledged and ignored, so it can't affect Rouvy.

**Rouvy on a TV or second display:** list your screens with
`bash mac-monitors.command` (Windows: `monitors.bat`), then add
`--monitor N` to the ride command, e.g. `bash mac-run.command --monitor 2`
or `run.bat --monitor 2`. The choice is saved, so you only need it once;
switching screens clears the saved number positions and the app finds them
again on the new screen. `--monitor` also works with test-ocr, autodetect,
simulate and calibrate.

## Troubleshooting

**"This Bluetooth adapter can't act as a sensor"**
Your Bluetooth hardware doesn't support the peripheral role. Use a USB
Bluetooth 5.x adapter that lists peripheral/advertising support, and disable
the built-in one in Device Manager if Windows keeps using it.

**Advertising shows ABORTED**
Windows sometimes refuses to start a sensor at first, especially when
several start at once. The app starts them one at a time, retries up to
6 times each, and keeps retrying every 5 seconds in the background. If one
never reaches `STARTED`:
- Close other apps that use Bluetooth LE on the PC (phone-link apps, other
  trainer apps, Bluetooth utilities), then try again.
- Try fewer sensors: `simulate.bat --no-hr`, or `simulate.bat --mode ftms`
  (one combined sensor).
- Toggle Bluetooth off and on in Windows settings, or restart the PC.

**ANT+: "No ANT+ stick found" or "Windows isn't letting this app use it"**
The WinUSB driver isn't installed for the stick. Repeat the Zadig steps,
then unplug and replug the stick. Run `ant-check.bat` to confirm.

**ANT+: "another app is using it"**
Close Zwift, Garmin Express, TrainerRoad or anything else that uses ANT+,
then retry.

### Windows Bluetooth and Garmin Edge
**Garmin Edge doesn't find the Bluetooth sensors (known limitation)**
Tested on an Edge 1060 with an Intel adapter on Windows 11: Windows
advertises the sensors correctly (a phone running nRF Connect sees and
connects to them), but the Edge never lists them, even though it does list
the same sensor type advertised from a phone. Windows builds the
advertisement itself and doesn't let apps control its contents, so this
can't be fixed in the app. **With Garmin Edge units, use
[ANT+ output](#ant-output-usb-stick) or the
[Mac version](#mac-version).** Other head units may work over Bluetooth.

**Other head units don't find the Bluetooth sensors**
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

**Speed units detected wrong**
Look at `debug/units_raw.png` (made by `test-ocr.bat` or
`bash mac-test-ocr.command`). It should show the `MI/H` or `KM/H` label. If
it doesn't, force the units with `calibrate.bat --units mph` (Mac:
`bash mac-calibrate.command --units mph`), or `kmh`.

**No heart rate on the Edge**
Check that heart rate shows in Rouvy, that you drew a heart-rate box during
calibrate (the status line shows `HR --` if it can't read one), and that
the bridge's Heart Rate sensor is added on the Edge.

**A reading is wrong, jumps around, or shows 0**
Run `test-ocr.bat` (Mac: `bash mac-test-ocr.command`) and look at the
`debug/*_raw.png` crops. Usually the box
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

## macOS troubleshooting

**`mac-setup.command` says Python 3.10 or newer is needed**
macOS's built-in Python is 3.9, and its window toolkit can't show the
calibration screen. Install the latest Python from
[python.org](https://www.python.org/downloads/macos/), then run
`bash mac-setup.command` again. It finds the new Python and rebuilds its
environment automatically.

**Double-clicking a `.command` file does nothing or says it can't be opened**
macOS blocks scripts downloaded from the internet. Run them from Terminal
instead: `bash mac-run.command` (from inside the app folder). To get there,
type `cd ` (with a space) in Terminal, drag the folder in, and press Return.

**Terminal isn't in the Screen Recording list**
System Settings → Privacy & Security → Screen & System Audio Recording →
click **+**, go to **Applications → Utilities**, choose **Terminal**, and
turn it on. Then **quit Terminal completely (Cmd+Q) and reopen it**:
permission changes only apply to a freshly started Terminal.

**Readings are blank, or the app says boxes "captured a blank image"**
Screen Recording isn't active yet (see above), or Rouvy isn't visible.
Without the permission, macOS only shows the app your wallpaper.

**"Bluetooth permission denied"**
System Settings → Privacy & Security → Bluetooth → turn on **Terminal**,
then quit and reopen Terminal.

**The Edge finds only one sensor (often heart rate), or no power/speed**
The Edge uses only one sensor per Bluetooth device. The Mac version sends a
single **power meter that also carries cadence and speed**, which is what
you want. If you're running with `--all` or `--ftms`, drop it. Pair your
heart-rate strap to the Edge directly.

**The Edge doesn't show a smart trainer (FTMS) sensor**
Expected on a Mac: the Edge doesn't list the smart-trainer sensor that
`--ftms` sends, so you'll see only heart rate (or nothing with `--no-hr`).
Use the default instead. It's a **power sensor with cadence and speed
built in**, so the Edge gets speed without a trainer or a separate speed
sensor. Pair it as a power sensor, not as a trainer.

**The Edge sees the speed sensor but fails to connect**
Fixed in current versions (the speed sensor was missing a required control
point). Download the latest version.

**Every number reads "11", or errors mention `key does not exist`**
Fixed in current versions (an Apple text-recognition call). Update, then
run `bash mac-ocr-selftest.command`: it should print `read: '245'`.

**Power is way too high or too low (for example AVG power instead of live)**
Fixed in current versions: power is taken from the biggest number with a
`W` after it, and readings that lose digits are held back. If it still
happens, send the [ride log](#ride-logs) and its snapshots.

**The app can't find Rouvy's numbers**
Make sure a ride is in progress with the dashboard showing and Rouvy in
front. If it still fails, mark them by hand with
`bash mac-calibrate.command`.

**Numbers stop updating mid-ride**
Something covered Rouvy, the screen locked, or the display went to sleep.
`mac-run.command` keeps the Mac and display awake while it runs; also check
that no screen saver or Hot Corner kicks in during rides.

**The Edge drops the sensor after the Mac sleeps or Bluetooth restarts**
Stop the app (Ctrl+C), start it again, and give the Edge 10–20 seconds to
reconnect. If it doesn't, remove TrainerBridge from the Edge's sensors and
add it again.

**Relay mode: the Mac says "waiting for data"**
Both computers must be on the same network. Allow Python through the Mac's
firewall (System Settings → Network → Firewall), and check that your router
doesn't isolate Wi-Fi devices from each other (UDP port 47800).

## How it works
1. Captures the screen boxes you marked, about 4 times a second, plus the
   speed units label every 5 seconds.
2. Cleans each crop (enlarges it, boosts contrast, makes it black text on
   white) and reads it with Windows' built-in text recognition.
3. Throws out impossible values and single-frame jumps.
4. Sends standard sensors over Bluetooth LE from your PC and/or ANT+ from a
   USB stick. ANT+: Bicycle Power (device type 11), Bike Speed (123), Heart
   Rate (120). Bluetooth:
   - **Cycling Power Service** (0x1818): power + cadence
   - **Cycling Speed and Cadence** (0x1816): speed, sent as wheel turns on a
     2096 mm wheel
   - **Heart Rate** (0x180D): heart rate, if calibrated
   - or, in `ftms` mode, **Fitness Machine Service** (0x1826) with all three

## Uninstall
Everything setup installs lives inside the app folder, in a private Python
environment (`.venv` on Windows, `.venv-mac` on Mac). Nothing is installed
into Windows, macOS or your system Python.

- **Windows:** run `uninstall.bat`. **Mac:** `bash mac-uninstall.command`.
  Both remove the environment and the debug folder, and ask before deleting
  your settings and ride logs. Then delete the app folder if you like.
- **Not removed automatically:**
  - Python itself: uninstall it like any app if you don't need it.
  - **ANT+ stick driver (Windows, if you used Zadig):** Device Manager →
    find the ANT USB stick → right-click → Uninstall device → tick "Attempt
    to remove the driver for this device" → unplug and replug the stick.
  - **Mac permissions:** System Settings → Privacy & Security → Bluetooth
    and Screen & System Audio Recording → turn off or remove Terminal.

## License
GPL-3.0. See [LICENSE](LICENSE).
