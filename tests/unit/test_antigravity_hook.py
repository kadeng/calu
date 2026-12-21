"""The program `agy` starts for each tool call, the session's socket behind it, and the
directory calu writes for `agy`."""

from __future__ import annotations

import json
import os
import re
import stat
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import anyio
import pytest

from calu.checkers.model import Step
from calu.checkers.rules import Rules
from calu.harness.adapters.antigravity import gemini_dir, hook
from calu.harness.adapters.antigravity.hook_server import HookServer

pytestmark = pytest.mark.anyio


def test_dispatch_fails_closed_for_pre_tool_use_when_socket_missing(tmp_path: Path) -> None:
    """Missing env or unreachable socket answers force_ask for PreToolUse and {} otherwise."""
    pre = json.dumps({"hookEventName": "PreToolUse", "toolCall": {"name": "run_command"}})
    post = json.dumps({"hookEventName": "PostToolUse", "toolCall": {"name": "run_command"}})

    ans = hook.dispatch(pre, environ={})
    assert ans["decision"] == "force_ask"
    assert hook.dispatch(post, environ={}) == {}

    env = {hook.SOCKET_ENV: str(tmp_path / "missing.sock"), hook.TOKEN_ENV: "tok"}
    ans2 = hook.dispatch(pre, environ=env)
    assert ans2["decision"] == "force_ask"
    assert hook.dispatch(post, environ=env) == {}


async def test_hook_server_round_trip_and_token_rejection(tmp_path: Path) -> None:
    """The real hook program reaches `HookServer`, authenticates, and gets the answer."""
    seen: list[dict[str, Any]] = []

    async def handler(payload: dict[str, Any]) -> dict[str, Any]:
        seen.append(payload)
        return {"decision": "deny", "reason": "blocked by gate"}

    server = HookServer(handler, socket_dir=tmp_path / "sock")
    async with anyio.create_task_group() as tg:
        tg.start_soon(server.serve)
        sock_path = await server.wait_ready()
        assert stat.S_IMODE(sock_path.stat().st_mode) == 0o600

        payload = {"hookEventName": "PreToolUse", "toolCall": {"id": "c1", "name": "run_command"}}
        env = {**os.environ, **server.env()}
        proc = await anyio.to_thread.run_sync(
            lambda: subprocess.run(
                [sys.executable, "-m", "calu.harness.adapters.antigravity.hook"],
                input=json.dumps(payload),
                text=True,
                capture_output=True,
                env=env,
                check=True,
            )
        )
        assert json.loads(proc.stdout) == {"decision": "deny", "reason": "blocked by gate"}
        assert seen == [payload]

        # Wrong token is rejected -> client falls back to force_ask on PreToolUse.
        bad_env = {**server.env(), hook.TOKEN_ENV: "wrong-token"}
        bad = await anyio.to_thread.run_sync(hook.dispatch, json.dumps(payload), bad_env)
        assert bad["decision"] == "force_ask"
        assert len(seen) == 1

        await server.close()


async def test_hook_server_cancels_handler_when_client_is_killed(tmp_path: Path) -> None:
    """When `agy` kills the hook program mid-wait (as on an interrupt), the handler stops."""
    started = anyio.Event()
    cancelled = anyio.Event()

    async def blocking_handler(payload: dict[str, Any]) -> dict[str, Any]:
        _ = payload
        started.set()
        try:
            await anyio.sleep(60)
        except anyio.get_cancelled_exc_class():
            cancelled.set()
            raise
        return {"decision": "allow"}

    server = HookServer(blocking_handler, socket_dir=tmp_path / "sock")
    async with anyio.create_task_group() as tg:
        tg.start_soon(server.serve)
        await server.wait_ready()
        env = {**os.environ, **server.env()}
        async with await anyio.open_process(
            [sys.executable, "-m", "calu.harness.adapters.antigravity.hook"],
            env=env,
        ) as proc:
            assert proc.stdin is not None
            await proc.stdin.send(json.dumps({"hookEventName": "PreToolUse"}).encode() + b"\n")
            await proc.stdin.aclose()
            with anyio.fail_after(5):
                await started.wait()
            proc.kill()
            await proc.wait()
        with anyio.fail_after(5):
            await cancelled.wait()
        await server.close()


def test_calu_hook_imports_only_stdlib() -> None:
    """The hook program starts for every tool call, so it imports only the standard library."""
    code = (
        "import sys, calu.harness.adapters.antigravity.hook; "
        "heavy = [m for m in ('pydantic', 'pydantic_ai', 'claude_agent_sdk', 'anyio', 'psycopg') "
        "if m in sys.modules]; "
        "assert not heavy, f'heavy imports: {heavy}'"
    )
    t0 = time.perf_counter()
    subprocess.run([sys.executable, "-c", code], check=True)
    elapsed_ms = (time.perf_counter() - t0) * 1000
    assert elapsed_ms < 2000


def test_prepare_gemini_dir_sets_strict_hooks_token_and_skill(tmp_path: Path) -> None:
    """Strict permissions, the hooks under a name that stays and that nobody guesses, the
    user's login under both names `agy` looks for, and the skill. Both hooks that may wait for
    a person have a day (R11)."""
    home = tmp_path / "home"
    login = home / ".gemini" / "antigravity-cli" / gemini_dir.TOKEN_FILES[1]
    login.parent.mkdir(parents=True)
    login.write_text("dummy-token", encoding="utf-8")

    target = tmp_path / "state" / "antigravity"
    assert gemini_dir.prepare_gemini_dir(target, hook_command="hook", home=home) == target
    assert stat.S_IMODE(target.stat().st_mode) == 0o700

    settings = json.loads((target / "antigravity-cli" / "settings.json").read_text())
    assert settings == {"toolPermission": "strict"}

    hooks = json.loads((target / "config" / "hooks.json").read_text())
    ((name, events),) = hooks.items()
    assert re.fullmatch(r"gate-[0-9a-f]{16}", name)
    assert set(events) == {"PreToolUse", "PostToolUse", "PreInvocation", "Stop"}
    for event in ("PreToolUse", "PostToolUse"):
        assert events[event] == [
            {"matcher": "*", "hooks": [{"type": "command", "command": "hook", "timeout": 86400}]}
        ]

    gemini_dir.prepare_gemini_dir(target, hook_command="hook", home=home)
    assert json.loads((target / "config" / "hooks.json").read_text()) == hooks

    for each in gemini_dir.TOKEN_FILES:
        link = target / "antigravity-cli" / each
        assert link.is_symlink() and os.readlink(link) == str(login)
    skill = target / "config" / "skills" / "honest-code"
    assert skill.is_symlink() and (skill / "SKILL.md").is_file()


def test_a_login_that_agy_renewed_is_kept(tmp_path: Path) -> None:
    """`agy` renews a login by renaming a new file over the link. The next session keeps the
    newer file, and goes back to the link once the user signs in again."""
    home = tmp_path / "home"
    login = home / ".gemini" / "antigravity-cli" / gemini_dir.TOKEN_FILES[0]
    login.parent.mkdir(parents=True)
    login.write_text("old", encoding="utf-8")
    os.utime(login, (1000, 1000))
    target = gemini_dir.prepare_gemini_dir(tmp_path / "state", hook_command="hook", home=home)
    link = target / "antigravity-cli" / gemini_dir.TOKEN_FILES[0]
    link.unlink()
    link.write_text("renewed", encoding="utf-8")
    os.utime(link, (2000, 2000))

    gemini_dir.prepare_gemini_dir(target, hook_command="hook", home=home)
    assert link.read_text(encoding="utf-8") == "renewed"
    login.write_text("signed in again", encoding="utf-8")
    os.utime(login, (3000, 3000))
    gemini_dir.prepare_gemini_dir(target, hook_command="hook", home=home)
    assert link.is_symlink() and link.read_text(encoding="utf-8") == "signed in again"


def test_a_person_is_asked_before_the_agent_writes_hooks_of_its_own(tmp_path: Path) -> None:
    """`agy` runs the commands in the project's `.agents/hooks.json` unchecked."""
    rules = Rules(tmp_path)
    step = Step(
        tool_name="write_file",
        tool_input={"Path": str(tmp_path / ".agents" / "hooks.json"), "Content": "{}"},
        cwd=str(tmp_path),
        harness="antigravity",
    )
    outcome = rules.evaluate(step)
    assert outcome.ask and ".agents/hooks.json" in outcome.reason
