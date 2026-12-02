#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
python="$(../scripts/venv-python)"
command="$(dirname "$python")/computer-history"
"$command" check-agent-install "$@"
app="$HOME/Applications/ComputerHistoryAgent.app"

request_screen_recording() {
  out="$(mktemp)"
  open -n -W --stdout "$out" --stderr "$out" "$app" --args request-screen-recording || true
  cat "$out"
  rm -f "$out"
}

scripts/build.sh
"$command" install-agent "$PWD/.build/ComputerHistoryAgent.app"
request_screen_recording
