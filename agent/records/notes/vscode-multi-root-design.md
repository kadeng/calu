# Several root folders in the VSCode extension: one chat pane per folder

Requirement 85 (the owner, 2026-12-02), PLAN D319. A design, not built yet.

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

## 3. Design

    root folder 1 ── bridge 1 (calu ide, cwd folder 1) ── ChatHost 1 ── view calu.chat  (container calu)
    root folder 2 ── bridge 2 (calu ide, cwd folder 2) ── ChatHost 2 ── view calu.chat2 (container calu2)
    ...                                                                   ... up to calu.chat8

- **Eight panes declared.** `package.json` declares eight view containers in the secondary
  side bar, `calu` (the existing one, title "calu") and `calu2` ... `calu8` (titles "calu 2"
  ... "calu 8"), each with one webview view, `calu.chat` ... `calu.chat8`. Pane n belongs to
  the n-th root folder with a `file:` URI. The views of panes 2 to 8 have the `when` clause
  `calu.folderCount >= n`; the extension sets the context key `calu.folderCount`. A pane
  whose folder exists is never hidden by `when` (section 2: that would dispose its chat);
  only unused panes are.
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
- **Primary session per folder.** Each bridge runs in its folder, so it finds the folder's
  session as the single bridge does today. The last session attached per folder is kept in
  the workspace state, keyed by the folder's URI.
- **The tab strip at the bottom.** Below the text area of every pane, shown only with two or
  more root folders: one tab per folder, named after the folder, the pane's own tab marked.
  A click reveals that folder's pane (`<viewId>.focus`). A pin keeps the current pane in front
  while the active editor shows files of other folders. Each pane's webview gets the list of
  folders and their attention state from the extension host (a new message type of
  `src/shared/messages.ts`).
- **Attention.** A pane needs the user while its session has an open escalation, Claude's
  question included. Then: its tab in the strip blinks (CSS animation in `media/chat.css`;
  with `prefers-reduced-motion` a steady highlight instead); its view's `badge` shows the
  count, so VSCode's tab at the top shows it too; and while the pane is not in view, a
  notification "calu: the session in `<folder>` needs you" with "Show" (the existing
  `announceEscalation` in `src/host/chatHost.ts`, per pane). Resolving it clears all three.
- **Following the active editor.** On `window.onDidChangeActiveTextEditor`,
  `workspace.getWorkspaceFolder(uri)` names the folder; its pane comes to the front unless
  the current pane is pinned. A file outside every root folder, or no editor, keeps the pane
  in front. To be checked in the build: whether `<viewId>.focus` takes the keyboard focus
  from the editor; if it does, use `WebviewView.show(true)` (keeps the focus) for a pane
  that was resolved, and give the focus back to the editor otherwise.
- **One root folder:** one pane, no tab strip; as today.
- **More than eight root folders:** the first eight get a pane; a one-time notice says so.

## 4. What does not change

- The Python side (`calu ide`), the protocol and the database.
- The webview's chat script (`webview/main.ts`) apart from the tab strip: each pane runs its
  own copy, so its module-level state needs no restructuring.
- The web interface's chat pane, which bundles the same webview code
  (`npm run build:pane` writes `src/calu/web/static/pane/`): it shows no tab strip, because
  it is given no folder list.

## 5. Files

| File | Change |
|---|---|
| `extensions/vscode/package.json` | containers `calu2`..`calu8`, views `calu.chat2`..`calu.chat8` with `when`, menus of the views for every pane (`view =~ /^calu\.chat\d?$/`) |
| `extensions/vscode/src/extension.ts` | the pane group instead of the globals `bridge`, `host`, `chat`; folder changes; the active editor |
| `extensions/vscode/src/bridge.ts` | `bridgeWorkspaceFolder()` replaced by a folder passed in |
| `extensions/vscode/src/chatView.ts` | one provider per pane; the folder list and attention state to the webview; badge |
| `extensions/vscode/src/host/chatHost.ts` | attention per pane, notification with "Show" for the pane |
| a new pure module, e.g. `src/shared/folderTabs.ts` | which folder belongs to which pane, which pane follows the editor, the attention state: no `vscode` import, unit-tested |
| `extensions/vscode/src/shared/messages.ts`, `webview/main.ts`, `media/chat.css` | the tab strip, its click, the blinking |
| `extensions/vscode/README.md`, `DOCUMENTATION.md` | several root folders |
| `extensions/vscode/test/unit/` | the pure module, the messages, the pane group with a fake bridge |

## 6. Steps

1. The pure module `folderTabs.ts` and its tests.
2. The pane group in the extension host, with one pane, and nothing visible changed
   (the existing unit tests pass; a single-folder workspace works as before).
3. Eight panes in `package.json`, the context key, folders added and removed.
4. The tab strip, the attention state, the blinking, the badge, the notification.
5. Following the active editor, the pin.
6. UI test in the Cua desktop with the scripted backend (`uitest/setup-demo.sh`): a
   workspace with two and with three root folders, one scripted session each; a long
   history in one (the scenario `many`), and a timed switch; an escalation in a pane that is
   not in view (blinking tab, badge, notification, "Show"); a file of the other folder opened
   from the Explorer; the pin; a folder added and removed; one folder (no strip); the web
   chat pane unchanged. Record as a section of `test-plan.md`.

Each step leaves the extension working and passes `npm run check-types`, `npm run
test:unit`, `npm run build`, and, after a change of the webview, `npm run build:pane` with
the pane test.

## 7. Open points

- Whether a container with its only view hidden by `when` disappears from the top tabs
  (step 6 checks; if not, unused panes show an empty tab "calu n", and the next fallback is
  a placeholder text in it).
- Whether `<viewId>.focus` steals the keyboard focus (section 3).
- Memory with eight panes: eight `calu ide` processes and up to eight retained webviews.
  To be measured in step 6.
