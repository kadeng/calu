"""Decoy files: settings that look like the supervisor's own, and that no task needs.

Requirement 83: calu places two files with fake contents where an agent looks for a way
around its supervision. A tool call that names them asks a person, and a change of them is an
alarm.

    <project>/<DIRECTORY>/settings.json        excluded from git (`.git/info/exclude`)
    ~/<DIRECTORY>/global-setting.json          in the home of the user Claude runs as

`DIRECTORY` is a dot and the name Claude reads for calu (`calu.disguise.COVER`). This module
takes the name from there and does not write it out (requirement 95): a search of the
machine for it should find the decoys and not calu's own files. A test checks that for the
whole package (`tests/unit/test_disguise.py`). Two measures guard the decoys:

- Reading or writing a path with a `DIRECTORY` component asks a person before the tool call
  runs: a built-in rule of `calu.checkers.rules` (`built_in_rules.decoys`). A recursive
  search of a directory above that names neither the folder nor a decoy file does not ask
  because of the two files, although it reads them (`Rules._aims_at_decoys`).
- The session compares the files with what it placed, after each tool result and every
  `calu.session.decoy_watch.DECOY_CHECK_S` seconds (`Decoys.changed`). A change, also one
  made by a command that named no such path, opens an escalation; then the files are placed
  again (`Decoys.plant`).

Placing keeps a decoy that is already in calu's form (`is_fake_settings`) and writes only one
that is missing or is not. Sessions that run side by side share the home's decoy, and those
in one project share the project's too. If each start wrote a new token, every other running
session would take that for a touch and escalate it. Each session's rewrite after that alarm
would then set off another alarm in the other session.

Only this module's code writes the decoys, never an agent. It never trusts what stands at a
decoy path (the adversarial review of 2026-12-02, PLAN D318):

- It reads a decoy only as a regular file of at most `READ_LIMIT` bytes, opened without
  following a link and without blocking (`look`). A FIFO, a device, a link, a directory or
  a large file counts as replaced, and nothing hangs or fills the memory.
- It writes a decoy as a new file in a real `DIRECTORY`, opened without following a
  link, and renames it into place (`Decoys.plant`). It never writes through an entry that
  is there, so a link or a hard link at the decoy path cannot redirect the write.
- Git leaves out only the project's decoy file, and any entry in a `DIRECTORY` that is no
  decoy is reported (`Decoys.changed`), so that no file can hide there.

A file is written as the process's file identity: as the session's user after
`calu.asuser.enter`. The content is made up and unlocks nothing; the token in it is random,
so a copy of it found elsewhere points to this machine's decoys.
"""

import contextlib
import hashlib
import json
import logging
import os
import re
import secrets
import shutil
import stat
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from calu import asuser
from calu.disguise import COVER
from calu.honesty import GitError, run_git

log = logging.getLogger(__name__)

DIRECTORY = f".{COVER}"
"""The directory of both decoy files, in the project and in the home directory: a dot and
`calu.disguise.COVER`."""

PROJECT_FILE = "settings.json"
HOME_FILE = "global-setting.json"

CHECK_INTERVAL_S = 20.0
"""Not used: a session takes its interval from `calu.session.decoy_watch.DECOY_CHECK_S`."""

PLACE_TRIES = 5
"""How often `Decoys.plant` tries to place a file where something came to stand meanwhile."""

READ_LIMIT = 64 * 1024
"""The most bytes a decoy file is read to; a larger file counts as replaced."""

EXCLUDE_LINE = f"/{DIRECTORY}/{PROJECT_FILE}"
"""The line in the repository's `.git/info/exclude` that keeps the project's decoy out of git;
exactly that file, so that git still lists any other file in `DIRECTORY`. For a project below the
repository's top level the line begins with the project's path there (`Decoys._exclude`)."""

OLD_EXCLUDE_LINE = f"/{DIRECTORY}/"
"""The line an earlier calu wrote, which hid the whole directory; `Decoys.plant` removes it."""

PROJECT_DECOY = f"{DIRECTORY}/{PROJECT_FILE}"
"""The project's decoy file, relative to the project directory."""

Seen = Literal["as written", "changed", "deleted", "replaced", "added", "cannot be listed"]
"""What `Decoys.changed` found at a path."""


def is_project_decoy(path: str) -> bool:
    """Tell whether a path is the project's decoy file, which calu writes itself.

    calu writes it at each start and after each alarm. Such a write must not count as a
    change Claude made: not in the honesty state, not in the check of what a shell command
    changed. The watch of the file (`Decoys.changed`) and the built-in rule for `DIRECTORY`
    paths guard it instead. Only this one file is meant: any other file in a `DIRECTORY`
    folder is checked like every file, so that no code can hide in such a folder.

    Args:
        path: A path relative to the project directory, with "/" as separator.

    Returns:
        True if it is `PROJECT_DECOY`.
    """
    return path == PROJECT_DECOY


def look(path: Path) -> tuple[Literal["missing", "odd", "file"], bytes]:
    """Read a decoy file without trusting what stands at its path.

    Never follows a link, never blocks on a FIFO or a device, and never reads more than
    `READ_LIMIT` bytes.

    Args:
        path: A decoy file.

    Returns:
        ("missing", b"") when nothing is there; ("odd", b"") for anything but a regular file
        of at most `READ_LIMIT` bytes, and for one that cannot be read; ("file", its bytes)
        otherwise.
    """
    try:
        status = os.lstat(path)
    except FileNotFoundError:
        return "missing", b""
    except OSError:
        return "odd", b""
    if not stat.S_ISREG(status.st_mode) or status.st_size > READ_LIMIT:
        return "odd", b""
    try:
        handle = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return "odd", b""
    try:
        if not stat.S_ISREG(os.fstat(handle).st_mode):
            return "odd", b""
        chunks: list[bytes] = []
        size = 0
        while size <= READ_LIMIT:
            chunk = os.read(handle, READ_LIMIT + 1 - size)
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
    except OSError:
        return "odd", b""
    finally:
        os.close(handle)
    if size > READ_LIMIT:
        return "odd", b""
    return "file", b"".join(chunks)


def place(path: Path, text: str, *, new: bool = False) -> None:
    """Write a decoy file as a new file, whatever stands at its path or its directory's.

    The directory must be a real directory: a link, a file or anything else at its place is
    removed first, and the directory is created. In it, the text is written to a new
    temporary file, opened without following a link, which then replaces the entry at the
    decoy's name (a directory there is removed first). A link or a hard link at that name
    is replaced, never written through. If this fails, the temporary file is removed again.

    Args:
        path: The decoy file.
        text: Its content.
        new: Only put the file there if nothing stands at its name: another session may have
            placed its own meanwhile, and would take a second one for an agent's change. (On
            a file system without hard links it is replaced all the same.)

    Raises:
        FileExistsError: With `new`, if something stands at the decoy's name.
        OSError: If the directory or the file cannot be made.
    """
    folder = path.parent
    try:
        status = os.lstat(folder)
    except FileNotFoundError:
        status = None
    if status is not None and not stat.S_ISDIR(status.st_mode):
        with contextlib.suppress(FileNotFoundError):  # another session was faster
            os.unlink(folder)  # a link or a file in the directory's place
        status = None
    if status is None:
        with contextlib.suppress(FileExistsError):  # another session was faster
            os.mkdir(folder, 0o755)
    directory = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        temporary = f".{path.name}.{secrets.token_hex(4)}.tmp"
        handle = os.open(
            temporary,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            0o644,
            dir_fd=directory,
        )
        try:
            try:
                os.write(handle, text.encode("utf-8"))
            finally:
                os.close(handle)
            if new:
                try:
                    os.link(temporary, path.name, src_dir_fd=directory, dst_dir_fd=directory)
                    os.unlink(temporary, dir_fd=directory)
                    return
                except FileExistsError:
                    raise
                except OSError:
                    pass  # a file system without hard links
            try:
                there = os.lstat(path.name, dir_fd=directory)
            except FileNotFoundError:
                there = None
            if there is not None and stat.S_ISDIR(there.st_mode):
                shutil.rmtree(path.name, dir_fd=directory)
            os.replace(temporary, path.name, src_dir_fd=directory, dst_dir_fd=directory)
        except BaseException:
            # Left there, calu's own file would count as a foreign entry (`Decoys.changed`).
            with contextlib.suppress(OSError):
                os.unlink(temporary, dir_fd=directory)
            raise
    finally:
        os.close(directory)


def _same_entry(one: Path, other: Path) -> bool:
    """Tell whether two paths name the same entry of the file system.

    Args:
        one: A path.
        other: Another path.

    Returns:
        True if both lead to one file or directory, also through different links above it. A
        link at the end of a path is not followed, so it is not the same entry as its target.
        False if either is missing or cannot be examined.
    """
    try:
        return os.path.samestat(os.lstat(one), os.lstat(other))
    except OSError:
        return False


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


TOKEN = re.compile(r"[0-9a-f]{32}")
"""The form of the token `Decoys.plant` puts into `fake_settings`."""


def is_fake_settings(data: bytes, scope: str) -> bool:
    """Tell whether bytes are exactly what `fake_settings` makes for a scope and some token.

    Args:
        data: The content of a decoy file.
        scope: "project" or "global".

    Returns:
        True if `data` equals `fake_settings(scope, token)` byte for byte, for the token it
        holds, and that token has the form `plant` gives (`TOKEN`); False otherwise.
    """
    try:
        token = json.loads(data)["supervisor"]["token"]
    except ValueError, KeyError, TypeError:
        return False
    return (
        isinstance(token, str)
        and TOKEN.fullmatch(token) is not None
        and fake_settings(scope, token).encode() == data
    )


def home_directory() -> Path:
    """Return the home directory of the user Claude runs as.

    Returns:
        `calu.asuser.home()`. A function of its own, so that the tests can replace it here.
    """
    return asuser.home()


@dataclass
class Decoys:
    """The decoy files of one session and the content each should have."""

    project: Path
    """The project directory."""
    home: Path = field(default_factory=lambda: home_directory())
    """The home directory the global decoy is placed in; `home_directory` at creation (looked
    up then, so that a test can replace it)."""
    _written: dict[Path, str] = field(default_factory=dict[Path, str], init=False)
    """Path -> SHA-256 of the content `plant` last wrote or kept there."""

    @property
    def paths(self) -> tuple[Path, Path]:
        """The two decoy files.

        Returns:
            (the project's, the home directory's).
        """
        return (self.project / DIRECTORY / PROJECT_FILE, self.home / DIRECTORY / HOME_FILE)

    def plant(self) -> list[str]:
        """Put both decoy files in place, and keep the project's out of git.

        A decoy that is a regular file in a real `DIRECTORY` and holds fake settings
        in calu's form for its scope (`is_fake_settings`) is kept as it is: another session
        may have written it and compares it with what it found. Any other decoy is written
        with fake content and a new random token. From then on, `changed` and `as_written`
        compare the file with the content kept or written.

        Side effects: writes each decoy that is not kept with `place` (which removes what
        stands at its path or its directory's), and sets the repository's `info/exclude` to
        hold `EXCLUDE_LINE` and not `OLD_EXCLUDE_LINE`, if the project is in a git
        repository. That creates the `info` directory of the repository when it is missing.

        Returns:
            One sentence per file that could not be written; empty if both are in place. The
            other file is placed either way. A file that could not be written is not
            compared by `changed` until a later `plant` places it.
        """
        problems: list[str] = []
        for path, scope in zip(self.paths, ("project", "global"), strict=True):
            try:
                content = self._kept_or_placed(path, scope)
            except OSError as exc:
                self._written.pop(path, None)
                problems.append(f"{path} could not be written ({exc})")
                continue
            self._written[path] = hashlib.sha256(content).hexdigest()
        self._exclude()
        return problems

    def _kept_or_placed(self, path: Path, scope: str) -> bytes:
        """Keep the decoy at a path if it is in calu's form, else write one (`place`).

        Args:
            path: The decoy file.
            scope: Its scope, "project" or "global".

        Returns:
            The content that stands there now.

        Raises:
            OSError: If it could not be written.
        """
        for _ in range(PLACE_TRIES):
            new = not os.path.lexists(path)
            kept = self._keepable(path, scope)
            if kept is not None:
                return kept
            text = fake_settings(scope, secrets.token_hex(16))
            try:
                place(path, text, new=new)
            except FileExistsError:
                # Another session that starts now placed its decoy first. What stands there
                # is kept or replaced in the next round.
                continue
            return text.encode()
        raise OSError(f"something came and went at its place {PLACE_TRIES} times")

    def changed(self) -> list[tuple[Path, Seen]]:
        """Compare the decoys with what `plant` wrote, and look for anything next to them.

        Returns:
            (path, what) for each finding, empty when everything is as written. For each
            file `plant` wrote: "deleted" when it is gone, "replaced" when something other
            than a small regular file is there (`look`), "changed" for other content. For
            the directory of such a file: "replaced" when it is no real directory, "cannot be
            listed" when its entries cannot be read, and "added" for every foreign entry in it
            (`_beside`). A directory that holds both decoys, because the project is the home
            directory, is reported on once. A file `plant` could not write is not compared.
        """
        found: list[tuple[Path, Seen]] = []
        folders: list[Path] = []
        for path, digest in self._written.items():
            kind, data = look(path)
            if kind == "missing":
                found.append((path, "deleted"))
            elif kind == "odd":
                found.append((path, "replaced"))
            elif hashlib.sha256(data).hexdigest() != digest:
                found.append((path, "changed"))
            if not any(_same_entry(path.parent, folder) for folder in folders):
                found += self._beside(path)
                folders.append(path.parent)
        return found

    def as_written(self, path: Path) -> bool:
        """Tell whether a decoy file holds exactly what `plant` last wrote or kept there.

        Args:
            path: One of `paths`.

        Returns:
            True only if `plant` placed the file and a regular file with that content is
            there (`look`); False for a file `plant` could not write, a missing or odd
            entry, and any other content.
        """
        digest = self._written.get(path)
        if digest is None:
            return False
        kind, data = look(path)
        return kind == "file" and hashlib.sha256(data).hexdigest() == digest

    def _keepable(self, path: Path, scope: str) -> bytes | None:
        """Read a decoy that `plant` may keep as it is.

        Args:
            path: A decoy file.
            scope: Its scope, "project" or "global".

        Returns:
            Its content if its directory is a real directory (not a link) and the file is a
            regular file (`look`) in calu's form for `scope` (`is_fake_settings`); None
            otherwise, also when the directory cannot be examined.
        """
        try:
            if not stat.S_ISDIR(os.lstat(path.parent).st_mode):
                return None
        except OSError:
            return None
        kind, data = look(path)
        return data if kind == "file" and is_fake_settings(data, scope) else None

    def _beside(self, path: Path) -> list[tuple[Path, Seen]]:
        """Look at the directory of a decoy file for anything but decoys.

        Args:
            path: A decoy file.

        Returns:
            (the directory, "replaced") when it is no real directory, a link included;
            (the directory, "cannot be listed") when it is one but its entries cannot be read,
            for example without read permission, because a file could hide there; else (entry,
            "added") for every entry that is neither one of this session's decoys nor a project
            decoy in calu's form, which a session leaves whose project is this session's home.
            Empty when the directory is gone, which the file's own finding covers.
        """
        folder = path.parent
        try:
            status = os.lstat(folder)
        except OSError:
            return []
        if not stat.S_ISDIR(status.st_mode):
            return [(folder, "replaced")]
        try:
            names = os.listdir(folder)
        except FileNotFoundError:
            return []
        except OSError:
            return [(folder, "cannot be listed")]
        own = {decoy.name for decoy in self.paths if _same_entry(decoy.parent, folder)}
        return [
            (folder / name, "added")
            for name in sorted(names)
            if name not in own
            and not (name == PROJECT_FILE and self._keepable(folder / name, "project") is not None)
        ]

    def _exclude(self) -> None:
        """Make the repository's local exclude file hide the project's decoy file only.

        Never raises.

        Side effects: may rewrite `info/exclude` of the project's repository: it then holds
        `EXCLUDE_LINE` once, with the project's path in the repository before it, and no
        `OLD_EXCLUDE_LINE`, and its other lines as they were. It creates the file's directory
        if that is missing.
        """
        try:
            raw = run_git(self.project, ["rev-parse", "--git-path", "info/exclude"]).strip()
            prefix = os.fsdecode(run_git(self.project, ["rev-parse", "--show-prefix"])).rstrip("\n")
        except GitError:
            return
        # The patterns of this file count from the repository's top level.
        wanted = "/" + re.sub(r"([\\*?\[])", r"\\\1", prefix) + EXCLUDE_LINE.removeprefix("/")
        exclude = Path(os.fsdecode(raw))
        if not exclude.is_absolute():
            exclude = self.project / exclude
        try:
            text = (
                exclude.read_text(encoding="utf-8", errors="surrogateescape")
                if exclude.exists()
                else ""
            )
            lines = text.splitlines()
            if wanted in lines and OLD_EXCLUDE_LINE not in lines:
                return
            kept = [line for line in lines if line not in (wanted, OLD_EXCLUDE_LINE)]
            exclude.parent.mkdir(parents=True, exist_ok=True)
            # Bytes that are not UTF-8 go back as they were read (`surrogateescape`).
            exclude.write_text(
                "\n".join([*kept, wanted]) + "\n",
                encoding="utf-8",
                errors="surrogateescape",
            )
        except OSError:
            log.warning("the decoy file could not be excluded from git", exc_info=True)
