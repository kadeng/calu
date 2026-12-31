"""What `calu ide` reads from and writes to the database, as JSON-ready values.

    bridge request            function here            builds on
    ide.settings.get      ──► settings_view        ──► calu.admin, calu.configdoc, calu.web.settings
    ide.models.presets    ──► model_roles          ──► calu.admin (role keys, checker definitions)
    ide.models.set_all    ──► set_all_models       ──► calu.admin.set_all_models
    ide.models.set        ──► set_role_model
    ide.checker.get/save  ──► checker_view, save_instructions
    ide.rules.list/add/remove ► rules_view, add_rule, remove_rule ──► calu.temp_rules
    ide.sessions          ──► sessions_view        ──► calu.herd, Claude Code's transcripts
    ide.attach            ──► pick_session         ──► calu.herd.sessions

The functions that read or write the database take an open connection (`calu.ide.access.Access`
opens it with the login the request may use). `pick_session` and `session_json` work on rows
already read, and `_json`, `_field_of`, `_kind` and `_within` need no connection. None of them
knows JSON-RPC framing; the errors an editor has to tell apart are raised as `RpcError` with
the codes below.
"""

import getpass
import socket
from collections.abc import Mapping
from dataclasses import asdict
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ValidationError

from calu import admin, herd, temp_rules
from calu.acp.peer import RpcError
from calu.config import Config, default_model, merge_settings
from calu.configdoc import setting_rows
from calu.db.connection import Db
from calu.ide.access import INVALID_PARAMS
from calu.web.settings import (
    MARKDOWN,
    MARKDOWN_DEFAULTS,
    OTHER_MODEL_NAMES,
    ROUTE_CHECKERS,
    _default,
    _kind_of,
    _lookup,
    _model_of,
)

NO_SESSION = -32011
"""`ide.attach`: no running session matches."""

SEVERAL_SESSIONS = -32012
"""`ide.attach`: several running sessions match; `data.sessions` lists them."""

VERSION_CONFLICT = -32016
"""`ide.checker.save`: the stored definition has another version than `base_version`."""

HONESTY_KEY = "honesty.reviewer_model"
"""The configuration key of the honesty reviewer's model, which `admin.MODEL_KEYS` leaves out."""

ROLE_LABELS = {
    "command_checker.model": "Command checker",
    "edit_checker.model": "Edit checker",
    "changeset_checker.model": "Changeset checker",
    "subagent_checker.model": "Subagent result checker",
    "context.narrator_model": "Narrator",
    "context.summarizer_model": "Chat summarizer",
    "traces.redactor_model": "Trace redaction agent",
    HONESTY_KEY: "Honesty reviewer",
}
"""The configuration keys of the model roles an editor shows and sets together, with their labels.

Not among them are the appeal judge's model (`honesty.appeal_model`) and the coding agents' own
models (such as `claude.model`)."""

DEFINITION_ROLES = {
    **{name: f"{section}.model" for name, section in ROUTE_CHECKERS.items()},
    "narrator": "context.narrator_model",
}
"""Checker type -> the key of `ROLE_LABELS` its definition's model applies to where the settings
store none (`calu.config.build_config`)."""

CHECKER_ROLE = "checker:"
"""Prefix of the role key of an extra checker type, whose model is in its definition row."""

STORED_LIMIT = 20
"""How many stored conversations of the workspace `ide.sessions` returns if it is not asked for
more."""

MOST_STORED = 500
"""How many it returns at most."""


def _json(value: Any) -> Any:
    """Turn a configuration value into what JSON can carry.

    Args:
        value: A default or stored value: a scalar, a list, a tuple, a dict or a model.

    Returns:
        The value with models dumped and tuples and sets as lists.
    """
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if isinstance(value, Mapping):
        return {str(key): _json(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_json(item) for item in value]
    return value


def _field_of(key: str) -> Any:
    """Find the Pydantic field of a dotted configuration key.

    Args:
        key: A key of `calu.configdoc.setting_rows`.

    Returns:
        The `FieldInfo`.

    Raises:
        KeyError: If the key names no field of `Config`.
    """
    model: type[BaseModel] = Config
    *parents, name = key.split(".")
    for part in parents:
        nested = _model_of(model.model_fields[part].annotation)
        if nested is None:
            raise KeyError(key)
        model = nested
    return model.model_fields[name]


def _kind(key: str, info: Any) -> tuple[str, list[str]]:
    """Decide which control an editor gives one setting.

    The same decision as the web settings form makes (`calu.web.settings._config_field`),
    plus two kinds for what that form does not render as one control.

    Args:
        key: The dotted key.
        info: Its `FieldInfo`.

    Returns:
        (kind, choices). The kinds: "bool", "choice" (with choices), "int", "number", "text",
        "model" (a Pydantic AI model string), "markdown", "lines" (a list of strings),
        "json" (any other value, edited as JSON), "section" (a nested group of settings,
        which has no control of its own).
    """
    if _model_of(info.annotation) is not None:
        return "section", []
    kind, choices = _kind_of(info.annotation)
    if kind is None:
        return "json", []
    if key in MARKDOWN:
        return "markdown", []
    if kind == "text" and key.endswith("model") and key not in OTHER_MODEL_NAMES:
        return "model", []
    return kind, list(choices)


async def settings_view(db: Db, project: str | None) -> dict[str, Any]:
    """Collect everything the settings dialog of an editor shows.

    Args:
        db: A connection that may read `config`, `checker_types` and `projects`.
        project: The project whose scope is shown, or None for the global scope.

    Returns:
        `schema` (the JSON Schema of `Config`), `rows` (one per setting of
        `calu.configdoc.setting_rows`: `key`, `type`, `default` (as text), `default_value`
        (as JSON), `description` (a blank line separates its paragraphs), `value` (what is
        stored in this scope, else what the scope inherits: the global value in a project,
        else the default), `is_set` (stored in this scope), `inherits` ("global" or
        "default"), `kind` and `choices` (see `_kind`)),
        `checkers` (the definition rows) and `projects` (names). A row of kind "section"
        always has its default as `value` and `is_set` False; what the scope stores is in the
        rows of the section's settings.

    Raises:
        admin.AdminError: If the project does not exist.
        psycopg.Error: On database errors.
    """
    stored = await admin.settings(db, project)
    inherited = await admin.settings(db, None) if project else {}
    rows: list[dict[str, Any]] = []
    for key, type_text, default_text, description in setting_rows():
        info = _field_of(key)
        kind, choices = _kind(key, info)
        text_default = MARKDOWN_DEFAULTS.get(key)
        default = text_default() if text_default is not None else _default(info)
        own = None if kind == "section" else _lookup(stored, key)
        above = None if kind == "section" else _lookup(inherited, key)
        base = above if above is not None else default
        rows.append(
            {
                "key": key,
                "type": type_text,
                "default": default_text.strip("`"),
                "default_value": _json(default),
                "description": description,
                "value": _json(own if own is not None else base),
                "is_set": own is not None,
                "inherits": "global" if above is not None else "default",
                "kind": kind,
                "choices": choices,
            }
        )
    return {
        "schema": Config.model_json_schema(),
        "rows": rows,
        "checkers": [asdict(row) for row in await admin.checkers(db)],
        "projects": [row.name for row in await admin.projects(db)],
    }


async def model_roles(db: Db, project: str | None) -> dict[str, Any]:
    """Collect the model of every role and Claude Code's own model.

    Args:
        db: A connection that may read `config` and `checker_types`.
        project: The project whose effective settings are shown, or None for the global ones.

    Returns:
        `roles`: `{key, label, model}` per role -- the configuration keys of `ROLE_LABELS`
        with the model the settings effectively store ("" if they store none), then one
        `checker:<name>` role per extra checker type with the model of its definition row.
        `claude`: `{model, effort, use_bedrock}`. `default_model`: the model a role without
        a stored model uses. The definition rows of the built-in checkers and the narrator can
        hold a model too. It applies where the settings store none, and is not shown here.

    Raises:
        admin.AdminError: If the project does not exist.
        psycopg.Error: On database errors.
    """
    values = await admin.settings(db, None)
    if project:
        values = merge_settings(values, await admin.settings(db, project))
    roles = [
        {"key": key, "label": label, "model": str(_lookup(values, key) or "")}
        for key, label in ROLE_LABELS.items()
    ]
    for row in await admin.checkers(db):
        if row.name not in ROUTE_CHECKERS and row.route != "narrator":
            roles.append(
                {
                    "key": f"{CHECKER_ROLE}{row.name}",
                    "label": f"Extra checker: {row.name}",
                    "model": row.model,
                }
            )
    try:
        claude = Config.model_validate(values).claude
    except ValidationError:
        claude = Config().claude
    return {
        "roles": roles,
        "claude": {
            "model": claude.model,
            "effort": claude.effort,
            "use_bedrock": claude.use_bedrock,
        },
        "default_model": default_model(claude.use_bedrock),
    }


async def set_all_models(db: Db, model: str, effort: str | None, project: str | None) -> list[str]:
    """Point every model role at one model (`calu.admin.set_all_models`, and the reviewer).

    The appeal judge's model (`honesty.appeal_model`) is no such role and stays as it is.

    Side effects: writes the role keys of the scope, the checkers' effort keys (set to
    `effort`, or removed), and in the global scope the model of every checker definition.

    Args:
        db: A connection of the owner or of `calu_admin`.
        model: The Pydantic AI model string, or "" to store none. The default model then
            applies in the global scope, and the inherited model in a project's scope.
        effort: The checkers' effort, or None to remove any that is stored.
        project: The project's scope, or None for the global one.

    Returns:
        The role keys that were written: the keys of `ROLE_LABELS`, then `checker:<name>`
        for every definition row whose model was changed.

    Raises:
        admin.AdminError: If the project does not exist, a value is refused, or removing a
            setting leaves settings that do not fit the configuration.
        psycopg.Error: On database errors.
    """
    before = {row.name: row.model for row in await admin.checkers(db)}
    await admin.set_all_models(db, model, effort, project)
    if model:
        await admin.set_setting(db, HONESTY_KEY, model, project)
    else:
        await admin.unset_setting(db, HONESTY_KEY, project)
    changed = list(ROLE_LABELS)
    for row in await admin.checkers(db):
        if before.get(row.name) != row.model:
            changed.append(f"{CHECKER_ROLE}{row.name}")
    return changed


async def set_role_model(db: Db, role: str, model: str, project: str | None) -> None:
    """Store the model of one role.

    Side effects: writes or removes the role's setting, or for `checker:<name>` changes the
    checker definition. Storing none for a configuration key in the global scope also removes
    the model of the role's checker definition, which would apply otherwise.

    Args:
        db: A connection of the owner or of `calu_admin`.
        role: A key of `model_roles`: a configuration key of `ROLE_LABELS`, or
            `checker:<name>`.
        model: The Pydantic AI model string; "" stores none. Then the default model applies in
            the global scope. In a project's scope the global model applies; where the settings
            store none at all, the model of the role's checker definition if it has one, else
            the default model.
        project: The project's scope for a configuration key, or None for the global one.
            A checker definition has no project scope.

    Raises:
        RpcError: `INVALID_PARAMS` if the role is unknown.
        admin.AdminError: If the project or the checker does not exist, the value is refused,
            or removing the role's setting leaves settings that do not fit the configuration.
        psycopg.Error: On database errors.
    """
    if role.startswith(CHECKER_ROLE):
        name = role[len(CHECKER_ROLE) :]
        await admin.instructions(db, name)  # an unknown name must not create a checker
        await admin.set_checker(db, name, model=model)
        return
    if role not in ROLE_LABELS:
        raise RpcError(INVALID_PARAMS, f"no model role {role!r} (ide.models.presets lists them)")
    if model:
        await admin.set_setting(db, role, model, project)
    else:
        await admin.unset_setting(db, role, project)
        if project is None:
            for row in await admin.checkers(db):
                if row.model and DEFINITION_ROLES.get(row.name) == role:
                    await admin.set_checker(db, row.name, model="")


async def checker_view(db: Db, name: str) -> dict[str, Any]:
    """Read one checker definition with its instructions.

    Args:
        db: A connection that may read `checker_types`.
        name: The checker type's name.

    Returns:
        `{name, route, model, version, enabled, instructions}`.

    Raises:
        admin.AdminError: If no checker type has that name.
        psycopg.Error: On database errors.
    """
    text = await admin.instructions(db, name)
    row = next(row for row in await admin.checkers(db) if row.name == name)
    return {
        "name": row.name,
        "route": row.route,
        "model": row.model,
        "version": row.version,
        "enabled": row.enabled,
        "instructions": text,
    }


async def save_instructions(
    db: Db, name: str, text: str, base_version: int | None
) -> dict[str, Any]:
    """Store new instructions for one checker, unless somebody changed them meanwhile.

    The same rule as the terminal client's save (`calu.tui.adminaccess.StoreAdmin`): the
    editor names the version it read, and a stored definition with another version is not
    overwritten.

    Args:
        db: A connection of the owner or of `calu_admin`.
        name: The checker type's name.
        text: The Markdown instructions; must not be empty.
        base_version: The version the edited text was read at; None stores whatever is
            there now.

    Returns:
        `{version}`: the version the database gave the change.

    Raises:
        RpcError: `VERSION_CONFLICT` if the stored version differs from `base_version`;
            `data` holds the stored `version` and `instructions`.
        admin.AdminError: If the checker is unknown or the text is empty.
        psycopg.Error: On database errors.
    """
    stored = await checker_view(db, name)
    if base_version is not None and stored["version"] != base_version:
        raise RpcError(
            VERSION_CONFLICT,
            f"the instructions of {name!r} were changed meanwhile: version "
            f"{stored['version']} is stored, the edited text was read at version {base_version}",
            {"version": stored["version"], "instructions": stored["instructions"]},
        )
    row = await admin.set_checker(db, name, instructions_text=text)
    return {"version": row.version}


def _rule_json(rule: temp_rules.TemporaryRule, conversation: str | None) -> dict[str, Any]:
    """Return a temporary rule for the editor.

    Args:
        rule: The rule.
        conversation: The attached session's conversation, or None.

    Returns:
        `TemporaryRule.as_json`, with `line` (`TemporaryRule.line` as the attached session
        reads it).
    """
    return {**rule.as_json(), "line": rule.line(conversation)}


async def rules_view(db: Db, session_id: str | None) -> dict[str, Any]:
    """List the temporary rules that count now (`ide.rules.list`).

    Args:
        db: A connection that may read `temporary_rules`.
        session_id: The attached session's id, or None.

    Returns:
        `{rules, conversation, project}`. `rules` holds every active rule, newest first, as
        `_rule_json` with `applies`. `applies` is true for a global rule, for a rule of the
        attached session's project and for a rule of its conversation. It is false for the
        rules of other projects and sessions. `conversation` and `project` are those of the
        attached session, or null.

    Raises:
        psycopg.Error: On database errors.
    """
    conversation, project = await temp_rules.session_scope(db, session_id)
    rules = [
        {
            **_rule_json(rule, conversation),
            "applies": temp_rules.applies_to_session(rule, conversation, project),
        }
        for rule in await temp_rules.listed(db)
    ]
    return {"rules": rules, "conversation": conversation, "project": project}


async def add_rule(
    db: Db,
    session_id: str | None,
    text: str,
    duration: str | None,
    scope: str | None,
    by: str,
) -> dict[str, Any]:
    """Store a temporary rule for the attached session, its project or every project.

    The checks are those of `temp_rules.add_from_client`.

    Side effects: inserts a `temporary_rules` row.

    Args:
        db: A connection with the user login.
        session_id: The attached session's id, or None.
        text: The rule's text.
        duration: The duration as typed ("3d", "30m"), or None for one day.
        scope: "session", "project" or "global"; None means "session".
        by: Who adds it, for the record.

    Returns:
        `{rule}`: the stored rule (`_rule_json`).

    Raises:
        RpcError: `INVALID_PARAMS` if the text, the duration or the scope is refused, if the
            scope needs a conversation or a project that the attached session does not
            have, or if the text starts with "--" (a mistyped option would otherwise become
            part of the rule's text).
        psycopg.Error: On database errors.
    """
    try:
        rule, conversation = await temp_rules.add_from_client(
            db, session_id, text, duration, scope, by
        )
    except temp_rules.RuleError as error:
        raise RpcError(INVALID_PARAMS, str(error)) from error
    return {"rule": _rule_json(rule, conversation)}


async def remove_rule(db: Db, session_id: str | None, rule_id: int, by: str) -> dict[str, Any]:
    """End a temporary rule before it expires (`ide.rules.remove`).

    Side effects: marks the `temporary_rules` row as removed (`temp_rules.remove`).

    Args:
        db: A connection with the user login.
        session_id: The attached session's id, or None; only for the rule's `line`.
        rule_id: The rule's id.
        by: Who removes it, for the record.

    Returns:
        `{rule}`: the removed rule (`_rule_json`).

    Raises:
        RpcError: `INVALID_PARAMS` if no active rule has that id.
        psycopg.Error: On database errors.
    """
    conversation, _project = await temp_rules.session_scope(db, session_id)
    gone = await temp_rules.remove(db, rule_id, by)
    if gone is None:
        raise RpcError(INVALID_PARAMS, f"no active temporary rule #{rule_id}")
    return {"rule": _rule_json(gone, conversation)}


def _within(path: Path, directory: str) -> bool:
    """Tell whether `path` is `directory` or below it.

    Args:
        path: An absolute, resolved path.
        directory: A session's project directory.

    Returns:
        True if it is; False also when `directory` is not a usable path.
    """
    try:
        return bool(directory) and path.is_relative_to(Path(directory))
    except OSError, ValueError:
        return False


def session_json(row: herd.SessionRow, workspace: Path) -> dict[str, Any]:
    """Render one running session for the editor.

    Args:
        row: The session.
        workspace: The editor's workspace folder, resolved.

    Returns:
        `{id, name, agent, directory, hostname, state, conversation_id, open_escalations,
        started_at, stale, here}`; `agent` names the coding agent for people; `here` says that
        the session runs on this host and its directory is the workspace or an ancestor of it.
    """
    return {
        "id": row.id,
        "name": row.name,
        "agent": row.agent,
        "directory": row.directory,
        "hostname": row.hostname,
        "state": row.state,
        "conversation_id": row.conversation_id,
        "open_escalations": row.open_escalations,
        "started_at": row.started_at.isoformat(),
        "stale": row.stale,
        "here": row.hostname == socket.gethostname() and _within(workspace, row.directory),
    }


async def sessions_view(
    db: Db, workspace: Path, every_host: bool = False, limit: int = STORED_LIMIT
) -> dict[str, Any]:
    """List the running sessions and the stored conversations of the workspace.

    Side effect: closes the open escalations of sessions that are gone (`herd.sessions`).

    Args:
        db: A connection that may read `sessions` and `turns` (operator, admin or owner).
        workspace: The editor's workspace folder, resolved.
        every_host: Whether the sessions of other hosts are listed too; they cannot be
            attached from here.
        limit: How many stored conversations to return at most, from 1 to
            `MOST_STORED`; another number is taken as the nearest of these.

    Returns:
        `{running, stored, more}`:

        - `running`: the sessions that have not ended, of this host (or of every host), as
          `session_json`. Those of the workspace come first, then the newest first.
        - `stored`: at most `limit` conversations of the workspace, of this host and OS user, the
          freshest first. Those that only Claude Code's own transcripts know are included. Each is
          `{conversation_id, last_input, turns, age_s, running, outside, agent, name}`.
        - `more`: whether there are older ones that a higher `limit` would return.

    Raises:
        psycopg.Error: On database errors.
    """
    host, user = socket.gethostname(), getpass.getuser()
    rows = [
        row
        for row in await herd.sessions(db, active_only=True)
        if every_host or row.hostname == host
    ]
    running = [session_json(row, workspace) for row in rows]
    running.sort(key=lambda entry: not entry["here"])  # stable: the newest stay first
    limit = min(max(limit, 1), MOST_STORED)
    # One more than wanted tells whether there are older ones.
    merged = await herd.stored_conversations(db, workspace, host, user, limit + 1)
    return {
        "running": running,
        "stored": [asdict(row) for row in merged[:limit]],
        "more": len(merged) > limit and limit < MOST_STORED,
    }


def pick_session(rows: list[herd.SessionRow], hint: str | None, workspace: Path) -> herd.SessionRow:
    """Choose the session `ide.attach` means, as `calu attach` chooses one.

    Only sessions of this host that serve clients and still say they are running count.
    With `hint`, the one whose id starts with it; without, the session whose directory is
    the workspace or its nearest ancestor.

    Args:
        rows: The sessions that have not ended (`herd.sessions`).
        hint: A session id or the beginning of one, or None for the workspace's session.
        workspace: The editor's workspace folder, resolved.

    Returns:
        The session.

    Raises:
        RpcError: `NO_SESSION` if none matches (the message says what to do);
            `SEVERAL_SESSIONS` if several do, with them in `data.sessions`.
    """
    host = socket.gethostname()
    local = [row for row in rows if row.hostname == host and row.address and not row.stale]
    if hint:
        chosen = [row for row in local if row.id.startswith(hint)]
        if not chosen:
            raise RpcError(
                NO_SESSION,
                f"no session on this machine whose id starts with {hint!r} is serving "
                "clients; the session list shows the running ones",
            )
    else:
        inside = [row for row in local if _within(workspace, row.directory)]
        if not inside:
            raise RpcError(
                NO_SESSION,
                f"no session of {workspace} is running on this machine: start a new "
                "session in the editor (it needs a running `calu serve`), or run `calu run` "
                "in a terminal",
            )
        deepest = max(len(Path(row.directory).parts) for row in inside)
        chosen = [row for row in inside if len(Path(row.directory).parts) == deepest]
    if len(chosen) > 1:
        raise RpcError(
            SEVERAL_SESSIONS,
            f"{len(chosen)} sessions match; name one by its id",
            {"sessions": [session_json(row, workspace) for row in chosen]},
        )
    return chosen[0]
