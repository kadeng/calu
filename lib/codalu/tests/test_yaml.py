"""Check configuration references in temporary projects with four independent workers.

The harness writes YAML and Python examples under temporary roots. It never
imports a target, resolves environment variables or runs a configuration loader.
"""

from scenario import Scenario

APP = "class Encoder:\n    def __init__(self): pass\ndef run(): pass\n"
ENCODER = "app.Encoder.__init__"


class Configuration(Scenario):
    """Require a key path and exact source evidence for a configuration use."""

    def test_targets_with_unicode_and_custom_tags(self):
        """Match repeated constructors to their own keys, ignoring earlier comments."""
        config = """# app.Encoder
title: "pâté 🍃"
z:
  - !component
    size: 2
    _target_: 'app.Encoder' # app.Encoder
    label: x
    _recursive_: false
a: {_target_: app.Encoder, other: 1}
"""
        r = self.compare(
            {"app.py": APP, "conf.yaml": config},
            {"app.py": APP.replace("self", "self, size=1")},
            [ENCODER],
        )
        hits = r.sites(ENCODER, kind="name_in_text")
        self.assertEqual([s["line"] for s in hits], [6, 9])
        self.assertEqual([s["arguments"] for s in hits], [["size", "label"], ["other"]])
        for site, key in zip(hits, ["z[0]._target_", "a._target_"], strict=True):
            self.assertEqual(site["answer"], "reaches")
            self.assertEqual(site["owner"], {"path": "conf.yaml", "key_path": key})
            self.assertEqual(config.encode()[site["start"] : site["end"]], b"app.Encoder")

    def test_qualified_names_without_a_hydra_target(self):
        """Qualified strings in mappings and lists reach the unit. Bare words don't."""
        source = """items: [run, app.run, 'app:run', "call app.run now"]
run: example
---
nested: {job: !job app.run}
"""
        report = self.compare(
            {"app.py": APP, "settings.yml": source},
            {"app.py": APP.replace("run(): pass", "run(): return 1")},
            ["app.run"],
        )
        uses = report.sites("app.run", kind="name_in_text")
        self.assertEqual([s["line"] for s in uses], [1, 1, 1, 4])
        self.assertEqual([s["answer"] for s in uses], ["reaches"] * 4)
        self.assertEqual(
            [s["key_path"] for s in uses], ["items[1]", "items[2]", "items[3]", "nested.job"]
        )

    def test_interpolation_and_aliases(self):
        """Keep a scalar anchor usable, but disclose unresolved Hydra expressions."""
        source = """kind: &type app.Encoder
train:
  _target_: *type
  path: ${run.folder}/model
predict:
  _target_: ${dynamic.class}
"""
        r = self.compare(
            {"app.py": APP, "params.yaml": source},
            {"app.py": APP.replace("self", "self, path=None")},
            [ENCODER],
            gaps=["params.yaml"],
        )
        reasons = {gap["cause"] for gap in r.impact["coverage_gaps"]}
        self.assertTrue(any("train.path" in reason for reason in reasons))
        self.assertTrue(any("predict._target_" in reason for reason in reasons))
        self.assertEqual(
            [s["key_path"] for s in r.sites(ENCODER, kind="name_in_text")],
            ["kind", "train._target_"],
        )

    def test_overlay_removes_a_target(self):
        """An edit can remove a reference while the original stays reviewable."""
        r = self.compare(
            {"app.py": APP, "app.yaml": "call: {_target_: app.run}\n"},
            {"app.yaml": "call: {other: run}\n"},
            ["app.run"],
        )
        self.assertEqual(len(r.sites("app.run", old=True, kind="name_in_text")), 1)
        self.assertEqual(r.sites("app.run", kind="name_in_text"), [])

    def test_broken_config_and_container_target(self):
        """Incomplete YAML keeps word candidates. A nonscalar target reports a gap."""
        r = self.compare(
            {"app.py": APP, "params.yml": "broken: [app.run"},
            {"params.yml": "job:\n  _target_: [app.run]\n"},
            ["app.run"],
            gaps=["params.yml"],
        )
        self.assertTrue(r.sites("app.run", old=True, kind="text", answer="unknown"))
        self.assertTrue(any("_target_" in g["cause"] for g in r.diff["coverage_gaps"]))
