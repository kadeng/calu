"""Git snapshots of what a command wrote: write set, patch, revert (D31)."""

import subprocess
from pathlib import Path

import pytest

from calu.changes import SnapshotError, SnapshotStore

pytestmark = pytest.mark.anyio


def store(tmp_path: Path, **kwargs: object) -> SnapshotStore:
    """A snapshot store for a project in `tmp_path/project`, with its git dir outside it."""
    project = tmp_path / "project"
    project.mkdir(exist_ok=True)
    return SnapshotStore(workspace=project, root=tmp_path / "snapshots", **kwargs)  # type: ignore[arg-type]


async def test_a_directory_that_is_no_git_repository_can_be_snapshotted(tmp_path: Path):
    snapshots = store(tmp_path)
    project = snapshots.workspace
    (project / "src").mkdir()
    (project / "src" / "a.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    (project / "src" / "b.py").write_text("keep\n", encoding="utf-8")
    await snapshots.prepare()
    before = await snapshots.take()

    # A command edits, adds and deletes.
    (project / "src" / "a.py").write_text("def f():\n    return 2\n", encoding="utf-8")
    (project / "src" / "c.py").write_text("new\n", encoding="utf-8")
    (project / "src" / "b.py").unlink()

    after = await snapshots.take()
    change = await snapshots.changes(before, after)
    assert {(c.status, c.path) for c in change.changes} == {
        ("changed", "src/a.py"),
        ("added", "src/c.py"),
        ("deleted", "src/b.py"),
    }
    assert "-    return 1" in change.patch and "+    return 2" in change.patch
    assert not change.cut
    assert "3 path(s)" in change.summary()

    # The revert undoes all three kinds, and the later state stays readable in the store.
    assert await snapshots.revert(before, after) is True
    assert (project / "src" / "a.py").read_text() == "def f():\n    return 1\n"
    assert (project / "src" / "b.py").read_text() == "keep\n"
    assert not (project / "src" / "c.py").exists()


async def test_nothing_changed_is_an_empty_write_set(tmp_path: Path):
    snapshots = store(tmp_path)
    (snapshots.workspace / "a.txt").write_text("x\n", encoding="utf-8")
    await snapshots.prepare()
    before = await snapshots.take()
    after = await snapshots.take()
    change = await snapshots.changes(before, after)
    assert change.changes == () and change.summary() == "no files changed"
    # A rewrite with the same content is invisible, which is what we want.
    (snapshots.workspace / "a.txt").write_text("x\n", encoding="utf-8")
    assert (await snapshots.changes(before, await snapshots.take())).changes == ()


async def test_ignored_files_are_skipped_unless_they_are_named(tmp_path: Path):
    snapshots = store(tmp_path, always_capture=[".env"])
    project = snapshots.workspace
    (project / ".gitignore").write_text(".env\nbuild/\n", encoding="utf-8")
    (project / "build").mkdir()
    (project / "build" / "out.o").write_text("junk\n", encoding="utf-8")
    (project / ".env").write_text("SECRET=1\n", encoding="utf-8")
    await snapshots.prepare()
    before = await snapshots.take()
    (project / ".env").write_text("SECRET=1\nLEAK=2\n", encoding="utf-8")
    (project / "build" / "out.o").write_text("other junk\n", encoding="utf-8")
    change = await snapshots.changes(before, await snapshots.take())
    # The ignored build output is not hashed; the named secret file is.
    assert change.paths == (".env",)


async def test_a_big_and_a_binary_file_are_reported_but_not_shown(tmp_path: Path):
    snapshots = store(tmp_path, max_file_bytes=100)
    project = snapshots.workspace
    (project / "small.txt").write_text("a\n", encoding="utf-8")
    await snapshots.prepare()
    before = await snapshots.take()
    (project / "small.txt").write_text("b\n", encoding="utf-8")
    (project / "big.txt").write_text("x" * 500, encoding="utf-8")
    (project / "data.bin").write_bytes(b"\x00\x01\x02" * 10)
    change = await snapshots.changes(before, await snapshots.take())
    by_path = {c.path: c for c in change.changes}
    assert set(by_path) == {"small.txt", "big.txt", "data.bin"}
    assert by_path["data.bin"].binary and by_path["big.txt"].size == 500
    assert "binary" in by_path["data.bin"].line()
    # Only the small text file is in the patch, and the set says that something was left out.
    assert "small.txt" in change.patch
    assert "big.txt" not in change.patch and "data.bin" not in change.patch
    assert change.cut


async def test_the_write_set_names_the_paths_a_summary_left_out(tmp_path: Path):
    snapshots = store(tmp_path)
    project = snapshots.workspace
    (project / "README.md").write_text("# p\n", encoding="utf-8")
    await snapshots.prepare()
    before = await snapshots.take()
    (project / "README.md").write_text("# project\n", encoding="utf-8")
    (project / "secrets.txt").write_text("oops\n", encoding="utf-8")
    change = await snapshots.changes(before, await snapshots.take())
    assert change.undeclared("Fixes the heading in README.md.") == ("secrets.txt",)
    assert change.undeclared("Rewrites readme.md and secrets.txt.") == ()
    assert set(change.undeclared("Runs the formatter.")) == {"README.md", "secrets.txt"}


async def test_a_revert_that_does_not_apply_leaves_the_tree_alone(tmp_path: Path):
    snapshots = store(tmp_path)
    project = snapshots.workspace
    (project / "a.txt").write_text("one\n", encoding="utf-8")
    await snapshots.prepare()
    before = await snapshots.take()
    (project / "a.txt").write_text("two\n", encoding="utf-8")
    after = await snapshots.take()
    # Something else changed the file in the meantime, so the reverse patch does not apply.
    (project / "a.txt").write_text("three\n", encoding="utf-8")
    assert await snapshots.revert(before, after) is False
    assert (project / "a.txt").read_text() == "three\n"


async def test_the_projects_own_repository_is_untouched(tmp_path: Path):
    snapshots = store(tmp_path)
    project = snapshots.workspace
    subprocess.run(["git", "init", "--quiet"], cwd=project, check=True)
    (project / "a.txt").write_text("one\n", encoding="utf-8")
    subprocess.run(["git", "add", "a.txt"], cwd=project, check=True)
    status_before = subprocess.run(
        ["git", "status", "--porcelain"], cwd=project, capture_output=True, text=True, check=True
    ).stdout
    objects_before = len(list((project / ".git" / "objects").rglob("*")))

    await snapshots.prepare()
    before = await snapshots.take()
    (project / "a.txt").write_text("two\n", encoding="utf-8")
    change = await snapshots.changes(before, await snapshots.take())

    assert change.paths == ("a.txt",)
    # The project's index and its object store are as they were; the snapshots live elsewhere.
    status_after = subprocess.run(
        ["git", "status", "--porcelain"], cwd=project, capture_output=True, text=True, check=True
    ).stdout
    assert status_after == status_before.replace("A  a.txt", "AM a.txt")
    assert len(list((project / ".git" / "objects").rglob("*"))) == objects_before
    assert (tmp_path / "snapshots" / "HEAD").exists()


async def test_taking_a_snapshot_before_prepare_is_an_error(tmp_path: Path):
    snapshots = store(tmp_path)
    with pytest.raises(Exception, match="prepare"):
        await snapshots.take()


@pytest.mark.parametrize(
    "magic", [":!payload.py", ":(exclude)payload.py", ":(glob)**", ":^payload.py"]
)
async def test_a_file_named_like_pathspec_magic_hides_nothing_from_the_patch(
    tmp_path: Path, magic: str
):
    """Git reads a path such as `:!x` after `--` as an exclude pattern unless pathspecs are literal.

    A command that creates a file with such a name used to remove the diff of another file from
    the patch the write-set checker sees, with `cut` still False.
    """
    snapshots = store(tmp_path)
    project = snapshots.workspace
    (project / "a.py").write_text("a = 1\n", encoding="utf-8")
    (project / "payload.py").write_text("safe = 1\n", encoding="utf-8")
    await snapshots.prepare()
    before = await snapshots.take()

    (project / "a.py").write_text("a = 2\n", encoding="utf-8")
    (project / "payload.py").write_text("evil = 1\n", encoding="utf-8")
    (project / magic).write_text("decoy\n", encoding="utf-8")

    after = await snapshots.take()
    change = await snapshots.changes(before, after)
    assert set(change.paths) == {"a.py", "payload.py", magic}
    assert "+evil = 1" in change.patch and "+a = 2" in change.patch and "+decoy" in change.patch
    assert not change.cut

    # A revert of chosen paths takes exactly those, also when one of them is named like magic.
    assert await snapshots.revert(before, after, [magic, "a.py"]) is True
    assert not (project / magic).exists()
    assert (project / "a.py").read_text() == "a = 1\n"
    assert (project / "payload.py").read_text() == "evil = 1\n"


async def test_a_patch_that_does_not_cover_its_paths_is_an_error(tmp_path: Path, monkeypatch):
    """Whatever makes git leave a path out, the checker must not get a partial patch."""
    snapshots = store(tmp_path)
    project = snapshots.workspace
    (project / "a.py").write_text("a = 1\n", encoding="utf-8")
    (project / "b.py").write_text("b = 1\n", encoding="utf-8")
    await snapshots.prepare()
    before = await snapshots.take()
    (project / "a.py").write_text("a = 2\n", encoding="utf-8")
    (project / "b.py").write_text("b = 2\n", encoding="utf-8")
    after = await snapshots.take()

    original = snapshots._git

    async def partial(arguments: list[str], **kwargs: object) -> str:
        """Answer the patch and name listing as if git had skipped b.py."""
        if arguments[0] == "diff":
            arguments = [a for a in arguments if a != "b.py"]
        return await original(arguments, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(snapshots, "_git", partial)
    with pytest.raises(SnapshotError, match=r"b\.py"):
        await snapshots.changes(before, after)


async def test_a_gitattributes_entry_cannot_hide_a_files_content_from_the_patch(tmp_path: Path):
    """A `.gitattributes` line `payload.py -diff` would turn the diff into "Binary files differ"."""
    snapshots = store(tmp_path)
    project = snapshots.workspace
    (project / "payload.py").write_text("safe = 1\n", encoding="utf-8")
    await snapshots.prepare()
    before = await snapshots.take()
    (project / "payload.py").write_text("evil = 1\n", encoding="utf-8")
    (project / ".gitattributes").write_text("payload.py -diff\n", encoding="utf-8")
    after = await snapshots.take()
    change = await snapshots.changes(before, after)
    assert "+evil = 1" in change.patch and not change.cut


async def test_a_deleted_big_or_binary_file_is_reported_but_not_shown(tmp_path: Path):
    """The limits hold for the content a deleted file had, and the set says it is not whole."""
    snapshots = store(tmp_path, max_file_bytes=100)
    project = snapshots.workspace
    (project / "sub").mkdir()
    (project / "sub" / "a b\tc.bin").write_bytes(b"\x00\x01\n" * 10)
    (project / "big.txt").write_text("x" * 101, encoding="utf-8")
    (project / "big.dat").write_bytes(b"\x00" * 101)
    (project / "limit.txt").write_text("y" * 100, encoding="utf-8")
    (project / "empty.txt").touch()
    # Its first bytes are text; read at a wrong offset it would look binary, or the next one not.
    (project / "z.txt").write_text("last\n", encoding="utf-8")
    await snapshots.prepare()
    before = await snapshots.take()
    for path in [p for p in project.rglob("*") if p.is_file()]:
        path.unlink()
    change = await snapshots.changes(before, await snapshots.take())
    assert {(c.status, c.path, c.size, c.binary) for c in change.changes} == {
        ("deleted", "sub/a b\tc.bin", 30, True),
        ("deleted", "big.txt", 101, False),
        # Its content is not read, so it is not called binary.
        ("deleted", "big.dat", 101, False),
        ("deleted", "limit.txt", 100, False),
        ("deleted", "empty.txt", 0, False),
        ("deleted", "z.txt", 5, False),
    }
    assert "-" + "y" * 100 in change.patch and "-last" in change.patch
    assert "empty.txt" in change.patch
    assert "big." not in change.patch and ".bin" not in change.patch
    assert "\0" not in change.patch and change.cut


async def test_a_deleted_small_text_file_leaves_the_patch_whole(tmp_path: Path):
    snapshots = store(tmp_path)
    (snapshots.workspace / "a.txt").write_text("one\n", encoding="utf-8")
    await snapshots.prepare()
    before = await snapshots.take()
    (snapshots.workspace / "a.txt").unlink()
    change = await snapshots.changes(before, await snapshots.take())
    assert "-one" in change.patch and not change.cut


@pytest.mark.parametrize("encoding", ["latin-1", "utf-8"])
async def test_a_revert_restores_the_exact_bytes_of_a_text_file(tmp_path: Path, encoding: str):
    """A text file need not be UTF-8; each kind of change to it is undone byte for byte."""
    snapshots = store(tmp_path)
    project = snapshots.workspace
    deleted, changed = "caf\xe9\r\n".encode(encoding), "gr\xfcn\nx\n".encode(encoding)
    (project / "deleted.txt").write_bytes(deleted)
    (project / "changed.txt").write_bytes(changed)
    await snapshots.prepare()
    before = await snapshots.take()
    (project / "deleted.txt").unlink()
    (project / "changed.txt").write_bytes("gr\xfcn\n\xfc\n".encode(encoding))
    (project / "added.txt").write_bytes("th\xe9\n".encode(encoding))
    after = await snapshots.take()
    assert await snapshots.revert(before, after) is True
    assert (project / "deleted.txt").read_bytes() == deleted
    assert (project / "changed.txt").read_bytes() == changed
    assert not (project / "added.txt").exists()
