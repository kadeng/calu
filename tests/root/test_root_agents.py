"""Whole sessions of a root calu whose agent is not Claude Code and runs as a user (D363).

`uitest/rootbox/fakecalu.py` is calu's command line with fake checker models; with
`FAKECALU_AGENTS=real` the agent is calu's real adapter. The tests make a user of their own
with a home directory and a login profile, and remove it afterwards.
"""

import json
import os
import pwd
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

USER = "caluagent"
"""The login name of the tests' user."""

SECRETS = {
    "ANTHROPIC_API_KEY": "sk-checker",
    "MISTRAL_API_KEY": "sk-mistral",
    "GEMINI_API_KEY": "sk-gemini",
    "PGPASSWORD": "db-secret",
    "SOME_ROOT_VARIABLE": "root-only",
}
"""Variables of root's environment that the agent must not get."""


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
        timeout=180,
        check=False,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    return done.stdout + done.stderr


async def test_antigravity_runs_as_the_user_while_calu_is_root(
    db_url: str, user: pwd.struct_passwd, tmp_path: Path
) -> None:
    """Every start of `agy` is the user's, with the user's login and no secret of root's; its
    hook command reaches calu, which refuses one of its two calls.

    Side effects (root box only): those of the fixture and of `prepare`.
    """
    home = Path(user.pw_dir)
    records = home / "records"
    script = home / "script.json"
    calls = [
        {
            "tool": "run_command",
            "input": {"CommandLine": f"./make.sh  # calu:{verdict}", "Cwd": str(home / "project")},
            "writes": {f"{verdict}.txt": "by agy\n"},
        }
        for verdict in ("allow", "deny")
    ]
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
    # The refusal came through the hook, with its reason, and not only through ACP.
    assert "tool call denied by pre-tool hook: " in (records / "acp").read_text()

    own = Path(f"/var/lib/calu/state/{user.pw_uid}/calu/antigravity")
    login = own / "antigravity-cli" / "antigravity-oauth-token"
    assert login.resolve() == home / ".gemini" / "antigravity-cli" / "antigravity-oauth-token"
    for path in (own, own / "config" / "hooks.json"):
        status = path.stat()
        assert status.st_uid == user.pw_uid and not stat.S_IMODE(status.st_mode) & 0o077
