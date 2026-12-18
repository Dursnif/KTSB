#!/bin/sh
# KTSB: start SearXNG with a real secret (N54). A SEARXNG_SECRET set in .env always wins and is never touched.
# When it is empty, a random secret is made once, kept in the state volume, and reused on every later start —
# so no install runs with the placeholder in settings.yml. Then SearXNG's own entrypoint runs as before.
set -eu

ENTRYPOINT="${KTSB_SEARXNG_ENTRYPOINT:-/usr/local/searxng/entrypoint.sh}"
SECRET_DIR="${KTSB_SEARXNG_SECRET_DIR:-/var/lib/ktsb-searxng}"
SECRET_FILE="$SECRET_DIR/secret"

if [ -z "${SEARXNG_SECRET:-}" ]; then
    if [ ! -s "$SECRET_FILE" ]; then
        mkdir -p "$SECRET_DIR"
        old_umask=$(umask)
        umask 077
        head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n' > "$SECRET_FILE.tmp"
        mv "$SECRET_FILE.tmp" "$SECRET_FILE"
        umask "$old_umask"
        echo "KTSB: SEARXNG_SECRET was empty — made a random one (kept in the state folder)"
    fi
    SEARXNG_SECRET=$(cat "$SECRET_FILE")
    export SEARXNG_SECRET
fi

exec "$ENTRYPOINT" "$@"
