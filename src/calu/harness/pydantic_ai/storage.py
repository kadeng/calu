"""Append-only JSONL conversation storage for `calu.harness.pydantic_ai`.

Design (`agent/records/notes/pydantic-ai-harness-design.md` §6):
- One file per conversation at `<root>/<uuid>.jsonl` (mode `0600`).
- Conversation IDs are validated as UUIDs (`normalize_id`) to prevent path traversal.
- Stores per-turn `new_messages` deltas ($O(N)$ storage, decoupled from in-memory compaction),
  each tagged with `prompt_uuid` and `source` (`"user"` vs `"system"`).
- Read-only archive queries (`list_conversations`, `user_inputs`, `turn_texts`) use stdlib
  `json` only and never import `pydantic_ai`.
"""

from __future__ import annotations

import json
import os
import uuid
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from calu.harness.api.conversations import (
    MAX_TEXT_CHARS,
    MAX_TEXTS,
    Transcript,
    TurnText,
)
from calu.harness.api.runner import ForkRefused


def default_storage_root(environ: dict[str, str] | None = None) -> Path:
    """Return the default directory storing Pydantic AI conversation JSONL files.

    Args:
        environ: Optional environment override for `XDG_STATE_HOME`.

    Returns:
        `$XDG_STATE_HOME/calu/pydantic_ai/conversations` (default under `~/.local/state`).
    """
    env = os.environ if environ is None else environ
    state = env.get("XDG_STATE_HOME")
    base = Path(state).expanduser() if state else Path.home() / ".local" / "state"
    return base / "calu" / "pydantic_ai" / "conversations"


def normalize_id(raw: str) -> str:
    """Validate and canonicalize a conversation UUID string (rejecting path traversal).

    Args:
        raw: Candidate conversation identifier.

    Returns:
        Canonical lowercase UUID string.

    Raises:
        ValueError: If `raw` is not a valid UUID.
    """
    return str(uuid.UUID(raw.strip()))


class ConversationStore:
    """JSONL-backed store for `calu.harness.pydantic_ai` conversation histories."""

    def __init__(self, root: Path | None = None) -> None:
        """Create a store rooted at `root`.

        Args:
            root: Directory holding `<uuid>.jsonl` files; defaults to `default_storage_root()`.
        """
        self.root = default_storage_root() if root is None else root

    def _path(self, conversation_id: str) -> Path:
        """Return the validated JSONL file path for `conversation_id`.

        Args:
            conversation_id: UUID string.

        Returns:
            `<self.root>/<canonical_uuid>.jsonl`.
        """
        return self.root / f"{normalize_id(conversation_id)}.jsonl"

    def _append_line(self, path: Path, record: dict[str, Any]) -> None:
        """Append one UTF-8 JSON line to `path` with mode `0600`.

        Args:
            path: Target JSONL file path.
            record: JSON-serialisable dict.
        """
        self.root.mkdir(parents=True, exist_ok=True)
        os.chmod(self.root, 0o700)
        line = (json.dumps(record, ensure_ascii=False) + "\n").encode("utf-8")
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(line)

    def create(self, workspace: Path, conversation_id: str | None = None) -> str:
        """Create a new conversation JSONL file and write its header record.

        Args:
            workspace: Project directory for the conversation.
            conversation_id: Optional UUID string; generated if None.

        Returns:
            Canonical UUID of the created conversation.
        """
        cid = normalize_id(conversation_id) if conversation_id else str(uuid.uuid4())
        path = self._path(cid)
        if not path.exists():
            self._append_line(
                path,
                {
                    "type": "header",
                    "conversation_id": cid,
                    "workspace": str(workspace),
                    "created_at": datetime.now(UTC).isoformat(),
                },
            )
        return cid

    def append_turn(
        self,
        conversation_id: str,
        *,
        turn: int,
        prompt_uuid: str,
        source: str,
        user_text: str,
        assistant_text: str,
        thinking: Sequence[str] = (),
        new_messages: Sequence[Any] = (),
    ) -> None:
        """Append one completed turn's metadata and `new_messages` delta to the JSONL file.

        Imports `pydantic_ai.messages.ModelMessagesTypeAdapter` lazily so read-only archive
        queries never pull in `pydantic_ai`.

        Args:
            conversation_id: Conversation UUID.
            turn: 1-based turn index.
            prompt_uuid: UUID attached to the `UserInput` event for this turn.
            source: `"user"` for human input or `"system"` for note-started turns.
            user_text: Input text that triggered this turn.
            assistant_text: Final assistant reply text for this turn.
            thinking: Optional thinking blocks produced during this turn.
            new_messages: `result.new_messages()` from Pydantic AI for this turn.
        """
        serialized: list[Any] = []
        if new_messages:
            from pydantic_ai.messages import ModelMessagesTypeAdapter

            serialized = ModelMessagesTypeAdapter.dump_python(list(new_messages), mode="json")
        self._append_line(
            self._path(conversation_id),
            {
                "type": "turn",
                "turn": turn,
                "prompt_uuid": prompt_uuid,
                "source": source,
                "user_text": user_text,
                "assistant_text": assistant_text,
                "thinking": list(thinking),
                "new_messages": serialized,
                "timestamp": datetime.now(UTC).isoformat(),
            },
        )

    def _read_records(self, conversation_id: str) -> list[dict[str, Any]]:
        """Read all valid JSON objects from `conversation_id`'s file.

        Args:
            conversation_id: Conversation UUID.

        Returns:
            List of parsed dicts, or empty list if the file is absent or invalid.
        """
        try:
            path = self._path(conversation_id)
        except ValueError:
            return []
        if not path.is_file():
            return []
        out: list[dict[str, Any]] = []
        for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if isinstance(obj, dict):
                out.append(obj)
        return out

    def load_messages(
        self,
        conversation_id: str,
        *,
        before_turn: int | None = None,
    ) -> tuple[list[Any], int]:
        """Load deserialized Pydantic AI `ModelMessage` history for `conversation_id`.

        Args:
            conversation_id: Conversation UUID.
            before_turn: When set, load only turns `< before_turn` (1-based) for exact forking.

        Returns:
            `(messages, kept_turn_count)`.

        Raises:
            FileNotFoundError: If no conversation file exists for `conversation_id`.
            ForkRefused: If `before_turn` is out of range for the stored turns.
        """
        try:
            path = self._path(conversation_id)
        except ValueError as exc:
            raise FileNotFoundError(f"invalid conversation id {conversation_id!r}") from exc
        if not path.is_file():
            raise FileNotFoundError(f"no stored Pydantic AI conversation {conversation_id!r}")

        records = self._read_records(conversation_id)
        turns = [r for r in records if r.get("type") == "turn"]
        if before_turn is not None:
            if before_turn < 1 or before_turn > len(turns):
                raise ForkRefused(
                    f"cannot fork before turn {before_turn}: conversation has {len(turns)} turn(s)"
                )
            turns = turns[: before_turn - 1]

        raw_messages: list[Any] = []
        for rec in turns:
            delta = rec.get("new_messages")
            if isinstance(delta, list):
                raw_messages.extend(delta)

        if not raw_messages:
            return [], len(turns)
        from pydantic_ai.messages import ModelMessagesTypeAdapter

        messages = list(ModelMessagesTypeAdapter.validate_python(raw_messages))
        return messages, len(turns)

    def fork(
        self,
        source_id: str,
        workspace: Path,
        *,
        before_turn: int | None = None,
        new_id: str | None = None,
    ) -> tuple[str, list[Any], int]:
        """Fork `source_id` (optionally before 1-based `before_turn`) into a new conversation.

        Args:
            source_id: Existing conversation UUID.
            workspace: Workspace path written to the forked header.
            before_turn: Optional 1-based first discarded turn; None keeps all turns.
            new_id: Optional target UUID; generated if None.

        Returns:
            `(new_conversation_id, messages, kept_turn_count)`.

        Raises:
            FileNotFoundError: If `source_id` does not exist.
            ForkRefused: If `before_turn` is out of range.
        """
        messages, kept = self.load_messages(source_id, before_turn=before_turn)
        records = self._read_records(source_id)
        turns = [r for r in records if r.get("type") == "turn"][:kept]
        cid = self.create(workspace, conversation_id=new_id)
        path = self._path(cid)
        for idx, rec in enumerate(turns, start=1):
            copied = dict(rec)
            copied["turn"] = idx
            self._append_line(path, copied)
        return cid, messages, kept

    # ---------------------------------------------------------------- Archive queries (stdlib only)

    def list_conversations(self, directory: Path, limit: int | None = None) -> list[Transcript]:
        """List stored conversations belonging to `directory`, newest first.

        Args:
            directory: Project directory to filter by.
            limit: Maximum number of conversations to return, or None for all.

        Returns:
            List of `Transcript` summaries, newest first.
        """
        if not self.root.is_dir():
            return []
        target_ws = str(directory.resolve())
        results: list[Transcript] = []
        for path in sorted(
            self.root.glob("*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True
        ):
            cid = path.stem
            records = self._read_records(cid)
            if not records:
                continue
            header = next((r for r in records if r.get("type") == "header"), None)
            if header is None:
                continue
            ws = str(header.get("workspace") or "")
            try:
                if str(Path(ws).resolve()) != target_ws and ws != str(directory):
                    continue
            except OSError:
                if ws != str(directory):
                    continue
            turns = [r for r in records if r.get("type") == "turn"]
            first_user = next(
                (str(t.get("user_text") or "") for t in turns if t.get("source") == "user"), ""
            )
            results.append(
                Transcript(
                    session_id=cid,
                    last_activity=datetime.fromtimestamp(path.stat().st_mtime, tz=UTC),
                    first_input=first_user[:160],
                )
            )
            if limit is not None and len(results) >= limit:
                break
        return results

    def user_inputs(self, session_id: str, directory: Path) -> list[str]:
        """Return human user input texts recorded in `session_id` (excluding system notes).

        Args:
            session_id: Conversation UUID.
            directory: Project directory (unused beyond interface symmetry).

        Returns:
            List of human user prompt texts, oldest first.
        """
        _ = directory
        records = self._read_records(session_id)
        return [
            str(r.get("user_text") or "")
            for r in records
            if r.get("type") == "turn" and r.get("source") == "user" and r.get("user_text")
        ]

    def turn_texts(
        self,
        session_id: str,
        prompt_uuids: list[str],
        directory: Path,
        last_entries: Mapping[str, str] | None = None,
    ) -> list[TurnText]:
        """Return recorded assistant texts and thinking blocks for `prompt_uuids`.

        Args:
            session_id: Conversation UUID.
            prompt_uuids: Prompt ids of the turns to extract.
            directory: Project directory (unused beyond interface symmetry).
            last_entries: Unused optional mapping.

        Returns:
            Extracted `TurnText` items, oldest first, bounded by `MAX_TEXTS`.
        """
        _ = (directory, last_entries)
        wanted = set(prompt_uuids)
        records = self._read_records(session_id)
        out: list[TurnText] = []
        for rec in records:
            if rec.get("type") != "turn":
                continue
            puuid = str(rec.get("prompt_uuid") or "")
            if not puuid or (wanted and puuid not in wanted):
                continue
            thinking_raw = rec.get("thinking")
            if isinstance(thinking_raw, list):
                for block in thinking_raw:
                    if isinstance(block, str) and block:
                        out.append(
                            TurnText(
                                prompt_uuid=puuid,
                                kind="thinking",
                                text=block[:MAX_TEXT_CHARS],
                                before_tool_use_id=None,
                            )
                        )
            text = str(rec.get("assistant_text") or "")
            if text:
                out.append(
                    TurnText(
                        prompt_uuid=puuid,
                        kind="text",
                        text=text[:MAX_TEXT_CHARS],
                        before_tool_use_id=None,
                    )
                )
        return out[-MAX_TEXTS:]
