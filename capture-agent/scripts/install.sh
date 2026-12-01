#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
python="$(../scripts/venv-python)"
"$(dirname "$python")/computer-history" check-agent-install "$@"
scripts/build.sh
built=.build/ComputerHistoryAgent.app
exec /bin/sh "$built/Contents/Resources/install-app.sh" "$built" "$HOME/Applications/ComputerHistoryAgent.app"
