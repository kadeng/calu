"""Where calu keeps its own secrets, state and program files on this machine.

At import time this module imports nothing from calu, so that both the configuration
(`calu.harness.adapters.claude.config`, which puts these directories on the read deny list of
Claude Code's sandbox) and the rules (`calu.checkers.rules`, whose built-in rule makes a tool
call on them wait for a human) can use it.

    $XDG_CONFIG_HOME/calu   credential store, env file with the checker API keys
    $XDG_STATE_HOME/calu    snapshot repositories (`calu.changes.default_root`)

The literal defaults `~/.config/calu` and `~/.local/state/calu` always count as well, whatever
the two variables say. `calu_program_dir` finds the installed program.
"""

import os
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

INSIDE_SESSION_ENV = "CALU_INSIDE_SESSION"
"""Environment variable that calu sets to "1" for the coding agent of a session, whichever
harness runs it, and with it for every command the agent starts. calu's own commands that
certify or remove trust (`calu honesty trust | untrust | prune`) do not run while it is set:
they are for a person at a terminal of their own."""


def calu_private_dirs(
    environ: Mapping[str, str] | None = None, home: Path | None = None
) -> list[Path]:
    """Return calu's own directories as absolute paths, each also with its links resolved.

    The value of an XDG variable is taken the way calu itself uses it
    (`calu.credentials.default_path`, `calu.changes.default_root`): a relative value is relative
    to calu's working directory, and `..` segments are removed. Where a directory is reached
    through a symbolic link, the link's target is listed too, so that the directory is
    recognised under both names.

    Args:
        environ: The environment to read `XDG_CONFIG_HOME` and `XDG_STATE_HOME` from; None
            uses `os.environ`.
        home: The home directory; None uses `Path.home()`.

    Returns:
        Absolute, normalised paths without duplicates: `<home>/.config/calu` and
        `<home>/.local/state/calu` first, then the directories the variables name, then the
        resolved form of each where it differs. None of them has to exist.

    Example:
        With `XDG_CONFIG_HOME=cfg` and the working directory `/work`, the list holds
        `/work/cfg/calu`.
    """
    env = os.environ if environ is None else environ
    home = Path.home() if home is None else home
    named = [home / ".config" / "calu", home / ".local" / "state" / "calu"]
    for variable in ("XDG_CONFIG_HOME", "XDG_STATE_HOME"):
        value = env.get(variable)
        if value:
            named.append(Path(value) / "calu")
    directories: list[Path] = []
    for directory in named:
        absolute = Path(os.path.abspath(directory))
        if absolute not in directories:
            directories.append(absolute)
    for directory in list(directories):
        try:
            resolved = directory.resolve()
        except OSError, RuntimeError:
            continue  # a link loop: the unresolved name is listed, nothing more can be said
        if resolved not in directories:
            directories.append(resolved)
    return directories


def calu_private_paths(environ: Mapping[str, str] | None = None) -> list[str]:
    """Return calu's own directories in the form Claude Code's sandbox settings expect.

    `calu.harness.adapters.claude.config.SandboxConfig.settings` adds these paths to the
    sandbox's read deny list whatever the configured `deny_read` holds: the protection of
    calu's own files is not a setting.

    Args:
        environ: The environment to read `XDG_CONFIG_HOME` and `XDG_STATE_HOME` from; None
            uses `os.environ`.

    Returns:
        `calu_private_dirs(environ)` as text, in the same order. A path below Claude Code's
        home directory is written with "~", every other one as an absolute path; no entry is
        relative, because Claude Code would resolve it against its own directory. Claude Code's
        home is calu's own, except after `calu.asuser.enter`. After that it is the user's
        (`RunAs.home`). Then the list starts with that user's `~/.config/calu` and
        `~/.local/state/calu`, and calu's own directories below root's home are written as
        absolute paths, because "~" would name the user's home to Claude Code.

    Example:
        With `XDG_CONFIG_HOME=/srv/cfg` and no `XDG_STATE_HOME`:
        `["~/.config/calu", "~/.local/state/calu", "/srv/cfg/calu"]`.
    """
    # Imported here, so that importing this module imports nothing from calu (see above).
    from calu import asuser

    home = Path.home()
    claude_home = asuser.home()
    directories = calu_private_dirs(environ, home)
    if claude_home != home:
        directories = [
            claude_home / ".config" / "calu",
            claude_home / ".local" / "state" / "calu",
            *directories,
        ]
    paths: list[str] = []
    for directory in directories:
        try:
            text = "~/" + directory.relative_to(claude_home).as_posix()
        except ValueError:
            text = directory.as_posix()
        if text not in paths:
            paths.append(text)
    return paths


def calu_program_dir() -> Path | None:
    """Return the directory that holds the program files of the running calu, if it is installed.

    That is calu's own Python environment, with the `calu` command, calu's package, its
    libraries and codalu. Not covered is the Python installation the environment was made from,
    which other programs share.

    Returns:
        The root of the virtual environment calu runs in, with links resolved (`uv tool install`
        and `install.sh` make one); calu's package directory if calu is installed without such an
        environment; None if calu runs from a source checkout, where its files are the project
        somebody works on.

    Example:
        `~/.local/share/uv/tools/calu` after `install.sh --without-root`, as an absolute path.
    """
    package = Path(__file__).resolve().parent
    if package.parent.name not in ("site-packages", "dist-packages"):
        return None
    environment = Path(sys.prefix).resolve()
    virtual = sys.prefix != sys.base_prefix
    return environment if virtual and is_inside(package, environment) else package


def is_inside(path: Path, directory: Path) -> bool:
    """Tell whether a path is a directory or lies below it, by their texts alone.

    A search of a project asks this for tens of thousands of files, and comparing with
    `Path.parents` took most of the 20 s such a search waited.

    Args:
        path: An absolute path without `..` segments.
        directory: The same for the directory.

    Returns:
        True if `path` is `directory` or below it. Links are not resolved.
    """
    text, base = str(path), str(directory)
    return text == base or text.startswith(base if base.endswith(os.sep) else base + os.sep)


def calu_private_dir_of(
    path: Path,
    environ: Mapping[str, str] | None = None,
    directories: Sequence[Path] | None = None,
) -> Path | None:
    """Return the directory of calu's own that `path` is, or lies in.

    Args:
        path: An absolute path; `..` segments are removed before the comparison, and the path
            is also compared with its links resolved.
        environ: The environment to read the XDG variables from; None uses `os.environ`.
        directories: `calu_private_dirs(environ)`, from a caller that asks about many paths;
            None computes them.

    Returns:
        The first of `calu_private_dirs(environ)` that equals `path` or is one of its parents,
        else None.

    Example:
        With `XDG_CONFIG_HOME=/srv/cfg`, `calu_private_dir_of(Path("/srv/cfg/calu/.env"))` is
        `Path("/srv/cfg/calu")`, and `calu_private_dir_of(Path("/srv/cfg/calumet"))` is None.
    """
    forms = [Path(os.path.abspath(path))]
    try:
        resolved = path.resolve()
    except OSError, RuntimeError:
        resolved = forms[0]
    if resolved not in forms:
        forms.append(resolved)
    for directory in calu_private_dirs(environ) if directories is None else directories:
        if any(is_inside(form, directory) for form in forms):
            return directory
    return None
