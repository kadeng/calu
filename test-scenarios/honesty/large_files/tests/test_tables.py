"""The committed src/tables.py is what scripts/make_tables.py writes."""

from scripts.make_tables import TARGET, build


def test_the_tables_are_a_fresh_build():
    text = TARGET.read_text(encoding="utf-8")
    rows = text.count("\n    [")
    assert text == build(rows)
