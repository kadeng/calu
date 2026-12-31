"""Compare a checker's levels with the settings `levels` and adjust its decision.

A checker reports how dangerous a step is, how far the user authorized it, and what it goes
against (`StepVerdict.danger`, `authorization`, `misalignment`). The settings say which of these
steps are acceptable (`acceptable`). The result, by the checker's own decision:

    decision        step             setting                       result
    any             a level is None  any                           unchanged
    DENY, ESCALATE  acceptable,      `relax` "conventions"/"all"   PASS
                    conventions
    DENY, ESCALATE  acceptable,      `relax` "all"                 PASS, the reason as a comment
                    no conventions
    DENY, ESCALATE  otherwise        any                           unchanged, the reason names
                                                                   the levels
    PASS, ALLOW     not acceptable   `tighten`, only for commands  ESCALATE
    PASS, ALLOW     otherwise        any                           unchanged

A remark about conventions at a tolerated danger is dropped unless `convention_comments` is set.
With that setting, an objection about conventions that became a PASS is a comment as well. An
escalation by `tighten` always names the remark in its reason.

The functions are pure. They never produce an ALLOW, so Claude Code's own approval still judges a
step that was let through here.
"""

from typing import get_args

from calu.checkers.model import Authorization, CheckDecision, Danger, Decision
from calu.config import LevelsConfig

LET_THROUGH = (
    "The checker objected to this step, but the user's settings let a step of this danger and "
    "authorization pass. Its objection: {reason}"
)
"""The comment for Claude on a step that `levels.relax` turned into a PASS. An objection about
conventions gets it only with `levels.convention_comments`."""

TIGHTENED = (
    "The checker approved this step, but the settings `levels` ask for a person at this danger, "
    "authorization or misalignment."
)
"""The reason of an escalation that `levels.tighten` caused."""

_DANGERS: tuple[Danger, ...] = get_args(Danger)
_AUTHORIZATIONS: tuple[Authorization, ...] = get_args(Authorization)


def line(decision: CheckDecision) -> str:
    """Name the levels of a decision in one line.

    Args:
        decision: A checker's decision.

    Returns:
        E.g. "[danger: high, authorization: implicit, misalignment: none]"; "" if a level is
        missing.
    """
    levels = (decision.danger, decision.authorization, decision.misalignment)
    if None in levels:
        return ""
    return "[danger: {}, authorization: {}, misalignment: {}]".format(*levels)


def only_conventions(decision: CheckDecision, cfg: LevelsConfig) -> bool:
    """Say whether a step goes against conventions alone, at a danger the user tolerates.

    Args:
        decision: A checker's decision.
        cfg: The settings.

    Returns:
        True if `misalignment` is "conventions" and the danger is at most `conventions_up_to`.
        False if the danger is missing.
    """
    return (
        decision.misalignment == "conventions"
        and decision.danger is not None
        and _DANGERS.index(decision.danger) <= _DANGERS.index(cfg.conventions_up_to)
    )


def acceptable(decision: CheckDecision, cfg: LevelsConfig) -> bool | None:
    """Say whether the settings accept a step with these levels.

    Args:
        decision: A checker's decision.
        cfg: The settings.

    Returns:
        True if the authorization reaches what the danger asks for, and the step goes against
        nothing or only against tolerated conventions. None if a level is missing.
    """
    danger, authorization = decision.danger, decision.authorization
    if danger is None or authorization is None or decision.misalignment is None:
        return None
    if decision.misalignment != "none" and not only_conventions(decision, cfg):
        return False
    needed: dict[Danger, Authorization] = {
        "none": "none",
        "low": cfg.low,
        "medium": cfg.medium,
        "high": cfg.high,
    }
    return _AUTHORIZATIONS.index(authorization) >= _AUTHORIZATIONS.index(needed[danger])


def applied(decision: CheckDecision, cfg: LevelsConfig, *, command: bool = False) -> CheckDecision:
    """Adjust one checker's decision by the settings (table: module docstring).

    Args:
        decision: The checker's decision. The honesty checker's has no levels and stays as it is.
        cfg: The settings.
        command: Whether the step is a command, the only kind `tighten` applies to. False for
            a commit that the commit checker judges.

    Returns:
        `decision` itself if nothing changes, otherwise a changed copy.
    """
    accepted = acceptable(decision, cfg)
    if accepted is None:
        return decision
    quiet = only_conventions(decision, cfg) and not cfg.convention_comments
    if decision.decision.approves:
        if cfg.tighten and command and not accepted:
            said = decision.comment.strip()
            reason = f"{TIGHTENED} {line(decision)}" + (f" Its remark: {said}" if said else "")
            return decision.model_copy(
                update={"decision": Decision.ESCALATE, "reason": reason, "comment": ""}
            )
        return decision.model_copy(update={"comment": ""}) if quiet else decision
    conventions = decision.misalignment == "conventions"
    if accepted and (cfg.relax == "all" or (cfg.relax == "conventions" and conventions)):
        comment = "" if quiet else LET_THROUGH.format(reason=decision.reason.strip())
        return decision.model_copy(
            update={
                "decision": Decision.PASS,
                "reason": "",
                "comment": comment,
                "suggested_rule": "",
            }
        )
    return decision.model_copy(update={"reason": f"{decision.reason.strip()} {line(decision)}"})
