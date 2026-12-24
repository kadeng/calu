"""The error about standing instructions that the agent would not get in full.

    start of a run ──► `Harness.unread_instructions` says "" ──► nothing happens
                                   │ a file is cut off, left out or unreadable
                                   ▼
             a `log` error, and a question in every client; no message reaches the agent
                     │                                    │
              "Run anyway"                         "Stop the session"
                     ▼                                    ▼
          the waiting messages are sent           the session stops

A session has to be able to run in spite of it, for example to shorten the file.
The functions take the session as their first argument.
"""

from typing import TYPE_CHECKING

import anyio

from calu.checkers import Step
from calu.harness.api.tools import Question, QuestionOption
from calu.protocol.messages import Log
from calu.session import arc_link, events, found_changes, lifecycle, requests
from calu.session.shared import log

if TYPE_CHECKING:
    from calu.session.core import Session


RUN_ANYWAY = "Run anyway"
"""The choice that lets the agent begin without the whole instructions."""

STOP = "Stop the session"
"""The choice that ends the session."""

PROBLEM = (
    "{agent} would not get all of this project's standing instructions. {problem} "
    "To repair it, shorten the file: keep the most important rules in it, move the rest into "
    "other files, and tell the agent in it to read them. Then start the session again."
)
"""The error, for a person. `problem` has the sentences of `Harness.unread_instructions`."""

HEADER = "Instructions incomplete"
"""The heading of the question."""


async def _check_instructions(session: Session) -> str:
    """Find out whether the agent gets all of the project's standing instructions.

    If it does not, no message reaches the agent until a person has decided
    (`RunState.instructions_open`).

    Side effects: reads the size of the instruction files in a worker thread. If something is
    missing, sets `instructions_open` and emits a `log` error. The caller opens the question
    (`_ask_about_instructions`) once the run has begun.

    Args:
        session: The session, whose run is about to begin.

    Returns:
        The error, or "" if the agent gets everything.
    """
    harness = session._harness
    problem = await anyio.to_thread.run_sync(
        harness.unread_instructions, session.workspace, session.config
    )
    if not problem:
        return ""
    session._run_state.instructions_open = True
    text = PROBLEM.format(agent=harness.product_name, problem=problem)
    await events._emit_safely(session, Log(level="error", message=text))
    return text


async def _ask_about_instructions(session: Session, text: str) -> None:
    """Ask a person whether the session runs although instructions are missing.

    An answer in other words than the two choices is no decision, so the question is asked
    again. A question that ends without an answer (its time is up, the session stops) stops
    the session.

    Side effects: opens an escalation. "Run anyway" clears `RunState.instructions_open` and
    sends the first message that waited, or else lets a note or a channel message start a turn.
    Everything else stops the session. Never raises.

    Args:
        session: The session.
        text: The error.
    """
    run = session._run_state
    question = Question(
        question=text,
        header=HEADER,
        options=(
            QuestionOption(RUN_ANYWAY, "The agent works without the missing part."),
            QuestionOption(STOP, "Repair the file first."),
        ),
    )
    tool, given = session._harness.tools.ask_person(question)
    step = Step(
        tool_name=tool,
        tool_input=given,
        harness=session.harness_name,
        cwd=str(session.workspace),
    )
    try:
        while True:
            asked = await session.desk.ask(step, text, "question")
            answer = asked.answer.answer.strip().lower()
            if asked.outcome != "answered" or answer in (RUN_ANYWAY.lower(), STOP.lower()):
                break
        if asked.outcome == "answered" and answer == RUN_ANYWAY.lower():
            run.instructions_open = False
            await requests._release_held(session)
            await found_changes._tell_late(session)
            await arc_link._arc_wake(session)
            return
    except Exception:
        log.exception("asking about the standing instructions failed")
    if session._run_state is run and not run.run_done.is_set():
        lifecycle._stop_soon(session)
