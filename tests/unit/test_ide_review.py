"""`ide.git.*`: commits, diffs and comments on their lines, through the bridge to a fake session."""

from pathlib import Path

import pytest

from calu.credentials import CredentialStore
from tests.unit.ide_helpers import Failed, bridged
from tests.unit.test_git_changes import commit, git
from tests.unit.test_ide_bridge import no_place_file, own_runtime_directory
from tests.unit.test_protocol_server import served

__all__ = ["no_place_file", "own_runtime_directory"]

pytestmark = pytest.mark.anyio


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """Make a repository whose directory `app` a session works in, with one commit."""
    root = tmp_path / "repo"
    (root / "app").mkdir(parents=True)
    git(root, "init", "-q", "-b", "main")
    git(root, "config", "user.name", "Ada")
    git(root, "config", "user.email", "ada@example.org")
    (root / "app" / "jobs.py").write_text("def run():\n    return 1\n")
    (root / "notes.txt").write_text("first\n")
    commit(root, "Add the jobs")
    return root


async def test_a_comment_on_a_line_reaches_the_agent_with_what_the_person_saw(
    project: Path, store: CredentialStore
):
    """The session works in a directory below the repository's top level. Between the diff and the
    comment the agent edits the file again, so the line has another number and another text."""
    (project / "app" / "jobs.py").write_text("import os\n\n\ndef run():\n    return 2\n")
    (project / "notes.txt").write_text("")
    async with served(project / "app", [[{"text": "Looking."}]]) as run:
        async with bridged(project, store) as editor:
            await editor.request("ide.attach", {"address": run.address, "token": run.token})
            await editor.call("session.start")

            log = await editor.request("ide.git.log")
            assert (log["branch"], log["uncommitted"], log["more"]) == ("main", 2, False)
            assert [(c["subject"], c["author"]) for c in log["commits"]] == [
                ("Add the jobs", "Ada")
            ]

            diff = await editor.request("ide.git.diff", {"commit": None})
            jobs, notes = diff["files"]
            assert (jobs["path"], notes["path"]) == ("app/jobs.py", "notes.txt")
            (hunk,) = jobs["diff"]["hunks"]
            assert hunk["lines"][-2:] == ["-    return 1", "+    return 2"]
            whole = await editor.request("ide.git.file", {"old": jobs["old"], "new": jobs["new"]})
            assert whole == jobs["diff"]

            (project / "app" / "jobs.py").write_text("pass\n")
            sent = await editor.request(
                "ide.git.comment",
                {
                    "commit": None,
                    "path": jobs["path"],
                    "old": jobs["old"],
                    "new": jobs["new"],
                    "side": "after",
                    "line": 5,
                    "text": "Why 2?",
                },
            )
            comment = sent["comment"]
            assert (comment["path"], comment["ref"], comment["text"]) == (
                "jobs.py",
                "HEAD",
                "Why 2?",
            )
            assert (comment["before"]["start_line"], comment["before"]["text"]) == (
                2,
                "    return 1",
            )
            (heard,) = await editor.wait_event("user.input")
            assert heard["text"].startswith("[User comment on a diff against HEAD of `jobs.py`]")
            assert "    return 2" in heard["text"] and heard["text"].endswith("Why 2?")


async def test_a_comment_on_a_removed_line_of_a_commit_names_the_commit(
    project: Path, store: CredentialStore
):
    """The file is outside the session's directory, and its lines hold a carriage return, which an
    editor counts as a line break and git does not."""
    (project / "notes.txt").write_text("10 %\r20 %\r30 %\nkept\nold\n")
    commit(project, "Notes")
    (project / "notes.txt").write_text("10 %\r20 %\r30 %\nkept\n")
    last = commit(project, "Drop a note")
    async with served(project / "app", [[{"text": "Looking."}]]) as run:
        async with bridged(project, store) as editor:
            await editor.request("ide.attach", {"address": run.address, "token": run.token})
            await editor.call("session.start")
            (file,) = (await editor.request("ide.git.diff", {"commit": last}))["files"]
            (hunk,) = file["diff"]["hunks"]
            assert hunk["lines"][-1] == "-old"
            sent = await editor.request(
                "ide.git.comment",
                {
                    "commit": last,
                    "path": file["path"],
                    "old": file["old"],
                    "new": file["new"],
                    "side": "before",
                    "line": 3,
                    "text": "Keep it.",
                },
            )
            comment = sent["comment"]
            assert (comment["path"], comment["before"]["text"]) == ("../notes.txt", "old")
            assert comment["ref"] == f"the parent of commit {last[:12]}"


async def test_requests_that_cannot_be_answered_say_why(
    project: Path, tmp_path: Path, store: CredentialStore
):
    async with bridged(project, store) as editor:
        with pytest.raises(Failed) as refused:
            await editor.request("ide.git.log")
        assert refused.value.code == -32015
        (tmp_path / "plain").mkdir()
        async with served(tmp_path / "plain", []) as run:
            await editor.request("ide.attach", {"address": run.address, "token": run.token})
            with pytest.raises(Failed, match="not a git repository") as no_git:
                await editor.request("ide.git.log")
            assert no_git.value.code == -32040
        async with served(project, []) as run:
            await editor.request("ide.attach", {"address": run.address, "token": run.token})
            for method, params in (
                ("ide.git.diff", {"commit": "HEAD"}),
                ("ide.git.log", {"limit": 0}),
                ("ide.git.log", {"skip": "1"}),
                ("ide.git.comment", {"path": "notes.txt", "side": "after", "line": 1}),
                ("ide.git.comment", {"path": "notes.txt", "side": "left", "line": 1, "text": "x"}),
            ):
                with pytest.raises(Failed) as wrong:
                    await editor.request(method, params)
                assert wrong.value.code == -32602, method
