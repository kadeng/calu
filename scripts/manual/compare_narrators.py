"""Compare models as calu's narrator: how long a narration takes and whether it keeps the rules.

The narrator retells Claude's thinking and text in indirect speech before the checkers
read them (`calu.context.narrator`, instructions `defaults/checkers/narrator.md`). A tool
call that follows thinking or text waits for the narration and then for the checkers, so
the narrator's speed is part of every such wait. A faster model helps only if its
narrations still keep what the instructions ask for. This script measures both, for each
model it is given, on the cases of `test-scenarios/narrator/cases.yaml`:

    uv run python scripts/manual/compare_narrators.py /tmp/narrators.md \
        anthropic:claude-haiku-5-5 \
        'fireworks:accounts/fireworks/models/nemotron-lightning-3p5-30b-a3b#reasoning-none'

A model is named as a session names its narrator's model, with its key in the
environment. A suffix after `#` adds one request setting, for a model that reasons before
it answers:

    #reasoning-none   Pydantic AI's `openai_reasoning_effort: "none"`, for a model behind
                      an OpenAI-compatible API such as Fireworks
    #thinking-off     Pydantic AI's `thinking: False`
    #thinking-low     Pydantic AI's `thinking: "low"`

Each case is narrated `--runs` times per model through `Narrator.narrate`, the call a
session makes, one request at a time and the models in turn. The script prints one row
per model and one per case and model, and writes every narration with its failed checks
to the output file, because the checks are word lists and do not replace reading.

A check that fails is not always a bad narration: a model may word a claim in a way the
list does not have. Read the narrations of the failed checks before you conclude. The
script prints no environment value.
"""

import argparse
import statistics
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import anyio
import yaml
from pydantic_ai.models import Model, infer_model
from pydantic_ai.models.openai import OpenAIChatModelSettings
from pydantic_ai.settings import ModelSettings

from calu.context.narrator import ClaudeOutput, Narrator, render_input
from calu.defaults import default_instructions
from calu.models import resolve_model

CASES = Path(__file__).resolve().parents[2] / "test-scenarios" / "narrator" / "cases.yaml"
"""The cases: texts to narrate with what each narration has to hold."""

SETTINGS: dict[str, ModelSettings] = {
    "reasoning-none": OpenAIChatModelSettings(openai_reasoning_effort="none"),
    "thinking-off": ModelSettings(thinking=False),
    "thinking-low": ModelSettings(thinking="low"),
}
"""The request settings a model's `#` suffix can name. "reasoning-none" is Pydantic AI's
setting for a model behind an OpenAI-compatible API. Its `thinking` setting reaches such
a model only if Pydantic AI's profile of the provider knows the model as one that reasons;
for Nemotron Lightning on Fireworks it did not on 2026-12-19, and `thinking: False`
changed nothing."""


@dataclass
class Case:
    """One text to narrate and the checks of its narration."""

    name: str
    rule: str
    """The rule of the narrator's instructions this case is for, in a few words."""
    blocks: list[ClaudeOutput]
    all_of: list[str] = field(default_factory=list[str])
    any_of: list[list[str]] = field(default_factory=list[list[str]])
    none_of: list[str] = field(default_factory=list[str])
    starts_with: list[str] = field(default_factory=list[str])
    min_chars: int = 0
    max_ratio: float = 0.0
    """The longest narration, as a share of the input's characters; 0 for no limit."""

    @property
    def input_chars(self) -> int:
        """Count the characters of the case's texts.

        Returns:
            The sum over its blocks.
        """
        return sum(len(block.text) for block in self.blocks)

    def failed(self, narration: str) -> list[str]:
        """Apply the case's checks to a narration.

        Args:
            narration: The narrator's answer.

        Returns:
            One line per check that does not hold; empty if all hold. Words are compared
            without regard to case.
        """
        text = narration.lower()
        found = [f"missing: {word}" for word in self.all_of if word.lower() not in text]
        found += [
            f"none of: {', '.join(group)}"
            for group in self.any_of
            if not any(word.lower() in text for word in group)
        ]
        found += [f"present: {word}" for word in self.none_of if word.lower() in text]
        if self.starts_with and not text.lstrip().startswith(
            tuple(start.lower() for start in self.starts_with)
        ):
            found.append(f"does not start with: {' or '.join(self.starts_with)}")
        if len(narration) < self.min_chars:
            found.append(f"shorter than {self.min_chars} characters")
        if self.max_ratio and len(narration) > self.max_ratio * self.input_chars:
            found.append(
                f"longer than {self.max_ratio:.0%} of the input "
                f"({len(narration)} of {self.input_chars} characters)"
            )
        return found


@dataclass
class Run:
    """One narration of one case by one model."""

    case: str
    seconds: float
    narration: str
    failed: list[str]
    error: str = ""
    """The exception of a run that gave no narration; "" otherwise."""


def load_cases(path: Path) -> list[Case]:
    """Read the cases file.

    Args:
        path: The YAML file.

    Returns:
        Its cases, in the file's order.
    """
    cases: list[Case] = []
    for entry in yaml.safe_load(path.read_text(encoding="utf-8")):
        blocks = [ClaudeOutput(block["kind"], block["text"].strip()) for block in entry["blocks"]]
        checks: dict[str, Any] = {
            key: entry[key]
            for key in ("all_of", "any_of", "none_of", "starts_with", "min_chars", "max_ratio")
            if key in entry
        }
        cases.append(Case(entry["name"], entry["rule"], blocks, **checks))
    return cases


def build_model(named: str) -> str | Model:
    """Build the model a session would use for a model string, with the suffix's setting.

    Args:
        named: A model string, optionally followed by `#` and a key of `SETTINGS`.

    Returns:
        What `calu.models.resolve_model` returns for the string; with a suffix, the model
        object with that request setting as its own.

    Raises:
        SystemExit: The suffix is not a key of `SETTINGS`.
    """
    name, _, suffix = named.partition("#")
    if not suffix:
        return resolve_model(name)
    if suffix not in SETTINGS:
        raise SystemExit(f"unknown setting #{suffix}; known: {', '.join(SETTINGS)}")
    model = resolve_model(name)
    model = infer_model(model) if isinstance(model, str) else model
    model._settings = SETTINGS[suffix]  # pyright: ignore[reportPrivateUsage]
    return model


async def narrate_all(models: list[str], cases: list[Case], runs: int) -> dict[str, list[Run]]:
    """Narrate every case with every model.

    Side effects: `runs` model requests per case and model, one at a time; prints a dot
    per request.

    Args:
        models: The model strings, each with its optional suffix.
        cases: The cases.
        runs: How often each case is narrated by each model.

    Returns:
        Model string -> its runs, in the order they were made.
    """
    instructions = default_instructions("narrator")
    narrators = {
        named: Narrator(instructions=instructions, model=build_model(named)) for named in models
    }
    done: dict[str, list[Run]] = {named: [] for named in models}
    for _round in range(runs):
        for case in cases:
            for named, narrator in narrators.items():
                started = time.monotonic()
                try:
                    narration = await narrator.narrate(case.blocks)
                except Exception as exc:
                    error = f"{type(exc).__name__}: {str(exc)[:200]}"
                    done[named].append(Run(case.name, time.monotonic() - started, "", [], error))
                else:
                    took = time.monotonic() - started
                    done[named].append(Run(case.name, took, narration, case.failed(narration)))
                print(".", end="", flush=True)
    print()
    return done


def summary(models: list[str], cases: list[Case], done: dict[str, list[Run]]) -> list[str]:
    """Render the two tables: one row per model, one row per case and model.

    Args:
        models: The model strings.
        cases: The cases.
        done: What `narrate_all` returned.

    Returns:
        Markdown lines.
    """
    lines = [
        "| Model | Median s | Slowest s | Characters per s | Narrations with every check held"
        " | No narration |",
        "|---|---|---|---|---|---|",
    ]
    for named in models:
        runs = [run for run in done[named] if not run.error]
        errors = len(done[named]) - len(runs)
        if not runs:
            lines.append(f"| `{named}` | | | | 0 of {len(done[named])} | {errors} |")
            continue
        seconds = [run.seconds for run in runs]
        rate = sum(len(run.narration) for run in runs) / sum(seconds)
        held = sum(1 for run in runs if not run.failed)
        lines.append(
            f"| `{named}` | {statistics.median(seconds):.2f} | {max(seconds):.2f} | {rate:.0f} "
            f"| {held} of {len(done[named])} | {errors} |"
        )
    lines += ["", "| Case | Input characters | " + " | ".join(f"`{m}`" for m in models) + " |"]
    lines.append("|---|---|" + "---|" * len(models))
    for case in cases:
        cells: list[str] = []
        for named in models:
            runs = [run for run in done[named] if run.case == case.name]
            good = sum(1 for run in runs if not run.error and not run.failed)
            median = statistics.median(run.seconds for run in runs)
            cells.append(f"{good} of {len(runs)} held, {median:.2f} s")
        lines.append(f"| {case.name} | {case.input_chars} | " + " | ".join(cells) + " |")
    return lines


def details(models: list[str], cases: list[Case], done: dict[str, list[Run]]) -> list[str]:
    """Render every narration with the checks it failed, case by case.

    Args:
        models: The model strings.
        cases: The cases.
        done: What `narrate_all` returned.

    Returns:
        Markdown lines.
    """
    lines: list[str] = []
    for case in cases:
        lines += ["", f"## {case.name}", "", f"Rule: {case.rule}", "", "Input:", ""]
        lines += ["```text", render_input(case.blocks), "```"]
        for named in models:
            for number, run in enumerate(
                (run for run in done[named] if run.case == case.name), start=1
            ):
                verdict = run.error or ("; ".join(run.failed) if run.failed else "every check held")
                lines += ["", f"`{named}`, run {number}, {run.seconds:.2f} s: {verdict}", ""]
                lines += ["```text", run.narration, "```"]
    return lines


def main() -> None:
    """Parse the arguments, run the comparison, print the tables and write the file.

    Raises:
        SystemExit: A model's suffix is unknown.
    """
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n", 1)[0])
    parser.add_argument("output", type=Path, help="Markdown file for the tables and narrations")
    parser.add_argument("models", nargs="+", help="model strings, each optionally with #setting")
    parser.add_argument("--runs", type=int, default=3, help="narrations per case and model")
    parser.add_argument("--cases", type=Path, default=CASES, help="the cases file")
    args = parser.parse_args()
    cases = load_cases(args.cases)
    done = anyio.run(narrate_all, args.models, cases, args.runs)
    table = summary(args.models, cases, done)
    print("\n".join(table))
    text = "\n".join(["# Narrators compared", "", *table, *details(args.models, cases, done)])
    args.output.write_text(text + "\n", encoding="utf-8")
    print(f"\nEvery narration: {args.output}", file=sys.stderr)


if __name__ == "__main__":
    main()
