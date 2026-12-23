# Reviewing changes in the Android app

Requirement 129, PLAN D362. Built on 2026-12-22.

You're away from your desk, the agent has made three commits, and you want to know what's in them.
The chat shows each edit as it happened, which is the wrong view for that: a file edited five times
appears five times, and changes made by a command appear as text at best. So the app gets what you'd
open at a desk: the commits, the uncommitted changes, and a way to say something about a line.

```
 phone                         server
 ┌───────────────┐  SSH   ┌──────────────────────┐
 │ ReviewSession │ ─────► │ calu ide             │     git (read only)
 │ ReviewScreen  │        │  ReviewView ─────────┼──► GitChanges ──► commits, diffs
 └───────────────┘        │     │                │        └──► snapshot of the working tree
                          │     └ comment.add ───┼──► the attached session ──► the agent
                          └──────────────────────┘
```

## What breaks without care

**The agent goes on while you read.** If a comment named "line 40 of `jobs.py`" and the agent had
inserted ten lines above it, your comment would land on code you never saw. So the uncommitted changes
are read from a snapshot, a git tree made from the working files at that moment. A comment names the
two file contents by their git object ids, and the agent gets the line as you saw it, quoted, with the
lines it replaced. The app doesn't refresh a change by itself; **Reload** does.

**Reading must not change the repository.** `git add` on the real index would mix up what you or the
agent staged. The snapshot gets a copy of the index and an object directory of its own, both in a
temporary directory that goes away with the bridge.

**An agent could hide a change from the reviewer.** A line in `.gitattributes` is enough to make git
call a source file binary, or to run a program instead of a diff. So contents are compared by object
id. Git then knows no path and applies no attribute.

## The requests

All of them work on the repository of the attached session's directory, and fail with -32015 if no
session is attached. The bridge announces them with the capability `git`.

| Request | Answer |
|---|---|
| `ide.git.log {limit, skip}` | `{branch, uncommitted, commits: [{id, subject, author, time}], more}`. `limit` is 30 by default and at most 200. `branch` is null on a detached HEAD, `uncommitted` a number of files, `time` seconds since 1970 |
| `ide.git.diff {commit}` | `{files: [{path, old_path, status, old, new, too_large, diff}], left_out}`. `commit` is a full id, null for the uncommitted changes. A merge is compared with its first parent |
| `ide.git.file {old, new}` | one `diff` again, with up to 15,000 lines, for a file that was cut |
| `ide.git.comment {commit, path, old, new, side, line, text}` | the answer of `comment.add`. `side` is "before" for a removed line, else "after" |

`diff` is `{hunks: [{old_start, new_start, lines}], added, removed, binary, cut}`; each line begins with
" ", "+" or "-". `status` is added, deleted, renamed, type or changed. Error -32040 means that git
couldn't answer, and its message says why.

| Limit | Value | What happens beyond it |
|---|---|---|
| Lines of one file in `ide.git.diff` | 1,500 | the file is cut; the app offers "Show the rest of this file" |
| Lines of all files together | 15,000 | later files come without lines, with the same offer |
| Files | 300 | `left_out` counts the others |
| Size of a content | 2 MB | the file is listed, not compared |
| Untracked files | 5,000 | the request fails and says so |

## The message the agent gets

It's the comment of the editors (`calu.comments`), so the agent sees the same form whether you
comment in VSCode or on the phone:

    [User comment on a diff against HEAD of `jobs.py`]
    Before the change (line 2): …
    After the change (line 5): …

    Comment:
    Why 2?

For a commit the first line says "against the parent of commit 1a2b3c4d5e6f". The path is relative to
the session's directory, also when the file is outside it.

## Left out

- The files of other worktrees. The review shows the session's own directory.
- Comments on several lines at once, and answers next to a line. The answer comes in the chat.
- The comments you sent are marked in the diff only until you reload or leave the change.
- VSCode and the web interface could use the same requests. Nobody asked for it yet.

Pictures: `screenshots/android-review-diff.png` (a commit with two files; the picture is from before
the number column was corrected) and `screenshots/android-review-comment.png` (a comment on a line).
