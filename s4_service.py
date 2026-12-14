#!/usr/bin/env python3
"""Runs the S4 bridge: starts s4_audio (the only program that talks to the S4 over USB) and the MIDI
bridge (s4_bridge.py), which gets the S4's controls and sends the LEDs through s4_audio's Unix socket.
Waits for the S4, restarts after it is unplugged or after a USB error (the virtual MIDI ports stay open
meanwhile and the LEDs are restored), and stops cleanly on Ctrl-C or when the system asks it to quit.
Only one instance runs at a time: a second one waits until the first has stopped.

  python s4_service.py [options]                    controls and LEDs only
  python s4_service.py --audio [options]            also audio through the S4 (BlackHole -> S4)
  python s4_service.py --traktor-session [options]  open Traktor and stop the bridge when Traktor quits
  python s4_service.py --watch-traktor [options]    keep the MIDI ports open; run the bridge whenever Traktor
                                                    runs (what install_autostart.sh starts at login)
  python s4_service.py --sync                       resend current positions from the running bridge
  python s4_service.py --audio --audio-opts "--buffer-ms 10 --gain -3"   options for s4_audio

Options: see s4_bridge.py (--print, --jog-div, --bend-*, --no-leds, --led-chunks) and
  --no-reset     don't re-enumerate the S4 when s4_audio starts
  --traktor-process NAME   process name the watcher looks for (default: found from Traktor's bundle ID)
"""
import os, plistlib, shlex, signal, stat, subprocess, sys, threading, time
import s4_bridge

HERE = os.path.dirname(os.path.abspath(__file__))
SOCK = os.path.expanduser("~/.s4_control.sock")
LOG_MAX = 20_000_000          # bytes; launchd appends to the log file forever
TRAKTOR_BUNDLE_ID = "com.native-instruments.Traktor"
TRAKTOR_STARTUP_SECONDS = 8    # automatic sync without LED input (--no-leds): nothing tells us Traktor is up
TRAKTOR_FALLBACK_SECONDS = 30  # with LED input the sync follows Traktor's first MIDI message; this is the fallback
WATCH_INTERVAL = 1.0           # seconds between checks whether Traktor runs (--watch-traktor)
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

# ---- when does a bridge session end? -------------------------------------------------------------
class Always:
    """Plain start: the bridge runs until Ctrl-C or the system stops it."""
    returncode = 0
    def over(self):
        return False
    def wait(self, delay):
        time.sleep(delay)
        return False

class Launched:
    """--traktor-session: Traktor was opened with `open -W`; the session ends when that returns."""
    def __init__(self, popen):
        self.popen = popen
    @property
    def returncode(self):
        return self.popen.returncode
    def over(self):
        return self.popen.poll() is not None
    def wait(self, delay):
        """Sleep up to delay seconds; True if Traktor quit meanwhile."""
        try:
            self.popen.wait(timeout=delay)
            return True
        except subprocess.TimeoutExpired:
            return False

def traktor_process_names():
    """Executable names of the installed Traktor apps (CFBundleExecutable), found by bundle ID."""
    names = set()
    try:
        found = subprocess.run(["/usr/bin/mdfind", f"kMDItemCFBundleIdentifier == '{TRAKTOR_BUNDLE_ID}'"],
                               capture_output=True, text=True, timeout=20).stdout
    except (OSError, subprocess.SubprocessError):
        found = ""
    for app in found.splitlines():
        try:
            with open(os.path.join(app, "Contents", "Info.plist"), "rb") as f:
                names.add(plistlib.load(f)["CFBundleExecutable"])
        except (OSError, KeyError, ValueError, plistlib.InvalidFileException):
            pass
    return sorted(names) or ["Traktor"]

class Watcher:
    """--watch-traktor: a thread checks every WATCH_INTERVAL whether a Traktor process runs."""
    returncode = 0
    def __init__(self, names):
        self.names = names
        self._running, self._gone = threading.Event(), threading.Event()
        self._gone.set()
        threading.Thread(target=self._poll, daemon=True).start()
    def _check(self):
        for name in self.names:
            try:
                if subprocess.run(["/usr/bin/pgrep", "-x", name], stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL).returncode == 0:
                    return True
            except OSError:
                pass
        return False
    def _poll(self):
        while True:
            if self._check():
                self._gone.clear(); self._running.set()
            else:
                self._running.clear(); self._gone.set()
            time.sleep(WATCH_INTERVAL)
    def running(self):
        return self._running.is_set()
    def over(self):
        return not self._running.is_set()
    def wait(self, delay):
        """Sleep up to delay seconds; True if Traktor quit meanwhile."""
        return self._gone.wait(delay)
    def wait_running(self, delay):
        return self._running.wait(delay)

# ---- main -------------------------------------------------------------------------------------------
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
    watch = "--watch-traktor" in sys.argv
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
            if watch:
                if "--traktor-process" in sys.argv:
                    names = [sys.argv[sys.argv.index("--traktor-process") + 1]]
                else:
                    names = traktor_process_names()
                return watch_traktor(ports, exe, args, Watcher(names))
            if traktor_session:
                traktor = subprocess.Popen(
                    ["/usr/bin/open", "-W", "-b", TRAKTOR_BUNDLE_ID], start_new_session=True
                )
                return run(ports, exe, args, Launched(traktor), auto_sync=True)
            return run(ports, exe, args, Always(), auto_sync=False)
        finally:
            ports.close()
            stop_audio()
            if traktor is not None and traktor.poll() is None:
                # Only stop the open(1) waiter. Traktor itself can remain open.
                traktor.terminate()
                traktor.wait()

def watch_traktor(ports, exe, args, watcher):
    """Keep the MIDI ports open (Traktor finds them at its start); run s4_audio and the bridge only while
    Traktor runs, so the S4 is free for other programs in between."""
    print(f"Watching for Traktor (process {', '.join(watcher.names)}); MIDI ports \"S4 MK1 Bridge\" are open.",
          flush=True)
    try:
        while not _stopping:
            while not watcher.wait_running(1.0):
                if _stopping:
                    return 0
            started = time.monotonic()
            seen = ports.midi_seen
            if seen is not None and seen < started - 2 * WATCH_INTERVAL:
                ports.midi_seen = None           # left over from an earlier Traktor session
            print(f"{time.strftime('%H:%M:%S')}  Traktor started: starting the S4 bridge", flush=True)
            rc = run(ports, exe, args, watcher, auto_sync=True)
            stop_audio()
            ports.midi_seen = None
            if ports.leds:
                ports.leds.forget()              # the next Traktor session sends its own LED states
            if _stopping or rc == 2:
                return rc
            print(f"{time.strftime('%H:%M:%S')}  Traktor quit: S4 bridge stopped, waiting for Traktor", flush=True)
    except KeyboardInterrupt:
        return 0
    return 0

def run(ports, exe, args, session, auto_sync):
    """Run s4_audio and the bridge until the session is over (see Always / Launched / Watcher), Ctrl-C,
    or a bad s4_audio option (2). Restarts both after unplugging or USB errors."""
    global _proc
    fallback = None
    if auto_sync:
        fallback = time.monotonic() + (TRAKTOR_STARTUP_SECONDS if ports.inp is None else TRAKTOR_FALLBACK_SECONDS)
    fails, started = 0, 0.0
    while True:
        try:
            if _stopping:
                return 0
            if session.over():
                return session.returncode
            if _proc is None or _proc.poll() is not None:
                if _proc is not None:
                    rc = _proc.returncode
                    print(f"s4_audio stopped (exit code {rc})", flush=True)
                    if rc == 2:                  # bad option: restarting will not help
                        return 2
                    fails = fails + 1 if time.time() - started < 30 else 0
                    if session.wait(3 if fails < 5 else 10):    # back off if the S4 is busy or keeps failing
                        return session.returncode
                    print("restarting s4_audio ...", flush=True)
                trim_log()
                started = time.time()
                _proc = start_audio(exe, args)
            if _proc.poll() is None and os.path.exists(SOCK):
                if s4_bridge.main(ports, SOCK, should_stop=session.over, auto_sync=auto_sync,
                                  sync_fallback_at=fallback) == 0 or _stopping:
                    return session.returncode if session.over() else 0
            elif session.wait(1):                # s4_audio is waiting for the S4 (or just exited)
                return session.returncode
        except KeyboardInterrupt:
            return 0

if __name__ == "__main__":
    sys.exit(main())
