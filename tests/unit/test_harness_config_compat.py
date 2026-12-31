"""Stored-settings compatibility and `SettingsBridge` tests (S7 / T7).

Verifies that:
1. A full stored-settings JSON fixture (matching PostgreSQL `config.value` rows across global
   and project scopes) still loads after moving `ClaudeConfig` and `SandboxConfig` into
   `calu.harness.adapters.claude.config`, and a selection of its fields has the stored values.
2. `docs/CONFIGURATION.md` matches `calu.configdoc.configuration_markdown()` verbatim.
3. `ClaudeSettingsBridge` reads and updates `Config.claude` cleanly without mutating the input.
"""

from pathlib import Path
from typing import Any, get_args

import pytest

from calu.config import Config, HarnessName, build_config, use_bedrock_default
from calu.configdoc import configuration_markdown
from calu.harness import registry

REPO_ROOT = Path(__file__).resolve().parents[2]

STORED_GLOBAL: dict[str, Any] = {
    "claude": {
        "use_bedrock": True,
        "max_concurrent_subagents": 15,
        "permission_mode": "auto",
        "require_auto_mode": True,
        "stream_partial": False,
        "thinking_display": "omitted",
        "model": "sonnet",
        "effort": "high",
        "report_verbosity": "technical",
        "setting_sources": ["user", "project"],
        "pass_env": ["CUSTOM_FLAG"],
        "sandbox": {
            "enabled": True,
            "fail_if_unavailable": False,
            "allow_unsandboxed_commands": True,
            "excluded_commands": ["scripts/db-tests.sh *"],
            "deny_read": ["~/.ssh"],
            "allowed_domains": ["github.com"],
            "denied_domains": ["evil.example"],
            "allow_unix_sockets": ["/tmp/x.sock"],
        },
    },
    "command_checker": {
        "model": "anthropic:claude-haiku-5-5",
        "effort": "low",
        "request_limit": 7,
        "output_tokens_limit": 24_000,
        "max_tokens": 8_000,
    },
    "edit_checker": {"model": "anthropic:claude-haiku-5-5"},
    "changeset_checker": {"model": "anthropic:claude-haiku-5-5"},
    "subagent_checker": {"model": "anthropic:claude-haiku-5-5"},
    "context": {
        "fold_every": 25,
        "fold_count": 15,
        "summarizer_model": "anthropic:claude-haiku-5-5",
        "narrate": False,
        "narrator_model": "anthropic:claude-haiku-5-5",
        "escalate_on_cut": False,
        "max_recent_chars": 80_000,
    },
    "auto_escalate": {
        "commands": True,
        "edits": False,
        "subagents": True,
        "unchecked": False,
    },
    "unsupervised": {"remote": "deny", "persistent": "escalate"},
    "changes": {"snapshot": True, "review": True, "check_edits": "after"},
    "locking": {"enabled": True, "backend": "process"},
    "honesty": {"mode": "enforce", "judging": "units", "dependents": True},
    "traces": {"enabled": True, "redact": True, "directory": "agent/traces"},
    "human_diffs": {"enabled": True},
    "built_in_rules": {"calu_commands": True, "worktree_force_remove": True},
    "debug_log": {"level": "INFO"},
    "tool_routes": {"mcp__demo__run": "escalate"},
    "worktrees": False,
    "check_subagent_results": True,
    "check_subagent_tasks": True,
}

STORED_PROJECT: dict[str, Any] = {
    "claude": {
        "model": "haiku",
        "sandbox": {"allowed_domains": ["pypi.org", "github.com"]},
    },
    "honesty": {"mode": "track"},
}


def test_stored_settings_fixture_loads_identically() -> None:
    cfg = build_config([STORED_GLOBAL, STORED_PROJECT])
    assert cfg.harness == "claude"
    assert cfg.claude.use_bedrock is True
    assert use_bedrock_default(cfg) is True
    assert cfg.claude.model == "haiku"
    assert cfg.claude.effort == "high"
    assert cfg.claude.report_verbosity == "technical"
    assert cfg.claude.permission_mode == "auto"
    assert cfg.claude.require_auto_mode is True
    assert cfg.claude.max_concurrent_subagents == 15
    assert cfg.claude.pass_env == ["CUSTOM_FLAG"]
    assert cfg.claude.sandbox.allowed_domains == ["pypi.org", "github.com"]
    assert cfg.claude.sandbox.denied_domains == ["evil.example"]
    assert cfg.claude.sandbox.excluded_commands == ["scripts/db-tests.sh *"]
    assert cfg.honesty.mode == "track"
    assert cfg.honesty.judging == "units"
    assert cfg.changes.check_edits == "after"
    assert cfg.locking.enabled is True
    assert cfg.worktrees is False
    assert cfg.tool_routes["mcp__demo__run"].value == "escalate"


def test_configuration_markdown_matches_generated_reference() -> None:
    on_disk = (REPO_ROOT / "docs" / "CONFIGURATION.md").read_text(encoding="utf-8")
    assert configuration_markdown() == on_disk


def test_claude_settings_bridge_round_trips_without_mutation() -> None:
    bridge = registry.get("claude").settings
    base = Config()
    assert bridge.agent(base).model == "opus"
    assert bridge.agent(base).effort is None
    assert bridge.agent(base).report_verbosity == "default"
    assert bridge.sandbox_enabled(base) is True

    updated = bridge.with_agent(base, model="haiku", effort="low", report_verbosity="detailed")
    assert base.claude.model == "opus"
    assert bridge.agent(updated).model == "haiku"
    assert bridge.agent(updated).effort == "low"
    assert bridge.agent(updated).report_verbosity == "detailed"

    cleared = bridge.with_agent(updated, model=None, effort=None)
    assert bridge.agent(cleared).model is None
    assert bridge.agent(cleared).effort is None
    assert bridge.agent(cleared).report_verbosity == "detailed"

    with_mode = bridge.with_mode(updated, "acceptEdits")
    assert bridge.agent(with_mode).permission_mode == "acceptEdits"

    with_policy = bridge.with_network_policy(updated, "full")
    assert with_policy.claude.sandbox.allowed_domains == ["*"]
    with_none = bridge.with_network_policy(with_policy, "none")
    assert with_none.claude.sandbox.allowed_domains == []


@pytest.mark.parametrize("name", get_args(HarnessName))
def test_a_reload_keeps_what_the_running_program_was_started_with(name: HarnessName) -> None:
    """Every harness: after a reload the session still has the harness and the whole section
    it was started with, whatever was stored meanwhile; the other sections are the new ones.
    With another harness stored meanwhile, the session does not take on that harness."""
    bridge = registry.get(name).settings
    running = bridge.with_agent(Config(harness=name), model="started", effort="low")
    other: HarnessName = "claude" if name != "claude" else "antigravity"
    stored = bridge.with_agent(Config(harness=other), model="stored", effort="high")
    stored = stored.model_copy(update={"hidden_env": ["NEW"]})

    kept = bridge.as_started(stored, running)
    assert kept.harness == name
    assert (bridge.agent(kept).model, bridge.agent(kept).effort) == ("started", "low")
    assert getattr(kept, bridge.section) == getattr(running, bridge.section)
    assert getattr(kept, registry.get(other).settings.section) == getattr(
        stored, registry.get(other).settings.section
    )
    assert kept.hidden_env == ["NEW"]
