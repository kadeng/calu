"""Claude Code preflight checks: sandbox tools, network policy, settings files, permission mode."""

from __future__ import annotations

import json
import os
import shutil
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING

from calu import asuser
from calu.credentials import CredentialError, CredentialStore
from calu.harness import project_docs
from calu.harness.adapters.claude.config import ClaudeConfig, PermissionMode
from calu.preflight import (
    NAMESPACE_REMEDY,
    OWN_PROC_REMEDY,
    SANDBOX_ENTRY_REMEDY,
    SANDBOX_PACKAGES,
    SANDBOX_TOOLS,
    missing_sandbox_tools,
    password_commands,
    sandbox_start_problem,
)

if TYPE_CHECKING:
    from calu.config import Config


def claude_home() -> Path:
    """Return the home directory Claude Code of a session reads its user settings from.

    Returns:
        `calu.asuser.home()`. Under `--user` calu runs as root, so `Path.home()` would name
        root's home, not the one Claude Code gets.
    """
    return asuser.home()


def sandbox_warnings(config: Config) -> list[str]:
    """Report missing prerequisites of Claude Code's sandbox (agent/records/PLAN.md D15).

    Side effects: those of `sandbox_start_problem`, once or twice, when the sandbox is on and
    its programs are installed.

    Args:
        config: The session configuration.

    Returns:
        One warning if the sandbox is off, one warning naming every missing program, or one
        warning that the sandbox cannot start here, with what bubblewrap said and what helps.
        An empty list if none of these holds. With `sandbox.fail_if_unavailable` the
        warning about missing programs says that Claude Code will refuse to start. The
        warning about a sandbox that is off depends on `auto_escalate.unchecked`, with which
        neither checkers nor deny lists apply.
    """
    sandbox = config.claude.sandbox
    if not sandbox.enabled:
        protection = (
            "The supervision level is Unchecked, so calu's checkers and deny lists do not "
            "protect this machine either, only Claude Code's own permission check."
            if config.auto_escalate.unchecked
            else "Only the checkers and the deny lists protect this machine."
        )
        return [
            "The sandbox for Bash commands is off: commands run with the full rights of the "
            f"user Claude Code runs as. {protection}"
        ]
    missing = missing_sandbox_tools()
    if not missing:
        problem = sandbox_start_problem(sandbox.weaker_nested_sandbox)
        if not problem:
            return []
        own_proc = not sandbox.weaker_nested_sandbox and not sandbox_start_problem(weaker=True)
        return [
            f"Claude Code's sandbox cannot start here ({problem}), so every Bash command of "
            f"Claude fails. {OWN_PROC_REMEDY if own_proc else NAMESPACE_REMEDY}."
        ]
    consequence = (
        "Claude Code refuses to start without a working sandbox (sandbox.fail_if_unavailable)."
        if sandbox.fail_if_unavailable
        else "Claude Code would run commands without a sandbox."
    )
    return [
        f"The sandbox needs {' and '.join(missing)}, which {'is' if len(missing) == 1 else 'are'}"
        f" not installed. {consequence} Install them (Debian/Ubuntu: apt install"
        f" {SANDBOX_PACKAGES})."
    ]


UNIX_SOCKET_PATH_MAX = 107
"""Longest path a Linux Unix socket can be bound to (`sun_path` holds 108 bytes with the NUL)."""

SANDBOX_SOCKET_NAME_LENGTH = len("/claude-socks-") + 16 + len(".sock")
"""What Claude Code's Linux sandbox appends to the temporary directory for its proxy bridge
sockets (`<tmpdir>/claude-socks-<16 hex digits>.sock`, the longer of its two names; seen in
Claude Code 2.1.319)."""


def sandbox_socket_warnings(config: Config, environ: Mapping[str, str] | None = None) -> list[str]:
    """Report a temporary directory too long for the sandbox's bridge sockets (Linux).

    Args:
        config: The session configuration.
        environ: The environment Claude Code inherits; None uses `os.environ`.

    Returns:
        One warning naming the directory and the fix, or an empty list if the sandbox is off,
        the platform is not Linux, Claude Code runs as another user, or the path fits.
    """
    if not config.claude.sandbox.enabled or not sys.platform.startswith("linux"):
        return []
    if asuser.active() is not None:
        return []
    env = os.environ if environ is None else environ
    tmpdir = next((env[name] for name in ("TMPDIR", "TMP", "TEMP") if env.get(name)), "/tmp")
    tmpdir = tmpdir.rstrip("/") or "/"
    length = len(tmpdir.encode()) + SANDBOX_SOCKET_NAME_LENGTH
    if length <= UNIX_SOCKET_PATH_MAX:
        return []
    return [
        f"The temporary directory {tmpdir} is too long for the sandbox: Claude Code creates its "
        f"proxy sockets there, and their path ({length} bytes) exceeds the {UNIX_SOCKET_PATH_MAX}"
        ' bytes a Unix socket allows. The sandbox will not start ("Failed to create bridge '
        "sockets\"), so Claude's commands fail. Start calu with a shorter TMPDIR (at most "
        f"{UNIX_SOCKET_PATH_MAX - SANDBOX_SOCKET_NAME_LENGTH} bytes), for example unset it."
    ]


def network_warnings(config: Config, platform: str | None = None) -> list[str]:
    """Report sandbox network settings that an operator should notice at session start.

    Args:
        config: The session configuration, with the project's network policy applied.
        platform: Operating system string (`sys.platform` if None).

    Returns:
        Warnings for full network access, fully blocked network access, or Linux
        `allow_unix_sockets`; [] when the sandbox is off.
    """
    sandbox = config.claude.sandbox
    if not sandbox.enabled:
        return []
    said: list[str] = []
    if sandbox.allow_unix_sockets and (platform or sys.platform).startswith("linux"):
        said.append(
            "claude.sandbox.allow_unix_sockets has no effect on Linux: Claude Code applies it "
            "on macOS only, and its Linux sandbox refuses every Unix socket a command creates "
            f"({', '.join(sandbox.allow_unix_sockets)} included). A command that needs such a "
            "socket, e.g. a database test, cannot reach it in the session."
        )
    if not sandbox.allowed_domains:
        said.append(
            "the sandbox blocks every outgoing connection of a command (network policy "
            '"none", or "proxy" with an empty allow list), so a download or an install will '
            "fail. Let one through with `calu config add claude.sandbox.allowed_domains "
            "<domain> [--project <project>]`."
        )
    elif "*" in sandbox.allowed_domains:
        denied = f", except {', '.join(sandbox.denied_domains)}" if sandbox.denied_domains else ""
        said.append(
            "the sandbox lets commands reach every domain through its proxy (network policy "
            f'"full"{denied}). Narrow it with `calu project network --name <project> --network '
            "proxy` and `claude.sandbox.allowed_domains`."
        )
    return said


def self_approval_warnings(config: Config, store: CredentialStore | None = None) -> list[str]:
    """Warn if Claude's commands could read a passwordless credential without a working sandbox.

    Args:
        config: The session configuration.
        store: The credential store; None opens the default one.

    Returns:
        One warning naming the credentials, or []. It is [] when the sandbox is on and either
        `fail_if_unavailable` is set or its programs are installed, when no credential is stored
        without a password, and also when the store cannot be read.
    """
    sandbox = config.claude.sandbox
    working = sandbox.enabled and (
        sandbox.fail_if_unavailable or all(shutil.which(tool) for tool in SANDBOX_TOOLS)
    )
    if working:
        return []
    try:
        store = store if store is not None else CredentialStore()
        unprotected = sorted(n for n in store.names() if not store.needs_password(n))
    except CredentialError, OSError:
        return []
    if not unprotected:
        return []
    guard = (
        "Claude Code's own permission check (the supervision level is Unchecked)"
        if config.auto_escalate.unchecked
        else "the checkers' judgement"
    )
    return [
        f"Without a working sandbox, the credential(s) {', '.join(unprotected)} stored without a "
        f"password are kept from the programs Claude runs only by {guard}, and "
        "such a credential can resolve escalations. Switch the sandbox on, or put a password "
        f"back on them ({password_commands(unprotected)})."
    ]


MAX_INSTRUCTIONS_BYTES = 4 * 1024 * 1024
"""Claude Code takes an instruction file up to this size whole and leaves out a longer one
(2.1.352: all of 3.9 million bytes were in the request, nothing of 4.3 million)."""

CLAUDE_FILES = ("CLAUDE.md", ".claude/CLAUDE.md", "CLAUDE.local.md")
"""Claude Code's own instruction files of a project."""


def unread_instructions(config: Config, workspace: Path) -> str:
    """Say which instruction file of the project Claude Code would leave out for its length.

    Args:
        config: The session configuration.
        workspace: The project directory.

    Returns:
        As `project_docs.unread`; "" if `claude.setting_sources` leaves the project's files out
        on purpose. `AGENTS.md` counts only where Claude Code reads it (`agents_md_warnings`).
    """
    if "project" not in config.claude.setting_sources:
        return ""
    names = CLAUDE_FILES if _claude_file(workspace) else (*CLAUDE_FILES, "AGENTS.md")
    beyond = "Claude Code leaves out a file of more than 4 MiB without saying so"
    return project_docs.unread(workspace, names, MAX_INSTRUCTIONS_BYTES, beyond)


def _claude_file(workspace: Path) -> Path | None:
    """Find the file because of which Claude Code does not read the project's `AGENTS.md`.

    Args:
        workspace: The project directory.

    Returns:
        The nearest `CLAUDE.md` or `CLAUDE.local.md` in the project or above it, or None.
    """
    for directory in (workspace, *workspace.parents):
        for name in ("CLAUDE.md", "CLAUDE.local.md"):
            if (directory / name).is_file():
                return directory / name
    return None


def agents_md_warnings(config: Config, workspace: Path | None) -> list[str]:
    """Say that Claude Code does not read an `AGENTS.md` beside a `CLAUDE.md`.

    Args:
        config: The session configuration.
        workspace: The project directory; None skips the check.

    Returns:
        One warning, or [] if there is no `AGENTS.md`, no `CLAUDE.md`, both are the same file,
        or the `CLAUDE.md` mentions `AGENTS.md`.
    """
    if workspace is None or "project" not in config.claude.setting_sources:
        return []
    agents, claude = workspace / "AGENTS.md", _claude_file(workspace)
    try:
        if claude is None or not agents.is_file() or claude.samefile(agents):
            return []
        if "AGENTS.md" in claude.read_text(encoding="utf-8", errors="replace"):
            return []
    except OSError:
        return []
    return [
        f"Claude Code does not read this project's AGENTS.md, because {claude} exists. To have "
        "both read, add the line `@AGENTS.md` to that file."
    ]


USER_SETTINGS_KEYS = ("hooks", "enabledPlugins", "env")
"""Keys of `~/.claude/settings.json` whose absence changes what Claude does in a session."""


def setting_source_warnings(
    config: Config, home: Path | None = None, workspace: Path | None = None
) -> list[str]:
    """Name the user's own Claude Code setup that a calu session leaves out (D144, Q21).

    Args:
        config: The session configuration.
        home: The home directory; None uses `claude_home()`.
        workspace: The project directory, for `.claude/settings.local.json`; None skips it.

    Returns:
        One warning listing what is left out and the command that includes it, or [] when
        none of the user's own files is left out. A missing "project" source is not reported.
    """
    sources = set(config.claude.setting_sources)
    home = home if home is not None else claude_home()
    missing: list[str] = []
    if "user" not in sources:
        settings = _json_object(home / ".claude" / "settings.json")
        keys = [key for key in USER_SETTINGS_KEYS if settings.get(key)]
        if keys:
            missing.append(f"~/.claude/settings.json ({', '.join(keys)})")
        if (home / ".claude" / "CLAUDE.md").is_file():
            missing.append("~/.claude/CLAUDE.md")
        skills = home / ".claude" / "skills"
        try:
            if skills.is_dir() and any(skills.iterdir()):
                missing.append("~/.claude/skills/")
        except OSError:
            pass
    local = workspace / ".claude" / "settings.local.json" if workspace is not None else None
    if "local" not in sources and local is not None and local.is_file():
        missing.append(".claude/settings.local.json")
    if not missing:
        return []
    return [
        "Claude Code reads only the settings sources "
        f"{sorted(sources) or 'none'} in this session (claude.setting_sources), so these of "
        f"yours are not loaded: {'; '.join(missing)}. To include them: "
        "`calu config add claude.setting_sources user` (and `local`) -- note that permission "
        "rules in them then let Claude Code approve steps by itself."
    ]


SANDBOX_LIST_KEYS = (
    ("excludedCommands", ("excludedCommands",), "excluded_commands"),
    ("filesystem.allowRead", ("filesystem", "allowRead"), None),
    ("filesystem.allowWrite", ("filesystem", "allowWrite"), None),
    ("network.allowedDomains", ("network", "allowedDomains"), "allowed_domains"),
    ("network.allowUnixSockets", ("network", "allowUnixSockets"), "allow_unix_sockets"),
)
"""Lists of a settings file's `sandbox` object that widen the sandbox."""

SANDBOX_SWITCH_KEYS = (
    ("enabled", ("enabled",), False, "enabled"),
    ("failIfUnavailable", ("failIfUnavailable",), False, "fail_if_unavailable"),
    ("allowUnsandboxedCommands", ("allowUnsandboxedCommands",), True, "allow_unsandboxed_commands"),
    ("autoAllowBashIfSandboxed", ("autoAllowBashIfSandboxed",), True, "auto_allow_bash"),
    ("enableWeakerNestedSandbox", ("enableWeakerNestedSandbox",), True, "weaker_nested_sandbox"),
    ("enableWeakerNetworkIsolation", ("enableWeakerNetworkIsolation",), True, None),
    ("network.allowAllUnixSockets", ("network", "allowAllUnixSockets"), True, None),
    ("network.allowLocalBinding", ("network", "allowLocalBinding"), True, None),
)
"""Switches of a settings file's `sandbox` object."""

SANDBOX_VALUE_KEYS = (
    ("network.httpProxyPort", ("network", "httpProxyPort")),
    ("network.socksProxyPort", ("network", "socksProxyPort")),
    ("ignoreViolations", ("ignoreViolations",)),
)
"""Keys of a settings file's `sandbox` object that calu never writes."""


def _claude_config(config: Config | ClaudeConfig) -> ClaudeConfig:
    """Extract `ClaudeConfig` from either `Config` or `ClaudeConfig`.

    Args:
        config: Full `Config` or `ClaudeConfig`.

    Returns:
        `ClaudeConfig` instance.
    """
    return config if isinstance(config, ClaudeConfig) else config.claude


def settings_file_sandbox_findings(
    config: Config | ClaudeConfig, home: Path | None = None, workspace: Path | None = None
) -> list[tuple[str, list[str]]]:
    """List sandbox entries of Claude Code's settings files that go beyond calu's configuration.

    Args:
        config: The session configuration, or its `claude` part alone, with the project's
            network policy applied.
        home: The home directory; None uses `claude_home()`, or `$CLAUDE_CONFIG_DIR`.
        workspace: The project directory; None skips the project and the local file.

    Returns:
        `(label, entries)` for every loaded file that has entries beyond calu's configuration,
        that exists but cannot be read as a JSON object, or whose `sandbox` is not an object.
        [] while `claude.sandbox.enabled` is false; no file is read then.
    """
    claude = _claude_config(config)
    sandbox = claude.sandbox
    if not sandbox.enabled:
        return []
    sources = set(claude.setting_sources)
    files: list[tuple[str, Path]] = []
    if "user" in sources:
        files.append(user_settings_file(home))
    if workspace is not None and "project" in sources:
        files.append((".claude/settings.json", workspace / ".claude" / "settings.json"))
    if workspace is not None and "local" in sources:
        files.append((".claude/settings.local.json", workspace / ".claude" / "settings.local.json"))
    findings: list[tuple[str, list[str]]] = []
    for label, path in files:
        document = _json_document(path)
        if document is None:
            findings.append((label, ["the file exists but calu cannot read it as a JSON object"]))
            continue
        found = document.get("sandbox")
        if found is None:
            continue
        if not isinstance(found, dict):
            findings.append((label, [f"sandbox: {json.dumps(found)[:80]} (not an object)"]))
            continue
        beyond: list[str] = []
        for name in _unknown_sandbox_keys(found):
            beyond.append(f"{name}: {json.dumps(_nested(found, tuple(name.split('.'))))[:80]}")
        for name, keys, field in SANDBOX_LIST_KEYS:
            value = _nested(found, keys)
            if value is None:
                continue
            if not isinstance(value, list):
                beyond.append(f"{name}: {json.dumps(value)[:80]} (not a list)")
                continue
            own = set(getattr(sandbox, field)) if field else set()
            if name == "network.allowedDomains" and "*" in own:
                continue
            extra = [str(entry) for entry in value if str(entry) not in own]
            if extra:
                beyond.append(f"{name}: {', '.join(extra)}")
        for name, keys, weak, field in SANDBOX_SWITCH_KEYS:
            own_value = getattr(sandbox, field) if field else not weak
            value = _nested(found, keys)
            if value is not None and value is not (not weak) and own_value is not weak:
                beyond.append(f"{name}: {json.dumps(value)[:80]}")
        for name, keys in SANDBOX_VALUE_KEYS:
            value = _nested(found, keys)
            if value is not None:
                beyond.append(f"{name}: {json.dumps(value)[:80]}")
        if beyond:
            findings.append((label, beyond))
    return findings


def settings_file_sandbox_blockers(
    config: Config | ClaudeConfig, home: Path | None = None, workspace: Path | None = None
) -> list[str]:
    """Return the reasons for which a session must not start: sandbox entries of settings files.

    Args:
        config: The session configuration, or its `claude` part alone, with the project's
            network policy applied.
        home: The home directory; None uses `$CLAUDE_CONFIG_DIR` if set, else `claude_home()`.
        workspace: The project directory; None skips the project and the local file.

    Returns:
        One sentence per file of `settings_file_sandbox_findings`, or [] when there is no
        finding or `claude.sandbox.fail_if_unavailable` is false.
    """
    claude = _claude_config(config)
    if not claude.sandbox.fail_if_unavailable:
        return []
    return [
        f"{label} holds sandbox settings that go beyond calu's configuration "
        f"({'; '.join(beyond)}). calu passes its own sandbox settings with --settings, but "
        "cannot be sure that Claude Code leaves such entries of a settings file without "
        "effect, so no session starts, and a Bash step waits for a human, while they are "
        f"there (claude.sandbox.fail_if_unavailable). {SANDBOX_ENTRY_REMEDY}"
        for label, beyond in settings_file_sandbox_findings(config, home, workspace)
    ]


def settings_file_sandbox_warnings(
    config: Config, home: Path | None = None, workspace: Path | None = None
) -> list[str]:
    """Name sandbox entries of Claude Code's settings files that go beyond calu's configuration.

    Args:
        config: The session configuration, with the project's network policy applied.
        home: The home directory; None uses `$CLAUDE_CONFIG_DIR` if set, else `claude_home()`.
        workspace: The project directory; None skips the project and the local file.

    Returns:
        Blockers when `fail_if_unavailable` is on, else one warning per finding.
    """
    if config.claude.sandbox.fail_if_unavailable:
        return settings_file_sandbox_blockers(config, home, workspace)
    return [
        f"{label} holds sandbox settings that go beyond calu's configuration "
        f"({'; '.join(beyond)}). calu passes its own sandbox settings with --settings, which "
        "has precedence; whether Claude Code leaves every such entry without effect was "
        "measured only for the project's files, three keys and Claude Code 2.1.319. The "
        "session runs anyway, because claude.sandbox.fail_if_unavailable is off. "
        f"{SANDBOX_ENTRY_REMEDY}"
        for label, beyond in settings_file_sandbox_findings(config, home, workspace)
    ]


AUTO_MODE = "auto"
"""The permission mode in which Claude Code's classifier decides next to calu's checkers."""


def settings_permission_mode(
    config: Config | ClaudeConfig, home: Path | None = None, workspace: Path | None = None
) -> tuple[str, str] | None:
    """Read `permissions.defaultMode` from the Claude Code settings files a session loads.

    Args:
        config: The session configuration, or its `claude` part alone.
        home: The home directory; None uses `claude_home()`, or `$CLAUDE_CONFIG_DIR`.
        workspace: The project directory; None skips the project and the local file.

    Returns:
        `(mode, "permissions.defaultMode in <file>")` for the first file that sets it, else None.
    """
    claude = _claude_config(config)
    sources = set(claude.setting_sources)
    files: list[tuple[str, Path]] = []
    if workspace is not None and "local" in sources:
        files.append((".claude/settings.local.json", workspace / ".claude" / "settings.local.json"))
    if workspace is not None and "project" in sources:
        files.append((".claude/settings.json", workspace / ".claude" / "settings.json"))
    if "user" in sources:
        files.append(user_settings_file(home))
    for label, path in files:
        mode = _nested(_json_object(path), ("permissions", "defaultMode"))
        if isinstance(mode, str) and mode:
            return mode, f"permissions.defaultMode in {label}"
    return None


def launch_permission_mode(
    config: Config | ClaudeConfig, home: Path | None = None, workspace: Path | None = None
) -> PermissionMode | None:
    """Choose the `--permission-mode` calu passes when it starts Claude Code (D241).

    Args:
        config: The session configuration, or its `claude` part alone.
        home: The home directory; None uses `$CLAUDE_CONFIG_DIR` if set, else `claude_home()`.
        workspace: The project directory; None skips the project and the local file.

    Returns:
        The mode to pass, or None to let Claude Code apply its settings file.
    """
    claude = _claude_config(config)
    if claude.permission_mode is not None:
        return claude.permission_mode
    if settings_permission_mode(claude, home, workspace) is not None:
        return None
    return "auto"


def expected_permission_mode(
    config: Config, home: Path | None = None, workspace: Path | None = None
) -> tuple[str, str]:
    """Work out the permission mode a Claude Code session is expected to start in.

    Args:
        config: The session configuration.
        home: The home directory; None uses `$CLAUDE_CONFIG_DIR` if set, else `claude_home()`.
        workspace: The project directory; None skips the project and the local file.

    Returns:
        `(mode, source_phrase)`.
    """
    if config.claude.permission_mode is not None:
        return config.claude.permission_mode, "claude.permission_mode"
    from_file = settings_permission_mode(config, home, workspace)
    if from_file is not None:
        return from_file
    return AUTO_MODE, "calu's default, as in an interactive claude"


def permission_mode_line(
    config: Config, home: Path | None = None, workspace: Path | None = None
) -> tuple[bool, str]:
    """Say in one line whether auto mode's classifier is expected to decide next to the checkers.

    Args:
        config: The session configuration.
        home: The home directory; None uses `$CLAUDE_CONFIG_DIR` if set, else `claude_home()`.
        workspace: The project directory; None skips the project and the local file.

    Returns:
        `(True if expected mode is "auto", description line)`.
    """
    mode, source = expected_permission_mode(config, home, workspace)
    if mode == AUTO_MODE:
        return True, (
            f"permission mode \"auto\" ({source}): a step needs calu's checkers and auto mode's "
            "classifier."
        )
    consequence = (
        "a step the checkers pass waits for a human (claude.require_auto_mode)"
        if config.claude.require_auto_mode
        else "a step the checkers pass runs on their approval alone"
    )
    return False, (
        f'permission mode "{mode}" ({source}): auto mode\'s classifier is off, so {consequence}.'
    )


def _nested(document: dict[str, object], keys: tuple[str, ...]) -> object:
    """Look up a value below nested JSON objects.

    Args:
        document: The outer object.
        keys: The keys from the outside in.

    Returns:
        The value, or None if a key is missing or a level is not an object.
    """
    value: object = document
    for key in keys:
        if not isinstance(value, dict):
            return None
        value = value.get(key)
    return value


def user_settings_file(home: Path | None = None) -> tuple[str, Path]:
    """Locate the user's Claude Code settings file.

    Args:
        home: The home directory to look in; None follows `$CLAUDE_CONFIG_DIR` or `claude_home()`.

    Returns:
        `(label, path)`.
    """
    if home is not None:
        return "~/.claude/settings.json", home / ".claude" / "settings.json"
    relocated = os.environ.get("CLAUDE_CONFIG_DIR")
    if relocated:
        return "$CLAUDE_CONFIG_DIR/settings.json", Path(relocated) / "settings.json"
    return "~/.claude/settings.json", claude_home() / ".claude" / "settings.json"


def _unknown_sandbox_keys(found: dict[str, object]) -> list[str]:
    """List the keys of a settings file's `sandbox` object that calu's tables do not know.

    Args:
        found: The `sandbox` object.

    Returns:
        Dotted names, e.g. "network.someKey", in the file's order.
    """
    known = {keys for _name, keys, *_rest in (*SANDBOX_LIST_KEYS, *SANDBOX_SWITCH_KEYS)}
    known |= {keys for _name, keys in SANDBOX_VALUE_KEYS}
    known |= {("filesystem", "denyRead"), ("filesystem", "denyWrite"), ("network", "deniedDomains")}
    groups = {keys[0] for keys in known if len(keys) > 1}
    unknown: list[str] = []
    for key, value in found.items():
        if key in groups and isinstance(value, dict):
            unknown += [f"{key}.{inner}" for inner in value if (key, inner) not in known]
        elif (key,) not in known:
            unknown.append(key)
    return unknown


def _json_document(path: Path) -> dict[str, object] | None:
    """Read a JSON object from a file, telling a missing or empty file from an unreadable one.

    Args:
        path: The file.

    Returns:
        The object; {} if missing or whitespace-only; None if unreadable or not a JSON object.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except OSError, UnicodeDecodeError:
        return None
    if not text.strip():
        return {}
    try:
        value = json.loads(text)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def _json_object(path: Path) -> dict[str, object]:
    """Read a JSON object from a file, or return {} if missing or not a JSON object.

    Args:
        path: The file.

    Returns:
        The object, or {} on any read or parse failure.
    """
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except OSError, ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def start_warnings(
    config: Config,
    *,
    environ: Mapping[str, str] | None = None,
    workspace: Path | None = None,
) -> list[str]:
    """Return all Claude-specific start-up warnings for a session.

    Args:
        config: Session configuration.
        environ: Environment mapping; None uses `os.environ`.
        workspace: Project directory; None skips project-local files.

    Returns:
        Combined list of sandbox, network, settings-source, settings-file, self-approval and
        `AGENTS.md` warnings.
    """
    return (
        sandbox_warnings(config)
        + sandbox_socket_warnings(config, environ)
        + network_warnings(config)
        + setting_source_warnings(config, workspace=workspace)
        + settings_file_sandbox_warnings(config, workspace=workspace)
        + self_approval_warnings(config)
        + agents_md_warnings(config, workspace)
    )
