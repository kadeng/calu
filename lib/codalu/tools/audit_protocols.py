"""Audit structural protocol matches and decoupling detection against a real checkout.

Opens the target repository in a local Codalu worker (reading ``CODALU`` from
the environment or defaulting to ``target/release/codalu``), prints the counts
of active obligations and pending structural ``protocol_matches`` grouped by
protocol, and runs in-memory overlay simulations (no files written on disk) to
verify that breaking a matching method triggers ``protocol_unmatches`` while
prepending a leading blank line does not.

Importing this script adds ``lib/codalu/python`` to ``sys.path`` and reads
``CODALU``; running ``main()`` spawns a Codalu worker, reads source files under
``--root``, and prints a summary to stdout.
"""

import argparse
import os
import re
import sys
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
BINARY = os.getenv("CODALU", HERE / "target/release/codalu")
sys.path.insert(0, str(HERE / "python"))
from codalu import Worker  # ruff: ignore[module-import-not-at-top-of-file]


def _break_first_method(source: str, match: dict) -> tuple[str, str] | None:
    """Mutate one matched method's signature in memory so the class stops matching its protocol.

    Adds a required keyword-only parameter, or renames the method when its
    parameter list contains ``*``. Only parameter lists without parentheses and
    comments (no ``#``), on one or several lines, are matched by the regex inside
    the class byte span; methods whose headers cannot be rewritten are skipped in
    favor of later matched methods.

    Args:
        source: Original decoded UTF-8 file text defining the matching class.
        match: One ``protocol_matches`` dictionary from Codalu.

    Returns:
        Pair ``(edited_source, method_name)`` if a ``def <method>(...)`` header
        was rewritten inside the class byte span, otherwise None.
    """
    raw = source.encode("utf-8")
    start = int(match["start"])
    end = int(match["end"])
    body = raw[start:end].decode("utf-8", errors="replace")
    for item in match.get("methods", ()):
        member = item["member"]
        pattern = re.compile(rf"(def\s+{re.escape(member)}\s*\()([^()#]*)\)")
        found = pattern.search(body)
        if found is None:
            continue
        params = found.group(2)
        # If the signature already uses `*`/`*args`/`**kwargs`, appending another
        # bare `*` is invalid syntax and variadic params may still satisfy the
        # protocol; renaming the method guarantees decoupling instead.
        if "*" in params:
            replacement = f"def _broken_{member}({params})"
        else:
            # A header over several lines usually ends with a comma already.
            sep = "" if params.rstrip().endswith(",") or not params.strip() else ", "
            replacement = f"{found.group(1)}{params}{sep}*, _codalu_break_sig: int)"
        mutated_body = body[: found.start()] + replacement + body[found.end() :]
        edited = (
            raw[:start].decode("utf-8", errors="replace")
            + mutated_body
            + raw[end:].decode("utf-8", errors="replace")
        )
        return edited, member
    return None


def main() -> int:
    """Inspect structural protocol matches on a checkout and verify overlay decoupling checks.

    Reads ``--root``, ``--analysis``, ``--source-roots``, and ``--simulate`` from
    the command line, starts a local Codalu worker (120 s request timeout), reads
    the matched files from disk without writing anything, and prints pending
    matches and per-check pass/fail lines to stdout.

    Returns:
        0 if every simulated decoupling check (up to ``--simulate`` mutable
        pending matches) produced the expected ``protocol_unmatch`` and the
        blank-line control edit produced none, else 1.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=HERE.parents[1], help="checkout to inspect")
    parser.add_argument(
        "--analysis", nargs="*", default=["src", "tests/unit"], help="directories to index"
    )
    parser.add_argument("--source-roots", nargs="*", default=["src"], help="Python import roots")
    parser.add_argument(
        "--simulate",
        type=int,
        default=5,
        help="how many pending protocol matches to test with in-memory decoupling overlays",
    )
    options = parser.parse_args()
    root = options.root.resolve()

    with Worker(BINARY, request_seconds=120) as worker:
        opened = worker.call(
            "open",
            root=str(root),
            analysis=options.analysis,
            source_roots=options.source_roots,
        )
        view = opened["view"]
        bindings = worker.call("bindings", view=view)
        pending = bindings.get("protocol_matches", [])
        obligations = bindings.get("obligations", [])

        by_proto: dict[str, list[dict]] = defaultdict(list)
        for match in pending:
            by_proto[match["protocol"]].append(match)

        print(
            f"Opened {opened['files']} files ({opened['units']} units, "
            f"{len(opened['coverage_gaps'])} gaps) in {opened['build_us'] / 1000:.1f} ms"
        )
        print(
            f"Obligations: {len(obligations)} | "
            f"Pending protocol_matches: {len(pending)} across {len(by_proto)} protocols"
        )
        for proto, items in sorted(by_proto.items()):
            providers = ", ".join(m["provider"] for m in items[:8])
            extra = f" (+{len(items) - 8} more)" if len(items) > 8 else ""
            print(f"  {proto} <- {providers}{extra}")

        failures = 0
        tested = 0
        for match in pending:
            if tested >= options.simulate:
                break
            rel_path = match["path"]
            full_path = root / rel_path
            if not full_path.is_file():
                continue
            original = full_path.read_text(encoding="utf-8")
            mutated = _break_first_method(original, match)
            if mutated is None:
                continue
            edited, member = mutated
            tested += 1

            # 1. Confirm the class via declared_bindings, then break one method in memory.
            bound_view = worker.call(
                "view",
                base=view,
                declared_bindings=[{"provider": match["provider"], "protocol": match["protocol"]}],
            )["view"]
            broken_view = worker.call(
                "view",
                base=bound_view,
                files={rel_path: edited},
            )["view"]
            diff = worker.call("changes", old=bound_view, new=broken_view)
            unmatched = [
                u
                for u in diff.get("protocol_unmatches", ())
                if u["provider"] == match["provider"] and u["protocol"] == match["protocol"]
            ]
            # 2. Verify a blank-line edit produces zero protocol_unmatches.
            noop_view = worker.call(
                "view",
                base=bound_view,
                files={rel_path: "\n" + original},
            )["view"]
            noop_diff = worker.call("changes", old=bound_view, new=noop_view)
            ok = (
                len(unmatched) == 1
                and unmatched[0]["was_bound"] is True
                and member in unmatched[0]["mismatched_members"]
                and noop_diff.get("protocol_unmatches", []) == []
            )
            status = "OK" if ok else "FAIL"
            print(f"  [{status}] decouple {match['provider']}.{member} from {match['protocol']}")
            if not ok:
                failures += 1
        print(
            f"Simulated {tested} decoupling checks: {tested - failures} passed, {failures} failed"
        )
        return int(failures > 0)


if __name__ == "__main__":
    sys.exit(main())
