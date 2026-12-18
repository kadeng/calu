"""Check that every coverage gap names its file, or says that it names none.

A caller runs a word search on exactly the files a gap names and falls back
completely for a gap whose ``path`` is ``None``. The cases copy the scenario
``config/gap_paths`` into a temporary directory and never execute it. The
file with invalid UTF-8 is written by the test, since a scenario file has to
be valid UTF-8.
"""

import hashlib
import subprocess
import tempfile
import unittest
from pathlib import Path

from codalu import Worker
from scenario import BINARY, copy_scenario

SCHEMA_OF_VERSION_1 = "18ea6498fae66662bbe7e889d2d4164a5b5ed075effcbb0be2897bfa3e415861"
"""SHA-256 of the output of ``codalu schema`` at protocol version 1."""
PYTHON_SYNTAX = "Expected `)`, found newline at byte range 64..65"
TS_SYNTAX = "JavaScript or TypeScript syntax error"
AMBIGUOUS = "ambiguous unit Shape, include the module"
BINDING = [{"provider": "Shape", "protocol": "shapes.first.Drawable"}]
FIXED = "from app import save\n\n\ndef store(record):\n    return save(record)\n"


def gap_set(reply):
    """Reduce a reply's coverage gaps to comparable pairs.

    Args:
        reply: A worker reply with ``coverage_gaps``.

    Returns:
        The set of ``(path, cause)`` pairs; ``path`` is ``None`` for a gap about no file.
    """
    return {(gap["path"], gap["cause"]) for gap in reply["coverage_gaps"]}


class GapPaths(unittest.TestCase):
    """Pin the ``path`` field of file gaps and of gaps that concern no single file."""

    def setUp(self):
        """Copy the scenario into a fresh checkout and add one undecodable file to it."""
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = copy_scenario("config/gap_paths", Path(temporary.name))
        (self.root / "web" / "latin1.ts").write_bytes(b"export const name = '\xe9t\xe9';\n")
        self.worker = Worker(BINARY)
        self.addCleanup(self.worker.__exit__)

    def test_file_gaps_name_their_file(self):
        """A parse error and an undecodable file each carry their checkout-relative path."""
        opened = self.worker.call("open", root=str(self.root))
        reply = self.worker.call("impact", view=opened["view"], targets=["app.save"])
        self.assertEqual(
            gap_set(reply),
            {
                ("pkg/unfinished.py", PYTHON_SYNTAX),
                ("web/unfinished.ts", TS_SYNTAX),
                ("web/latin1.ts", "invalid UTF-8"),
            },
        )
        # The broken file's use of the target is reported, not dropped with the facts.
        self.assertEqual(
            sorted({(s["path"], s["answer"]) for s in reply["sites"]}),
            [("app.py", "reaches"), ("pkg/unfinished.py", "unknown")],
        )

    def test_gap_about_no_file_has_a_null_path(self):
        """An ambiguous configured binding is about no file: its ``path`` is present and null."""
        opened = self.worker.call("open", root=str(self.root), declared_bindings=BINDING)
        reply = self.worker.call("bindings", view=opened["view"])
        self.assertEqual(
            gap_set(reply),
            {
                ("pkg/unfinished.py", PYTHON_SYNTAX),
                ("web/unfinished.ts", TS_SYNTAX),
                ("web/latin1.ts", "invalid UTF-8"),
                (None, AMBIGUOUS),
            },
        )
        for gap in reply["coverage_gaps"]:
            self.assertIn("path", gap)
        # The same spelling with its module is no gap: the null path is not a default.
        exact = [{"provider": "shapes.second.Shape", "protocol": "shapes.first.Drawable"}]
        named = self.worker.call("open", root=str(self.root), declared_bindings=exact)
        self.assertNotIn(None, {path for path, _ in gap_set(named)})

    def test_overlay_and_two_views_keep_the_paths(self):
        """An overlay that repairs one file drops that file's gap only, as a cold open does."""
        opened = self.worker.call("open", root=str(self.root), declared_bindings=BINDING)
        files = {"pkg/unfinished.py": FIXED}
        overlay = self.worker.call("view", base=opened["view"], files=files)
        after = {
            ("web/unfinished.ts", TS_SYNTAX),
            ("web/latin1.ts", "invalid UTF-8"),
            (None, AMBIGUOUS),
        }
        self.assertEqual(gap_set(overlay), after)
        both = self.worker.call(
            "impact", old=opened["view"], view=overlay["view"], targets=["app.save"]
        )
        self.assertEqual(
            {(gap["view"], gap["path"], gap["cause"]) for gap in both["coverage_gaps"]},
            {(overlay["view"], path, cause) for path, cause in after}
            | {(opened["view"], path, cause) for path, cause in after}
            | {(opened["view"], "pkg/unfinished.py", PYTHON_SYNTAX)},
        )
        (self.root / "pkg" / "unfinished.py").write_text(FIXED)
        with Worker(BINARY) as fresh:
            cold = fresh.call("open", root=str(self.root), declared_bindings=BINDING)
            self.assertEqual(gap_set(cold), after)

    def test_lost_worker_gap_has_a_null_path(self):
        """The client's gap for a dead worker is about no file."""
        self.worker.child.kill()
        self.worker.child.wait()
        reply = self.worker.call_or_gap("impact", view="lost", targets=["app.save"])
        (gap,) = reply["coverage_gaps"]
        self.assertIsNone(gap["path"])
        self.assertEqual((gap["scope"], gap["method"]), ("worker", "impact"))


class ProtocolVersion(unittest.TestCase):
    """Pin the output of ``codalu protocol-version``."""

    def test_prints_the_version_and_a_newline(self):
        """The subcommand prints the integer 1 with a newline and exits with 0."""
        done = subprocess.run(
            [BINARY, "protocol-version"], capture_output=True, text=True, check=False
        )
        self.assertEqual((done.returncode, done.stdout, done.stderr), (0, "1\n", ""))

    def test_rejects_arguments(self):
        """An extra argument is a usage error with exit code 2, not a version."""
        done = subprocess.run(
            [BINARY, "protocol-version", "extra"], capture_output=True, text=True, check=False
        )
        self.assertEqual((done.returncode, done.stdout), (2, ""))

    def test_the_request_schema_belongs_to_this_version(self):
        """The request schema is the one recorded for protocol version 1.

        A caller compares the version alone before its first request. So a
        change of the requests has to raise ``PROTOCOL_VERSION`` in
        ``crates/codalu-cli/src/protocol.rs``. When this test fails, raise the
        version, then record the new hash and the new version here and in
        ``test_prints_the_version_and_a_newline``.
        """
        schema = subprocess.run([BINARY, "schema"], capture_output=True, check=True).stdout
        self.assertEqual(hashlib.sha256(schema).hexdigest(), SCHEMA_OF_VERSION_1)


if __name__ == "__main__":
    unittest.main()
