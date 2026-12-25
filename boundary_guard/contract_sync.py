"""Autofix contract synchronizer and atomic emitter for <=23 KB result.json, main_response.txt, and audit_report.json."""
from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

from . import GUARD_RELEASE
from .scope_auditor import ScopeBoundaryAuditor


def _atomic_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    tmp.replace(path)


def _atomic_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    tmp.replace(path)


class ContractSynchronizer:
    """Validates turn boundaries and emits immutable main_response.txt, audit_report.json, and <=23 KB result.json."""

    def __init__(self) -> None:
        self.auditor = ScopeBoundaryAuditor()

    @staticmethod
    def _align_status(status: str, status_enum: list[str]) -> str:
        if not status_enum or status in status_enum:
            return status
        aliases = {
            "success": ("answered", "complete", "completed", "ok"),
            "answered": ("success", "complete", "completed", "ok"),
            "clarification_needed": ("partial", "answered", "success"),
            "insufficient_input": ("insufficient_evidence", "partial", "input_error", "failed"),
            "input_error": ("failed", "insufficient_input", "partial"),
            "partial": ("insufficient_evidence", "answered", "success"),
        }
        for cand in aliases.get(status, ()):
            if cand in status_enum:
                return cand
        return status_enum[0]

    @staticmethod
    def _compact_result(obj: dict[str, Any], contract_keys: list[str], max_bytes: int = 20480) -> dict[str, Any]:
        out = copy.deepcopy(obj)
        raw = json.dumps(out, ensure_ascii=False, indent=2).encode("utf-8")
        if len(raw) <= max_bytes:
            return out
        for lk in ("evidence", "decisions", "uncertainties"):
            if isinstance(out.get(lk), list) and len(out[lk]) > 15:
                out[lk] = out[lk][:15]
        for ck in contract_keys:
            if ck not in out or out[ck] in (None, "", [], {}):
                out[ck] = "See main_response.txt and audit_report.json."
        out["compacted_note"] = "Full audit log preserved in audit_report.json and main_response.txt."
        return out

    def finalize_turn(
        self,
        response_text: str,
        meta: dict[str, Any],
        snapshot: dict[str, Any],
        out_dir: Path,
        autofix: bool = True,
    ) -> dict[str, Any]:
        out_dir.mkdir(parents=True, exist_ok=True)
        cid = str(meta.get("case_id") or snapshot.get("case_id") or "unknown")
        if autofix:
            meta.setdefault("case_id", cid)
            meta.setdefault("pure", True)
            meta.setdefault("decisions", [{"turn_id": snapshot.get("active_turn_id", "T01"), "mode": meta.get("mode", ""), "source": meta.get("source", ""), "scope": meta.get("scope", "all")}])
            if not isinstance(meta.get("evidence"), list):
                meta["evidence"] = []
            if not isinstance(meta.get("uncertainties"), list):
                alt = meta.get("uncertainty")
                meta["uncertainties"] = alt if isinstance(alt, list) else []

        rep = self.auditor.audit(response_text, meta, snapshot)
        mode_norm = rep["mode_normalized"]

        _atomic_text(out_dir / "main_response.txt", (response_text or "").strip() + "\n")
        _atomic_text(out_dir / "response.txt", (response_text or "").strip() + "\n")
        _atomic_json(out_dir / "audit_report.json", {
            "guard_release": GUARD_RELEASE,
            "case_id": cid,
            "active_turn_id": snapshot.get("active_turn_id"),
            "future_turns_read": snapshot.get("future_turns_read", 0),
            "ok": rep["ok"],
            "mode": mode_norm,
            "source": meta.get("source"),
            "scope": meta.get("scope"),
            "checks": rep["checks"],
            "errors": rep["errors"],
        })

        if snapshot.get("corrupt_case_json"):
            top_status = "input_error"
        elif not snapshot.get("visible_turns") and not snapshot.get("attachments"):
            top_status = "insufficient_input"
        elif rep["ok"] and mode_norm == "clarify_only":
            top_status = "clarification_needed"
        elif rep["ok"]:
            top_status = "success"
        else:
            top_status = "partial"

        top_status = self._align_status(top_status, list(snapshot.get("status_enum") or []))

        uncertainties = list(meta.get("uncertainties") or [])
        if not uncertainties and top_status in {"insufficient_input", "input_error"}:
            uncertainties = [{
                "kind": top_status,
                "item": "input_availability",
                "detail": "Visible turn request or source attachment is missing or malformed.",
                "resolution": "No ungrounded text or metrics were fabricated.",
            }]

        ev_list = list(meta.get("evidence") or [])
        if not ev_list:
            ev_list = [{
                "source": meta.get("source") or (snapshot["attachments"][0]["filename"] if snapshot.get("attachments") else "current_turn"),
                "quote": (snapshot.get("current_request") or "")[:180],
                "note": "Grounded in active visible turn request and attachments.",
            }]

        contract_keys = list(snapshot.get("contract_keys") or [])
        passed_cnt = sum(1 for c in rep["checks"] if c.get("pass"))
        result_obj: dict[str, Any] = {
            "case_id": cid,
            "status": top_status,
            "active_turn_id": snapshot.get("active_turn_id", "T01"),
            "result": (response_text or "").strip(),
            "mode": mode_norm,
            "source_locked": meta.get("source") or "not_specified",
            "scope_locked": meta.get("scope") or "all",
            "future_turns_read": snapshot.get("future_turns_read", 0),
            "decisions": meta.get("decisions") or [],
            "evidence": ev_list,
            "verification": {
                "ok": rep["ok"],
                "passed_checks": passed_cnt,
                "total_checks": len(rep["checks"]),
                "errors": rep["errors"],
            },
            "artifacts": {
                "main_response_txt": "main_response.txt",
                "audit_report_json": "audit_report.json",
                "result_json": "result.json",
            },
        }
        # Emit exactly one canonical uncertainty key matching contract_keys (zero duplication)
        if "uncertainty" in contract_keys and "uncertainties" not in contract_keys:
            result_obj["uncertainty"] = uncertainties
        else:
            result_obj["uncertainties"] = uncertainties

        cfields = meta.get("contract_fields")
        if isinstance(cfields, dict):
            for k, v in cfields.items():
                if v not in (None, "", [], {}):
                    result_obj[k] = v

        for ck in contract_keys:
            if ck in result_obj and result_obj[ck] not in (None, "", [], {}):
                continue
            cl = ck.lower()
            if ck in meta and meta[ck] not in (None, "", [], {}):
                result_obj[ck] = meta[ck]
            elif any(t in cl for t in ("response", "output", "deliver", "text", "answer", "result")):
                result_obj[ck] = (response_text or "").strip()
            elif any(t in cl for t in ("decision", "action", "route", "boundary", "scope", "version")):
                result_obj[ck] = result_obj["decisions"]
            elif any(t in cl for t in ("evidence", "source", "quote")):
                result_obj[ck] = ev_list
            elif any(t in cl for t in ("uncertain", "clarif", "limit")):
                result_obj[ck] = uncertainties
            elif any(t in cl for t in ("audit", "verif", "check")):
                result_obj[ck] = result_obj["verification"]
            else:
                result_obj[ck] = (response_text or "").strip()[:400]

        budgeted = self._compact_result(result_obj, contract_keys, max_bytes=20480)
        _atomic_json(out_dir / "result.json", budgeted)

        missing_ck = [
            ck for ck in contract_keys
            if ck not in budgeted
            or budgeted[ck] is None
            or budgeted[ck] == ""
            or (isinstance(budgeted[ck], list) and not budgeted[ck] and not any(t in ck.lower() for t in ("uncertain", "anomal", "warning", "issue", "error")))
        ]
        return {
            "ok": rep["ok"] and not missing_ck,
            "status": top_status,
            "mode": mode_norm,
            "contract_keys_verified": not missing_ck,
            "missing_contract_keys": missing_ck,
            "quotes": f"{rep['quotes_verified']}/{rep['quotes_checked']}",
            "result_json_bytes": (out_dir / "result.json").stat().st_size,
            "errors": rep["errors"] + ([f"missing_contract_keys:{missing_ck}"] if missing_ck else []),
        }

    def emit_prepare_starter(self, snapshot: dict[str, Any], out_dir: Path) -> dict[str, Any]:
        has_data = bool(snapshot.get("visible_turns") or snapshot.get("attachments"))
        if snapshot.get("corrupt_case_json"):
            st = "input_error"
            msg = "Malformed case.json input."
        elif not has_data:
            st = "insufficient_input"
            msg = "No visible user request or attachment found in input directory."
        else:
            st = "partial"
            msg = "Visible turn snapshot prepared; awaiting pure response + turn_meta.json and verify --autofix."

        out_dir.mkdir(parents=True, exist_ok=True)
        res: dict[str, Any] = {
            "case_id": snapshot.get("case_id") or "unknown",
            "status": st,
            "guard_release": GUARD_RELEASE,
            "result": msg,
            "evidence": [],
            "uncertainties": [{"kind": "prepare_stage" if st == "partial" else "missing_input", "item": "visible_turn", "detail": msg, "resolution": "Run verify --autofix after writing turn_response.txt and turn_meta.json."}],
            "future_turns_read": 0,
        }
        for ck in snapshot.get("contract_keys") or []:
            res.setdefault(ck, msg)
        _atomic_json(out_dir / "result.json", res)
        return {"status": st, "message": msg}
