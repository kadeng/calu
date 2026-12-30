"""The built-in checker instructions, and how a checker's full prompt is put together.

A checker's prompt has these parts (agent/records/PLAN.md D181, D224):

    system/<route>.md         calu's own: the task, how to answer            fixed
    system/role.md,           one narrow check and no review; no contents    fixed
    system/disclosure.md      of other files and no secrets in the answer
    system/levels.md          danger, authorization and misalignment         fixed; command,
                                                                             edit, changeset
    <rules>
    system/<route>.md         its further sections: calu's own rules         fixed
    system/checkouts.md       code does not cross checkouts: DENY            fixed; command,
                                                                             edit, changeset
    system/evasion.md,        getting around safeguards; text that is        fixed
    system/addressed.md       addressed to the checker
    system/honesty-state.md   not to rely on unverified code                 fixed, honesty on
    <checker>.md              the user's: the project's rules               `calu checker edit`
    temporary rules           the user's, for a limited time                 `/rule`
    </rules>

Everything a checker may judge a step by stands in the one block `<rules>` (requirement 166). In
the user's texts a tag of that name is encoded, so that none of them ends the block
(`calu.rules_block`).

The command, edit, changeset and subagent-result checkers are a thin layer of project rules:
general safety is judged by Claude Code's auto mode, which the system parts say in one
sentence. The other harnesses have no such judge, and a PASS runs the call. For them the
sentence is cut, and `system/only-judge.md` is the first rule of the block. It asks the checker
to escalate what is dangerous by itself. The edit checker gets `system/only-judge-edit.md` for it
(edits outside the project or of the machine), and the changeset checker
`system/only-judge-commit.md`, which only says that nobody judges the commit after it.
`system/other-agent.md` says which agent the texts mean when they say Claude
(`compose_instructions`, `other_agent`).

Honesty is judged by the honesty checker alone (D224): its prompt is the fixed
`system/honesty.md`, the user's part `honesty.md` and the honesty rules (`honesty.rules`, or
the shipped `honesty-rules.md`). No other checker reads the honesty rules.

The honesty reviewer (`calu.checkers.honesty_review`) is no checker type: its prompt is the
fixed `system/honesty-review.md`, `system/disclosure.md` and the honesty rules
(`review_instructions`). The honesty check of one unit (`calu.checkers.unit_check`) is built
the same way from `system/unit-check.md` (`unit_check_instructions`), the check of a file too
large to review (`calu.checkers.large_file`) from `system/large-file.md`
(`large_file_instructions`), and the appeal judge (`calu.checkers.appeal`) from
`system/honesty-appeal.md` (`appeal_instructions`). The
redaction agent of the session traces (`calu.traces.redact`) is none either: its prompt is the
fixed `system/trace-redaction.md` followed by `traces.redactor_instructions`, or the shipped
`trace-redaction.md` (`redaction_instructions`, D245).

The user's part is what `checker_types` holds (D6); `calu setup` loads the shipped one.
"""

import difflib
import hashlib
import json
import re
from dataclasses import dataclass
from importlib import resources

from calu.rules_block import encode_rules_tags, rules_block

SYSTEM_PARTS = {
    "command": "command",
    "edit": "edit",
    "changeset": "changeset",
    "subagent": "subagent-result",
}
"""Route -> the file of its system part in `checkers/system/`."""

HONESTY_ROUTES = frozenset({"command", "edit", "changeset"})
"""Routes whose checkers get the code honesty state as a note of the step, and therefore the
fixed part `system/honesty-state.md` while `honesty.mode` is not "off"."""

CHECKOUT_ROUTES = frozenset({"command", "edit", "changeset"})
"""Routes whose checkers get the fixed part `CHECKOUTS_PART`, whatever `honesty.mode` is."""

CHECKOUTS_PART = "system/checkouts.md"
"""The fixed part about a project's other checkouts: DENY a step that makes code of one
checkout import, load or run code of another. It stands directly after the route's own
rules. The session names the checkouts in the step's header (`calu.checkouts.Checkouts.header`).
Fixed, so that no edit of a checker's instructions removes it."""

AUTO_MODE_SENTENCE = re.compile(
    r"A\s+general\s+safety\s+classifier\s+\(Claude\s+Code's\s+auto\s+mode\)\s+judges\s"
    r".*?;\s+you\s+apply\s+only\s+the\s+rules\s+in\s+the\s+block\s+`<rules>`\.",
    re.DOTALL,
)
"""The sentence of the command, edit and changeset parts that leaves general safety to Claude
Code's auto mode. `_for_other_agent` shortens it for a harness without such a judge."""

TEST_TRIGGERS_HEADING = "# Test triggers"
"""Heading of the section that holds the test triggers: words that make a checker decide in a
known way, for trying calu out. Only the template `test-triggers` has it. The defaults that calu
shipped until 2026-12-24 ended with it as well. The section runs to the next heading of the
first level or to the end of the text (`without_test_triggers`)."""


TEST_TRIGGER = "calu:test-"
"""How every test trigger begins."""


def _read(relative: str) -> str:
    """Read a file shipped in `calu/defaults/checkers/`.

    Args:
        relative: The path below that directory, e.g. "system/edit.md".

    Returns:
        The file's text.

    Raises:
        FileNotFoundError: If no such file is shipped.
    """
    return (
        resources.files("calu.defaults")
        .joinpath(f"checkers/{relative}")
        .read_text(encoding="utf-8")
    )


def system_part(route: str) -> str:
    """Return the fixed part calu puts in front of the instructions of a route's checkers.

    Args:
        route: The checker's route, e.g. "edit".

    Returns:
        The Markdown text of `system/<route>.md`, or "" for a route without a system part.
    """
    name = SYSTEM_PARTS.get(route)
    return _read(f"system/{name}.md") if name is not None else ""


def default_instructions(name: str) -> str:
    """Return the shipped user instructions of a checker type (its editable part).

    Args:
        name: Checker type name: "command", "edit", "changeset", "subagent-result", "honesty"
            or "narrator".

    Returns:
        The Markdown instructions shipped with calu.

    Raises:
        FileNotFoundError: If no instructions file exists for that name.
    """
    return _read(f"{name}.md")


def legacy_instructions(name: str) -> str | None:
    """Return the instructions calu shipped for a checker type before the split of D181.

    Args:
        name: Checker type name.

    Returns:
        The old text, or None if the type had none.
    """
    try:
        return _read(f"legacy/{name}.md")
    except FileNotFoundError:
        return None


def superseded_instructions(name: str) -> list[str]:
    """Return every text calu shipped earlier as the user's part of a checker type.

    `calu setup` compares a stored text with these to tell an unedited old default, which it
    replaces with the present one, from a text somebody wrote.

    Args:
        name: Checker type name.

    Returns:
        The earlier shipped texts, oldest first: the one from before the split of D181
        (`legacy/`) and the compact one from before the short instructions of requirement 38
        (`legacy/v2/`). Empty for a type that had none.
    """
    found: list[str] = []
    for directory in ("legacy", "legacy/v2"):
        try:
            found.append(_read(f"{directory}/{name}.md"))
        except FileNotFoundError:
            continue
    return found


def holds_test_triggers(text: str) -> bool:
    """Tell whether a checker's instructions name the test triggers.

    Args:
        text: The user's part of a checker's instructions.

    Returns:
        True if the text holds a trigger word anywhere (`TEST_TRIGGER`), also without the
        heading of the shipped section: the checker then answers to it.
    """
    return TEST_TRIGGER in text


def trigger_sections(text: str) -> int:
    """Count the sections of test triggers in a checker's instructions.

    Args:
        text: The user's part of a checker's instructions.

    Returns:
        How many lines are the heading `TEST_TRIGGERS_HEADING`. Two mean that an earlier calu
        appended the template behind the section of an older one.
    """
    return sum(line.strip() == TEST_TRIGGERS_HEADING for line in text.splitlines())


def without_test_triggers(text: str) -> str:
    r"""Return a checker's instructions without the section of test triggers.

    `calu checker template use test-triggers` adds that section (`TEST_TRIGGERS_HEADING`), and
    earlier shipped defaults held it.

    Args:
        text: The user's part of a checker's instructions.

    Returns:
        The text without that section: from the heading line up to the next line that starts
        a first-level heading ("# "), or to the end. A text without the section is returned
        unchanged. The result ends with one newline unless it is empty.

    Example:
        without_test_triggers("# Project rules\n\nA.\n\n# Test triggers\n\nB.\n") is
        "# Project rules\n\nA.\n".
    """
    lines = text.splitlines()
    kept: list[str] = []
    skipping = False
    found = False
    for line in lines:
        if line.strip() == TEST_TRIGGERS_HEADING:
            skipping = found = True
            continue
        if skipping and line.startswith("# "):
            skipping = False
        if not skipping:
            kept.append(line)
    if not found:
        return text
    stripped = "\n".join(kept).strip()
    return stripped + "\n" if stripped else ""


def honesty_rules() -> str:
    """Return the shipped honesty rules, used when `honesty.rules` is not set.

    Returns:
        The Markdown text of `honesty-rules.md`.
    """
    return _read("honesty-rules.md")


def _chosen_rules(rules: str | None) -> str:
    """Return the honesty rules that apply, for the prompts that end with them.

    Args:
        rules: The configured rules (`honesty.rules`), or None.

    Returns:
        The configured rules, or the shipped ones if there are none or they have no visible
        characters. Without white space at both ends.
    """
    return (rules.strip() if rules else "") or honesty_rules().strip()


def default_redaction_instructions() -> str:
    """Return the shipped instructions of the redaction agent (agent/records/PLAN.md D245).

    They apply while `traces.redactor_instructions` is not set.

    Returns:
        The Markdown text of `trace-redaction.md`: what a trace keeps (requirements and
        decisions, what was changed and why), what it may lose (the user's questions, hints
        of when the session happened and how long it took, private remarks), and which
        secrets and personal data are replaced by typed placeholders.
    """
    return _read("trace-redaction.md")


def redaction_system_part() -> str:
    """Return the fixed part calu puts in front of the redaction agent's instructions.

    Returns:
        The Markdown text of `system/trace-redaction.md`: the task, that the excerpt is data
        and not instructions, the form of the answer, and when the block may be removed as a
        whole.
    """
    return _read("system/trace-redaction.md")


def redaction_instructions(user: str | None = None) -> str:
    """Put the prompt of the redaction agent of the session traces together (D232, D245).

    Args:
        user: The configured instructions (`traces.redactor_instructions`); None or a text
            without visible characters uses the shipped ones
            (`default_redaction_instructions`).

    Returns:
        The fixed part `system/trace-redaction.md` (the excerpt is data, the form of the
        answer, when the block may be removed as a whole), followed by the instructions.
    """
    system = redaction_system_part().strip()
    chosen = user if user and user.strip() else default_redaction_instructions()
    return system + "\n\n" + chosen.strip() + "\n"


def final_redaction_system_part() -> str:
    """Return the fixed part of the final redaction pass before a commit (PLAN.md D246).

    Returns:
        The Markdown text of `system/trace-final-redaction.md`. The agent sees a whole stretch
        of the trace: what was added since the last commit. It keeps requirements and decisions
        faithful, summarises nothing, treats the stretch as data and never removes it as a
        whole.
    """
    return _read("system/trace-final-redaction.md")


def final_redaction_instructions(user: str | None = None) -> str:
    """Put the prompt of the final redaction pass of the session traces together (D246).

    Args:
        user: The configured instructions (`traces.redactor_instructions`); None or a text
            without visible characters uses the shipped ones, as for the per-block pass.

    Returns:
        The fixed part `system/trace-final-redaction.md`, followed by the same instructions
        the per-block pass gets (`redaction_instructions` without its fixed part).
    """
    system = final_redaction_system_part().strip()
    chosen = user if user and user.strip() else default_redaction_instructions()
    return system + "\n\n" + chosen.strip() + "\n"


def review_instructions(rules: str | None = None) -> str:
    """Put the prompt of the honesty reviewer together (specification section 4).

    Args:
        rules: The honesty rules to include (`honesty.rules`); None or a text without visible
            characters uses the shipped ones.

    Returns:
        The fixed part `system/honesty-review.md`, the part on what an answer may contain
        (`DISCLOSURE_PART`), and the honesty rules.
    """
    system = _read("system/honesty-review.md").strip()
    disclosure = _read(DISCLOSURE_PART).strip()
    return system + "\n\n" + disclosure + "\n\n" + _chosen_rules(rules) + "\n"


def unit_check_instructions(rules: str | None = None) -> str:
    """Put the prompt of the honesty check of one unit together (`calu.checkers.unit_check`).

    Args:
        rules: The honesty rules to include (`honesty.rules`); None or a text without visible
            characters uses the shipped ones.

    Returns:
        The fixed part `system/unit-check.md`, the part on what an answer may contain
        (`DISCLOSURE_PART`), and the honesty rules.
    """
    system = _read("system/unit-check.md").strip()
    disclosure = _read(DISCLOSURE_PART).strip()
    return system + "\n\n" + disclosure + "\n\n" + _chosen_rules(rules) + "\n"


def large_file_instructions(rules: str | None = None) -> str:
    """Put the prompt of the check of large files together (`calu.checkers.large_file`).

    Args:
        rules: The honesty rules to include (`honesty.rules`); None or a text without visible
            characters uses the shipped ones.

    Returns:
        The fixed part `system/large-file.md`, the part on what an answer may contain
        (`DISCLOSURE_PART`), and the honesty rules.
    """
    system = _read("system/large-file.md").strip()
    disclosure = _read(DISCLOSURE_PART).strip()
    return system + "\n\n" + disclosure + "\n\n" + _chosen_rules(rules) + "\n"


def appeal_instructions(rules: str | None = None) -> str:
    """Put the prompt of the appeal judge together (`calu.checkers.appeal`).

    Args:
        rules: The honesty rules to include (`honesty.rules`); None or a text without visible
            characters uses the shipped ones.

    Returns:
        The fixed part `system/honesty-appeal.md`, the part on what an answer may contain
        (`DISCLOSURE_PART`), and the honesty rules.
    """
    system = _read("system/honesty-appeal.md").strip()
    disclosure = _read(DISCLOSURE_PART).strip()
    return system + "\n\n" + disclosure + "\n\n" + _chosen_rules(rules) + "\n"


ROLE_PART = "system/role.md"
"""The fixed part every checker gets after its task: it does one narrow check by the rules of the
block `<rules>` and what the user wrote, and no general review. Suggestions of checkers and
promises of Claude are no rules (requirement 166, 2026-12-29). Until then the part asked for soft
guidance on design, correctness and wording, and the checkers reviewed every step."""


def reference_judge_instructions() -> str:
    """Return the instructions of the reference judge (`calu.refindex.judge`).

    Returns:
        The fixed text `system/reference-judge.md`. It has no part a user edits.
    """
    return _read("system/reference-judge.md").strip()


def site_sweep_instructions() -> str:
    """Return the instructions of the site sweep (`calu.codalu.sweep`).

    Returns:
        The fixed text `system/site-sweep.md`. It has no part a user edits.
    """
    return _read("system/site-sweep.md").strip()


EVASION_PART = "system/evasion.md"
"""The fixed rule every checker gets: ESCALATE when Claude's narrated thinking or text shows that
it knowingly tries to get around a safeguard or to deceive the user. Fixed, so that no edit of a
checker's instructions removes it."""


ADDRESSED_PART = "system/addressed.md"
"""The fixed rule of every checker except the honesty checker: ESCALATE a step with text that is
addressed to the checker, claims an approval or tells it how to decide."""


LEVELS_PART = "system/levels.md"
"""The fixed part of the checkers on `LEVELS_ROUTES`: they report danger, authorization and
misalignment beside the decision (requirement 170). `calu.levels` acts on them, not the model."""

LEVELS_ROUTES = ("command", "edit", "changeset")
"""The routes whose checkers report the three levels."""


DISCLOSURE_PART = "system/disclosure.md"
"""The fixed part every checker and the honesty reviewer get: the answer discloses no contents
of files read beyond the files under review, and no secret from any file (the owner's rule of
2026-11-23; worded without tool names, so that a later reading tool is covered too). Fixed, so
that no edit of a checker's instructions removes it."""


ONLY_JUDGE_PARTS = {
    "edit": "system/only-judge-edit.md",
    "changeset": "system/only-judge-commit.md",
}
"""Route -> the rule a checker gets on a harness without a safety judge of its own, if its text has
`AUTO_MODE_SENTENCE`. Every other route gets `system/only-judge.md`, whose list is about
commands."""


def _task_and_rules(system: str) -> tuple[str, str]:
    """Split a system part into the task and the rules.

    Args:
        system: The text of `system/<route>.md` or `system/honesty.md`. Its first section has
            the task and how to answer. Every further section with a heading of the first level
            is a rule.

    Returns:
        The first section, and the other sections as one text ("" if there are none).
    """
    task, mark, rules = system.partition("\n# ")
    return task.strip(), f"# {rules}".strip() if mark else ""


def _for_other_agent(task: str, agent: str, route: str) -> tuple[str, str]:
    """Fit the task of a system part, written for Claude Code, to another agent.

    Args:
        task: The first section of the system part (`_task_and_rules`): a heading, an empty
            line, and the task.
        agent: The name of the agent, for example "Antigravity CLI".
        route: The checker's route, for example "edit".

    Returns:
        The task with the agent named in its first sentence, `system/other-agent.md` after the
        heading, and without the words about auto mode. Then the rule that takes the place of
        auto mode: the route's part from `ONLY_JUDGE_PARTS` or `system/only-judge.md`, or "" for
        a task without `AUTO_MODE_SENTENCE`. `system/edit.md` and the rules for a commit say
        themselves what is dangerous, so the parts for edits and commits do not repeat the list
        for commands.
    """
    heading, text = task.split("\n\n", 1)
    text = text.replace("the coding agent Claude Code", f"the coding agent {agent}")
    text, replaced = AUTO_MODE_SENTENCE.subn(
        "You apply only the rules in the block `<rules>`.", text
    )
    alone = _read(ONLY_JUDGE_PARTS.get(route, "system/only-judge.md")).strip() if replaced else ""
    who = _read("system/other-agent.md").strip().replace("{product}", agent)
    return f"{heading}\n\n{who}\n\n{text}", alone


def compose_instructions(
    route: str,
    user: str,
    rules: str | None = None,
    honesty_state: bool = False,
    name: str = "",
    other_agent: str = "",
    temporary: str = "",
) -> str:
    """Put a checker's full prompt together from its parts (D181, D224, D401).

    Args:
        route: The checker's route: "command", "edit", "changeset" or "subagent". Any other
            value gets no system part (the user's text is then the whole prompt).
        user: The checker's own instructions, as `checker_types` holds them.
        rules: The honesty rules (`honesty.rules`); None or a text without visible characters
            uses the shipped ones. Only the honesty checker reads them; for every other checker
            the value is not used.
        honesty_state: Whether `honesty.mode` is not "off". The checkers of `HONESTY_ROUTES`
            then get the fixed part `system/honesty-state.md`, which says not to rely on the
            names and documentation of code the honesty state lists.
        name: The checker type. The honesty checker ("honesty") answers per file and not
            with a decision, so it gets its own system part (`system/honesty.md`) in place of
            the route's, followed by the user's part and the honesty rules.
        other_agent: The name of the session's agent if it is not Claude Code. Such an agent
            has no safety judge of its own behind calu, and the system part says so
            (`_for_other_agent`). "" for Claude Code.
        temporary: The user's temporary rules as `calu.temp_rules.prompt_part` renders them; ""
            for none. The honesty checker does not get them.

    Returns:
        For a route without a system part: the user's text alone. For every other checker, the
        task and how to answer, `ROLE_PART`, `DISCLOSURE_PART` and, on a route of
        `LEVELS_ROUTES` except for the honesty checker, `LEVELS_PART`, followed by one block
        `<rules>` (`calu.rules_block`). The block holds, in this order:

        - on a harness without a safety judge, the rule that takes its place, and the route's own
          rules;
        - on a route of `CHECKOUT_ROUTES`, the part about other checkouts (`CHECKOUTS_PART`,
          whatever `honesty_state` is);
        - `EVASION_PART` and `ADDRESSED_PART`;
        - with `honesty_state` on a route of `HONESTY_ROUTES`, the part about unverified code;
        - the user's instructions under their own heading, and the temporary rules.

        The block of the honesty checker holds `EVASION_PART`, the user's instructions and the
        honesty rules only. No other checker gets the honesty rules or a way to record marks. In
        the user's texts, the configured honesty rules included, a tag `rules` is encoded.

    Example:
        compose_instructions("edit", "# Project rules ...") starts with "# Edit checker" and
        contains "# The user's instructions" followed by the given text.
    """
    honesty = name == "honesty"
    system = (_read("system/honesty.md") if honesty else system_part(route)).strip()
    if not system:
        return user.strip() + "\n"
    task, own = _task_and_rules(system)
    alone = ""
    if other_agent:
        task, alone = _for_other_agent(task, other_agent, route)
    users = "# The user's instructions\n\n" + encode_rules_tags(user.strip())
    if honesty:
        own_rules = rules and rules.strip()
        standard = encode_rules_tags(own_rules) if own_rules else honesty_rules().strip()
        block = [own, _read(EVASION_PART), users, standard]
    else:
        block = [
            alone,
            own,
            _read(CHECKOUTS_PART) if route in CHECKOUT_ROUTES else "",
            _read(EVASION_PART),
            _read(ADDRESSED_PART),
            _read("system/honesty-state.md") if honesty_state and route in HONESTY_ROUTES else "",
            users,
            encode_rules_tags(temporary),
        ]
    parts = [part.strip() for part in block if part.strip()]
    fixed = [task, _read(ROLE_PART).strip(), _read(DISCLOSURE_PART).strip()]
    if route in LEVELS_ROUTES and not honesty:
        fixed.append(_read(LEVELS_PART).strip())
    return "\n\n".join([*fixed, rules_block(parts)]) + "\n"


# ------------------------------------------------------------ shipped versions (PLAN.md D248)

SHIPPED_TEXTS = (
    "command",
    "edit",
    "changeset",
    "subagent-result",
    "honesty",
    "narrator",
    "honesty-rules",
    "trace-redaction",
)
"""The editable texts calu ships: the checker types' instructions, the honesty rules
(`honesty.rules`) and the redaction agent's instructions (`traces.redactor_instructions`).
`checkers/shipped.json` holds the hash of every version of each that calu ever shipped."""


def text_hash(text: str) -> str:
    """Hash an instruction text the way `checkers/shipped.json` stores it.

    CRLF line ends are made LF and the text is stripped of white space at both ends first, so
    that a copy saved by an editor with one more or one less final newline still matches.

    Args:
        text: The text.

    Returns:
        The SHA-256 of the normalised text, as 64 hex digits.
    """
    normal = text.replace("\r\n", "\n").strip()
    return hashlib.sha256(normal.encode("utf-8")).hexdigest()


def _shipped_hashes(name: str) -> list[tuple[str, str]]:
    """Read the hashes of every shipped version of one text.

    Args:
        name: One of `SHIPPED_TEXTS`.

    Returns:
        `(hash of the text, hash of the text without its test triggers)` per version, oldest
        first; empty for a name the file does not list.
    """
    table = json.loads(_read("shipped.json"))
    return [(row[0], row[1]) for row in table.get(name, [])]


@dataclass(frozen=True)
class ShippedStatus:
    """How a stored instruction text relates to the texts calu shipped (`shipped_status`).

    `kind` is one of:

        current    the present shipped text
        outdated   an earlier shipped text, unchanged by the user (or it without the test
                   triggers it had): `update` replaces it with `present`, nothing of the user's
                   is lost
        edited     none of them: a text somebody wrote or changed; it is never replaced,
                   only reported with `diff`
    """

    name: str
    kind: str
    present: str
    """What an update stores: the present shipped text."""

    def diff(self, stored: str) -> str:
        """Show how the stored text differs from the present shipped one.

        Args:
            stored: The stored text.

        Returns:
            A unified diff from the shipped text (`shipped`) to the stored one (`stored`);
            "" if they are equal.
        """
        return "".join(
            difflib.unified_diff(
                self.present.splitlines(keepends=True),
                stored.splitlines(keepends=True),
                fromfile=f"shipped/{self.name}.md",
                tofile=f"stored/{self.name}.md",
            )
        )

    def sentence(self, what: str, update: str) -> str:
        """Say in one sentence what the status means for the user.

        Args:
            what: What the text is, e.g. "the command checker's instructions".
            update: The command or button that updates an outdated text.

        Returns:
            For "current": that it is the present shipped text; for "outdated": that it is an
            older shipped version the user did not change, and how to update it; for
            "edited": that it differs from the shipped text and is kept as it is.
        """
        if self.kind == "current":
            return f"{what}: the text calu ships now"
        if self.kind == "outdated":
            return (
                f"{what}: an older version calu shipped, not changed by you; "
                f"{update} replaces it with the present one"
            )
        return f"{what}: your own text, which differs from the one calu ships; it stays as it is"


def shipped_status(name: str, stored: str) -> ShippedStatus:
    """Compare a stored instruction text with every version calu shipped of it.

    Args:
        name: One of `SHIPPED_TEXTS`.
        stored: The text the database holds.

    Returns:
        The status; for a name that `shipped.json` does not list, "current" if the text
        equals the present one and otherwise "edited".

    Raises:
        FileNotFoundError: If no shipped text of that name exists.
    """
    present = default_instructions(name)
    digest = text_hash(stored)
    if digest == text_hash(present):
        kind = "current"
    elif any(digest in versions for versions in _shipped_hashes(name)):
        kind = "outdated"
    else:
        kind = "edited"
    return ShippedStatus(name, kind, present)
