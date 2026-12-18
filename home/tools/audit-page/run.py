#!/usr/bin/env python3
"""Render a public audit page from a work folder, only when its hashes verify.

    python3 run.py <folder>

Run from state/box/tools/audit-page/. Reads state/home/work/<folder>/:
summary.json (title, region, editions, planned_total,
withdrawn_or_vanished, added, method, files) and a *.sha256 manifest
with "<hash>  <name>" lines. Recomputes the sha256 of every listed
file; only when every hash matches the manifest does it write
state/home/work/audit-page/<folder>.md. A mismatched number is never
published: exit 3 renders nothing.

Exit codes: 0 rendered; 2 bad folder or summary.json missing/invalid;
3 hash mismatch or a listed file/manifest missing; 4 page unwritable.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path

FIELDS = ("title", "region", "editions", "planned_total",
          "withdrawn_or_vanished", "added", "method", "files")
COUNTS = ("planned_total", "withdrawn_or_vanished", "added")


def work_root() -> Path:
    configured = os.environ.get("AUDIT_PAGE_WORK_ROOT")
    if configured:
        return Path(configured)
    # cwd is state/box/tools/audit-page/ -> state/home/work/
    return (Path.cwd() / ".." / ".." / "home" / "work").resolve()


def fail(code: int, payload: dict) -> int:
    print(json.dumps(payload))
    return code


def load_summary(folder_dir: Path):
    path = folder_dir / "summary.json"
    if not path.is_file():
        return None, {"missing": list(FIELDS)}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        return None, {"error": f"summary.json: {exc}"}
    if not isinstance(data, dict):
        return None, {"error": "summary.json is not an object"}
    bad = []
    for field in FIELDS:
        if field not in data:
            bad.append(field)
    for field in ("title", "region", "method"):
        if field in data and not isinstance(data[field], str):
            bad.append(field)
    if "editions" in data and not (
            isinstance(data["editions"], list) and len(data["editions"]) == 2
            and all(isinstance(e, str) for e in data["editions"])):
        bad.append("editions")
    for field in COUNTS:
        # bool is an int subclass; a JSON true is not a count.
        if field in data and (isinstance(data[field], bool)
                              or not isinstance(data[field], int)):
            bad.append(field)
    if "files" in data and not (
            isinstance(data["files"], list)
            and all(isinstance(f, str) and f and "/" not in f and ".." not in f
                    for f in data["files"])):
        bad.append("files")
    if bad:
        return None, {"missing": sorted(set(bad))}
    if data["planned_total"] == 0 or \
            data["withdrawn_or_vanished"] > data["planned_total"] or \
            data["withdrawn_or_vanished"] < 0 or data["added"] < 0:
        return None, {"error": "counts"}
    return data, None


def read_manifest(folder_dir: Path):
    manifests = sorted(folder_dir.glob("*.sha256"))
    if not manifests:
        return None
    entries = {}
    for manifest in manifests:
        for line in manifest.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            parts = line.split(None, 1)
            if len(parts) == 2:
                entries[parts[1].strip().lstrip("*")] = parts[0].strip().lower()
    return entries


def render(summary: dict, hashes: dict) -> str:
    share = summary["withdrawn_or_vanished"] / summary["planned_total"] * 100
    lines = [
        f"# {summary['title']}",
        "",
        f"Region: {summary['region']}",
        "",
        f"Editions: {summary['editions'][0]} -> {summary['editions'][1]}",
        "",
        f"Planned generators: {summary['planned_total']}. "
        f"Withdrawn or vanished: {summary['withdrawn_or_vanished']} "
        f"({share:.2f}%). Added: {summary['added']}.",
        "",
        "## Method",
        "",
        summary["method"],
        "",
        "## Files",
        "",
        "| File | sha256 |",
        "|---|---|",
    ]
    for name in summary["files"]:
        lines.append(f"| {name} | `{hashes[name]}` |")
    lines.append("")
    return "\n".join(lines)


def main(argv) -> int:
    if len(argv) != 2 or not argv[1] or "/" in argv[1] or ".." in argv[1]:
        return fail(2, {"error": "bad folder"})
    folder = argv[1]
    root = work_root()
    folder_dir = root / folder
    if not folder_dir.is_dir():
        return fail(2, {"error": "bad folder"})
    summary, problem = load_summary(folder_dir)
    if problem is not None:
        return fail(2, problem)
    manifest = read_manifest(folder_dir)
    if manifest is None:
        return fail(3, {"mismatch": ["<no manifest>"]})
    hashes = {}
    mismatch = []
    for name in summary["files"]:
        path = folder_dir / name
        if not path.is_file() or name not in manifest:
            mismatch.append(name)
            continue
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        hashes[name] = digest
        if digest != manifest[name]:
            mismatch.append(name)
    if mismatch:
        return fail(3, {"mismatch": mismatch})
    page_rel = f"state/home/work/audit-page/{folder}.md"
    page_path = root / "audit-page" / f"{folder}.md"
    try:
        page_path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=page_path.parent, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(render(summary, hashes))
            os.replace(tmp, page_path)
        except OSError:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
    except OSError as exc:
        return fail(4, {"error": f"cannot write page: {exc}"})
    share = summary["withdrawn_or_vanished"] / summary["planned_total"] * 100
    print(json.dumps({"folder": folder, "page": page_rel,
                      "files_checked": len(summary["files"]),
                      "share_pct": f"{share:.2f}"}))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
