#!/usr/bin/env python3
"""Runs the S4 bridge: starts s4_audio (the only program that talks to the S4 over USB) and the MIDI
bridge (s4_bridge.py), which gets the S4's controls and sends the LEDs through s4_audio's Unix socket.
Waits for the S4, restarts after it is unplugged or after a USB error (the virtual MIDI ports stay open
meanwhile and the LEDs are restored), and stops cleanly on Ctrl-C or when the system asks it to quit.
Only one instance runs at a time: a second one waits until the first has stopped.

  python s4_service.py [options]                    controls and LEDs only
  python s4_service.py --audio [options]            also audio through the S4 (BlackHole -> S4)
  python s4_service.py --audio --audio-opts "--buffer-ms 10 --gain -3"   options for s4_audio

Options: see s4_bridge.py (--print, --jog-div, --bend-*, --no-leds, --led-chunks) and
  --no-reset     don't re-enumerate the S4 when s4_audio starts
"""
import os, shlex, signal, stat, subprocess, sys, time
import s4_bridge

HERE = os.path.dirname(os.path.abspath(__file__))
SOCK = os.path.expanduser("~/.s4_control.sock")
LOG_MAX = 20_000_000          # bytes; launchd appends to the log file forever
_proc = None
_stopping = False

def _stop(signum, frame):
    global _stopping
    _stopping = True              # also seen by code that already caught the KeyboardInterrupt
    raise KeyboardInterrupt

def trim_log():
    """When stdout is a (launchd) log file that got big, start it afresh."""
    try:
        st = os.fstat(1)
        if stat.S_ISREG(st.st_mode) and st.st_size > LOG_MAX:
            os.ftruncate(1, 0)
            print(f"{time.strftime('%Y-%m-%d %H:%M:%S')}  log file was over {LOG_MAX // 1_000_000} MB: started afresh")
    except OSError:
        pass

def audio_args():
    """Take the service's own options out of sys.argv and build s4_audio's command line."""
    audio, opts = "--audio" in sys.argv, ""
    if audio:
        sys.argv.remove("--audio")
    if "--audio-opts" in sys.argv:
        i = sys.argv.index("--audio-opts")
        opts = sys.argv[i + 1]
        del sys.argv[i:i + 2]
    args = ["--control-socket", SOCK, "--wait"]
    if not audio:
        args.append("--no-audio")
    if "--no-reset" in sys.argv:
        args.append("--no-reset")
    return args + shlex.split(opts)

def start_audio(args):
    """Start s4_audio and wait until its control socket exists (or it exits). Returns the process."""
    exe = os.path.join(HERE, "s4_audio")
    if not os.path.exists(exe):
        sys.exit("s4_audio is not built: run ./build_audio.sh")
    if os.path.exists(SOCK):
        os.unlink(SOCK)
    # own session: Ctrl-C in the terminal reaches only this service, which stops s4_audio after the
    # bridge has switched the LEDs off (s4_audio also stops by itself if this service dies)
    proc = subprocess.Popen([exe] + args, cwd=HERE, start_new_session=True)
    end = time.time() + 20
    while time.time() < end and proc.poll() is None and not os.path.exists(SOCK):
        time.sleep(0.2)
    return proc

def stop_audio():
    global _proc
    if _proc is not None and _proc.poll() is None:
        _proc.send_signal(signal.SIGINT)
        try:
            _proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            _proc.kill()
    _proc = None

def main():
    sys.stdout.reconfigure(line_buffering=True)     # complete lines in the log file, in the right order
    sys.stderr.reconfigure(line_buffering=True)
    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    trim_log()
    try:
        lock = s4_bridge.acquire_lock()        # only one instance (e.g. autostart + a manual start)
    except KeyboardInterrupt:
        return 0
    args = audio_args()
    ports = s4_bridge.ports_from_args()       # MIDI ports + LED state, kept across reconnects
    try:
        return run(ports, args)
    finally:
        ports.close()
        stop_audio()

def run(ports, args):
    global _proc
    fails, started = 0, 0.0
    while True:
        try:
            if _stopping:
                return 0
            if _proc is None or _proc.poll() is not None:
                if _proc is not None:
                    rc = _proc.returncode
                    print(f"s4_audio stopped (exit code {rc})", flush=True)
                    if rc == 2:                  # bad option: restarting will not help
                        return 2
                    fails = fails + 1 if time.time() - started < 30 else 0
                    time.sleep(3 if fails < 5 else 10)   # back off if it keeps failing (e.g. S4 used by another program)
                    print("restarting s4_audio ...", flush=True)
                trim_log()
                started = time.time()
                _proc = start_audio(args)
            if _proc.poll() is None and os.path.exists(SOCK):
                if s4_bridge.main(ports, SOCK) == 0 or _stopping:
                    return 0                     # stopped on purpose
            else:
                time.sleep(1)                    # s4_audio is waiting for the S4 (or just exited)
        except KeyboardInterrupt:
            return 0

if __name__ == "__main__":
    sys.exit(main())
