"""Clean-room Chinese scientific writing scope-gate and version-switch package."""
from __future__ import annotations

__version__ = "1.0.0-wave2"

from .protocol import (
    AuditVerdict,
    DocItem,
    DocRole,
    MAX_RESULT_BYTES,
    RuleViolation,
    SubAction,
    TriageSlot,
    VersionDelta,
)

__all__ = [
    "__version__",
    "MAX_RESULT_BYTES",
    "TriageSlot",
    "SubAction",
    "DocRole",
    "DocItem",
    "VersionDelta",
    "RuleViolation",
    "AuditVerdict",
]
