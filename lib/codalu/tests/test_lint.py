"""Check ``lint`` diagnostics and ``duck_types`` scans on synthetic project files.

Each test writes fixtures into a temporary checkout and starts local ``codalu``
workers without importing or executing any fixture code.
"""

from scenario import BINARY, Scenario, Worker, write_files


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


class DuckTypes(Scenario):
    """Scan for implicit duck typing, protocol/class candidates and high-fan-out origins."""

    def test_python_profiles_protocols_external_and_noise_filtering(self):
        """Group untyped/Any member uses, match existing protocols, and skip typed/module calls."""
        write_files(
            self.root,
            {
                "io_types.py": (
                    "from typing import Protocol\n"
                    "class Flushable(Protocol):\n"
                    "    @property\n"
                    "    def closed(self) -> bool: ...\n"
                    "    def flush(self) -> None: ...\n"
                    "class DiskLog:\n"
                    "    closed: bool = False\n"
                    "    def flush(self) -> None: pass\n"
                    "class MemLog:\n"
                    "    closed: bool = False\n"
                    "    def flush(self) -> None: pass\n"
                ),
                "app.py": (
                    "import json\n"
                    "from pathlib import Path\n"
                    "from typing import Any\n"
                    "from io_types import DiskLog\n"
                    "def drain(obj):\n"
                    "    if not obj.closed:\n"
                    "        obj.flush()\n"
                    "def shutdown(handle: Any) -> None:\n"
                    "    handle.close()\n"
                    "def typed(p: Path, log: DiskLog) -> str:\n"
                    "    log.flush()\n"
                    "    json.loads('{}')\n"
                    "    return p.read_text()\n"
                ),
            },
        )
        with Worker(BINARY) as w:
            view = w.call("open", root=str(self.root))["view"]
            full = w.call("duck_types", view=view, path="app.py")
            by_owner = {(p["owner"], p["receiver"]): p for p in full["profiles"]}
            self.assertEqual(set(by_owner), {("app.drain", "obj"), ("app.shutdown", "handle")})

            drain = by_owner["app.drain", "obj"]
            self.assertEqual(drain["called_methods"], [{"name": "flush", "arities": [0]}])
            self.assertEqual(drain["read_attributes"], ["closed"])
            self.assertEqual(drain["matching_protocols"], ["io_types.Flushable"])
            self.assertEqual(drain["matching_classes"], ["io_types.DiskLog", "io_types.MemLog"])
            self.assertEqual(drain["matching_class_count"], 2)

            shutdown = by_owner["app.shutdown", "handle"]
            self.assertEqual(shutdown["called_methods"], [{"name": "close", "arities": [0]}])
            self.assertEqual(shutdown["matching_protocols"], [])

            # Excluding external members drops `handle.close()` (no project `close`), keeps `drain`.
            proj_only = w.call(
                "duck_types", view=view, path="app.py", include_external=False
            )
            self.assertEqual(
                [(p["owner"], p["receiver"]) for p in proj_only["profiles"]],
                [("app.drain", "obj")],
            )
            # `min_members=2` also selects only `drain` (`flush` + `closed`).
            multi = w.call("duck_types", view=view, path="app.py", min_members=2)
            self.assertEqual(
                [(p["owner"], p["receiver"]) for p in multi["profiles"]],
                [("app.drain", "obj")],
            )

    def test_origin_fanout_and_typescript_interface_matching(self):
        """Rank shared unannotated factories by fan-out and match TypeScript structural types."""
        write_files(
            self.root,
            {
                "factory.py": "def open_sink(): return make()\n",
                "users.py": (
                    "from factory import open_sink\n"
                    "def a():\n"
                    "    s = open_sink()\n"
                    "    s.flush()\n"
                    "    s.close()\n"
                    "def b():\n"
                    "    s = open_sink()\n"
                    "    s.flush()\n"
                ),
                "ui.ts": (
                    "export interface Drawable {\n"
                    "    draw(): void;\n"
                    "    readonly width: number;\n"
                    "}\n"
                    "export function render(item: any): number {\n"
                    "    item.draw();\n"
                    "    return item.width;\n"
                    "}\n"
                    "export function typedRender(item: Drawable): number {\n"
                    "    item.draw();\n"
                    "    return item.width;\n"
                    "}\n"
                ),
            },
        )
        with Worker(BINARY) as w:
            view = w.call("open", root=str(self.root))["view"]
            py = w.call("duck_types", view=view, path="users.py")
            self.assertEqual(len(py["profiles"]), 2)
            top = py["origins"][0]
            self.assertEqual(top["path"], "factory.py")
            self.assertEqual(top["name"], "open_sink")
            self.assertEqual(top["profile_count"], 2)
            self.assertEqual(top["site_count"], 3)
            self.assertEqual(top["members"], ["close", "flush"])

            ts = w.call("duck_types", view=view, path="ui.ts")
            self.assertEqual(len(ts["profiles"]), 1)
            prof = ts["profiles"][0]
            self.assertEqual(prof["owner"], "ui.render")
            self.assertEqual(prof["receiver"], "item")
            self.assertEqual(prof["matching_protocols"], ["ui.Drawable"])

    def test_edge_cases_plain_js_skipped_and_subtree_filter(self):
        """Skip plain JS and external calls; trace self attrs, object top types and path prefix."""
        write_files(
            self.root,
            {
                "pkg/worker.py": (
                    "import sqlite3\n"
                    "class Worker:\n"
                    "    def __init__(self, client):\n"
                    "        self.client = client\n"
                    "    def stop(self) -> None:\n"
                    "        self.client.write('a')\n"
                    "        self.client.write('a', 'b')\n"
                    "        self.client.mode = 'closed'\n"
                    "        self.client.close()\n"
                    "def close_obj(x: object) -> None:\n"
                    "    x.close()\n"
                    "def external_db() -> None:\n"
                    "    conn = sqlite3.connect(':memory:')\n"
                    "    conn.close()\n"
                ),
                "other/ignored.py": "def f(x):\n    x.close()\n",
                "web/legacy.js": "function drain(obj) { obj.flush(); obj.close(); }\n",
            },
        )
        with Worker(BINARY) as w:
            view = w.call("open", root=str(self.root))["view"]
            # Plain JS must be ignored even without a path filter.
            all_res = w.call("duck_types", view=view)
            self.assertFalse(any(p["path"].endswith(".js") for p in all_res["profiles"]))

            # Directory-prefix filter restricts results to pkg/ only.
            pkg = w.call("duck_types", view=view, path="pkg")
            by_owner = {(p["owner"], p["receiver"]): p for p in pkg["profiles"]}
            self.assertEqual(
                set(by_owner),
                {
                    ("pkg.worker.Worker.stop", "self.client"),
                    ("pkg.worker.close_obj", "x"),
                },
            )
            stop = by_owner["pkg.worker.Worker.stop", "self.client"]
            self.assertEqual(
                stop["called_methods"],
                [{"name": "close", "arities": [0]}, {"name": "write", "arities": [1, 2]}],
            )
            self.assertEqual(stop["written_attributes"], ["mode"])
            self.assertEqual(stop["origins"][0]["name"], "Worker.__init__.client")

            obj_prof = by_owner["pkg.worker.close_obj", "x"]
            self.assertEqual(obj_prof["called_methods"], [{"name": "close", "arities": [0]}])

    def test_top_type_normalization_namespaces_callbacks_and_arity(self):
        """Normalize top types across unions/aliases, handle modules/callbacks, and check arity."""
        write_files(
            self.root,
            {
                "helper.py": (
                    "import sqlite3\n"
                    "from typing import Any\n"
                    "DEFAULT_CLIENT = sqlite3\n"
                    "GLOBAL_ANY: Any = build()\n"
                    "def open_sink(): return build()\n"
                ),
                "shapes.py": (
                    "from typing import Protocol\n"
                    "class TwoArgProtocol(Protocol):\n"
                    "    def draw(self, x: int, y: int) -> None: ...\n"
                    "class ZeroArg:\n"
                    "    def draw(self) -> None: pass\n"
                    "class TwoArg:\n"
                    "    def draw(self, x: int, y: int) -> None: pass\n"
                    "class AttrHolder:\n"
                    "    mode: str\n"
                    "    alias_fn = lambda self: None\n"
                    "def free_only_func(): pass\n"
                ),
                "app.py": (
                    "import storage\n"
                    "from typing import Any as Anything, Optional\n"
                    "from helper import GLOBAL_ANY, open_sink\n"
                    "class Box:\n"
                    "    def __init__(self, x: object) -> None:\n"
                    "        self.x = x\n"
                    "    def run(self, a: Optional[Anything], b: object) -> None:\n"
                    "        a.draw()\n"
                    "        y = b\n"
                    "        y.close()\n"
                    "        self.x.close()\n"
                    "        open_sink().flush()\n"
                    "        GLOBAL_ANY.flush()\n"
                    "        storage.get()\n"
                    "def check_attr(h):\n"
                    "    h.mode\n"
                    "    h.free_only_func()\n"
                ),
                "ui.ts": (
                    "export class Conn { close(): void {} }\n"
                    "export function typedItems(items: Conn[], bag: any | null): void {\n"
                    "    items.forEach(item => item.close());\n"
                    "    bag.flush();\n"
                    "}\n"
                    "export function untypedItems(raw: any[]): void {\n"
                    "    raw.forEach(x => x.close());\n"
                    "}\n"
                ),
            },
        )
        with Worker(BINARY) as w:
            view = w.call("open", root=str(self.root))["view"]
            py = w.call("duck_types", view=view, path="app.py")
            by_key = {(p["owner"], p["receiver"]): p for p in py["profiles"]}
            self.assertEqual(
                set(by_key),
                {
                    ("app.Box.run", "a"),
                    ("app.Box.run", "y"),
                    ("app.Box.run", "self.x"),
                    ("app.Box.run", "open_sink()"),
                    ("app.Box.run", "GLOBAL_ANY"),
                    ("app.check_attr", "h"),
                },
            )
            # `a.draw()` with 0 args matches ZeroArg and rejects TwoArg/TwoArgProtocol.
            self.assertEqual(by_key["app.Box.run", "a"]["matching_classes"], ["shapes.ZeroArg"])
            self.assertEqual(by_key["app.Box.run", "a"]["matching_protocols"], [])
            # `storage.get()` (module namespace) is skipped while `open_sink().flush()` and
            # `GLOBAL_ANY.flush()` remain profiled.

            # `include_external=False` keeps `AttrHolder.mode` and drops `free_only_func`.
            internal = w.call("duck_types", view=view, path="app.py", include_external=False)
            check_prof = next(
                p
                for p in internal["profiles"]
                if (p["owner"], p["receiver"]) == ("app.check_attr", "h")
            )
            self.assertEqual(check_prof["read_attributes"], ["mode"])
            self.assertEqual(check_prof["called_methods"], [])

            # TS typed `items.forEach(item => item.close())` is skipped, while `bag` and
            # untyped `raw` remain flagged without leaking `<local@N>` in origins.
            ts = w.call("duck_types", view=view, path="ui.ts")
            ts_receivers = {(p["owner"], p["receiver"]) for p in ts["profiles"]}
            self.assertEqual(
                ts_receivers,
                {("ui.typedItems", "bag"), ("ui.untypedItems", "x")},
            )
            for orig in ts["origins"]:
                self.assertNotIn("<local@", orig["name"])

    def test_empty_list_and_lint_branches(self):
        """Empty list literal retains unknown element uncertainty without collapsing unions."""
        source = (
            "class Circle:\n"
            "    def draw(self) -> None: pass\n"
            "def f() -> None:\n"
            "    items = []\n"
            "    items[0].draw()\n"
        )
        r = self.compare({"app.py": source}, {"app.py": source + "\n"}, ["app.Circle.draw"])
        self.assertEqual(
            r.answers("app.Circle.draw", expression="items[0].draw"), {"app.f": "unknown"}
        )
