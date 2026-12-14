#!/usr/bin/env python3
"""Runs the S4 bridge: starts s4_audio (the only program that talks to the S4 over USB) and the MIDI
bridge (s4_bridge.py), which gets the S4's controls and sends the LEDs through s4_audio's Unix socket.
Waits for the S4, restarts after it is unplugged or after a USB error (the virtual MIDI ports stay open
meanwhile and the LEDs are restored), and stops cleanly on Ctrl-C or when the system asks it to quit.
Only one instance runs at a time: a second one waits until the first has stopped.

  python s4_service.py [options]                    controls and LEDs only
  python s4_service.py --audio [options]            also audio through the S4 (BlackHole -> S4)
  python s4_service.py --traktor-session [options]  open Traktor and stop the bridge when Traktor quits
  python s4_service.py --sync                       resend current positions from the running bridge
  python s4_service.py --audio --audio-opts "--buffer-ms 10 --gain -3"   options for s4_audio

Options: see s4_bridge.py (--print, --jog-div, --bend-*, --no-leds, --led-chunks) and
  --no-reset     don't re-enumerate the S4 when s4_audio starts
"""
import os, shlex, signal, stat, subprocess, sys, time
import s4_bridge

HERE = os.path.dirname(os.path.abspath(__file__))
SOCK = os.path.expanduser("~/.s4_control.sock")
LOG_MAX = 20_000_000          # bytes; launchd appends to the log file forever
TRAKTOR_BUNDLE_ID = "com.native-instruments.Traktor"
TRAKTOR_STARTUP_SECONDS = 8    # automatic sync without LED input (--no-leds): nothing tells us Traktor is up
TRAKTOR_FALLBACK_SECONDS = 30  # with LED input the sync follows Traktor's first MIDI message; this is the fallback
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

def start_audio(exe, args):
    """Start s4_audio. Its control socket appears when the S4 is ready."""
    if os.path.exists(SOCK):
        os.unlink(SOCK)
    # own session: Ctrl-C in the terminal reaches only this service, which stops s4_audio after the
    # bridge has switched the LEDs off (s4_audio also stops by itself if this service dies)
    return subprocess.Popen([exe] + args, cwd=HERE, start_new_session=True)

def stop_audio():
    global _proc
    if _proc is not None and _proc.poll() is None:
        _proc.send_signal(signal.SIGINT)
        try:
            _proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            _proc.kill()
            _proc.wait()
    _proc = None

def main():
    if sys.argv[1:] == ["--sync"]:
        s4_bridge.request_sync()
        return 0
    sys.stdout.reconfigure(line_buffering=True)     # complete lines in the log file, in the right order
    sys.stderr.reconfigure(line_buffering=True)
    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    trim_log()
    traktor_session = "--traktor-session" in sys.argv
    try:
        lock = s4_bridge.acquire_lock(wait=not traktor_session)
    except BlockingIOError:                    # only with --traktor-session (it does not wait)
        print("S4 bridge is already running (the autostart?) - opening Traktor.", flush=True)
        subprocess.run(["/usr/bin/open", "-b", TRAKTOR_BUNDLE_ID])
        return 0
    except KeyboardInterrupt:
        return 0
    with lock:
        args = audio_args()
        exe = os.path.join(HERE, "s4_audio")
        if not os.path.exists(exe):
            sys.exit("s4_audio is not built: run ./build_audio.sh")
        ports = s4_bridge.ports_from_args()   # ready before Traktor opens and kept across reconnects
        traktor = None
        try:
            if traktor_session:
                traktor = subprocess.Popen(
                    ["/usr/bin/open", "-W", "-b", TRAKTOR_BUNDLE_ID], start_new_session=True
                )
            return run(ports, exe, args, traktor)
        finally:
            ports.close()
            stop_audio()
            if traktor is not None and traktor.poll() is None:
                # Only stop the open(1) waiter. Traktor itself can remain open.
                traktor.terminate()
                traktor.wait()

def run(ports, exe, args, traktor=None):
    global _proc
    fallback = None
    if traktor is not None:
        fallback = time.monotonic() + (TRAKTOR_STARTUP_SECONDS if ports.inp is None else TRAKTOR_FALLBACK_SECONDS)

    def traktor_closed():
        return traktor is not None and traktor.poll() is not None

    fails, started = 0, 0.0
    while True:
        try:
            if _stopping:
                return 0
            if traktor_closed():
                return traktor.returncode
            if _proc is None or _proc.poll() is not None:
                if _proc is not None:
                    rc = _proc.returncode
                    print(f"s4_audio stopped (exit code {rc})", flush=True)
                    if rc == 2:                  # bad option: restarting will not help
                        return 2
                    fails = fails + 1 if time.time() - started < 30 else 0
                    delay = 3 if fails < 5 else 10      # back off if the S4 is busy or keeps failing
                    if traktor is None:
                        time.sleep(delay)
                    else:
                        try:
                            return traktor.wait(timeout=delay)
                        except subprocess.TimeoutExpired:
                            pass
                    print("restarting s4_audio ...", flush=True)
                trim_log()
                started = time.time()
                _proc = start_audio(exe, args)
            if _proc.poll() is None and os.path.exists(SOCK):
                if s4_bridge.main(ports, SOCK, should_stop=traktor_closed, auto_sync=traktor is not None,
                                  sync_fallback_at=fallback) == 0 or _stopping:
                    return traktor.returncode if traktor_closed() else 0
            else:
                time.sleep(1)                    # s4_audio is waiting for the S4 (or just exited)
        except KeyboardInterrupt:
            return 0

if __name__ == "__main__":
    sys.exit(main())
