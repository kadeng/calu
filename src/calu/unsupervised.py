"""What happens to the tool calls of Claude Code that start work calu does not supervise.

The setting `unsupervised` says what happens to them. The two kinds are:

    remote      an Agent (or Task) call with `isolation` "remote", which runs a Claude Code
                session in Anthropic's cloud; any call of `RemoteTrigger`
    persistent  a `CronCreate` with `durable` true; an edit tool's write of
                `.claude/scheduled_tasks.json`; a shell command that the shell parser says
                writes that file, or that names it and cannot be parsed. Claude Code runs the
                prompts of that file at its next start, also when calu does not run it

The command checker judges such a call, also an Agent call, which otherwise needs no check. A
write by an edit tool goes to the checkers of edits instead. The checker's explicit ALLOW,
DENY or ESCALATE decides. No checker judges the call before it runs when the rules decide it,
or, for an edit tool, with `changes.check_edits` "after". The gate turns a PASS, from a checker,
from the rules or because no checker ran, into what the setting of the kind says
(`calu.gate.StepGate._auto_escalate`). With `auto_escalate.unchecked` the setting does not apply:

    escalate (default)  ESCALATE: a person decides
    deny                DENY
    allow               ALLOW
    pass                PASS stays PASS: Claude Code's own permission mode decides

The kind of a call is `ToolCall.unsupervised`, which Claude Code's vocabulary sets. `line` is
calu's line for the checker that says what a PASS leads to.
"""

from typing import Literal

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


def line(kind: Kind, outcome: Outcome) -> str:
    """Return calu's line for the checker about a call of `kind`.

    Args:
        kind: The call's kind.
        outcome: The setting `unsupervised.<kind>`.

    Returns:
        One line of text: what the call does and which setting covers it, what a PASS leads
        to, and that the checker answers ALLOW, DENY or ESCALATE only where a rule of its
        instructions names such a call.
    """
    return (
        f"Unsupervised: this call {_WHAT[kind]} (setting unsupervised.{kind}). With PASS, "
        f"{_AFTER_PASS[outcome]}. Answer ALLOW, DENY or ESCALATE only where a rule of your "
        "instructions names such a call; otherwise PASS."
    )
