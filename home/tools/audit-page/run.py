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
import hmac
import json
import os
import stat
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


def _walk_to(folder_fd: int, stack) -> int:
    """Descriptor for the in-folder directory named by stack.

    Each component is stat-checked and opened relative to the
    descriptor before it, so the returned descriptor names the
    directory the components named when they were checked.
    """
    cur = os.dup(folder_fd)
    try:
        for part in stack:
            checked = os.stat(part, dir_fd=cur, follow_symlinks=False)
            if not stat.S_ISDIR(checked.st_mode):
                raise OSError("not a directory")
            nxt = os.open(part,
                          getattr(os, "O_PATH", os.O_RDONLY)
                          | os.O_DIRECTORY | os.O_NOFOLLOW,
                          dir_fd=cur)
            opened = os.fstat(nxt)
            if (opened.st_dev, opened.st_ino) != \
                    (checked.st_dev, checked.st_ino):
                os.close(nxt)
                raise OSError("folder changed while opening")
            os.close(cur)
            cur = nxt
        return cur
    except BaseException:
        os.close(cur)
        raise


def _resolve_link_target(folder_dir: Path, folder_fd: int,
                         lex_parts, target: str, hops: int):
    """(parts, hops): the in-folder components a link target names.

    Components are walked in order under the bound folder, the
    way the kernel resolves them: a ".." is applied only after
    the component before it has been confirmed to exist, so a
    target like "missing/../notes.txt" is the dangling link it
    is instead of the normalized path normpath() would invent.
    A move above the bound folder is refused. Nested links are
    resolved the same way, under the same hop budget.
    """
    if os.path.isabs(target):
        # Split by hand, not Path.parts: parts drops a
        # trailing "." and a trailing "/", and with them
        # the directory requirement they carry — a target
        # naming "real.txt/." would lose the "." and the
        # resolver would accept the regular file the
        # kernel refuses with ENOTDIR. The components
        # after the folder prefix are kept verbatim, as
        # the relative branch keeps them, so a regular
        # file followed by "." or "" is not the last
        # component and is refused below.
        fparts = [q for q in folder_dir.parts if q not in ("", "/")]
        segs = target.split("/")[1:]
        idx = 0
        for fpart in fparts:
            while idx < len(segs) and segs[idx] in ("", "."):
                idx += 1
            if idx >= len(segs) or segs[idx] != fpart:
                raise OSError("name escapes the folder")
            idx += 1
        stack = []
        rest = segs[idx:]
    else:
        stack = list(lex_parts)
        rest = target.split("/")
    cur = _walk_to(folder_fd, stack)
    try:
        i = 0
        while i < len(rest):
            part = rest[i]
            if part in ("", "."):
                i += 1
                continue
            if part == "..":
                if not stack:
                    raise OSError("name escapes the folder")
                stack.pop()
                os.close(cur)
                cur = _walk_to(folder_fd, stack)
                i += 1
                continue
            checked = os.stat(part, dir_fd=cur, follow_symlinks=False)
            last = i == len(rest) - 1
            if stat.S_ISLNK(checked.st_mode):
                hops += 1
                if hops > 40:
                    raise OSError("too many symlinks")
                nested = os.readlink(part, dir_fd=cur)
                sub, hops = _resolve_link_target(
                    folder_dir, folder_fd, stack, nested, hops)
                if last:
                    return sub, hops
                # The nested link named a directory the
                # remaining components continue from. An
                # empty sub is the bound folder itself (a
                # link to "."), a directory traversal can
                # continue from; _walk_to with no
                # components returns its descriptor. A
                # directory where a regular file is
                # required is still refused by the caller.
                os.close(cur)
                cur = _walk_to(folder_fd, sub)
                stack = sub
                i += 1
                continue
            if stat.S_ISDIR(checked.st_mode):
                if last:
                    return stack + [part], hops
                stack.append(part)
                os.close(cur)
                cur = _walk_to(folder_fd, stack)
                i += 1
                continue
            if not last:
                raise OSError("not a directory")
            return stack + [part], hops
        return stack, hops
    finally:
        os.close(cur)


def _open_in_folder(folder_dir: Path, folder_fd: int, name: str) -> int:
    """Open a regular file the folder itself holds, by descriptor.

    Every component is opened relative to the descriptor before
    it with O_NOFOLLOW, and its identity is checked against the
    stat taken just before the open, so a component swapped
    mid-walk fails instead of redirecting the read. A symlink
    is followed only when its target, resolved lexically from
    the folder component it sits in, stays inside the folder;
    the walk then restarts from the folder descriptor on the
    target's components. A symlink out of the folder, a name
    that is not a regular file, and a link loop all raise
    OSError. The returned descriptor is open O_NONBLOCK and
    already known regular, so reading it cannot block on a
    FIFO that raced the stat.
    """
    if Path(name).is_absolute():
        raise OSError("name escapes the folder")
    parts = [p for p in Path(name).parts if p not in ("", ".")]
    if not parts or ".." in parts:
        raise OSError("name escapes the folder")
    lex_parts = []
    hops = 0
    cur = os.dup(folder_fd)
    try:
        while parts:
            part = parts[0]
            checked = os.stat(part, dir_fd=cur, follow_symlinks=False)
            if stat.S_ISLNK(checked.st_mode):
                hops += 1
                if hops > 40:
                    raise OSError("too many symlinks")
                target = os.readlink(part, dir_fd=cur)
                # The link just read must still be the
                # link that was checked: a component
                # swapped between the stat and the
                # readlink fails instead of steering the
                # walk to a different folder.
                again = os.stat(part, dir_fd=cur, follow_symlinks=False)
                if not stat.S_ISLNK(again.st_mode) or \
                        (again.st_dev, again.st_ino) != \
                        (checked.st_dev, checked.st_ino):
                    raise OSError("alias changed while resolving")
                resolved, hops = _resolve_link_target(
                    folder_dir, folder_fd, lex_parts, target, hops)
                parts = resolved + parts[1:]
                if not parts:
                    raise OSError("not a regular file")
                os.close(cur)
                cur = os.dup(folder_fd)
                lex_parts = []
            elif stat.S_ISDIR(checked.st_mode):
                if len(parts) == 1:
                    raise OSError("not a regular file")
                # O_PATH where available: the descriptor is
                # only an anchor for the next component, and
                # anchoring needs search permission, not
                # read — a folder that can be entered but
                # not listed still reads its named files.
                nxt = os.open(part,
                              getattr(os, "O_PATH", os.O_RDONLY)
                              | os.O_DIRECTORY | os.O_NOFOLLOW,
                              dir_fd=cur)
                opened = os.fstat(nxt)
                if (opened.st_dev, opened.st_ino) != \
                        (checked.st_dev, checked.st_ino):
                    os.close(nxt)
                    raise OSError("folder changed while opening")
                os.close(cur)
                cur = nxt
                lex_parts.append(part)
                parts = parts[1:]
            elif stat.S_ISREG(checked.st_mode):
                if len(parts) > 1:
                    raise OSError("not a directory")
                fd = os.open(part,
                             os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                             dir_fd=cur)
                opened = os.fstat(fd)
                if not stat.S_ISREG(opened.st_mode) or \
                        (opened.st_dev, opened.st_ino) != \
                        (checked.st_dev, checked.st_ino):
                    os.close(fd)
                    raise OSError("file changed while opening")
                return fd
            else:
                raise OSError("not a regular file")
        raise OSError("not a regular file")
    finally:
        os.close(cur)


def _read_fd(fd: int) -> bytes:
    chunks = []
    while True:
        chunk = os.read(fd, 65536)
        if not chunk:
            return b"".join(chunks)
        chunks.append(chunk)


def _read_fd_limited(fd: int, limit: int = 1048576):
    """Read at most limit bytes; None when the file is larger.

    The bound is enforced while reading, so an oversized
    file is declined without first allocating its whole
    contents, and a truncated prefix is never mistaken
    for the complete record.
    """
    chunks = []
    total = 0
    while total <= limit:
        chunk = os.read(fd, min(65536, limit + 1 - total))
        if not chunk:
            return b"".join(chunks)
        chunks.append(chunk)
        total += len(chunk)
    return None


def _hash_fd(fd: int) -> str:
    """SHA-256 of a descriptor's bytes, streamed.

    The gate needs the digest, not the bytes: buffering a
    whole listed file would fail a large file the streaming
    hash verifies under the same memory limit.
    """
    digest = hashlib.sha256()
    while True:
        chunk = os.read(fd, 65536)
        if not chunk:
            return digest.hexdigest()
        digest.update(chunk)


def load_summary(folder_dir: Path, folder_fd: int, input_ids=None):
    # The summary is read through the folder descriptor, so a
    # summary.json swapped for a symlink out of the folder —
    # or metadata that cannot be read at all — is a bad
    # summary (exit 2), never a traceback and never figures
    # from a file the folder does not hold.
    try:
        fd = _open_in_folder(folder_dir, folder_fd, "summary.json")
    except FileNotFoundError:
        return None, {"missing": list(FIELDS)}
    except OSError as exc:
        return None, {"error": f"summary.json: {exc}"}
    if input_ids is not None:
        bound = os.fstat(fd)
        input_ids.add((bound.st_dev, bound.st_ino))
    try:
        raw = _read_fd(fd)
    except OSError as exc:
        return None, {"error": f"summary.json: {exc}"}
    finally:
        os.close(fd)
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        # ValueError covers JSONDecodeError and the integer
        # digit limit, and RecursionError a field nested past
        # the decoder's limit: both are invalid input
        # (exit 2), not a traceback.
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
                    # A NUL in a name would make the gate's
                    # stat raise ValueError, not OSError:
                    # reject it here as the bad summary it is.
                    and "\x00" not in f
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


def read_manifest(folder_dir: Path, folder_fd: int, input_ids=None):
    """(entries, unreadable): entries maps name -> hash (None when two
    manifests disagree on that name, so it can never match); unreadable
    is the name of a manifest that could not be read, else None. With
    no manifest at all, entries is None."""
    # Enumerate through the folder descriptor, the same
    # folder the manifests are read from: globbing the
    # pathname would take the names from whatever folder
    # the pathname names at that moment, which a swap can
    # make a different folder than the bound one.
    try:
        list_fd = os.open(".", os.O_RDONLY | os.O_DIRECTORY,
                          dir_fd=folder_fd)
        try:
            names = os.listdir(list_fd)
        finally:
            os.close(list_fd)
    except OSError:
        return None, "manifests"
    manifests = sorted(n for n in names if n.endswith(".sha256"))
    if not manifests:
        return None, None
    entries = {}
    for manifest_name in manifests:
        # Read through the folder descriptor: a manifest that
        # is a FIFO, a directory, or a symlink out of the
        # folder is unreadable (exit 3) — and the descriptor
        # open never blocks waiting for a FIFO writer.
        try:
            fd = _open_in_folder(folder_dir, folder_fd, manifest_name)
            if input_ids is not None:
                bound = os.fstat(fd)
                input_ids.add((bound.st_dev, bound.st_ino))
            try:
                text = _read_fd(fd).decode("utf-8")
            finally:
                os.close(fd)
        except (OSError, UnicodeDecodeError):
            return None, manifest_name
        # Split on newline only: str.splitlines() also breaks
        # on \x0b, \x0c, \x85 and the Unicode line separators,
        # all legal inside a filename. One trailing \r per
        # line is the CRLF case and comes off.
        for line in text.split("\n"):
            if line.endswith("\r"):
                line = line[:-1]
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
        # A "|" in a filename is legal and would split the
        # table cell, and a line break inside one would
        # split the row itself; escape both in the rendered
        # cell only — the hash lookup keeps the real name.
        display = name.replace("|", chr(92) + "|")
        for brk, shown in (("\r", chr(92) + "r"), ("\n", chr(92) + "n"),
                           ("\x85", chr(92) + "u0085"),
                           ("\u2028", chr(92) + "u2028"),
                           ("\u2029", chr(92) + "u2029")):
            display = display.replace(brk, shown)
        lines.append(f"| {display} | `{hashes[name]}` |")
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


def _open_dir_component(cur: int, part: str, flags: int,
                        expected=None) -> int:
    """Descriptor for one directory component under cur.

    The component is stat-checked without following links
    and opened relative to cur with O_NOFOLLOW, and the
    opened identity must match the checked one: a
    component swapped between the check and the open
    fails instead of redirecting the walk.
    """
    checked = os.stat(part, dir_fd=cur, follow_symlinks=False)
    if not stat.S_ISDIR(checked.st_mode):
        raise OSError("not a directory")
    nxt = os.open(part, flags | os.O_DIRECTORY | os.O_NOFOLLOW,
                  dir_fd=cur)
    opened = os.fstat(nxt)
    if (opened.st_dev, opened.st_ino) != \
            (checked.st_dev, checked.st_ino):
        os.close(nxt)
        raise OSError("folder changed while opening")
    if expected is not None and \
            (opened.st_dev, opened.st_ino) != expected:
        os.close(nxt)
        raise OSError("folder changed while opening")
    return nxt


def _open_root(root: Path) -> int:
    """Descriptor for the work root, walked from "/".

    Opening the resolved pathname directly would trust
    every intermediate component at open time: a
    component swapped for a symlink after the resolve
    redirects the open to a different tree. Walking
    component by component from the filesystem root
    descriptor binds the descriptor to the directory
    each component named when it was checked.
    """
    # O_PATH, not O_RDONLY: the descriptors only anchor
    # the next component, and anchoring needs search
    # permission, not read. Under the box jail the
    # ancestors of the work root carry no read grant, so
    # an O_RDONLY open of "/" is denied there and every
    # jailed run would fail before reading anything.
    anchor = getattr(os, "O_PATH", os.O_RDONLY)
    cur = os.open("/", anchor | os.O_DIRECTORY)
    try:
        for part in root.parts[1:]:
            nxt = _open_dir_component(cur, part, anchor)
            os.close(cur)
            cur = nxt
        return cur
    except BaseException:
        os.close(cur)
        raise


def _resolve_dir_alias(root: Path, root_fd: int, name: str):
    """Components under root_fd naming the directory name resolves to.

    The symlink chain is resolved component by component
    from the bound root descriptor, the way the kernel
    resolves it: each component is stat-checked through
    the descriptor before it, a ".." is applied only
    after the component before it has been confirmed to
    exist, nested links are followed through readlink
    under the same hop budget, and an absolute target is
    accepted only when it sits lexically under the root
    pathname — its remaining components are then walked
    from the bound root, never from the pathname. No
    pathname resolve() runs, so a root pathname swapped
    and restored mid-resolution cannot steer the walk
    into a replacement tree: every step names an entry
    of the bound root. The result names a directory
    (empty means the root itself); anything else raises
    OSError.
    """
    root_parts = [p for p in root.parts if p not in ("", "/")]
    stack = []
    ids = []
    pending = [name]
    hops = 0
    cur = _walk_to(root_fd, stack)
    try:
        while pending:
            part = pending.pop(0)
            if part in ("", "."):
                continue
            if part == "..":
                if not stack:
                    raise OSError("alias escapes the work root")
                stack.pop()
                ids.pop()
                os.close(cur)
                cur = _walk_to(root_fd, stack)
                continue
            checked = os.stat(part, dir_fd=cur, follow_symlinks=False)
            if stat.S_ISLNK(checked.st_mode):
                hops += 1
                if hops > 40:
                    raise OSError("too many symlinks")
                target = os.readlink(part, dir_fd=cur)
                # The link just read must still be the
                # link that was checked: a component
                # swapped between the stat and the
                # readlink fails instead of steering the
                # walk to a different folder.
                again = os.stat(part, dir_fd=cur, follow_symlinks=False)
                if not stat.S_ISLNK(again.st_mode) or \
                        (again.st_dev, again.st_ino) != \
                        (checked.st_dev, checked.st_ino):
                    raise OSError("alias changed while resolving")
                if os.path.isabs(target):
                    segs = target.split("/")[1:]
                    idx = 0
                    for root_part in root_parts:
                        while idx < len(segs) and segs[idx] in ("", "."):
                            idx += 1
                        if idx >= len(segs) or segs[idx] != root_part:
                            raise OSError("alias escapes the work root")
                        idx += 1
                    stack = []
                    ids = []
                    pending = segs[idx:] + pending
                    os.close(cur)
                    cur = _walk_to(root_fd, stack)
                else:
                    pending = target.split("/") + pending
                continue
            if not stat.S_ISDIR(checked.st_mode):
                raise OSError("alias does not name a folder")
            stack.append(part)
            ids.append((checked.st_dev, checked.st_ino))
            os.close(cur)
            cur = _walk_to(root_fd, stack)
        # The identities ride along with the names: a
        # caller walking the names again must land on
        # the directories this resolution observed, not
        # on replacements installed since.
        return tuple(stack), tuple(ids)
    finally:
        os.close(cur)


def _open_input_folder(root: Path, root_fd: int, folder: str):
    """(folder_fd, folder_dir): the selected folder, bound.

    The folder is acquired from the bound root descriptor,
    never by opening its resolved pathname: a pathname
    open with O_NOFOLLOW rejects only a final-component
    symlink, so an alias resolving through an intermediate
    directory changed during acquisition could bind a
    different directory than the one the containment
    check approved. A folder that is itself a symlink is
    followed only through the descriptor-bound resolution
    in _resolve_dir_alias, and then by walking the
    resolved components from the root descriptor, each
    identity-checked, so the descriptor names the
    directory that passed the check.
    """
    first = os.stat(folder, dir_fd=root_fd, follow_symlinks=False)
    if stat.S_ISLNK(first.st_mode):
        parts, ids = _resolve_dir_alias(root, root_fd, folder)
        folder_dir = root.joinpath(*parts) if parts else root
    elif folder == ".":
        parts = ()
        ids = ()
        folder_dir = root
    else:
        parts = (folder,)
        ids = (None,)
        folder_dir = root / folder
    cur = os.dup(root_fd)
    try:
        for part, expected in zip(parts, ids):
            nxt = _open_dir_component(
                cur, part, getattr(os, "O_PATH", os.O_RDONLY),
                expected)
            os.close(cur)
            cur = nxt
        return cur, folder_dir
    except BaseException:
        os.close(cur)
        raise


def _open_output_dir(root: Path, root_fd: int) -> int:
    """Open the page folder by walking from the root descriptor.

    Every component is opened relative to the descriptor before
    it, with O_NOFOLLOW, and its identity is checked against the
    stat taken just before the open. A pathname component swapped
    for a symlink after the containment check — the root itself,
    or a folder under it — therefore fails the open instead of
    redirecting the write, which a pathname open cannot promise:
    O_NOFOLLOW on a full path guards only its last component.
    A page folder that is itself a symlink is followed only
    through the descriptor-bound resolution in
    _resolve_dir_alias, and then by walking the resolved
    components the same way, so no pathname swap can mix
    two roots into the walk. Raises OSError with the
    refusal reason; the caller reports it as exit 4.
    """
    try:
        first = os.stat("audit-page", dir_fd=root_fd, follow_symlinks=False)
    except FileNotFoundError:
        raise OSError("output folder does not resolve")
    if stat.S_ISLNK(first.st_mode):
        try:
            parts, ids = _resolve_dir_alias(root, root_fd, "audit-page")
        except OSError:
            raise OSError("output folder does not resolve")
        if not parts:
            # The alias names the work root itself: open "."
            # readably through the bound root descriptor so
            # the fail-closed lock can be taken; a dup of
            # the O_PATH root descriptor cannot be flocked.
            root_st = os.fstat(root_fd)
            fd = os.open(".", os.O_RDONLY | os.O_DIRECTORY
                         | os.O_NOFOLLOW, dir_fd=root_fd)
            opened = os.fstat(fd)
            if (opened.st_dev, opened.st_ino) != \
                    (root_st.st_dev, root_st.st_ino):
                os.close(fd)
                raise OSError("output folder changed while opening")
            return fd
    else:
        parts = ("audit-page",)
        ids = (None,)
    cur = os.dup(root_fd)
    try:
        for part, expected in zip(parts, ids):
            checked = os.stat(part, dir_fd=cur, follow_symlinks=False)
            if stat.S_ISLNK(checked.st_mode) or not stat.S_ISDIR(checked.st_mode):
                raise OSError("output folder changed while opening")
            nxt = os.open(part,
                          os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                          dir_fd=cur)
            opened = os.fstat(nxt)
            if (opened.st_dev, opened.st_ino) != (checked.st_dev, checked.st_ino):
                os.close(nxt)
                raise OSError("output folder changed while opening")
            if expected is not None and \
                    (opened.st_dev, opened.st_ino) != expected:
                os.close(nxt)
                raise OSError("output folder changed while opening")
            os.close(cur)
            cur = nxt
        return cur
    except BaseException:
        os.close(cur)
        raise


def _effective_dir_path(dir_fd: int, fallback: Path) -> Path:
    """The pathname the bound folder has now, for the receipt.

    The folder may have been renamed after the descriptor was
    opened, and the old pathname may by then be a symlink
    elsewhere: the receipt must name the page this run wrote,
    so it reads the descriptor's own path where the system
    offers one (Linux /proc). A candidate pathname is trusted
    only when stat() shows it still names the bound folder —
    a live folder whose name ends in " (deleted)" passes that
    check, and a fallback pathname that no longer names the
    folder fails it. When neither candidate verifies, the
    receipt cannot name the page truthfully: raise OSError
    and the caller reports exit 4 instead of printing a
    receipt for some other page.
    """
    bound = os.fstat(dir_fd)
    candidates = []
    try:
        candidates.append(Path(os.readlink(f"/proc/self/fd/{dir_fd}")))
    except OSError:
        pass
    candidates.append(fallback)
    for candidate in candidates:
        try:
            named = os.stat(candidate)
        except OSError:
            continue
        if (named.st_dev, named.st_ino) == (bound.st_dev, bound.st_ino):
            return candidate
    raise OSError("output folder cannot be named")


def _scratch_tag(page_name: str) -> str:
    """Stable per-page tag scoping scratch names to one publication.

    Scratch entries carry the tag of the page they belong
    to, so a retry reconciles only its own abandoned
    scratch: a file some other audit listed as evidence,
    or a backup kept for the operator, never matches the
    sweep by name alone. The tag is the page name's full
    sha256 digest, so recovery state (registry and
    publication record, both keyed by the tag) is bound
    to the full publication identity: two distinct page
    names in one output directory cannot share recovery
    state through a truncated-tag collision.
    """
    # Hash the name's filesystem bytes, not its
    # UTF-8 encoding: a page name carrying bytes
    # UTF-8 cannot encode (surrogateescape) must
    # still tag deterministically instead of
    # crashing the run.
    return hashlib.sha256(os.fsencode(page_name)).hexdigest()


def _stat_id(st) -> tuple:
    return (st.st_dev, st.st_ino)


def _entry_id(st) -> tuple:
    """Identity of a directory entry across an unlink window.

    (st_dev, st_ino) alone names an inode only while
    that inode stays alive: once the last name is
    unlinked, the filesystem may hand the same inode
    number to the next file created, so a substitute
    recreated under a captured name can carry the
    captured entry's (dev, ino) exactly. Size and
    mtime survive the operations this tool performs
    on an entry it keeps (rename, link, unlink of
    another name) but a recreated substitute does
    not reproduce them, so entry identity binds all
    four. Comparisons between a name and a descriptor
    bound moments later use this identity; plain
    _stat_id remains the identity of a live inode
    whose descriptor or name this call still holds.
    """
    return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)


def _entry_matches(st, expected) -> bool:
    """Whether st is the entry expected names.

    expected is an _entry_id, or a legacy
    (st_dev, st_ino) recorded before entry identity
    existed (registry records store only those two):
    a legacy identity can still be checked as far as
    it goes, and callers that observed the entry
    pass the full entry identity.
    """
    if _stat_id(st) != tuple(expected[:2]):
        return False
    if len(expected) > 2:
        return _entry_id(st) == tuple(expected)
    return True


def _hash_fd_from_start(fd) -> str:
    os.lseek(fd, 0, os.SEEK_SET)
    digest = _hash_fd(fd)
    os.lseek(fd, 0, os.SEEK_SET)
    return digest


def _name_holds_verified(dir_fd, name, expected_id,
                         expected_hash=None) -> bool:
    """Whether name currently holds the expected entry.

    The name is bound by descriptor and the bound
    entry must match the named entry's full entry
    identity, so a substitute recreated under the
    name — even one reusing the freed inode number —
    is not the expected entry. When the caller holds
    the expected bytes' hash (from a recovery
    descriptor), the bound entry's content must
    match it too: content is the one property a
    substitute cannot reproduce by recreating the
    name.
    """
    try:
        named = os.stat(name, dir_fd=dir_fd,
                        follow_symlinks=False)
    except OSError:
        return False
    if not stat.S_ISREG(named.st_mode):
        return False
    if not _entry_matches(named, expected_id):
        return False
    try:
        fd = os.open(name,
                     os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                     dir_fd=dir_fd)
    except OSError:
        return False
    try:
        bound = os.fstat(fd)
        if _entry_id(bound) != _entry_id(named):
            return False
        if expected_hash is not None and \
                _hash_fd_from_start(fd) != expected_hash:
            return False
        return True
    except OSError:
        return False
    finally:
        os.close(fd)


def _registry_name(tag: str) -> str:
    return f".own-{tag}.tmp"


def _registry_record_id(parts):
    """Entry identity from a registry record's fields, or None.

    Current records bind the full entry identity
    (dev, ino, size, mtime_ns): (dev, ino) alone
    names an inode only while it stays alive, so a
    substitute recreated at the recorded name after
    the recorded instance was unlinked can carry the
    same pair. Legacy three-field records still
    parse, but their two-field identity is ambiguous
    across an unlink window and never authorizes a
    sweep deletion on its own.
    """
    try:
        if len(parts) == 3:
            return (int(parts[1]), int(parts[2]))
        if len(parts) == 5:
            return (int(parts[1]), int(parts[2]),
                    int(parts[3]), int(parts[4]))
    except ValueError:
        return None
    return None


def _registry_mac(key: bytes, tag: str, workspace: str,
                  body: bytes) -> str:
    return hmac.new(
        key,
        b"audit-page registry\n" + tag.encode("utf-8")
        + b"\n" + workspace.encode("utf-8") + b"\n" + body,
        hashlib.sha256).hexdigest()


def _registry_render(dir_fd, tag, entries) -> bytes:
    """Registry bytes: header, records, and their MAC.

    The MAC is keyed with the record key held
    outside the output directory and bound to this
    workspace, so a registry a workspace participant
    plants in the output directory cannot grant the
    sweep deletion authority the participant does
    not hold. Without a key the records are written
    unauthenticated and the sweep treats them as
    workspace content: cleanup degrades, nothing is
    deleted on unproven authority.
    """
    lines = [f"# audit-page registry {tag}"]
    for name, entry_id in sorted(entries.items()):
        fields = " ".join(str(part) for part in entry_id)
        lines.append(f"{name} {fields}")
    body = ("\n".join(lines) + "\n").encode("utf-8")
    key = _record_key(create=True)
    if key is None:
        return body
    mac = _registry_mac(key, tag,
                        _record_workspace_id(dir_fd), body)
    return body + f"# mac {mac}\n".encode("utf-8")


def _registry_parse(data: bytes, tag: str, dir_fd=None):
    """Segment parse of registry bytes, or None.

    A registry is a header segment followed by
    optional appended segments, each segment a run
    of records closed by its MAC line. A segment
    proves its records only when its MAC verifies
    under the key held outside the output
    directory; a segment without a valid MAC
    (planted, legacy, or forged) proves nothing
    and its bytes are workspace content. None
    means the bytes are not a well-formed
    registry at all: no header, a malformed
    record line, or a malformed MAC trailer
    (rejected before compare_digest, which raises
    TypeError on non-ASCII input). The result
    carries the proven entries (valid segments
    only, later segments winning), whether any
    record-bearing segment is unproven, and
    whether the file is proven whole — every
    record-bearing segment valid, or header-only
    empty, which is the state this tool creates
    before its first render.
    """
    lines = [line for line in
             data.decode("utf-8", "replace").splitlines()
             if line.strip()]
    if not lines or lines[0] != f"# audit-page registry {tag}":
        return None
    segments = []
    record_lines = []
    segment_lines = []
    is_segment = False

    def finish(mac):
        segments.append((list(record_lines),
                         list(segment_lines), mac,
                         is_segment))

    for line in lines[1:]:
        if line == "# segment":
            finish(None)
            record_lines = []
            segment_lines = []
            is_segment = True
        elif line.startswith("# mac "):
            finish(line[len("# mac "):].strip())
            record_lines = []
            segment_lines = []
            is_segment = True
        else:
            parts = line.split()
            if _registry_record_id(parts) is None:
                return None
            if not any(_is_scratch_name(parts[0], prefix, tag)
                       for prefix in (".tmp-", ".trash-",
                                      ".bak-")):
                return None
            record_lines.append(line)
            segment_lines.append(parts)
    finish(None)
    key = _record_key(create=False) \
        if dir_fd is not None else None
    workspace = _record_workspace_id(dir_fd) \
        if dir_fd is not None else None
    proven = {}
    all_entries = {}
    unproven_records = False
    any_valid_segment = False
    for rec_lines, rec_parts, mac, appended in segments:
        entries = {parts[0]: _registry_record_id(parts)
                   for parts in rec_parts}
        all_entries.update(entries)
        if not entries:
            continue
        valid = False
        if mac is not None:
            if len(mac) != 64 or any(
                    char not in "0123456789abcdef"
                    for char in mac):
                return None
            if key is not None:
                if appended:
                    body = ("segment\n" + "\n".join(
                        rec_lines) + "\n").encode("utf-8")
                else:
                    body = ("\n".join(
                        [lines[0]] + rec_lines)
                        + "\n").encode("utf-8")
                expected = _registry_mac(
                    key, tag, workspace, body)
                valid = hmac.compare_digest(mac, expected)
        if valid:
            any_valid_segment = True
            proven.update(entries)
        else:
            unproven_records = True
    return {"proven": proven,
            "all": all_entries,
            "unproven_records": unproven_records,
            # A header alone authenticates nothing:
            # an existing header-only file is an
            # unsigned occupant until a segment MAC
            # proves a generation this tool wrote,
            # so it is never adopted or retired as
            # owned. The header-only file this tool
            # creates is returned by the exclusive
            # create that made it, not by this parse.
            "proven_file": any_valid_segment
            and not unproven_records}


def _registry_segment_render(dir_fd, tag, entries):
    """One appended segment: records + their MAC.

    New records register in their own segment so
    an unproven occupant's bytes are never
    truncated, rewritten, or signed: the segment
    MAC covers only the records this call proves
    are its own. Without a key no segment can be
    authenticated, so nothing is appended and
    cleanup degrades instead of deleting on
    unproven authority.
    """
    key = _record_key(create=True)
    if key is None:
        return None
    record_lines = [
        f"{name} " + " ".join(str(part) for part in entry_id)
        for name, entry_id in sorted(entries.items())]
    body = ("segment\n" + "\n".join(record_lines)
            + "\n").encode("utf-8")
    mac = _registry_mac(key, tag,
                        _record_workspace_id(dir_fd), body)
    return ("# segment\n" + "\n".join(record_lines)
            + f"\n# mac {mac}\n").encode("utf-8")


def _registry_header_entries(data: bytes, tag: str,
                             dir_fd=None):
    """Entries of a registry this tool created, or None.

    Deletion authority needs provenance stronger
    than record format: only a registry carrying
    the header this tool writes at creation, with
    every following line a well-formed record for
    this tag, proves the records are this tool's
    own. A file that merely parses as records —
    legacy format or otherwise — is workspace
    content, and workspace content never
    authorizes deleting a different entry. When
    dir_fd is given (the sweep's deletion
    authority), only segments carrying a valid
    MAC under the key held outside the output
    directory prove their records: the header is
    forgeable by anyone who can write the output
    directory, the MAC is not.
    """
    parsed = _registry_parse(data, tag, dir_fd=dir_fd)
    if parsed is None:
        return None
    if dir_fd is not None:
        return parsed["proven"]
    return parsed["all"]


def _registry_read_confirmed(dir_fd, tag, sweep=False):
    """(entries, confirmed) for the registry's records.

    confirmed is False when the registry could not be
    read well enough to prove what it holds: an open or
    read failure, a non-regular entry, or oversized
    bytes. Only a confirmed read proves a record's
    absence — a missing registry (FileNotFoundError),
    a registry carrying this tool's header, or a file
    without that header, which carries no deletion
    authority for the sweep to act on. An unconfirmed
    read must never be treated as proof that a record
    is gone: the registry may become readable again
    with the record still in it.
    """
    entries = {}
    try:
        fd = os.open(_registry_name(tag),
                     os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                     dir_fd=dir_fd)
    except FileNotFoundError:
        return entries, True
    except OSError:
        return entries, False
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return entries, False
        data = _read_fd_limited(fd)
        if data is None:
            return entries, False
    except OSError:
        return entries, False
    finally:
        os.close(fd)
    if sweep:
        proven = _registry_header_entries(data, tag,
                                          dir_fd=dir_fd)
        return (proven, True) if proven is not None \
            else (entries, True)
    if not _registry_owned(data, tag):
        # A regular file at the registry pathname is
        # not proof this tool wrote it: an operator
        # file there proves nothing and is never
        # treated as this tool's state.
        return entries, True
    for line in data.decode("utf-8", "replace").splitlines():
        parts = line.split()
        entry_id = _registry_record_id(parts)
        if entry_id is not None:
            entries[parts[0]] = entry_id
    return entries, True


def _registry_read(dir_fd, tag, sweep=False) -> dict:
    """Scratch names this tool created, by identity.

    The registry records each scratch entry at
    creation, so a later run reconciles only scratch
    it can prove is its own: the per-page tag in a
    name is a scope, never ownership proof. A missing
    or unreadable registry proves nothing and deletes
    nothing.
    """
    entries, _confirmed = _registry_read_confirmed(
        dir_fd, tag, sweep=sweep)
    return entries


def _registry_owned(data: bytes, tag: str) -> bool:
    """True when registry bytes establish this tool wrote them.

    Ownership is the header this tool writes at
    creation, or — for registries written before the
    header existed — a file whose every nonempty
    line is a well-formed record naming scratch of
    this page's tag. Anything else at the pathname
    (an operator file, a zero-byte file this tool
    cannot prove it created) is an unknown occupant:
    never appended to, truncated, or unlinked.
    """
    lines = [line for line in
             data.decode("utf-8", "replace").splitlines()
             if line.strip()]
    if not lines:
        return False
    if lines[0] == f"# audit-page registry {tag}":
        return True
    for line in lines:
        parts = line.split()
        if _registry_record_id(parts) is None:
            return False
        if not any(_is_scratch_name(parts[0], prefix, tag)
                   for prefix in (".tmp-", ".trash-", ".bak-")):
            return False
    return True


def _registry_open_owned(dir_fd, tag):
    """Open the registry for writing, ownership proven.

    Returns (fd, registry_id) for a regular file
    this tool owns — creating it with its header
    when the pathname is free — or (None, None)
    when the pathname holds anything else. Every
    open is nonblocking and the descriptor's type
    is checked before any write, so a FIFO at the
    pathname fails fast instead of hanging the run,
    and no truncation happens before validation.
    """
    header = f"# audit-page registry {tag}\n".encode("utf-8")
    try:
        fd = os.open(_registry_name(tag),
                     os.O_CREAT | os.O_EXCL | os.O_RDWR
                     | os.O_NOFOLLOW | os.O_NONBLOCK,
                     0o600, dir_fd=dir_fd)
    except FileExistsError:
        fd = None
    except OSError:
        return None, None
    if fd is not None:
        try:
            os.write(fd, header)
            return fd, _stat_id(os.fstat(fd))
        except OSError:
            os.close(fd)
            return None, None
    try:
        fd = os.open(_registry_name(tag),
                     os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK,
                     dir_fd=dir_fd)
    except OSError:
        return None, None
    try:
        bound = os.fstat(fd)
        if not stat.S_ISREG(bound.st_mode):
            os.close(fd)
            return None, None
        data = _read_fd_limited(fd)
        parsed = _registry_parse(data, tag, dir_fd=dir_fd) \
            if data is not None else None
        if parsed is None or not parsed["proven_file"]:
            # Only a registry this tool can prove is
            # its own may be truncated, rewritten,
            # or unlinked: the header alone is
            # forgeable, so an existing registry
            # must authenticate segment by segment
            # (or be the header-only file this tool
            # creates before its first render). An
            # unproven occupant — planted, legacy,
            # or headerless — is workspace content:
            # truncating it would destroy content
            # this tool cannot prove it wrote, so
            # it is left exactly as it sits and
            # new records register separately.
            os.close(fd)
            return None, None
        return fd, _stat_id(bound)
    except OSError:
        os.close(fd)
        return None, None


def _registry_is_evidence(dir_fd, tag, input_ids) -> bool:
    """True when the registry name holds a verified input.

    The output folder can itself be a listed evidence
    folder holding a verified file at the registry
    pathname; that file is evidence, never scratch,
    so registry writes must leave it untouched.
    """
    if not input_ids:
        return False
    try:
        st = os.stat(_registry_name(tag), dir_fd=dir_fd,
                     follow_symlinks=False)
    except OSError:
        return False
    if _stat_id(st) in input_ids:
        return True
    if stat.S_ISLNK(st.st_mode):
        # A listed symlink is verified by its target's
        # identity, never the link's own: the hash gate
        # records the target inode, so the link at the
        # registry pathname is evidence when its target
        # is.
        try:
            target = os.stat(_registry_name(tag), dir_fd=dir_fd,
                             follow_symlinks=True)
        except OSError:
            return False
        return _stat_id(target) in input_ids
    return False


def _registry_add(dir_fd, tag, name, entry_id,
                  input_ids=None) -> bool:
    """Record one entry; True only when proven recorded.

    The rewrite is verified by re-reading the proven
    records: a caller that is about to rely on the
    record (a capture it will free a name over) must
    learn here, not at the next sweep, that the
    record never landed.
    """
    if _registry_is_evidence(dir_fd, tag, input_ids):
        # The evidence file at the registry pathname
        # is left untouched and no record is written:
        # reporting success would let a caller free
        # a name over a capture no retry can
        # discover from the registry.
        return False
    # Bind the record to the entry instance now at
    # the name, not only to its inode number: the
    # full entry identity (size and mtime included)
    # is what a later sweep verifies, so a substitute
    # reusing a freed inode number at this name is
    # preserved instead of deleted as this run's
    # scratch. The registry is rewritten whole so
    # its MAC covers the new record.
    try:
        named = os.stat(name, dir_fd=dir_fd,
                        follow_symlinks=False)
        if _stat_id(named) == tuple(entry_id[:2]):
            entry_id = _entry_id(named)
    except OSError:
        pass
    # Carry forward only records the sweep's
    # authentication proves are this tool's:
    # importing header-only records here and
    # signing the rewrite would convert
    # untrusted workspace content (a planted
    # headered registry) into sweep deletion
    # authority. An unproven occupant is
    # neither truncated nor signed: its bytes
    # stay exactly as planted, and this call's
    # own entry registers separately, in its
    # own authenticated segment.
    entries = _registry_read(dir_fd, tag, sweep=True)
    entries[name] = tuple(entry_id)
    if not _registry_rewrite(dir_fd, tag, entries,
                             input_ids):
        return False
    proven = _registry_read(dir_fd, tag, sweep=True)
    return proven.get(name) == tuple(entry_id)


def _registry_path_bytes(dir_fd, tag):
    """Bytes at the registry pathname, or None."""
    try:
        fd = os.open(_registry_name(tag),
                     os.O_RDONLY | os.O_NOFOLLOW
                     | os.O_NONBLOCK, dir_fd=dir_fd)
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        return _read_fd_limited(fd)
    except OSError:
        return None
    finally:
        os.close(fd)


def _registry_drop_staging(dir_fd, staging_name,
                           expected_id) -> None:
    """Remove a staging entry only while it holds ours.

    The entry is captured under a fresh random name
    with a no-replace rename and verified there: a
    same-UID writer that swaps the staging name
    after a pathname check would otherwise have its
    entry deleted by a check-then-unlink. On a
    mismatch the captured entry goes back under the
    staging name (or stays under the fresh name
    when that name is taken again); it is never
    deleted. This path makes no registry call: the
    registry helpers route their own install
    failures back here, so a registry write from
    this cleanup could recurse through the failing
    rewrite it is cleaning up after.
    """
    capture_name = None
    for _ in range(100):
        candidate = (f".trash-{os.urandom(6).hex()}"
                     ".tmp")
        if _rename_noreplace(dir_fd, staging_name,
                             candidate):
            capture_name = candidate
            break
    if capture_name is None:
        return
    try:
        captured = os.stat(capture_name, dir_fd=dir_fd,
                           follow_symlinks=False)
    except OSError:
        return
    if _stat_id(captured) == expected_id:
        try:
            os.unlink(capture_name, dir_fd=dir_fd)
        except OSError:
            pass
        return
    _rename_noreplace(dir_fd, capture_name,
                      staging_name)


def _registry_exchange(dir_fd, name_a, name_b) -> bool:
    """renameat2(RENAME_EXCHANGE) for registry installs.

    The registry install exchanges the staging name
    with the registry pathname so the displaced
    occupant is preserved for verification instead
    of destroyed by a replace. This is a distinct
    operation from the page-publish exchange: it
    swaps scratch names, never the canonical page,
    and its failure leaves the prior registry
    generation installed. False when the exchange
    is unavailable or either name is absent.
    """
    try:
        import ctypes
        libc = ctypes.CDLL(None, use_errno=True)
        renameat2 = libc.renameat2
    except (ImportError, AttributeError, OSError):
        return False
    renameat2.argtypes = [ctypes.c_int, ctypes.c_char_p,
                          ctypes.c_int, ctypes.c_char_p,
                          ctypes.c_uint]
    renameat2.restype = ctypes.c_int
    result = renameat2(dir_fd, os.fsencode(name_a),
                       dir_fd, os.fsencode(name_b), 2)
    return result == 0


def _registry_rewrite(dir_fd, tag, entries,
                      input_ids=None) -> bool:
    """Rewrite the proven registry whole; True on success.

    The replacement is staged on its own descriptor
    (O_TMPFILE, or a named O_EXCL temporary where
    the filesystem rejects O_TMPFILE), verified
    whole, and installed by swapping names — the
    proven registry is never truncated in place,
    so a failed install leaves a complete prior
    generation at the registry pathname, and the
    failure is reported to the caller instead of
    swallowed.
    """
    if _registry_is_evidence(dir_fd, tag, input_ids):
        return True
    fd, registry_id = _registry_open_owned(dir_fd, tag)
    if fd is not None:
        try:
            if not entries:
                # Retire the owned, empty registry by
                # capturing it first: the unlink is
                # bound to the captured occupant's
                # verified identity, so a peer that
                # swapped the pathname after the
                # ownership check keeps its file. An
                # unproven occupant never reaches
                # this branch.
                capture_name = (
                    f".trash-{tag}-{os.urandom(6).hex()}"
                    ".tmp")
                try:
                    os.replace(_registry_name(tag),
                               capture_name,
                               src_dir_fd=dir_fd,
                               dst_dir_fd=dir_fd)
                except FileNotFoundError:
                    return True
                except OSError:
                    return False
                try:
                    captured = os.stat(
                        capture_name, dir_fd=dir_fd,
                        follow_symlinks=False)
                except OSError:
                    return False
                if _stat_id(captured) == registry_id:
                    try:
                        os.unlink(capture_name,
                                  dir_fd=dir_fd)
                        return True
                    except OSError:
                        pass
                bound_fd = _bind_captured(
                    dir_fd, capture_name, captured)
                if bound_fd is not None:
                    restored = _restore_captured(
                        dir_fd, capture_name,
                        _registry_name(tag),
                        _stat_id(captured),
                        bound_fd=bound_fd)
                else:
                    restored = _restore_captured(
                        dir_fd, capture_name,
                        _registry_name(tag),
                        _entry_id(captured))
                if not restored:
                    bound_fd = _bind_captured(
                        dir_fd, capture_name, captured)
                    if bound_fd is not None:
                        _retain_captured(
                            dir_fd, capture_name, tag,
                            input_ids,
                            expected_id=_stat_id(captured),
                            bound_fd=bound_fd)
                    else:
                        _retain_captured(
                            dir_fd, capture_name, tag,
                            input_ids,
                            expected_id=_entry_id(captured))
                return False
            replacement = _registry_render(
                dir_fd, tag, entries)
            # Stage the replacement whole on its own
            # descriptor and verify it before any
            # name changes: a short or failed write
            # leaves the proven registry untouched.
            tmp_fd = None
            staging_name = None
            staging_id = None
            staging_ready = False
            try:
                try:
                    tmp_fd = os.open(
                        ".", os.O_TMPFILE | os.O_RDWR
                        | os.O_NOFOLLOW, 0o600,
                        dir_fd=dir_fd)
                except OSError:
                    # O_TMPFILE rejected: fall back to
                    # a named temporary created with
                    # O_EXCL, removed after install.
                    for _ in range(100):
                        candidate = (
                            f".tmp-{tag}-"
                            f"{os.urandom(6).hex()}.tmp")
                        try:
                            tmp_fd = os.open(
                                candidate,
                                os.O_CREAT | os.O_EXCL
                                | os.O_RDWR
                                | os.O_NOFOLLOW,
                                0o600, dir_fd=dir_fd)
                            staging_name = candidate
                            staging_id = _stat_id(
                                os.fstat(tmp_fd))
                            break
                        except FileExistsError:
                            continue
                    if tmp_fd is None:
                        return False
                view = memoryview(replacement)
                while view:
                    view = view[os.write(tmp_fd, view):]
                # A failed fsync leaves the staged
                # bytes unverified for durability:
                # readback proves cached bytes, not
                # bytes a crash keeps, so the failure
                # fails the rewrite and the prior
                # generation stays installed.
                os.fsync(tmp_fd)
                if os.fstat(tmp_fd).st_size != \
                        len(replacement):
                    return False
                os.lseek(tmp_fd, 0, os.SEEK_SET)
                if _read_fd_limited(tmp_fd) != replacement:
                    return False
                tmp_id = _stat_id(os.fstat(tmp_fd))
                staging_id = tmp_id
                if staging_name is None:
                    # Give the anonymous staging file a
                    # name from its own descriptor so
                    # the install can swap names; the
                    # descriptor is held, so the name
                    # can only ever hold this inode.
                    for _ in range(100):
                        candidate = (
                            f".tmp-{tag}-"
                            f"{os.urandom(6).hex()}.tmp")
                        try:
                            os.link(
                                f"/proc/self/fd/{tmp_fd}",
                                candidate,
                                dst_dir_fd=dir_fd)
                            staging_name = candidate
                            break
                        except FileExistsError:
                            continue
                    if staging_name is None:
                        return False
                    named = os.stat(
                        staging_name, dir_fd=dir_fd,
                        follow_symlinks=False)
                    if _stat_id(named) != tmp_id:
                        return False
                staging_ready = True
            except OSError:
                return False
            finally:
                if tmp_fd is not None:
                    os.close(tmp_fd)
                if staging_name is not None \
                        and not staging_ready:
                    # A named staging file left by a
                    # failed write, readback, or stat
                    # is neither registered nor swept
                    # later: remove the entry this
                    # call created, verified by the
                    # identity recorded at creation.
                    _registry_drop_staging(
                        dir_fd, staging_name, staging_id)
            # Install by exchanging names, never by
            # truncating the proven file and never by
            # a replace that destroys whatever the
            # registry pathname holds at that
            # instant: the exchange is atomic, and
            # the displaced occupant lands under the
            # staging name where its identity is
            # verified before anything is retired.
            # A peer occupant installed after the
            # identity check, or a staging entry
            # substituted after readback, is swapped
            # back intact and the rewrite fails with
            # the prior generation still in place.
            try:
                named = os.stat(_registry_name(tag),
                                dir_fd=dir_fd,
                                follow_symlinks=False)
                staged_named = os.stat(
                    staging_name, dir_fd=dir_fd,
                    follow_symlinks=False)
            except OSError:
                _registry_drop_staging(
                    dir_fd, staging_name, tmp_id)
                return False
            if _stat_id(named) != registry_id \
                    or _stat_id(staged_named) != tmp_id:
                _registry_drop_staging(
                    dir_fd, staging_name, tmp_id)
                return False
            if not _registry_exchange(
                    dir_fd, staging_name,
                    _registry_name(tag)):
                _registry_drop_staging(
                    dir_fd, staging_name, tmp_id)
                return False
            try:
                displaced = os.stat(
                    staging_name, dir_fd=dir_fd,
                    follow_symlinks=False)
            except OSError:
                displaced = None
            installed = _registry_path_bytes(dir_fd, tag)
            if displaced is None \
                    or _stat_id(displaced) != registry_id \
                    or installed != replacement:
                # What the exchange displaced is not
                # the proven occupant, or what it
                # installed is not the verified
                # replacement: swap both names back
                # so the displaced entry returns to
                # the registry pathname and the
                # unverified bytes stay under the
                # staging name, never installed.
                _registry_exchange(dir_fd, staging_name,
                                   _registry_name(tag))
                _registry_drop_staging(
                    dir_fd, staging_name, tmp_id)
                return False
            # The displaced entry is the proven prior
            # generation and the installed bytes are
            # the verified replacement: retire the
            # prior generation under the staging
            # name, bound to its verified identity.
            _registry_drop_staging(
                dir_fd, staging_name, registry_id)
            return True
        finally:
            os.close(fd)
    if not entries:
        # An unproven occupant is never unlinked
        # for holding no proven records: its
        # bytes are workspace content this tool
        # cannot prove it wrote.
        return True
    # Register only the records the proven
    # segments do not already carry, in a new
    # authenticated segment appended after the
    # occupant's untouched bytes: the occupant's
    # records stay unproven and unsigned, and
    # this call's own records gain sweep
    # authority on their own MAC. A prune or
    # drop against a mixed registry appends
    # nothing (its entries are a subset of the
    # proven ones) and the caller verifies the
    # record's absence by re-reading.
    try:
        fd = os.open(_registry_name(tag),
                     os.O_RDWR | os.O_NOFOLLOW
                     | os.O_NONBLOCK,
                     dir_fd=dir_fd)
    except OSError:
        return False
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return False
        data = _read_fd_limited(fd)
        if data is None:
            return False
        parsed = _registry_parse(data, tag, dir_fd=dir_fd)
        if parsed is None:
            return False
        delta = {
            name: entry_id
            for name, entry_id in entries.items()
            if parsed["proven"].get(name) != entry_id}
        if not delta:
            return True
        segment = _registry_segment_render(
            dir_fd, tag, delta)
        if segment is None:
            return False
        # A registry whose last record has no
        # trailing newline still parses; the
        # appended segment must be separated
        # from that record or the joined line
        # makes the whole file unparseable and
        # strands this run's records. The
        # occupant's bytes are preserved
        # exactly; only the separator is added.
        if data and not data.endswith(b"\n"):
            segment = b"\n" + segment
        os.lseek(fd, 0, os.SEEK_END)
        view = memoryview(segment)
        while view:
            view = view[os.write(fd, view):]
        return True
    except OSError:
        return False
    finally:
        os.close(fd)


def _is_scratch_name(entry: str, prefix: str, tag: str) -> bool:
    """The exact shape of a scratch name this tool mints."""
    head = f"{prefix}{tag}-"
    if not entry.startswith(head) or not entry.endswith(".tmp"):
        return False
    suffix = entry[len(head):-len(".tmp")]
    return len(suffix) == 12 and all(
        char in "0123456789abcdef" for char in suffix)


def _registry_prune(dir_fd, tag, input_ids=None) -> None:
    """Drop registry entries whose scratch is gone.

    A run that cleaned up its own scratch leaves no
    registry behind; entries for scratch that still
    exists (a retained copy, an interrupted run's
    staging) stay recorded for the next sweep.
    """
    own = _registry_read(dir_fd, tag, sweep=True)
    _registry_rewrite(dir_fd, tag, {
        name: entry_id
        for name, entry_id in own.items()
        if _registry_entry_reportable(
            dir_fd, tag, name, entry_id)},
        input_ids)


def _registry_entry_live(dir_fd, name, entry_id) -> bool:
    try:
        st = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
    except OSError:
        return False
    return _entry_matches(st, entry_id)


def _registry_entry_reportable(dir_fd, tag, name,
                               entry_id) -> bool:
    """True while a record must be kept for reporting.

    A capture edited after registration no longer
    matches its recorded size and mtime, so it is
    never deleted or auto-restored on that record —
    but while the recorded (dev, ino) instance
    still sits at the name as its only link, the
    record is the reporting state that names the
    preserved capture for manual reconciliation on
    every retry. Dropping it strands the capture
    unnamed; keeping it grants no deletion
    authority, which still requires the full
    recorded identity to match.
    """
    if _registry_entry_live(dir_fd, name, entry_id):
        return True
    if not _is_scratch_name(name, ".trash-", tag):
        return False
    try:
        st = os.stat(name, dir_fd=dir_fd,
                     follow_symlinks=False)
    except OSError:
        return False
    return (stat.S_ISREG(st.st_mode)
            and len(entry_id) >= 4
            and _stat_id(st) == tuple(entry_id[:2])
            and st.st_nlink <= 1)


def _registry_drop(dir_fd, tag, name, input_ids=None) -> bool:
    """Remove one name's registry record, if it has one.

    Dropping the record withdraws the sweep's deletion
    authority for that name: an entry an operator note
    reports as retained must survive later sweeps even
    when its inode has another link, and the sweep
    deletes only registered names it can prove are
    this tool's own scratch. True only when the record
    is verified gone afterwards: a rewrite that could
    not open the registry for writing leaves the old
    record in place, and a caller reporting the name
    as retained on that evidence would name a path
    the next sweep can still delete.
    """
    own, confirmed = _registry_read_confirmed(
        dir_fd, tag, sweep=True)
    if not confirmed:
        # An unreadable registry does not prove the
        # record is gone: reporting the name as
        # retained would name a path a later readable
        # sweep can still delete.
        return False
    if name not in own:
        return True
    _registry_rewrite(dir_fd, tag, {
        entry: entry_id for entry, entry_id in own.items()
        if entry != name}, input_ids)
    own, confirmed = _registry_read_confirmed(
        dir_fd, tag, sweep=True)
    return confirmed and name not in own


def _rename_noreplace(dir_fd, src_name, dst_name) -> bool:
    """renameat2(RENAME_NOREPLACE) relative to dir_fd.

    False when the destination is occupied or the
    no-replace rename is unavailable: the caller keeps
    the captured entry where it sits rather than
    overwriting whatever now holds the destination.
    """
    try:
        import ctypes
        libc = ctypes.CDLL(None, use_errno=True)
        renameat2 = libc.renameat2
    except (ImportError, AttributeError, OSError):
        return False
    renameat2.argtypes = [ctypes.c_int, ctypes.c_char_p,
                          ctypes.c_int, ctypes.c_char_p,
                          ctypes.c_uint]
    renameat2.restype = ctypes.c_int
    result = renameat2(dir_fd, os.fsencode(src_name),
                       dir_fd, os.fsencode(dst_name), 1)
    return result == 0


def _rename_exchange(dir_fd, name_a, name_b) -> bool:
    """renameat2(RENAME_EXCHANGE) relative to dir_fd.

    Atomically swaps two names: readers of either
    name always see one entry or the other, never
    an absent name. False when the exchange is
    unavailable or either name is absent.
    """
    try:
        import ctypes
        libc = ctypes.CDLL(None, use_errno=True)
        renameat2 = libc.renameat2
    except (ImportError, AttributeError, OSError):
        return False
    renameat2.argtypes = [ctypes.c_int, ctypes.c_char_p,
                          ctypes.c_int, ctypes.c_char_p,
                          ctypes.c_uint]
    renameat2.restype = ctypes.c_int
    result = renameat2(dir_fd, os.fsencode(name_a),
                       dir_fd, os.fsencode(name_b), 2)
    return result == 0


def _publish_replacement(dir_fd, staged_fd, staged_id,
                         page_name, backup_id, tag,
                         input_ids=None):
    """Replace the destination page in one atomic swap.

    The staged descriptor is linked under a fresh
    scratch name and exchanged with the destination:
    the previous page stays visible at the
    canonical path until the instant the staged
    page takes its place, so no reader sees the
    path absent and a stop mid-commit cannot leave
    it absent. The entry exchanged out must be
    the previous page (backup_id); a competing
    update exchanged out instead is swapped back
    before this reports, and anything that cannot
    be put back stays retained under the scratch
    name. Returns (status, name): "published"
    with the scratch name holding the previous
    page, "foreign" (competing update restored,
    nothing published), "foreign_moved" with the
    retained name, "failed" (the staged descriptor
    could not be linked; restaging may help), or
    "unavailable" (atomic exchange unsupported;
    the caller falls back to capture-and-link).
    The fallback trades the never-absent
    guarantee for recoverability: capturing
    the previous page frees the canonical
    name before the staged page links into
    it, so a reader can see the path absent
    inside that window and a stop there
    leaves the predecessor under its capture
    name — which the next run's sweep carries
    back as the previous page when the
    registry record and the publication
    record verify it, sole name included.
    Atomically overwriting the canonical
    name instead could clobber a competing
    entry installed after the last identity
    check, so the fallback never replaces
    an entry it has not captured.
    """
    publish_name = f".trash-{tag}-{os.urandom(6).hex()}.tmp"
    if not _link_fd_into(staged_fd, publish_name, dir_fd,
                         staged_id):
        return "failed", None

    def drop_publish_name() -> None:
        try:
            named = os.stat(publish_name, dir_fd=dir_fd,
                            follow_symlinks=False)
            if _stat_id(named) == staged_id:
                os.unlink(publish_name, dir_fd=dir_fd)
        except OSError:
            pass

    # The exchange acts on names, so both names
    # must still hold their bound inodes at the
    # swap: re-verify them as the last step
    # before exchanging. A scratch name a peer
    # already replaced is a failed staging (the
    # caller's restage mints a fresh name), never
    # a substitute to exchange in; a destination
    # a peer already replaced is a competing
    # update that stays where it sits, with the
    # previous page under its backup name. The
    # one-syscall window between this verify and
    # the swap cannot be closed by name-based
    # exchange, and an entry appearing at the
    # canonical path inside it is indistinguishable
    # from a competing update installed just after
    # the swap — both are another writer's entry
    # and are preserved as such below, with no
    # success receipt issued for either.
    try:
        named = os.stat(publish_name, dir_fd=dir_fd,
                        follow_symlinks=False)
        staged_named = _stat_id(named) == staged_id
    except OSError:
        staged_named = False
    if not staged_named:
        drop_publish_name()
        return "failed", None
    try:
        named = os.stat(page_name, dir_fd=dir_fd,
                        follow_symlinks=False)
        destination_moved = _stat_id(named) != backup_id
    except FileNotFoundError:
        destination_moved = False
    except OSError:
        destination_moved = True
    if destination_moved:
        drop_publish_name()
        return "foreign", None
    if not _rename_exchange(dir_fd, publish_name, page_name):
        try:
            os.stat(page_name, dir_fd=dir_fd,
                    follow_symlinks=False)
            present = True
        except FileNotFoundError:
            present = False
        except OSError:
            present = True
        if not present and _link_fd_into(
                staged_fd, page_name, dir_fd, staged_id):
            # The destination vanished before the
            # swap: the previous page survives under
            # its backup name, and the staged page
            # takes the freed canonical path.
            drop_publish_name()
            return "published", None
        drop_publish_name()
        return ("unavailable" if present else "failed"), None
    try:
        page_id = _stat_id(os.stat(page_name, dir_fd=dir_fd,
                                   follow_symlinks=False))
        pub_id = _stat_id(os.stat(publish_name, dir_fd=dir_fd,
                                  follow_symlinks=False))
    except OSError:
        return "foreign_moved", _retain_captured(
            dir_fd, publish_name, tag, input_ids)
    _registry_add(dir_fd, tag, publish_name, pub_id,
                  input_ids)
    if page_id == staged_id and pub_id == backup_id:
        return "published", publish_name
    if pub_id == backup_id:
        # The destination holds a foreign entry: a
        # competing update installed after the swap
        # (or a substitute swapped under the publish
        # name in the residual window before it —
        # the two are indistinguishable, and both
        # are another writer's entry). It stays
        # where it sits; the previous page is under
        # the publish name and its backup name, and
        # no success receipt is issued.
        return "foreign", publish_name
    if page_id == staged_id:
        # A competing update was exchanged out: put
        # it back at the canonical path. Reversing
        # the exchange would swap whatever the
        # canonical name holds at that later instant
        # — a newer page installed after the stat
        # above would be displaced to the publish
        # name — so the competing entry is bound by
        # descriptor and verified restorable before
        # the staged page is captured, then restored
        # without replacing anything: regular files
        # link back from the bound descriptor, and
        # entries that cannot be linked (a
        # directory) return by no-replace rename
        # while the canonical name is free.
        competing_id = pub_id
        try:
            competing_fd = os.open(
                publish_name,
                os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                dir_fd=dir_fd)
        except OSError:
            competing_fd = None
        competing_reg = False
        if competing_fd is not None:
            try:
                bound = os.fstat(competing_fd)
                if _stat_id(bound) != competing_id:
                    os.close(competing_fd)
                    competing_fd = None
                else:
                    competing_reg = stat.S_ISREG(bound.st_mode)
            except OSError:
                os.close(competing_fd)
                competing_fd = None
        if competing_fd is None:
            # A symlink cannot be opened without
            # following it: bind it by the identity
            # its name still holds, which the
            # restore below re-verifies before
            # installing anything. An entry that
            # cannot be bound either way keeps the
            # staged page installed and is retained
            # rather than freed for an unverified
            # restore.
            try:
                named = os.stat(publish_name, dir_fd=dir_fd,
                                follow_symlinks=False)
                bound_by_name = _stat_id(named) == competing_id
            except OSError:
                bound_by_name = False
            if not bound_by_name:
                return "foreign_moved", _retain_captured(
                    dir_fd, publish_name, tag, input_ids,
                    expected_id=competing_id)
        try:
            cap_status, cap_name = _capture_owned(
                dir_fd, page_name, staged_id, tag, input_ids)
            restored = False
            if cap_status in ("captured", "gone"):
                if competing_reg:
                    restored = _link_fd_into(
                        competing_fd, page_name, dir_fd,
                        competing_id)
                else:
                    restored = _restore_captured(
                        dir_fd, publish_name, page_name,
                        competing_id)
                if not restored:
                    # The competing entry could not go
                    # back (a newer entry took the
                    # canonical name, or the restore
                    # is unavailable): re-link the
                    # staged page so the canonical
                    # path is not left absent, and
                    # retain the competing entry. The
                    # link is no-replace, so a newer
                    # entry is never overwritten.
                    _link_fd_into(staged_fd, page_name,
                                  dir_fd, staged_id)
        finally:
            if competing_fd is not None:
                os.close(competing_fd)
        if cap_status in ("captured", "gone") and restored:
            try:
                named = os.stat(publish_name,
                                dir_fd=dir_fd,
                                follow_symlinks=False)
                if _stat_id(named) == competing_id:
                    os.unlink(publish_name,
                              dir_fd=dir_fd)
            except OSError:
                pass
            if cap_name is not None:
                try:
                    named = os.stat(cap_name,
                                    dir_fd=dir_fd,
                                    follow_symlinks=False)
                    if _stat_id(named) == staged_id:
                        os.unlink(cap_name,
                                  dir_fd=dir_fd)
                except OSError:
                    pass
            return "foreign", None
        return "foreign_moved", _retain_captured(
            dir_fd, publish_name, tag, input_ids,
            expected_id=competing_id)
    # The destination holds a third entry and the
    # publish name holds the exchanged-out one:
    # moving the destination now could displace
    # the newest update, so it stays and the
    # exchanged-out entry is retained under an
    # operator recovery name.
    return "foreign_moved", _retain_captured(
        dir_fd, publish_name, tag,
        expected_id=pub_id)
    _registry_add(dir_fd, tag, publish_name, pub_id,
                  input_ids)
    if page_id == staged_id and pub_id == backup_id:
        return "published", publish_name
    if pub_id == backup_id:
        # The destination holds a foreign entry: a
        # competing update installed after the swap
        # (or a substitute swapped under the publish
        # name before it — the two are
        # indistinguishable, and both are another
        # writer's entry). It stays where it sits;
        # the previous page is under the publish
        # name and its backup name.
        return "foreign", publish_name
    if page_id == staged_id:
        # A competing update was exchanged out: put
        # it back at the canonical path. Reversing
        # the exchange would swap whatever the
        # canonical name holds at that later instant
        # — a newer page installed after the stat
        # above would be displaced to the publish
        # name — so the staged page is captured by
        # identity instead and the competing entry
        # is linked back from its own descriptor:
        # the link is no-replace, so a newer page
        # installed in the window is never moved,
        # and the competing entry stays retained
        # under the publish name.
        competing_id = pub_id
        cap_status, cap_name = _capture_owned(
            dir_fd, page_name, staged_id, tag, input_ids)
        if cap_status in ("captured", "gone"):
            restored = False
            try:
                competing_fd = os.open(
                    publish_name,
                    os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                    dir_fd=dir_fd)
            except OSError:
                competing_fd = None
            if competing_fd is not None:
                try:
                    bound = os.fstat(competing_fd)
                    if stat.S_ISREG(bound.st_mode) and \
                            _stat_id(bound) == competing_id:
                        restored = _link_fd_into(
                            competing_fd, page_name, dir_fd,
                            competing_id)
                finally:
                    os.close(competing_fd)
            if restored:
                try:
                    named = os.stat(publish_name,
                                    dir_fd=dir_fd,
                                    follow_symlinks=False)
                    if _stat_id(named) == competing_id:
                        os.unlink(publish_name,
                                  dir_fd=dir_fd)
                except OSError:
                    pass
                if cap_name is not None:
                    try:
                        named = os.stat(cap_name,
                                        dir_fd=dir_fd,
                                        follow_symlinks=False)
                        if _stat_id(named) == staged_id:
                            os.unlink(cap_name,
                                      dir_fd=dir_fd)
                    except OSError:
                        pass
                return "foreign", None
        return "foreign_moved", publish_name
    # The destination holds a third entry and the
    # publish name holds the exchanged-out one:
    # moving the destination now could displace
    # the newest update, so it stays and the
    # exchanged-out entry is retained by name.
    return "foreign_moved", publish_name


def _bind_captured(dir_fd, name, captured_st=None):
    """Bind the entry at name by descriptor, verified against the name.

    The descriptor is opened and the name is then
    re-stated until both report the same full entry
    identity: at that instant the name holds the
    descriptor's inode, and the held descriptor
    keeps that inode alive, so a later in-place
    edit (same inode, new size and mtime) is still
    the same entry while a substitute swapped
    under the name afterwards is a different inode.
    When captured_st is the caller's capture
    observation, the bound inode must be that
    observation's inode. Returns the descriptor,
    or None when no verified binding can be
    established (a symlink cannot be bound without
    following it).
    """
    for _attempt in range(5):
        try:
            fd = os.open(
                name,
                os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                dir_fd=dir_fd)
        except OSError:
            return None
        try:
            bound = os.fstat(fd)
            named = os.stat(name, dir_fd=dir_fd,
                            follow_symlinks=False)
        except OSError:
            os.close(fd)
            return None
        if _entry_id(named) == _entry_id(bound):
            if captured_st is not None and \
                    _stat_id(bound) != _stat_id(captured_st):
                os.close(fd)
                return None
            return fd
        os.close(fd)
    return None


def _restore_captured(dir_fd, trash_name, page_name,
                      expected_id=None, bound_fd=None) -> bool:
    """Put a captured entry back at page_name, if the name is free.

    A hard link restores regular files without
    overwriting anything newer; entries that cannot be
    linked (a directory) go back by rename, but only
    while the destination name is still absent. False
    means the entry could not go back and still sits
    under its captured name. When the caller knows
    which entry it captured, expected_id is that
    identity, observed when the entry was captured:
    a capture name a peer swapped before this call
    is never installed as the captured page, and
    the caller keeps its verified backup instead.
    A caller that bound the captured entry by
    descriptor at capture time passes bound_fd
    (ownership transfers to this call): the held
    descriptor keeps the captured inode alive, so
    an in-place edit after the capture is restored
    with its edited bytes instead of being rejected
    as a replacement, while a substitute swapped
    under the capture name afterwards is a
    different inode the descriptor never names.
    Without a bound descriptor, the capture name is
    bound here and the bound entry must still match
    the full captured identity at the binding
    instant, so a substitute that reused a freed
    inode number before the binding is rejected;
    once bound, identity is the live inode.
    """
    if bound_fd is not None:
        captured_fd = bound_fd
        try:
            bound = os.fstat(captured_fd)
        except OSError:
            os.close(captured_fd)
            return False
        captured_id = _stat_id(bound)
        captured_entry = _entry_id(bound)
        if expected_id is not None and \
                captured_id != tuple(expected_id[:2]):
            os.close(captured_fd)
            return False
    else:
        try:
            captured_st = os.stat(
                trash_name, dir_fd=dir_fd, follow_symlinks=False)
        except OSError:
            return False
        captured_id = _stat_id(captured_st)
        captured_entry = _entry_id(captured_st)
        if expected_id is not None and \
                not _entry_matches(captured_st, expected_id):
            return False
        # Bind the captured entry by descriptor and
        # publish that descriptor: linking the pathname
        # after recording its identity would install
        # whatever a peer swapped under the capture name
        # in between, and a post-link check cannot undo
        # that installation. The bound entry must match
        # the full captured identity at this binding
        # instant: a substitute recreated under the
        # capture name between the stat above and this
        # open may reuse the freed inode number, but it
        # does not reproduce the captured entry's size
        # and mtime. Once bound, the held descriptor
        # excludes inode reuse, so later checks use the
        # live inode and an in-place edit during the
        # restore is restored, not rejected.
        try:
            captured_fd = os.open(
                trash_name,
                os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                dir_fd=dir_fd)
        except OSError:
            captured_fd = None
        if captured_fd is not None:
            try:
                bound = os.fstat(captured_fd)
            except OSError:
                os.close(captured_fd)
                return False
            if _entry_id(bound) != captured_entry:
                os.close(captured_fd)
                return False
    if captured_fd is not None:
        try:
            bound = os.fstat(captured_fd)
            if stat.S_ISREG(bound.st_mode):
                if _link_fd_into(captured_fd, page_name,
                                 dir_fd, captured_id):
                    try:
                        named = os.stat(trash_name, dir_fd=dir_fd,
                                        follow_symlinks=False)
                        if _stat_id(named) == captured_id:
                            os.unlink(trash_name, dir_fd=dir_fd)
                    except OSError:
                        pass
                    return True
                # Descriptor links are unavailable (or
                # the name was taken): while the
                # destination is still absent and the
                # capture name still holds the bound
                # entry, a no-replace rename restores
                # it, verified afterwards. A mismatch
                # after the rename does not prove the
                # rename installed the wrong entry —
                # a peer may have replaced the
                # destination in between — so the
                # destination is never moved back on
                # that evidence alone: the capture is
                # re-established from the bound
                # descriptor and the restore reports
                # incomplete instead.
                try:
                    os.stat(page_name, dir_fd=dir_fd,
                            follow_symlinks=False)
                    return False
                except FileNotFoundError:
                    pass
                except OSError:
                    return False
                try:
                    named = os.stat(trash_name, dir_fd=dir_fd,
                                    follow_symlinks=False)
                    if _stat_id(named) != captured_id:
                        return False
                except OSError:
                    return False
                if not _rename_noreplace(dir_fd, trash_name,
                                         page_name):
                    return False
                try:
                    named = os.stat(page_name, dir_fd=dir_fd,
                                    follow_symlinks=False)
                except OSError:
                    named = None
                if named is not None and \
                        _stat_id(named) == captured_id:
                    return True
                _link_fd_into(captured_fd, trash_name, dir_fd,
                              captured_id)
                return False
            # A directory cannot be hard-linked back, and
            # a plain rename would replace an empty
            # directory a competing writer created after
            # the absence check. Rename without replacing:
            # an occupied destination keeps the captured
            # entry under its captured name. The rename
            # acts on the capture name, so the name is
            # re-verified against the bound inode as
            # the last step before it: a substitute swapped
            # under the capture name is never installed.
            # A verification mismatch after the rename
            # does not prove the rename installed the
            # wrong entry — a peer may have replaced the
            # destination with its own newer entry in
            # between — so the destination is never moved
            # back on that evidence alone: whatever now
            # holds the canonical name stays there, and
            # the restore reports incomplete instead of
            # displacing a newer entry to the capture
            # name and freeing the canonical path for
            # the caller's staged page.
            try:
                os.stat(page_name, dir_fd=dir_fd,
                        follow_symlinks=False)
                return False
            except FileNotFoundError:
                try:
                    named = os.stat(trash_name, dir_fd=dir_fd,
                                    follow_symlinks=False)
                    if _stat_id(named) != captured_id:
                        return False
                except OSError:
                    return False
                if not _rename_noreplace(dir_fd, trash_name,
                                         page_name):
                    return False
                try:
                    named = os.stat(page_name, dir_fd=dir_fd,
                                    follow_symlinks=False)
                except OSError:
                    return False
                return _stat_id(named) == captured_id
            except OSError:
                return False
        finally:
            os.close(captured_fd)
    # The capture cannot be opened without following
    # it (a symlink): link the captured directory
    # entry itself, never its target, and verify the
    # installed entry against the captured symlink's
    # own identity before dropping the capture name
    # or reporting success. A symlink has no in-place
    # edit, so full entry identity stays the check.
    try:
        named = os.stat(trash_name, dir_fd=dir_fd,
                        follow_symlinks=False)
        if _entry_id(named) != captured_entry:
            return False
        os.link(trash_name, page_name,
                src_dir_fd=dir_fd, dst_dir_fd=dir_fd,
                follow_symlinks=False)
    except OSError:
        return False
    try:
        installed = os.stat(page_name, dir_fd=dir_fd,
                            follow_symlinks=False)
        if _entry_id(installed) != captured_entry:
            return False
        named = os.stat(trash_name, dir_fd=dir_fd,
                        follow_symlinks=False)
        if _entry_id(named) == captured_entry:
            os.unlink(trash_name, dir_fd=dir_fd)
    except OSError:
        return False
    return True


def _retain_captured(dir_fd, captured_name, tag,
                     input_ids=None, expected_id=None,
                     bound_fd=None):
    """Keep a captured entry under a .bak- name, verified.

    The retained name is a hard link to the captured
    inode, checked against the captured identity before
    the capture name is dropped, so the entry the note
    names is the entry that was captured. A caller
    that displaced a known entry passes expected_id,
    the identity observed when that entry was
    displaced: retention then binds to that entry
    alone, and a substitute another writer installed
    under the capture name afterwards is preserved
    where it sits but never reported as the displaced
    entry's recovery path. A caller that bound the
    captured entry by descriptor at capture time
    passes bound_fd (ownership transfers to this
    call): the held descriptor keeps the captured
    inode alive, so an in-place edit after the
    capture is retained with its edited bytes
    instead of being rejected as a replacement.
    Without a bound descriptor, the capture name is
    bound here and the bound entry must still match
    the full expected identity at the binding
    instant, so a substitute that reused a freed
    inode number before the binding is rejected;
    once bound, identity is the live inode. When no
    retained link can be made the captured entry
    itself is moved to a .bak- name instead: a
    .trash- capture name is registered scratch, and
    the retry sweep drops a registered .trash- entry
    whose inode has another link, so reporting the
    capture name would name a recovery path the next
    run deletes. A .bak- name is never swept. The
    move is a no-replace rename verified against
    the captured identity; an entry swapped in
    during the move is put back when its name is
    free, or kept under the .bak- name it now
    holds — preserved either way, never deleted, and
    never reported as the captured entry. When
    neither retention operation works, the entry
    stays under its capture name and its registry
    record is dropped, so the retry sweep cannot
    delete the reported recovery path; that fallback
    name is reported only while it still holds the
    captured identity and the record is verified
    gone. Returns the retained name, or None when the
    captured entry no longer exists under a name this
    call can verify: callers must not name a recovery
    path that is not there.
    """
    captured_fd = bound_fd
    if captured_fd is not None:
        try:
            bound = os.fstat(captured_fd)
        except OSError:
            os.close(captured_fd)
            return None
        captured_id = _stat_id(bound)
        if expected_id is not None and \
                captured_id != tuple(expected_id[:2]):
            os.close(captured_fd)
            return None
    else:
        captured_fd = _bind_captured(dir_fd, captured_name)
        if captured_fd is not None:
            try:
                bound = os.fstat(captured_fd)
            except OSError:
                os.close(captured_fd)
                return None
            if expected_id is not None and \
                    not _entry_matches(bound, expected_id):
                # The capture name no longer holds the
                # entry the caller displaced: that entry
                # is not under a name this call can
                # verify, and the substitute now at the
                # capture name is not the caller's to
                # rename or report.
                os.close(captured_fd)
                return None
            captured_id = _stat_id(bound)
    if captured_fd is not None:
        try:
            retained = f".bak-{tag}-{os.urandom(6).hex()}.tmp"
            if _link_fd_into(captured_fd, retained, dir_fd,
                             captured_id):
                try:
                    named = os.stat(captured_name,
                                    dir_fd=dir_fd,
                                    follow_symlinks=False)
                    if _stat_id(named) == captured_id:
                        os.unlink(captured_name,
                                  dir_fd=dir_fd)
                except OSError:
                    pass
                return retained
            # No retained link from the descriptor:
            # move the captured entry itself under a
            # .bak- name, verified by inode before
            # and after the move, so the reported
            # recovery path survives the retry sweep
            # even when the inode has another hard
            # link.
            try:
                named = os.stat(captured_name, dir_fd=dir_fd,
                                follow_symlinks=False)
                if _stat_id(named) != captured_id:
                    return None
            except OSError:
                return None
            moved = f".bak-{tag}-{os.urandom(6).hex()}.tmp"
            if not _rename_noreplace(dir_fd, captured_name,
                                     moved):
                # Neither retention operation worked:
                # the entry stays under its capture
                # name, and dropping its registry
                # record keeps the retry sweep — which
                # deletes registered .trash- entries
                # whose inode has another link — from
                # deleting the reported path. The name
                # is reported only while it still holds
                # the captured inode and the record is
                # verified gone.
                if not _registry_drop(dir_fd, tag,
                                      captured_name,
                                      input_ids):
                    return None
                try:
                    named = os.stat(captured_name,
                                    dir_fd=dir_fd,
                                    follow_symlinks=False)
                except OSError:
                    return None
                return captured_name if _stat_id(named) == \
                    captured_id else None
            try:
                named = os.stat(moved, dir_fd=dir_fd,
                                follow_symlinks=False)
                if _stat_id(named) == captured_id:
                    return moved
            except OSError:
                # The moved name cannot be verified:
                # reporting it would name a recovery
                # path this call cannot prove holds the
                # captured entry.
                return None
            # The entry moved was swapped in after the
            # identity check: put it back without
            # replacing anything, or keep it under
            # the .bak- name it now holds. Either way
            # the substitute is preserved, never
            # deleted — and never reported as the
            # captured entry, whose verified name
            # this call no longer has.
            if _rename_noreplace(dir_fd, moved, captured_name):
                _registry_drop(dir_fd, tag, captured_name,
                               input_ids)
            return None
        finally:
            os.close(captured_fd)
    # The capture cannot be bound by descriptor (a
    # symlink): retain it by name against its full
    # entry identity, which a symlink replacement
    # cannot reproduce.
    try:
        captured_st = os.stat(
            captured_name, dir_fd=dir_fd, follow_symlinks=False)
    except OSError:
        return None
    captured_id = _stat_id(captured_st)
    captured_entry = _entry_id(captured_st)
    if expected_id is not None and \
            not _entry_matches(captured_st, expected_id):
        return None
    retained = f".bak-{tag}-{os.urandom(6).hex()}.tmp"
    linked = False
    try:
        os.link(captured_name, retained,
                src_dir_fd=dir_fd, dst_dir_fd=dir_fd,
                follow_symlinks=False)
        named = os.stat(retained, dir_fd=dir_fd,
                        follow_symlinks=False)
        linked = _entry_id(named) == captured_entry
    except OSError:
        linked = False
    if linked:
        try:
            named = os.stat(captured_name, dir_fd=dir_fd,
                            follow_symlinks=False)
            if _entry_id(named) == captured_entry:
                os.unlink(captured_name, dir_fd=dir_fd)
        except OSError:
            pass
        return retained
    moved = f".bak-{tag}-{os.urandom(6).hex()}.tmp"
    if not _rename_noreplace(dir_fd, captured_name, moved):
        if not _registry_drop(dir_fd, tag, captured_name,
                              input_ids):
            return None
        try:
            named = os.stat(captured_name, dir_fd=dir_fd,
                            follow_symlinks=False)
        except OSError:
            return None
        return captured_name if _entry_id(named) == captured_entry \
            else None
    try:
        named = os.stat(moved, dir_fd=dir_fd,
                        follow_symlinks=False)
        if _entry_id(named) == captured_entry:
            return moved
    except OSError:
        return None
    if _rename_noreplace(dir_fd, moved, captured_name):
        _registry_drop(dir_fd, tag, captured_name, input_ids)
    return None


def _remove_if_id(dir_fd, name, expected_id, tag,
                  input_ids=None) -> bool:
    """Remove name only while it still holds expected_id.

    The entry is first captured under a random scratch
    name and re-verified there: an entry swapped in
    after the caller's check is restored to name (or
    retained and named when it cannot go back), never
    deleted. True only when the expected entry was
    the one removed.
    """
    capture_name = f".trash-{tag}-{os.urandom(6).hex()}.tmp"
    try:
        os.replace(name, capture_name,
                   src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
    except OSError:
        return False
    try:
        captured = os.stat(capture_name, dir_fd=dir_fd,
                           follow_symlinks=False)
    except OSError:
        return False
    _registry_add(dir_fd, tag, capture_name,
                  _stat_id(captured), input_ids)
    if _entry_matches(captured, expected_id):
        try:
            os.unlink(capture_name, dir_fd=dir_fd)
            return True
        except OSError:
            pass
        # The unlink failed: the expected entry
        # survives under the capture name, so this
        # removal did not complete. Put it back
        # under its name (or retain it under a
        # .bak- name) and report False, so a caller
        # never clears its recovery path over an
        # entry that is still there.
        # Bind the captured entry by descriptor so
        # an in-place edit after the capture is
        # restored or retained with its edited
        # bytes, not rejected as a replacement.
        bound_fd = _bind_captured(dir_fd, capture_name,
                                  captured)
        if bound_fd is not None:
            restored = _restore_captured(
                dir_fd, capture_name, name,
                _stat_id(captured), bound_fd=bound_fd)
        else:
            restored = _restore_captured(
                dir_fd, capture_name, name, expected_id)
        if not restored:
            bound_fd = _bind_captured(dir_fd, capture_name,
                                      captured)
            if bound_fd is not None:
                _retain_captured(
                    dir_fd, capture_name, tag, input_ids,
                    expected_id=_stat_id(captured),
                    bound_fd=bound_fd)
            else:
                _retain_captured(
                    dir_fd, capture_name, tag, input_ids,
                    expected_id=expected_id)
        return False
    bound_fd = _bind_captured(dir_fd, capture_name, captured)
    if bound_fd is not None:
        restored = _restore_captured(
            dir_fd, capture_name, name, _stat_id(captured),
            bound_fd=bound_fd)
    else:
        restored = _restore_captured(
            dir_fd, capture_name, name, _entry_id(captured))
    if not restored:
        bound_fd = _bind_captured(dir_fd, capture_name,
                                  captured)
        if bound_fd is not None:
            _retain_captured(
                dir_fd, capture_name, tag, input_ids,
                expected_id=_stat_id(captured),
                bound_fd=bound_fd)
        else:
            _retain_captured(
                dir_fd, capture_name, tag, input_ids,
                expected_id=_entry_id(captured))
    return False


def _capture_owned(dir_fd, page_name, expected_id, tag,
                   input_ids=None):
    """Capture the destination entry only if it is expected_id.

    The destination is bound by descriptor and its
    identity verified from the descriptor; a hard link
    from that descriptor preserves the owned inode
    under a scratch name without moving anything. Only
    then is the destination name freed by rename, and
    the renamed entry is re-verified: a foreign entry
    swapped in during the window goes back to the
    destination, or is retained under a .bak- name
    when it cannot go back — it is never deleted and
    never silently displaced. Returns (status, name):
    "captured" with the scratch name holding the owned
    entry, "gone", "foreign" (destination untouched),
    "foreign_moved" with the retained name,
    "unreadable", or "failed".
    """
    try:
        page_fd = os.open(page_name,
                          os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                          dir_fd=dir_fd)
    except FileNotFoundError:
        return "gone", None
    except OSError:
        return "unreadable", None
    try:
        bound = os.fstat(page_fd)
        if not _entry_matches(bound, expected_id):
            return "foreign", None
        bound_entry = _entry_id(bound)
        bound_id = _stat_id(bound)
        trash_name = f".trash-{tag}-{os.urandom(6).hex()}.tmp"
        try:
            os.link(f"/proc/self/fd/{page_fd}", trash_name,
                    dst_dir_fd=dir_fd)
        except OSError:
            try:
                os.link(page_name, trash_name,
                        src_dir_fd=dir_fd, dst_dir_fd=dir_fd,
                        follow_symlinks=False)
                named = os.stat(trash_name, dir_fd=dir_fd,
                                follow_symlinks=False)
                if _stat_id(named) != bound_id:
                    # The destination was swapped before
                    # the name link: the link moved
                    # nothing, so drop only the extra
                    # name just created, verified. The
                    # destination descriptor is still
                    # held, so the bound inode cannot
                    # be reused and (dev, ino) is the
                    # identity: an in-place edit of
                    # the owned entry is still owned.
                    seen = _stat_id(named)
                    named = os.stat(trash_name, dir_fd=dir_fd,
                                    follow_symlinks=False)
                    if _stat_id(named) == seen:
                        os.unlink(trash_name, dir_fd=dir_fd)
                    return "foreign", None
            except OSError:
                return "failed", None
    finally:
        os.close(page_fd)
    # Record the capture scratch at creation so a later
    # sweep can prove ownership before reconciling it.
    # Without the record the capture is unprovable
    # scratch: freeing the destination name over it
    # would strand the owned entry past an
    # interruption, so the capture stops here and
    # drops only the extra link it just made.
    if not _registry_add(dir_fd, tag, trash_name,
                         expected_id, input_ids):
        try:
            named = os.stat(trash_name, dir_fd=dir_fd,
                            follow_symlinks=False)
            if _stat_id(named) == bound_id:
                os.unlink(trash_name, dir_fd=dir_fd)
        except OSError:
            pass
        return "failed", None
    capture_name = f".trash-{tag}-{os.urandom(6).hex()}.tmp"
    try:
        os.replace(page_name, capture_name,
                   src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
    except FileNotFoundError:
        # The source vanished after the trash link
        # was made: the slot is empty, exactly as
        # in the "gone" case above, so the same
        # withdrawal rule applies — the caller
        # must not reinstate a predecessor over a
        # slot a peer may have deliberately
        # emptied. The trash link is this call's
        # own extra name for the owned inode;
        # dropping it (verified) completes the
        # withdrawal instead of resurrecting the
        # entry under a scratch name.
        try:
            named = os.stat(trash_name, dir_fd=dir_fd,
                            follow_symlinks=False)
            if _stat_id(named) == bound_id:
                os.unlink(trash_name, dir_fd=dir_fd)
        except OSError:
            pass
        return "gone", None
    except OSError:
        try:
            named = os.stat(trash_name, dir_fd=dir_fd,
                            follow_symlinks=False)
            if _stat_id(named) == bound_id:
                os.unlink(trash_name, dir_fd=dir_fd)
        except OSError:
            pass
        return "failed", None
    try:
        captured = os.stat(capture_name, dir_fd=dir_fd,
                           follow_symlinks=False)
    except OSError:
        return "captured", trash_name
    # The trash link keeps the bound inode alive, so
    # (dev, ino) continuity proves the captured entry
    # is the bound one even when its writer edited it
    # in place after the binding.
    if _stat_id(captured) == bound_id:
        try:
            os.unlink(capture_name, dir_fd=dir_fd)
        except OSError:
            pass
        return "captured", trash_name
    # Bind the foreign capture by descriptor so an
    # in-place edit by its writer after the capture
    # is restored or retained with its edited bytes,
    # not rejected as a replacement that strands the
    # canonical path absent.
    bound_fd = _bind_captured(dir_fd, capture_name, captured)
    if bound_fd is not None:
        restored = _restore_captured(
            dir_fd, capture_name, page_name,
            _stat_id(captured), bound_fd=bound_fd)
    else:
        restored = _restore_captured(
            dir_fd, capture_name, page_name,
            _entry_id(captured))
    if restored:
        try:
            named = os.stat(trash_name, dir_fd=dir_fd,
                            follow_symlinks=False)
            if _stat_id(named) == bound_id:
                os.unlink(trash_name, dir_fd=dir_fd)
        except OSError:
            pass
        return "foreign", None
    bound_fd = _bind_captured(dir_fd, capture_name, captured)
    if bound_fd is not None:
        return "foreign_moved", _retain_captured(
            dir_fd, capture_name, tag, input_ids,
            expected_id=_stat_id(captured),
            bound_fd=bound_fd)
    return "foreign_moved", _retain_captured(
        dir_fd, capture_name, tag, input_ids,
        expected_id=_entry_id(captured))


def _link_fd_into(fd, page_name, dir_fd, expected_id) -> bool:
    """Publish the file behind fd at page_name, verified.

    The entry is created from the descriptor itself, so
    the name can only ever name the bound inode; the
    result is then checked against the expected
    identity. False covers a name already taken, a
    descriptor with no linkable name, and an entry
    swapped after the link.
    """
    try:
        bound_id = _stat_id(os.fstat(fd))
    except OSError:
        return False
    try:
        os.link(f"/proc/self/fd/{fd}", page_name, dst_dir_fd=dir_fd)
    except OSError:
        return False
    try:
        named = os.stat(page_name, dir_fd=dir_fd,
                        follow_symlinks=False)
    except OSError:
        return False
    # The installed entry must be the descriptor's
    # own inode: the descriptor is held throughout,
    # so that inode cannot die and its number cannot
    # be reused by a substitute swapped onto the
    # name after the link. Size and mtime are not
    # part of the check: an in-place edit through
    # another descriptor moves them without changing
    # the inode the link installed.
    return _stat_id(named) == bound_id and \
        _entry_matches(named, expected_id)


def _retain_backup_name(dir_fd, backup_fd, backup_id,
                        tag):
    """Keep the previous page reachable under a backup name.

    Linking the recovery descriptor is preferred;
    when the backup inode has lost every name, a
    descriptor link cannot resurrect it, so the
    verified bytes are copied to a fresh backup
    name instead. Returns (name, retained_id) —
    the retained copy's own identity, so callers
    can verify the name still holds it before
    reporting it — or (None, None). A copy whose
    exclusive creation is rejected was never this
    call's entry and is never unlinked; a partial
    copy is cleaned up only while the name still
    holds the inode this call created.
    """
    retained = f".bak-{tag}-{os.urandom(6).hex()}.tmp"
    if _link_fd_into(backup_fd, retained, dir_fd, backup_id):
        return retained, backup_id
    try:
        os.lseek(backup_fd, 0, os.SEEK_SET)
        data = _read_fd(backup_fd)
        fd = os.open(retained,
                     os.O_CREAT | os.O_EXCL | os.O_RDWR
                     | os.O_NOFOLLOW,
                     0o600, dir_fd=dir_fd)
    except OSError:
        return None, None
    copy_id = None
    try:
        copy_id = _stat_id(os.fstat(fd))
        view = memoryview(data)
        while view:
            view = view[os.write(fd, view):]
        os.lseek(fd, 0, os.SEEK_SET)
        if _hash_fd(fd) != hashlib.sha256(data).hexdigest():
            raise OSError("backup copy differs")
        os.fsync(fd)
    except OSError:
        os.close(fd)
        if copy_id is not None:
            try:
                named = os.stat(retained, dir_fd=dir_fd,
                                follow_symlinks=False)
                if _stat_id(named) == copy_id:
                    os.unlink(retained, dir_fd=dir_fd)
            except OSError:
                pass
        return None, None
    os.close(fd)
    return retained, copy_id


def _restore_from_copy(dir_fd, page_name, backup_fd, tag,
                       input_ids=None) -> bool:
    """Restore the backup's bytes through a verified copy.

    The copy is written and re-read through its own
    descriptor, then published from that descriptor:
    the entry installed at page_name is the copy this
    rollback wrote, never whatever a substituted
    scratch name holds. There is no name-based
    fallback: when the descriptor link is
    unavailable, recovery fails without touching
    the destination.
    """
    copy_name = f".tmp-{tag}-{os.urandom(6).hex()}.tmp"
    copy_id = None
    try:
        os.lseek(backup_fd, 0, os.SEEK_SET)
        data = _read_fd(backup_fd)
        copy_fd = os.open(
            copy_name,
            os.O_CREAT | os.O_EXCL | os.O_RDWR | os.O_NOFOLLOW,
            0o600, dir_fd=dir_fd)
        try:
            # Track the scratch inode from creation: a
            # failed write still cleans up exactly this
            # partial copy, never a substitute.
            copy_id = _stat_id(os.fstat(copy_fd))
            _registry_add(dir_fd, tag, copy_name, copy_id,
                          input_ids)
            view = memoryview(data)
            while view:
                view = view[os.write(copy_fd, view):]
            os.lseek(copy_fd, 0, os.SEEK_SET)
            if _hash_fd(copy_fd) != hashlib.sha256(data).hexdigest():
                return False
            # Publish only from the descriptor: the
            # installed entry is then the verified copy
            # itself. A name-based link cannot prove
            # that — a writer replacing page_name before
            # the post-link stat would hand the removal
            # the writer's inode — so when the
            # descriptor link is unavailable, recovery
            # fails without touching the destination.
            return _link_fd_into(copy_fd, page_name, dir_fd,
                                 copy_id)
        finally:
            os.close(copy_fd)
    except OSError:
        return False
    finally:
        if copy_id is not None:
            try:
                entry = os.stat(copy_name, dir_fd=dir_fd,
                                follow_symlinks=False)
                if _stat_id(entry) == copy_id:
                    os.unlink(copy_name, dir_fd=dir_fd)
            except OSError:
                pass


def _unlink_backup_if_redundant(dir_fd, page_name,
                                backup_name, backup_id,
                                tag,
                                page_must_hold_backup=True,
                                input_ids=None) -> bool:
    """Drop the backup name only while it is redundant.

    The backup link is redundant only while the
    previous page still sits at the destination:
    by default the destination must still hold
    the backup inode itself. A rollback that
    restored the previous page through a verified
    copy has already established redundancy and
    passes page_must_hold_backup=False; the removal
    below still binds to the inspected backup inode.

    The backup name is captured under a fresh scratch
    name with a no-replace rename (never a plain
    rename onto a name merely observed absent), the
    captured entry is bound by descriptor and its
    identity verified from the descriptor, then
    captured again under another fresh name and
    re-verified there. The verified entry is then
    retired under a fresh registered scratch name
    instead of unlinked: POSIX cannot unlink by
    inode, and a link-count drop cannot prove the
    name unlinked held the backup — a
    rename-overwrite of the name drops the count by
    the same one, so the check would bless deleting
    a substitute. The next run's sweep removes the
    retired name only after re-proving ownership
    (registry identity plus another link on the
    inode); a sole-name retired entry is preserved
    for the operator rather than deleted on
    unproven ownership. Any mismatch restores the
    entry — back to the backup name with a
    no-replace rename, or retained under a .bak-
    recovery name when that name was taken meanwhile
    (a plain rename after an absence check would
    replace an entry created in between). True only
    when the verified backup entry was retired.
    """
    if backup_name is None or backup_id is None:
        return False
    if page_must_hold_backup:
        try:
            named = os.stat(page_name, dir_fd=dir_fd,
                            follow_symlinks=False)
            if _stat_id(named) != backup_id:
                return False
        except OSError:
            return False
    scratch = None
    for _ in range(8):
        candidate = f".trash-{tag}-{os.urandom(6).hex()}.tmp"
        if _rename_noreplace(dir_fd, backup_name, candidate):
            scratch = candidate
            break
    if scratch is None:
        # No no-replace capture: the backup name is
        # left exactly as it sits rather than moved
        # with a plain rename.
        return False

    def restore(entry_name):
        # Put a captured entry back without replacing
        # anything; when the backup name was taken
        # meanwhile, retain it under a .bak- recovery
        # name instead of renaming over the occupant.
        if not _rename_noreplace(dir_fd, entry_name,
                                 backup_name):
            _retain_captured(dir_fd, entry_name, tag,
                             input_ids)

    held_fd = None
    try:
        try:
            try:
                # O_NONBLOCK: a FIFO substituted at the
                # scratch name must fail the identity
                # check, not block the open waiting for
                # a writer while the folder lock is held.
                held_fd = os.open(scratch,
                                  os.O_RDONLY | os.O_NOFOLLOW
                                  | os.O_NONBLOCK,
                                  dir_fd=dir_fd)
            except OSError:
                # A write-only previous page cannot be
                # opened for reading; an O_PATH
                # descriptor still binds its identity
                # and link count for verification.
                held_fd = os.open(scratch,
                                  os.O_PATH | os.O_NOFOLLOW,
                                  dir_fd=dir_fd)
            verified = _stat_id(os.fstat(held_fd)) == backup_id
            if verified and page_must_hold_backup:
                named = os.stat(page_name, dir_fd=dir_fd,
                                follow_symlinks=False)
                verified = _stat_id(named) == backup_id
        except OSError:
            verified = False
        if not verified:
            restore(scratch)
            return False
        # Capture again under a fresh name so the
        # unlink targets the entry verified at that
        # name, bound by the descriptor opened on it.
        final = None
        for _ in range(8):
            candidate = f".trash-{tag}-{os.urandom(6).hex()}.tmp"
            if _rename_noreplace(dir_fd, scratch, candidate):
                final = candidate
                break
        if final is None:
            restore(scratch)
            return False
        final_fd = None
        try:
            try:
                try:
                    # Nonblocking for the same reason as
                    # the scratch open above: identity
                    # is read from the descriptor, and a
                    # substituted FIFO must not stall it.
                    final_fd = os.open(final,
                                       os.O_RDONLY | os.O_NOFOLLOW
                                       | os.O_NONBLOCK,
                                       dir_fd=dir_fd)
                except OSError:
                    final_fd = os.open(final,
                                       os.O_PATH | os.O_NOFOLLOW,
                                       dir_fd=dir_fd)
                held = os.fstat(final_fd)
                named = os.stat(final, dir_fd=dir_fd,
                                follow_symlinks=False)
                verified = _stat_id(held) == backup_id \
                    and _stat_id(named) == backup_id
                if verified and page_must_hold_backup:
                    named = os.stat(page_name, dir_fd=dir_fd,
                                    follow_symlinks=False)
                    verified = _stat_id(named) == backup_id
            except OSError:
                verified = False
            if not verified:
                restore(final)
                return False
            # Retire the verified entry under a fresh
            # registered scratch name (see the
            # docstring): the rename target is
            # re-verified before the retirement is
            # reported, and a substitute swapped in
            # during the rename is restored, never
            # retired as the backup.
            retired = None
            for _ in range(8):
                candidate = f".trash-{tag}-{os.urandom(6).hex()}.tmp"
                if _rename_noreplace(dir_fd, final, candidate):
                    retired = candidate
                    break
            if retired is None:
                restore(final)
                return False
            try:
                named = os.stat(retired, dir_fd=dir_fd,
                                follow_symlinks=False)
                if _stat_id(named) != backup_id:
                    restore(retired)
                    return False
            except OSError:
                restore(retired)
                return False
            _registry_add(dir_fd, tag, retired, backup_id,
                          input_ids)
            return True
        finally:
            if final_fd is not None:
                os.close(final_fd)
    finally:
        if held_fd is not None:
            os.close(held_fd)


def _own_draft_structure(data: bytes) -> bool:
    """True when data carries this render's fixed structure.

    Title, region, editions, counts, method and
    files sections, and the closing provenance note.
    Structure alone never proves ownership — a person
    can edit a generated draft's Method section, and
    another workflow can reuse the template — so this
    check only ever narrows a byte-exact publication
    record match, never replaces it.
    """
    text = data.decode("utf-8", "replace")
    return (
        text.startswith("# ")
        and "\n\nRegion: " in text
        and "\n\nEditions: " in text
        and "\n\nPlanned generators: " in text
        and "\n\n## Method\n" in text
        and "\n\n## Files\n\n| File | sha256 |\n|---|---|\n" in text
        and "do not by themselves prove the figures" in text)


def _is_own_draft(fd) -> bool:
    """True when fd holds a page with this tool's structure.

    An unreadable or oversized previous page is not
    verified, so its backup is retained too.
    """
    try:
        os.lseek(fd, 0, os.SEEK_SET)
        data = _read_fd_limited(fd, 8388608)
    except OSError:
        return False
    if data is None:
        return False
    return _own_draft_structure(data)


def _published_record_name(tag: str) -> str:
    return f".audit-page-published-{tag}"


def _record_key_path() -> Path:
    configured = os.environ.get("XDG_CONFIG_HOME")
    base = Path(configured) if configured else Path.home() / ".config"
    return base / "audit-page" / "record.key"


def _record_key(create: bool):
    """The publication record's HMAC key, held outside the output dir.

    The record lives in a shared output folder, so
    its digest alone proves nothing: a participant
    who can write the folder could forge a record
    matching a foreign draft and have its backup
    retired. The key lives in the operator's config
    directory instead, where folder writers cannot
    reach it. None when the key cannot be read (or,
    with create, cannot be created): callers fail
    safe and retain predecessors.
    """
    path = _record_key_path()
    try:
        # O_NONBLOCK: a writerless FIFO at the key
        # pathname must not stall the open before
        # fstat can reject it as not a regular
        # file. A regular key reads normally.
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW
                     | os.O_NONBLOCK)
    except FileNotFoundError:
        if not create:
            return None
        # Build the key in a private temporary
        # file and install it only after the
        # complete write succeeds: a short or
        # failed write must never leave a
        # truncated key at the final name, where
        # its mere existence would block every
        # later creation retry. os.link installs
        # without replacing an existing key.
        try:
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            tmp_name = f".record.key.tmp-{os.getpid()}-{os.urandom(6).hex()}"
            tmp = path.parent / tmp_name
            fd = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY,
                         0o600)
        except OSError:
            return None
        try:
            try:
                payload = (os.urandom(32).hex() + "\n").encode("ascii")
                written = 0
                while written < len(payload):
                    count = os.write(fd, payload[written:])
                    if count <= 0:
                        raise OSError("short write on record key")
                    written += count
                os.fsync(fd)
            except OSError:
                return None
            # Close exactly once, and treat a close
            # error as an unavailable key: Linux can
            # report delayed I/O errors on close, so
            # a failed close means the key bytes may
            # not be durable and must not be
            # installed. The finally below removes
            # the temporary file on every path, and
            # the no-replace install runs only after
            # the write, sync, and close all succeed.
            close_fd, fd = fd, None
            try:
                os.close(close_fd)
            except OSError:
                return None
            try:
                os.link(tmp, path)
            except FileExistsError:
                pass
            except OSError:
                return None
            return _record_key(create=False)
        finally:
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
            try:
                os.unlink(tmp)
            except OSError:
                pass
    except OSError:
        return None
    try:
        if stat.S_ISREG(os.fstat(fd).st_mode):
            data = _read_fd_limited(fd)
        else:
            data = None
    except OSError:
        data = None
    # Close exactly once, and treat a close error
    # as an unavailable key on the read side too:
    # the creation path already refuses to install
    # a key whose close failed, because a delayed
    # I/O error reported on close means the bytes
    # may not be durable. Returning the decoded key
    # here would let the record read trust a
    # record, and the record write update one,
    # under a key this run cannot rely on. Never
    # retry close(): the descriptor is released
    # whether or not the call reports an error.
    try:
        os.close(fd)
    except OSError:
        return None
    if data is None:
        return None
    text = data.decode("ascii", "replace").strip()
    if len(text) != 64 or any(
            char not in "0123456789abcdef" for char in text):
        return None
    return bytes.fromhex(text)


def _record_workspace_id(dir_fd):
    """The publication workspace dir_fd names, as dev:ino.

    The record key is the operator's, shared by
    every work root that configures it, so a MAC
    over the page name and digest alone proves
    only that the configured key authenticated
    those bytes somewhere — not that this
    workspace published them. A record carried
    in from another root would verify for a
    byte-identical predecessor owned by a
    different workflow. Binding the record to
    the output directory's own identity makes it
    prove publication in this workspace; a
    record bound elsewhere proves nothing here,
    and its predecessor is retained instead of
    retired. None when the identity cannot be
    read: callers fail safe the same way.
    """
    try:
        bound = os.fstat(dir_fd)
    except OSError:
        return None
    return f"{bound.st_dev}:{bound.st_ino}"


def _record_mac(key: bytes, tag: str, digest: str,
                workspace: str, instance: str = "") -> str:
    body = f"{tag}\n{digest}\n{workspace}"
    if instance:
        body += f"\n{instance}"
    return hmac.new(
        key, body.encode("utf-8"),
        hashlib.sha256).hexdigest()


def _record_id_pair(text):
    """(dev, ino) from a record id field, or None.

    Record id fields are written as ASCII decimal
    pairs. ``str.isdigit`` also accepts other
    Unicode digits (for example "²"), which
    ``int`` then rejects with ValueError: a
    malformed record must simply prove nothing,
    never abort the publication that read it.
    Each field is bounded to the width of a
    64-bit device or inode number.
    """
    parts = text.split(":")
    if len(parts) != 2:
        return None
    values = []
    for part in parts:
        if not 1 <= len(part) <= 20 or any(
                char not in "0123456789"
                for char in part):
            return None
        values.append(int(part))
    return values[0], values[1]


def _published_record_parse(dir_fd, tag):
    """(digest, instance_id) of the last recorded publication.

    The record is written after a successful
    publication and carries this tool's header for
    the tag: a file without that header is workspace
    content, not this tool's state, and proves
    nothing. instance_id is the (dev, ino) of the
    page instance that publication installed, so
    retirement can tell the workflow's own
    replacement from a byte-identical file another
    workflow installed at the same name: bytes
    alone cannot distinguish the two instances.
    A legacy record without the instance line
    proves its digest only and returns instance
    None, which never verifies a predecessor for
    retirement. None when no usable record exists
    — a missing record never verifies a previous
    page, so its backup is retained instead of
    retired.
    """
    try:
        fd = os.open(_published_record_name(tag),
                     os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                     dir_fd=dir_fd)
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        data = _read_fd_limited(fd)
    except OSError:
        return None
    finally:
        try:
            os.close(fd)
        except OSError:
            pass
    if data is None:
        return None
    lines = [line for line in
             data.decode("utf-8", "replace").splitlines()
             if line.strip()]
    if len(lines) not in (4, 5) or \
            lines[0] != f"# audit-page published {tag}":
        return None
    digest = lines[1].strip()
    if len(digest) != 64 or any(
            char not in "0123456789abcdef" for char in digest):
        return None
    # Workspace binding: the third line names
    # the output directory this record was
    # published in, and the MAC covers it. The
    # key is the operator's, shared across work
    # roots, so an authentic record from another
    # root must still prove nothing here: only
    # a record bound to this workspace's own
    # identity vouches for a predecessor.
    workspace = lines[2].strip()
    if _record_id_pair(workspace) is None:
        return None
    if workspace != _record_workspace_id(dir_fd):
        return None
    instance = ""
    instance_id = None
    mac = lines[-1].strip()
    if len(lines) == 5:
        instance = lines[3].strip()
        instance_id = _record_id_pair(instance)
        if instance_id is None:
            return None
    # Provenance: the record's last line is an
    # HMAC under a key held outside the output
    # folder. A forged, legacy, or unverifiable
    # record proves nothing, so the predecessor
    # is retained instead of retired.
    # A malformed MAC field (non-ASCII, wrong
    # length) is not a mismatch to compare:
    # compare_digest raises TypeError on
    # non-ASCII str input instead of returning
    # False. Reject anything that is not exactly
    # 64 lowercase hex characters first, so a
    # malformed record simply proves nothing
    # and publication proceeds retaining the
    # predecessor.
    if len(mac) != 64 or any(
            char not in "0123456789abcdef" for char in mac):
        return None
    key = _record_key(create=False)
    if key is None or not hmac.compare_digest(
            mac, _record_mac(key, tag, digest, workspace,
                             instance)):
        return None
    return digest, instance_id


def _published_record_read(dir_fd, tag):
    """The sha256 of the last page this tool published."""
    parsed = _published_record_parse(dir_fd, tag)
    return parsed[0] if parsed is not None else None


def _published_record_write(dir_fd, tag, digest,
                            input_ids=None,
                            page_id=None) -> None:
    """Record a successful publication's page hash.

    Best-effort and fail-safe: a record that cannot
    be written only makes the next run retain the
    previous page's backup instead of retiring it.
    An existing file without this tool's header is
    another workflow's file and is never clobbered.
    """
    key = _record_key(create=True)
    if key is None:
        # Without the key no verifiable record can
        # be written; the next run retains instead.
        return
    workspace = _record_workspace_id(dir_fd)
    if workspace is None:
        # Without this workspace's identity no
        # record written here could prove
        # publication here; retain instead.
        return
    name = _published_record_name(tag)

    def occupant_is_ours(fd) -> bool:
        # Ownership parity with the read side: a
        # header alone does not prove this tool
        # wrote the occupant — a writable file
        # from another workflow in a shared
        # output folder can carry the header, and
        # an authentic record from another work
        # root can carry a valid MAC. Replace
        # only a record whose MAC verifies under
        # the key held outside the folder AND
        # whose workspace binding names this
        # workspace: the record's contents prove
        # what was authenticated, the binding
        # proves whose record it is. An unproven
        # occupant is left exactly as it sits
        # and the next run retains instead of
        # retiring. Malformed records are never
        # eligible for replacement.
        bound = os.fstat(fd)
        if not stat.S_ISREG(bound.st_mode):
            return False
        if input_ids and _stat_id(bound) in input_ids:
            # The record file is itself verified
            # evidence for this run: rewriting it
            # would invalidate the evidence the
            # hash gate just accepted, so it is
            # left exactly as it sits.
            return False
        data = _read_fd_limited(fd)
        if data is None:
            return False
        lines = [line for line in
                 data.decode("utf-8", "replace").splitlines()
                 if line.strip()]
        if len(lines) not in (4, 5) or \
                lines[0] != f"# audit-page published {tag}":
            return False
        occupant_digest = lines[1].strip()
        occupant_workspace = lines[2].strip()
        occupant_instance = lines[3].strip() \
            if len(lines) == 5 else ""
        occupant_mac = lines[-1].strip()
        if len(occupant_digest) != 64 or any(
                char not in "0123456789abcdef"
                for char in occupant_digest):
            return False
        if occupant_workspace != workspace:
            return False
        if len(occupant_mac) != 64 or any(
                char not in "0123456789abcdef"
                for char in occupant_mac):
            return False
        if occupant_instance:
            if _record_id_pair(occupant_instance) is None:
                return False
        return hmac.compare_digest(
            occupant_mac,
            _record_mac(key, tag, occupant_digest,
                        occupant_workspace,
                        occupant_instance))

    fd = None
    tmp_fd = None
    tmp_name = None
    tmp_id = None
    try:
        occupant_id = None
        try:
            fd = os.open(name,
                         os.O_RDONLY | os.O_NOFOLLOW
                         | os.O_NONBLOCK,
                         dir_fd=dir_fd)
        except FileNotFoundError:
            fd = None
        if fd is not None:
            if not occupant_is_ours(fd):
                return
            occupant_id = _stat_id(os.fstat(fd))
            os.close(fd)
            fd = None
        # Write and verify the complete replacement
        # before installing it. Truncating the
        # occupant first and writing unchecked
        # could leave a partial record the
        # ownership guard then rejects on every
        # retry, even after the write fault is
        # gone: the previous valid record is
        # preserved until a verified replacement
        # is ready to install.
        instance = (f"{page_id[0]}:{page_id[1]}"
                    if page_id is not None else "0:0")
        payload = (f"# audit-page published {tag}\n"
                   f"{digest}\n{workspace}\n{instance}\n"
                   f"{_record_mac(key, tag, digest, workspace, instance)}\n"
                   ).encode("utf-8")
        tmp_name = (f".audit-page-published-{tag}.tmp-"
                    f"{os.getpid()}-{os.urandom(6).hex()}")
        tmp_fd = os.open(tmp_name,
                         os.O_CREAT | os.O_EXCL | os.O_RDWR
                         | os.O_NOFOLLOW,
                         0o600, dir_fd=dir_fd)
        tmp_id = _stat_id(os.fstat(tmp_fd))
        written = 0
        while written < len(payload):
            count = os.write(tmp_fd, payload[written:])
            if count <= 0:
                raise OSError("short write on record")
            written += count
        os.fsync(tmp_fd)
        os.lseek(tmp_fd, 0, os.SEEK_SET)
        if _read_fd_limited(tmp_fd) != payload:
            raise OSError("record replacement differs")
        # Install from the descriptor that passed
        # readback, never by the staging name alone:
        # a name swapped after verification would
        # install unchecked bytes. The descriptor
        # stays open until the record name holds
        # the verified inode.
        if occupant_id is None:
            if _link_fd_into(tmp_fd, name, dir_fd, tmp_id):
                return
            try:
                fd = os.open(name,
                             os.O_RDONLY | os.O_NOFOLLOW
                             | os.O_NONBLOCK,
                             dir_fd=dir_fd)
            except FileNotFoundError:
                # No occupant and the descriptor
                # link failed: leave no record
                # rather than install by name.
                return
            if not occupant_is_ours(fd):
                return
            occupant_id = _stat_id(os.fstat(fd))
            os.close(fd)
            fd = None
        # Replace only the occupant whose ownership
        # was verified, bound by descriptor: capture
        # the occupant through its descriptor (a
        # foreign entry swapped in after the check
        # is left untouched or restored), then link
        # the verified replacement from its own
        # descriptor into the freed name. A name
        # exchange cannot tell a staging-name swap
        # from a newer occupant installed after the
        # exchange, and reversing it could move
        # that newer record off the record path;
        # the descriptor capture distinguishes both:
        # whatever holds the name at capture time
        # decides, and a newer occupant arriving
        # after the capture blocks the no-replace
        # link and stays, with the displaced
        # occupant restored or retained under a
        # verified name.
        status, trash_name = _capture_owned(
            dir_fd, name, occupant_id, tag, input_ids)
        if status == "gone":
            # The occupant vanished after
            # verification: the slot is empty, so
            # the replacement may take it; a newer
            # occupant arriving first blocks the
            # no-replace link and stays.
            _link_fd_into(tmp_fd, name, dir_fd, tmp_id)
            return
        if status != "captured":
            return
        if _link_fd_into(tmp_fd, name, dir_fd, tmp_id):
            _remove_if_id(dir_fd, trash_name,
                          occupant_id, tag, input_ids)
            return
        if not _restore_captured(dir_fd, trash_name, name,
                                 occupant_id):
            _retain_captured(dir_fd, trash_name, tag,
                             input_ids,
                             expected_id=occupant_id)
    except OSError:
        pass
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        if tmp_fd is not None:
            try:
                os.close(tmp_fd)
            except OSError:
                pass
        if tmp_name is not None and tmp_id is not None:
            _remove_if_id(dir_fd, tmp_name, tmp_id, tag,
                          input_ids)


def _bytes_match_digest(data, digest) -> bool:
    """True when data is an own draft hashing to digest."""
    return data is not None and _own_draft_structure(data) \
        and hashlib.sha256(data).hexdigest() == digest


def _previous_page_verdict(fd, dir_fd, tag):
    """True, False, or None for fd as an own previous draft.

    True: the exact bytes hash to the last publication
    this tool recorded for the tag and carry the
    render's structure. False: the bytes were read and
    confirmed not to match (no own-draft structure, or
    a digest the record does not vouch for). None:
    the check could not complete — the bytes or the
    publication record could not be read — so no
    mismatch is confirmed and callers must not treat
    the entry as proven foreign.
    """
    try:
        os.lseek(fd, 0, os.SEEK_SET)
        data = _read_fd_limited(fd, 8388608)
    except OSError:
        return None
    if data is None:
        return None
    if not _own_draft_structure(data):
        return False
    recorded = _published_record_parse(dir_fd, tag)
    if recorded is None:
        return None
    digest, instance_id = recorded
    if instance_id is None:
        # A legacy record proves bytes, not the
        # instance: a byte-identical replacement
        # another workflow installed cannot be
        # told from the original publication, so
        # no mismatch is confirmed either way.
        return None
    try:
        bound_id = _stat_id(os.fstat(fd))
    except OSError:
        return None
    if bound_id != instance_id:
        return False
    return hashlib.sha256(data).hexdigest() == digest


def _previous_page_verified(fd, dir_fd, tag) -> bool:
    """True when fd holds this tool's own previous draft.

    Ownership is the publication record, not the
    Markdown structure: the previous page's exact
    bytes must hash to the last successful
    publication this tool recorded for the tag, and
    carry the render's structure besides. A draft a
    person edited after publication, a page another
    workflow rendered from the same template, and a
    page with no record behind it are all foreign
    for retirement purposes: their backups are
    retained for recovery instead of retired.
    """
    return _previous_page_verdict(fd, dir_fd, tag) is True


def _captured_bytes_match(dir_fd, name, expected_id,
                          expected_digest) -> bool:
    """True when name still holds the verified bytes.

    The backup is a hard link, not a snapshot: an
    in-place edit after the previous page was verified
    changes the bytes behind every name without
    changing the inode. Retirement re-reads the
    captured entry and requires the exact digest that
    verification vouched for; an unreadable entry
    confirms nothing and is preserved.
    """
    try:
        fd = os.open(name,
                     os.O_RDONLY | os.O_NOFOLLOW
                     | os.O_NONBLOCK,
                     dir_fd=dir_fd)
    except OSError:
        return False
    try:
        bound = os.fstat(fd)
        if not stat.S_ISREG(bound.st_mode) or \
                _stat_id(bound) != expected_id:
            return False
        data = _read_fd_limited(fd, 8388608)
    except OSError:
        return False
    finally:
        os.close(fd)
    return _bytes_match_digest(data, expected_digest)


def _retire_backup_name(dir_fd, backup_name, backup_id,
                        tag, input_ids=None,
                        expected_digest=None) -> bool:
    """Retire a verified own-draft backup name.

    The name is first captured under a fresh random
    scratch name with a no-replace rename and its
    identity verified there, so the unlink targets
    the entry verified at that name rather than
    whatever a same-folder writer swapped under the
    backup name after a stat. A mismatch is put back
    under the backup name without replacing anything,
    or retained under a recovery name when that name
    was taken meanwhile — preserved, never deleted.
    The residual race is name-based and documented,
    not claimed away: POSIX cannot unlink by inode,
    so a writer that discovers the random scratch
    name (48 bits, never published) and swaps it
    between the verification and the unlink could
    still lose that entry; the capture narrows the
    window from the published backup name to an
    unguessable one. True only when the verified
    backup entry was retired.
    """
    scratch = None
    for _ in range(8):
        candidate = f".trash-{tag}-{os.urandom(6).hex()}.tmp"
        if _rename_noreplace(dir_fd, backup_name, candidate):
            scratch = candidate
            break
    if scratch is None:
        return False
    try:
        named = os.stat(scratch, dir_fd=dir_fd,
                        follow_symlinks=False)
    except FileNotFoundError:
        # The captured entry is already gone from the
        # scratch name: nothing verified remains to
        # retire, and the backup name no longer holds
        # the backup either.
        return True
    except OSError:
        # Any other stat failure proves nothing about
        # the captured entry: retirement is
        # unconfirmed, so the caller keeps its
        # capture and establishes the recovery name
        # from the bound backup descriptor instead of
        # reporting success over a stranded page.
        return False
    if _stat_id(named) == backup_id:
        if expected_digest is not None and not \
                _captured_bytes_match(
                    dir_fd, scratch, backup_id,
                    expected_digest):
            # The bytes changed after verification (an
            # in-place edit through the hard link keeps
            # the inode) or cannot be re-read: the
            # earlier digest verdict no longer vouches
            # for what this name holds, so the entry is
            # preserved through the mismatch path below
            # and retained by the caller instead.
            pass
        else:
            try:
                os.unlink(scratch, dir_fd=dir_fd)
                return True
            except OSError:
                pass
    if not _rename_noreplace(dir_fd, scratch, backup_name):
        _retain_captured(dir_fd, scratch, tag, input_ids,
                         expected_id=_stat_id(named))
    return False


def _previous_page_recovery(dir_fd, backup_name,
                            backup_id, backup_fd, tag,
                            captured_name=None,
                            input_ids=None):
    """A verified name holding the previous page, and its identity.

    Returns (name, verified_id): the identity
    the name was verified against — the backup
    inode for a backup or capture name, the
    retained copy's own identity for a copy
    retained from the recovery descriptor.
    Callers carry that identity into their own
    later checks instead of re-deriving it from
    a fresh stat, which would adopt a
    replacement's identity as its own proof.
    The backup name and a capture name are named
    only while they still hold the backup inode;
    when both are lost, the previous page is
    retained from its recovery descriptor and the
    retained name is verified against the
    retention's own identity. (None, None) means
    the previous page could not be kept under a
    verified name, and callers must say so
    instead of naming a file that is not there.
    """
    backup_hash = None
    if backup_fd is not None and backup_id is not None:
        try:
            bound = os.fstat(backup_fd)
            if stat.S_ISREG(bound.st_mode) and \
                    _stat_id(bound) == backup_id:
                backup_hash = _hash_fd_from_start(backup_fd)
        except OSError:
            backup_hash = None
    if backup_id is not None:
        for candidate in (backup_name, captured_name):
            if candidate is None:
                continue
            # Verified by content when the recovery
            # descriptor's hash is known: a substitute
            # recreated under the candidate name can
            # reuse the backup inode's number once
            # that inode's last name is gone, but it
            # cannot reproduce the previous page's
            # bytes.
            if _name_holds_verified(dir_fd, candidate,
                                    backup_id, backup_hash):
                if _is_scratch_name(candidate, ".trash-", tag):
                    # A registered capture name is retry
                    # scratch: reporting it while its
                    # sweep record stands names a path
                    # the next run can unlink. Report it
                    # only once the record is verified
                    # gone and the name still holds the
                    # backup inode; otherwise fall
                    # through to retention under a .bak-
                    # name, which is never swept.
                    if not _registry_drop(
                            dir_fd, tag, candidate, input_ids):
                        continue
                    if not _name_holds_verified(
                            dir_fd, candidate, backup_id,
                            backup_hash):
                        continue
                return candidate, backup_id
    if backup_fd is not None and backup_id is not None:
        retained, retained_id = _retain_backup_name(
            dir_fd, backup_fd, backup_id, tag)
        if retained is not None and \
                _name_holds_verified(dir_fd, retained,
                                     retained_id, backup_hash):
            return retained, retained_id
    return None, None


def _previous_page_recovery_name(dir_fd, backup_name,
                                 backup_id, backup_fd, tag,
                                 captured_name=None,
                                 input_ids=None):
    """The verified recovery name alone; see _previous_page_recovery."""
    name, _verified_id = _previous_page_recovery(
        dir_fd, backup_name, backup_id, backup_fd, tag,
        captured_name=captured_name, input_ids=input_ids)
    return name


def _rollback_publication(dir_fd, page_name, owned_id,
                          backup_name, backup_id,
                          backup_fd=None, input_ids=None,
                          recovery_name=None,
                          restore_previous=True) -> str:
    """Undo a committed publication, acting only on owned state.

    owned_id is the staged file's identity, bound
    before the commit: this run owns the destination
    only while it still holds that exact entry, so
    ownership is decided from the destination's
    current identity before anything is moved. A
    foreign entry — another writer's update, a
    directory, a FIFO — is left exactly where it
    sits, and the backup is kept for the operator.
    An owned entry is captured under a scratch name
    and re-verified; a capture that turns out foreign
    goes back, and when it cannot go back the note
    says it was moved and names where it is kept.
    The previous page is restored from the recovery
    descriptor bound before the commit (opened and
    verified readable then), linked from the
    descriptor, never moved by its pathname, so a
    substitute planted under the backup name is never
    published. Returns a note naming what the
    rollback did. A backup_fd passed in is closed
    here. With restore_previous False the
    canonical slot was empty when publication
    began and the backup is a recovered capture:
    an empty slot cannot distinguish an
    interrupted fallback from a deliberate
    withdrawal, so rollback removes only this
    run's failed page and leaves the captured
    draft under its capture name instead of
    reinstating it at the canonical path.
    """
    tag = _scratch_tag(page_name)
    if backup_fd is not None:
        try:
            bound = os.fstat(backup_fd)
            usable = stat.S_ISREG(bound.st_mode) and \
                _stat_id(bound) == backup_id
        except OSError:
            usable = False
        if not usable:
            os.close(backup_fd)
            backup_fd = None
    if backup_fd is None and backup_name is not None and \
            backup_id is not None:
        try:
            candidate = os.open(
                backup_name,
                os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                dir_fd=dir_fd)
            bound = os.fstat(candidate)
            if stat.S_ISREG(bound.st_mode) and \
                    _stat_id(bound) == backup_id:
                backup_fd = candidate
            else:
                os.close(candidate)
        except OSError:
            backup_fd = None

    retained_id = None
    # The previous page's content hash, taken from
    # the recovery descriptor while it is held: a
    # name counts as keeping the previous page only
    # while its bound content matches, so a
    # substitute recreated under the name — even one
    # reusing the backup inode's freed number — is
    # never reported as the kept page.
    backup_hash = None
    if backup_fd is not None and backup_id is not None:
        try:
            backup_hash = _hash_fd_from_start(backup_fd)
        except OSError:
            backup_hash = None

    def protected_holds(candidate) -> bool:
        # A candidate name counts as keeping the
        # previous page only while it holds the
        # backup inode — and, when it is a
        # registered .trash- capture, only once its
        # sweep record is verified gone and the
        # name still holds the inode: reporting a
        # still-registered capture would name a
        # path the next run's sweep can unlink.
        # Mirrors _previous_page_recovery_name.
        if candidate is None or backup_id is None:
            return False
        if not _name_holds_verified(dir_fd, candidate,
                                    backup_id, backup_hash):
            return False
        if _is_scratch_name(candidate, ".trash-", tag):
            if not _registry_drop(dir_fd, tag, candidate,
                                  input_ids):
                return False
            if not _name_holds_verified(dir_fd, candidate,
                                        backup_id, backup_hash):
                return False
        return True

    def backup_name_holds() -> bool:
        return protected_holds(backup_name)

    def recovery_holds() -> bool:
        # The caller's extra capture name is a second
        # name for the previous page: while it holds
        # the backup inode (protected from the
        # retry sweep, as above), the page stays
        # reachable even when the backup name was
        # removed and retention from the descriptor
        # fails.
        return protected_holds(recovery_name)

    def ensure_backup_name() -> None:
        """Keep the previous page reachable by name.

        When a peer removed or replaced the backup
        name, the open descriptor may be the previous
        page's only reference: link it to a fresh
        backup name before the descriptor closes, so
        the page stays reachable and the note can
        name where it is.
        """
        nonlocal backup_name, retained_id
        if backup_fd is None or backup_id is None:
            return
        if backup_name_holds() or recovery_holds():
            return
        retained, new_id = _retain_backup_name(
            dir_fd, backup_fd, backup_id, tag)
        if retained is not None:
            # The retained name holds the previous
            # page: the backup inode itself when the
            # link worked, its hash-verified copy
            # when the inode had lost every name.
            # The copy's identity is kept so the
            # note can verify the name still holds
            # that copy before naming it.
            backup_name = retained
            retained_id = new_id

    def kept_note() -> str:
        # Name a location only when it is verified
        # to hold the previous page: by identity,
        # or as the hash-verified retained copy.
        if backup_name_holds():
            return f"the previous page is kept as {backup_name}"
        if recovery_holds():
            return (f"the previous page is kept as "
                    f"{recovery_name}")
        if retained_id is not None and \
                backup_name is not None and \
                _name_holds_verified(dir_fd, backup_name,
                                     retained_id, backup_hash):
            return ("the previous page is kept as "
                    f"{backup_name}")
        if backup_name is not None or backup_id is not None:
            return ("the previous page could not be kept "
                    "under a verified name")
        return "no previous page was backed up"

    def close_backup():
        ensure_backup_name()
        if backup_fd is not None:
            os.close(backup_fd)

    def drop_backup_name():
        # Called only after the previous page was
        # restored at the destination (by link or
        # by verified copy), so redundancy is
        # established; the helper still binds the
        # unlink to the inspected backup inode.
        _unlink_backup_if_redundant(
            dir_fd, page_name, backup_name, backup_id, tag,
            page_must_hold_backup=False,
            input_ids=input_ids)

    if owned_id is None:
        close_backup()
        return ("the destination was changed by another writer "
                "and left untouched; "
                f"{kept_note()}")
    status, trash_name = _capture_owned(
        dir_fd, page_name, owned_id, tag, input_ids)
    if status == "gone":
        # The installed entry disappeared before
        # rollback could capture it: an empty slot
        # cannot distinguish a deliberate
        # withdrawal of the new page from a peer
        # deletion, even when the slot was
        # occupied at the start. Reinstating the
        # previous page would override a
        # withdrawal, so the previous page stays
        # under its verified backup name for an
        # operator decision instead.
        if restore_previous and backup_id is not None:
            close_backup()
            return ("the destination was already gone; "
                    "the previous page was not "
                    "reinstated without an operator "
                    f"decision; {kept_note()}")
        close_backup()
        if not restore_previous and backup_id is not None:
            return ("the destination is already gone; "
                    "the withdrawn draft was not "
                    "reinstated at the canonical path; "
                    f"{kept_note()}")
        return ("the destination is already gone; "
                f"{kept_note()}")
    if status == "unreadable":
        close_backup()
        return ("the destination could not be examined; "
                f"{kept_note()}")
    if status == "foreign":
        close_backup()
        return ("the destination was changed by another writer "
                "and left untouched; "
                f"{kept_note()}")
    if status == "foreign_moved":
        close_backup()
        kept_entry = (f"it is kept as {trash_name}"
                      if trash_name is not None else
                      "it could not be retained under "
                      "a verified name")
        return ("the destination was changed by another writer "
                "and its entry was moved; "
                f"{kept_entry}; "
                f"{kept_note()}")
    if status != "captured":
        close_backup()
        return ("the destination could not be captured; "
                f"{kept_note()}")
    if backup_fd is None:
        try:
            named = os.stat(trash_name, dir_fd=dir_fd,
                            follow_symlinks=False)
            if _stat_id(named) == owned_id:
                os.unlink(trash_name, dir_fd=dir_fd)
        except OSError:
            pass
        if backup_name is not None:
            return f"the failed page was removed; {kept_note()}"
        return "the failed page was removed"
    if not restore_previous:
        # The slot was empty when publication
        # began: remove only this run's failed
        # page and keep the withdrawn draft under
        # its capture name, reachable through the
        # verified backup name, instead of
        # reinstalling it at the canonical path.
        try:
            named = os.stat(trash_name, dir_fd=dir_fd,
                            follow_symlinks=False)
            if _stat_id(named) == owned_id:
                os.unlink(trash_name, dir_fd=dir_fd)
        except OSError:
            pass
        close_backup()
        return ("the failed page was removed; the "
                "withdrawn draft was not reinstated "
                "at the canonical path; "
                f"{kept_note()}")
    restored = _link_fd_into(backup_fd, page_name, dir_fd, backup_id)
    if not restored:
        try:
            os.stat(page_name, dir_fd=dir_fd, follow_symlinks=False)
            page_present = True
        except FileNotFoundError:
            page_present = False
        except OSError:
            page_present = True
        if not page_present:
            restored = _restore_from_copy(
                dir_fd, page_name, backup_fd, tag, input_ids)
    close_backup()
    try:
        named = os.stat(trash_name, dir_fd=dir_fd,
                        follow_symlinks=False)
        if _stat_id(named) == owned_id:
            os.unlink(trash_name, dir_fd=dir_fd)
    except OSError:
        pass
    if not restored:
        return ("the previous page could not be restored; "
                f"{kept_note()}")
    drop_backup_name()
    return "the previous page was restored"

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
    except (RuntimeError, ValueError, OSError):
        return fail(2, {"error": "bad folder"})
    # Anchor the work root and the selected folder in
    # descriptors acquired component by component: the
    # folder name carries no separator, but a symlinked
    # folder can still point outside the root, and a
    # pathname open would bind whatever directory the
    # pathname names at open time rather than the one
    # the containment check approved. From here the
    # summary, the manifests and the listed files are
    # all opened through the folder descriptor, so no
    # pathname swap can move a read outside the folder
    # the gate vouches for.
    try:
        root_fd = _open_root(root)
    except OSError:
        return fail(2, {"error": "bad folder"})
    try:
        folder_fd, folder_dir = _open_input_folder(root, root_fd, folder)
    except OSError:
        os.close(root_fd)
        return fail(2, {"error": "bad folder"})
    try:
        # Identities of every input the gate verifies, so
        # publication can refuse to replace one of them.
        input_ids = set()
        summary, problem = load_summary(folder_dir, folder_fd, input_ids)
        if problem is not None:
            return fail(2, problem)
        manifest, unreadable = read_manifest(folder_dir, folder_fd,
                                             input_ids)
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
            # itself holds, so the file is opened through
            # the folder descriptor and hashed from that
            # descriptor. A target outside the folder, a
            # swap mid-open, or a name the gate cannot
            # vouch for is a mismatch, not a traceback.
            if name not in manifest:
                mismatch.append(name)
                continue
            try:
                fd = _open_in_folder(folder_dir, folder_fd, name)
                try:
                    bound = os.fstat(fd)
                    input_ids.add((bound.st_dev, bound.st_ino))
                    digest = _hash_fd(fd)
                finally:
                    os.close(fd)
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
        page_receipt = str(root / "audit-page" / page_name)
        page_path_named = True
        resolved_dir_path = None
        retained_previous = None
        unresolved_captures = None
        unresolved_capture_ids = {}
        committed = False
        installed_unverified = False
        try:
            # Anchor the work root itself in a descriptor
            # first, then create and open the page folder
            # relative to it: from here on no pathname is
            # trusted again, so swapping a component for
            # a symlink — before the open or after it —
            # cannot move the page out of the root. The
            # temp file is created, replaced and cleaned
            # up relative to the folder descriptor.
            # The root descriptor bound at acquisition
            # is reused: the page folder is created and
            # opened relative to the same root the input
            # folder was checked against.
            try:
                os.mkdir("audit-page", 0o777, dir_fd=root_fd)
            except FileExistsError:
                pass
            # The folder's entry lives in the work
            # root, so sync the root itself before
            # acknowledging the folder: syncing
            # audit-page later lands its contents,
            # not its entry, and a crash could
            # leave a receipt naming a folder
            # whose creation never reached disk.
            # The sync runs on every run, not only
            # the run that created the folder: a
            # first run whose root sync failed
            # leaves the folder behind, and a
            # retry that skipped the sync on
            # FileExistsError could issue a
            # receipt over an entry that never
            # landed. The root descriptor is
            # O_PATH and cannot be synced, so
            # open a readable descriptor for the
            # same bound root.
            root_sync_fd = os.open(
                ".", os.O_RDONLY | os.O_DIRECTORY
                | os.O_NOFOLLOW, dir_fd=root_fd)
            try:
                os.fsync(root_sync_fd)
            finally:
                os.close(root_sync_fd)
            dir_fd = _open_output_dir(root, root_fd)
            try:
                # Serialize cooperating writers of this
                # destination for the publication: the
                # descriptor binding below decides
                # ownership even against writers that do
                # not take the lock, but runs of this
                # tool never interleave a commit.
                try:
                    import fcntl
                    fcntl.flock(dir_fd, fcntl.LOCK_EX)
                except (ImportError, OSError) as exc:
                    # Fail closed: publishing without the
                    # lock would let cooperating runs of
                    # this tool interleave a commit, so a
                    # lock that cannot be taken refuses
                    # the publication instead of being
                    # ignored.
                    raise OSError(
                        f"cannot lock output folder: {exc}")
                tag = _scratch_tag(page_name)
                recovered_capture = None
                recovered_id = None
                # Reconcile an interrupted earlier run of
                # this same page: scratch names carry
                # this page's tag, and only regular
                # files the hash gate did not verify are
                # removed. A listed evidence file, a
                # backup kept for the operator, and any
                # other audit's scratch are never
                # deleted by pattern.
                try:
                    own = _registry_read(dir_fd, tag,
                                         sweep=True)
                    for entry in os.listdir(dir_fd):
                        try:
                            st = os.stat(
                                entry, dir_fd=dir_fd,
                                follow_symlinks=False)
                        except OSError:
                            continue
                        if not stat.S_ISREG(st.st_mode) or \
                                _stat_id(st) in input_ids:
                            continue
                        recorded = own.get(entry)
                        # Deletion authority binds the
                        # recorded entry instance: a
                        # full-identity record the live
                        # entry still matches. A legacy
                        # (dev, ino) record cannot tell
                        # the recorded instance from a
                        # substitute reusing the inode
                        # number, so ambiguous entries
                        # are preserved, never deleted.
                        authorized = recorded is not None \
                            and len(recorded) >= 4 \
                            and _entry_matches(st, recorded)
                        if _is_scratch_name(entry, ".tmp-", tag) \
                                and authorized:
                            # Only scratch this tool
                            # recorded creating, at the
                            # identity it recorded: a
                            # foreign file that merely
                            # carries this page's tag is
                            # never deleted by name.
                            # Delete through a
                            # verified capture, not
                            # by name: a writer can
                            # swap the entry between
                            # the identity check
                            # above and an unlink,
                            # and the sweep would
                            # delete the replacement.
                            _remove_if_id(
                                dir_fd, entry,
                                _stat_id(st), tag,
                                input_ids)
                        elif _is_scratch_name(
                                entry, ".trash-", tag) \
                                and authorized:
                            # A captured entry whose inode
                            # survives under another name
                            # (the backup link) loses
                            # nothing by dropping this
                            # name. A sole-name .trash-
                            # entry may be a foreign entry
                            # a rollback retained for the
                            # operator, so it is preserved
                            # across retries — unless the
                            # canonical name is absent and
                            # the entry verifies as the
                            # previous page: a run
                            # interrupted inside the
                            # capture-and-link fallback (no
                            # atomic exchange) leaves the
                            # canonical name absent with
                            # the previous page captured
                            # here, possibly under this
                            # name alone when the backup
                            # link is gone. The next run
                            # carries a record-verified
                            # previous page from the
                            # capture before publishing,
                            # instead of treating the
                            # empty slot as a first
                            # publication and stranding
                            # the predecessor.
                            keep = False
                            try:
                                os.stat(page_name,
                                        dir_fd=dir_fd,
                                        follow_symlinks=False)
                                if st.st_nlink <= 1:
                                    # The canonical page
                                    # is present and this
                                    # capture is its
                                    # inode's only name:
                                    # dropping it could
                                    # delete a retained
                                    # entry's last name,
                                    # so it stays.
                                    keep = True
                            except FileNotFoundError:
                                try:
                                    entry_fd = os.open(
                                        entry,
                                        os.O_RDONLY
                                        | os.O_NOFOLLOW
                                        | os.O_NONBLOCK,
                                        dir_fd=dir_fd)
                                except OSError:
                                    entry_fd = None
                                    keep = True
                                    if st.st_nlink <= 1:
                                        # The canonical
                                        # slot is vacant
                                        # and this sole-
                                        # name capture
                                        # could not even
                                        # be read: it is
                                        # not carried as
                                        # the previous
                                        # page, so the
                                        # receipt names
                                        # it below for
                                        # manual
                                        # reconciliation
                                        # instead of
                                        # stranding it
                                        # silently.
                                        unresolved_capture_ids[
                                            entry] = \
                                            _stat_id(st)
                                if entry_fd is not None:
                                    try:
                                        verdict = \
                                            _previous_page_verdict(
                                                entry_fd,
                                                dir_fd, tag)
                                        if verdict is True:
                                            # Do not reinstate the
                                            # draft at the
                                            # canonical name: an
                                            # empty slot cannot
                                            # distinguish an
                                            # interrupted
                                            # fallback from a
                                            # deliberate
                                            # withdrawal, and a
                                            # restored draft
                                            # would stay visible
                                            # if this run then
                                            # fails before its
                                            # commit. Carry the
                                            # capture as the
                                            # previous page
                                            # instead, so the
                                            # staged page
                                            # publishes straight
                                            # into the slot and
                                            # the capture retires
                                            # or is retained by
                                            # the usual verified
                                            # paths.
                                            if recovered_capture is None:
                                                recovered_capture = entry
                                                recovered_id = _stat_id(st)
                                            elif st.st_nlink <= 1:
                                                # A second
                                                # verified
                                                # capture is
                                                # not carried
                                                # (only the
                                                # first is):
                                                # named for
                                                # manual
                                                # reconciliation
                                                # below.
                                                unresolved_capture_ids[
                                                    entry] = \
                                                    _stat_id(st)
                                            keep = True
                                        elif verdict is None:
                                            keep = True
                                            if st.st_nlink <= 1:
                                                # Unproven
                                                # either way
                                                # and not
                                                # carried:
                                                # named for
                                                # manual
                                                # reconciliation
                                                # below.
                                                unresolved_capture_ids[
                                                    entry] = \
                                                    _stat_id(st)
                                        elif st.st_nlink <= 1:
                                            # Not the
                                            # previous page,
                                            # and this is
                                            # the entry's
                                            # only name: a
                                            # retained
                                            # foreign entry
                                            # stays for the
                                            # operator
                                            # instead of
                                            # being dropped
                                            # as redundant.
                                            # An edited
                                            # predecessor
                                            # lands here too
                                            # (its correction
                                            # invalidates the
                                            # recorded
                                            # digest): it is
                                            # not restored to
                                            # the vacant
                                            # canonical slot —
                                            # a withdrawal
                                            # must stay
                                            # withdrawn — but
                                            # the receipt
                                            # names it below
                                            # so the preserved
                                            # recovery work is
                                            # reconciled
                                            # manually instead
                                            # of stranded
                                            # silently.
                                            keep = True
                                            unresolved_capture_ids[
                                                entry] = \
                                                _stat_id(st)
                                    finally:
                                        os.close(entry_fd)
                            except OSError:
                                keep = True
                            # Only a confirmed mismatch (or a
                            # canonical page already present,
                            # making this name redundant) drops
                            # the capture. When recovery could
                            # not complete and the canonical
                            # name is still absent, the capture
                            # is kept for the retry: its bytes
                            # may also survive under the .bak-
                            # link, but the sweep restores from
                            # the capture name, not the backup.
                            if not keep:
                                # Capture first and
                                # re-verify identity
                                # and link redundancy
                                # on the captured
                                # entry: a swap or a
                                # removed second link
                                # since the checks
                                # above must not turn
                                # this drop into the
                                # deletion of a
                                # replacement or of
                                # the retained draft's
                                # last link.
                                capture_name = (
                                    f".trash-{tag}-"
                                    f"{os.urandom(6).hex()}"
                                    ".tmp")
                                try:
                                    os.replace(
                                        entry, capture_name,
                                        src_dir_fd=dir_fd,
                                        dst_dir_fd=dir_fd)
                                except OSError:
                                    capture_name = None
                                if capture_name is not None:
                                    try:
                                        held = os.stat(
                                            capture_name,
                                            dir_fd=dir_fd,
                                            follow_symlinks=False)
                                    except OSError:
                                        held = None
                                    held_id = (_stat_id(held)
                                               if held is not None
                                               else None)
                                    # Bind the captured
                                    # inode by descriptor
                                    # before the registry
                                    # update: redundancy
                                    # is re-read from the
                                    # descriptor after it,
                                    # and again after the
                                    # unlink, so a second
                                    # link removed during
                                    # either step cannot
                                    # turn this drop into
                                    # the deletion of the
                                    # last name — when the
                                    # post-unlink count
                                    # reaches zero the
                                    # descriptor relinks
                                    # the entry under its
                                    # original name, or
                                    # retains it under a
                                    # .bak- name.
                                    held_fd = None
                                    if held_id is not None \
                                            and held_id == \
                                            _stat_id(st):
                                        try:
                                            held_fd = os.open(
                                                capture_name,
                                                os.O_RDONLY
                                                | os.O_NOFOLLOW
                                                | os.O_NONBLOCK,
                                                dir_fd=dir_fd)
                                            if _stat_id(
                                                    os.fstat(
                                                        held_fd)) \
                                                    != held_id:
                                                os.close(held_fd)
                                                held_fd = None
                                        except OSError:
                                            held_fd = None
                                    if held is not None:
                                        _registry_add(
                                            dir_fd, tag,
                                            capture_name,
                                            held_id,
                                            input_ids)
                                    handled = False
                                    if held_fd is not None:
                                        try:
                                            # Bind a
                                            # protective
                                            # name to the
                                            # captured
                                            # inode before
                                            # the capture
                                            # name is
                                            # unlinked: the
                                            # second link
                                            # can vanish
                                            # between the
                                            # redundancy
                                            # check and
                                            # the unlink,
                                            # and recovery
                                            # then must
                                            # not depend
                                            # on copying
                                            # bytes from
                                            # the descriptor
                                            # (a copy can
                                            # fail exactly
                                            # when the
                                            # folder is in
                                            # trouble).
                                            # With the
                                            # protective
                                            # name bound,
                                            # the inode is
                                            # never
                                            # nameless:
                                            # redundancy
                                            # that survives
                                            # lets the
                                            # protective
                                            # name drop,
                                            # and redundancy
                                            # that vanished
                                            # restores the
                                            # capture under
                                            # its original
                                            # name by
                                            # rename.
                                            protective = None
                                            for _try in range(3):
                                                candidate = (
                                                    f".bak-{tag}-"
                                                    f"{os.urandom(6).hex()}"
                                                    ".tmp")
                                                if _link_fd_into(
                                                        held_fd,
                                                        candidate,
                                                        dir_fd,
                                                        held_id):
                                                    protective = \
                                                        candidate
                                                    break
                                            if protective is not None:
                                                handled = True
                                                try:
                                                    os.unlink(
                                                        capture_name,
                                                        dir_fd=dir_fd)
                                                except OSError:
                                                    pass
                                                links = os.fstat(
                                                    held_fd
                                                    ).st_nlink
                                                if links >= 2:
                                                    # Keep the
                                                    # protective
                                                    # name: the
                                                    # link count
                                                    # is already
                                                    # stale, and
                                                    # unlinking
                                                    # the
                                                    # protective
                                                    # name on it
                                                    # can drop
                                                    # the last
                                                    # name if
                                                    # the other
                                                    # link
                                                    # vanishes
                                                    # first. The
                                                    # capture is
                                                    # dropped;
                                                    # the
                                                    # protective
                                                    # .bak- name
                                                    # stays as
                                                    # the kept
                                                    # name.
                                                    _registry_add(
                                                        dir_fd, tag,
                                                        protective,
                                                        held_id,
                                                        input_ids)
                                                elif links == 1:
                                                    # Restore
                                                    # by link
                                                    # from the
                                                    # descriptor,
                                                    # never by
                                                    # the
                                                    # protective
                                                    # pathname
                                                    # and never
                                                    # by rename:
                                                    # the name
                                                    # is mutable
                                                    # (a peer
                                                    # can swap
                                                    # it between
                                                    # the link
                                                    # count and
                                                    # the link,
                                                    # and linking
                                                    # it would
                                                    # install the
                                                    # peer's
                                                    # entry), and
                                                    # a name a
                                                    # peer
                                                    # recreated
                                                    # at the
                                                    # entry must
                                                    # not be
                                                    # overwritten.
                                                    # The
                                                    # descriptor
                                                    # link can
                                                    # only name
                                                    # the captured
                                                    # inode, and
                                                    # its result
                                                    # is verified
                                                    # against the
                                                    # captured
                                                    # identity.
                                                    _link_fd_into(
                                                        held_fd,
                                                        entry,
                                                        dir_fd,
                                                        held_id)
                                                    # Keep a
                                                    # verified
                                                    # name for
                                                    # the capture:
                                                    # the
                                                    # protective
                                                    # name only
                                                    # while it
                                                    # still holds
                                                    # the captured
                                                    # inode; a
                                                    # swapped or
                                                    # vanished
                                                    # one is
                                                    # re-established
                                                    # from the
                                                    # descriptor
                                                    # (or by
                                                    # verified
                                                    # copy when
                                                    # no name
                                                    # remains to
                                                    # link from).
                                                    kept_name = None
                                                    try:
                                                        named = os.stat(
                                                            protective,
                                                            dir_fd=dir_fd,
                                                            follow_symlinks=False)
                                                        if _stat_id(named) == held_id:
                                                            kept_name = protective
                                                    except OSError:
                                                        kept_name = None
                                                    if kept_name is None:
                                                        for _try in range(3):
                                                            candidate = (
                                                                f".bak-{tag}-"
                                                                f"{os.urandom(6).hex()}"
                                                                ".tmp")
                                                            if _link_fd_into(
                                                                    held_fd,
                                                                    candidate,
                                                                    dir_fd,
                                                                    held_id):
                                                                kept_name = candidate
                                                                break
                                                    kept_id = held_id
                                                    if kept_name is None:
                                                        kept_name, kept_id = \
                                                            _retain_backup_name(
                                                                dir_fd,
                                                                held_fd,
                                                                held_id,
                                                                tag)
                                                    if kept_name is not None:
                                                        _registry_add(
                                                            dir_fd,
                                                            tag,
                                                            kept_name,
                                                            kept_id,
                                                            input_ids)
                                                else:
                                                    if not _link_fd_into(
                                                            held_fd,
                                                            entry,
                                                            dir_fd,
                                                            held_id):
                                                        _retain_backup_name(
                                                            dir_fd,
                                                            held_fd,
                                                            held_id,
                                                            tag)
                                        except OSError:
                                            handled = False
                                        finally:
                                            try:
                                                os.close(held_fd)
                                            except OSError:
                                                pass
                                    if not handled \
                                            and held is not None:
                                        if not _restore_captured(
                                                dir_fd,
                                                capture_name,
                                                entry,
                                                held_id):
                                            _retain_captured(
                                                dir_fd,
                                                capture_name,
                                                tag, input_ids,
                                                expected_id=held_id)
                        elif _is_scratch_name(
                                entry, ".trash-", tag) \
                                and recorded is not None \
                                and len(recorded) >= 4 \
                                and _stat_id(st) == \
                                tuple(recorded[:2]) \
                                and st.st_nlink <= 1:
                            # Reporting is separate from
                            # deletion authorization: a
                            # capture registered before
                            # an edit no longer matches
                            # its recorded size/mtime,
                            # so it is never deleted or
                            # auto-restored — but while
                            # the canonical slot is
                            # vacant it is still this
                            # tool's recorded capture,
                            # and the receipt names it
                            # for manual reconciliation
                            # instead of stranding the
                            # preserved correction
                            # silently. The (dev, ino)
                            # match binds it to the
                            # recorded instance; a
                            # substitute at the name is
                            # a different inode.
                            try:
                                os.stat(
                                    page_name,
                                    dir_fd=dir_fd,
                                    follow_symlinks=False)
                            except FileNotFoundError:
                                unresolved_capture_ids[
                                    entry] = _stat_id(st)
                            except OSError:
                                pass
                    _registry_rewrite(dir_fd, tag, {
                        name: entry_id
                        for name, entry_id in own.items()
                        if _registry_entry_reportable(
                            dir_fd, tag, name, entry_id)},
                        input_ids)
                except OSError:
                    pass
                tmp_name = None
                try:
                    for _ in range(100):
                        # The temp name carries nothing of
                        # the folder name: a folder near
                        # the 255-byte component limit must
                        # still render, and a temp name
                        # built from it would not fit.
                        candidate = f".tmp-{tag}-{os.urandom(6).hex()}.tmp"
                        try:
                            fd = os.open(candidate,
                                         os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW,
                                         0o600, dir_fd=dir_fd)
                        except FileExistsError:
                            continue
                        tmp_name = candidate
                        break
                except OSError:
                    # Staging creation failed before
                    # the publication try block: the
                    # unresolved captures the sweep
                    # collected still need their
                    # revalidated handoff in the error
                    # payload, collected here while
                    # dir_fd is open exactly as the
                    # publication failure handler does.
                    if page_path_named \
                            and unresolved_capture_ids:
                        verified_unresolved = []
                        for capture_entry, capture_id in \
                                unresolved_capture_ids.items():
                            try:
                                named = os.stat(
                                    capture_entry,
                                    dir_fd=dir_fd,
                                    follow_symlinks=False)
                            except OSError:
                                continue
                            if _stat_id(named) == capture_id:
                                verified_unresolved.append(
                                    str(Path(page_receipt)
                                        .parent
                                        / capture_entry))
                        if verified_unresolved:
                            unresolved_captures = sorted(
                                verified_unresolved)
                    raise
                if tmp_name is None:
                    payload = {
                        "error": "cannot write page: no free temp name",
                        "commit_disposition": "not_installed"}
                    if page_path_named \
                            and unresolved_capture_ids:
                        verified_unresolved = []
                        for capture_entry, capture_id in \
                                unresolved_capture_ids.items():
                            try:
                                named = os.stat(
                                    capture_entry,
                                    dir_fd=dir_fd,
                                    follow_symlinks=False)
                            except OSError:
                                continue
                            if _stat_id(named) == capture_id:
                                verified_unresolved.append(
                                    str(Path(page_receipt)
                                        .parent
                                        / capture_entry))
                        if verified_unresolved:
                            payload["unresolved_captures"] = \
                                sorted(verified_unresolved)
                    return fail(4, payload)
                staged_fd = None
                copy_fd = None
                tmp_id = None
                scratch_ids = set()
                scratch_names = []
                backup_name = None
                backup_id = None
                backup_fd = None
                previous_verified = False
                previous_digest = None
                committed = False
                try:
                    # Record the temp identity before
                    # writing: a write that fails on
                    # close must still clean up the
                    # partial file and exit 4, not raise
                    # UnboundLocalError in the cleanup.
                    tmp_id = _stat_id(os.fstat(fd))
                    with os.fdopen(fd, "wb") as fh:
                        fh.write(page_bytes)
                        # Sync the staged bytes before
                        # the descriptor is published:
                        # the receipt must not vouch
                        # for a page a host crash can
                        # still take back.
                        fh.flush()
                        os.fsync(fh.fileno())
                        staged = os.fstat(fh.fileno())
                    staged_id = _stat_id(staged)
                    scratch_ids = {staged_id}
                    scratch_names = [tmp_name]
                    _registry_add(dir_fd, tag, tmp_name, staged_id,
                                  input_ids)
                    # Refuse to publish over a verified
                    # input: when the input folder is the
                    # output folder and lists the page
                    # name itself, the commit would
                    # destroy the file the gate just
                    # vouched for and the next run would
                    # reject the page's own bytes.
                    try:
                        existing = os.stat(page_name, dir_fd=dir_fd,
                                           follow_symlinks=False)
                    except FileNotFoundError:
                        existing = None
                    if existing is not None and (
                            stat.S_ISLNK(existing.st_mode)
                            or (stat.S_ISREG(existing.st_mode)
                                and _stat_id(existing)
                                in input_ids)):
                        # A symlink at the page name is a
                        # verified input's entry whenever
                        # the summary lists that name: its
                        # target's identity is in
                        # input_ids, never the link's, so
                        # the regular-file check alone
                        # would let the commit remove the
                        # link the gate just vouched for.
                        raise OSError(
                            "page would overwrite a verified input")
                    # Bind the staged page by descriptor
                    # and verify its bytes: the commit
                    # below publishes this descriptor,
                    # never the temp name, so a
                    # substituted staging entry cannot
                    # become the page.
                    staged_entry = os.stat(
                        tmp_name, dir_fd=dir_fd,
                        follow_symlinks=False)
                    if not stat.S_ISREG(staged_entry.st_mode) or \
                            _stat_id(staged_entry) != staged_id:
                        raise OSError(
                            "staged page was substituted")
                    staged_fd = os.open(
                        tmp_name,
                        os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                        dir_fd=dir_fd)
                    staged_open = os.fstat(staged_fd)
                    if _stat_id(staged_open) != staged_id or \
                            _hash_fd(staged_fd) != \
                            hashlib.sha256(
                                page_bytes).hexdigest():
                        raise OSError(
                            "staged page was substituted")
                    # Bind a usable recovery handle
                    # before committing: the previous
                    # page is hard-linked under a backup
                    # name and opened and verified
                    # readable as that exact file. A
                    # previous page that cannot be read
                    # back (write-only, a FIFO, a
                    # directory) refuses publication
                    # here, while it still sits
                    # untouched at the destination.
                    if existing is not None:
                        backup_name = \
                            f".bak-{tag}-{os.urandom(6).hex()}.tmp"
                        os.link(page_name, backup_name,
                                src_dir_fd=dir_fd,
                                dst_dir_fd=dir_fd)
                        backup_id = _stat_id(existing)
                        backup_entry = os.stat(
                            backup_name, dir_fd=dir_fd,
                            follow_symlinks=False)
                        if _stat_id(backup_entry) != backup_id:
                            raise OSError(
                                "previous page backup is not "
                                "the previous page")
                        backup_fd = os.open(
                            backup_name,
                            os.O_RDONLY | os.O_NOFOLLOW
                            | os.O_NONBLOCK,
                            dir_fd=dir_fd)
                        bound = os.fstat(backup_fd)
                        if not stat.S_ISREG(bound.st_mode) or \
                                _stat_id(bound) != backup_id:
                            raise OSError(
                                "previous page cannot be "
                                "backed up for rollback")
                        # Establish whether the file being
                        # replaced is this tool's own
                        # previous draft: only a page
                        # whose exact bytes match the
                        # last publication this tool
                        # recorded counts — Markdown
                        # structure alone would also
                        # claim a draft a person edited
                        # or another workflow rendered
                        # from the same template. A
                        # successful render over any
                        # other file retains its backup
                        # for recovery instead of
                        # retiring it.
                        previous_digest = \
                            _published_record_read(dir_fd, tag)
                        previous_verified = \
                            _previous_page_verified(
                                backup_fd, dir_fd, tag)
                    elif recovered_capture is not None:
                        # The previous page survived only
                        # as a capture: bind it as the
                        # previous page without
                        # reinstating it at the canonical
                        # name. The staged page publishes
                        # into the empty slot, and the
                        # capture retires or is retained
                        # through the same verified paths
                        # as a backup link. A capture that
                        # no longer holds the recovered
                        # inode binds nothing and the run
                        # proceeds as a first publication,
                        # leaving the capture in place.
                        try:
                            named = os.stat(
                                recovered_capture,
                                dir_fd=dir_fd,
                                follow_symlinks=False)
                        except OSError:
                            named = None
                        if named is not None and \
                                _stat_id(named) == recovered_id:
                            backup_name = recovered_capture
                            backup_id = recovered_id
                            backup_fd = os.open(
                                backup_name,
                                os.O_RDONLY | os.O_NOFOLLOW
                                | os.O_NONBLOCK,
                                dir_fd=dir_fd)
                            bound = os.fstat(backup_fd)
                            if not stat.S_ISREG(bound.st_mode) or \
                                    _stat_id(bound) != backup_id:
                                raise OSError(
                                    "previous page cannot be "
                                    "backed up for rollback")
                            previous_digest = \
                                _published_record_read(dir_fd, tag)
                            previous_verified = \
                                _previous_page_verified(
                                    backup_fd, dir_fd, tag)
                    # Commit: publish the staged
                    # descriptor. A first publish links
                    # it into the free canonical name; a
                    # replacement exchanges it with the
                    # previous page atomically, so the
                    # canonical path is never absent.
                    # Ownership is the staged identity
                    # itself, established by the link —
                    # never inferred from a later stat
                    # of the destination.
                    captured_name = None
                    # Whether the canonical slot was
                    # empty when publication began,
                    # tracked for rollback: a draft
                    # recovered from a capture into an
                    # empty slot may have been
                    # deliberately withdrawn, so a
                    # failed publication must not
                    # reinstate it at the canonical
                    # path.
                    canonical_was_empty = existing is None
                    install_failed = False

                    def verified_recovery_name():
                        # A name verified to hold the
                        # previous page right now, for
                        # the failed-install report:
                        # the backup or capture name
                        # while it still holds the
                        # backup inode, else a name
                        # retained from the still-open
                        # recovery descriptor and
                        # verified against the
                        # retention's own identity.
                        # Unlike the receipt paths this
                        # never drops a capture's sweep
                        # record: the next run finds a
                        # recovered capture through
                        # that record, and dropping it
                        # here would strand the capture
                        # undiscovered. A registered
                        # capture name reported here is
                        # carried or swept by the next
                        # run only while its inode
                        # survives under the backup
                        # link, so the bytes stay
                        # reachable either way.
                        for candidate in (backup_name,
                                          captured_name):
                            if candidate is None or \
                                    backup_id is None:
                                continue
                            try:
                                named = os.stat(
                                    candidate, dir_fd=dir_fd,
                                    follow_symlinks=False)
                            except OSError:
                                continue
                            if _stat_id(named) == backup_id:
                                return candidate
                        if backup_fd is not None and \
                                backup_id is not None:
                            retained, retained_id = \
                                _retain_backup_name(
                                    dir_fd, backup_fd,
                                    backup_id, tag)
                            if retained is not None:
                                try:
                                    named = os.stat(
                                        retained,
                                        dir_fd=dir_fd,
                                        follow_symlinks=False)
                                    if _stat_id(named) == \
                                            retained_id:
                                        return retained
                                except OSError:
                                    pass
                        return None
                    try:
                        staged_name = tmp_name
                        linked = False
                        link_attempted = False
                        for _attempt in range(3):
                            if existing is None:
                                # From here the
                                # descriptor link may
                                # land even when its
                                # verification fails:
                                # a later stat failure
                                # then leaves the
                                # namespace state
                                # unknown, and the
                                # error payload treats
                                # the page as possibly
                                # installed instead of
                                # claiming nothing was
                                # installed.
                                link_attempted = True
                                if _link_fd_into(
                                        staged_fd, page_name,
                                        dir_fd, staged_id):
                                    linked = True
                                    break
                                try:
                                    os.stat(
                                        page_name, dir_fd=dir_fd,
                                        follow_symlinks=False)
                                    break
                                except FileNotFoundError:
                                    pass
                            else:
                                # Replace the previous page
                                # atomically: it stays
                                # visible until the staged
                                # page takes its place.
                                # Keep any capture an
                                # earlier attempt saved:
                                # a later attempt's
                                # ("failed", None) must
                                # not erase the previous
                                # page's capture that
                                # rollback still needs.
                                status, attempt_name = \
                                    _publish_replacement(
                                        dir_fd, staged_fd,
                                        staged_id, page_name,
                                        backup_id, tag,
                                        input_ids)
                                if attempt_name is not None:
                                    captured_name = \
                                        attempt_name
                                if status == "published":
                                    linked = True
                                    break
                                if status == "foreign":
                                    # The previous page must
                                    # stay reachable by a
                                    # verified name: its
                                    # backup name, the
                                    # capture name while it
                                    # holds the backup
                                    # inode, or a copy
                                    # retained from the
                                    # recovery descriptor.
                                    # When none can be
                                    # verified, the error
                                    # says so instead of
                                    # naming a missing file.
                                    recovery_name = \
                                        _previous_page_recovery_name(
                                            dir_fd, backup_name,
                                            backup_id, backup_fd,
                                            tag, captured_name,
                                            input_ids=input_ids)
                                    if recovery_name is not None:
                                        backup_name = \
                                            recovery_name
                                        kept = ("the previous "
                                                "page is kept "
                                                f"as {recovery_name}")
                                    else:
                                        kept = ("the previous "
                                                "page could not "
                                                "be retained "
                                                "under a "
                                                "verified name")
                                    raise OSError(
                                        "destination changed "
                                        "before publication; "
                                        f"{kept}")
                                if status == "foreign_moved":
                                    # The captured name
                                    # may hold the
                                    # competing page, so
                                    # the previous page's
                                    # recovery location
                                    # is established
                                    # separately: the
                                    # backup name while it
                                    # still holds the
                                    # backup inode, else
                                    # a copy retained
                                    # from the recovery
                                    # descriptor before
                                    # it closes.
                                    recovery_name = \
                                        _previous_page_recovery_name(
                                            dir_fd, backup_name,
                                            backup_id, backup_fd,
                                            tag,
                                            input_ids=input_ids)
                                    if recovery_name is not None:
                                        backup_name = \
                                            recovery_name
                                        kept = ("the previous "
                                                "page as "
                                                f"{recovery_name}")
                                    else:
                                        kept = ("the previous "
                                                "page could not "
                                                "be retained "
                                                "under a "
                                                "verified name")
                                    competing = (
                                        "the competing entry "
                                        "is kept as "
                                        f"{captured_name}"
                                        if captured_name is not None
                                        else "the competing entry "
                                        "could not be retained "
                                        "under a verified name")
                                    raise OSError(
                                        "destination changed "
                                        "before publication; "
                                        f"{competing} and "
                                        f"{kept}")
                                if status == "unavailable":
                                    # No atomic exchange on
                                    # this system: capture
                                    # the previous entry,
                                    # then link the staged
                                    # descriptor into the
                                    # freed name.
                                    status, attempt_name = \
                                        _capture_owned(
                                            dir_fd, page_name,
                                            backup_id, tag,
                                            input_ids)
                                    if attempt_name is not None:
                                        captured_name = \
                                            attempt_name
                                    if status != "captured":
                                        recovery_name = \
                                            _previous_page_recovery_name(
                                                dir_fd, backup_name,
                                                backup_id,
                                                backup_fd, tag,
                                                input_ids=input_ids)
                                        if recovery_name is not None:
                                            backup_name = \
                                                recovery_name
                                            kept = ("the previous "
                                                    "page is kept "
                                                    f"as {recovery_name}")
                                        else:
                                            kept = ("the previous "
                                                    "page could not "
                                                    "be retained "
                                                    "under a "
                                                    "verified name")
                                        if status == \
                                                "foreign_moved":
                                            competing = (
                                                "the competing "
                                                "entry is kept as "
                                                f"{captured_name}"
                                                if captured_name
                                                is not None
                                                else "the competing "
                                                "entry could not be "
                                                "retained under a "
                                                "verified name")
                                            raise OSError(
                                                "destination "
                                                "changed before "
                                                "publication; "
                                                f"{competing} "
                                                f"and {kept}")
                                        raise OSError(
                                            "destination changed "
                                            "before publication; "
                                            f"{kept}")
                                    if _link_fd_into(
                                            staged_fd, page_name,
                                            dir_fd, staged_id):
                                        linked = True
                                        break
                                    try:
                                        os.stat(
                                            page_name,
                                            dir_fd=dir_fd,
                                            follow_symlinks=False)
                                        break
                                    except FileNotFoundError:
                                        pass
                            if _attempt == 2:
                                # No link attempt remains:
                                # restaging now would only
                                # mint scratch nothing
                                # publishes.
                                break
                            # The staged inode lost its name
                            # (or descriptor links are
                            # unavailable): link by the
                            # staged name while it still
                            # names the staged file, else
                            # restage the verified bytes from
                            # memory under a fresh name. A
                            # substituted entry is never
                            # linked into place unverified.
                            # No name-based link: linking
                            # the staged name after an
                            # identity check still lets a
                            # substitution in that window
                            # put unverified bytes at the
                            # canonical path. Restage the
                            # verified bytes under a fresh
                            # name and retry the descriptor
                            # link, so installation stays
                            # bound to the staged object.
                            restage_name = \
                                f".tmp-{tag}-{os.urandom(6).hex()}.tmp"
                            restage_fd = None
                            restage_id = None
                            try:
                                restage_fd = os.open(
                                    restage_name,
                                    os.O_CREAT | os.O_EXCL
                                    | os.O_RDWR
                                    | os.O_NOFOLLOW,
                                    0o600, dir_fd=dir_fd)
                                scratch_names.append(restage_name)
                                # Track the new scratch
                                # inode from creation, so a
                                # failed write removes only
                                # this partial file.
                                restage_id = _stat_id(
                                    os.fstat(restage_fd))
                                scratch_ids.add(restage_id)
                                _registry_add(dir_fd, tag,
                                              restage_name,
                                              restage_id,
                                              input_ids)
                                view = memoryview(page_bytes)
                                while view:
                                    view = view[os.write(
                                        restage_fd, view):]
                                os.fsync(restage_fd)
                                os.lseek(restage_fd, 0,
                                         os.SEEK_SET)
                                if _hash_fd(restage_fd) != \
                                        hashlib.sha256(
                                            page_bytes
                                        ).hexdigest():
                                    raise OSError(
                                        "staged page was "
                                        "substituted")
                            except BaseException:
                                # A restage failure at
                                # any point — creation,
                                # writing, hashing, or
                                # cleanup — is an install
                                # failure: the predecessor
                                # must be recovered by the
                                # handler below, with this
                                # error preserved, not
                                # bypassed because the
                                # retry loop never
                                # exhausted. Mark it
                                # first, and guard the
                                # cleanup so a close
                                # failure cannot replace
                                # the primary error.
                                install_failed = True
                                if restage_fd is not None:
                                    if restage_id is None:
                                        try:
                                            restage_id = _stat_id(
                                                os.fstat(restage_fd))
                                        except OSError:
                                            pass
                                    try:
                                        os.close(restage_fd)
                                    except OSError:
                                        pass
                                    # Only a restage whose
                                    # identity was
                                    # established can be
                                    # cleaned up by
                                    # identity; an identity
                                    # failure itself must
                                    # reach the rollback
                                    # below, not mask it
                                    # with an
                                    # UnboundLocalError here.
                                    if restage_id is not None:
                                        try:
                                            entry = os.stat(
                                                restage_name,
                                                dir_fd=dir_fd,
                                                follow_symlinks=False)
                                            if _stat_id(entry) == \
                                                    restage_id:
                                                os.unlink(
                                                    restage_name,
                                                    dir_fd=dir_fd)
                                        except OSError:
                                            pass
                                raise
                            # Restaging succeeded and
                            # the retry proceeds: clear
                            # any transient failure
                            # state, and guard the old
                            # descriptor's close so a
                            # cleanup failure cannot
                            # discard the retry.
                            install_failed = False
                            try:
                                os.close(staged_fd)
                            except OSError:
                                pass
                            staged_fd = restage_fd
                            staged_id = restage_id
                            staged_name = restage_name
                        if not linked:
                            # The recovery location is
                            # named only after the
                            # restore attempt in the
                            # handler below, while the
                            # recovery descriptor is
                            # still open: naming
                            # backup_name here could
                            # name a capture a peer
                            # already removed, and
                            # the handler may yet
                            # restore the page at the
                            # canonical path.
                            install_failed = True
                            # A link can land while
                            # its verification fails:
                            # track the namespace
                            # mutation separately
                            # from the verification
                            # result, so the error
                            # payload reports an
                            # installed-but-unverified
                            # draft instead of
                            # claiming nothing was
                            # installed.
                            try:
                                named = os.stat(
                                    page_name,
                                    dir_fd=dir_fd,
                                    follow_symlinks=False)
                                if _stat_id(named) == \
                                        staged_id:
                                    installed_unverified = \
                                        True
                            except FileNotFoundError:
                                pass
                            except OSError:
                                # The stat itself
                                # failed, so the
                                # namespace state is
                                # unknown: the
                                # descriptor link may
                                # have landed before
                                # its verification
                                # stat failed, leaving
                                # the staged page at
                                # the canonical name,
                                # and the payload must
                                # say installed-but-
                                # unverified (with the
                                # staged digest for
                                # reconciliation)
                                # rather than claim
                                # nothing was
                                # installed. A missing
                                # entry
                                # (FileNotFoundError,
                                # above) is a peer
                                # removal and keeps
                                # not_installed, as
                                # does a readable
                                # foreign entry.
                                if link_attempted:
                                    installed_unverified = \
                                        True
                            raise OSError(
                                "published page is not "
                                "the staged page")
                    except OSError as install_exc:
                        if not linked:
                            try:
                                named = os.stat(
                                    page_name,
                                    dir_fd=dir_fd,
                                    follow_symlinks=False)
                                # This recheck is the
                                # later successful
                                # identity check: its
                                # result replaces the
                                # conservative flag the
                                # failed stat set, so a
                                # foreign inode here
                                # clears it instead of
                                # reporting a staged
                                # page that is not at
                                # the canonical name.
                                installed_unverified = \
                                    _stat_id(named) == \
                                    staged_id
                            except FileNotFoundError:
                                # Absence is proven:
                                # nothing is installed
                                # at the canonical
                                # name, whatever the
                                # earlier failed stat
                                # could not rule out.
                                installed_unverified = \
                                    False
                            except OSError:
                                # The stat itself
                                # failed, so the
                                # namespace state is
                                # unknown: the
                                # descriptor link may
                                # have landed before
                                # its verification
                                # stat failed, leaving
                                # the staged page at
                                # the canonical name,
                                # and the payload must
                                # say installed-but-
                                # unverified (with the
                                # staged digest for
                                # reconciliation)
                                # rather than claim
                                # nothing was
                                # installed. A missing
                                # entry
                                # (FileNotFoundError,
                                # above) is a peer
                                # removal and keeps
                                # not_installed, as
                                # does a readable
                                # foreign entry.
                                if link_attempted:
                                    installed_unverified = \
                                        True
                        if captured_name is not None:
                            if _restore_captured(
                                    dir_fd, captured_name,
                                    page_name, backup_id):
                                captured_name = None
                                # The backup name is now
                                # redundant, but it is
                                # dropped by the failure
                                # cleanup's verified
                                # redundancy check, not
                                # unlinked here by name:
                                # a withdrawal of the
                                # restored page between a
                                # check here and a direct
                                # unlink would turn the
                                # unlink into deletion of
                                # the predecessor's last
                                # name.
                            else:
                                # A capture holding a
                                # competing entry (not
                                # the backup inode) is
                                # retained under its own
                                # name: it is never
                                # unlinked here and never
                                # mistaken for the
                                # previous page's backup.
                                try:
                                    held = os.stat(
                                        captured_name,
                                        dir_fd=dir_fd,
                                        follow_symlinks=False)
                                    competing = \
                                        _stat_id(held) != \
                                        backup_id
                                except OSError:
                                    competing = False
                                if competing:
                                    kept_competing = captured_name
                                    captured_name = None
                                    if install_failed:
                                        recovery_name = \
                                            verified_recovery_name()
                                        if recovery_name is not None:
                                            backup_name = \
                                                recovery_name
                                            kept = (
                                                "; the previous "
                                                "page is kept "
                                                f"as {recovery_name}")
                                        else:
                                            kept = (
                                                "; the previous "
                                                "page could not "
                                                "be retained "
                                                "under a "
                                                "verified name")
                                        raise OSError(
                                            "published page is "
                                            "not the staged "
                                            "page; install "
                                            f"error: {install_exc}; "
                                            "the competing entry "
                                            "is kept as "
                                            f"{kept_competing}"
                                            f"{kept}") from install_exc
                                    raise
                                # The captured entry is the
                                # backup's own inode. The
                                # capture stays named until
                                # recovery is secured under
                                # this run's control:
                                # checking the backup name
                                # and then unlinking the
                                # capture by name lets a
                                # withdrawal of the backup
                                # name in the gap turn the
                                # unlink into deletion of
                                # the predecessor's last
                                # name, leaving only the
                                # recovery descriptor.
                                # Retain the capture under
                                # a durable backup name
                                # first; the retained name
                                # holds the predecessor
                                # whatever happens to the
                                # other holders. When
                                # retention fails, the
                                # capture itself becomes
                                # the backup name the
                                # recovery report names.
                                durable_capture = \
                                    _retain_captured(
                                        dir_fd, captured_name,
                                        tag, input_ids,
                                        expected_id=backup_id)
                                if durable_capture is not None:
                                    backup_name = durable_capture
                                else:
                                    backup_name = captured_name
                                captured_name = None
                        if install_failed:
                            # Resolve the recovery
                            # location now, after the
                            # restore attempt above
                            # and before backup_fd
                            # closes: the previous
                            # page restored at the
                            # canonical path, kept
                            # under a verified name,
                            # or not retained at all.
                            # A name is reported only
                            # while it still holds
                            # the backup inode, and
                            # when every name is lost
                            # the page is retained
                            # from the still-open
                            # recovery descriptor.
                            restored_here = False
                            if backup_id is not None:
                                try:
                                    named = os.stat(
                                        page_name,
                                        dir_fd=dir_fd,
                                        follow_symlinks=False)
                                    restored_here = \
                                        _stat_id(named) == \
                                        backup_id
                                except OSError:
                                    restored_here = False
                            if restored_here:
                                raise OSError(
                                    "published page is not "
                                    "the staged page; install error: "
                                    f"{install_exc}; the "
                                    "previous page was "
                                    "restored at the "
                                    "canonical path") from install_exc
                            recovery_name = \
                                verified_recovery_name()
                            if recovery_name is not None:
                                backup_name = recovery_name
                                raise OSError(
                                    "published page is not "
                                    "the staged page; install error: "
                                    f"{install_exc}; the "
                                    "previous page is kept "
                                    f"as {recovery_name}") from install_exc
                            if backup_name is not None or \
                                    backup_id is not None:
                                raise OSError(
                                    "published page is not "
                                    "the staged page; install error: "
                                    f"{install_exc}; the "
                                    "previous page could "
                                    "not be retained under "
                                    "a verified name") from install_exc
                            raise OSError(
                                "published page is not "
                                "the staged page; install error: "
                                f"{install_exc}") from install_exc
                        raise
                    committed = True
                    for scratch_name in scratch_names:
                        try:
                            entry = os.stat(
                                scratch_name, dir_fd=dir_fd,
                                follow_symlinks=False)
                            if _stat_id(entry) in scratch_ids:
                                # Remove through the
                                # verified helper, never
                                # by name after the
                                # check: a peer
                                # replacement swapped
                                # in between is restored
                                # or retained by the
                                # helper, not deleted.
                                _remove_if_id(
                                    dir_fd, scratch_name,
                                    _stat_id(entry), tag,
                                    input_ids)
                        except OSError:
                            pass
                    extra_capture = None
                    if captured_name is not None:
                        # The capture name is a second
                        # name for the previous page:
                        # keep it until backup retirement
                        # or retention has completed, so
                        # a peer removing the backup name
                        # in between cannot leave the
                        # bound recovery descriptor as
                        # the previous page's only name
                        # while this run still reports
                        # success. When the backup name
                        # no longer holds the backup
                        # inode, the capture becomes the
                        # backup instead.
                        backup_holds = False
                        if backup_name is not None:
                            try:
                                named = os.stat(
                                    backup_name, dir_fd=dir_fd,
                                    follow_symlinks=False)
                                backup_holds = \
                                    _stat_id(named) == backup_id
                            except OSError:
                                pass
                        if backup_holds:
                            extra_capture = captured_name
                        else:
                            backup_name = captured_name
                        captured_name = None
                    # The receipt vouches for the page
                    # this run staged, so verify the
                    # published name still holds that
                    # exact file: same identity, same
                    # bytes. O_NONBLOCK: an entry
                    # swapped for a FIFO after the
                    # commit must fail the identity
                    # check, not block the open waiting
                    # for a writer. A page that is not
                    # the staged page rolls the
                    # publication back while the backup
                    # still exists.
                    try:
                        pub_fd = os.open(page_name,
                                         os.O_RDONLY | os.O_NOFOLLOW
                                         | os.O_NONBLOCK,
                                         dir_fd=dir_fd)
                        try:
                            published = os.fstat(pub_fd)
                            if not stat.S_ISREG(published.st_mode) or \
                                    _stat_id(published) != staged_id:
                                raise OSError(
                                    "published page is not the staged page")
                            if _hash_fd(pub_fd) != \
                                    hashlib.sha256(page_bytes).hexdigest():
                                raise OSError(
                                    "published page differs from the staged page")
                        finally:
                            os.close(pub_fd)
                    except OSError as exc:
                        note = _rollback_publication(
                            dir_fd, page_name, staged_id,
                            backup_name, backup_id, backup_fd,
                            input_ids,
                            recovery_name=extra_capture,
                            restore_previous=not
                            canonical_was_empty)
                        backup_fd = None
                        # Drop the extra capture name only
                        # when another verified name holds
                        # the previous page (restored at
                        # the destination, or under its
                        # backup name). Rollback can also
                        # return after retention fails, in
                        # which case the capture may be
                        # the previous page's last name
                        # and is kept — the rollback note
                        # names it as the recovery path.
                        if extra_capture is not None:
                            # Keep the extra capture
                            # until a durable recovery
                            # name is secured under this
                            # run's control: checking
                            # another name for
                            # redundancy and then
                            # unlinking the capture by
                            # name lets a concurrent
                            # withdrawal of that other
                            # name turn the unlink into
                            # deletion of the last
                            # recovery link. Retain the
                            # capture under a .bak- name
                            # first, verified against
                            # the backup inode; only
                            # then is the capture name
                            # dropped, through the
                            # verified helper, while the
                            # retained name still holds
                            # the predecessor whatever
                            # happens to the other
                            # holders.
                            durable = _retain_captured(
                                dir_fd, extra_capture,
                                tag, input_ids,
                                expected_id=backup_id)
                            if durable is not None:
                                if durable != extra_capture:
                                    _remove_if_id(
                                        dir_fd, extra_capture,
                                        backup_id, tag,
                                        input_ids)
                                # The rollback may already
                                # leave the predecessor
                                # under another verified
                                # holder (its backup name,
                                # or the destination
                                # restored with its exact
                                # bytes), but that holder
                                # is not protected through
                                # a deduplication removal:
                                # withdrawing it inside the
                                # removal window would
                                # turn the removal into
                                # deletion of the
                                # predecessor's last name,
                                # and re-linking from the
                                # descriptor cannot
                                # resurrect an inode with
                                # no surviving name. Keep
                                # the durable backup name
                                # on this failed-
                                # publication path and
                                # report it: a second
                                # backup name is harmless,
                                # a lost predecessor is
                                # not.
                                note = (
                                    f"{note}; the previous "
                                    "page is also kept as "
                                    f"{durable}")
                            else:
                                # Retention failed: the
                                # capture itself still
                                # holds the predecessor
                                # under its registered
                                # name, so report that
                                # name while it still
                                # holds the backup inode
                                # instead of reporting no
                                # recovery path.
                                try:
                                    named = os.stat(
                                        extra_capture,
                                        dir_fd=dir_fd,
                                        follow_symlinks=False)
                                    capture_holds = \
                                        _stat_id(named) == \
                                        backup_id
                                except OSError:
                                    capture_holds = False
                                if capture_holds:
                                    note = (
                                        f"{note}; the previous "
                                        "page is also kept as "
                                        f"{extra_capture}")
                                else:
                                    note = (
                                        f"{note}; the previous "
                                        "page could not be "
                                        "kept under a "
                                        "verified name")
                        raise OSError(f"{exc}; {note}")
                    # The publication is verified: record
                    # it, so a later run can tell this
                    # tool's own draft from an edited
                    # or foreign page by exact bytes.
                    _published_record_write(
                        dir_fd, tag,
                        hashlib.sha256(page_bytes).hexdigest(),
                        input_ids, page_id=staged_id)
                    retained_name = None
                    retained_id = None
                    pending_retire = False
                    if backup_name is not None:
                        retired = False
                        if previous_verified and \
                                previous_digest is not None:
                            # Defer retirement until
                            # every final check below
                            # has passed: retiring
                            # now would drop the
                            # predecessor's last
                            # names before the
                            # receipt checks, and a
                            # page displaced in that
                            # interval would refuse
                            # the receipt with the
                            # predecessor already
                            # gone. The backup and
                            # capture names stay
                            # reachable through the
                            # checks; retirement runs
                            # last, with the recovery
                            # descriptor still open.
                            pending_retire = True
                            retired = True
                        if not retired and not pending_retire:
                            # The replaced canonical file
                            # was not verified as this
                            # tool's own previous draft —
                            # another workflow's file in
                            # a shared output folder, or
                            # a draft edited since
                            # publication — so its backup
                            # is retained under a .bak-
                            # recovery name and named in
                            # the receipt instead of
                            # retired. Retention binds to
                            # the backup inode; when no
                            # name still holds it, the
                            # previous page is recovered
                            # through the bound recovery
                            # descriptor, and when even
                            # that fails the run reports a
                            # structured error instead of
                            # a success receipt that
                            # silently drops the previous
                            # page.
                            retained = _retain_captured(
                                dir_fd, backup_name, tag,
                                input_ids,
                                expected_id=backup_id)
                            if retained is not None:
                                try:
                                    named = os.stat(
                                        retained,
                                        dir_fd=dir_fd,
                                        follow_symlinks=False)
                                    if _stat_id(named) == \
                                            backup_id:
                                        retained_name = retained
                                        # The identity the
                                        # retention verified:
                                        # the backup inode
                                        # itself, carried
                                        # into the receipt
                                        # checks below
                                        # instead of being
                                        # re-derived from a
                                        # later stat, which
                                        # would adopt a
                                        # replacement's
                                        # identity as its
                                        # own proof.
                                        retained_id = backup_id
                                except OSError:
                                    pass
                            if retained_name is None:
                                retained_name, retained_id = \
                                    _previous_page_recovery(
                                        dir_fd, backup_name,
                                        backup_id, backup_fd,
                                        tag,
                                        captured_name=extra_capture,
                                        input_ids=input_ids)
                            if retained_name is None:
                                raise OSError(
                                    "page published but the "
                                    "previous page could not "
                                    "be retained under a "
                                    "verified name")
                            # The name must still hold
                            # the identity retention
                            # verified — the backup
                            # inode, or the retained
                            # copy's own identity when
                            # the descriptor's bytes
                            # were copied. A name
                            # replaced since retention
                            # verified it is recovered
                            # from the bound descriptor
                            # once; a second mismatch
                            # fails without naming the
                            # replacement.
                            try:
                                named = os.stat(
                                    retained_name,
                                    dir_fd=dir_fd,
                                    follow_symlinks=False)
                                holds = _stat_id(named) == \
                                    retained_id
                            except OSError:
                                holds = False
                            if not holds:
                                retained_name, retained_id = \
                                    _previous_page_recovery(
                                        dir_fd, backup_name,
                                        backup_id, backup_fd,
                                        tag,
                                        captured_name=extra_capture,
                                        input_ids=input_ids)
                                if retained_name is None:
                                    raise OSError(
                                        "page published but "
                                        "the previous page "
                                        "could not be "
                                        "retained under a "
                                        "verified name")
                                try:
                                    named = os.stat(
                                        retained_name,
                                        dir_fd=dir_fd,
                                        follow_symlinks=False)
                                    if _stat_id(named) != \
                                            retained_id:
                                        raise OSError(
                                            "page published "
                                            "but the previous "
                                            "page could not "
                                            "be retained "
                                            "under a verified "
                                            "name")
                                except OSError:
                                    raise OSError(
                                        "page published but "
                                        "the previous page "
                                        "could not be "
                                        "retained under a "
                                        "verified name")
                    if extra_capture is not None and \
                            not pending_retire and \
                            extra_capture != retained_name:
                        # Retirement or retention is
                        # complete and verified: the
                        # capture name is redundant now.
                        # Remove it through the verified
                        # helper, never by name after a
                        # check, and revalidate the
                        # retained name afterwards: a
                        # holder withdrawn during the
                        # removal is recovered from the
                        # descriptor instead of leaving
                        # the receipt naming a vanished
                        # backup.
                        _remove_if_id(
                            dir_fd, extra_capture,
                            backup_id, tag, input_ids)
                        if retained_name is not None:
                            try:
                                named = os.stat(
                                    retained_name,
                                    dir_fd=dir_fd,
                                    follow_symlinks=False)
                                retained_ok = \
                                    _stat_id(named) == \
                                    retained_id
                            except OSError:
                                retained_ok = False
                            if not retained_ok:
                                retained_name, retained_id = \
                                    _previous_page_recovery(
                                        dir_fd, backup_name,
                                        backup_id, backup_fd,
                                        tag,
                                        captured_name=None,
                                        input_ids=input_ids)
                                if retained_name is None:
                                    raise OSError(
                                        "page published but "
                                        "the previous page "
                                        "could not be retained "
                                        "under a verified "
                                        "name")
                    def verified_kept() -> str:
                        # Name the predecessor's
                        # location only while the
                        # name still holds the
                        # identity retention (or
                        # the backup binding)
                        # verified, rechecked at
                        # the moment the error is
                        # raised: a name replaced
                        # since verification is
                        # recovered from the open
                        # recovery descriptor
                        # once, and withheld when
                        # no verified name remains.
                        nonlocal retained_name, retained_id
                        if retained_name is not None:
                            try:
                                named = os.stat(
                                    retained_name,
                                    dir_fd=dir_fd,
                                    follow_symlinks=False)
                                if _stat_id(named) == \
                                        retained_id:
                                    return ("; the previous "
                                            "page is kept "
                                            f"as {retained_name}")
                            except OSError:
                                pass
                            retained_name, retained_id = \
                                _previous_page_recovery(
                                    dir_fd, backup_name,
                                    backup_id, backup_fd,
                                    tag,
                                    captured_name=extra_capture,
                                    input_ids=input_ids)
                            if retained_name is not None:
                                try:
                                    named = os.stat(
                                        retained_name,
                                        dir_fd=dir_fd,
                                        follow_symlinks=False)
                                    if _stat_id(named) == \
                                            retained_id:
                                        return ("; the previous "
                                                "page is kept "
                                                f"as {retained_name}")
                                except OSError:
                                    pass
                            retained_name = None
                            retained_id = None
                            return ""
                        if pending_retire:
                            # Report the predecessor
                            # only through the recovery
                            # helper: it drops a
                            # capture's sweep record
                            # before naming it (a
                            # still-registered .trash-
                            # name is one the next
                            # run's sweep can unlink)
                            # and falls back to a
                            # .bak- retention when the
                            # drop fails.
                            retained_name, retained_id = \
                                _previous_page_recovery(
                                    dir_fd, backup_name,
                                    backup_id, backup_fd,
                                    tag,
                                    captured_name=extra_capture,
                                    input_ids=input_ids)
                            if retained_name is not None:
                                return ("; the previous "
                                        "page is kept "
                                        f"as {retained_name}")
                        return ""

                    # Final identity check immediately
                    # before the receipt is built: a
                    # page displaced after the commit
                    # must not be vouched for by a
                    # success receipt.
                    try:
                        named = os.stat(page_name,
                                        dir_fd=dir_fd,
                                        follow_symlinks=False)
                        displaced = \
                            _stat_id(named) != staged_id
                    except OSError:
                        displaced = True
                    if displaced:
                        raise OSError(
                            "published page was displaced "
                            f"after commit{verified_kept()}")
                    # Identity alone is not enough: an
                    # in-place edit during retention
                    # keeps the inode, so re-read the
                    # published bytes and require the
                    # staged digest before a success
                    # receipt vouches for them. A
                    # mismatch is reported without
                    # undoing the foreign edit.
                    # CR23: registry cleanup runs before
                    # this final check, never after it:
                    # a peer edit landing during cleanup
                    # must still fail the check instead
                    # of riding a success receipt.
                    _registry_prune(dir_fd, tag, input_ids)
                    try:
                        pub_fd = os.open(
                            page_name,
                            os.O_RDONLY | os.O_NOFOLLOW
                            | os.O_NONBLOCK, dir_fd=dir_fd)
                        try:
                            published = os.fstat(pub_fd)
                            changed = not stat.S_ISREG(
                                published.st_mode) or \
                                _stat_id(published) != staged_id or \
                                _hash_fd(pub_fd) != hashlib.sha256(
                                    page_bytes).hexdigest()
                            if not changed:
                                # The descriptor verified
                                # the staged inode, but a
                                # peer can replace the
                                # canonical name while
                                # the hash runs: the
                                # receipt vouches for a
                                # path, so the name must
                                # still name the verified
                                # inode after the hash,
                                # not only at open time.
                                named = os.stat(
                                    page_name, dir_fd=dir_fd,
                                    follow_symlinks=False)
                                changed = \
                                    _stat_id(named) != staged_id
                        finally:
                            os.close(pub_fd)
                    except OSError:
                        changed = True
                    if changed:
                        raise OSError(
                            "published page changed after "
                            f"commit{verified_kept()}")
                    # Resolve the receipt's folder once,
                    # after registry cleanup and the
                    # final check, and build both paths
                    # from that one value: a folder
                    # renamed during cleanup must be
                    # named by its current name, and
                    # two resolutions at different
                    # moments can name different
                    # folders when the folder is
                    # renamed between them. A resolution failure here
                    # does not undo the committed page
                    # or its verified retention; it
                    # reports a structured error naming
                    # where the previous page is kept.
                    try:
                        dir_path = _effective_dir_path(
                            dir_fd, root / "audit-page")
                    except OSError as exc:
                        if retained_name is not None:
                            try:
                                named = os.stat(
                                    retained_name,
                                    dir_fd=dir_fd,
                                    follow_symlinks=False)
                                if _stat_id(named) != \
                                        retained_id:
                                    retained_name = None
                                    retained_id = None
                            except OSError:
                                retained_name = None
                                retained_id = None
                        if retained_name is None and \
                                backup_name is not None:
                            retained_name, retained_id = \
                                _previous_page_recovery(
                                    dir_fd, backup_name,
                                    backup_id, backup_fd, tag,
                                    captured_name=extra_capture,
                                    input_ids=input_ids)
                        kept = (
                            f"; the previous page is kept "
                            f"as {retained_name}"
                            if retained_name is not None
                            else "")
                        raise OSError(
                            f"{exc}; the page was "
                            f"published{kept}")
                    if retained_name is not None:
                        # A successful resolution proves
                        # nothing about the retained
                        # name: a peer can replace it
                        # while the folder resolves.
                        # Recheck the retained file's
                        # identity here too, recover
                        # from the still-open backup
                        # descriptor when it moved, and
                        # fail without naming the
                        # replacement when recovery
                        # cannot verify a name.
                        try:
                            named = os.stat(
                                retained_name,
                                dir_fd=dir_fd,
                                follow_symlinks=False)
                            moved = _stat_id(named) != \
                                retained_id
                        except OSError:
                            moved = True
                        if moved:
                            # Carry the identity the
                            # recovery verified, and
                            # require the name to
                            # still hold it: adopting
                            # a fresh stat here would
                            # let a replacement verify
                            # against its own
                            # identity and ride the
                            # receipt as the previous
                            # page's backup.
                            retained_name, retained_id = \
                                _previous_page_recovery(
                                    dir_fd, backup_name,
                                    backup_id, backup_fd, tag,
                                    captured_name=extra_capture,
                                    input_ids=input_ids)
                            if retained_name is None:
                                raise OSError(
                                    "page published but the "
                                    "previous page could not "
                                    "be retained under a "
                                    "verified name")
                            try:
                                named = os.stat(
                                    retained_name,
                                    dir_fd=dir_fd,
                                    follow_symlinks=False)
                                if _stat_id(named) != \
                                        retained_id:
                                    raise OSError(
                                        "page published but "
                                        "the previous page "
                                        "could not be "
                                        "retained under a "
                                        "verified name")
                            except OSError:
                                raise OSError(
                                    "page published but the "
                                    "previous page could not "
                                    "be retained under a "
                                    "verified name")
                    # The late recovery above runs
                    # after the final content check,
                    # and the retained-name check
                    # verifies identity only: a peer
                    # can edit the canonical page in
                    # place during recovery without
                    # changing its inode. Re-verify
                    # the published bytes through a
                    # no-follow descriptor before
                    # the receipt vouches for them,
                    # and withhold the success
                    # receipt on mismatch. This
                    # narrows the window without
                    # closing it; the publisher's
                    # independent hash check remains
                    # the final control.
                    try:
                        pub_fd = os.open(
                            page_name,
                            os.O_RDONLY | os.O_NOFOLLOW
                            | os.O_NONBLOCK, dir_fd=dir_fd)
                        try:
                            published = os.fstat(pub_fd)
                            changed = not stat.S_ISREG(
                                published.st_mode) or \
                                _stat_id(published) != staged_id or \
                                _hash_fd(pub_fd) != hashlib.sha256(
                                    page_bytes).hexdigest()
                            if not changed:
                                named = os.stat(
                                    page_name, dir_fd=dir_fd,
                                    follow_symlinks=False)
                                changed = \
                                    _stat_id(named) != staged_id
                        finally:
                            os.close(pub_fd)
                    except OSError:
                        changed = True
                    if changed:
                        raise OSError(
                            "published page changed after "
                            f"commit{verified_kept()}")
                    # Final receipt checks, ordered
                    # so retirement runs only after
                    # every check that can refuse the
                    # receipt has passed, and the
                    # receipt paths are built from
                    # observations made after the
                    # last recovery: resolve the
                    # folder, revalidate the retained
                    # backup against the identity
                    # retention verified, re-read the
                    # published bytes, and only then
                    # retire the verified predecessor.
                    # After retirement the published
                    # bytes and the retained name are
                    # checked once more, paired with
                    # a fresh folder resolution, so
                    # an in-place edit or a
                    # retained-name swap during
                    # retirement or recovery cannot
                    # ride a success receipt naming
                    # stale bytes or a replacement
                    # backup.
                    def final_page_state() -> str:
                        try:
                            pub_fd = os.open(
                                page_name,
                                os.O_RDONLY | os.O_NOFOLLOW
                                | os.O_NONBLOCK,
                                dir_fd=dir_fd)
                            try:
                                published = os.fstat(pub_fd)
                                if not stat.S_ISREG(
                                        published.st_mode) \
                                        or _stat_id(
                                            published) \
                                        != staged_id:
                                    return "displaced"
                                if _hash_fd(pub_fd) != \
                                        hashlib.sha256(
                                            page_bytes
                                        ).hexdigest():
                                    return "changed"
                                named = os.stat(
                                    page_name,
                                    dir_fd=dir_fd,
                                    follow_symlinks=False)
                                return ("ok"
                                        if _stat_id(named)
                                        == staged_id
                                        else "displaced")
                            finally:
                                os.close(pub_fd)
                        except OSError:
                            return "displaced"

                    def retained_holds() -> bool:
                        if retained_name is None:
                            return True
                        try:
                            named = os.stat(
                                retained_name,
                                dir_fd=dir_fd,
                                follow_symlinks=False)
                            return _stat_id(named) == \
                                retained_id
                        except OSError:
                            return False

                    def predecessor_changed() -> bool:
                        # The predecessor's bytes as
                        # bound through its recovery
                        # descriptor, re-read now: an
                        # editor holding the old draft
                        # open writes through the same
                        # inode every backup name
                        # links, so identity checks
                        # alone cannot see its
                        # correction. Unreadable bytes
                        # count as changed: retirement
                        # must not proceed over a
                        # predecessor whose current
                        # bytes cannot be vouched for.
                        if backup_fd is None \
                                or previous_digest is None:
                            return False
                        try:
                            os.lseek(backup_fd, 0,
                                     os.SEEK_SET)
                            return _hash_fd(backup_fd) != \
                                previous_digest
                        except OSError:
                            return True

                    def recheck_retained() -> bool:
                        nonlocal retained_name, retained_id
                        if retained_name is None \
                                or retained_holds():
                            return False
                        retained_name, retained_id = \
                            _previous_page_recovery(
                                dir_fd, backup_name,
                                backup_id, backup_fd, tag,
                                captured_name=extra_capture,
                                input_ids=input_ids)
                        if retained_name is None \
                                or not retained_holds():
                            raise OSError(
                                "page published but the "
                                "previous page could not "
                                "be retained under a "
                                "verified name")
                        return True

                    def resolve_folder():
                        nonlocal resolved_dir_path
                        try:
                            resolved_dir_path = \
                                _effective_dir_path(
                                    dir_fd,
                                    root / "audit-page")
                            return resolved_dir_path
                        except OSError as exc:
                            raise OSError(
                                f"{exc}; the page was "
                                f"published{verified_kept()}")

                    def check_final_page():
                        state = final_page_state()
                        if state == "displaced":
                            raise OSError(
                                "published page was "
                                "displaced after "
                                f"commit{verified_kept()}")
                        if state == "changed":
                            raise OSError(
                                "published page changed "
                                f"after commit{verified_kept()}")

                    terminal_helpers = None
                    dir_path = resolve_folder()
                    if recheck_retained():
                        # Recovery ran after the
                        # resolution: verify the
                        # receipt paths from fresh
                        # observations, not a mix of
                        # pre- and post-recovery ones.
                        dir_path = resolve_folder()
                        recheck_retained()
                    check_final_page()
                    # Pair the final observations
                    # before any retirement: a
                    # retained name or the page
                    # itself can move during any one
                    # check, so repeat the pairing
                    # until resolution, retained
                    # identity, and page bytes are
                    # all verified in one pass. The
                    # predecessor keeps its verified
                    # name through every one of
                    # these checks: retirement runs
                    # only after a pass succeeds, so
                    # a check that refuses the
                    # receipt never has to recover
                    # the predecessor from the
                    # descriptor alone.
                    for _pair in range(3):
                        dir_path = resolve_folder()
                        if recheck_retained():
                            continue
                        check_final_page()
                        # The folder itself can move
                        # while the page hash runs:
                        # resolve again after it, and
                        # revalidate the retained
                        # name against that fresh
                        # resolution before pairing
                        # the receipt paths with it.
                        dir_path = resolve_folder()
                        if recheck_retained():
                            continue
                        # The page can also be
                        # edited in place during
                        # that last lookup, after
                        # the hash: re-read it
                        # before accepting the
                        # pass, or the receipt
                        # vouches for bytes the
                        # reported path no longer
                        # holds.
                        check_final_page()
                        # The folder can move during
                        # that reread's hash while
                        # every dir_fd check still
                        # passes: the saved path
                        # must still name the bound
                        # folder before the pass is
                        # accepted, and the page is
                        # re-read once more after
                        # the revalidation so an
                        # edit during it is caught
                        # too.
                        if resolve_folder() != dir_path:
                            continue
                        check_final_page()
                        if resolve_folder() != dir_path:
                            continue
                        if retained_holds():
                            break
                    else:
                        # Retry exhaustion is not a
                        # pass: a recovery here runs
                        # after the last resolution,
                        # so resolve, recheck, and
                        # re-read the page from
                        # post-recovery observations,
                        # and refuse the receipt if
                        # the observations still do
                        # not pair.
                        dir_path = resolve_folder()
                        recovered = recheck_retained()
                        check_final_page()
                        if recovered:
                            dir_path = resolve_folder()
                            recovered = recheck_retained()
                            check_final_page()
                        if recovered:
                            dir_path = resolve_folder()
                            check_final_page()
                        if not retained_holds():
                            raise OSError(
                                "page published but the "
                                "previous page could not "
                                "be retained under a "
                                "verified name")
                        fresh_path = resolve_folder()
                        if fresh_path != dir_path:
                            dir_path = fresh_path
                            recheck_retained()
                            check_final_page()
                            if resolve_folder() != dir_path:
                                raise OSError(
                                    "output folder moved "
                                    "during the final "
                                    "checks; the page was "
                                    f"published{verified_kept()}")
                            check_final_page()
                            if not retained_holds():
                                raise OSError(
                                    "page published but "
                                    "the previous page "
                                    "could not be retained "
                                    "under a verified name")
                    if pending_retire:
                        # Bind a protective name to
                        # the predecessor before
                        # retiring its backup name:
                        # the post-retirement checks
                        # below can still refuse
                        # the receipt, and naming
                        # the predecessor then must
                        # not depend on copying its
                        # bytes from the descriptor.
                        protective_name = None
                        if backup_fd is not None \
                                and backup_id is not None:
                            for _try in range(3):
                                candidate = (
                                    f".bak-{tag}-"
                                    f"{os.urandom(6).hex()}"
                                    ".tmp")
                                if _link_fd_into(
                                        backup_fd,
                                        candidate,
                                        dir_fd,
                                        backup_id):
                                    protective_name = \
                                        candidate
                                    break
                        # Without a protective name
                        # the retirement would leave
                        # the predecessor reachable
                        # only through its descriptor
                        # while the checks below can
                        # still refuse the receipt:
                        # keep the verified backup
                        # name instead of retiring
                        # it.
                        retired_now = False
                        if protective_name is not None:
                            retired_now = \
                                _retire_backup_name(
                                    dir_fd, backup_name,
                                    backup_id, tag,
                                    input_ids,
                                    expected_digest=previous_digest)
                        extra_removed = True
                        if retired_now:
                            if extra_capture is not None:
                                # Track this removal: the
                                # extra capture is another
                                # name for the predecessor
                                # inode, so retirement is
                                # complete only when it is
                                # gone too. Its failure
                                # keeps the protective name
                                # (and the receipt's backup
                                # field) below.
                                extra_removed = \
                                    _remove_if_id(
                                        dir_fd, extra_capture,
                                        backup_id, tag,
                                        input_ids)
                            if protective_name is not None:
                                retained_name = \
                                    protective_name
                                retained_id = backup_id
                        else:
                            protective_holds = False
                            if protective_name is not None:
                                try:
                                    named = os.stat(
                                        protective_name,
                                        dir_fd=dir_fd,
                                        follow_symlinks=False)
                                    protective_holds = \
                                        _stat_id(named) == \
                                        backup_id
                                except OSError:
                                    protective_holds = False
                            if protective_holds:
                                retained_name = \
                                    protective_name
                                retained_id = backup_id
                            else:
                                retained_name, retained_id = \
                                    _previous_page_recovery(
                                        dir_fd, backup_name,
                                        backup_id, backup_fd,
                                        tag,
                                        captured_name=extra_capture,
                                        input_ids=input_ids)
                            if retained_name is None:
                                raise OSError(
                                    "page published but "
                                    "the previous page "
                                    "could not be "
                                    "retained under a "
                                    "verified name")
                        # Retirement and any late
                        # recovery are themselves
                        # windows: an in-place edit
                        # or a folder move during
                        # either must not ride the
                        # receipt. Re-read the page,
                        # resolve after the read,
                        # recheck the retained name,
                        # and re-read once more
                        # before the receipt paths
                        # are built.
                        check_final_page()
                        dir_path = resolve_folder()
                        if recheck_retained():
                            dir_path = resolve_folder()
                        check_final_page()
                        if not retained_holds():
                            raise OSError(
                                "page published but the "
                                "previous page could not "
                                "be retained under a "
                                "verified name"
                                f"{verified_kept()}")
                        fresh_path = resolve_folder()
                        if fresh_path != dir_path:
                            dir_path = fresh_path
                            recheck_retained()
                            check_final_page()
                            if resolve_folder() != dir_path:
                                raise OSError(
                                    "output folder moved "
                                    "during the final "
                                    "checks; the page was "
                                    f"published{verified_kept()}")
                            check_final_page()
                            if not retained_holds():
                                raise OSError(
                                    "page published but "
                                    "the previous page "
                                    "could not be retained "
                                    "under a verified name"
                                    f"{verified_kept()}")
                        if retired_now \
                                and protective_name is not None:
                            # Every receipt check has
                            # passed and the receipt
                            # paths are paired: the
                            # protective name is the
                            # verified predecessor's
                            # last name, and retiring
                            # it completes the
                            # retirement the record
                            # authorized.
                            # Remove the protective name
                            # only while retirement can
                            # still complete: the extra
                            # capture must already be
                            # gone, and the predecessor's
                            # bytes must still be the
                            # verified ones. An editor
                            # holding the old draft open
                            # writes through this same
                            # inode, so a correction
                            # after retirement's digest
                            # recheck would otherwise
                            # disappear with this last
                            # link while every identity
                            # check passes.
                            removed = False
                            guard_name = None
                            if extra_removed \
                                    and not predecessor_changed():
                                # Preserve a name on
                                # the predecessor
                                # inode before the
                                # protective name is
                                # removed: an editor
                                # holding the old
                                # draft open can
                                # correct it during
                                # that removal, and
                                # recovery after the
                                # last name is gone
                                # depends on a copy
                                # that can itself fail
                                # (ENOSPC), losing the
                                # edited bytes when
                                # the descriptor
                                # closes. A guard link
                                # made while the
                                # inode is still named
                                # keeps the edited
                                # inode reachable
                                # whatever lands
                                # during the removal.
                                guard_name = (
                                    f".bak-{tag}-"
                                    f"{os.urandom(6).hex()}.tmp")
                                linked = _link_fd_into(
                                    backup_fd, guard_name,
                                    dir_fd, backup_id)
                                if not linked:
                                    try:
                                        os.link(
                                            protective_name,
                                            guard_name,
                                            src_dir_fd=dir_fd,
                                            dst_dir_fd=dir_fd,
                                            follow_symlinks=False)
                                        named = os.stat(
                                            guard_name,
                                            dir_fd=dir_fd,
                                            follow_symlinks=False)
                                        linked = _stat_id(
                                            named) == backup_id
                                        if not linked:
                                            # The name no
                                            # longer holds the
                                            # entry this link
                                            # created: a writer
                                            # replaced it
                                            # before the stat,
                                            # so the observed
                                            # identity is the
                                            # writer's, never
                                            # removal authority.
                                            # Leave the occupant
                                            # and keep the
                                            # protective name
                                            # as the retained
                                            # predecessor.
                                            pass
                                    except OSError:
                                        linked = False
                                if linked:
                                    removed = _remove_if_id(
                                        dir_fd,
                                        protective_name,
                                        backup_id, tag,
                                        input_ids)
                                else:
                                    guard_name = None
                            if removed:
                                retained_name = None
                                retained_id = None
                                if predecessor_changed():
                                    # The correction
                                    # landed during the
                                    # removal itself:
                                    # the guard name
                                    # still names the
                                    # edited inode, so
                                    # name it in the
                                    # receipt instead of
                                    # reporting a clean
                                    # retirement over
                                    # changed bytes.
                                    retained_name = guard_name
                                    retained_id = backup_id
                                else:
                                    # The bytes are
                                    # still the verified
                                    # ones. Retire the
                                    # guard name only
                                    # after a verified
                                    # copy of those
                                    # bytes exists: a
                                    # correction
                                    # landing during
                                    # the guard removal
                                    # is then preserved
                                    # by rewriting the
                                    # copy in place,
                                    # never by a copy
                                    # created after the
                                    # inode lost its
                                    # last name.
                                    copy_name = (
                                        f".bak-{tag}-"
                                        f"{os.urandom(6).hex()}.tmp")
                                    copy_id = None
                                    copy_fd = None
                                    try:
                                        os.lseek(
                                            backup_fd, 0,
                                            os.SEEK_SET)
                                        data = _read_fd(
                                            backup_fd)
                                        if hashlib.sha256(
                                                data).hexdigest() \
                                                != previous_digest:
                                            raise OSError(
                                                "predecessor "
                                                "changed")
                                        copy_fd = os.open(
                                            copy_name,
                                            os.O_CREAT
                                            | os.O_EXCL
                                            | os.O_RDWR
                                            | os.O_NOFOLLOW,
                                            0o600,
                                            dir_fd=dir_fd)
                                        copy_id = _stat_id(
                                            os.fstat(copy_fd))
                                        view = memoryview(data)
                                        while view:
                                            view = view[
                                                os.write(
                                                    copy_fd,
                                                    view):]
                                        os.fsync(copy_fd)
                                    except OSError:
                                        # No verified
                                        # copy: keep the
                                        # guard name as
                                        # the retained
                                        # predecessor
                                        # instead of
                                        # retiring it.
                                        if copy_fd is not None:
                                            os.close(copy_fd)
                                            copy_fd = None
                                        if copy_id is not None:
                                            _remove_if_id(
                                                dir_fd,
                                                copy_name,
                                                copy_id, tag,
                                                input_ids)
                                        retained_name = guard_name
                                        retained_id = backup_id
                                    if copy_fd is not None:
                                        # Keep a verified
                                        # name on the
                                        # predecessor inode
                                        # until a copy of
                                        # its current bytes
                                        # is verified: each
                                        # round links a
                                        # fresh guard name
                                        # before removing
                                        # the older one, so
                                        # a correction
                                        # landing during a
                                        # guard removal
                                        # stays named by
                                        # the fresh guard
                                        # while the copy is
                                        # rewritten and
                                        # verified. Only a
                                        # final removal
                                        # after which the
                                        # bytes are still
                                        # the verified ones
                                        # completes the
                                        # retirement.
                                        def rewrite_copy():
                                            os.lseek(
                                                backup_fd, 0,
                                                os.SEEK_SET)
                                            data = _read_fd(
                                                backup_fd)
                                            os.lseek(
                                                copy_fd, 0,
                                                os.SEEK_SET)
                                            os.ftruncate(
                                                copy_fd, 0)
                                            view = memoryview(
                                                data)
                                            while view:
                                                view = view[
                                                    os.write(
                                                        copy_fd,
                                                        view):]
                                            os.fsync(copy_fd)
                                            os.lseek(
                                                copy_fd, 0,
                                                os.SEEK_SET)
                                            digest = hashlib.sha256(
                                                data).hexdigest()
                                            if _hash_fd(
                                                    copy_fd) != digest:
                                                raise OSError(
                                                    "backup copy "
                                                    "differs")
                                            # The digest of
                                            # the bytes the
                                            # snapshot holds:
                                            # callers use it
                                            # as the change
                                            # baseline, so an
                                            # edit landing
                                            # after this
                                            # copy read is
                                            # detected
                                            # against the
                                            # snapshot, not
                                            # absorbed into
                                            # the baseline.
                                            return digest

                                        def drop_copy():
                                            if copy_id is not None:
                                                _remove_if_id(
                                                    dir_fd,
                                                    copy_name,
                                                    copy_id, tag,
                                                    input_ids)

                                        def retain_unverified_capture():
                                            # The terminal capture
                                            # could not be examined
                                            # or restored, but it
                                            # still holds the
                                            # predecessor: retain
                                            # it under a durable
                                            # name, or name the
                                            # capture itself while
                                            # it still holds the
                                            # backup inode, so the
                                            # failure reports a
                                            # reachable recovery
                                            # path instead of none.
                                            retained = \
                                                _retain_captured(
                                                    dir_fd,
                                                    guard_name,
                                                    tag, input_ids,
                                                    expected_id=backup_id)
                                            if retained is not None:
                                                return retained, \
                                                    backup_id
                                            try:
                                                named = os.stat(
                                                    guard_name,
                                                    dir_fd=dir_fd,
                                                    follow_symlinks=False)
                                                if _stat_id(named) \
                                                        == backup_id:
                                                    return guard_name, \
                                                        backup_id
                                            except OSError:
                                                pass
                                            return None, None

                                        def retain_guard():
                                            # The guard
                                            # name still
                                            # holds the
                                            # predecessor
                                            # inode: keep
                                            # it as the
                                            # retained
                                            # predecessor
                                            # instead of
                                            # dropping the
                                            # edited
                                            # inode's last
                                            # name.
                                            nonlocal copy_fd
                                            os.close(copy_fd)
                                            copy_fd = None
                                            drop_copy()
                                            return guard_name, backup_id

                                        def link_guard(name):
                                            if _link_fd_into(
                                                    backup_fd,
                                                    name,
                                                    dir_fd,
                                                    backup_id):
                                                return True
                                            try:
                                                os.link(
                                                    guard_name,
                                                    name,
                                                    src_dir_fd=dir_fd,
                                                    dst_dir_fd=dir_fd,
                                                    follow_symlinks=False)
                                                named = os.stat(
                                                    name,
                                                    dir_fd=dir_fd,
                                                    follow_symlinks=False)
                                                if _stat_id(
                                                        named) == backup_id:
                                                    return True
                                                # The name no
                                                # longer holds
                                                # the entry this
                                                # link created: a
                                                # writer replaced
                                                # it before the
                                                # stat, so the
                                                # observed
                                                # identity is the
                                                # writer's, never
                                                # removal
                                                # authority. Leave
                                                # the occupant;
                                                # the caller keeps
                                                # the existing
                                                # guard.
                                                return False
                                            except OSError:
                                                pass
                                            return False

                                        def drop_last_guard():
                                            # Drop the last
                                            # guard name only
                                            # while the bytes
                                            # are still the
                                            # verified ones,
                                            # and never
                                            # through an
                                            # unlink that is
                                            # the inode's
                                            # last name when
                                            # it runs: capture
                                            # the guard,
                                            # recheck while
                                            # the capture
                                            # names the
                                            # inode, link a
                                            # spare guard
                                            # from the
                                            # descriptor, and
                                            # only then
                                            # unlink the
                                            # capture. A
                                            # correction
                                            # landing at
                                            # that unlink
                                            # stays named by
                                            # the spare
                                            # guard, so the
                                            # caller rewrites
                                            # the verified
                                            # copy while the
                                            # edited inode
                                            # is named — or
                                            # keeps the spare
                                            # guard when the
                                            # rewrite fails —
                                            # instead of
                                            # copying from a
                                            # descriptor
                                            # whose inode
                                            # lost its last
                                            # name. Only
                                            # after an
                                            # unchanged
                                            # recheck with
                                            # the spare in
                                            # place is the
                                            # spare itself
                                            # dropped, through
                                            # the same capture
                                            # recheck, while
                                            # the verified
                                            # copy still
                                            # exists. Returns
                                            # "dropped",
                                            # "restored" (a
                                            # guard name
                                            # holds the
                                            # predecessor
                                            # again), "lost"
                                            # (removal
                                            # confirmed, or
                                            # the name was
                                            # taken), or
                                            # "unverified" (a
                                            # metadata check
                                            # failed, so
                                            # removal is not
                                            # confirmed and
                                            # the caller must
                                            # establish a
                                            # recovery name
                                            # instead of
                                            # succeeding over
                                            # an orphaned
                                            # capture).
                                            nonlocal guard_name

                                            def restore_capture(capture_name):
                                                nonlocal guard_name
                                                if _restore_captured(
                                                        dir_fd,
                                                        capture_name,
                                                        guard_name,
                                                        backup_id):
                                                    return True
                                                retained = _retain_captured(
                                                    dir_fd,
                                                    capture_name,
                                                    tag,
                                                    input_ids,
                                                    expected_id=backup_id)
                                                if retained is not None:
                                                    guard_name = retained
                                                    return True
                                                return False

                                            def capture_guard():
                                                nonlocal guard_name
                                                capture_name = (
                                                    f".trash-{tag}-"
                                                    f"{os.urandom(6).hex()}.tmp")
                                                try:
                                                    os.replace(
                                                        guard_name,
                                                        capture_name,
                                                        src_dir_fd=dir_fd,
                                                        dst_dir_fd=dir_fd)
                                                except FileNotFoundError:
                                                    return None, "lost"
                                                except OSError:
                                                    try:
                                                        named = os.stat(
                                                            guard_name,
                                                            dir_fd=dir_fd,
                                                            follow_symlinks=False)
                                                        if _stat_id(
                                                                named) == backup_id:
                                                            return None, "restored"
                                                    except FileNotFoundError:
                                                        return None, "lost"
                                                    except OSError:
                                                        return None, "unverified"
                                                    return None, "lost"
                                                try:
                                                    captured = os.stat(
                                                        capture_name,
                                                        dir_fd=dir_fd,
                                                        follow_symlinks=False)
                                                except FileNotFoundError:
                                                    return None, "lost"
                                                except OSError:
                                                    # The capture
                                                    # may still
                                                    # hold the
                                                    # predecessor:
                                                    # an unexamined
                                                    # capture is
                                                    # not a
                                                    # completed
                                                    # removal.
                                                    # Restore it
                                                    # to a guard
                                                    # name, or
                                                    # report the
                                                    # removal
                                                    # unverified
                                                    # so the
                                                    # caller
                                                    # establishes
                                                    # a recovery
                                                    # name.
                                                    if restore_capture(
                                                            capture_name):
                                                        return None, "restored"
                                                    # The capture may
                                                    # still hold the
                                                    # predecessor:
                                                    # register it so
                                                    # the retry sweep
                                                    # can recover it,
                                                    # and keep it as
                                                    # the guard name
                                                    # so the terminal
                                                    # failure can
                                                    # name it instead
                                                    # of reporting no
                                                    # recovery path.
                                                    _registry_add(
                                                        dir_fd, tag,
                                                        capture_name,
                                                        backup_id,
                                                        input_ids)
                                                    guard_name = \
                                                        capture_name
                                                    return None, "unverified"
                                                if _stat_id(
                                                        captured) != backup_id:
                                                    _restore_captured(
                                                        dir_fd,
                                                        capture_name,
                                                        guard_name,
                                                        _stat_id(captured))
                                                    return None, "lost"
                                                _registry_add(
                                                    dir_fd, tag,
                                                    capture_name,
                                                    backup_id,
                                                    input_ids)
                                                return capture_name, None

                                            capture_name, outcome = capture_guard()
                                            if capture_name is None:
                                                return outcome
                                            if predecessor_changed():
                                                return "restored" if restore_capture(
                                                    capture_name) else "lost"
                                            spare = (
                                                f".bak-{tag}-"
                                                f"{os.urandom(6).hex()}.tmp")
                                            if not _link_fd_into(
                                                    backup_fd,
                                                    spare,
                                                    dir_fd,
                                                    backup_id):
                                                # No spare
                                                # name: keep
                                                # the capture
                                                # as the guard
                                                # instead of
                                                # unlinking
                                                # the last
                                                # name.
                                                return "restored" if restore_capture(
                                                    capture_name) else "lost"
                                            try:
                                                os.unlink(
                                                    capture_name,
                                                    dir_fd=dir_fd)
                                            except OSError:
                                                guard_name = spare
                                                return "restored"
                                            guard_name = spare
                                            if predecessor_changed():
                                                return "restored"
                                            capture_name, outcome = capture_guard()
                                            if capture_name is None:
                                                return outcome
                                            if predecessor_changed():
                                                return "restored" if restore_capture(
                                                    capture_name) else "lost"
                                            # The second unlink
                                            # gets the same spare
                                            # protection as the
                                            # first: link a fresh
                                            # guard name before
                                            # unlinking the
                                            # capture, so a
                                            # correction landing
                                            # during this unlink
                                            # stays named by the
                                            # fresh guard while
                                            # the copy is
                                            # rewritten, and a
                                            # rewrite that fails
                                            # keeps that guard
                                            # instead of losing
                                            # the corrected bytes
                                            # with the last name.
                                            spare = (
                                                f".bak-{tag}-"
                                                f"{os.urandom(6).hex()}.tmp")
                                            if not _link_fd_into(
                                                    backup_fd,
                                                    spare,
                                                    dir_fd,
                                                    backup_id):
                                                return "restored" if restore_capture(
                                                    capture_name) else "lost"
                                            try:
                                                os.unlink(
                                                    capture_name,
                                                    dir_fd=dir_fd)
                                            except OSError:
                                                guard_name = spare
                                                return "restored"
                                            guard_name = spare
                                            if predecessor_changed():
                                                return "restored"
                                            capture_name, outcome = capture_guard()
                                            if capture_name is None:
                                                return outcome
                                            if predecessor_changed():
                                                return "restored" if restore_capture(
                                                    capture_name) else "lost"
                                            # Final unlink only
                                            # while the verified
                                            # copy holds the
                                            # predecessor's
                                            # current bytes: a
                                            # copy that no longer
                                            # matches the
                                            # descriptor keeps
                                            # the capture as the
                                            # guard instead.
                                            try:
                                                os.lseek(
                                                    backup_fd, 0,
                                                    os.SEEK_SET)
                                                current_digest = \
                                                    _hash_fd(
                                                        backup_fd)
                                                os.lseek(
                                                    copy_fd, 0,
                                                    os.SEEK_SET)
                                                copy_current = \
                                                    _hash_fd(
                                                        copy_fd) == \
                                                    current_digest
                                            except OSError:
                                                copy_current = False
                                            if not copy_current:
                                                return "restored" if restore_capture(
                                                    capture_name) else "lost"
                                            # The third unlink
                                            # gets the same spare
                                            # protection as the
                                            # first two: link a
                                            # fresh guard name
                                            # before unlinking
                                            # the capture, so a
                                            # correction landing
                                            # during this unlink
                                            # stays named by the
                                            # fresh guard while
                                            # the copy is
                                            # rewritten, and a
                                            # rewrite that fails
                                            # keeps that guard
                                            # instead of losing
                                            # the corrected
                                            # bytes with the
                                            # last name. Only
                                            # after unchanged
                                            # and copy-current
                                            # rechecks with the
                                            # spare in place is
                                            # the spare itself
                                            # dropped, through
                                            # the same capture
                                            # recheck, while
                                            # the verified copy
                                            # still exists.
                                            spare = (
                                                f".bak-{tag}-"
                                                f"{os.urandom(6).hex()}.tmp")
                                            if not _link_fd_into(
                                                    backup_fd,
                                                    spare,
                                                    dir_fd,
                                                    backup_id):
                                                return "restored" if restore_capture(
                                                    capture_name) else "lost"
                                            try:
                                                os.unlink(
                                                    capture_name,
                                                    dir_fd=dir_fd)
                                            except OSError:
                                                guard_name = spare
                                                return "restored"
                                            guard_name = spare
                                            if predecessor_changed():
                                                return "restored"
                                            try:
                                                os.lseek(
                                                    backup_fd, 0,
                                                    os.SEEK_SET)
                                                current_digest = \
                                                    _hash_fd(
                                                        backup_fd)
                                                os.lseek(
                                                    copy_fd, 0,
                                                    os.SEEK_SET)
                                                copy_current = \
                                                    _hash_fd(
                                                        copy_fd) == \
                                                    current_digest
                                            except OSError:
                                                copy_current = False
                                            if not copy_current:
                                                return "restored"
                                            capture_name, outcome = capture_guard()
                                            if capture_name is None:
                                                return outcome
                                            if predecessor_changed():
                                                return "restored" if restore_capture(
                                                    capture_name) else "lost"
                                            try:
                                                os.lseek(
                                                    backup_fd, 0,
                                                    os.SEEK_SET)
                                                current_digest = \
                                                    _hash_fd(
                                                        backup_fd)
                                                os.lseek(
                                                    copy_fd, 0,
                                                    os.SEEK_SET)
                                                copy_current = \
                                                    _hash_fd(
                                                        copy_fd) == \
                                                    current_digest
                                            except OSError:
                                                copy_current = False
                                            if not copy_current:
                                                return "restored" if restore_capture(
                                                    capture_name) else "lost"
                                            # The final unlink gets
                                            # the same spare
                                            # protection as the
                                            # earlier rounds: link
                                            # a fresh guard name
                                            # before unlinking the
                                            # capture, so a
                                            # correction landing
                                            # between the
                                            # copy-current check
                                            # and this unlink stays
                                            # named by the spare
                                            # guard. The caller
                                            # then rewrites the
                                            # verified copy while
                                            # the edited inode is
                                            # named, or keeps the
                                            # spare guard when the
                                            # rewrite fails,
                                            # instead of depending
                                            # on a copy made after
                                            # the last name was
                                            # dropped. Only after
                                            # unchanged and
                                            # copy-current
                                            # rechecks with the
                                            # spare bound is the
                                            # spare itself dropped,
                                            # through the same
                                            # capture recheck,
                                            # while the verified
                                            # copy still exists.
                                            spare = (
                                                f".bak-{tag}-"
                                                f"{os.urandom(6).hex()}.tmp")
                                            if not _link_fd_into(
                                                    backup_fd,
                                                    spare,
                                                    dir_fd,
                                                    backup_id):
                                                return "restored" if restore_capture(
                                                    capture_name) else "lost"
                                            try:
                                                os.unlink(
                                                    capture_name,
                                                    dir_fd=dir_fd)
                                            except OSError:
                                                guard_name = spare
                                                return "restored"
                                            guard_name = spare
                                            if predecessor_changed():
                                                return "restored"
                                            try:
                                                os.lseek(
                                                    backup_fd, 0,
                                                    os.SEEK_SET)
                                                current_digest = \
                                                    _hash_fd(
                                                        backup_fd)
                                                os.lseek(
                                                    copy_fd, 0,
                                                    os.SEEK_SET)
                                                copy_current = \
                                                    _hash_fd(
                                                        copy_fd) == \
                                                    current_digest
                                            except OSError:
                                                copy_current = False
                                            if not copy_current:
                                                return "restored"
                                            capture_name, outcome = capture_guard()
                                            if capture_name is None:
                                                return outcome
                                            if predecessor_changed():
                                                return "restored" if restore_capture(
                                                    capture_name) else "lost"
                                            try:
                                                os.lseek(
                                                    backup_fd, 0,
                                                    os.SEEK_SET)
                                                current_digest = \
                                                    _hash_fd(
                                                        backup_fd)
                                                os.lseek(
                                                    copy_fd, 0,
                                                    os.SEEK_SET)
                                                copy_current = \
                                                    _hash_fd(
                                                        copy_fd) == \
                                                    current_digest
                                            except OSError:
                                                copy_current = False
                                            if not copy_current:
                                                return "restored" if restore_capture(
                                                    capture_name) else "lost"
                                            # The last name is
                                            # never dropped
                                            # while the
                                            # predecessor can
                                            # still change: an
                                            # editor holding it
                                            # open can correct
                                            # it after the
                                            # copy-current check
                                            # above, and a
                                            # correction found
                                            # only after the
                                            # last name is gone
                                            # survives only if a
                                            # later copy write
                                            # succeeds. Link a
                                            # spare guard before
                                            # unlinking the
                                            # capture, so this
                                            # unlink never
                                            # removes the
                                            # inode's last name,
                                            # and keep the spare
                                            # bound: the caller
                                            # rewrites the
                                            # verified copy
                                            # while the
                                            # predecessor stays
                                            # named, or retains
                                            # the spare guard as
                                            # the predecessor
                                            # backup when the
                                            # rewrite fails.
                                            spare = (
                                                f".bak-{tag}-"
                                                f"{os.urandom(6).hex()}.tmp")
                                            if not _link_fd_into(
                                                    backup_fd,
                                                    spare,
                                                    dir_fd,
                                                    backup_id):
                                                return "restored" if restore_capture(
                                                    capture_name) else "lost"
                                            try:
                                                os.unlink(
                                                    capture_name,
                                                    dir_fd=dir_fd)
                                            except OSError:
                                                guard_name = spare
                                                return "restored"
                                            guard_name = spare
                                            return "restored"

                                        settled = False
                                        for _guard_round in range(4):
                                            if predecessor_changed():
                                                try:
                                                    rewrite_copy()
                                                except OSError:
                                                    retained_name, retained_id = retain_guard()
                                                    settled = True
                                                    break
                                            next_guard = (
                                                f".bak-{tag}-"
                                                f"{os.urandom(6).hex()}.tmp")
                                            linked_next = link_guard(
                                                next_guard)
                                            if not linked_next:
                                                retained_name, retained_id = retain_guard()
                                                settled = True
                                                break
                                            guard_removed = _remove_if_id(
                                                dir_fd,
                                                guard_name,
                                                backup_id, tag,
                                                input_ids)
                                            guard_name = next_guard
                                            if not guard_removed:
                                                try:
                                                    named = os.stat(
                                                        guard_name,
                                                        dir_fd=dir_fd,
                                                        follow_symlinks=False)
                                                    if _stat_id(
                                                            named) == backup_id:
                                                        retained_name, retained_id = retain_guard()
                                                        settled = True
                                                        break
                                                except OSError:
                                                    pass
                                                os.close(copy_fd)
                                                copy_fd = None
                                                drop_copy()
                                                retained_name, retained_id = _retain_backup_name(
                                                    dir_fd,
                                                    backup_fd,
                                                    backup_id,
                                                    tag)
                                                if retained_name is None:
                                                    raise OSError(
                                                        "page published "
                                                        "but the previous "
                                                        "page could not be "
                                                        "retained under a "
                                                        "verified name")
                                                settled = True
                                                break
                                            if predecessor_changed():
                                                continue
                                            # Final retirement
                                            # never drops the
                                            # predecessor
                                            # inode's last
                                            # name: link a
                                            # fresh guard
                                            # first, remove
                                            # the current
                                            # guard while the
                                            # fresh guard
                                            # still names the
                                            # inode, and only
                                            # then drop the
                                            # fresh guard
                                            # through the
                                            # capture recheck.
                                            # A correction
                                            # landing during
                                            # the final
                                            # removal stays
                                            # named by the
                                            # fresh guard
                                            # while the copy
                                            # is rewritten,
                                            # and a rewrite
                                            # that fails
                                            # keeps that guard
                                            # as the retained
                                            # predecessor
                                            # instead of
                                            # losing the
                                            # edited bytes
                                            # with the last
                                            # name.
                                            final_guard = (
                                                f".bak-{tag}-"
                                                f"{os.urandom(6).hex()}.tmp")
                                            if not link_guard(
                                                    final_guard):
                                                retained_name, retained_id = retain_guard()
                                                settled = True
                                                break
                                            final_removed = _remove_if_id(
                                                dir_fd,
                                                guard_name,
                                                backup_id, tag,
                                                input_ids)
                                            guard_name = final_guard
                                            if not final_removed:
                                                try:
                                                    named = os.stat(
                                                        guard_name,
                                                        dir_fd=dir_fd,
                                                        follow_symlinks=False)
                                                    if _stat_id(
                                                            named) == backup_id:
                                                        retained_name, retained_id = retain_guard()
                                                        settled = True
                                                        break
                                                except OSError:
                                                    pass
                                                os.close(copy_fd)
                                                copy_fd = None
                                                drop_copy()
                                                retained_name, retained_id = _retain_backup_name(
                                                    dir_fd,
                                                    backup_fd,
                                                    backup_id,
                                                    tag)
                                                if retained_name is None:
                                                    raise OSError(
                                                        "page published "
                                                        "but the previous "
                                                        "page could not be "
                                                        "retained under a "
                                                        "verified name")
                                                settled = True
                                                break
                                            if predecessor_changed():
                                                # The correction
                                                # landed during
                                                # the final guard
                                                # removal: the
                                                # fresh guard
                                                # still names
                                                # the edited
                                                # inode, so
                                                # rewrite the
                                                # copy from the
                                                # descriptor
                                                # (truncating
                                                # first reuses
                                                # the copy's own
                                                # blocks) and
                                                # name it once
                                                # verified. A
                                                # rewrite that
                                                # fails keeps
                                                # the guard name
                                                # instead of
                                                # dropping the
                                                # edited inode's
                                                # last name.
                                                try:
                                                    rewrite_copy()
                                                except OSError:
                                                    retained_name, retained_id = retain_guard()
                                                    settled = True
                                                    break
                                                dropped = drop_last_guard()
                                                if dropped == "restored":
                                                    retained_name, retained_id = retain_guard()
                                                    settled = True
                                                    break
                                                if dropped in ("lost", "unverified"):
                                                    try:
                                                        rewrite_copy()
                                                    except OSError:
                                                        os.close(copy_fd)
                                                        copy_fd = None
                                                        if dropped == \
                                                                "unverified":
                                                            retained_name, retained_id = retain_unverified_capture()
                                                        if retained_name is None:
                                                            retained_name, retained_id = _retain_backup_name(
                                                                dir_fd,
                                                                backup_fd,
                                                                backup_id,
                                                                tag)
                                                        if retained_name is None:
                                                            raise OSError(
                                                                "page published "
                                                                "but the previous "
                                                                "page could not be "
                                                                "retained under a "
                                                                "verified name")
                                                        settled = True
                                                        break
                                                os.close(copy_fd)
                                                copy_fd = None
                                                retained_name = copy_name
                                                retained_id = copy_id
                                                settled = True
                                                break
                                            # Retirement is
                                            # ready to
                                            # complete, but
                                            # the guard and
                                            # the verified
                                            # copy stay named
                                            # through the
                                            # post-retirement
                                            # receipt checks
                                            # below: a check
                                            # that refuses
                                            # the receipt
                                            # must name the
                                            # predecessor
                                            # through a name
                                            # that still
                                            # holds it, never
                                            # through a copy
                                            # made from the
                                            # descriptor
                                            # after the last
                                            # name was
                                            # dropped. The
                                            # terminal drop
                                            # runs after
                                            # those checks,
                                            # with the copy
                                            # still verified.
                                            retained_name = guard_name
                                            retained_id = backup_id
                                            terminal_helpers = (
                                                drop_last_guard,
                                                rewrite_copy,
                                                retain_guard,
                                                drop_copy,
                                                retain_unverified_capture)
                                            settled = True
                                            break
                                        if not settled:
                                            # Corrections
                                            # kept landing
                                            # through every
                                            # round: keep
                                            # the guard name
                                            # on the edited
                                            # inode.
                                            retained_name, retained_id = retain_guard()
                            else:
                                # Retirement did not
                                # complete: the
                                # predecessor survives
                                # under the protective
                                # name (restored by
                                # the removal helper)
                                # or a recovery name.
                                # Name a verified one
                                # in the receipt
                                # instead of reporting
                                # a completed
                                # retirement.
                                protective_holds = False
                                try:
                                    named = os.stat(
                                        protective_name,
                                        dir_fd=dir_fd,
                                        follow_symlinks=False)
                                    protective_holds = \
                                        _stat_id(named) == \
                                        backup_id
                                except OSError:
                                    protective_holds = False
                                guard_holds = False
                                if guard_name is not None:
                                    try:
                                        named = os.stat(
                                            guard_name,
                                            dir_fd=dir_fd,
                                            follow_symlinks=False)
                                        guard_holds = \
                                            _stat_id(named) == \
                                            backup_id
                                    except OSError:
                                        guard_holds = False
                                if protective_holds:
                                    retained_name = \
                                        protective_name
                                    retained_id = backup_id
                                    if guard_name is not None:
                                        # The guard link
                                        # is redundant
                                        # while the
                                        # protective name
                                        # holds the same
                                        # inode: an edit
                                        # during its
                                        # removal stays
                                        # named by the
                                        # protective entry.
                                        _remove_if_id(
                                            dir_fd, guard_name,
                                            backup_id, tag,
                                            input_ids)
                                elif guard_holds:
                                    retained_name = guard_name
                                    retained_id = backup_id
                                else:
                                    retained_name, retained_id = \
                                        _previous_page_recovery(
                                            dir_fd, backup_name,
                                            backup_id, backup_fd,
                                            tag,
                                            captured_name=extra_capture,
                                            input_ids=input_ids)
                                    if retained_name is None:
                                        raise OSError(
                                            "page published "
                                            "but the previous "
                                            "page could not be "
                                            "retained under a "
                                            "verified name")
                            # The cleanup itself is a
                            # window: re-read the page
                            # after it, and revalidate
                            # the folder path, before
                            # the receipt is built. A
                            # failure here names the
                            # predecessor through
                            # verified_kept(), which
                            # recovers it from the
                            # backup descriptor when
                            # retirement completed. The
                            # retained name is rechecked
                            # after the reread too: when
                            # the protective removal
                            # failed, the receipt is
                            # about to name that entry,
                            # and a peer swapping it
                            # during the reread must not
                            # make the receipt name the
                            # replacement.
                            check_final_page()
                            if recheck_retained():
                                dir_path = resolve_folder()
                            fresh_path = resolve_folder()
                            if fresh_path != dir_path:
                                dir_path = fresh_path
                                check_final_page()
                                if resolve_folder() != dir_path:
                                    raise OSError(
                                        "output folder "
                                        "moved during the "
                                        "final checks; the "
                                        "page was published"
                                        f"{verified_kept()}")
                    def sync_output_dir():
                        # Land the namespace before
                        # the receipt checks accept
                        # it: a sync after the last
                        # check is a window where an
                        # editor can change the page
                        # (the lock binds only
                        # cooperating writers) while
                        # the receipt still vouches
                        # for the staged digest. A
                        # failed sync names the
                        # retained predecessor, like
                        # every other exit here, so
                        # the operator can locate
                        # the previous page this run
                        # kept.
                        try:
                            os.fsync(dir_fd)
                        except OSError as exc:
                            raise OSError(
                                f"{exc}; the page was "
                                f"published{verified_kept()}")

                    # Make the namespace durable
                    # before the final pairing
                    # accepts it: the page bytes
                    # were synced at staging, and
                    # this sync lands the page
                    # name, the record, and every
                    # retirement removal, so a host
                    # crash cannot leave a valid
                    # receipt naming a page (or a
                    # retired predecessor) the disk
                    # never kept.
                    sync_output_dir()
                    # Final pairing, common to every
                    # exit above: some paths end on a
                    # folder lookup, and the page can
                    # change in place during that
                    # lookup, after the last reread.
                    # Re-read the page after a fresh
                    # lookup, confirm the lookup
                    # still pairs with the receipt
                    # path, and revalidate the
                    # retained name against those
                    # observations; observations that
                    # no longer pair withhold the
                    # receipt instead of vouching for
                    # bytes the named path may not
                    # hold.
                    check_final_page()
                    if resolve_folder() != dir_path:
                        raise OSError(
                            "output folder moved during "
                            "the final checks; the page "
                            f"was published{verified_kept()}")
                    check_final_page()
                    if recheck_retained():
                        if resolve_folder() != dir_path:
                            raise OSError(
                                "output folder moved "
                                "during the final checks; "
                                "the page was published"
                                f"{verified_kept()}")
                        check_final_page()
                    if not retained_holds():
                        raise OSError(
                            "page published but the "
                            "previous page could not be "
                            "retained under a verified "
                            f"name{verified_kept()}")
                    # Pairing recovery may have
                    # changed directory entries
                    # after the first sync, so
                    # sync again and pair once
                    # more: the receipt is built
                    # only from observations taken
                    # after the last sync, never
                    # from checks a later sync
                    # could have raced.
                    sync_output_dir()
                    check_final_page()
                    if resolve_folder() != dir_path:
                        raise OSError(
                            "output folder moved during "
                            "the final checks; the page "
                            f"was published{verified_kept()}")
                    if not retained_holds():
                        raise OSError(
                            "page published but the "
                            "previous page could not be "
                            "retained under a verified "
                            f"name{verified_kept()}")
                    if terminal_helpers is not None:
                        # Terminal retirement, deferred
                        # until every receipt check above
                        # passed with the guard name
                        # bound: drop the guard while the
                        # verified copy still exists, then
                        # re-run the page, pairing, and
                        # sync checks the drop itself
                        # could have raced. A check that
                        # now refuses the receipt names
                        # the verified copy, which stayed
                        # named through the drop, instead
                        # of copying from the descriptor
                        # after the last name was gone.
                        (drop_last_guard, rewrite_copy,
                         retain_guard, drop_copy,
                         retain_unverified_capture) = \
                            terminal_helpers
                        copy_spare_name = None
                        dropped = drop_last_guard()
                        if dropped == "restored":
                            # A correction landed during
                            # the drop: the guard names
                            # the edited inode, so
                            # rewrite the copy while it
                            # is named; a rewrite that
                            # fails keeps the guard as
                            # the retained predecessor.
                            try:
                                rewrite_copy()
                            except OSError:
                                retained_name, retained_id = \
                                    retain_guard()
                            else:
                                dropped = drop_last_guard()
                                if dropped == "restored":
                                    retained_name, retained_id = \
                                        retain_guard()
                                elif dropped in ("lost",
                                                 "unverified"):
                                    try:
                                        rewrite_copy()
                                    except OSError:
                                        if dropped == \
                                                "unverified":
                                            retained_name, retained_id = \
                                                retain_unverified_capture()
                                        if retained_name is None or not retained_holds():
                                            retained_name, retained_id = \
                                                _retain_backup_name(
                                                    dir_fd,
                                                    backup_fd,
                                                    backup_id,
                                                    tag)
                                        if retained_name is None:
                                            raise OSError(
                                                "page published "
                                                "but the previous "
                                                "page could not be "
                                                "retained under a "
                                                "verified name")
                                    else:
                                        retained_name = copy_name
                                        retained_id = copy_id
                                else:
                                    retained_name = copy_name
                                    retained_id = copy_id
                        elif dropped in ("lost", "unverified"):
                            if dropped == "unverified" or \
                                    predecessor_changed():
                                # Removal is not
                                # confirmed, or a
                                # correction landed at
                                # the terminal unlink:
                                # the verified copy
                                # still exists, so
                                # rewrite it in place
                                # and name it; a
                                # rewrite that fails
                                # establishes a
                                # recovery name or
                                # refuses the receipt.
                                try:
                                    rewrite_copy()
                                except OSError:
                                    if dropped == "unverified":
                                        retained_name, retained_id = \
                                            retain_unverified_capture()
                                    if retained_name is None or not retained_holds():
                                        retained_name, retained_id = \
                                            _retain_backup_name(
                                                dir_fd, backup_fd,
                                                backup_id, tag)
                                    if retained_name is None:
                                        raise OSError(
                                            "page published but "
                                            "the previous page "
                                            "could not be "
                                            "retained under a "
                                            "verified name")
                                else:
                                    retained_name = copy_name
                                    retained_id = copy_id
                            else:
                                retained_name = copy_name
                                retained_id = copy_id
                        else:
                            retained_name = copy_name
                            retained_id = copy_id
                        sync_output_dir()
                        check_final_page()
                        if resolve_folder() != dir_path:
                            raise OSError(
                                "output folder moved during "
                                "the final checks; the page "
                                f"was published{verified_kept()}")
                        if not retained_holds():
                            raise OSError(
                                "page published but the "
                                "previous page could not be "
                                "retained under a verified "
                                f"name{verified_kept()}")
                        if retained_name == copy_name:
                            if predecessor_changed():
                                try:
                                    rewrite_copy()
                                except OSError:
                                    retained_name, retained_id = \
                                        _retain_backup_name(
                                            dir_fd, backup_fd,
                                            backup_id, tag)
                                    if retained_name is None:
                                        raise OSError(
                                            "page published but "
                                            "the previous page "
                                            "could not be "
                                            "retained under a "
                                            "verified name")
                            if retained_name == copy_name:
                                # The verified copy stays
                                # named through the final
                                # checks below: capture
                                # it under a registered
                                # name first, run the
                                # sync, page, pairing,
                                # and retention checks
                                # with that name bound,
                                # and unlink the capture
                                # only after every check
                                # has passed. A check
                                # that refuses the
                                # receipt then names the
                                # capture, which still
                                # holds the predecessor,
                                # instead of leaving
                                # only the recovery
                                # descriptor.
                                copy_status, copy_capture = \
                                    _capture_owned(
                                        dir_fd, copy_name,
                                        copy_id, tag,
                                        input_ids)
                                if copy_status == "captured" \
                                        and copy_capture \
                                        is not None:
                                    retained_name = \
                                        copy_capture
                                    retained_id = copy_id
                                    sync_output_dir()
                                    check_final_page()
                                    if resolve_folder() != \
                                            dir_path:
                                        raise OSError(
                                            "output folder "
                                            "moved during "
                                            "the final checks; "
                                            "the page was "
                                            "published"
                                            f"{verified_kept()}")
                                    if not retained_holds():
                                        raise OSError(
                                            "page published "
                                            "but the previous "
                                            "page could not be "
                                            "retained under a "
                                            "verified name"
                                            f"{verified_kept()}")
                                    try:
                                        named = os.stat(
                                            copy_capture,
                                            dir_fd=dir_fd,
                                            follow_symlinks=False)
                                        capture_holds = \
                                            _stat_id(named) \
                                            == copy_id
                                    except OSError:
                                        capture_holds = False
                                    if capture_holds:
                                        # Link a spare
                                        # copy name
                                        # before
                                        # unlinking
                                        # the capture:
                                        # the spare
                                        # stays bound
                                        # through the
                                        # sync, page,
                                        # pairing, and
                                        # retention
                                        # checks after
                                        # this block,
                                        # so a check
                                        # that refuses
                                        # the receipt
                                        # names the
                                        # spare, which
                                        # still holds
                                        # the
                                        # predecessor,
                                        # instead of
                                        # copying from
                                        # the recovery
                                        # descriptor
                                        # after the
                                        # last copy
                                        # name was
                                        # dropped. The
                                        # spare itself
                                        # is dropped
                                        # only after
                                        # those checks
                                        # pass.
                                        copy_spare = (
                                            f".bak-{tag}-"
                                            f"{os.urandom(6).hex()}.tmp")
                                        spare_linked = (
                                            copy_fd is not None
                                            and _link_fd_into(
                                                copy_fd,
                                                copy_spare,
                                                dir_fd,
                                                copy_id))
                                        if spare_linked:
                                            try:
                                                os.unlink(
                                                    copy_capture,
                                                    dir_fd=dir_fd)
                                            except OSError:
                                                capture_holds = \
                                                    False
                                        else:
                                            # No spare name:
                                            # the capture is
                                            # the copy's last
                                            # verified name,
                                            # so it stays
                                            # named as the
                                            # retained
                                            # predecessor
                                            # instead of
                                            # being unlinked
                                            # into a receipt
                                            # with no backup.
                                            capture_holds = False
                                        if capture_holds \
                                                and spare_linked:
                                            retained_name = \
                                                copy_spare
                                            retained_id = \
                                                copy_id
                                            copy_spare_name = \
                                                copy_spare
                                            if predecessor_changed():
                                                try:
                                                    rewrite_copy()
                                                except OSError:
                                                    retained_name, retained_id = \
                                                        _retain_backup_name(
                                                            dir_fd,
                                                            backup_fd,
                                                            backup_id,
                                                            tag)
                                                    if retained_name \
                                                            is None:
                                                        retained_name = \
                                                            copy_spare
                                                        retained_id = \
                                                            copy_id
                                                        raise OSError(
                                                            "page "
                                                            "published "
                                                            "but the "
                                                            "previous "
                                                            "page could "
                                                            "not be "
                                                            "retained "
                                                            "under a "
                                                            "verified "
                                                            "name"
                                                            f"{verified_kept()}")
                                                    _remove_if_id(
                                                        dir_fd,
                                                        copy_spare,
                                                        copy_id, tag,
                                                        input_ids)
                                                    copy_spare_name = \
                                                        None
                                                else:
                                                    copy_spare_name = \
                                                        None
                                        elif capture_holds:
                                            retained_name = None
                                            retained_id = None
                                            if copy_fd is not None:
                                                os.close(copy_fd)
                                                copy_fd = None
                                            if predecessor_changed():
                                                retained_name, retained_id = \
                                                    _retain_backup_name(
                                                        dir_fd,
                                                        backup_fd,
                                                        backup_id,
                                                        tag)
                                                if retained_name \
                                                        is None:
                                                    raise OSError(
                                                        "page "
                                                        "published "
                                                        "but the "
                                                        "previous "
                                                        "page could "
                                                        "not be "
                                                        "retained "
                                                        "under a "
                                                        "verified "
                                                        "name")
                        sync_output_dir()
                        check_final_page()
                        if resolve_folder() != dir_path:
                            raise OSError(
                                "output folder moved during "
                                "the final checks; the page "
                                f"was published{verified_kept()}")
                        if not retained_holds():
                            raise OSError(
                                "page published but the "
                                "previous page could not be "
                                "retained under a verified "
                                f"name{verified_kept()}")
                        if copy_spare_name is not None:
                            # The spare copy name stays
                            # bound through the post-drop
                            # checks below and becomes the
                            # receipt's previous_page_backup:
                            # unlinking it here would remove
                            # the verified copy's last name
                            # before those checks run, and a
                            # check that then refuses the
                            # receipt could name the
                            # predecessor only through a
                            # recovery copy written after
                            # the drop. A correction found
                            # now rewrites the copy while
                            # the spare names it; a rewrite
                            # that fails retains a backup
                            # name or refuses the receipt
                            # with the spare still named.
                            retained_name = copy_spare_name
                            retained_id = copy_id
                            if predecessor_changed():
                                try:
                                    rewrite_copy()
                                except OSError:
                                    retained_name, retained_id = \
                                        _retain_backup_name(
                                            dir_fd,
                                            backup_fd,
                                            backup_id,
                                            tag)
                                    if retained_name \
                                            is None:
                                        retained_name = \
                                            copy_spare_name
                                        retained_id = \
                                            copy_id
                                        raise OSError(
                                            "page "
                                            "published "
                                            "but the "
                                            "previous "
                                            "page could "
                                            "not be "
                                            "retained "
                                            "under a "
                                            "verified "
                                            "name"
                                            f"{verified_kept()}")
                                    _remove_if_id(
                                        dir_fd,
                                        copy_spare_name,
                                        copy_id, tag,
                                        input_ids)
                            copy_spare_name = None
                        # The spare block's rename and
                        # final unlink run after the
                        # sync and checks above: land
                        # the namespace again before
                        # the receipt names any path
                        # the block created or moved,
                        # so the named previous page
                        # backup survives a crash, and
                        # revalidate the page, the
                        # folder pairing, and the
                        # retained backup after the
                        # final cleanup, so a peer
                        # edit landing during that
                        # unlink cannot ride a success
                        # receipt. A check that now
                        # refuses the receipt names
                        # the predecessor through the
                        # retained name or the
                        # recovery descriptor, which
                        # stays open until the receipt
                        # is built.
                        if retained_name is not None:
                            sync_output_dir()
                        check_final_page()
                        if resolve_folder() != dir_path:
                            raise OSError(
                                "output folder moved during "
                                "the final checks; the page "
                                f"was published{verified_kept()}")
                        check_final_page()
                        if resolve_folder() != dir_path:
                            raise OSError(
                                "output folder moved during "
                                "the final checks; the page "
                                f"was published{verified_kept()}")
                        if not retained_holds():
                            raise OSError(
                                "page published but the "
                                "previous page could not be "
                                "retained under a verified "
                                f"name{verified_kept()}")
                        # A correction landing during
                        # the post-drop checks above
                        # is recovered while the
                        # predecessor stays named:
                        # rewrite the retained copy
                        # from the recovery
                        # descriptor, or retain a
                        # backup name when no copy
                        # descriptor is open or the
                        # rewrite fails. The
                        # recovery itself can race a
                        # peer edit of the page or a
                        # folder move, and a late
                        # retention creates its entry
                        # after the sync above, so
                        # each recovery is followed
                        # by a directory sync and a
                        # fresh pairing of the page,
                        # the folder, and the
                        # retained backup; the
                        # receipt is withheld when
                        # they disagree, and the
                        # pairing repeats while the
                        # predecessor keeps changing.
                        final_digest = None

                        def final_changed() -> bool:
                            if backup_fd is None or \
                                    previous_digest is None:
                                return False
                            try:
                                os.lseek(backup_fd, 0,
                                         os.SEEK_SET)
                                return _hash_fd(
                                    backup_fd) != (
                                        final_digest
                                        if final_digest
                                        is not None
                                        else previous_digest)
                            except OSError:
                                return True

                        for _final in range(3):
                            if final_changed():
                                old_name = retained_name
                                old_id = retained_id
                                recovered = False
                                snapshot_digest = None
                                if copy_fd is not None:
                                    try:
                                        snapshot_digest = \
                                            rewrite_copy()
                                        recovered = True
                                    except OSError:
                                        recovered = False
                                if not recovered:
                                    retained_name, retained_id = \
                                        _retain_backup_name(
                                            dir_fd, backup_fd,
                                            backup_id, tag)
                                    if retained_name is None \
                                            and old_name \
                                            is not None:
                                        # Retention
                                        # failed, but the
                                        # predecessor may
                                        # still be named
                                        # by the retained
                                        # name itself
                                        # while it holds
                                        # the backup
                                        # inode: its
                                        # bytes are the
                                        # corrected ones,
                                        # so the receipt
                                        # can name it.
                                        try:
                                            named = os.stat(
                                                old_name,
                                                dir_fd=dir_fd,
                                                follow_symlinks=False)
                                            if _stat_id(
                                                    named) == \
                                                    backup_id:
                                                retained_name = \
                                                    old_name
                                                retained_id = \
                                                    backup_id
                                        except OSError:
                                            pass
                                    if retained_name is None:
                                        raise OSError(
                                            "page published "
                                            "but the previous "
                                            "page could not "
                                            "be retained "
                                            "under a verified "
                                            "name"
                                            f"{verified_kept()}")
                                    if old_name is not None \
                                            and old_name != \
                                            retained_name:
                                        _remove_if_id(
                                            dir_fd, old_name,
                                            old_id, tag,
                                            input_ids)
                                # The baseline describes
                                # the snapshot the
                                # receipt names, never a
                                # fresh read of the
                                # predecessor: an edit
                                # landing between the
                                # copy read and a
                                # re-hash would become
                                # the baseline while
                                # the copy keeps the
                                # older bytes, and the
                                # next check would pass
                                # over a stale backup.
                                # A linked retention
                                # names the predecessor
                                # inode itself, so its
                                # snapshot is the
                                # inode's current hash;
                                # a copied retention is
                                # hashed through its
                                # own verified entry.
                                if recovered:
                                    final_digest = \
                                        snapshot_digest
                                else:
                                    try:
                                        if retained_id == \
                                                backup_id:
                                            os.lseek(
                                                backup_fd, 0,
                                                os.SEEK_SET)
                                            final_digest = \
                                                _hash_fd(
                                                    backup_fd)
                                        else:
                                            # O_NONBLOCK: a
                                            # writerless FIFO
                                            # substituted at
                                            # the retained
                                            # copy's name must
                                            # fail the checks
                                            # below, not block
                                            # this open waiting
                                            # for a writer
                                            # after publication.
                                            retained_fd = \
                                                os.open(
                                                    retained_name,
                                                    os.O_RDONLY
                                                    | os.O_NOFOLLOW
                                                    | os.O_NONBLOCK,
                                                    dir_fd=dir_fd)
                                            try:
                                                bound = os.fstat(
                                                    retained_fd)
                                                if stat.S_ISREG(
                                                        bound.st_mode) \
                                                        and _stat_id(
                                                            bound) \
                                                        == retained_id:
                                                    final_digest = \
                                                        _hash_fd(
                                                            retained_fd)
                                                else:
                                                    final_digest = \
                                                        None
                                            finally:
                                                os.close(
                                                    retained_fd)
                                    except OSError:
                                        final_digest = None
                            if retained_name is not None:
                                sync_output_dir()
                            # Acceptance revalidates
                            # the predecessor, the
                            # page, the folder, and
                            # the retained backup
                            # after the recovery, in
                            # paired passes: a page
                            # edit landing during
                            # the folder resolution,
                            # or a folder move
                            # landing during the
                            # predecessor hash, is
                            # caught by the next
                            # check of its kind
                            # instead of riding the
                            # success receipt. A
                            # predecessor that moved
                            # during acceptance
                            # returns to the
                            # recovery above; a page
                            # or folder that moved
                            # withholds the receipt
                            # with the predecessor
                            # still named.
                            accepted = False
                            if not final_changed():
                                check_final_page()
                                if resolve_folder() != dir_path:
                                    raise OSError(
                                        "output folder moved "
                                        "during the final "
                                        "checks; the page was "
                                        f"published{verified_kept()}")
                                if not retained_holds():
                                    raise OSError(
                                        "page published but "
                                        "the previous page "
                                        "could not be retained "
                                        "under a verified name"
                                        f"{verified_kept()}")
                                check_final_page()
                                if resolve_folder() != dir_path:
                                    raise OSError(
                                        "output folder moved "
                                        "during the final "
                                        "checks; the page was "
                                        f"published{verified_kept()}")
                                if not final_changed():
                                    if resolve_folder() != dir_path:
                                        raise OSError(
                                            "output folder moved "
                                            "during the final "
                                            "checks; the page was "
                                            f"published{verified_kept()}")
                                    check_final_page()
                                    if resolve_folder() != dir_path:
                                        raise OSError(
                                            "output folder moved "
                                            "during the final "
                                            "checks; the page was "
                                            f"published{verified_kept()}")
                                    if not retained_holds():
                                        raise OSError(
                                            "page published but "
                                            "the previous page "
                                            "could not be retained "
                                            "under a verified name"
                                            f"{verified_kept()}")
                                    if not final_changed():
                                        check_final_page()
                                        if resolve_folder() != dir_path:
                                            raise OSError(
                                                "output folder moved "
                                                "during the final "
                                                "checks; the page was "
                                                f"published{verified_kept()}")
                                        accepted = True
                            if accepted:
                                break
                        else:
                            raise OSError(
                                "previous page kept "
                                "changing during the "
                                "final checks; the page "
                                "was published"
                                f"{verified_kept()}")
                    # Resolve the folder once more,
                    # immediately before the receipt
                    # paths are built, and build all
                    # three from that one value: the
                    # dir_fd-relative checks above pass
                    # on a moved folder, so only a
                    # fresh resolution keeps the
                    # receipt from naming the folder
                    # by a stale path.
                    receipt_dir = resolve_folder()
                    if receipt_dir != dir_path:
                        raise OSError(
                            "output folder moved "
                            "during the final "
                            "checks; the page was "
                            f"published{verified_kept()}")
                    page_receipt = str(
                        receipt_dir / page_name)
                    if retained_name is not None:
                        retained_previous = str(
                            receipt_dir / retained_name)
                    # Name the sole-name captures the
                    # vacant-slot sweep could not
                    # carry as the previous page,
                    # re-verified at their recorded
                    # identity: the receipt is the
                    # publisher's handoff, and a
                    # capture this run neither
                    # restored nor retired must reach
                    # it instead of being stranded
                    # unnamed in the output folder.
                    named_unresolved = []
                    for capture_entry, capture_id in \
                            unresolved_capture_ids.items():
                        try:
                            named = os.stat(
                                capture_entry,
                                dir_fd=dir_fd,
                                follow_symlinks=False)
                        except OSError:
                            continue
                        if _stat_id(named) == capture_id:
                            named_unresolved.append(str(
                                receipt_dir / capture_entry))
                    if named_unresolved:
                        unresolved_captures = \
                            sorted(named_unresolved)
                except OSError:
                    # Name the pickup path from the
                    # bound directory while its
                    # descriptor is still open: the
                    # folder may have moved after
                    # the initial pathname was
                    # recorded, and a stale path
                    # would send the publisher to
                    # a page this run did not
                    # write. When the bound folder
                    # cannot be named, the payload
                    # reports that limitation
                    # instead of a stale path.
                    page_path_named = False
                    candidates = []
                    if resolved_dir_path is not None:
                        candidates.append(resolved_dir_path)
                    try:
                        candidates.append(Path(os.readlink(
                            f"/proc/self/fd/{dir_fd}")))
                    except OSError:
                        pass
                    try:
                        bound = os.fstat(dir_fd)
                    except OSError:
                        bound = None
                    if bound is not None:
                        for candidate in candidates:
                            try:
                                named = os.stat(candidate)
                            except OSError:
                                continue
                            if (named.st_dev,
                                    named.st_ino) == (
                                    bound.st_dev,
                                    bound.st_ino):
                                page_receipt = str(
                                    candidate / page_name)
                                page_path_named = True
                                break
                    # Every scratch name this run minted
                    # is retired here, not only the first
                    # staging name: a restage superseded
                    # by a later attempt is still this
                    # run's scratch to clean before
                    # return.
                    for scratch_name in scratch_names:
                        try:
                            entry = os.stat(
                                scratch_name, dir_fd=dir_fd,
                                follow_symlinks=False)
                            if _stat_id(entry) in scratch_ids:
                                # Failure cleanup gets
                                # the same namespace
                                # isolation as retry
                                # cleanup: the verified
                                # helper captures the
                                # entry under a scratch
                                # name and re-verifies
                                # it, so a peer
                                # replacement swapped
                                # in after the check
                                # above is restored or
                                # retained, never
                                # deleted by name.
                                _remove_if_id(
                                    dir_fd, scratch_name,
                                    _stat_id(entry), tag,
                                    input_ids)
                        except OSError:
                            pass
                    if tmp_name is not None \
                            and tmp_id is not None:
                        _remove_if_id(dir_fd, tmp_name,
                                      tmp_id, tag,
                                      input_ids)
                    if not committed and backup_name is not None:
                        # The backup link is redundant
                        # only while the previous page
                        # still sits at the destination;
                        # otherwise it is the previous
                        # page's last name and stays.
                        # Redundancy and ownership of
                        # the name being removed are
                        # separate preconditions: the
                        # backup name is unlinked only
                        # while it still holds the
                        # backup inode, never a
                        # substitute another writer
                        # placed there — including the
                        # substitution that made the
                        # backup validation fail and
                        # sent execution here.
                        _unlink_backup_if_redundant(
                            dir_fd, page_name, backup_name,
                            backup_id, tag,
                            input_ids=input_ids)
                    _registry_prune(dir_fd, tag, input_ids)
                    # Revalidate the collected
                    # unresolved captures while the
                    # descriptor is still open, as
                    # the success path does: another
                    # writer may have removed or
                    # replaced a capture since
                    # collection, and the error
                    # payload must name only paths
                    # that still hold the collected
                    # identity.
                    if page_path_named \
                            and unresolved_capture_ids:
                        verified_unresolved = []
                        for capture_entry, capture_id in \
                                unresolved_capture_ids.items():
                            try:
                                named = os.stat(
                                    capture_entry,
                                    dir_fd=dir_fd,
                                    follow_symlinks=False)
                            except OSError:
                                continue
                            if _stat_id(named) == capture_id:
                                verified_unresolved.append(
                                    str(Path(page_receipt)
                                        .parent
                                        / capture_entry))
                        if verified_unresolved:
                            unresolved_captures = sorted(
                                verified_unresolved)
                    raise
                finally:
                    if staged_fd is not None:
                        os.close(staged_fd)
                    if copy_fd is not None:
                        os.close(copy_fd)
                    if backup_fd is not None:
                        os.close(backup_fd)
            finally:
                os.close(dir_fd)
        except OSError as exc:
            # Exit 4 covers both a refused write and a
            # draft installed at the canonical path
            # that failed final verification: the
            # disposition distinguishes them, and the
            # staged digest lets the publisher
            # reconcile the canonical path against the
            # draft this run installed instead of
            # treating it as approved. Only a success
            # receipt vouches for the page.
            payload = {"error": f"cannot write page: {exc}",
                       "commit_disposition":
                           "installed_unverified"
                           if committed
                           or installed_unverified
                           else "not_installed"}
            if committed or installed_unverified:
                if page_path_named:
                    payload["page"] = page_receipt
                else:
                    payload["page_path_unavailable"] = True
                payload["page_sha256"] = hashlib.sha256(
                    page_bytes).hexdigest()
            if unresolved_captures is not None:
                # Named only from identities
                # revalidated against the bound
                # directory (success path above, or
                # the failure handler while its
                # descriptor was still open): the
                # cached collection names alone
                # could point at a removed or
                # replaced capture.
                payload["unresolved_captures"] = \
                    unresolved_captures
            return fail(4, payload)
        share = summary["withdrawn_or_vanished"] / summary["planned_total"] * 100
        receipt = {"folder": folder, "page": page_receipt,
                   "page_sha256":
                       hashlib.sha256(page_bytes).hexdigest(),
                   "files_checked": len(summary["files"]),
                   "share_pct": f"{share:.2f}"}
        if retained_previous is not None:
            receipt["previous_page_backup"] = retained_previous
        if unresolved_captures is not None:
            receipt["unresolved_captures"] = \
                unresolved_captures
        print(json.dumps(receipt))
        return 0
    finally:
        os.close(folder_fd)
        os.close(root_fd)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
