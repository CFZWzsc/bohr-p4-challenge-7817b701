#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Non-blocking CLI shim for cn-writing-scope-gate."""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.dont_write_bytecode = True

PKG_ROOT = Path(__file__).resolve().parent.parent
if str(PKG_ROOT) not in sys.path:
    sys.path.insert(0, str(PKG_ROOT))

from scope_gate_cn.orchestrator import cli_main, emit_bounded_json  # noqa: E402


def _fallback_error_emit(argv: list[str], err: Exception) -> None:
    out_val = "/app/output"
    for idx, tok in enumerate(argv):
        if tok in ("--output", "--out") and idx + 1 < len(argv):
            out_val = argv[idx + 1]
            break
    out_p = Path(out_val)
    target = out_p if out_p.suffix.lower() == ".json" else (out_p / "result.json")
    payload = {
        "case_id": "unknown",
        "status": "insufficient_input",
        "result": f"运行异常已安全兜底：{type(err).__name__}",
        "decisions": [],
        "evidence": [],
        "uncertainties": [f"runtime_fallback:{type(err).__name__}"],
    }
    emit_bounded_json(target, payload)
    print(json.dumps({"next_action": "REPORT_INSUFFICIENT_INPUT", "ok": False, "status": "insufficient_input"}, ensure_ascii=False))


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        raise SystemExit(cli_main(sys.argv[1:]))
    try:
        cli_main(sys.argv[1:])
    except Exception as exc:  # noqa: BLE001
        _fallback_error_emit(sys.argv[1:], exc)
    raise SystemExit(0)
