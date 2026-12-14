"""
Trainer Bridge
--------------
Reads power, cadence and speed off the Rouvy screen (Windows OCR) and
re-broadcasts them as standard Bluetooth LE sensors that a Garmin Edge
(or any head unit) can pair with:

  * Cycling Power Service (0x1818)  -> power + cadence
  * Cycling Speed & Cadence (0x1816) -> speed
  * Heart Rate (0x180D)              -> heart rate (optional)
  * or, in "ftms" mode, one FTMS smart trainer (0x1826) carrying all three

Commands:
  python trainer_bridge.py calibrate   # drag boxes over the numbers in Rouvy
  python trainer_bridge.py test-ocr    # print what it reads, no Bluetooth
  python trainer_bridge.py simulate    # fake data over Bluetooth (pairing test)
  python trainer_bridge.py run         # the real thing
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import re
import struct
import sys
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

IS_MAC = sys.platform == "darwin"
APP_DIR = Path(__file__).resolve().parent
CONFIG_PATH = APP_DIR / "config.json"
DEBUG_DIR = APP_DIR / "debug"

DEFAULT_CONFIG = {
    "monitor": 1,                # mss monitor index: 1 = primary display
    "regions": {},               # filled in by `calibrate`
    "speed_units": "auto",       # "auto" (read MI/H or KM/H label), "mph", or "kmh"
    "broadcast_hr": False,       # also read + broadcast heart rate (pair your strap directly instead)
    "output": "ble",             # "ble", "ant" (USB ANT+ stick), "both", or "relay" (to a Mac)
    "relay_host": "",            # Mac's IP address for "relay" (mac_ble.py relay)
    "relay_port": 47800,
    "mode": "cps_csc",           # Bluetooth sensor layout: "cps_csc", "cps_only", or "ftms"
    "cps_include_crank": True,   # cadence inside the power meter
    "cps_include_wheel": False,  # speed inside the power meter (some units use it)
    "csc_include_crank": False,  # cadence inside the speed sensor too
    "wheel_circumference_mm": 2096,
    "ocr_hz": 4,
    "notify_hz": 4,
    "stale_seconds": 3.0,        # no good read for this long -> send zeros
    "log_rides": True,           # CSV per ride in logs/ (for comparing with Rouvy/Garmin)
    "log_keep_days": 30,
    "binarize": True,
    # Speed limits are in mph; they're converted automatically for km/h.
    "limits": {"power": [0, 2500], "cadence": [0, 220], "speed": [0, 80], "heart_rate": [30, 230]},
    "max_jump": {"power": 900, "cadence": 70, "speed": 15, "heart_rate": 40},
}

METRICS = ("power", "cadence", "speed")          # required
OPTIONAL = ("heart_rate",)                       # calibrated only if you want it
ALL_METRICS = METRICS + OPTIONAL


# --------------------------------------------------------------------------
# Config
# --------------------------------------------------------------------------

def load_config() -> dict:
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    if CONFIG_PATH.exists():
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            user = json.load(f)
        for k, v in user.items():
            if isinstance(v, dict) and isinstance(cfg.get(k), dict):
                cfg[k].update(v)
            else:
                cfg[k] = v
    return cfg


def save_config(cfg: dict) -> None:
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump({k: v for k, v in cfg.items() if not k.startswith("_")}, f, indent=2)


def current_units(cfg: dict) -> str:
    """'mph' or 'kmh'. In auto mode, whatever was last read off screen (mph until then)."""
    u = str(cfg.get("speed_units", "auto")).lower().replace("/", "")
    if u in ("kmh", "kph", "km"):
        return "kmh"
    if u == "mph":
        return "mph"
    return cfg.get("_detected_units") or "mph"


def is_kmh(cfg: dict) -> bool:
    return current_units(cfg) == "kmh"


def units_label(cfg: dict) -> str:
    u = "km/h" if is_kmh(cfg) else "mph"
    if str(cfg.get("speed_units", "auto")).lower() == "auto":
        u += " (auto)" if cfg.get("_detected_units") else " (auto, not read yet)"
    return u


def parse_units(text: str) -> str | None:
    t = (text or "").upper().replace(" ", "").replace("0", "O")
    if "KM" in t or "KPH" in t:
        return "kmh"
    if any(x in t for x in ("MI", "ML", "M1", "M|", "MPH")):
        return "mph"
    return None


def units_region(cfg: dict) -> dict | None:
    """Where the MI/H / KM/H label is: right under the speed number, a bit wider."""
    if cfg.get("units_region"):
        return cfg["units_region"]
    r = (cfg.get("regions") or {}).get("speed")
    if not r:
        return None
    pad = int(r["width"] * 0.15)
    # Starts inside the bottom of the speed box, in case the box runs tall;
    # digits caught at the top don't matter, only the MI/KM letters do.
    return {"left": r["left"] - pad, "top": r["top"] + int(r["height"] * 0.7),
            "width": r["width"] + 2 * pad, "height": max(10, int(r["height"] * 1.0))}


def make_filters(cfg: dict) -> dict:
    out = {}
    for m in ALL_METRICS:
        lo, hi = cfg["limits"][m]
        jump = cfg["max_jump"][m]
        if m == "speed" and is_kmh(cfg):
            lo, hi, jump = lo * 1.609344, hi * 1.609344, jump * 1.609344
        out[m] = MetricFilter(lo, hi, jump, drop_guard=(m == "power"))
    return out


def new_mss():
    """mss.MSS in newer versions (mss.mss is deprecated), mss.mss in older ones."""
    import mss
    return getattr(mss, "MSS", None)() if hasattr(mss, "MSS") else mss.mss()


def list_monitors() -> None:
    import mss
    with new_mss() as sct:
        mons = sct.monitors[1:]
    print("Screens (use the number with --monitor):")
    for i, m in enumerate(mons, 1):
        tag = "  (main)" if m["left"] == 0 and m["top"] == 0 else ""
        print(f"  {i}: {m['width']} x {m['height']} at ({m['left']}, {m['top']}){tag}")


def cmd_diag(cfg: dict, delay: int) -> None:
    """Save exactly what the app captures, plus screen and scaling details."""
    from PIL import Image
    if delay > 0:
        print(f"Switch to Rouvy now (ride screen with numbers showing). Capturing in {delay} s...")
        for i in range(delay, 0, -1):
            print(f"  {i}...", flush=True)
            time.sleep(1)
    DEBUG_DIR.mkdir(exist_ok=True)
    lines = [f"platform: {sys.platform}"]
    if sys.platform == "win32":
        import ctypes
        try:
            lines.append(f"process DPI awareness: {ctypes.windll.user32.GetAwarenessFromDpiAwarenessContext(ctypes.windll.user32.GetThreadDpiAwarenessContext())}")
        except Exception as e:
            lines.append(f"process DPI awareness: ? ({e})")
        try:
            lines.append(f"system DPI: {ctypes.windll.user32.GetDpiForSystem()} (96 = 100%, 144 = 150%, 192 = 200%)")
        except Exception:
            pass
        try:
            u = ctypes.windll.user32
            lines.append(f"screen size Windows reports: {u.GetSystemMetrics(0)} x {u.GetSystemMetrics(1)}")
        except Exception:
            pass
    with new_mss() as sct:
        for i, m in enumerate(sct.monitors):
            lines.append(f"mss monitor {i}: {m}")
        idx = min(int(cfg.get("monitor", 1)), len(sct.monitors) - 1)
        mon = sct.monitors[idx]
        shot = sct.grab(mon)
        img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
    lines.append(f"captured monitor {idx}: image {img.width} x {img.height}")
    lines.append(f"saved boxes: {cfg.get('regions')}")
    path = DEBUG_DIR / "screen.jpg"
    img.save(path, quality=85)
    (DEBUG_DIR / "diag.txt").write_text("\n".join(lines))
    print("\n".join(lines))
    print(f"\nSaved {path} and {DEBUG_DIR / 'diag.txt'}. Please send both.")


def apply_monitor(cfg: dict, n: int | None) -> None:
    """Switch screens. Saved boxes belong to the old screen, so they're cleared
    and the numbers are found again automatically."""
    if not n:
        return
    import mss
    with new_mss() as sct:
        count = len(sct.monitors) - 1
    if not 1 <= n <= count:
        raise RuntimeError(f"There's no screen {n}; this computer has {count}. "
                           "Run the monitors command to see them.")
    saved = load_config()
    if int(saved.get("monitor", 1)) != n:
        saved["regions"] = {}
        cfg["regions"] = {}
        print(f"Using screen {n}. Saved number positions cleared; they'll be found again.")
    saved["monitor"] = n
    cfg["monitor"] = n
    save_config(saved)


def set_dpi_aware() -> None:
    """Make screen coordinates real pixels, so boxes line up at 125%/150% scaling."""
    if sys.platform != "win32":
        return
    import ctypes
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


# --------------------------------------------------------------------------
# Image preprocessing + parsing (platform independent)
# --------------------------------------------------------------------------

def preprocess(img, binarize: bool = True):
    """Crop image -> large, high-contrast, dark text on white, with padding."""
    from PIL import Image, ImageOps
    import numpy as np

    g = img.convert("L")
    h = max(1, g.height)
    scale = max(1.0, min(5.0, 90.0 / h))   # aim for ~90 px tall text
    if scale > 1.0:
        g = g.resize((int(g.width * scale), int(g.height * scale)), Image.LANCZOS)
    g = ImageOps.autocontrast(g, cutoff=1)
    a = np.asarray(g)
    if binarize:
        t = otsu_threshold(a)
        a = np.where(a > t, 255, 0).astype("uint8")
    # Majority of pixels are background. If background is dark, invert.
    if a.mean() < 128:
        a = 255 - a
    out = Image.fromarray(a)
    return ImageOps.expand(out, border=24, fill=255)


def is_blank(img, min_std: float = 8.0) -> bool:
    """True if the crop is (almost) one flat color, e.g. no permission to capture."""
    import numpy as np
    return float(np.asarray(img.convert("L")).std()) < min_std


def otsu_threshold(a) -> int:
    import numpy as np
    hist = np.bincount(a.ravel(), minlength=256).astype(float)
    total = a.size
    sum_all = float(np.dot(np.arange(256), hist))
    w_b = 0.0
    sum_b = 0.0
    best, best_t = -1.0, 127
    for t in range(256):
        w_b += hist[t]
        if w_b == 0:
            continue
        w_f = total - w_b
        if w_f == 0:
            break
        sum_b += t * hist[t]
        m_b = sum_b / w_b
        m_f = (sum_all - sum_b) / w_f
        between = w_b * w_f * (m_b - m_f) ** 2
        if between > best:
            best, best_t = between, t
    return best_t


_CHAR_FIX = str.maketrans({
    "O": "0", "o": "0", "D": "0", "Q": "0",
    "l": "1", "I": "1", "|": "1", "i": "1", "!": "1",
    ",": ".",
    "S": "5", "s": "5", "B": "8",
})
_NUM_RE = re.compile(r"\d+(?:\.\d+)?")


# The W unit after Rouvy's power number, as OCR tends to read it.
_W_LIKE = r"(?:W|w|VV|vv|\\N|\\/\\/|IN|1N|lN|\|N|IV|Vv)"
_POWER_RE = re.compile(r"([0-9OoDQlIi|!SsB][0-9OoDQlIi|!SsB.,]*?)\s*" + _W_LIKE + r"(?![a-z])")


def parse_power(text: str) -> float | None:
    """Rouvy always prints 'W' right after live power. Take the number in front
    of the W, so AVG (or anything else in the box) can't be picked up."""
    for m in _POWER_RE.finditer(text):
        core = re.sub(r"\s+", "", m.group(1)).translate(_CHAR_FIX)
        if not any(c.isdigit() for c in core):
            continue
        nums = _NUM_RE.findall(core)
        if nums:
            return float(int(round(float(nums[-1]))))
    return None


def parse_number(text: str, metric: str) -> float | None:
    if not text or text.lstrip().startswith("<"):   # "<err ...>", "<blank>"
        return None
    if metric == "power":
        v = parse_power(text)
        if v is not None:
            return v
        # No W found: ignore the number labeled AVG (Rouvy's ride average).
        text = re.sub(r"(?i)\b(AVG|AVE|AV6|A\s*V\s*G)\b[\s:]*[0-9OoDQlIi|!SsB.,]+", " ", text)
    nums = []
    # Icons next to a number get read as stray symbols glued to it, e.g. the
    # speedometer as "(23.8" or "@21.7". Strip those from the front of words.
    text = re.sub(r"(?<!\S)[(\[{<@©®°•*~'\"`^_-]+(?=[0-9OoDQlIi|!SsB])", "", text)
    for tok in text.split():
        # A unit printed after the number ("W", "rpm", "mph") may be misread as
        # letters like "IN" or "l". Only fix look-alike letters in a token that
        # starts with a real digit (or a look-alike directly followed by one),
        # and stop at the first letter that isn't a look-alike.
        if not re.match(r"^[0-9OoDQlIi|!SsB][0-9.,OoDQlIi|!SsB]*", tok) or not any(c.isdigit() for c in tok):
            continue
        m = re.match(r"^[0-9.,OoDQlIi|!SsB]+", tok)
        core = m.group(0).translate(_CHAR_FIX) if m else ""
        # Look-alikes glued between the number and more letters are part of a
        # misread unit: "151IN" (151 W) -> "151". A lone "15l" stays 151.
        tail = re.search(r"(?<=[0-9])[lIi|!]+$", m.group(0)) if m else None
        if tail and len(tok) > len(m.group(0)):
            core = core[:-len(tail.group(0))]
        nums += _NUM_RE.findall(core)
    if not nums:
        return None
    s = nums[0]   # first number in the box; extra tokens are labels or units
    try:
        v = float(s)
    except ValueError:
        return None
    if metric in ("power", "cadence"):
        v = float(int(round(v)))
    return v


@dataclass
class MetricFilter:
    lo: float
    hi: float
    max_jump: float
    drop_guard: bool = False   # power: distrust readings that lost digits
    value: float | None = None
    last_good: float = 0.0
    pending: float | None = None
    drop_seen: int = 0

    def push(self, v: float | None, now: float) -> str:
        """Returns "" if accepted/nothing to do, else why the reading was held back."""
        r = self._push(v, now)
        return r or ""

    def _push(self, v: float | None, now: float) -> str | None:
        if v is None:
            return None
        if not (self.lo <= v <= self.hi):
            return f"out of range ({v:g})"
        if (self.drop_guard and self.value is not None and self.value >= 40
                and v < 0.5 * self.value
                and len(str(int(v))) < len(str(int(self.value)))):
            # e.g. 142 read as 2 or 133 read as 33: OCR dropped leading digits.
            # A real drop (stopping, coasting) is accepted once it holds for
            # 3 frames in a row (~0.75 s at 4 reads/s).
            if self.pending is not None and abs(v - self.pending) <= max(5.0, 0.15 * self.pending):
                self.drop_seen += 1
            else:
                self.pending, self.drop_seen = v, 1
            if self.drop_seen < 3:
                return f"held: lost digits? ({v:g} after {self.value:g})"
            self.pending, self.drop_seen = None, 0
            self.value = v
            self.last_good = now
            return None
        self.drop_seen = 0
        if self.value is not None and abs(v - self.value) > self.max_jump:
            # Big jump: only accept if the next frame agrees (kills OCR glitches).
            if self.pending is not None and abs(v - self.pending) <= max(3.0, 0.1 * abs(v)):
                self.pending = None
            else:
                self.pending = v
                return f"held: big jump ({v:g} after {self.value:g})"
        else:
            self.pending = None
        self.value = v
        self.last_good = now
        return None

    def get(self, now: float, stale: float) -> float:
        if self.value is None or now - self.last_good > stale:
            return 0.0
        return self.value


# --------------------------------------------------------------------------
# BLE packet encoding (platform independent)
# --------------------------------------------------------------------------

class RevCounter:
    """Turns a rate (rev/s) into cumulative revs + last-event timestamps."""

    def __init__(self, ticks_per_sec: int, rev_mask: int):
        self.tps = ticks_per_sec
        self.mask = rev_mask
        self.revs = 0.0
        self.whole = 0
        self.event_ticks = 0

    def update(self, rate_rps: float, now: float, dt: float) -> None:
        if rate_rps <= 0 or dt <= 0:
            return
        self.revs += rate_rps * dt
        w = int(self.revs)
        if w != self.whole:
            frac = self.revs - w
            event_time = now - frac / rate_rps
            self.event_ticks = int(event_time * self.tps) & 0xFFFF
            self.whole = w

    @property
    def count(self) -> int:
        return self.whole & self.mask


def cps_measurement(power: int, wheel: RevCounter | None, crank: RevCounter | None) -> bytes:
    flags = 0
    body = struct.pack("<h", max(-32768, min(32767, int(power))))
    if wheel is not None:
        flags |= 0x10
        body += struct.pack("<IH", wheel.count, wheel.event_ticks)
    if crank is not None:
        flags |= 0x20
        body += struct.pack("<HH", crank.count, crank.event_ticks)
    return struct.pack("<H", flags) + body


def csc_measurement(wheel: RevCounter | None, crank: RevCounter | None) -> bytes:
    flags = 0
    body = b""
    if wheel is not None:
        flags |= 0x01
        body += struct.pack("<IH", wheel.count, wheel.event_ticks)
    if crank is not None:
        flags |= 0x02
        body += struct.pack("<HH", crank.count, crank.event_ticks)
    return struct.pack("<B", flags) + body


def ftms_indoor_bike_data(speed_kmh: float, cadence: float, power: int) -> bytes:
    # flags: bit0=0 -> instantaneous speed present; bit2 cadence; bit6 power
    flags = 0x0044
    return struct.pack(
        "<HHHh",
        flags,
        max(0, min(65535, int(round(speed_kmh * 100)))),
        max(0, min(65535, int(round(cadence * 2)))),
        max(-32768, min(32767, int(power))),
    )


def hr_measurement(bpm: float) -> bytes:
    # flags 0x00: 8-bit bpm, no contact/energy/RR fields
    return bytes([0x00, max(0, min(255, int(round(bpm))))])


def u16(x: int) -> uuid.UUID:
    return uuid.UUID(f"0000{x:04x}-0000-1000-8000-00805f9b34fb")


# --------------------------------------------------------------------------
# Screen capture + Windows OCR
# --------------------------------------------------------------------------

def mac_check_screen_permission() -> None:
    """On macOS, screen capture shows only the wallpaper without permission."""
    if not IS_MAC:
        return
    try:
        import Quartz
        if Quartz.CGPreflightScreenCaptureAccess():
            return
        Quartz.CGRequestScreenCaptureAccess()
    except Exception:
        return
    raise RuntimeError(
        "macOS needs Screen Recording permission for Terminal.\n"
        "  System Settings > Privacy & Security > Screen & System Audio Recording\n"
        "  Turn on Terminal, quit Terminal completely (Cmd+Q), reopen it, and run this again.")


class MacOcr:
    """Apple Vision text recognition (built into macOS 10.15+)."""

    def __init__(self):
        import Vision
        import Quartz
        self.Vision = Vision
        self.Quartz = Quartz

    def recognize(self, img, tallest_first: bool = False) -> str:
        import io
        import objc
        from Foundation import NSData
        step = "start"
        try:
            with objc.autorelease_pool():
                step = "encode png"
                buf = io.BytesIO()
                img.convert("RGB").save(buf, format="PNG")
                b = buf.getvalue()
                data = NSData.dataWithBytes_length_(b, len(b))
                step = "create request"
                req = self.Vision.VNRecognizeTextRequest.alloc().init()
                step = "set level"
                req.setRecognitionLevel_(self.Vision.VNRequestTextRecognitionLevelAccurate)
                step = "set language correction"
                req.setUsesLanguageCorrection_(False)
                step = "create handler"
                handler = self.Vision.VNImageRequestHandler.alloc().initWithData_options_(data, None)
                step = "perform"
                res = handler.performRequests_error_([req], None)
                ok = res[0] if isinstance(res, tuple) else res
                if not ok:
                    err = res[1] if isinstance(res, tuple) and len(res) > 1 else None
                    raise RuntimeError(f"Vision failed: {err}")
                step = "read results"
                found = []
                for obs in (req.results() or []):
                    cands = obs.topCandidates_(1)
                    if cands and len(cands):
                        try:
                            h = float(obs.boundingBox().size.height)
                        except Exception:
                            h = 0.0
                        found.append((h, str(cands[0].string())))
                if tallest_first:
                    found.sort(key=lambda x: -x[0])
                return " ".join(t for _, t in found)
        except Exception as e:
            raise RuntimeError(f"Vision step '{step}': {e}") from e


# --------------------------------------------------------------------------
# Automatic layout detection (no calibration needed)
# --------------------------------------------------------------------------

_NUMLIKE = re.compile(r"^[0-9OoDQlIi|!SsB][0-9OoDQlIi|!SsB.,]*$")


def _num_tokens(tokens):
    """Tokens that look like numbers (allowing a glued W), with parsed value."""
    out = []
    for t in tokens:
        txt = t["text"].strip()
        core = re.sub(r"\s*" + _W_LIKE + r"$", "", txt)
        if not core or not _NUMLIKE.match(core) or not any(c.isdigit() for c in core):
            continue
        out.append(dict(t, core=core, has_w=(core != txt),
                        decimal=bool(re.search(r"\d[.,]\d", core))))
    return out


def layout_from_tokens(tokens, want_hr: bool = False) -> tuple[dict, list[str]]:
    """Find Rouvy's power/cadence/speed(/HR) numbers among OCR word boxes.
    tokens: dicts with text, x, y, w, h (screen points, top-left origin).
    Returns (regions, notes)."""
    notes = []
    nums = _num_tokens(tokens)
    if not nums:
        return {}, ["no numbers found"]

    def cy(t):
        return t["y"] + t["h"] / 2

    def label(pattern):
        return [t for t in tokens if re.search(pattern, t["text"], re.I)]

    # Speed: the only decimal number on the dashboard (label MI/H or KM/H confirms).
    speed = None
    unit_labels = label(r"(MI|KM|M1|Ml)\s*/\s*H|MPH|KPH")
    if unit_labels:
        lab = unit_labels[0]
        above = [n for n in nums if n["y"] + n["h"] <= lab["y"] + lab["h"] * 0.5
                 and abs((n["x"] + n["w"] / 2) - (lab["x"] + lab["w"] / 2)) < max(n["w"], lab["w"])]
        if above:
            speed = min(above, key=lambda n: lab["y"] - (n["y"] + n["h"]))
            notes.append("speed: found by its MI/H or KM/H label")
    if speed is None:
        decs = [n for n in nums if n["decimal"]]
        if decs:
            speed = max(decs, key=lambda n: n["h"])
            notes.append("speed: found as the decimal number")
    if speed is None:
        return {}, notes + ["couldn't find speed"]

    # Power: tallest number, preferring one with a W.
    big = [n for n in nums if n is not speed and n["h"] >= speed["h"] * 0.9]
    withw = [n for n in big if n["has_w"]]
    power = max(withw or big, key=lambda n: n["h"]) if (withw or big) else None
    if power is None:
        return {}, notes + ["couldn't find power"]
    notes.append("power: tallest number" + (" with W" if withw else ""))

    # Cadence / HR: same row and size as speed. Labels first, then position.
    row = [n for n in nums if n is not speed and n is not power
           and not n["decimal"]                                   # cadence/HR are whole numbers
           and abs(cy(n) - cy(speed)) < speed["h"] * 0.5
           and 0.55 * speed["h"] <= n["h"] <= 1.45 * speed["h"]
           and speed["x"] < n["x"] < speed["x"] + 12 * speed["h"]]  # stay in the dashboard

    def over(lab_pat):
        labs = label(lab_pat)
        for lab in labs:
            cands = [n for n in row if n["y"] + n["h"] <= lab["y"] + lab["h"] * 0.5
                     and abs((n["x"] + n["w"] / 2) - (lab["x"] + lab["w"] / 2)) < max(n["w"], lab["w"]) * 1.2]
            if cands:
                return min(cands, key=lambda n: lab["y"] - (n["y"] + n["h"]))
        return None

    cadence = over(r"RPM")
    if cadence is not None:
        notes.append("cadence: found by its RPM label")
    else:
        right = [n for n in row if n["x"] > speed["x"]]
        cadence = max(right, key=lambda n: n["x"]) if right else None
        if cadence is not None:
            notes.append("cadence: rightmost number in the speed row")
    if cadence is None:
        return {}, notes + ["couldn't find cadence"]

    hr = None
    if want_hr:
        hr = over(r"BPM")
        if hr is None:
            mid = [n for n in row if speed["x"] < n["x"] < cadence["x"]]
            hr = mid[0] if mid else None
        notes.append("heart rate: " + ("found" if hr else "not found (skipped)"))

    # Small labels under the numbers (MI/H, KM/H, RPM, BPM, Z1...) mark where
    # each number ends, even if the OCR's word box runs tall.
    smalls = [t for t in tokens if re.search(r"(MI|KM|M1|Ml)\s*/?\s*H|RPM|BPM|^Z\s*[0-9I|l]", t["text"], re.I)]

    def box(t, left, right, top=0.08, bottom=0.0):
        h = t["h"]
        x0, x1 = t["x"] - left * h, t["x"] + t["w"] + right * h
        y0, y1 = t["y"] - top * h, t["y"] + h * (1 + bottom)
        # Any much smaller text just below the number is a label (even if the
        # OCR misreads it, e.g. "Z1" as "21" or "MI/H" as "Vv").
        below = smalls + [o for o in tokens if o is not t and o["h"] < 0.5 * h]
        for lab in below:
            # must sit under the number itself (AVG beside power doesn't count)
            overlaps = lab["x"] < t["x"] + t["w"] and lab["x"] + lab["w"] > t["x"]
            if overlaps and y0 + 0.4 * h < lab["y"] < y1:
                y1 = lab["y"] - 1          # stop just above the label
        return {"left": int(round(x0)), "top": int(round(y0)),
                "width": int(round(x1 - x0)), "height": int(round(y1 - y0))}

    regions = {
        # Power grows with more digits; the W anchor keeps AVG out of it.
        "power": box(power, left=0.6, right=1.2),
        "speed": box(speed, left=0.2, right=0.6),
        "cadence": box(cadence, left=0.2, right=0.6),
    }
    if hr is not None:
        regions["heart_rate"] = box(hr, left=0.2, right=0.6)
    return regions, notes


def white_text_mask(img):
    """Keep bright, unsaturated pixels (Rouvy's HUD text) as black on white."""
    import numpy as np
    from PIL import Image
    a = np.asarray(img.convert("RGB")).astype(np.int16)
    mn, mx = a.min(axis=2), a.max(axis=2)
    mask = (mn >= 170) & ((mx - mn) < 70)
    return Image.fromarray(np.where(mask, 0, 255).astype("uint8")).convert("RGB")


def mac_ocr_boxes(mac_ocr, img) -> list[dict]:
    """Text boxes from Apple Vision, in image pixels (top-left origin)."""
    import io
    import objc
    from Foundation import NSData
    W, H = img.size
    with objc.autorelease_pool():
        buf = io.BytesIO()
        img.convert("RGB").save(buf, format="PNG")
        b = buf.getvalue()
        req = mac_ocr.Vision.VNRecognizeTextRequest.alloc().init()
        req.setRecognitionLevel_(mac_ocr.Vision.VNRequestTextRecognitionLevelAccurate)
        req.setUsesLanguageCorrection_(False)
        handler = mac_ocr.Vision.VNImageRequestHandler.alloc().initWithData_options_(
            NSData.dataWithBytes_length_(b, len(b)), None)
        res = handler.performRequests_error_([req], None)
        ok = res[0] if isinstance(res, tuple) else res
        if not ok:
            return []
        out = []
        for obs in (req.results() or []):
            cands = obs.topCandidates_(1)
            if not (cands and len(cands)):
                continue
            bb = obs.boundingBox()
            x, y = bb.origin.x * W, (1 - bb.origin.y - bb.size.height) * H
            out.append({"text": str(cands[0].string()), "x": x, "y": y,
                        "w": bb.size.width * W, "h": bb.size.height * H})
        return out


class ScreenReader:
    def __init__(self, cfg: dict):
        import mss

        self.cfg = cfg
        if IS_MAC:
            mac_check_screen_permission()
            self.mac_ocr = MacOcr()
        else:
            from winrt.windows.media.ocr import OcrEngine
            from winrt.windows.globalization import Language
            engine = OcrEngine.try_create_from_language(Language("en-US"))
            if engine is None:
                engine = OcrEngine.try_create_from_user_profile_languages()
            if engine is None:
                raise RuntimeError(
                    "Windows OCR is not available. Install an English language pack "
                    "(Settings > Time & language > Language) and try again.")
            self.engine = engine
        self.sct = new_mss()
        self.regions = cfg.get("regions") or {}
        self.last_img: dict = {}
        self.last_ok = time.perf_counter()
        self.last_detect = 0.0
        self.set_active()

    async def ensure_layout(self, wait: float = 0.0) -> list[str]:
        """Use saved boxes, or find Rouvy's numbers automatically."""
        if all(m in self.regions for m in METRICS):
            return ["using saved boxes"]
        deadline = time.perf_counter() + wait
        while True:
            ok, notes = await self.autodetect()
            if ok:
                return notes
            if time.perf_counter() >= deadline:
                raise RuntimeError(
                    "Couldn't find Rouvy's numbers on screen (" + "; ".join(notes) + ").\n"
                    "Start a ride so the dashboard is showing with Rouvy in front, "
                    "or run calibrate to mark the numbers by hand.")
            await asyncio.sleep(2.0)

    async def maybe_redetect(self, vals: dict) -> bool:
        """If nothing has read for 10 s (Rouvy resized or moved), look again."""
        now = time.perf_counter()
        if vals.get("power") is not None or vals.get("speed") is not None:
            self.last_ok = now
            return False
        if now - self.last_ok < 10 or now - self.last_detect < 10:
            return False
        if self.cfg.get("auto_detect", True) is False:
            return False
        ok, _ = await self.autodetect()
        if ok:
            print("\n[layout] Rouvy's numbers moved; found them again.")
            self.last_ok = now
            self.note = "re-detected layout"
        else:
            self.note = "no readings for 10 s; layout not found"
        return ok

    def set_active(self) -> None:
        # Heart rate is read and logged whenever Rouvy shows it; whether it's
        # broadcast is decided separately by "broadcast_hr".
        self.active = [m for m in ALL_METRICS if m in self.regions]
        self.last_raw: dict[str, str] = {}
        self.last_ms = 0.0

    def clamp(self, r: dict) -> dict:
        """Keep a capture box on screen (boxes near an edge can poke past it)."""
        v = self.sct.monitors[0]
        l = max(r["left"], v["left"])
        t = max(r["top"], v["top"])
        rr = min(r["left"] + r["width"], v["left"] + v["width"])
        b = min(r["top"] + r["height"], v["top"] + v["height"])
        return {"left": l, "top": t, "width": max(1, rr - l), "height": max(1, b - t)}

    def grab_rect(self, r: dict):
        from PIL import Image
        r = self.clamp(r)
        shot = self.sct.grab({"left": r["left"], "top": r["top"],
                              "width": r["width"], "height": r["height"]})
        return Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")

    async def ocr_boxes(self, img) -> list[dict]:
        if IS_MAC:
            return await asyncio.to_thread(mac_ocr_boxes, self.mac_ocr, img)
        from winrt.windows.graphics.imaging import (
            SoftwareBitmap, BitmapPixelFormat, BitmapAlphaMode)
        from winrt.windows.media.ocr import OcrEngine
        scale = 1.0
        try:
            limit = int(OcrEngine.max_image_dimension)
        except Exception:
            limit = 2600
        if max(img.size) > limit:
            scale = limit / max(img.size)
            img = img.resize((int(img.width * scale), int(img.height * scale)))
        rgba = img.convert("RGBA")
        bmp = SoftwareBitmap.create_copy_from_buffer(
            rgba.tobytes("raw", "BGRA"), BitmapPixelFormat.BGRA8, rgba.width, rgba.height,
            BitmapAlphaMode.PREMULTIPLIED)
        res = await self.engine.recognize_async(bmp)
        out = []
        for line in res.lines:
            for w in line.words:
                r = w.bounding_rect
                out.append({"text": w.text, "x": r.x / scale, "y": r.y / scale,
                            "w": r.width / scale, "h": r.height / scale})
        return out

    async def detect_async(self) -> tuple[dict, list[str]]:
        """Find the numbers in the lower-left part of the screen."""
        mon = self.sct.monitors[min(int(self.cfg.get("monitor", 1)), len(self.sct.monitors) - 1)]
        area = {"left": mon["left"], "top": mon["top"] + int(mon["height"] * 0.5),
                "width": int(mon["width"] * 0.5), "height": mon["height"] - int(mon["height"] * 0.5)}
        img = self.grab_rect(area)
        scale = img.width / area["width"]          # 2.0 on Retina Macs
        tokens = []
        for variant in (img, white_text_mask(img)):
            try:
                for t in await self.ocr_boxes(variant):
                    tokens.append({"text": t["text"],
                                   "x": area["left"] + t["x"] / scale, "y": area["top"] + t["y"] / scale,
                                   "w": t["w"] / scale, "h": t["h"] / scale})
            except Exception as e:
                last_err = e
        return layout_from_tokens(tokens, want_hr=True)   # HR is optional; logged if found

    async def autodetect(self) -> tuple[bool, list[str]]:
        self.last_detect = time.perf_counter()
        regions, notes = await self.detect_async()
        if all(m in regions for m in METRICS):
            self.apply_regions(regions)
            return True, notes
        return False, notes

    def apply_regions(self, regions: dict) -> None:
        self.regions = regions
        self.cfg["regions"] = regions
        saved = load_config()
        saved["regions"] = regions
        save_config(saved)
        self.set_active()

    def grab(self, metric: str):
        r = units_region(self.cfg) if metric == "units" else self.regions[metric]
        return self.grab_rect(r)

    async def ocr(self, img, tallest_first: bool = False) -> str:
        """Read text. tallest_first puts the biggest text first (live power is
        the biggest number on Rouvy's dashboard; AVG is small)."""
        if IS_MAC:
            return await asyncio.to_thread(self.mac_ocr.recognize, img, tallest_first)
        from winrt.windows.graphics.imaging import (
            SoftwareBitmap, BitmapPixelFormat, BitmapAlphaMode)
        rgba = img.convert("RGBA")
        data = rgba.tobytes("raw", "BGRA")
        bmp = SoftwareBitmap.create_copy_from_buffer(
            data, BitmapPixelFormat.BGRA8, rgba.width, rgba.height,
            BitmapAlphaMode.PREMULTIPLIED)
        res = await self.engine.recognize_async(bmp)
        if not tallest_first:
            return res.text or ""
        words = []
        for line in res.lines:
            for w in line.words:
                try:
                    h = float(w.bounding_rect.height)
                except Exception:
                    h = 0.0
                words.append((h, w.text))
        words.sort(key=lambda x: -x[0])
        return " ".join(t for _, t in words) or (res.text or "")

    async def read_all(self) -> dict[str, float | None]:
        t0 = time.perf_counter()
        out: dict[str, float | None] = {}
        for m in self.active:
            try:
                raw = self.grab(m)
                self.last_img[m] = raw
                if is_blank(raw):
                    # Nothing but flat color: no number to read (or a capture problem).
                    self.last_raw[m] = "<blank>"
                    out[m] = None
                    continue
                txt, val = await self.read_variants(m, raw)
                self.last_raw[m] = txt
                out[m] = val
                continue
            except Exception as e:  # keep going; a single bad frame is fine
                txt = f"<err {e}>"
                if not getattr(self, "_err_logged", False):
                    import traceback
                    DEBUG_DIR.mkdir(exist_ok=True)
                    (DEBUG_DIR / "ocr_error.txt").write_text(traceback.format_exc())
                    self._err_logged = True
            self.last_raw[m] = txt
            out[m] = parse_number(txt, m)
        self.last_ms = (time.perf_counter() - t0) * 1000
        return out

    VARIANTS = ("clean", "gray", "raw", "small")

    def make_variant(self, name: str, raw):
        """Different versions of a crop. Text readers differ in what they like:
        Apple Vision reads the cleaned black-on-white image best, while Windows'
        reader can return nothing for big bold digits after that cleanup."""
        from PIL import Image, ImageOps
        if name == "clean":
            return preprocess(raw, True)
        if name == "gray":
            return preprocess(raw, False)
        if name == "raw":
            return ImageOps.expand(raw.convert("RGB"), border=16, fill=(0, 0, 0))
        if name == "small":            # text about 40 px tall instead of ~100
            img = preprocess(raw, True)
            k = 40.0 / max(1, raw.height)
            if k < 1:
                img = img.resize((max(1, int(img.width * k)), max(1, int(img.height * k))), Image.LANCZOS)
            return img
        raise ValueError(name)

    async def read_variants(self, metric: str, raw) -> tuple[str, float | None]:
        """Read with the version that last worked for this number; if it gives
        nothing, try the others and remember whichever works."""
        pref = getattr(self, "variant_pref", None)
        if pref is None:
            pref = self.variant_pref = {}
        order = [pref.get(metric, self.cfg.get("ocr_variant", "clean"))]
        order += [v for v in self.VARIANTS if v not in order]
        first_txt = ""
        for i, name in enumerate(order):
            # Biggest text first: the live numbers are always larger than
            # labels like AVG, Z1, BPM or RPM.
            txt = await self.ocr(self.make_variant(name, raw), tallest_first=True)
            if i == 0:
                first_txt = txt
            val = parse_number(txt, metric)
            if val is not None:
                if name != pref.get(metric):
                    pref[metric] = name
                return txt, val
        return first_txt, None

    async def detect_units(self) -> str | None:
        """Read the MI/H or KM/H label under the speed number."""
        if units_region(self.cfg) is None:
            return None
        try:
            txt = await self.ocr(preprocess(self.grab("units"), self.cfg.get("binarize", True)))
        except Exception:
            return None
        self.last_raw["units"] = txt
        return parse_units(txt)

    def save_debug(self) -> None:
        DEBUG_DIR.mkdir(exist_ok=True)
        names = list(self.active) + (["units"] if units_region(self.cfg) else [])
        for m in names:
            raw = self.grab(m)
            raw.save(DEBUG_DIR / f"{m}_raw.png")
            name = getattr(self, "variant_pref", {}).get(m, "clean") if m != "units" else "clean"
            self.make_variant(name, raw).save(DEBUG_DIR / f"{m}_ocr.png")


# --------------------------------------------------------------------------
# Bluetooth LE peripheral (Windows GattServiceProvider)
# --------------------------------------------------------------------------

class BlePeripheral:
    def __init__(self, cfg: dict, heart_rate: bool = False):
        self.cfg = cfg
        self.heart_rate = heart_rate
        self.providers = []
        self._uuids: dict[str, int] = {}
        self._handlers: dict[str, object] = {}
        self.chars: dict[str, object] = {}
        self.loop: asyncio.AbstractEventLoop | None = None
        self.adv_status: dict[str, str] = {}

    async def start(self) -> None:
        from winrt.windows.devices.bluetooth import BluetoothAdapter

        self.loop = asyncio.get_running_loop()
        adapter = await BluetoothAdapter.get_default_async()
        if adapter is None:
            raise RuntimeError("No Bluetooth adapter found (is Bluetooth turned on?).")
        if not adapter.is_low_energy_supported:
            raise RuntimeError("This Bluetooth adapter doesn't support Bluetooth LE.")
        def prop(name):
            try:
                return getattr(adapter, name)
            except Exception:
                return "n/a"
        addr = prop("bluetooth_address")
        addr_s = ":".join(f"{(addr >> (8 * i)) & 0xFF:02X}" for i in range(5, -1, -1)) if isinstance(addr, int) else addr
        print("Bluetooth adapter:")
        print(f"  address            {addr_s}")
        print(f"  low energy         {prop('is_low_energy_supported')}")
        print(f"  peripheral role    {prop('is_peripheral_role_supported')}")
        print(f"  extended adverts   {prop('is_extended_advertising_supported')}")
        print(f"  max advert bytes   {prop('max_advertisement_data_length')}")
        print(f"  PC name (advert)   {os.environ.get('COMPUTERNAME', '?')}")
        print()
        if not adapter.is_peripheral_role_supported:
            raise RuntimeError(
                "This Bluetooth adapter can't act as a sensor (no peripheral role). "
                "A USB Bluetooth 5.x dongle with peripheral support will fix this.")

        mode = self.cfg.get("mode", "cps_csc")
        if mode in ("cps_csc", "cps_only"):
            await self._add_cps()
        if mode == "cps_csc":
            await self._add_csc()
        if mode == "ftms":
            await self._add_ftms()
        if not self.providers:
            raise RuntimeError(f"Unknown mode '{mode}'.")
        if self.heart_rate:
            await self._add_hr()

    # -- helpers --
    async def _service(self, name: str, uuid16: int):
        from winrt.windows.devices.bluetooth.genericattributeprofile import GattServiceProvider
        from winrt.windows.devices.bluetooth import BluetoothError
        res = await GattServiceProvider.create_async(u16(uuid16))
        if res.error != BluetoothError.SUCCESS:
            raise RuntimeError(f"Couldn't create {name} service: {res.error.name}")
        prov = res.service_provider
        self.providers.append((name, prov))
        self._uuids[name] = uuid16
        return prov

    async def _char(self, service, uuid16: int, props, static: bytes | None = None):
        from winrt.windows.devices.bluetooth.genericattributeprofile import (
            GattLocalCharacteristicParameters, GattProtectionLevel)
        from winrt.windows.devices.bluetooth import BluetoothError
        p = GattLocalCharacteristicParameters()
        p.characteristic_properties = props
        p.read_protection_level = GattProtectionLevel.PLAIN
        p.write_protection_level = GattProtectionLevel.PLAIN
        if static is not None:
            p.static_value = static
        res = await service.create_characteristic_async(u16(uuid16), p)
        if res.error != BluetoothError.SUCCESS:
            raise RuntimeError(f"Couldn't create characteristic 0x{uuid16:04X}: {res.error.name}")
        return res.characteristic

    async def _add_cps(self):
        from winrt.windows.devices.bluetooth.genericattributeprofile import (
            GattCharacteristicProperties as P)
        prov = await self._service("Power", 0x1818)
        feat = 0
        if self.cfg.get("cps_include_wheel"):
            feat |= 0x04
        if self.cfg.get("cps_include_crank", True):
            feat |= 0x08
        svc = prov.service
        self.chars["cps_meas"] = await self._char(svc, 0x2A63, P.NOTIFY)
        await self._char(svc, 0x2A65, P.READ, struct.pack("<I", feat))
        await self._char(svc, 0x2A5D, P.READ, bytes([13]))  # sensor location: rear hub

    async def _add_csc(self):
        from winrt.windows.devices.bluetooth.genericattributeprofile import (
            GattCharacteristicProperties as P)
        prov = await self._service("Speed", 0x1816)
        feat = 0x01 | (0x02 if self.cfg.get("csc_include_crank") else 0)
        svc = prov.service
        self.chars["csc_meas"] = await self._char(svc, 0x2A5B, P.NOTIFY)
        await self._char(svc, 0x2A5C, P.READ, struct.pack("<H", feat))
        await self._char(svc, 0x2A5D, P.READ, bytes([13]))

    async def _add_hr(self):
        from winrt.windows.devices.bluetooth.genericattributeprofile import (
            GattCharacteristicProperties as P)
        prov = await self._service("Heart Rate", 0x180D)
        svc = prov.service
        self.chars["hr_meas"] = await self._char(svc, 0x2A37, P.NOTIFY)
        await self._char(svc, 0x2A38, P.READ, bytes([1]))  # body location: chest

    async def _add_ftms(self):
        from winrt.windows.devices.bluetooth.genericattributeprofile import (
            GattCharacteristicProperties as P)
        prov = await self._service("FTMS", 0x1826)
        svc = prov.service
        # Machine features: cadence (bit1) + power (bit14).
        # Target settings: power target (bit3) + indoor bike simulation (bit13),
        # advertised so head units accept it as a trainer. We ignore commands.
        await self._char(svc, 0x2ACC, P.READ, struct.pack("<II", 0x00004002, 0x00002008))
        self.chars["ftms_data"] = await self._char(svc, 0x2AD2, P.NOTIFY)
        await self._char(svc, 0x2AD8, P.READ, struct.pack("<hhH", 0, 2000, 1))
        self.chars["ftms_status"] = await self._char(svc, 0x2ADA, P.NOTIFY)
        cp = await self._char(svc, 0x2AD9, P.WRITE | P.INDICATE)
        self.chars["ftms_cp"] = cp
        cp.add_write_requested(self._on_cp_write)

    def _on_cp_write(self, sender, args):
        deferral = args.get_deferral()
        asyncio.run_coroutine_threadsafe(self._handle_cp(args, deferral), self.loop)

    async def _handle_cp(self, args, deferral):
        from winrt.windows.devices.bluetooth.genericattributeprofile import GattWriteOption
        try:
            req = await args.get_request_async()
            if req is None:
                return
            data = bytes(req.value) if req.value is not None else b""
            if req.option == GattWriteOption.WRITE_WITH_RESPONSE:
                req.respond()
            opcode = data[0] if data else 0
            await asyncio.sleep(0.05)
            # "Success" for everything; the bridge never changes resistance.
            await self.chars["ftms_cp"].notify_value_async(bytes([0x80, opcode, 0x01]))
        except Exception as e:
            print(f"\n[ftms] control point error: {e}")
        finally:
            deferral.complete()

    async def advertise(self) -> bool:
        """Start each service one at a time; retry ones Windows aborts."""
        ok_all = True
        for name, prov in self.providers:
            if not await self._start_one(name, prov):
                ok_all = False
            await asyncio.sleep(0.5)   # give the radio a moment between services
        summary = ", ".join(f"{n} {self._status(p)}" for n, p in self.providers)
        print(f"\nAdvertising: {summary}")
        if not ok_all:
            print("Some sensors failed to start. The app keeps retrying in the background.\n"
                  "If it never reaches STARTED, try:  simulate.bat --mode ftms  (one sensor only)")
        return ok_all

    @staticmethod
    def _status(prov) -> str:
        try:
            return prov.advertisement_status.name
        except Exception:
            return "UNKNOWN"

    async def _start_one(self, name: str, prov, tries: int = 6) -> bool:
        from winrt.windows.devices.bluetooth.genericattributeprofile import (
            GattServiceProviderAdvertisingParameters)
        good = ("STARTED", "STARTED_WITHOUT_ALL_ADVERTISEMENT_DATA")
        if name not in self._handlers:
            def on_status(sender, args, name=name):
                st = args.status.name
                err = args.error.name if args.error is not None else ""
                self.adv_status[name] = st if err in ("", "SUCCESS") else f"{st}/{err}"
            self._handlers[name] = prov.add_advertisement_status_changed(on_status)

        for attempt in range(1, tries + 1):
            params = GattServiceProviderAdvertisingParameters()
            params.is_connectable = True
            # Must stay True: with it off, Windows never actually advertises.
            params.is_discoverable = True
            if attempt > 1 or self._status(prov) != "CREATED":
                # Always reset before (re)starting; a pending start makes the
                # next start fail with "method called at an unexpected time".
                try:
                    prov.stop_advertising()
                except Exception:
                    pass
                await asyncio.sleep(0.5)
            try:
                try:
                    prov.start_advertising(params)
                except TypeError:
                    prov.start_advertising_with_parameters(params)
            except Exception as e:
                print(f"[ble] {name}: start failed ({e})")
            # An early ABORTED can turn into STARTED a moment later: wait it out.
            deadline = time.perf_counter() + 4.0
            while time.perf_counter() < deadline:
                st = self._status(prov)
                if st in good:
                    print(f"[ble] {name} (0x{self._uuids[name]:04X}): {st}"
                          + (f" after {attempt} tries" if attempt > 1 else ""))
                    return True
                await asyncio.sleep(0.2)
            err = self.adv_status.get(name, "")
            print(f"[ble] {name} (0x{self._uuids[name]:04X}): try {attempt}/{tries} -> "
                  f"{self._status(prov)}{f' ({err})' if '/' in err else ''}")
            await asyncio.sleep(min(5.0, 1.0 * attempt))
        return False

    async def watchdog(self, every: float = 5.0) -> None:
        """Restart any service whose advertising stops or aborts mid-ride."""
        while True:
            await asyncio.sleep(every)
            for name, prov in self.providers:
                if self._status(prov) not in ("STARTED", "STARTED_WITHOUT_ALL_ADVERTISEMENT_DATA"):
                    print(f"\n[ble] {name} advertising is {self._status(prov)}; restarting...")
                    await self._start_one(name, prov, tries=3)

    def stop(self) -> None:
        for _, prov in self.providers:
            try:
                prov.stop_advertising()
            except Exception:
                pass

    def clients(self, key: str) -> int:
        c = self.chars.get(key)
        try:
            return len(c.subscribed_clients) if c is not None else 0
        except Exception:
            return 0

    async def notify(self, key: str, data: bytes) -> None:
        c = self.chars.get(key)
        if c is None or self.clients(key) == 0:
            return
        try:
            await c.notify_value_async(data)
        except Exception as e:
            print(f"\n[ble] notify {key} failed: {e}")


# --------------------------------------------------------------------------
# Main loops
# --------------------------------------------------------------------------

@dataclass
class Live:
    power: float = 0.0
    cadence: float = 0.0
    speed_native: float = 0.0  # in the units Rouvy shows
    heart_rate: float = 0.0    # 0 = no reading (nothing is sent)


def to_kmh(v: float, cfg: dict) -> float:
    return v if is_kmh(cfg) else v * 1.609344


async def broadcaster(ble: BlePeripheral, cfg: dict, live: Live) -> None:
    circ_m = cfg["wheel_circumference_mm"] / 1000.0
    wheel_cps = RevCounter(2048, 0xFFFFFFFF)
    wheel_csc = RevCounter(1024, 0xFFFFFFFF)
    crank = RevCounter(1024, 0xFFFF)
    period = 1.0 / max(0.5, float(cfg.get("notify_hz", 2)))
    mode = cfg.get("mode", "cps_csc")
    last = time.perf_counter()
    while True:
        await asyncio.sleep(period)
        now = time.perf_counter()
        dt = now - last
        last = now
        kmh = to_kmh(live.speed_native, cfg)
        wheel_rps = (kmh / 3.6) / circ_m if circ_m > 0 else 0
        crank_rps = live.cadence / 60.0
        wheel_cps.update(wheel_rps, now, dt)
        wheel_csc.update(wheel_rps, now, dt)
        crank.update(crank_rps, now, dt)

        if mode in ("cps_csc", "cps_only"):
            await ble.notify("cps_meas", cps_measurement(
                int(live.power),
                wheel_cps if cfg.get("cps_include_wheel") else None,
                crank if cfg.get("cps_include_crank", True) else None))
        if mode == "cps_csc":
            await ble.notify("csc_meas", csc_measurement(
                wheel_csc,
                crank if cfg.get("csc_include_crank") else None))
        if mode == "ftms":
            await ble.notify("ftms_data", ftms_indoor_bike_data(kmh, live.cadence, int(live.power)))
        if live.heart_rate > 0:
            await ble.notify("hr_meas", hr_measurement(live.heart_rate))


def status_line(cfg, live, ble, extra="") -> str:
    parts = [f"P {live.power:4.0f} W", f"C {live.cadence:3.0f} rpm",
             f"S {live.speed_native:5.1f} {units_label(cfg)}"]
    if live.heart_rate > 0 or "heart_rate" in (cfg.get("regions") or {}) or (ble is not None and ble.heart_rate):
        parts.append(f"HR {live.heart_rate:3.0f}" if live.heart_rate > 0 else "HR --")
    if ble is not None:
        if cfg["mode"] == "ftms":
            parts.append(f"Edge: {'connected' if ble.clients('ftms_data') else 'waiting'}")
        else:
            parts.append(f"Power: {'connected' if ble.clients('cps_meas') else 'waiting'}")
            if cfg["mode"] == "cps_csc":
                parts.append(f"Speed: {'connected' if ble.clients('csc_meas') else 'waiting'}")
        if ble.heart_rate:
            parts.append(f"HR: {'connected' if ble.clients('hr_meas') else 'waiting'}")
    if extra:
        parts.append(extra)
    return " | ".join(parts)


async def cmd_run(cfg: dict, simulate: bool = False) -> None:
    live = Live()
    reader = None if simulate else ScreenReader(cfg)
    if reader is not None:
        print("Finding Rouvy's numbers on screen...")
        for n in await reader.ensure_layout(wait=30):
            print(f"  {n}")
    want_hr = bool(cfg.get("broadcast_hr", False)) and (
        simulate or "heart_rate" in (cfg.get("regions") or {}))
    output = str(cfg.get("output", "ble")).lower()
    use_ble = output in ("ble", "both")
    use_ant = output in ("ant", "both")
    use_relay = output == "relay"
    relay = None
    if use_relay:
        import socket
        host = str(cfg.get("relay_host") or "").strip()
        if not host:
            raise RuntimeError("Relay needs the Mac's IP address: --relay-host 192.168.x.x "
                               "(mac_ble.py relay prints it).")
        relay = (socket.socket(socket.AF_INET, socket.SOCK_DGRAM), (host, int(cfg.get("relay_port", 47800))))
        print(f"Relaying to the Mac at {host}:{relay[1][1]} (UDP).")

    ble = None
    bc = wd = None
    ant = None
    if use_ant:
        from ant_output import AntOutput
        ant = AntOutput(cfg, live, lambda v: to_kmh(v, cfg), heart_rate=want_hr)
        ant.start()
        save_config(cfg)  # keep the ANT+ device numbers the same next time
        print(f"ANT+ stick: {ant.stick}. On the Edge: Sensors > Add Sensor > Search All.\n")
    if use_ble:
        ble = BlePeripheral(cfg, heart_rate=want_hr)
        await ble.start()
        await ble.advertise()
        wd = asyncio.create_task(ble.watchdog())
        bc = asyncio.create_task(broadcaster(ble, cfg, live))
        print(f"Bluetooth ({cfg['mode']}). On the Edge: Sensors > Add Sensor > Search All.")
    if not (use_ble or use_ant or use_relay):
        raise RuntimeError(f"Unknown output '{output}'. Use ble, ant, both, or relay.")
    print("Ctrl+C to stop.\n")

    filters = make_filters(cfg)
    log = RideLog(cfg) if reader is not None else None
    period = 1.0 / max(1.0, float(cfg.get("ocr_hz", 4)))
    t_start = time.perf_counter()
    last_print = 0.0
    units = UnitsWatcher(cfg)
    try:
        while True:
            t0 = time.perf_counter()
            if simulate:
                t = t0 - t_start
                live.power = 200 + 40 * math.sin(t / 10)
                live.cadence = 90 + 5 * math.sin(t / 7)
                live.speed_native = 32.0 if is_kmh(cfg) else 20.0
                live.heart_rate = 130 + 10 * math.sin(t / 15)
                extra = "SIMULATED"
            else:
                if await units.maybe_check(reader):
                    filters["speed"] = make_filters(cfg)["speed"]  # units changed
                vals = await reader.read_all()
                await reader.maybe_redetect(vals)
                process_frame(reader, vals, filters, live, cfg, log)
                extra = f"OCR {reader.last_ms:3.0f} ms"
            if relay is not None:
                try:
                    relay[0].sendto(json.dumps({
                        "v": 1, "power": round(live.power), "cadence": round(live.cadence),
                        "speed_kmh": round(to_kmh(live.speed_native, cfg), 2),
                        "hr": round(live.heart_rate)}).encode(), relay[1])
                except OSError as e:
                    extra = f"relay error: {e} | {extra}"
            if t0 - last_print > 0.5:
                if relay is not None:
                    extra = f"Relay -> {relay[1][0]} | {extra}"
                if ant is not None:
                    extra = f"{ant.status()} | {extra}"
                print("\r" + status_line(cfg, live, ble, extra).ljust(110), end="", flush=True)
                last_print = t0
            await asyncio.sleep(max(0.0, period - (time.perf_counter() - t0)))
    finally:
        for task in (bc, wd):
            if task is not None:
                task.cancel()
        if ble is not None:
            ble.stop()
        if ant is not None:
            ant.stop()
        if log is not None:
            log.close()


class RideLog:
    """Per-ride CSV (4 rows/s) for comparing against Rouvy and Garmin files,
    plus snapshots of readings that were rejected or couldn't be parsed."""

    COLS = ["time_utc", "unix", "t", "units", "ocr_ms"] + [
        f"{m}_{k}" for m in ALL_METRICS for k in ("raw", "read", "sent")] + ["note"]

    def __init__(self, cfg: dict):
        import csv
        from datetime import datetime
        self.enabled = bool(cfg.get("log_rides", True))
        if not self.enabled:
            return
        logs = APP_DIR / "logs"
        logs.mkdir(exist_ok=True)
        self._prune(logs, int(cfg.get("log_keep_days", 30)))
        stamp = datetime.now().strftime("%Y-%m-%d_%H%M%S")
        self.path = logs / f"ride_{stamp}.csv"
        self.snap_dir = logs / f"ride_{stamp}_snapshots"
        self.snaps = 0
        self.f = open(self.path, "w", newline="", encoding="utf-8")
        self.w = csv.writer(self.f)
        self.w.writerow(self.COLS)
        self.t0 = time.time()
        self.last_flush = 0.0
        print(f"Logging this ride to {self.path}")

    @staticmethod
    def _prune(logs: Path, keep_days: int) -> None:
        import shutil
        cutoff = time.time() - keep_days * 86400
        for p in logs.iterdir():
            try:
                if p.stat().st_mtime < cutoff:
                    shutil.rmtree(p) if p.is_dir() else p.unlink()
            except Exception:
                pass

    def row(self, reader: "ScreenReader", vals: dict, live: "Live", cfg: dict,
            notes: list[str]) -> None:
        if not self.enabled:
            return
        from datetime import datetime, timezone
        now = time.time()
        sent = {"power": live.power, "cadence": live.cadence,
                "speed": live.speed_native, "heart_rate": live.heart_rate}
        cells = []
        for m in ALL_METRICS:
            raw = (reader.last_raw.get(m, "") or "").replace("\n", " ").strip()
            broadcast = m in reader.active and (m != "heart_rate" or cfg.get("broadcast_hr"))
            cells += [raw, "" if vals.get(m) is None else vals[m],
                      round(sent[m], 2) if broadcast else ""]
        self.w.writerow([datetime.fromtimestamp(now, timezone.utc).isoformat(timespec="milliseconds"),
                         round(now, 3), round(now - self.t0, 2), current_units(cfg),
                         round(reader.last_ms)] + cells + ["; ".join(notes)])
        if now - self.last_flush > 1.0:
            self.f.flush()
            self.last_flush = now

    def snapshot(self, reader: "ScreenReader", metric: str, why: str) -> None:
        if not self.enabled or self.snaps >= 100:
            return
        img = reader.last_img.get(metric)
        if img is None:
            return
        try:
            self.snap_dir.mkdir(exist_ok=True)
            safe = re.sub(r"[^A-Za-z0-9]+", "-", why)[:40].strip("-")
            img.save(self.snap_dir / f"{time.time() - self.t0:08.2f}s_{metric}_{safe}.png")
            self.snaps += 1
        except Exception:
            pass

    def close(self) -> None:
        if self.enabled:
            try:
                self.f.close()
            except Exception:
                pass


def process_frame(reader: "ScreenReader", vals: dict, filters: dict, live: "Live",
                  cfg: dict, log: "RideLog | None") -> None:
    """Filter one round of readings into `live`, and log it."""
    now = time.perf_counter()
    notes = []
    note = getattr(reader, "note", "")
    if note:
        notes.append(note)
        reader.note = ""
    for m in reader.active:
        why = filters[m].push(vals[m], now)
        raw = reader.last_raw.get(m, "")
        if why:
            notes.append(f"{m} {why}")
            if log:
                log.snapshot(reader, m, why)
        elif vals[m] is None and raw and raw != "<blank>":
            notes.append(f"{m} unreadable")
            if log:
                log.snapshot(reader, m, "unreadable")
    stale = float(cfg.get("stale_seconds", 3.0))
    live.power = filters["power"].get(now, stale)
    live.cadence = filters["cadence"].get(now, stale)
    live.speed_native = filters["speed"].get(now, stale)
    live.heart_rate = filters["heart_rate"].get(now, stale)
    if log:
        log.row(reader, vals, live, cfg, notes)


async def screen_loop(cfg: dict, live: "Live", status: dict) -> None:
    """Read the screen forever into `live` (used by the Mac app)."""
    reader = ScreenReader(cfg)
    await reader.ensure_layout(wait=60)
    filters = make_filters(cfg)
    units = UnitsWatcher(cfg)
    log = RideLog(cfg)
    status["log"] = str(getattr(log, "path", ""))
    period = 1.0 / max(1.0, float(cfg.get("ocr_hz", 4)))
    stale = float(cfg.get("stale_seconds", 3.0))
    status["active"] = list(reader.active)
    while True:
        t0 = time.perf_counter()
        if await units.maybe_check(reader):
            filters["speed"] = make_filters(cfg)["speed"]
        vals = await reader.read_all()
        await reader.maybe_redetect(vals)
        process_frame(reader, vals, filters, live, cfg, log)
        status["ocr_ms"] = reader.last_ms
        status["units"] = units_label(cfg)
        status["updated"] = time.time()
        await asyncio.sleep(max(0.0, period - (time.perf_counter() - t0)))


class UnitsWatcher:
    """In auto mode, re-reads the MI/H / KM/H label every few seconds.
    Switches only after two reads in a row agree. Returns True on a change."""

    def __init__(self, cfg: dict, every: float = 5.0):
        self.cfg = cfg
        self.every = every
        self.next_check = 0.0
        self.candidate: str | None = None

    async def maybe_check(self, reader: "ScreenReader", force: bool = False) -> bool:
        if str(self.cfg.get("speed_units", "auto")).lower() != "auto":
            return False
        now = time.perf_counter()
        if not force and now < self.next_check:
            return False
        u = await reader.detect_units()
        if u is None:
            self.next_check = now + 1.0
            return False
        if self.cfg.get("_detected_units") is None or u == self.candidate:
            self.next_check = now + self.every
            changed = self.cfg.get("_detected_units") != u
            self.cfg["_detected_units"] = u
            self.candidate = u
            return changed
        self.candidate = u          # disagrees with current: confirm on next read
        self.next_check = now + 1.0
        return False


async def cmd_test_ocr(cfg: dict, seconds: float, delay: int = 5) -> None:
    if delay > 0:
        print(f"Switch to Rouvy now and keep it in front. Starting in {delay} s...")
        for i in range(delay, 0, -1):
            print(f"  {i}...", flush=True)
            await asyncio.sleep(1)
    reader = ScreenReader(cfg)
    for n in await reader.ensure_layout(wait=10):
        print(f"Layout: {n}")
    for m, r in reader.regions.items():
        print(f"  {m:10s} box: left {r['left']}, top {r['top']}, {r['width']} x {r['height']}")
    units = UnitsWatcher(cfg, every=2.0)
    print(f"Saving crops to {DEBUG_DIR} every 5 s (*_raw.png = what it sees, *_ocr.png = what OCR gets)")
    if "heart_rate" not in reader.active:
        print("Heart rate: not calibrated (optional).")
    print()
    end = time.perf_counter() + seconds
    next_save = 0.0
    while time.perf_counter() < end:
        if time.perf_counter() >= next_save:
            reader.save_debug()          # refreshed during the test, not just at start
            next_save = time.perf_counter() + 5.0
        await units.maybe_check(reader)
        vals = await reader.read_all()
        raw = "  ".join(f"{m}='{reader.last_raw[m].strip()}'" for m in reader.active)
        got = "  ".join(f"{m}={vals[m]}" for m in reader.active)
        used = ",".join(f"{m}:{getattr(reader, 'variant_pref', {}).get(m, '-')}" for m in reader.active)
        print(f"{got}  units={units_label(cfg)}    [raw: {raw}]  [image: {used}]  {reader.last_ms:.0f} ms")
        await asyncio.sleep(0.5)


# --------------------------------------------------------------------------
# Calibration UI
# --------------------------------------------------------------------------

def cmd_calibrate(cfg: dict, delay: int) -> None:
    import mss
    import tkinter as tk
    from PIL import Image, ImageTk

    mac_check_screen_permission()
    if delay > 0:
        print(f"Switch to Rouvy now (ride screen with numbers showing). Capturing in {delay} s...")
        for i in range(delay, 0, -1):
            print(f"  {i}...", flush=True)
            time.sleep(1)

    with new_mss() as sct:
        mon_idx = int(cfg.get("monitor", 1))
        if mon_idx >= len(sct.monitors):
            mon_idx = 1
        mon = sct.monitors[mon_idx]
        shot = sct.grab(mon)
        img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
        if img.size != (mon["width"], mon["height"]):
            # Retina Macs capture at 2x; boxes are stored in screen points.
            img = img.resize((mon["width"], mon["height"]), Image.LANCZOS)

    root = tk.Tk()
    if IS_MAC:
        # Borderless windows can't take key presses on macOS; use fullscreen.
        root.geometry(f"{mon['width']}x{mon['height']}+{mon['left']}+{mon['top']}")
        root.attributes("-fullscreen", True)
    else:
        root.overrideredirect(True)
        root.geometry(f"{mon['width']}x{mon['height']}+{mon['left']}+{mon['top']}")
    root.attributes("-topmost", True)
    # If Windows display scaling makes this window a different size (in its own
    # coordinates) than the capture, show the screenshot at the window's size and
    # convert the boxes back to capture coordinates when saving.
    root.update_idletasks()
    win_w = root.winfo_width() if root.winfo_width() > 1 else mon["width"]
    win_h = root.winfo_height() if root.winfo_height() > 1 else mon["height"]
    kx, ky = mon["width"] / win_w, mon["height"] / win_h
    if abs(kx - 1) > 0.02 or abs(ky - 1) > 0.02:
        print(f"Display scaling detected (x{kx:.2f}); converting box coordinates.")
        img = img.resize((win_w, win_h), Image.LANCZOS)
    else:
        kx = ky = 1.0
    canvas = tk.Canvas(root, width=img.width, height=img.height,
                       highlightthickness=0, cursor="crosshair")
    canvas.pack()
    tkimg = ImageTk.PhotoImage(img)
    canvas.create_image(0, 0, image=tkimg, anchor="nw")

    order = list(ALL_METRICS)   # heart rate is optional (S to skip); it's logged, and broadcast only if enabled
    colors = {"power": "#ff3b30", "cadence": "#34c759", "speed": "#0a84ff", "heart_rate": "#ff9f0a"}
    labels = {"power": "POWER", "cadence": "CADENCE", "speed": "SPEED", "heart_rate": "HEART RATE"}
    state = {"i": 0, "start": None, "rect": None, "boxes": {}}
    banner_bg = canvas.create_rectangle(0, 0, mon["width"], 44, fill="black", stipple="gray50")
    banner = canvas.create_text(mon["width"] // 2, 22, fill="white",
                                font=("Segoe UI", 16, "bold"), text="")

    def update_banner():
        if state["i"] < len(order):
            m = order[state["i"]]
            skip = "  |  S = skip (optional)" if m in OPTIONAL else ""
            canvas.itemconfig(banner, text=(
                f"Drag a box around the {labels[m]} number (no icons or labels). "
                f"Backspace = redo previous{skip}  |  Esc = cancel"))
        else:
            canvas.itemconfig(banner, text="Done. Enter = save  |  Backspace = redo  |  Esc = cancel")
        canvas.tag_raise(banner_bg)
        canvas.tag_raise(banner)

    def on_down(e):
        if state["i"] >= len(order):
            return
        state["start"] = (e.x, e.y)
        m = order[state["i"]]
        state["rect"] = canvas.create_rectangle(e.x, e.y, e.x, e.y, outline=colors[m], width=3)

    def on_drag(e):
        if state["rect"] is not None:
            x0, y0 = state["start"]
            canvas.coords(state["rect"], x0, y0, e.x, e.y)

    def on_up(e):
        if state["rect"] is None:
            return
        x0, y0 = state["start"]
        x1, y1 = e.x, e.y
        l, t, r, b = min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)
        if r - l < 8 or b - t < 8:
            canvas.delete(state["rect"])
            state["rect"] = None
            return
        m = order[state["i"]]
        tag = canvas.create_text(l + 4, t - 4, anchor="sw", fill=colors[m],
                                 font=("Segoe UI", 12, "bold"), text=labels[m])
        state["boxes"][m] = ((l, t, r, b), state["rect"], tag)
        state["rect"] = None
        state["i"] += 1
        update_banner()

    def on_back(e=None):
        if state["i"] == 0:
            return
        state["i"] -= 1
        m = order[state["i"]]
        if m in state["boxes"]:
            _, rid, tid = state["boxes"].pop(m)
            canvas.delete(rid)
            canvas.delete(tid)
        update_banner()

    def on_skip(e=None):
        if state["i"] < len(order) and order[state["i"]] in OPTIONAL:
            state["i"] += 1
            update_banner()

    result = {"ok": False}

    def on_enter(e=None):
        if state["i"] >= len(order):
            result["ok"] = True
            root.destroy()

    canvas.bind("<ButtonPress-1>", on_down)
    canvas.bind("<B1-Motion>", on_drag)
    canvas.bind("<ButtonRelease-1>", on_up)
    root.bind("<BackSpace>", on_back)
    root.bind("<Return>", on_enter)
    root.bind("<s>", on_skip)
    root.bind("<S>", on_skip)
    root.bind("<Escape>", lambda e: root.destroy())
    update_banner()
    root.focus_force()
    root.mainloop()

    if not result["ok"]:
        print("Calibration cancelled; nothing saved.")
        return

    regions = {}
    for m, ((l, t, r, b), _, _) in state["boxes"].items():
        regions[m] = {"left": int(mon["left"] + l * kx), "top": int(mon["top"] + t * ky),
                      "width": int((r - l) * kx), "height": int((b - t) * ky)}
    cfg["regions"] = regions
    cfg["monitor"] = mon_idx
    save_config(cfg)
    print(f"Saved regions to {CONFIG_PATH}.")
    try:
        asyncio.run(quick_check(cfg))
    except Exception as e:
        print(f"(Couldn't run the reading check: {e})")
    print("Next: run test-ocr.bat during a ride to watch the readings live.")


async def cmd_autodetect(cfg: dict, delay: int) -> None:
    if delay > 0:
        print(f"Switch to Rouvy now (ride screen with numbers showing). Looking in {delay} s...")
        for i in range(delay, 0, -1):
            print(f"  {i}...", flush=True)
            await asyncio.sleep(1)
    cfg["regions"] = {}
    reader = ScreenReader(cfg)
    ok, notes = await reader.autodetect()
    for n in notes:
        print(f"  {n}")
    if not ok:
        print("\nCouldn't find all the numbers. Make sure a Rouvy ride is on screen with the\n"
              "dashboard visible, then try again, or use calibrate to mark them by hand.")
        return
    print(f"Saved boxes to {CONFIG_PATH}.")
    await quick_check(cfg)


async def quick_check(cfg: dict) -> None:
    reader = ScreenReader(cfg)
    reader.save_debug()
    await UnitsWatcher(cfg).maybe_check(reader, force=True)
    vals = await reader.read_all()
    u = "km/h" if is_kmh(cfg) else "mph"
    print("\nReading check (should match the screen right now):")
    print(f"  Power:   {vals['power']}  W     (read as '{reader.last_raw['power'].strip()}')")
    print(f"  Cadence: {vals['cadence']}  rpm   (read as '{reader.last_raw['cadence'].strip()}')")
    print(f"  Speed:   {vals['speed']}  {u}   (read as '{reader.last_raw['speed'].strip()}')")
    if "heart_rate" in vals:
        print(f"  Heart:   {vals['heart_rate']}  bpm   (read as '{reader.last_raw['heart_rate'].strip()}')")
    print(f"  Units:   {units_label(cfg)}   (label read as '{reader.last_raw.get('units', '').strip()}')")
    sizes = ", ".join(f"{m} {reader.grab(m).size[0]}x{reader.grab(m).size[1]}" for m in reader.active)
    print(f"  Capture: {sizes} pixels")
    if any(reader.last_raw.get(m) == "<blank>" for m in reader.active):
        print("  Some boxes captured a blank image. On a Mac this usually means Screen Recording\n"
              "  permission isn't active yet: quit Terminal (Cmd+Q), reopen it, and try again.")
    print(f"If any are wrong or None, run calibrate again with tighter boxes. Crops are in {DEBUG_DIR}.")


# --------------------------------------------------------------------------
# Entry point
# --------------------------------------------------------------------------

def ensure_requirements() -> None:
    """After an update, install any new libraries listed in requirements.txt.
    Only runs inside the app's own .venv, and only when the file changed."""
    import hashlib
    import subprocess
    req = APP_DIR / ("requirements-mac.txt" if IS_MAC else "requirements.txt")
    if not req.exists() or sys.prefix == getattr(sys, "base_prefix", sys.prefix):
        return
    digest = hashlib.sha256(req.read_bytes()).hexdigest()
    stamp = Path(sys.prefix) / "trainer_bridge_requirements.sha256"
    if stamp.exists() and stamp.read_text().strip() == digest:
        return
    print("Installing updated libraries (one time after an update)...")
    r = subprocess.run([sys.executable, "-m", "pip", "install", "-q", "-r", str(req)])
    if r.returncode != 0:
        print("Library install failed. Run setup.bat and check the error.")
        sys.exit(1)
    stamp.write_text(digest)
    print("Done.\n")


def main() -> None:
    ensure_requirements()
    set_dpi_aware()
    ap = argparse.ArgumentParser(description="Trainer Bridge: Rouvy screen -> Bluetooth sensors")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("calibrate", help="mark where power/cadence/speed are on screen")
    c.add_argument("--delay", type=int, default=5, help="seconds before screenshot")
    c.add_argument("--monitor", type=int, help="monitor number (1 = primary)")
    c.add_argument("--units", choices=["auto", "mph", "kmh"], help="speed units (saved; default auto)")
    t = sub.add_parser("test-ocr", help="print readings without Bluetooth")
    t.add_argument("--seconds", type=float, default=30)
    t.add_argument("--delay", type=int, default=5, help="seconds to switch to Rouvy first")
    t.add_argument("--units", choices=["auto", "mph", "kmh"])
    t.add_argument("--monitor", type=int, help="screen number Rouvy is on (saved)")
    sub.add_parser("simulate", help="broadcast fake data to test pairing")
    sub.add_parser("ant-check", help="check that the ANT+ stick is usable")
    sub.add_parser("monitors", help="list screens and their numbers")
    dg = sub.add_parser("diag", help="save what the app captures + screen/scaling info")
    dg.add_argument("--delay", type=int, default=5)
    a = sub.add_parser("autodetect", help="find Rouvy's numbers automatically (replaces calibrate)")
    a.add_argument("--delay", type=int, default=5, help="seconds to switch to Rouvy first")
    a.add_argument("--monitor", type=int, help="screen number Rouvy is on (saved)")
    sub.add_parser("ocr-selftest", help="read a generated '245' image (no screen needed)")
    dc = sub.add_parser("dircon-check", help="read-only test of the trainer's Wahoo Direct Connect")
    dc.add_argument("--host", help="trainer IP (found automatically if omitted)")
    dc.add_argument("--name", help="pick the trainer whose name contains this, e.g. 50A4")
    dc.add_argument("--pick", action="store_true", help="ignore the saved trainer and choose again")
    dc.add_argument("--seconds", type=float, default=30)
    r = sub.add_parser("run", help="read Rouvy and broadcast")
    for p in (r, sub.choices["simulate"]):
        p.add_argument("--mode", choices=["cps_csc", "cps_only", "ftms"])
        p.add_argument("--units", choices=["auto", "mph", "kmh"])
        p.add_argument("--monitor", type=int, help="screen number Rouvy is on (saved)")
        p.add_argument("--no-hr", action="store_true", help="don't broadcast heart rate")
        p.add_argument("--output", choices=["ble", "ant", "both", "relay"],
                       help="Bluetooth, ANT+ stick, both, or relay to a Mac")
        p.add_argument("--relay-host", help="Mac IP address for --output relay (saved)")
    args = ap.parse_args()

    cfg = load_config()
    if not CONFIG_PATH.exists():
        save_config(cfg)

    if getattr(args, "units", None):
        cfg["speed_units"] = args.units
    try:
        if args.cmd != "calibrate":
            apply_monitor(cfg, getattr(args, "monitor", None))
        if args.cmd == "monitors":
            list_monitors()
        elif args.cmd == "diag":
            cmd_diag(cfg, args.delay)
        elif args.cmd == "calibrate":
            if args.monitor:
                cfg["monitor"] = args.monitor
            cmd_calibrate(cfg, args.delay)
        elif args.cmd == "autodetect":
            asyncio.run(cmd_autodetect(cfg, args.delay))
        elif args.cmd == "dircon-check":
            import dircon

            def remember(t):
                saved_cfg = load_config()
                saved_cfg["trainer"] = t
                save_config(saved_cfg)
            dircon.check(args.host, args.seconds, name=args.name,
                         saved=None if args.pick else cfg.get("trainer"), on_pick=remember)
        elif args.cmd == "ocr-selftest":
            from PIL import Image, ImageDraw, ImageFont
            img = Image.new("RGB", (240, 100), (30, 30, 50))
            d = ImageDraw.Draw(img)
            try:
                font = ImageFont.load_default(size=64)
            except TypeError:
                font = ImageFont.load_default()
            d.text((20, 10), "245", fill=(255, 255, 255), font=font)
            reader = object.__new__(ScreenReader)
            reader.cfg = cfg
            if IS_MAC:
                reader.mac_ocr = MacOcr()
            else:
                from winrt.windows.media.ocr import OcrEngine
                from winrt.windows.globalization import Language
                reader.engine = OcrEngine.try_create_from_language(Language("en-US"))
            txt = asyncio.run(reader.ocr(preprocess(img)))
            print(f"OCR self-test read: '{txt}'  (expected 245)")
        elif args.cmd == "ant-check":
            from ant_output import find_stick
            desc, problem = find_stick()
            print(f"ANT+ stick ready: {desc}" if desc else f"ANT+ stick problem: {problem}")
        elif args.cmd == "test-ocr":
            asyncio.run(cmd_test_ocr(cfg, args.seconds, args.delay))
        elif args.cmd in ("simulate", "run"):
            if getattr(args, "mode", None):
                cfg["mode"] = args.mode
            if getattr(args, "no_hr", False):
                cfg["broadcast_hr"] = False
            if getattr(args, "output", None):
                cfg["output"] = args.output
            if getattr(args, "relay_host", None):
                cfg["relay_host"] = args.relay_host
                saved = load_config()          # remember only the host, not this run's flags
                saved["relay_host"] = args.relay_host
                save_config(saved)
            asyncio.run(cmd_run(cfg, simulate=(args.cmd == "simulate")))
    except KeyboardInterrupt:
        print("\nStopped.")
    except RuntimeError as e:
        print(f"\nError: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()
