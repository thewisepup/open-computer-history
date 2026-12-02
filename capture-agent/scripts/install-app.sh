#!/bin/sh
# Exit 3: the installed agent could not be unregistered, and nothing changed.
set -eu
usage="usage: $0 [--no-screen-recording-request] <built app> <installed app>"
request=yes
if [ "${1-}" = --no-screen-recording-request ]; then
  request=no
  shift
fi
[ $# -eq 2 ] || { echo "$usage" >&2; exit 64; }
built="$1"
app="$2"

plist_value() {
  /usr/libexec/PlistBuddy -c "Print :$1" "$2"
}

bundle_id="$(plist_value CFBundleIdentifier "$built/Contents/Info.plist")"
agent="$app/Contents/MacOS/$(plist_value CFBundleExecutable "$built/Contents/Info.plist")"
label="$(plist_value Label "$built/Contents/Library/LaunchAgents/$bundle_id.plist")"
job="gui/$(id -u)/$label"

running() {
  for _ in 1 2 3 4 5 6; do
    launchctl print "$job" 2>/dev/null | grep -q 'state = running' && return 0
    sleep 0.5
  done
  return 1
}

request_screen_recording() {
  out="$(mktemp)"
  open -n -W --stdout "$out" --stderr "$out" "$app" --args request-screen-recording || true
  cat "$out"
  rm -f "$out"
}

old="$(plist_value CFBundleExecutable "$app/Contents/Info.plist" 2>/dev/null)" || old=""
if [ -n "$old" ] && [ -x "$app/Contents/MacOS/$old" ]; then
  if ! "$app/Contents/MacOS/$old" uninstall; then
    echo "could not unregister the installed agent at $app, so it was left as it was" >&2
    exit 3
  fi
fi
mkdir -p "$(dirname "$app")"
rm -rf "$app"
ditto "$built" "$app"
echo "Registering at $(date -u -r $(( $(date -u +%s) + 1 )) +%Y-%m-%dT%H:%M:%SZ)"
"$agent" install

for attempt in 1 2 3; do
  if running; then
    echo "Running from $app"
    if [ "$request" = yes ]; then
      request_screen_recording
    fi
    exit 0
  fi
  [ "$attempt" -lt 3 ] || break
  # Forces the failed launch that makes macOS replace the old binary's launch constraint.
  kicked="$(launchctl kickstart "$job" 2>&1)" || kicked="could not kickstart $label: $kicked"
  echo "retry $attempt: the agent did not start, registered again${kicked:+ ($kicked)}" >&2
  sleep 1
  "$agent" uninstall >/dev/null
  "$agent" install >/dev/null
done
echo "The agent is registered but did not start. Check: launchctl print $job" >&2
exit 1
