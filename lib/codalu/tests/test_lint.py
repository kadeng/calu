"""Check the wording, origin and severity of diagnostics on project files."""

from scenario import Scenario


class Annotations(Scenario):
    """Annotation suggestions should identify the declaration a reviewer could fix."""

    def test_missing_and_imprecise_result(self):
        """Name a shared factory even if it is outside the files selected for review."""
        for result, cause in [
            ("", "missing return annotation"),
            (" -> Any", "imprecise return annotation"),
        ]:
            with self.subTest(result=result):
                files = {
                    "factory.py": (
                        f"from typing import Any\ndef load_scene(){result}: return build()\n"
                    ),
                    "app.py": """from factory import load_scene
class Graph:
    def draw(self) -> None: pass
def show() -> None:
    scene = load_scene()
    scene.draw()
    scene.strip()
""",
                }
                review = self.compare(
                    files,
                    {"app.py": files["app.py"] + "\n"},
                    ["app.Graph.draw"],
                    settings={"judgement": ["app.py"]},
                )
                suggestions = [d for d in review.lint["diagnostics"] if d["kind"] == "receiver"]
                self.assertEqual(len(suggestions), 1, suggestions)
                item = suggestions[0]
                self.assertEqual(item["severity"], "suggestion")
                self.assertEqual(item["site"]["path"], "app.py")
                self.assertIn("load_scene", item["message"])
                self.assertIn(cause, item["message"])
                origin = item["origins"][0]
                self.assertEqual(origin["path"], "factory.py")
                self.assertEqual(origin["cause"], cause)
                self.assertTrue(origin["content_hash"])

    def test_known_receivers(self):
        """Keep direct module calls, builtin dictionaries and optional project values quiet."""
        app = """import storage
class Cache:
    def get(self) -> int: return 1
def read(items: dict, cache: Cache | None) -> None:
    storage.get()
    items.get("key")
    if cache is not None:
        cache.get()
"""
        r = self.compare(
            {"app.py": app, "storage.py": "def get() -> int: return 0"},
            {"app.py": app + "\n"},
            ["app.Cache.get"],
        )
        self.assertFalse([d for d in r.lint["diagnostics"] if d["kind"] == "receiver"])

    def test_typescript_parameters_and_boundaries(self):
        """Require typed rest parameters and results except on constructors and setters."""
        ts = """export class Cache {
    constructor(public path: string) {}
    set size(n: number) {}
    update(value: string, ...options) { return value; }
}"""
        r = self.compare(
            {"cache.ts": ts, "app.js": "function copy(x) { return x; }"},
            {"cache.ts": ts + "\n"},
            ["cache.Cache.update"],
        )
        errors = [d for d in r.lint["diagnostics"] if d["severity"] == "error"]
        self.assertEqual(
            {d["message"] for d in errors},
            {
                "missing annotation for options",
                "missing return annotation for Cache.update",
            },
        )
        self.assertTrue(all(d["path"] == "cache.ts" and d["kind"] == "boundary" for d in errors))

    def test_dynamic_lookup(self):
        """Keep dynamic lookups as warnings and missing parameter types as errors."""
        source = "def get(obj, key: str) -> object: return getattr(obj, key)\n"
        r = self.compare({"a.py": source}, {"a.py": source + "\n"}, ["a.get"])
        rows = r.lint["diagnostics"]
        self.assertEqual(
            {(d["kind"], d["severity"]) for d in rows},
            {("dynamic_lookup", "warning"), ("boundary", "error")},
        )
        self.assertTrue(all(d["path"] == "a.py" and d["content_hash"] for d in rows))
