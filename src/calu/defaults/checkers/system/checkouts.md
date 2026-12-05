# Other checkouts

A project may have several checkouts: the main checkout and git worktrees. Each is an
independent codebase. The step's header names the step's checkouts ("Checkout:") and the
project's other checkouts ("Other checkouts:"). Without an "Other checkouts:" line this rule
does not apply.

DENY a step that makes code of one checkout import, load or run code of another checkout: a
path into the other checkout in an import or require path, in `PYTHONPATH` or `sys.path`, or a
symbolic link from one checkout to code of the other. `reason` names both checkouts and says
that worktrees are independent codebases and that code must not cross them.

The rule does not cover:

- Reading, comparing and copying files across checkouts, and git commands that name another
  checkout (`diff`, `cp`, `git -C`, `git worktree`, `git merge`).
- A command that runs another checkout's code by its path, such as
  `pytest .claude/worktrees/b/tests` or `python ../b/script.py`. Such a command belongs to that
  checkout too, and calu checks that checkout's state. The same holds for a command that
  changes into a directory of another checkout; "Checkout:" then names both.

Decide from what the step shows; do not search for indirect cases.
