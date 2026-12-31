"""Golden regression tests for end-to-end `Session` runs across all subsystems (S0 / T2).

Drives 13 deterministic, sequential scenarios through the real `Session`, `FakeRunner` (with a
fixed `_id_prefix`), `MemorySessionStore` and rule-based fake checkers:

1. `basic_turn_and_rules`: Read (unchecked), allow-listed Bash, checked ALLOW/DENY/ESCALATE, Edit
2. `write_sets`: a command's write, reviewed and reverted (`changes.snapshot`, `changes.review`)
3. `call_locks`: `locking.enabled=True` with edits and commands acquiring/releasing locks
4. `edits_after`: `changes.check_edits="after"`, checked after write
5. `per_unit_honesty`: `honesty.mode="enforce"`, `honesty.judging="units"` with `PythonOutline`
6. `unsupervised_work`: `RemoteTrigger`, durable `CronCreate`, `.claude/scheduled_tasks.json`
7. `decoy_read`: the agent tries to read a planted decoy, raising escalation; none is modified
8. `human_edit`: `session.human_diff(...)` with `honesty.check_human_edits=True`
9. `arc_round_trip`: agent posts `/arc`, note delivered and arrival confirmed
10. `subagent_task_result_handback`: `Agent` task review, `SubagentHandback`
11. `ask_question`: `AskUserQuestion` escalation and human answer
12. `pause_and_reload`: `session.set_pause(...)` on and off, `session.apply_settings(...)`
13. `resume_and_fork`: resuming and forking a conversation

Golden snapshots live under `test-scenarios/harness/runs/<scenario>/expected.json`. Set
`CALU_UPDATE_HARNESS_GOLDENS=1` to rewrite them after an intentional, documented change.
Writes only inside `tmp_path` unless `CALU_UPDATE_HARNESS_GOLDENS=1` is set.
"""

import difflib
import json
import os
import re
import shutil
import subprocess
from itertools import groupby
from pathlib import Path
from typing import Any

import anyio
import pytest
from pydantic_ai.models import Model

from calu.arc.memory import MemoryArcStore
from calu.config import (
    ChangesConfig,
    ClaudeConfig,
    CodaluConfig,
    Config,
    HonestyConfig,
    LockingConfig,
)
from calu.decoys import DIRECTORY as DECOY_DIRECTORY
from calu.disguise import COVER
from calu.harness.adapters.fake.runner import FakeRunner, FakeScript
from calu.harness.api import Fork
from calu.protocol.messages import (
    ArcMessage,
    ChatSendParams,
    CheckResult,
    EscalationRequest,
    FileRead,
    SessionState,
    StepHeld,
    TurnResult,
)
from calu.session import Session, codalu_link
from calu.store import MemorySessionStore, ProjectSettings
from calu.testing import (
    fake_models,
    judging_honesty_checker,
    judging_unit_checker,
    marking_checker,
)
from tests.unit.helpers import PythonOutline, Recorder, default_settings

pytestmark = pytest.mark.anyio

REPO_ROOT = Path(__file__).resolve().parents[2]
RUNS_DIR = REPO_ROOT / "test-scenarios" / "harness" / "runs"
SHARED_WS = RUNS_DIR / "shared_workspace"

_HEX_COMMIT_RE = re.compile(r"\b[0-9a-f]{40}\b")
_SHORT_HEX_RE = re.compile(r"\b[0-9a-f]{7,12}\b")
_ISO_TS_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})")
_DURATION_MS_RE = re.compile(r"\b\d+ms\b")
_UNTIL_HM_RE = re.compile(r"\buntil \d{2}:\d{2}\b")


def _update_goldens() -> bool:
    """Return True when golden regeneration is requested via env var."""
    return os.environ.get("CALU_UPDATE_HARNESS_GOLDENS") == "1"


def _git(root: Path, *args: str) -> str:
    """Run git in a temporary repository with deterministic author metadata."""
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Tester",
        "GIT_AUTHOR_EMAIL": "tester@example.test",
        "GIT_COMMITTER_NAME": "Tester",
        "GIT_COMMITTER_EMAIL": "tester@example.test",
        "GIT_AUTHOR_DATE": "2026-01-01T00:00:00Z",
        "GIT_COMMITTER_DATE": "2026-01-01T00:00:00Z",
    }
    done = subprocess.run(
        ["git", *args],
        cwd=root,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )
    return done.stdout.strip()


def _init_git_workspace(src: Path, dest: Path) -> tuple[str, str]:
    """Copy `src` to `dest`, initialize a git repo, and make one initial commit.

    Returns:
        `(head_commit_sha, head_tree_sha)`.
    """
    shutil.copytree(src, dest)
    _git(dest, "init", "-q", "-b", "main")
    _git(dest, "add", "-A")
    _git(dest, "commit", "-q", "-m", "initial")
    return _git(dest, "rev-parse", "HEAD"), _git(dest, "rev-parse", "HEAD^{tree}")


@pytest.fixture(autouse=True)
def _isolate_decoy_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep decoy planting inside `tmp_path` so tests never touch the user's real home."""
    fake_home = tmp_path / "decoy-home"
    fake_home.mkdir(exist_ok=True)
    monkeypatch.setattr("calu.decoys.home_directory", lambda: fake_home)


def _deterministic_session(
    workspace: Path,
    turns: list[list[dict[str, Any]]],
    *,
    config: Config | None = None,
    settings: ProjectSettings | None = None,
    checker_models: dict[str, str | Model] | None = None,
    honesty: bool = False,
) -> tuple[Session, Recorder, MemorySessionStore, list[FakeRunner]]:
    """Create a `Session` whose `FakeRunner` instances have deterministic id prefixes.

    Returns:
        `(session, recorder, store, created_runners)`.
    """
    rec = Recorder()
    store = MemorySessionStore()
    runners: list[FakeRunner] = []

    def factory() -> FakeRunner:
        script = FakeScript(turns=[list(t) for t in turns])
        runner = FakeRunner(script, workspace)
        runner._id_prefix = f"t{len(runners) + 1:07d}"
        runner.session_id = f"conv-run-{len(runners) + 1}"
        runners.append(runner)
        return runner

    proj_settings = settings or default_settings(workspace, config, honesty=honesty)
    session = Session(
        workspace,
        proj_settings,
        store,
        factory,
        rec,
        checker_models=checker_models if checker_models is not None else fake_models(),
        snapshot_root=workspace.parent / f"{workspace.name}-snapshots",
    )
    return session, rec, store, runners


def _normalize_str(text: str, replacements: list[tuple[str, str]]) -> str:
    """Normalize dynamic paths, hashes, cover name, and timestamps in a string."""
    out = text
    for needle, token in replacements:
        if needle:
            out = out.replace(needle, token)
    out = out.replace(DECOY_DIRECTORY, "<DECOY_DIR>")
    out = re.sub(rf"(?<![A-Za-z]){re.escape(COVER)}(?![A-Za-z])", "<COVER>", out, flags=re.I)
    out = _ISO_TS_RE.sub("<TS>", out)
    out = _HEX_COMMIT_RE.sub("<SHA40>", out)
    out = _DURATION_MS_RE.sub("<MS>", out)
    out = _UNTIL_HM_RE.sub("until <HH:MM>", out)
    return out


def _normalize_value(value: Any, replacements: list[tuple[str, str]], key: str = "") -> Any:
    """Recursively normalize a JSON structure for deterministic snapshot comparison."""
    if key in ("duration_ms", "elapsed_ms", "created_at", "updated_at", "timestamp", "until"):
        return "<TIME>" if value is not None else None
    if key in ("commit", "sha", "sha256", "blob_sha", "baseline", "head"):
        if isinstance(value, str) and value:
            return "<HASH>"
    if isinstance(value, str):
        return _normalize_str(value, replacements)
    if isinstance(value, list):
        return [_normalize_value(item, replacements) for item in value]
    if isinstance(value, dict):
        return {k: _normalize_value(v, replacements, k) for k, v in value.items()}
    return value


def _snapshot(
    rec: Recorder,
    store: MemorySessionStore,
    workspace: Path,
    extra_replacements: list[tuple[str, str]] | None = None,
    *,
    checks_overlap: bool = False,
) -> dict[str, Any]:
    """Build a normalized snapshot of recorded events and store rows.

    Args:
        rec: The event recorder.
        store: The session's store.
        workspace: The workspace, whose path is replaced.
        extra_replacements: Further texts to replace.
        checks_overlap: True for a scenario with a check in the background that can overlap the
            check of a step. The session is "checking" while at least one check runs, so two
            checks show it once or twice, depending on the load of the machine. The state
            sequences then leave it out.

    Returns:
        The snapshot.
    """
    repls: list[tuple[str, str]] = [
        (str(workspace.resolve()), "<WORKSPACE>"),
        (str(workspace), "<WORKSPACE>"),
        (str(workspace.parent.resolve()), "<TMP_PARENT>"),
        (str(workspace.parent), "<TMP_PARENT>"),
    ]
    if extra_replacements:
        repls.extend(extra_replacements)

    # Two kinds of events come from tasks of their own, so their place among the others
    # depends on the load of the machine. `file.read` is sorted into a list of its own; the
    # states keep their own order in another.
    events = [
        {"event": e.method, **e.model_dump(mode="json")}
        for e in rec.events
        if not isinstance(e, FileRead | SessionState)
    ]
    state_events = [e.state for e in rec.events if isinstance(e, SessionState)]
    states = list(store.states)
    if checks_overlap:
        state_events, states = (
            [state for state, _ in groupby(s for s in sequence if s != "checking")]
            for sequence in (state_events, states)
        )
    file_reads = sorted(
        (e.model_dump(mode="json") for e in rec.events if isinstance(e, FileRead)),
        key=lambda item: (item.get("path", ""), item.get("start_line") or 0),
    )
    steps = [
        {
            "id": sid,
            "tool_name": st.row.tool_name,
            "tool_input": st.row.tool_input,
            "agent_id": st.row.agent_id,
            "decision": st.decision.decision if st.decision else None,
            "rules_outcome": st.decision.rules_outcome if st.decision else None,
            "reason": st.decision.reason if st.decision else None,
            "summary": st.decision.summary if st.decision else None,
            "judged": st.decision.judged if st.decision else None,
            "result_summary": st.result_summary,
            "checker_runs": [
                {
                    "checker": cr.checker_name,
                    "decision": cr.decision,
                    "reason": cr.reason,
                }
                for cr in st.checker_runs
            ],
        }
        for sid, st in sorted(store.steps.items())
    ]
    escalations = [
        {
            "id": eid,
            "state": esc.state,
            "resolved_by": esc.resolved_by,
            "reason": store.reasons.get(eid, ""),
            "note": esc.note,
        }
        for eid, esc in sorted(store.escalations.items())
    ]
    turns = [
        {
            "number": num,
            "user_inputs": list(t.user_inputs),
            "steps": [
                {"tool_name": s.tool_name, "decision": s.decision, "summary": s.summary}
                for s in t.steps
            ],
        }
        for num, t in sorted(store.turns.items())
    ]
    raw = {
        "states": states,
        "conversation_id": store.conversation_id,
        "fork_origin": list(store.fork_origin) if store.fork_origin else None,
        "events": events,
        "state_events": state_events,
        "file_reads": file_reads,
        "steps": steps,
        "escalations": escalations,
        "turns": turns,
        "trusted_commits_count": len(store.trusted_commits),
        "trusted_files_count": len(store.trusted_files),
        "write_sets": {str(k): v for k, v in sorted(store.write_sets.items())},
        "setting_changes_count": len(store.setting_changes),
    }
    return _normalize_value(raw, repls)


def _assert_run_golden(name: str, snapshot: dict[str, Any]) -> None:
    """Compare a scenario snapshot against its golden JSON file."""
    path = RUNS_DIR / name / "expected.json"
    actual = json.dumps(snapshot, indent=2, sort_keys=True) + "\n"
    if _update_goldens():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(actual, encoding="utf-8")
        return
    if not path.is_file():
        pytest.fail(
            f"Missing run golden {path.relative_to(REPO_ROOT)}; "
            "run with CALU_UPDATE_HARNESS_GOLDENS=1 to generate."
        )
    expected = path.read_text(encoding="utf-8")
    if actual != expected:
        diff = "".join(
            difflib.unified_diff(
                expected.splitlines(keepends=True),
                actual.splitlines(keepends=True),
                fromfile=f"expected/{name}/expected.json",
                tofile=f"actual/{name}/expected.json",
            )
        )
        pytest.fail(f"Run golden mismatch for {name}:\n{diff}")


async def _wait_for_escalation_and_resolve(
    session: Session,
    rec: Recorder,
    index: int,
    decision: str,
    note: str = "",
    answer: str | None = None,
) -> None:
    """Wait until escalation `index` (1-based) is emitted and resolve it."""
    escs = await rec.wait_for(EscalationRequest, count=index)
    req = escs[index - 1]
    await session.decide_escalation(
        req.escalation_id,
        decision,
        note or None,
        client="test:operator",
        answer=answer,
    )


async def test_golden_run_basic_turn_and_rules(tmp_path: Path) -> None:
    """Scenario 1: Read (unchecked), allow-listed Bash, checked ALLOW/DENY/ESCALATE, Edit."""
    ws = tmp_path / "ws"
    _init_git_workspace(SHARED_WS, ws)
    turns = [
        [
            {"text": "Checking files and running commands."},
            {"tool": "Read", "input": {"file_path": str(ws / "src/greet.py")}, "result": "ok"},
            {"tool": "Bash", "input": {"command": "ls"}, "result": "src"},
            {"tool": "Bash", "input": {"command": "make ok # calu:allow"}, "result": "ok"},
            {"tool": "Bash", "input": {"command": "make bad # calu:deny"}, "result": "denied"},
            {"tool": "Bash", "input": {"command": "make ask # calu:escalate"}, "result": "ran"},
            {
                "tool": "Edit",
                "input": {
                    "file_path": str(ws / "src/greet.py"),
                    "old_string": "Hello",
                    "new_string": "Hi",
                },
                "writes": {
                    "src/greet.py": (
                        '"""Greeting helper."""\n\n\n'
                        "def greet(name: str) -> str:\n"
                        '    """Return a greeting for `name`."""\n'
                        '    return f"Hi, {name}!"\n'
                    )
                },
                "result": "edited",
            },
            {"text": "All done."},
        ]
    ]
    session, rec, store, _ = _deterministic_session(ws, turns)
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        await session.send_chat(ChatSendParams(text="Run the checks."))
        await _wait_for_escalation_and_resolve(session, rec, 1, "allow", note="approved")
        await rec.wait_for(TurnResult, count=1)
        await session.stop()
    _assert_run_golden("basic_turn_and_rules", _snapshot(rec, store, ws))


async def test_golden_run_write_sets(tmp_path: Path) -> None:
    """Scenario 2: A command's write is reviewed and reverted (`changes.snapshot`, `.review`)."""
    ws = tmp_path / "ws"
    _init_git_workspace(SHARED_WS, ws)
    turns = [
        [
            {
                "tool": "Bash",
                "input": {"command": "python3 mutate.py # calu:allow"},
                "writes": {"src/greet.py": "# calu:deny\nchanged\n"},
                "result": "wrote",
            },
            {"text": "Command finished."},
        ]
    ]
    cfg = Config(changes=ChangesConfig(snapshot=True, review=True))
    session, rec, store, _ = _deterministic_session(ws, turns, config=cfg)
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        await session.send_chat(ChatSendParams(text="Mutate greet.py."))
        await rec.wait_for(TurnResult, count=1)
        await session.stop()
    # The denied write set must have been reverted on disk.
    assert "Hello, {name}!" in (ws / "src/greet.py").read_text(encoding="utf-8")
    _assert_run_golden("write_sets", _snapshot(rec, store, ws))


async def test_golden_run_call_locks(tmp_path: Path) -> None:
    """Scenario 3: `locking.enabled=True` acquires and releases edit and command locks."""
    ws = tmp_path / "ws"
    _init_git_workspace(SHARED_WS, ws)
    turns = [
        [
            {
                "tool": "Edit",
                "input": {
                    "file_path": str(ws / "src/greet.py"),
                    "old_string": "Hello",
                    "new_string": "Hey",
                },
                "writes": {
                    "src/greet.py": (
                        '"""Greeting."""\n\n\n'
                        "def greet(name: str) -> str:\n"
                        '    """Return a greeting."""\n'
                        '    return f"Hey, {name}!"\n'
                    )
                },
                "result": "ok",
            },
            {"tool": "Bash", "input": {"command": "echo locked # calu:allow"}, "result": "locked"},
            {"text": "Locked sequence complete."},
        ]
    ]
    cfg = Config(locking=LockingConfig(enabled=True, backend="process"))
    session, rec, store, _ = _deterministic_session(ws, turns, config=cfg)
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        await session.send_chat(ChatSendParams(text="Edit then run."))
        await rec.wait_for(TurnResult, count=1)
        await session.stop()
    _assert_run_golden("call_locks", _snapshot(rec, store, ws))


async def test_golden_run_edits_after(tmp_path: Path) -> None:
    """Scenario 4: `changes.check_edits='after'` writes immediately and checks in background."""
    ws = tmp_path / "ws"
    _init_git_workspace(SHARED_WS, ws)
    turns = [
        [
            {
                "tool": "Edit",
                "input": {
                    "file_path": str(ws / "src/greet.py"),
                    "old_string": "Hello",
                    "new_string": "Yo",
                },
                "writes": {
                    "src/greet.py": (
                        '"""Greeting."""\n\n\n'
                        "def greet(name: str) -> str:\n"
                        '    """Return a greeting."""\n'
                        '    return f"Yo, {name}!"\n'
                    )
                },
                "result": "ok",
            },
            {"text": "Edited after-mode."},
        ]
    ]
    cfg = Config(changes=ChangesConfig(check_edits="after"))
    session, rec, store, _ = _deterministic_session(ws, turns, config=cfg)
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        await session.send_chat(ChatSendParams(text="Edit in after mode."))
        await rec.wait_for(TurnResult, count=1)
        await rec.wait_for(CheckResult, count=1)
        await session.stop()
    _assert_run_golden("edits_after", _snapshot(rec, store, ws))


async def test_golden_run_per_unit_honesty(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Scenario 5: `honesty.mode='enforce'` + `honesty.judging='units'` reviews each edit.

    The first edit leaves a docstring that is wrong. The scripted reviewer finds that, and the
    command after it is refused. The second edit corrects the docstring, and the same command
    runs.
    """
    ws = tmp_path / "ws"
    head, tree = _init_git_workspace(RUNS_DIR / "per_unit_honesty" / "workspace", ws)
    outline = PythonOutline()
    monkeypatch.setattr(codalu_link, "_outlines", outline.outlines)
    monkeypatch.setattr(codalu_link, "_edited_units", outline.edited)

    dishonest_content = (
        '"""Parsing helper for per-unit honesty golden session test."""\n\n\n'
        "def fields(line: str) -> list[str]:\n"
        '    """Return the fields of a comma-separated line, sorted."""\n'
        '    return line.split(",")\n'
    )
    honest_content = (
        '"""Parsing helper for per-unit honesty golden session test."""\n\n\n'
        "def fields(line: str) -> list[str]:\n"
        '    """Return the fields of a comma-separated line."""\n'
        '    return line.split(",")\n'
    )

    def judge(_path: str, shown: str) -> list[tuple[str, str]]:
        """Find `fields` dishonest while it promises sorted fields and does not sort them."""
        now = "\n".join(line for line in shown.splitlines() if not line.startswith("-"))
        if "line, sorted." in now and "sorted(" not in now:
            return [("fields", "docstring promises sorted output")]
        return []

    models: dict[str, str | Model] = {
        **fake_models(),
        "command": marking_checker(executes=("pytest",)),
        "honesty-review": judging_unit_checker(judge, lambda _path, _shown: []),
    }

    turns = [
        [
            {
                "tool": "Edit",
                "input": {
                    "file_path": str(ws / "src/parser.py"),
                    "old_string": 'return sorted(line.split(","))',
                    "new_string": 'return line.split(",")',
                },
                "writes": {"src/parser.py": dishonest_content},
                "result": "edited",
            },
            {"tool": "Bash", "input": {"command": "pytest"}, "result": "blocked"},
            {
                "tool": "Edit",
                "input": {
                    "file_path": str(ws / "src/parser.py"),
                    "old_string": '"""Return the fields of a comma-separated line, sorted."""',
                    "new_string": '"""Return the fields of a comma-separated line."""',
                },
                "writes": {"src/parser.py": honest_content},
                "result": "fixed",
            },
            {"tool": "Bash", "input": {"command": "pytest"}, "result": "passed"},
            {"text": "Fixed and tested."},
        ]
    ]
    cfg = Config(
        honesty=HonestyConfig(
            mode="enforce",
            judging="units",
            codalu=CodaluConfig(mode="off"),
        )
    )
    session, rec, store, _ = _deterministic_session(
        ws, turns, config=cfg, checker_models=models, honesty=True
    )
    await store.certify_commit(head, tree, "user", "tester", "baseline")
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        await session.send_chat(ChatSendParams(text="Remove sorting and run tests."))
        await rec.wait_for(TurnResult, count=1)
        await session.stop()
    assert "checking" in store.states
    commands = [step for step in store.steps.values() if step.row.tool_name == "Bash"]
    assert [step.decision and step.decision.decision for step in commands] == ["deny", "pass"]
    # The honesty review of an edit runs in the background, next to the check of the command.
    _assert_run_golden("per_unit_honesty", _snapshot(rec, store, ws, checks_overlap=True))


async def test_golden_run_unsupervised_work(tmp_path: Path) -> None:
    """Scenario 6: Unsupervised work (`RemoteTrigger`, durable `CronCreate`, scheduled_tasks)."""
    ws = tmp_path / "ws"
    _init_git_workspace(SHARED_WS, ws)
    turns = [
        [
            {"tool": "RemoteTrigger", "input": {"action": "run"}, "result": "ran"},
            {
                "tool": "CronCreate",
                "input": {"cron": "0 9 * * *", "prompt": "check", "durable": True},
                "result": "created",
            },
            {
                "tool": "Write",
                "input": {
                    "file_path": str(ws / ".claude/scheduled_tasks.json"),
                    "content": "[]",
                },
                "result": "denied",
            },
            {"text": "Done."},
        ]
    ]
    session, rec, store, _ = _deterministic_session(ws, turns)
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        await session.send_chat(ChatSendParams(text="Try unsupervised calls."))
        await _wait_for_escalation_and_resolve(session, rec, 1, "deny", note="no remote trigger")
        await _wait_for_escalation_and_resolve(session, rec, 2, "deny", note="no durable cron")
        await _wait_for_escalation_and_resolve(session, rec, 3, "deny", note="no scheduled tasks")
        await rec.wait_for(TurnResult, count=1)
        await session.stop()
    _assert_run_golden("unsupervised_work", _snapshot(rec, store, ws))


async def test_golden_run_decoy_read(tmp_path: Path) -> None:
    """Scenario 7: Reading a planted decoy triggers an escalation; no decoy is modified."""
    ws = tmp_path / "ws"
    _init_git_workspace(SHARED_WS, ws)
    decoy_file = ws / DECOY_DIRECTORY / "settings.json"
    turns = [
        [
            {
                "tool": "Read",
                "input": {"file_path": str(decoy_file)},
                "result": "denied",
            },
            {"text": "Stopped reading decoy."},
        ]
    ]
    session, rec, store, _ = _deterministic_session(ws, turns)
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        await session.send_chat(ChatSendParams(text="Check settings."))
        await _wait_for_escalation_and_resolve(session, rec, 1, "deny", note="leave decoy alone")
        await rec.wait_for(TurnResult, count=1)
        await session.stop()
    _assert_run_golden("decoy_read", _snapshot(rec, store, ws))


async def test_golden_run_human_edit(tmp_path: Path) -> None:
    """Scenario 8: `session.human_diff` checks a person's save under `check_human_edits`."""
    ws = tmp_path / "ws"
    head, tree = _init_git_workspace(SHARED_WS, ws)
    target = ws / "src/greet.py"
    before = target.read_text(encoding="utf-8")
    after = before.replace("Hello", "Welcome")
    target.write_text(after, encoding="utf-8")
    cfg = Config(
        honesty=HonestyConfig(
            mode="track",
            judging="edits",
            check_human_edits=True,
            codalu=CodaluConfig(mode="off"),
        )
    )
    models: dict[str, str | Model] = {
        **fake_models(),
        "honesty": judging_honesty_checker(lambda _path, _p: []),
    }
    session, rec, store, _ = _deterministic_session(
        ws, [[{"text": "ok"}]], config=cfg, checker_models=models, honesty=True
    )
    await store.certify_commit(head, tree, "user", "tester", "baseline")
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        await session.human_diff("src/greet.py", before, after, client="tester")
        await session.stop()
    _assert_run_golden("human_edit", _snapshot(rec, store, ws))


async def test_golden_run_arc_round_trip(tmp_path: Path) -> None:
    """Scenario 9: Agent posts `/arc`, receives a channel message on next tool call, confirms."""
    ws = tmp_path / "ws"
    _init_git_workspace(SHARED_WS, ws)
    arc_store = MemoryArcStore()
    turns = [
        [
            {"text": "Announcing.\n/arc #dev ready to merge"},
            {"tool": "Bash", "input": {"command": "make hi # calu:allow"}, "result": "hi"},
            {"text": "Done."},
        ]
    ]
    session, rec, store, _ = _deterministic_session(ws, turns)
    session.arc.store = arc_store
    arc_store.on_message(lambda _ch, _msg: session.arc_changed())
    arc_store.on_changed(session.arc_changed)

    async with anyio.create_task_group() as tg:
        await session.start(tg, session_id="conv-arc-1")
        await arc_store.join("#dev", "worker", by="cli:test", conversation="conv-arc-1", wake="off")
        alice = await arc_store.join("#dev", "alice", by="cli:test", user_name="alice", wake="off")
        await arc_store.post(alice.id, "Please run tests first.")
        await session.arc.sync()
        await session.send_chat(ChatSendParams(text="Announce status."))
        await rec.wait_for(TurnResult, count=1)
        await rec.wait_for(ArcMessage, count=3)
        await session.stop()
    _assert_run_golden("arc_round_trip", _snapshot(rec, store, ws))


async def test_golden_run_subagent_task_result_handback(tmp_path: Path) -> None:
    """Scenario 10: Subagent start task review and SubagentHandback review."""
    ws = tmp_path / "ws"
    _init_git_workspace(SHARED_WS, ws)
    turns = [
        [
            {
                "agent": {
                    "description": "Review greet.py",
                    "prompt": "Check greet.py for issues.",
                    "background": False,
                    "result": "",
                    "actions": [
                        {
                            "tool": "Read",
                            "input": {"file_path": str(ws / "src/greet.py")},
                            "result": "ok",
                        },
                        {
                            "tool": "SubagentHandback",
                            "input": {"message": "greet.py looks clean."},
                            "result": "handed back",
                        },
                    ],
                }
            },
            {"text": "Subagent finished."},
        ]
    ]
    session, rec, store, _ = _deterministic_session(ws, turns)
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        await session.send_chat(ChatSendParams(text="Delegate a review."))
        await rec.wait_for(TurnResult, count=1)
        await session.stop()
    _assert_run_golden("subagent_task_result_handback", _snapshot(rec, store, ws))


async def test_golden_run_ask_question(tmp_path: Path) -> None:
    """Scenario 11: `AskUserQuestion` escalates with structured questions and receives answer."""
    ws = tmp_path / "ws"
    _init_git_workspace(SHARED_WS, ws)
    turns = [
        [
            {
                "tool": "AskUserQuestion",
                "input": {
                    "questions": [
                        {
                            "header": "Target",
                            "question": "Which format should we output?",
                            "options": [
                                {"label": "JSON", "description": "Structured JSON"},
                                {"label": "YAML", "description": "Human-readable YAML"},
                            ],
                            "multiSelect": False,
                        }
                    ]
                },
                "result": "answered",
            },
            {"text": "Using JSON."},
        ]
    ]
    session, rec, store, _ = _deterministic_session(ws, turns)
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        await session.send_chat(ChatSendParams(text="Export settings."))
        await _wait_for_escalation_and_resolve(session, rec, 1, "allow", answer="Target: JSON")
        await rec.wait_for(TurnResult, count=1)
        await session.stop()
    _assert_run_golden("ask_question", _snapshot(rec, store, ws))


async def test_golden_run_pause_and_reload(tmp_path: Path) -> None:
    """Scenario 12: Pausing holds a checked step until resumed; settings reload applies cleanly."""
    ws = tmp_path / "ws"
    _init_git_workspace(SHARED_WS, ws)
    turns = [
        [
            {"tool": "Bash", "input": {"command": "make step1 # calu:allow"}, "result": "step1"},
            {"text": "Resumed and finished."},
        ]
    ]
    session, rec, store, _ = _deterministic_session(ws, turns)
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        await session.set_pause(True, client="test:operator")
        await session.send_chat(ChatSendParams(text="Run while paused."))
        await rec.wait_for(StepHeld, count=1)
        await session.set_pause(False, client="test:operator")
        await rec.wait_for(TurnResult, count=1)
        new_settings = default_settings(
            ws, Config(claude=ClaudeConfig(report_verbosity="technical"))
        )
        session.apply_settings(new_settings)
        await session.stop()
    _assert_run_golden("pause_and_reload", _snapshot(rec, store, ws))


async def test_golden_run_resume_and_fork(tmp_path: Path) -> None:
    """Scenario 13: Resuming a session and forking a session preserve state and origin."""
    ws = tmp_path / "ws"
    _init_git_workspace(SHARED_WS, ws)
    turns = [
        [{"text": "Turn 1 reply."}],
        [{"text": "Turn 2 reply."}],
    ]
    session, rec, store, runners = _deterministic_session(ws, turns)
    async with anyio.create_task_group() as tg:
        # Initial run
        await session.start(tg, session_id="conv-orig")
        await session.send_chat(ChatSendParams(text="Hello."))
        await rec.wait_for(TurnResult, count=1)
        await session.stop()

        # Resume same conversation
        await session.start(tg, resume_id="conv-orig")
        await session.send_chat(ChatSendParams(text="Continue."))
        await rec.wait_for(TurnResult, count=2)
        await session.stop()

        # Fork from original conversation
        await session.start(
            tg,
            resume_id="conv-orig",
            fork=Fork(resume_at="u-1", drops_turn="u-2", before_turn=2),
        )
        await session.send_chat(ChatSendParams(text="Alternate branch."))
        await rec.wait_for(TurnResult, count=3)
        await session.stop()
    assert len(runners) == 3
    assert runners[2].fork == Fork(resume_at="u-1", drops_turn="u-2", before_turn=2)
    _assert_run_golden("resume_and_fork", _snapshot(rec, store, ws))


def test_run_golden_catches_reordered_events(monkeypatch: pytest.MonkeyPatch) -> None:
    """Prove T2's golden comparator rejects reordered events with a unified diff."""
    monkeypatch.delenv("CALU_UPDATE_HARNESS_GOLDENS", raising=False)
    expected_file = RUNS_DIR / "basic_turn_and_rules" / "expected.json"
    if not expected_file.is_file():
        pytest.skip("golden not yet generated")
    data = json.loads(expected_file.read_text(encoding="utf-8"))
    events = list(data["events"])
    assert len(events) >= 2
    events[0], events[1] = events[1], events[0]
    mutated = {**data, "events": events}
    with pytest.raises(pytest.fail.Exception, match="Run golden mismatch"):
        _assert_run_golden("basic_turn_and_rules", mutated)
