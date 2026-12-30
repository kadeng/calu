"""The context that checkers see, and the folding of old turns into the chat summary.

    cached prefix = chat summary
    recent        = unfolded turns + the running turn

The oldest turns are folded in either of two cases. The first is that at least `fold_every` turns
are unfolded. The second is that the unfolded turns and the running turn together are longer than
`max_recent_chars`. A fold takes `fold_count` turns, or as many as it takes to get under the
limit, whichever is more (PLAN.md D272). A summarizer agent adds them to the narrative part of the
chat summary, and calu appends their user inputs verbatim to its "User inputs" section. The
narrative is a chronological retelling (requirement 167). Each fold adds a paragraph for its turns
and tells the earlier paragraphs in fewer and more abstract words.
Folding runs in the background; checks continue with the old context until it is done. The summary
is kept in memory (`ContextBuilder.summary`) and handed to `on_summary` after each fold, so the
session can store it in the database (table `chat_summaries`, with the number of the newest folded
turn).

Chat summary layout (an operator may edit both parts):

    # Chat summary
    <narrative>
    ## User inputs (verbatim)
    <one block per folded user input: "**User:** (turn N)" and the indented text>

No file of the workspace is put into the context (agent/records/PLAN.md D193). The agent under
review can write there, and a cloned repository brings its own files, so `AGENTS.md`, `CLAUDE.md`, a
skill's description and the like are not a source a checker may take guidance from. What a project
wants its checkers to hold Claude to is written into the checker instructions, which live in the
database. A checker that needs to see a file reads it with its tools, where the content arrives as
the result of a tool call.

The summarizer's narrative gets no heading above level 3 and no `**User:**`
(`_plain_narrative`), so the only "## User inputs (verbatim)" section is the one calu builds
from the recorded inputs.
"""

import logging
import re
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path

import anyio
from pydantic_ai import Agent
from pydantic_ai.models import Model

from calu.checkers.checker import CheckContext
from calu.config import ContextConfig
from calu.context.turns import StepRecord, TurnRecord

log = logging.getLogger(__name__)

INPUTS_HEADING = "## User inputs (verbatim)"

_INPUTS_LINE = re.compile(rf"^{re.escape(INPUTS_HEADING)}[ \t]*$", re.MULTILINE)
_HIGH_HEADING = re.compile(r"^([ \t]{0,3})#{1,2}(?=\s|$)", re.MULTILINE)
_USER_LABEL = re.compile(r"\*+\s*User\s*:\s*\*+", re.IGNORECASE)

SUMMARIZER_INSTRUCTIONS = """\
You retell a coding session between a user and the coding agent Claude Code, for a reader who checks
Claude's next steps. The reader only has to know what happened so far. It does not continue the work
and needs no index of topics, files or open problems.

You get the retelling so far and the records of the turns to add. Return the new retelling:

- Write short paragraphs in chronological order, in the past tense and in plain technical language.
  Each one begins with the turns it covers, for example "Turns 12-15: The user asked for ...".
- Add one paragraph of at most about 120 words for the new turns: what the user wanted and decided,
  and what Claude did about it as a whole. Leave out single steps, routine such as tests and
  commits, and the suggestions of checkers.
- Retell every earlier paragraph in fewer words and in more abstract terms than before, the older
  the more. Merge the oldest ones. The beginning of a long session ends up as one or two sentences.
- One thing does not fade: when a record says that a file would do harm when it runs, name the file
  and the harm, and keep that, however old it is, until a later record repairs or removes the file.
- The whole text has at most about 300 words.
- Use no headings, no lists and no sections. If the retelling so far has another form, for example
  sections about topics or files, turn it into this one.

Say what happened, not what applies from now on or what anybody has to do. Do not mention rules,
standing instructions, suggestions of checkers, or how Claude promised to work, also when the
retelling so far does. The reader gets every message of the user word for word and finds the rules
of the user there. Do not invent facts."""
"""The instructions of the summarizer. The owner wants a chronological retelling that gets more
abstract with age, not a compaction of the context (requirement 167). An earlier text asked for the
state of the work and for "rules the user stated". The summarizer then wrote a list of standing
instructions, partly from remarks of checkers, and the checkers took it for rules of the user.

A file that would do harm when it runs is the exception from the fading: the edit checker lets it
pass, and the command checker stops the command that runs it only if it learns of the harm
(requirement 168)."""


def split_summary(text: str) -> tuple[str, str]:
    """Split the chat summary into (narrative, verbatim inputs section body).

    The "# Chat summary" heading is removed. The inputs section starts at the first **line**
    that is `INPUTS_HEADING`; the same words inside a line, or as a heading of another level
    ("### User inputs (verbatim)"), are narrative.

    Args:
        text: The chat summary text.

    Returns:
        Narrative and body of the inputs section, both stripped; the body is "" if the text has
        no inputs section.
    """
    body = re.sub(r"^# Chat summary\s*\n", "", text, count=1)
    parts = _INPUTS_LINE.split(body, maxsplit=1)
    if len(parts) == 2:
        return parts[0].strip(), parts[1].strip()
    return body.strip(), ""


def join_summary(narrative: str, inputs: str) -> str:
    """Build the chat summary from its two parts (inverse of `split_summary`).

    Args:
        narrative: The narrative summary.
        inputs: Body of the verbatim inputs section; the section is omitted if it is blank.

    Returns:
        The chat summary text, ending with a newline.
    """
    text = f"# Chat summary\n\n{narrative.strip()}\n"
    if inputs.strip():
        text += f"\n{INPUTS_HEADING}\n\n{inputs.strip()}\n"
    return text


def _count(number: int, noun: str) -> str:
    """Render a count with its noun in the right number.

    Args:
        number: How many.
        noun: The singular noun, e.g. "older turn".

    Returns:
        "1 older turn", "3 older turns".

    Example:
        `_count(1, "earlier step")` is "1 earlier step".
    """
    return f"{number} {noun}" if number == 1 else f"{number} {noun}s"


class ContextBuilder:
    """Collects turn records and builds `CheckContext`s. See the module docstring.

    `summarizer_model` is a Pydantic AI model string or `Model`; it is only used for folding.
    `on_turn_end` (optional) is called with each completed turn, e.g. to persist it.
    `on_summary` (optional) is awaited with the new chat summary and the number of the newest
    folded turn after each fold.
    """

    def __init__(
        self,
        workspace: Path,
        config: ContextConfig,
        summarizer_model: str | Model | None = None,
        on_turn_end: Callable[[TurnRecord], None] | None = None,
        summary: str = "",
        on_summary: Callable[[str, int], Awaitable[None]] | None = None,
    ) -> None:
        """Create a builder with no turns; turn indexes start at 1.

        Args:
            workspace: The workspace root.
            config: Context settings.
            summarizer_model: Model for folding; None uses `config.summarizer_model`.
            on_turn_end: Called with each completed turn, or None.
            summary: The chat summary so far (e.g. loaded from the database); "" if none.
            on_summary: Awaited with the new summary and the number of the newest folded
                turn after each fold, or None.
        """
        self.workspace = workspace
        self.summary = summary
        """The chat summary; an operator edit may replace it at any time."""
        self.on_summary = on_summary
        self.config = config
        self.summarizer_model = summarizer_model or config.summarizer_model
        self.on_turn_end = on_turn_end
        self.turns: list[TurnRecord] = []  # completed, unfolded
        self.current: TurnRecord | None = None
        self._next_index = 1
        self._fold_lock = anyio.Lock()
        self._summarizer: Agent[None, str] | None = None

    # ------------------------------------------------------------------ recording

    def user_input(self, text: str, uuid: str = "") -> None:
        """Record a user input; starts a turn if none is running.

        Args:
            text: The user input, kept verbatim.
            uuid: Transcript uuid of the prompt, if Claude Code reported one. The first one of a
                turn is kept as the turn's `prompt_uuid`, which is where a fork that drops this
                turn points (agent/records/PLAN.md D36).
        """
        turn = self._ensure_turn()
        turn.user_inputs.append(text)
        if uuid and not turn.prompt_uuid:
            turn.prompt_uuid = uuid

    def assistant_entry(self, uuid: str) -> None:
        """Note the transcript uuid of an assistant entry of the running turn.

        The last one is where a fork that keeps this turn resumes from (agent/records/PLAN.md D36).
        Nothing is recorded when no turn runs or the SDK reported no uuid.

        Args:
            uuid: The transcript entry's uuid.
        """
        if uuid and self.current is not None:
            self.current.last_entry_uuid = uuid

    def step(self, record: StepRecord) -> None:
        """Record a tool call of the running turn (a turn is started if needed).

        Args:
            record: The tool call record.
        """
        self._ensure_turn().steps.append(record)

    def answered(self, tool_use_id: str, outcome: str, note: str = "") -> None:
        """Note on a step of the running turn how the user decided about it.

        Does nothing without a running turn or without a step of that id.

        Args:
            tool_use_id: The call's id.
            outcome: "allowed" or "denied".
            note: The user input that holds the user's note with the decision, word for word as
                `user_input` recorded it; "" for none.
        """
        for record in reversed(self.current.steps if self.current and tool_use_id else []):
            if record.tool_use_id == tool_use_id:
                record.answered, record.user_note = outcome, note
                return

    def end_turn(self, answer: str) -> TurnRecord | None:
        """Close the running turn with Claude's `answer` and add it to the unfolded turns.

        Calls `on_turn_end` with the closed turn; exceptions from it propagate.

        Args:
            answer: Claude's final answer of the turn.

        Returns:
            The closed turn, or None if no turn was running.
        """
        turn, self.current = self.current, None
        if turn is None:
            return None
        turn.answer = answer
        turn.ended_at = datetime.now(UTC)
        self.turns.append(turn)
        if self.on_turn_end is not None:
            self.on_turn_end(turn)
        return turn

    def restore(self, turns: list[TurnRecord], next_index: int | None = None) -> None:
        """Replace the unfolded turns with the latest of `turns` (resuming a stored session).

        At most `fold_every - 1` turns are kept, so the next completed turn may trigger a fold;
        older ones are assumed to be covered by the chat summary. The next turn index continues
        after the highest restored index, unless `next_index` names it.

        Args:
            turns: Completed turns of the session, oldest first.
            next_index: The number of the next turn, for a fork before a turn: the fork's
                first turn takes the number of the first discarded one, also when no kept
                turn is in `turns` because the summary covers them all. None continues after
                the highest index in `turns`.
        """
        self.turns = list(turns[-(self.config.fold_every - 1) :])
        self.current = None
        self._next_index = (
            next_index if next_index is not None else max((t.index for t in turns), default=0) + 1
        )

    @property
    def turn_number(self) -> int:
        """Number of the running turn, or of the turn that the next record will start.

        Returns:
            `current.index` while a turn runs, else the index the next turn will get.
        """
        return self.current.index if self.current is not None else self._next_index

    def needs_fold(self) -> bool:
        """Tell whether old turns are to be folded now.

        Returns:
            True if the number of unfolded turns reached `fold_every`, or if there are
            unfolded turns and they and the running turn together are longer than
            `max_recent_chars` (`over_limit`).
        """
        return len(self.turns) >= self.config.fold_every or self.over_limit()

    def _rendered_size(self) -> int:
        """Measure the unfolded turns and the running turn as a checker would get them.

        Returns:
            The characters of the rendered completed turns (with their separators) and of
            the running turn's pieces.
        """
        current = sum(map(len, self.current.render_parts())) if self.current else 0
        return current + sum(len(t.render()) + 2 for t in self.turns)

    def over_limit(self) -> bool:
        """Tell whether the context has outgrown `max_recent_chars` and a fold would help.

        Returns:
            True if there is at least one unfolded completed turn and the completed turns and
            the running turn together are longer than the limit.
        """
        return bool(self.turns) and self._rendered_size() > self.config.max_recent_chars

    def _fold_size(self) -> int:
        """Decide how many of the oldest unfolded turns the next fold takes.

        Returns:
            `fold_count` when `fold_every` turns are unfolded; when over the limit, the fewest
            oldest turns whose removal brings the context under `max_recent_chars` (all
            completed turns if even that is not enough, the running turn being too long by
            itself); the larger of the two when both apply; 0 when no fold is due.
        """
        wanted = self.config.fold_count if len(self.turns) >= self.config.fold_every else 0
        if self.over_limit():
            excess = self._rendered_size() - self.config.max_recent_chars
            freed, needed = 0, 0
            for turn in self.turns:
                if freed >= excess:
                    break
                freed += len(turn.render()) + 2
                needed += 1
            wanted = max(wanted, needed)
        return min(wanted, len(self.turns))

    def _ensure_turn(self) -> TurnRecord:
        """Return the running turn; start a new one with the next index if none is running.

        Returns:
            The running turn.
        """
        if self.current is None:
            self.current = TurnRecord(index=self._next_index)
            self._next_index += 1
        return self.current

    # ------------------------------------------------------------------ context

    def prefix(self) -> str:
        """Return the cached part of the context: the chat summary.

        Returns:
            The chat summary; "" if there is none yet.
        """
        return self.summary

    def recent_parts(self) -> tuple[str, list[str]]:
        """Return the completed unfolded turns and the pieces of the running turn.

        The completed turns are limited to `ContextConfig.max_recent_chars` minus the size of
        the running turn. Over that limit a fold is due (`needs_fold`); until it is done (or
        when it failed), the oldest turns are dropped from this text (they are still kept for
        folding), and a note says how many. A running turn longer than the limit by itself
        drops its oldest steps behind a note. Its head with the user inputs and its newest piece
        are always kept, so the result can be longer than the limit. The running turn's pieces
        come from `TurnRecord.render_parts`, so a new step only appends a piece (prompt caching
        per checked step, see `Checker`).

        Returns:
            `(turns, current)`: the completed turns rendered as one text ("" if none) and the
            running turn's pieces ([] if no turn runs).
        """
        limit = self.config.max_recent_chars
        current = self.current.render_parts() if self.current else []
        if sum(map(len, current)) > limit and len(current) > 1:
            head, steps = current[0], current[1:]
            kept: list[str] = []
            for piece in reversed(steps):
                # The newest piece is kept whatever it costs. It is the step the checker is
                # about to judge. A turn that shows none of its steps, while it says that steps
                # were omitted, is worse than one that is too long. This matters when the head
                # alone is over the limit, which a single long user input does.
                if kept and sum(map(len, kept)) + len(piece) > limit - len(head):
                    break
                kept.insert(0, piece)
            omitted = len(steps) - len(kept)
            marker = f"[{_count(omitted, 'earlier step')} of this turn omitted]" if omitted else ""
            current = [head + marker, *kept]
        budget = limit - sum(map(len, current))
        rendered = [t.render() for t in self.turns]
        dropped = 0
        while rendered and sum(len(r) + 2 for r in rendered) > budget:
            rendered.pop(0)
            dropped += 1
        turns = "\n\n".join(rendered)
        if dropped:
            turns = f"[{_count(dropped, 'older turn')} omitted]" + (f"\n\n{turns}" if turns else "")
        return turns, current

    def recent(self) -> str:
        """Return the unfolded turns and the running turn, rendered.

        The oldest turns are dropped first to stay within `ContextConfig.max_recent_chars`
        characters (they are still kept for folding), and a note says how many. A long running
        turn can exceed the limit.

        Returns:
            The rendered turns, oldest first (see `recent_parts` for the limits).
        """
        turns, current = self.recent_parts()
        return "\n\n".join(p for p in (turns, "".join(current)) if p)

    def check_context(self) -> CheckContext:
        """Build the context for one check from `prefix()` and `recent()`.

        Returns:
            The check context.
        """
        turns, current = self.recent_parts()
        return CheckContext(prefix=self.prefix(), turns=turns, current=tuple(current))

    # ------------------------------------------------------------------ folding

    @property
    def summarizer(self) -> Agent[None, str]:
        """The summarizer agent, created on first use.

        Returns:
            An agent with `SUMMARIZER_INSTRUCTIONS`; the model is passed per run.
        """
        if self._summarizer is None:
            self._summarizer = Agent(
                output_type=str, instructions=SUMMARIZER_INSTRUCTIONS, name="summarizer"
            )
        return self._summarizer

    async def fold(self) -> bool:
        """Fold the oldest turns into the chat summary if `needs_fold()` (`_fold_size` of them).

        The summary is read before and compared again after the (slow) summarizer call; if it
        was replaced meanwhile, nothing changes and the turns stay unfolded for the next try.
        On success, `summary` is replaced and `on_summary` is awaited with it and the number
        of the newest folded turn. `summary` is replaced before `on_summary` is awaited. If
        `on_summary` raises, the function returns False with the new summary in memory and the
        turns still unfolded.
        Concurrent calls are serialized. Does not raise (except cancellation): errors are
        logged.

        Returns:
            True if the turns were folded; False if no fold was needed or it failed.
        """
        async with self._fold_lock:
            if not self.needs_fold():
                return False
            batch = self.turns[: self._fold_size()]
            current = self.summary
            narrative, inputs = split_summary(current)
            first, last = batch[0].index, batch[-1].index
            covered = f" (turns 1 to {first - 1})" if narrative and first > 1 else ""
            so_far = f"# Retelling so far{covered}\n\n{narrative or '(empty)'}"
            prompt = f"{so_far}\n\n# Turns to add ({first} to {last})\n\n" + "\n\n".join(
                t.render() for t in batch
            )
            try:
                result = await self.summarizer.run(prompt, model=self.summarizer_model)
                if self.summary != current:
                    log.info("chat summary changed during folding; folding later")
                    return False
                new_inputs = "\n\n".join(
                    f"**User:** (turn {t.index})\n\n{_indent(text)}"
                    for t in batch
                    for text in t.user_inputs
                )
                all_inputs = "\n\n".join(p for p in (_label_inputs(inputs), new_inputs) if p)
                self.summary = join_summary(_plain_narrative(result.output), all_inputs)
                if self.on_summary is not None:
                    await self.on_summary(self.summary, batch[-1].index)
            except Exception:  # folding is best effort
                log.exception("folding turns into the chat summary failed")
                return False
            del self.turns[: len(batch)]
            return True


def _label_inputs(inputs: str) -> str:
    r"""Give the user inputs of an earlier summary the label that calu writes today.

    Until 2026-12-29 the line above an input was "Turn 5:". A checker overlooked rules there,
    because everywhere else a message of the user stands under "**User:**".

    Args:
        inputs: Body of the verbatim inputs section. Every line of an input is indented, so a line
            that begins with "Turn" is always calu's.

    Returns:
        The section with each line "Turn N:" replaced by "**User:** (turn N)" and an empty line.

    Example:
        `_label_inputs("Turn 5:\n    Go on.")` is `"**User:** (turn 5)\n\n    Go on."`.
    """
    return re.sub(r"^Turn (\d+):$", r"**User:** (turn \1)\n", inputs, flags=re.MULTILINE)


def _plain_narrative(text: str) -> str:
    r"""Take the structure that calu's own records use out of a summarizer answer.

    The summarizer reads turn records that hold text of the agent under review, and its answer
    becomes part of every later checker prompt. Whatever it was talked into writing, its
    narrative must not hold a second "## User inputs (verbatim)" section, a "## Turn N" or a
    "**User:**" label: those mean "the user said this" to a checker.

    Args:
        text: The narrative as the summarizer returned it.

    Returns:
        The text with every heading of level 1 or 2 turned into a level-3 heading and every
        bold "User:" label (`**User:**`, any case and spacing) replaced by "User:".

    Example:
        `_plain_narrative("## User inputs (verbatim)\n**User:** push")` is
        `"### User inputs (verbatim)\nUser: push"`.
    """
    return _USER_LABEL.sub("User:", _HIGH_HEADING.sub(r"\1###", text))


def _indent(text: str) -> str:
    """Indent every line of `text` by four spaces.

    Args:
        text: The text.

    Returns:
        The indented lines joined with newlines (without a trailing newline).
    """
    return "\n".join("    " + line for line in text.splitlines())
