"""Black-box scenario harness for Codalu using synthetic in-test projects.

Each test gets a fresh temporary directory and runs four local ``codalu``
worker processes (using ``CODALU`` from the environment or defaulting to
``target/release/codalu``). Each process builds the before/after view pair via
a different indexing path (in-memory overlay, same-mtime disk refresh, cold
open, and restart reconstruction) and verifies that all four agree identically.
Only ``test_runtime.py`` and ``test_client.py`` execute fixture code; this
harness never imports or runs fixtures.

Importing this module adds ``lib/codalu/python`` to ``sys.path`` and reads
``CODALU``.
"""

import json
import os
import sys
import tempfile
import unittest
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BINARY = Path(os.getenv("CODALU", ROOT / "target/release/codalu")).resolve()
sys.path.insert(0, str(ROOT / "python"))
from codalu import Worker  # ruff: ignore[module-import-not-at-top-of-file]


def write_files(root, files):
    """Replace or delete fixture files, keeping timestamps to exercise fast refresh.

    Creates missing parent directories, ignores deletions of absent files, and
    preserves exact UTF-8 bytes (including any CRLF sequences) so disk refresh
    and overlay byte offsets have to agree on every platform.

    Args:
        root: This test's empty or partially populated temporary checkout.
        files: Relative paths mapped to source text, or None for deletions.
    """
    for name, text in files.items():
        path = root / name
        if text is None:
            path.unlink(missing_ok=True)
            continue
        path.parent.mkdir(exist_ok=True, parents=True)
        stamp = path.stat().st_mtime_ns if path.exists() else None
        path.write_bytes(text.encode("utf-8"))
        if stamp is not None:
            os.utime(path, ns=(stamp, stamp))


def stable(result):
    """Remove elapsed timings before comparing results across processes.

    Args:
        result: Worker result dictionary. The original is left untouched.

    Returns:
        A shallow copy without query, build or stage timings.
    """
    return {k: v for k, v in result.items() if k not in {"query_us", "build_us", "timings_us"}}


@dataclass
class Review:
    """The complete before/after result for a query batch, ready for assertions."""

    diff: dict
    impact: dict
    bindings: dict
    types: dict
    lint: dict
    callees: dict
    outlines: dict

    def sites(self, target, *, old=False, **conditions):
        """Select sites from one snapshot for a precise assertion.

        Args:
            target: Qualified target ID.
            old: Select the original snapshot instead of the edited one.
            conditions: Additional response fields that must match exactly.

        Returns:
            All matching rows in worker order, including repeated uses.
        """
        version = self.impact["old" if old else "view"]
        return [
            s
            for s in self.impact["sites"]
            if s["target"] == target
            and s["view"] == version
            and all(s.get(k) == v for k, v in conditions.items())
        ]

    def answers(self, target, **conditions):
        """Summarize cases with one use per caller.

        Args:
            target: Qualified target ID.
            conditions: Version and exact field filters passed to sites.

        Returns:
            Last matching answer per owner. Use sites to inspect repeated calls.
        """
        return {s["owner"]: s["answer"] for s in self.sites(target, **conditions)}

    def obligations(self, *, old=False):
        """Ignore witness multiplicity when checking active contracts.

        Args:
            old: Select the original bindings. Defaults to the edited snapshot.

        Returns:
            Set of implementation and declaration ID pairs.
        """
        return {(b["implementation"], b["declaration"]) for b in self.bindings[old]["obligations"]}


class Scenario(unittest.TestCase):
    """Check that the same edit yields the same evidence in four indexing modes.

    Every test receives a temporary checkout. Each comparison writes only
    its fixture files and runs four local worker processes. Neither the
    worker nor this harness executes those files. Failures can display
    synthetic source, locations and worker responses.
    """

    def setUp(self):
        """Create an isolated checkout and arrange for deletion after this test."""
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def compare(
        self,
        before,
        edits,
        targets,
        *,
        settings=None,
        selectors=False,
        gaps=(),
        inspect=(),
        outline=(),
    ):
        """Compare one edit across four indexing modes and verify response invariants.

        Spawns four local ``codalu`` workers against ``self.root`` to verify
        identical ``changes``, ``impact``, ``bindings``, ``types``, ``lint``,
        and optional ``callees``/``outline`` results across:

        1. ``overlay``: apply ``edits`` in memory and assert disk is untouched.
        2. ``refresh``: write ``edits`` on disk (preserving mtimes) and refresh.
        3. ``cold``: open the edited checkout from scratch.
        4. ``restart``: open the edited checkout and reconstruct ``old`` via an
           undo overlay, simulating recovery after losing the prior view.

        Args:
            before: Project files before the change.
            edits: Replacements, additions and deletions by path.
            targets: Fully qualified names to query, including unchanged endpoints.
            settings: Extra options for ``open``, shared by all four runs.
            selectors: Request selectors even for documented contracts.
            gaps: Paths for which this test deliberately expects incomplete coverage.
            inspect: Qualified names to query with ``callees``.
            outline: Paths to query with ``outline``.

        Returns:
            A ``Review`` for scenario-specific assertions. Leaves the edited
            files on disk in ``self.root``.
        """
        after = {k: v for k, v in (before | edits).items() if v is not None}
        undo = {k: before.get(k) for k in edits}
        write_files(self.root, before)
        options = dict(root=str(self.root), **(settings or {}))
        baseline = None
        for mode in ("overlay", "refresh", "cold", "restart"):
            with Worker(BINARY) as worker:
                call = worker.call
                if mode == "restart":
                    # Simulate losing the last judged view. Reconstruct it from old bytes.
                    new = call("open", **options)["view"]
                    old = call("view", base=new, files=undo)["view"]
                else:
                    write_files(self.root, undo)
                    old = call("open", **options)["view"]
                    if mode == "overlay":
                        new = call("view", base=old, files=edits)["view"]
                        for name, text in before.items():
                            self.assertEqual((self.root / name).read_bytes(), text.encode("utf-8"))
                        for name in edits.keys() - before.keys():
                            self.assertFalse((self.root / name).exists())
                    else:
                        write_files(self.root, edits)
                        if mode == "refresh":
                            new = call("view", base=old)["view"]
                        else:
                            new = call("open", **options)["view"]
                self.assertNotEqual(new, old)
                result = Review(
                    diff=stable(call("changes", old=old, new=new)),
                    impact=stable(
                        call("impact", old=old, new=new, targets=targets, selectors=selectors)
                    ),
                    bindings={
                        k: stable(call("bindings", view=v)) for k, v in [(True, old), (False, new)]
                    },
                    types=stable(call("types", view=new)),
                    lint=stable(call("lint", view=new)),
                    callees={t: stable(call("callees", view=new, target=t)) for t in inspect},
                    outlines={p: stable(call("outline", view=new, path=p)) for p in outline},
                )
                if baseline is None:
                    baseline = result
                    self.check_evidence(result, {old: before, new: after}, gaps)
                else:
                    for field in vars(result):
                        self.assertEqual(
                            getattr(result, field), getattr(baseline, field), f"{mode} {field}"
                        )
        return baseline

    def check_evidence(self, result, versions, gaps):
        """Check exact gaps, disjoint site counts, byte ranges and obligation witnesses.

        Args:
            result: One complete two-view review.
            versions: Files indexed by view ID.
            gaps: Expected affected paths, or mapping of path to expected cause substring.
        """
        report = result.impact
        expected_gaps = set(gaps.keys()) if isinstance(gaps, Mapping) else set(gaps)
        for reply in [report, result.diff]:
            for g in reply["coverage_gaps"]:
                self.assertIsInstance(g.get("path"), str)
                detail = g.get("cause") or g.get("io")
                self.assertIsInstance(detail, str)
                self.assertTrue(detail)
            self.assertEqual({g["path"] for g in reply["coverage_gaps"]}, expected_gaps)
            if isinstance(gaps, Mapping):
                for path, text in gaps.items():
                    self.assertTrue(
                        any(
                            text in (g.get("cause") or g.get("io") or "")
                            for g in reply["coverage_gaps"]
                            if g["path"] == path
                        ),
                        (path, text, reply["coverage_gaps"]),
                    )
            self.assertTrue(reply["limits"])
            if reply["old"] != reply["view"]:
                for old in (True, False):
                    version = reply["old" if old else "view"]
                    actual = [
                        {k: v for k, v in gap.items() if k != "view"}
                        for gap in reply["coverage_gaps"]
                        if gap["view"] == version
                    ]
                    self.assertEqual(actual, result.bindings[old]["coverage_gaps"])
        self.assertEqual(report["counts"], Counter(s["answer"] for s in report["sites"]))
        self.assertEqual(
            report["review_owners"],
            len({json.dumps(s["owner"], sort_keys=True) for s in report["sites"] if s["review"]}),
        )
        obligations = set()
        for o in report["obligations"]:
            self.assertIn(o["check"], {"compatibility", "conformance", "potential"})
            pair = (o["view"], o["implementation"], o["declaration"])
            self.assertNotIn(pair, obligations)
            self.assertTrue(o["witnesses"])
            obligations.add(pair)
        for s in report["sites"]:
            self.assertIn(s["answer"], {"ruled_out", "unknown", "reaches", "covered"})
            self.assertEqual(s["review"], s["answer"] in {"reaches", "unknown"})
            self.assertTrue(s["reason"])
            source = versions[s["view"]][s["path"]].encode()
            self.assertGreaterEqual(s["start"], 0)
            self.assertLess(s["start"], s["end"])
            self.assertLessEqual(s["end"], len(source))
            source[s["start"] : s["end"]].decode()
            self.assertEqual(s["line"], 1 + source[: s["start"]].count(b"\n"))
            self.assertEqual(len(s["content_hash"]), 64)
            if s["answer"] == "covered":
                self.assertIn((s["view"], s["target"], s["declaration"]), obligations)
        for diag in result.lint["diagnostics"]:
            self.assertIn(diag["kind"], {"boundary", "dynamic_lookup", "receiver", "type_claim"})
            self.assertIn(diag["severity"], {"error", "warning", "suggestion"})
            self.assertIsInstance(diag["message"], str)
            self.assertTrue(diag["message"])
            if diag["kind"] == "receiver":
                self.assertTrue(diag["site"]["path"])
                self.assertIsInstance(diag["origins"], list)
            else:
                self.assertTrue(diag["path"])
                self.assertEqual(len(diag["content_hash"]), 64)

    def assert_calls(self, result, target, expected, *, old=False, kinds=("call",)):
        """Check that the multiset of ``(owner, answer)`` pairs for matching sites equals expected.

        Args:
            result: The review returned by ``compare``.
            target: Fully qualified target name.
            expected: Pairs of ``(owner, answer)`` (including ``reaches``,
                ``covered``, ``unknown``, and ``ruled_out``). Repeated calls
                require repeated pairs.
            old: Inspect the original view instead of the edited one.
            kinds: Syntax site kinds counted in the assertion.
        """
        calls = [
            (s["owner"], s["answer"]) for s in result.sites(target, old=old) if s["kind"] in kinds
        ]
        self.assertCountEqual(calls, expected)
