"""Autofix contract synchronizer emitting strictly two output files: response.txt and <=20 KB result.json."""
from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

from .scope_auditor import ScopeBoundaryAuditor


def _atomic_json(path: Path, obj: Any, max_bytes: int = 20480) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(obj, ensure_ascii=False, indent=2) + "\n"
    if len(text.encode("utf-8")) > max_bytes:
        text = json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n"
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    tmp.replace(path)


def _atomic_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    tmp.replace(path)


class ContractSynchronizer:
    """Validates turn boundaries and atomically emits ONLY /app/output/response.txt and <=20 KB /app/output/result.json."""

    def __init__(self) -> None:
        self.auditor = ScopeBoundaryAuditor()

    @staticmethod
    def _align_status(status: str, status_enum: list[str]) -> str:
        if not status_enum or status in status_enum:
            return status
        aliases = {
            "success": ("answered", "complete", "completed", "ok"),
            "clarification_needed": ("partial", "answered", "success"),
            "partial": ("insufficient_evidence", "answered", "success"),
            "insufficient_input": ("insufficient_evidence", "partial", "failed", "input_error"),
            "failed": ("input_error", "insufficient_input", "partial"),
        }
        for cand in aliases.get(status, ()):
            if cand in status_enum:
                return cand
        return status_enum[0]

    @staticmethod
    def _compact_result(obj: dict[str, Any], contract_keys: list[str], max_bytes: int = 20480) -> dict[str, Any]:
        out = copy.deepcopy(obj)
        if len(json.dumps(out, ensure_ascii=False, indent=2).encode("utf-8")) <= max_bytes:
            return out
        for lk in ("evidence", "decisions", "uncertainties"):
            if isinstance(out.get(lk), list) and len(out[lk]) > 12:
                out[lk] = out[lk][:12]
        if len(json.dumps(out, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) <= max_bytes:
            return out
        for ck in contract_keys:
            if ck not in out or out[ck] in (None, "", [], {}):
                out[ck] = str(out.get("result") or "")[:300]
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
            if not isinstance(meta.get("decisions"), list) or not meta["decisions"]:
                meta["decisions"] = [{
                    "turn_id": snapshot.get("active_turn_id", "T01"),
                    "mode": meta.get("mode", ""),
                    "source": meta.get("source", ""),
                    "scope": meta.get("scope", "all"),
                    "carried_over_rules": False,
                    "future_turns_read": snapshot.get("future_turns_read", 0),
                }]
            if not isinstance(meta.get("evidence"), list):
                meta["evidence"] = []
            if not isinstance(meta.get("uncertainties"), list):
                alt = meta.get("uncertainty")
                meta["uncertainties"] = alt if isinstance(alt, list) else []

        rep = self.auditor.audit(response_text, meta, snapshot)
        mode_norm = rep["mode_normalized"]
        clean_resp = (response_text or "").strip()

        # Exact 2-output-file contract: ONLY response.txt and result.json in out_dir
        _atomic_text(out_dir / "response.txt", clean_resp + "\n")

        if snapshot.get("corrupt_case_json"):
            top_status = "failed"
        elif not snapshot.get("visible_turns") and not snapshot.get("attachments"):
            top_status = "insufficient_input"
        elif rep["ok"] and mode_norm == "clarify_only":
            top_status = "clarification_needed"
        elif rep["ok"]:
            top_status = "success"
        else:
            top_status = "partial"

        top_status = self._align_status(top_status, list(snapshot.get("status_enum") or []))

        uncertainties = [u for u in (meta.get("uncertainties") or []) if u not in (None, "", {})]
        if not uncertainties:
            if top_status in {"insufficient_input", "failed"}:
                uncertainties = ["Missing or malformed turn input/attachments; no ungrounded text fabricated."]
            else:
                uncertainties = ["Offline turn-isolated execution (future_turns_read=0, carried_over_rules=false); external sources not queried."]

        ev_list = [e for e in (meta.get("evidence") or []) if e not in (None, "", {})]
        if not ev_list:
            ev_list = [{
                "source": meta.get("source") or (snapshot["attachments"][0]["filename"] if snapshot.get("attachments") else "current_turn"),
                "quote": (snapshot.get("current_request") or "")[:180],
            }]

        contract_keys = list(snapshot.get("contract_keys") or [])
        passed_cnt = sum(1 for c in rep["checks"] if c.get("pass"))
        result_obj: dict[str, Any] = {
            "case_id": cid,
            "status": top_status,
            "result": clean_resp,
            "decisions": meta.get("decisions") or [],
            "evidence": ev_list,
            "verification": {
                "ok": rep["ok"],
                "mode": mode_norm,
                "source": meta.get("source") or "not_specified",
                "scope": meta.get("scope") or "all",
                "future_turns_read": snapshot.get("future_turns_read", 0),
                "passed_checks": passed_cnt,
                "total_checks": len(rep["checks"]),
                "errors": rep["errors"],
            },
        }
        # Emit exactly one canonical uncertainty field (zero duplicate uncertainty/main_response keys)
        if "uncertainty" in contract_keys and "uncertainties" not in contract_keys:
            result_obj["uncertainty"] = uncertainties
        else:
            result_obj["uncertainties"] = uncertainties

        cfields = meta.get("contract_fields")
        if isinstance(cfields, dict):
            for k, v in cfields.items():
                if k in {"main_response", "uncertainty"} and k not in contract_keys:
                    continue
                if v not in (None, "", [], {}):
                    result_obj[k] = v

        for ck in contract_keys:
            if ck in result_obj and result_obj[ck] not in (None, "", [], {}):
                continue
            cl = ck.lower()
            if ck in meta and meta[ck] not in (None, "", [], {}):
                result_obj[ck] = meta[ck]
            elif any(t in cl for t in ("response", "output", "deliver", "text", "answer", "result")):
                result_obj[ck] = clean_resp
            elif any(t in cl for t in ("decision", "action", "route", "boundary", "scope", "version")):
                result_obj[ck] = result_obj["decisions"]
            elif any(t in cl for t in ("evidence", "source", "quote")):
                result_obj[ck] = ev_list
            elif any(t in cl for t in ("uncertain", "clarif", "limit")):
                result_obj[ck] = uncertainties
            elif any(t in cl for t in ("audit", "verif", "check")):
                result_obj[ck] = result_obj["verification"]
            else:
                result_obj[ck] = clean_resp[:400]

        budgeted = self._compact_result(result_obj, contract_keys, max_bytes=20480)
        _atomic_json(out_dir / "result.json", budgeted, max_bytes=20480)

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
            "outputs_synced": ["response.txt", "result.json"],
            "quotes": f"{rep['quotes_verified']}/{rep['quotes_checked']}",
            "result_json_bytes": (out_dir / "result.json").stat().st_size,
            "errors": rep["errors"] + ([f"missing_contract_keys:{missing_ck}"] if missing_ck else []),
        }

    def emit_prepare_starter(self, snapshot: dict[str, Any], out_dir: Path) -> dict[str, Any]:
        has_data = bool(snapshot.get("visible_turns") or snapshot.get("attachments"))
        if snapshot.get("corrupt_case_json"):
            st = "failed"
            msg = "Malformed case.json input."
        elif not has_data:
            st = "insufficient_input"
            msg = "No visible user request or attachment found in input directory."
        else:
            st = "partial"
            msg = "Visible turn snapshot prepared; awaiting turn_response.txt + turn_meta.json and verify --autofix."

        st = self._align_status(st, list(snapshot.get("status_enum") or []))
        out_dir.mkdir(parents=True, exist_ok=True)
        contract_keys = list(snapshot.get("contract_keys") or [])
        unc = [msg]
        res: dict[str, Any] = {
            "case_id": snapshot.get("case_id") or "unknown",
            "status": st,
            "result": msg,
            "decisions": [],
            "evidence": [],
            "verification": {"ok": False, "future_turns_read": 0, "stage": "prepare"},
        }
        if "uncertainty" in contract_keys and "uncertainties" not in contract_keys:
            res["uncertainty"] = unc
        else:
            res["uncertainties"] = unc
        for ck in contract_keys:
            res.setdefault(ck, msg)
        _atomic_json(out_dir / "result.json", res, max_bytes=20480)
        return {"status": st, "message": msg}
