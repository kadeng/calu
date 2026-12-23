"""Which optional functions the attached session offers, and what the client says otherwise.

Not every session carries everything this client has a place for. An older calu has no side
question, no usage figures and no change of model in a running session. No session can
stop one subagent. A session can withdraw a queued message that calu still holds
(`chat.retract`), but this client does not send that request, so `capabilities` never reports
`queue_withdraw`. Each such function is one `Capability` here, with the sentence the client
shows while it is not available. Every "not available
from this session" text of the client comes from this table. Therefore the list of missing
functions in the help screen and the texts in the views cannot disagree, and a protocol
addition switches a function on in one place (`capabilities`).
"""

from dataclasses import dataclass
from typing import Any

NOT_AVAILABLE = "not available from this session"
"""The phrase every such text starts with."""


@dataclass(frozen=True)
class Capability:
    """One optional function: its name in the client and the text shown while it is missing."""

    key: str
    title: str
    reason: str


CAPABILITIES: tuple[Capability, ...] = (
    Capability(
        "usage",
        "Usage figures (cost, context, limits)",
        f"{NOT_AVAILABLE}: it reports the cost and the number of turns only",
    ),
    Capability(
        "rate_limits",
        "Used quota (5-hour and weekly limits)",
        f"{NOT_AVAILABLE}: it does not pass on the rate-limit state of Claude Code",
    ),
    Capability(
        "context_fill",
        "Fill of the context window",
        f"{NOT_AVAILABLE}: it does not report the size of the conversation",
    ),
    Capability(
        "live_model_change",
        "Change of model in a running session",
        f"{NOT_AVAILABLE}: it applies the model when it starts",
    ),
    Capability(
        "side_question",
        "Side question (/btw)",
        f"{NOT_AVAILABLE}: every message enters the main conversation",
    ),
    Capability(
        "live_effort_change",
        "Change of effort in a running session",
        f"{NOT_AVAILABLE}: the effort is fixed when a session starts (/effort, then /stop and"
        " /start)",
    ),
    Capability(
        "subagent_direct",
        "Messages to a foreground or finished subagent",
        f"{NOT_AVAILABLE}: only a running background subagent takes messages, relayed by the"
        " main agent",
    ),
    Capability(
        "queue_withdraw",
        "Withdraw or edit a queued message",
        f"{NOT_AVAILABLE}: a sent message cannot be withdrawn",
    ),
    Capability(
        "stop_subagent",
        "Stop one subagent",
        f"{NOT_AVAILABLE}: interrupt ends the whole turn",
    ),
    Capability(
        "permission_mode",
        "Permission mode of the agent",
        f"{NOT_AVAILABLE}: its agent has no modes to switch between",
    ),
)
"""Every optional function the client has a place for, in the order the help screen lists
them."""

_BY_KEY = {capability.key: capability for capability in CAPABILITIES}

GROWN_WITH_RATE_LIMITS = frozenset(
    {"usage", "rate_limits", "context_fill", "live_model_change", "side_question"}
)
"""The functions a session offers if its snapshot carries `rate_limits`: that field came into
the protocol together with the requests `side.ask`, `usage.get` and `model.set` and the event
`usage.update`. The protocol version did not change with them, so the field is the sign."""


CLAUDE_CHOICES = (
    ("fable", "opus", "sonnet", "haiku"),
    ("low", "medium", "high", "xhigh", "max"),
)
"""The models and efforts of a session that announces no capabilities. Such a server is older
than calu's other harnesses, so it runs Claude Code."""


@dataclass(frozen=True)
class Capabilities:
    """The optional functions the attached session offers."""

    available: frozenset[str] = frozenset()
    models: tuple[str, ...] = ()
    """The models to choose from; empty if the session names none. Another one can be typed."""
    efforts: tuple[str, ...] = ()
    """The levels of effort the session's harness knows; empty if it has none."""

    def has(self, key: str) -> bool:
        """Tell whether the session offers a function.

        Args:
            key: A key of `CAPABILITIES`.

        Returns:
            True if the function can be used.
        """
        return key in self.available

    def reason(self, key: str) -> str | None:
        """Return the text to show for a function the session does not offer.

        Args:
            key: A key of `CAPABILITIES`.

        Returns:
            None if the session offers the function, else the sentence that says why not.

        Raises:
            KeyError: If the key names no capability.
        """
        return None if key in self.available else _BY_KEY[key].reason

    def missing(self) -> list[Capability]:
        """List the functions the session does not offer.

        Returns:
            The capabilities that are off, in the order of `CAPABILITIES`.
        """
        return [capability for capability in CAPABILITIES if capability.key not in self.available]


def capabilities(snapshot: dict[str, Any]) -> Capabilities:
    """Derive the capabilities from a `state.get` result.

    When `snapshot` carries an explicit `capabilities` object (from a harness-aware server),
    its boolean flags and `modes` list decide which client features are enabled. Otherwise
    falls back to the legacy `rate_limits` / `permission_mode` presence checks for older
    servers.

    Args:
        snapshot: The snapshot as the session returned it.

    Returns:
        The capabilities the snapshot shows.
    """
    explicit = snapshot.get("capabilities")
    if isinstance(explicit, dict):
        found: set[str] = set()
        if explicit.get("usage_report"):
            found.add("usage")
        if explicit.get("rate_limits"):
            found.add("rate_limits")
        if explicit.get("context_usage"):
            found.add("context_fill")
        if explicit.get("model_switch"):
            found.add("live_model_change")
        if explicit.get("side_questions"):
            found.add("side_question")
        if explicit.get("modes"):
            found.add("permission_mode")
        return Capabilities(
            frozenset(found),
            tuple(explicit.get("models") or ()),
            tuple(explicit.get("efforts") or ()),
        )
    found = set(GROWN_WITH_RATE_LIMITS if "rate_limits" in snapshot else ())
    if "permission_mode" in snapshot:
        found.add("permission_mode")
    return Capabilities(frozenset(found), *CLAUDE_CHOICES)
