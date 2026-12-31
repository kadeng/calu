"""The step of `install.sh` that builds codalu, and the Rust compiler it takes for it.

The script's own functions run in bash. `uv`, the tool environment's `python`, `rustup`,
`cargo`, `rustc`, `curl`, `cc` and the downloaded `rustup-init` are stand-ins. Those for
`rustup`, `cargo`, `curl` and `rustup-init` append their arguments to a log. `git` and the
system's tools are the real ones. So no network is used and nothing is installed outside the
test's directory, and a test reads from the log which Rust installation the script took and
what it asked of it.

    source/                  a git repository with lib/codalu/marker and a rust-toolchain.toml
                             that pins PINNED
    path/                    the stand-ins, first on the PATH; the rest of the PATH has no
                             rustup, cargo or rustc
    home/                    HOME; a test asserts what the script wrote there
    calls.log                one line per call of a stand-in that logs
"""

import hashlib
import os
import re
import subprocess
import venv
from dataclasses import dataclass
from pathlib import Path

import pytest

from calu import upgrade
from tests.unit.test_upgrade import SCRIPT

PINNED = "1.70.0"
"""The Rust version the made-up source pins. It is not the one calu's repository pins, so a
test shows that the script reads the file."""

BUILD = "build --locked --release --quiet --config profile.release.strip=true"
"""The arguments the script gives cargo."""

pytestmark = pytest.mark.skipif(os.geteuid() == 0, reason="the build step as a user")


@dataclass(frozen=True)
class Installed:
    """What one run of the build step left."""

    done: subprocess.CompletedProcess[str]
    """The finished bash process."""
    calls: list[str]
    """The log lines of this run, with the test's directory written as `TMP`."""
    home: Path
    """The HOME of the run."""
    program: Path
    """Where the built program goes: `_bin/codalu` in the made-up package."""
    record: Path
    """The install record."""


def pinned_rustup() -> str:
    """Return the rustup version `install.sh` pins (`RUSTUP_VERSION`)."""
    found = re.search(r'^RUSTUP_VERSION="([0-9.]+)"$', SCRIPT.read_text(), re.MULTILINE)
    assert found is not None
    return found[1]


def install(
    tmp_path: Path,
    *options: str,
    rustup: bool = False,
    cargo: str = "",
    builds: bool = True,
    root: bool = False,
    wrong_hash: bool = False,
    python: str = "",
    cwd: Path | None = None,
) -> Installed:
    """Run `check_system`, `record_source` and `build_codalu` of `install.sh` with stand-ins.

    Side effects: writes the source repository (once per directory), the stand-ins and the
    log below `tmp_path`, and runs bash. A second call with the same directory keeps what
    the first one left below `home` and `root`, and starts a new log.

    Args:
        tmp_path: The directory of this installation.
        *options: Options for the script, after `--source`.
        rustup: Whether a `rustup` is on the PATH.
        cargo: The version of the `cargo` and `rustc` on the PATH; "" for none.
        builds: Whether cargo succeeds, whichever stand-in runs it.
        root: Whether the script takes itself for root, with `tmp_path/root` as ROOT_HOME.
        wrong_hash: Whether the script's pinned hash differs from the download's.
        python: The shell line that stands for the tool environment's `python`; "" for one that
            prints the made-up package's directory whatever it is asked.
        cwd: The directory the script runs in; None for this process's.

    Returns:
        The process, the log, and the places a test looks at.
    """
    source, path, home, log = (tmp_path / n for n in ("source", "path", "home", "calls.log"))
    package = tmp_path / "package"
    tools = tmp_path / "root" if root else tmp_path / "tools"
    if not source.exists():
        (source / "lib" / "codalu").mkdir(parents=True)
        (source / "lib" / "codalu" / "marker").write_text("built from the source\n")
        (source / "lib" / "codalu" / "rust-toolchain.toml").write_text(
            f'# made up\n[toolchain]\nchannel = "{PINNED}"\nprofile = "minimal"\n'
        )
        (source / "scripts").mkdir()
        (source / "scripts" / "get-type-checkers.sh").write_text(
            '[ -e "$HOME/no-network" ] && exit 1\necho checkers >"$1/rust-analyzer"\n'
        )
        for command in (["init", "-q", "-b", "main"], ["add", "."], ["commit", "-q", "-m", "x"]):
            subprocess.run(
                ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *command],
                cwd=source,
                check=True,
                capture_output=True,
            )
        home.mkdir()
        package.mkdir()
    log.write_text("")
    build = "mkdir -p target/release && cp marker target/release/codalu" if builds else "exit 1"

    def a_rustup(name: str) -> str:
        """Return the text of a rustup stand-in that logs under `name`.

        Args:
            name: The first word of its log lines.

        Returns:
            A script that accepts `toolchain install` and runs the build for
            `run VERSION cargo ...`.
        """
        return (
            f'echo "{name}[${{RUSTUP_HOME:-}}] $*" >>"{log}"\n'
            f'case "$1" in\n    run) {build} ;;\nesac'
        )

    own = tmp_path / "own-rustup"
    download = tmp_path / "rustup-init.download"
    programs = {
        tmp_path / "uv": f'echo "{tmp_path / "tools"}"',
        tools / "calu" / "bin" / "python": python or f'echo "{package}"',
        path / "cc": "exit 0",
        path / "curl": f'echo "curl $3" >>"{log}"\ncp "{download}" "$2"',
        own: a_rustup("own-rustup"),
        download: (
            f'echo "rustup-init[$RUSTUP_HOME|$CARGO_HOME] $*" >>"{log}"\n'
            f'mkdir -p "$CARGO_HOME/bin" && cp "{own}" "$CARGO_HOME/bin/rustup"'
        ),
    }
    if rustup:
        programs[path / "rustup"] = a_rustup("rustup")
    if cargo:
        programs[path / "cargo"] = f'echo "cargo $*" >>"{log}"\n{build}'
        programs[path / "rustc"] = f'echo "rustc {cargo} (made up)"'
    for program, body in programs.items():
        program.parent.mkdir(parents=True, exist_ok=True)
        program.write_text(f"#!/bin/sh\n{body}\n")
        program.chmod(0o755)
    for name in ("rustup", "cargo", "rustc"):
        if path / name not in programs:
            (path / name).unlink(missing_ok=True)
    digest = "0" * 64 if wrong_hash else hashlib.sha256(download.read_bytes()).hexdigest()
    setup = [
        f'UV="{tmp_path / "uv"}"',
        f'RUSTUP_SHA256_X86_64="{digest}"',
        f'RUSTUP_SHA256_AARCH64="{digest}"',
    ]
    if root:
        setup += ["is_root() { return 0; }", f'ROOT_HOME="{tmp_path / "root"}"']
    functions = SCRIPT.read_text().replace('\nmain "$@"\n', "\n")
    body = "\n".join([functions, *setup, 'check_system "$@"', "record_source", "build_codalu"])
    without_rust = [
        folder
        for folder in os.environ["PATH"].split(os.pathsep)
        if not any((Path(folder) / name).exists() for name in ("rustup", "cargo", "rustc"))
    ]
    environ = {k: v for k, v in os.environ.items() if k not in ("XDG_STATE_HOME", "RUSTUP_HOME")}
    environ.update(HOME=str(home), PATH=os.pathsep.join([str(path), *without_rust]))
    done = subprocess.run(
        ["bash", "-c", body, "install.sh", "--source", f"file://{source}", *options],
        capture_output=True,
        text=True,
        check=False,
        env=environ,
        cwd=cwd,
    )
    calls = log.read_text().replace(str(tmp_path), "TMP").splitlines()
    return Installed(
        done, calls, home, package / "_bin" / "codalu", tools / "calu" / upgrade.RECORD_NAME
    )


def test_a_user_s_rustup_gets_the_pinned_version_beside_its_toolchains(tmp_path: Path) -> None:
    """With `rustup` on the PATH the script asks it for the version the source pins and
    builds with that one. It asks for nothing else: no default toolchain, no update of
    rustup. A `cargo` of another version on the same PATH is not run. The program lands in
    calu's package, the record names no codalu option, and HOME stays empty."""
    result = install(tmp_path, rustup=True, cargo="1.60.0")
    assert result.done.returncode == 0, result.done.stderr
    assert result.calls == [
        f"rustup[] toolchain install {PINNED} --profile minimal --no-self-update",
        f"rustup[] run {PINNED} cargo {BUILD}",
    ]
    assert result.program.read_text() == "built from the source\n"
    assert os.access(result.program, os.X_OK)
    assert result.record.read_text().endswith("ref=main\n")
    found = upgrade.read_record(result.record, os.geteuid())
    assert found is not None and found.codalu is None
    assert list(result.home.iterdir()) == []


def test_a_cargo_of_the_pinned_version_is_used_and_one_of_another_version_is_not(
    tmp_path: Path,
) -> None:
    """Without rustup, a `cargo` whose `rustc` has the pinned version builds codalu, and
    nothing is downloaded. With a `cargo` of another version the script downloads rustup,
    installs it into `~/.local/state/calu/rust` with `--no-modify-path`, lets it install
    the pinned version there and builds with that; the other `cargo` is not run. That
    directory is gone when the script ends, and HOME holds nothing else of Rust. A second
    run downloads rustup again."""
    same = install(tmp_path / "same", cargo=PINNED)
    assert same.done.returncode == 0, same.done.stderr
    assert same.calls == [f"cargo {BUILD}"]
    assert list(same.home.iterdir()) == []

    other = install(tmp_path / "other", cargo="1.69.0")
    assert other.done.returncode == 0, other.done.stderr
    own = "TMP/home/.local/state/calu/rust"
    version = pinned_rustup()
    assert other.calls == [
        f"curl https://static.rust-lang.org/rustup/archive/{version}/"
        f"{os.uname().machine}-unknown-linux-gnu/rustup-init",
        f"rustup-init[{own}/rustup|{own}/cargo] -y -q --no-modify-path --profile minimal "
        "--default-toolchain none",
        f"own-rustup[{own}/rustup] toolchain install {PINNED} --profile minimal --no-self-update",
        f"own-rustup[{own}/rustup] run {PINNED} cargo {BUILD}",
    ]
    assert other.program.read_text() == "built from the source\n"
    assert [entry.name for entry in other.home.iterdir()] == [".local"]
    assert list((other.home / ".local" / "state" / "calu").iterdir()) == []

    again = install(tmp_path / "other", cargo="1.69.0")
    assert again.done.returncode == 0, again.done.stderr
    assert again.calls == other.calls


def test_a_rustup_download_with_another_hash_is_not_run(tmp_path: Path) -> None:
    """A downloaded `rustup-init` whose SHA-256 is not the pinned one is never started,
    and it is deleted with calu's own Rust directory. Without an option that is a warning:
    the script ends with 0 and no program. With `--with-codalu` it ends with an error, and
    the record has `codalu=1`."""
    warned = install(tmp_path / "a", wrong_hash=True)
    assert warned.done.returncode == 0
    assert "does not have the SHA-256 written in this script; it was not run" in warned.done.stderr
    assert "warning: codalu could not be built" in warned.done.stderr
    assert len(warned.calls) == 1 and warned.calls[0].startswith("curl ")
    assert not warned.program.exists()
    assert not (warned.home / ".local" / "state" / "calu" / "rust").exists()

    required = install(tmp_path / "b", "--with-codalu", wrong_hash=True)
    assert required.done.returncode != 0
    assert "error: codalu could not be built; calu itself is installed" in required.done.stderr
    assert required.record.read_text().endswith("ref=main\ncodalu=1\n")
    found = upgrade.read_record(required.record, os.geteuid())
    assert found is not None and found.codalu is True


def test_root_takes_its_own_rust_and_none_from_the_path(tmp_path: Path) -> None:
    """As root the script runs neither the `rustup` nor the `cargo` on the PATH, though the
    cargo has the pinned version: one in a user's directory would run that user's code as
    root. It installs its own below ROOT_HOME and builds with it."""
    result = install(tmp_path, rustup=True, cargo=PINNED, root=True)
    assert result.done.returncode == 0, result.done.stderr
    own = "TMP/root/rust"
    assert [call.split(" ")[0] for call in result.calls] == [
        "curl",
        f"rustup-init[{own}/rustup|{own}/cargo]",
        f"own-rustup[{own}/rustup]",
        f"own-rustup[{own}/rustup]",
    ]
    assert result.calls[-1] == f"own-rustup[{own}/rustup] run {PINNED} cargo {BUILD}"
    assert result.program.read_text() == "built from the source\n"
    assert list(result.home.iterdir()) == [] and not (tmp_path / "root" / "rust").exists()


def test_without_codalu_builds_nothing_and_a_failed_build_is_a_warning(tmp_path: Path) -> None:
    """`--without-codalu` downloads nothing, starts neither rustup nor cargo, and records
    `codalu=0`. Without an option a build that fails is a warning: the script ends with 0,
    says what a session does without the program, and leaves none. With `--with-codalu` the
    same failure ends the script."""
    skipped = install(tmp_path / "a", "--without-codalu", rustup=True)
    assert skipped.done.returncode == 0, skipped.done.stderr
    assert skipped.calls == [] and not skipped.program.exists()
    assert "codalu is not built (--without-codalu)" in skipped.done.stderr
    assert skipped.record.read_text().endswith("ref=main\ncodalu=0\n")
    found = upgrade.read_record(skipped.record, os.geteuid())
    assert found is not None and found.codalu is False

    failed = install(tmp_path / "b", rustup=True, builds=False)
    assert failed.done.returncode == 0
    assert "cargo could not build codalu" in failed.done.stderr
    assert "judges every changed file whole" in failed.done.stderr
    assert not failed.program.exists()

    required = install(tmp_path / "c", "--with-codalu", rustup=True, builds=False)
    assert required.done.returncode != 0 and not required.program.exists()


def test_the_type_checkers_go_beside_the_program_and_are_optional(tmp_path: Path) -> None:
    """The source's own script places them. When it fails, codalu is installed all the same and
    the script says what is missing."""
    first = install(tmp_path, rustup=True)
    assert first.done.returncode == 0
    placed = first.program.parent / "rust-analyzer"
    assert placed.read_text() == "checkers\n"
    placed.unlink()
    first.program.unlink()
    (first.home / "no-network").touch()
    again = install(tmp_path, "--with-codalu", rustup=True)
    assert again.done.returncode == 0
    assert again.program.is_file() and not placed.exists()
    assert "without the type checkers that are missing" in again.done.stderr


def test_a_calu_in_the_working_directory_is_not_imported(tmp_path: Path) -> None:
    """The script asks the tool environment's python where calu's package is. A `calu.py` in the
    directory the script runs in is neither run nor taken for that package. The python is a
    real one, in an environment of its own that has only a made-up package `calu`."""
    environment = tmp_path / "environment"
    venv.create(environment, with_pip=False, symlinks=True)
    (packages,) = environment.glob("lib/python*/site-packages")
    (packages / "calu").mkdir()
    (packages / "calu" / "__init__.py").touch()
    work = tmp_path / "work"
    work.mkdir()
    (work / "calu.py").write_text('open("imported", "w").close()\n')
    python = f'exec "{environment / "bin" / "python"}" "$@"'
    result = install(tmp_path / "run", rustup=True, python=python, cwd=work)
    assert result.done.returncode == 0, result.done.stderr
    assert [entry.name for entry in work.iterdir()] == ["calu.py"]
    assert (packages / "calu" / "_bin" / "codalu").read_text() == "built from the source\n"
