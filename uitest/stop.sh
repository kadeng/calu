#!/usr/bin/env bash
# Stop the UI-testing desktop container `calu-uitest`, or the one CALU_UITEST_NAME names.
#
# Usage: calu/uitest/stop.sh [--remove]
#
# Without arguments the container is stopped and kept: run.sh starts it again
# with the same home directory (VSCode profile, PyCharm settings, installed
# extensions). With --remove the container is deleted, which discards
# everything inside it except /share (~/.cache/<name>/share on the host).
# This script touches no container other than that one.
set -euo pipefail
NAME="${CALU_UITEST_NAME:-calu-uitest}"
if ! docker container inspect "$NAME" >/dev/null 2>&1; then
    echo "$NAME does not exist"
    exit 0
fi
docker stop "$NAME" >/dev/null
echo "$NAME stopped"
if [ "${1:-}" = "--remove" ]; then
    docker rm "$NAME" >/dev/null
    echo "$NAME removed"
fi
