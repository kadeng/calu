"""Unit tests for `calu.refindex.codalu`: `CodaluIndex`, `ProtocolVerdictCache`, and shadow mode."""

from pathlib import Path

import pytest

from calu.refindex.codalu import (
    CodaluIndex,
    ProtocolVerdictCache,
    compare_indexes,
    find_codalu_binary,
)
from calu.refindex.combined import CombinedIndex
from calu.refindex.model import Place, Resolution, Resolver, Unit
from calu.refindex.search import SearchIndex

pytestmark = pytest.mark.anyio


def _codalu_binary() -> Path:
    """Locate the built `codalu` binary or skip integration tests cleanly."""
    binary = find_codalu_binary()
    if binary is None:
        pytest.skip("codalu binary not built yet")
    return binary


async def test_missing_binary_degrades_safely(tmp_path: Path) -> None:
    """Missing binary never raises: referrers returns complete=False and resolve returns UNKNOWN."""
    (tmp_path / "app.py").write_text("def save(): pass\n", encoding="utf-8")
    index = CodaluIndex(root=tmp_path, binary=tmp_path / "no-such-codalu")
    unit = Unit("app.py", "save", 1)
    result = await index.referrers(unit)
    assert result.complete is False
    assert result.problem
    assert await index.resolve(Place("app.py", 1, 0), unit) is Resolution.UNKNOWN
    await index.close()


def test_protocol_verdict_cache_invalidates_on_hash_change() -> None:
    """Cached protocol verdicts invalidate when either provider or protocol file hash changes."""
    cache = ProtocolVerdictCache()
    cache.put("a.Deck", "a.Drawable", "unrelated", provider_hash="h1", protocol_hash="p1")
    cache.put("a.Circle", "a.Drawable", "bound", provider_hash="h2", protocol_hash="p1")
    assert cache.get("a.Deck", "a.Drawable", provider_hash="h1", protocol_hash="p1") == "unrelated"
    assert cache.get("a.Deck", "a.Drawable", provider_hash="h1_new", protocol_hash="p1") is None
    assert cache.get("a.Circle", "a.Drawable", provider_hash="h2", protocol_hash="p2") is None
    declared, excluded = cache.bindings()
    assert declared == [{"provider": "a.Circle", "protocol": "a.Drawable"}]
    assert excluded == [{"provider": "a.Deck", "protocol": "a.Drawable"}]
    cache.forget_provider("a.Circle")
    assert cache.bindings()[0] == []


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
    codalu = CodaluIndex(root=tmp_path, binary=_codalu_binary())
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


async def test_protocol_matches_verdicts_unmatches_and_decorators(tmp_path: Path) -> None:
    """CodaluIndex handles protocol matches, verdicts, unmatches, and decorator targets."""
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
    codalu = CodaluIndex(root=tmp_path, binary=_codalu_binary())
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
    """compare_indexes reports baseline vs Codalu places and timings without enforcement."""
    (tmp_path / "mod.py").write_text(
        "class Alpha:\n"
        "    def run(self) -> None:\n"
        "        pass\n"
        "class Beta:\n"
        "    def run(self) -> None:\n"
        "        pass\n"
        "def go(a: Alpha, b: Beta) -> None:\n"
        "    a.run()\n"
        "    b.run()\n",
        encoding="utf-8",
    )
    codalu = CodaluIndex(root=tmp_path, binary=_codalu_binary())
    try:
        comp = await compare_indexes(SearchIndex(tmp_path), codalu, Unit("mod.py", "Alpha.run", 2))
        assert comp.codalu_complete is True
        assert ("mod.py", 8) in comp.codalu_places
        # Baseline word search includes Beta.run() on line 9; Codalu rules it out.
        assert ("mod.py", 9) in comp.only_in_baseline
        assert comp.only_in_codalu == ()
    finally:
        await codalu.close()
