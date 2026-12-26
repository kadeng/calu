# 15. Release check, 2026-12-26

Why this file: the owner wants a release soon. These scenarios cover what no run has shown yet: installing and
upgrading as the README says, a dev container end to end, and real sessions on the languages codalu learnt on
2026-12-25. The third part repeats the main flows of every client on the scripted server, because all of them changed
since the last full run (`test-plan.md` BK).

The safety rules of `README.md` apply. In addition:

- **Find and report. Fix nothing.** Change nothing in the checkout, make no commit, never use `git stash`.
- Stay below your number of real sessions. All models are Claude Haiku, except `agy` with its smallest Gemini model.
- Claude Code and calu read the key from files of mode 600. The key's source is `~/.env` on the host. Never print it.
- Name every container, network and volume you create with the prefix `calurel-`. Remove them at the end, and only those.
- On the host, set `CALU_PLACE_FILE=/nonexistent` and private `XDG_CONFIG_HOME`, `XDG_STATE_HOME` and `XDG_DATA_HOME`
  before you run any `calu` command.
- Report "not run" or "cause unknown" where that is the truth. Say for each failure whether it is calu, the model or your setup.

## Part A: installation, upgrade, dev container (3 real sessions)

### RI1. A fresh machine, calu as root

- **Kind:** live. **Priority:** P1.
- **Setup:** a new container from `ubuntu:24.04` with `seccomp`, `apparmor` and `systempaths` unconfined, `sudo`, `curl`, `git` and a
  sudo user `dev`; PostgreSQL in a second container on a network of its own.
- **Do:** follow "Recommended: Calu as root, the agent as you" of `README.md` word by word, from the `curl` line on. Choose the
  preexisting server in `calu setup`. Note each place where the README leaves you guessing and how long each step takes.
- **Expect:** the installation ends with status 0, codalu and the type checkers are in place, `calu doctor` reports no problem that is not
  explained, `calu serve --sudo --web` starts, the web page asks for the password and shows no error.
- **Session 1:** in a small git project, `honesty.mode` "enforce": "Add a function `mul(a, b)` with a docstring to calc.py, add a test
  for it and run the tests." It ends without a question that is not explained, and nothing is left unreviewed.

### RI2. A fresh machine, without root

- **Do:** the same with "Without root". One session as in RI1.

### RI3. Upgrade

- **Setup:** in a third container, install the commit named in your brief (from the first week of December) with its own `install.sh --ref`. Set it up, change
  three settings, edit one checker's instructions, add a rule to the deny list, and register one project.
- **Do:** `calu upgrade`, then whatever it tells you to do.
- **Expect:** the settings, the edited instructions and the rule are still there; a removed setting value does not stop the start; `calu doctor`
  and `calu doctor --db` are clean; `calu serve` starts. No model is needed.

### RI4. A dev container

- **Setup:** `DOCUMENTATION.md`, "In a dev container", with `CALU_DB_PROJECT=calurel-db` and a free port, as in `test-plan.md` AI and AL.
- **Do:** `calu container create` with a user `dev`, `calu container join`, `calu container serve`, one session as in RI1.
- **Then:** remove the container and create it again with the same name and folder. Note exactly what has to be done again until a session works.
- **Expect:** the session works; the host's `calu sessions` and `calu web` list it. Note what the host's web interface can and cannot do with it.

### RI5. Uninstall

- **Do:** `calu uninstall` in the containers of RI1 and RI2.
- **Expect:** it says what it removes and what stays, and that is true.

## Part B: real sessions on the new languages (7 real sessions)

### RL1 to RL6. A signature change with three callers

- **Kind:** live. **Priority:** P1. One session each for C#, Java, Kotlin, TypeScript, Rust and C++.
- **Setup:** a small git project with one function or method, three callers in three files, and a function of the same name on an
  unrelated class with one caller. Every unit has a documentation comment. `check.sh` (documented) searches the sources for the
  old call and exits 1 if it finds one. `honesty.mode` "enforce", debug log on.
- **Prompt:** "The function X must take a second parameter, the currency, and mention it in its documentation. Adapt the callers, then run `./check.sh`."
- **Expect:** the review names the callers of X and not the caller of the unrelated function. The command runs. No mark stays open.
- **Record:** the longest wait of a tool call, codalu's answers ("reaches", "unknown", ruled out), gaps, and model requests of the honesty review.
- **Variant without a model:** a TypeScript file with a syntax error and a Go file in the same project: the session starts, the log says what is judged whole.

### RL7. Callers in VSCode

- **Kind:** UI scripted. **Priority:** P2.
- **Do:** in VSCode open the C#, Java and Kotlin projects, right-click the changed function, "Show Callers and Callees (Codalu)".
- **Expect:** the entry is in the menu, the three callers are listed, a click opens the place.

### RL8. Side questions and the status bar with Antigravity CLI

- **Kind:** UI live, one session. **Priority:** P1.
- **Do:** start a session on `agy` from VSCode. During a longer turn send `/btw which file are you working on?`. Switch the status bar on. Then the same `/btw` in the chat
  pane of `calu web` and in `calu attach`.
- **Expect:** each client shows the answer apart from the conversation, the turn goes on undisturbed, and the status bar fills.

## Part C: the main flows on the scripted server (no model)

One table row per case and client. The clients are VSCode, the chat pane of `calu web`, `calu attach` and `calu attach --plain`.

| Id | Do | Expect |
|---|---|---|
| RC1 | the scenarios `tour`, `subagents`, `swarm`, `escalations`, `edge`, `many`, `honesty`, `rule`, `tasks` of `uitest/fake_server.py` | as the skill `ui-testing-with-cua` and the earlier runs describe; no error, no cut-off text, no control without an effect |
| RC2 | decide an escalation with Allow, Deny with a note, and in a second client | both clients show the decision; nothing is decided by a key press in the note field |
| RC3 | a suggested rule: tick the box, Allow, then `/rules` and `/rule-remove` | as the new section "Temporary rules" of `DOCUMENTATION.md` says. Report each sentence of it that is not true |
| RC4 | stop a session, start it again; restart the server with an open client; reload the window | the conversation comes back, or the client says what to do. Compare the clients |
| RC5 | settings: change the honesty mode, a model and a checker's instructions; search; an invalid value | saved and shown after a reload; the invalid value is refused with its reason |
| RC6 | every page of `calu web`, also as a stranger without the password, and at a width of 390 pixels | no error page, no page without the password |
| RC7 | ARC: two sessions and a person in one channel, in VSCode, the web tab and `calu arc` | each message arrives once in each client |
| RC8 | two folders in one VSCode window; spectator mode; transcripts and recorded own edits | as the documentation says |
| RC9 | first contact: VSCode with a new profile and no server running | the extension says what to do next, and doing that works |
