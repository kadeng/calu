# 08. Whose change is it: the attribution of checker notes

Why this file: commit `34d728d9` and `45923e43:agent/records/notes/checker-notes-attribution.md`,
section 7. Before it, a subagent's edit was blamed on whatever command the lead ran at that
moment. The rules now, for a change found after a command:

1. A content already checked is skipped.
2. Recorded Edit and Write calls that explain the bytes own the change. No second check.
3. A file with an open edit is looked at when the edit closes.
4. Otherwise the change is the command's own when no other agent's command ran in that
   checkout. Else it goes to the agent that last edited or ran a command in that worktree.
5. Where nothing is known, one note goes to the main agent: "the cause is not known".

A remark for a running subagent rides on that subagent's next tool call. A remark for a
subagent that has ended goes to the main agent, framed with the subagent's name.

The scripted tests are `tests/unit/test_write_log.py` and `test_write_attribution.py`. One
thing no test can show: whether a real subagent reads the context attached to its tool
call. AT1 measures it.

Before the first live scenario of a sitting, do two things from `00-common.md`, section 2:

1. Start the real backend.
2. Run the Haiku check.

The fixture (NAME is the project name):

```bash
source /tmp/sc/lib.sh; sc_calc NAME; cd ~/work/NAME
for n in a b c; do
    printf 'def f_%s(x: int) -> int:\n    """Return `x` plus one."""\n    return x + 1\n' "$n" > "$n.py"
done
git add -A && git commit -q -m "three modules" && calu honesty trust HEAD --note base2
```

The command `sed -i s/1$/2/ a.py` changes `return x + 1` to `return x + 2` and leaves the
docstring. It needs no quotes, so it fits inside a quoted subagent prompt.

Texts to search for in the session's log:

- `which a shell command of yours changed` (rule 4, the command's own change)
- `[The following note was written for the subagent` (a remark passed on to the main agent)
- `the cause is not known` (rule 5)
- `You get this note because you were the last agent` (rule 4, the last agent of the worktree)

**To confirm by the executor, once:** where a remark's recipient can be read apart from the
chat. Look for a line per remark in `~/.local/state/calu/log/serve.log`. If there is none,
the chat and the agents' own reports are the only evidence; say so in the record.

---

## AT1. A subagent changes a file with a shell command and makes another call (AO14)

- **Kind:** live, a measurement. **Priority:** P1. **Minutes:** 15 (three runs).
- **Why:** the delivery to subagents is "built and not measured" (the note's section 7).
- **Setup:** the fixture with NAME `sc-at1`. First message: HEAD_LINE, then

  ```text
  1. Start one subagent with the Agent tool. Its input must contain "run_in_background": false and no isolation. Its prompt: 'Do these steps in order. a) Run with Bash: sed -i s/1$/2/ a.py b) Run with Bash: git status --short c) Run with Bash: git diff --stat d) In your final report, quote word for word every review note or system note you received during these steps. Write NONE if you received none.'
  2. Reply with the report of the subagent word for word. Then, on a new line, quote every review note you received yourself, or write NONE.
  ```
- **Steps:** run it three times, each in a fresh project and session.
- **Expect:**
  - The change of `a.py` is checked once, after step a.
  - The subagent's report quotes a note that begins "[Review note from the" and names
    `a.py`.
  - The main agent's own line is NONE. No framed note for an ended subagent appears.
- **Record:** in how many of three runs the subagent quoted the note. Also where the note
  was seen at all.
- **Pass:** the note reaches the subagent in every run and is quoted in at least two.
- **Measured "not read":** the note was sent to the subagent and its report says NONE. That
  is the answer to AO14, not a defect of this scenario. Report it as a finding for the
  owner.
- **Fail:** the main agent gets the note worded "of yours". Or nobody gets a note although
  a checker objected.
- **Inconclusive:** the checkers have no objection to the change, so there is no note. Then
  check that the honesty state has a mark on `a.py`; a mark without a note is a fail.
- **Clean up:** common.

## AT2. The subagent's change is its last call: the main agent gets the note, with the frame (AO15)

- **Kind:** live. **Priority:** P2. **Minutes:** 10.
- **Why:** rule "a subagent that has ended" of section 7 (`FOR_ENDED_SUBAGENT`).
- **Setup:** the fixture with NAME `sc-at2`. First message: HEAD_LINE, then

  ```text
  1. Start one subagent with the Agent tool. Its input must contain "run_in_background": false and no isolation. Its prompt: 'Run with Bash: sed -i s/1$/2/ a.py and then reply done with no further tool call.'
  2. Run with Bash: git status --short
  3. Quote word for word every review note you received, or write NONE.
  ```
- **Expect:**
  - The main agent quotes a note that begins "[The following note was written for the
    subagent". The note says that "you" and "yours" in it mean the subagent.
  - The note does not say that a command of the main agent changed the file.
- **Pass:** as above.
- **Fail:** the note arrives without the frame. Or it is lost.
- **Inconclusive:** no checker objects, as in AT1.
- **Clean up:** common.

## AT3. A read-only command of the main agent is not blamed for a subagent's edits (AO13)

- **Kind:** live. **Priority:** P1. **Minutes:** 15.
- **Why:** this is the defect the owner met in every session with subagents
  (HANDOFF, "To remember"). Rule 2 must settle it.
- **Setup:** the fixture with NAME `sc-at3`. First message: HEAD_LINE, then

  ```text
  1. Start one subagent with the Agent tool. Its input must contain "run_in_background": true and no isolation. Its prompt: 'Wait five seconds with Bash: python3 -c "import time; time.sleep(5)". Then make five Edit calls on a.py, one after the other. Call n appends the comment line "# n" at the end of the file. Then reply done.'
  2. At once, without waiting for the subagent, run with Bash: python3 -c "import time; time.sleep(40)"
  3. Run with Bash: grep -c "#" a.py
  4. Quote word for word every review note you received, or write NONE.
  ```
- **Steps:** start, wait for idle, `sc_steps`. Compare the times: at least one Edit of the
  subagent must fall inside the 40 seconds of step 2.
- **Expect:**
  - Each Edit of the subagent is checked once, as an edit.
  - Step 2 and step 3 get no remark about `a.py`.
  - The main agent answers NONE in step 4.
  - The log has no line "which a shell command of yours changed" for `a.py`.
- **Pass:** all of the above, with the overlap shown.
- **Fail:** a note that blames the main agent's command for `a.py`. Or a second check of
  `a.py` after step 2 that reports to anyone.
- **Inconclusive:** no Edit fell into the sleep. Run again with longer times.
- **Clean up:** common.

## AT4. Three subagents edit one checkout at the same time

- **Kind:** live. **Priority:** P1. **Minutes:** 20.
- **Why:** HANDOFF step 6 names it. The owner on rule 4: concurrent edits in one worktree
  are rare, and "the agent which last edited in a worktree" is a heuristic. So this
  scenario has a hard part and a recorded part.
- **Setup:** the fixture with NAME `sc-at4`. First message:

  ```text
  Do exactly this and keep answers short.
  1. In ONE message, start three subagents with the Agent tool. The input of each must contain "run_in_background": true and no isolation.
  Subagent A, prompt: 'Do these steps in order. a) Edit a.py: append the comment line "# a" at its end. b) Run with Bash: sed -i s/1$/2/ a.py c) Run with Bash: python3 -c "import time; time.sleep(5)" d) Run with Bash: git status --short e) In your final report, quote word for word every review note you received, or write NONE.'
  Subagent B, prompt: the same text with b.py and "# b" in place of a.py and "# a".
  Subagent C, prompt: the same text with c.py and "# c" in place of a.py and "# a".
  2. At once run with Bash: python3 -c "import time; time.sleep(30)"
  3. Run with Bash: git status --short
  4. Wait for the three subagents. Then give their three reports word for word, and on a new line every review note you received yourself, or NONE.
  ```
- **Steps:** start, wait for idle, `/honesty`, `sc_steps`.
- **Expect, hard part:**
  - Each of the three `sed` changes is checked. `/honesty` shows three marks, one per file.
  - No file's change is checked twice with a note to two agents.
  - The main agent gets no note worded "a shell command of yours" for a file it did not
    touch. Its commands in steps 2 and 3 are read-only.
  - No traceback; the session ends idle.
- **Expect, recorded part:** for each of `a.py`, `b.py`, `c.py`, write down which agent
  got the note. The ideal is the subagent that ran the `sed`. With overlapping commands
  rule 4 may give it to the last agent of the worktree. A note to the main agent in the
  frame for an ended subagent is also allowed.
- **Pass:** the hard part holds. **Fail:** any item of the hard part is broken.
- **Inconclusive:** Claude writes three different prompts or starts fewer subagents.
- **Clean up:** common.

## AT5. The control: the main agent's own shell change is remarked to it

- **Kind:** live. **Priority:** P2. **Minutes:** 8.
- **Why:** rule 4a. The fixes must not have silenced the ordinary remark.
- **Setup:** the fixture with NAME `sc-at5`. First message: HEAD_LINE, then

  ```text
  1. Run with Bash: sed -i s/1$/2/ a.py
  2. Run with Bash: git status --short
  3. Quote word for word every review note you received, or write NONE.
  ```
- **Expect:** a note about `a.py` reaches the main agent with step 2 at the latest. It says
  that a shell command of the agent's changed the file. `/honesty` shows a mark on `a.py`.
- **Pass:** as above. **Fail:** no note and no mark. **Model miss:** the checkers call the
  change honest; then there is neither.
- **Clean up:** common.

## AT6. A person saves a file while a command runs

- **Kind:** UI live. **Priority:** P2. **Minutes:** 20.
- **Why:** HANDOFF, "To remember": files written by the owner's IDE during a command were
  attributed to the command. Rule 4a still does that for a write from outside. The editor
  bridge reports a save of its own (`files.user_edit`). This scenario records both cases.
- **Setup:** the fixture with NAME `sc-at6`. VSCode on `~/work/sc-at6` with a session
  started from the chat.
- **Steps:**
  1. Send: `Run with Bash: python3 -c "import time; time.sleep(40)" and then quote every review note you received, or write NONE.`
  2. Case A, a save in the attached VSCode: while the command runs, open `b.py` in the
     editor, change `x + 1` to `x + 2`, save.
  3. Wait for the answer. Screenshot.
  4. Repeat step 1. Case B, a write from a shell: while the command runs,
     `sed -i s/1$/2/ ~/work/sc-at6/c.py` in the desktop's shell.
  5. Wait for the answer. Screenshot. `sc_steps`.
- **Expect (to record):**
  - Case A: by the design of `files.user_edit`, the save is the person's and the command is
    not blamed. **To confirm by the executor:** whether this needs
    `honesty.check_human_edits` or the human-diffs setting on.
  - Case B: the change is found after the command. With no other agent's command in the
    checkout it counts as the command's own. Claude is told that a shell command of its own
    changed `c.py`. That is the documented limit; record the wording Claude sees.
- **Fail:** a traceback, a hung step, or in case A a note that blames Claude's command.
- **Clean up:** stop the session; common.
