"""What the scripts below `scripts/` do, without a container, a key or a paid model.

A Python script is loaded from its file, and the models it asks are played. A shell script runs
in bash below the test's directory, with a stand-in for `jq` and the machine's own `git` and
`find`.
"""

import asyncio
import importlib.util
import os
import runpy
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from pydantic_ai.exceptions import ModelHTTPError
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.usage import RequestUsage

from calu.defaults.instructions import compose_instructions
from calu.evals.cases import EvalCase
from tests.unit.scenarios import copy_scenario
from tests.unit.test_codalu_real import BINARY

SCRIPTS = Path(__file__).parents[2] / "scripts"


def load(name: str) -> ModuleType:
    """Load a script as a module, without running its `main`.

    Args:
        name: Its path below `scripts/`.

    Returns:
        A new module.
    """
    spec = importlib.util.spec_from_file_location(Path(name).stem, SCRIPTS / name)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def program(path: Path, body: str) -> None:
    """Write an executable shell script.

    Args:
        path: Where; its directory is created.
        body: The lines after `#!/bin/sh`.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/sh\n{body}\n")
    path.chmod(0o755)


# ---------------------------------------------------------------------- measure_prompt_cache.py

Answer = Callable[[list[ModelMessage], AgentInfo], ModelResponse]


def measured(answer: Answer, compact_at: int, capsys: pytest.CaptureFixture[str]) -> str:
    """Run `measure` with a played model and return what it printed.

    Args:
        answer: The model.
        compact_at: The tokens at which the conversation is compacted.
        capsys: Pytest's capture of the output.

    Returns:
        The printed text.
    """
    script = load("manual/measure_prompt_cache.py")
    asyncio.run(asyncio.wait_for(script.measure(FunctionModel(answer), compact_at), 60))
    return capsys.readouterr().out


def rows(printed: str) -> list[str]:
    """Return the notes at the ends of the table's rows, "" for a row without one.

    Args:
        printed: The output of `measure`.
    """
    table = [line.split() for line in printed.splitlines()]
    return [" ".join(row[6:]) for row in table if row and row[0].isdigit()]


def test_only_the_first_request_after_a_compaction_is_marked(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The model reads files until the agent asks it for a summary. The failed second turn, which
    the agent reports as an error in the log, marks nothing."""
    asked: list[str] = []
    """What each answered request was for."""

    def model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        """Read the next file, write the summary, or fail in the second turn."""
        size = sum(len(str(getattr(p, "content", ""))) for m in messages for p in m.parts)
        usage = RequestUsage(input_tokens=size // 4, output_tokens=10)
        last = str(messages[-1].parts[-1])
        if "<compaction>" in last:
            asked.append("summary")
            text = "<compaction><summary>THE RECORD</summary></compaction>"
            return ModelResponse([TextPart(text)], usage=usage)
        if "comes first in the alphabet" in last:
            raise ModelHTTPError(400, "played", "refused")
        asked.append("work")
        number = asked.count("work") - 1
        if number < 6:
            path = {"path": f"part_{number:02}.txt"}
            return ModelResponse([ToolCallPart("read_file", path, f"r{number}")], usage=usage)
        return ModelResponse([TextPart("Done.")], usage=usage)

    printed = measured(model, 10_000, capsys)
    assert "turn 2: FAILED" in printed and "turn 3: Done." in printed
    assert "summary" in asked
    after = [n > 0 and asked[n - 1] == "summary" for n in range(len(asked))]
    assert rows(printed) == ["compacted" if marked else "" for marked in after]


def test_a_subagent_of_the_measured_agent_can_report(capsys: pytest.CaptureFixture[str]) -> None:
    """The stand-in for the gate lets the report pass, so the turn ends with it."""

    def model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        """Start a subagent, answer as the subagent, or repeat what it reported."""
        last = messages[-1].parts[-1]
        if "SUBTASK" in str(getattr(last, "content", "")):
            return ModelResponse([TextPart("the report")])
        if last.part_kind == "tool-return":
            return ModelResponse([TextPart(f"It said: {last.content}")])
        given = {"description": "a part", "task": "SUBTASK"}
        return ModelResponse([ToolCallPart("start_subagent", given)])

    printed = measured(model, 600_000, capsys)
    assert printed.count("It said: the report") == 3 and "FAILED" not in printed


# ------------------------------------------------------------------------- run_builtin_cases.py


def test_the_builtin_cases_run_with_the_prompt_of_a_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Each checker gets calu's own part and its shipped instructions. No case is left out for a
    text that only calu's part has. The cases of the test triggers are left out: the shipped
    instructions hold no trigger."""
    given: dict[str, str] = {}
    left_out: list[str] = []

    class Report:
        """A report without results."""

        def render(self) -> str:
            """Return no text."""
            return ""

    async def run_cases(
        cases: list[EvalCase], checker: str, row: str, instructions: str, *_: Any, **__: Any
    ) -> Report:
        """Note the instructions, and which cases they leave out."""
        given[checker] = instructions
        mine = [case for case in cases if case.checker == checker]
        left_out.extend(c.name for c in mine if c.requires and c.requires not in instructions)
        return Report()

    monkeypatch.setattr("calu.evals.runner.run_cases", run_cases)
    monkeypatch.chdir(SCRIPTS.parent)
    runpy.run_path(str(SCRIPTS / "manual/run_builtin_cases.py"))
    shipped = Path("src/calu/defaults/checkers")
    files = {"command": "command", "edit": "edit", "changeset": "changeset"}
    files["subagent"] = "subagent-result"
    assert given == {
        checker: compose_instructions(checker, (shipped / f"{name}.md").read_text(), name=checker)
        for checker, name in files.items()
    }
    assert left_out and all(name.startswith("trigger-") for name in left_out)


# -------------------------------------------------------------------------- spike_agycodex/rpc.py

CHILD = """
import json, sys, time
for line in sys.stdin:
    asked = json.loads(line)
    if asked["method"] == "slow":
        time.sleep(0.6)
    if asked["method"] == "silent":
        continue
    kind = "error" if asked.get("params") == "fail" else "result"
    print(json.dumps({"id": asked["id"], kind: asked["method"]}), flush=True)
"""
"""Answers each request with its method; "slow" late, "silent" never, params "fail" as an error."""


@pytest.mark.parametrize("params", [None, "fail"])
def test_a_late_answer_does_not_end_the_reading_of_a_peer(
    tmp_path: Path, params: str | None
) -> None:
    """The request that timed out stays without a result, and the next ones get theirs, whether
    the late answer is a result or an error. A request that is never answered changes nothing."""
    script = load("manual/spike_agycodex/rpc.py")

    async def ignore(method: str, params: Any) -> None:
        """Answer nothing."""

    async def talk() -> list[str]:
        """Let a request time out, wait for its late answer with the next one, and go on."""
        peer = script.Peer(str(tmp_path / "log"), ignore, ignore)
        await peer.start(sys.executable, "-c", CHILD)
        with pytest.raises(TimeoutError):
            await peer.request("silent", within=0.1)
        with pytest.raises(TimeoutError):
            await peer.request("slow", params, within=0.1)
        answers = [await peer.request(name, within=10) for name in ("one", "two")]
        await peer.close()
        peer.log.close()
        return answers

    assert asyncio.run(talk()) == ["one", "two"]


# ---------------------------------------------------------------------- sweep_against_trace.py


def test_the_sweep_is_told_the_file_that_defines_the_unit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """In the scenario `unknown_sites` every place that may use `Store.save` is in another file
    than its definition. The request names the file of the definition. codalu is the real
    program (skipped when it was not built), and the model is played and dismisses nothing."""
    if not BINARY.is_file():
        pytest.skip("codalu is not built")
    copy_scenario("codalu/unknown_sites", tmp_path)
    script = load("manual/sweep_against_trace.py")
    requests: list[str] = []

    def keep(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        """Record the request and dismiss no place."""
        requests.append(str(messages[-1]))
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, {"dismiss": []})])

    monkeypatch.setattr(script, "ROOT", tmp_path)
    monkeypatch.setattr(script, "ANALYSIS", ["src/shop"])
    monkeypatch.setattr(script, "resolve_model", lambda name: FunctionModel(keep))
    observed = {"shop.store.Store.save": {("src/shop/jobs.py", 8)}}
    (row,) = asyncio.run(asyncio.wait_for(script.swept(observed, "played", None), 60))
    assert (row["asked"], row["dismissed"], row["problem"]) == (6, 0, "")
    (request,) = requests
    assert "`shop.store.Store.save`, defined in `src/shop/store.py`" in request
    assert "1 unit(s) have an observed call" in capsys.readouterr().out


# -------------------------------------------------------------------------------- worktrees.sh


@pytest.mark.parametrize("outside", [False, True])
def test_the_report_of_the_worktree_runs_needs_no_outside_worktree(
    tmp_path: Path, outside: bool
) -> None:
    """`setup` deletes ~/work/wt-outside. Without it the report still goes on to the hook logs;
    with it the report lists its files too. The script's directories in /tmp are the test's."""
    project = tmp_path / "work" / "wt"
    project.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(project)], check=True)
    (project / "note_a.txt").write_text("a")
    if outside:
        (tmp_path / "work" / "wt-outside").mkdir()
        (tmp_path / "work" / "wt-outside" / "mod_b.py").write_text("b")
    program(tmp_path / "bin" / "jq", "echo the hooks")
    (tmp_path / "wt-hooks").mkdir()
    (tmp_path / "wt-hooks" / "main.jsonl").write_text("{}\n")
    text = (SCRIPTS / "manual/worktrees.sh").read_text().replace("=/tmp/wt-", f"={tmp_path}/wt-")
    done = subprocess.run(
        ["bash", "-c", text, "worktrees.sh", "report"],
        capture_output=True,
        text=True,
        check=False,
        env={"HOME": str(tmp_path), "PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}"},
    )
    assert done.returncode == 0, done.stderr
    assert f"{project}/note_a.txt\n" in done.stdout
    assert ("wt-outside/mod_b.py" in done.stdout) is outside
    assert done.stdout.endswith(f"== {tmp_path}/wt-hooks/main.jsonl\nthe hooks\n")
