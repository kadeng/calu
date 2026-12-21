"""Unit tests for the Antigravity hook bridge (`calu-hook`), socket server, and `--gemini-dir`."""

from __future__ import annotations

import json
import os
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
    """Real `calu-hook` subprocess reaches `HookServer`, authenticates, and gets the answer."""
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
    """When `agy` kills `calu-hook` mid-wait (e.g. on `session/cancel`), the handler stops."""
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
    """`calu-hook` startup stays fast by importing no heavy packages (pydantic, calu.cli, etc.)."""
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
    """`prepare_gemini_dir` sets strict permissions, random hook name, token link, and skill."""
    source_tok = tmp_path / "user-home" / ".gemini" / "antigravity-cli" / gemini_dir.TOKEN_FILENAME
    source_tok.parent.mkdir(parents=True)
    source_tok.write_text("dummy-token", encoding="utf-8")

    target = tmp_path / "state" / "antigravity"
    result = gemini_dir.prepare_gemini_dir(
        target,
        hook_command="/usr/bin/calu-hook",
        source_token=source_tok,
        extra_settings={"toolPermission": "allow", "customKey": 1},
    )
    assert result == target
    assert stat.S_IMODE(target.stat().st_mode) == 0o700

    settings = json.loads((target / "antigravity-cli" / "settings.json").read_text())
    assert settings["toolPermission"] == "strict"
    assert settings["customKey"] == 1

    hooks = json.loads((target / "config" / "hooks.json").read_text())
    (hook_name,) = hooks.keys()
    assert hook_name.startswith("calu-gate-") and len(hook_name) >= 20
    assert hooks[hook_name]["PreToolUse"][0]["hooks"][0]["command"] == "/usr/bin/calu-hook"
    assert hooks[hook_name]["PreToolUse"][0]["hooks"][0]["timeout"] == gemini_dir.PRE_TOOL_TIMEOUT_S
    assert set(hooks[hook_name].keys()) == {"PreToolUse", "PostToolUse", "PreInvocation", "Stop"}

    # Second call keeps the same random hook name.
    gemini_dir.prepare_gemini_dir(
        target, hook_command="/usr/bin/calu-hook", source_token=source_tok
    )
    hooks2 = json.loads((target / "config" / "hooks.json").read_text())
    assert list(hooks2.keys()) == [hook_name]

    # Token symlink points to source_tok.
    tok_link = target / "antigravity-cli" / gemini_dir.TOKEN_FILENAME
    assert tok_link.is_symlink() and os.readlink(tok_link) == str(source_tok)

    # Bundled honest-code skill is symlinked into config/skills/honest-code.
    skill_link = target / "config" / "skills" / "honest-code"
    assert skill_link.is_symlink() and (skill_link / "SKILL.md").is_file()


def test_rules_deny_writing_agents_hooks_json(tmp_path: Path) -> None:
    """Built-in write-deny blocks edits to `.agents/hooks.json` so repos cannot disable hooks."""
    rules = Rules(tmp_path)
    step = Step(
        tool_name="Write",
        tool_input={"file_path": str(tmp_path / ".agents" / "hooks.json"), "content": "{}"},
        cwd=str(tmp_path),
    )
    outcome = rules.evaluate(step)
    assert outcome.ask and ".agents/hooks.json" in outcome.reason
