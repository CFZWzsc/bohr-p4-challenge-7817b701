#!/usr/bin/env python3
"""Safe 3-state smoke adapter for Boundary Guard (challenge-7817b701 variants/ppg_champ)."""
from __future__ import annotations

import sys
from pathlib import Path

_CHAMP_ROOT = Path(__file__).resolve().parent.parent
if str(_CHAMP_ROOT) not in sys.path:
    sys.path.insert(0, str(_CHAMP_ROOT))

from bin.guard_cli import cmd_prepare, main as guard_cli_main  # noqa: E402


def invoke_boundary_guard(argv: list[str] | None = None) -> int:
    tokens = list(sys.argv[1:] if argv is None else argv)
    if tokens and tokens[0] in {"prepare", "verify", "--selftest"}:
        return guard_cli_main(tokens)
    in_dir = Path("/input")
    out_dir = Path("/app/output")
    work_dir: Path | None = None
    idx = 0
    while idx < len(tokens):
        flag = tokens[idx]
        if flag in {"--input", "--case"} and idx + 1 < len(tokens):
            in_dir = Path(tokens[idx + 1])
            idx += 2
        elif flag in {"--output", "--out"} and idx + 1 < len(tokens):
            out_dir = Path(tokens[idx + 1])
            idx += 2
        elif flag == "--work" and idx + 1 < len(tokens):
            work_dir = Path(tokens[idx + 1])
            idx += 2
        else:
            idx += 1
    if out_dir.suffix.lower() == ".json":
        out_dir = out_dir.parent
    return cmd_prepare(in_dir, work_dir or (out_dir / "_work"), out_dir)


if __name__ == "__main__":
    raise SystemExit(invoke_boundary_guard())
