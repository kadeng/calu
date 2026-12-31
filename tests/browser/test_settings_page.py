"""The script of the settings page (`static/settings.js`) in a real browser, without a database.

The page is served by the real application and saved through the real `calu.web.settings.save`
and `calu.admin`. Only the storage is a dict here (`stored`), so these tests need the browser
and nothing else. The tests with the database are in `test_web_ui.py`.
"""

import json
from collections.abc import Callable
from typing import Any

import pytest

from calu import admin
from calu.defaults import instructions
from calu.web import settings as web_settings
from calu.web.app import WEB_HOST_NAME, create_app
from tests.browser.conftest import serve

pytestmark = [pytest.mark.browser, pytest.mark.anyio]

OLD_RULES = "# Rules\n\nAn earlier text calu shipped.\n"
"""The text the tests present to calu as an earlier shipped version of the honesty rules."""


@pytest.fixture
def stored(monkeypatch: pytest.MonkeyPatch) -> dict[str | None, dict[str, Any]]:
    """Replace the database behind the settings page with a dict.

    Args:
        monkeypatch: Undoes the replacement after the test.

    Returns:
        The stored settings by scope: None for the global one, "demo" for the only project.
    """
    scopes: dict[str | None, dict[str, Any]] = {None: {}, "demo": {}}

    async def settings(_db: object, project: str | None = None) -> dict[str, Any]:
        """Stand for `admin.settings`."""
        return scopes[project]

    async def write(_db: object, values: dict[str, Any], project: str | None) -> None:
        """Stand for `admin._write_settings`."""
        scopes[project] = values

    async def projects(_db: object) -> list[admin.ProjectRow]:
        """Stand for `admin.projects`."""
        return [admin.ProjectRow(1, "demo", None, "none")]

    async def load(_db: object, project: str | None, record: bool = True) -> web_settings.Sources:
        """Stand for `calu.web.settings.load`: no checker, no rule, no record."""
        return web_settings.Sources(
            project=project,
            values=scopes[project],
            inherited=scopes[None] if project else {},
            checkers=[],
            instructions={},
            rules=[],
        )

    monkeypatch.setattr(admin, "settings", settings)
    monkeypatch.setattr(admin, "_write_settings", write)
    monkeypatch.setattr(admin, "projects", projects)
    monkeypatch.setattr(web_settings, "load", load)
    return scopes


@pytest.fixture
def old_rules_shipped(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make `OLD_RULES` an earlier shipped version of the honesty rules.

    Args:
        monkeypatch: Undoes it after the test.
    """
    real: Callable[[str], list[tuple[str, str]]] = instructions._shipped_hashes
    digest = instructions.text_hash(OLD_RULES)
    monkeypatch.setattr(
        instructions,
        "_shipped_hashes",
        lambda name: [(digest, digest), *real(name)] if name == "honesty-rules" else real(name),
    )


@pytest.fixture(autouse=True)
async def no_header_counts(page: Any) -> None:
    """Answer the requests with which the page's header counts sessions: they need the database.

    A form asks the same address before it is sent, to see that calu web answers.

    Args:
        page: The Playwright page.
    """

    async def none(route: Any) -> None:
        """Answer one of these requests: no session, nothing waits."""
        await route.fulfill(json={"waiting": 0, "sessions": []})

    await page.route("**/api/**", none)


async def save(page: Any) -> None:
    """Press "Save changes" and wait for the page that answers.

    Args:
        page: The Playwright page.
    """
    async with page.expect_navigation():
        await page.click("#st-submit")


@pytest.mark.usefixtures("old_rules_shipped")
async def test_the_present_version_chosen_after_a_reset_is_what_is_stored(
    stored: dict[str | None, dict[str, Any]], page: Any
) -> None:
    stored[None] = {"honesty": {"rules": "# Our own global rules\n"}}
    stored["demo"] = {"honesty": {"rules": OLD_RULES}}
    async with serve(create_app(None)) as base:  # type: ignore[arg-type]
        await page.goto(f"{base}/settings?project=demo#honesty")
        row = page.locator(".st-row[data-field='honesty.rules']")
        await row.get_by_role("button", name="Reset").click()
        assert await page.input_value("[name='honesty.rules']") == "# Our own global rules\n"
        await row.get_by_role("button", name="Use the present version").click()
        assert await page.inner_text("#st-dirty-count") == "1"
        await save(page)
        assert "1 change saved" in await page.inner_text(".st-flash")
    present = web_settings.honesty_rules()
    assert stored["demo"]["honesty"]["rules"].strip() == present.strip()


@pytest.mark.usefixtures("old_rules_shipped")
async def test_a_reset_after_the_present_version_removes_the_projects_text(
    stored: dict[str | None, dict[str, Any]], page: Any
) -> None:
    # The last click counts. The reset of another field stays pending through both.
    stored[None] = {"honesty": {"rules": "# Our own global rules\n"}}
    stored["demo"] = {"honesty": {"rules": OLD_RULES}, "escalation_timeout_s": 60}
    async with serve(create_app(None)) as base:  # type: ignore[arg-type]
        await page.goto(f"{base}/settings?project=demo#escalation")
        other = page.locator(".st-row[data-field=escalation_timeout_s]")
        await other.get_by_role("button", name="Reset").click()
        await page.click(".st-nav a[data-pane=honesty]")
        row = page.locator(".st-row[data-field='honesty.rules']")
        await row.get_by_role("button", name="Use the present version").click()
        assert await page.inner_text("#st-dirty-count") == "2"
        await row.get_by_role("button", name="Reset").click()
        await save(page)
        assert "2 changes saved" in await page.inner_text(".st-flash")
    assert "rules" not in stored["demo"].get("honesty", {})
    assert "escalation_timeout_s" not in stored["demo"]


@pytest.mark.parametrize("scope", [None, "demo"])
async def test_discard_after_a_refused_save_shows_the_stored_values(
    stored: dict[str | None, dict[str, Any]], page: Any, scope: str | None
) -> None:
    stored[scope] = {"tool_routes": {"Bash": "command"}, "escalation_timeout_s": 60}
    dialogs: list[str] = []

    async def note(dialog: Any) -> None:
        """Record a dialog, such as the question before leaving, and accept it."""
        dialogs.append(dialog.type)
        await dialog.accept()

    page.on("dialog", note)
    async with serve(create_app(None)) as base:  # type: ignore[arg-type]
        query = f"?project={scope}" if scope else ""
        await page.goto(f"{base}/settings{query}#escalation")
        routes = await page.input_value("[name=tool_routes]")
        await page.fill("[name=tool_routes]", "{not JSON")
        await page.fill("[name=escalation_timeout_s]", "90")
        await save(page)
        assert "1 value refused" in await page.inner_text(".st-flash")
        assert await page.input_value("[name=tool_routes]") == "{not JSON"

        # A further edit, made after the refusal, is discarded as well.
        await page.fill("[name=store_failures_before_stop]", "7")
        failures = stored[scope].get("store_failures_before_stop")
        async with page.expect_navigation():
            await page.click("#st-discard")
        assert await page.input_value("[name=tool_routes]") == routes
        assert await page.input_value("[name=store_failures_before_stop]") != "7"
        # The value the same save did store is not discarded.
        assert await page.input_value("[name=escalation_timeout_s]") == "90"
        assert not await page.is_visible("#st-save")
        assert await page.locator(".has-error").count() == 0
        assert await page.inner_text(".st-pane.is-active h1") == "Escalation and routing"
        assert await page.input_value("#st-scope") == f"/settings{query}"
        # Leaving asks nothing now, and discarding posted nothing.
        await page.goto(f"{base}/settings#claude")
    assert dialogs == []
    assert stored[scope]["tool_routes"] == {"Bash": "command"}
    assert stored[scope]["escalation_timeout_s"] == 90
    assert stored[scope].get("store_failures_before_stop") == failures


async def test_discard_without_a_refused_value_stays_on_the_page(
    stored: dict[str | None, dict[str, Any]], page: Any
) -> None:
    stored[None] = {"escalation_timeout_s": 60}
    async with serve(create_app(None)) as base:  # type: ignore[arg-type]
        await page.goto(f"{base}/settings#escalation")
        await page.evaluate("window.samePage = true")
        await page.fill("[name=escalation_timeout_s]", "90")
        await page.click("#st-discard")
        assert await page.input_value("[name=escalation_timeout_s]") == "60"
        assert not await page.is_visible("#st-save")
        assert await page.evaluate("window.samePage") is True


@pytest.mark.parametrize("hidden_by", ["another pane", "the search"])
async def test_a_value_the_browser_refuses_is_shown_when_it_is_on_a_hidden_pane(
    stored: dict[str | None, dict[str, Any]], page: Any, hidden_by: str
) -> None:
    """Save did nothing and said nothing: a browser cannot point at a field that is hidden."""
    async with serve(create_app(None)) as base:  # type: ignore[arg-type]
        await page.goto(f"{base}/settings#arc")
        days = page.locator("[name='arc.keep_days']")
        await days.fill("3.5")
        if hidden_by == "another pane":
            await page.click(".st-nav a[data-pane=escalation]")
        else:
            await page.fill("#st-search", "escalation_timeout_s")
        assert not await days.is_visible()
        await page.click("#st-submit")
        await days.wait_for(state="visible")
        assert await page.get_attribute(".st-pane.is-active", "id") == "arc"
        # The browser puts the focus on the field it complains about.
        await page.wait_for_function("document.activeElement.name === 'arc.keep_days'")
        assert stored[None] == {}

        await days.fill("21")
        await save(page)
        assert "1 change saved" in await page.inner_text(".st-flash")
    assert stored[None]["arc"]["keep_days"] == 21


CARET = """() => {
  const area = document.activeElement;
  const mirror = document.createElement("div");
  const style = getComputedStyle(area);
  for (const name of ["font", "lineHeight", "padding", "width", "boxSizing", "tabSize"]) {
    mirror.style[name] = style[name];
  }
  Object.assign(mirror.style, { position: "absolute", visibility: "hidden", whiteSpace: "pre-wrap",
                                overflowWrap: "break-word" });
  mirror.textContent = area.value.slice(0, area.selectionStart);
  const mark = document.createElement("span");
  mark.textContent = "|";
  mirror.append(mark);
  document.body.append(mirror);
  const top = area.getBoundingClientRect().top + mark.offsetTop - area.scrollTop;
  const line = parseFloat(style.lineHeight);
  mirror.remove();
  return { top, bottom: top + line };
}"""
"""Where the line with the cursor is in the window. A text field does not say so itself: the text
before the cursor is laid out once more in an element of the same form."""

LONG_TEXT = "".join(
    f"{n}. Deny what touches directory {n}, in every one of them.\n" for n in range(80)
)


@pytest.mark.parametrize(
    ("width", "height"),
    [(412, 440), (840, 122), (1280, 800)],
    ids=["phone with its keyboard open", "the same in landscape", "desktop"],
)
async def test_the_line_with_the_cursor_and_the_save_bar_are_in_view_while_a_long_text_is_edited(
    stored: dict[str | None, dict[str, Any]], page: Any, width: int, height: int
) -> None:
    """On a phone the page's header and the save bar covered most of what the keyboard left, and
    the bar the line that was written."""
    stored[None] = {"honesty": {"rules": LONG_TEXT}}
    async with serve(create_app(None)) as base:  # type: ignore[arg-type]
        # The keyboard opens after the tap into the text and makes the window lower.
        await page.set_viewport_size({"width": width, "height": max(height, 330)})
        await page.goto(f"{base}/settings#honesty")
        await page.click("[name='honesty.rules']")
        await page.set_viewport_size({"width": width, "height": height})
        for place in ("Control+End", "Control+Home"):
            await page.keyboard.press(place)
            for typed in ("first", "Enter", "second"):
                await (
                    page.keyboard.press(typed) if typed == "Enter" else page.keyboard.type(typed)
                )
                bar = await page.locator("#st-save").bounding_box()
                caret = await page.evaluate(CARET)
                header = await page.locator("header").bounding_box()
                assert bar["y"] >= 0 and bar["y"] + bar["height"] <= height
                assert max(0, header["y"] + header["height"]) <= caret["top"], (place, typed)
                assert caret["bottom"] <= bar["y"], (place, typed)
        assert await page.locator("#st-submit").is_visible()


@pytest.mark.parametrize(("width", "height"), [(412, 752), (840, 240), (1280, 800)])
async def test_the_message_about_a_save_is_in_view_and_says_why_a_value_was_refused(
    stored: dict[str | None, dict[str, Any]], page: Any, width: int, height: int
) -> None:
    """The browser scrolls to the pane the address names, and scrolled past the message."""
    stored[None] = {"honesty": {"rules": LONG_TEXT}, "escalation_timeout_s": 60}

    async def message() -> str:
        """Check that the message is not cut off, and return it."""
        box = await page.locator(".st-flash").bounding_box()
        header = await page.locator("header").bounding_box()
        assert max(0, header["y"] + header["height"]) <= box["y"]
        assert box["y"] + box["height"] <= height
        return await page.inner_text(".st-flash")

    async with serve(create_app(None)) as base:  # type: ignore[arg-type]
        await page.set_viewport_size({"width": width, "height": height})
        await page.goto(f"{base}/settings#honesty")
        await page.locator("[name='honesty.rules']").press("x")
        await save(page)
        assert "1 change saved" in await message()
        await page.goto(f"{base}/settings#escalation")
        await page.fill("[name=tool_routes]", "{not JSON")
        await save(page)
        refused = await message()
        reason = (await page.inner_text(".st-error")).removeprefix("Not saved: ")
        assert "1 value refused" in refused and reason in refused


async def test_the_sign_in_leads_on_to_the_pane_the_address_named(
    stored: dict[str | None, dict[str, Any]], page: Any
) -> None:
    """The browser sends the server no fragment, so the sign-in page keeps it, also over a
    refused password."""

    async def right(typed: str) -> bool:
        """Say whether the typed password is the right one."""
        return typed == "right"

    app = create_app(None, check_password=right, host_name=WEB_HOST_NAME)  # type: ignore[arg-type]
    async with serve(app) as bound:
        base = bound.replace("127.0.0.1", WEB_HOST_NAME)
        await page.goto(f"{base}/settings?project=demo#escalation")
        for typed in ("wrong", "right"):
            async with page.expect_navigation():
                await page.fill("#password", typed)
                await page.press("#password", "Enter")
        await page.wait_for_url(f"{base}/settings?project=demo#escalation")
        assert await page.get_attribute(".st-pane.is-active", "id") == "escalation"


async def test_enter_in_a_field_saves_and_presses_no_other_button(
    stored: dict[str | None, dict[str, Any]], page: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Enter presses the first submit button of the form. That was "Add recommended" of a pane
    that is not shown: 37 rules came with a changed number."""
    added: list[str] = []

    async def add_set(_db: object, name: str, *_: object) -> tuple[list[str], list[str]]:
        """Stand for `admin.add_rule_set`, and note the call."""
        added.append(name)
        return [name], []

    monkeypatch.setattr(admin, "add_rule_set", add_set)
    async with serve(create_app(object())) as base:  # type: ignore[arg-type]
        await page.goto(f"{base}/settings#escalation")
        await page.fill("[name=store_failures_before_stop]", "4")
        async with page.expect_navigation():
            await page.press("[name=store_failures_before_stop]", "Enter")
        assert "1 change saved" in await page.inner_text(".st-flash")
    assert stored[None] == {"store_failures_before_stop": 4}
    assert added == []


async def test_enter_in_the_duration_of_a_temporary_rule_presses_add(
    stored: dict[str | None, dict[str, Any]], page: Any
) -> None:
    """Enter presses the first submit button of a form. That was "Remove" of the first rule, and
    the typed rule was lost. The test presses no key: it checks that the first submit button is
    "add" and that the duration field belongs to the same form."""
    async with serve(create_app(object())) as base:  # type: ignore[arg-type]
        await page.goto(f"{base}/settings")
        pressed = await page.evaluate(
            """() => {
              const form = document.getElementById("st-temp-rules");
              const first = [...form.elements].find((el) => el.type === "submit");
              const field = [...form.elements].find((el) => el.name === "duration");
              return [first?.name, first?.value, Boolean(field)];
            }"""
        )
    assert pressed == ["add", "1", True]


async def test_an_entry_a_project_only_inherits_follows_the_global_one(
    stored: dict[str | None, dict[str, Any]], page: Any
) -> None:
    """The editor of a project shows the global entries too. Saving it stored all of them for the
    project, where a global "deny" that came later did not count."""
    stored[None] = {"tool_routes": {"mcp__a__ship": "allow", "mcp__a__own": "deny"}}
    stored["demo"] = {"tool_routes": {"mcp__a__own": "deny"}}  # chosen there, though equal
    async with serve(create_app(object())) as base:  # type: ignore[arg-type]
        await page.goto(f"{base}/settings?project=demo#escalation")
        routes = json.loads(await page.input_value("[name=tool_routes]"))
        assert routes == {"mcp__a__ship": "allow", "mcp__a__own": "deny"}
        await page.fill("[name=tool_routes]", json.dumps(routes | {"mcp__b__list": "escalate"}))
        async with page.expect_navigation():
            await page.get_by_role("button", name="Save changes").click()
    assert stored["demo"] == {"tool_routes": {"mcp__a__own": "deny", "mcp__b__list": "escalate"}}


async def test_a_form_is_kept_while_calu_web_cannot_be_reached_and_sent_once(
    stored: dict[str | None, dict[str, Any]], page: Any
) -> None:
    """The browser's error page took the place of the form, with everything typed. Later, clicks
    while the form is on its way send nothing more."""
    async with serve(create_app(object())) as base:  # type: ignore[arg-type]
        await page.goto(f"{base}/settings#escalation")
        await page.fill("[name=store_failures_before_stop]", "4")
        await page.route("**/api/sessions", lambda route: route.abort())
        save = page.get_by_role("button", name="Save changes")
        await save.click()
        assert "cannot be reached" in await page.inner_text("#signed-out")
        assert await page.input_value("[name=store_failures_before_stop]") == "4"
        assert stored[None] == {}

        await page.unroute("**/api/sessions")  # the one above; the page's own answer counts again
        posts: list[str] = []
        page.on("request", lambda sent: posts.append(sent.url) if sent.method == "POST" else None)
        async with page.expect_navigation():
            await save.evaluate("(button) => { for (let i = 0; i < 5; i++) button.click(); }")
    assert len(posts) == 1
    assert stored[None] == {"store_failures_before_stop": 4}
