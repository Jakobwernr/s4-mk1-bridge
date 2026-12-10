#!/usr/bin/env python3
"""Light the S4's LEDs group by group so you can check the LED table on your unit.

Stop s4_bridge.py first (only one program can use the S4). Quit NI software and browsers that grab USB devices.

  python s4_ledtest.py              all groups, one after the other (about 2 minutes)
  python s4_ledtest.py --allon      every LED on for 4 s, then off (quick sanity check)
  python s4_ledtest.py --group A    only groups whose label contains "A" ("Deck A", "Channel A", ...)
  python s4_ledtest.py --digits     show 1 2 4 8 16 32 and the fractions 1/2 1/4 1/8 1/16 on both displays
  python s4_ledtest.py --auto       first send the "auto message" command the NI driver sent
  python s4_ledtest.py --chunks     write LEDs the way the NI driver did (32-byte chunks) instead of
                                    one two-byte write per LED (the way the Linux driver does it)
Each group is printed before it lights up. Note every group that does not match what you see.
"""
import sys, threading, time
import s4_leds as L

EP_LED = 0x08

def write_leds(dev, pairs, chunks=False):
    """pairs: list of (led number, brightness 0..31)."""
    if not chunks:
        for n, v in pairs:
            dev.write(EP_LED, bytes([n, v]), timeout=200)
        return
    for i in range(0, len(pairs), 16):
        part = pairs[i:i + 16]
        data = b"".join(bytes([n, v]) for n, v in part) + b"\xff\xaa" * (16 - len(part))
        dev.write(EP_LED, data, timeout=200)

def groups():
    g = []
    def add(label, names):
        g.append((label, [L.LED[n] for n in names]))
    for k in "AB":
        o = "C" if k == "A" else "D"
        d = f"Deck {k}: "
        add(f"Deck {k}: transport (Shift, Sync, Cue, Play)", [d + x for x in ("Shift", "Sync", "Cue", "Play")])
        add(f"Deck {k}: hotcues 1-4, blue", [d + f"{i} (blue)" for i in range(1, 5)])
        add(f"Deck {k}: hotcues 1-4, green", [d + f"{i} (green)" for i in range(1, 5)])
        add(f"Deck {k}: sample buttons 1-4", [d + f"Sample {i}" for i in range(1, 5)])
        add(f"Deck {k}: Loop In, Loop Out, Load", [d + x for x in ("In", "Out", "Load")])
        add(f"Deck {k}: pitch bend + and -", [d + "Tempo up", d + "Tempo down"])
        add(f"Deck {k}: deck select button", [d + f"Deck {o} button"])
        add(f"Deck {k}: display indicators (Master, Keylock, Deck {k}, Deck {o}, Samples, On Air)",
            [d + x for x in ("Master", "Keylock", f"Deck {k}", f"Deck {o}", "Samples", "On Air")])
        add(f"Deck {k}: 7-segment digit 1 (all segments + dot)", [d + f"Digit 1 - {s}" for s in "ABCDEFG"] + [d + "Digit 1 - dot"])
        add(f"Deck {k}: 7-segment digit 2 (all segments + dot)", [d + f"Digit 2 - {s}" for s in "ABCDEFG"] + [d + "Digit 2 - dot"])
    for c in "ABCD":
        ch = f"Channel {c}: "
        add(f"Channel {c}: crossfader assign arrows < >", [ch + "<", ch + ">"])
        add(f"Channel {c}: level meter, 6 LEDs + clip", [ch + f"Meter {i}" for i in range(1, 7)] + [ch + "Meter clip"])
        add(f"Channel {c}: active / cue", [ch + "Active", ch + "Cue"])
        add(f"Channel {c}: FX 1 and FX 2 assign", [ch + "FX1", ch + "FX2"])
    for f in ("FX1", "FX2"):
        add(f"{f}: dry/wet, 1, 2, 3, Mode", [f"{f}: {x}" for x in ("dry/wet", "1", "2", "3", "Mode")])
    add("Master: Quant, Headphone, Master, Snap, Warning", [f"Master: {x}" for x in ("Quant", "Headphone", "Master", "Snap", "Warning")])
    add("Master: Master, Snap, Quant, Browser buttons", [f"Master: {x}" for x in ("Master button", "Snap button", "Quant button", "Browser button")])
    add("Loop recorder: Rec, Size, Play, Undo", [f"Master: {x}" for x in ("Rec", "Size", "Play button", "Undo button")])
    return g

def drain(dev, stop):
    import usb.core
    while not stop.is_set():
        try:
            dev.read(0x84, 512, timeout=50)
        except usb.core.USBError:
            pass

def main():
    import s4_live as S
    args = sys.argv[1:]
    dev = S.start_device(False)
    if "--auto" in args:
        dev.write(S.EP_CMD_OUT, bytes([0x0b, 0xff, 0x04, 0x05]), timeout=1000)
        try:
            print("auto message reply:", bytes(dev.read(S.EP_CMD_IN, 512, timeout=1000)).hex())
        except Exception as e:
            print("no reply to the auto message command:", e)
    chunks = "--chunks" in args
    stop = threading.Event()
    threading.Thread(target=drain, args=(dev, stop), daemon=True).start()
    every = sorted(set(L.LED.values()))
    try:
        write_leds(dev, [(n, 0) for n in range(192)], chunks)
        if "--digits" in args:
            for value, label in ((1, "1"), (2, "2"), (4, "4"), (8, "8"), (16, "16"), (32, "32"),
                                 (102, "1/2  (shown as 2 with the dot)"), (104, "1/4  (4 with the dot)"),
                                 (108, "1/8  (8 with the dot)"), (116, "1/16 (16 with the dot)"), (0, "blank")):
                print(f"  both displays: {label}   (CC value {value})", flush=True)
                pairs = list(L.display_leds("A", value).items()) + list(L.display_leds("B", value).items())
                write_leds(dev, pairs, chunks)
                time.sleep(1.4)
        elif "--allon" in args:
            print("all LEDs on for 4 s ..."); write_leds(dev, [(n, L.BRIGHT_MAX) for n in every], chunks)
            time.sleep(4)
        else:
            sel = args[args.index("--group") + 1] if "--group" in args else ""
            for label, nums in groups():
                if sel and sel not in label:
                    continue
                print(f"  lighting: {label}   (LED numbers {nums[0]}..{nums[-1]})", flush=True)
                write_leds(dev, [(n, L.BRIGHT_MAX) for n in nums], chunks)
                time.sleep(1.3)
                write_leds(dev, [(n, 0) for n in nums], chunks)
                time.sleep(0.15)
            if not sel:
                print("  brightness steps on Deck A Play: 4, 10, 18, 31")
                for v in (4, 10, 18, 31):
                    write_leds(dev, [(L.LED["Deck A: Play"], v)], chunks); time.sleep(0.9)
    except KeyboardInterrupt:
        pass
    finally:
        try:
            write_leds(dev, [(n, 0) for n in range(192)], chunks)
        except Exception:
            pass
        stop.set()
    print("done.")

if __name__ == "__main__":
    main()
