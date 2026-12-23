"""Which terminal git program `f4` starts, and how to install one that is missing.

The full-screen client has no git viewer of its own. `f4` hands the terminal to an existing
program in the session's project directory and takes it back when that program ends. This
module decides which program that is and what to tell a user who has none; it starts nothing
and imports nothing from Textual.

The program, by priority:

1. the environment variable `CALU_GIT_TOOL` (a command line, e.g. `lazygit` or `tig status`);
2. `git_tool` in `tui.toml`;
3. gitui, the default, if it is installed (on the search path or in `~/.local/bin`).

There is nothing after that: without a program `f4` opens nothing and offers to install
gitui. calu does not stand in with git commands of its own choosing (the owner, 2026-11-16:
a git program that shows whatever is there, and no decision by calu about what to show).

gitui (https://github.com/gitui-org/gitui) is the default, the owner's choice: the diff of the
working copy, staging, log and branches in a fast terminal program. Another program (lazygit,
tig, ...) is used only when it is configured. When gitui is not installed, `install_plan`
names a command that installs it on this machine. The client runs such a command only after
an explicit yes and only if it needs no rights of the administrator; a command with `sudo` is
only shown.
"""

import platform
import shlex
import shutil
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from calu import asuser

ENV = "CALU_GIT_TOOL"
"""The environment variable that names the program as a command line."""

KNOWN = ("gitui",)
"""The programs tried when none is configured, in this order."""

RECOMMENDED = "gitui"
"""The program the help text and the install hint name."""

RELEASES = "https://github.com/gitui-org/gitui/releases"
"""Where the release binaries of the recommended program are."""

Which = Callable[[str], str | None]
"""Finds a program on the search path: its full path, or None (`shutil.which`)."""


@dataclass(frozen=True)
class GitTool:
    """The program `f4` starts."""

    argv: tuple[str, ...]
    source: str
    """Why this one: "CALU_GIT_TOOL", "tui.toml", or "installed"."""

    @property
    def name(self) -> str:
        """The program's name.

        Returns:
            The file name of the first word of the command line.
        """
        return Path(self.argv[0]).name


@dataclass(frozen=True)
class Missing:
    """Why no program can be started."""

    reason: str
    offer_install: bool = False
    """True when nothing is configured and the default program is not installed: the client
    then offers to install it. False for a configuration that cannot be used as it is."""


@dataclass(frozen=True)
class InstallPlan:
    """How to install the recommended program on this machine."""

    command: str
    """The command line, as the user would type it."""
    manager: str
    """The package manager it uses, or "release" for gitui's release binary: `command` is then
    the command that downloads it (`release_command`) or, with `runnable` False, a sentence
    that names the download page."""
    runnable: bool
    """True if the client may run the command after an explicit yes: it needs no rights of
    the administrator. False: the command is shown for the user to run."""
    note: str = ""
    """One more sentence for the user ("" if none)."""


_PLANS: tuple[tuple[str, str, bool, str], ...] = (
    ("pacman", "sudo pacman -S gitui", False, ""),
    ("zypper", "sudo zypper install gitui", False, ""),
    ("cargo", "cargo install gitui --locked", True, "This compiles gitui, which takes minutes."),
)
"""Package manager, command, whether the client may run it, a note; the first installed one
is used when neither brew nor the release command applies. Debian, Ubuntu and Fedora carry no
gitui package, so they are not listed. `cargo install` writes into the user's own directory
and comes last."""


def configured(environ: Mapping[str, str], setting: str = "") -> tuple[str, str]:
    """Return the configured command line and where it comes from.

    Args:
        environ: The environment (`CALU_GIT_TOOL`).
        setting: `git_tool` of `tui.toml`, or "".

    Returns:
        `(command line, source)`; `("", "")` if neither names one.
    """
    if environ.get(ENV, "").strip():
        return environ[ENV].strip(), ENV
    if setting.strip():
        return setting.strip(), "tui.toml"
    return "", ""


def choose(
    environ: Mapping[str, str], setting: str = "", which: Which = shutil.which
) -> GitTool | Missing:
    """Decide which program `f4` starts.

    Args:
        environ: The environment (`CALU_GIT_TOOL`).
        setting: `git_tool` of `tui.toml`, or "".
        which: Finds a program on the search path.

    Returns:
        The program by the priority of the module docstring. `Missing` if a configured
        command line cannot be read or its program is not installed (the reason names the
        setting), or if nothing is configured and gitui is not installed (`offer_install`).
    """
    line, source = configured(environ, setting)
    if line:
        try:
            argv = tuple(shlex.split(line))
        except ValueError as error:
            return Missing(f"{source} is no command line: {error}")
        if not argv:
            return Missing(f"{source} is empty")
        if which(argv[0]) is None:
            return Missing(f"{source} names {argv[0]}, which is not installed")
        return GitTool(argv, source)
    for name in KNOWN:
        if which(name) is not None:
            return GitTool((name,), "installed")
        local = local_bin() / name
        if which(str(local)) is not None:
            # Installed by `install_plan`'s release command, with ~/.local/bin not on the PATH.
            return GitTool((str(local),), "installed")
    return Missing("no terminal git program is installed", offer_install=True)


def install_plan(which: Which = shutil.which) -> InstallPlan:
    """Say how to install the recommended program on this machine.

    Args:
        which: Finds a program on the search path; used to detect the package manager.

    Returns:
        `brew install gitui` where brew is installed. Otherwise, on Linux with curl and tar,
        the command that puts gitui's release binary into `~/.local/bin` (`release_command`).
        Otherwise the command of the first package manager found (pacman, zypper, then
        `cargo install`), or else the download page of the release binaries. Only a command
        without `sudo` is marked `runnable`.
    """
    if which("brew") is not None:
        return InstallPlan("brew install gitui", "brew", True)
    release = release_command(which)
    if release is not None:
        return InstallPlan(
            release,
            "release",
            True,
            f"This downloads gitui's release binary from GitHub into {local_bin()}; your "
            "package manager may have it as well.",
        )
    for manager, command, runnable, note in _PLANS:
        if which(manager) is not None:
            return InstallPlan(command, manager, runnable, note)
    return InstallPlan(
        f"download the binary for this machine from {RELEASES} and put it on the PATH",
        "release",
        False,
    )


def local_bin() -> Path:
    """Return where the release command puts gitui: `~/.local/bin` of the user.

    A directory of the user, so no `sudo` is needed. For a client that runs as root for a
    user (`calu attach --sudo`) it is that user's home, not root's. The client starts its
    programs as that user (`calu.asuser`), who could neither write nor run a file in root's
    home.

    Returns:
        The directory; it need not exist.
    """
    return asuser.home() / ".local" / "bin"


RELEASE_ARCH = {"x86_64": "x86_64", "amd64": "x86_64", "aarch64": "aarch64", "arm64": "aarch64"}
"""`platform.machine()` -> the architecture name in gitui's release file names."""


def release_command(which: Which = shutil.which) -> str | None:
    """Build the command that installs gitui's newest release binary for this user.

    The command downloads the Linux archive of gitui's newest release for this machine's
    architecture from GitHub and unpacks the one file `gitui` into `local_bin()`. It creates
    that directory, with any missing parent directories, and writes nothing outside it. It
    needs no rights of the administrator.

    Args:
        which: Finds a program on the search path.

    Returns:
        The command line (`sh -c '...'`), or None where it would not work: not Linux, an
        architecture for which gitui publishes no archive under that name, or no `sh`, `curl`
        or `tar` on the search path.
    """
    arch = RELEASE_ARCH.get(platform.machine().lower())
    if platform.system() != "Linux" or arch is None:
        return None
    if which("curl") is None or which("tar") is None or which("sh") is None:
        return None
    archive = f"{RELEASES}/latest/download/gitui-linux-{arch}.tar.gz"
    target = local_bin()
    script = (
        f'set -e; mkdir -p "{target}"; '
        f'curl -fsSL "{archive}" | tar -xz --no-same-owner -C "{target}" ./gitui'
    )
    return "sh -c " + shlex.quote(script)


def usable_directory(workspace: str) -> str | None:
    """Say why a program cannot be started in the session's project directory.

    Args:
        workspace: The project directory the session names.

    Returns:
        None if the directory exists on this machine, else the sentence to show.
    """
    if workspace and Path(workspace).is_dir():
        return None
    where = workspace or "the session's project directory"
    return (
        f"{where} is not on this machine: the git program needs a terminal on the session's machine"
    )
