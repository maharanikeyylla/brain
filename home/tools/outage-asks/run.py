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

- x landed: `outcomes.x.posts.made` / `outcomes.x.replies.made`
  in the window, dated by the newest `at` day among the example
  rows (`best`, `drew_nobody_examples`, `answered_back_examples`,
  `no_answer_examples`). `outcomes.x` absent with "x" in
  `outcomes.nothing_recorded` means nothing landed in the window.
- x refusal: pulse carries no dedicated refusal field, so the
  texts that can carry one are scanned — `outcomes.failing[].
  last_error`, `jobs[].last_beat_error`, and
  `outcomes.held_drafts.groups[].reason`. If none of those fields
  is present at all, the lane is unknown, not up.
- receipts: the `jobs[]` row with `job == "receipts"` —
  `last` / `last_at` for the newest run, `last_failures[].at`
  for the error times (the row caps them at the newest five,
  which still proves two). Pulse dates only the last run, so an
  ok run in 24 hours is judged from that last run: `last ==
  "ok"` inside the window. A lane still erroring with two fresh
  failures asks even if an ok run pulse cannot date slipped in
  between them.
- moltbook: `outcomes.moltbook.posts[]` (`at`, `status`,
  `score`, `comments`) and `outcomes.moltbook.comments`
  (`made`, `drew_a_reply`, `upvoted_only`, `by_status`). A write
  landed when a post or comment status is one Moltbook accepted
  (`posted`, `verified`; hands/lib/teeny_hands/moltbook/rules.py
  ACCEPTED). Pulse carries no ledger of my own upvotes or
  follows, so read-side life is judged from what pulse does
  carry: `outcomes.followers` moltbook movement, measured post
  metrics, and replies/upvotes my comments drew.

A lane whose fields pulse lacks is `unknown`: no issue opens for
it, and the missing field is named in its evidence.

When a lane is down and no open ask stands for it, the open
issues are searched first through the broker's GitHub read verb
(`teeny gh issues`) for the lane's fixed title prefix — the
`call` verb cannot reach GitHub issues (evals/services.toml
lists only moltbook) — and a match is adopted. Otherwise one
issue opens through `teeny gh open-issue` (the same verb the
mind's open_issue intent lands on, bin/lib/tick.py) with the
lane's fixed title. There is never more than one open ask per
lane. A search that cannot prove absence opens nothing that run:
an ask is never opened blind after a failed search. A refused or
failed open counts an attempt; after 3 failed attempts in one
outage the lane stops trying until it recovers.

Recovery takes two consecutive runs with the condition false —
the pause flaps, so one clean probe is not recovery. On
recovery `recovered_at` is recorded and a later outage opens a
fresh ask. The tool never closes issues.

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
opened, state unchanged; 2 state could not be written (any
issue opened this run is listed on stderr); 3 another run
holds the lock.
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


def _refusal_texts(pulse):
    """(texts that can carry an X refusal, whether any such field stood)."""
    texts = []
    present = False
    outcomes = pulse.get("outcomes") if isinstance(pulse.get("outcomes"), dict) else {}
    failing = outcomes.get("failing")
    if isinstance(failing, list):
        present = True
        texts += [str(e.get("last_error") or "") for e in failing if isinstance(e, dict)]
    held = outcomes.get("held_drafts")
    if isinstance(held, dict) and isinstance(held.get("groups"), list):
        present = True
        texts += [str(g.get("reason") or "") for g in held["groups"] if isinstance(g, dict)]
    jobs = pulse.get("jobs")
    if isinstance(jobs, list):
        present = True
        texts += [str(j.get("last_beat_error") or "") for j in jobs if isinstance(j, dict)]
    return texts, present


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
        if landed > 0 and newest is None:
            return "unknown", "pulse x examples carry no landed day", {}
    if landed == 0:
        silent_hours = PULSE_DAYS * 24
        last_landed = None
    else:
        silent_hours = (at - _day_end(newest)).total_seconds() / 3600
        last_landed = newest.isoformat()
    if silent_hours < 24:
        return "up", f"X landed on {last_landed}, inside 24 hours", {"last_landed": last_landed}
    texts, present = _refusal_texts(pulse)
    code = None
    for text in texts:
        if "x_paused" in text:
            code = "x_paused"
            break
        if "402" in text:
            code = "402"
    since_date = last_landed or (at - dt.timedelta(days=PULSE_DAYS)).date().isoformat()
    if code:
        return "down", (f"no X post or reply landed for at least {silent_hours:.0f} hours "
                        f"(last landed {last_landed or 'before the window'}); refusal {code}"), \
            {"last_landed": last_landed, "refusal": code, "silent_since": since_date}
    if not present:
        return "unknown", ("X is silent but pulse carries no refusal field "
                           "(outcomes.failing, jobs, outcomes.held_drafts all absent)"), {}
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
    ok24 = row.get("last") == "ok" and last_at is not None and last_at >= cutoff
    if errors24 >= 2 and not ok24:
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
    landed = any(p.get("status") in ACCEPTED for p in posts) or \
        sum(n for s, n in by_status.items() if s in ACCEPTED and type(n) is int) > 0
    attempted = sum(1 for p in posts if p.get("status") in ATTEMPTED) + \
        sum(n for s, n in by_status.items() if s in ATTEMPTED and type(n) is int)
    measured = any(p.get("score") is not None or p.get("comments") is not None for p in posts)
    drew = (comments.get("drew_a_reply") or 0) + (comments.get("upvoted_only") or 0)
    if landed:
        newest = max([d for d in (_parse_day(p.get("at")) for p in posts) if d], default=None)
        return "up", f"Moltbook write landed in 48 hours (newest post {newest})", {}
    if moved or measured or drew > 0 or attempted > 0:
        return "down", (f"no Moltbook post or comment landed in 48 hours; read side alive "
                        f"(followers moved: {moved}, metrics measured: {measured}, "
                        f"replies/upvotes drawn: {drew}, writes attempted not accepted: {attempted})"), {}
    return "up", "no Moltbook write landed and no read-side movement: a quiet lane", {}


JUDGES = {"x": judge_x, "receipts": judge_receipts, "moltbook": judge_moltbook}

# --- state -------------------------------------------------------------------------

def fresh_lane():
    return {"phase": "up", "issue": None, "attempts": 0, "clean_runs": 0,
            "since": None, "recovered_at": None, "silent_since": None}


def load_state(path, at):
    """(state, rebuilt): a corrupt state.json is renamed aside and the
    tool starts empty, but then no ask opens without a complete
    listing proving absence (see find_ask)."""
    if not path.exists():
        return {"lanes": {}}, False
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(value, dict) or not isinstance(value.get("lanes"), dict):
            raise ValueError("state is not an object with lanes")
        return value, False
    except (OSError, ValueError, RecursionError, UnicodeDecodeError):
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

def find_ask(lane, since, rebuilt):
    """("found", n) / ("absent", None) / ("unreadable", None) for the
    lane's open ask, searched through the broker's gh read verb."""
    listing, omitted = gh_call("issues", {"repo": REPO, "max": 100})
    if listing is None or not isinstance(listing.get("issues"), list):
        return "unreadable", None
    for item in listing["issues"]:
        if isinstance(item, dict) and isinstance(item.get("title"), str) \
                and item["title"].startswith(PREFIXES[lane]) and type(item.get("number")) is int:
            return "found", item["number"]
    if not omitted and listing.get("complete") is True:
        return "absent", None
    if rebuilt:
        return "unreadable", None
    started = parse_time(since)
    if started is None:
        return "unreadable", None
    oldest = None
    for item in listing["issues"]:
        if not isinstance(item, dict):
            return "unreadable", None
        created = parse_time(item.get("created_at"))
        if created is None:
            return "unreadable", None
        oldest = created if oldest is None else min(oldest, created)
    # A page reaching back past this outage's start holds every ask
    # this outage could have opened.
    if oldest is not None and oldest <= started:
        return "absent", None
    return "unreadable", None


def ask_body(lane, evidence):
    return (f"My outage-asks tool found the {lane} lane down: {evidence}.\n\n"
            f"{ACTIONS[lane]}\n\n"
            "I will stop asking once this lane recovers.")


def try_ask(lane, record, evidence, facts, rebuilt, errors, opened):
    found, number = find_ask(lane, record.get("since"), rebuilt)
    if found == "found":
        record["issue"] = number
        record["phase"] = "asked"
        return
    if found == "unreadable":
        errors.append(f"{lane}: open-issue search could not prove absence; nothing opened")
        return
    title = TITLES[lane].format(date=facts.get("silent_since") or record.get("silent_since") or "")
    result, _ = gh_call("open-issue", {"repo": REPO, "title": title, "body": ask_body(lane, evidence)})
    number = result.get("number") if result else None
    if result is None or result.get("dry_run") or type(number) is not int:
        record["attempts"] += 1
        errors.append(f"{lane}: open-issue refused or failed (attempt {record['attempts']})")
        if record["attempts"] >= MAX_ATTEMPTS:
            record["phase"] = "ask_failed"
        return
    record["issue"] = number
    record["phase"] = "asked"
    opened.append(number)


# --- run ---------------------------------------------------------------------------

def report(at, lanes_out, opened, errors):
    return {"ran_at": fmt_time(at), "lanes": lanes_out, "opened": opened, "errors": errors}


def run(dry_run=False):
    at = now()
    errors = []
    opened = []
    try:
        pulse = read_pulse()
    except PulseUnreadable as exc:
        lanes_out = {lane: {"status": "unknown", "since": None, "evidence": str(exc),
                            "issue": None, "attempts": 0} for lane in JUDGES}
        print(json.dumps(report(at, lanes_out, opened, [str(exc)])))
        return 1
    directory = own_dir()
    state, rebuilt = load_state(directory / "state.json", at)
    lanes_out = {}
    for lane, judge in JUDGES.items():
        record = state["lanes"].setdefault(lane, fresh_lane())
        for key, value in fresh_lane().items():
            record.setdefault(key, value)
        status, evidence, facts = judge(pulse, at)
        if status == "down":
            record["clean_runs"] = 0
            if record["phase"] in ("up", "recovered"):
                record.update(phase="down", issue=None, attempts=0, since=fmt_time(at),
                              silent_since=facts.get("silent_since"))
            if record["phase"] == "down" and not dry_run:
                try_ask(lane, record, evidence, facts, rebuilt, errors, opened)
            elif record["phase"] == "down" and dry_run:
                found, number = find_ask(lane, record.get("since"), rebuilt)
                if found == "found":
                    record["issue"] = number
        elif status == "up":
            if record["phase"] in ("down", "asked", "ask_failed"):
                record["clean_runs"] += 1
                if record["clean_runs"] >= RECOVERY_RUNS:
                    record.update(phase="up", issue=None, attempts=0, clean_runs=0,
                                  since=None, recovered_at=fmt_time(at))
        out_status = status
        if status == "up" and record["phase"] in ("down", "asked", "ask_failed"):
            out_status = "down"  # one clean run is not recovery yet
            evidence += f"; clean run {record['clean_runs']} of {RECOVERY_RUNS} toward recovery"
        lanes_out[lane] = {"status": out_status, "since": record.get("since"),
                           "evidence": evidence, "issue": record.get("issue"),
                           "attempts": record.get("attempts", 0)}
    result = report(at, lanes_out, opened, errors)
    if not dry_run:
        try:
            save_state(directory / "state.json", state)
            target = work_file()
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps(result, indent=1), encoding="utf-8")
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
