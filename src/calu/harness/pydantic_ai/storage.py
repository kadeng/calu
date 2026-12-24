"""Where calu's own coding agent keeps its conversations: one JSONL file each.

    <root>/<uuid>.jsonl      mode 0600; every line is a JSON object
        {"type": "header", "workspace": ..., "created_at": ...}
        {"type": "turn", "prompt_uuid": ..., "source": ..., "user_text": ..., "messages": [...],
         "compacted": [...]}
        {"type": "part", "prompt_uuid": ..., "source": ..., "user_text": ..., "from": n,
         "messages": [...]}
        {"type": "goal", "condition": ...}

A turn's `messages` are what the turn added to the conversation, in Pydantic AI's own form.
`compacted` is there only if the conversation was compacted in that turn: it is what the turn
left of the whole conversation up to then, and the next turn goes on from it.
A turn is found by `prompt_uuid`, the id calu's database keeps for it as well, so a fork before
a turn cuts at the turn a person picked, however the two sides count.
A turn is written when it ends. The "part" lines before it say what it has added so far:
`messages` are the turn's messages from the `n`th on, in place of what an earlier part said
about those. They count only for a turn without a "turn" line, one whose process died.
A "goal" line says which goal the agent has from there on; "" is none.

Pydantic AI is imported only where messages are built from the file or written to it. Listing
conversations and reading their texts needs the standard library alone.
"""

from __future__ import annotations

import json
import os
import uuid
from collections.abc import Collection, Iterable, Iterator, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from calu.harness.api.conversations import MAX_TEXT_CHARS, MAX_TEXTS, Transcript, TurnText
from calu.harness.api.runner import NOT_FROM_USER, ForkRefused


def default_storage_root() -> Path:
    """Return the directory of the conversations below the user's state directory.

    Returns:
        `$XDG_STATE_HOME/calu/pydantic_ai/conversations`, by default below `~/.local/state`.
    """
    state = os.environ.get("XDG_STATE_HOME")
    base = Path(state).expanduser() if state else Path.home() / ".local" / "state"
    return base / "calu" / "pydantic_ai" / "conversations"


class ConversationStore:
    """Reads and writes the conversations below one directory."""

    def __init__(self, root: Path | None = None) -> None:
        """Remember the directory; it is created with the first conversation.

        Args:
            root: The directory; None uses `default_storage_root()`.
        """
        self.root = default_storage_root() if root is None else root

    def _path(self, conversation: str) -> Path:
        """Return the file of a conversation.

        Args:
            conversation: Its id.

        Returns:
            The path; the file need not exist.

        Raises:
            ValueError: If the id is no UUID, so that no id names a file elsewhere.
        """
        return self.root / f"{uuid.UUID(conversation)}.jsonl"

    def _append(self, conversation: str, record: dict[str, Any]) -> None:
        """Add one line to a conversation's file, creating it if needed.

        If the last write was cut off, the new line does not go on from its fragment.

        Args:
            conversation: Its id.
            record: What the line says.
        """
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        flags = os.O_RDWR | os.O_CREAT | os.O_APPEND
        with os.fdopen(os.open(self._path(conversation), flags, 0o600), "a+b") as handle:
            line = json.dumps(record, ensure_ascii=False).encode("utf-8") + b"\n"
            if handle.seek(0, os.SEEK_END):
                handle.seek(-1, os.SEEK_END)
                if handle.read(1) != b"\n":
                    line = b"\n" + line
            handle.write(line)

    def _records(self, conversation: str) -> Iterator[dict[str, Any]]:
        """Read a conversation's file line by line.

        Args:
            conversation: Its id.

        Yields:
            Each line's object. A line that was not written to its end is left out.

        Raises:
            FileNotFoundError: If there is no such conversation.
        """
        with self._path(conversation).open(encoding="utf-8", errors="replace") as handle:
            for line in handle:
                try:
                    yield json.loads(line)
                except ValueError:
                    continue

    def _turns(self, conversation: str) -> list[dict[str, Any]]:
        """Read the turns of a conversation, oldest first.

        Args:
            conversation: Its id.

        Returns:
            As for `_turns_of`.

        Raises:
            FileNotFoundError: If there is no such conversation.
        """
        return self._turns_of(self._records(conversation))

    @staticmethod
    def _turns_of(records: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
        """Pick the turns out of a conversation's lines.

        Args:
            records: The lines, oldest first.

        Returns:
            The "turn" lines, and for a turn that has none a record of the same form, put
            together from its parts. Its last calls can lack their results.
        """
        turns: dict[str, dict[str, Any]] = {}
        for record in records:
            if record["type"] == "turn":
                turns[record["prompt_uuid"]] = record
            elif record["type"] == "part":
                known = turns.get(record["prompt_uuid"], {"messages": []})["messages"]
                messages = [*known[: record["from"]], *record["messages"]]
                turns[record["prompt_uuid"]] = {**record, "type": "turn", "messages": messages}
        return list(turns.values())

    def create(self, workspace: Path, conversation: str | None = None) -> str:
        """Start a conversation.

        Args:
            workspace: The project directory it belongs to.
            conversation: The id it gets, a UUID; None makes one up.

        Returns:
            The id.
        """
        chosen = conversation or str(uuid.uuid4())
        now = datetime.now(UTC).isoformat()
        header = {"type": "header", "workspace": str(workspace.resolve()), "created_at": now}
        self._append(chosen, header)
        return chosen

    def append_turn(
        self,
        conversation: str,
        *,
        prompt_uuid: str,
        source: str,
        user_text: str,
        messages: Sequence[Any],
        compacted: Sequence[Any] | None = None,
    ) -> None:
        """Add a turn to a conversation.

        Args:
            conversation: Its id.
            prompt_uuid: The id of the message that started the turn.
            source: "user", or `NOT_FROM_USER` for a turn that a note of calu's started.
            user_text: That message.
            messages: The Pydantic AI messages the turn added.
            compacted: What is left of the whole conversation after the turn, if it was
                compacted; else None.
        """
        from pydantic_ai.messages import ModelMessagesTypeAdapter

        record = {
            "type": "turn",
            "prompt_uuid": prompt_uuid,
            "source": source,
            "user_text": user_text,
            "messages": ModelMessagesTypeAdapter.dump_python(list(messages), mode="json"),
        }
        if compacted is not None:
            record["compacted"] = ModelMessagesTypeAdapter.dump_python(list(compacted), mode="json")
        self._append(conversation, record)

    def append_part(
        self,
        conversation: str,
        *,
        prompt_uuid: str,
        source: str,
        user_text: str,
        start: int,
        messages: Sequence[Any],
    ) -> None:
        """Record what a running turn has added since the last part, in case it never ends.

        Args:
            conversation: Its id.
            prompt_uuid: As for `append_turn`.
            source: As for `append_turn`.
            user_text: As for `append_turn`.
            start: How many of the turn's messages stay as the earlier parts gave them.
            messages: The turn's Pydantic AI messages after those.
        """
        from pydantic_ai.messages import ModelMessagesTypeAdapter

        record = {
            "type": "part",
            "prompt_uuid": prompt_uuid,
            "source": source,
            "user_text": user_text,
            "from": start,
            "messages": ModelMessagesTypeAdapter.dump_python(list(messages), mode="json"),
        }
        self._append(conversation, record)

    def append_goal(self, conversation: str, condition: str) -> None:
        """Record which goal the agent has now.

        Args:
            conversation: Its id.
            condition: The goal's condition; "" if it has none any more.
        """
        self._append(conversation, {"type": "goal", "condition": condition})

    def goal(self, conversation: str) -> str:
        """Read which goal the agent has.

        Args:
            conversation: Its id.

        Returns:
            The condition; "" if there is no goal.

        Raises:
            FileNotFoundError: If there is no such conversation.
        """
        goals = [r["condition"] for r in self._records(conversation) if r["type"] == "goal"]
        return goals[-1] if goals else ""

    def load(self, conversation: str) -> list[Any]:
        """Read what the next turn of a conversation goes on from.

        Args:
            conversation: Its id.

        Returns:
            The Pydantic AI messages: what the last compaction left and the turns after it, or
            all turns if there was none. A call without a result, which a turn that was cut off
            can leave, has one that says so.

        Raises:
            FileNotFoundError: If there is no such conversation.
        """
        from pydantic_ai.messages import ModelMessagesTypeAdapter, repair_messages

        messages: list[Any] = []
        for turn in self._turns(conversation):
            messages = turn.get("compacted") or [*messages, *turn["messages"]]
        return repair_messages(ModelMessagesTypeAdapter.validate_python(messages))

    def fork(
        self,
        conversation: str,
        workspace: Path,
        *,
        before: str | None = None,
        new: str | None = None,
    ) -> str:
        """Copy a conversation, whole or up to a turn.

        Args:
            conversation: The one to copy; it stays as it is.
            workspace: The project directory of the copy.
            before: `prompt_uuid` of the first turn to leave out; None keeps all of them.
            new: The id of the copy; None makes one up.

        Returns:
            The id of the copy.

        Raises:
            FileNotFoundError: If there is no such conversation.
            ForkRefused: If it has no turn `before`.
        """
        records = [r for r in self._records(conversation) if r["type"] != "header"]
        if before is not None:
            known = [record.get("prompt_uuid") for record in records]
            if before not in known:
                raise ForkRefused(
                    "the conversation has no turn that starts there; a message sent while a "
                    "turn ran belongs to that turn"
                )
            records = records[: known.index(before)]
        copy = self.create(workspace, new)
        for record in records:
            self._append(copy, record)
        return copy

    # ---------------------------------------------------------------- Queries of the archive

    def list_conversations(self, directory: Path, limit: int | None = None) -> list[Transcript]:
        """List the conversations of a project, the last used one first.

        Args:
            directory: The project directory.
            limit: The most to return; None for all.

        Returns:
            Their ids, when each was used last, and its first message of the user.
        """
        project = str(directory.resolve())
        found: list[Transcript] = []
        files = sorted(self.root.glob("*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
        for path in files:
            if limit is not None and len(found) >= limit:
                break
            records = list(self._records(path.stem))
            if not records or records[0].get("workspace") != project:
                continue
            turns = self._turns_of(records)
            asked = [turn["user_text"] for turn in turns if turn["source"] != NOT_FROM_USER]
            used = datetime.fromtimestamp(path.stat().st_mtime, tz=UTC)
            found.append(Transcript(path.stem, used, asked[0] if asked else ""))
        return found

    def user_inputs(self, conversation: str) -> list[str]:
        """Return what the user wrote to start the turns of a conversation.

        Args:
            conversation: Its id.

        Returns:
            The messages, oldest first; [] if there is no such conversation.
        """
        try:
            turns = self._turns(conversation)
        except OSError, ValueError:
            return []
        return [turn["user_text"] for turn in turns if turn["source"] != NOT_FROM_USER]

    def turn_texts(self, conversation: str, prompt_uuids: Collection[str]) -> list[TurnText]:
        """Return what the agent wrote and thought in some turns.

        Args:
            conversation: Its id.
            prompt_uuids: The turns.

        Returns:
            Each text with the call it stood before, oldest first, at most `MAX_TEXTS`; [] if
            there is no such conversation.
        """
        try:
            turns = self._turns(conversation)
        except OSError, ValueError:
            return []
        found: list[TurnText] = []
        for turn in turns:
            if turn["prompt_uuid"] not in prompt_uuids:
                continue
            waiting: list[tuple[str, str]] = []

            def settle(
                call: str | None, prompt: str = turn["prompt_uuid"], texts: list = waiting
            ) -> None:
                """Record the texts since the last call as standing before `call`.

                Args:
                    call: The id of the call; None at the end of the turn.
                    prompt: The turn.
                    texts: The texts, emptied by this.
                """
                found.extend(TurnText(prompt, kind, text, call) for kind, text in texts)
                texts.clear()

            for part in (p for message in turn["messages"] for p in message["parts"]):
                kind = part["part_kind"]
                if kind in ("text", "thinking") and part["content"]:
                    waiting.append((kind, part["content"][:MAX_TEXT_CHARS]))
                elif kind == "tool-call":
                    settle(part["tool_call_id"])
            settle(None)
        return found[-MAX_TEXTS:]
