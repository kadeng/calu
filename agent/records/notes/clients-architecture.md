# Clients and editor bridge: architecture and why

This note summarizes the architecture and design rationale of Calu's client layer: the `calu ide`
stdio bridge (`src/calu/ide/`), the VSCode extension and shared web chat pane (`extensions/vscode/`,
`src/calu/web/pane.py`), the Android app (`extensions/android/`), spectator mode, and the `ide.fs.*`
remote file-sync protocol.

## 1. The `calu ide` bridge and shared chat host

Editor extensions and mobile apps shouldn't talk directly to PostgreSQL or duplicate session
reconnect, password, and transcript logic. Instead, one Python process (`calu ide`) speaks
newline-delimited JSON-RPC 2.0 on stdio and handles:

- **Session attachment (`link.py`):** maintains the WebSocket to the attached session with
  automatic reconnect and replay.
- **Database access (`access.py`, `database.py`):** keeps one PostgreSQL connection open
  (`calu.db.kept`) so login latency (~1 s Argon2id/auth) isn't paid per request, and exposes a
  single-password unlock flow (`ide.unlock` / error `-32010`) so clients prompt for the Calu user
  password at most once per launch.
- **Capability modules:** `herdview.py` (`herd`), `arcview.py` (`arc`), `reviewview.py` (`git`),
  `callersview.py` (`codalu`), `question.py` (code questions), and `filesync.py` (`fs`).

```
VSCode webview ── postMessage ──► VSCode extension ──┐
                                                     ├─► ChatHost (extensions/vscode/src/host/)
Browser / Android WebView ── WS ─► calu web pane  ───┘        │ JSON-RPC over stdio
                                                              ▼
                                                          calu ide ──► session WS + PostgreSQL
```

`extensions/vscode/src/host/` (`bridgeCore.ts`, `sessions.ts`, `chatHost.ts`) has zero `vscode`
imports, so the VSCode extension and `calu web`'s browser chat pane (`extensions/vscode/pane/` ->
`npm run build:pane` -> `src/calu/web/static/pane/`) run the exact same chat UI and host logic.

## 2. VSCode extension: multi-root workspaces and remembered sessions

VSCode runs the extension in the **workspace extension host** (WSL, SSH, or container), right next
to `calu ide` and `calu serve`, while webviews render on the UI side. Pure UI logic lives in
`extensions/vscode/src/shared/` (unit-tested with Vitest without a VSCode host).

- **Multi-root workspaces:** VSCode doesn't let an extension dynamically register one sidebar view
  per workspace folder. Probing nested iframes also hit focus/CSP friction. So the single sidebar
  webview hosts a shell with a folder tab strip (`folderTabs.ts`) switching between per-folder
  `ChatHost` instances in-memory for instant switching, with blinking/pinned tabs when another
  folder has an open escalation.
- **Remembered sessions (requirement 88):** the extension persists the last attached session per
  workspace folder so reopening VSCode reconnects automatically.
- **No `sudo` in clients:** the extension assumes a running `calu serve` (or launches one on demand
  without privilege escalation) and defaults to the secondary sidebar on the right.

## 3. Spectator mode (`src/calu/spectator.py`, `src/calu/file_reads.py`)

Spectator mode lets you watch an agent's live diffs (either per-step edit diffs or `HEAD` git
diffs) and optionally its file reads as auto-advancing VSCode preview tabs, without losing your
place when an agent works faster than you can read.

```
edit.diff (origin: "edit" | "command") ──┐
file.read (after successful Read/Bash) ──┼─► SpectatorQueue (src/shared/spectator.ts)
                                         │     minSeconds (diffs, 6s) / readMinSeconds (3s)
SpectatorHolds (spectator.py) ◄──────────┴── length >= maxQueue (20) ──► spectator.hold {held:true}
  approved checked call waits (step.held)      queue drains / Off / disconnect ──► held:false
```

Key design details:

- **Transient client state:** mode (`Off` / `Edits` / `Git diffs`) always starts `Off` and never
  replays history on attach—it only queues live events.
- **Safe tab closing:** Spectator opens preview tabs with `preserveFocus: true` and only closes a
  tab it opened if it is still a preview tab and not dirty (`isDirty`). Any tab you pin, edit, or
  already had open stays untouched.
- **Backpressure without deadlock:** when waiting diffs reach `maxQueue`, the extension sends
  `spectator.hold {held: true}` and approved tool calls wait inside the hook after user pause.
  Disconnecting automatically releases the client's hold so a closed window never freezes a
  session. File reads (`file.read`, parsed heuristically in `calu.file_reads`) never count toward
  backpressure; excess queued reads simply drop the oldest entry.

## 4. Android app (`extensions/android/`)

The Android app monitors the herd, resolves escalations, chats with sessions, reviews git diffs,
and opens a terminal—all over a single SSH connection with zero exposed server ports beyond SSH.

```
phone (Android)                               server
┌──────────────────────────────────────┐ SSH  ┌─────────────────────────────────┐
│ MainActivity -> Controller (JVM)     ├─────►│ sshd -> calu ide (herd, chat,   │
│  WebScreen (calu web chat pane)      │      │         git review)             │
│    └─► LocalWebProxy (127.0.0.1 TLS  ├─────►│ ssh channel -> calu web         │
│        with app client cert)         │      │                                 │
│  ChatScreen (native fallback)        │      │ ssh shell -> login terminal     │
│  ReviewScreen / TerminalTab          │      └─────────────────────────────────┘
└──────────────────────────────────────┘
```

Load-bearing choices:

- **One SSH channel, no direct DB port:** the phone never connects to PostgreSQL directly.
  `calu ide` runs over an SSH exec channel and queries `calu.herd` on the server (`herdview.py`,
  polling open escalations every 5 s for `ide.herd.changed`).
- **Hardware-backed SSH key:** generated inside the Android Keystore as **ECDSA P-256** (chosen
  over Ed25519 so Android 12 devices are supported) and never exportable. Server host keys use
  strict TOFU verification inside the SSH handshake before any authentication attempt.
- **Passwords & steady background reconnect (D398, D406):** optional "Remember on this phone"
  encrypts the Calu password via Keystore AES-256-GCM. Otherwise the typed password stays in RAM
  across automatic background reconnects and is wiped on disconnect or host-key mismatch.
- **Web chat pane via loopback mTLS proxy (`web/LocalWebProxy.kt`, D385, D395):** tapping a
  session opens `calu web`'s chat pane inside a WebView, proxied through a phone-local HTTPS proxy
  requiring the app's own client certificate (so other apps on the phone can't hit it) forwarded
  over SSH. The native Compose chat (`ChatScreen.kt`) stays underneath as fallback when `calu web`
  isn't running.
- **Snapshot-based git diff review (`src/calu/ide/reviewview.py`, `src/calu/git_changes.py`):**
  uncommitted changes are captured into a temporary git index/object dir so reading never mutates
  the repo, diffs compare blob object IDs (so `.gitattributes` can't disguise files as binary),
  and diff comments pin exact blob OIDs so an agent's concurrent edits can't shift the commented
  line.
- **Pure-JVM testable core:** `Controller.kt` and the `sessionview` Gradle module
  (`extensions/android/sessionview/`) hold no Android dependencies so state and transcript logic run
  fast under JUnit without an emulator.

## 5. Remote editor file sync (`ide.fs.*`, `src/calu/ide/{files,filestore,filesync}.py`)

Originally built to let a remote desktop editor mirror a server workspace over `calu ide` without
an SSH filesystem mount, the server side remains cleanly implemented and tested
(`tests/unit/test_ide_fs_bridge.py`). Its design splits pure policy (`files.py`: path confinement,
size/count limits, hash cache, change log, conflict holds) from confined filesystem access
(`filestore.py`) and polling notifications (`filesync.py`, `ide.fs.changed`). Conflict detection
holds local/remote divergence rather than silently overwriting either side.
