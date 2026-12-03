# Several root folders in the VSCode extension: one chat pane per folder

Requirement 85 (the owner, 2026-12-02), PLAN D319. The owner agreed to the design on
2026-12-02, with one addition: one password prompt for all bridges (section 3).

## 1. What the owner wants

- A workspace with several root folders gets one calu session per root folder, the folder's
  primary session.
- Several sessions run in parallel, one per folder, and switching between them is instant.
  Rebuilding a chat with a long history in the webview takes up to 20 seconds, so a switch
  must never re-render: every folder keeps its own rendered chat.
- The chat that is shown follows the folder of the file in the active editor.
- Tabs at the bottom of the chat, below the text area, one per folder. A tab whose session
  needs the user blinks. A notification ("needs you", with "Show") appears for a session
  that is not in view.
- Up to eight folders get a chat ("Some people might want that many chats in parallel").

## 2. What VSCode allows (measured 2026-12-02)

A throwaway probe extension in the Cua desktop (VSCode as installed there; target engine
`^1.106.0`): two view containers in the secondary side bar, each with one webview view
that counted seconds since its script started and logged every life-cycle event.

| Question | Result |
|---|---|
| Several view containers in the secondary side bar | shown as tabs at the top of the side bar; those that do not fit go into a "···" menu |
| The tab's label | the static container title from `package.json`; a view title set at runtime does not reach the tab |
| A view's `badge` | shown on its container's tab |
| An unselected tab's webview (`retainContextWhenHidden`) | kept: back on it, the counter went on ("alive 81 s"), no new `resolveWebviewView`; the switch was instant |
| `<viewId>.focus` | reveals that view's container; works |
| A view hidden by a `when` clause | disposed (`onDidDispose`), and created anew when shown again; its state is lost (also VSCode issue #149041) |
| The built-in Explorer's selection | no API (documentation and issue #316820); only `explorer/context` commands receive the clicked items |
| `workspace.getWorkspaceFolder(uri)` | documented: the root folder that contains a URI |

Not checked: whether a container disappears when its only view is hidden by `when`. The UI
test of step 6 checks it.

VSCode reads views and containers from `package.json` at installation; an extension cannot
add one while it runs. So the panes are declared in advance and shown as needed.

## 2b. Frames inside one webview (measured 2026-12-02)

A second throwaway probe in the same desktop: one webview view whose page (the shell)
holds two frames and a row of two buttons below them.

| Question | Result |
|---|---|
| A frame built with `srcdoc` whose script and stylesheet are referenced by URL | neither loads; no policy violation is reported |
| A frame that gets the same script and stylesheet as inline text with the page's nonce (the shell fetched the text; `connect-src` allows the webview's origin) | runs |
| The frame's origin | the shell's own, so the shell and the frame reach each other's documents directly |
| A frame's script state while another frame is shown | kept: after 13 minutes and several switches its counter had run on and its text area held the typed text |
| A message from the frame to the extension host and back, relayed by the shell | works |
| `acquireVsCodeApi` inside a frame | not defined |
| VSCode's colour variables | set on the shell's document only; readable from a frame through `parent` |
| A `style` attribute set by script | refused by the policy (`style-src-attr`) |
| `ctrl+shift+p` with the focus in a frame's text area | nothing happens; with the frame passing each key event on to the shell's document, the command palette opens |

## 3. Design

Revised on 2026-12-02 (the owner: "as long as fast switching can be ensured I'll go with
your recommendation here"). The first design declared eight view containers, one per
folder. It was replaced because VSCode then shows a second row of tabs at the top with the
fixed labels "calu", "calu 2", ..., and because following the active editor would have to
move VSCode's own side bar (reopen it when closed, replace another view shown in it, and
possibly take the keyboard focus). Section 2b has the measurement the new design rests on.

    root folder 1 ── bridge 1 (calu ide, cwd folder 1) ── ChatHost 1 ──┐
    root folder 2 ── bridge 2 (calu ide, cwd folder 2) ── ChatHost 2 ──┤  view calu.chat
    ... up to 8                                                        │  (one webview)
                                                                       ▼
                      shell (webview/shell.ts): frame 1 │ frame 2 │ ... │ tab strip
                      each frame: its own copy of the chat script (webview/main.ts)

- **One view, one frame per folder.** `package.json` keeps the one view `calu.chat`. Its
  webview document is a shell. With one root folder the shell holds one frame and no strip.
  With several it holds one frame per folder, stacked, and shows one of them; the others
  stay rendered but invisible (`visibility: hidden`, so layout and scroll positions are
  kept). A switch changes which frame is visible and nothing else: no VSCode command, no
  re-render. A frame is created when its pane is first shown, which is the one-time cost of
  a long history, as after a reload today.
- **How a frame gets its code.** The shell fetches the text of the chat's script and
  stylesheet once and puts it into each frame as an inline script and style with the
  page's nonce (section 2b: a frame that references them by URL does not load them). The
  frame is same-origin with the shell, so before the script runs the shell sets the
  function `acquireVsCodeApi` in the frame, as the browser pane does (`pane/setup.ts`):
  `postMessage` goes to the extension host with the pane's number, `getState`/`setState`
  keep one state per pane inside the shell's state, and `onHostMessage` receives the
  pane's messages directly, so a frame listens to no `window` message event.
- **Theme.** VSCode sets its colour variables and classes on the shell's document only.
  The shell copies them into each frame through the CSS object model (a `style` attribute
  is refused by the content security policy), copies VSCode's default stylesheet, and
  repeats that when they change (a `MutationObserver`).
- **One thread.** The frames of one webview share one script thread. A frame that is not
  shown therefore skips rendering and catches up when shown, and the first rendering of a
  long history holds the strip for that time. With separate webviews VSCode would have
  given each its own process; that is the price of this design.
- **One pane per folder, all alike.** Each pane has its own bridge, `ChatHost` and view state
  — what `extension.ts` holds once today (`bridge`, `host`, `chat`). A pane group replaces
  these globals; a command that acts on "the session" acts on the pane of its view, or on
  the pane in front.
- **Bridges start with their folder.** A folder's bridge starts when the folder is in the
  workspace, not when its pane is first opened: otherwise a session in a pane never opened
  could not ask for the user's attention. Cost: one `calu ide` process per folder. Adding or
  removing a root folder (`onDidChangeWorkspaceFolders`) starts or stops its bridge. The
  webview of a pane is built when the pane is first shown; it then gets the host's state in
  one `reset` (as after a reload today) — the one-time cost of a long history.
- **One password prompt for all bridges** (the owner, 2026-12-02: "when multiple bridges
  start at the same time, ask for the calu password only once and pass to each"). The
  panes share one password store (the window's held password, as today) and one prompt:
  while a prompt is open, every other bridge that needs the password waits for it instead
  of opening its own, and each then unlocks with the password the user entered. A bridge
  that starts later unlocks with the held password without a prompt. A cancelled prompt
  counts for every bridge that waited for it.
- **Primary session per folder.** Each bridge runs in its folder, so it finds the folder's
  session as the single bridge does today. The last session attached per folder is kept in
  the workspace state, keyed by the folder's URI.
- **The tab strip at the bottom.** Part of the shell, below the frames and so below the
  text area, shown only with two or more root folders: one tab per folder, named after the
  folder (two folders of the same name get their parent's name added), the tab of the pane
  in view marked. A click shows that folder's frame. A pin keeps the current pane in view
  while the active editor shows files of other folders. The shell gets the list of folders,
  their attention state, the pane in view and the pin from the extension host (new message
  types of `src/shared/messages.ts`); the extension host keeps that state, so it survives
  a reload of the webview.
- **Attention.** A pane needs the user while its session has an open escalation, Claude's
  question included. Then: its tab in the strip blinks (CSS animation; with
  `prefers-reduced-motion` a steady highlight instead); the view's `badge` shows the count
  of all panes; and while the pane is not in view, a notification "calu: the session in
  `<folder>` needs you" with "Show" (the existing `announceEscalation` in
  `src/host/chatHost.ts`, per pane). Resolving it clears all three.
- **Following the active editor.** On `window.onDidChangeActiveTextEditor`,
  `workspace.getWorkspaceFolder(uri)` names the folder; the extension host tells the shell
  to show its frame unless the current pane is pinned. A file outside every root folder, or
  no editor, changes nothing. VSCode's side bar and the keyboard focus are never touched: a
  closed side bar stays closed, and the pane that belongs to the editor is in view when the
  user opens it.
- **Keys.** VSCode forwards the keys of a webview's own document to its key bindings.
  A frame passes each key event on to the shell's document for that (section 2b).
- **Panes that are locked and not in view** never prompt by themselves. When one bridge's
  unlock accepts a password, the pane group unlocks every other locked bridge with it.
- **One root folder:** one pane, no tab strip; as today.
- **More than eight root folders:** the first eight get a pane; a one-time notice says so.

## 3b. Remembered sessions

Requirement 88 (the owner): "The VSCode extension should always remember the last sessions
that were attached in each tab. On Reload it should try to reattach - if that's not
possible, it should ask whether to restart them or create new / blank sessions."

- **What a tab remembers.** `Sessions.lastAttachedId`, stored in the workspace state per
  folder (`paneGroup.ts`, `sessionKey`). It is the session to try again; `attachedId` is the
  session attached now.
- **Written** by every successful attach or start, also with the id of the session that
  resumed it (D280). **Kept** across a failed reattach, a lost link, a bridge exit or
  restart, and a window reload. **Cleared** only by the user's **Detach**.
- **When it is tried.** At every connect (`ChatHost.connectWorkspace`): after the bridge
  started, after an unlock (also the unlock of a pane that is not in view, with the shared
  password), after Retry. Order: the remembered session, then the folder's running session.
- **A failure** is recorded in `Sessions.reattachFailure` with its kind (`reattachProblem`
  in `shared/hints.ts`). Error -32010 (a password is needed) is no failure: a locked bridge
  tries again after the unlock. Error -32013 (no server answered the resume) also sets
  `noServer`, so the server help card shows.
- **The card.** If the failure stands and no session is attached, `buildHints` returns the
  hint "reattach-failed" in the place of "no-session". Its text (`reattachMessage`) names the
  session (its title if the session list or the chat's header knows it, else the first 8
  characters of its id) and the reason in one sentence; without a server a second sentence
  says to start one first. Buttons (`setupCards`): **Restart it** (message `reattach`:
  attach the remembered session again; the bridge resumes it through a running server),
  **New session** (`newSession`), **Resume a stored conversation…** (`attach`), and the list
  of running sessions. Like "no-session", the card is left out while calu connects or a
  session request waits. No dialog and no notification.
- **The tab.** A pane whose chat shows the card (`asksAboutSession`) and is not in view has
  `FolderTab.asks`: the tab blinks as for a waiting decision, its label and tooltip say that
  the session could not be attached again. The view's badge still counts only decisions.
- **The other tabs follow.** When one pane attaches a session, a server answers again. The
  panes whose remembered session failed because no server answered then try once more by
  themselves (`panesToRetry` in `shared/folderTabs.ts`, `PaneGroup.retryWaiting`). The
  owner, 2026-12-03: "Stopped sessions may resume without asking when a server runs". A
  pane whose retry fails keeps its card and is not tried again until another pane attaches.
- **The web interface's chat pane** has no workspace state: its `remember` does nothing, and
  its remembered session is the one named by the page's link (`#session=`). If that session
  cannot be attached, the same card appears; there are no tabs.

## 4. What does not change

- The Python side (`calu ide`), the protocol and the database.
- The webview's chat script (`webview/main.ts`), apart from skipping its rendering while
  its frame is not shown: each pane runs its own copy, so its module-level state needs no
  restructuring.
- The web interface's chat pane, which bundles the same webview code
  (`npm run build:pane` writes `src/calu/web/static/pane/`): it has no shell and no strip.
- `package.json`: still the one view `calu.chat`.

## 5. Files

| File | Change |
|---|---|
| `extensions/vscode/src/shared/folderTabs.ts` (built) | pure: which folders get a pane, which panes start and stop, the pane in view and the pin, whether the editor brings another pane into view, the tabs and their labels |
| `extensions/vscode/src/shared/sharedPassword.ts` (built) | pure: one prompt and one held password for all bridges |
| `extensions/vscode/src/paneGroup.ts` (built, without the display) | one bridge, `ChatHost` and view state per folder; folder changes; the pane in view, the pin, the editor |
| `extensions/vscode/src/bridge.ts` (built) | the folder is passed in |
| `extensions/vscode/src/extension.ts` (built) | the pane group instead of the globals `bridge`, `host`, `chat` |
| `extensions/vscode/src/chatView.ts` | a pane's messages go through the group's one webview, tagged with the pane; the badge counts all panes |
| `extensions/vscode/src/host/chatHost.ts` | the notification names the folder; "Show" brings the pane into view |
| `extensions/vscode/webview/shell.ts`, `media/shell.css` (new) | the shell: frames, the strip, theme copy, key forwarding, per-pane state |
| `extensions/vscode/src/shared/messages.ts` | the messages between the extension host and the shell |
| `extensions/vscode/webview/main.ts` | no rendering while its frame is not shown |
| `extensions/vscode/README.md`, `DOCUMENTATION.md` | several root folders, the tabs, the pin |
| `extensions/vscode/test/unit/` | the pure modules; the shell's pure parts |

## 6. Steps

1. The pure module `folderTabs.ts` and its tests. Built.
2. The shared password prompt, the bridge with its folder, the pane group with the one
   view showing the first pane. Built.
3. The shell with one frame per pane; the messages tagged with the pane; theme and keys.
   A single-folder workspace looks and works as before.
4. The tab strip, the attention state, the blinking, the badge, the notification.
5. Following the active editor, the pin.
6. UI test in the Cua desktop with the scripted backend (`uitest/setup-demo.sh`): one
   folder (no strip, the chat as before, theme, key bindings, copy and paste, an image
   pasted); a workspace with two and with three root folders, one scripted session each;
   one password prompt for all; a long history in one (the scenario `many`), and a timed
   switch; an escalation in a pane that is not in view (blinking tab, badge, notification,
   "Show"); a file of the other folder opened from the Explorer, with the side bar open and
   with it closed; the pin; a folder added and removed; a window reload; the web chat pane
   unchanged. Then two folders with a real Claude Code. Record as a section of
   `test-plan.md`.

Each step leaves the extension working and passes `npm run check-types`, `npm run
test:unit`, `npm run build`, and, after a change of the webview, `npm run build:pane` with
the pane test.

## 7. Open points

- How long the first rendering of a long history holds the shell (one thread, section 3).
  To be measured in step 6. Rendering a long history in parts would shorten it, and the
  wait after every reload too; that is a task of its own.
- Memory with eight panes: eight `calu ide` processes and eight frames in one webview.
  To be measured in step 6.
