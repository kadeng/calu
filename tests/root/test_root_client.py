"""A client as real root asks the user password once and keeps the login in memory (D249, D265).

`calu attach --sudo` holds its database login (the user login, the role `calu_admin`) before
it switches to the user's file identity. Afterwards root's credential store is closed to it.
Every database feature of the full-screen client runs with the held login, without a dialog.
The test runs that part of the client in a process of its own, because the switch lasts for
the rest of a process. It runs against the box's test server, whose owner is not a superuser
(the case of a managed database).
"""

import json
import os
import subprocess
import sys
import tempfile
import textwrap
from collections.abc import Iterator
from pathlib import Path

import pytest

from calu import logins
from calu.credentials import CredentialStore
from calu.db import connect, place
from calu.db.target import Target
from calu.setup import set_user_password, setup, user_login
from tests.root.box import AS_ROOT, OTHER_UID, WHY_NOT

pytestmark = [pytest.mark.root, pytest.mark.skipif(not AS_ROOT, reason=WHY_NOT)]

PASSWORD = "typed once"

CLIENT = """
    import json, os, subprocess, sys
    from pathlib import Path
    import anyio
    from calu import asuser, cli
    from calu.credentials import CredentialStore
    from calu.tui.adminaccess import StoreAdmin

    store = CredentialStore(Path({store!r}))
    asked = []

    def answer(prompt, confirm=False):
        asked.append(prompt)
        return bytearray({password!r}.encode())

    cli.read_password = answer
    problem = cli._hold_for_client(store, True)
    held = cli._held[0]
    run_as = asuser.resolve("{uid}:{uid}", Path({state!r}))
    asuser.prepare(run_as, Path({state!r}))
    asuser.enter(run_as, Path({state!r}))
    try:
        store.path.read_bytes()
        store_after = "read"
    except PermissionError:
        store_after = "refused"
    access = StoreAdmin(store, database=held)

    async def use():
        rows = await access.sessions(None)
        saved = await access.save_instructions("command", "Saved by the root client.", None)
        mode = await access.set_honesty_mode("track", None, None)
        return len(rows), saved.version, mode.mode

    count, version, mode = anyio.run(use)
    child = subprocess.run(["env"], capture_output=True, text=True, **asuser.child())
    print(json.dumps({{
        "problem": problem,
        "asked": len(asked),
        "role": held.user,
        "needs_password": access.needs_password(),
        "store_after": store_after,
        "sessions": count,
        "version": version,
        "mode": mode,
        "in_environment": {password!r} in "".join(os.environ.values()),
        "in_child": {password!r} in child.stdout,
    }}))
"""
"""The client's part, filled in with `str.format`."""


@pytest.fixture
def state_root() -> Iterator[Path]:
    """A state root every user can enter, for `asuser.prepare`."""
    with tempfile.TemporaryDirectory(prefix="calu-root-client-") as name:
        path = Path(name)
        path.chmod(0o755)
        yield path


@pytest.mark.db
@pytest.mark.anyio
@pytest.mark.parametrize("found_by", ["store", "place-file"])
async def test_one_user_password_serves_every_database_feature_after_the_switch(
    db_url: str, tmp_path: Path, state_root: Path, found_by: str
) -> None:
    """D249, D265: the user password is asked once, and the client holds `calu_admin`.

    `store`: the password opens root's `user` entry. `place-file`: root's store holds no
    login. The place file names the database without a secret (root's calu was set up with a
    user password), and the database accepts the typed password for `calu_admin`. Either way
    the client asks nothing again. Three features stand for all of them: the session list,
    saving a checker's instructions and setting the honesty mode.

    Side effects (root box only): the test database's schema, roles and user password; a
    saved instruction of the command checker and the honesty mode `track` in that database;
    a store and a place file below `tmp_path`; a process that switches to the unprivileged uid.
    """
    owner = await connect(db_url)
    try:
        await setup(owner, db_url, "test:model")
        await set_user_password(owner, PASSWORD)
    finally:
        await owner.close()
    store = CredentialStore(tmp_path / "etc" / "calu" / "credentials.json")
    place_file = tmp_path / "lib" / "database.json"
    if found_by == "store":
        login = user_login(Target.parse(db_url), PASSWORD)
        store.save(logins.USER, login.dump(), PASSWORD)
    else:
        place.write(Target.parse(db_url), place_file)
    code = CLIENT.format(
        store=str(store.path), password=PASSWORD, uid=OTHER_UID, state=str(state_root)
    )
    environment = dict(os.environ) | {
        place.PATH_ENV: str(place_file) if found_by == "place-file" else "/nonexistent"
    }
    done = subprocess.run(
        [sys.executable, "-c", textwrap.dedent(code)],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
        env=environment,
    )
    assert done.returncode == 0, done.stderr
    seen = json.loads(done.stdout.strip().splitlines()[-1])
    assert seen == {
        "problem": None,
        "asked": 1,
        "role": "calu_admin",
        "needs_password": False,
        "store_after": "refused",
        "sessions": 0,
        "version": seen["version"],
        "mode": "track",
        "in_environment": False,
        "in_child": False,
    }
