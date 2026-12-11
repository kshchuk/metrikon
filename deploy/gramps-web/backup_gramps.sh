#!/bin/bash
# Daily Gramps Web backup (e.g. cron 04:15) — only if the tree, the users or
# the media changed. Once people edit the tree in Gramps Web, it becomes the
# source of truth, and this is the only backup of those edits.
#
#   $BACKUP_DIR/YYYY-MM-DD_HHMM/  tree.db, undo.db, users.sqlite, secret/, media-manifest.txt
#   $BACKUP_DIR/media/            mirror of /app/media (only added to, nothing is deleted)
#   $BACKUP_DIR/FINGERPRINT       fingerprint of the last snapshot
#
# Copy $BACKUP_DIR off the host (another machine, cloud storage) yourself.
# Environment: BACKUP_DIR (default ~/backups/gramps), CONTAINER
# (default gramps-web-grampsweb-1), KEEP (snapshots kept locally, default 14).
set -eo pipefail
C=${CONTAINER:-gramps-web-grampsweb-1}
OUT=${BACKUP_DIR:-$HOME/backups/gramps}
KEEP=${KEEP:-14}
mkdir -p "$OUT/media"

# If there are several trees (e.g. an empty duplicate from the first start), take the largest.
TREE=$(docker exec "$C" sh -c 'ls -S /root/.gramps/grampsdb/*/sqlite.db | head -1 | xargs dirname')

# Consistent copies in the container's /tmp/bk (SQLite backup API — the site
# may keep running) and a fingerprint of the CONTENT (iterdump), not of the
# file bytes: the same data gives the same fingerprint.
FP=$(docker exec "$C" python -c "
import sqlite3, os, hashlib
os.makedirs('/tmp/bk', exist_ok=True)
h = hashlib.sha256()
for src, name in [('$TREE/sqlite.db', 'tree.db'), ('$TREE/undo.db', 'undo.db'),
                  ('/app/users/users.sqlite', 'users.sqlite')]:
    d = sqlite3.connect('/tmp/bk/' + name); sqlite3.connect(src).backup(d)
    if name != 'undo.db':
        for line in d.iterdump():
            h.update(line.encode())
    d.close()
m = []
for root, _, files in os.walk('/app/media'):
    for f in files:
        p = os.path.join(root, f); s = os.stat(p)
        m.append(f'{os.path.relpath(p, \"/app/media\")}\t{s.st_size}\t{int(s.st_mtime)}')
m.sort()
open('/tmp/bk/media-manifest.txt', 'w').write('\n'.join(m) + '\n')
h.update('\n'.join(m).encode())
print(h.hexdigest())
")

if [ -f "$OUT/FINGERPRINT" ] && [ "$(cat "$OUT/FINGERPRINT")" = "$FP" ]; then
    echo "$(date '+%F %T') no changes"
    docker exec "$C" rm -rf /tmp/bk
    exit 0
fi

SNAP="$OUT/$(date +%F_%H%M)"
mkdir -p "$SNAP"
docker cp -q "$C:/tmp/bk/." "$SNAP/"
docker cp -q "$C:/app/secret" "$SNAP/secret"
chmod -R go-rwx "$SNAP"
docker exec "$C" rm -rf /tmp/bk
# Media: add new and changed files; files deleted in Gramps stay in the backup.
docker exec "$C" tar -C /app/media -cf - . | tar -C "$OUT/media" -xf -
echo "$FP" > "$OUT/FINGERPRINT"
echo "$(date '+%F %T') snapshot $SNAP"

# Keep the last $KEEP snapshots locally.
ls -1d "$OUT"/20* | head -n -"$KEEP" | xargs -r rm -rf
