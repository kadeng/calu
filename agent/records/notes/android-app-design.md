# The Android app: design

The owner's words are requirement 101. The decisions are PLAN D326. The user's description is
`extensions/android/README.md`; this note holds what the next agent needs beyond it: why the
app is built this way, the protocol, and what was left out. Built on the branch
`feature/android-app`, 2026-12-03.

## 1. The question of the transport

The owner asked for an app that "connects to the remote DB" through SSH, and then: "it should
not open a port for the entire Android network stack, the DB should just be useable by the
app itself. Not sure if that's easily possible, but please find a way." And: "As long as the
credentials are isolated in the app, it's fine."

| Way | Port on the phone | What the phone holds | Verdict |
|---|---|---|---|
| SSH local port forward to PostgreSQL, a JDBC driver in the app | a loopback port every app on the phone can connect to | the SSH key and the database password; calu's SQL in a second language | rejected: it is what the owner ruled out, and it copies `calu.herd` into Kotlin |
| SSH `direct-tcpip` channel as the socket of a JDBC driver | none | the SSH key and the database password; calu's SQL in Kotlin | possible, rejected: the database login leaves the server, and every schema change needs a new app |
| **`calu ide` on an SSH exec channel** | **none** | **the SSH key only** | **chosen** |

The app starts `calu ide` on the server, as the PyCharm plugin does in its SSH mode
(`extensions/jetbrains/README.md`, mode C), and speaks the bridge protocol on the channel's
streams. The database login is the SSH user's own on the server (`calu.ide.access`). The app
reads and changes the database only through `calu.herd`, so a decision made on the phone is
the same call as `calu resolve`.

The app does not open a database connection itself: the connection is made on the server, by
`calu ide`, and the app sees the database's content through it. This differs from the
owner's first sentence ("it should connect to the remote DB"). It follows the two later
ones: no port on the phone, and the credentials isolated in the app.

## 2. The bridge requests (`src/calu/ide/herdview.py`)

A client without database access needs the herd, which the editors never asked the bridge
for: they attach to one session. `HerdView` adds, under the capability `herd`:

| Request | Answer |
|---|---|
| `ide.herd.waiting` | `{escalations: [{id, session_id, where, about, reason, rendered, created_at, unanswerable}]}`, oldest first; `rendered` is cut at 20,000 characters |
| `ide.herd.resolve {id, decision, note}` | `{resolved}`; `decision` is allow, deny, answer or cancel; false if it was decided already |
| `ide.herd.sessions {all}` | `{sessions: [{id, name, where, state, open_escalations, started_at, ended_at, stale, claude_session_id}]}`; `all` adds the 20 sessions that ended last |
| `ide.herd.history {session_id, limit}` | `{turns: [{index, markdown, started_at}], total}`; the newest `limit` turns (default 50, at most 200), oldest first |
| `ide.herd.watch`, `ide.herd.unwatch` | start and stop the notification below |
| notification `ide.herd.changed {waiting, new}` | sent when the set of open escalations changed, compared every 5 s; `waiting` without `rendered`, `new` the ids that were not open at the last message; the first one names everything that is open |

They are read with `Access.read` and changed with `Access.change`, so `ide.unlock` and the
error -32010 ("needs the user password") work as for the editors. The decision is recorded
with `herd.caller()`, as from the command line.

The watch polls. The database has notifications (`calu.db.notify`); the bridge's kept
connection (D323) is not a listening one, and five seconds are enough for a notification on
a phone. A later step can listen instead without a change of the protocol.

## 3. The key

- ECDSA P-256, generated **inside the Android Keystore** (`AndroidKeyVault`), for signing with
  SHA-256 only, not exportable. The app never holds the private key: the SSH library asks for
  a signature through its `SignatureProxy`, the Keystore signs, and `SshKeys.sshSignature`
  turns the DER signature into the SSH form.
- Ed25519 would be the usual choice for a new SSH key. The Android Keystore offers it only
  from Android 13 (from memory, not checked on a device). The app runs from Android 12.
  P-256 is in every Keystore, and it is hardware-backed where a phone has secure hardware.
  OpenSSH accepts both.
- No user authentication per use (`setUserAuthenticationRequired` is not set): the app
  reconnects in the background, where nobody can show a fingerprint. An app lock is in
  section 8.
- The public key line, the blob and the fingerprint are computed by the app's own code
  (`SshKeys.kt`, 130 lines) and tested against a key pair of OpenSSH; the end-to-end test
  logs in to a real sshd with it.

## 4. The server's host key

Trust on first use, by hand: the first connection stops with the fingerprint (SHA-256, as
`ssh-keygen -l` prints it), and the app goes on only after "Trust". The accepted fingerprint
is stored per host and port. Another key later stops the connection with both fingerprints
and a warning; "Trust" replaces the stored one.

The connection is refused inside the SSH handshake (`ServerHostKeyVerifier` returns false),
so no authentication is tried against a server the user did not accept.

## 5. The password

`calu ide` needs the calu user password when the server's logins have one (D265). The app
asks for it per connection. "Remember on this phone" stores it encrypted with an AES-256-GCM
key of the Keystore (`KeystoreSecretBox`). A remembered password the server refuses is
deleted and asked again. Without a remembered password, a reconnect in the background stops
at the question; the ongoing notification says so.

## 6. The app's parts

    MainActivity ── shows ──> Controller.state            (one Controller per process, in CaluApp)
    WatchService ── keeps the process alive, shows the ongoing notification
    Controller ── Connector ──> SshBridge ──> RpcClient ──> BridgeHerd : Herd
               ── Notifier  ──> EscalationNotifier

`Controller` (`app/Controller.kt`) is plain Kotlin on a coroutine scope: no Android class, so
its rules run as JVM tests on virtual time. The connection's states are `Link`: Offline,
Connecting, HostKey (waits for the user), Password (waits for the user), Online, Failed.

- A failure before the first time online is shown and not retried. A lost connection after
  that is retried after 5, 15, 60, 60, ... seconds. A refused key, a server that is too old
  and incomplete settings are never retried.
- Lost means: the channel ended, a request failed with a closed connection, or `ide.ping`
  (every 30 s) got no answer within 15 s.
- A step is notified once per process: its id is remembered across reconnects, because the
  watch's first report after a reconnect names every open step again.
- `SshBridge.close` closes the channel on a thread of its own. The end-to-end test found
  that the first build closed it on the main thread, which Android answers with
  `NetworkOnMainThreadException`.

The interfaces `Herd`, `Connector`, `Notifier`, `KeyVault`, `SettingsStore` and `SecretBox`
are the seams of the tests; `app/src/testShared` holds their scripted forms for both test
layers.

## 7. The toolchain

`extensions/android/scripts/dev.sh` runs Gradle and the emulator in a Docker container. The
reason is this machine: the user is not in the group `kvm` and has no sudo, and Docker passes
`/dev/kvm` into a container with the device's group added. The container runs as the calling
user, so Gradle's files in the checkout belong to that user.

All versions are pinned, and none was younger than three days when chosen. calu's own
dependencies follow the same rule (`exclude-newer = "3 days"` in `pyproject.toml`).

| Part | Version |
|---|---|
| Android Gradle Plugin | 9.5.3 |
| Kotlin | 2.4.21 |
| Gradle | 9.9.3; distribution and wrapper jar checked against Gradle's published SHA-256 |
| Compose BOM | 2026.11.01 |
| `org.connectbot:sshlib` | 2.2.52; 2.2.53 was two days old |
| kotlinx-serialization-json | 1.12.0 |
| kotlinx-coroutines | 1.10.2 |
| Google's command-line tools | pinned by SHA-256 |

`compileSdk` is 37.1, the least the Compose libraries accept. `targetSdk` is 36, and the
emulator runs Android 16.

The SSH library marks its classes `Connection` and `Session` as deprecated and ships nothing
in their place; the warning is suppressed in `SshBridge.kt` with that reason.

## 8. Left out

- **An app lock** (fingerprint or PIN before a decision). The key would need user
  authentication per use, which stops reconnects in the background; a lock of the decision
  buttons alone would not. Not asked for.
- **Answering Claude's questions in the list of waiting steps** (`decision: answer`). The
  list shows such an escalation with Deny and Allow only. The chat (section 10) shows the
  question's options and sends the answer.
- **Starting a session from the phone.** `ide.start` starts one in the bridge's working
  directory, which is the SSH user's home for the app. It needs a directory parameter and a
  way to choose the directory on the phone.
- **Push without a connection.** A notification needs the app's process and its SSH
  connection. A push service would need a server that Google's or Samsung's cloud can reach.
- **A signed release build**, a store listing, an icon made by a designer.
- **More than one server.** One server per installation; the accepted host keys are already
  stored per host and port.
- **iOS.**

## 9. Tests

`extensions/android/README.md`, "Building and testing", names the three layers;
`test-plan.md` AH and AW are the records of the runs. The server side is
`tests/db/test_ide_herd_db.py`.

## 10. The chat (requirement 118, PLAN D352, 2026-12-19)

The owner asked for a chat like the Claude app's, with the diffs inline, and said not to use
the web's chat UI, so that the web is not made worse for the phone's sake. The chat pane of
`calu web` is the VSCode extension's webview (D261); a phone layout in it would have meant
changes to both. So the app draws its own chat in Compose and shares nothing with the pane
but the protocol.

### 10.1 What is reused

    calu session ──events──► calu ide ──session.event──► RpcClient ──► BridgeSessionLink
                                                                            │ ViewEvent
                                              ChatSession: view := applyEvent(view, event)
                                                                            │ ChatState
                                                    ChatScreen ◄── TranscriptRows.of(view)

| Part | Where it comes from |
|---|---|
| The requests | `ide.attach`, `ide.detach`, `session.call`: the editor plugins' (`vscode-extension-spec.md` section 2). No new request. |
| The view model: `ViewState`, `applyEvent`, `applyAttach`, `applyHistory` | `extensions/jetbrains/shared`, compiled by the Gradle module `sessionview`. It is a port of the VSCode extension's `viewState.ts` and has that plugin's tests. |
| One row per transcript item (`rowOf`): title, text, decision chip, detail | the same module, `chat/Rows.kt` |

The module `sessionview` has no source. Its `build.gradle.kts` names the files it compiles:
the packages `json` and `state`, and `chat/Rows.kt`, `logic/ChatModel.kt`,
`logic/ServerLoss.kt`, `logic/Bidi.kt`, `logic/Activity.kt`. The reducer imports `lostCause`
from `logic/ServerLoss.kt`, `chat/Rows.kt` uses `ChatModel.kt` and `Bidi.kt`, and the app
takes `sessionPhase` from `Activity.kt`. A file of the list that starts to import something
outside it breaks the app's build, and the fix is to add that file or to move the import. The alternative was a third reducer (TypeScript, Kotlin for
the IDE, Kotlin for the phone); every change of the session protocol would then be made
three times.

### 10.2 What the app adds

- **`ChatSession`** (`chat/ChatSession.kt`) is the chat with one session on one connection at
  a time. Rules it keeps:
  - It collects the events before it sends `ide.attach` and holds the ones that arrive
    before the answer is applied. Then it applies those whose `seq` is above the replay's
    last one. So an event is shown once, whichever of the two arrives first.
  - The replay of an attach is reduced on a background dispatcher, because a long session
    holds thousands of events.
  - After a lost SSH connection the controller hands it the new connection. It attaches
    with `after_seq` and continues the transcript. It rebuilds the transcript when the
    answer says `complete: false`, when the session id differs (the server continued the
    conversation as a new session), or when the bridge reports a reconnect with a gap.
  - That reattach sends `automatic: true` (`calu.ide.bridge._attach`): the bridge then does
    not resume an ended session while another one works in its directory. An attach the
    user asked for (opening the chat, "Continue", "Try again") does not send it.
  - A message is sent with `delivery` "inject" while Claude works and "queued" otherwise.
    The transcript shows it when the session reports it (`chat.queue`, then `user.input`);
    the app adds nothing of its own to the transcript.
- **`fileDiff`** (`chat/LineDiff.kt`): `edit.diff` carries the whole file before and after.
  The app trims the common head and tail and compares the middle by its longest common
  subsequence of lines, up to a million pairs; a larger middle is shown as removed and
  added. It keeps hunks with three lines of context, at most 400 lines per file and the
  diffs of 300 tool calls, and drops the contents.
- **`TranscriptRows`** builds a row again only when its item, tool call or escalation is
  another object than last time. The view model is replaced with every event, and a text
  that streams sends many events.
- **`RpcClient`** no longer drops the oldest of 64 unread notifications. 4096 may wait;
  one more closes the connection, the controller connects again, and the chat reads the
  session's state anew. A dropped session event would leave a wrong transcript that nothing
  corrects.

### 10.3 The screen

`ui/ChatScreen.kt` (top bar, transcript, status line, input), `ui/ChatRows.kt` (one entry),
`ui/DiffView.kt`, `ui/EscalationCard.kt`. `extensions/android/README.md`, "The chat", is the
user's description. Choices that are not obvious from it:

- The chat takes the whole screen, without the tab bar. Back returns to the session list
  and detaches; the session goes on.
- The list follows its end only while the user is at the end. The keyboard makes the list
  shorter, and the end stays in view then.
- While a note is written on a waiting step, the card's note field and both buttons are
  brought into view above the keyboard. Before that, the buttons were below the keyboard,
  and the emulator test that types a note and taps Deny failed for that reason.
- Enter in a field makes a new line: it never sends and never decides.
- A link in Claude's text is underlined and opens nothing: a link text can show another
  address than it leads to.
- Texts of calu's rows pass `neutraliseBidi` in `rowOf`; the card applies it to what it
  shows of an escalation.

### 10.4 Left out of the chat

Starting a session, images in a message, a message to a background subagent (`chat.send`
with `to`), retracting a queued message, the model and effort, the permission mode and the
supervision level, rewind and fork, side questions, the honesty state and marks, usage and
limits, a notification when a turn ends, opening a file. The view model holds the data for
most of them; the phone has no screen for them yet.
