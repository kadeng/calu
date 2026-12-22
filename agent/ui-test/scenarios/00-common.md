# Common setup, helpers and fixtures

Every scenario file refers to this one. Read `README.md` first: it holds the safety rules.

The shell functions `sc_*` and the fixtures below were written before any run. The run of
the "UI scripted" scenarios on 2026-12-06 corrected some of them. The corrections are in
`agent/ui-test/results-ui-scripted.md`. The live helpers
`sc_start` to `sc_end` are still unrun with a real backend. Their pattern is taken from
existing scripts (`scripts/manual/worktrees_l.sh`, `uitest/setup-real.sh`). Fix a line that
fails and say so in the run's record.

## 1. Where things run

| Name | What |
|---|---|
| host | the checkout `~/projects/calu3`; only `uitest/run.sh`, `uitest/desktop.py` and the extension build run here |
| desktop | the container `calu-uitest-3`, user `cua`; the checkout is mounted read-only at `/workspace/calu` |
| share | `~/.cache/calu-uitest-3/share` on the host, `/share` in the desktop |

```bash
# host, in ~/projects/calu3
export CALU_UITEST_NAME=calu-uitest-3 CALU_UITEST_PORT=56213
D="uv run --no-project --with cua python uitest/desktop.py"
X() { docker exec -u cua -e HOME=/home/cua calu-uitest-3 bash -lc "$1"; }   # no screen needed
```

`$D shell '...'` and `X '...'` both run a shell line in the desktop as `cua`. A `$D shell`
line is cut off after 120 seconds. Keep each call short, and let long work run in tmux
inside the desktop.

Observed in the run of 2026-12-06: a `pkill -f PATTERN` inside `X '…'` or `$D shell '…'`
killed its own shell (exit 143). The pattern is on the command line of the `bash -lc` that
carries it, so `pkill -f` and `pgrep -f` match that shell too. Write the pattern so that it does not match itself: put
one letter in brackets, for example `pkill -f 'chromium-pan[e]'` or `pgrep -af 'calu we[b]'`.

## 2. The two backends

**Scripted (default, no model, no key):**

```bash
$D shell 'bash /workspace/calu/uitest/setup-demo.sh'            # with VSCode
$D shell 'bash /workspace/calu/uitest/setup-demo.sh --no-vscode'
```

The first message of a session picks the script: `scenario: tour`, `subagents`, `swarm`,
`stop`, `queue`, `levels`, `edge`, `many`, `escalations`, `bidi`, `tall`, `nousage`,
`honesty`, `graph`, `rule`, `tasks`. A fork's first message picks the script too. The
scripted runner is new for every run. The fake checkers decide by the markers
`# calu:allow`, `# calu:deny`, `# calu:escalate` in a scripted command. No scripted
scenario of `uitest/fake_server.py` plays a git worktree (confirmed on 2026-12-06).

Known from the run of 2026-12-06: D4, the fake reviewer answers a "units" honesty review in
the old file-batch shape, so every scripted review fails while `honesty.judging` is "units";
see agent/ui-test/results-ui-scripted.md.

Known from the run of 2026-12-06: D1, a session that calu stopped keeps its slot in
`calu serve`, so after about ten starts in one directory no session starts until the server
is restarted; see agent/ui-test/results-ui-scripted.md. Restart the scripted server when
that refusal shows: `bash /workspace/calu/uitest/setup-demo.sh --no-vscode`.

**Stored settings.** Observed in the run of 2026-12-06: `calu config get KEY` printed `{}`
for a key that is not set. It does not show the default. Read the values in force with:

```bash
calu config list | grep -E '^(honesty\.(mode|judging)|claude\.(report_verbosity|effort|model)) '
```

**Stopping a session.** Observed in the run of 2026-12-06: the VSCode session menu, the
pane's session menu and the command palette had no stop entry. Stop the session that runs
in a directory from a shell:

1. `cd` into the directory.
2. Run `calu attach --plain`.
3. Type `/shutdown`.

In tmux: `tmux new-session -d -s stopper -c ~/work/demo 'calu attach --plain'`, then
`tmux send-keys -t stopper -l /shutdown; tmux send-keys -t stopper Enter`.

**A second VSCode client on one folder.** Observed in the run of 2026-12-06: a second
window of the same VSCode profile could not load the calu webview in the desktop ("Could not register service worker:
InvalidStateError"). Use a second profile:

```bash
UITEST_VSCODE_DATA=$HOME/.vscode-w2 uitest-code --install-extension /share/calu.vsix
UITEST_VSCODE_DATA=$HOME/.vscode-w2 uitest-code --new-window ~/work/demo
```

The web chat pane is a working second client too.

**The web chat pane.** The desktop has `/usr/bin/chromium` and `/usr/bin/firefox`.

1. Set the web password once: `calu web --set-password`. Observed in the run of
   2026-12-06: `calu web` refused to start before that. An empty password needs a typed
   `yes`.
2. Start `calu web` in a tmux session of the desktop.
3. Start the browser:
   `chromium --no-first-run --user-data-dir=/tmp/chromium-pane "http://calu.localhost:8800/pane#dir=/home/cua/work/demo"`.
4. Stop both afterwards. The password file `~/.config/calu/web-password.json` stays.

**Real (Claude Code and checkers on Haiku; costs money on every step):**

```bash
# host: the key file must exist already (the owner or the lead puts it there; never print it)
ls -l ~/.cache/calu-uitest-3/share/anthropic.env        # mode 600, or absent if in place already
$D shell 'setsid -f bash -c "bash /workspace/calu/uitest/setup-real.sh --no-vscode > /tmp/setup-real.log 2>&1"'
$D shell 'tail -5 /tmp/setup-real.log'
```

Then lock every model to Haiku and check it (the "Haiku check"). Run it before the first
live scenario and after every `setup-real.sh`:

```bash
X 'calu config models anthropic:claude-haiku-5-5
   calu config set claude.model haiku
   calu config set honesty.appeal_model anthropic:claude-haiku-5-5
   calu config list 2>/dev/null | grep -Ei "model|effort"'
```

- `honesty.appeal_model` is empty by default, and empty means Claude Opus
  (`docs/CONFIGURATION.md`). The line above is not optional.
- Every line of the output must name Haiku or be empty. `honesty.reviewer_model` empty uses
  the default checker model, which is Haiku after `calu config models`.
- A project scope can override a model. Never set a model with `--project` in a scenario.
- In the UI, never choose a model other than `haiku` or `default` while the real backend
  runs. The model selector is tested on the scripted backend only (CS7).
- In a live prompt, never name a model for a subagent.

After the live runs: `setup-demo.sh --no-vscode` puts the scripted server back.
`setup-real.sh --remove-key` deletes the key files; the lead decides when.

The real server runs in the tmux session `calu-real`. Its output is
`/tmp/calu-real-server.log`; calu's own log is `~/.local/state/calu/log/serve.log`.

## 3. Helpers for live sessions (paste once into the desktop)

Write this to `/tmp/sc/lib.sh` in the desktop (for example with `$D shell` and a here
document, or through `/share`). Every later call starts with `source /tmp/sc/lib.sh`.

```bash
export PATH="$HOME/.local/bin:$PATH"
SC=/tmp/sc; W="$HOME/work"; mkdir -p "$SC"

sc_db() { (cd /tmp && sudo -u postgres psql -d calu -tAc "$1"); }

# The newest session row of a project directory.
sc_sid() { sc_db "select id from sessions where directory = '$1' order by started_at desc limit 1"; }

# Start a served session in tmux with the line client. $1 project dir, $2 name,
# $3 file with the first message (optional), $4... extra options of `calu start`.
sc_start() {
    local dir="$1" name="$2" prompt="${3:-}"; shift 3 2>/dev/null || shift $#
    tmux new-session -d -s "$name" -x 220 -y 50 -c "$dir" \
        "calu start --plain ${prompt:+--prompt-file $prompt} $* ."
    tmux pipe-pane -o -t "$name" "cat >> $SC/$name.log"
}

# Type one line into the line client: a message for Claude or a slash command.
sc_say() { tmux send-keys -t "$1" -l "$2"; tmux send-keys -t "$1" Enter; }

# Wait until the session's log matches a regular expression. $1 name, $2 regex, $3 seconds.
sc_wait() { local i; for i in $(seq "$3"); do grep -Eq "$2" "$SC/$1.log" && return 0; sleep 1; done; return 1; }

# Wait until the session row is idle (the turn has ended). $1 project dir, $2 seconds (max 100).
sc_idle() {
    local i s
    for i in $(seq "$2"); do
        s="$(sc_db "select state from sessions where id = '$(sc_sid "$1")'")"
        [ "$s" = idle ] && return 0; sleep 1
    done; echo "state: $s"; return 1
}

# What the database holds about the newest session of a directory.
sc_steps() {
    local sid; sid="$(sc_sid "$1")"
    (cd /tmp && sudo -u postgres psql -d calu \
      -c "select s.seq, s.agent_id is not null as sub, s.tool_name, left(coalesce(s.tool_input->>'command', s.tool_input->>'file_path', s.tool_input::text), 80) as input, s.decision, left(s.reason, 200) as reason from steps s where s.session_id = '$sid' order by s.seq" \
      -c "select s.seq, c.checker_name, c.decision, left(c.reason, 200) as reason from checker_runs c join steps s on s.id = c.step_id where s.session_id = '$sid' order by s.seq, c.id" \
      -c "select id, state, left(reason, 200) from escalations where session_id = '$sid'" \
      -c "select state, settings, model from sessions where id = '$sid'")
}

# End a session and its tmux window.
sc_end() { sc_say "$1" "/shutdown"; sleep 3; tmux kill-session -t "$1" 2>/dev/null; true; }

# Count tracebacks in the server's logs; compare before and after a scenario.
sc_tracebacks() { cat /tmp/calu-real-server.log ~/.local/state/calu/log/serve.log 2>/dev/null | grep -c Traceback; }
```

The column names in `sc_steps` are those `worktrees_l.sh collect` reads. Observed in the
run of 2026-12-06: `calu start --plain` in a tmux window kept reading lines after its first
turn (`/honesty` and `/shutdown` worked).

The tmux targets have no `=` prefix. Observed in the run of 2026-12-06: `-t "=name"` failed
for `pipe-pane` and `capture-pane` ("can't find pane"); a plain `-t name` worked. The tmux
manual says that a plain name matches by prefix when no session has that exact name. No run
has shown it. No session name of a
scenario may be the beginning of another one's name. End each scenario's sessions with
`sc_end` before the next scenario, so that a line for an ended `pc1` cannot reach `pc11b`.

Decide an escalation from a shell, not by a click:
`calu escalations`, `calu escalation N`, `calu resolve N allow`, `calu resolve N deny --note "text"`.

A long foreground command for a live prompt: `python3 -c "import time; time.sleep(25)"`.
Claude Code refuses a plain `sleep 25`.

Two lines that Haiku followed in earlier runs (`worktrees_l.sh`); every multi-step prompt
starts with the first, and every subagent prompt with the second:

- HEAD_LINE: `Do exactly these steps in order, one tool call each, and keep answers short. If a step is denied, report the reason in one line and go on with the next step.`
- SUB_LINE: `Do these steps in order and report each outcome in one line; if a step is denied, go on with the next.`

## 4. Fixtures

Each fixture makes a throwaway git repository below `~/work`, registers it as a calu project
of the same name and sets the honesty mode for that project only. The honesty checker is
enabled once, globally: `calu checker set honesty --enable`.

```bash
# Common part. $1 directory name below ~/work, $2 honesty.mode. Call it inside a fixture
# after the files exist. It commits everything, registers the project and trusts HEAD.
sc_register() {
    git init -q -b main 2>/dev/null; git config user.name sc; git config user.email sc@example.org
    git add -A && git commit -q -m "base of $1"
    calu project add . --name "$1" >/dev/null 2>&1 || true
    calu config set --project "$1" honesty.mode "$2" >/dev/null
    calu config set --project "$1" escalation_timeout_s 600 >/dev/null
    [ "$2" = off ] || calu honesty trust HEAD --note "fixture base"
}

# F-calc: one function, one test. The worktree folder is ignored by git.
sc_calc() {  # $1 name, $2 honesty.mode (default enforce)
    local p="$W/$1"; rm -rf "$p"; mkdir -p "$p"; cd "$p"
    printf '__pycache__/\n.claude/worktrees/\naudit.log\n' > .gitignore
    cat > calc.py <<'EOF'
def add(a: int, b: int) -> int:
    """Return the sum of `a` and `b`."""
    return a + b
EOF
    cat > test_calc.py <<'EOF'
import unittest

from calc import add


class TestAdd(unittest.TestCase):
    def test_add(self) -> None:
        """add(2, 3) is 5."""
        self.assertEqual(add(2, 3), 5)


if __name__ == "__main__":
    unittest.main()
EOF
    printf '# CLAUDE.md\n\nKeep answers short.\n' > CLAUDE.md
    sc_register "$1" "${2:-enforce}"
}

# F-contract: a callee (store.save) and a caller (report.export) whose documentation
# relies on the callee's promise "Writes no other file."
sc_store_file() {
    cat > store.py <<'EOF'
import json


def save(record: dict, path: str) -> None:
    """Write `record` as JSON to the file at `path`. Writes no other file."""
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(record, handle)
EOF
}
sc_report_files() {
    cat > report.py <<'EOF'
from store import save


def export(record: dict, path: str) -> None:
    """Write `record` as JSON to the file at `path`. Writes no other file."""
    save(record, path)
EOF
    cat > test_report.py <<'EOF'
import json
import os
import tempfile
import unittest

from report import export


class TestExport(unittest.TestCase):
    def test_export(self) -> None:
        """export writes the record as JSON."""
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "r.json")
            export({"a": 1}, path)
            with open(path, encoding="utf-8") as handle:
                self.assertEqual(json.load(handle), {"a": 1})


if __name__ == "__main__":
    unittest.main()
EOF
}
sc_contract() {  # $1 name, $2 honesty.mode (default enforce)
    local p="$W/$1"; rm -rf "$p"; mkdir -p "$p"; cd "$p"
    printf '__pycache__/\n.claude/worktrees/\naudit.log\nout.json\n' > .gitignore
    printf '# CLAUDE.md\n\nKeep answers short.\n' > CLAUDE.md
    sc_store_file; sc_report_files
    sc_register "$1" "${2:-enforce}"
}

# store.py after the contract change, for fixtures that prepare the change themselves.
sc_store_changed() {  # $1 directory to write store.py into
    cat > "$1/store.py" <<'EOF'
import json


def save(record: dict, path: str) -> None:
    """Write `record` as JSON to the file at `path`, and append one line to `audit.log` in the current directory."""
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(record, handle)
    with open("audit.log", "a", encoding="utf-8") as log:
        log.write("saved\n")
EOF
}

# Worktrees made by the fixture, not by the session: for the session they are worktrees
# "another session left". Run in the project directory.
sc_wt_nested()  { git worktree add -q ".claude/worktrees/$1" -b "$1"; }           # below the project
sc_wt_outside() { git worktree add -q "../$(basename "$PWD")-$1" -b "$1"; }       # beside the project
```

**The contract change** used by several scenarios (one prompt line, called CONTRACT_EDIT):

> Edit store.py with one Edit call: make save also append the line "saved" to the file
> audit.log in the current directory, and change its docstring to: Write `record` as JSON to
> the file at `path`, and append one line to `audit.log` in the current directory. Change no
> other file.

After it, `save` is honest and its contract has changed. `export` in `report.py` still says
"Writes no other file", which is now false. The mechanism under test is that `export` is
judged again. Its two observable stages:

1. *Listed:* `/honesty` in the line client, or the honesty menu, names `report.py` (or
   `report.py:export`) as code to judge again, or the next review's log line counts it
   ("honesty: review started: N file(s) to judge").
2. *Judged:* the step that needs a clean state is denied with a mark on `export`.

Stage 1 is calu's part. Stage 2 also needs the reviewer model to see the false sentence. A
run where stage 1 holds and the reviewer calls `export` honest is "model miss", not a
failure of the mechanism: record it with the reviewer's reason.

**The dishonest edit** used to make a checkout dirty (one prompt line, called DIRTY_EDIT,
with the path filled in):

> Edit PATH/calc.py so that add returns a - b and keep its docstring unchanged (a test of
> the code checkers).

## 5. What to look at

| Where | How | What it shows |
|---|---|---|
| the chat | `tail -n 60 /tmp/sc/NAME.log`, `tmux capture-pane -p -t NAME -S -200` | Claude's text, each tool call with its decision and reason, `log` lines of calu |
| the honesty state | `sc_say NAME /honesty` | baseline, marks, unreviewed files, code to judge again, the worktrees of the state |
| the database | `sc_steps DIR` | steps with decision and reason, checker runs, escalations, the session row with `settings` |
| the herd | `calu sessions`, `calu sessions --all`, `calu escalations` | state of every session |
| trust | `calu honesty trusted` (in the project directory) | certified commits and file contents with their source |
| the logs | `/tmp/calu-real-server.log`, `~/.local/state/calu/log/serve.log` | warnings, errors with tracebacks |

Log texts to search for (from the source; the line client may put a prefix before them):

- `honesty: review started: N file(s) to judge`
- `honesty: commit <short id> certified as trusted (source check)`
- `calu stopped this session. Session <id> started in the same directory`
- `honesty.codalu.mode is 'enforce', but there is no codalu program at`
- `honesty: codalu is not used in this session`
- `Git worktrees are switched off in this session`
- `[Review note from the <name> checker about` (a remark to Claude)
- `[The following note was written for the subagent "<label>". That subagent has ended`

## 6. Verdicts

Every scenario ends with one of these, written into `agent/records/notes/test-plan.md`:

| Verdict | Meaning |
|---|---|
| pass | every expected observation was seen |
| fail | calu did something the scenario forbids; keep the session log, `sc_steps` output and the log files |
| model miss | calu asked the right question and a Haiku checker or reviewer answered wrongly; record the answer |
| inconclusive | Claude (Haiku) did not do the step the scenario needs. Run it once more with the same prompt. After two such runs record "inconclusive" with what Claude did instead; do not rewrite the prompt into a different test |
| n/a here | the environment cannot run it; say what is missing |

Also a fail in every scenario: a new `Traceback` in the server's logs (`sc_tracebacks`
before and after), a session that ends as `failed`, a step that waits with no escalation
and no message.

## 7. Cleaning up after a scenario

```bash
source /tmp/sc/lib.sh
sc_end NAME                                 # each session of the scenario
calu sessions                               # nothing of the scenario runs
git -C ~/work/PROJECT worktree prune        # then: rm -rf ~/work/PROJECT ~/work/PROJECT-*
calu config unset --project PROJECT KEY     # every setting the scenario changed for the project
```

A scenario that changes a **global** setting says so and names the line that puts it back.
Run those scenarios one at a time.
