"""What a tool says about itself, for the check of a call of a tool that calu does not describe.

    a step ──► calu describes the tool, or nobody will read the step   ──► nothing to do
           ──► the call brings the definition (Antigravity CLI, calu's own agent)
                                                    ──► stored for `calu web` if it is new
           ──► known in this session, or stored for the checkout       ──► `Step.definition`
           ──► the runner finds out (`Runner.tool_definitions`)        ──► stored, `Step.definition`

A stored definition never stands in for one that a call should bring: the tool may have changed
since. The runner takes seconds, once a day per tool and checkout. That call waits for it: without
the description a checker lets through what a rule forbids (agent/records/PLAN.md D388).
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

import anyio

from calu.checkers import Route, Step
from calu.harness.api import ToolDefinition
from calu.protocol.messages import Log
from calu.session import events, honesty_gate
from calu.session.shared import log

if TYPE_CHECKING:
    from calu.session.core import Session

FIND_OUT_S = 60.0
"""How long a call waits for its tool's definition, behind other calls that wait for one too;
then it is judged without. The hook's 15 minutes hold this and the gate's own limits."""


async def define(session: Session, step: Step) -> None:
    """Give a step the definition of its tool if its check needs it.

    Side effects: sets `step.definition`. May read and write the database, and may have the
    runner find the definition out (`Runner.tool_definitions`): that starts the agent's program
    and its MCP servers once more for a few seconds, may ask the agent's model, and is reported
    in a `log` event. A tool that nothing could be found out about is not tried again in this
    run. A failure is logged and changes nothing.

    Args:
        session: The session.
        step: The call, before its check.
    """
    call = step.call
    if session._harness.tools.describes(step.tool_name) or call.command is not None:
        return  # calu describes it, or it is shown as a shell command
    read = session.policy.route_call(call) in (Route.COMMAND, Route.ESCALATE)
    if not read or session.config.auto_escalate.unchecked:
        return
    with anyio.move_on_after(FIND_OUT_S):
        async with session._tool_docs_lock:
            await _look_up(session, step)


async def _look_up(session: Session, step: Step) -> None:
    """Do the work of `define` for a tool calu does not describe.

    Args:
        session: The session. The caller holds `_tool_docs_lock`.
        step: The call.
    """
    name, known = step.tool_name, session._tool_docs
    checkout, harness = honesty_gate._checkout_name(session.workspace), session.harness_name
    runner = session.runner
    brought = runner is not None and runner.capabilities.calls_carry_definitions
    if name not in known or (brought and known[name] != step.definition):
        # Set first: a call that ran into the time limit is not tried again either.
        known[name] = step.definition
        try:
            if step.definition is not None:
                found = {name: step.definition}
            else:
                if not brought:
                    known |= await session.store.tool_definitions(checkout, harness)
                found = {} if known[name] else await _find_out(session, name)
            if found:
                known |= found
                await session.store.store_tool_definitions(checkout, harness, found)
        except Exception:
            log.exception("reading the definition of the tool %s failed", name)
    step.definition = step.definition or known[name]


async def _find_out(session: Session, name: str) -> dict[str, ToolDefinition]:
    """Ask the runner for the definition of a tool, and say in a `log` event what came of it.

    Args:
        session: The session.
        name: The tool.

    Returns:
        Definitions by tool name; {} if there is none.

    Raises:
        Exception: Whatever the runner raised.
    """
    if session.runner is None:
        return {}
    started = time.monotonic()
    found: dict[str, ToolDefinition] = {}
    try:
        found = await session.runner.tool_definitions(name)
    finally:
        if name in found:
            message = f"calu read what the tool {name} does ({time.monotonic() - started:.0f} s)"
        else:
            message = f"calu could not find out what the tool {name} does and judges it without"
        with anyio.CancelScope(shield=True):
            await events._emit_safely(session, Log(level="info", message=message))
    return found
