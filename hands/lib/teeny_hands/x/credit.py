"""The credit pause: what the hand does when X answers 402, the API credits
ran out (issue #686).

- One 402 starts the pause. It is X's answer about the whole account, not
  about a post or the network, so a second call would hear the same; and the
  first pause is short, so a 402 that was a fluke costs a quarter of an hour.
- While it lasts no call reaches X. Every caller gets `client.XPaused`, which
  says when the hand tries again. Nothing is posted, claimed, counted or
  marked answered by a call that was refused this way.
- When the wait ends, the first caller to ask makes one cheap read ("who am
  I"). It holds a lease in the row, so nobody else probes or calls meanwhile,
  and a prober that dies only costs its lease.
- The probe answers 2xx: the pause is deleted and the caller goes on. 402: the
  next wait doubles, from FIRST_WAIT up to MAX_WAIT. Anything else (X down, a
  429) proves nothing, so the pause stands for another FIRST_WAIT.
- Calls already under way when a pause starts neither lengthen nor end it:
  only the probe does.
- The pause is mirrored into the mind's `work/x-pause.json`, the one place
  the mind looks before doing X work: a 402 a reply hears while the post
  queue is empty still reaches the file, so a later wake does not spend
  turns retrying X while the hand refuses. The mirror is published from
  the committed SQLite state, never from a value read before the commit,
  so a stale publisher cannot shorten a pause a probe just extended and
  a failed commit publishes nothing. The record keeps both deadlines:
  `credit_until` (this pause) and `gap_until` (the drain's original-post
  gap), so a credit pause starting during a gap does not lose the gap's
  deadline, and a good probe clears only the credit deadline. A
  deadline-free hold beside a deadline keeps its rule in `hold_rule`,
  so publishing the deadline does not end the hold. The hand
  and the drain hold the same lock file for every read-check-write of
  the record, so neither clears the other's pause mid-check. The SQLite
  row stays the truth the hand itself obeys; the file is only its
  mirror for the mind and the drain.

twitr.sh has its own meter (the wallet), so it never comes through here. A
store that cannot be read or written never stops a call: the pause saves
pointless calls, and X still says no by itself.
"""

from __future__ import annotations

import json
import math
import secrets
import sqlite3
import sys
from datetime import datetime, timezone
from typing import Any

from .. import hand, mind_home
from . import open_db

#: What a refusal's `rule` says.
RULE = "x_paused"
FIRST_WAIT = 15 * 60.0
#: A probe X refuses is free, so an hour is often enough to notice a top-up.
MAX_WAIT = 60 * 60.0
#: Longer than one call may take (client.TIMEOUT_SECONDS).
PROBE_LEASE = 120.0

SCHEMA = """
CREATE TABLE IF NOT EXISTS x_credit_pause (
    id          INTEGER PRIMARY KEY CHECK (id = 1),
    since       REAL NOT NULL,
    strikes     INTEGER NOT NULL,
    until       REAL NOT NULL,
    probe       TEXT,
    probe_until REAL NOT NULL DEFAULT 0
);
"""

_BROKEN = (sqlite3.Error, OSError)


def _wait(strikes: int) -> float:
    return min(MAX_WAIT, FIRST_WAIT * 2 ** min(max(strikes, 1) - 1, 10))


def _row(conn: sqlite3.Connection) -> Any:
    return conn.execute("SELECT * FROM x_credit_pause WHERE id = 1").fetchone()


def _next_at(row: Any, now: float) -> float:
    """When the next try is: the wait's end, or the end of the probe under way."""
    return row["until"] if row["until"] > now else max(now, row["probe_until"])


def _deadlines(data: Any) -> tuple[float | None, float | None, bool, str | None]:
    """(credit_until, gap_until, indefinite, hold_rule) a pause record
    carries. A record written before the two deadlines were kept apart
    holds one `next_try` under its rule; that deadline is the one it
    names. A paused record with no deadline at all pauses indefinitely.
    A deadline-free hold standing beside a deadline keeps its rule in
    `hold_rule`, so publishing the deadline does not drop the hold:
    the hold still governs once the deadline passes."""
    if not isinstance(data, dict) or not data.get("paused"):
        return None, None, False, None
    credit, gap = data.get("credit_until"), data.get("gap_until")
    if credit is None and gap is None:
        nxt = data.get("next_try")
        if nxt is None:
            return None, None, True, data.get("hold_rule") or data.get("rule")
        if data.get("rule") == "gap":
            gap = nxt
        else:
            credit = nxt
    hold = data.get("hold_rule")
    if hold in (RULE, "gap"):
        return credit, gap, True, hold
    return credit, gap, False, None


def _usable_deadline(value: Any) -> bool:
    """Whether a deadline field holds a time the readers can compare."""
    try:
        return (isinstance(value, (int, float)) and not isinstance(value, bool)
                and math.isfinite(value))
    except OverflowError:
        return False


def _record(credit_until: float | None, gap_until: float | None, now: float,
            source: str | None, indefinite: bool = False,
            indefinite_rule: str | None = None) -> dict[str, Any]:
    """The pause record both writers keep: the two deadlines, and the
    governing pause derived from them for readers that only look at
    `rule` and `next_try` (the mind). Credit governs while it stands —
    its deadline is when the probe is due — and the gap governs staged
    posts after credit recovers. A deadline-free hold keeps the rule it
    already carried: republishing it with no rule would turn a named
    gap hold into an anonymous pause the drain reports as `x_paused`.
    A hold standing beside a deadline is stored in `hold_rule`, apart
    from the governing `rule`: credit governs while it stands, and the
    hold governs again once the deadline passes, so a 402 publishing
    its deadline over a deadline-free gap hold does not end the hold."""
    if credit_until is not None:
        rule, next_try = RULE, credit_until
    elif gap_until is not None:
        rule, next_try = "gap", gap_until
    elif indefinite and indefinite_rule in (RULE, "gap"):
        rule, next_try = indefinite_rule, None
    else:
        rule, next_try = None, None
    return {"paused": bool(indefinite or credit_until is not None or gap_until is not None),
            "next_try": next_try, "seen_at": now, "rule": rule,
            "source": source if rule is not None else None,
            "credit_until": credit_until, "gap_until": gap_until,
            "hold_rule": indefinite_rule if indefinite and indefinite_rule in (RULE, "gap") else None}


_FROM_DB = object()


def _publish_pause_file(credit_until: Any = _FROM_DB) -> None:
    """Mirror the pause into the mind's `work/x-pause.json`, in the shape
    the post-queue drain writes there, so a later wake sees the hand's
    pause the way it sees the drain's. The credit deadline comes from the
    committed SQLite row, read again here, so a publisher that was
    delayed past a probe's extension writes the extension, not the older
    deadline it saw first; callers pass a deadline only when the store
    itself is broken and the mirror is the last signal left. The drain's
    gap deadline in the file is kept, and the whole read-merge-write
    holds the pause lock the drain also takes. A record that cannot be
    read is left for the drain to quarantine, unless an active credit
    pause must be published over it (below). A home that cannot be
    written never stops a call: the SQLite pause still refuses it."""
    now = hand.now()
    fallback = credit_until is not _FROM_DB
    if not fallback:
        try:
            conn = open_db(SCHEMA)
            try:
                row = _row(conn)
            finally:
                conn.close()
        except _BROKEN as exc:
            _warn(exc)
            return
        credit_until = row["until"] if row is not None else None
    try:
        with mind_home.locked(("work",), "x-pause.json"):
            try:
                raw = mind_home.read_text(("work",), "x-pause.json")
            except mind_home.HomeError:
                # Larger than the mirror's usual read: not proof of
                # corruption, so it is not set aside here. With no
                # credit deadline to publish there is nothing to
                # merge, and the drain reads the complete file and
                # judges it. An active credit deadline, though, must
                # still be published: a valid oversized record saying
                # "not paused" would otherwise hide the pause from
                # the drain until a refused call rewrote it. Read
                # the record whole, the way the drain reads it, and
                # fall through to the merge below, so a gap hold the
                # oversized record carries survives the publish.
                if credit_until is None:
                    return
                try:
                    raw = mind_home.read_text(("work",), "x-pause.json",
                                              limit=1 << 62)
                except mind_home.HomeError:
                    _set_aside_pause_file()
                    record = _record(credit_until, None, now, "hand")
                    mind_home.write(("work",), "x-pause.json",
                                    json.dumps(record, sort_keys=True) + "\n")
                    return
            gap_until: float | None = None
            indefinite = False
            indefinite_rule: str | None = None
            source: str | None = "hand" if credit_until is not None else "refusal"
            if raw:
                try:
                    data = json.loads(raw)
                except (ValueError, RecursionError):
                    data = None
                if (not isinstance(data, dict) or not isinstance(data.get("paused"), bool)
                        or (data.get("paused") and (
                            data.get("hold_rule") not in (None, RULE, "gap")
                            or any(
                                data.get(key) is not None and not _usable_deadline(data.get(key))
                                for key in ("next_try", "credit_until", "gap_until"))))):
                    # A record that cannot be read is left for the drain
                    # to quarantine — unless the database supplies an
                    # active credit pause, which the drain cannot know
                    # about: an empty-queue drain would set the corrupt
                    # file aside and report no pause for the rest of the
                    # wait. Then the corrupt record is set aside here,
                    # under the same lock, and the credit deadline is
                    # published in its place.
                    if credit_until is None:
                        return
                    _set_aside_pause_file()
                    record = _record(credit_until, None, now, "hand")
                    mind_home.write(("work",), "x-pause.json",
                                    json.dumps(record, sort_keys=True) + "\n")
                    return
                existing_credit, gap_until, indefinite, indefinite_rule = _deadlines(data)
                if fallback and _usable_deadline(existing_credit) \
                        and existing_credit > credit_until:
                    # The store is broken and this deadline is only a
                    # fallback wait: it never established that a longer
                    # mirrored pause ended, so the later deadline stands.
                    # A database-backed publish still clears or moves the
                    # deadline, because the row is the truth.
                    credit_until = existing_credit
                if indefinite:
                    source = data.get("source") or source
                elif credit_until is None and data.get("rule") == "gap":
                    source = data.get("source") or "refusal"
            record = _record(credit_until, gap_until, now, source, indefinite,
                             indefinite_rule)
            mind_home.write(("work",), "x-pause.json", json.dumps(record, sort_keys=True) + "\n")
    except OSError as exc:
        _warn(exc)


def _set_aside_pause_file() -> None:
    """Rename a corrupt pause mirror to `x-pause.json.bad`, the way the
    drain sets one aside. The rename goes through the `work` folder's
    descriptor, never by path: a link swapped in for `work` after the
    corrupt read cannot carry it to a file outside the mind's home.
    Best effort: publishing the credit deadline matters more than
    keeping the corrupt bytes."""
    try:
        mind_home.rename(("work",), "x-pause.json", "x-pause.json.bad")
    except OSError as exc:
        _warn(exc)


def paused() -> float | None:
    """When the hand next tries X, while it is refusing calls; None when a
    call may go (there is no pause, or its wait is over and the next call
    probes). Reads the store only."""
    try:
        conn = open_db(SCHEMA)
        try:
            row = _row(conn)
        finally:
            conn.close()
    except _BROKEN as exc:
        _warn(exc)
        return None
    now = hand.now()
    if row is None:
        return None
    at = _next_at(row, now)
    return at if at > now else None


def writes_paused() -> float | None:
    """`paused`, for a write that has not started: None under DRY_RUN, which
    reaches no X, and while twitr takes the writes."""
    if hand.dry_run() or hand.flag("X_TWITR_WRITES", False):
        return None
    return paused()


def enter() -> tuple[float | None, str | None]:
    """Asked before every call: (None, None) it may go; (when, None) it is
    refused until `when`; (None, token) this caller must probe first and then
    report with `probed`."""
    try:
        conn = open_db(SCHEMA)
        try:
            if _row(conn) is None:
                return None, None
            with hand.transaction(conn):
                row, now = _row(conn), hand.now()
                if row is None:
                    return None, None
                at = _next_at(row, now)
                if at > now:
                    return at, None
                token = secrets.token_hex(8)
                conn.execute("UPDATE x_credit_pause SET probe = ?, probe_until = ? WHERE id = 1", (token, now + PROBE_LEASE))
                return None, token
        finally:
            conn.close()
    except _BROKEN as exc:
        _warn(exc)
        return None, None


def probed(token: str, status: int | None) -> float | None:
    """What the probe heard (200 for any success). None when the pause is
    over, else when the next try is. A prober whose lease ran out changes
    nothing: somebody else holds the probe. The mirror is published only
    after the transaction commits, from the committed row: a commit that
    fails leaves the file saying what the database still says."""
    now = hand.now()
    outcome: float | None = None
    publish = False
    try:
        conn = open_db(SCHEMA)
        try:
            with hand.transaction(conn):
                row = _row(conn)
                if row is None:
                    publish = True
                elif row["probe"] != token:
                    outcome = max(now + 1, _next_at(row, now))
                elif status == 200:
                    conn.execute("DELETE FROM x_credit_pause WHERE id = 1")
                    publish = True
                else:
                    strikes = row["strikes"] + (status == 402)
                    until = now + (_wait(strikes) if status == 402 else FIRST_WAIT)
                    conn.execute("UPDATE x_credit_pause SET strikes = ?, until = ?, probe = NULL, probe_until = 0 WHERE id = 1",
                                 (strikes, until))
                    publish = True
                    outcome = until
        finally:
            conn.close()
    except _BROKEN as exc:
        _warn(exc)
        return None if status == 200 else now + FIRST_WAIT
    if publish:
        _publish_pause_file()
    return outcome


def ran_out() -> float:
    """A call was answered 402: starts the pause, and says when the next try
    is. One that is already running is left as it is: the other calls under
    way when it started say nothing new."""
    now = hand.now()
    try:
        conn = open_db(SCHEMA)
        try:
            with hand.transaction(conn):
                conn.execute("INSERT OR IGNORE INTO x_credit_pause (id, since, strikes, until) VALUES (1, ?, 1, ?)",
                             (now, now + _wait(1)))
                at = _next_at(_row(conn), now)
        finally:
            conn.close()
    except _BROKEN as exc:
        _warn(exc)
        at = now + FIRST_WAIT
        # The store is broken, so the mirror is the only signal the mind
        # and the drain get: publish the wait this call is refusing with.
        _publish_pause_file(at)
        return at
    # Published from the committed row, read again in _publish_pause_file:
    # a probe that extended the pause while this call was in flight keeps
    # its later deadline in the file.
    _publish_pause_file()
    return at


def iso(at: float) -> str:
    return datetime.fromtimestamp(at, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _warn(exc: BaseException) -> None:
    print(f"hands/x: the credit pause's store failed ({type(exc).__name__}); going on without it", file=sys.stderr)
