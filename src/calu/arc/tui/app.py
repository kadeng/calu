"""`calu arc` on a terminal: the full-screen client of ARC (Textual).

    ┌ ARC  #calu-dev: release 0.2 this week ─────────────────────────────────────────────┐
    │ #calu-dev   3 │ 10:02 <frontend> I have pushed to main, ...    │ backend   idle      │
    │ #calu-ops     │ 10:03 <kai> both of you: rebase before ...     │ frontend  running   │
    │               │ 10:05 * backend-2 joined (a fork of backend)   │ kai       you       │
    │ > type a message, or /help                                                         │
    │ the answer to the last command                                                     │
    └────────────────────────────────────────────────────────────────────────────────────┘

The answer takes as many lines as it needs, up to half of the screen; a longer one scrolls
with the mouse wheel.

The app shows what `calu.arc.tui.client.ArcClient.snapshot` reads and hands every line
the person types to `ArcClient.run`. It reads again after each line that was carried out,
after a change of the channel in view and whenever `changed` returns. The caller makes
`changed` return when the database announces a change. All text of channels is shown as
text: no markup is interpreted, and control characters are shown as signs
(`calu.controls`). The colours are the full-screen session client's (`calu.tui.theme`).

Keys: Enter sends; Ctrl+N and Ctrl+P show the next and the previous channel (a click on a
channel does the same); F1 opens Textual's command palette, which can change the theme;
Ctrl+Q quits.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from typing import ClassVar

from rich.text import Text
from textual import on, work
from textual.app import App, ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Horizontal, VerticalScroll
from textual.events import Resize
from textual.widgets import Input, OptionList, RichLog, Static
from textual.widgets.option_list import Option

from calu.arc.model import ArcError, Message
from calu.arc.tui.client import ArcClient, Snapshot
from calu.controls import visible
from calu.tui.theme import CALU_DARK, CALU_LIGHT, DARK

CSS = """
Screen { layout: vertical; background: $background; color: $foreground; }
#arc-title { height: 1; background: $panel; padding: 0 1; }
#arc-body { height: 1fr; }
#arc-channels { width: 24; background: $surface; border: none; }
#arc-messages { width: 1fr; background: $background; padding: 0 1; }
#arc-members { width: 34; background: $surface; padding: 0 1; }
#arc-input { background: $surface; border: none; height: 1; }
#arc-answer { height: auto; max-height: 50%; background: $panel; }
#arc-note { height: auto; min-height: 1; color: $text-muted; padding: 0 1; }
#arc-note.-error { color: $error; }
"""


def message_text(message: Message) -> Text:
    """Render a message as one line of the message pane.

    Args:
        message: The message.

    Returns:
        The local time, then "<nick> text" for a line, "<nick → recipient> text" for a
        direct message, "* nick text" for a line in the third person and for an event.
        An event is dim as a whole. In the other lines, the nick of every person (sender
        "user", not only the one at this client) is bold. The text of a direct message is
        bold. Of a line in the third person, the text after the nick is italic.
    """
    time = message.created_at.astimezone().strftime("%H:%M")
    line = Text(f"{time} ", style="dim")
    nick = visible(message.nick)
    style = "bold" if message.sender == "user" else ""
    if message.kind == "say":
        line.append(f"<{nick}>", style=style)
        line.append(" " + visible(message.text))
    elif message.kind == "msg":
        line.append(f"<{nick} → {visible(message.to_nick)}>", style=style)
        line.append(" " + visible(message.text), style="bold")
    elif message.kind == "me":
        line.append(f"* {nick} ", style=style)
        line.append(visible(message.text), style="italic")
    else:
        line.append(f"* {nick} {visible(message.text)}", style="dim")
    return line


class MessageLog(RichLog):
    """The messages of the channel in view, wrapped at the width of their pane."""

    def __init__(self) -> None:
        """Create the empty log. `min_width` is 78 by default, also in a narrower pane."""
        super().__init__(id="arc-messages", wrap=True, markup=False, highlight=False, min_width=1)
        self._messages: Sequence[Text] = ()

    def show(self, messages: Sequence[Text]) -> None:
        """Replace what the log shows.

        Args:
            messages: The messages, oldest first.
        """
        self._messages = messages
        self.clear()
        for message in messages:
            self.write(message)

    def on_resize(self, event: Resize) -> None:
        """Write the messages again: a line is wrapped only when it is written.

        Args:
            event: The new size.
        """
        self.show(self._messages)


class ArcApp(App[None]):
    """The full-screen client of ARC."""

    TITLE = "calu arc"
    CSS = CSS
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("ctrl+n", "channel(1)", "next channel"),
        Binding("ctrl+p", "channel(-1)", "previous channel"),
        Binding("ctrl+q", "quit", "quit"),
    ]
    COMMAND_PALETTE_BINDING = "f1"
    """Textual's default, Ctrl+P, would take the key of the previous channel."""

    def __init__(self, client: ArcClient, changed: Callable[[], Awaitable[None]]) -> None:
        """Create the app.

        Args:
            client: Reads the screen's content and carries out the person's lines.
            changed: Returns when something may have changed in the store; the app then
                reads again. It is awaited over and over while the app runs.
        """
        super().__init__()
        self.client = client
        self._changed = changed
        self.snapshot = Snapshot()
        """What the screen shows now."""

    def compose(self) -> ComposeResult:
        """Build the title line, the three panes, the input line and the answer line.

        Yields:
            The widgets.
        """
        yield Static(id="arc-title")
        with Horizontal(id="arc-body"):
            yield OptionList(id="arc-channels")
            yield MessageLog()
            yield Static(id="arc-members")
        yield Input(placeholder="type a message, or /help", id="arc-input")
        with VerticalScroll(id="arc-answer", can_focus=False):
            yield Static(id="arc-note")

    async def on_mount(self) -> None:
        """Register calu's two themes, choose the dark one and start watching for changes.

        Side effects: registers both themes with the app; focuses the input line; as
        `refresh_view`; starts `_watch` as a worker.
        """
        self.register_theme(CALU_DARK)
        self.register_theme(CALU_LIGHT)
        self.theme = DARK
        self.query_one("#arc-input", Input).focus()
        await self.refresh_view()
        self._watch()

    @work(exclusive=True, group="watch")
    async def _watch(self) -> None:
        """Read the screen's content again each time `changed` returns, until the app ends."""
        while True:
            await self._changed()
            await self.refresh_view()

    async def refresh_view(self) -> None:
        """Read a snapshot and draw it.

        Side effects: as `ArcClient.snapshot` (the channel in view counts as read). A
        failure to read is shown on the answer line, and the screen keeps what it showed.
        """
        try:
            snapshot = await self.client.snapshot()
        except Exception as exc:
            self._note(f"cannot read the channels: {exc}", error=True)
            return
        self.snapshot = snapshot
        self._draw()

    def _draw(self) -> None:
        """Draw `snapshot` into the panes."""
        snapshot = self.snapshot
        title = Text("ARC", style="bold")
        if snapshot.channel:
            title.append(f"  {snapshot.channel}")
            if snapshot.topic:
                title.append(": " + visible(snapshot.topic), style="dim")
        else:
            title.append("  no channel yet: /join #channel opens one", style="dim")
        self.query_one("#arc-title", Static).update(title)

        channels = self.query_one("#arc-channels", OptionList)
        channels.clear_options()
        for row in snapshot.channels:
            label = Text(row.name, style="bold" if row.name == snapshot.channel else "")
            if row.unread:
                label.append(f"  {row.unread}", style="bold")
            channels.add_option(Option(label, id=row.name))
        if snapshot.channel is not None:
            names = [row.name for row in snapshot.channels]
            channels.highlighted = names.index(snapshot.channel)

        self.query_one(MessageLog).show([message_text(m) for m in snapshot.messages])

        members = Text()
        for row in snapshot.members:
            if members:
                members.append("\n")
            members.append(f"{visible(row.nick):<14}", style="bold" if row.kind == "user" else "")
            members.append(visible(row.state))
            if row.where:
                members.append(f"\n  {visible(row.where)}", style="dim")
        self.query_one("#arc-members", Static).update(members)

    def _note(self, text: str, error: bool = False) -> None:
        """Show the answer to the last line, or an error, from its first line on.

        Args:
            text: The text.
            error: True to show it as an error.
        """
        note = self.query_one("#arc-note", Static)
        note.update(Text(visible(text)))
        note.set_class(error, "-error")
        self.query_one("#arc-answer", VerticalScroll).scroll_home(animate=False)

    @on(Input.Submitted, "#arc-input")
    async def send(self, event: Input.Submitted) -> None:
        """Carry out the line the person typed, then read the screen's content again.

        A blank line is not carried out. A line that is refused or fails is shown as an
        error on the answer line; nothing is raised and the content is not read again.

        Side effects: as `ArcClient.run` and `refresh_view`; empties the input line; shows
        the answer.

        Args:
            event: The submitted line.
        """
        line = event.value
        event.input.value = ""
        if not line.strip():
            return
        try:
            answer = await self.client.run(line)
        except ArcError as exc:
            self._note(str(exc), error=True)
            return
        except Exception as exc:
            self._note(f"failed: {exc}", error=True)
            return
        self._note(answer)
        await self.refresh_view()

    @on(OptionList.OptionSelected, "#arc-channels")
    async def pick(self, event: OptionList.OptionSelected) -> None:
        """Show the channel the person clicked or chose.

        Args:
            event: The chosen option; its id is the channel's name.
        """
        if event.option.id and event.option.id != self.client.channel:
            self.client.channel = event.option.id
            await self.refresh_view()
        self.query_one("#arc-input", Input).focus()

    async def action_channel(self, step: int) -> None:
        """Show the next or the previous channel of the list.

        Args:
            step: 1 for the next, -1 for the previous; the list wraps around.
        """
        names = [row.name for row in self.snapshot.channels]
        if not names:
            return
        now = names.index(self.client.channel) if self.client.channel in names else 0
        self.client.channel = names[(now + step) % len(names)]
        await self.refresh_view()
