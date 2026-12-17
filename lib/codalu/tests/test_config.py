"""Check name and path prefiltering in YAML, JSON and XML client files.

Only the worker reads these fixtures. None of their paths should cause a
second read of the source, or a read outside the caller's chosen checkout.
"""

import json

from scenario import Scenario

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
        files = {
            "src/lib.rs": "pub struct A; impl A { pub fn get() {} }",
            "client.ts": "export class Service { static get() {} }",
            "conf.json": '["get", "crate::A::get", "client.Service.get", "other.Service.get"]',
        }
        r = self.compare(files, {"conf.json": '["get"]'}, ["crate.A.get", "client.Service.get"])
        for target in ["crate.A.get", "client.Service.get"]:
            self.assertEqual(len(r.sites(target, path="conf.json", old=True, answer="reaches")), 1)
            self.assertFalse(r.sites(target, path="conf.json"))

    def test_scoped_names(self):
        """Resolve a literal through a declared project dependency in the current view."""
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
