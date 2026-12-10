#!/bin/bash
# One-time setup: Homebrew libraries, a Python virtual environment, and the s4_audio helper
# (the program that talks to the S4 over USB; needed for the controls too).
set -e
cd "$(dirname "$0")"
if ! command -v brew >/dev/null 2>&1; then
  echo "Homebrew is required (https://brew.sh). Install it, then run this script again."; exit 1
fi
if ! xcode-select -p >/dev/null 2>&1; then
  echo "The Xcode command line tools are required: run  xcode-select --install  then this script again."; exit 1
fi
brew list libusb >/dev/null 2>&1 || brew install libusb
python3 -m venv .venv
.venv/bin/pip install --quiet --upgrade pip
.venv/bin/pip install --quiet -r requirements.txt
./build_audio.sh
echo
echo "Setup done. Start the bridge with:  ./start_s4.command   (with audio through the S4: ./start_s4.command --audio)"
