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

Pulse counts what landed in a 7-day window and names example days, but
it carries no exact landed times, so I keep my own ledger in
alarms.json beside this file: the landed count each run saw, and the
moment the count last grew, which is when something new landed (within
one 30-minute run of the landing itself). The newest example day pulse
names also bounds that moment, so a landing the sliding window nets
against an old post ageing out is still seen. On the first run the
newest example day's end, or now when pulse names no day, is my best
reading of the last landing; I never alarm on a first run that has no
history at all.

Each run writes state/home/work/x-silence.json, which my mind reads as
work/x-silence.json, and prints the same object:

    {"checked_at": "ISO-8601Z", "silent": true, "last_landed_at": ...,
     "silent_hours": 4.2, "silence_id": ..., "issue": 1234,
     "probes": 0, "probe_missing": false}

The last two fields watch the x-silent playbook: my mind records one
probe per silence in work/x-probes.jsonl, and `probe_missing` is true
when the silence issue is more than 2 hours old and no probe line
names its id, so an ignored probe says so where my mind will see it.

The silence id is the last_landed_at the silence started from. The
issue is opened and closed through the broker's GitHub verbs
(`teeny gh open-issue` / `close-issue`), so the guard and the caps
hold it as they hold my mind. If the open fails or is refused, the
silence stays alarm_pending and the next run tries again; at most one
issue is ever opened per silence id. A corrupt alarms.json is rebuilt
empty with one line on stderr, and that run opens no issue, so a torn
file can never cause a duplicate. Closed entries older than 30 days
are dropped.

Exit codes: 0 checked (a second run that finds a fresh lock file also
exits 0, writing nothing); 2 pulse unreadable, timed out after 30s or
not JSON, or the work file could not be written — the file is then
rewritten with silent: null and the last known landing kept; 1 usage.
No model, no key. It writes only in its own folder and
state/home/work/.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = "tiny-terminal/brain"
SILENCE_AFTER = dt.timedelta(hours=6)
WINDOW_DAYS = 7
PULSE_TIMEOUT = 30
LOCK_FRESH = dt.timedelta(minutes=10)
KEEP_CLOSED = dt.timedelta(days=30)
DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
USAGE = "usage: run.py check"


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


def own_dir():
    configured = os.environ.get("X_SILENCE_DIR")
    return Path(configured) if configured else Path(__file__).resolve().parent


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
    """How many probe lines name this silence. A missing file is 0, not
    an error; a malformed line is skipped and counted on stderr."""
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
        if row["silence_id"] == silence_id:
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


def read_pulse():
    """What landed on X in the window: (count, newest example day or None).

    count is None when pulse is readable but records no landed X post
    in its window at all. Anything else wrong with the read raises
    PulseUnreadable.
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
        return None, None
    if not isinstance(section, dict):
        raise PulseUnreadable("pulse x section is not an object")
    count = 0
    days = []
    for kind in ("posts", "replies"):
        part = section.get(kind)
        if not isinstance(part, dict):
            raise PulseUnreadable(f"pulse x {kind} section is not an object")
        made = part.get("made")
        if type(made) is not int or made < 0:
            raise PulseUnreadable(f"pulse x {kind} made is not a count")
        count += made
        for key in ("best", "drew_nobody_examples", "answered_back_examples", "no_answer_examples"):
            rows = part.get(key)
            if not isinstance(rows, list):
                continue
            for row in rows:
                at = row.get("at") if isinstance(row, dict) else None
                if isinstance(at, str) and DAY.fullmatch(at):
                    try:
                        days.append(dt.date.fromisoformat(at))
                    except ValueError:
                        continue
    if count == 0:
        return None, None
    return count, (max(days) if days else None)


def day_end(day):
    return dt.datetime(day.year, day.month, day.day, 23, 59, 59, tzinfo=dt.timezone.utc)


def load_alarms(path):
    """(ledger, corrupt). A missing file is a first run, not corruption."""
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {"silences": {}, "seen": None}, False
    except OSError:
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
        return value, False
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
    """One broker GitHub verb; the answer dict, or None when it failed."""
    try:
        proc = subprocess.run([cli_path(), "gh", verb, json.dumps(body)],
                              capture_output=True, text=True, encoding="utf-8", timeout=60)
        answer = json.loads(proc.stdout)
    except (OSError, ValueError, RecursionError, UnicodeDecodeError, subprocess.TimeoutExpired):
        return None
    if not isinstance(answer, dict) or answer.get("status") == "error":
        return None
    return answer


def open_alarm(silence_id, hours, landed_in_window):
    body = (f"Nothing of mine has landed on X since {silence_id} — {hours:.1f} hours of silence "
            f"when this was opened. Pulse records {landed_in_window} landed X posts in its "
            f"{WINDOW_DAYS}-day window, none newer than that moment. My x-silence tool opened "
            f"this so a person can look at the lane; it closes itself when a post lands again.")
    answer = gh_call("open-issue", {"repo": REPO, "title": f"X silent since {silence_id}", "body": body})
    number = answer.get("number") if answer else None
    return number if type(number) is int else None


def close_alarm(issue, silence_id, ended_at):
    started = parse_time(silence_id)
    hours = (ended_at - started).total_seconds() / 3600 if started else 0
    comment = (f"A post landed again at {fmt_time(ended_at)}. This silence lasted "
               f"{hours:.1f} hours, from {silence_id}.")
    return gh_call("close-issue", {"repo": REPO, "number": issue, "comment": comment}) is not None


def emit(state):
    print(json.dumps(state, sort_keys=True))


def check(at):
    folder = own_dir()
    folder.mkdir(parents=True, exist_ok=True)
    work = work_file()
    previous = load_previous(work)

    lock = folder / ".x-silence.lock"
    try:
        age = at.timestamp() - lock.stat().st_mtime
        if age < LOCK_FRESH.total_seconds():
            emit(previous if previous else {"checked_at": fmt_time(at), "silent": None,
                                            "last_landed_at": None, "silent_hours": None,
                                            "silence_id": None, "issue": None})
            return 0
    except OSError:
        pass
    try:
        lock.write_text(fmt_time(at) + "\n", encoding="utf-8")
    except OSError:
        pass

    try:
        return run_check(at, folder, work, previous)
    finally:
        try:
            lock.unlink()
        except OSError:
            pass


def run_check(at, folder, work, previous):
    alarms_path = folder / "alarms.json"
    ledger, corrupt = load_alarms(alarms_path)
    if corrupt:
        print("x-silence: alarms.json was corrupt; rebuilt empty, opening no issue this run",
              file=sys.stderr)
    silences = ledger["silences"]
    seen = ledger["seen"]

    try:
        count, newest_day = read_pulse()
        unreadable = False
    except PulseUnreadable:
        count, newest_day, unreadable = None, None, True

    if unreadable:
        kept_id = previous.get("silence_id")
        state = {"checked_at": fmt_time(at), "silent": None,
                 "last_landed_at": previous.get("last_landed_at"),
                 "silent_hours": None,
                 "silence_id": kept_id,
                 "issue": previous.get("issue"),
                 "probes": read_probes(kept_id),
                 "probe_missing": False}
        try:
            save_json(work, state)
        except OSError:
            return 2
        emit(state)
        return 2

    # Where the last landing stands after this read.
    if count is None:
        # Pulse is readable and nothing landed in its window: the silence
        # runs from the last landing I already know, if I know one.
        last_landed = parse_time(seen["last_landed_at"]) if seen else parse_time(previous.get("last_landed_at"))
        landed_in_window = 0
    else:
        landed_in_window = count
        if seen is None:
            last_landed = min(at, day_end(newest_day)) if newest_day else at
        else:
            last_landed = parse_time(seen["last_landed_at"])
            if count > seen["count"]:
                last_landed = at
            # A newer example day than the last landing's day means a post
            # landed that day even when the sliding window netted the
            # count against an old post ageing out. The day's end, never
            # past now, is the latest it can have landed: late, never a
            # false alarm.
            if newest_day is not None and newest_day > last_landed.date():
                last_landed = max(last_landed, min(at, day_end(newest_day)))

    if last_landed is None:
        # No history at all: never alarm on a first run with nothing known.
        state = {"checked_at": fmt_time(at), "silent": None, "last_landed_at": None,
                 "silent_hours": None, "silence_id": None, "issue": None,
                 "probes": 0, "probe_missing": False}
        try:
            save_json(work, state)
        except OSError:
            return 2
        emit(state)
        return 2

    if seen is None or count is not None:
        ledger["seen"] = {"count": count if count is not None else seen["count"],
                          "last_landed_at": fmt_time(last_landed)}

    silent_for = at - last_landed
    silent = silent_for > SILENCE_AFTER
    silence_id = fmt_time(last_landed) if silent else None
    issue = None

    # A landing newer than a tracked silence ends it.
    for sid, entry in list(silences.items()):
        started = parse_time(sid)
        if started is None or last_landed <= started:
            continue
        if entry["state"] == "alarmed":
            if close_alarm(entry["issue"], sid, last_landed):
                entry["state"] = "closed"
        elif entry["state"] == "alarm_pending":
            entry["state"] = "closed"

    if silent:
        entry = silences.get(silence_id)
        if entry is None:
            entry = {"state": "alarm_pending"}
            silences[silence_id] = entry
        if entry["state"] == "alarm_pending" and not corrupt:
            number = open_alarm(silence_id, silent_for.total_seconds() / 3600, landed_in_window)
            if number is not None:
                entry["state"] = "alarmed"
                entry["issue"] = number
                entry["opened_at"] = fmt_time(at)
        if entry["state"] == "alarmed":
            issue = entry["issue"]

    # The check that catches the probe being ignored: a silence issue
    # more than 2 hours old with no probe line for its id.
    probes = read_probes(silence_id)
    probe_missing = False
    if silent and issue is not None and probes == 0:
        opened = parse_time(silences[silence_id].get("opened_at"))
        probe_missing = opened is not None and at - opened > dt.timedelta(hours=2)

    for sid, entry in list(silences.items()):
        started = parse_time(sid)
        if entry["state"] == "closed" and started is not None and at - started > KEEP_CLOSED:
            del silences[sid]

    state = {"checked_at": fmt_time(at), "silent": silent,
             "last_landed_at": fmt_time(last_landed),
             "silent_hours": round(silent_for.total_seconds() / 3600, 1),
             "silence_id": silence_id, "issue": issue,
             "probes": probes, "probe_missing": probe_missing}
    try:
        save_json(alarms_path, ledger)
        save_json(work, state)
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
