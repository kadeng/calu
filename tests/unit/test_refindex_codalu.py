"""Unit tests for `calu.refindex.codalu`: `CodaluIndex`, `ProtocolVerdictCache`, and shadow mode."""

from pathlib import Path

import pytest

from calu.refindex.codalu import (
    CodaluIndex,
    ProtocolVerdictCache,
    _is_blocking_gap,
    compare_indexes,
    discover_excludes,
    find_codalu_binary,
    is_workspace_binary,
)
from calu.refindex.combined import CombinedIndex
from calu.refindex.launch import Launch, plain
from calu.refindex.model import Place, Resolution, Resolver, Unit
from calu.refindex.search import SearchIndex

pytestmark = pytest.mark.anyio


def _codalu_binary() -> Path:
    """Locate the built `codalu` binary or skip integration tests cleanly."""
    binary = find_codalu_binary(allow_workspace_build=True)
    if binary is None:
        pytest.skip("codalu binary not built yet")
    return binary


async def test_missing_binary_degrades_safely(tmp_path: Path) -> None:
    """Missing binary never raises: referrers returns complete=False and resolve returns UNKNOWN."""
    (tmp_path / "app.py").write_text("def save(): pass\n", encoding="utf-8")
    index = CodaluIndex(root=tmp_path, binary=tmp_path / "no-such-codalu", launcher=plain)
    unit = Unit("app.py", "save", 1)
    result = await index.referrers(unit)
    assert result.complete is False
    assert result.problem
    assert await index.resolve(Place("app.py", 1, 0), unit) is Resolution.UNKNOWN
    await index.close()


def test_find_codalu_binary_skips_workspace_build_by_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Default binary lookup refuses to fall back to agent-writable `lib/codalu/target/`."""
    monkeypatch.delenv("CODALU", raising=False)
    monkeypatch.setattr("calu.refindex.codalu.shutil.which", lambda _: None)
    assert find_codalu_binary() is None
    workspace_bin = find_codalu_binary(allow_workspace_build=True)
    if workspace_bin is not None:
        assert "lib/codalu/target" in workspace_bin.as_posix()


async def test_refuses_unsandboxed_workspace_binary(tmp_path: Path) -> None:
    """A binary inside the checkout is refused unless sandboxed or explicitly opted in."""
    fake_bin = tmp_path / "codalu"
    fake_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake_bin.chmod(0o755)
    assert is_workspace_binary(fake_bin, tmp_path) is True
    (tmp_path / "app.py").write_text("def save(): pass\n", encoding="utf-8")

    def _unsandboxed(command: tuple[str, ...], root: Path) -> Launch:
        """Return an unsandboxed launch with a diagnostic note."""
        return Launch(command, {}, sandboxed=False, note="no bwrap in test")

    index = CodaluIndex(root=tmp_path, binary=fake_bin, launcher=_unsandboxed)
    result = await index.referrers(Unit("app.py", "save", 1))
    assert result.complete is False
    assert "without sandbox" in result.problem
    await index.close()


def test_protocol_verdict_cache_invalidates_on_hash_change_and_bindings_filter() -> None:
    """Cached verdicts invalidate on hash change and filter stale entries during export."""
    cache = ProtocolVerdictCache()
    cache.put(
        "a.Deck",
        "a.Drawable",
        "unrelated",
        provider_hash="h1",
        protocol_hash="p1",
        provider_path="a.py",
        protocol_path="p.py",
    )
    cache.put(
        "a.Circle",
        "a.Drawable",
        "bound",
        provider_hash="h2",
        protocol_hash="p1",
        provider_path="c.py",
        protocol_path="p.py",
    )
    assert cache.get("a.Deck", "a.Drawable", provider_hash="h1", protocol_hash="p1") == "unrelated"
    assert cache.get("a.Deck", "a.Drawable", provider_hash="h1_new", protocol_hash="p1") is None
    assert cache.get("a.Circle", "a.Drawable", provider_hash="h2", protocol_hash="p2") is None

    declared, excluded = cache.bindings(file_hashes={"a.py": "h1", "c.py": "h2", "p.py": "p1"})
    assert declared == [{"provider": "a.Circle", "protocol": "a.Drawable"}]
    assert excluded == [{"provider": "a.Deck", "protocol": "a.Drawable"}]

    # Hash mismatch on a.py drops Deck's stale exclusion while keeping Circle.
    declared2, excluded2 = cache.bindings(
        file_hashes={"a.py": "h1_edited", "c.py": "h2", "p.py": "p1"}
    )
    assert declared2 == [{"provider": "a.Circle", "protocol": "a.Drawable"}]
    assert excluded2 == []

    # include_excluded=False suppresses exclusions even when hashes match.
    _, excluded3 = cache.bindings(include_excluded=False)
    assert excluded3 == []

    cache.forget_provider("a.Circle")
    assert cache.bindings()[0] == []


def test_blocking_gap_classification_and_discover_excludes(tmp_path: Path) -> None:
    """Localized hand-over gaps stay non-blocking while parse/IO gaps block dismissals."""
    assert _is_blocking_gap({"path": "a.py", "scope": "hand_over", "cause": "budget"}) is False
    assert _is_blocking_gap({"path": "a.py", "io": "permission denied"}) is True
    assert _is_blocking_gap({"path": "a.py", "cause": "syntax error"}) is True

    (tmp_path / ".venv").mkdir()
    (tmp_path / ".claude").mkdir()
    excludes = discover_excludes(tmp_path, nested=("wt/sub",))
    assert ".venv" in excludes
    assert ".claude" in excludes
    assert "wt/sub" in excludes


async def test_codalu_index_works_inside_combined_index(tmp_path: Path) -> None:
    """CodaluIndex implements ReferenceIndex + Resolver and drops unrelated callers cleanly."""
    (tmp_path / "storage.py").write_text(
        "class Store:\n"
        "    def save(self) -> None:\n"
        "        pass\n"
        "class Other:\n"
        "    def save(self) -> None:\n"
        "        pass\n",
        encoding="utf-8",
    )
    (tmp_path / "app.py").write_text(
        "from storage import Store, Other\n"
        "def good(s: Store) -> None:\n"
        "    s.save()\n"
        "def unrelated(o: Other) -> None:\n"
        "    o.save()\n"
        "def untyped(x) -> None:\n"
        "    x.save()\n",
        encoding="utf-8",
    )
    codalu = CodaluIndex(
        root=tmp_path,
        binary=_codalu_binary(),
        launcher=plain,
        allow_unsandboxed_workspace_binary=True,
    )
    assert isinstance(codalu, Resolver)
    try:
        combined = CombinedIndex(SearchIndex(tmp_path), codalu)
        unit = Unit("storage.py", "Store.save", 2)
        found = await combined.referrers(unit)
        assert found.complete is True
        assert {(p.path, p.line) for p in found.referrers} == {("app.py", 3)}
        # `o.save()` on line 5 is ruled out by type; `x.save()` on line 7 stays unclear.
        assert ("app.py", 5) not in {(p.path, p.line) for p in found.unclear}
        assert ("app.py", 7) in {(p.path, p.line) for p in found.unclear}
    finally:
        await codalu.close()


async def test_resolve_is_column_aware_on_same_line(tmp_path: Path) -> None:
    """A ruled_out expression on one line must not dismiss another occurrence on the same line."""
    (tmp_path / "storage.py").write_text(
        "class Store:\n"
        "    def save(self) -> None:\n"
        "        pass\n"
        "class Other:\n"
        "    def save(self) -> None:\n"
        "        pass\n",
        encoding="utf-8",
    )
    line_code = "    o.save(); x.save()\n"
    (tmp_path / "app.py").write_text(
        "from storage import Store, Other\ndef mixed(o: Other, x) -> None:\n" + line_code,
        encoding="utf-8",
    )
    codalu = CodaluIndex(
        root=tmp_path,
        binary=_codalu_binary(),
        launcher=plain,
        allow_unsandboxed_workspace_binary=True,
    )
    try:
        unit = Unit("storage.py", "Store.save", 2)
        impact = await codalu.impact_details(unit, refresh=True)
        assert impact.complete is True
        col_other = line_code.index("save")
        col_unknown = line_code.rindex("save")
        assert await codalu.resolve(Place("app.py", 3, col_other), unit) is Resolution.OTHER
        assert await codalu.resolve(Place("app.py", 3, col_unknown), unit) is Resolution.UNKNOWN
    finally:
        await codalu.close()


async def test_disambiguates_duplicate_units_by_line_and_releases_views(tmp_path: Path) -> None:
    """`_resolve_target_sync` selects `#2` by line and refreshes release superseded views."""
    src = (
        "class Meter:\n"
        "    @property\n"
        "    def level(self) -> int:\n"
        "        return 1\n"
        "    @level.setter\n"
        "    def level(self, v: int) -> None:\n"
        "        pass\n"
        "def use(m: Meter) -> int:\n"
        "    m.level = 2\n"
        "    return m.level\n"
    )
    (tmp_path / "meter.py").write_text(src, encoding="utf-8")
    codalu = CodaluIndex(
        root=tmp_path,
        binary=_codalu_binary(),
        launcher=plain,
        allow_unsandboxed_workspace_binary=True,
        max_retained_views=2,
    )
    try:
        # Line 3 is the getter, line 6 is the setter (`Meter.level#2`).
        getter = await codalu.impact_details(Unit("meter.py", "Meter.level", 3), refresh=True)
        setter = await codalu.impact_details(Unit("meter.py", "Meter.level", 6), refresh=False)
        assert getter.target.endswith("Meter.level")
        assert setter.target.endswith("Meter.level#2")
        assert {(p.path, p.line) for p in getter.referrers} == {("meter.py", 10)}
        assert {(p.path, p.line) for p in setter.referrers} == {("meter.py", 9)}

        # Repeated pinned views evict handles past `max_retained_views` cleanly.
        v1 = await codalu.refresh({"meter.py": src + "# v1\n"})
        v2 = await codalu.refresh({"meter.py": src + "# v2\n"})
        v3 = await codalu.refresh({"meter.py": src + "# v3\n"})
        assert len(codalu._pinned_views) == 2
        assert v1 not in codalu._pinned_views
        assert v2 in codalu._pinned_views and v3 in codalu._pinned_views
        await codalu.release(v2)
        assert v2 not in codalu._pinned_views
    finally:
        await codalu.close()


async def test_protocol_matches_verdicts_unmatches_and_decorators(tmp_path: Path) -> None:
    """CodaluIndex handles protocol matches, opt-in exclusions, unmatches, and decorators."""
    before = (
        "from typing import Protocol\n"
        "class Drawable(Protocol):\n"
        "    def draw(self) -> None: ...\n"
        "class Circle:\n"
        "    def draw(self) -> None:\n"
        "        pass\n"
        "class Deck:\n"
        "    def draw(self) -> None:\n"
        "        pass\n"
        "def log_calls(fn):\n"
        "    return fn\n"
        "@log_calls\n"
        "def render(d: Drawable) -> None:\n"
        "    d.draw()\n"
    )
    (tmp_path / "shapes.py").write_text(before, encoding="utf-8")
    codalu = CodaluIndex(
        root=tmp_path,
        binary=_codalu_binary(),
        launcher=plain,
        allow_unsandboxed_workspace_binary=True,
        apply_exclusions=True,
    )
    try:
        old_view = await codalu.open()
        # Decorator impact identifies `on_definition` for `@log_calls def render`.
        dec_impact = await codalu.impact_details(Unit("shapes.py", "log_calls", 10), refresh=False)
        assert "shapes.render" in dec_impact.decorated_units

        # Unjudged structural match for Deck appears in protocol_matches.
        deck_impact = await codalu.impact_details(Unit("shapes.py", "Deck.draw", 8), refresh=False)
        assert any(
            m.provider == "shapes.Deck" and m.protocol == "shapes.Drawable"
            for m in deck_impact.protocol_matches
        )

        # Feed cached oracle verdicts back: Circle is bound, Deck is unrelated.
        codalu.verdicts.put("shapes.Circle", "shapes.Drawable", "bound")
        codalu.verdicts.put("shapes.Deck", "shapes.Drawable", "unrelated")
        bound_view = await codalu.apply_verdicts()

        deck_after = await codalu.impact_details(Unit("shapes.py", "Deck.draw", 8), refresh=False)
        assert ("shapes.py", 14) in {(p.path, p.line) for p in deck_after.ruled_out}
        assert deck_after.protocol_matches == ()

        # Breaking Circle.draw signature emits a ProtocolUnmatch with was_bound=True.
        broken = before.replace(
            "    def draw(self) -> None:\n        pass",
            "    def draw(self, extra: int) -> None:\n        pass",
            1,
        )
        new_view = await codalu.refresh({"shapes.py": broken})
        changes = await codalu.diff_views(bound_view, new_view)
        assert old_view != new_view
        assert any(
            u.provider == "shapes.Circle"
            and u.protocol == "shapes.Drawable"
            and u.was_bound is True
            and u.mismatched_members == ("draw",)
            for u in changes.protocol_unmatches
        )
    finally:
        await codalu.close()


async def test_compare_indexes_shadow_telemetry(tmp_path: Path) -> None:
    """compare_indexes separates ruled_out vs omitted baseline-only places without enforcement."""
    (tmp_path / "mod.py").write_text(
        "class Alpha:\n"
        "    def run(self) -> None:\n"
        "        pass\n"
        "class Beta:\n"
        "    def run(self) -> None:\n"
        "        pass\n"
        "def go(a: Alpha, b: Beta) -> None:\n"
        "    a.run()\n"
        "    b.run()\n"
        "    run = 1\n",
        encoding="utf-8",
    )
    codalu = CodaluIndex(
        root=tmp_path,
        binary=_codalu_binary(),
        launcher=plain,
        allow_unsandboxed_workspace_binary=True,
    )
    try:
        comp = await compare_indexes(SearchIndex(tmp_path), codalu, Unit("mod.py", "Alpha.run", 2))
        assert comp.codalu_complete is True
        assert ("mod.py", 8) in comp.codalu_places
        # Baseline word search includes Beta.run() on line 9 (ruled out) and
        # local `run = 1` on line 10 (omitted).
        assert ("mod.py", 9) in comp.baseline_only_ruled_out
        assert ("mod.py", 10) in comp.baseline_only_omitted
        assert comp.only_in_codalu == ()
    finally:
        await codalu.close()
