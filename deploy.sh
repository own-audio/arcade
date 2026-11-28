#!/bin/bash
# Copies the app to the Batocera arcade and adds the own.audio entry to
# EmulationStation. Re-run after every change; profiles are kept.
set -euo pipefail
if [ $# -ne 1 ]; then
  echo "usage: $0 root@<arcade-address>" >&2
  exit 2
fi
HOST="$1"
cd "$(dirname "$0")"
ssh "$HOST" 'mkdir -p /userdata/system/own-audio-arcade/data /userdata/roms/ownaudio/images && chmod 700 /userdata/system/own-audio-arcade/data'
tar --exclude __pycache__ -cf - ownaudio_arcade | ssh "$HOST" 'rm -rf /userdata/system/own-audio-arcade/ownaudio_arcade && tar --no-same-owner -xf - -C /userdata/system/own-audio-arcade'
scp -q batocera/run.sh "$HOST:/userdata/system/own-audio-arcade/run.sh"
scp -q batocera/es_systems_ownaudio.cfg "$HOST:/userdata/system/configs/emulationstation/es_systems_ownaudio.cfg"
scp -q batocera/gamelist.xml "batocera/own.audio Music.sh" "$HOST:/userdata/roms/ownaudio/"
scp -q batocera/own-audio.png "$HOST:/userdata/roms/ownaudio/images/own-audio.png"
ssh "$HOST" 'chmod +x /userdata/system/own-audio-arcade/run.sh "/userdata/roms/ownaudio/own.audio Music.sh"'
echo "Deployed. Restart EmulationStation once to show the new entry (Main menu > Quit > Restart EmulationStation)."
