"""`calu-claude`: starts Claude Code as another user with an environment built for it (D207).

calu may run as root while Claude Code runs as an unprivileged user (agent/records/PLAN.md D206).
The Agent SDK starts one executable and appends its own arguments; its own `user` option changes the
uid only and passes calu's whole environment on (`45923e43:agent/records/notes/spike-results.md`).
calu therefore names this
launcher as the executable:

    calu (root) ── Agent SDK ──► calu-claude --output-format stream-json ...
                                   │ reads the record in $CALU_LAUNCH
                                   │ setgroups, setgid, setuid; checks all three
                                   │ environment := kept variables + HOME, USER, LOGNAME
                                   └► execve(claude, the same arguments)

The launcher is a console script of calu's installation, next to `calu`; calu writes no file
for it. The record holds no secret. Started without root rights the launcher accepts only its
own uid and gid, so running it by hand gains nothing.

The process of calu's own agent (`calu.harness.adapters.pydantic_ai.process`) takes its user from
the same record with `become`, without the launcher and without an `execve`. `calu.asuser` uses
`RunAs` and `environment` for the other programs that run as the user.
"""

import ctypes
import fnmatch
import logging
import os
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import NoReturn

from pydantic import BaseModel, ConfigDict, ValidationError

log = logging.getLogger(__name__)

LAUNCH_ENV = "CALU_LAUNCH"
"""Environment variable that holds the launch record (`LaunchSpec`, JSON)."""

SCRIPT = "calu-claude"
"""Name of the launcher's console script (`pyproject.toml`, `[project.scripts]`)."""

BASE_KEEP = (
    "PATH",
    "LANG",
    "LC_*",
    "TZ",
    "TERM",
    "COLORTERM",
    "PWD",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "NO_PROXY",
    "http_proxy",
    "https_proxy",
    "no_proxy",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    "NODE_EXTRA_CA_CERTS",
)
"""Environment variables every program started as the user keeps, as shell patterns: path,
locale, terminal, proxies and certificates."""

DEFAULT_KEEP = (
    *BASE_KEEP,
    "ANTHROPIC_*",
    "CLAUDE_*",
    "CALU_INSIDE_SESSION",
    "TRACEPARENT",
    "TRACESTATE",
)
"""Environment variables Claude Code keeps: `BASE_KEEP`, Claude Code's own settings and login
variables, and what the Agent SDK and calu set for it. Everything else of calu's environment is
dropped, among it
database, AWS and `SUDO_*` variables and the checker keys except `ANTHROPIC_API_KEY`. The
patterns `ANTHROPIC_*` and `CLAUDE_*` keep every variable of those names. So
`ANTHROPIC_API_KEY`, the Anthropic checker key, reaches Claude Code when calu's environment has
it and calu does not hide it. calu hides a key that its env file or its database holds: it
passes the variable on empty, and `environment` leaves it out."""

REFUSED = 126
"""Exit status of a launcher that did not start Claude Code, and of the process of calu's own
agent when it refuses to serve."""


PR_SET_DUMPABLE = 4
"""`prctl` option that sets whether other processes of the same user may read this one."""


class LaunchError(Exception):
    """The coding agent cannot be started as asked; the message says why."""


@dataclass(frozen=True)
class RunAs:
    """The user the coding agent runs as, when that is not the user calu runs as (D206).

    `groups` are the supplementary groups, `home` the directory the agent keeps its state
    in, `user` the login name or None for a uid without one.
    """

    uid: int
    gid: int
    home: str
    groups: tuple[int, ...] = ()
    user: str | None = None

    def spec(self, claude: str) -> LaunchSpec:
        """Return the launch record for this user.

        Args:
            claude: The path of the real Claude Code executable; "" where the record starts
                no Claude Code (see `LaunchSpec`).

        Returns:
            The record, with the default set of kept environment variables.
        """
        return LaunchSpec(
            uid=self.uid,
            gid=self.gid,
            groups=self.groups,
            home=self.home,
            user=self.user,
            claude=claude,
        )


class LaunchSpec(BaseModel):
    """Who the coding agent runs as, and with which environment.

    `groups` are the supplementary groups; an empty tuple leaves the process with none.
    `user` is the login name where the uid has one (it becomes `USER` and `LOGNAME`), None for
    a uid without a name. `home` becomes `HOME`: Claude Code keeps its login and its
    conversations below it. `claude` is the path of the real Claude Code executable. `keep`
    holds shell patterns of the variable names to take over from the launcher's environment.

    The process of calu's own agent takes only the user from its record (`become`): `claude` is
    "" there, and `claude` and `keep` are not used.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    uid: int
    gid: int
    groups: tuple[int, ...] = ()
    home: str
    user: str | None = None
    claude: str
    keep: tuple[str, ...] = DEFAULT_KEEP

    def dump(self) -> str:
        """Return the record as the text `CALU_LAUNCH` carries.

        Returns:
            The JSON document `parse` reads.
        """
        return self.model_dump_json()

    @classmethod
    def parse(cls, text: str) -> LaunchSpec:
        """Read a record.

        Args:
            text: What `dump` returned.

        Returns:
            The record.

        Raises:
            LaunchError: If the text is empty or no valid record.
        """
        if not text:
            raise LaunchError(
                f"${LAUNCH_ENV} is not set: `{SCRIPT}` is started by calu, not by hand"
            )
        try:
            return cls.model_validate_json(text)
        except ValidationError as exc:
            raise LaunchError(f"${LAUNCH_ENV} holds no valid launch record: {exc}") from exc


def environment(spec: LaunchSpec, given: Mapping[str, str]) -> dict[str, str]:
    """Build the environment of Claude Code, or another program of the user, from an empty one.

        result = {name: value in `given` | name matches one of spec.keep, name != CALU_LAUNCH,
                                           value != ""}
                 + HOME = spec.home
                 + USER, LOGNAME = spec.user        (only if the uid has a name)

    A variable with an empty value is left out. calu hides a variable from Claude Code by
    emptying it, because the Agent SDK can replace a variable of calu's environment but not
    remove it; here the environment is built anew, so a hidden `ANTHROPIC_API_KEY` or
    `ANTHROPIC_BASE_URL` of root's env file is absent instead of present and empty.

    Args:
        spec: The launch record.
        given: The environment the launcher was started with.

    Returns:
        The environment for the process. `USER`, `LOGNAME` and
        `CLAUDE_CONFIG_DIR` of `given` never survive: they would name the user calu runs as,
        or that user's directory.
    """
    result = {
        name: value
        for name, value in given.items()
        if value
        and name != LAUNCH_ENV
        and any(fnmatch.fnmatchcase(name, pattern) for pattern in spec.keep)
    }
    result["HOME"] = spec.home
    # Claude Code's configuration directory is `<home>/.claude` for this user; a value from
    # calu's environment would name the directory of the user calu runs as.
    result.pop("CLAUDE_CONFIG_DIR", None)
    for name in ("USER", "LOGNAME"):
        result.pop(name, None)
        if spec.user is not None:
            result[name] = spec.user
    return result


def become(spec: LaunchSpec) -> None:
    """Change this process to the record's user: groups, then gid, then uid.

    The order matters: after the uid is given up, the process may change neither its groups
    nor its gid. Side effect: the change cannot be undone by this process. Started without
    root, it changes nothing (not even the groups) and only checks that the record names this
    process's own uid and gid.

    Args:
        spec: The launch record.

    Raises:
        LaunchError: If the process is not root and the record names another uid or gid than
            its own, or if the identity after the change is not exactly the record's.
    """
    if os.geteuid() != 0:
        if (spec.uid, spec.gid) != (os.getuid(), os.getgid()):
            raise LaunchError(
                f"only root can start Claude Code as uid {spec.uid}, gid {spec.gid}; this "
                f"process is uid {os.getuid()}, gid {os.getgid()}"
            )
        return
    try:
        os.setgroups(list(spec.groups))
        os.setresgid(spec.gid, spec.gid, spec.gid)
        os.setresuid(spec.uid, spec.uid, spec.uid)
    except OSError as exc:
        raise LaunchError(f"changing to uid {spec.uid}, gid {spec.gid} failed: {exc}") from exc
    now = (os.getresuid(), os.getresgid(), sorted(os.getgroups()))
    wanted = ((spec.uid,) * 3, (spec.gid,) * 3, sorted(set(spec.groups)))
    if now != wanted:
        raise LaunchError(f"the process identity is {now} after the change, not {wanted}")


def harden_process() -> bool:
    """Make this process unreadable for other processes of the same user (Linux).

    Clears the "dumpable" flag: `/proc/<pid>/mem`, `environ` and `fd` then belong to root, a
    process of the same user cannot attach with ptrace, and no core dump is written. The calu
    process holds the database connection string and the session key in memory; an unsandboxed
    process that Claude Code starts as the same user (a hook, an MCP server) cannot read them
    out of it this way. The process of calu's own agent, which runs as the user and holds its
    provider's key, uses it for the same reason. The flag is reset by `execve`, so the Claude
    Code process calu starts is not affected. root can still read the process.

    Returns:
        True if the flag was cleared, False if the call is not available or failed. Then a
        debug message is logged and the caller decides: `calu run` and `calu serve` go on, the
        process of calu's own agent refuses to serve.
    """
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        done = libc.prctl(PR_SET_DUMPABLE, 0, 0, 0, 0) == 0
    except (OSError, AttributeError) as exc:
        log.debug("prctl(PR_SET_DUMPABLE) is not available: %s", exc)
        return False
    if not done:
        log.debug("prctl(PR_SET_DUMPABLE, 0) failed: errno %d", ctypes.get_errno())
    return done


def launcher_path() -> Path:
    """Return the launcher's console script of this installation.

    Returns:
        `<directory of the running Python>/calu-claude`: where the installer puts console
        scripts, for a virtual environment and for `uv tool install` alike.

    Raises:
        LaunchError: If the script does not exist there (an installation without console
            scripts).
    """
    path = Path(sys.executable).parent / SCRIPT
    if not path.is_file():
        raise LaunchError(
            f"{path} does not exist: this installation of calu has no `{SCRIPT}` launcher, "
            "which starting Claude Code as another user needs"
        )
    return path


def claude_path(configured: str | None) -> str:
    """Return the Claude Code executable calu starts via the Claude harness installation.

    Args:
        configured: `CALU_CLAUDE_PATH` of this machine (`calu.config.claude_cli_path`), or
            None.

    Returns:
        Executable path for Claude Code.

    Raises:
        LaunchError: If no executable is found.
    """
    from calu.harness import registry as harness_registry

    installation = harness_registry.get("claude").installation
    if installation is None:
        raise LaunchError(
            "no Claude Code executable was found (set CALU_CLAUDE_PATH in calu's env file)"
        )
    return installation.executable(configured)


def main(argv: Sequence[str] | None = None, environ: Mapping[str, str] | None = None) -> NoReturn:
    """Become the record's user and replace this process with Claude Code.

    Side effects: changes the process's groups, gid and uid; on success the process image is
    replaced and this function does not return. On a refusal it prints the reason to stderr
    (several lines for an invalid record).

    Args:
        argv: The arguments for Claude Code; None uses the command line.
        environ: The launcher's environment; None uses the process's.

    Raises:
        SystemExit: With status `REFUSED` when there is no valid record, the user change is
            not possible, or Claude Code cannot be executed.
    """
    arguments = list(sys.argv[1:] if argv is None else argv)
    given = dict(os.environ if environ is None else environ)
    try:
        spec = LaunchSpec.parse(given.get(LAUNCH_ENV, ""))
        env = environment(spec, given)
        become(spec)
        os.execve(spec.claude, [spec.claude, *arguments], env)
    except LaunchError as exc:
        print(f"{SCRIPT}: {exc}", file=sys.stderr)
    except OSError as exc:
        print(f"{SCRIPT}: cannot execute Claude Code: {exc}", file=sys.stderr)
    raise SystemExit(REFUSED)
