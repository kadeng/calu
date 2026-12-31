"""Changing what steers the checkers: projects, configuration, checker definitions and rules.

These are the operations behind `calu project`, `calu config`, `calu checker` and `calu rules`
(45923e43:agent/records/PLAN.md §8). They use the user login (`calu_admin`, D265), which no session
hands to Claude: the agent cannot change the rules it is judged by. (Before D265 the role of a
session could only read the configuration, D6, §5.)

Every change of the configuration, the checker definitions and the rules announces itself on
`config_changed`, so a running session reloads within a moment
(`calu.store.ConfigStore.reload_loop`), and the audit trigger records who changed what. A change
of a `projects` row is neither announced nor audited; a running session finds it when it
re-reads its settings. `set_chat_summary` announces its change, but nothing audits it.

Validation happens before the write: a configuration value must name a setting of `Config` and
fit it, a rule pattern must compile, and a rule list must be one of the six. A typo would
otherwise reach every session — an invalid rule list makes every checked step ask the human.
"""

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from importlib import resources
from typing import Any

from pydantic import BaseModel, ValidationError

from calu.checkers.rules import RULE_LISTS
from calu.config import (
    CHECKER_FIELDS,
    DEFAULT_ALLOWED_DOMAINS,
    DEFAULT_NETWORK_POLICY,
    SETTINGS_KEY,
    CheckerConfig,
    Config,
    changeset_limits,
    merge_settings,
)
from calu.db import Db
from calu.defaults.instructions import (
    SHIPPED_TEXTS,
    ShippedStatus,
    shipped_status,
    trigger_sections,
)
from calu.defaults.library import Template, appended, matching
from calu.setup import RuleRow as SetupRuleRow
from calu.setup import parse_rule_file, recommended_rules

NETWORK_POLICIES = ("none", "proxy", "full")
"""Values of `projects.network_policy` (45923e43:agent/records/PLAN.md §7)."""

ROUTES = ("command", "edit", "subagent", "narrator", "changeset")
"""Values of `checker_types.route`."""


class AdminError(Exception):
    """A change was refused; the message explains what is wrong with the request."""


@dataclass(frozen=True)
class ProjectRow:
    """One row of `projects`."""

    id: int
    name: str
    git_remote: str | None
    network_policy: str

    def line(self) -> str:
        """Return the project as one terminal line.

        Returns:
            Name, network policy and git remote.
        """
        remote = f"  {self.git_remote}" if self.git_remote else ""
        return f"{self.name}  network {self.network_policy}{remote}"


@dataclass(frozen=True)
class CheckerRow:
    """One row of `checker_types` without its instructions."""

    name: str
    route: str
    model: str
    request_limit: int
    output_tokens_limit: int
    max_tokens: int
    enabled: bool
    version: int

    def line(self) -> str:
        """Return the checker as one terminal line.

        Returns:
            Name, route, model, version, the limits (requests/output tokens/max tokens), and
            "(disabled)" for a disabled checker.
        """
        state = "" if self.enabled else "  (disabled)"
        return (
            f"{self.name}  route {self.route}  {self.model}  v{self.version}"
            f"  limits {self.request_limit}/{self.output_tokens_limit}/{self.max_tokens}{state}"
        )


@dataclass(frozen=True)
class RuleRow:
    """One row of `rules`."""

    id: int
    scope: str
    list: str
    pattern: str
    comment: str
    position: int
    enabled: bool

    def line(self) -> str:
        """Return the rule as one terminal line.

        Returns:
            Id, scope, list, pattern and comment.
        """
        state = "" if self.enabled else " (disabled)"
        comment = f"  # {self.comment}" if self.comment else ""
        return f"{self.id:>5}  {self.scope:<8} {self.list:<13} {self.pattern}{state}{comment}"


# ------------------------------------------------------------------------------------ projects


async def add_project(
    db: Db,
    name: str,
    git_remote: str | None = None,
    network_policy: str = DEFAULT_NETWORK_POLICY,
) -> ProjectRow:
    """Register a project, so that its own configuration and rules can be set.

    Nothing is written into the project directory: a project is a row that `calu run --project`
    refers to.

    With the "proxy" policy, the new project is given `DEFAULT_ALLOWED_DOMAINS` as its starter
    list in `claude.sandbox.allowed_domains` (agent/records/PLAN.md D45). That list is written
    into the project's settings, not applied silently at load time. So the setting shows in
    `calu config get --project`. `calu config add|remove claude.sandbox.allowed_domains` edits it.
    Without it, "proxy" would mean the same as "none": an empty allow list reaches nothing, and
    every package install in a new project would fail.

    Args:
        db: A connection that may change `projects` and `config`.
        name: Name of the project, unique in the database.
        git_remote: Its git remote, for the record.
        network_policy: One of `NETWORK_POLICIES`.

    Returns:
        The new row.

    Raises:
        AdminError: If the name is empty, the policy is unknown, or the name exists.
        psycopg.Error: On database errors.
    """
    if not name.strip():
        raise AdminError("a project needs a name")
    if network_policy not in NETWORK_POLICIES:
        raise AdminError(f"network policy must be one of {', '.join(NETWORK_POLICIES)}")
    row = await db.one(
        "INSERT INTO projects (name, git_remote, network_policy) VALUES (%s, %s, %s)"
        " ON CONFLICT (name) DO NOTHING RETURNING id, name, git_remote, network_policy",
        (name.strip(), git_remote, network_policy),
    )
    if row is None:
        raise AdminError(f"a project named {name!r} exists already")
    project = ProjectRow(*row)
    if project.network_policy == "proxy":
        await set_setting(
            db,
            "claude.sandbox.allowed_domains",
            list(DEFAULT_ALLOWED_DOMAINS),
            project=project.name,
        )
    return project


async def chat_summary(db: Db, session_id: str) -> str:
    """Read the chat summary of one session (agent/records/PLAN.md D40).

    Args:
        db: The connection.
        session_id: Id of the `sessions` row.

    Returns:
        The stored summary, or "" if that session has none yet (it is written when the first
        turns are folded).

    Raises:
        psycopg.Error: On database errors.
    """
    row = await db.one(
        "SELECT summary FROM chat_summaries WHERE session_id = %s::uuid", (session_id,)
    )
    return str(row[0]) if row and row[0] else ""


async def set_chat_summary(db: Db, session_id: str, summary: str) -> None:
    """Replace the chat summary of one session and tell its session process.

    See agent/records/PLAN.md D40.

    The summary is the conversation the checkers read for everything older than the unfolded
    turns, so correcting it changes what they are told. The session picks it up through the
    `config_changed` notification this function sends, and applies it at its next check. The
    number of covered turns is left as it is, so the next folding continues where the
    summarizer left off.

    Args:
        db: A connection with write access to `chat_summaries`.
        session_id: Id of the `sessions` row.
        summary: The new text.

    Raises:
        AdminError: If no session has that id, or the text is empty — a summary of nothing
            would silently hide the folded turns from the checkers, which is why the message
            says what to write instead (agent/records/PLAN.md D114).
        psycopg.Error: On database errors.
    """
    if not summary.strip():
        raise AdminError(
            "the chat summary may not be empty: it covers turns that are no longer in the "
            "recent window, so an empty text would hide them from the checkers instead of "
            "summarizing them. Replace it with what the checkers should know -- or with "
            '"No turns have been folded yet." if the answer is nothing'
        )
    row = await db.one(
        "INSERT INTO chat_summaries (session_id, summary, covered_turns)"
        " SELECT s.id, %s, 0 FROM sessions s WHERE s.id = %s::uuid"
        " ON CONFLICT (session_id) DO UPDATE SET summary = excluded.summary,"
        " updated_at = now() RETURNING session_id",
        (summary, session_id),
    )
    if row is None:
        raise AdminError(f"no session {session_id}")
    await db.execute(
        "SELECT pg_notify('config_changed', json_build_object('table', 'chat_summaries')::text)"
    )


async def set_network_policy(db: Db, name: str, network_policy: str) -> ProjectRow:
    """Change what a project's sandboxed commands may reach (agent/records/PLAN.md D39).

    A running session applies it at its **next start**, not at its next step: the policy becomes
    part of the sandbox that Claude Code was started with.

    Args:
        db: A connection with write access to `projects`.
        name: The project's name.
        network_policy: One of `NETWORK_POLICIES` — "none" (nothing reachable), "proxy" (only
            the configured `claude.sandbox.allowed_domains`) or "full" (everything except
            `denied_domains`).

    Returns:
        The project row as it is now.

    Raises:
        AdminError: If the policy is not one of `NETWORK_POLICIES`, or no project has that name.
        psycopg.Error: On database errors.
    """
    if network_policy not in NETWORK_POLICIES:
        raise AdminError(
            f"network policy must be one of {', '.join(NETWORK_POLICIES)}, not {network_policy!r}"
        )
    row = await db.one(
        "UPDATE projects SET network_policy = %s WHERE name = %s"
        " RETURNING id, name, git_remote, network_policy",
        (network_policy, name.strip()),
    )
    if row is None:
        raise AdminError(f"no project {name!r}")
    return ProjectRow(*row)


async def projects(db: Db) -> list[ProjectRow]:
    """List the registered projects by name.

    Args:
        db: A connection that may read `projects`.

    Returns:
        The projects, in name order.

    Raises:
        psycopg.Error: On database errors.
    """
    rows = await db.all("SELECT id, name, git_remote, network_policy FROM projects ORDER BY name")
    return [ProjectRow(*row) for row in rows]


async def project_id(db: Db, name: str | None) -> int | None:
    """Look up a project's row id.

    Args:
        db: A connection that may read `projects`.
        name: The project's name, or None for the global scope.

    Returns:
        The id, or None if `name` is None.

    Raises:
        AdminError: If no project has that name.
        psycopg.Error: On database errors.
    """
    if name is None:
        return None
    row = await db.one("SELECT id FROM projects WHERE name = %s", (name,))
    if row is None:
        raise AdminError(f"no project named {name!r}; add it with `calu project add`")
    return int(row[0])


# ------------------------------------------------------------------------------- configuration


async def settings(db: Db, project: str | None = None) -> dict[str, Any]:
    """Read the stored settings of one scope (not merged with the other scopes).

    Args:
        db: A connection that may read `config`.
        project: The project whose settings to read, or None for the global ones.

    Returns:
        The stored partial configuration; `{}` if the scope has no row.

    Raises:
        AdminError: If no project has that name.
        psycopg.Error: On database errors.
    """
    if project is not None:
        await project_id(db, project)  # fail early on a typo
    row = await db.one(
        "SELECT value FROM config WHERE scope = %s AND scope_id = %s AND key = %s",
        ("project" if project else "global", project or "", SETTINGS_KEY),
    )
    value = row[0] if row else {}
    return dict(value) if isinstance(value, dict) else {}


def parse_value(text: str) -> Any:
    """Turn a command-line value into the JSON value that is stored.

    Args:
        text: The value as typed, e.g. "opus", "3", "true", "null", '["a", "b"]'.

    Returns:
        The parsed JSON value, or the text itself if it is not valid JSON (so a plain string
        needs no quotes).
    """
    try:
        return json.loads(text)
    except ValueError:
        return text


def _nest(key: str, value: Any) -> dict[str, Any]:
    """Build the nested dict of a dotted key.

    Args:
        key: A dotted path, e.g. "claude.model".
        value: The value at that path.

    Returns:
        E.g. `{"claude": {"model": value}}`.

    Raises:
        AdminError: If the key is empty or has an empty part.
    """
    parts = key.split(".")
    if not key or any(not part for part in parts):
        raise AdminError(f"not a configuration key: {key!r}")
    nested: Any = value
    for part in reversed(parts):
        nested = {part: nested}
    return nested


def _drop(current: dict[str, Any], key: str) -> dict[str, Any]:
    """Return `current` without the value at a dotted key.

    Args:
        current: The stored settings.
        key: A dotted path.

    Returns:
        A copy without that key; unchanged if the key is not set.

    Raises:
        AdminError: If the key is empty or has an empty part.
    """
    parts = key.split(".")
    if not key or any(not part for part in parts):
        raise AdminError(f"not a configuration key: {key!r}")
    result = json.loads(json.dumps(current))
    node = result
    for part in parts[:-1]:
        child = node.get(part)
        if not isinstance(child, dict):
            return result
        node = child
    node.pop(parts[-1], None)
    return result


async def set_setting(
    db: Db, key: str, value: Any, project: str | None = None, replace: bool = False
) -> dict[str, Any]:
    """Set one configuration value of one scope.

    The new settings of the scope are validated against `Config` before they are written, so a
    value that no session could use is refused here. A value that is a JSON object is merged into
    the stored object key by key (`merge_settings`), so entries it does not name stay, unless
    `replace` is set.

    Args:
        db: A connection that may change `config`.
        key: A dotted path into the configuration, e.g. "claude.model" or "context.narrate".
        value: The value to store (see `parse_value`).
        project: The project whose settings to change, or None for the global ones.
        replace: Store an object as it is: entries it does not name are removed. For a form that
            shows the whole object.

    Returns:
        The stored settings of that scope after the change.

    Raises:
        AdminError: If the key is malformed, the key or a key inside an object value names
            nothing in `Config`, the project is unknown, the result does not fit `Config`, or
            an empty object is to be merged into one with entries, which would change nothing.
        psycopg.Error: On database errors.
    """
    current = await settings(db, project)
    if replace:
        current = _drop(current, key)
    merged = merge_settings(current, _nest(key, value))
    if value == {} and merged == current and not replace:
        raise AdminError(
            f"an empty object changes nothing: the entries of an object are added to the stored "
            f"ones. `calu config unset {key}` removes them all, `calu config unset {key}.NAME` one"
        )
    _validate(merged)
    _refuse_unknown(effective_value(merged, key), value, key)
    await _write_settings(db, merged, project)
    return merged


def _refuse_unknown(node: Any, value: Any, key: str) -> None:
    """Refuse an object value with a key that `Config` does not have, at any depth.

    `Config` ignores an unknown field, so `_validate` accepts a misspelled one.

    Args:
        node: What `Config` holds at `key` with `value` stored there. Only a group of
            settings has fixed keys; those of a mapping such as `tool_routes` are free.
        value: The value to store.
        key: The dotted path of the value, for the message.

    Raises:
        AdminError: If a key names nothing in its group of settings.
    """
    if not isinstance(node, BaseModel) or not isinstance(value, dict):
        return
    for name, inner in value.items():
        path = f"{key}.{name}"
        if name not in type(node).model_fields:
            raise AdminError(f"the configuration has no {path}")
        _refuse_unknown(getattr(node, name), inner, path)


ENABLE_OFFERS: dict[str, tuple[str, str]] = {
    "human_diffs.enabled": (
        "traces.enabled",
        "Session traces are off. Switch them on as well, so that the conversation with Claude"
        " is recorded in the project next to your own edits?",
    ),
}
"""Switch -> (a related switch, the question): when a client switches the first on while the
second is off in that scope, it offers to switch the second on too (agent/records/PLAN.md
D253). Nothing is switched without the user's yes."""


async def enable_offer(
    db: Db, key: str, value: Any, project: str | None = None
) -> dict[str, str] | None:
    """Name a related switch to offer after a switch was set (`ENABLE_OFFERS`).

    Call it after `set_setting`. Changes nothing.

    Args:
        db: A connection that may read `config`.
        key: The dotted key that was set.
        value: The value it was set to.
        project: The scope it was set in, or None for the global one.

    Returns:
        `{"key": <the related switch>, "text": <the question>}` if `value` is True, `key` has
        an offer, and the related switch is off in that scope (stored there, else inherited
        from the global scope, else the default); otherwise None.

    Raises:
        pydantic.ValidationError: If the stored settings do not fit `Config`.
        psycopg.Error: On database errors.
    """
    offer = ENABLE_OFFERS.get(key)
    if offer is None or value is not True:
        return None
    other, text = offer
    stored = await _effective_settings(db, project)
    try:
        if effective_value(stored, other) is True:
            return None
    except AdminError:
        return None
    return {"key": other, "text": text}


async def _effective_settings(db: Db, project: str | None) -> dict[str, Any]:
    """Read the stored settings that apply in one scope.

    Args:
        db: A connection that may read `config`.
        project: The project, or None for the global scope.

    Returns:
        The global settings, with the project's merged over them.

    Raises:
        AdminError: If no project has that name.
        psycopg.Error: On database errors.
    """
    stored = await settings(db, None)
    if project is not None:
        stored = merge_settings(stored, await settings(db, project))
    return stored


def effective_value(current: dict[str, Any], key: str) -> Any:
    """Return the value a session would use for `key` in a scope.

    This is not the same as what the scope *stores*: a key that was never set is absent from
    the stored settings but has a default in `Config`. A list is changed relative to what the
    session really uses, so adding one entry to `claude.sandbox.deny_read` must extend the
    default list instead of replacing it with a single entry.

    Args:
        current: Stored settings: one scope's as `settings` returns them, or several scopes'
            merged with `merge_settings`. No other scope is read here, so for the value that
            applies in a project pass the global ones with the project's merged over them.
        key: A dotted path into the configuration, e.g. "claude.sandbox.deny_read".

    Returns:
        The value from the stored settings where there is one, else the default of `Config`.
        For a key below a setting that holds a mapping (e.g. "tool_routes.X"): the mapping's
        entry, or None if it has none.

    Raises:
        AdminError: If the key names nothing in `Config`, or leads through a value that is
            neither a model nor a mapping (e.g. "claude.model.x").
        pydantic.ValidationError: If `current` does not fit `Config`.
    """
    node: Any = Config.model_validate(current)
    walked: list[str] = []
    for part in key.split("."):
        if not part:
            raise AdminError(f"{key!r} is not a configuration key")
        walked.append(part)
        if isinstance(node, BaseModel):
            if part not in type(node).model_fields:
                raise AdminError(f"the configuration has no {'.'.join(walked)}")
            node = getattr(node, part)
            continue
        if isinstance(node, dict):
            node = node.get(part)
            continue
        raise AdminError(f"{'.'.join(walked[:-1])} is not a group of settings")
    return node


def _list_at(current: dict[str, Any], key: str) -> list[Any]:
    """Return the list a scope effectively uses for `key`.

    Args:
        current: The stored settings that apply in the scope (`_effective_settings`).
        key: A dotted path into the configuration.

    Returns:
        A copy of the list, so the caller may change it.

    Raises:
        AdminError: If the key is unknown or does not hold a list.
        pydantic.ValidationError: If `current` does not fit `Config`.
    """
    found = effective_value(current, key)
    if not isinstance(found, list):
        kind = type(found).__name__
        raise AdminError(
            f"{key} is not a list but a {kind}; use `calu config set {key} <value>` for it"
        )
    return list(found)


async def add_to_setting(
    db: Db, key: str, value: Any, project: str | None = None
) -> tuple[dict[str, Any], bool]:
    """Add one entry to a list-valued setting, keeping the entries it already has.

    The entry is appended to the list the scope **effectively** uses: the list the scope
    stores, else (for a project) the global one, else the default list of `Config`. So adding
    one denied path does not throw the built-in or the global ones away. The scope then stores
    the whole list, and a project no longer follows later changes of the global one. Adding an
    entry that is already there changes nothing.

    Args:
        db: A connection that may change `config`.
        key: A dotted path to a list, e.g. "claude.sandbox.deny_read".
        value: The entry to add (see `parse_value`).
        project: The project whose settings to change, or None for the global ones.

    Returns:
        The stored settings of that scope after the change, and whether anything was added.

    Raises:
        AdminError: If the key is unknown or not a list, the project is unknown, or the result
            does not fit `Config`.
        pydantic.ValidationError: If the settings stored before do not fit `Config`.
        psycopg.Error: On database errors.
    """
    entries = _list_at(await _effective_settings(db, project), key)
    if value in entries:
        return await settings(db, project), False
    entries.append(value)
    return await set_setting(db, key, entries, project), True


async def remove_from_setting(
    db: Db, key: str, value: Any, project: str | None = None
) -> dict[str, Any]:
    """Remove one entry from a list-valued setting, keeping the rest.

    Removing an entry that is only in the default list, or for a project only in the global
    one, is allowed: the scope then stores that list without the entry, which is what "remove
    it" means to a user. The global list keeps it.

    Args:
        db: A connection that may change `config`.
        key: A dotted path to a list, e.g. "claude.sandbox.deny_read".
        value: The entry to remove (see `parse_value`).
        project: The project whose settings to change, or None for the global ones.

    Returns:
        The stored settings of that scope after the change.

    Raises:
        AdminError: If the key is unknown or not a list, the entry is not in the list, the
            project is unknown, or the result does not fit `Config`.
        pydantic.ValidationError: If the settings stored before do not fit `Config`.
        psycopg.Error: On database errors.
    """
    entries = _list_at(await _effective_settings(db, project), key)
    if value not in entries:
        raise AdminError(f"{value!r} is not in {key}; it holds {entries!r}")
    entries.remove(value)
    return await set_setting(db, key, entries, project)


async def unset_setting(db: Db, key: str, project: str | None = None) -> dict[str, Any]:
    """Remove one configuration value of one scope, so the inherited value applies again.

    That is the global value for a project's scope, and the default of `Config` where the global
    scope stores none. A key that is not set changes nothing.

    Args:
        db: A connection that may change `config`.
        key: A dotted path into the configuration.
        project: The project whose settings to change, or None for the global ones.

    Returns:
        The stored settings of that scope after the change.

    Raises:
        AdminError: If the key is malformed, nothing is stored there and `Config` has no such
            key, the project is unknown, or the remaining settings do not fit `Config`.
        psycopg.Error: On database errors.
    """
    current = await settings(db, project)
    remaining = _drop(current, key)
    if remaining == current:
        # Nothing was stored there. A misspelled key must not look like a removed value; one that
        # is stored can go, also when this calu knows it no more.
        effective_value({}, key)
    _validate(remaining)
    await _write_settings(db, remaining, project)
    return remaining


async def reset_setting(db: Db, key: str, project: str | None = None) -> list[str]:
    """Remove one configuration value, and what would apply in its place instead of the default.

    `unset_setting` removes the value. The model of a checker or of the narrator can be stored
    in the checker definition too, and `calu.config.build_config` uses it where the settings
    store none. In the global scope this function therefore also removes the definition's model
    when `key` names that model or a section that holds it. The definition's limits stay. In a
    project's scope the definitions stay.

    Args:
        db: A connection that may change `config` and `checker_types`.
        key: A dotted path into the configuration.
        project: The project whose settings to change, or None for the global ones.

    Returns:
        The names of the checker definitions whose model was removed.

    Raises:
        AdminError: As `unset_setting`.
        psycopg.Error: On database errors.
    """
    await unset_setting(db, key, project)
    if project is not None:
        return []
    cleared = []
    for row in await checkers(db):
        model_key = DEFINITION_MODEL_KEYS.get(row.name)
        if row.model and model_key and f"{model_key}.".startswith(f"{key}."):
            await set_checker(db, row.name, model="")
            cleared.append(row.name)
    return cleared


def _validate(values: dict[str, Any]) -> None:
    """Check that a partial configuration fits `Config`.

    Args:
        values: The settings to store.

    Raises:
        AdminError: If the values do not validate; the message names the field.
    """
    try:
        Config.model_validate(values)
    except ValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(str(p) for p in error['loc'])}: {error['msg']}" for error in exc.errors()
        )
        raise AdminError(f"the configuration would be invalid: {problems}") from exc


async def _write_settings(db: Db, values: dict[str, Any], project: str | None) -> None:
    """Store the settings of one scope, replacing what was there.

    Args:
        db: A connection that may change `config`.
        values: The settings of the scope.
        project: The project, or None for the global scope.

    Raises:
        psycopg.Error: On database errors.
    """
    await db.execute(
        "INSERT INTO config (scope, scope_id, key, value) VALUES (%s, %s, %s, %s)"
        " ON CONFLICT (scope, scope_id, key) DO UPDATE SET value = excluded.value",
        ("project" if project else "global", project or "", SETTINGS_KEY, json.dumps(values)),
    )


# --------------------------------------------------------------------------- checker definitions


async def checkers(db: Db) -> list[CheckerRow]:
    """List the checker definitions by name.

    Args:
        db: A connection that may read `checker_types`.

    Returns:
        The definitions without their instructions, in name order.

    Raises:
        psycopg.Error: On database errors.
    """
    rows = await db.all(
        "SELECT name, route, model, request_limit, output_tokens_limit, max_tokens, enabled,"
        " version FROM checker_types ORDER BY name"
    )
    return [CheckerRow(*row) for row in rows]


async def instructions(db: Db, name: str) -> str:
    """Read the instructions of one checker type.

    Args:
        db: A connection that may read `checker_types`.
        name: The checker type's name.

    Returns:
        Its Markdown instructions.

    Raises:
        AdminError: If no checker type has that name.
        psycopg.Error: On database errors.
    """
    row = await db.one("SELECT instructions FROM checker_types WHERE name = %s", (name,))
    if row is None:
        raise AdminError(f"no checker named {name!r}")
    return str(row[0])


async def set_checker(
    db: Db,
    name: str,
    instructions_text: str | None = None,
    model: str | None = None,
    enabled: bool | None = None,
    request_limit: int | None = None,
    output_tokens_limit: int | None = None,
    max_tokens: int | None = None,
    route: str | None = None,
) -> CheckerRow:
    """Change one checker definition, or create it with `route`.

    The database raises the definition's version on every change, so a `checker_runs` row
    records which version decided. A running session applies the new instructions at its next
    check. A call that gives nothing to change for an existing checker writes nothing and
    returns the definition as it is.

    Args:
        db: A connection that may change `checker_types`.
        name: The checker type's name ("command", "edit", "subagent-result", "narrator", ...).
        instructions_text: New Markdown instructions, or None to keep them.
        model: New Pydantic AI model string, or None to keep it.
        enabled: Whether the checker is used, or None to keep it.
        request_limit: New limit, or None to keep it. A new checker without one gets the
            default of its route: `changeset_limits` for "changeset", else `CheckerConfig`'s.
        output_tokens_limit: New limit, as `request_limit`.
        max_tokens: New limit, as `request_limit`.
        route: Route of a checker that does not exist yet (`ROUTES`); for an existing checker
            it changes the route.

    Returns:
        The definition after the change.

    Raises:
        AdminError: If the checker does not exist and no route or no instructions were given,
            if the route is unknown, or if the instructions are empty.
        psycopg.Error: On database errors.
    """
    if route is not None and route not in ROUTES:
        raise AdminError(f"route must be one of {', '.join(ROUTES)}")
    if instructions_text is not None and not instructions_text.strip():
        raise AdminError("the instructions must not be empty")
    exists = await db.one("SELECT 1 FROM checker_types WHERE name = %s", (name,))
    if exists is None:
        if route is None or instructions_text is None:
            raise AdminError(
                f"checker {name!r} does not exist; create it with a route and instructions"
            )
        limits = changeset_limits() if route == "changeset" else CheckerConfig()
        await db.execute(
            "INSERT INTO checker_types (name, route, instructions, model, request_limit,"
            " output_tokens_limit, max_tokens) VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (
                name,
                route,
                instructions_text,
                model or "",
                limits.request_limit,
                limits.output_tokens_limit,
                limits.max_tokens,
            ),
        )
        instructions_text, model, route = None, None, None
    changes = {
        "instructions": instructions_text,
        "model": model,
        "enabled": enabled,
        "request_limit": request_limit,
        "output_tokens_limit": output_tokens_limit,
        "max_tokens": max_tokens,
        "route": route,
    }
    given = {column: value for column, value in changes.items() if value is not None}
    if given:
        # The column names come from the dict above, never from user input.
        assignments = ", ".join(f"{column} = %s" for column in given)
        await db.execute(
            f"UPDATE checker_types SET {assignments} WHERE name = %s",
            (*given.values(), name),
        )
    found = [row for row in await checkers(db) if row.name == name]
    if not found:
        raise AdminError(f"no checker named {name!r}")
    return found[0]


# ------------------------------------------------------------------------------------- rules


async def rules(db: Db, project: str | None = None, rule_list: str | None = None) -> list[RuleRow]:
    """List the rules of the global scope and of one project.

    Args:
        db: A connection that may read `rules`.
        project: Also show the rules of this project, or None for the global ones only.
        rule_list: Only this list (one of `RULE_LISTS`), or None for all.

    Returns:
        The rules, global first, then the project's. Within each scope they are ordered by
        list, then by position and id.

    Raises:
        AdminError: If the project or the list name is unknown.
        psycopg.Error: On database errors.
    """
    if rule_list is not None and rule_list not in RULE_LISTS:
        raise AdminError(f"rule list must be one of {', '.join(RULE_LISTS)}")
    pid = await project_id(db, project)
    rows = await db.all(
        "SELECT r.id, coalesce(p.name, 'global'), r.list, r.pattern, r.comment, r.position,"
        " r.enabled FROM rules r LEFT JOIN projects p ON p.id = r.project_id"
        " WHERE (r.project_id IS NULL OR r.project_id = %s)"
        "   AND (%s::text IS NULL OR r.list = %s)"
        " ORDER BY (r.project_id IS NOT NULL), r.list, r.position, r.id",
        (pid, rule_list, rule_list),
    )
    return [RuleRow(*row) for row in rows]


RULE_FILE_HEADER = """\
# Rules of the list {list} ({scope} scope), one regular expression per line.
#
# A comment block directly above a pattern (no blank line between them) becomes that pattern's
# comment; this header is dropped, because a blank line follows it. Patterns are matched with
# `re.search`, so anchor them with ^ and $. The order of the lines is the order of the rules.
# Saving an empty file removes every enabled rule of this list in this scope. Disabled rules
# are not shown here and stay.
"""
"""Header of the file that `calu rules edit` opens; `parse_rule_file` drops it."""


LINE_BREAKS = "\n\r\v\f\x1c\x1d\x1e\x85\u2028\u2029"
"""The characters at which `str.splitlines`, and so `parse_rule_file`, ends a line."""


def _pattern_parts(pattern: str) -> list[str]:
    """Split a regular expression into its characters, each with the backslash that escapes it.

    Args:
        pattern: The regular expression.

    Returns:
        The parts in order; joined they are the pattern.
    """
    return re.findall(r"\\.|.", pattern, re.DOTALL)


def _has_line_break(pattern: str) -> bool:
    r"""Say whether a pattern has a line break that an escape may not replace.

    Verbose mode, which a pattern can also switch on for one group only, ignores an unescaped
    `\n`, `\r`, `\v` or `\f`, and `\n` ends a comment there. An escape such as `\x0a` would
    match a line break instead. The other `LINE_BREAKS` mean the same in every mode.

    Args:
        pattern: The regular expression.

    Returns:
        True if it has one of these four characters without a backslash before it.
    """
    return any(part in "\n\r\v\f" for part in _pattern_parts(pattern))


def _refuse_line_breaks(rows: Sequence[RuleRow]) -> None:
    """Refuse to edit a list with a rule that `_pattern_line` cannot write as one line.

    `add_rule` refuses such a pattern, but earlier versions stored it.

    Args:
        rows: The enabled rules of the list in the edited scope.

    Raises:
        AdminError: If the pattern of a rule has an unescaped line break (`_has_line_break`).
    """
    for row in rows:
        if _has_line_break(row.pattern):
            raise AdminError(
                f"{row.list} cannot be edited as text, because the pattern of rule {row.id} has"
                " a line break. `calu rules list` shows it: add it again as one line with"
                f" `calu rules add`, then remove this one with `calu rules remove {row.id}`"
            )


def _pattern_line(pattern: str) -> str:
    r"""Write a rule's pattern as a line that `parse_rule_file` reads back with its meaning.

    The parser strips a line, takes one that starts with "#" for a comment, and ends a rule at
    a line break. So white space at either end and every line break are written as an escape
    such as `\x20`, and a leading "#" as `\#`. A space or tab that a pattern in verbose
    mode (`(?x)`) ignores at its end stays as it is.

    Args:
        pattern: The stored pattern. If it has an unescaped line break, the line may match
            something else, and it is for display only (`_refuse_line_breaks`).

    Returns:
        The line without its end; the pattern itself if nothing in it needs an escape.
    """
    parts = _pattern_parts(pattern)
    try:
        verbose = bool(re.compile(pattern).flags & re.VERBOSE)
    except re.error:
        verbose = False  # not usable as a rule, but its list can still be edited
    for index, part in enumerate(parts):
        char = part[-1]
        outer = index in (0, len(parts) - 1) and char.isspace()
        if char in LINE_BREAKS or (outer and not (verbose and part in " \t")):
            parts[index] = f"\\x{ord(char):02x}" if ord(char) < 256 else f"\\u{ord(char):04x}"
    line = "".join(parts)
    return f"\\{line}" if line.startswith("#") else line


def _comment_line(comment: str) -> str:
    """Write a rule's comment as one line above its pattern.

    Args:
        comment: The stored comment.

    Returns:
        "# " and the comment, its lines joined with spaces; "" for an empty comment.
    """
    text = " ".join(comment.splitlines())
    return f"# {text}" if text else ""


def render_rule_list(rows: Sequence[RuleRow], rule_list: str, scope: str) -> str:
    """Render the rules of one list as the text that an editor opens.

    Args:
        rows: The rules of that list, in order.
        rule_list: The list's name, for the header.
        scope: "global" or the project's name, for the header.

    Returns:
        The header, then one block per rule: its comment line, then the pattern
        (`_pattern_line`).

    Raises:
        AdminError: If a pattern has an unescaped line break, so that the text could not be
            stored again (`replace_rule_list`).
    """
    _refuse_line_breaks(rows)
    blocks = [RULE_FILE_HEADER.format(list=rule_list, scope=scope)]
    for row in rows:
        comment = _comment_line(row.comment)
        blocks.append((f"{comment}\n" if comment else "") + _pattern_line(row.pattern) + "\n")
    return "\n".join(blocks)


def rule_list_text(rows: Sequence[RuleRow]) -> str:
    """Render the rules of one list as the text the web interface edits.

    See agent/records/PLAN.md D137.

    The format of `calu rules edit` (`render_rule_list`) without its explanatory header, which
    the page states once above all lists: one pattern per line, and a rule's comment as a
    `# ...` line directly above it. A blank line goes before each comment except one at the
    top of the text, so that the lists stay readable; `calu.setup.parse_rule_file` reads it
    back to rules that match the same (`_pattern_line` escapes what the format cannot hold).
    The exception is a pattern with an unescaped line break: it is shown with an escape in
    that place, and `replace_rule_list` refuses to store a changed text of its list.

    Args:
        rows: The enabled rules of one list in one scope, in order.

    Returns:
        The text, ending with a newline, or "" for an empty list.
    """
    lines: list[str] = []
    for row in rows:
        comment = _comment_line(row.comment)
        if comment:
            if lines:
                lines.append("")
            lines.append(comment)
        lines.append(_pattern_line(row.pattern))
    return "\n".join(lines) + "\n" if lines else ""


async def replace_rule_list(
    db: Db, rule_list: str, text: str, project: str | None = None
) -> tuple[int, int]:
    """Replace the enabled rules of one list in one scope with the rules of `text`.

    Every pattern is compiled before anything is deleted, so a typo leaves the list as it was.
    Disabled rules of that list are not touched and are not part of `text`. The list is not
    replaced while an enabled rule of it has an unescaped line break, because `text` cannot
    hold that rule with its meaning.

    Args:
        db: A connection that may change `rules`.
        rule_list: One of `RULE_LISTS`.
        text: The list in the line format of `calu.setup.parse_rule_file`.
        project: The project the rules belong to, or None for every project.

    Returns:
        (number of rules removed, number of rules stored).

    Raises:
        AdminError: If the list name is unknown, a pattern does not compile, the project is
            unknown, or a stored rule has an unescaped line break.
        psycopg.Error: On database errors.
    """
    if rule_list not in RULE_LISTS:
        raise AdminError(f"rule list must be one of {', '.join(RULE_LISTS)}")
    parsed = parse_rule_file(rule_list, text)
    for rule in parsed:
        try:
            re.compile(rule.pattern)
        except re.error as exc:
            raise AdminError(f"not a valid regular expression `{rule.pattern}`: {exc}") from exc
    pid = await project_id(db, project)
    scope = project or "global"
    stored = await rules(db, project, rule_list)
    _refuse_line_breaks([row for row in stored if row.scope == scope and row.enabled])
    async with db.exclusive() as conn:
        async with conn.transaction():
            cur = await conn.execute(
                b"DELETE FROM rules WHERE list = %s AND enabled"
                b" AND project_id IS NOT DISTINCT FROM %s",
                (rule_list, pid),
            )
            removed = cur.rowcount
            for rule in parsed:
                await conn.execute(
                    b"INSERT INTO rules (project_id, list, pattern, comment, position)"
                    b" VALUES (%s, %s, %s, %s, %s)",
                    (pid, rule_list, rule.pattern, rule.comment, rule.position),
                )
    return removed, len(parsed)


RULE_SETS: dict[str, tuple[str, str]] = {
    "recommended": (
        "all",
        "reads of project files run without a model call; sudo, force pushes, remote "
        "deletions, reads of credentials and writes to .git, .claude and CLAUDE.md ask. No "
        "command is allowed by it",
    ),
    "publishing": (
        "command-deny",
        "any git push, cluster and infrastructure changes, cloud deploys, package and image"
        " uploads, GitHub releases and merges",
    ),
}
"""Ready-made rule sets: name -> (list, what it covers).

The default rule lists are empty, and none of these sets is loaded unless a user adds it. A
list of "all" means that the set spans several lists. The set `recommended` is the five files
`calu/defaults/rules/<list>.txt`, one for every list but `command-allow`
(`calu.setup.RECOMMENDED_LISTS`, D198); they were default lists before D179. Every other set is
the file `calu/defaults/rules/sets/<name>.txt` for one list. A user adds a set with one
command. After that, its rules are ordinary rules that can be removed one by one (D143, D179).
"""


def rule_set(name: str) -> tuple[str, list[str], list[str]]:
    """Read a shipped rule set that belongs to one list.

    Args:
        name: One of `RULE_SETS`, but not `recommended`, which spans several lists.

    Returns:
        (the list it belongs to, its patterns in file order, the comment of each pattern).

    Raises:
        AdminError: If there is no set of that name, or it spans several lists (use
            `rule_set_rows` for it).
    """
    if name not in RULE_SETS:
        raise AdminError(f"no rule set {name!r}; the sets are: {', '.join(RULE_SETS)}")
    rule_list = RULE_SETS[name][0]
    if rule_list == "all":
        raise AdminError(f"rule set {name!r} spans every list; use rule_set_rows")
    text = (
        resources.files("calu.defaults")
        .joinpath("rules", "sets", f"{name}.txt")
        .read_text(encoding="utf-8")
    )
    rows = parse_rule_file(rule_list, text)
    return rule_list, [row.pattern for row in rows], [row.comment for row in rows]


def rule_set_rows(name: str) -> list[SetupRuleRow]:
    """Read a shipped rule set, whatever lists it spans (D179).

    Args:
        name: One of `RULE_SETS`.

    Returns:
        Its rules, list by list, in file order.

    Raises:
        AdminError: If there is no set of that name.
    """
    if name not in RULE_SETS:
        raise AdminError(f"no rule set {name!r}; the sets are: {', '.join(RULE_SETS)}")
    if RULE_SETS[name][0] == "all":
        return recommended_rules()
    rule_list, patterns, comments = rule_set(name)
    return [
        SetupRuleRow(rule_list, pattern, comment, index)
        for index, (pattern, comment) in enumerate(zip(patterns, comments, strict=True))
    ]


async def add_rule_set(
    db: Db, name: str, project: str | None = None
) -> tuple[list[RuleRow], list[str]]:
    """Append a shipped rule set to its list, skipping the patterns the list already has.

    Running it twice adds nothing the second time, and a pattern someone already added by hand
    is not duplicated. A pattern that was **disabled** counts as present: re-adding it would
    undo a person's decision to switch it off.

    Args:
        db: A connection that may change `rules`.
        name: One of `RULE_SETS`.
        project: The project whose list gets the rules, or None for the global list.

    Returns:
        (the rules added, the patterns skipped because the list already had them).

    Raises:
        AdminError: If the set or the project is unknown, or a rule is refused or not stored
            (see `add_rule`).
        psycopg.Error: On database errors.
    """
    rows = rule_set_rows(name)
    pid = await project_id(db, project)
    present = {
        (row[0], row[1])
        for row in await db.all(
            "SELECT list, pattern FROM rules WHERE project_id IS NOT DISTINCT FROM %s", (pid,)
        )
    }
    added: list[RuleRow] = []
    skipped: list[str] = []
    for row in rows:
        if (row.list, row.pattern) in present:
            skipped.append(row.pattern)
            continue
        added.append(await add_rule(db, row.list, row.pattern, row.comment, project))
    return added, skipped


async def add_rule(
    db: Db,
    rule_list: str,
    pattern: str,
    comment: str = "",
    project: str | None = None,
    position: int | None = None,
) -> RuleRow:
    """Add one rule to an allow or deny list.

    The pattern is compiled before it is stored: an invalid pattern would otherwise make every
    checked step ask the human until someone fixes it. An unescaped line break is refused,
    because a list is edited with one pattern per line, and in verbose mode the break has a
    meaning that no escape has (`_has_line_break`).

    Args:
        db: A connection that may change `rules`.
        rule_list: One of `RULE_LISTS`.
        pattern: A Python regular expression, matched with `re.search`.
        comment: Why the rule exists.
        project: The project the rule belongs to, or None for every project.
        position: Position in its list; None appends it.

    Returns:
        The new rule.

    Raises:
        AdminError: If the list name is unknown, the pattern is empty, does not compile or
            has an unescaped line break, the project is unknown, or the database returns no
            row for the new rule.
        psycopg.Error: On database errors.
    """
    if rule_list not in RULE_LISTS:
        raise AdminError(f"rule list must be one of {', '.join(RULE_LISTS)}")
    if not pattern.strip():
        raise AdminError("a rule needs a pattern")
    try:
        re.compile(pattern)
    except re.error as exc:
        raise AdminError(f"not a valid regular expression: {exc}") from exc
    if _has_line_break(pattern):
        raise AdminError("a rule's pattern has to be one line; write a line break as \\n")
    pid = await project_id(db, project)
    if position is None:
        row = await db.one(
            "SELECT coalesce(max(position) + 1, 0) FROM rules"
            " WHERE list = %s AND project_id IS NOT DISTINCT FROM %s",
            (rule_list, pid),
        )
        position = int(row[0]) if row else 0
    new = await db.one(
        "INSERT INTO rules (project_id, list, pattern, comment, position)"
        " VALUES (%s, %s, %s, %s, %s)"
        " RETURNING id, %s, list, pattern, comment, position, enabled",
        (pid, rule_list, pattern, comment, position, project or "global"),
    )
    if new is None:
        raise AdminError("the rule was not stored")
    return RuleRow(*new)


async def set_rule(db: Db, rule_id: int, enabled: bool) -> bool:
    """Switch one rule on or off.

    Args:
        db: A connection that may change `rules`.
        rule_id: Id of the rule.
        enabled: Whether the rule applies.

    Returns:
        True if the rule exists.

    Raises:
        psycopg.Error: On database errors.
    """
    row = await db.one(
        "UPDATE rules SET enabled = %s WHERE id = %s RETURNING id", (enabled, rule_id)
    )
    return row is not None


async def remove_rule(db: Db, rule_id: int) -> bool:
    """Delete one rule.

    Args:
        db: A connection that may change `rules`.
        rule_id: Id of the rule.

    Returns:
        True if the rule existed.

    Raises:
        psycopg.Error: On database errors.
    """
    row = await db.one("DELETE FROM rules WHERE id = %s RETURNING id", (rule_id,))
    return row is not None


MODEL_KEYS = (
    "command_checker.model",
    "edit_checker.model",
    "changeset_checker.model",
    "subagent_checker.model",
    "context.narrator_model",
    "context.summarizer_model",
    "traces.redactor_model",
)
"""The configuration keys that name the model of a checker, the narrator, the summarizer or the
redaction agent. Not among them are the honesty models, `honesty.reviewer_model`
and `honesty.appeal_model`."""

DEFINITION_MODEL_KEYS = {
    **{name: f"{section}.model" for name, section in CHECKER_FIELDS.items()},
    "narrator": "context.narrator_model",
}
"""Checker type -> the configuration key its definition's model applies to where the settings
store none (`calu.config.build_config`)."""

EFFORT_KEYS = (
    "command_checker.effort",
    "edit_checker.effort",
    "changeset_checker.effort",
    "subagent_checker.effort",
)
"""The checkers' effort keys; the narrator and the summarizer take no effort."""


async def set_all_models(
    db: Db, model: str, effort: str | None = None, project: str | None = None
) -> list[str]:
    """Point the roles of `MODEL_KEYS` at one model, in one scope (agent/records/PLAN.md D129).

    `honesty.reviewer_model` and `honesty.appeal_model` are left as they are.

    Two places hold models, and a model set in only one of them is not what runs: the
    configuration's role keys (`MODEL_KEYS`, which win over a definition, D51) and the checker
    **definition** rows, which are the only source for an extra checker on a route such as
    `honesty` (D81). In the global scope both are changed; a project scope has no definitions of
    its own, so there only the keys are.

    The effort is set on the checkers when one is given, and **unset** otherwise: a level chosen
    for one model must not silently carry over to another -- "medium" set for Haiku would reach
    Nemotron as a thinking setting it does not have.

    Args:
        db: A connection that may change `config` and `checker_types`.
        model: The Pydantic AI model string, or "" to store none. In the global scope every
            role then uses the default model (`calu.config.default_model`); in a project the
            global models apply again.
        effort: The checkers' effort, or None to remove any that is set in this scope. In a
            project a global effort then applies, also to a new `model`.
        project: The project's scope, or None for the global one.

    Returns:
        One line per change, for the report.

    Raises:
        AdminError: If the project does not exist, a value is refused, or removing a
            setting leaves settings that do not fit the configuration.
        psycopg.Error: On database errors.
    """
    changed: list[str] = []
    inherited = "the global scope's value applies"
    for key in MODEL_KEYS:
        if model:
            await set_setting(db, key, model, project)
            changed.append(f"{key} = {model}")
        else:
            await unset_setting(db, key, project)
            changed.append(f"{key}: {inherited if project else 'the default'}")
    for key in EFFORT_KEYS:
        if effort is None:
            await unset_setting(db, key, project)
        else:
            await set_setting(db, key, effort, project)
    if effort:
        changed.append(f"checker effort = {effort}")
    else:
        changed.append(f"checker effort: {inherited if project else "the provider's default"}")
    if project is None:
        for row in await checkers(db):
            if row.model != model:
                await set_checker(db, row.name, model=model)
                changed.append(f"checker definition {row.name}: model = {model or 'the default'}")
    return changed


# ------------------------------------------------------ shipped instruction texts (PLAN.md D248)

SHIPPED_SETTINGS = {
    "honesty.rules": "honesty-rules",
    "traces.redactor_instructions": "trace-redaction",
}
"""Text settings whose value, when a scope stores one, is compared with the shipped texts:
configuration key -> name in `calu.defaults.instructions.SHIPPED_TEXTS`."""


@dataclass(frozen=True)
class InstructionState:
    """A stored instruction text compared with what calu shipped (`instruction_states`)."""

    what: str
    """What the text is, for a sentence: "the command checker's instructions", "the honesty
    rules of project shop"."""
    stored: str
    status: ShippedStatus
    checker: str = ""
    """The checker type, for a checker's instructions; "" for a setting."""
    key: str = ""
    """The configuration key, for a setting; "" for a checker's instructions."""
    project: str | None = None
    """The project whose scope stores the setting; None for the global scope."""

    @property
    def update_command(self) -> str:
        """Name the command that updates an outdated text.

        Returns:
            `calu checker update NAME` for a checker; for a setting the command that resets
            it in its scope, after which the shipped text applies (in a project: the global
            value).
        """
        if self.checker:
            return f"`calu checker update {self.checker}`"
        scope = f" --project {self.project}" if self.project else ""
        if self.key == "honesty.rules":
            return f"`calu honesty reset{scope}`"
        return f"`calu traces instructions reset{scope}`"

    def sentence(self) -> str:
        """Say what the state means, with the command that updates an outdated text.

        Returns:
            One sentence (`ShippedStatus.sentence`); an edited text names `calu checker diff`
            for a checker.
        """
        said = self.status.sentence(self.what, self.update_command)
        if self.status.kind == "edited" and self.checker:
            said += f" (`calu checker diff {self.checker}` shows the difference)"
        return said


async def instruction_states(db: Db) -> list[InstructionState]:
    """Compare every stored instruction text with the texts calu shipped (D248).

    Reads the instructions of each checker type that calu ships a text for, and the stored
    values of `SHIPPED_SETTINGS` in the global scope and in each project's scope. A setting a
    scope does not store is not listed: the shipped text applies there, or in a project the
    global value if one is stored.

    Args:
        db: A connection that may read `checker_types`, `config` and `projects`.

    Returns:
        One state per stored text: checker types by name, then the settings.

    Raises:
        psycopg.Error: On database errors.
    """
    found: list[InstructionState] = []
    for row in await checkers(db):
        if row.name not in SHIPPED_TEXTS:
            continue
        stored = await instructions(db, row.name)
        found.append(
            InstructionState(
                f"the {row.name} checker's instructions",
                stored,
                shipped_status(row.name, stored),
                checker=row.name,
            )
        )
    scopes: list[str | None] = [None, *[project.name for project in await projects(db)]]
    for project in scopes:
        stored_settings = await settings(db, project)
        for key, name in SHIPPED_SETTINGS.items():
            value = _lookup_stored(stored_settings, key)
            if not isinstance(value, str) or not value.strip():
                continue
            label = "the honesty rules" if name == "honesty-rules" else "the redaction instructions"
            where = f" of project {project}" if project else ""
            found.append(
                InstructionState(
                    label + where,
                    value,
                    shipped_status(name, value),
                    key=key,
                    project=project,
                )
            )
    return found


def _lookup_stored(stored: dict[str, Any], key: str) -> Any:
    """Read a dotted key from a scope's stored settings, without defaults.

    Args:
        stored: The scope's stored partial configuration.
        key: A dotted path, e.g. "honesty.rules".

    Returns:
        The stored value, or None if the scope stores none.
    """
    node: Any = stored
    for part in key.split("."):
        if not isinstance(node, dict):
            return None
        node = node.get(part)
    return node


async def update_instructions(db: Db, name: str) -> CheckerRow:
    """Replace a checker's instructions that are an older shipped text with the present one.

    A text the user edited is never replaced: only one that `shipped_status` calls
    "outdated" is (a shipped text, unchanged, perhaps without the test triggers it had). The
    database raises the definition's version.

    Args:
        db: A connection that may change `checker_types`.
        name: The checker type.

    Returns:
        The definition after the change.

    Raises:
        AdminError: If no checker has that name, calu ships no text for it, the stored text
            is already the present one, or it is the user's own text.
        psycopg.Error: On database errors.
    """
    if name not in SHIPPED_TEXTS:
        raise AdminError(f"calu ships no instructions for a checker named {name!r}")
    stored = await instructions(db, name)
    status = shipped_status(name, stored)
    if status.kind == "current":
        raise AdminError(f"the {name} checker's instructions are the present shipped text already")
    if status.kind == "edited":
        raise AdminError(
            f"the {name} checker's instructions are your own text, which calu never replaces; "
            f"`calu checker diff {name}` shows how it differs from the shipped one"
        )
    return await set_checker(db, name, instructions_text=status.present)


def to_reset(states: Sequence[InstructionState]) -> list[InstructionState]:
    """Pick the stored texts that `reset_instructions` changes.

    Args:
        states: The stored texts (`instruction_states`).

    Returns:
        The checkers' instructions that are not the present shipped text, and every stored
        setting. A setting that equals the present text counts too: as a stored copy it would
        stay behind at the next upgrade.
    """
    return [state for state in states if state.key or state.status.kind != "current"]


async def reset_instructions(db: Db, shown: Sequence[InstructionState]) -> None:
    """Put every instruction text back to the one this calu ships, also the user's own texts.

    A checker's instructions become the present shipped text. A setting (`SHIPPED_SETTINGS`) is
    removed from its scope, global or project, so the shipped text applies. Models, limits,
    whether a checker is enabled, and checkers calu ships no text for stay as they are. All
    changes are made in one transaction. The database raises the versions, and its audit log
    keeps the replaced texts.

    Args:
        db: A connection that may change `checker_types` and `config`.
        shown: The stored texts the user has agreed to reset, all of `instruction_states`.

    Raises:
        AdminError: If a stored text is no longer the one in `shown`, or a scope's other
            settings do not fit `Config`. Nothing is changed then.
        psycopg.Error: On database errors.
    """
    async with db.exclusive() as conn, conn.transaction():
        inside = Db(conn)
        if await instruction_states(inside) != list(shown):
            raise AdminError(
                "somebody changed an instruction text just now; nothing was reset. "
                "Run the command again"
            )
        for state in to_reset(shown):
            if state.checker:
                await set_checker(inside, state.checker, instructions_text=state.status.present)
            else:
                await unset_setting(inside, state.key, state.project)


async def use_template(
    db: Db, name: str, template: Template, append: bool = False, replace: bool = False
) -> tuple[CheckerRow, bool]:
    """Load a template of instructions into a checker (`calu checker template use`, D250).

        append                     stored text + blank line + template; the template of the
                                   test triggers replaces their older section (`appended`)
        replace                    template
        neither: stored text is    calu's shipped text (any version), an unchanged
                                   template, or empty   -> template
                                   anything else        -> refused (the user's own text)

    The write is conflict-safe: it names the version that was read, and nothing is stored when
    the definition changed in between (another terminal, the web interface, an editor). The
    database raises the version, and the audit log keeps the replaced text.

    Args:
        db: A connection that may change `checker_types`.
        name: The checker type to load the template into.
        template: The template.
        append: Add the template after the stored text instead of replacing it.
        replace: Replace the stored text even when it is the user's own.

    Returns:
        The definition after the change, and whether `append` took an older section of test
        triggers out of the stored text.

    Raises:
        AdminError: In any of these cases:

            - No checker has that name.
            - Its route differs from the route of the checker type the template is written for.
            - Both `append` and `replace` are given.
            - With `append`, the stored text already contains the template, unless it holds
              several sections of test triggers and the template is theirs.
            - Without `append`, the stored text is the template itself.
            - The stored text is the user's own and neither option is given.
            - The definition changed since it was read.
        psycopg.Error: On database errors.
    """
    if append and replace:
        raise AdminError("give --append or --replace, not both")
    row = await db.one(
        "SELECT instructions, version, route FROM checker_types WHERE name = %s", (name,)
    )
    if row is None:
        raise AdminError(f"no checker named {name!r}")
    stored, version, route = str(row[0]), int(row[1]), str(row[2])
    meant = await db.one("SELECT route FROM checker_types WHERE name = %s", (template.checker,))
    if meant is not None and meant[0] != route:
        raise AdminError(
            f"template {template.name!r} is written for the {template.checker} checker (route "
            f"{meant[0]}); the {name} checker judges another type of step (route {route})"
        )
    # Two sections of test triggers: `appended` leaves one, although the template is in there.
    doubled = append and trigger_sections(template.text) > 0 and trigger_sections(stored) > 1
    if template.text.strip() in stored and not doubled and (append or matching(stored) == template):
        raise AdminError(f"the {name} checker's instructions contain template {template.name!r}")
    replaced_section = False
    if append:
        text, replaced_section = appended(stored, template)
    else:
        shipped = name in SHIPPED_TEXTS and shipped_status(name, stored).kind != "edited"
        if not (replace or shipped or matching(stored) is not None or not stored.strip()):
            raise AdminError(
                f"the {name} checker's instructions are your own text; `--append` adds the "
                "template after it, `--replace` replaces it (the audit log keeps the old text)"
            )
        text = template.text
    changed = await db.one(
        "UPDATE checker_types SET instructions = %s WHERE name = %s AND version = %s"
        " RETURNING version",
        (text, name, version),
    )
    if changed is None:
        raise AdminError(
            f"the {name} checker's instructions were changed by someone else just now; "
            "nothing was stored. Look at them and run the command again"
        )
    found = [checker for checker in await checkers(db) if checker.name == name]
    return found[0], replaced_section
