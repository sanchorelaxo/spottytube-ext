#!/usr/bin/env bash
# Run e2e/brave_live.mjs against the browser you actually use, with your own
# logged-in tabs.
#
#   ./e2e/brave_live.sh              attach to whatever answers on :9222
#   ./e2e/brave_live.sh --restart    if nothing answers, quit Brave and relaunch
#                                    it with the debug port and your session
#
# The debug port cannot be switched on in a browser that is already running:
# Chromium reads --remote-debugging-port once, at startup. So the first run
# needs one relaunch. --restart does it with SIGTERM, which makes Brave write
# its session on the way out, and relaunches with --restore-last-session, so
# the tabs you had come back.
#
# Nothing here types a password, reads cookies or touches a login form. It
# attaches over CDP, reloads a tab so the content script is injected, and reads
# the widget's own labels.

set -u

PORT="${PORT:-9222}"
DIR="$(cd "$(dirname "$0")/.." && pwd)"
EXT="$DIR/extension"

port_open() {
  (exec 3<>"/dev/tcp/127.0.0.1/$PORT") 2>/dev/null && exec 3>&- 3<&- && return 0
  return 1
}

flatpak_brave() {
  command -v flatpak >/dev/null 2>&1 || return 1
  flatpak info com.brave.Browser >/dev/null 2>&1 || return 1
  return 0
}

relaunch_hint() {
  if flatpak_brave; then
    echo "Quit Brave completely, then run:"
    echo
    echo "  flatpak run --command=brave com.brave.Browser \\"
    echo "    --remote-debugging-port=$PORT \\"
    echo "    --load-extension=\"$EXT\" \\"
    echo "    --restore-last-session"
  else
    echo "Quit Brave completely, then run:"
    echo
    echo "  brave --remote-debugging-port=$PORT \\"
    echo "    --load-extension=\"$EXT\" \\"
    echo "    --restore-last-session"
  fi
  echo
  echo "Then run this script again. Or pass --restart to let it do both."
}

if ! port_open; then
  if [ "${1:-}" = "--restart" ]; then
    if flatpak_brave; then
      echo "brave_live: quitting Brave (flatpak) so it can come back with :$PORT"
      flatpak kill com.brave.Browser >/dev/null 2>&1 || true
    else
      echo "brave_live: quitting Brave so it can come back with :$PORT"
      pkill -TERM -f "/brave/brave|/opt/brave.com/brave/brave" >/dev/null 2>&1 || true
    fi
    for _ in $(seq 1 60); do
      pgrep -f "/app/brave/brave|/opt/brave.com/brave/brave" >/dev/null 2>&1 || break
      sleep 0.5
    done
    if flatpak_brave; then
      nohup flatpak run --command=brave com.brave.Browser \
        --remote-debugging-port="$PORT" \
        --load-extension="$EXT" \
        --restore-last-session >/dev/null 2>&1 &
    else
      nohup brave --remote-debugging-port="$PORT" \
        --load-extension="$EXT" \
        --restore-last-session >/dev/null 2>&1 &
    fi
  else
    echo "brave_live: nothing answers on 127.0.0.1:$PORT"
    echo
    relaunch_hint
    exit 4
  fi
fi

echo "brave_live: waiting for the debug port on 127.0.0.1:$PORT"
for _ in $(seq 1 120); do
  port_open && break
  sleep 0.5
done

if ! port_open; then
  echo "brave_live: Brave did not open :$PORT"
  relaunch_hint
  exit 4
fi

# Give restored tabs a moment to load before probing them.
sleep 3
DEBUG="http://127.0.0.1:$PORT" node "$DIR/e2e/brave_live.mjs"
