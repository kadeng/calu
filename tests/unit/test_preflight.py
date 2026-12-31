"""Start-up warnings: sandbox tools, checker API keys, write sets; the sandbox settings."""

import json
import os
import subprocess
from pathlib import Path

import pytest

from calu import logins, preflight
from calu.config import (
    AutoEscalate,
    ChangesConfig,
    CheckerConfig,
    ClaudeConfig,
    ClockConfig,
    Config,
    ContextConfig,
    HonestyConfig,
    SandboxConfig,
)
from calu.db import place
from calu.db.target import Target
from calu.harness.adapters.claude import preflight as claude_preflight
from calu.harness.adapters.claude.sdk_runner import SdkRunner
from calu.herd import STALE_AFTER_S
from calu.store.config import CheckerDefinition


def test_sandbox_settings_document_matches_the_spike():
    settings = SandboxConfig().settings()["sandbox"]
    assert settings["enabled"] is True
    assert settings["failIfUnavailable"] is True
    assert settings["allowUnsandboxedCommands"] is False
    # Claude Code must not approve sandboxed Bash itself: auto mode is the second opinion (D5).
    assert settings["autoAllowBashIfSandboxed"] is False
    assert "~/.config/calu" in settings["filesystem"]["denyRead"]
    assert "~/.claude/.credentials.json" in settings["filesystem"]["denyRead"]
    # No domain is allowed, so the sandbox blocks the network, and every list and switch of
    # the network section is written with its value.
    assert settings["network"] == {
        "allowedDomains": [],
        "deniedDomains": [],
        "allowUnixSockets": [],
        "allowAllUnixSockets": False,
        "allowLocalBinding": False,
    }
    assert settings["excludedCommands"] == []
    assert settings["filesystem"]["allowRead"] == []
    assert settings["filesystem"]["allowWrite"] == []
    assert settings["enableWeakerNestedSandbox"] is False
    assert settings["enableWeakerNetworkIsolation"] is False


def _dotted(document: dict, prefix: str = "") -> list[str]:
    """List the keys of a nested settings object as dotted paths."""
    keys: list[str] = []
    for key, value in document.items():
        if isinstance(value, dict):
            keys += _dotted(value, f"{prefix}{key}.")
        else:
            keys.append(f"{prefix}{key}")
    return keys


def test_the_settings_document_holds_exactly_the_keys_the_docstrings_name():
    """`SandboxConfig` and `settings()` refer to `PINNED_SANDBOX_KEYS`; this keeps that true."""
    from calu.config import PINNED_SANDBOX_KEYS

    for config in (
        SandboxConfig(),
        SandboxConfig(denied_domains=["x.example"], allow_unix_sockets=["/run/pg.sock"]),
    ):
        assert sorted(_dotted(config.settings()["sandbox"])) == sorted(PINNED_SANDBOX_KEYS)
    # Every key preflight treats as widening is one calu writes itself.
    widening = [
        name
        for name, *_ in claude_preflight.SANDBOX_LIST_KEYS + claude_preflight.SANDBOX_SWITCH_KEYS
    ]
    assert set(widening) <= set(PINNED_SANDBOX_KEYS)
    written = SandboxConfig(allow_unix_sockets=["/run/pg.sock"]).settings()["sandbox"]
    assert written["network"]["allowUnixSockets"] == ["/run/pg.sock"]


def test_sandbox_settings_carry_network_and_exclusions():
    config = SandboxConfig(
        allowed_domains=["pypi.org"], excluded_commands=["docker"], weaker_nested_sandbox=True
    )
    settings = config.settings()["sandbox"]
    assert settings["network"]["allowedDomains"] == ["pypi.org"]
    assert settings["excludedCommands"] == ["docker"]
    assert settings["enableWeakerNestedSandbox"] is True


def test_the_runner_passes_the_sandbox_settings_to_claude_code(tmp_path: Path):
    runner = SdkRunner(tmp_path, ClaudeConfig())
    options = runner._options(None, None)  # type: ignore[arg-type]
    assert options.settings is not None and '"failIfUnavailable": true' in options.settings
    assert '"sandbox"' in options.settings


def test_missing_sandbox_tools_are_reported(monkeypatch):
    monkeypatch.setattr(preflight.shutil, "which", lambda name: None)
    (warning,) = claude_preflight.sandbox_warnings(Config())
    assert "bwrap and socat" in warning and "refuses to start" in warning
    monkeypatch.setattr(preflight.shutil, "which", lambda name: f"/usr/bin/{name}")
    bubblewrap_says(monkeypatch, "")
    assert claude_preflight.sandbox_warnings(Config()) == []


def bubblewrap_says(monkeypatch: pytest.MonkeyPatch, error: str) -> None:
    """Let every trial run of bubblewrap fail with a message, or work.

    Args:
        monkeypatch: Replaces `subprocess.run` for the test.
        error: What bubblewrap prints; "" lets it work.
    """
    done = subprocess.CompletedProcess([], 1 if error else 0, "", error)
    monkeypatch.setattr(preflight.subprocess, "run", lambda *args, **kwargs: done)


def test_a_sandbox_without_a_proc_of_its_own_is_warned_about_at_the_start(covered_proc: Path):
    """Stabilization run: sessions started without a word in a container in which every Bash
    command failed with "bwrap: Can't mount proc". The weaker sandbox works there."""
    if preflight.missing_sandbox_tools():
        pytest.skip("socat is not installed")
    (warning,) = claude_preflight.sandbox_warnings(Config())
    assert "sandbox cannot start here (bwrap: Can't mount proc" in warning
    assert "every Bash command of Claude fails" in warning
    assert "weaker_nested_sandbox true" in warning and "systempaths=unconfined" in warning
    assert warning in preflight.warnings(Config(), {})
    weaker = Config(claude=ClaudeConfig(sandbox=SandboxConfig(weaker_nested_sandbox=True)))
    assert claude_preflight.sandbox_warnings(weaker) == []


@pytest.mark.parametrize("weaker", [False, True])
def test_a_sandbox_without_user_namespaces_is_warned_about_at_the_start(
    monkeypatch: pytest.MonkeyPatch, weaker: bool
):
    """Where no sandbox can start, the weaker one is no way out and is not recommended."""
    monkeypatch.setattr(preflight.shutil, "which", lambda name: f"/usr/bin/{name}")
    bubblewrap_says(monkeypatch, "bwrap: No permissions to create new namespace\n")
    config = Config(claude=ClaudeConfig(sandbox=SandboxConfig(weaker_nested_sandbox=weaker)))
    (warning,) = claude_preflight.sandbox_warnings(config)
    assert "No permissions to create new namespace" in warning
    assert "seccomp=unconfined" in warning and "weaker_nested_sandbox" not in warning


def test_a_trial_of_the_sandbox_that_cannot_be_made_is_no_problem(monkeypatch):
    """A missing program has a warning of its own, and a machine that is slow has none."""

    def fails(*args: object, **kwargs: object) -> None:
        raise subprocess.TimeoutExpired("bwrap", 1)

    monkeypatch.setattr(preflight.subprocess, "run", fails)
    assert preflight.sandbox_start_problem(weaker=False) == ""


def test_a_temporary_directory_too_long_for_the_sandbox_sockets_is_reported(monkeypatch):
    """Host rehearsal (test plan M15): a TMPDIR of 120 bytes made Claude Code's sandbox fail
    with "Failed to create bridge sockets". Every Bash command of the session failed."""
    monkeypatch.setattr(claude_preflight.sys, "platform", "linux")
    long_dir = "/tmp/" + "x" * 100
    (warning,) = claude_preflight.sandbox_socket_warnings(Config(), {"TMPDIR": long_dir})
    assert long_dir in warning and "TMPDIR" in warning
    assert claude_preflight.sandbox_socket_warnings(Config(), {}) == []  # /tmp
    fits = "/" + "y" * (
        claude_preflight.UNIX_SOCKET_PATH_MAX - claude_preflight.SANDBOX_SOCKET_NAME_LENGTH - 1
    )
    assert claude_preflight.sandbox_socket_warnings(Config(), {"TMPDIR": fits + "/"}) == []
    assert claude_preflight.sandbox_socket_warnings(Config(), {"TMPDIR": fits + "z"}) != []
    off = Config(claude=ClaudeConfig(sandbox=SandboxConfig(enabled=False)))
    assert claude_preflight.sandbox_socket_warnings(off, {"TMPDIR": long_dir}) == []
    assert any(long_dir in w for w in preflight.warnings(Config(), {"TMPDIR": long_dir}))


def test_a_disabled_sandbox_is_reported_as_well():
    config = Config(claude=ClaudeConfig(sandbox=SandboxConfig(enabled=False)))
    (warning,) = claude_preflight.sandbox_warnings(config)
    assert "sandbox for Bash commands is off" in warning


def test_missing_api_keys_name_the_roles_and_the_env_file():
    config = Config(
        command_checker=CheckerConfig(model="mistral:mistral-small-2603"),
        edit_checker=CheckerConfig(model="fireworks:accounts/x/models/y"),
        changeset_checker=CheckerConfig(model="fireworks:accounts/x/models/y"),
        subagent_checker=CheckerConfig(model="fireworks:accounts/x/models/y"),
        context=ContextConfig(
            narrate=False,
            narrator_model="fireworks:accounts/x/models/y",
            summarizer_model="mistral:ministral-3b-latest",
        ),
        check_subagent_results=False,
    )
    warnings = preflight.key_warnings(config, environ={})
    assert len(warnings) == 2
    mistral = next(w for w in warnings if "MISTRAL_API_KEY" in w)
    assert "command checker" in mistral and "summarizer" in mistral
    assert ".env" in mistral
    assert any("FIREWORKS_API_KEY" in w for w in warnings)
    assert (
        preflight.key_warnings(config, environ={"MISTRAL_API_KEY": "x", "FIREWORKS_API_KEY": "y"})
        == []
    )


def test_models_without_a_key_variable_are_not_checked():
    config = Config().with_model("bedrock:eu.anthropic.claude-haiku-4-5-20251001-v1:0")
    assert preflight.key_warnings(config, environ={}) == []
    assert "narrator" in preflight.configured_models(config)
    assert "honesty reviewer" not in preflight.configured_models(config)
    tracking = Config(honesty=HonestyConfig(mode="track", reviewer_model="mistral:x"))
    assert preflight.configured_models(tracking)["honesty reviewer"] == "mistral:x"
    blank = Config(honesty=HonestyConfig(mode="track"))
    assert preflight.configured_models(blank)["honesty reviewer"].startswith("anthropic:")


def test_a_review_without_a_snapshot_is_reported() -> None:
    """D31: the review needs the snapshot that measures what a command wrote."""
    assert preflight.change_warnings(Config()) == []
    on = Config(changes=ChangesConfig(snapshot=True, review=True))
    assert preflight.change_warnings(on) == []
    broken = Config(changes=ChangesConfig(snapshot=False, review=True))
    assert len(preflight.change_warnings(broken)) == 1
    assert "needs the snapshot" in preflight.change_warnings(broken)[0]
    assert preflight.change_warnings(broken)[0] in preflight.warnings(broken, {})


def test_the_three_network_policies_are_expressed_in_the_sandbox_settings() -> None:
    """D39: measured against the real CLI — an empty allow list, a list, or the wildcard."""
    configured = SandboxConfig(allowed_domains=["pypi.org"], denied_domains=["evil.example"])

    nothing = configured.with_policy("none").settings()["sandbox"]
    assert nothing["network"]["allowedDomains"] == []
    assert nothing["network"]["deniedDomains"] == ["evil.example"]  # the deny list is kept

    only_listed = configured.with_policy("proxy").settings()["sandbox"]
    assert only_listed["network"]["allowedDomains"] == ["pypi.org"]

    everything = configured.with_policy("full").settings()["sandbox"]
    assert everything["network"]["allowedDomains"] == ["*"]
    # The deny list still wins over the wildcard, which is "everything except these".
    assert everything["network"]["deniedDomains"] == ["evil.example"]


def test_an_open_network_is_reported_at_every_start() -> None:
    open_network = Config(
        claude=ClaudeConfig(sandbox=SandboxConfig(allowed_domains=["*"], denied_domains=["x.io"]))
    )
    said = claude_preflight.network_warnings(open_network)
    assert len(said) == 1
    assert "every domain" in said[0] and "except x.io" in said[0]
    assert said[0] in preflight.warnings(open_network, {})

    # A narrow policy says nothing: it is neither risky nor surprising.
    narrow = Config(claude=ClaudeConfig(sandbox=SandboxConfig(allowed_domains=["pypi.org"])))
    assert claude_preflight.network_warnings(narrow) == []

    # A closed network is the safe end. It explains every failing download, so it is said once
    # at the start, not left to be guessed from a stuck install (D45).
    closed = claude_preflight.network_warnings(Config())
    assert len(closed) == 1
    assert "blocks every outgoing connection" in closed[0]
    assert "calu config add claude.sandbox.allowed_domains" in closed[0]
    disabled = Config(
        claude=ClaudeConfig(sandbox=SandboxConfig(enabled=False, allowed_domains=["*"]))
    )
    assert claude_preflight.network_warnings(disabled) == []


def test_unix_sockets_on_linux_are_reported_as_without_effect() -> None:
    # Claude Code ignores `allowUnixSockets` on Linux and blocks every Unix socket there
    # (measured 2026-11-20), so the list would promise a socket the session cannot reach.
    with_socket = Config(
        claude=ClaudeConfig(
            sandbox=SandboxConfig(
                allowed_domains=["pypi.org"], allow_unix_sockets=["/share/pg/.s.PGSQL.5432"]
            )
        )
    )
    said = claude_preflight.network_warnings(with_socket, platform="linux")
    assert len(said) == 1
    assert "no effect on Linux" in said[0] and "/share/pg/.s.PGSQL.5432" in said[0]
    # On macOS Claude Code applies the list: nothing to say.
    assert claude_preflight.network_warnings(with_socket, platform="darwin") == []
    # The warning comes in addition to the one about a closed network.
    closed = Config(claude=ClaudeConfig(sandbox=SandboxConfig(allow_unix_sockets=["/run/pg.sock"])))
    assert len(claude_preflight.network_warnings(closed, platform="linux")) == 2
    # Without the sandbox the list does not matter.
    off = Config(
        claude=ClaudeConfig(sandbox=SandboxConfig(enabled=False, allow_unix_sockets=["/x"]))
    )
    assert claude_preflight.network_warnings(off, platform="linux") == []


def test_a_missing_key_says_what_it_costs_per_role() -> None:
    """The consequence differs by role, and the warning is the first thing a new user reads.

    A checker that cannot answer escalates its step; a narrator or a summarizer that cannot
    answer only leaves the checkers with less context. Saying "every check fails and escalates"
    for all six roles was wrong for two of them.
    """
    # Checkers, narrator and summarizer all on the same provider: both consequences.
    everywhere = Config().with_model("mistral:mistral-small-2603")
    both = [w for w in preflight.key_warnings(everywhere, {}) if "MISTRAL" in w]
    assert len(both) == 1
    assert "every check of these escalates to you" in both[0]
    assert "the narration and the folded summary stay empty" in both[0]

    # Only the checkers on that provider: nothing about narration.
    elsewhere = everywhere.model_copy(
        update={"context": ContextConfig(narrate=False, summarizer_model="anthropic:x")}
    )
    checkers = [w for w in preflight.key_warnings(elsewhere, {}) if "MISTRAL" in w]
    assert "every check of these escalates" in checkers[0]
    assert "empty" not in checkers[0]

    # One of the two: the verb agrees with it.
    summary_only = Config(
        context=ContextConfig(narrate=False, summarizer_model="mistral:ministral-3b-latest")
    )
    one = [w for w in preflight.key_warnings(summary_only, {}) if "MISTRAL" in w]
    assert "the folded summary stays empty" in one[0]
    assert "the narration" not in one[0]

    # With the key set there is no warning at all. The default model needs Anthropic's key.
    assert preflight.key_warnings(everywhere, {"MISTRAL_API_KEY": "k"}) == []
    assert preflight.key_warnings(Config(), {"ANTHROPIC_API_KEY": "k"}) == []
    (missing,) = preflight.key_warnings(Config(), {})
    assert "ANTHROPIC_API_KEY is not set" in missing


def test_no_clock_interval_makes_a_session_look_stale():
    """The heartbeat has its own fixed interval, so no clock setting is warned about."""
    for interval in (0.0, 10.0, STALE_AFTER_S, 10 * STALE_AFTER_S):
        config = Config(clock=ClockConfig(check_interval_s=interval))
        assert preflight.heartbeat_warnings(config) == []
        assert not any("stale" in said for said in preflight.warnings(config, {}))


def test_enforced_honesty_without_any_commit_is_warned_about(tmp_path: Path):
    """Stabilization run, R8: nothing said at the start that "enforce" cannot work in a folder
    without a repository, or in a new one; each run then offered ways out that failed there."""

    def said(mode: str, unchecked: bool = False) -> list[str]:
        config = Config(
            honesty=HonestyConfig(mode=mode),  # type: ignore[arg-type]
            auto_escalate=AutoEscalate(unchecked=unchecked),
        )
        return [w for w in preflight.warnings(config, {}, workspace=tmp_path) if "no git" in w]

    (without_git,) = said("enforce")
    assert "every step that runs project code and every commit wait for you" in without_git
    assert str(tmp_path) in without_git
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    assert said("enforce") == [without_git], "a new repository has no commit either"
    (commits_only,) = said("enforce-commit")
    assert "so every commit waits for you" in commits_only
    assert said("track") == said("off") == said("enforce", unchecked=True) == []

    identity = ["-c", "user.email=a@b", "-c", "user.name=a"]
    commit = ["commit", "-q", "--allow-empty", "-m", "first"]
    subprocess.run(["git", "-C", str(tmp_path), *identity, *commit], check=True)
    assert said("enforce") == said("enforce-commit") == []


def test_honesty_switched_on_by_halves_is_warned_about():
    """D90: a mode without the checker is silent, which is the worst misconfiguration. The
    checker without a mode does not run, so there is nothing to say."""
    off = Config()
    assert preflight.honesty_warnings(off, []) == [], "both off is the default, not a problem"
    assert preflight.honesty_warnings(off, ["command", "edit"]) == []

    # With the default way of judging, "units", the review judges edits and the honesty
    # checker is not asked about them: a mode without the checker is no half.
    by_review = Config(honesty=HonestyConfig(mode="enforce"))
    assert by_review.honesty.judging == "units"
    assert preflight.honesty_warnings(by_review, ["command", "edit"]) == []

    # "edits": a mode without the checker records nothing, so the register stays empty.
    enforcing = Config(honesty=HonestyConfig(mode="enforce", judging="edits"))
    (said,) = preflight.honesty_warnings(enforcing, ["command", "edit"])
    assert "honesty.mode is 'enforce'" in said
    assert "the honesty checker is disabled" in said
    assert "calu checker set honesty --enable" in said

    assert preflight.honesty_warnings(off, ["command", "edit", "honesty"]) == []

    # The two agreeing is quiet, in both directions.
    assert preflight.honesty_warnings(enforcing, ["edit", "honesty"]) == []
    tracking = Config(honesty=HonestyConfig(mode="track", judging="edits"))
    assert preflight.honesty_warnings(tracking, ["honesty"]) == []

    # And it reaches the start-up warnings, which is where a user sees it.
    enabled = {name: definition(name, name, "anthropic:x") for name in ("command", "edit")}
    assert said in preflight.warnings(enforcing, {}, enabled)
    # D224: the warning says what follows: nothing judges honesty per step.
    assert "nothing judges" in said and "calu honesty trust" in said


def definition(name: str, route: str, model: str) -> CheckerDefinition:
    """Make a checker definition as the database holds it.

    Args:
        name: The checker's name.
        route: Its route.
        model: Its model.

    Returns:
        The definition, with small limits and no instructions.
    """
    return CheckerDefinition(
        name=name,
        route=route,
        instructions="",
        model=model,
        request_limit=1,
        output_tokens_limit=1,
        max_tokens=1,
        version=1,
    )


def test_the_models_of_the_databases_further_checkers_are_checked_too() -> None:
    """A further checker runs on the model of its own row, so a missing key, a removed model
    type or missing AWS credentials are warned about for it as for the others. The row of a
    route's own checker does not name its model, and the honesty checker counts only when
    it is asked."""
    keys = {"ANTHROPIC_API_KEY": "k"}
    checkers = {
        "command": definition("command", "command", "mistral:unused"),
        "security": definition("security", "command", "fireworks:accounts/x/models/y"),
        "honesty": definition("honesty", "edit", "mistral:m"),
        "narrator": definition("narrator", "narrator", "mistral:unused"),
    }
    assert preflight.key_warnings(Config(), keys) == []
    (said,) = preflight.key_warnings(Config(), keys, checkers)
    assert "FIREWORKS_API_KEY is not set" in said and "are configured for: security checker" in said
    assert "every check of these escalates to you" in said
    assert said in preflight.warnings(Config(), keys, checkers)

    by_edit = Config(honesty=HonestyConfig(mode="track", judging="edits"))
    assert preflight.configured_models(by_edit, checkers)["honesty checker"] == "mistral:m"
    by_review = Config(honesty=HonestyConfig(mode="track", judging="units"))
    assert "honesty checker" not in preflight.configured_models(by_review, checkers)

    removed = {"security": definition("security", "edit", "claude:haiku")}
    (old,) = preflight.cli_model_warnings(Config(), removed)
    assert old.startswith("security checker name")
    on_aws = {"security": definition("security", "changeset", "bedrock:m")}
    (aws,) = preflight.bedrock_warnings(Config(), lambda: None, on_aws)
    assert aws.startswith("security checker run on AWS Bedrock")


def test_a_removed_claude_model_is_reported_once():
    """D258: a stored `claude:` model still loads, but every check of it fails; say so."""
    assert preflight.cli_model_warnings(Config()) == []

    one = Config(command_checker=CheckerConfig(model="claude:haiku"))
    (said,) = preflight.cli_model_warnings(one)
    assert "command checker" in said
    assert "no longer supports" in said and "calu config models auto" in said
    assert said in preflight.warnings(one, {"MISTRAL_API_KEY": "k"})

    # Several roles, one warning.
    both = Config(
        command_checker=CheckerConfig(model="claude:haiku"),
        edit_checker=CheckerConfig(model="claude:sonnet"),
    )
    (together,) = preflight.cli_model_warnings(both)
    assert "command checker, edit checker" in together


def test_a_weak_model_is_warned_about_where_the_checkers_decide_alone():
    """Claude Code judges a command again after a PASS; the two other agents do not. Another
    model on the same provider is no reason for a warning."""
    weak = CheckerConfig(model=preflight.WEAK_ALONE)
    assert preflight.lone_checker_warnings(Config(command_checker=weak)) == []
    for name in ("antigravity", "pydantic_ai"):
        config = Config(harness=name, command_checker=weak)
        (said,) = preflight.lone_checker_warnings(config)
        assert "decide alone" in said and "Nemotron Lightning" in said
        other = CheckerConfig(model="fireworks:accounts/fireworks/models/another")
        assert preflight.lone_checker_warnings(Config(harness=name, command_checker=other)) == []


def test_bedrock_checkers_without_aws_credentials_are_warned_about():
    """D132: `key_warnings` cannot cover Bedrock, which has no single key variable."""
    on_bedrock = Config().with_model("bedrock:eu.anthropic.claude-haiku-4-5-20251001-v1:0")

    (said,) = preflight.bedrock_warnings(on_bedrock, credentials=lambda: None)
    assert "run on AWS Bedrock" in said and "no AWS credentials were found" in said
    assert "command checker" in said and "narrator" in said
    assert "calu doctor --keys" in said and "calu config models auto" in said

    # With credentials nothing is said -- and nothing is said when no role is on Bedrock.
    assert preflight.bedrock_warnings(on_bedrock, credentials=lambda: object()) == []
    assert preflight.bedrock_warnings(Config(), credentials=lambda: None) == []

    # A credential chain that raises (a broken profile file) counts as none, not as a crash.
    def broken() -> object:
        raise ValueError("unparseable ~/.aws/config")

    assert preflight.bedrock_warnings(on_bedrock, credentials=broken)


def test_the_users_own_claude_setup_that_a_session_leaves_out_is_named(tmp_path: Path) -> None:
    """D144 (Q21): hooks, CLAUDE.md, skills and the local settings were left out silently."""
    home = tmp_path / "home"
    project = tmp_path / "project"
    (home / ".claude" / "skills" / "deploy").mkdir(parents=True)
    (home / ".claude" / "CLAUDE.md").write_text("be brief\n", encoding="utf-8")
    (home / ".claude" / "settings.json").write_text(
        '{"hooks": {"PreToolUse": []}, "enabledPlugins": {"x": true}, "theme": "dark"}',
        encoding="utf-8",
    )
    (project / ".claude").mkdir(parents=True)
    (project / ".claude" / "settings.local.json").write_text("{}", encoding="utf-8")

    narrowed = Config.model_validate({"claude": {"setting_sources": ["project"]}})
    (said,) = claude_preflight.setting_source_warnings(narrowed, home, project)
    assert "~/.claude/settings.json (hooks, enabledPlugins)" in said, "theme does not matter"
    assert "~/.claude/CLAUDE.md" in said and "~/.claude/skills/" in said
    assert ".claude/settings.local.json" in said
    assert "calu config add claude.setting_sources user" in said

    everything = Config.model_validate(
        {"claude": {"setting_sources": ["user", "project", "local"]}}
    )
    assert claude_preflight.setting_source_warnings(everything, home, project) == []
    # Nothing of the user's: nothing to say. A broken settings file is skipped, not fatal.
    (tmp_path / "empty" / ".claude").mkdir(parents=True)
    (tmp_path / "empty" / ".claude" / "settings.json").write_text("{broken", encoding="utf-8")
    assert claude_preflight.setting_source_warnings(narrowed, tmp_path / "empty", None) == []
    # D178: by default every source loads, so nothing is left out to name.
    assert claude_preflight.setting_source_warnings(Config(), home, project) == []


def test_a_password_free_credential_without_a_sandbox_is_named(tmp_path: Path) -> None:
    """D162: a credential stored without a password is named when no working sandbox keeps
    it from the programs Claude runs. Such a credential can resolve escalations."""
    from calu.credentials import CredentialStore, KdfParams

    store = CredentialStore(
        tmp_path / "credentials.json", KdfParams(time_cost=1, memory_cost=8, parallelism=1)
    )
    store.save(logins.USER, "postgresql://calu_admin@localhost/calu", None)
    off = Config.model_validate({"claude": {"sandbox": {"enabled": False}}})
    (said,) = claude_preflight.self_approval_warnings(off, store)
    assert "the credential(s) user stored without a password" in said
    assert "(`calu setup --set-password`)" in said

    # At the level Unchecked no checker judges anything and no deny list applies. The other
    # switches of `auto_escalate` leave both on.
    for level, checked in (({"unchecked": True}, False), ({"commands": True}, True)):
        config = off.model_copy(update={"auto_escalate": AutoEscalate.model_validate(level)})
        (said,) = claude_preflight.self_approval_warnings(config, store)
        assert ("only by the checkers' judgement" in said) is checked
        assert ("only by Claude Code's own permission check" in said) is not checked
        (said,) = claude_preflight.sandbox_warnings(config)
        assert ("Only the checkers and the deny lists protect this machine." in said) is checked
        assert ("The supervision level is Unchecked" in said) is not checked

    enforced = Config.model_validate(
        {"claude": {"sandbox": {"enabled": True, "fail_if_unavailable": True}}}
    )
    assert claude_preflight.self_approval_warnings(enforced, store) == [], "a working sandbox: fine"

    store.save(logins.USER, "postgresql://calu_admin@localhost/calu", "pw")
    assert claude_preflight.self_approval_warnings(off, store) == [], "a password: fine"


def test_the_password_commands_name_setup_for_calus_logins_and_credential_set_for_others() -> None:
    """`calu setup --set-password` encrypts `user` and `db-admin` (D265); any other entry gets
    its password from `calu credential set NAME`."""
    setup = "`calu setup --set-password`"
    assert preflight.password_commands([logins.USER, logins.DB_ADMIN]) == setup
    assert preflight.password_commands([logins.USER, "mykey"]) == (
        f"{setup}, `calu credential set mykey`"
    )
    assert preflight.password_commands(["mykey"]) == "`calu credential set mykey`"
    assert preflight.password_commands([]) == ""


# ---------------------------------------------------------------- cs1: calu's own directories


def test_calus_own_directories_follow_the_xdg_variables(tmp_path: Path, monkeypatch) -> None:
    """The credential store and the env file move with XDG_CONFIG_HOME. The deny list must too."""
    from calu import changes, credentials
    from calu.config import calu_private_paths, user_env_file

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    denied = SandboxConfig().settings()["sandbox"]["filesystem"]["denyRead"]
    assert str(credentials.default_path().parent) in denied
    assert str(user_env_file().parent) in denied
    assert str(changes.default_root().parent) in denied
    # The literal defaults stay, in case the variable is set for calu only.
    assert "~/.config/calu" in denied and "~/.local/state/calu" in denied
    assert calu_private_paths() == denied[: len(calu_private_paths())]


def test_calus_own_directories_cannot_be_removed_from_the_deny_list(monkeypatch) -> None:
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.delenv("XDG_STATE_HOME", raising=False)
    for configured in ([], ["~/.ssh"]):
        denied = SandboxConfig(deny_read=configured).settings()["sandbox"]["filesystem"]["denyRead"]
        assert denied == ["~/.config/calu", "~/.local/state/calu", *configured]


def test_a_config_home_below_the_home_directory_is_written_with_a_tilde(monkeypatch) -> None:
    from calu.config import calu_private_paths

    environ = {"XDG_CONFIG_HOME": str(Path.home() / ".cfg")}
    assert calu_private_paths(environ) == ["~/.config/calu", "~/.local/state/calu", "~/.cfg/calu"]


# ---------------------------------------------------------------- cs0: the settings files


def test_sandbox_entries_of_the_settings_files_are_named(tmp_path: Path) -> None:
    import json

    home, workspace = tmp_path / "home", tmp_path / "ws"
    (home / ".claude").mkdir(parents=True)
    (workspace / ".claude").mkdir(parents=True)
    (workspace / ".claude" / "settings.local.json").write_text(
        json.dumps(
            {
                "sandbox": {
                    "filesystem": {"allowRead": ["~/.config/calu/.env"]},
                    "excludedCommands": ["python3", "docker"],
                    "network": {"allowedDomains": ["pypi.org", "evil.example"]},
                    "allowUnsandboxedCommands": True,
                }
            }
        )
    )
    (workspace / ".claude" / "settings.json").write_text('{"sandbox": {"enabled": false}}')
    (home / ".claude" / "settings.json").write_text('{"sandbox": {"enabled": true}}')
    sandbox = SandboxConfig(allowed_domains=["pypi.org"], excluded_commands=["docker"])
    config = Config(claude=ClaudeConfig(sandbox=sandbox))

    project, local = claude_preflight.settings_file_sandbox_warnings(config, home, workspace)
    assert project.startswith(".claude/settings.json") and "enabled: false" in project
    assert local.startswith(".claude/settings.local.json")
    assert "filesystem.allowRead: ~/.config/calu/.env" in local
    assert "excludedCommands: python3;" in local  # docker is in calu's own list
    assert "network.allowedDomains: evil.example;" in local
    assert "allowUnsandboxedCommands: true" in local
    assert local in preflight.warnings(config, {}, workspace=workspace)

    # A source calu does not load cannot widen anything, and neither can a file that says
    # nothing beyond calu's own configuration.
    narrowed = Config(claude=ClaudeConfig(sandbox=sandbox, setting_sources=["user"]))
    assert claude_preflight.settings_file_sandbox_warnings(narrowed, home, workspace) == []
    everything = Config(
        claude=ClaudeConfig(
            sandbox=SandboxConfig(
                allowed_domains=["*"],
                excluded_commands=["python3", "docker"],
                allow_unsandboxed_commands=True,
            ),
            setting_sources=["local"],
        )
    )
    (only,) = claude_preflight.settings_file_sandbox_warnings(everything, home, workspace)
    assert "allowedDomains" not in only and "excludedCommands" not in only
    assert "allowUnsandboxedCommands" not in only and "filesystem.allowRead" in only


def test_a_broken_settings_file_is_reported_not_taken_for_empty(tmp_path: Path) -> None:
    """calu cannot say what a file it cannot read sets, so each such file is named."""
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude" / "settings.json").write_text("{not json")
    (tmp_path / ".claude" / "settings.local.json").write_text('{"sandbox": ["x"]}')
    found = claude_preflight.settings_file_sandbox_warnings(Config(), tmp_path, tmp_path)
    assert any("cannot read it" in line for line in found)
    assert any("not an object" in line for line in found)


def test_an_empty_settings_file_sets_nothing(tmp_path: Path) -> None:
    """An empty file is no finding: the sandbox leaves one while another command runs."""
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude" / "settings.json").write_text("")
    (tmp_path / ".claude" / "settings.local.json").write_text(" \n")
    assert claude_preflight.settings_file_sandbox_findings(Config(), tmp_path, tmp_path) == []


# ---------------------------------------------------------------- ci1: keys calu cannot hide


def test_the_key_variable_of_a_provider_is_taken_from_pydantic_ai() -> None:
    from calu.config import provider_key_variables

    assert provider_key_variables("xai") == ("XAI_API_KEY",)
    assert provider_key_variables("huggingface") == ("HF_TOKEN",)
    assert provider_key_variables("heroku") == ("HEROKU_INFERENCE_KEY",)
    assert "AZURE_OPENAI_API_KEY" in (provider_key_variables("azure") or ())
    assert "VERCEL_AI_GATEWAY_API_KEY" in (provider_key_variables("vercel") or ())
    assert provider_key_variables("openai-chat") == ("OPENAI_API_KEY",)
    assert provider_key_variables("bedrock") == ()
    assert provider_key_variables("no-such-provider") is None


def test_the_key_of_every_provider_that_declares_one_is_known() -> None:
    """calu hides these variables from an agent's commands. Pydantic AI 2.8x moved the names
    from `os.getenv` calls into an attribute, and calu knew the keys of 20 providers no more."""
    import pydantic_ai.providers as providers

    from calu.config import provider_key_variables

    unknown: list[str] = []
    declaring = 0
    for module in Path(providers.__file__).parent.glob("[a-z]*.py"):
        if "credential_env_vars = (" not in module.read_text(encoding="utf-8"):
            continue
        declaring += 1
        if not provider_key_variables(module.stem.replace("_", "-")):
            unknown.append(module.stem)
    assert declaring > 20
    assert unknown == []


def test_a_key_claude_code_would_inherit_is_named_by_its_real_variable(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    config = Config().with_model("xai:grok-4")
    exported = {"XAI_API_KEY": "k"}
    (warning,) = preflight.unknown_provider_warnings(config, env_file, exported)
    assert "'xai'" in warning and "`calu config add hidden_env XAI_API_KEY`" in warning
    assert "XAI_API_KEY is set" in warning
    # The name the prefix would suggest does not hide the key, and so does not end the notice.
    guessed = config.model_copy(update={"hidden_env": ["XAI_API_KEY_GUESS", "GROK_API_KEY"]})
    assert preflight.unknown_provider_warnings(guessed, env_file, exported) != []
    # Named in the setting, or kept in calu's env file: the runner hides it.
    listed = config.model_copy(update={"hidden_env": ["XAI_API_KEY"]})
    assert preflight.unknown_provider_warnings(listed, env_file, exported) == []
    env_file.write_text("XAI_API_KEY=k\n")
    assert preflight.unknown_provider_warnings(config, env_file, exported) == []
    # A key that is not in calu's environment is not inherited by anything.
    assert preflight.unknown_provider_warnings(config, tmp_path / "none", {}) == []
    hf = Config().with_model("huggingface:some/model")
    (warning,) = preflight.unknown_provider_warnings(hf, tmp_path / "none", {"HF_TOKEN": "t"})
    assert "calu config add hidden_env HF_TOKEN" in warning and "HUGGINGFACE" not in warning


def test_providers_calu_hides_by_itself_give_no_notice(tmp_path: Path) -> None:
    exported = {"OPENAI_API_KEY": "k", "MISTRAL_API_KEY": "k"}
    for model in (
        "mistral:m",
        "openai:gpt",
        "openai-chat:gpt",
        "openai-responses:gpt",
        "bedrock:m",
        "claude:haiku",
        "test:model",
        "ollama:m",
    ):
        config = Config().with_model(model)
        assert preflight.unknown_provider_warnings(config, tmp_path / "x", exported) == [], model


def test_a_provider_calu_cannot_look_up_is_named_without_a_guessed_variable(
    tmp_path: Path,
) -> None:
    config = Config().with_model("acme:model-1")
    (warning,) = preflight.unknown_provider_warnings(config, tmp_path / ".env", {})
    assert "'acme'" in warning and "<VARIABLE>" in warning
    assert "ACME_API_KEY" not in warning
    # Nothing calu can check shows that the right variable is hidden, so the notice stays.
    listed = config.model_copy(update={"hidden_env": ["ACME_API_KEY"]})
    assert preflight.unknown_provider_warnings(listed, tmp_path / ".env", {}) != []


def test_a_name_from_hidden_env_is_blanked_for_claude_code(tmp_path: Path) -> None:
    """What `calu run` builds: the loaded secrets plus the `hidden_env` setting."""
    config = Config(hidden_env=["OPENROUTER_API_KEY"])
    runner = SdkRunner(tmp_path, config.claude, {"MISTRAL_API_KEY"} | set(config.hidden_env))
    assert runner._claude_env() == {
        "MISTRAL_API_KEY": "",
        "OPENROUTER_API_KEY": "",
        "CALU_INSIDE_SESSION": "1",
        "CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS": "30",
    }


# ---------------------------------------------------------------- round 2: settings files


def _settings_files(tmp_path: Path, **files: dict) -> tuple[Path, Path]:
    """Write settings files and return (home, workspace).

    Args:
        tmp_path: Where to put them.
        **files: "user", "project" or "local" -> the `sandbox` object of that file.
    """
    import json

    home, workspace = tmp_path / "home", tmp_path / "ws"
    (home / ".claude").mkdir(parents=True)
    (workspace / ".claude").mkdir(parents=True)
    paths = {
        "user": home / ".claude" / "settings.json",
        "project": workspace / ".claude" / "settings.json",
        "local": workspace / ".claude" / "settings.local.json",
    }
    for scope, sandbox in files.items():
        paths[scope].write_text(json.dumps({"sandbox": sandbox}))
    return home, workspace


def test_a_session_does_not_start_on_sandbox_entries_calu_did_not_configure(
    tmp_path: Path,
) -> None:
    home, workspace = _settings_files(
        tmp_path, user={"excludedCommands": ["docker"]}, project={"enabled": True}
    )
    (blocker,) = claude_preflight.settings_file_sandbox_blockers(Config(), home, workspace)
    assert blocker.startswith("~/.claude/settings.json") and "excludedCommands: docker" in blocker
    assert "no session starts" in blocker and "fail_if_unavailable" in blocker
    # The same sentence is a start-up warning, so the reason is read before the refusal.
    assert claude_preflight.settings_file_sandbox_warnings(Config(), home, workspace) == [blocker]
    # What calu's own configuration also says is not beyond it.
    own = Config.model_validate({"claude": {"sandbox": {"excluded_commands": ["docker"]}}})
    assert claude_preflight.settings_file_sandbox_blockers(own, home, workspace) == []
    assert claude_preflight.settings_file_sandbox_blockers(own.claude, home, workspace) == []
    # A source that is not loaded is not read by Claude Code either.
    narrowed = Config.model_validate({"claude": {"setting_sources": ["project", "local"]}})
    assert claude_preflight.settings_file_sandbox_blockers(narrowed, home, workspace) == []


def test_without_fail_if_unavailable_the_entries_are_a_warning(tmp_path: Path) -> None:
    home, workspace = _settings_files(tmp_path, local={"filesystem": {"allowWrite": ["/etc"]}})
    lenient = Config.model_validate({"claude": {"sandbox": {"fail_if_unavailable": False}}})
    assert claude_preflight.settings_file_sandbox_blockers(lenient, home, workspace) == []
    (warning,) = claude_preflight.settings_file_sandbox_warnings(lenient, home, workspace)
    assert "filesystem.allowWrite: /etc" in warning and "runs anyway" in warning
    # With the sandbox off, calu asks for none, and there is nothing to compare with.
    off = Config.model_validate({"claude": {"sandbox": {"enabled": False}}})
    assert claude_preflight.settings_file_sandbox_warnings(off, home, workspace) == []


def test_every_sandbox_key_that_weakens_is_named(tmp_path: Path) -> None:
    home, workspace = _settings_files(
        tmp_path,
        project={
            "failIfUnavailable": False,
            "autoAllowBashIfSandboxed": True,
            "enableWeakerNetworkIsolation": True,
            "ignoreViolations": {"*": ["/etc"]},
            "network": {"httpProxyPort": 8080, "socksProxyPort": 1080, "allowLocalBinding": True},
            "filesystem": {"allowWrite": ["~/.ssh"]},
        },
    )
    ((label, entries),) = claude_preflight.settings_file_sandbox_findings(Config(), home, workspace)
    assert label == ".claude/settings.json"
    names = sorted(entry.partition(":")[0] for entry in entries)
    assert names == [
        "autoAllowBashIfSandboxed",
        "enableWeakerNetworkIsolation",
        "failIfUnavailable",
        "filesystem.allowWrite",
        "ignoreViolations",
        "network.allowLocalBinding",
        "network.httpProxyPort",
        "network.socksProxyPort",
    ]
    # A file that only tightens the sandbox, or repeats calu's values, holds no finding.
    home, workspace = _settings_files(
        tmp_path / "tight",
        project={
            "enabled": True,
            "failIfUnavailable": True,
            "allowUnsandboxedCommands": False,
            "filesystem": {"denyRead": ["~/secrets"], "allowRead": []},
            "network": {"allowedDomains": [], "deniedDomains": ["x.example"]},
        },
    )
    assert claude_preflight.settings_file_sandbox_findings(Config(), home, workspace) == []


# ---------------------------------------------------------------- round 2: the permission mode


def test_the_mode_line_says_whether_auto_modes_classifier_is_active(tmp_path: Path) -> None:
    import json

    home, workspace = _settings_files(tmp_path)
    # Nothing chooses a mode: calu passes "auto", as an interactive claude has it (D241).
    active, line = claude_preflight.permission_mode_line(Config(), home, workspace)
    assert active and '"auto"' in line and "calu's default" in line
    assert claude_preflight.launch_permission_mode(Config(), home, workspace) == "auto"

    chosen = Config.model_validate({"claude": {"permission_mode": "default"}})
    active, line = claude_preflight.permission_mode_line(chosen, home, workspace)
    assert not active and '"default"' in line and "claude.permission_mode" in line
    assert "runs on their approval alone" in line
    required = Config.model_validate(
        {"claude": {"permission_mode": "default", "require_auto_mode": True}}
    )
    assert (
        "waits for a human" in claude_preflight.permission_mode_line(required, home, workspace)[1]
    )

    # Unset in calu: Claude Code's own settings decide, the nearest file first, and calu
    # passes no mode then.
    (home / ".claude" / "settings.json").write_text(
        json.dumps({"permissions": {"defaultMode": "default"}})
    )
    active, line = claude_preflight.permission_mode_line(Config(), home, workspace)
    assert not active and "~/.claude/settings.json" in line
    assert claude_preflight.launch_permission_mode(Config(), home, workspace) is None
    (workspace / ".claude" / "settings.json").write_text(
        json.dumps({"permissions": {"defaultMode": "acceptEdits"}})
    )
    active, line = claude_preflight.permission_mode_line(Config(), home, workspace)
    assert not active and '"acceptEdits"' in line and ".claude/settings.json" in line
    # A source that is not loaded does not count.
    project_only = Config.model_validate({"claude": {"setting_sources": ["local"]}})
    assert claude_preflight.permission_mode_line(project_only, home, workspace)[0]
    assert claude_preflight.launch_permission_mode(project_only, home, workspace) == "auto"
    # calu's own setting has the last word.
    plan = Config.model_validate({"claude": {"permission_mode": "plan"}})
    assert not claude_preflight.permission_mode_line(plan, home, workspace)[0]
    assert claude_preflight.launch_permission_mode(plan, home, workspace) == "plan"


def test_a_mode_without_auto_mode_gives_no_start_up_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The owner (D241): off is the user's choice, and it is not repeated at every start."""
    monkeypatch.setattr(claude_preflight, "claude_home", lambda: tmp_path)
    for mode in ("plan", "default", "auto"):
        config = Config.model_validate({"claude": {"permission_mode": mode}})
        said = preflight.warnings(config, {}, workspace=tmp_path)
        assert not any("classifier" in w or "permission mode" in w for w in said)


# ---------------------------------------------------------------- round 2: calu's directories


def test_a_relative_config_home_is_denied_by_its_absolute_path(tmp_path: Path, monkeypatch) -> None:
    from calu.config import calu_private_paths
    from calu.paths import calu_private_dirs

    monkeypatch.chdir(tmp_path)
    paths = calu_private_paths({"XDG_CONFIG_HOME": "cfg"})
    assert str(tmp_path / "cfg" / "calu") in paths
    assert all(path.startswith(("~/", "/")) for path in paths)
    dotted = calu_private_dirs({"XDG_STATE_HOME": str(tmp_path / "a" / ".." / "state")})
    assert tmp_path / "state" / "calu" in dotted
    assert not any(".." in directory.parts for directory in dotted)


def test_a_directory_whose_name_only_begins_alike_is_outside() -> None:
    """The comparison by text agrees with the one by path components, also for the root and
    for a sibling with a longer name. The rules show a path the same way."""
    from calu.checkers.rules import Rules
    from calu.paths import is_inside

    paths = [Path(p) for p in ("/", "/srv", "/srv/calu", "/srv/calumet", "/srv/calu/a/b", "/srv2")]
    for path in paths:
        for directory in paths:
            assert is_inside(path, directory) == path.is_relative_to(directory), (path, directory)
    shown = {str(path): Rules(Path("/srv/calu")).display(path) for path in paths}
    assert shown["/srv/calu"] == "." and shown["/srv/calu/a/b"] == "a/b"
    assert shown["/srv/calumet"] == "/srv/calumet" and shown["/"] == "/"


def test_a_linked_config_home_is_denied_under_both_names(tmp_path: Path) -> None:
    from calu.config import calu_private_paths
    from calu.paths import calu_private_dir_of

    real, link = tmp_path / "real", tmp_path / "link"
    (real / "calu").mkdir(parents=True)
    link.symlink_to(real)
    environ = {"XDG_CONFIG_HOME": str(link)}
    paths = calu_private_paths(environ)
    assert str(link / "calu") in paths and str(real / "calu") in paths
    for path in (link / "calu" / ".env", real / "calu" / "credentials.json", real / "calu"):
        assert calu_private_dir_of(path, environ) is not None, path
    assert calu_private_dir_of(tmp_path / "real" / "calumet" / "x", environ) is None
    assert calu_private_dir_of(tmp_path / "elsewhere", environ) is None


def test_a_settings_file_calu_cannot_judge_is_a_finding(tmp_path: Path) -> None:
    """The start is refused when calu cannot say what a loaded settings file does to the sandbox.

    That covers a file calu cannot read as JSON, a sandbox key calu does not know, and a value
    of an unexpected type; a missing file and a file without a `sandbox` object hold nothing.
    """
    home, workspace = tmp_path / "home", tmp_path / "work"
    (home / ".claude").mkdir(parents=True)
    (workspace / ".claude").mkdir(parents=True)

    def findings() -> dict[str, list[str]]:
        """Return the findings by file label."""
        return dict(claude_preflight.settings_file_sandbox_findings(Config(), home, workspace))

    assert findings() == {}
    user = home / ".claude" / "settings.json"
    user.write_text('{"model": "opus"}', encoding="utf-8")
    assert findings() == {}

    user.write_text('{"sandbox": {"excludedCommands": ["docker"]},}', encoding="utf-8")
    assert "cannot read it" in findings()["~/.claude/settings.json"][0]

    project = workspace / ".claude" / "settings.json"
    user.write_text("{}", encoding="utf-8")
    project.write_text(
        '{"sandbox": {"someFutureKey": true, "network": {"other": 1}, "enabled": 0,'
        ' "excludedCommands": "docker"}}',
        encoding="utf-8",
    )
    entries = " | ".join(findings()[".claude/settings.json"])
    for expected in ("someFutureKey", "network.other", "enabled: 0", "excludedCommands"):
        assert expected in entries


def test_the_users_settings_file_is_found_where_claude_code_reads_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With `CLAUDE_CONFIG_DIR` set, the user's settings file is the one in that directory."""
    relocated = tmp_path / "cfg"
    relocated.mkdir()
    (relocated / "settings.json").write_text('{"sandbox": {"enabled": false}}', encoding="utf-8")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(relocated))
    ((label, entries),) = claude_preflight.settings_file_sandbox_findings(Config())
    assert label == "$CLAUDE_CONFIG_DIR/settings.json" and "enabled: false" in entries[0]


# ---------------------------------------------------------------- calu as root for a user


def test_under_another_user_the_users_claude_settings_are_read(tmp_path: Path, monkeypatch):
    """Under `--user` calu is root: `Path.home()` names root's home, not the user's."""
    import json

    from calu import asuser
    from calu.launch import RunAs

    root_home = tmp_path / "root"
    user_home = tmp_path / "ada"
    for home, mode in ((root_home, "plan"), (user_home, "auto")):
        (home / ".claude").mkdir(parents=True)
        (home / ".claude" / "settings.json").write_text(
            json.dumps({"permissions": {"defaultMode": mode}}), encoding="utf-8"
        )
    (user_home / ".claude" / "CLAUDE.md").write_text("be brief\n", encoding="utf-8")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: root_home))
    narrowed = Config.model_validate({"claude": {"setting_sources": ["project"]}})

    # Nobody switched to: calu's own home, as before.
    assert claude_preflight.claude_home() == root_home
    assert claude_preflight.expected_permission_mode(Config())[0] == "plan"
    assert claude_preflight.setting_source_warnings(narrowed) == []

    monkeypatch.setattr(asuser, "_active", RunAs(uid=1000, gid=1000, home=str(user_home)))
    assert claude_preflight.claude_home() == user_home
    assert claude_preflight.expected_permission_mode(Config())[0] == "auto"
    (said,) = claude_preflight.setting_source_warnings(narrowed)
    assert "~/.claude/CLAUDE.md" in said


def test_under_another_user_calus_own_directories_are_written_for_claudes_home(
    tmp_path: Path, monkeypatch
) -> None:
    """Claude Code resolves "~" against the user's home; root's directories are absolute."""
    from calu import asuser
    from calu.config import calu_private_paths
    from calu.launch import RunAs

    root_home = tmp_path / "root"
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: root_home))
    environ = {"XDG_CONFIG_HOME": "/etc", "XDG_STATE_HOME": "/var/lib"}
    before = ["~/.config/calu", "~/.local/state/calu", "/etc/calu", "/var/lib/calu"]
    assert calu_private_paths(environ) == before

    monkeypatch.setattr(asuser, "_active", RunAs(uid=1000, gid=1000, home="/home/ada"))
    assert calu_private_paths(environ) == [
        "~/.config/calu",
        "~/.local/state/calu",
        f"{root_home}/.config/calu",
        f"{root_home}/.local/state/calu",
        "/etc/calu",
        "/var/lib/calu",
    ]


# ------------------------------------------------- requirement 42: the sandbox off, the logins


def test_the_sandbox_off_recommendation_is_shown_unless_it_is_known_to_be_met() -> None:
    """Requirement 42: with the sandbox off, password-protected logins and/or --sudo are
    strongly recommended. The warning is left out only where that is known to hold."""
    off = Config.model_validate({"claude": {"sandbox": {"enabled": False}}})
    unknown = preflight.sandbox_off_warnings(off, None)
    (advice,) = unknown
    assert "sandbox of Claude Code off (claude.sandbox.enabled false)" in advice
    assert "strongly recommended" in advice and "--sudo" in advice
    assert "a user password (`calu setup --set-password`)" in advice
    # The sandbox on: nothing to recommend, whatever the logins.
    assert preflight.sandbox_off_warnings(Config(), None) == []
    protected = preflight.LoginProtection(privileged=False, unprotected=(), published=False)
    assert preflight.sandbox_off_warnings(off, protected) == []
    sudo = preflight.LoginProtection(privileged=True, unprotected=("user",), published=False)
    assert preflight.sandbox_off_warnings(off, sudo) == []
    bare = preflight.LoginProtection(unprotected=("db-admin", "user"), published=False)
    (said,) = preflight.sandbox_off_warnings(off, bare)
    assert said.startswith(advice) and "without a password: db-admin, user" in said
    # A published user login (an empty user password as root) defeats --sudo as well.
    shared = preflight.LoginProtection(privileged=True, unprotected=(), published=True)
    (said,) = preflight.sandbox_off_warnings(off, shared)
    assert "a user other than root can read the user login (calu_admin)" in said
    # Facts that were not collected count as not met.
    assert preflight.sandbox_off_warnings(off, preflight.LoginProtection()) == [advice]
    assert preflight.sandbox_off_warnings(off, preflight.LoginProtection(True, (), None))
    assert advice in preflight.warnings(off, {}, protection=bare)[1]
    assert not any(advice in w for w in preflight.warnings(off, {}, protection=protected))


def test_login_protection_reads_the_store_and_the_place_file(tmp_path: Path) -> None:
    from calu.credentials import CredentialStore, KdfParams

    store = CredentialStore(
        tmp_path / "credentials.json", KdfParams(time_cost=1, memory_cost=8, parallelism=1)
    )
    place = tmp_path / "missing.json"
    # No `user` entry: what a session would use is unknown, also with entries of before D265.
    assert preflight.login_protection(store, False, place).unprotected is None
    store.save("session", "postgresql://s@db/calu", "pw")
    assert preflight.login_protection(store, False, place).unprotected is None
    assert preflight.login_protection(None, True, place) == preflight.LoginProtection(
        True, None, False
    )
    store.remove("session")
    store.save(logins.USER, "postgresql://calu_admin@db/calu", "pw")
    store.save(logins.DB_ADMIN, "postgresql://calu_owner@db/calu", "pw")
    found = preflight.login_protection(store, False, place)
    assert found == preflight.LoginProtection(False, (), False) and found.met()
    # An empty user password: both entries are stored without one.
    store.save(logins.USER, "postgresql://calu_admin@db/calu", None)
    store.save(logins.DB_ADMIN, "postgresql://calu_owner@db/calu", None)
    found = preflight.login_protection(store, False, place)
    assert sorted(found.unprotected or ()) == [logins.DB_ADMIN, logins.USER]
    assert not found.met()
    assert preflight.login_protection(store, True, place).met()


def test_without_the_sandbox_nothing_of_calu_or_claude_code_asks_for_bubblewrap(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Requirement 42 (3): the refusal to start without bubblewrap applies only with the
    sandbox on.

    The test checks only calu's own start-up warnings and its settings. With `enabled: false`
    and neither bwrap nor socat on PATH, calu passes `enabled: false` and has no check of its
    own that refuses. The test does not run Claude Code. Claude Code itself starts in this
    case, with `enabled: false, failIfUnavailable: true`. This was measured (CLI 2.1.319,
    45923e43:agent/records/notes/spike-results.md, which cites this test by its name)."""
    monkeypatch.setattr(preflight.shutil, "which", lambda name: None)
    off = Config.model_validate({"claude": {"sandbox": {"enabled": False}}})
    assert off.claude.sandbox.settings()["sandbox"]["enabled"] is False
    (said,) = claude_preflight.sandbox_warnings(off)
    assert "refuses" not in said and "bwrap" not in said
    home, workspace = _settings_files(tmp_path, project={"excludedCommands": ["docker"]})
    assert claude_preflight.settings_file_sandbox_blockers(off, home, workspace) == []
    # With it on, the same machine is refused.
    (said,) = claude_preflight.sandbox_warnings(Config())
    assert "refuses to start" in said


@pytest.mark.parametrize("name", ["settings.json", "settings.local.json"])
def test_a_settings_file_that_is_not_utf8_is_named(tmp_path: Path, name: str) -> None:
    """A byte that is no UTF-8 is one more way in which calu cannot read a settings file."""
    home, workspace = tmp_path / "home", tmp_path / "work"
    (workspace / ".claude").mkdir(parents=True)
    (workspace / ".claude" / name).write_bytes(b'{"env": {"A": "\xff"}}')
    ((label, entries),) = claude_preflight.settings_file_sandbox_findings(Config(), home, workspace)
    assert label == f".claude/{name}"
    assert entries == ["the file exists but calu cannot read it as a JSON object"]
    (blocker,) = claude_preflight.settings_file_sandbox_blockers(Config(), home, workspace)
    assert f".claude/{name}" in blocker


ROLE_COSTS = {
    "honesty reviewer": "the honesty review verifies no code",
    "honesty appeal judge": "appeals against honesty marks are not judged",
    "trace redaction agent": "the session trace holds a note in place of each withheld block",
}
"""What a missing key costs for each role that is neither a checker nor writes context."""


@pytest.mark.parametrize("roles", [*([role] for role in ROLE_COSTS), list(ROLE_COSTS)])
def test_a_missing_key_says_what_it_costs_for_the_honesty_and_trace_roles(
    roles: list[str],
) -> None:
    """The warning ended with "until then ." when only these roles used the provider."""

    def model(role: str) -> str:
        return "mistral:x" if role in roles else "anthropic:x"

    config = Config.model_validate(
        {
            "honesty": {
                "mode": "track",
                "reviewer_model": model("honesty reviewer"),
                "appeal_model": model("honesty appeal judge"),
            },
            "traces": {"enabled": True, "redactor_model": model("trace redaction agent")},
        }
    )
    (said,) = [w for w in preflight.key_warnings(config, {}) if "MISTRAL" in w]
    costs = "; ".join(ROLE_COSTS[role] for role in roles)
    assert said.endswith(f"until then {costs}.")


def _owned_by(monkeypatch: pytest.MonkeyPatch, login: Path, uid: int) -> None:
    """Let every file look like root's, and the login file like the one of `uid`.

    Args:
        monkeypatch: Replaces `Path.stat` and `Path.lstat`.
        login: The login file.
        uid: Its owner.
    """
    for name in ("stat", "lstat"):
        real = getattr(Path, name)

        def owned(path: Path, *args, _real=real, **kwargs) -> os.stat_result:
            fields = list(_real(path, *args, **kwargs))
            fields[4] = uid if path == login else 0
            return os.stat_result(fields)

        monkeypatch.setattr(Path, name, owned)


def test_a_login_file_only_root_can_read_is_not_published(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`calu setup --no-password` in a root shell without sudo leaves the login file root's."""
    path = tmp_path / "database.json"
    owner = Target.parse("postgresql://calu_owner:secret@127.0.0.1:5433/calu")
    place.write(owner, path, admin_password="generated")
    login = place.login_path(path)
    with monkeypatch.context() as patched:
        _owned_by(patched, login, 0)
        assert getattr(place.read(path).auth, "password", None) == "generated"
        assert not preflight.published_admin_login(path)
        assert preflight.login_protection(None, True, path).met()
        # Somebody widened its mode: other users can read it.
        login.chmod(0o644)
        assert preflight.published_admin_login(path)
        login.chmod(0o600)
    # The user who ran `sudo calu setup` can read it.
    with monkeypatch.context() as patched:
        _owned_by(patched, login, 1000)
        assert preflight.published_admin_login(path)
    # A place file of before D279 is readable by every user, whoever owns the login file.
    path.write_text(json.dumps(json.loads(path.read_text()) | {"admin_password": "old"}))
    with monkeypatch.context() as patched:
        _owned_by(patched, login, 0)
        assert preflight.published_admin_login(path)
        login.unlink()
        assert preflight.published_admin_login(path)
    # A setup with a user password publishes nothing.
    place.write(owner, path)
    with monkeypatch.context() as patched:
        _owned_by(patched, login, 0)
        assert not preflight.published_admin_login(path)
