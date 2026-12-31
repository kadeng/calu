"""`calu upgrade` and the install record of `install.sh`, without a download or an install.

Single steps of `install.sh` run for real in bash, on folders below the test's directory and with
a fake `uv` where a step needs one. One test runs the whole script as a user, which refuses before
it installs anything. The test checkouts are made with the real git. Downloads and installers are
fakes; no network is used and nothing is installed.
"""

import os
import shlex
import subprocess
from pathlib import Path

import pytest

from calu import cli, upgrade

SCRIPT = Path(__file__).resolve().parents[2] / "install.sh"
"""The repository's `install.sh`."""

FORK = "https://github.com/someone/calu-fork"
"""A made-up fork."""


def record_with_install_sh(tmp_path: Path, *options: str) -> subprocess.CompletedProcess[str]:
    """Run `check_system` and `record_source` of `install.sh` as this (non-root) user.

    Side effects: runs bash with the script's functions (its last line, `main "$@"`, is left
    out, so nothing is installed); a fake `uv` below `tmp_path` answers `uv tool dir` with
    `tmp_path/tools`, and the record is written to `tmp_path/tools/calu`.

    Args:
        tmp_path: The test's directory.
        *options: The script's options.

    Returns:
        The finished bash process.
    """
    (tmp_path / "tools" / "calu").mkdir(parents=True)
    fake_uv = tmp_path / "uv"
    fake_uv.write_text(f'#!/bin/sh\necho "{tmp_path / "tools"}"\n')
    fake_uv.chmod(0o755)
    functions = SCRIPT.read_text().replace('\nmain "$@"\n', "\n")
    body = f'{functions}\nUV="{fake_uv}"\ncheck_system "$@"\nrecord_source\n'
    return subprocess.run(
        ["bash", "-c", body, "install.sh", *options],
        capture_output=True,
        text=True,
        check=False,
    )


def choose_with_install_sh(script: str, *options: str) -> subprocess.CompletedProcess[str]:
    """Run `check_system` and `choose_source` of `install.sh` without a terminal.

    Side effects: runs bash with the script's functions (its last line, `main "$@"`, is left
    out, so nothing is installed), `CALU_INSTALL_NONINTERACTIVE` set and no standard input; it
    runs git in the checkout around `script` and prints `SOURCE REF` at the end.

    Args:
        script: The path `choose_source` gets ("" for a script read from a pipe).
        *options: The script's options.

    Returns:
        The finished bash process.
    """
    functions = SCRIPT.read_text().replace('\nmain "$@"\n', "\n")
    body = f'{functions}\ncheck_system "$@"\nchoose_source "{script}"\necho "$SOURCE $REF"\n'
    return subprocess.run(
        ["bash", "-c", body, "install.sh", *options],
        capture_output=True,
        text=True,
        check=False,
        stdin=subprocess.DEVNULL,
        env={**os.environ, "CALU_INSTALL_NONINTERACTIVE": "1"},
    )


def checkout(tmp_path: Path, origin: str | None) -> Path:
    """Create a git checkout with one commit on the branch `feature/x` and an `install.sh`.

    Side effects: runs git below `tmp_path` (`git init`, a commit with a made-up author, and
    `git remote add origin` when `origin` is given).

    Args:
        tmp_path: The test's directory.
        origin: The origin URL, or None for none.

    Returns:
        The path of the checkout's `install.sh`.
    """
    repo = tmp_path / "fork"
    repo.mkdir()
    script = repo / "install.sh"
    script.write_text("#!/usr/bin/env bash\n")

    def git(*args: str) -> None:
        """Run git in the checkout, failing the test on an error."""
        subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
            cwd=repo,
            check=True,
            capture_output=True,
        )

    git("init", "-q", "-b", "feature/x")
    git("add", "install.sh")
    git("commit", "-q", "-m", "x")
    if origin is not None:
        git("remote", "add", "origin", origin)
    return script


def test_install_sh_from_a_checkout_takes_its_origin_at_the_current_branch(
    tmp_path: Path,
) -> None:
    """Without a terminal the first choice is taken; an SSH origin becomes https."""
    script = checkout(tmp_path, "git@github.com:someone/calu-fork.git")
    done = choose_with_install_sh(str(script))
    assert done.returncode == 0, done.stderr
    assert done.stdout.split() == [FORK, "feature/x"]
    assert "1) https://github.com/someone/calu-fork at feature/x" in done.stderr
    assert "no upstream branch" in done.stderr


def test_install_sh_from_a_checkout_without_origin_takes_the_checkout(tmp_path: Path) -> None:
    """The checkout itself at its HEAD commit, as file://."""
    script = checkout(tmp_path, None)
    done = choose_with_install_sh(str(script))
    assert done.returncode == 0, done.stderr
    source, ref = done.stdout.split()
    assert source == f"file://{script.parent}" and len(ref) == 40
    assert "1)" not in done.stderr


def test_install_sh_asks_nothing_with_a_source_and_warns_when_piped(tmp_path: Path) -> None:
    """--source given: the checkout is not looked at. Read from a pipe: the default, said."""
    script = checkout(tmp_path, FORK)
    given = choose_with_install_sh(str(script), "--source", "https://github.com/a/b")
    assert given.stdout.split() == ["https://github.com/a/b", "main"]
    assert "This script runs from" not in given.stderr
    piped = choose_with_install_sh("")
    assert piped.stdout.split() == [upgrade.DEFAULT_SOURCE, "main"]
    assert "cannot tell where it came from" in piped.stderr


def test_a_piped_install_sh_takes_no_file_named_main_for_itself(tmp_path: Path) -> None:
    """Inside a function bash calls a piped script `main`. A file `main` in the directory it
    runs in, here a checkout of another project, is not the script: the default source stays."""
    project = checkout(tmp_path, FORK).parent
    (project / "main").write_text("a compiled program\n")
    steps = SCRIPT.read_text()
    for step in ("require_root", "need_tools", "get_uv", "record_source", "build_codalu"):
        steps = steps.replace(f"\n    {step}", f"\n    : {step}")
    for step in ("add_sandbox", "offer_harnesses", "say_next", "offer_setup"):
        steps = steps.replace(f"\n    {step}\n", "\n")
    steps = steps.replace("\n    install_calu\n", '\n    echo "$SOURCE $REF"\n')
    done = subprocess.run(
        ["bash"],
        input=steps,
        cwd=project,
        capture_output=True,
        text=True,
        check=False,
        env={"PATH": "/usr/bin:/bin", "HOME": "/x", "CALU_INSTALL_NONINTERACTIVE": "1"},
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.split() == [upgrade.DEFAULT_SOURCE, "main"]
    assert "cannot tell where it came from" in done.stderr


@pytest.mark.parametrize(
    ("root", "own", "options", "goes_on", "says"),
    [
        (True, False, [], True, []),
        (False, False, [], False, ["nothing was installed"]),
        (False, False, ["--without-root"], True, ["warning: installing without root"]),
        (False, True, [], True, ["warning: installing without root"]),
        (True, False, ["--without-root"], False, ["run the script without sudo"]),
    ],
    ids=["root", "a user", "a user who asked for it", "a user who has calu", "both"],
)
def test_install_sh_installs_for_a_user_only_on_request_or_to_update(
    tmp_path: Path, root: bool, own: bool, options: list[str], goes_on: bool, says: list[str]
) -> None:
    """calu as root is the default (requirement 147). An installation a user has already is
    updated as before, so that `calu upgrade` does not stop working. A tool directory of uv
    without calu in it is no such installation."""
    (tmp_path / "tools" / ("calu" if own else "ruff")).mkdir(parents=True)
    uv = tmp_path / "bin" / "uv"
    uv.parent.mkdir()
    uv.write_text(f'#!/bin/sh\n[ "$*" = "tool dir" ] && echo "{tmp_path / "tools"}"\n')
    uv.chmod(0o755)
    functions = SCRIPT.read_text().replace('\nmain "$@"\n', "\n")
    is_root = f"is_root() {{ {'true' if root else 'false'}; }}"
    body = f'{functions}\n{is_root}\ncheck_system "$@"\nrequire_root "" "$@"\necho on'
    done = subprocess.run(
        ["bash", "-c", body, "install.sh", *options],
        capture_output=True,
        text=True,
        check=False,
        env={"PATH": f"{uv.parent}:/usr/bin:/bin", "HOME": str(tmp_path)},
    )
    assert (done.returncode, done.stdout) == ((0, "on\n") if goes_on else (1, ""))
    for text in says:
        assert text in done.stderr
    if not says:
        assert done.stderr == ""


@pytest.mark.skipif(os.geteuid() == 0, reason="the refusal is a user's")
@pytest.mark.parametrize("piped", [True, False])
@pytest.mark.parametrize("options", [[], ["--ref", "v1", "--source", "https://x.org/a;id"]])
def test_the_refusal_prints_both_commands_to_paste(
    tmp_path: Path, piped: bool, options: list[str]
) -> None:
    """Whoever means it can paste the second one: it has the options that were given, and the
    script takes them."""
    script = tmp_path / "my files" / "install.sh"
    script.parent.mkdir()
    script.write_text(SCRIPT.read_text())
    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path)}
    done = subprocess.run(
        ["bash", "-s", "--", *options] if piped else ["bash", str(script), *options],
        input=script.read_text() if piped else "",
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )
    assert done.returncode == 1 and done.stdout == ""
    as_root, as_user = [
        shlex.split(line) for line in done.stderr.splitlines() if line.startswith("    ")
    ]
    raw = "https://raw.githubusercontent.com/kadeng/calu/main/install.sh"
    curl = ["curl", "-fsSL", raw, "|"]
    if piped:
        assert as_root == [*curl, "sudo", "bash", *(["-s", "--", *options] if options else [])]
        assert as_user == [*curl, "bash", "-s", "--", *options, "--without-root"]
    else:
        assert as_root == ["sudo", "bash", str(script), *options]
        assert as_user == ["bash", str(script), *options, "--without-root"]


@pytest.mark.skipif(os.geteuid() == 0, reason="the record step as a user")
def test_install_sh_records_the_source_and_ref_it_installed(tmp_path: Path) -> None:
    """The default, and a fork at a branch; a source with white space is refused."""
    done = record_with_install_sh(tmp_path, "--source", FORK, "--ref", "feature/x")
    assert done.returncode == 0, done.stderr
    record = tmp_path / "tools" / "calu" / upgrade.RECORD_NAME
    assert record.read_text() == f"source={FORK}\nref=feature/x\n"
    assert not record.stat().st_mode & 0o022, "nobody but the owner may change it"
    found = upgrade.read_record(record, os.geteuid())
    assert found == upgrade.InstallSource(FORK, "feature/x", "recorded by install.sh")
    refused = record_with_install_sh(tmp_path / "b", "--source", "https://x y")
    assert refused.returncode != 0 and "--source takes a git repository URL" in refused.stderr


def test_the_source_comes_from_the_record_then_direct_url_then_the_default(
    tmp_path: Path,
) -> None:
    """An installation made before the record existed takes uv's direct_url.json."""
    old: dict[str, object] = {
        "url": FORK,
        "vcs_info": {"vcs": "git", "commit_id": "a" * 40, "requested_revision": "dev"},
    }
    assert upgrade.installed_source(tmp_path, None, old) == upgrade.InstallSource(
        FORK, "dev", "from direct_url.json"
    )
    assert upgrade.installed_source(tmp_path, None, {"url": "file:///src/calu"}) == (
        upgrade.InstallSource(upgrade.DEFAULT_SOURCE, upgrade.DEFAULT_REF, "the default")
    )
    (tmp_path / upgrade.RECORD_NAME).write_text("source=https://github.com/a/b\nref=v1\n")
    assert upgrade.installed_source(tmp_path, None, old).source == "https://github.com/a/b"


def test_a_record_others_may_write_or_without_a_ref_is_refused(tmp_path: Path) -> None:
    """Root runs what the record names, so only the installation's owner may write it."""
    record = tmp_path / upgrade.RECORD_NAME
    record.write_text(f"source={FORK}\nref=main\n")
    record.chmod(0o666)
    with pytest.raises(upgrade.UpgradeError, match="alone to write"):
        upgrade.read_record(record, os.geteuid())
    with pytest.raises(upgrade.UpgradeError, match="alone to write"):
        upgrade.read_record(record, os.geteuid() + 1)
    record.chmod(0o644)
    record.write_text(f"source={FORK}\n")
    with pytest.raises(upgrade.UpgradeError, match="no source or no ref"):
        upgrade.read_record(record, None)
    assert upgrade.read_record(tmp_path / "missing", None) is None


def test_only_the_installations_owner_may_upgrade_it() -> None:
    """Root's needs sudo; a user's must not be upgraded with sudo."""
    upgrade.check_rights(0, 0)
    upgrade.check_rights(1000, 1000)
    with pytest.raises(upgrade.UpgradeError, match="sudo calu upgrade"):
        upgrade.check_rights(0, 1000)
    with pytest.raises(upgrade.UpgradeError, match="without sudo"):
        upgrade.check_rights(1000, 0)


def test_calu_upgrade_downloads_the_recorded_branchs_script_and_runs_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The fork's recorded branch: install.sh comes from that branch and gets the same
    --source and --ref. `sys.prefix` is a folder below `tmp_path` owned by this user;
    the download and the run are fakes that record their arguments."""
    monkeypatch.setattr("sys.prefix", str(tmp_path))
    monkeypatch.setattr(upgrade, "direct_url", lambda: {})
    (tmp_path / upgrade.RECORD_NAME).write_text(f"source={FORK}\nref=feature/x\n")
    (tmp_path / upgrade.RECORD_NAME).chmod(0o644)
    fetched: list[str] = []
    ran: list[list[str]] = []

    def fetch(url: str) -> str:
        """Return a made-up script and record the address."""
        fetched.append(url)
        return "#!/usr/bin/env bash\necho fake\n"

    def run(args: list[str]) -> int:
        """Record the command and check that the script is there while it runs."""
        ran.append(args)
        assert Path(args[1]).read_text().startswith("#!/usr/bin/env bash")
        return 0

    args = cli.build_parser().parse_args(["upgrade"])
    cli.cmd_upgrade(args, None, fetch, run)  # type: ignore[arg-type]
    assert fetched == ["https://raw.githubusercontent.com/someone/calu-fork/feature/x/install.sh"]
    assert ran[0][0] == "bash" and ran[0][2:] == ["--source", FORK, "--ref", "feature/x"]
    assert not Path(ran[0][1]).exists(), "the downloaded script is removed afterwards"
    assert "recorded by install.sh" in capsys.readouterr().out
    # An installation made with a codalu option gets the same option again.
    for line, option in (("codalu=1", "--with-codalu"), ("codalu=0", "--without-codalu")):
        (tmp_path / upgrade.RECORD_NAME).write_text(f"source={FORK}\nref=feature/x\n{line}\n")
        cli.cmd_upgrade(args, None, fetch, run)  # type: ignore[arg-type]
        assert ran[-1][2:] == ["--source", FORK, "--ref", "feature/x", option]
    del fetched[1:], ran[1:]
    capsys.readouterr()
    other = cli.build_parser().parse_args(["upgrade", "--ref", "main", "--dry-run"])
    cli.cmd_upgrade(other, None, fetch, run)  # type: ignore[arg-type]
    assert len(fetched) == 1 and len(ran) == 1, "a dry run downloads and runs nothing"
    assert "at main (given on the command line)" in capsys.readouterr().out


def test_calu_upgrade_refuses_a_checkout_and_a_failed_script(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An editable install is updated with git; a script's failure is reported."""
    monkeypatch.setattr("sys.prefix", str(tmp_path))
    monkeypatch.setattr(upgrade, "direct_url", lambda: {"dir_info": {"editable": True}})
    args = cli.build_parser().parse_args(["upgrade"])
    with pytest.raises(cli.CliError, match="runs from a checkout"):
        cli.cmd_upgrade(args, None, lambda url: "", lambda a: 0)  # type: ignore[arg-type]
    monkeypatch.setattr(upgrade, "direct_url", lambda: {})
    with pytest.raises(cli.CliError, match="exit code 3"):
        cli.cmd_upgrade(args, None, lambda url: "#!/usr/bin/env bash\n", lambda a: 3)  # type: ignore[arg-type]


def test_upgrade_run_command_sets_skip_harnesses_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """`upgrade.run_command` sets `CALU_INSTALL_SKIP_HARNESSES=1` for the child process."""
    seen_env: dict[str, str] = {}

    class _Done:
        returncode = 0

    def fake_run(args: list[str], *, check: bool, env: dict[str, str]) -> _Done:
        """Record the child environment without running a subprocess."""
        assert check is False and args == ["bash", "install.sh"]
        seen_env.update(env)
        return _Done()

    monkeypatch.setattr(upgrade.subprocess, "run", fake_run)
    assert upgrade.run_command(["bash", "install.sh"]) == 0
    assert seen_env.get("CALU_INSTALL_SKIP_HARNESSES") == "1"


def offer_harnesses_with_install_sh(
    tmp_path: Path,
    answers: str,
    *options: str,
    installed_in_local_bin: tuple[str, ...] = (),
    installed_in_path: tuple[str, ...] = (),
    extra_env: dict[str, str] | None = None,
    override_snippet: str = "",
    installer_rc: int = 0,
) -> tuple[subprocess.CompletedProcess[str], str, list[str]]:
    """Run `check_system` and `offer_harnesses` of `install.sh` with fake TTY and installer.

    Side effects: runs bash in an isolated `HOME` and minimal `PATH` below `tmp_path`
    (containing standard `/bin`/`/usr/bin` utilities only, plus any fake CLIs named in
    `installed_in_path`); stubs `run_harness_installer` to record `(url, target_user)` into
    a log file below `tmp_path` instead of contacting the network.

    Args:
        tmp_path: Test directory.
        answers: Lines fed via `TTY_IN` to answer the prompts.
        *options: CLI options passed to `check_system`.
        installed_in_local_bin: CLI names to pre-create in fake `$HOME/.local/bin`.
        installed_in_path: CLI names to pre-create in a fake `PATH` directory.
        extra_env: Extra environment variables for the bash subprocess.
        override_snippet: Extra bash definitions evaluated before `offer_harnesses`
            (e.g. simulating `is_root` and `getent`).
        installer_rc: Exit code returned by the stubbed `run_harness_installer`.

    Returns:
        `(completed_process, tty_prompts_text, recorded_installer_calls)`.
    """
    fake_home = tmp_path / "home"
    local_bin = fake_home / ".local" / "bin"
    local_bin.mkdir(parents=True)
    path_bin = tmp_path / "path_bin"
    path_bin.mkdir()
    for name in installed_in_local_bin:
        exe = local_bin / name
        exe.write_text("#!/bin/sh\nexit 0\n")
        exe.chmod(0o755)
    for name in installed_in_path:
        exe = path_bin / name
        exe.write_text("#!/bin/sh\nexit 0\n")
        exe.chmod(0o755)
    tty_in = tmp_path / "tty_in"
    tty_out = tmp_path / "tty_out"
    calls_log = tmp_path / "calls.log"
    tty_in.write_text(answers)
    tty_out.write_text("")
    calls_log.write_text("")

    functions = SCRIPT.read_text().replace('\nmain "$@"\n', "\n")
    body = (
        f"{functions}\n"
        f'TTY_IN="{tty_in}"\n'
        f'TTY_OUT="{tty_out}"\n'
        "run_harness_installer() {\n"
        f'    printf "%s %s\\n" "$1" "$2" >>"{calls_log}"\n'
        f"    return {installer_rc}\n"
        "}\n"
        f"{override_snippet}\n"
        'check_system "$@"\n'
        "offer_harnesses\n"
    )
    env = {
        "HOME": str(fake_home),
        "PATH": f"{path_bin}:/usr/bin:/bin",
        "USER": os.environ.get("USER", "tester"),
    }
    if extra_env:
        env.update(extra_env)
    done = subprocess.run(
        ["bash", "-c", body, "install.sh", *options],
        capture_output=True,
        text=True,
        check=False,
        stdin=subprocess.DEVNULL,
        env=env,
    )
    calls = [line for line in calls_log.read_text().splitlines() if line.strip()]
    return done, tty_out.read_text(), calls


def test_offer_harnesses_defaults_no_and_installs_only_opted_in(tmp_path: Path) -> None:
    """Empty answers default to no; answering yes runs only the chosen vendor URL."""
    done, prompts, calls = offer_harnesses_with_install_sh(tmp_path / "default", "\n\n")
    assert done.returncode == 0, done.stderr
    assert "https://claude.ai/install.sh" in prompts
    assert "https://antigravity.google/cli/install.sh" in prompts
    assert calls == []

    done, prompts, calls = offer_harnesses_with_install_sh(tmp_path / "agy_only", "n\ny\n")
    assert done.returncode == 0, done.stderr
    assert len(calls) == 1
    assert calls[0].startswith("https://antigravity.google/cli/install.sh ")

    done, prompts, calls = offer_harnesses_with_install_sh(tmp_path / "both", "yes\ny\n")
    assert done.returncode == 0, done.stderr
    assert [line.split()[0] for line in calls] == [
        "https://claude.ai/install.sh",
        "https://antigravity.google/cli/install.sh",
    ]


def test_offer_harnesses_skips_already_installed_clis(tmp_path: Path) -> None:
    """CLIs already present in `~/.local/bin` or `PATH` are not prompted for."""
    done, prompts, calls = offer_harnesses_with_install_sh(
        tmp_path / "has_claude",
        "y\n",
        installed_in_local_bin=("claude",),
    )
    assert done.returncode == 0, done.stderr
    assert "claude.ai/install.sh" not in prompts
    assert "antigravity.google/cli/install.sh" in prompts
    assert [line.split()[0] for line in calls] == ["https://antigravity.google/cli/install.sh"]

    done, prompts, calls = offer_harnesses_with_install_sh(
        tmp_path / "has_both",
        "y\ny\n",
        installed_in_local_bin=("claude",),
        installed_in_path=("agy",),
    )
    assert done.returncode == 0, done.stderr
    assert prompts == ""
    assert calls == []


def test_offer_harnesses_skips_on_flag_env_and_failure_continues(tmp_path: Path) -> None:
    """`--no-harnesses`, `CALU_INSTALL_SKIP_HARNESSES`, `CALU_INSTALL_NONINTERACTIVE` skip;
    a failing upstream installer warns without failing `install.sh`."""
    for label, opts, env in (
        ("flag", ("--no-harnesses",), None),
        ("skip_env", (), {"CALU_INSTALL_SKIP_HARNESSES": "1"}),
        ("noninteractive", (), {"CALU_INSTALL_NONINTERACTIVE": "1"}),
    ):
        done, prompts, calls = offer_harnesses_with_install_sh(
            tmp_path / label, "y\ny\n", *opts, extra_env=env
        )
        assert done.returncode == 0, done.stderr
        assert prompts == "" and calls == []

    done, _, calls = offer_harnesses_with_install_sh(tmp_path / "fail_ok", "y\ny\n", installer_rc=1)
    assert done.returncode == 0, done.stderr
    assert len(calls) == 2
    assert "warning: Claude Code CLI install did not finish" in done.stderr
    assert "warning: Antigravity CLI install did not finish" in done.stderr


def test_offer_harnesses_under_root_drops_to_sudo_user_or_skips(tmp_path: Path) -> None:
    """Simulated root without `SUDO_USER` skips; with `SUDO_USER` checks and installs as
    that user, never as root."""
    done, prompts, calls = offer_harnesses_with_install_sh(
        tmp_path / "bare_root",
        "y\ny\n",
        override_snippet="is_root() { return 0; }",
    )
    assert done.returncode == 0, done.stderr
    assert prompts == "" and calls == []
    assert "without an invoking user" in done.stderr

    alice_home = tmp_path / "alice_home"
    (alice_home / ".local" / "bin").mkdir(parents=True)
    # Pre-install `claude` for alice so only `agy` is offered.
    alice_claude = alice_home / ".local" / "bin" / "claude"
    alice_claude.write_text("#!/bin/sh\nexit 0\n")
    alice_claude.chmod(0o755)
    override = (
        "is_root() { return 0; }\n"
        f'getent() {{ printf "alice:x:1001:1001::%s:/bin/bash\\n" "{alice_home}"; }}\n'
        "sudo() { return 1; }\n"
    )
    done, prompts, calls = offer_harnesses_with_install_sh(
        tmp_path / "sudo_alice",
        "y\n",
        extra_env={"SUDO_USER": "alice"},
        override_snippet=override,
        installed_in_path=("sudo",),
    )
    assert done.returncode == 0, done.stderr
    assert "claude.ai/install.sh" not in prompts
    assert "for alice from https://antigravity.google/cli/install.sh" in prompts
    assert calls == ["https://antigravity.google/cli/install.sh alice"]


def test_clear_stale_commands_removes_calus_links_only(tmp_path: Path) -> None:
    """Links into `ROOT_HOME`, left by an installation that broke off, are removed for both of
    calu's commands. A file of the same name that is not calu's stops the script and stays."""
    root_home = tmp_path / "root_home"
    root_bin = tmp_path / "root_bin"
    root_home.mkdir()
    root_bin.mkdir()
    for name in ("calu", "calu-claude"):
        (root_bin / name).symlink_to(root_home / "calu" / "bin" / name)
    functions = SCRIPT.read_text().replace('\nmain "$@"\n', "\n")
    body = f'{functions}\nROOT_HOME="{root_home}"\nROOT_BIN="{root_bin}"\nclear_stale_commands\n'
    done = subprocess.run(["bash", "-c", body], capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr
    for name in ("calu", "calu-claude"):
        assert not (root_bin / name).exists() and not (root_bin / name).is_symlink()

    foreign = root_bin / "calu-claude"
    foreign.write_text("#!/bin/sh\n")
    refused = subprocess.run(["bash", "-c", body], capture_output=True, text=True, check=False)
    assert refused.returncode != 0
    assert "calu-claude" in refused.stderr and foreign.exists()


@pytest.mark.parametrize("works", [True, False])
def test_a_failed_update_as_root_keeps_the_commands(tmp_path: Path, works: bool) -> None:
    """`install_calu` deletes calu's links before uv runs. When uv fails, the link whose
    program is still there comes back, and the stale one does not. When uv succeeds, the links
    are the ones uv made. A stand-in for uv plays both, and nothing needs root."""
    root_home, root_bin = tmp_path / "root_home", tmp_path / "root_bin"
    write_calu(root_home / "calu" / "bin", "old")
    write_calu(root_home / "new", "new")
    root_bin.mkdir()
    old = root_home / "calu" / "bin" / "calu"
    (root_bin / "calu").symlink_to(old)
    (root_bin / "calu-claude").symlink_to(root_home / "gone" / "calu-claude")
    uv = tmp_path / "uv"
    installs = f'ln -s "{root_home}/new/calu" "$UV_TOOL_BIN_DIR/calu"' if works else "exit 2"
    uv.write_text(f"#!/bin/sh\n{installs}\n")
    uv.chmod(0o755)
    functions = SCRIPT.read_text().replace('\nmain "$@"\n', "\n")
    setup = [f'ROOT_HOME="{root_home}" ROOT_BIN="{root_bin}" UV="{uv}"', "SOURCE=x REF=main"]
    body = "\n".join([functions, "is_root() { return 0; }", *setup, "install_calu"])
    done = subprocess.run(["bash", "-c", body], capture_output=True, text=True, check=False)
    assert done.returncode == (0 if works else 2), done.stderr
    assert (root_bin / "calu").readlink() == (root_home / "new" / "calu" if works else old)
    assert not (root_bin / "calu-claude").is_symlink()


def finish_with_install_sh(
    tmp_path: Path, bin_dir: Path | str, path: str = "", root: bool = False, codalu: str = "try"
) -> subprocess.CompletedProcess[str]:
    """Run `say_next` and `offer_setup` of `install.sh`, with yes as the answer to its question.

    Side effects: writes below `tmp_path` a `uv` that names `bin_dir` as the directory of its
    commands, and runs bash with `tmp_path/home` as HOME.

    Args:
        tmp_path: The test's directory.
        bin_dir: What `uv tool dir --bin` answers.
        path: A directory to have on the PATH as well.
        root: Whether the script takes itself for root, with `tmp_path/root_bin` as ROOT_BIN.
        codalu: What the build before left in CODALU: "failed" if codalu could not be built.

    Returns:
        The finished bash process.
    """
    uv = tmp_path / "uv"
    uv.write_text(f'#!/bin/sh\n[ "$*" = "tool dir --bin" ] && echo "{bin_dir}"\n')
    uv.chmod(0o755)
    functions = SCRIPT.read_text().replace('\nmain "$@"\n', "\n")
    # The terminal is a file with the answer yes, so that the offered `calu setup` runs.
    (tmp_path / "tty").write_text("y\n")
    functions = functions.replace("</dev/tty", f'<"{tmp_path}/tty"')
    functions = functions.replace(">/dev/tty", ">/dev/null")
    setup = [f'UV="{uv}"', f"is_root() {{ {'true' if root else 'false'}; }}"]
    setup.append(f'ROOT_BIN="{tmp_path / "root_bin"}"; CODALU="{codalu}"')
    return subprocess.run(
        ["bash", "-c", "\n".join([functions, *setup, "say_next", "offer_setup"])],
        capture_output=True,
        text=True,
        check=False,
        env={"HOME": str(tmp_path / "home"), "PATH": f"{path}:/usr/bin:/bin"},
    )


def write_calu(directory: Path, version: str) -> None:
    """Write a `calu` that says its version, and with `setup` that it set something up."""
    directory.mkdir(parents=True)
    calu = directory / "calu"
    calu.write_text(f'#!/bin/sh\n[ "$1" = setup ] && echo "setup of {version}" || echo {version}\n')
    calu.chmod(0o755)


def test_the_installer_ends_with_a_warning_when_codalu_is_missing(tmp_path: Path) -> None:
    """The reason of the failed build is far up by then, and calu works on without a word."""
    directory = tmp_path / "home" / "bin"
    write_calu(directory, "new")
    warning = "warning: without codalu, which could not be built."
    assert warning in finish_with_install_sh(tmp_path, directory, codalu="failed").stderr
    assert warning not in finish_with_install_sh(tmp_path, directory).stderr


def test_the_installer_ends_with_the_calu_where_uv_put_it(tmp_path: Path) -> None:
    """With UV_TOOL_BIN_DIR or XDG_BIN_HOME uv puts the command elsewhere than `~/.local/bin`.
    An old calu there is neither reported nor run. The PATH hint names uv's directory, and
    goes away when that is on the PATH. As root the command is in ROOT_BIN."""
    elsewhere = tmp_path / "home" / "bin"
    write_calu(elsewhere, "new")
    write_calu(tmp_path / "home" / ".local" / "bin", "old")
    done = finish_with_install_sh(tmp_path, elsewhere)
    assert done.returncode == 0, done.stderr
    assert "done: new\n" in done.stderr and done.stdout == "setup of new\n"
    assert f"add {elsewhere} to your PATH" in done.stderr
    done = finish_with_install_sh(tmp_path, elsewhere, path=str(elsewhere))
    assert "done: new\n" in done.stderr and "to your PATH" not in done.stderr

    write_calu(tmp_path / "root_bin", "other")
    done = finish_with_install_sh(tmp_path, elsewhere, root=True)
    assert "done: other\n" in done.stderr and done.stdout == "setup of other\n"

    missing = finish_with_install_sh(tmp_path, tmp_path / "empty")
    assert missing.returncode == 1
    assert f"{tmp_path / 'empty'}/calu is missing" in missing.stderr


def test_the_path_hint_knows_other_spellings_of_uvs_directory(tmp_path: Path) -> None:
    """uv answers `$XDG_DATA_HOME/../bin` as it stands, and keeps a trailing slash. The hint does
    not come while that directory is on the PATH, also through a link, and else names it plainly.
    With a linked data directory `..` leads to the directory above the link's target, so
    `~/.local/bin` is another one then."""
    local = tmp_path / "home" / ".local"
    write_calu(local / "bin", "new")
    (local / "share").mkdir()
    (tmp_path / "link").symlink_to(local / "bin")
    for answer in (f"{local}/share/../bin", f"{local}/bin/"):
        for path in (f"{local}/bin", f"{local}/bin/", f"{tmp_path}/link"):
            done = finish_with_install_sh(tmp_path, answer, path=path)
            assert "done: new\n" in done.stderr and "to your PATH" not in done.stderr, answer
        done = finish_with_install_sh(tmp_path, answer, path=f"{local}/share")
        assert f"add {local}/bin to your PATH" in done.stderr

    write_calu(tmp_path / "data" / "bin", "linked")
    (tmp_path / "data" / "share").mkdir()
    (local / "linked").symlink_to(tmp_path / "data" / "share")
    done = finish_with_install_sh(tmp_path, f"{local}/linked/../bin", path=f"{local}/bin")
    assert "done: linked\n" in done.stderr
    assert f"add {tmp_path}/data/bin to your PATH" in done.stderr
