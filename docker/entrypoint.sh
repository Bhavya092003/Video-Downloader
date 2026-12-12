#!/bin/sh
set -e

# Sites change often, so grab the newest yt-dlp every time the container starts.
echo "Updating yt-dlp..."
python -m pip install --user --no-cache-dir -U "yt-dlp[default]" >/dev/null 2>&1 \
    || echo "yt-dlp update skipped (no network?), using the bundled version"

exec python -m app.main
