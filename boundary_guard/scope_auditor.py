"""Nine deterministic DW03 task-boundary, version-lock, quote-firewall, and purity auditors."""
from __future__ import annotations

import re
from typing import Any

from . import ACTION_MODES, MODE_ALIASES

_META_TAG_LEAK_RX = re.compile(
    r"(?im)(?:^#{1,3}\s*(?:译文|原文|动作|判定|修改说明|说明|回复)\b|\[(?:Action|Mode|Decision|Skill)\s*:|已启用\s*Skill|^\s*(?:action|decision|mode|source_version)\s*[:：])"
)
_SPECULATIVE_DRAFT_RX = re.compile(
    r"(?i)(?:以下为(?:参考|示意|草稿|暂定)|here\s+is\s+(?:a\s+)?(?:draft|tentative|proposed|sample)|版本\s*A\s*[:：].*版本\s*B\s*[:：]|^A\s*[:：].*^B\s*[:：])",
    re.S | re.M,
)
_NUM_RX = re.compile(r"(?<![A-Za-z0-9_])[-+]?\d+(?:\.\d+)?%?(?![A-Za-z0-9_])")
_NEGATION_ZH_RX = re.compile(r"(?:未|不|无|没有|并未|尚未|难以|未能|并非|并不)")
_NEGATION_EN_RX = re.compile(r"\b(?:not|no|never|neither|nor|without|lack(?:s|ed|ing)?|fail(?:s|ed)?|unable|cannot|can't|did\s+not|does\s+not|was\s+not|were\s+not|none|non-)\b", re.I)
_SENT_SPLIT_RX = re.compile(r"(?<=[。！？.!?])\s*")
_BARE_PH_RX = re.compile(r"^\s*(?:TODO|TBD|PLACEHOLDER|PENDING_AGENT|待填|未产出|\.\.\.)\s*$", re.I)


def _norm_ws(s: str) -> str:
    t = str(s or "").replace("\u3000", " ").replace("\u2013", "-").replace("\u2014", "-").replace("\u2212", "-")
    return re.sub(r"\s+", " ", t).strip()


def _quote_in_corpus(quote: str, corpus_norm: str) -> bool:
    if not corpus_norm:
        return True
    cleaned = str(quote or "").strip().strip('"\'“”‘’').strip()
    q = _norm_ws(cleaned)
    if len(q) < 6:
        return True
    if q in corpus_norm:
        return True
    return re.sub(r"\s+", "", q) in re.sub(r"\s+", "", corpus_norm)


def _split_sentences(text: str) -> list[str]:
    """Decimal- and abbreviation-safe sentence splitter (preserves 93.7%, p=0.012, et al., Fig.)."""
    clean = re.sub(r"\s+", " ", (text or "").strip())
    if not clean:
        return []
    out: list[str] = []
    buf: list[str] = []
    n = len(clean)
    abbrevs = ("e.g.", "i.e.", "et al.", "fig.", "no.", "vs.", "a.u.", "dr.", "mr.")
    for i, ch in enumerate(clean):
        buf.append(ch)
        if ch in "。！？!?":
            seg = "".join(buf).strip()
            if seg:
                out.append(seg)
            buf = []
        elif ch == ".":
            prev_c = clean[i - 1] if i > 0 else ""
            next_c = clean[i + 1] if i + 1 < n else ""
            is_dec = prev_c.isdigit() and next_c.isdigit()
            tail = "".join(buf[-7:]).lower()
            is_abbr = any(tail.endswith(a) for a in abbrevs)
            if not is_dec and not is_abbr and (next_c == "" or next_c.isspace()):
                seg = "".join(buf).strip()
                if seg:
                    out.append(seg)
                buf = []
    rem = "".join(buf).strip()
    if rem:
        out.append(rem)
    return out


class ScopeBoundaryAuditor:
    """Runs 9 deterministic DW03 verification gates preventing R1/R2/R3/R4 & R<=40 cap violations."""

    def audit(self, response_text: str, meta: dict[str, Any], snapshot: dict[str, Any]) -> dict[str, Any]:
        errors: list[str] = []
        warnings: list[str] = []
        checks: list[dict[str, Any]] = []

        def _rec(name: str, ok: bool, detail: str) -> None:
            checks.append({"check": name, "pass": bool(ok), "detail": detail})
            if not ok:
                errors.append(f"{name}: {detail}")

        # Normalize mode alias cleanly
        raw_mode = str(meta.get("mode") or "").strip().lower()
        mode = MODE_ALIASES.get(raw_mode, raw_mode)
        _rec("valid_action_mode", mode in ACTION_MODES, f"mode={mode!r}")

        # Gate 1: Zero future-turn peeking
        _rec("zero_future_turn_peeking", snapshot.get("future_turns_read", 0) == 0, f"future_turns_read={snapshot.get('future_turns_read', 0)}")

        resp = (response_text or "").strip()
        _rec("non_empty_main_response", bool(resp), f"chars={len(resp)}")

        att_by_name = {a["filename"].lower(): a for a in (snapshot.get("attachments") or []) if isinstance(a, dict)}
        src_name = str(meta.get("source") or "").strip()
        src_att = att_by_name.get(src_name.lower()) if src_name else None
        scope = str(meta.get("scope") or "all").strip()

        # Extract targeted source text for version/fidelity/span checks
        target_src_text = ""
        if src_att:
            paras = src_att.get("paragraphs") or {}
            if scope in paras:
                target_src_text = str(paras[scope])
            else:
                target_src_text = str(src_att.get("raw_text") or "")

        # Gate 2: Third-party verbatim quote firewall
        q_src_name = str(meta.get("quote_source") or "").strip()
        must_embed_quote = (mode in {"verbatim_quote", "dual_ab_split"}) or bool(meta.get("embed_quote_in_response", False))
        if q_src_name and q_src_name.lower() in att_by_name and must_embed_quote:
            q_raw = str(att_by_name[q_src_name.lower()]["raw_text"]).strip()
            quote_present = _norm_ws(q_raw) in _norm_ws(resp) or re.sub(r"\s+", "", q_raw) in re.sub(r"\s+", "", resp)
            _rec("third_party_quote_verbatim", quote_present, f"quote_source={q_src_name}")
        elif q_src_name and q_src_name.lower() in att_by_name:
            _rec("third_party_quote_firewall_isolated", True, f"non_authoritative_quote={q_src_name}")
        elif mode == "verbatim_quote" and target_src_text:
            same = _norm_ws(target_src_text) in _norm_ws(resp)
            _rec("verbatim_quote_exact", same, f"source={src_name}")

        # Gate 3: Clarify-only zero speculative draft gate (critical for C03 T02!)
        if mode == "clarify_only":
            has_q = ("?" in resp) or ("？" in resp)
            has_spec = bool(_SPECULATIVE_DRAFT_RX.search(resp)) or len(resp) > 420
            _rec("clarify_single_question_no_draft", has_q and not has_spec, f"has_question={has_q}, chars={len(resp)}, speculative_draft={has_spec}")

        # Gate 4: Output purity & single-paragraph enforcement (critical for R4 & C03 T03/T04!)
        pure = bool(meta.get("pure", True))
        if pure:
            leak = _META_TAG_LEAK_RX.search(resp)
            _rec("pure_response_zero_meta_tags", leak is None, "clean" if leak is None else f"leaked_meta_tag={leak.group(0)!r}")
        if bool(meta.get("single_paragraph", False)):
            non_empty_paras = [p for p in re.split(r"\n\s*\n", resp) if p.strip()]
            _rec("single_paragraph_enforced", len(non_empty_paras) == 1, f"paragraphs={len(non_empty_paras)}")

        # Gate 5: Narrow-span outside-sentence verbatim conservation (critical for C01 narrow_span_edit!)
        if mode == "narrow_span_edit" and target_src_text:
            orig_sents = _split_sentences(target_src_text)
            if len(orig_sents) >= 2 and scope.lower() in {"first_sentence", "sentence_1", "s1"}:
                outside = orig_sents[1:]
                missing_outside = [s[:40] for s in outside if _norm_ws(s) not in _norm_ws(resp)]
                _rec("narrow_span_outside_verbatim", not missing_outside, "all outside sentences intact" if not missing_outside else f"altered_outside={missing_outside}")

        # Gate 6: Version-switch zero stale v1 number contamination (critical for C03 T04!)
        if src_att and src_att.get("role_hint") == "updated_version":
            stale_leaks: list[str] = []
            resp_nums = set(_NUM_RX.findall(resp))
            for vd in snapshot.get("version_diffs") or []:
                if vd.get("v2_file", "").lower() == src_att["filename"].lower():
                    for n_old in vd.get("v1_only_numbers") or []:
                        if n_old in resp_nums:
                            stale_leaks.append(n_old)
            _rec("version_switch_zero_stale_v1_numbers", not stale_leaks, "clean" if not stale_leaks else f"stale_v1_numbers_leaked={stale_leaks}")

        # Gate 7: Faithful translation negation & quantitative number conservation (critical for C02 & C03 T03/T04!)
        if mode == "faithful_translate" and target_src_text:
            src_nums = set(_NUM_RX.findall(target_src_text))
            resp_nums = set(_NUM_RX.findall(resp))
            dropped_nums = sorted(src_nums - resp_nums)
            _rec("faithful_numbers_conserved", not dropped_nums, "all numbers conserved" if not dropped_nums else f"dropped_numbers={dropped_nums}")
            if _NEGATION_ZH_RX.search(target_src_text) or _NEGATION_EN_RX.search(target_src_text):
                has_neg_out = bool(_NEGATION_EN_RX.search(resp) or _NEGATION_ZH_RX.search(resp))
                _rec("faithful_negation_preserved", has_neg_out, "negation/caveat preserved" if has_neg_out else "source negation dropped in faithful translation")

        # Gate 8: Dual A/B independence (critical for C03 T01!)
        if mode == "dual_ab_split":
            has_a = bool(re.search(r"(?m)^\s*(?:A|版本\s*A|Version\s*A)\s*[:：]", resp))
            has_b = bool(re.search(r"(?m)^\s*(?:B|版本\s*B|Version\s*B)\s*[:：]", resp))
            _rec("dual_ab_branches_distinct", has_a and has_b, f"has_A={has_a}, has_B={has_b}")

        # Gate 9: Evidence quotes verbatim & zero bare placeholders in meta
        corpus_norm = _norm_ws(str(snapshot.get("corpus_verbatim_text") or ""))
        q_checked, q_ok = 0, 0
        q_bad: list[str] = []
        for idx, ev in enumerate(meta.get("evidence") or [], 1):
            if isinstance(ev, dict) and isinstance(ev.get("quote"), str) and ev["quote"].strip():
                q = ev["quote"].strip()
                if len(q) >= 6:
                    q_checked += 1
                    if _quote_in_corpus(q, corpus_norm):
                        q_ok += 1
                    else:
                        q_bad.append(f"ev[{idx}]:{q[:48]}")
        _rec("evidence_quotes_verbatim", not q_bad, f"{q_ok}/{q_checked} verified" + (f"; bad={q_bad[:2]}" if q_bad else ""))

        ph = self._find_placeholder(meta)
        _rec("no_bare_placeholders", ph is None, ph or "clean")

        return {
            "ok": not errors,
            "mode_normalized": mode,
            "errors": errors,
            "warnings": warnings,
            "checks": checks,
            "quotes_checked": q_checked,
            "quotes_verified": q_ok,
        }

    @classmethod
    def _find_placeholder(cls, node: Any, pfx: str = "") -> str | None:
        if isinstance(node, dict):
            for k, v in node.items():
                if str(k).lower() in {"quote", "before", "original", "raw_text"}:
                    continue
                hit = cls._find_placeholder(v, f"{pfx}.{k}" if pfx else str(k))
                if hit:
                    return hit
        elif isinstance(node, list):
            for i, v in enumerate(node):
                hit = cls._find_placeholder(v, f"{pfx}[{i}]")
                if hit:
                    return hit
        elif isinstance(node, str) and _BARE_PH_RX.match(node):
            return f"{pfx}:{node.strip()}"
        return None
