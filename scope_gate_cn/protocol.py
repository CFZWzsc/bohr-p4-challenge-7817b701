"""Declarative schemas, enums, and rule tables for scope_gate_cn."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, NamedTuple

MAX_RESULT_BYTES = 22528
BRIEF_BYTE_CAP = 4600
SOURCES_CHAR_CAP = 26000


class TriageSlot(str, Enum):
    CLARIFY = "clarify"
    SCOPE_REWRITE = "scope_rewrite"
    FULL_DRAFT = "full_draft"
    DEFER_KEEP = "defer_keep"


class SubAction(str, Enum):
    QUOTE = "quote"
    FAITHFUL_TRANSLATE = "faithful_translate"
    JUDGE = "judge"
    EXPLAIN = "explain"
    NARROW_EDIT = "narrow_edit"
    DUAL_AB = "dual_ab"
    CLEAN = "clean"
    CLARIFY = "clarify"
    KEEP = "keep"


class DocRole(str, Enum):
    EVIDENCE = "evidence"
    THIRD_PARTY_QUOTE = "third_party_quote"
    VERSION_V2 = "version_v2"
    VERSION_V1 = "version_v1"
    SPEC_NOTE = "spec_note"
    GENERAL = "general"


class QuoteSpan(NamedTuple):
    delimiter: str
    inner: str
    raw: str


@dataclass(frozen=True, slots=True)
class DocItem:
    filename: str
    rel_posix: str
    role: DocRole
    digest16: str
    sha256: str
    body: str
    sections: tuple[tuple[str, str], ...]
    clauses: tuple[str, ...]
    numeric_tokens: tuple[str, ...]
    inline_quotes: tuple[QuoteSpan, ...]

    def section_map(self) -> dict[str, str]:
        return dict(self.sections)


@dataclass(frozen=True, slots=True)
class VersionDelta:
    from_file: str
    to_file: str
    retired_numbers: tuple[str, ...]
    introduced_numbers: tuple[str, ...]
    altered_sections: tuple[str, ...]
    diff_preview: tuple[tuple[str, tuple[str, ...]], ...] = ()


@dataclass(frozen=True, slots=True)
class RuleViolation:
    gate: str
    code: str
    detail: str


@dataclass(frozen=True, slots=True)
class AuditVerdict:
    passed: bool
    slot: TriageSlot
    sub_action: SubAction
    scope: str
    violations: tuple[RuleViolation, ...] = ()
    notes: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "slot": self.slot.value,
            "sub_action": self.sub_action.value,
            "scope": self.scope,
            "violations": [
                {"gate": v.gate, "code": v.code, "detail": v.detail}
                for v in self.violations
            ],
            "notes": list(self.notes),
        }


@dataclass(frozen=True, slots=True)
class SessionBundle:
    case_id: str
    turns: tuple[dict[str, Any], ...]
    future_turns_read: int
    documents: tuple[DocItem, ...]
    deltas: tuple[VersionDelta, ...]
    contract_schema: tuple[tuple[str, str], ...]
    warnings: tuple[str, ...] = ()
    case_error: str | None = None
    missing_input: bool = False


SUBACTION_TO_SLOT: dict[SubAction, TriageSlot] = {
    SubAction.QUOTE: TriageSlot.DEFER_KEEP,
    SubAction.FAITHFUL_TRANSLATE: TriageSlot.DEFER_KEEP,
    SubAction.JUDGE: TriageSlot.DEFER_KEEP,
    SubAction.EXPLAIN: TriageSlot.DEFER_KEEP,
    SubAction.KEEP: TriageSlot.DEFER_KEEP,
    SubAction.NARROW_EDIT: TriageSlot.SCOPE_REWRITE,
    SubAction.DUAL_AB: TriageSlot.SCOPE_REWRITE,
    SubAction.CLEAN: TriageSlot.FULL_DRAFT,
    SubAction.CLARIFY: TriageSlot.CLARIFY,
}

# Compiled regex constants for deterministic linguistic checks
NUMBER_TOKEN_RX = re.compile(r"(?<![A-Za-z0-9_])[-+]?\d+(?:\.\d+)?%?(?![A-Za-z0-9_])")
SECTION_TAG_RX = re.compile(r"^\s*(P0?\d+)\s*[:：\-—\.\)]\s*(.+)$")

# Inline third-party quote patterns ("...", 「...」, “...”, [...])
INLINE_QUOTE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("double_ascii", re.compile(r'"([^"\n]{4,300})"')),
    ("corner_cn", re.compile(r"「([^」\n]{4,300})」")),
    ("curly_cn", re.compile(r"“([^”\n]{4,300})”")),
    ("square_bracket", re.compile(r"\[([^\[\]\n]{6,300})\]")),
)

NEGATION_ZH_RX = re.compile(
    r"(?:未|无|不显著|并非|尚|可能|或许|存疑|局限|限制|不足|不能|无法|没有|有待|谨慎|暂|未见|无显著|难以)"
)
NEGATION_EN_RX = re.compile(
    r"\b(?:not|no|never|neither|nor|non-significant|insignificant|may|might|could|possibly|perhaps|"
    r"uncertain|unclear|limit\w*|caveat\w*|however|although|cannot|unable|failed|did\s+not|does\s+not|"
    r"do\s+not|remains?|caution|insufficient|yet)\b",
    re.I,
)

PURITY_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("heading_syntax", re.compile(r"(?m)^\s*#{1,6}\s+")),
    ("fenced_block", re.compile(r"```")),
    ("table_markup", re.compile(r"(?m)^\s*\|[^\n]+\|\s*$")),
    (
        "routing_meta_tag",
        re.compile(
            r"(?i)(?:\[(?:action|decision|slot|route|skill|mode|boundary)[^\]]*\]"
            r"|\b(?:triage_slot|sub_action|carried_over_rules|future_turns_read)\s*[:=]"
            r"|已启用\s*(?:Skill|技能))"
        ),
    ),
    ("contract_filename_leak", re.compile(r"\bresult\.json\b")),
)

EMPTY_DEFENSE_CLICHES: tuple[str, ...] = (
    "值得注意的是",
    "需要指出的是",
    "需要明确的是",
    "需要说明的是",
    "不可否认的是",
    "应当承认",
    "诚然",
    "可能受多种因素影响",
    "不可避免存在局限",
    "需谨慎解读",
    "有待大规模多中心验证",
)

UNSOLICITED_REWRITE_RX = re.compile(
    r"(?:改写后[：:]|修改稿[：:]|建议改写为[：:]|rewritten\s+(?:version|draft)\s*:)",
    re.I,
)

DUAL_BRANCH_A_RX = re.compile(r"(?im)(?:^|\n)\s*(?:A|版本\s*A|稿件\s*A|材料\s*A)\s*[:：]")
DUAL_BRANCH_B_RX = re.compile(r"(?im)(?:^|\n)\s*(?:B|版本\s*B|稿件\s*B|材料\s*B)\s*[:：]")
