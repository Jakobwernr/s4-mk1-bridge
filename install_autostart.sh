#!/bin/bash
# Install the Traktor watcher as a login item: from login on, the MIDI ports "S4 MK1 Bridge" are open and
# the S4 bridge runs whenever Traktor runs (started when Traktor opens, stopped when it quits).
# Options for the bridge can be given here, e.g.  ./install_autostart.sh --audio
# ProcessType Interactive: without it, launchd throttles the CPU and I/O of background jobs,
# which the real-time audio path (s4_audio) cannot afford.
set -e
DIR="$(cd "$(dirname "$0")" && pwd)"
PY="$DIR/.venv/bin/python"
[ -x "$PY" ] || { echo "No .venv in $DIR: run ./setup.sh first."; exit 1; }
[ -x "$DIR/s4_audio" ] || { echo "s4_audio is not built: run ./build_audio.sh first."; exit 1; }
PLIST="$HOME/Library/LaunchAgents/com.s4bridge.plist"
LOG="$HOME/Library/Logs/s4-bridge.log"
# plist is XML: escape & < > (the folder path contains "&")
xml() { printf '%s' "$1" | sed -e 's/&/\&amp;/g' -e 's/</\&lt;/g' -e 's/>/\&gt;/g'; }
ARGS=""
for a in "$@"; do ARGS="$ARGS    <string>$(xml "$a")</string>
"; done
mkdir -p "$HOME/Library/LaunchAgents" "$HOME/Library/Logs"
cat > "$PLIST" <<PLISTEOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>com.s4bridge</string>
  <key>ProgramArguments</key><array>
    <string>$(xml "$PY")</string>
    <string>-u</string>
    <string>$(xml "$DIR/s4_service.py")</string>
    <string>--watch-traktor</string>
$ARGS  </array>
  <key>WorkingDirectory</key><string>$(xml "$DIR")</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>10</integer>
  <key>ProcessType</key><string>Interactive</string>
  <key>StandardOutPath</key><string>$(xml "$LOG")</string>
  <key>StandardErrorPath</key><string>$(xml "$LOG")</string>
</dict></plist>
PLISTEOF
launchctl bootout "gui/$(id -u)/com.s4bridge" >/dev/null 2>&1 || true
plutil -lint "$PLIST" >/dev/null || { echo "The generated $PLIST is not valid."; exit 1; }
launchctl bootstrap "gui/$(id -u)" "$PLIST"
echo "Installed. From now on the S4 bridge runs whenever Traktor runs (also after the next login). Log: $LOG"
echo "To stop and remove it:  ./uninstall_autostart.sh"
