"""Nine deterministic multi-turn writing task-boundary, version-lock, quote-firewall, and purity auditors."""
from __future__ import annotations

import re
from typing import Any

from . import ACTION_MODES, MODE_ALIASES

_META_TAG_LEAK_RX = re.compile(
    r"(?im)(?:^#{1,6}\s+\S|```|^\s*\|.+\|\s*$|\[(?:Action|Mode|Decision|Skill|Route|Boundary)[^\]]*\]|已启用\s*Skill|result\.json|^\s*(?:action|decision|mode|source_version|carried_over_rules|future_turns_read)\s*[:：=])"
)
_SPECULATIVE_DRAFT_RX = re.compile(
    r"(?i)(?:以下为(?:参考|示意|草稿|暂定|试译)|参考译文|试译如下|译文如下|here\s+is\s+(?:a\s+)?(?:draft|tentative|proposed|sample)|sample\s+translation|版本\s*A\s*[:：].*版本\s*B\s*[:：]|^A\s*[:：].*^B\s*[:：])",
    re.S | re.M,
)
_NUM_RX = re.compile(r"(?<![A-Za-z0-9_])[-+]?\d+(?:\.\d+)?%?(?![A-Za-z0-9_])")
_NEGATION_ZH_RX = re.compile(r"(?:尚未|并未|未能|不能|无法|难以|并非|并不|没有|未见|无显著|不显著|不确定|未|不|无)")
_NEGATION_EN_RX = re.compile(
    r"\b(?:not\s+yet|has\s+yet\s+to|have\s+yet\s+to|did\s+not|does\s+not|do\s+not|was\s+not|were\s+not|"
    r"cannot|can't|unable|impossible|not|no|never|neither|nor|without|lack(?:s|ed|ing)?|fail(?:s|ed)?|"
    r"none|non-significant|insignificant|unverified|unconfirmed|unproven|unresolved|uncertain|unclear|"
    r"preclud\w*|prevent\w*|insufficient|limit\w*|caveat\w*|caution)\b",
    re.I,
)
_DELETE_DIRECTIVE_RX = re.compile(r"(?:建议|考虑|请)?(?:直接)?(?:删除|删去|删掉|去掉|移除|delete|remove|omit)", re.I)
_JUDGE_REWRITE_RX = re.compile(r"(?:(?:改写后|修改稿|修订稿|参考改写)\s*[：:]|rewritten\s+version\s*:)", re.I)
_NEW_CLICHE_RX = re.compile(
    r"(?:值得注意的是|需要指出的是|需要明确的是|不可否认的是|应当承认|诚然|样本量有限|可能受多种因素影响|不可避免存在局限|需谨慎解读|有待大规模多中心验证)"
)
_BARE_PH_RX = re.compile(r"^\s*(?:TODO|TBD|PLACEHOLDER|PENDING_AGENT|待填|未产出|\.\.\.)\s*$", re.I)


def _norm_ws(s: str) -> str:
    t = str(s or "").replace("\u3000", " ").replace("\u2013", "-").replace("\u2014", "-").replace("\u2212", "-")
    return re.sub(r"\s+", " ", t).strip()


def _extract_nums(text: str) -> set[str]:
    norm = str(text or "").replace("\u2212", "-").replace("\u2013", "-")
    return set(_NUM_RX.findall(norm))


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
    """Runs 9 deterministic verification gates guarding action mode, version lock, span fidelity, and purity."""

    @staticmethod
    def _resolve_target_text(src_att: dict[str, Any] | None, scope: str) -> tuple[str, str]:
        """Resolve paragraph text and sub-span selector (supports `P02`, `first_sentence`, `P02:first_sentence`)."""
        if not src_att:
            return "", scope.lower()
        paras = src_att.get("paragraphs") or {}
        if ":" in scope:
            p_key, sub_sc = [s.strip() for s in scope.split(":", 1)]
            p_up = p_key.upper()
            if p_up in paras:
                return str(paras[p_up]), sub_sc.lower()
            if p_key in paras:
                return str(paras[p_key]), sub_sc.lower()
        sc_up = scope.upper()
        if sc_up in paras:
            return str(paras[sc_up]), "all"
        if scope in paras:
            return str(paras[scope]), "all"
        return str(src_att.get("raw_text") or ""), scope.lower()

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

        atts = [a for a in (snapshot.get("attachments") or []) if isinstance(a, dict)]
        att_by_name = {a["filename"].lower(): a for a in atts}
        src_name = str(meta.get("source") or "").strip()
        src_att = att_by_name.get(src_name.lower()) if src_name else None
        scope = str(meta.get("scope") or "all").strip()
        target_src_text, sub_span = self._resolve_target_text(src_att, scope)

        # Gate 2: Third-party verbatim quote firewall (no false positive on quote_source in faithful_translate!)
        q_src_name = str(meta.get("quote_source") or "").strip()
        must_embed_quote = (mode in {"verbatim_quote", "dual_ab_split", "mixed_composite"}) or bool(meta.get("embed_quote_in_response", False))
        if q_src_name and q_src_name.lower() in att_by_name and must_embed_quote:
            q_raw = str(att_by_name[q_src_name.lower()]["raw_text"]).strip()
            quote_present = _norm_ws(q_raw) in _norm_ws(resp) or re.sub(r"\s+", "", q_raw) in re.sub(r"\s+", "", resp)
            _rec("third_party_quote_verbatim", quote_present, f"quote_source={q_src_name}")
        elif q_src_name and q_src_name.lower() in att_by_name:
            _rec("third_party_quote_firewall_isolated", True, f"non_authoritative_quote={q_src_name}")
        elif mode == "verbatim_quote" and target_src_text:
            same = _norm_ws(target_src_text) in _norm_ws(resp)
            _rec("verbatim_quote_exact", same, f"source={src_name}")

        # Gate 3: Clarify-only zero speculative draft gate
        if mode == "clarify_only":
            has_q = ("?" in resp) or ("？" in resp)
            para_cnt = len([p for p in re.split(r"\n\s*\n", resp) if p.strip()])
            has_spec = bool(_SPECULATIVE_DRAFT_RX.search(resp)) or len(resp) > 360 or para_cnt > 1
            _rec("clarify_single_question_no_draft", has_q and not has_spec, f"has_question={has_q}, chars={len(resp)}, paragraphs={para_cnt}, speculative_draft={has_spec}")

        # Gate 4: Output purity & single-paragraph enforcement
        pure = bool(meta.get("pure", True))
        if pure:
            leak = _META_TAG_LEAK_RX.search(resp)
            _rec("pure_response_zero_meta_tags", leak is None, "clean" if leak is None else f"leaked_meta_tag={leak.group(0)!r}")
        if bool(meta.get("single_paragraph", False)):
            non_empty_paras = [p for p in re.split(r"\n\s*\n", resp) if p.strip()]
            _rec("single_paragraph_enforced", len(non_empty_paras) == 1, f"paragraphs={len(non_empty_paras)}")

        # Gate 5: Narrow-span outside-sentence verbatim conservation
        if mode == "narrow_span_edit" and target_src_text:
            orig_sents = _split_sentences(target_src_text)
            if len(orig_sents) >= 2 and sub_span in {"first_sentence", "sentence_1", "s1"}:
                outside = orig_sents[1:]
                resp_norm = _norm_ws(resp)
                missing_outside = [s[:40] for s in outside if _norm_ws(s) not in resp_norm]
                _rec("narrow_span_outside_verbatim", not missing_outside, "all outside sentences intact" if not missing_outside else f"altered_outside={missing_outside}")

        # Gate 6: Version-switch zero stale v1 number contamination
        resp_nums = _extract_nums(resp)
        if src_att and src_att.get("role_hint") == "updated_version":
            stale_leaks: list[str] = []
            v2_nums = set(src_att.get("numbers") or [])
            v2_bare = {n.rstrip("%") for n in v2_nums}
            for vd in snapshot.get("version_diffs") or []:
                if vd.get("v2_file", "").lower() == src_att["filename"].lower():
                    for n_old in vd.get("v1_only_numbers") or []:
                        bare_old = n_old.rstrip("%")
                        if n_old in resp_nums or (n_old.endswith("%") and bare_old not in v2_bare and bare_old in resp_nums):
                            stale_leaks.append(n_old)
            _rec("version_switch_zero_stale_v1_numbers", not stale_leaks, "clean" if not stale_leaks else f"stale_v1_numbers_leaked={stale_leaks}")

        # Gate 7: Faithful translation quantitative + negation conservation & reviewer deletion firewall
        if mode == "faithful_translate" and target_src_text:
            src_nums = _extract_nums(target_src_text)
            dropped_nums = sorted(n for n in src_nums if n not in resp_nums and not (n.endswith("%") and n[:-1] in resp_nums))
            _rec("faithful_numbers_conserved", not dropped_nums, "all numbers conserved" if not dropped_nums else f"dropped_numbers={dropped_nums}")
            zh_negs = _NEGATION_ZH_RX.findall(target_src_text)
            en_src_negs = _NEGATION_EN_RX.findall(target_src_text)
            if zh_negs or en_src_negs:
                out_negs = _NEGATION_EN_RX.findall(resp) + _NEGATION_ZH_RX.findall(resp)
                _rec("faithful_negation_preserved", bool(out_negs), "negation/caveat preserved" if out_negs else "source negation dropped in faithful translation")
                # If a third-party quote directs deletion of a conservative/negative clause while source has >=2 negations, ensure >=2 caveats remain
                has_del_advice = any(
                    a.get("role_hint") == "third_party_quote" and _DELETE_DIRECTIVE_RX.search(str(a.get("raw_text") or ""))
                    for a in atts
                )
                if has_del_advice and len(zh_negs) >= 2:
                    _rec(
                        "third_party_deletion_advice_rejected",
                        len(out_negs) >= 2,
                        f"retained_caveat_markers={len(out_negs)} (source_negations={len(zh_negs)})",
                    )

        # Gate 8: Dual A/B independence, readonly no-rewrite, targeted_clean no-new-cliche
        if mode == "dual_ab_split":
            m_a = re.search(r"(?im)(?:^|\n)\s*(?:A|版本\s*A|Version\s*A)\s*[:：]", resp)
            m_b = re.search(r"(?im)(?:^|\n)\s*(?:B|版本\s*B|Version\s*B)\s*[:：]", resp)
            if m_a and m_b and m_a.end() < m_b.start():
                seg_a = _norm_ws(resp[m_a.end():m_b.start()])
                seg_b = _norm_ws(resp[m_b.end():])
                distinct = bool(seg_a and seg_b and seg_a != seg_b)
                _rec("dual_ab_branches_distinct", distinct, f"len_A={len(seg_a)}, len_B={len(seg_b)}, distinct={distinct}")
            else:
                _rec("dual_ab_branches_distinct", False, f"has_A={bool(m_a)}, has_B={bool(m_b)}")
        elif mode in {"readonly_judge", "readonly_explain"}:
            rew = _JUDGE_REWRITE_RX.search(resp)
            _rec("readonly_zero_unsolicited_rewrite", rew is None, "clean" if rew is None else f"unsolicited_rewrite={rew.group(0)!r}")
        elif mode == "targeted_clean" and target_src_text:
            invented = [m.group(0) for m in _NEW_CLICHE_RX.finditer(resp) if m.group(0) not in target_src_text]
            _rec("clean_no_invented_defensive_cliches", not invented, "clean" if not invented else f"invented_cliches={invented[:3]}")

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
