"""Claude Code settings models (`ClaudeConfig`, `SandboxConfig`) and `ClaudeSettingsBridge`."""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, Literal

from pydantic import Field, field_validator

from calu.configbase import (
    _VARIABLE_NAME,
    CALU_SECRET_ENV,
    DEFAULT_DENY_READ,
    PROVIDER_KEYS,
    ConfigModel,
    Effort,
    NetworkPolicy,
    ReportVerbosity,
)
from calu.harness.api.harness import UNSET, AgentSettings
from calu.paths import calu_private_paths

if TYPE_CHECKING:
    from calu.config import Config


class SandboxConfig(ConfigModel):
    """Isolation of Bash commands by Claude Code's own sandbox (agent/records/PLAN.md D15).

    calu passes these settings with `--settings`, which has precedence over the project's and the
    user's settings files, so a settings file does not switch the sandbox off. `settings()` writes
    each key of `PINNED_SANDBOX_KEYS`, also when its value is empty or false, so that the document
    itself says what every one of them is. Measured with CLI 2.1.319
    (`agent/records/notes/spike-results.md`, "Can a
    settings file widen the pinned sandbox?"): while `--settings` carries that document,
    `filesystem.allowRead`, `network.allowedDomains` and `excludedCommands` of the project's
    `.claude/settings.json` and `.claude/settings.local.json` have no effect. Not measured: the
    user's `~/.claude/settings.json`, the other keys, and other CLI versions. calu therefore does
    not rely on the precedence alone. It looks for a loaded settings file that holds a sandbox
    entry going beyond calu's configuration (`calu.preflight.settings_file_sandbox_findings`).
    With `fail_if_unavailable` on, a session does not start while such an entry exists, and a Bash
    step waits for a human. With it off, such entries are named in a start-up warning. The sandbox
    needs `bwrap` and `socat` on the machine (`calu.preflight`).

    calu's own directories (`calu_private_paths()`) are always on the read deny list; the
    `deny_read` setting holds further paths and cannot remove them.

    `fail_if_unavailable` makes Claude Code refuse to start without a working sandbox, instead of
    running commands unsandboxed, and makes calu refuse to start a session whose settings files hold
    sandbox entries beyond calu's configuration. `allow_unsandboxed_commands` False stops a call
    from leaving the sandbox with `dangerouslyDisableSandbox`. `auto_allow_bash` stays False: Claude
    Code would otherwise approve sandboxed Bash calls by itself, which would skip the auto-mode
    classifier that agent/records/PLAN.md D5 uses as the second opinion next to the checkers.

    `excluded_commands` run outside the sandbox and are therefore only covered by the checkers
    and the deny lists; the default is empty. `allowed_domains` and `denied_domains` configure
    the sandbox's network: with an empty `allowed_domains` the sandbox blocks outgoing network
    access (verified in `agent/records/notes/spike-results.md`).
    """

    enabled: bool = True
    """Isolate Bash commands with Claude Code's own sandbox. Off removes that isolation and
    leaves only the checkers and the deny lists."""
    fail_if_unavailable: bool = True
    """Refuse to start when calu cannot be sure of the sandbox: when none can be built
    (Claude Code would otherwise run commands unsandboxed), and when one of Claude Code's
    settings files holds a sandbox entry that goes beyond calu's configuration (a Bash step
    also waits for a human while such an entry exists). False turns both into warnings."""
    allow_unsandboxed_commands: bool = False
    """Let a call leave the sandbox with `dangerouslyDisableSandbox`. False keeps it in. Set
    it true for a project to allow occasional unsandboxed commands: the command checker is
    told which calls run outside the sandbox and judges them more strictly."""
    # Auto mode's classifier as a second opinion: agent/records/PLAN.md D5.
    auto_allow_bash: bool = False
    """Let Claude Code approve sandboxed Bash calls by itself. Stays False: it would skip
    auto mode's classifier, which calu uses as a second opinion next to the checkers."""
    # The measurement: agent/records/PLAN.md D134.
    weaker_nested_sandbox: bool = False
    """Claude Code's `enableWeakerNestedSandbox`. Measured in calu's own container, it does
    **not** make the sandbox work under Docker's default seccomp profile. Bubblewrap still
    cannot create a user namespace there, so the container needs `seccomp:unconfined` either
    way. Where the namespaces do work, calu's probe saw no difference in isolation. There is
    no known reason to switch it on."""
    excluded_commands: list[str] = Field(default_factory=list)
    """Commands that run outside the sandbox, covered only by the checkers and the deny
    lists."""
    deny_read: list[str] = Field(default_factory=lambda: list(DEFAULT_DENY_READ))
    """Paths a sandboxed command must not read (see `DEFAULT_DENY_READ`). Edit single
    entries with `calu config add|remove claude.sandbox.deny_read <path>`. calu's own
    directories (its credentials, its env file with the checker keys, its snapshots) are
    denied whatever this list holds, also when it is empty."""
    allowed_domains: list[str] = Field(default_factory=list)
    """Domains a sandboxed command may reach through the sandbox's HTTP proxy; `["*"]` is
    every domain and an empty list is none. A project's network policy sets this
    (`calu project network --name <project> --network <policy>`); raw TCP is blocked whatever
    it says."""
    denied_domains: list[str] = Field(default_factory=list)
    """Domains that stay blocked even when `allowed_domains` holds the wildcard, which is how
    "everything except these" is written."""
    allow_unix_sockets: list[str] = Field(default_factory=list)
    """Unix sockets a sandboxed command may connect to. Claude Code applies this list on
    macOS only. On Linux it ignores the list, and its sandbox refuses every Unix socket a
    command creates (seen with Claude Code 2.1.329). So a database socket is not reachable
    there, and a session start warns about it."""

    def with_policy(self, policy: NetworkPolicy) -> SandboxConfig:
        """Return a copy whose network settings express `policy` (agent/records/PLAN.md D39).

        The deny list is kept in every case: it still overrides the wildcard of "full", which is
        how "everything except these domains" is written.

        Args:
            policy: The project's network policy.

        Returns:
            A copy with `allowed_domains` set accordingly: empty for "none", the wildcard for
            "full", and unchanged for "proxy" — where an empty list means nothing is reachable,
            which `calu.preflight` warns about.
        """
        if policy == "none":
            return self.model_copy(update={"allowed_domains": []})
        if policy == "full":
            return self.model_copy(update={"allowed_domains": ["*"]})
        return self

    def outside_reason(self, command: str, disable_sandbox: bool) -> str:
        """Say why a Bash command runs, or may run, outside the sandbox, for the checker.

        The command runs outside the sandbox in either of two cases, checked in this order,
        and only while `enabled` is True:

        - `disable_sandbox` (the call's `dangerouslyDisableSandbox`) with
          `allow_unsandboxed_commands` True: the command runs outside the sandbox.
        - The command matches an entry of `excluded_commands`: it may run outside. The match
          approximates Claude Code's pattern syntax and errs towards a match: `*` stands for
          any text, a final " *" also matches the command without arguments, and an entry
          without `*` matches the command alone or followed by a space and arguments. Claude
          Code itself keeps some matching command lines in the sandbox (chains, some
          redirects), which this does not model; hence "may".

        Args:
            command: The command line as Claude wrote it.
            disable_sandbox: Whether the call sets `dangerouslyDisableSandbox` to true.

        Returns:
            One sentence for the step's "Sandbox:" line, or "" when neither case applies. With
            `enabled` off the answer is always "", although then no command is inside the
            sandbox.

        Example:
            With `excluded_commands=["scripts/db-tests.sh *"]`,
            `outside_reason("scripts/db-tests.sh -q", False)` starts with "this command may
            run OUTSIDE".
        """
        if not self.enabled:
            return ""
        access = "Claude Code's sandbox, with the session user's full file and network access"
        if disable_sandbox and self.allow_unsandboxed_commands:
            return (
                f"this command runs OUTSIDE {access}: it sets `dangerouslyDisableSandbox`, "
                "which this project allows (`claude.sandbox.allow_unsandboxed_commands`)."
            )
        line = command.strip()
        for entry in self.excluded_commands:
            pattern = entry.strip()
            if not pattern:
                continue
            parts = [re.escape(part) for part in pattern.removesuffix(" *").split("*")]
            tail = "(?: .*)?" if pattern.endswith(" *") or "*" not in pattern else ""
            if re.fullmatch(".*".join(parts) + tail, line, re.DOTALL):
                return (
                    f"this command may run OUTSIDE {access}: it matches `{entry}` of the "
                    "project's excluded commands (`claude.sandbox.excluded_commands`)."
                )
        return ""

    def denied_read_paths(self) -> list[str]:
        """Return the read deny list as Claude Code gets it.

        Returns:
            `calu_private_paths()` followed by the entries of `deny_read`, without duplicates.
            Never empty: calu's own directories are denied whatever `deny_read` holds.
        """
        paths = calu_private_paths()
        for path in self.deny_read:
            if path not in paths:
                paths.append(path)
        return paths

    def settings(self) -> dict[str, Any]:
        """Return the Claude Code settings document for `--settings`.

        The document holds exactly the keys of `PINNED_SANDBOX_KEYS`, each of them always,
        also with an empty or false value. Five of them have no setting in calu and a fixed
        value: `filesystem.allowRead` and `filesystem.allowWrite` are empty (calu re-opens
        nothing inside a denied path and adds no writable path), and
        `enableWeakerNetworkIsolation`, `network.allowAllUnixSockets` and
        `network.allowLocalBinding` are false. The complete document was run through CLI
        2.1.319, which accepts it (`scripts/manual/settings_widen.sh`).

        Returns:
            `{"sandbox": {...}}` with the keys Claude Code expects (camel case).
            `filesystem.denyRead` is `denied_read_paths()`.

        Example:
            `SandboxConfig().settings()["sandbox"]["failIfUnavailable"]` is True, and
            `SandboxConfig(deny_read=[]).settings()["sandbox"]["filesystem"]["denyRead"]`
            still starts with "~/.config/calu".
        """
        sandbox: dict[str, Any] = {
            "enabled": self.enabled,
            "failIfUnavailable": self.fail_if_unavailable,
            "allowUnsandboxedCommands": self.allow_unsandboxed_commands,
            "autoAllowBashIfSandboxed": self.auto_allow_bash,
            "enableWeakerNestedSandbox": self.weaker_nested_sandbox,
            "enableWeakerNetworkIsolation": False,
            "excludedCommands": list(self.excluded_commands),
            "filesystem": {
                "denyRead": self.denied_read_paths(),
                "allowRead": [],
                "allowWrite": [],
            },
            "network": {
                "allowedDomains": list(self.allowed_domains),
                "deniedDomains": list(self.denied_domains),
                "allowUnixSockets": list(self.allow_unix_sockets),
                "allowAllUnixSockets": False,
                "allowLocalBinding": False,
            },
        }
        return {"sandbox": sandbox}


PINNED_SANDBOX_KEYS = (
    "enabled",
    "failIfUnavailable",
    "allowUnsandboxedCommands",
    "autoAllowBashIfSandboxed",
    "enableWeakerNestedSandbox",
    "enableWeakerNetworkIsolation",
    "excludedCommands",
    "filesystem.denyRead",
    "filesystem.allowRead",
    "filesystem.allowWrite",
    "network.allowedDomains",
    "network.deniedDomains",
    "network.allowUnixSockets",
    "network.allowAllUnixSockets",
    "network.allowLocalBinding",
)
"""The keys of the `sandbox` object that `SandboxConfig.settings` writes, as dotted paths. A
test compares this list with the document, so the docstrings that refer to it stay true."""


PermissionMode = Literal["default", "auto", "acceptEdits", "plan", "dontAsk", "bypassPermissions"]
"""Claude Code's permission modes, as `claude.permission_mode` and `--permission-mode` take them."""


class ClaudeConfig(ConfigModel):
    """Settings for the Claude Code session.

    `model`: a Claude Code model alias ("fable", "opus", "sonnet", "haiku": always the latest
    version of that family) or a full model id; None uses Claude Code's default. Default: "opus".
    `effort`: reasoning effort ("low", "medium", "high", "xhigh", "max"); None uses Claude
    Code's default. Both can be changed per session (`session.start`) and during a session with
    the `/model` and `/effort` slash commands.

    Claude Code authenticates as it is configured on the machine (claude.ai login, AWS Bedrock,
    Google Vertex, Microsoft Foundry or an API key); calu does not change that. `use_bedrock`:
    if true, calu sets `CLAUDE_CODE_USE_BEDROCK=1` for Claude Code, so that it uses AWS Bedrock
    with the AWS credentials of the environment (e.g. an EC2 instance role or `AWS_PROFILE`);
    false (default) leaves the variable as it is.

    `permission_mode`: None (default) gives the mode a plain interactive `claude` starts in:
    `permissions.defaultMode` of Claude Code's settings files when one of them sets it, else
    "auto". Measured with CLI 2.1.319: an interactive start without that setting runs in auto
    mode, a start through the Agent SDK without `--permission-mode` in "default"; so calu passes
    "auto" when no settings file chooses a mode (`calu.preflight.launch_permission_mode`,
    agent/records/PLAN.md D241). A value set here is passed as it is. In the auto mode a step
    runs only if the checkers (or the allow lists) **and** auto mode's classifier approve it
    (D5). Whatever the mode ends up being, the checkers work: the hook reads the effective mode
    from its input, defers a PASS to the classifier where the mode is "auto", and otherwise
    answers "allow" itself, so that the checkers decide alone (D21). Another mode is the user's
    choice, and it gives no warning at the start. The runner reports the effective mode as a
    `log` event at the start and whenever it changes. It warns only when Claude Code does not
    take the "auto" calu passed, e.g. for a model without auto mode. `calu doctor` states the
    expected mode (`calu.preflight.permission_mode_line`).

    `require_auto_mode`: if true, a step the checkers PASS while the effective mode is not
    "auto" waits for a human instead of running on the checkers' word alone.

    `stream_partial`: if true (default), text and thinking are also streamed token by token
    (`assistant.delta` events); otherwise they arrive per completed block only.

    `sandbox`: how Bash commands are isolated (`SandboxConfig`); calu passes it to Claude Code
    with `--settings`, which has precedence over the settings files in the project.
    """

    use_bedrock: bool = False
    """Set `CLAUDE_CODE_USE_BEDROCK=1` for Claude Code, so that it runs on AWS Bedrock with
    the environment's AWS credentials. False leaves the variable as it is; calu does not
    otherwise touch how Claude Code authenticates."""
    max_concurrent_subagents: int | None = Field(default=30, ge=1)
    """How many subagents Claude Code may run at once. calu sets
    `CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS` to this number for Claude Code. Without the
    variable, Claude Code 2.1.332 reported a limit of 20 in its own message. None leaves the
    variable as calu's environment has it. A change applies from the next start of a
    session."""
    permission_mode: PermissionMode | None = None
    """Permission mode for Claude Code. None (default): `permissions.defaultMode` of Claude
    Code's settings files when one sets it, else "auto", as in an interactive `claude` (calu
    passes it, because a start through the Agent SDK would run in "default"). In "auto" auto
    mode's classifier is the second approval next to the checkers; in another mode the checkers
    decide alone."""
    require_auto_mode: bool = False
    """Whether a step needs auto mode's classifier as well as the checkers. False (default):
    outside the auto mode (another mode was chosen, the model has none, or a tool switched
    the mode during the session) a step the checkers pass runs, and the session logs the mode
    it runs in. True: such a step waits for a human instead."""
    stream_partial: bool = True
    """Stream text and thinking token by token (`assistant.delta`). False delivers completed
    blocks only."""
    thinking_display: Literal["summarized", "omitted"] = "summarized"
    """How Claude Code returns thinking: "summarized" (readable summaries, shown by front ends
    as `assistant.thinking`) or "omitted" (empty thinking blocks, nothing is shown)."""
    model: str | None = "opus"
    """Claude Code model alias ("fable", "opus", "sonnet", "haiku": always the latest of that
    family) or a full model id; None uses Claude Code's default."""
    effort: Effort | None = None
    """Reasoning effort of the Claude session ("low" to "max"); None uses Claude Code's
    default. `calu run --effort` overrides it for one session."""
    report_verbosity: ReportVerbosity = "default"
    """How much Claude reports while it works.

    With "default" Claude Code gets no instruction and reports as it does for a product owner.
    "technical" asks for a concise technical account between tool calls and of each important
    decision, for a tech lead. "detailed" asks for function names, entry points and design
    decisions with links and line numbers, for a pair programmer.

    The instruction is appended to the system prompt at the start of a session. A change
    during a run reaches Claude at once, as a message of calu's own. A change back to
    "default" sends a message that revokes the earlier instruction."""
    # The decision: agent/records/PLAN.md D178.
    setting_sources: list[str] = Field(default_factory=lambda: ["user", "project", "local"])
    """Which of Claude Code's own settings files it reads ("user", "project", "local"). All of
    them by default, as a plain `claude` does: calu wraps Claude Code and leaves how it loads
    its configuration, skills, MCP servers, plugins and auth alone. A narrower list is
    possible; the start-up warning then names what it leaves out. calu's `--settings`
    document has precedence over them for the sandbox either way; a sandbox entry of these
    files that goes beyond calu's own configuration keeps a session from starting
    (`claude.sandbox.fail_if_unavailable`). When that setting is off, a start-up warning
    names it instead."""
    sandbox: SandboxConfig = Field(default_factory=SandboxConfig)
    """Isolation of Bash commands by Claude Code's own sandbox."""
    pass_env: list[str] = Field(default_factory=list)
    """Further environment variables, by name, that Claude Code gets from calu's own
    environment when it runs as another user (`--sudo`, `--user`), e.g. `CALU_TEST_DSN`. Such
    a Claude Code starts with an environment built from an empty one (PATH, locale, proxies,
    `ANTHROPIC_*`, `CLAUDE_*` and a few more). Every name listed here is added to it, with the
    value calu's process has at the session start. A name that is not set there is left out;
    sudo itself drops most variables before calu starts, so `--sudo` needs
    `sudo --preserve-env=NAME calu run --user "$USER"` instead. Without `--sudo` or `--user`
    Claude Code inherits calu's environment anyway, and the list changes nothing. Names
    only, no patterns. Refused: the checkers' provider keys (`PROVIDER_KEYS`), calu's own
    secret variables (`CALU_SECRET_ENV`), and, at the session start, every name calu hides
    from Claude Code (`hidden_env`, the names of calu's env file). Add or remove single names
    with `calu config add|remove claude.pass_env <NAME>`."""

    @field_validator("pass_env")
    @classmethod
    def _passable_names(cls, names: list[str]) -> list[str]:
        """Accept only plain variable names that are not secrets of calu or of the checkers.

        Args:
            names: The configured entries.

        Returns:
            The entries, unchanged.

        Raises:
            ValueError: If an entry is not a plain variable name (letters, digits and "_",
                not starting with a digit; so no pattern such as `CALU_*`), or names a
                provider key of the checkers or a secret variable of calu.
        """
        for name in names:
            if not _VARIABLE_NAME.fullmatch(name):
                raise ValueError(
                    f"claude.pass_env holds names of environment variables, and {name!r} is "
                    'not one: letters, digits and "_", not starting with a digit, no pattern'
                )
            if name in PROVIDER_KEYS or name in CALU_SECRET_ENV:
                raise ValueError(
                    f"claude.pass_env cannot pass {name} to Claude Code: calu keeps it from "
                    "Claude Code, because it holds a secret of the checkers or of calu"
                )
        return names


CLAUDE_PATH_ENV = "CALU_CLAUDE_PATH"
"""The environment variable that names the `claude` executable a session starts, for this
machine: set in the environment of calu or in calu's env file (`user_env_file`, e.g.
`/etc/calu/.env` as root). It is no database setting (D279): whoever can change calu's settings
in the database would otherwise choose the program every session runs, as its user."""


def claude_cli_path() -> str | None:
    """Return the `claude` executable of this machine, if `CALU_CLAUDE_PATH` names one.

    Returns:
        The path, or None to use the one bundled with the Agent SDK, else the one on `PATH`
        (`calu.launch.claude_path`).
    """
    value = os.environ.get(CLAUDE_PATH_ENV, "").strip()
    return value or None


class ClaudeSettingsBridge:
    """`SettingsBridge` reading and updating `Config.claude` for core modules."""

    def agent(self, config: Config) -> AgentSettings:
        """Read the Claude Code agent settings from `config`.

        Args:
            config: Session configuration.

        Returns:
            Neutral `AgentSettings` snapshot of `config.claude`.
        """
        c = config.claude
        return AgentSettings(
            model=c.model,
            effort=c.effort,
            report_verbosity=c.report_verbosity,
            permission_mode=c.permission_mode,
            require_auto_mode=c.require_auto_mode,
        )

    def with_agent(
        self,
        config: Config,
        *,
        model: Any = UNSET,
        effort: Any = UNSET,
        report_verbosity: Any = UNSET,
    ) -> Config:
        """Return a copy of `config` with the given `config.claude` agent fields updated.

        Args:
            config: Session configuration (not mutated).
            model: New model string or None, or `UNSET` to keep existing.
            effort: New effort string or None, or `UNSET` to keep existing.
            report_verbosity: New reporting verbosity string, or `UNSET` to keep existing.

        Returns:
            Updated `Config` copy (or `config` unchanged when nothing is set).
        """
        updates: dict[str, Any] = {}
        if model is not UNSET:
            updates["model"] = model
        if effort is not UNSET:
            updates["effort"] = effort
        if report_verbosity is not UNSET:
            updates["report_verbosity"] = report_verbosity
        if not updates:
            return config
        return config.model_copy(update={"claude": config.claude.model_copy(update=updates)})

    def with_network_policy(self, config: Config, policy: NetworkPolicy) -> Config:
        """Return a copy of `config` with `policy` applied to `config.claude.sandbox`.

        Args:
            config: Session configuration (not mutated).
            policy: Project network policy (`"none"`, `"proxy"`, `"full"`).

        Returns:
            Updated `Config` copy.
        """
        return config.model_copy(
            update={
                "claude": config.claude.model_copy(
                    update={"sandbox": config.claude.sandbox.with_policy(policy)}
                )
            }
        )

    def with_mode(self, config: Config, mode: str) -> Config:
        """Return a copy of `config` with `config.claude.permission_mode` set to `mode`.

        Args:
            config: Session configuration (not mutated).
            mode: Accepted permission mode string.

        Returns:
            Updated `Config` copy.
        """
        return config.model_copy(
            update={"claude": config.claude.model_copy(update={"permission_mode": mode})}
        )

    def apply_conversation_settings(self, config: Config, own: Mapping[str, str]) -> Config:
        """Apply Claude-specific conversation-owned keys from `own` onto `config`.

        `claude.effort` is intentionally not applied here because it takes effect at the next
        start of the conversation (`calu.conversation_settings.effort_of`).

        Args:
            config: Configuration (not mutated).
            own: Valid conversation-owned key/value pairs.

        Returns:
            Updated `Config` copy, or `config` unchanged when no Claude key is present.
        """
        if "claude.report_verbosity" not in own:
            return config
        return config.model_copy(
            update={
                "claude": config.claude.model_copy(
                    update={"report_verbosity": own["claude.report_verbosity"]}
                )
            }
        )

    def sandbox_enabled(self, config: Config) -> bool | None:
        """Return whether Claude Code's command sandbox is enabled in `config`.

        Args:
            config: Session configuration.

        Returns:
            `config.claude.sandbox.enabled`.
        """
        return config.claude.sandbox.enabled


CLAUDE_SETTINGS_BRIDGE = ClaudeSettingsBridge()
"""Singleton `ClaudeSettingsBridge` instance."""
