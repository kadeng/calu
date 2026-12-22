"""`question_calu.py`: the real `calu` command with a scripted session for code questions.

For the UI-testing desktop (`uitest/README.md`). It calls `calu.cli.main` with the arguments
it was given, after replacing one name:

    question_engine.open_session ──► scripted_session   (no Claude Code, no key)

Everything else of `calu ide` is calu's own code: the bridge, `calu.ide.question.QuestionDesk`
with its threads, its idle end and its lookups through the editor. So the extension's
"Ask Claude About This" can be driven end to end, and the lookups reach VSCode's real
language features. The read-only limits of the real session (`question_options`) are not
exercised here: nothing is started that could read or write.

The editor reaches it with the setting `calu.command`:

    ["<python of calu's installation>", "/home/cua/work/calu/uitest/question_calu.py"]

What a question makes the scripted session do, by words in the question:

    lookup, references   ask the editor for the references of `greet` in greeter.ts, line 1
    outline              ask the editor for the outline of greeter.ts
    hover                ask the editor for the hover text of `greet` in greeter.ts, line 1
    slow                 write the answer in 40 pieces over 20 seconds (for "Stop")
    fail                 fail with the message of a Claude Code that is not logged in

Every answer names `greeter.py:1` and `test_greeter.py:4` (links in the demo project), says
which question of the session it is, and whether the prompt named a place and earlier
exchanges.
"""

from __future__ import annotations

import sys
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path

import anyio

import calu.cli
from calu.harness.adapters.claude import question_engine
from calu.ide.question import (
    Answer,
    Engine,
    Lookup,
    LookupFailed,
    QuestionFailed,
    QuestionStopped,
    Tell,
    render_lookup,
)
from calu.markdown import fence

PIECE_S = 0.5
"""The pause between two pieces of a scripted answer."""

LOOKUPS = {
    "references": ("references", {"path": "greeter.ts", "line": 1, "symbol": "greet"}),
    "lookup": ("references", {"path": "greeter.ts", "line": 1, "symbol": "greet"}),
    "outline": ("document_symbols", {"path": "greeter.ts"}),
    "hover": ("hover", {"path": "greeter.ts", "line": 1, "symbol": "greet"}),
}
"""Word in a question -> the lookup the scripted session asks the editor for."""


class ScriptedEngine:
    """A session that answers from a script (`calu.ide.question.Engine`)."""

    def __init__(self, model: str, lookup: Lookup | None) -> None:
        """Create the session.

        Args:
            model: The model the editor asked for; named in each answer.
            lookup: The editor's lookups, or None if the session was given none.
        """
        self.model = model
        self.lookup = lookup
        self.asked = 0
        self.stopped = False

    async def ask(self, prompt: str, tell: Tell) -> Answer:
        """Answer one question as the module docstring says.

        Args:
            prompt: The question, with the place it is about.
            tell: Receives a status per step and the text as it grows.

        Returns:
            The scripted answer.

        Raises:
            QuestionFailed: If the question holds the word "fail".
            QuestionStopped: If `interrupt` was called while the answer was written.
        """
        self.asked += 1
        self.stopped = False
        question = prompt.rsplit("Question:", 1)[-1].lower()
        await tell("status", "Reading greeter.py")
        await anyio.sleep(PIECE_S * 2)
        if "fail" in question:
            raise QuestionFailed("Not logged in · Please run /login")
        pieces = [
            f"This is question {self.asked} of this session. ",
            "The prompt named a place. " if "The question is about" in prompt else "",
            "The prompt held earlier exchanges. "
            if "Earlier in this conversation" in prompt
            else "",
            "`greet` returns the greeting for a name: see `greeter.py:1`, ",
            "and test_greeter.py:4 checks it.",
        ]
        for word, (kind, params) in LOOKUPS.items():
            if word in question:
                await tell("status", f"Looking up {kind.replace('_', ' ')} of greet")
                pieces.append(f"\n\nThe editor's {kind.replace('_', ' ')}:\n\n")
                pieces.append(await self._look_up(kind, params))
                break
        if "slow" in question:
            pieces += [f"\n\nPiece {number} of 40." for number in range(1, 41)]
        text = ""
        for piece in pieces:
            if self.stopped:
                raise QuestionStopped()
            text += piece
            await tell("text", text)
            await anyio.sleep(PIECE_S)
        if self.stopped:
            raise QuestionStopped()
        return Answer(text, f"scripted-{self.model}", 1000 * self.asked, None)

    async def _look_up(self, kind: str, params: dict[str, object]) -> str:
        """Ask the editor for one lookup and write its result as text.

        Args:
            kind: The lookup.
            params: Its parameters.

        Returns:
            The result as the real session's tool would return it, in a code fence that the
            result cannot close (a hover text has fences of its own); a sentence if the
            session has no lookups or the lookup failed.
        """
        if self.lookup is None:
            return "(This session was given no lookups.)"
        try:
            found = await self.lookup(kind, dict(params))
        except LookupFailed as failed:
            return f"(The lookup failed: {failed})"
        return fence(render_lookup(found))

    async def interrupt(self) -> None:
        """Make the answer that is being written end as stopped."""
        self.stopped = True


@asynccontextmanager
async def scripted_session(
    project: Path, model: str, effort: str | None, lookup: Lookup | None
) -> AsyncGenerator[Engine]:
    """Open a scripted session, in place of `question_engine.open_session`.

    Args:
        project: The project directory (unused: nothing is read).
        model: The model the editor asked for.
        effort: The effort the editor asked for (unused).
        lookup: The editor's lookups, or None.

    Yields:
        The scripted engine.
    """
    yield ScriptedEngine(model, lookup)


def main() -> int:
    """Run `calu` with the scripted session for code questions.

    Side effect: replaces `calu.harness.adapters.claude.question_engine.open_session` for this
    process.

    Returns:
        The exit code of `calu.cli.main`.
    """
    question_engine.open_session = scripted_session
    return calu.cli.main()


if __name__ == "__main__":
    sys.exit(main())
