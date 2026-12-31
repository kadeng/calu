"""Claude Code-specific runner helpers moved out of `calu.harness.api`."""

from collections.abc import Mapping
from typing import Any

from calu.harness.api.runner import Verdict


def hook_decision(verdict: Verdict, mode: str | None, require_auto_mode: bool) -> str | None:
    """Translate the gate's verdict into Claude Code's PreToolUse `permissionDecision`.

        PASS  + mode "auto"                 -> None    auto mode's classifier decides as well
        PASS  + another mode, require_auto  -> "ask"   a human decides in the classifier's place
        PASS  + another mode                -> "allow" the checkers decide alone (D21)
        ALLOW -> "allow"     DENY -> "deny"     ASK -> "ask"

    `mode` is the permission mode Claude Code is in when the answer goes out, not the one the
    hook input named when the check began: a switch that lands while a step is checked decides
    the answer (agent/records/PLAN.md D250). A mode that is not known counts as one without
    auto mode.

    Args:
        verdict: The gate's verdict.
        mode: Claude Code's permission mode for the calling agent at this moment; None if not
            known.
        require_auto_mode: `claude.require_auto_mode`.

    Returns:
        "allow", "deny" or "ask", or None for no decision.
    """
    if verdict is Verdict.PASS:
        if mode == "auto":
            return None
        return "ask" if require_auto_mode else "allow"
    return verdict.value


def runs_in_background(agent_input: Mapping[str, Any]) -> bool:
    """Tell whether Claude Code runs an Agent call's subagent in the background, by its input.

    In a session of the Agent SDK, Claude Code runs a subagent in the background unless the
    call sets `run_in_background` to false; a call without the field runs in the background
    (measured with CLI 2.1.319,
    45923e43:agent/records/notes/spike-results.md, 2026-11-25). The settings
    can still force the foreground (`CLAUDE_CODE_DISABLE_BACKGROUND_TASKS`), so a runner
    corrects this guess with what the call's tool result reports.

    Args:
        agent_input: The Agent call's input as the model wrote it (not validated).

    Returns:
        False when `run_in_background` is false, 0 or the text "false", "0" or "no"; True
        otherwise, also when the field is absent.
    """
    value = agent_input.get("run_in_background")
    if isinstance(value, str):
        return value.strip().lower() not in ("false", "0", "no")
    return value is None or bool(value)
