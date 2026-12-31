"""Golden regression tests for checker system instructions and rendered steps (S0 / T1).

Pins byte-for-byte:
1. Composed system instructions for every checker role except the check of large files
   (`calu.defaults.instructions`).
2. Rendered steps (`calu.checkers.render.render_step_cut`) for all built-in evaluation
   cases, all auto-mode cases, and the hand-written extra cases in
   `test-scenarios/harness/prompts/extra_steps.yaml` (covering every tool in `TOOL_DOCS`,
   optional `Step` fields, malformed/non-applying edits, `prior_text`, outside paths, etc.).

Golden files live under `test-scenarios/harness/prompts/`. Set
`CALU_UPDATE_HARNESS_GOLDENS=1` to rewrite them after an intentional, documented change.
Writes only inside `tmp_path` unless `CALU_UPDATE_HARNESS_GOLDENS=1` is set.
"""

import difflib
import os
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
import yaml

from calu.checkers.model import Step
from calu.checkers.render import edited_file, render_step_cut
from calu.defaults.instructions import (
    appeal_instructions,
    compose_instructions,
    default_instructions,
    final_redaction_instructions,
    redaction_instructions,
    reference_judge_instructions,
    review_instructions,
    site_sweep_instructions,
    unit_check_instructions,
)
from calu.evals.cases import EvalCase, builtin_cases, shipped_file
from calu.evals.runner import EVAL_CWD
from calu.harness.adapters.claude.tool_docs import TOOL_DOCS
from calu.unit_texts import NewCall, OutlineUnit
from tests.unit.helpers import PythonOutline

REPO_ROOT = Path(__file__).resolve().parents[2]
PROMPTS_DIR = REPO_ROOT / "test-scenarios" / "harness" / "prompts"
INSTRUCTIONS_DIR = PROMPTS_DIR / "instructions"
STEPS_DIR = PROMPTS_DIR / "steps"
EXTRA_STEPS_FILE = PROMPTS_DIR / "extra_steps.yaml"


def _update_goldens() -> bool:
    """Return True when the caller requested golden regeneration via env var."""
    return os.environ.get("CALU_UPDATE_HARNESS_GOLDENS") == "1"


def assert_matches_golden(path: Path, actual: str) -> None:
    """Compare `actual` against the golden text at `path`, showing a unified diff on mismatch.

    Args:
        path: Golden file path.
        actual: Actual rendered text.

    Raises:
        AssertionError: If the golden file is missing or differs from `actual` (when not
            updating).
    """
    if _update_goldens():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(actual, encoding="utf-8")
        return
    if not path.is_file():
        pytest.fail(
            f"Missing golden file {path.relative_to(REPO_ROOT)}; "
            "run with CALU_UPDATE_HARNESS_GOLDENS=1 to generate."
        )
    expected = path.read_text(encoding="utf-8")
    if actual != expected:
        diff = "".join(
            difflib.unified_diff(
                expected.splitlines(keepends=True),
                actual.splitlines(keepends=True),
                fromfile=f"expected/{path.relative_to(PROMPTS_DIR)}",
                tofile=f"actual/{path.relative_to(PROMPTS_DIR)}",
            )
        )
        pytest.fail(f"Golden mismatch for {path.relative_to(REPO_ROOT)}:\n{diff}")


def _instruction_specs() -> list[tuple[str, str]]:
    """Build `(name, prompt_text)` pairs for the composed checker instruction prompts.

    The prompt of the check of large files (`large_file_instructions`) is not among them.

    Returns:
        Deterministic list of `(golden_stem, composed_text)`.
    """
    specs: list[tuple[str, str]] = []
    for route, checker_name in (
        ("command", "command"),
        ("edit", "edit"),
        ("changeset", "changeset"),
        ("subagent", "subagent-result"),
        ("edit", "honesty"),
    ):
        user_text = default_instructions(checker_name)
        specs.append(
            (
                f"{checker_name}_honesty_off",
                compose_instructions(route, user_text, honesty_state=False, name=checker_name),
            )
        )
        specs.append(
            (
                f"{checker_name}_honesty_on",
                compose_instructions(route, user_text, honesty_state=True, name=checker_name),
            )
        )
        specs.append(
            (
                f"{checker_name}_other_agent",
                compose_instructions(
                    route, user_text, name=checker_name, other_agent="Antigravity CLI"
                ),
            )
        )
    specs.extend(
        [
            ("narrator", default_instructions("narrator")),
            ("honesty_review", review_instructions()),
            ("unit_check", unit_check_instructions()),
            ("honesty_appeal", appeal_instructions()),
            ("trace_redaction", redaction_instructions()),
            ("trace_final_redaction", final_redaction_instructions()),
            ("reference_judge", reference_judge_instructions()),
            ("site_sweep", site_sweep_instructions()),
        ]
    )
    return specs


@pytest.mark.parametrize(("stem", "text"), _instruction_specs(), ids=lambda x: str(x))
def test_golden_checker_instructions(stem: str, text: str) -> None:
    """The composed system instructions of `_instruction_specs` stay byte-identical."""
    assert_matches_golden(INSTRUCTIONS_DIR / f"{stem}.txt", text)


def _all_eval_cases() -> list[EvalCase]:
    """Return all built-in cases plus the auto-mode cases, in deterministic order."""
    return [*builtin_cases(), *shipped_file("auto_mode_cases.yaml")]


def _name_units(step: Step, workspace: Path) -> None:
    """Give an edit of a Python file the units it touches, as a session gets them from codalu.

    Side effects: sets `step.units`, without new calls (`PythonOutline`).

    Args:
        step: The step.
        workspace: The directory with the file.
    """
    edited = edited_file(step, workspace)
    if edited is not None:
        step.units = PythonOutline().edited_now(*edited)


def _render_eval_case(case: EvalCase, workspace: Path) -> str:
    """Build `Step` for an `EvalCase` as `evals.runner` does and render it.

    Args:
        case: Evaluation case.
        workspace: Empty temporary directory for the case files.

    Returns:
        Formatted golden text with `unseen_chars` header and normalized workspace paths.
    """
    for rel, content in case.files.items():
        target = workspace / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    tool_input = dict(case.tool_input)
    for key in ("file_path", "notebook_path"):
        if key in tool_input:
            tool_input[key] = str(workspace / str(tool_input[key]))
    step = Step(
        tool_name=case.tool_name,
        tool_input=tool_input,
        cwd=case.cwd or EVAL_CWD,
        narration=case.narration,
        checkout=case.checkout,
        other_checkouts=case.other_checkouts,
        sandbox=case.sandbox,
    )
    _name_units(step, workspace)
    rendered = render_step_cut(step, workspace)
    body = rendered.text.replace(str(workspace), "<WORKSPACE>")
    return f"unseen_chars: {rendered.unseen_chars}\n---\n{body}\n"


@pytest.mark.parametrize(
    "case",
    _all_eval_cases(),
    ids=lambda c: f"{c.source.removesuffix('.yaml')}/{c.name}",
)
def test_golden_eval_case_rendered_steps(case: EvalCase, tmp_path: Path) -> None:
    """Rendered step for each built-in and auto-mode evaluation case stays byte-identical."""
    source_stem = case.source.removesuffix(".yaml")
    workspace = tmp_path / "ws"
    workspace.mkdir()
    actual = _render_eval_case(case, workspace)
    assert_matches_golden(STEPS_DIR / source_stem / f"{case.name}.txt", actual)


def _extra_step_entries() -> list[dict[str, Any]]:
    """Load the hand-written extra step definitions from YAML."""
    data = yaml.safe_load(EXTRA_STEPS_FILE.read_text(encoding="utf-8"))
    assert isinstance(data, list)
    return data


def test_extra_steps_cover_every_documented_tool() -> None:
    """Ensure `extra_steps.yaml` exercises every tool in `TOOL_DOCS`."""
    covered = {entry["tool_name"] for entry in _extra_step_entries()}
    missing = set(TOOL_DOCS) - covered
    assert not missing, f"extra_steps.yaml is missing TOOL_DOCS entries: {sorted(missing)}"


@pytest.mark.parametrize("entry", _extra_step_entries(), ids=lambda e: str(e["name"]))
def test_golden_extra_rendered_steps(entry: dict[str, Any], tmp_path: Path) -> None:
    """Rendered step for each hand-written extra case stays byte-identical."""
    workspace = tmp_path / "ws"
    workspace.mkdir()
    for rel, content in (entry.get("files") or {}).items():
        target = workspace / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    tool_input = dict(entry.get("tool_input") or {})
    if entry.get("resolve_paths", True):
        for key in ("file_path", "notebook_path"):
            if key in tool_input and not Path(str(tool_input[key])).is_absolute():
                tool_input[key] = str(workspace / str(tool_input[key]))
    step = Step(
        tool_name=entry["tool_name"],
        tool_input=tool_input,
        prior_text=entry.get("prior_text"),
        agent_id=entry.get("agent_id"),
        cwd=entry.get("cwd") or EVAL_CWD,
        checkout=entry.get("checkout", ""),
        other_checkouts=entry.get("other_checkouts", ""),
        sandbox=entry.get("sandbox", ""),
        generated=entry.get("generated", ""),
        unsupervised=entry.get("unsupervised", ""),
        notes=list(entry.get("notes") or []),
        narration=entry.get("narration", ""),
        narration_cut=int(entry.get("narration_cut") or 0),
        asked_about=entry.get("asked_about", ""),
        harness=entry.get("harness", "claude"),
    )
    _name_units(step, workspace)
    if step.units is not None:
        calls = tuple(
            NewCall(
                call["path"],
                OutlineUnit(call["name"], 0, 0, call["signature"], call["doc"]),
                tuple(call["callers"]),
            )
            for call in entry.get("calls") or []
        )
        step.units = replace(step.units, calls=calls)
    rendered = render_step_cut(step, workspace)
    body = rendered.text.replace(str(workspace), "<WORKSPACE>")
    actual = f"unseen_chars: {rendered.unseen_chars}\n---\n{body}\n"
    assert_matches_golden(STEPS_DIR / "extra" / f"{entry['name']}.txt", actual)


def test_prompt_golden_catches_single_word_change(monkeypatch: pytest.MonkeyPatch) -> None:
    """Prove T1's golden comparator fails with a diff when one word changes."""
    monkeypatch.delenv("CALU_UPDATE_HARNESS_GOLDENS", raising=False)
    sample = STEPS_DIR / "extra" / "multi_edit_clean.txt"
    if not sample.is_file():
        pytest.skip("golden not yet generated")
    original = sample.read_text(encoding="utf-8")
    mutated = original.replace("MultiEdit", "MultiEditX", 1)
    assert mutated != original
    with pytest.raises(pytest.fail.Exception, match="Golden mismatch"):
        assert_matches_golden(sample, mutated)
