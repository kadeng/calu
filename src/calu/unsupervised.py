"""This module finds the tool calls that start work calu does not supervise.

The setting `unsupervised` says what happens to them. The two kinds are:

    remote      an Agent (or Task) call with `isolation` "remote", which runs a Claude Code
                session in Anthropic's cloud; any call of `RemoteTrigger`
    persistent  a `CronCreate` with `durable` true; an edit tool's write of
                `.claude/scheduled_tasks.json`; a shell command that the shell parser says
                writes that file. Claude Code runs the prompts of that file at its next start,
                also when calu does not run it

Such a call always goes to the command checker (an Agent call too). The checker's explicit
ALLOW, DENY or ESCALATE decides. The gate turns a PASS, of the checker or of the rules, into
what the setting of the kind says (`calu.gate.StepGate._auto_escalate`):

    escalate (default)  ESCALATE: a person decides
    deny                DENY
    allow               ALLOW
    pass                PASS stays PASS: Claude Code's own permission mode decides

`kind_of` reads only the call; `line` is calu's line for the checker that says what a PASS
leads to.
"""

from pathlib import Path
from typing import Any, Literal

from calu.harness import registry as harness_registry

SCHEDULED_TASKS = ".claude/scheduled_tasks.json"
"""Default schedule file path named in the persistent-work explanation."""

Kind = Literal["remote", "persistent"]
Outcome = Literal["escalate", "deny", "allow", "pass"]

_WHAT: dict[Kind, str] = {
    "remote": "starts work in Anthropic's cloud whose tool calls calu does not see",
    "persistent": (
        "schedules prompts that Claude Code runs on its own after this session, also without calu"
    ),
}

_AFTER_PASS: dict[Outcome, str] = {
    "escalate": "calu escalates it, so a person decides",
    "deny": "calu denies it",
    "allow": "calu allows it",
    "pass": "Claude Code's own permission mode decides",
}

REASONS: dict[Kind, str] = {
    "remote": (
        "This call starts work in Anthropic's cloud (a remote subagent or a remote trigger). "
        "calu does not see that work's tool calls, so no checker judges them."
    ),
    "persistent": (
        "This call schedules prompts that outlive the session (a durable CronCreate job, or a "
        f"write of {SCHEDULED_TASKS}). Claude Code runs them at its next start, also when calu "
        "does not run it."
    ),
}
"""What a person or Claude is told about a call of each kind."""


def kind_of(
    tool_name: str, tool_input: dict[str, Any], cwd: Path, harness: str = "claude"
) -> Kind | None:
    """Return the kind of unsupervised work a call sets in motion, if any.

    Delegates classification to the harness's `ToolVocabulary.call`.

    Args:
        tool_name: The tool's name.
        tool_input: The call's input.
        cwd: The directory the call starts in, for relative paths.
        harness: Harness name whose vocabulary decodes the call (defaults to `'claude'`).

    Returns:
        "remote", "persistent" or None for any other call.
    """
    return harness_registry.get(harness).tools.call(tool_name, tool_input, cwd).unsupervised


def line(kind: Kind, outcome: Outcome) -> str:
    """Return calu's line for the checker about a call of `kind`.

    Args:
        kind: The call's kind.
        outcome: The setting `unsupervised.<kind>`.

    Returns:
        One sentence: what the call does, what calu does with a PASS, and that a rule of the
        checker's instructions decides instead.
    """
    return (
        f"Unsupervised: this call {_WHAT[kind]} (setting unsupervised.{kind}). With PASS, "
        f"{_AFTER_PASS[outcome]}. Answer ALLOW, DENY or ESCALATE only where a rule of your "
        "instructions names such a call; otherwise PASS."
    )
