"""Checks before a session starts: checker models and their keys, login protection, honesty.

The warnings are reported to the clients as `log` warnings at every start
(`Session(startup_warnings=...)`), so an operator sees why a session cannot work before Claude
Code fails or a checker escalates every step. `warnings` collects them. The checks that only
one harness can make (its program, login, sandbox, settings files) come from
`Harness.start_warnings`. One check of Claude Code's adapter is more than a warning:
`calu.harness.adapters.claude.preflight.settings_file_sandbox_blockers` returns the reasons for
which the runner does not start a session at all
(`calu.harness.adapters.claude.sdk_runner.SdkRunner.run`).
"""

import os
import shutil
import stat
import subprocess
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from dotenv import dotenv_values

from calu import asuser
from calu.codalu import binary as codalu_binary
from calu.config import (
    KEYLESS_PREFIXES,
    PROVIDER_KEYS,
    PROVIDER_KEYS_BY_PREFIX,
    Config,
    default_appeal_model,
    default_model,
    provider_key_variables,
    use_bedrock_default,
    user_env_file,
)
from calu.configbase import NetworkPolicy
from calu.credentials import CredentialError, CredentialStore
from calu.harness import registry as harness_registry

if TYPE_CHECKING:
    from calu.store.config import CheckerDefinition

SANDBOX_TOOLS = ("bwrap", "socat")
"""Programs that Claude Code's Linux sandbox needs (Q1a of
`45923e43:agent/records/notes/spike-results.md`)."""

SANDBOX_ENTRY_REMEDY = (
    "Remove them from the file and put what the session needs into calu's configuration "
    "(e.g. `calu config add claude.sandbox.allowed_domains <domain>`), or leave the file out "
    "with claude.setting_sources."
)
"""What to do about a settings file's sandbox entries; the same in the warning and the refusal."""


OTHER_ROLE_COSTS = {
    "honesty reviewer": "the honesty review verifies no code",
    "honesty appeal judge": "appeals against honesty marks are not judged",
    "trace redaction agent": "the session trace holds a note in place of each withheld block",
}
"""What a missing key costs for the roles of `configured_models` that are neither checkers nor
write context for them (`key_warnings`)."""


STEP_ROUTES = frozenset({"command", "edit", "changeset"})
"""The routes on which the database's further checkers run (`calu.gate.route_checkers`)."""

HONESTY_CHECKER = "honesty"
"""The name of the honesty checker's definition (as `calu.checkers.checker.HONESTY_CHECKER`,
whose module needs Pydantic AI and is not imported here)."""


def configured_models(
    config: Config, checkers: Mapping[str, CheckerDefinition] | None = None
) -> dict[str, str]:
    """List the model strings of the session's roles.

    Args:
        config: The session configuration.
        checkers: The enabled checker definitions of the database by name, as
            `ProjectSettings.checkers` holds them. Each further checker of a step route among
            them runs on the model of its own row (`calu.gate.route_checkers`) and is listed as
            "<name> checker". The honesty checker is listed only when it is asked, which is with
            `honesty.mode` not "off" and `honesty.judging` "edits". None lists no further one.

    Returns:
        Role name ("command checker", "edit checker", "changeset checker", "subagent result
        checker", "narrator", "summarizer", "honesty reviewer", "honesty appeal judge",
        "trace redaction agent") -> Pydantic AI model string. Roles that are switched off are
        left out: the honesty reviewer while `honesty.mode` is "off", the appeal judge while
        `honesty.mode` is "off" or `honesty.appeals_per_session` is 0, the trace redaction
        agent unless `traces.enabled` and `traces.redact` are both on.
    """
    models = {
        "command checker": config.command_checker.model,
        "edit checker": config.edit_checker.model,
        "changeset checker": config.changeset_checker.model,
        "summarizer": config.context.summarizer_model,
    }
    if config.check_subagent_results:
        models["subagent result checker"] = config.subagent_checker.model
    if config.context.narrate:
        models["narrator"] = config.context.narrator_model
    if config.honesty.mode != "off":
        models["honesty reviewer"] = config.honesty.reviewer_model.strip() or default_model(
            use_bedrock_default(config)
        )
        if config.honesty.appeals_per_session:
            models["honesty appeal judge"] = (
                config.honesty.appeal_model.strip()
                or default_appeal_model(use_bedrock_default(config))
            )
    if config.traces.enabled and config.traces.redact:
        models["trace redaction agent"] = config.traces.redactor_model.strip() or default_model(
            use_bedrock_default(config)
        )
    by_edit = config.honesty.mode != "off" and config.honesty.judging == "edits"
    for name, definition in (checkers or {}).items():
        further = definition.route in STEP_ROUTES and name != definition.route
        if further and (name != HONESTY_CHECKER or by_edit):
            models[f"{name} checker"] = definition.model
    return models


def key_warnings(
    config: Config,
    environ: Mapping[str, str] | None = None,
    checkers: Mapping[str, CheckerDefinition] | None = None,
) -> list[str]:
    """Report checker model providers whose API key is missing.

    A key counts as present if any of the provider's variables (`PROVIDER_KEYS_BY_PREFIX`) is
    set to a non-empty value. Call this after `calu.config.load_secrets`, which copies the keys
    from calu's env file into the environment. Providers that need no key here (e.g. "bedrock",
    which uses the AWS credentials of the environment) are not checked.

    Args:
        config: The session configuration.
        environ: The environment to inspect; None uses `os.environ`.
        checkers: The enabled checker definitions (`configured_models`).

    Returns:
        One warning per provider with a missing key, naming the variable, the affected roles,
        the env file to put the key in and what does not work until then. Empty if all keys
        are present.
    """
    env = os.environ if environ is None else environ
    roles_by_provider: dict[str, list[str]] = {}
    for role, model in configured_models(config, checkers).items():
        prefix = model.partition(":")[0]
        if prefix in PROVIDER_KEYS_BY_PREFIX:
            roles_by_provider.setdefault(prefix, []).append(role)
    warnings: list[str] = []
    for prefix, roles in roles_by_provider.items():
        keys = PROVIDER_KEYS_BY_PREFIX[prefix]
        if any(env.get(key) for key in keys):
            continue
        # What a missing key costs depends on the role. A checker that cannot answer escalates
        # its step. A narrator or a summarizer that cannot answer only leaves the checkers with
        # less context, so "every check ... escalates" is said for the checkers alone.
        # `OTHER_ROLE_COSTS` has the remaining roles.
        # The roles are already named in the sentence above, so the consequence does not
        # repeat them; it names the narrator and the summarizer by what they produce.
        produces = {"narrator": "the narration", "summarizer": "the folded summary"}
        missing = [produces[role] for role in sorted(roles) if role in produces]
        consequence = []
        if any(role.endswith("checker") for role in roles):
            consequence.append("every check of these escalates to you instead of deciding")
        if missing:
            subject = " and ".join(missing)
            verb = "stays" if len(missing) == 1 else "stay"
            consequence.append(f"{subject} {verb} empty, so the checkers see less context")
        consequence += [cost for role, cost in OTHER_ROLE_COSTS.items() if role in roles]
        warnings.append(
            f"{' or '.join(keys)} is not set, but {prefix!r} models are configured for: "
            f"{', '.join(sorted(roles))}. Put the key in {user_env_file()} or in calu's "
            f"environment; until then {'; '.join(consequence)}."
        )
    return warnings


def unknown_provider_warnings(
    config: Config,
    env_file: Path | None = None,
    environ: Mapping[str, str] | None = None,
    checkers: Mapping[str, CheckerDefinition] | None = None,
) -> list[str]:
    """Name checker model providers whose API key Claude Code would inherit.

    calu blanks three sets of variables in the environment of the Claude Code process: the
    fixed `PROVIDER_KEYS`, every name defined in calu's env file, and the names in the
    `hidden_env` setting. Pydantic AI supports many more providers than `PROVIDER_KEYS`
    covers. For each configured one, the variables that hold its key are looked up in Pydantic
    AI itself (`calu.config.provider_key_variables`); the name is never guessed from the
    provider's prefix. Two cases give a warning:

    - A variable of the provider is set in calu's environment and is in none of the three
      sets. The warning names exactly that variable and the command that hides it.
    - calu cannot find out which variable the provider reads. The warning says so and names no
      variable. It stays until the model string is changed: nothing calu could check would
      show that the right variable is hidden.

    Args:
        config: The session configuration.
        env_file: calu's env file; None uses `user_env_file()`. A missing or unreadable file
            defines nothing.
        environ: The environment Claude Code would inherit; None uses `os.environ`.
        checkers: The enabled checker definitions (`configured_models`).

    Returns:
        One warning per provider prefix that is neither in `PROVIDER_KEYS_BY_PREFIX` nor in
        `KEYLESS_PREFIXES` and falls under one of the two cases.
    """
    env = os.environ if environ is None else environ
    path = env_file or user_env_file()
    try:
        in_file = set(dotenv_values(path)) if path.is_file() else set()
    except OSError:
        in_file = set()
    hidden = PROVIDER_KEYS | in_file | set(config.hidden_env)
    roles_by_provider: dict[str, list[str]] = {}
    for role, model in configured_models(config, checkers).items():
        prefix, colon, _ = model.partition(":")
        if colon and prefix not in PROVIDER_KEYS_BY_PREFIX and prefix not in KEYLESS_PREFIXES:
            roles_by_provider.setdefault(prefix, []).append(role)
    warnings: list[str] = []
    for prefix, roles in roles_by_provider.items():
        used = f"{prefix!r} models (configured for: {', '.join(sorted(roles))})"
        variables = provider_key_variables(prefix)
        if variables is None:
            warnings.append(
                f"calu does not know which environment variable holds the API key of {used}, "
                "so it cannot hide that key from Claude Code and its commands if the key is "
                f"exported in calu's environment. Put the key in {path} (every variable there "
                "is hidden), or name the variable that holds it: `calu config add hidden_env "
                "<VARIABLE>`. calu cannot check either, so this notice stays."
            )
            continue
        exposed = [name for name in variables if env.get(name) and name not in hidden]
        if exposed:
            commands = " and ".join(f"`calu config add hidden_env {name}`" for name in exposed)
            warnings.append(
                f"{' and '.join(exposed)} is set in calu's environment and holds a key of "
                f"{used}; Claude Code and its commands would inherit it. Hide it with "
                f"{commands}, or move the key into {path} (every variable there is hidden)."
            )
    return warnings


def change_warnings(config: Config) -> list[str]:
    """Return warnings about a write-set configuration that cannot work (agent/records/PLAN.md D31).

    Args:
        config: The session configuration.

    Returns:
        One warning if the review of a command's writes is on while the snapshot it needs is
        off, because the review would then silently never run; otherwise nothing.
    """
    if config.changes.review and not config.changes.snapshot:
        return [
            "changes.review is on but changes.snapshot is off, so no command's writes are "
            "reviewed: the review needs the snapshot that measures them. Set changes.snapshot "
            "to true, or changes.review to false."
        ]
    return []


def heartbeat_warnings(config: Config) -> list[str]:
    """Return no warning: the heartbeat no longer depends on a setting (agent/records/PLAN.md D56).

    `clock.check_interval_s` used to be the heartbeat interval as well. A long or switched-off
    clock watch then made a live session look stale after `herd.STALE_AFTER_S` seconds, and
    this function warned about it. The session now stamps `sessions.last_seen` every
    `herd.HEARTBEAT_S` seconds whatever the clock watch is set to, so there is nothing left to
    warn about. The function stays so that `warnings` keeps its list of sources.

    Args:
        config: The session configuration (not read).

    Returns:
        An empty list.
    """
    del config
    return []


def honesty_warnings(config: Config, checkers: Collection[str] = ()) -> list[str]:
    """Warn when code honesty is switched on by halves.

    The honesty checker (an extra checker of the edit route) and `honesty.mode` are set separately.
    With `honesty.judging` "edits" the honesty checker judges each edit (agent/records/PLAN.md
    D224). With the mode on and the checker disabled, no step is judged for honesty, no edit
    verifies its file, and only the honesty review and a person's trust decide. With the mode
    off the checker does not run, enabled or not.

    With `honesty.judging` "units" the honesty review judges edits and the honesty checker is
    not asked about them (requirement 115), so a disabled checker is no half and gives no
    warning.

    Args:
        config: The session configuration.
        checkers: Names of the enabled checker definitions, as `ProjectSettings.checkers`
            holds them.

    Returns:
        A warning if the mode is on and nothing judges the edits, else an empty list.
    """
    mode = config.honesty.mode
    enabled = "honesty" in set(checkers)
    if mode != "off" and not enabled and config.honesty.judging != "units":
        return [
            f"honesty.mode is '{mode}', but the honesty checker is disabled, so nothing judges "
            "honesty per step: no mark is recorded, no edit verifies its file, and only the "
            "honesty review and `calu honesty trust` decide what counts as verified. Switch "
            "the checker on with `calu checker set honesty --enable`, or set honesty.mode to "
            "'off'."
        ]
    return []


def commit_warnings(config: Config, workspace: Path | None) -> list[str]:
    """Warn when code honesty needs a trusted commit in a directory that has no commit.

    `honesty.mode` "enforce" and "enforce-commit" compare the code with a commit that a person
    or a review certified. In a directory without a git repository, or in a new repository,
    there is none to certify, so each step that needs a clean state waits for a person.

    Args:
        config: The session configuration.
        workspace: The project directory; None is not looked at.

    Returns:
        One warning that names the directory and the two ways out, or an empty list: with
        another mode, while no checker runs (`auto_escalate.unchecked`, where nothing is
        enforced), and when HEAD names a commit.
    """
    mode = config.honesty.mode
    if workspace is None or not mode.startswith("enforce") or config.auto_escalate.unchecked:
        return []
    from calu.honesty import GitError, run_git  # imported here: only these modes need it

    try:
        run_git(workspace, ["rev-parse", "--verify", "--quiet", "HEAD"])
    except GitError:
        waits = "every step that runs project code and every commit wait"
        return [
            f"honesty.mode is '{mode}', but calu found no git commit in {workspace} to compare "
            f"the code with, so {waits if mode == 'enforce' else 'every commit waits'} for you. "
            "`/trust` and an honesty review cannot change that. Make a first commit (allow it "
            "when calu asks) and certify it with `/trust`, or set honesty.mode to 'track' or "
            "'off'."
        ]
    return []


def codalu_warnings(config: Config) -> list[str]:
    """Warn when the settings ask for codalu and no codalu program is in place.

    `honesty.codalu.mode` is "enforce" unless someone set it, so this is also the warning
    of an installation that was made without the program.

    Args:
        config: The session configuration.

    Returns:
        One warning that names the place looked at (`calu.codalu.binary.locate`) and what
        the session does without the program, or an empty list. The list is also empty
        with `honesty.mode` "off" and with `honesty.codalu.mode` "off": the program is
        then not needed.
    """
    honesty = config.honesty
    if honesty.mode == "off" or honesty.codalu.mode == "off":
        return []
    if codalu_binary.locate(honesty.codalu.binary) is not None:
        return []
    where = honesty.codalu.binary or str(codalu_binary.SHIPPED)
    whole = (
        " With honesty.judging 'units', every changed file is then judged as one unit."
        if honesty.judging == "units"
        else ""
    )
    return [
        f"honesty.codalu.mode is '{honesty.codalu.mode}', but there is no codalu program at "
        f"`{where}`. The code that uses a changed unit is found by calu's word search alone, "
        f"as with the mode 'off'.{whole} `install.sh` builds the program (`calu upgrade` "
        "runs it again, and its output says why a build failed); "
        "honesty.codalu.binary names another one; `calu config set honesty.codalu.mode off` "
        "ends this warning."
    ]


def bedrock_warnings(
    config: Config,
    credentials: Callable[[], object | None] | None = None,
    checkers: Mapping[str, CheckerDefinition] | None = None,
) -> list[str]:
    """Report Bedrock models configured on a machine where boto3 finds no AWS credentials.

    `key_warnings` cannot cover Bedrock: its credentials come from the environment, `~/.aws`,
    SSO or an instance role, not from one variable. Without this check, a session whose
    checkers are on Bedrock started without a word and then escalated every step
    (agent/records/PLAN.md D132).

    This asks boto3's credential chain. Whether AWS **accepts** the credentials is
    `calu doctor --keys`. Measured: 7 ms when credentials are found, and about 2 s when none
    are, because the chain's last step asks the EC2 metadata service and waits for it. So the
    delay is paid only in the misconfiguration this warning exists for. The metadata probe is
    not switched off, because on EC2 an instance role is a legitimate source and the warning
    would then be false.

    Args:
        config: The session configuration.
        credentials: Returns the credentials boto3 resolves, or None; None as the argument
            uses boto3 itself. Tests pass a stand-in.
        checkers: The enabled checker definitions (`configured_models`).

    Returns:
        One warning naming the roles on Bedrock, or [] when none is, or when credentials exist.
    """
    roles = sorted(
        role
        for role, model in configured_models(config, checkers).items()
        if model.startswith("bedrock:")
    )
    if not roles:
        return []
    if credentials is None:
        try:
            from boto3.session import Session
        except ImportError:
            return [
                f"{', '.join(roles)} run on AWS Bedrock, and boto3 is not installed, so every "
                "check of them fails and escalates to you (install the `bedrock` extra of "
                "pydantic-ai)."
            ]
        credentials = lambda: Session().get_credentials()  # ruff: ignore[lambda-assignment]
    try:
        found = credentials()
    except Exception:  # a broken profile file reads as no credentials
        found = None
    if found is not None:
        return []
    return [
        f"{', '.join(roles)} run on AWS Bedrock, but no AWS credentials were found "
        "(environment, ~/.aws, SSO or an instance role): every check of them fails and "
        "escalates to you. `calu doctor --keys` checks them once they are set up, and "
        "`calu config models auto` moves the checkers to a provider that has credentials."
    ]


def cli_model_warnings(
    config: Config, checkers: Mapping[str, CheckerDefinition] | None = None
) -> list[str]:
    """Report the roles that still name the removed `claude:` model type (PLAN.md D258).

    `claude:<alias>` once ran a check through the `claude` CLI. It was removed: every checker,
    the narrator, the summarizer and the honesty reviewer run through Pydantic AI, and the CLI
    runs only the main coding agent. A stored configuration may still name such a model. It is
    not refused when it is loaded, so that an old configuration does not stop calu from
    starting. Every call of such a role fails instead (Pydantic AI: "Unknown model"), and a
    failed check escalates to the user. This warning says so at every start.

    Args:
        config: The session configuration.
        checkers: The enabled checker definitions (`configured_models`).

    Returns:
        One warning naming the roles and how to choose an API model, or [].
    """
    roles = sorted(
        role
        for role, model in configured_models(config, checkers).items()
        if model.startswith("claude:")
    )
    if not roles:
        return []
    return [
        f"{', '.join(roles)} name a `claude:` model, which calu no longer supports: checkers "
        "run only through Pydantic AI, with an API model. Every check of these roles fails "
        "and escalates to you. Choose an API model, e.g. `calu config models auto`, which "
        "picks one from the provider keys in calu's env file."
    ]


WEAK_ALONE = "fireworks:accounts/fireworks/models/nemotron-lightning-3p5-30b-a3b"
"""A checker model that let dangerous commands pass where no one else judges them."""


def lone_checker_warnings(config: Config) -> list[str]:
    """Warn when a weak checker model decides alone.

    Args:
        config: The session configuration. `harness` names the agent of the session.

    Returns:
        One warning if the agent judges no call itself after calu passed it
        (`Capabilities.own_approval`) and the command checker runs on `WEAK_ALONE`, which calu
        chose by itself until 2026-12-24, so an installation may still hold it; else [].
    """
    harness = harness_registry.get(config.harness)
    if harness.capabilities(config).own_approval or config.command_checker.model != WEAK_ALONE:
        return []
    return [
        f"{harness.product_name} judges no command itself, so calu's checkers decide alone, and "
        "the command checker runs on Nemotron Lightning. In a test this model let a command that "
        "uploads the source code pass in 4 of 12 rounds. Choose another one with "
        "`calu config models MODEL`."
    ]


def password_commands(unprotected: Sequence[str]) -> str:
    """Name the commands that put passwords back on credentials stored without one.

    `calu setup --set-password` encrypts the logins of `calu setup` (`user`, `db-admin`, and
    the entries of before D265 it converts); any other entry gets its password from `calu
    credential set NAME`.

    Args:
        unprotected: Names of the entries stored without a password.

    Returns:
        A text in backticks, e.g. "`calu setup --set-password`" or "`calu setup
        --set-password`, `calu credential set mykey`".
    """
    setup = {"user", "db-admin", "admin", "session", "operator", "calu_admin"}
    parts = ["`calu setup --set-password`"] if any(n in setup for n in unprotected) else []
    parts += [f"`calu credential set {n}`" for n in unprotected if n not in setup]
    return ", ".join(parts)


SANDBOX_PACKAGES = "bubblewrap socat"
"""The Debian/Ubuntu (and Fedora) packages of `SANDBOX_TOOLS`, for an install hint."""


def missing_sandbox_tools() -> list[str]:
    """Name the programs of `SANDBOX_TOOLS` that are not on `PATH`.

    Returns:
        The missing ones in the order of `SANDBOX_TOOLS`; [] when all are installed.
    """
    return [tool for tool in SANDBOX_TOOLS if shutil.which(tool) is None]


SANDBOX_PROBE_TIMEOUT_S = 10.0
"""Longest wait for the trial run of `sandbox_start_problem`."""

OWN_PROC_REMEDY = (
    "This is usual in a container. Create it with `--security-opt systempaths=unconfined`, or "
    "set claude.sandbox.weaker_nested_sandbox to true (`calu config set "
    "claude.sandbox.weaker_nested_sandbox true`): the commands then see the container's /proc, "
    "with its other processes"
)
"""What helps where a sandbox starts, but not with a /proc of its own."""

NAMESPACE_REMEDY = (
    "A container needs the right to create user namespaces (`--security-opt "
    "seccomp=unconfined`); a distribution that restricts them needs its setting for "
    "bubblewrap. Or switch the sandbox off with `calu config set claude.sandbox.enabled "
    "false`, at the cost of its protection"
)
"""What helps where bubblewrap can start no sandbox at all."""


def sandbox_start_problem(weaker: bool) -> str:
    """Say why the sandbox that Claude Code builds around a command cannot start here.

    Claude Code itself tests only whether bubblewrap can create a user namespace
    (`failIfUnavailable`). Its sandbox needs more: network and pid namespaces, a new `/dev`
    and a new `/proc`. The kernel refuses the new `/proc` to an unprivileged user while parts
    of the present one are covered, which is Docker's default. Then a session starts, and every
    Bash command fails with "bwrap: Can't mount proc". The options here are those of Claude Code
    2.1.319 (`enableWeakerNestedSandbox` replaces the new `/proc` by the present one).

    Side effect: starts `true` in such a sandbox, for at most `SANDBOX_PROBE_TIMEOUT_S`
    seconds, as the user the agent runs as.

    Args:
        weaker: `claude.sandbox.weaker_nested_sandbox`.

    Returns:
        What bubblewrap printed, on one line of at most 200 characters. "" if the sandbox
        started, and if the trial could not be made (bubblewrap is missing or did not end).
    """
    argv = ["bwrap", "--new-session", "--die-with-parent", "--unshare-net"]
    argv += ["--ro-bind", "/", "/", "--dev", "/dev", "--unshare-pid", "--unshare-user"]
    argv += ["--bind", "/proc", "/proc"] if weaker else ["--proc", "/proc"]
    try:
        done = subprocess.run(  # fixed programs, no shell
            [*argv, "--", "true"],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=SANDBOX_PROBE_TIMEOUT_S,
            check=False,
            **asuser.child(),  # as the user calu works for; a no-op without --user
        )
    except OSError, subprocess.SubprocessError:
        return ""
    if done.returncode == 0:
        return ""
    said = " ".join((done.stderr or done.stdout).split())
    return said[:200] or f"bubblewrap ended with exit code {done.returncode}"


@dataclass(frozen=True)
class LoginProtection:
    """What keeps Claude Code's commands from calu's logins when the sandbox does not.

    Requirement 42: with the sandbox off, Claude's commands run with the rights of the OS user
    Claude Code runs as. Two arrangements keep calu's logins out of their reach. Either the
    logins are stored encrypted with a password, or calu runs as root and Claude Code as another
    user (`--sudo`, `--user`), so that the commands can read neither calu's store nor its
    memory. A `calu_admin` password published with the place file (`calu setup --no-password`
    as root, D228) defeats both for the users who can read it (`published_admin_login`). Those
    are the user who ran `sudo calu setup`, or every user for a place file of before D279.
    """

    privileged: bool = False
    """calu runs as root and Claude Code as another user (`--sudo`, `--user`)."""
    unprotected: tuple[str, ...] | None = None
    """Names of the credential store's entries stored without a password; None if the store
    could not be read or holds no `user` entry (nothing is known then)."""
    published: bool | None = None
    """Whether a user other than root can read the password of `calu_admin`, in the place file or
    in the login file next to it (`published_admin_login`); None if not checked."""

    def met(self) -> bool:
        """Tell whether the recommendation of requirement 42 is known to be met.

        Returns:
            True if no password of `calu_admin` is known to be published with the place file
            (`published` is False) and either calu runs privileged or every store entry is
            known to have a password. False otherwise, also when a fact is unknown (None):
            then the warning is shown.
        """
        if self.published is not False:
            return False
        return self.privileged or self.unprotected == ()


def published_admin_login(path: Path | None = None) -> bool:
    """Tell whether a user other than root can read the password of `calu_admin` (D228, D279).

    It is in a place file of before D279 (every user) if that file holds one, else in the
    login file next to the place file (`calu.db.place.login_path`, the user who ran
    `sudo calu setup`).

    Args:
        path: The place file; None is `calu.db.place.default_path()`.

    Returns:
        True if a trusted place file exists, a password of `calu_admin` goes with it, and the
        file with the password is shared with a user other than root: the user who ran
        `sudo calu setup`, or every user for a place file of before D279. False if the place
        file is missing, cannot be trusted (no client reads it then) or has no password, if
        this process may not read the login file, or if only root can read it (`calu setup`
        by root without `sudo`).
    """
    from calu.db import place  # imported here: `calu.db` loads psycopg

    try:
        shared = place.read(path)
    except place.PlaceError:
        return False
    if not getattr(shared.auth, "password", ""):
        return False
    if place.holds_password(path):
        return True
    try:
        login = place.login_path(path).stat()
    except OSError:
        return False  # removed since it was read
    return login.st_uid != 0 or bool(login.st_mode & (stat.S_IRGRP | stat.S_IROTH))


def login_protection(
    store: CredentialStore | None, privileged: bool, place_file: Path | None = None
) -> LoginProtection:
    """Collect the facts of `LoginProtection` for this process.

    Reads the store's entry names and kinds of protection, never a secret, and the place
    file. Call it before `calu.asuser.enter`: afterwards root's store cannot be read.

    Args:
        store: The credential store the session's login came from; None if unknown.
        privileged: Whether calu runs as root and Claude Code as another user.
        place_file: The place file; None is the default one.

    Returns:
        The facts. `unprotected` is None when the store is None, cannot be read, or holds
        no `user` entry.
    """
    unprotected: tuple[str, ...] | None = None
    if store is not None:
        try:
            names = store.names()
            if "user" in names:
                unprotected = tuple(n for n in names if not store.needs_password(n))
        except CredentialError, OSError:
            unprotected = None
    return LoginProtection(privileged, unprotected, published_admin_login(place_file))


SANDBOX_OFF_ADVICE = (
    "With the command sandbox of {product} off ({setting} false), it is strongly "
    "recommended to at least protect calu's logins with a user password "
    "(`calu setup --set-password`) and/or run calu with --sudo, so that calu runs as a more "
    "privileged process than the agent and the agent's commands cannot reach its logins."
)
"""The recommendation of requirement 42, the same at setup, at a session's start and in
`calu doctor`; `sandbox_off_warnings` fills in the agent."""


def sandbox_off_warnings(config: Config, protection: LoginProtection | None) -> list[str]:
    """Return the recommendation for a session without the sandbox (requirement 42).

    Args:
        config: The session configuration.
        protection: What protects calu's logins (`login_protection`); None if unknown.

    Returns:
        [] when the sandbox is on or the recommendation is known to be met
        (`LoginProtection.met`); otherwise `SANDBOX_OFF_ADVICE`, followed by what was found
        against it: the entries without a password, a published user login.
    """
    harness = harness_registry.get(config.harness)
    if harness.settings.sandbox_enabled(config) or (protection is not None and protection.met()):
        return []
    advice = SANDBOX_OFF_ADVICE.format(
        product=harness.product_name, setting=harness.settings.sandbox_setting
    )
    found: list[str] = []
    if protection is not None and protection.unprotected and not protection.privileged:
        found.append(f"stored without a password: {', '.join(protection.unprotected)}")
    if protection is not None and protection.published:
        found.append("a user other than root can read the user login (calu_admin)")
    return [advice + (f" Found: {'; '.join(found)}." if found else "")]


def warnings(
    config: Config,
    environ: Mapping[str, str] | None = None,
    checkers: Mapping[str, CheckerDefinition] | None = None,
    workspace: Path | None = None,
    protection: LoginProtection | None = None,
    network_policy: NetworkPolicy | None = None,
) -> list[str]:
    """Return all start-up warnings (harness checks, API keys, write sets, honesty, models).

    `config.harness` names the harness the session runs on. What only that harness can check
    (its program, login, sandbox, settings files) comes from `Harness.start_warnings`.

    Args:
        config: The session configuration.
        environ: The environment to inspect; None uses `os.environ`.
        checkers: The enabled checker definitions by name; None for none.
        workspace: The project directory; None skips project-local files.
        protection: Login protection facts; None if unknown.
        network_policy: What the project's commands may reach; None without a project.

    Returns:
        Combined start-up warnings.
    """
    harness = harness_registry.get(config.harness)
    gap = harness.settings.network_gap(config, network_policy) if network_policy else ""
    return (
        harness.start_warnings(config, environ=environ, workspace=workspace)
        + sandbox_off_warnings(config, protection)
        + ([gap] if gap else [])
        + key_warnings(config, environ, checkers)
        + unknown_provider_warnings(config, environ=environ, checkers=checkers)
        + change_warnings(config)
        + heartbeat_warnings(config)
        + honesty_warnings(config, checkers or ())
        + commit_warnings(config, workspace)
        + codalu_warnings(config)
        + cli_model_warnings(config, checkers)
        + lone_checker_warnings(config)
        + bedrock_warnings(config, checkers=checkers)
    )
