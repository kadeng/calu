"""Check name and path prefiltering in YAML, JSON and XML client files.

``ProtocolAndCli`` also checks the worker's request validation, a refresh from
disk and the ``codalu query`` command. Only codalu processes read the fixtures.
None of the paths in the client files should cause a second read of the source,
or a read outside the caller's chosen checkout.
"""

import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from scenario import BINARY, Scenario, Worker, write_files

SOURCE = "class ParserConfig:\n    def get(self): return 0\n"
TARGET = "com.codalu.ParserConfig.get"
PATH = "com/codalu.py"


class ConfigReferences(Scenario):
    """Check both evidence and noise for a common method name across formats."""

    def test_qualified_keys_values_and_prose(self):
        """Check full tokens in keys and values. Ignore suffixes, bare names and comments."""
        examples = {
            "a.yaml": f"""get: get
{TARGET}: true
other: [unrelated.{TARGET}, '{TARGET}', "See {TARGET}()"]
# {TARGET}
""",
            "b.json": json.dumps(
                {
                    "get": "get",
                    TARGET: 1,
                    "other": ["unrelated." + TARGET, TARGET, "See " + TARGET + "()"],
                }
            ),
            "c.xml": f"""<doc get="get">
  <{TARGET} ignored="unrelated.{TARGET}" />
  <other value="{TARGET}">See {TARGET}()</other>
  <!-- {TARGET} -->
</doc>""",
        }
        r = self.compare(
            {PATH: SOURCE, **examples},
            {PATH: SOURCE.replace("0", "1")},
            [TARGET],
            settings={"config_names": "qualified"},
        )
        for path, text in examples.items():
            hits = r.sites(TARGET, path=path)
            self.assertEqual(len(hits), 3, (path, hits))
            for site in hits:
                self.assertEqual(site["answer"], "reaches")
                self.assertEqual(site["kind"], "name_in_text")
                self.assertEqual(text.encode()[site["start"] : site["end"]].decode(), TARGET)
                self.assertEqual(site["owner"]["path"], path)
                self.assertTrue(site["key_path"])

    def test_options_and_dynamic_python_lookup(self):
        """Control short-name YAML ``_target_`` lookups while keeping full targets and ``getattr``.

        Default and ``"lookups"`` modes keep a bare ``_target_: get`` candidate
        as ``unknown``, whereas ``"qualified"`` drops it; fully qualified
        ``_target_`` entries and Python ``getattr(obj, "get")`` stay visible in
        every mode.
        """
        source = SOURCE + 'def fetch(obj): return getattr(obj, "get")()\n'
        for mode, count in [(None, 1), ("lookups", 1), ("qualified", 0)]:
            with self.subTest(mode=mode):
                r = self.compare(
                    {
                        PATH: source,
                        "c.yml": f"a: {{_target_: get}}\nb: {{_target_: {TARGET}}}\nkey: get\n",
                    },
                    {PATH: source.replace("0", "1")},
                    [TARGET],
                    settings={"config_names": mode} if mode else {},
                )
                self.assertEqual(
                    len(r.sites(TARGET, path="c.yml", kind="lookup", answer="unknown")), count
                )
                self.assertEqual(len(r.sites(TARGET, path="c.yml", answer="reaches")), 1)
                self.assertTrue(r.sites(TARGET, path=PATH, kind="lookup", answer="unknown"))

    def test_paths_in_all_formats(self):
        """Keep relative and absolute paths distinct for files sharing a name."""
        absolute = (self.root / PATH).as_posix()
        files = {
            PATH: SOURCE,
            "other/codalu.py": SOURCE,
            "conf/job.yaml": f"source: ../{PATH}\nwrong: codalu.py\n",
            "conf/job.json": json.dumps([absolute, "other/codalu.py", "../../" + PATH]),
            "job.xml": f'<job path="./{PATH}">other/codalu.py</job>',
        }
        r = self.compare(
            files,
            {PATH: SOURCE.replace("0", "1")},
            [TARGET],
            settings={"config_names": "qualified"},
        )
        hits = r.sites(TARGET, kind="source_path")
        self.assertEqual({s["expression"] for s in hits}, {"../" + PATH, absolute, "./" + PATH})
        self.assertEqual(len(hits), 3)
        for hit in hits:
            self.assertEqual(hit["answer"], "unknown")
            self.assertIn(PATH, hit["reason"])

    def test_rust_and_typescript(self):
        """Use the same prefilter for Rust paths and TypeScript static methods."""
        r = self.compare_scenario(
            "config/config_rust_and_typescript", ["crate.A.get", "client.Service.get"]
        )
        for target in ["crate.A.get", "client.Service.get"]:
            self.assertEqual(len(r.sites(target, path="conf.json", old=True, answer="reaches")), 1)
            self.assertFalse(r.sites(target, path="conf.json"))

    def test_scoped_names(self):
        """Resolve a literal through a declared project dependency.

        The edit puts another prefix before the name, and the new view then has no site.
        """
        r = self.compare(
            {"lib/" + PATH: SOURCE, "site/c.xml": f"<plugin name='{TARGET}'/>"},
            {"site/c.xml": f"<plugin name='another.{TARGET}'/>"},
            ["lib::" + TARGET],
            settings={
                "projects": [
                    {"name": "lib", "root": "lib"},
                    {"name": "site", "root": "site", "depends_on": ["lib"]},
                ]
            },
        )
        self.assertEqual(
            len(r.sites("lib::" + TARGET, path="site/c.xml", old=True, answer="reaches")), 1
        )
        self.assertFalse(r.sites("lib::" + TARGET, path="site/c.xml"))

    def test_qualified_matches_in_broken_text(self):
        """Retain an exact dotted name while editing, even under the strict short-name policy."""
        text = f'["get", "other.get", "{TARGET}"'
        r = self.compare(
            {PATH: SOURCE, "data.json": text},
            {"data.json": text + "]"},
            [TARGET],
            settings={"config_names": "qualified"},
            gaps=["data.json"],
        )
        (unfinished,) = r.sites(TARGET, path="data.json", old=True)
        self.assertEqual(unfinished["expression"], TARGET)
        self.assertEqual(unfinished["answer"], "unknown")
        self.assertTrue(r.sites(TARGET, path="data.json", answer="reaches"))

    def test_broken_and_repaired(self):
        """Expose malformed documents as gaps. Never reuse a previous qualified match as proof."""
        for config, text in [("bad.json", '["' + TARGET + '"'), ("bad.xml", "<job>" + TARGET)]:
            with self.subTest(path=config):
                r = self.compare(
                    {PATH: SOURCE, config: text},
                    {config: "[]" if config.endswith(".json") else "<job/>"},
                    [TARGET],
                    gaps=[config],
                )
                self.assertTrue(
                    r.sites(TARGET, path=config, old=True, kind="text", answer="unknown")
                )
                self.assertFalse(r.sites(TARGET, path=config))

    def test_interpolations_adjacent_tokens_and_nested_gaps(self):
        """Extract tokens around interpolations and report nested interpolations under targets."""
        app = "class Encoder:\n    def __init__(self, opts=None): pass\ndef run(): pass\n"
        yaml_cfg = (
            'cmd: "python -m app.run --dir ${out_dir}"\n'
            'items:\n  - "call app.run ${arg}"\n'
            "train:\n  _target_: app.Encoder\n  opts:\n    dir: ${run.dir}\n"
        )
        json_cfg = "\ufeff" + json.dumps(
            {
                "cmd": "app.run ${x}",
                "nested": {"_target_": "app.Encoder", "opts": {"d": "${y}"}},
            }
        )
        xml_cfg = '<cfg cmd="app.run ${x}"><p>${y}/app.py</p></cfg>\n'
        r = self.compare(
            {"app.py": app, "a.yaml": yaml_cfg, "b.json": json_cfg, "c.xml": xml_cfg},
            {"app.py": app + "\ndef extra(): pass\n"},
            ["app.run", "app.Encoder.__init__"],
            gaps={"a.yaml": "interpolation", "b.json": "interpolation"},
        )
        run_hits = r.sites("app.run", answer="reaches")
        self.assertEqual(
            sorted((s["path"], s["owner"]["key_path"]) for s in run_hits),
            [
                ("a.yaml", "cmd"),
                ("a.yaml", "items[0]"),
                ("b.json", "cmd"),
                ("c.xml", "cfg/@cmd"),
            ],
        )
        enc_hits = r.sites("app.Encoder.__init__", answer="reaches")
        self.assertEqual(
            sorted((s["path"], s["owner"]["key_path"]) for s in enc_hits),
            [("a.yaml", "train._target_"), ("b.json", "nested._target_")],
        )
        xml_paths = r.sites("app.run", path="c.xml", kind="source_path", answer="unknown")
        self.assertEqual([s["owner"]["key_path"] for s in xml_paths], ["cfg/p"])

    def test_token_boundaries_and_xml_namespaces(self):
        """Strip punctuation and path prefixes around tokens and preserve XML namespace prefixes."""
        r = self.compare_scenario("config/config_token_boundaries_and_xml_namespaces", ["app.run"])
        run_sites = r.sites("app.run")
        self.assertEqual(
            sorted((s["path"], s["owner"]["key_path"], s["kind"], s["answer"]) for s in run_sites),
            [
                ("bounds.yaml", "a", "name_in_text", "reaches"),
                ("bounds.yaml", "b", "name_in_text", "reaches"),
                ("bounds.yaml", "c", "name_in_text", "reaches"),
                ("bounds.yaml", "d", "name_in_text", "reaches"),
                ("bounds.yaml", "e", "source_path", "unknown"),
                ("ns.xml", "cfg/@app:run", "name_in_text", "reaches"),
                ("ns.xml", "cfg/app:run", "name_in_text", "reaches"),
            ],
        )

    def test_broken_dtd_and_complex_yaml_fallbacks(self):
        """Degrade XML DTDs and complex YAML mapping keys safely with coverage gaps."""
        r = self.compare_scenario(
            "config/config_broken_dtd_and_complex_yaml_fallbacks",
            ["app.save"],
            gaps=["complex.yaml", "dtd.xml"],
        )
        self.assertEqual(
            sorted((s["path"], s["kind"], s["answer"]) for s in r.sites("app.save")),
            [
                ("complex.yaml", "text", "unknown"),
                ("dtd.xml", "text", "unknown"),
            ],
        )

    def test_xml_namespace_declarations(self):
        """A qualified name in a namespace declaration is found at its exact place."""
        xml = (
            '<r a="pkg.mod.near" note="a > b" xmlns:a = \'pkg.mod.n\'\n'
            '   xmlns="pkg&#46;mod.k">\n'
            '  <a:item other="pkg.mod.f"/>\n'
            '  <item xmlns="pkg.mod.n"/>\n'
            '  <plain xmlns="" xmlns:web="http://example.org/pkg/mod/n"/>\n'
            "</r>\n"
        )
        code = "def n(): pass\ndef k(): pass\ndef f(): pass\ndef near(): pass\n"
        r = self.compare(
            {"pkg/mod.py": code, "cfg.xml": xml},
            {"pkg/mod.py": code + "def extra(): pass\n"},
            ["pkg.mod.n", "pkg.mod.k", "pkg.mod.f", "pkg.mod.near"],
        )
        found = {
            name: [
                (s["owner"]["key_path"], xml[s["start"] : s["end"]], s["answer"])
                for s in r.sites(f"pkg.mod.{name}")
            ]
            for name in ("n", "k", "f", "near")
        }
        self.assertEqual(
            found,
            {
                "n": [
                    ("r/@xmlns:a", "pkg.mod.n", "reaches"),
                    ("r/item/@xmlns", "pkg.mod.n", "reaches"),
                ],
                "k": [("r/@xmlns", "pkg&#46;mod.k", "reaches")],
                "f": [("r/a:item/@other", "pkg.mod.f", "reaches")],
                "near": [("r/@a", "pkg.mod.near", "reaches")],
            },
        )

    def test_unterminated_interpolation_hides_no_name(self):
        """Text after a `${` without its `}` is read like other text."""
        files = {
            "pkg/mod.py": "def k(): pass\ndef z(): pass\n",
            "a.yaml": (
                'open: "${unclosed pkg.mod.k"\n'
                'nested: "${outer ${inner} pkg.mod.k"\n'
                'closed: "${pkg.mod.k} pkg.mod.z"\n'
                'empty: "pkg.mod.z ${"\n'
            ),
        }
        r = self.compare(
            files,
            {"pkg/mod.py": files["pkg/mod.py"] + "def extra(): pass\n"},
            ["pkg.mod.k", "pkg.mod.z"],
        )
        self.assertEqual(
            [(s["owner"]["key_path"], s["answer"]) for s in r.sites("pkg.mod.k")],
            [("open", "reaches"), ("nested", "reaches")],
        )
        self.assertEqual(
            [(s["owner"]["key_path"], s["answer"]) for s in r.sites("pkg.mod.z")],
            [("closed", "reaches"), ("empty", "reaches")],
        )


class ProtocolAndCli(unittest.TestCase):
    """Verify strict protocol validation, error codes, non-UTF8 config handling and CLI queries.

    Each test writes its fixtures to a temporary directory and runs local codalu
    worker or command-line processes on it.
    """

    def test_non_utf8_config_preserves_qualified_names(self):
        """Preserve qualified tokens in non-UTF8 configs even under config_names='qualified'."""
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            write_files(root, {"app.py": "def save(): return 1\n"})
            (root / "bad.yaml").write_bytes(b"a: \xff\nb: app.save\n")
            (root / "bad.json").write_bytes(b'{"a": "\xff", "b": "app.save"}')
            with Worker(BINARY) as w:
                for mode in ("lookups", "qualified"):
                    with self.subTest(config_names=mode):
                        snap = w.call("open", root=str(root), config_names=mode)
                        self.assertEqual(
                            {g["path"] for g in snap["coverage_gaps"]},
                            {"bad.yaml", "bad.json"},
                        )
                        imp = w.call("impact", view=snap["view"], targets=["app.save"])
                        self.assertEqual(
                            sorted((s["path"], s["kind"], s["answer"]) for s in imp["sites"]),
                            [("bad.json", "text", "unknown"), ("bad.yaml", "text", "unknown")],
                        )

    def test_strict_validation_error_codes_and_null_files_refresh(self):
        """Reject unknown fields, split -32601/-32602, and refresh disk on files=null."""
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            write_files(root, {"app.py": "def run(): return 1\n"})
            with subprocess.Popen(
                [BINARY, "serve"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            ) as proc:
                assert proc.stdin and proc.stdout
                requests = [
                    {"jsonrpc": "2.0", "id": 1, "method": "nope", "params": {}},
                    {
                        "jsonrpc": "2.0",
                        "id": 2,
                        "method": "open",
                        "params": {"root": str(root), "config_names": "short"},
                    },
                    {
                        "jsonrpc": "2.0",
                        "id": 3,
                        "method": "open",
                        "params": {"root": str(root), "excludes": ["a.yaml"]},
                    },
                    {
                        "jsonrpc": "2.0",
                        "id": 4,
                        "method": "open",
                        "params": {
                            "root": str(root),
                            "declared_bindings": [{"provider": "a", "protocol": "b", "extra": 1}],
                        },
                    },
                ]
                proc.stdin.write("\n".join(json.dumps(r) for r in requests) + "\n")
                proc.stdin.flush()
                proc.stdin.close()
                replies = [json.loads(proc.stdout.readline()) for _ in requests]
                proc.wait(timeout=10)
            self.assertEqual(
                [r["error"]["code"] for r in replies], [-32601, -32602, -32602, -32602]
            )
            self.assertIn("unknown field", replies[2]["error"]["message"])

            with Worker(BINARY) as w:
                base = w.call("open", root=str(root))
                overlay = w.call(
                    "view",
                    base=base["view"],
                    files={"app.py": "def run(): return 2\ndef overlay_only(): return 0\n"},
                )
                write_files(root, {"app.py": "def run(): return 3\ndef disk_only(): return 0\n"})
                refreshed = w.call("view", base=overlay["view"], files=None)
                outline = w.call("outline", view=refreshed["view"], path="app.py")
                unit_names = {u["name"] for u in outline["units"]}
                self.assertIn("disk_only", unit_names)
                self.assertNotIn("overlay_only", unit_names)

    def test_cli_query_validation_and_single_view_semantics(self):
        """Validate CLI query parameters and avoid attaching old views to single-view commands."""
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            write_files(root, {"app.py": "def run(): return 1\n", "broken.py": "def bad(\n"})
            for bad_method, bad_params in [
                ("impact", {"targets": ["app.run"], "config_names": "short"}),
                ("open", {"excludes": ["app.py"]}),
                ("stats", {"unknown_flag": True}),
            ]:
                proc = subprocess.run(
                    [BINARY, "query", bad_method, str(root), json.dumps(bad_params)],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertNotEqual(proc.returncode, 0, (bad_method, bad_params))

            stats = json.loads(
                subprocess.check_output(
                    [
                        BINARY,
                        "query",
                        "stats",
                        str(root),
                        json.dumps({"files": {"broken.py": "def fixed(): pass\n"}}),
                    ],
                    text=True,
                )
            )
            self.assertEqual(stats["coverage_gaps"], [])

            bindings = json.loads(
                subprocess.check_output(
                    [
                        BINARY,
                        "query",
                        "bindings",
                        str(root),
                        json.dumps({"files": {"broken.py": "def fixed(): pass\n"}}),
                    ],
                    text=True,
                )
            )
            self.assertEqual(bindings["coverage_gaps"], [])

            diff = json.loads(
                subprocess.check_output(
                    [
                        BINARY,
                        "query",
                        "changes",
                        str(root),
                        json.dumps({"files": {"app.py": "def renamed(): return 1\n"}}),
                    ],
                    text=True,
                )
            )
            self.assertEqual(diff["candidates"], ["app", "app.renamed", "app.run"])
            self.assertEqual(
                {u["id"] for u in diff["units"]},
                {"app", "app.renamed", "app.run"},
            )

    def test_single_token_source_path_sub_span_and_cli_full_hash(self):
        """Strip `:42` from single-token source paths and accept `full_hash` in a CLI query.

        That the option hashes every file again is not checked.
        """
        yaml_text = "entry: app.py:42\n"
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            write_files(root, {"app.py": "def run(): return 1\n", "cfg.yaml": yaml_text})
            with Worker(BINARY) as w:
                v = w.call("open", root=str(root))["view"]
                sites = w.call("impact", view=v, targets=["app.run"])["sites"]
            hits = [s for s in sites if s["path"] == "cfg.yaml" and s["kind"] == "source_path"]
            self.assertEqual(len(hits), 1)
            self.assertEqual(yaml_text[hits[0]["start"] : hits[0]["end"]], "app.py")

            stats = json.loads(
                subprocess.check_output(
                    [BINARY, "query", "stats", str(root), json.dumps({"full_hash": True})],
                    text=True,
                )
            )
            self.assertEqual(stats["files"], 2)

    def test_cli_query_refuses_view_handles(self):
        """`query` creates its own views, so a handle in the parameters is an error."""
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            write_files(root, {"app.py": "def run(): return 1\n"})
            overlay = {"files": {"app.py": "def run(): return 2\n"}}
            for method, params, name in [
                ("unit", {"target": "app.run", "view": "bogus"}, "view"),
                ("changes", {"old": 3}, "old"),
                ("changes", {"new": [1]}, "new"),
                ("impact", {"targets": ["app.run"], "old": "bogus"}, "old"),
                ("impact", {"targets": ["app.run"], "old": 3, **overlay}, "old"),
                ("impact", {"targets": ["app.run"], "old": None, **overlay}, "old"),
                ("stats", {"base": "bogus"}, "base"),
            ]:
                with self.subTest(method=method, params=params):
                    proc = subprocess.run(
                        [BINARY, "query", method, str(root), json.dumps(params)],
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    self.assertNotEqual(proc.returncode, 0)
                    self.assertIn(f"`{name}`", proc.stderr)
