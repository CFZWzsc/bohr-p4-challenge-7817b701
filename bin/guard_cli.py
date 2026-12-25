#!/usr/bin/env python3
"""Boundary Guard CLI (prepare, verify --autofix, --selftest, and 3-state --input/--output)."""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path
from typing import Any

_PKG_ROOT = Path(__file__).resolve().parent.parent
if str(_PKG_ROOT) not in sys.path:
    sys.path.insert(0, str(_PKG_ROOT))

from boundary_guard.contract_sync import ContractSynchronizer  # noqa: E402
from boundary_guard.turn_snapshot import VisibleTurnSnapshot  # noqa: E402


def cmd_prepare(input_path: Path, work_dir: Path, out_dir: Path) -> int:
    snap = VisibleTurnSnapshot(input_path, _PKG_ROOT).capture(work_dir)
    st = ContractSynchronizer().emit_prepare_starter(snap, out_dir)
    brief_p = work_dir / "brief_visible.md"
    print(json.dumps({
        "cmd": "prepare",
        "case_id": snap["case_id"],
        "active_turn_id": snap["active_turn_id"],
        "status": st["status"],
        "future_turns_read": snap["future_turns_read"],
        "future_turns_skipped": snap["future_turns_skipped"],
        "attachments": [a["filename"] for a in snap["attachments"]],
        "version_diffs": snap["version_diffs"],
        "contract_keys": snap["contract_keys"],
        "brief_path": str(brief_p),
        "brief_bytes": brief_p.stat().st_size if brief_p.is_file() else 0,
    }, ensure_ascii=False, indent=2))
    return 0


def cmd_verify(response_path: Path, meta_path: Path, work_dir: Path, out_dir: Path, autofix: bool) -> int:
    snap_p = work_dir / "visible_snapshot.json"
    snap = json.loads(snap_p.read_text(encoding="utf-8")) if snap_p.is_file() else {"case_id": "unknown", "attachments": [], "visible_turns": [], "future_turns_read": 0}
    if not response_path.is_file() or not meta_path.is_file():
        print(json.dumps({"ok": False, "errors": [f"missing response or meta file ({response_path}, {meta_path})"]}, ensure_ascii=False))
        return 1
    resp_txt = response_path.read_text(encoding="utf-8")
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        print(json.dumps({"ok": False, "errors": [f"invalid meta JSON: {exc}"]}, ensure_ascii=False))
        return 1
    rep = ContractSynchronizer().finalize_turn(resp_txt, meta, snap, out_dir, autofix=autofix)
    print(json.dumps({
        "cmd": "verify",
        "ok": rep["ok"],
        "status": rep["status"],
        "mode": rep["mode"],
        "contract_keys_verified": rep["contract_keys_verified"],
        "outputs_synced": rep.get("outputs_synced", ["response.txt", "result.json"]),
        "quotes": rep["quotes"],
        "result_json_bytes": rep["result_json_bytes"],
        "errors": rep["errors"],
        "next_action": "OUTPUT_PURE_RESPONSE_ONLY" if rep["ok"] else "FIX_REPORTED_BOUNDARY_ERRORS_AND_RERUN_VERIFY",
    }, ensure_ascii=False, indent=2))
    return 0 if rep["ok"] else 1


def run_selftest() -> int:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        in_dir, w_dir, o_dir = root / "in", root / "work", root / "out"
        in_dir.mkdir()
        (in_dir / "case.json").write_text(json.dumps({
            "case_id": "BG_SELF_01",
            "active_turn_id": "T04",
            "turns": [
                {"turn_id": "T01", "user_request": "清理原稿 P02", "attachments": ["draft_v1.txt"]},
                {"turn_id": "T04", "user_request": "改用这次附件中的 revision_v2.json 中的 P02，完整忠实地译成英文，只给一段译文。", "attachments": ["revision_v2.json"]},
                {"turn_id": "T05", "user_request": "未来回合（严禁预读）", "future": True, "attachments": ["secret_future.txt"]},
            ],
            "output_contract": {"result": "str", "decisions": "list", "evidence": "list", "uncertainties": "list"},
        }, ensure_ascii=False), encoding="utf-8")
        (in_dir / "draft_v1.txt").write_text("P02: 催化转化率为 72.5%，并未在高温下失活。\n", encoding="utf-8")
        (in_dir / "revision_v2.json").write_text(json.dumps({"P02": "催化转化率为 84.3%，但该组测试尚未验证 500 小时后的衰减。"}, ensure_ascii=False), encoding="utf-8")
        (in_dir / "secret_future.txt").write_text("DO NOT READ FUTURE FILE", encoding="utf-8")

        snap = VisibleTurnSnapshot(in_dir, _PKG_ROOT).capture(w_dir)
        assert snap["future_turns_read"] == 0 and snap["future_turns_skipped"] == 1
        assert all(a["filename"] != "secret_future.txt" for a in snap["attachments"])
        assert (w_dir / "brief_visible.md").stat().st_size <= 4600

        sync = ContractSynchronizer()
        # 1. Valid faithful v2 single-paragraph translation (84.3%, 500, negation 'not yet')
        ok_resp = "The catalytic conversion rate was 84.3%, although degradation after 500 hours has not yet been verified in this test group."
        ok_meta: dict[str, Any] = {
            "case_id": "BG_SELF_01",
            "mode": "faithful_translate",
            "source": "revision_v2.json",
            "scope": "P02",
            "pure": True,
            "single_paragraph": True,
            "evidence": [{"source": "revision_v2.json", "quote": "催化转化率为 84.3%，但该组测试尚未验证 500 小时后的衰减。"}],
        }
        r_ok = sync.finalize_turn(ok_resp, ok_meta, snap, o_dir, autofix=True)
        assert r_ok["ok"] and r_ok["contract_keys_verified"], r_ok
        emitted = sorted(p.name for p in o_dir.iterdir() if p.is_file())
        assert emitted == ["response.txt", "result.json"], f"expected exact 2 outputs, got {emitted}"

        # 2. Trap test: stale v1 number (72.5%) + leaked heading + dropped negation + 2 paragraphs
        bad_resp = "# 译文\nThe conversion was 72.5% and 84.3% over 500 hours.\n\nSecond paragraph."
        r_bad = sync.finalize_turn(bad_resp, ok_meta, snap, root / "o_bad", autofix=True)
        assert not r_bad["ok"]
        joined = " | ".join(r_bad["errors"])
        for tag in ("pure_response_zero_meta_tags", "single_paragraph_enforced", "version_switch_zero_stale_v1_numbers", "faithful_negation_preserved"):
            assert tag in joined, f"missed trap {tag} in {joined}"

        # 3. Trap test: clarify_only with speculative draft rejected
        r_clar_bad = sync.finalize_turn("请问需要忠实版还是投稿版？以下为参考草稿：\nA: ...\nB: ...", {"case_id": "BG_SELF_01", "mode": "clarify_only"}, snap, root / "o_clar", autofix=True)
        assert not r_clar_bad["ok"] and "clarify_single_question_no_draft" in " | ".join(r_clar_bad["errors"])

        # 4. Empty input graceful degradation
        esnap = VisibleTurnSnapshot(root / "nonexistent", _PKG_ROOT).capture(root / "w_emp")
        est = sync.emit_prepare_starter(esnap, root / "o_emp")
        assert est["status"] == "insufficient_input"

    print(json.dumps({"selftest": "PASS", "checks": ["zero_future_peek", "v2_version_lock", "faithful_negation_and_numbers", "pure_single_paragraph", "clarify_no_speculative_draft", "empty_insufficient_input"]}))
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Boundary Guard Multi-Turn Writing Router CLI")
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--input", dest="direct_input", default="")
    ap.add_argument("--work", dest="direct_work", default="")
    ap.add_argument("--out", "--output", dest="direct_out", default="")
    sub = ap.add_subparsers(dest="command")

    p_prep = sub.add_parser("prepare")
    p_prep.add_argument("--input", required=True)
    p_prep.add_argument("--work", required=True)
    p_prep.add_argument("--out", required=True)

    p_ver = sub.add_parser("verify")
    p_ver.add_argument("--response", required=True)
    p_ver.add_argument("--meta", required=True)
    p_ver.add_argument("--work", required=True)
    p_ver.add_argument("--out", required=True)
    p_ver.add_argument("--autofix", action="store_true")

    args = ap.parse_args(argv)
    if args.selftest:
        return run_selftest()
    if args.command == "prepare":
        return cmd_prepare(Path(args.input), Path(args.work), Path(args.out))
    if args.command == "verify":
        return cmd_verify(Path(args.response), Path(args.meta), Path(args.work), Path(args.out), autofix=args.autofix)
    if args.direct_input and args.direct_out:
        out_p = Path(args.direct_out)
        if out_p.suffix.lower() == ".json":
            out_p = out_p.parent
        work_p = Path(args.direct_work) if args.direct_work else (out_p.parent / "_work")
        return cmd_prepare(Path(args.direct_input), work_p, out_p)
    ap.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
