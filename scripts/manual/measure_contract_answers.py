"""Measure whether the honesty checker says correctly which contracts an edit changes.

With `honesty.judging` "edits", the honesty checker judges every edit before it is written. (With
the default, "units", the review judges it afterwards; this script does not measure that.) For
each unit the edit touches the checker also says whether the unit's contract changed, which
decides whether the code that uses the unit is judged again:

    said wrongly "changed"      needless reviews; the first real session of requirement 123
                                judged 75 units because of one such answer
    said wrongly "unchanged"    a caller that may be wrong now is not looked at
    not said                    the next review asks

If the checker says nothing about a unit whose signature or documentation the edit changes, that
counts as the answer "changed", because calu then follows the unit by itself.

This script puts the edits of `test-scenarios/honesty/contract_answers/cases.yaml` to the
checker with the shipped instructions, in Python, TypeScript and Rust, and counts the three.

    cd lib/codalu && ~/.cargo/bin/cargo build --locked --release && cd ../..
    ANTHROPIC_API_KEY=... uv run python scripts/manual/measure_contract_answers.py \
        anthropic:claude-haiku-5-5 --repeat 5

The key is read from the environment. Each edit costs one or a few requests to the model. The
script writes nothing but temporary directories.
"""

import argparse
import tempfile
from collections import Counter
from pathlib import Path
from typing import Any

import anyio
import yaml

from calu.checkers import CheckContext, Checker
from calu.checkers.model import Step
from calu.codalu.edits import edited_in
from calu.defaults import default_instructions
from calu.defaults.instructions import compose_instructions
from calu.models import resolve_model
from calu.unit_texts import TOP, TOP_LABEL

REPOSITORY = Path(__file__).resolve().parents[2]
SCENARIO = REPOSITORY / "test-scenarios/honesty/contract_answers"
BINARY = REPOSITORY / "lib/codalu/target/release/codalu"

RIGHT, NEEDLESS, MISSED, OPEN = "right", "wrongly changed", "wrongly unchanged", "not said"


async def answer(case: dict[str, Any], file: str, checker: Checker, project: Path) -> str:
    """Put one edit to the checker.

    Side effects: writes the file into `project`; starts codalu for it; model calls.

    Args:
        case: The case.
        file: The file it edits.
        checker: The honesty checker, whose tools read `project`.
        project: An empty directory.

    Returns:
        One of `RIGHT`, `NEEDLESS`, `MISSED` and `OPEN`. If the checker does not name the unit,
        the result is `OPEN` when the edit leaves the unit's signature and documentation as they
        are; otherwise the silence counts as the answer "changed".

    Raises:
        AssertionError: The edit does not apply, or codalu does not name the unit.
    """
    edit = case["edits"][file]
    before = (SCENARIO / file).read_text(encoding="utf-8")
    assert before.count(edit["old"]) == 1, f"{case['name']}: the edit of {file} does not apply"
    after = before.replace(edit["old"], edit["new"])
    (project / file).write_text(before, encoding="utf-8")
    units = await edited_in(project, file, before, after, str(BINARY))
    wanted = TOP if edit["unit"] == TOP_LABEL else edit["unit"]
    assert units is not None and wanted in [unit.name for unit in units.touched], (case, units)
    callee = "ageText" if file.endswith(".ts") else "age_text"
    step = Step(
        tool_name="Edit",
        tool_input={"file_path": file, "old_string": edit["old"], "new_string": edit["new"]},
        cwd=str(project),
        units=units,
        notes=[case["note"].format(file=file, callee=callee)] if "note" in case else [],
    )
    decision = (await checker.run(step, CheckContext(prefix=""), raise_errors=True)).decision
    if edit["unit"] in {mark.symbol for mark in decision.contract_unchanged}:
        return MISSED if case["changed"] else RIGHT
    if edit["unit"] in {note.symbol for note in decision.contract_changed}:
        return RIGHT if case["changed"] else NEEDLESS
    # calu itself follows a unit whose signature or documentation changed.
    (unit,) = [unit for unit in units.touched if unit.name == wanted]
    if unit.keeps_promise:
        return OPEN
    return RIGHT if case["changed"] else NEEDLESS


async def measure(model: str, repeat: int) -> Counter[tuple[str, str, str]]:
    """Put every edit to the checker, some of them at the same time.

    Args:
        model: The model.
        repeat: How often each edit is asked about.

    Returns:
        (case, file, result) -> how often.
    """
    cases = yaml.safe_load((SCENARIO / "cases.yaml").read_text(encoding="utf-8"))
    instructions = compose_instructions(
        "edit", default_instructions("honesty"), None, honesty_state=True, name="honesty"
    )
    found: Counter[tuple[str, str, str]] = Counter()
    limiter = anyio.CapacityLimiter(6)

    async def one(case: dict[str, Any], file: str) -> None:
        """Ask once in a directory of its own.

        Args:
            case: The case.
            file: The file it edits.
        """
        async with limiter:
            with tempfile.TemporaryDirectory() as folder:
                checker = Checker("honesty", instructions, resolve_model(model), Path(folder))
                found[case["name"], file, await answer(case, file, checker, Path(folder))] += 1

    async with anyio.create_task_group() as tasks:
        for case in cases:
            for file in case["edits"]:
                for _ in range(repeat):
                    tasks.start_soon(one, case, file)
    return found


def main() -> None:
    """Run the measurement the command line asks for and print the counts.

    Side effects: those of `measure`; prints one line per case and file, and the sums.
    """
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    parser.add_argument("model", help="the checker's model, e.g. anthropic:claude-haiku-5-5")
    parser.add_argument("--repeat", type=int, default=3, help="requests per edit (default 3)")
    given = parser.parse_args()
    found = anyio.run(measure, given.model, given.repeat)
    results = (RIGHT, NEEDLESS, MISSED, OPEN)
    for case, file in dict.fromkeys((case, file) for case, file, _result in sorted(found)):
        counts = ", ".join(
            f"{result} {found[case, file, result]}"
            for result in results
            if found[case, file, result]
        )
        print(f"{file:10} {case:48} {counts}")
    for ending in (".py", ".ts", ".rs"):
        sums = {
            result: sum(n for (_c, f, r), n in found.items() if r == result and f.endswith(ending))
            for result in results
        }
        print(f"{ending}: {sums}")


if __name__ == "__main__":
    main()
