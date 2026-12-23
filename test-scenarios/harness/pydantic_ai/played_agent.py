"""The process of calu's own agent with a model that plays a script, for tests.

    python played_agent.py SCRIPT.json

calu starts it in place of `python -m calu.harness.adapters.pydantic_ai.process`. The script holds
the turns; each is a list of actions, played one after another:

    {"turns": [[ACTION, ...], ...]}

    {"text": "..."}                    a part of the turn's answer; "$RESULTS" gives the results
                                       of the turn's calls, with a line "#####" between two
    {"tool": "name", "input": {...}}   a call of one of the agent's own tools
    {"together": [ACTION, ...]}        several calls in one answer

A subagent plays the script in its task: the `task` of a `start_subagent` call is a list of
actions as JSON (`subagent` writes such a call).

A turn that the script does not have is answered with "done". Everything but the model is calu's:
the loop, the tools, the gate and the connection.
"""

from __future__ import annotations

import itertools
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic_ai.messages import (
    ModelMessage,
    ModelResponse,
    RetryPromptPart,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models.function import AgentInfo, FunctionModel

from calu.harness.pydantic_ai.loop import SUBAGENT_TASK


def subagent(description: str, *actions: dict[str, Any]) -> dict[str, Any]:
    """Write the call that starts a subagent which plays some actions.

    Args:
        description: What it does.
        *actions: Its script.

    Returns:
        The action.
    """
    given = {"description": description, "task": json.dumps(actions)}
    return {"tool": "start_subagent", "input": given}


@dataclass
class _Conversation:
    """How far the main agent or a subagent has played its part."""

    actions: list[dict[str, Any]] = field(default_factory=list)
    step: int = 0
    results: list[str] = field(default_factory=list)


def played(turns: list[list[dict[str, Any]]]) -> FunctionModel:
    """Make a model that plays turns, and prints a line each time, as a careless library might.

    Args:
        turns: The actions of each turn of the main agent.

    Returns:
        The model. It counts the turns by itself, so it serves one session.
    """
    waiting = list(turns)
    main = _Conversation()
    subagents: dict[str, _Conversation] = {}
    numbers = itertools.count(1)

    def conversation_of(messages: list[ModelMessage]) -> _Conversation:
        """Find whose request this is: a subagent's begins with its task."""
        first = next(p for p in messages[0].parts if isinstance(p, UserPromptPart))
        text = first.content if isinstance(first.content, str) else str(first.content[0])
        _, is_task, task = text.partition(SUBAGENT_TASK)
        if not is_task:
            return main
        return subagents.setdefault(task, _Conversation(json.loads(task)))

    def answer(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        """Play the script up to the next tool calls, or to the end of the turn."""
        del info
        print("the played model was asked", flush=True)
        talk = conversation_of(messages)
        returned = [
            part.model_response_str() if isinstance(part, ToolReturnPart) else str(part.content)
            for part in messages[-1].parts
            if isinstance(part, ToolReturnPart | RetryPromptPart)
        ]
        if returned:
            talk.results.extend(returned)
        elif talk is main:
            talk.actions = waiting.pop(0) if waiting else [{"text": "done"}]
            talk.step = 0
            talk.results.clear()
        parts: list[TextPart | ToolCallPart] = []
        while talk.step < len(talk.actions):
            action = talk.actions[talk.step]
            talk.step += 1
            calls = action.get("together", [action] if "tool" in action else [])
            for call in calls:
                call_id = f"call-{next(numbers)}"
                parts.append(ToolCallPart(call["tool"], call["input"], tool_call_id=call_id))
            if calls:
                break
            text = action["text"]
            parts.append(TextPart("\n#####\n".join(talk.results) if text == "$RESULTS" else text))
        return ModelResponse(parts=parts or [TextPart("")])

    return FunctionModel(answer)


if __name__ == "__main__":
    from calu.harness.adapters.pydantic_ai import process

    process.main(played(json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))["turns"]))
