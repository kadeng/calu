"""Measure how much of our own agent's requests a provider takes from its prompt cache.

    CALU_PLACE_FILE=/nonexistent uv run python scripts/manual/measure_prompt_cache.py \\
        --env-file ~/.env anthropic:claude-haiku-5-5 mistral:mistral-5-flash
    ... --compact-at 25000 mistral:mistral-5-flash      with a compaction in the middle

Costs money: about 20 requests per model with a conversation that grows to some 40,000 tokens,
which is one or two US cents with the two models above. It runs calu's own coding agent
(`calu.harness.pydantic_ai.loop.CodingAgent`) without a session: a stand-in for the gate lets
every call pass. The agent works in a temporary directory with generated files, which it only
reads. The keys come from the environment file and are printed nowhere.

For every request, those of a compaction included, it prints the input tokens, how many of them
the provider read from its cache and wrote to it, and the output. At the end it prints the price
of the input relative to a run without a cache. The factors are Anthropic's for a cache that
lasts an hour (read 0.1, write 2) and 0.1 for reads elsewhere; look up the price list before you
quote the result.
"""

import argparse
import os
import tempfile
from pathlib import Path
from typing import Any

import anyio
from dotenv import dotenv_values
from pydantic_ai.messages import ModelResponse
from pydantic_ai.models.wrapper import WrapperModel
from pydantic_ai.usage import RequestUsage

from calu.harness.api import GateResult, HumanAnswer, Verdict
from calu.harness.pydantic_ai.loop import COMPACTED, CodingAgent, LoopSettings
from calu.harness.pydantic_ai.storage import ConversationStore
from calu.protocol.messages import AssistantText, Event, TurnResult

WORDS = "maple quartz ember violin harbor saddle lantern orchid pepper canyon willow bronze"
"""The word in the last line of each file, in order."""

PROMPTS = (
    "The last line of each of the twelve files part_00.txt to part_11.txt is a single word. I need "
    "one list with all twelve words in order. Read the files completely, one file per tool call "
    "and one call after another, and answer when you have all twelve. One rule for this whole "
    "conversation: end your answers with the word OVER.",
    "Which of those words comes first in the alphabet?",
    "Read part_03.txt once more and say how many lines it has.",
)
"""The rule in the first one shows whether a compaction keeps what the user said."""


class OpenGate:
    """A `ToolGate` that lets every call pass."""

    async def pre_tool_use(self, step: object) -> GateResult:
        """Let the call pass."""
        return GateResult(Verdict.PASS)

    async def ask(self, step: object) -> HumanAnswer:
        """Allow the call."""
        return HumanAnswer(allow=True)

    async def review_write_set(self, step: object) -> str:
        """Say nothing."""
        return ""

    async def tool_succeeded(self, step: object) -> None:
        """Do nothing."""

    async def review_subagent_result(self, result: object) -> GateResult:
        """Let the report pass."""
        return GateResult(Verdict.PASS)


class Counted(WrapperModel):
    """A model that remembers what each of its requests used."""

    def __init__(self, name: str) -> None:
        """Wrap a model.

        Args:
            name: The model as Pydantic AI names it.
        """
        super().__init__(name)
        self.used: list[RequestUsage] = []

    async def request(self, *args: Any, **kwargs: Any) -> ModelResponse:
        """Send a request and remember its usage."""
        response = await super().request(*args, **kwargs)
        self.used.append(response.usage)
        return response


async def measure(name: str, compact_at: int) -> None:
    """Run the prompts on a model and print the answers and what each request was billed.

    Side effects: sends requests to the model's provider; writes generated files and the
    conversation into a temporary directory, which is removed.

    Args:
        name: The model as Pydantic AI names it.
        compact_at: The number of tokens at which the conversation is compacted.
    """
    model = Counted(name)
    marks: dict[int, str] = {}
    print(f"\n{name}")
    with tempfile.TemporaryDirectory(prefix="calu-cache-") as folder:
        project = Path(folder)
        for number, word in enumerate(WORDS.split()):
            lines = [f"line {n}: the quick brown fox {number * n} jumps" for n in range(220)]
            text = "\n".join([*lines, word])
            (project / f"part_{number:02}.txt").write_text(text, encoding="utf-8")
        settings = LoopSettings(
            model=model, effort="low", sandbox=False, compact_at_tokens=compact_at
        )
        agent = CodingAgent(project, settings, ConversationStore(project / ".store"))
        ended = 0

        async def sink(event: Event) -> None:
            """Print the end of a turn, and mark the first request after a compaction."""
            nonlocal ended
            if isinstance(event, AssistantText) and event.text == f"*{COMPACTED}*":
                marks[len(model.used)] = "compacted"
            if isinstance(event, TurnResult):
                ended += 1
                print(f"  turn {ended}: {'FAILED ' if event.is_error else ''}{event.result[:2000]}")

        async with anyio.create_task_group() as tasks:
            tasks.start_soon(agent.run, OpenGate(), sink)
            await agent.ready.wait()
            for count, prompt in enumerate(PROMPTS, 1):
                await agent.send(prompt, "later")
                while ended < count:
                    await anyio.sleep(0.05)
            agent.stop()

    print(f"{'request':>8}{'input':>9}{'read':>9}{'written':>9}{'cached':>8}{'output':>8}")
    for number, used in enumerate(model.used, 1):
        cached = used.cache_read_tokens / max(used.input_tokens, 1)
        print(
            f"{number:>8}{used.input_tokens:>9}{used.cache_read_tokens:>9}"
            f"{used.cache_write_tokens:>9}{cached:>8.0%}{used.output_tokens:>8}"
            f"  {marks.get(number, '')}"
        )
    total = sum(used.input_tokens for used in model.used)
    read = sum(used.cache_read_tokens for used in model.used)
    written = sum(used.cache_write_tokens for used in model.used)
    price = (total - read - written) + 0.1 * read + 2 * written
    print(f"   total{total:>9}{read:>9}{written:>9}{read / max(total, 1):>8.0%}")
    print(f"   the input costs {price / max(total, 1):.0%} of what it would without a cache")


def main() -> None:
    """Read the arguments and measure one model after another."""
    parser = argparse.ArgumentParser(description="Measure our own agent's prompt cache hits.")
    parser.add_argument("models", nargs="+", help="e.g. mistral:mistral-5-flash")
    parser.add_argument("--env-file", type=Path, help="a file with the providers' API keys")
    parser.add_argument("--compact-at", type=int, default=600_000, help="tokens")
    given = parser.parse_args()
    if given.env_file:
        for name, value in dotenv_values(given.env_file.expanduser()).items():
            if value and name.endswith("_API_KEY"):
                os.environ.setdefault(name, value)
    for model in given.models:
        anyio.run(measure, model, given.compact_at)


if __name__ == "__main__":
    main()
