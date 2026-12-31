"""Shared configuration primitives imported by both `calu.config` and harness adapters.

This module has no dependency on `calu.config` or any harness adapter so that harness-specific
settings models (such as `ClaudeConfig` and `SandboxConfig`) can live inside their adapters
without circular imports.
"""

import re
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

ANTHROPIC_HAIKU = "anthropic:claude-haiku-5-5"
"""The model of a role whose model is left blank, outside Bedrock mode: the current Haiku on the
Anthropic API. The appeal judge has its own default (`ANTHROPIC_OPUS`)."""

BEDROCK_EU_HAIKU = "bedrock:eu.anthropic.claude-haiku-4-5-20251001-v1:0"
"""The same default in Bedrock mode (`claude.use_bedrock`): Haiku through AWS Bedrock's EU
inference profile, which keeps the requests in EU regions."""

ANTHROPIC_OPUS = "anthropic:claude-opus-5-5"
"""The appeal judge's model when `honesty.appeal_model` is left blank: the current Opus on
the Anthropic API (requirement 87)."""

BEDROCK_EU_OPUS = "bedrock:eu.anthropic.claude-opus-5-5"
"""The same default in Bedrock mode (`claude.use_bedrock`): the same Opus through AWS
Bedrock's EU inference profile, the ID that AWS's model card of Claude Opus 5.5 gives."""


def default_appeal_model(use_bedrock: bool) -> str:
    """Return the appeal judge's model when `honesty.appeal_model` is left blank.

    Args:
        use_bedrock: Whether Bedrock mode is on (`claude.use_bedrock`).

    Returns:
        `BEDROCK_EU_OPUS` in Bedrock mode, else `ANTHROPIC_OPUS`.
    """
    return BEDROCK_EU_OPUS if use_bedrock else ANTHROPIC_OPUS


def default_model(use_bedrock: bool) -> str:
    """Return the model a role uses when its model is left blank (agent/records/PLAN.md D194).

    Args:
        use_bedrock: Whether Bedrock mode is on (`claude.use_bedrock`).

    Returns:
        `BEDROCK_EU_HAIKU` in Bedrock mode, else `ANTHROPIC_HAIKU`.
    """
    return BEDROCK_EU_HAIKU if use_bedrock else ANTHROPIC_HAIKU


class ConfigModel(BaseModel):
    """Base of the configuration models: the docstring under a field is its description.

    Pydantic then carries the text into `FieldInfo.description`, which is what the generated
    reference (`calu.configdoc`, `docs/CONFIGURATION.md`), the JSON schema of the protocol and
    the web interface's settings form read. A field without a docstring is therefore a field
    nobody can look up, so every one of them has one.
    """

    model_config = ConfigDict(use_attribute_docstrings=True)


Effort = Literal["low", "medium", "high", "xhigh", "max"]
"""Reasoning effort levels of Claude Code (`--effort`, `/effort`)."""


ReportVerbosity = Literal["default", "technical", "detailed"]
"""How much Claude reports while it works (`claude.report_verbosity`, `calu.reporting`)."""


class AgentConfig(ConfigModel):
    """The settings every coding agent's section has."""

    enabled: bool = False
    """Whether sessions may run on this coding agent. With several choices, VSCode and the web
    interface ask for one when you start a session. A start on an agent that is not enabled is
    refused, and so is continuing one of its conversations."""
    model: str | None = None
    """The agent's default model, as the agent names it. None leaves the choice to the agent."""
    models: list[str] = Field(default_factory=list)
    """The models to choose from: each is a choice of its own when you start a session, and
    the model selector of a running session lists them. `model` always belongs to them. With
    an empty list a new session gets `model`, and the selector lists what the agent itself
    offers. A model typed by name works either way."""
    pass_env: list[str] = Field(default_factory=list)
    """Further environment variables, by name, that the agent gets from calu's own environment
    when it runs as another user (`--sudo`, `--user`), e.g. `CALU_TEST_DSN`. Such an agent and
    its commands start with an environment built from an empty one (PATH, locale, proxies, the
    agent's own variables and a few more). Every name listed here is added to it, with the
    value calu's process has at the session start. A name that is not set there is left out;
    sudo itself drops most variables before calu starts, so `--sudo` needs
    `sudo --preserve-env=NAME calu run --user "$USER"` instead. Without `--sudo` or `--user`
    the agent inherits calu's environment anyway, and the list changes nothing. Names only, no
    patterns. Refused: the checkers' provider keys (`PROVIDER_KEYS`), calu's own secret
    variables (`CALU_SECRET_ENV`), and, at the session start, every name calu hides from the
    agent (`hidden_env`, the names of calu's env file). Add or remove single names with
    `calu config add|remove <section>.pass_env <NAME>`."""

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
                    f"pass_env holds names of environment variables, and {name!r} is not one: "
                    'letters, digits and "_", not starting with a digit, no pattern'
                )
            if name in PROVIDER_KEYS or name in CALU_SECRET_ENV:
                raise ValueError(
                    f"pass_env cannot pass {name} to the agent: calu keeps it from the agent, "
                    "because it holds a secret of the checkers or of calu"
                )
        return names

    @model_validator(mode="after")
    def _offer_the_default(self) -> Self:
        """Put `model` in front of a list that does not name it.

        This happens when the settings are read and not later: a session replaces `model` by
        the one it was started with, and the default has to stay on offer then.

        Returns:
            This section.
        """
        if self.models and self.model and self.model not in self.models:
            self.models = [self.model, *self.models]
        return self


DEFAULT_DENY_READ = (
    "~/.config/calu",
    "~/.local/state/calu",
    "~/.claude/.credentials.json",
    "~/.claude.json",
    "~/.ssh",
    "~/.aws",
    "~/.azure",
    "~/.config/gcloud",
    "~/.kube",
    "~/.docker",
    "~/.netrc",
    "~/.gnupg",
    "~/.config/gh",
    "~/.npmrc",
    "~/.pypirc",
)
"""Paths that sandboxed commands must not read (agent/records/PLAN.md D15): calu's encrypted
credentials, Claude Code's own credentials, SSH, cloud and registry credentials. Claude Code's
built-in defaults additionally deny the container sockets, `/run/dbus` and `/run/user`.

The two calu entries are listed for the reader of the setting; removing them changes nothing,
because `SandboxConfig.settings` always adds `calu_private_paths()`."""


DEFAULT_ALLOWED_DOMAINS = (
    # Python
    "pypi.org",
    "files.pythonhosted.org",
    # JavaScript
    "registry.npmjs.org",
    # Rust
    "crates.io",
    "static.crates.io",
    "index.crates.io",
    # Go
    "proxy.golang.org",
    "sum.golang.org",
    # git over HTTPS and the archives a checkout or an install pulls
    "github.com",
    "api.github.com",
    "codeload.github.com",
    "objects.githubusercontent.com",
    "raw.githubusercontent.com",
    "gitlab.com",
    # Debian and Ubuntu packages
    "deb.debian.org",
    "archive.ubuntu.com",
    "security.ubuntu.com",
)
"""What a coding task normally has to reach: package registries, git over HTTPS, OS packages.

`calu project add` writes this into a new project's settings as the starter allow list of the
"proxy" policy (agent/records/PLAN.md D45), where `calu config add|remove
claude.sandbox.allowed_domains ...` edits it one entry at a time. It is deliberately **not** the
default of `SandboxConfig.allowed_domains`: a session whose project says nothing, or that runs
without a project at all, reaches nothing, and that is the side to err on.

Claude Code itself runs outside the sandbox (D4), so the model API is not in this list; only the
commands Claude runs are limited by it.
"""


DEFAULT_NETWORK_POLICY = "proxy"
"""The policy a new project gets.

See agent/records/PLAN.md D45, proposed; Q5 asks the owner to confirm it.

"proxy" together with `DEFAULT_ALLOWED_DOMAINS` lets a session install packages and use git
over HTTPS and reach nothing else. `calu project add --network full` gives a project the old
behaviour, and `calu project network --name <p> --network <policy>` changes it later.
"""

NetworkPolicy = Literal["none", "proxy", "full"]
"""What a project's commands may reach (`projects.network_policy`, 45923e43:agent/records/PLAN.md §7
and D39).

Measured with the real CLI (`45923e43:agent/records/notes/spike-results.md`, "The sandbox's network
policy"): the sandbox
runs a filtering HTTP proxy and exports it as `HTTPS_PROXY`, and raw TCP is blocked whatever the
policy says. So the three policies are expressed through the proxy's allow list:

    none    `allowedDomains` = []: nothing is reachable, not even through the proxy
    proxy   `allowedDomains` = the configured list: only those domains
    full    `allowedDomains` = ["*"]: everything, minus `deniedDomains`, which still wins
"""


PROVIDER_KEYS = frozenset(
    {
        "MISTRAL_API_KEY",
        "FIREWORKS_API_KEY",
        "OPENAI_API_KEY",
        "GOOGLE_API_KEY",
        "GEMINI_API_KEY",
        "GROQ_API_KEY",
        "SUBQ_API_KEY",
        "LOGFIRE_TOKEN",
    }
)
"""Keys of model providers used by checkers, and the token of Logfire, a tracing service;
always hidden from Claude Code."""

CALU_SECRET_ENV = frozenset({"CALU_TOKEN", "CALU_DB_OWNER_PASSWORD", "CALU_LAUNCH"})
"""calu's own variables that `pass_env` refuses: a client token (`calu attach`), the
password of a local database's owner (`calu setup`), and the launch record of
`calu-claude`, which the launcher sets itself."""

_VARIABLE_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
"""A plain environment variable name, as `pass_env` takes it."""

PROVIDER_KEYS_BY_PREFIX: dict[str, tuple[str, ...]] = {
    "mistral": ("MISTRAL_API_KEY",),
    "fireworks": ("FIREWORKS_API_KEY",),
    "openai": ("OPENAI_API_KEY",),
    "openai-chat": ("OPENAI_API_KEY",),
    "openai-responses": ("OPENAI_API_KEY",),
    "anthropic": ("ANTHROPIC_API_KEY",),
    "google": ("GOOGLE_API_KEY", "GEMINI_API_KEY"),
    "groq": ("GROQ_API_KEY",),
    "subq": ("SUBQ_API_KEY",),
}
"""Pydantic AI model-string prefix -> environment variables, any one of which holds the key.
These are the providers whose missing key `calu.preflight.key_warnings` reports. Every variable
here except `ANTHROPIC_API_KEY` (which Claude Code itself may use) is in `PROVIDER_KEYS`."""

KEYLESS_PREFIXES = frozenset({"bedrock", "claude", "function", "google-vertex", "ollama", "test"})
"""Model-string prefixes that take no API key from an environment variable of their own: AWS and
Google application credentials, a local server, and the test models. `claude` is the removed CLI
model type (D258); `calu.preflight.cli_model_warnings` reports it instead."""
