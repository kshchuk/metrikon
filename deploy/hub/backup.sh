#!/bin/bash
# Backup of the archive: the database (human decisions, mentions, texts --
# the irreplaceable part), the archive configuration and exports, and
# optionally Gramps Web (tree, change log, users, settings).
#
# Scans and PDFs are NOT copied: keep the original zip files safe separately.
# Copies are consistent (SQLite backup API), so the script can run while the
# site is up. Secrets (*.env, API key files) are never copied.
#
#   deploy/hub/backup.sh [OUT_DIR]
#
# Environment (all optional):
#   METRIKON_BACKUP_DIR      where dated backups go (default: ~/backups)
#   METRIKON_BACKUP_OFFSITE  off-site copy after the local one; either an rsync
#                            destination (archivist@backup.example.org:backups)
#                            or "rclone:<remote>:<path>" (needs rclone configured)
#   METRIKON_GRAMPS_CONTAINER  Gramps Web container to back up as well
#                            (e.g. gramps-web-grampsweb-1); empty = skip
#   METRIKON_PYTHON          Python of the checkout (default: .venv/bin/python)
set -euo pipefail
cd "$(dirname "$0")/../.."                      # repository root
ROOT=$(pwd)
PY=${METRIKON_PYTHON:-$ROOT/.venv/bin/python}
OUT=${1:-${METRIKON_BACKUP_DIR:-$HOME/backups}/metrikon-$(date +%F_%H%M)}
mkdir -p "$OUT"
LOW=""
command -v ionice >/dev/null && LOW="ionice -c3"

# Database: wherever METRIKON_DB / METRIKON_DATA / metrikon.toml put it.
$LOW "$PY" - "$OUT" <<'EOF'
import sqlite3, sys
from metrikon.db import DB_PATH
src = sqlite3.connect(DB_PATH)
dst = sqlite3.connect(f"{sys.argv[1]}/archive.db")
src.backup(dst)
dst.close()
print("archive:", sys.argv[1] + "/archive.db")
EOF

# Archive configuration and knowledge notes (no secrets live there).
[ -f metrikon.toml ] && cp metrikon.toml "$OUT/"
[ -d config ] && cp -R config "$OUT/config"
KNOWLEDGE=$("$PY" -c 'from metrikon.config import path; print(path("knowledge"))')
[ -f "$KNOWLEDGE" ] && cp "$KNOWLEDGE" "$OUT/"
cp data/export/*.ged "$OUT/" 2>/dev/null || true

# Gramps Web: databases inside the container -> consistent copies in the
# container's /tmp -> here.
C=${METRIKON_GRAMPS_CONTAINER:-}
if [ -n "$C" ]; then
    # If several trees exist (e.g. an empty duplicate from a first start),
    # take the real one: the largest.
    TREE=$(docker exec "$C" sh -c 'ls -S /root/.gramps/grampsdb/*/sqlite.db | head -1 | xargs dirname')
    docker exec "$C" python -c "
import sqlite3, os
os.makedirs('/tmp/bk', exist_ok=True)
for src, name in [('$TREE/sqlite.db', 'tree.db'), ('$TREE/undo.db', 'undo.db'),
                  ('/app/users/users.sqlite', 'users.sqlite')]:
    if os.path.exists(src):
        d = sqlite3.connect('/tmp/bk/' + name); sqlite3.connect(src).backup(d); d.close()
"
    docker exec "$C" sh -c "cp $TREE/name.txt $TREE/database.txt /tmp/bk/ 2>/dev/null || true"
    mkdir -p "$OUT/gramps"
    docker cp "$C":/tmp/bk/. "$OUT/gramps/"
    docker exec "$C" rm -rf /tmp/bk
    # The tree as Gramps XML too: opens in any desktop Gramps (File -> Import).
    if [ -f deploy/gramps-web/export_xml.py ]; then
        docker cp deploy/gramps-web/export_xml.py "$C":/tmp/export_xml.py
        docker exec "$C" sh -c 'GRAMPSWEB_SECRET_KEY="$(cat /app/secret/secret)" nice -n 10 python /tmp/export_xml.py /tmp/tree.gramps' \
            2>&1 | grep -v "Gtk-CRITICAL\|^$\|INFO\|Loading weights" || true
        docker cp "$C":/tmp/tree.gramps "$OUT/gramps/tree.gramps" && docker exec "$C" rm -f /tmp/tree.gramps
    fi
    # Compose settings (without secrets).
    for f in deploy/gramps-web/docker-compose.yml deploy/gramps-web/config.js; do
        [ -f "$f" ] && cp "$f" "$OUT/gramps/"
    done
fi

du -sh "$OUT"

# Off-site copy. A backup on the same disk as the data protects against
# mistakes, not against losing the machine.
DEST=${METRIKON_BACKUP_OFFSITE:-}
if [ -n "$DEST" ]; then
    case "$DEST" in
        rclone:*) rclone copy "$OUT" "${DEST#rclone:}/$(basename "$OUT")" ;;
        *)        rsync -a "$OUT" "$DEST/" ;;
    esac
    echo "off-site: $DEST/$(basename "$OUT")"
fi
