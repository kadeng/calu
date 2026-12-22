"""When and how calu's own coding agent compacts a conversation that has grown long.

    85 % of the model's context window, at most `compact_at_tokens` = the limit

    a request over the limit ──► old tool results are emptied ──► at most half the limit? done
                                          │ no
                                          ▼
                                 the model sums up what is old, the newest part stays
                                          │ no summary
                                          ▼
                                 the oldest messages are dropped

This also happens within a turn, and when the provider refuses a request as too long. The
strategies are those of `pydantic-ai-harness`. The providers' own compaction is not used: only
the provider that made such a summary can read it, and the user can change the provider in the
middle of a conversation.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from pydantic_ai.capabilities import CompactionThreshold
from pydantic_ai.messages import ModelMessage, ModelResponse
from pydantic_ai_harness.compaction import (
    ClearToolResults,
    SlidingWindowCompaction,
    SummarizingCompaction,
    TieredCompaction,
)

if TYPE_CHECKING:
    from pydantic_ai import AgentRun

FULL_SHARE = 0.85
"""The share of the context window at which a conversation is compacted."""

ASSUMED_WINDOW = 128_000
"""The context window in tokens of a model whose window is not known."""

KEPT_RESULTS = 10
"""How many of the newest tool results are never emptied."""

KEPT_TOKENS = 20_000
"""How much of the newest part of a conversation stays as it is beside a summary."""


def compaction_at(limit: int) -> list[Any]:
    """Build the capabilities that compact a conversation once a request would exceed a limit.

    Args:
        limit: The limit in tokens.

    Returns:
        Pydantic AI capabilities for one run of an agent. A summary is written by the model
        that runs then, and its request counts among the run's requests.
    """
    kept = min(KEPT_TOKENS, limit // 4)
    return [
        CompactionThreshold(tokens=limit),
        TieredCompaction(
            tiers=[
                # What the user answered can't be read again, so it stays.
                ClearToolResults(keep_pairs=KEPT_RESULTS, exclude_tools=frozenset({"ask_user"})),
                SummarizingCompaction(keep_tokens=kept, keep_user_messages=True),
                SlidingWindowCompaction(keep_tokens=kept),
            ],
            target_tokens=limit // 2,
        ),
    ]


def turn_messages(run: AgentRun[None, str], start: int) -> list[ModelMessage]:
    """Collect everything a run added, with what a compaction has taken out of its history.

    Args:
        run: The run, at any point.
        start: How many messages its history had when it began.

    Returns:
        The messages in order, without the summaries.
    """
    found: list[ModelMessage] = []
    for compaction in run.compactions:
        found += (compaction.replaced or [])[start:]
        start = compaction.messages_after
    return found + run.all_messages()[start:]


def context_tokens(messages: Sequence[ModelMessage]) -> int | None:
    """Tell how much of the context window a conversation fills.

    Args:
        messages: The conversation.

    Returns:
        What the provider counted for the newest answer and the request before it; None if no
        answer has a count.
    """
    for message in reversed(messages):
        if isinstance(message, ModelResponse) and message.usage.input_tokens:
            return message.usage.input_tokens + message.usage.output_tokens
    return None
