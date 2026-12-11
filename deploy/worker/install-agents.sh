#!/bin/sh
# Install (or reinstall) the worker's launchd agents on macOS:
#   org.metrikon.worker  claim and run heavy jobs from the hub
#   org.metrikon.mirror  local review queue on http://127.0.0.1:8848
#   org.metrikon.sync    two-way sync of human decisions with the hub
#
#   sh deploy/worker/install-agents.sh                 # all three
#   sh deploy/worker/install-agents.sh worker sync     # only some
#
# The plists in this directory are templates: @ROOT@ (this checkout),
# @PYTHON@ (its .venv, or $METRIKON_PYTHON) and @HOME@ are filled in here.
# Remove an agent: launchctl bootout gui/$(id -u)/org.metrikon.<name>
#                  rm ~/Library/LaunchAgents/org.metrikon.<name>.plist
set -u
HERE=$(cd "$(dirname "$0")" && pwd)
ROOT=$(cd "$HERE/../.." && pwd)
PY=${METRIKON_PYTHON:-$ROOT/.venv/bin/python}
dom="gui/$(id -u)"
names=${*:-worker mirror sync}
fail=0

if [ ! -x "$PY" ]; then
    echo "no Python at $PY - create the venv or set METRIKON_PYTHON" >&2
    exit 1
fi
case " $names " in
    *" worker "*|*" sync "*)
        if ! (cd "$ROOT" && "$PY" -c 'from metrikon.remote import require_hub; require_hub()'); then
            echo "warning: worker and sync will only log this error until the hub is configured" >&2
        fi ;;
esac
mkdir -p "$HOME/Library/LaunchAgents" "$HOME/Library/Logs"

for name in $names; do
    label=org.metrikon.$name
    src="$HERE/$label.plist"
    dst="$HOME/Library/LaunchAgents/$label.plist"
    if [ ! -f "$src" ]; then
        echo "unknown agent: $name (worker | mirror | sync)" >&2
        fail=1
        continue
    fi
    launchctl bootout "$dom/$label" 2>/dev/null || true
    # bootout is asynchronous: loading again right away makes launchd answer
    # "Bootstrap failed: 5: Input/output error". Wait until the old one is gone.
    i=0
    while launchctl print "$dom/$label" >/dev/null 2>&1 && [ $i -lt 20 ]; do
        sleep 0.5; i=$((i + 1))
    done
    sed -e "s|@ROOT@|$ROOT|g" -e "s|@PYTHON@|$PY|g" -e "s|@HOME@|$HOME|g" "$src" > "$dst"
    ok=0
    for try in 1 2 3; do
        if launchctl bootstrap "$dom" "$dst" 2>/dev/null; then
            ok=1; break
        fi
        sleep 2
    done
    if [ $ok = 1 ]; then
        echo "started $label (log: ~/Library/Logs/$label.log)"
    else
        echo "FAILED to start $label - run the script again" >&2
        fail=1
    fi
done
exit $fail
