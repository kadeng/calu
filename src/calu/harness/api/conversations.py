"""Foreign conversation archive protocol and shared transcript types.

Allows calu core (`herd`, `run`, `web/start`, `session`) to list and inspect conversations
kept by a coding harness without importing any harness adapter or SDK.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from calu.context.turns import TurnRecord

MAX_INPUTS = 30
"""How many user messages of a foreign transcript are reported to checkers (latest ones)."""

MAX_INPUT_CHARS = 2000
"""Longest reported user message from a foreign transcript before truncation."""

MAX_TEXT_CHARS = 20_000
"""Longest text or thinking summary `turn_texts` returns before truncation."""

MAX_TEXTS = 2_000
"""Maximum number of texts `turn_texts` returns (latest ones)."""


@dataclass(frozen=True)
class TurnText:
    """A text or thinking summary of one turn read from a harness conversation archive."""

    prompt_uuid: str
    """Identifier of the prompt that started the turn."""
    kind: str
    """"text" or "thinking"."""
    text: str
    """The text, cut at `MAX_TEXT_CHARS`."""
    before_tool_use_id: str | None
    """Id of the tool call that followed it in the turn; None after the last one."""
    before_tool_index: int | None = None
    """Zero-based index of that tool call among the main agent's calls of the turn, or None."""


@dataclass(frozen=True)
class Transcript:
    """One conversation stored by a coding harness for a project directory."""

    session_id: str
    """Harness conversation id accepted by `--resume` and `--fork`."""
    last_activity: datetime
    """When the conversation was last updated."""
    first_input: str
    """First user message reported by the harness (without calu's relay wrapper), or ""."""


def unwitnessed_turn(inputs: list[str]) -> TurnRecord | None:
    """Describe an earlier conversation that ran without calu as one turn for the checkers.

    The turn has no user input of its own. The messages are quoted inside a narration that
    says where they come from, so a checker reads them as a report, not as the user's words
    in this session.

    Args:
        inputs: User messages returned by `ConversationArchive.user_inputs`.

    Returns:
        A `TurnRecord` with index 1, or None if `inputs` is empty.
    """
    if not inputs:
        return None
    from calu.context.turns import TurnRecord

    shown = inputs[-MAX_INPUTS:]
    lines = [
        "This conversation was started in Claude Code without calu and is continued here. "
        "calu saw none of it: no step of it was checked. According to Claude Code's own "
        f"transcript, which calu cannot verify, the user wrote {len(inputs)} message(s) in it"
        + (f"; the last {len(shown)} were:" if len(shown) < len(inputs) else ":"),
        "",
    ]
    for text in shown:
        if len(text) > MAX_INPUT_CHARS:
            text = text[:MAX_INPUT_CHARS] + " [...]"
        lines.extend("    " + line for line in text.splitlines())
        lines.append("")
    return TurnRecord(
        index=1,
        answer_narration="\n".join(lines).rstrip(),
        narrated=True,
        ended_at=datetime.now(UTC),
    )


class ConversationArchive(Protocol):
    """Conversations kept by a coding harness on disk or in a store (PLAN.md D209)."""

    def list_conversations(self, directory: Path, limit: int | None = None) -> list[Transcript]:
        """List stored conversations for `directory`, newest first.

        Args:
            directory: Project directory.
            limit: Maximum number of conversations to return, or None for all.

        Returns:
            Matching conversations, newest first.
        """
        ...

    def user_inputs(self, session_id: str, directory: Path) -> list[str]:
        """Return typed user messages of `session_id` in `directory`, oldest first.

        Args:
            session_id: Harness conversation id.
            directory: Project directory.

        Returns:
            User messages, oldest first, or empty list if unavailable.
        """
        ...

    def turn_texts(
        self,
        session_id: str,
        prompt_uuids: list[str],
        directory: Path,
        last_entries: Mapping[str, str] | None = None,
    ) -> list[TurnText]:
        """Return assistant text and thinking blocks for the requested turns.

        Args:
            session_id: Harness conversation id.
            prompt_uuids: Prompt ids of the turns to extract.
            directory: Project directory.
            last_entries: Optional prompt id -> last entry id mapping.

        Returns:
            Extracted `TurnText` items, oldest first.
        """
        ...

    def normalize_id(self, session_id: str) -> str:
        """Validate and normalize a conversation id for this harness.

        Args:
            session_id: Raw conversation id supplied by a user or client.

        Returns:
            Normalized id string.

        Raises:
            ValueError: If `session_id` is not a valid id for this harness.
        """
        ...
