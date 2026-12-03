# calu for Android

A phone app for the steps that wait for you: it lists the tool calls of every calu session that
need a person's decision, lets you allow or deny them, shows the sessions and what was said in
them, and notifies you when a new step waits. It reaches calu through SSH with a key of its own.

State: first version (0.1.0), built and tested in an emulator with the screen of a Samsung
Galaxy A36 (1080x2340, Android 16). It has not run on a real phone yet; "What is not tested"
at the end says what that leaves open. It runs on Android 12 and later.

## How calu is reached

    app ── SSH, the app's own key ──> sshd on the server
                                        └─ calu ide          (started by the app, one per connection)
                                             └─ PostgreSQL   (calu's login, on the server)

The app starts `calu ide` on the server and speaks its protocol (JSON-RPC, one JSON object per
line) on the streams of that SSH channel. The requests are `ide.herd.*`
(`src/calu/ide/herdview.py`): the waiting steps, a decision, the sessions, the history of one,
and a watch that reports changes every 5 seconds.

- **No port is opened**, on the phone or on the server. No SSH port forwarding is used, so no
  other app on the phone can reach the database or calu.
- **The database login never leaves the server.** `calu ide` uses the login of the SSH user
  there. The app holds no database password and no database address.
- The server needs a calu that has the `herd` requests (this branch or later) and a `calu
  setup` done for the SSH user. An older calu is refused with a message that says so.

## What the app keeps, and where

| What | Where | Leaves the phone |
|---|---|---|
| The SSH private key (ECDSA P-256) | Android Keystore, generated there, not exportable | never; signing happens in the Keystore |
| The SSH public key | shown in the app, "Copy" puts the `authorized_keys` line on the clipboard | by your hand only; the app uploads nothing |
| The server, port, user, calu command | the app's private settings | no |
| The fingerprints of the host keys you accepted | the app's private settings | no |
| The calu user password, only if you tick "Remember on this phone" | the app's private settings, encrypted with an AES-256-GCM key of the Android Keystore | sent to `calu ide` over the SSH channel when it asks |

Android backups and device transfers are switched off for the app (`allowBackup="false"`,
`data_extraction_rules.xml`), and Keystore keys cannot be backed up at all. Uninstalling the
app deletes the key.

"New key" deletes the key and creates another one. Nothing changes on any server: remove the
old line from `authorized_keys` there and add the new one.

The key needs no screen unlock per use, so that the app can reconnect in the background. The
app has no lock of its own: anyone who can use the unlocked phone can decide steps.

## First use

1. Install the app (see "Building"). It shows its public key. Tap **Copy**.
2. On the server, as the user who runs calu, append the line to `~/.ssh/authorized_keys`.
   To let this key start nothing but the bridge, restrict it (tested; write the path that
   `command -v calu` prints):

       restrict,command="/home/you/.local/bin/calu ide" ecdsa-sha2-nistp256 AAAA... calu-android

3. In the app enter the server, the user and the port, then **Connect**.
4. The app shows the fingerprint of the server's host key. Compare it with
   `ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub` on the server (or the `ecdsa` or `rsa`
   file; the app shows the key the server chose) and tap **Trust**. A later connection to a
   server that shows another key stops with a warning that names both.
5. If calu's logins on the server have a user password, the app asks for it once per
   connection, or never again after "Remember on this phone".

"calu command on the server" is `calu` by default. The app runs it in a login shell and adds
`~/.local/bin` to the path. Write a full path if calu is somewhere else.

## The screens

- **Waiting**: the steps that wait, oldest first, of every session of the server's database.
  A tap opens one: why calu asks, the step as calu recorded it, a note for Claude, **Deny**
  and **Allow**. A step whose session is gone can only be dismissed. The list follows the
  server by itself.
- **Sessions**: the running sessions, on request also the ones that ended last. A tap shows
  the recorded turns of the conversation, the newest 50, on request up to 200. The app reads
  only; it sends no message to a session.
- **Settings**: mute the notifications (1 hour, 8 hours, or until you unmute), disconnect,
  forget the remembered password, the key.

## Notifications

While the app is connected, a new step that waits gets a notification with where the session
runs, the step and the reason; a tap opens the app. It is removed when the step is decided,
here or elsewhere. Nothing is notified while the app's screen is visible (the list shows the
step) or while the mute holds; a step that came during a mute stays silent afterwards.

To be connected while it is not on screen, the app runs a foreground service with a silent
notification ("Connected. 2 steps wait for you."). It ends with **Disconnect**. A lost
connection is restored after 5, 15 and then every 60 seconds; a server that does not answer a
sign-of-life request within 15 seconds counts as lost.

There is no push service: the app learns of a step only through its own SSH connection. If
Android ends the app's process, the notifications stop until you open the app again.

## Building and testing

Nothing but Docker is needed on the development machine. `scripts/dev.sh` builds an image
with the JDK, the Android SDK and an emulator, and runs Gradle and the emulator in a
container, as the calling user. **Building the image accepts the Android SDK licences**
(`sdkmanager --licenses`); Google's tools cannot be installed without that.

    extensions/android/scripts/dev.sh up                 # image and container (about 10 minutes the first time)
    extensions/android/scripts/dev.sh gradle assembleDebug
    extensions/android/scripts/dev.sh gradle testDebugUnitTest
    extensions/android/scripts/dev.sh emulator-start     # the virtual device "calu-a36", headless
    extensions/android/scripts/dev.sh gradle connectedDebugAndroidTest
    extensions/android/scripts/dev.sh screenshot /tmp/screen.png

The debug APK is `app/build/outputs/apk/debug/app-debug.apk`; install it on a phone with
`adb install`. There is no release build with a signing key yet.

The emulator needs `/dev/kvm`; the script passes the device into the container, so the user
need not be in the group `kvm`.

Three layers of tests:

| Layer | Where | What |
|---|---|---|
| JVM | `app/src/test` | the JSON-RPC client, the bridge requests, the SSH key and signature formats (against a key made by OpenSSH), the controller with its host key, password, retry and notification rules, the texts |
| Emulator | `app/src/androidTest` | the real screens and controller against a scripted server (`ScreensTest`), the activity, the foreground service and Android's notifications (`NotificationsTest`), the Keystore key and the encrypted password (`KeystoreTest`) |
| End to end | `scripts/e2e.sh` | the app in the emulator against the SSH test box of `uitest/sshbox`: real sshd, `calu ide`, PostgreSQL and a scripted session. One step is denied through the bridge, one allowed through the screens, and both are read back from the database. `--password` runs it against the store that asks for the calu user password |

    CALU_SSHBOX_NAME=calu-sshbox-android CALU_SSHBOX_PORT=56531 uitest/sshbox/run.sh
    extensions/android/scripts/e2e.sh
    extensions/android/scripts/e2e.sh --password

The end-to-end tests are skipped by `connectedDebugAndroidTest`, which gives them no server.

## The code

| Path (below `app/src/main/java/io/github/kadeng/calu/mobile/`) | Content |
|---|---|
| `rpc/RpcClient.kt` | JSON-RPC over lines, without a socket of its own |
| `herd/Herd.kt`, `herd/BridgeHerd.kt` | what the app asks of a server, and those requests on `calu ide` |
| `ssh/SshKeys.kt` | the SSH forms of a P-256 key and signature, the fingerprint |
| `ssh/KeyVault.kt` | the app's key in the Android Keystore |
| `ssh/SshBridge.kt` | the SSH connection, the host key check, `calu ide` on an exec channel |
| `data/Settings.kt` | what the app remembers; the encryption of the remembered password |
| `app/Controller.kt`, `app/Connector.kt` | the app's state and everything that changes it |
| `notify/` | the notifications and the foreground service |
| `ui/` | the screens (Jetpack Compose) |

Libraries, all pinned: ConnectBot's SSH library (`org.connectbot:sshlib`, Apache-2.0),
kotlinx-serialization, kotlinx-coroutines, Jetpack Compose with Material 3.

## What is not tested

- A real phone. Everything ran in the emulator: Android 16, the screen size and density of a
  Galaxy A36, a software-backed Keystore. A Samsung phone has a hardware-backed Keystore and
  Samsung's own battery rules.
- How long Android keeps the foreground service alive on a phone that lies idle. Android's
  Doze suspends network access of idle phones; if notifications come late, set the app's
  battery use to "Unrestricted" in Android's settings.
- A change of network (Wi-Fi to mobile data) on a device. The reconnect is tested with a
  scripted connection that ends, not with a real network.
- Android 12 to 15. The app is built for them (`minSdk 31`), and only Android 16 ran.
