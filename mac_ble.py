"""
Trainer Bridge - Mac Bluetooth sensor

Broadcasts Bluetooth LE sensors from a Mac using CoreBluetooth (the same
Bluetooth stack as iPhone), which head units like the Garmin Edge accept:

  * Cycling Power (0x1818)            -> power + cadence
  * Cycling Speed & Cadence (0x1816)  -> speed
  * Heart Rate (0x180D)               -> heart rate

Modes:
  python3 mac_ble.py run              read Rouvy on this Mac's screen and broadcast
  python3 mac_ble.py simulate         fake data (pairing test)
  python3 mac_ble.py relay            real data sent from the Windows PC
                                      (run.bat --output relay --relay-host <this Mac's IP>)
"""

from __future__ import annotations

import argparse
import json
import math
import socket
import sys
import threading
import time

import objc
from Foundation import NSObject, NSData, NSTimer
from PyObjCTools import AppHelper
import CoreBluetooth as CB

import trainer_bridge as tb
from trainer_bridge import (RevCounter, cps_measurement, csc_measurement,
                            hr_measurement, ftms_indoor_bike_data)

RELAY_PORT = 47800
WHEEL_MM = 2096
NAME = "TrainerBridge"


def cbuuid(x: int):
    return CB.CBUUID.UUIDWithString_(f"{x:04X}")


def nsdata(b: bytes):
    return NSData.dataWithBytes_length_(b, len(b))


class Live:
    def __init__(self):
        self.power = 0.0
        self.cadence = 0.0
        self.speed_kmh = 0.0
        self.heart_rate = 0.0
        self.last_rx = 0.0
        self.source = ""


class Peripheral(NSObject, protocols=[objc.protocolNamed("CBPeripheralManagerDelegate")]):

    def initWithLive_mode_sensors_(self, live, mode, sensors):
        self = objc.super(Peripheral, self).init()
        if self is None:
            return None
        self.live = live
        self.mode = mode
        self.sensors = sensors            # subset of power, speed, hr, ftms
        self.want_hr = "hr" in sensors
        self.sent = {}
        self.dropped = {}
        self.chars = {}
        self.subs = {}
        self.pending = 0
        self.added = 0
        self.advertising = False
        self.wheel = RevCounter(1024, 0xFFFFFFFF)
        self.wheel_cps = RevCounter(2048, 0xFFFFFFFF)   # power service uses 1/2048 s
        self.cps_wheel = "power+speed" in sensors
        self.crank = RevCounter(1024, 0xFFFF)
        self.t0 = time.perf_counter()
        self.last = self.t0
        self.last_print = 0.0
        self.pm = CB.CBPeripheralManager.alloc().initWithDelegate_queue_(self, None)
        return self

    # ---- setup ----
    def peripheralManagerDidUpdateState_(self, pm):
        st = pm.state()
        if st == CB.CBManagerStatePoweredOn:
            print("Bluetooth is on. Adding services...")
            self.addServices()
        elif st == CB.CBManagerStateUnauthorized:
            print("Bluetooth permission denied. Open System Settings > Privacy & Security > "
                  "Bluetooth, allow Terminal, then run this again.")
            AppHelper.stopEventLoop()
        elif st == CB.CBManagerStatePoweredOff:
            print("Bluetooth is off. Turn it on in Control Center.")
        else:
            print(f"Bluetooth state: {st} (waiting)")

    @objc.python_method
    def _char(self, uuid16, props, value=None, writable=False):
        perms = CB.CBAttributePermissionsReadable
        if writable:
            perms = perms | CB.CBAttributePermissionsWriteable
        c = CB.CBMutableCharacteristic.alloc().initWithType_properties_value_permissions_(
            cbuuid(uuid16), props, nsdata(value) if value is not None else None, perms)
        return c

    @objc.python_method
    def addServices(self):
        R, N = CB.CBCharacteristicPropertyRead, CB.CBCharacteristicPropertyNotify
        W, I = CB.CBCharacteristicPropertyWrite, CB.CBCharacteristicPropertyIndicate
        services = []

        if "ftms" in self.sensors:
            ftms = CB.CBMutableService.alloc().initWithType_primary_(cbuuid(0x1826), True)
            self.chars["ftms"] = self._char(0x2AD2, N)
            self.chars["ftms_cp"] = self._char(0x2AD9, W | I, writable=True)
            self.chars["ftms_status"] = self._char(0x2ADA, N)
            ftms.setCharacteristics_([
                # machine features: cadence + power; targets: power + simulation
                self._char(0x2ACC, R, (0x00004002).to_bytes(4, "little") + (0x00002008).to_bytes(4, "little")),
                self.chars["ftms"],
                self._char(0x2AD8, R, (0).to_bytes(2, "little") + (2000).to_bytes(2, "little") + (1).to_bytes(2, "little")),
                self.chars["ftms_status"],
                self.chars["ftms_cp"],
            ])
            services.append(ftms)

        if "power" in self.sensors or self.cps_wheel:
            cps = CB.CBMutableService.alloc().initWithType_primary_(cbuuid(0x1818), True)
            self.chars["cps"] = self._char(0x2A63, N)
            feat = 0x08 | (0x04 if self.cps_wheel else 0)               # crank (+ wheel) data
            cps_chars = [
                self.chars["cps"],
                self._char(0x2A65, R, feat.to_bytes(4, "little")),
                self._char(0x2A5D, R, bytes([13])),
            ]
            if self.cps_wheel:
                # Cycling Power Control Point: required by the spec with wheel data.
                self.chars["cps_cp"] = self._char(0x2A66, W | I, writable=True)
                cps_chars.append(self.chars["cps_cp"])
            cps.setCharacteristics_(cps_chars)
            services.append(cps)

        if "speed" in self.sensors:
            csc = CB.CBMutableService.alloc().initWithType_primary_(cbuuid(0x1816), True)
            self.chars["csc"] = self._char(0x2A5B, N)
            # SC Control Point: required by the spec when wheel data is supported.
            self.chars["csc_cp"] = self._char(0x2A55, W | I, writable=True)
            csc.setCharacteristics_([
                self.chars["csc"],
                self._char(0x2A5C, R, (0x01).to_bytes(2, "little")),   # wheel data supported
                self._char(0x2A5D, R, bytes([13])),
                self.chars["csc_cp"],
            ])
            services.append(csc)

        if self.want_hr:
            hrs = CB.CBMutableService.alloc().initWithType_primary_(cbuuid(0x180D), True)
            self.chars["hr"] = self._char(0x2A37, N)
            hrs.setCharacteristics_([self.chars["hr"], self._char(0x2A38, R, bytes([1]))])
            services.append(hrs)

        self.services = services
        self.pending = len(services)
        for s in services:
            self.pm.addService_(s)

    def peripheralManager_didAddService_error_(self, pm, service, error):
        if error is not None:
            print(f"Could not add service {service.UUID()}: {error}")
            return
        self.added += 1
        print(f"  added {service.UUID()}")
        if self.added == self.pending:
            uuids = [s.UUID() for s in self.services]
            pm.startAdvertising_({
                CB.CBAdvertisementDataLocalNameKey: NAME,
                CB.CBAdvertisementDataServiceUUIDsKey: uuids,
            })

    def peripheralManagerDidStartAdvertising_error_(self, pm, error):
        if error is not None:
            print(f"Advertising failed: {error}")
            return
        self.advertising = True
        print(f"\nAdvertising as '{NAME}'. On the Edge: Sensors > Add Sensor > Search All.")
        print("Ctrl+C to stop.\n")
        NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
            0.25, self, "tick:", None, True)   # 4 updates a second

    # ---- subscriptions ----
    def peripheralManager_central_didSubscribeToCharacteristic_(self, pm, central, ch):
        k = str(ch.UUID())
        self.subs[k] = self.subs.get(k, 0) + 1
        print(f"\n[ble] head unit subscribed to {ch.UUID()}")

    def peripheralManager_central_didUnsubscribeFromCharacteristic_(self, pm, central, ch):
        k = str(ch.UUID())
        self.subs[k] = max(0, self.subs.get(k, 0) - 1)
        print(f"\n[ble] head unit unsubscribed from {ch.UUID()}")

    def peripheralManagerIsReadyToUpdateSubscribers_(self, pm):
        pass  # next tick sends again

    def peripheralManager_didReceiveReadRequest_(self, pm, request):
        print(f"\n[ble] head unit read {request.characteristic().UUID()}")
        pm.respondToRequest_withResult_(request, CB.CBATTErrorSuccess)

    def peripheralManager_didReceiveWriteRequests_(self, pm, requests):
        # Control points (FTMS, speed, power): acknowledge everything, change nothing.
        # Response formats: FTMS 0x80, SC Control Point 0x10, Cycling Power CP 0x20.
        pm.respondToRequest_withResult_(requests[0], CB.CBATTErrorSuccess)
        for req in requests:
            raw = bytes(req.value() or b"")
            op = raw[0] if raw else 0
            uuid = str(req.characteristic().UUID().UUIDString()).upper()
            print(f"\n[ble] head unit wrote {uuid} op=0x{op:02X} (acknowledged)")
            if uuid.endswith("2AD9"):
                self.send("ftms_cp", bytes([0x80, op, 0x01]))
            elif uuid.endswith("2A55"):
                self.send("csc_cp", bytes([0x10, op, 0x01]))
            elif uuid.endswith("2A66"):
                self.send("cps_cp", bytes([0x20, op, 0x01]))

    # ---- data ----
    def tick_(self, timer):
        now = time.perf_counter()
        dt = now - self.last
        self.last = now
        lv = self.live
        if self.mode == "simulate":
            t = now - self.t0
            lv.power = 200 + 40 * math.sin(t / 10)
            lv.cadence = 90 + 5 * math.sin(t / 7)
            lv.speed_kmh = 32.2
            lv.heart_rate = 130 + 10 * math.sin(t / 15)
        elif self.mode == "run":
            sl, cfg = self.screen_live, self.cfg
            lv.power, lv.cadence, lv.heart_rate = sl.power, sl.cadence, sl.heart_rate
            lv.speed_kmh = tb.to_kmh(sl.speed_native, cfg)
            lv.last_rx = self.screen_status.get("updated", 0.0)
            if self.screen_status.get("error"):
                print(f"\n\nScreen reading stopped: {self.screen_status['error']}")
                AppHelper.stopEventLoop()
                return
            if time.time() - lv.last_rx > 3.0:
                lv.power = lv.cadence = lv.speed_kmh = lv.heart_rate = 0.0
        elif time.time() - lv.last_rx > 3.0:
            lv.power = lv.cadence = lv.speed_kmh = lv.heart_rate = 0.0

        circ = WHEEL_MM / 1000.0
        self.wheel.update((lv.speed_kmh / 3.6) / circ, now, dt)
        self.crank.update(lv.cadence / 60.0, now, dt)
        self.wheel_cps.update((lv.speed_kmh / 3.6) / circ, now, dt)

        self.send("cps", cps_measurement(int(lv.power),
                                         self.wheel_cps if self.cps_wheel else None, self.crank))
        self.send("csc", csc_measurement(self.wheel, None))
        self.send("ftms", ftms_indoor_bike_data(lv.speed_kmh, lv.cadence, int(lv.power)))
        if self.want_hr and lv.heart_rate > 0:
            self.send("hr", hr_measurement(lv.heart_rate))

        if now - self.last_print > 1.0:
            self.last_print = now
            subs = sum(self.subs.values())
            sent = sum(self.sent.values())
            dropped = sum(self.dropped.values())
            if self.mode == "run":
                st = self.screen_status
                spd = lv.speed_kmh if tb.is_kmh(self.cfg) else lv.speed_kmh / 1.609344
                line = (f"P {lv.power:4.0f} W | C {lv.cadence:3.0f} rpm | "
                        f"S {spd:5.1f} {st.get('units', '')} | HR {lv.heart_rate:3.0f} | "
                        f"subs {subs} | OCR {st.get('ocr_ms', 0):3.0f} ms")
                print("\r" + line.ljust(120), end="", flush=True)
                return
            src = "SIMULATED" if self.mode == "simulate" else (
                f"relay from {lv.source} ({time.time() - lv.last_rx:.1f}s ago)" if lv.last_rx
                else f"relay: waiting for data on UDP {RELAY_PORT}")
            line = (f"P {lv.power:4.0f} W | C {lv.cadence:3.0f} rpm | "
                    f"S {lv.speed_kmh / 1.609344:5.1f} mph | HR {lv.heart_rate:3.0f} | "
                    f"subs {subs} | sent {sent} dropped {dropped} | {src}")
            print("\r" + line.ljust(120), end="", flush=True)

    @objc.python_method
    def send(self, key, payload: bytes):
        ch = self.chars.get(key)
        if ch is None or not self.subs.get(str(ch.UUID())):
            return
        ok = self.pm.updateValue_forCharacteristic_onSubscribedCentrals_(nsdata(payload), ch, None)
        bucket = self.sent if ok else self.dropped
        bucket[key] = bucket.get(key, 0) + 1


def relay_listener(live: Live) -> None:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("0.0.0.0", RELAY_PORT))
    while True:
        data, addr = sock.recvfrom(2048)
        try:
            m = json.loads(data.decode("utf-8"))
            live.power = float(m.get("power", 0))
            live.cadence = float(m.get("cadence", 0))
            live.speed_kmh = float(m.get("speed_kmh", 0))
            live.heart_rate = float(m.get("hr", 0))
            live.last_rx = time.time()
            live.source = addr[0]
        except Exception:
            pass


def local_ips() -> list[str]:
    ips = set()
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))
        ips.add(s.getsockname()[0])
        s.close()
    except Exception:
        pass
    return sorted(ips) or ["(couldn't detect; see System Settings > Network)"]


def main():
    ap = argparse.ArgumentParser(description="Trainer Bridge Mac Bluetooth sensor")
    ap.add_argument("mode", choices=["run", "simulate", "relay"])
    ap.add_argument("--no-hr", action="store_true", help="don't broadcast heart rate")
    ap.add_argument("--only", choices=["power", "power+speed", "speed", "hr"],
                    help="broadcast just one sensor. Default: power+speed (Garmin Edge uses "
                         "one sensor per device)")
    ap.add_argument("--all", action="store_true",
                    help="advertise power, speed and HR as separate sensors (other head units)")
    ap.add_argument("--monitor", type=int, help="screen number Rouvy is on, e.g. your TV (saved). "
                    "See: bash mac-monitors.command")
    ap.add_argument("--ftms", action="store_true",
                    help="one smart-trainer sensor with power, cadence and speed (plus HR unless --no-hr). "
                    "Garmin Edge does not list it from a Mac; use the default sensor")
    args = ap.parse_args()
    tb.ensure_requirements()
    if args.ftms:
        sensors = {"ftms"} | (set() if args.no_hr else {"hr"})
    elif args.all:
        sensors = {"power", "speed"} | (set() if args.no_hr else {"hr"})
    else:
        sensors = {args.only or "power+speed"}
    print(f"Sensors: {', '.join(sorted(sensors))}")

    live = Live()
    if args.mode == "relay":
        threading.Thread(target=relay_listener, args=(live,), daemon=True).start()
        print(f"Listening for data from the Windows PC on UDP port {RELAY_PORT}.")
        print(f"On Windows run:  run.bat --output relay --relay-host {local_ips()[0]}\n")

    screen_live, screen_status, cfg = None, {}, None
    if args.mode == "run":
        cfg = tb.load_config()
        try:
            tb.apply_monitor(cfg, args.monitor)
        except RuntimeError as e:
            print(f"Error: {e}")
            sys.exit(1)
        print(f"Reading Rouvy on screen {cfg.get('monitor', 1)}.")
        if not all(m in (cfg.get("regions") or {}) for m in tb.METRICS):
            print("No saved boxes: will find Rouvy's numbers automatically once a ride is on screen.")
        try:
            tb.mac_check_screen_permission()
        except RuntimeError as e:
            print(f"Error: {e}")
            sys.exit(1)
        screen_live = tb.Live()

        def reader():
            import asyncio
            try:
                asyncio.run(tb.screen_loop(cfg, screen_live, screen_status))
            except Exception as e:  # report on the main thread
                screen_status["error"] = str(e)

        threading.Thread(target=reader, name="screen", daemon=True).start()
        print("Reading Rouvy from this screen. Keep Rouvy visible.")

    peripheral = Peripheral.alloc().initWithLive_mode_sensors_(live, args.mode, sensors)  # keep a reference
    peripheral.screen_live, peripheral.screen_status, peripheral.cfg = screen_live, screen_status, cfg
    try:
        AppHelper.runConsoleEventLoop(installInterrupt=True)
    except KeyboardInterrupt:
        pass
    print("\nStopped.")


if __name__ == "__main__":
    main()
