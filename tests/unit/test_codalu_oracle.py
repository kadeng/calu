"""Which type checker codalu may ask, where it finds a project's code, and what that saves.

The rules by which codalu uses the answers are tested in `lib/codalu/tests/test_type_oracle.py`.
"""

from pathlib import Path

import pytest
from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart, UserPromptPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from calu import dependents
from calu.codalu import oracle
from calu.codalu.lookups import _oracle_note  # pyright: ignore[reportPrivateUsage]
from calu.codalu.scope import scope_of
from calu.config import CodaluConfig
from calu.refindex.launch import plain
from calu.session import codalu_link
from calu.session import dependents as session_dependents
from tests.unit import test_honesty_session
from tests.unit.scenarios import copy_scenario
from tests.unit.test_codalu_enforce import enforcing, never, recorded
from tests.unit.test_codalu_real import BINARY
from tests.unit.test_honesty_session import logs

repo = test_honesty_session.repo
"""The fixture of the honesty session tests: a small git repository in a temporary folder."""


def python_environment(place: Path) -> Path:
    """Make a directory look like a Python environment.

    Args:
        place: The directory, which is created.

    Returns:
        The directory.
    """
    place.mkdir(parents=True)
    (place / "pyvenv.cfg").write_text("home = /usr/bin\n", "utf-8")
    return place


def setup(
    root: Path, main: Path, roots: tuple[str, ...], settings: CodaluConfig | None = None
) -> dict[str, object]:
    """Return the setup of the Python type checker, without the program's path.

    Args:
        root: The checkout's root.
        main: The main checkout's root.
        roots: The import roots.
        settings: The settings; the defaults if None.

    Returns:
        The setup.
    """
    given = oracle.oracles(settings or CodaluConfig(), root, main, roots)
    assert given is not None
    found = dict(given["python"])
    assert Path(found.pop("program")).name == "ty"
    return found


def test_the_nearest_environment_of_the_code_is_used(tmp_path: Path) -> None:
    """`backend/.venv` belongs to the code in `backend/src`, though the root has one too. A
    directory without a `pyvenv.cfg` is none."""
    (tmp_path / "backend/src/.venv").mkdir(parents=True)
    outer = python_environment(tmp_path / ".venv")
    inner = python_environment(tmp_path / "backend/venv")
    assert setup(tmp_path, tmp_path, ("backend/src",)) == {
        "kind": "ty",
        "source_roots": ["backend/src", "."],
        "environment": str(inner),
    }
    assert setup(tmp_path, tmp_path, ("", "tools"))["environment"] == str(outer)


def test_a_worktree_gets_the_packages_of_the_main_checkout_unless_it_has_its_own(
    tmp_path: Path,
) -> None:
    """The source roots stay relative, so they are the worktree's own."""
    main, tree = tmp_path / "main", tmp_path / "tree"
    tree.mkdir()
    shared = python_environment(main / "backend/.venv")
    assert setup(tree, main, ("backend/src",)) == {
        "kind": "ty",
        "source_roots": ["backend/src", "."],
        "environment": str(shared),
    }
    own = python_environment(tree / ".venv")
    assert setup(tree, main, ("backend/src",))["environment"] == str(own)


def test_without_an_environment_none_is_named(tmp_path: Path) -> None:
    """The type checker then looks for one itself."""
    assert "environment" not in setup(tmp_path, tmp_path, ("src",))


def test_the_settings_name_the_environment_and_further_paths(tmp_path: Path) -> None:
    """A relative environment is looked for in the worktree first, then in the main checkout.
    Further paths start at the worktree; an absolute one stays."""
    main, tree = tmp_path / "main", tmp_path / "tree"
    tree.mkdir()
    named = python_environment(main / "envs/py314")
    settings = CodaluConfig(python_environment="envs/py314", python_paths=["vendor", "/opt/lib"])
    found = setup(tree, main, ("src",), settings)
    assert found["environment"] == str(named)
    assert found["extra_paths"] == [str(tree / "vendor"), "/opt/lib"]
    own = python_environment(tree / "envs/py314")
    assert setup(tree, main, ("src",), settings)["environment"] == str(own)


def test_the_programs_for_typescript_and_rust(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """calu's own programs are used where they are, a setting names another one, and `off` or a
    path without a file gives none."""
    monkeypatch.setattr(oracle, "PROGRAMS", tmp_path / "_bin")
    monkeypatch.setattr(oracle, "SYSTEM_CLANGD", tmp_path / "no-clangd")
    assert set(oracle.oracles(CodaluConfig(), tmp_path, tmp_path, ()) or {}) == {"python"}
    tsc, analyzer = tmp_path / "_bin/typescript/tsc", tmp_path / "_bin/rust-analyzer"
    tsc.parent.mkdir(parents=True)
    tsc.touch()
    analyzer.touch()
    given = oracle.oracles(CodaluConfig(type_oracle="off"), tmp_path, tmp_path, ("src",))
    assert given == {
        "typescript": {"kind": "typescript", "program": str(tsc)},
        "rust": {"kind": "rust_analyzer", "program": str(analyzer)},
    }
    other = tmp_path / "other"
    other.touch()
    named = CodaluConfig(
        type_oracle="off", typescript_oracle="off", rust_oracle=str(other), rust_toolchain="/rust"
    )
    assert oracle.oracles(named, tmp_path, tmp_path, ()) == {
        "rust": {"kind": "rust_analyzer", "program": str(other), "environment": "/rust"}
    }
    lost = named.model_copy(update={"rust_oracle": str(tmp_path / "gone")})
    assert oracle.oracles(lost, tmp_path, tmp_path, ()) is None


def test_the_systems_clangd_is_used_unless_a_setting_says_otherwise(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """calu's own copy comes before the system's. `off` and a path without a file give none, also
    where the system has one."""
    monkeypatch.setattr(oracle, "PROGRAMS", tmp_path / "_bin")
    system = tmp_path / "clangd"
    system.touch()
    monkeypatch.setattr(oracle, "SYSTEM_CLANGD", system)

    def named(**settings: object) -> object:
        """Return what is said about C, or None."""
        config = CodaluConfig.model_validate({"type_oracle": "off", **settings})
        return (oracle.oracles(config, tmp_path, tmp_path, ()) or {}).get("cpp")

    assert named() == {"kind": "clangd", "program": str(system)}
    assert named(cpp_flags=["-DX"]) == {
        "kind": "clangd",
        "program": str(system),
        "flags": ["-DX"],
    }
    assert named(cpp_oracle="off") is None
    assert named(cpp_oracle=str(tmp_path / "gone")) is None
    own = tmp_path / "_bin/clangd/bin/clangd"
    own.parent.mkdir(parents=True)
    own.touch()
    assert named() == {"kind": "clangd", "program": str(own)}


def test_no_type_checker_is_named_when_it_is_off_or_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without the program the review goes on without it."""
    monkeypatch.setattr(oracle, "PROGRAMS", tmp_path / "_bin")
    monkeypatch.setattr(oracle, "SYSTEM_CLANGD", tmp_path / "no-clangd")
    assert oracle.oracles(CodaluConfig(type_oracle="off"), tmp_path, tmp_path, ()) is None

    def missing() -> str:
        """Stand in for an installation without `ty`."""
        raise FileNotFoundError("ty")

    monkeypatch.setattr(oracle, "find_ty_bin", missing)
    assert oracle.oracles(CodaluConfig(), tmp_path, tmp_path, ()) is None


def test_a_project_can_name_its_import_roots() -> None:
    """A namespace package has no `__init__.py`, so its root can't be derived."""
    files = ["lib/shop/store.py", "tool.py"]
    assert scope_of(files, lambda _: False).source_roots == ("", "lib/shop")
    named = scope_of(files, lambda _: False, ["./lib/", ".", "lib"])
    assert named.source_roots == ("lib", "")


def test_the_note_says_what_was_settled_and_what_went_wrong() -> None:
    """Nothing settled and no problem is not worth a word."""
    quiet = {"asked": 3, "settled": 0, "us": 1000, "problem": ""}
    busy = {"asked": 5, "settled": 4, "us": 1_200_000, "problem": ""}
    assert _oracle_note([quiet]) == ""
    assert _oracle_note([quiet, busy]) == (
        "the type checker settled 4 of 8 undecided place(s) in 1.2 s"
    )
    assert _oracle_note([quiet | {"problem": "ty did not start: x"}]) == (
        "the type checker settled 0 of 3 undecided place(s) in 0.0 s; ty did not start: x"
    )


@pytest.mark.anyio
async def test_the_model_reads_only_what_the_type_checker_leaves(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`Database.get` of the scenario `typed_elsewhere` changes. codalu finds `main_database`
    itself. The type checker settles two of the three undecided places, so the sweep's model is
    shown `anything` alone. Without the type checker it is shown all three."""
    if not BINARY.is_file():
        pytest.skip("codalu is not built")
    copy_scenario("codalu/typed_elsewhere", repo)
    monkeypatch.setattr(codalu_link, "confined", plain)
    store, uses = "backend/src/shop/store.py", "backend/src/shop/uses.py"
    change = dependents.ContractChange(store, "Database.get", 7, "of `key`", "of `key`, or fail")
    shown: list[str] = []

    def keep_all(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        """Record what the sweep shows and dismiss nothing."""
        shown.extend(
            str(part.content)
            for message in messages
            for part in message.parts
            if isinstance(part, UserPromptPart)
        )
        return ModelResponse([ToolCallPart(info.output_tools[0].name, {"dismissed": []})])

    session, rec = await enforcing(repo, judge=True, sweep=FunctionModel(keep_all))
    assert await session_dependents._judge_dependents(session, [change])
    assert recorded(session) == {(uses, "main_database"), (uses, "anything")}
    assert "source.get" in shown[0]
    assert "settings.get" not in shown[0] and "copied.get" not in shown[0]
    assert "the type checker settled 2 of 3 undecided place(s)" in logs(rec)
    await codalu_link._close(session)

    shown.clear()
    without, _rec = await enforcing(repo, judge=True, sweep=FunctionModel(keep_all))
    without.config.honesty.codalu.type_oracle = "off"
    assert await session_dependents._judge_dependents(without, [change])
    assert "settings.get" in shown[0] and "copied.get" in shown[0]
    assert len(recorded(without)) == 4
    await codalu_link._close(without)


@pytest.mark.anyio
async def test_the_typescript_compiler_leaves_only_what_has_no_type(repo: Path) -> None:
    """`Database.get` of the scenario `typed_by_the_compiler` changes. The compiler runs in
    calu's sandbox for codalu, as in a session. It finds that `mainDatabase` uses the changed
    method and `setting` a map, so the sweep's model is shown `anything` alone."""
    tsc = Path.home() / ".cache/calu-type-checkers/typescript/tsc"
    if not BINARY.is_file() or not tsc.is_file():
        pytest.skip("codalu is not built or scripts/get-type-checkers.sh has not run")
    copy_scenario("codalu/typed_by_the_compiler", repo)
    store, uses = "src/store.ts", "src/uses.ts"
    change = dependents.ContractChange(store, "Database.get", 4, "of `key`", "of `key`, or fail")
    shown: list[str] = []

    def keep_all(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        """Record what the sweep shows and dismiss nothing."""
        shown.extend(
            str(part.content)
            for message in messages
            for part in message.parts
            if isinstance(part, UserPromptPart)
        )
        return ModelResponse([ToolCallPart(info.output_tools[0].name, {"dismissed": []})])

    session, rec = await enforcing(repo, judge=True, sweep=FunctionModel(keep_all))
    session.config.honesty.codalu.typescript_oracle = str(tsc)
    assert await session_dependents._judge_dependents(session, [change])
    assert recorded(session) == {(uses, "mainDatabase"), (uses, "anything")}
    assert "source.get" in shown[0]
    assert "settings.get" not in shown[0] and "database.get" not in shown[0]
    assert "the type checker settled 2 of 3 undecided place(s)" in logs(rec)
    await codalu_link._close(session)


@pytest.mark.anyio
async def test_no_model_is_asked_when_nothing_is_left(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without the function that has no types, the type checker settles every place."""
    if not BINARY.is_file():
        pytest.skip("codalu is not built")
    copy_scenario("codalu/typed_elsewhere", repo)
    uses = repo / "backend/src/shop/uses.py"
    text = uses.read_text("utf-8")
    uses.write_text(text[: text.index("def anything")], "utf-8")
    monkeypatch.setattr(codalu_link, "confined", plain)
    change = dependents.ContractChange(
        "backend/src/shop/store.py", "Database.get", 7, "of `key`", "of `key`, or fail"
    )
    session, _rec = await enforcing(repo, judge=True, sweep=FunctionModel(never))
    assert await session_dependents._judge_dependents(session, [change])
    assert recorded(session) == {("backend/src/shop/uses.py", "main_database")}
    await codalu_link._close(session)


def test_codalu_binary_and_oracle_expand_tilde_via_asuser_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Under `asuser.enter()` (`HOME=/root`), `~` in codalu binary and oracle settings expands
    to `asuser.home()` instead of `Path.home()`."""
    from calu import asuser
    from calu.codalu import binary
    from calu.launch import RunAs

    root_home = tmp_path / "root"
    user_home = tmp_path / "user"
    root_home.mkdir()
    user_home.mkdir()
    codalu_bin = user_home / "bin" / "codalu"
    codalu_bin.parent.mkdir(parents=True)
    codalu_bin.write_text("#!/bin/sh\n", encoding="utf-8")
    tsc_bin = user_home / "tools" / "tsc"
    tsc_bin.parent.mkdir(parents=True)
    tsc_bin.write_text("#!/bin/sh\n", encoding="utf-8")
    ra_bin = user_home / "tools" / "rust-analyzer"
    ra_bin.write_text("#!/bin/sh\n", encoding="utf-8")
    clangd_bin = user_home / "tools" / "clangd"
    clangd_bin.write_text("#!/bin/sh\n", encoding="utf-8")
    user_venv = python_environment(user_home / "envs" / "proj")
    user_extra = user_home / "py-extra"
    user_extra.mkdir()
    user_rust = user_home / ".cargo" / "bin"
    user_rust.mkdir(parents=True)
    # Confounder in root's home so a broken `Path.expanduser()` would find the wrong file.
    (root_home / "bin").mkdir()
    (root_home / "bin" / "codalu").write_text("wrong", encoding="utf-8")

    monkeypatch.setenv("HOME", str(root_home))
    monkeypatch.setattr(asuser, "_active", RunAs(uid=1000, gid=1000, home=str(user_home)))

    assert binary.locate("~/bin/codalu") == codalu_bin
    cfg = CodaluConfig(
        typescript_oracle="~/tools/tsc",
        rust_oracle="~/tools/rust-analyzer",
        rust_toolchain="~/.cargo/bin",
        cpp_oracle="~/tools/clangd",
        python_environment="~/envs/proj",
        python_paths=["~/py-extra"],
    )
    project = tmp_path / "proj"
    project.mkdir()
    found = oracle.oracles(cfg, project, project, ("src",))
    assert found is not None
    assert found["typescript"]["program"] == str(tsc_bin)
    assert found["rust"]["program"] == str(ra_bin)
    assert found["rust"]["environment"] == str(user_rust)
    assert found["cpp"]["program"] == str(clangd_bin)
    assert found["python"]["environment"] == str(user_venv)
    assert found["python"]["extra_paths"] == [str(user_extra)]
