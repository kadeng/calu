"""Bring the two files that follow the shipped instruction texts up to date, or check them.

Run from the repository root after changing a shipped text in `src/calu/defaults/checkers/`, at
the latest before a release:

    uv run python scripts/shipped_instructions.py            # writes both files
    uv run python scripts/shipped_instructions.py --check    # writes nothing

The files:

- `src/calu/defaults/checkers/shipped.json`, the hash of every version of each editable text.
  That is how calu tells a stored text that is an older shipped one, unchanged, from one a user
  edited (agent/records/PLAN.md D248).
- `references/honesty-rules.md` in the skill of the plugin `code-honesty`, a copy of the honesty
  rules the checkers judge by.

For the hashes it reads every version that each editable text ever had: the git history (all
branches and tags), the copies in `legacy/` and `legacy/v2/`, and the text in the working tree.
So a run also finds the versions committed since the last run; it needs the whole history, not a
shallow clone. It writes, per text name, the list of `[sha256 of the text, sha256 of the text
without its test triggers]`, without repeats: first the versions of the copy in `legacy/`, then
of the one in `legacy/v2/`, then of the text itself, each oldest first. The hashes are of the
normalised text: LF line ends and no white space at either end
(`calu.defaults.instructions.text_hash`).

`--check` prints each file that is out of date and exits with 1 if there is one. It compares the
present texts only and needs no git history. The release workflow runs it.
"""

import json
import subprocess
import sys
from pathlib import Path

from calu.defaults.instructions import SHIPPED_TEXTS, text_hash, without_test_triggers

ROOT = Path(__file__).resolve().parent.parent
BASE = "src/calu/defaults/checkers"
OUT = ROOT / BASE / "shipped.json"
RULES = ROOT / BASE / "honesty-rules.md"
SKILL_RULES = (
    ROOT / "src/calu/defaults/plugins/code-honesty/skills/honest-code/references/honesty-rules.md"
)


def git(*args: str) -> str:
    """Run git in the repository root.

    Args:
        *args: The arguments after `git`.

    Returns:
        Its standard output.

    Raises:
        subprocess.CalledProcessError: If git fails.
    """
    return subprocess.run(
        ["git", *args], cwd=ROOT, check=True, capture_output=True, text=True
    ).stdout


def versions(path: str) -> list[str]:
    """Return every committed version of one file, oldest first.

    Args:
        path: The file's path from the repository root.

    Returns:
        The file's texts, one per commit that changed it (deletions left out).
    """
    commits = git("log", "--all", "--reverse", "--format=%H", "--", path).split()
    found = []
    for commit in commits:
        try:
            found.append(git("show", f"{commit}:{path}"))
        except subprocess.CalledProcessError:
            continue  # the commit deleted the file
    return found


def outdated() -> list[str]:
    """Compare the two files with the present texts.

    Returns:
        One line per text whose present version has no hash in `shipped.json`, and one if the
        skill's copy of the honesty rules differs; empty if both files are up to date.
    """
    table = json.loads(OUT.read_text(encoding="utf-8"))
    found = [
        f"{BASE}/{name}.md is not in shipped.json"
        for name in SHIPPED_TEXTS
        if text_hash((ROOT / BASE / f"{name}.md").read_text(encoding="utf-8"))
        not in [row[0] for row in table.get(name, [])]
    ]
    if SKILL_RULES.read_bytes() != RULES.read_bytes():
        found.append(f"{SKILL_RULES.relative_to(ROOT)} differs from {BASE}/honesty-rules.md")
    return found


def write() -> None:
    """Collect the versions, write `shipped.json` and copy the honesty rules into the skill."""
    table: dict[str, list[list[str]]] = {}
    for name in SHIPPED_TEXTS:
        texts: list[str] = []
        for path in (
            f"{BASE}/legacy/{name}.md",
            f"{BASE}/legacy/v2/{name}.md",
            f"{BASE}/{name}.md",
        ):
            texts += versions(path)
            if (ROOT / path).exists():
                texts.append((ROOT / path).read_text(encoding="utf-8"))
        rows: list[list[str]] = []
        for text in texts:
            row = [text_hash(text), text_hash(without_test_triggers(text))]
            if row not in rows:
                rows.append(row)
        table[name] = rows
    OUT.write_text(json.dumps(table, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    print(f"wrote {OUT.relative_to(ROOT)}: " + ", ".join(f"{k} {len(v)}" for k, v in table.items()))
    SKILL_RULES.write_bytes(RULES.read_bytes())
    print(f"wrote {SKILL_RULES.relative_to(ROOT)}")


def main(args: list[str]) -> int:
    """Check the files with `--check`, else write them.

    Args:
        args: The command line's arguments.

    Returns:
        0; 1 if `--check` found a file that is out of date; 2 for other arguments.
    """
    if args == ["--check"]:
        found = outdated()
        for line in found:
            print(line, file=sys.stderr)
        if found:
            print("run: uv run python scripts/shipped_instructions.py", file=sys.stderr)
        return 1 if found else 0
    if args:
        print("usage: shipped_instructions.py [--check]", file=sys.stderr)
        return 2
    write()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
