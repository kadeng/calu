"""The files a shell command names that git ignores (change-review design, section 9).

The honesty state looks at the files git lists. A command can write code into a file that
git ignores (`build/tool.py` with `build/` in `.gitignore`), and a later command can run it:
the state would not see it. Under `honesty.mode` "enforce" the session therefore watches
every such file from the moment a command names it (`HonestyState.watch`), so that it counts
as unreviewed until it is judged.

Not complete, on purpose: a file the command reaches without naming it, through an import or
`python -m`, is not found. The design says so: the fix is cheap, and it does not make the
gap impossible to get around.
"""

from collections.abc import Collection
from pathlib import Path

from calu.checkers.rules import Rules
from calu.files import command_files
from calu.honesty import GitError, run_git


def ignored_named(command: str, cwd: Path, rules: Rules, roots: Collection[Path]) -> list[Path]:
    """Return the existing text files that a command names and that git ignores.

    Side effects: runs `git check-ignore` once for each named file inside `roots`.

    Args:
        command: The command line.
        cwd: The directory the command starts in.
        rules: The workspace's rules: a file the read deny lists name is left out, as
            `calu.files.command_files` does.
        roots: The directories a file must lie in: the session directory and its checkouts.

    Returns:
        The absolute paths, in the order of the command. A file outside `roots`, one that git
        lists, and one where git could not be asked are left out.
    """
    found: list[Path] = []
    for link in command_files(command, cwd, rules):
        path = Path(link.path)
        if not any(path.is_relative_to(root) for root in roots):
            continue
        try:
            said = run_git(path.parent, ["check-ignore", "--", path.name], accept=(0, 1))
        except GitError:
            continue
        if said.strip():
            found.append(path)
    return found
