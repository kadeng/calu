"""What an agent's tools say about themselves, kept between sessions (migration 0021).

Asking an agent for the definitions of its tools takes seconds (`calu.session.tool_docs`), so calu
keeps them for a day (`MAX_AGE`). They belong to the checkout and the agent: a project configures
its own MCP servers, and two projects may give the same name to different ones. The connectors of
the user's account are in every checkout's list.
"""

import json
import re
from collections.abc import Mapping
from datetime import timedelta

from calu.db import Db
from calu.harness.api import ToolDefinition

_NUL = re.compile(r"(?<!\\)((?:\\\\)*)\\u0000")
"""An escaped NUL character in JSON, but not a backslash followed by the text "u0000"."""

MAX_AGE = timedelta(days=1)
"""How long a definition counts. An MCP server may describe a tool differently after an update."""


async def load(db: Db, checkout: str, harness: str) -> dict[str, ToolDefinition]:
    """Read the definitions of a checkout that are not older than `MAX_AGE`.

    Args:
        db: A connection that may read `tool_definitions`.
        checkout: "<host name>:<root directory>".
        harness: The agent's name, e.g. "claude".

    Returns:
        Definitions by tool name.

    Raises:
        psycopg.Error: On database errors.
    """
    rows = await db.all(
        "SELECT tool_name, description, input_schema, copied FROM tool_definitions"
        " WHERE checkout = %s AND harness = %s AND read_at > now() - %s",
        (checkout, harness, MAX_AGE),
    )
    return {str(row[0]): ToolDefinition(str(row[1]), row[2], bool(row[3])) for row in rows}


async def store(
    db: Db, checkout: str, harness: str, definitions: Mapping[str, ToolDefinition]
) -> None:
    """Store definitions with the present time; an older one of the same tool is replaced.

    PostgreSQL holds no NUL character, so each becomes ␀.

    Args:
        db: A connection that may change `tool_definitions`.
        checkout: "<host name>:<root directory>".
        harness: The agent's name.
        definitions: The definitions by tool name.

    Raises:
        psycopg.Error: On database errors.
    """
    # One order for every writer, so that two sessions cannot wait for each other's rows.
    rows = [
        {
            "tool_name": name,
            "description": found.description,
            "input_schema": found.input_schema,
            "copied": found.copied,
        }
        for name, found in sorted(definitions.items())
    ]
    await db.execute(
        "INSERT INTO tool_definitions"
        " (checkout, harness, tool_name, description, input_schema, copied)"
        " SELECT %s, %s, new.* FROM jsonb_to_recordset(%s::jsonb)"
        " AS new (tool_name text, description text, input_schema jsonb, copied boolean)"
        " ON CONFLICT (checkout, harness, tool_name) DO UPDATE SET"
        " description = excluded.description, input_schema = excluded.input_schema,"
        " copied = excluded.copied, read_at = now()",
        (checkout, harness, _NUL.sub(r"\1␀", json.dumps(rows))),
    )
