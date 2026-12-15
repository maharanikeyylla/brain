#!/usr/bin/env python3
"""x-silence: notice when nothing of mine has landed on X for 6 hours.

My X lane went dark for five days once and nothing of mine said so. The
credit-pause alarm I already had reads the pause row, and a lane can stay
dead between short pauses. This tool reads the outcome instead: what
`teeny pulse` says landed. A landed X post is a post or reply pulse
reports as made, which means it has an X id. Drafts, holds and refusals
do not count. I am silent when the newest landed post is more than 6
hours old, and one silence gets exactly one GitHub issue on
tiny-terminal/brain, titled `X silent since <last_landed_at>`, so a
person can act on it. When a landed post ends the silence, the issue
gets a comment with the silence's length and is closed.

    run.py check

Pulse counts what landed in a 7-day window and names a few example
rows with day-precision dates, but it carries no exact landed times
and no post ids, so I keep my own ledger, alarms.json in my working
folder (the folder bin/box runs me in; X_SILENCE_DIR overrides it for
tests). The ledger holds the landed count each run saw — in total,
per kind (posts, replies), and per named outcome bucket — how many
of those landings pulse cannot name yet (made, but neither drawn
people nor settled, so younger than the 6-hour settle window or a
reply whose parent pulse cannot see), a hash of each example row
pulse named, and the moment the last landing stands at. A landing
moves that moment when any count it must move grows: the total, the
unnamed count (a new landing the sliding window netted against an
old post ageing out), its own kind's made count (a reply landing as
a post ages out nets the total but not the kind), or a settling
bucket (drew_nobody, no_answer) while the unnamed count has not
fallen — settling alone drops unnamed by the same step, so a bucket
that grows with unnamed level means a new landing replaced the one
that settled. drew_people and answered_back grow on engagement and
answers alone, so they prove nothing. A landing also moves the
moment when an example row from a later day than the moment stands
on appears: pulse ranks its `best` examples by engagement and keeps
three, so a row can surface days after it landed when engagement
arrives, and discovery is not a landing. A row from a later day
proves a landing after the known one (bounded by its day's end:
late, never a false alarm); a same-day row proves only that
something landed that day, which the count signals cover when they
move. A landing netted in every count pulse carries — same kind,
same settling bucket, an old post ageing out in the same half
hour — and never reaching an example row can still be missed until
a named landing ends the silence; pulse gives me nothing finer to
read.

The first run only seeds the ledger and opens nothing: a seed read
from example days could predate a landing pulse counts but cannot
name yet, so when unnamed landings exist the seed is now, and the
seed run itself never opens an issue. The next run, 30 minutes
later, confirms the silence from the ledger before anything opens.

Each run writes state/home/work/x-silence.json, which my mind reads as
work/x-silence.json, and prints the same object:

    {"checked_at": "ISO-8601Z", "silent": true, "last_landed_at": ...,
     "silent_hours": 4.2, "silence_id": ..., "issue": 1234,
     "publication": "..."}

`publication` names that one state write uniquely, so a run that
waited on the lock can tell which completed check a completion
record belongs to even when two checks share a checked_at second.

The silence id is the last_landed_at the silence started from. The
issue is opened and closed through the broker's GitHub verbs
(`teeny gh open-issue` / `close-issue`), so the guard and the caps
hold it as they hold my mind. Only a broker answer with status ok
counts, and the issue number is read from its result; a refused or
dry-run answer leaves the silence alarm_pending (or the issue open)
for the next run to retry. The retry is not blind: an open can have
created the issue while its answer was lost, so before opening, the
open issues are searched for this silence's title (`X silent since
<id>`) and a match is adopted instead of duplicated; when the
search cannot be read, nothing opens that run. Closing is two calls, the length comment
first and the close after it, because the broker's close-issue posts
its comment before it closes: a close refused after the comment
landed would repost it on retry. The ledger records the comment and
the first landing that ended the silence, so a retry closes alone
and never stretches the silence with a later landing. The work file
is written before the ledger, and a run adopts the issue number its
predecessor recorded there before it processes ended silences, so
an open that succeeded while the ledger save failed is closed when
its silence ends, not orphaned. The adoption itself is saved before
ended silences are processed: if that save fails, the run stops
with the work file untouched, so the issue stays tracked for the
next run instead of being marked closed without being closed. A corrupt alarms.json (unreadable,
not UTF-8, or not the ledger's shape) is rebuilt with one line on
stderr and opens no issue that run; an open silence the work file
still names is recovered into the rebuilt ledger with the work
file's last landing kept as the baseline, so reseeding from pulse
cannot end the recovered silence by itself — only a landing on a
later day ends it that run. Closed entries older than 30 days are
dropped.

Exit codes: 0 checked (a second run waits out the in-flight check
under flock and answers with the state it wrote and the exit code
it finished with, writing nothing itself; a holder that died
without finishing leaves the waiter to check itself); 2 pulse unreadable, timed out after 30s or
not JSON, the work file could not be written, or an open issue the
work file names could not be recorded in the ledger — the work file
is then kept as the recovery record, with silent: null and the last
known landing kept; 1 usage.
No model, no key. It writes only in its working folder and
state/home/work/.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO = "tiny-terminal/brain"
SILENCE_AFTER = dt.timedelta(hours=6)
WINDOW_DAYS = 7
PULSE_TIMEOUT = 30
# The broker's issues listing is cached for ten minutes, so a
# listing fetched within this span after an open attempt can
# still predate that open: another open waits it out. A pending
# alarm retires as never-opened only after two absences this
# far apart, because the cache starts when a listing is
# written, not when the open was attempted.
OPEN_RETRY_AFTER = dt.timedelta(minutes=11)
KEEP_CLOSED = dt.timedelta(days=30)
DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
USAGE = "usage: run.py check"


def parse_time(value):
    if not isinstance(value, str):
        return None
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        # Conversion stays inside the boundary: a timestamp at
        # the edge of the calendar (0001-01-01T00:30+01:00)
        # parses but cannot convert to UTC, and recovery
        # records carrying one must be skipped, not abort
        # the check.
        return parsed.astimezone(dt.timezone.utc)
    except (ValueError, OverflowError):
        return None


def fmt_time(value):
    return value.astimezone(dt.timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def now():
    seam = parse_time(os.environ.get("X_SILENCE_NOW"))
    return seam if seam is not None else dt.datetime.now(dt.timezone.utc)


def new_publication():
    # A name no other state write shares: the process and the
    # nanosecond it wrote at. Two checks in the same formatted
    # second still publish under different names.
    return f"{os.getpid()}-{time.time_ns()}"


def own_dir():
    # bin/box runs this file from the checkout but makes the tool's
    # state folder the working folder (and HOME), and grants writes
    # only there and in the shared work folder. The ledger lives in
    # the working folder, never beside the source.
    configured = os.environ.get("X_SILENCE_DIR")
    return Path(configured) if configured else Path.cwd()


def work_file():
    configured = os.environ.get("X_SILENCE_WORK_FILE")
    if configured:
        return Path(configured)
    cli = os.environ.get("TEENY_CLI")
    base = Path(cli).parent / ".." / "work" if cli else Path("work")
    return base / "x-silence.json"


def cli_path():
    return os.environ.get("TEENY_CLI", "bin/teeny")


def pulse_timeout():
    raw = os.environ.get("X_SILENCE_PULSE_TIMEOUT", "")
    try:
        value = float(raw)
    except ValueError:
        return PULSE_TIMEOUT
    return value if 0 < value <= 300 else PULSE_TIMEOUT


class PulseUnreadable(Exception):
    pass


def _count(part, key, kind):
    value = part.get(key)
    if type(value) is not int or value < 0:
        raise PulseUnreadable(f"pulse x {kind} {key} is not a count")
    return value


def read_pulse():
    """What landed on X in the window.

    Returns (count, newest example day or None, identities, unnamed,
    kinds, buckets, settled_marks, best_marks, best_complete):
    count is None when pulse is readable but
    records no landed X post in its window at all; identities maps a
    hash of each example row pulse named to that row's day; unnamed
    counts the landings pulse made but cannot name yet (neither
    drawn people nor settled); kinds holds the made count per kind
    (posts, replies) and buckets the named count per outcome bucket,
    so a landing netted in the total — a reply landing as a post
    ages out of the window, a settling landing replacing one that
    left — still moves a count of its own. Anything else wrong with
    the read raises PulseUnreadable.
    """
    try:
        proc = subprocess.run([cli_path(), "pulse", json.dumps({"days": WINDOW_DAYS})],
                              capture_output=True, text=True, encoding="utf-8",
                              timeout=pulse_timeout())
    except subprocess.TimeoutExpired:
        raise PulseUnreadable(f"pulse timed out after {pulse_timeout():g}s") from None
    except UnicodeDecodeError:
        raise PulseUnreadable("pulse did not answer UTF-8 text") from None
    except OSError as exc:
        raise PulseUnreadable(f"could not run pulse: {exc}") from None
    try:
        answer = json.loads(proc.stdout)
    except (ValueError, RecursionError):
        raise PulseUnreadable("pulse did not answer JSON") from None
    if not isinstance(answer, dict) or answer.get("status") != "ok":
        raise PulseUnreadable("pulse refused")
    outcomes = answer.get("outcomes")
    section = outcomes.get("x") if isinstance(outcomes, dict) else None
    if section is None:
        return None, None, {}, 0, {}, {}, set(), set(), True, True
    if not isinstance(section, dict):
        raise PulseUnreadable("pulse x section is not an object")
    count = 0
    unnamed = 0
    days = []
    identities = {}
    settled_marks = set()
    best_marks = set()
    engaged_rows = {"posts": 0, "replies": 0}
    settled_rows = {"posts": 0, "replies": 0}
    kinds = {}
    buckets = {}
    named_keys = {"posts": ("drew_people", "drew_nobody"), "replies": ("answered_back", "no_answer")}
    for kind in ("posts", "replies"):
        part = section.get(kind)
        if not isinstance(part, dict):
            raise PulseUnreadable(f"pulse x {kind} section is not an object")
        made = _count(part, "made", kind)
        kinds[kind] = made
        named = 0
        for key in named_keys[kind]:
            buckets[key] = _count(part, key, kind)
            named += buckets[key]
        count += made
        unnamed += max(0, made - named)
        for key in ("best", "drew_nobody_examples", "answered_back_examples", "no_answer_examples"):
            rows = part.get(key)
            if not isinstance(rows, list):
                continue
            if key == "best":
                engaged_rows["posts"] += len(rows)
            elif key == "answered_back_examples":
                engaged_rows["replies"] += len(rows)
            elif key == "drew_nobody_examples":
                settled_rows["posts"] += len(rows)
            elif key == "no_answer_examples":
                settled_rows["replies"] += len(rows)
            for row in rows:
                if not isinstance(row, dict):
                    continue
                at = row.get("at")
                if not (isinstance(at, str) and DAY.fullmatch(at)):
                    continue
                try:
                    day = dt.date.fromisoformat(at)
                except ValueError:
                    continue
                days.append(day)
                text = row.get("text")
                if isinstance(text, str):
                    mark = hashlib.sha256(f"{kind}|{at}|{text}".encode("utf-8")).hexdigest()[:16]
                    identities[mark] = day
                    if key in ("drew_nobody_examples", "no_answer_examples"):
                        settled_marks.add(mark)
                    if key in ("best", "answered_back_examples"):
                        best_marks.add(mark)
    # Pulse caps its example rows (three `best`), so an engaged
    # post can stand in the drew_people bucket without ever being
    # named. The engaged buckets are fully named only while every
    # engaged landing fits in the rows pulse returned; that is
    # what lets a newly named settled post prove it was unnamed
    # rather than an engaged post the cap had hidden. The settled
    # example rows are capped the same way, so a settled post can
    # likewise stand in drew_nobody unnamed and surface later
    # with an identity never seen; the settled buckets are fully
    # named only while every settled landing fits in the rows
    # pulse returned.
    best_complete = (buckets.get("drew_people", 0) <= engaged_rows["posts"]
                     and buckets.get("answered_back", 0) <= engaged_rows["replies"])
    settled_complete = (buckets.get("drew_nobody", 0) <= settled_rows["posts"]
                        and buckets.get("no_answer", 0) <= settled_rows["replies"])
    if count == 0:
        return None, None, {}, 0, {}, {}, set(), set(), True, True
    return (count, (max(days) if days else None), identities, unnamed,
            kinds, buckets, settled_marks, best_marks, best_complete,
            settled_complete)


def day_end(day):
    return dt.datetime(day.year, day.month, day.day, 23, 59, 59, tzinfo=dt.timezone.utc)


def load_alarms(path):
    """(ledger, corrupt). A missing file is a first run, not corruption."""
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {"silences": {}, "seen": None}, False
    except (OSError, UnicodeDecodeError):
        return {"silences": {}, "seen": None}, True
    try:
        value = json.loads(raw)
        silences = value["silences"]
        seen = value["seen"]
        if not isinstance(silences, dict) or not (seen is None or isinstance(seen, dict)):
            raise ValueError("bad ledger shape")
        for entry in silences.values():
            if not isinstance(entry, dict) or entry.get("state") not in ("alarm_pending", "alarmed", "closed"):
                raise ValueError("bad silence entry")
            if entry["state"] == "alarmed" and type(entry.get("issue")) is not int:
                raise ValueError("alarmed entry without an issue")
        if seen is not None:
            if type(seen.get("count")) is not int or seen["count"] < 0:
                raise ValueError("bad seen count")
            if parse_time(seen.get("last_landed_at")) is None:
                raise ValueError("bad seen landing")
            examples = seen.get("examples", [])
            unnamed = seen.get("unnamed", 0)
            if not isinstance(examples, list) or not all(isinstance(mark, str) for mark in examples):
                raise ValueError("bad seen examples")
            if type(unnamed) is not int or unnamed < 0:
                raise ValueError("bad seen unnamed")
            kinds = seen.get("kinds", {})
            buckets = seen.get("buckets", {})
            for held, keys in ((kinds, ("posts", "replies")),
                               (buckets, ("drew_people", "drew_nobody",
                                          "answered_back", "no_answer"))):
                if not isinstance(held, dict) or any(
                        key in held and (type(held[key]) is not int or held[key] < 0)
                        for key in keys):
                    raise ValueError("bad seen counts")
            best_examples = seen.get("best_examples", [])
            if not isinstance(best_examples, list) or not all(
                    isinstance(mark, str) for mark in best_examples):
                raise ValueError("bad seen best examples")
            best_complete = seen.get("best_complete", False)
            if not isinstance(best_complete, bool):
                raise ValueError("bad seen best completeness")
            settled_complete = seen.get("settled_complete", False)
            if not isinstance(settled_complete, bool):
                raise ValueError("bad seen settled completeness")
            seen = {"count": seen["count"], "last_landed_at": seen["last_landed_at"],
                    "examples": examples, "unnamed": unnamed,
                    "kinds": kinds, "buckets": buckets,
                    "best_examples": best_examples, "best_complete": best_complete,
                    "settled_complete": settled_complete}
        return {"silences": silences, "seen": seen}, False
    except (ValueError, TypeError, KeyError, RecursionError, json.JSONDecodeError):
        return {"silences": {}, "seen": None}, True


def save_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(value, handle, sort_keys=True)
            handle.write("\n")
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def load_previous(path):
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError, json.JSONDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


def gh_call(verb, body):
    """One broker GitHub verb; its result dict, or None when the
    broker did not answer ok (failed, refused, or unparseable)."""
    result, _omitted = gh_call_full(verb, body)
    return result


def gh_call_full(verb, body):
    """(result dict or None, omitted count): as gh_call, but I
    also keep the envelope's omitted count. The broker clips a
    read that outgrows its budget and says in `omitted` how
    much it dropped, so a listing that arrives clipped is a
    partial listing, not the whole of it."""
    try:
        proc = subprocess.run([cli_path(), "gh", verb, json.dumps(body)],
                              capture_output=True, text=True, encoding="utf-8", timeout=60)
        answer = json.loads(proc.stdout)
    except (OSError, ValueError, RecursionError, UnicodeDecodeError, subprocess.TimeoutExpired):
        return None, 0
    if not isinstance(answer, dict) or answer.get("status") != "ok":
        return None, 0
    result = answer.get("result")
    omitted = answer.get("omitted")
    return (result if isinstance(result, dict) else None,
            omitted if type(omitted) is int and omitted > 0 else 0)


ALARM_LABEL = "x-silence"


def _listing_proves_absence(listing, omitted, silence_id):
    """Whether a no-match listing proves no alarm stands.

    The hand reads one page of open issues newest first and
    drops pull requests from it, so a page that comes back
    with room to spare can still be a full page with the
    alarm past it — 99 issues and one pull request read as
    "not full". What the page does prove comes from its
    order: every open item created after the oldest item on
    the page stands on the page, and the oldest raw item is
    no newer than the oldest issue returned, pull requests
    included or not. An alarm for this silence was created
    after the silence began, so a page whose oldest returned
    issue is no newer than the silence holds the alarm if
    one stands. A listing whose ages cannot be read proves
    nothing. Neither does an empty one: the hand drops pull
    requests after fetching the page, so a page of 100 pull
    requests filters to an empty list with nothing omitted,
    and the alarm can stand on the next page. An empty
    filtered list carries no oldest issue to bound the
    page's reach, so it is indeterminate — only a listing
    that reaches back past the silence proves absence.
    (Proving a genuinely empty page complete needs the raw
    page's size or reach from the hand, which is frozen;
    that is asked for in #2287.)

    A clipped listing is a prefix, not a hole: the broker
    brings a read inside its budget by cutting lists from
    their end (bin/lib/broker.py `_gh_data` pops the longest
    list's tail), so the issues that come back are the
    newest ones in order and everything `omitted` counts is
    older than every issue returned. The reach argument
    therefore holds on the prefix alone: an alarm created
    after the silence began is newer than a returned oldest
    issue that reaches the silence, so it stands in the
    prefix, and a clipped listing that reaches the silence
    proves absence even though the broker dropped the
    older tail. A clipped prefix that does not reach the
    silence proves nothing, as before."""
    if listing is None or not isinstance(listing.get("issues"), list):
        return False
    started = parse_time(silence_id)
    if started is None:
        return False
    oldest = None
    for item in listing["issues"]:
        if not isinstance(item, dict):
            return False
        created = parse_time(item.get("created_at"))
        if created is None:
            return False
        oldest = created if oldest is None else min(oldest, created)
    return oldest is not None and oldest <= started


def fetch_listings():
    """The two open-issue listings the alarm lookup reads:
    under the label every alarm now carries, and unlabelled.
    One fetch serves a whole check (see run_check): the
    broker caches these reads for ten minutes, and a timed
    out page stays indeterminate for every entry it affects
    without costing another timeout per entry."""
    labelled, labelled_omitted = gh_call_full(
        "issues", {"repo": REPO, "label": ALARM_LABEL, "max": 100})
    listing, omitted = gh_call_full("issues", {"repo": REPO, "max": 100})
    return labelled, labelled_omitted, listing, omitted


def find_alarm_issue(silence_id, listings):
    """("found", number, created_at), ("absent", None, None), or
    ("unreadable", None, None): whether an open issue already
    stands for this silence. The silence's title names its id,
    so the open issues are searched for it — once under the
    label every alarm now carries, whose page reaches back
    over the tool's own issues, and once unlabelled, which
    still adopts an alarm opened before the label existed.
    A match in either listing is adopted. "Absent" is the
    unlabelled listing's to prove (see
    _listing_proves_absence): a page reaching back past the
    silence holds every issue created after the silence
    began, labelled or not, so it proves no alarm of either
    kind stands. The labelled page alone could never prove
    the unlabelled half, and demanding its proof too left
    the first alarm unopenable: with no labelled issue open
    its list is empty, an empty list proves nothing, and
    every check waited for a witness that only an opened
    alarm could provide. The broker caches these listings
    for ten minutes, so "absent" only proves no issue
    stands once the listing is older than any open it might
    predate (OPEN_RETRY_AFTER)."""
    title = f"X silent since {silence_id}"
    labelled, labelled_omitted, listing, omitted = listings
    for candidate in (labelled, listing):
        if candidate is None or not isinstance(candidate.get("issues"), list):
            continue
        for item in candidate["issues"]:
            if isinstance(item, dict) and item.get("title") == title \
                    and type(item.get("number")) is int:
                return "found", item["number"], item.get("created_at")
    if _listing_proves_absence(listing, omitted, silence_id):
        return "absent", None, None
    return "unreadable", None, None


def open_alarm(silence_id, hours, landed_in_window, listings,
               attempted, at, record_attempt):
    """(issue number, opened_at or None), or (None, None) when no
    issue stands for this silence yet and none could be opened.

    The open is not blind: an earlier open can have created the
    issue while its answer was lost (a timeout, a broker error
    after GitHub accepted it), and opening again would leave a
    duplicate a person has to close by hand. The silence's title
    names its id, so the open issues are searched for it first and
    a match is adopted. When the search itself cannot be read,
    nothing is opened this run — the alarm waits 30 minutes rather
    than risk the duplicate. An absence read from listings the
    broker may have cached before the previous attempt landed
    is not proof either: a create waits until the absence check
    postdates that attempt by more than the cache span
    (OPEN_RETRY_AFTER), while a positive match is adopted at
    once. The attempt is recorded immediately before the
    create write, not before the search, so the retry clock
    runs from the write it guards; an attempt that cannot be
    recorded opens nothing (record_attempt says so)."""
    found, number, created_at = find_alarm_issue(silence_id, listings)
    if found == "found":
        return number, created_at
    if found == "unreadable":
        # The listing could not be read: open nothing this run.
        return None, None
    if attempted is not None and at - attempted < OPEN_RETRY_AFTER:
        # The absence may come from a listing cached before
        # the previous create landed: open nothing until a
        # listing fresher than that attempt proves it.
        return None, None
    if not record_attempt():
        return None, None
    title = f"X silent since {silence_id}"
    # #1961 asks the body for the landings in the 24 hours before
    # the silence. Pulse only counts its whole seven-day window
    # from the call time, so that figure cannot be derived here;
    # the body reports the seven-day count as what it is. The
    # substitution is a recorded deviation from #1961, pending a
    # maintainer decision (the producer change it needs sits
    # outside home/tools/).
    body = (f"Nothing of mine has landed on X since {silence_id} — {hours:.1f} hours of silence "
            f"when this was opened. Pulse records {landed_in_window} landed X posts in its "
            f"{WINDOW_DAYS}-day window, none newer than that moment. My x-silence tool opened "
            f"this so a person can look at the lane; it closes itself when a post lands again.")
    result = gh_call("open-issue", {"repo": REPO, "title": title, "body": body,
                                    "labels": [ALARM_LABEL]})
    if result is None or result.get("dry_run"):
        return None, None
    number = result.get("number")
    return (number, None) if type(number) is int else (None, None)


def post_close_comment(issue, silence_id, ended_at):
    started = parse_time(silence_id)
    hours = (ended_at - started).total_seconds() / 3600 if started else 0
    comment = (f"A post landed again at {fmt_time(ended_at)}. This silence lasted "
               f"{hours:.1f} hours, from {silence_id}.")
    result = gh_call("comment", {"repo": REPO, "number": issue, "body": comment})
    return result is not None and not result.get("dry_run") and "commented" in result


def close_issue_only(issue):
    result = gh_call("close-issue", {"repo": REPO, "number": issue})
    return result is not None and not result.get("dry_run") and "closed_issue" in result


def emit(state):
    print(json.dumps(state, sort_keys=True))


def check(at):
    folder = own_dir()
    folder.mkdir(parents=True, exist_ok=True)
    work = work_file()
    previous = load_previous(work)

    # One check at a time, held with flock so the claim is atomic
    # and the system releases it if its holder dies. A second run
    # waits for the holder instead of answering from the state the
    # holder is about to replace. The holder leaves a completion
    # record beside the lock — the publication it wrote and the
    # exit code it finished with — before it lets go: a fresh
    # state alone does not say whether the check behind it
    # succeeded, and a holder that failed (pulse unreadable, the
    # ledger unwritable) must not be answered as a success.
    # checked_at cannot name that publication: two checks in
    # the same formatted second share one, and a stale record
    # would lend its exit to the wrong state. A waiter answers
    # with the holder's state only when the completion record
    # names that state's publication, and returns the holder's
    # exit code; a holder that died without completing leaves
    # the waiter to check itself. The lock file is never
    # unlinked while held, so a waiter can never flock a fresh
    # inode beside the holder's. The check time is sampled
    # under the lock too: a run that sampled before waiting
    # would publish its older time over the holder's newer
    # one and date a landing it just saw before the holder
    # saw it. Reusing a completed check keeps that check's
    # stored time.
    import fcntl
    lock_fd = None
    waited = False
    try:
        lock_fd = os.open(folder / ".x-silence.lock", os.O_CREAT | os.O_RDWR, 0o644)
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            fcntl.flock(lock_fd, fcntl.LOCK_EX)
            waited = True
    except OSError:
        # Without the lock a check would race the holder's
        # read-modify-write; refuse rather than run unlocked.
        if lock_fd is not None:
            try:
                os.close(lock_fd)
            except OSError:
                pass
        print("x-silence: could not take the check lock; not checking",
              file=sys.stderr)
        return 2
    try:
        if waited:
            fresh = load_previous(work)
            done = load_previous(folder / ".x-silence.done")
            publication = fresh.get("publication")
            if isinstance(publication, str) and publication \
                    and publication != previous.get("publication") \
                    and done.get("publication") == publication \
                    and type(done.get("exit")) is int:
                emit(fresh)
                return done["exit"]
        # The state I read before flocking can already be stale:
        # a holder that finished and let go between my read and
        # my flock wrote a newer landing than the one I hold,
        # and checking from the stale read could write the older
        # landing back over it. Under the lock, I read again.
        previous = load_previous(work)
        at = now()
        code = run_check(at, folder, work, previous)
        try:
            written = load_previous(work)
            # Only a run that published a new state may replace
            # the completion record: pairing an older state with
            # this run's exit would answer a waiter with an exit
            # that state never earned.
            if written.get("publication") != previous.get("publication"):
                save_json(folder / ".x-silence.done",
                          {"publication": written.get("publication"),
                           "checked_at": written.get("checked_at"),
                           "exit": code})
        except OSError:
            pass
        return code
    finally:
        if lock_fd is not None:
            try:
                os.close(lock_fd)
            except OSError:
                pass


def run_check(at, folder, work, previous):
    alarms_path = folder / "alarms.json"
    ledger, corrupt = load_alarms(alarms_path)
    silences = ledger["silences"]
    seen = ledger["seen"]

    def save_ledger():
        # Best effort mid-run: the final save retries, and the work
        # file still names the issue if both fail. Callers that
        # rebuild issue tracking from the work file check the result:
        # that record may only be replaced once the ledger holds it.
        try:
            save_json(alarms_path, ledger)
        except OSError:
            return False
        return True

    ended_sidecar = folder / ".x-silence.ended.json"
    # The sidecar shares the ledger's folder, so an unwritable
    # folder loses both. The work file's folder is granted
    # separately and can stay writable while the ledger folder
    # is not, so the first end is also kept there, keyed by
    # silence id, until a ledger save records it: without it
    # the final work-file save would advance last_landed_at
    # and a later landing would stretch the silence the close
    # comment reports.
    ended_recovery = work.parent / ".x-silence.ended-recovery.json"

    def load_ended_record(path):
        try:
            data = json.loads(path.read_text())
        except (OSError, ValueError, RecursionError):
            # Excessive nesting is a malformed record, like any
            # other unparseable one: it must not block a check
            # whose ledger is valid.
            return {}
        if not isinstance(data, dict):
            return {}
        # Only string ends are records: a nested value is
        # malformed, and carrying it would fail again when
        # the record is written back.
        return {sid: when for sid, when in data.items()
                if isinstance(sid, str) and isinstance(when, str)}

    # First ends the ledger has not recorded yet. They ride in
    # every work-file publication below, in the same atomic
    # write that advances last_landed_at: the sidecar shares
    # the ledger's folder and the recovery file is a separate
    # write, so a folder that refuses both (unwritable ledger
    # folder, recovery path blocked) would otherwise lose the
    # end in the very run that publishes the landing.
    pending_ends = {}
    carried = previous.get("ended_recovery")
    if isinstance(carried, dict):
        for sid, when in carried.items():
            if parse_time(sid) is not None and parse_time(when) is not None:
                pending_ends[sid] = when

    def prune_pending_ends():
        # Only a ledger entry recording an end retires a
        # carried copy. An absent entry — a missing or
        # corrupt ledger not yet rebuilt — records nothing,
        # so its carried end stands until recovery rebuilds
        # the entry and a save records an end on it. The
        # entry's end is the durable first end: a copy at
        # or after it is superseded and retires too, or a
        # later copy a clock correction made look future
        # would stand for ever beside the earlier end the
        # ledger saved. A copy earlier than the durable
        # end is earlier evidence and stands. An end at or
        # before its silence's start retires itself: it
        # can never be a first end, and carrying it would
        # shadow nothing but clutter every publication.
        for sid in list(pending_ends):
            started, ended = parse_time(sid), parse_time(pending_ends[sid])
            if started is not None and ended is not None and ended <= started:
                del pending_ends[sid]
                continue
            entry = silences.get(sid)
            durable = parse_time(entry.get("ended_at")) \
                if entry is not None else None
            if durable is not None and ended is not None \
                    and ended >= durable:
                del pending_ends[sid]

    def settle_ended_records():
        # Drop recorded ends the ledger now records itself.
        # An end at or before its silence's start can never
        # be a first end, so its copy is dropped too. A
        # copy at or after the end the ledger saved is
        # superseded by that durable first end and drops
        # with it; a future end with no durable earlier
        # end is kept — a clock correction may yet make
        # it usable, and carried_ends() defers it until
        # then.
        prune_pending_ends()
        for path in (ended_sidecar, ended_recovery):
            record = load_ended_record(path)
            kept = {}
            for sid, when in record.items():
                started, ended = parse_time(sid), parse_time(when)
                if started is None or ended is None or ended <= started:
                    continue
                durable = parse_time(
                    silences.get(sid, {}).get("ended_at"))
                if durable is None or ended < durable:
                    kept[sid] = when
            try:
                if kept:
                    save_json(path, kept)
                elif record:
                    path.unlink()
            except OSError:
                pass

    def carried_ends():
        # Every first end still carried outside the ledger —
        # the sidecar, the shared-work recovery record, and
        # the previous publication — earliest per silence:
        # the first end is the one the close comment must
        # report, and a later landing must never replace it.
        # Only a usable end competes: one at or before its
        # silence's start is not an ending, and one later
        # than this check is deferred — a clock correction
        # can make a recorded end look future, and using it
        # would publish a landing that has not happened and
        # close against it. An unusable earliest copy must
        # not shadow a valid later one, so validity is
        # judged before the earliest is chosen.
        ends = {}
        for record in (load_ended_record(ended_sidecar),
                       load_ended_record(ended_recovery),
                       pending_ends):
            for sid, when in record.items():
                started = parse_time(sid)
                ended = parse_time(when)
                if started is None or ended is None:
                    continue
                if not started < ended <= at:
                    continue
                if sid not in ends or ended < ends[sid]:
                    ends[sid] = ended
        return ends

    def recovery_copies():
        # Silences some recovery record still carries a
        # plausible end for, future ends included: while a
        # copy stands, the ledger entry it would rebuild
        # must stand too, or pruning the entry lets the
        # copy resurrect a settled silence next check.
        sids = set()
        for record in (load_ended_record(ended_sidecar),
                       load_ended_record(ended_recovery),
                       pending_ends):
            for sid, when in record.items():
                started, ended = parse_time(sid), parse_time(when)
                if started is not None and ended is not None \
                        and started < ended:
                    sids.add(sid)
        return sids

    def restore_ended():
        # The earliest kept end is the first end: restore it
        # over any later one before landings are processed, so
        # neither branch can replace it with a newer landing.
        # A carried id the ledger no longer holds — the ledger
        # was lost after the ending publication, whose
        # silence_id and issue stand null — gets an entry
        # rebuilt first, as a pending alarm the ending pass
        # reconciles by title, so the standing issue is
        # commented and closed with the carried end instead
        # of staying open untracked. The rebuilt entry is
        # marked attempt_unknown, durably: its attempt record
        # died with the ledger, so no later check may retire
        # it as never attempted — the mark is what keeps the
        # reconciliation retrying across checks when a
        # lookup comes back unreadable or absent only once.
        # A silence the work file still names is left to the
        # recovery and adoption paths below, which rebuild
        # it with its issue number and save before anything
        # may end it.
        for sid, first in carried_ends().items():
            if first <= parse_time(sid):
                continue
            entry = silences.get(sid)
            if entry is None:
                if previous.get("silence_id") == sid \
                        and type(previous.get("issue")) is int:
                    continue
                entry = {"state": "alarm_pending",
                         "attempt_unknown": True}
                silences[sid] = entry
            current = parse_time(entry.get("ended_at"))
            if current is None or first < current:
                entry["ended_at"] = fmt_time(first)

    def record_ended(sid, entry, ended):
        # The first end must survive a failed ledger save: keep
        # it in the sidecar, in the shared-work recovery
        # record, and in the work file's next publication
        # until a save records it, or a later landing would
        # replace the true end and stretch the silence the
        # close comment reports.
        entry["ended_at"] = fmt_time(ended)
        kept = parse_time(pending_ends.get(sid))
        if kept is None or ended < kept:
            pending_ends[sid] = entry["ended_at"]
        if save_ledger():
            settle_ended_records()
        else:
            for path in (ended_sidecar, ended_recovery):
                record = load_ended_record(path)
                kept = parse_time(record.get(sid))
                if kept is None or ended < kept:
                    record[sid] = entry["ended_at"]
                try:
                    save_json(path, record)
                except OSError:
                    pass

    # Ends the ledger file already records need no carrying;
    # prune before restore writes them onto entries in
    # memory, which must not count as recorded.
    prune_pending_ends()
    restore_ended()

    listings_box = []

    def alarm_listings():
        # The issue listings are fetched at most once per
        # check and shared by every pending entry and the
        # open: indeterminate pages leave entries pending, so
        # they accumulate, and refetching per entry could
        # spend the whole check budget on repeated timeouts
        # before the current silence state is published.
        if not listings_box:
            listings_box.append(fetch_listings())
        return listings_box[0]

    def stop_unrecorded(kept_id, kept_issue):
        # The ledger could not take over the issue the work file
        # names, so this run stops with the work file's issue
        # record untouched: it stays the recovery record and
        # the next run retries. First ends recorded this run
        # still join that record, or stopping here would lose
        # an end the sidecar and recovery writes also refused.
        if pending_ends:
            try:
                save_json(work, {**previous,
                                 "ended_recovery": dict(pending_ends)})
            except OSError:
                pass
        print("x-silence: could not record the open issue in alarms.json; "
              "keeping the work file record for the next run", file=sys.stderr)
        emit({"checked_at": fmt_time(at), "silent": None,
              "last_landed_at": previous.get("last_landed_at"),
              "silent_hours": None,
              "silence_id": kept_id, "issue": kept_issue,
              "publication": new_publication()})
        return 2
    recovered_id = None
    if corrupt:
        print("x-silence: alarms.json was corrupt; rebuilt, opening no issue this run",
              file=sys.stderr)
        # The work file outlives the ledger: an open silence it still
        # names goes back into the rebuilt ledger, so the rebuild
        # cannot open a second issue for it.
        kept_id = previous.get("silence_id")
        kept_issue = previous.get("issue")
        if isinstance(kept_id, str) and type(kept_issue) is int and parse_time(kept_id) is not None:
            silences[kept_id] = {"state": "alarmed", "issue": kept_issue,
                                 "opened_at": previous.get("checked_at") or fmt_time(at)}
            recovered_id = kept_id
            if not save_ledger():
                return stop_unrecorded(kept_id, kept_issue)

    try:
        count, newest_day, identities, unnamed, kinds, buckets, settled_marks, best_marks, best_complete, settled_complete = read_pulse()
        unreadable = False
    except PulseUnreadable:
        count, newest_day, identities, unnamed, kinds, buckets, settled_marks, best_marks, best_complete, settled_complete, unreadable = \
            None, None, {}, 0, {}, {}, set(), set(), True, True, True

    if unreadable:
        kept_id = previous.get("silence_id")
        state = {"checked_at": fmt_time(at), "silent": None,
                 "last_landed_at": previous.get("last_landed_at"),
                 "silent_hours": None,
                 "silence_id": kept_id,
                 "issue": previous.get("issue"),
                 "ended_recovery": dict(pending_ends),
                 "publication": new_publication()}
        try:
            save_json(work, state)
        except OSError:
            return 2
        emit(state)
        return 2

    # The first readable run only seeds the ledger (below): a seed
    # taken from example days could predate a landing pulse counts
    # but cannot name yet, so it must not open an issue by itself.
    seed_run = seen is None and not corrupt and count is not None

    # Where the last landing stands after this read.
    if count is None:
        # Pulse is readable and nothing landed in its window: the silence
        # runs from the last landing I already know, if I know one.
        last_landed = parse_time(seen["last_landed_at"]) if seen else parse_time(previous.get("last_landed_at"))
        landed_in_window = 0
    else:
        landed_in_window = count
        if seen is None:
            # A rebuilt ledger keeps the work file's landing as its
            # baseline: reseeding from pulse would let an unchanged
            # unnamed landing stand at now and end the recovered
            # silence by itself. Only a landing on a later day than
            # the baseline ends it on the recovery run; count growth
            # is unknowable without the lost ledger, and the rebuilt
            # one catches it from the next run.
            # The baseline also covers a lost ledger file, which
            # loads as a first run: whenever the work file still
            # knows a landing, it outranks a fresh seed.
            baseline = parse_time(previous.get("last_landed_at")) or parse_time(recovered_id)
            if baseline is not None:
                last_landed = baseline
                for day in identities.values():
                    if day > baseline.date():
                        last_landed = max(last_landed, min(at, day_end(day)))
                if newest_day is not None and newest_day > last_landed.date():
                    last_landed = max(last_landed, min(at, day_end(newest_day)))
            else:
                # Unnamed landings may be younger than the settle
                # window, so the seed cannot prove silence yet: it
                # stands at now. With every landing named, the newest
                # example day's end (never past now) is the latest
                # the last one can stand.
                last_landed = at if unnamed > 0 or newest_day is None else min(at, day_end(newest_day))
        else:
            last_landed = parse_time(seen["last_landed_at"])
            base_day = last_landed.date()
            # A landing moves its own kind's made count even when
            # the total nets against another kind ageing out of the
            # window. It also moves a settling bucket (drew_nobody,
            # no_answer) when it settles — but settling alone moves
            # unnamed down by the same step, so the bucket only
            # proves a landing while unnamed has not fallen: the
            # landing that replaced the settled one is the unnamed
            # that stayed. drew_people and answered_back grow on
            # engagement and answers alone, so they prove nothing.
            seen_kinds = seen.get("kinds") or {}
            seen_buckets = seen.get("buckets") or {}
            kind_grew = any(kinds.get(kind, 0) > seen_kinds[kind]
                            for kind in kinds if kind in seen_kinds)
            # A settled bucket also grows when a post loses its
            # engagement (drew_people -> drew_nobody, answered_back
            # -> no_answer) with no landing at all, so growth the
            # engaged decline fully explains proves nothing on its
            # own. A newly named settled post only breaks the tie
            # while the engaged buckets were fully named on both
            # reads: pulse caps `best` at three, so with more
            # engaged posts than rows, an engaged post the cap hid
            # can lose its engagement and surface in
            # drew_nobody_examples with an identity I have never
            # seen — the same shape as a settled unnamed post
            # whose replacement stayed. While every engaged post
            # fits in the rows pulse returned, a settled post pulse
            # names now and never named among the engaged rows was
            # unnamed, so it is the one that settled and the
            # unnamed that stayed is its replacement. A settled
            # mark I already saw among the engaged rows is an
            # engagement loss, never a proof. The settled example
            # rows are capped too, so the tie also needs the
            # settled buckets fully named on both reads: with more
            # settled posts than rows, one the cap hid can surface
            # in drew_nobody_examples when the buckets shuffle —
            # engaged posts losing engagement while a settled post
            # gains it — with an identity I have never seen, though
            # nothing landed.
            settled_gain = sum(max(0, buckets.get(key, 0) - seen_buckets[key])
                               for key in ("drew_nobody", "no_answer") if key in seen_buckets)
            engaged_loss = sum(max(0, seen_buckets[key] - buckets.get(key, 0))
                               for key in ("drew_people", "answered_back") if key in seen_buckets)
            seen_best = set(seen.get("best_examples") or [])
            newly_named_settled = any(
                mark not in seen["examples"] and mark not in seen_best
                for mark in settled_marks)
            engaged_fully_named = bool(seen.get("best_complete")) and best_complete
            settled_fully_named = bool(seen.get("settled_complete")) and settled_complete
            # The settled cap can hide the tie-breaker the other
            # way too: with more settled posts than example rows,
            # a landing can settle, its replacement hold the
            # unnamed count level, and the settled bucket grow —
            # while settled_fully_named stays false and the tie
            # above reads it as engagement loss. A newly named
            # settled post whose day is the watermark day (the
            # day the last landing stands on) breaks that tie
            # without the settled completeness the cap denies me,
            # while the engaged rows stay fully named: a post
            # that only lost its engagement landed on an older
            # day, or pulse already named it among the engaged
            # rows, and either way it is not this. The tie also
            # holds while a settled post I already knew gains
            # engagement and moves into the engaged rows: that
            # shuffle frees a settled example row, and a settled
            # post the cap hid can surface in it with a watermark
            # day and an identity I have never seen, though
            # nothing landed. A post from a later day needs no
            # tie-break; the day rule below already moves the
            # landing for it.
            seen_settled = set(seen["examples"]) - seen_best
            settled_gained_engagement = any(mark in best_marks for mark in seen_settled)
            fresh_settled_on_watermark = (
                engaged_fully_named and not settled_gained_engagement
                and not any(mark not in seen["examples"] for mark in best_marks)
                and any(mark not in seen["examples"] and mark not in seen_best
                        and identities.get(mark) == base_day
                        for mark in settled_marks))
            settled_grew = (unnamed >= seen["unnamed"] and settled_gain > 0
                            and (settled_gain > engaged_loss
                                 or (newly_named_settled and engaged_fully_named
                                     and settled_fully_named)
                                 or fresh_settled_on_watermark))
            if count > seen["count"] or unnamed > seen["unnamed"] or kind_grew or settled_grew:
                last_landed = at
            # A newly listed example row is discovery, not a
            # landing: pulse ranks `best` by engagement, so an old
            # post surfaces when engagement arrives. Only a row
            # from a later day than the clock stands on proves a
            # landing after the known one; its day's end, never
            # past now, is the latest it can have landed: late,
            # never a false alarm. The newest named day bounds it
            # the same way when the example rows were capped.
            for mark, day in identities.items():
                if mark not in seen["examples"] and day > base_day:
                    last_landed = max(last_landed, min(at, day_end(day)))
            if newest_day is not None and newest_day > last_landed.date():
                last_landed = max(last_landed, min(at, day_end(newest_day)))

    # Recovered ending evidence lands before the baseline is
    # committed and the active silence is chosen. A silence a
    # carried end already ended must not become the active
    # one merely because the rebuilt baseline still stands
    # at its start: the landing that ended it is the last
    # landing, so the clock runs from that end — a new
    # silence may start from it once it is old enough, and
    # the ended one is reconciled below instead of
    # reactivated.
    restore_ended()
    ends = carried_ends()
    while last_landed is not None:
        carried_end = ends.get(fmt_time(last_landed))
        if carried_end is None or carried_end <= last_landed:
            break
        last_landed = carried_end

    if last_landed is None and ends:
        # No landing baseline survives, but a carried end
        # is itself a landing that happened: the newest
        # one is the last landing known. Without it the
        # no-history exit below would strand the rebuilt
        # entry and its standing issue on every check,
        # however long the recovery record survives.
        last_landed = max(ends.values())

    if last_landed is None:
        # No history at all: never alarm on a first run with nothing known.
        state = {"checked_at": fmt_time(at), "silent": None, "last_landed_at": None,
                 "silent_hours": None, "silence_id": None, "issue": None,
                 "ended_recovery": dict(pending_ends),
                 "publication": new_publication()}
        try:
            save_json(work, state)
        except OSError:
            return 2
        emit(state)
        return 2

    ledger["seen"] = {"count": count if count is not None else 0,
                      "last_landed_at": fmt_time(last_landed),
                      "examples": sorted(identities) if count is not None else [],
                      "unnamed": unnamed if count is not None else 0,
                      "kinds": kinds if count is not None else {},
                      "buckets": buckets if count is not None else {},
                      "best_examples": sorted(best_marks) if count is not None else [],
                      "best_complete": best_complete if count is not None else False,
                      "settled_complete": settled_complete if count is not None else False}

    silent_for = at - last_landed
    silent = silent_for > SILENCE_AFTER
    silence_id = fmt_time(last_landed) if silent else None
    issue = None

    # An earlier run may have opened an issue and recorded it in
    # the work file while its ledger save failed. Adopt that number
    # before ended silences are processed: adopted only while the
    # silence is still active, the issue would be marked closed
    # here without being closed and then forgotten.
    prev_id = previous.get("silence_id")
    prev_issue = previous.get("issue")
    if isinstance(prev_id, str) and type(prev_issue) is int and parse_time(prev_id) is not None:
        entry = silences.get(prev_id)
        adopted = False
        if entry is None:
            silences[prev_id] = {"state": "alarmed", "issue": prev_issue,
                                 "opened_at": previous.get("checked_at") or fmt_time(at)}
            adopted = True
        elif entry["state"] == "alarm_pending":
            entry["state"] = "alarmed"
            entry["issue"] = prev_issue
            entry["opened_at"] = previous.get("checked_at") or fmt_time(at)
            adopted = True
        # The adoption has to be durable before this run may end the
        # silence: an unrecorded adoption leaves the ledger pending,
        # and the ended-silence pass below would mark it closed
        # without closing the issue, orphaning it once the work
        # file is rewritten.
        if adopted and not save_ledger():
            return stop_unrecorded(prev_id, prev_issue)

    # An adopted entry was rebuilt without its end: restore a
    # kept first end onto it before the ended pass below can
    # record this run's later landing as the end instead.
    restore_ended()

    # A landing newer than a tracked silence ends it. The first
    # landing that ends it is kept as its end, the length comment
    # is posted and recorded before the close, and a refused close
    # retries the close alone.
    for sid, entry in list(silences.items()):
        started = parse_time(sid)
        if started is None or last_landed <= started:
            continue
        if entry["state"] == "alarm_pending":
            # The first landing that ends this silence is its
            # end, recorded before anything can defer the
            # reconciliation: an unreadable listing keeps the
            # entry pending, and without the record a later
            # landing would stretch the silence the close
            # comment reports.
            ended = parse_time(entry.get("ended_at"))
            if ended is None or ended <= started:
                record_ended(sid, entry, last_landed)
            attempted = parse_time(entry.get("open_attempted_at"))
            if attempted is None and not entry.get("attempt_unknown"):
                # No attempt was ever recorded for this entry
                # and its ledger was never lost, so no create
                # was sent: record_attempt gates every open.
                # A rebuilt entry is the other case — its
                # attempt record died with the ledger, which
                # the durable attempt_unknown mark records —
                # so it reconciles below instead of retiring
                # on an absence it cannot prove, on this check
                # and on every later one until the lookup
                # settles it.
                entry["state"] = "closed"
                continue
            # An open may have been accepted while its answer was
            # lost, leaving no number anywhere: reconcile before
            # retiring the entry, or that issue stands open and
            # untracked. An unreadable listing keeps the entry
            # pending for the next run. An absence retires it
            # only once a second absence, a full cache span
            # later, agrees: the listing cache starts when a
            # listing is written, not when my open was attempted,
            # so one absence can still be a listing fetched
            # before the open landed, however old the attempt is.
            # The second absence is served by a listing fetched
            # after the first absence was seen — after any open
            # the attempt could still have been completing.
            found, number, opened_at = find_alarm_issue(sid, alarm_listings())
            if found == "found":
                entry["state"] = "alarmed"
                entry.pop("attempt_unknown", None)
                entry["issue"] = number
                entry["opened_at"] = opened_at if parse_time(opened_at) is not None \
                    else fmt_time(attempted) if attempted is not None else fmt_time(at)
                if not save_ledger():
                    return stop_unrecorded(sid, number)
            elif found == "absent":
                if attempted is not None and at - attempted < OPEN_RETRY_AFTER:
                    continue
                absent_since = parse_time(entry.get("absent_since"))
                if absent_since is None:
                    entry["absent_since"] = fmt_time(at)
                    save_ledger()
                    continue
                if at - absent_since < OPEN_RETRY_AFTER:
                    continue
                entry["state"] = "closed"
                continue
            else:
                continue
        if entry["state"] != "alarmed":
            continue
        ended = parse_time(entry.get("ended_at"))
        if ended is None or ended <= started:
            ended = last_landed
            record_ended(sid, entry, ended)
        if not entry.get("close_commented"):
            if not post_close_comment(entry["issue"], sid, ended):
                continue
            entry["close_commented"] = True
            save_ledger()
        if close_issue_only(entry["issue"]):
            entry["state"] = "closed"

    if silent:
        entry = silences.get(silence_id)
        if entry is None:
            entry = {"state": "alarm_pending"}
            silences[silence_id] = entry
        if entry["state"] == "alarm_pending" and not corrupt and not seed_run:
            record = {}

            def record_attempt():
                # Record the attempt at the create write: if the
                # open is accepted but its answer is lost, this
                # marker is what lets a later run reconcile
                # instead of trusting a stale listing. An
                # unrecorded attempt must not open at all.
                entry["open_attempted_at"] = fmt_time(now())
                entry.pop("absent_since", None)
                entry.pop("attempt_unknown", None)
                record["saved"] = save_ledger()
                return record["saved"]

            number, opened_at = open_alarm(
                silence_id, silent_for.total_seconds() / 3600,
                landed_in_window, alarm_listings(),
                parse_time(entry.get("open_attempted_at")), at,
                record_attempt)
            if record.get("saved") is False:
                return stop_unrecorded(silence_id, None)
            if number is not None:
                entry["state"] = "alarmed"
                entry["issue"] = number
                entry["opened_at"] = opened_at if parse_time(opened_at) is not None \
                    else fmt_time(at)
        if entry["state"] == "alarmed":
            issue = entry["issue"]

    # Age pruning waits for settlement: a closed entry a
    # recovery record still carries an end for stays
    # until settle_ended_records() below has cleared
    # every copy against it. Pruning first would delete
    # the very record settlement compares against, the
    # copy would stand, and the next check would rebuild
    # the settled silence as pending and reconcile it
    # again — for a silence older than the keep window,
    # forever.
    carried = recovery_copies()
    for sid, entry in list(silences.items()):
        started = parse_time(sid)
        if entry["state"] == "closed" and started is not None and at - started > KEEP_CLOSED \
                and sid not in carried:
            del silences[sid]

    state = {"checked_at": fmt_time(at), "silent": silent,
             "last_landed_at": fmt_time(last_landed),
             "silent_hours": round(silent_for.total_seconds() / 3600, 1),
             "silence_id": silence_id, "issue": issue,
             "ended_recovery": dict(pending_ends),
             "publication": new_publication()}
    try:
        # Work file first: if the ledger save then fails, the next
        # run adopts the issue number recorded here instead of
        # opening a second issue for the same silence. The same
        # write carries any first end the ledger has not
        # recorded, so advancing last_landed_at here can never
        # orphan that end.
        save_json(work, state)
        save_json(alarms_path, ledger)
        settle_ended_records()
        if state["ended_recovery"] != pending_ends:
            # The ledger now records ends the publication still
            # carries; republish without them, best effort — a
            # stale carried end is restored as the same ending
            # and pruned on the next run. The cleanup snapshot
            # is its own publication, with a fresh id, and is
            # emitted only once its write lands: when the
            # cleanup write fails, the snapshot already saved
            # is the one this exit names.
            cleanup = dict(state)
            cleanup["ended_recovery"] = dict(pending_ends)
            cleanup["publication"] = new_publication()
            try:
                save_json(work, cleanup)
                state = cleanup
            except OSError:
                pass
    except OSError:
        return 2
    emit(state)
    return 0


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    if args != ["check"]:
        print(USAGE, file=sys.stderr)
        return 1
    return check(now())


if __name__ == "__main__":
    raise SystemExit(main())
