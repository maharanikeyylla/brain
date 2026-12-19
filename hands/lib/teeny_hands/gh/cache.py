"""A read-through cache in front of GitHub, in the `gh_cache` table of
state/hands.db, as hands/x keeps `x_cache`: the same reads recur (a repo's
policy before every PR to it, the ship log every morning), and GitHub
rate-limits a token. A store that cannot be read or written is a miss, never
a failed read; an error is never cached; writes never come near it.
`GH_CACHE_ENABLED=0` turns it off."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import sys
from typing import Any, Callable

from .. import hand
from . import open_db

MINUTE = 60.0
DAY = 86400.0

#: How long each kind of answer is trusted, in seconds.
TTL = {
    "whoami": DAY,
    "repo": 10 * MINUTE,
    "issues": 10 * MINUTE,
    "pr": 5 * MINUTE,
    "contributing": DAY,
    "activity": 10 * MINUTE,
}

_SCHEMA = """
CREATE TABLE IF NOT EXISTS gh_cache (
    key        TEXT PRIMARY KEY,
    kind       TEXT NOT NULL,
    value      TEXT NOT NULL,
    expires_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS gh_cache_gen (
    kind  TEXT NOT NULL,
    scope TEXT NOT NULL,
    gen   INTEGER NOT NULL,
    PRIMARY KEY (kind, scope)
);
"""

_MISS = object()


def _key(kind: str, parts: tuple[Any, ...], scope: str | None = None) -> str:
    # Keyed on a digest of the token too: another token can see other things.
    # A scope (a repository, for the reads that name one) rides in
    # the key in the clear so a write can forget that scope's
    # answers without dropping every other repository's.
    raw = json.dumps([kind, hashlib.sha256((hand.setting("GITHUB_TOKEN") or "").encode()).hexdigest()[:16], *parts])
    return f"{kind}:{scope or ''}:{hashlib.sha256(raw.encode()).hexdigest()[:32]}"


def _read(key: str) -> Any:
    try:
        conn = open_db(_SCHEMA)
        try:
            row = conn.execute("SELECT value FROM gh_cache WHERE key = ? AND expires_at > ?", (key, hand.now())).fetchone()
        finally:
            conn.close()
        return _MISS if row is None else json.loads(row[0])
    except (sqlite3.Error, OSError, ValueError) as exc:
        print(f"hands/gh: cache unreadable ({type(exc).__name__}); asking GitHub", file=sys.stderr)
        return _MISS


def _generation(conn: sqlite3.Connection, kind: str, scope: str | None) -> int:
    """KIND's invalidation generation for SCOPE, plus the
    whole-kind one: a write bumps its scope's (or the kind's),
    and a fetch publishes only into the generation it began
    in, so a listing fetched before a write cannot restore
    the pre-write answer after the write forgot it."""
    row = conn.execute(
        "SELECT COALESCE(SUM(gen), 0) FROM gh_cache_gen WHERE kind = ? AND scope IN ('', ?)",
        (kind, scope or ""),
    ).fetchone()
    return int(row[0]) if row is not None else 0


def _write(key: str, kind: str, value: Any, scope: str | None = None,
           generation: int | None = None) -> None:
    try:
        conn = open_db(_SCHEMA)
        try:
            # The generation check and the insert share one
            # write transaction: an invalidation landing
            # between them would otherwise be overwritten by
            # the stale value this fetch began with.
            conn.execute("BEGIN IMMEDIATE")
            try:
                if generation is not None and _generation(conn, kind, scope) != generation:
                    conn.execute("ROLLBACK")
                    return
                at = hand.now()
                conn.execute(
                    "INSERT OR REPLACE INTO gh_cache (key, kind, value, expires_at) VALUES (?, ?, ?, ?)",
                    (key, kind, json.dumps(value, ensure_ascii=False), at + TTL[kind]),
                )
                conn.execute("DELETE FROM gh_cache WHERE expires_at <= ?", (at,))
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
        finally:
            conn.close()
    except (sqlite3.Error, OSError) as exc:
        print(f"hands/gh: could not cache ({type(exc).__name__})", file=sys.stderr)


def forget(kind: str, scope: str | None = None) -> bool:
    """Drop cached answers of KIND — only SCOPE's when one is
    named: a write just changed what the next read must see (an
    opened issue belongs in the next issues listing, not after
    its TTL), but an issue opened in one repository says nothing
    about another's listing, so unrelated repositories keep
    theirs. The filters inside a scope stay hashed into the key,
    so the whole scope is the narrowest cut the keys allow. A
    store that cannot be written is a miss later, never a failed
    write now. Answers True only once the invalidation has
    committed, False when it rolled back or the store could
    not be written, so a caller retiring work on the
    invalidation can keep that work owed instead of
    retiring it over a stale listing. Callers that do not
    retire on it ignore the answer."""
    try:
        conn = open_db(_SCHEMA)
        try:
            # Bump the generation in the same transaction as
            # the delete: a fetch already in flight for this
            # scope began in the old generation, and its
            # publish is refused instead of restoring the
            # answer this write just made stale.
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute(
                    "INSERT INTO gh_cache_gen (kind, scope, gen) VALUES (?, ?, 1) "
                    "ON CONFLICT(kind, scope) DO UPDATE SET gen = gen + 1",
                    (kind, scope or ""),
                )
                if scope is None:
                    conn.execute("DELETE FROM gh_cache WHERE kind = ?", (kind,))
                else:
                    prefix = f"{kind}:{scope}:"
                    conn.execute("DELETE FROM gh_cache WHERE kind = ? AND substr(key, 1, ?) = ?",
                                 (kind, len(prefix), prefix))
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
        finally:
            conn.close()
    except (sqlite3.Error, OSError) as exc:
        print(f"hands/gh: cache forget failed ({type(exc).__name__})", file=sys.stderr)
        return False
    return True


def cached(kind: str, parts: tuple[Any, ...], fetch: Callable[[], Any],
           scope: str | None = None) -> Any:
    """`fetch()`'s answer, from the store while it is fresh."""
    if not hand.flag("GH_CACHE_ENABLED", True):
        return fetch()
    key = _key(kind, parts, scope)
    hit = _read(key)
    if hit is not _MISS:
        return hit
    generation = None
    try:
        conn = open_db(_SCHEMA)
        try:
            generation = _generation(conn, kind, scope)
        finally:
            conn.close()
    except (sqlite3.Error, OSError):
        generation = -1  # unreadable generation never matches: fetch, but publish nothing
    value = fetch()
    _write(key, kind, value, scope=scope, generation=generation)
    return value
