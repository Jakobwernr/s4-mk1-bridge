#!/usr/bin/env python3
"""Synthetic jog test for Traktor (no S4 and no bridge needed).

Sends jog-turn messages with known sizes and rates to Traktor through the same
virtual MIDI source as the bridge ("S4 MK1 Bridge"), so we can measure how Traktor
itself responds, independent of the hardware.

Modes:
  python s4_jogtest.py          low-rate calibration (value 1 at slow, steady rates)  <- use this now
  python s4_jogtest.py bend     BEND mode: wheel NOT touched, deck PLAYING (use this for beat-matching feel)
  python s4_jogtest.py bendcc   sends fixed values to the stepless-bend control (Tempo Bend (Stepless) assignment)
  python s4_jogtest.py sat      the first test (fixed total, growing message size)
  add "right" to test the right wheel

Before you start:
  * STOP s4_bridge.py (two sources with the same name would confuse Traktor)
  * Import S4_MK1_GenericMIDI.tsi again so the jog settings are at the mapping's defaults
  * Load a track on the LEFT deck and PAUSE it somewhere in the middle
For every test the script simulates "finger on the wheel" (jog touch) and turns the wheel
clockwise by a fixed total, then asks how many seconds the track moved.

  python s4_jogtest.py          left wheel
  python s4_jogtest.py right    right wheel
Results are saved to ~/s4_jogtest.json
"""
import json, os, sys, time
import s4_bridge as B

TOTAL = 2000                      # counts sent per test in "sat" mode
# "sat": (counts per MIDI message, milliseconds between messages), TOTAL counts each
TESTS_SAT = [(1, 3), (2, 3), (4, 3), (8, 3), (16, 3), (32, 3), (63, 3), (4, 12), (1, 12)]
# "cal": (value per message, milliseconds between messages, number of messages)
TESTS_CAL = [(1, 0, 1),        # one single message
             (1, 2000, 4),     # 4 messages, 2 s apart
             (1, 500, 10),     # 2 per second
             (1, 200, 25),     # 5 per second
             (1, 100, 50),     # 10 per second
             (1, 50, 100),     # 20 per second
             (1, 20, 250),     # 50 per second
             (4, 200, 25)]     # 5 per second, but value 4
# "bend": deck PLAYING, no touch. (value, milliseconds between messages); every test lasts DURATION_BEND seconds.
DURATION_BEND = 20
TESTS_BEND = [(0, 0),        # control: nothing is sent (shows your clock-reading error)
              (1, 2000), (1, 500), (1, 200), (1, 100), (1, 50), (1, 20),
              (4, 200)]
OUT = os.path.expanduser("~/s4_jogtest.json")

def rel(d): return d if d > 0 else 128 + d

def wait_until(t):
    while time.perf_counter() < t:
        pass

def run_phase(send, jog, touch, size, interval_ms, total=TOTAL, settle=0.25, n=None):
    """Send n messages of value `size` every interval_ms (n defaults to total/size)."""
    ch = jog["channel"] - 1
    send([0x90 | (touch["channel"] - 1), touch["note"], 127])       # finger on
    time.sleep(settle)
    n = round(total / size) if n is None else n
    t = time.perf_counter()
    for i in range(n):
        send([0xB0 | ch, jog["cc"], rel(size)])
        t += interval_ms / 1000
        if i < n - 1:
            wait_until(t)
    time.sleep(settle)
    send([0x80 | (touch["channel"] - 1), touch["note"], 0])        # finger off
    return n

def run_bend(send, jog, value, interval_ms, duration=None):
    """No touch message: send `value` every interval_ms for `duration` seconds."""
    duration = DURATION_BEND if duration is None else duration
    if value == 0:
        time.sleep(duration); return 0
    n = int(duration * 1000 / interval_ms)
    t = time.perf_counter()
    for i in range(n):
        send([0xB0 | (jog["channel"] - 1), jog["cc"], rel(value)])
        t += interval_ms / 1000
        wait_until(t)
    return n

def main_bend(midi, jog, side):
    print(f"{side} wheel, BEND mode. Deck PLAYING at normal speed, hands OFF the wheel, no sync/tempo changes.")
    results = []
    try:
        for k, (value, ms) in enumerate(TESTS_BEND, 1):
            what = "nothing is sent (control)" if value == 0 else f"value {value} every {ms} ms ({1000/ms:g} messages per second)"
            input(f"\n[{k}/{len(TESTS_BEND)}] {what}, for {DURATION_BEND} s.\n"
                  f"   Read the deck clock, press ENTER, and read the clock again when you hear the beep ... ")
            n = run_bend(midi.send_message, jog, value, ms)
            print("\a   --- END ---")
            ans = input("   By how many SECONDS did the deck clock advance between start and beep? (whole seconds are fine): ").strip()
            try: adv = float(ans.replace(",", "."))
            except ValueError: adv = None
            results.append({"value": value, "interval_ms": ms, "messages": n, "duration_s": DURATION_BEND,
                            "clock_advance_s": adv, "extra_s": None if adv is None else adv - DURATION_BEND})
            json.dump(results, open(OUT, "w"), indent=1)
    except (KeyboardInterrupt, EOFError):
        print("\nstopped.")
    finally:
        midi.close_port()
    print(f"\nsaved {len(results)} results to {OUT}")
    for r in results:
        if r["extra_s"] is not None:
            print(f"  value {r['value']} every {r['interval_ms']} ms -> clock advanced {r['clock_advance_s']:g} s (extra {r['extra_s']:+g} s)")

BENDCC_STEPS = [0.0, 0.02, 0.05, 0.10, 0.25, 0.50, 1.00, -0.05, -0.25, -1.00]   # fraction of the half range
BENDCC_HOLD = 6

def send_bend(send, bend, frac):
    v14 = 8192 + round(max(-1.0, min(1.0, frac)) * 8191)
    send([0xB0 | (bend["channel"] - 1), bend["cc_msb"], v14 >> 7])
    send([0xB0 | (bend["channel"] - 1), bend["cc_lsb"], v14 & 127])

def main_bendcc(midi, lay, side):
    bend = lay["analog"][f"{side}.JogBend"]
    print(f"{side} bend control = channel {bend['channel']}, CC {bend['cc_msb']} + {bend['cc_lsb']} (14-bit).")
    print("Deck PLAYING at normal speed, hands off everything. Watch the deck's BPM display (or listen for pitch changes).")
    results = []
    try:
        for k, frac in enumerate(BENDCC_STEPS, 1):
            input(f"\n[{k}/{len(BENDCC_STEPS)}] bend value {frac*100:+.0f}% of the half range, held for {BENDCC_HOLD} s.\n"
                  f"   Press ENTER, then read the BPM display when you hear the beep ... ")
            t_end = time.perf_counter() + BENDCC_HOLD
            beeped = False
            while time.perf_counter() < t_end:
                send_bend(midi.send_message, bend, frac)
                if not beeped and time.perf_counter() > t_end - BENDCC_HOLD / 2:
                    print("\a   >>> read the BPM now"); beeped = True
                time.sleep(0.02)
            send_bend(midi.send_message, bend, 0.0)           # back to centre
            ans = input("   BPM shown at the beep (or a few words, e.g. 'no change', 'higher pitch'): ").strip()
            results.append({"fraction_of_half_range": frac, "reading": ans})
            json.dump(results, open(OUT, "w"), indent=1)
            time.sleep(1.0)
    except (KeyboardInterrupt, EOFError):
        print("\nstopped.")
    finally:
        send_bend(midi.send_message, bend, 0.0)
        midi.close_port()
    print(f"\nsaved {len(results)} results to {OUT}")
    for r in results:
        print(f"  {r['fraction_of_half_range']*100:+4.0f}% -> {r['reading']}")

def main():
    import rtmidi
    side = "Right" if "right" in [a.lower() for a in sys.argv[1:]] else "Left"
    lay = B.build_layout()
    jog, touch = lay["jogs"][f"{side}.Jog.Encoder"], lay["touch"][f"{side}.Jog.Touch"]
    midi = rtmidi.MidiOut(); midi.open_virtual_port("S4 MK1 Bridge")
    if "bendcc" in [a.lower() for a in sys.argv[1:]]:
        return main_bendcc(midi, lay, side)
    if "bend" in [a.lower() for a in sys.argv[1:]]:
        return main_bend(midi, jog, side)
    cal = "sat" not in [a.lower() for a in sys.argv[1:]]
    results = []
    print(f"{side} wheel, mode {'cal' if cal else 'sat'}. Track loaded and PAUSED on that side's deck?")
    tests = TESTS_CAL if cal else [(sz, ms, None) for sz, ms in TESTS_SAT]
    try:
        for k, (size, ms, n) in enumerate(tests, 1):
            n_msgs = n if n is not None else round(TOTAL / size)
            dur = max(0, n_msgs - 1) * ms / 1000
            what = (f"{n_msgs} message(s) of value {size}, one every {ms} ms" if cal
                    else f"{size} counts per message, one message every {ms} ms")
            input(f"\n[{k}/{len(tests)}] {what} (takes about {dur:.1f} s).\n"
                  f"   Note the deck time, then press ENTER ... ")
            run_phase(midi.send_message, jog, touch, size, ms, n=n_msgs)
            ans = input("   How many SECONDS did the track move? (forward = +, backward = -, none = 0; decimals are fine): ").strip()
            try: moved = float(ans.replace(",", "."))
            except ValueError: moved = None
            results.append({"value": size, "interval_ms": ms, "messages": n_msgs, "seconds_moved": moved})
            json.dump(results, open(OUT, "w"), indent=1)
    except (KeyboardInterrupt, EOFError):
        print("\nstopped.")
    finally:
        midi.close_port()
    print(f"\nsaved {len(results)} results to {OUT}")
    for r in results:
        if r["seconds_moved"] is not None:
            print(f"  {r['messages']:4d} x value {r['value']:2d} every {r['interval_ms']:g} ms -> {r['seconds_moved']:+.1f} s")

if __name__ == "__main__":
    main()
