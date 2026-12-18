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


def _open_dir_component(cur: int, part: str, flags: int) -> int:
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
                    pending = segs[idx:] + pending
                    os.close(cur)
                    cur = _walk_to(root_fd, stack)
                else:
                    pending = target.split("/") + pending
                continue
            if not stat.S_ISDIR(checked.st_mode):
                raise OSError("alias does not name a folder")
            stack.append(part)
            os.close(cur)
            cur = _walk_to(root_fd, stack)
        return tuple(stack)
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
        parts = _resolve_dir_alias(root, root_fd, folder)
        folder_dir = root.joinpath(*parts) if parts else root
    elif folder == ".":
        parts = ()
        folder_dir = root
    else:
        parts = (folder,)
        folder_dir = root / folder
    cur = os.dup(root_fd)
    try:
        for part in parts:
            nxt = _open_dir_component(
                cur, part, getattr(os, "O_PATH", os.O_RDONLY))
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
            parts = _resolve_dir_alias(root, root_fd, "audit-page")
        except OSError:
            raise OSError("output folder does not resolve")
        if not parts:
            return os.dup(root_fd)
    else:
        parts = ("audit-page",)
    cur = os.dup(root_fd)
    try:
        for part in parts:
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


def _rollback_publication(dir_fd, page_name, committed_id,
                          backup_name, backup_id) -> str:
    """Undo a committed replace, acting only on owned state.

    committed_id is the identity the destination held at
    the first check after this run's replace. The current
    destination entry is captured atomically under a
    scratch name and acted on only when it is still that
    exact entry: an entry another writer installed after
    the replace is put back untouched, and the backup is
    kept under its scratch name for the operator. The
    previous page is restored from a descriptor bound to
    the backup's verified identity — linked from the
    descriptor, never moved by its pathname — so a
    substitute planted under the backup name between the
    identity check and the restore is never published.
    Returns a note naming what the rollback did.
    """
    backup_fd = None
    if backup_name is not None:
        try:
            candidate = os.open(
                backup_name,
                os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                dir_fd=dir_fd)
            bound = os.fstat(candidate)
            if stat.S_ISREG(bound.st_mode) and \
                    (bound.st_dev, bound.st_ino) == backup_id:
                backup_fd = candidate
            else:
                os.close(candidate)
        except OSError:
            backup_fd = None
    trash_name = f".trash-{os.urandom(6).hex()}.tmp"
    try:
        os.replace(page_name, trash_name,
                   src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
    except FileNotFoundError:
        if backup_fd is not None:
            os.close(backup_fd)
        return ("the destination is already gone; "
                f"the previous page is kept as {backup_name}")
    except OSError:
        if backup_fd is not None:
            os.close(backup_fd)
        return ("the destination could not be captured; "
                f"the previous page is kept as {backup_name}")
    captured = os.stat(trash_name, dir_fd=dir_fd, follow_symlinks=False)
    if committed_id is None or \
            (captured.st_dev, captured.st_ino) != committed_id:
        # Another writer owns the destination now: put
        # its entry back without overwriting anything
        # newer, and keep the backup for the operator.
        try:
            os.link(trash_name, page_name,
                    src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
            os.unlink(trash_name, dir_fd=dir_fd)
        except OSError:
            pass
        if backup_fd is not None:
            os.close(backup_fd)
        return ("the destination was changed by another writer "
                "and left untouched; "
                f"the previous page is kept as {backup_name}")
    if backup_fd is None:
        # No trustworthy previous page: the captured
        # entry is this run's own failed commit, and no
        # page at all is the honest state for it.
        try:
            os.unlink(trash_name, dir_fd=dir_fd)
        except OSError:
            pass
        return "the failed page was removed"
    restored = False
    try:
        os.link(f"/proc/self/fd/{backup_fd}", page_name,
                dst_dir_fd=dir_fd)
        named = os.stat(page_name, dir_fd=dir_fd, follow_symlinks=False)
        restored = (named.st_dev, named.st_ino) == backup_id
    except OSError:
        restored = False
    if not restored:
        # No proc link for the descriptor: copy the
        # verified bytes through a fresh temp file and
        # link that into place instead.
        try:
            os.lseek(backup_fd, 0, os.SEEK_SET)
            data = _read_fd(backup_fd)
            copy_name = f".tmp-{os.urandom(6).hex()}.tmp"
            copy_fd = os.open(
                copy_name,
                os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW,
                0o600, dir_fd=dir_fd)
            try:
                view = memoryview(data)
                while view:
                    view = view[os.write(copy_fd, view):]
            finally:
                os.close(copy_fd)
            os.link(copy_name, page_name,
                    src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
            os.unlink(copy_name, dir_fd=dir_fd)
            restored = True
        except OSError:
            restored = False
    os.close(backup_fd)
    try:
        os.unlink(trash_name, dir_fd=dir_fd)
    except OSError:
        pass
    if not restored:
        return ("the previous page could not be restored; "
                f"it is kept as {backup_name}")
    try:
        named_backup = os.stat(backup_name, dir_fd=dir_fd,
                               follow_symlinks=False)
        if (named_backup.st_dev, named_backup.st_ino) == backup_id:
            os.unlink(backup_name, dir_fd=dir_fd)
    except OSError:
        pass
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
            dir_fd = _open_output_dir(root, root_fd)
            try:
                # Reconcile an interrupted earlier run:
                # scratch entries (.tmp-/.bak-/.trash-)
                # only ever belong to a publication that
                # did not finish, and the box lock keeps
                # two runs of this tool from overlapping,
                # so leftovers are removed here and this
                # run republishes a verified page over
                # whatever state the interruption left.
                try:
                    for entry in os.listdir(dir_fd):
                        if entry.startswith((".tmp-", ".bak-",
                                              ".trash-")) and \
                                entry.endswith(".tmp"):
                            try:
                                os.unlink(entry, dir_fd=dir_fd)
                            except OSError:
                                pass
                except OSError:
                    pass
                tmp_name = None
                for _ in range(100):
                    # The temp name carries nothing of
                    # the folder name: a folder near
                    # the 255-byte component limit must
                    # still render, and a temp name
                    # built from it would not fit.
                    candidate = f".tmp-{os.urandom(6).hex()}.tmp"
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
                        staged = os.fstat(fh.fileno())
                    # Refuse to publish over a verified
                    # input: when the input folder is the
                    # output folder and lists the page
                    # name itself, the replace would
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
                                and (existing.st_dev, existing.st_ino)
                                in input_ids)):
                        # A symlink at the page name is a
                        # verified input's entry whenever
                        # the summary lists that name: its
                        # target's identity is in
                        # input_ids, never the link's, so
                        # the regular-file check alone
                        # would let the replace remove the
                        # link the gate just vouched for.
                        raise OSError(
                            "page would overwrite a verified input")
                    # Verify the staged entry before
                    # committing it: the entry under the
                    # temp name must still be the file
                    # this run wrote, byte for byte. A
                    # substituted staging entry fails
                    # here, while the destination still
                    # holds the previous page untouched.
                    staged_entry = os.stat(
                        tmp_name, dir_fd=dir_fd,
                        follow_symlinks=False)
                    if not stat.S_ISREG(staged_entry.st_mode) or \
                            (staged_entry.st_dev,
                             staged_entry.st_ino) != \
                            (staged.st_dev, staged.st_ino):
                        raise OSError(
                            "staged page was substituted")
                    staged_fd = os.open(
                        tmp_name,
                        os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                        dir_fd=dir_fd)
                    try:
                        staged_open = os.fstat(staged_fd)
                        if (staged_open.st_dev,
                                staged_open.st_ino) != \
                                (staged.st_dev, staged.st_ino) or \
                                _hash_fd(staged_fd) != \
                                hashlib.sha256(
                                    page_bytes).hexdigest():
                            raise OSError(
                                "staged page was substituted")
                    finally:
                        os.close(staged_fd)
                    # Keep the previous page reachable
                    # until the new one verifies: a hard
                    # link under a scratch name lets a
                    # failed publication restore the
                    # destination instead of leaving
                    # substituted bytes at it.
                    backup_name = None
                    backup_id = None
                    if existing is not None:
                        backup_name = \
                            f".bak-{os.urandom(6).hex()}.tmp"
                        os.link(page_name, backup_name,
                                src_dir_fd=dir_fd,
                                dst_dir_fd=dir_fd)
                        # The link names the same file the
                        # destination held, so record that
                        # identity: the rollback may only
                        # restore an entry that is still
                        # that file, never a substitute
                        # planted under the backup name.
                        backup_id = (existing.st_dev,
                                     existing.st_ino)
                    # Re-check the staged entry right
                    # before committing it: the backup
                    # step above widened the window since
                    # the byte verification, and the entry
                    # under the temp name must still be
                    # the file this run wrote.
                    staged_entry = os.stat(
                        tmp_name, dir_fd=dir_fd,
                        follow_symlinks=False)
                    if not stat.S_ISREG(staged_entry.st_mode) or \
                            (staged_entry.st_dev,
                             staged_entry.st_ino) != \
                            (staged.st_dev, staged.st_ino):
                        raise OSError(
                            "staged page was substituted")
                    try:
                        os.replace(tmp_name, page_name,
                                   src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
                    except OSError:
                        if backup_name is not None:
                            try:
                                os.unlink(backup_name,
                                          dir_fd=dir_fd)
                            except OSError:
                                pass
                        raise
                    # The replace committed. Record the
                    # identity the destination holds at
                    # this first check: that entry is the
                    # state this run owns, and a later
                    # rollback may act only while the
                    # destination still holds it.
                    try:
                        committed = os.stat(
                            page_name, dir_fd=dir_fd,
                            follow_symlinks=False)
                        committed_id = (committed.st_dev,
                                        committed.st_ino)
                    except OSError:
                        committed_id = None
                    # The receipt vouches for the page
                    # this run staged, so verify the
                    # published name still holds that
                    # exact file: same identity, same
                    # bytes. A temp file swapped before
                    # the replace publishes someone
                    # else's page under this name, and
                    # no success receipt may name it.
                    # O_NONBLOCK: an entry swapped for a
                    # FIFO after the replace must fail the
                    # identity check, not block the open
                    # waiting for a writer. The receipt
                    # path is validated here too, while
                    # the backup still exists: a receipt
                    # that cannot name the page rolls the
                    # publication back instead of leaving
                    # an unreceipted draft committed with
                    # the previous page already discarded.
                    try:
                        pub_fd = os.open(page_name,
                                         os.O_RDONLY | os.O_NOFOLLOW
                                         | os.O_NONBLOCK,
                                         dir_fd=dir_fd)
                        try:
                            published = os.fstat(pub_fd)
                            if not stat.S_ISREG(published.st_mode) or \
                                    (published.st_dev, published.st_ino) != \
                                    (staged.st_dev, staged.st_ino):
                                raise OSError(
                                    "published page is not the staged page")
                            if _hash_fd(pub_fd) != \
                                    hashlib.sha256(page_bytes).hexdigest():
                                raise OSError(
                                    "published page differs from the staged page")
                        finally:
                            os.close(pub_fd)
                        page_receipt = str(
                            _effective_dir_path(dir_fd,
                                                root / "audit-page")
                            / page_name)
                    except OSError as exc:
                        note = _rollback_publication(
                            dir_fd, page_name, committed_id,
                            backup_name, backup_id)
                        raise OSError(f"{exc}; {note}")
                    if backup_name is not None:
                        try:
                            os.unlink(backup_name, dir_fd=dir_fd)
                        except OSError:
                            pass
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
        print(json.dumps({"folder": folder, "page": page_receipt,
                          "page_sha256": hashlib.sha256(page_bytes).hexdigest(),
                          "files_checked": len(summary["files"]),
                          "share_pct": f"{share:.2f}"}))
        return 0
    finally:
        os.close(folder_fd)
        os.close(root_fd)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
