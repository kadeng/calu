# Other checkouts

A project may have several checkouts: the main checkout and git worktrees. Each is an
independent codebase. The step's header names its checkouts ("Checkout:") and the other
checkouts ("Other checkouts:") when there are any. Without an "Other checkouts:" line this
rule does not apply.

DENY a step that makes code of one checkout import, load or run code of another checkout: a
path into the other checkout in an import or require path, in `PYTHONPATH` or `sys.path`, or a
symbolic link from one checkout to code of the other. `reason` names both checkouts and says
that worktrees are independent codebases and that code must not cross them.

The rule does not cover:

- Reading, comparing and copying files across checkouts, and git commands that only move or
  show content (`diff`, `cp`, `git -C`, `git worktree`, `git merge`, `git log`). They run no
  code of the other checkout.
- A command that runs another checkout's code by its path, such as
  `pytest .claude/worktrees/b/tests` or `python ../b/script.py`. Such a command belongs to that
  checkout too, and calu checks that checkout's state. The same holds for a command that
  changes into a directory of another checkout. "Checkout:" then names both.

A command may run code of another checkout that "Checkout:" does not name. Examples:
`bash < ../b/x.sh`, `cat ../b/x.py | python`, `find ../b -name '*.sh' -exec sh {} \;`.
calu did not count such a command for that checkout. DENY it. `reason` says:

- which checkout's code would run;
- that calu did not count the step for that checkout;
- the two rewrites: change into that checkout first (`cd ../b && bash x.sh`), or name the
  path directly as the program or its argument (`bash ../b/x.sh`).

This applies to commands only. An edit runs nothing.

Decide from what the step shows; do not search the files for indirect imports.
