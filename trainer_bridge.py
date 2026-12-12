"""
Trainer Bridge
--------------
Reads power, cadence and speed off the Rouvy screen (Windows OCR) and
re-broadcasts them as standard Bluetooth LE sensors that a Garmin Edge
(or any head unit) can pair with:

  * Cycling Power Service (0x1818)  -> power + cadence
  * Cycling Speed & Cadence (0x1816) -> speed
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

APP_DIR = Path(__file__).resolve().parent
CONFIG_PATH = APP_DIR / "config.json"
DEBUG_DIR = APP_DIR / "debug"

DEFAULT_CONFIG = {
    "monitor": 1,                # mss monitor index: 1 = primary display
    "regions": {},               # filled in by `calibrate`
    "speed_units": "mph",        # what Rouvy shows: "mph" or "kmh"
    "mode": "cps_csc",           # "cps_csc", "cps_only", or "ftms"
    "cps_include_crank": True,   # cadence inside the power meter
    "cps_include_wheel": False,  # speed inside the power meter (some units use it)
    "csc_include_crank": False,  # cadence inside the speed sensor too
    "wheel_circumference_mm": 2096,
    "ocr_hz": 4,
    "notify_hz": 2,
    "stale_seconds": 3.0,        # no good read for this long -> send zeros
    "binarize": True,
    # Speed limits are in mph; they're converted automatically for km/h.
    "limits": {"power": [0, 2500], "cadence": [0, 220], "speed": [0, 80]},
    "max_jump": {"power": 900, "cadence": 70, "speed": 15},
}

METRICS = ("power", "cadence", "speed")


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
        json.dump(cfg, f, indent=2)


def is_kmh(cfg: dict) -> bool:
    return str(cfg.get("speed_units", "mph")).lower().replace("/", "") in ("kmh", "kph", "km")


def make_filters(cfg: dict) -> dict:
    out = {}
    for m in METRICS:
        lo, hi = cfg["limits"][m]
        jump = cfg["max_jump"][m]
        if m == "speed" and is_kmh(cfg):
            lo, hi, jump = lo * 1.609344, hi * 1.609344, jump * 1.609344
        out[m] = MetricFilter(lo, hi, jump)
    return out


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
    ",": ".", " ": "",
})
_NUM_RE = re.compile(r"\d+(?:\.\d+)?")


def parse_number(text: str, metric: str) -> float | None:
    if not text:
        return None
    t = text.strip().translate(_CHAR_FIX)
    nums = _NUM_RE.findall(t)
    if not nums:
        return None
    # Prefer the longest number (units like "W" or "rpm" stay out of it).
    s = max(nums, key=len)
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
    value: float | None = None
    last_good: float = 0.0
    pending: float | None = None

    def push(self, v: float | None, now: float) -> None:
        if v is None or not (self.lo <= v <= self.hi):
            return
        if self.value is not None and abs(v - self.value) > self.max_jump:
            # Big jump: only accept if the next frame agrees (kills OCR glitches).
            if self.pending is not None and abs(v - self.pending) <= max(3.0, 0.1 * abs(v)):
                self.pending = None
            else:
                self.pending = v
                return
        else:
            self.pending = None
        self.value = v
        self.last_good = now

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


def u16(x: int) -> uuid.UUID:
    return uuid.UUID(f"0000{x:04x}-0000-1000-8000-00805f9b34fb")


# --------------------------------------------------------------------------
# Screen capture + Windows OCR
# --------------------------------------------------------------------------

class ScreenReader:
    def __init__(self, cfg: dict):
        import mss
        from winrt.windows.media.ocr import OcrEngine
        from winrt.windows.globalization import Language

        self.cfg = cfg
        self.sct = mss.mss()
        engine = OcrEngine.try_create_from_language(Language("en-US"))
        if engine is None:
            engine = OcrEngine.try_create_from_user_profile_languages()
        if engine is None:
            raise RuntimeError(
                "Windows OCR is not available. Install an English language pack "
                "(Settings > Time & language > Language) and try again.")
        self.engine = engine
        self.regions = cfg.get("regions") or {}
        missing = [m for m in METRICS if m not in self.regions]
        if missing:
            raise RuntimeError(f"No screen region for {missing}. Run calibrate first.")
        self.last_raw: dict[str, str] = {}
        self.last_ms = 0.0

    def grab(self, metric: str):
        from PIL import Image
        r = self.regions[metric]
        shot = self.sct.grab({"left": r["left"], "top": r["top"],
                              "width": r["width"], "height": r["height"]})
        return Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")

    async def ocr(self, img) -> str:
        from winrt.windows.graphics.imaging import (
            SoftwareBitmap, BitmapPixelFormat, BitmapAlphaMode)
        rgba = img.convert("RGBA")
        data = rgba.tobytes("raw", "BGRA")
        bmp = SoftwareBitmap.create_copy_from_buffer(
            data, BitmapPixelFormat.BGRA8, rgba.width, rgba.height,
            BitmapAlphaMode.PREMULTIPLIED)
        res = await self.engine.recognize_async(bmp)
        return res.text or ""

    async def read_all(self) -> dict[str, float | None]:
        t0 = time.perf_counter()
        out: dict[str, float | None] = {}
        for m in METRICS:
            try:
                img = preprocess(self.grab(m), self.cfg.get("binarize", True))
                txt = await self.ocr(img)
            except Exception as e:  # keep going; a single bad frame is fine
                txt = f"<err {e}>"
            self.last_raw[m] = txt
            out[m] = parse_number(txt, m)
        self.last_ms = (time.perf_counter() - t0) * 1000
        return out

    def save_debug(self) -> None:
        DEBUG_DIR.mkdir(exist_ok=True)
        for m in METRICS:
            raw = self.grab(m)
            raw.save(DEBUG_DIR / f"{m}_raw.png")
            preprocess(raw, self.cfg.get("binarize", True)).save(DEBUG_DIR / f"{m}_ocr.png")


# --------------------------------------------------------------------------
# Bluetooth LE peripheral (Windows GattServiceProvider)
# --------------------------------------------------------------------------

class BlePeripheral:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.providers = []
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

    # -- helpers --
    async def _service(self, name: str, uuid16: int):
        from winrt.windows.devices.bluetooth.genericattributeprofile import GattServiceProvider
        from winrt.windows.devices.bluetooth import BluetoothError
        res = await GattServiceProvider.create_async(u16(uuid16))
        if res.error != BluetoothError.SUCCESS:
            raise RuntimeError(f"Couldn't create {name} service: {res.error.name}")
        prov = res.service_provider
        self.providers.append((name, prov))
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

    def advertise(self) -> None:
        from winrt.windows.devices.bluetooth.genericattributeprofile import (
            GattServiceProviderAdvertisingParameters)
        for name, prov in self.providers:
            params = GattServiceProviderAdvertisingParameters()
            params.is_connectable = True
            params.is_discoverable = True

            def on_status(sender, args, name=name):
                st = args.status.name
                err = args.error.name if args.error is not None else ""
                self.adv_status[name] = st if err in ("", "SUCCESS") else f"{st}/{err}"

            prov.add_advertisement_status_changed(on_status)
            try:
                prov.start_advertising(params)
            except TypeError:
                prov.start_advertising_with_parameters(params)
            self.adv_status[name] = "starting"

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


def status_line(cfg, live, ble, extra="") -> str:
    u = "km/h" if is_kmh(cfg) else "mph"
    parts = [f"P {live.power:4.0f} W", f"C {live.cadence:3.0f} rpm", f"S {live.speed_native:5.1f} {u}"]
    if ble is not None:
        if cfg["mode"] == "ftms":
            parts.append(f"Edge: {'connected' if ble.clients('ftms_data') else 'waiting'}")
        else:
            parts.append(f"Power: {'connected' if ble.clients('cps_meas') else 'waiting'}")
            if cfg["mode"] == "cps_csc":
                parts.append(f"Speed: {'connected' if ble.clients('csc_meas') else 'waiting'}")
    if extra:
        parts.append(extra)
    return " | ".join(parts)


async def cmd_run(cfg: dict, simulate: bool = False) -> None:
    live = Live()
    reader = None if simulate else ScreenReader(cfg)
    ble = BlePeripheral(cfg)
    await ble.start()
    ble.advertise()
    print(f"Broadcasting ({cfg['mode']}). On the Edge: Sensors > Add Sensor > search.")
    print("Ctrl+C to stop.\n")

    filters = make_filters(cfg)
    bc = asyncio.create_task(broadcaster(ble, cfg, live))
    period = 1.0 / max(1.0, float(cfg.get("ocr_hz", 4)))
    t_start = time.perf_counter()
    last_print = 0.0
    try:
        while True:
            t0 = time.perf_counter()
            if simulate:
                t = t0 - t_start
                live.power = 200 + 40 * math.sin(t / 10)
                live.cadence = 90 + 5 * math.sin(t / 7)
                live.speed_native = 32.0 if is_kmh(cfg) else 20.0
                extra = "SIMULATED"
            else:
                vals = await reader.read_all()
                now = time.perf_counter()
                for m in METRICS:
                    filters[m].push(vals[m], now)
                stale = float(cfg.get("stale_seconds", 3.0))
                live.power = filters["power"].get(now, stale)
                live.cadence = filters["cadence"].get(now, stale)
                live.speed_native = filters["speed"].get(now, stale)
                extra = f"OCR {reader.last_ms:3.0f} ms"
            if t0 - last_print > 0.5:
                print("\r" + status_line(cfg, live, ble, extra).ljust(110), end="", flush=True)
                last_print = t0
            await asyncio.sleep(max(0.0, period - (time.perf_counter() - t0)))
    finally:
        bc.cancel()
        ble.stop()


async def cmd_test_ocr(cfg: dict, seconds: float) -> None:
    reader = ScreenReader(cfg)
    reader.save_debug()
    print(f"Saved crops to {DEBUG_DIR} (*_raw.png = what it sees, *_ocr.png = what OCR gets)\n")
    end = time.perf_counter() + seconds
    while time.perf_counter() < end:
        vals = await reader.read_all()
        raw = "  ".join(f"{m}='{reader.last_raw[m].strip()}'" for m in METRICS)
        got = "  ".join(f"{m}={vals[m]}" for m in METRICS)
        print(f"{got}    [raw: {raw}]  {reader.last_ms:.0f} ms")
        await asyncio.sleep(0.5)


# --------------------------------------------------------------------------
# Calibration UI
# --------------------------------------------------------------------------

def cmd_calibrate(cfg: dict, delay: int) -> None:
    import mss
    import tkinter as tk
    from PIL import Image, ImageTk

    if delay > 0:
        print(f"Switch to Rouvy now (ride screen with numbers showing). Capturing in {delay} s...")
        for i in range(delay, 0, -1):
            print(f"  {i}...", flush=True)
            time.sleep(1)

    with mss.mss() as sct:
        mon_idx = int(cfg.get("monitor", 1))
        if mon_idx >= len(sct.monitors):
            mon_idx = 1
        mon = sct.monitors[mon_idx]
        shot = sct.grab(mon)
        img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")

    root = tk.Tk()
    root.overrideredirect(True)
    root.geometry(f"{mon['width']}x{mon['height']}+{mon['left']}+{mon['top']}")
    root.attributes("-topmost", True)
    canvas = tk.Canvas(root, width=mon["width"], height=mon["height"],
                       highlightthickness=0, cursor="crosshair")
    canvas.pack()
    tkimg = ImageTk.PhotoImage(img)
    canvas.create_image(0, 0, image=tkimg, anchor="nw")

    order = list(METRICS)
    colors = {"power": "#ff3b30", "cadence": "#34c759", "speed": "#0a84ff"}
    labels = {"power": "POWER", "cadence": "CADENCE", "speed": "SPEED"}
    state = {"i": 0, "start": None, "rect": None, "boxes": {}}
    banner_bg = canvas.create_rectangle(0, 0, mon["width"], 44, fill="black", stipple="gray50")
    banner = canvas.create_text(mon["width"] // 2, 22, fill="white",
                                font=("Segoe UI", 16, "bold"), text="")

    def update_banner():
        if state["i"] < len(order):
            m = order[state["i"]]
            canvas.itemconfig(banner, text=(
                f"Drag a box around the {labels[m]} number only (digits, a little margin). "
                f"Backspace = redo previous  |  Esc = cancel"))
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
    root.bind("<Escape>", lambda e: root.destroy())
    update_banner()
    root.focus_force()
    root.mainloop()

    if not result["ok"]:
        print("Calibration cancelled; nothing saved.")
        return

    regions = {}
    for m, ((l, t, r, b), _, _) in state["boxes"].items():
        regions[m] = {"left": int(mon["left"] + l), "top": int(mon["top"] + t),
                      "width": int(r - l), "height": int(b - t)}
    cfg["regions"] = regions
    cfg["monitor"] = mon_idx
    save_config(cfg)
    print(f"Saved regions to {CONFIG_PATH}.")
    try:
        asyncio.run(quick_check(cfg))
    except Exception as e:
        print(f"(Couldn't run the reading check: {e})")
    print("Next: run test-ocr.bat during a ride to watch the readings live.")


async def quick_check(cfg: dict) -> None:
    reader = ScreenReader(cfg)
    reader.save_debug()
    vals = await reader.read_all()
    u = "km/h" if is_kmh(cfg) else "mph"
    print("\nReading check (should match the screen right now):")
    print(f"  Power:   {vals['power']}  W     (read as '{reader.last_raw['power'].strip()}')")
    print(f"  Cadence: {vals['cadence']}  rpm   (read as '{reader.last_raw['cadence'].strip()}')")
    print(f"  Speed:   {vals['speed']}  {u}   (read as '{reader.last_raw['speed'].strip()}')")
    print(f"If any are wrong or None, run calibrate again with tighter boxes. Crops are in {DEBUG_DIR}.")


# --------------------------------------------------------------------------
# Entry point
# --------------------------------------------------------------------------

def main() -> None:
    set_dpi_aware()
    ap = argparse.ArgumentParser(description="Trainer Bridge: Rouvy screen -> Bluetooth sensors")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("calibrate", help="mark where power/cadence/speed are on screen")
    c.add_argument("--delay", type=int, default=5, help="seconds before screenshot")
    c.add_argument("--monitor", type=int, help="monitor number (1 = primary)")
    c.add_argument("--units", choices=["mph", "kmh"], help="speed units Rouvy shows (saved)")
    t = sub.add_parser("test-ocr", help="print readings without Bluetooth")
    t.add_argument("--seconds", type=float, default=30)
    t.add_argument("--units", choices=["mph", "kmh"])
    sub.add_parser("simulate", help="broadcast fake data to test pairing")
    r = sub.add_parser("run", help="read Rouvy and broadcast")
    for p in (r, sub.choices["simulate"]):
        p.add_argument("--mode", choices=["cps_csc", "cps_only", "ftms"])
        p.add_argument("--units", choices=["mph", "kmh"])
    args = ap.parse_args()

    cfg = load_config()
    if not CONFIG_PATH.exists():
        save_config(cfg)

    if getattr(args, "units", None):
        cfg["speed_units"] = args.units
    try:
        if args.cmd == "calibrate":
            if args.monitor:
                cfg["monitor"] = args.monitor
            cmd_calibrate(cfg, args.delay)
        elif args.cmd == "test-ocr":
            asyncio.run(cmd_test_ocr(cfg, args.seconds))
        elif args.cmd in ("simulate", "run"):
            if getattr(args, "mode", None):
                cfg["mode"] = args.mode
            asyncio.run(cmd_run(cfg, simulate=(args.cmd == "simulate")))
    except KeyboardInterrupt:
        print("\nStopped.")
    except RuntimeError as e:
        print(f"\nError: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()
