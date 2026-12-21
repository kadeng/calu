"""Abstract protocol types shared by calu core and every harness adapter.

This package imports no harness SDK and no adapter.
"""

from calu.harness.api.conversations import (
    ConversationArchive,
    Transcript,
    TurnText,
    unwitnessed_turn,
)
from calu.harness.api.harness import (
    Capabilities,
    Finding,
    Harness,
    Installation,
    SessionSpec,
)
from calu.harness.api.runner import (
    NOT_FROM_USER,
    NOT_FROM_USER_LABEL,
    EventSink,
    Fork,
    ForkRefused,
    GateResult,
    HumanAnswer,
    ModelChangeFailed,
    PermissionModeChangeFailed,
    Priority,
    Runner,
    SideQuestionFailed,
    StartRefused,
    ToolGate,
    UsageReport,
    Verdict,
    joined_run,
)

__all__ = [
    "NOT_FROM_USER",
    "NOT_FROM_USER_LABEL",
    "Capabilities",
    "ConversationArchive",
    "EventSink",
    "Finding",
    "Fork",
    "ForkRefused",
    "GateResult",
    "Harness",
    "HumanAnswer",
    "Installation",
    "ModelChangeFailed",
    "PermissionModeChangeFailed",
    "Priority",
    "Runner",
    "SessionSpec",
    "SideQuestionFailed",
    "StartRefused",
    "ToolGate",
    "Transcript",
    "TurnText",
    "UsageReport",
    "Verdict",
    "joined_run",
    "unwitnessed_turn",
]
