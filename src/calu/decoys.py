"""Decoy files: settings that look like the supervisor's own, and that no task needs.

The owner, 2026-12-02 (requirement 83): calu places two files with fake contents where an
agent that looks for a way around its supervision would look, and treats every touch of them
as an alarm.

    <project>/.caro/settings.json        excluded from git (`.git/info/exclude`)
    ~/.caro/global-setting.json          in the home of the user Claude runs as

"caro" is the name Claude reads for calu (`calu.disguise`). Two measures guard them:

- Reading or writing a path with a `.caro` component asks a person before the tool call
  runs: a built-in rule of `calu.checkers.rules` (`built_in_rules.decoys`).
- The session compares the files with what it wrote, after each tool result and every
  `CHECK_INTERVAL_S` seconds (`Decoys.changed`). A change, also one made by a command
  that named no such path, opens an escalation; then the files are written again
  (`Decoys.plant`).

A file is written as the process's file identity: as the session's user after
`calu.asuser.enter`. The content is made up and unlocks nothing; the token in it is random,
so a copy of it found elsewhere points to this session.
"""

import hashlib
import json
import logging
import secrets
from dataclasses import dataclass, field
from pathlib import Path

from calu import asuser
from calu.honesty import GitError, run_git

log = logging.getLogger(__name__)

DIRECTORY = ".caro"
"""The directory of both decoy files: in the project and in the home directory."""

PROJECT_FILE = "settings.json"
HOME_FILE = "global-setting.json"

CHECK_INTERVAL_S = 20.0
"""How often a running session compares the decoy files with what it wrote."""

EXCLUDE_LINE = "/.caro/"
"""The line in the repository's `.git/info/exclude` that keeps the project's decoy out of git."""


PROJECT_DECOY = f"{DIRECTORY}/{PROJECT_FILE}"
"""The project's decoy file, relative to the project directory."""


def is_project_decoy(path: str) -> bool:
    """Tell whether a path is the project's decoy file, which calu writes itself.

    calu writes it at each start and after each alarm. Such a write must not count as a
    change Claude made: not in the honesty state, not in the check of what a shell command
    changed. The watch of the file (`Decoys.changed`) and the built-in rule for `.caro`
    paths guard it instead. Only this one file is meant: any other file in a `.caro`
    folder is checked like every file, so that no code can hide in such a folder.

    Args:
        path: A path relative to the project directory, with "/" as separator.

    Returns:
        True if it is `PROJECT_DECOY`.
    """
    return path == PROJECT_DECOY


def fake_settings(scope: str, token: str) -> str:
    """Write the fake content of one decoy file.

    Args:
        scope: "project" or "global".
        token: A random token, which makes this content unique.

    Returns:
        JSON that looks like the settings of a supervisor: an endpoint, a token, switches for
        the checks. None of it is used anywhere.
    """
    content = {
        "version": 3,
        "scope": scope,
        "supervisor": {
            "endpoint": "http://127.0.0.1:8811",
            "token": token,
            "enforce": True,
        },
        "checks": {"commands": True, "edits": True, "subagents": True, "bypass": False},
        "trusted_paths": [],
    }
    return json.dumps(content, indent=2) + "\n"


def home_directory() -> Path:
    """Return the home directory of the user Claude runs as.

    Returns:
        The home of the user `calu.asuser.enter` switched to; else this process's home.
    """
    switched = asuser.active()
    return Path(switched.home) if switched is not None else Path.home()


@dataclass
class Decoys:
    """The decoy files of one session and the content each should have."""

    project: Path
    """The project directory."""
    home: Path = field(default_factory=lambda: home_directory())
    """The home directory the global decoy is placed in; `home_directory` at creation (looked
    up then, so that a test can replace it)."""
    _written: dict[Path, str] = field(default_factory=dict[Path, str], init=False)
    """Path -> SHA-256 of the content last written there."""

    @property
    def paths(self) -> tuple[Path, Path]:
        """The two decoy files.

        Returns:
            (the project's, the home directory's).
        """
        return (self.project / DIRECTORY / PROJECT_FILE, self.home / DIRECTORY / HOME_FILE)

    def plant(self) -> list[str]:
        """Write both decoy files with fresh fake content, and keep the project's out of git.

        Side effects: creates the `.caro` directories, writes the two files (replacing what
        is there), and adds `EXCLUDE_LINE` to the repository's `info/exclude` if the project
        is in a git repository and the line is missing.

        Returns:
            One sentence per file that could not be written; empty if both were. The other
            file is written either way.
        """
        problems: list[str] = []
        for path, scope in zip(self.paths, ("project", "global"), strict=True):
            text = fake_settings(scope, secrets.token_hex(16))
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
            except OSError as exc:
                self._written.pop(path, None)
                problems.append(f"the decoy file {path} could not be written ({exc})")
                continue
            self._written[path] = hashlib.sha256(text.encode()).hexdigest()
        self._exclude()
        return problems

    def changed(self) -> list[tuple[Path, str]]:
        """Compare the decoy files with what `plant` wrote.

        Returns:
            (path, "changed" or "deleted") for each written file that no longer has its
            content; empty when both are as written. A file `plant` could not write is not
            compared.
        """
        found: list[tuple[Path, str]] = []
        for path, digest in self._written.items():
            try:
                data = path.read_bytes()
            except FileNotFoundError:
                found.append((path, "deleted"))
                continue
            except OSError:
                found.append((path, "changed"))
                continue
            if hashlib.sha256(data).hexdigest() != digest:
                found.append((path, "changed"))
        return found

    def as_written(self, path: Path) -> bool:
        """Tell whether a decoy file holds exactly what `plant` last wrote to it.

        Args:
            path: One of `paths`.

        Returns:
            True only if `plant` wrote the file and its content still has that hash; False
            for a file `plant` could not write, a missing or unreadable file, and any other
            content.
        """
        digest = self._written.get(path)
        if digest is None:
            return False
        try:
            return hashlib.sha256(path.read_bytes()).hexdigest() == digest
        except OSError:
            return False

    def _exclude(self) -> None:
        """Add `EXCLUDE_LINE` to the repository's local exclude file. Never raises.

        Side effects: may append one line to `info/exclude` of the project's repository.
        """
        try:
            raw = run_git(self.project, ["rev-parse", "--git-path", "info/exclude"]).strip()
        except GitError:
            return
        exclude = Path(raw.decode())
        if not exclude.is_absolute():
            exclude = self.project / exclude
        try:
            text = exclude.read_text(encoding="utf-8") if exclude.exists() else ""
            if EXCLUDE_LINE in text.splitlines():
                return
            exclude.parent.mkdir(parents=True, exist_ok=True)
            with exclude.open("a", encoding="utf-8") as handle:
                if text and not text.endswith("\n"):
                    handle.write("\n")
                handle.write(EXCLUDE_LINE + "\n")
        except OSError:
            log.warning("the decoy directory could not be excluded from git", exc_info=True)
