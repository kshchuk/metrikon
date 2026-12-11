#!/bin/bash
# Reload the tree into Gramps Web after `metrikon identity && metrikon gedcom`:
# media -> into the container: delete everything -> import GEDCOM -> optional
# extras (home person, research tasks, blog posts) -> full-text and semantic
# (AI chat) indexes. No API login is needed: sync_tree.py calls the same
# functions as Gramps Web's celery tasks, inside the container.
#
#   deploy/gramps-web/reimport.sh [--force] [--no-index] [--extras-only]
#
# sync_tree.py refuses to wipe the tree if people edited it in Gramps Web
# since the last reload (exit code 2); --force overrides that.
#
# Environment: METRIKON_HOME (repository root, default: two levels up),
# METRIKON_DATA (default $METRIKON_HOME/data), GED (default
# $METRIKON_DATA/export/archive.ged), EXTRAS (optional JSON, default
# $METRIKON_DATA/export/gramps-extras.json), CONTAINER (default
# gramps-web-grampsweb-1), PYTHON (default $METRIKON_HOME/.venv/bin/python).
set -eo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
METRIKON_HOME=${METRIKON_HOME:-$(cd "$HERE/../.." && pwd)}
METRIKON_DATA=${METRIKON_DATA:-$METRIKON_HOME/data}
GED=${GED:-$METRIKON_DATA/export/archive.ged}
EXTRAS=${EXTRAS:-$METRIKON_DATA/export/gramps-extras.json}
C=${CONTAINER:-gramps-web-grampsweb-1}
PYTHON=${PYTHON:-$METRIKON_HOME/.venv/bin/python}
[ -x "$PYTHON" ] || PYTHON=python3
cd "$METRIKON_HOME"

"$PYTHON" -c "from metrikon import gramps_media; gramps_media.push()"
docker cp "$GED" "$C:/tmp/metrikon.ged"
docker cp "$HERE/sync_tree.py" "$C:/tmp/sync_tree.py"
ARGS=(/tmp/metrikon.ged)
if [ -f "$EXTRAS" ]; then
    docker cp "$EXTRAS" "$C:/tmp/gramps-extras.json"
    ARGS+=(/tmp/gramps-extras.json)
fi
# Not through /docker-entrypoint.sh: it runs `user migrate` every time and
# locks the users database (HTTP 500s on the site meanwhile). The Flask secret
# is read inside the container.
docker exec "$C" sh -c 'GRAMPSWEB_SECRET_KEY="$(cat /app/secret/secret)" exec nice -n 10 python -u /tmp/sync_tree.py "$@"' _ \
    "${ARGS[@]}" "$@" 2>&1 | grep -v "Gtk-CRITICAL\|^$"
