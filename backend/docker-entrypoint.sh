#!/bin/sh
set -e

# Ensure the media directory (including mounted Fly.io volumes like /data/media)
# is writable by the non-root `app` user before dropping privileges.
MEDIA_DIR="${MEDIA_ROOT:-/app/media}"
if [ "$(id -u)" = "0" ]; then
  mkdir -p "$MEDIA_DIR"
  chown -R app:app "$MEDIA_DIR"
  exec gosu app "$@"
fi

exec "$@"
