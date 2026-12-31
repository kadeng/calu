"""Check how uses of C, C++ and CUDA code are found, with and without ``clangd``.

The adapter knows names only, so most of what one name leaves open is ``unknown``. The scenario
``cfamily/shop`` has no build files. The tests that need ``clangd`` look for it as ``oracles.py``
says and are skipped without it.
"""

import unittest

from oracles import PROGRAMS, OracleTest
from scenario import Scenario

CLANGD = PROGRAMS / "clangd/bin/clangd"


class CFamily(OracleTest):
    """Uses in the scenario, by the text in quotes on their line."""

    scenario = "cfamily/shop"
    language = "cpp"
    scope = ("include", "src", "c", "gpu")
    suffixes = (".cpp", ".c", ".cu", ".cuh", ".h")

    def uses(self, target, setup=None):
        """Ask for the uses of a unit, without its declarations.

        Args:
            target: The unit's ID.
            setup: The setup of ``clangd``; it is not asked by default.

        Returns:
            As ``answers``.
        """
        return self.answers(target, self.open(), setup)


class Names(CFamily):
    """What the names alone tell."""

    def test_the_only_function_of_its_name(self):
        """A call of ``write_line`` can only mean that one, also in a macro.

        A place that merely names it may be a variable.
        """
        found = self.uses("c.log_h.write_line")
        self.assertEqual(
            {text: found[text] for text in ("call", "in a macro", "handed on")},
            {"call": "reaches", "in a macro": "reaches", "handed on": "unknown"},
        )

    def test_declarations_belong_together(self):
        """The prototype, with the documentation, and the definition are uses of each other."""
        view = self.open()
        for target, other in (
            ("c.log_h.write_line", "c/log.c"),
            ("c.log_c.write_line", "c/log.h"),
            ("include.shop.store_h.shop.Store.get", "src/store.cpp"),
            ("src.store_cpp.shop.Store.get", "include/shop/store.h"),
            ("gpu.scale_cu.scale", "gpu/scale.cuh"),
        ):
            reply = self.worker.call("impact", view=view, targets=[target])
            declared = [s for s in reply["sites"] if s["kind"] == "declaration"]
            self.assertEqual([(s["path"], s["answer"]) for s in declared], [(other, "reaches")])

    def test_what_a_file_keeps_for_itself(self):
        """Two files have a ``checked``, and neither sees the other's.

        A class of a source file is seen there only too, but its override can run through the
        base class.
        """
        self.assertEqual(
            self.uses("src.store_cpp.shop.checked"),
            {"helper here": "reaches", "helper of the other file": "ruled_out"},
        )
        found = self.uses("gpu.scale_cu.job.run")
        self.assertEqual(found["the function"], "ruled_out")
        self.assertEqual(found["method of this file"], "unknown")
        override = self.uses("src.uses_cpp.Loud.get")
        self.assertEqual(override["base class"], "unknown")

    def test_a_reviewer_gets_the_documentation_of_what_is_called(self):
        """``callees`` names all declarations, so the one with the documentation is there."""
        view = self.open()
        rows = self.worker.call("callees", view=view, target="c.main_c.main")["callees"]
        docs = {d["unit"]["doc"] for row in rows for d in row["definitions"]}
        self.assertIn("Write a line to the log.", docs)

    def test_a_recursive_call(self):
        """A recursive call means the function itself, and with an overload nobody can say.

        A call on another object with a method of the same name is not recursive, and neither is
        a call that names a base class or a namespace.
        """
        (self.root / "c/again.cpp").write_text(
            "int depth(int a) { return depth(a - 1); }\n"
            "int width(int a) { return width(a - 1); }\n"
            "int width(int a, int b) { return a + width(b); }\n"
            "struct Inner { int volume(); };\n"
            "struct Outer { Inner in; int volume() { return in.volume(); } };\n"
            "struct Top { virtual int area() { return 1; } };\n"
            "struct Side : Top { int area() { return Top::area(); } };\n"
            "int length(int a) { return other::length(a); }\n"
        )
        view = self.open()

        def called(name):
            """Give the definitions per call in a unit of the new file.

            Args:
                name: The unit's name in the file.

            Returns:
                Per call the IDs of its definitions.
            """
            target = f"c.again_cpp.{name}"
            rows = self.worker.call("callees", view=view, target=target)["callees"]
            return [[d["id"] for d in row["definitions"]] for row in rows]

        self.assertEqual(called("depth"), [["c.again_cpp.depth"]])
        self.assertEqual(called("width"), [[]])
        self.assertEqual(called("width#2"), [[]])
        self.assertEqual(called("Outer.volume"), [["c.again_cpp.Inner.volume"]])
        self.assertIn(["c.again_cpp.Top.area"], called("Side.area"))
        self.assertEqual(called("length"), [[]])

    def test_a_changed_prototype_and_an_included_source_file(self):
        """A refresh knows new overloads and new includes as a cold view does."""
        view = self.open()
        header = (self.root / "c/log.h").read_text()
        edits = {
            "c/log.h": header.replace("#endif\n#", "#").replace(
                "void write_line(const char *text);",
                "void write_line(const char *text);\nvoid write_line(const char *a, int b);",
            ),
            "src/uses.cpp": '#include "store.cpp"\nint n = checked(1, "included");\n',
        }
        fresh = self.worker.call("view", base=view, files=edits)["view"]
        for path, text in edits.items():
            (self.root / path).write_text(text)
        cold = self.open()
        self.assertEqual(fresh, cold)
        for target in ("c.log_h.write_line", "src.store_cpp.shop.checked"):
            replies = [
                self.worker.call("impact", view=v, targets=[target])["sites"] for v in (fresh, cold)
            ]
            self.assertEqual(*replies)
        self.assertEqual(self.answers("c.log_h.write_line", cold)["call"], "unknown")
        self.assertEqual(self.answers("src.store_cpp.shop.checked", cold)["included"], "reaches")


class NamesOfDirectives(Scenario):
    """C functions with the name of a directive or of a C++ keyword."""

    def test_names_of_directives_and_cpp_keywords(self):
        """``error`` and ``new`` get their uses, and strings and comments of macros give none.

        ``#error`` itself and ``new`` in the C++ file are no uses. The static function comes in
        through ``#include_next``, and the C++ file has one of the same name for itself.
        """
        targets = ["report_c.error", "report_c.new", "report_c.save", "part_c.helper"]
        review = self.compare_scenario("cfamily/names_of_directives", targets)

        def uses(target):
            """Give the uses of a function in the edited version, without its declarations.

            Args:
                target: The unit's ID.

            Returns:
                Path, owner, kind and answer of each use.
            """
            return [
                (s["path"], s["owner"], s["kind"], s["answer"])
                for s in review.sites(target)
                if s["kind"] != "declaration"
            ]

        self.assertCountEqual(
            uses("report_c.error"),
            [
                # The second word of `#error error`.
                ("main.c", "main_c", "macro", "reaches"),
                ("main.c", "main_c.FAIL", "macro", "reaches"),
                ("main.c", "main_c.main", "call", "reaches"),
                ("report.c", "report_c.save", "call", "reaches"),
            ],
        )
        # The grammar serves C++ too and takes `new(1)` for an operator, not for a call.
        self.assertEqual(uses("report_c.new"), [("main.c", "main_c.make", "reference", "unknown")])
        self.assertEqual(uses("report_c.save"), [("main.c", "main_c.KEEP", "macro", "reaches")])
        self.assertCountEqual(
            uses("part_c.helper"),
            [
                ("main.c", "main_c.main", "call", "reaches"),
                # Every file may see the functions of an included source file.
                ("apart.cpp", "apart_cpp.apart", "call", "unknown"),
            ],
        )


@unittest.skipUnless(CLANGD.is_file(), "no clangd (scripts/get-type-checkers.sh DIR clangd)")
class Clangd(CFamily):
    """What ``clangd`` adds."""

    def setUp(self):
        """Name the program."""
        super().setUp()
        self.setup = {"kind": "clangd", "program": str(CLANGD)}

    def test_a_method_with_a_common_name(self):
        """A template says nothing about its parameter, a base class may run the override."""
        store = self.uses("src.store_cpp.shop.Store.get", self.setup)
        self.assertEqual(
            store,
            {
                "base class": "reaches",
                "through the base class": "reaches",
                "result of a function": "reaches",
                "the override": "ruled_out",
                "another class": "ruled_out",
                "template parameter": "unknown",
            },
        )
        cache = self.uses("include.shop.store_h.shop.Cache.get", self.setup)
        self.assertEqual(
            cache,
            {
                "the override": "reaches",
                "through the base class": "unknown",
                "result of a function": "unknown",
                "base class": "unknown",
                "another class": "ruled_out",
                "template parameter": "unknown",
            },
        )

    def test_overloads_and_function_pointers(self):
        """Overloads with other numbers of parameters are told apart.

        A pointer to a function can hold any.
        """
        self.assertEqual(
            self.uses("include.shop.store_h.shop.run#2", self.setup),
            {
                "the function": "reaches",
                "overload with a number": "ruled_out",
                "overload with two": "ruled_out",
                "function pointer": "unknown",
                "the pointer itself": "ruled_out",
                "member that holds a function": "unknown",
                "the member itself": "ruled_out",
                "method of this file": "ruled_out",
            },
        )

    def test_a_kernel_without_the_sdk(self):
        """The launch of a kernel and a call on the device are found."""
        self.assertEqual(self.uses("gpu.scale_cuh.scale", self.setup)["launch"], "reaches")
        self.assertEqual(
            self.uses("gpu.scale_cu.job.run", self.setup)["method of this file"], "reaches"
        )

    def test_the_project_is_only_read(self):
        """No index and no other file appears."""
        before = sorted(self.root.rglob("*"))
        self.uses("src.store_cpp.shop.Store.get", self.setup)
        self.assertEqual(sorted(self.root.rglob("*")), before)

    def test_flags_reach_the_compiler(self):
        """Code behind a macro is only known with it."""
        path = self.root / "src/extra.cpp"
        path.write_text(
            '#include "shop/store.h"\n#ifdef EXTRA\nint more(shop::List &l) {\n'
            '  return l.get(1, "behind a macro");\n}\n#endif\n'
        )
        target = "include.shop.store_h.shop.Store.get"
        self.assertEqual(self.uses(target, self.setup)["behind a macro"], "unknown")
        setup = self.setup | {"flags": ["-DEXTRA"]}
        self.assertEqual(self.uses(target, setup)["behind a macro"], "ruled_out")


if __name__ == "__main__":
    unittest.main()
