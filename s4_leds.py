"""LED map of the Traktor Kontrol S4 MK1.

The LED numbers and names come from the Linux kernel driver snd-usb-caiaq (control.c, array
kontrols4_controller). An LED is set by writing two bytes [LED number][brightness 0..31] to bulk
OUT endpoint 0x08 - the same pairs the NI driver sent in your Windows capture (it packs up to 16
pairs into a 32-byte chunk and pads with ff aa).
"""

BRIGHT_MAX = 31

LED = {}
def _add(prefix, rows):
    for name, n in rows:
        LED[f"{prefix}: {name}"] = n

_add("Master", [("Quant", 10), ("Headphone", 11), ("Master", 12), ("Snap", 14), ("Warning", 15),
                ("Master button", 112), ("Snap button", 113), ("Rec", 118), ("Size", 119),
                ("Quant button", 120), ("Browser button", 121), ("Play button", 126), ("Undo button", 127)])

_CH = {"A": dict(arrow_r=4, arrow_l=5, meter=97, active=114, cue=116, fx1=149, fx2=148),
       "B": dict(arrow_r=2, arrow_l=3, meter=89, active=122, cue=125, fx1=147, fx2=146),
       "C": dict(arrow_r=6, arrow_l=7, meter=105, active=115, cue=117, fx1=151, fx2=150),
       "D": dict(arrow_r=0, arrow_l=1, meter=81, active=123, cue=124, fx1=145, fx2=144)}
for c, d in _CH.items():
    rows = [(">", d["arrow_r"]), ("<", d["arrow_l"])]
    rows += [(f"Meter {i + 1}", d["meter"] + i) for i in range(6)]
    rows += [("Meter clip", d["meter"] + 6), ("Active", d["active"]), ("Cue", d["cue"]),
             ("FX1", d["fx1"]), ("FX2", d["fx2"])]
    _add(f"Channel {c}", rows)

# Deck A (left) and Deck B (right)
_DECK = {
    "A": dict(hot=[(22, 23), (20, 21), (18, 19), (16, 17)], load=44, deckbtn=45, in_=47, out=46, shift=24,
              sync=27, cue=26, play=25, tup=33, tdown=32, master=34, keylock=35, deckA=37, deckC=36,
              samples=38, onair=39, samp=[31, 30, 29, 28], d1=55, d2=63),
    "B": dict(hot=[(78, 79), (76, 77), (74, 75), (72, 73)], load=180, deckbtn=181, in_=183, out=182, shift=64,
              sync=67, cue=66, play=65, tup=185, tdown=184, master=186, keylock=187, deckA=189, deckC=188,
              samples=190, onair=191, samp=[71, 70, 69, 68], d1=175, d2=167)}
for k, d in _DECK.items():
    rows = []
    for i, (blue, green) in enumerate(d["hot"], 1):
        rows += [(f"{i} (blue)", blue), (f"{i} (green)", green)]
    other = "C" if k == "A" else "D"
    rows += [("Load", d["load"]), (f"Deck {other} button", d["deckbtn"]), ("In", d["in_"]), ("Out", d["out"]),
             ("Shift", d["shift"]), ("Sync", d["sync"]), ("Cue", d["cue"]), ("Play", d["play"]),
             ("Tempo up", d["tup"]), ("Tempo down", d["tdown"]), ("Master", d["master"]),
             ("Keylock", d["keylock"]), (f"Deck {k}", d["deckA"]), (f"Deck {other}", d["deckC"]),
             ("Samples", d["samples"]), ("On Air", d["onair"])]
    rows += [(f"Sample {i}", n) for i, n in enumerate(d["samp"], 1)]
    for dig, base in ((1, d["d1"]), (2, d["d2"])):
        # kernel table: A..G and dot, counting DOWN from the base number
        for j, seg in enumerate("ABCDEFG"):
            rows.append((f"Digit {dig} - {seg}", base - j))
        rows.append((f"Digit {dig} - dot", base - 7))
    _add(f"Deck {k}", rows)

_add("FX1", [("dry/wet", 153), ("1", 154), ("2", 155), ("3", 156), ("Mode", 157)])
_add("FX2", [("dry/wet", 129), ("1", 130), ("2", 131), ("3", 132), ("Mode", 133)])

# ---- names used by Traktor's S4 device (the 108 output controls) -> LED names -----------------
SIDE = {"Left": "A", "Right": "B"}
FXU = {"Left": "FX1", "Right": "FX2"}

def tsi_output_to_led(name):
    """TSI output control name -> list of LED names (more than one for meters and 7-segment digits).
    Returns None for outputs this table cannot place."""
    n = name.strip()
    parts = n.split(".", 1)
    if len(parts) < 2:
        return None
    who, rest = parts[0], parts[1].strip()
    if who in SIDE:
        k = SIDE[who]; other = "C" if k == "A" else "D"
        simple = {"Shift": "Shift", "Sync": "Sync", "Cue": "Cue", "Play": "Play", "Load": "Load",
                  "Loop.In": "In", "Loop.Out": "Out", "Tempo.Offset Down": "Tempo down",
                  "Tempo.Offset Up": "Tempo up", "Deck Select": f"Deck {other} button",
                  "Display.On Air": "On Air", "Display.Samples": "Samples",
                  "Display.Deck A/B": f"Deck {k}", "Display.Deck C/D": f"Deck {other}",
                  "Display.Key Lock": "Keylock", "Display.Master": "Master"}
        if rest in simple:
            return [f"Deck {k}: {simple[rest]}"]
        import re
        m = re.match(r"Hotcue\. (\d) \.(Blue|Green)$", rest)
        if m:
            return [f"Deck {k}: {m.group(1)} ({m.group(2).lower()})"]
        m = re.match(r"Sample Play\. (\d)$", rest)
        if m:
            return [f"Deck {k}: Sample {m.group(1)}"]
        fx = FXU[who]
        m = re.match(r"FX\.Button (\d)$", rest)
        if m:
            return [f"{fx}: {m.group(1)}"]
        if rest == "FX.Mode":
            return [f"{fx}: Mode"]
        if rest == "FX.On":
            return [f"{fx}: dry/wet"]
        if rest == "Display.7 Segment":
            return [f"Deck {k}: Digit {d} - {s}" for d in (1, 2) for s in "ABCDEFG"] \
                   + [f"Deck {k}: Digit {d} - dot" for d in (1, 2)]
        return None
    if who in "ABCD" and len(who) == 1:
        simple = {"Cue": "Cue", "FX.On 1": "FX1", "FX.On 2": "FX2", "Channel": "Active",
                  "X Fader Assign <": "<", "X Fader Assign >": ">"}
        if rest in simple:
            return [f"Channel {who}: {simple[rest]}"]
        if rest == "Level Meter":
            return [f"Channel {who}: Meter {i}" for i in range(1, 7)] + [f"Channel {who}: Meter clip"]
        return None
    if who == "Center":
        c = {"BrowseMode": "Browser button", "LoopRec.Record": "Rec", "LoopRec.Play": "Play button",
             "LoopRec.Size": "Size", "LoopRec.Delete": "Undo button", "Snap": "Snap",
             "Snap Button": "Snap button", "Master": "Master", "Master Button": "Master button",
             "Quant": "Quant", "Quant Button": "Quant button"}
        if rest in c:
            return [f"Master: {c[rest]}"]
    return None


# ---- LED output over MIDI (Traktor -> bridge) ------------------------------------------------
# Every LED is one MIDI note: LED numbers 0..127 on channel 4 (note = number), 128..191 on
# channel 5 (note = number - 128). Velocity is the brightness (0..127 scaled to 0..31).
LED_NUMBERS = sorted(set(LED.values()))
LED_NAME = {v: k for k, v in LED.items()}
LED_CH_LOW, LED_CH_HIGH = 4, 5

def led_to_midi(n):
    return (LED_CH_LOW, n) if n < 128 else (LED_CH_HIGH, n - 128)

def midi_to_led(channel, note):
    if channel == LED_CH_LOW:
        return note
    if channel == LED_CH_HIGH:
        return 128 + note
    return None

# ---- level meters: Traktor sends the channel level as CC 0..127 on MIDI channel 6 (CC 0..3 = A..D) ----
METER_MIDI_CH = 6
METER_CC = {"A": 0, "B": 1, "C": 2, "D": 3}
METER_FLOOR_DB = -36.0        # level at which the first LED starts to light (dB)
METER_TOP_DB = -1.0           # level at which the sixth LED is fully lit (dB)
METER_CLIP = 0.97             # linear level at which the clip LED lights

def meter_levels(level):
    """level 0..1 (linear) -> brightness 0..31 for the 6 meter LEDs and the clip LED (7 values)."""
    import math
    db = -120.0 if level <= 0 else 20 * math.log10(level)
    step = (METER_TOP_DB - METER_FLOOR_DB) / 6
    vals = [round(min(1.0, max(0.0, (db - (METER_FLOOR_DB + i * step)) / step)) * BRIGHT_MAX) for i in range(6)]
    return vals + [BRIGHT_MAX if level >= METER_CLIP else 0]

def meter_led_numbers(ch):
    return [LED[f"Channel {ch}: Meter {i}"] for i in range(1, 7)] + [LED[f"Channel {ch}: Meter clip"]]

# ---- 7-segment displays: Traktor sends the loop size in beats as CC 0..127 on MIDI channel 7 ----
# (CC 0 = left display = deck A side, CC 1 = right display). 1..99 = whole beats; 100 + n = the
# fraction 1/n, shown as n with the right-hand dot lit (the S4 convention); 0 = blank.
DISPLAY_MIDI_CH = 7
DISPLAY_CC = {"A": 0, "B": 1}
SEGMENTS = {"0": "ABCDEF", "1": "BC", "2": "ABDEG", "3": "ABCDG", "4": "BCFG",
            "5": "ACDFG", "6": "ACDEFG", "7": "ABC", "8": "ABCDEFG", "9": "ABCDFG"}

# The S4's digit segments are wired rotated by 180 degrees compared with the names in the Linux
# driver's table (lighting "1" = B+C showed two bars on the left, "4" looked like "h"), so the
# segment to light for a shape is the opposite one: A<->D, B<->E, C<->F, G stays.
SEGMENT_FLIP = {"A": "D", "B": "E", "C": "F", "D": "A", "E": "B", "F": "C", "G": "G"}

def display_text(value):
    """CC value -> (text of at most 2 digits, right dot)."""
    v = int(value)
    if v <= 0:
        return "", False
    if v < 100:
        return str(v), False
    return str(v - 100), True

def display_leds(deck, value):
    """{LED number: brightness} for both digits of one deck's display."""
    text, dot = display_text(value)
    text = text.rjust(2)[-2:]
    out = {}
    for dig, ch in ((1, text[0]), (2, text[1])):
        on = "".join(SEGMENT_FLIP[x] for x in SEGMENTS.get(ch, ""))
        for seg in "ABCDEFG":
            out[LED[f"Deck {deck}: Digit {dig} - {seg}"]] = BRIGHT_MAX if seg in on else 0
        out[LED[f"Deck {deck}: Digit {dig} - dot"]] = BRIGHT_MAX if (dot and dig == 2) else 0
    return out

class LedOut:
    """Turns Traktor's LED / meter / display MIDI into S4 LED writes.

    push() runs in the MIDI thread and only records the brightness Traktor wants per LED; pump()
    (main thread) writes what changed. The wanted state outlives a connection: Traktor only sends an
    LED when it changes, so after the S4 or s4_audio restarts, restore() puts every LED back the way
    Traktor last set it. chunks=True packs up to 16 LED pairs into one 32-byte write padded with
    ff aa, as the NI driver did (fewer USB transfers; check with s4_ledtest.py --chunks first)."""
    def __init__(self, ep=0x08, log=None, chunks=False):
        import threading
        self.ep, self.log, self.chunks = ep, log, chunks
        self._lock = threading.Lock()
        self.want = {}            # LED number -> brightness Traktor asked for (kept across reconnects)
        self._dirty = set()       # LEDs whose wanted brightness changed since the last pump
        self.state = {}           # LED number -> brightness the connected S4 shows

    @staticmethod
    def parse(m):
        """One MIDI message -> {LED number: brightness 0..31}; empty if it is not for the LEDs."""
        if len(m) < 3:
            return {}
        kind, ch = m[0] & 0xF0, (m[0] & 0x0F) + 1
        if kind == 0xB0 and ch == METER_MIDI_CH:                 # level meter
            for c, cc in METER_CC.items():
                if m[1] == cc:
                    return dict(zip(meter_led_numbers(c), meter_levels(m[2] / 127.0)))
            return {}
        if kind == 0xB0 and ch == DISPLAY_MIDI_CH:               # 7-segment display
            for d, cc in DISPLAY_CC.items():
                if m[1] == cc:
                    return display_leds(d, m[2])
            return {}
        if kind not in (0x90, 0x80):
            return {}
        n = midi_to_led(ch, m[1])
        if n is None or n not in LED_NAME:
            return {}
        vel = 0 if kind == 0x80 else m[2]
        return {n: 0 if vel == 0 else max(1, round(vel * BRIGHT_MAX / 127))}

    def push(self, msg):
        upd = self.parse(msg)
        if upd:
            with self._lock:
                self.want.update(upd)
                self._dirty.update(upd)

    def pump(self, dev):
        with self._lock:
            if not self._dirty:
                return
            todo = [(n, self.want[n]) for n in self._dirty]
            self._dirty.clear()
        self._write(dev, [(n, v) for n, v in todo if self.state.get(n) != v])

    def restore(self, dev):
        """After (re)connecting: write every LED as Traktor last set it (off if never set)."""
        with self._lock:
            want = dict(self.want)
            self._dirty.clear()
        self.state = {}
        self._write(dev, [(n, want.get(n, 0)) for n in LED_NUMBERS], quiet=True)

    def forget(self):
        """Drop the remembered LED states (Traktor quit; its next start sends them again)."""
        with self._lock:
            self.want.clear()
            self._dirty.clear()

    def all_off(self, dev):
        """Switch the S4's LEDs off (on stop). The wanted state is kept for the next restore()."""
        self._write(dev, [(n, 0) for n in LED_NUMBERS], quiet=True)
        self.state = {}

    def _write(self, dev, pairs, quiet=False):
        step = 16 if self.chunks else 1
        for i in range(0, len(pairs), step):
            part = pairs[i:i + step]
            data = b"".join(bytes([n, v]) for n, v in part)
            if self.chunks:
                data += b"\xff\xaa" * (16 - len(part))
            try:
                dev.write(self.ep, data, timeout=200)
            except Exception as e:
                if self.log: self.log(f"LED write failed: {e}")
                continue
            for n, v in part:
                self.state[n] = v
                if self.log and not quiet:
                    self.log(f"LED {LED_NAME[n]:30s} = {v:2d}   (number {n})")
