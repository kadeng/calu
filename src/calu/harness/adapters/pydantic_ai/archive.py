"""`ConversationArchive` over the files of calu's Pydantic AI coding harness."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from calu.harness.api.conversations import Transcript, TurnText
from calu.harness.pydantic_ai.storage import ConversationStore


class PydanticAiArchive:
    """Reads `ConversationStore`; never imports `pydantic_ai`."""

    def __init__(self, root: Path | None = None) -> None:
        """Create an archive.

        Args:
            root: Directory of the conversations; None uses the default one, looked up at
                every call.
        """
        self._root = root

    def list_conversations(self, directory: Path, limit: int | None = None) -> list[Transcript]:
        """List stored conversations for `directory`, newest first.

        Args:
            directory: Project directory.
            limit: Maximum number of conversations to return, or None for all.

        Returns:
            Matching conversations, newest first.
        """
        return ConversationStore(self._root).list_conversations(directory, limit)

    def user_inputs(self, session_id: str, directory: Path) -> list[str]:
        """Return what the user wrote to start the turns of a conversation.

        Args:
            session_id: Conversation id.
            directory: Unused; the id alone names the conversation.

        Returns:
            The messages, oldest first, or [] if there is no such conversation.
        """
        _ = directory
        return ConversationStore(self._root).user_inputs(session_id)

    def turn_texts(
        self,
        session_id: str,
        prompt_uuids: list[str],
        directory: Path,
        last_entries: Mapping[str, str] | None = None,
    ) -> list[TurnText]:
        """Return assistant text and thinking blocks for the requested turns.

        Args:
            session_id: Conversation id.
            prompt_uuids: Prompt ids of the turns to extract.
            directory: Unused.
            last_entries: Unused.

        Returns:
            Extracted `TurnText` items, oldest first.
        """
        _ = (directory, last_entries)
        return ConversationStore(self._root).turn_texts(session_id, prompt_uuids)
