"""Writing into the agentic mind's home, state/home/, from outside its jail.

The mind (brain/agents/mind.toml) can write anything under state/home/: a
file, a folder, or a link to somewhere else. The tick, the broker and the
operator's note all write there too, and so do the hands that record what
people ask for (teeny_hands.requests); they run outside any jail, as the
spine's user, with secrets/ in reach. A plain `open(path, "w")` would follow
a link the mind left at that path, or at a folder on the way to it, and put
the write wherever the link points.

So nothing here opens a path by name. Each folder is opened relative to its
parent's descriptor with O_NOFOLLOW (a link in its place is removed and a
real folder made), the file is created under a random name with O_EXCL, and
it is renamed over its final name inside that folder, which replaces a link
there instead of following it.
"""

from __future__ import annotations

import contextlib
import errno
import fcntl
import os
import secrets
import stat
from pathlib import Path

from . import hand

HOME = "home"


class HomeError(OSError):
    """state/home/ could not be written safely."""


def home() -> Path:
    return hand.state_dir() / HOME


def _step(parent: int, name: str) -> int:
    """NAME under the folder PARENT is open on, as a real folder's descriptor."""
    if name in ("", ".", "..") or "/" in name:
        raise HomeError(f"not a folder name: {name!r}")
    try:
        found = os.stat(name, dir_fd=parent, follow_symlinks=False)
    except FileNotFoundError:
        found = None
    if found is not None and not stat.S_ISDIR(found.st_mode):
        os.unlink(name, dir_fd=parent)  # a link or a file where a folder belongs
        found = None
    if found is None:
        try:
            os.mkdir(name, 0o755, dir_fd=parent)
        except FileExistsError:
            pass
    try:
        return os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    except OSError as exc:
        raise HomeError(f"{name} in the mind's home is not a plain folder ({exc.strerror})") from None


def _folder(parts: tuple[str, ...]) -> int:
    """A descriptor on state/home/<parts...>, every step of it a real folder."""
    fd = os.open(hand.state_dir(), os.O_RDONLY | os.O_DIRECTORY)
    try:
        for name in (HOME, *parts):
            nxt = _step(fd, name)
            os.close(fd)
            fd = nxt
    except BaseException:
        os.close(fd)
        raise
    return fd


def _open(parts: tuple[str, ...]) -> int:
    """_folder, with any failure on the way (a folder that cannot be made or
    opened) as a HomeError, like every other failure here."""
    try:
        return _folder(parts)
    except HomeError:
        raise
    except OSError as exc:
        raise HomeError(f"the mind's home could not be opened at {'/'.join((HOME, *parts))} "
                        f"({exc.strerror or exc})") from None


def ensure(*parts: str) -> Path:
    """state/home/<parts...> as real folders."""
    os.close(_open(parts))
    return home().joinpath(*parts)


@contextlib.contextmanager
def locked(parts: tuple[str, ...], name: str):
    """Hold an exclusive flock on state/home/<parts...>/<name>.lock for the
    block, so a read-check-write of NAME is one step against every other
    writer that takes the same lock. The post-queue drain takes the same
    lock file for `work/x-pause.json` (home/tools/post-queue/run.py), so
    the hand and the drain cannot clear each other's pause mid-check."""
    if name in ("", ".", "..") or "/" in name:
        raise HomeError(f"not a file name: {name!r}")
    folder = _open(parts)
    try:
        try:
            fd = os.open(name + ".lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600,
                         dir_fd=folder)
        except OSError as exc:
            raise HomeError(f"could not lock {name} in the mind's home "
                            f"({exc.strerror or exc})") from None
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)
    finally:
        os.close(folder)


def write(parts: tuple[str, ...], name: str, text: str, mode: int = 0o644) -> Path:
    """Writes TEXT whole to state/home/<parts...>/NAME; never through a link."""
    if name in ("", ".", "..") or "/" in name:
        raise HomeError(f"not a file name: {name!r}")
    folder = _open(parts)
    tmp = f".{name}.{secrets.token_hex(8)}.tmp"
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode, dir_fd=folder)
        try:
            os.fchmod(fd, mode)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(text)
            os.rename(tmp, name, src_dir_fd=folder, dst_dir_fd=folder)
        except BaseException:
            try:
                os.unlink(tmp, dir_fd=folder)
            except OSError:
                pass
            raise
    except HomeError:
        raise
    except OSError as exc:
        raise HomeError(f"could not write {name} in the mind's home ({exc.strerror})") from None
    finally:
        os.close(folder)
    return home().joinpath(*parts, name)


#: The most of a note `head` reads: the header lines sit at the top.
HEAD_BYTES = 4096


def names(parts: tuple[str, ...]) -> list[str]:
    """The plain files in state/home/<parts...>, sorted; links, folders and
    anything else left out. Empty when the folder is not there."""
    try:
        folder = _folder(parts)
    except OSError:
        return []
    try:
        out = []
        for name in sorted(os.listdir(folder)):
            try:
                found = os.stat(name, dir_fd=folder, follow_symlinks=False)
            except OSError:
                continue
            if stat.S_ISREG(found.st_mode):
                out.append(name)
        return out
    finally:
        os.close(folder)


def head(parts: tuple[str, ...], name: str, most: int = HEAD_BYTES) -> str | None:
    """The first MOST bytes of a plain file state/home/<parts...>/NAME as
    text; None when it is not there or not a plain file. Never through a
    link, and a FIFO left there opens at once and is refused."""
    if name in ("", ".", "..") or "/" in name:
        return None
    try:
        folder = _folder(parts)
    except OSError:
        return None
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
    except OSError:
        os.close(folder)
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        return os.read(fd, most).decode("utf-8", "replace")
    except OSError:
        return None
    finally:
        os.close(fd)
        os.close(folder)


#: The most `read_text` reads whole: a record the hands mirror is a few
#: hundred bytes, so this is room for padding, not for a second file.
READ_TEXT_LIMIT = 4 * 1024 * 1024


def read_text(parts: tuple[str, ...], name: str, limit: int = READ_TEXT_LIMIT) -> str | None:
    """The complete text of a plain file state/home/<parts...>/NAME; None
    when it is not there or not a plain file. Never through a link, and
    a FIFO left there opens at once and is refused. Unlike `head`, the
    whole file is read: a caller that judges the file's contents (a
    pause record padded past `HEAD_BYTES`) must not mistake a truncated
    prefix for a corrupt file. A file past LIMIT raises HomeError
    instead of returning a prefix, so the caller can leave it for a
    reader that takes the file whole rather than set it aside."""
    if name in ("", ".", "..") or "/" in name:
        return None
    try:
        folder = _folder(parts)
    except OSError:
        return None
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
    except OSError:
        os.close(folder)
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        chunks: list[bytes] = []
        left = limit + 1
        while left > 0:
            chunk = os.read(fd, min(left, 65536))
            if not chunk:
                break
            chunks.append(chunk)
            left -= len(chunk)
        if left == 0:
            raise HomeError(f"{name} in the mind's home is larger than {limit} bytes")
        return b"".join(chunks).decode("utf-8", "replace")
    except HomeError:
        raise
    except OSError:
        return None
    finally:
        os.close(fd)
        os.close(folder)


#: The most `read_chunks` holds at once: one chunk of the file.
READ_CHUNK_BYTES = 65536


def read_chunks(parts: tuple[str, ...], name: str,
                chunk_bytes: int = READ_CHUNK_BYTES):
    """The bytes of a plain file state/home/<parts...>/NAME, yielded a
    chunk at a time, for a caller that judges the whole file without
    holding it whole (a pause record padded far past `READ_TEXT_LIMIT`
    must be read to its end, but its size must not become the reader's
    memory). Nothing is yielded when the file is not there or not a
    plain file, the way `read_text` answers None. Never through a
    link, and a FIFO left there opens at once and is refused. A read
    that fails partway raises HomeError: the caller has seen only a
    prefix, and a prefix is not a judgement of the file."""
    if name in ("", ".", "..") or "/" in name:
        return
    try:
        folder = _folder(parts)
    except OSError:
        return
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
    except OSError:
        os.close(folder)
        return
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return
        while True:
            try:
                chunk = os.read(fd, chunk_bytes)
            except OSError as exc:
                raise HomeError(f"{name} in the mind's home could not be read "
                                f"whole ({exc.strerror or exc})") from None
            if not chunk:
                return
            yield chunk
    finally:
        os.close(fd)
        os.close(folder)


def rename(parts: tuple[str, ...], name: str, new_name: str) -> bool:
    """Renames the plain file NAME to NEW_NAME inside
    state/home/<parts...>, through the folder's descriptor: a link
    swapped in for the folder after an earlier read cannot carry the
    rename outside the mind's home, the way a rename by path could.
    False when there is no plain file to rename."""
    for one in (name, new_name):
        if one in ("", ".", "..") or "/" in one:
            raise HomeError(f"not a file name: {one!r}")
    folder = _open(parts)
    try:
        try:
            found = os.stat(name, dir_fd=folder, follow_symlinks=False)
        except FileNotFoundError:
            return False
        if not stat.S_ISREG(found.st_mode):
            return False
        os.rename(name, new_name, src_dir_fd=folder, dst_dir_fd=folder)
        return True
    except HomeError:
        raise
    except OSError as exc:
        raise HomeError(f"could not rename {name} in the mind's home ({exc.strerror})") from None
    finally:
        os.close(folder)


def copy(parts: tuple[str, ...], name: str, new_name: str,
         most: int | None = None) -> bool:
    """Copies the plain file NAME to NEW_NAME inside
    state/home/<parts...>, through the folder's descriptor the way
    `rename` does, a chunk at a time so the file's size never becomes
    this reader's memory. The copy is hole-aware: the file's data
    extents are copied and its holes are seeked past in both files,
    so archiving a sparse file costs its data, not its apparent
    size — a terabyte of holes is two seeks, not millions of reads
    of zeros. Where the filesystem cannot report extents, the copy
    reads through instead, seeking past the zero runs it reads, so
    a sparse file stays sparse in its copy either way. MOST, when
    given, bounds the reading: a copy that would read past MOST
    bytes raises HomeError and leaves no copy behind, so a
    best-effort backup cannot hold its caller for as long as a huge
    file takes to read. The copy is written under a random name and
    renamed over NEW_NAME only once complete, and NAME itself is
    left in place throughout: a caller preserving NAME's bytes
    before replacing it never leaves the live name missing if the
    replacement then fails. False when there is no plain file to
    copy."""
    for one in (name, new_name):
        if one in ("", ".", "..") or "/" in one:
            raise HomeError(f"not a file name: {one!r}")
    folder = _open(parts)
    tmp = f".{new_name}.{secrets.token_hex(8)}.tmp"
    try:
        try:
            try:
                src = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                              dir_fd=folder)
            except FileNotFoundError:
                return False
            try:
                found = os.fstat(src)
                if not stat.S_ISREG(found.st_mode):
                    return False
                size = found.st_size
                dst = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                              0o644, dir_fd=folder)
                try:
                    read_total = 0

                    def emit(chunk: bytes) -> None:
                        nonlocal read_total
                        read_total += len(chunk)
                        if most is not None and read_total > most:
                            raise HomeError(
                                f"could not copy {name} in the mind's home "
                                f"(it reads past the {most}-byte limit)")
                        if chunk.strip(b"\0"):
                            view = memoryview(chunk)
                            while view:
                                view = view[os.write(dst, view):]
                        else:
                            os.lseek(dst, len(chunk), os.SEEK_CUR)

                    def copy_span(start: int, end: int) -> int:
                        os.lseek(src, start, os.SEEK_SET)
                        os.lseek(dst, start, os.SEEK_SET)
                        copied = 0
                        while copied < end - start:
                            chunk = os.read(src, min(65536, end - start - copied))
                            if not chunk:
                                break  # the file shrank under the copy
                            emit(chunk)
                            copied += len(chunk)
                        return copied

                    hole_aware = hasattr(os, "SEEK_DATA") and hasattr(os, "SEEK_HOLE")
                    pos = 0
                    while hole_aware and pos < size:
                        try:
                            data = os.lseek(src, pos, os.SEEK_DATA)
                            hole = os.lseek(src, data, os.SEEK_HOLE)
                        except OSError as exc:
                            if exc.errno == errno.ENXIO:
                                break  # nothing but holes from here to the end
                            hole_aware = False  # extents unreported: read through
                            break
                        copied = copy_span(data, hole)
                        if copied < hole - data:
                            size = data + copied
                            break
                        pos = hole
                    if not hole_aware:
                        os.ftruncate(dst, 0)
                        read_total = 0
                        size = copy_span(0, size)
                        # The file may have grown past its fstat size;
                        # the copy takes what stands there now.
                        while True:
                            chunk = os.read(src, 65536)
                            if not chunk:
                                break
                            emit(chunk)
                            size += len(chunk)
                    os.ftruncate(dst, size)
                finally:
                    os.close(dst)
            finally:
                os.close(src)
            os.rename(tmp, new_name, src_dir_fd=folder, dst_dir_fd=folder)
            return True
        except BaseException:
            try:
                os.unlink(tmp, dir_fd=folder)
            except OSError:
                pass
            raise
    except HomeError:
        raise
    except OSError as exc:
        raise HomeError(f"could not copy {name} in the mind's home ({exc.strerror})") from None
    finally:
        os.close(folder)


def move(src: tuple[str, ...], dst: tuple[str, ...], name: str) -> bool:
    """Moves the plain file NAME from state/home/<src...> to <dst...>, never
    through a link and never over a file already there. False when there
    is nothing plain to move or the name is taken."""
    if name in ("", ".", "..") or "/" in name:
        raise HomeError(f"not a file name: {name!r}")
    here = _open(src)
    try:
        there = _open(dst)
        try:
            try:
                found = os.stat(name, dir_fd=here, follow_symlinks=False)
            except FileNotFoundError:
                return False
            if not stat.S_ISREG(found.st_mode):
                return False
            try:
                os.stat(name, dir_fd=there, follow_symlinks=False)
                return False
            except FileNotFoundError:
                pass
            os.rename(name, name, src_dir_fd=here, dst_dir_fd=there)
            return True
        finally:
            os.close(there)
    except HomeError:
        raise
    except OSError as exc:
        raise HomeError(f"could not move {name} in the mind's home ({exc.strerror or exc})") from None
    finally:
        os.close(here)


def prune(parts: tuple[str, ...], keep: set[str], suffix: str) -> list[str]:
    """Removes from state/home/<parts...> every entry named *SUFFIX that is
    not in KEEP and is not a folder; never through a link. Answers the names
    it removed."""
    folder = _open(parts)
    removed: list[str] = []
    try:
        for name in sorted(os.listdir(folder)):
            if not name.endswith(suffix) or name in keep:
                continue
            found = os.stat(name, dir_fd=folder, follow_symlinks=False)
            if stat.S_ISDIR(found.st_mode):
                continue
            os.unlink(name, dir_fd=folder)
            removed.append(name)
    except OSError as exc:
        raise HomeError(f"could not tidy {'/'.join((HOME, *parts))} ({exc.strerror or exc})") from None
    finally:
        os.close(folder)
    return removed
