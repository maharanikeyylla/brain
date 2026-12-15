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

import codecs
import contextlib
import json
import math
import re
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


class _CorruptPause(Exception):
    """The pause record is not the JSON object both writers keep."""


#: The top-level fields the merge below reads from a pause record.
_PAUSE_FIELDS = frozenset(
    ("paused", "next_try", "credit_until", "gap_until", "hold_rule", "rule", "source"))
#: Nesting the scan follows before calling a record corrupt. The scan's
#: stack is a list, so this bounds its memory the way the drain's
#: json.load is bounded by the interpreter's recursion limit; a record
#: nested anywhere near this deep is not one either writer made.
_PAUSE_MAX_DEPTH = 10000
#: Raw string characters the scan keeps. A kept string names a rule, a
#: hold or a source, all a few characters; a longer one is validated
#: whole and then set aside as _TRUNCATED, never held whole.
_STRING_KEEP = 8192
#: Number characters kept for an exact value. A deadline is an epoch
#: second; a longer token is valued by magnitude instead (below).
_NUMBER_KEEP = 128
#: Past this many integer digits json.loads itself refuses the token
#: (the interpreter's int digit limit), so the scan refuses it too.
_INT_DIGITS_MAX = 4300

_TRUNCATED = object()
_COMPOSITE = object()

_WS = re.compile(r"[ \t\r\n]+")
_STRING_RUN = re.compile(r'[^"\\\x00-\x1f]+')
_DIGITS = re.compile(r"[0-9]+")
_HEX4 = re.compile(r"[0-9a-fA-F]{4}")


class _PauseScanner:
    """A JSON scan over byte chunks that holds one chunk, one token's
    kept prefix, and the nesting stack — never the file. Tokens are
    validated whole (a string of any length, a number of any length),
    so a record is judged by all of it, not by a prefix; only the
    values the pause merge reads are kept."""

    def __init__(self, chunks):
        self._chunks = iter(chunks)
        self._decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self._buf = ""
        self._pos = 0
        self._eof = False
        self.seen = False

    def _fill(self) -> None:
        if self._pos:
            self._buf = self._buf[self._pos:]
            self._pos = 0
        try:
            chunk = next(self._chunks)
        except StopIteration:
            self._buf += self._decoder.decode(b"", final=True)
            self._eof = True
            return
        self._buf += self._decoder.decode(chunk)

    def peek(self) -> str:
        while self._pos >= len(self._buf) and not self._eof:
            self._fill()
        if self._pos < len(self._buf):
            self.seen = True
            return self._buf[self._pos]
        return ""

    def advance(self) -> None:
        """Consume the character peek() just showed."""
        self._pos += 1

    def _take(self, count: int) -> str:
        out = ""
        while len(out) < count:
            if not self.peek():
                break
            take = min(count - len(out), len(self._buf) - self._pos)
            out += self._buf[self._pos:self._pos + take]
            self._pos += take
        return out

    def skip_ws(self) -> None:
        while True:
            match = _WS.match(self._buf, self._pos)
            if match:
                self.seen = True
                self._pos = match.end()
            if self._pos < len(self._buf) or self._eof:
                return
            self._fill()

    def _literal(self, word: str) -> None:
        if self._take(len(word)) != word:
            raise _CorruptPause

    def string(self):
        """Consume one JSON string and answer its value, or _TRUNCATED
        when it runs past the keep cap. The whole string is validated
        either way: escapes, control characters, its closing quote."""
        self._pos += 1  # the opening quote, which the caller saw
        kept: list[str] = []
        kept_len = 0
        truncated = False

        def keep(text: str) -> None:
            nonlocal kept_len, truncated
            if truncated:
                return
            room = _STRING_KEEP - kept_len
            if len(text) <= room:
                kept.append(text)
                kept_len += len(text)
            else:
                if room > 0:
                    kept.append(text[:room])
                truncated = True

        while True:
            match = _STRING_RUN.match(self._buf, self._pos)
            if match:
                keep(match.group())
                self._pos = match.end()
                if self._pos >= len(self._buf) and not self._eof:
                    self._fill()
                    continue
            char = self.peek()
            if char == '"':
                self._pos += 1
                break
            if char == "\\":
                self._pos += 1
                escape = self._take(1)
                if escape == "u":
                    hex4 = self._take(4)
                    if not _HEX4.fullmatch(hex4):
                        raise _CorruptPause
                    keep("\\u" + hex4)
                elif escape in '"\\/bfnrt':
                    keep("\\" + escape)
                else:
                    raise _CorruptPause
                continue
            if char and char >= " ":
                continue  # the peek refilled the buffer; match the run now
            raise _CorruptPause  # a control character, or the file ended
        if truncated:
            return _TRUNCATED
        try:
            return json.loads('"' + "".join(kept) + '"')
        except ValueError:
            raise _CorruptPause from None

    def _digit_run(self, sig_keep: int = 24):
        """Consume a run of digits. Answers (count, zeros, sig, text):
        the run's length, its leading zeros, its first SIG_KEEP
        significant digits, and the run itself while it fits the
        number keep cap (else ""). A run past the cap answers ""
        for its text, never the prefix that fit: a caller valuing
        the token from that prefix would read a truncated deadline
        as the exact one the record names."""
        count = 0
        zeros = 0
        sig = ""
        text = ""
        text_fits = True
        while True:
            match = _DIGITS.match(self._buf, self._pos)
            if not match:
                if self._pos >= len(self._buf) and not self._eof:
                    self._fill()
                    continue
                return count, zeros, sig, text if text_fits else ""
            run = match.group()
            count += len(run)
            if not sig:
                stripped = run.lstrip("0")
                zeros += len(run) - len(stripped)
                sig = stripped[:sig_keep]
            elif len(sig) < sig_keep:
                sig += run[:sig_keep - len(sig)]
            if text_fits:
                if len(text) + len(run) <= _NUMBER_KEEP:
                    text += run
                else:
                    text_fits = False
            self._pos = match.end()
            if self._pos < len(self._buf) or self._eof:
                return count, zeros, sig, text if text_fits else ""
            self._fill()

    def number(self):
        """Consume one JSON number (or -Infinity, which json.loads also
        takes) and answer its value. A token inside the keep cap is
        valued exactly the way json.loads values it; a longer one is
        valued by magnitude from its first significant digits, so a
        deadline field holding a thousand digits still reads as the
        unusable time it is instead of being held whole."""
        negative = False
        if self.peek() == "-":
            self._pos += 1
            negative = True
            if self.peek() == "I":
                self._literal("Infinity")
                return -math.inf
        text = "-" if negative else ""
        char = self.peek()
        if char == "0":
            self._pos += 1
            int_count, int_sig, int_text = 1, "", "0"
            if self.peek() in "0123456789":
                raise _CorruptPause  # a leading zero takes no more digits
        elif char in "123456789":
            int_count, _, int_sig, int_text = self._digit_run()
        else:
            raise _CorruptPause
        text += int_text
        exact = bool(int_text)
        frac_sig = ""
        frac_zeros = 0
        is_float = False
        if self.peek() == ".":
            is_float = True
            self._pos += 1
            frac_count, frac_zeros, frac_sig, frac_text = self._digit_run()
            if frac_count == 0:
                raise _CorruptPause
            if exact and frac_text:
                text += "." + frac_text
            else:
                exact = False
        exponent = 0
        if self.peek() in "eE":
            is_float = True
            self._pos += 1
            exp_negative = False
            if self.peek() in "+-":
                exp_negative = self.peek() == "-"
                self._pos += 1
            # The exponent is added to the mantissa's scale below, so
            # overflow and underflow are judged from the two together:
            # a large exponent can cancel a long fractional prefix
            # (`0.` + 9,999,990 zeros + `2000000000e10000000` is the
            # finite 2000000000), and clamping the exponent on its
            # own would read that deadline as 0.0 and let the gap end
            # early. CAP is the exponent size past which the combined
            # magnitude is certainly overflow or underflow; at or
            # below it the run's significant digits are kept whole
            # (the keep covers CAP's digits), so the exponent's value
            # is exact. Its value comes from its significant digits
            # either way: zero padding (`2000000000e` + 129 zeros)
            # must not inflate it the way counting every digit would,
            # or a finite deadline the drain reads as 2000000000.0
            # would scan as infinity here and be dropped as unusable.
            if int_sig:
                scale = int_count - 1
            elif frac_sig:
                scale = -frac_zeros - 1
            else:
                scale = 0
            cap = abs(scale) + 400
            exp_count, exp_zeros, exp_sig, exp_text = self._digit_run(
                sig_keep=max(24, len(str(cap)) + 1))
            if exp_count == 0:
                raise _CorruptPause
            sig_count = exp_count - exp_zeros
            exponent = (0 if not exp_sig
                        else cap + 1 if sig_count > len(str(cap))
                        else int(exp_sig))
            if exp_negative:
                exponent = -exponent
            if exact and exp_text:
                text += "e" + ("-" if exp_negative else "") + exp_text
            else:
                exact = False
        if not is_float and int_count > _INT_DIGITS_MAX:
            raise _CorruptPause
        if exact and len(text) <= _NUMBER_KEEP:
            return float(text) if is_float else int(text)
        # Valued by magnitude: the first significant digits, scaled.
        if int_sig:
            # The fraction's leading zeros sit between the integer
            # digits and the fraction's first significant digit, so
            # they belong in the prefix: dropping them reads
            # `2.` + 129 zeros + `9e9` as 2.9e9 where json.loads
            # reads 2.0e9. Only the first 20 digits are valued
            # below, so the zero run is capped there as well.
            significant = (int_sig + "0" * min(frac_zeros, 20)
                           + frac_sig)[:20]
            magnitude = int_count - 1 + exponent
        elif frac_sig:
            significant = frac_sig
            magnitude = exponent - frac_zeros - 1
        else:
            return -0.0 if negative else 0.0
        if magnitude > 308:
            return -math.inf if negative else math.inf
        if magnitude < -324:
            return -0.0 if negative else 0.0
        digits = significant[:20]
        value = float(digits) * 10.0 ** (magnitude - len(digits) + 1)
        return -value if negative else value


def _scan_pause_record(chunks) -> dict[str, Any] | None:
    """The fields of the pause record in CHUNKS that the merge reads,
    judged whole in bounded memory: the complete JSON is validated,
    nested and oversized values included, and only the top-level
    fields in _PAUSE_FIELDS are kept (a repeated key keeps its last
    value, the way json.loads reads one). None when there is no
    record at all (no bytes); _CorruptPause when what is there is not
    the object both writers keep, trailing garbage included."""
    scanner = _PauseScanner(chunks)
    fields: dict[str, Any] = {}
    stack: list[list[Any]] = []  # [kind, state, key, is_root]
    root_object = False
    root_done = False

    def deliver(value: Any) -> None:
        nonlocal root_done
        if not stack:
            root_done = True
            return
        frame = stack[-1]
        if frame[0] == "obj" and frame[3] and frame[2] in _PAUSE_FIELDS:
            fields[frame[2]] = value
        frame[1] = "comma"

    while not root_done:
        scanner.skip_ws()
        char = scanner.peek()
        if not char:
            if not scanner.seen:
                return None
            raise _CorruptPause
        frame = stack[-1] if stack else None
        if frame is None or frame[1] in ("value", "value_or_end"):
            if char == "{":
                if len(stack) >= _PAUSE_MAX_DEPTH:
                    raise _CorruptPause
                scanner.advance()
                root_object = root_object or not stack
                stack.append(["obj", "key_or_end", None, not stack])
            elif char == "[":
                if len(stack) >= _PAUSE_MAX_DEPTH:
                    raise _CorruptPause
                scanner.advance()
                stack.append(["arr", "value_or_end", None, False])
            elif char == "]" and frame is not None and frame[1] == "value_or_end":
                scanner.advance()
                stack.pop()
                deliver(_COMPOSITE)
            elif char == '"':
                deliver(scanner.string())
            elif char == "-" or char in "0123456789":
                deliver(scanner.number())
            elif char == "t":
                scanner._literal("true")
                deliver(True)
            elif char == "f":
                scanner._literal("false")
                deliver(False)
            elif char == "n":
                scanner._literal("null")
                deliver(None)
            elif char == "N":
                scanner._literal("NaN")
                deliver(math.nan)
            elif char == "I":
                scanner._literal("Infinity")
                deliver(math.inf)
            else:
                raise _CorruptPause
            continue
        if frame[0] == "obj":
            if frame[1] in ("key_or_end", "key"):
                if char == "}" and frame[1] == "key_or_end":
                    scanner.advance()
                    stack.pop()
                    deliver(_COMPOSITE)
                elif char == '"':
                    key = scanner.string()
                    frame[2] = key if isinstance(key, str) else None
                    frame[1] = "colon"
                else:
                    raise _CorruptPause
            elif frame[1] == "colon":
                if char != ":":
                    raise _CorruptPause
                scanner.advance()
                frame[1] = "value"
            elif char == ",":
                scanner.advance()
                frame[1] = "key"
            elif char == "}":
                scanner.advance()
                stack.pop()
                deliver(_COMPOSITE)
            else:
                raise _CorruptPause
        elif char == ",":
            scanner.advance()
            frame[1] = "value"
        elif char == "]":
            scanner.advance()
            stack.pop()
            deliver(_COMPOSITE)
        else:
            raise _CorruptPause
    scanner.skip_ws()
    if scanner.peek():
        raise _CorruptPause  # something stands after the record
    if not root_object:
        raise _CorruptPause
    if not isinstance(fields.get("source"), str):
        fields.pop("source", None)  # only a source the writers keep is republished
    return fields


def _publish_pause_file(credit_until: Any = _FROM_DB) -> None:
    """Mirror the pause into the mind's `work/x-pause.json`, in the shape
    the post-queue drain writes there, so a later wake sees the hand's
    pause the way it sees the drain's. The credit deadline comes from the
    committed SQLite row, read again here, so a publisher that was
    delayed past a probe's extension writes the extension, not the older
    deadline it saw first; callers pass a deadline only when the store
    itself is broken and the mirror is the last signal left. The drain's
    gap deadline in the file is kept, and the whole read-merge-write
    holds the pause lock the drain also takes — the row is read under
    that lock too, so the observation and the write it drives are one
    step: a delayed publisher cannot read a cleared row, wait while a
    newer 402 publishes an active pause, and then overwrite it with
    the clear state it saw first. A record that cannot be
    read is left for the drain to quarantine, unless an active credit
    pause must be published over it (below). A home that cannot be
    written never stops a call: the SQLite pause still refuses it."""
    now = hand.now()
    fallback = credit_until is not _FROM_DB
    try:
        with mind_home.locked(("work",), "x-pause.json"):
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
            # The record is scanned whole in bounded memory: a record
            # padded past any size is judged by all of it (a prefix
            # proves nothing either way), but its size never becomes
            # this reader's memory, so a sparse oversized file cannot
            # turn a 402 into a MemoryError instead of XPaused. A
            # valid oversized record saying "not paused" is merged
            # like any other, so it cannot hide an active credit
            # deadline from the drain, and a gap hold it carries
            # survives the publish below.
            try:
                with contextlib.closing(
                        mind_home.read_chunks(("work",), "x-pause.json")) as chunks:
                    data = _scan_pause_record(chunks)
            except (_CorruptPause, mind_home.HomeError):
                data = None
                corrupt = True
            else:
                corrupt = False
            gap_until: float | None = None
            indefinite = False
            indefinite_rule: str | None = None
            source: str | None = "hand" if credit_until is not None else "refusal"
            if corrupt or data is not None:
                if (corrupt or not isinstance(data.get("paused"), bool)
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
    except (OSError, MemoryError) as exc:
        # MemoryError too: the mirror is best-effort beside the SQLite
        # pause, and a publisher that ran out of memory must still let
        # ran_out answer XPaused rather than fail the 402's caller.
        _warn(exc)


#: The most of a corrupt pause mirror the set-aside copy reads: a
#: record either writer keeps is a few hundred bytes, so this is room
#: for padding, not for a second file. The copy runs under the pause
#: lock, so its reading is bounded the way the scan's memory is: a
#: mirror past the limit is left unbacked-up (and the failure
#: logged) rather than holding the lock while a huge file is read.
_PAUSE_BACKUP_LIMIT = 16 * 1024 * 1024


def _set_aside_pause_file() -> None:
    """Preserve a corrupt pause mirror's bytes at `x-pause.json.bad`,
    the name the drain sets one aside under. The bytes are copied,
    not renamed away: the live name stays in place until the
    replacement record is atomically renamed over it, so a
    replacement write that fails leaves the corrupt file standing —
    `pause-status` then reports corruption instead of a clear pause
    SQLite still holds. The copy goes through the `work` folder's
    descriptor, never by path: a link swapped in for `work` after the
    corrupt read cannot carry it to a file outside the mind's home.
    Best effort, and bounded (`_PAUSE_BACKUP_LIMIT`): publishing the
    credit deadline matters more than keeping the corrupt bytes, so
    a backup that would read past the limit is logged and skipped
    and the publication goes on."""
    try:
        mind_home.copy(("work",), "x-pause.json", "x-pause.json.bad",
                       most=_PAUSE_BACKUP_LIMIT)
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
