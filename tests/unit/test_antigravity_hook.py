"""The program `agy` starts for each tool call, the session's socket behind it, and the
directory calu writes for `agy`."""

from __future__ import annotations

import json
import os
import re
import socket
import stat
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import anyio
import pytest
from anyio.abc import ByteStream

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
    """The hook program starts for every tool call, so it should import only the standard library.

    The test checks that five heavy packages are not loaded, and that a Python process that
    imports the hook ends within 2 seconds.
    """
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


def test_sessions_that_start_at_the_same_moment_find_the_directory_whole(tmp_path: Path) -> None:
    """All sessions of a user share the directory. One that starts used to delete the links and
    make them again: another one found the skill missing and failed to start, and a running
    `agy` could find no login (seen with four starts at once, 2026-12-24).

    One link points to an earlier calu each round, so that it really has to be replaced.
    """
    home, target = tmp_path / "home", tmp_path / "state"
    login = home / ".gemini" / "antigravity-cli" / "antigravity-oauth-token"
    login.parent.mkdir(parents=True)
    login.write_text("a login", encoding="utf-8")
    earlier = tmp_path / "earlier"
    earlier.mkdir()
    gemini_dir.prepare_gemini_dir(target, hook_command="hook", home=home)
    skill = target / "config" / "skills" / "honest-code"
    links = [target / "antigravity-cli" / name for name in gemini_dir.TOKEN_FILES]
    stop, missing = threading.Event(), set[str]()

    def watch() -> None:
        """Play a running `agy`, which opens the files whenever it likes."""
        while not stop.is_set():
            missing.update(link.name for link in (skill, *links) if not link.exists())

    watcher = threading.Thread(target=watch)
    watcher.start()
    try:
        with ThreadPoolExecutor(8) as pool:
            for _ in range(40):
                renewed = skill.with_name("new")
                renewed.symlink_to(earlier)
                renewed.replace(skill)
                starts = [
                    pool.submit(
                        gemini_dir.prepare_gemini_dir, target, hook_command="hook", home=home
                    )
                    for _ in range(8)
                ]
                assert [start.result() for start in starts] == [target] * 8
    finally:
        stop.set()
        watcher.join()
    assert missing == set()
    assert skill.readlink() != earlier and (skill / "SKILL.md").is_file()
    left = [path.name for path in target.rglob("*.tmp")]
    assert left == []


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


@pytest.mark.parametrize("dies", ["before the request", "handler done", "handler running"])
async def test_a_hook_command_that_dies_does_not_end_the_server(tmp_path: Path, dies: str) -> None:
    """`agy` may kill the hook command at any moment. The next command is still answered."""
    gone = socket.socket(socket.AF_UNIX)

    async def handler(payload: dict[str, Any]) -> dict[str, Any]:
        """Close the first client during its own request; answer the second."""
        if payload.get("first"):
            gone.close()
            if dies == "handler running":
                await anyio.sleep_forever()
        return {"answered": True}

    server = HookServer(handler, socket_dir=tmp_path / "sock")
    async with anyio.create_task_group() as tg:
        tg.start_soon(server.serve)
        path = await server.wait_ready()
        gone.connect(str(path))
        request = json.dumps({"token": server.token, "payload": {"first": True}}) + "\n"
        if dies == "before the request":
            gone.sendall(request[:10].encode())
            gone.close()
        else:
            gone.sendall(request.encode())
        with anyio.fail_after(5):
            while gone.fileno() != -1:
                await anyio.sleep(0.005)
            answer = await anyio.to_thread.run_sync(
                hook.dispatch, json.dumps({"hookEventName": "Stop"}), server.env()
            )
        assert answer == {"answered": True}
        await server.close()


@pytest.mark.parametrize("request_arrives", [False, True])
async def test_a_connection_that_breaks_while_it_is_read_ends_only_itself(
    request_arrives: bool,
) -> None:
    """anyio reports a reset connection as `BrokenResourceError`, also from `receive`: before
    the request is complete, and while the handler runs, which is then cancelled."""
    cancelled: list[bool] = []

    async def handler(payload: dict[str, Any]) -> dict[str, Any]:
        """Wait until it is cancelled."""
        try:
            await anyio.sleep_forever()
        finally:
            cancelled.append(True)
        return payload

    server = HookServer(handler)
    request = json.dumps({"token": server.token, "payload": {}}).encode() + b"\n"

    class Reset(ByteStream):
        """A stream that breaks after what it still has to give."""

        rest = [request] if request_arrives else []

        async def receive(self, max_bytes: int = 65536) -> bytes:
            """Give the request, then fail."""
            await anyio.sleep(0.01)
            if self.rest:
                return self.rest.pop()
            raise anyio.BrokenResourceError

        async def send(self, item: bytes) -> None:
            """Refuse: nobody is there to answer."""
            raise AssertionError("an answer was sent")

        async def send_eof(self) -> None:
            """Do nothing."""

        async def aclose(self) -> None:
            """Do nothing."""

    with anyio.fail_after(5):
        await server._handle_connection(Reset())
    assert cancelled == ([True] if request_arrives else [])
