#!/bin/bash
# Started by EmulationStation from the own.audio entry.
APP=/userdata/system/own-audio-arcade
mkdir -p "$APP/data"
cd "$APP"
export DISPLAY="${DISPLAY:-:0}"
exec python3 -m ownaudio_arcade >>"$APP/data/arcade.log" 2>&1
