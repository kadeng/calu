#!/usr/bin/env bash
# The end-to-end test of calu's Android app. The app in the emulator logs in to the SSH test
# box with its own key, starts `calu ide` there and decides two steps of a scripted session.
#
# Usage: extensions/android/scripts/e2e.sh [--password]
#
#   (no option)   the box's calu without a user password
#   --password    the box's second store, whose calu asks for the user password `user-pw`
#
# Before it: the toolchain container with a booted emulator and the SSH box.
#
#   extensions/android/scripts/dev.sh up && extensions/android/scripts/dev.sh emulator-start
#   CALU_SSHBOX_NAME=calu-sshbox-android CALU_SSHBOX_PORT=56531 uitest/sshbox/run.sh
#
# What it does:
#   1. Connects the toolchain container to the box's Docker network `calu-uitest-net` and
#      forwards a port in it to the box's sshd, so the emulator reaches sshd as 10.0.2.2:2222.
#   2. Builds the app and its test APK, installs both in the emulator and grants the app the
#      permission to post notifications.
#   3. Reads the app's public key (EndToEndTest#reportThePublicKey) and appends it to
#      /home/dev/.ssh/authorized_keys in the box, if it is not there.
#   4. Starts a scripted session in the box whose three commands each ask for a decision,
#      and waits up to 30 s until at least two of them wait (the test decides two).
#   5. Runs EndToEndTest in the emulator against the box. The test denies one step through
#      the bridge and allows one through the app's screens.
#   6. Reads both decisions back from the box's database.
#
# What it changes:
#   - the box: authorized_keys of dev, one new session, two decided steps (the third stays
#     open);
#   - the toolchain container: it joins the network `calu-uitest-net`, and a socat process
#     keeps forwarding port 2222 until the container ends;
#   - the emulator: the app and its test APK are installed anew, the app may post
#     notifications, and the test deletes the app's saved settings.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
DEV="$HERE/dev.sh"
BOX="${CALU_SSHBOX_NAME:-calu-sshbox-android}"
ANDROID="${CALU_ANDROID_NAME:-calu-android}"
NET=calu-uitest-net
PORT=2222
PACKAGE=io.github.kadeng.calu.mobile
RUNNER="$PACKAGE.test/androidx.test.runner.AndroidJUnitRunner"
TEST="$PACKAGE.EndToEndTest"

COMMAND=calu PGPORT=5432 PASSWORD=""
case "${1:-}" in
    "") ;;
    --password) COMMAND=/home/dev/pwstore/calu PGPORT=5433 PASSWORD=user-pw ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
esac

for name in "$BOX" "$ANDROID"; do
    if [ "$(docker container inspect -f '{{.State.Status}}' "$name" 2>/dev/null || true)" != running ]; then
        echo "the container $name does not run; see the top of this script" >&2
        exit 1
    fi
done

# Run one SQL statement in the box's database of this run and print its rows.
box_sql() {
    docker exec "$BOX" su postgres -c "psql -p $PGPORT -d calu -Atc \"$1\""
}

# 1. The emulator's way to the box.
if ! docker container inspect -f '{{range $k, $v := .NetworkSettings.Networks}}{{$k}} {{end}}' "$ANDROID" | grep -qw "$NET"; then
    docker network connect "$NET" "$ANDROID"
fi
if ! docker exec "$ANDROID" bash -c "exec 3<>/dev/tcp/127.0.0.1/$PORT" 2>/dev/null; then
    "$DEV" forward "$PORT" "$BOX:22" >/dev/null
    sleep 1
fi

# 2. The app and its tests.
"$DEV" gradle -q :app:assembleDebug :app:assembleDebugAndroidTest
"$DEV" adb install -r -t app/build/outputs/apk/debug/app-debug.apk >/dev/null
"$DEV" adb install -r -t app/build/outputs/apk/androidTest/debug/app-debug-androidTest.apk >/dev/null
"$DEV" adb shell pm grant "$PACKAGE" android.permission.POST_NOTIFICATIONS

# 3. The app's key on the server.
KEY="$("$DEV" adb shell am instrument -w -r -e class "$TEST#reportThePublicKey" "$RUNNER" \
    | tr -d '\r' | sed -n 's/^INSTRUMENTATION_STATUS: caluPublicKey=//p')"
case "$KEY" in
    "ecdsa-sha2-nistp256 "*) ;;
    *) echo "the app did not report its public key" >&2; exit 1 ;;
esac
docker exec -i -u dev "$BOX" bash -c '
    key="$(cat)"
    grep -qxF "$key" ~/.ssh/authorized_keys || printf "%s\n" "$key" >>~/.ssh/authorized_keys' <<<"$KEY"
echo "the app's key is installed for dev: $(cut -c1-60 <<<"$KEY")..."

# 4. A session with three steps that wait.
if [ -n "$PASSWORD" ]; then
    docker exec "$BOX" su - dev -c "cd project && printf '%s\n' '$PASSWORD' | $COMMAND start --no-attach -p 'scenario: escalations'" >/dev/null
else
    docker exec "$BOX" su - dev -c "cd project && $COMMAND start --no-attach -p 'scenario: escalations'" >/dev/null
fi
for _ in $(seq 1 30); do
    [ "$(box_sql "SELECT count(*) FROM escalations WHERE state = 'open'")" -ge 2 ] && break
    sleep 1
done
echo "steps that wait in the box: $(box_sql "SELECT count(*) FROM escalations WHERE state = 'open'")"

# 5. The test. The server's host keys go in as fingerprints, as ssh-keygen prints them.
HOSTKEYS="$(docker exec "$BOX" bash -c 'for f in /etc/ssh/ssh_host_*_key.pub; do ssh-keygen -lf "$f"; done' \
    | awk '{print $2}' | paste -sd, -)"
ARGS=(-e class "$TEST" -e caluHost 10.0.2.2 -e caluPort "$PORT" -e caluUser dev
    -e caluCommand "$COMMAND" -e caluHostKeys "$HOSTKEYS")
[ -n "$PASSWORD" ] && ARGS+=(-e caluPassword "$PASSWORD")
OUT="$("$DEV" adb shell am instrument -w "${ARGS[@]}" "$RUNNER" | tr -d '\r')"
echo "$OUT" | tail -n 12
grep -q '^OK (3 tests)' <<<"$OUT" || { echo "the end-to-end test failed" >&2; exit 1; }

# 6. Both decisions, as the server recorded them.
DENIED="$(box_sql "SELECT state FROM escalations WHERE note = 'denied by the Android end-to-end test' ORDER BY id DESC LIMIT 1")"
ALLOWED="$(box_sql "SELECT state FROM escalations WHERE note = 'allowed by the Android end-to-end test' ORDER BY id DESC LIMIT 1")"
echo "in the box's database: the bridge test's step is '$DENIED', the screen test's step is '$ALLOWED'"
[ "$DENIED" = denied ] && [ "$ALLOWED" = allowed ] || { echo "the decisions did not reach the database" >&2; exit 1; }
echo "end-to-end test passed (${1:-no password})"
