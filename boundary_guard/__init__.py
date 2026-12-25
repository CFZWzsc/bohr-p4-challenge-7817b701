"""Boundary Guard: clean-room multi-turn scientific writing task-boundary, version-lock, and scope-audit library."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

GUARD_RELEASE = "boundary-guard/2.0"

ACTION_MODES = frozenset({
    "verbatim_quote",
    "faithful_translate",
    "readonly_judge",
    "readonly_explain",
    "targeted_clean",
    "narrow_span_edit",
    "dual_ab_split",
    "clarify_only",
    "mixed_composite",
})

# Friendly alias normalization so agent shorthand never triggers false schema rejection
MODE_ALIASES: dict[str, str] = {
    "quote": "verbatim_quote",
    "translate": "faithful_translate",
    "faithful": "faithful_translate",
    "judge": "readonly_judge",
    "explain": "readonly_explain",
    "clean": "targeted_clean",
    "draft": "targeted_clean",
    "narrow_edit": "narrow_span_edit",
    "dual_ab": "dual_ab_split",
    "clarify": "clarify_only",
    "mixed": "mixed_composite",
}

ALLOWED_STATUSES = frozenset({
    "success",
    "clarification_needed",
    "partial",
    "insufficient_input",
    "failed",
    "answered",
    "completed",
    "complete",
})


@dataclass
class AttachmentUnit:
    filename: str
    rel_path: str
    role_hint: str        # "primary_source", "updated_version", "third_party_quote", "evidence_record", "other"
    sha256: str
    raw_text: str
    paragraphs: dict[str, str] = field(default_factory=dict)
    numbers: list[str] = field(default_factory=list)
