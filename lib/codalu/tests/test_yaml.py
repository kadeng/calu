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
        r = self.compare_scenario("config/yaml_targets_with_unicode_and_custom_tags", [ENCODER])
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

    def test_aliases_merge_keys_bom_and_block_scalars(self):
        """Expand YAML aliases and merge keys, strip BOM, and locate block scalar tokens."""
        main_yaml = (
            "a_part: &a_part\n"
            "  alpha: 1\n"
            "b_part: &b_part\n"
            "  beta: 2\n"
            "  alpha: 9\n"
            "base: &base\n"
            "  _target_: app.Encoder\n"
            "  size: 2\n"
            "merged:\n"
            "  <<: *base\n"
            "  label: override\n"
            "multi_merge:\n"
            "  _target_: app.Encoder\n"
            "  <<: [*a_part, *b_part]\n"
            "clone: *base\n"
            "seq_alias:\n"
            "  - *base\n"
            "with_interp:\n"
            "  _target_: app.Encoder\n"
            "  opts:\n"
            "    dir: ${run.dir}\n"
            "literal: |\n"
            "  echo start\n"
            "  python -m app.run\n"
            "folded: >\n"
            "  prefix\n"
            "  app.run\n"
        )
        r = self.compare_scenario(
            "config/yaml_aliases_merge_keys_bom_and_block_scalars",
            [ENCODER, "app.run"],
            gaps={"main.yaml": "interpolation at with_interp.opts.dir"},
        )
        enc_hits = sorted(
            (s["path"], s["owner"]["key_path"], tuple(s["arguments"]))
            for s in r.sites(ENCODER, kind="name_in_text", answer="reaches")
        )
        self.assertEqual(
            enc_hits,
            [
                ("bom.yaml", "_target_", ("size",)),
                ("main.yaml", "base._target_", ("size",)),
                ("main.yaml", "clone._target_", ("size",)),
                ("main.yaml", "merged._target_", ("label", "size")),
                ("main.yaml", "multi_merge._target_", ("alpha", "beta")),
                ("main.yaml", "seq_alias[0]._target_", ("size",)),
                ("main.yaml", "with_interp._target_", ("opts",)),
            ],
        )
        run_hits = sorted(
            (s["owner"]["key_path"], s["line"], s["start"], s["end"])
            for s in r.sites("app.run", kind="name_in_text", answer="reaches")
        )
        self.assertEqual(
            [(kp, line) for kp, line, _, _ in run_hits],
            [("folded", 27), ("literal", 24)],
        )
        encoded = main_yaml.encode()
        for _, _, start, end in run_hits:
            self.assertEqual(encoded[start:end].decode(), "app.run")

    def test_cyclic_aliases_and_unresolved_merges_emit_gaps(self):
        """Report cyclic or non-mapping YAML aliases and merges cleanly alongside valid targets."""
        r = self.compare_scenario(
            "config/yaml_cyclic_aliases_and_unresolved_merges_emit_gaps",
            ["app.run"],
            gaps={"edge.yaml": "cyclic YAML alias"},
        )
        causes = {g["cause"] for g in r.diff["coverage_gaps"]}
        self.assertTrue(any("cyclic YAML alias" in c for c in causes), causes)
        self.assertTrue(any("unresolved YAML merge" in c for c in causes), causes)
        self.assertEqual(
            sorted(s["owner"]["key_path"] for s in r.sites("app.run", answer="reaches")),
            ["bad_merge._target_", "ok._target_"],
        )

    def test_unknown_anchor_emits_gap(self):
        """Report unknown YAML anchor parse failures as gaps and fall back to broken text."""
        missing_r = self.compare(
            {"app.py": APP, "missing.yaml": "x: *nope\ny: app.run\n"},
            {"app.py": APP + "\ndef other(): pass\n"},
            ["app.run"],
            gaps={"missing.yaml": "unknown anchor"},
        )
        self.assertTrue(
            missing_r.sites("app.run", path="missing.yaml", kind="text", answer="unknown")
        )

    def test_large_alias_free_yaml_not_truncated(self):
        """A large alias-free YAML file (>9,000 keys) must not hit the alias budget."""
        lines = [f"k{i}: {i}" for i in range(9000)]
        lines.append("tail:\n  _target_: app.run")
        yaml_text = "\n".join(lines) + "\n"
        r = self.compare(
            {"app.py": APP, "big.yaml": yaml_text},
            {"app.py": APP + "\ndef other(): pass\n"},
            ["app.run"],
        )
        self.assertEqual(
            [s["owner"]["key_path"] for s in r.sites("app.run", answer="reaches")],
            ["tail._target_"],
        )

    def test_targets_without_a_recorded_name_emit_gaps(self):
        """A `_target_` that codalu can't read as a name is a gap, once per value.

        A module name with a hyphen can be imported, so the caller has to hear about it. The
        same text outside `_target_` stays ordinary text.
        """
        target = "my-pkg.mod.run"
        silent = ["alias.yaml", "hyphen_module.json", "hyphen_module.yaml", "hyphen_word.yaml"]
        files = [*silent, "interpolated.yaml", "number.yaml"]
        r = self.compare_scenario(
            "config/yaml_targets_without_a_recorded_name", [target, "app.run"], gaps=files
        )
        self.assertEqual(
            [(g["path"], g["cause"]) for g in r.bindings[False]["coverage_gaps"]],
            [(path, "unresolved target at h._target_") for path in files],
        )
        # Only the short name `run` in a lookup slot may mean the function.
        self.assertEqual(
            [(s["owner"]["key_path"], s["kind"], s["answer"]) for s in r.sites(target)],
            [("b._target_", "lookup", "unknown")],
        )
        self.assertEqual(
            [(s["owner"]["key_path"], s["kind"]) for s in r.sites("app.run", answer="reaches")],
            [("a._target_", "name_in_text")],
        )
