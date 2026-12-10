#!/usr/bin/env python3
"""Guided control learning for the Traktor Kontrol S4 MK1.

For each control in the list you press ENTER, then press/turn/move that ONE
control within the time window. The script records every change it sees and
saves everything to a JSON file in your home folder (send that file back).
Usage: python s4_learn.py [batch]   (batch 1 = ~/s4_learn.json, batch 2 = ~/s4_learn_b2.json, batch 3 = ~/s4_learn_b3.json, ... batches 4-6 = mixer C+A, mixer B+D, centre section, 7 = master/headphone re-check, 8 = sample buttons, gain pushes, mic, 9 = jog direction test)

Needs s4_live.py in the same folder. Quit NI software and browsers that grab USB devices first.
Controls: ENTER = start, 's' + ENTER = skip, 'q' + ENTER = quit and save.
"""
import json, os, struct, sys, time
import usb.core
import s4_live as S

WINDOW_S = 5.0
OUT = os.path.expanduser("~/s4_learn.json")
NOISE = 60          # analog words that move less than this are ignored in the summary

BATCHES = {
    1: [
        ("Left.Play",        "press and release the LEFT deck PLAY button once (warm-up)"),
        ("Left.Cue",         "press and release the LEFT deck CUE button once"),
        ("Left.Sync",        "press and release the LEFT deck SYNC button once"),
        ("Left.Shift",       "press and release the LEFT deck SHIFT button once"),
        ("Left.Hotcue.1",    "press and release LEFT HOTCUE 1 once"),
        ("Left.Hotcue.2",    "press and release LEFT HOTCUE 2 once"),
        ("Left.Tempo.Fader", "move the LEFT TEMPO fader from one end to the other and back"),
        ("Mixer.A.Volume",   "move the CHANNEL A VOLUME fader (second from left) bottom to top and back"),
        ("Left.Jog.Touch",   "touch the top of the LEFT jog wheel with a finger, WITHOUT turning, then lift off"),
        ("Left.Jog.Encoder", "turn the LEFT jog wheel slowly clockwise by about one full turn"),
        ("Center.Browse",    "turn the BROWSE knob a few clicks clockwise"),
        ("Center.BrowsePush","press and release the BROWSE knob once"),
    ],
    2: [   # rest of the LEFT deck and the LEFT FX unit; skip anything your S4 does not have
        ("Left.Hotcue.3",     "press and release LEFT HOTCUE 3 once"),
        ("Left.Hotcue.4",     "press and release LEFT HOTCUE 4 once"),
        ("Left.Loop.In",      "press and release the LEFT loop IN button once"),
        ("Left.Loop.Out",     "press and release the LEFT loop OUT button once"),
        ("Left.Loop.Active",  "press and release the LEFT loop ACTIVE button once"),
        ("Left.Loop.Size",    "turn the LEFT loop SIZE knob 3 clicks clockwise"),
        ("Left.Loop.Set",     "press and release the LEFT loop SIZE/SET knob (push) once"),
        ("Left.Loop.Move",    "turn the LEFT loop MOVE knob 3 clicks clockwise"),
        ("Left.Tempo.OffsetDown", "press and release the LEFT pitch-bend MINUS (-) button once"),
        ("Left.Tempo.OffsetUp",   "press and release the LEFT pitch-bend PLUS (+) button once"),
        ("Left.Load",         "press and release the LEFT LOAD button once"),
        ("Left.DeckSelect",   "press and release the LEFT DECK SELECT (A/C) button once"),
        ("Left.FX.Mode",      "press and release the LEFT FX MODE button once"),
        ("Left.FX.On",        "press and release the LEFT FX ON button once"),
        ("Left.FX.DryWet",    "turn the LEFT FX DRY/WET knob from one end to the other and back"),
        ("Left.FX.Knob1",     "turn the LEFT FX KNOB 1 from one end to the other and back"),
        ("Left.FX.Knob2",     "turn the LEFT FX KNOB 2 from one end to the other and back"),
        ("Left.FX.Knob3",     "turn the LEFT FX KNOB 3 from one end to the other and back"),
        ("Left.FX.Button1",   "press and release the LEFT FX BUTTON 1 once"),
        ("Left.FX.Button2",   "press and release the LEFT FX BUTTON 2 once"),
        ("Left.FX.Button3",   "press and release the LEFT FX BUTTON 3 once"),
    ],
}
def _mirror(items):
    """Right-deck copy of the left-deck controls."""
    out = []
    for name, text in items:
        if name.startswith("Left."):
            out.append((name.replace("Left.", "Right.", 1),
                        text.replace("LEFT", "RIGHT").replace(" (warm-up)", "")))
    return out

BATCHES[3] = _mirror(BATCHES[1] + BATCHES[2])      # whole RIGHT deck + right FX unit

_CHANNELS = [("C", "leftmost"), ("A", "second from left"), ("B", "third from left"), ("D", "rightmost")]

def _channel(c, pos):
    p = f"channel {c} ({pos})"
    items = [
        (f"Mixer.{c}.Gain",   f"turn the GAIN knob of {p} (endless) 3 clicks to the LEFT, then 6 clicks to the RIGHT"),
        (f"Mixer.{c}.High",   f"turn the HIGH (treble) EQ knob of {p} from one end to the other and back"),
        (f"Mixer.{c}.Mid",    f"turn the MID EQ knob of {p} from one end to the other and back"),
        (f"Mixer.{c}.Low",    f"turn the LOW (bass) EQ knob of {p} from one end to the other and back"),
        (f"Mixer.{c}.Filter", f"turn the FILTER knob of {p} from one end to the other and back"),
        (f"Mixer.{c}.Volume", f"move the VOLUME fader of {p} bottom to top and back"),
        (f"Mixer.{c}.Cue",    f"press and release the headphone CUE button of {p} once"),
        (f"Mixer.{c}.FX1",    f"press and release the FX 1 assign button of {p} once (skip with s if there is none)"),
        (f"Mixer.{c}.FX2",    f"press and release the FX 2 assign button of {p} once (skip with s if there is none)"),
    ]
    return [it for it in items if it[0] != "Mixer.A.Volume"]   # A volume is already known

BATCHES[4] = _channel(*_CHANNELS[0]) + _channel(*_CHANNELS[1])   # mixer channels C and A
BATCHES[5] = _channel(*_CHANNELS[2]) + _channel(*_CHANNELS[3])   # mixer channels B and D
BATCHES[6] = [   # centre section; skip anything your S4 does not have
    ("Center.Master",       "turn the MASTER volume knob from one end to the other and back"),
    ("Center.CueMix",       "turn the headphone CUE MIX knob from one end to the other and back"),
    ("Center.CueVolume",    "turn the headphone VOLUME knob from one end to the other and back"),
    ("Center.LoopRec.Record","press and release the loop recorder RECORD button once"),
    ("Center.LoopRec.Play", "press and release the loop recorder PLAY button once"),
    ("Center.LoopRec.Size", "turn or press the loop recorder SIZE control once"),
    ("Center.LoopRec.Delete","press and release the loop recorder DELETE/UNDO button once"),
    ("Center.LoopRec.DryWet","turn the loop recorder DRY/WET knob from one end to the other and back"),
    ("Center.Quant",        "press and release the QUANT button once"),
    ("Center.Snap",         "press and release the SNAP button once"),
    ("Center.MasterButton", "press and release the MASTER button once"),
    ("Center.BrowseMode",   "press and release the BROWSE MODE button once (skip with s if there is none)"),
    ("Center.Preview",      "press and release the PREVIEW button once (skip with s if there is none)"),
]

BATCHES[7] = [   # re-check of the two knobs that showed nothing, now also logging unknown message types
    ("Center.Master",    "turn the MASTER volume knob from one end to the other and back, slowly"),
    ("Center.CueVolume", "turn the headphone VOLUME knob from one end to the other and back, slowly"),
]

BATCHES[8] = [   # inputs that exist in the Traktor S4 control table but are not in s4_map.py yet
    ("Left.SamplePlay.1",  "press and release the LEFT deck SAMPLE 1 button once (skip with s if you have no separate sample buttons)"),
    ("Left.SamplePlay.2",  "press and release the LEFT deck SAMPLE 2 button once"),
    ("Left.SamplePlay.3",  "press and release the LEFT deck SAMPLE 3 button once"),
    ("Left.SamplePlay.4",  "press and release the LEFT deck SAMPLE 4 button once"),
    ("Right.SamplePlay.1", "press and release the RIGHT deck SAMPLE 1 button once"),
    ("Right.SamplePlay.2", "press and release the RIGHT deck SAMPLE 2 button once"),
    ("Right.SamplePlay.3", "press and release the RIGHT deck SAMPLE 3 button once"),
    ("Right.SamplePlay.4", "press and release the RIGHT deck SAMPLE 4 button once"),
    ("Mixer.C.GainPush",   "PUSH the GAIN knob of channel C (leftmost) down and release it once"),
    ("Mixer.A.GainPush",   "PUSH the GAIN knob of channel A (second from left) down and release it once"),
    ("Mixer.B.GainPush",   "PUSH the GAIN knob of channel B (third from left) down and release it once"),
    ("Mixer.D.GainPush",   "PUSH the GAIN knob of channel D (rightmost) down and release it once"),
    ("Front.MicVolume",    "turn the MIC volume knob on the front panel from one end to the other and back (skip with s if there is none)"),
]

BATCHES[9] = [   # jog direction test: earlier sessions only recorded CLOCKWISE turns
    ("Left.Jog.CCW",        "turn the LEFT jog wheel slowly COUNTER-clockwise by about one full turn"),
    ("Right.Jog.CCW",       "turn the RIGHT jog wheel slowly COUNTER-clockwise by about one full turn"),
    ("Left.Jog.BackForth",  "turn the LEFT jog wheel slowly clockwise for ~2 s, then slowly counter-clockwise for ~2 s"),
    ("Right.Jog.BackForth", "turn the RIGHT jog wheel slowly clockwise for ~2 s, then slowly counter-clockwise for ~2 s"),
]

BATCH = int(sys.argv[1]) if len(sys.argv) > 1 and sys.argv[1].isdigit() else 1
CONTROLS = BATCHES[BATCH]
OUT = os.path.expanduser(f"~/s4_learn_b{BATCH}.json") if BATCH != 1 else OUT

def pump(dev, seconds, on_msg):
    end = time.time() + seconds
    while time.time() < end:
        try:
            data = dev.read(S.EP_STREAM_IN, 512, timeout=100)
        except usb.core.USBTimeoutError:
            continue
        t = time.time()
        for kind, msg in S.split_messages(data):
            on_msg(t, kind, msg)

def summarize(rec):
    lines = []
    d = rec["digital"]
    if d:
        shown = 0
        for m in d:
            for (i, a, b) in m["changed"]:
                if shown < 10:
                    lines.append(f"  digital t={m['t']:5.2f}s byte {i:2d}: {a:08b} -> {b:08b}")
                shown += 1
            if not m["changed"] and shown < 10:
                lines.append(f"  digital t={m['t']:5.2f}s first message (no baseline yet): {m['hex']}")
                shown += 1
        if shown > 10:
            lines.append(f"  ... {shown - 10} more digital changes")
    words = rec["analog_words"]
    if words:
        for w in words[:6]:
            lines.append(f"  analog  byte {w['byte']:2d}: {w['min']:5d} .. {w['max']:5d} (range {w['range']})")
    if rec.get("raw"):
        lines.append(f"  UNKNOWN message type seen {len(rec['raw'])}x, first: {rec['raw'][0][1][:64]}")
    if not lines:
        lines.append("  nothing detected")
    return lines

def main():
    dev = S.start_device("--no-reset" in sys.argv)
    state = {"digital": None}
    results = []
    t_start = time.time()

    def baseline_only(t, kind, msg):
        if kind == "digital":
            state["digital"] = msg

    try:
        for k, (name, text) in enumerate(CONTROLS, 1):
            ans = input(f"\n[{k}/{len(CONTROLS)}] {name}: {text}\n    ENTER to start (s = skip, q = quit) ... ").strip().lower()
            if ans == "q":
                break
            if ans == "s":
                continue
            pump(dev, 0.3, baseline_only)          # discard anything from before
            rec = {"name": name, "instruction": text, "digital": [], "analog": [], "raw": []}

            def on_msg(t, kind, msg):
                if kind == "digital":
                    prev = state["digital"]
                    ch = [] if prev is None else [[i, prev[i], msg[i]] for i in range(len(msg)) if prev[i] != msg[i]]
                    rec["digital"].append({"t": round(t - t_start, 3), "hex": msg.hex(), "changed": ch})
                    state["digital"] = msg
                elif kind == "analog":
                    rec["analog"].append((round(t - t_start, 3), msg.hex()))
                else:
                    rec["raw"].append((round(t - t_start, 3), msg.hex()))

            print(f"    GO ({WINDOW_S:.0f} s) ...", flush=True)
            pump(dev, WINDOW_S, on_msg)
            print("    done.")

            stats = []
            if rec["analog"]:
                cols = list(zip(*[struct.unpack(">48H", bytes.fromhex(h)) for _, h in rec["analog"]]))
                for i, c in enumerate(cols):
                    rg = max(c) - min(c)
                    if rg >= NOISE:
                        stats.append({"byte": 2 * i, "min": min(c), "max": max(c), "range": rg})
                stats.sort(key=lambda w: -w["range"])
            rec["analog_words"] = stats
            n = len(rec["analog"])                  # keep the saved file small
            if n > 200:
                step = n // 200 + 1
                rec["analog"] = rec["analog"][::step]
            for line in summarize(rec):
                print(line)
            results.append(rec)
            with open(OUT, "w") as f:
                json.dump(results, f, indent=1)
    except (KeyboardInterrupt, EOFError):
        print("\nstopped.")
    finally:
        with open(OUT, "w") as f:
            json.dump(results, f, indent=1)
        print(f"\nsaved {len(results)} controls to {OUT}")
        try:
            usb.util.dispose_resources(dev)
        except Exception:
            pass

if __name__ == "__main__":
    main()
