#!/usr/bin/env bash
# Build and test calu's Android app in a container: Gradle, the Android SDK and the emulator
# run in `calu-android`, so the development machine needs only Docker.
#
# Usage: extensions/android/scripts/dev.sh <command> [args]
#
#   up [--rebuild]        build the image `calu-android:latest` if it is missing (or always
#                         with --rebuild) and start the container `calu-android`; a running
#                         container stays, unless the image was just built: then it is
#                         replaced (a running emulator ends with it)
#   gradle <args...>      run ./gradlew in extensions/android, e.g. `gradle testDebugUnitTest`
#   emulator-start        create the virtual device "calu-a36" if it is missing (1080x2340
#                         at 420 dpi, the screen of a Samsung Galaxy A36), start it without a
#                         window, wait until Android has booted, set its window, transition and
#                         animator scales to 0 and switch its error dialogs off
#   emulator-stop         stop the emulator
#   adb <args...>         run adb against the emulator
#   screenshot <file>     save a PNG of the emulator's screen to <file> on this machine
#   shell <command>       run a shell line in the container
#   forward <port> <host:port>
#                         listen on <port> inside the container and pass connections on, so
#                         that the app in the emulator reaches <host:port> as 10.0.2.2:<port>
#   down                  stop and remove the container (the image and the volume stay)
#
# What it touches on this machine:
#   - the Docker image `calu-android:latest`, the container `calu-android` and the volume
#     `calu-android-home` (Gradle's cache, the virtual device);
#   - this checkout, mounted read-write at /workspace: Gradle writes its build directories
#     below extensions/android. The container runs as the calling user, so those files
#     belong to that user.
#   - /dev/kvm, passed into the container for the emulator, with the device's group added to
#     the container's user. Without /dev/kvm the emulator is started without acceleration
#     and is very slow.
#
# Environment:
#   CALU_ANDROID_NAME     the container's name (default calu-android); the volume is <name>-home
#   CALU_ANDROID_MEMORY   its memory limit (default 12g)
#   CALU_ANDROID_NETWORK  a Docker network to join as well, e.g. calu-uitest-net, where the
#                         SSH test server is (uitest/sshbox)
set -euo pipefail

NAME="${CALU_ANDROID_NAME:-calu-android}"
IMAGE=calu-android:latest
VOLUME="$NAME-home"
MEMORY="${CALU_ANDROID_MEMORY:-12g}"
HERE="$(cd "$(dirname "$0")" && pwd)"
REPO="$(cd "$HERE/../../.." && pwd)"
AVD=calu-a36
APP=/workspace/extensions/android

# Run a command in the container, in extensions/android, with this script's standard input.
in_container() {
    docker exec -i -w "$APP" "$NAME" "$@"
}

# End the script with an error message and exit code 1 unless the container runs.
need_container() {
    if [ "$(docker container inspect -f '{{.State.Running}}' "$NAME" 2>/dev/null || true)" != true ]; then
        echo "$NAME does not run: start it with \`$0 up\`" >&2
        exit 1
    fi
}

command="${1:-}"
[ $# -gt 0 ] && shift
case "$command" in
    up)
        built=no
        if [ "${1:-}" = "--rebuild" ] || ! docker image inspect "$IMAGE" >/dev/null 2>&1; then
            docker build -t "$IMAGE" "$HERE/../docker"
            built=yes
        fi
        state="$(docker container inspect -f '{{.State.Status}}' "$NAME" 2>/dev/null || true)"
        # A container of an image that was just built anew is replaced, so that it runs the new one.
        if [ "$state" = running ] && [ "$built" = no ]; then
            echo "$NAME is already running"
            exit 0
        fi
        [ -n "$state" ] && docker rm -f "$NAME" >/dev/null
        kvm=()
        if [ -e /dev/kvm ]; then
            kvm=(--device /dev/kvm --group-add "$(stat -c %g /dev/kvm)")
        else
            echo "no /dev/kvm: the emulator will run without acceleration" >&2
        fi
        docker run -d --name "$NAME" --hostname "$NAME" --memory "$MEMORY" --shm-size 2g \
            --user "$(id -u):$(id -g)" "${kvm[@]}" \
            -v "$REPO:/workspace" -v "$VOLUME:/home/dev" \
            "$IMAGE" >/dev/null
        if [ -n "${CALU_ANDROID_NETWORK:-}" ]; then
            docker network connect "$CALU_ANDROID_NETWORK" "$NAME"
        fi
        echo "$NAME started"
        ;;
    gradle)
        need_container
        in_container ./gradlew --console=plain "$@"
        ;;
    emulator-start)
        need_container
        in_container bash -euc '
            if ! avdmanager list avd -c | grep -qx "'"$AVD"'"; then
                echo no | avdmanager create avd -n "'"$AVD"'" -k "$CALU_ANDROID_SYSTEM_IMAGE" -d pixel_7 >/dev/null
                config="$ANDROID_AVD_HOME/'"$AVD"'.avd/config.ini"
                sed -i -e "/^hw.lcd.width/d" -e "/^hw.lcd.height/d" -e "/^hw.lcd.density/d" \
                    -e "/^hw.keyboard=/d" -e "/^hw.ramSize/d" "$config"
                printf "%s\n" hw.lcd.width=1080 hw.lcd.height=2340 hw.lcd.density=420 \
                    hw.keyboard=yes hw.ramSize=4096 >>"$config"
            fi
            if adb devices | grep -q "^emulator-"; then
                echo "the emulator already runs"
            else
                accel=on
                [ -w /dev/kvm ] || accel=off
                nohup emulator -avd "'"$AVD"'" -no-window -no-audio -no-boot-anim -no-snapshot \
                    -gpu swiftshader_indirect -accel "$accel" >"$HOME/emulator.log" 2>&1 &
            fi
            adb wait-for-device
            for _ in $(seq 1 240); do
                [ "$(adb shell getprop sys.boot_completed 2>/dev/null | tr -d "\r")" = 1 ] && break
                sleep 2
            done
            [ "$(adb shell getprop sys.boot_completed | tr -d "\r")" = 1 ] || {
                echo "Android did not boot within 8 minutes: see ~/emulator.log in the container" >&2
                exit 1
            }
            adb shell settings put global window_animation_scale 0
            adb shell settings put global transition_animation_scale 0
            adb shell settings put global animator_duration_scale 0
            # Without this, "System UI is not responding" after a slow boot covers the app under test.
            adb shell settings put global hide_error_dialogs 1
            echo "the emulator has booted: Android $(adb shell getprop ro.build.version.release | tr -d "\r")"
        '
        ;;
    emulator-stop)
        need_container
        in_container bash -c 'adb emu kill >/dev/null 2>&1 || true; echo "the emulator is stopped"'
        ;;
    adb)
        need_container
        in_container adb "$@"
        ;;
    screenshot)
        need_container
        [ -n "${1:-}" ] || { echo "usage: $0 screenshot <file>" >&2; exit 2; }
        in_container adb exec-out screencap -p >"$1"
        echo "$1"
        ;;
    shell)
        need_container
        in_container bash -c "$*"
        ;;
    forward)
        need_container
        [ $# -eq 2 ] || { echo "usage: $0 forward <port> <host:port>" >&2; exit 2; }
        docker exec -d "$NAME" socat "TCP-LISTEN:$1,fork,reuseaddr" "TCP:$2"
        echo "10.0.2.2:$1 in the emulator reaches $2"
        ;;
    down)
        docker rm -f "$NAME" >/dev/null 2>&1 || true
        echo "$NAME removed"
        ;;
    *)
        # The usage is the comment at the top of this file.
        sed -n '2,${/^#/!q;s/^# \{0,1\}//;p}' "$0"
        exit 2
        ;;
esac
