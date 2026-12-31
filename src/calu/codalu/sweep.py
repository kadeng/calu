"""The sweep: one model call sorts the places codalu could not decide for a changed unit.

codalu answers "unknown" for a place where it cannot tell what is used, such as a call on
a value without a type. A changed unit can have hundreds of such places. A person who
changed a method used in many places does not open every file: they search, skim the
result, and most of it falls away in groups. The sweep gives a model the same listing
(`lib/codalu/CALU_INTEGRATION_DESIGN.md`, section 6.5):

    unknown sites of one target
          │   a unit that also has a "reaches" or "covered" site is judged again
          │   anyway, so its unknown sites are not listed (`Impact.undecided`)
          ▼
    one listing: by cause, by file, by unit, two lines around each site, an id per site
          ▼
    the model answers   dismiss: [{sites: ["s1", "s4-s9"], reason: "..."}]
          ▼
    a site that was not dismissed stays

The rules that keep it sound:

- **Kept unless dismissed.** The model lists what falls away, and says for each group
  that it does (`Dismissal.verdict`). A site it overlooks, an id it gets wrong, a group
  without a reason or with the verdict that keeps, a request that fails: the site stays.
  A site that is in a group that keeps stays also when another group dismisses it.
- **Dismissed for one ground only**: the code at the site does not use the unit. Whether
  the change matters to a real user is the honesty reviewer's question. The instructions
  say so (`defaults/checkers/system/site-sweep.md`).
- **Nothing is dropped to make it fit.** A listing over `LISTING_CHARS` is split into
  several requests, each with the full head. A site whose lines cannot be shown is not
  asked about. Past `SITES_LIMIT` sites nothing is asked. In the last two cases the
  sites stay.

Everything the model reads of the project is quoted as data (`calu.markdown.fence`). The
model has no tools. This module reads no file: the caller passes a function that gives the
lines of a file.
"""

import logging
import re
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal

import anyio
from pydantic import BaseModel, Field
from pydantic_ai import Agent, UsageLimits
from pydantic_ai.models import Model
from pydantic_ai.settings import ModelSettings

from calu import debuglog
from calu.codalu.lookups import Lineage, Site
from calu.defaults.instructions import site_sweep_instructions
from calu.markdown import fence
from calu.models import run_bounded

log = logging.getLogger(__name__)

CONTEXT_LINES = 2
"""Lines shown before and after a site."""

LINE_BYTES = 600
"""A longer line is not shown whole. Checked-in bundles of JavaScript have lines of 10,000
characters, and with every place such a line was in the listing five times."""

AROUND_BYTES = 200
"""How much of a line over `LINE_BYTES` is shown before and after the start of each site."""

LISTING_CHARS = 200_000
"""How many characters of listing go into one request. A longer listing is split between its
chunks (the sites of one cause in one file); a chunk that alone is longer is sent whole."""

SITES_LIMIT = 5_000
"""Past this many sites for one unit the model is not asked, and every site stays."""

SITE_ID = re.compile(r"s(\d+)(?:\s*-\s*s?(\d+))?")
"""An id as the model writes it: `s3`, or a range `s4-s9`."""

type LinesOf = Callable[[str], Sequence[str] | None]
"""Gives the lines of a file, named relative to the checkout's root, as the view that
reported the sites read them; None for a file that cannot be shown."""


@dataclass(frozen=True)
class Target:
    """The changed unit as the head of a listing shows it."""

    name: str
    """codalu's id of the unit: its module and its dotted name."""
    path: str
    """The unit's file, relative to the checkout's root."""
    before: str
    """The unit's contract before the change: its signature and doc comment."""
    after: str
    """The contract now."""
    lineage: Lineage | None = None
    """The unit's class and what it inherits from; None for a unit that belongs to no
    class. The model needs it to tell whether a declared type at a place rules the unit
    out: an object of a subclass passes for its base class."""


DISMISSES = "uses something else"
"""The verdict of a group whose places fall away."""

KEEPS = "may use the unit"
"""The verdict of a group that the model listed and then found it cannot dismiss. Seen
with a real model (Claude Haiku, 2026-12-18): it listed places whose reason said that
the call goes to the unit. Without a verdict every listed group counted as dismissed."""

Verdict = Literal["uses something else", "may use the unit"]
"""What a group says about its places: `DISMISSES` or `KEEPS`."""


class Dismissal(BaseModel):
    """One group of sites that fall away (field descriptions are shown to the model)."""

    sites: list[str] = Field(
        description="The ids of the places: single ids like `s3`, ranges like `s4-s9`."
    )
    reason: str = Field(
        description="One sentence: what the code at these places uses instead of the unit."
    )
    verdict: Verdict = Field(
        description=(
            f'"{DISMISSES}" if the reason names what the code uses instead of the unit. '
            f'"{KEEPS}" if the places may use the unit after all: they are kept then.'
        )
    )


class SweepAnswer(BaseModel):
    """The model's answer to one request."""

    dismiss: list[Dismissal] = Field(
        default_factory=list[Dismissal],
        description="The groups of places to dismiss. Leave out every place you keep.",
    )


@dataclass(frozen=True)
class Swept:
    """What a sweep decided about the sites it was given."""

    dismissed: Mapping[Site, str] = field(default_factory=dict[Site, str])
    """Site -> the model's reason, for each site the model dismissed."""
    asked: int = 0
    """How many sites the requests showed, those of a request that failed included."""
    problem: str = ""
    """Why some sites were not put to the model, or got no answer; "" if all were asked
    and every request was answered."""


@dataclass(frozen=True)
class _Chunk:
    """The sites of one cause in one file, as text for a listing."""

    cause: str
    text: str
    ids: Mapping[str, Site]
    """Id -> site, for the sites the text shows."""


def _shown(line: str, columns: Sequence[int]) -> str:
    """Cut a very long line to the parts around its sites.

    Args:
        line: The line.
        columns: Where the sites on it start, in bytes (`Site.column`), in ascending order.
            Empty for a context line.

    Returns:
        The line as it is, up to `LINE_BYTES`. Otherwise `AROUND_BYTES` on both sides of each
        site, or the start of a context line, with "…" for each part that is left out.
    """
    raw = line.encode("utf-8", "replace")
    if len(raw) <= LINE_BYTES:
        return line
    parts: list[tuple[int, int]] = []
    for column in columns or (0,):
        start, end = max(0, column - AROUND_BYTES), min(len(raw), column + AROUND_BYTES)
        if parts and start <= parts[-1][1]:
            start = parts.pop()[0]
        parts.append((start, end))
    cut = " … ".join(raw[start:end].decode("utf-8", "ignore") for start, end in parts)
    before, after = parts[0][0] > 0, parts[-1][1] < len(raw)
    return f"{'… ' if before else ''}{cut}{' …' if after else ''}"


def _chunks(sites: Sequence[Site], lines_of: LinesOf) -> tuple[list[_Chunk], int]:
    """Render the sites as chunks of a listing, one per cause and file.

    The sites are numbered `s1`, `s2`, ... in the order cause, file, line, column. Inside a
    chunk each unit is named once, with its signature, and each site is shown with
    `CONTEXT_LINES` lines before and after it. Sites of one unit whose lines overlap or
    touch share one run of lines. A site line has its id in front and a `:` after the line
    number; a context line has a `-`. A line with several sites has all their ids, from
    left to right (`[s5,s6]`). A very long line is cut (`_shown`).

    Args:
        sites: The sites.
        lines_of: Gives the lines of a file.

    Returns:
        The chunks in the order of the numbering, and how many sites are not shown because
        their file or line could not be read.
    """
    ordered = sorted(
        sites, key=lambda site: (site.reason, site.path, site.line, site.column, site.unit)
    )
    numbered = {f"s{number}": site for number, site in enumerate(ordered, start=1)}
    groups: dict[tuple[str, str], dict[str, Site]] = {}
    hidden = 0
    for name, site in numbered.items():
        lines = lines_of(site.path)
        if lines is None or not 1 <= site.line <= len(lines):
            hidden += 1
            continue
        groups.setdefault((site.reason, site.path), {})[name] = site
    chunks: list[_Chunk] = []
    for (cause, path), ids in groups.items():
        lines = lines_of(path) or ()
        parts: list[str] = []
        for unit in dict.fromkeys(site.unit for site in ids.values()):
            mine = {name: site for name, site in ids.items() if site.unit == unit}
            signature = next(iter(mine.values())).signature
            head = " ".join(signature.split()) or (unit or "(top level of the file)")
            parts.append(f"{path} · {head}")
            marks: dict[int, list[str]] = {}
            for name, site in mine.items():
                marks.setdefault(site.line, []).append(name)
            shown: set[int] = set()
            for line in marks:
                first, last = max(1, line - CONTEXT_LINES), min(len(lines), line + CONTEXT_LINES)
                shown.update(range(first, last + 1))
            previous = 0
            for number in sorted(shown):
                if previous and number != previous + 1:
                    parts.append("  ...")
                names = marks.get(number, ())
                text = _shown(lines[number - 1], [ids[name].column for name in names])
                tag = f"[{','.join(names)}]" if names else ""
                mark = ":" if names else "-"
                parts.append(f"  {tag:>7} {number:>5}{mark} {text}".rstrip())
                previous = number
        chunks.append(_Chunk(cause, "\n".join(parts), ids))
    return chunks, hidden


def _head(target: Target) -> str:
    """Describe the changed unit at the top of a request.

    Args:
        target: The unit.

    Returns:
        Its name and file; for a unit of a class, the class and every class it inherits
        from, with those named whose own base classes are not known; and its contract
        before the change and now, each quoted.
    """
    belongs = ""
    if target.lineage is not None:
        known = target.lineage
        inherits = ", ".join(f"`{name}`" for name in known.ancestors) or "no other class"
        belongs = f" It belongs to the class `{known.owner}`, which inherits from: {inherits}."
        if known.undeclared:
            unknown = ", ".join(f"`{name}`" for name in known.undeclared)
            belongs += f" What these inherit from is not known: {unknown}."
    return (
        f"# The changed unit\n\n`{target.name}`, defined in `{target.path}`.{belongs}\n\n"
        f"Its contract before the change:\n\n{fence(target.before)}\n\n"
        f"Its contract now:\n\n{fence(target.after)}"
    )


def _requests(target: Target, chunks: Sequence[_Chunk]) -> list[tuple[str, Mapping[str, Site]]]:
    """Put the chunks into as few requests as `LISTING_CHARS` allows, in their order.

    A cause's sites get a heading with the cause and how many of its sites the request
    shows. A chunk that alone is over the limit gets a request of its own.

    Args:
        target: The changed unit, for the head of each request.
        chunks: The chunks, in the order of the numbering.

    Returns:
        (the request's text, id -> site for the sites it shows) per request.
    """
    packs: list[list[_Chunk]] = []
    size = 0
    for chunk in chunks:
        if not packs or size + len(chunk.text) > LISTING_CHARS:
            packs.append([])
            size = 0
        packs[-1].append(chunk)
        size += len(chunk.text)
    requests: list[tuple[str, Mapping[str, Site]]] = []
    for pack in packs:
        body: list[str] = []
        for cause in dict.fromkeys(chunk.cause for chunk in pack):
            mine = [chunk for chunk in pack if chunk.cause == cause]
            count = sum(len(chunk.ids) for chunk in mine)
            body.append(f"== {cause} == {count} place(s) ==")
            body.extend(chunk.text for chunk in mine)
        ids = {name: site for chunk in pack for name, site in chunk.ids.items()}
        text = f"{_head(target)}\n\n# The places\n\n{fence(chr(10).join(body))}"
        requests.append((text, ids))
    return requests


def _named(written: str, ids: Mapping[str, Site]) -> list[Site]:
    """Find the sites one entry of a dismissal names.

    Args:
        written: The entry as the model wrote it: an id or a range of ids.
        ids: Id -> site, for the sites of the request.

    Returns:
        The sites of the request the entry names. Empty for an entry that is no id or
        range, and for a range that runs backwards.
    """
    match = SITE_ID.fullmatch(written.strip())
    if match is None:
        return []
    first = int(match.group(1))
    last = int(match.group(2) or first)
    # Counted over the request's own ids, so a range of a million costs nothing.
    return [site for name, site in ids.items() if first <= int(name[1:]) <= last]


@dataclass
class Sweep:
    """The agent that sorts the unknown sites of a changed unit (see the module docstring)."""

    model: str | Model
    """A Pydantic AI model string or a `Model`."""
    usage_limits: UsageLimits = field(
        default_factory=lambda: UsageLimits(request_limit=3, output_tokens_limit=8_000)
    )
    concurrency: int = 4
    """How many requests run at the same time."""
    _agent: Agent[None, SweepAnswer] | None = field(default=None, init=False, repr=False)

    @property
    def agent(self) -> Agent[None, SweepAnswer]:
        """The Pydantic AI agent, built at first use with the fixed instructions.

        Returns:
            The agent.
        """
        if self._agent is None:
            self._agent = Agent(
                output_type=SweepAnswer,
                instructions=site_sweep_instructions(),
                name="site-sweep",
            )
        return self._agent

    async def triage(self, target: Target, sites: Sequence[Site], lines_of: LinesOf) -> Swept:
        """Ask the model which of some sites do not use the changed unit.

        Side effects: one model call per request of the listing, up to `concurrency` at
        the same time; calls `lines_of` for the files of the sites. Writes to the current
        debug log: each model call with its tokens at level DEBUG, a failed one at
        WARNING, and at INFO one line for the sweep with the number of places, requests
        and dismissals and the time.

        Args:
            target: The changed unit.
            sites: The sites to sort (`Impact.undecided`).
            lines_of: Gives the lines of a file.

        Returns:
            The dismissed sites with the model's reasons, and how many sites were asked
            about. A site stays (is not in `dismissed`) when the model did not dismiss it,
            dismissed it without a reason, listed it in a group with the verdict `KEEPS`,
            its lines could not be shown, its request failed, or there are more than
            `SITES_LIMIT` sites; `problem` then says which of the last three happened.
            Never raises for a model error.
        """
        dlog = debuglog.current()
        if len(sites) > SITES_LIMIT:
            dlog.info(
                f"codalu sweep: {target.name}: not asked: {len(sites)} undecided places are "
                f"more than the sweep reads ({SITES_LIMIT})"
            )
            return Swept(problem=f"{len(sites)} places are more than the sweep reads")
        began = time.monotonic()
        chunks, hidden = _chunks(sites, lines_of)
        requests = _requests(target, chunks)
        dismissed: dict[Site, str] = {}
        failed: list[int] = []
        limit = anyio.CapacityLimiter(self.concurrency)

        async def ask(text: str, ids: Mapping[str, Site]) -> None:
            """Send one request and record its dismissals.

            Args:
                text: The request.
                ids: Id -> site, for the sites the request shows.
            """
            async with limit:
                started = time.monotonic()
                try:
                    run = await run_bounded(
                        self.agent,
                        text,
                        model=self.model,
                        usage_limits=self.usage_limits,
                        model_settings=ModelSettings(),
                    )
                except Exception as exc:
                    log.exception("the site sweep failed")
                    dlog.warning(
                        f"codalu sweep: {target.name}: a request about {len(ids)} place(s) "
                        f"failed ({type(exc).__name__})",
                        time.monotonic() - started,
                    )
                    failed.append(len(ids))
                    return
                dlog.debug(
                    f"codalu sweep: {target.name}: a request about {len(ids)} place(s) "
                    f"answered ({run.usage.input_tokens} input, {run.usage.output_tokens} "
                    "output tokens)",
                    time.monotonic() - started,
                )
            kept = {
                site
                for group in run.output.dismiss
                if group.verdict == KEEPS
                for written in group.sites
                for site in _named(written, ids)
            }
            for group in run.output.dismiss:
                reason = " ".join(group.reason.split())
                if not reason or group.verdict != DISMISSES:
                    continue
                for written in group.sites:
                    for site in _named(written, ids):
                        if site not in kept:
                            dismissed.setdefault(site, reason)

        async with anyio.create_task_group() as running:
            for text, ids in requests:
                running.start_soon(ask, text, ids)
        problems: list[str] = []
        if hidden:
            problems.append(f"the lines of {hidden} place(s) could not be shown")
        if failed:
            problems.append(f"{len(failed)} request(s) about {sum(failed)} place(s) failed")
        dlog.info(
            f"codalu sweep: {target.name}: {len(sites) - hidden} undecided place(s) in "
            f"{len(requests)} model request(s): {len(dismissed)} dismissed"
            + (f"; {'; '.join(problems)}" if problems else ""),
            time.monotonic() - began,
        )
        return Swept(dismissed, len(sites) - hidden, "; ".join(problems))
