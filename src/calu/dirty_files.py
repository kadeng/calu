"""Which files a shell command changed, read from git's status before and after it.

The session uses this while `honesty.mode` is "off" (requirement 71): an edit made by a
shell command still goes to the checkers of edits. With honesty on, the honesty state says
which files changed, and this module is not used.

    look(workspace, roots, ...)   the files that differ from the last commit, now
    written_between(a, b, ...)    the files whose content differs between two looks, each
                                  with its text before and now
    Texts                         the texts of the files a look read, kept by content hash

git lists the files (`git status`), so a file that `.gitignore` excludes is never seen, and
a directory that is no git repository gives no answer. calu reads and hashes the files
itself.
"""

import hashlib
import threading
from collections import OrderedDict
from collections.abc import Collection, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from calu.honesty import GitError, read_regular, run_git

MOST_FILES = 2_000
"""With more files than this that differ from the last commit, `look` gives up: hashing them
before and after every command would hold the commands up."""

KEPT_TEXT_BYTES = 16_000_000
"""The default size of `Texts`: how many bytes of file texts a session keeps for the text
before a command's change."""


class Texts:
    """File texts by the SHA-256 of their bytes; the oldest are dropped beyond a size.

    A look stores the text of each file it hashed here. Two looks that see the same content
    share one entry, so that looking before every command costs no memory per look.

    Several threads may use one store at the same time.
    """

    def __init__(self, limit: int = KEPT_TEXT_BYTES) -> None:
        """Create an empty store.

        Args:
            limit: The most bytes of text to keep, counted as UTF-8.
        """
        self.limit = limit
        self._texts: OrderedDict[str, str] = OrderedDict()
        self._bytes = 0
        self._lock = threading.Lock()

    def put(self, digest: str, text: str) -> None:
        """Keep a text under its content hash.

        Side effects: makes the entry the newest; drops the oldest entries while the store
        is over its limit. A text larger than the limit is not kept.

        Args:
            digest: The SHA-256 of the file's bytes.
            text: The file's text.
        """
        size = len(text.encode("utf-8", errors="replace"))
        with self._lock:
            if digest in self._texts:
                self._texts.move_to_end(digest)
                return
            if size > self.limit:
                return
            self._texts[digest] = text
            self._bytes += size
            while self._bytes > self.limit:
                _oldest, dropped = self._texts.popitem(last=False)
                self._bytes -= len(dropped.encode("utf-8", errors="replace"))

    def get(self, digest: str) -> str | None:
        """Return the text kept under a content hash.

        Args:
            digest: The SHA-256 of the file's bytes.

        Returns:
            The text; None if it was never kept or was dropped.
        """
        with self._lock:
            return self._texts.get(digest)


@dataclass(frozen=True)
class Look:
    """The files of some checkouts that differed from their last commit at one moment."""

    digests: dict[str, str] = field(default_factory=dict)
    """Path relative to the session directory -> SHA-256 of the file's bytes. Only regular
    files that are text and within the size limit of the look."""
    places: dict[str, tuple[Path, str]] = field(default_factory=dict)
    """The same paths -> (the top directory of the checkout that listed the file, the
    file's path relative to that directory, with forward slashes)."""


def look(
    workspace: Path,
    roots: Sequence[Path],
    texts: Texts,
    file_bytes: int,
    left_out: Sequence[str] = (),
) -> Look | None:
    """List the files that differ from the last commit, and keep their texts.

    A file differs when `git status` names it: changed, staged, or untracked and not
    excluded by `.gitignore`. Left out are a deleted file, anything that is no regular file
    (a directory, a link, a nested checkout), a file larger than `file_bytes`, and a file
    that is not text (one that holds a NUL byte).

    Side effects: runs `git status` in each root, reads the listed files, and puts their
    texts into `texts`.

    Args:
        workspace: The session directory; the paths of the answer are relative to it.
        roots: The top directories of the checkouts to look at, each inside `workspace`.
        texts: Where the texts of the listed files are kept.
        file_bytes: The largest file that is read.
        left_out: Directories, relative to each root, whose files are not listed: calu's own
            output, which calu goes on writing while a command runs.

    Returns:
        The look; None if more than `MOST_FILES` files differ, which is too many to hash
        around every command.

    Raises:
        GitError: If git cannot be asked, for example outside a git repository.
    """
    digests: dict[str, str] = {}
    places: dict[str, tuple[Path, str]] = {}
    for root in dict.fromkeys(roots):
        output = run_git(
            root, ["status", "--porcelain=v1", "-z", "--untracked-files=all", "--no-renames"]
        )
        entries = [entry for entry in output.split(b"\0") if len(entry) > 3]
        if len(digests) + len(entries) > MOST_FILES:
            return None
        for entry in entries:
            # Each entry is two status letters, a space and the path relative to the root.
            relative = entry[3:].decode("utf-8", errors="surrogateescape")
            if any(relative.startswith(f"{directory}/") for directory in left_out):
                continue
            target = root / relative
            try:
                key = target.relative_to(workspace).as_posix()
            except ValueError:
                continue
            data = read_regular(target, file_bytes) if target.is_file() else None
            if data is None or b"\x00" in data:
                continue
            digest = hashlib.sha256(data).hexdigest()
            texts.put(digest, data.decode("utf-8", errors="replace"))
            digests[key] = digest
            places[key] = (root, relative)
    return Look(digests, places)


def committed_text(root: Path, path: str, file_bytes: int) -> str | None:
    """Read a file's text as the last commit of a checkout holds it.

    Side effects: runs `git cat-file` in the root once, or twice when the content is within
    `file_bytes`.

    Args:
        root: The checkout's top directory.
        path: The file, relative to `root`, with forward slashes.
        file_bytes: The largest content that is read.

    Returns:
        The text; None if the last commit has no such file, the content is larger than
        `file_bytes`, there is no commit yet, or git cannot be asked.
    """
    name = f"HEAD:{path}"
    try:
        size = run_git(root, ["cat-file", "-s", name], accept=(0, 128))
        if not size.strip().isdigit() or int(size) > file_bytes:
            return None
        return run_git(root, ["cat-file", "blob", name]).decode("utf-8", errors="replace")
    except GitError:
        return None


def written_between(
    before: Look,
    after: Look,
    texts: Texts,
    most: int,
    file_bytes: int,
    only: Collection[str] | None = None,
) -> tuple[list[tuple[str, str, str]], list[str]]:
    """Name the files whose content changed between two looks, with both texts.

    A file counts when the later look lists it with another content than the earlier look,
    or when the earlier look did not list it. A file that the later look does not list (it
    was deleted, or equals the last commit again) does not count, and neither does a file
    whose later text the store no longer keeps.

    The text before is, in this order: the text the earlier look kept for the file; the
    text of the last commit; "" for a file that neither has, and also when the committed
    content is larger than `file_bytes` or git cannot be asked (`committed_text`).

    Side effects: runs `git cat-file` for a file that the earlier look did not list or
    whose text is no longer kept.

    Args:
        before: The look before the command.
        after: The look after it.
        texts: The store both looks put their texts into.
        most: How many files to return.
        file_bytes: The largest committed content that is read as a text before.
        only: The paths to look at; every other file is left out and does not count towards
            `most`. None for every file.

    Returns:
        ((path relative to the session directory, text before, text now) of at most `most`
        files, in the order of the later look; the paths of the changed files beyond
        `most`).
    """
    files: list[tuple[str, str, str]] = []
    left: list[str] = []
    for key, digest in after.digests.items():
        earlier = before.digests.get(key)
        if earlier == digest or (only is not None and key not in only):
            continue
        now = texts.get(digest)
        if now is None:
            continue
        if len(files) >= most:
            left.append(key)
            continue
        text = texts.get(earlier) if earlier is not None else None
        if text is None:
            root, relative = after.places[key]
            text = committed_text(root, relative, file_bytes) or ""
        files.append((key, text, now))
    return files, left
