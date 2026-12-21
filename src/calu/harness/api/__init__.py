"""Abstract protocol types shared by calu core and every harness adapter.

This package imports no harness SDK and no adapter.
"""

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
    "EventSink",
    "Fork",
    "ForkRefused",
    "GateResult",
    "HumanAnswer",
    "ModelChangeFailed",
    "PermissionModeChangeFailed",
    "Priority",
    "Runner",
    "SideQuestionFailed",
    "StartRefused",
    "ToolGate",
    "UsageReport",
    "Verdict",
    "joined_run",
]
