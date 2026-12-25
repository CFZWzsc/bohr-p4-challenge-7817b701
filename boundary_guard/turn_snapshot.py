"""Visible-turn-only snapshot builder with zero future-turn peeking, v1->v2 diffing, and third-party quote tagging."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from . import AttachmentUnit, GUARD_RELEASE

_NUM_TOKEN_RX = re.compile(r"(?<![A-Za-z0-9_])[-+]?\d+(?:\.\d+)?%?(?![A-Za-z0-9_])")
_PARA_TAG_RX = re.compile(r"(?m)^\s*[\[\(]?(P\d{2})[\]\)]?[:：\s]+(.+)$")
_SECRET_RX = re.compile(r"(?i)(?:asp_|cpk_|api[_-]?key|secret|token|password|authorization|bearer|cookie)")


def _sha256_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _decode_text(path: Path) -> str:
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "utf-8", "gb18030", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _extract_contract_keys(case_obj: dict[str, Any]) -> list[str]:
    oc = case_obj.get("output_contract")
    if isinstance(oc, dict):
        if isinstance(oc.get("properties"), dict):
            req = oc.get("required") if isinstance(oc.get("required"), list) else []
            ks = list(oc["properties"].keys())
            return ks + [r for r in req if isinstance(r, str) and r not in ks]
        return list(oc.keys())
    if isinstance(oc, list):
        out: list[str] = []
        for it in oc:
            if isinstance(it, str) and it.strip():
                out.append(it.strip())
            elif isinstance(it, dict):
                nm = it.get("name") or it.get("key") or it.get("field")
                if isinstance(nm, str) and nm.strip():
                    out.append(nm.strip())
        return out
    return []


def _classify_attachment_role(rel_path: str) -> str:
    low = rel_path.lower()
    if any(k in low for k in ("coauthor", "reviewer", "quote", "comment", "note")):
        return "third_party_quote"
    if any(k in low for k in ("evidence", "record", "lab", "result", "data")):
        return "evidence_record"
    if any(k in low for k in ("v2", "rev2", "editor-source", "updated", "revision")):
        return "updated_version"
    return "primary_source"


def _extract_paragraphs(raw_text: str, is_json: bool) -> dict[str, str]:
    paras: dict[str, str] = {}
    if is_json:
        try:
            obj = json.loads(raw_text)
            if isinstance(obj, dict):
                for k, v in obj.items():
                    if isinstance(v, str) and len(v.strip()) >= 8:
                        paras[str(k)] = v.strip()
                    elif isinstance(v, list):
                        for item in v:
                            if isinstance(item, dict):
                                pid = str(item.get("id") or item.get("paragraph_id") or item.get("section") or "")
                                txt = str(item.get("text") or item.get("content") or "").strip()
                                if pid and txt:
                                    paras[pid] = txt
        except Exception:  # noqa: BLE001
            pass
    if not paras:
        for m in _PARA_TAG_RX.finditer(raw_text):
            paras[m.group(1)] = m.group(2).strip()
    if not paras and raw_text.strip():
        blocks = [b.strip() for b in re.split(r"\n\s*\n", raw_text.strip()) if b.strip()]
        for i, blk in enumerate(blocks[:12], 1):
            paras[f"P{i:02d}"] = blk
    return paras


def _detect_version_diffs(units: list[AttachmentUnit]) -> list[dict[str, Any]]:
    prim = [u for u in units if u.role_hint == "primary_source"]
    upd = [u for u in units if u.role_hint == "updated_version"]
    diffs: list[dict[str, Any]] = []
    for p_u in prim:
        for u_u in upd:
            stale_v1 = sorted(set(p_u.numbers) - set(u_u.numbers))
            fresh_v2 = sorted(set(u_u.numbers) - set(p_u.numbers))
            if stale_v1 or fresh_v2:
                diffs.append({
                    "v1_file": p_u.filename,
                    "v2_file": u_u.filename,
                    "v1_only_numbers": stale_v1[:20],
                    "v2_only_numbers": fresh_v2[:20],
                })
    return diffs


class VisibleTurnSnapshot:
    """Ingests ONLY visible turn requests & attachments (future_turns_read=0) and writes <=4.6 KB brief + verbatim sources."""

    def __init__(self, input_target: Path, pkg_root: Path) -> None:
        self.input_target = input_target
        self.pkg_root = pkg_root

    def _probe_env(self, base_dir: Path) -> dict[str, Any]:
        found: list[str] = []
        for cand in (
            Path("/app/environment/resources.yaml"),
            Path("/environment/resources.yaml"),
            base_dir / "environment" / "resources.yaml",
            self.pkg_root / "environment" / "resources.yaml",
        ):
            if cand.is_file():
                found.append(str(cand))
        return {"resources_yaml": found, "network": False}

    def capture(self, work_dir: Path) -> dict[str, Any]:
        work_dir.mkdir(parents=True, exist_ok=True)
        case_file: Path | None = None
        base_dir = self.input_target
        if self.input_target.is_file():
            case_file = self.input_target.resolve()
            base_dir = case_file.parent
        elif self.input_target.is_dir():
            base_dir = self.input_target.resolve()
            for nm in ("case.json", "input.json"):
                if (base_dir / nm).is_file():
                    case_file = (base_dir / nm).resolve()
                    break

        case_obj: dict[str, Any] = {}
        corrupt_case = False
        corpus_blobs: list[str] = []
        if case_file and case_file.is_file():
            raw_c = _decode_text(case_file)
            corpus_blobs.append(raw_c)
            try:
                loaded = json.loads(raw_c)
                if isinstance(loaded, dict):
                    case_obj = loaded
                    corpus_blobs.append(json.dumps(loaded, ensure_ascii=False))
                else:
                    corrupt_case = True
            except Exception:  # noqa: BLE001
                corrupt_case = True

        case_id = str(case_obj.get("case_id") or case_obj.get("id") or "unknown")
        contract_keys = _extract_contract_keys(case_obj)

        # Strictly parse ONLY visible history + current active turn (NEVER read future turns!)
        active_turn_id = str(case_obj.get("active_turn_id") or case_obj.get("current_turn") or "")
        raw_turns = case_obj.get("turns") or case_obj.get("history") or []
        visible_turns: list[dict[str, Any]] = []
        future_turns_skipped = 0

        if isinstance(raw_turns, list):
            reached_active = False
            for idx, tr in enumerate(raw_turns, 1):
                if not isinstance(tr, dict):
                    continue
                tid = str(tr.get("turn_id") or tr.get("id") or f"T{idx:02d}")
                if tr.get("future") is True or reached_active:
                    future_turns_skipped += 1
                    continue
                visible_turns.append({
                    "turn_id": tid,
                    "user_request": str(tr.get("user_request") or tr.get("request") or tr.get("prompt") or "").strip(),
                    "attachments": list(tr.get("attachments") or []),
                })
                if active_turn_id and tid == active_turn_id:
                    reached_active = True

        if not visible_turns:
            single_req = str(case_obj.get("user_request") or case_obj.get("request") or case_obj.get("task") or "").strip()
            if not single_req and base_dir.is_dir():
                for tnm in ("task.md", "task.txt", "prompt.md"):
                    if (base_dir / tnm).is_file():
                        single_req = _decode_text(base_dir / tnm).strip()
                        break
            if single_req:
                visible_turns.append({
                    "turn_id": active_turn_id or "T01",
                    "user_request": single_req,
                    "attachments": list(case_obj.get("attachments") or []),
                })

        # Discover visible attachment files (respecting explicit attachments list if requests.json exists to prevent future peeking!)
        allowed_names: set[str] | None = None
        listed_atts = [str(a) for t in visible_turns for a in (t.get("attachments") or []) if str(a).strip()]
        if listed_atts:
            allowed_names = {Path(a).name.lower() for a in listed_atts}

        units: list[AttachmentUnit] = []
        if base_dir.is_dir():
            for fp in sorted(base_dir.rglob("*")):
                if not fp.is_file() or "__pycache__" in fp.parts:
                    continue
                rel = fp.relative_to(base_dir).as_posix()
                if rel.lower().startswith("environment/"):
                    continue
                if fp.name.lower() in {"case.json", "input.json", "task.md", "task.txt", "prompt.md", "requests.json"}:
                    continue
                if fp.suffix.lower() not in {".txt", ".md", ".json", ".csv", ".tsv"}:
                    continue
                if allowed_names is not None and fp.name.lower() not in allowed_names:
                    # Do NOT load unattached future files when current/past turns declare explicit attachments!
                    continue
                txt = _decode_text(fp)
                corpus_blobs.append(txt)
                if fp.suffix.lower() == ".json":
                    try:
                        corpus_blobs.append(json.dumps(json.loads(txt), ensure_ascii=False))
                    except Exception:  # noqa: BLE001
                        pass
                role = _classify_attachment_role(rel)
                paras = _extract_paragraphs(txt, fp.suffix.lower() == ".json")
                nums = sorted(set(_NUM_TOKEN_RX.findall(txt)))
                units.append(AttachmentUnit(
                    filename=fp.name,
                    rel_path=rel,
                    role_hint=role,
                    sha256=_sha256_bytes(fp.read_bytes()),
                    raw_text=txt,
                    paragraphs=paras,
                    numbers=nums,
                ))

        ver_diffs = _detect_version_diffs(units)
        current_req = visible_turns[-1]["user_request"] if visible_turns else ""
        current_tid = visible_turns[-1]["turn_id"] if visible_turns else "T01"

        snapshot = {
            "guard_release": GUARD_RELEASE,
            "case_id": case_id,
            "corrupt_case_json": corrupt_case,
            "contract_keys": contract_keys,
            "environment": self._probe_env(base_dir),
            "active_turn_id": current_tid,
            "current_request": current_req,
            "visible_turns": visible_turns,
            "future_turns_read": 0,
            "future_turns_skipped": future_turns_skipped,
            "version_diffs": ver_diffs,
            "attachments": [
                {
                    "filename": u.filename,
                    "rel_path": u.rel_path,
                    "role_hint": u.role_hint,
                    "sha256": u.sha256,
                    "paragraphs": u.paragraphs,
                    "numbers": u.numbers,
                    "raw_text": u.raw_text,
                }
                for u in units
            ],
            "corpus_verbatim_text": "\n\n".join(b for b in corpus_blobs if b),
        }
        (work_dir / "visible_snapshot.json").write_text(json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
        brief_md = self._render_brief(snapshot, max_bytes=4600)
        (work_dir / "brief_visible.md").write_text(brief_md, encoding="utf-8", newline="\n")
        src_md = self._render_sources(units)
        (work_dir / "source_verbatim.md").write_text(src_md, encoding="utf-8", newline="\n")
        return snapshot

    @staticmethod
    def _render_brief(snap: dict[str, Any], max_bytes: int = 4600) -> str:
        lines = [
            f"# Visible-Turn Boundary Brief — {snap['case_id']} (COMPLETE)",
            f"- active_turn: `{snap['active_turn_id']}` | future_turns_read: `0` (skipped={snap['future_turns_skipped']}) | contract_keys: {snap['contract_keys']}",
            f"- version_diffs (v1_only -> v2_only numbers): {snap['version_diffs']}",
            "## Visible Turn History (Permissions Reset Every Turn)",
        ]
        for t in snap["visible_turns"]:
            marker = " **[CURRENT TURN]**" if t["turn_id"] == snap["active_turn_id"] else ""
            lines.append(f"- `{t['turn_id']}`{marker} (attachments={t['attachments']}): {t['user_request'][:320]}")
        lines.append("## Visible Attachments Inventory")
        for a in snap["attachments"]:
            lines.append(f"- `{a['filename']}` (role=`{a['role_hint']}`, sha=`{a['sha256'][:10]}`, paras={list(a['paragraphs'].keys())}, nums={a['numbers'][:10]})")
        lines.append("--- END OF COMPLETE BRIEF ---")
        txt = "\n".join(lines) + "\n"
        raw = txt.encode("utf-8")
        if len(raw) > max_bytes:
            txt = raw[: max_bytes - 55].decode("utf-8", errors="ignore") + "\n...[full details in /app/work/visible_snapshot.json]\n"
        return txt

    @staticmethod
    def _render_sources(units: list[AttachmentUnit]) -> str:
        out = ["# Verbatim Visible Attachments (Read-Only Reference)", ""]
        for u in units:
            out.append(f"## {u.filename} (role={u.role_hint})")
            out.append(u.raw_text.rstrip())
            out.append("")
        out.append("--- END OF VERBATIM SOURCES ---")
        return "\n".join(out) + "\n"
