#!/usr/bin/env python3
"""S4 MK1 -> CoreMIDI bridge.

Creates the virtual MIDI ports "S4 MK1 Bridge" and turns everything in s4_map.py into MIDI messages
for Traktor's Generic MIDI controller; Traktor's MIDI output drives the S4's LEDs (s4_leds.py).
The S4 itself is opened by s4_audio (the only program that talks to it over USB); this program
reads the S4's control stream and sends LED writes through s4_audio's Unix socket. s4_service.py
starts both and keeps them running, so start the bridge with ./start_s4.command or s4_service.py.

  buttons + jog touch   Note On (velocity 127) / Note Off, channel 1
  analog controls       14-bit CC pairs (MSB = CC n, LSB = CC n+32), channel 1 (and 2)
  endless encoders+jog  relative CC "7Fh/01h" (+1 = 1, -1 = 127), channel 3
  jog bend              14-bit CC pair on channel 2 (wheel turned while NOT touched)
  LEDs, meters, digits  from Traktor, see s4_leds.py

Options (given to s4_service.py / start_s4.command):
  --print        print every event in the terminal
  --jog-div N    wheel TOUCHED = scratch: wheel ticks divided by N (default 15)
                 wheel NOT touched = stepless tempo bend: bend = depth * (wheel speed / ref) ** exp
  --bend-depth D (default 0.60)  --bend-ref SPEED (ticks/s, default 750)  --bend-exp X (default 1.15)
  --no-leds      ignore Traktor's LED output
  --led-chunks   pack 16 LED writes into one USB write (check with s4_ledtest.py --chunks first)
  python s4_bridge.py --layout   only write s4_midi_layout.json next to this file
"""
import json, math, os, socket, struct, sys, time
import s4_map as M
import s4_leds as LEDS

HERE = os.path.dirname(os.path.abspath(__file__))
ANALOG_DEADBAND = 6      # 12-bit counts; smaller changes are treated as sensor jitter
JOG_TICK_MAX = 8         # a tick-counter step bigger than this is a counter jump, not motion
BEND_MIN = 6.0           # wheel ticks per second below which no bend is applied
BEND_TAU = 0.06          # speed smoothing time constant in seconds
# Stepless bend (needs the "Tempo Bend (Stepless)" assignments on Left.JogBend / Right.JogBend, in the .tsi).
# Measured: the control value IS the tempo change (+-100 % across the range; 5 % is barely audible).
BEND_DEPTH = 0.60        # tempo bend reached at BEND_REF wheel speed (0.60 = +-60 %)
BEND_REF = 750.0         # wheel ticks per second that give the full depth
BEND_EXP = 1.15          # slightly progressive
BEND_ATTACK = 0.03       # seconds to follow a rising bend
BEND_RELEASE = 0.08      # seconds to fall back to no bend
LAYOUT_FILE = os.path.join(HERE, "s4_midi_layout.json")
LOCK_FILE = os.path.expanduser("~/.s4_bridge.lock")
SYNC_SOCKET = os.path.expanduser("~/.s4_bridge_sync.sock")
SYNC_AFTER_TRAKTOR = 1.0  # seconds after Traktor's first MIDI message (it sends its LED states when it opens the port)
FX_KNOBS = {name for name in M.ANALOG if ".FX." in name}

def build_layout():
    lay = {"buttons": {}, "touch": {}, "analog": {}, "encoders": {}, "jogs": {}}
    n = 0
    for name in M.BUTTONS:
        lay["buttons"][name] = {"channel": 1, "note": n}; n += 1
    for name in M.TOUCH:
        lay["touch"][name] = {"channel": 1, "note": n}; n += 1
    for a, name in enumerate(list(M.ANALOG) + list(M.VIRTUAL)):
        lay["analog"][name] = {"channel": 1 + a // 32, "cc_msb": a % 32, "cc_lsb": a % 32 + 32}
    r = 0
    for name in list(M.ENCODERS) + list(M.JOGS):
        kind = "encoders" if name in M.ENCODERS else "jogs"
        lay[kind][name] = {"channel": 3, "cc": r, "mode": "7Fh/01h"}; r += 1
    return lay

def rel(d):
    """relative CC value, mode 7Fh/01h (d = -63..63, not 0)"""
    return d if d > 0 else 128 + d

class Bridge:
    def __init__(self, send, log=None, jog_div=1, bend_ref=BEND_REF, bend_exp=BEND_EXP, bend_depth=BEND_DEPTH,
                 *, preserve_fx=False):
        self.send, self.log, self.jog_div = send, log, max(1, jog_div)
        self.bend_ref, self.bend_exp, self.bend_depth = bend_ref, bend_exp, bend_depth
        self.jog_speed = {n: 0.0 for n in M.JOGS}      # smoothed wheel speed, ticks per second
        self.jog_speed_t = {n: 0.0 for n in M.JOGS}
        self.jog_dir = {n: 1 for n in M.JOGS}
        self.bend_val = {n: 0.0 for n in M.JOGS}       # stepless bend, -1..1 of the half range
        self.bend_last = {n: None for n in M.JOGS}     # last 14-bit value sent
        self.jog_rem = {n: 0 for n in M.JOGS}          # fractional scratch ticks left over
        self._tick_t = None
        self.lay = build_layout()
        self.btn = {n: False for n in M.BUTTONS}
        self.touch = {n: False for n in M.TOUCH}
        self.enc_prev = None        # previous digital message (baseline for counters)
        self._t = 0.0
        self.preserve_fx = preserve_fx
        self.analog_values = {}
        self.analog_last = {}

    def _out(self, data, text):
        self.send(data)
        if self.log:
            self.log(text)

    def _note(self, name, spec, on):
        ch, note = spec["channel"], spec["note"]
        self._out([(0x90 if on else 0x80) | (ch - 1), note, 127 if on else 0],
                  f"{name:24s} {'ON ' if on else 'OFF'} ch{ch} note {note}")

    def _cc(self, ch, cc, val, text):
        self._out([0xB0 | (ch - 1), cc, val], text)

    def feed(self, kind, msg, t=None):
        self._t = time.monotonic() if t is None else t
        if kind == "digital":
            self._digital(msg)
        elif kind == "analog":
            self._analog(msg)

    def _digital(self, msg):
        for name, (byte, mask) in M.BUTTONS.items():
            on = bool(msg[byte] & mask)
            if on != self.btn[name]:
                self.btn[name] = on
                self._note(name, self.lay["buttons"][name], on)
        prev = self.enc_prev
        self.enc_prev = msg
        if prev is None:            # no baseline yet: the very first counter change is lost
            return
        for name, (byte, shift) in M.ENCODERS.items():
            d = ((msg[byte] >> shift) & 15) - ((prev[byte] >> shift) & 15)
            d = (d + 8) % 16 - 8
            if d:
                s = self.lay["encoders"][name]
                self._cc(s["channel"], s["cc"], rel(d), f"{name:24s} {d:+d} ch{s['channel']} cc {s['cc']}")
        for name, ctr in M.JOGS.items():
            # Each jog message is ONE encoder tick; byte `ctr` counts ticks up (clockwise) or down.
            step = ((msg[ctr] - prev[ctr] + 128) % 256) - 128
            if step == 0:
                continue
            if abs(step) > JOG_TICK_MAX:          # counter jumped (new motion): re-baseline
                self.jog_rem[name] = 0
                continue
            ticks = abs(step)
            # wheel speed in ticks per second: every tick adds 1/BEND_TAU, decaying with BEND_TAU
            self._decay_speed(name, self._t)
            self.jog_speed[name] += ticks / BEND_TAU
            self.jog_dir[name] = 1 if step > 0 else -1
            if not self.touch[name.replace("Encoder", "Touch")]:
                continue                       # untouched: tick() sends the bend
            # touched (scratch): forward the ticks, scaled by --jog-div
            total = self.jog_rem[name] + step / self.jog_div
            send_n = int(total)                      # truncates toward zero
            self.jog_rem[name] = total - send_n
            s = self.lay["jogs"][name]
            while send_n:
                part = max(-63, min(63, send_n))
                self._cc(s["channel"], s["cc"], rel(part), f"{name:24s} {part:+d} ch{s['channel']} cc {s['cc']}")
                send_n -= part

    def _decay_speed(self, name, now):
        dt = now - self.jog_speed_t[name]
        if dt > 0:
            self.jog_speed[name] *= math.exp(-dt / BEND_TAU)
            self.jog_speed_t[name] = now

    def tick(self, t=None):
        """Call often (every few ms): sends the stepless bend while a wheel is turned untouched."""
        now = time.monotonic() if t is None else t
        dt = 0.0 if self._tick_t is None else min(now - self._tick_t, 0.1)
        self._tick_t = now
        for name in M.JOGS:
            touched = self.touch[name.replace("Encoder", "Touch")]
            self._decay_speed(name, now)
            sp = self.jog_speed[name]
            target = 0.0
            if not touched and sp >= BEND_MIN:
                target = self.jog_dir[name] * min(1.0, (sp / self.bend_ref) ** self.bend_exp) * self.bend_depth
            cur = self.bend_val[name]
            tau = BEND_ATTACK if abs(target) > abs(cur) else BEND_RELEASE
            cur += (target - cur) * (1 - math.exp(-dt / tau)) if dt else 0.0
            if abs(cur) < 0.0005 and target == 0.0:
                cur = 0.0
            self.bend_val[name] = cur
            v14 = 8192 + round(cur * 8191)
            if v14 != self.bend_last[name]:
                self.bend_last[name] = v14
                bname = name.replace("Jog.Encoder", "JogBend")
                s = self.lay["analog"][bname]
                self._cc(s["channel"], s["cc_msb"], v14 >> 7, f"{bname:24s} {cur:+.4f} of half range (14-bit {v14}, speed {sp:5.0f}/s)")
                self.send([0xB0 | (s["channel"] - 1), s["cc_lsb"], v14 & 127])

    def _analog(self, msg):
        w = struct.unpack(">48H", msg)
        for name, off in M.ANALOG.items():
            v = min(w[off // 2], 4095)
            if v <= 6: v = 0
            if v >= 4089: v = 4095
            self.analog_values[name] = v
            last = self.analog_last.get(name)
            if last is None and self.preserve_fx and name in FX_KNOBS:
                self.analog_last[name] = v
            elif last is None or abs(v - last) >= ANALOG_DEADBAND or (v in (0, 4095) and v != last):
                self._send_analog(name, v)
        for name, (off, on_t, off_t) in M.TOUCH.items():
            v = w[off // 2]
            st = self.touch[name]
            if not st and v >= on_t:
                self.touch[name] = True;  self._note(name, self.lay["touch"][name], True)
            elif st and v <= off_t:
                self.touch[name] = False; self._note(name, self.lay["touch"][name], False)

    def _send_analog(self, name, value):
        self.analog_last[name] = value
        spec = self.lay["analog"][name]
        channel, msb, lsb = spec["channel"], spec["cc_msb"], spec["cc_lsb"]
        value14 = round(value * 16383 / 4095)
        self._cc(channel, msb, value14 >> 7, f"{name:24s} {value:4d}  ch{channel} cc {msb}/{lsb}")
        self.send([0xB0 | (channel - 1), lsb, value14 & 127])

    def sync_positions(self, *, include_fx=True):
        count = 0
        for name, value in self.analog_values.items():
            if include_fx or name not in FX_KNOBS:
                self._send_analog(name, value)
                count += 1
        return count

def handle_sync_request(listener, bridge):
    try:
        client, _ = listener.accept()
    except BlockingIOError:
        return
    with client:
        count = bridge.sync_positions()
        try:
            client.sendall(f"{count}\n".encode("ascii"))
        except OSError:
            pass                            # the client can leave before reading the reply

def request_sync():
    try:
        with socket.socket(socket.AF_UNIX) as client:
            client.settimeout(3)
            client.connect(SYNC_SOCKET)
            with client.makefile("rb") as response:
                count = int(response.readline(16))
    except (OSError, ValueError):
        sys.exit("The S4 bridge did not respond. Start it and check that the S4 is connected.")
    if not count:
        sys.exit("No positions received yet. Move one S4 control slightly and retry.")
    print(f"Sent {count} S4 control positions to the MIDI port.")

def _print_log(text):
    print(f"{time.strftime('%H:%M:%S')}  {text}", flush=True)

class Ports:
    """The two virtual MIDI ports "S4 MK1 Bridge" (out = to Traktor, in = LEDs from Traktor) and the
    LED state. s4_service.py creates them once and keeps them while the S4 is unplugged or the bridge
    restarts, so Traktor does not see the ports vanish and the LEDs can be restored after a reconnect."""
    def __init__(self, leds=True, log=None, led_chunks=False):
        import rtmidi
        self.leds = LEDS.LedOut(log=log, chunks=led_chunks) if leds else None
        self.out = rtmidi.MidiOut()
        self.out.open_virtual_port("S4 MK1 Bridge")
        self.inp = None
        self.midi_seen = None               # time of the first MIDI message from Traktor (= Traktor is listening)
        if leds:
            self.inp = rtmidi.MidiIn()
            self.inp.ignore_types(sysex=True, timing=True, active_sense=True)
            self.inp.set_callback(self._on_midi)
            self.inp.open_virtual_port("S4 MK1 Bridge")      # Traktor's Out-Port
    def _on_midi(self, event, data=None):
        if self.midi_seen is None:
            self.midi_seen = time.monotonic()
        self.leds.push(event[0])
    def close(self):
        for p in (self.out, self.inp):
            if p is not None:
                try: p.close_port()
                except Exception: pass

def ports_from_args():
    return Ports("--no-leds" not in sys.argv, _print_log if "--print" in sys.argv else None,
                 "--led-chunks" in sys.argv)

def acquire_lock(wait=True):
    """Only one bridge may run: two would fight over the S4, the MIDI ports and s4_audio's socket.
    If another instance holds the lock (e.g. the autostart), wait until it stops."""
    import fcntl
    f = open(LOCK_FILE, "a+")
    told = False
    while True:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            f.seek(0); f.truncate(); f.write(f"{os.getpid()}\n"); f.flush()
            return f                                   # keep the file open: the lock lasts until exit
        except BlockingIOError:
            if not wait:
                f.close()
                raise
            if not told:
                print("Another S4 bridge is already running (the autostart? stop it with ./uninstall_autostart.sh).\n"
                      "Waiting until it stops - Ctrl-C to cancel.", flush=True)
                told = True
            time.sleep(2)

class LinkLost(Exception):
    """The connection to s4_audio broke (s4_audio stopped, or it lost the S4)."""

class S4Link:
    """The S4 as served by s4_audio's control socket.
    From s4_audio: [type][len hi][len lo][payload]; type 1 = control stream data (bulk IN 0x84), 2 = hello.
    To s4_audio:   [endpoint][len][data] = one bulk OUT write (LEDs: endpoint 0x08)."""
    def __init__(self, path, wait=10.0):
        import socket
        self._sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        end = time.time() + wait
        while True:
            try:
                self._sock.connect(path)
                break
            except OSError as e:
                if time.time() > end:
                    self._sock.close()
                    raise LinkLost(f"s4_audio is not reachable at {path} ({e})")
                time.sleep(0.2)
        self._buf = b""
        self.info = None
        print(f"connected to s4_audio ({path})", flush=True)

    def _frame(self):
        if len(self._buf) < 3:
            return None
        n = (self._buf[1] << 8) | self._buf[2]
        if len(self._buf) < 3 + n:
            return None
        kind, payload = self._buf[0], self._buf[3:3 + n]
        self._buf = self._buf[3 + n:]
        return kind, payload

    def read(self, timeout_ms):
        """Next chunk of the S4's control stream, or b"" after timeout_ms."""
        import select
        end = time.time() + timeout_ms / 1000.0
        while True:
            f = self._frame()
            while f is not None:
                if f[0] == 1:
                    return f[1]
                if f[0] == 2:
                    self.info = f[1]
                f = self._frame()
            left = end - time.time()
            if left <= 0 or not select.select([self._sock], [], [], left)[0]:
                return b""
            try:
                chunk = self._sock.recv(65536)
            except OSError as e:
                raise LinkLost(f"control socket: {e}")
            if not chunk:
                raise LinkLost("s4_audio closed the control socket")
            self._buf += chunk

    def write(self, ep, data, timeout=None):
        data = bytes(data)
        try:
            self._sock.sendall(bytes([ep, len(data)]) + data)
        except OSError as e:
            raise LinkLost(f"control socket: {e}")
        return len(data)

    def close(self):
        try:
            self._sock.close()
        except OSError:
            pass

def _sync_due(ports, fallback_at):
    """Automatic sync: shortly after Traktor's first MIDI message; without one (e.g. --no-leds) at fallback_at."""
    now = time.monotonic()
    if ports.midi_seen is not None:
        return now >= ports.midi_seen + SYNC_AFTER_TRAKTOR
    return fallback_at is not None and now >= fallback_at

def open_sync_listener():
    """Unix socket for `--sync` requests; None (and a log line) if it cannot be created."""
    listener = socket.socket(socket.AF_UNIX)
    try:
        if os.path.exists(SYNC_SOCKET):
            os.unlink(SYNC_SOCKET)            # stale socket from a previous run, under the service lock
        listener.bind(SYNC_SOCKET)
        os.chmod(SYNC_SOCKET, 0o600)
        listener.listen(1)
        listener.setblocking(False)
        return listener
    except OSError as e:
        listener.close()
        print(f"--sync is not available ({SYNC_SOCKET}: {e}); the bridge runs without it.", flush=True)
        return None

def close_sync_listener(listener):
    if listener is None:
        return
    listener.close()
    try:
        os.unlink(SYNC_SOCKET)
    except OSError:
        pass

def main(ports, sock_path, *, should_stop=lambda: False, auto_sync=False, sync_fallback_at=None):
    """Run the bridge on s4_audio's control socket until it breaks (returns 1), s4_audio is not
    reachable (3) or Ctrl-C / stop (0). Called by s4_service.py, which owns the ports.
    auto_sync (Traktor session): keep the FX knobs' first values to themselves and send the known
    positions once Traktor listens (see _sync_due)."""
    opt = lambda flag, default: float(sys.argv[sys.argv.index(flag) + 1]) if flag in sys.argv else default
    jog_div = int(opt("--jog-div", 15))
    bend = (opt("--bend-ref", BEND_REF), opt("--bend-exp", BEND_EXP), opt("--bend-depth", BEND_DEPTH))
    leds = ports.leds
    try:
        dev = S4Link(sock_path)
    except LinkLost as e:
        print(e, flush=True)
        return 3
    bridge = Bridge(ports.out.send_message, _print_log if "--print" in sys.argv else None,
                    jog_div, *bend, preserve_fx=auto_sync)
    code = 0
    pending_sync = auto_sync
    listener = open_sync_listener()
    try:
        if leds:
            leds.restore(dev)                    # LEDs as Traktor last set them (all off on the first start)
        print('MIDI ports "S4 MK1 Bridge" are live - Ctrl-C to stop.', flush=True)
        while not should_stop():
            if pending_sync and _sync_due(ports, sync_fallback_at):
                count = bridge.sync_positions(include_fx=False)
                if count:
                    print(f"Automatically synced {count} S4 control positions.", flush=True)
                pending_sync = False
            for kind, msg in M.split_messages(dev.read(5)):
                bridge.feed(kind, msg)
            if listener is not None:
                handle_sync_request(listener, bridge)
            bridge.tick()
            if leds: leds.pump(dev)
    except KeyboardInterrupt:
        pass
    except LinkLost as e:                        # s4_audio stopped or lost the S4
        print("S4 connection lost:", e, flush=True)
        code = 1
    finally:
        close_sync_listener(listener)
        try:
            if leds and code == 0:
                leds.all_off(dev)
        finally:
            dev.close()
    return code

if __name__ == "__main__":
    if "--layout" in sys.argv:
        with open(LAYOUT_FILE, "w") as f:
            json.dump(build_layout(), f, indent=1)
        print("wrote", LAYOUT_FILE)
        sys.exit(0)
    import s4_service                            # the bridge always runs through the service
    sys.exit(s4_service.main())
