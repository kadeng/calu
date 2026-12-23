"""Goals of calu's own coding agent: it works on, turn after turn, until a condition holds.

    /goal <condition> ──► a turn ──► is the condition met? ──► met or impossible: the goal is over
                             ▲                  │ no
                             └── a note says ◄──┘
                                 what is missing

    /goal          says how it stands
    /goal clear    ends it

The commands are Claude Code's. The agent's own model judges, with a question beside the
conversation (`CodingAgent.side_question` works the same way), because it is the one model for
which the provider has the conversation in its cache. It is told to count only what the
conversation shows.

A goal pauses until the user's next message when the user interrupts, when a turn or the check
fails, when it gets nowhere (`Goal.stuck`), when the session is started again, and when the check
finds that the work waits for a decision of the user: an agent that is told to go on then may do
what the user has not allowed.

This module has the texts and the rules; `CodingAgent` runs the turns and stores the goal.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal, cast

COMMAND = "/goal"
ENDS = frozenset({"clear", "stop", "off", "reset", "none", "cancel"})
"""The words after `/goal` that end a goal, as in Claude Code."""

MAX_CONDITION_CHARS = 4_000
"""How long a condition may be, as in Claude Code."""

MAX_IDLE_TURNS = 3
"""After so many turns in a row without a tool call, the agent only repeats itself."""

MAX_TURNS = 50
"""After so many turns without a message of the user, somebody should look at the work."""

Verdict = Literal["met", "not met", "waiting", "impossible"]

_VERDICT = re.compile(
    r"^[\s#>]*[*_`]*(NOT(?: YET)? MET|MET|WAITING|IMPOSSIBLE)\b[\s:*.-]*", re.MULTILINE
)
"""A verdict at the beginning of a line, also in bold or in a heading. The word elsewhere may mean
the opposite ("The goal is NOT YET MET") or only a part of the goal ("- tests pass: MET"), and so
may an item of a list."""

_START = """
The user has set you a goal:

{condition}

Work until it is met, over several turns if need be. After each turn somebody checks from this
conversation whether it is met, so let it show there: run the test or the command that proves it.
""".strip()

_NOT_MET = """
This is an automatic note, not a message from the user. Your goal is not met yet:

{condition}

What is missing: {reason}

Go on.
""".strip()

_QUESTION = """
This is an automatic check of your goal, not a message from the user. Judge as somebody who did
not do the work. Only what the conversation above shows counts, such as the output of a test, and
not that you said it is done. No tool will run now.

The goal: {condition}

Turns so far: {turns}. Answer with one line that begins with one of these:
MET: what shows that all of the goal is met, or that the point is reached at which the goal itself
says to stop.
NOT MET: what is still missing.
WAITING: what the user has to decide, allow or provide before the work can go on. Also if a call
was refused and only the user can change that.
IMPOSSIBLE: why it cannot be met here, whatever is tried next.
""".strip()


@dataclass
class Goal:
    """A goal and how it stands."""

    condition: str
    turns: int = 0
    """How many turns it has had since the user's last message."""
    idle: int = 0
    """How many of the last ones had no tool call."""
    reason: str = ""
    """What the last check said."""
    paused: bool = False
    """Whether it waits for the user's next message."""

    def user_wrote(self) -> None:
        """Go on after a message of the user, and count the turns anew."""
        self.turns = self.idle = 0
        self.paused = False

    def had_turn(self, *, acted: bool) -> None:
        """Count a turn.

        Args:
            acted: Whether the agent called a tool in it.
        """
        self.turns += 1
        self.idle = 0 if acted else self.idle + 1

    def start(self) -> str:
        """Write what the model reads when the goal is set.

        Returns:
            The text.
        """
        return _START.format(condition=self.condition)

    def question(self) -> str:
        """Write the question whether the goal is met.

        Returns:
            The text.
        """
        return _QUESTION.format(condition=self.condition, turns=self.turns)

    def note(self) -> str:
        """Write what the model reads when the goal is not met.

        Returns:
            The text, with the reason of the last check.
        """
        return _NOT_MET.format(condition=self.condition, reason=self.reason)

    def judge(self, answer: str) -> Verdict:
        """Read the answer to `question`, and keep its reason.

        Args:
            answer: What the model said.

        Returns:
            The first verdict that begins a line, but "met" only if no line begins with another
            one. Without any, the goal is "not met", with the whole answer as the reason.
        """
        found = min(_VERDICT.finditer(answer), key=lambda one: one[1] == "MET", default=None)
        self.reason = answer[found.end() if found else 0 :].strip()
        return cast(Verdict, found[1].lower().replace(" yet", "")) if found else "not met"

    def stuck(self) -> str:
        """Say why the goal should wait for the user although it is not met.

        Returns:
            The reason; "" if the agent should go on.
        """
        if self.idle >= MAX_IDLE_TURNS:
            return f"the last {self.idle} turns did nothing but talk"
        if self.turns >= MAX_TURNS:
            return f"it has had {self.turns} turns since your last message"
        return ""

    def status(self) -> str:
        """Tell the user how the goal stands.

        Returns:
            The text.
        """
        state = "paused until your next message" if self.paused else "open"
        last = f"\n\nThe last check said: {self.reason}" if self.reason else ""
        return f"The goal is {state} (turns so far: {self.turns}):\n\n{self.condition}{last}"


def goal_command(text: str) -> str | None:
    """Read a `/goal` command.

    Args:
        text: What the user typed.

    Returns:
        What follows the command, "" for the command alone; None for any other text.
    """
    word, *rest = text.split(maxsplit=1)[:2] or [""]
    if word != COMMAND:
        return None
    return rest[0].strip() if rest else ""
