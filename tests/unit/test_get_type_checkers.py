"""The script that downloads the type checkers for TypeScript and Rust.

`curl` is a stand-in that serves made-up archives, so no network is used.
"""

import gzip
import hashlib
import os
import re
import subprocess
import tarfile
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "get-type-checkers.sh"


def archives(place: Path) -> dict[str, Path]:
    """Write a made-up download for each program.

    Args:
        place: An existing directory.

    Returns:
        The files by the word their variables in the script start with.
    """
    package = place / "package"
    (package / "lib").mkdir(parents=True)
    for name in ("lib/tsc", "lib/lib.d.ts", "LICENSE", "NOTICE.txt", "README.md"):
        (package / name).write_text(f"new {name}\n")
    with tarfile.open(place / "typescript.tgz", "w:gz") as archive:
        archive.add(package, "package")
    (place / "rust-analyzer.gz").write_bytes(gzip.compress(b"new analyzer\n"))
    return {"TYPESCRIPT": place / "typescript.tgz", "RUST_ANALYZER": place / "rust-analyzer.gz"}


def run(tmp_path: Path, wrong: str = "") -> tuple[subprocess.CompletedProcess[str], Path]:
    """Run the script with stand-ins, into a directory that has older programs.

    Args:
        tmp_path: The test's directory.
        wrong: The program whose SHA-256 in the script is another one, by its word.

    Returns:
        The finished process and the directory.
    """
    served = archives(tmp_path)
    text = SCRIPT.read_text("utf-8")
    for word, file in served.items():
        digest = "0" * 64 if word == wrong else hashlib.sha256(file.read_bytes()).hexdigest()
        text, count = re.subn(rf'({word}_SHA256_\w+)="[0-9a-f]+"', rf'\1="{digest}"', text)
        assert count == 2
    script = tmp_path / "script.sh"
    script.write_text(text, "utf-8")
    curl = tmp_path / "bin" / "curl"
    curl.parent.mkdir()
    curl.write_text(
        "#!/bin/sh\n"
        'case "$3" in *typescript*) name=typescript.tgz ;; *) name=rust-analyzer.gz ;; esac\n'
        f'cp "{tmp_path}/$name" "$2"\n'
    )
    curl.chmod(0o755)
    place = tmp_path / "programs"
    (place / "typescript").mkdir(parents=True)
    (place / "typescript" / "old.d.ts").touch()
    (place / "rust-analyzer").write_text("old analyzer\n")
    environ = os.environ | {"PATH": f"{curl.parent}{os.pathsep}{os.environ['PATH']}"}
    done = subprocess.run(
        ["bash", str(script), str(place)],
        capture_output=True,
        text=True,
        check=False,
        env=environ,
    )
    return done, place


def test_both_programs_replace_older_ones(tmp_path: Path) -> None:
    """The compiler's directory has the licence and nothing of the earlier version. No
    temporary file stays."""
    done, place = run(tmp_path)
    assert done.returncode == 0, done.stderr
    assert sorted(p.name for p in place.iterdir()) == ["rust-analyzer", "typescript"]
    assert (place / "rust-analyzer").read_text() == "new analyzer\n"
    assert os.access(place / "rust-analyzer", os.X_OK)
    names = sorted(p.name for p in (place / "typescript").iterdir())
    assert names == ["LICENSE", "NOTICE.txt", "lib.d.ts", "tsc"]


@pytest.mark.parametrize("wrong", ["TYPESCRIPT", "RUST_ANALYZER"])
def test_a_download_with_another_checksum_is_not_used(tmp_path: Path, wrong: str) -> None:
    """The older program stays, the other one is replaced, and the script says so."""
    done, place = run(tmp_path, wrong)
    assert done.returncode == 1
    assert "does not have the SHA-256" in done.stderr
    assert (place / "typescript" / "old.d.ts").exists() == (wrong == "TYPESCRIPT")
    kept = (place / "rust-analyzer").read_text() == "old analyzer\n"
    assert kept == (wrong == "RUST_ANALYZER")
    assert sorted(p.name for p in place.iterdir()) == ["rust-analyzer", "typescript"]
