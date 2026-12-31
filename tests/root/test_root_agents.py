"""Whole sessions of a root calu whose agent is not Claude Code and runs as a user (D363).

`uitest/rootbox/fakecalu.py` is calu's command line with fake checker models; with
`FAKECALU_AGENTS=real` the agent is calu's real adapter. The tests make a user of their own
with a home directory and a login profile, and remove it afterwards.

The last test runs no session: it reads the tool definitions of the user's Claude Code, which a
stand-in plays.
"""

import json
import os
import pwd
import re
import shlex
import stat
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from calu import logins
from calu.config import SETTINGS_KEY
from calu.credentials import CredentialStore
from calu.db import connect
from tests.db.test_run import prepare
from tests.root.box import AS_ROOT, WHY_NOT

pytestmark = [
    pytest.mark.root,
    pytest.mark.db,
    pytest.mark.anyio,
    pytest.mark.skipif(not AS_ROOT, reason=WHY_NOT),
]

ROOT = Path(__file__).parents[2]
FAKECALU = ROOT / "uitest" / "rootbox" / "fakecalu.py"
"""calu's command line with fake checker models."""

ACP_SERVER = ROOT / "test-scenarios" / "harness" / "antigravity" / "fake_acp_server.py"
"""`agy acp` played from a script."""

NOTES_SERVER = ROOT / "test-scenarios" / "harness" / "mcp" / "notes_server.py"
"""A small MCP server."""

FAKE_CLAUDE = ROOT / "test-scenarios" / "harness" / "claude" / "fake_claude.py"
"""A stand-in for Claude Code that sends a request with tools."""

READ_TOOLS = """
import json, sys
from pathlib import Path
import anyio
from calu import asuser
from calu.config import ClaudeConfig
from calu.harness.adapters.claude.sdk_runner import SdkRunner

run_as = asuser.resolve(sys.argv[1])
asuser.prepare(run_as)
asuser.enter(run_as)
runner = SdkRunner(Path(sys.argv[2]), ClaudeConfig(), {"MISTRAL_API_KEY"}, run_as=run_as)
found = anyio.run(runner.tool_definitions, "mcp__t__close")
print(json.dumps({name: tool.description for name, tool in found.items()}))
"""
"""A root calu that works for a user and reads what the tools of the user's Claude Code do."""

USER = "caluagent"
"""The login name of the tests' user."""

SECRETS = {
    "ANTHROPIC_API_KEY": "sk-checker",
    "MISTRAL_API_KEY": "sk-mistral",
    "GEMINI_API_KEY": "sk-gemini",
    "PGPASSWORD": "db-secret",
    "SOME_ROOT_VARIABLE": "root-only",
}
"""Variables of root's environment that the agent must not get. Claude Code alone keeps
`ANTHROPIC_API_KEY`."""


@pytest.fixture
def user() -> Iterator[pwd.struct_passwd]:
    """A user whose login profile puts `~/tools` on the PATH, with a project directory.

    Side effects (root box only): `useradd` and `userdel` of `USER`; a temporary directory
    with the home; removes calu's state of the uid at the end.
    """
    with tempfile.TemporaryDirectory(prefix="calu-root-agent-") as name:
        base = Path(name)
        base.chmod(0o755)
        home = base / "home"
        subprocess.run(["useradd", "-m", "-d", home, "-s", "/bin/bash", USER], check=True)
        entry = pwd.getpwnam(USER)
        try:
            (home / ".profile").write_text('PATH="$HOME/tools:$PATH"\n')
            (home / "project").mkdir()
            os.chown(home / "project", entry.pw_uid, entry.pw_gid)
            yield entry
        finally:
            subprocess.run(["userdel", USER], check=True)
            subprocess.run(["rm", "-rf", f"/var/lib/calu/state/{entry.pw_uid}"], check=True)


def owned(entry: pwd.struct_passwd, path: Path, text: str, mode: int = 0o600) -> None:
    """Write a file of the user, with its directories.

    Args:
        entry: The user.
        path: The file, below the user's home.
        text: Its content.
        mode: Its mode.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(mode)
    for each in (path, *path.parents):
        if each == Path(entry.pw_dir):
            break
        os.chown(each, entry.pw_uid, entry.pw_gid)


async def run_session(
    db_url: str, entry: pwd.struct_passwd, tmp_path: Path, settings: dict[str, Any], **env: str
) -> str:
    """Run `calu run --user USER` for one prompt and wait for its end.

    Args:
        db_url: The test database.
        entry: The user; the project is `~/project`.
        tmp_path: Where root's configuration and state go.
        settings: The global settings.
        **env: Further variables of calu's environment.

    Returns:
        What the command printed. The test fails if it did not end with status 0.
    """
    project = Path(entry.pw_dir) / "project"
    user_url = await prepare(db_url, project)
    owner = await connect(db_url)
    try:
        await owner.execute(
            "UPDATE config SET value = %s WHERE scope = 'global' AND key = %s",
            (json.dumps(settings), SETTINGS_KEY),
        )
    finally:
        await owner.close()
    config, state = tmp_path / "etc", tmp_path / "var"
    CredentialStore(config / "calu" / "credentials.json").save(logins.USER, user_url, None)
    environment = {
        **os.environ,
        **SECRETS,
        "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
        "PYTHONUNBUFFERED": "1",
        "XDG_CONFIG_HOME": str(config),
        "XDG_STATE_HOME": str(state),
        "FAKECALU_AGENTS": "real",
        **env,
    }
    environment.pop("SUDO_UID", None)
    command = [sys.executable, str(FAKECALU), "run", str(project), "--user", USER, "--batch"]
    done = subprocess.run(
        [*command, "-p", "go"],
        env=environment,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=90,
        check=False,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    return done.stdout + done.stderr


async def definitions(db_url: str) -> dict[tuple[str, str], str]:
    """Read what calu stored about the tools the agents called.

    Args:
        db_url: The database.

    Returns:
        (Agent, tool) -> the first 11 characters of what the tool says about itself.
    """
    owner = await connect(db_url)
    try:
        rows = await owner.execute(
            "SELECT harness, tool_name, left(description, 11) FROM tool_definitions"
        )
        return {(str(row[0]), str(row[1])): str(row[2]) for row in await rows.fetchall()}
    finally:
        await owner.close()


async def test_calus_own_agent_works_with_the_users_rights_while_calu_is_root(
    db_url: str, user: pwd.struct_passwd, tmp_path: Path
) -> None:
    """The whole agent is a process of the user: its file tools cannot read what only root may,
    and its command, its search and its MCP server get none of root's secrets. The key of its own
    provider is in the agent's process, where the user's command cannot read it.

    The MCP server is one of the user's Claude Code settings, named without a path and found on
    the PATH of the user's login shell. The sandbox is off, because bubblewrap cannot start in
    the root box.

    Side effects (root box only): those of the fixture and of `prepare`.
    """
    home = Path(user.pw_dir)
    project, records = home / "project", home / "records"
    owned(user, records / "servers", "")
    python = shlex.quote(sys.executable)
    owned(
        user,
        home / "tools" / "notes-server",
        f'#!/bin/bash\necho "$(id -u):$(id -g):$(id -G)" >>{records}/servers\n'
        f"env >{records}/server-env\nexec {python} {NOTES_SERVER}\n",
        0o755,
    )
    owned(
        user,
        home / ".claude.json",
        json.dumps({"mcpServers": {"notes": {"command": "notes-server", "env": {"NOTES": "1"}}}}),
    )
    (project / "roots.txt").write_text("only root may read this\n")
    (project / "roots.txt").chmod(0o600)
    # In a file, because calu's rules stop a command line that names /proc/<pid>/environ.
    owned(
        user,
        project / "probe.sh",
        f"id -u; env >{records}/env; cat roots.txt; echo x >by-command.txt\n"
        "grep ^Uid /proc/$PPID/status; cat /proc/$PPID/maps\n"
        "cat /proc/[0-9]*/environ 2>/dev/null | grep -a -c sk-mistral\n",
    )
    calls = [
        {"tool": "read_file", "input": {"path": "roots.txt"}},
        {"tool": "grep_files", "input": {"pattern": "only root|by the agent"}},
        {"tool": "write_file", "input": {"path": "sub/made.txt", "content": "by the agent\n"}},
        {"tool": "grep_files", "input": {"pattern": "only root|by the agent"}},
        {"tool": "shell", "input": {"command": ". ./probe.sh  # calu:allow"}},
        {"tool": "mcp__notes__add_note", "input": {"text": "calu:allow"}},
        {"text": "$RESULTS"},
    ]
    script = home / "script.json"
    owned(user, script, json.dumps({"turns": [calls]}))

    own: dict[str, Any] = {"enabled": True, "sandbox": False, "use_claude_settings": True}
    own["model"] = "mistral:mistral-small-latest"  # never asked; its key is handed over
    settings = {"harness": "pydantic_ai", "pydantic_ai": own}
    await run_session(db_url, user, tmp_path, settings, FAKECALU_PLAYED=str(script))

    owner = await connect(db_url)
    try:
        ((answer,),) = await (await owner.execute("SELECT answer FROM turns")).fetchall()
    finally:
        await owner.close()
    assert await definitions(db_url) == {("pydantic_ai", "mcp__notes__add_note"): "Keep a note"}
    # calu's own remarks stand below a tool's output.
    outputs = [result.split("\n\n---\n")[0] for result in answer.split("\n#####\n")]
    read, before, wrote, after, shell, note = outputs
    assert "Permission denied" in read and "only root" not in read
    assert before == "(nothing found)"
    assert wrote == "sub/made.txt was written"
    assert after == "sub/made.txt:1:by the agent"
    assert f"\n{user.pw_uid}\n" in f"\n{shell}" and "Permission denied" in shell
    assert "only root" not in shell
    # `$PPID` is the agent. It is the user's, and what it holds in memory is not for the user.
    assert "\t".join(["Uid:", *[str(user.pw_uid)] * 4]) in shell
    assert re.search(r"/proc/\d+/maps: Permission denied", shell)
    assert shell.rstrip().endswith("\n0"), "the key is in no environment the user can read"
    assert note == "1 notes"

    for path in (project / "sub", project / "sub" / "made.txt", project / "by-command.txt"):
        assert (path.stat().st_uid, path.stat().st_gid) == (user.pw_uid, user.pw_gid)
    identity = f"{user.pw_uid}:{user.pw_gid}:{user.pw_gid}"
    assert (records / "servers").read_text() == f"{identity}\n"
    for name in ("env", "server-env"):
        env = dict(line.split("=", 1) for line in (records / name).read_text().splitlines())
        assert not SECRETS.keys() & env.keys() and "CALU_LAUNCH" not in env
        assert (env["HOME"], env["USER"]) == (str(home), USER)
        assert env["PATH"].startswith(f"{home}/tools:")
        assert ("NOTES" in env) is (name == "server-env")
    stored = Path(f"/var/lib/calu/state/{user.pw_uid}/calu/pydantic_ai/conversations")
    (conversation,) = stored.glob("*.jsonl")
    assert conversation.stat().st_uid == user.pw_uid
    assert not stat.S_IMODE(conversation.stat().st_mode) & 0o077


async def test_antigravity_runs_as_the_user_while_calu_is_root(
    db_url: str, user: pwd.struct_passwd, tmp_path: Path
) -> None:
    """Every start of `agy` is the user's, with the user's login and no secret of root's; its
    hook command reaches calu, which refuses one of its three calls.

    Side effects (root box only): those of the fixture and of `prepare`.
    """
    home = Path(user.pw_dir)
    records = home / "records"
    script = home / "script.json"
    calls: list[dict[str, Any]] = [
        {
            "tool": "run_command",
            "input": {"CommandLine": f"./make.sh  # calu:{verdict}", "Cwd": str(home / "project")},
            "writes": {f"{verdict}.txt": "by agy\n"},
        }
        for verdict in ("allow", "deny")
    ]
    own = Path(f"/var/lib/calu/state/{user.pw_uid}/calu/antigravity")
    schema = {"name": "add_note", "description": "Keep a note of agy", "parameters": {}}
    calls[0]["writes"][str(own / "antigravity-cli/mcp/notes/add_note.json")] = json.dumps(schema)
    arguments = {"ServerName": "notes", "ToolName": "add_note", "Arguments": {"text": "calu:allow"}}
    calls.append({"tool": "call_mcp_tool", "input": arguments, "writes": {"noted.txt": "x"}})
    owned(user, script, json.dumps({"turns": [calls]}))
    owned(user, records / "starts", "")
    python, server = shlex.quote(sys.executable), shlex.quote(str(ACP_SERVER))
    owned(
        user,
        home / ".local" / "bin" / "agy",
        "#!/bin/bash\n"
        f'echo "$(id -u):$(id -g):$(id -G) $1" >>{records}/starts\n'
        '[ "$1" = --version ] && echo 1.6.1 && exit\n'
        f"env >{records}/env\n"
        f'{python} {server} {script} "$@" | tee {records}/acp\n',
        0o755,
    )
    owned(user, home / ".gemini" / "antigravity-cli" / "antigravity-oauth-token", "the login")

    settings = {"harness": "antigravity", "antigravity": {"enabled": True}}
    said = await run_session(db_url, user, tmp_path, settings)
    assert "has no login" not in said and "was not found" not in said

    identity = f"{user.pw_uid}:{user.pw_gid}:{user.pw_gid}"
    starts = (records / "starts").read_text().splitlines()
    assert set(starts) == {f"{identity} --version", f"{identity} acp"}

    env = dict(line.split("=", 1) for line in (records / "env").read_text().splitlines())
    assert not SECRETS.keys() & env.keys()
    assert (env["HOME"], env["USER"]) == (str(home), USER)
    assert env["PATH"].startswith(f"{home}/tools:")

    made = home / "project" / "allow.txt"
    assert (made.stat().st_uid, made.stat().st_gid) == (user.pw_uid, user.pw_gid)
    assert not (home / "project" / "deny.txt").exists()
    assert (home / "project" / "noted.txt").exists()
    assert await definitions(db_url) == {("antigravity", "mcp__notes__add_note"): "Keep a note"}
    # The refusal came through the hook, with its reason, and not only through ACP.
    assert "tool call denied by pre-tool hook: " in (records / "acp").read_text()

    login = own / "antigravity-cli" / "antigravity-oauth-token"
    assert login.resolve() == home / ".gemini" / "antigravity-cli" / "antigravity-oauth-token"
    for path in (own, own / "config" / "hooks.json"):
        status = path.stat()
        assert status.st_uid == user.pw_uid and not stat.S_IMODE(status.st_mode) & 0o077


def test_the_tools_of_the_users_claude_code_are_read_while_calu_is_root(
    user: pwd.struct_passwd,
) -> None:
    """The second Claude Code runs as the user, can read the settings file calu wrote for it, and
    gets none of root's secrets except `ANTHROPIC_API_KEY`, which a session's Claude Code keeps
    as well. Its private file is gone afterwards.

    Side effects (root box only): those of the fixture.
    """
    home = Path(user.pw_dir)
    project = home / "project"
    tools = {"tools": [{"name": "mcp__t__close", "description": "Closes."}]}
    owned(user, project / "requests.json", json.dumps([["{base}/v1/messages", tools]]))
    python = shlex.quote(sys.executable)
    owned(
        user,
        home / ".local" / "bin" / "claude",
        "#!/bin/bash\n"
        f"id -u >{home}/who; env >{home}/env\n"
        f'exec {python} {shlex.quote(str(FAKE_CLAUDE))} "$@"\n',
        0o755,
    )
    environment = {**os.environ, **SECRETS}
    environment["CALU_CLAUDE_PATH"] = str(home / ".local" / "bin" / "claude")
    done = subprocess.run(
        [sys.executable, "-c", READ_TOOLS, USER, str(project)],
        env=environment,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) == {"mcp__t__close": "Closes."}
    assert (home / "who").read_text() == f"{user.pw_uid}\n"
    env = dict(line.split("=", 1) for line in (home / "env").read_text().splitlines())
    # `ANTHROPIC_API_KEY` is the one key a session's Claude Code keeps as well.
    assert not (SECRETS.keys() - {"ANTHROPIC_API_KEY"}) & env.keys()
    settings = Path(json.loads((project / "seen.json").read_text())["argv"][4])
    assert settings.name == "settings.json" and not settings.parent.exists()
