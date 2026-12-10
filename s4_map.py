"""Input map of the Traktor Kontrol S4 MK1, decoded from your own captures and
learn sessions. Everything here describes the stream on bulk IN endpoint 0x84:

  * 32-byte "digital" messages  (first two bytes 00 00)  - buttons, encoders, jog
  * 96-byte "analog"  reports   (first two bytes 00 02)  - 12-bit values, 16-bit big-endian

Offsets are byte offsets inside the message. Byte 2 of the digital message flips
between 0x40 and 0x80 on its own and is ignored. Controls are named like the
Traktor TSI control table where one exists (Mixer.* and some Center.* are ours).
Things NOT in this map: master volume and headphone volume knobs (re-checked with
unknown-message logging, still nothing in the stream - almost certainly hardware-analog).
The LEDs are in s4_leds.py.
"""

def split_messages(data):
    """One read of the stream can hold several messages: '00 00' = 32-byte digital message,
    '00 02' = 96-byte analog report. Returns [(kind, bytes)], kind 'digital' / 'analog' / 'raw'."""
    out, i = [], 0
    while i < len(data):
        kind = bytes(data[i:i + 2])
        size = 32 if kind == b"\x00\x00" else 96 if kind == b"\x00\x02" else None
        if size is None or i + size > len(data):
            out.append(("raw", bytes(data[i:])))
            break
        out.append(("digital" if size == 32 else "analog", bytes(data[i:i + size])))
        i += size
    return out

def _bits(byte, names):
    """names: list of 8 names (or None) for masks 0x01, 0x02, 0x04 ... 0x80."""
    return {n: (byte, 1 << i) for i, n in enumerate(names) if n}

def _deck(side, b_transport, b_loop, b_pitch, b_fx):
    p = f"{side}."
    d = {}
    d.update(_bits(b_transport, [p+"Hotcue.1", p+"Shift", p+"Hotcue.2", p+"Sync",
                                 p+"Hotcue.3", p+"Cue", p+"Hotcue.4", p+"Play"]))
    d.update(_bits(b_loop,      [p+"DeckSelect", None, p+"Loop.In", None,
                                 p+"Loop.Out", None, p+"Load", None]))
    d.update(_bits(b_pitch,     [p+"Tempo.OffsetUp", p+"Tempo.OffsetDown",
                                 p+"Loop.Set", p+"Loop.Active", None, None, None, None]))
    d.update(_bits(b_fx,        [None, p+"FX.On", p+"FX.Button1", p+"FX.Button2",
                                 p+"FX.Button3", p+"FX.Mode", None, None]))
    return d

BUTTONS = {}
BUTTONS.update(_deck("Left",  4, 5, 6, 12))
BUTTONS.update(_deck("Right", 11, 10, 9, 15))
BUTTONS.update(_bits(8,  ["Mixer.C.Cue", "Mixer.A.Cue", "Mixer.B.Cue", "Mixer.D.Cue",
                          "Center.BrowsePush", None, None, None]))
BUTTONS.update(_bits(13, ["Mixer.C.FX1", "Mixer.C.FX2", "Mixer.A.FX1", "Mixer.A.FX2",
                          "Mixer.B.FX1", "Mixer.B.FX2", "Mixer.D.FX1", "Mixer.D.FX2"]))
BUTTONS.update(_bits(7,  ["Center.LoopRec.Size", "Center.LoopRec.Record",
                          "Center.LoopRec.Delete", "Center.LoopRec.Play",
                          "Center.BrowseMode", "Center.Snap",
                          "Center.MasterButton", "Center.Quant"]))
# learned in batch 8 (appended so the earlier MIDI note numbers do not shift)
BUTTONS.update(_bits(5,  [None, "Left.SamplePlay.1", None, "Left.SamplePlay.2",
                          None, "Left.SamplePlay.3", None, "Left.SamplePlay.4"]))
BUTTONS.update(_bits(10, [None, "Right.SamplePlay.1", None, "Right.SamplePlay.2",
                          None, "Right.SamplePlay.3", None, "Right.SamplePlay.4"]))
BUTTONS.update(_bits(12, [None, None, None, None, None, None, "Mixer.C.GainPush", "Mixer.A.GainPush"]))
BUTTONS.update(_bits(15, [None, None, None, None, None, None, "Mixer.B.GainPush", "Mixer.D.GainPush"]))

# Center.BrowseMode = the magnifier button that enlarges the track list (byte 7, 0x10).
# Center.BrowsePush = pushing the browse knob (byte 8, 0x10); your mapping uses it for Preview.

# endless encoders: 4-bit counters, name -> (byte, shift). +1 per click clockwise (mod 16)
ENCODERS = {
    "Left.Loop.Size": (20, 0),  "Left.Loop.Move": (20, 4),
    "Right.Loop.Size": (21, 0), "Right.Loop.Move": (21, 4),
    "Center.Browse": (19, 0),
    "Mixer.C.Gain": (23, 4), "Mixer.A.Gain": (22, 4),
    "Mixer.B.Gain": (22, 0), "Mixer.D.Gain": (23, 0),
}

# jog wheels: name -> byte of the tick counter. Every jog message is ONE tick; this byte steps +1
# (clockwise) or -1. The 24-bit field around it (bytes 24-26 / 28-30) is a free-running timer
# (~350/s while the wheel moves), not a position, so it is not used.
JOGS = {"Left.Jog.Encoder": 25, "Right.Jog.Encoder": 29}

# analog controls: byte offset of the 16-bit big-endian word (0..4095)
ANALOG = {
    "Mixer.D.Volume": 2, "Mixer.B.Volume": 4, "Mixer.A.Volume": 6, "Mixer.C.Volume": 8,
    "Center.LoopRec.DryWet": 10, "Center.XFader": 14,
    "Right.Tempo.Fader": 22, "Left.Tempo.Fader": 24, "Center.CueMix": 30,
    "Mixer.D.Filter": 38, "Mixer.D.Low": 40, "Mixer.D.Mid": 42, "Mixer.D.High": 44,
    "Right.FX.Knob3": 46, "Right.FX.Knob2": 50, "Right.FX.Knob1": 52, "Right.FX.DryWet": 54,
    "Mixer.B.Filter": 56, "Mixer.B.Low": 58, "Mixer.B.Mid": 60, "Mixer.B.High": 62,
    "Mixer.A.Filter": 66, "Mixer.A.Low": 68, "Mixer.A.Mid": 70, "Mixer.A.High": 72,
    "Mixer.C.Filter": 74, "Mixer.C.Low": 76, "Mixer.C.Mid": 78, "Mixer.C.High": 82,
    "Left.FX.Knob3": 84, "Left.FX.Knob2": 86, "Left.FX.Knob1": 88, "Left.FX.DryWet": 90,
    "Front.MicVolume": 28,       # learned in batch 8, appended last
}

# jog touch: capacitive analog word, name -> (byte offset, on threshold, off threshold)
# Idle ~3315 (left) / ~3085 (right), touched up to ~3870 / ~3715. Thresholds were a first guess (they work).
TOUCH = {"Left.Jog.Touch": (34, 3500, 3450), "Right.Jog.Touch": (36, 3300, 3230)}

# Virtual controls made by the bridge (no hardware behind them). The jog bend amount is sent as an
# absolute 14-bit value: centre = no bend, above = bend forward, below = bend backward.
# Appended last so the existing note/CC numbers stay stable.
VIRTUAL = ["Left.JogBend", "Right.JogBend"]
