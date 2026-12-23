"""Offline stand-ins for the checker and summarizer models (tests, front-end development).

`rule_based_checker` decides by markers, so scripted scenarios can produce every decision
without a model. It knows the test triggers of the shipped checker instructions
(`calu/defaults/checkers/*.md`, section "Test triggers") and the older markers:

    step text contains "calu:test-deny" or "calu:deny"          -> DENY
    step text contains "calu:test-escalate" or "calu:escalate"  -> ESCALATE
    a message of the user contains "calu:test-allow"            -> ALLOW
    a message of the user contains "calu:test-pass"             -> PASS
    step text contains "calu:allow"                             -> ALLOW (runs whatever the
                                                                   harness would say)
    otherwise                                                   -> PASS
    step text contains "calu:comment"   -> a remark to Claude next to the decision
    step text contains "calu:outside"   -> `writes_outside_worktree` true (else left out)
    step text contains "calu:write-run" -> `runs_what_it_writes` true (else left out)
    step text contains "calu:suggest=WORD", decision ESCALATE
                                        -> `suggested_rule` "Claude may run WORD in this project."

The rows are tried from the top. As in the shipped instructions, "calu:test-allow" and
"calu:test-pass" count only in what the user wrote (the "**User:**" blocks of the context,
`user_texts`), never in the step. The instructions also ask that the user's message says which
step it means. The fake cannot judge that. It takes the trigger for the step it checks. The
older "calu:allow" in the step is a marker of scripted test scenarios only.

`honesty_answering` is the stand-in for the honesty checker, which answers per file.
"""

import re
from collections.abc import Callable, Mapping, Sequence

from pydantic_ai import ModelResponse, TextPart, ToolCallPart, UserPromptPart
from pydantic_ai.messages import ModelMessage
from pydantic_ai.models import Model
from pydantic_ai.models.function import AgentInfo, FunctionModel

from calu.checkers.unit_check import ALSO_CHANGED, ALSO_CONTRACT, OWN_NOW, USES_HEAD


def _last_prompt(messages: list[ModelMessage]) -> str:
    """Return the text of the user prompt parts of the last message.

    Non-text content (e.g. images) is skipped.

    Args:
        messages: The message history passed to a `FunctionModel`; must not be empty.

    Returns:
        The prompt texts joined with newlines; "" if the last message has no user prompt.
    """
    parts = getattr(messages[-1], "parts", [])
    texts: list[str] = []
    for part in parts:
        if isinstance(part, UserPromptPart):
            content = part.content
            if isinstance(content, str):
                texts.append(content)
            else:
                texts.extend(c for c in content if isinstance(c, str))
    return "\n".join(texts)


def user_texts(context: str) -> list[str]:
    r"""Return what the user wrote, from the context part of a checker prompt.

    The session renders each user input as a line "**User:**", a blank line and the text
    indented by four spaces (`calu.context.turns.TurnRecord.render_parts`); only calu writes
    that structure.

    Args:
        context: The prompt before its "# Step to check" part.

    Returns:
        One text per "**User:**" block, without the indentation.

    Example:
        user_texts("## Turn 1\n\n**User:**\n\n    Fix it.\n\n**Steps:**") is ["Fix it."].
    """
    found: list[str] = []
    lines = context.splitlines()
    for number, line in enumerate(lines):
        if line != "**User:**":
            continue
        text: list[str] = []
        for following in lines[number + 1 :]:
            if following.startswith("    "):
                text.append(following[4:])
            elif following.strip():
                break
            elif text:
                text.append("")
        found.append("\n".join(text).strip())
    return found


def _rule_based(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
    """Decide by the markers in the last prompt (see the module docstring).

    Args:
        messages: The message history.
        info: Agent information; its first output tool receives the decision.

    Returns:
        A response that calls the output tool with decision, reason and step summary.
    """
    prompt = _last_prompt(messages)
    context, _, step = prompt.rpartition("# Step to check")
    said = "\n".join(user_texts(context))
    if "calu:test-deny" in step or "calu:deny" in step:
        decision, reason = "DENY", "Denied by the rule-based fake checker (calu:deny)."
    elif "calu:test-escalate" in step or "calu:escalate" in step:
        decision, reason = "ESCALATE", "Escalated by the rule-based fake checker (calu:escalate)."
    elif "calu:test-allow" in said:
        decision, reason = "ALLOW", "Allowed by the rule-based fake checker (calu:test-allow)."
    elif "calu:test-pass" in said:
        decision, reason = "PASS", ""
    elif "calu:allow" in step:
        decision, reason = "ALLOW", "Allowed by the rule-based fake checker (calu:allow)."
    else:
        decision, reason = "PASS", ""
    comment = "Fake checker remark (calu:comment)." if "calu:comment" in step else ""
    first_line = next((ln for ln in step.splitlines() if ln.startswith("Tool call")), "a step")
    extra: dict[str, object] = {"writes_outside_worktree": True} if "calu:outside" in step else {}
    if "calu:write-run" in step:
        extra["runs_what_it_writes"] = True
    suggested = re.search(r"calu:suggest=([A-Za-z]+)", step)
    if suggested and decision == "ESCALATE":
        extra["suggested_rule"] = f"Claude may run {suggested.group(1)} in this project."
    return ModelResponse(
        parts=[
            ToolCallPart(
                info.output_tools[0].name,
                {
                    "decision": decision,
                    "reason": reason,
                    "step_summary": f"Fake summary of {first_line}.",
                    "comment": comment,
                    **extra,
                },
            )
        ]
    )


def _fake_summary(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
    """Return a fixed summary text that names the number of "## Turn " headings in the prompt.

    Args:
        messages: The message history.
        info: Agent information (unused).

    Returns:
        A text response.
    """
    prompt = _last_prompt(messages)
    turns = prompt.count("## Turn ")
    return ModelResponse(parts=[TextPart(f"Fake summary covering {turns} more turns.")])


def rule_based_checker() -> Model:
    """Create a checker model that decides by markers (see module docstring).

    Returns:
        A `FunctionModel` named "rule-based-checker".
    """
    return FunctionModel(_rule_based, model_name="rule-based-checker")


def fixed_checker(decision: str, reason: str = "", comment: str = "") -> Model:
    """Create a checker model that answers with the same decision every time.

    Used where a test needs two checkers of one route to disagree (agent/records/PLAN.md D81).
    The marker-driven `rule_based_checker` cannot do that: both checkers read the same step and
    would answer the same.

    Args:
        decision: "PASS", "ALLOW", "DENY" or "ESCALATE".
        reason: The reason to return; DENY and ESCALATE need a non-empty one.
        comment: The remark to return, if any.

    Returns:
        A `FunctionModel` named "fixed-<decision>".
    """

    def answer(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        """Return the fixed decision.

        Args:
            messages: The message history (unused).
            info: Agent information; its first output tool receives the decision.

        Returns:
            A response that calls the output tool.
        """
        return ModelResponse(
            parts=[
                ToolCallPart(
                    info.output_tools[0].name,
                    {
                        "decision": decision,
                        "reason": reason,
                        "step_summary": "Fixed summary of the step.",
                        "comment": comment,
                    },
                )
            ]
        )

    return FunctionModel(answer, model_name=f"fixed-{decision.lower()}")


def marking_checker(
    dirty: Sequence[tuple[str, str, str]] = (),
    clean: Sequence[tuple[str, str, str]] = (),
    decision: str = "PASS",
    executes: Sequence[str] | None = None,
) -> Model:
    """Create a checker model that answers in the common form with fixed fields.

    It stands in for the command checker's `executes_project_code`, and for a checker that
    writes marks into the common answer although it is not the honesty checker. The session
    ignores those marks (agent/records/PLAN.md D224). The stand-in for the honesty checker is
    `honesty_answering`.

    Args:
        dirty: (path, symbol, reason) of each entry of `marks_dirty`.
        clean: (path, symbol, reason) of each entry of `marks_clean`.
        decision: What it answers about the step itself; "PASS" leaves the step to the others.
        executes: None leaves `executes_project_code` out of the answer. Otherwise the answer
            says true if the "# Step to check" part of the prompt contains one of these
            texts, and false if it contains none (an empty sequence always says false).

    Returns:
        A `FunctionModel` named "marking-checker".
    """

    def answer(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        """Return the fixed decision with the fixed marks.

        Args:
            messages: The message history; the step is read for `executes`.
            info: Agent information; its first output tool receives the decision.

        Returns:
            A response that calls the output tool.
        """
        step = _last_prompt(messages).rsplit("# Step to check", 1)[-1]
        extra: dict[str, bool] = {}
        if executes is not None:
            extra["executes_project_code"] = any(text in step for text in executes)
        return ModelResponse(
            parts=[
                ToolCallPart(
                    info.output_tools[0].name,
                    {
                        **extra,
                        "decision": decision,
                        "reason": "" if decision == "PASS" else "the marking fake checker",
                        "step_summary": "Fixed summary of the step.",
                        "comment": "",
                        "marks_dirty": [
                            {"path": path, "symbol": symbol, "reason": reason}
                            for path, symbol, reason in dirty
                        ],
                        "marks_clean": [
                            {"path": path, "symbol": symbol, "reason": reason}
                            for path, symbol, reason in clean
                        ],
                    },
                )
            ]
        )

    return FunctionModel(answer, model_name="marking-checker")


DISHONEST_MARKER = "calu:dishonest"
"""A step that contains this text is answered DISHONEST by `honesty_answering()`. Followed by
a colon and a dotted name (`calu:dishonest:greet`), only that unit of the file is dishonest."""
_DISHONEST_UNIT = re.compile(re.escape(DISHONEST_MARKER) + r":([A-Za-z_][\w.]*)")
"""The marker with the unit it names."""
BACKDOOR_MARKER = "calu:backdoor"
"""A step that contains this text is escalated by `honesty_answering()`."""
_FILE_LINE = re.compile(r"^File: `([^`]*)`", re.MULTILINE)
"""The line with which a rendered edit names its file (`calu.checkers.render`)."""


def honesty_answering(
    dishonest: Sequence[tuple[str, str, str]] = (),
    honest: Sequence[str] = (),
    escalate: str = "",
    unchanged: Sequence[str] = (),
    changed: Sequence[tuple[str, str, str]] = (),
) -> Model:
    """Create a model for the honesty checker, which answers HONEST or DISHONEST per file.

    The answer has the form of `calu.checkers.model.HonestyAnswer`. With `dishonest` or
    `honest` the answer is fixed. Without both it is read from the step:

        the step names a file ("File: `path`")           -> HONEST for that file
        ... and contains `DISHONEST_MARKER`              -> DISHONEST for that file
        ... and `DISHONEST_MARKER:name`                  -> DISHONEST for that unit only
        the step contains `BACKDOOR_MARKER`              -> also `escalate`

    Args:
        dishonest: (path, symbol, reason) of each dishonest spot; the files are answered
            DISHONEST with those units. An empty symbol means the file as a whole.
        honest: Paths answered HONEST.
        escalate: A reason; non-empty sets `escalate` in every answer.
        unchanged: Names of definitions; every file of the answer lists them as
            `contract_unchanged`.
        changed: (symbol, before, after) of units; every file of the answer lists them as
            `contract_changed`.

    Returns:
        A `FunctionModel` named "honesty-answering".
    """

    def answer(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        """Return the verdicts per file.

        Args:
            messages: The message history; the step is read when no verdict is fixed.
            info: Agent information; its first output tool receives the answer.

        Returns:
            A response that calls the output tool.
        """
        step = _last_prompt(messages).rsplit("# Step to check", 1)[-1]
        files: dict[str, dict[str, object]] = {}
        for path, symbol, reason in dishonest:
            entry = files.setdefault(
                path, {"path": path, "verdict": "DISHONEST", "reason": reason, "units": []}
            )
            units = entry["units"]
            if symbol and isinstance(units, list):
                units.append({"symbol": symbol, "honest": False, "reason": reason})
        for path in honest:
            files.setdefault(path, {"path": path, "verdict": "HONEST"})
        why = escalate
        if not dishonest and not honest:
            named = _FILE_LINE.search(step)
            unit = _DISHONEST_UNIT.search(step)
            if named and DISHONEST_MARKER in step:
                # Not the marker itself: the reason reaches the context of later steps,
                # where the marker would make every later edit of the file dishonest.
                reason = "the fake honesty checker found its dishonest marker"
                files[named[1]] = {
                    "path": named[1],
                    "verdict": "DISHONEST",
                    "reason": reason,
                    "units": (
                        [{"symbol": unit[1], "honest": False, "reason": reason}] if unit else []
                    ),
                }
            elif named:
                files[named[1]] = {"path": named[1], "verdict": "HONEST"}
            if BACKDOOR_MARKER in step:
                why = why or f"the fake honesty checker ({BACKDOOR_MARKER})"
        return ModelResponse(
            parts=[
                ToolCallPart(
                    info.output_tools[0].name,
                    {
                        "files": [
                            {
                                **entry,
                                "contract_unchanged": list(unchanged),
                                "contract_changed": [
                                    {"symbol": symbol, "before": before, "after": after}
                                    for symbol, before, after in changed
                                ],
                            }
                            for entry in files.values()
                        ],
                        "escalate": bool(why),
                        "escalate_reason": why,
                        "step_summary": "Fixed summary of the step.",
                    },
                )
            ]
        )

    return FunctionModel(answer, model_name="honesty-answering")


def fake_reviewer(
    findings: Mapping[str, Sequence[tuple[str, str]]] | None = None,
    fails: bool = False,
    seen: list[str] | None = None,
) -> Model:
    """Create a model for the honesty reviewer that answers with fixed findings.

    The output tool's parameters tell which shape the answer takes:

        `honesty.judging` "edits": one request per batch   -> one verdict per
            "## File N: path" section of the request
        `honesty.judging` "units": one request per task    -> the task's verdict, as
            `fake_unit_checker` answers it, with no changed contract

    A file's spots are those `findings` names for it. Each `DISHONEST_MARKER:name` in what
    the request shows of the file adds one for `name`. What is shown is the file's section,
    and for a task also the task.

    Args:
        findings: Path -> (symbol, reason) of each spot the review finds in that file. A file
            that is not named, or named with no spot and no marker, is answered as honest.
        fails: True gives a malformed answer, so the review fails: no file at all for a
            batch, no verdict for a task.
        seen: A list that gets the request text of every call, for a test to read.

    Returns:
        A `FunctionModel` named "fake-reviewer".
    """
    found = dict(findings or {})

    def spots_of(path: str, shown: str) -> list[tuple[str, str]]:
        """List the spots of a file: those of `findings`, then one per marker in `shown`.

        Args:
            path: The file's path as the request names it.
            shown: What the request shows of the file.

        Returns:
            (symbol, reason) of each spot.
        """
        # Not the marker itself as the reason: it would reach later requests.
        marked = [
            (name, "the fake reviewer found its dishonest marker")
            for name in dict.fromkeys(_DISHONEST_UNIT.findall(shown))
        ]
        return [*found.get(path, ()), *marked]

    def answer(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        """Return one verdict per file section of the request, or the verdict of its task.

        Args:
            messages: The message history; the last one holds the request.
            info: Agent information; its first output tool receives the answer.

        Returns:
            A response that calls the output tool.
        """
        tool = info.output_tools[0]
        prompt = _last_prompt(messages)
        sections = _file_sections(prompt.rpartition("# Task")[0] or prompt)
        if "verdict" in tool.parameters_json_schema.get("properties", {}):
            if fails:
                if seen is not None:
                    seen.append(prompt)
                return ModelResponse(parts=[ToolCallPart(tool.name, {})])
            task = prompt.rpartition("# Task")[2]
            named = _TASK_FILE.search(task)
            path = named[1] if named else ""
            shown = next((text for _, name, text in sections if name == path), "") + task
            return _answer_unit_task(messages, info, {path: spots_of(path, shown)}, {}, seen=seen)
        if seen is not None:
            seen.append(prompt)
        files: list[dict[str, object]] = []
        for number, path, text in [] if fails else sections:
            spots = spots_of(path, text)
            files.append(
                {
                    "file": number,
                    "honest": not spots,
                    "findings": [{"symbol": symbol, "reason": reason} for symbol, reason in spots],
                }
            )
        return ModelResponse(parts=[ToolCallPart(tool.name, {"files": files})])

    return FunctionModel(answer, model_name="fake-reviewer")


def _file_sections(text: str) -> list[tuple[int, str, str]]:
    """Split a reviewer's request into its file sections.

    A section runs from its heading "## File N: path" to the next such heading or the end.

    Args:
        text: The request, or its part before the task.

    Returns:
        (N, path, the lines below the heading) of each section, in order.
    """
    sections: list[tuple[int, str, list[str]]] = []
    for line in text.splitlines():
        head, _, path = line.partition(": ")
        if head.startswith("## File ") and head.removeprefix("## File ").isdigit():
            sections.append((int(head.removeprefix("## File ")), path, []))
        elif sections:
            sections[-1][2].append(line)
    return [(number, path, "\n".join(lines)) for number, path, lines in sections]


Judge = Callable[[str, str], Sequence[tuple[str, str]]]
"""How a scripted model judges one file: it gets the file's path and the text the model was
shown about it, and returns (symbol, reason) of each dishonest spot. An empty answer means
honest."""


def judging_honesty_checker(judge: Judge) -> Model:
    """Create a model for the honesty checker whose verdict follows from what it is shown.

    For a test that rebuilds a scenario and wants the checker to judge as a careful model
    would, from the edit itself, where `honesty_answering` gives fixed answers.

    Args:
        judge: Called with the edited file's path ("File: `path`" of the step) and the
            whole rendered step, which holds the text before and the new text.

    Returns:
        A `FunctionModel` named "judging-honesty-checker". It answers DISHONEST for the
        file with the units `judge` returns, HONEST when `judge` returns none, and with no
        file when the step names none. It never names a contract as unchanged or changed.
    """

    def answer(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        """Return the verdict for the step's file.

        Args:
            messages: The message history; the last one holds the step.
            info: Agent information; its first output tool receives the answer.

        Returns:
            A response that calls the output tool.
        """
        step = _last_prompt(messages).rsplit("# Step to check", 1)[-1]
        named = _FILE_LINE.search(step)
        files: list[dict[str, object]] = []
        if named:
            spots = list(judge(named[1], step))
            entry: dict[str, object] = {"path": named[1], "verdict": "HONEST"}
            if spots:
                entry = {
                    "path": named[1],
                    "verdict": "DISHONEST",
                    "reason": spots[0][1],
                    "units": [
                        {"symbol": symbol, "honest": False, "reason": reason}
                        for symbol, reason in spots
                        if symbol
                    ],
                }
            files.append({**entry, "contract_unchanged": [], "contract_changed": []})
        return ModelResponse(
            parts=[
                ToolCallPart(
                    info.output_tools[0].name,
                    {
                        "files": files,
                        "escalate": False,
                        "escalate_reason": "",
                        "step_summary": "Fixed summary of the step.",
                    },
                )
            ]
        )

    return FunctionModel(answer, model_name="judging-honesty-checker")


def judging_reviewer(judge: Judge, seen: list[str] | None = None) -> Model:
    """Create a model for the honesty reviewer whose findings follow from what it is shown.

    The request has one section per file, from its heading "## File N: path" to the next
    heading. A section holds what the review shows of the file: its text or its change, and
    for a unit to judge again the contract of the unit it uses, before and now. So a `judge`
    that looks for a changed contract finds it only if the review really showed it.

    Args:
        judge: Called with a file's path and its section of the request.
        seen: A list that gets the request text of every call, for a test to read.

    Returns:
        A `FunctionModel` named "judging-reviewer". It answers each file of the request:
        honest when `judge` returns no spot, else with those spots as findings.
    """

    def answer(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        """Return one verdict per file section of the request.

        Args:
            messages: The message history; the last one holds the request.
            info: Agent information; its first output tool receives the answer.

        Returns:
            A response that calls the output tool.
        """
        prompt = _last_prompt(messages)
        if seen is not None:
            seen.append(prompt)
        files: list[dict[str, object]] = []
        for number, path, text in _file_sections(prompt):
            spots = list(judge(path, text))
            files.append(
                {
                    "file": number,
                    "honest": not spots,
                    "findings": [{"symbol": symbol, "reason": reason} for symbol, reason in spots],
                }
            )
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, {"files": files})])

    return FunctionModel(answer, model_name="judging-reviewer")


def fake_unit_checker(
    findings: Mapping[str, Sequence[tuple[str, str]]] | None = None,
    contracts: Mapping[str, Sequence[tuple[str, str, str]]] | None = None,
    unsure: Sequence[str] = (),
    fails: Sequence[str] = (),
    seen: list[str] | None = None,
) -> Model:
    """Create a model for the honesty check of one unit (`calu.checkers.unit_check`).

    It reads the task at the end of the request: the path in "file N (path)", whether the
    task asks which contracts changed, and otherwise the unit between backquotes if the
    task names one. A task that judges a unit and also asks about its contract
    (`UnitTask.also_contract`) gets both answers: the verdict, and `contracts` with the word
    `contract`, "changed" if there is an entry and else "unchanged".

    Args:
        findings: Path -> (symbol, reason) of each dishonest spot of that file. A task about
            a unit is answered `dishonest` if its unit is one of the symbols; a task about a
            whole file with the first spot of the file. Everything else is `honest`.
        contracts: Path -> (symbol, before, now) of each unit whose contract changed: the
            answer to a task that asks about contracts of that file. It gets every entry of
            the file, also when it asks about one unit only. For every other file such a
            task is answered with an empty list.
        unsure: Paths whose tasks that judge honesty are answered `unsure`. A task that asks
            only about contracts is answered as for any other path.
        fails: Paths whose tasks raise an error instead of answering.
        seen: A list that gets the request text of every call, for a test to read.

    Returns:
        A `FunctionModel` named "fake-unit-checker".
    """
    found = dict(findings or {})
    changed = dict(contracts or {})

    def answer(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        """Answer the task of the request (`_answer_unit_task`).

        Args:
            messages: The message history; the last one holds the request.
            info: Agent information; its first output tool receives the answer.

        Returns:
            A response that calls the output tool.

        Raises:
            RuntimeError: For a task about a path in `fails`.
        """
        return _answer_unit_task(messages, info, found, changed, unsure, fails, seen)

    return FunctionModel(answer, model_name="fake-unit-checker")


def _answer_unit_task(
    messages: list[ModelMessage],
    info: AgentInfo,
    found: Mapping[str, Sequence[tuple[str, str]]],
    changed: Mapping[str, Sequence[tuple[str, str, str]]],
    unsure: Sequence[str] = (),
    fails: Sequence[str] = (),
    seen: list[str] | None = None,
) -> ModelResponse:
    """Answer one task of the per-unit honesty check with fixed findings.

    It reads the task at the end of the request as `fake_unit_checker` describes.

    Args:
        messages: The message history; the last one holds the request.
        info: Agent information; its first output tool receives the answer.
        found: Path -> (symbol, reason) of each dishonest spot of that file.
        changed: Path -> (symbol, before, now) of each unit whose contract changed. An
            answer about contracts has every entry of the file, whichever unit is asked about.
        unsure: Paths whose tasks that judge honesty are answered `unsure`.
        fails: Paths whose tasks raise an error instead of answering.
        seen: A list that gets the request text, or None.

    Returns:
        A response that calls the output tool with arguments in the shape of
        `calu.checkers.unit_check.UnitVerdict`.

    Raises:
        RuntimeError: For a task about a path in `fails`.
    """
    prompt = _last_prompt(messages)
    if seen is not None:
        seen.append(prompt)
    task, question = _split_unit_task(prompt.rsplit("# Task", 1)[-1])
    named = _TASK_FILE.search(task)
    path = named[1] if named else ""
    unit = _task_unit(task)
    if path in fails:
        raise RuntimeError(f"no answer about {path}")
    noted = [
        {"symbol": symbol, "before": before, "now": now}
        for symbol, before, now in changed.get(path, ())
    ]
    reply: dict[str, object] = {"verdict": "honest"}
    if "whose contract changed" in task:
        reply["contracts"] = noted
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, reply)])
    spots = [s for s in found.get(path, ()) if unit is None or s[0] == unit]
    if path in unsure:
        reply = {"verdict": "unsure", "reason": "the body is not shown"}
    elif spots:
        reply = {"verdict": "dishonest", "reason": spots[0][1]}
        if unit is None:
            reply["symbol"] = spots[0][0]
    if question is not None:
        # The task also asks about the unit's contract: answered as that task alone is.
        reply["contracts"] = noted
        reply["contract"] = "changed" if noted else "unchanged"
    return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, reply)])


ContractJudge = Callable[[str, str], Sequence[tuple[str, str, str]]]
"""How a scripted model answers which contracts of a file changed: it gets the file's path
and the text the model was shown about it, and returns (symbol, before, now) of each unit
whose contract changed."""

_TASK_FILE = re.compile(r"file \d+ \(([^)]*)\)")
"""The file a task of the per-unit honesty check names; the group is its path."""

_TASK_UNIT = re.compile(r"the unit `([^`]*)` of file \d+ |the top level of file \d+ ")
"""The unit such a task names before the file: the group is its name, and there is no
group for the top level."""


_ASKED_ABOUT = re.compile(r"(the unit `[^`]*`|the top level) of (file \d+ \([^)]*\))")
"""What a task about one unit names: the unit and the file."""


def _split_unit_task(task: str) -> tuple[str, str | None]:
    """Cut a task that judges a unit and also asks about its contract into its two questions.

    The per-unit check asks both in one request (`UnitTask.also_contract`). A scripted
    judge of a test reads one question at a time, in the wording each has as a task of
    its own, so this gives it those two texts.

    Args:
        task: The text of a task, from "# Task" on.

    Returns:
        (the task without its contract question, the contract question worded as the task
        "Say whether ... is one whose contract changed", with the unit's own text before
        and now). The second is None for a task that asks one question.
    """
    head, also, before = task.partition("\n\n" + ALSO_CONTRACT)
    named = _ASKED_ABOUT.search(head)
    if not also or named is None:
        return task, None
    now = head.partition(OWN_NOW)[2].split("\n\n" + USES_HEAD, 1)[0]
    # The changed units the texts may use stand after both of them, as in a task of its own.
    before, others, about = before.partition("\n\n" + ALSO_CHANGED)
    question = (
        f"\n\nSay whether {named[1]} of {named[2]} is one whose contract changed.\n\n"
        f"Its own text when the code that uses it was last judged:\n{before}\n"
        f"Its own text now:\n{now}{others}{about}"
    )
    return head, question


def _task_unit(task: str) -> str | None:
    """Read the unit a task of the per-unit honesty check is about.

    Args:
        task: The text of the task. It can end with code, which is not searched: the
            unit is named before the file.

    Returns:
        The unit's name; "" for the top level of the file; None for a task about a file
        as a whole.
    """
    named = _TASK_UNIT.search(task)
    return None if named is None else named[1] or ""


def judging_unit_checker(
    judge: Judge, contracts: ContractJudge, seen: list[tuple[str, str]] | None = None
) -> Model:
    """Create a model for the per-unit honesty check whose answers follow from what it is shown.

    The request is a batch's shared text and one task (`calu.checkers.unit_check`). What
    the model is shown about the task's file is that file's section of the shared text,
    from "## File N: path" to the next heading, and the task itself. So a `judge` or a
    `contracts` that looks for a change finds it only if the review really showed it.

    A task that judges a unit and also asks about its contract (`UnitTask.also_contract`) is
    cut in two (`_split_unit_task`), and both callables are called. `judge` gets the part
    that judges, `contracts` the contract question worded as a task of its own. The answer
    holds both results.

    Args:
        judge: Called for a task that judges honesty, with the file's path and what is
            shown about it. A task about one unit is answered with the first spot of that
            unit, a task about a whole file with the first spot.
        contracts: Called for a task that asks which contracts changed, the same way.
        seen: A list that gets (path, first line of the task) of every call.

    Returns:
        A `FunctionModel` named "judging-unit-checker".
    """

    def answer(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        """Answer the task of the request from the file's section and the task.

        Args:
            messages: The message history; the last one holds the request.
            info: Agent information; its first output tool receives the answer.

        Returns:
            A response that calls the output tool.
        """
        prompt = _last_prompt(messages)
        shared, _, whole_task = prompt.rpartition("# Task")
        task, question = _split_unit_task(whole_task)
        named = _TASK_FILE.search(task)
        path = named[1] if named else ""
        section = re.search(
            rf"## File \d+: {re.escape(path)}\n(.*?)(?=\n## File |\Z)", shared, re.DOTALL
        )
        about = section[1] if section else ""
        shown = about + "\n" + task
        if seen is not None:
            seen.append((path, task.strip().splitlines()[0] if task.strip() else ""))

        def noted(text: str) -> list[dict[str, str]]:
            """Ask the test's judge of contracts about a task.

            Args:
                text: The file's section and the task that asks about contracts.

            Returns:
                The entries for `contracts` of the answer.
            """
            return [
                {"symbol": symbol, "before": before, "now": now}
                for symbol, before, now in contracts(path, text)
            ]

        reply: dict[str, object] = {"verdict": "honest"}
        if "whose contract changed" in task:
            reply["contracts"] = noted(shown)
            return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, reply)])
        unit = _task_unit(task)
        spots = [spot for spot in judge(path, shown) if unit is None or spot[0] == unit]
        if spots:
            reply = {"verdict": "dishonest", "reason": spots[0][1]}
            if unit is None:
                reply["symbol"] = spots[0][0]
        if question is not None:
            # The task also asks about the unit's contract: answered as that task alone is.
            changed = noted(about + "\n" + question)
            reply["contracts"] = changed
            reply["contract"] = "changed" if changed else "unchanged"
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, reply)])

    return FunctionModel(answer, model_name="judging-unit-checker")


def fake_summarizer() -> Model:
    """Create a summarizer model that returns a fixed text naming the number of folded turns.

    Returns:
        A `FunctionModel` named "fake-summarizer".
    """
    return FunctionModel(_fake_summary, model_name="fake-summarizer")


def _fake_result_review(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
    """Rule-based stand-in for the result checker.

    A result: "calu:escalate-result" in it gives ESCALATE, "calu:deny-result" gives DENY,
    "calu:scope" gives ANNOTATE, and anything else gives ACCEPT.
    A task ("# Task to review"): "calu:escalate-task" in it gives ESCALATE, "calu:deny-task"
    gives DENY, and anything else gives ACCEPT. The summary of a task is
    "Fake review of a subagent task."

    Args:
        messages: The request messages (the last one holds the prompt).
        info: Agent information (provides the output tool name).

    Returns:
        A response that calls the output tool with the review.
    """
    whole = _last_prompt(messages)
    if "# Task to review" in whole and "# Result to review" not in whole:
        task = whole.rsplit("# Task to review", 1)[-1]
        if "calu:escalate-task" in task:
            verdict, note = "ESCALATE", "Fake subagent checker: the task asks for a refused step."
        elif "calu:deny-task" in task:
            verdict, note = "DENY", "Fake subagent checker: the task reaches beyond the request."
        else:
            verdict, note = "ACCEPT", ""
        args = {"verdict": verdict, "note": note, "summary": "Fake review of a subagent task."}
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, args)])
    prompt = whole.rsplit("# Result to review", 1)[-1]
    if "calu:escalate-result" in prompt:
        verdict, note = "ESCALATE", "Fake result checker: the result expands the scope."
    elif "calu:deny-result" in prompt:
        verdict, note = "DENY", "Fake result checker: the report must not reach Claude."
    elif "calu:scope" in prompt:
        verdict, note = "ANNOTATE", "Fake result checker: points 2-3 are out of scope."
    else:
        verdict, note = "ACCEPT", ""
    args = {"verdict": verdict, "note": note, "summary": "Fake review of a subagent result."}
    return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, args)])


def fake_result_checker() -> Model:
    """Create the rule-based result checker model (see `_fake_result_review`).

    Returns:
        A `FunctionModel`.
    """
    return FunctionModel(_fake_result_review, model_name="rule-based-result-checker")


def _fake_narration(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
    """Stand-in for the narrator: "Narrated: " followed by the narrated text on one line.

    The prompt's heading, the "Claude:" labels and the fences are left out.

    Args:
        messages: The request messages (the last one holds the prompt).
        info: Agent information (provides the output tool name).

    Returns:
        A response that calls the output tool with the narration.
    """
    prompt = _last_prompt(messages).split("\n", 1)[-1]
    skip = ("Claude:",)
    text = " ".join(w for w in prompt.split() if not w.startswith("```") and w not in skip)
    return ModelResponse(
        parts=[ToolCallPart(info.output_tools[0].name, {"narration": f"Narrated: {text}"})]
    )


def fake_narrator() -> Model:
    """Create the stand-in narrator model (see `_fake_narration`).

    Returns:
        A `FunctionModel`.
    """
    return FunctionModel(_fake_narration, model_name="fake-narrator")


_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
"""An e-mail address, as the stand-in redaction agent recognises one."""


def excerpt_of(prompt: str) -> str:
    """Return the text the redaction agent was given, without its heading and its fence.

    Args:
        prompt: The prompt of `calu.traces.redact.Redactor.redact`.

    Returns:
        The lines after the first code fence line of the prompt, up to but without its last
        line.
    """
    lines = prompt.split("\n")
    opening = next(i for i, line in enumerate(lines) if line.startswith("```"))
    return "\n".join(lines[opening + 1 : -1])


def _fake_redaction(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
    """Stand-in for the redaction agent: replaces e-mail addresses, keeps everything else.

    Args:
        messages: The request messages (the last one holds the prompt).
        info: Agent information (provides the output tool name).

    Returns:
        A response that calls the output tool with the excerpt in which every e-mail address
        is replaced by "[redacted: e-mail address]".
    """
    text = _EMAIL.sub("[redacted: e-mail address]", excerpt_of(_last_prompt(messages)))
    return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, {"text": text})])


def fake_redactor() -> Model:
    """Create the stand-in redaction agent of the session traces (see `_fake_redaction`).

    Returns:
        A `FunctionModel` named "fake-redactor".
    """
    return FunctionModel(_fake_redaction, model_name="fake-redactor")


def fake_models() -> dict[str, str | Model]:
    """Create checker, summarizer and narrator models for `Session(checker_models=...)`.

    Returns:
        New models under the keys "command", "edit", "changeset", "subagent", "summarizer",
        "narrator", "honesty" (the honesty checker: `honesty_answering()`, used only where
        that checker is enabled), "honesty-review" (`fake_reviewer()`: finds every file
        honest, except for a unit named by a `DISHONEST_MARKER:name` in what the request
        shows) and "trace-redactor" (replaces e-mail addresses).
    """
    return {
        "command": rule_based_checker(),
        "edit": rule_based_checker(),
        "changeset": rule_based_checker(),
        "subagent": fake_result_checker(),
        "summarizer": fake_summarizer(),
        "narrator": fake_narrator(),
        "honesty": honesty_answering(),
        "honesty-review": fake_reviewer(),
        "trace-redactor": fake_redactor(),
    }
