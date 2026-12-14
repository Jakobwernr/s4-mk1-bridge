#!/bin/bash
# Stop the Traktor watcher (and a bridge it runs) and remove the login item.
launchctl bootout "gui/$(id -u)/com.s4bridge" >/dev/null 2>&1 || true
rm -f "$HOME/Library/LaunchAgents/com.s4bridge.plist"
echo "Autostart removed. (You can still start the bridge by hand with ./start_s4.command.)"
