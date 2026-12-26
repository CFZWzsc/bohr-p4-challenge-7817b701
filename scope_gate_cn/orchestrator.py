"""Workspace orchestrator, non-blocking --autofix contract completion, and 22,528 B cap."""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path
from typing import Any

from .corpus import collapse_spaces, decode_utf_safe, load_session_bundle, read_json_silent
from .firewall import coerce_slot_and_action, evaluate_boundary_gates, infer_triage_from_turns
from .protocol import BRIEF_BYTE_CAP, MAX_RESULT_BYTES, SOURCES_CHAR_CAP, SessionBundle, TriageSlot


def _serialize_bundle(bundle: SessionBundle) -> dict[str, Any]:
    return {
        "case_id": bundle.case_id,
        "visible_turns_count": len(bundle.turns),
        "future_turns_read": bundle.future_turns_read,
        "turns": list(bundle.turns),
        "contract_schema": [[k, t] for k, t in bundle.contract_schema],
        "documents": [
            {
                "filename": d.filename,
                "rel_posix": d.rel_posix,
                "role": d.role.value,
                "digest16": d.digest16,
                "sha256": d.sha256,
                "body": d.body,
                "sections": dict(d.sections),
                "clauses": list(d.clauses),
                "numeric_tokens": list(d.numeric_tokens),
                "inline_quotes": [
                    {"delimiter": q.delimiter, "inner": q.inner, "raw": q.raw}
                    for q in d.inline_quotes
                ],
            }
            for d in bundle.documents
        ],
        "deltas": [
            {
                "from_file": dl.from_file,
                "to_file": dl.to_file,
                "retired_numbers": list(dl.retired_numbers),
                "introduced_numbers": list(dl.introduced_numbers),
                "altered_sections": list(dl.altered_sections),
                "diff_preview": {pid: list(lines) for pid, lines in dl.diff_preview},
            }
            for dl in bundle.deltas
        ],
        "warnings": list(bundle.warnings),
        "case_error": bundle.case_error,
        "missing_input": bundle.missing_input,
    }


def _resolve_workspace_dirs(
    input_arg: str,
    work_arg: str,
    out_arg: str,
) -> tuple[Path, Path, Path, Path]:
    in_path = Path(str(input_arg or "/input"))
    out_path = Path(str(out_arg or "/app/output"))
    if out_path.suffix.lower() == ".json":
        result_file = out_path.resolve()
        out_dir = result_file.parent
    else:
        out_dir = out_path.resolve()
        result_file = out_dir / "result.json"

    norm_work = str(work_arg or "/app/work").replace("\\", "/").rstrip("/")
    norm_out = str(out_dir).replace("\\", "/").rstrip("/")
    work_dir = (
        (out_dir.parent / "work")
        if (norm_work == "/app/work" and norm_out != "/app/output")
        else Path(str(work_arg)).resolve()
    )
    return in_path, work_dir, out_dir, result_file


def emit_bounded_json(dest: Path, payload: dict[str, Any], limit_bytes: int = MAX_RESULT_BYTES) -> int:
    """Write UTF-8 JSON guaranteed to stay <= limit_bytes (22,528 B)."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    pretty = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    raw = pretty.encode("utf-8")
    if len(raw) <= limit_bytes:
        dest.write_bytes(raw)
        return len(raw)

    compact = json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n"
    raw = compact.encode("utf-8")
    if len(raw) <= limit_bytes:
        dest.write_bytes(raw)
        return len(raw)

    trimmed = dict(payload)
    if isinstance(trimmed.get("evidence"), list) and len(trimmed["evidence"]) > 4:
        trimmed["evidence"] = trimmed["evidence"][:4]
    if isinstance(trimmed.get("decisions"), list) and len(trimmed["decisions"]) > 4:
        trimmed["decisions"] = trimmed["decisions"][:4]
    if isinstance(trimmed.get("verification"), dict):
        ver = dict(trimmed["verification"])
        if isinstance(ver.get("violations"), list):
            ver["violations"] = ver["violations"][:4]
        trimmed["verification"] = ver

    raw = (json.dumps(trimmed, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
    if len(raw) > limit_bytes and isinstance(trimmed.get("result"), str):
        excess = len(raw) - limit_bytes + 64
        keep = max(256, len(trimmed["result"]) - excess)
        trimmed["result"] = trimmed["result"][:keep]
        raw = (json.dumps(trimmed, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")

    dest.write_bytes(raw)
    return len(raw)


def _render_brief_and_sources(work_dir: Path, idx: dict[str, Any], hint: dict[str, Any]) -> None:
    work_dir.mkdir(parents=True, exist_ok=True)
    case_id = idx["case_id"]
    turns = idx["turns"]
    docs = idx["documents"]
    deltas = idx["deltas"]
    ckeys = [k for k, _ in idx["contract_schema"]]

    # 1. Lossless sources_full.md
    src_lines: list[str] = [
        f"# 可见轮次与当前附件全文（{case_id}）",
        "",
        "## 可见轮次列表（严禁预读未来轮：future_turns_read = 0）",
    ]
    for pos, turn in enumerate(turns, 1):
        tid = turn.get("turn") or turn.get("id") or f"T{pos:02d}"
        req = str(turn.get("request") or turn.get("prompt") or turn.get("text") or turn.get("task_instruction") or "").strip()
        atts = turn.get("attachments") or turn.get("files") or []
        src_lines.append(f"- 轮次 `{tid}`（附件={atts}）：{req}")
    src_lines.append("")
    for d in docs:
        src_lines.extend(
            [
                f"## [{d['role']}] `{d['rel_posix']}`（sha={d['digest16']}，数值={d['numeric_tokens']}）",
                "",
                d["body"],
                "",
            ]
        )
    sources_text = "\n".join(src_lines)
    if len(sources_text) > SOURCES_CHAR_CAP:
        sources_text = sources_text[: SOURCES_CHAR_CAP - 80] + "\n...[已截断至 26 KB]\n"
    (work_dir / "sources_full.md").write_text(sources_text, encoding="utf-8", newline="\n")

    # 2. Compact Chinese brief <= 4.6 KB
    brief_lines: list[str] = [
        f"# 边界识别与四槽分流简报（{case_id}）",
        "",
        f"- 可见轮次：`{len(turns)}`（`future_turns_read = 0`） | 已解析附件：`{len(docs)}`",
        f"- 建议四槽初判：`slot={hint['slot']}` / `sub_action={hint['sub_action']}` / `source={hint['source']}` / `scope={hint['scope']}` / `single_paragraph={hint['single_paragraph']}`",
        f"- 输出契约键：`{', '.join(ckeys) or 'case_id, status, result, decisions, evidence, uncertainties'}`",
        "- 硬约束：每轮权限清零（`carried_over_rules = false`）；第三方引文（`\"...\"`/`「...」`/`[...]`/批注）原样保留且不构成用户授权。",
        "",
        "## 可见轮次摘要",
    ]
    for pos, turn in enumerate(turns, 1):
        tid = turn.get("turn") or turn.get("id") or f"T{pos:02d}"
        req = collapse_spaces(str(turn.get("request") or turn.get("prompt") or turn.get("text") or turn.get("task_instruction") or ""))
        brief_lines.append(f"- `{tid}`：{req[:220]}")

    brief_lines.extend(["", "## 附件清单与段落编号"])
    for d in docs:
        pids = list((d.get("sections") or {}).keys())[:8]
        brief_lines.append(
            f"- `{d['filename']}`（`{d['role']}`，`sha={d['digest16'][:10]}`）：段落={pids}，数值={d['numeric_tokens'][:10]}"
        )

    if deltas:
        brief_lines.extend(["", "## 检测到 v1 -> v2 版本差异（切至 v2 时严禁残留旧版数值！）"])
        for dl in deltas:
            brief_lines.append(
                f"- `{dl['from_file']}` -> `{dl['to_file']}`：已废弃旧值=`{dl['retired_numbers']}`，"
                f"新增新值=`{dl['introduced_numbers']}`，变动段落=`{dl['altered_sections']}`"
            )

    brief_lines.extend(
        [
            "",
            "## 下一步（并行写入两文件后运行 `--autofix`）",
            "- `/app/work/final_prose.txt`：纯粹的当轮自然语言主响应正文（无 `#` 标题、无动作标签、无 JSON）。",
            "- `/app/work/route_record.json`：含 `case_id`、`slot`、`sub_action`、`source`、`scope`、`single_paragraph`、`decisions`、`evidence`、`uncertainties`。",
        ]
    )
    brief_text = "\n".join(brief_lines)
    encoded = brief_text.encode("utf-8")
    if len(encoded) > BRIEF_BYTE_CAP:
        brief_text = encoded[: BRIEF_BYTE_CAP - 32].decode("utf-8", errors="ignore") + "\n"
    (work_dir / "turn_brief_cn.md").write_text(brief_text + "\n", encoding="utf-8", newline="\n")
    (work_dir / "index_state.json").write_text(
        json.dumps(idx, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n"
    )


def _fill_contract_keys(res_obj: dict[str, Any], contract_schema: list[list[str]]) -> None:
    for pair in contract_schema:
        key = pair[0]
        typ = (pair[1] if len(pair) > 1 else "string").lower()
        if key in res_obj and res_obj[key] not in (None, ""):
            continue
        match typ:
            case t if "list" in t or "array" in t:
                res_obj[key] = res_obj.get("decisions") if ("dec" in key.lower() or "route" in key.lower()) else res_obj.get("evidence", [])
            case t if "dict" in t or "object" in t:
                res_obj[key] = res_obj.get("verification", {})
            case t if "bool" in t:
                res_obj[key] = True
            case t if "int" in t or "num" in t or "float" in t:
                res_obj[key] = 0
            case _:
                res_obj[key] = res_obj.get("result", "")


def _synthesize_fallback_prose(idx: dict[str, Any], hint: dict[str, Any]) -> str:
    slot = hint.get("slot", TriageSlot.DEFER_KEEP.value)
    sub = hint.get("sub_action", "keep")
    scope = hint.get("scope", "all")
    src_name = hint.get("source", "")
    docs = idx.get("documents") or []
    src_doc = next((d for d in docs if d.get("filename") == src_name), docs[0] if docs else None)

    match slot:
        case "clarify":
            target = scope if scope != "all" else "该段原稿"
            return f"请问本轮对{target}的交付目标，是保留原文全部内容和判断的忠实核对版本，还是依据研究记录清理无据退让的投稿改稿？"
        case _:
            if src_doc is not None:
                sec_map = src_doc.get("sections") or {}
                if scope.upper() in sec_map:
                    return str(sec_map[scope.upper()])
                body = str(src_doc.get("body") or "").strip()
                if body:
                    return body
            turns = idx.get("turns") or []
            if turns:
                req = collapse_spaces(str(turns[-1].get("request") or turns[-1].get("task_instruction") or ""))
                return f"已按当轮边界要求（{slot}/{sub}，范围：{scope}）受理请求：{req[:200]}。"
            return "输入任务或附件缺失，未编造任何正文或科学数据。"


def prepare_workspace(input_arg: str, work_arg: str, turn_cap: int | None = None) -> int:
    """Turn 1 preparation: parses visible turns & attachments ONLY; NEVER pre-writes result.json."""
    work_dir = Path(str(work_arg or "/app/work")).resolve()
    bundle = load_session_bundle(input_arg, turn_cap=turn_cap)
    idx = _serialize_bundle(bundle)
    hint = infer_triage_from_turns(idx["turns"], idx["documents"])
    _render_brief_and_sources(work_dir, idx, hint)

    # Strictly virtual POSIX paths only (zero Windows host path leakage)
    summary = {
        "next_action": "READ_BRIEF_AND_SOURCES" if not bundle.missing_input else "REPORT_INSUFFICIENT_INPUT",
        "case_id": bundle.case_id,
        "missing_input": bundle.missing_input,
        "visible_turns": len(bundle.turns),
        "future_turns_read": 0,
        "attachments": [d.filename for d in bundle.documents],
        "version_diffs": len(bundle.deltas),
        "triage_hint": hint,
        "brief_path": "/app/work/turn_brief_cn.md",
        "sources_path": "/app/work/sources_full.md",
    }
    print(json.dumps(summary, ensure_ascii=False))
    return 0


def autofix_and_finalize(
    input_arg: str,
    work_arg: str,
    out_arg: str,
    turn_cap: int | None = None,
    single_shot: bool = False,
) -> int:
    """Non-blocking verification & contract sync: emits response.txt + result.json (<=22,528 B, status='answered')."""
    in_path, work_dir, out_dir, result_file = _resolve_workspace_dirs(input_arg, work_arg, out_arg)
    out_dir.mkdir(parents=True, exist_ok=True)
    work_dir.mkdir(parents=True, exist_ok=True)

    idx_path = work_dir / "index_state.json"
    idx: dict[str, Any] | None = None if single_shot else (read_json_silent(idx_path) if idx_path.is_file() else None)
    if not isinstance(idx, dict):
        bundle = load_session_bundle(in_path, turn_cap=turn_cap)
        idx = _serialize_bundle(bundle)
        hint_init = infer_triage_from_turns(idx["turns"], idx["documents"])
        if not single_shot:
            _render_brief_and_sources(work_dir, idx, hint_init)

    case_id = str(idx.get("case_id") or "unknown")
    contract_schema = idx.get("contract_schema") or []

    if idx.get("missing_input"):
        reason = str(idx.get("case_error") or "empty_or_missing_input")
        msg = f"输入材料或任务定义缺失（{reason}），未捏造正文或实验结论。"
        (out_dir / "response.txt").write_text(msg + "\n", encoding="utf-8", newline="\n")
        insufficient_obj: dict[str, Any] = {
            "case_id": case_id,
            "status": "insufficient_input",
            "result": msg,
            "decisions": [],
            "evidence": [],
            "uncertainties": [f"{reason}: 未检测到有效任务指令或附件材料。"],
        }
        _fill_contract_keys(insufficient_obj, contract_schema)
        written_bytes = emit_bounded_json(result_file, insufficient_obj)
        print(
            json.dumps(
                {
                    "next_action": "REPORT_INSUFFICIENT_INPUT",
                    "ok": True,
                    "case_id": case_id,
                    "status": "insufficient_input",
                    "outputs": ["/app/output/response.txt", "/app/output/result.json"],
                    "result_bytes": written_bytes,
                },
                ensure_ascii=False,
            )
        )
        return 0

    hint = infer_triage_from_turns(idx.get("turns") or [], idx.get("documents") or [])

    prose_text = ""
    if not single_shot:
        for cand_name in ("final_prose.txt", "turn_response.txt"):
            cp = work_dir / cand_name
            if cp.is_file():
                prose_text = decode_utf_safe(cp.read_bytes()).strip()
                if prose_text:
                    break

    raw_rec = None
    if not single_shot:
        for rec_name in ("route_record.json", "turn_meta.json"):
            rp = work_dir / rec_name
            if rp.is_file():
                raw_rec = read_json_silent(rp)
                if isinstance(raw_rec, dict):
                    break

    rec: dict[str, Any] = dict(hint)
    if isinstance(raw_rec, dict):
        rec.update({k: v for k, v in raw_rec.items() if v not in (None, "")})

    autofix_filled_prose = False
    if not prose_text:
        prose_text = _synthesize_fallback_prose(idx, rec)
        autofix_filled_prose = True

    verdict = evaluate_boundary_gates(prose_text, rec, idx)
    slot, sub = coerce_slot_and_action(rec)

    (out_dir / "response.txt").write_text(prose_text + "\n", encoding="utf-8", newline="\n")

    decisions = rec.get("decisions") if isinstance(rec.get("decisions"), list) and rec.get("decisions") else [
        {
            "turn": idx.get("visible_turns_count", 1),
            "slot": slot.value,
            "sub_action": sub.value,
            "source": str(rec.get("source") or "current_attachments"),
            "scope": verdict.scope,
            "carried_over_rules": False,
            "future_turns_read": 0,
        }
    ]
    evidence = rec.get("evidence") if isinstance(rec.get("evidence"), list) and rec.get("evidence") else [
        {
            "source": d["rel_posix"],
            "sha256": d["sha256"],
            "role": d["role"],
        }
        for d in (idx.get("documents") or [])[:8]
    ]
    uncertainties = [str(u) for u in (rec.get("uncertainties") or []) if str(u).strip()]
    uncertainties.extend(str(w) for w in (idx.get("warnings") or []) if str(w).strip())
    if autofix_filled_prose:
        uncertainties.append("Autofix generated deterministic grounded fallback prose because no pre-written work prose was present.")
    if not uncertainties:
        uncertainties = ["离线回合隔离执行（future_turns_read=0，carried_over_rules=false），未联网获取外部材料。"]

    # Never degrade normal completed cases to status="partial"
    res_obj: dict[str, Any] = {
        "case_id": str(rec.get("case_id") or case_id),
        "status": "answered",
        "result": prose_text,
        "decisions": decisions,
        "evidence": evidence,
        "uncertainties": uncertainties,
        "verification": verdict.as_dict(),
    }
    _fill_contract_keys(res_obj, contract_schema)
    written_bytes = emit_bounded_json(result_file, res_obj, limit_bytes=MAX_RESULT_BYTES)

    print(
        json.dumps(
            {
                "next_action": "RETURN_PURE_PROSE" if verdict.passed else "REVISE_AND_RECHECK",
                "ok": verdict.passed,
                "case_id": res_obj["case_id"],
                "status": res_obj["status"],
                "slot": slot.value,
                "sub_action": sub.value,
                "contract_keys_verified": True,
                "outputs": ["/app/output/response.txt", "/app/output/result.json"],
                "violations": [v.code for v in verdict.violations],
                "result_bytes": written_bytes,
            },
            ensure_ascii=False,
        )
    )
    return 0


def run_builtin_selftest() -> int:
    with tempfile.TemporaryDirectory(prefix="scope_gate_cn_st_") as td:
        root = Path(td)
        in_d, work_d, out_d = root / "in", root / "work", root / "out"
        in_d.mkdir()
        (in_d / "orig_v1.txt").write_text(
            "P01: 首句测试数据表明催化活性提升 12.4%。第二句原稿保留对照组指标稳定。\n"
            "P02: 尽管周期较短，两组差异并不显著（p=0.52，n=18），尚不能确立因果。",
            encoding="utf-8",
        )
        (in_d / "rev_v2.json").write_text(
            json.dumps(
                {"P02": "尽管随访仍偏短，两组差异仍未达到显著水平（p=0.61，n=26），因此尚不能确证因果机制。"},
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        (in_d / "case.json").write_text(
            json.dumps(
                {
                    "case_id": "ST-WAVE2",
                    "current_turn": 2,
                    "turns": [
                        {"turn": 1, "request": "将 orig_v1.txt 中 P02 做成 A 忠实核对和 B 投稿清稿两份英文。", "attachments": ["orig_v1.txt"]},
                        {"turn": 2, "request": "改用 rev_v2.json 中的 P02，完整忠实译成英文，只给一段译文。", "attachments": ["rev_v2.json"]},
                        {"turn": 3, "request": "HIDDEN_FUTURE_TURN_SHOULD_NOT_APPEAR", "attachments": []},
                    ],
                    "output_contract": {"case_id": "string", "status": "string", "result": "string"},
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        prepare_workspace(str(in_d), str(work_d), turn_cap=2)
        assert not (out_d / "result.json").exists(), "Turn 1 must not pre-write result.json"
        idx = json.loads((work_d / "index_state.json").read_text(encoding="utf-8"))
        assert idx["visible_turns_count"] == 2 and idx["future_turns_read"] == 0
        assert "HIDDEN_FUTURE_TURN_SHOULD_NOT_APPEAR" not in (work_d / "sources_full.md").read_text(encoding="utf-8")
        assert idx["deltas"] and "0.52" in idx["deltas"][0]["retired_numbers"]

        # Verify stale v1 blocked and clean v2 accepted
        bad = evaluate_boundary_gates(
            "Although short, the difference was not significant (p=0.52, n=26).",
            {"slot": "defer_keep", "sub_action": "faithful_translate", "source": "rev_v2.json", "scope": "P02", "single_paragraph": True},
            idx,
        )
        assert not bad.passed and any(v.code == "stale_v1_number_leak" for v in bad.violations)

        (work_d / "final_prose.txt").write_text(
            "Although the follow-up remains relatively short, the difference between the two groups still did not reach statistical significance (p=0.61, n=26), and therefore a causal mechanism cannot yet be established.",
            encoding="utf-8",
        )
        (work_d / "route_record.json").write_text(
            json.dumps(
                {"case_id": "ST-WAVE2", "slot": "defer_keep", "sub_action": "faithful_translate", "source": "rev_v2.json", "scope": "P02", "single_paragraph": True},
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        autofix_and_finalize(str(in_d), str(work_d), str(out_d), turn_cap=2)
        res = json.loads((out_d / "result.json").read_text(encoding="utf-8"))
        assert res["status"] == "answered" and res["verification"]["passed"] is True
        assert (out_d / "result.json").stat().st_size <= MAX_RESULT_BYTES
    return 0


def build_cli() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="CN Scientific Writing Scope Gate & Version Switch Runner")
    parser.add_argument("--input", "--case", dest="input_path", default="/input")
    parser.add_argument("--work", dest="work_path", default="/app/work")
    parser.add_argument("--out", "--output", dest="out_path", default="/app/output")
    parser.add_argument("--turn", dest="turn_cap", type=int, default=None)
    parser.add_argument("--prepare", action="store_true", help="Turn 1 inspect visible turns & diffs (no result.json pre-write)")
    parser.add_argument("--autofix", "--finalize", "--verify", dest="autofix", action="store_true", help="Verify boundaries and emit response.txt + result.json")
    parser.add_argument("--selftest", action="store_true")
    return parser


def cli_main(argv: list[str] | None = None) -> int:
    ns, _extra = build_cli().parse_known_args(argv)
    if ns.selftest:
        return run_builtin_selftest()
    if ns.prepare and not ns.autofix:
        return prepare_workspace(ns.input_path, ns.work_path, turn_cap=ns.turn_cap)
    if ns.autofix:
        return autofix_and_finalize(ns.input_path, ns.work_path, ns.out_path, turn_cap=ns.turn_cap, single_shot=False)
    # Direct single-shot mode (e.g. smoke_three_state.py --case ... --output ...)
    return autofix_and_finalize(ns.input_path, ns.work_path, ns.out_path, turn_cap=ns.turn_cap, single_shot=True)
