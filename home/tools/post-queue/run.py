#!/usr/bin/env python3
"""post-queue: one queue for Teeny's staged original posts.

A small tool of Teeny's, run inside her own home folder. It stores draft
references and times in one JSON Lines file and never posts: publishing still
goes through the existing broker, guard, posting rules and caps.

    python3 run.py add <ref> [priority] [expiry]
    python3 run.py next [--now <time>]
    python3 run.py refused <id> [--reason gap|cap|voice|x_paused|other]
    python3 run.py sent <id>
    python3 run.py stats [--since <time> | --days N]
    python3 run.py drain [--now <time>]
    python3 run.py pause-status

`add` also accepts `--kind release|show|news|thought` (default `thought`),
`--ready <time>` and `--expires <time>`. Old positional arguments and old
queue rows remain valid.

Every command also takes --queue <path> (default work/post-queue.jsonl, or
<state/home>/work/post-queue.jsonl when TEENY_CLI is set) and --now <time>
(default: the current UTC time). Flags may also be given as plain words
(`next <time>`, `refused <id> <reason>`, `stats <time>`, `add <ref>
<priority> <expiry>`), so the tool works through `bin/box`, which passes
only plain words.

Rules (issue #839):

- `add` stores a draft reference, kind, ready time, a priority (higher
  first, default 0) and an optional expiry. The same reference cannot be
  queued twice while an active entry for it exists; re-adding prints that
  entry. A sent,
  parked or needs-rewrite entry does not block a fresh add of the same
  reference (a rewritten draft gets a new queue slot; the old entry stays
  as the record).
- `next` returns at most one entry that is due, or says when to look again.
  An entry is due when it is active, not expired, and its ready and retry
  times have passed. Releases come first, then entries expiring within 24
  hours (soonest first), then age; priority breaks ties. Parked and
  needs-rewrite entries are never returned.
- `refused` records a refusal. `gap` and `cap` set one later retry time
  (6 hours for a minimum-gap refusal, the next UTC midnight for a daily-cap
  refusal). A cap refusal becomes `waiting`
  and records `carried` with reason `no-slot`, never a failed post. An
  `x_paused` refusal waits like a cap, one drain interval out: a credit
  outage is not the post's fault, so it never counts toward parking.
  `voice` marks the entry
  needs-rewrite, which is never retried unchanged. `other` records the
  refusal without moving the retry time. Three non-cap, non-`x_paused`
  refusals park the entry, whether it is `queued` or `waiting`.
- `sent` closes an entry and records `posted`.
- `drain` sends at most one due post per run through `$TEENY_CLI do`
  (`post_x`, the same verb the mind uses), honouring the X pause in
  `work/x-pause.json`. The record keeps two deadlines: `credit_until`
  (the hand's credit pause) and `gap_until` (the original-post gap).
  Credit governs until its deadline, when the probe is due; the gap
  governs staged posts after credit recovers. While a deadline governs,
  no `do` call is made. The pause is re-read under its lock inside the
  queue lock at the start of the run, so a pause published while the
  drain waited still governs; a lapsed deadline is cleared there, so a
  drain with nothing due never leaves the file saying paused. The hand
  mirrors its own credit pause there too
  (`hands/lib/teeny_hands/x/credit.py`): a 402 any X call hears writes the
  file, so a pause the drain never saw still reaches it. Both writers
  hold the same lock file (`x-pause.json.lock`) for every
  read-check-write, so neither clears the other's pause mid-check, and
  a corrupt record is set aside only when it is still corrupt under
  that lock. An `x_paused`
  refusal writes the credit deadline (the
  refusal body's next-try time, or one drain interval out), and a `gap`
  refusal writes the gap deadline the same way: the gap is queue-wide, not the post's fault, so
  the entry is left queued with no refusal recorded. `cap` and `voice`
  refusals go through the `refused` handling unchanged, any other
  refusal is recorded as `other` — including a refusal the broker made
  before any hand ran, which carries its reason at the top level with
  no result. The one exception is the broker rejecting its credentials
  (its structured `unauthorised` reason): that is the drain's failure,
  not the post's, so the entry is deferred like a failed call instead
  of counting toward parking. The pause is rechecked at dispatch, not
  only at selection, so a pause published while the draft is read
  still stops the broker call. A `filed` answer — the broker filed
  the post's words as a studio pitch instead of posting them, while
  the studio owns original posts — closes the entry as pitched, so it
  is never offered again; a rehearsal leaves the entry queued
  untouched and exits 0, since nothing was sent or filed and a live
  run still sends it, but a rehearsal is not a failure (the broker's
  own studio rehearsal answers at the top level, with no result). A failed `do` call
  with no refusal body keeps the entry queued, pushes its next try one
  interval out so the next run offers the next due entry, and exits 1. Delivery is at-least-once,
  not exactly-once: a `do` call that times out, or a crash after the broker
  posts but before the entry is saved as sent, leaves the entry queued, so
  the next drain reposts it. `pause-status` prints the pause file; a corrupt
  one is renamed to `x-pause.json.bad` and the run exits 2, and the
  report says when the file could not be moved. A pause path or draft
  that is not a regular file is refused without blocking on it.
- Every result is appended to `events`: `posted`, `pitched`, `carried`, `expired` or
  `refused`. `stats --days 7` counts those events in the window, including
  `no_slot_refused` separately. `no_slot_lost` counts final expiry/refusal
  events after a no-slot carry, and `longest_ready_to_posted_seconds` is
  the longest completed wait. Legacy entries without events still load.

Exit codes: 0 on success, 1 on a usage error (unknown id, bad reason, bad
time) or a failed `do` call with no refusal body, 2 when the queue file
cannot be read, or the pause file was corrupt and was set aside.
"""
import contextlib
import datetime
import fcntl
import json
import math
import os
import re
import stat
import subprocess
import sys
import uuid

GAP_RETRY = datetime.timedelta(hours=6)
STALE_WINDOW = datetime.timedelta(hours=24)
PARK_AFTER_REFUSALS = 3
REASONS = ("gap", "cap", "voice", "x_paused", "other")
#: The drain (issue #1336): one run sends at most one post, through the
#: broker's own-post verb, the same one the mind uses (home/README.md).
X_POST_VERB = "post_x"
#: One drain interval: what an `x_paused` refusal without a usable next-try
#: time waits, so the drain never disagrees with the hand's 1-hour cap.
PAUSE_INTERVAL = datetime.timedelta(seconds=900)
#: How long a `$TEENY_CLI do` call may take before the drain gives up on it.
DO_TIMEOUT_SECS = 120
#: A hand refusal's `rule` to the queue reason `refused` records
#: (`daily_cap`, not `cap`, for the daily cap; an unknown rule is `other`).
HAND_REFUSAL_TO_QUEUE = {"gap": "gap", "daily_cap": "cap", "quote_cap": "cap", "voice": "voice"}
#: The broker's structured reason when it rejects the caller's
#: credentials (HTTP 401, bin/lib/broker.py). Matched on the reason
#: field itself, never on error prose: an authentication failure is
#: the drain's failure, not the draft's, so it defers instead of
#: counting toward parking the way a deliberate route refusal does.
AUTH_REFUSAL_REASONS = ("unauthorised",)
KINDS = ("release", "show", "news", "thought")
RESULTS = ("posted", "pitched", "carried", "expired", "refused")
ACTIVE_STATUSES = ("queued", "waiting")
_ASCII_POS_INT = re.compile(r"[0-9]+")
_ASCII_SIGNED_INT = re.compile(r"-?[0-9]+")


def parse_ascii_int(text, *, allow_negative=False):
    if not isinstance(text, str):
        return None
    pattern = _ASCII_SIGNED_INT if allow_negative else _ASCII_POS_INT
    if not pattern.fullmatch(text):
        return None
    try:
        return int(text)
    except ValueError:
        return None


def parse_time(text):
    """Parse an ISO 8601 time into an aware UTC datetime, or None."""
    if not isinstance(text, str):
        return None
    try:
        dt = datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        return dt.astimezone(datetime.timezone.utc)
    except (ValueError, OverflowError):
        return None


def fmt_time(dt):
    if dt is None:
        return None
    utc = dt.astimezone(datetime.timezone.utc)
    # strftime %Y does not zero-pad years below 1000 on every platform,
    # which would store a time parse_time cannot read back.
    return (f"{utc.year:04d}-{utc.month:02d}-{utc.day:02d}"
            f"T{utc.hour:02d}:{utc.minute:02d}:{utc.second:02d}Z")


def now_utc():
    return datetime.datetime.now(datetime.timezone.utc)


def next_utc_day(at):
    """The next daily-cap reset: midnight at the start of the next UTC day."""
    return (at + datetime.timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)


def default_queue_path():
    cli = os.environ.get("TEENY_CLI")
    if cli:
        base = os.path.normpath(os.path.join(os.path.dirname(cli), "..", "work"))
    else:
        base = "work"
    return os.path.join(base, "post-queue.jsonl")


def home_dir():
    """The mind's home: the folder above the broker client's `bin/`."""
    cli = os.environ.get("TEENY_CLI")
    if cli:
        return os.path.normpath(os.path.join(os.path.dirname(cli), ".."))
    return "."


def default_pause_path():
    return os.path.join(home_dir(), "work", "x-pause.json")


def pause_path(flags):
    return (flags.get("pause-file") or os.environ.get("POST_QUEUE_PAUSE_FILE")
            or default_pause_path())


def _bad_deadline(value):
    """Whether a pause deadline field is present but unusable as a time."""
    if value is None:
        return False
    try:
        return (isinstance(value, bool) or not isinstance(value, (int, float))
                or not math.isfinite(value))
    except OverflowError:
        # An int past float range (10**400) cannot be a real time.
        return True


PAUSE_MIRROR_READ_LIMIT = 4 * 1024 * 1024


def load_pause(path):
    """Read the pause file. Returns (data, corrupt): data is None when the
    file is missing, and corrupt is True when it is there but unreadable or
    the wrong shape, so the caller can set it aside. The file is opened
    without blocking and must be a regular file: a named pipe at the pause
    path would otherwise wait for a writer before any validation could
    run, and block the drain and pause-status alike.

    A record larger than the hand mirror's read limit
    (PAUSE_MIRROR_READ_LIMIT, the hands' READ_TEXT_LIMIT) is judged
    whole, never by a prefix: one that pauses is honoured as written,
    gap holds included, but one that says "not paused" is not trusted
    to clear a pause. Both writers publish compact records, so an
    oversized "not paused" is not a record either writer made — and
    while the hand's store holds an active credit deadline, trusting
    it would report no pause and dispatch into the refusal. It is set
    aside as corrupt instead: pause-status says so, and a drain that
    then dispatches is refused by the hand, whose refusal rewrites
    the file with the real deadline."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    except FileNotFoundError:
        return None, False
    except OSError:
        return None, True
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            return None, True
        with os.fdopen(fd, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except (OSError, ValueError, UnicodeDecodeError, RecursionError):
        # A pause file nested deeper than this interpreter can parse (json
        # recurses per level) is unreadable the same way one that is not
        # JSON is — the same defect class as thread-walk #975.
        return None, True
    if not isinstance(raw, dict) or not isinstance(raw.get("paused"), bool):
        return None, True
    if info.st_size > PAUSE_MIRROR_READ_LIMIT and not raw["paused"]:
        return None, True
    if raw["paused"]:
        if (_bad_deadline(raw.get("next_try"))
                or _bad_deadline(raw.get("credit_until"))
                or _bad_deadline(raw.get("gap_until"))
                or raw.get("hold_rule") not in (None, "x_paused", "gap")):
            return None, True
    return raw, False


def set_aside_pause(path):
    """Rename a corrupt pause file out of the way; False (logged) when it
    cannot be moved. Only a regular file is moved, never a directory."""
    if not os.path.isfile(path):
        return False
    try:
        os.replace(path, path + ".bad")
        return True
    except OSError as e:
        print(f"post-queue: cannot set aside corrupt pause file {path}: {e}", file=sys.stderr)
        return False


def write_pause(path, data):
    """Write the pause file by rename. Returns True, or False (logged) when
    it cannot be written: the caller still records the queue result."""
    parent = os.path.dirname(path)
    tmp = f"{path}.{os.getpid()}.tmp"
    try:
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(json.dumps(data, sort_keys=True) + "\n")
        os.replace(tmp, path)
        return True
    except (OSError, ValueError) as e:
        with contextlib.suppress(OSError, ValueError):
            os.unlink(tmp)
        print(f"post-queue: cannot write pause file {path}: {e}", file=sys.stderr)
        return False


@contextlib.contextmanager
def pause_locked(path):
    """Hold the pause file's lock for one read-check-write. The hand
    takes the same lock file when it mirrors its credit pause
    (teeny_hands.mind_home.locked), so a check and the write that
    follows it are one step against the hand's publishes too: neither
    writer can clear a pause the other wrote between its check and its
    write. A lock that cannot be taken is logged and the block goes on
    unlocked — the pause write stays best-effort, as it was."""
    fd = None
    try:
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        fd = os.open(path + ".lock", os.O_CREAT | os.O_RDWR, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX)
    except (OSError, ValueError) as e:
        print(f"post-queue: cannot lock pause file {path}: {e}; going on unlocked",
              file=sys.stderr)
        if fd is not None:
            os.close(fd)
            fd = None
    try:
        yield
    finally:
        if fd is not None:
            os.close(fd)


def pause_deadlines(data):
    """(credit_until, gap_until, indefinite, hold_rule) a pause record
    carries. A record written before the two deadlines were kept apart
    holds one `next_try` under its rule; that deadline is the one it
    names. A paused record with no deadline at all pauses
    indefinitely. A deadline-free hold standing beside a deadline
    keeps its rule in `hold_rule`, so publishing the deadline does not
    drop the hold: it governs again once the deadline passes."""
    if not data or not data.get("paused"):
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
    if hold in ("x_paused", "gap"):
        return credit, gap, True, hold
    return credit, gap, False, None


def pause_record(credit_until, gap_until, at, source=None, indefinite=False,
                 indefinite_rule=None):
    """The pause record both writers keep: the two deadlines, and the
    governing pause derived from them for readers that only look at
    `rule` and `next_try` (the mind). Credit governs while it stands —
    its deadline is when the probe is due — and the gap governs staged
    posts after credit recovers, so a credit pause that starts during a
    gap keeps the gap's deadline instead of replacing it. A
    deadline-free hold keeps the rule it already carried: rewriting it
    with no rule would turn a named gap hold into an anonymous pause
    the drain reports as `x_paused`. A hold standing beside a deadline
    is stored in `hold_rule`, apart from the governing `rule`: credit
    governs while it stands, and the hold governs again once the
    deadline passes, so a 402 publishing its deadline over a
    deadline-free gap hold does not end the hold."""
    if credit_until is not None:
        rule, next_try = "x_paused", credit_until
    elif gap_until is not None:
        rule, next_try = "gap", gap_until
    elif indefinite and indefinite_rule in ("x_paused", "gap"):
        rule, next_try = indefinite_rule, None
    else:
        rule, next_try = None, None
    return {"paused": bool(indefinite or credit_until is not None or gap_until is not None),
            "next_try": next_try, "seen_at": at.timestamp(), "rule": rule,
            "source": source if rule is not None else None,
            "credit_until": credit_until, "gap_until": gap_until,
            "hold_rule": indefinite_rule if indefinite and indefinite_rule in ("x_paused", "gap") else None}


def pause_state(data, at):
    """(active, next_try, rule): the pause governing at `at`, derived
    from the record's two deadlines. Credit governs until its deadline
    (the probe is due then), the gap governs staged posts after it,
    and a deadline-free paused record governs indefinitely."""
    credit, gap, indefinite, hold_rule = pause_deadlines(data)
    now = at.timestamp()
    if credit is not None and credit > now:
        return True, credit, "x_paused"
    if gap is not None and gap > now:
        return True, gap, "gap"
    if indefinite:
        return True, None, hold_rule or (data.get("rule") if data else None)
    return False, None, None


def pause_active(data, at):
    """Whether the pause file says X is paused now."""
    return pause_state(data, at)[0]


def refresh_pause(pause_file, at):
    """Re-read the pause file under its lock at the start of a drain:
    a record that is still corrupt is set aside, a lapsed one is
    rewritten cleared (or with the deadline that still governs), and
    an active one is returned as read. Returns (pause, corrupt). The
    re-read is what makes a pause published while the drain waited
    for the queue lock govern this run, whatever the first read saw."""
    with pause_locked(pause_file):
        data, corrupt = load_pause(pause_file)
        if corrupt:
            set_aside_pause(pause_file)
            return None, True
        if data is None:
            return None, False
        credit, gap, indefinite, hold_rule = pause_deadlines(data)
        now = at.timestamp()
        live_credit = credit if credit is not None and credit > now else None
        live_gap = gap if gap is not None and gap > now else None
        settled = pause_record(live_credit, live_gap, at,
                               data.get("source"), indefinite, hold_rule)
        # Rewrite only when a deadline or the governing fields changed:
        # seen_at alone is not a change worth a write (a rehearsal run
        # must leave the file byte for byte as it found it).
        unchanged = all(settled[key] == data.get(key) for key in settled if key != "seen_at")
        if not unchanged:
            if write_pause(pause_file, settled):
                return settled, False
            return data, False
        return data, False


def settle_pause_after_send(pause_file, at):
    """After a post went out: keep a fresh pause the hand mirrored
    during the send, else write the cleared record. Returns
    (written, pause, corrupt): the record now governing, so the run
    reports the pause it preserved instead of claiming none."""
    with pause_locked(pause_file):
        data, corrupt = load_pause(pause_file)
        if corrupt:
            set_aside_pause(pause_file)
            data = None
        if pause_active(data, at):
            return True, data, corrupt
        credit, gap, indefinite, hold_rule = pause_deadlines(data)
        record = pause_record(credit, gap, at,
                              data.get("source") if indefinite and data else None,
                              indefinite, hold_rule)
        return write_pause(pause_file, record), record, corrupt


def record_refusal_pause(pause_file, rule, next_try, source, at):
    """Write a refusal's pause under the pause lock, keeping the other
    deadline: an x_paused refusal sets the credit deadline (never
    shortening one already recorded), a gap refusal sets the gap
    deadline. Returns (written, pause, corrupt)."""
    with pause_locked(pause_file):
        data, corrupt = load_pause(pause_file)
        if corrupt:
            set_aside_pause(pause_file)
            data = None
        credit, gap, indefinite, hold_rule = pause_deadlines(data)
        if rule == "x_paused":
            credit = max(next_try, credit) if credit is not None else next_try
            governing_source = source
        else:
            gap = max(next_try, gap) if gap is not None else next_try
            governing_source = source
            if credit is not None and credit > at.timestamp():
                governing_source = (data.get("source") if data else None) or "hand"
        record = pause_record(credit, gap, at, governing_source, indefinite,
                              hold_rule)
        return write_pause(pause_file, record), record, corrupt


def pause_next_try(detail, at):
    """The pause's next try from a refusal body: the body's next-try time
    when it carries one in the future, else one drain interval out."""
    raw = None
    if isinstance(detail, dict):
        raw = detail.get("next_at", detail.get("next_try"))
    when = None
    if isinstance(raw, str):
        when = parse_time(raw)
    elif isinstance(raw, (int, float)) and not isinstance(raw, bool):
        try:
            if math.isfinite(raw):
                when = datetime.datetime.fromtimestamp(raw, tz=datetime.timezone.utc)
        except (OverflowError, OSError, ValueError):
            # An int past float range (10**400) is no usable time: fall
            # through to one interval out. isfinite itself raises
            # OverflowError on such an int, so it sits inside the try.
            when = None
    if when is not None and when > at:
        return when.timestamp(), "refusal"
    try:
        fallback = (at + PAUSE_INTERVAL).timestamp()
    except OverflowError:
        fallback = datetime.datetime.max.replace(tzinfo=datetime.timezone.utc).timestamp()
    return fallback, "interval"


def _unique_object(pairs):
    """A JSON object that names a key twice has no one meaning: keeping
    the last would silently drop the first value with no sign it was
    there. A torn queue line naming `status` twice could close an entry its first status left queued."""
    out = dict(pairs)
    if len(out) != len(pairs):
        raise ValueError("a key appears twice")
    return out


def _loads(text):
    return json.loads(text, object_pairs_hook=_unique_object)


def _is_entry(row):
    """A queue row the commands can run without crashing: an object whose
    typed fields have the types the tool itself writes. A hand edit, a
    corrupt write or an old row with a mistyped field fails this, so the
    load below reports it instead of a command crashing on it later."""
    if not isinstance(row, dict):
        return False
    # Every entry the tool writes carries an id, and refused/sent name
    # an entry by it: a row with no id (or an empty one) could be handed
    # out by next and then never closed or refused, and would block
    # re-adding its ref as already queued. It is unreadable, like any
    # other row the commands cannot run safely.
    if not isinstance(row.get("id"), str) or not row["id"]:
        return False
    for key in ("ref", "kind", "status"):
        if key in row and not isinstance(row[key], str):
            return False
    for key in ("added", "ready", "expires", "next_try"):
        if key in row and row[key] is not None and not isinstance(row[key], str):
            return False
    for key in ("priority", "refusal_count"):
        if key in row and (not isinstance(row[key], int)
                           or isinstance(row[key], bool)):
            return False
    for key in ("events", "refusals"):
        if key in row and (not isinstance(row[key], list)
                           or any(not isinstance(item, dict)
                                  for item in row[key])):
            return False
    return True


def load_queue(path):
    """Read the queue file. Returns a list of entries; a missing file is empty."""
    try:
        if not os.path.exists(path):
            return []
        with open(path, "r", encoding="utf-8") as f:
            lines = f.read().splitlines()
    except (OSError, UnicodeDecodeError, ValueError) as e:
        print(f"post-queue: cannot read {path}: {e}", file=sys.stderr)
        raise SystemExit(2)
    entries = []
    seen_ids = set()
    for line in lines:
        if not line.strip():
            continue
        try:
            row = _loads(line)
        except (ValueError, RecursionError):
            # A line nested deeper than this interpreter can parse (json
            # recurses per level) or carrying an integer past int_max_str_digits
            # is unreadable the same way a line that is not JSON is — the same
            # defect class as thread-walk #975.
            print(f"post-queue: unreadable line in {path}: {line[:80]!r}", file=sys.stderr)
            raise SystemExit(2)
        if not _is_entry(row):
            print(f"post-queue: unreadable line in {path}: {line[:80]!r}", file=sys.stderr)
            raise SystemExit(2)
        # An id names one entry: refused/sent act on the first match, so
        # two entries sharing an id would close or refuse whichever came
        # first, not the one named. That queue is unreadable, not a
        # queue with a spare entry.
        if row.get("id") is not None:
            if row["id"] in seen_ids:
                print(f"post-queue: unreadable line in {path}: {line[:80]!r}", file=sys.stderr)
                raise SystemExit(2)
            seen_ids.add(row["id"])
        entries.append(row)
    return entries


def save_queue(path, entries):
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = f"{path}.{os.getpid()}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            for entry in entries:
                f.write(json.dumps(entry, sort_keys=True) + "\n")
        os.replace(tmp, path)
    except (OSError, ValueError) as e:
        with contextlib.suppress(OSError, ValueError):
            os.unlink(tmp)
        print(f"post-queue: cannot write {path}: {e}", file=sys.stderr)
        raise SystemExit(2)


@contextlib.contextmanager
def locked(path):
    """Hold an exclusive lock for one read-change-write, so two runs at once
    cannot lose each other's entry."""
    parent = os.path.dirname(path)
    try:
        if parent:
            os.makedirs(parent, exist_ok=True)
        fd = os.open(path + ".lock", os.O_CREAT | os.O_RDWR, 0o600)
    except (OSError, ValueError) as e:
        print(f"post-queue: cannot lock {path}: {e}", file=sys.stderr)
        raise SystemExit(2)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def record_result(entry, result, at, reason=None):
    """Append one immutable outcome; stats reads these events, not statuses."""
    event = {"result": result, "at": fmt_time(at)}
    if reason is not None:
        event["reason"] = reason
    entry.setdefault("events", []).append(event)


def close_expired(entries, at):
    """Expire active entries whose expiry has passed; True if any changed."""
    changed = False
    for e in entries:
        expires = parse_time(e.get("expires"))
        if e.get("status") in ACTIVE_STATUSES and expires is not None and expires <= at:
            e["status"] = "expired"
            e["next_try"] = None
            record_result(e, "expired", at)
            changed = True
    return changed


def apply_refusal(entry, reason, at):
    """Record one refusal on an entry, the way `refused` does: the retry
    time for a gap or cap, the carried/waiting state for a cap, needs-rewrite
    for voice, and parking after three non-cap refusals. An `x_paused`
    refusal waits like a cap, one drain interval out, because a credit
    outage is not the post's fault: it never counts toward parking. Raises
    OverflowError when the retry time is out of range, before anything is
    changed."""
    retry_at = None
    if reason in ("cap", "gap"):
        retry_at = next_utc_day(at) if reason == "cap" else at + GAP_RETRY
    elif reason == "x_paused":
        retry_at = at + PAUSE_INTERVAL
    entry.setdefault("refusals", []).append({"reason": reason, "at": fmt_time(at)})
    entry["refusal_count"] = len(entry["refusals"])
    if reason == "cap":
        entry["status"] = "waiting"
        entry["next_try"] = fmt_time(retry_at)
        record_result(entry, "carried", at, "no-slot")
    elif reason == "x_paused":
        entry["status"] = "waiting"
        entry["next_try"] = fmt_time(retry_at)
        record_result(entry, "refused", at, reason)
    else:
        record_result(entry, "refused", at, reason)
        if reason == "gap":
            entry["next_try"] = fmt_time(retry_at)
        elif reason == "voice":
            entry["status"] = "needs-rewrite"
            entry["next_try"] = None
    non_cap = sum(1 for r in entry["refusals"]
                  if r.get("reason") not in ("cap", "x_paused"))
    if non_cap >= PARK_AFTER_REFUSALS and entry["status"] in ACTIVE_STATUSES:
        entry["status"] = "parked"
        entry["next_try"] = None


def defer_entry(entry, at):
    """Push an entry's next try one drain interval out, so the next run
    offers the next due entry instead of retrying the same stuck one. The
    entry stays queued: the failure is the drain's, not the post's."""
    try:
        entry["next_try"] = fmt_time(at + PAUSE_INTERVAL)
    except OverflowError:
        pass


def mark_sent(entry, at):
    """Close an entry as sent, the way `sent` does."""
    entry["status"] = "sent"
    entry["next_try"] = None
    record_result(entry, "posted", at)


def mark_pitched(entry, at, filed):
    """Close an entry as pitched, the way `sent` does: the broker filed
    the post's words as a studio pitch instead of posting them, so the
    drain's job for this entry is done — the studio decides at its next
    slot whether anything comes of it. The entry is closed, never
    retried, and the filed answer (a first filing, or one already filed)
    is kept as the event's reason."""
    entry["status"] = "pitched"
    entry["next_try"] = None
    record_result(entry, "pitched", at, filed)


def due_entry(entries, at):
    """The one entry `next` would return, or None."""
    due = [e for e in entries if is_due(e, at)]
    due.sort(key=lambda e: next_score(e, at))
    return due[0] if due else None


def active_left(entries):
    return sum(1 for e in entries if e.get("status") in ACTIVE_STATUSES)


def split_flags(argv):
    """Split --flag value pairs out of argv; the rest are positionals.

    A flag given twice raises ValueError: keeping only the last value
    would silently discard the first, so `--reason voice --reason gap`
    recorded a refusal nobody asked for."""
    flags = {}
    positional = []
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg in ("--queue", "--now", "--reason", "--since", "--days",
                   "--kind", "--ready", "--expires", "--pause-file") and i + 1 < len(argv):
            if arg[2:] in flags:
                raise ValueError(f"{arg} given twice")
            flags[arg[2:]] = argv[i + 1]
            i += 2
        else:
            positional.append(arg)
            i += 1
    return flags, positional


def fail(message):
    print(f"post-queue: {message}", file=sys.stderr)
    return 1


def new_entry(ref, priority, expires, at, kind="thought", ready=None, taken=()):
    # Eight hex digits collide sooner than they look, and an id that
    # names two entries makes refused/sent act on the first of them.
    entry_id = uuid.uuid4().hex[:8]
    while entry_id in taken:
        entry_id = uuid.uuid4().hex[:8]
    return {
        "id": entry_id,
        "ref": ref,
        "kind": kind,
        "priority": priority,
        "added": fmt_time(at),
        "ready": fmt_time(ready or at),
        "expires": fmt_time(expires),
        "status": "queued",
        "next_try": None,
        "refusals": [],
        "refusal_count": 0,
        "events": [],
    }


def is_due(entry, at):
    if entry.get("status") not in ACTIVE_STATUSES:
        return False
    expires = parse_time(entry.get("expires"))
    if expires is not None and expires <= at:
        return False
    ready = parse_time(entry.get("ready") or entry.get("added"))
    if ready is not None and ready > at:
        return False
    next_try = parse_time(entry.get("next_try"))
    if next_try is not None and next_try > at:
        return False
    return True


def next_score(entry, at):
    """Releases, then entries stale within 24h, then oldest; legacy priority
    remains the final tie-breaker so old queue files and commands still work."""
    expires = parse_time(entry.get("expires"))
    stale = expires is not None and expires - at <= STALE_WINDOW
    return (
        0 if entry.get("kind", "thought") == "release" else 1,
        0 if stale else 1,
        fmt_time(expires) if stale else "",
        (ready_dt.isoformat(timespec="microseconds") if (ready_dt := parse_time(entry.get("ready") or entry.get("added"))) else ""),
        -int(entry.get("priority", 0)),
        entry.get("id", ""),
    )


def cmd_add(flags, pos, at):
    if not pos:
        return fail("usage: add <ref> [priority] [expiry] [--kind KIND] [--ready TIME]")
    ref = pos[0]
    priority = parse_ascii_int(pos[1], allow_negative=True) if len(pos) > 1 else 0
    if priority is None:
        return fail(f"priority must be an integer, got {pos[1]!r}")
    kind = flags.get("kind", "thought")
    if kind not in KINDS:
        return fail(f"kind must be one of {', '.join(KINDS)}, got {kind!r}")
    if "expires" in flags and len(pos) > 2:
        return fail("give expiry either positionally or with --expires, not both")
    expiry_text = flags["expires"] if "expires" in flags else (pos[2] if len(pos) > 2 else None)
    expires = parse_time(expiry_text)
    if expiry_text is not None and expires is None:
        return fail(f"expiry must be an ISO 8601 time, got {expiry_text!r}")
    ready = parse_time(flags["ready"]) if "ready" in flags else at
    if ready is None:
        return fail(f"ready must be an ISO 8601 time, got {flags['ready']!r}")
    if expires is not None:
        # Due means ready has passed and expiry has not: an expiry at or
        # before now, or at or before the ready time, can never be due,
        # so queueing it would only report success for a post that is
        # already lost. Refuse it where the times are named. The queue
        # stores whole seconds (fmt_time), so compare the stored times:
        # ready .100 and expiry .900 in the same second store as one
        # instant, which is likewise never due.
        stored_expires = parse_time(fmt_time(expires))
        if stored_expires <= parse_time(fmt_time(at)) or stored_expires <= parse_time(fmt_time(ready)):
            return fail("expiry must be after now and after the ready time")
    path = flags.get("queue") or os.environ.get("POST_QUEUE_FILE") or default_queue_path()
    entries = load_queue(path)
    expired_changed = close_expired(entries, at)
    for entry in entries:
        if entry.get("ref") == ref and entry.get("status") in ACTIVE_STATUSES:
            if expired_changed:
                save_queue(path, entries)
            print(json.dumps({"already_queued": True, "entry": entry}, sort_keys=True))
            return 0
    entry = new_entry(ref, priority, expires, at, kind, ready,
                      taken={e.get("id") for e in entries})
    entries.append(entry)
    save_queue(path, entries)
    print(json.dumps({"already_queued": False, "entry": entry}, sort_keys=True))
    return 0


def cmd_next(flags, pos, at):
    if pos and "now" in flags:
        return fail("give the time either positionally or with --now, not both")
    when = at
    if pos:
        when = parse_time(pos[0])
        if when is None:
            return fail(f"bad time {pos[0]!r}")
    path = flags.get("queue") or os.environ.get("POST_QUEUE_FILE") or default_queue_path()
    entries = load_queue(path)
    if close_expired(entries, when):
        save_queue(path, entries)
    due = due_entry(entries, when)
    future = []
    for e in entries:
        if e.get("status") not in ACTIVE_STATUSES:
            continue
        expires = parse_time(e.get("expires"))
        if expires is not None and expires <= when:
            continue
        ready = parse_time(e.get("ready") or e.get("added"))
        retry = parse_time(e.get("next_try"))
        available = max(t for t in (ready, retry) if t is not None) if ready or retry else None
        if available is not None and available > when:
            if expires is None or available < expires:
                future.append(available)
    look_again = fmt_time(min(future)) if future else None
    print(json.dumps({"entry": due, "look_again_at": look_again}, sort_keys=True))
    return 0


def cmd_refused(flags, pos, at):
    if not pos:
        return fail("usage: refused <id> [--reason gap|cap|voice|x_paused|other]")
    entry_id = pos[0]
    if "reason" in flags and len(pos) > 1:
        return fail("give the reason either positionally or with --reason, not both")
    reason = flags.get("reason") or (pos[1] if len(pos) > 1 else None)
    if reason not in REASONS:
        return fail(f"reason must be one of {', '.join(REASONS)}, got {reason!r}")
    path = flags.get("queue") or os.environ.get("POST_QUEUE_FILE") or default_queue_path()
    entries = load_queue(path)
    entry = next((e for e in entries if e.get("id") == entry_id), None)
    if entry is None:
        return fail(f"no entry with id {entry_id!r}")
    if entry.get("status") not in ACTIVE_STATUSES:
        return fail(f"entry {entry_id!r} is {entry.get('status')}, not active")
    close_expired(entries, at)
    if entry.get("status") == "expired":
        save_queue(path, entries)
        return fail(f"entry {entry_id!r} expired before the refusal was recorded")
    try:
        apply_refusal(entry, reason, at)
    except OverflowError:
        return fail(f"retry time for {reason!r} is out of range")
    save_queue(path, entries)
    print(json.dumps({"entry": entry}, sort_keys=True))
    return 0


def cmd_sent(flags, pos, at):
    if not pos:
        return fail("usage: sent <id>")
    entry_id = pos[0]
    path = flags.get("queue") or os.environ.get("POST_QUEUE_FILE") or default_queue_path()
    entries = load_queue(path)
    entry = next((e for e in entries if e.get("id") == entry_id), None)
    if entry is None:
        return fail(f"no entry with id {entry_id!r}")
    # `sent` acknowledges a post that already went out, so it is recorded even
    # when the entry expired meanwhile; expiry only limits what `next` returns.
    if entry.get("status") not in ACTIVE_STATUSES + ("expired",):
        return fail(f"entry {entry_id!r} is {entry.get('status')}, not active")
    mark_sent(entry, at)
    save_queue(path, entries)
    print(json.dumps({"entry": entry}, sort_keys=True))
    return 0


def cmd_stats(flags, pos, at):
    if "since" in flags and pos:
        return fail("give the time either positionally or with --since, not both")
    since_text = flags["since"] if "since" in flags else (pos[0] if pos else None)
    if since_text is not None and "days" in flags:
        return fail("give --since or --days, not both")
    since = parse_time(since_text)
    if since_text is not None and since is None:
        return fail(f"bad time {since_text!r}")
    days = None
    if "days" in flags:
        days = parse_ascii_int(flags["days"])
        if days is None or days < 1:
            return fail(f"days must be a positive integer, got {flags['days']!r}")
        try:
            since = at - datetime.timedelta(days=days)
        except OverflowError:
            return fail(f"days must be a positive integer, got {flags['days']!r}")
    path = flags.get("queue") or os.environ.get("POST_QUEUE_FILE") or default_queue_path()
    entries = load_queue(path)
    if since is not None and days is None:
        entries = [e for e in entries if (parse_time(e.get("added")) or since) >= since]
    counts = {
        "total": len(entries),
        "queued": 0,
        "waiting": 0,
        "needs_rewrite": 0,
        "parked": 0,
        "expired": 0,
        "sent": 0,
        "pitched": 0,
        "more_than_two_refusals": 0,
        "no_slot_refused": 0,
    }
    if days is not None:
        counts.update({"posted": 0, "pitched": 0, "carried": 0, "expired": 0,
                       "refused": 0, "no_slot_lost": 0,
                       "longest_ready_to_posted_seconds": 0, "by_day": {}})
    for e in entries:
        status = str(e.get("status")).replace("-", "_")
        if status in counts and (days is None or status not in RESULTS):
            counts[status] += 1
        if int(e.get("refusal_count", 0)) > 2:
            counts["more_than_two_refusals"] += 1
        events = e.get("events", [])
        carried_before = False
        for index, event in enumerate(events):
            was_carried = carried_before
            if event.get("result") == "carried" and event.get("reason") == "no-slot":
                carried_before = True
            when = parse_time(event.get("at"))
            if since is not None and (when is None or when < since or (
                    days is not None and when > at)):
                continue
            result = event.get("result")
            if result in RESULTS and days is not None:
                counts[result] += 1
                day = counts["by_day"].setdefault(
                    fmt_time(when)[:10], dict.fromkeys(RESULTS, 0))
                day[result] += 1
                # A loss is the entry's final event, after a no-slot carry:
                # expiry, or a refusal that left it parked or needing a rewrite.
                # A retryable refusal that later posts is not a lost post.
                final = index == len(events) - 1
                if (was_carried and final and (result == "expired" or (
                        result == "refused"
                        and e.get("status") in ("parked", "needs-rewrite")))):
                    counts["no_slot_lost"] += 1
            if result == "carried" and event.get("reason") == "no-slot":
                counts["no_slot_refused"] += 1
            if result == "posted" and days is not None and when is not None:
                ready = parse_time(e.get("ready") or e.get("added"))
                if ready is not None:
                    wait = max(0, int((when - ready).total_seconds()))
                    counts["longest_ready_to_posted_seconds"] = max(
                        counts["longest_ready_to_posted_seconds"], wait)
    print(json.dumps(counts, sort_keys=True))
    return 0


def read_draft(ref):
    """The staged post's text: the file the ref names in the mind's home.
    Returns (text, error); a ref that is not a plain path under the home is
    an error, never a read outside it."""
    if not ref or "\x00" in ref or os.path.isabs(ref) or ".." in ref.split("/"):
        # A NUL passes the plain-path checks above but realpath raises
        # ValueError on it: rejected here, it stays a draft-read error
        # the drain defers, not an exception that escapes the run and
        # leaves the same entry to be selected again.
        return None, f"draft ref {ref!r} is not a plain path under the home"
    home = os.path.realpath(home_dir())
    try:
        path = os.path.realpath(os.path.join(home, ref))
    except ValueError:
        return None, f"draft ref {ref!r} is not a plain path under the home"
    try:
        inside = os.path.commonpath([home, path]) == home
    except ValueError:
        inside = False
    if not inside:
        return None, f"draft ref {ref!r} is not a plain path under the home"
    try:
        # Opened without blocking and checked regular before reading: a
        # named pipe at the ref would otherwise wait for a writer while
        # the drain holds the queue lock, and every other queue command
        # would wait behind it.
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    except OSError as e:
        return None, f"cannot read draft {ref!r}: {e}"
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            os.close(fd)
            return None, f"draft {ref!r} is not a regular file"
        with os.fdopen(fd, "r", encoding="utf-8") as f:
            text = f.read().strip()
    except (OSError, UnicodeDecodeError) as e:
        return None, f"cannot read draft {ref!r}: {e}"
    if not text:
        return None, f"draft {ref!r} is empty"
    return text, None


def call_broker(cli, text):
    """One `$TEENY_CLI do` for an X post. Returns (kind, detail): "ok" when a
    post went out, "filed" when the broker filed the post's words as a
    studio pitch instead of posting them (the filed answer, `studio_pitch`
    or `studio_pitch_already_filed`), "rehearsed" when the broker only
    rehearsed it — a dry run, in the answer or its result, so nothing was
    sent or filed — "refused" when a rule said no, "failed" when the call
    itself did not answer."""
    payload = {"do": X_POST_VERB, "text": text}
    try:
        proc = subprocess.run([cli, "do", json.dumps(payload)],
                              stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, timeout=DO_TIMEOUT_SECS)
    except (OSError, subprocess.TimeoutExpired) as e:
        return "failed", f"{type(e).__name__}: {e}"
    try:
        answer = json.loads(proc.stdout)
    except ValueError:
        return "failed", f"the broker printed no JSON (exit {proc.returncode})"
    if not isinstance(answer, dict):
        return "failed", "the broker printed JSON that is not an object"
    result = answer.get("result")
    if answer.get("status") == "ok":
        if "filed" in answer:
            return "filed", answer["filed"]
        # A rehearsal is recognised before any result is required: the
        # broker rehearses a studio pitch itself (the stimuli hand has
        # no dry run of its own) and answers at the top level — status
        # ok, dry_run, would_file, and no result at all.
        if answer.get("dry_run") or (isinstance(result, dict) and result.get("dry_run")):
            would = answer.get("would_file")
            return "rehearsed", f"would file {would}" if would else "would post"
        if isinstance(result, dict):
            return "ok", result
        return "failed", "the broker answered 'ok' with no usable result"
    if answer.get("status") == "refused":
        if isinstance(result, dict):
            return "refused", result
        # A refusal the broker made before any hand ran (the studio
        # off, no such verb) carries its reason at the top level and
        # no result: it is still a refusal, recorded as `other`, not
        # a transport failure to defer past.
        reason = answer.get("reason")
        if isinstance(reason, str) and reason:
            return "refused", {"reason": reason}
        return "failed", "the broker answered 'refused' with no usable result"
    return "failed", f"the broker answered {answer.get('status')!r} with no usable result"


def cmd_drain(flags, pos, at):
    """Send at most one due post, honouring the X credit pause (issue #1336)."""
    # The lock lives in the working folder (the tool's own folder under
    # bin/box). Taken non-blocking and first, so a second drain exits at
    # once instead of queuing behind the first on the queue lock.
    lock_path = (os.environ.get("POST_QUEUE_DRAIN_LOCK")
                 or os.path.join(os.getcwd(), "drain.lock"))
    try:
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    except (OSError, ValueError) as e:
        print(f"post-queue: cannot lock drain: {e}", file=sys.stderr)
        return 1
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        print(json.dumps({"ok": True, "skipped": "locked"}, sort_keys=True))
        return 0
    except OSError as e:
        os.close(fd)
        print(f"post-queue: cannot lock drain: {e}", file=sys.stderr)
        return 1
    try:
        return _drain(flags, at)
    finally:
        os.close(fd)


def _drain(flags, at):
    queue_path = flags.get("queue") or os.environ.get("POST_QUEUE_FILE") or default_queue_path()
    pause_file = pause_path(flags)
    corrupt = False
    # The queue lock and the pause lock are `<path>.lock` files: when
    # --queue and --pause-file resolve to the same file they are one
    # lock, and the drain would wait on its own queue lock forever
    # (a direct invocation has no watchdog to stop it). Refused
    # before either lock is taken; distinct overrides still work.
    try:
        same_lock = os.path.realpath(queue_path) == os.path.realpath(pause_file)
    except ValueError:
        same_lock = False
    if same_lock:
        return fail("--queue and --pause-file name the same file, so the drain "
                    "would wait on its own lock")

    def done(code):
        return 2 if corrupt else code

    with locked(queue_path):
        entries = load_queue(queue_path)
        changed = close_expired(entries, at)
        # The pause is re-read under its lock inside the queue lock, for
        # every starting state: a pause the hand mirrored while this run
        # waited for the queue lock governs the run, a lapsed one is
        # cleared, and a record still corrupt is set aside — never one
        # a writer has since replaced with a valid pause.
        pause, corrupt = refresh_pause(pause_file, at)
        active, next_try, rule = pause_state(pause, at)
        if active:
            if changed:
                save_queue(queue_path, entries)
            print(json.dumps({"ok": True, "sent": 0, "refused": None, "paused": True,
                              "next_try": next_try, "left": active_left(entries),
                              "skipped": rule or "x_paused"}, sort_keys=True))
            return done(0)
        entry = due_entry(entries, at)
        if entry is None:
            if changed:
                save_queue(queue_path, entries)
            print(json.dumps({"ok": True, "sent": 0, "refused": None, "paused": False,
                              "next_try": None, "left": active_left(entries)}, sort_keys=True))
            return done(0)
        text, err = read_draft(entry.get("ref") or "")
        if err is not None:
            print(f"post-queue: drain: {err}", file=sys.stderr)
            defer_entry(entry, at)
            save_queue(queue_path, entries)
            return done(1)
        cli = os.environ.get("TEENY_CLI")
        if not cli:
            print("post-queue: drain: TEENY_CLI is not set, so there is no broker to post through",
                  file=sys.stderr)
            if changed:
                save_queue(queue_path, entries)
            return done(1)
        # The pause is rechecked at dispatch, not only at selection: a
        # reply can publish a credit pause while the draft is being
        # read, and the hand refusing the post afterwards does not
        # undo the broker call. The pause lock is not held across the
        # call — the hand may need it to publish its own pause.
        pause, recheck_corrupt = refresh_pause(pause_file, at)
        corrupt = corrupt or recheck_corrupt
        active, next_try, rule = pause_state(pause, at)
        if active:
            if changed:
                save_queue(queue_path, entries)
            print(json.dumps({"ok": True, "sent": 0, "refused": None, "paused": True,
                              "next_try": next_try, "left": active_left(entries),
                              "skipped": rule or "x_paused"}, sort_keys=True))
            return done(0)
        kind, detail = call_broker(cli, text)
        if kind == "ok":
            mark_sent(entry, at)
            save_queue(queue_path, entries)
            # A hand may have mirrored a fresh credit pause while the send
            # was in flight: keep it, and report it, instead of wiping it
            # with paused: false.
            written, settled, settled_corrupt = settle_pause_after_send(pause_file, at)
            corrupt = corrupt or settled_corrupt
            active, next_try, _rule = pause_state(settled, at)
            print(json.dumps({"ok": True, "sent": 1, "refused": None, "paused": active,
                              "next_try": next_try, "left": active_left(entries)}, sort_keys=True))
            return 1 if not written else done(0)
        if kind == "filed":
            # The broker filed the post's words as a studio pitch instead
            # of posting them: close the entry as pitched, so the drain
            # never offers it again and the job stays green. A pitch is
            # not a post, so it counts as sent: 0, and the pause file is
            # left alone — a pitch says nothing about whether X is
            # postable, and no pause was active or no do call would have
            # been made.
            mark_pitched(entry, at, detail)
            save_queue(queue_path, entries)
            print(json.dumps({"ok": True, "sent": 0, "pitched": 1, "filed": detail,
                              "refused": None, "paused": False, "next_try": None,
                              "left": active_left(entries)}, sort_keys=True))
            return done(0)
        if kind == "rehearsed":
            # A rehearsal sent and filed nothing: the entry stays queued
            # exactly as it was, for a live run to send — but it is not
            # a failure, so the run exits 0 instead of deferring the
            # entry and leaving an exit-1 note on every run.
            if changed:
                save_queue(queue_path, entries)
            print(json.dumps({"ok": True, "sent": 0, "refused": None, "paused": False,
                              "next_try": None, "left": active_left(entries),
                              "rehearsed": True}, sort_keys=True))
            return done(0)
        if kind == "refused":
            if isinstance(detail, dict) and (
                    detail.get("reason") in AUTH_REFUSAL_REASONS
                    or detail.get("rule") in AUTH_REFUSAL_REASONS):
                # The broker rejected its credentials: three runs with
                # mismatched credentials would park the draft as
                # `other`, and fixing the credentials would not make
                # it eligible again. Kept on the failure path instead:
                # deferred, never counted against the post.
                print("post-queue: drain: the broker refused its credentials "
                      "(unauthorised); deferring the entry", file=sys.stderr)
                defer_entry(entry, at)
                save_queue(queue_path, entries)
                return done(1)
            rule = detail.get("rule") if isinstance(detail, dict) else None
            if rule in ("x_paused", "gap"):
                # A gap refusal is queue-wide, like a credit pause: the
                # slot opens at the refusal's next-try time, so the drain
                # waits there instead of handing the next due entry the
                # same refusal and parking it after three. The entry is
                # left queued, with no refusal recorded. The refusal sets
                # its own deadline and keeps the other one.
                next_try, source = pause_next_try(detail, at)
                if changed:
                    save_queue(queue_path, entries)
                written, record, record_corrupt = record_refusal_pause(
                    pause_file, rule, next_try, source, at)
                corrupt = corrupt or record_corrupt
                _active, governing_next_try, _rule = pause_state(record, at)
                print(json.dumps({"ok": True, "sent": 0, "refused": rule, "paused": True,
                                  "next_try": governing_next_try,
                                  "left": active_left(entries)}, sort_keys=True))
                return 1 if not written else done(0)
            reason = HAND_REFUSAL_TO_QUEUE.get(rule, "other")
            try:
                apply_refusal(entry, reason, at)
            except OverflowError:
                print(f"post-queue: drain: refusal {reason!r} retry time is out of range",
                      file=sys.stderr)
                return done(1)
            save_queue(queue_path, entries)
            print(json.dumps({"ok": True, "sent": 0, "refused": reason, "paused": False,
                              "next_try": None, "left": active_left(entries)}, sort_keys=True))
            return done(0)
        print(f"post-queue: drain: {detail}", file=sys.stderr)
        defer_entry(entry, at)
        save_queue(queue_path, entries)
        return done(1)


def cmd_pause_status(flags, pos, at):
    path = pause_path(flags)
    with pause_locked(path):
        data, corrupt = load_pause(path)
        if corrupt:
            # Only a record still corrupt under the lock is set aside,
            # and the report says whether the move actually happened:
            # a directory at the pause path cannot be moved, and
            # claiming it was would send the operator looking for a
            # .bad file that is not there.
            if set_aside_pause(path):
                print(f"post-queue: pause file {path} is corrupt; set aside as {path}.bad",
                      file=sys.stderr)
            else:
                print(f"post-queue: pause file {path} is corrupt and could not be "
                      f"set aside; left in place", file=sys.stderr)
            return 2
    if data is None:
        print(json.dumps(pause_record(None, None, at), sort_keys=True))
        return 0
    print(json.dumps(data, sort_keys=True))
    return 0


COMMANDS = {
    "add": cmd_add,
    "next": cmd_next,
    "refused": cmd_refused,
    "sent": cmd_sent,
    "stats": cmd_stats,
    "drain": cmd_drain,
    "pause-status": cmd_pause_status,
}


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    try:
        flags, pos = split_flags(argv)
    except ValueError as e:
        return fail(str(e))
    if not pos or pos[0] not in COMMANDS:
        print("usage: post-queue <add|next|refused|sent|stats|drain|pause-status> ...", file=sys.stderr)
        return 1
    command = pos[0]
    # A flag that belongs to another command is a mistyped command, not
    # a word to discard: `sent <id> --reason gap` used to close the
    # entry and `next --kind release` answered as if unfiltered.
    allowed = {"add": {"kind", "ready", "expires"}, "next": set(),
               "refused": {"reason"}, "sent": set(),
               "stats": {"since", "days"},
               "drain": {"pause-file"},
               "pause-status": {"pause-file"}}[command] | {"queue", "now"}
    for flag in flags:
        if flag not in allowed:
            return fail(f"--{flag} does not belong to {command}")
    # A word past the command's own arguments is a mistyped command,
    # not a word to discard: `sent <id> later` used to close the entry
    # and `add <ref> 0 <expiry> urgent` queued it, both looking like
    # they had done what was asked.
    most = {"add": 3, "next": 1, "refused": 2, "sent": 1, "stats": 1,
            "drain": 0, "pause-status": 0}[command]
    if len(pos) - 1 > most:
        return fail(f"{command} takes at most {most} argument(s), got {pos[most + 1]!r} extra")
    # A value named twice is refused before the queue lock is taken, so
    # the usage error creates neither the queue directory nor its lock
    # file (and an unwritable parent cannot mask it as exit 2).
    args = pos[1:]
    if command == "add" and "expires" in flags and len(args) > 2:
        return fail("give expiry either positionally or with --expires, not both")
    if command == "next" and args and "now" in flags:
        return fail("give the time either positionally or with --now, not both")
    if command == "refused" and "reason" in flags and len(args) > 1:
        return fail("give the reason either positionally or with --reason, not both")
    if command == "stats" and "since" in flags and args:
        return fail("give the time either positionally or with --since, not both")
    if command == "stats" and "days" in flags and ("since" in flags or args):
        return fail("give --since or --days, not both")
    at = parse_time(flags["now"]) if "now" in flags else None
    if "now" in flags and at is None:
        return fail(f"bad --now time {flags['now']!r}")
    if at is None:
        at = now_utc()
    if command in ("drain", "pause-status"):
        # These do not take the queue lock here: drain takes its own
        # non-blocking lock first, so a second drain exits at once instead
        # of waiting on the queue, and pause-status never touches the queue.
        return COMMANDS[command](flags, pos[1:], at)
    path = flags.get("queue") or os.environ.get("POST_QUEUE_FILE") or default_queue_path()
    with locked(path):
        return COMMANDS[command](flags, pos[1:], at)


if __name__ == "__main__":
    raise SystemExit(main())
