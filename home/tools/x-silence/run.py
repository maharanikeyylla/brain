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
and no post ids, so I keep my own ledger, x-silence-alarms.json
beside the work file in the shared work folder, where the scheduled
checker and my mind's own refresh read the one history (the box
working folder's alarms.json is adopted on the first run after the
move; X_SILENCE_DIR names one explicit folder for tests). The ledger holds the landed count each run saw — in total,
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
that settled. A post losing its engagement falls from drew_people
to drew_nobody the same way, so settling growth the engaged
buckets' decline fully explains proves nothing unless pulse names
the settled post with an identity I have not seen while the
engaged buckets were fully named on both reads: pulse caps its
`best` rows at three, so an engaged post beyond the cap can lose
its engagement and surface with a fresh identity of its own. drew_people and
answered_back grow on engagement and answers alone, so they prove
nothing. A landing also moves the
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
a named landing, or the probe's own post, ends the silence; pulse
gives me nothing finer to read.

The first run only seeds the ledger and opens nothing: a seed read
from example days could predate a landing pulse counts but cannot
name yet, so when unnamed landings exist the seed is now, and the
seed run itself never opens an issue. The next run, 30 minutes
later, confirms the silence from the ledger before anything opens.

Each run writes state/home/work/x-silence.json, which my mind reads as
work/x-silence.json, and prints the same object:

    {"checked_at": "ISO-8601Z", "silent": true, "last_landed_at": ...,
     "silent_hours": 4.2, "silence_id": ..., "issue": 1234,
     "probes": 0, "probe_missing": false, "publication": "..."}

`publication` names that one state write uniquely, so a run that
waited on the lock can tell which completed check a completion
record belongs to even when two checks share a checked_at second.

The last two fields watch the x-silent playbook: my mind records one
probe per silence in work/x-probes.jsonl, and `probe_missing` is true
when the silence issue is more than 2 hours old and no probe answer
line names its id, so an ignored probe says so where my mind will
see it. Reservation and comment lines in that file are the
playbook's own bookkeeping and do not count as probes. My mind
wakes on its own 12-hour floor, so a silence that opens just after
a wake would wait half a day for its probe: when an issue opens
with no probe recorded, this tool schedules one `teeny wake` for
about an hour later, so the probe lands inside the 2 hours
`probe_missing` allows, and drops that wake once a probe answer
exists. A refused wake is retried on the next run. The wake is
named for the silence; when the broker refuses a schedule
because that name is already set — a failed one-shot can stay
listed and never rerun — the listed wake is dropped and the
replacement scheduled, so `wake_scheduled` is recorded only for
a wake actually installed; if the replacement is refused too,
nothing is recorded and the next run retries. A wake that
fired without an answer being recorded — it found stale state, or
stopped mid-probe leaving only a reservation — is re-armed on the
next run: the scheduled time has passed and `probes` is still
zero, so the recovery wake is scheduled again instead of the
silence waiting for the floor wake.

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
its silence ends, not orphaned. That work-first order holds while
the new state still names the issue (a fresh open included); when
the new state would drop an issue the work file names, the ledger
lands first, and a ledger save that fails while an ended silence
is being recovered stops the run after rewriting the work file
with `silent: null`, keeping the issue and silence id its close
is still owed to, so no wake probes on the stale `silent: true`
the failed save left behind. A corrupt alarms.json (unreadable,
not UTF-8, or not the ledger's shape) is rebuilt with one line on
stderr and opens no issue that run; an open silence the work file
still names is recovered into the rebuilt ledger with the work
file's last landing kept as the baseline, so reseeding from pulse
cannot end the recovered silence by itself — only a landing on a
later day ends it that run. Closed entries older than 30 days are
dropped.

Exit codes: 0 checked (a second run that finds a fresh lock file also
exits 0, writing nothing); 2 pulse unreadable, timed out after 30s or
not JSON, or the work file could not be written — the file is then
rewritten with silent: null and the last known landing kept; 1 usage.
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
KEEP_CLOSED = dt.timedelta(days=30)
DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
USAGE = "usage: run.py check"
PROBE_ANSWERS = frozenset({"landed", "paused", "402", "refused", "error", "nothing_staged"})


def parse_time(value):
    if not isinstance(value, str):
        return None
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (ValueError, OverflowError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return parsed.astimezone(dt.timezone.utc)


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
    # only there and in the shared work folder.
    configured = os.environ.get("X_SILENCE_DIR")
    return Path(configured) if configured else Path.cwd()


def ledger_path():
    # One ledger for every caller. The scheduled checker runs under
    # bin/box with the tool's state folder as its working folder,
    # while my mind's playbook refresh runs this file from my home:
    # a ledger keyed to the working folder would be two ledgers,
    # and the refresh could seed a fresh one and let a stale
    # silent:true stand over a landing the scheduled ledger had
    # already counted. The shared work folder is the one place
    # both callers resolve the same way (the work file lives
    # there), and bin/box grants writes there, so the ledger
    # lives beside the work file. X_SILENCE_DIR still names one
    # explicit folder for tests.
    configured = os.environ.get("X_SILENCE_DIR")
    if configured:
        return Path(configured) / "alarms.json"
    return work_file().parent / "x-silence-alarms.json"


def legacy_ledger_paths():
    # Where the ledger lived before it moved beside the work file:
    # the box working folder, state/box/tools/x-silence/. The box
    # run finds it as its own working folder; my mind's refresh,
    # running from my home, finds it under the state folder both
    # callers share. Checking only the working folder would let a
    # mind-first refresh seed the shared ledger fresh and strand
    # the counted history in the box folder, so every run checks
    # both places until the shared ledger records the adoption.
    if os.environ.get("X_SILENCE_DIR"):
        return []
    state = os.environ.get("TEENY_STATE")
    if state:
        state_dir = Path(state)
    elif os.environ.get("TEENY_CLI"):
        state_dir = Path(os.environ["TEENY_CLI"]).resolve().parent.parent / "state"
    else:
        state_dir = Path(__file__).resolve().parents[3] / "state"
    paths = [own_dir() / "alarms.json",
             state_dir / "box" / "tools" / "x-silence" / "alarms.json"]
    seen = []
    for path in paths:
        if path != ledger_path() and path not in seen:
            seen.append(path)
    return seen


def work_file():
    configured = os.environ.get("X_SILENCE_WORK_FILE")
    if configured:
        return Path(configured)
    cli = os.environ.get("TEENY_CLI")
    base = Path(cli).parent / ".." / "work" if cli else Path("work")
    return base / "x-silence.json"


def probes_file():
    configured = os.environ.get("X_SILENCE_PROBES_FILE")
    if configured:
        return Path(configured)
    return work_file().parent / "x-probes.jsonl"


def read_probes(silence_id):
    """How many probe answer lines name this silence. Reservation and
    comment lines are the playbook's bookkeeping, not probes. A
    missing file is 0, not an error; a malformed line is skipped and
    counted on stderr."""
    if silence_id is None:
        return 0
    try:
        lines = probes_file().read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return 0
    found, malformed = 0, 0
    for line in lines:
        if not line.strip():
            continue
        try:
            row = json.loads(line)
            if not isinstance(row, dict) or not isinstance(row.get("silence_id"), str):
                raise ValueError("not a probe line")
        except (ValueError, RecursionError, json.JSONDecodeError):
            malformed += 1
            continue
        if row["silence_id"] == silence_id and isinstance(row.get("answer"), str) \
                and row["answer"] in PROBE_ANSWERS:
            found += 1
    if malformed:
        print(f"x-silence: skipped {malformed} malformed line(s) in x-probes.jsonl", file=sys.stderr)
    return found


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
    kinds, buckets, settled_marks): count is None when pulse is readable but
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
        return {"silences": {}, "seen": None, "legacy_adopted": False}, False
    except (OSError, UnicodeDecodeError):
        return {"silences": {}, "seen": None, "legacy_adopted": False}, True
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
        return {"silences": silences, "seen": seen,
                "legacy_adopted": value.get("legacy_adopted") is True}, False
    except (ValueError, TypeError, KeyError, RecursionError, json.JSONDecodeError):
        return {"silences": {}, "seen": None, "legacy_adopted": False}, True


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
OPEN_RETRY_AFTER = dt.timedelta(minutes=11)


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
    filtered out or not. An alarm for this silence was created
    after the silence began, so a page whose oldest returned
    issue is no newer than the silence holds the alarm if
    one stands. A listing whose ages cannot be read proves
    nothing. Neither does an empty one on reach alone: the
    hand drops pull requests after fetching the page, so a
    page of 100 pull requests filters to an empty list with
    nothing omitted, and the alarm can stand on the next
    page. An empty filtered list carries no oldest issue to
    bound the page's reach.

    Completeness is the other proof, and it must come from
    the same raw page, before the pull requests were
    filtered out: the hand reports the raw page's size and
    whether it came back short of the size asked for. A
    short raw page holds every open item there is, so an
    unclipped listing from one holds every open issue — a
    repository with no open item at all proves absence the
    same way (zero raw, zero issues). A separate repository
    count proves nothing: the count and the page are read
    and cached apart and can describe different sets of
    open items, so their equality once let a page that
    missed the alarm read as complete and opened a
    duplicate.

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
    silence proves nothing, as before, and clipping voids
    the completeness proof too: the dropped tail is part
    of the page the proof stands on."""
    if listing is None or not isinstance(listing.get("issues"), list):
        return False
    raw = listing.get("raw")
    if (not omitted and listing.get("complete") is True
            and type(raw) is int and len(listing["issues"]) <= raw
            and all(isinstance(item, dict) for item in listing["issues"])):
        return True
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
    # No repository read follows: its open count could only
    # describe a different moment than the pages above, and
    # the read cost up to a minute of the check's deadline
    # even when a listing already held the alarm or proved
    # absence by age. Each page now carries its own raw
    # completeness (see _listing_proves_absence).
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
    runs from the write it guards."""
    found, number, created_at = find_alarm_issue(silence_id, listings)
    if found == "found":
        return number, created_at
    if found == "unreadable":
        # The listing could not prove absence: open nothing
        # this run rather than risk a duplicate.
        return None, None
    if attempted is not None and at - attempted < OPEN_RETRY_AFTER:
        # The absence may come from a listing cached before
        # the previous create landed: open nothing until a
        # listing fresher than that attempt proves it.
        return None, None
    if not record_attempt():
        # No durable record of this attempt could be kept, so
        # a create whose answer is lost would leave nothing
        # to guard the retry: open nothing this run.
        return None, None
    title = f"X silent since {silence_id}"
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


def broker_call(command, body):
    """One broker command that is not a gh verb; its answer dict, or
    None when the broker did not answer parseably."""
    try:
        proc = subprocess.run([cli_path(), command, json.dumps(body)],
                              capture_output=True, text=True, encoding="utf-8", timeout=60)
        answer = json.loads(proc.stdout)
    except (OSError, ValueError, RecursionError, UnicodeDecodeError, subprocess.TimeoutExpired):
        return None
    return answer if isinstance(answer, dict) else None


def wake_name(silence_id):
    # The broker takes 1-32 lowercase letters, digits and dashes,
    # so the timestamp's T, colons and Z cannot ride in the name:
    # every wake under the raw id was refused. The digits alone
    # name the same silence, deterministically, for scheduling and
    # for removal alike.
    started = parse_time(silence_id)
    if started is not None:
        return started.strftime("x-probe-%Y%m%d-%H%M%S")
    slug = re.sub(r"[^a-z0-9]+", "-", str(silence_id).lower()).strip("-")
    mark = hashlib.sha256(str(silence_id).encode("utf-8")).hexdigest()[:8]
    return f"x-probe-{slug[:14]}-{mark}"[:32].strip("-")


def schedule_probe_wake(silence_id, issue, wake_at):
    body = {"name": wake_name(silence_id),
            "note": (f"X silence {silence_id} (issue #{issue}) has no probe yet: follow the "
                     f"x-silent playbook now — one bounded probe, record its answer, and "
                     f"comment it on the issue."),
            "at": fmt_time(wake_at)}
    answer = broker_call("wake", body)
    if answer is not None and answer.get("status") == "ok":
        return True
    if answer is not None and "already set" in str(answer.get("reason") or ""):
        # A wake with this name is listed, but it may be a failed
        # one-shot that stays listed and never reruns: drop it and
        # schedule the replacement, so a recorded wake_scheduled
        # always has an installed wake behind it. If the
        # replacement is refused too, record nothing and let the
        # next run retry.
        drop_probe_wake(silence_id)
        answer = broker_call("wake", body)
        return answer is not None and answer.get("status") == "ok"
    return False


def drop_probe_wake(silence_id):
    try:
        subprocess.run([cli_path(), "drop-wake", wake_name(silence_id)],
                       capture_output=True, text=True, encoding="utf-8", timeout=60)
    except (OSError, UnicodeDecodeError, subprocess.TimeoutExpired):
        pass


def emit(state):
    print(json.dumps(state, sort_keys=True))


def check(at):
    folder = ledger_path().parent
    folder.mkdir(parents=True, exist_ok=True)
    work = work_file()
    previous = load_previous(work)

    # One check at a time, held with flock so the claim is atomic
    # and the system releases it if its holder dies. A second run
    # waits for the holder instead of answering from the state the
    # holder is about to replace: the refresh in my playbook must
    # read the silence as it stands after the in-flight check, not
    # before it. The holder leaves a completion record beside the
    # lock — the publication it wrote and the exit it returned —
    # so the waiter can answer with that state and that exit: a
    # newer checked_at alone is not proof the check succeeded,
    # since a failed check writes a state too, and checked_at
    # cannot name a publication, since two checks in the same
    # formatted second share one and a stale record would lend
    # its exit to the wrong state. Without a completion record
    # naming the fresh state's publication the waiter checks
    # itself. The state read before the lock only detects the
    # holder's write; the check itself always runs on the state
    # as it stands under the lock, so a run that wins the lock
    # just after another released it cannot write an older
    # landing back over the newer one. The check time is sampled
    # under the lock too: a refresh that sampled before waiting
    # would publish its older time over the holder's newer one
    # and date a landing it just saw before the holder saw it.
    # Reusing a completed check keeps that check's stored time.
    import fcntl
    done_path = folder / ".x-silence.done"
    lock_fd = None
    try:
        lock_fd = os.open(folder / ".x-silence.lock", os.O_CREAT | os.O_RDWR, 0o644)
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            previous = load_previous(work)
        except BlockingIOError:
            fcntl.flock(lock_fd, fcntl.LOCK_EX)
            fresh = load_previous(work)
            done = load_previous(done_path)
            publication = fresh.get("publication")
            if (isinstance(publication, str) and publication
                    and publication != previous.get("publication")
                    and done.get("publication") == publication
                    and done.get("exit") in (0, 2)):
                emit(fresh)
                return done["exit"]
            previous = fresh
    except OSError:
        # The lock could not be taken for a reason other than
        # contention (an unwritable lock file in a writable
        # folder, say): running the check anyway would let
        # two callers reconcile the same pending alarm and
        # both open an issue. Report the refresh failed and
        # run nothing.
        print("x-silence: the check lock could not be taken; "
              "no check ran", file=sys.stderr)
        if lock_fd is not None:
            try:
                os.close(lock_fd)
            except OSError:
                pass
        return 2
    at = now()
    try:
        code, publication = run_check(at, folder, work, previous)
        if publication is not None:
            # The completion record names the publication this
            # check actually saved, so its exit is never lent
            # to an earlier check's state: a check that saved
            # nothing writes no record, and the waiter then
            # runs its own check.
            try:
                written = load_previous(work)
                save_json(done_path, {"publication": publication,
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
    alarms_path = ledger_path()
    attempt_path = work.parent / ".x-silence.attempt.json"
    # Adopt the pre-move ledger until the shared one records the
    # adoption: a refresh that ran first after the move may have
    # seeded the shared ledger without the box history, and that
    # seed must not strand the counted history. The legacy ledger
    # outranks such a seed when it carries history the shared one
    # lacks; saves always land on the shared path.
    ledger, corrupt = load_alarms(alarms_path)
    migration_ambiguous = False
    legacy_paths = [path for path in legacy_ledger_paths() if path.exists()]
    if not ledger.get("legacy_adopted"):
        # Whether the shared snapshot is confirmed is settled
        # before any legacy issue record is imported: an
        # imported record must not make the snapshot that
        # arrived with it look like confirmed shared history,
        # or the next legacy's newer baseline is refused and
        # an unchanged pulse count reads as a landing. A
        # shared ledger already tracking silences under its
        # own snapshot holds a confirmed one; a seed with no
        # silence of its own, an unreadable ledger, or no
        # snapshot at all does not.
        shared_seen = ledger["seen"]
        shared_had_silences = bool(ledger["silences"])
        shared_confirmed = (not corrupt and shared_seen is not None
                            and shared_had_silences)
        legacy_snapshots = []
        for legacy_path in legacy_paths:
            legacy, legacy_corrupt = load_alarms(legacy_path)
            if legacy_corrupt:
                continue
            legacy_seen = legacy["seen"]
            # A shared ledger that already adopted the legacy one
            # (saves land on the shared path, the legacy file stays
            # behind) holds every legacy silence and newer counts;
            # only a seed taken without the legacy history lacks
            # its silences, or stands empty-handed before it.
            # Every legacy ledger is merged, not just the first:
            # the box ledger can retain an ended silence whose
            # close was refused while a separately seeded mind
            # ledger lacks it, and stopping at the mind ledger
            # would strand that issue open with no tracked retry.
            def outstanding(entry):
                return entry.get("state") != "closed" or type(entry.get("issue")) is int

            def issue_bearing(entry):
                return entry.get("state") == "alarmed" and type(entry.get("issue")) is int

            def supersedes(entry, current):
                # An entry that bears its issue number outranks one
                # still waiting for its open to be answered: both
                # count as outstanding, so outstanding alone would
                # keep the pending entry and strand the issue it
                # never recorded. A successfully closed entry (its
                # length comment landed, then the close did) stays
                # closed whatever the legacy ledger still holds.
                if current is None:
                    return True
                if current.get("state") == "closed" and current.get("close_commented"):
                    return False
                if issue_bearing(entry) and not issue_bearing(current):
                    return True
                return outstanding(entry) and not outstanding(current)

            carries_history = legacy_seen is not None and (
                corrupt or shared_seen is None
                or set(legacy["silences"]) - set(ledger["silences"])
                or any(supersedes(entry, ledger["silences"].get(sid))
                       for sid, entry in legacy["silences"].items())
                or (not shared_had_silences
                    and legacy_seen["last_landed_at"] < shared_seen["last_landed_at"]))
            if carries_history:
                for sid, entry in legacy["silences"].items():
                    if supersedes(entry, ledger["silences"].get(sid)):
                        ledger["silences"][sid] = entry
                try:
                    observed = legacy_path.stat().st_mtime
                except OSError:
                    observed = None
                legacy_snapshots.append((legacy_seen, observed))
                corrupt = False
        # The issue records merge on their own; the landing
        # snapshot does not follow them. A confirmed shared
        # snapshot stands: an older legacy snapshot replacing
        # it would let an unchanged pulse count stand as a
        # landing that never happened. An unconfirmed shared
        # seed takes the most recent confirmed legacy
        # observation, chosen independently of the order the
        # issue records were imported in.
        if not shared_confirmed and legacy_snapshots:
            # Equal landings are resolved by observation order
            # (the ledger file's last write), never by count:
            # the count falls as posts age out of the window,
            # so the higher count is the older observation,
            # and adopting it lets a later pulse returning
            # that count again hide the landing that raised
            # it. When the order itself cannot be told (same
            # write time, different counts), the counters are
            # ambiguous: adopt the lower count and open
            # nothing on this migration run, so the next
            # pulse read settles it.
            def landed(snap):
                return (parse_time(snap["last_landed_at"])
                        or dt.datetime.min.replace(tzinfo=dt.timezone.utc))

            newest = max(landed(snap) for snap, _ in legacy_snapshots)
            tied = [(snap, obs) for snap, obs in legacy_snapshots
                    if landed(snap) == newest]
            latest_obs = max((obs for _, obs in tied if obs is not None),
                             default=None)
            finalists = [snap for snap, obs in tied if obs == latest_obs]
            if len({snap["count"] for snap in finalists}) > 1:
                migration_ambiguous = True
                ledger["seen"] = min(finalists, key=lambda snap: snap["count"])
            else:
                ledger["seen"] = finalists[0]
        ledger["legacy_adopted"] = True
    silences = ledger["silences"]
    seen = ledger["seen"]
    saved_publication = None

    def publish(state):
        nonlocal saved_publication
        try:
            save_json(work, state)
        except OSError:
            return False
        saved_publication = state.get("publication")
        return True

    # First ends the ledger has not recorded yet. They are
    # carried in the attempt sidecar (keyed by its silence
    # id) and in every work-file publication, restored
    # before ended silences are reconciled: a sidecar-only
    # silence whose ending save failed would otherwise be
    # restored without its end, and the next landing the
    # stale snapshot still counts would stretch the silence
    # its closing comment reports.
    pending_ends = {}
    carried_ends = previous.get("ended_recovery")
    if isinstance(carried_ends, dict):
        for sid, when in carried_ends.items():
            if parse_time(sid) is not None and parse_time(when) is not None:
                pending_ends[sid] = when
    sidecar_record = load_previous(attempt_path)
    sidecar_id = sidecar_record.get("silence_id")
    sidecar_ended = parse_time(sidecar_record.get("ended_at"))
    if (isinstance(sidecar_id, str) and parse_time(sidecar_id) is not None
            and sidecar_ended is not None):
        kept = parse_time(pending_ends.get(sidecar_id))
        if kept is None or sidecar_ended < kept:
            pending_ends[sidecar_id] = fmt_time(sidecar_ended)

    def prune_pending_ends():
        # A carried end leaves the recovery record only once
        # the ledger itself records that same end. A silence
        # the ledger has lost keeps its carried end until
        # restore_pending_ends rebuilds its entry: pruning
        # it for the missing entry would strand the end —
        # and the issue it still owes a close — for good.
        for sid in list(pending_ends):
            entry = silences.get(sid)
            if entry is not None and entry.get("ended_at") == pending_ends[sid]:
                del pending_ends[sid]

    # Silences whose carried end this check defers as
    # future-dated. The silence now in force owes no probe
    # while its end stands deferred, so the publication
    # withholds eligibility for it below.
    deferred_future_ends = set()

    def restore_pending_ends():
        # The earliest carried end is the first end: restore
        # it over any later one before landings are
        # processed, so reconciliation cannot replace it
        # with a newer landing. A carried id the ledger no
        # longer holds — the ledger was lost after the
        # ending publication, whose silence_id and issue
        # stand null — gets a reconcilable entry rebuilt
        # first, from the work file's issue when it names
        # this silence and as a pending alarm the ending
        # pass reconciles by title otherwise, so the
        # standing issue is commented and closed with the
        # carried end instead of staying open untracked.
        for sid, when in pending_ends.items():
            carried = parse_time(when)
            started = parse_time(sid)
            if carried is None or started is None or carried <= started:
                continue
            if carried > at:
                # A clock correction can make a recorded end
                # look future; defer it rather than closing
                # against a landing that has not happened.
                # The end stays in pending_ends for the run
                # whose clock catches up with it.
                deferred_future_ends.add(sid)
                continue
            entry = silences.get(sid)
            if entry is None:
                if previous.get("silence_id") == sid \
                        and type(previous.get("issue")) is int:
                    entry = {"state": "alarmed",
                             "issue": previous["issue"],
                             "opened_at": previous.get("checked_at")
                             or fmt_time(started)}
                else:
                    entry = {"state": "alarm_pending"}
                silences[sid] = entry
            current = parse_time(entry.get("ended_at"))
            if current is None or carried < current:
                entry["ended_at"] = fmt_time(carried)

    def settle_attempt_record():
        # The attempt sidecar stands until the ledger itself
        # records what it carries — the attempt time, an
        # adopted issue, the silence's closing, or a first
        # end it carries. Only a ledger save that just
        # landed calls this: dropping the fallback earlier
        # could strand a create whose answer was lost, and
        # keeping it past the ledger's own record could
        # resurrect a settled silence.
        prune_pending_ends()
        record = load_previous(attempt_path)
        sid = record.get("silence_id")
        entry = silences.get(sid) if isinstance(sid, str) else None
        if entry is None:
            return
        recorded = parse_time(entry.get("open_attempted_at"))
        carried = parse_time(record.get("open_attempted_at"))
        carried_ended = parse_time(record.get("ended_at"))
        ended_recorded = carried_ended is None or (
            parse_time(entry.get("ended_at")) is not None
            and parse_time(entry.get("ended_at")) <= carried_ended)
        if ended_recorded and (entry["state"] == "closed"
                or (entry["state"] == "alarmed" and type(entry.get("issue")) is int)
                or (recorded is not None and carried is not None
                    and recorded >= carried)):
            try:
                attempt_path.unlink()
            except OSError:
                pass

    def note_ended(sid, entry, ended):
        # Record the first end, durably if the ledger takes
        # it. When the ledger save fails, the end joins the
        # sidecar for its silence (and the work file's next
        # publication) before the caller stops, so the
        # recovery run restores this ending instead of
        # dating the silence by its own later landing.
        entry["ended_at"] = fmt_time(ended)
        kept = parse_time(pending_ends.get(sid))
        if kept is None or ended < kept:
            pending_ends[sid] = entry["ended_at"]
        if save_ledger():
            return True
        record = load_previous(attempt_path)
        if record.get("silence_id") in (None, sid):
            carried = {"silence_id": sid,
                       "ended_at": pending_ends[sid]}
            attempted = entry.get("open_attempted_at") \
                or record.get("open_attempted_at")
            if parse_time(attempted) is not None:
                carried["open_attempted_at"] = attempted
            try:
                save_json(attempt_path, carried)
            except OSError:
                pass
        return False

    def save_ledger():
        # Mid-run saves record recovery progress (an ended
        # silence's first ending, its landed close comment). A
        # failure is returned, not swallowed: the caller stops
        # before the final work-file write can erase the issue
        # number that recovery still needs.
        try:
            save_json(alarms_path, ledger)
        except OSError:
            return False
        settle_attempt_record()
        return True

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
    recovered_id = None
    if corrupt:
        print("x-silence: the ledger was corrupt; rebuilt, opening no issue this run",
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
                 "probes": read_probes(kept_id),
                 "probe_missing": False,
                 "publication": new_publication()}
        if not publish(state):
            return 2, None
        emit(state)
        return 2, saved_publication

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
            # A settling bucket can also grow when a post that drew
            # people loses its engagement: the metrics writer can
            # store a zeroed counter, and the post falls from
            # drew_people to drew_nobody with no new landing. That
            # move raises the settling bucket and lowers the engaged
            # one by the same step, so growth the engaged decline
            # fully explains proves nothing on its own. A newly
            # named settled post only breaks the tie while the
            # engaged buckets were fully named on both reads: pulse
            # caps `best` at three, so with more engaged posts than
            # rows, an engaged post the cap hid can lose its
            # engagement and surface in drew_nobody_examples with
            # an identity I have never seen — the same shape as a
            # settled unnamed post whose replacement stayed. While
            # every engaged post fits in the rows pulse returned, a
            # settled post pulse names now and never named among
            # the engaged rows was unnamed, so it is the one that
            # settled and the unnamed that stayed is its
            # replacement. A settled mark I already saw among the
            # engaged rows is an engagement loss, never a proof.
            # The settled example rows are capped too, so the tie
            # also needs the settled buckets fully named on both
            # reads: with more settled posts than rows, one the cap
            # hid can surface in drew_nobody_examples when the
            # buckets shuffle — engaged posts losing engagement
            # while a settled post gains it — with an identity I
            # have never seen, though nothing landed.
            settled_gain = sum(max(0, buckets.get(key, 0) - seen_buckets[key])
                               for key in ("drew_nobody", "no_answer")
                               if key in seen_buckets)
            engaged_loss = sum(max(0, seen_buckets[key] - buckets.get(key, 0))
                               for key in ("drew_people", "answered_back")
                               if key in seen_buckets)
            seen_best = set(seen.get("best_examples") or [])
            newly_named_settled = any(
                mark not in seen["examples"] and mark not in seen_best
                for mark in settled_marks)
            engaged_fully_named = bool(seen.get("best_complete")) and best_complete
            settled_fully_named = bool(seen.get("settled_complete")) and settled_complete
            settled_grew = (unnamed >= seen["unnamed"] and settled_gain > 0
                            and (settled_gain > engaged_loss
                                 or (newly_named_settled and engaged_fully_named
                                     and settled_fully_named)))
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

    # Recovered ending evidence lands before the baseline
    # is committed and the active silence is chosen. A
    # silence a carried end already ended must not become
    # the active, probe-eligible one merely because the
    # rebuilt baseline still stands at its start: the
    # landing that ended it is the last landing, so the
    # clock runs from that end — a new silence may start
    # from it once it is old enough, and the ended one is
    # reconciled below instead of reactivated.
    restore_pending_ends()
    # A carried end is a landing that happened, whichever
    # silence it ended: the latest valid one floors the
    # baseline before the chain below follows it. Keying
    # the lookup on the saved baseline alone misses an
    # ending carried for a later silence — the older
    # baseline stands, the ended silence stays open, and
    # the open path can target the older silence. With no
    # baseline at all, the floor is the last landing
    # known, so a surviving end still reconciles.
    carried_floor = None
    for sid, when in pending_ends.items():
        started, ended = parse_time(sid), parse_time(when)
        if started is not None and ended is not None \
                and started < ended <= at:
            if carried_floor is None or ended > carried_floor:
                carried_floor = ended
    if carried_floor is not None and (last_landed is None
                                      or carried_floor > last_landed):
        last_landed = carried_floor
    while last_landed is not None:
        carried_end = parse_time(pending_ends.get(fmt_time(last_landed)))
        if carried_end is None or carried_end <= last_landed or carried_end > at:
            break
        last_landed = carried_end

    if last_landed is None:
        # No history at all: never alarm on a first run with nothing known.
        state = {"checked_at": fmt_time(at), "silent": None, "last_landed_at": None,
                 "silent_hours": None, "silence_id": None, "issue": None,
                 "ended_recovery": dict(pending_ends),
                 "probes": 0, "probe_missing": False,
                 "publication": new_publication()}
        if not publish(state):
            return 2, None
        emit(state)
        return 2, saved_publication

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
    # A future-dated carried end for the silence now in
    # force was deferred above: a landing that ended it
    # is on record, so it owes no probe while the clock
    # still reads before its end. Publishing silent: true
    # from the older baseline would authorize one anyway
    # when the pulse window reads empty, so eligibility
    # is withheld — silent: null, as a failed save
    # publishes — and the end stays carried.
    probe_withheld = silence_id is not None \
        and silence_id in deferred_future_ends

    # An earlier run may have opened an issue and recorded it in
    # the work file while its ledger save failed. Adopt that number
    # before ended silences are processed: adopted only while the
    # silence is still active, the issue would be marked closed
    # here without being closed and then forgotten.
    prev_id = previous.get("silence_id")
    prev_issue = previous.get("issue")
    if isinstance(prev_id, str) and type(prev_issue) is int and parse_time(prev_id) is not None:
        entry = silences.get(prev_id)
        if entry is None:
            silences[prev_id] = {"state": "alarmed", "issue": prev_issue,
                                 "opened_at": previous.get("checked_at") or fmt_time(at)}
        elif entry["state"] == "alarm_pending":
            entry["state"] = "alarmed"
            entry["issue"] = prev_issue
            entry["opened_at"] = previous.get("checked_at") or fmt_time(at)

    # The attempt sidecar is read before ended silences are
    # processed, not only while its silence is still the
    # active one. A replacement silence whose ledger save
    # failed lives only in that record: GitHub may hold its
    # issue from a create whose answer was lost, and a
    # landing that ends the replacement before storage
    # recovers must still reconcile that issue — adopted
    # and closed below — instead of stranding it open and
    # untracked. A silence the ledger already settled
    # (alarmed with its issue, or closed) is left alone;
    # the sidecar is dropped once a ledger save records
    # the attempt (see settle_attempt_record).
    attempt_record = load_previous(attempt_path)
    attempt_id = attempt_record.get("silence_id")
    attempt_at = parse_time(attempt_record.get("open_attempted_at"))
    if (isinstance(attempt_id, str) and attempt_at is not None
            and parse_time(attempt_id) is not None):
        entry = silences.get(attempt_id)
        if entry is None:
            silences[attempt_id] = {"state": "alarm_pending",
                                    "open_attempted_at": fmt_time(attempt_at)}
        elif entry["state"] == "alarm_pending":
            current = parse_time(entry.get("open_attempted_at"))
            if current is None or attempt_at > current:
                entry["open_attempted_at"] = fmt_time(attempt_at)

    # A first end carried by the sidecar or the work file
    # lands on its entry before reconciliation below, so
    # the ending pass reads the first landing that ended
    # the silence, not this run's. Ends the ledger file
    # already records need no carrying.
    restore_pending_ends()

    def invalidate_probe_eligibility():
        # A ledger save failed after a landing ended the silence
        # the work file still calls silent: publish silent: null,
        # keeping the issue and silence id the next run adopts
        # for recovery, so no wake probes on stale eligibility.
        # When this run already holds an issue for the silence
        # now in force — opened above, or carried in the ledger —
        # that silence is the one named: the ended silence's
        # record reached the ledger before its close was
        # attempted (a failed save there stops the run earlier,
        # naming the ended silence), so naming the live silence
        # loses nothing and keeps its issue from being opened a
        # second time on the retry. Best effort: an unwritable
        # work file keeps the old state and the next run retries.
        if issue is not None and silence_id is not None:
            keep_id, keep_issue = silence_id, issue
        else:
            keep_id = prev_id if isinstance(prev_id, str) else None
            keep_issue = prev_issue if type(prev_issue) is int else None
        state = {"checked_at": fmt_time(at), "silent": None,
                 "last_landed_at": fmt_time(last_landed),
                 "silent_hours": None,
                 "silence_id": keep_id,
                 "issue": keep_issue,
                 "ended_recovery": dict(pending_ends),
                 "probes": read_probes(keep_id),
                 "probe_missing": False,
                 "publication": new_publication()}
        publish(state)

    # A landing newer than a tracked silence ends it. The first
    # landing that ends it is kept as its end, the length comment
    # is posted and recorded before the close, and a refused close
    # retries the close alone.
    for sid, entry in list(silences.items()):
        started = parse_time(sid)
        if started is None or last_landed <= started:
            continue
        if entry["state"] == "alarm_pending":
            # The landing that ends this silence is recorded
            # before the issue is reconciled: an unreadable
            # lookup must not let a later landing stretch the
            # silence, so the first ending stands in the
            # ledger even while the issue number is unknown,
            # and the closing comment reports it.
            ended = parse_time(entry.get("ended_at"))
            if ended is None or ended <= started:
                if not note_ended(sid, entry, last_landed):
                    invalidate_probe_eligibility()
                    return 2, saved_publication
            # The open may have landed while its answer was
            # lost. Reconcile before retiring: an issue the
            # listing finds is adopted and closed below with
            # its length; absence retires the entry only once
            # it is proven twice, a listing-cache span apart,
            # so a listing cached before the open landed
            # cannot retire it. Anything unreadable waits.
            found, number, created_at = find_alarm_issue(sid, alarm_listings())
            if found == "found":
                entry["state"] = "alarmed"
                entry["issue"] = number
                entry["opened_at"] = created_at \
                    if parse_time(created_at) is not None \
                    else entry.get("open_attempted_at") or fmt_time(at)
            elif found == "absent":
                attempted = parse_time(entry.get("open_attempted_at"))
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
            if not note_ended(sid, entry, ended):
                # The work file may be the only durable record of
                # this issue (adopted above after an earlier save
                # failed). Stop before the final write erases it,
                # after invalidating the stale probe eligibility;
                # the next run adopts it again and retries.
                invalidate_probe_eligibility()
                return 2, saved_publication
        if not entry.get("close_commented"):
            if not post_close_comment(entry["issue"], sid, ended):
                continue
            entry["close_commented"] = True
            if not save_ledger():
                # The comment landed but its record did not. Close
                # anyway — closing is the point — then stop with
                # the work file still naming the issue (its probe
                # eligibility invalidated), so the issue stays
                # tracked for the retry.
                if close_issue_only(entry["issue"]):
                    entry["state"] = "closed"
                invalidate_probe_eligibility()
                return 2, saved_publication
        if close_issue_only(entry["issue"]):
            entry["state"] = "closed"
            if entry.get("wake_scheduled") and not entry.get("wake_dropped"):
                drop_probe_wake(sid)
                entry["wake_dropped"] = True

    if silent and not probe_withheld:
        entry = silences.get(silence_id)
        if entry is None:
            entry = {"state": "alarm_pending"}
            silences[silence_id] = entry
        if entry["state"] == "alarm_pending" and not corrupt and not seed_run \
                and not migration_ambiguous:
            def record_attempt():
                # Recorded immediately before the create write,
                # sampled at the write so the retry clock runs
                # from the attempt it guards, and durable
                # before the write is sent: the work file only
                # records an issue number a reply returns, so
                # a create GitHub accepts while its answer is
                # lost would leave no attempt for the retry
                # guard and could open a duplicate against a
                # cached absence. The ledger is tried first;
                # when it cannot be saved, a separate attempt
                # record beside the work file carries the
                # attempt without touching the work file's
                # own recovery state. Neither durable, no
                # create. The timestamp is only this
                # attempt's once a store takes it: when
                # neither does, the prior value is restored
                # below, so the run's final ledger save
                # cannot persist a retry guard for a create
                # that was never sent.
                prior_attempt = entry.get("open_attempted_at")
                attempted_at = fmt_time(now())
                entry["open_attempted_at"] = attempted_at
                if save_ledger():
                    return True
                # The sidecar holds one silence's attempt. A
                # record still carrying a different silence —
                # its attempt, or a first end the ledger has
                # not recorded — is that silence's only
                # durable trace: overwriting it for this
                # create would strand its issue untracked.
                # Defer this create instead; an empty sidecar,
                # or one already naming this silence, keeps
                # the fallback, carrying any end it holds.
                carried = load_previous(attempt_path)
                carried_id = carried.get("silence_id")
                if carried_id is not None and carried_id != silence_id:
                    if prior_attempt is None:
                        entry.pop("open_attempted_at", None)
                    else:
                        entry["open_attempted_at"] = prior_attempt
                    return False
                record = {"silence_id": silence_id,
                          "open_attempted_at": attempted_at}
                if parse_time(carried.get("ended_at")) is not None:
                    record["ended_at"] = carried["ended_at"]
                try:
                    save_json(attempt_path, record)
                except OSError:
                    if prior_attempt is None:
                        entry.pop("open_attempted_at", None)
                    else:
                        entry["open_attempted_at"] = prior_attempt
                    return False
                return True

            # An attempt the sidecar carried for this silence
            # was already restored into the entry before ended
            # silences were processed, so the retry clock
            # below reads it from the entry itself.
            number, opened_at = open_alarm(
                silence_id, silent_for.total_seconds() / 3600,
                landed_in_window, alarm_listings(),
                parse_time(entry.get("open_attempted_at")), at,
                record_attempt)
            if number is not None:
                entry["state"] = "alarmed"
                entry["issue"] = number
                entry["opened_at"] = opened_at if parse_time(opened_at) is not None \
                    else fmt_time(at)
        if entry["state"] == "alarmed":
            issue = entry["issue"]

    if probe_withheld:
        # Name the standing issue the deferred end still
        # owes its close to, so recovery keeps it; open
        # nothing and schedule no probe for a silence a
        # recorded landing already ended.
        entry = silences.get(silence_id)
        if entry is not None and entry["state"] == "alarmed":
            issue = entry["issue"]

    # The check that catches the probe being ignored: a silence issue
    # more than 2 hours old with no probe answer for its id.
    probes = read_probes(silence_id)
    probe_missing = False
    if silent and not probe_withheld and issue is not None and probes == 0:
        opened = parse_time(silences[silence_id].get("opened_at"))
        probe_missing = opened is not None and at - opened > dt.timedelta(hours=2)

    # The mind's own wakes are 12 hours apart, so an open silence
    # with no probe gets one wake of its own, about an hour after
    # the issue opened: the probe is due inside 2 hours, not at
    # the next floor wake. Once a probe answer exists the wake is
    # dropped again; a wake that already fired costs one wake that
    # finds the probe done.
    if silent and not probe_withheld and issue is not None:
        entry = silences[silence_id]
        scheduled = parse_time(entry.get("wake_scheduled"))
        if probes == 0 and (scheduled is None or scheduled <= at):
            # No wake yet, or the one-shot already fired and still
            # no answer is recorded — it found stale state, or it
            # stopped mid-probe leaving a reservation, which counts
            # as zero probes. Re-arm: a passed wake_scheduled must
            # not suppress the recovery wake for ever. An answer
            # on record takes the drop branch below instead.
            opened = parse_time(entry.get("opened_at")) or at
            wake_at = opened + dt.timedelta(hours=1)
            if wake_at <= at + dt.timedelta(minutes=5):
                wake_at = at + dt.timedelta(minutes=10)
            if schedule_probe_wake(silence_id, issue, wake_at):
                entry["wake_scheduled"] = fmt_time(wake_at)
                entry.pop("wake_dropped", None)
        elif probes > 0 and entry.get("wake_scheduled") and not entry.get("wake_dropped"):
            drop_probe_wake(silence_id)
            entry["wake_dropped"] = True

    for sid, entry in list(silences.items()):
        started = parse_time(sid)
        if entry["state"] == "closed" and started is not None and at - started > KEEP_CLOSED:
            del silences[sid]

    state = {"checked_at": fmt_time(at),
             "silent": None if probe_withheld else silent,
             "last_landed_at": fmt_time(last_landed),
             "silent_hours": None if probe_withheld else
             round(silent_for.total_seconds() / 3600, 1),
             "silence_id": silence_id, "issue": issue,
             "ended_recovery": dict(pending_ends),
             "probes": probes, "probe_missing": probe_missing,
             "publication": new_publication()}
    # Work file first while the new state still names the issue
    # the work file named (or names a fresh open): if the ledger
    # save then fails, the next run adopts the issue number
    # recorded here instead of opening a second issue for the same
    # silence. When the new state drops that issue, the ledger
    # lands first: if it cannot, the work file is rewritten with
    # silent: null instead, keeping the issue and silence id its
    # close is still owed to, so the stale silent: true cannot
    # start a probe for a silence that already ended.
    erases_issue = (isinstance(prev_id, str) and type(prev_issue) is int
                    and not (silence_id == prev_id and issue == prev_issue))
    # Whether the silence the work file names ended or was
    # replaced, judged by its id alone: a later-day landing can
    # end it while the new silence is already old enough that
    # silent stays true, and the work file may record no issue
    # for it (its opening still pending when the file was
    # written), so neither the new silent value nor the issue
    # being dropped can stand in for this check.
    prev_ended = isinstance(prev_id, str) and prev_id != silence_id
    try:
        if erases_issue or prev_ended:
            save_json(alarms_path, ledger)
            settle_attempt_record()
            if not publish(state):
                raise OSError("the work file could not be written")
        else:
            if not publish(state):
                raise OSError("the work file could not be written")
            save_json(alarms_path, ledger)
            settle_attempt_record()
    except OSError:
        # The work file still authorizes the previous silence
        # unless this run's write landed for that same silence.
        # A silence that ended, or one replaced by a newer silence
        # while silent stays true, leaves a stale silent: true
        # behind when the ledger-first save fails, so its
        # eligibility is invalidated, keeping its issue and id
        # for recovery. The same silence still active needs no
        # invalidation: its write landed, or the state already
        # on disk names it correctly.
        if erases_issue or prev_ended or not silent:
            invalidate_probe_eligibility()
        return 2, saved_publication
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
        if publish(cleanup):
            state = cleanup
    emit(state)
    return 0, saved_publication


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    if args != ["check"]:
        print(USAGE, file=sys.stderr)
        return 1
    return check(now())


if __name__ == "__main__":
    raise SystemExit(main())
