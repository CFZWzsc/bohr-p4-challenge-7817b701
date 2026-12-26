"""Multi-format turn-bounded corpus loader and v1->v2 diff extractor."""
from __future__ import annotations

import contextlib
import difflib
import hashlib
import io
import json
import logging
import re
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from .protocol import (
    DocItem,
    DocRole,
    INLINE_QUOTE_PATTERNS,
    NUMBER_TOKEN_RX,
    QuoteSpan,
    SECTION_TAG_RX,
    SessionBundle,
    VersionDelta,
)

IGNORED_SUBDIRS = frozenset({"__pycache__", ".git", ".venv", "venv", "node_modules", ".mypy_cache"})
READABLE_SUFFIXES = frozenset({".txt", ".md", ".json", ".csv", ".tsv", ".docx", ".pdf"})
META_FILENAMES = frozenset({"case.json", "input.json", "requests.json", "readme.md"})
PACKAGE_ROOT = Path(__file__).resolve().parent.parent
ABBREV_ENDINGS = ("e.g.", "i.e.", "et al.", "fig.", "no.", "vs.", "a.u.", "dr.", "mr.", "eq.")


def decode_utf_safe(payload: bytes) -> str:
    for codec in ("utf-8-sig", "utf-8", "gb18030", "latin-1"):
        try:
            return payload.decode(codec)
        except UnicodeDecodeError:
            continue
    return payload.decode("utf-8", errors="replace")


def collapse_spaces(value: str) -> str:
    return " ".join(str(value or "").split())


def within_root(candidate: Path, anchor: Path) -> bool:
    try:
        candidate.resolve().relative_to(anchor.resolve())
        return True
    except ValueError:
        return False


def segment_clauses(text: str) -> tuple[str, ...]:
    """Decimal- and abbreviation-safe Chinese/English sentence segmenter."""
    compact = collapse_spaces(text)
    if not compact:
        return ()

    def _yield_sentences(src: str) -> Iterator[str]:
        start = 0
        total = len(src)
        for idx, ch in enumerate(src):
            if ch in "。！？!?":
                piece = src[start : idx + 1].strip()
                if piece:
                    yield piece
                start = idx + 1
            elif ch == ".":
                prev_ch = src[idx - 1] if idx > 0 else ""
                next_ch = src[idx + 1] if idx + 1 < total else ""
                decimal_dot = prev_ch.isdigit() and next_ch.isdigit()
                tail_low = src[max(start, idx - 6) : idx + 1].lower()
                abbrev_dot = any(tail_low.endswith(ab) for ab in ABBREV_ENDINGS)
                if not decimal_dot and not abbrev_dot and (next_ch == "" or next_ch.isspace()):
                    piece = src[start : idx + 1].strip()
                    if piece:
                        yield piece
                    start = idx + 1
        rem = src[start:].strip()
        if rem:
            yield rem

    return tuple(_yield_sentences(compact))


def harvest_inline_quotes(text: str) -> tuple[QuoteSpan, ...]:
    found: list[QuoteSpan] = []
    seen: set[str] = set()
    for delim, rx in INLINE_QUOTE_PATTERNS:
        for m in rx.finditer(text):
            inner = m.group(1).strip()
            if inner and inner not in seen:
                seen.add(inner)
                found.append(QuoteSpan(delimiter=delim, inner=inner, raw=m.group(0)))
    return tuple(found)


def _extract_docx_bytes(raw: bytes) -> str:
    try:
        import docx  # type: ignore  # optional acceleration

        doc = docx.Document(io.BytesIO(raw))
        paras = [p.text.strip() for p in doc.paragraphs if p.text and p.text.strip()]
        if paras:
            return "\n\n".join(paras)
    except ImportError:
        pass
    except Exception:
        pass

    try:
        w_ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
        with zipfile.ZipFile(io.BytesIO(raw), "r") as archive:
            xml_bytes = archive.read("word/document.xml")
        try:
            from lxml import etree as lxml_et  # type: ignore

            tree = lxml_et.fromstring(xml_bytes)
        except ImportError:
            tree = ET.fromstring(xml_bytes)
        chunks = [
            "".join(node.text or "" for node in p.findall(f".//{w_ns}t")).strip()
            for p in tree.findall(f".//{w_ns}p")
        ]
        return "\n\n".join(c for c in chunks if c)
    except Exception:
        return ""


def _extract_pdf_bytes(raw: bytes) -> str:
    try:
        import fitz  # type: ignore

        with contextlib.redirect_stderr(io.StringIO()):
            pdf = fitz.open(stream=raw, filetype="pdf")
            try:
                pages = [(pg.get_text("text") or "").strip() for pg in pdf]
            finally:
                pdf.close()
        joined = "\n\n".join(p for p in pages if p)
        if joined:
            return joined
    except ImportError:
        pass
    except Exception:
        pass

    try:
        import pypdf  # type: ignore

        logging.getLogger("pypdf").setLevel(logging.CRITICAL)
        with contextlib.redirect_stderr(io.StringIO()):
            reader = pypdf.PdfReader(io.BytesIO(raw), strict=False)
            pages = [(pg.extract_text() or "").strip() for pg in reader.pages]
        return "\n\n".join(p for p in pages if p)
    except ImportError:
        return ""
    except Exception:
        return ""


def infer_doc_role(filename: str) -> DocRole:
    low = filename.lower()
    match low:
        case s if any(tok in s for tok in ("evidence", "record", "lab_")):
            return DocRole.EVIDENCE
        case s if any(tok in s for tok in ("coauthor", "reviewer", "remark", "quote", "comment", "note")):
            return DocRole.THIRD_PARTY_QUOTE
        case s if any(tok in s for tok in ("v2", "editor-source", "rev_", "updated")):
            return DocRole.VERSION_V2
        case s if any(tok in s for tok in ("source", "draft", "document", "manuscript", "orig_")):
            return DocRole.VERSION_V1
        case s if any(tok in s for tok in ("output-requirements", "task-instruction")) or low == "task.md":
            return DocRole.SPEC_NOTE
        case _:
            return DocRole.GENERAL


def _sections_from_json(parsed: Any) -> list[tuple[str, str]]:
    items: list[tuple[str, str]] = []
    if not isinstance(parsed, dict):
        return items
    for key, val in parsed.items():
        if isinstance(val, str) and re.fullmatch(r"P0?\d+", str(key).strip(), re.I):
            items.append((str(key).strip().upper(), val.strip()))
    for container_key in ("paragraphs", "sections", "segments", "items", "content"):
        sub = parsed.get(container_key)
        match sub:
            case list() as seq:
                for idx, entry in enumerate(seq, 1):
                    if isinstance(entry, dict):
                        pid = str(
                            entry.get("id") or entry.get("paragraph_id") or entry.get("label") or f"P{idx:02d}"
                        ).strip().upper()
                        txt = entry.get("text") or entry.get("content") or entry.get("body") or ""
                        if isinstance(txt, str) and txt.strip():
                            items.append((pid, txt.strip()))
                    elif isinstance(entry, str) and entry.strip():
                        items.append((f"P{idx:02d}", entry.strip()))
            case dict() as mapping:
                for k, v in mapping.items():
                    if isinstance(v, str) and v.strip():
                        items.append((str(k).strip().upper(), v.strip()))
            case _:
                pass
    return items


def _sections_from_prose(raw_text: str) -> list[tuple[str, str]]:
    blocks = [blk.strip() for blk in re.split(r"\n\s*\n+", raw_text) if blk.strip()]
    if len(blocks) == 1 and "\n" in blocks[0]:
        lines = [ln.strip() for ln in blocks[0].splitlines() if ln.strip()]
        if any(SECTION_TAG_RX.match(ln) for ln in lines):
            blocks = lines
    out: list[tuple[str, str]] = []
    for idx, blk in enumerate(blocks, 1):
        hit = SECTION_TAG_RX.match(blk)
        if hit:
            out.append((hit.group(1).upper(), hit.group(2).strip()))
        else:
            out.append((f"P{idx:02d}", blk))
    return out


def load_doc_item(path: Path, anchor_dir: Path) -> DocItem | None:
    if not path.is_file():
        return None
    raw = path.read_bytes()
    digest_full = hashlib.sha256(raw).hexdigest()
    suffix = path.suffix.lower()
    parsed_json: Any = None

    match suffix:
        case ".docx":
            text = _extract_docx_bytes(raw)
        case ".pdf":
            text = _extract_pdf_bytes(raw)
        case _:
            if b"\x00" in raw[:4096]:
                return None
            text = decode_utf_safe(raw)
            if suffix == ".json" or text.lstrip().startswith(("{", "[")):
                try:
                    parsed_json = json.loads(text)
                except Exception:
                    parsed_json = None

    body = text.strip()
    if parsed_json is not None:
        sec_pairs = _sections_from_json(parsed_json)
        if sec_pairs:
            body = "\n\n".join(f"{pid}: {val}" for pid, val in sec_pairs)
    else:
        sec_pairs = _sections_from_prose(body)

    rel = (
        path.resolve().relative_to(anchor_dir.resolve()).as_posix()
        if anchor_dir.is_dir() and within_root(path, anchor_dir)
        else path.name
    )
    nums = tuple(sorted(set(NUMBER_TOKEN_RX.findall(body))))
    return DocItem(
        filename=path.name,
        rel_posix=rel,
        role=infer_doc_role(path.name),
        digest16=digest_full[:16],
        sha256=digest_full,
        body=body,
        sections=tuple(sec_pairs),
        clauses=segment_clauses(body),
        numeric_tokens=nums,
        inline_quotes=harvest_inline_quotes(body),
    )


def diff_version_pair(old_doc: DocItem, new_doc: DocItem) -> VersionDelta:
    old_nums = set(old_doc.numeric_tokens)
    new_nums = set(new_doc.numeric_tokens)
    old_map = old_doc.section_map()
    new_map = new_doc.section_map()
    changed: list[str] = []
    previews: list[tuple[str, tuple[str, ...]]] = []
    for pid in sorted(set(old_map) | set(new_map)):
        left, right = old_map.get(pid, ""), new_map.get(pid, "")
        if left != right:
            changed.append(pid)
            udiff = tuple(
                difflib.unified_diff(
                    left.splitlines(),
                    right.splitlines(),
                    fromfile=f"{old_doc.filename}:{pid}",
                    tofile=f"{new_doc.filename}:{pid}",
                    lineterm="",
                )
            )[:12]
            previews.append((pid, udiff))
    return VersionDelta(
        from_file=old_doc.filename,
        to_file=new_doc.filename,
        retired_numbers=tuple(sorted(old_nums - new_nums)),
        introduced_numbers=tuple(sorted(new_nums - old_nums)),
        altered_sections=tuple(changed),
        diff_preview=tuple(previews),
    )


def read_json_silent(path: Path) -> Any:
    if not path.is_file():
        return None
    try:
        return json.loads(decode_utf_safe(path.read_bytes()))
    except Exception:
        return None


def parse_contract_schema(case_obj: dict[str, Any]) -> tuple[tuple[str, str], ...]:
    raw_oc = case_obj.get("output_contract")
    match raw_oc:
        case dict() as oc:
            props = oc.get("properties")
            if isinstance(props, dict):
                return tuple(
                    (str(k), str(v.get("type", "string") if isinstance(v, dict) else v))
                    for k, v in props.items()
                )
            skip = {"type", "required", "description", "additionalProperties"}
            return tuple(
                (str(k), str(v.get("type", "string") if isinstance(v, dict) else v))
                for k, v in oc.items()
                if k not in skip
            )
        case list() as seq:
            out: list[tuple[str, str]] = []
            for entry in seq:
                if isinstance(entry, str):
                    out.append((entry, "string"))
                elif isinstance(entry, dict):
                    nm = entry.get("name") or entry.get("key") or entry.get("field")
                    if nm:
                        out.append((str(nm), str(entry.get("type") or "string")))
            return tuple(out)
        case _:
            return ()


def _discover_case_payload(input_spec: Path) -> tuple[Path | None, Path, dict[str, Any], str | None]:
    if input_spec.is_file():
        hint_file, base_dir = input_spec, input_spec.parent
    else:
        base_dir = input_spec
        cand_case = base_dir / "case.json"
        hint_file = cand_case if cand_case.is_file() else (base_dir / "input.json")

    loaded = read_json_silent(hint_file) if hint_file.is_file() else None
    err: str | None = None
    if hint_file.is_file() and not isinstance(loaded, dict):
        err = "invalid_case_json"
        loaded = None

    case_dict: dict[str, Any] = dict(loaded) if isinstance(loaded, dict) else {}
    resolved_file: Path | None = hint_file.resolve() if hint_file.is_file() else None

    payload_keys = ("materials", "attachments", "turns", "requests", "request", "prompt", "task", "task_instruction")
    if not any(case_dict.get(k) for k in payload_keys) and base_dir.is_dir():
        want_id = str(case_dict.get("case_id") or case_dict.get("id") or "").strip().lower()
        discovered: list[tuple[Path, dict[str, Any]]] = []
        for cand in sorted(base_dir.rglob("input.json")):
            if any(pt in IGNORED_SUBDIRS for pt in cand.parts) or within_root(cand, PACKAGE_ROOT):
                continue
            obj = read_json_silent(cand)
            if isinstance(obj, dict) and any(obj.get(k) for k in ("materials", "requests", "task", "turns")):
                discovered.append((cand.resolve(), obj))
                if len(discovered) >= 12:
                    break
        picked = next(
            (item for item in discovered if want_id and str(item[1].get("case_id") or "").strip().lower() == want_id),
            discovered[0] if len(discovered) == 1 or (not case_dict and discovered) else None,
        )
        if picked is not None:
            merged = dict(picked[1])
            for keep_key in ("output_contract", "case_id", "current_turn", "turn", "request", "prompt", "attachments"):
                if case_dict.get(keep_key) not in (None, "") and not merged.get(keep_key):
                    merged[keep_key] = case_dict[keep_key]
            case_dict = merged
            resolved_file = picked[0]

    if not case_dict and resolved_file is None and err is None:
        err = "missing_case_input"
    return resolved_file, base_dir, case_dict, err


def _slice_visible_turns(
    case_obj: dict[str, Any],
    case_file: Path | None,
    base_dir: Path,
    turn_cap: int | None,
) -> tuple[dict[str, Any], ...]:
    """Expose strictly turns[0:cap] with zero future-turn visibility."""
    raw_list: list[dict[str, Any]] = []
    if isinstance(case_obj.get("turns"), list):
        raw_list = [row for row in case_obj["turns"] if isinstance(row, dict)]
    elif isinstance(case_obj.get("requests"), list):
        raw_list = [row for row in case_obj["requests"] if isinstance(row, dict)]
    elif isinstance(case_obj.get("requests"), str):
        anchor = case_file.parent if case_file else base_dir
        rel_req = case_obj["requests"]
        for cand in (anchor / rel_req, base_dir / rel_req, base_dir / Path(rel_req).name):
            if cand.is_file():
                req_data = read_json_silent(cand)
                if isinstance(req_data, list):
                    raw_list = [row for row in req_data if isinstance(row, dict)]
                elif isinstance(req_data, dict):
                    for list_key in ("turns", "requests", "items"):
                        if isinstance(req_data.get(list_key), list):
                            raw_list = [row for row in req_data[list_key] if isinstance(row, dict)]
                            break
                break

    if not raw_list:
        inline_req = str(
            case_obj.get("request")
            or case_obj.get("task_instruction")
            or case_obj.get("prompt")
            or case_obj.get("user_request")
            or case_obj.get("task")
            or ""
        ).strip()
        if inline_req:
            return ({"turn": 1, "request": inline_req, "attachments": case_obj.get("attachments") or []},)
        return ()

    active = turn_cap
    if active is None:
        for k in ("current_turn", "turn", "active_turn"):
            val = case_obj.get(k)
            if isinstance(val, int) and val >= 1:
                active = val
                break
    bound = len(raw_list) if active is None else max(1, min(int(active), len(raw_list)))
    return tuple(raw_list[:bound])


def load_session_bundle(input_arg: str | Path, turn_cap: int | None = None) -> SessionBundle:
    input_spec = Path(str(input_arg or "/input"))
    case_file, base_dir, case_obj, case_err = _discover_case_payload(input_spec)
    case_id = str(case_obj.get("case_id") or case_obj.get("id") or "unknown")
    contract_schema = parse_contract_schema(case_obj)
    visible_turns = _slice_visible_turns(case_obj, case_file, base_dir, turn_cap)

    anchor = case_file.parent if case_file else base_dir
    declared: list[str] = [
        item.strip()
        for t in visible_turns
        for item in (t.get("attachments") or t.get("files") or [])
        if isinstance(item, str) and item.strip()
    ]
    if not declared and isinstance(case_obj.get("materials"), list):
        for mat in case_obj["materials"]:
            ref = mat.get("path") or mat.get("filename") if isinstance(mat, dict) else (mat if isinstance(mat, str) else "")
            if ref and "requests.json" not in ref.lower():
                declared.append(ref.strip())

    docs: list[DocItem] = []
    warnings: list[str] = []
    seen_paths: set[Path] = set()

    def _ingest(fp: Path) -> None:
        rp = fp.resolve()
        if rp in seen_paths or not rp.is_file() or rp.name.lower() in META_FILENAMES:
            return
        seen_paths.add(rp)
        item = load_doc_item(rp, base_dir)
        if item is not None:
            docs.append(item)

    for rel in declared:
        candidates = (
            anchor / rel,
            base_dir / rel,
            anchor / "materials" / Path(rel).name,
            base_dir / "materials" / Path(rel).name,
            base_dir / Path(rel).name,
        )
        hit = next((c for c in candidates if c.is_file()), None)
        if hit is not None:
            _ingest(hit)
        else:
            warnings.append(f"attachment_not_found:{Path(rel).name}")

    if not docs and base_dir.is_dir():
        for fp in sorted(base_dir.rglob("*")):
            if (
                fp.is_file()
                and not any(pt in IGNORED_SUBDIRS for pt in fp.parts)
                and not within_root(fp, PACKAGE_ROOT)
                and fp.suffix.lower() in READABLE_SUFFIXES
            ):
                _ingest(fp)

    v1_docs = [d for d in docs if d.role is DocRole.VERSION_V1]
    v2_docs = [d for d in docs if d.role is DocRole.VERSION_V2]
    deltas = tuple(diff_version_pair(old_d, new_d) for old_d in v1_docs for new_d in v2_docs)

    missing_input = (not visible_turns and not docs) or (case_err in ("missing_case_input", "invalid_case_json") and not docs)
    return SessionBundle(
        case_id=case_id,
        turns=visible_turns,
        future_turns_read=0,
        documents=tuple(docs),
        deltas=deltas,
        contract_schema=contract_schema,
        warnings=tuple(warnings),
        case_error=case_err,
        missing_input=missing_input,
    )
