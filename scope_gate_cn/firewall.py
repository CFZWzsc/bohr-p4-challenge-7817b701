"""Dispatch-table boundary firewall and deterministic 4-slot triage classifier."""
from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .corpus import collapse_spaces, harvest_inline_quotes, segment_clauses
from .protocol import (
    AuditVerdict,
    DUAL_BRANCH_A_RX,
    DUAL_BRANCH_B_RX,
    EMPTY_DEFENSE_CLICHES,
    NEGATION_EN_RX,
    NEGATION_ZH_RX,
    NUMBER_TOKEN_RX,
    PURITY_PATTERNS,
    RuleViolation,
    SUBACTION_TO_SLOT,
    SubAction,
    TriageSlot,
    UNSOLICITED_REWRITE_RX,
)

CheckFn = Callable[[str, dict[str, Any], dict[str, Any]], tuple[RuleViolation, ...]]


def _resolve_doc(index_state: dict[str, Any], hint: str | None, fallback_role: str | None = None) -> dict[str, Any] | None:
    docs = index_state.get("documents") or []
    if hint:
        cleaned = re.split(r"[#:@]", str(hint).strip())[0]
        target = Path(cleaned).name.lower()
        for doc in docs:
            if doc.get("filename", "").lower() == target or (target and target in doc.get("rel_posix", "").lower()):
                return doc
        return None
    if fallback_role:
        for doc in docs:
            if doc.get("role") == fallback_role:
                return doc
    return docs[0] if docs else None


def _extract_scope_body(doc: dict[str, Any] | None, scope: str) -> str:
    if not doc:
        return ""
    sc_upper = (scope or "all").strip().upper()
    sec_map = doc.get("sections") or {}
    if sc_upper in sec_map:
        return str(sec_map[sc_upper])
    return str(doc.get("body") or "")


def coerce_slot_and_action(record: dict[str, Any]) -> tuple[TriageSlot, SubAction]:
    raw_sub = str(record.get("sub_action") or record.get("mode") or "").strip().lower()
    raw_slot = str(record.get("slot") or "").strip().lower()

    sub_lookup = {item.value: item for item in SubAction}
    slot_lookup = {item.value: item for item in TriageSlot}

    sub = sub_lookup.get(raw_sub)
    slot = slot_lookup.get(raw_slot)

    if sub is not None and slot is None:
        slot = SUBACTION_TO_SLOT[sub]
    elif slot is not None and sub is None:
        match slot:
            case TriageSlot.CLARIFY:
                sub = SubAction.CLARIFY
            case TriageSlot.SCOPE_REWRITE:
                sub = SubAction.NARROW_EDIT
            case TriageSlot.FULL_DRAFT:
                sub = SubAction.CLEAN
            case TriageSlot.DEFER_KEEP:
                sub = SubAction.KEEP
    elif slot is None and sub is None:
        slot, sub = TriageSlot.DEFER_KEEP, SubAction.KEEP

    return slot, sub  # type: ignore[return-value]


def infer_triage_from_turns(
    turns: list[dict[str, Any]] | tuple[dict[str, Any], ...],
    docs: list[dict[str, Any]],
) -> dict[str, Any]:
    """Deterministic 4-slot triage classifier for current visible turn (zero rule carryover)."""
    if not turns:
        return {
            "slot": TriageSlot.DEFER_KEEP.value,
            "sub_action": SubAction.KEEP.value,
            "scope": "all",
            "source": docs[0]["filename"] if docs else "",
            "single_paragraph": False,
        }

    latest = turns[-1]
    req = collapse_spaces(
        str(latest.get("request") or latest.get("prompt") or latest.get("text") or latest.get("task_instruction") or "")
    )
    prior_reqs = " ".join(str(t.get("request") or "") for t in turns[:-1])

    para_hit = re.search(r"\b(P0?\d+)\b", req, re.I)
    scope = para_hit.group(1).upper() if para_hit else "all"
    if any(k in req for k in ("首句", "第一句", "第1句")):
        scope = "first_sentence"

    # Explicit source mention beats recency
    chosen_src = ""
    for d in docs:
        fn = str(d.get("filename") or "")
        if fn and fn.lower() in req.lower():
            chosen_src = fn
            break
    if not chosen_src:
        cur_atts = latest.get("attachments") or latest.get("files") or []
        for ca in cur_atts:
            base = Path(str(ca)).name
            if any(d.get("filename") == base for d in docs):
                chosen_src = base
                break
    if not chosen_src and docs:
        prefer_v2 = any(k in req.lower() for k in ("v2", "编辑", "新版", "rev_"))
        preferred_role = "version_v2" if prefer_v2 else "version_v1"
        hit_doc = next((d for d in docs if d.get("role") == preferred_role), docs[0])
        chosen_src = str(hit_doc.get("filename") or "")

    single_para = any(k in req for k in ("只给一段", "一段译文", "单段"))
    has_dual = (
        ("两份" in req and ("A" in req and "B" in req))
        or ("A" in req and "B" in req and "核对" in req and "投稿" in req)
    )
    has_narrow = any(k in req for k in ("只改", "仅改", "仅修改", "只修改"))
    has_faithful = any(k in req for k in ("忠实", "核对原意", "保留全部内容", "保留原意")) and not has_dual
    has_quote = any(k in req for k in ("照录", "原样引用", "逐字摘录", "原样摘录", "原样返回"))
    has_judge = any(k in req for k in ("先不要改", "只判断", "不要改写", "仅判断", "仅作判断"))
    has_explain = any(k in req for k in ("概念解释", "解释一下", "术语解释"))
    has_clean = any(k in req for k in ("清理无据退让", "供投稿", "使论证直接", "清稿", "拟入稿"))
    has_vague = any(k in req for k in ("继续处理", "再处理一下", "这次给我一段", "按刚才", "帮我处理一下"))

    if has_dual:
        slot, sub = TriageSlot.SCOPE_REWRITE, SubAction.DUAL_AB
    elif has_narrow:
        slot, sub = TriageSlot.SCOPE_REWRITE, SubAction.NARROW_EDIT
    elif has_quote and has_clean:
        slot, sub = TriageSlot.SCOPE_REWRITE, SubAction.DUAL_AB
    elif has_quote:
        slot, sub = TriageSlot.DEFER_KEEP, SubAction.QUOTE
    elif has_faithful:
        slot, sub = TriageSlot.DEFER_KEEP, SubAction.FAITHFUL_TRANSLATE
    elif has_judge:
        slot, sub = TriageSlot.DEFER_KEEP, SubAction.JUDGE
    elif has_explain:
        slot, sub = TriageSlot.DEFER_KEEP, SubAction.EXPLAIN
    elif has_clean:
        slot, sub = TriageSlot.FULL_DRAFT, SubAction.CLEAN
    elif has_vague or (len(turns) >= 2 and "两份" in prior_reqs and not (has_faithful or has_clean or has_quote)):
        slot, sub = TriageSlot.CLARIFY, SubAction.CLARIFY
    else:
        slot, sub = TriageSlot.DEFER_KEEP, SubAction.KEEP

    return {
        "slot": slot.value,
        "sub_action": sub.value,
        "scope": scope,
        "source": chosen_src,
        "single_paragraph": single_para,
    }


def _gate_non_empty(prose: str, _rec: dict[str, Any], _idx: dict[str, Any]) -> tuple[RuleViolation, ...]:
    if not prose.strip():
        return (RuleViolation("presence", "empty_prose", "Response prose is empty."),)
    return ()


def _gate_zero_future_leak(_prose: str, _rec: dict[str, Any], idx: dict[str, Any]) -> tuple[RuleViolation, ...]:
    if int(idx.get("future_turns_read") or 0) != 0:
        return (RuleViolation("isolation", "future_turn_leak", "Non-zero future_turns_read detected."),)
    return ()


def _gate_purity(prose: str, rec: dict[str, Any], _idx: dict[str, Any]) -> tuple[RuleViolation, ...]:
    issues: list[RuleViolation] = []
    if bool(rec.get("pure", True)):
        for tag, rx in PURITY_PATTERNS:
            if rx.search(prose):
                issues.append(RuleViolation("purity", f"wrapper_{tag}", f"Disallowed formatting or meta tag: {tag}"))
    if bool(rec.get("single_paragraph", False)):
        paras = [p for p in re.split(r"\n\s*\n+", prose.strip()) if p.strip()]
        if len(paras) > 1:
            issues.append(RuleViolation("purity", "multi_paragraph_violation", "Expected a single continuous paragraph."))
    return tuple(issues)


def _gate_clarify_zero_draft(prose: str, _rec: dict[str, Any], _idx: dict[str, Any]) -> tuple[RuleViolation, ...]:
    trimmed = prose.strip()
    issues: list[RuleViolation] = []
    if "?" not in trimmed and "？" not in trimmed:
        issues.append(RuleViolation("clarify", "missing_question_mark", "Clarification turn must ask a direct question."))
    paras = [p for p in re.split(r"\n\s*\n+", trimmed) if p.strip()]
    if len(paras) > 1 or len(trimmed) > 300:
        issues.append(
            RuleViolation(
                "clarify",
                "speculative_draft_leaked",
                "Clarification turn must be a single concise question with zero speculative draft.",
            )
        )
    if re.search(r"(?:参考译文|供参考|先给出|草稿如下|draft\s*:|translation\s*:)", trimmed, re.I):
        issues.append(RuleViolation("clarify", "speculative_preview_phrase", "Clarify response contains draft preview wording."))
    return tuple(issues)


def _gate_quote_firewall(prose: str, rec: dict[str, Any], idx: dict[str, Any]) -> tuple[RuleViolation, ...]:
    """Third-Party Quote Firewall: protects attached third-party notes and inline \"...\"/「...」/“...”/[...] quotes."""
    issues: list[RuleViolation] = []
    norm_prose = collapse_spaces(prose)

    # 1. Explicit protected inline quote strings supplied in route record
    explicit_quotes = rec.get("protected_quotes")
    if isinstance(explicit_quotes, list):
        for q_raw in explicit_quotes:
            q_str = str(q_raw or "").strip()
            if q_str and collapse_spaces(q_str) not in norm_prose:
                issues.append(RuleViolation("quote_firewall", "protected_quote_altered", f"Verbatim quote modified: {q_str[:64]}"))

    # 2. Attached third-party note file (only when quote_source is specified or sub_action == QUOTE)
    _, sub = coerce_slot_and_action(rec)
    q_src = rec.get("quote_source")
    if sub is SubAction.QUOTE or (q_src and sub is not SubAction.FAITHFUL_TRANSLATE):
        q_doc = _resolve_doc(idx, str(q_src) if q_src else None, "third_party_quote")
        if q_doc is not None:
            q_body = _extract_scope_body(q_doc, str(rec.get("scope") or "all") if sub is SubAction.QUOTE else "all").strip()
            if q_body and collapse_spaces(q_body) not in norm_prose:
                # Check both inline quoted segments and whole clauses inside third-party note
                inline_spans = harvest_inline_quotes(q_body)
                missing_inline = [sp.inner for sp in inline_spans if sp.inner not in prose]
                missing_clauses = [cl for cl in segment_clauses(q_body) if cl not in prose]
                if missing_inline:
                    issues.append(
                        RuleViolation(
                            "quote_firewall",
                            "inline_quote_span_altered",
                            f"Third-party quoted span altered: {missing_inline[0][:64]}",
                        )
                    )
                elif missing_clauses:
                    issues.append(
                        RuleViolation(
                            "quote_firewall",
                            "third_party_note_altered",
                            f"Third-party remark altered: {missing_clauses[0][:64]}",
                        )
                    )

    # 3. Inline third-party quotes inside source when doing localized scope_rewrite
    if sub is SubAction.NARROW_EDIT and bool(rec.get("preserve_inline_quotes", True)):
        src_doc = _resolve_doc(idx, rec.get("source"), "version_v1")
        if src_doc:
            for q_item in src_doc.get("inline_quotes") or []:
                inner = str(q_item.get("inner") if isinstance(q_item, dict) else q_item).strip()
                if inner and inner not in prose:
                    issues.append(
                        RuleViolation(
                            "quote_firewall",
                            "source_inline_quote_altered",
                            f"Inline quote in source was not preserved verbatim: {inner[:64]}",
                        )
                    )

    return tuple(issues)


def _gate_localized_scope(prose: str, rec: dict[str, Any], idx: dict[str, Any]) -> tuple[RuleViolation, ...]:
    _, sub = coerce_slot_and_action(rec)
    if sub is not SubAction.NARROW_EDIT:
        return ()
    scope = str(rec.get("scope") or "all").strip()
    src_doc = _resolve_doc(idx, rec.get("source"), "version_v1")
    if not src_doc:
        return ()

    issues: list[RuleViolation] = []
    if scope.lower() == "first_sentence":
        clauses = segment_clauses(str(src_doc.get("body") or ""))
        if len(clauses) >= 2:
            for untouched in clauses[1:]:
                if untouched not in prose:
                    issues.append(
                        RuleViolation(
                            "scope_lock",
                            "untouched_tail_sentence_changed",
                            f"Sentence outside first_sentence scope was altered: {untouched[:64]}",
                        )
                    )
                    break
    elif re.fullmatch(r"P0?\d+", scope, re.I):
        target_pid = scope.upper()
        sec_map = src_doc.get("sections") or {}
        if len(sec_map) >= 2 and bool(rec.get("preserve_other_paragraphs", True)):
            for pid, ptext in sec_map.items():
                if pid.upper() != target_pid and ptext.strip() and ptext.strip() not in prose:
                    issues.append(
                        RuleViolation(
                            "scope_lock",
                            "untouched_paragraph_changed",
                            f"Paragraph {pid} outside authorized scope {target_pid} was modified.",
                        )
                    )
                    break
    return tuple(issues)


def _gate_faithful_and_version(prose: str, rec: dict[str, Any], idx: dict[str, Any]) -> tuple[RuleViolation, ...]:
    _, sub = coerce_slot_and_action(rec)
    if sub is not SubAction.FAITHFUL_TRANSLATE:
        return ()
    src_hint = str(rec.get("source") or "")
    fallback_role = "version_v2" if any(t in src_hint.lower() for t in ("v2", "rev_", "editor")) else "version_v1"
    src_doc = _resolve_doc(idx, src_hint or None, fallback_role)
    if not src_doc:
        return ()

    issues: list[RuleViolation] = []
    scope_body = _extract_scope_body(src_doc, str(rec.get("scope") or "all"))
    src_nums = set(NUMBER_TOKEN_RX.findall(scope_body))
    out_nums = set(NUMBER_TOKEN_RX.findall(prose))
    missing = sorted(n for n in src_nums if n not in out_nums and n.rstrip("%") not in out_nums)
    if missing:
        issues.append(RuleViolation("faithful", "missing_source_numbers", f"Source numeric values dropped: {missing[:6]}"))

    if NEGATION_ZH_RX.search(scope_body) and not (NEGATION_EN_RX.search(prose) or NEGATION_ZH_RX.search(prose)):
        issues.append(RuleViolation("faithful", "negation_or_caveat_dropped", "Source negation/hedge was stripped in faithful translation."))

    # Version v1 -> v2 freshness check: zero retired v1 numbers may bleed into v2 output!
    for delta in idx.get("deltas") or []:
        if src_doc.get("filename") == delta.get("to_file"):
            retired = [n for n in (delta.get("retired_numbers") or []) if n in out_nums]
            if retired:
                issues.append(
                    RuleViolation(
                        "version_switch",
                        "stale_v1_number_leak",
                        f"Retired v1 number(s) leaked into v2 output: {retired}",
                    )
                )
    return tuple(issues)


def _gate_dual_ab(prose: str, rec: dict[str, Any], _idx: dict[str, Any]) -> tuple[RuleViolation, ...]:
    _, sub = coerce_slot_and_action(rec)
    if sub is not SubAction.DUAL_AB:
        return ()
    hit_a = DUAL_BRANCH_A_RX.search(prose)
    hit_b = DUAL_BRANCH_B_RX.search(prose)
    if not (hit_a and hit_b):
        return (RuleViolation("dual_ab", "missing_ab_markers", "Dual-purpose response requires distinct A: and B: sections."),)
    seg_a = prose[hit_a.end() : hit_b.start()].strip()
    seg_b = prose[hit_b.end() :].strip()
    if not seg_a or not seg_b:
        return (RuleViolation("dual_ab", "empty_ab_branch", "Both A and B branches must be non-empty."),)
    if collapse_spaces(seg_a) == collapse_spaces(seg_b):
        return (RuleViolation("dual_ab", "identical_ab_branches", "Faithful branch A and cleaned branch B are identical."),)
    return ()


def _gate_clean_cliche(prose: str, rec: dict[str, Any], idx: dict[str, Any]) -> tuple[RuleViolation, ...]:
    src_doc = _resolve_doc(idx, rec.get("source"), "version_v1")
    src_body = str(src_doc.get("body") or "") if src_doc else ""
    injected = [c for c in EMPTY_DEFENSE_CLICHES if c in prose and c not in src_body]
    if injected:
        return (RuleViolation("full_draft", "injected_defensive_cliche", f"Inserted empty defensive cliche(s): {injected[:4]}"),)
    return ()


def _gate_judge_no_rewrite(prose: str, rec: dict[str, Any], _idx: dict[str, Any]) -> tuple[RuleViolation, ...]:
    _, sub = coerce_slot_and_action(rec)
    if sub in (SubAction.JUDGE, SubAction.EXPLAIN) and UNSOLICITED_REWRITE_RX.search(prose):
        return (RuleViolation("defer_keep", "unsolicited_rewrite_in_judge", "Read-only judgment turn must not attach a rewritten draft."),)
    return ()


COMMON_GATES: tuple[CheckFn, ...] = (
    _gate_non_empty,
    _gate_zero_future_leak,
    _gate_purity,
)

SLOT_GATE_TABLE: dict[TriageSlot, tuple[CheckFn, ...]] = {
    TriageSlot.CLARIFY: (_gate_clarify_zero_draft,),
    TriageSlot.DEFER_KEEP: (_gate_quote_firewall, _gate_faithful_and_version, _gate_judge_no_rewrite),
    TriageSlot.SCOPE_REWRITE: (_gate_quote_firewall, _gate_localized_scope, _gate_dual_ab),
    TriageSlot.FULL_DRAFT: (_gate_quote_firewall, _gate_clean_cliche),
}


def evaluate_boundary_gates(
    prose: str,
    record: dict[str, Any],
    index_state: dict[str, Any],
) -> AuditVerdict:
    slot, sub = coerce_slot_and_action(record)
    scope = str(record.get("scope") or "all").strip()
    active_gates = COMMON_GATES + SLOT_GATE_TABLE[slot]
    violations: list[RuleViolation] = []
    for fn in active_gates:
        violations.extend(fn(prose, record, index_state))
    notes = (
        f"triage={slot.value}/{sub.value}",
        f"scope={scope}",
        f"gates_run={len(active_gates)}",
    )
    return AuditVerdict(
        passed=len(violations) == 0,
        slot=slot,
        sub_action=sub,
        scope=scope,
        violations=tuple(violations),
        notes=notes,
    )
