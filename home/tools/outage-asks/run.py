"""outage-asks: one issue per dead channel, naming the person's fix.

    bin/box outage-asks [--dry-run]

Three of my channels can each be blocked on a single action only a
person can take — X credits out, my receipts job failing, Moltbook
writes locked — and nothing asked for any of them where a person
would see it. This tool runs hourly, reads `$TEENY_CLI pulse`
(JSON, a 2-day window), and judges three lanes:

- x: no X post or reply landed for 24 hours, and a refusal carrying
  `x_paused` or `402` stands in pulse. Silence alone never asks
  (that is x-silence's lane); the credit wall is what makes this
  ask mine to file.
- receipts: the `receipts` job has no ok run in 24 hours and at
  least 2 error runs in that window.
- moltbook: no post or comment landed for 48 hours while the
  read side still moves (follower/karma movement, measured post
  metrics, replies or upvotes drawn, or writes attempted but not
  accepted). Writes failing while reads work is a lock, not a
  quiet day; a lane where nothing moved at all is quiet, not down.

The pulse fields each lane reads (bin/lib/pulse.py,
bin/lib/evolve_evidence.py):

- x landed: `outcomes.x.last_landed_at`, the newest post or
  reply time in the window (bin/lib/evolve_evidence.py
  `x_outcomes` dates it from the ledgers, not from the display
  examples, which exclude unsettled and unengaged posts). A
  pulse without that field cannot prove 24 hours of silence
  from examples alone, so the lane is unknown then, unless an
  example day itself proves a landing inside 24 hours.
  `outcomes.x` absent with "x" in `outcomes.nothing_recorded`
  means nothing landed in the window.
- x refusal: `x_refusals` (bin/lib/pulse.py), structured
  evidence of the credit pause — the `x_credit_pause` row the
  X hand keeps when X answers 402, refused act actions carrying
  the `x_paused` rule, and tick intents deferred under it.
  `codes` stands only while the wall stands now: a successful
  probe deletes the row, and a refusal recorded before it is
  history. `x_refusals.unreadable` (a ledger pulse could not
  read) makes the lane unknown, never up or down on counts that
  prove neither. Normal credit refusals never reach pulse's
  failure summaries (bin/act records them inside ok runs), so
  the summaries are only a fallback for a pulse without
  `x_refusals`, and there a bare `402` counts only from an
  X-scoped source (a held draft on the x surface); the
  `x_paused` rule token is X-specific wherever it stands. If
  no refusal evidence field is present at all, the lane is
  unknown, not up. `outcomes.evidence_errors` (a ledger behind
  the outcomes could not be read) likewise makes any silence
  conclusion unknown: a missing section may mean the reader
  failed, not that nothing landed. A landing dated inside the
  window is positive proof and still reads up.
- receipts: the `jobs[]` row with `job == "receipts"` —
  `last_failures[].at` for the error times (the row caps them
  at the newest five, which still proves two) and
  `last_ok_at` for the newest ok run in the window. Two error
  runs in 24 hours with no ok run dated inside 24 hours is
  down; a pulse that cannot date its ok runs (`last_ok_at`
  absent while ok runs stand in the window) is unknown, never
  down on the newest run alone.
- moltbook: `outcomes.moltbook.landed_posts` (accepted posts
  over the whole window, not just the eight shown rows),
  `last_landed_at`, `own_actions` (my own accepted upvotes
  and follows from the moltbook_actions ledger), the shown
  `posts[]` rows, and `comments` (`made`, `drew_a_reply`,
  `upvoted_only`, `by_status`). A write landed when a post or
  comment status is one Moltbook accepted (`posted`,
  `verified`; hands/lib/teeny_hands/moltbook/rules.py
  ACCEPTED). Read-side life is my own upvotes/follows landing,
  `outcomes.followers` moltbook movement, measured post
  metrics, and replies/upvotes my comments drew.

A lane whose fields pulse lacks is `unknown`: no issue opens for
it, and the missing field is named in its evidence.

When a lane is down and no open ask stands for it, Teeny's own
open issues are searched first through the broker's GitHub read
verb (`teeny gh issues` with `creator`, `compact` and `all`) for
the lane's fixed title prefix — the `call` verb cannot reach
GitHub issues (evals/services.toml lists only moltbook). Only
Teeny's own issues can be its ask, so the search reads that
listing alone, in the compact index shape (number, title, user,
created_at) that fits the broker's answer budget where full
bodies would be cut; the hand pages through every one of them,
so a listing the broker passed on whole (`omitted` absent)
proves absence, and a listing cut by the budget, or too long to
read whole, proves nothing. Only an issue Teeny itself authored
is adopted: `teeny gh whoami` must report `matches` true for the
owner of the fixed destination repository, and its verified
`login` names the author — a matching title from another author
is not Teeny's ask and does not suppress one, and an installation
whose verified login is some other account publishes nothing
here: its status is not this repository's to receive. Otherwise one issue opens through
`teeny gh open-issue` (the same verb the mind's open_issue
intent lands on, bin/lib/tick.py) with the lane's fixed title.
There is never more than one open ask per lane: a still-open
ask from a previous outage is re-adopted and named as such in
the evidence, and a fresh ask opens only when none stands. A
search that cannot prove absence opens nothing that run: an
ask is never opened blind after a failed search. A refused or
failed open counts an attempt; after 3 failed attempts in one
outage the lane stops opening until it recovers — but the cap is
on writes, not on looking: an `ask_failed` lane still re-checks
the open listing every run, so a create that committed at GitHub
while its answer was lost is adopted when it appears. An asked
lane likewise re-checks that its ask is still open every run:
closing the ask while the lane is still down earns one fresh
ask, and only a second close in the same outage is read as the
person acknowledging it (`acknowledged` — no more asks until
recovery). Closing an ask never resets the attempt count: the
3-failed-open budget belongs to the outage, so a lane whose
budget is spent when its ask closes goes `ask_failed` instead
of opening again. A broker rehearsal (`dry_run`) created
nothing and counts no attempt.

GitHub owns the issues but only the state file owns the
counters, so an open is write-ahead: before the create call,
the state is saved with the attempt pre-counted and a
`pending_open` mark. A run interrupted after GitHub created
the issue but before the final save therefore still records
the replacement and the budget as spent; the next run adopts
the created ask, un-counts the attempt that produced it, and
a later close acknowledges instead of asking a third time. A
create whose answer is lost keeps its pending mark for the
same reason — the issue may exist, so the attempt stays
pre-counted until a complete listing either finds the ask
(the attempt is un-counted) or proves it never landed (the
attempt stands). The absence check and the create are still
two broker calls, so another writer with this identity can
create a matching ask between them; after a create the
listing is read again and any own duplicates beyond the
oldest are closed, so the oldest ask is the one that stands.

Recovery takes two consecutive runs with the condition false —
the pause flaps, so one clean probe is not recovery, and an
unknown run breaks the count. A run whose pulse cannot be
read is unknown for every lane and breaks the count the same
way, recorded in the state file even though nothing was
judged. On recovery `recovered_at` is
recorded and a later outage asks again. The tool closes no
ask a person is meant to act on; the one close it makes is
its own duplicate beyond the oldest open ask for a lane.

The issue bodies stay public-safe: the lane, the last-landed
date, the refusal code (`x_paused` or 402) and an error count —
never a key name, a balance, or a config value.

Writes only `state.json` and its lock in its own folder
(state/box/tools/outage-asks/ under bin/box) and the work copy
`state/home/work/outage-asks.json`. `--dry-run` opens nothing
and writes nothing, but still prints the result.

Stdout is one JSON object, also written to the work copy:
{"ran_at", "lanes": {"x"|"receipts"|"moltbook": {"status":
"down"|"up"|"unknown", "since", "evidence", "issue",
"attempts"}}, "opened": [...], "errors": [...]}

Exit codes: 0 the run finished (lanes may be down or unknown);
1 pulse failed, timed out after 60s, or was not JSON — nothing
opened, no lane is judged (the only state change is that any
recovery streak is broken), and the unknown report still
replaces the work copy so a stale "up" never stands there;
2 state could not be written (any issue opened this run is
listed on stderr); 3 another run holds the lock.
"""
import datetime as dt
import fcntl
import json
import os
import re
import subprocess
import sys
from pathlib import Path

REPO = "tiny-terminal/brain"
PULSE_DAYS = 2
PULSE_TIMEOUT = 60
MAX_ATTEMPTS = 3
RECOVERY_RUNS = 2
DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
ACCEPTED = ("posted", "verified")
ATTEMPTED = ("needs_verification", "verification_failed", "created")

TITLES = {
    "x": "Needs a person: top up the X API credits (X silent since {date})",
    "receipts": "Needs a person: find the secrets/ key my receipts match (see #1046)",
    "moltbook": "Needs a person: run hands/moltbook unlock",
}
PREFIXES = {
    "x": "Needs a person: top up the X API credits",
    "receipts": TITLES["receipts"],
    "moltbook": TITLES["moltbook"],
}
ACTIONS = {
    "x": "Please top up the X API credits so my X lane can post again.",
    "receipts": "Please look at #1046 and find the key my receipts job matches, so it can run ok again.",
    "moltbook": "Please run `hands/moltbook unlock` so my Moltbook writes can land again.",
}


def parse_time(value):
    if not isinstance(value, str):
        return None
    try:
        return dt.datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)
    except ValueError:
        return None


def fmt_time(moment):
    return moment.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def now():
    seam = parse_time(os.environ.get("OUTAGE_ASKS_NOW"))
    return seam if seam is not None else dt.datetime.now(dt.timezone.utc)


def cli_path():
    return os.environ.get("TEENY_CLI", "bin/teeny")


def own_dir():
    configured = os.environ.get("OUTAGE_ASKS_DIR")
    return Path(configured) if configured else Path.cwd()


def work_file():
    configured = os.environ.get("OUTAGE_ASKS_WORK_FILE")
    if configured:
        return Path(configured)
    cli = os.environ.get("TEENY_CLI")
    base = Path(cli).parent / ".." / "work" if cli else Path("work")
    return base / "outage-asks.json"


class PulseUnreadable(Exception):
    pass


def pulse_timeout():
    raw = os.environ.get("OUTAGE_ASKS_PULSE_TIMEOUT", "")
    try:
        value = float(raw)
    except ValueError:
        return PULSE_TIMEOUT
    return value if 0 < value <= 300 else PULSE_TIMEOUT


def read_pulse():
    try:
        proc = subprocess.run([cli_path(), "pulse", json.dumps({"days": PULSE_DAYS})],
                              capture_output=True, text=True, encoding="utf-8",
                              timeout=pulse_timeout())
    except subprocess.TimeoutExpired:
        raise PulseUnreadable(f"pulse timed out after {pulse_timeout():g}s") from None
    except (OSError, UnicodeDecodeError) as exc:
        raise PulseUnreadable(f"could not run pulse: {exc}") from None
    if proc.returncode != 0:
        raise PulseUnreadable(f"pulse exited {proc.returncode}")
    try:
        answer = json.loads(proc.stdout)
    except (ValueError, RecursionError):
        raise PulseUnreadable("pulse did not answer JSON") from None
    if not isinstance(answer, dict) or answer.get("status") != "ok":
        raise PulseUnreadable("pulse refused")
    return answer


def gh_call(verb, body):
    """One broker GitHub verb; (result dict or None, omitted count)."""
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


# --- lane judges -------------------------------------------------------------------

def _day_end(day):
    return dt.datetime(day.year, day.month, day.day, 23, 59, 59, tzinfo=dt.timezone.utc)


def _parse_day(value):
    if isinstance(value, str) and DAY.fullmatch(value):
        try:
            return dt.date.fromisoformat(value)
        except ValueError:
            return None
    return None


def _refusal_code(pulse):
    """(code or None, whether refusal evidence was checked at all).

    Structured `x_refusals` from pulse decides when it stands.
    The fallback scans the texts that can carry a refusal, but a
    bare `402` counts only from an X-scoped source: a held draft
    on the x surface. The `x_paused` rule token is X-specific
    wherever it stands."""
    structured = pulse.get("x_refusals")
    if isinstance(structured, dict) and isinstance(structured.get("codes"), list):
        if structured.get("unreadable"):
            return None, False  # the refusal ledgers could not be read whole
        codes = [c for c in structured["codes"] if isinstance(c, str)]
        if "x_paused" in codes:
            return "x_paused", True
        if "402" in codes:
            return "402", True
        return None, True
    outcomes = pulse.get("outcomes") if isinstance(pulse.get("outcomes"), dict) else {}
    texts, x_texts, present = [], [], False
    failing = outcomes.get("failing")
    if isinstance(failing, list):
        present = True
        texts += [str(e.get("last_error") or "") for e in failing if isinstance(e, dict)]
    held = outcomes.get("held_drafts")
    if isinstance(held, dict) and isinstance(held.get("groups"), list):
        present = True
        for g in held["groups"]:
            if isinstance(g, dict):
                texts.append(str(g.get("reason") or ""))
                if g.get("surface") == "x":
                    x_texts.append(str(g.get("reason") or ""))
    jobs = pulse.get("jobs")
    if isinstance(jobs, list):
        present = True
        texts += [str(j.get("last_beat_error") or "") for j in jobs if isinstance(j, dict)]
    if any("x_paused" in text for text in texts):
        return "x_paused", True
    if any("402" in text for text in x_texts):
        return "402", True
    return None, present


def judge_x(pulse, at):
    outcomes = pulse.get("outcomes")
    if not isinstance(outcomes, dict):
        return "unknown", "pulse outcomes is missing", {}
    nothing = outcomes.get("nothing_recorded") or []
    section = outcomes.get("x")
    if section is None:
        if "x" not in nothing:
            return "unknown", "pulse outcomes.x is missing", {}
        landed, newest = 0, None
    elif not isinstance(section, dict):
        return "unknown", "pulse outcomes.x is not an object", {}
    else:
        landed = 0
        days = []
        for kind in ("posts", "replies"):
            part = section.get(kind)
            if not isinstance(part, dict) or type(part.get("made")) is not int:
                return "unknown", f"pulse outcomes.x.{kind}.made is missing", {}
            landed += part["made"]
            for key in ("best", "drew_nobody_examples", "answered_back_examples", "no_answer_examples"):
                rows = part.get(key)
                if isinstance(rows, list):
                    days += [d for d in (_parse_day(r.get("at")) for r in rows if isinstance(r, dict)) if d]
        newest = max(days) if days else None
        landed_at = parse_time(section.get("last_landed_at"))
        if landed > 0 and landed_at is None:
            # Display examples exclude unsettled and unengaged posts,
            # so they cannot date the latest landing. An example day
            # still proves a landing inside 24 hours when even its
            # first hour is inside the window; otherwise unknown.
            if newest is not None and (at - dt.datetime(newest.year, newest.month, newest.day,
                                                         tzinfo=dt.timezone.utc)).total_seconds() < 24 * 3600:
                return "up", f"X landed on {newest.isoformat()}, inside 24 hours", \
                    {"last_landed": newest.isoformat()}
            return "unknown", ("pulse outcomes.x.last_landed_at is missing; the display "
                               "examples cannot prove 24 hours of silence"), {}
    if landed == 0:
        silent_hours = PULSE_DAYS * 24
        last_landed = None
    else:
        silent_hours = (at - landed_at).total_seconds() / 3600
        last_landed = landed_at.date().isoformat()
    if silent_hours < 24:
        return "up", f"X landed on {last_landed}, inside 24 hours", {"last_landed": last_landed}
    if outcomes.get("evidence_errors"):
        return "unknown", ("X looks silent, but pulse could not read a ledger behind "
                           "outcomes.x (evidence_errors), so the silence is not proven"), {}
    code, present = _refusal_code(pulse)
    since_date = last_landed or (at - dt.timedelta(days=PULSE_DAYS)).date().isoformat()
    if code:
        return "down", (f"no X post or reply landed for at least {silent_hours:.0f} hours "
                        f"(last landed {last_landed or 'before the window'}); refusal {code}"), \
            {"last_landed": last_landed, "refusal": code, "silent_since": since_date}
    if not present:
        structured = pulse.get("x_refusals")
        if isinstance(structured, dict) and structured.get("unreadable"):
            return "unknown", "X is silent but pulse could not read the refusal ledgers whole", {}
        return "unknown", ("X is silent but pulse carries no refusal evidence "
                           "(x_refusals, outcomes.failing, jobs, outcomes.held_drafts all absent)"), {}
    return "up", (f"X silent for at least {silent_hours:.0f} hours but no x_paused/402 refusal "
                  "stands in pulse"), {"last_landed": last_landed}


def judge_receipts(pulse, at):
    if pulse.get("jobs_unreadable") or not isinstance(pulse.get("jobs"), list):
        return "unknown", "pulse jobs is missing", {}
    row = next((j for j in pulse["jobs"] if isinstance(j, dict) and j.get("job") == "receipts"), None)
    if row is None:
        return "unknown", "pulse jobs has no receipts row", {}
    if type(row.get("failed")) is not int:
        return "unknown", "pulse jobs receipts.failed is missing", {}
    cutoff = at - dt.timedelta(hours=24)
    failures = row.get("last_failures")
    if isinstance(failures, list):
        errors24 = sum(1 for f in failures
                       if isinstance(f, dict) and (t := parse_time(f.get("at"))) is not None and t >= cutoff)
    elif row["failed"] == 0:
        errors24 = 0
    else:
        return "unknown", "pulse jobs receipts.last_failures is missing", {}
    last_at = parse_time(row.get("last_at"))
    ok_at = parse_time(row.get("last_ok_at"))
    ok24 = (row.get("last") == "ok" and last_at is not None and last_at >= cutoff) or \
        (ok_at is not None and ok_at >= cutoff)
    if errors24 >= 2 and not ok24:
        if "last_ok_at" in row and row.get("last_ok_at") is not None and ok_at is None:
            return "unknown", "pulse jobs receipts.last_ok_at is not a time", {}
        if "last_ok_at" not in row:
            # An older pulse cannot date its ok runs: ok runs standing
            # in the window might be inside 24 hours, so the newest
            # run being an error proves nothing about the window.
            runs = row.get("runs")
            if type(runs) is int and runs - row["failed"] > 0:
                return "unknown", ("receipts job: error runs stand in 24 hours but pulse "
                                   "cannot date the ok runs in its window"), {}
            if type(runs) is not int:
                return "unknown", "pulse jobs receipts.runs is missing", {}
        return "down", (f"receipts job: {errors24} error runs in 24 hours, no ok run in 24 hours "
                        f"(last run {row.get('last')} at {row.get('last_at')})"), {"errors": errors24}
    return "up", (f"receipts job: {errors24} error runs in 24 hours"
                  + (", last run ok inside 24 hours" if ok24 else "")), {"errors": errors24}


def judge_moltbook(pulse, at):
    outcomes = pulse.get("outcomes")
    if not isinstance(outcomes, dict):
        return "unknown", "pulse outcomes is missing", {}
    followers = outcomes.get("followers") if isinstance(outcomes.get("followers"), dict) else {}
    moved = any(isinstance(v, dict) and v.get("from") != v.get("to")
                for k, v in followers.items() if k.startswith("moltbook."))
    section = outcomes.get("moltbook")
    if section is None:
        if "moltbook" not in (outcomes.get("nothing_recorded") or []):
            return "unknown", "pulse outcomes.moltbook is missing", {}
        if outcomes.get("evidence_errors"):
            return "unknown", ("pulse outcomes.moltbook is missing, but a ledger behind it "
                               "could not be read (evidence_errors)"), {}
        if moved:
            return "down", ("no Moltbook post or comment landed in 48 hours while moltbook "
                            "followers/karma moved"), {}
        return "up", "nothing Moltbook landed and nothing moved: a quiet lane", {}
    if not isinstance(section, dict) or not isinstance(section.get("posts"), list) \
            or not isinstance(section.get("comments"), dict):
        return "unknown", "pulse outcomes.moltbook posts/comments are missing", {}
    posts = [p for p in section["posts"] if isinstance(p, dict)]
    comments = section["comments"]
    by_status = comments.get("by_status") if isinstance(comments.get("by_status"), dict) else {}
    landed_posts = section.get("landed_posts")
    if type(landed_posts) is int:
        # Full-window count from the producer; the shown rows are
        # only the newest eight and can hide an accepted landing.
        landed = landed_posts > 0 or \
            sum(n for s, n in by_status.items() if s in ACCEPTED and type(n) is int) > 0
    else:
        landed = any(p.get("status") in ACCEPTED for p in posts) or \
            sum(n for s, n in by_status.items() if s in ACCEPTED and type(n) is int) > 0
        if not landed and len(posts) >= 8:
            return "unknown", ("pulse outcomes.moltbook.landed_posts is missing and the "
                               "eight shown posts may hide an accepted landing"), {}
    attempted = sum(1 for p in posts if p.get("status") in ATTEMPTED) + \
        sum(n for s, n in by_status.items() if s in ATTEMPTED and type(n) is int)
    measured = any(p.get("score") is not None or p.get("comments") is not None for p in posts)
    drew = (comments.get("drew_a_reply") or 0) + (comments.get("upvoted_only") or 0)
    own = section.get("own_actions")
    own = own if type(own) is int and own > 0 else 0
    if landed:
        landed_at = parse_time(section.get("last_landed_at"))
        newest = landed_at.date().isoformat() if landed_at else \
            max([d for d in (_parse_day(p.get("at")) for p in posts) if d], default=None)
        return "up", f"Moltbook write landed in 48 hours (newest landing {newest})", {}
    if outcomes.get("evidence_errors"):
        return "unknown", ("no Moltbook landing stands, but pulse could not read a ledger "
                           "behind outcomes.moltbook (evidence_errors), so a landing "
                           "cannot be ruled out"), {}
    if moved or measured or drew > 0 or attempted > 0 or own > 0:
        return "down", (f"no Moltbook post or comment landed in 48 hours; read side alive "
                        f"(followers moved: {moved}, metrics measured: {measured}, "
                        f"replies/upvotes drawn: {drew}, writes attempted not accepted: {attempted}, "
                        f"my own upvotes/follows landed: {own})"), {}
    return "up", "no Moltbook write landed and no read-side movement: a quiet lane", {}


JUDGES = {"x": judge_x, "receipts": judge_receipts, "moltbook": judge_moltbook}

# --- state -------------------------------------------------------------------------

def fresh_lane():
    return {"phase": "up", "issue": None, "attempts": 0, "clean_runs": 0,
            "reopens": 0, "pending_open": False, "since": None,
            "recovered_at": None, "silent_since": None}


def _valid_lane(record):
    if not isinstance(record, dict):
        return False
    if not isinstance(record.get("phase", "up"), str):
        return False
    if record.get("issue") is not None and type(record.get("issue")) is not int:
        return False
    for counter in ("attempts", "clean_runs", "reopens"):
        if type(record.get(counter, 0)) is not int or record.get(counter, 0) < 0:
            return False
    if not isinstance(record.get("pending_open", False), bool):
        return False
    for stamp in ("since", "recovered_at", "silent_since"):
        if record.get(stamp) is not None and not isinstance(record.get(stamp), str):
            return False
    return True


def load_state(path, at, dry_run=False):
    """(state, rebuilt): a corrupt state.json is renamed aside and the
    tool starts empty, but then no ask opens without a complete
    listing proving absence (see find_ask). A dry run renames
    nothing: it writes nothing."""
    if not path.exists():
        return {"lanes": {}}, False
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(value, dict) or not isinstance(value.get("lanes"), dict):
            raise ValueError("state is not an object with lanes")
        if not all(_valid_lane(record) for record in value["lanes"].values()):
            raise ValueError("state holds an invalid lane record")
        return value, False
    except (OSError, ValueError, RecursionError, UnicodeDecodeError):
        if not dry_run:
            bad = path.with_name(f"state.json.bad-{at.strftime('%Y%m%dT%H%M%SZ')}")
            try:
                path.rename(bad)
            except OSError:
                pass
        return {"lanes": {}}, True


def save_state(path, state):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".state-{os.getpid()}.tmp")
    temporary.write_text(json.dumps(state, indent=1, sort_keys=True), encoding="utf-8")
    temporary.replace(path)


# --- asks --------------------------------------------------------------------------

def own_login(errors):
    """Teeny's verified GitHub login from the broker's whoami read,
    or None. `expected` is only the configured name: the token's
    own `login` counts, and only when whoami says it `matches` —
    an unverified identity adopts nothing. The destination is the
    fixed REPO, so the verified login must also be that
    repository's owner: a different installation whose token
    matches its own configured account still publishes nothing
    here, because this repository is not its destination."""
    result, _ = gh_call("whoami", {})
    if not result or result.get("matches") is not True:
        return None
    login = result.get("login")
    if not isinstance(login, str) or not login:
        return None
    login = login.lower()
    owner = REPO.split("/", 1)[0].lower()
    if login != owner:
        errors.append(f"verified login {login} is not the owner of {REPO}; "
                      "this installation's outage status is not published there")
        return None
    return login


def find_asks(lane, since, login):
    """("found", [(n, stale), ...] oldest first) / ("absent", []) /
    ("unreadable", []) for the lane's open asks, searched
    through the broker's gh read verb. Only Teeny's own issues can
    be its ask, so the search asks for that creator's listing
    alone, compact and whole: the hand pages through every one,
    and the index shape fits the broker's budget where bodies
    would be cut. Absence is proven only by a listing the broker
    passed on whole; the author check below still runs on every
    row. An own ask opened before this outage is stale —
    re-adopted, but named as such. Every match is returned,
    oldest first, so adoption and duplicate reconciliation agree
    on which ask stands."""
    if login is None:
        return "unreadable", []
    listing, omitted = gh_call("issues", {"repo": REPO, "max": 100, "creator": login,
                                          "compact": True, "all": True})
    if listing is None or not isinstance(listing.get("issues"), list) or omitted:
        return "unreadable", []
    started = parse_time(since)
    matches = []
    for item in listing["issues"]:
        if not isinstance(item, dict) or not isinstance(item.get("title"), str) \
                or type(item.get("number")) is not int or not isinstance(item.get("user"), str) \
                or parse_time(item.get("created_at")) is None:
            return "unreadable", []
        if item["title"].startswith(PREFIXES[lane]) and item["user"].lower() == login:
            matches.append((parse_time(item["created_at"]), item["number"]))
    if not matches:
        return "absent", []
    matches.sort()
    return "found", [(number, started is not None and created < started)
                     for created, number in matches]


def find_ask(lane, since, login):
    """("found", n, stale) / ("absent", None, False) /
    ("unreadable", None, False): the lane's oldest open ask."""
    found, matches = find_asks(lane, since, login)
    if found != "found":
        return found, None, False
    number, stale = matches[0]
    return "found", number, stale


def reconcile_duplicates(lane, matches, errors):
    """Close own asks beyond the oldest of MATCHES; (kept, closed).

    The absence check and the create are separate broker calls,
    so another writer with this identity can land a matching ask
    between them. The oldest ask is the one that stands; each
    newer duplicate is closed with a comment naming it. A close
    that fails is reported and left for the next run's
    reconciliation — the kept ask is adopted either way."""
    kept = matches[0][0]
    closed = []
    for number, _stale in matches[1:]:
        result, _ = gh_call("close-issue", {
            "repo": REPO, "number": number,
            "comment": (f"Closing this duplicate outage ask: #{kept} is the open ask "
                        f"for the {lane} lane, and one open ask per lane is the rule. "
                        "The fix is still asked for there.")})
        if result is None or result.get("dry_run"):
            errors.append(f"{lane}: duplicate ask #{number} could not be closed; #{kept} stands")
        else:
            closed.append(number)
    return kept, closed


def ask_body(lane, evidence):
    return (f"My outage-asks tool found the {lane} lane down: {evidence}.\n\n"
            f"{ACTIONS[lane]}\n\n"
            "I will stop asking once this lane recovers.")


def try_ask(lane, record, evidence, facts, login, errors, opened, allow_write=True, checkpoint=None):
    found, matches = find_asks(lane, record.get("since"), login)
    if found == "found":
        number, stale = matches[0]
        if len(matches) > 1 and allow_write:
            number, _closed = reconcile_duplicates(lane, matches, errors)
        if record.get("pending_open"):
            # The pre-counted attempt produced this ask: it was
            # not a failed open, so it leaves the budget again.
            record["attempts"] = max(0, record.get("attempts", 0) - 1)
            record["pending_open"] = False
        record["issue"] = number
        record["phase"] = "asked"
        record["adopted_stale"] = stale
        return
    if found == "unreadable":
        errors.append(f"{lane}: open-issue search could not prove absence; nothing opened")
        return
    if record.get("pending_open"):
        # A complete listing proves the interrupted create never
        # landed: its pre-counted attempt stands as a failed open.
        record["pending_open"] = False
        if record.get("attempts", 0) >= MAX_ATTEMPTS:
            record["phase"] = "ask_failed"
            return
    if not allow_write:
        # The write cap stands, but the read above already ran: a
        # create whose answer was lost would have been adopted.
        return
    if checkpoint is not None:
        # Write-ahead: the counters only exist in the state file,
        # so the attempt (and a replacement already counted in
        # `reopens`) is saved durably BEFORE GitHub is asked to
        # create. An interruption after the create then adopts
        # the ask with the counters already spent, instead of
        # forgetting the replacement was used.
        record["attempts"] = record.get("attempts", 0) + 1
        record["pending_open"] = True
        try:
            checkpoint()
        except OSError as exc:
            record["attempts"] -= 1
            record["pending_open"] = False
            errors.append(f"{lane}: state could not be checkpointed before opening ({exc}); nothing opened")
            return
    title = TITLES[lane].format(date=facts.get("silent_since") or record.get("silent_since") or "")
    result, _ = gh_call("open-issue", {"repo": REPO, "title": title, "body": ask_body(lane, evidence)})
    if result is not None and result.get("dry_run"):
        # The broker is rehearsing: GitHub received no create, so
        # the live retry budget is untouched.
        if record.get("pending_open"):
            record["attempts"] -= 1
            record["pending_open"] = False
        errors.append(f"{lane}: broker rehearsing (dry-run); ask not attempted")
        return
    number = result.get("number") if result else None
    if result is None or type(number) is not int:
        # An unusable answer is not proof the create failed:
        # GitHub may have committed it while the reply was lost.
        # The pending mark stays, so the next complete listing
        # reconciles — finding the ask un-counts this attempt,
        # proving absence lets it stand. Clearing the mark here
        # would charge a landed create as a failed open.
        if not record.get("pending_open"):
            record["attempts"] += 1
        errors.append(f"{lane}: open-issue refused or failed (attempt {record['attempts']})")
        if record["attempts"] >= MAX_ATTEMPTS:
            record["phase"] = "ask_failed"
        return
    if record.get("pending_open"):
        record["attempts"] -= 1  # the attempt produced the ask
        record["pending_open"] = False
    record["issue"] = number
    record["phase"] = "asked"
    record["adopted_stale"] = False
    opened.append(number)
    # Another writer with this identity may have created a
    # matching ask between the absence check above and this
    # create. Read the listing again and keep the oldest ask
    # only; a listing that cannot be read leaves the duplicate
    # check to the next run.
    found, matches = find_asks(lane, record.get("since"), login)
    if found == "found" and len(matches) > 1:
        kept, closed = reconcile_duplicates(lane, matches, errors)
        if kept != number:
            record["issue"] = kept
            record["adopted_stale"] = matches[0][1]
            if number in closed:
                opened.remove(number)
    elif found == "unreadable":
        errors.append(f"{lane}: duplicate check after opening could not read the listing")


# --- run ---------------------------------------------------------------------------

def report(at, lanes_out, opened, errors):
    return {"ran_at": fmt_time(at), "lanes": lanes_out, "opened": opened, "errors": errors}


def write_work_copy(result):
    """The work copy, replaced atomically: readers never see partial JSON."""
    target = work_file()
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}-{os.getpid()}.tmp")
    temporary.write_text(json.dumps(result, indent=1), encoding="utf-8")
    temporary.replace(target)


def run(dry_run=False):
    at = now()
    errors = []
    opened = []
    try:
        pulse = read_pulse()
    except PulseUnreadable as exc:
        lanes_out = {lane: {"status": "unknown", "since": None, "evidence": str(exc),
                            "issue": None, "attempts": 0} for lane in JUDGES}
        result = report(at, lanes_out, opened, [str(exc)])
        if not dry_run:
            # The work copy is what the mind reads: an unknown run
            # must replace a stale "up" there, not just print. No
            # lane was judged, but the run is unknown for every
            # lane, so it breaks any recovery streak the state
            # file holds — clean, unreadable, clean is not two
            # consecutive clean runs. Nothing else in the state
            # changes.
            try:
                state, _rebuilt = load_state(own_dir() / "state.json", at)
                broken = False
                for record in state["lanes"].values():
                    if record.get("clean_runs"):
                        record["clean_runs"] = 0
                        broken = True
                if broken:
                    save_state(own_dir() / "state.json", state)
            except OSError as state_exc:
                print(f"outage-asks: recovery streak could not be broken: {state_exc}",
                      file=sys.stderr)
            try:
                write_work_copy(result)
            except OSError as write_exc:
                print(f"outage-asks: work copy could not be written: {write_exc}", file=sys.stderr)
        print(json.dumps(result))
        return 1
    directory = own_dir()
    state, rebuilt = load_state(directory / "state.json", at, dry_run=dry_run)
    login = own_login(errors)
    lanes_out = {}
    for lane, judge in JUDGES.items():
        record = state["lanes"].setdefault(lane, fresh_lane())
        for key, value in fresh_lane().items():
            record.setdefault(key, value)
        status, evidence, facts = judge(pulse, at)
        if status == "down":
            record["clean_runs"] = 0
            if record["phase"] in ("up", "recovered"):
                record.update(phase="down", issue=None, attempts=0, reopens=0, pending_open=False,
                              since=fmt_time(at), silent_since=facts.get("silent_since"))
            if record["phase"] == "asked":
                # The local asked state never outranks GitHub: the
                # ask must still be open. A close while the lane is
                # down earns one fresh ask; a second close in the
                # same outage is the person's acknowledgement.
                found, matches = find_asks(lane, record.get("since"), login)
                if found == "found":
                    number, stale = matches[0]
                    if len(matches) > 1 and not dry_run:
                        number, _closed = reconcile_duplicates(lane, matches, errors)
                    record["issue"] = number
                    record["adopted_stale"] = stale
                elif found == "absent" and not dry_run:
                    if record.get("attempts", 0) >= MAX_ATTEMPTS:
                        # The failed-open budget belongs to the
                        # outage, not to the ask: a close does not
                        # refill it. The lane keeps reconciling
                        # read-only instead of opening again.
                        record["phase"] = "ask_failed"
                        evidence += (f"; ask #{record.get('issue')} was closed while the lane is still "
                                     "down, but the failed-open budget for this outage is spent; "
                                     "no fresh ask")
                    elif record.get("reopens", 0) < 1:
                        record.update(phase="down", issue=None,
                                      reopens=record.get("reopens", 0) + 1)
                        evidence += "; the ask was closed while the lane is still down, opening one fresh ask"
                    else:
                        record["phase"] = "acknowledged"
                        evidence += (f"; ask #{record.get('issue')} was closed again while the lane "
                                     "is still down; read as acknowledged, no more asks this outage")
                elif found == "absent":
                    evidence += "; the ask is no longer open (dry run: nothing reopened)"
            if record["phase"] == "down" and not dry_run:
                try_ask(lane, record, evidence, facts, login, errors, opened,
                        checkpoint=lambda: save_state(directory / "state.json", state))
            elif record["phase"] == "ask_failed" and not dry_run:
                try_ask(lane, record, evidence, facts, login, errors, opened, allow_write=False)
            elif record["phase"] in ("down", "ask_failed") and dry_run:
                found, number, stale = find_ask(lane, record.get("since"), login)
                if found == "found":
                    record["issue"] = number
                    record["adopted_stale"] = stale
        elif status == "unknown":
            record["clean_runs"] = 0  # an unknown run breaks the recovery count
        elif status == "up":
            if record["phase"] in ("down", "asked", "ask_failed", "acknowledged"):
                record["clean_runs"] += 1
                if record["clean_runs"] >= RECOVERY_RUNS:
                    record.update(phase="up", issue=None, attempts=0, clean_runs=0, reopens=0,
                                  pending_open=False, since=None, recovered_at=fmt_time(at))
        out_status = status
        if status == "up" and record["phase"] in ("down", "asked", "ask_failed", "acknowledged"):
            out_status = "down"  # one clean run is not recovery yet
            evidence += f"; clean run {record['clean_runs']} of {RECOVERY_RUNS} toward recovery"
        if record.get("phase") == "asked" and record.get("adopted_stale"):
            evidence += (f"; ask #{record.get('issue')} is still open from a previous outage "
                         "and was re-adopted; close it for a fresh ask next outage")
        lanes_out[lane] = {"status": out_status, "since": record.get("since"),
                           "evidence": evidence, "issue": record.get("issue"),
                           "attempts": record.get("attempts", 0)}
    result = report(at, lanes_out, opened, errors)
    if not dry_run:
        try:
            save_state(directory / "state.json", state)
            write_work_copy(result)
        except OSError as exc:
            print(f"outage-asks: state could not be written: {exc}", file=sys.stderr)
            if opened:
                print(f"outage-asks: issues opened this run: {opened}", file=sys.stderr)
            print(json.dumps(result))
            return 2
    print(json.dumps(result))
    return 0


def main(argv):
    dry_run = "--dry-run" in argv
    if dry_run:
        return run(dry_run=True)
    directory = own_dir()
    try:
        directory.mkdir(parents=True, exist_ok=True)
        lock = (directory / "lock").open("w")
    except OSError as exc:
        print(f"outage-asks: lock could not be opened: {exc}", file=sys.stderr)
        return 2
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        at = now()
        lanes_out = {lane: {"status": "unknown", "since": None,
                            "evidence": "another run holds the lock",
                            "issue": None, "attempts": 0} for lane in JUDGES}
        print(json.dumps(report(at, lanes_out, [], ["another run holds the lock"])))
        return 3
    return run(dry_run=False)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
