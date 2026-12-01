#!/bin/sh
# Mutation-test computer_history/, build the kill matrix and write mutants/report.md.
# With a module (e.g. computer_history.store) only that module's mutants run.
set -eu
unset GIT_DIR GIT_WORK_TREE
root="$(cd "$(dirname "$0")/.." && pwd)"
cd "$root"
python="$(scripts/venv-python)"
# mutmut pulls in setproctitle, which must stay out of every venv.
if ! "$python" -c 'import mutmut' >/dev/null 2>&1; then
  "$python" -m pip install -q -e "$root[mutation]"
fi
"$python" -m pip uninstall -q -y setproctitle >/dev/null 2>&1 || true
module="${1:-}"
sandbox="$(mktemp -d "${TMPDIR:-/tmp}/computer-history-mutate.XXXXXX")"
trap 'rm -rf "$sandbox"' EXIT
export HOME="$sandbox" TMPDIR="$sandbox"
unset COMPUTER_HISTORY_DB COMPUTER_HISTORY_SPOOL
rm -rf mutants
if [ -n "$module" ]; then
  "$python" -m mutmut run "$module*"
else
  "$python" -m mutmut run
fi
"$python" scripts/mutation/matrix.py
if [ -n "$module" ]; then
  "$python" scripts/mutation/report.py report --module "$module"
else
  "$python" scripts/mutation/report.py report
fi
