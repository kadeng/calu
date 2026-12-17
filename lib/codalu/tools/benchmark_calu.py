"""Apples-to-apples 50-unit Calu benchmark: SearchIndex vs basedpyright vs Codalu.

Reproduces the sampling methodology from `agent/records/notes/spike-results.md`
(20 module-level functions, 20 methods, and 10 units whose bare name is shared by
four or more definitions in `src/calu`, chosen deterministically with a fixed seed)
and compares:

1. `SearchIndex` alone (word search over Python files in `src/` and `tests/`).
2. `CombinedIndex(SearchIndex, CodaluIndex)` (Codalu as the fast stage).
3. `Codalu` direct (`impact_details`: native `reaches` + `covered` + `unknown`).
4. Optional `--with-lsp`: `CombinedIndex(SearchIndex, LspIndex(basedpyright))`,
   also reporting every `(path, line)` where `basedpyright` confirmed a referrer
   that Codalu marked `ruled_out` or omitted.

Run from the repository root via `uv run python lib/codalu/tools/benchmark_calu.py`.
"""

from __future__ import annotations

import argparse
import ast
import random
import shutil
import time
from collections import Counter
from pathlib import Path

import anyio

from calu.refindex.codalu import CodaluIndex, find_codalu_binary
from calu.refindex.combined import CombinedIndex
from calu.refindex.launch import plain
from calu.refindex.lsp import BASEDPYRIGHT, BASEDPYRIGHT_READY, lsp_index
from calu.refindex.model import Unit
from calu.refindex.search import SearchIndex, SearchMemo


def sample_units(root: Path, seed: int = 20261127) -> list[tuple[str, Unit]]:
    """Select 50 units from `src/calu` matching `spike-results.md` (20 fn, 20 method, 10 common).

    Args:
        root: Calu repository root.
        seed: Deterministic RNG seed.

    Returns:
        List of `(group, Unit)` pairs (`"function"`, `"method"`, or `"common"`).
    """
    functions: list[Unit] = []
    methods: list[Unit] = []
    name_counts: Counter[str] = Counter()

    for py_file in sorted((root / "src" / "calu").rglob("*.py")):
        rel = py_file.relative_to(root).as_posix()
        try:
            tree = ast.parse(py_file.read_text(encoding="utf-8"))
        except (OSError, SyntaxError):
            continue
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if node.name.startswith("__") and node.name.endswith("__"):
                    continue
                functions.append(Unit(rel, node.name, node.lineno))
                name_counts[node.name] += 1
            elif isinstance(node, ast.ClassDef):
                for item in node.body:
                    if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        if item.name.startswith("__") and item.name.endswith("__"):
                            continue
                        methods.append(Unit(rel, f"{node.name}.{item.name}", item.lineno))
                        name_counts[item.name] += 1

    common_pool = [u for u in (*functions, *methods) if name_counts[u.name] >= 4]
    rng = random.Random(seed)
    chosen_common = rng.sample(common_pool, min(10, len(common_pool)))
    common_set = set(chosen_common)
    chosen_fn = rng.sample([u for u in functions if u not in common_set], min(20, len(functions)))
    chosen_meth = rng.sample([u for u in methods if u not in common_set], min(20, len(methods)))
    return (
        [("function", u) for u in chosen_fn]
        + [("method", u) for u in chosen_meth]
        + [("common", u) for u in chosen_common]
    )


async def run_benchmark(
    root: Path,
    *,
    with_lsp: bool,
    seed: int,
    limit: int | None = None,
) -> int:
    """Execute the Calu reference-index benchmark and print a Markdown summary table.

    Args:
        root: Calu repository root.
        with_lsp: Also run `basedpyright-langserver` for direct recall/precision comparison.
        seed: Deterministic sampling seed.
        limit: Optional cap on the number of sampled units (defaults to all 50).

    Returns:
        Exit code 0 on success, 1 if the `codalu` binary is unavailable.
    """
    binary = find_codalu_binary(allow_workspace_build=True)
    if binary is None:
        print("codalu binary not found; build lib/codalu first.")
        return 1

    units = sample_units(root, seed=seed)
    if limit is not None and limit > 0:
        # Take a balanced slice across functions, methods, and common names.
        by_group: dict[str, list[tuple[str, Unit]]] = {"function": [], "method": [], "common": []}
        for grp, unit in units:
            by_group[grp].append((grp, unit))
        picked: list[tuple[str, Unit]] = []
        while len(picked) < limit and any(by_group.values()):
            for grp in ("function", "method", "common"):
                if by_group[grp] and len(picked) < limit:
                    picked.append(by_group[grp].pop(0))
        units = picked
    print(f"Sampled {len(units)} units from src/calu (seed={seed}).\n", flush=True)

    def _only_src_and_tests(path: str, _git_listed: bool) -> bool:
        """Restrict SearchIndex to `src/` and `tests/` for an apples-to-apples scope.

        Args:
            path: Checkout-relative file path.
            _git_listed: Whether the file came from `git ls-files` (unused).

        Returns:
            True when `path` lies outside `src/` and `tests/` and should be left out.
        """
        return not (path.startswith("src/") or path.startswith("tests/"))

    # 1. SearchIndex alone
    memo = SearchMemo()
    search = SearchIndex(root, same_language=True, memo=memo, left_out=_only_src_and_tests)
    t0 = time.perf_counter()
    memo.begin()
    search_results = [await search.referrers(unit) for _, unit in units]
    search_s = time.perf_counter() - t0
    total_candidates = sum(len(r.unclear) for r in search_results)

    # 2. Codalu direct & CombinedIndex(SearchIndex, CodaluIndex)
    codalu = CodaluIndex(
        root=root,
        binary=binary,
        analysis=("src", "tests"),
        source_roots=("src",),
        test_roots=("tests",),
        launcher=plain,
        allow_unsandboxed_workspace_binary=True,
    )
    try:
        t_open0 = time.perf_counter()
        await codalu.open()
        codalu_open_s = time.perf_counter() - t_open0

        t_dir0 = time.perf_counter()
        direct_impacts = [await codalu.impact_details(unit, refresh=False) for _, unit in units]
        codalu_direct_s = time.perf_counter() - t_dir0

        direct_confirmed = sum(len(imp.referrers) for imp in direct_impacts)
        direct_covered = sum(len(imp.covered) for imp in direct_impacts)
        direct_unknown = sum(len(imp.unclear) for imp in direct_impacts)
        direct_ruled_out = sum(len(imp.ruled_out) for imp in direct_impacts)
        direct_incomplete = sum(1 for imp in direct_impacts if not imp.complete)

        # CombinedIndex(SearchIndex, CodaluIndex)
        memo2 = SearchMemo()
        search2 = SearchIndex(root, same_language=True, memo=memo2, left_out=_only_src_and_tests)
        combined_codalu = CombinedIndex(search2, codalu)
        t_comb0 = time.perf_counter()
        memo2.begin()
        comb_codalu_results = [await combined_codalu.referrers(unit) for _, unit in units]
        comb_codalu_s = time.perf_counter() - t_comb0
        comb_codalu_confirmed = sum(len(r.referrers) for r in comb_codalu_results)
        comb_codalu_left = sum(len(r.unclear) for r in comb_codalu_results)
    finally:
        await codalu.close()

    rows = [
        ("SearchIndex alone", total_candidates, 0, total_candidates, f"{search_s:.2f} s"),
        (
            "CombinedIndex + CodaluIndex",
            total_candidates,
            comb_codalu_confirmed,
            comb_codalu_left,
            f"{codalu_open_s + comb_codalu_s:.2f} s (open {codalu_open_s:.2f} s)",
        ),
        (
            "Codalu direct (`impact`)",
            direct_confirmed + direct_unknown + direct_ruled_out,
            direct_confirmed,
            direct_unknown,
            f"{codalu_open_s + codalu_direct_s:.2f} s (queries {codalu_direct_s:.2f} s, covered {direct_covered}, incomplete {direct_incomplete})",
        ),
    ]

    disagreements_ruled_out: list[tuple[Unit, tuple[str, int]]] = []
    disagreements_omitted: list[tuple[Unit, tuple[str, int]]] = []
    if with_lsp:
        venv_bin = root / ".venv" / "bin" / "basedpyright-langserver"
        lsp_cmd = (str(venv_bin), "--stdio") if venv_bin.is_file() else BASEDPYRIGHT
        if not venv_bin.is_file() and shutil.which(BASEDPYRIGHT[0]) is None:
            print("basedpyright-langserver not found; skipping LSP comparison.")
        else:
            nav = lsp_index(root, command=lsp_cmd, ready_log=BASEDPYRIGHT_READY, launcher=plain)
            memo3 = SearchMemo()
            search3 = SearchIndex(
                root, same_language=True, memo=memo3, left_out=_only_src_and_tests
            )
            combined_lsp = CombinedIndex(search3, nav)
            try:
                t_lsp0 = time.perf_counter()
                memo3.begin()
                lsp_results = []
                for idx, (_, unit) in enumerate(units, start=1):
                    t_u = time.perf_counter()
                    res = await combined_lsp.referrers(unit)
                    lsp_results.append(res)
                    print(
                        f"  LSP {idx}/{len(units)} {unit.qualname}: "
                        f"conf={len(res.referrers)} left={len(res.unclear)} "
                        f"({time.perf_counter() - t_u:.1f}s)",
                        flush=True,
                    )
                lsp_s = time.perf_counter() - t_lsp0
            finally:
                nav.close()
            lsp_confirmed = sum(len(r.referrers) for r in lsp_results)
            lsp_left = sum(len(r.unclear) for r in lsp_results)
            rows.append(
                (
                    "CombinedIndex + basedpyright",
                    total_candidates,
                    lsp_confirmed,
                    lsp_left,
                    f"{lsp_s:.2f} s",
                )
            )
            for (_, unit), lsp_res, imp in zip(units, lsp_results, direct_impacts, strict=True):
                codalu_kept = {(p.path, p.line) for p in (*imp.referrers, *imp.unclear)}
                codalu_out = {(p.path, p.line) for p in imp.ruled_out}
                for place in lsp_res.referrers:
                    key = (place.path, place.line)
                    if key not in codalu_kept:
                        if key in codalu_out:
                            disagreements_ruled_out.append((unit, key))
                        else:
                            disagreements_omitted.append((unit, key))

    print("| Stage | Candidates | Confirmed | Left for Judge | Time |")
    print("|---|---:|---:|---:|---|")
    for name, cand, conf, left, elapsed in rows:
        print(f"| {name} | {cand} | {conf} | {left} | {elapsed} |")

    if with_lsp:
        print(
            f"\nLSP-confirmed places that Codalu ruled_out: {len(disagreements_ruled_out)}"
        )
        for unit, (path, line) in disagreements_ruled_out[:20]:
            print(f"  RULED_OUT: {unit.path}:{unit.qualname} <- {path}:{line}")
        print(f"LSP-confirmed places that Codalu omitted:   {len(disagreements_omitted)}")
        for unit, (path, line) in disagreements_omitted[:20]:
            print(f"  OMITTED:   {unit.path}:{unit.qualname} <- {path}:{line}")
    return 0


def main() -> int:
    """CLI entry point for the 50-unit Calu benchmark.

    Returns:
        Exit status code (0 on success).
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root",
        type=Path,
        default=Path(__file__).resolve().parents[3],
        help="Calu repository root",
    )
    parser.add_argument(
        "--with-lsp",
        action="store_true",
        help="Also run basedpyright-langserver for direct recall/precision comparison",
    )
    parser.add_argument("--seed", type=int, default=20261127, help="Deterministic sample seed")
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Optional balanced cap on sampled units (useful when running --with-lsp)",
    )
    args = parser.parse_args()
    return anyio.run(
        lambda: run_benchmark(
            args.root.resolve(), with_lsp=args.with_lsp, seed=args.seed, limit=args.limit
        )
    )


if __name__ == "__main__":
    raise SystemExit(main())
