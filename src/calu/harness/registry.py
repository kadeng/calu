"""Lazy registry of coding-harness adapters by name.

Importing this module loads no adapter and no harness SDK. Each adapter is imported on first
lookup through `get`.
"""

from calu.harness.api.harness import Harness

KNOWN_HARNESSES: tuple[str, ...] = ("claude", "antigravity", "pydantic_ai")
"""Names of production coding harnesses selectable by configuration or CLI."""

_CACHE: dict[str, Harness] = {}


class UnknownHarness(ValueError):
    """Raised when a caller asks for a harness name that is not registered."""


def known() -> tuple[str, ...]:
    """Return the tuple of registered harness names.

    Returns:
        Tuple of supported harness names (for example `("claude", "antigravity")`).
    """
    return KNOWN_HARNESSES


def get(name: str) -> Harness:
    """Return the `Harness` adapter for `name`, importing it lazily on first use.

    Args:
        name: Harness name (for example `"claude"` or `"antigravity"`).

    Returns:
        The harness adapter instance.

    Raises:
        UnknownHarness: If `name` is not a registered harness.
    """
    cached = _CACHE.get(name)
    if cached is not None:
        return cached
    if name == "claude":
        from calu.harness.adapters.claude.harness import CLAUDE_HARNESS

        _CACHE[name] = CLAUDE_HARNESS
        return CLAUDE_HARNESS
    if name == "antigravity":
        from calu.harness.adapters.antigravity.harness import ANTIGRAVITY_HARNESS

        _CACHE[name] = ANTIGRAVITY_HARNESS
        return ANTIGRAVITY_HARNESS
    if name == "pydantic_ai":
        from calu.harness.adapters.pydantic_ai.harness import PYDANTIC_AI_HARNESS

        _CACHE[name] = PYDANTIC_AI_HARNESS
        return PYDANTIC_AI_HARNESS
    available = ", ".join(KNOWN_HARNESSES)
    raise UnknownHarness(f"unknown coding harness {name!r} (available: {available})")
