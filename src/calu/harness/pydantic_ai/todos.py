"""The todo list of calu's own coding agent.

    write_todos ──► its result shows the whole list ──► the newest one in the conversation counts
    a compaction ──► the newest list is repeated behind the summary, unless everything is done

The list is kept in the conversation and nowhere else. So a resumed conversation has the list it
had, and a fork before a turn has the list of that moment.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Literal

from pydantic import BaseModel
from pydantic_ai.messages import CompactionPart, ModelMessage, ToolReturnPart

TOOL = "write_todos"
"""The tool that writes the list."""

_MARKS = {"pending": "[ ]", "in_progress": "[>]", "completed": "[x]"}
_LIST = re.compile(r"<todo_list>\n.*\n</todo_list>", re.DOTALL)
_UNFINISHED = re.compile(r"^\d+\. \[[ >]\]", re.MULTILINE)


class Todo(BaseModel):
    """One step of the work."""

    content: str
    status: Literal["pending", "in_progress", "completed"] = "pending"


def render(todos: Sequence[Todo]) -> str:
    """Write a list the way the model and the user see it.

    Args:
        todos: The steps in order.

    Returns:
        One numbered line per step with its mark, between `<todo_list>` tags.
    """
    lines = [
        f"{number}. {_MARKS[todo.status]} {' '.join(todo.content.split())}"
        for number, todo in enumerate(todos, 1)
    ]
    return "\n".join(["<todo_list>", *(lines or ["(empty)"]), "</todo_list>"])


def unfinished_list(messages: Sequence[ModelMessage]) -> str:
    """Find the list that counts now.

    Args:
        messages: A conversation, or what is left of it after a compaction.

    Returns:
        The newest list, as `render` wrote it; "" if there is none or all of it is done.
    """
    for message in reversed(messages):
        for part in reversed(message.parts):
            if isinstance(part, CompactionPart) or (
                isinstance(part, ToolReturnPart) and part.tool_name == TOOL
            ):
                found = _LIST.search(str(part.content or ""))
                if found:
                    return found[0] if _UNFINISHED.search(found[0]) else ""
    return ""
