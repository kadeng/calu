"""Conversations that Claude Code keeps itself, read for calu (agent/records/PLAN.md D209).

Claude Code stores every conversation of a directory as a transcript below its configuration
directory, whether calu started it or `claude` was run directly. calu reads them through the
Agent SDK (`list_sessions`, `get_session_messages`), and for `turn_texts` also from the
transcript file itself, for three purposes:

- `calu list-sessions` also lists the conversations of the directory that calu has no record
  of, so that one can be resumed or forked under calu;
- when such a conversation is resumed, the checkers are told what the transcript says the
  user asked for (`unwitnessed_turn`);
- a client that rebuilds a resumed conversation gets the texts and thinking summaries of the
  recorded turns, which calu's own record does not keep (`turn_texts`). These are shown to
  the user only, never to a checker.

A transcript is a file in the user's home directory that calu did not write and cannot
verify. What is read from it is therefore handed to the checkers as a report about an earlier
conversation, never as words of the user that calu witnessed.
"""

import json
import logging
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from calu.context.foreign import CROSS_SESSION_MARKER, own_words
from calu.harness.api.conversations import (
    MAX_INPUT_CHARS as MAX_INPUT_CHARS,
)
from calu.harness.api.conversations import (
    MAX_INPUTS as MAX_INPUTS,
)
from calu.harness.api.conversations import (
    MAX_TEXT_CHARS as MAX_TEXT_CHARS,
)
from calu.harness.api.conversations import (
    MAX_TEXTS as MAX_TEXTS,
)
from calu.harness.api.conversations import (
    Transcript as Transcript,
)
from calu.harness.api.conversations import (
    TurnText as TurnText,
)
from calu.harness.api.conversations import (
    unwitnessed_turn as unwitnessed_turn,
)

log = logging.getLogger(__name__)

NOT_TYPED = ("<", "[Request interrupted", "Caveat:")
"""Beginnings of user entries that Claude Code writes itself: slash commands and their output,
task notifications, reminders, the note of an interruption."""


def transcripts(directory: Path, limit: int | None = None) -> list[Transcript]:
    """List the conversations Claude Code has stored for one directory, the latest first.

    Reads files below the Claude configuration directory of the user this process runs as.

    Args:
        directory: The project directory.
        limit: At most this many; None lists all.

    Returns:
        The conversations; empty if there are none or the directory cannot be read (the
        reason is logged).
    """
    try:
        # Imported here: the Agent SDK takes several hundred milliseconds to import, and most
        # commands that import this module list nothing.
        from claude_agent_sdk import list_sessions

        found = list_sessions(directory=str(directory), limit=limit, include_worktrees=False)
    except (OSError, ValueError) as exc:
        log.warning("listing Claude Code's conversations of %s failed: %s", directory, exc)
        return []
    return [
        Transcript(
            session_id=info.session_id,
            last_activity=datetime.fromtimestamp(info.last_modified / 1000, UTC),
            first_input=own_words((info.first_prompt or "").strip()),
        )
        for info in found
    ]


def _typed_text(message: Any) -> str:
    """Return the text of a user entry if a person typed it, else "".

    Args:
        message: The entry's `message` value of a transcript.

    Returns:
        The text; "" for a tool result, for an entry Claude Code wrote itself (`NOT_TYPED`)
        and for a message of another Claude session.
    """
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, str):
        text = content
    elif isinstance(content, list):
        if any(isinstance(block, dict) and block.get("type") == "tool_result" for block in content):
            return ""
        text = "\n".join(
            str(block.get("text", ""))
            for block in content
            if isinstance(block, dict) and block.get("type") == "text"
        )
    else:
        return ""
    text = text.strip()
    if not text or text.startswith(NOT_TYPED) or CROSS_SESSION_MARKER.search(text):
        return ""
    return text


def user_inputs(session_id: str, directory: Path) -> list[str]:
    """Read what the user typed in a conversation, according to its transcript.

    Args:
        session_id: The Claude session id.
        directory: The project directory the conversation belongs to.

    Returns:
        The messages, oldest first; empty if there is no such transcript, it cannot be read
        (the reason is logged), or it holds no typed message.
    """
    try:
        from claude_agent_sdk import get_session_messages

        messages = get_session_messages(session_id, directory=str(directory))
    except (OSError, ValueError) as exc:
        log.warning("reading the transcript of %s failed: %s", session_id, exc)
        return []
    return [
        text for entry in messages if entry.type == "user" and (text := _typed_text(entry.message))
    ]


@dataclass(frozen=True)
class _Entry:
    """A user or assistant entry of the main conversation of a transcript."""

    type: str
    uuid: str
    message: dict[str, Any]


def _whole_conversation(session_id: str, directory: Path) -> list[Any]:
    """Read the user and assistant entries of a conversation's transcript, compactions included.

    Claude Code's public reader (`get_session_messages`) follows the conversation from its
    end back to its last compaction only. What came before a compaction is still in the
    file, but not in its answer, so a long conversation would lose most of its turns. This
    reads the whole file, line by line. File order is the order in which Claude Code wrote
    the entries. The file is found by the Agent SDK's own lookup
    (`_resolve_session_file_path`, which the SDK does not export). If a later SDK lacks it,
    the public reader is used, with its limit.

    Left out: entries of subagents (`isSidechain`) and teams, and Claude Code's own notes
    (`isMeta`).

    Args:
        session_id: The Claude session id.
        directory: The project directory the conversation belongs to.

    Returns:
        The entries, each with `type`, `uuid` and `message`; empty if there is no transcript.

    Raises:
        OSError: If the file cannot be read.
        ValueError: If the file is not UTF-8 text, or the public reader refuses the session id.
    """
    try:
        from claude_agent_sdk._internal.sessions import _resolve_session_file_path
    except ImportError:
        from claude_agent_sdk import get_session_messages

        return list(get_session_messages(session_id, directory=str(directory)))
    path = _resolve_session_file_path(session_id, str(directory))
    if path is None:
        return []
    found: list[Any] = []
    with path.open(encoding="utf-8") as lines:
        for line in lines:
            # Most lines are requests and other records of Claude Code; they are not parsed.
            if '"user"' not in line and '"assistant"' not in line:
                continue
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if (
                not isinstance(entry, dict)
                or entry.get("type") not in ("user", "assistant")
                or not isinstance(entry.get("uuid"), str)
                or entry.get("isSidechain")
                or entry.get("isMeta")
                or entry.get("teamName")
            ):
                continue
            message = entry.get("message")
            found.append(
                _Entry(entry["type"], entry["uuid"], message if isinstance(message, dict) else {})
            )
    return found


def turn_texts(
    session_id: str,
    prompt_uuids: list[str],
    directory: Path,
    last_entries: Mapping[str, str] | None = None,
) -> list[TurnText]:
    """Read what Claude wrote and thought in some turns of a conversation, from its transcript.

    The whole transcript is read, also what came before a compaction (`_whole_conversation`;
    with an SDK that lacks the lookup it uses, only what came after the last one). A turn
    starts at the user entry whose uuid is one of `prompt_uuids`. It ends after its
    last entry, if `last_entries` names it, else before the next of the `prompt_uuids`. Every
    text block and every thinking block with readable text of the main agent's answers in
    between is taken, in order. Each one is tied to the tool call that came next in the turn,
    so that a client can show it before that call.

    Args:
        session_id: The Claude session id.
        prompt_uuids: The prompt uuids of the turns (`TurnRecord.prompt_uuid`).
        directory: The project directory the conversation belongs to.
        last_entries: Prompt uuid -> the uuid of the turn's last assistant entry
            (`TurnRecord.last_entry_uuid`). With it, what follows a turn in the transcript
            and is not one of the wanted turns (a turn a fork dropped) is not taken.

    Returns:
        The texts, oldest first, at most `MAX_TEXTS` (the latest ones). Empty if there is no
        such transcript, it cannot be read (the reason is logged), or no prompt is found.
    """
    wanted = {uuid for uuid in prompt_uuids if uuid}
    if not wanted:
        return []
    ends = {prompt: last for prompt, last in (last_entries or {}).items() if last}
    try:
        messages = _whole_conversation(session_id, directory)
    except (OSError, ValueError) as exc:
        log.warning("reading the transcript of %s failed: %s", session_id, exc)
        return []
    found: list[TurnText] = []
    turn: str | None = None
    pending: list[tuple[str, str]] = []
    calls = 0

    def flush(before: str | None, index: int | None) -> None:
        """Tie the texts read since the last tool call to the call that follows.

        Args:
            before: The id of that tool call; None at the end of the turn.
            index: Its number among the turn's calls; None at the end of the turn.
        """
        for kind, text in pending:
            if turn is not None:
                found.append(TurnText(turn, kind, _cut(text), before, index))
        pending.clear()

    for entry in messages:
        if entry.type == "user" and entry.uuid in wanted:
            flush(None, None)
            turn, calls = entry.uuid, 0
            continue
        if turn is None or entry.type != "assistant":
            continue
        content = (entry.message or {}).get("content")
        if isinstance(content, str):
            pending.append(("text", content))
            continue
        for block in content if isinstance(content, list) else []:
            if not isinstance(block, dict):
                continue
            kind = block.get("type")
            if kind == "text" and str(block.get("text", "")).strip():
                pending.append(("text", str(block["text"])))
            elif kind == "thinking" and str(block.get("thinking", "")).strip():
                pending.append(("thinking", str(block["thinking"])))
            elif kind == "tool_use":
                flush(str(block.get("id", "")) or None, calls)
                calls += 1
        if ends.get(turn) == entry.uuid:
            # The turn's last entry: what follows until the next wanted prompt is not its.
            flush(None, None)
            turn = None
    flush(None, None)
    return found[-MAX_TEXTS:]


def _cut(text: str) -> str:
    """Cut a text at `MAX_TEXT_CHARS`.

    Args:
        text: The text.

    Returns:
        The text, or its first `MAX_TEXT_CHARS` characters with " [...]" appended.
    """
    return text if len(text) <= MAX_TEXT_CHARS else text[:MAX_TEXT_CHARS] + " [...]"


class ClaudeConversationArchive:
    """`ConversationArchive` backed by Claude Code's on-disk transcripts."""

    def list_conversations(self, directory: Path, limit: int | None = None) -> list[Transcript]:
        """List Claude Code conversations stored for `directory`, newest first.

        Args:
            directory: Project directory.
            limit: Maximum number of conversations to return, or None for all.

        Returns:
            Stored transcripts, newest first.
        """
        return transcripts(directory, limit=limit)

    def user_inputs(self, session_id: str, directory: Path) -> list[str]:
        """Read typed user messages from a Claude Code transcript.

        Args:
            session_id: Claude session UUID.
            directory: Project directory.

        Returns:
            User messages, oldest first.
        """
        return user_inputs(session_id, directory)

    def turn_texts(
        self,
        session_id: str,
        prompt_uuids: list[str],
        directory: Path,
        last_entries: Mapping[str, str] | None = None,
    ) -> list[TurnText]:
        """Read assistant text and thinking summaries for `prompt_uuids`.

        Args:
            session_id: Claude session UUID.
            prompt_uuids: Prompt UUIDs of the turns.
            directory: Project directory.
            last_entries: Optional mapping from prompt UUID to last entry UUID.

        Returns:
            Extracted `TurnText` entries, oldest first.
        """
        return turn_texts(session_id, prompt_uuids, directory, last_entries)

    def normalize_id(self, session_id: str) -> str:
        """Validate and normalize a Claude Code session id (UUID).

        Args:
            session_id: Candidate conversation id.

        Returns:
            Lowercase canonical UUID string.

        Raises:
            ValueError: If `session_id` is not a valid UUID.
        """
        try:
            return str(uuid.UUID(session_id.strip()))
        except ValueError:
            raise ValueError(f"{session_id!r} is no Claude session id (a UUID)") from None
