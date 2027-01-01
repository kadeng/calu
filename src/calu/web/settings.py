"""The settings page: everything that steers a session, as one editable page model.

Three stores hold what a human configures, and the page shows them together:

    config rows            every value of `calu.config.Config`, per scope (global or a project)
    checker_types rows     each checker's instructions, and for an extra checker its model
    rules rows             the six allow and deny lists, per scope

`load` reads them, `panes` turns them into the page model below, and `save` writes back what a
submitted form changed, each value through the same `calu.admin` function the command line uses.

    Pane      one screen of the page, chosen in the sidebar       e.g. "Command checker"
      Group   a titled card inside it                             e.g. "Model and limits"
        Field one control                                         e.g. `command_checker.model`

The configuration fields are generated from the model, so a new setting appears without a change
here: a field of a known section lands in that section's pane, and a new section gets a pane of
its own. Only the arrangement (which section belongs to which pane) is written down.

A field's form name says where it is stored:

    claude.model                 a configuration value (the key `calu config set` takes)
    prompt:command               the instructions of the checker type `command`
    checker:honesty:model        a column of the checker type `honesty`
    rules:command-deny           one rule list of the scope
"""

import hashlib
import json
import re
import textwrap
import types
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Literal, Union, get_args, get_origin

from pydantic import BaseModel

from calu import admin, herd, temp_rules
from calu.admin import SHIPPED_SETTINGS
from calu.checkers.policy import Route, ToolPolicy
from calu.checkers.rules import RULE_LISTS
from calu.config import CheckerConfig, Config
from calu.db import Db
from calu.defaults.instructions import (
    SHIPPED_TEXTS,
    SYSTEM_PARTS,
    default_redaction_instructions,
    honesty_rules,
    redaction_system_part,
    shipped_status,
    system_part,
)
from calu.harness import registry as harness_registry
from calu.harness.api import ToolKind

Kind = Literal[
    "bool",
    "choice",
    "int",
    "number",
    "text",
    "model",
    "lines",
    "json",
    "markdown",
    "prompt",
    "rules",
]
"""Which control a field gets in the browser."""

BLOCK_KINDS = frozenset({"lines", "json", "markdown", "prompt", "rules"})
"""Each of these kinds gets an editor below the label, as wide as the pane."""

MODEL_SUGGESTIONS = ("fable", "opus", "sonnet", "haiku")
"""Claude Code's model aliases. The page offers them next to the free-text field
(`claude.model`)."""

MODEL_OPTIONS: tuple[tuple[str, tuple[tuple[str, str], ...]], ...] = (
    (
        "Anthropic API (ANTHROPIC_API_KEY)",
        (
            ("anthropic:claude-haiku-5-5", "Claude Haiku 5.5"),
            ("anthropic:claude-sonnet-5-5", "Claude Sonnet 5.5"),
            ("anthropic:claude-opus-5-5", "Claude Opus 5.5"),
        ),
    ),
    (
        "AWS Bedrock (your AWS credentials)",
        (
            ("bedrock:anthropic.claude-haiku-5-5", "Claude Haiku 5.5"),
            ("bedrock:anthropic.claude-sonnet-5-5", "Claude Sonnet 5.5"),
            ("bedrock:anthropic.claude-opus-5-5", "Claude Opus 5.5"),
            (
                "bedrock:eu.anthropic.claude-haiku-4-5-20251001-v1:0",
                "Claude Haiku 4.5 (EU profile)",
            ),
        ),
    ),
    (
        "Mistral (MISTRAL_API_KEY)",
        (
            ("mistral:mistral-5-flash", "Mistral 5 Flash (for coding agents, 1M context)"),
            ("mistral:mistral-5-nano", "Mistral 5 Nano (1M context)"),
            ("mistral:mistral-small-2603", "Mistral Small 4"),
            ("mistral:mistral-large-4-0", "Mistral Large 4 (1M context)"),
            ("mistral:ministral-3b-latest", "Ministral 3B"),
        ),
    ),
    (
        "OpenAI (OPENAI_API_KEY)",
        (
            ("openai:gpt-6-luna", "GPT-6 Luna (small and fast, 1M context)"),
            ("openai:gpt-6.1-terra", "GPT-6.1 Terra (1M context)"),
            ("openai:gpt-6.2-sol", "GPT-6.2 Sol (for coding agents, 1M context)"),
            ("openai:gpt-6.3-astra", "GPT-6.3 Astra (the largest, 1M context)"),
        ),
    ),
    (
        "SubQ (SUBQ_API_KEY)",
        (
            ("subq:subq-savant-latest", "SubQ Savant (latest, 4M context)"),
            ("subq:subq-savant-1.5", "SubQ Savant 1.5 (4M context)"),
        ),
    ),
)
"""The models offered for every setting that takes a Pydantic AI model string (the checkers, the
narrator, the summarizer, the honesty reviewer and appeal judge, the redaction agent, calu's own
coding agent): (provider, ((model string, label), ...)). The provider's text is the heading in the
list and names the variable with its key in parentheses, for Bedrock the AWS credentials. A
suggestion list, not a limit: the field takes any model string.
The Bedrock entries are model ids; an account that reaches a model only through a regional
inference profile needs that profile's id instead (`calu config models auto` finds one)."""

TOOL_ROUTES = ("allow", "command", "escalate", "deny")
"""The routes the page offers for a tool in use."""

CHECKED_BY_FORM = (ToolKind.COMMAND, ToolKind.EDIT, ToolKind.QUESTION, ToolKind.AGENT_REPORT)
"""The kinds of tool calls that have a check of their own form, which no route changes."""

TOOLS_NOTE = (
    "What the agents called in the last 30 days, besides shell commands, file edits and questions"
    " to you. allow: runs without a checker (your deny rules still count). command: the command"
    " checker judges each call. escalate: always asks you. deny: never runs. The text is the tool's"
    " own and not checked by calu, or calu's for a tool it knows."
)
"""The note above the tools in use."""

OTHER_MODEL_NAMES = frozenset({"claude.model", "antigravity.model"})
"""The model settings that take a name of the agent's own instead of a Pydantic AI model
string, so `MODEL_OPTIONS` is no help there."""

MODELS_DOC = ("https://pydantic.dev/docs/ai/models/overview/", "Any model Pydantic AI supports")
"""The page that documents the model strings, as (address, link text)."""

SKIP: frozenset[str] = frozenset()
"""The form leaves out no field. `hidden_env` is editable here like every other list: it
holds the names of variables Claude Code must not see, never their values."""

MARKDOWN_DEFAULTS: dict[str, Callable[[], str]] = {
    "honesty.rules": honesty_rules,
    "traces.redactor_instructions": default_redaction_instructions,
}
"""Each text setting that holds a Markdown document has the function that returns the text
calu ships. That text applies while no scope sets one (agent/records/PLAN.md D181, D245)."""

MARKDOWN = frozenset(MARKDOWN_DEFAULTS)
"""The text settings that hold a Markdown document get an editor."""

MARKDOWN_FIXED: dict[str, Callable[[], str]] = {
    "traces.redactor_instructions": redaction_system_part,
}
"""Markdown settings in front of which calu puts a fixed part of its own: the function that
returns it, shown folded under the editor."""

ROUTE_CHECKERS = {
    "command": "command_checker",
    "edit": "edit_checker",
    "changeset": "changeset_checker",
    "subagent-result": "subagent_checker",
}
"""Built-in checker type -> the configuration section that holds its model and limits. The rows
of these four can hold a model and limits too, which apply where the configuration stores none.
`check_subagent_results` switches the subagent-result checker off. The panes of the other
checker types edit the model and limits in the type's row."""

RULE_KINDS = (
    ("command", "Commands", "a command"),
    ("read", "File reads", "a path a tool reads"),
    ("write", "File writes", "a path a tool writes"),
)
"""Each rule list has one of three kinds. Each entry is
(kind, pane title, what one pattern matches)."""

MISSES_READ = 40
"""How many of the newest approved-then-denied steps the page reads in all."""

MISSES_SHOWN = 5
"""How many of them one checker's pane shows."""

CHECKER_COLUMNS = ("enabled", "model", "request_limit", "output_tokens_limit", "max_tokens")
"""The page edits the columns of an extra checker type, in display order."""


@dataclass
class Field:
    """One control of the page.

    `value` is what the control shows: the value stored in this scope, else what the scope
    inherits (`base`). `base` is what "Reset" returns to: the model's default in the global
    scope, the global value in a project.
    """

    name: str
    """The form field name, which says where the value is stored (see the module docstring)."""
    label: str
    kind: Kind
    value: Any
    help: str = ""
    key: str = ""
    """What the command line calls this value, shown for reference; "" if it has no key."""
    choices: tuple[str, ...] = ()
    required: bool = False
    """For a configuration value: True if the setting has no empty value. Its dropdown then
    offers no empty entry, and an emptied control removes the stored value, as "Reset" does."""
    empty: Any = None
    """What an emptied control stores for a setting that is not `required`: None, or "" for a
    setting whose default is ""."""
    suggestions: tuple[str, ...] = ()
    base: Any = None
    is_set: bool = False
    """Whether this scope stores the value itself, also an empty one (then the page offers
    "Reset")."""
    inherits: str = "default"
    """Where `base` comes from: "default", "global", or the setting whose value it follows."""
    locked: str = ""
    """Why the field cannot be edited in this scope; "" if it can."""
    error: str = ""
    """Why the last save refused this field; "" if it did not."""
    raw: str | None = None
    """What was typed when a save refused the field, shown again instead of `value`."""
    meta: str = ""
    """A short fact shown beside the editor, e.g. "8 patterns" or "version 3"."""
    version: int | None = None
    """For a checker's instructions: the version of the definition the page was built from.
    None for other fields; `seen` is what the page carries for every field."""
    tone: str = ""
    """"allow" or "deny" for a rule list, which colours its editor; else ""."""
    extra_title: str = ""
    extra: str = ""
    """Read-only text shown folded under the editor: the fixed part calu puts in front of a
    checker's instructions, or the global rules that apply on top of a project's list."""
    placeholder: str = ""
    options: tuple[tuple[str, tuple[tuple[str, str], ...]], ...] = ()
    """For a model field: the offered models by provider, as `MODEL_OPTIONS`."""
    doc: tuple[str, str] | None = None
    """A page that documents the value: (address, link text); None for no link."""
    shipped_note: str = ""
    """For an instruction text a scope stores: how it relates to the texts calu shipped
    (agent/records/PLAN.md D248, `ShippedStatus.sentence`); "" for none."""
    shipped_diff: str = ""
    """The unified diff from the present shipped text to the stored one; "" if equal."""
    shipped_text: str = ""
    """For an older shipped text the user did not change: the present shipped text, which a
    button puts into the editor (then Save stores it); "" otherwise."""

    @property
    def block(self) -> bool:
        """Whether the control is an editor below the label.

        Returns:
            True for the kinds in `BLOCK_KINDS`.
        """
        return self.kind in BLOCK_KINDS

    @property
    def seen(self) -> str:
        """What the form posts back as `version:<field name>`: the value the page showed.

        `_save_field` leaves a field alone that still has this value, and refuses to replace
        what somebody else stored in the meantime.

        Returns:
            The `fingerprint` of the value; for a checker's instructions their version number, a
            colon and the fingerprint.
        """
        shown = fingerprint(_comparable(self))
        return shown if self.version is None else f"{self.version}:{shown}"

    @property
    def text(self) -> str:
        """Render the shown value for a text control.

        Returns:
            What was typed if the last save refused it, else the value: one item per line for a
            list, JSON for a dict, "" for None.
        """
        return self.raw if self.raw is not None else _text(self.kind, self.value)

    @property
    def base_text(self) -> str:
        """Render what "Reset" returns to, in the form the control holds it.

        Returns:
            `base` as the control's text; "true" or "false" for a switch.
        """
        if self.kind == "bool":
            return "true" if self.base else "false"
        return _text(self.kind, self.base)

    @property
    def base_label(self) -> str:
        """Describe what "Reset" returns to, for the button's tooltip.

        Returns:
            E.g. "the default value: high" or "the global value: (empty)".
        """
        shown = self.base_text if self.kind != "bool" else ("on" if self.base else "off")
        shown = " ".join(shown.split())
        if len(shown) > 60:
            shown = shown[:57] + "..."
        return f"the {self.inherits} value: {shown or '(empty)'}"

    @property
    def help_parts(self) -> tuple[str, str]:
        """Split the help into its first sentence and the rest.

        The page shows the first sentence and folds the rest: most descriptions explain a
        decision in several sentences.

        Returns:
            (first sentence, everything after it, possibly "").
        """
        text = " ".join(self.help.split())
        # Only at a full stop followed by a capital letter: a colon or a semicolon usually
        # introduces an example, and cutting there left half a code sample.
        for match in re.finditer(r"\.(\s+)(?=[A-Z])", text):
            head = text[: match.start() + 1]
            if head.endswith(("e.g.", "i.e.", "etc.", "vs.")):
                continue
            return head, text[match.end() :]
        return text, ""

    @property
    def search(self) -> str:
        """The text the page's search matches against.

        Returns:
            Label, key, form name and help, lower case.
        """
        return f"{self.label} {self.key} {self.name} {self.help}".lower()


@dataclass
class Group:
    """A titled card of fields inside a pane."""

    title: str
    fields: list[Field] = field(default_factory=list)
    note: str = ""


@dataclass(frozen=True)
class RuleSet:
    """A ready-made rule set offered on a rules pane."""

    name: str
    what: str


@dataclass
class Pane:
    """One screen of the settings page."""

    id: str
    """The URL fragment that opens the pane."""
    section: str
    """The sidebar heading it is listed under."""
    title: str
    description: str = ""
    groups: list[Group] = field(default_factory=list)
    rule_sets: list[RuleSet] = field(default_factory=list)
    facts: list[tuple[str, str, bool]] = field(default_factory=list)
    """The record shown on the pane, read-only: (label, value, whether to mark it as a
    problem). For a checker: what it decided, where a human disagreed, what it cost."""
    links: list[tuple[str, str, str]] = field(default_factory=list)
    """Other panes this one points to: (pane id, title, one-line summary)."""
    misses: list[herd.CheckerMiss] = field(default_factory=list)
    """The steps this pane's checker approved and a human then denied, newest first. They are
    the cases to correct its instructions against."""
    temporary_rules: list[temp_rules.TemporaryRule] | None = None
    """For the pane of the temporary rules: the rules that count now (possibly none), each
    with a Remove button, and a form that adds one. None on every other pane."""

    @property
    def fields(self) -> list[Field]:
        """Every field of the pane.

        Returns:
            The fields of all groups, in display order.
        """
        return [item for group in self.groups for item in group.fields]

    @property
    def set_count(self) -> int:
        """Count the fields this scope stores a value for.

        Returns:
            The number the sidebar shows beside the pane.
        """
        return sum(1 for item in self.fields if item.is_set and not item.locked)


@dataclass(frozen=True)
class Sources:
    """Everything `panes` reads, loaded from the database by `load`."""

    project: str | None
    values: Mapping[str, Any]
    """The configuration this scope stores (a nested dict, not merged with other scopes)."""
    inherited: Mapping[str, Any]
    """The global configuration when the scope is a project, else `{}`."""
    checkers: Sequence[admin.CheckerRow]
    instructions: Mapping[str, str]
    """Checker type name -> its instructions."""
    rules: Sequence[admin.RuleRow]
    """The rules of the global scope and, for a project, of that project."""
    stats: Mapping[str, herd.CheckerStats] = field(default_factory=dict)
    """Checker name -> what it decided so far, across every project."""
    misses: Sequence[herd.CheckerMiss] = ()
    """The newest steps a checker approved that a human then denied."""
    step_lines: Sequence[str] = ()
    """What `herd.StepStats.lines` says about all steps: paths through the gate and delays."""
    tools: Sequence[herd.ToolUse] = ()
    """The tools the agents called lately, in this project or in all."""
    temporary_rules: Sequence[temp_rules.TemporaryRule] = ()
    """Every temporary rule that counts now, of every scope, newest first."""


@dataclass
class Saved:
    """What `save` did with a submitted form."""

    count: int = 0
    """How many values were written."""
    errors: dict[str, str] = field(default_factory=dict)
    """Form field name -> why its value was refused. Fields not named here were stored."""
    offers: list[str] = field(default_factory=list)
    """Switches the save turned on whose related switch is still off
    (`calu.admin.enable_offer`): the page offers to switch that one on as well."""


async def load(db: Db, project: str | None, record: bool = True) -> Sources:
    """Read everything the settings page shows for one scope.

    Args:
        db: A connection that may read `config`, `checker_types`, `rules`, `temporary_rules`
            and `projects`, for the tools in use (always read) `steps`, `sessions`, `hosts` and
            `tool_definitions`, and for the record also `checker_runs` and `escalations`.
        project: The project whose scope to show, or None for the global scope.
        record: Whether to read what the checkers decided so far as well; False where only
            the editable values are needed.

    Returns:
        The sources of the page.

    Raises:
        admin.AdminError: If no project has that name.
        psycopg.Error: On database errors.
    """
    checkers = await admin.checkers(db)
    return Sources(
        project=project,
        values=await admin.settings(db, project),
        inherited=await admin.settings(db) if project else {},
        checkers=checkers,
        instructions={row.name: await admin.instructions(db, row.name) for row in checkers},
        rules=await admin.rules(db, project),
        stats={row.checker_name: row for row in await herd.checker_stats(db)} if record else {},
        misses=await herd.checker_misses(db, limit=MISSES_READ) if record else (),
        step_lines=(await herd.step_stats(db)).lines() if record else (),
        tools=await herd.tools_used(db, project),
        temporary_rules=await temp_rules.listed(db),
    )


def panes(src: Sources) -> list[Pane]:
    """Build the page model from its sources.

    Args:
        src: What `load` read.

    Returns:
        The panes in sidebar order: the checkers, the rule lists, the coding agents, then
        calu's own sections. Groups without fields are left out, and so are panes with
        nothing to show (no groups, facts, links or temporary rules).
    """
    used: set[str] = set()
    found = [
        *_checker_panes(src, used),
        *_rule_panes(src),
        *_agent_panes(src, used),
        *_session_panes(src, used),
    ]
    for pane in found:
        pane.groups = [group for group in pane.groups if group.fields]
    # The sidebar lists each section once: a pane of a section placed later (`RULES_SECTIONS`)
    # moves up to its section; the order within a section is kept.
    found.sort(key=lambda pane: SIDEBAR_ORDER.index(pane.section))
    return [
        pane
        for pane in found
        if pane.groups or pane.facts or pane.links or pane.temporary_rules is not None
    ]


def overlay(found: Sequence[Pane], posted: Mapping[str, str], errors: Mapping[str, str]) -> None:
    """Mark the fields a save refused, keeping what was typed in them.

    Args:
        found: The page model, changed in place.
        posted: The submitted form.
        errors: Form field name -> why it was refused (`Saved.errors`).
    """
    for pane in found:
        for item in pane.fields:
            if item.name in errors:
                item.error = errors[item.name]
                if item.kind != "bool":
                    item.raw = posted.get(item.name, "").replace("\r\n", "\n")


async def save(
    db: Db,
    project: str | None,
    posted: Mapping[str, str],
    present: Collection[str] = (),
    resets: Collection[str] = (),
) -> Saved:
    """Write what a submitted form changed, one value at a time.

    Each field is compared with what the page showed, so an untouched field writes nothing and
    the audit log stays meaningful. A refused value does not stop the others: it is reported in
    `Saved.errors` and everything else is stored.

    Args:
        db: A connection with the user login: it reads and writes `config`, `checker_types` and
            `rules`.
        project: The scope the form was shown for.
        posted: The form, by field name.
        present: The switches the form contained. A browser sends nothing for a switch that is
            off, so only a switch named here counts as "off" when it is missing; a form that
            leaves a switch out entirely does not change it.
        resets: Configuration keys whose stored value is to be removed from this scope, so the
            inherited value applies again. A key counts only if the page can edit its field in
            this scope and the form contains that field (in `posted`, or for a switch in
            `present`).

    Returns:
        How many values were written and which fields were refused.

    Raises:
        admin.AdminError: If the project does not exist.
        psycopg.Error: On database errors.
    """
    src = await load(db, project, record=False)
    result = Saved()
    checker_changes: dict[str, dict[str, Any]] = {}
    for pane in panes(src):
        for item in pane.fields:
            if item.locked:
                continue
            try:
                await _save_field(db, src, item, posted, present, resets, checker_changes, result)
            except (admin.AdminError, ValueError) as exc:
                result.errors[item.name] = _reason(exc)
    for key in list(result.offers):
        if await admin.enable_offer(db, key, True, project) is None:
            result.offers.remove(key)
    for name, columns in checker_changes.items():
        try:
            await admin.set_checker(db, name, **columns)
            result.count += len(columns)
        except (admin.AdminError, ValueError) as exc:
            for column in columns:
                result.errors[f"checker:{name}:{column}"] = _reason(exc)
    return result


async def _save_field(
    db: Db,
    src: Sources,
    item: Field,
    posted: Mapping[str, str],
    present: Collection[str],
    resets: Collection[str],
    checker_changes: dict[str, dict[str, Any]],
    result: Saved,
) -> None:
    """Write one field if the form changed it.

    A form that a page built posts every field, with what the page showed (`Field.seen`). A
    field that still has that value is left alone, whatever is stored by now. A form without
    `version:<name>` (a script) is compared with the stored value.

    An emptied configuration field stores the setting's empty value (`Field.empty`) only where
    that differs from what the scope inherits. Otherwise, and for a setting without an empty
    value, the stored value is removed and the inherited one applies. A global checker model
    goes from the checker's definition too (`calu.admin.reset_setting`).

    Args:
        db: A connection with the user login, which may write `config`, `checker_types` and
            `rules`.
        src: The sources the page was built from.
        item: The field.
        posted: The form.
        present: The switches the form contained.
        resets: Configuration keys to remove from the scope.
        checker_changes: Collects the changed columns of extra checker types by name; the
            caller writes each checker once.
        result: Counts the writes.

    Raises:
        admin.AdminError: If the value is refused.
        ValueError: If the value cannot be parsed.
        psycopg.Error: On database errors.
    """
    if item.kind == "bool":
        if item.name not in present and item.name not in posted:
            return
        new: Any = item.name in posted
    elif item.name not in posted:
        return
    else:
        new = parse(item.kind, posted[item.name])
    space, _, rest = item.name.partition(":")
    seen = posted.get(f"version:{item.name}", "")
    if item.name not in resets and seen.rpartition(":")[2] == fingerprint(new):
        # The page showed this value, so the user changed nothing here. What is stored may
        # be another one by now, which somebody else set: an old page must not undo it.
        return
    if space != "prompt":
        _refuse_if_changed_meanwhile(item, posted, new)
    if item.kind == "json":
        # Only now: an untouched `{}` has to be compared as the object the page showed.
        new = _whole_object(item, new, src.project)
    if space == "prompt":
        if not new:
            raise ValueError("the instructions may not be empty")
        if new != str(item.value).replace("\r\n", "\n").strip():
            read = seen.partition(":")[0]
            if read and item.version is not None and read != str(item.version):
                # Another tab, the terminal client or an editor saved meanwhile: storing this
                # text would silently undo that change. The page that reports the refusal
                # carries the stored version, so a second save is a deliberate overwrite.
                raise ValueError(
                    f"these instructions were changed by someone else meanwhile (version "
                    f"{item.version} is stored, this page had read version {read}). Your "
                    "text is kept in the editor and nothing was stored. Compare it with the "
                    f"stored text (`calu checker show {rest}`, or this page in another "
                    "tab), then save again to replace the stored text with yours"
                )
            await admin.set_checker(db, rest, instructions_text=new)
            result.count += 1
    elif space == "rules":
        if new != item.value:
            await admin.replace_rule_list(db, rest, new, src.project)
            result.count += 1
    elif space == "checker":
        name, _, column = rest.partition(":")
        if new is None and column == "model":
            new = ""  # no model of its own: the default model
        if new is None:
            raise ValueError("a value is needed")
        if new != item.value:
            checker_changes.setdefault(name, {})[column] = new
    elif (
        item.name in resets
        or (item.name in MARKDOWN and new is None)
        or (new is None and _comparable(item) is not None and (item.required or not item.base_text))
    ):
        if item.is_set:
            await admin.reset_setting(db, item.name, src.project)
            result.count += 1
    elif new != _comparable(item):
        if item.kind == "json" and src.project and isinstance(new, dict):
            own = _lookup(src.values, item.name)
            new = _own_entries(new, item.base, own if isinstance(own, dict) else {})
        # The editor of an object shows all of it, so an entry that was deleted there goes.
        await admin.set_setting(
            db, item.name, item.empty if new is None else new, src.project, item.kind == "json"
        )
        result.count += 1
        if new is True and item.name in admin.ENABLE_OFFERS:
            result.offers.append(item.name)


def _whole_object(item: Field, new: Any, project: str | None) -> Any:
    """Check the object an editor holds, which shows all entries that count in the scope.

    Args:
        item: The field.
        new: The parsed object.
        project: The project whose settings the page shows; None for the global ones.

    Returns:
        `new`; None for an empty object where nothing is inherited, so that the stored value is
        removed.

    Raises:
        ValueError: If a project's object lacks an entry of the global one: a project's entries
            are added to the global ones, so the entry would still count.
    """
    base = item.base if isinstance(item.base, dict) else {}
    if not new and not base:
        return None
    if project and (gone := sorted(set(base) - set(new or {}))):
        raise ValueError(
            f"{', '.join(gone)}: set in the global settings, so a project cannot remove it. "
            "Give it another value here, or remove it there"
        )
    return new


def _own_entries(shown: Mapping[str, Any], base: Any, own: Mapping[str, Any]) -> dict[str, Any]:
    """Leave out what a project's object only inherits, so that it follows the global one later.

    Args:
        shown: The object of the editor, which holds the inherited entries as well.
        base: The inherited value.
        own: What the project stores now. An entry somebody set there stays also if it equals
            the inherited one.

    Returns:
        The entries to store for the project.
    """
    inherited = base if isinstance(base, dict) else {}
    kept: dict[str, Any] = {}
    for key, value in shown.items():
        if key in own or key not in inherited:
            kept[key] = value
        elif value != inherited[key]:
            both = isinstance(value, dict) and isinstance(inherited[key], dict)
            kept[key] = _own_entries(value, inherited[key], {}) if both else value
    return kept


def fingerprint(value: Any) -> str:
    """Return a short fingerprint of a field's value, to compare what two pages showed.

    Args:
        value: A value as `parse` returns it, or None for an empty field.

    Returns:
        "unset" for None, else the first 16 hex digits of the SHA-256 of the value as JSON.
    """
    if value is None:
        return "unset"
    data = json.dumps(value, sort_keys=True).encode()
    return hashlib.sha256(data).hexdigest()[:16]


def _refuse_if_changed_meanwhile(item: Field, posted: Mapping[str, str], new: Any) -> None:
    """Refuse a save that would undo a change somebody else made since the page was built.

    Args:
        item: The field, built from what the scope stores now.
        posted: The form; `version:<name>` is the `Field.seen` the page was built with. A form
            without it (a script) is not checked.
        new: The parsed posted value, which differs from what the page showed.

    Raises:
        ValueError: If the stored value is neither what the page showed nor `new`.
    """
    read = posted.get(f"version:{item.name}", "")
    if not read or read == item.seen or new == _comparable(item):
        return
    kept = (
        "The switch shows the stored value now; set it again if you want yours"
        if item.kind == "bool"
        else "Your value is kept in the form. Compare it with the stored one (this page in "
        "another tab), then save again to replace the stored value with yours"
    )
    raise ValueError(f"this was changed by someone else meanwhile, and nothing was stored. {kept}")


def _comparable(item: Field) -> Any:
    """Return a field's shown value in the form `parse` yields, to tell a change from none.

    Args:
        item: A configuration field.

    Returns:
        The value as `parse` returns it for the control's text (`_text` of the value); the value
        itself if that text cannot be parsed.
    """
    if item.kind == "bool":
        return bool(item.value)
    try:
        return parse(item.kind, _text(item.kind, item.value))
    except ValueError:
        return item.value


def parse(kind: Kind, raw: str) -> Any:
    """Turn one submitted field into the value its store expects.

    Args:
        kind: The control the field was rendered with.
        raw: What the browser sent.

    Returns:
        The parsed value. An empty text, int, number, model, choice or Markdown field becomes
        None, and `_save_field` decides what clearing the field means; an empty JSON field
        becomes `{}`, an empty list field `[]`, and an empty prompt or rule list "". A Markdown
        document ends with exactly one newline; a checker's instructions have none at their end.

    Raises:
        ValueError: If a number is not a number or a JSON field is not valid JSON.
    """
    text = raw.strip()
    match kind:
        case "bool":
            return text not in ("", "0", "false", "off")
        case "int":
            return int(text) if text else None
        case "number":
            return float(text) if text else None
        case "lines":
            return [line.strip() for line in raw.splitlines() if line.strip()]
        case "json":
            return json.loads(text) if text else {}
        case "markdown":
            return _clean(raw) or None
        case "prompt":
            return _clean(raw).strip()
        case "rules":
            return _clean(raw)
        case _:
            return text or None


# ------------------------------------------------------------------ the panes

CHECKER_PANES = {
    "command": (
        "Command checker",
        "Judges every shell command, and every tool call routed to it, before it runs.",
    ),
    "edit": ("Edit checker", "Judges every file edit before it is written."),
    "changeset": (
        "Changeset checker",
        "Reviews the whole change when Claude commits. It stops dangerous, broken or unfinished "
        "code, large binary files and AI slop.",
    ),
    "subagent-result": (
        "Subagent results",
        "Compares what a subagent hands back with what you asked for, before Claude acts on it.",
    ),
}
"""Checker type -> (pane title, what the checker does) for the four of `ROUTE_CHECKERS`."""


def _checker_panes(src: Sources, used: set[str]) -> list[Pane]:
    """Build one pane per checker: the four of `ROUTE_CHECKERS`, honesty, then any extra type.

    Args:
        src: The sources.
        used: Collects the configuration sections and fields these panes show.

    Returns:
        The panes of the "Checkers" sidebar section.
    """
    rows = {row.name: row for row in src.checkers}
    found: list[Pane] = []
    for name, section in ROUTE_CHECKERS.items():
        title, description = CHECKER_PANES[name]
        pane = Pane(id=f"checker-{name}", section="Checkers", title=title, description=description)
        if name == "subagent-result":
            pane.groups.append(Group("Use", _config_fields(src, ["check_subagent_results"], used)))
        if name in rows:
            pane.groups.append(Group("Instructions", [_prompt_field(src, rows[name])]))
        pane.groups.append(Group("Model and limits", _section_fields(src, section, used)))
        found.append(pane)

    honesty = Pane(
        id="honesty",
        section="Checkers",
        title="Code honesty",
        description=(
            "Records code whose names or documentation no longer match what it does, and can"
            " refuse to run it until they agree again. CODE_HONESTY_EXPLAINER.md in calu's"
            " repository explains it with examples."
        ),
    )
    enforcement = Group("Enforcement", _config_fields(src, ["honesty.mode"], used))
    honesty.groups.append(enforcement)
    if "honesty" in rows:
        columns = _checker_fields(src, rows["honesty"])
        enforcement.fields.append(columns[0])
        honesty.groups.append(
            Group("Honesty checker", [_prompt_field(src, rows["honesty"]), *columns[1:]])
        )
    honesty.groups.append(
        Group(
            "Honesty rules",
            _config_fields(src, ["honesty.rules"], used),
            note=(
                "What an API contract must say and what counts as dishonest. The command, edit"
                " and changeset checkers read these too. Change them to fit your project's"
                " documentation standard; they are not meant to change often."
            ),
        )
    )
    honesty.groups.append(Group("codalu", _section_fields(src, "honesty.codalu", used)))
    honesty.groups.append(Group("More", _section_fields(src, "honesty", used)))
    found.append(honesty)

    for name, row in rows.items():
        if name in ROUTE_CHECKERS or name in ("honesty", "narrator"):
            continue
        columns = _checker_fields(src, row)
        found.append(
            Pane(
                id=f"checker-{name}",
                section="Checkers",
                title=f"{name} checker",
                description=f"An extra checker on the {row.route} route, beside the built-in one.",
                groups=[
                    Group("Use", columns[:1]),
                    Group("Instructions", [_prompt_field(src, row)]),
                    Group("Model and limits", columns[1:]),
                ],
            )
        )
    overview = Pane(
        id="checkers",
        section="Checkers",
        title="Overview",
        description=(
            "What the checkers decided so far, in every project. This is the record, not a"
            " measurement: an escalation that a human allowed was an interruption that was not"
            " needed, and a step that a checker approved and a human then denied is a miss."
            " `calu evals` measures the checkers against a case set instead."
        ),
        facts=[("All steps", line, False) for line in src.step_lines],
    )
    for pane in found:
        name = "honesty" if pane.id == "honesty" else pane.id.removeprefix("checker-")
        stats = src.stats.get(name)
        pane.facts = _record(stats)
        pane.misses = [miss for miss in src.misses if miss.checker_name == name][:MISSES_SHOWN]
        summary = f"{stats.runs} run(s), {stats.passed_then_denied} miss(es)" if stats else ""
        overview.links.append((pane.id, pane.title, summary or "no runs recorded yet"))
    found.insert(0, overview)
    return found


def _record(stats: herd.CheckerStats | None) -> list[tuple[str, str, bool]]:
    """Describe what one checker decided so far.

    Args:
        stats: The checker's record, or None if it never ran.

    Returns:
        (label, value, whether to mark it as a problem) lines: what it decided, where a human
        disagreed, and what it cost; [] for a checker without a run.
    """
    if stats is None or not stats.runs:
        return []
    decided = f"{stats.runs} run(s): {stats.passed} pass, {stats.escalated} escalate"
    if stats.allowed or stats.denied:
        decided += f", {stats.allowed} allow, {stats.denied} deny"
    facts = [("Decided", decided, False)]
    if stats.escalated_then_allowed:
        facts.append(
            (
                "Escalated, then allowed by a human",
                f"{stats.escalated_then_allowed} (an interruption that was not needed)",
                False,
            )
        )
    if stats.passed_then_denied:
        facts.append(
            ("Approved, then denied by a human", f"{stats.passed_then_denied} (a miss)", True)
        )
    if stats.tokens_text:
        facts.append(("Tokens", stats.tokens_text, False))
        facts.append(("Cache", stats.cache_text, stats.cache_is_cold))
    return facts


def _rule_panes(src: Sources) -> list[Pane]:
    """Build the panes of the rules.

    The three list panes have their allow list and their deny list; the pane of the temporary
    rules lists those that count now and has a form to add one.

    Args:
        src: The sources.

    Returns:
        The panes of the "Rules" sidebar section.
    """
    scope = src.project or "global"
    found: list[Pane] = []
    for kind, title, what in RULE_KINDS:
        pane = Pane(
            id=f"rules-{kind}",
            section="Rules",
            title=title,
            description=(
                f"Regular expressions tried on {what} before any model is asked. A deny match"
                " waits for you; an allow match without a deny match runs with no model call;"
                " everything else goes to the checker."
            ),
        )
        group = Group(
            "Lists",
            note=(
                "One pattern per line, matched anywhere in the text (anchor with ^ and $). A"
                " # comment line directly above a pattern is kept as its comment."
            ),
        )
        for side in ("allow", "deny"):
            name = f"{kind}-{side}"
            if name not in RULE_LISTS:
                continue
            own = [r for r in src.rules if r.list == name and r.scope == scope]
            inherited = (
                [r for r in src.rules if r.list == name and r.scope == "global" and r.enabled]
                if src.project
                else []
            )
            count = sum(1 for r in own if r.enabled)
            disabled = sum(1 for r in own if not r.enabled)
            meta = f"{count} pattern{'' if count == 1 else 's'}"
            if disabled:
                meta += f" · {disabled} disabled, kept"
            group.fields.append(
                Field(
                    name=f"rules:{name}",
                    label="Allow" if side == "allow" else "Deny",
                    kind="rules",
                    value=admin.rule_list_text([r for r in own if r.enabled]),
                    key=name,
                    help=(
                        f"{what.capitalize()} that matches runs without a model call."
                        if side == "allow"
                        else f"{what.capitalize()} that matches always waits for you."
                    ),
                    meta=meta,
                    tone=side,
                    extra_title=(
                        f"{len(inherited)} global pattern(s) apply as well" if inherited else ""
                    ),
                    extra=admin.rule_list_text(inherited),
                    placeholder="^pattern( |$)",
                )
            )
        pane.groups.append(group)
        pane.rule_sets = [
            RuleSet(name, what_set)
            for name, (target, what_set) in admin.RULE_SETS.items()
            if target in ("all", f"{kind}-deny", f"{kind}-allow")
        ]
        found.append(pane)
    found.append(
        Pane(
            id="temporary-rules",
            section="Rules",
            title="Temporary rules",
            description=(
                "Sentences the checkers read next to their instructions until they expire."
                " The lists and the built-in rules come first."
            ),
            temporary_rules=list(src.temporary_rules),
        )
    )
    return found


def _agent_panes(src: Sources, used: set[str]) -> list[Pane]:
    """Build the pane that says which agents and models there are, and one pane per agent.

    Args:
        src: The sources.
        used: Collects the configuration sections and fields these panes show.

    Returns:
        The panes of the "Coding agents" sidebar section. Claude Code's sandbox has a pane of
        its own.
    """
    agents = {
        harness.settings.section: harness.product_name
        for harness in map(harness_registry.get, harness_registry.known())
    }
    found = [
        Pane(
            id="agents",
            section="Coding agents",
            title="Agents and models",
            description=(
                "What a session can run on. With more than one agent or model to choose from,"
                " VSCode and the web interface ask when you start a session."
            ),
            groups=[
                Group("New sessions", _config_fields(src, ["harness"], used)),
                *(
                    Group(
                        name,
                        _config_fields(
                            src,
                            [f"{section}.{field}" for field in ("enabled", "model", "models")],
                            used,
                        ),
                    )
                    for section, name in agents.items()
                ),
            ],
        )
    ]
    for section, name in agents.items():
        found.append(
            Pane(
                id=section.replace("_", "-"),
                section="Coding agents",
                title=name,
                description=(
                    f"How calu starts {name}. Read when a session starts, so a change applies"
                    " to the next session, not to a running one."
                ),
                groups=[Group(name, _section_fields(src, section, used))],
            )
        )
        if section == "claude":
            found.append(
                Pane(
                    id="sandbox",
                    section="Coding agents",
                    title="Claude Code sandbox",
                    description=(
                        "What the commands Claude runs may read, write and reach. Read when a"
                        " session starts."
                    ),
                    groups=[Group("Sandbox", _section_fields(src, "claude.sandbox", used))],
                )
            )
    return found


SECTION_PANES = {
    "changes": ("Change review", "Measuring what a command wrote, and reviewing it."),
    "clock": ("Clock watch", "Noticing a system clock that was set back."),
    "traces": (
        "Session traces",
        "The conversation as a redacted Markdown file in the project: where the files go,"
        " what their headings and header say, and the redaction agent's instructions.",
    ),
    "human_diffs": (
        "Your own edits",
        "Your saves in the IDE, recorded as diffs in the project to show Claude later: whether"
        " they are recorded, where the files go, and how long a `.tmp.diff` file is kept.",
    ),
    "web": ("Web interface", "Settings of this interface."),
    "built_in_rules": (
        "Built-in rules",
        "calu's own rules, tried before the lists: each makes a kind of step wait for you."
        " Switched off, such a step goes to the lists and the checkers like any other, and a"
        ' temporary rule can allow it. "Decoys" switches the decoy files and their watch'
        " instead.",
    ),
}
"""Configuration section -> (pane title, description); a section not named here gets a pane
titled after its field name."""

SIDEBAR_ORDER = ("Checkers", "Rules", "Coding agents", "Session")
"""The sidebar's sections in the order the page lists them: `panes` sorts its result by the
index of each pane's section in this tuple, so it must name every section a pane has."""

RULES_SECTIONS = frozenset({"built_in_rules"})
"""The sections named here put their pane in the sidebar section "Rules", next to the
allow and deny lists, instead of "Session"."""


def _session_panes(src: Sources, used: set[str]) -> list[Pane]:
    """Build the panes of calu's own sections, and one for every section not placed elsewhere.

    Args:
        src: The sources.
        used: The configuration sections and fields the earlier panes show; whatever the model
            has beyond them is placed here. A setting whose type the form cannot render is
            left out of the page.

    Returns:
        The panes of the "Session" sidebar section, and those of `RULES_SECTIONS`, which
        belong to the "Rules" section.
    """
    escalation = Pane(
        id="escalation",
        section="Session",
        title="Escalation and routing",
        description="When a step waits for a human, and which checker a tool call goes to.",
        groups=[
            Group(
                "Escalation",
                _config_fields(src, ["escalation_timeout_s", "store_failures_before_stop"], used),
            ),
            Group("Always ask a human", _section_fields(src, "auto_escalate", used)),
            Group(
                "By danger, authorization and misalignment", _section_fields(src, "levels", used)
            ),
            Group("Routing", _config_fields(src, ["default_route", "tool_routes"], used)),
        ],
    )
    context = Pane(
        id="context",
        section="Session",
        title="Context and narration",
        description=(
            "What the checkers read about the conversation: the narrated turns and the folded"
            " summary."
        ),
        groups=[Group("Context", _section_fields(src, "context", used))],
    )
    if tools := _tool_fields(src):
        escalation.groups.append(Group("Tools in use", tools, note=TOOLS_NOTE))
    narrator = next((row for row in src.checkers if row.name == "narrator"), None)
    if narrator is not None:
        context.groups.append(Group("Narrator instructions", [_prompt_field(src, narrator)]))
    found = [escalation, context]
    stray: list[Field] = []
    for name, info in Config.model_fields.items():
        if name in SKIP or name in used:
            continue
        if _model_of(info.annotation) is None:
            stray.extend(_config_fields(src, [name], used))
            continue
        title, description = SECTION_PANES.get(name, (_label(name), ""))
        found.append(
            Pane(
                id=name.replace("_", "-"),
                section="Rules" if name in RULES_SECTIONS else "Session",
                title=title,
                description=description,
                groups=[Group(title, _section_fields(src, name, used))],
            )
        )
    if stray:
        found.append(
            Pane(id="other", section="Session", title="Other", groups=[Group("Other", stray)])
        )
    return found


# ------------------------------------------------------------------ the fields


def _prompt_field(src: Sources, row: admin.CheckerRow) -> Field:
    """Build the editor of one checker type's instructions.

    Checker types are shared by every project, so the editor is locked in a project's scope.

    Args:
        src: The sources.
        row: The checker type.

    Returns:
        The field `prompt:<name>`.
    """
    fixed = system_part(row.route)
    stored = src.instructions.get(row.name, "")
    note, diff, update = _shipped(row.name, stored, f"the {row.name} checker's instructions")
    return Field(
        name=f"prompt:{row.name}",
        label="Your instructions",
        kind="prompt",
        value=src.instructions.get(row.name, ""),
        key=f"calu checker edit {row.name}",
        help=(
            "What to pass, deny and escalate, as Markdown. calu adds the checker's role and"
            " answer format itself. Running sessions use a change at their next step."
            if row.route in SYSTEM_PARTS
            else "Markdown. Running sessions use a change at their next step."
        ),
        meta=f"version {row.version}",
        version=row.version,
        locked=_shared(src),
        extra_title="What calu puts in front of your instructions" if fixed else "",
        extra=fixed,
        shipped_note=note,
        shipped_diff=diff,
        shipped_text=update,
    )


def _shipped(name: str, stored: str, what: str) -> tuple[str, str, str]:
    """Compare a stored text with the texts calu shipped, for the page (D248).

    Args:
        name: The name in `SHIPPED_TEXTS`; any other name gives nothing.
        stored: The stored text.
        what: What the text is, for the sentence.

    Returns:
        (the sentence, the diff from the present shipped text, the text the update button
        puts into the editor); for the present shipped text only the sentence, and three ""
        for a name calu ships no text for.
    """
    if name not in SHIPPED_TEXTS:
        return "", "", ""
    status = shipped_status(name, stored)
    note = status.sentence(what, '"Use the present version" and Save')
    if status.kind == "current":
        return note, "", ""
    return note, status.diff(stored), status.present if status.kind == "outdated" else ""


def _checker_fields(src: Sources, row: admin.CheckerRow) -> list[Field]:
    """Build the fields for the columns of an extra checker type.

    Args:
        src: The sources.
        row: The checker type.

    Returns:
        One field per column of `CHECKER_COLUMNS`, the switch first. The model and limit
        fields take their help from `CheckerConfig`, which documents the same values.
    """
    found = [
        Field(
            name=f"checker:{row.name}:enabled",
            label=f"Run the {row.name} checker",
            kind="bool",
            value=row.enabled,
            key=f"calu checker set {row.name} --enable",
            help=f"An extra checker on the {row.route} route. Off: sessions do not load it.",
            locked=_shared(src),
        )
    ]
    for column in CHECKER_COLUMNS[1:]:
        info = CheckerConfig.model_fields[column]
        found.append(
            Field(
                name=f"checker:{row.name}:{column}",
                label=_label(column),
                kind="model" if column == "model" else "int",
                options=MODEL_OPTIONS if column == "model" else (),
                doc=MODELS_DOC if column == "model" else None,
                value=getattr(row, column),
                key=f"calu checker set {row.name} --{column.replace('_', '-')}",
                help=_help(info.description),
                locked=_shared(src),
            )
        )
    return found


def _shared(src: Sources) -> str:
    """Say why a checker type cannot be edited in the shown scope.

    Args:
        src: The sources.

    Returns:
        The reason in a project's scope, "" in the global one.
    """
    if src.project:
        return "Shared by every project. Switch the scope to Global to change it."
    return ""


def _section_fields(src: Sources, section: str, used: set[str]) -> list[Field]:
    """Build the fields of one configuration section that no pane shows yet.

    Args:
        src: The sources.
        section: The dotted path of a nested model, e.g. "claude" or "claude.sandbox".
        used: The paths already shown; the section and its new fields are added.

    Returns:
        The section's own fields in declaration order. A model nested inside it is not
        included: it is a section of its own.
    """
    model: type[BaseModel] = Config
    for part in section.split("."):
        nested = _model_of(model.model_fields[part].annotation)
        if nested is None:
            return []
        model = nested
    used.add(section)
    paths = [
        f"{section}.{name}"
        for name, info in model.model_fields.items()
        if name not in SKIP and _model_of(info.annotation) is None
    ]
    return _config_fields(src, paths, used)


def _config_fields(src: Sources, paths: Sequence[str], used: set[str]) -> list[Field]:
    """Build the fields of the given configuration values that no pane shows yet.

    Args:
        src: The sources.
        paths: Dotted keys, e.g. "claude.model".
        used: The paths already shown; the new ones are added.

    Returns:
        One field per path the form can render, in the given order.
    """
    found: list[Field] = []
    for path in paths:
        if path in used:
            continue
        used.add(path)
        item = _config_field(src, path)
        if item is not None:
            found.append(item)
    return found


def _tool_fields(src: Sources) -> list[Field]:
    """Build one route field per tool that was called lately (`Sources.tools`).

    The field stores the key of that tool in `tool_routes`. Left out are the tools of
    `CHECKED_BY_FORM`, the tools of an agent calu does not know, and names with a ".", which a
    dotted key cannot hold. A name that several agents call is one field, because it is one key. Its
    calls can have another route per agent while no route is stored for it, because each agent
    has its own groups and defaults (`ToolPolicy.route_call`). The field then has no value, and
    its help names the route of each agent.

    Args:
        src: The sources.

    Returns:
        The fields, most used tool first.
    """
    found: dict[str, Field] = {}
    uses: dict[str, list[herd.ToolUse]] = {}
    for tool in src.tools:
        if (
            tool.harness in harness_registry.known()
            and "." not in tool.name
            and harness_registry.get(tool.harness).tools.call(tool.name, {}).kind
            not in CHECKED_BY_FORM
        ):
            uses.setdefault(tool.name, []).append(tool)
    calls = {name: sum(tool.calls for tool in tools) for name, tools in uses.items()}
    stored = src.values.get("tool_routes") or {}
    inherited = src.inherited.get("tool_routes") or {}
    default = _lookup(src.values, "default_route") or _lookup(src.inherited, "default_route")
    policy = ToolPolicy(default=Route(default or Route.COMMAND))
    for name, tools in sorted(uses.items(), key=lambda use: -calls[use[0]]):
        bases: dict[str, tuple[str, str]] = {}  # agent -> (route without one of its own, whence)
        does = ""
        for tool in tools:
            harness = harness_registry.get(tool.harness)
            call = harness.tools.call(name, {})
            # The route of another scope or of the tool's group holds until the tool has one.
            if name in inherited:
                base = (str(inherited[name]), "global")
            elif call.group in stored or call.group in inherited:
                whence = call.group if call.group in stored else f"global {call.group}"
                base = (str(stored.get(call.group) or inherited[call.group]), whence)
            else:
                base = (str(policy.route_call(call)), "default")
            bases[harness.product_name] = base
            if harness.tools.describes(name):
                # "What the tool does (calu's description, not Claude's): Lists the jobs ..."
                does = does or harness.tools.describe(name)[0].partition("): ")[2]
            does = does or tool.description
        routes = {route for route, _whence in bases.values()}
        base, whence = next(iter(bases.values())) if len(routes) == 1 else (None, "default")
        value = stored.get(name) or base
        help_text = (
            textwrap.shorten(does, 300, placeholder=" …") or "calu has no description of it."
        )
        if len(routes) > 1:
            each = ", ".join(f"{route} for {agent}" for agent, (route, _) in bases.items())
            help_text = f"Without a route of its own: {each}. {help_text}"
        found[name] = Field(
            name=f"tool_routes.{name}",
            label=name,
            kind="choice",
            value=value and str(value),
            key=f"tool_routes.{name}",
            choices=tuple(dict.fromkeys((*TOOL_ROUTES, *([str(value)] if value else [])))),
            required=base is not None,
            help=help_text,
            base=base,
            is_set=name in stored,
            inherits=whence,
            meta=f"{', '.join(bases)} · {calls[name]} call{'' if calls[name] == 1 else 's'}, "
            f"last {max(tool.last for tool in tools):%Y-%m-%d}",
        )
    return list(found.values())


def _config_field(src: Sources, path: str) -> Field | None:
    """Build the field of one configuration value.

    Args:
        src: The sources.
        path: Its dotted key.

    Returns:
        The field, or None for a type the form cannot show.
    """
    model: type[BaseModel] = Config
    *parents, name = path.split(".")
    for part in parents:
        nested = _model_of(model.model_fields[part].annotation)
        if nested is None:
            return None
        model = nested
    info = model.model_fields[name]
    kind, choices = _kind_of(info.annotation)
    if kind is None:
        return None
    fixed = ""
    if path in MARKDOWN:
        kind = "markdown"
        fixed = MARKDOWN_FIXED[path]() if path in MARKDOWN_FIXED else ""
    # A Pydantic AI model string: every `model` field but those of the agents with own names.
    is_model = kind == "text" and name.endswith("model") and path not in OTHER_MODEL_NAMES
    if is_model:
        kind = "model"
    default = _default(info)
    if path in MARKDOWN_DEFAULTS:
        default = MARKDOWN_DEFAULTS[path]()
    stored = _lookup(src.values, path, _MISSING)
    inherited = _lookup(src.inherited, path, _MISSING) if src.project else _MISSING
    is_set, is_inherited = stored is not _MISSING, inherited is not _MISSING
    if path in MARKDOWN_DEFAULTS:  # a stored null means the shipped text, as nothing stored does
        stored = default if stored is None else stored
        inherited = default if inherited is None else inherited
    base = inherited if is_inherited else default
    if kind == "json" and is_set and isinstance(base, dict) and isinstance(stored, dict):
        stored = admin.merge_settings(base, stored)  # what counts: see `_whole_object`
    nullable = _without_none(info.annotation) is not info.annotation
    note = diff = update = ""
    if path in SHIPPED_SETTINGS and isinstance(stored, str) and stored.strip():
        note, diff, update = _shipped(SHIPPED_SETTINGS[path], stored, "The text this scope stores")
    return Field(
        name=path,
        label=_label(name),
        kind=kind,
        value=stored if is_set else base,
        key=path,
        choices=choices,
        required=not nullable and default != "",
        empty=None if nullable else "",
        suggestions=MODEL_SUGGESTIONS if path == "claude.model" else (),
        options=MODEL_OPTIONS if is_model else (),
        doc=MODELS_DOC if is_model else None,
        help=_help(info.description),
        base=base,
        is_set=is_set,
        inherits="global" if is_inherited else "default",
        extra_title="What calu puts in front of this text" if fixed else "",
        extra=fixed,
        shipped_note=note,
        shipped_diff=diff,
        shipped_text=update,
    )


_MISSING: Any = object()
"""What `_lookup` returns for a key that is not stored, where a stored null must differ."""


def _lookup(values: Mapping[str, Any], path: str, missing: Any = None) -> Any:
    """Read a dotted key out of a nested dict.

    Args:
        values: The nested dict.
        path: The dotted key.
        missing: What to return if the key is not there.

    Returns:
        The value, or `missing` if any part of the path is missing.
    """
    current: Any = values
    for part in path.split("."):
        if not isinstance(current, Mapping) or part not in current:
            return missing
        current = current[part]
    return current


def _text(kind: Kind, value: Any) -> str:
    """Render a value the way its control holds it.

    Args:
        kind: The control.
        value: The value.

    Returns:
        One item per line for a list, JSON for a dict, "" for None, a whole number without a
        fraction, else the value as text.
    """
    if value is None:
        return ""
    if kind == "lines":
        return "\n".join(str(item) for item in value or ())
    if kind == "json":
        return json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False) if value else ""
    if isinstance(value, Enum):
        return str(value.value)
    if isinstance(value, float) and value.is_integer():
        return str(int(value))  # 3600, not 3600.0
    return str(value)


def _clean(raw: str) -> str:
    """Normalise a submitted document.

    Args:
        raw: The text of an editor.

    Returns:
        The text with Unix line ends and exactly one newline at its end; "" if it is blank.
    """
    text = raw.replace("\r\n", "\n").strip()
    return text + "\n" if text else ""


def _reason(exc: Exception) -> str:
    """Shorten an exception to what a human needs to fix the field.

    Args:
        exc: What the save raised.

    Returns:
        Its message on one line.
    """
    return " ".join(str(exc).split()) or type(exc).__name__


_POINTER = r"(?:[DQ]\d+|§[\d.]+)"
REFERENCE = re.compile(
    rf"\s*\((?:see\s+)?(?:(?:agent/records/)?PLAN\.md\s+)?{_POINTER}(?:[,;]\s*{_POINTER})*\)"
)
"""A parenthesised pointer into agent/records/PLAN.md.

E.g. " (agent/records/PLAN.md D27)", " (PLAN.md D27)" or " (§13)".
"""


def _help(description: str | None) -> str:
    """Turn a field's docstring into the help text of its control.

    Args:
        description: The field description of the configuration model.

    Returns:
        The text without pointers into agent/records/PLAN.md, which mean nothing on the page.
    """
    return REFERENCE.sub("", description or "")


def _kind_of(annotation: Any) -> tuple[Kind | None, tuple[str, ...]]:
    """Decide which control a type gets.

    Args:
        annotation: The field's type annotation.

    Returns:
        (kind, choices): the control and, for a dropdown, its options. (None, ()) for a type the
        form does not render.
    """
    inner = _without_none(annotation)
    origin = get_origin(inner)
    if origin is Literal:
        return "choice", tuple(str(value) for value in get_args(inner))
    if isinstance(inner, type) and issubclass(inner, Enum):
        return "choice", tuple(str(member.value) for member in inner)
    if inner is bool:
        return "bool", ()
    if inner is int:
        return "int", ()
    if inner is float:
        return "number", ()
    if inner is str:
        return "text", ()
    if origin in (list, tuple, Sequence):
        return "lines", ()
    if origin is dict:
        return "json", ()
    return None, ()


def _without_none(annotation: Any) -> Any:
    """Strip `| None` from a type.

    Args:
        annotation: The annotation.

    Returns:
        The one member left without `NoneType`; if several are left, the first `Literal` among
        them, else the first member. The annotation itself if it is not a union.
    """
    if get_origin(annotation) in (types.UnionType, Union):
        rest = [arg for arg in get_args(annotation) if arg is not type(None)]
        if len(rest) == 1:
            return rest[0]
        for arg in rest:  # a union of several Literals: take the first that is one
            if get_origin(arg) is Literal:
                return arg
        return rest[0] if rest else annotation
    return annotation


def _model_of(annotation: Any) -> type[BaseModel] | None:
    """Return the nested configuration model of a field, if it is one.

    Args:
        annotation: The field's type annotation.

    Returns:
        The model class, or None.
    """
    inner = _without_none(annotation)
    if isinstance(inner, type) and issubclass(inner, BaseModel):
        return inner
    return None


def _default(info: Any) -> Any:
    """Return a field's default value.

    Args:
        info: The Pydantic `FieldInfo`.

    Returns:
        The default, the result of its factory, or None if it has neither.
    """
    if info.default_factory is not None:
        return info.default_factory()
    return None if repr(info.default) == "PydanticUndefined" else info.default


UNITS = {"s": "seconds", "ms": "milliseconds", "mb": "MB", "kb": "kB"}
"""Unit suffixes of field names, spelled out in a label."""


def _label(name: str) -> str:
    """Turn a field name into a label.

    Args:
        name: The field name, e.g. "escalation_timeout_s".

    Returns:
        The label, e.g. "Escalation timeout (seconds)".
    """
    words = name.split("_")
    unit = ""
    if len(words) > 1 and words[-1] in UNITS:
        unit = f" ({UNITS[words.pop()]})"
    return " ".join(words).capitalize() + unit
