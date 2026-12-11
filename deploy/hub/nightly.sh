#!/bin/bash
# Nightly run on the hub (cron, see crontab.example): the day's decisions and
# corrections -> persons -> family tree -> Gramps Web (optional) -> backup.
#
# A full re-import of the tree during the day would block the site for a long
# time; at night nobody uses it. If Gramps Web has manual edits, the
# re-import script of deploy/gramps-web/ is expected to stop rather than
# overwrite them.
#
# Environment (all optional):
#   METRIKON_BACKUP_DIR   where dated backups go (default: ~/backups)
#   METRIKON_BACKUP_KEEP  how many nightly backups to keep (default: 7)
#   METRIKON_PYTHON       Python of the checkout (default: .venv/bin/python)
#   METRIKON_GRAMPS_CONTAINER  Gramps Web container (re-import and backup)
# plus everything deploy/hub/backup.sh reads. The Gramps Web re-import runs
# only when [gramps] url is set in metrikon.toml.
set -o pipefail
cd "$(dirname "$0")/../.."                      # repository root
PY=${METRIKON_PYTHON:-$(pwd)/.venv/bin/python}
BACKUPS=${METRIKON_BACKUP_DIR:-$HOME/backups}
KEEP=${METRIKON_BACKUP_KEEP:-7}
LOW=""
command -v ionice >/dev/null && LOW="ionice -c3"
mkdir -p data/logs
LOG=data/logs/nightly-$(date +%F).log
exec >> "$LOG" 2>&1
echo "=== $(date '+%F %T') start"

nice -n 10 "$PY" -m metrikon.cli identity | tail -1 &&
nice -n 10 "$PY" -m metrikon.cli gedcom &&
if [ -n "$("$PY" -c 'from metrikon.config import cfg; print(cfg("gramps", "url"))')" ] \
        && [ -f deploy/gramps-web/reimport.sh ]; then
    [ -n "${METRIKON_GRAMPS_CONTAINER:-}" ] && export CONTAINER=$METRIKON_GRAMPS_CONTAINER
    $LOW bash deploy/gramps-web/reimport.sh | tail -15
fi

bash deploy/hub/backup.sh "$BACKUPS/metrikon-$(date +%F)" | tail -2

# Keep the KEEP newest backups.
ls -1dt "$BACKUPS"/metrikon-* 2>/dev/null | tail -n +"$((KEEP + 1))" | while read -r old; do
    rm -rf "$old"
done
echo "=== $(date '+%F %T') end"
