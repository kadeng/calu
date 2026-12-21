"""Unit tests for `calu.harness.registry`, `ClaudeHarness`, and `FakeHarness` (S2).

Verifies lazy adapter loading, unknown harness rejection, `SessionSpec` forwarding, and
the `harness` configuration setting / CLI option. Writes only inside `tmp_path`.
"""

import subprocess
import sys
from pathlib import Path

import pytest

from calu import cli
from calu.config import Config
from calu.harness import registry
from calu.harness.adapters.claude.harness import CLAUDE_CAPABILITIES, ClaudeHarness
from calu.harness.adapters.fake.harness import FakeHarness
from calu.harness.adapters.fake.runner import FakeScript
from calu.harness.api import SessionSpec


def test_registry_resolves_claude_and_rejects_unknown_names() -> None:
    """`registry.get('claude')` returns `ClaudeHarness`; unknown names raise `UnknownHarness`."""
    assert registry.known() == ("claude", "antigravity", "pydantic_ai")
    harness = registry.get("claude")
    assert isinstance(harness, ClaudeHarness)
    assert (harness.name, harness.agent_name, harness.product_name) == (
        "claude",
        "Claude",
        "Claude Code",
    )
    assert harness.capabilities(Config()) == CLAUDE_CAPABILITIES
    with pytest.raises(registry.UnknownHarness, match="unknown coding harness 'missing'"):
        registry.get("missing")


def test_getting_claude_harness_does_not_import_agent_sdk() -> None:
    """Looking up `'claude'` in the registry must not import `claude_agent_sdk`."""
    code = (
        "import sys\n"
        "from calu.harness import registry\n"
        "h = registry.get('claude')\n"
        "assert h.name == 'claude'\n"
        "assert 'claude_agent_sdk' not in sys.modules\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr


def test_claude_harness_builds_sdk_runner_with_overrides(tmp_path: Path) -> None:
    """`ClaudeHarness.runner` passes on its section of the configuration, `system_append` and
    `hidden_env`."""
    from calu.harness.adapters.claude.sdk_runner import SdkRunner

    harness = registry.get("claude")
    spec = SessionSpec(
        workspace=tmp_path,
        config=harness.settings.with_agent(Config(), model="haiku", effort="low"),
        system_append="briefing text",
        hidden_env=frozenset({"SECRET_KEY"}),
    )
    runner = harness.runner(spec)
    assert isinstance(runner, SdkRunner)
    assert runner.gate_budget_s == pytest.approx(900.0)
    assert runner.config.model == "haiku"
    assert runner.config.effort == "low"
    assert runner.briefing == "briefing text"
    assert "SECRET_KEY" in runner.hidden_env


def test_fake_harness_builds_scripted_runner(tmp_path: Path) -> None:
    """`FakeHarness.from_script` constructs a `FakeRunner` for the given workspace."""
    from calu.harness.adapters.fake.runner import FakeRunner

    harness = FakeHarness.from_script(FakeScript(turns=[[{"text": "hi"}]]))
    runner = harness.runner(SessionSpec(workspace=tmp_path, config=Config()))
    assert isinstance(runner, FakeRunner)
    assert runner.gate_budget_s == pytest.approx(900.0)
    assert runner.workspace == tmp_path


def test_config_and_cli_accept_harness_option() -> None:
    """`Config.harness` defaults to `'claude'`; `calu run` and `calu start` accept `--harness`."""
    assert Config().harness == "claude"
    parser = cli.build_parser()
    for name in registry.known():
        run_args = parser.parse_args(["run", "--harness", name, "."])
        assert run_args.harness == name
        start_args = parser.parse_args(["start", "--harness", name, "."])
        assert start_args.harness == name


def test_pydantic_ai_harness_resolves_and_builds_runner(tmp_path: Path) -> None:
    """`registry.get('pydantic_ai')` returns `PydanticAiHarness` and builds `PydanticAiRunner`."""
    from calu.harness.adapters.pydantic_ai.harness import PydanticAiHarness
    from calu.harness.adapters.pydantic_ai.runner import PydanticAiRunner

    harness = registry.get("pydantic_ai")
    assert isinstance(harness, PydanticAiHarness)
    assert harness.name == "pydantic_ai"
    assert harness.conversations is not None
    spec = SessionSpec(
        workspace=tmp_path,
        config=harness.settings.with_agent(Config(), model="openai:gpt-4.1"),
        system_append="extra rules",
        hidden_env=frozenset({"SECRET_KEY"}),
    )
    runner = harness.runner(spec)
    assert isinstance(runner, PydanticAiRunner)
    assert runner.gate_budget_s is None
    assert runner.mode is None
    assert runner.capabilities.fork_at_turn is True
    assert runner.capabilities.model_switch is True
    assert runner.capabilities.subagents is False
