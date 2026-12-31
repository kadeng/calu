"""What `calu doctor` and the start-up warnings say about codalu.

The doctor's report is made with the scripted worker of `fake_codalu.py` and once with the
real program, if it was built.
"""

import json
import subprocess
from pathlib import Path

import pytest

from calu import doctor, preflight
from calu.codalu.binary import SHIPPED
from calu.config import Config
from calu.refindex.launch import plain
from tests.unit.scenarios import copy_scenario
from tests.unit.test_codalu_real import BINARY, SCENARIO
from tests.unit.test_codalu_service import FAKE, scripted, sent


def repository(root: Path, files: dict[str, str]) -> None:
    """Make a git repository with some untracked files.

    Args:
        root: The directory.
        files: Path relative to it -> text.
    """
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, "utf-8")


def test_the_doctor_says_where_it_looked_when_there_is_no_program(tmp_path: Path) -> None:
    """Without a file at the place the setting names, the finding is not ok, names that
    place and says how to get the program. Without a setting it names calu's own place."""
    (named,) = doctor.codalu_findings(tmp_path, str(tmp_path / "bin" / "codalu"))
    assert not named.ok and named.detail == f"no program at `{tmp_path}/bin/codalu`"
    assert "honesty.codalu.binary" in named.advice
    if not SHIPPED.is_file():
        (own,) = doctor.codalu_findings(tmp_path)
        assert not own.ok and own.detail == (
            f"no program at `{SHIPPED}` (judged with honesty.codalu.binary unset)"
        )


def test_the_doctor_reports_another_protocol_version(tmp_path: Path) -> None:
    """A program that prints protocol version 6 is reported with both versions and is not
    started as a worker."""
    control = tmp_path / "control.json"
    control.write_text(json.dumps({"version": 6}), "utf-8")
    (finding,) = doctor.codalu_findings(tmp_path, str(FAKE), scripted(control))
    assert not finding.ok
    assert "speaks protocol version 6; this calu needs version 5" in finding.detail
    assert sent(control) == []


@pytest.mark.parametrize("complete", [True, False])
def test_the_doctor_reports_what_the_program_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, complete: bool
) -> None:
    """The report has the counts of the program's reply, the gaps by cause with the most
    frequent first, and the languages split by whether the program has an outline for a
    file of them. A language of the project without a type checker is named; Rust is not,
    because the project has none. The worker gets git's list of files and is asked for one
    outline per language."""
    checkers = {"python": {}} | ({"typescript": {}} if complete else {})
    monkeypatch.setattr(doctor, "oracles", lambda *_: checkers)
    control = tmp_path / "control.json"
    project = tmp_path / "project"
    repository(
        project,
        {
            "src/a.py": "x = 1\n",
            "web/b.ts": "let x = 1\n",
            "app/C.java": "class C {}\n",
            "r.md": "",
        },
    )
    gaps = [
        {"path": "src/a.py", "cause": "missing dependency declaration"},
        {"path": "src/a.py", "cause": "missing dependency declaration"},
        {"path": "web/b.ts", "io": "permission denied"},
    ]
    opened = {"files": 2, "units": 7, "coverage_gaps": gaps}
    control.write_text(json.dumps({"opened": opened, "unread": [".java"]}), "utf-8")
    (finding,) = doctor.codalu_findings(project, str(FAKE), scripted(control))
    assert finding.ok
    missing = (
        ". There is no type checker for TypeScript and JavaScript, so a model reads more of the "
        "places codalu cannot decide. `calu upgrade` installs those for TypeScript and Rust. For "
        "C, C++ and CUDA install `clangd` with the system's package manager"
    )
    head, _, rest = finding.detail.partition(" s: ")
    assert head.startswith(f"`{FAKE}` read 2 of 4 file(s) in ")
    assert rest == (
        "7 units, 3 coverage gap(s) (2 x missing dependency declaration; 1 x read error). "
        "It reads Python, TypeScript and JavaScript. "
        "It does not read Java: calu's word search covers those"
    ) + ("" if complete else missing)
    requests = sent(control)
    assert requests[0]["params"]["analysis"] == ["app/C.java", "r.md", "src/a.py", "web/b.ts"]
    assert [entry["method"] for entry in requests] == ["open", "outline", "outline", "outline"]


def test_the_doctor_reports_a_program_that_dies_on_the_project(tmp_path: Path) -> None:
    """A worker that ends while it reads the project gives a finding that is not ok and
    says so; the doctor does not report counts it never got."""
    control = tmp_path / "control.json"
    project = tmp_path / "project"
    repository(project, {"a.py": "x = 1\n"})
    control.write_text(json.dumps({"die_on": "open"}), "utf-8")
    (finding,) = doctor.codalu_findings(project, str(FAKE), scripted(control))
    assert not finding.ok and "could not read the project" in finding.detail


def test_the_doctor_reads_a_project_with_the_real_program(tmp_path: Path) -> None:
    """The built program reads the present state of the scenario `judged_and_present`: its
    four files, seven units (four modules and three functions), no gap, and Python as the
    language it reads."""
    if not BINARY.is_file():
        pytest.skip("codalu is not built")
    repository(tmp_path, {})
    copy_scenario(f"{SCENARIO}/after", tmp_path)
    (finding,) = doctor.codalu_findings(tmp_path, str(BINARY), plain)
    assert finding.ok
    assert f"`{BINARY}` read 4 of 4 file(s) in " in finding.detail
    assert finding.detail.endswith("7 units, no coverage gap. It reads Python")


def test_a_session_is_warned_only_when_the_mode_needs_a_missing_program(tmp_path: Path) -> None:
    """With honesty on and `honesty.codalu.mode` "outline", a missing program gives one
    warning that names the place. So does the default mode, "enforce", when only the
    place is set. No warning with the codalu mode "off", with honesty "off", or with a
    program at the named place."""
    missing = str(tmp_path / "codalu")

    def warnings(honesty: str, mode: str, binary: str) -> list[str]:
        """Collect the codalu warnings of one combination of settings.

        Args:
            honesty: `honesty.mode`.
            mode: `honesty.codalu.mode`.
            binary: `honesty.codalu.binary`.

        Returns:
            The warnings.
        """
        config = Config.model_validate(
            {"honesty": {"mode": honesty, "codalu": {"mode": mode, "binary": binary}}}
        )
        return preflight.codalu_warnings(config)

    (warning,) = warnings("track", "outline", missing)
    assert f"no codalu program at `{missing}`" in warning and "'outline'" in warning
    by_default = Config.model_validate(
        {"honesty": {"mode": "track", "codalu": {"binary": missing}}}
    )
    (unset,) = preflight.codalu_warnings(by_default)
    assert f"no codalu program at `{missing}`" in unset and "'enforce'" in unset
    assert warnings("track", "off", missing) == []
    assert warnings("off", "enforce", missing) == []
    assert warnings("enforce", "enforce", str(FAKE)) == []
