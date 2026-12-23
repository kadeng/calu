#!/usr/bin/env bash
# Install the headless browser for the web interface tests, without root.
#
# Playwright's Chromium needs libnss3 and libnspr4, which Ubuntu does not install by default and
# which `playwright install --with-deps` would want root for. So the two packages are downloaded
# and unpacked into the cache, the same trick `scripts/manual/get-socat.sh` uses for socat, and the tests
# put that directory on LD_LIBRARY_PATH.
#
# Side effects: Playwright downloads its browser and apt downloads the two packages over the
# network. The cache directory (CALU_BROWSER_LIBS, default ~/.cache/calu-browser-libs) is
# removed and built again on every run. `uv run` creates or syncs calu's virtual environment in
# UV_PROJECT_ENVIRONMENT (default ~/.cache/calu-venv, not the checkout's .venv) and downloads the
# packages it lacks.
#
#     scripts/get-browser.sh && uv run pytest -m browser
#
# Without this the browser tests skip; every other test is unaffected.
set -euo pipefail

LIBS="${CALU_BROWSER_LIBS:-$HOME/.cache/calu-browser-libs}"
export UV_PROJECT_ENVIRONMENT="${UV_PROJECT_ENVIRONMENT:-$HOME/.cache/calu-venv}"

echo "== the Playwright browser (chromium-headless-shell)"
uv run playwright install chromium --only-shell

echo "== libnss3 and libnspr4 into $LIBS (no root)"
rm -rf "$LIBS"
mkdir -p "$LIBS/debs"
(cd "$LIBS/debs" && apt-get download libnss3 libnspr4)
for deb in "$LIBS"/debs/*.deb; do dpkg-deb -x "$deb" "$LIBS/root"; done
rm -rf "$LIBS/debs"

echo "== done: $(ls "$LIBS/root/usr/lib/x86_64-linux-gnu" | wc -l) libraries in $LIBS"
