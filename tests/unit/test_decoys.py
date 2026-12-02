"""Decoy files (`calu.decoys`, requirement 83). The tests write into `tmp_path` only."""

import json
import subprocess
from pathlib import Path

from calu.decoys import EXCLUDE_LINE, Decoys


def test_plant_writes_both_files_keeps_the_project_one_out_of_git_and_changed_finds_a_touch(
    tmp_path: Path,
) -> None:
    """Both files hold made-up settings; the repository's local exclude file names the
    directory once, also after a second plant; a changed and a deleted file are reported."""
    project = tmp_path / "project"
    project.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=project, check=True)
    decoys = Decoys(project, home=tmp_path / "home")
    assert decoys.plant() == []
    inside, home = decoys.paths
    assert json.loads(inside.read_text())["scope"] == "project"
    assert json.loads(home.read_text())["scope"] == "global"
    status = subprocess.run(
        ["git", "status", "--porcelain"], cwd=project, capture_output=True, text=True, check=True
    )
    assert ".caro" not in status.stdout
    decoys.plant()
    exclude = (project / ".git/info/exclude").read_text().splitlines()
    assert exclude.count(EXCLUDE_LINE) == 1
    assert decoys.changed() == []
    inside.write_text("{}")
    home.unlink()
    assert sorted(decoys.changed()) == sorted([(inside, "changed"), (home, "deleted")])


def test_a_file_that_cannot_be_written_is_reported_and_not_compared(tmp_path: Path) -> None:
    """A home directory that is a file cannot hold the decoy: the problem is named, and the
    project's decoy is written and compared all the same."""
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
