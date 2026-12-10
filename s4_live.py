#!/usr/bin/env python3
"""Live viewer for the Traktor Kontrol S4 MK1, and the direct USB start-up used by the
reverse-engineering tools (s4_learn.py, s4_ledtest.py). The bridge itself does not use this:
it gets the S4 through s4_audio (see s4_service.py). Stop the bridge before using these tools.

Does the same minimal startup the NI driver did in the captures:
  (re-enumerate) -> set configuration 1 -> alternate setting 1 -> bulk command 0x01 on EP 0x01,
then prints only what CHANGES in the input stream on EP 0x84.

Quit Traktor, other NI software and browsers that grab USB devices (seen with Arc/Chromium) first. Stop with Ctrl-C.
"""
import struct, sys, time
import usb.core, usb.util, usb.backend.libusb1
from s4_map import split_messages

VID, PID = 0x17CC, 0xBAFF
EP_CMD_OUT, EP_CMD_IN, EP_STREAM_IN = 0x01, 0x81, 0x84
ANALOG_DEADBAND = 48      # ignore jitter of the 12-bit analog values below this

def describe(kind, msg, prev):
    """prev: previous digital message, or the analog BASELINE (list of 48 words).
    The analog baseline only moves when a value changes by >= ANALOG_DEADBAND,
    so slow movements are printed and sensor jitter is not."""
    lines = []
    if kind == "digital":
        if prev is not None:
            for i in range(len(msg)):
                if msg[i] != prev[i]:
                    lines.append(f"DIGITAL byte {i:2d}: {prev[i]:08b} -> {msg[i]:08b}  (0x{prev[i]:02x}->0x{msg[i]:02x})")
    elif kind == "analog":
        w = struct.unpack(">48H", msg)
        if prev is not None:
            for i in range(48):
                if abs(w[i] - prev[i]) >= ANALOG_DEADBAND:
                    lines.append(f"ANALOG  byte {2*i:2d}: {prev[i]:5d} -> {w[i]:5d}")
                    prev[i] = w[i]
    else:
        lines.append("RAW " + msg.hex())
    return lines

def open_device(backend):
    return usb.core.find(idVendor=VID, idProduct=PID, backend=backend)

def drain(dev):
    """Read and discard anything left over from an earlier run."""
    n = 0
    for ep in (EP_CMD_IN, EP_STREAM_IN):
        while True:
            try:
                dev.read(ep, 512, timeout=100)
                n += 1
            except usb.core.USBError:
                break
    print(f"drained {n} stale transfer(s)")

def get_backend():
    """libusb backend for pyusb: the default lookup first, then the usual Homebrew locations."""
    be = usb.backend.libusb1.get_backend()
    if be is not None:
        return be
    for path in ("/opt/homebrew/lib/libusb-1.0.dylib", "/usr/local/lib/libusb-1.0.dylib",
                 "/opt/local/lib/libusb-1.0.dylib"):
        be = usb.backend.libusb1.get_backend(find_library=lambda x, p=path: p)
        if be is not None:
            return be
    sys.exit("libusb not found. Install it with: brew install libusb")

def start_device(no_reset=False):
    """Open the S4 and start the input stream; returns the device handle."""
    backend = get_backend()
    dev = open_device(backend)
    if dev is None:
        sys.exit("S4 not found")

    # A device left in the middle of a previous run may not answer, so by
    # default we re-enumerate it first (like replugging). Skip with --no-reset.
    if not no_reset:
        try:
            dev.reset()
        except usb.core.USBError as e:
            print("reset:", e)
        try:
            usb.util.dispose_resources(dev)
        except usb.core.USBError:
            pass
        time.sleep(1.5)
        dev = open_device(backend)
        if dev is None:
            sys.exit("S4 did not come back after the reset: unplug and replug it, then run again")

    try:
        dev.set_configuration(1)
    except usb.core.USBError as e:
        print("set_configuration:", e)
    usb.util.claim_interface(dev, 0)
    dev.set_interface_altsetting(interface=0, alternate_setting=1)
    drain(dev)

    reply = None
    for cmd in (b"\x01", b"\x01\x00", b"\x01"):
        dev.write(EP_CMD_OUT, cmd, timeout=1000)
        try:
            reply = dev.read(EP_CMD_IN, 512, timeout=1000)
            print(f"command {cmd.hex()} -> reply {bytes(reply).hex()}")
            break
        except usb.core.USBTimeoutError:
            print(f"no reply to command {cmd.hex()}")
    if reply is None:
        print("WARNING: no reply to the startup command; trying to read the stream anyway")
    return dev

def main():
    dev = start_device("--no-reset" in sys.argv)
    print("Streaming. Move or press ONE control at a time. Ctrl-C to stop.\n")

    last = {"digital": None, "analog": None}
    t0 = time.time()
    try:
        while True:
            try:
                data = dev.read(EP_STREAM_IN, 512, timeout=200)
            except usb.core.USBTimeoutError:
                continue
            for kind, msg in split_messages(data):
                for line in describe(kind, msg, last.get(kind)):
                    print(f"{time.time()-t0:7.2f}s  {line}")
                if kind == "digital":
                    last["digital"] = msg
                elif kind == "analog" and last["analog"] is None:
                    last["analog"] = list(struct.unpack(">48H", msg))
    except KeyboardInterrupt:
        pass
    finally:
        try:
            usb.util.dispose_resources(dev)
        except usb.core.USBError:
            pass

if __name__ == "__main__":
    main()
