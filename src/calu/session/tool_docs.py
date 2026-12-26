"""What a tool says about itself, for the check of a call of a tool that calu does not describe.

    a step ──► calu describes the tool, or nobody will read the step   ──► nothing to do
           ──► known in this session, or stored for the checkout       ──► `Step.definition`
           ──► the runner finds out (`Runner.tool_definitions`)        ──► stored, `Step.definition`

The runner takes seconds, once a day per tool and checkout. That call waits for it: without the
description a checker lets through what a rule forbids (agent/records/PLAN.md D388).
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

FIND_OUT_S = 100.0
"""How long a call waits for its tool's definition; then it is judged without."""


async def define(session: Session, step: Step) -> None:
    """Give a step the definition of its tool if a checker or a person will need it.

    Side effects: sets `step.definition`. May read and write the database, start the agent's
    program for a few seconds, and report that in a `log` event. A tool that nothing could be
    found out about is not tried again in this session. A failure is logged and changes nothing.

    Args:
        session: The session.
        step: The call, before its check.
    """
    name = step.tool_name
    if step.definition is not None or session._harness.tools.describes(name):
        return
    call = step.call
    if call.command is not None:  # shown as a shell command, which needs no description
        return
    if session.policy.route_call(call) not in (Route.COMMAND, Route.ESCALATE):
        return
    async with session._tool_docs_lock:
        known = session._tool_docs
        try:
            if name not in known:
                checkout = honesty_gate._checkout_name(session.workspace)
                harness = session.harness_name
                known |= await session.store.tool_definitions(checkout, harness)
                if name not in known and (found := await _find_out(session, name)):
                    known |= found
                    await session.store.store_tool_definitions(checkout, harness, found)
        except Exception:
            log.exception("reading the definition of the tool %s failed", name)
        step.definition = known.setdefault(name, None)


async def _find_out(session: Session, name: str) -> dict[str, ToolDefinition]:
    """Ask the runner for the definition of a tool, and say in a `log` event what came of it.

    Args:
        session: The session.
        name: The tool.

    Returns:
        Definitions by tool name; {} if there is none within `FIND_OUT_S`.

    Raises:
        Exception: Whatever the runner raised.
    """
    if session.runner is None:
        return {}
    started = time.monotonic()
    found: dict[str, ToolDefinition] = {}
    with anyio.move_on_after(FIND_OUT_S):
        found = await session.runner.tool_definitions(name)
    if name in found:
        message = f"calu read what the tool {name} does ({time.monotonic() - started:.0f} s)"
    else:
        message = f"calu could not find out what the tool {name} does; its calls are judged without"
    await events._emit_safely(session, Log(level="info", message=message))
    return found
