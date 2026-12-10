#!/usr/bin/env python3
"""Convert the S4 MK1 mapping inside a Traktor .tsi into a Generic MIDI mapping
that matches the layout of s4_bridge.py: inputs, jog bend, LEDs, level meters and
the 7-segment displays.

  python s4_to_midi_tsi.py SOURCE.tsi OUT.tsi [--block N] [--template T.tsi [--full]]
  python s4_to_midi_tsi.py --trim IN.tsi OUT.tsi
  python s4_to_midi_tsi.py --make-template IN.tsi OUT.tsi

SOURCE   a Traktor settings export that contains an S4 MK1 mapping (a "Traktor.Kontrol S4" device)
OUT      the converted file; import it into a Generic MIDI device in Controller Manager
--block N     which S4 MK1 device of SOURCE to convert (the list is printed; default = the last
              "User" one, i.e. the last S4 mapping you added)
--template T  a Traktor export with a "Generic MIDI" device to build on (default:
              template_GenericMIDI.tsi next to this script: no assignments, ports "S4 MK1 Bridge")
--full        keep everything else of the template (its settings and other devices) in OUT;
              without it OUT holds only the Generic MIDI device, like a Controller Manager export
--trim        reduce an older (full) converted file to its Generic MIDI device
--make-template  make a template from a converted file (its Generic MIDI device without assignments)
"""
import base64, collections, os, re, struct, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import s4_bridge as B

def u32(b, o): return struct.unpack(">I", b[o:o+4])[0]
def chunk(tag, payload): return tag + struct.pack(">I", len(payload)) + payload

def children(b):
    out, i = [], 0
    while i < len(b):
        tag, ln = b[i:i+4], u32(b, i+4)
        out.append((tag, b[i+8:i+8+ln])); i += 8 + ln
    assert i == len(b), "chunk lengths do not add up"
    return out

def utf16(b, o):
    n = u32(b, o); return b[o+4:o+4+2*n].decode("utf-16-be"), o + 4 + 2*n
def enc_str(s): return struct.pack(">I", len(s)) + s.encode("utf-16-be")

# ---- blob <-> list of devices -------------------------------------------------
ENTRY = re.compile(rb'(<Entry Name="DeviceIO.Config.Controller" Type="3" Value=")([^"]*)(")')
def read_blob(path):
    raw = open(path, "rb").read()
    m = ENTRY.search(raw)
    if not m: sys.exit(f"{path}: no DeviceIO.Config.Controller entry")
    return raw, m, base64.b64decode(m.group(2))

def parse_blob(blob):
    assert blob[:4] == b"DIOM" and 8 + u32(blob, 4) == len(blob), "unexpected blob layout"
    top = children(blob[8:])
    devs_payload = dict(top)[b"DEVS"]
    count = u32(devs_payload, 0)
    devices = []
    for tag, pl in children(devs_payload[4:]):
        assert tag == b"DEVI"
        name, o = utf16(pl, 0)
        ddat = children(pl[o:])
        assert len(ddat) == 1 and ddat[0][0] == b"DDAT"
        devices.append((name, children(ddat[0][1])))
    assert count == len(devices)
    return [t for t in top if t[0] != b"DEVS"], devices

def build_blob(other_top, devices):
    devi = b""
    for name, kids in devices:
        ddat = chunk(b"DDAT", b"".join(chunk(t, p) for t, p in kids))
        devi += chunk(b"DEVI", enc_str(name) + ddat)
    devs = chunk(b"DEVS", struct.pack(">I", len(devices)) + devi)
    return chunk(b"DIOM", b"".join(chunk(t, p) for t, p in other_top) + devs)

# ---- DDCB (assignments + bindings) ----------------------------------------------
def parse_ddcb(payload):
    kids = dict(children(payload))
    cmas, dcbm = kids[b"CMAS"], kids[b"DCBM"]
    cm = []
    for tag, pl in children(cmas[4:]):
        assert tag == b"CMAI"
        cm.append((u32(pl, 0), u32(pl, 4), u32(pl, 8), pl[12:]))   # idx, z, cmd, CMAD chunk
    bm = {}
    for tag, pl in children(dcbm[4:]):
        assert tag == b"DCBM"
        name, _ = utf16(pl, 4); bm[u32(pl, 0)] = name
    return cm, bm

def build_ddcb(cm, bm):
    cmas = struct.pack(">I", len(cm)) + b"".join(
        chunk(b"CMAI", struct.pack(">III", i, z, c) + cmad) for i, z, c, cmad in cm)
    dcbm = struct.pack(">I", len(cm)) + b"".join(
        chunk(b"DCBM", struct.pack(">I", i) + enc_str(bm[i])) for i, _, _, _ in cm)
    return chunk(b"CMAS", cmas) + chunk(b"DCBM", dcbm)


def fix_control_table(dddc, pair_names, encoder_names):
    """Traktor keeps a control-table entry for every 14-bit pair ("ChNN.CC.LSB+ChNN.CC.MSB",
    max value 16383). Without it the pair binding is not recognised, so add the missing ones."""
    sections, added, reset = [], 0, []
    for tag, p in children(dddc):
        if tag == b"DDCI":
            count = u32(p, 0); entries = p[4:]
            # reset the encoder-mode field of our encoder CCs to the default (1): the template
            # export still carries the value left over from the jog-mode experiment
            fixed = b""
            for t2, q in children(entries):
                nm, o = utf16(q, 0)
                if nm in encoder_names:
                    a, b_, c, d, e = struct.unpack(">IIfII", q[o:o + 20])
                    if d != 1:
                        q = q[:o] + struct.pack(">IIfII", a, b_, c, 1, e) + q[o + 20:]
                        reset.append(nm)
                fixed += chunk(t2, q)
            entries = fixed
            have = set(utf16(q, 0)[0] for _, q in children(entries))
            new, n_new = b"", 0
            for name in pair_names:
                if name not in have:
                    new += chunk(b"DCDT", enc_str(name) + struct.pack(">IIfII", 7, 0, 16383.0, 1, 0xFFFFFFFF))
                    n_new += 1
            added += n_new
            p = struct.pack(">I", count + n_new) + entries + new
        sections.append((tag, p))
    return b"".join(chunk(t, p) for t, p in sections), added, reset

# ---- name translation -------------------------------------------------------------
NOTE = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
def note_name(n): return f"{NOTE[n % 12]}{n // 12 - 1}"

def bindings():
    lay, out = B.build_layout(), {}
    for kind in ("buttons", "touch"):
        for n, v in lay[kind].items(): out[n] = f"Ch{v['channel']:02d}.Note.{note_name(v['note'])}"
    for n, v in lay["analog"].items():
        out[n] = f"Ch{v['channel']:02d}.CC.{v['cc_lsb']:03d}+Ch{v['channel']:02d}.CC.{v['cc_msb']:03d}"
    for kind in ("encoders", "jogs"):
        for n, v in lay[kind].items(): out[n] = f"Ch{v['channel']:02d}.CC.{v['cc']:03d}"
    return out

NORM = lambda s: re.sub(r"[\s._/]", "", s).lower()
ALIAS = {"Front.Cue Mix": "Center.CueMix", "Center.Master": "Center.MasterButton"}
for c in "ABCD":
    ALIAS.update({f"{c}.Cue": f"Mixer.{c}.Cue", f"{c}.FX.On 1": f"Mixer.{c}.FX1", f"{c}.FX.On 2": f"Mixer.{c}.FX2",
                  f"{c}.Volume": f"Mixer.{c}.Volume", f"{c}.Filter": f"Mixer.{c}.Filter", f"{c}.EQ.Low": f"Mixer.{c}.Low",
                  f"{c}.EQ.Mid": f"Mixer.{c}.Mid", f"{c}.EQ.High": f"Mixer.{c}.High", f"{c}.Gain": f"Mixer.{c}.Gain",
                  f"{c}.Gain Push": f"Mixer.{c}.GainPush"})

def convert(src_cm, src_bm):
    bind = bindings(); bynorm = {NORM(k): k for k in bind}
    def resolve(name):
        if name in ALIAS: return bind.get(ALIAS[name])
        k = bynorm.get(NORM(name))
        return bind.get(k) if k else None
    new_cm, new_bm = [], {}
    stat = collections.Counter(); unmapped = collections.Counter(); per = collections.Counter()
    for idx, z, cmd, cmad in src_cm:
        name = src_bm[idx]
        if z != 0:
            stat["dropped: output (LED/display) assignments"] += 1; continue
        b = resolve(name)
        if b is None:
            stat["dropped: input control not in the map"] += 1; unmapped[name] += 1; continue
        new_cm.append((idx, z, cmd, cmad)); new_bm[idx] = b; per[name] += 1
    stat["kept: input assignments"] = len(new_cm)
    return new_cm, new_bm, stat, unmapped, per


# ---- jog bend assignments (Tempo Bend (Stepless), command 0x194) ----------------------------------
# Record copied from the assignment Traktor itself wrote: fader/knob, Direct, range -1..+1,
# deck target in head word 3, two modifier conditions in the first 6 words after the comment.
BEND_CMD = 0x194
BEND_PAYLOAD = bytes.fromhex("0000000400000001000000030000000000000000000000000000000040a00000000000000000000000000002000000000000000000000000000000000000000000000000000000000000000000000002bf800000000000023f800000000000000000007f0000000000000001000000023d80000000000000")

def cmad_parts(chunk):
    d = chunk[8:]
    w = [struct.unpack(">I", d[k:k + 4])[0] for k in range(0, 52, 4)]
    n = w[12]
    comment = d[52:52 + 2 * n].decode("utf-16-be", errors="replace")
    rest = [struct.unpack(">I", d[52 + 2 * n + k:52 + 2 * n + k + 4])[0]
            for k in range(0, len(d) - 52 - 2 * n - 3, 4)]
    return w[:12], comment, rest

def make_bend_cmad(deck, conditions, comment):
    t = BEND_PAYLOAD
    head = [struct.unpack(">I", t[k:k + 4])[0] for k in range(0, 48, 4)]
    rest = [struct.unpack(">I", t[52 + k:52 + k + 4])[0] for k in range(0, len(t) - 52 - 3, 4)]
    head[3] = deck
    rest[0:6] = conditions
    c = comment.encode("utf-16-be")
    payload = b"".join(struct.pack(">I", x) for x in head) + struct.pack(">I", len(c) // 2) + c \
        + b"".join(struct.pack(">I", x) for x in rest)
    return chunk(b"CMAD", payload)

def add_bend_assignments(src_cm, src_bm, new_cm, new_bm, bind):
    """One bend assignment for every normal 'Jog A/B/C/D' assignment (same deck, same conditions);
    the 'Freeze Mode' jog variants are skipped because the wheel does something else there."""
    next_idx = max(max(src_bm), max(new_bm, default=0)) + 1
    made = collections.Counter()
    for idx, z, cmd, cmad in src_cm:
        name = src_bm[idx]
        if z != 0 or cmd != 0x78 or name not in ("Left.Jog.Encoder", "Right.Jog.Encoder"):
            continue
        head, comment, rest = cmad_parts(cmad)
        if comment not in ("Jog A", "Jog B", "Jog C", "Jog D"):
            continue
        side = "Left" if name.startswith("Left") else "Right"
        new_cm.append((next_idx, 0, BEND_CMD,
                       make_bend_cmad(head[3], rest[0:6], "Bend " + comment[-1])))
        new_bm[next_idx] = bind[f"{side}.JogBend"]
        made[comment] += 1
        next_idx += 1
    return made

# ---- LED / display OUTPUT assignments ------------------------------------------------------------
import s4_leds as LEDS

def convert_outputs(src_cm, src_bm, new_cm, new_bm):
    """Keep the S4 output assignments: single LEDs become the MIDI note the bridge uses for that LED
    (channel 4/5), level meters and the 7-segment displays become one CC each (channel 6/7, the
    bridge draws them; see s4_leds.py). Outputs without an LED are left out."""
    stat, skipped = collections.Counter(), collections.Counter()
    for idx, z, cmd, cmad in src_cm:
        if z != 1:
            continue
        name = src_bm[idx]
        mm = re.match(r"^([ABCD])\.Level Meter$", name)
        if mm:                                   # level meter: one CC per channel, the bridge draws the bar
            new_cm.append((idx, z, cmd, cmad))
            new_bm[idx] = f"Ch{LEDS.METER_MIDI_CH:02d}.CC.{LEDS.METER_CC[mm.group(1)]:03d}"
            stat["kept: level meter assignments"] += 1
            continue
        md = re.match(r"^(Left|Right)\.Display\.7 Segment$", name)
        if md:                                   # loop-size display: value goes out as a CC, the bridge draws it
            new_cm.append((idx, z, cmd, cmad))
            new_bm[idx] = f"Ch{LEDS.DISPLAY_MIDI_CH:02d}.CC.{LEDS.DISPLAY_CC['A' if md.group(1) == 'Left' else 'B']:03d}"
            stat["kept: 7-segment display assignments"] += 1
            continue
        leds = LEDS.tsi_output_to_led(name)
        if leds is None or len(leds) != 1:
            skipped[name] += 1
            continue
        ch, note = LEDS.led_to_midi(LEDS.LED[leds[0]])
        new_cm.append((idx, z, cmd, cmad))
        new_bm[idx] = f"Ch{ch:02d}.Note.{note_name(note)}"
        stat["kept: LED output assignments"] += 1
    stat["not converted: outputs without an LED"] = sum(skipped.values())
    return stat, skipped

def set_out_port(ddpt, port):
    """DDPT = [in-port string][out-port string]; replace the out-port."""
    in_name, o = utf16(ddpt, 0)
    return enc_str(in_name) + enc_str(port)

TSI_HEAD = b'<?xml version="1.0" encoding="UTF-8" standalone="no" ?>\n<NIXML><TraktorSettings>'
def controller_only_tsi(other_top, device):
    """A .tsi that holds only the controller entry with one device, as Controller Manager exports it."""
    b64 = base64.b64encode(build_blob(other_top, [device]))
    return (TSI_HEAD + b'<Entry Name="DeviceIO.Config.Controller" Type="3" Value="' + b64
            + b'"></Entry>\n</TraktorSettings>\n</NIXML>\n')

def generic_midi(devices):
    gm = [d for d in devices if d[0] == "Generic MIDI"]
    if not gm: sys.exit("no 'Generic MIDI' device in the file")
    if len(gm) > 1: print(f"note: {len(gm)} Generic MIDI devices, using the first")
    return gm[0]

def trim(in_path, out_path):
    _, _, blob = read_blob(in_path)
    other_top, devs = parse_blob(blob)
    out = controller_only_tsi(other_top, generic_midi(devs))
    open(out_path, "wb").write(out)
    print(f"wrote {out_path}  ({len(out)//1024} KB, only the Generic MIDI device; {len(devs) - 1} other devices left out)")

DEFAULT_TEMPLATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "template_GenericMIDI.tsi")
TEMPLATE_LABEL = "S4 MK1 Bridge (template, no assignments)"

def make_template(in_path, out_path):
    """Generic MIDI device of IN without any assignment: ports, control tables and settings stay."""
    _, _, blob = read_blob(in_path)
    other_top, devs = parse_blob(blob)
    name, kids = generic_midi(devs)
    label = TEMPLATE_LABEL.encode("utf-16-be")
    new = []
    for t, p in kids:
        if t == b"DDCB": p = build_ddcb([], {})
        elif t == b"DDIC": p = struct.pack(">I", len(label) // 2) + label
        new.append((t, p))
    out = controller_only_tsi(other_top, (name, new))
    open(out_path, "wb").write(out)
    print(f"wrote {out_path}  ({len(out)//1024} KB)")

def title(kids):
    ddic = dict(kids)[b"DDIC"]
    return utf16(ddic, 0)[0] if len(ddic) > 4 else ""

def main():
    args = [a for a in sys.argv[1:]]
    if args[:1] in (["--trim"], ["--make-template"]):
        if len(args) != 3: sys.exit(__doc__)
        return (trim if args[0] == "--trim" else make_template)(args[1], args[2])
    full = "--full" in args
    if full: args.remove("--full")
    block = tpl_path = None
    if "--block" in args:
        i = args.index("--block"); block = int(args[i + 1]); del args[i:i + 2]
    if "--template" in args:
        i = args.index("--template"); tpl_path = args[i + 1]; del args[i:i + 2]
    if len(args) == 3:                       # old form: SOURCE TEMPLATE OUT
        args, tpl_path = [args[0], args[2]], args[1]
    if len(args) != 2: sys.exit(__doc__)
    src_path, out_path = args
    tpl_path = tpl_path or DEFAULT_TEMPLATE
    _, _, src_blob = read_blob(src_path)
    _, devs = parse_blob(src_blob)
    blocks = [(n, k) for n, k in devs if n.startswith("Traktor.Kontrol S4.")]     # MK1 only (MK2 is "S4MK2")
    if not blocks: sys.exit("no S4 MK1 device ('Traktor.Kontrol S4.*') in the source file")
    for i, (n, k) in enumerate(blocks): print(f"S4 MK1 device {i}: {n.split('.')[-1]:8s} mapping name {title(k)!r}")
    users = [i for i, (n, _) in enumerate(blocks) if n.endswith(".User")]
    if block is None:
        block = users[-1] if users else len(blocks) - 1
    src = blocks[block][1]; map_name = title(src) or blocks[block][0]
    print(f"converting device {block}")
    src_cm, src_bm = parse_ddcb(dict(src)[b"DDCB"])
    new_cm, new_bm, stat, unmapped, per = convert(src_cm, src_bm)
    made = add_bend_assignments(src_cm, src_bm, new_cm, new_bm, bindings())
    stat["added: jog bend assignments (Tempo Bend Stepless)"] = sum(made.values())
    out_stat, out_skipped = convert_outputs(src_cm, src_bm, new_cm, new_bm)
    stat.update(out_stat)
    stat.pop("dropped: output (LED/display) assignments", None)

    raw, m, tpl_blob = read_blob(tpl_path)
    other_top, tdevs = parse_blob(tpl_blob)
    gi = next(i for i, (n, _) in enumerate(tdevs) if n == "Generic MIDI")
    label = (map_name + " (Generic MIDI)").encode("utf-16-be")
    kids = []
    for t, p in tdevs[gi][1]:
        if t == b"DDCB": p = build_ddcb(new_cm, new_bm)
        elif t == b"DDIC": p = struct.pack(">I", len(label) // 2) + label
        elif t == b"DDPT": p = set_out_port(p, "S4 MK1 Bridge")
        elif t == b"DDDC":
            pairs = sorted({v for v in new_bm.values() if "+" in v})
            enc = {v for v in new_bm.values() if "+" not in v and ".CC." in v}
            p, added, reset = fix_control_table(p, pairs, enc)
            print(f"  added {added} 14-bit control-table entries ({len(pairs)} pair bindings in use)")
            if reset: print(f"  reset encoder mode to default for: {reset}")
        kids.append((t, p))
    # DDCB payload is the concatenation of its CMAS+DCBM chunks (no extra header)
    tdevs[gi] = ("Generic MIDI", kids)
    if full:
        out = raw[:m.start(2)] + base64.b64encode(build_blob(other_top, tdevs)) + raw[m.end(2):]
    else:
        out = controller_only_tsi(other_top, tdevs[gi])
    open(out_path, "wb").write(out)

    print(f"source: {len(src_cm)} assignments in the S4 mapping")
    for k, v in sorted(stat.items(), key=lambda kv: kv[0]): print(f"  {k}: {v}")
    if unmapped: print("  input controls without a MIDI address:", dict(unmapped))
    if out_skipped: print("  outputs not converted:", dict(out_skipped))
    print(f"wrote {out_path}  ({len(out)//1024} KB)")

if __name__ == "__main__":
    main()
