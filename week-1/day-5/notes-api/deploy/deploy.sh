#!/bin/sh
# Deploy one commit:   deploy.sh <40-character commit SHA>
# pull -> migrate -> restart -> health check -> roll back to the previous image if unhealthy.
#
# Migrations are NOT rolled back. So a migration must leave the previous version able to run
# (add columns and tables; remove them only in a later release).
set -eu

APP_DIR=${APP_DIR:-/opt/notes}                     # holds compose.prod.yaml and Caddyfile
ENV_FILE=${ENV_FILE:-/etc/notes/notes.env}         # secrets
STATE_DIR=${STATE_DIR:-/var/lib/notes}             # remembers which image is live
REPO=${NOTES_REPO:-ghcr.io/rishabravi23/fde-training-projects/notes-api}
STATE_FILE=$STATE_DIR/image.env

sha=${1:-}
if ! printf '%s' "$sha" | grep -Eqx '[0-9a-f]{40}'; then
    echo "usage: deploy.sh <full 40-character commit SHA>" >&2
    exit 2
fi
new=$REPO:$sha

mkdir -p "$STATE_DIR"
exec 9>"$STATE_DIR/deploy.lock"
if ! flock -n 9; then
    echo "another deploy is running" >&2
    exit 1
fi

previous=
if [ -f "$STATE_FILE" ]; then
    previous=$(sed -n 's/^NOTES_IMAGE=//p' "$STATE_FILE")
fi

# run compose with the image given as $1
compose() {
    image=$1
    shift
    NOTES_IMAGE=$image docker compose --env-file "$ENV_FILE" -f "$APP_DIR/compose.prod.yaml" "$@"
}

# start (or replace) the app on image $1 and prove it works; non-zero if it does not
start_and_check() {
    compose "$1" up -d --wait --wait-timeout 90 api worker caddy || return 1
    compose "$1" exec -T api python -c \
        "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health/ready', timeout=5)" \
        || return 1
    # the worker has no health check: make sure it did not die right after starting
    sleep "${SETTLE_SECONDS:-10}"
    worker=$(compose "$1" ps -q worker)
    [ -n "$worker" ] || return 1
    [ "$(docker inspect -f '{{.State.Running}} {{.RestartCount}}' "$worker")" = "true 0" ]
}

echo "==> pulling $new"
docker pull "$new"

echo "==> migrating"
compose "$new" run --rm migrate

echo "==> starting"
if start_and_check "$new"; then
    # write the file in one step, so a crash cannot leave half of it
    printf 'NOTES_IMAGE=%s\n' "$new" >"$STATE_FILE.tmp"
    mv "$STATE_FILE.tmp" "$STATE_FILE"
    echo "==> deployed $sha"
    exit 0
fi

echo "==> $sha is NOT healthy. Last log lines:" >&2
compose "$new" logs --tail 20 api worker >&2 || true
if [ -z "$previous" ]; then
    echo "==> nothing to roll back to (first deploy)" >&2
    exit 1
fi
echo "==> rolling back to $previous" >&2
if start_and_check "$previous"; then
    echo "==> rolled back; $sha was not deployed" >&2
else
    echo "==> ROLLBACK ALSO FAILED: the app needs a person" >&2
fi
exit 1
