#!/bin/bash
# The plots of `metrikon land build` -> Gramps Web: a copy of the tree, a
# rehearsal on that copy inside the container, a login check, then the write.
#
#   deploy/gramps-web/add_land.sh [--dry-run] [gramps-land.json]
#
# --dry-run stops after the rehearsal. Nothing is written when an earlier step
# fails. Exit code as add_land.py: 2 refused, 3 written but reading back differs.
#
# Environment: METRIKON_HOME (default: two levels up), METRIKON_DATA (default
# $METRIKON_HOME/data), CONTAINER (default gramps-web-grampsweb-1), BACKUP_DIR
# (default ~/backups/gramps).
set -eo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
METRIKON_HOME=${METRIKON_HOME:-$(cd "$HERE/../.." && pwd)}
METRIKON_DATA=${METRIKON_DATA:-$METRIKON_HOME/data}
C=${CONTAINER:-gramps-web-grampsweb-1}
LAND=$METRIKON_DATA/export/land/gramps-land.json
DRY=
for arg in "$@"; do
    case $arg in
        --dry-run) DRY=1 ;;
        -*) echo "usage: $0 [--dry-run] [gramps-land.json]" >&2; exit 2 ;;
        *) LAND=$arg ;;
    esac
done
[ -f "$LAND" ] || { echo "no $LAND; run \`metrikon land build\` first" >&2; exit 2; }
W=/tmp/metrikon-land
COPY=${BACKUP_DIR:-$HOME/backups/gramps}/pre-land-$(date +%F_%H%M%S)

say() { echo "$(date +%T) $*"; }

# Runs a long step in the background and says that it is still going.
step() {
    local start=$SECONDS next=8 pid
    say "$1"
    shift
    "$@" &
    pid=$!
    while kill -0 $pid 2>/dev/null; do
        sleep 0.5
        if [ $((SECONDS - start)) -ge $next ]; then
            say "  still working, $((SECONDS - start)) s"
            next=$((next + 8))
        fi
    done
    wait $pid
}

inside() {
    docker exec "$@" 2>&1 | { grep -vE 'Gtk-CRITICAL|^$' || true; }
}

land() {  # add_land.py in the container; options for docker exec come first
    inside "$@" python -u $W/add_land.py $W/gramps-land.json
}

copy_tree() {
    docker exec "$C" rm -rf $W &&
        docker exec "$C" mkdir -p $W &&
        docker cp "$HERE/add_land.py" "$C:$W/add_land.py" &&
        docker cp "$LAND" "$C:$W/gramps-land.json" &&
        inside "$C" python -u $W/add_land.py --snapshot $W/tree &&
        mkdir -p "$COPY" && chmod 700 "$COPY" &&
        docker cp "$C:$W/tree/." "$COPY/" &&
        [ -s "$COPY/sqlite.db" ]
}

say "Adding the plots to Gramps Web: copy of the tree, rehearsal on it, login check, write."
say "Usually 2-5 minutes on a small computer."
# The copy in the container holds the user accounts: never leave it there.
trap 'docker exec "$C" rm -rf $W >/dev/null 2>&1 || true' EXIT

step "1/4 copy of the tree -> $COPY" copy_tree || { say "no copy, nothing written"; exit 1; }

rc=0
step "2/4 rehearsal on the copy" land -e GP_DRYRUN_DIR=$W/tree "$C" || rc=$?
[ $rc = 0 ] || { say "rehearsal failed (exit $rc), nothing written"; exit $rc; }
if [ -n "$DRY" ]; then
    say "dry run done, the live tree was not touched"
    exit 0
fi

step "3/4 login to the live tree" inside "$C" python -u $W/add_land.py --check ||
    { say "no login, nothing written"; exit 1; }

step "4/4 writing" land "$C" || rc=$?
case $rc in
    0) say "done; the tree as it was before: $COPY" ;;
    2) say "refused, nothing written" ;;
    *) say "the write went wrong (exit $rc); the tree as it was before: $COPY" ;;
esac
exit $rc
