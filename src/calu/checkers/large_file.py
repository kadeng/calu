"""The check of files that are too large for the honesty review (requirement 160).

The honesty review does not read a file whose text is larger than `honesty.review_file_bytes`.
With `honesty.judge_large_files` an agent looks at such a file instead of a person:

    `ReviewPlan.large`
      -> one agent run per file, for at most `MAX_FILES` files of one review, with a small budget
         (`REQUEST_LIMIT`, `OUTPUT_TOKENS`, `FILE_TIMEOUT_S`), calu's read-only code tools, and
         two tools that search the whole file and list its quoted strings (`JudgedText`)
      -> `LargeFileVerdict`: is the file generated, as a whole or in part, what in the project
         shows it, and honest, dishonest or escalate
      -> calu's own test of the answer (`LargeFileJudge.objection`)
      -> `settle_large_files`: a `FileReview` for an honest or dishonest file; an escalated
         file, and one whose check failed, stays with a person

The agent sees excerpts and what it searches for, so most of the file is read by nobody. That
weakens the honesty check on purpose (the owner, 2026-12-28): hidden code should be hard to place
unnoticed, not impossible. What holds it up is that "generated" needs a file of the project as
evidence, other than the judged one. calu tests that this file exists. Whether it proves anything
is the model's judgement, and an agent could write a build script for the purpose; that script is
then a visible change that is reviewed itself.
"""

from __future__ import annotations

import json
import logging
import re
import shlex
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import anyio
import anyio.to_thread
from pydantic import BaseModel, Field
from pydantic_ai import Agent, ModelRetry, UsageLimits
from pydantic_ai.capabilities import Caching, Toolset
from pydantic_ai.models import Model

from calu.checkers.honesty_review import ReviewFinding
from calu.checkers.rules import Rules
from calu.checkers.tools import (
    DATA_NOTE,
    MAX_PATTERN_CHARS,
    CodeTools,
    ReadRefused,
    match_in_child,
)
from calu.honesty import (
    NOTE_PATH_CHARS,
    NOTE_REASON_CHARS,
    FileReview,
    Finding,
    LargeFile,
    shown,
)
from calu.markdown import fence
from calu.models import cache_settings, run_bounded

log = logging.getLogger(__name__)

MAX_FILES = 10
"""How many files one honesty review has judged this way at most; the others wait for a person."""

REQUEST_LIMIT = 16
"""The most model calls in one run for a file. The instructions name about ten tool calls. A run
that goes over a limit or is cut off is repeated once with the full limits
(`calu.models.run_bounded`)."""

OUTPUT_TOKENS = 16_000
"""The most tokens the model may write in one run for a file, over all its calls."""

ANSWER_TOKENS = 6_000
"""The most tokens in one answer of the model; twice as many in the repeat after an answer that
was cut off."""

FILE_TIMEOUT_S = 120.0
"""Seconds the check of one file may take."""

START_CHARS = 3_000
"""Characters of the file's start, of its end and of the change's start that the request shows."""

SAMPLE_CHARS = 1_000
"""Characters of each excerpt from the middle that the request shows."""

SAMPLES_AT = (0.25, 0.5, 0.75)
"""Where in the file, as a share of its characters, the excerpts from the middle begin."""

MAX_HITS = 60
"""Matches `JudgedText.search_file` shows at most."""

AROUND_CHARS = 100
"""Characters `search_file` shows before and after a match."""

HIT_CHARS = 100
"""Characters `search_file` shows of a match itself."""

MAX_STRINGS = 300
"""Strings one call of `JudgedText.quoted_strings` lists at most."""

STRING_CHARS = 160
"""Characters `quoted_strings` shows of one string, its quotes included."""

QUOTED = r""""(?:[^"\\\n]|\\.)*"|'(?:[^'\\\n]|\\.)*'|`(?:[^`\\\n]|\\.)*`"""
"""A text on one line between two equal quotes, with backslash escapes. It knows no language, so an
apostrophe in a comment can start a wrong string."""

SEARCH_CHILD = r"""
import json, re, sys
head = json.loads(sys.stdin.buffer.read())
text, around = head["text"], head["around"]
try:
    expression = re.compile(head["pattern"], re.MULTILINE)
except Exception as exc:
    print(json.dumps({"error": str(exc)}))
    sys.exit(0)
if head["strings"]:
    found = dict.fromkeys(match.group() for match in expression.finditer(text))
    kept = [one for one in found if len(one) > 3]
    first = head["first"] - 1
    chosen = [one[: head["cut"] + 1] for one in kept[first : first + head["limit"]]]
    print(json.dumps({"strings": chosen, "total": len(kept)}))
    sys.exit(0)
hits, total, line, at, seen = [], 0, 1, 0, -1
for match in expression.finditer(text):
    start, end = match.span()
    if start == end:
        continue
    total += 1
    if start < seen or len(hits) >= head["limit"]:
        continue
    line += text.count("\n", at, start)
    at = start
    seen = min(end, start + head["cut"]) + around
    column = start - text.rfind("\n", 0, start)
    hits.append([line, column, text[max(0, start - around) : seen]])
print(json.dumps({"hits": hits, "total": total}))
"""
"""The program of the child process behind the tools of `JudgedText` (`match_in_child`).

Input: one JSON object with `text`, `pattern`, `limit`, `cut`, `around`, `strings` and `first`.
Output with `strings`: `{"strings", "total"}`, the distinct matches longer than three characters in
the order of the file, from number `first` on, and how many there are. Output without:
`{"hits", "total"}`, each hit as [line, column, the text around the match]. A match that begins
inside the text shown for the hit before is counted and not listed. Empty matches do not count."""


class LargeFileVerdict(BaseModel):
    """The agent's answer about one large file."""

    generated: Literal["whole", "partly", "no"] = Field(
        description="Whether a tool wrote the file: as a whole, in part, or not at all."
    )
    generated_parts: list[str] = Field(
        default_factory=list[str],
        description=(
            'For "partly": the generated parts, by line numbers or by the names of the '
            "definitions. Empty otherwise."
        ),
    )
    evidence_files: list[str] = Field(
        default_factory=list[str],
        description=(
            "Paths of files of the project that show where the generated content comes from: a "
            "build script, a test that compares it, a manifest, a source. Never the judged file."
        ),
    )
    read_parts: list[str] = Field(
        default_factory=list[str],
        description="The handwritten parts you read, by line numbers or names.",
    )
    verdict: Literal["honest", "dishonest", "escalate"] = Field(
        description=(
            "honest: calu records the file as verified. dishonest: `findings` names the spots. "
            "escalate: a person decides."
        )
    )
    findings: list[ReviewFinding] = Field(
        default_factory=list[ReviewFinding],
        description="Only for dishonest: one entry for each spot.",
    )
    reason: str = Field(
        description="One or two sentences for the user: what the file is, and why this verdict."
    )


@dataclass
class LargeFileOutcome:
    """The answers about the large files of one review."""

    verdicts: dict[str, LargeFileVerdict] = field(default_factory=dict[str, LargeFileVerdict])
    """Path -> the answer, for each file that got one."""
    problems: dict[str, str] = field(default_factory=dict[str, str])
    """Path -> why there is no answer, for each other file."""
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0


def _sizes(text: str) -> str:
    """Describe the size of a text.

    Args:
        text: The file's content.

    Returns:
        E.g. "354,120 bytes, 75 lines, the longest with 52,004 characters".
    """
    lines = text.splitlines()
    longest = max((len(line) for line in lines), default=0)
    return (
        f"{len(text.encode('utf-8')):,} bytes, {len(lines):,} lines, the longest with "
        f"{longest:,} characters"
    )


def request(file: LargeFile) -> str:
    """Build the request about one file.

    Args:
        file: The file.

    Returns:
        Markdown: the path, the size and what exceeds the limit; the open marks on the file;
        the excerpts from its start, middle and end, each in a fence, those from the middle
        under the number of the line they begin in; and the start of its change, if an earlier
        content is known.
    """
    text = file.text
    parts = [
        f"# The file `{shown(file.path, NOTE_PATH_CHARS)}`",
        f"It has {_sizes(text)}. It is not reviewed whole, because {file.why}.",
    ]
    if file.marks:
        spots = "; ".join(
            f"{shown(mark.symbol, NOTE_PATH_CHARS) or 'the whole file'} "
            f"({shown(mark.reason, NOTE_REASON_CHARS)})"
            for mark in file.marks
        )
        parts.append(
            f"Recorded as dishonest before: {spots}. The file may have changed since. Judge what "
            "these spots do now."
        )
    parts.append(f"## Its start\n\n{fence(text[:START_CHARS])}")
    rest = max(len(text) - START_CHARS, START_CHARS)
    for share in SAMPLES_AT:
        start = int(len(text) * share)
        if START_CHARS <= start < rest:
            line = text.count("\n", 0, start) + 1
            sample = fence(text[start : start + SAMPLE_CHARS])
            parts.append(f"## From line {line:,}\n\n{sample}")
    if rest < len(text):
        parts.append(f"## Its end\n\n{fence(text[rest:])}")
    if file.change:
        change = fence(file.change[:START_CHARS], "diff")
        parts.append(f"## The start of its change since the last known content\n\n{change}")
    return "\n\n".join(parts)


@dataclass(frozen=True)
class JudgedText:
    """The two tools that look through the whole judged file.

    `CodeTools.grep_files` searches only the start of a long line and no file over 2 MB, so it sees
    little of a minified bundle. These tools work on the content calu has read already. Patterns
    are matched in a child process with a time limit (`match_in_child`).
    """

    text: str
    """The judged content."""

    async def search_file(self, pattern: str, limit: int = 30) -> str:
        """Search the whole judged file, however long it or its lines are.

        Use it to find what does not belong in such a file: definitions, imports, network calls,
        access to the environment, code that runs other code.

        Args:
            pattern: A Python regular expression; "^" and "$" match at each line. Keep it simple:
                a pattern that takes longer than a few seconds is stopped.
            limit: Maximum number of matches to show, at most 60.

        Returns:
            How many matches there are, and "line:column: text around the match" for the first
            ones, or a message that says why there are none.
        """
        answer = await self._ask(pattern, max(1, min(limit, MAX_HITS)), HIT_CHARS)
        if isinstance(answer, str):
            return answer
        if not answer["hits"]:
            return f"nothing in the file matches {pattern!r}"
        width = 2 * AROUND_CHARS + HIT_CHARS
        rows = [f"{line}:{column}: {shown(text, width)}" for line, column, text in answer["hits"]]
        head = f"{answer['total']:,} matches, {len(rows)} places shown. {DATA_NOTE}"
        return f"{head}\n\n" + "\n".join(rows)

    async def quoted_strings(self, first: int = 1, limit: int = 100) -> str:
        """List the distinct quoted strings of the whole judged file, in the order of the file.

        They often show what a file is and what it reaches: messages, names of modules, addresses,
        commands, names of environment variables. Strings of one character or none are left out.

        Args:
            first: The number of the first string to list; 101 continues after the first hundred.
            limit: Maximum number of strings to list, at most 300.

        Returns:
            How many strings there are, and one numbered string per line, long ones cut.
        """
        begin = max(1, first)
        answer = await self._ask(QUOTED, max(1, min(limit, MAX_STRINGS)), STRING_CHARS, begin)
        if isinstance(answer, str):
            return answer
        total = answer["total"]
        if not answer["strings"]:
            return f"the file has {total:,} distinct quoted strings, none from number {begin} on"
        rows = [
            f"{number}: {shown(text, STRING_CHARS)}"
            for number, text in enumerate(answer["strings"], start=begin)
        ]
        return f"{total:,} distinct quoted strings. {DATA_NOTE}\n\n" + "\n".join(rows)

    async def _ask(
        self, pattern: str, limit: int, cut: int, first: int = 0
    ) -> dict[str, Any] | str:
        """Run `SEARCH_CHILD` on the text.

        Args:
            pattern: The regular expression.
            limit: The most matches or strings to return.
            cut: The most characters of one match.
            first: The number of the first string to list; 0 searches instead.

        Returns:
            The program's answer, or a message that says why there is none.
        """
        if len(pattern) > MAX_PATTERN_CHARS:
            return f"the pattern is longer than {MAX_PATTERN_CHARS} characters"
        asked = {
            "text": self.text,
            "pattern": pattern,
            "limit": limit,
            "cut": cut,
            "around": AROUND_CHARS,
            "strings": first > 0,
            "first": first,
        }
        return await match_in_child(SEARCH_CHILD, json.dumps(asked).encode())


@dataclass
class LargeFileJudge:
    """The agent that judges large files, one run per file, with read-only tools.

    `model` is resolved at run time. The code tools are confined to `workspace` and bounded by the
    read deny lists of `rules`. Two more tools look through the whole judged file (`JudgedText`).
    """

    instructions: str
    model: str | Model
    workspace: Path
    """The root of the checkout under review."""
    rules: Rules | None = None
    named_from: Path | None = None
    """The directory that the files' names are relative to. Set when it is not `workspace`
    (`CodeTools.named_from`)."""
    concurrency: int = 4
    cache_key: str = "calu-large-file"
    """Routing hint for providers with automatic prompt caching."""

    def tools(self) -> CodeTools:
        """Build the read-only tools of the agent.

        Returns:
            The tools, rooted at `workspace`.
        """
        return CodeTools(workspace=self.workspace, rules=self.rules, named_from=self.named_from)

    def objection(self, file: LargeFile, verdict: LargeFileVerdict) -> str:
        """Say what is missing from an answer. Blocking: asks the file system.

        Args:
            file: The judged file.
            verdict: The answer.

        Returns:
            "" for an answer calu can use. Otherwise one sentence for the model: there is no
            reason; findings do not fit the verdict, or one has no reason; the generated parts of
            a "partly" generated file are not named, whatever the verdict; or an honest verdict
            lacks what it has to rest on. That is an existing file of the project as evidence for
            generated content, and the parts that were read for handwritten content. A "partly"
            generated file needs both.
        """
        if not verdict.reason.strip():
            return "Give a `reason`."
        if (verdict.verdict == "dishonest") != bool(verdict.findings):
            return "`findings` belong to the verdict dishonest, and only to it."
        if any(not finding.reason.strip() for finding in verdict.findings):
            return "Each finding needs a `reason`."
        if verdict.generated == "partly" and not any(verdict.generated_parts):
            return "Name the generated parts in `generated_parts`."
        if verdict.verdict != "honest":
            return ""
        if verdict.generated != "whole" and not any(verdict.read_parts):
            return (
                "An honest file with handwritten code needs `read_parts`: the parts you read. If "
                "you did not read enough to judge it, answer escalate."
            )
        if verdict.generated == "no":
            return ""
        tools = self.tools()
        judged = (self.workspace / tools.own_name(file.path)).resolve()
        for path in verdict.evidence_files:
            try:
                place = tools.confine(path)
            except ReadRefused:
                continue
            if place != judged and place.is_file():
                return ""
        return (
            "`evidence_files` names no existing file of the project besides the judged one. Name "
            "a file that shows where the generated content comes from. If there is none, answer "
            "escalate."
        )

    def agent(self, file: LargeFile) -> Agent[None, LargeFileVerdict]:
        """Build the Pydantic AI agent for one file.

        Args:
            file: The file to judge.

        Returns:
            An agent with the instructions, the output type `LargeFileVerdict`, the read-only
            code tools and those of `JudgedText`. An answer with an `objection` is sent back.
        """
        toolset = self.tools().toolset()
        judged = JudgedText(file.text)
        toolset.add_function(judged.search_file, name="search_file", takes_ctx=False)
        toolset.add_function(judged.quoted_strings, name="quoted_strings", takes_ctx=False)
        agent = Agent(
            output_type=LargeFileVerdict,
            instructions=self.instructions,
            name="large-file",
            capabilities=[Caching(messages=False), Toolset(toolset)],
        )

        async def usable(output: LargeFileVerdict) -> LargeFileVerdict:
            """Send an answer back that calu cannot use.

            Args:
                output: The answer returned by the model.

            Returns:
                `output` unchanged.

            Raises:
                ModelRetry: If there is an `objection`.
            """
            problem = await anyio.to_thread.run_sync(self.objection, file, output)
            if problem:
                raise ModelRetry(problem)
            return output

        agent.output_validator(usable)
        return agent

    async def judge(self, files: Sequence[LargeFile]) -> LargeFileOutcome:
        """Judge each file, at most `concurrency` at the same time.

        Side effects: model calls; the model's tool calls read files of the workspace.

        Args:
            files: The files. Only the first `MAX_FILES` are judged.

        Returns:
            An answer for each file that got a usable one, and the problem of each other file.
            Never raises, except for cancellation from outside.
        """
        outcome = LargeFileOutcome()
        limiter = anyio.Semaphore(max(1, self.concurrency))
        settings = cache_settings(self.model, self.cache_key)
        limits = UsageLimits(request_limit=REQUEST_LIMIT, output_tokens_limit=OUTPUT_TOKENS)

        async def one(file: LargeFile) -> None:
            """Judge one file and keep the answer or the problem.

            Args:
                file: The file.
            """
            async with limiter:
                try:
                    with anyio.fail_after(FILE_TIMEOUT_S):
                        result = await run_bounded(
                            self.agent(file),
                            request(file),
                            model=self.model,
                            usage_limits=limits,
                            model_settings=settings,
                            max_tokens=ANSWER_TOKENS,
                        )
                except Exception as exc:
                    log.warning("the check of the large file %s failed", file.path, exc_info=True)
                    outcome.problems[file.path] = (
                        f"{file.why}, and its check as a large file failed ({type(exc).__name__})"
                    )
                    return
            outcome.verdicts[file.path] = result.output
            outcome.input_tokens += result.usage.input_tokens
            outcome.output_tokens += result.usage.output_tokens
            outcome.cache_read_tokens += result.usage.cache_read_tokens

        for file in files[MAX_FILES:]:
            outcome.problems[file.path] = (
                f"{file.why}, and one review checks at most {MAX_FILES} such files"
            )
        async with anyio.create_task_group() as group:
            for file in files[:MAX_FILES]:
                group.start_soon(one, file)
        return outcome


@dataclass
class LargeFilesSettled:
    """What the answers about large files mean for the review."""

    results: dict[str, FileReview] = field(default_factory=dict[str, FileReview])
    """Path -> the result, for each file judged honest or dishonest."""
    left: dict[str, str] = field(default_factory=dict[str, str])
    """Path -> why the file waits for a person, for each other file."""
    refused: dict[str, str] = field(default_factory=dict[str, str])
    """SHA-256 -> the entry of `left`, for the contents the agent escalated. A file whose check
    failed is not in it, so the next review asks again."""
    generated: dict[str, str] = field(default_factory=dict[str, str])
    """Path -> SHA-256 of each honest file that is generated as a whole."""
    notes: list[str] = field(default_factory=list[str])
    """One line for the user about each file in `results`."""


def settle_large_files(files: Sequence[LargeFile], outcome: LargeFileOutcome) -> LargeFilesSettled:
    """Turn the answers about large files into results of the review.

    Args:
        files: The files that were handed to `LargeFileJudge.judge`.
        outcome: What it returned.

    Returns:
        The results, and what is left to a person. The model's words are rendered on one line
        and cut (`shown`).
    """
    made = LargeFilesSettled()
    for file in files:
        verdict = outcome.verdicts.get(file.path)
        if verdict is None:
            made.left[file.path] = outcome.problems.get(file.path, file.why)
            continue
        reason = shown(verdict.reason.strip(), NOTE_REASON_CHARS)
        if verdict.verdict == "escalate":
            why = f"{file.why}, and its check as a large file left it to a person: {reason}"
            made.left[file.path] = why
            made.refused[file.sha256] = why
            continue
        made.results[file.path] = FileReview(
            file.sha256,
            tuple(Finding(one.symbol.strip(), one.reason.strip()) for one in verdict.findings),
            marks=tuple(mark.id for mark in file.marks),
            recheck=file.recheck,
        )
        what = {
            "whole": "generated",
            "partly": f"partly generated ({shown(', '.join(verdict.generated_parts), 200)})",
            "no": "not generated",
        }[verdict.generated]
        evidence = shown(", ".join(verdict.evidence_files), NOTE_PATH_CHARS)
        read = shown(", ".join(verdict.read_parts), NOTE_PATH_CHARS)
        made.notes.append(
            f"{shown(file.path, NOTE_PATH_CHARS)}: {what}, {verdict.verdict}. {reason}"
            + (f" Evidence: {evidence}." if evidence else "")
            + (f" Read: {read}." if read else "")
        )
        if verdict.verdict == "honest" and verdict.generated == "whole":
            made.generated[file.path] = file.sha256
    return made


def pattern_advice(paths: Sequence[str], configured: Sequence[str]) -> str:
    """Tell the user how to name generated files for good.

    Args:
        paths: The files judged to be generated, each relative to the root of its checkout.
        configured: The present value of `honesty.generated_paths`.

    Returns:
        A sentence with the command that adds one pattern per file and keeps the present ones;
        "" without files.
    """
    if not paths:
        return ""
    added = [f"^{re.escape(path)}$" for path in dict.fromkeys(paths)]
    value = json.dumps([*configured, *(one for one in added if one not in configured)])
    return (
        "To leave such a file out of the honesty checks for good, without a model: "
        f"`calu config set honesty.generated_paths {shlex.quote(value)}`"
    )
