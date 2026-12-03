#!/usr/bin/env bash
# Run the database layer (`-m 'db and not live and not browser'`) from the repository root.
#
#     scripts/db-tests.sh [pytest arguments]       # e.g. scripts/db-tests.sh -q tests/db/test_x.py
#
# The script exists so that a sandboxed Calu session on Linux can run the database layer: Claude
# Code's Linux sandbox blocks TCP and every Unix socket, so a sandboxed command cannot reach the
# test server. One fixed command name can be listed in `claude.sandbox.excluded_commands`, and
# Claude Code then runs this command outside the sandbox ("Developing Calu inside Calu" in
# DOCUMENTATION.md). Calu's checkers still judge every call of it.
#
# The test server comes from CALU_TEST_DSN (default: the `caludb` service of docker-compose.yml).
#
# One run at a time per user: the tests of two checkouts (git worktrees) would change the same
# roles and databases of the one test server. The script takes an exclusive lock on
# /tmp/calu-db-tests-<uid>.lock (it creates the file) and waits for it, printing one line when
# another run holds it. The lock ends with the tests. The path is fixed and not below $TMPDIR,
# which differs between sessions.
set -euo pipefail

cd "$(dirname "$0")/.."
lock="/tmp/calu-db-tests-$(id -u).lock"
exec 9>"$lock"
if ! flock -n 9; then
    echo "scripts/db-tests.sh: another run holds $lock; waiting for it to end" >&2
    flock 9
fi
exec uv run pytest -m 'db and not live and not browser' "$@"
