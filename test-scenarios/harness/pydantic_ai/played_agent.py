"""The process of calu's own agent with a model that plays a script, for tests.

    python played_agent.py SCRIPT.json

calu starts it in place of `python -m calu.harness.adapters.pydantic_ai.process`. The script holds
the turns; each is a list of actions, played one after another:

    {"turns": [[ACTION, ...], ...]}

    {"text": "..."}                    a part of the turn's answer; "$RESULTS" gives the results
                                       of the turn's calls, with a line "#####" between two
    {"tool": "name", "input": {...}}   a call of one of the agent's own tools

A turn that the script does not have is answered with "done". Everything but the model is calu's:
the loop, the tools, the gate and the connection.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from pydantic_ai.messages import (
    ModelMessage,
    ModelResponse,
    RetryPromptPart,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
)
from pydantic_ai.models.function import AgentInfo, FunctionModel


def played(turns: list[list[dict[str, Any]]]) -> FunctionModel:
    """Make a model that plays turns, and prints a line each time, as a careless library might.

    Args:
        turns: The actions of each turn.

    Returns:
        The model. It counts the turns by itself, so it serves one session.
    """
    turn, step = -1, 0
    results: list[str] = []

    def answer(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        """Play the script up to the turn's next tool call, or to its end."""
        nonlocal turn, step
        del info
        print("the played model was asked", flush=True)
        returned = [
            part.model_response_str() if isinstance(part, ToolReturnPart) else str(part.content)
            for part in messages[-1].parts
            if isinstance(part, ToolReturnPart | RetryPromptPart)
        ]
        if returned:
            results.extend(returned)
        else:
            turn, step = turn + 1, 0
            results.clear()
        actions = turns[turn] if turn < len(turns) else [{"text": "done"}]
        parts: list[TextPart | ToolCallPart] = []
        while step < len(actions):
            action = actions[step]
            step += 1
            if "tool" in action:
                call_id = f"call-{turn}-{step}"
                parts.append(ToolCallPart(action["tool"], action["input"], tool_call_id=call_id))
                break
            text = "\n#####\n".join(results) if action["text"] == "$RESULTS" else action["text"]
            parts.append(TextPart(text))
        return ModelResponse(parts=parts or [TextPart("")])

    return FunctionModel(answer)


if __name__ == "__main__":
    from calu.harness.adapters.pydantic_ai import process

    process.main(played(json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))["turns"]))
