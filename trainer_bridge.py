"""
Trainer Bridge (speed only, macOS)
----------------------------------
Reads Rouvy's speed off the Mac's screen and broadcasts it as a standard
Bluetooth speed sensor (Cycling Speed & Cadence, 0x1816) that a Garmin Edge
can pair with. Power and cadence come from your trainer directly.

Commands:
  python trainer_bridge.py run         read Rouvy's speed and broadcast it
  python trainer_bridge.py simulate    broadcast a fake 20 mph (pairing test)
  python trainer_bridge.py check       find the speed on screen and print readings
  python trainer_bridge.py monitors    list screens (for --monitor)
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import math
import re
import shutil
import struct
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
CONFIG_PATH = APP_DIR / "config.json"
DEBUG_DIR = APP_DIR / "debug"
LOG_DIR = APP_DIR / "logs"
NAME = "TrainerBridge"
MPH_TO_KMH = 1.609344

DEFAULT_CONFIG = {
    "monitor": 1,                 # screen Rouvy is on (1 = main display)
    "speed_box": None,            # found automatically
    "units_box": None,            # where the MI/H or KM/H label is (found automatically)
    "speed_units": "auto",        # "auto" (read the label), "mph" or "kmh"
    "wheel_circumference_mm": 2096,
    "read_hz": 4,                 # screen reads per second
    "send_hz": 4,                 # Bluetooth updates per second
    "stale_seconds": 3.0,         # no good reading for this long -> send 0
    "redetect_seconds": 10.0,     # no good reading for this long -> find the speed again
    "max_mph": 80,
    "max_jump_mph": 15,           # bigger changes must repeat on the next read
    "log_rides": True,
    "log_keep_days": 30,
}


# --------------------------------------------------------------------------
# Config
# --------------------------------------------------------------------------

def load_config() -> dict:
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    if CONFIG_PATH.exists():
        try:
            user = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        except Exception:
            user = {}
        for k in cfg:
            if k in user:
                cfg[k] = user[k]
        # Older versions saved boxes for every number under "regions".
        if not cfg["speed_box"] and isinstance(user.get("regions"), dict):
            cfg["speed_box"] = user["regions"].get("speed")
    return cfg


def save_config(cfg: dict) -> None:
    CONFIG_PATH.write_text(json.dumps({k: cfg[k] for k in DEFAULT_CONFIG}, indent=2), encoding="utf-8")


def remember(**values) -> None:
    """Save a few settings without saving anything else from this run."""
    saved = load_config()
    saved.update(values)
    save_config(saved)


# --------------------------------------------------------------------------
# Units
# --------------------------------------------------------------------------

def parse_units(text: str) -> str | None:
    t = (text or "").upper().replace(" ", "").replace("0", "O")
    if "KM" in t or "KPH" in t:
        return "kmh"
    if any(x in t for x in ("MI", "ML", "M1", "M|", "MPH")):
        return "mph"
    return None


class Units:
    """mph or km/h. In auto mode, follows the label under Rouvy's speed and
    switches only after two reads in a row agree."""

    def __init__(self, cfg: dict):
        fixed = str(cfg.get("speed_units", "auto")).lower().replace("/", "")
        self.auto = fixed not in ("mph", "kmh", "kph")
        self.value = "kmh" if fixed in ("kmh", "kph") else "mph"
        self.seen = False          # auto: label read at least once
        self.candidate: str | None = None

    def update(self, reading: str | None) -> bool:
        """Feed a label reading. Returns True if the units changed."""
        if not self.auto or reading is None:
            return False
        if not self.seen or reading == self.candidate:
            changed = reading != self.value
            self.value, self.seen, self.candidate = reading, True, reading
            return changed
        self.candidate = reading
        return False

    @property
    def label(self) -> str:
        u = "km/h" if self.value == "kmh" else "mph"
        if self.auto:
            u += " (auto)" if self.seen else " (auto, label not read yet)"
        return u

    def to_kmh(self, v: float) -> float:
        return v if self.value == "kmh" else v * MPH_TO_KMH

    def from_mph(self, mph: float) -> float:
        return mph * MPH_TO_KMH if self.value == "kmh" else mph


# --------------------------------------------------------------------------
# Reading the speed number
# --------------------------------------------------------------------------

_FIX = str.maketrans({"O": "0", "o": "0", "D": "0", "Q": "0",
                      "l": "1", "I": "1", "|": "1", "i": "1", "!": "1",
                      ",": ".", "S": "5", "s": "5", "B": "8"})
_LOOK = "0-9OoDQlIi|!SsB"
# Rouvy's speedometer icon gets read as a symbol glued to the number: "(23.8", "@21.7".
_ICON = re.compile(r"(?<!\S)[(\[{<@©®°•*~'\"`^_-]+(?=[" + _LOOK + "])")


def parse_speed(text: str) -> float | None:
    """The speed in an OCR'd box, e.g. '23.8' -> 23.8. Rouvy always shows one
    decimal, so a dropped decimal point is put back ('238' -> 23.8)."""
    if not text or text.lstrip().startswith("<"):        # "<blank>", "<err ...>"
        return None
    text = _ICON.sub("", text)
    toks = text.split()
    for i, tok in enumerate(toks):
        m = re.match(r"^[" + _LOOK + r"][" + _LOOK + r".,]*", tok)
        if not m or not any(c.isdigit() for c in tok):
            continue
        core = m.group(0)
        # Look-alikes between the number and more letters belong to a misread unit.
        tail = re.search(r"(?<=[0-9])[lIi|!]+$", core)
        if tail and len(tok) > len(core):
            core = core[:-len(tail.group(0))]
        num = re.search(r"\d+(?:\.\d+)?", core.translate(_FIX))
        if not num:
            continue
        s = num.group(0)
        if "." not in s:
            nxt = toks[i + 1] if i + 1 < len(toks) else ""
            if len(nxt) == 1 and nxt.isdigit():        # "23 8": dot read as a space
                s = f"{s}.{nxt}"
            elif len(s) >= 2:                          # "238": dot not read at all
                s = f"{s[:-1]}.{s[-1]}"
        return float(s)
    return None


@dataclass
class SpeedFilter:
    """Rejects impossible readings and one-frame glitches."""
    hi: float
    max_jump: float
    value: float | None = None
    last_good: float = 0.0
    pending: float | None = None

    def push(self, v: float | None, now: float) -> str:
        """Returns "" if accepted (or nothing to do), else why it was held back."""
        if v is None:
            return ""
        if not 0 <= v <= self.hi:
            return f"out of range ({v:g})"
        if self.value is not None and abs(v - self.value) > self.max_jump:
            if self.pending is None or abs(v - self.pending) > max(1.0, 0.1 * v):
                self.pending = v
                return f"held: big jump ({v:g} after {self.value:g})"
        self.pending = None
        self.value, self.last_good = v, now
        return ""

    def get(self, now: float, stale: float) -> float:
        if self.value is None or now - self.last_good > stale:
            return 0.0
        return self.value


# --------------------------------------------------------------------------
# Finding the speed on screen
# --------------------------------------------------------------------------

_NUMLIKE = re.compile(r"^[" + _LOOK + r"][" + _LOOK + r".,]*$")
_UNIT_LABEL = re.compile(r"(MI|KM|M1|Ml)\s*/\s*H|MPH|KPH|KM/H", re.I)


def find_speed(tokens: list[dict]) -> tuple[dict | None, dict | None, list[str]]:
    """Find Rouvy's speed among OCR word boxes (dicts with text, x, y, w, h in
    screen points, top-left origin). Returns (speed_box, units_box, notes)."""
    notes = []
    nums = []
    for t in tokens:
        core = _ICON.sub("", t["text"].strip())
        if core and _NUMLIKE.match(core) and any(c.isdigit() for c in core):
            nums.append(dict(t, core=core,
                             one_decimal=bool(re.fullmatch(r"\d{1,3}[.,]\d", core.translate(_FIX)))))
    if not nums:
        return None, None, ["no numbers found"]

    speed, label = None, None
    for lab in [t for t in tokens if _UNIT_LABEL.search(t["text"])]:
        lx = lab["x"] + lab["w"] / 2
        above = [n for n in nums if n["y"] + n["h"] <= lab["y"] + lab["h"] * 0.5
                 and abs((n["x"] + n["w"] / 2) - lx) < max(n["w"], lab["w"])
                 and lab["y"] - (n["y"] + n["h"]) < 2 * n["h"]]
        if above:
            speed = min(above, key=lambda n: lab["y"] - (n["y"] + n["h"]))
            label = lab
            notes.append(f"speed: found above its '{lab['text'].strip()}' label")
            break
    if speed is None:
        # Rouvy shows speed with one decimal (23.8); distance has more (10.56).
        decs = [n for n in nums if n["one_decimal"]]
        if decs:
            speed = max(decs, key=lambda n: n["h"])
            notes.append("speed: found as the number with one decimal (no MI/H or KM/H label read)")
    if speed is None:
        return None, None, notes + ["couldn't find a speed number"]

    h = speed["h"]
    x0, x1 = speed["x"] - 0.3 * h, speed["x"] + speed["w"] + 0.8 * h   # room for one more digit
    y0, y1 = speed["y"] - 0.1 * h, speed["y"] + h
    for o in tokens:   # stop above any small label under the number
        if o is speed or o["h"] >= 0.6 * h:
            continue
        if o["x"] < speed["x"] + speed["w"] and o["x"] + o["w"] > speed["x"] and y0 + 0.4 * h < o["y"] < y1:
            y1 = o["y"] - 1
    speed_box = {"left": int(round(x0)), "top": int(round(y0)),
                 "width": int(round(x1 - x0)), "height": int(round(y1 - y0))}
    if label is not None:
        p = 0.4 * label["h"]
        units_box = {"left": int(label["x"] - p), "top": int(label["y"] - p),
                     "width": int(label["w"] + 2 * p), "height": int(label["h"] + 2 * p)}
    else:
        units_box = units_box_below(speed_box)
    return speed_box, units_box, notes


def units_box_below(r: dict) -> dict:
    pad = int(r["width"] * 0.15)
    return {"left": r["left"] - pad, "top": r["top"] + int(r["height"] * 0.9),
            "width": r["width"] + 2 * pad, "height": max(10, int(r["height"] * 0.8))}


# --------------------------------------------------------------------------
# Screen capture and Apple Vision text recognition
# --------------------------------------------------------------------------

def new_mss():
    import mss
    return mss.MSS() if hasattr(mss, "MSS") else mss.mss()


def list_monitors() -> None:
    with new_mss() as sct:
        mons = sct.monitors[1:]
    print("Screens (use the number with --monitor):")
    for i, m in enumerate(mons, 1):
        tag = "  (main)" if m["left"] == 0 and m["top"] == 0 else ""
        print(f"  {i}: {m['width']} x {m['height']} at ({m['left']}, {m['top']}){tag}")


def apply_monitor(cfg: dict, n: int | None) -> None:
    """Switch screens. The saved position belongs to the old screen, so it's cleared."""
    if not n:
        return
    with new_mss() as sct:
        count = len(sct.monitors) - 1
    if not 1 <= n <= count:
        raise RuntimeError(f"There's no screen {n}; this Mac has {count}. Run: bash mac-monitors.command")
    if int(cfg.get("monitor", 1)) != n:
        cfg["speed_box"] = cfg["units_box"] = None
        print(f"Using screen {n}. The speed will be found again on that screen.")
    cfg["monitor"] = n
    remember(monitor=n, speed_box=cfg["speed_box"], units_box=cfg["units_box"])


def check_screen_permission() -> None:
    """Without permission, macOS shows apps only the wallpaper."""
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


class VisionOcr:
    """Apple Vision text recognition (built into macOS)."""

    def __init__(self):
        import Vision
        self.Vision = Vision

    def boxes(self, img) -> list[dict]:
        """Words found in a PIL image: text plus a box in image pixels (top-left origin)."""
        import objc
        from Foundation import NSData
        W, H = img.size
        with objc.autorelease_pool():
            buf = io.BytesIO()
            img.convert("RGB").save(buf, format="PNG")
            b = buf.getvalue()
            req = self.Vision.VNRecognizeTextRequest.alloc().init()
            req.setRecognitionLevel_(self.Vision.VNRequestTextRecognitionLevelAccurate)
            req.setUsesLanguageCorrection_(False)
            handler = self.Vision.VNImageRequestHandler.alloc().initWithData_options_(
                NSData.dataWithBytes_length_(b, len(b)), None)
            res = handler.performRequests_error_([req], None)
            ok = res[0] if isinstance(res, tuple) else res
            if not ok:
                err = res[1] if isinstance(res, tuple) and len(res) > 1 else None
                raise RuntimeError(f"text recognition failed: {err}")
            out = []
            for obs in (req.results() or []):
                cands = obs.topCandidates_(1)
                if not (cands and len(cands)):
                    continue
                bb = obs.boundingBox()
                out.append({"text": str(cands[0].string()),
                            "x": bb.origin.x * W, "y": (1 - bb.origin.y - bb.size.height) * H,
                            "w": bb.size.width * W, "h": bb.size.height * H})
            return out

    def read(self, img) -> str:
        """All text in the image, biggest first (the live number is the biggest)."""
        return " ".join(t["text"] for t in sorted(self.boxes(img), key=lambda t: -t["h"]))


def otsu_threshold(a) -> int:
    import numpy as np
    hist = np.bincount(a.ravel(), minlength=256).astype(float)
    total, sum_all = a.size, float(np.dot(np.arange(256), hist))
    w_b = sum_b = 0.0
    best, best_t = -1.0, 127
    for t in range(256):
        w_b += hist[t]
        if w_b == 0:
            continue
        w_f = total - w_b
        if w_f == 0:
            break
        sum_b += t * hist[t]
        between = w_b * w_f * (sum_b / w_b - (sum_all - sum_b) / w_f) ** 2
        if between > best:
            best, best_t = between, t
    return best_t


def prepare(img, variant: str = "clean"):
    """A crop made easy to read: big, dark text on white, with a margin."""
    from PIL import Image, ImageOps
    import numpy as np
    if variant == "raw":
        return ImageOps.expand(img.convert("RGB"), border=16, fill=(0, 0, 0))
    g = img.convert("L")
    scale = max(1.0, min(5.0, 90.0 / max(1, g.height)))     # text about 90 px tall
    if scale > 1.0:
        g = g.resize((int(g.width * scale), int(g.height * scale)), Image.LANCZOS)
    g = ImageOps.autocontrast(g, cutoff=1)
    a = np.asarray(g)
    if variant == "clean":
        t = otsu_threshold(a)
        a = np.where(a > t, 255, 0).astype("uint8")
    if a.mean() < 128:                  # light text on dark: flip it
        a = 255 - a
    return ImageOps.expand(Image.fromarray(a), border=24, fill=255)


def white_text_mask(img):
    """Keep Rouvy's white dashboard text (bright, not colorful) as black on white."""
    import numpy as np
    from PIL import Image
    a = np.asarray(img.convert("RGB")).astype(np.int16)
    mn, mx = a.min(axis=2), a.max(axis=2)
    keep = (mn >= 170) & ((mx - mn) < 70)
    return Image.fromarray(np.where(keep, 0, 255).astype("uint8")).convert("RGB")


def is_blank(img) -> bool:
    import numpy as np
    return float(np.asarray(img.convert("L")).std()) < 8.0


class Screen:
    VARIANTS = ("clean", "gray", "raw")

    def __init__(self, cfg: dict, ocr=None, sct=None):
        self.cfg = cfg
        if ocr is None:
            check_screen_permission()
            ocr = VisionOcr()
        self.ocr = ocr
        self.sct = sct or new_mss()
        self.variant = "clean"
        self.last_img = None

    def monitor(self) -> dict:
        mons = self.sct.monitors
        return mons[max(1, min(int(self.cfg.get("monitor", 1)), len(mons) - 1))]

    def grab(self, r: dict):
        from PIL import Image
        v = self.sct.monitors[0]                      # keep the box on screen
        left, top = max(r["left"], v["left"]), max(r["top"], v["top"])
        right = min(r["left"] + r["width"], v["left"] + v["width"])
        bottom = min(r["top"] + r["height"], v["top"] + v["height"])
        shot = self.sct.grab({"left": left, "top": top,
                              "width": max(1, right - left), "height": max(1, bottom - top)})
        return Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")

    def detect(self, save_debug: bool = False) -> tuple[dict | None, dict | None, list[str]]:
        """Look for the speed: Rouvy's dashboard is in the lower-left of the
        screen; if it isn't there, look at the whole screen."""
        mon = self.monitor()
        lower_left = {"left": mon["left"], "top": mon["top"] + mon["height"] // 2,
                      "width": mon["width"] // 2, "height": mon["height"] - mon["height"] // 2}
        notes = []
        for area in (lower_left, mon):
            img = self.grab(area)
            if save_debug:
                DEBUG_DIR.mkdir(exist_ok=True)
                img.save(DEBUG_DIR / ("detect_lower_left.png" if area is lower_left else "detect_screen.png"))
            if is_blank(img):
                return None, None, ["the screen capture is blank (Screen Recording permission?)"]
            scale = img.width / area["width"]           # 2 on Retina screens
            tokens = []
            for version in (img, white_text_mask(img)):
                for t in self.ocr.boxes(version):
                    tokens.append({"text": t["text"],
                                   "x": area["left"] + t["x"] / scale, "y": area["top"] + t["y"] / scale,
                                   "w": t["w"] / scale, "h": t["h"] / scale})
            box, ubox, notes = find_speed(tokens)
            if box:
                return box, ubox, notes
        return None, None, notes

    def read_speed(self, box: dict) -> tuple[float | None, str]:
        """(speed, raw text). Tries a few image versions; remembers what works."""
        img = self.grab(box)
        self.last_img = img
        if is_blank(img):
            return None, "<blank>"
        order = [self.variant] + [v for v in self.VARIANTS if v != self.variant]
        first = ""
        for i, name in enumerate(order):
            txt = self.ocr.read(prepare(img, name))
            if i == 0:
                first = txt
            v = parse_speed(txt)
            if v is not None:
                self.variant = name
                return v, txt
        return None, first

    def read_units(self, box: dict | None) -> tuple[str | None, str]:
        if not box:
            return None, ""
        try:
            txt = self.ocr.read(prepare(self.grab(box), "clean"))
        except Exception as e:
            return None, f"<err {e}>"
        return parse_units(txt), txt


# --------------------------------------------------------------------------
# Ride log
# --------------------------------------------------------------------------

class RideLog:
    """CSV per ride (4 rows a second) for comparing with the Rouvy and Garmin
    files, plus images of readings that were rejected or unreadable."""

    COLS = ["time_utc", "unix", "t", "units", "ocr_ms", "speed_raw", "speed_read", "speed_sent", "note"]

    def __init__(self, cfg: dict):
        self.enabled = bool(cfg.get("log_rides", True))
        if not self.enabled:
            return
        LOG_DIR.mkdir(exist_ok=True)
        cutoff = time.time() - int(cfg.get("log_keep_days", 30)) * 86400
        for p in LOG_DIR.iterdir():
            try:
                if p.stat().st_mtime < cutoff:
                    shutil.rmtree(p) if p.is_dir() else p.unlink()
            except Exception:
                pass
        stamp = datetime.now().strftime("%Y-%m-%d_%H%M%S")
        self.path = LOG_DIR / f"ride_{stamp}.csv"
        self.snap_dir = LOG_DIR / f"ride_{stamp}_snapshots"
        self.snaps = 0
        self.f = open(self.path, "w", newline="", encoding="utf-8")
        self.w = csv.writer(self.f)
        self.w.writerow(self.COLS)
        self.t0 = time.time()
        self.last_flush = 0.0

    def row(self, units: str, ocr_ms: float, raw: str, read, sent: float, note: str) -> None:
        if not self.enabled:
            return
        now = time.time()
        self.w.writerow([datetime.fromtimestamp(now, timezone.utc).isoformat(timespec="milliseconds"),
                         round(now, 3), round(now - self.t0, 2), units, round(ocr_ms),
                         (raw or "").replace("\n", " ").strip(), "" if read is None else read,
                         round(sent, 2), note])
        if now - self.last_flush > 1.0:
            self.f.flush()
            self.last_flush = now

    def snapshot(self, img, why: str) -> None:
        if not self.enabled or img is None or self.snaps >= 100:
            return
        try:
            self.snap_dir.mkdir(exist_ok=True)
            safe = re.sub(r"[^A-Za-z0-9]+", "-", why)[:40].strip("-")
            img.save(self.snap_dir / f"{time.time() - self.t0:08.2f}s_{safe}.png")
            self.snaps += 1
        except Exception:
            pass

    def close(self) -> None:
        if self.enabled:
            try:
                self.f.close()
            except Exception:
                pass


# --------------------------------------------------------------------------
# Screen reading loop (runs in a background thread)
# --------------------------------------------------------------------------

class State:
    def __init__(self):
        self.speed_kmh = 0.0      # what gets broadcast
        self.speed = 0.0          # same, in the screen's units
        self.units = "mph"
        self.status = "starting"
        self.ocr_ms = 0.0
        self.error = ""
        self.log_path = ""


class SpeedReader:
    """Keeps the speed box up to date and turns screen reads into a speed."""

    def __init__(self, cfg: dict, screen: Screen, log: RideLog | None = None):
        self.cfg, self.screen, self.log = cfg, screen, log
        self.units = Units(cfg)
        self.box = cfg.get("speed_box")
        self.units_box = cfg.get("units_box") or (units_box_below(self.box) if self.box else None)
        self.filter = self.new_filter()
        self.last_ok = time.perf_counter()
        self.last_detect = 0.0
        self.next_units = 0.0
        self.note = ""

    def new_filter(self) -> SpeedFilter:
        return SpeedFilter(self.units.from_mph(float(self.cfg["max_mph"])),
                           self.units.from_mph(float(self.cfg["max_jump_mph"])))

    def detect(self) -> list[str]:
        self.last_detect = time.perf_counter()
        box, ubox, notes = self.screen.detect()
        if box:
            self.box, self.units_box = box, ubox
            self.cfg["speed_box"], self.cfg["units_box"] = box, ubox
            remember(speed_box=box, units_box=ubox)
            self.last_ok = time.perf_counter()
        return notes

    def step(self, state: State) -> None:
        """One read: find the speed if needed, read it, filter it, log it."""
        now = time.perf_counter()
        if not self.box:
            if now - self.last_detect >= 2.0:
                notes = self.detect()
                state.status = ("found the speed: " + "; ".join(notes)) if self.box else \
                    "looking for Rouvy's speed (start a ride, keep Rouvy visible): " + "; ".join(notes)
                if self.box:
                    self.note = "found the speed on screen"
            if not self.box:
                state.speed = state.speed_kmh = 0.0
                return

        if self.units.auto and now >= self.next_units:
            u, _ = self.screen.read_units(self.units_box)
            if self.units.update(u):
                self.filter = self.new_filter()
                self.note = f"units changed to {self.units.value}"
            self.next_units = now + (5.0 if (u is not None and u == self.units.value) else 1.0)

        t0 = time.perf_counter()
        try:
            v, raw = self.screen.read_speed(self.box)
        except Exception as e:
            v, raw = None, f"<err {e}>"
        state.ocr_ms = (time.perf_counter() - t0) * 1000

        notes = [self.note] if self.note else []
        self.note = ""
        why = self.filter.push(v, now)
        if why:
            notes.append(why)
            if self.log:
                self.log.snapshot(self.screen.last_img, why)
        elif v is None and raw != "<blank>":
            what = "unreadable" if raw else "nothing read"
            notes.append(what)
            if self.log:
                self.log.snapshot(self.screen.last_img, what)
        if v is not None and not why:
            self.last_ok = now

        state.speed = self.filter.get(now, float(self.cfg["stale_seconds"]))
        state.speed_kmh = self.units.to_kmh(state.speed)
        state.units = self.units.label

        redetect = float(self.cfg["redetect_seconds"])
        if now - self.last_ok > redetect and now - self.last_detect > redetect:
            old = self.box
            self.detect()
            if self.box != old:
                notes.append("speed moved on screen; found it again")
            state.status = "no speed readings; looked for it again"
        else:
            state.status = "reading"
        if self.log:
            self.log.row(self.units.value, state.ocr_ms, raw, v, state.speed, "; ".join(notes))


def reader_thread(cfg: dict, state: State, stop: threading.Event) -> None:
    log = None
    try:
        screen = Screen(cfg)
        log = RideLog(cfg)
        state.log_path = str(getattr(log, "path", ""))
        reader = SpeedReader(cfg, screen, log)
        period = 1.0 / max(1.0, float(cfg["read_hz"]))
        while not stop.is_set():
            t0 = time.perf_counter()
            reader.step(state)
            stop.wait(max(0.0, period - (time.perf_counter() - t0)))
    except Exception as e:
        state.error = str(e)
    finally:
        if log:
            log.close()


# --------------------------------------------------------------------------
# Bluetooth speed sensor (CoreBluetooth)
# --------------------------------------------------------------------------

class WheelCounter:
    """Turns a speed into cumulative wheel revolutions + last-revolution time,
    which is what a Bluetooth speed sensor reports."""

    def __init__(self, circumference_m: float, ticks_per_sec: int = 1024):
        self.circ = circumference_m
        self.tps = ticks_per_sec
        self.revs = 0.0
        self.count = 0
        self.event_ticks = 0

    def update(self, speed_kmh: float, now: float, dt: float) -> None:
        rate = (speed_kmh / 3.6) / self.circ          # revolutions per second
        if rate <= 0 or dt <= 0:
            return
        self.revs += rate * dt
        whole = int(self.revs)
        if whole != self.count:
            self.event_ticks = int((now - (self.revs - whole) / rate) * self.tps) & 0xFFFF
            self.count = whole


def csc_measurement(wheel: WheelCounter) -> bytes:
    """CSC Measurement (0x2A5B): flags 0x01 = wheel data, uint32 revs, uint16 time (1/1024 s)."""
    return struct.pack("<BIH", 0x01, wheel.count & 0xFFFFFFFF, wheel.event_ticks)


def run_sensor(get_speed_kmh, status_line, circumference_m: float, send_hz: float) -> None:
    """Advertise a Bluetooth speed sensor and send get_speed_kmh() until Ctrl+C."""
    import objc
    from Foundation import NSObject, NSData, NSTimer
    from PyObjCTools import AppHelper
    import CoreBluetooth as CB

    def cbuuid(x):
        return CB.CBUUID.UUIDWithString_(f"{x:04X}")

    def nsdata(b):
        return NSData.dataWithBytes_length_(b, len(b))

    class SpeedSensor(NSObject, protocols=[objc.protocolNamed("CBPeripheralManagerDelegate")]):

        def init(self):
            self = objc.super(SpeedSensor, self).init()
            if self is None:
                return None
            self.wheel = WheelCounter(circumference_m)
            self.subs = 0
            self.sent = 0
            self.last = time.perf_counter()
            self.last_print = 0.0
            self.pm = CB.CBPeripheralManager.alloc().initWithDelegate_queue_(self, None)
            return self

        def peripheralManagerDidUpdateState_(self, pm):
            st = pm.state()
            if st == CB.CBManagerStatePoweredOn:
                R, N = CB.CBCharacteristicPropertyRead, CB.CBCharacteristicPropertyNotify
                W, I = CB.CBCharacteristicPropertyWrite, CB.CBCharacteristicPropertyIndicate
                rd = CB.CBAttributePermissionsReadable
                self.meas = CB.CBMutableCharacteristic.alloc().initWithType_properties_value_permissions_(
                    cbuuid(0x2A5B), N, None, rd)
                # SC Control Point: the Edge won't connect to a speed sensor without it.
                self.cp = CB.CBMutableCharacteristic.alloc().initWithType_properties_value_permissions_(
                    cbuuid(0x2A55), W | I, None, rd | CB.CBAttributePermissionsWriteable)
                feature = CB.CBMutableCharacteristic.alloc().initWithType_properties_value_permissions_(
                    cbuuid(0x2A5C), R, nsdata((0x01).to_bytes(2, "little")), rd)    # wheel data
                location = CB.CBMutableCharacteristic.alloc().initWithType_properties_value_permissions_(
                    cbuuid(0x2A5D), R, nsdata(bytes([13])), rd)                     # rear hub
                svc = CB.CBMutableService.alloc().initWithType_primary_(cbuuid(0x1816), True)
                svc.setCharacteristics_([self.meas, feature, location, self.cp])
                pm.addService_(svc)
            elif st == CB.CBManagerStateUnauthorized:
                print("Bluetooth permission denied. System Settings > Privacy & Security > "
                      "Bluetooth: allow Terminal, then quit and reopen Terminal.")
                AppHelper.stopEventLoop()
            elif st == CB.CBManagerStatePoweredOff:
                print("Bluetooth is off. Turn it on in Control Center.")

        def peripheralManager_didAddService_error_(self, pm, service, error):
            if error is not None:
                print(f"Could not add the speed sensor: {error}")
                AppHelper.stopEventLoop()
                return
            pm.startAdvertising_({CB.CBAdvertisementDataLocalNameKey: NAME,
                                  CB.CBAdvertisementDataServiceUUIDsKey: [cbuuid(0x1816)]})

        def peripheralManagerDidStartAdvertising_error_(self, pm, error):
            if error is not None:
                print(f"Bluetooth advertising failed: {error}")
                AppHelper.stopEventLoop()
                return
            print(f"Broadcasting speed sensor '{NAME}'. On the Edge: Sensors > Add Sensor > "
                  "Search All (it shows as a speed sensor). Ctrl+C to stop.\n")
            NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
                1.0 / send_hz, self, "tick:", None, True)

        def peripheralManager_central_didSubscribeToCharacteristic_(self, pm, central, ch):
            self.subs += 1
            print("\n[ble] head unit connected")

        def peripheralManager_central_didUnsubscribeFromCharacteristic_(self, pm, central, ch):
            self.subs = max(0, self.subs - 1)
            print("\n[ble] head unit disconnected")

        def peripheralManagerIsReadyToUpdateSubscribers_(self, pm):
            pass

        def peripheralManager_didReceiveReadRequest_(self, pm, request):
            pm.respondToRequest_withResult_(request, CB.CBATTErrorSuccess)

        def peripheralManager_didReceiveWriteRequests_(self, pm, requests):
            # Control point writes (e.g. set wheel revolutions): acknowledge, change nothing.
            pm.respondToRequest_withResult_(requests[0], CB.CBATTErrorSuccess)
            for req in requests:
                raw = bytes(req.value() or b"")
                op = raw[0] if raw else 0
                pm.updateValue_forCharacteristic_onSubscribedCentrals_(
                    nsdata(bytes([0x10, op, 0x01])), self.cp, None)

        def tick_(self, timer):
            now = time.perf_counter()
            dt, self.last = now - self.last, now
            try:
                kmh = float(get_speed_kmh())
            except SystemExit:
                AppHelper.stopEventLoop()
                return
            self.wheel.update(kmh, now, dt)
            if self.subs and self.pm.updateValue_forCharacteristic_onSubscribedCentrals_(
                    nsdata(csc_measurement(self.wheel)), self.meas, None):
                self.sent += 1
            if now - self.last_print >= 1.0:
                self.last_print = now
                edge = "Edge connected" if self.subs else "waiting for Edge"
                print("\r" + f"{status_line()} | {edge}".ljust(110), end="", flush=True)

    sensor = SpeedSensor.alloc().init()   # must stay referenced while the loop runs
    try:
        AppHelper.runConsoleEventLoop(installInterrupt=True)
    except KeyboardInterrupt:
        pass
    del sensor


# --------------------------------------------------------------------------
# Commands
# --------------------------------------------------------------------------

def cmd_run(cfg: dict) -> None:
    state, stop = State(), threading.Event()
    print(f"Reading Rouvy's speed on screen {cfg['monitor']}. Keep Rouvy visible.")
    if not cfg.get("speed_box"):
        print("The speed will be found automatically once a Rouvy ride is on screen.")
    threading.Thread(target=reader_thread, args=(cfg, state, stop), daemon=True).start()

    def speed():
        if state.error:
            print(f"\n\nScreen reading stopped: {state.error}")
            raise SystemExit
        return state.speed_kmh

    def line():
        if state.status != "reading":
            return f"Speed {state.speed:5.1f} | {state.status[:70]}"
        return f"Speed {state.speed:5.1f} {state.units} | read in {state.ocr_ms:3.0f} ms"

    try:
        run_sensor(speed, line, cfg["wheel_circumference_mm"] / 1000.0, float(cfg["send_hz"]))
    finally:
        stop.set()
        time.sleep(0.3)
        print("\nStopped." + (f" Ride log: {state.log_path}" if state.log_path else ""))


def cmd_simulate(cfg: dict, mph: float) -> None:
    t0 = time.perf_counter()

    def speed():
        return (mph + 0.5 * math.sin((time.perf_counter() - t0) / 5)) * MPH_TO_KMH

    def line():
        return f"SIMULATED speed {speed() / MPH_TO_KMH:5.1f} mph"

    run_sensor(speed, line, cfg["wheel_circumference_mm"] / 1000.0, float(cfg["send_hz"]))
    print("\nStopped.")


def selftest(ocr) -> bool:
    from PIL import Image, ImageDraw, ImageFont
    img = Image.new("RGB", (300, 110), (30, 30, 50))
    d = ImageDraw.Draw(img)
    try:
        font = ImageFont.load_default(size=72)
    except TypeError:
        font = ImageFont.load_default()
    d.text((20, 10), "23.8", fill=(255, 255, 255), font=font)
    txt = ocr.read(prepare(img))
    v = parse_speed(txt)
    print(f"Text recognition self-test: read '{txt}' -> {v}  ({'OK' if v == 23.8 else 'expected 23.8'})")
    return v == 23.8


def cmd_check(cfg: dict, seconds: float, delay: int) -> None:
    screen = Screen(cfg)
    selftest(screen.ocr)
    if delay > 0:
        print(f"\nSwitch to Rouvy now (a ride with the dashboard showing). Looking in {delay} s...")
        for i in range(delay, 0, -1):
            print(f"  {i}...", flush=True)
            time.sleep(1)
    box, ubox, notes = screen.detect(save_debug=True)
    for n in notes:
        print(f"  {n}")
    if not box:
        print(f"\nCouldn't find the speed. Screenshots of what the app saw are in {DEBUG_DIR}.\n"
              "Make sure a Rouvy ride is on screen and in front, on the screen set with --monitor.")
        return
    cfg["speed_box"], cfg["units_box"] = box, ubox
    remember(speed_box=box, units_box=ubox)
    print(f"  speed box: left {box['left']}, top {box['top']}, {box['width']} x {box['height']} (saved)")
    screen.grab(box).save(DEBUG_DIR / "speed_raw.png")
    if ubox:
        screen.grab(ubox).save(DEBUG_DIR / "units_raw.png")
    units = Units(cfg)
    u, utxt = screen.read_units(ubox)
    units.update(u)
    print(f"  units: {units.label} (label read as '{utxt.strip()}')")
    print(f"\nReading for {seconds:.0f} s (compare with Rouvy):")
    end = time.perf_counter() + seconds
    while time.perf_counter() < end:
        t0 = time.perf_counter()
        v, raw = screen.read_speed(box)
        ms = (time.perf_counter() - t0) * 1000
        shown = "unreadable" if v is None else f"{v:.1f} {units.label.split()[0]}"
        print(f"  {shown:14s} (read as '{raw.strip()}', image: {screen.variant}, {ms:.0f} ms)")
        time.sleep(0.5)
    if screen.last_img is not None:
        prepare(screen.last_img, screen.variant).save(DEBUG_DIR / "speed_ocr.png")
    print(f"\nImages of what the app reads are in {DEBUG_DIR}.")


# --------------------------------------------------------------------------
# Entry point
# --------------------------------------------------------------------------

def ensure_requirements() -> None:
    """After an update, install any changed libraries (only inside the app's own .venv-mac)."""
    req = APP_DIR / "requirements.txt"
    if not req.exists() or sys.prefix == getattr(sys, "base_prefix", sys.prefix):
        return
    digest = hashlib.sha256(req.read_bytes()).hexdigest()
    stamp = Path(sys.prefix) / "trainer_bridge_requirements.sha256"
    if stamp.exists() and stamp.read_text().strip() == digest:
        return
    print("Installing updated libraries (one time after an update)...")
    if subprocess.run([sys.executable, "-m", "pip", "install", "-q", "-r", str(req)]).returncode != 0:
        print("Library install failed. Run: bash mac-setup.command")
        sys.exit(1)
    stamp.write_text(digest)


def main() -> None:
    if sys.platform != "darwin":
        print("Trainer Bridge runs on macOS only.")
        sys.exit(1)
    ensure_requirements()
    ap = argparse.ArgumentParser(description="Trainer Bridge: Rouvy's speed -> Bluetooth speed sensor")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="read Rouvy's speed and broadcast it")
    s = sub.add_parser("simulate", help="broadcast a fake speed (pairing test)")
    s.add_argument("--mph", type=float, default=20.0)
    c = sub.add_parser("check", help="find the speed on screen and print readings")
    c.add_argument("--seconds", type=float, default=20)
    c.add_argument("--delay", type=int, default=5, help="seconds to switch to Rouvy first")
    for p in (r, c):
        p.add_argument("--monitor", type=int, help="screen Rouvy is on, e.g. 2 for a TV (saved)")
        p.add_argument("--units", choices=["auto", "mph", "kmh"], help="speed units (saved; default auto)")
    sub.add_parser("monitors", help="list screens and their numbers")
    args = ap.parse_args()

    cfg = load_config()
    try:
        if getattr(args, "units", None):
            cfg["speed_units"] = args.units
            remember(speed_units=args.units)
        apply_monitor(cfg, getattr(args, "monitor", None))
        if args.cmd == "monitors":
            list_monitors()
        elif args.cmd == "simulate":
            cmd_simulate(cfg, args.mph)
        elif args.cmd == "check":
            cmd_check(cfg, args.seconds, args.delay)
        elif args.cmd == "run":
            cmd_run(cfg)
    except KeyboardInterrupt:
        print("\nStopped.")
    except RuntimeError as e:
        print(f"\nError: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()
