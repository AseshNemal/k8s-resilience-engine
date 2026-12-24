#!/bin/sh
# Prepare storage and the socket directory as root, then serve the API on a Unix socket as UID 10001.
set -eu

SOCKET_DIR=/run/guest-services
SOCKET="$SOCKET_DIR/k8s-resilience-v2.sock"

for dir in /data "$SOCKET_DIR"; do
    mkdir -p "$dir"
    # Change ownership once: after that root cannot enter a directory private to the app user.
    if [ "$(stat -c %u "$dir")" != 10001 ]; then
        chmod 0700 "$dir"
        chown 10001:10001 "$dir"
    fi
done

exec setpriv --reuid=10001 --regid=10001 --init-groups -- \
    sh -c "rm -f '$SOCKET' && exec uvicorn extension_v2.main:app --uds '$SOCKET'"
