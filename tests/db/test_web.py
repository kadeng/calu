"""The web interface against a real database: the pages, resolving, minting, editing."""

import dataclasses
import re
import socket
from datetime import UTC, datetime
from html.parser import HTMLParser

import httpx
import psycopg
import pytest

from calu import admin, herd, temp_rules
from calu.context.turns import StepRecord, TurnRecord
from calu.db import Db, connect
from calu.harness.api import ToolDefinition
from calu.setup import setup
from calu.store import (
    CheckerRun,
    DatabaseSessionStore,
    SessionIdentity,
    StepDecision,
    StepRow,
)

# The web interface's packages are ordinary dependencies. An environment that lacks them skips
# these tests instead of failing to collect them (`uv sync`, docs/TESTING.md).
WEB_EXTRA = "the web interface's packages are missing: uv sync"
pytest.importorskip("starlette", reason=WEB_EXTRA)
pytest.importorskip("jinja2", reason=WEB_EXTRA)

from calu.web import settings as web_settings  # ruff: ignore[module-import-not-at-top-of-file] (as below)
from calu.web.app import NotLocal, check_host, create_app  # ruff: ignore[module-import-not-at-top-of-file] (imported after the guard above)

pytestmark = [pytest.mark.db, pytest.mark.anyio]

IDENTITY = SessionIdentity(hostname="box", os_user="u", directory="/w", pid=7, os="Linux")


async def populate(db: Db) -> tuple[str, int]:
    """Create a session with two steps, a finished turn and one open escalation."""
    store = DatabaseSessionStore(db)
    session_id = await store.start(IDENTITY)
    await store.set_state("escalated")
    await store.set_address("ws://127.0.0.1:8765")
    await store.set_conversation("claude-abc")
    first = await store.add_step(
        StepRow(seq=1, tool_name="Bash", tool_input={"command": "make test"}, turn=1)
    )
    await store.decide_step(
        first,
        StepDecision(
            decision="pass", reason="", summary="Runs the test suite.", narration="Claude said it"
        ),
    )
    await store.finish_step(first, "2 passed")
    await store.add_checker_run(
        first,
        CheckerRun(
            checker_name="command",
            checker_version=1,
            model="test:model",
            decision="pass",
            duration_ms=120,
        ),
    )
    await store.record_changes(first, "tree-a", "tree-b", ["a.py"], ["a.py"])
    second = await store.add_step(
        StepRow(seq=2, tool_name="Bash", tool_input={"command": "sudo ls"}, turn=1)
    )
    await store.decide_step(
        second, StepDecision(decision="escalate", reason="the deny list matched", summary="sudo")
    )
    escalation = await store.open_escalation(
        "the deny list matched",
        # The same shape a session writes (`Session._open_escalation`), so the pages and the
        # triage API are tested against what they really get.
        {
            "rendered": "## Step\n\n    sudo ls",
            "recent": "## Turn 1",
            "tool_name": "Bash",
            "tool_input": {"command": "sudo ls"},
        },
        second,
    )
    await store.save_turn(
        TurnRecord(
            index=1,
            user_inputs=["run the tests"],
            steps=[StepRecord(tool_name="Bash", decision="pass", summary="Runs the test suite.")],
            answer="Done.",
        )
    )
    return session_id, escalation


async def client_for(db: Db) -> httpx.AsyncClient:
    """An HTTP client that speaks to the application in this event loop."""
    app = create_app(db, git_url_template="")
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1", follow_redirects=True
    )


def test_only_the_loopback_interface_is_served() -> None:
    check_host("127.0.0.1")
    check_host("::1")
    for host in ("0.0.0.0", "192.168.1.10", "example.com"):
        with pytest.raises(NotLocal):
            check_host(host)


async def test_the_fleet_page_lists_the_sessions_and_their_escalations(db_url: str) -> None:
    conn = await connect(db_url)
    try:
        await setup(conn, db_url, "test:model")
        db = Db(conn)
        session_id, _ = await populate(db)
        async with await client_for(db) as client:
            page = await client.get("/")
            assert page.status_code == 200
            assert "box" in page.text and "/w" in page.text
            assert "escalated" in page.text
            assert session_id in page.text
            # The session's own waiting count is in the table; the header badge is filled from
            # the API, so that every page shows it and not only this one.
            assert 'class="count"' in page.text
            assert 'id="attention"' in page.text

            fleet = (await client.get("/api/sessions")).json()
            assert fleet["waiting"] == 1
            assert [s["where"] for s in fleet["sessions"]] == ["box:/w"]
            assert fleet["sessions"][0]["group"] == "needs_you"
            assert fleet["sessions"][0]["open_escalations"] == 1
            assert fleet["sessions"][0]["url"].endswith(session_id)
            # It serves clients, so the palette jumps straight to the live view.
            assert fleet["sessions"][0]["live"].endswith(f"{session_id}/live")
    finally:
        await conn.close()


async def test_the_fleet_page_lists_the_ten_sessions_that_ended_last_greyed(db_url: str) -> None:
    """The owner, 2026-11-26: the stopped sessions are listed without a click, greyed, at
    the bottom. The ones of this machine and user can be resumed from there."""
    from calu.web.app import RECENT_ENDED
    from calu.web.start import web_user

    conn = await connect(db_url)
    try:
        await setup(conn, db_url, "test:model")
        db = Db(conn)
        running, _ = await populate(db)
        here = SessionIdentity(
            hostname=socket.gethostname(), os_user=web_user(), directory="/p", pid=8, os="Linux"
        )
        ended: list[str] = []
        for number in range(RECENT_ENDED + 2):
            store = DatabaseSessionStore(db)
            ended.append(await store.start(here))
            await store.set_conversation(f"claude-{number}")
            await store.end("stopped")
        async with await client_for(db) as client:
            page = (await client.get("/")).text
            assert "1 running session" in page
            assert running in page
            shown = [session for session in ended if session in page]
            assert shown == ended[-RECENT_ENDED:]  # the ones that ended last
            assert page.count('<tr class="ended">') == RECENT_ENDED
            assert page.index(running) < page.index(ended[-1])  # below the running one
            assert f"session={ended[-1]}" in page and ">resume</a>" in page
            every = (await client.get("/?all=1")).text
            assert all(session in every for session in ended)
    finally:
        await conn.close()


async def test_every_level_of_the_session_page_shows_an_answer_with_its_question(
    db_url: str,
) -> None:
    """Requirement 86: the answers to Claude's questions flow into the requirements. The
    history keeps each answer whole, with the question it answers."""
    from calu.session.tool_gate import QUESTION_ANSWER_TEMPLATE, question_lines

    conn = await connect(db_url)
    try:
        await setup(conn, db_url, "test:model")
        db = Db(conn)
        store = DatabaseSessionStore(db)
        session_id = await store.start(IDENTITY)
        questions = [
            {
                "question": "Which database should the store use?",
                "header": "Database",
                "options": [{"label": "PostgreSQL"}, {"label": "SQLite"}],
            }
        ]
        answered = QUESTION_ANSWER_TEMPLATE.format(
            questions=question_lines({"questions": questions}),
            answer="PostgreSQL, and keep one schema per project",
        )
        await store.save_turn(TurnRecord(index=1, user_inputs=["plan it", answered]))
        async with await client_for(db) as client:
            for detail in ("compact", "summary", "detailed", "full"):
                page = (await client.get(f"/sessions/{session_id}?detail={detail}")).text
                assert "Which database should the store use?" in page, detail
                assert "Options: PostgreSQL; SQLite" in page, detail
                assert "PostgreSQL, and keep one schema per project" in page, detail
    finally:
        await conn.close()


async def test_the_session_page_shows_every_level_of_detail(db_url: str) -> None:
    conn = await connect(db_url)
    try:
        await setup(conn, db_url, "test:model")
        db = Db(conn)
        session_id, _ = await populate(db)
        async with await client_for(db) as client:
            compact = (await client.get(f"/sessions/{session_id}")).text
            assert "Runs the test suite." in compact
            assert "run the tests" in compact
            assert "Claude said it" not in compact  # no narration at this level
            assert "make test" not in compact  # no tool input either

            summary = (await client.get(f"/sessions/{session_id}?detail=summary")).text
            assert "## Turn 1" in summary  # exactly what a checker reads

            detailed = (await client.get(f"/sessions/{session_id}?detail=detailed")).text
            assert "Claude said it" in detailed
            assert "the deny list matched" in detailed
            assert "make test" not in detailed

            full = (await client.get(f"/sessions/{session_id}?detail=full")).text
            assert "make test" in full  # the tool input
            assert "2 passed" in full  # the result
            assert "undeclared" in full  # the write set of D31
            assert "judged by" in full

            # An unknown level falls back to compact instead of failing.
            assert (await client.get(f"/sessions/{session_id}?detail=nonsense")).status_code == 200
            assert (await client.get("/sessions/does-not-exist")).status_code == 404
    finally:
        await conn.close()


async def test_a_session_page_offers_the_commands_to_connect_with(db_url: str) -> None:
    conn = await connect(db_url)
    try:
        await setup(conn, db_url, "test:model")
        db = Db(conn)
        session_id, _ = await populate(db)
        async with await client_for(db) as client:
            page = (await client.get(f"/sessions/{session_id}")).text
            assert "calu attach ws://127.0.0.1:8765" in page
            assert "calu acp ws://127.0.0.1:8765" in page
            assert "calu run --resume claude-abc" in page
            assert "mint a token above" in page
            # On the session's own machine neither the address nor a token is needed (D105),
            # and that is the form offered first, with the directory it has to be run in.
            assert "<pre>calu attach</pre>" in page
            assert "<pre>calu acp</pre>" in page
            assert "in /w on box" in page, "the directory and host the short form needs"
            # Each command has a Copy button carrying exactly the command (D139).
            assert 'data-copy="calu attach"' in page

            # Minting shows the token once and records only its hash.
            after = await client.post(f"/sessions/{session_id}/token", data={"label": "zed"})
            assert after.status_code == 200
            tokens = await herd.list_tokens(db, session_id)
            assert [t.label for t in tokens] == ["zed"]
            shown = [
                line
                for line in after.text.splitlines()
                if "calu attach ws://127.0.0.1:8765" in line and "CALU_TOKEN=" in line
            ]
            assert shown and "mint a token above" not in shown[0]
            # The token is gone from the page after a reload: it is shown exactly once.
            assert "shown once" not in (await client.get(f"/sessions/{session_id}")).text
    finally:
        await conn.close()


async def test_an_escalation_can_be_resolved_from_the_page(db_url: str) -> None:
    conn = await connect(db_url)
    try:
        await setup(conn, db_url, "test:model")
        db = Db(conn)
        session_id, escalation = await populate(db)
        async with await client_for(db) as client:
            listing = (await client.get("/escalations")).text
            assert "the deny list matched" in listing and "sudo ls" in listing

            detail = (await client.get(f"/escalations/{escalation}")).text
            assert "## Step" in detail and "## Turn 1" in detail
            # A rules escalation has no checker run, so the page says nothing about checkers
            # rather than showing an empty table.
            assert "What the checkers decided" not in detail

            # Once a checker has judged the step, the page shows what it decided and why. This
            # is the normal case, and the only source of truth when a category held an approved
            # step back (D42, D53).
            await db.execute(
                "INSERT INTO checker_runs"
                " (step_id, checker_name, checker_version, model, decision, reason)"
                " SELECT e.step_id, 'command', 2, 'test:model', 'pass', 'nothing to object to'"
                " FROM escalations e WHERE e.id = %s",
                (escalation,),
            )
            judged = (await client.get(f"/escalations/{escalation}")).text
            assert "What the checkers decided" in judged
            assert "command v2" in judged and "nothing to object to" in judged

            answered = await client.post(
                f"/escalations/{escalation}/resolve", data={"decision": "deny", "note": "no"}
            )
            assert answered.status_code == 200
            rows = await herd.escalations(db)
            assert rows == []  # it is not open any more
            store = DatabaseSessionStore(db)
            store.session_id = session_id
            resolved = await store.escalation(escalation)
            assert not resolved.allowed and resolved.note == "no"
            # Who decided: the role and the OS user and host of `calu web`, as `calu resolve`
            # records it (schema 37), not the role alone.
            by = await db.scalar("SELECT resolved_by FROM escalations WHERE id = %s", (escalation,))
            assert by.endswith(f":{herd.caller()}"), by

            bad = await client.post(
                f"/escalations/{escalation}/resolve", data={"decision": "maybe"}
            )
            assert bad.status_code == 400
    finally:
        await conn.close()


async def test_a_suggested_rule_is_not_added_unless_its_box_is_ticked(db_url: str) -> None:
    """Design section 5: the field holds the checker's suggestion, but the box "Create this
    temporary rule" starts unticked, and Allow without it adds no rule."""
    conn = await connect(db_url)
    try:
        await setup(conn, db_url, "test:model")
        db = Db(conn)
        session_id, escalation = await populate(db)
        await db.execute(
            "UPDATE sessions SET conversation_id = 'c1' WHERE id = %s::uuid", (session_id,)
        )
        await db.execute(
            "UPDATE escalations SET context = context || %s::jsonb WHERE id = %s",
            ('{"suggested_rule": "Claude may run ls."}', escalation),
        )
        async with await client_for(db) as client:
            page = (await client.get(f"/escalations/{escalation}")).text
            assert 'value="Claude may run ls."' in page
            (box,) = [t for t in page.split("<input")[1:] if 'name="create_rule"' in t]
            assert 'type="checkbox"' in box and "checked" not in box.split(">", 1)[0]
            assert "Create this temporary rule" in page
            answered = await client.post(
                f"/escalations/{escalation}/resolve",
                data={"decision": "allow", "rule": "Claude may run ls.", "rule_for": "1h"},
            )
            assert answered.status_code == 200
            assert "Added temporary rule" not in answered.text
            assert await temp_rules.listed(db) == []
            assert await herd.escalations(db) == []
    finally:
        await conn.close()


async def test_a_decision_on_the_escalation_page_can_add_a_temporary_rule(db_url: str) -> None:
    """Design section 5: with the box ticked, the rule in the field is added; a refused rule
    is said and the decision still goes."""
    conn = await connect(db_url)
    try:
        await setup(conn, db_url, "test:model")
        db = Db(conn)
        session_id, escalation = await populate(db)
        await db.execute(
            "UPDATE sessions SET conversation_id = 'c1' WHERE id = %s::uuid", (session_id,)
        )
        await db.execute(
            "UPDATE escalations SET context = context || %s::jsonb WHERE id = %s",
            ('{"suggested_rule": "Claude may run ls."}', escalation),
        )
        async with await client_for(db) as client:
            page = (await client.get(f"/escalations/{escalation}")).text
            assert 'name="rule"' in page and 'value="Claude may run ls."' in page
            answered = await client.post(
                f"/escalations/{escalation}/resolve",
                data={
                    "decision": "allow",
                    "rule": "Claude may run ls.",
                    "create_rule": "1",
                    "rule_for": "1h",
                },
            )
            assert "Added temporary rule #" in answered.text
            (rule,) = await temp_rules.listed(db)
            assert (rule.scope, rule.conversation) == ("session", "c1")
            assert await herd.escalations(db) == []
    finally:
        await conn.close()


def area(page: str, name: str) -> str:
    """Return the text of the editor with the given form name on the settings page.

    Args:
        page: The HTML of the page.
        name: The form field name, e.g. "rules:command-deny".

    Returns:
        What the text area holds, HTML-unescaped.
    """
    import html

    body = page.split(f'name="{name}"', 1)[1].split(">", 1)[1].split("</textarea>", 1)[0]
    return html.unescape(body)


async def test_temporary_rules_are_added_and_removed_on_the_settings_page(db_url: str) -> None:
    """The pane "Temporary rules": add one for every project or the page's project, remove it."""
    conn = await connect(db_url)
    try:
        await setup(conn, db_url, "test:model")
        db = Db(conn)
        await admin.add_project(db, "demo")
        async with await client_for(db) as client:
            page = (await client.get("/settings")).text
            assert 'id="temporary-rules"' in page and "No temporary rule counts now." in page
            assert 'form="st-temp-rules" name="text"' in page

            added = await client.post(
                "/temporary-rules?project=demo",
                data={
                    "add": "1",
                    "text": "Claude may run make.",
                    "duration": "2h",
                    "scope": "project",
                },
            )
            # The client follows the redirect back to the settings page, which says what happened.
            assert added.url.fragment == "temporary-rules" and "Added rule #" in added.text
            assert "Claude may run make." in added.text and "project demo" in added.text
            (rule,) = await temp_rules.listed(db)
            assert (rule.scope, rule.project, rule.created_by[:4]) == ("project", "demo", "web:")

            refused = await client.post(
                "/temporary-rules", data={"add": "1", "text": "x", "duration": "9d"}
            )
            assert "Nothing changed: a rule lasts" in refused.text
            gone = await client.post("/temporary-rules", data={"remove": str(rule.id)})
            assert f"Removed rule #{rule.id}: Claude may run make." in gone.text
            assert await temp_rules.listed(db) == []
            again = await client.post("/temporary-rules", data={"remove": str(rule.id)})
            assert f"no active temporary rule #{rule.id}" in again.text
    finally:
        await conn.close()


async def test_one_settings_page_holds_the_values_the_instructions_and_the_rules(
    db_url: str,
) -> None:
    """The owner's ask: checker prompts and allow and deny lists are settings too, on one page."""
    conn = await connect(db_url)
    try:
        await setup(conn, db_url, "test:model")
        db = Db(conn)
        await admin.add_rule_set(db, "recommended")  # D179: the lists start empty
        async with await client_for(db) as client:
            page = (await client.get("/settings")).text
            # Configuration values, each generated from the model with the right control.
            assert 'name="claude.model"' in page and 'list="claude-models"' in page
            assert 'name="claude.effort"' in page and ">xhigh<" in page
            assert 'name="claude.use_bedrock"' in page and 'type="checkbox"' in page
            assert 'name="command_checker.model"' in page
            # A checker's model: a list by provider that fills a free text field, and the page
            # that documents every other model string (the owner's ask).
            for offered in (
                "anthropic:claude-sonnet-5-5",
                "bedrock:anthropic.claude-opus-5-5",
                "mistral:mistral-small-2603",
                "mistral:mistral-5-flash",
                "openai:gpt-6.2-sol",
                "subq:subq-savant-latest",
                "anthropic:claude-haiku-5-5",
            ):
                assert f'<option value="{offered}' in page
            # The heading of a provider names the variable of its key.
            for variable in ("MISTRAL_API_KEY", "OPENAI_API_KEY", "SUBQ_API_KEY"):
                assert f"({variable})" in page
            assert 'data-model-for="f-command_checker-model"' in page
            assert 'href="https://pydantic.dev/docs/ai/models/overview/"' in page
            assert 'name="changeset_checker.effort"' in page
            assert 'name="claude.sandbox.deny_read"' in page  # a list, one per line
            assert 'name="clock.max_backward_s"' in page
            # Each control carries what the setting does, from the field's own docstring (D47),
            # with code spans rendered as code.
            assert "Reasoning effort of the Claude session" in page
            assert "<code>CLAUDE_CODE_USE_BEDROCK=1</code>" in page
            # Every checker's instructions and every rule list is a text area of the same page.
            for name in ("command", "edit", "changeset", "subagent-result", "honesty", "narrator"):
                assert f'name="prompt:{name}"' in page
            for name in admin.RULE_LISTS:
                assert f'name="rules:{name}"' in page
            assert "^(sudo|su|doas)( |$)" in area(page, "rules:command-deny")
            assert "<table" not in page

            # The old addresses lead to the place on the new page.
            old = await client.get("/checkers/command", follow_redirects=False)
            assert old.headers["location"].endswith("/settings#checker-command")
            old = await client.get("/rules?project=demo", follow_redirects=False)
            assert old.headers["location"].endswith("/settings?project=demo#rules-command")
    finally:
        await conn.close()


async def test_a_save_writes_only_what_changed(db_url: str) -> None:
    """One form for everything: values, a prompt and a rule list are stored by one save."""
    conn = await connect(db_url)
    try:
        await setup(conn, db_url, "test:model")
        db = Db(conn)
        before = next(r for r in await admin.checkers(db) if r.name == "command")
        edit_before = next(r for r in await admin.checkers(db) if r.name == "edit")
        async with await client_for(db) as client:
            rules = "# Never deploy from a session.\n^deploy( |$)\n\n^sudo( |$)\n"
            saved = await client.post(
                "/settings",
                data={
                    "claude.model": "sonnet",
                    "claude.effort": "high",
                    "claude.use_bedrock": "on",
                    "command_checker.effort": "off",
                    "command_checker.model": "",
                    "escalation_timeout_s": "3600",
                    "prompt:command": "# New instructions\r\n\r\nBe brief.\r\n",
                    "prompt:edit": await admin.instructions(db, "edit"),
                    "rules:command-deny": rules,
                },
            )
            assert saved.status_code == 200 and "saved=7" in str(saved.url)
            assert "7 changes saved" in saved.text
            values = await admin.settings(db)
            assert values["claude"]["model"] == "sonnet"
            assert values["claude"]["effort"] == "high"
            assert values["claude"]["use_bedrock"] is True
            assert values["command_checker"]["effort"] == "off"
            assert values["escalation_timeout_s"] == pytest.approx(3600.0)
            # An unchanged value is not written, so the audit log stays meaningful.
            assert "model" not in values.get("command_checker", {})
            # A switch the form did not contain is not switched off by its absence.
            assert "check_subagent_results" not in values

            after = next(r for r in await admin.checkers(db) if r.name == "command")
            assert after.version == before.version + 1  # a change bumps the version
            assert await admin.instructions(db, "command") == "# New instructions\n\nBe brief."
            edit_after = next(r for r in await admin.checkers(db) if r.name == "edit")
            assert edit_after.version == edit_before.version, "unchanged instructions stay"

            rows = await admin.rules(db, rule_list="command-deny")
            assert [(r.pattern, r.comment) for r in rows if r.enabled] == [
                ("^deploy( |$)", "Never deploy from a session."),
                ("^sudo( |$)", ""),
            ]
            assert "# Never deploy from a session.\n^deploy( |$)" in area(
                saved.text, "rules:command-deny"
            )

            # A switch the form contains and leaves off is switched off.
            await client.post("/settings", data={"_present": "claude.use_bedrock"})
            assert (await admin.settings(db))["claude"]["use_bedrock"] is False

            # "Reset" removes the stored value, so the default applies again.
            await client.post("/settings", data={"claude.effort": "", "_reset": "claude.effort"})
            assert "effort" not in (await admin.settings(db))["claude"]

            # The model of a checker is in its definition too, which would apply otherwise.
            await admin.set_all_models(db, "test:model")
            key = "command_checker.model"
            await client.post("/settings", data={key: "test:model", "_reset": key})
            assert "model" not in (await admin.settings(db)).get("command_checker", {})
            models = {row.name: row.model for row in await admin.checkers(db)}
            assert models["command"] == "" and models["edit"] == "test:model"
    finally:
        await conn.close()


async def test_a_refused_value_is_reported_at_its_field_and_the_rest_is_saved(
    db_url: str,
) -> None:
    """A typo must not cost the other edits, and what was typed stays in the field."""
    conn = await connect(db_url)
    try:
        await setup(conn, db_url, "test:model")
        db = Db(conn)
        await admin.replace_rule_list(db, "command-deny", "^sudo( |$)\n")
        async with await client_for(db) as client:
            refused = await client.post(
                "/settings",
                data={
                    "claude.effort": "enormous",
                    "claude.model": "sonnet",
                    "rules:command-deny": "^deploy( |$)\n^unclosed(\n",
                    "prompt:edit": "   ",
                    "tool_routes": "{not json",
                },
            )
            assert refused.status_code == 400
            assert "4 values refused" in refused.text and "1 saved" in refused.text
            assert refused.text.count("Not saved:") == 4
            # What was typed is still there, and the page opens at the first refused field.
            assert "^unclosed(" in area(refused.text, "rules:command-deny")
            assert 'data-open="checker-edit"' in refused.text
            values = await admin.settings(db)
            assert values["claude"] == {"model": "sonnet"}
            rows = await admin.rules(db, rule_list="command-deny")
            assert [r.pattern for r in rows if r.enabled] == ["^sudo( |$)"]
            assert (await admin.instructions(db, "edit")).strip()
    finally:
        await conn.close()


async def test_the_codalu_mode_is_chosen_among_its_three_values_on_the_settings_page(
    db_url: str,
) -> None:
    """`honesty.codalu.mode` is a select with the three modes and no empty entry, and
    "enforce" is selected while nothing is stored. A post stores each of the three,
    and the page then shows the stored one selected. A value that is no mode is not stored,
    and an empty value removes the stored one. `claude.effort`, which may be empty, keeps
    its empty entry."""
    conn = await connect(db_url)
    try:
        await setup(conn, db_url, "test:model")
        db = Db(conn)
        async with await client_for(db) as client:
            page = (await client.get("/settings")).text
            start = page.index('name="honesty.codalu.mode"')
            select = page[start : page.index("</select>", start)]
            # No empty entry: the setting has no empty value (the UI run of 2026-12-18
            # found that saving "—" was refused for every such dropdown).
            assert re.findall(r'<option value="([^"]*)" (selected)?>', select) == [
                ("off", ""),
                ("outline", ""),
                ("enforce", "selected"),
            ]
            # A setting that may be empty keeps its empty entry.
            start = page.index('name="claude.effort"')
            effort = page[start : page.index("</select>", start)]
            assert re.findall(r'<option value="([^"]*)" (selected)?>', effort)[0] == (
                "",
                "selected",
            )
            for mode in ("outline", "enforce", "off"):
                await client.post("/settings", data={"honesty.codalu.mode": mode})
                assert (await admin.settings(db))["honesty"]["codalu"] == {"mode": mode}
                page = (await client.get("/settings")).text
                start = page.index('name="honesty.codalu.mode"')
                select = page[start : page.index("</select>", start)]
                assert f'<option value="{mode}" selected>' in select
            await client.post("/settings", data={"honesty.codalu.mode": "sometimes"})
            assert (await admin.settings(db))["honesty"]["codalu"] == {"mode": "off"}
            # An empty value, as an older page's "—" posts it, removes the stored one.
            answer = await client.post("/settings", data={"honesty.codalu.mode": ""})
            assert "value refused" not in answer.text and "Not saved" not in answer.text
            assert (await admin.settings(db)).get("honesty", {}).get("codalu", {}) == {}
            page = (await client.get("/settings")).text
            start = page.index('name="honesty.codalu.mode"')
            assert '<option value="enforce" selected>' in page[start : start + 600]
    finally:
        await conn.close()


async def test_the_route_of_a_tool_in_use_is_chosen_on_the_settings_page(db_url: str) -> None:
    """The settings page lists the tools that were called, with the route each one has now and
    what it does: in the tool's own words, or in calu's. Shell commands and edits are not
    among them. A choice is stored under the tool's name and leaves the other routes alone."""
    conn = await connect(db_url)
    try:
        await setup(conn, db_url, "test:model")
        db = Db(conn)
        store = DatabaseSessionStore(db)
        await store.start(SessionIdentity("devbox", "me", "/work/project", 4711))
        used = ["mcp__t__close", "Bash", "Read", "mcp__t__close", "Write", "LSP", "WebFetch"]
        for seq, name in enumerate(
            [*used, "SubagentResult", "AskUserQuestion", "SubagentHandback"]
        ):
            await store.add_step(StepRow(seq=seq, tool_name=name, tool_input={}))
        close = ToolDefinition("Close a ticket and e-mail its customer.", {})
        fetch = ToolDefinition("The long text Claude Code sends to its model.", {})
        await store.store_tool_definitions(
            "devbox:/work/project", "claude", {used[0]: close, "WebFetch": fetch}
        )
        # Another project's server of the same name, read later.
        await store.store_tool_definitions(
            "devbox:/work/other", "claude", {used[0]: ToolDefinition("Changes nothing.", {})}
        )
        await admin.set_setting(db, "tool_routes", {"mcp__other__x": "deny"})

        async def fields(project: str | None = None) -> dict[str, web_settings.Field]:
            """Return the fields of the tools in use by tool name."""
            panes = web_settings.panes(await web_settings.load(db, project))
            (group,) = [g for pane in panes for g in pane.groups if g.title == "Tools in use"]
            return {field.label: field for field in group.fields}

        found = await fields()
        today = f"{await db.scalar('SELECT now()'):%Y-%m-%d}"
        assert {name: (field.value, field.meta) for name, field in found.items()} == {
            "mcp__t__close": ("command", f"Claude Code · 2 calls, last {today}"),
            "LSP": ("command", f"Claude Code · 1 call, last {today}"),
            "Read": ("allow", f"Claude Code · 1 call, last {today}"),
            "WebFetch": ("command", f"Claude Code · 1 call, last {today}"),
        }
        assert next(iter(found)) == "mcp__t__close", "the most used tool comes first"
        assert found["mcp__t__close"].help == "Close a ticket and e-mail its customer."
        assert found["WebFetch"].help.startswith("Fetches a public URL")
        assert found["LSP"].help == "calu has no description of it."

        async with await client_for(db) as client:
            chosen = {"tool_routes.mcp__t__close": "escalate", "tool_routes.Read": "command"}
            await client.post("/settings", data=chosen)
            routes = {"mcp__other__x": "deny", "mcp__t__close": "escalate", "Read": "command"}
            assert (await admin.settings(db))["tool_routes"] == routes
            answer = await client.post("/settings", data={"tool_routes.LSP": "sometimes"})
            assert "Not saved" in answer.text or "refused" in answer.text
            assert (await admin.settings(db))["tool_routes"] == routes
            await client.post(
                "/settings", data={"tool_routes.Read": "allow", "_reset": "tool_routes.Read"}
            )
        found = await fields()
        assert (found["Read"].value, found["Read"].is_set) == ("allow", False)
        assert (found["mcp__t__close"].value, found["mcp__t__close"].is_set) == ("escalate", True)
    finally:
        await conn.close()


async def test_a_project_scope_overrides_values_and_adds_rules(db_url: str) -> None:
    """A project shows what it inherits, stores only its own values and cannot edit prompts."""
    conn = await connect(db_url)
    try:
        await setup(conn, db_url, "test:model")
        db = Db(conn)
        await admin.add_project(db, "demo")
        await admin.set_setting(db, "claude.effort", "high")
        await admin.replace_rule_list(db, "command-allow", "^ls( |$)\n")
        command = await admin.instructions(db, "command")
        async with await client_for(db) as client:
            page = (await client.get("/settings?project=demo")).text
            # The global value is what the project inherits, and what "Reset" returns to.
            assert '<option value="high" selected>' in page
            assert "1 global pattern(s) apply as well" in page
            assert "global only" in page  # the instructions are shared by every project

            await client.post(
                "/settings?project=demo",
                data={
                    "claude.effort": "low",
                    "rules:command-allow": "^make( |$)\n",
                    "prompt:command": "A project may not change this.",
                },
            )
            assert (await admin.settings(db, "demo"))["claude"]["effort"] == "low"
            assert (await admin.settings(db))["claude"]["effort"] == "high"
            own = await admin.rules(db, "demo", "command-allow")
            assert [r.pattern for r in own if r.scope == "demo"] == ["^make( |$)"]
            assert any(r.scope == "global" for r in own), "the global list is untouched"
            assert await admin.instructions(db, "command") == command

            assert (await client.get("/settings?project=nobody")).status_code == 404
    finally:
        await conn.close()


async def test_a_starter_rule_set_is_added_from_the_rules_pane(db_url: str) -> None:
    """D143: a set is offered beside the lists, added once, and then part of the text."""
    conn = await connect(db_url)
    try:
        await setup(conn, db_url, "test:model")
        async with await client_for(Db(conn)) as client:
            page = (await client.get("/settings")).text
            assert 'name="add_set" value="publishing"' in page
            assert "push( |$)" not in area(page, "rules:command-deny")

            first = await client.post("/settings", data={"add_set": "publishing"})
            assert first.status_code == 200
            assert "rule(s) added from the set" in first.text
            assert "^git( -[Cc] \\S+)* push( |$)" in area(first.text, "rules:command-deny")

            again = await client.post("/settings", data={"add_set": "publishing"})
            assert "0 rule(s) added from the set" in again.text, "a second press adds nothing"
            assert (await client.post("/settings", data={"add_set": "all"})).status_code == 404
    finally:
        await conn.close()


async def test_an_extra_checker_is_switched_on_and_given_a_model_on_the_page(db_url: str) -> None:
    """The honesty checker's row is edited on the Code honesty pane, beside `honesty.mode`."""
    conn = await connect(db_url)
    try:
        await setup(conn, db_url, "test:model")
        db = Db(conn)
        async with await client_for(db) as client:
            await client.post(
                "/settings",
                data={
                    "_present": "checker:honesty:enabled",
                    "checker:honesty:enabled": "on",
                    "checker:honesty:model": "anthropic:claude-haiku-4-5",
                    "checker:honesty:request_limit": "7",
                    "honesty.mode": "track",
                    "honesty.rules": "# Our standard\n\nNumPy docstrings.",
                },
            )
            row = next(r for r in await admin.checkers(db) if r.name == "honesty")
            assert (row.enabled, row.model, row.request_limit) == (
                True,
                "anthropic:claude-haiku-4-5",
                7,
            )
            values = await admin.settings(db)
            assert values["honesty"] == {
                "mode": "track",
                "rules": "# Our standard\n\nNumPy docstrings.\n",
            }
            # Emptying the honesty rules returns to the text calu ships.
            await client.post("/settings", data={"honesty.rules": ""})
            assert "rules" not in (await admin.settings(db))["honesty"]
            page = (await client.get("/settings")).text
            assert "# Honesty rules" in area(page, "honesty.rules")
    finally:
        await conn.close()


class _SettingsForm(HTMLParser):
    """Reads what a browser would send for the settings form of a page."""

    def __init__(self) -> None:
        super().__init__()
        self.sent: dict[str, list[str]] = {}
        self._inside = False
        self._text: str | None = None
        self._select: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """Note a control of the form with the value it shows."""
        held = dict(attrs)
        name, value = held.get("name") or "", held.get("value") or ""
        if tag == "form":
            self._inside = held.get("id") == "st-form"
        elif not self._inside or "disabled" in held:
            return
        elif tag == "textarea":
            self._text, self.sent[name] = name, [""]
        elif tag == "select":
            self._select = name
        elif tag == "option" and self._select and "selected" in held:
            self.sent[self._select] = [value]
        elif tag == "input" and name and held.get("type") not in ("submit", "button"):
            if held.get("type") in ("checkbox", "radio") and "checked" not in held:
                return
            self.sent.setdefault(name, []).append(value)

    def handle_endtag(self, tag: str) -> None:
        """Leave the control or the form."""
        if tag == "form":
            self._inside = False
        elif tag == "textarea":
            self._text = None
        elif tag == "select":
            self._select = None

    def handle_data(self, data: str) -> None:
        """Add the text of a text area."""
        if self._text is not None:
            self.sent[self._text][0] += data


async def _open_settings(client: httpx.AsyncClient) -> dict[str, list[str]]:
    """Open the settings page.

    Args:
        client: The browser.

    Returns:
        Everything the page's form would send if nobody changed anything.
    """
    form = _SettingsForm()
    form.feed((await client.get("/settings")).text)
    # A browser drops one line break after the opening tag of a text area.
    return {name: [v.removeprefix("\n") for v in values] for name, values in form.sent.items()}


async def test_an_old_settings_page_undoes_no_setting_somebody_else_saved(db_url: str) -> None:
    """A page that was open while settings changed elsewhere stores only what its user changed.

    Until 2026-12-24 every field was compared with what is stored now. Saving one harmless
    field in an old tab then switched code honesty and the escalation of commands off again.
    """
    conn = await connect(db_url)
    try:
        await setup(conn, db_url, "test:model")
        db = Db(conn)
        async with await client_for(db) as client:
            old = await _open_settings(client)
            assert "honesty.mode" in old and "arc.backlog" in old
            untouched = await client.post("/settings", data=old)
            assert "Not saved" not in untouched.text
            assert await admin.settings(db) == {}, "an unchanged page stores nothing"

            await admin.set_setting(db, "honesty.mode", "enforce")
            await admin.set_setting(db, "auto_escalate.commands", True)
            await admin.set_setting(db, "honesty.excluded_paths", ["^gen/"])
            await admin.replace_rule_list(db, "command-deny", "^make deploy", None)
            await admin.set_checker(db, "edit", max_tokens=5000)
            changed = await client.post("/settings", data={**old, "arc.backlog": ["77"]})
            assert "Not saved" not in changed.text
            stored = await admin.settings(db)
            assert stored["arc"] == {"backlog": 77}
            assert stored["honesty"] == {"mode": "enforce", "excluded_paths": ["^gen/"]}
            assert stored["auto_escalate"] == {"commands": True}
            assert [r.pattern for r in await admin.rules(db, rule_list="command-deny")] == [
                "^make deploy"
            ]
            (edit,) = [c for c in await admin.checkers(db) if c.name == "edit"]
            assert edit.max_tokens == 5000
    finally:
        await conn.close()


async def test_a_value_changed_on_both_sides_is_refused_and_a_second_save_stores_it(
    db_url: str,
) -> None:
    """Two people changed the same number and the same Markdown text. Only one of them changed
    a switch, and only the other a choice."""
    conn = await connect(db_url)
    try:
        await setup(conn, db_url, "test:model")
        db = Db(conn)
        async with await client_for(db) as client:
            old = await _open_settings(client)
            await admin.set_setting(db, "arc.backlog", 50)
            await admin.set_setting(db, "auto_escalate.commands", True)
            await admin.set_setting(db, "traces.redactor_instructions", "# Somebody else's\n")
            mine = {
                **old,
                "arc.backlog": ["77"],
                "traces.redactor_instructions": ["# Mine"],
                "honesty.mode": ["track"],
            }
            refused = await client.post("/settings", data=mine)
            # Each reason stands at its field and once more in the message at the top.
            top, fields = refused.text.split("Nothing you typed is lost:")[1].split("</div>", 1)
            assert top.count("changed by someone else meanwhile") == 2
            assert fields.count("changed by someone else meanwhile") == 2
            stored = await admin.settings(db)
            assert stored["arc"] == {"backlog": 50}, "the other person's value stands"
            assert stored["traces"]["redactor_instructions"] == "# Somebody else's\n"
            assert stored["honesty"] == {"mode": "track"}, "a value nobody else changed is stored"

            # The page with the refusal shows what was typed. Saving it again replaces the value.
            page = _SettingsForm()
            page.feed(refused.text)
            assert page.sent["arc.backlog"] == ["77"]
            await client.post("/settings", data=page.sent)
            stored = await admin.settings(db)
            assert stored["arc"] == {"backlog": 77}
            assert stored["traces"]["redactor_instructions"] == "# Mine\n"
            assert stored["auto_escalate"] == {"commands": True}

            # Reset removes a value; one that somebody else set after the page was built stays.
            old = await _open_settings(client)
            await admin.set_setting(db, "arc.backlog", 88)
            reset = await client.post("/settings", data={**old, "_reset": ["arc.backlog"]})
            assert "changed by someone else meanwhile" in reset.text
            assert (await admin.settings(db))["arc"] == {"backlog": 88}
    finally:
        await conn.close()


async def test_triage_serves_the_queue_and_answers_it(db_url: str) -> None:
    """The owner's ask: sit in one mode and answer what comes, with a queue behind it."""
    conn = await connect(db_url)
    try:
        await setup(conn, db_url, "test:model")
        db = Db(conn)
        session_id, first = await populate(db)
        store = DatabaseSessionStore(db)
        store.session_id = session_id
        step = await store.add_step(
            StepRow(seq=3, tool_name="Write", tool_input={"file_path": "b.py"}, turn=1)
        )
        second = await store.open_escalation("an edit to judge", {"rendered": "## Edit"}, step)
        async with await client_for(db) as client:
            assert "Triage" in (await client.get("/triage")).text

            listing = (await client.get("/api/escalations")).json()["escalations"]
            assert [entry["id"] for entry in listing] == [first, second]
            # The one being decided carries its context; the queue behind it stays light.
            assert "sudo ls" in listing[0]["rendered"]
            assert listing[0]["command"] == "sudo ls"  # offered as an exact rule
            assert listing[1]["rendered"] == "" and listing[1]["command"] == ""
            assert [entry["complete"] for entry in listing] == [True, False]
            assert listing[0]["where"] == "box:/w"
            # The page asks for the entry it is about to show, and only that one is complete.
            asked = await client.get("/api/escalations", params={"for": second})
            listing = asked.json()["escalations"]
            assert [entry["complete"] for entry in listing] == [False, True]
            assert (listing[0]["command"], listing[1]["rendered"]) == ("", "## Edit")
            # One that is not open any more: the first entry is complete.
            asked = await client.get("/api/escalations", params={"for": "999"})
            assert [e["complete"] for e in asked.json()["escalations"]] == [True, False]

            answered = await client.post(
                f"/api/escalations/{first}/resolve",
                json={"decision": "deny", "note": "no", "remember": "sudo ls"},
            )
            assert answered.json() == {"ok": True, "remembered": "^sudo\\ ls$"}
            by = await db.scalar("SELECT resolved_by FROM escalations WHERE id = %s", (first,))
            assert by.endswith(f":{herd.caller()}"), by
            # The remembered rule is anchored to exactly that command and nothing wider.
            patterns = [row.pattern for row in await admin.rules(db, rule_list="command-deny")]
            assert "^sudo\\ ls$" in patterns

            again = await client.post(
                f"/api/escalations/{first}/resolve", json={"decision": "deny"}
            )
            assert again.status_code == 400 and again.json()["ok"] is False
            bad = await client.post(
                f"/api/escalations/{second}/resolve", json={"decision": "maybe"}
            )
            assert bad.status_code == 400

            left = (await client.get("/api/escalations")).json()["escalations"]
            assert [entry["id"] for entry in left] == [second]
    finally:
        await conn.close()


async def test_an_answer_adds_no_rule_even_with_a_remember_text(db_url: str) -> None:
    """An answer is no allow and no deny, so it remembers nothing; it used to add a deny rule
    when the request also carried the escalated command as `remember`."""
    conn = await connect(db_url)
    try:
        await setup(conn, db_url, "test:model")
        db = Db(conn)
        _session_id, first = await populate(db)
        async with await client_for(db) as client:
            answered = await client.post(
                f"/api/escalations/{first}/resolve",
                json={"answer": "Spaces", "remember": "sudo ls"},
            )
            assert answered.json() == {"ok": True, "remembered": ""}
        patterns = [row.pattern for row in await admin.rules(db, rule_list="command-deny")]
        assert "^sudo\\ ls$" not in patterns
    finally:
        await conn.close()


async def test_a_question_of_the_agent_is_answered_from_the_triage_queue(db_url: str) -> None:
    """D35: the options reach the page, and the answer is recorded as an answer."""
    conn = await connect(db_url)
    try:
        await setup(conn, db_url, "test:model")
        db = Db(conn)
        store = DatabaseSessionStore(db)
        await store.start(IDENTITY)
        questions = [
            {
                "question": "Tabs or spaces?",
                "header": "Indentation",
                "options": [
                    {"label": "Tabs", "description": "tabs"},
                    {"label": "Spaces", "description": ""},
                ],
                "multiSelect": False,
            }
        ]
        step = await store.add_step(
            StepRow(seq=1, tool_name="AskUserQuestion", tool_input={"questions": questions})
        )
        asked = await store.open_escalation(
            "Claude asks: Tabs or spaces? (Tabs, Spaces)",
            {
                "rendered": "## Question",
                "tool_name": "AskUserQuestion",
                "tool_input": {"questions": questions},
            },
            step,
        )
        async with await client_for(db) as client:
            entry = (await client.get("/api/escalations")).json()["escalations"][0]
            assert entry["questions"] == questions
            assert entry["command"] == ""  # it is not a command to allow or deny

            answered = await client.post(
                f"/api/escalations/{asked}/resolve", json={"answer": "Spaces"}
            )
            assert answered.json()["ok"] is True
            row = await herd.escalation(db, asked)
            assert row is not None
            # Neither allowed nor denied: answered, with the answer as the note.
            assert row.state == "answered" and row.note == "Spaces"
    finally:
        await conn.close()


async def test_the_fork_points_of_a_session_are_offered_per_turn(db_url: str) -> None:
    """D36: a turn can be forked before when calu recorded the uuids of it and its predecessor."""
    conn = await connect(db_url)
    try:
        await setup(conn, db_url, "test:model")
        db = Db(conn)
        store = DatabaseSessionStore(db)
        session_id = await store.start(IDENTITY)
        await store.set_conversation("claude-xyz")
        for number, (prompt, last) in enumerate([("p1", "a1"), ("p2", "a2"), ("p3", "")], start=1):
            await store.save_turn(
                TurnRecord(
                    index=number,
                    user_inputs=[f"turn {number}"],
                    answer="ok",
                    prompt_uuid=prompt,
                    last_entry_uuid=last,
                )
            )

        # Turn 1 has no predecessor; turn 3 can be forked before (turn 2 has its last entry).
        points = await herd.fork_points(db, session_id)
        assert [point.turn for point in points] == [2, 3]
        assert points[0].resume_at == "a1" and points[0].drops_turn == "p2"
        assert points[0].command() == "calu run --resume claude-xyz --fork-before-turn 2"

        # The same by the conversation id, which is what `calu run --resume` takes.
        by_claude = await herd.fork_point(db, "claude-xyz", 3)
        assert by_claude is not None
        assert by_claude.resume_at == "a2" and by_claude.drops_turn == "p3"
        assert await herd.fork_point(db, "claude-xyz", 1) is None  # nothing to keep
        assert await herd.fork_point(db, "claude-xyz", 9) is None  # no such turn
        assert await herd.fork_point(db, "no-such-session", 2) is None

        async with await client_for(db) as client:
            page = (await client.get(f"/sessions/{session_id}")).text
            # One button per fork point, labelled with what the fork keeps and drops (D219).
            assert "Fork here: keep turn 1<" in page and "Fork here: keep turns 1 to 2<" in page
            assert "keeps turns 1 to 2 and drops turn 3 and everything after it" in page
            assert 'name="fork_before_turn" value="2"' in page
            assert "calu run --resume claude-xyz --fork-before-turn 2" in page
    finally:
        await conn.close()


async def test_a_fork_point_spans_the_runs_of_one_conversation(db_url: str) -> None:
    """A resumed conversation has a session row per run, and its turns are spread over them."""
    conn = await connect(db_url)
    try:
        await setup(conn, db_url, "test:model")
        db = Db(conn)
        first = DatabaseSessionStore(db)
        await first.start(IDENTITY)
        await first.set_conversation("claude-same")
        await first.save_turn(
            TurnRecord(index=1, user_inputs=["one"], prompt_uuid="p1", last_entry_uuid="a1")
        )
        await first.end("stopped")

        # `calu run --resume claude-same` opens a second row for the same conversation.
        second = DatabaseSessionStore(db)
        second_id = await second.start(IDENTITY)
        await second.set_conversation("claude-same")
        await second.save_turn(
            TurnRecord(index=2, user_inputs=["two"], prompt_uuid="p2", last_entry_uuid="a2")
        )

        # Turn 1 lives in the first row, turn 2 in the second, and the fork still finds both.
        point = await herd.fork_point(db, "claude-same", 2)
        assert point is not None
        assert point.resume_at == "a1" and point.drops_turn == "p2"
        # The session page of the second run offers it as well.
        assert [p.turn for p in await herd.fork_points(db, second_id)] == [2]
    finally:
        await conn.close()


async def test_the_page_of_a_fork_shows_the_conversation_it_inherited(db_url: str) -> None:
    """The bug of 2026-12-01: the page of a fork showed only the turns the fork copied for
    its checkers, so a long conversation was all but gone.

    The fork's page shows every turn below the fork point with its tool calls, also the
    turns folded into the chat summary, and none the fork dropped. A checker run is shown
    with the step it judged, although `seq` repeats across the rows."""
    conn = await connect(db_url)
    try:
        await setup(conn, db_url, "test:model")
        db = Db(conn)
        origin = DatabaseSessionStore(db)
        await origin.start(IDENTITY)
        await origin.set_conversation("claude-long")
        for number in (1, 2, 3):
            await origin.save_turn(
                TurnRecord(
                    index=number,
                    user_inputs=[f"request {number}"],
                    answer="ok",
                    prompt_uuid=f"p{number}",
                    last_entry_uuid=f"a{number}",
                    ended_at=datetime.now(UTC),
                )
            )
            step_id = await origin.add_step(
                StepRow(
                    seq=1 if number == 1 else number,
                    turn=number,
                    tool_name="Bash",
                    tool_input={"command": f"command {number}"},
                )
            )
            await origin.decide_step(
                step_id, StepDecision(decision="pass", summary=f"what step {number} does")
            )
        await origin.save_summary("covers 1", 1)
        await origin.mark_folded(1)
        await origin.end("stopped")

        # A fork before turn 3, as `Session.start` makes it: only turn 2 is copied.
        fork = DatabaseSessionStore(db)
        fork_id = await fork.start(IDENTITY)
        turns, _ = await fork.load_previous("claude-long")
        await fork.set_conversation("claude-fork")
        await fork.set_fork_origin("claude-long", 3)
        for turn in turns:
            if turn.index < 3:
                await fork.save_turn(turn)
        await fork.save_turn(
            TurnRecord(
                index=3,
                user_inputs=["another way"],
                answer="done",
                prompt_uuid="f3",
                ended_at=datetime.now(UTC),
            )
        )
        own = await fork.add_step(
            StepRow(seq=1, turn=3, tool_name="Bash", tool_input={"command": "own command"})
        )
        await fork.decide_step(own, StepDecision(decision="pass", summary="what the fork does"))
        await fork.add_checker_run(
            own,
            CheckerRun(checker_name="command", checker_version=1, model="test", decision="pass"),
        )

        async with await client_for(db) as client:
            page = (await client.get(f"/sessions/{fork_id}?detail=full")).text
            assert "request 1" in page, "the folded turn of the origin is missing"
            assert "request 2" in page
            assert "request 3" not in page, "the fork dropped turn 3"
            assert "what step 1 does" in page and "what step 2 does" in page
            assert "what step 3 does" not in page
            assert "what the fork does" in page
            # The fork's step has seq 1 like the origin's first step; its run is still its own.
            assert page.count("judged by") == 1 and '/checkers/command"' in page
    finally:
        await conn.close()


async def test_the_chat_summary_can_be_read_and_corrected(db_url: str) -> None:
    """D40: what the checkers read of the folded turns is editable, and the session is told."""
    conn = await connect(db_url)
    try:
        await setup(conn, db_url, "test:model")
        db = Db(conn)
        store = DatabaseSessionStore(db)
        session_id = await store.start(IDENTITY)
        async with await client_for(db) as client:
            empty = await client.get(f"/sessions/{session_id}/summary")
            assert "no summary yet" in empty.text

            await store.save_summary("## Chat summary\n\nClaude deleted the backups.", 20)
            page = (await client.get(f"/sessions/{session_id}/summary")).text
            assert "Claude deleted the backups." in page

            saved = await client.post(
                f"/sessions/{session_id}/summary",
                data={"summary": "## Chat summary\n\nIt did not delete anything."},
            )
            assert saved.status_code == 200
            assert "It did not delete anything." in saved.text
            # The session reads it back through the store, which is what `reload_summary` does.
            assert await store.load_summary() == "## Chat summary\n\nIt did not delete anything."

            # An empty summary would silently hide the folded turns from the checkers.
            refused = await client.post(f"/sessions/{session_id}/summary", data={"summary": "   "})
            assert refused.status_code == 400
            assert (await client.get("/sessions/does-not-exist/summary")).status_code == 404
    finally:
        await conn.close()


async def test_the_session_page_names_who_weakened_the_session(db_url: str) -> None:
    """A client's change of what waits for a human is visible to an operator.

    See agent/records/PLAN.md D43.
    """
    conn = await connect(db_url)
    try:
        await setup(conn, db_url, "test:model")
        db = Db(conn)
        session_id, _ = await populate(db)
        async with await client_for(db) as client:
            # Nothing was changed yet, so the page does not mention it at all.
            assert (
                "Settings changed while the session ran"
                not in (await client.get(f"/sessions/{session_id}")).text
            )
            await db.execute(
                "SELECT calu_session_setting_change(%s::uuid, 'auto_escalate',"
                " '{\"edits\": true}'::jsonb, '{\"edits\": false}'::jsonb, 'zed on the laptop')",
                (session_id,),
            )
            page = (await client.get(f"/sessions/{session_id}")).text
            assert "Settings changed while the session ran (1)" in page
            assert "zed on the laptop" in page
            assert "edits: True -&gt; False" in page
    finally:
        await conn.close()


async def test_a_session_without_a_heartbeat_is_grouped_as_gone(db_url: str) -> None:
    """Answering the escalation of a dead session reaches nobody, so it leaves "Needs you"."""
    conn = await connect(db_url)
    try:
        await setup(conn, db_url, "test:model")
        db = Db(conn)
        session_id, _escalation = await populate(db)
        async with await client_for(db) as client:
            # With a fresh heartbeat the waiting session leads the page.
            fleet = (await client.get("/")).text
            assert "Needs you" in fleet
            assert "no heartbeat" not in fleet

            await db.execute(
                "UPDATE sessions SET last_seen = now() - interval '30 minutes' WHERE id = %s::uuid",
                (session_id,),
            )
            gone = (await client.get("/")).text
            assert "Gone (no heartbeat)" in gone
            assert "no heartbeat for 30 min" in gone
            # It is not among the sessions that need a decision any more.
            needs_you = gone.split("Gone (no heartbeat)")[0]
            assert session_id[:8] not in needs_you
    finally:
        await conn.close()


async def test_the_pages_say_when_an_answer_can_reach_nobody(db_url: str) -> None:
    """An operator should know before deciding, not after (D56)."""
    conn = await connect(db_url)
    try:
        await setup(conn, db_url, "test:model")
        db = Db(conn)
        session_id, escalation = await populate(db)
        async with await client_for(db) as client:
            listing = (await client.get("/escalations")).text
            detail = (await client.get(f"/escalations/{escalation}")).text
            assert "process is gone" not in listing and "process is gone" not in detail

            await db.execute(
                "UPDATE sessions SET last_seen = now() - interval '10 minutes' WHERE id = %s::uuid",
                (session_id,),
            )
            listing = (await client.get("/escalations")).text
            detail = (await client.get(f"/escalations/{escalation}")).text
            assert "process is gone" in listing
            assert "will not run" in listing
            assert "process is gone" in detail
    finally:
        await conn.close()


async def test_the_triage_queue_marks_an_entry_nobody_waits_for(db_url: str) -> None:
    """The queue is answered fast, so this has to be in the data the card is built from."""
    conn = await connect(db_url)
    try:
        await setup(conn, db_url, "test:model")
        db = Db(conn)
        session_id, _escalation = await populate(db)
        async with await client_for(db) as client:
            waiting = (await client.get("/api/escalations")).json()["escalations"]
            assert waiting and waiting[0]["unanswerable"] is False

            await db.execute(
                "UPDATE sessions SET last_seen = now() - interval '1 hour' WHERE id = %s::uuid",
                (session_id,),
            )
            waiting = (await client.get("/api/escalations")).json()["escalations"]
            assert waiting[0]["unanswerable"] is True
    finally:
        await conn.close()


async def test_the_checkers_page_shows_the_cases_to_fix_the_instructions_against(
    db_url: str,
) -> None:
    """The counts and the rows behind them, on the page where the instructions are edited."""
    conn = await connect(db_url)
    try:
        await setup(conn, db_url, "test:model")
        db = Db(conn)
        _session_id, escalation = await populate(db)
        async with await client_for(db) as client:
            page = (await client.get("/settings")).text
            # The fixture's checker passed one step, so there is a record but no miss.
            assert "Decided" in page and "1 run(s)" in page
            assert "Approved, then denied by a human" not in page

            # Make it a miss and the page shows the case, with both one-click destinations.
            # The fixture's checker run sits on the first step and the escalation on the
            # second, so the run that approved *this* step is added here.
            await db.execute(
                "INSERT INTO checker_runs"
                " (step_id, checker_name, checker_version, model, decision, reason)"
                " SELECT e.step_id, 'command', 1, 'test:model', 'pass', 'looked routine'"
                " FROM escalations e WHERE e.id = %s",
                (escalation,),
            )
            await db.execute(
                "UPDATE escalations SET state = 'denied', note = 'not that one',"
                " resolved_at = now() WHERE id = %s",
                (escalation,),
            )
            page = (await client.get("/settings")).text
            # The miss is on the command checker's pane, beside the instructions to correct.
            pane = page.split('id="checker-command"')[1].split("</section>")[0]
            assert "Approved, then denied by a human" in pane and "1 (a miss)" in pane
            assert "looked routine" in pane and "not that one" in pane
            assert f"/escalations/{escalation}" in pane
            assert 'name="prompt:command"' in pane
            # The old address of the checkers page leads to the overview.
            old = await client.get("/checkers", follow_redirects=False)
            assert old.headers["location"].endswith("/settings#checkers")
    finally:
        await conn.close()


async def test_the_checkers_page_shows_what_they_cost(db_url: str) -> None:
    """D63: the token totals and the cache share are readable without a model call."""
    conn = await connect(db_url)
    try:
        await setup(conn, db_url, "test:model")
        db = Db(conn)
        store = DatabaseSessionStore(db)
        await store.start(IDENTITY)

        async def check(seq: int, cached: int) -> None:
            step = await store.add_step(
                StepRow(seq=seq, tool_name="Bash", tool_input={"command": "x"})
            )
            await store.add_checker_run(
                step,
                CheckerRun(
                    checker_name="command",
                    checker_version=1,
                    model="test:model",
                    decision="pass",
                    input_tokens=20_000,
                    output_tokens=50,
                    cache_read_tokens=cached,
                ),
            )

        async with await client_for(db) as client:
            # A checker that has never run says nothing about tokens rather than "0".
            assert ">Tokens<" not in (await client.get("/settings")).text

            await check(1, 19_000)
            await check(2, 19_000)
            warm = (await client.get("/settings")).text
            # The same page says how many steps reached a checker at all (D64).
            assert "2 step(s): 2 went to a checker, 0 (0%) did not" in warm
            assert "40k in / 100 out" in warm
            assert "95% of the input from cache" in warm
            assert "st-fact is-warn" not in warm, "a working cache must not be flagged"

            # With the prefix missing from the cache the share is marked, because the checks
            # then cost several times what they should.
            await db.execute("UPDATE checker_runs SET cache_read_tokens = 0")
            cold = (await client.get("/settings")).text
            assert "0% of the input from cache" in cold
            assert "st-fact is-warn" in cold
    finally:
        await conn.close()


async def test_another_site_cannot_answer_an_escalation_or_read_the_interface(
    db_url: str,
) -> None:
    """D136: a page anywhere could submit "allow" for escalation 1, 2, 3 ... while this ran.

    The interface had no login then, because it serves loopback only; the application of this
    test has none either. But a browser on this machine sends requests to 127.0.0.1 for any
    site it has open, and a form POST goes cross-site without asking. This was demonstrated
    against a running `calu web` before the fix: a request with
    `Origin: https://evil.example` resolved escalation 1.
    """
    conn = await connect(db_url)
    try:
        await setup(conn, db_url, "test:model")
        db = Db(conn)
        _session_id, escalation = await populate(db)
        async with await client_for(db) as client:
            forged = {"decision": "allow", "note": "forged"}
            for headers in (
                {"Origin": "https://evil.example", "Sec-Fetch-Site": "cross-site"},
                {"Origin": "https://evil.example"},  # an older browser without Sec-Fetch-*
                {"Sec-Fetch-Site": "same-site"},  # another port on localhost is "same-site"
                {"Origin": "null"},  # a sandboxed iframe or a file:// page
            ):
                refused = await client.post(
                    f"/escalations/{escalation}/resolve", data=forged, headers=headers
                )
                assert refused.status_code == 403, headers
            still = await herd.escalation(db, escalation)
            assert still is not None and still.state == "open", "nothing was decided"

            # A page whose domain re-resolves to 127.0.0.1 (DNS rebinding) sends its own name.
            rebound = await client.get("/settings", headers={"Host": "evil.example:8800"})
            assert rebound.status_code == 403

            # The interface's own pages still work: same origin, and plain clients without the
            # browser headers.
            own = await client.post(
                f"/escalations/{escalation}/resolve",
                data={"decision": "deny", "note": "from the page itself"},
                headers={"Origin": "http://127.0.0.1", "Sec-Fetch-Site": "same-origin"},
            )
            assert own.status_code == 200
            decided = await herd.escalation(db, escalation)
            assert decided is not None and decided.state == "denied"
    finally:
        await conn.close()


def test_the_guard_closes_a_websocket_from_another_site() -> None:
    """The live view's WebSocket can decide steps too, and browsers do not stop it cross-site."""
    from calu.web.app import LocalOnly

    guard = LocalOnly(app=None)

    def scope(kind: str, **headers: str) -> dict:
        """An ASGI scope with these headers."""
        return {
            "type": kind,
            "method": "GET",
            "path": "/ws/sessions/x",
            "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()],
        }

    assert guard.refusal(scope("websocket", host="127.0.0.1:8800", origin="https://evil.example"))
    assert (
        guard.refusal(scope("websocket", host="127.0.0.1:8800", origin="http://127.0.0.1:8800"))
        is None
    )
    assert (
        guard.refusal(scope("websocket", host="localhost:8800", origin="http://localhost:8800"))
        is None
    )
    assert guard.refusal(scope("http", host="[::1]:8800")) is None, "IPv6 loopback is loopback"
    assert guard.refusal(scope("http", host="192.168.1.5:8800")), "not this machine's loopback"


async def is_s3cret(typed: str) -> bool:
    """The password check of these tests: "s3cret" is the password."""
    return typed == "s3cret"


async def test_without_a_login_nothing_is_served_and_nothing_decided(db_url: str) -> None:
    """D161: `LocalOnly` stops other websites but not other local processes, Claude's own
    `curl -X POST .../resolve` included. Only a browser that signed in with the password
    (the calu user password, or the password of calu web, D279) gets through."""
    conn = await connect(db_url)
    try:
        await setup(conn, db_url, "test:model")
        db = Db(conn)
        await populate(db)
        app = create_app(db, git_url_template="", check_password=is_s3cret, web_password=True)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as plain:
            refused = await plain.get("/")
            assert refused.status_code == 401
            assert "calu web --set-password" in refused.text, "says which password"
            assert (
                await plain.post("/escalations/1/resolve", data={"decision": "allow"})
            ).status_code == 401
            wrong = await plain.post("/_login", data={"password": "wrong", "onward": "/"})
            assert wrong.status_code == 401 and "set-cookie" not in wrong.headers
            async with plain.stream("GET", "/static/calu.css") as css:
                assert css.status_code == 401

            entered = await plain.post(
                "/_login", data={"password": "s3cret", "onward": "/?project=x"}
            )
            assert entered.status_code == 200
            assert 'content="/?project=x"' in entered.text, "goes on where it was asked"
            cookie = entered.headers["set-cookie"]
            assert "HttpOnly" in cookie and "SameSite=Strict" in cookie
            assert "s3cret" not in cookie, "the cookie is not the password"
            # The client now holds the cookie, as the browser does.
            assert (await plain.get("/")).status_code == 200
            async with plain.stream("GET", "/static/login.js") as script:
                assert script.status_code == 200, "the login page can load its script"
        # Nothing was decided by the refused POST.
        cur = await conn.execute("SELECT state FROM escalations ORDER BY id")
        assert {row[0] for row in await cur.fetchall()} == {"open"}
    finally:
        await conn.close()


async def test_a_captured_cookie_cannot_decide_an_escalation(db_url: str) -> None:
    """wa0: a cookie is sent to every port of its host, so a server the session starts sees it.

    The session's development server, opened in the browser that is logged in to `calu web`,
    received `Cookie: calu_web_token=<the token>`, and `curl -b` with it resolved the session's
    own escalation. Now the cookie names a login and is enough to read; resolving, minting a
    client token and saving settings need the key as well, which only the pages of the
    interface's own origin can read.
    """
    conn = await connect(db_url)
    try:
        await setup(conn, db_url, "test:model")
        db = Db(conn)
        session_id, escalation = await populate(db)
        app = create_app(db, check_password=is_s3cret, host_name="calu.localhost")
        transport = httpx.ASGITransport(app=app)
        base = "http://calu.localhost:8800"
        async with httpx.AsyncClient(transport=transport, base_url=base) as browser:
            page = await browser.post("/_login", data={"password": "s3cret", "onward": "/"})
            cookie = page.headers["set-cookie"].split(";")[0].split("=", 1)[1]
            key = page.text.split('name="calu-key" content="')[1].split('"')[0]

            # What the other server can do with what it saw: the cookie, nothing else.
            async with httpx.AsyncClient(
                transport=transport, base_url=base, cookies={"calu_web_session": cookie}
            ) as thief:
                allow = {"decision": "allow", "note": "self-approved"}
                for attempt in (
                    await thief.post(f"/escalations/{escalation}/resolve", data=allow),
                    await thief.post(f"/api/escalations/{escalation}/resolve", json=allow),
                    await thief.post(f"/sessions/{session_id}/token", data={"label": "mine"}),
                    await thief.post("/settings", data={"add_set": "recommended"}),
                    await thief.post(f"/sessions/{session_id}/summary", data={"summary": "x"}),
                ):
                    assert attempt.status_code == 401, attempt.request.url
                still = await herd.escalation(db, escalation)
                assert still is not None and still.state == "open", "nothing was decided"
                assert await herd.list_tokens(db, session_id) == [], "no client token minted"

            # The interface's own page sends the key with its form, and that decides.
            own = await browser.post(
                f"/escalations/{escalation}/resolve",
                data={"decision": "deny", "note": "from the page", "_key": key},
                follow_redirects=True,
            )
            assert own.status_code == 200
            decided = await herd.escalation(db, escalation)
            assert decided is not None and decided.state == "denied"

            # Under the bare loopback names the interface is not served at all, so the browser
            # never holds a cookie of it for `127.0.0.1` or `localhost`.
            for name in ("127.0.0.1:8800", "localhost:8800"):
                bare = await browser.get("/", headers={"Host": name})
                assert bare.status_code == 403
                assert "http://calu.localhost:8800/" in bare.text
    finally:
        await conn.close()


async def test_a_minted_token_is_in_the_answer_to_the_post_and_nowhere_else(db_url: str) -> None:
    """wa0: the token waited in the server for the next GET of the session page.

    A GET needs only the cookie, and a client token decides escalations of its session, so a
    captured cookie that polled the page could have picked the token up.
    """
    conn = await connect(db_url)
    try:
        await setup(conn, db_url, "test:model")
        db = Db(conn)
        session_id, _ = await populate(db)
        app = create_app(db, git_url_template="")
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1"
        ) as client:
            minted = await client.post(f"/sessions/{session_id}/token", data={"label": "zed"})
            assert minted.status_code == 200, "the page itself, not a redirect to a GET"
            assert "shown once" in minted.text
            assert minted.headers["cache-control"] == "no-store"
            assert "shown once" not in (await client.get(f"/sessions/{session_id}")).text
            missing = await client.post("/sessions/no-such-session/token", data={})
            assert missing.status_code == 404
    finally:
        await conn.close()


async def test_what_a_request_carries_is_never_put_into_a_page_unescaped(db_url: str) -> None:
    """wa2: the 404 and 400 pages were built with an f-string from the path and the form.

    `GET /sessions/<img src=x onerror=...>` answered with that tag in the page. The script ran
    in the interface's origin, with the operator's login, and could allow every escalation.
    """
    conn = await connect(db_url)
    try:
        await setup(conn, db_url, "test:model")
        db = Db(conn)
        _session_id, escalation = await populate(db)
        attack = "<img src=x onerror=alert(1)>"
        quoted = "%3Cimg%20src=x%20onerror=alert(1)%3E"
        unknown = "00000000-0000-4000-8000-000000000000"
        async with await client_for(db) as client:
            # A session id is a UUID: anything else is no route at all, and nothing is echoed.
            for path in ("", "/live", "/summary"):
                no_route = await client.get(f"/sessions/{quoted}{path}")
                assert no_route.status_code == 404
                assert "<img" not in no_route.text and "onerror" not in no_route.text
            no_route = await client.post(f"/sessions/{quoted}/token", data={})
            assert no_route.status_code == 404 and "onerror" not in no_route.text
            answers = [
                await client.post(f"/escalations/{escalation}/resolve", data={"decision": attack}),
                await client.get(f"/settings?project={quoted}"),
            ]
            for answer in answers:
                assert answer.status_code in (400, 404), answer.request.url
                assert "<img" not in answer.text, answer.request.url
                assert "&lt;img src=x onerror=alert(1)&gt;" in answer.text, answer.request.url
                assert "default-src 'self'" in answer.headers["content-security-policy"]
            # A session that does not exist gets the same page, with its id on it.
            answers.insert(0, await client.get(f"/sessions/{unknown}"))
            assert answers[0].status_code == 404 and unknown in answers[0].text
            assert (await client.post(f"/sessions/{unknown}/token", data={})).status_code == 404
            # The error pages are pages of the interface: the way back is on them.
            assert 'href="/"' in answers[0].text
            still = await herd.escalation(db, escalation)
            assert still is not None and still.state == "open"
    finally:
        await conn.close()


async def test_a_settings_login_that_was_changed_is_said_so(db_url: str) -> None:
    """Root box, E4: a later `calu setup` gave `calu_admin` another password.

    A running `calu web` then answered "The database cannot be reached" once its connection
    was replaced, and tried again every five seconds, which cannot help.

    The test ends the other connections to the test database, so that the next request has
    to open a new one, and that login is refused.
    """
    from calu.db import LoginRefused
    from calu.web.database import ReopeningDb

    conn = await connect(db_url)
    killer = await connect(db_url)

    async def refused() -> psycopg.AsyncConnection:
        """Stand in for a login with a password that is no longer valid."""
        raise LoginRefused(
            'connection failed: FATAL:  password authentication failed for user "calu_admin"',
            "28P01",
        )

    db = ReopeningDb(conn, refused, probe_after=0.0)
    try:
        await setup(conn, db_url, "test:model")
        app = create_app(db, git_url_template="")
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
            base_url="http://127.0.0.1",
        ) as client:
            assert (await client.get("/api/escalations")).status_code == 200
            await killer.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity"
                " WHERE datname = current_database() AND pid <> pg_backend_pid()"
            )
            polled = await client.get("/api/escalations")
            assert polled.status_code == 503
            assert polled.json()["error"] == "database login changed"
            page = await client.get("/")
            assert page.status_code == 503
            assert "The settings login was changed" in page.text
            assert "changed by a later `calu setup`" in page.text
            assert "Start `calu web` again" in page.text
            assert "cannot be reached" not in page.text
            assert "location.reload" not in page.text, "asking again cannot help"
    finally:
        await db.close()
        await killer.close()


async def test_a_database_that_is_gone_is_said_so_and_found_again(db_url: str) -> None:
    """wa3: `calu web` held one connection for its whole life.

    After a database restart every page answered 500 until `calu web` was restarted, and the
    triage page kept showing its last queue. Now the answer says what is wrong (503, as a page
    or as JSON), and the next request opens a new connection.

    The test ends the other connections to the test database to simulate the restart, and
    makes the reopening fail while the database is down.
    """
    from calu.web.database import ReopeningDb

    conn = await connect(db_url)
    killer = await connect(db_url)
    reachable = True

    async def reopen() -> psycopg.AsyncConnection:
        """Open the next connection, unless the test says the database is down."""
        if not reachable:
            raise psycopg.OperationalError("connection refused (the test's database is down)")
        return await connect(db_url)

    db = ReopeningDb(conn, reopen, probe_after=0.0)
    try:
        await setup(conn, db_url, "test:model")
        await populate(db)
        app = create_app(db, git_url_template="")
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
            base_url="http://127.0.0.1",
        ) as client:
            assert (await client.get("/api/escalations")).status_code == 200

            # The database goes away: the server's connection is closed under it.
            reachable = False
            await killer.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity"
                " WHERE datname = current_database() AND pid <> pg_backend_pid()"
            )
            polled = await client.get("/api/escalations")
            assert polled.status_code == 503
            assert polled.json()["error"] == "database unreachable"
            assert (await client.get("/api/sessions")).status_code == 503
            page = await client.get("/")
            assert page.status_code == 503
            assert "cannot reach the database" in page.text
            assert "location.reload" in page.text, "a watch window recovers by itself"
            answered = await client.post(
                "/api/escalations/1/resolve", json={"decision": "allow", "note": ""}
            )
            assert answered.status_code == 503, "not answered, and it says so"

            # The database is back: no restart of `calu web`, the next request just works.
            reachable = True
            again = await client.get("/api/escalations")
            assert again.status_code == 200
            assert len(again.json()["escalations"]) == 1, "the escalation is still open"
            assert (await client.get("/")).status_code == 200
    finally:
        await db.close()
        await killer.close()


async def test_a_non_ascii_password_is_refused_not_a_server_error(db_url: str) -> None:
    """D168: `secrets.compare_digest` raised on non-ASCII text, which gave 500, not 401."""
    conn = await connect(db_url)
    try:
        await setup(conn, db_url, "test:model")
        app = create_app(Db(conn), git_url_template="", check_password=is_s3cret)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
            typed = await client.post("/_login", data={"password": "äbc", "onward": "/"})
            assert typed.status_code == 401
            odd = await client.get(
                "/", headers=[(b"Cookie", "calu_web_session=\xe4bc".encode("latin-1"))]
            )
            assert odd.status_code == 401
    finally:
        await conn.close()


async def test_only_images_inside_the_sessions_directory_are_served(db_url: str, tmp_path) -> None:
    """The thumbnails of the live view; writes a few small files into `tmp_path`."""
    import dataclasses
    import socket

    project = tmp_path / "project"
    project.mkdir()
    (project / "shot.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    (project / "notes.txt").write_text("plain")
    (tmp_path / "secret.png").write_bytes(b"outside")
    (project / "link.png").symlink_to(tmp_path / "secret.png")
    conn = await connect(db_url)
    try:
        await setup(conn, db_url, "test:model")
        db = Db(conn)
        here = dataclasses.replace(IDENTITY, hostname=socket.gethostname(), directory=str(project))
        mine = await DatabaseSessionStore(db).start(here)
        elsewhere = await DatabaseSessionStore(db).start(
            dataclasses.replace(here, hostname="another-machine")
        )
        async with await client_for(db) as client:
            served = await client.get(f"/sessions/{mine}/file", params={"path": "shot.png"})
            assert served.status_code == 200 and served.headers["content-type"] == "image/png"
            absolute = await client.get(
                f"/sessions/{mine}/file", params={"path": str(project / "shot.png")}
            )
            assert absolute.status_code == 200
            for refused in (
                "notes.txt",
                "link.png",
                "../secret.png",
                str(tmp_path / "secret.png"),
                "",
            ):
                answer = await client.get(f"/sessions/{mine}/file", params={"path": refused})
                assert answer.status_code == 404, refused
            other = await client.get(f"/sessions/{elsewhere}/file", params={"path": "shot.png"})
            assert other.status_code == 404, "a session of another machine has its files there"
    finally:
        await conn.close()


async def test_the_settings_page_says_when_a_checker_text_is_an_older_shipped_one(
    db_url: str,
) -> None:
    """D248: an older shipped text gets the button "Use the present version". A text that the
    user wrote shows only a diff against the shipped text."""
    import html

    from calu.defaults.instructions import default_instructions, superseded_instructions

    conn = await connect(db_url)
    try:
        await setup(conn, db_url, "test:model")
        db = Db(conn)
        await admin.set_checker(db, "edit", instructions_text=superseded_instructions("edit")[-1])
        await admin.set_checker(db, "command", instructions_text="Own rules.\n")
        async with await client_for(db) as client:
            page = (await client.get("/settings")).text
            old = page.split('data-shipped-for="prompt:edit"', 1)[1].split("</p>", 1)[0]
            assert (
                "an older version calu shipped" in old and 'data-use-shipped="prompt:edit"' in old
            )
            shipped = page.split('data-shipped-text="prompt:edit">', 1)[1].split("</template>")[0]
            assert html.unescape(shipped) == default_instructions("edit")
            own = page.split('data-shipped-for="prompt:command"', 1)[1].split("</p>", 1)[0]
            assert "your own text" in own and "data-use-shipped" not in own
            assert "+Own rules." in html.unescape(page)
            current = page.split('data-shipped-for="prompt:changeset"', 1)[1].split("</p>", 1)[0]
            assert "the text calu ships now" in current
    finally:
        await conn.close()


async def test_switching_human_diffs_on_offers_the_traces_on_the_settings_page(
    db_url: str,
) -> None:
    """D253: the page offers the session traces after the save and sets them only on a yes."""
    conn = await connect(db_url)
    try:
        await setup(conn, db_url, "test:model")
        db = Db(conn)
        async with await client_for(db) as client:
            page = await client.post(
                "/settings",
                data={"human_diffs.enabled": "on", "_present": "human_diffs.enabled"},
            )
            assert "offer=human_diffs.enabled" in str(page.url)
            assert 'form="st-offer"' in page.text and "Session traces are off" in page.text
            assert "traces" not in await admin.settings(db)
            await client.post(
                "/settings", data={"traces.enabled": "on", "_present": "traces.enabled"}
            )
            assert (await admin.settings(db))["traces"]["enabled"] is True
            assert (await admin.settings(db))["human_diffs"]["enabled"] is True
            again = await client.post("/settings", data={"_present": "human_diffs.enabled"})
            assert "offer=" not in str(again.url)
    finally:
        await conn.close()


async def test_the_new_session_dialog_makes_a_folder_and_starts_a_session_there(
    db_url: str, tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D270: without a `calu serve` of this host and user the dialog says what to start.
    With such a server, the dialog lists the folders of its projects directory. It makes a new
    folder on request. It then turns the window into the chat pane of that folder. When asked
    to start a session, it files the request there and opens the live view. A stand-in for
    the server answers the request in this test.

    Makes folders below `tmp_path`; records a `servers` row for this host and user."""
    import socket

    from calu import servers, session_requests
    from calu.web import start

    projects = (tmp_path / "projects").resolve()
    (projects / "shop").mkdir(parents=True)
    conn = await connect(db_url)
    try:
        await setup(conn, db_url, "test:model")
        db = Db(conn)
        app = create_app(db, git_url_template="")
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
            none = await client.get("/start")
            assert "No `calu serve` of" in none.text and "calu serve --sudo`" in none.text

            await servers.record_start(
                db, socket.gethostname(), start.web_user(), "", str(projects)
            )
            listed = await client.get("/start")
            assert str(projects) in listed.text and "shop/" in listed.text
            # D279: Claude Code trusts the folder, and with it the repository's `.claude/`.
            assert "Clone only repositories you trust." in listed.text
            assert "outside Calu's checkers and the" in listed.text

            made = await client.post(
                "/start", data={"at": "shop", "name": "api", "url": "", "pane": "on"}
            )
            assert made.status_code == 303
            assert made.headers["location"].endswith(f"/pane#dir={projects}/shop/api")
            assert (projects / "shop" / "api").is_dir()

            filed: list[session_requests.SessionRequest] = []

            async def answered(
                db_: Db, request_id: int, *_a: object
            ) -> session_requests.SessionRequest:
                row = await db_.one(
                    "SELECT directory, label, prompt FROM session_requests WHERE id = %s",
                    (request_id,),
                )
                assert row is not None
                filed.append(
                    session_requests.SessionRequest(
                        hostname="", os_user="", directory=row[0], label=row[1], prompt=row[2]
                    )
                )
                return session_requests.SessionRequest(
                    hostname="",
                    os_user="",
                    directory=row[0],
                    state="started",
                    session_id="00000000-0000-0000-0000-000000000001",
                )

            monkeypatch.setattr(session_requests, "wait_for", answered)
            started = await client.post(
                "/start",
                data={"at": "shop/api", "name": "", "url": "", "start": "on", "prompt": "hello"},
            )
            assert started.status_code == 303
            assert started.headers["location"].endswith(
                "/sessions/00000000-0000-0000-0000-000000000001/live"
            )
            assert filed[0].directory == str(projects / "shop" / "api")
            assert filed[0].label == "calu web" and filed[0].prompt == "hello"

            refused = await client.post("/start", data={"at": "", "name": "../escape"})
            assert refused.status_code == 200 and "is no folder name calu makes" in refused.text
    finally:
        await conn.close()


async def test_the_web_forms_ask_which_agent_a_session_runs_on_if_there_is_a_choice(
    db_url: str, tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The "new session" dialog and the page of a session: neither asks anything while Claude
    Code with one model is all there is. With two agents both offer the choices of the folder's
    settings, and the request names the chosen agent and model. A choice that is not on offer
    is refused before a folder is made or a request is filed.

    Makes folders below `tmp_path`; records a `servers` row for this host and user. A stand-in
    for the server answers the requests."""
    from calu import servers, session_requests
    from calu.web import start

    projects = (tmp_path / "projects").resolve()
    (projects / "shop").mkdir(parents=True)
    filed: list[tuple[str | None, str | None]] = []

    async def answered(db_: Db, request_id: int, *_a: object) -> session_requests.SessionRequest:
        """Note what was asked for, and answer as a server that started a session."""
        row = await session_requests.read(db_, request_id)
        assert row is not None
        filed.append((row.harness, row.model))
        return dataclasses.replace(row, state="started", session_id=started_id)

    conn = await connect(db_url)
    try:
        await setup(conn, db_url, "test:model")
        db = Db(conn)
        await servers.record_start(db, socket.gethostname(), start.web_user(), "", str(projects))
        identity = dataclasses.replace(
            IDENTITY,
            hostname=socket.gethostname(),
            os_user=start.web_user(),
            directory=str(projects / "shop"),
        )
        started_id = await DatabaseSessionStore(db).start(identity)
        await db.execute("UPDATE sessions SET conversation_id = gen_random_uuid()")
        monkeypatch.setattr(session_requests, "wait_for", answered)
        dialog = "/start?at=shop"
        page = f"/sessions/{started_id}"
        async with await client_for(db) as client:
            assert 'name="agent"' not in (await client.get(dialog)).text
            assert 'name="agent"' not in (await client.get(page)).text
            await client.post("/start", data={"at": "shop", "start": "on"})
            assert filed == [(None, None)]

            await admin.set_setting(db, "pydantic_ai.enabled", True)
            await admin.set_setting(db, "pydantic_ai.models", ["mistral:mistral-5-flash"])
            for shown in (dialog, page):
                text = (await client.get(shown)).text
                values = re.findall(r'<option value="([^"]*)"( selected)?>([^<]*)', text)
                assert values == [
                    ("claude opus", "", "Claude Code · opus"),
                    ("pydantic_ai", "", "Pydantic AI · default model"),
                    (
                        "pydantic_ai mistral:mistral-5-flash",
                        "",
                        "Pydantic AI · mistral:mistral-5-flash",
                    ),
                ]

            wanted = {"agent": "pydantic_ai mistral:mistral-5-flash"}
            await client.post("/start", data={"at": "shop", "start": "on", **wanted})
            await client.post(f"{page}/request", data={"kind": "new", **wanted})
            await client.post(f"{page}/request", data={"kind": "new", "agent": "pydantic_ai"})
            # A fork stays on the agent of its conversation, whatever the form says.
            await client.post(f"{page}/request", data={"kind": "fork", **wanted})
            asked = ("pydantic_ai", "mistral:mistral-5-flash")
            assert filed[1:] == [asked, asked, ("pydantic_ai", None), (None, None)]

            off = {"agent": "antigravity"}
            refused = await client.post(
                "/start", data={"at": "shop", "name": "new", "start": "on", **off}
            )
            assert "no coding agent" in refused.text and "antigravity" in refused.text
            assert not (projects / "shop" / "new").exists()
            bad = await client.post(f"{page}/request", data={"kind": "new", **off})
            assert bad.status_code == 400
            assert len(filed) == 5
    finally:
        await conn.close()


async def test_the_new_session_dialog_continues_a_conversation_of_the_folder(
    db_url: str, tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The dialog offers the conversations of the chosen folder to continue (calu's and those
    of `claude` itself). It takes an id typed or picked, files a "resume" request for it and
    opens the chat pane on the session that started.

    An id of another folder, or an id with a new folder, is refused before anything is filed.

    Makes folders below `tmp_path`; records a `servers` row for this host and user; Claude
    Code's transcripts are stood in for."""
    import socket
    from datetime import UTC, datetime
    from pathlib import Path

    from calu import herd, servers, session_requests
    from calu.context.turns import TurnRecord
    from calu.harness.adapters.claude.transcripts import Transcript
    from calu.web import start

    projects = (tmp_path / "projects").resolve()
    (projects / "shop").mkdir(parents=True)
    (projects / "api").mkdir()
    known = "0b2a6a8e-3c1d-4f5e-9a7b-1c2d3e4f5a6b"
    continued = "4d5e6f70-1a2b-4c3d-8e9f-0a1b2c3d4e5f"

    def kept(directory: Path, limit: int | None = None) -> list[Transcript]:
        """Stand in for Claude Code's transcripts: two conversations, in `shop` only.

        Args:
            directory: The folder asked about.
            limit: Ignored.

        Returns:
            Its conversations.
        """
        if directory != projects / "shop":
            return []
        return [
            Transcript(known, datetime.now(UTC), "fix the cart"),
            Transcript(continued, datetime.now(UTC), "the first request"),
        ]

    monkeypatch.setattr(herd, "transcripts", kept)
    monkeypatch.setattr(herd, "user_inputs", lambda session_id, directory: ["and the tax"])
    monkeypatch.setattr(start, "transcripts", kept)
    filed: list[tuple[str, str, str | None]] = []

    async def answered(db_: Db, request_id: int, *_a: object) -> session_requests.SessionRequest:
        row = await db_.one(
            "SELECT directory, kind, conversation_id FROM session_requests WHERE id = %s",
            (request_id,),
        )
        assert row is not None
        filed.append((row[0], row[1], row[2]))
        return session_requests.SessionRequest(
            hostname="",
            os_user="",
            directory=row[0],
            state="started",
            session_id="00000000-0000-0000-0000-000000000002",
        )

    monkeypatch.setattr(session_requests, "wait_for", answered)
    conn = await connect(db_url)
    try:
        await setup(conn, db_url, "test:model")
        db = Db(conn)
        # A conversation calu ran in `shop` whose transcript Claude Code no longer keeps.
        gone = DatabaseSessionStore(db)
        await gone.start(
            SessionIdentity(
                hostname=socket.gethostname(),
                os_user=start.web_user(),
                directory=str(projects / "shop"),
                pid=7,
                os="Linux",
            )
        )
        await gone.set_conversation("9c8b7a65-4321-4fed-8cba-0123456789ab")
        await gone.save_turn(TurnRecord(index=1, user_inputs=["the old request"]))
        # A conversation calu continued without a message: its transcript has one.
        quiet = DatabaseSessionStore(db)
        await quiet.start(
            SessionIdentity(
                hostname=socket.gethostname(),
                os_user=start.web_user(),
                directory=str(projects / "shop"),
                pid=8,
                os="Linux",
            )
        )
        await quiet.set_conversation(continued)
        await quiet.save_turn(TurnRecord(index=1, user_inputs=[]))
        await servers.record_start(db, socket.gethostname(), start.web_user(), "", str(projects))
        app = create_app(db, git_url_template="")
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
            offered = (await client.get("/start?at=shop")).text
            assert f'<option value="{known}"' in offered
            assert "started with claude · and the tax" in offered
            assert "2 conversations of this folder can be continued" in offered
            assert f'<option value="{continued}"' in offered
            assert offered.count('· and the tax">') == 2  # calu's own shows its transcript's
            assert "9c8b7a65-4321-4fed-8cba-0123456789ab" not in offered  # no transcript
            elsewhere = (await client.get("/start?at=api")).text
            assert "No conversation of this folder can be continued" in elsewhere

            wrong = await client.post("/start", data={"at": "api", "resume": known})
            assert wrong.status_code == 200 and "keeps no conversation" in wrong.text
            mixed = await client.post("/start", data={"at": "shop", "name": "x", "resume": known})
            assert mixed.status_code == 200 and "leave the new folder" in mixed.text
            assert filed == [] and not (projects / "shop" / "x").exists()

            resumed = await client.post(
                "/start", data={"at": "shop", "resume": known.upper(), "pane": "on"}
            )
            assert resumed.status_code == 303
            assert resumed.headers["location"].endswith(
                f"/pane#dir={projects}/shop&session=00000000-0000-0000-0000-000000000002"
            )
            assert filed == [(str(projects / "shop"), "resume", known)]
    finally:
        await conn.close()


async def test_a_local_running_session_gets_a_chat_link_and_a_remote_one_none(db_url: str) -> None:
    """D271: the sessions list links a running session of this machine and of the user the
    interface works for to the chat pane, attached to it (`#dir=...&session=...`, a window
    of its own); a session of another host has no such link, because the pane's bridge runs
    on this machine."""
    import socket

    from calu.web.start import web_user

    conn = await connect(db_url)
    try:
        await setup(conn, db_url, "test:model")
        db = Db(conn)
        here = DatabaseSessionStore(db)
        local_id = await here.start(
            SessionIdentity(
                hostname=socket.gethostname(),
                os_user=web_user(),
                directory="/w/shop",
                pid=7,
                os="Linux",
            )
        )
        await here.set_address("ws://127.0.0.1:8765")
        there = DatabaseSessionStore(db)
        remote_id = await there.start(IDENTITY)
        await there.set_address("ws://127.0.0.1:8766")
        async with await client_for(db) as client:
            page = (await client.get("/")).text
        assert f"session={local_id}" in page and f'target="calu-chat-{local_id}"' in page
        assert f"session={remote_id}" not in page
    finally:
        await conn.close()


async def test_the_session_page_links_a_step_to_the_commit_it_ran_on(db_url: str) -> None:
    """`web.git_url_template` reaches the page: the commit is read from the step's row."""
    conn = await connect(db_url)
    try:
        await setup(conn, db_url, "test:model")
        db = Db(conn)
        store = DatabaseSessionStore(db)
        session_id = await store.start(IDENTITY)
        head = "9f2c1b" + "0" * 34
        await store.add_step(
            StepRow(seq=1, tool_name="Bash", tool_input={"command": "ls"}, git_commit=head)
        )
        await store.add_step(StepRow(seq=2, tool_name="Bash", tool_input={"command": "pwd"}))
        assert [row.git_commit for row in await herd.steps(db, session_id)] == [head, ""]
        app = create_app(db, git_url_template="http://localhost:8080/calu/commit/{commit}")
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1"
        ) as client:
            page = (await client.get(f"/sessions/{session_id}")).text
        assert page.count(f'href="http://localhost:8080/calu/commit/{head}"') == 1
        assert page.count("http://localhost:8080/calu/commit/") == 1
    finally:
        await conn.close()


async def test_a_decision_that_comes_too_late_is_said_and_its_note_is_shown(db_url: str) -> None:
    """Another client allowed the step first: the page must not look as if "Deny" had worked."""
    conn = await connect(db_url)
    try:
        await setup(conn, db_url, "test:model")
        db = Db(conn)
        _session_id, escalation = await populate(db)
        assert await herd.resolve(db, escalation, "allow", "fine", actor="ann@box")
        async with await client_for(db) as client:
            late = await client.post(
                f"/escalations/{escalation}/resolve",
                data={
                    "decision": "deny",
                    "note": "never <b>push</b>",
                    "back": "/escalations",
                    # The rule belongs to the decision: it must not count without it.
                    "create_rule": "1",
                    "rule": "Claude may push.",
                },
            )
            assert await db.scalar("SELECT count(*) FROM temporary_rules") == 0
            assert late.status_code == 409
            assert "was not recorded" in late.text and "allowed already" in late.text
            assert "never &lt;b&gt;push&lt;/b&gt;" in late.text
            still = await herd.escalation(db, escalation)
            assert still is not None and (still.state, still.note) == ("allowed", "fine")
            assert (
                await client.post("/escalations/99/resolve", data={"decision": "deny"})
            ).status_code == 404
    finally:
        await conn.close()


async def test_a_decision_for_a_gone_session_adds_no_rule(db_url: str) -> None:
    """The escalation is still open when the form arrives; the decision itself closes it."""
    conn = await connect(db_url)
    try:
        await setup(conn, db_url, "test:model")
        db = Db(conn)
        session_id, escalation = await populate(db)
        await db.execute("UPDATE sessions SET ended_at = now() WHERE id = %s::uuid", (session_id,))
        before = await herd.escalation(db, escalation)
        assert before is not None and before.state == "open"
        async with await client_for(db) as client:
            late = await client.post(
                f"/escalations/{escalation}/resolve",
                data={"decision": "allow", "create_rule": "1", "rule": "Claude may run ls."},
            )
        assert late.status_code == 409 and "was not recorded" in late.text
        assert await db.scalar("SELECT count(*) FROM temporary_rules") == 0
        after = await herd.escalation(db, escalation)
        assert after is not None and after.state == "cancelled"
    finally:
        await conn.close()


async def test_an_entry_deleted_in_the_editor_of_the_tool_routes_is_gone(db_url: str) -> None:
    """The editor shows the whole object, so what is missing in it is removed, "allow" first."""
    conn = await connect(db_url)
    try:
        await setup(conn, db_url, "test:model")
        db = Db(conn)
        await admin.set_setting(db, "tool_routes", {"WebFetch": "allow", "WebSearch": "deny"})
        async with await client_for(db) as client:
            await client.post("/settings", data={"tool_routes": '{"WebSearch": "deny"}'})
            assert await admin.settings(db) == {"tool_routes": {"WebSearch": "deny"}}
            await client.post("/settings", data={"tool_routes": "{}"})
            assert await admin.settings(db) == {}, "nothing is stored, not an empty object"

            # In a project the entries are added to the global ones: the editor shows both, and a
            # global one cannot be deleted there.
            await admin.add_project(db, "demo")
            await admin.set_setting(db, "tool_routes", {"WebFetch": "allow"})
            page = "/settings?project=demo"
            kept = await client.post(page, data={"tool_routes": '{"WebSearch": "deny"}'})
            assert "a project cannot remove it" in kept.text
            assert "tool_routes" not in await admin.settings(db, "demo")
            both = '{"WebFetch": "deny", "WebSearch": "deny"}'
            await client.post(page, data={"tool_routes": both})
            await admin.set_setting(db, "tool_routes", {"LSP": "deny"})
            field = next(
                field
                for pane in web_settings.panes(await web_settings.load(db, "demo"))
                for group in pane.groups
                for field in group.fields
                if field.name == "tool_routes"
            )
            assert field.value == {"LSP": "deny", "WebFetch": "deny", "WebSearch": "deny"}
        await admin.unset_setting(db, "tool_routes")
        # The command line adds to an object. An empty one would do nothing and says so.
        await admin.set_setting(db, "tool_routes", {"WebFetch": "allow"})
        with pytest.raises(admin.AdminError, match="calu config unset tool_routes"):
            await admin.set_setting(db, "tool_routes", {})
    finally:
        await conn.close()
