#!/usr/bin/env bash
# The end-to-end test of calu's Android app. The app in the emulator logs in to the SSH test
# box with its own key and starts `calu ide` there. It decides steps of two scripted sessions,
# chats with one of them, reviews the changes in its directory and starts a session of its own.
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
#   4. Deletes ~/chat-project in the box and makes it anew. Starts two scripted sessions in the
#      box, one after the other, in ~/project (created if missing) and in ~/chat-project. In each,
#      three commands ask for a decision at the same time. It waits up to 30 s for each
#      session's steps, and starts the session up to two times more if they do not all come. Then it starts a third session in ~/phone-project (created if
#      missing), which is idle after one sentence. Starts `calu web` on port 8810 (8811 with
#      --password), in place of one an earlier run left there.
#   5. Restricts the app's key in the box to `calu ide`, first with `restrict,command=...` and then with
#      `command=...` alone, and runs the test that such a key gets no terminal. Takes that back.
#      Then runs EndToEndTest in the emulator against the box. The test denies one step of the
#      first session through the bridge and allows one through the app's list of waiting
#      steps. In the chat with the second session it allows all three steps and sends a
#      message, which the session answers. It reviews the changes in that session's directory
#      and sends a comment on a changed line. From the session list it starts a session in
#      ~/phone-project, writes to it, and reads the history of the session that ran there.
#      In the web interface it attaches a session and renames it. That session's chat opens as the chat
#      pane, where it types a message, looks at the changes, and leaves and opens the chat again. With --password the app signs in by itself; otherwise the test types the password.
#      It changes the instructions of the command checker on the settings page.
#      In the Terminal tab it runs a login shell, turns the phone and back, and ends the shell.
#   6. Reads the decisions back from the box's database.
#   7. Checks there that the session in ~/phone-project is the one the test started.
#   8. Compares the instructions `calu checker show command` prints with what the test wrote.
#
# What it changes:
#   - the box: ~/chat-project, made anew as a git repository with one commit and one change;
#     authorized_keys of dev, four new sessions (the test's own ends the third),
#     five decided steps (the third step of the first session stays open), two more turns in
#     the second session (the message and the comment) and two turns in the test's own;
#     a session with a new name; the instructions of the command checker, which stay changed; `calu web`, which goes on running, and without --password
#     also its password, `web-pw`;
#   - the toolchain container: it joins the network `calu-uitest-net`, and a socat process
#     keeps forwarding port 2222 until the container ends;
#   - the emulator: the app and its test APK are installed anew, the app may post
#     notifications, and the test deletes the app's saved settings.
#
# Environment:
#   CALU_SSHBOX_NAME      the SSH box's container (default calu-sshbox-android)
#   CALU_ANDROID_NAME     the toolchain container (default calu-android)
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

COMMAND=calu PGPORT=5432 PASSWORD="" WEB_PORT=8810 WEB_PASSWORD=web-pw
case "${1:-}" in
    "") ;;
    --password) COMMAND=/home/dev/pwstore/calu PGPORT=5433 PASSWORD=user-pw WEB_PORT=8811 WEB_PASSWORD=user-pw ;;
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

# 4. Two sessions with three steps each that wait. The second starts after the steps of the
#    first wait, so that its steps are the newest: the chat test looks for the newest step.
#    Each has a directory of its own, because the server ends a session when another one
#    starts in its directory.
CHAT_NOTE="allowed in the chat by the Android end-to-end test"
CHAT_BEFORE="$(box_sql "SELECT count(*) FROM escalations WHERE note = '$CHAT_NOTE' AND state = 'allowed'")"
#    ~/chat-project is a git repository with one commit and one uncommitted change, which the chat
#    test reviews.
docker exec "$BOX" su - dev -c "rm -rf chat-project && mkdir chat-project && cd chat-project && git init -q -b main \
    && git config user.name Ada && git config user.email ada@example.org && printf '%s\n' \"print('hello')\" >greet.py \
    && git add greet.py && git commit -q -m 'Add the greeting' && printf '%s\n' \"print('hello, world')\" >greet.py"
#    The three commands ask at the same time only if none of them is late: calu holds a step that comes
#    after another one began to wait. On a busy machine that happens, so the session is started again.
for directory in project chat-project; do
    for attempt in 1 2 3; do
        if [ -n "$PASSWORD" ]; then
            started="$(docker exec "$BOX" su - dev -c "mkdir -p $directory && cd $directory && printf '%s\n' '$PASSWORD' | $COMMAND start --no-attach -p 'scenario: escalations'")"
        else
            started="$(docker exec "$BOX" su - dev -c "mkdir -p $directory && cd $directory && $COMMAND start --no-attach -p 'scenario: escalations'")"
        fi
        # `calu start` names the new session in its line "... calu attach --session <id>".
        session="$(sed -n 's/.*calu attach --session \([0-9a-f-]*\).*/\1/p' <<<"$started" | head -1)"
        [ -n "$session" ] || { echo "no session was started in ~/$directory: $started" >&2; exit 1; }
        open="SELECT count(*) FROM escalations WHERE state = 'open' AND session_id = '$session'"
        for _ in $(seq 1 30); do
            [ "$(box_sql "$open")" -eq 3 ] && break 2
            sleep 1
        done
        [ "$attempt" -lt 3 ] || { echo "the three steps of the session in ~/$directory do not wait" >&2; exit 1; }
    done
done
echo "steps that wait in the box: $(box_sql "SELECT count(*) FROM escalations WHERE state = 'open'")"

#    A third session, in ~/phone-project, which says one sentence and is idle. The test starts
#    a session of its own in that directory, and the server then ends this one.
#    A session of an earlier run whose server was restarted since still has no end in the
#    database, although its process is gone. Such rows are told apart by their ids.
PHONE="FROM sessions WHERE directory = '/home/dev/phone-project'"
LEFT_OVER="$(box_sql "SELECT id $PHONE AND ended_at IS NULL" | paste -sd' ' -)"
if [ -n "$PASSWORD" ]; then
    started="$(docker exec "$BOX" su - dev -c "mkdir -p phone-project && cd phone-project && printf '%s\n' '$PASSWORD' | $COMMAND start --no-attach -p 'scenario: hello'")"
else
    started="$(docker exec "$BOX" su - dev -c "mkdir -p phone-project && cd phone-project && $COMMAND start --no-attach -p 'scenario: hello'")"
fi
REPLACED="$(sed -n 's/.*calu attach --session \([0-9a-f-]*\).*/\1/p' <<<"$started" | head -1)"
[ -n "$REPLACED" ] || { echo "no session was started in ~/phone-project: $started" >&2; exit 1; }

#    The web interface. Without a calu user password it asks for a password of its own.
docker exec "$BOX" su - dev -c "tmux kill-session -t calu-web-$WEB_PORT 2>/dev/null || true; rm -f /tmp/calu-web-$WEB_PORT.log"
if [ -z "$PASSWORD" ]; then
    docker exec "$BOX" su - dev -c "printf '%s\n' '$WEB_PASSWORD' '$WEB_PASSWORD' | $COMMAND web --set-password >/dev/null"
fi
docker exec "$BOX" su - dev -c "tmux new-session -d -s calu-web-$WEB_PORT \
    \"echo '$PASSWORD' | $COMMAND web --port $WEB_PORT >/tmp/calu-web-$WEB_PORT.log 2>&1\""
for _ in $(seq 1 30); do
    docker exec "$BOX" grep -q '^calu web on' "/tmp/calu-web-$WEB_PORT.log" 2>/dev/null && break
    sleep 1
done
docker exec "$BOX" grep '^calu web on' "/tmp/calu-web-$WEB_PORT.log" ||
    { echo "calu web did not start: $(docker exec "$BOX" cat "/tmp/calu-web-$WEB_PORT.log")" >&2; exit 1; }

#    Other instructions than those the test writes, so that it has something to change.
calu_with_password() {
    docker exec -i "$BOX" su - dev -c "{ [ -z '$PASSWORD' ] || echo '$PASSWORD'; } | $COMMAND $1"
}
docker exec "$BOX" su - dev -c "echo 'Before the test.' >/tmp/instructions.txt"
calu_with_password "checker set command --instructions-file /tmp/instructions.txt" >/dev/null

# 5. The tests. The server's host keys go in as fingerprints, as ssh-keygen prints them.
HOSTKEYS="$(docker exec "$BOX" bash -c 'for f in /etc/ssh/ssh_host_*_key.pub; do ssh-keygen -lf "$f"; done' \
    | awk '{print $2}' | paste -sd, -)"
ARGS=(-e caluHost 10.0.2.2 -e caluPort "$PORT" -e caluUser dev
    -e caluCommand "$COMMAND" -e caluHostKeys "$HOSTKEYS"
    -e caluWebPort "$WEB_PORT" -e caluWebPassword "$WEB_PASSWORD")
[ -n "$PASSWORD" ] && ARGS+=(-e caluPassword "$PASSWORD")

# Run the test class or method $1 with further options for `am instrument`; it has to report $2 tests.
instrument() {
    local class="$1" count="$2" out
    shift 2
    out="$("$DEV" adb shell am instrument -w -e class "$class" "${ARGS[@]}" "$@" "$RUNNER" | tr -d '\r')"
    echo "$out" | tail -n 12
    grep -qE "^OK \($count tests?\)" <<<"$out" || { echo "the end-to-end test failed" >&2; exit 1; }
}

# Rewrite the line of the app's key in dev's ~/.ssh/authorized_keys in the box, with the key
# options $1 before the key ("" for none).
options() {
    docker exec -i -u dev "$BOX" bash -c '
        key="$(cat)"
        { grep -vF "$key" ~/.ssh/authorized_keys; printf "%s\n" "$1$key"; } >/tmp/authorized_keys
        cat /tmp/authorized_keys >~/.ssh/authorized_keys' - "$1" <<<"$KEY"
}
trap 'options ""' EXIT
#    First with the key restricted to calu in the two ways of authorized_keys, then without.
for line in "restrict,command=\"$COMMAND ide\" " "command=\"$COMMAND ide\" "; do
    options "$line"
    instrument "$TEST#aRestrictedKeyGetsNoTerminal" 1 -e caluRestricted true
done
options ""
instrument "$TEST" 9

# 6. The decisions, as the server recorded them.
DENIED="$(box_sql "SELECT state FROM escalations WHERE note = 'denied by the Android end-to-end test' ORDER BY id DESC LIMIT 1")"
ALLOWED="$(box_sql "SELECT state FROM escalations WHERE note = 'allowed by the Android end-to-end test' ORDER BY id DESC LIMIT 1")"
CHAT_AFTER="$(box_sql "SELECT count(*) FROM escalations WHERE note = '$CHAT_NOTE' AND state = 'allowed'")"
echo "in the box's database: the bridge test's step is '$DENIED', the screen test's step is '$ALLOWED'," \
    "the chat test allowed $((CHAT_AFTER - CHAT_BEFORE)) steps"
[ "$DENIED" = denied ] && [ "$ALLOWED" = allowed ] && [ $((CHAT_AFTER - CHAT_BEFORE)) -eq 3 ] ||
    { echo "the decisions did not reach the database" >&2; exit 1; }

# 7. The session the test started from the phone: it runs in ~/phone-project, and the one
#    that ran there before has ended.
STARTED="$(box_sql "SELECT id $PHONE AND ended_at IS NULL" \
    | grep -vxF -e "$REPLACED" ${LEFT_OVER:+$(printf -- '-e %s ' $LEFT_OVER)} || true)"
ENDED="$(box_sql "SELECT count(*) $PHONE AND id = '$REPLACED' AND ended_at IS NOT NULL")"
echo "in ~/phone-project: the session $STARTED runs, the one before it has ended: $ENDED"
[ "$(wc -w <<<"$STARTED")" -eq 1 ] && [ "$STARTED" != "$REPLACED" ] && [ "$ENDED" -eq 1 ] ||
    { echo "the session started from the phone is not the one that runs in ~/phone-project" >&2; exit 1; }

# 8. The instructions, as the server stores them: the text of INSTRUCTIONS in EndToEndTest.kt.
STORED="$(calu_with_password "checker show command" 2>/dev/null)"
[ "$STORED" = $'# Vom Telefon – geändert\n\nDENY für „rm“ außerhalb von /tmp.\nThe third line.' ] ||
    { echo "the server has other instructions than the test wrote: $STORED" >&2; exit 1; }
echo "the command checker's instructions are the ones written on the phone"
echo "end-to-end test passed (${1:-no password})"
