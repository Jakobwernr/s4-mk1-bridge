# Plan: CoreAudio plug-in instead of BlackHole + s4_audio

Status: planned (2026-12-10). Nothing built yet.

## Goal
The S4 appears in macOS as a real audio device (4 out, optionally 4 in), clocked by the S4 itself. Traktor plays
to it directly: no BlackHole, no resampler, less latency. The plug-in owns the S4's USB connection and serves the
controls and LEDs to `s4_bridge.py`, so the MIDI side and the converted mapping stay as they are.
Still no kernel extension and no change to macOS security. Installing needs an admin password once
(the plug-in goes into `/Library/Audio/Plug-Ins/HAL`).

```
now:    Traktor -> BlackHole -> s4_audio (resampler, libusb) -USB- S4
                                   ^ socket ^
                              s4_bridge.py <-MIDI-> Traktor

target: Traktor -> "S4 MK1" audio device = S4MK1.driver (IOUSBLib) -USB- S4
                                   ^ IPC (to be decided, see spike B) ^
                              s4_bridge.py <-MIDI-> Traktor
```

## What is already known (from github.com/almoretti/s4mk1-revival-macos, docs/analysis/audio-route.md)
- A HAL plug-in (AudioServerPlugIn) can open the S4's vendor-specific USB interface from inside the sandboxed
  CoreAudio driver host with only an ad-hoc signature. Verified by them on macOS 26.3.1 / M4, and earlier by the
  rk3-coreaudio and Audio8DJ-Mac-Driver projects.
- Their `audio/s4_engine.c` (IOUSBLib, ~1400 lines) is hardware-validated: 10-minute duplex runs at 48 kHz with
  zero errored packets. It runs a real-time thread (`THREAD_TIME_CONSTRAINT_POLICY`), queues at least 3 ms, and
  steers the output clock from the S4's IN stream. Only 48 kHz has been run on hardware; we use 44.1 kHz.
- `MIDIClientCreate` fails inside the CoreAudio sandbox, so the plug-in cannot be the MIDI side itself; a user
  process (our `s4_bridge.py`) has to do that. They pass the controls to their kernel extension instead, through
  an IOKit user client declared under `AudioServerPlugIn_IOKitUserClients`. We have no kext, so we need another way
  out of the sandbox (spike B).
- Check-byte bit 7 ("stream fault" in our `s4_audio`, which restarts the stream on it) is unresolved there too:
  it appears only when output is driven, sticks once set, onset varies from 0.8 s to 394 s with identical code,
  and may or may not be audible.
- Install details that are not optional: `/Library`, not `~/Library`; `rm -rf` the old bundle before copying, then
  sign in place; strip quarantine; reload by `SIGKILL`ing the `Core Audio Driver (S4MK1.driver)` process (macOS 26
  runs each plug-in in its own process; on older macOS a crash may take `coreaudiod` down with it).
- Their plug-in always publishes one device; plugging and unplugging the S4 while the plug-in runs must be handled
  by us.

## Decisions needed (from Jakob)
- **D1 License.** Reusing their engine and plug-in skeleton saves most of the work but makes the combined project
  GPL-2.0-only (ours is GPL-2.0-or-later, theirs GPL-2.0-only). Recommended: reuse, switch to GPL-2.0-only, credit
  them in NOTICE. The alternative is writing our own IOUSBLib engine (several sessions more).
- **D2 Keep the BlackHole path?** Recommended: keep `s4_audio` as a fallback for people who can't or won't install a
  system plug-in; the service picks the plug-in when it is installed. Decide later whether to drop it.
- **D3 Device name.** Not "Traktor Kontrol S4" (NI's name; avoid confusing Traktor or users). Proposal: "S4 MK1".

## Phase 0: spikes (decide go / no-go)
- **A. Their plug-in, unchanged, on your Mac (no kext).** Install only `S4MK1.driver` (not the kext, no security
  change). Its control part fails gracefully without the kext ("kext not available", retried); the audio device
  should still appear. Check: does it show up in Audio MIDI Setup and Traktor Pro 3, does 44.1 kHz work, is the sound
  clean for 10 minutes, which outputs carry channels 1-4, is the bit-7 status flag audible? Stop our autostart first
  (one USB owner). Uninstall afterwards. *Cost: under an hour, no code.*
- **B. Getting controls out of the sandbox.** Patch a minimal test plug-in and try, in this order:
  1. `AudioServerPlugIn_Network = true` in Info.plist + a TCP connection on 127.0.0.1 between the plug-in and the
     bridge (keeps our current stream protocol; check whether the macOS firewall prompts).
  2. A Unix socket in a path the driver host may use (e.g. `/tmp`, `/Users/Shared`).
  3. Fallback: custom CoreAudio properties (bridge listens with `AudioObjectAddPropertyListener`, writes LEDs with
     `AudioObjectSetPropertyData`); sandbox-safe by design but probably higher latency.
  Measure the round trip: a button press must reach Traktor in < 2-3 ms, and ~150 LED writes/s must get through.
  *This is the biggest risk of the whole plan.*
- **C. Bit 7 with our current s4_audio.** Run `./s4_audio --test-source --no-restart` for 10 minutes and listen:
  if the tone stays clean while the flag is set, the flag is harmless and our in-process restarts are unnecessary
  (that would also cut dropouts in today's version).
- **Gate:** go if A plays clean audio in Traktor Pro 3 and B has one working IPC route with acceptable latency.

## Phase 1: the plug-in in this repository
- `plugin/`: `s4_engine.{c,h}` and the HAL code from their repo (attribution kept), kext/control parts removed.
- Control server in the plug-in with the protocol `s4_bridge.py` already speaks (`[type][len hi][len lo][payload]`
  in, `[endpoint][len][data]` out), over the IPC chosen in spike B; EP 0x84 reads and asynchronous EP 0x08 writes
  on the engine's USB thread.
- Hotplug: an IOKit matching notification for 17cc:baff; publish / withdraw the device
  (`kAudioPlugInPropertyDeviceList` changed), re-arm on replug (`SetConfiguration` retry loop from their notes).
- Logging with `os_log` (subsystem e.g. `io.github.jakobwernr.s4`), no file I/O on the real-time thread.
- Build: `make -C plugin` (clang, frameworks only, no Homebrew); `plugin/install.sh` / `uninstall.sh` (sudo).

## Phase 2: bridge and service
- `S4Link` gets the transport from spike B (TCP or Unix path). Protocol unchanged.
- `s4_service.py`: if the plug-in is installed and reachable, connect to it and do not start `s4_audio`; otherwise
  behave as today. `--audio` then only matters for the fallback.
- LED restore after reconnects already exists (`LedOut.restore`).

## Phase 3: audio quality
- 44.1 kHz on hardware (their runs were 48 kHz); offer 44.1/48.
- Buffer size and latency in Traktor; 10-minute listening test, then a 90-minute DJ session, compared with the
  BlackHole numbers in the README (dropouts, faults).
- Bit-7 policy from spike C (ignore, or restart like today).
- Channel map confirmed (master 1/2, headphones 3/4; right channel in stereo still untested).
- Optional: the S4's inputs as a 4-channel input device.

## Phase 4: release
- README: install (admin once, no SIP change), uninstall, troubleshooting with `log stream`, the plug-in as the
  default audio path, BlackHole as fallback (D2).
- LICENSE / NOTICE per D1, credits for s4mk1-revival-macos, rk3-coreaudio and Audio8DJ-Mac-Driver.
- Update the Reddit thread.

## Risks
- IPC out of the sandbox (spike B). If no route has low enough latency, the plan fails: the plug-in and a separate
  control program cannot share the S4, because only one process can open its USB interface. This is why spike B
  decides go / no-go.
- A crashing plug-in kills its driver host process (and on older macOS all audio until `coreaudiod` restarts).
- Bit 7 may turn out to be a real underrun indicator that their engine has not solved either.
- Traktor Pro 3 with a plug-in device: untested anywhere so far (they used Traktor Pro 4).

## Quick wins for today's s4_audio (independent of the plug-in)
- Real-time thread policy (`THREAD_TIME_CONSTRAINT_POLICY`) for the libusb event thread instead of the QoS class
  only. The Audio8DJ project measured 8-15 ms stalls several times a minute without it.
- Spike C may show that the in-process restarts on bit 7 can go.
