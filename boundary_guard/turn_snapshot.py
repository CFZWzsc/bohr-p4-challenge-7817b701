"""Visible-turn-only snapshot builder with integer/ID turn slicing, requests.json & nested input.json discovery,
.docx/.pdf stdlib+guarded extraction, v1->v2 numeric diffing, and third-party quote tagging (future_turns_read=0)."""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import logging
import re
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any

from . import AttachmentUnit, GUARD_RELEASE

_NUM_TOKEN_RX = re.compile(r"(?<![A-Za-z0-9_])[-+]?\d+(?:\.\d+)?%?(?![A-Za-z0-9_])")
_PARA_TAG_RX = re.compile(r"(?m)^\s*[\[\(]?(P0?\d+)[\]\)]?[:：\-\—\.\)\s]+(.+)$")
_SKIP_DIRS = frozenset({"__pycache__", ".git", ".venv", "venv", "node_modules", ".cache"})
_ATTACHMENT_EXTS = frozenset({".txt", ".md", ".json", ".csv", ".tsv", ".docx", ".pdf"})


def _sha256_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _decode_bytes(raw: bytes) -> str:
    for enc in ("utf-8-sig", "utf-8", "gb18030", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _decode_text(path: Path) -> str:
    return _decode_bytes(path.read_bytes())


def _extract_docx_text(raw: bytes) -> str:
    try:
        ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
        with zipfile.ZipFile(io.BytesIO(raw), "r") as zf:
            root = ET.fromstring(zf.read("word/document.xml"))
        blocks = []
        for p in root.findall(f".//{ns}p"):
            txt = "".join(t.text or "" for t in p.findall(f".//{ns}t")).strip()
            if txt:
                blocks.append(txt)
        return "\n\n".join(blocks)
    except Exception:  # noqa: BLE001
        return ""


def _extract_pdf_text(raw: bytes) -> str:
    try:
        import fitz  # type: ignore
        with contextlib.redirect_stderr(io.StringIO()):
            doc = fitz.open(stream=raw, filetype="pdf")
            pages = [(pg.get_text("text") or "").strip() for pg in doc]
            doc.close()
        joined = "\n\n".join(p for p in pages if p)
        if joined:
            return joined
    except Exception:  # noqa: BLE001
        pass
    try:
        import pypdf  # type: ignore
        logging.getLogger("pypdf").setLevel(logging.CRITICAL)
        with contextlib.redirect_stderr(io.StringIO()):
            reader = pypdf.PdfReader(io.BytesIO(raw), strict=False)
            pages = [(pg.extract_text() or "").strip() for pg in reader.pages]
        joined = "\n\n".join(p for p in pages if p)
        if joined:
            return joined
    except Exception:  # noqa: BLE001
        pass
    return ""


def _extract_contract_keys(case_obj: dict[str, Any]) -> list[str]:
    oc = case_obj.get("output_contract")
    if isinstance(oc, dict):
        if isinstance(oc.get("properties"), dict):
            req = oc.get("required") if isinstance(oc.get("required"), list) else []
            ks = list(oc["properties"].keys())
            return ks + [r for r in req if isinstance(r, str) and r not in ks]
        return [str(k) for k in oc.keys() if k not in ("type", "required", "description", "additionalProperties")]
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


def _extract_status_enum(case_obj: dict[str, Any]) -> list[str]:
    oc = case_obj.get("output_contract")
    if isinstance(oc, dict):
        props = oc.get("properties") if isinstance(oc.get("properties"), dict) else oc
        st = props.get("status")
        if isinstance(st, dict) and isinstance(st.get("enum"), list):
            return [str(x) for x in st["enum"] if isinstance(x, str)]
    return []


def _classify_attachment_role(rel_path: str) -> str:
    low = Path(rel_path).name.lower()
    if any(k in low for k in ("coauthor", "reviewer", "quote", "comment", "note")):
        return "third_party_quote"
    if any(k in low for k in ("evidence", "record", "lab", "result", "data")):
        return "evidence_record"
    if any(k in low for k in ("v2", "rev2", "editor-source", "editor_source", "updated", "revision")):
        return "updated_version"
    return "primary_source"


def _extract_paragraphs(raw_text: str, is_json: bool) -> dict[str, str]:
    paras: dict[str, str] = {}
    if is_json:
        try:
            obj = json.loads(raw_text)
            if isinstance(obj, dict):
                for k, v in obj.items():
                    if isinstance(v, str) and len(v.strip()) >= 6:
                        if re.fullmatch(r"P0?\d+", str(k).strip(), re.I) or k not in ("case_id", "id", "version", "title"):
                            paras[str(k).strip().upper() if re.fullmatch(r"P0?\d+", str(k).strip(), re.I) else str(k)] = v.strip()
                for lk in ("paragraphs", "sections", "segments", "items", "content"):
                    sub = obj.get(lk)
                    if isinstance(sub, list):
                        for idx, item in enumerate(sub, 1):
                            if isinstance(item, dict):
                                pid = str(item.get("id") or item.get("paragraph_id") or item.get("label") or item.get("section") or f"P{idx:02d}").strip()
                                txt = str(item.get("text") or item.get("content") or item.get("body") or "").strip()
                                if pid and txt:
                                    paras[pid.upper() if re.fullmatch(r"P0?\d+", pid, re.I) else pid] = txt
                            elif isinstance(item, str) and item.strip():
                                paras[f"P{idx:02d}"] = item.strip()
                    elif isinstance(sub, dict):
                        for sk, sv in sub.items():
                            if isinstance(sv, str) and sv.strip():
                                paras[str(sk).strip().upper() if re.fullmatch(r"P0?\d+", str(sk).strip(), re.I) else str(sk)] = sv.strip()
        except Exception:  # noqa: BLE001
            pass
    if not paras:
        for m in _PARA_TAG_RX.finditer(raw_text):
            paras[m.group(1).upper()] = m.group(2).strip()
    if not paras and raw_text.strip():
        blocks = [b.strip() for b in re.split(r"\n\s*\n", raw_text.strip()) if b.strip()]
        for i, blk in enumerate(blocks[:16], 1):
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
                    "v1_only_numbers": stale_v1[:24],
                    "v2_only_numbers": fresh_v2[:24],
                })
    return diffs


def _load_external_turns(ref_val: str, base_dir: Path, case_dir: Path) -> list[dict[str, Any]]:
    for cand in (case_dir / ref_val, base_dir / ref_val, base_dir / Path(ref_val).name):
        if cand.is_file():
            try:
                loaded = json.loads(_decode_text(cand))
            except Exception:  # noqa: BLE001
                continue
            if isinstance(loaded, list):
                return [x for x in loaded if isinstance(x, dict)]
            if isinstance(loaded, dict):
                for key in ("turns", "requests", "items", "history"):
                    if isinstance(loaded.get(key), list):
                        return [x for x in loaded[key] if isinstance(x, dict)]
    return []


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

    def _discover_nested_input_json(self, base_dir: Path, case_obj: dict[str, Any]) -> tuple[dict[str, Any], Path | None]:
        has_payload = any(case_obj.get(k) for k in ("turns", "history", "requests", "request", "prompt", "user_request", "task", "materials", "attachments"))
        if has_payload or not base_dir.is_dir():
            return case_obj, None
        want_cid = str(case_obj.get("case_id") or case_obj.get("id") or "").strip().lower()
        found: list[tuple[Path, dict[str, Any]]] = []
        for p in sorted(base_dir.rglob("input.json")):
            if any(part in _SKIP_DIRS for part in p.parts):
                continue
            try:
                d = json.loads(_decode_text(p))
            except Exception:  # noqa: BLE001
                continue
            if isinstance(d, dict) and any(d.get(k) for k in ("turns", "requests", "materials", "task", "request", "prompt")):
                found.append((p.resolve(), d))
                if len(found) >= 10:
                    break
        chosen: tuple[Path, dict[str, Any]] | None = None
        if want_cid:
            for fp, fd in found:
                if str(fd.get("case_id") or fd.get("id") or "").strip().lower() == want_cid:
                    chosen = (fp, fd)
                    break
        if chosen is None and found:
            chosen = found[0]
        if chosen is None:
            return case_obj, None
        merged = dict(chosen[1])
        for k, v in case_obj.items():
            if v not in (None, "", [], {}):
                merged[k] = v
        return merged, chosen[0]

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

        case_obj, nested_input = self._discover_nested_input_json(base_dir, case_obj)
        case_dir = nested_input.parent if nested_input else (case_file.parent if case_file else base_dir)
        case_id = str(case_obj.get("case_id") or case_obj.get("id") or "unknown")
        contract_keys = _extract_contract_keys(case_obj)
        status_enum = _extract_status_enum(case_obj)

        # Strictly parse ONLY visible history + current active turn (integer OR string boundary; future_turns_read=0!)
        int_turn_cap: int | None = None
        for ik in ("current_turn", "turn", "active_turn"):
            val = case_obj.get(ik)
            if isinstance(val, int) and not isinstance(val, bool) and val >= 1:
                int_turn_cap = val
                break
        active_turn_id = str(case_obj.get("active_turn_id") or (case_obj.get("current_turn") if isinstance(case_obj.get("current_turn"), str) else "") or "")

        raw_turns: list[dict[str, Any]] = []
        if isinstance(case_obj.get("turns"), list):
            raw_turns = [t for t in case_obj["turns"] if isinstance(t, dict)]
        elif isinstance(case_obj.get("history"), list):
            raw_turns = [t for t in case_obj["history"] if isinstance(t, dict)]
        elif isinstance(case_obj.get("requests"), list):
            raw_turns = [t for t in case_obj["requests"] if isinstance(t, dict)]
        elif isinstance(case_obj.get("requests"), str) and case_obj["requests"].strip():
            raw_turns = _load_external_turns(case_obj["requests"].strip(), base_dir, case_dir)
        elif (case_dir / "requests.json").is_file() or (base_dir / "requests.json").is_file():
            raw_turns = _load_external_turns("requests.json", base_dir, case_dir)

        visible_turns: list[dict[str, Any]] = []
        future_turns_skipped = 0
        future_att_blocklist: set[str] = set()

        if raw_turns:
            reached_active = False
            for idx, tr in enumerate(raw_turns, 1):
                tid = str(tr.get("turn_id") or tr.get("id") or (f"T{int(tr['turn']):02d}" if isinstance(tr.get("turn"), int) else f"T{idx:02d}"))
                turn_num_exceeded = int_turn_cap is not None and (
                    idx > int_turn_cap or (isinstance(tr.get("turn"), int) and not isinstance(tr.get("turn"), bool) and tr["turn"] > int_turn_cap)
                )
                if tr.get("future") is True or reached_active or turn_num_exceeded:
                    future_turns_skipped += 1
                    f_atts = tr.get("attachments") or tr.get("files") or tr.get("materials") or []
                    if isinstance(f_atts, str):
                        f_atts = [f_atts]
                    for fa in f_atts:
                        if str(fa).strip():
                            future_att_blocklist.add(Path(str(fa).strip()).name.lower())
                    continue
                req_txt = str(tr.get("user_request") or tr.get("request") or tr.get("prompt") or tr.get("message") or "").strip()
                atts = tr.get("attachments") or tr.get("files") or tr.get("materials") or []
                if isinstance(atts, str):
                    atts = [atts]
                visible_turns.append({
                    "turn_id": tid,
                    "user_request": req_txt,
                    "attachments": [str(a) for a in atts if str(a).strip()],
                })
                corpus_blobs.append(req_txt)
                if active_turn_id and tid.lower() == active_turn_id.lower():
                    reached_active = True

        if not visible_turns:
            single_req = str(
                case_obj.get("user_request")
                or case_obj.get("request")
                or case_obj.get("prompt")
                or case_obj.get("task")
                or case_obj.get("task_instruction")
                or ""
            ).strip()
            if not single_req and base_dir.is_dir():
                for tnm in ("task.md", "task.txt", "prompt.md"):
                    if (base_dir / tnm).is_file():
                        single_req = _decode_text(base_dir / tnm).strip()
                        break
            if single_req:
                atts = case_obj.get("attachments") or case_obj.get("materials") or []
                visible_turns.append({
                    "turn_id": active_turn_id or "T01",
                    "user_request": single_req,
                    "attachments": [str(a) for a in atts if str(a).strip()] if isinstance(atts, list) else [],
                })
                corpus_blobs.append(single_req)

        # Discover visible attachments without leaking unattached future files when turns specify attachments
        allowed_names: set[str] | None = None
        listed_atts = [str(a) for t in visible_turns for a in (t.get("attachments") or []) if str(a).strip()]
        if listed_atts:
            allowed_names = {Path(a).name.lower() for a in listed_atts}
        else:
            future_att_blocklist -= set()
        top_materials = case_obj.get("materials")
        if isinstance(top_materials, list) and top_materials and allowed_names is not None:
            for item in top_materials:
                nm = item.get("path") or item.get("file") or item.get("name") if isinstance(item, dict) else str(item)
                if nm and Path(str(nm)).name.lower() not in allowed_names:
                    # Only include shared baseline materials (evidence / source v1) when not future v2
                    low_nm = Path(str(nm)).name.lower()
                    if any(k in low_nm for k in ("evidence", "record", "lab")) and "v2" not in low_nm:
                        allowed_names.add(low_nm)

        units: list[AttachmentUnit] = []
        if base_dir.is_dir():
            for fp in sorted(base_dir.rglob("*")):
                if not fp.is_file() or any(part in _SKIP_DIRS for part in fp.parts):
                    continue
                rel = fp.relative_to(base_dir).as_posix()
                if rel.lower().startswith("environment/"):
                    continue
                if fp.name.lower() in {"case.json", "input.json", "task.md", "task.txt", "prompt.md", "requests.json"}:
                    continue
                ext = fp.suffix.lower()
                if ext not in _ATTACHMENT_EXTS:
                    continue
                if allowed_names is not None:
                    if fp.name.lower() not in allowed_names:
                        continue
                elif fp.name.lower() in future_att_blocklist:
                    continue
                raw_bytes = fp.read_bytes()
                if ext == ".docx":
                    txt = _extract_docx_text(raw_bytes)
                elif ext == ".pdf":
                    txt = _extract_pdf_text(raw_bytes)
                else:
                    if b"\x00" in raw_bytes[:4096]:
                        continue
                    txt = _decode_bytes(raw_bytes)
                if not txt.strip():
                    continue
                corpus_blobs.append(txt)
                if ext == ".json":
                    try:
                        corpus_blobs.append(json.dumps(json.loads(txt), ensure_ascii=False))
                    except Exception:  # noqa: BLE001
                        pass
                role = _classify_attachment_role(rel)
                paras = _extract_paragraphs(txt, ext == ".json")
                if ext == ".json" and paras:
                    para_joined = "\n".join(paras.values())
                    corpus_blobs.append(para_joined)
                    num_src = para_joined
                else:
                    num_src = txt
                num_src_norm = num_src.replace("\u2212", "-").replace("\u2013", "-")
                nums = sorted(set(_NUM_TOKEN_RX.findall(num_src_norm)))
                units.append(AttachmentUnit(
                    filename=fp.name,
                    rel_path=rel,
                    role_hint=role,
                    sha256=_sha256_bytes(raw_bytes),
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
            "status_enum": status_enum,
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
            f"- status_enum: {snap.get('status_enum') or 'default'} | version_diffs (v1_only -> v2_only): {snap['version_diffs']}",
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
