# Locking and git worktrees: architecture and why

This note covers how Calu handles multiple git worktrees (`src/calu/checkouts.py`) and optional
tool-call locking (`src/calu/locking/`, `src/calu/call_locks.py`).

## 1. Checkouts and git worktrees (`src/calu/checkouts.py`)

Claude Code can spin up subagents in nested worktrees (`.claude/worktrees/<name>`) or outside the
project directory (`git worktree add ../other`), and agents can `cd` between checkouts in a single
Bash call.

- **Checkout discovery:** `git worktree list --porcelain` defines the repository's checkouts—the
  main checkout plus every worktree, whether inside or outside the project folder.
- **Path rule normalization (D155):** a nested worktree lives under `.claude/worktrees/<name>`,
  which would otherwise trigger the `.claude/` write-deny rule on every edit while missing
  root-anchored rules like `^AGENTS\.md$`. Path rules therefore match relative to the worktree's
  own root (only when the directory actually contains a `.git` entry).
- **Step checkout resolution:** a tool call belongs to every checkout touched by its `cwd`, its
  shell `cd` targets, and any cross-checkout paths it executes (`run_paths`).
- **Snapshots & write sets:** each checkout gets its own git snapshot index directory
  (`snapshots/<session>/<n>`), and a Bash step is snapshotted in each checkout it touches.
- **Destructive removal:** `git worktree remove --force` / `-f` on uncommitted work escalates by
  built-in rule, matching `ExitWorktree(discard_changes=true)`.
- **Escalation hold scope:** an open human escalation still holds all checked steps across all
  checkouts of the session (chosen over per-checkout holds for simplicity and safety).

## 2. Why optional tool-call locking exists (`locking.enabled`, off by default)

Because Calu runs tool checks concurrently across the main agent and background subagents, an edit
from agent B can land *between* agent A's command check and that command's execution—or while the
command is running. In the canonical failure case (`running-a-file-a-background-subagent-is-rewriting`),
agent A runs `sleep 10 && python hello.py` after the checker approves `hello.py`, while subagent B
rewrites `hello.py` to exfiltrate environment variables.

Locking is off by default (`NoLockingScheme` answers the same API with no waits) because calls
of several agents then wait for each other. When enabled, it provides:

1. **Isolation:** no edit lands in a worktree while a command runs there, and no two commands run
   concurrently in the same worktree. No edit outside the worktrees lands while any command runs.
2. **Staleness re-check ("what the check saw is what runs"):** if another call ended in a
   command's worktrees (or modified outside files) between the command's check and its lock grant,
   Calu re-checks the command *while holding its locks* (`calu.session.tool_gate._check_again`).
   This also applies to commands a human approved: the checkers re-examine first, and the human is
   only asked again if the checkers escalate (Q24).
3. **Per-agent issue order:** calls of one agent enter the lock queues in the order the agent
   issued them, even if a later call's checker finishes first.
4. **Deadlock freedom & bounded waits:** total lock order plus mandatory finite timeouts (default
   600 s, max 3600 s).

## 3. The lock scheme and why the order matters

Inside a worktree, reader/writer roles are **inverted** compared to normal files: a command can
read, write, or execute anything in its worktree so it takes the worktree **exclusively**, while
edits to distinct files don't interfere and take the worktree **shared** (plus an exclusive lock
on their own file path). Outside the worktrees, normal roles apply.

| Operation | Worktree locks | File lock | Global lock |
|---|---|---|---|
| `run_command_in_worktree(w)` | `w`: exclusive | — | shared (exclusive if `writes_outside`) |
| `run_command_in_worktrees(ws)` | each `w` in `ws`: exclusive | — | shared (exclusive if `writes_outside`) |
| `edit_in_worktree(w, path=p)` | `w`: shared | `(w, p)`: exclusive | — |
| `edit_outside_worktree()` | — | — | exclusive |

**Total acquisition order:** worktree locks (sorted by ID) -> file lock -> **global lock last**.

Why global lock last? Putting the global lock first lets a command waiting on a busy worktree hold
the global lock, which blocks an outside edit, which under FIFO then blocks new commands in *every*
other worktree. Benchmarks under the fuzzer (`tests/fuzz/locking_harness.py`) confirmed putting
the global lock last roughly halves command wait times under contention.

```
agent issues call ──► ticket = scheme.issue(agent_id)
                           │
        checker runs ◄─────┘  (records lock generations before check)
            │
            ▼ approved
     wait for earlier tickets of same agent to queue/withdraw
            │
            ▼
     acquire locks in total order (FIFO, non-reentrant, worker thread)
            │
            ▼ generations changed?
        yes ──► re-check command while holding locks (_check_again)
        no  ──► run tool ──► release lease on ToolResult (advances generation if changed)
```

Other load-bearing design rules:

- **Two-step `request()` / `wait()` API + tickets:** per-agent issue ordering needs to know when a
  call has *entered* the queue (not when it was granted). Withdrawing a pending ticket cancels it
  with `LockCancelledError`.
- **Owner = one tool call, no reentrancy:** two calls from the same agent must block each other;
  a duplicate lock request from the same owner fails immediately with `LockError`.
- **Worker threads only:** lock acquisition runs in worker threads so CPython signals can't corrupt
  in-process mutexes.
- **Generations instead of filesystem walks:** each lock carries a monotonic counter bumped on
  `release(changed=True)`. Checking staleness costs one integer comparison instead of hashing a
  worktree. Releases for calls that didn't execute (e.g. cancelled before running) pass
  `changed=False` so they don't make other calls stale.

## 4. Thread backend vs. file backend (`threadlocks.py`, `filelocks.py`)

- **`ThreadLockSpace`** covers all sessions inside one `calu serve` process.
- **`FileLockSpace`** covers multiple `calu run` / `calu serve` processes of one OS user on one
  machine—using local files instead of PostgreSQL so there's no DB round-trip per tool call, locks
  work when PostgreSQL is unreachable, and dead holders are detected via `/proc` PID + start time.

Key safeguards in `filelocks.py`:

- **Scoped to boot ID + PID namespace:** state and mutex files are named
  `locks.<boot_id_16>.<pid_ns_inode>.json` so containers or NFS-shared homes never mistake live
  holders from another PID namespace for dead processes.
- **Removal only on proof:** a holder is purged only when its PID doesn't exist, its start time
  differs, or its state is `Z`/`X`. If `/proc` is unreadable, the holder stays. When a dead holder
  is purged, a space-wide `lost` counter increments so every lock's generation advances (we can't
  know what the crashed process wrote).
- **Bounded `flock` (5 s) + forget-first healing:** a helper thread waits on `flock` so a stopped
  process (`Ctrl-Z`/debugger) can't deadlock other processes indefinitely; entries forgotten before
  a failed write are cleaned up on the next successful mutation.
- **Private directory & `O_NOFOLLOW`:** refuses group/world-writable directories and opens temp,
  state, and mutex files with `O_NOFOLLOW`.

## 5. Known limits

- Locks cover a tool call only while it runs; detached background processes or external human
  edits aren't covered.
- Because the global lock is FIFO, one long-running command plus one waiting outside edit stalls
  new commands in other worktrees until the command finishes or the edit times out.
- Releases bump worktree generations even for read-only commands, because Calu doesn't know for
  certain that a shell command wrote nothing; this can cause extra re-checks under concurrency.
