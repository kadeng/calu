"""`fakecalu`: the real `calu` command with a scripted runner in place of Claude Code.

For the root box (`uitest/README.md`, "The root box"). It calls `calu.cli.main` with the
arguments it was given, after replacing two names in `calu.cli`:

    calu.cli.serve_sessions ──► calu.serve.serve   with the scripted runner and fake checkers
    calu.cli.run_session    ──► calu.run.run_session with the same

Everything else is calu's own code path: the options (`--user`, `--from-sudo`, `--secure`,
`--insecure`), the credential store, the calu user password, `calu.asuser.resolve`, `prepare`
and `enter`, the sockets and the log file. So `fakecalu serve --user ada` as root runs sessions
whose files in the project are written with ada's file identity. No `claude`, API key or
network is needed. The scripted conversations are those of `uitest/fake_server.py`
(`scenario: <name>` as the first message; one without "scenario:" plays `tour`).

With `FAKECALU_SCRIPT=<file>` every session plays that script instead (JSON as
`calu.harness.adapters.fake.runner.FakeScript.load` reads it), for a test that needs its own
steps, such as a command whose `"writes"` create files in the project.

With `FAKECALU_AGENTS=real` only the checker models are fake, and each session runs on the
agent that the settings or `--harness` name. If `FAKECALU_PLAYED=<file>` is set too, the
process of calu's own agent plays that script
(`test-scenarios/harness/pydantic_ai/played_agent.py`; only from the checkout). That works
only in a session that runs for another user (`--user`). Without one, calu's own agent has no
process of its own: it ignores the script and calls the configured model.

`--sudo` is not passed on to a fake: calu's `--sudo` runs the `calu` of its installation
again. The same command line is `sudo fakecalu serve --user "$USER" --from-sudo`, which is what
`calu serve --sudo` builds (`calu.asuser.sudo_command`).

`rootbox-install` writes the `fakecalu` command into `/usr/local/bin`, with the interpreter of
root's calu installation.
"""

from __future__ import annotations

import functools
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import fake_server  # uitest/fake_server.py: the scenarios and their runner

import calu.cli
from calu.harness.adapters.fake.harness import FakeHarness
from calu.harness.adapters.fake.runner import FakeRunner, FakeScript
from calu.harness.adapters.pydantic_ai import harness, process
from calu.harness.api import SessionSpec
from calu.run import run_session
from calu.serve import serve
from calu.testing import fake_models

SCRIPT_ENV = "FAKECALU_SCRIPT"
"""Environment variable that names a script file every session plays."""


AGENTS_ENV = "FAKECALU_AGENTS"
"""Environment variable that keeps the real agents when it is "real"."""


PLAYED_ENV = "FAKECALU_PLAYED"
"""Environment variable that names the script of calu's own agent.

It has an effect only in a session that runs for another user (`--user`)."""

PLAYED_AGENT = (
    Path(__file__).resolve().parents[2] / "test-scenarios/harness/pydantic_ai/played_agent.py"
)
"""The process of calu's own agent with a played model."""


def make_runner(spec: SessionSpec) -> FakeRunner:
    """Create the scripted runner of one session for `FakeHarness`.

    Args:
        spec: Session launch parameters.

    Returns:
        A runner for the script file `SCRIPT_ENV` names, else the scenario runner of
        `uitest/fake_server.py`.
    """
    chosen = os.environ.get(SCRIPT_ENV)
    if chosen:
        return FakeRunner(FakeScript.load(Path(chosen)), spec.workspace)
    return fake_server.make_runner(spec)


def main() -> int:
    """Run `calu` with the scripted runner and the fake checker models.

    Side effect: replaces `calu.cli.serve_sessions` and `calu.cli.run_session` for this
    process, and with `PLAYED_ENV` the command of calu's own agent.

    Returns:
        The exit code of `calu.cli.main`.
    """
    scripted = None if os.environ.get(AGENTS_ENV) == "real" else FakeHarness(make_runner)
    if script := os.environ.get(PLAYED_ENV):
        command = (sys.executable, "-I", str(PLAYED_AGENT), script)
        harness.AgentProcess = functools.partial(process.AgentProcess, command=command)  # type: ignore[misc]
    fakes = {"harness": scripted, "checker_models": fake_models()}
    calu.cli.serve_sessions = functools.partial(serve, **fakes)
    calu.cli.run_session = functools.partial(run_session, **fakes)
    return calu.cli.main()


if __name__ == "__main__":
    sys.exit(main())
