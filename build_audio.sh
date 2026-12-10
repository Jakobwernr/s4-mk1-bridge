#!/bin/bash
# Build s4_audio, the program that talks to the S4 over USB (controls, LEDs, audio).
# Needs the Xcode command line tools and Homebrew libusb and libsamplerate. Run again after changing a .c/.h file.
set -e
cd "$(dirname "$0")"
brew list libusb >/dev/null 2>&1 || brew install libusb
brew list libsamplerate >/dev/null 2>&1 || brew install libsamplerate
U="$(brew --prefix libusb)"; S="$(brew --prefix libsamplerate)"
cc -O2 -Wall -I"$U/include/libusb-1.0" -I"$S/include" s4_audio.c -o s4_audio \
   -L"$U/lib" -L"$S/lib" -lusb-1.0 -lsamplerate -lm -lpthread -framework CoreAudio -framework CoreFoundation
echo "Built ./s4_audio. Restart the bridge to use it (the autostart: ./uninstall_autostart.sh, then ./install_autostart.sh ...)."
