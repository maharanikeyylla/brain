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

The hash gate proves the listed files match the manifest; it does not
prove the summary's figures derive from those files. The caller who
produces summary.json and the reviewer who publishes the page
establish that relationship, and the rendered page says so. A
successful run prints the page's sha256 so the mind can confirm the
file it picks up is the page this run wrote.

Exit codes: 0 rendered; 2 bad folder or summary.json missing/invalid;
3 hash mismatch or a listed file/manifest missing; 4 page unwritable.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
from pathlib import Path

FIELDS = ("title", "region", "editions", "planned_total",
          "withdrawn_or_vanished", "added", "method", "files")
COUNTS = ("planned_total", "withdrawn_or_vanished", "added")


def work_root() -> Path:
    configured = os.environ.get("AUDIT_PAGE_WORK_ROOT")
    if configured:
        return Path(configured)
    # cwd is state/box/tools/audit-page/ -> state/home/work/
    return (Path.cwd() / ".." / ".." / ".." / "home" / "work").resolve()


def fail(code: int, payload: dict) -> int:
    print(json.dumps(payload))
    return code


def _encodable(value) -> bool:
    """Whether a summary string can be written as UTF-8.

    JSON accepts lone surrogates ("\\ud800") as strings, and
    rendering one would only fail at the page write — an
    unhandled UnicodeEncodeError, exit 1, temp file left
    behind. A string that cannot be encoded is invalid
    input, rejected with the other bad fields."""
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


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
        if field in data and not (isinstance(data[field], str)
                                  and _encodable(data[field])):
            bad.append(field)
    if "editions" in data and not (
            isinstance(data["editions"], list) and len(data["editions"]) == 2
            and all(isinstance(e, str) and _encodable(e)
                    for e in data["editions"])):
        bad.append("editions")
    for field in COUNTS:
        # bool is an int subclass; a JSON true is not a count.
        if field in data and (isinstance(data[field], bool)
                              or not isinstance(data[field], int)):
            bad.append(field)
    if "files" in data and not (
            isinstance(data["files"], list)
            and all(isinstance(f, str) and f and _encodable(f)
                    and "/" not in f and ".." not in f
                    for f in data["files"])
            # An empty list would pass the hash gate vacuously, and a
            # duplicate would overstate how many files were checked.
            and len(data["files"]) >= 1
            and len(set(data["files"])) == len(data["files"])):
        bad.append("files")
    if bad:
        return None, {"missing": sorted(set(bad))}
    if data["planned_total"] == 0 or \
            data["withdrawn_or_vanished"] > data["planned_total"] or \
            data["withdrawn_or_vanished"] < 0 or data["added"] < 0:
        return None, {"error": "counts"}
    return data, None


def _manifest_entry(line: str):
    """One "<hash>  <name>" or "<hash> *<name>" line -> (name, hash).

    The separator is a single space plus a one-character mode marker
    (a second space for text, "*" for binary). Consume exactly that
    marker so a filename's own leading space or "*" survives intact.
    """
    i = 0
    while i < len(line) and not line[i].isspace():
        i += 1
    if i == 0 or i >= len(line):
        return None
    name = line[i + 1:]
    if name[:1] in (" ", "*"):
        name = name[1:]
    if not name:
        return None
    return name, line[:i].lower()


def read_manifest(folder_dir: Path):
    """(entries, unreadable): entries maps name -> hash (None when two
    manifests disagree on that name, so it can never match); unreadable
    is the name of a manifest that could not be read, else None. With
    no manifest at all, entries is None."""
    manifests = sorted(folder_dir.glob("*.sha256"))
    if not manifests:
        return None, None
    entries = {}
    for manifest in manifests:
        try:
            text = manifest.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return None, manifest.name
        for line in text.splitlines():
            if not line.strip():
                continue
            entry = _manifest_entry(line)
            if entry is None:
                continue
            name, digest = entry
            if name in entries and entries[name] != digest:
                entries[name] = None
            else:
                entries[name] = digest
    return entries, None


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
    lines += [
        "",
        "The figures above come from the audit summary supplied by its "
        "producer. The hashes verify that the files listed here match "
        "the manifest; they do not by themselves prove the figures "
        "derive from those files. Whoever publishes this page checks "
        "the figures against the source data.",
        "",
    ]
    return "\n".join(lines)


def main(argv) -> int:
    if len(argv) != 2 or not argv[1] or "/" in argv[1] or ".." in argv[1]:
        return fail(2, {"error": "bad folder"})
    folder = argv[1]
    # A self-referential symlink or an unencodable
    # name makes resolve() raise instead of
    # returning a path: that is a bad folder, not a
    # traceback, so resolution failure takes the
    # same exit as a folder that fails confinement.
    try:
        root = work_root().resolve()
        # The folder name carries no separator, but a
        # symlinked folder can still point outside the
        # work root: resolve first and confine the
        # result to the root it was named under.
        folder_dir = (root / folder).resolve()
    except (RuntimeError, ValueError, OSError):
        return fail(2, {"error": "bad folder"})
    if not folder_dir.is_relative_to(root) or not folder_dir.is_dir():
        return fail(2, {"error": "bad folder"})
    summary, problem = load_summary(folder_dir)
    if problem is not None:
        return fail(2, problem)
    manifest, unreadable = read_manifest(folder_dir)
    if unreadable is not None:
        return fail(3, {"mismatch": [f"<unreadable manifest: {unreadable}>"]})
    if manifest is None:
        return fail(3, {"mismatch": ["<no manifest>"]})
    hashes = {}
    mismatch = []
    for name in summary["files"]:
        # A listed name is plain, but the file behind
        # it can be a symlink out of the folder: the
        # hash gate vouches only for files the folder
        # itself holds, so a target outside it is a
        # mismatch, while a symlink that stays inside
        # still verifies. A name whose resolution
        # fails outright (a link loop, an unencodable
        # name) is likewise a file the gate cannot
        # vouch for: a mismatch, not a traceback.
        try:
            path = (folder_dir / name).resolve()
        except (RuntimeError, ValueError, OSError):
            mismatch.append(name)
            continue
        if not path.is_relative_to(folder_dir):
            mismatch.append(name)
            continue
        if not path.is_file() or name not in manifest:
            mismatch.append(name)
            continue
        try:
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
        except OSError:
            mismatch.append(name)
            continue
        hashes[name] = digest
        if digest != manifest[name]:
            mismatch.append(name)
    if mismatch:
        return fail(3, {"mismatch": mismatch})
    page_text = render(summary, hashes)
    # Encode before any temp file exists: summary
    # validation already rejects unencodable strings,
    # and this guard keeps rejected input from ever
    # reaching the write path if a rendered string
    # slips past it.
    try:
        page_bytes = page_text.encode("utf-8")
    except UnicodeEncodeError:
        return fail(2, {"error": "summary text is not UTF-8 encodable"})
    page_name = f"{folder}.md"
    page_path = root / "audit-page" / page_name
    try:
        page_path.parent.mkdir(parents=True, exist_ok=True)
        # The output folder itself can be a symlink
        # out of the work root: resolve it after
        # creating it and refuse to write through a
        # target the root does not hold.
        try:
            out_dir = page_path.parent.resolve()
        except (RuntimeError, ValueError, OSError):
            return fail(4, {"error": "cannot write page: output folder does not resolve"})
        if not out_dir.is_relative_to(root):
            return fail(4, {"error": "cannot write page: output folder escapes the work root"})
        # Bind the checked folder to a descriptor and
        # write through it, so swapping the pathname
        # for a symlink after the check cannot move
        # the page: the temp file is created, replaced
        # and cleaned up relative to the descriptor,
        # never through the pathname again.
        dir_fd = os.open(out_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            # The descriptor must name the folder the
            # check approved: compare its identity with
            # the resolved path, so a swap between the
            # resolve and the open is caught here.
            opened = os.fstat(dir_fd)
            checked = out_dir.stat()
            if (opened.st_dev, opened.st_ino) != (checked.st_dev, checked.st_ino):
                return fail(4, {"error": "cannot write page: output folder changed while opening"})
            tmp_name = None
            for _ in range(100):
                candidate = f".{folder}.{os.urandom(4).hex()}.tmp"
                try:
                    fd = os.open(candidate,
                                 os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW,
                                 0o600, dir_fd=dir_fd)
                except FileExistsError:
                    continue
                tmp_name = candidate
                break
            if tmp_name is None:
                return fail(4, {"error": "cannot write page: no free temp name"})
            try:
                with os.fdopen(fd, "wb") as fh:
                    fh.write(page_bytes)
                os.replace(tmp_name, page_name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
            except OSError:
                try:
                    os.unlink(tmp_name, dir_fd=dir_fd)
                except OSError:
                    pass
                raise
        finally:
            os.close(dir_fd)
    except OSError as exc:
        return fail(4, {"error": f"cannot write page: {exc}"})
    share = summary["withdrawn_or_vanished"] / summary["planned_total"] * 100
    print(json.dumps({"folder": folder, "page": str(out_dir / page_name),
                      "page_sha256": hashlib.sha256(page_bytes).hexdigest(),
                      "files_checked": len(summary["files"]),
                      "share_pct": f"{share:.2f}"}))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
