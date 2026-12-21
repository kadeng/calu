"""`ConversationArchive` implementation for calu's Pydantic AI coding harness.

Uses `ConversationStore`'s stdlib-only query methods so inspecting transcripts never imports
`pydantic_ai`.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from calu.harness.api.conversations import Transcript, TurnText
from calu.harness.pydantic_ai.storage import ConversationStore, default_storage_root, normalize_id


class PydanticAiArchive:
    """`ConversationArchive` backed by `ConversationStore`'s JSONL files."""

    def __init__(self, root: Path | None = None) -> None:
        """Create an archive pointing at `root` (or the default XDG state directory).

        Args:
            root: Optional directory override for tests.
        """
        self._root = root

    def _store(self) -> ConversationStore:
        """Return a `ConversationStore` rooted at the configured or default path.

        Returns:
            `ConversationStore` instance.
        """
        return ConversationStore(self._root if self._root is not None else default_storage_root())

    def list_conversations(self, directory: Path, limit: int | None = None) -> list[Transcript]:
        """List stored Pydantic AI conversations for `directory`, newest first.

        Args:
            directory: Project directory.
            limit: Maximum number of conversations to return, or None for all.

        Returns:
            Matching `Transcript` entries, newest first.
        """
        return self._store().list_conversations(directory, limit=limit)

    def user_inputs(self, session_id: str, directory: Path) -> list[str]:
        """Return human user messages stored in `session_id`, oldest first.

        Args:
            session_id: Conversation UUID.
            directory: Project directory.

        Returns:
            List of human user message texts.
        """
        return self._store().user_inputs(session_id, directory)

    def turn_texts(
        self,
        session_id: str,
        prompt_uuids: list[str],
        directory: Path,
        last_entries: Mapping[str, str] | None = None,
    ) -> list[TurnText]:
        """Return recorded assistant text and thinking blocks for `prompt_uuids`.

        Args:
            session_id: Conversation UUID.
            prompt_uuids: Prompt ids of turns to extract.
            directory: Project directory.
            last_entries: Optional unused mapping.

        Returns:
            List of `TurnText` records, oldest first.
        """
        return self._store().turn_texts(session_id, prompt_uuids, directory, last_entries)

    def normalize_id(self, session_id: str) -> str:
        """Validate and canonicalize a Pydantic AI conversation UUID.

        Args:
            session_id: Raw conversation id string.

        Returns:
            Canonical lowercase UUID string.

        Raises:
            ValueError: If `session_id` is not a valid UUID.
        """
        return normalize_id(session_id)
