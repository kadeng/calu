"""The status bar of a session: a side question asked on a schedule (the owner, 2026-12-01).

A client switches it on with `statusbar.set`, the text after `/statusbar` (`parse`). While it is
on, the session asks the agent a side question (`/btw`, `Runner.side_question`)
every N interactions or every N seconds. The question is a fixed basic instruction followed by
the user's own instructions (`status_prompt`). Each answer goes to every client as
`statusbar.update`.

    interaction (`counts`) ──► note() ──► N reached? ──► wake the loop ──► update
    time mode: the loop wakes every N seconds ──────────────────────────► update, if there is
                                                                           something to report
    an update ──► side question ──► statusbar.update to every client
                                └─► fails: a log line; the schedule goes on

Rules of the schedule (`Statusbar`):

- At most one update runs at a time. A scheduled update that falls due while one runs is
  skipped, not queued.
- No update while no session runs (states "starting", "stopped", "failed").
- No scheduled update while the session is "idle" with no interaction since the last update
  began.
- Switching it on, or changing it while it is on, asks for one update at once, also while the
  session is idle; while no session runs, that update is dropped. If another update runs, it
  starts when that one has ended.

A side question never enters the conversation: Claude does not see the question or the answer,
no turn starts, nothing is recorded, and the checkers never see it (`Session.ask_side`). The
scheduled questions take the same path, so the same holds for them.

Cost: each update is one model call of the session's model over the whole conversation. Mostly,
that input is read from the provider's prompt cache. The answer is a few lines.
"""

import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime

import anyio

from calu.protocol.messages import (
    AssistantText,
    AssistantThinking,
    Event,
    Log,
    State,
    StatusbarInfo,
    StatusbarUpdate,
    ToolUse,
    UserInput,
)

log = logging.getLogger(__name__)

DEFAULT_EVERY = 10
"""Interactions between two updates when the user named no interval."""

MIN_EVERY = 3
"""The fewest interactions between two updates the user can choose."""

MAX_EVERY = 1000
"""The most interactions between two updates the user can choose."""

MIN_SECONDS = 30
"""The shortest time between two updates the user can choose, in seconds."""

MAX_SECONDS = 24 * 60 * 60
"""The longest time between two updates the user can choose, in seconds (a day)."""

MAX_INSTRUCTIONS = 2000
"""The longest custom instructions, in characters."""

MAX_TEXT = 4000
"""The longest status text passed to the clients, in characters; a longer answer is cut."""

BASIC_INSTRUCTIONS = (
    "Status update for the user's status bar: at most {lines} short lines of plain text. "
    "No Markdown, no lists, no headings, no questions."
)
"""The fixed form of every status update; `{lines}` is the number of lines the status bar
shows (`status_prompt`). What the status says comes after it: the user's instructions, or
`DEFAULT_INSTRUCTIONS`."""

DEFAULT_INSTRUCTIONS = (
    "Write three lines, in this order:\n"
    "Done: the task or tasks you completed last.\n"
    "Now: the work in progress.\n"
    "For you: what needs the user's attention. If nothing does, write instead "
    "Next: your next step."
)
"""The instructions for what a status says while the user gives none of their own. The
user's instructions replace it (requirement 84). It asks for the last completed task, the
ongoing work, and what needs the user's attention, or else the next step."""

FEWER_LINES = 'Only {lines} line(s) fit: put the three parts on them, separated by " · ".'
"""Added to `DEFAULT_INSTRUCTIONS` when the status bar shows fewer than three lines."""

NO_SESSION: frozenset[State] = frozenset({"starting", "stopped", "failed"})
"""States in which no update is asked: no Claude session takes a side question."""


class StatusbarError(ValueError):
    """The text after `/statusbar` is not a valid form; the message says why."""


@dataclass(frozen=True)
class StatusbarSettings:
    """What the user chose: on or off, the interval, the custom instructions.

    Exactly one of `every` and `every_seconds` is set.
    """

    enabled: bool = False
    every: int | None = DEFAULT_EVERY
    """Interactions between two updates; None when the interval is a time."""
    every_seconds: int | None = None
    """Seconds between two updates; None when the interval is a count."""
    instructions: str = ""
    """The user's own instructions; "" for the basic instruction alone."""


_INTERVAL = re.compile(r"(\d+)([ms]?)", re.IGNORECASE)


def parse(command: str, current: StatusbarSettings) -> StatusbarSettings:
    """Apply the text after `/statusbar` to the current settings.

    The forms:

    - "" (only whitespace): the current settings, unchanged.
    - "off" / "on" (alone, any case): switched off / on; interval and instructions kept.
    - "<N> <text>": on, every N interactions.
    - "<N>m <text>" / "<N>s <text>": on, every N minutes / seconds.
    - "<text>" (not starting with such a number): on, with `text` as the instructions; the
      interval kept.

    A form with a number and no text keeps the current instructions.

    Args:
        command: The text after `/statusbar`.
        current: The settings before the command.

    Returns:
        The new settings.

    Raises:
        StatusbarError: If the interval is outside `MIN_EVERY`..`MAX_EVERY` interactions or
            `MIN_SECONDS`..`MAX_SECONDS` seconds, or the instructions are longer than
            `MAX_INSTRUCTIONS` characters.
    """
    text = command.strip()
    if not text:
        return current
    parts = text.split(maxsplit=1)
    word = parts[0].lower()
    rest = parts[1].strip() if len(parts) > 1 else ""
    if word in ("on", "off") and not rest:
        return replace(current, enabled=word == "on")
    match = _INTERVAL.fullmatch(word)
    if match is None:
        return replace(current, enabled=True, instructions=_instructions(text))
    number, unit = int(match[1]), match[2].lower()
    instructions = _instructions(rest) if rest else current.instructions
    if not unit:
        if not MIN_EVERY <= number <= MAX_EVERY:
            raise StatusbarError(
                f"the interval must be {MIN_EVERY} to {MAX_EVERY} interactions, not {number}"
            )
        return StatusbarSettings(True, number, None, instructions)
    seconds = number * 60 if unit == "m" else number
    if not MIN_SECONDS <= seconds <= MAX_SECONDS:
        raise StatusbarError(
            f"the interval must be {MIN_SECONDS} seconds to {MAX_SECONDS // 3600} hours, "
            f"not {number}{unit}"
        )
    return StatusbarSettings(True, None, seconds, instructions)


def _instructions(text: str) -> str:
    """Return custom instructions after checking their length.

    Args:
        text: The instructions, stripped.

    Returns:
        `text` unchanged.

    Raises:
        StatusbarError: If `text` is longer than `MAX_INSTRUCTIONS` characters.
    """
    if len(text) > MAX_INSTRUCTIONS:
        raise StatusbarError(f"the instructions are longer than {MAX_INSTRUCTIONS} characters")
    return text


def status_prompt(instructions: str, lines: int) -> str:
    """Build the side question of one status update.

    Args:
        instructions: The user's own instructions; "" for none.
        lines: How many lines the status bar shows; the question asks for at most that many.

    Returns:
        The question. It starts with `BASIC_INSTRUCTIONS`, filled in with `lines`. Then it
        says what the status holds: the user's instructions if there are any, since they
        replace the default. Without them it is `DEFAULT_INSTRUCTIONS`, with `FEWER_LINES`
        when fewer than three lines fit.
    """
    basic = BASIC_INSTRUCTIONS.format(lines=lines)
    if not instructions:
        default = DEFAULT_INSTRUCTIONS
        if lines < 3:
            default += " " + FEWER_LINES.format(lines=lines)
        return f"{basic}\n\n{default}"
    return f"{basic}\n\nThe user's own instructions for the status:\n{instructions}"


def counts(event: Event) -> bool:
    """Tell whether an event of the session is an interaction for the schedule.

    Interactions are the completed blocks of the conversation, of the main agent and of
    subagents: a message to Claude (`user.input`), a text of Claude (`assistant.text`), a
    thinking block (`assistant.thinking`), and a tool call (`tool.use`). Streamed fragments
    (`assistant.delta`), tool results and everything calu adds itself do not count.

    Args:
        event: An event of the runner.

    Returns:
        True for an interaction.
    """
    return isinstance(event, (UserInput, AssistantText, AssistantThinking, ToolUse))


class Statusbar:
    """The status bar of one session: its settings, its newest text, and its schedule.

    It outlives runs, like the pause: the settings and the newest text stay when a run ends,
    and the next run's schedule (`run`) uses them. Nothing is stored in the database.
    """

    def __init__(
        self,
        ask: Callable[[str], Awaitable[str]],
        emit: Callable[[Event], Awaitable[None]],
        state: Callable[[], State],
        lines: Callable[[], int] = lambda: 6,
    ) -> None:
        """Create a session's status bar, switched off.

        Args:
            ask: Asks the agent a side question and returns the answer; raises on failure.
            emit: Sends an event to every client of the session; must not raise.
            state: Returns the session's state now.
            lines: Returns how many lines the status bar shows now (`statusbar.lines`). Each
                update asks for at most that many, and `info` passes the number on.
        """
        self._ask = ask
        self._emit = emit
        self._state = state
        self._lines = lines
        self.settings = StatusbarSettings()
        self._text = ""
        self._at: datetime | None = None
        self._new = 0
        """Interactions since the last update began."""
        self._forced = False
        """Whether one update was asked for at once (switched on or changed)."""
        self._updating = False
        self._next_due: float | None = None
        """`anyio.current_time()` of the next time slot; None in count mode."""
        self._failures = 0
        """Failed updates in a row."""
        self._wake: anyio.Event | None = None

    def info(self) -> StatusbarInfo:
        """Describe the status bar for the snapshot and the clients.

        Returns:
            The settings, the newest text, when it arrived, and the number of lines to show.
        """
        return StatusbarInfo(
            enabled=self.settings.enabled,
            every=self.settings.every,
            every_seconds=self.settings.every_seconds,
            instructions=self.settings.instructions,
            text=self._text,
            at=self._at,
            lines=self._lines(),
        )

    async def set(self, command: str, client: str) -> StatusbarInfo:
        """Change the settings by the text after `/statusbar` (`statusbar.set`).

        Side effects, unless `command` is empty: emits `statusbar.update` and a `log` line. If
        the status bar is on afterwards, one update is asked for at once (it starts after an
        update that is running), and a time interval starts counting from now.

        Args:
            command: The text after `/statusbar` (see `parse`).
            client: Who asked, for the log line.

        Returns:
            The status bar as it is now.

        Raises:
            StatusbarError: If `command` is not a valid form (see `parse`).
        """
        if not command.strip():
            return self.info()
        self.settings = settings = parse(command, self.settings)
        if settings.enabled:
            self._forced = True
            if settings.every_seconds is not None:
                self._next_due = anyio.current_time() + settings.every_seconds
            else:
                self._next_due = None
            self._poke()
        info = self.info()
        await self._emit(StatusbarUpdate(**info.model_dump()))
        await self._emit(Log(level="info", message=f"{client} {_describe(settings)}"))
        return info

    def note(self, event: Event) -> None:
        """Count an event of the session if it is an interaction (`counts`).

        When the count reaches the interval, the schedule is woken. While an update runs, a
        count that reaches the interval starts again from 0: that update is skipped.

        Args:
            event: An event of the runner.
        """
        if not counts(event):
            return
        self._new += 1
        every = self.settings.every
        if not self.settings.enabled or every is None or self._new < every:
            return
        if self._updating:
            self._new = 0
        else:
            self._poke()

    async def run(self, done: anyio.Event) -> None:
        """Run the schedule of one session run until `done` is set.

        An update that runs when `done` is set is cancelled.

        Args:
            done: Set when the run ends.
        """
        async with anyio.create_task_group() as tg:
            tg.start_soon(self._loop)
            await done.wait()
            tg.cancel_scope.cancel()

    async def _loop(self) -> None:
        """Wait for the next due update and run it, until cancelled."""
        while True:
            if self._take_due():
                await self._update()
                continue
            wake = self._wake = anyio.Event()
            with anyio.move_on_after(self._wait_s()):
                await wake.wait()

    def _poke(self) -> None:
        """Wake the schedule, if it waits."""
        if self._wake is not None:
            self._wake.set()

    def _wait_s(self) -> float:
        """Return how long the schedule may sleep before it looks again.

        Returns:
            The seconds until the next time slot; infinity in count mode or when switched off.
        """
        if not self.settings.enabled or self._next_due is None:
            return float("inf")
        return max(self._next_due - anyio.current_time(), 0.0)

    def _take_due(self) -> bool:
        """Decide whether an update is due now.

        A time slot that is reached starts the next one, whether it is used or not. An update
        asked for at once while no session runs is dropped.

        Returns:
            True if an update should start now.
        """
        settings = self.settings
        if not settings.enabled:
            return False
        state = self._state()
        live = state not in NO_SESSION
        if self._forced:
            self._forced = False
            if live:
                return True
        if settings.every_seconds is not None:
            now = anyio.current_time()
            if self._next_due is None or now < self._next_due:
                return False
            self._next_due = now + settings.every_seconds
            return live and (state != "idle" or self._new > 0)
        return live and settings.every is not None and self._new >= settings.every

    async def _update(self) -> None:
        """Ask the status question once and send the answer to every client.

        Side effects: on success, keeps the text and emits `statusbar.update`. On failure,
        logs a warning, and emits a `log` warning for the first failure in a row. A time slot
        that passed while the update ran is skipped.
        """
        self._updating = True
        self._new = 0
        try:
            answer = await self._ask(status_prompt(self.settings.instructions, self._lines()))
        except Exception as exc:
            self._failures += 1
            log.warning("the status update failed: %s", exc)
            if self._failures == 1:
                await self._emit(Log(level="warning", message=f"the status update failed: {exc}"))
            return
        finally:
            self._updating = False
            seconds = self.settings.every_seconds
            now = anyio.current_time()
            if seconds is not None and self._next_due is not None and now >= self._next_due:
                self._next_due = now + seconds
        self._failures = 0
        self._text = answer.strip()[:MAX_TEXT]
        self._at = datetime.now(UTC)
        await self._emit(StatusbarUpdate(**self.info().model_dump()))


def _describe(settings: StatusbarSettings) -> str:
    """Say in a few words what the settings do, for the log line.

    Args:
        settings: The settings.

    Returns:
        For example "switched the status bar on: every 10 interactions".
    """
    if not settings.enabled:
        return "switched the status bar off"
    if settings.every_seconds is not None:
        interval = f"every {settings.every_seconds} seconds"
    else:
        interval = f"every {settings.every} interactions"
    custom = ", with custom instructions" if settings.instructions else ""
    return f"switched the status bar on: {interval}{custom}"
