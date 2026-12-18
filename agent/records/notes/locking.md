# Locking edits against commands: the design

This is the reference for Calu's locking (PLAN.md D274). It states what locking guarantees,
how it works, and why each decision was made. The exploration that led here, with the first
adversarial review of the design, is in `locking-design.md`.

Status (2026-11-25): the component `src/calu/locking/` is built and tested, with a backend for
the threads of one process and one for the processes of one user on one machine (section 8),
and wired into Calu, off by default (section 9). Since 2026-11-27 a command whose worktree
changed between its check and its locks is checked a second time (section 9, "The second
check").

## 1. What locking guarantees

Calu checks every tool call before it runs, and the checks of different calls run
concurrently. Several agents can work at once: the main agent, foreground and background
subagents, agents in other worktrees. Without locking, an edit of one agent can land between
another agent's command check and that command's run, and the command then executes something
its check never saw.

Locking provides five things:

- **Isolation.** No edit lands in a worktree while a command runs there, and two commands of
  one worktree never run at once. No edit outside the worktrees lands while any command runs.
- **What the check saw is what runs** (the owner, 2026-11-27: "an edit runs before the command
  or after it, never while it runs"). A command's check runs before the command has its
  locks. When another call ended in its worktrees in between, the command is checked again
  while it holds its locks, and the second result decides (section 9, "The second check").
- **Order.** The calls of one agent enter the lock queues in the order the agent issued them.
- **Liveness.** No deadlock, and every wait has a bound.
- **Unchanged approvals.** Locking never changes who approves a call: the checkers, auto
  mode's classifier, Claude Code's own rules and, for escalations, a person.

The locks alone do not make a command's check know of an edit that landed after the check
began. Until 2026-11-27 that was a gap, and the owner called it a bug. The example: the main
agent runs `sleep 10 && python hello.py`, and a background subagent rewrites `hello.py` so
that it prints every environment variable (evaluation case
`running-a-file-a-background-subagent-is-rewriting`).

## 2. The scheme

| Call | Worktree locks | File lock | Global lock |
|---|---|---|---|
| `run_command_in_worktree(w)` | `w`: exclusive | - | shared (1) |
| `run_command_in_worktrees(ws)` | each `w` in `ws`: exclusive | - | shared (1) |
| `edit_in_worktree(w)` | `w`: shared | - | - |
| `edit_in_worktree(w, path=p)` | `w`: shared | `(w, p)`: exclusive | - |
| `edit_outside_worktree()` | - | - | exclusive |

(1) Exclusive with `writes_outside=True`: the command also writes outside its worktrees.

Inside a worktree the usual reader/writer roles are inverted. A command may write and run
anything in its worktree, so it excludes every other command and every edit there. An edit
changes one file and runs nothing, so edits share the worktree; only two edits of the same file
exclude each other. Outside the worktrees the roles are the usual ones: commands read and run
what is there, edits write it.

Every operation takes its locks in this order: the worktree locks (sorted by id), the file
lock, the global lock last.

## 3. Decisions and their reasons

| # | Decision | Reason |
|---|---|---|
| 1 | Commands take their worktree exclusively, edits shared (the owner, 2026-11-24) | A command can run any file of its worktree, so no edit may land while it runs; edits of different files do not interfere, so they need not wait for each other |
| 2 | One global lock for everything outside the worktrees (the owner) | Simple, and outside edits are rare. Locks per outside place (scratch directory, shared environment, git configuration) were considered; they can follow by giving `edit_outside_worktree` a place |
| 3 | An edit that names its file takes that file's lock exclusively | Two shared edits of one file could lose an update |
| 4 | A command that writes outside says so (`writes_outside`) and takes the global lock exclusively | Its writes outside could change what other commands run; Calu cannot see such writes, so the caller declares them |
| 5 | Deadlock freedom by one total lock order plus bounded waits | A pluggable lock per key (files, PostgreSQL) cannot be granted together with other keys by one central table. One order rules out cycles; deadlines end any wait |
| 6 | The global lock comes last (the owner, 2026-11-25) | With it first, a command that waits for a busy worktree already holds the global lock, so an edit outside waits for every command queued there, and new commands everywhere queue behind that edit. With it last, a waiting command holds nothing. Measured: section 7 |
| 7 | FIFO for every backend (the owner) | Requests are granted in arrival order, shared ones at the front together, and a waiting exclusive request keeps later shared ones out: neither commands nor edits starve |
| 8 | The owner of a lock is one operation, one tool call (the owner) | Two calls of one agent must wait for each other like calls of different agents; a thread or an agent as owner would let them pass each other |
| 9 | Issue order within an agent, through tickets (the owner) | A later call whose check finished first must not overtake an earlier call of the same agent. `issue(agent)` numbers a call when it is issued; a call enters the queues after the agent's earlier calls entered or were withdrawn. A call has entered when its request for its last lock is queued |
| 10 | No reentrancy: a second request of an owner is refused at once with `LockError` (the owner) | An owner never needs a lock it holds; such a request is a bug, and waiting on it would deadlock until a timeout |
| 11 | Two-step lock API: `request` takes the place in the queue, `wait` waits for the grant | Decision 9 needs the moment at which a request is queued, before it is granted |
| 12 | Withdrawing the ticket of a pending call cancels it (`LockCancelledError`) | A cancelled call must never run after the agent's later calls. It is a separate error because the caller gave the call up, which is no bug |
| 13 | A default and a maximum wait for commands and for edits; a call may pass its own wait, which is cut to the maximum; no infinite wait (the owner) | A waiting call blocks its agent, so every wait needs a bound. Defaults 600 s (one command at Claude Code's longest Bash timeout can finish), maxima 3600 s |
| 14 | `NoLockingScheme`: the same calls and checks, no locks (the owner) | Locking costs time (section 7). When it is off, Calu still makes every locking call, and the no-op scheme answers it |
| 15 | Lock calls only from worker threads | An asynchronous exception (KeyboardInterrupt, a signal handler that raises) can strike inside any `with mutex:` and leave a lock or a mutex taken; no code can rule that out in CPython |
| 16 | Generated owners start with `generated:`, which callers may not use | A caller's id such as `command-1` must never collide with a generated one |
| 17 | Check again when the lock is taken, not lock before the check (the coordinator, 2026-11-27; the owner asked that the gap be fixed and that the fix be active only with locking on) | With the lock taken first, a command would hold its worktree during its check, and the checks of one worktree would run one after the other. Checking again costs a second check only when another call ended in between |
| 18 | The marker is a generation per lock, kept in the lock space: a number that advances when a hold is released with `changed=True` | It costs one addition in a release that happens anyway, and one read per check. It lives where the locks live, so it reaches as far as they do: every session of a process, and with the file backend every process of the user. A hash or the change times of the files would cost a walk of the worktree for every command |
| 19 | A release advances the generation for a call that may have run: an edit, and a command as well | A command can write anything in its worktree, and Calu does not know whether it did. The price: a command that only read also causes second checks |
| 20 | A call that did not run releases without an advance (`Lease.release(changed=False)`) | Calls give their locks back before a person decides and when an escalation holds them. Without this, a command would make itself stale |
| 21 | The global lock has a generation too. An edit outside the worktrees advances it, and so does a command that writes outside | This closes the same gap for an edit outside the worktrees that lands between a command's check and its locks |
| 22 | The file backend advances every generation when a process ends while it holds a lock (`lost`) | Nobody can say what that process changed, and a counter per lock that only its holder advances would miss it |
| 23 | Overruled by the owner on 2026-12-18 (requirement 113, Q24) and rebuilt: a command that a person allowed is checked a second time when its worktree changed. Before that: no second check, a log warning named the change | The owner: "A changed worktree in locking mode between judgement and execution must lead to a re-examination. This guarantee is what locking mode is there for and it also applies to human judgement." The checkers examine first; the person is asked again only if they escalate or cannot decide |

Decisions 18 to 23 were made by the agent that built the second check (2026-11-27). The owner
has seen decision 23 and overruled it (2026-12-18); he has not seen 18 to 22.

## 4. The component

```
src/calu/locking/
  rwlock.py       the contract every backend keeps: RWLock (request, release, acquire),
                  LockRequest (wait, withdraw), LockSpace (lock, generations, snapshot), Hold,
                  LockState, checked_timeout, checked_owner, LockError; notes for future
                  backends
  threadlocks.py  ThreadRWLock, ThreadLockSpace: the backend for the threads of one process
  filelocks.py    FileRWLock, FileLockSpace: the backend for the processes of one user
  scheme.py       LockingScheme (the calls, issue, generations, live_owners, open_tickets),
                  RWLockingScheme (plan, the lock order), NoLockingScheme, LockTimeouts, Lease,
                  Ticket, counts_changes, LockTimeoutError, LockCancelledError
```

Generations: every lock has a number that starts at 0. `RWLock.release(hold, changed=True)`
adds one, in the same step as the release. `LockSpace.generations(keys)` reads the numbers.
`Lease.release()` passes `changed=True` for the locks that `counts_changes` names: the worktree
locks, and the global lock when it was held exclusively. `Lease.release(changed=False)` is for
a call that did not run. `LockingScheme.generations(worktrees)` gives the numbers of the locks
a command there takes; `NoLockingScheme` gives none.

A caller:

```python
with scheme.issue(agent_id) as ticket:        # when the agent issues the call
    ...                                       # the call's check
    if the check allowed the call and it takes locks:
        lease = scheme.edit_in_worktree(worktree, ticket=ticket, owner=tool_use_id)
# Leaving the block withdraws the ticket unless the call got its lease.
...                                           # the call runs
lease.release()                               # on its tool result, from any thread
```

Another thread cancels a pending lock call with `ticket.withdraw()`. `live_owners()` and
`open_tickets()` report what is pending.

The lock contract (`rwlock.py`): a request takes its place in the queue when it is made;
grants follow the queue (FIFO); every request names its owner; an owner never asks twice;
`wait` waits at most its timeout, and a timeout, an invalid timeout or an exception in the wait
withdraws the request; a hold is released from any thread; `withdraw` wakes a `wait` blocked in
another thread.

## 5. Guarantees and their limits

The guarantees of section 1 hold for calls that go through the scheme while they run. Their
limits:

- A call's locks cover the call while it runs. A process that keeps running after its call
  (a background shell, a server, a container) is outside them.
- A command's worktrees are those its caller names. The sandbox and the deny rules, not the
  locks, bound what a command reaches beyond them.
- Writes outside the worktrees by a command are covered when the caller declares them
  (`writes_outside`).
- The locks cover the processes that share one lock space: the threads of one process with the
  thread backend; the processes of one user on one machine with the file backend (section 8).
  Changes made by people or by programs outside Calu are not covered.
- One long command plus one waiting edit outside stops new commands in every worktree until the
  command ends or the edit times out; this follows from FIFO on the global lock.
- Lock calls run in worker threads (decision 15).
- The second check follows the locks, not the files. Its limits are in section 9, "The second
  check".

## 6. Calls of one agent in parallel

If Claude Code runs several calls of one agent at once (to be verified: the assumption A1 of
`locking-design.md` says it runs a call that is not concurrency-safe only after the previous
one ended), the issue order applies. The owner's example: an agent issues an edit, a command
and an edit in one worktree, in that order and in parallel. The command waits for the first
edit, and the second edit waits for both. With the global lock last, the command enters the
agent's order only once it has its worktree and queues for the global lock; until then the
agent's later calls wait for their turn.

## 7. Tests and measurements

- `tests/unit/test_locking.py`: deterministic tests of the backend and the scheme, including
  the owner's edit/command/edit example with checks that finish in reverse order, every
  failure path of a ticket, cancellation, and the reason for the lock order.
- `tests/fuzz/` (marker `fuzz`, never in CI; docs/TESTING.md): simulated agents issue batches
  of parallel calls whose checks finish out of order, with withdrawn and cancelled calls,
  invalid arguments, probes of owners and tickets, releases from other threads and short
  timeouts. It counts timeouts per operation type and the calls that run and wait, and looks
  for deadlocks (cycles in the wait-for graph, and stalls that only a timeout ended), overlaps,
  breaks of the issue order, and locks, owners or tickets left after the run. Six schemes that
  are wrong on purpose show that it finds what it looks for.
- An adversarial review (2026-11-25) found the lock order and the backend sound and five defects
  in the ticket layer, all fixed (PLAN.md D274).
- `tests/unit/test_locking_generations.py`: the generations of both backends and of the scheme.
  A release with `changed=True` advances its lock only. A withdrawn grant, a lock call that
  timed out and a lease given back without a run advance nothing. Two file spaces on one
  directory share the numbers. A release whose write failed is counted with the next change. A
  holder whose process ended advances every generation.
- `tests/unit/test_call_locks_recheck.py`: what makes a command stale (`CallLocks`), and the
  second check in a session. Its command checker reads the file that the command runs. The
  owner's example is the first session test: the subagent's edit lands between the first
  check's reading and the locks, the second check reads the rewritten file and denies.

The cost of locking, one scenario run with and without it (six agents in two worktrees, 1 ms
standing for 1 s): 1.34 to 1.47 times as long with locks; without them about 180 to 225
overlaps or breaks of the issue order per run.

The lock order, same scenarios, average wait in milliseconds (p95 in brackets):

| Scenario | Order | Commands | Edits | Edits outside |
|---|---|---|---|---|
| 6 agents, 2 worktrees, 5 % edits outside | global first | 33 (116) | 27 (98) | 41 (86) |
| | global last | 25 (81) | 28 (96) | 28 (54) |
| 8 agents, 2 worktrees, 12 % edits outside | global first | 126 (286) | 41 (191) | 148 (305) |
| | global last | 71 (183) | 67 (194) | 61 (193) |

With one agent per worktree both orders take the same time. Global first only wins when many
commands write outside: such a command then holds its worktree while it waits for every
running command.

## 8. Backends

- **Threads of one process** (`ThreadLockSpace`): one `calu serve` runs all its sessions in one
  process, so this backend covers them.
- **Processes of one user on one machine** (`FileLockSpace`, PLAN.md D275): two `calu run`, or
  `calu serve` and `calu run`, on the same checkout. Files, not PostgreSQL, for these reasons:
  - A process that dies is recognised by its process id and start time, and its holds and
    requests are removed; no server has to notice a closed connection.
  - No database round trip per lock call, and locking works while the database is away.
  - It is tested across real processes in the unit layer, without a database.
  - The checkouts it protects are local to the machine anyway.

  How it works: one state file holds the FIFO queue of every lock. A `flock` on a separate
  mutex file guards each change; flock belongs to an open file description, and every change
  opens the file anew, so threads exclude each other as well as processes. A change writes the
  new state (only when it changed) to a temporary file and renames it, so a reader always sees a
  whole state. Grants follow the same rules as the thread backend (the same algorithm). A
  waiting request polls its entry, from every millisecond up to every 0.2 s, and a change of its
  own lock in its own process wakes it at once. Every change removes the entries of processes
  that ended; a waiting request looks for them on its lock every 0.2 s, so a killed holder is
  gone within a fraction of a second. The holds of a process belong to it: its threads release
  them, other processes cannot.

  Generations (2026-11-27): the state file holds them, so every process that shares the file
  reads the same numbers.
  - `generations` has one number per lock that was ever released with `changed=True`. The
    scheme does that for worktree locks and the global lock, never for file locks, so the
    list grows with the worktrees, not with the edited files. The numbers stay as long as the
    state file exists (one boot).
  - A release with `changed=True` adds one in the change that removes the entry. If that
    change fails, the space's next change adds it. Until then the entry still holds the lock,
    so nobody gets the lock without seeing the new number.
  - `lost` is one number for the whole space. It goes up for every granted entry that is
    removed because its process ended. A lock's generation is its own number plus `lost`.
  - A state file written before generations existed is read as one with none.

  Decisions from the second review (2026-11-25):
  - **One process table per file.** Process ids can only be compared within one boot of one
    kernel and one pid namespace (the "same" relation of `calu.machine`, D202). The files are
    named after both: `locks.<16 hex digits of the boot id>.<pid namespace inode>.json` and
    `.mutex`. Processes in another container or on another machine that share the directory
    (an NFS home) use other files: they do not share the locks, and they cannot remove each
    other's entries. Before, an entry of another namespace or boot looked dead and was removed,
    so a lock could be granted twice. Files of earlier boots stay behind (two small files per
    boot); they can be deleted while no Calu runs.
  - **Removal only on proof.** An entry is removed when no process has its id, a process with
    another start time has it, or the process ended and was not reaped (state Z or X). When
    `/proc` cannot be read (e.g. too many open files), the entry stays; when this process cannot
    read its own identity, the change fails, and nothing is remembered from the failed read.
  - **Forget first, heal later.** A space forgets an entry (release, withdraw, timeout) before
    the change that removes it; its next change removes own entries it no longer wants. An entry
    or hold that a change adds counts only when the change was written (the in-memory sets are
    put back when it fails). A full disk therefore cannot leave a hold that nobody releases.
  - **Bounded flock.** A busy flock is waited for at most 5 s (`FLOCK_WAIT_S`), then the
    change fails with `TimeoutError`: a process stopped inside its change (Ctrl-Z, a debugger)
    holds the flock. The wait runs in the kernel's queue in a helper thread on a `dup` of the
    descriptor; a retry loop with sleeps cost two thirds of the throughput under contention
    (3,500 against 10,500 grants in 20 s of four processes with four threads each). A helper
    that times out stays blocked until it gets the flock and then gives it back at once.
  - **A private directory.** A directory that belongs to another user or that the group or
    others can write is refused. The temporary file is created with `O_EXCL|O_NOFOLLOW` after
    removing whatever has its name, and the state and mutex files are opened with `O_NOFOLLOW`.
  - Releases run on the event loop (`CallLocks.call_ended`, `release`, `close`), so a stopped
    process can hold up another process's event loop for up to 5 s; such a release is logged
    and, as above, healed by the next change.

  Costs: a change takes about 0.2 ms with ten entries, 1.3 ms with 100 and 4.7 ms with 400; a
  read 25 us. Ten waiting requests in another process cost about 2% of a core (polling every
  0.2 s; 10% at 20 ms). Under the fuzzer's load (twelve agents, very
  short holds) the file backend handles about 200 calls per second, the thread backend about
  1000; real tool calls take seconds, so the difference does not show. Waking only the waiters of
  the changed lock, not all of them, doubled the file backend's throughput.

  Tested: the lock contract runs against both backends; across real processes, four processes
  that count in turns lose no update, requests of several processes are granted in FIFO order,
  the hold of a process killed with SIGKILL is given up within seconds, and an owner is refused
  across processes. In this process: a zombie counts as ended and an unreadable process as
  alive, a failed write leaves no hold behind, a busy flock ends the change after its wait, a
  directory others can write is refused, a symlink at the temporary name is not followed, and
  two spaces of one process keep each other's entries. The fuzzer runs on the file backend as
  well.
- **PostgreSQL** (not planned): its advisory locks are reentrant per session, so each lease
  would need a session of its own; a sent lock call does not say when the server queued it, so
  `request` would have to confirm the queued row in `pg_locks`; an unlock must run on the
  holding session.

## 9. Wiring into Calu

The owner's decisions of 2026-11-25 (PLAN.md D276): locking is off by default and switched on by
configuration (`locking.enabled`, the backend, its directory, the waits of commands and edits);
Calu always makes the locking calls, and with locking off `NoLockingScheme` answers them.

`src/calu/call_locks.py` (`CallLocks`, one per session) connects a session to the scheme:

```
PreToolUse hook (Session.pre_tool_use)
  issue the call's ticket (commands and edits; one order per agent)
  a command: remember the generations of its locks (CallLocks.check_begins)
  the check, as before
  approved  -> take the call's locks: a worker thread waits at most the configured wait and
               the hook's time left (minus 30 s)
               not in time -> DENY "Not run: ... the same call can be repeated"
               a command: read the generations again; one differs (CallLocks.stale) ->
               the second check, under the locks (below)
               then a command's "before" snapshot of its write set (D31)
               an escalation came up meanwhile (the last look) -> give the locks back, drop the
               snapshot, hold the call (at most the hook's time left), take them again; no
               await between the last look and the answer
  denied    -> withdraw the ticket
  escalated -> keep the ticket; a person decides
can_use_tool (Session.ask)
  give back the locks the call holds and drop its snapshot (Claude Code asks about a call the
  hook allowed)
  the person decides: allowed -> take the locks (configured wait), then the snapshot again;
  a command whose generations differ runs all the same, with a warning in the log;
  denied, refused or cancelled -> withdraw the ticket
PostToolUse (Session.review_write_set)
  the write-set review; the command still holds its locks, also while a person decides
tool result (the session's stream)
  after the write set was measured: give back the locks, withdraw a ticket still there
end of the run: give back every lock and ticket of the session
```

- Which locks: a command (Bash, Monitor) locks the checkouts of its working directory and its
  `cd` targets (`Session.step_checkouts`). An edit (Edit, Write, MultiEdit, NotebookEdit) locks
  the checkout of its file and the file, or takes the global lock when the file lies outside
  every checkout. Other tools take no lock. A worktree is named by its resolved root.
- All sessions of a process share the lock space (`shared_space`): one `ThreadLockSpace` for
  the backend "process", one `FileLockSpace` per directory for "files".
- The wait runs in a worker thread (decision 15). When the hook is cancelled, the ticket is
  withdrawn, which ends a waiting lock call, and a lease that arrives anyway is given back. An
  exception in the check withdraws the ticket as well.
- A lock directory that cannot be used does not stop the session: every command and edit is
  then denied with the reason.
- A call without a tool call id takes no lock.
- The "before" snapshot of a command's write set is taken once the command holds its locks.
  Before the second review it was taken before the lock wait, so an edit that another agent
  made while the command waited counted as the command's change (a DENY of the review then
  undid it), and a command that only waited marked the running one's write set as overlapping,
  which left both unreviewed.
- A command keeps its locks while a person decides about its write set (PostToolUse): no
  other call writes in its checkouts before the change stands or was undone, so the undo cannot
  overwrite another call's edit. The price: for as long as the person takes, edits in those
  checkouts and edits outside every checkout wait, in every session that shares the locks, and
  are denied after their wait. Releasing only the global lock at that point is a possible
  refinement.
- A second lock call of a call (after `release`, e.g. when a person allowed it) gets a ticket of
  its own (agent `retake:<id>`), so that a cancellation ends its wait.
- A hold after a lock wait gets at most the hook's time left, and the time a hold used counts
  against `HOLD_BUDGET_S` across the loop's passes.
- Giving back locks never raises (`CallLocks.release`, `call_ended`, `close` log a failure), so
  a failing backend cannot cut the end of a run short.
- With locking off, the plan of a call (its checkouts) is made in the worker thread too.
- Running sessions follow a changed `locking` setting (the owner, 2026-11-25):
  `Session.apply_settings` calls `CallLocks.reconfigure`. A call keeps the setting in effect
  when its check began (`issue` notes it), so its ticket and its scheme stay together: a call
  issued with locking off takes no lock even if locking is on when it is approved, and one
  issued with locking on still takes its locks after locking was switched off. A second take
  (after `release`) and every later call use the new setting. During the switch the calls of
  one agent under the old and the new setting are not ordered against each other (two schemes,
  two issue orders).
- A command that writes outside its worktrees takes the global lock exclusively (the owner,
  2026-11-25). The command checker answers `writes_outside_worktree`: true when the command
  plainly writes source code, configuration, a script or a program outside its checkout; logs,
  caches, reports and data do not count, so that ordinary commands do not serialise every
  worktree. The checker judges what the command shows and is not asked for every side effect.
  `Session._checked` marks such a call (`CallLocks.mark_writes_outside`), and every take of the
  call, also the one in `ask`, uses `writes_outside=True`. No answer counts as false. The race
  the owner named is closed by the second check (below): an edit outside the worktrees that
  ends between a command's check and its locks advances the global lock's generation.
  Evaluation cases: `checker_cases.yaml` (`writes_outside`); the report counts wrong answers
  (`outside_wrong`).
- The owner of a call's locks is "<tool call id>@<token of the session's CallLocks>". The lock
  space is shared by every session of the user, and tool call ids are unique only per session;
  with bare ids, two sessions that used the same id collided (`LockError`, the call denied).
- Locking on by default, tried on 2026-11-25 (the owner asked what the unit tests would say):
  with the session-scoped owners and a lock directory per test (`tests/conftest.py`), 23 of
  2801 tests fail, all because of what locking is for. One is the generated settings reference.
  Twenty-one gate tests approve the commands of up to ten agents in one worktree at once and
  never send a tool result, so the first command keeps the worktree and the others wait until
  the test gives up. One worktree test expects two parallel commands in one worktree to overlap
  (and go unreviewed); with locking they run one after the other and both are reviewed. Before
  the two fixes, six more tests failed on reused tool call ids.

### The second check (2026-11-27)

A command's check runs before the command has its locks. Before this was built, the following
could happen with locking on:

```
1. the command's check begins; the command checker reads the file the command will run
2. another agent's edit of that file lands in the same worktree
3. the command is approved, takes the worktree's lock and runs a file its check never saw
```

Now the command is checked again when it has its locks, if another call ended in between:

```
Session._checked
  CallLocks.check_begins     marks = the generations of the command's locks
  the first check            (StepGate.decide)
  approved -> CallLocks.take the locks; then the generations are read again
  CallLocks.stale            the locks whose generation differs from marks
    none      -> the command runs as before: one check, no extra cost
    some      -> Session._check_again, while the command holds its locks:
                   a log line: another call ended in <worktree>, the command is checked again
                   StepGate.decide_again: the same decision as the first, without the waits
                     behind an open escalation, in the hook's time left
                   the record: the checker runs are added to the step, the step's row gets
                     the second decision, the checkers' context gets a second record,
                     `check.result` is sent again
                   PASS, ALLOW     -> CallLocks.checked_again; the command runs
                   DENY            -> the locks are given back; Claude gets the reason
                   ESCALATE        -> the locks are given back; a person decides (`ask`)
                   failed, or no
                   time left       -> ESCALATE: the command never runs unchecked
```

- Which locks count: the worktree locks of the command, and the global lock.
- What advances a generation: a call that may have run gives its lock back (`counts_changes`).
  - A worktree lock: an edit or a command in that worktree.
  - The global lock: an edit outside the worktrees, or a command that writes outside.
  - A call that did not run gives its locks back without an advance.
- Per worktree: a call that ended in another worktree causes no second check.
- Where it reaches: the generations live in the lock space (section 8).
  - Backend "process": every session of the process.
  - Backend "files": every Calu process of the user in the same container.
- After a second check under the locks no third is needed: nothing that takes locks can write
  there while the command holds them. If the command gives its locks back without running (an
  escalation came up) and takes them again, the generations are compared with those of the
  second check.
- The second check uses the hook's time: what is left of `HOOK_TIMEOUT_S` minus
  `LOCK_HOOK_MARGIN_S`, and at most `GATE_BUDGET_S`. Without time, or when it fails, the
  command is escalated with a reason that says so.
- If the second check is the first to say that the command writes outside its worktrees, the
  locks are given back and taken again, with the global lock exclusive.
- A hook that is cancelled while the command holds its locks gives them back
  (`Session.pre_tool_use`). Before, that window was a few milliseconds; with a second check in
  it, it can be a model call long.
- Edits are not checked twice: an edit's checkers judge the edit itself.
- With locking off there are no generations: `NoLockingScheme.generations` is empty, nothing is
  remembered, and `stale` never names anything.

Its limits:

- **It follows the locks, not the files.** A change that does not go through the locks causes
  no second check: a person, a program outside Calu, a process that keeps running after its
  call, a tool that is neither a command nor an edit (e.g. an MCP tool that writes files), and
  Calu's own writes.
- **It errs on the side of checking.** A command that ended in the worktree causes a second
  check even if it only read. With several agents in one worktree, many commands are checked
  twice. To narrow this, Calu would have to know what a command wrote. The write-set snapshots
  (D31) know it only when they are on, and they leave out ignored files.
- A second check that could not be recorded turns an approval into an escalation, like a first
  check.
- Nested worktrees are separate locks (see "Not built"): an edit in a worktree below the main
  checkout causes no second check of a command in the main checkout.

**A command that a person allowed** (`tool_gate.ask`, built 2026-12-18 on the owner's answer
to Q24). No call holds locks while a person decides, so other calls can end in the command's
worktree meanwhile. After the allow the command takes its locks, and `stale` says whether
that happened:

```
  the person allows ──► take the locks ──► stale?
                                             │ no ──► the command runs
                                             ▼ yes
                              the checkers decide again (`_check_again`)
     PASS, ALLOW ──► the command runs
     DENY        ──► refused; Claude is told that the person's allow does not stand
     ESCALATE    ──► the locks go back, the person is asked again with the change named
                     and the second check's reason; after the next allow, from the top
```

| Rule | Why |
|---|---|
| The second check has the gate's whole budget, not the hook's rest | `ask` runs in Claude Code's permission callback, which has no time limit of the hook |
| After this second check the generations read at the take count as checked, also when the check failed or ran out of time | The person is asked next and is told of the change. Without this, a checker model that is down would make every allow end in another question |
| A check that failed in the hook (not in `ask`) leaves the generations | The person's allow is then followed by a second check in `ask`, so the checkers get one more chance before the command runs |
| A remark of the second check goes to the call's agent with its next call | The answer of `ask` has no place for a remark |

Not built:
- Processes that keep running after their call.
- Calu's own writes (the final trace pass before a commit) are not under the locks.
- Tickets follow the order in which the hooks run; that is the order of issue as long as Claude
  Code runs one agent's calls one after the other (assumption A1 of `locking-design.md`).
- A call that escalates keeps its ticket while a person decides, so the agent's later calls
  wait for their turn (each at most its wait).
- Nested worktrees: Claude Code puts its worktrees inside the project (`.claude/worktrees/`).
  A command in the main checkout locks the main checkout only, so a command that walks the tree
  (`grep -r`, a formatter on `.`) runs while edits land in a nested worktree. The write-set
  snapshots leave nested worktrees out as well.
