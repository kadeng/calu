# calu for Android

A phone app for calu's sessions. It lists the tool calls of every session that need a person's
decision and lets you allow or deny them, and it notifies you when a new step waits. It also
opens a session as a chat: you read what Claude does, see the diff of every edit, decide the
steps that wait there, write to Claude and stop a turn. A terminal gives you a shell on the server.
For everything else the app shows the server's web interface. It reaches calu through SSH with a key
of its own.

State: version 0.7.0, built and tested in an emulator with the screen of a Samsung Galaxy A36
(1080x2340, Android 16). It has not run on a real phone yet; "What is not tested" at the end
says what that leaves open. It runs on Android 12 and later.

## How calu is reached

    app ── SSH, the app's own key ──> sshd on the server
                                        ├─ calu ide          (started by the app, one per connection)
                                        │    └─ PostgreSQL   (calu's login, on the server)
                                        └─ a login shell     (once you open the Terminal tab)

The app starts `calu ide` on the server and speaks its protocol (JSON-RPC, one JSON object per
line) on the streams of that SSH channel. Two groups of requests are used:

- `ide.herd.*` (`src/calu/ide/herdview.py`) for the lists: the waiting steps, a decision, the
  sessions, the recorded turns of one, and a watch that reports changes every 5 seconds.
- `ide.attach`, `ide.start` and `session.call` for the chat. They are the requests the editor
  plugins use. The bridge attaches to one session and passes on its events
  (`session.event`), and the app sends the session's own requests through it: `chat.send`,
  `interrupt`, `escalation.decide`, `session.history`. `ide.start` asks the calu server for
  a new session in a directory the app names.

- **Neither opens a port**, on the phone or on the server, so no other app on the phone can
  reach the database or calu this way. The web interface needs one on the phone; "The web interface"
  below says what protects it.
- **The database login never leaves the server.** `calu ide` uses the login of the SSH user
  there. The app holds no database password and no database address.
- The server needs a calu that has the `herd` requests (this branch or later) and a `calu
  setup` done for the SSH user. An older calu is refused with a message that says so.
- **New session** needs a calu whose bridge takes the directory of a new session (it
  announces the capability `start.directory`). With an older calu the app shows no such
  button; everything else works.

## What the app keeps, and where

| What | Where | Leaves the phone |
|---|---|---|
| The SSH private key (ECDSA P-256) | Android Keystore, generated there, not exportable | never; signing happens in the Keystore |
| The SSH public key | shown in the app, "Copy" puts the `authorized_keys` line on the clipboard | by your hand only; the app uploads nothing |
| The key and certificate of the web interface's connection inside the phone | Android Keystore, generated there, not exportable | never |
| The server, port, user, calu command, port of the web interface | the app's private settings | no |
| The fingerprints of the host keys you accepted | the app's private settings | no |
| The calu user password, only if you tick "Remember on this phone" | the app's private settings, encrypted with an AES-256-GCM key of the Android Keystore | sent to `calu ide` over the SSH channel when it asks |

Android backups and device transfers are switched off for the app (`allowBackup="false"`,
`data_extraction_rules.xml`), and Keystore keys cannot be backed up at all. Uninstalling the
app deletes the key.

"New key" deletes the key and creates another one. Nothing changes on any server: remove the
old line from `authorized_keys` there and add the new one.

What you type into the terminal and what it shows is in the app's memory only. It is not stored and not
logged. The picture of the app that Android 13 and later store for the list of recent apps is empty while the
Terminal tab is open, whatever the lock of the app is set to.

The key needs no screen unlock per use, so that the app can reconnect in the background. What
protects the app itself is its lock.

### The lock of the app

Whoever can use the app can decide steps, write to Claude in every session of the server and change
the checkers. So the app asks for what unlocks the phone (fingerprint, face, PIN, pattern or password)
before it shows anything. Android asks and checks; the app sees and stores nothing of it.

**Settings > Unlock the app** says when:

| Choice | Meaning |
|---|---|
| Every time it is opened (the default) | also when you come back from another app or from the lock screen of the phone |
| Once after it starts | until Android ends the app's process; it runs in the background, so this can be days |
| Never | whoever holds the unlocked phone can use the app |

A choice that asks less often needs the check first. Turning the phone, dark mode, a split screen,
and a question or file picker that the app opened itself do not lock it, the picker for up to two minutes. A
link that opens in the browser does.

While the app is locked, it keeps its connection and its notifications. What was open is there again
afterwards, also a page with typed text. A tap on a notification leads to the lock and then to
the step. Unless the choice is "Never", the lock screen of the phone shows no command and no project,
only how many new steps wait, and the picture of the app among the recent apps is empty.

It protects from somebody who has your unlocked phone in the hand. It does not protect:

- on a phone without a screen lock: Android has nothing to ask for, and the app opens. The setting says so;
- what the notifications show while the phone is unlocked: the project and the command;
- on a rooted phone, or from somebody who can read the app's data in another way. The SSH key and the
  remembered password are not tied to the check, because the app connects in the background.

**The terminal is a full shell on the server as your user.** Whoever gets into the app can read and change
everything that user can, and calu's checkers and rules see nothing of it. The lock is what stands before
it on an unlocked phone: while the app is locked, the shell goes on, but nothing of it is shown and no key
and no paste reaches it. With "Never", or on a phone without a screen lock, whoever holds the unlocked phone
has the shell. "First use" below shows how to restrict the SSH key to calu; then the app has no terminal.

## Building and installing

The app is not in a store. You download a debug build from GitHub or build the APK yourself, and
install it in one of two ways: with `adb` from a computer (fewer protections to lower), or as a
download in Chrome.

None of the steps on a phone below has been tried on a phone yet. The menu names are those of
Samsung's One UI and of Google's documentation as of December 2026, and can differ on other
phones and versions.

### Downloading the APK

GitHub builds the app from every change of it on `main` and puts it on the pre-release
`android-app-latest` (`.github/workflows/android-app.yml`). The draft release of a version tag has
it too. The address is always the same:

    https://github.com/kadeng/calu/releases/download/android-app-latest/calu-debug.apk

It is a debug build, like the one you build yourself; what that means is said below. The two are
signed with different keys, so changing from one to the other needs an uninstall first.

#### The signing key of the builds on GitHub

The workflow signs with the debug keystore in the repository's secret `ANDROID_DEBUG_KEYSTORE`.
Without the secret each build gets a new key, and a new build installs only after the old app is
uninstalled. To set it, once (for a fork too), make a keystore, store it and delete the file. A
secret cannot be read back. If it is ever lost, make a new one; the app then has to be
uninstalled once more.

    keytool -genkeypair -keystore calu-debug.keystore -storepass android -keypass android \
        -alias androiddebugkey -dname "CN=Android Debug,O=Android,C=US" \
        -keyalg RSA -keysize 2048 -validity 10950
    base64 -w0 calu-debug.keystore | gh secret set ANDROID_DEBUG_KEYSTORE
    rm calu-debug.keystore

The alias and the password `android` are what the Android tools expect of a debug key. So the
file itself is the secret: whoever has it can sign an APK that Android accepts as an update of
the app.

### Building the APK

Nothing but Docker is needed on the development machine:

    extensions/android/scripts/dev.sh up                    # once: the toolchain image, about 10 minutes
    extensions/android/scripts/dev.sh gradle assembleDebug

The APK is `extensions/android/app/build/outputs/apk/debug/app-debug.apk` in the checkout
(about 45 MB). It is a debug build, signed with the debug key that the toolchain made in the
Docker volume `calu-android-home`. There is no release build with a key of its own yet.

Two things follow from the debug build:

- **Updates need the same signing key.** Android installs a new APK over the old one only if
  both are signed with the same key. `dev.sh down` keeps the volume, and with it the key. After
  `docker volume rm calu-android-home`, a new build installs only after the old app is
  uninstalled. Uninstalling deletes the app's SSH key and settings, so you then add the new
  public key on the server again.
- **A debug build lets `adb` read the app's private files** (`adb shell run-as`): the server,
  the accepted host keys, and the remembered password in its encrypted form. The SSH private
  key and the key that encrypts the password stay in the Keystore and cannot be read. Turn USB
  and wireless debugging off when you do not need them.

### Installing with adb

An `adb` install needs fewer protections lowered. It also skips the "advanced flow" for apps of
unverified developers (step 5 of the Chrome install), as far as is reported.

1. **Developer options.** Settings > About phone > Software information, tap **Build
   number** seven times, then enter the PIN. (On other phones: About phone > Build number.)
2. **Samsung's Auto Blocker** blocks commands over a USB cable as well as installs from
   unknown sources. Turn it off for the install: Settings > Security and privacy > Auto
   Blocker, switch off.
3. **Connect adb**, by cable or by Wi-Fi:
   - *Cable:* Settings > Developer options > **USB debugging** on. Connect the phone, and allow
     the computer when the phone asks ("Allow USB debugging?"). `adb devices` lists it.
   - *Wi-Fi* (Android 11 or newer, phone and computer in the same network): Settings >
     Developer options > **Wireless debugging** on > **Pair device with pairing code**. While
     the code is on screen, run `adb pair <IP>:<port>` with the address shown there and type
     the code. Then `adb connect <IP>:<port>` with the address that the Wireless debugging page
     itself shows (another port).
4. **Install** (`-r` replaces an installed app and keeps its data, the SSH key included):

       adb install -r extensions/android/app/build/outputs/apk/debug/app-debug.apk

   On the development machine `adb` comes with Google's SDK Platform-Tools, or as a package of
   your distribution (`adb`). The toolchain container has an `adb` too. It has no USB access,
   so it reaches a phone only by Wi-Fi. The `-s` picks the phone when the emulator runs too:

       extensions/android/scripts/dev.sh adb pair <IP>:<pairing port>
       extensions/android/scripts/dev.sh adb connect <IP>:<port>
       extensions/android/scripts/dev.sh adb -s <IP>:<port> install -r app/build/outputs/apk/debug/app-debug.apk
5. **Put the protections back:** USB debugging and Wireless debugging off. In Developer
   options, "Revoke USB debugging authorisations", then the switch at the top of Developer
   options off. Then Auto Blocker on again.

### Installing from a download in Chrome

Open the address above in Chrome on the phone, or put an APK you built where the phone can fetch
it, e.g. a file share of your own. Then:

1. **Chrome warns** that this type of file can harm the device. Choose **Download anyway**,
   then open the file from Chrome's message or its Downloads.
2. **Samsung's Auto Blocker**, if it is on, refuses apps from outside the Galaxy Store and
   Google Play. Turn it off for the install: Settings > Security and privacy > Auto Blocker,
   switch off.
3. **Allow Chrome to install apps.** Android asks the first time: tap **Settings** and switch
   on **Allow from this source**, then go back. The same switch is in Settings > Apps > Chrome
   > Install unknown apps.
4. **Play Protect** may say that it does not know the app or the developer, or offer to scan
   it. Choose **Install anyway**, under "More details" where it is folded away. Play Protect
   itself can stay on.
5. **Apps of unverified developers.** A certified phone installs an app that no registered
   developer stands for only after a one-time "advanced flow" (Google's developer
   verification). A self-built app is such an app. This applies to certified phones with
   Android 8 or newer: since 30 September 2026 in Brazil, Indonesia, Singapore and Thailand,
   and from 2027 everywhere. The flow, as Google describes it:
   1. Developer options on (as in step 1 of the adb install), and there **Allow apps from
      unverified developers**.
   2. A check that nobody is coaching you through it, a restart, and the PIN or fingerprint.
   3. A wait of one day. Then come back to the same page and confirm with the fingerprint, face
      or PIN.
   4. From then on such an app installs after **Install anyway**, allowed for 7 days or for good,
      as you choose.

   An `adb` install avoids the flow (reported for Google by 9to5Google; Google's own pages do
   not mention `adb`). A developer who registers the app with a free "limited distribution"
   account can let up to 50 devices install it without the flow; this app has no such
   registration.
6. **Put the protections back:** Settings > Apps > Chrome > Install unknown apps, switch off.
   Auto Blocker on again. If you turned on "Allow apps from unverified developers" and want no
   more such apps, switch it off. Developer options can be switched off again too.

The installed app keeps working with all protections back on. An update installs the same way
and needs them lowered again.

Sources: Samsung, [Auto
Blocker](https://www.samsung.com/uk/support/mobile-devices/protect-your-galaxy-device-with-the-new-auto-blocker-feature/);
Google, [Run apps on a hardware device](https://developer.android.com/studio/run/device),
[developer verification](https://developer.android.com/developer-verification) and [the advanced
flow](https://android-developers.googleblog.com/2026/03/android-developer-verification.html);
9to5Google, [the rollout of the advanced
flow](https://9to5google.com/2026/08/18/google-gradually-rolling-out-androids-advanced-sideloading-ahead-of-developer-verification/).

## First use

1. Install the app (see "Building and installing"). It shows its public key. Tap **Copy**.
2. On the server, as the user who runs calu, append the line to `~/.ssh/authorized_keys`.
   As it is, the line gives the phone a full shell as this user, which the Terminal tab uses.
   If you don't need the terminal, let the key start nothing but the bridge (tested; write the
   path that `command -v calu` prints):

       restrict,command="/home/you/.local/bin/calu ide" ecdsa-sha2-nistp256 AAAA... calu-android

   The app's web interface needs one more right, a connection to the port of `calu web` on the
   server (tested):

       restrict,port-forwarding,permitopen="127.0.0.1:8800",command="/home/you/.local/bin/calu ide" ecdsa-sha2-nistp256 AAAA... calu-android

3. In the app enter the server, the user and the port, then **Connect**.
4. The app shows the fingerprint of the server's host key. Compare it with
   `ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub` on the server (or the `ecdsa` or `rsa`
   file; the app shows the key the server chose) and tap **Trust**. A later connection to a
   server that shows another key stops with a warning that names both.
5. If calu's logins on the server have a user password, the app asks for it when you connect, or
   never again after "Remember on this phone". It holds the password in memory until you disconnect,
   so that it can restore a lost connection by itself. It also forgets it when a connection fails in
   a way that needs you, and when the server shows another host key.

"calu command on the server" is `calu` by default. The app runs it in a login shell and adds
`~/.local/bin` to the path. Write a full path if calu is somewhere else.

## The screens

- **Waiting**: the steps that wait, oldest first, of every session of the server's database.
  A tap opens one: why calu asks, the step as calu recorded it, a note for Claude, **Deny**
  and **Allow**. A question of Claude shows its options, a field for another answer, and
  **Answer**; that needs a calu that says which steps are questions, and an older one shows
  a question like any other step. A step whose session is gone can only be dismissed. If a step
  is decided elsewhere while you have it open, the view says so and keeps your note until you
  leave it. The list follows the server by itself.
- **Sessions**: the running sessions with their coding agents, on request also the ones that ended last. A tap on a
  session that runs on the server you are connected to opens the chat with it. A tap on an
  ended one shows the recorded turns of its conversation, the newest 50, on request up to
  200, and **Continue**. The list also names the sessions of other hosts that use the same
  database; such a session shows its recorded turns and nothing more, because this server
  cannot attach it.
- **New session**, above the list: asks for the directory on the server where the agent works
  and for a first message, which may stay empty. The directory is a whole path
  (`/home/you/project`) or one in your home there (`~/project`). The directories of the
  server's listed sessions are offered. The directory has to exist, and the calu server has
  to serve it. If calu's settings allow more than one coding agent or model there, the dialog
  shows them, with the default chosen; "Which harnesses and models there are to choose from" in
  `DOCUMENTATION.md` says how to add some. By
  default a calu server ends the session that runs in a directory when a new one starts
  there; the dialog says so when you choose such a directory. The session opens as a chat.
- **Terminal**: a shell on the server, see "The terminal".
- **Settings**: mute the notifications (1 hour, 8 hours, or until you unmute), disconnect,
  forget the remembered password, the lock of the app, the key, and **Open** and **Checker instructions** for the web interface.

Text you typed and did not send, a chat message or the note or answer of a step, is there again
when you open the chat or the step again. It is kept in the app's memory only, until it is sent, the
step is decided, or you disconnect.

## The web interface

**Settings > Web interface > Open** shows all pages of `calu web` on the server: the settings and
rules, the checkers' instructions, the full history, ARC, the live view and the chat pane. It is
there for what the app's own screens don't have. `calu serve` runs it by default; if yours uses
another port (`--web-port`), enter it on the connection screen. The chat with a session is a page of
it, too ("The chat"). **Checker instructions**, beside **Open**, leads to the instructions of the command checker; the row above them
has the other checkers.

The app signs in with the calu user password you gave it for the connection, so you don't type it
twice, and it signs in again by itself after `calu web` was restarted. It holds that password in memory
until you disconnect ("First use", step 5), or stored on the phone if you chose "Remember on this
phone". Keep in mind that these pages can switch the checks off: whoever can use the
unlocked app can do that, too. If your calu has no user password, `calu web` has one of its own, which
the app doesn't know; then its sign-in page, or the chat pane, asks each time.

Leaving the web interface signs out. Android's back goes back in the pages, and from the first one to
where you came from; the arrow leaves at once. A page with unsaved text asks before you leave it. The page
and what you typed in it stay when you turn the phone or it changes to dark mode. While steps wait, a line above the page says so, and **Show** opens
the oldest one over the page. A link to another site opens in the phone's browser.

    web view ── TLS on 127.0.0.1 ──> the app's proxy ── SSH channel ──> calu web on the server
              both ends show the         (a random port, only while the web
              app's own certificate       interface or a chat pane is open)

Android gives a web view no other way than a port, and every app on the phone can connect to a port
of the loopback interface. So the proxy asks for a client certificate. Its key was made in the
Android Keystore, only this app can use it, and a connection without it ends in the TLS handshake. The
web view accepts exactly that certificate from the proxy, so another app cannot pose as calu
to get your password. `calu web` itself is unchanged and knows of none of this.

The server needs a calu from 2026-12-26 or later: the links in the pages of an older one lead
out of the web view. Not supported is a `calu web` that serves HTTPS itself (`--web-tls-cert`); the app
says so.

## The terminal

The **Terminal** tab is the login shell of your user on the server. It runs on the SSH connection the
app already has: no second sign-in, no port. What you do there is your own work, as in any
other SSH client: calu doesn't check it.

The shell starts when you open the tab for the first time. It goes on while you look at another tab, a
chat or the web interface, when you turn the phone, and while the app is locked or in the background. It
ends with `exit`, with **Disconnect** and when the connection is lost. Then the tab says so, and **New
shell** starts another one; the app starts none by itself. After `exit` or a lost connection you can still
read the last screen.

The terminal, the chat and the web interface share one SSH connection. When it is lost, the app restores it
by itself ("Notifications"), and the chat and the web interface go on. The shell does not: it ended with
the old connection, and what ran in it gets the hangup signal once the server notices the loss. For work
that outlives the connection, run `tmux` or `screen` in the shell.

After you come back to the app, neither keyboard types into the terminal until you tap it.

A tap on the terminal opens the phone's keyboard, and a hardware keyboard types without that. Above
the keyboard is a row of the keys that phones lack; it scrolls sideways:

| Key | What it does |
|---|---|
| **Ctrl**, **Alt** | Held for the next key, on whichever keyboard you type it. A second tap releases it |
| **Esc**, **Tab**, the arrows, **Home**, **End**, **PgUp**, **PgDn** | As on a keyboard. Tab, the arrows and the two page keys repeat while you hold them |
| **\|** **/** **-** **~** | The characters |
| **Paste** | Types the clipboard's text |
| **A−**, **A+** | The size of the text, which the app remembers. It decides how many columns and rows fit |

- **Copy:** tap a word twice, or touch the text for a moment and draw. Move the two handles if needed, then
  **Copy**. A hardware keyboard copies with Ctrl+Shift+C and pastes with Ctrl+Shift+V.
- **Paste:** a shell runs each line of a pasted text at once, unless it asked the terminal to mark pasted
  text, as today's shells do. If the program did not ask for that, the app asks you before it pastes
  text with a line break. Control characters in the text are left out.
- **Scroll** with a swipe. A full-screen program such as `less` has no scrollback; use PgUp and PgDn.
- **Back** goes to the first tab. It sends nothing to the shell.

A program on the server cannot read or change the phone's clipboard, and the terminal shows no images.
A tap on a link opens nothing. A swipe with two fingers enlarges the picture only while you touch it.

If umlauts and other characters come out wrong, the server sets no UTF-8 locale for a login through SSH
(`locale` shows it). Set one there, for example `export LANG=C.UTF-8` in `~/.profile`.

If the key is restricted to calu ("First use", step 2), the tab says that and what to change. The rest of
the app works as before.

After a change between light and dark mode, the lines that have scrolled out of the screen keep their old
colours.

## The chat

A tap on a running session opens the chat pane of `calu web`, the same chat as in the browser and in
VSCode, under a bar of the app:

    ┌──────────────────────────────┐
    │ ←  project      Changes   ⋮  │  the session and where it runs, the changes in its directory,
    │    buildbox:/home/…          │  and a menu: Reload, App's own chat
    ├──────────────────────────────┤
    │ the chat pane                │  see "The chat pane" in DOCUMENTATION.md
    └──────────────────────────────┘

**Changes** opens over the pane ("Reviewing changes"). The pane stays as it was, with what you typed in
it. The bar, and with it **Changes**, follows the session you choose in the pane. That needs the calu
of this version on the server. With an older one the bar and **Changes** stay with the session
you tapped in the list.

The pane opens once the app has attached the session, and until then you see the app's own chat. The app's own
chat stays if `calu web` does not answer within five seconds: it doesn't run, it uses another port, or
the server doesn't let the app's SSH key connect to it. **Web chat** at its top opens the pane, or a page that says
why there is none. The button is off once the session has ended, because the pane would continue it. You
can also choose **App's own chat** in the pane's menu.

A message you typed in the pane and did not send is there again when you open the session's pane again. The
app keeps it in its memory until you disconnect. The app's own chat has a separate unsent message.

### The app's own chat

    ┌──────────────────────────────┐
    │ ←  project Web chat  Changes │  the session and where it runs, its chat pane, and the
    │    buildbox:/home/…          │  changes in its directory
    ├──────────────────────────────┤
    │              Rename the flag │  your message
    │ I will rename it.            │  Claude's text
    │ Edit  app.py   +1 −1   ALLOW │  a tool call and the checkers' decision
    │  2 − debug = True            │  the diff of the edit
    │  2 + verbose = True          │
    │ ┌ Waits for your decision ─┐ │  a step that waits, with a note field,
    │ │ git push origin main     │ │  Deny and Allow
    │ └──────────────────────────┘ │
    ├──────────────────────────────┤
    │ Claude waits for you.        │  what the session does now
    │ ( Reply to Claude…     ) (↑) │
    └──────────────────────────────┘

What the transcript shows, oldest first:

| Entry | How it looks | A tap |
|---|---|---|
| Your message | a bubble on the right; a message Claude has not taken yet is dim, with "Waits for Claude" | |
| Claude's text | Markdown over the full width: headings, lists, tables, code blocks | |
| Thinking | one dim line, "Thought" | opens the text |
| A tool call | one line: the tool, the command or file, the checkers' decision (PASS, ALLOW, DENY, ESCALATE, UNJUDGED) | opens the command, the checker's reason and the output |
| An edit | the line of its tool call with the size of the change (`+3 −1`), and the diff below it: the changed lines with three lines around them, the first 12 lines at once | "Show all … lines" shows the rest |
| A shell command that changed files | as an edit, one diff per file | |
| A subagent's start | the line of its tool call and "Show what the subagent does"; "A step of the subagent waits for you" while one does | opens the subagent's own transcript; back returns to where the main one was |
| A checker's remark | a tinted note with the checker's name and decision | |
| A step that waits | a card: why calu asks, the step as calu rendered it, a line that opens the tool's input as Claude sent it, a note field, **Deny** and **Allow** | decides; the card becomes one line ("Allowed.", "Denied: …"), and also when the session ends before a decision |
| A question of Claude | a card with the options as chips and a field for another answer, **Answer** | |
| The end of a turn | a thin line ("turn done", "turn interrupted") | |

The input at the lower edge sends your text with the round button. While Claude works, a
message is read as soon as the running tool calls finish; otherwise it starts the next turn.
While Claude works and the field is empty, the button is red and stops the turn. While a
step waits for you there is no stop button: that turn ends when you deny the step. The
keyboard's enter key makes a new line and sends nothing, and it decides no step.

The transcript begins with what the running session still holds, and above it the earlier
turns of the conversation as calu recorded them (without thinking and diffs). It follows the
session while you are at its end; after you scrolled up, a button returns to the end, and so does
sending a message. While
the card of a waiting step is on screen, the list holds still, so that no other step's
**Allow** moves under your finger; the same button shows that more arrived. When you have
decided the step and another one waits further down, the list goes to that one. A chat that
opens with steps waiting shows the oldest of them. Text arrives as Claude writes it.

**Continue** on an ended session, and on a chat whose session ended, asks the calu server to
continue the conversation as a new session. That needs a running `calu serve` on the server.
Nothing is continued without that tap: after the app lost its connection and found it again,
a chat goes on by itself only if its session still runs. If the session ended meanwhile, the
chat says so and offers **Continue**.

Links in Claude's text are underlined, followed by their address in parentheses, and open
nothing. Characters that change the direction of writing are shown as signs (`⟦RLO⟧`), in
the transcript, in a step's card and in a diff, so that no command or line of code is drawn
in another order than it is stored in.

A diff shows the fewest removed and added lines that turn the old content into the new one,
up to 1000 of them; a larger change is shown as its old lines removed and its new lines
added. A diff longer than 400 lines is cut. A carriage return at the end of a line is shown
as `␍`, unless every line of the file has one. The app keeps the diffs of the newest 300
tool calls and no file contents. A diff reaches the phone as the file's content before and
after the edit, so a large file costs that much data.

### Reviewing changes

**Changes**, at the top of the chat, shows the git history of the directory the session works in:
the uncommitted changes and the newest commits of the branch, 30 at a time. A tap opens one. All its
files stand below one another as unified diffs, added lines on green and removed ones on red. The
lines scroll sideways together, and a file's name stays at the top while you read its lines.

A tap on a line opens a comment. **Send to the chat** gives it to Claude together with the line, as
the comments of the editors do, and Claude's answer comes in the chat. If sending fails, the text
stays in the field.

A change stays as it was when you opened it, also while Claude goes on working, so that the line you
tap is the line you read. **Reload** reads it again. Files git ignores are not shown. A very long diff
is cut and offers its rest, and a file above 2 MB is only named. While steps wait, a line at the top says
so, and **Show** opens the oldest. The server's calu has to be new
enough; with an older one the button is missing.

## Notifications

While the app is connected, a new step that waits gets a notification with where the session
runs, the step and the reason; a tap opens that step, after the unlock if the app is locked. It is removed when the step is decided,
here or elsewhere. On the lock screen of the phone only the number of new steps is shown ("The lock of
the app"). A step gets none if you see it arrive: in the list of waiting steps, or in the
open chat with its session. Everywhere else in the app, such as in the settings, the changes or
the web interface from the settings, it is notified as well. Nothing is notified while the mute holds, and a
step that came during a mute stays silent afterwards.

To be connected while it is not on screen, the app runs a foreground service. Android demands a
notification for that, so there is one, without a sound: "Connected.", "Connected. 2 steps wait for
you." or "Connection lost. Trying again." On Android 13 and later you can swipe it away. It then stays
away until the next **Connect**, or until Android starts the app again. The app goes on, and steps are still
notified. **Disconnect** ends the service.

A lost connection is restored without you, also with the screen off and after hours without a
network. The steps that came meanwhile are notified then, and none is notified twice.

| When | What the app does |
|---|---|
| The connection is lost | It tries again after 5 seconds, after 15 more, and then about every minute until it is connected. An attempt that hangs is given up after a minute, or two if the login worked and then nothing came |
| Android has a network again, or another one, or you come back to the app | It tries at once, unless an attempt is under way, which ends first. If it is connected, it asks the server for a sign of life |
| It is connected | It asks the server for a sign of life every 30 seconds, and about every 5 minutes while the phone sleeps. If nothing at all arrives for 15 seconds after that, the connection counts as lost. A long answer that is still arriving keeps it alive, such as the transcript of a long session over a slow network |
| You disconnect, or the connection needs you (see below) | It stops trying |

A phone with its screen off sleeps most of the time, and the app wakes it for a few seconds for each attempt or sign
of life. On a phone that lies still for a long time (Doze), Android wakes it for the app seven times an hour at most,
so there the app tries, and asks for a sign of life, every 9 to 16 minutes while the phone sleeps.

The chat pane has a connection of its own inside that one. It starts again by itself after a loss and
attaches to the same session, so you need not press **Restart bridge**. It asks for the password only if
`calu web` refuses the sign-in and the app cannot sign in again with the password it has.

If the app cannot restore the connection without you (the server refuses the password, shows
another host key or refuses the app's key), one notification with a sound says so, because you hear of
no step until then. While the mute holds, it comes without the sound.

There is no push service: the app learns of a step only through its own SSH connection. If
Android ends the app's process, it starts the service again after a while, and the app connects again. If your calu has a
user password that the phone does not remember, a notification asks for it then. After a restart of the phone, an
update of the app or "Force stop", you hear of no step until you open the app and connect.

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

The debug APK is `app/build/outputs/apk/debug/app-debug.apk`; "Building and installing" above
says how it gets onto a phone.

The emulator needs `/dev/kvm`; the script passes the device into the container, so the user
need not be in the group `kvm`.

Three layers of tests:

| Layer | Where | What |
|---|---|---|
| JVM | `app/src/test` | the JSON-RPC client, the bridge requests, the SSH key and signature formats (against a key made by OpenSSH), the controller with its host key, password, retry and notification rules, the texts; the chat with a scripted session (`ChatSessionTest`) and with what a real bridge answered (`RecordedSessionTest`), the line diff, the Markdown blocks; the review with a scripted server; the web interface's proxy with a TLS client of the JVM, with and without the right certificate; the terminal's shell with a scripted server: its start and end, the held keys, a paste, a restricted key (`TerminalSessionTest`, `PasteTest`) |
| Emulator | `app/src/androidTest` | the real screens and controller against a scripted server (`ScreensTest`, the chat included), the activity, the foreground service and Android's notifications (`NotificationsTest`), the alarms and the wake lock (`PhoneSleepTest`), the lock with a scripted check in place of Android's (`LockTest`), the Keystore key and the encrypted password (`KeystoreTest`), a real web view with its WebSocket behind the proxy (`WebInterfaceTest`), the Terminal tab with the real terminal library and a scripted shell (`TerminalTest`) |
| End to end | `scripts/e2e.sh` | the app in the emulator against the SSH test box of `uitest/sshbox`: real sshd, `calu ide`, PostgreSQL and three scripted sessions. One step is denied through the bridge and one allowed through the list of waiting steps. In the chat with the second session three steps are allowed, each on its own card, and a message is sent, which the session answers. The changes in that session's directory are opened, and a comment on a changed line goes into the chat. A new session is started from the session list in the directory of the third, which the server then ends; the test writes to the new one and reads the recorded turns of the ended one. The decisions and the two sessions are read back from the database. In the web interface of a real `calu web` it attaches a session in the live view and renames it, and opens the live view from that session's chat. On the settings page it changes the instructions of the command checker, which are read back with `calu checker show`. In the Terminal tab it runs programs in a real login shell, `less` among them, turns the phone and back, interrupts a program and ends the shell; two runs before that have the key restricted. `--password` runs it against the store that asks for the calu user password |

    CALU_SSHBOX_NAME=calu-sshbox-android CALU_SSHBOX_PORT=56531 uitest/sshbox/run.sh
    extensions/android/scripts/e2e.sh
    extensions/android/scripts/e2e.sh --password

The tests need an emulator without a screen lock, as `emulator-start` makes it: with one, the app's
lock would ask a person.

The end-to-end tests are skipped by `connectedDebugAndroidTest`, which gives them no server.

`RecordedSessionTest` reads `app/src/test/resources/sessions/tour.json`: the answers of
`ide.attach` and `session.history` for a session of the box's scripted server that played
the scenario "tour" with every step decided, and then "stop", whose turn was interrupted while
its step waited. To record it again, play such a session in the box (the chat of the app
does), then ask the box's bridge for the two answers and store them as
`{"attach": ..., "history": ...}`. The session ids and the ids of the subagents' tool calls
in the file change with a new recording, and the test names two of them.

## The code

| Path (below `app/src/main/java/io/github/kadeng/calu/mobile/`) | Content |
|---|---|
| `rpc/RpcClient.kt` | JSON-RPC over lines, without a socket of its own |
| `herd/Herd.kt`, `herd/BridgeHerd.kt` | what the app asks of a server for its lists, and those requests on `calu ide` |
| `chat/SessionLink.kt` | what the chat asks of a connection (attach, start, the session's requests, its events), and those requests on `calu ide` |
| `chat/ChatSession.kt`, `chat/ChatStatus.kt` | the chat with one session: it attaches or starts it, keeps the view model equal to the session's events, sends what the user does, and goes on after a lost connection if the session still runs; what the line above the input says, and where a step waits |
| `chat/LineDiff.kt` | the diff of a file from its content before and after an edit (Myers' search for the fewest changed lines) |
| `chat/TranscriptRows.kt` | the rows of each transcript, built again only for what changed |
| `review/Review.kt` | the commits and diffs of the session's project, and the requests for them on `calu ide` |
| `review/ReviewSession.kt` | the review: the list, the opened change, the comment that is being written |
| `ssh/SshKeys.kt` | the SSH forms of a P-256 key and signature, the fingerprint |
| `ssh/KeyVault.kt` | the app's key in the Android Keystore |
| `ssh/SshBridge.kt` | the SSH connection, the host key check, `calu ide` on an exec channel |
| `ssh/SshShell.kt` | a login shell on one more channel of that connection |
| `terminal/TerminalSession.kt`, `terminal/Shell.kt` | the shell of the Terminal tab from its start to its end, and what it asks of a connection |
| `terminal/Keys.kt`, `terminal/Paste.kt` | the held Ctrl and Alt keys; what is typed for a pasted text, and whether the program marks it |
| `terminal/Termlib.kt` | the picture of the terminal; the only file that uses the terminal library |
| `web/LocalWebProxy.kt`, `web/WebIdentity.kt` | the web interface's proxy on the phone, and the certificate both of its ends show |
| `web/ChatPane.kt` | the address of a session's chat pane, and whether `calu web` has one |
| `data/Settings.kt` | what the app remembers; the encryption of the remembered password |
| `app/Controller.kt`, `app/Connector.kt` | the app's state and everything that changes it |
| `app/Sleep.kt`, `notify/PhoneSleep.kt` | the waits of the connection while the phone may sleep, and Android's alarms and wake lock for them |
| `app/Drafts.kt` | what was typed and not sent, kept in memory |
| `lock/` | when the app is locked, and Android's check |
| `notify/` | the notifications and the foreground service |
| `ui/` | the screens (Jetpack Compose); the app's own chat is `ChatScreen.kt`, `ChatRows.kt`, `DiffView.kt` and `EscalationCard.kt`, and `Markdown.kt` draws Claude's text; the review is `ReviewScreen.kt`, the web interface and the chat pane `WebScreen.kt`, the terminal with its row of keys `TerminalTab.kt` |

The view model of a session (the transcript, the tool calls with their decisions, the
escalations, built from the session's events) is not the app's own code. The Gradle module
`sessionview` compiles it from the PyCharm plugin's shared module
(`extensions/jetbrains/shared`: the packages `json` and `state`, and five files of `chat` and
`logic`), so the phone and the IDE show a session from the same reducer. Its tests are the
PyCharm plugin's. `sessionview/build.gradle.kts` lists the files.

Libraries, all pinned: ConnectBot's SSH library (`org.connectbot:sshlib`, Apache-2.0)
and its terminal (`org.connectbot:termlib`, Apache-2.0, with libvterm, MIT), kotlinx-serialization,
kotlinx-coroutines, Jetpack Compose with Material 3.

## What is not tested

- A real phone. Everything ran in the emulator: Android 16, the screen size and density of a
  Galaxy A36, a software-backed Keystore. A Samsung phone has a hardware-backed Keystore and
  Samsung's own battery rules.
- The web interface with the hardware-backed Keystore and the WebView version of a real phone.
- A phone that really sleeps. The emulator cannot be woken from that sleep, so its processor was awake in
  all runs. In forced Doze with the screen off the app reached the server and connected again, and
  Android's alarms came. A phone maker's own battery rules can still end the app or hold it back; if
  notifications come late, set the app's battery use to "Unrestricted" in Android's settings.
- What the attempts and the signs of life cost of the battery.
- A change of network (Wi-Fi to mobile data) on a device. The reconnect is tested with a
  scripted connection that ends, with the emulator's airplane mode and with a server that refuses or goes
  silent.
- Android 12 to 15. The app is built for them (`minSdk 31`), and only Android 16 ran. On Android 12
  the app hides its picture among the recent apps in another way than later versions, which was never tried.
- The lock with the fingerprint reader or the face recognition of a real phone. In the emulator it ran
  with a PIN and with a simulated finger.
- The chat with a real Claude Code session. It ran against the sessions of calu's scripted
  test server, through the real bridge. Their events have the real shapes: a streamed answer,
  an edit with its diff, subagents, a question, more than 500 tool calls in one transcript.
  A session of many hours, a diff of a very large file and the pace of a real model were not
  seen. A new session was started on the scripted server only.
- A bridge on the server that loses its own connection to the session and finds it again.
  The chat's part of it is tested with scripted events (`ChatSessionTest`), not with a real
  interruption between `calu ide` and a session.
- The terminal with Samsung's keyboard and with TalkBack. It was used with Google's keyboard, which offers
  no words there, because the terminal asks for none.
- How smoothly a long transcript scrolls on a phone. The emulator draws without a graphics
  processor, and the app was a debug build.
