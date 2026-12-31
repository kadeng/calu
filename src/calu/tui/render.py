"""Pure functions from the model to Rich `Text` lines.

Nothing here imports a widget: every function takes model objects, a `Palette` and a width and
returns the lines to show, so the output is tested as plain text. The widgets of
`calu.tui.widgets` turn the lines into what Textual draws.

Layout of a step line (the columns are fixed, so the summaries of consecutive steps align):

    > ESCALATE  Bash   force push of main to origin                    waiting 0:42
    │ │         │      │                                                         │
    │ │         │      └ what the checker says the step does (cut, never wrapped)
    │ │         └ tool name, 6 columns
    │ └ verdict badge, 9 columns
    └ cursor gutter

A line under it carries what Claude was told about the step: the checker's note, the reason of
a denial, the reason of an escalation, the answer to a question.
"""

import io
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any, ClassVar

from markdown_it import MarkdownIt
from rich.console import Console, ConsoleOptions, RenderResult
from rich.markdown import CodeBlock, Heading, Markdown
from rich.style import Style
from rich.syntax import Syntax
from rich.text import Text
from rich.theme import Theme

from calu.controls import visible
from calu.harness.api import ToolKind
from calu.protocol.messages import RateLimit, UsagePanelResult, shown_decision
from calu.tui.capabilities import NOT_AVAILABLE, Capabilities
from calu.tui.difftools import marked_rows
from calu.tui.model import (
    ALL,
    DIFF_TURNS,
    MAIN,
    Agent,
    Block,
    Decision,
    Diff,
    JoinBlock,
    Limit,
    SessionModel,
    StepBlock,
    TextBlock,
    ThinkingBlock,
    TurnEndBlock,
    UserBlock,
)
from calu.tui.theme import Palette

BADGE_WIDTH = 9
"""Columns of the verdict badge."""

TOOL_WIDTH = 6
"""Columns of the tool name."""

LABEL_COLUMN = 4
"""Column of the word (`note`, `reason`, ...) of a line under a step."""

TEXT_COLUMN = 2 + BADGE_WIDTH + 1
"""Column where the tool name of a step and the text of the lines under it start."""

DIFF_LINES = 30
"""How many lines of a diff an expanded step shows before it points to the rest."""

RESULT_LINES = 14
"""How many lines of a tool result an expanded step shows."""

INPUT_LINES = 30
"""How many lines of a step's input the expanded step shows before it says how many more
there are."""

CHANGED_WORD = "bold underline"
"""How the words that differ within a replaced line are set apart (also without colours)."""

TOOL_SHORT = {
    "AskUserQuestion": "Ask",
    "TodoWrite": "Todo",
    "write_todos": "Todo",
    "NotebookEdit": "NbEdit",
    "WebFetch": "Fetch",
    "WebSearch": "Search",
    "MultiEdit": "Edit",
    "SendMessage": "Send",
}
"""Tool names that do not fit the tool column, with what the column shows for them."""

TODO_MARKS = {"completed": "✓", "in_progress": "▸", "pending": "○"}
"""The mark in front of a step of an agent's todo list."""

LIMIT_NAMES = {
    "five_hour": "5h",
    "seven_day": "week",
    "seven_day_opus": "week opus",
    "seven_day_sonnet": "week sonnet",
    "overage": "extra",
}
"""Short names of the usage limits of a Claude Code account."""

_MEASURE = Console(
    file=io.StringIO(), width=200, color_system="truecolor", force_terminal=True, emoji=False
)
"""A console that is never written to the terminal; it wraps texts and renders Markdown."""


class _LeftHeading(Heading):
    """A Markdown heading that is never centred: a transcript reads down one left edge."""

    LEVEL_ALIGN: ClassVar[dict[str, Any]] = dict.fromkeys(
        ("h1", "h2", "h3", "h4", "h5", "h6"), "left"
    )


class _PanelCode(CodeBlock):
    """A code block on its own background, without the blank lines Rich puts around it."""

    background: ClassVar[str] = "default"
    """The background colour of code blocks; `markdown_lines` sets it before it renders."""

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        """Render the code with its syntax colours on `background`.

        Args:
            console: The console that renders.
            options: Its options, with the width.

        Yields:
            The highlighted code, padded by one column on each side.
        """
        code = str(self.text).rstrip()
        yield Syntax(
            code,
            self.lexer_name,
            theme=self.theme,
            word_wrap=True,
            padding=(0, 1),
            background_color=self.background,
        )


_PARSER = MarkdownIt("commonmark", {"html": False}).enable(["strikethrough", "table"])
"""Parses the transcript's Markdown (`_TranscriptMarkdown`); it keeps no state between texts."""


class _TranscriptMarkdown(Markdown):
    """Rich's Markdown with left-aligned headings, code blocks on a background and HTML as text.

    Rich drops HTML from the output. In a transcript `Vec<String>` and `<b>` are what the
    agent wrote, so the parser here knows no HTML and leaves both as ordinary text.
    """

    elements: ClassVar[dict[str, Any]] = {
        **Markdown.elements,
        "heading_open": _LeftHeading,
        "fence": _PanelCode,
        "code_block": _PanelCode,
    }

    def __init__(self, markup: str, code_theme: str) -> None:
        """Parse the text.

        Args:
            markup: The Markdown text.
            code_theme: The Pygments theme of code blocks.
        """
        super().__init__("", code_theme=code_theme, hyperlinks=False)
        self.markup = markup
        self.parsed = _PARSER.parse(markup)


@dataclass
class View:
    """What a rendering depends on besides the model."""

    palette: Palette
    width: int = 80
    now: float | None = None
    """The client clock; None renders no waiting time."""
    tab: str = MAIN
    cursor: int | None = None
    """Id of the block the transcript cursor is on, if the transcript has the focus."""
    expanded: frozenset[int] = frozenset()
    """Ids of the steps shown with their details."""
    thinking_open: bool = True
    """Whether thinking is shown in full; False shows one line per thinking block."""
    toggled: frozenset[int] = field(default_factory=frozenset)
    """Ids of thinking blocks whose state is the opposite of `thinking_open`."""
    dark: bool = True


# --------------------------------------------------------------------------------- small texts


def clock_text(seconds: float) -> str:
    """Format a waiting or working time.

    Args:
        seconds: The time in seconds; negative values count as 0.

    Returns:
        `m:ss`, or `h:mm:ss` from one hour on.
    """
    whole = max(0, int(seconds))
    hours, rest = divmod(whole, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


def duration_text(seconds: float) -> str:
    """Format how long a step or a turn took.

    Args:
        seconds: The duration in seconds.

    Returns:
        `0.2s` below ten seconds, `42s` below a minute, then `1m12s`.
    """
    if seconds < 10:
        return f"{seconds:.1f}s"
    if seconds < 60:
        return f"{seconds:.0f}s"
    minutes, secs = divmod(int(seconds), 60)
    return f"{minutes}m{secs:02d}s"


def cost_text(cost: float | None) -> str:
    """Format a cost in dollars: in cents, or with four decimals where cents would show `$0.00`.

    A turn of a small model often costs a fraction of a cent, which two decimals would show
    as `$0.00`, as if it were free (the editor plugins show four decimals throughout).

    Args:
        cost: The amount, or None.

    Returns:
        `$0.84`, `$0.0042` for an amount above zero and below half a cent, `$0.00` for
        zero, or "" for None.
    """
    if cost is None:
        return ""
    return f"${cost:.4f}" if 0 < cost < 0.005 else f"${cost:.2f}"


def cut(text: str, width: int) -> str:
    """Put a text on one line and cut it to a width.

    Args:
        text: The text.
        width: Maximum number of characters; at least 1.

    Returns:
        The text with runs of whitespace as one space, ending in `…` if it was cut.
    """
    joined = " ".join(text.split())
    width = max(1, width)
    return joined if len(joined) <= width else joined[: width - 1] + "…"


def clip(text: str, width: int) -> str:
    """Cut one line of code or output to a width, keeping its indentation.

    Args:
        text: The line; tabs count as four spaces.
        width: Maximum number of characters; at least 1.

    Returns:
        The line, ending in `…` if it was cut.
    """
    line = text.expandtabs(4).rstrip()
    width = max(1, width)
    return line if len(line) <= width else line[: width - 1] + "…"


def wrap(text: Text, width: int) -> list[Text]:
    """Wrap a text to a width.

    Args:
        text: The text; newlines in it start new lines.
        width: The width in columns; at least 8 is used.

    Returns:
        The lines, at least one.
    """
    lines = list(text.wrap(_MEASURE, max(8, width)))
    return lines or [Text("")]


def wrap_code(line: str, style: str, width: int, mark_style: str) -> list[Text]:
    """Wrap one line of a command or of code, marking where a line was only wrapped.

    Args:
        line: The line; tabs count as four spaces.
        style: Style of the text.
        width: The width in columns.
        mark_style: Style of the mark `↪` that begins every continuation row.

    Returns:
        The rows: the first as it is, each further one behind `↪ `, so that a wrapped line
        is told from a new line of the command.
    """
    rows = wrap(Text(line.expandtabs(4), style), max(8, width - 2))
    return [rows[0], *[Text.assemble(("↪ ", mark_style), row) for row in rows[1:]]]


def fit_hints(hints: Sequence[tuple[int, str]], width: int, separator: str = " · ") -> str:
    """Join key hints into one line that fits a width, without cutting inside a hint.

    Args:
        hints: `(priority, text)` in display order; a higher priority is kept longer.
        width: The columns available.
        separator: What stands between two hints.

    Returns:
        The hints joined in their order. While the line is too long, the hint with the
        lowest priority is dropped (the rightmost of several with the same priority); the
        last remaining hint is returned whole even if it is too long.

    Example:
        `fit_hints([(9, "a allow"), (5, "n note"), (8, "w detail")], 20)` gives
        `"a allow · w detail"`.
    """
    kept = list(hints)

    def length() -> int:
        """Measure the joined line.

        Returns:
            Its width in columns.
        """
        return sum(Text(text).cell_len for _, text in kept) + len(separator) * (len(kept) - 1)

    while len(kept) > 1 and length() > width:
        lowest = min(priority for priority, _ in kept)
        del kept[max(i for i, (priority, _) in enumerate(kept) if priority == lowest)]
    return separator.join(text for _, text in kept)


def keep_line_breaks(source: str) -> str:
    """Make the line breaks of a Markdown text survive its rendering.

    calu renders a step for the checkers with one statement per line ("Tool call by ...",
    "Working directory: ..."). Markdown joins such lines into one paragraph; with a hard
    break at the end of each they stay apart.

    Args:
        source: Markdown text.

    Returns:
        The text with two spaces at the end of every non-empty line outside a code fence.
        Lines inside a fence, and the fence lines themselves, are unchanged.
    """
    kept: list[str] = []
    fence = ""
    for line in source.splitlines():
        stripped = line.lstrip()
        marker = stripped[:3] if stripped.startswith(("```", "~~~")) else ""
        if marker and not fence:
            fence = marker[0] * (len(stripped) - len(stripped.lstrip(marker[0])))
            kept.append(line)
        elif fence:
            if stripped.startswith(fence) and not stripped.strip(fence[0]).strip():
                fence = ""
            kept.append(line)
        else:
            kept.append(f"{line.rstrip()}  " if line.strip() else line)
    return "\n".join(kept)


def markdown_lines(source: str, width: int, palette: Palette, dark: bool = True) -> list[Text]:
    """Render Markdown to lines.

    Args:
        source: The Markdown text; HTML in it is shown as it is written.
        width: The width in columns.
        palette: The colours; ordinary text gets `palette.fg`.
        dark: Whether the theme is dark, for the colours of code.

    Returns:
        The rendered lines without trailing spaces; one empty line for an empty text. The
        lines of a code block are the exception: they have the background `palette.surface`
        and are padded to the width, so that the block is a rectangle.

    Side effects:
        Sets the class attribute `_PanelCode.background` to `palette.surface`. Every later
        render uses that colour until the next call sets another one.
    """
    markdown = _TranscriptMarkdown(source, "ansi_dark" if dark else "ansi_light")
    options = _MEASURE.options.update(width=max(8, width), height=None)
    lines: list[Text] = []
    colours = Theme(
        {
            "markdown.code": f"bold {palette.cyan}",
            "markdown.link": palette.accent,
            "markdown.link_url": palette.accent,
            "markdown.item.bullet": palette.muted,
            "markdown.item.number": palette.muted,
            "markdown.block_quote": palette.muted,
            "markdown.hr": palette.faint,
            "markdown.h1": f"bold {palette.fg}",
            "markdown.h2": f"bold {palette.fg}",
            "markdown.h3": f"bold {palette.fg}",
        }
    )
    _PanelCode.background = palette.surface
    with _MEASURE.use_theme(colours):
        rendered = _MEASURE.render_lines(markdown, options, pad=False)
    for segments in rendered:
        line = Text(style=palette.fg)
        on_background = False
        for segment in segments:
            if not segment.control:
                # An entity such as `&#8238;` becomes a control character only here.
                line.append(visible(segment.text), segment.style)
                on_background |= bool(segment.style and segment.style.bgcolor is not None)
        if not on_background:
            line.rstrip()  # a line of a code block keeps its padding: it carries the background
        lines.append(line)
    while lines and not lines[-1].plain:
        lines.pop()
    return lines or [Text("")]


FAILED_RESULT = "error: "
"""How the stored result of a failed tool call begins (`calu.steps.result_summary`)."""


def history_lines(data: Mapping[str, Any], width: int, palette: Palette) -> list[Text]:
    """Render the stored history of a session for `/history`: turns with their steps.

        (the chat summary, if there is one)

        Turn 1
        > the user's input of that turn
        PASS      Grep   searched for the definition of check_step
        PASS      Bash   ran the tests  ✗ failed: 2 failed, 31 passed
        Turn 2
        ...

    A step whose stored result begins with `FAILED_RESULT` is a call that failed; it is
    marked and its result is shown, so that it does not read like a call that passed. Steps
    without a turn number, or of a turn that is not among `turns`, are listed under a heading
    of their own turn number, or last under "Steps without a turn". Without any numbered turn
    they are listed without a heading. A stored pass that no checker judged is shown as
    UNJUDGED (`shown_decision`).

    Args:
        data: The result of `session.history` as a dict (`SessionHistoryResult`).
        width: The width in columns for the chat summary and the user's inputs.
        palette: The colours.

    Returns:
        The lines; one line saying that nothing is stored if there is neither a summary, a
        turn nor a step.
    """
    lines: list[Text] = []
    summary = str(data.get("chat_summary") or "").strip()
    if summary:
        lines += markdown_lines(summary, min(100, width), palette)
        lines.append(Text(""))
    inputs: dict[int, list[str]] = {}
    for turn in data.get("turns") or []:
        if isinstance(turn.get("index"), int):
            inputs[turn["index"]] = [str(text) for text in turn.get("user_inputs") or []]
    by_turn: dict[int | None, list[Mapping[str, Any]]] = {}
    for step in data.get("steps") or []:
        number = step.get("turn")
        by_turn.setdefault(number if isinstance(number, int) else None, []).append(step)
    numbered = sorted({*inputs, *(key for key in by_turn if key is not None)})
    for number in [*numbered, *([None] if None in by_turn else [])]:
        if number is not None or numbered:
            heading = f"Turn {number}" if number is not None else "Steps without a turn"
            lines.append(Text(heading, f"bold {palette.accent}"))
        for text in inputs.get(number, []) if number is not None else []:
            lines.append(Text(f"> {cut(text, max(20, width - 2))}", palette.fg))
        for step in by_turn.get(number, []):
            result = str(step.get("result_summary") or "")
            judged = step.get("judged", True) is not False
            decision = shown_decision(str(step.get("decision") or ""), judged)
            line = Text.assemble(
                (f"{decision:<9} ", palette.muted),
                (f"{tool_label(str(step.get('tool_name'))):<6} ", f"bold {palette.fg}"),
                (cut(str(step.get("summary") or step.get("tool_input") or ""), 120), palette.fg),
            )
            if result.startswith(FAILED_RESULT):
                failure = cut(result[len(FAILED_RESULT) :], 80)
                line.append(f"  ✗ failed: {failure}", f"bold {palette.red}")
            lines.append(line)
    return lines or [Text("no stored steps", palette.muted)]


def tool_label(tool: str) -> str:
    """Fit a tool name into the tool column.

    Args:
        tool: The tool name, e.g. "Bash" or "mcp__github__create_issue".

    Returns:
        At most `TOOL_WIDTH` characters: a known short name, the last part of an MCP tool
        name, or the name cut with `…`.
    """
    name = TOOL_SHORT.get(tool, tool)
    if name.startswith("mcp__"):
        name = name.rsplit("__", 1)[-1]
    return name if len(name) <= TOOL_WIDTH else name[: TOOL_WIDTH - 1] + "…"


def step_title(step: StepBlock) -> str:
    """Say what a step does in one line.

    Args:
        step: The step.

    Returns:
        The checker's summary; without one what the call is about (`StepBlock.subject`): the
        command, the path, the pattern, the URL.
    """
    return step.summary or step.subject


def badge(step: StepBlock, palette: Palette, held: bool = False, started: bool = False) -> Text:
    """Render the verdict badge of a step.

    Args:
        step: The step.
        palette: The colours.
        held: Whether calu holds the step back (`SessionModel.held`): for an open escalation
            of another step, the user's pause or a spectator's hold.
        started: Whether the step is an Agent call whose subagent the session has listed.

    Returns:
        The verdict word, `BADGE_WIDTH` columns wide: PASS muted, ALLOW green, DENY red,
        ESCALATE orange; QUESTION orange for an open question to the user; `check…` while no
        check was reported for a running step. `held` for a held step. This includes a step
        whose approval is recorded and that waits before it runs. Blank for an Agent call
        whose subagent was started while no check was reported for it, and for a step without
        a check that has a result or that the end of the session cut off.
    """
    word = step.verdict
    if step.result is None and held:
        return Text(f"{'held':<{BADGE_WIDTH}}", style=palette.orange)
    if not word and step.result is None and started:
        return Text(" " * BADGE_WIDTH)
    if step.waiting == "open" and step.kind == ToolKind.QUESTION:
        word = "QUESTION"
    styles = {
        "PASS": palette.muted,
        # Nobody judged it (the level without checkers): muted and italic, unlike an approval.
        "UNJUDGED": f"italic {palette.muted}",
        "ALLOW": palette.green,
        "ALLOWED": palette.green,
        "DENY": f"bold {palette.red}",
        "DENIED": f"bold {palette.red}",
        "ESCALATE": f"bold {palette.orange}",
        "QUESTION": f"bold {palette.orange}",
        "ANSWERED": palette.muted,
        "CANCELLED": palette.muted,
        "RESOLVED": palette.muted,
    }
    if not word:
        open_check = step.result is None and not step.cut_off
        word, style = ("check…", palette.cyan) if open_check else ("", palette.muted)
    else:
        style = styles.get(word, palette.muted)
    return Text(f"{word:<{BADGE_WIDTH}}", style=style)


# ----------------------------------------------------------------------------------- the blocks


def _right_of(step: StepBlock, view: View) -> Text:
    """Render the right-aligned part of a step line.

    Args:
        step: The step.
        view: Colours and clock.

    Returns:
        The waiting time of an open escalation (`waits for you` if its start or the clock is
        not known), else the size of the diff, else the duration (not for a denied or cancelled
        step), else, for a step that was let through and has no result, `running`, or
        `stopped` if the session ended before it; "" otherwise, and for a step of the stored
        history, of which only the verdict is known.
    """
    palette = view.palette
    if step.waiting == "open":
        if step.opened_at is not None and view.now is not None:
            return Text(f"waiting {clock_text(view.now - step.opened_at)}", palette.orange)
        return Text("waits for you", palette.orange)
    if step.diffs:
        added = sum(diff.counts()[0] for diff in step.diffs)
        removed = sum(diff.counts()[1] for diff in step.diffs)
        return Text.assemble((f"+{added}", palette.green), " ", (f"-{removed}", palette.red))
    if step.duration is not None and step.verdict not in {"DENY", "DENIED", "CANCELLED"}:
        return Text(duration_text(step.duration), palette.muted)
    approved = step.verdict in {"PASS", "UNJUDGED", "ALLOW", "ALLOWED"}
    if step.result is None and not step.stored and approved:
        return Text("stopped", palette.muted) if step.cut_off else Text("running", palette.accent)
    return Text("")


def held_text(step: StepBlock, model: SessionModel) -> str:
    """Say why calu holds a step back.

    Args:
        step: The held step.
        model: The model, for the open escalations and the reason the session gave.

    Returns:
        For example "calu approves no step while decision #4 is open", "... while
        decisions #4, #5 are open". Without an open escalation the session's reason, e.g.
        "held back by the user's pause", or "" if it gave none.
    """
    holding = model.holding()
    ids = ", ".join(f"#{decision.escalation_id}" for decision in holding)
    if not ids:
        reason = model.hold_reason(step)
        return f"held back by {reason}" if reason else ""
    if len(holding) == 1:
        return f"calu approves no step while decision {ids} is open"
    return f"calu approves no step while decisions {ids} are open"


def _under(label: str, text: str, style: str, view: View, label_style: str = "") -> Text:
    """Render one line under a step: a word in the badge column and a text beside it.

    Args:
        label: The word, e.g. "note" or "reason".
        text: The text; it is cut to the width, never wrapped.
        style: Style of the text.
        view: Width and colours.
        label_style: Style of the word; the muted colour if empty.

    Returns:
        The line.
    """
    line = Text(" " * LABEL_COLUMN)
    line.append(f"{label:<{TEXT_COLUMN - LABEL_COLUMN}}", label_style or view.palette.muted)
    line.append(cut(text, view.width - TEXT_COLUMN - 1), style)
    return line


def honesty_under(step: StepBlock) -> str:
    """Return the line under a step that reports the honesty checker's findings, if any.

    Files the honesty checker found honest are not named here (the expanded step lists
    them); the line exists only when something needs a person's attention. The honesty result
    is no decision, so it never changes the step's badge.

    Args:
        step: The step.

    Returns:
        "" if no check of the step has a dishonest file or asks a person. Otherwise the
        dishonest files with the first one's reason (e.g. "b.py dishonest: save() uploads"),
        followed by "asks a person: <reason>" when the honesty checker asked for one.
    """
    dishonest = [s for check in step.checks for s in check.honesty if s.verdict != "HONEST"]
    asks = next((c.honesty_escalation for c in step.checks if c.honesty_escalation), "")
    parts: list[str] = []
    if dishonest:
        first = dishonest[0]
        names = ", ".join(s.path for s in dishonest)
        parts.append(f"{names} dishonest" + (f": {first.reason}" if first.reason else ""))
    if asks:
        parts.append(f"asks a person: {asks}")
    return " · ".join(" ".join(part.split()) for part in parts)


def step_lines(step: StepBlock, model: SessionModel, view: View) -> list[Text]:
    """Render a step: its line, the lines under it, and its details if it is expanded.

    Args:
        step: The step.
        model: The model, for the subagent an Agent call started.
        view: Width, colours, cursor, clock and which steps are expanded.

    Returns:
        The lines, each cut or wrapped to `view.width`. Three lines of an expanded step are
        not: the `files` line, the header of a diff, and the line that says a diff's text is no
        longer kept. A cut counts characters (`cut`, `clip`), so a line with wide characters
        can take more columns than `view.width`.
    """
    palette = view.palette
    waiting = step.waiting == "open"
    line = Text(">" if view.cursor == step.id else " ", style=f"bold {palette.accent}")
    line.append(" ")
    if view.tab == ALL:
        line.append(f"{cut(model.label(step.agent_id), 9):<10}", palette.muted)
    starts = step.kind == ToolKind.AGENT_START
    started = model.agents.get(step.tool_use_id or "") if starts else None
    held = model.held(step)
    line.append_text(badge(step, palette, held, started is not None))
    line.append(" ")
    line.append(f"{tool_label(step.tool):<{TOOL_WIDTH}}", f"bold {palette.fg}")
    line.append(" ")
    right = _right_of(step, view)
    waits_for_agent = step.result is None and not step.verdict and not step.cut_off
    if started is not None and waits_for_agent and started.running:
        right = Text("running", palette.accent)
    room = view.width - line.cell_len - (right.cell_len + 2 if right.plain else 0) - 1
    title = cut(step_title(step), room)
    line.append(title, palette.fg)
    if right.plain:
        line.append(" " * max(1, view.width - line.cell_len - right.cell_len - 1))
        line.append_text(right)
    if waiting:
        line.stylize(f"on {palette.wait_bg}")
        line.pad_right(max(0, view.width - line.cell_len))
        line.stylize(f"on {palette.wait_bg}")
    lines = [line]

    comment = next((check.comment for check in reversed(step.checks) if check.comment), "")
    reason = next((check.reason for check in reversed(step.checks) if check.reason), "")
    if comment:
        lines.append(_under("note", comment, palette.accent, view, palette.accent))
    honesty = honesty_under(step)
    if honesty:
        lines.append(_under("honesty", honesty, palette.muted, view, palette.orange))
    if step.verdict in {"DENY", "DENIED"} and reason:
        lines.append(_under("reason", reason, palette.muted, view, palette.red))
    if waiting:
        asked = model.decisions.get(step.escalation_id or "")
        text = asked.reason if asked is not None else reason
        if text and not (asked is not None and asked.is_question):
            lines.append(_under("reason", text, palette.muted, view, palette.orange))
    if step.waiting in {"allowed", "denied", "answered"} and step.note:
        label = "answer" if step.waiting == "answered" else "you"
        note = " · ".join(row.strip() for row in step.note.splitlines() if row.strip())
        lines.append(_under(label, note, palette.muted, view))
    why_held = held_text(step, model) if held else ""
    if why_held:
        lines.append(_under("held", why_held, palette.muted, view, palette.orange))
    # The result of an answered question is the session's text for Claude around the answer
    # shown above. It is no failure.
    if step.is_error and step.result and step.verdict not in {"DENY", "DENIED", "ANSWERED"}:
        lines.append(_under("error", step.result, palette.muted, view, palette.red))
    if started is not None:
        lines.append(_under("agent", agent_progress(started, model), palette.muted, view))
    if step.id in view.expanded:
        lines += step_details(step, model, view)
    return lines


def agent_head(agent: Agent, model: SessionModel, view: View) -> list[Text]:
    """Render the two lines above a subagent's transcript: who it is and what it was asked.

    Args:
        agent: The subagent.
        model: The model, for the agent's activity and task.
        view: Width and colours.

    Returns:
        A line with name, type, background flag and activity, and a line with the task the
        agent was started with, each cut to the width.
    """
    palette = view.palette
    activity = model.activity_of(agent)
    head = Text.assemble(" ", (agent.description or agent.label, f"bold {palette.fg}"))
    for part in (agent.subagent_type, "background" if agent.background else "foreground"):
        if part:
            head.append(f"  ·  {part}", palette.muted)
    head.append("  ·  ", palette.muted)
    head.append(activity, state_style(activity, palette))
    # A long activity ("checking SubagentHandback") wrapped onto a second line in a real
    # terminal and pushed the task line down.
    head.truncate(view.width, overflow="ellipsis")
    given = model.task_of(agent)
    task = Text.assemble((" task  ", palette.muted))
    task.append(
        cut(given, view.width - 9) if given else "not seen by this client",
        palette.fg if given else palette.faint,
    )
    return [head, task]


def agent_progress(agent: Agent, model: SessionModel) -> str:
    """Describe a subagent in the line under the Agent call that started it.

    Args:
        agent: The subagent.
        model: The model, for the agent's activity.

    Returns:
        For example `explore: running, 7 steps, last Grep`.
    """
    parts = [model.activity_of(agent)]
    if agent.steps:
        parts.append(f"{agent.steps} step{'s' if agent.steps != 1 else ''}")
    if agent.last_tool:
        parts.append(f"last {agent.last_tool}")
    if agent.background:
        parts.append("background")
    return f"{agent.label}: " + ", ".join(parts)


def diff_lines(diff: Diff, view: View, limit: int | None = DIFF_LINES) -> list[Text]:
    """Render the unified diff of one file.

    Args:
        diff: Content before and after.
        view: Width and colours.
        limit: Maximum number of diff lines; None shows all.

    Returns:
        A header line with the path and the counts, the diff lines (added green, removed red,
        context muted; within a replaced line without a tab the words that differ are set
        apart), and a last line that says how many lines were left out. For a diff whose texts were
        dropped (`Diff.kept` False) the header and one line that says so.
    """
    palette = view.palette
    added, removed = diff.counts()
    header = Text.assemble(
        ("diff ", palette.muted),
        (diff.path, f"bold {palette.fg}"),
        "  ",
        (f"+{added}", palette.green),
        " ",
        (f"-{removed}", palette.red),
    )
    lines = [header]
    if not diff.kept:
        lines.append(
            Text(
                "the text of this change is no longer kept by this view (it is older than "
                f"{DIFF_TURNS} turns) · f4 opens the git program",
                palette.faint,
            )
        )
        return lines
    body = marked_rows(diff.before, diff.after)
    for sign, text, spans in body if limit is None else body[:limit]:
        lines.append(diff_row(sign, text, spans, palette, view.width - 2))
    if limit is not None and len(body) > limit:
        lines.append(
            Text(f"… {len(body) - limit} more lines · D shows the whole diff", palette.faint)
        )
    return lines


def diff_row(
    sign: str, text: str, spans: Sequence[tuple[int, int]], palette: Palette, width: int
) -> Text:
    """Render one line of a unified diff (`calu.tui.difftools.marked_rows`).

    Args:
        sign: "@", " ", "-" or "+".
        text: The line without its sign (for "@" the whole hunk header).
        spans: The `(start, end)` offsets in `text` of the words that differ from the line
            this one is paired with.
        palette: The colours.
        width: The line is cut to this many characters.

    Returns:
        The line: added green, removed red, hunk header cyan, context muted; the differing
        words in `CHANGED_WORD`. In a line with a tab no word is set apart, because the offsets
        do not fit the expanded text.
    """
    if sign == "@":
        return Text(clip(text, width), palette.cyan)
    style = {"+": palette.green, "-": palette.red}.get(sign, palette.muted)
    shown = clip(sign + text.expandtabs(4), width)
    line = Text(shown, style)
    if "\t" not in text:
        for start, end in spans:
            if start + 1 < len(shown):
                line.stylize(CHANGED_WORD, start + 1, min(end + 1, len(shown)))
    return line


def todo_lines(step: StepBlock, view: View) -> list[Text]:
    """Render the todo list a call writes.

    Args:
        step: The step.
        view: Width and colours.

    Returns:
        One wrapped line per step of the list, with its mark (`TODO_MARKS`): done, in progress
        or open. [] for a call of another tool, for an input without steps, and for
        a list in which an entry is no object or has no status of `TODO_MARKS`.
    """
    palette = view.palette
    todos = step.input.get("todos") if TOOL_SHORT.get(step.tool) == "Todo" else None
    styles = {"completed": palette.muted, "in_progress": "bold", "pending": palette.fg}
    lines: list[Text] = []
    for todo in todos if isinstance(todos, list) else []:
        status = todo.get("status") if isinstance(todo, dict) else None
        if status not in TODO_MARKS:
            return []
        rows = wrap(Text(" ".join(str(todo.get("content")).split())), view.width - 4)
        for index, row in enumerate(rows):
            row.stylize(styles[status])
            mark = TODO_MARKS[status] if index == 0 else " "
            lines.append(Text.assemble((f"{mark} ", palette.muted), row))
    return lines


def input_lines(step: StepBlock, view: View, limit: int | None = INPUT_LINES) -> list[Text]:
    """Render the input of a tool call, wrapped to the width, up to `limit` lines.

    Args:
        step: The step.
        view: Width and colours.
        limit: The most lines to show; None shows all.

    Returns:
        For a command the command after `$`, every line of it wrapped; otherwise one
        `key: value` entry per input field, wrapped as well. Beyond `limit` lines one last
        line says how many more there are and that `alt+c` copies the whole input.
    """
    palette = view.palette
    width = max(12, view.width - 2)
    command = step.input.get("command")
    lines: list[Text] = []
    if isinstance(command, str) and command:
        first = True
        for part in command.splitlines() or [""]:
            for row in wrap_code(part, palette.fg, width, palette.faint):
                lines.append(Text.assemble(("$ " if first else "  ", palette.muted), row))
                first = False
    else:
        for key, value in step.input.items():
            shown = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
            rows = shown.splitlines() or [""]
            for index, part in enumerate(rows):
                head = Text(f"{key}: " if index == 0 else "  ", palette.muted)
                head.append(part.expandtabs(4), palette.fg)
                wrapped = wrap(head, width)
                lines += [wrapped[0], *[Text.assemble("  ", row) for row in wrapped[1:]]]
    if limit is not None and len(lines) > limit:
        more = len(lines) - limit
        lines = lines[:limit]
        lines.append(Text(f"… {more} more lines · alt+c copies the whole input", palette.faint))
    return lines


def step_details(step: StepBlock, model: SessionModel, view: View) -> list[Text]:
    """Render what an expanded step shows under its line.

    Args:
        step: The step.
        model: The model, for the agent's name.
        view: Width and colours.

    Returns:
        The lines of the input (at most `INPUT_LINES`, then one line that counts the rest), of
        each check with its reason and comment, of the honesty checker's status for each file
        with its dishonest units and its request for a person, of the result (the first
        `RESULT_LINES` lines), of the files and of the diffs. Each line is behind a `│` guide.
        A call that writes a todo list shows its steps (`todo_lines`) in place of the input.
        Its result is shown only if it failed, because `write_todos` answers with the list.
    """
    palette = view.palette
    inner = replace(view, width=view.width - 6)
    todos = todo_lines(step, inner)
    body: list[Text] = todos or input_lines(step, inner)
    for check in step.checks:
        head = Text.assemble(
            ("check ", palette.muted),
            (f"{check.route} ", palette.muted),
            (check.decision.upper(), "bold"),
        )
        if check.reason:
            head.append(f"  {check.reason}", palette.fg)
        body += wrap(head, inner.width)
        if check.comment:
            note = f"note to {model.agent_name}: {check.comment}"
            body += wrap(Text(note, palette.accent), inner.width)
        for status in check.honesty:
            dishonest = status.verdict != "HONEST"
            text = Text.assemble(
                ("honesty ", palette.muted),
                (f"{status.path} ", palette.fg),
                (
                    "dishonest" if dishonest else "honest",
                    palette.orange if dishonest else palette.muted,
                ),
            )
            if dishonest and status.reason:
                text.append(f"  {status.reason}", palette.fg)
            body += wrap(text, inner.width)
            for unit in status.units:
                if not unit.honest:
                    body += wrap(Text(f"  {unit.symbol}: {unit.reason}", palette.fg), inner.width)
        if check.honesty_escalation:
            body += wrap(
                Text(f"honesty checker asks a person: {check.honesty_escalation}", palette.orange),
                inner.width,
            )
    if step.result is not None and (step.is_error or not todos):
        result = step.result.rstrip("\n").splitlines()
        failed = step.is_error and step.verdict != "ANSWERED"  # as in `step_lines`
        body.append(
            Text("result (error)" if failed else "result", palette.red if failed else palette.muted)
        )
        body += [
            Text("  " + clip(row, inner.width - 2), palette.fg) for row in result[:RESULT_LINES]
        ]
        if len(result) > RESULT_LINES:
            body.append(Text(f"  … {len(result) - RESULT_LINES} more lines", palette.faint))
    elif step.result is None and step.waiting != "open":
        body.append(Text("no result" if step.cut_off else "no result yet", palette.muted))
    if step.files:
        body.append(Text("files " + ", ".join(step.files), palette.muted))
    for diff in step.diffs:
        body += diff_lines(diff, inner)
    return [Text.assemble(("    │ ", palette.faint), row) for row in body]


def user_lines(block: UserBlock, view: View) -> list[Text]:
    """Render a message Claude has taken in.

    The user's own message is a block in its own background colour, with a bar in the accent
    colour and the label `you`, so that it is told from Claude's output at a glance. A message
    that calu, Claude Code or another session put into the conversation has the plain
    background and says what it is.

    Args:
        block: The message.
        view: Width and colours.

    Returns:
        The lines, each padded to the full width.
    """
    palette = view.palette
    own = block.source == "user"
    if own:
        label = f"you → {block.relayed_to}" if block.relayed_to else "you"
        if block.echo:
            label += " (relayed by the main agent)"
        bar, background, label_style, text_style = (
            palette.accent,
            palette.user_bg,
            f"bold {palette.accent}",
            f"bold {palette.fg}",
        )
    else:
        label = "other session" if block.source == "cross_session" else "automatic message"
        bar, background, label_style, text_style = (
            palette.faint,
            palette.surface,
            palette.muted,
            palette.muted,
        )
    indent = len(label) + 4
    wrapped = wrap(Text(block.text.strip() or " ", text_style), view.width - indent - 1)
    lines: list[Text] = []
    for index, row in enumerate(wrapped):
        line = Text("▌ ", style=bar)
        line.append(f"{label}  " if index == 0 else " " * (len(label) + 2), label_style)
        line.append_text(row)
        line.pad_right(max(0, view.width - line.cell_len))
        line.stylize(f"on {background}")
        lines.append(line)
    return lines


def thinking_lines(block: ThinkingBlock, view: View) -> list[Text]:
    """Render a thinking text of Claude: dimmed, behind a dotted guide.

    Args:
        block: The thinking block.
        view: Width, colours and whether thinking is shown in full.

    Returns:
        A label line (`thinking`, or `thinking…` while it streams) and the text; one line with
        the number of hidden lines if the block is collapsed.
    """
    palette = view.palette
    style = f"italic {palette.muted}"
    rows = [row for row in block.text.strip().splitlines() if row.strip()] or [""]
    shown = view.thinking_open != (block.id in view.toggled)
    cursor = ">" if view.cursor == block.id else " "
    head = Text.assemble((cursor, f"bold {palette.accent}"), (" ┊ ", palette.faint))
    head.append("thinking…" if block.streaming else "thinking", f"italic {palette.faint}")
    if not shown:
        count = f"{len(rows)} line{'s' if len(rows) != 1 else ''}"
        head.append(f" · {count} · alt+t shows", palette.faint)
        return [head]
    lines = [head]
    for row in rows:
        for part in wrap(Text(row, style), view.width - 5):
            lines.append(Text.assemble(("  ┊ ", palette.faint), part))
    return lines


def text_lines(block: TextBlock, model: SessionModel, view: View) -> list[Text]:
    """Render a text of Claude as Markdown.

    Args:
        block: The text block.
        model: The model, for the agent's name in the view of all agents.
        view: Width and colours.

    Returns:
        The lines, indented by two columns. In the view of all agents, a subagent's text
        shows the agent's name in the gutter column where the steps show it.
    """
    palette = view.palette
    lines: list[Text] = []
    label = cut(model.label(block.agent_id), 9) if view.tab == ALL and block.agent_id else ""
    indent = 10 if label else 0
    source = block.text.strip() + (" ▍" if block.streaming else "")
    rows = markdown_lines(source, view.width - 3 - indent, palette, view.dark)
    for index, row in enumerate(rows):
        gutter = ">" if view.cursor == block.id and index == 0 else " "
        line = Text.assemble((gutter, f"bold {palette.accent}"), " ")
        if label:
            line.append(f"{label if index == 0 else '':<10}", palette.muted)
        line.append_text(row)
        lines.append(line)
    return lines


def turn_lines(block: TurnEndBlock, view: View) -> list[Text]:
    """Render the end of a turn as a thin rule with what the turn cost.

    Args:
        block: The end of the turn.
        view: Width and colours.

    Returns:
        One line: `── turn 14 · $0.06 · 1m12s ───`. For a turn that ended with an error or was
        interrupted the rule says so, and it names background tasks that still run. A turn
        that failed and has a result gets a second line with the error text.
    """
    palette = view.palette
    parts = [f"turn {block.number}"]
    if block.cost_delta is not None:
        parts.append(cost_text(block.cost_delta))
    elif block.cost is not None:
        parts.append(f"{cost_text(block.cost)} so far")
    if block.duration is not None:
        parts.append(duration_text(block.duration))
    if block.subtype not in {"success", ""}:
        parts.append(block.subtype.replace("_", " "))
    if block.background_tasks:
        tasks = block.background_tasks
        many = tasks != 1
        parts.append(f"{tasks} background task{'s' if many else ''} still run{'' if many else 's'}")
    label = " " + " · ".join(parts) + " "
    style = palette.red if block.is_error else palette.faint
    line = Text("  ──", style)
    line.append(label, palette.red if block.is_error else palette.muted)
    line.append("─" * max(2, view.width - line.cell_len - 2), style)
    lines = [line]
    if block.is_error and block.result:
        lines.append(Text("  " + cut(block.result, view.width - 4), palette.red))
    return lines


def block_lines(block: Block, model: SessionModel, view: View) -> list[Text]:
    """Render one block of the transcript.

    Args:
        block: The block.
        model: The model it belongs to.
        view: Width, colours, cursor, clock and view state.

    Returns:
        The lines of the block, without the blank line that may separate it from its
        predecessor (`gap_before`).
    """
    match block:
        case UserBlock():
            return user_lines(block, view)
        case TextBlock():
            return text_lines(block, model, view)
        case ThinkingBlock():
            return thinking_lines(block, view)
        case StepBlock():
            return step_lines(block, model, view)
        case TurnEndBlock():
            return turn_lines(block, view)
        case JoinBlock():
            rows = wrap(Text(" ".join(block.text.split()), view.palette.faint), view.width - 6)
            return [Text.assemble(("  ·· ", view.palette.faint), row) for row in rows]
        case _:
            return []


def gap_before(previous: Block | None, block: Block) -> bool:
    """Tell whether a blank line separates a block from the one before it.

    Args:
        previous: The block shown before, or None for the first one.
        block: The block.

    Returns:
        False for the first block and between two steps; True otherwise, so that steps form
        one dense trail and every other block stands apart.
    """
    if previous is None:
        return False
    return not (isinstance(previous, StepBlock) and isinstance(block, StepBlock))


def block_plain(block: Block) -> str:
    """Return the text a copy of a block puts on the clipboard.

    Args:
        block: The block.

    Returns:
        The message or text itself; for a step its command or input and its result.
    """
    match block:
        case UserBlock() | TextBlock() | ThinkingBlock() | JoinBlock():
            return block.text
        case StepBlock():
            command = block.input.get("command")
            head = command if isinstance(command, str) else json.dumps(block.input, indent=2)
            return head if block.result is None else f"{head}\n\n{block.result}"
        case _:
            return ""


# ------------------------------------------------------------------------- status, tabs, footer

STATE_WORDS = {
    "starting": "starting",
    "idle": "idle",
    "running": "running",
    "checking": "checking",
    "tool_call": "tool call",
    "escalated": "ESCALATED",
    "stopped": "stopped",
    "failed": "FAILED",
}
"""The word the status bar shows for each session state."""


def state_style(state: str, palette: Palette) -> str:
    """Return the style of a session or agent state word.

    Args:
        state: A session state or an agent activity.
        palette: The colours.

    Returns:
        Idle, stopped and completed muted; running, tool call, thinking and starting in the
        accent colour; checking cyan; escalated or "waits for you" bold orange; held orange;
        failed bold red.
    """
    word = state.lower()
    if word.startswith(("escalated", "waits")):
        return f"bold {palette.orange}"
    if word.startswith("held"):
        return palette.orange
    if word.startswith("failed"):
        return f"bold {palette.red}"
    if word.startswith("checking"):
        return palette.cyan
    if word.startswith(("running", "tool", "thinking", "starting")):
        return palette.accent
    return palette.muted


def limit_cell(limit: Limit, palette: Palette) -> Text:
    """Render one usage limit as a short cell.

    Args:
        limit: The limit.
        palette: The colours.

    Returns:
        For example `5h 82%`: muted while allowed, orange close to the limit, red when reached.
    """
    name = LIMIT_NAMES.get(limit.type, limit.type or "limit")
    style = {"allowed_warning": palette.orange, "rejected": f"bold {palette.red}"}.get(
        limit.status, palette.muted
    )
    if limit.utilization is not None:
        return Text(f"{name} {round(limit.utilization * 100)}%", style)
    word = {"allowed": "ok", "allowed_warning": "close", "rejected": "reached"}.get(
        limit.status, ""
    )
    return Text(f"{name} {word}".strip(), style)


def command_cell(command: str, cell: Text) -> Text:
    """Mark a cell of the status bar as one that runs a command on a click.

    Args:
        command: The id of the command (`calu.tui.commands.Command`), e.g. "usage".
        cell: The cell's text; it is changed in place.

    Returns:
        The same text, with the style meta `{"cell": command}` over all of it, which
        `calu.tui.widgets.chrome.StatusLine` reads.
    """
    cell.stylize(Style(meta={"cell": command}))
    return cell


def clickable(text: Text, kind: str, key: str) -> Text:
    """Mark a part of the decision card as something a click selects.

    Args:
        text: The part; it is changed in place.
        kind: A kind of `calu.tui.widgets.chrome.Picked`.
        key: Its key.

    Returns:
        The same text, with the style meta `{"pick": (kind, key)}` over all of it, which
        `calu.tui.widgets.chrome.Lines` reads.
    """
    text.stylize(Style(meta={"pick": (kind, key)}))
    return text


def status_line(model: SessionModel, view: View, spinner: str = "") -> Text:
    """Render the status bar.

    Cells that do not fit are left out from the least important one: the connection's
    "attached" or "connecting" cell and usage limits, context fill, cost, supervision level and
    permission mode, model. The project name, the state, the number of open decisions and a
    lost or detached connection always stay. The cells of model, effort, level, permission
    mode and usage carry the command a click on them runs (`command_cell`).

    Args:
        model: The model.
        view: Width, colours and clock.
        spinner: One character shown before the state while the session works; "" for none.

    Returns:
        One line of at most `view.width` columns.
    """
    palette = view.palette
    word = STATE_WORDS.get(model.state, model.state)
    state = Text()
    if spinner and model.working():
        state.append(f"{spinner} ", state_style(model.state, palette))
    state.append(word, state_style(model.state, palette))
    if model.working() and model.state_since is not None and view.now is not None:
        state.append(f" {clock_text(view.now - model.state_since)}", palette.muted)
    name = Text("calu", f"bold {palette.fg}")
    if model.project:
        name.append(f"  {model.project}", palette.muted)
    if model.session_name:
        name.append(f'  "{cut(model.session_name, 30)}"', palette.fg)
    cells: list[tuple[int, Text]] = [
        (0, name),
        (0, state),
    ]
    open_count = len(model.decisions)
    if open_count:
        cells.append(
            (
                0,
                Text(
                    f"{open_count} need{'s' if open_count == 1 else ''} you",
                    f"bold {palette.orange}",
                ),
            )
        )
    chosen = Text(" / ", palette.fg).join(
        [
            command_cell("model", Text(model.model_name or "default", palette.fg)),
            command_cell("effort", Text(model.effort or "default", palette.fg)),
        ]
    )
    cells.append((5, chosen))
    cells.append((4, command_cell("level", Text(model.level(), palette.muted))))
    if model.permission_mode:
        style = palette.muted if model.permission_mode == "auto" else palette.orange
        cells.append((4, command_cell("mode", Text(f"mode {model.permission_mode}", style))))
    if model.usage.cost is not None:
        turns = model.usage.turns
        spent = f"{cost_text(model.usage.cost)} · {turns} turn{'s' if turns != 1 else ''}"
        cells.append((3, command_cell("usage", Text(spent, palette.muted))))
    if model.usage.context is not None:
        fill = model.usage.context.percent
        style = palette.orange if fill >= 80 else palette.muted
        cells.append((2, command_cell("usage", Text(f"ctx {fill:.0f}%", style))))
    for limit in model.usage.limits:
        cells.append((1, command_cell("usage", limit_cell(limit, palette))))
    connection = model.connection
    if connection.status == "attached":
        cells.append((1, Text("attached", palette.muted)))
    elif connection.status == "reconnecting" and not connection.limit:
        # The connection broke: tried again and again for a while, with the last error.
        lost = f"connection lost, try {connection.attempt}: {connection.reason}"
        cells.append((0, Text(cut(lost, 60), f"bold {palette.orange}")))
    elif connection.status == "reconnecting":
        cells.append(
            (0, Text(f"reconnecting {connection.attempt}/{connection.limit}", palette.orange))
        )
    elif connection.status == "detached":
        cells.append((0, Text(cut(f"detached: {connection.reason}", 52), f"bold {palette.red}")))
    else:
        cells.append((1, Text("connecting", palette.muted)))

    def joined(parts: list[tuple[int, Text]]) -> Text:
        """Join the cells with three spaces.

        Args:
            parts: The cells with their priority.

        Returns:
            The line.
        """
        return Text("   ").join(cell for _, cell in parts)

    while joined(cells).cell_len > view.width - 2 and any(priority for priority, _ in cells):
        lowest = min(priority for priority, _ in cells if priority)
        for index in range(len(cells) - 1, -1, -1):
            if cells[index][0] == lowest:
                del cells[index]
                break
    line = Text(" ")
    line.append_text(joined(cells))
    line.truncate(view.width, overflow="ellipsis")
    return line


def tab_cells(model: SessionModel, selected: str) -> list[tuple[str, str]]:
    """List the agent tabs with their labels.

    Args:
        model: The model.
        selected: The key of the selected tab.

    Returns:
        `(key, label)` per tab in display order. A label is the agent's name, `bg` for a
        background subagent, `N!` for N open decisions and `*` for unread activity. A
        finished subagent without open decisions is marked ✓ when it completed, else with its
        status word.
    """
    cells: list[tuple[str, str]] = []
    for key in model.tabs():
        if key == ALL:
            cells.append((key, "all"))
            continue
        agent = model.agents[key]
        label = agent.label or key
        if agent.background:
            label += " bg"
        waiting = len(model.open_decisions(key))
        if waiting:
            label += f" {waiting}!"
        elif key != MAIN and not agent.running:
            label += " ✓" if agent.status == "completed" else f" {agent.status}"
        if agent.unread and key != selected:
            label += " *"
        cells.append((key, label))
    return cells


def tabs_window(widths: Sequence[int], selected: int, room: int) -> tuple[int, int]:
    """Choose which tabs of a row that is too long are shown.

    Args:
        widths: The width of each tab cell, in display order.
        selected: Index of the selected tab.
        room: The columns the tabs may take.

    Returns:
        `(first, end)`: the tabs `first` to `end - 1` are shown. The range always holds the
        selected tab; it grows to the right first, then to the left, while the tabs fit.
    """
    first, end, used = selected, selected + 1, widths[selected]
    while end < len(widths) and used + widths[end] <= room:
        used += widths[end]
        end += 1
    while first > 0 and used + widths[first - 1] <= room:
        first -= 1
        used += widths[first]
    return first, end


def tabs_line(
    model: SessionModel, view: View, extra: str | Sequence[tuple[int, str]] = ""
) -> tuple[Text, list[tuple[int, int, str]]]:
    """Render the row of agent tabs.

    When the tabs do not fit the width, the row shows the tabs around the selected one
    (`tabs_window`). A marker at each cut end counts the tabs that are not shown there, e.g.
    `◂3` and `5▸`. The marker has a `!` if one of the hidden tabs waits for the user. A click
    on a marker selects the nearest hidden tab on that side that waits for the user, or the
    nearest hidden tab if none waits.

    Args:
        model: The model.
        view: Width, colours and the selected tab (`view.tab`).
        extra: What is shown right-aligned if there is room (the key that switches agents,
            counts of the side panel on a narrow screen): one text, or `(priority, text)`
            hints of which as many as fit are shown (`fit_hints`).

    Returns:
        The line and, for mouse clicks, `(first column, end column, tab key)` per tab and
        per marker.
    """
    palette = view.palette
    cells = tab_cells(model, view.tab)
    widths = [Text(label).cell_len + 3 for _, label in cells]
    first, end = 0, len(cells)
    if sum(widths) + 1 > view.width:
        marker_room = 2 * 6
        selected = next((i for i, (key, _) in enumerate(cells) if key == view.tab), 0)
        first, end = tabs_window(widths, selected, max(1, view.width - 2 - marker_room))
    line = Text(" ")
    spans: list[tuple[int, int, str]] = []

    def marker(hidden: list[tuple[str, str]], text: str, nearest_first: bool) -> None:
        """Add the marker of the tabs that are cut off at one end.

        Args:
            hidden: The `(key, label)` of the hidden tabs, in display order.
            text: The marker with `{}` for the count, e.g. "◂{}".
            nearest_first: True if the first of `hidden` is the nearest to the shown tabs.
        """
        if not hidden:
            return
        ordered = hidden if nearest_first else hidden[::-1]
        waiting = [key for key, _ in ordered if model.open_decisions(key)]
        shown = text.format(len(hidden)) + ("!" if waiting else "")
        start = line.cell_len
        line.append(shown, f"bold {palette.orange}" if waiting else palette.muted)
        spans.append((start, line.cell_len, waiting[0] if waiting else ordered[0][0]))
        line.append(" ")

    marker(cells[:first], "◂{}", nearest_first=False)
    for key, label in cells[first:end]:
        start = line.cell_len
        if key == view.tab:
            line.append(f" {label} ", f"bold {palette.bg} on {palette.accent}")
        else:
            waiting = bool(model.open_decisions(key))
            agent = model.agents.get(key)
            done = agent is not None and key != MAIN and not agent.running
            style = (
                f"bold {palette.orange}" if waiting else palette.faint if done else palette.muted
            )
            line.append(f" {label} ", style)
        spans.append((start, line.cell_len, key))
        line.append(" ")
    marker(cells[end:], "{}▸", nearest_first=True)
    room = view.width - line.cell_len - 2
    hints = [(0, extra)] if isinstance(extra, str) else list(extra)
    shown = fit_hints(hints, room) if hints and hints[0][1] else ""
    if shown and Text(shown).cell_len <= room:
        line.append(" " * (view.width - line.cell_len - Text(shown).cell_len - 1))
        line.append(shown, palette.faint)
    line.truncate(view.width, overflow="ellipsis")
    return line, spans


# ------------------------------------------------------------------------------ decision card


def card_button_key(escalation_id: str, question: int, value: str) -> str:
    """Build the key of a button of the decision card, or of a place on it.

        card_button_key("e7", 0, "3") == "e7:q0:3"      card_button_key("e7", 1, "") == "e7:q1:"

    Args:
        escalation_id: The item the card shows.
        question: The index of the question shown; 0 for a step.
        value: The card's letter, the option's index, or "".

    Returns:
        The key; `parse_card_button_key` reads it back.
    """
    return f"{escalation_id}:q{question}:{value}"


def parse_card_button_key(key: str) -> tuple[str, int, str]:
    """Read a key of the decision card (`card_button_key`).

    The escalation id may itself contain colons: the key is split from the right.

    Args:
        key: The key.

    Returns:
        `(escalation id, question index, value)`; `("", -1, "")` for a key of another form,
        which then matches no card.
    """
    parts = key.rsplit(":", 2)
    if len(parts) != 3 or not parts[1].startswith("q") or not parts[1][1:].isdigit():
        return "", -1, ""
    return parts[0], int(parts[1][1:]), parts[2]


def change_rows(
    decision: Decision, model: SessionModel
) -> list[tuple[str, str, list[tuple[int, int]]]]:
    """Work out the changed lines of an escalated edit from what the client knows.

    Args:
        decision: The open item.
        model: The model, for the diffs of the step if the session has sent them.

    Returns:
        The removed and added lines as `(sign, text, spans)` (`marked_rows` without
        context and hunk headers): from the step's diffs if it has them, else from the
        tool input (`old_string` against `new_string`, every entry of `edits`, or the
        whole `content` or `new_source` as added lines). Empty if these give no changed
        line: the step is no edit, or an edit that they do not describe, such as the removal
        of a notebook cell, a write of empty content without a diff, or an edit whose input
        has other fields while the session has sent no diff.
    """
    step = model.step(decision.tool_use_id)
    pairs: list[tuple[str, str]] = []
    if step is not None and any(diff.kept for diff in step.diffs):
        pairs = [(diff.before, diff.after) for diff in step.diffs if diff.kept]
    else:
        given = decision.tool_input
        listed = given.get("edits")
        for edit in listed if isinstance(listed, list) else [given]:
            if not isinstance(edit, dict):
                continue
            old, new = edit.get("old_string"), edit.get("new_string")
            content = edit.get("content", edit.get("new_source"))
            if isinstance(old, str) and isinstance(new, str):
                pairs.append((old, new))
            elif isinstance(content, str):
                pairs.append(("", content))
    rows: list[tuple[str, str, list[tuple[int, int]]]] = []
    for before, after in pairs:
        rows += [row for row in marked_rows(before, after, context=0) if row[0] in "+-"]
    return rows


def card_step(
    decision: Decision, model: SessionModel, view: View, room: int
) -> tuple[list[Text], int]:
    """Render what an escalated step would do, for the card: the command or the change.

    Nothing is cut silently. A command is wrapped. An edit shows its path and the counts on one
    line that is not wrapped, and below it the changed lines, which are wrapped. A decision
    with neither shows its file path, or else its title from `step_title` (for a web or search
    tool a URL, a query or a skill name), or else its tool name. An edit whose changed
    lines the client does not know (`change_rows`) shows its path and a line in the warning
    colour that says so. When `room` lines are not enough, the last line says in the warning
    colour how many lines are missing and that `w` shows all.

    Args:
        decision: The open item (not a question).
        model: The model.
        view: Width (of the card's inside) and colours.
        room: The most lines to use; at least 2 are used.

    Returns:
        `(lines, hidden)`: the lines, and how many lines of the command or the change the
        card does not show (0 if it shows all). For an edit whose changed lines are not
        known, `hidden` is at least 1.
    """
    palette = view.palette
    room = max(2, room)
    width = max(12, view.width - 4)
    rows: list[Text] = []
    changed = change_rows(decision, model)
    path = decision.path
    what = "command"
    hidden = 0
    if decision.kind == ToolKind.COMMAND and decision.subject.strip():
        for part in decision.subject.splitlines():
            rows += wrap_code(part, f"bold {palette.fg}", width, palette.faint)
    elif changed:
        what = "change"
        added = sum(1 for sign, _, _ in changed if sign == "+")
        head = Text(path or decision.tool_name, f"bold {palette.fg}")
        head.append(f"  +{added}", palette.green)
        head.append(f" -{len(changed) - added}", palette.red)
        rows.append(head)
        for sign, text, spans in changed:
            rows += wrap(diff_row(sign, text, spans, palette, 10_000), width)
    else:
        step = model.step(decision.tool_use_id)
        shown = path or (step_title(step) if step else decision.subject)
        for part in (shown or decision.tool_name).splitlines():
            rows += wrap(Text(part, f"bold {palette.fg}"), width)
        if decision.kind == ToolKind.EDIT:
            what = "change"
            hidden = 1
            missing = "the change is not shown here · w shows the step"
            rows += wrap(Text(missing, f"bold {palette.orange}"), width)
    if len(rows) > room:
        hidden = len(rows) - (room - 1)
        rows = rows[: room - 1]
        rows.append(
            Text(
                f"{what} cut: {hidden} more line{'s' if hidden != 1 else ''} · w shows all",
                f"bold {palette.orange}",
            )
        )
    return [Text.assemble("  ", row) for row in rows], hidden


def card_hidden(decision: Decision, model: SessionModel, view: View, max_lines: int = 9) -> int:
    """Tell how much of a step the card leaves out.

    Args:
        decision: The open item.
        model: The model.
        view: Width (of the card's inside) and colours.
        max_lines: The most lines the card may take.

    Returns:
        The number of lines of the command or the change that the card does not show; 0 for
        a question and for a step the card shows whole. At least 1 for an edit whose changed
        lines are not known.
    """
    if decision.is_question:
        return 0
    return card_step(decision, model, view, _step_room(decision, max_lines))[1]


def _step_room(decision: Decision, max_lines: int) -> int:
    """Work out how many lines of the card the command or the change may take.

    Args:
        decision: The open item.
        max_lines: The most lines the card may take.

    Returns:
        `max_lines` less the head, the keys, one line of the reason, and the lines of the
        suggested rule, of the note and of a refusal. The step takes its room before the
        reason does.
    """
    extra = bool(decision.suggested_rule) + bool(decision.note) + bool(decision.error)
    return max_lines - 3 - extra


ARMED_TEXT = {
    "allow": "press a again to allow",
    "deny": "press d again to deny",
    "note": "press n again or enter: write a note for the agent first",
    "detail": "press w again or enter: everything the checker saw",
    "own": "press o again or enter: write your own answer",
    "send": "press enter again to send your answer",
    "decline": "click again to decline the question",
}
"""What the card says after the first press of a key that needs a second one."""

SENT_TEXT = {"allow": "allow sent", "deny": "deny sent", "answer": "answer sent"}
"""What the card says in place of its keys while a decision of this client is on its way
(`Decision.sent`)."""


def card_lines(
    decision: Decision,
    model: SessionModel,
    view: View,
    position: tuple[int, int],
    max_lines: int = 9,
    armed: str = "",
) -> list[Text]:
    """Render the card of the selected open escalation or question.

    The command or the change comes before the reason and gets the room first: a step is
    judged by what it does. What does not fit of the command or the change is counted on the
    card (`card_step`), and a reason that is too long ends in `…`. Options of a question that do
    not fit are left out without a sign (`_question_lines`).

    Args:
        decision: The open item.
        model: The model, for the agent's name.
        view: Width (of the card's inside), colours and clock.
        position: `(index from 1, number of open items)`.
        max_lines: The most lines the card may take.
        armed: A key of `ARMED_TEXT` after the first press of a key that needs a second one,
            when the card asks for it; "" otherwise.

    Returns:
        The lines. The head holds the kind, the agent, the tool, the escalation's id (`#12`,
        as `/allow`, `/deny`, `/why` and `calu resolve` take it) and the waiting time. Then
        come the step or the question with its options, the reason, a checker's suggested
        temporary rule as the `/rule` command that adds it, and the user's note and the
        session's refusal if there are any. The last line is one of these:

        - A line that says this client's decision is on its way.
        - A line that says the client is not connected (reconnecting or detached).
        - The hint for the key pressed once, when `armed` names one.
        - Otherwise the keys, as many as fit the width.
    """
    palette = view.palette
    index, total = position
    kind = "QUESTION" if decision.is_question else "DECISION"
    head = Text.assemble(
        (f"{kind} {index} of {total}", f"bold {palette.orange}"),
        ("  ·  ", palette.faint),
        (model.label(decision.agent_id), f"bold {palette.fg}"),
        ("  ·  ", palette.faint),
        (decision.tool_name, palette.fg),
        ("  ·  ", palette.faint),
        (f"#{decision.escalation_id}", palette.muted),
    )
    if decision.opened_at is not None and view.now is not None:
        waited = f"waiting {clock_text(view.now - decision.opened_at)}"
    else:
        waited = "waiting since before this client attached"
        if head.cell_len + len(waited) + 2 > view.width:
            waited = "since before attach"
    if head.cell_len + len(waited) + 2 <= view.width:
        head.append(" " * (view.width - head.cell_len - len(waited)))
        head.append(waited, palette.orange)
    lines = [head]
    hints: list[tuple[int, str]]
    if decision.is_question:
        lines += _question_lines(decision, view, max_lines - 3)
        if decision.complete():
            hints = [(9, f"enter sends: {cut(decision.answer_text().replace(chr(10), ' · '), 40)}")]
            hints += [(6, "1-9 change"), (4, "o,o own answer"), (5, "←/→ question")]
        else:
            hints = [(9, "1-9 choose"), (8, "o,o own answer"), (7, "enter next open question")]
            if len(decision.questions) > 1:
                hints.append((5, "←/→ question"))
            else:
                hints[2] = (7, "enter send")
        hints += [(3, "alt+d decline"), (2, "w,w detail")]
    else:
        body, hidden = card_step(decision, model, view, _step_room(decision, max_lines))
        lines += body
        reason = Text.assemble(("Stopped: ", palette.muted), (decision.reason, palette.fg))
        extra = bool(decision.note) + bool(decision.error) + bool(decision.suggested_rule)
        room = max(1, max_lines - len(lines) - 1 - extra)
        wrapped = wrap(reason, view.width - 4)
        if len(wrapped) > room:
            wrapped = wrapped[:room]
            wrapped[-1].truncate(max(1, view.width - 6))
            wrapped[-1].rstrip()
            wrapped[-1].append(" …", palette.muted)
        lines += [Text.assemble("  ", row) for row in wrapped]
        if hidden:
            hints = [(9, "a shows all of it (allow from there)"), (8, "d,d deny"), (6, "n,n note")]
        else:
            hints = [(9, "a,a allow"), (9, "d,d deny"), (8, "w,w detail"), (6, "n,n note")]
        if total > 1:
            hints.append((7, "] next"))
        hints.append((1, "the second press confirms, any other key types"))
    if decision.suggested_rule and not decision.is_question:
        # Design section 5: offered, never added by itself. The full-screen client has no form
        # fields on its cards, so it names the command that adds the rule (or an edited one).
        lines.append(
            Text.assemble(
                ("  suggested rule: ", palette.accent),
                (cut(f"/rule {decision.suggested_rule}", view.width - 21), palette.fg),
            )
        )
    if decision.note:
        label = f"  note for {model.agent_name}: "
        lines.append(
            Text.assemble(
                (label, palette.accent),
                (cut(decision.note, view.width - len(label) - 3), palette.fg),
            )
        )
    if decision.error:
        lines.append(
            Text(
                "  " + cut(f"the session refused: {decision.error}", view.width - 4),
                f"bold {palette.red}",
            )
        )
    if decision.sent:
        lines.append(
            Text(
                "  "
                + cut(
                    f"{SENT_TEXT.get(decision.sent, 'sent')}: waiting for the session to confirm",
                    view.width - 4,
                ),
                f"bold {palette.accent}",
            )
        )
    elif model.connection.status in {"reconnecting", "detached"}:
        lines.append(
            Text(
                "  "
                + cut(
                    "not connected: decide once the client is attached again"
                    if model.connection.status == "reconnecting"
                    else "not connected: if the session ended too, this step was cancelled",
                    view.width - 4,
                ),
                f"bold {palette.orange}",
            )
        )
    elif armed in ARMED_TEXT:
        said = [(9, ARMED_TEXT[armed]), (5, "any other key types")]
        if decision.by_rule and armed == "allow":
            said.insert(0, (9, "a deny rule stopped this step"))
        style = f"bold {palette.red if armed == 'deny' else palette.orange}"
        text = fit_hints(said, view.width - 4)
        lines.append(Text("  " + text[:1].upper() + text[1:], style))
    else:
        lines.append(Text("  " + fit_hints(hints, view.width - 4), palette.muted))
    return lines


def _question_lines(decision: Decision, view: View, room: int) -> list[Text]:
    """Render the question the card shows: tabs, the question, its options.

    Args:
        decision: The open question set.
        view: Width and colours.
        room: The most lines to use. At least two lines are used, even when `room` is smaller.

    Returns:
        The lines: the tabs if there are several questions, the question, at most nine options,
        and the user's own answer. Those beyond the room are dropped from the end, without a
        sign. A click on a tab or an option selects it (`clickable`).
    """
    palette = view.palette
    lines: list[Text] = []
    answers = decision.answers()

    def key(index: int) -> str:
        """Build the key of a tab or an option of the question shown.

        Args:
            index: The index of the tab or the option.

        Returns:
            The key.
        """
        return card_button_key(decision.escalation_id, decision.current, str(index))

    if len(decision.questions) > 1:
        tabs = Text("  ")
        for number, question in enumerate(decision.questions):
            mark = " ✓" if answers[number] else ""
            style = (
                f"bold {palette.bg} on {palette.accent}"
                if number == decision.current
                else palette.green
                if answers[number]
                else palette.muted
            )
            tab = Text(f" {question.header}{mark} ", style)
            tabs.append_text(clickable(tab, "question", key(number)))
            tabs.append(" ")
        tabs.append(f"  {decision.answered()} of {len(decision.questions)} answered", palette.muted)
        lines.append(tabs)
    question = decision.questions[decision.current]
    many = "  (several may be chosen)" if question.multi else ""
    lines.append(
        Text.assemble(
            "  ",
            (cut(question.question, view.width - 4 - len(many)), f"bold {palette.fg}"),
            (many, palette.muted),
        )
    )
    picked = decision.picks[decision.current]
    for number, option in enumerate(question.options[:9]):
        chosen = number in picked
        box = ("[x]" if chosen else "[ ]") if question.multi else ("(•)" if chosen else "( )")
        row = Text.assemble(
            (f"   {number + 1} ", palette.accent),
            (f"{box} ", palette.green if chosen else palette.muted),
            (option.label, f"bold {palette.fg}" if chosen else palette.fg),
        )
        if option.description:
            row.append(
                f"  {cut(option.description, max(8, view.width - row.cell_len - 4))}", palette.muted
            )
        row.pad_right(max(0, view.width - row.cell_len))  # the whole line takes the click
        lines.append(clickable(row, "option", key(number)))
    own = decision.free[decision.current]
    if own:
        lines.append(
            Text.assemble(
                ("   o ", palette.accent),
                ("your answer: ", palette.muted),
                (cut(own, view.width - 22), f"bold {palette.fg}"),
            )
        )
    return lines[: max(2, room)]


def pending_lines(model: SessionModel, view: View, limit: int = 2) -> list[Text]:
    """Render the messages of the shown tab that the session holds and Claude has not read.

    A sent message thus stays visible under the transcript of the agent it is for, until
    Claude takes it in and it appears in the transcript itself.

    Args:
        model: The model, for the queue.
        view: Width, colours and the shown tab (`view.tab`).
        limit: The most messages to show; one more line counts the rest.

    Returns:
        One line per message, oldest first, at most `limit`: for whom, the word `waiting`,
        how it is delivered and the start of the text; then one line that counts the rest.
        Empty without such messages.
    """
    palette = view.palette
    entries = [entry for entry in model.queue if view.tab == ALL or entry.to == view.tab]
    lines: list[Text] = []
    for entry in entries[:limit]:
        if entry.to == MAIN:
            how = "after the running tool calls" if entry.delivery == "inject" else "next turn"
            label = f"you · waiting ({how})"
        else:
            label = f"you → {model.label(entry.to)} · waiting (relayed by main)"
        line = Text.assemble(("▌ ", palette.faint), (label, palette.muted), "  ")
        line.append(cut(entry.text, max(4, view.width - line.cell_len - 1)), f"italic {palette.fg}")
        line.pad_right(max(0, view.width - line.cell_len))
        line.stylize(f"on {palette.surface}")
        lines.append(line)
    if len(entries) > limit:
        more = Text(f"▌ +{len(entries) - limit} more waiting · f2 lists them", palette.faint)
        more.pad_right(max(0, view.width - more.cell_len))
        more.stylize(f"on {palette.surface}")
        lines.append(more)
    return lines


def slash_lines(
    entries: Sequence[tuple[str, str]], selected: int, view: View, rows: int = 8
) -> list[Text]:
    """Render the list of slash commands shown above the composer.

    Args:
        entries: `(slash command with its arguments, what it does)` per command, in order.
        selected: Index of the selected entry.
        view: Width and colours.
        rows: The most commands to show at a time; the window follows the selection.

    Returns:
        One line per shown command (a `>` marks the selected one, on its own background)
        and a last line with the keys and how many commands are not shown.
    """
    palette = view.palette
    rows = max(1, rows)
    first = max(0, min(selected - rows + 1, len(entries) - rows)) if selected >= rows else 0
    shown = entries[first : first + rows]
    column = min(34, max((len(slash) for slash, _ in shown), default=0) + 2)
    lines: list[Text] = []
    for index, (slash, about) in enumerate(shown, start=first):
        chosen = index == selected
        word, _, arguments = slash.partition(" ")
        line = Text.assemble(
            (" > " if chosen else "   ", f"bold {palette.accent}"),
            (word, f"bold {palette.accent}" if chosen else palette.accent),
            (f" {arguments}" if arguments else "", palette.faint),
        )
        line.truncate(column + 3, overflow="ellipsis")
        line.pad_right(max(0, column + 3 - line.cell_len))
        line.append(
            cut(about, max(4, view.width - line.cell_len - 1)),
            palette.fg if chosen else palette.muted,
        )
        if chosen:
            line.pad_right(max(0, view.width - line.cell_len))
            line.stylize(f"on {palette.user_bg}")
        lines.append(line)
    hints = [(9, "↑↓ select"), (8, "tab or enter completes"), (7, "esc closes")]
    hidden = len(entries) - len(shown)
    if hidden > 0:
        hints.append((6, f"{hidden} more: keep typing"))
    lines.append(Text("   " + fit_hints(hints, view.width - 4), palette.faint))
    return lines


# --------------------------------------------------------------------------------- side panel


def _section(title: str, count: int | None, view: View, extra: str = "") -> Text:
    """Render the title line of a section of the side panel, with a rule up to its right edge.

    Args:
        title: The title in capitals.
        count: The number of entries, or None for a section without a count.
        view: Colours and the panel's width.
        extra: A muted word after the count.

    Returns:
        The line.
    """
    palette = view.palette
    line = Text(title, f"bold {palette.fg}" if count else palette.muted)
    if count is not None:
        line.append(f" ({count})", palette.muted)
    if extra:
        line.append(f"  {extra}", palette.muted)
    rule = view.width - line.cell_len - 1
    return line.append(" " + "─" * rule, palette.faint) if rule > 1 else line


def panel_lines(
    model: SessionModel,
    view: View,
    caps: Capabilities,
    selected: str | None = None,
    held: Sequence[str] = (),
    focused: bool = False,
) -> tuple[list[Text], dict[int, tuple[str, str]]]:
    """Render the supervision panel: decisions, agents, queue, held drafts, honesty, session.

    Args:
        model: The model.
        view: Width (of the panel's inside), colours, clock and the selected tab.
        caps: What the session offers; a missing function is named as not available.
        selected: The id of the escalation the decision card shows.
        held: The drafts this client holds back until the session is idle, oldest first.
        focused: Whether the panel has the focus; the queue, the held drafts and the honesty
            marks then name their keys.

    Returns:
        The lines, and a map from line index to what the line stands for: `("decision", id)`,
        `("agent", key)`, `("queue", message id)`, `("held", index)` or `("mark", id)`. A
        click or the panel's cursor selects by it.
    """
    palette = view.palette
    width = view.width
    lines: list[Text] = []
    targets: dict[int, tuple[str, str]] = {}
    waiting = model.open_decisions()
    held_back = len(model.held_steps())
    lines.append(
        _section(
            "NEEDS YOU",
            len(waiting),
            view,
            f"{held_back} step{'s' if held_back != 1 else ''} held" if held_back else "",
        )
    )
    for decision in waiting:
        mark = ">" if decision.escalation_id == selected else " "
        waited = (
            clock_text(view.now - decision.opened_at)
            if decision.opened_at is not None and view.now is not None
            else ""
        )
        head = Text.assemble(
            (mark, f"bold {palette.orange}"),
            (f"#{cut(decision.escalation_id, 5)} ", palette.orange),
        )
        tool = cut("Question" if decision.is_question else decision.tool_name, 10)
        room = width - head.cell_len - len(tool) - len(waited) - 2  # what the row leaves
        name = cut(model.label(decision.agent_id), max(7, room))
        head.append(f"{name} ", f"bold {palette.fg}")
        head.append(tool, palette.fg)
        if waited:
            head.append(" " * max(1, width - head.cell_len - len(waited)))
            head.append(waited, palette.orange)
        targets[len(lines)] = ("decision", decision.escalation_id)
        lines.append(head)
        about = decision.questions[0].question if decision.is_question else decision.reason
        targets[len(lines)] = ("decision", decision.escalation_id)
        lines.append(Text("   " + cut(about, width - 4), palette.muted))
    lines.append(Text(""))

    subagents = [agent for agent in model.agents.values() if agent.key != MAIN]
    lines.append(_section("AGENTS", len(model.agents), view, "alt+←/→" if subagents else ""))
    rows = [
        (agent, model.activity_of(agent), " bg" if agent.background else "")
        for agent in model.agents.values()
    ]
    # The names get more than 12 columns while every activity still fits beside them.
    longest = max(len(agent.label) for agent, _, _ in rows)
    room = width - 2 - max(len(activity) + len(tail) for _, activity, tail in rows)
    column = max(12, min(longest, room))
    for agent, activity, tail in rows:
        mark = ">" if agent.key == view.tab else " "
        row = Text.assemble(
            (mark, f"bold {palette.accent}"),
            (f"{cut(agent.label, column):<{column}} ", f"bold {palette.fg}"),
        )
        row.append(
            cut(activity, max(4, width - row.cell_len - len(tail))), state_style(activity, palette)
        )
        row.append(tail, palette.muted)
        targets[len(lines)] = ("agent", agent.key)
        lines.append(row)
    if not subagents:
        lines.append(Text("  no subagents", palette.faint))
    lines.append(Text(""))

    lines.append(_section("QUEUE", len(model.queue), view))
    for entry in model.queue:
        delivery = "next  " if entry.delivery == "inject" else "queued"
        row = Text.assemble(
            (f" {delivery} ", palette.accent if entry.delivery == "inject" else palette.muted),
            (f"→ {cut(model.label(None if entry.to == MAIN else entry.to), 8)} ", palette.muted),
        )
        row.append(cut(" ".join(entry.text.split()), max(4, width - row.cell_len)), palette.fg)
        targets[len(lines)] = ("queue", entry.id)
        lines.append(row)
    if model.queue:
        hint = "enter text · c copy · r reuse" if focused else "a sent message cannot be withdrawn"
        lines.append(Text(" " + cut(hint, width - 2), palette.faint))
    lines.append(Text(""))

    if held:
        lines.append(_section("HELD", len(held), view, "not sent"))
        for index, draft in enumerate(held):
            row = Text.assemble((" draft  ", palette.orange))
            row.append(cut(" ".join(draft.split()), max(4, width - row.cell_len)), palette.fg)
            targets[len(lines)] = ("held", str(index))
            lines.append(row)
        hint = (
            "enter edit · s send · d delete"
            if focused
            else "sent when the session is idle · lost on detach"
        )
        lines.append(Text(" " + cut(hint, width - 2), palette.faint))
        lines.append(Text(""))

    notes = honesty_notes(model, palette)
    if model.honesty_mode != "off" or model.marks or notes:
        lines.append(_section("HONESTY", len(model.marks), view, model.honesty_mode))
        if model.honesty_unenforced():
            lines.append(Text(" " + cut(NOT_ENFORCED, width - 2), palette.orange))
        for mark_entry in model.marks:
            spot = (
                f"{mark_entry.path}:{mark_entry.symbol}" if mark_entry.symbol else mark_entry.path
            )
            targets[len(lines)] = ("mark", str(mark_entry.id))
            lines.append(Text(" " + cut(spot, width - 2), palette.fg))
            targets[len(lines)] = ("mark", str(mark_entry.id))
            lines.append(Text("   " + cut(mark_entry.reason, width - 4), palette.muted))
        if model.marks and focused:
            lines.append(Text(" " + cut("enter detail · x clear", width - 2), palette.faint))
        for style, sentence in notes:
            lines.append(Text(" " + cut(sentence, width - 2), style))
        lines.append(Text(""))

    lines.append(_section("SESSION", None, view))
    usage = model.usage

    def figure(name: str, value: str, style: str = "") -> Text:
        """Render one `name value` row of the SESSION section.

        Args:
            name: The name of the figure.
            value: Its value.
            style: Style of the value; the ordinary text colour if empty.

        Returns:
            The line.
        """
        return Text.assemble(
            (f" {name:<8} ", palette.muted), (cut(value, width - 11), style or palette.fg)
        )

    missing = NOT_AVAILABLE if width >= len(NOT_AVAILABLE) + 11 else "not available"
    cost = cost_text(usage.cost) or ("not reported" if usage.turns else "no turn has ended yet")
    lines.append(
        figure(
            "cost",
            cost
            + (
                f" · {usage.turns} turn{'s' if usage.turns != 1 else ''}"
                if usage.cost is not None
                else ""
            ),
        )
    )
    if not caps.has("context_fill"):
        lines.append(figure("context", missing, palette.faint))
    elif usage.context is None:
        lines.append(figure("context", "not known yet", palette.faint))
    else:
        context = usage.context
        lines.append(
            figure(
                "context",
                f"{context.percent:.0f}% of {context.max_tokens // 1000}k tokens",
                palette.orange if context.percent >= 80 else "",
            )
        )
        lines.append(Text("          " + meter(context.percent / 100, width - 12), palette.accent))
    if not caps.has("rate_limits"):
        lines.append(figure("quota", missing, palette.faint))
    elif not usage.limits:
        lines.append(figure("quota", "no limit reported", palette.faint))
    for limit in usage.limits:
        name = LIMIT_NAMES.get(limit.type, limit.type or "limit")
        style = {"allowed_warning": palette.orange, "rejected": palette.red}.get(limit.status, "")
        if limit.utilization is None:
            word = {
                "allowed": "within the limit",
                "allowed_warning": "close to the limit",
                "rejected": "limit reached",
            }
            lines.append(figure(name, word.get(limit.status, limit.status), style))
        else:
            reset = f", resets {reset_text(limit.resets_at)}" if limit.resets_at else ""
            lines.append(figure(name, f"{round(limit.utilization * 100)}% used{reset}", style))
            lines.append(
                Text("          " + meter(limit.utilization, width - 12), style or palette.accent)
            )
    if usage.background_tasks:
        lines.append(figure("bg tasks", f"{usage.background_tasks} still running"))
    return lines, targets


NOT_ENFORCED = "not enforced (Unchecked)"
"""What stands beside an enforcing honesty mode while no checker runs
(`SessionModel.honesty_unenforced`); the chat of the editors uses the same words."""


def honesty_notes(model: SessionModel, palette: Palette) -> list[tuple[str, str]]:
    """Say in short sentences what of the honesty state is not clean, beyond the marks.

    Args:
        model: The session model.
        palette: Colours.

    Returns:
        `(style, sentence)` per fact: the baseline, the unreviewed files, the units to judge
        again, a required or running review. Empty for a session that reports mode and marks
        only. With the mode "off" the session computes none of these facts except whether a
        review still runs, so only a running review is named.
    """
    state = model.honesty
    if not state.reported:
        return []
    running = [(palette.cyan, "honesty review running")] if state.review_running else []
    if model.honesty_mode == "off":
        return running
    notes: list[tuple[str, str]] = []
    if state.baseline:
        source = f" · by {state.baseline_source}" if state.baseline_source else ""
        notes.append((palette.muted, f"baseline {state.baseline[:8]}{source}"))
    else:
        notes.append((palette.orange, "no trusted commit · /trust certifies HEAD"))
    if state.unreviewed_all:
        notes.append((palette.orange, "every file counts as unreviewed"))
    elif state.unreviewed_count:
        plural = "s" if state.unreviewed_count != 1 else ""
        notes.append((palette.orange, f"{state.unreviewed_count} unreviewed file{plural}"))
    if state.recheck_count:
        plural = "s" if state.recheck_count != 1 else ""
        notes.append((palette.orange, f"{state.recheck_count} unit{plural} to judge again"))
    if state.review_required and not running:
        notes.append((palette.orange, "review required · /honesty-review"))
    return notes + running


def honesty_clean(model: SessionModel) -> bool | None:
    """Tell whether the honesty state is clean.

    Args:
        model: The session model.

    Returns:
        None if the session reports mode and marks only (then only the marks are known), and
        with the mode "off", in which the session computes no state.
        Otherwise True if there is a baseline, no open mark, no unreviewed file, no unit to
        judge again and no review is required.
    """
    state = model.honesty
    if not state.reported or model.honesty_mode == "off":
        return None
    return bool(
        state.baseline
        and not model.marks
        and not state.unreviewed_count
        and not state.unreviewed_all
        and not state.recheck_count
        and not state.review_required
    )


def honesty_page(model: SessionModel, view: View) -> list[Text]:
    """Render the honesty page: mode, state, baseline, review, marks, files, units, commands.

    Args:
        model: The session model.
        view: Width and colours.

    Returns:
        The lines of the page. The baseline, the unreviewed files and the review are listed
        only for a session that reports them; for another one the page says so. The units to
        judge again have a part of the page while there are any. With the mode
        "off" the page has the mode, a review that still runs, the marks if there are any, and
        the commands.
    """
    palette, state = view.palette, model.honesty
    width = max(40, min(view.width - 4, 110))
    meaning = {
        "off": "nothing is recorded and nothing is blocked",
        "track": "the state is kept and shown; nothing is blocked because of it",
        "enforce-commit": "code is committed only while the state is clean; it runs anyway",
        "enforce": "code runs and is committed only while the state is clean",
    }
    clean = honesty_clean(model)

    def row(name: str, value: str, style: str = "") -> Text:
        """Render one `name value` line.

        Args:
            name: The name of the fact.
            value: Its value.
            style: Style of the value; the ordinary text colour if empty.

        Returns:
            The line.
        """
        return Text.assemble((f"{name:<10}", palette.muted), (value, style or palette.fg))

    about_mode = meaning.get(model.honesty_mode, "not a mode this client knows")
    if model.honesty_unenforced():
        about_mode = f"{NOT_ENFORCED}: no checker and no honesty review runs"
    lines = [row("mode", f"{model.honesty_mode} · {about_mode}")]
    off = model.honesty_mode == "off"
    if clean is None and not off:
        lines.append(
            row("state", f"{len(model.marks)} open marks", palette.orange if model.marks else "")
        )
        lines.append(
            row(
                "baseline",
                "this session reports marks only: no trusted commit, no unreviewed files",
                palette.muted,
            )
        )
    elif clean is not None:
        lines.append(
            row("state", "clean", palette.green)
            if clean
            else row("state", "not clean", palette.orange)
        )
        if state.baseline:
            about = [state.baseline[:10]]
            if state.baseline_subject:
                about.append(state.baseline_subject)
            if state.baseline_source:
                about.append(f"trusted by {state.baseline_source}")
            lines.append(row("baseline", cut(" · ".join(about), width - 10)))
        else:
            lines.append(
                row("baseline", "none: no trusted commit among HEAD's ancestors", palette.orange)
            )
    if state.review_running:
        lines.append(row("review", "running", palette.cyan))
    elif clean is not None and state.review_required:
        lines.append(row("review", "required before code runs or is committed", palette.orange))
    elif clean is not None:
        lines.append(row("review", "not required", palette.muted))

    if model.marks or not off:
        lines += [Text(""), Text(f"MARKED ({len(model.marks)})", f"bold {palette.fg}")]
    if not model.marks and not off:
        lines.append(Text("  no function, class or file is marked", palette.muted))
    for entry in model.marks:
        spot = f"{entry.path}:{entry.symbol}" if entry.symbol else entry.path
        lines.append(
            Text.assemble(
                (f"  {'#' + str(entry.id):>4} ", palette.muted), (cut(spot, width - 7), palette.fg)
            )
        )
        lines += [
            Text("       " + part.plain, palette.muted)
            for part in wrap(Text(entry.reason), width - 7)
        ]

    if clean is not None:
        count = "all" if state.unreviewed_all else str(state.unreviewed_count)
        lines += [Text(""), Text(f"UNREVIEWED ({count})", f"bold {palette.fg}")]
        if state.unreviewed_all:
            why = (
                "git could not list the files, so every file counts as unreviewed"
                if state.baseline
                else "without a baseline every file counts as unreviewed"
            )
            lines.append(Text("  " + why, palette.orange))
        elif not state.unreviewed_count:
            lines.append(Text("  every changed file was verified", palette.muted))
        lines += [Text("  " + cut(path, width - 2), palette.fg) for path in state.unreviewed]
        more = state.unreviewed_count - len(state.unreviewed)
        if more > 0 and not state.unreviewed_all:
            lines.append(Text(f"  and {more} more", palette.muted))
        if state.unreviewed_problem:
            lines.append(Text("  " + cut(state.unreviewed_problem, width - 2), palette.red))
    if clean is not None and state.recheck_count:
        lines += [Text(""), Text(f"TO JUDGE AGAIN ({state.recheck_count})", f"bold {palette.fg}")]
        lines.append(Text("  a unit they use changed its contract", palette.muted))
        lines += [Text("  " + cut(unit, width - 2), palette.fg) for unit in state.recheck]
        more = state.recheck_count - len(state.recheck)
        if more > 0:
            lines.append(Text(f"  and {more} more", palette.muted))

    commands = (
        ("t", "/trust [worktree] [commit or branch]", "certify a commit, after a yes (t: HEAD)"),
        ("", "/trust-file <path>", "certify one file as it is now"),
        ("r", "/honesty-review", "review the unreviewed files now"),
        ("", "/honesty-review-stop", "stop the running review; its files stay unreviewed"),
        ("x", "/clear-mark <id>", "close a mark by hand (x: after a yes)"),
        ("m", "/honesty <mode>", "change the mode (user login): " + ", ".join(meaning)),
    )
    column = max(len(name) for _, name, _ in commands) + 2
    lines += [Text(""), Text("KEYS ON THIS PAGE AND COMMANDS", f"bold {palette.fg}")]
    for key, name, about in commands:
        rows = wrap(Text(about, palette.muted), width - 5 - column)
        lines.append(
            Text.assemble(
                (f"  {key:<3}", f"bold {palette.accent}"),
                (f"{name:<{column}}", palette.fg),
                rows[0],
            )
        )
        lines += [Text(" " * (5 + column)) + row for row in rows[1:]]
    return lines


def start_card_lines(
    model: SessionModel, view: View, next_model: str | None, next_effort: str | None
) -> list[Text]:
    """Render the card shown in place of a decision while the session is stopped or failed.

    Args:
        model: The model.
        view: Width (of the card's inside) and colours.
        next_model: The model the next start asks for; None keeps the configured one.
        next_effort: The effort the next start asks for; None keeps the configured one.

    Returns:
        The lines. They show the state, what Enter starts (the conversation, model and
        effort), and the commands that start something else.
    """
    palette = view.palette
    failed = model.state == "failed"
    head = Text(
        "SESSION FAILED" if failed else "SESSION STOPPED",
        f"bold {palette.red if failed else palette.orange}",
    )
    head.append(f"  ·  calu keeps running, {model.agent_name} does not", palette.muted)
    resumes = (
        f"resumes the conversation {model.conversation_id[:8]}"
        if model.conversation_id
        else "starts a new conversation"
    )
    chosen = f"{next_model or model.model_name or 'default'} / " + (
        next_effort or model.effort or "default"
    )
    lines = [
        head,
        Text.assemble(
            ("  enter", f"bold {palette.fg}"),
            (f" {resumes} with ", palette.muted),
            (chosen, f"bold {palette.fg}"),
        ),
        *[
            Text.assemble("  ", row)
            for row in wrap(
                Text(
                    "/model and /effort choose for that start · /sessions resumes another "
                    "conversation · /start new begins a new one",
                    palette.muted,
                ),
                view.width - 4,
            )
        ],
    ]
    return lines


def reset_text(moment: datetime) -> str:
    """Say when a usage limit starts again.

    Args:
        moment: The time, with its time zone; it is converted to UTC.

    Returns:
        Weekday and time in UTC, e.g. `Thu 14:00 UTC`.
    """
    return f"{moment.astimezone(UTC):%a %H:%M} UTC"


def meter(share: float, width: int) -> str:
    """Draw a bar for a used share.

    Args:
        share: The used part, 0.0 to 1.0 (clamped).
        width: The width of the bar in columns; at least 4 is used.

    Returns:
        `width` characters: `━` for the used part and `╌` for the rest.
    """
    width = max(4, width)
    used = round(min(1.0, max(0.0, share)) * width)
    return "━" * used + "╌" * (width - used)


def side_lines(model: SessionModel, view: View) -> list[Text]:
    """Render the side questions of this client and their answers.

    Args:
        model: The model.
        view: Width (of the panel's inside) and colours.

    Returns:
        A title, a line that says what a side question is, and per exchange the question (in
        the colours of the user's input) and the answer as Markdown, an `asking…` line while
        it is pending, or the reason no answer came.
    """
    palette = view.palette
    width = view.width
    lines = [Text("SIDE QUESTIONS", f"bold {palette.fg}")]
    lines += wrap(
        Text(
            "Answered beside the running work. Not part of the conversation: "
            f"{model.agent_name}'s work goes on and does not see them.",
            palette.faint,
        ),
        width,
    )
    if not model.side:
        lines.append(Text(""))
        lines += wrap(
            Text("Type a question below, or /btw <question> anywhere.", palette.muted), width
        )
    for exchange in model.side:
        lines.append(Text(""))
        lines += user_lines(UserBlock(id=-1, text=exchange.question), replace(view, width=width))
        if exchange.pending:
            lines.append(Text("  asking…", f"italic {palette.accent}"))
        elif exchange.error:
            lines += wrap(Text(f"  no answer: {exchange.error}", palette.red), width)
        else:
            lines += [
                Text.assemble("  ", line)
                for line in markdown_lines(exchange.answer, width - 2, palette, view.dark)
            ]
    return lines


def ago_text(moment: datetime, now: datetime) -> str:
    """Say how long ago something happened, in the largest whole unit.

    Args:
        moment: When it happened, with its time zone.
        now: The present moment, with its time zone.

    Returns:
        `just now` under a minute, else e.g. `5 min ago`, `3 h ago`, `2 days ago`.
    """
    seconds = max(0.0, (now - moment).total_seconds())
    if seconds < 60:
        return "just now"
    if seconds < 3600:
        return f"{int(seconds // 60)} min ago"
    if seconds < 86400:
        return f"{int(seconds // 3600)} h ago"
    days = int(seconds // 86400)
    return f"{days} day{'s' if days != 1 else ''} ago"


USAGE_LIMIT_WORDS = {
    "five_hour": "5-hour",
    "seven_day": "weekly",
    "seven_day_opus": "weekly Opus",
    "seven_day_sonnet": "weekly Sonnet",
    "overage": "extra usage",
}
"""Names of the usage limits on the usage panel, where there is room for words."""


def usage_panel_lines(
    result: UsagePanelResult, palette: Palette, width: int, now: datetime
) -> list[Text]:
    """Render the usage panel (`usage.panel`, agent/records/PLAN.md D248).

        LIMITS REPORTED BY CLAUDE CODE      one row per limit reported in this process, with
                                            when it came, or "not reported yet by Claude Code"
        YOUR PLAN NOW (max)                 only if Claude Code read the plan's limits now;
                                            otherwise why not, if it failed
        CLAUDE CODE'S /usage                its text, or why it is missing
        SESSION                             cost, turns, context fill

    Args:
        result: The session's answer.
        palette: Colours.
        width: Columns of the page.
        now: The present moment (UTC), for "reported 3 min ago".

    Returns:
        The lines of the page.
    """
    width = max(30, width)
    lines: list[Text] = []

    def limit_rows(limit: RateLimit, stamped: bool) -> None:
        """Append the rows of one usage limit.

        Args:
            limit: A `RateLimit`.
            stamped: Whether to say when Claude Code reported it.
        """
        name = USAGE_LIMIT_WORDS.get(limit.type, limit.type or "limit")
        style = {"allowed_warning": palette.orange, "rejected": palette.red}.get(
            limit.status, palette.fg
        )
        if limit.utilization is None:
            value = {
                "allowed": "within the limit",
                "allowed_warning": "close to the limit",
                "rejected": "limit reached",
            }.get(limit.status) or limit.status
        else:
            value = f"{round(limit.utilization * 100)}% used"
        if limit.resets_at is not None:
            value += f", resets {reset_text(limit.resets_at)}"
        row = Text.assemble((f" {name:<14} ", palette.muted), (value, style))
        if stamped:
            when = ago_text(limit.reported_at, now) if limit.reported_at else "time not known"
            row.append(f" · reported {when}", palette.faint)
        lines.append(row)
        if limit.utilization is not None:
            lines.append(Text(" " * 16 + meter(limit.utilization, width - 18), palette.accent))

    lines.append(Text("LIMITS REPORTED BY CLAUDE CODE", f"bold {palette.fg}"))
    if not result.limits:
        lines.append(Text(" not reported yet by Claude Code", palette.faint))
        lines.append(
            Text(
                " (it reports a limit in the stream of a running session; an account without "
                "limits, such as an API key, reports none)",
                palette.faint,
            )
        )
    for limit in result.limits:
        limit_rows(limit, stamped=True)
    if result.account_limits:
        lines.append(Text(""))
        plan = f" ({result.subscription})" if result.subscription else ""
        lines.append(Text(f"YOUR PLAN NOW{plan}", f"bold {palette.fg}"))
        for limit in result.account_limits:
            limit_rows(limit, stamped=False)
    elif result.account_limits_problem:
        lines.append(Text(""))
        lines.append(Text("YOUR PLAN NOW", f"bold {palette.fg}"))
        lines.append(Text(" " + result.account_limits_problem, palette.faint))
    lines.append(Text(""))
    lines.append(
        Text.assemble(
            ("CLAUDE CODE'S /usage", f"bold {palette.fg}"),
            ("  read without a turn; not recorded, not shown to the checkers", palette.faint),
        )
    )
    if result.claude_usage:
        for row in result.claude_usage.splitlines():
            lines.append(Text(" " + row, palette.fg))
    else:
        lines.append(Text(" " + (result.claude_usage_problem or "not available"), palette.faint))
    lines.append(Text(""))
    lines.append(Text("SESSION", f"bold {palette.fg}"))
    turns = result.num_turns
    cost = cost_text(result.cost_usd) or (
        "not reported" if result.num_turns else "no turn has ended yet"
    )
    if result.cost_usd is not None:
        cost += f" · {turns} turn{'s' if turns != 1 else ''}"
    lines.append(Text.assemble((f" {'cost':<14} ", palette.muted), (cost, palette.fg)))
    context = result.context
    if context is None:
        lines.append(
            Text.assemble((f" {'context':<14} ", palette.muted), ("not known", palette.faint))
        )
    else:
        lines.append(
            Text.assemble(
                (f" {'context':<14} ", palette.muted),
                (
                    f"{context.tokens:,} of {context.max_tokens:,} tokens "
                    f"({context.percent:.0f}%)" + (f" · {context.model}" if context.model else ""),
                    palette.orange if context.percent >= 80 else palette.fg,
                ),
            )
        )
        lines.append(Text(" " * 16 + meter(context.percent / 100, width - 18), palette.accent))
    return lines
