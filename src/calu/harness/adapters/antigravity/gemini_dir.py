"""Manage calu's per-OS-user `--gemini-dir` for Antigravity CLI (`agy acp`).

Design (`agent/records/notes/harness-abstraction-design.md` §10.3 & §13 Q6):
- One calu-owned directory per OS user, shared by all of that user's Antigravity sessions,
  so nothing is written into the workspace or into the user's own `~/.gemini/`.
- `<dir>/antigravity-cli/settings.json` sets `"toolPermission": "strict"` so `agy` always
  asks the ACP client before executing a tool (fail-closed second gate even if a hook fails
  or is disabled).
- `<dir>/antigravity-cli/antigravity-oauth-token-unified` symlinks to the user's login token
  file in `~/.gemini/antigravity-cli/` so authentication works without copying secrets and
  survives atomic renames on refresh.
- `<dir>/config/hooks.json` registers `PreToolUse`, `PostToolUse`, `PreInvocation`, and
  `Stop` handlers pointing to `calu-hook` under a random per-directory hook name stored in
  `<dir>/config/.hook-name`, so a workspace `.agents/hooks.json` cannot guess the name to
  disable our hook.
- `<dir>/config/skills/honest-code` symlinks to calu's bundled `code-honesty` skill directory.
"""

from __future__ import annotations

import json
import os
import secrets
import shlex
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from calu import asuser
from calu.plugins import HONESTY as HONESTY_PLUGIN
from calu.plugins import plugin_dir

TOKEN_FILENAME = "antigravity-oauth-token-unified"
"""Login token filename inside `antigravity-cli/` on bare-metal hosts."""

CONTAINER_TOKEN_FILENAME = "antigravity-oauth-token"
"""Login token filename inside `antigravity-cli/` when `agy` detects a container environment."""

PRE_TOOL_TIMEOUT_S = 86400
"""Hook timeout for `PreToolUse` (one day, so human escalations do not time out in `agy`)."""

DEFAULT_HOOK_TIMEOUT_S = 300
"""Hook timeout for `PostToolUse`, `PreInvocation`, and `Stop`."""


def user_home() -> Path:
    """Return the home directory of the OS user Antigravity runs as.

    Returns:
        `Path(RunAs.home)` while running under `calu.asuser.enter`, else `Path.home()`.
    """
    run_as = asuser.active()
    return Path.home() if run_as is None else Path(run_as.home)


def default_gemini_dir(environ: Mapping[str, str] | None = None) -> Path:
    """Return calu's default `--gemini-dir` for the active OS user.

    Args:
        environ: Environment mapping used to read `XDG_STATE_HOME`; defaults to `os.environ`.

    Returns:
        `/var/lib/calu/antigravity/<uid>` under `asuser`, else
        `$XDG_STATE_HOME/calu/antigravity` (default `~/.local/state/calu/antigravity`).
    """
    run_as = asuser.active()
    if run_as is not None:
        return Path("/var/lib/calu/antigravity") / str(run_as.uid)
    env = os.environ if environ is None else environ
    state = env.get("XDG_STATE_HOME")
    base = Path(state).expanduser() if state else Path.home() / ".local" / "state"
    return base / "calu" / "antigravity"


def user_token_path(home: Path | None = None) -> Path:
    """Return the path to the user's own `agy` login token file.

    Args:
        home: Override for the user's home directory; defaults to `user_home()`.

    Returns:
        `<home>/.gemini/antigravity-cli/antigravity-oauth-token-unified`.
    """
    base = user_home() if home is None else home
    return base / ".gemini" / "antigravity-cli" / TOKEN_FILENAME


def default_hook_command() -> str:
    """Build the shell command `hooks.json` runs for every lifecycle hook.

    Uses the current Python interpreter running `calu.harness.adapters.antigravity.hook` so
    it works identically in virtual environments, `uv tool` installs, and tests.

    Returns:
        Shell-quoted command line invoking the stdlib-only hook bridge.
    """
    return f"{shlex.quote(sys.executable)} -m calu.harness.adapters.antigravity.hook"


def _atomic_write_json(path: Path, data: dict[str, Any], mode: int = 0o600) -> None:
    """Write `data` as JSON to `path` via a temporary file and atomic rename.

    Args:
        path: Target file path (parent directory must exist).
        data: JSON-serialisable mapping.
        mode: File permission bits applied before rename.
    """
    tmp = path.parent / f".{path.name}.{secrets.token_hex(6)}.tmp"
    content = json.dumps(data, indent=2, sort_keys=True) + "\n"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
    except Exception:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    os.replace(tmp, path)


def _hook_name(config_dir: Path) -> str:
    """Return (or create and persist) the unpredictable hook name for `config_dir`.

    Args:
        config_dir: The `<gemini_dir>/config` directory.

    Returns:
        A string of the form `calu-gate-<16 hex chars>`.
    """
    marker = config_dir / ".hook-name"
    try:
        existing = marker.read_text(encoding="utf-8").strip()
        if existing.startswith("calu-gate-") and len(existing) >= 20:
            return existing
    except OSError:
        pass
    name = f"calu-gate-{secrets.token_hex(8)}"
    fd = os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(name + "\n")
    return name


def _link_one_token(dest: Path, source_token: Path) -> bool:
    """Ensure `dest` symlinks to `source_token` without regressing a newer refreshed token.

    Args:
        dest: Target symlink path inside calu's `--gemini-dir`.
        source_token: Existing user OAuth token path.

    Returns:
        True if a readable token exists at `dest`.
    """
    if dest.is_symlink():
        try:
            if os.readlink(dest) == str(source_token):
                return True
        except OSError:
            pass
        dest.unlink()
    elif dest.exists():
        try:
            if dest.stat().st_mtime > source_token.stat().st_mtime:
                return True
        except OSError:
            pass
        dest.unlink()
    os.symlink(source_token, dest)
    return True


def _sync_token_link(target_dir: Path, source_token: Path) -> bool:
    """Ensure both bare-metal and container token filenames symlink to the user's login token.

    On bare-metal Linux `agy` reads `antigravity-oauth-token-unified`; inside containers
    (`composite_token_storage.go`) it reads `antigravity-oauth-token`. Linking both when
    either exists lets calu's `--gemini-dir` work identically on hosts and dev containers.

    Args:
        target_dir: The `<gemini_dir>/antigravity-cli` directory.
        source_token: Primary token path (falls back to sibling container filename if absent).

    Returns:
        True if a readable token exists at the destination after syncing, else False.
    """
    resolved = source_token
    if not resolved.exists():
        alt = source_token.parent / CONTAINER_TOKEN_FILENAME
        if alt.exists():
            resolved = alt
        else:
            return (target_dir / TOKEN_FILENAME).exists() or (
                target_dir / CONTAINER_TOKEN_FILENAME
            ).exists()
    ok1 = _link_one_token(target_dir / TOKEN_FILENAME, resolved)
    ok2 = _link_one_token(target_dir / CONTAINER_TOKEN_FILENAME, resolved)
    return ok1 or ok2


def _sync_honesty_skill(config_dir: Path) -> None:
    """Symlink calu's bundled `honest-code` skill into `<config_dir>/skills/honest-code`.

    Args:
        config_dir: The `<gemini_dir>/config` directory.
    """
    try:
        skill_src = plugin_dir(HONESTY_PLUGIN) / "skills" / "honest-code"
    except FileNotFoundError:
        return
    if not skill_src.is_dir():
        return
    skills_dir = config_dir / "skills"
    skills_dir.mkdir(parents=True, exist_ok=True)
    dest = skills_dir / "honest-code"
    if dest.is_symlink():
        try:
            if os.readlink(dest) == str(skill_src):
                return
        except OSError:
            pass
        dest.unlink()
    elif dest.exists():
        return
    os.symlink(skill_src, dest)


def prepare_gemini_dir(
    gemini_dir: Path | None = None,
    *,
    hook_command: str | None = None,
    source_token: Path | None = None,
    extra_settings: Mapping[str, Any] | None = None,
) -> Path:
    """Create or refresh calu's `--gemini-dir` for `agy acp`.

    Writes `<dir>/antigravity-cli/settings.json` (`"toolPermission": "strict"`),
    `<dir>/config/hooks.json` with all four calu hook events under an unpredictable hook name,
    symlinks the user's login token (if present), and symlinks calu's `honest-code` skill.

    Args:
        gemini_dir: Target directory; defaults to `default_gemini_dir()`.
        hook_command: Shell command placed in `hooks.json`; defaults to
            `default_hook_command()`.
        source_token: Override path to the user's `agy` login token; defaults to
            `user_token_path()`.
        extra_settings: Optional extra keys merged into `settings.json` (cannot weaken
            `"toolPermission": "strict"`).

    Returns:
        Path to the prepared `--gemini-dir`.
    """
    root = default_gemini_dir() if gemini_dir is None else gemini_dir
    cli_dir = root / "antigravity-cli"
    config_dir = root / "config"
    root.mkdir(parents=True, exist_ok=True)
    os.chmod(root, 0o700)
    cli_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(cli_dir, 0o700)
    config_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(config_dir, 0o700)

    settings: dict[str, Any] = dict(extra_settings or {})
    settings["toolPermission"] = "strict"
    _atomic_write_json(cli_dir / "settings.json", settings, mode=0o600)

    cmd = default_hook_command() if hook_command is None else hook_command
    name = _hook_name(config_dir)
    hooks = {
        name: {
            "PreToolUse": [
                {
                    "matcher": "*",
                    "hooks": [{"type": "command", "command": cmd, "timeout": PRE_TOOL_TIMEOUT_S}],
                }
            ],
            "PostToolUse": [
                {
                    "matcher": "*",
                    "hooks": [
                        {"type": "command", "command": cmd, "timeout": DEFAULT_HOOK_TIMEOUT_S}
                    ],
                }
            ],
            "PreInvocation": [
                {"type": "command", "command": cmd, "timeout": DEFAULT_HOOK_TIMEOUT_S}
            ],
            "Stop": [{"type": "command", "command": cmd, "timeout": DEFAULT_HOOK_TIMEOUT_S}],
        }
    }
    _atomic_write_json(config_dir / "hooks.json", hooks, mode=0o600)

    token = user_token_path() if source_token is None else source_token
    _sync_token_link(cli_dir, token)
    _sync_honesty_skill(config_dir)
    return root
