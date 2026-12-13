"""
ANT+ output for Trainer Bridge.

Broadcasts three standard ANT+ sensors from a USB ANT+ stick:
  * Bicycle Power   (device type 11)  -> power + cadence
  * Bike Speed      (device type 123) -> speed (wheel revolutions)
  * Heart Rate      (device type 120) -> heart rate (only if calibrated)

Needs a Dynastream-compatible stick (ANTUSB2 0FCF:1008 or ANTUSB-m 0FCF:1009,
which covers Garmin, Wahoo and most generic sticks) running the WinUSB driver
(install once with Zadig; see README).
"""

from __future__ import annotations

import logging
import threading
import time

# openant warns on exit that it can't "re-attach the kernel driver". That only
# exists on Linux; on Windows and macOS the message is harmless noise.
logging.getLogger("openant.base.driver").setLevel(logging.ERROR)

ANT_VID = 0x0FCF
ANT_PIDS = {0x1008: "ANTUSB2", 0x1009: "ANTUSB-m"}

RF_FREQ = 57          # 2457 MHz, the ANT+ frequency
MANUFACTURER_ID = 255  # "development" ID from the ANT+ spec
MODEL_NUMBER = 1
HW_REV = 1
SW_REV = 10


def _patch_usb_backend() -> None:
    """Make pyusb (used by openant) find libusb on Windows via libusb-package."""
    import usb.core
    if getattr(usb.core.find, "_tb_patched", False):
        return
    try:
        import libusb_package
        backend = libusb_package.get_libusb1_backend()
    except Exception:
        backend = None
    if backend is None:
        return
    orig = usb.core.find

    def find(*args, **kwargs):
        kwargs.setdefault("backend", backend)
        return orig(*args, **kwargs)

    find._tb_patched = True
    usb.core.find = find


def find_stick() -> tuple[str | None, str]:
    """Return (description, problem). description is None if no stick usable."""
    try:
        _patch_usb_backend()
        import usb.core
    except Exception as e:
        return None, f"USB libraries not installed ({e}). Run setup.bat."
    try:
        for pid, name in ANT_PIDS.items():
            dev = usb.core.find(idVendor=ANT_VID, idProduct=pid)
            if dev is not None:
                try:
                    dev.set_configuration()
                except Exception as e:
                    msg = str(e)
                    if "Access denied" in msg or "not supported" in msg.lower() or "NotImplemented" in msg:
                        return None, (f"Found {name} ({ANT_VID:04X}:{pid:04X}) but Windows isn't "
                                      "letting this app use it. Install the WinUSB driver with Zadig "
                                      "(see README), then unplug and replug the stick.")
                    # "Resource busy" etc. usually means another app holds it.
                    if "busy" in msg.lower():
                        return None, (f"Found {name} but another app is using it "
                                      "(Zwift, Garmin Express, Rouvy?). Close it and retry.")
                try:
                    import usb.util
                    usb.util.dispose_resources(dev)
                except Exception:
                    pass
                return f"{name} ({ANT_VID:04X}:{pid:04X})", ""
    except Exception as e:
        msg = str(e)
        if "No backend" in msg:
            return None, "libusb backend not found. Run setup.bat again."
        return None, f"USB error: {msg}"
    return None, ("No ANT+ stick found. Plug it in. If it is plugged in, Windows may be using "
                  "a different driver: install WinUSB with Zadig (see README).")


class _Rev:
    """Cumulative revolutions + last event time (1/1024 s) from a rate."""

    def __init__(self, rev_mask: int):
        self.mask = rev_mask
        self.revs = 0.0
        self.whole = 0
        self.ticks = 0
        self.last = time.perf_counter()

    def step(self, rate_rps: float) -> None:
        now = time.perf_counter()
        dt = now - self.last
        self.last = now
        if rate_rps <= 0 or dt <= 0:
            return
        self.revs += rate_rps * dt
        w = int(self.revs)
        if w != self.whole:
            event_time = now - (self.revs - w) / rate_rps
            self.ticks = int(event_time * 1024) & 0xFFFF
            self.whole = w

    @property
    def count(self) -> int:
        return self.whole & self.mask


def manufacturer_page() -> list[int]:
    return [0x50, 0xFF, 0xFF, HW_REV,
            MANUFACTURER_ID & 0xFF, MANUFACTURER_ID >> 8,
            MODEL_NUMBER & 0xFF, MODEL_NUMBER >> 8]


def product_page(serial: int) -> list[int]:
    return [0x51, 0xFF, 0xFF, SW_REV,
            serial & 0xFF, (serial >> 8) & 0xFF, (serial >> 16) & 0xFF, (serial >> 24) & 0xFF]


class PowerProfile:
    """ANT+ Bicycle Power, page 0x10 (standard power-only) + common pages."""
    device_type, trans_type, period, name = 11, 5, 8182, "Power"

    def __init__(self, live, cfg, device_id: int):
        self.live, self.cfg, self.device_id = live, cfg, device_id
        self.n = 0
        self.event = 0
        self.accum = 0

    def next_page(self) -> list[int]:
        self.n += 1
        if self.n % 61 == 30:
            return manufacturer_page()
        if self.n % 61 == 60:
            return product_page(self.device_id)
        p = max(0, min(65535, int(round(self.live.power))))
        cad = int(round(self.live.cadence))
        cad = cad if 0 <= cad <= 254 else 0xFF
        self.event = (self.event + 1) & 0xFF
        self.accum = (self.accum + p) & 0xFFFF
        return [0x10, self.event, 0xFF, cad,
                self.accum & 0xFF, self.accum >> 8, p & 0xFF, p >> 8]


class SpeedProfile:
    """ANT+ Bike Speed Sensor, page 0 with toggle bit."""
    device_type, trans_type, period, name = 123, 1, 8118, "Speed"

    def __init__(self, live, cfg, device_id: int, kmh_fn):
        self.live, self.cfg, self.device_id = live, cfg, device_id
        self.kmh_fn = kmh_fn
        self.rev = _Rev(0xFFFF)
        self.n = 0

    def next_page(self) -> list[int]:
        circ = self.cfg.get("wheel_circumference_mm", 2096) / 1000.0
        kmh = self.kmh_fn(self.live.speed_native)
        self.rev.step((kmh / 3.6) / circ if circ > 0 else 0)
        toggle = 0x80 if (self.n // 4) % 2 else 0x00
        self.n += 1
        return [0x00 | toggle, 0xFF, 0xFF, 0xFF,
                self.rev.ticks & 0xFF, self.rev.ticks >> 8,
                self.rev.count & 0xFF, self.rev.count >> 8]


class HeartRateProfile:
    """ANT+ Heart Rate, page 0 with toggle bit."""
    device_type, trans_type, period, name = 120, 1, 8070, "Heart Rate"

    def __init__(self, live, cfg, device_id: int):
        self.live, self.cfg, self.device_id = live, cfg, device_id
        self.beats = _Rev(0xFF)
        self.n = 0

    def next_page(self) -> list[int]:
        hr = self.live.heart_rate
        self.beats.step(hr / 60.0 if hr > 0 else 0)
        toggle = 0x80 if (self.n // 4) % 2 else 0x00
        self.n += 1
        bpm = max(0, min(255, int(round(hr)))) if hr > 0 else 0  # 0 = invalid
        return [0x00 | toggle, 0xFF, 0xFF, 0xFF,
                self.beats.ticks & 0xFF, self.beats.ticks >> 8,
                self.beats.count & 0xFF, bpm]


class AntOutput:
    def __init__(self, cfg: dict, live, kmh_fn, heart_rate: bool):
        self.cfg = cfg
        self.live = live
        self.kmh_fn = kmh_fn
        self.heart_rate = heart_rate
        self.node = None
        self.thread: threading.Thread | None = None
        self.profiles = []
        self.stick = ""
        self.error = ""
        self.sent = 0

    def device_ids(self) -> dict:
        """Stable per-install ANT+ device numbers, saved in config.json."""
        import random
        ids = self.cfg.setdefault("ant_device_ids", {})
        for k in ("power", "speed", "heart_rate"):
            if not ids.get(k):
                ids[k] = random.randint(1000, 65000)
        return ids

    def start(self) -> None:
        desc, problem = find_stick()
        if desc is None:
            raise RuntimeError(problem)
        self.stick = desc
        _patch_usb_backend()
        from openant.easy.node import Node
        from openant.easy.channel import Channel
        from openant.devices import ANTPLUS_NETWORK_KEY

        ids = self.device_ids()
        self.profiles = [PowerProfile(self.live, self.cfg, ids["power"]),
                         SpeedProfile(self.live, self.cfg, ids["speed"], self.kmh_fn)]
        if self.heart_rate:
            self.profiles.append(HeartRateProfile(self.live, self.cfg, ids["heart_rate"]))

        self.node = Node()
        self.node.set_network_key(0x00, ANTPLUS_NETWORK_KEY)
        for prof in self.profiles:
            ch = self.node.new_channel(Channel.Type.BIDIRECTIONAL_TRANSMIT, 0x00)

            def on_tx(_data, prof=prof, ch=ch):
                try:
                    ch.send_broadcast_data(prof.next_page())
                    self.sent += 1
                except Exception as e:
                    self.error = str(e)

            ch.on_broadcast_tx_data = on_tx
            ch.set_id(prof.device_id, prof.device_type, prof.trans_type)
            ch.set_period(prof.period)
            ch.set_rf_freq(RF_FREQ)
            ch.open()
            ch.send_broadcast_data(prof.next_page())  # prime the first message
            print(f"[ant] {prof.name}: device #{prof.device_id} broadcasting")

        self.thread = threading.Thread(target=self._run, name="ant", daemon=True)
        self.thread.start()

    def _run(self) -> None:
        try:
            self.node.start()
        except Exception as e:
            self.error = str(e)

    def stop(self) -> None:
        if self.node is not None:
            try:
                self.node.stop()
            except Exception:
                pass

    def status(self) -> str:
        if self.error:
            return f"ANT: error ({self.error[:40]})"
        return f"ANT: on ({self.sent} msgs)"
