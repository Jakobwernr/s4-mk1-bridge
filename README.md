# s4-mk1-bridge: Traktor Kontrol S4 MK1 on macOS without the Native Instruments driver

Native Instruments' driver for the Kontrol S4 MK1 officially supports macOS only up to 10.11 El Capitan, and it
does not run on Apple Silicon Macs. This project makes the S4 MK1 work again with Traktor Pro on current macOS,
without NI's driver: it talks to the S4 over USB, turns everything
it sends into MIDI for Traktor's Generic MIDI device, turns Traktor's MIDI output into the S4's lights,
and can play Traktor's audio through the S4's outputs.

```
S4 <--USB--> s4_audio (C) <--Unix socket--> s4_bridge.py <--MIDI "S4 MK1 Bridge"--> Traktor
                 ^                                                                     |
                 +------------- audio (optional, BlackHole 16ch) <---------------------+
```
`s4_audio` is the only program that opens the S4: it reads the controls, writes the LEDs and, with `--audio`,
streams the audio. `s4_bridge.py` does the MIDI side. `s4_service.py` (started by `start_s4.command` or by the
Traktor watcher that `install_autostart.sh` installs) runs both and restarts them after unplugging or USB errors.

**Works:** all buttons, faders, knobs, encoders, jog wheels (scratch when touched, progressive tempo bend
when not touched), all LEDs (buttons, deck indicators, level meters), the two 7-segment loop-size displays,
and audio out (master on outputs 1/2, headphones on 3/4).
**Not available:** the master and headphone volume knobs are analog in the hardware and never reach the
computer (they still set the S4's own output levels). The S4's audio inputs are not used.

Tested with Traktor Pro 3.11.1 on one S4 MK1. Reverse-engineered and unofficial, see the end of this page.

## Requirements
- macOS with [Homebrew](https://brew.sh) and the Xcode command line tools (`xcode-select --install`)
- Python 3 (the one Homebrew or the system provides is fine)
- Traktor Pro 3 (tested with 3.11.1)
- For audio through the S4: [BlackHole 16ch](https://github.com/ExistentialAudio/BlackHole) (`brew install --cask blackhole-16ch`)

## Install
```
git clone https://github.com/Jakobwernr/s4-mk1-bridge.git
cd s4-mk1-bridge
./setup.sh
```
`setup.sh` installs libusb and libsamplerate, makes a Python environment (`.venv`) with pyusb and python-rtmidi,
and builds `s4_audio`. If a script won't start: `chmod +x *.sh *.command`.

## Get your S4 mapping into Traktor (once)
Traktor only uses its S4 mappings with NI's driver, so the bridge presents the S4 as a Generic MIDI device and
the mapping has to be converted to it. No mapping is included: convert the one you want to use. The DJ TechTools
[S4 MK1 mapping](https://maps.djtechtools.com/mappings/2) (v2.0.7) and edits of it are tested.

1. Start the bridge (`./start_s4.command`, see below) so that the MIDI ports "S4 MK1 Bridge" exist.
2. In Traktor: Preferences > Controller Manager > Add... and import the S4 MK1 mapping you want (it appears as a
   "Traktor Kontrol S4" device). Skip this if it is already there.
3. Export Traktor's settings including the controller mappings (Preferences > Export), e.g. to `Traktor_Settings.tsi`.
4. Convert it:
   ```
   .venv/bin/python s4_to_midi_tsi.py Traktor_Settings.tsi S4_MK1_GenericMIDI.tsi
   ```
   It lists the S4 MK1 mappings it found and converts the last one you added (`--block N` picks another).
5. In the Controller Manager: Add... > Generic MIDI, then on that device Import... > `S4_MK1_GenericMIDI.tsi`.
   In-Port and Out-Port must both be **S4 MK1 Bridge**. You can remove the S4 device from step 2.

The converter keeps the input assignments, the LED outputs, the level meters and the loop-size displays, and adds
the stepless tempo-bend assignments for the jog wheels (one per jog assignment). It prints what it could not
convert. It builds on `template_GenericMIDI.tsi` (a Generic MIDI device without assignments, ports
"S4 MK1 Bridge"); `--template` takes another one.

## Run
There are three ways to run the bridge. Options such as `--audio` (see below) work with all of them.

- **Automatically with Traktor (recommended):** `./install_autostart.sh` (add `--audio` if you use the S4's audio
  outputs). From then on, also after every login, a small watcher keeps the MIDI ports "S4 MK1 Bridge" open and
  starts the bridge whenever Traktor runs, however you open Traktor; when you quit Traktor, the bridge stops and the
  S4 is free again. Remove it with `./uninstall_autostart.sh`. It runs with `ProcessType Interactive`, so macOS does
  not throttle it like a background job. Log: `~/Library/Logs/s4-bridge.log` (started afresh over 20 MB).
  If Traktor was already open when you installed it, restart Traktor once so that it finds the ports.
- **For one Traktor session:** `./start_s4.command --traktor-session`. The bridge opens its MIDI ports, then opens
  Traktor (found by its bundle ID) and stops when you quit Traktor with Cmd-Q, even if the S4 is unplugged. If a
  bridge is already running (e.g. the watcher), it only opens Traktor.
- **By hand:** `./start_s4.command` (or double-click it). Stop with Ctrl-C. Start it before Traktor, so that the MIDI
  ports exist. `./start_s4.command --print` shows every MIDI/LED event.

In every mode:
- The bridge waits for the S4 if it isn't plugged in and reconnects after unplugging. The MIDI ports stay open
  meanwhile, so Traktor keeps its connection, and after a reconnect the LEDs come back the way Traktor last set them.
- Only one bridge runs at a time. A second one started by hand says so and waits until the other one stops.
- **Control positions:** with the watcher and in a Traktor session, the bridge sends the known fader and knob positions
  as soon as Traktor listens (a second after Traktor first talks to the "S4 MK1 Bridge" port; after 30 s at the latest,
  or after 8 s with `--no-leds`), so Traktor's mixer matches the hardware. This and the S4's first report skip the FX
  knobs, so your effect presets keep their values until you move a knob. If the S4 has sent no positions yet, move one
  fader slightly. `./start_s4.command --sync` makes the running bridge send all known positions, including FX.
- **Moving the folder:** run `./uninstall_autostart.sh`, move the folder, then `rm -rf .venv && ./setup.sh`
  (the Python environment contains absolute paths) and `./install_autostart.sh` again.

## Audio through the S4 (optional)
Traktor plays to the virtual device **BlackHole 16ch**; `s4_audio` reads it and sends it to the S4 over USB
(the drift between the Mac's and the S4's clocks is compensated by a resampler).
1. `brew install --cask blackhole-16ch` (once).
2. Traktor: Audio Setup device = BlackHole 16ch, sample rate 44.1 kHz (same in Audio MIDI Setup); Output Routing =
   Internal Mixing, Output Master = channels 1/2, Output Monitor = channels 3/4.
3. Run `./start_s4.command --audio`. Extra options for `s4_audio`: `--audio-opts "--buffer-ms 10 --gain -3"`
   (list at the top of `s4_audio.c`).
4. The first run asks for microphone permission for the terminal app (BlackHole is an input device to macOS).
- With the watcher: `./install_autostart.sh --audio`. Run `./start_s4.command --audio` from a terminal once first,
  because macOS may not show the microphone prompt for a background job.
- Test tones without Traktor (bridge stopped): `./s4_audio --test-source`.
- Latency is about 1.5 x the Traktor buffer + ring buffer + the USB lead (12 ms by default, `--lead`);
  a smaller Traktor buffer lowers it.
- Traktor's master and headphone signal often reaches 0 dBFS. The status line counts clipped samples (`clips`);
  lower the level in Traktor or use `--audio-opts "--gain -2"`.
- **Status line** (every 5 s): `fill` = ring buffer fill and the clock correction in ppm (the S4 clock is typically
  80-130 ppm below the Mac's), `underruns/skips` = short dropouts, `USB chk-err` = check-byte errors, `restarts` =
  in-process restarts of the USB audio, `max-gap` = longest pause between USB callbacks, `in dBFS` = peak of
  channels 1-4 from Traktor.
- **Recovery:** short host stalls (track loading, Traktor opening the device) give a dropout of some tens of ms and
  no further problems. If the S4 flags a stream fault, `s4_audio` restarts the USB audio itself. If that fails, or
  on a hard USB error, it exits and the service starts it again with a device reset (a gap of a few seconds).
  The controls and LEDs reconnect by themselves.

## Options
| Option | Default | Effect |
|---|---|---|
| `--audio` | off | also play Traktor's audio through the S4 |
| `--audio-opts "..."` | | options for `s4_audio` (list at the top of `s4_audio.c`) |
| `--traktor-session` | off | open Traktor, sync the control positions when it listens, stop when Traktor quits |
| `--watch-traktor` | off | the watcher mode `install_autostart.sh` uses: MIDI ports always open, bridge only while Traktor runs |
| `--traktor-process NAME` | from bundle ID | process name the watcher looks for, if it does not find Traktor by itself |
| `--sync` | | on its own (`./start_s4.command --sync`): make the running bridge resend all control positions, FX included |
| `--bend-depth D` | 0.60 | wheel turned untouched = stepless tempo bend; strongest bend as a fraction of tempo (0.6 = 60 %) |
| `--bend-ref N` | 750 | wheel speed (ticks/s) that gives full bend; lower = bends more at the same speed |
| `--bend-exp X` | 1.15 | curve: 1 = linear, bigger = finer at slow speeds |
| `--jog-div N` | 15 | scratch (wheel touched): wheel ticks divided by N; lower = the track moves more |
| `--no-leds` | off | don't drive the S4's LEDs |
| `--led-chunks` | off | pack up to 16 LED changes into one USB write (as the NI driver did); check first with `.venv/bin/python s4_ledtest.py --chunks --allon` |
| `--no-reset` | off | don't re-enumerate the S4 when `s4_audio` starts |
| `--print` | off | print events |

## Troubleshooting
- **"S4 not found: waiting for it to be plugged in"** although it is plugged in, or **"claim_interface"** errors:
  another program holds the S4 (NI software, a browser that grabs USB devices such as Arc or Chromium, one of the
  test tools below). Quit it and replug the S4. The service retries by itself and takes over as soon as the S4 is free.
- **Controls move nothing in Traktor**: check that the Generic MIDI In-Port is "S4 MK1 Bridge".
- **LEDs stay dark**: check that the Out-Port is "S4 MK1 Bridge"; run with `--print` and look for `LED ...` lines.
- **Check the LEDs on their own** (bridge stopped): `.venv/bin/python s4_ledtest.py --allon`.
- **Audio drops out or stops**: look at the lines around `FIRST CHECK-BYTE MISMATCH`, `S4 flagged a stream fault`
  and `restart failed` in the log, and include only these lines in a bug report.

## How it works
USB: vendor ID 0x17CC, product 0xBAFF, one vendor-specific interface. Start-up = set configuration 1,
alternate setting 1, write `01` to bulk OUT 0x01 (reply on 0x81).
- **Input** arrives on bulk IN 0x84 as 32-byte "digital" messages (`00 00 ...`, sent on change: buttons as
  bit masks, encoders as 4-bit counters, jogs) and 96-byte "analog" reports (`00 02 ...`, 12-bit big-endian
  words). The byte map is in `s4_map.py`.
- **Jog wheels:** every jog message is one tick; one byte counts ticks up (clockwise) or down. The 24-bit field
  around it is a free-running timer, not a position.
- **LEDs:** write `[LED number][brightness 0..31]` to bulk OUT 0x08 (numbers from the Linux driver
  snd-usb-caiaq, see `s4_leds.py`).
- **Audio:** isochronous OUT 0x06 / IN 0x82, 4 channels of 24-bit samples with a check byte each, format from
  snd-usb-caiaq; details at the top of `s4_audio.c`.
- **MIDI layout** (`.venv/bin/python s4_bridge.py --layout` writes it to `s4_midi_layout.json`): buttons and jog
  touch = notes on channel 1; analog controls = 14-bit CC pairs (MSB on CC n, LSB on CC n+32) on channels 1-2;
  endless encoders and jogs = relative CC (7Fh/01h) on channel 3; jog bend = 14-bit CC on channel 2 (CC 2/34 left,
  3/35 right); LEDs = notes on channel 4 (LED 0-127) and 5 (LED 128-191), velocity = brightness;
  level meters = CC 0-3 on channel 6 (linear level, drawn in dB); loop-size displays = CC 0/1 on
  channel 7 (1-99 beats, 100+n = fraction 1/n with the dot, 0 = blank).

## Files
- `s4_service.py` runs everything (single instance, restarts, log size, Traktor session and watcher);
  `start_s4.command` starts it by hand, `install_autostart.sh` / `uninstall_autostart.sh` install / remove the watcher.
- `s4_audio.c` + `s4_engine.h` (ring buffer and resampler): the USB side, built by `./build_audio.sh`. Rebuild after
  every change of a `.c` or `.h` file.
- `s4_bridge.py` (MIDI side), `s4_map.py` (input byte map), `s4_leds.py` (LED table, meters, displays).
- `s4_to_midi_tsi.py` (mapping converter) and `template_GenericMIDI.tsi` (empty Generic MIDI device it builds on).
- Tools used to decode the device: `s4_live.py` (stream viewer), `s4_learn.py`, `s4_jogtest.py`, `s4_ledtest.py`.
  They open the S4 directly through pyusb, so stop the bridge first, and run them with `.venv/bin/python`.

## Known limitations
- The very first encoder click after the bridge starts can be lost (the device only sends changes).
- Level meter and jog curves are tuned by feel; the constants are at the top of `s4_leds.py` and `s4_bridge.py`.
- Audio: occasional stream faults and short dropouts remain (see "Recovery"); their cause is not known. In a
  97-minute test with real DJing there were about ten short dropouts, mostly while loading tracks.
- 48 kHz and the S4's audio inputs are untested; only 44.1 kHz output is used.

## Ideas for further development
- **A CoreAudio plug-in instead of BlackHole.** An AudioServerPlugIn (a driver that runs inside macOS's audio
  system) can open the S4's USB interface itself with only an ad-hoc signature: no kernel extension and no
  security changes (shown by s4mk1-revival-macos, below). The S4 would then appear as a real 4-in / 4-out audio
  device clocked by the S4 itself. That would remove BlackHole, the resampler and their extra latency, and make
  the S4's audio inputs usable. The plug-in would take over the USB side of `s4_audio` and serve the same
  control socket, so `s4_bridge.py` and the MIDI mapping stay as they are. Note: reusing code from
  s4mk1-revival-macos (GPL-2.0-only) would make the combined work GPL-2.0-only.
- Convert the remaining output ("Center.Preview Play" has no LED yet).

## Related projects
- [s4mk1-revival-macos](https://github.com/almoretti/s4mk1-revival-macos): the opposite approach. A kernel
  extension makes Traktor Pro 4 recognise the S4 as a native S4 (no MIDI mapping), and a CoreAudio plug-in
  handles USB, audio, controls and LEDs. Closer to the original experience, but it needs Reduced Security,
  kext signature checks turned off and a trip to recovery mode; tested with Traktor Pro 4.5 on macOS 26.
  This project needs no changes to macOS security and is tested with Traktor Pro 3.
- [dekkr-s4mk1](https://github.com/Ouille/dekkr-s4mk1): a USB probe and MIDI bridge for the S4 MK1 in Rust
  (in French), made for a web DJ app; controls only, no LEDs or audio.

## Credits
- The LED numbers and the audio format come from the Linux kernel driver snd-usb-caiaq (`sound/usb/caiaq`).
- The rest was decoded from USB captures and learn sessions with the tools in this repository.

## License
GPL-2.0-or-later, see [LICENSE](LICENSE). Not affiliated with or endorsed by Native Instruments; Traktor and
Kontrol are trademarks of Native Instruments. Use at your own risk.
