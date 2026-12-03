# The Android toolchain for calu's Android app: JDK, Android SDK, emulator and one system
# image. `scripts/dev.sh` builds it and runs Gradle and the emulator in it, so that the
# development machine needs only Docker.
#
# Building this image accepts the Android SDK licences (`sdkmanager --licenses`); Google's
# tools cannot be installed without that.
FROM ubuntu:24.04

ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
        openjdk-21-jdk-headless ca-certificates curl unzip git socat openssh-client \
        libgl1 libpulse0 libnss3 libxcomposite1 libxcursor1 libxi6 libxtst6 libxrandr2 \
        libxkbfile1 libx11-xcb1 libxcb-cursor0 libxcb-icccm4 libxcb-image0 libxcb-keysyms1 \
        libxcb-randr0 libxcb-render-util0 libxcb-shape0 libxcb-xinerama0 libxcb-xkb1 \
        libxkbcommon-x11-0 libdbus-1-3 libfontconfig1 libasound2t64 libdrm2 libgbm1 \
    && rm -rf /var/lib/apt/lists/*

ENV ANDROID_HOME=/opt/android-sdk
ENV ANDROID_SDK_ROOT=/opt/android-sdk
ENV PATH=$ANDROID_HOME/cmdline-tools/latest/bin:$ANDROID_HOME/platform-tools:$ANDROID_HOME/emulator:$PATH

# Google's command-line tools, pinned: the archive's SHA-1 is the one in Google's
# repository index (repository2-3.xml) on 2026-12-03, and this is its SHA-256.
ARG CMDLINE_TOOLS=commandlinetools-linux-17093898_latest.zip
ARG CMDLINE_TOOLS_SHA256=c71a5ad028f8cd0ed744b0876beb0007f93d082a7ba3e215685bb2b6420da9d3
RUN curl -fsSL -o /tmp/tools.zip "https://dl.google.com/android/repository/${CMDLINE_TOOLS}" \
    && echo "${CMDLINE_TOOLS_SHA256}  /tmp/tools.zip" | sha256sum -c - \
    && mkdir -p "$ANDROID_HOME/cmdline-tools" \
    && unzip -q /tmp/tools.zip -d "$ANDROID_HOME/cmdline-tools" \
    && mv "$ANDROID_HOME/cmdline-tools/cmdline-tools" "$ANDROID_HOME/cmdline-tools/latest" \
    && rm /tmp/tools.zip

# Android 16 (API 36) is what a Samsung Galaxy A36 runs after its first system update; it
# shipped with Android 15.
ARG PLATFORM=android-36
ARG BUILD_TOOLS=36.0.0
ARG SYSTEM_IMAGE=system-images;android-36;google_apis;x86_64
RUN yes | sdkmanager --licenses >/dev/null \
    && sdkmanager "platform-tools" "platforms;${PLATFORM}" "build-tools;${BUILD_TOOLS}" \
        "emulator" "${SYSTEM_IMAGE}" >/dev/null \
    && chmod -R a+rX "$ANDROID_HOME"
ENV CALU_ANDROID_SYSTEM_IMAGE=${SYSTEM_IMAGE}

# The platform the app is compiled against (compileSdk in app/build.gradle.kts): the Compose
# libraries ask for 37.1 or later. It only decides which APIs the compiler knows; the app
# targets API 36 and the emulator above runs it.
ARG COMPILE_PLATFORM=android-37.1
RUN sdkmanager "platforms;${COMPILE_PLATFORM}" >/dev/null && chmod -R a+rX "$ANDROID_HOME"

# The container runs as the developer's own uid (dev.sh), with this directory as its home:
# Gradle's cache and the emulator's virtual device are kept there, in a Docker volume.
RUN mkdir -p /home/dev && chmod 1777 /home/dev
ENV HOME=/home/dev
# Java programs take the home directory from the user database, not from HOME, so Gradle and
# the SDK's tools are told where to keep their files.
ENV GRADLE_USER_HOME=/home/dev/.gradle
ENV ANDROID_USER_HOME=/home/dev/.android
ENV ANDROID_AVD_HOME=/home/dev/.android/avd
WORKDIR /workspace/extensions/android
CMD ["sleep", "infinity"]
