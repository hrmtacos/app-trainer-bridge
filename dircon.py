"""
Wahoo Direct Connect (DIRCON) client - READ ONLY.

Wahoo trainers with a wired/Wi-Fi Direct Connect expose their Bluetooth GATT
services over TCP (port 36866, mDNS "_wahoo-fitness-tnp._tcp"). This module
connects as an extra client and subscribes to power and cadence data. It never
writes to the trainer, so it can't change resistance or interfere with control.

Message format (unofficial spec: github.com/elfrances/wahoo-fitness-tnp):
  header: version(1)=1, type(1), seq(1), resp_code(1), length(2, big-endian)
  types:  1 discover services, 2 discover characteristics, 3 read,
          4 write (never used here), 5 enable notifications, 6 notification
  UUIDs:  16 raw bytes, left-to-right (0000xxxx-0000-1000-8000-00805F9B34FB)
"""

from __future__ import annotations

import socket
import struct
import threading
import time

PORT = 36866
MDNS_TYPE = "_wahoo-fitness-tnp._tcp.local."

T_DISCOVER_SERVICES = 1
T_DISCOVER_CHARS = 2
T_READ = 3
T_ENABLE_NOTIFY = 5
T_NOTIFICATION = 6

RESP = {0: "success", 1: "invalid message type", 2: "generic error", 3: "service not found",
        4: "characteristic not found", 5: "operation not supported", 6: "write failed"}

NAMES = {0x1818: "Cycling Power", 0x1816: "Speed & Cadence", 0x1826: "Fitness Machine",
         0x180D: "Heart Rate", 0x180A: "Device Information", 0x2A63: "Power Measurement",
         0x2AD2: "Indoor Bike Data", 0x2A5B: "CSC Measurement"}


def u128(x16: int) -> bytes:
    return bytes.fromhex(f"0000{x16:04x}00001000800000805f9b34fb")


def short(u: bytes) -> str:
    h = u.hex()
    if h[8:] == "00001000800000805f9b34fb" and h[:4] == "0000":
        x = int(h[4:8], 16)
        return f"0x{x:04X}" + (f" {NAMES[x]}" if x in NAMES else "")
    return h


def discover(timeout: float = 3.0) -> list[tuple[str, str, int]]:
    """Find Direct Connect trainers on the network: [(name, ip, port)]."""
    try:
        from zeroconf import ServiceBrowser, Zeroconf
    except Exception:
        return []
    found = []

    class L:
        def add_service(self, zc, t, name):
            info = zc.get_service_info(t, name, 2000)
            if info and info.parsed_addresses():
                found.append((name.split(".")[0], info.parsed_addresses()[0], info.port or PORT))

        def update_service(self, *a):
            pass

        def remove_service(self, *a):
            pass

    zc = Zeroconf()
    try:
        ServiceBrowser(zc, MDNS_TYPE, L())
        time.sleep(timeout)
    finally:
        zc.close()
    return found


class DirconClient:
    def __init__(self, host: str, port: int = PORT, timeout: float = 5.0):
        self.sock = socket.create_connection((host, port), timeout=timeout)
        self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        self.seq = 0
        self.buf = b""
        self.on_notify = None   # callback(char_uuid_bytes, value_bytes)
        self.lock = threading.Lock()

    # -- framing --
    def _send(self, mtype: int, payload: bytes = b"") -> int:
        if mtype == 4:
            raise RuntimeError("write is disabled: this client is read-only")
        with self.lock:
            self.seq = (self.seq + 1) & 0xFF
            self.sock.sendall(struct.pack(">BBBBH", 1, mtype, self.seq, 0, len(payload)) + payload)
            return self.seq

    def _recv_exact(self, n: int) -> bytes:
        while len(self.buf) < n:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ConnectionError("trainer closed the connection")
            self.buf += chunk
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def recv(self) -> tuple[int, int, int, bytes]:
        ver, mtype, seq, resp, length = struct.unpack(">BBBBH", self._recv_exact(6))
        data = self._recv_exact(length) if length else b""
        if mtype == T_NOTIFICATION and len(data) >= 16 and self.on_notify:
            self.on_notify(data[:16], data[16:])
        return mtype, seq, resp, data

    def request(self, mtype: int, payload: bytes = b"", timeout: float = 5.0) -> bytes:
        seq = self._send(mtype, payload)
        deadline = time.time() + timeout
        while time.time() < deadline:
            self.sock.settimeout(max(0.1, deadline - time.time()))
            t, s, resp, data = self.recv()
            if t == mtype and s == seq:
                if resp != 0:
                    raise RuntimeError(f"trainer said: {RESP.get(resp, resp)}")
                return data
        raise TimeoutError("no response from trainer")

    # -- operations --
    def services(self) -> list[bytes]:
        d = self.request(T_DISCOVER_SERVICES)
        return [d[i:i + 16] for i in range(0, len(d), 16)]

    def characteristics(self, service: bytes) -> list[tuple[bytes, int]]:
        d = self.request(T_DISCOVER_CHARS, service)[16:]
        return [(d[i:i + 16], d[i + 16]) for i in range(0, len(d) - 16, 17)]

    def enable(self, char: bytes) -> None:
        self.request(T_ENABLE_NOTIFY, char + b"\x01")

    def close(self) -> None:
        try:
            self.sock.close()
        except Exception:
            pass


# --------------------------------------------------------------------------
# Decoding power / cadence
# --------------------------------------------------------------------------

class TrainerData:
    """Latest power and cadence, from Cycling Power and/or FTMS notifications."""

    def __init__(self):
        self.power: float | None = None
        self.cadence: float | None = None
        self.speed_kmh: float | None = None   # trainer's own speed (not Rouvy's)
        self.updated = 0.0
        self.count = 0
        self._crank = None   # (revs, event_time_1024)
        self.source = ""

    def handle(self, char: bytes, v: bytes) -> None:
        try:
            if char == u128(0x2A63):
                self._cps(v)
            elif char == u128(0x2AD2):
                self._ftms(v)
            else:
                return
            self.updated = time.time()
            self.count += 1
        except Exception:
            pass

    def _cps(self, v: bytes) -> None:
        flags, power = struct.unpack_from("<Hh", v, 0)
        i = 4
        if flags & 0x01:
            i += 1          # pedal power balance
        if flags & 0x04:
            i += 2          # accumulated torque
        if flags & 0x10:
            i += 6          # wheel revolution data
        self.power = float(power)
        self.source = "Cycling Power"
        if flags & 0x20 and len(v) >= i + 4:
            revs, t = struct.unpack_from("<HH", v, i)
            if self._crank is not None:
                dr = (revs - self._crank[0]) & 0xFFFF
                dt = ((t - self._crank[1]) & 0xFFFF) / 1024.0
                if dr and dt > 0:
                    self.cadence = 60.0 * dr / dt
                elif dt == 0 and dr == 0 and time.time() - self.updated > 2.5:
                    self.cadence = 0.0
            self._crank = (revs, t)

    def _ftms(self, v: bytes) -> None:
        flags = struct.unpack_from("<H", v, 0)[0]
        i = 2
        if not flags & 0x0001:
            self.speed_kmh = struct.unpack_from("<H", v, i)[0] / 100.0
            i += 2
        if flags & 0x0002:
            i += 2
        if flags & 0x0004:
            self.cadence = struct.unpack_from("<H", v, i)[0] / 2.0
            i += 2
        if flags & 0x0008:
            i += 2
        if flags & 0x0010:
            i += 3
        if flags & 0x0020:
            i += 2
        if flags & 0x0040:
            p = struct.unpack_from("<h", v, i)[0]
            if self.source != "Cycling Power":   # prefer the power service if present
                self.power = float(p)
                self.source = "Fitness Machine"


class DirconReader:
    """Background thread: connect, subscribe, keep TrainerData fresh, reconnect."""

    def __init__(self, host: str, port: int = PORT):
        self.host, self.port = host, port
        self.data = TrainerData()
        self.error = ""
        self.connected = False
        self._stop = False
        self.thread = threading.Thread(target=self._run, name="dircon", daemon=True)

    def start(self) -> None:
        self.thread.start()

    def stop(self) -> None:
        self._stop = True

    def _run(self) -> None:
        while not self._stop:
            c = None
            try:
                c = DirconClient(self.host, self.port)
                c.on_notify = self.data.handle
                chars = set()
                for s in c.services():
                    for ch, props in c.characteristics(s):
                        chars.add(ch)
                subscribed = []
                for x in (0x2A63, 0x2AD2):
                    if u128(x) in chars:
                        c.enable(u128(x))
                        subscribed.append(x)
                if not subscribed:
                    raise RuntimeError("trainer offers no power data over Direct Connect")
                self.connected, self.error = True, ""
                c.sock.settimeout(5.0)
                while not self._stop:
                    c.recv()
            except Exception as e:
                self.connected = False
                self.error = str(e) or e.__class__.__name__
            finally:
                if c:
                    c.close()
            if not self._stop:
                time.sleep(2.0)


def pick_trainer(name_filter: str | None = None, saved: dict | None = None,
                 interactive: bool = True) -> tuple[str, str, int] | None:
    """Find trainers and choose one: by --name, by the saved choice, or by asking."""
    print("Looking for Wahoo Direct Connect trainers on the network...")
    found = sorted(set(discover()), key=lambda f: f[0])
    if not found:
        print("None found. If you know the trainer's IP address, run again with "
              "--host 192.168.x.x (look in your router's device list for 'Wahoo' or 'KICKR').")
        return None
    for i, (name, ip, port) in enumerate(found, 1):
        print(f"  {i}. {name}  ({ip})")
    if name_filter:
        hits = [f for f in found if name_filter.lower() in f[0].lower()]
        if len(hits) == 1:
            return hits[0]
        print(f"--name '{name_filter}' matched {len(hits)} trainers; pick one below.")
    elif saved and saved.get("name"):
        hits = [f for f in found if f[0] == saved["name"]]
        if hits:
            print(f"Using your saved trainer: {hits[0][0]}")
            return hits[0]
    if len(found) == 1:
        return found[0]
    if not interactive:
        return None
    while True:
        ans = input(f"Which trainer? Enter 1-{len(found)}: ").strip()
        if ans.isdigit() and 1 <= int(ans) <= len(found):
            return found[int(ans) - 1]


def check(host: str | None, seconds: float, name: str | None = None,
          saved: dict | None = None, on_pick=None) -> None:
    """Read-only test: list services and print live power/cadence."""
    if not host:
        choice = pick_trainer(name, saved)
        if not choice:
            return
        tname, host, port = choice
        if on_pick:
            on_pick({"name": tname, "host": host, "port": port})
            print(f"Saved {tname} as your trainer (change it with --pick).")
    else:
        port = PORT
    print(f"\nConnecting to {host}:{port} (read-only; nothing is ever written to the trainer)...")
    try:
        c = DirconClient(host, port)
    except Exception as e:
        print(f"Couldn't connect: {e}")
        print("If Rouvy is connected, the trainer may only accept one client at a time.")
        return
    data = TrainerData()
    c.on_notify = data.handle
    try:
        services = c.services()
        print("Services:")
        chars = set()
        for s in services:
            print(f"  {short(s)}")
            for ch, props in c.characteristics(s):
                chars.add(ch)
                p = "".join(n for b, n in ((1, "R"), (2, "W"), (4, "N")) if props & b)
                print(f"      {short(ch)}  [{p}]")
        subs = [x for x in (0x2A63, 0x2AD2) if u128(x) in chars]
        for x in subs:
            c.enable(u128(x))
        print(f"\nSubscribed to: {', '.join(NAMES[x] for x in subs) or 'nothing (no power data offered)'}")
        print(f"Pedal now. Printing for {seconds:.0f} s. Check that Rouvy stays connected.\n")
        end = time.time() + seconds
        last = 0.0
        c.sock.settimeout(1.0)
        while time.time() < end:
            try:
                c.recv()
            except socket.timeout:
                pass
            if time.time() - last >= 0.5:
                last = time.time()
                p = "--" if data.power is None else f"{data.power:4.0f}"
                cad = "--" if data.cadence is None else f"{data.cadence:3.0f}"
                print(f"  power {p} W   cadence {cad} rpm   ({data.count} messages, from {data.source or '-'})")
        print("\nDone. Did Rouvy keep working the whole time? If yes, the trainer accepts a second client.")
    except Exception as e:
        print(f"\nStopped: {e}")
    finally:
        c.close()
