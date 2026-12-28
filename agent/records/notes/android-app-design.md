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
ones: no port on the phone, and the credentials isolated in the app. (Since 2026-12-26 the web
interface, PLAN D385, uses one that asks for the app's own client certificate.)

## 2. The bridge requests (`src/calu/ide/herdview.py`)

A client without database access needs the herd, which the editors never asked the bridge
for: they attach to one session. `HerdView` adds, under the capability `herd`:

| Request | Answer |
|---|---|
| `ide.herd.waiting` | `{escalations: [{id, session_id, where, about, reason, rendered, created_at, unanswerable, questions}]}`, oldest first; `questions` holds what Claude asks, if the step is a question; `rendered` is cut at 20,000 characters |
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
  reconnects in the background, where nobody can show a fingerprint. The lock of the app
  (section 11) protects its screens, not the key.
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
deleted and asked again. Without one, the typed password stays in
the app's memory while the app restores a lost connection by itself (since 0.5.0; before, every change
of network ended the notifications with a silent question for it). It is forgotten on a disconnect,
after a failure that needs the user, and when the server shows another host key: the key is what says
that it is still the same server. If the connection cannot do without the user, one notification says so.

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

All versions are pinned, and none but termlib (section 12) was younger than three days when chosen. calu's own
dependencies follow the same rule (`exclude-newer = "3 days"` in `pyproject.toml`).

| Part | Version |
|---|---|
| Android Gradle Plugin | 9.5.3 |
| Kotlin | 2.4.21 |
| Gradle | 9.9.3; distribution and wrapper jar checked against Gradle's published SHA-256 |
| Compose BOM | 2026.12.00 |
| `org.connectbot:sshlib` | 2.2.52; 2.2.53 was two days old |
| `org.connectbot:termlib` | 0.5.1; one day old, see section 12 |
| kotlinx-serialization-json | 1.12.0 |
| kotlinx-coroutines | 1.10.2 |
| Google's command-line tools | pinned by SHA-256 |

`compileSdk` is 37.1, the least the Compose libraries accept. `targetSdk` is 36, and the
emulator runs Android 16.

The SSH library marks its classes `Connection` and `Session` as deprecated and ships nothing
in their place; the warning is suppressed in `SshBridge.kt` with that reason.

## 8. Left out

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

Since 2026-12-28 the owner wants the pane as the primary chat (requirement 159, D395). The app's own chat, which the rest
of this section describes, stays below the pane. It keeps the session attached for the review, and it is the chat where
`calu web` can't be reached:

    openChat ─┬─► ChatSession.follow ── attached ─┐
              └─► GET /pane through SSH ── 200 ───┴─► openPane: WebScreen over the chat
                                          else ─────► the app's own chat stays

    pane ── caluApp.attached(id, directory) ──► Controller.paneAttached: the chat below changes to that session
    pane ── caluApp.keep(json) ──► Drafts.pane ── caluApp.kept() ──► the next pane

| `AppState` | What is shown |
|---|---|
| `chat` | the app's own chat |
| `chat`, `web` | the chat pane, with the session's name and "Changes" in the bar |
| `chat`, `web`, `review` | the review over the pane, whose page stays |
| `web` | the web interface, opened from the settings |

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
  - The order of its requests decides which events belong to the transcript. A session
    event carries no session id, so the chat cannot tell by looking at one.

        wait for the detach of a chat that was closed on this connection
        ide.detach, answered     nothing of an earlier attachment follows this answer
        listen
        ide.attach, answered     the replay and the snapshot; the bridge sends the session's
                                 events only after this answer
        apply the answer, then what arrived meanwhile, then each new event

    The bridge replays an event or sends it live, never both (`calu.ide.link`), so every
    event that arrives is applied. A comparison with the snapshot's `last_seq` would drop
    an event the session had counted before it sent it. The controller keeps the detach of
    the chat it closed last and hands it to the next chat, so that the new chat's requests
    follow it. `SshBridge` writes the lines with one writer in the order of the calls; on a
    pool of threads a later request could be written first.
  - An answer can be at hand before the chat's listener had its turn with an event that
    was sent before it (`RpcClient.request` does not wait if the answer is there when its
    write returns). Where the chat drops what an attachment sent, between the two attaches
    of a rebuild, it lets the listener run first (`yield`).
  - A chat that is closed while it attaches sends `ide.start.cancel` before its detach. The
    bridge may be waiting for the calu server to start or continue the session, for
    minutes; it answers no detach before that, and the server would start a session nobody
    opens.
  - The replay of an attach and the diff of an edit are computed on a background
    dispatcher. The events are still taken one after another.
  - After a lost SSH connection the controller hands it the new connection
    (`ChatSession.reconnected`). The chat attaches again only if its session is among the
    running ones the app just read and had not ended in the chat. Otherwise it shows the
    session as ended and attaches nothing: `ide.attach` of a session that no longer runs
    makes the server continue it, and only the user asks for that ("Continue").
  - A reattach continues the transcript with `after_seq`. It rebuilds the transcript when
    the answer says `complete: false` (it then detaches and attaches anew from the start),
    when the session id differs (the server continued the conversation as a new session),
    or when the bridge lost its own connection to the session and reports the reconnect
    with a gap. The `ide.link attached` after the chat's own attach also says `complete:
    false` for every session older than its event buffer; that one is no reason to attach
    again.
  - A reattach by the app sends `automatic: true` (`calu.ide.bridge._attach`): the bridge
    then does not resume an ended session while another one works in its directory. An
    attach the user asked for (opening the chat, "Continue", "Try again") does not send it.
  - A closed chat publishes and reports nothing more, so the failure of a request that was
    on its way does not show up on another screen.
  - A card whose decision is on its way takes no second one.
  - A message is sent with `delivery` "inject" while Claude works and "queued" otherwise.
    The transcript shows it when the session reports it (`chat.queue`, then `user.input`);
    the app adds nothing of its own to the transcript.
- **`fileDiff`** (`chat/LineDiff.kt`): `edit.diff` carries the whole file before and after.
  The app trims the common head and tail and searches the middle for the fewest removed and
  added lines (Myers' algorithm), up to 1000 of them; a larger change is shown as removed
  and added in one piece. The cost grows with the number of changed lines and not with the
  size of the file, so two small edits far apart in a large file are two small hunks. The
  first version compared by a table of all pairs of lines and gave up beyond a million
  pairs, which a file of 1100 lines with an edit at each end exceeded. The app keeps hunks
  with three lines of context, at most 400 lines per file and the diffs of 300 tool calls,
  and drops the contents. A carriage return at a line's end is left out if every line has
  one, and shown as `␍` otherwise.
- **`TranscriptRows`** builds a row again only when its item, tool call or escalation is
  another object than last time. The view model is replaced with every event, and a text
  that streams sends many events. The rows are kept per transcript, so a look into a
  subagent does not cost the main transcript's rows.
- **`RpcClient`** no longer drops the oldest of 64 unread notifications. 4096 may wait;
  one more closes the connection, the controller connects again, and the chat reads the
  session's state anew. A dropped session event would leave a wrong transcript that nothing
  corrects. After the close no further line is handed on: an event behind the refused one
  would hide the hole.
- **The watch of the waiting steps** hands its reports to a second coroutine and keeps only
  the newest. Each report is answered with two requests to the server; while the collector
  waited for them, the session's events piled up behind it in the same buffer.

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
- A link in Claude's text is underlined and opens nothing. Its address follows in
  parentheses: a link text can show another address than it leads to, and a link that
  cannot be opened would otherwise hide where it points.
- Text is shown as written unless its form is certain. Lines that start with `|` are a
  table only with the line of dashes as their second line, with as many cells as the
  first. A line of backticks with more backticks behind it is code inside a line and opens
  no code block. Both rules were looser at first and could drop or swallow text.
- Texts of calu's rows pass `neutraliseBidi` in `rowOf`; the app applies it to what it
  shows beside them: the escalation's card, a diff's lines and path, the honesty lines of a
  tool call, a subagent's title.
- The card shows calu's rendering of the step and, behind a line that opens, the tool's
  input as Claude sent it (`literalToolInput`): the user sees what they approve without
  relying on the rendering.
- While the card of a waiting step is on screen, the list does not move by itself. A new
  entry would move another step's Allow under the finger. The button that returns to the
  end shows that more arrived.
- A list that follows goes to the next waiting step, counted from what is on screen, and to
  the end if none waits there. So a chat that opens with steps waiting shows the oldest of
  them, and after a decision the list goes to the next step and not past it. A step the
  user scrolled past is not gone back to.
- The list stops following when a scroll leaves it elsewhere than its end and elsewhere
  than its own last scroll put it. Its own scrolls to a waiting step end before the end of
  the list and must not count as the user leaving.
- While a step waits, the input offers no stop button: it would sit below the card's Allow,
  and the turn ends by denying the step.
- A step that waits in a subagent has its card in that subagent's transcript. The line of
  the call that started the subagent says that one waits, and so does the status line.
- Each transcript keeps its place in its list (`rememberSaveableStateHolder`), so back from
  a subagent returns to where the main transcript was.

### 10.4 Left out of the chat

Images in a message, a message to a background subagent (`chat.send` with `to`), retracting
a queued message, the model and effort, the permission mode and the supervision level,
rewind and fork, side questions, the honesty state and marks, usage and limits, a
notification when a turn ends, opening a file. The view model holds the data for most of
them; the phone has no screen for them yet.

### 10.5 A new session from the phone

The owner asked for the chat experience of the Claude app; a chat that cannot begin a
conversation is half of it, so Claude added the start.

    Sessions ── New session ──► dialog: directory, first message (optional)
                                  │
    ChatSession(start = NewSession) ── ide.start {kind: "new", directory, prompt} ──► calu serve
                                  │                                                   starts it
                                  └── the answer is that of ide.attach: the chat goes on as with
                                      any session

| Rule | Why |
|---|---|
| `ide.start` takes `directory`: an absolute path, or one that begins with `~/` (the home of the bridge's user), without a `..` part | The app's bridge runs in the SSH user's home and has no project workspace. Other clients leave the member out and get the workspace as before. `~name` would be another user's home, and a `..` part could name a directory of another server's than the one whose directory the path begins with |
| The bridge announces `start.directory`; the app shows "New session" only then | An older bridge ignores the member and would start the session in the home directory |
| `ide.initialize` returns `hostname`; the dialog offers the directories of the listed sessions of that host | The list names the sessions of every host that uses the database; a directory of another host may not exist here |
| A tap on a listed session opens the chat only if it runs on that host and its process is not gone; otherwise its recorded turns | `ide.attach` reaches only the bridge's own host. Before this rule every running session opened the chat, and one of another host could no longer show its history |
| The dialog warns when a listed session runs in the chosen directory | `serve.one_session_per_directory` (the default) ends that session when the new one starts |
| The start is sent once. After a lost connection the chat does not send it again by itself and says that the session may run already | The first request may have started the session although its answer was lost |

The server decides whether the directory is one it serves and whether it exists
(`calu.serve`, D243); its refusal is shown in the chat with "Try again". The phone has no
file browser of the server.

What `directory` widens: an SSH key that is bound to `calu ide --cwd <project>` in
`authorized_keys` could start sessions in that project only; it can now start one in any
directory the user's calu server serves, and with the default setting that ends the session
running there. Such a key could already attach every session of the host and decide every
waiting step of the database, so the bridge was no boundary between a user's projects
before either. A boundary of that kind would be a setting of the bridge, and none exists.

## 11. The lock of the app (0.5.0, 2026-12-27)

The owner asked for an unlock step with what the phone has configured, to be asked for on each
switch, on the first start or never. The user's description is in the README. The parts:

    MainActivity ── shown / hidden / picking ──► AppLock ── LockState ──► MainActivity.follow
                 ── ask ──► UnlockPrompt (Android's BiometricPrompt)       │ the screens or the lock screen
                 ◄── passed ──                                             ▼
                                                              controller.setVisible(not locked)

| Rule | Why |
|---|---|
| `AppLock` decides without an Android type; the prompt is an interface | JVM tests for the rules, and tests of the activity without a person at a prompt |
| The app's screens stay composed below the lock screen, in a view of their own that is `INVISIBLE` | Taken out, the web view would lose its page and what was typed there. An invisible view is not drawn, gets no input and no focus, and a screen reader does not know it |
| That view has a lifecycle of its own, which is at most "created" while the app is locked | As in the background, the screens then follow no state (no new dialog opens over the lock) and their handlers of "back" are off |
| The other windows of the process are hidden with it (`WindowInspector`) | A dialog is a window of its own and would stand above the lock screen |
| An activity builds the app's screens only after the first unlock | Android can end the activity and make it anew while the app is locked. A dialog that was open would then open its window above the lock screen |
| A tap on "Unlock" takes the place of a check that is open; coming back to the app does not | Android could drop a check without an answer, and "Unlock" would wait for good. On some phones the PIN is entered on a screen that hides the app |
| `onStop` counts as leaving, not `onPause` | Android's own prompt, the permission question and a split screen only pause the activity |
| `startActivityForResult` tells of a picker; coming back from it within two minutes does not lock | Everything the app opens for an answer passes there. The limit is for a picker that somebody left |
| `AppLock.shown` is called in `onStart`, before the screens are drawn, and again in `onResume` | Beside another app the activity can be visible without `onResume`. The second call is for a question of Android's that only paused it. Neither case was seen in the emulator |
| While locked the controller counts as not visible | A step that arrives is announced, as nobody sees the list |
| Notifications of steps are `VISIBILITY_SECRET`, not `PRIVATE` | A phone that shows sensitive notifications on its lock screen shows the private ones in full. A step that arrives there gets a second notification with the number only; it is not there otherwise, because Android 16 would put both into one group, and a tap on a group opens no step |
| No picture among the recent apps: `setRecentsScreenshotEnabled(false)`; on Android 12, `FLAG_SECURE` from `onPause` to `onResume` | `FLAG_SECURE` for good would forbid screenshots. The way for Android 12 was never tried: the toolchain has Android 16 only |

## 12. The terminal (2026-12-27)

The owner: "Please add an SSH Terminal tab to the Android app." The user's description is
`extensions/android/README.md`, "The terminal".

**The version of termlib.** 0.5.1 was one day old when it was chosen, by the owner's decision of 2026-12-27
and against the rule of three days. Older versions lack the fixes for reads and writes outside of libvterm's
memory (termlib commit 395d9dc1, 26 December 2026), which output of the server can reach. ConnectBot itself uses
0.5.1. "Untested build" in its release notes is a fixed text of the script that makes every release.

What it brought with it is older than three days: the Compose BOM 2026.12.00, `androidx.core` 1.20.0 and the
Kotlin standard library 2.5.0. The app's Kotlin compiler (2.4.21), `compileSdk` (37.1, the least the
library accepts) and the Android Gradle Plugin did not change.

`terminal/Termlib.kt` is the only file that uses the library.

### 12.1 The parts

    TerminalTab ── press, type, paste ──► TerminalSession ── opens, writes, resizes ──► Shell (SshShell)
         │                                 │   ▲                                          │
         └─ draws ─► TerminalDisplay ◄─ output ┼───────────── read ◄──────────────────────┘
                     (TermlibDisplay)          │
                          └─ what a key sends, the size

`TerminalSession` belongs to the controller, so the shell outlives the screen and a new activity. It
is plain Kotlin and has JVM tests with a scripted `Shell` and `TerminalDisplay`. `TerminalDisplay` holds the
screen and the scrollback; drawing it is a function of its own (`Content`), so that no other file sees the
library.

### 12.2 Choices that are not obvious

- **The shell is opened when the display is drawn for the first time**, because only then its size is known.
  A login shell that starts in another size draws its first prompt for the wrong width.
- **The tab takes the final place of the soft keyboard** (`imeAnimationTarget`) and not each step on its way.
  Each step would be a new size, and the program would draw its screen again for each.
- **A restricted key** is recognised in two ways. With `restrict` the server refuses the terminal and the
  channel stays open. With `command` alone the server opens a terminal with `calu ide` in it. The bridge
  says nothing until it gets a line, so the app sees it after the first line typed: the output then
  begins with the echo of the line, messages of calu and an answer in JSON-RPC, and nothing came before the
  first key. A login shell writes its prompt first; a shell that prints a JSON-RPC log is not mistaken.
- **A paste** goes through the library, in the order of the typed keys. The library says nowhere
  whether the program asked for bracketed paste, so `PasteMode` reads that from the output for the question
  before several lines.
- **The library's memory is freed when the shell's display was given up and no screen draws it any more**, because
  a freed one throws. In the background or behind the lock the screen lets go of it only when the app comes back.
- **Disconnect** gives up the last screen, unlike a lost connection: the next server may be another one.
- **When the app is left, the terminal gives up the focus and its soft keyboard** and takes neither back before a
  tap, also after an unlock. The tab learns of the lock as of the background: the lifecycle of the app's screens
  goes down to "created" (section 11).
- **There is never a picture of the tab among the recent apps**, whatever the lock is set to
  (`MainActivity.follow`): Android stores that picture.
- The library asks the soft keyboard for no suggestions and no learning. It names `appcompat` and `material`
  as dependencies and uses neither, so the build leaves them out.

### 12.3 What the server's side can ask of the phone

Nothing. The library passes on a write to the clipboard (OSC 52), a bell and a progress report; the app takes
none of them. The library itself answers no question for the clipboard or the title. Images are off, and a tap
on a link does nothing.

### 12.4 Known limits

- The lines in the scrollback keep the colours of the theme they were written in.
- The two selection handles are white, on a light background hard to see.
- A swipe scrolls the scrollback only. A full-screen program gets no mouse or arrow keys from it.
- The app cannot send a locale: the SSH library has no request for environment variables. The server's own
  setting for logins counts.
- The row's keys do not scroll a screen back to its end; a key of the keyboard does.
