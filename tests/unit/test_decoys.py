"""Decoy files (`calu.decoys`, requirement 83). The tests write into `tmp_path` only.

The cases that name a "Review finding" come from the adversarial review of 2026-12-02 (PLAN
D318): what stands at a decoy's place is never trusted, read or written through.
"""

import errno
import json
import os
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from calu.decoys import (
    DIRECTORY,
    EXCLUDE_LINE,
    HOME_FILE,
    OLD_EXCLUDE_LINE,
    PROJECT_DECOY,
    PROJECT_FILE,
    READ_LIMIT,
    Decoys,
    fake_settings,
    is_fake_settings,
    look,
)


def planted(tmp_path: Path) -> tuple[Decoys, Path, Path]:
    """Plant the decoys of a fresh git project below `tmp_path`.

    Args:
        tmp_path: The test's directory.

    Returns:
        The decoys, the project's decoy file and the home's.
    """
    project = tmp_path / "project"
    project.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=project, check=True)
    (tmp_path / "home").mkdir()
    decoys = Decoys(project, home=tmp_path / "home")
    assert decoys.plant() == []
    inside, home = decoys.paths
    return decoys, inside, home


def git_status(project: Path) -> str:
    """Return git's short status of a project, with every untracked file named.

    Ignored files are left out, as the honesty state's `git ls-files --others
    --exclude-standard` leaves them out.

    Args:
        project: The project.

    Returns:
        The porcelain output.
    """
    return subprocess.run(
        ["git", "status", "--porcelain", "--untracked-files=all"],
        cwd=project,
        capture_output=True,
        text=True,
        check=True,
    ).stdout


def test_plant_writes_both_files_keeps_the_project_one_out_of_git_and_changed_finds_a_touch(
    tmp_path: Path,
) -> None:
    """Both files hold made-up settings; the repository's local exclude file names the
    decoy file once, also after a second plant; a changed and a deleted file are reported."""
    decoys, inside, home = planted(tmp_path)
    assert json.loads(inside.read_text())["scope"] == "project"
    assert json.loads(home.read_text())["scope"] == "global"
    assert DIRECTORY not in git_status(tmp_path / "project")
    decoys.plant()
    exclude = (tmp_path / "project/.git/info/exclude").read_text().splitlines()
    assert exclude.count(EXCLUDE_LINE) == 1
    assert decoys.changed() == []
    inside.write_text("{}")
    home.unlink()
    assert sorted(decoys.changed()) == sorted([(inside, "changed"), (home, "deleted")])


def test_a_file_that_cannot_be_written_is_reported_and_not_compared(tmp_path: Path) -> None:
    """A home directory that is a file cannot hold the decoy: the problem is named, and the
    project's decoy is written and compared all the same."""
    (tmp_path / "project").mkdir()
    blocked = tmp_path / "home"
    blocked.write_text("not a directory")
    decoys = Decoys(tmp_path / "project", home=blocked)
    problems = decoys.plant()
    assert len(problems) == 1 and "could not be written" in problems[0]
    assert decoys.changed() == []
    inside, home = decoys.paths
    assert decoys.as_written(inside), "the project's decoy holds what plant wrote"
    assert not decoys.as_written(home), "a file plant could not write is never as written"
    inside.write_text("{}")
    assert not decoys.as_written(inside)


def test_a_fifo_at_a_decoys_place_is_reported_at_once_and_replaced(tmp_path: Path) -> None:
    """Review finding 1: a FIFO would block a plain read forever. It counts as replaced
    without being opened for long, and the next plant puts a regular file there."""
    decoys, inside, _home = planted(tmp_path)
    inside.unlink()
    os.mkfifo(inside)
    assert look(inside) == ("odd", b"")
    assert decoys.changed() == [(inside, "replaced")]
    assert not decoys.as_written(inside)
    assert decoys.plant() == []
    assert decoys.as_written(inside) and inside.is_file() and not inside.is_symlink()


def test_a_large_file_at_a_decoys_place_is_not_read_into_memory(tmp_path: Path) -> None:
    """Review finding 1: a file larger than `READ_LIMIT`, sparse or not, counts as replaced
    without being read."""
    decoys, inside, _home = planted(tmp_path)
    with inside.open("wb") as handle:
        handle.truncate(READ_LIMIT + 1)
    assert decoys.changed() == [(inside, "replaced")]


def test_a_link_at_a_decoys_place_is_replaced_and_its_target_left_alone(
    tmp_path: Path,
) -> None:
    """Review finding 2: a symbolic link and a hard link at the decoy's place, to a file the
    rules protect. Neither is read through, and the next plant replaces the entry instead
    of writing into the target."""
    decoys, inside, home = planted(tmp_path)
    protected = tmp_path / "project/CLAUDE.md"
    protected.write_text("the user's rules\n")
    inside.unlink()
    inside.symlink_to(protected)
    assert decoys.changed() == [(inside, "replaced")]
    assert decoys.plant() == []
    assert protected.read_text() == "the user's rules\n" and not inside.is_symlink()
    home.unlink()
    os.link(protected, home)
    decoys.plant()
    assert protected.read_text() == "the user's rules\n"
    assert json.loads(home.read_text())["scope"] == "global"


def test_a_linked_decoy_directory_is_reported_and_made_a_real_directory(tmp_path: Path) -> None:
    """Review finding 2: the decoy folder replaced by a link to another directory. The watch reports
    the directory; the next plant makes a real one and writes nothing into the target."""
    decoys, inside, _home = planted(tmp_path)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    folder = inside.parent
    for entry in folder.iterdir():
        entry.unlink()
    folder.rmdir()
    folder.symlink_to(elsewhere, target_is_directory=True)
    assert (folder, "replaced") in decoys.changed()
    assert decoys.plant() == []
    assert not folder.is_symlink() and folder.is_dir() and list(elsewhere.iterdir()) == []


def test_a_directory_at_a_decoys_place_is_removed_by_the_next_plant(tmp_path: Path) -> None:
    """Review finding 3: a directory at the decoy file's name, with a file in it. It counts
    as replaced; the next plant removes it and writes the decoy."""
    decoys, inside, _home = planted(tmp_path)
    inside.unlink()
    inside.mkdir()
    (inside / "tool.py").write_text("print('hidden')\n")
    assert decoys.changed() == [(inside, "replaced")]
    assert decoys.plant() == []
    assert decoys.as_written(inside)


def test_only_the_decoy_file_is_out_of_git_and_any_other_entry_is_reported(
    tmp_path: Path,
) -> None:
    """Review finding 4: another file in the decoy folder is listed by git and reported by
    the watch, so it can hide nowhere. A repository with the earlier line for the whole
    directory gets the narrow line instead."""
    decoys, inside, home = planted(tmp_path)
    project = tmp_path / "project"
    extra = inside.parent / "tool.py"
    extra.write_text("print('hidden')\n")
    assert f"{DIRECTORY}/tool.py" in git_status(project)
    assert decoys.changed() == [(extra, "added")]
    (home.parent / "notes").write_text("x")
    assert (home.parent / "notes", "added") in decoys.changed()
    exclude = project / ".git/info/exclude"
    exclude.write_text(f"# a comment\n{OLD_EXCLUDE_LINE}\n")
    decoys.plant()
    lines = exclude.read_text().splitlines()
    assert lines == ["# a comment", EXCLUDE_LINE]


@pytest.mark.skipif(os.geteuid() == 0, reason="root lists a directory without permission")
def test_a_decoy_folder_that_cannot_be_listed_is_reported(tmp_path: Path) -> None:
    """Without read permission on the folder the decoy itself can still be read, but a file
    beside it would go unseen."""
    decoys, inside, _home = planted(tmp_path)
    (inside.parent / "tool.py").write_text("print('hidden')\n")
    inside.parent.chmod(0o311)
    try:
        assert decoys.changed() == [(inside.parent, "cannot be listed")]
    finally:
        inside.parent.chmod(0o755)


@pytest.mark.parametrize("below", ["app", "a [new] app/part*", "app\\1"])
def test_a_project_below_the_repositorys_top_level_hides_its_decoy_too(
    tmp_path: Path, below: str
) -> None:
    """Two projects of one repository, one at its top level and one below: git lists neither
    decoy, but still lists a decoy file at a place where no project planted one."""
    top, _inside, home = planted(tmp_path)
    repository = tmp_path / "project"
    project = repository / below
    project.mkdir(parents=True)
    lower = Decoys(project, home.parent.parent)
    for _again in range(2):
        assert top.plant() == lower.plant() == []
    assert (project / PROJECT_DECOY).is_file()
    assert DIRECTORY not in git_status(repository)
    exclude = (repository / ".git/info/exclude").read_text().splitlines()
    assert sum(DIRECTORY in line for line in exclude) == 2
    (repository / "other" / DIRECTORY).mkdir(parents=True)
    (repository / "other" / PROJECT_DECOY).write_text("{}")
    assert f"other/{PROJECT_DECOY}" in git_status(repository)


def test_an_exclude_file_that_is_not_utf8_keeps_its_bytes(tmp_path: Path) -> None:
    """A local exclude file with bytes that are not UTF-8 is rewritten without an error, and
    those bytes stay as they were."""
    decoys, _inside, _home = planted(tmp_path)
    exclude = tmp_path / "project/.git/info/exclude"
    exclude.write_bytes(b"caf\xe9\n" + OLD_EXCLUDE_LINE.encode() + b"\n")
    assert decoys.plant() == []
    assert exclude.read_bytes() == b"caf\xe9\n" + EXCLUDE_LINE.encode() + b"\n"


@pytest.mark.parametrize("content", ["{}", ""])
def test_as_written_is_false_for_any_other_content(tmp_path: Path, content: str) -> None:
    """Only the exact content calu wrote counts."""
    decoys, inside, _home = planted(tmp_path)
    inside.write_text(content)
    assert not decoys.as_written(inside)


def test_sessions_side_by_side_keep_each_others_decoys(tmp_path: Path) -> None:
    """Two sessions run in the same project and a third in another one, all with one home.
    Each later plant keeps the files in place, so no session sees a change."""
    first, inside, home = planted(tmp_path)
    before = (inside.read_bytes(), home.read_bytes())
    second = Decoys(tmp_path / "project", home=tmp_path / "home")
    (tmp_path / "other").mkdir()
    third = Decoys(tmp_path / "other", home=tmp_path / "home")
    assert second.plant() == [] and third.plant() == []
    assert (inside.read_bytes(), home.read_bytes()) == before
    for decoys in (first, second, third):
        assert decoys.changed() == []
        assert decoys.as_written(home)


def test_sessions_that_start_at_the_same_moment_agree_about_the_homes_decoy(
    tmp_path: Path,
) -> None:
    """Six sessions of one home start at once, in a home without a decoy. None fails to place
    it, and none takes another's file for a change."""
    for run in range(20):
        home = tmp_path / str(run) / "home"
        home.mkdir(parents=True)
        sessions = []
        for number in range(6):
            project = tmp_path / str(run) / str(number)
            project.mkdir()
            sessions.append(Decoys(project, home))
        at_once = threading.Barrier(len(sessions))

        def start(decoys: Decoys, at_once: threading.Barrier = at_once) -> list[str]:
            """Place the decoys when every session is ready to."""
            at_once.wait()
            return decoys.plant()

        with ThreadPoolExecutor(len(sessions)) as pool:
            assert list(pool.map(start, sessions)) == [[]] * len(sessions)
        assert [decoys.changed() for decoys in sessions] == [[]] * len(sessions)


def test_after_a_real_touch_both_sessions_escalate_once_and_then_agree(tmp_path: Path) -> None:
    """A touched home decoy alarms both sessions. The first one's plant writes a new file,
    which the second sees as a change too; the second one's plant keeps that file, and from
    then on neither sees a change."""
    first, _inside, home = planted(tmp_path)
    second = Decoys(tmp_path / "project", home=tmp_path / "home")
    assert second.plant() == []
    home.write_text("{}")
    assert first.changed() == [(home, "changed")]
    assert first.plant() == []
    assert second.changed() == [(home, "changed")]
    rewritten = home.read_bytes()
    assert second.plant() == []
    assert home.read_bytes() == rewritten
    assert first.changed() == [] and second.changed() == []


@pytest.mark.parametrize(
    "content",
    [
        fake_settings("global", "0" * 32),  # the other scope's form
        fake_settings("project", "X" * 32),  # a token plant never makes
        fake_settings("project", "0" * 32) + " ",  # anything beyond calu's form
        "[]",
    ],
)
def test_a_decoy_not_in_calus_form_is_written_anew(tmp_path: Path, content: str) -> None:
    """Only a file exactly in calu's form for its scope is kept; anything else at the
    project's decoy is replaced by a new file in that form."""
    decoys, inside, _home = planted(tmp_path)
    inside.write_text(content)
    assert decoys.plant() == []
    written = inside.read_bytes()
    assert written != content.encode() and is_fake_settings(written, "project")
    assert decoys.as_written(inside)


def test_a_decoy_in_calus_form_behind_a_linked_directory_is_not_kept(tmp_path: Path) -> None:
    """A link in place of the decoy folder, to a directory that holds a file in calu's form,
    is no decoy to keep: plant makes a real directory and leaves the target's file as it
    was."""
    decoys, inside, _home = planted(tmp_path)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    planted_there = fake_settings("project", "0" * 32)
    (elsewhere / inside.name).write_text(planted_there)
    folder = inside.parent
    for entry in folder.iterdir():
        entry.unlink()
    folder.rmdir()
    folder.symlink_to(elsewhere, target_is_directory=True)
    assert decoys.plant() == []
    assert not folder.is_symlink() and folder.is_dir()
    assert (elsewhere / inside.name).read_text() == planted_there
    assert inside.read_text() != planted_there


def home_as_project(tmp_path: Path, project: str) -> tuple[Decoys, Path]:
    """Plant the decoys of a session whose project directory is the user's home.

    Args:
        tmp_path: The test's directory. "home" is made in it, and "link", a link to it.
        project: "home" or "link": how the session names the project directory.

    Returns:
        The decoys, and the folder both files are in.
    """
    home = tmp_path / "home"
    home.mkdir()
    (tmp_path / "link").symlink_to(home, target_is_directory=True)
    decoys = Decoys(tmp_path / project, home=home)
    assert decoys.plant() == []
    return decoys, home / DIRECTORY


@pytest.mark.parametrize("project", ["home", "link"])
def test_decoys_in_one_folder_are_not_reported_next_to_each_other(
    tmp_path: Path, project: str
) -> None:
    """With the home as the project directory, both decoys lie in one folder. Untouched, they
    are no finding. A foreign file there is reported once, and a changed decoy as changed
    only."""
    decoys, folder = home_as_project(tmp_path, project)
    assert decoys.changed() == []
    (folder / "extra.py").write_text("x = 1\n")
    assert [(path.name, what) for path, what in decoys.changed()] == [("extra.py", "added")]
    (folder / "extra.py").unlink()
    (folder / HOME_FILE).write_text("{}")
    assert decoys.changed() == [(folder / HOME_FILE, "changed")]


def test_a_project_decoy_in_the_home_is_no_finding_for_other_sessions(tmp_path: Path) -> None:
    """A session in the home leaves its project decoy there. A session in another project does
    not report it while it is in calu's form, and reports it when it holds anything else."""
    _decoys, folder = home_as_project(tmp_path, "home")
    (tmp_path / "other").mkdir()
    other = Decoys(tmp_path / "other", home=tmp_path / "home")
    assert other.plant() == []
    assert other.changed() == []
    (folder / PROJECT_FILE).write_text("{}")
    assert other.changed() == [(folder / PROJECT_FILE, "added")]


def test_a_project_folder_that_links_to_the_homes_is_still_reported(tmp_path: Path) -> None:
    """A link from the project's decoy folder to the home's is no shared folder: it counts as
    replaced."""
    decoys, inside, home = planted(tmp_path)
    for entry in inside.parent.iterdir():
        entry.unlink()
    inside.parent.rmdir()
    inside.parent.symlink_to(home.parent, target_is_directory=True)
    assert (inside.parent, "replaced") in decoys.changed()


@pytest.mark.parametrize("failing", ["write", "replace"])
def test_a_failed_write_leaves_no_temporary_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failing: str
) -> None:
    """A full disk while a decoy is written is reported by plant, and calu's own temporary
    file is gone, so the next plant ends the matter."""
    decoys, inside, _home = planted(tmp_path)
    inside.write_text("{}")

    def full(*_args: object, **_kwargs: object) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    with monkeypatch.context() as patch:
        patch.setattr(os, failing, full)
        (problem,) = decoys.plant()
    assert str(inside) in problem and "No space left" in problem
    assert [entry.name for entry in inside.parent.iterdir()] == [inside.name]
    assert decoys.plant() == []
    assert decoys.changed() == []
