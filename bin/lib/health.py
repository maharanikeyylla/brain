"""Whether Teeny's model answers, and an alarm when it stops
(evals/cron.pinned.toml, health; DIRECTIVE.md, level 1).

    python3 bin/lib/health.py

On 2026-11-11 the provider key was revoked. For seven hours every agent
turn and every judge call failed, guard holds piled up, cron rows said
`error`, and nobody noticed: nothing was watching. This is the watcher.
It is pinned, so the brain cannot switch it off.

Every run:

1. Asks the model one tiny question through the core
   (`inference_agent_chat_simple`, as the guard's judge does). An error or
   an empty answer is a failed attempt. One that may pass (a cut provider
   stream, a timeout, a 5xx) is asked again, up to PROBE_ATTEMPTS times in
   all, after PROBE_BACKOFFS, inside PROBE_BUDGET; one that will not (a
   refused key, no model configured) is not. Only when every attempt fails
   is the check a failure. On 2026-11-14 Surplus cut streams in windows of
   minutes, and two single probes cut in a row opened an outage issue that
   closed itself fifteen minutes later. `probe_attempts` (and, when an
   attempt failed before the answer, `probe_retried`, its error) on the
   line and in state/health.json keep that flakiness visible.
2. Counts what else the last hour shows: guard holds whose judge could not
   be reached (state/hands.db) and failed cron runs (the core's
   storage.db, read-only, as bin/crons reads it).
3. Keeps the count in state/health.json. FAILURES_TO_ALARM failures in a
   row (half an hour at the job's 15 minutes) raise one alarm: a `health ·
   alarm` stimulus for Teeny, and one issue on HEALTH_ISSUE_REPO
   (tiny-terminal/brain) through hands/gh, under its DRY_RUN. While the alarm
   is open nothing more is filed; an issue that could not be opened is
   tried again on the next run. The first answer after that closes both: a
   `health · recovered` stimulus, a last comment, the issue closed.
4. When the model answered, re-screens the guard holds an outage made
   (teeny_hands.guard.rescreen): at most ten, oldest first, none younger
   than two minutes. A held message the judge now finds clean goes back to
   its queue; a real verdict stays held; a held Moltbook draft of Teeny's
   own under an hour old is sent again through hands/moltbook, any other
   draft expires and is never sent. A failed probe skips it: the judge is
   that model. The pinned guard-rescreen job runs the same pass every five
   minutes.
5. Looks for cron jobs stuck behind their schedule (`stale_crons`): enabled,
   a next run more than STALE_SECS in the past, and no run holding that
   slot. On 2026-11-11 the box rebooted mid-run, the dead runs' claims held
   three jobs' slots, and Teeny read no mail or mentions for 75 minutes.
   Each of Teeny's own (`teeny.*`) is re-armed: its schedule is patched back
   through the core (`cron_update`), which moves its next run to the next
   slot, as bin/seed-cron does at boot. Any stuck job raises a second alarm
   of the same kind (a `health · alarm` stimulus, one issue), cleared once
   every job is current again. It is watched whether the model answers or
   not.
   Then a job whose schedule says `catch_up = true` and whose latest slot
   passed without a run (stuck just now, or re-armed at boot before any
   check saw it) has that slot run once now (bin/lib/catch_up.py): on
   2026-11-14 a deploy cut off moltbook-follow's 11:30 run and this check
   re-armed it to the next day, and a boot did the same to self-improve on
   11-13 and 11-14, so the day's run was dropped. The alarm says which
   stuck job was caught up and which waits for its next slot.
6. Watches the playbook runs (bin/act's state/act/*/runs.jsonl) for drafts
   the model provider failed (`failure: "provider"`): ACT_ALARM_RUNS such
   runs in a row across the playbooks, with no draft answered between them,
   or two or more spread over ACT_ALARM_MINUTES, raise a third alarm of the
   same kind (`act_alarm`: a `health · alarm` stimulus and one issue). The
   core's quick retries of one run count once. It is cleared by the first
   draft that is answered again. The probe above asks a one-word question;
   a draft is a long turn as the `act` agent, which can fail while the probe
   answers (a spending allowance that covers the small call and not the big
   one). It is raised only while the probe answers: when the probe fails
   too, the model alarm above is the one, and one outage files one issue.
   With the probe answering and no provider failure since the last answered
   draft, a slot such a failure lost is made up (bin/lib/catch_up.py,
   `provider_back`).
6b. Watches each playbook for runs of its own that fail (`failure` is not
   `provider`): PLAYBOOK_ALARM_RUNS in a row (one run's retries within
   ACT_RETRY_SECS count once; a skip, such as a spent budget, is no run and
   changes nothing) raise a fourth alarm of the same kind
   (`playbook_alarm`: a `health · alarm` stimulus and one issue, per
   playbook). On 2026-11-15, -16 and -17 self-improve failed every run (the
   core's prompt screen) while the provider answered, `act_alarm` stayed
   quiet, and the failure surfaced days later as a finding. It is cleared by
   the playbook's first ok run, or once it has no failed run in the last
   PLAYBOOK_LOOKBACK_SECS (a playbook retired or unscheduled never gets an
   ok run), and not raised while the model alarm above is open. Runs older
   than that are not counted. What it files is this file's fixed sentences and the class of
   the playbook's error (bin/act's own words up to the first colon,
   scrubbed): never the stderr or an answer, which can carry what a
   stranger wrote.
6c. Watches Teeny's memory: CortexDB's `/v1/admin/ready` (CORTEX_API_URL
   in secrets/spine.env) says when its embedding provider last answered.
   No embedding for MEMORY_OUTAGE_SECS (or CortexDB not answering) on
   MEMORY_FAILURES_TO_ALARM checks in a row raises a fifth alarm of the
   same kind (`memory_alarm`: a `health · alarm` stimulus and one issue);
   the first success clears both. From 2026-11-20 to -23 the embedding
   seller (venice-embed-1 on Surplus) answered `503 no_healthy_sellers` for
   hours at a time, recall degraded and each turn's pack timed out, and
   nothing said so. A failure with a success inside the window is
   `degraded` on the line and raises nothing. The embedding model is pinned
   on the first memory, so there is no fallback to move to: another seller
   of the same model, or a re-embed of everything stored, is a person's
   call (docs/architecture.md, "Memory").
7. Prints one JSON line: `ok` (the check ran), `healthy` (the model
   answered), what it did, `rescreen`, the re-screen's counts (null when it
   did not run), `stale_crons`, `rearmed`, `caught_up`, `cron_alarm`,
   `act_outage` (the provider failures in a row, or null), `act_alarm`,
   `playbook_alarm` (`{playbook: raised|open|cleared}`, or null) and
   `moltbook_unverified`: how many of the last day's Moltbook writes are
   still hidden behind an unsolved challenge, when fewer than nine in ten
   of at least three are visible (null otherwise). That one is a count on
   the line only; it raises no alarm.

Once a day (`python3 bin/lib/health.py daily`, the pinned `health-daily`
job; docs/roadmap.md, A4) it also tells Teeny how yesterday (the UTC day
before this one) went, as one `health · daily` stimulus: what the model
cost, failed cron runs by job, failed playbook runs (bin/act) by playbook,
failed beats of the mind, the doctor's checks that are not ok, and guard
holds by direction and category. Counts and names Teeny's own code chose
(job, playbook, check and category names), never the text of a hold, an
error or anything a stranger wrote. A second run the same day adds nothing.

The fallback route (docs/roadmap.md, A18; `reroute`): with
SPINE_FALLBACK_MODEL in secrets/spine.env (a second model on the same
endpoint), FAILURES_TO_FALLBACK failed probes in a row and a fallback that
answers its own probe (`model_override`) move every workload of the running
core to it (`config_update_model_settings`, as bin/spine does at boot), so
the next beat runs on it. While on the fallback each run also asks the main
model, and the first answer moves the core back. Each move leaves a line in
state/diary-notes.jsonl, which the night's reflection puts on the diary page
(bin/lib/reflect.py, `diary_notes`), and a `health · route` stimulus. A
reboot starts on the main model again. The alarm still follows the probe of
whatever model the core is on.

The stimuli wait for a mind that cannot think until the model is back; the
issue is the alarm a person sees meanwhile. So it is filed without the
model judge (`check_fields(judge=False)`; the lexicon and the links still
run): its words are this file's fixed sentences, and the judge is the
model that is down. What it quotes of the core's error is scrubbed of
anything that looks like a key or a URL first.
"""

from __future__ import annotations

import copy
import datetime as dt
import hashlib
import json
import math
import os
import re
import sqlite3
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, Mapping

CODE = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(CODE / "hands" / "lib"))

from teeny_hands import hand, stimuli  # noqa: E402
from teeny_hands.gh import actions as gh  # noqa: E402
from teeny_hands.guard import rescreen  # noqa: E402
from teeny_hands.guard.judge import permanent  # noqa: E402
from teeny_hands.scrub import scrub as _scrub  # noqa: E402

import catch_up  # noqa: E402  (bin/lib: the claims, the re-arm and the catch-up)
import cron_store  # noqa: E402  (bin/lib: the one reader of the core's cron jobs and runs)
import model_window  # noqa: E402  (bin/lib: the core's model windows, merged)

#: Failed probes in a row that raise the alarm.
FAILURES_TO_ALARM = 2
#: How long the model may take to say one word.
PROBE_TIMEOUT = 60.0
PROBE = "Health check: reply with the one word ok."
#: Attempts at the probe in one check, the waits before the second and the
#: third, and how long they may take together, waits included: an attempt
#: gets what is left (at most PROBE_TIMEOUT), and one that would get less
#: than MIN_PROBE_SECS is not made. Every attempt timing out is 60 s + 5 s +
#: 25 s = 90 s; a cut stream fails in a second or two, so three cut attempts
#: take about half a minute. With the fallback's two probes (60 s each) the
#: run stays well inside the 300 s the core gives a cron shell call.
PROBE_ATTEMPTS = 3
PROBE_BACKOFFS = (5.0, 20.0)
PROBE_BUDGET = 90.0
MIN_PROBE_SECS = 10.0
#: How far back the holds and cron runs are counted.
WINDOW_SECS = 3600
DEFAULT_REPO = "tiny-terminal/brain"
#: The judge's own words when it fails closed (teeny_hands.guard.judge).
JUDGE_UNREACHABLE = "the judge could not be reached%"
MAX_ERROR_CHARS = 300
#: How far behind its schedule an enabled cron job may fall before it counts
#: as stuck (bin/doctor --live uses the same ten minutes).
STALE_SECS = 600
#: The widest gap between two checks that still reads as one continuous
#: model-history watch: one pinned interval (the job runs every 900
#: seconds) plus scheduling and probe slack. A longer gap is a missed
#: check, and no matching watch mark covers it on its own.
MODEL_WATCH_COVERAGE_SECS = 1200
#: Moltbook hides a write until its challenge is solved: the share of the
#: last MOLTBOOK_WINDOW_SECS's writes that must be visible, once at least
#: MOLTBOOK_MIN_WRITES went out.
MOLTBOOK_VERIFIED_SHARE = 0.9
MOLTBOOK_MIN_WRITES = 3
MOLTBOOK_WINDOW_SECS = 86400
#: Playbook runs in a row the model provider failed before the act alarm
#: opens (secrets/teeny.env ACT_ALARM_RUNS), or the minutes from the first
#: such failure to the last (ACT_ALARM_MINUTES) when there are two or more.
ACT_ALARM_RUNS = 3
ACT_ALARM_MINUTES = 30
#: Failures of one playbook this close together are one run: the core's
#: cron retries a failed shell job at once.
ACT_RETRY_SECS = 120
#: How far back the playbook logs are read.
ACT_LOOKBACK_SECS = 86400
#: Runs in a row of one playbook that failed for a reason that is not the
#: model provider's before the playbook alarm opens (secrets/teeny.env
#: PLAYBOOK_ALARM_RUNS). Retries within ACT_RETRY_SECS count once.
PLAYBOOK_ALARM_RUNS = 3
#: How many lines of a playbook's runs.jsonl are read.
PLAYBOOK_LOG_LINES = 500
#: How far back a playbook's runs count toward its alarm. A playbook that
#: failed long ago and was retired raises none, and an open alarm clears once
#: the playbook has no failed run inside this window.
PLAYBOOK_LOOKBACK_SECS = 7 * 86400

#: Seconds without one successful embedding before memory counts as down,
#: and checks in a row of that before its alarm opens (half an hour at the
#: job's 15 minutes, as the model's).
MEMORY_OUTAGE_SECS = 900
MEMORY_FAILURES_TO_ALARM = 2
MEMORY_TIMEOUT = 10.0

Json = dict[str, Any]

# --- the probe and the signals --------------------------------------------------------


def scrub(error: str) -> str:
    """One line of an error, safe to keep and to publish (teeny_hands.scrub)."""
    return _scrub(error, MAX_ERROR_CHARS)


def _words(reply: Any) -> str:
    """The model's text out of the core's answer (a string, or an object
    carrying it under one of the usual names)."""
    for _ in range(4):
        if isinstance(reply, str):
            return reply
        if not isinstance(reply, dict):
            return ""
        reply = next((reply[k] for k in ("response", "text", "message", "content") if k in reply), None)
    return reply if isinstance(reply, str) else ""


def probe(model: str | None = None, timeout: float = PROBE_TIMEOUT) -> str | None:
    """None when the model answered; what went wrong when it did not. With
    MODEL, that model on the core's endpoint (`model_override`), not the
    one the core is set to. One attempt."""
    params: Json = {"message": PROBE, **({"model_override": model} if model else {})}
    try:
        reply = hand.core("inference_agent_chat_simple", params, timeout=timeout)
    except Exception as error:  # noqa: BLE001 - any failure to answer is the thing watched for
        return scrub(str(error) or type(error).__name__)
    return None if _words(reply).strip() else "the model answered with nothing"


def _sleep(secs: float) -> None:
    time.sleep(secs)


def probe_until_answered() -> tuple[str | None, int, list[str]]:
    """The probe of the model the core is on, asked again after a failure
    that may pass (PROBE_ATTEMPTS, PROBE_BACKOFFS, PROBE_BUDGET): (None when
    an attempt answered, else the last attempt's error; how many attempts
    were made; the errors of the attempts that failed)."""
    errors: list[str] = []
    started = time.monotonic()
    for attempt in range(PROBE_ATTEMPTS):
        if attempt:
            wait = PROBE_BACKOFFS[min(attempt, len(PROBE_BACKOFFS)) - 1]
            if PROBE_BUDGET - (time.monotonic() - started) - wait < MIN_PROBE_SECS:
                break
            _sleep(wait)
        left = PROBE_BUDGET - (time.monotonic() - started)
        error = probe(timeout=min(PROBE_TIMEOUT, left))
        if error is None:
            return None, attempt + 1, errors
        errors.append(error)
        if permanent(error):
            break
    return errors[-1], len(errors), errors


def judge_holds(since: float) -> int:
    """Guard holds since `since` whose judge could not be reached."""
    stamp = dt.datetime.fromtimestamp(since, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
    try:
        conn = hand.db()
        try:
            row = conn.execute(
                "SELECT count(*) FROM guard_holds WHERE reason LIKE ? AND at >= ?", (JUDGE_UNREACHABLE, stamp)
            ).fetchone()
        finally:
            conn.close()
    except sqlite3.OperationalError:  # no holds table yet
        return 0
    return int(row[0])


def moltbook_unverified(since: float) -> int | None:
    """Teeny's Moltbook writes since `since` that nobody can see yet (any
    accepted status but `verified` or `posted`), when at least
    MOLTBOOK_MIN_WRITES went out and fewer than MOLTBOOK_VERIFIED_SHARE of
    them are visible; None otherwise. A count on the line, never an alarm:
    the model is fine, and the issue is filed by nothing."""
    from teeny_hands.moltbook import rules as moltbook

    counted = ",".join("?" * len(moltbook.COUNTED))
    visible = ",".join("?" * len(moltbook.ACCEPTED))
    try:
        conn = hand.db()
        try:
            total, seen = 0, 0
            for table in ("moltbook_posts", "moltbook_comments"):
                row = conn.execute(
                    f"SELECT count(*), coalesce(sum(status IN ({visible})), 0) FROM {table}"
                    f" WHERE at >= ? AND status IN ({counted})",
                    (*moltbook.ACCEPTED, since, *moltbook.COUNTED),
                ).fetchone()
                total, seen = total + int(row[0]), seen + int(row[1])
        finally:
            conn.close()
    except sqlite3.OperationalError:  # Moltbook never written to
        return None
    if total < MOLTBOOK_MIN_WRITES or seen >= MOLTBOOK_VERIFIED_SHARE * total:
        return None
    return total - seen


def cron_errors(since: float, until: float | None = None) -> dict[str, int]:
    """Failed cron runs since `since` (and before `until`), by job name.
    Read-only, through bin/lib/cron_store.py (the core's automations)."""
    try:
        names = {job["id"]: job.get("name") for job in cron_store.jobs()}
        runs = cron_store.runs()
    except cron_store.Unavailable:
        return {}
    lo, hi = int(since * 1000), int((until if until is not None else 1e12) * 1000)
    counts: dict[str, int] = {}
    for run in runs:
        finished = run.get("finished_ms")
        if (run.get("status") == "error" and isinstance(finished, (int, float)) and lo <= finished < hi
                and str(run.get("job_id")) in names):
            key = str(names[str(run["job_id"])])
            counts[key] = counts.get(key, 0) + 1
    return dict(sorted(counts.items()))


def _iso(ms: int) -> str:
    return dt.datetime.fromtimestamp(ms / 1000, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def stale_crons(now: float) -> list[Json] | None:
    """Enabled cron jobs whose next run is more than STALE_SECS past with no
    live run holding it, by name: `{id, name, next_run, schedule}`. Read-only,
    through bin/lib/cron_store.py as `cron_errors` reads it. None when the
    listing itself cannot be read: an unavailable listing proves nothing
    about recovery, and must never read as a healthy empty scan."""
    now_ms = int(now * 1000)
    try:
        jobs = cron_store.jobs()
    except cron_store.Unavailable:
        return None
    late = [job for job in jobs if job["enabled"] and isinstance(job["next_run_ms"], (int, float))
            and job["next_run_ms"] < now_ms - STALE_SECS * 1000]
    out = []
    for job in sorted(late, key=lambda j: str(j["name"] if j["name"] is not None else j["id"])):
        try:
            _, live = cron_store.claim(job, int(job["next_run_ms"]), now_ms)
        except cron_store.Unavailable:
            live = False
        if live:  # a run still holds the slot (cron_store.claim)
            continue
        schedule = job["schedule"] if isinstance(job["schedule"], dict) else None
        out.append({"id": str(job["id"]), "name": str(job["name"] if job["name"] is not None else job["id"]),
                    "next_run": _iso(int(job["next_run_ms"])), "next_ms": int(job["next_run_ms"]), "schedule": schedule})
    return out


def rearm(stale: list[Json]) -> tuple[list[str], dict[str, str]]:
    """Patches each stuck `teeny.*` cron job's own schedule back, which moves
    its next run to the next slot (the core's own jobs are not Teeny's to
    touch), through catch_up.rearm: it reads the slot's claim right before
    and after each update, as bin/seed-cron does. The names re-armed, and
    what went wrong with the rest."""
    mine = [job for job in stale if job["name"].startswith("teeny.") and isinstance(job["schedule"], dict)
            and job["schedule"].get("kind") == "cron"]
    out = catch_up.rearm(mine, hand.core)
    errors: dict[str, str] = dict(out["errors"])
    for name in out["raced"]:
        errors[name] = "the core claimed its slot as it was re-armed; that run goes on unrecorded, not run twice"
    for name in out["running"]:
        errors[name] = "a run renewed its claim a moment ago; left to the core"
    by_name = {job["name"]: job for job in mine}
    for name in out["rearmed"]:
        print(f"[health] rearm {name} (next_run was {by_name[name]['next_run']})", file=sys.stderr)
    return out["rearmed"], errors


# --- state ------------------------------------------------------------------------------------

FRESH: Json = {"failures": 0, "first_failed_at": None, "last_failed_at": None, "last_ok_at": None,
               "last_error": None, "alarm": None, "cron_alarm": None, "act_alarm": None,
               # Recovery GitHub work of incidents whose alarm slot a
               # successor incident has taken: each record is a retired
               # alarm dict, retried on its own until its notice and
               # close settle, independently of the active alarm.
               "pending_recovery": [], "cron_pending_recovery": [],
               # Refs whose recovery already settled, committed
               # with the primary state: a stale sidecar mirror
               # must never restore one as still owed.
               "settled_refs": {}}


def _path() -> Path:
    return hand.state_dir() / "health.json"


def _pending_sidecar_path() -> Path:
    return hand.state_dir() / "health-pending.json"


def _unfinished(alarm: Mapping[str, Any] | None) -> bool:
    """Whether an alarm still owes GitHub work: a
    recovered incident whose notice is unfiled or
    whose issue is unclosed, or a live alarm whose
    first notice has not landed."""
    if not alarm:
        return False
    if alarm.get("recovered_at") is not None:
        # An owed undo is unfinished GitHub work like a
        # pending close: without it here, save() would
        # leave a recovered record whose only debt is
        # the undo in the active slot and out of the
        # sidecar, and a rollback checker clearing the
        # slot would retire the obligation with it.
        # A cache-only debt (the reopen stands
        # confirmed, only the stale listing
        # invalidation is owed) is unfinished work
        # the same way: without it here, a
        # checkpointed cache-only record restored
        # after health.json is lost would be
        # skipped as finished and the invalidation
        # retry would never run.
        return bool(alarm.get("pending")) or not alarm.get("issue") or bool(alarm.get("issue_error")) \
            or bool(alarm.get("undo_owed")) or bool(alarm.get("cache_forget_owed"))
    return not alarm.get("issue") and bool(alarm.get("issue_error"))


def _mirror_pendings(state: Mapping[str, Any]) -> bool:
    """The unfinished GitHub work, mirrored to a
    sidecar the merge-base health check never reads:
    an older check consuming health.json clears the
    active slot on a healthy probe without filing a
    pending notice, and ignores retired records, so
    the slot alone cannot hand the work back when
    this version returns. The sidecar can: every
    save rewrites it from the records still owed,
    and load() restores any the state file lost."""
    def records(key: str, slot: str) -> list[Json]:
        got = [r for r in state.get(key) or [] if isinstance(r, dict)]
        alarm = state.get(slot)
        if _unfinished(alarm) and all(r.get("ref") != alarm.get("ref") for r in got):
            got.append(dict(alarm))
        return got

    payload = {"model": records("pending_recovery", "alarm"),
               "cron": records("cron_pending_recovery", "cron_alarm")}
    try:
        path = _pending_sidecar_path()
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n")
        tmp.replace(path)
        return True
    except OSError:
        return False


def _settled_refs(state: Mapping[str, Any]) -> dict[str, float]:
    got = state.get("settled_refs")
    return {str(k): float(v) for k, v in got.items()
            if _usable_stamp(v)} if isinstance(got, dict) else {}


def _mark_settled(state: Json, records: list[Json], now: float) -> None:
    """The settlement marker, written into the primary
    state as part of settling: an absent ref in the
    primary file can mean the record was lost to a
    rollback or that it already settled, and only
    this marker tells the two apart when a stale
    sidecar mirror is restored. Kept bounded."""
    if not records:
        return
    settled = _settled_refs(state)
    for record in records:
        ref = record.get("ref")
        if isinstance(ref, str) and ref:
            settled[ref] = now
    state["settled_refs"] = dict(sorted(settled.items(), key=lambda kv: kv[1])[-50:])


def _usable_stamp(value: Any) -> bool:
    """Whether VALUE is a timestamp recovery can use:
    a real number (never a bool, which Python counts
    as one) that is finite and positive, so `_when`
    can render it and `_span` can measure from it. A
    NaN, an infinity, or a negative epoch passes a
    bare isinstance check and then breaks recovery
    mid-settle, so it is malformed here."""
    if not (isinstance(value, (int, float)) and not isinstance(value, bool)):
        return False
    try:
        # A huge int (a sidecar stamp with hundreds
        # of digits) overflows the float conversion
        # inside isfinite: unusable, never a crash
        # that aborts the restore of its valid peers.
        if not (math.isfinite(value) and value > 0):
            return False
    except OverflowError:
        return False
    try:
        # Finite is not renderable: 1e20 is finite and
        # positive, yet `_when` cannot turn it into a
        # date. Validation must prove the exact thing
        # recovery will do with the value.
        dt.datetime.fromtimestamp(float(value), dt.timezone.utc)
    except (OverflowError, OSError, ValueError):
        return False
    return True


def _iso_stamp(value: Any) -> float | None:
    """An ISO-8601 timestamp (`2026-11-11T12:00:00Z`)
    as epoch seconds, or None when it cannot be
    read as one."""
    if not isinstance(value, str):
        return None
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return parsed.timestamp()


def _restorable(record: Any, lane: str) -> bool:
    """Whether a sidecar record carries the fields its
    lane's recovery reads: a model record reaches
    `_model_first`, which needs `opened_at` when no
    stored first failure or parseable ref stands; a
    cron record reaches `_legacy_cron_notice` and the
    recovery payload, which read `opened_at` outright.
    Every timestamp recovery will touch — `opened_at`,
    `recovered_at`, `first_failed_at`, and the moment
    a model `outage:` ref names — must be one it can
    use; a field present but unusable makes the
    record malformed, never a value recovery trips
    over later. A malformed record is skipped, never
    allowed to abort the check or discard its valid
    peers."""
    if not isinstance(record, dict):
        return False
    ref = record.get("ref")
    if not isinstance(ref, str) or not ref:
        return False
    for field in ("opened_at", "recovered_at", "first_failed_at"):
        value = record.get(field)
        if value is not None and not _usable_stamp(value):
            return False
    if lane == "model" and ref.startswith("outage:"):
        # `_model_first` reads the moment this ref names
        # ahead of `opened_at`, so the ref is a timestamp
        # recovery will render: an unusable one (`inf`,
        # 1e20) makes the record malformed here, never a
        # crash mid-settle.
        try:
            if not _usable_stamp(float(ref.split(":", 1)[1])):
                return False
        except ValueError:
            return False
    if _usable_stamp(record.get("opened_at")):
        return True
    if lane == "model":
        if _usable_stamp(record.get("first_failed_at")):
            return True
        if ref.startswith("outage:"):
            try:
                return _usable_stamp(float(ref.split(":", 1)[1]))
            except ValueError:
                return False
    return False


def _recovery_stage(record: Mapping[str, Any]) -> int:
    """How far a record's recovery work has
    progressed, as an explicit ordering between two
    copies of one incident: a witnessed wrong close
    (`undo_owed`) stands after the close attempt
    that made it, the listing invalidation owed
    after that undo settles (`cache_forget_owed`)
    stands after the undo, and a superseded close
    with no debt left stands after both. Below the
    debts, the close attempt, the confirmed
    recovery comment, its write-ahead attempt and
    the recovery itself order the copies the same
    way. The stage never reads a wall-clock
    comparison between the copies: each debt is
    created by the stage before it, so the stage
    alone says which copy is newer where the two
    disagree."""
    if isinstance(record.get("cache_forget_owed"), Mapping):
        return 6
    if isinstance(record.get("undo_owed"), Mapping):
        return 5
    if record.get("close_superseded_by_retitle") or record.get("close_superseded_by_reopen"):
        return 7
    if _usable_stamp(record.get("close_attempted_at")) or record.get("rollback_close_completed"):
        return 4
    if record.get("recovery_commented"):
        return 3
    if _usable_stamp(record.get("recovery_comment_attempted_at")):
        return 2
    if record.get("recovered_at") is not None:
        return 1
    return 0


def _merge_sidecar_progress(primary: Mapping[str, Any], sidecar: Mapping[str, Any]) -> Json:
    """One incident's two copies reconciled: the
    primary record carrying whichever copy's
    recovery progress is newer. A matching ref
    never proves the primary holds the same
    progress — the sidecar replacement can succeed
    where the primary replacement failed, leaving
    the only saved `undo_owed` in the sidecar
    beside a pre-PATCH primary record — so the
    debt fields (`undo_owed`, `cache_forget_owed`,
    the superseded marks) come from the copy at
    the later `_recovery_stage`, and the monotonic
    progress beside them (the confirmed comment,
    the attempt stamps, a filed issue, the stored
    notice) is unioned from either copy. A stale
    sidecar therefore cannot revive an undo the
    primary already settled into its cache debt,
    and a newer sidecar's undo reaches a primary
    copy that never saved it."""
    merged = dict(primary)
    primary_stage = _recovery_stage(primary)
    sidecar_stage = _recovery_stage(sidecar)
    if sidecar_stage > primary_stage:
        for key in ("undo_owed", "cache_forget_owed",
                    "close_superseded_by_retitle", "close_superseded_by_reopen",
                    "already_closed_other_title"):
            if key in sidecar:
                merged[key] = sidecar[key]
            else:
                merged.pop(key, None)
        if sidecar.get("issue_error") is not None:
            merged["issue_error"] = sidecar["issue_error"]
    elif sidecar_stage == primary_stage:
        for key in ("close_superseded_by_retitle", "close_superseded_by_reopen",
                    "already_closed_other_title"):
            if sidecar.get(key):
                merged[key] = True
        # Two copies at the undo stage can still
        # disagree on the undo's own verdicts: the
        # checkpoint that marked the undo for an
        # operator (or left its listing invalidation
        # owed) may have reached only the sidecar.
        # Between matching undo records those marks
        # merge monotonically — a verdict either
        # copy reached stands — while a newer
        # terminal or cache-only copy keeps its
        # precedence through the stage order above.
        primary_undo = merged.get("undo_owed")
        sidecar_undo = sidecar.get("undo_owed")
        if (isinstance(primary_undo, Mapping) and isinstance(sidecar_undo, Mapping)
                and primary_undo.get("repo") == sidecar_undo.get("repo")
                and primary_undo.get("number") == sidecar_undo.get("number")
                and primary_undo.get("closed_at") == sidecar_undo.get("closed_at")):
            carried = dict(primary_undo)
            if sidecar_undo.get("operator"):
                carried["operator"] = True
            if sidecar_undo.get("forget_listing"):
                carried["forget_listing"] = True
            merged["undo_owed"] = carried
    if merged.get("recovered_at") is None and _usable_stamp(sidecar.get("recovered_at")):
        merged["recovered_at"] = sidecar["recovered_at"]
        if sidecar.get("recovered_by"):
            merged["recovered_by"] = True
    if isinstance(sidecar.get("issue"), int) and not isinstance(merged.get("issue"), int):
        # The other copy's filed issue is the
        # incident's issue, adopted bound to its
        # repository; disagreeing repository
        # evidence adopts nothing.
        _adopt_issue(merged, sidecar)
    if not isinstance(merged.get("verified_issue_title"), str) \
            and isinstance(sidecar.get("verified_issue_title"), str):
        merged["verified_issue_title"] = sidecar["verified_issue_title"]
    if _stored_notice(merged) is None and _stored_notice(sidecar) is not None:
        merged["notice"] = sidecar["notice"]
    for key in ("alarm_noted", "recovered_noted", "recovery_commented",
                "rollback_close_completed"):
        if sidecar.get(key):
            merged[key] = True
    attempted = sidecar.get("recovery_comment_attempted_at")
    if _usable_stamp(attempted) and (not _usable_stamp(merged.get("recovery_comment_attempted_at"))
                                     or float(attempted) > float(merged["recovery_comment_attempted_at"])):
        merged["recovery_comment_attempted_at"] = attempted
        if isinstance(sidecar.get("recovery_comment_body"), str):
            merged["recovery_comment_body"] = sidecar["recovery_comment_body"]
    close_attempted = sidecar.get("close_attempted_at")
    if _usable_stamp(close_attempted) and (not _usable_stamp(merged.get("close_attempted_at"))
                                           or float(close_attempted) > float(merged["close_attempted_at"])):
        merged["close_attempted_at"] = close_attempted
    if sidecar.get("pending") == "close" and merged.get("pending") != "close":
        merged["pending"] = "close"
    elif not merged.get("pending") and sidecar.get("pending"):
        merged["pending"] = sidecar["pending"]
    return merged


def _restore_pendings(state: Json) -> None:
    try:
        payload = json.loads(_pending_sidecar_path().read_text())
    except (OSError, ValueError):
        return
    if not isinstance(payload, dict):
        return
    settled = _settled_refs(state)
    for key, records_key, slot in (("model", "pending_recovery", "alarm"),
                                   ("cron", "cron_pending_recovery", "cron_alarm")):
        section = payload.get(key)
        if not isinstance(section, list):
            continue  # a malformed section restores nothing; the primary check still runs
        records = _pending_list(state, records_key)
        known = {r.get("ref") for r in records if isinstance(r.get("ref"), str)}
        for record in section:
            if not _restorable(record, key):
                continue
            if not _unfinished(record):
                # A finished sidecar record restores
                # nothing new, but its progress can
                # still reconcile a primary copy of
                # the same incident that stands
                # unfinished (a terminal sidecar
                # record beside a primary still
                # holding its undo): merge it into
                # the matching copy, and only there.
                ref = record["ref"]
                if ref in settled:
                    continue
                if ref in known:
                    for held in records:
                        if held.get("ref") == ref:
                            merged = _merge_sidecar_progress(held, record)
                            held.clear()
                            held.update(merged)
                            break
                    continue
                slot_alarm = state.get(slot)
                if isinstance(slot_alarm, dict) and slot_alarm.get("ref") == ref:
                    merged = _merge_sidecar_progress(slot_alarm, record)
                    slot_alarm.clear()
                    slot_alarm.update(merged)
                continue
            if key == "model" and record.get("recovered_at") is None:
                # The rollback checker can clear this
                # alarm on a healthy probe and record
                # that probe in the primary (`last_ok_at`)
                # without ever acknowledging the sidecar
                # mirror. An empty slot alone is not
                # proof the outage still runs: a healthy
                # probe after the record opened means
                # the incident recovered while this
                # version was away, so the record returns
                # as recovered work — dated at that
                # healthy probe, the first recovery
                # evidence the primary holds — never as
                # the current alarm, and its notice is
                # never retried as a live one.
                last_ok = state.get("last_ok_at")
                opened = record.get("opened_at") or record.get("first_failed_at")
                if _usable_stamp(last_ok) and _usable_stamp(opened) and float(last_ok) > float(opened):
                    # `last_ok_at` is overwritten on every
                    # healthy run, so it bounds recovery
                    # from above; it is not the moment the
                    # model came back. `recovered_by` keeps
                    # the wording honest (exact durations
                    # belong to records that captured the
                    # first healthy probe themselves).
                    record = {**record, "recovered_at": float(last_ok), "recovered_by": True}
            if key == "cron" and record.get("recovered_at") is None and not isinstance(state.get(slot), dict):
                # The older checker clears the cron slot
                # on recovery and records that recovery as
                # a stimulus, without touching the sidecar.
                # That stimulus is the intervening-recovery
                # evidence the model path reads from
                # `last_ok_at`: with it, this record is
                # recovered work for the pending list,
                # never the live alarm for a later set of
                # stuck jobs. Without it the slot was lost
                # some other way (a rolled-back primary),
                # and the record returns as the live alarm.
                if stimuli.has("health", "recovered", record["ref"]):
                    record = {**record, "recovered_at": hand.now(), "recovered_by": True}
            ref = record["ref"]
            if ref in settled:
                # The settlement marker decides first:
                # a stale sidecar mirror of settled
                # work restores nothing, however much
                # progress it carries.
                continue
            if ref in known:
                # The primary pending list already
                # holds this incident, but a matching
                # ref does not prove it holds the same
                # progress: reconcile the two copies
                # so a sidecar-only `undo_owed` (the
                # sidecar replacement succeeded where
                # the primary one failed) reaches the
                # record that will retry the close,
                # instead of the ref suppressing it.
                for held in records:
                    if held.get("ref") == ref:
                        merged = _merge_sidecar_progress(held, record)
                        held.clear()
                        held.update(merged)
                        break
                continue
            alarm = state.get(slot)
            slot_ref = alarm.get("ref") if isinstance(alarm, dict) else None
            if slot_ref == ref:
                # The primary still holds this incident.
                # A sidecar record that already recovered
                # outranks a primary slot that still
                # reads active (the slot an older checker
                # would mistake for the current outage):
                # the recovered work moves to the retry
                # list and the slot frees.
                if record.get("recovered_at") is not None and alarm.get("recovered_at") is None:
                    if isinstance(alarm.get("issue"), int) and not record.get("issue"):
                        # The older checker filed this
                        # incident's notice itself while this
                        # version was away: its issue is the
                        # incident's issue, adopted here —
                        # bound to its repository, or
                        # provisionally when the slot record
                        # carries none — so recovery closes
                        # it instead of filing a second
                        # notice beside it. Disagreeing
                        # repository evidence adopts
                        # nothing: the number names another
                        # repository's issue.
                        adopted = dict(record)
                        if _adopt_issue(adopted, alarm):
                            record = adopted
                    # The slot copy's own progress (a
                    # confirmed comment, a close attempt)
                    # reconciles into the recovered
                    # record the same way, so moving the
                    # work to the retry list loses
                    # neither copy's progress.
                    record = _merge_sidecar_progress(record, alarm)
                    state[slot] = None
                    records.append(record)
                    known.add(ref)
                else:
                    # Both copies stand in the same
                    # phase: the sidecar's newer
                    # progress reconciles into the slot
                    # copy instead of the slot's ref
                    # suppressing it.
                    merged = _merge_sidecar_progress(alarm, record)
                    alarm.clear()
                    alarm.update(merged)
                continue
            if record.get("recovered_at") is None and not isinstance(alarm, dict):
                # An active alarm whose notice never
                # filed returns to its slot, never to the
                # recovery list: recovery runs only once
                # its lane reports healthy, and a still-
                # failing lane files the notice as the
                # live alarm it is.
                state[slot] = record
            else:
                records.append(record)
            known.add(ref)


def _repo_evidence(record: Mapping[str, Any]) -> str | None:
    """The repository a record's own evidence names: the
    verified repository of its adopted issue
    (`issue_repo`), its stored notice's repo, or a `repo`
    an adoption bound to it. None when the record carries
    none of them — a legacy record whose issue work ran
    under whatever `HEALTH_ISSUE_REPO` said at the time,
    which no later reader can reconstruct from the record
    alone."""
    if record.get("issue") and record.get("issue_repo"):
        return str(record["issue_repo"])
    notice = record.get("notice")
    if isinstance(notice, Mapping) and notice.get("repo"):
        return str(notice["repo"])
    repo = record.get("repo")
    return str(repo) if repo else None


def _adopt_issue(merged: Json, source: Mapping[str, Any]) -> bool:
    """Adopts SOURCE's filed issue number onto MERGED,
    bound to its repository: an issue number alone names
    nothing across repositories, so the number travels
    only with the repository evidence that filed it.
    When SOURCE carries no repository evidence, the
    number is adopted provisionally
    (`issue_repo_unverified`) and verified against the
    merged record's repository before any comment or
    close touches it. False when the two records'
    repository evidence disagrees — the issues belong
    to different repositories and neither record may
    claim the other's."""
    number = source.get("issue")
    if not isinstance(number, int):
        return True
    source_repo = _repo_evidence(source)
    merged_repo = _repo_evidence(merged)
    if source_repo and merged_repo and source_repo.lower() != merged_repo.lower():
        return False
    merged["issue"] = number
    merged["issue_error"] = None
    if source_repo:
        if not merged_repo:
            merged["repo"] = source_repo
        merged["issue_repo"] = source_repo
        merged.pop("issue_repo_unverified", None)
        # The adopted issue stands verified in
        # its repository, so it satisfies the
        # notice obligation a guard refusal was
        # recorded against: the refusal no longer
        # describes this record, exactly as a
        # confirmed create clears it.
        merged.pop("issue_refusal", None)
    else:
        # Provisional: the number may name
        # another repository's issue, so the
        # notice is still owed and a standing
        # refusal stays until verification
        # binds the issue to this incident.
        merged["issue_repo_unverified"] = True
    return True


def _cron_handoff(record: Mapping[str, Any], alarm: Mapping[str, Any]) -> str:
    """Whether a slot alarm and a pending cron record are
    one incident ("same"), a predecessor and its
    successor ("successor"), or cannot be told apart
    from the records ("unknown"). Ref equality is not
    the test: the older checker mints its cron ref from
    its own check time, so one uninterrupted outage
    carries two refs. The evidence is the jobs and the
    recovery moments: overlapping stuck jobs with no
    recovery recorded before the slot alarm opened are
    one incident; a pending record that recovered at or
    before the slot alarm opened is its predecessor;
    disjoint job sets are separate incidents."""
    record_jobs = {n for n in record.get("stale_jobs") or [] if isinstance(n, str)}
    alarm_jobs = {n for n in alarm.get("stale_jobs") or [] if isinstance(n, str)}
    recovered_at = record.get("recovered_at")
    opened_at = alarm.get("opened_at")
    # A recovery recorded at or before the slot alarm
    # opened separates the incidents on its own: the
    # pending incident ended before the slot's began, so
    # the slot is its successor even when a legacy slot
    # carries no job list to compare.
    if _usable_stamp(recovered_at) and _usable_stamp(opened_at) \
            and float(recovered_at) <= float(opened_at):
        return "successor"
    if not record_jobs or not alarm_jobs:
        return "unknown"
    if not (record_jobs & alarm_jobs):
        return "successor"
    if _usable_stamp(recovered_at) and _usable_stamp(opened_at):
        return "same"
    if recovered_at is None and _usable_stamp(opened_at) and _usable_stamp(record.get("opened_at")):
        return "same" if float(opened_at) >= float(record["opened_at"]) else "unknown"
    return "unknown"


def _merge_primary_owners(state: Json) -> None:
    """One incident, one filing owner across a sidecar
    failure. When a save could not reach the sidecar it
    published the live record in the primary's pending
    list with an empty slot; an older checker taking
    over while the lane is still down then raises its
    own alarm for the same incident in that slot and
    files its issue there, never consuming the pending
    copy. Without this merge the returning checker
    would adopt the pending copy, file a second notice
    beside the older checker's issue, and settle the
    slot separately. So a pending record and a slot
    alarm naming the same ref merge into one record —
    the filed issue number and the recovery evidence
    from either side, this version's stored notice
    preferred — and the merged record takes the slot
    while the incident is live, or the pending list
    once either side recovered."""
    for slot, records_key in (("alarm", "pending_recovery"), ("cron_alarm", "cron_pending_recovery")):
        alarm = state.get(slot)
        if not isinstance(alarm, dict) or not isinstance(alarm.get("ref"), str):
            continue
        records = _pending_list(state, records_key)
        for record in list(records):
            if record.get("ref") != alarm["ref"]:
                if slot != "cron_alarm":
                    continue
                # Cron refs are minted per checker, so
                # ref inequality proves nothing: the
                # handoff is decided on incident
                # continuity (jobs and recovery
                # moments). A successor keeps its own
                # notice; an unverifiable handoff stays
                # unresolved — the pending record's
                # filing waits while the slot alarm
                # stands — rather than opening a second
                # notice on a guess.
                handoff = _cron_handoff(record, alarm)
                if handoff == "successor":
                    # Proven separate incidents: an
                    # unresolved mark an earlier load
                    # left on the record no longer holds
                    # its filing beside the slot, and
                    # the slot's preserved issue goes
                    # with it — a record saved before
                    # the evidence carried the slot's
                    # opening moment would otherwise
                    # adopt the later incident's issue
                    # on the lane's title shape alone.
                    record.pop("handoff_unresolved", None)
                    record.pop("rollback_issue", None)
                    continue
                if handoff == "unknown":
                    record["handoff_unresolved"] = True
                    continue
            merged = dict(record)
            for key in ("recovered_at", "recovered_by", "alarm_noted",
                        "recovered_noted", "recovery_commented", "pending",
                        "recovery_comment_attempted_at", "recovery_comment_body"):
                if merged.get(key) is None and alarm.get(key) is not None:
                    merged[key] = alarm[key]
            if isinstance(alarm.get("issue"), int) and not isinstance(record.get("issue"), int):
                # The older checker filed this incident's
                # notice itself: its issue is the
                # incident's issue, adopted — bound to
                # its repository — so recovery closes it
                # instead of filing a second. Repository
                # evidence that disagrees keeps the two
                # records separate owners.
                if not _adopt_issue(merged, alarm):
                    continue
            if _stored_notice(merged) is None and _stored_notice(alarm) is not None:
                merged["notice"] = alarm["notice"]
            if merged.get("issue"):
                merged["issue_error"] = None
                if not merged.get("issue_repo_unverified"):
                    # A verified issue stands on the
                    # merged record, so the notice
                    # obligation is satisfied and a
                    # refusal recorded against the
                    # owed create no longer stands.
                    merged.pop("issue_refusal", None)
            merged.pop("handoff_unresolved", None)
            for key in ("alarm_noted", "recovered_noted", "recovery_commented"):
                if alarm.get(key):
                    merged[key] = True
            records.remove(record)
            if merged.get("recovered_at") is not None:
                records.append(merged)
                state[slot] = None
            else:
                state[slot] = merged
            break


def load() -> Json:
    try:
        state = json.loads(_path().read_text())
    except (FileNotFoundError, ValueError):
        state = copy.deepcopy(FRESH)
        _restore_pendings(state)
        _merge_primary_owners(state)
        return state
    # Deep-copied defaults: the pending lists are
    # mutated in place, and a shallow copy would let
    # one load's restored records leak into every
    # later load through FRESH itself.
    state = {**copy.deepcopy(FRESH), **state} if isinstance(state, dict) else copy.deepcopy(FRESH)
    _restore_pendings(state)
    _merge_primary_owners(state)
    return state


def _model_watch_mark(state: Mapping[str, Any]) -> str:
    """A fingerprint of the incident evidence this
    checker last saved: every incident ref standing
    in a slot or a pending list, the failure streak
    beside them, and the history's refs. The older
    checker preserves the watch and this mark when
    it saves, but settling an incident moves the
    fingerprint — a ref leaves the slots, the
    streak resets — so a mark that no longer
    matches the loaded state is reliable evidence
    a rollback ran inside the watch's interval,
    however short. The projection reads refs from
    slots and pending lists alike, so this
    checker's own demotion of a recovered record
    between the two never moves it."""
    refs = set()
    for slot in ("alarm", "cron_alarm"):
        alarm = state.get(slot)
        if isinstance(alarm, dict) and isinstance(alarm.get("ref"), str):
            refs.add(alarm["ref"])
    for key in ("pending_recovery", "cron_pending_recovery"):
        for record in state.get(key) or []:
            if isinstance(record, dict) and isinstance(record.get("ref"), str):
                refs.add(record["ref"])
    history = state.get("model_history")
    kept = sorted({entry["ref"] for entry in history
                   if isinstance(entry, dict) and isinstance(entry.get("ref"), str)}
                  ) if isinstance(history, list) else []
    projection = {"refs": sorted(refs), "failures": state.get("failures"),
                  "first_failed_at": state.get("first_failed_at"),
                  "last_ok_at": state.get("last_ok_at"),
                  "last_error": state.get("last_error"), "history": kept}
    return hashlib.sha256(
        json.dumps(projection, sort_keys=True, default=str).encode()).hexdigest()


def _stamp_model_watch(state: Json, now: float) -> None:
    """This checker's continuous watch over the
    model lane: stamped every check, restarted
    after a gap no run of this checker can
    explain, and restarted whenever the saved
    mark no longer matches the state it was taken
    over — the older checker ran inside the
    interval and may have cleared a sibling
    incident the history never recorded, so the
    interval never reads as covered, even when
    the two newer checks stand close together.
    Coverage needs both halves: the gap admits
    one on-time pinned interval (the job runs
    every 900 seconds, plus scheduling and probe
    slack), and the mark must still match — the
    gap alone establishes nothing, and a matching
    mark alone does not cover a missed check."""
    watch = state.get("model_history_watch")
    if (isinstance(watch, list) and len(watch) == 2
            and _usable_stamp(watch[0]) and _usable_stamp(watch[1])
            and now - float(watch[1]) <= MODEL_WATCH_COVERAGE_SECS
            and state.get("model_history_watch_mark") == _model_watch_mark(state)):
        state["model_history_watch"] = [float(watch[0]), now]
    else:
        state["model_history_watch"] = [now, now]


def save(state: Mapping[str, Any]) -> None:
    # The sidecar lands first, and a pending record is
    # never published in the primary alone: the older
    # checker clears the primary's active slot on a
    # healthy probe without filing a pending notice,
    # so work the mirror could not take must not be
    # handed to it — the save refuses and the next
    # check retries from the last published state.
    # A recovered-but-unfinished record likewise never
    # occupies the primary's active slot (the older
    # checker reads an occupied slot as the current
    # outage): in the written primary it rides the
    # pending list, and the sidecar carries it too.
    # A recovered record whose close an operator's
    # retitle or reopen superseded is finished work,
    # but it must leave the slot in the same write:
    # a terminal checkpoint taken the moment its
    # undo settles would otherwise publish it as an
    # active recovered alarm, and the older checker
    # would close by number the very issue the undo
    # just restored open.
    written = dict(state)
    for slot, records_key in (("alarm", "pending_recovery"), ("cron_alarm", "cron_pending_recovery")):
        alarm = written.get(slot)
        if isinstance(alarm, dict) and alarm.get("recovered_at") is not None and (
                _unfinished(alarm) or alarm.get("close_superseded_by_retitle")
                or alarm.get("close_superseded_by_reopen")):
            records = [dict(r) for r in written.get(records_key) or [] if isinstance(r, dict)]
            if all(r.get("ref") != alarm.get("ref") for r in records):
                records.append(dict(alarm))
            written[records_key] = records
            written[slot] = None
    pending_owed = any(_unfinished(r) for key in ("pending_recovery", "cron_pending_recovery")
                       for r in written.get(key) or [] if isinstance(r, dict)) or \
        _unfinished(written.get("alarm")) or _unfinished(written.get("cron_alarm"))
    if not _mirror_pendings(written) and pending_owed:
        # The sidecar alone cannot be replaced while the
        # primary stays writable. Refusing the whole
        # save would also refuse every independently
        # useful probe and alarm update this check made,
        # so publish the primary with the owed work
        # carried in its pending lists instead of its
        # slots: the lists are this version's own fields
        # (the older checker preserves and ignores them,
        # and the next load reads the work back from the
        # primary itself), while an owed record in a
        # slot would hand the older checker an incident
        # whose notice it would file as its own. The
        # in-memory state keeps its slots; only the
        # written primary demotes them, and the next
        # save retries the sidecar from these records.
        for slot, records_key in (("alarm", "pending_recovery"), ("cron_alarm", "cron_pending_recovery")):
            alarm = written.get(slot)
            if _unfinished(alarm):
                records = [dict(r) for r in written.get(records_key) or [] if isinstance(r, dict)]
                if all(r.get("ref") != alarm.get("ref") for r in records):
                    records.append(dict(alarm))
                written[records_key] = records
                written[slot] = None
    # The act and playbook lanes' retained
    # recoveries ride their alarm slots in the
    # written form while a slot stands free: the
    # older checker reads only those slots, so a
    # recovery saved solely in its recovery
    # record would be invisible to a fallback
    # that boots after the transition save, and
    # the predecessor issue would stay open with
    # nothing retrying its close. In the slot
    # the older checker closes it from the
    # record's own ref, since and issue; this
    # version loading the written form drops
    # the slot copy beside its recovery record
    # (see the two watchers), so the mirror is
    # never a second alarm here. A record with
    # no issue owes no close and needs no
    # mirror. The in-memory slots stay free.
    def _recovery_records(stored: Any) -> dict[str, Json]:
        if isinstance(stored, dict) and stored.get("ref"):
            return {str(stored["ref"]): stored}
        if isinstance(stored, dict):
            return {str(k): v for k, v in stored.items() if isinstance(v, dict)}
        return {}

    if not isinstance(written.get("act_alarm"), dict):
        _act_records = _recovery_records(written.get("act_recovery"))
        for _ref in sorted(_act_records):
            if _act_records[_ref].get("issue"):
                written["act_alarm"] = dict(_act_records[_ref])
                break
    _playbook_alarms: Json = dict(written.get("playbook_alarm") or {})
    _playbook_recoveries = written.get("playbook_recovery")
    if isinstance(_playbook_recoveries, dict):
        for _book in sorted(_playbook_recoveries):
            if isinstance(_playbook_alarms.get(_book), dict):
                continue
            _book_records = _recovery_records(_playbook_recoveries[_book])
            for _ref in sorted(_book_records):
                if _book_records[_ref].get("issue"):
                    _playbook_alarms[_book] = dict(_book_records[_ref])
                    break
    written["playbook_alarm"] = _playbook_alarms
    # The watch's mark is taken over the written
    # form: the next check recomputes it over what
    # it loads, and a mismatch proves another
    # writer — the older checker — saved in between.
    written["model_history_watch_mark"] = _model_watch_mark(written)
    tmp = _path().with_suffix(".tmp")
    tmp.write_text(json.dumps(written, indent=2, sort_keys=True) + "\n")
    tmp.replace(_path())


# --- words ----------------------------------------------------------------------------------------


def _when(at: float) -> str:
    return dt.datetime.fromtimestamp(at, dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def _span(secs: float) -> str:
    minutes = max(0, round(secs / 60))
    if minutes < 120:
        return f"{minutes} minutes"
    return f"{minutes // 60} hours {minutes % 60} minutes"


def _crons(errors: Mapping[str, int]) -> str:
    return ", ".join(f"{name} ({n})" for name, n in errors.items()) or "none"


def _repo() -> str:
    return hand.setting("HEALTH_ISSUE_REPO", DEFAULT_REPO) or DEFAULT_REPO


def _is_preview(got: Mapping[str, Any]) -> bool:
    """Whether a hand answer is a DRY_RUN rehearsal (`would_*`): it
    sent nothing live, so it confirms no create, comment or close."""
    return bool(got.get("dry_run")) or any(str(k).startswith("would_") for k in got)


def _alarm_repo(alarm: Mapping[str, Any]) -> str:
    """The repository an alarm's issue work belongs to. An
    adopted issue keeps the repository it was verified in
    (`issue_repo`): the number and its repository travel
    together, so a recovery comment or close never lands
    on the same number in the notice's repository. Without
    an adopted issue, the stored notice's repository — the
    one its create was first attempted on — so a retry
    never drifts to a repository the setting moved to
    meanwhile. Create reconciliation reads the notice's
    repository directly, so filing keeps its own target."""
    if alarm.get("issue") and alarm.get("issue_repo"):
        return str(alarm["issue_repo"])
    notice = alarm.get("notice")
    if isinstance(notice, Mapping) and notice.get("repo"):
        return str(notice["repo"])
    return str(alarm.get("repo") or _repo())


def _pending_list(state: Json, key: str) -> list[Json]:
    """The retired-alarm records under KEY, made a list in place: a
    state file from before the key existed (or one hand-edited into
    another shape) reads as no pending work, never a crash."""
    records = state.get(key)
    if not isinstance(records, list):
        records = []
        state[key] = records
    records[:] = [r for r in records if isinstance(r, dict)]
    return records


def _bind_verified_issue_title(alarm: Json, fallback: Any) -> None:
    """Bind the alarm to the exact title this incident
    published, the identity a later close retry must
    match exactly. A title family would also match
    another incident's issue filed under the same
    lane, so the binding is one exact title — the
    title admitted by the hand for this create (the
    stored notice's, which the hand's reconciliation
    already binds its creates by), never the title
    GitHub happens to hold when the number is
    recovered: an operator who retitled the issue
    before a lost create reply was reconciled must
    not have that replacement title become the
    binding a close retry then authorizes itself
    against. The readback speaks only when no
    published title is carried."""
    title = fallback if isinstance(fallback, str) and fallback else None
    if title is None:
        try:
            from teeny_hands.gh.client import GitHubApi, split_repo
            owner, name = split_repo(_alarm_repo(alarm))
            found = GitHubApi.from_settings().issue(owner, name, int(alarm["issue"]))
            if isinstance(found, Mapping) and isinstance(found.get("title"), str):
                title = found["title"]
        except Exception:  # noqa: BLE001 - no binding stands; the retry waits
            pass
    if title:
        alarm["verified_issue_title"] = title


def _stored_notice(alarm: Mapping[str, Any]) -> Json | None:
    """The alarm's stored first notice, when it is one: a dict
    naming its repository, title and body. Anything else (an
    alarm saved before notices were stored, a hand-edited state
    file) reads as no notice, so the caller builds and stores
    one instead of retrying a payload the hand must refuse."""
    notice = alarm.get("notice")
    if isinstance(notice, dict) and notice.get("repo") and notice.get("title") and "body" in notice:
        return notice
    return None


def _is_pending_recovery(alarm: Mapping[str, Any] | None) -> bool:
    """Whether an alarm's incident has recovered and only its GitHub
    side (an unfiled notice or an unclosed issue) is unfinished:
    such an alarm is a previous incident, never the active one."""
    return bool(alarm) and alarm.get("recovered_at") is not None


def _issue(state: Mapping[str, Any], holds: int, errors: Mapping[str, int]) -> Json:
    first = state["first_failed_at"]
    return {
        "repo": _repo(),
        # One incident, one create identity: a retry of
        # this notice reconciles against the hand's
        # ledger instead of filing a second issue when
        # the first attempt's answer was lost.
        "op": hashlib.sha256(f"outage:{int(first)}".encode()).hexdigest()[:32],
        "title": f"Teeny's model is not answering (since {_when(first)})",
        "body": (
            f"The pinned health check (bin/health) asks the model one short question through the core every"
            f" 15 minutes. The last {state['failures']} asks in a row failed.\n\n"
            f"- failing since: {_when(first)}\n"
            f"- last error: {state['last_error']}\n"
            f"- guard holds in the last hour because the judge could not be reached: {holds}\n"
            f"- cron runs that failed in the last hour: {_crons(errors)}\n\n"
            "Until the model answers again Teeny cannot think, reply, post or judge anything. Check the model"
            " provider's key and the model URL the core is given (bin/spine), then `bin/crons` and the guard"
            " holds.\n\n"
            "This issue is closed by the same check when the model answers again."
        ),
    }


def _open_issue(alarm: Json, issue: Json, checkpoint: Callable[[], None] | None = None) -> None:
    """Opens the alarm's issue, once; what happened goes on the alarm.

    The first notice attempted is stored on the alarm and reused
    verbatim on every retry until the create settles: the hand
    reconciles a create by its repository, title and `op` together,
    so recomputing any of them (a recovered model alarm whose
    `first_failed_at` was reset, a cron alarm whose oldest stuck
    job changed) would name a new operation and could file a
    second issue for one incident.

    CHECKPOINT, when given, persists the state holding
    this alarm before the create is sent: the notice
    and its operation land in the sidecar first, with
    the create recorded as owed, so a check that stops
    between the send and the save still reconciles the
    original operation next time instead of building a
    new notice. A checkpoint that fails sends nothing."""
    notice = _stored_notice(alarm)
    if notice is None:
        notice = dict(issue)
        alarm["notice"] = notice
    prior_error = alarm.get("issue_error")
    if checkpoint is not None and not hand.dry_run():
        # The checkpoint records this attempt's owed
        # create, but an earlier attempt the record
        # still calls uncertain (or checkpointed and
        # owed) keeps that standing in the saved
        # record too: overwriting it with a fresh
        # `not sent yet` would send recovery down
        # the adoption path, which never asks the
        # hand to reconcile the saved operation.
        prior = str(prior_error or "")
        if not (prior.startswith("uncertain") or prior.startswith("not sent yet")):
            alarm["issue_error"] = "not sent yet: the notice is checkpointed and its create is owed"
        try:
            checkpoint()
        except OSError:
            # A failed checkpoint proves only that this
            # attempt sent nothing; an earlier create the
            # record still calls uncertain (or checkpointed
            # and owed) keeps that standing, exactly as
            # the ledger-unavailable answer below does —
            # replacing it with this attempt's `not sent`
            # would send recovery down the adoption path,
            # which never asks the hand to reconcile the
            # saved operation.
            prior = str(prior_error or "")
            if prior.startswith("uncertain") or prior.startswith("not sent yet"):
                alarm["issue_error"] = prior_error
            else:
                alarm["issue_error"] = ("not sent: the notice could not be checkpointed, "
                                        "so its create was not sent")
            alarm["issue_dry_run"] = False
            return
    try:
        got = gh.open_issue(notice, judge=False)
    except hand.Refused as refused:
        # The guard runs before the hand looks the
        # operation up in its ledger, so a refusal
        # proves only that this retry sent nothing:
        # an earlier attempt the record still calls
        # uncertain (or checkpointed and owed) keeps
        # that standing, and the refusal is recorded
        # beside it. A first attempt's refusal is
        # its outcome.
        prior = str(prior_error or "")
        if prior.startswith("uncertain") or prior.startswith("not sent yet"):
            alarm["issue_error"] = prior_error
            alarm["issue_refusal"] = scrub(f"refused: {refused.reason}")
        else:
            # A first attempt's refusal is its outcome,
            # carried by issue_error itself; no separate
            # refusal stands beside it.
            alarm["issue_error"] = scrub(f"refused: {refused.reason}")
            alarm.pop("issue_refusal", None)
        alarm["issue_dry_run"] = False
        return
    except hand.HandError as error:
        alarm["issue_error"] = scrub(str(error))
        alarm.pop("issue_refusal", None)
        alarm["issue_dry_run"] = False
        return
    # Any answer past the guard supersedes an earlier
    # refusal: the draft reached the hand this time,
    # so the refusal no longer describes the attempt.
    alarm.pop("issue_refusal", None)
    if got.get("open_uncertain"):
        # GitHub may have accepted the notice and lost
        # the answer: an error, so the next check asks
        # again under the same identity and the hand
        # reconciles it instead of filing a second one.
        alarm["issue_error"] = "uncertain: GitHub may have accepted it; the next check reconciles it"
        alarm["issue_dry_run"] = False
    elif got.get("open_not_sent"):
        # The hand sent nothing (its ledger could not
        # record the create's intent): an error, so the
        # next check tries again instead of the alarm
        # standing as though its issue had opened.
        # But a retry that could not read the ledger
        # proves nothing about an earlier attempt that
        # may have landed: overwriting its `uncertain`
        # (or checkpointed `not sent yet`) with this
        # attempt's `not sent` would send recovery down
        # the adoption path, which never asks the hand
        # to reconcile the saved operation. The earlier
        # uncertainty stands until a readable ledger
        # settles it.
        prior = str(prior_error or "")
        if got.get("ledger_unavailable") and (
                prior.startswith("uncertain") or prior.startswith("not sent yet")):
            alarm["issue_error"] = prior_error
        else:
            alarm["issue_error"] = "not sent: the hand could not record its intent"
        alarm["issue_dry_run"] = False
    elif _is_preview(got):
        if prior_error or alarm.get("pending"):
            # A live obligation stands (an earlier live
            # attempt failed): the rehearsal sent
            # nothing, so it settles nothing. The error
            # and the pending state stay exactly as the
            # live attempt left them, and the next live
            # check retries the stored notice.
            alarm["issue_error"] = prior_error
        else:
            # No live attempt was ever made: this alarm
            # was born in rehearsal and carries no live
            # obligation to preserve.
            alarm["issue_dry_run"] = True
            alarm["issue_error"] = None
    else:
        number = got.get("number")
        if isinstance(number, int) and number > 0:
            alarm["issue"] = number
            _bind_verified_issue_title(alarm, got.get("title") or notice.get("title"))
            alarm["issue_error"] = None
            alarm["issue_dry_run"] = False
        else:
            # An answer that names no issue settles
            # nothing: GitHub may have accepted the
            # notice, so the create stays uncertain and
            # the next check reconciles the stored
            # identity instead of the alarm clearing
            # over a number nobody recorded.
            alarm["issue_error"] = "uncertain: GitHub answered without an issue number; the next check reconciles it"
            alarm["issue_dry_run"] = False


def _confirmed_issue(alarm: Mapping[str, Any]) -> Any:
    """The alarm's issue number as a confirmed fact: a
    provisionally adopted number (`issue_repo_unverified`)
    is not confirmed as this incident's issue, so stimuli
    carry no number for it until verification binds it."""
    if alarm.get("issue_repo_unverified"):
        return None
    return alarm.get("issue")


def _issue_line(alarm: Mapping[str, Any]) -> str:
    if alarm.get("issue") and alarm.get("issue_repo_unverified"):
        return ("a GitHub issue may already be open for this alarm, but its number could not be"
                " verified as this incident's yet; the next check tries again.")
    if alarm.get("issue"):
        return f"the health check opened {_alarm_repo(alarm)}#{alarm['issue']} so the operators see it."
    if alarm.get("issue_dry_run"):
        return "no issue was opened: DRY_RUN is on."
    line = f"opening an issue failed ({alarm.get('issue_error')})"
    if alarm.get("issue_refusal"):
        # The guard's current refusal stands beside
        # the unresolved create, not hidden inside
        # it: a notice the guard keeps refusing needs
        # its words changed, not just another check.
        line += f"; the guard currently refuses the notice ({alarm['issue_refusal']})"
    return line + "; the next check tries again."


def _model_first(alarm: Json, state: Mapping[str, Any]) -> float:
    """When the alarm's own outage first failed, from the alarm
    itself: stored at the raise, or read back from its `ref`
    (`outage:<first>`) for an alarm saved before the field
    existed. The state's `first_failed_at` is only a last resort
    before `opened_at`: by the time a retired alarm is retried it
    may name a successor outage, and substituting it would change
    the notice's title and `op` under the hand's reconciliation."""
    # Every candidate is validated the way recovery
    # will use it: a stored or ref-carried moment that
    # `_when` cannot render (an `inf` ref, a 1e20
    # stamp) is skipped for the next candidate, never
    # rendered into a crash mid-settle.
    first = alarm.get("first_failed_at")
    if not _usable_stamp(first):
        first = None
        ref = str(alarm.get("ref") or "")
        if ref.startswith("outage:"):
            try:
                candidate = float(ref.split(":", 1)[1])
            except ValueError:
                candidate = None
            if _usable_stamp(candidate):
                first = candidate
    if first is None and _usable_stamp(state.get("first_failed_at")):
        first = state.get("first_failed_at")
    if first is None:
        first = alarm["opened_at"]
    alarm["first_failed_at"] = first
    return float(first)


def _model_notice(state: Mapping[str, Any], alarm: Json, holds: int, errors: Mapping[str, int]) -> Json:
    """The model alarm's GitHub notice: the stored first attempt
    verbatim once one exists, else built from the alarm's own
    first failure (never the state's, which recovery resets) and
    stored, so every retry — during the outage, at recovery, and
    from the pending-recovery list — reconciles one identity."""
    notice = _stored_notice(alarm)
    if notice is not None:
        return notice
    first = _model_first(alarm, state)
    notice = _issue({"first_failed_at": first,
                     "failures": alarm.get("failures") or state.get("failures") or FAILURES_TO_ALARM,
                     "last_error": alarm.get("last_error") or state.get("last_error") or "the model did not answer"},
                    holds, errors)
    alarm["notice"] = notice
    return notice


def _alarm_stimulus(state: Mapping[str, Any], alarm: Json, now: float, holds: int,
                    errors: Mapping[str, int]) -> None:
    """The initial alarm stimulus, tracked on the alarm
    itself (`alarm_noted`): the GitHub notice is
    checkpointed before it is sent, so a check that
    stops after that checkpoint but before this
    stimulus would otherwise leave a saved alarm whose
    raise the mind never heard. The next check retries
    the stimulus under the saved ref; `stimuli.add`
    deduplicates that ref within the alarm kind, so a
    retry after a stop between the add and the save
    tells the mind once."""
    first = _model_first(alarm, state)
    # The incident's own saved streak and error first:
    # published at recovery (the raise was checkpointed
    # but never told), the state's counters already
    # describe the recovered lane, and the stimulus
    # must describe the alarm that was raised.
    failures = alarm.get("failures") if isinstance(alarm.get("failures"), int) else state.get("failures")
    error = alarm.get("last_error") or state.get("last_error")
    recovered_at = alarm.get("recovered_at")
    if _usable_stamp(recovered_at) and float(recovered_at) <= now:
        # First published after recovery (the raise was
        # checkpointed but never told): the incident is
        # historical, so the stimulus says so in past
        # tense and ends the duration at the recovery
        # moment — an upper bound when `recovered_by`
        # marks it as the first healthy probe this
        # version saw, not the moment the model came
        # back. The owed alarm still publishes before
        # the recovery stimulus; only its wording
        # changes.
        bound = "at most " if alarm.get("recovered_by") else ""
        stimuli.add(
            "health", "alarm", alarm["ref"],
            f"health alarm: your model did not answer for {bound}{_span(float(recovered_at) - first)}"
            f" ({failures} checks in a row since {_when(first)}); it recovered by {_when(float(recovered_at))}."
            f" last error: {error}. in the last hour the guard held {holds}"
            f" draft(s) because the judge could not be reached, and these cron runs failed: {_crons(errors)}."
            f" {_issue_line(alarm)}",
            payload={"failures": failures, "first_failed_at": first, "error": error,
                     "judge_holds": holds, "cron_errors": dict(errors), "issue": _confirmed_issue(alarm),
                     "recovered_at": float(recovered_at)},
        )
        alarm["alarm_noted"] = True
        return
    stimuli.add(
        "health", "alarm", alarm["ref"],
        f"health alarm: your model has not answered for {_span(now - first)} ({failures} checks in a row"
        f" since {_when(first)}). last error: {error}. in the last hour the guard held {holds}"
        f" draft(s) because the judge could not be reached, and these cron runs failed: {_crons(errors)}."
        f" until the model answers you cannot think, reply, post or judge. {_issue_line(alarm)}",
        payload={"failures": failures, "first_failed_at": first, "error": error,
                 "judge_holds": holds, "cron_errors": dict(errors), "issue": _confirmed_issue(alarm)},
    )
    alarm["alarm_noted"] = True


def _raise(state: Json, now: float, holds: int, errors: Mapping[str, int]) -> Json:
    first = state["first_failed_at"]
    alarm: Json = {"ref": f"outage:{int(first)}", "opened_at": now, "issue": None,
                   "first_failed_at": first, "failures": state["failures"], "last_error": state["last_error"]}
    state["alarm"] = alarm
    _open_issue(alarm, _model_notice(state, alarm, holds, errors), checkpoint=lambda: save(state))
    _alarm_stimulus(state, alarm, now, holds, errors)
    return alarm


def _reconcile_saved_create(alarm: Json, notice: Json | None) -> str:
    """What the hand's ledger and GitHub prove about the
    alarm's checkpointed create, asked read-only under
    its saved operation before any settlement treats
    the obligation as satisfied: "opened" (the create
    landed; its issue number is adopted on the alarm),
    "not_sent" (the hand proved the intent unsent and
    retired it, so no issue exists for this operation),
    or "uncertain" (the POST may have landed, the
    ledger or listing could not be read, or a rehearsal
    previewed the question — nothing is proven, so the
    obligation stands). Recovery evidence alone never
    answers this: a lane recovering proves the incident
    ended, not that anyone filed its notice."""
    if notice is None or not notice.get("op"):
        return "uncertain"
    try:
        got = gh.open_issue({**notice, "reconcile_only": True}, judge=False)
    except (hand.Refused, hand.HandError):
        return "uncertain"
    if _is_preview(got):
        return "uncertain"
    number = got.get("number")
    if isinstance(number, int) and number > 0 and got.get("opened_issue"):
        alarm["issue"] = number
        _bind_verified_issue_title(alarm, got.get("title") or notice.get("title"))
        alarm["issue_error"] = None
        alarm.pop("issue_refusal", None)
        alarm["issue_dry_run"] = False
        return "opened"
    if got.get("open_not_sent"):
        if got.get("ledger_unavailable"):
            # The hand could not read its ledger, so
            # its not-sent answer proves nothing about
            # the checkpointed attempt (the create may
            # have landed before its issue number was
            # saved): the notice stays pending until a
            # completed read-only reconciliation proves
            # the outcome.
            return "uncertain"
        return "not_sent"
    return "uncertain"


def _publish_owed_model_alarm(state: Mapping[str, Any], alarm: Json, now: float, holds: int,
                              errors: Mapping[str, int]) -> None:
    """The incident's initial alarm stimulus, published
    before its recovery settles it: a check that stopped
    after the notice checkpoint but before the stimulus
    left the raise untold, and a recovery that clears
    the alarm without it would end the incident with no
    alarm ever recorded. The saved incident details
    describe the earlier alarm; `stimuli.add`
    deduplicates by ref, so a stop between the add and
    its save still tells the mind once."""
    if not alarm.get("alarm_noted"):
        _alarm_stimulus(state, alarm, now, holds, errors)


def _publish_owed_cron_alarm(alarm: Json) -> None:
    """The cron incident's initial alarm stimulus from
    its saved details, as `_publish_owed_model_alarm`
    is the model's: published before settlement, so a
    recovery never clears an alarm whose raise was
    checkpointed but never told."""
    if alarm.get("alarm_noted"):
        return
    names = [name for name in alarm.get("stale_jobs") or [] if isinstance(name, str)]
    detail = ", ".join(names) if names else "enabled cron jobs (which ones is no longer recorded)"
    stimuli.add(
        "health", "alarm", alarm["ref"],
        f"health alarm: these cron jobs stopped running: {detail}. {_issue_line(alarm)}",
        payload={"stale_crons": [{"name": name} for name in names], "issue": _confirmed_issue(alarm)},
    )
    alarm["alarm_noted"] = True


def _oa_ops(body: str) -> set[str]:
    """The create-marker identities a body carries:
    only whole `<!-- oa-op:... -->` markers count,
    and only identities in the hand's own grammar —
    8 to 64 lowercase hex characters, the shape
    every operation identity the hand emits takes.
    The bare text "oa-op:" appears in prose — a
    last-error line quoting a failed command, say —
    and a substring match would read that prose as
    another incident's marker; identities are
    compared whole, never as substrings. Marker-like
    text outside the grammar is prose of the same
    kind: it carries no identity, so it proves
    nothing and the legacy checks decide. A
    well-formed identity that is not this
    incident's still proves another incident's
    filing."""
    return {identity for identity, _bound in _oa_marks(body)}


def _oa_marks(body: str) -> set[tuple[str, str | None]]:
    """The create markers a body carries, as
    (identity, title binding) pairs: a marker bound
    to a title (`oa-op:<identity>:<hash>`) names
    that create alone, while a marker written
    before titles were bound names its identity
    with no binding. Identities outside the hand's
    grammar carry nothing, as in `_oa_ops`."""
    marks: set[tuple[str, str | None]] = set()
    for raw in re.findall(r"<!-- oa-op:([^\s<>]+) -->", body):
        identity, sep, bound = raw.partition(":")
        if not re.fullmatch(r"[0-9a-f]{8,64}", identity):
            continue
        if sep and not re.fullmatch(r"[0-9a-f]{16}", bound):
            continue
        marks.add((identity, bound if sep else None))
    return marks


def _mark_binds(body: str, ops: list[str], title: Any) -> bool:
    """Whether a body marker binds it to one of OPS
    for the create titled TITLE: an unbound marker
    binds by identity alone (it predates title
    binding); a bound marker binds only the create
    whose title it carries, so another create
    under the same identity never binds here."""
    bound_title = (hashlib.sha256(title.encode()).hexdigest()[:16]
                   if isinstance(title, str) else None)
    return any(identity in ops and (bound is None or bound == bound_title)
               for identity, bound in _oa_marks(body))


def _incident_bound(alarm: Mapping[str, Any], lane: str, title: Any, body: Any) -> bool:
    """Whether an issue read back from GitHub is bound
    to THIS incident: its title is the stored
    notice's title or this incident's expected title
    (carrying its own first-failure or opening
    moment), or its body carries this incident's
    create marker (`oa-op` of the notice's `op`, or
    of the operation derived from the alarm's ref).
    A lane-wide title prefix alone binds nothing."""
    notice = _stored_notice(alarm)
    ops = []
    if notice and notice.get("op"):
        ops.append(str(notice["op"]))
    ref = str(alarm.get("ref") or "")
    if ref:
        ops.append(hashlib.sha256(ref.encode()).hexdigest()[:32])
    first = None
    if lane == "model" and _usable_stamp(alarm.get("opened_at")):
        first = _model_first(dict(alarm), {})
        if _usable_stamp(first):
            ops.append(hashlib.sha256(f"outage:{int(first)}".encode()).hexdigest()[:32])
    if isinstance(body, str) and _mark_binds(
            body, ops, notice.get("title") if notice else None):
        return True
    if not isinstance(title, str):
        return False
    expected = []
    if notice:
        expected.append(str(notice["title"]))
    elif lane == "model":
        if first is not None and _usable_stamp(first):
            expected.append(f"Teeny's model is not answering (since {_when(first)})")
    elif _usable_stamp(alarm.get("opened_at")):
        expected.append(f"Teeny's cron jobs stopped running (since {_when(alarm['opened_at'])})")
    # Exact title only: a stored lane-wide title is a
    # prefix of every later incident's "(since ...)"
    # title, so a prefix match would bind another
    # incident's issue to this record.
    return any(title == e for e in expected)


def _cron_title_evidence(alarm: Json, notice: Json, raw: Mapping[str, Any]) -> str:
    """Whether an exact-title cron filing binds
    to this incident ("bound"), proves another
    ("other"), or proves neither way
    ("unknown"): the filing's stuck entries
    against the saved notice's, exactly as the
    legacy search weighs them. A filing with
    no readable stuck list binds only on a
    saved job named verbatim in a form the
    guard leaves unchanged and no other roster
    job publishes under."""
    body = raw.get("body") if isinstance(raw.get("body"), str) else ""
    saved_entries = _stuck_entries(notice.get("body"))
    styled_body = _styled_notice_body(notice.get("body"))
    if styled_body is None and saved_entries:
        return "unknown"
    published_entries = _stuck_entries(styled_body) if styled_body is not None else []
    jobs = {n for n in alarm.get("stale_jobs") or [] if isinstance(n, str)}
    opened_at = float(alarm["opened_at"]) if _usable_stamp(alarm.get("opened_at")) else 0.0
    entries = _stuck_entries(body)
    if entries:
        if not saved_entries and not _usable_stamp(alarm.get("opened_at")):
            return "unknown"
        return _legacy_incident_evidence(entries, saved_entries, published_entries,
                                         jobs, opened_at, _effective_roster(alarm))
    folds = _roster_folds(_effective_roster(alarm), opened_at)
    if folds is None:
        return "unknown"
    for job in jobs:
        name = _guard_published_job(job, opened_at)
        if name is not None and name == job and job in body \
                and not (folds.get(job, set()) - {job}):
            return "bound"
    return "unknown" if jobs else "other"


def _sibling_compatible(filed: float, first: float, siblings: Any) -> bool:
    """Whether a filing moment also fits a sibling
    model incident — another record recovery knows
    (the live slot, a pending record): its first
    failure shares this incident's first-failure
    minute (so both incidents carry the same
    rounded failing-since stamp), the filing is
    not before that failure beyond the skew, and
    the sibling was still live or within its
    recovery limit when the filing landed. A
    filing that fits both incidents binds to
    neither on timestamp evidence alone."""
    for sibling in siblings or ():
        if not isinstance(sibling, Mapping) or not _usable_stamp(sibling.get("opened_at")):
            continue
        sib_first = _model_first(dict(sibling), {})
        if not _usable_stamp(sib_first):
            continue
        if int(float(sib_first) // 60) != int(float(first) // 60):
            continue
        if filed < float(sib_first) - 300:
            continue
        sib_recovered = sibling.get("recovered_at")
        if _usable_stamp(sib_recovered) and filed > float(sib_recovered) + 3600:
            continue
        return True
    return False


def _model_title_evidence(alarm: Json, notice: Json, raw: Mapping[str, Any],
                          siblings: Any = ()) -> str:
    """Whether an exact-title model filing binds to
    this incident ("bound"), proves another
    ("other"), or proves neither way ("unknown"):
    the title is only the search filter, never the
    proof — a prior incident's same-account filing
    in the listing must not satisfy this record's
    checkpoint. The filing binds on incident
    evidence: this incident's create marker in its
    body, its body's failing-since naming this
    incident's first failure, or its filing moment
    inside this incident's window (not before its
    first failure, not after its recovery). A body
    naming a different first failure, or a filing
    moment outside that window, proves another
    incident."""
    body = raw.get("body") if isinstance(raw.get("body"), str) else ""
    first = _model_first(dict(alarm), {}) if _usable_stamp(alarm.get("opened_at")) else None
    ops = []
    if notice.get("op"):
        ops.append(str(notice["op"]))
    if _usable_stamp(first):
        ops.append(hashlib.sha256(f"outage:{int(first)}".encode()).hexdigest()[:32])
    carried = _oa_ops(body)
    if _mark_binds(body, ops, notice.get("title")):
        return "bound"
    if carried:
        # A whole create marker stands in the body,
        # but it is not this incident's: the filing
        # proves another model incident, and the
        # rounded failing-since minute below must
        # not bind it to this one over that proof.
        # Bare "oa-op:" prose carries no marker and
        # proves nothing either way.
        return "other"
    match = re.search(r"failing since: ([^\n]+)", body)
    if match and _usable_stamp(first):
        named = _since_stamp(match.group(1).strip())
        if named is not None:
            if int(named // 60) != int(float(first) // 60):
                return "other"
            # The stamp names only the minute, so two
            # incidents starting inside one minute
            # share it: a filing GitHub recorded
            # before this incident's first failure is
            # the earlier incident's, however well
            # the minute matches. A filing inside the
            # skew before that failure cannot be told
            # from either incident's and stays
            # unresolved; only a filing at or after
            # the failure binds on the minute.
            filed = _iso_stamp(raw.get("created_at"))
            if filed is None:
                return "unknown"
            if filed < float(first) - 300:
                return "other"
            if filed < float(first):
                return "unknown"
            # The minute match is timestamp-only
            # evidence, so the recovery limit binds
            # it as it binds the filing-window
            # fallback below: a successor starting
            # in this incident's minute files under
            # the same rounded stamp, and a filing
            # past this incident's recovery limit
            # is that successor's, however well the
            # minute matches. Only this incident's
            # own marker, checked above, binds past
            # the limit.
            recovered = alarm.get("recovered_at")
            if _usable_stamp(recovered) and filed > float(recovered) + 3600:
                return "other"
            if siblings is None:
                # No reliable sibling history stands
                # beside this record (a rollback left
                # none): an empty slot proves nothing
                # about which incidents shared this
                # minute, so the minute alone binds
                # nothing. Only this incident's own
                # marker, checked above, binds.
                return "unknown"
            if _sibling_compatible(filed, float(first), siblings):
                # The same minute and window also fit
                # a sibling incident recovery knows:
                # a successor filing inside this
                # incident's recovery limit reads
                # exactly like this incident's own, so
                # timestamp evidence binds it to
                # neither. Only this incident's own
                # marker, checked above, binds past
                # that doubt.
                return "unknown"
            return "bound"
    created = _iso_stamp(raw.get("created_at"))
    if created is None or not _usable_stamp(first):
        return "unknown"
    if created < float(first) - 300:
        return "other"
    recovered = alarm.get("recovered_at")
    if _usable_stamp(recovered) and created > float(recovered) + 3600:
        return "other"
    if siblings is None:
        # As on the minute branch: without a
        # reliable sibling history the filing
        # window alone proves neither incident.
        return "unknown"
    if _sibling_compatible(created, float(first), siblings):
        # As on the minute branch: a filing window
        # a sibling incident shares proves neither
        # incident's filing.
        return "unknown"
    return "bound"


def _model_siblings(state: Json, alarm: Mapping[str, Any]) -> list[Json]:
    """The other model incidents recovery knows
    beside ALARM: the live slot's record, the
    pending model records, and the settled
    incidents the history kept, so a filing that
    fits one of them as well as ALARM binds to
    neither on timestamp evidence alone. A
    sibling whose alarm already cleared stays
    known through the history: its filing
    evidence did not change when its slot
    emptied, so the empty slot must not let that
    evidence bind to ALARM instead."""
    siblings = []
    slot = state.get("alarm")
    if isinstance(slot, dict) and slot.get("ref") != alarm.get("ref"):
        siblings.append(slot)
    for record in _pending_list(state, "pending_recovery"):
        if record.get("ref") != alarm.get("ref"):
            siblings.append(record)
    history = state.get("model_history")
    if isinstance(history, list):
        for entry in history:
            if isinstance(entry, dict) and entry.get("ref") != alarm.get("ref"):
                siblings.append(entry)
    return siblings


def _model_sibling_evidence(state: Json, alarm: Mapping[str, Any]) -> list[Json] | None:
    """The sibling evidence settlement may weigh
    for ALARM, or None when no reliable sibling
    history stands beside it: a record a rollback
    recovered (`recovered_by`, or rollback
    evidence preserved on it) in a state that
    never kept a model history may have had
    siblings the rollback cleared without a
    trace, so an empty slot beside it is not
    proof that no sibling shared its minute.
    None keeps timestamp-only matches unresolved;
    a matching operation marker still binds."""
    if alarm.get("recovered_by") or alarm.get("rollback_issue") \
            or alarm.get("superseded_by_rollback"):
        # The history key alone proves nothing about
        # the rollback interval: the older checker
        # preserves the history without recording the
        # incidents it clears, so one unrelated entry
        # would otherwise vouch for a sibling list the
        # rollback may have emptied. The history rules
        # siblings out only beside evidence this
        # checker watched continuously across the
        # incident — its watch, stamped on every check
        # and restarted after any gap or any save its
        # mark cannot vouch for, reaching from
        # before the incident opened. Without that
        # coverage the match stays unresolved; a
        # matching operation marker still binds.
        if "model_history" not in state:
            return None
        watch = state.get("model_history_watch")
        opened = alarm.get("opened_at") or alarm.get("first_failed_at")
        if not (isinstance(watch, list) and len(watch) == 2
                and _usable_stamp(watch[0]) and _usable_stamp(opened)
                and float(watch[0]) <= float(opened)):
            return None
    return _model_siblings(state, alarm)


def _remember_model_incidents(state: Json, records: list[Json]) -> None:
    """Keeps settled model incidents in the
    state's bounded history — ref, first
    failure, opening and recovery moments — so
    a later incident's timestamp evidence is
    still weighed against them after their
    slots and pending records are gone."""
    if not records:
        return
    history = state.get("model_history")
    kept = [entry for entry in history if isinstance(entry, dict)] \
        if isinstance(history, list) else []
    known = {entry.get("ref") for entry in kept}
    for record in records:
        ref = record.get("ref")
        if not isinstance(ref, str) or not ref or ref in known:
            continue
        entry: Json = {"ref": ref}
        for key in ("first_failed_at", "opened_at", "recovered_at"):
            if _usable_stamp(record.get(key)):
                entry[key] = record[key]
        kept.append(entry)
        known.add(ref)
    state["model_history"] = kept[-50:]


def _all_creator_issues(api, owner: str, name: str, me: str | None) -> list | None:
    """Every issue this account filed in the repository, read whole:
    pages of the newest-first creator listing until a short page ends
    it. None when any page cannot be read or the listing does not end
    within the page bound — an incomplete read proves no absence, so
    the caller stays pending instead of opening a second notice.
    Every row is validated before its page counts as read: a row
    positively identified as a pull request carries no issue identity
    to validate, but an issue row whose number, title or state cannot
    be read makes the whole listing unreadable — callers skip such a
    row, so accepting the page as complete could prove a notice
    absent beside the very filing the row failed to identify, and
    open a duplicate."""
    found: list = []
    for page in range(1, 51):
        query = [("state", "all"), ("per_page", "100"), ("page", str(page)),
                 ("sort", "created"), ("direction", "desc")]
        if me:
            query.append(("creator", me))
        try:
            batch = api.call("GET", api._path("repos", owner, name, "issues"),
                             query=tuple(query))
        except Exception:  # noqa: BLE001 - unreadable proves nothing
            return None
        if not isinstance(batch, list):
            return None
        for row in batch:
            if not isinstance(row, Mapping):
                return None
            pr = row.get("pull_request")
            if pr is not None:
                # Only a positively identified pull
                # request skips issue validation: the
                # mapping GitHub sends names the pull
                # request by its own URLs, so an empty
                # or null-ish marker proves no identity
                # either way — consumers read the marker
                # by truthiness, and an unidentified row
                # could otherwise be dropped from a
                # listing still called complete. A
                # present but unidentifying value makes
                # the whole listing unreadable.
                if isinstance(pr, Mapping) and any(
                        isinstance(pr.get(key), str) and pr.get(key)
                        for key in ("url", "html_url", "diff_url", "patch_url")):
                    continue
                return None
            number = row.get("number")
            title = row.get("title")
            if not (isinstance(number, int) and not isinstance(number, bool) and number > 0
                    and isinstance(title, str) and title
                    and row.get("state") in ("open", "closed")):
                return None
        found.extend(batch)
        if len(batch) < 100:
            return found
    return None


def _adopt_existing_notice(alarm: Json, notice: Json | None, siblings: Any = ()) -> str:
    """Reconciles a checkpointed-but-unsent create
    against the repository before settlement sends
    it: an older checker may have filed this same
    incident's notice under its own operation (and
    closed it on recovery) while this version was
    away, leaving this record's saved create owed
    beside a notice that already exists. An issue
    carrying the notice's exact title, filed by
    this account, is adopted as the incident's
    issue instead of a second one being opened:
    "adopted", "none" (no such issue in the whole
    creator listing), or "unreadable" (the listing could
    not be read, or every exact-title filing in
    it proved neither incident, so nothing is
    proven and the record stays pending; an
    ambiguous filing never ends the scan early,
    because a later entry may carry this
    incident's exact marker). A rehearsal adopts
    nothing: its preview settles no live create."""
    if notice is None or not notice.get("title") or hand.dry_run():
        return "none"
    repo = str(notice.get("repo") or _alarm_repo(alarm))
    from teeny_hands.gh.client import GitHubApi, split_repo, user
    try:
        owner, name = split_repo(repo)
        api = GitHubApi.from_settings()
        me = user()
    except Exception:  # noqa: BLE001 - unreadable proves nothing; the record stays pending
        return "unreadable"
    got = _all_creator_issues(api, owner, name, me)
    if got is None:
        return "unreadable"
    ambiguous = False
    for raw in got:
        if not isinstance(raw, Mapping) or raw.get("pull_request"):
            continue
        if raw.get("title") != notice["title"]:
            continue
        login = (raw.get("user") or {}).get("login") if isinstance(raw.get("user"), Mapping) else None
        if me and login and login != me:
            continue
        number = raw.get("number")
        if not isinstance(number, int) or number <= 0:
            continue
        if str(notice["title"]).startswith("Teeny's cron jobs stopped running"):
            # A cron title names the earliest
            # missed slot, not the job: another
            # job's notice for the same slot
            # carries the identical title, so the
            # title is a search filter, never
            # proof. The filing binds only on
            # the same cron incident evidence
            # the legacy search requires; a
            # filing proving another incident is
            # skipped, and one proving neither
            # way leaves the record pending.
            verdict = _cron_title_evidence(alarm, notice, raw)
            if verdict == "other":
                continue
            if verdict != "bound":
                # Ambiguous, not disproven: a later
                # listing entry may still carry this
                # incident's own proof, so the scan
                # keeps the candidate and looks on;
                # only a scan with no bound filing
                # leaves the record pending below.
                ambiguous = True
                continue
        if str(notice["title"]).startswith("Teeny's model is not answering"):
            # As on the cron lane, the model title is
            # a search filter, never proof: the
            # filing binds only on this incident's
            # evidence (its marker, its first
            # failure, its filing window); a filing
            # proving another incident is skipped,
            # and one proving neither way leaves the
            # record pending.
            verdict = _model_title_evidence(alarm, notice, raw, siblings)
            if verdict == "other":
                continue
            if verdict != "bound":
                # As on the cron lane: an ambiguous
                # filing proves neither incident, but
                # a later entry may carry this
                # incident's exact operation marker,
                # which binds authoritatively. The
                # candidate is kept and the scan
                # continues; without a bound filing
                # the notice stays pending below.
                ambiguous = True
                continue
        reopened = False
        comment_stands = False
        if raw.get("state") != "closed":
            if _saved_close_completed(alarm, repo, number):
                # The preserved evidence already
                # records this issue's completed
                # close: that saved confirmation
                # settles the adoption (the matching
                # progress restores its stamps), so
                # no events read is owed first — an
                # events error must not hold the
                # incident pending over a close
                # already proven.
                reopened = True
            else:
                # An open exact-title match may be a
                # notice the older checker filed and
                # closed between checks, since reopened
                # by an operator: the same reopen check
                # the legacy search runs decides, and an
                # unreadable event history adopts
                # nothing yet.
                verdict = _recovery_close_reopened(api, owner, name, number)
                if verdict is None:
                    return "unreadable"
                reopened, comment_stands = verdict
        alarm["issue"] = number
        if isinstance(raw.get("title"), str):
            # The adopted filing's own verified title:
            # a close retry binds to it exactly, so an
            # adopted rollback notice under its own
            # slot's words still closes, and another
            # incident's filing never does.
            alarm["verified_issue_title"] = raw["title"]
        alarm["repo"] = repo
        alarm["issue_repo"] = repo
        alarm["issue_error"] = None
        # The adopted filing satisfies the notice
        # obligation the guard refusal stood
        # against, so the refusal clears with the
        # error, as a confirmed create clears it.
        alarm.pop("issue_refusal", None)
        alarm["issue_dry_run"] = False
        alarm.pop("issue_repo_unverified", None)
        if raw.get("state") == "closed":
            # The older checker already recorded the
            # recovery on it; the close below confirms
            # the state without a second comment.
            alarm["recovery_commented"] = True
        elif reopened:
            # Closed once, then reopened: an
            # operator's decision stands, so the
            # completed close is not retried over it.
            alarm["recovery_commented"] = True
            alarm["rollback_close_completed"] = True
            if not _usable_stamp(alarm.get("close_attempted_at")):
                alarm["close_attempted_at"] = hand.now()
        elif comment_stands:
            # The recovery comment stands but pairs
            # with no close (it landed after an
            # operator's reopen, and its close did
            # not): the comment is progress, the
            # close stays owed, and settlement
            # retries the close without reposting.
            alarm["recovery_commented"] = True
        return "adopted"
    if ambiguous:
        # The scan read the whole listing and
        # found filings that prove neither
        # incident but none that binds: nothing
        # is proven either way, so the record
        # stays pending exactly as an unreadable
        # listing leaves it.
        return "unreadable"
    return "none"


def _since_stamp(text: str) -> float | None:
    """A cron notice title's missed-slot moment, in
    either shape the title builders write: the live
    builder's ISO stamp, or the legacy builder's
    `YYYY-MM-DD HH:MM UTC`. None when neither reads."""
    stamp = _iso_stamp(text)
    if stamp is not None:
        return stamp
    try:
        parsed = dt.datetime.strptime(text, "%Y-%m-%d %H:%M UTC")
    except ValueError:
        return None
    return parsed.replace(tzinfo=dt.timezone.utc).timestamp()


def _apply_rollback_progress(alarm: Json, evidence: Mapping[str, Any]) -> None:
    """Restores the rollback slot's settlement progress
    from its preserved evidence onto an adopted alarm:
    a slot that already commented carries that progress
    (and the exact words it sent, so a lost reply can
    be read back instead of posted twice), and a slot
    whose close completed settles here without a
    second comment or PATCH — an issue open again
    after a completed close was reopened by an
    operator, and the close below leaves it open. A
    close still owed (comment landed, close attempted
    but unconfirmed) keeps its attempt stamp, so the
    retry verifies state before closing again."""
    if evidence.get("recovery_commented"):
        alarm["recovery_commented"] = True
    if isinstance(evidence.get("recovery_comment_body"), str):
        alarm["recovery_comment_body"] = evidence["recovery_comment_body"]
    if _usable_stamp(evidence.get("recovery_comment_attempted_at")):
        # The attempt moment travels with its body:
        # without it the new owner cannot read a
        # lost-reply comment back and posts it again.
        alarm["recovery_comment_attempted_at"] = float(evidence["recovery_comment_attempted_at"])
    close_stamp = evidence.get("close_attempted_at")
    if evidence.get("close_superseded_by_retitle"):
        # The preserved close was superseded by a
        # retitle: that outcome rides into the
        # adoption, so the close below ends as
        # retitled instead of treating the issue as
        # a completed close an operator reopened.
        alarm["close_superseded_by_retitle"] = True
    if evidence.get("already_closed_other_title"):
        # The preserved disposition is the distinct
        # one — already closed under another title
        # before any close was sent — and it rides
        # into the adoption beside the generic
        # retitle mark, so the adopting record
        # settles with that wording, never as an
        # issue left open.
        alarm["already_closed_other_title"] = True
    if evidence.get("closed"):
        alarm["recovery_commented"] = True
        alarm["rollback_close_completed"] = True
        if _usable_stamp(close_stamp):
            alarm["close_attempted_at"] = float(close_stamp)
    elif _usable_stamp(close_stamp):
        alarm["close_attempted_at"] = float(close_stamp)


def _apply_matching_rollback_progress(alarm: Json) -> None:
    """Applies the preserved rollback progress when an
    adoption — by exact title or by the legacy
    search — landed on the very issue the evidence
    names (same repository, same number): the saved
    close progress stands regardless of how the
    issue was found, so a completed close an
    operator reopened is never commented on or
    closed again. Evidence naming another issue
    stays for `_reconcile_rollback_issue`."""
    evidence = alarm.get("rollback_issue")
    if not isinstance(evidence, Mapping):
        return
    if evidence.get("number") != alarm.get("issue"):
        return
    if str(evidence.get("repo") or _alarm_repo(alarm)) != str(alarm.get("issue_repo") or _alarm_repo(alarm)):
        return
    _apply_rollback_progress(alarm, evidence)
    alarm.pop("rollback_issue", None)


def _saved_close_completed(alarm: Json, repo: str, number: int) -> bool:
    """Whether the preserved rollback evidence already
    records a completed close of this very issue
    (same repository, same number): that saved
    confirmation settles an adoption on its own, so
    no events read is owed before it is used."""
    evidence = alarm.get("rollback_issue")
    if not isinstance(evidence, Mapping) or not evidence.get("closed"):
        return False
    if evidence.get("number") != number:
        return False
    return str(evidence.get("repo") or _alarm_repo(alarm)) == repo


def _issue_reopen_history(api: Any, owner: str, name: str,
                          number: int) -> tuple[bool, float | None, str | None, float | None] | None:
    """An open issue's close/reopen history from its
    events: whether a `reopened` event follows the
    last `closed` one, that close's moment and
    actor when the event carries them, and the
    reopen's moment. None when the events cannot
    be read, so nothing is proven either way."""
    reopened = False
    last_closed: float | None = None
    close_actor: str | None = None
    reopened_at: float | None = None
    # Every page: a reopen on a later page is the
    # decision that matters, and a page that cannot
    # be read proves nothing either way.
    for page in range(1, 101):
        try:
            got = api.call("GET", api._path("repos", owner, name, "issues", str(number), "events"),
                           query=(("per_page", "100"), ("page", str(page))))
        except Exception:  # noqa: BLE001 - unreadable proves nothing; the record stays pending
            return None
        if not isinstance(got, list):
            return None
        for event in got:
            if not isinstance(event, Mapping):
                continue
            if event.get("event") == "closed":
                reopened = False
                reopened_at = None
                last_closed = _iso_stamp(event.get("created_at"))
                actor = event.get("actor")
                close_actor = actor.get("login") if isinstance(actor, Mapping) else None
                if not isinstance(close_actor, str):
                    close_actor = None
            elif event.get("event") == "reopened":
                reopened = True
                reopened_at = _iso_stamp(event.get("created_at"))
        if len(got) < 100:
            return reopened, last_closed, close_actor, reopened_at
    return None


def _reopened_after(api: Any, owner: str, name: str, number: int, closed_at: str) -> bool | str | None:
    """Whether the issue's events carry a reopen
    after the named closure: True when one stands
    (the standing closure is a later one), False
    when the whole history reads without one,
    None when nothing is proven — the events
    cannot be read, or a reopen stands in the
    closure's own second and cannot be ordered
    against it."""
    owed_stamp = _iso_stamp(closed_at)
    if owed_stamp is None:
        return None
    # A reopen stamped in the owed closure's own
    # second cannot be ordered against it: the
    # stamps carry no finer grain, so the reopen
    # may precede that closure (an earlier cycle
    # inside one second) or follow it. That is
    # ambiguous, never absent — unless a later
    # reopen proves the ordering outright.
    same_second = False
    for page in range(1, 101):
        try:
            got = api.call("GET", api._path("repos", owner, name, "issues", str(number), "events"),
                           query=(("per_page", "100"), ("page", str(page))))
        except Exception:  # noqa: BLE001 - unreadable proves nothing
            return None
        if not isinstance(got, list):
            return None
        for event in got:
            if isinstance(event, Mapping) and event.get("event") == "reopened":
                stamp = _iso_stamp(event.get("created_at"))
                if stamp is None:
                    return None
                if stamp > owed_stamp:
                    return True
                if stamp == owed_stamp:
                    same_second = True
        if len(got) < 100:
            # A readable history whose reopen
            # stands in the closure's own second
            # is ambiguous, never a transient
            # failure: retrying reads the same
            # history and decides nothing, so the
            # caller hands it to an operator
            # instead of promising another try.
            return "ambiguous" if same_second else False
    return None


def _replacement_closure(api: Any, owner: str, name: str, number: int,
                         closed_at: str) -> bool | None:
    """Whether the issue's events carry a closure
    other than the named one: True when a second
    closed event stands at or after the named
    closure's stamp (a reclose inside its own
    second counts — the named closure is the
    first closed event at that stamp), False
    when the whole history reads with only the
    named closure, None when nothing is proven."""
    owed_stamp = _iso_stamp(closed_at)
    if owed_stamp is None:
        return None
    same_second = 0
    for page in range(1, 101):
        try:
            got = api.call("GET", api._path("repos", owner, name, "issues", str(number), "events"),
                           query=(("per_page", "100"), ("page", str(page))))
        except Exception:  # noqa: BLE001 - unreadable proves nothing
            return None
        if not isinstance(got, list):
            return None
        for event in got:
            if isinstance(event, Mapping) and event.get("event") == "closed":
                stamp = _iso_stamp(event.get("created_at"))
                if stamp is None:
                    return None
                if stamp > owed_stamp:
                    return True
                if stamp == owed_stamp:
                    same_second += 1
                    if same_second > 1:
                        return True
        if len(got) < 100:
            return False
    return None


def _issue_rename_verdict(repo: str, number: int, raw_name: str, styled_name: str,
                          since_stamp: str, current_title: str) -> str:
    """What the issue's rename history proves:
    "none" when the whole history reads without a
    rename, "harmless" when the history starts at
    this incident's verified title and the last
    rename restored the standing title,
    "repurposed" when a rename carried the issue
    from another incident's alarm title, and
    "unknown" when the events cannot be read or
    cannot distinguish a harmless edit from a
    repurposing. A rename alone is no proof: an
    operator may edit a title and restore it, and
    the issue still belongs to its incident — but
    a one-way rename into the standing title
    from some other title proves nothing about
    whose issue this is."""
    from teeny_hands.gh.client import GitHubApi, split_repo
    try:
        owner, name = split_repo(repo)
        api = GitHubApi.from_settings()
    except Exception:  # noqa: BLE001 - unreadable proves nothing
        return "unknown"
    renames: list[tuple[str, str]] = []
    for page in range(1, 101):
        try:
            got = api.call("GET", api._path("repos", owner, name, "issues", str(number), "events"),
                           query=(("per_page", "100"), ("page", str(page))))
        except Exception:  # noqa: BLE001 - unreadable proves nothing
            return "unknown"
        if not isinstance(got, list):
            return "unknown"
        for event in got:
            if isinstance(event, Mapping) and event.get("event") == "renamed":
                rename = event.get("rename")
                if not isinstance(rename, Mapping):
                    return "unknown"
                renames.append((str(rename.get("from") or ""), str(rename.get("to") or "")))
        if len(got) < 100:
            break
    else:
        return "unknown"
    if not renames:
        return "none"
    pattern = re.compile(r"Teeny's playbook (\S+) has failed \d+ runs in a row \(since (.+)\)")
    for before, _after in renames:
        match = pattern.fullmatch(before)
        if match and (match.group(1) not in (raw_name, styled_name)
                      or match.group(2) != since_stamp):
            # The issue once stood under another
            # incident's alarm title: it was
            # repurposed, whatever it is called now.
            return "repurposed"
    if renames[-1][1] != current_title:
        return "unknown"
    # A rename history is harmless only when it
    # starts at this incident's verified title:
    # an operator edited that title and later
    # restored it. A one-way rename from some
    # other title into the standing one proves
    # nothing about whose issue this is — the
    # number may name a stranger's filing that
    # was retitled to look like this incident's
    # — so it stays unresolved.
    first = pattern.fullmatch(renames[0][0])
    if first and first.group(1) in (raw_name, styled_name) \
            and first.group(2) == since_stamp:
        return "harmless"
    return "unknown"


def _playbook_body_ties(raw_name: str, styled_name: str, body: str, since_stamp: str) -> bool:
    """Whether a notice body ties its filing to
    this playbook's incident: the body names the
    playbook and its failing-since stamp, in a
    form no other playbook could have published.
    The hand styles the body before posting, so
    the published name is the styled one (`clean`
    for `clean-dyor`) — but styling can erase
    the very distinction between two playbooks:
    `clean` and `clean-dyor` publish the same
    styled name, so that name proves neither.
    A name form proves this playbook only when
    no neighbouring playbook — the raw name with
    a disclaimer suffix added or stripped —
    publishes under it, literally or styled.
    The raw name verbatim still proves its
    playbook when it survives that test (no
    neighbour publishes `clean-dyor`); a form
    styling made ambiguous proves nothing, and
    the filing needs prompt timing or an
    operator instead."""
    if f"failing since: {since_stamp}" not in body:
        return False
    candidates = {raw_name + "-dyor", raw_name + "-nfa"}
    for suffix in ("-dyor", "-nfa"):
        if raw_name.endswith(suffix) and len(raw_name) > len(suffix):
            candidates.add(raw_name[:-len(suffix)])
    candidates.discard(raw_name)
    try:
        from teeny_hands.guard.style import apply_house_style

        def forms(name: str) -> set[str]:
            return {name, apply_house_style(name).text.strip() or name}
    except Exception:  # noqa: BLE001 - styling unknown: only the raw name can prove
        def forms(name: str) -> set[str]:
            return {name}
    other_forms: set[str] = set()
    for candidate in candidates:
        other_forms |= forms(candidate)
    return any(f"of the {form} playbook" in body and form not in other_forms
               for form in (raw_name, styled_name))


# The openings of the recovery comments the health
# close paths post (this version's and the older
# checker's), plus this version's marker: what a
# recovery close leaves on the issue before its
# PATCH, and an operator's close does not.
_RECOVERY_COMMENT_OPENINGS = (
    "The model answers again.",
    "Every enabled cron job is on schedule again.",
    "The cron jobs this alarm named recovered",
    "A playbook draft was answered again.",
    "An embedding worked again.",
)


def _is_recovery_comment(body: Any) -> bool:
    """Whether a comment's words are a health
    recovery comment: this version's marker, or
    one of the close paths' openings."""
    if not isinstance(body, str):
        return False
    if "<!-- health-recovery:" in body:
        return True
    return body.lstrip().startswith(_RECOVERY_COMMENT_OPENINGS)


def _recovery_close_comment(api: Any, owner: str, name: str, number: int,
                            last_closed: float | None, close_actor: str | None,
                            reopened_at: float | None) -> tuple[bool, bool] | None:
    """This account's recovery comment on the
    issue, read over the complete listing:
    `(paired, stands)`. `paired` — the comment
    proves the last close was this account's
    recovery close: the close event's actor is
    this account, and the comment stands in the
    order the close paths write it, posted no
    earlier than an hour before that close and
    never after it (a comment posted after an
    operator's reopen confirms the recovery, not
    the close the operator undid). `stands` —
    such a comment is on the issue at all, so
    its progress is preserved even when it pairs
    with no close. None when any page, the
    local identity, or the close's own moment
    cannot be read, so nothing is proven either
    way; a close whose actor cannot be read
    pairs with nothing yet."""
    if last_closed is None:
        return None
    from teeny_hands.gh.client import user
    try:
        me = user()
    except Exception:  # noqa: BLE001 - an unreadable identity proves nothing either way
        return None
    if not me:
        return None
    if close_actor is None:
        # Without the close's actor, whose close
        # it was cannot be established: pairing
        # would be a guess from timestamps alone.
        return None
    stands = False
    # Every page: the first hundred comments prove
    # presence, never absence.
    for page in range(1, 101):
        try:
            got = api.call("GET", api._path("repos", owner, name, "issues", str(number), "comments"),
                           query=(("per_page", "100"), ("sort", "created"), ("direction", "desc"),
                                  ("page", str(page))))
        except Exception:  # noqa: BLE001 - unreadable proves nothing; the record stays pending
            return None
        if not isinstance(got, list):
            return None
        for raw in got:
            if not isinstance(raw, Mapping) or not _is_recovery_comment(raw.get("body")):
                continue
            login = (raw.get("user") or {}).get("login") if isinstance(raw.get("user"), Mapping) else None
            if login != me:
                continue
            posted = _iso_stamp(raw.get("created_at"))
            if posted is None:
                continue
            stands = True
            if close_actor == me and last_closed - 3600 <= posted <= last_closed \
                    and (reopened_at is None or posted <= reopened_at):
                return True, True
        if len(got) < 100:
            return False, stands
    return None


def _recovery_comment_stands(api: Any, owner: str, name: str, number: int) -> bool | None:
    """Whether this account's recovery comment stands
    on the issue at all, read over the complete
    listing independently of any close/reopen
    history: a rollback checker can post the comment,
    fail its close PATCH, and clear its alarm, leaving
    an open issue that was never reopened with the
    comment already landed — adoption must read that
    progress before settlement posts the comment a
    second time. True when such a comment stands,
    False only when a complete readable listing
    proves none does, None when any page or the
    local identity cannot be read."""
    from teeny_hands.gh.client import user
    try:
        me = user()
    except Exception:  # noqa: BLE001 - an unreadable identity proves nothing either way
        return None
    if not me:
        return None
    for page in range(1, 101):
        try:
            got = api.call("GET", api._path("repos", owner, name, "issues", str(number), "comments"),
                           query=(("per_page", "100"), ("sort", "created"), ("direction", "desc"),
                                  ("page", str(page))))
        except Exception:  # noqa: BLE001 - unreadable proves nothing; the record stays pending
            return None
        if not isinstance(got, list):
            return None
        for raw in got:
            if not isinstance(raw, Mapping) or not _is_recovery_comment(raw.get("body")):
                continue
            login = (raw.get("user") or {}).get("login") if isinstance(raw.get("user"), Mapping) else None
            if login == me:
                return True
        if len(got) < 100:
            return False
    return None


def _recovery_close_reopened(api: Any, owner: str, name: str, number: int) -> tuple[bool, bool] | None:
    """Whether an open issue was reopened after a
    recovery close, and whether this account's
    recovery comment stands on it. A close
    timestamp does not establish why the issue
    closed: an operator who closes and reopens
    while the lane is still down leaves the
    same timestamps as a recovery close an
    operator overruled, and a restored
    `recovered_at` is only an upper bound, so
    no cutoff on it can tell the two apart
    either. The evidence that can is tied to
    the close event itself: this account as
    its actor, with the recovery comment the
    close paths post standing before it in
    that order — comment, close, reopen. A
    comment posted after the reopen pairs
    with no close: it stands as comment
    progress, and the close it could not
    complete stays owed. Without a paired
    comment the close was no recovery close,
    so the issue settles normally. None when
    the events or the comments cannot be
    read, so nothing is proven either way."""
    history = _issue_reopen_history(api, owner, name, number)
    if history is None:
        return None
    reopened, last_closed, close_actor, reopened_at = history
    if not reopened:
        # Never reopened is not the same as no
        # recovery progress: the comment can have
        # landed while its close PATCH failed and
        # the slot cleared anyway. Read the comment
        # progress on its own — confirmed, the
        # adoption carries it and settlement
        # retries only the close; unreadable, the
        # record stays pending rather than posting
        # the comment twice.
        stands = _recovery_comment_stands(api, owner, name, number)
        if stands is None:
            return None
        return False, stands
    return _recovery_close_comment(api, owner, name, number, last_closed,
                                   close_actor, reopened_at)


def _stuck_entries(body: Any) -> list[tuple[str, float]]:
    """The `(job, missed-slot)` pairs a cron notice
    body names in its stuck list, in either stamp
    shape the title builders write. Empty when the
    body carries no readable stuck list."""
    if not isinstance(body, str):
        return []
    entries = []
    for match in re.finditer(r"([^\s,()]+) \(next run was ([^)]+)\)", body):
        slot = _since_stamp(match.group(2).strip())
        if slot is not None:
            entries.append((match.group(1), slot))
    return entries


def _styled_notice_body(body: Any) -> str | None:
    """A notice body in the form the hand publishes
    it: the guard's house style applied the way
    the hand applies it before posting (the older
    hand posts the guard's output, punctuation
    included — `teeny.clean-dyor` stands in the
    filed notice as `teeny.clean`, not as a
    word-boundary guess). None when the styling
    cannot be run, so no published form is
    proven."""
    if not isinstance(body, str):
        return None
    try:
        from teeny_hands.guard.gate import field_limit
        from teeny_hands.guard.style import apply_house_style
        return apply_house_style(body, max_length=field_limit("github", "body"),
                                 strip_handles=False).text
    except Exception:  # noqa: BLE001 - no proven published form; the record stays pending
        return None


def _guard_published_job(job: str, slot: float) -> str | None:
    """One job name in the form the guard publishes
    it inside a stuck list: the guard's own
    transformation of a stuck entry naming it,
    parsed back. None when that transformation
    loses the entry (no readable name stands
    where the job stood), so the published form
    proves no identity."""
    styled = _styled_notice_body(f"{job} (next run was {_when(slot)})")
    if styled is None:
        return None
    got = _stuck_entries(styled)
    return got[0][0] if got and got[0][0] else None


def _cron_job_roster() -> set[str] | None:
    """Every configured cron job's name, the
    universe a published spelling could name:
    a job absent from a record's first scan (a
    live claim held its slot) can still be the
    job a fetched entry names once the guard
    folds its name into a saved job's. None
    when the roster cannot be read, so no
    name-based identity is proven."""
    try:
        roster = set()
        for job in cron_store.jobs():
            name = job.get("name") if isinstance(job, Mapping) else None
            roster.add(str(name if name is not None else job.get("id")))
        return roster
    except Exception:  # noqa: BLE001 - an unreadable roster proves no identity
        return None


def _effective_roster(alarm: Json) -> set[str] | None:
    """The roster a name-based identity verdict may
    fold over: the roster snapshot this record
    carries from when its incident opened, unioned
    with the roster configured now. The verdict
    must not depend on the roster read at
    reconciliation alone: removing a job whose name
    the guard folds into a saved job's
    (`teeny.clean-dyor` → `teeny.clean`) would
    otherwise turn an ambiguous filing `bound`
    after the removal, though the removed job may
    have filed it. A record with no snapshot — filed
    by an older checker, or opened while the roster
    could not be read — has no filing-time identity
    evidence: the roster configured now cannot stand
    in for it, since a folded job removed before
    this first look would already be missing from
    it. Such a record proves no name-based identity
    (None, so verdicts stay `unknown` and the record
    stays pending) rather than cementing today's
    roster as filing-time proof."""
    saved = alarm.get("cron_roster")
    if not isinstance(saved, list):
        return None
    snapshot = {n for n in saved if isinstance(n, str)}
    current = _cron_job_roster()
    if current is None:
        # An unreadable roster now leaves the
        # filing-time gap unobserved: a folded job
        # added after the snapshot and removed
        # before this look is invisible to the
        # snapshot alone, so the snapshot cannot
        # stand as the whole evidence.
        return None
    # Every roster this record has observed joins
    # the evidence, so a job added after the
    # incident opened, seen by a later check, and
    # removed before reconciliation still folds
    # against the filing it may have made. The
    # opening snapshot and today's roster alone
    # would both omit it and turn its ambiguous
    # notice `bound` after the removal.
    seen = alarm.get("cron_roster_seen")
    observed = {n for n in seen if isinstance(n, str)} if isinstance(seen, list) else set()
    observed |= current
    alarm["cron_roster_seen"] = sorted(observed)
    return snapshot | observed


def _roster_folds(roster: set[str] | None, at: float) -> dict[str, set[str]] | None:
    """Published spelling → the roster jobs the
    guard publishes under it. None when the
    roster is unreadable or a roster name's
    published form cannot be proven."""
    if roster is None:
        return None
    folds: dict[str, set[str]] = {}
    for job in roster:
        name = _guard_published_job(job, at)
        if name is None:
            return None
        folds.setdefault(name, set()).add(job)
    return folds


def _legacy_incident_evidence(entries: list[tuple[str, float]],
                              saved: list[tuple[str, float]],
                              published: list[tuple[str, float]],
                              jobs: set[str], opened_at: float,
                              roster: set[str] | None = None) -> str:
    """Whether a legacy filing's stuck entries bind
    it to this incident ("bound"), prove another
    incident ("other"), or prove neither way
    ("unknown"). `saved` is the saved notice's
    stuck entries as drafted; `published` is the
    same body after the guard's transformation,
    parsed back — the form the older hand
    actually filed. A filing binds on an entry
    naming a saved job verbatim at its saved
    slot — but a styled name is proof of
    identity only when no other job could
    publish under it: the guard folds
    `teeny.clean-dyor` into `teeny.clean`, so a
    fetched `teeny.clean` could name that job
    even when this record's first scan never
    saw it (a live claim held its slot). The
    fold check therefore runs over the whole
    roster (`roster`), not the saved jobs
    alone, before any match is accepted, exact
    ones included; an unreadable roster proves
    no name-based identity. A match that only
    the guard's rewrite makes (`teeny.dyor`
    filed as `teeny.`) binds only beside a
    verbatim entry anchoring the same filing.
    Without saved entries, one of this record's
    jobs named verbatim at a slot already stale
    when this record opened (STALE_SECS past,
    with the usual tolerance) binds; a
    successor slot of the same job does not. No
    readable entries prove nothing, and a
    transformation that loses a saved entry
    proves nothing either."""
    if not entries:
        return "unknown"
    if saved:
        if len(published) != len(saved):
            # The guard's transformation of the
            # saved body lost (or split) an entry:
            # the published form no longer carries
            # every saved identity, so no match
            # against it is proven.
            return "unknown"
        published_of: dict[tuple[str, float], str] = {}
        folded: dict[tuple[str, float], set[str]] = {}
        for job, slot in saved:
            name = _guard_published_job(job, slot)
            if name is None:
                return "unknown"
            published_of[(job, slot)] = name
            folded.setdefault((name, slot), set()).add(job)
        # The fold check covers the roster, not
        # the saved jobs alone: a job this scan
        # never saw can publish under a saved
        # job's very name.
        folds = _roster_folds(roster, opened_at)
        if folds is None:
            return "unknown"
        anchored = False
        rewritten = False
        for job, slot in entries:
            if (job, slot) in published_of:
                # The published text names this
                # saved job verbatim at its slot —
                # unless another job, saved or on
                # the roster, publishes under this
                # very name too, when the entry
                # could be either job's.
                if published_of[(job, slot)] == job and (
                        len(folded[(job, slot)]) > 1
                        or folds.get(job, set()) - {job}):
                    return "unknown"
                anchored = True
            elif (job, slot) in folded:
                if len(folded[(job, slot)]) > 1:
                    return "unknown"
                rewritten = True
        if anchored:
            return "bound"
        if rewritten:
            # Only the rewrite makes this match,
            # and a job outside this record's scan
            # could publish under the same name:
            # identity unproven, never proof of
            # another incident either.
            return "unknown"
        return "other"
    published_jobs: dict[str, set[str]] = {}
    own: dict[str, str] = {}
    for job in jobs:
        name = _guard_published_job(job, opened_at)
        if name is None:
            return "unknown"
        own[job] = name
        published_jobs.setdefault(name, set()).add(job)
    folds = _roster_folds(roster, opened_at)
    if folds is None:
        return "unknown"
    rewritten = False
    for job, slot in entries:
        if slot > opened_at - STALE_SECS + 300:
            continue
        if job in jobs:
            if own[job] == job and (len(published_jobs[job]) > 1
                                    or folds.get(job, set()) - {job}):
                return "unknown"
            return "bound"
        if job in published_jobs:
            rewritten = True
    return "unknown" if rewritten else "other"


def _adopt_legacy_cron_notice(alarm: Json, notice: Json | None) -> str:
    """Reconciles a checkpointed-but-unsent cron create
    against a legacy filing no slot ever stood beside:
    the older checker can file and clear its slot
    entirely between this version's checks, under the
    oldest slot still stale at its own check — a
    different title from this record's saved one, so
    the exact-title search misses it and no preserved
    issue number exists. A cron-lane notice from this
    account binds to this incident when it was filed
    no earlier than this record opened and its title's
    missed slot predates that opening (a successor
    incident's missed slot follows this record's
    recovery, hence its opening); a plain legacy title
    binds on its body naming one of this record's
    stuck jobs. The earliest bound filing is adopted:
    "adopted", "none" (no bound filing in the whole
    creator listing), or "unreadable" (the listing, the local
    identity, or a reopen check could not be read, so
    nothing is proven and the record stays pending).
    A rehearsal adopts nothing."""
    if notice is None or hand.dry_run() or not _usable_stamp(alarm.get("opened_at")):
        return "none"
    opened_at = float(alarm["opened_at"])
    repo = str(notice.get("repo") or _alarm_repo(alarm))
    from teeny_hands.gh.client import GitHubApi, split_repo, user
    try:
        owner, name = split_repo(repo)
        api = GitHubApi.from_settings()
        me = user()
        if not me:
            return "unreadable"
    except Exception:  # noqa: BLE001 - unreadable proves nothing; the record stays pending
        return "unreadable"
    got = _all_creator_issues(api, owner, name, me)
    if got is None:
        return "unreadable"
    jobs = {n for n in alarm.get("stale_jobs") or [] if isinstance(n, str)}
    prefix = "Teeny's cron jobs stopped running (since "
    # Incident evidence, not timestamps alone: a
    # missed-slot time does not show two notices
    # describe the same outage (another job's old
    # slot can fall inside this record's window).
    # A filing binds when its body's stuck entries
    # name this incident: an exact job-and-slot
    # match against the saved notice's entries
    # when it carries them, else one of this
    # record's jobs at a slot already stale when
    # this record opened. Entries proving another
    # incident (other jobs, or this job at a
    # successor slot) skip the filing; a
    # timestamp-eligible filing whose body proves
    # neither way leaves the record pending.
    notice_body = notice.get("body") if isinstance(notice, Mapping) else None
    saved_entries = _stuck_entries(notice_body)
    styled_body = _styled_notice_body(notice_body)
    if styled_body is None and saved_entries:
        # The saved entries cannot be put in the
        # form the guard published them in, so no
        # filing can be matched against them yet.
        return "unreadable"
    published_entries = _stuck_entries(styled_body) if styled_body is not None else []
    roster = _effective_roster(alarm)
    bound: list[tuple[float, Mapping[str, Any]]] = []
    ambiguous = False
    for raw in got:
        if not isinstance(raw, Mapping) or raw.get("pull_request"):
            continue
        title = raw.get("title")
        if not isinstance(title, str):
            continue
        login = (raw.get("user") or {}).get("login") if isinstance(raw.get("user"), Mapping) else None
        if login != me:
            continue
        created = _iso_stamp(raw.get("created_at"))
        if created is None or created < opened_at - 300:
            continue
        body = raw.get("body") if isinstance(raw.get("body"), str) else ""
        if title.startswith(prefix) and title.endswith(")"):
            since = _since_stamp(title[len(prefix):-1])
            if since is None or since > opened_at + 300:
                continue
            verdict = _legacy_incident_evidence(_stuck_entries(body), saved_entries,
                                                published_entries, jobs, opened_at, roster)
            if verdict == "other":
                continue
            if verdict == "unknown":
                ambiguous = True
                continue
        elif title == "Teeny's cron jobs stopped running":
            entries = _stuck_entries(body)
            if entries:
                verdict = _legacy_incident_evidence(entries, saved_entries,
                                                    published_entries, jobs, opened_at, roster)
                if verdict == "other":
                    continue
                if verdict == "unknown":
                    # Ambiguous evidence binds
                    # nothing: the record stays
                    # pending rather than adopting
                    # a filing whose job identity
                    # is unproven.
                    ambiguous = True
                    continue
            else:
                # No stuck list to compare: the
                # body binds only on a job named
                # verbatim in a form the guard
                # leaves unchanged, and that no
                # other roster job publishes under
                # — a name only the rewrite makes,
                # or one a folded roster job could
                # have written, is the same
                # unproven identity as above.
                folds = _roster_folds(roster, opened_at)
                named = False
                rewritten = False
                for job in jobs:
                    name = _guard_published_job(job, opened_at)
                    if name is None or folds is None:
                        rewritten = True
                    elif name == job and job in body and not (folds.get(job, set()) - {job}):
                        named = True
                    elif name in body:
                        rewritten = True
                if not named:
                    if rewritten or jobs:
                        ambiguous = True
                    continue
        else:
            continue
        number = raw.get("number")
        if not isinstance(number, int) or number <= 0:
            continue
        bound.append((created, raw))
    if not bound:
        return "unreadable" if ambiguous else "none"
    bound.sort(key=lambda item: item[0])
    raw = bound[0][1]
    number = int(raw["number"])
    comment_stands = False
    if raw.get("state") != "closed":
        if _saved_close_completed(alarm, repo, number):
            # As on the exact-title path: the
            # preserved evidence already records
            # this issue's completed close, so no
            # events read is owed before that
            # saved confirmation settles the
            # adoption — an events error must not
            # hold the incident pending over a
            # close already proven.
            reopened = True
        else:
            verdict = _recovery_close_reopened(api, owner, name, number)
            if verdict is None:
                return "unreadable"
            reopened, comment_stands = verdict
    else:
        reopened = False
    alarm["issue"] = number
    if isinstance(raw.get("title"), str):
        alarm["verified_issue_title"] = raw["title"]
    alarm["repo"] = repo
    alarm["issue_repo"] = repo
    alarm["issue_error"] = None
    # As on the exact-title path: the adopted
    # filing satisfies the notice obligation, so
    # a guard refusal recorded against the owed
    # create clears with the error.
    alarm.pop("issue_refusal", None)
    alarm["issue_dry_run"] = False
    alarm.pop("issue_repo_unverified", None)
    if raw.get("state") == "closed":
        # The older checker already recorded the
        # recovery on it; the close below confirms
        # the state without a second comment.
        alarm["recovery_commented"] = True
        if not _usable_stamp(alarm.get("close_attempted_at")):
            closed_stamp = _iso_stamp(raw.get("closed_at"))
            alarm["close_attempted_at"] = closed_stamp if closed_stamp is not None else hand.now()
    elif reopened:
        # Closed once, then reopened: an operator's
        # decision stands, so the completed close is
        # not retried over it.
        alarm["recovery_commented"] = True
        alarm["rollback_close_completed"] = True
        if not _usable_stamp(alarm.get("close_attempted_at")):
            alarm["close_attempted_at"] = hand.now()
    elif comment_stands:
        # The recovery comment stands but pairs
        # with no close: progress preserved, the
        # close stays owed (see the exact-title
        # path).
        alarm["recovery_commented"] = True
    return "adopted"


def _reconcile_rollback_issue(alarm: Json, notice: Json | None) -> str:
    """Reconciles the rollback checker's preserved
    issue (`rollback_issue`, stamped while its slot
    alarm stood beside this record's unresolved
    handoff) before settlement files this record's
    own notice: the slot alarm may already have
    filed this outage's notice, and the slot is gone
    by the time the handoff releases. The preserved
    number's provenance is that standing slot alarm,
    so binding asks less than `_incident_bound`:
    the issue must read as a cron-lane notice from
    this account (this record's exact title, or the
    lane's title shape). "adopted" (its number is
    the incident's issue now), "none" (no preserved
    issue, or the preserved one is plainly another
    matter and the evidence drops), or "unreadable"
    (the issue could not be read, so nothing is
    proven and the record stays pending rather than
    filing beside a notice it cannot see). A
    rehearsal adopts nothing and keeps the evidence
    for the next live check."""
    evidence = alarm.get("rollback_issue")
    if not isinstance(evidence, Mapping):
        return "none"
    number = evidence.get("number")
    if not isinstance(number, int) or number <= 0:
        alarm.pop("rollback_issue", None)
        return "none"
    if hand.dry_run():
        return "none"
    repo = str(evidence.get("repo") or _alarm_repo(alarm))
    from teeny_hands.gh.client import GitHubApi, split_repo, user
    try:
        owner, name = split_repo(repo)
        found = GitHubApi.from_settings().issue(owner, name, number)
    except Exception:  # noqa: BLE001 - unreadable proves nothing; the record stays pending
        return "unreadable"
    if not isinstance(found, Mapping):
        return "unreadable"
    # A pending incident that recorded its recovery at
    # or before the slot opened is a separate, earlier
    # incident: the slot's issue belongs to the later
    # one and settles nothing here, whatever its title.
    slot_opened_at = evidence.get("slot_opened_at")
    recovered_at = alarm.get("recovered_at")
    if _usable_stamp(slot_opened_at) and _usable_stamp(recovered_at) \
            and float(recovered_at) <= float(slot_opened_at):
        alarm.pop("rollback_issue", None)
        return "none"
    title = found.get("title")
    # `to_issue` normalizes the author to a login string;
    # adoption refuses unless the author and this
    # account's identity are both known and equal — an
    # unreadable identity proves nothing either way, so
    # it adopts nothing.
    login = found.get("user") if isinstance(found.get("user"), str) else None
    try:
        me = user()
    except Exception:  # noqa: BLE001 - an unreadable identity proves nothing either way
        me = None
    if not me:
        # The preserved issue read back, but this
        # account's own identity could not: whether
        # the issue is ours is unproven, so the
        # evidence stays and the record stays pending
        # instead of filing beside a notice that may
        # be the correct one. A confirmed foreign
        # author below still drops the evidence.
        return "unreadable"
    bound = isinstance(title, str) and (
        (notice is not None and title == notice.get("title"))
        or title == "Teeny's cron jobs stopped running"
        or title.startswith("Teeny's cron jobs stopped running (since "))
    if not bound or not login or login != me:
        alarm.pop("rollback_issue", None)
        return "none"
    reopened = False
    comment_stands = False
    if found.get("state") != "closed" and not evidence.get("closed"):
        # No completed close stands in the evidence:
        # an issue closed and reopened since the
        # slot filed it is an operator's decision,
        # checked the same way as every other
        # adoption; an unreadable history adopts
        # nothing yet.
        from teeny_hands.gh.client import GitHubApi as _Api
        from teeny_hands.gh.client import split_repo as _split
        try:
            _owner, _name = _split(repo)
            verdict = _recovery_close_reopened(_Api.from_settings(), _owner, _name, number)
        except Exception:  # noqa: BLE001 - unreadable proves nothing; the record stays pending
            return "unreadable"
        if verdict is None:
            return "unreadable"
        reopened, comment_stands = verdict
    alarm["issue"] = number
    if isinstance(found.get("title"), str):
        alarm["verified_issue_title"] = found["title"]
    alarm["repo"] = repo
    # The verified repository travels with the number:
    # recovery writes and references use it, while the
    # stored notice keeps its own repository for create
    # reconciliation.
    alarm["issue_repo"] = repo
    alarm["issue_error"] = None
    # The verified rollback filing satisfies the
    # notice obligation, so a guard refusal
    # recorded against the owed create clears
    # with the error.
    alarm.pop("issue_refusal", None)
    alarm["issue_dry_run"] = False
    alarm.pop("issue_repo_unverified", None)
    alarm.pop("rollback_issue", None)
    # The slot's settlement rides into the adoption.
    _apply_rollback_progress(alarm, evidence)
    if found.get("state") == "closed":
        # The rollback checker already recorded the
        # recovery on it; the close below confirms
        # the state without a second comment or PATCH.
        alarm["recovery_commented"] = True
        if not _usable_stamp(alarm.get("close_attempted_at")):
            closed_stamp = _iso_stamp(found.get("closed_at"))
            alarm["close_attempted_at"] = closed_stamp if closed_stamp is not None else hand.now()
    elif reopened:
        alarm["recovery_commented"] = True
        alarm["rollback_close_completed"] = True
        if not _usable_stamp(alarm.get("close_attempted_at")):
            alarm["close_attempted_at"] = hand.now()
    elif comment_stands:
        # The recovery comment stands but pairs
        # with no close: progress preserved, the
        # close stays owed (see the exact-title
        # path).
        alarm["recovery_commented"] = True
    return "adopted"


def _verify_adopted_issue(alarm: Json, lane: str) -> None:
    """Verifies a provisionally adopted issue number
    (`issue_repo_unverified`: adopted from a record with
    no repository evidence) before settlement comments
    on or closes it: the issue must exist in the
    record's repository and read as this incident's
    notice (the stored notice's title, or the lane's
    notice title shape). A verified issue keeps its
    adoption; an unverifiable one is dropped — the
    number may name another repository's issue, filed
    while `HEALTH_ISSUE_REPO` pointed elsewhere — and
    settlement files this record's own notice instead.
    A listing that cannot be read proves nothing either
    way, so the adoption stays provisional and
    settlement leaves the record pending."""
    if not alarm.get("issue_repo_unverified") or not alarm.get("issue"):
        return
    repo = _alarm_repo(alarm)
    from teeny_hands.gh.client import GitHubApi, split_repo
    try:
        owner, name = split_repo(repo)
        found = GitHubApi.from_settings().issue(owner, name, int(alarm["issue"]))
    except Exception:  # noqa: BLE001 - unreadable proves nothing; the record stays pending below
        alarm["issue_error"] = "adopted issue could not be verified yet; the next check tries again"
        alarm["pending"] = "notice"
        return
    # Binding this incident, not the lane: a title
    # prefix names every incident of the lane, so an
    # adopted number whose issue merely carries the
    # lane's title shape may be another incident's
    # notice at the same number in this repository
    # (the number arrived with no repository
    # provenance; the filing it came from may live
    # in another repository entirely). Verified
    # means incident evidence: the stored notice's
    # exact title, this incident's expected title
    # (its own first-failure or opening moment), or
    # the create marker (`oa-op`) of this incident's
    # operation in the issue body. A lane-shaped
    # title without that evidence keeps the adoption
    # provisional and the record pending — nothing
    # comments on or closes it — until binding
    # evidence appears. A title that is not even
    # lane-shaped is a stranger's issue: the
    # adoption drops and settlement files this
    # record's own notice.
    title = found.get("title") if isinstance(found, Mapping) else None
    body = found.get("body") if isinstance(found, Mapping) else None
    if _incident_bound(alarm, lane, title, body):
        alarm.pop("issue_repo_unverified", None)
        # Verification binds the adopted issue to
        # this incident, so it satisfies the
        # notice obligation: a guard refusal
        # recorded while the create was owed
        # clears now, never beside the confirmed
        # issue.
        alarm.pop("issue_refusal", None)
        # The verification just succeeded, so
        # the provisional lookup error an earlier
        # failed check recorded clears with it:
        # a confirmed issue number never stands
        # beside "could not be verified yet".
        alarm.pop("issue_error", None)
        alarm["repo"] = repo
        alarm["issue_repo"] = repo
        # The binding verified above also binds the
        # close retry's exact title: the stored
        # notice's published title when one stands,
        # else the title this verification read (the
        # binding evidence — an exact incident title
        # or the create marker — is what makes that
        # read this incident's own). Without it the
        # retry falls back to a title rebuilt from
        # `opened_at` or the ref, which a
        # marker-bound filing's own words need not
        # match, and a failed first close would
        # strand the issue open as a false retitle.
        notice = _stored_notice(alarm)
        bound_title = str(notice["title"]) if notice is not None else title
        if isinstance(bound_title, str) and bound_title:
            alarm["verified_issue_title"] = bound_title
        return
    lane_prefix = "Teeny's model is not answering" if lane == "model" else "Teeny's cron jobs stopped running"
    if isinstance(title, str) and title.startswith(lane_prefix):
        alarm["issue_error"] = ("adopted issue could not be verified as this incident's yet;"
                                " the next check tries again")
        alarm["pending"] = "notice"
        return
    alarm["issue"] = None
    alarm.pop("verified_issue_title", None)
    alarm.pop("issue_repo_unverified", None)
    alarm["issue_error"] = (f"adopted issue could not be verified as this incident's issue in {repo};"
                            " filing this notice instead")


def _recovery_marker(alarm: Mapping[str, Any], repo: str, number: int, comment: str) -> str:
    """The stable marker a recovery comment carries
    into its POST, so a lost reply can be read back
    by the marker the guard's house style cannot
    rewrite (a hex digest in an HTML comment),
    never by comparing the draft health wrote
    against the styled words the hand sent."""
    digest = hashlib.sha256(
        f"health-recovery:{alarm.get('ref')}:{repo}#{number}:{comment}".encode()).hexdigest()[:32]
    return f"<!-- health-recovery:{digest} -->"


def _recovery_comment_landed(repo: str, number: int, body: str, attempted_at: float) -> bool | None:
    """Whether the recovery comment an earlier attempt
    may have posted is on the issue: a comment from
    this account carrying the attempt's marker (or,
    for an attempt checkpointed before markers, its
    exact or guard-styled words), no earlier than
    that attempt. True when it stands there, False
    only when a complete readable listing proves it
    absent, None when any page or the local
    identity cannot be read, so nothing is proven
    either way."""
    from teeny_hands.gh.client import GitHubApi, split_repo, user
    marker_match = re.search(r"<!-- health-recovery:[0-9a-f]{32} -->", body)
    marker = marker_match.group(0) if marker_match else None
    styled = body
    if marker is None:
        try:
            from teeny_hands.guard.gate import field_limit
            from teeny_hands.guard.style import apply_house_style
            styled = apply_house_style(
                body, max_length=field_limit("github", "body"), strip_handles=False).text
        except Exception:  # noqa: BLE001 - the exact words still compare below
            styled = body
    try:
        owner, name = split_repo(repo)
        me = user()
        if not me:
            return None
        api = GitHubApi.from_settings()
    except Exception:  # noqa: BLE001 - unreadable proves nothing; the retry waits
        return None
    # Every page: the first hundred comments prove
    # presence, never absence.
    for page in range(1, 101):
        try:
            got = api.call(
                "GET", api._path("repos", owner, name, "issues", str(number), "comments"),
                query=(("per_page", "100"), ("sort", "created"), ("direction", "desc"),
                       ("page", str(page))))
        except Exception:  # noqa: BLE001 - an incomplete read proves nothing; the retry waits
            return None
        if not isinstance(got, list):
            return None
        for raw in got:
            if not isinstance(raw, Mapping) or not isinstance(raw.get("body"), str):
                continue
            landed_body = raw["body"]
            if marker is not None:
                if marker not in landed_body:
                    continue
            elif landed_body not in (body, styled):
                continue
            login = (raw.get("user") or {}).get("login") if isinstance(raw.get("user"), Mapping) else None
            if login != me:
                continue
            created = _iso_stamp(raw.get("created_at"))
            if created is not None and created >= attempted_at - 300:
                return True
        if len(got) < 100:
            return False
    return None


def _forget_issue_listing(owner: str, name: str) -> bool:
    """Invalidate the cached ordinary issues listing
    for one repository, answering whether the
    invalidation committed. A failed import or a
    rolled-back invalidation answers False: the
    caller keeps only the invalidation owed, never
    another GitHub write."""
    try:
        from teeny_hands.gh import cache as _gh_cache
        return _gh_cache.forget("issues", f"{owner.lower()}/{name.lower()}") is True
    except Exception:  # noqa: BLE001 - uncommitted invalidation stays owed
        return False


def _forget_listing_or_mark(alarm: Json, owner: str, name: str) -> bool:
    """Invalidate the listing for a reopen that
    already stands confirmed, answering whether
    the invalidation committed. A failed
    invalidation stays owed beside the undo it
    belongs to — a `forget_listing` mark inside
    `undo_owed`, retried by later checks —
    never as the cache-only debt, which would
    retire an undo an operator still has to
    settle."""
    if _forget_issue_listing(owner, name):
        owed = alarm.get("undo_owed")
        if isinstance(owed, Mapping) and owed.get("forget_listing"):
            alarm["undo_owed"] = {key: value for key, value in owed.items()
                                  if key != "forget_listing"}
        return True
    owed = alarm.get("undo_owed")
    if isinstance(owed, Mapping):
        alarm["undo_owed"] = {**owed, "forget_listing": True}
    return False


def _already_closed_settlement(found: Mapping[str, Any], expected: list[str],
                               attempted: bool = False) -> Json:
    """The settlement for an issue a binding read
    found already closed: `{}` only when the
    standing title is this incident's, so the
    closure is a verified close of the incident's
    own issue. A different or unreadable title
    settles nothing — the issue may have been
    retitled after the final GET and closed by
    the very PATCH whose reply was lost, and
    `state=closed` alone cannot tell that wrong
    closure from a verified one. With no witness
    surviving, the outcome stays unresolved: the
    record stays pending, and nothing reopens an
    issue health cannot prove it closed."""
    title = found.get("title")
    if expected and isinstance(title, str) and title in expected:
        return {}
    if expected and isinstance(title, str) and not attempted:
        # No close was ever sent for this
        # incident, so this closure cannot be a
        # lost-reply PATCH of ours: an operator
        # closed the issue under another title,
        # and the alarm retires without a write
        # instead of staying unresolved forever.
        return {"retitled": True, "already_closed_other_title": True,
                "issue_error": "the alarm issue is already closed under another title; "
                               "no close was sent for this incident, so the alarm "
                               "retires without a write"}
    return {"issue_error": "the alarm issue is already closed, but its title does not"
                           " match this incident's, so whether this close made that"
                           " closure cannot be verified; the close outcome stays"
                           " unresolved and the next check tries again"}


def _close_issue(alarm: Json, comment: str, checkpoint: Callable[[], None] | None = None) -> Json:
    """Closes the alarm's issue, if it opened one; `{issue_error}`
    when that failed, `{preview, issue_error}` when a DRY_RUN
    rehearsal sent nothing live.

    The recovery comment and the close are separate hand calls,
    comment first: a confirmed comment sets `recovery_commented`
    on the alarm, so a retry after a failed close PATCH retries
    the close alone and never posts the comment twice. The
    comment attempt itself is write-ahead — its moment and
    exact words are stamped (and checkpointed) before the
    POST — because GitHub can accept the comment while its
    reply is lost: a retry then reads the issue's comments
    back for those words instead of posting them again, and
    waits when that readback cannot be read. One call doing
    both halves could not tell health which had landed. The
    close counts only when the hand confirms it (`closed_issue`):
    a rehearsal's `would_close_issue`, an unsent or unconfirmed
    close, and an answer naming no confirmation all keep the
    alarm's live obligation standing."""
    if not alarm.get("issue"):
        return {}
    if isinstance(alarm.get("undo_owed"), Mapping) and hand.dry_run():
        # A saved reopen is rehearsed, never sent,
        # and stays owed: the ordinary identity
        # read below reads the alarm's current
        # repository and could retire the undo
        # terminally over another repository's
        # same-numbered issue.
        return {"preview": True, "undo_owed": True,
                "issue_error": "dry-run preview: the saved reopen was rehearsed, "
                               "not sent; it stays owed"}
    cache_owed = alarm.get("cache_forget_owed")
    if isinstance(cache_owed, Mapping):
        # Only the listing invalidation is owed:
        # the reopen already stands confirmed, so
        # no GitHub read or write runs here.
        owed_repo = cache_owed.get("repo")
        if isinstance(owed_repo, str) and "/" in owed_repo:
            owed_owner, owed_name = owed_repo.split("/", 1)
            if _forget_issue_listing(owed_owner, owed_name):
                alarm.pop("cache_forget_owed", None)
                alarm["close_superseded_by_retitle"] = True
                if checkpoint is not None:
                    checkpoint()
                return {"retitled": True,
                        "issue_error": "the alarm issue was retitled for another incident "
                                       "as its recovery close landed, so the close was "
                                       "undone and it is left open"}
        return {"retitled": True, "cache_pending": True,
                "issue_error": "the alarm issue was reopened; clearing the stale "
                               "issue listing is still owed"}
    if alarm.get("close_superseded_by_retitle") and not isinstance(alarm.get("undo_owed"), Mapping):
        # The saved retitle outcome decides before
        # any read: an identity read on restart
        # could re-close an issue an operator has
        # since restored or repurposed. The saved
        # disposition decides the words too: an
        # issue found already closed under another
        # title before any close was sent was never
        # closed (or undone) by this incident, and
        # reporting it as undone-and-left-open
        # would misstate what stands.
        if alarm.get("already_closed_other_title"):
            return {"retitled": True, "already_closed_other_title": True,
                    "issue_error": "the alarm issue is already closed under another title; "
                                   "no close was sent for this incident, so the alarm "
                                   "retires without a write"}
        return {"retitled": True,
                "issue_error": "the alarm issue was retitled for another incident "
                               "as its recovery close landed, so the close was "
                               "undone and it is left open"}
    repo, number = _alarm_repo(alarm), alarm["issue"]
    attempted = alarm.get("close_attempted_at")
    retry = _usable_stamp(attempted) or bool(alarm.get("rollback_close_completed"))
    # The exact title this incident published, when one
    # can be bound: the verified title bound when the
    # number was bound (an adopted rollback filing
    # carries its own slot's words, and adoption
    # verified that filing before its number reached
    # this record), else the stored notice's title,
    # else — for the lanes whose filed title is a
    # function of a moment this record still carries —
    # this incident's own expected title rebuilt from
    # that moment. A cron filing's title names its
    # earliest missed slot, which no stamp on a legacy
    # record reproduces (`opened_at` is the check
    # time), so a cron record with neither binding
    # binds nothing here. A family match would also
    # accept another incident's issue filed under the
    # same lane, so the binding is one exact title.
    notice = _stored_notice(alarm)
    verified = alarm.get("verified_issue_title")
    expected: list[str] = []
    if isinstance(verified, str) and verified:
        expected.append(verified)
    elif notice is not None:
        expected.append(str(notice["title"]))
    else:
        ref = str(alarm.get("ref") or "")
        if ref.startswith("outage:"):
            first = alarm.get("first_failed_at")
            if not _usable_stamp(first):
                try:
                    first = float(ref.split(":", 1)[1])
                except (ValueError, IndexError):
                    first = None
            if not _usable_stamp(first):
                first = alarm.get("opened_at")
            if _usable_stamp(first):
                expected.append(
                    f"Teeny's model is not answering (since {_when(first)})")
        elif ref.startswith("act:") and _usable_stamp(alarm.get("since")):
            expected.append(
                "Teeny's playbook drafts fail on the model provider"
                f" (since {_when(alarm['since'])})")
        elif ref.startswith("memory:") and _usable_stamp(alarm.get("since")):
            expected.append(
                f"Teeny's memory has no embeddings (since {_when(alarm['since'])})")
    if not retry and not expected and not hand.dry_run() \
            and not isinstance(alarm.get("undo_owed"), Mapping):
        # A first close with no binding to enforce
        # (a legacy record) must not PATCH blind by
        # number: read the issue's identity first.
        # A readable title in this lane's family
        # binds as the verified title (persisted
        # before any dispatch, so a lost reply can
        # settle on the retry); a readable title
        # outside the family ends the obligation
        # without a write; anything unreadable
        # waits. The family is the lane's own
        # title prefix, never an exact title this
        # record cannot reconstruct.
        families = {"outage:": "Teeny's model is not answering",
                    "cron:": "Teeny's cron jobs stopped running",
                    "act:": "Teeny's playbook drafts fail on the model provider",
                    "memory:": "Teeny's memory has no embeddings",
                    "playbook:": "Teeny's playbook"}
        ref = str(alarm.get("ref") or "")
        family = next((prefix for key, prefix in families.items()
                       if ref.startswith(key)), None)
        from teeny_hands.gh.client import GitHubApi, split_repo
        try:
            owner, name = split_repo(repo)
            found = GitHubApi.from_settings().issue(owner, name, int(number))
        except Exception:  # noqa: BLE001 - unverifiable identity: do not close blind
            return {"issue_error": "the alarm issue's identity could not be verified before "
                                   "its recovery close; the next check tries again"}
        if not isinstance(found, Mapping):
            return {"issue_error": "the alarm issue's identity could not be verified before "
                                   "its recovery close; the next check tries again"}
        title = found.get("title")
        if family is None or not isinstance(title, str):
            return {"issue_error": "the alarm issue's identity could not be verified before "
                                   "its recovery close; the next check tries again"}
        if not title.startswith(family):
            alarm["close_superseded_by_retitle"] = True
            return {"retitled": True,
                    "issue_error": "the alarm issue was retitled for another incident "
                                   "before its recovery close was sent, so it is left open"}
        # A family prefix alone never binds: another
        # incident in the same lane files under the
        # same prefix. The binding needs this
        # incident's own stored evidence — for a
        # per-playbook record, its name and incident
        # moment from the ref, naming the one title
        # shape that record filed; for a cron record,
        # a "(since …)" stamp one of its stored
        # moments reproduces. Without such evidence
        # the identity stays unverified and the
        # close waits, rather than persisting a
        # stranger's title as this incident's.
        bound = False
        if ref.startswith("playbook:"):
            parts = ref.split(":")
            if len(parts) == 3 and parts[1]:
                try:
                    since = float(parts[2])
                except ValueError:
                    since = None
                if since is not None and _usable_stamp(since):
                    # The old hand published the title
                    # through guard styling, which strips
                    # disclaimer words (`-dyor` and kin)
                    # from the playbook's name: the ref
                    # keeps the raw name, the issue
                    # carries the styled one. Bind either
                    # spelling of this record's own name
                    # — still this incident's name and
                    # moment, never the family prefix.
                    names = {parts[1]}
                    styled_name = parts[1]
                    try:
                        from teeny_hands.guard.style import apply_house_style
                        styled_name = apply_house_style(parts[1]).text.strip() or parts[1]
                        if styled_name:
                            names.add(styled_name)
                    except Exception:  # noqa: BLE001 - the raw name still binds as before
                        pass
                    bound = any(re.fullmatch(
                        r"Teeny's playbook " + re.escape(name)
                        + r" has failed \d+ runs in a row \(since "
                        + re.escape(_when(since)) + r"\)", title) is not None
                        for name in names)
                    if bound:
                        # Styling can make two playbooks'
                        # titles identical (`clean` and
                        # `clean-dyor` in the same minute):
                        # the title alone then cannot tell
                        # this incident's issue from the
                        # other playbook's. When this
                        # record's name is ambiguous that
                        # way — styling changed it, or it
                        # is itself a styled form another
                        # name could produce — the binding
                        # needs evidence the title cannot
                        # carry: the issue was filed in
                        # this incident's own window, and
                        # no rename ever repurposed it.
                        # Without that evidence the close
                        # waits instead of closing the
                        # wrong issue.
                        ambiguous = styled_name != parts[1]
                        if not ambiguous:
                            try:
                                ambiguous = any(
                                    apply_house_style(parts[1] + suffix).text.strip() == parts[1]
                                    for suffix in ("-dyor", "-nfa"))
                            except Exception:  # noqa: BLE001 - styling unknown: the title decides as before
                                ambiguous = False
                        if ambiguous:
                            created = _iso_stamp(found.get("created_at"))
                            opened = alarm.get("opened_at")
                            # The filing ties to this
                            # incident by evidence, never
                            # by assuming the first create
                            # landed on time: a prompt
                            # filing inside the alarm's
                            # first hour, or the notice
                            # body itself naming this
                            # record's playbook — in a
                            # form no other playbook
                            # publishes — and its
                            # failing-since stamp: a
                            # retry that filed hours later
                            # carries that body still. A
                            # late filing with neither is
                            # not rejected forever in
                            # silence: an operator must
                            # confirm it.
                            prompt = (created is not None and _usable_stamp(opened)
                                      and float(opened) - 300 <= created <= float(opened) + 3600)
                            body = found.get("body") if isinstance(found.get("body"), str) else ""
                            # The published body carries
                            # the styled name, so the tie
                            # is judged on the forms the
                            # hand could have published —
                            # and a styled form another
                            # playbook also publishes
                            # (`clean` for `clean-dyor`)
                            # ties nothing: only prompt
                            # timing or an operator can
                            # settle such a filing.
                            body_ties = _playbook_body_ties(parts[1], styled_name, body,
                                                            _when(since))
                            filed_here = prompt or (body_ties and (created is None
                                                                   or not _usable_stamp(opened)
                                                                   or created >= float(opened) - 300))
                            verdict = _issue_rename_verdict(repo, int(number), parts[1],
                                                            styled_name, _when(since), title)
                            if verdict == "repurposed":
                                alarm["close_superseded_by_retitle"] = True
                                return {"retitled": True,
                                        "issue_error": "the alarm issue was retitled for another incident "
                                                       "before its recovery close was sent, so it is left open"}
                            if (not filed_here and created is not None and _usable_stamp(opened)
                                    and created > float(opened) + 3600):
                                return {"issue_error": "the alarm issue was filed after this alarm opened "
                                                       "and its filing cannot be tied to this incident; "
                                                       "an operator must confirm it is this incident's issue "
                                                       "before its recovery close"}
                            bound = filed_here and verdict in ("none", "harmless")
        elif ref.startswith("cron:"):
            stamps = [alarm.get("opened_at")]
            try:
                stamps.append(float(ref.split(":", 1)[1]))
            except (ValueError, IndexError):
                pass
            bound = any(_usable_stamp(stamp)
                        and title == f"Teeny's cron jobs stopped running (since {_when(stamp)})"
                        for stamp in stamps)
            if not bound:
                # A pre-upgrade cron record's title
                # carries its earliest missed slot in
                # ISO form, while its ref and opened_at
                # hold the check time — no stored
                # moment reproduces that stamp. The
                # missed slot precedes the check that
                # filed the alarm, so an ISO stamp at
                # or before opened_at, on this
                # record's own issue number and family
                # title, binds; a stamp after the
                # check belongs to a later incident
                # and never binds this record.
                opened = alarm.get("opened_at")
                match = re.fullmatch(
                    r"Teeny's cron jobs stopped running \(since (\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z)\)",
                    title)
                if match and _usable_stamp(opened):
                    iso_stamp = _iso_stamp(match.group(1))
                    bound = iso_stamp is not None and _usable_stamp(iso_stamp) \
                        and iso_stamp <= float(opened)
        if not bound:
            return {"issue_error": "the alarm issue's identity could not be verified before "
                                   "its recovery close; the next check tries again"}
        alarm["verified_issue_title"] = title
        if checkpoint is not None:
            checkpoint()
        expected = [title]
        if found.get("state") == "closed":
            settlement = _already_closed_settlement(found, expected, attempted=False)
            if settlement.get("already_closed_other_title"):
                alarm["close_superseded_by_retitle"] = True
                alarm["already_closed_other_title"] = True
            return settlement
    if (retry or expected) and not (isinstance(alarm.get("undo_owed"), Mapping)
                                    and not hand.dry_run()):
        # A saved undo settles first, against the
        # repository and number its witness recorded
        # (below): the ordinary binding read reads
        # the alarm's current repository, and a
        # setting moved since the wrong close would
        # judge the retry against another
        # repository's same-numbered issue.
        # A close bound to the recovery transition it
        # authorizes, never sent blind by repository
        # and number — on a retry of a close whose
        # answer was lost, and on the first close too
        # whenever the incident's title is bound: a
        # number learned from a lost-create
        # reconciliation can name an issue an operator
        # already repurposed, and only the binding
        # tells this incident's issue from theirs.
        # A first close with no binding to enforce
        # (a legacy record) proceeds as before; its
        # retry, once an attempt stands, waits below.
        # Read the issue first — already closed under
        # this incident's title means the close
        # landed (or an operator closed it) and
        # nothing is owed; already closed under
        # another title settles nothing. On a retry,
        # the reopen
        # events — never `updated_at`, which an edit
        # also moves — decide whether an operator
        # acted since our attempt: a reopen at or
        # after the attempt (checkpointed immediately
        # before dispatch, so a reopen that followed
        # a landed PATCH still reads after it) is the
        # decision that matters, and the retry stops
        # instead of overriding them. An unreadable
        # state or history proves nothing, so the
        # close waits; a missing issue falls through
        # to the hand, whose answer surfaces the
        # failure as before.
        from teeny_hands.gh.client import GitHubApi, split_repo
        try:
            owner, name = split_repo(repo)
            api = GitHubApi.from_settings()
            found = api.issue(owner, name, int(number))
        except Exception:  # noqa: BLE001 - unverifiable state: do not close blind
            return {"issue_error": "the alarm issue's state could not be verified before"
                                   + (" retrying its close" if retry else " its recovery close")
                                   + "; the next check tries again"}
        if not isinstance(found, Mapping):
            # A read that answers no issue (None)
            # proves nothing either: falling through
            # would skip the reopen-history check
            # below, and a later identity read that
            # succeeds could close an issue an
            # operator reopened. The close waits.
            return {"issue_error": "the alarm issue's state could not be verified before"
                                   + (" retrying its close" if retry else " its recovery close")
                                   + "; the next check tries again"}
        if isinstance(found, Mapping):
            if found.get("state") == "closed" and not isinstance(alarm.get("undo_owed"), Mapping):
                # Already closed settles only as a
                # verified close: the standing title
                # must be this incident's. A retitle
                # after the final GET whose PATCH
                # reply was lost leaves no witness,
                # and settling on the state alone
                # would report that wrong closure as
                # this incident's success.
                settlement = _already_closed_settlement(found, expected, attempted=retry)
                if settlement.get("already_closed_other_title"):
                    alarm["close_superseded_by_retitle"] = True
                    # Persist the distinct disposition
                    # beside the generic mark: a restart
                    # reading only the generic mark would
                    # report this operator closure as a
                    # close of ours undone and left open.
                    alarm["already_closed_other_title"] = True
                return settlement
            if found.get("state") == "closed":
                # An undo is owed for this very closure: the
                # generic already-closed success would retire
                # the obligation while the closure stands, so
                # the undo settlement below decides instead of
                # the identity checks an open issue needs.
                pass
            else:
                # The close is bound to the alarm's
                # identity, not only to its number: an
                # issue still open but retitled is a
                # different incident now — an operator
                # repurposed it — and no reopen event
                # marks that change, because it was never
                # closed. A title that cannot be read, or
                # an alarm no exact title can be bound
                # for on a retry, proves nothing, so the
                # close waits; a readable title that is
                # not this incident's ends the obligation
                # instead of closing another incident's
                # issue by number.
                title = found.get("title")
                if not isinstance(title, str):
                    return {"issue_error": "the alarm issue's title could not be verified before"
                                           + (" retrying its close" if retry else " its recovery close")
                                           + "; the next check tries again"}
                if not expected:
                    return {"issue_error": "the alarm issue's identity could not be verified before"
                                           " retrying its close; the next check tries again"}
                same_alarm = title in expected
                if not same_alarm:
                    alarm["close_superseded_by_retitle"] = True
                    return {"retitled": True,
                            "issue_error": "the alarm issue was retitled for another incident "
                                           + ("after the recovery close was sent" if retry
                                              else "before its recovery close was sent")
                                           + ", so it is left open"}
                if alarm.get("rollback_close_completed"):
                    # The rollback slot already closed this
                    # issue once and settled: open again
                    # means an operator reopened it, so the
                    # completed close is not retried over
                    # their decision.
                    alarm["close_superseded_by_reopen"] = True
                    return {"reopened": True,
                            "issue_error": "the alarm issue was reopened after the recovery close"
                                           " was sent, so it is left open"}
                if _usable_stamp(attempted):
                    history = _issue_reopen_history(api, owner, name, int(number))
                    if history is None:
                        return {"issue_error": "the alarm issue's reopen history could not be verified"
                                               " before retrying its close; the next check tries again"}
                    reopened, _last_closed, _close_actor, reopened_at = history
                    if reopened and reopened_at is None:
                        return {"issue_error": "the alarm issue's reopen history could not be verified"
                                               " before retrying its close; the next check tries again"}
                    if reopened and reopened_at is not None and reopened_at > float(attempted):
                        alarm["close_superseded_by_reopen"] = True
                        return {"reopened": True,
                                "issue_error": "the alarm issue was reopened after the recovery close"
                                               " was sent, so it is left open"}
                    if reopened and reopened_at is not None \
                            and reopened_at >= float(attempted) - 1:
                        # Inside the one-second tolerance
                        # the order is ambiguous from the
                        # stamps alone — but the close
                        # the reopen followed decides
                        # what evidence can: when that
                        # close predates this attempt's
                        # window entirely, no dispatch of
                        # ours landed in the window (a
                        # landed PATCH would stand as a
                        # closed event inside it), so the
                        # reopen answered an older close
                        # and this close is still owed —
                        # fall through and send it. When
                        # a close stands inside the
                        # window, it may be ours or an
                        # operator's and no later check
                        # reading the same events can
                        # separate them: the record says
                        # so, for an operator to settle,
                        # instead of promising the next
                        # identical check will resolve it.
                        if _last_closed is None or _last_closed >= float(attempted) - 1:
                            alarm["close_ambiguity_operator"] = True
                            return {"issue_error": "the alarm issue was reopened within a second of"
                                                   " its recovery close attempt, and the order cannot"
                                                   " be told apart automatically; an operator must"
                                                   " confirm whether the close is still owed"}
                        alarm.pop("close_ambiguity_operator", None)
    owed = alarm.get("undo_owed")
    if isinstance(owed, Mapping) and owed.get("operator") and not hand.dry_run():
        # A reopen already landed, but its
        # settlement found a replacement closure
        # in the history: whether it undid the
        # right closure is an operator's call, and
        # no standing read retires the obligation
        # before they make it. The listing
        # invalidation that reopen owed is not the
        # operator's call, though: a marked failure
        # retries here, and only its success clears
        # the mark — the operator obligation stands
        # either way.
        if owed.get("forget_listing"):
            owed_repo = owed.get("repo") if isinstance(owed.get("repo"), str) and owed.get("repo") else repo
            if isinstance(owed_repo, str) and "/" in owed_repo:
                owed_owner, owed_name = owed_repo.split("/", 1)
                if _forget_listing_or_mark(alarm, owed_owner, owed_name) and checkpoint is not None:
                    checkpoint()
        return {"retitled": True, "undo_owed": True,
                "issue_error": "the alarm issue was retitled for another incident "
                               "as its recovery close landed; it was reopened, "
                               "but a later closure stands in its history, so "
                               "whether the reopen undid the right closure "
                               "stays owed for an operator to settle"}
    if isinstance(owed, Mapping) and not hand.dry_run():
        # A compensating reopen owed from an
        # earlier confirmed wrong close: retry it
        # only while the closure it reverses is
        # identifiably the same one (same
        # closed_at and witness title). A newer
        # operator closure retires the obligation
        # without touching it. The retry reads the
        # repository and number the witness saved,
        # never the alarm's current repository: a
        # legacy alarm may carry no stored
        # repository of its own, and the setting
        # moving since the wrong close must not
        # judge this undo against another
        # repository's same-numbered issue.
        owed_repo = owed.get("repo") if isinstance(owed.get("repo"), str) and owed.get("repo") else repo
        owed_number = owed.get("number") if isinstance(owed.get("number"), int) else number
        from teeny_hands.gh.client import GitHubApi, split_repo
        try:
            owner, name = split_repo(owed_repo)
            api = GitHubApi.from_settings()
            standing = api.issue(owner, name, int(owed_number))
        except Exception:  # noqa: BLE001 - unverifiable: the obligation stands
            return {"retitled": True, "undo_owed": True,
                    "issue_error": "reopening the retitled alarm issue could not be "
                                   "verified; the next check tries again"}
        if isinstance(standing, Mapping) and standing.get("state") == "open":
            # The reopen stands confirmed by this
            # read, but open state alone never
            # retires the obligation: an earlier
            # settlement whose history read failed
            # kept this undo precisely because a
            # replacement closure could stand in
            # that history unseen, and the reopen
            # may have undone an operator's closure
            # instead of the owed one. The history
            # settles it now, as the settlement that
            # sent the reopen settles: a replacement
            # keeps the debt for an operator, an
            # unreadable history keeps it for the
            # next check, and only a readable
            # history with no replacement clears it.
            owed_at_open = owed.get("closed_at")
            replacement = (_replacement_closure(api, owner, name, int(owed_number),
                                                str(owed_at_open))
                           if isinstance(owed_at_open, str) and owed_at_open else None)
            if replacement is not False:
                if replacement:
                    alarm["undo_owed"] = {**alarm["undo_owed"], "operator": True} \
                        if isinstance(alarm.get("undo_owed"), Mapping) else alarm.get("undo_owed")
                _forget_listing_or_mark(alarm, owner, name)
                alarm["close_superseded_by_retitle"] = True
                if checkpoint is not None:
                    checkpoint()
                return {"retitled": True, "undo_owed": True,
                        "issue_error": "the alarm issue was retitled for another incident "
                                       "as its recovery close landed; it was reopened, "
                                       "but a later closure stands in its history, so "
                                       "whether the reopen undid the right closure "
                                       "stays owed for an operator to settle"
                                       if replacement else
                                       "the alarm issue was retitled for another incident "
                                       "as its recovery close landed, and reopening it "
                                       "could not be confirmed"}
            # Listings cached while the issue
            # stood closed are stale from this
            # moment, so they are invalidated before
            # the obligation retires — a later check
            # reading the stale listing must not
            # resurrect the closed view.
            if not _forget_issue_listing(owner, name):
                alarm["cache_forget_owed"] = {"repo": f"{owner}/{name}"}
                alarm.pop("undo_owed", None)
                alarm["close_superseded_by_retitle"] = True
                if checkpoint is not None:
                    checkpoint()
                return {"retitled": True, "cache_pending": True,
                        "issue_error": "the alarm issue was reopened; clearing the stale "
                                       "issue listing is still owed"}
            alarm.pop("undo_owed", None)
            alarm["close_superseded_by_retitle"] = True
            return {"retitled": True,
                    "issue_error": "the alarm issue was retitled for another incident "
                                   "as its recovery close landed, so the close was "
                                   "undone and it is left open"}
        owed_at = owed.get("closed_at")
        same_closure = (isinstance(owed_at, str) and bool(owed_at)
                        and standing.get("closed_at") == owed_at) if isinstance(standing, Mapping) else False
        if (isinstance(standing, Mapping) and standing.get("state") == "closed"
                and standing.get("title") == owed.get("title") and same_closure):
            # The saved title and stamp alone never
            # authorize this delayed dispatch: the
            # event history must prove the standing
            # closure is still the owed one — no
            # reopen stands after it, so no later
            # closure (an operator's, say) can be
            # undone by this retry. Unreadable
            # history dispatches nothing.
            reopened_after = _reopened_after(api, owner, name, int(owed_number), str(owed_at))
            if reopened_after == "ambiguous":
                return {"retitled": True, "undo_owed": True,
                        "issue_error": "the alarm issue was retitled for another incident and "
                                       "a reopen stands in the owed closure's own second, so "
                                       "whether the standing closure is the owed one cannot be "
                                       "told apart automatically; reopening it stays owed for "
                                       "an operator to settle"}
            if reopened_after is None:
                return {"retitled": True, "undo_owed": True,
                        "issue_error": "reopening the retitled alarm issue could not be "
                                       "verified; the next check tries again"}
            if reopened_after:
                return {"retitled": True, "undo_owed": True,
                        "issue_error": "the alarm issue was retitled for another incident and "
                                       "the closure this close made can no longer be identified; "
                                       "the issue may still be closed and reopening it stays "
                                       "owed for an operator to settle"}
            try:
                fresh = api.issue(owner, name, int(owed_number))
            except Exception:  # noqa: BLE001 - unverifiable: the obligation stands
                fresh = None
            if not (isinstance(fresh, Mapping) and fresh.get("state") == "closed"
                    and fresh.get("title") == owed.get("title")
                    and fresh.get("closed_at") == owed_at):
                return {"retitled": True, "undo_owed": True,
                        "issue_error": "reopening the retitled alarm issue could not be "
                                       "verified; the next check tries again"}
            try:
                reply = api.reopen_issue(owner, name, int(owed_number))
            except Exception:  # noqa: BLE001 - the obligation stands for the next check
                return {"retitled": True, "undo_owed": True,
                        "issue_error": "the alarm issue was retitled for another incident "
                                       "as its recovery close landed, and reopening it "
                                       "could not be confirmed"}
            confirmed = isinstance(reply, Mapping) and reply.get("state") == "open"
            if not confirmed:
                try:
                    back = api.issue(owner, name, int(owed_number))
                except Exception:  # noqa: BLE001 - unconfirmed keeps the obligation
                    back = None
                confirmed = isinstance(back, Mapping) and back.get("state") == "open"
            if not confirmed:
                return {"retitled": True, "undo_owed": True,
                        "issue_error": "the alarm issue was retitled for another incident "
                                       "as its recovery close landed, and reopening it "
                                       "could not be confirmed"}
            # Settlement, as the immediate path
            # settles: the history is read once more
            # before the saved undo retires. The
            # closure can change after this retry's
            # last preflight read — an operator's
            # reclose inside that window stands in
            # the history now, and this reopen by
            # number may have undone their closure
            # instead of the owed one. Open state
            # alone never clears the debt or
            # converts it to cache-only work: a
            # replacement closure (or an unreadable
            # history) keeps the obligation, marked
            # for an operator when a replacement
            # stands.
            replacement = _replacement_closure(api, owner, name, int(owed_number),
                                               str(owed_at))
            if replacement is not False:
                if replacement:
                    alarm["undo_owed"] = {**alarm["undo_owed"], "operator": True} \
                        if isinstance(alarm.get("undo_owed"), Mapping) else alarm.get("undo_owed")
                # The reopen stands confirmed
                # whatever the history verdict says,
                # so the stale closed listing is
                # invalidated now; a failure stays
                # owed beside the undo, never as
                # cache-only work that would retire
                # it.
                _forget_listing_or_mark(alarm, owner, name)
                alarm["close_superseded_by_retitle"] = True
                if checkpoint is not None:
                    checkpoint()
                return {"retitled": True, "undo_owed": True,
                        "issue_error": "the alarm issue was retitled for another incident "
                                       "as its recovery close landed; it was reopened, "
                                       "but a later closure stands in its history, so "
                                       "whether the reopen undid the right closure "
                                       "stays owed for an operator to settle"
                                       if replacement else
                                       "the alarm issue was retitled for another incident "
                                       "as its recovery close landed, and reopening it "
                                       "could not be confirmed"}
            if not _forget_issue_listing(owner, name):
                alarm["cache_forget_owed"] = {"repo": f"{owner}/{name}"}
                alarm.pop("undo_owed", None)
                alarm["close_superseded_by_retitle"] = True
                if checkpoint is not None:
                    checkpoint()
                return {"retitled": True, "cache_pending": True,
                        "issue_error": "the alarm issue was reopened; clearing the stale "
                                       "issue listing is still owed"}
            alarm.pop("undo_owed", None)
            alarm["close_superseded_by_retitle"] = True
            return {"retitled": True,
                    "issue_error": "the alarm issue was retitled for another incident "
                                   "as its recovery close landed, so the close was "
                                   "undone and it is left open"}
        # Attribution lost (a missing or mismatched stamp, or
        # a different title): the closure this close made can
        # no longer be identified, and the issue may still be
        # closed by it. The obligation stays explicit for an
        # operator to settle instead of retiring as settled.
        return {"retitled": True, "undo_owed": True,
                "issue_error": "the alarm issue was retitled for another incident and "
                               "the closure this close made can no longer be identified; "
                               "the issue may still be closed and reopening it stays "
                               "owed for an operator to settle"}
    if comment and not alarm.get("recovery_commented"):
        if not hand.dry_run():
            attempted_at = alarm.get("recovery_comment_attempted_at")
            if _usable_stamp(attempted_at):
                # An earlier attempt's reply was lost:
                # read its words back before posting
                # anything, so a comment GitHub
                # accepted is never sent twice.
                stored = alarm.get("recovery_comment_body")
                landed = _recovery_comment_landed(
                    repo, int(number), stored if isinstance(stored, str) else comment,
                    float(attempted_at))
                if landed is None:
                    return {"issue_error": "the alarm issue's comments could not be verified before"
                                           " retrying its recovery comment; the next check tries again"}
                if landed:
                    alarm["recovery_commented"] = True
            if not alarm.get("recovery_commented") and expected:
                # The comment is a write by number and
                # cannot be taken back: recheck the
                # bound title immediately before it,
                # so an issue repurposed (or closed by
                # an operator) since the binding read
                # never receives this incident's
                # recovery words. A changed title ends
                # the obligation as retitled; a closed
                # issue settles as the binding read
                # settles it; an unreadable identity
                # waits.
                from teeny_hands.gh.client import GitHubApi, split_repo
                try:
                    owner, name = split_repo(repo)
                    standing = GitHubApi.from_settings().issue(owner, name, int(number))
                except Exception:  # noqa: BLE001 - as on the binding read, the hand surfaces it
                    standing = None
                if isinstance(standing, Mapping) and standing.get("state") == "closed":
                    settlement = _already_closed_settlement(standing, expected, attempted=retry)
                    if settlement.get("already_closed_other_title"):
                        alarm["close_superseded_by_retitle"] = True
                        alarm["already_closed_other_title"] = True
                        if checkpoint is not None:
                            checkpoint()
                    return settlement
                now_title = standing.get("title") if isinstance(standing, Mapping) else None
                if not isinstance(standing, Mapping) or standing.get("state") != "open" \
                        or not isinstance(now_title, str):
                    # The last identity read failed (or
                    # cannot name an open issue): the
                    # comment is a public write by
                    # number that no later PATCH check
                    # can withdraw, so an unreadable
                    # identity stops it here instead of
                    # posting on the binding read's
                    # stale word.
                    return {"issue_error": "the alarm issue's identity could not be verified before"
                                           " its recovery comment; the next check tries again"}
                if now_title not in expected:
                    alarm["close_superseded_by_retitle"] = True
                    return {"retitled": True,
                            "issue_error": "the alarm issue was retitled for another incident "
                                           "before its recovery comment was sent, so it is left open"}
            if not alarm.get("recovery_commented"):
                # Write-ahead: the attempt stands on
                # the record before the POST, so a
                # lost reply leaves evidence the
                # readback above can settle. The
                # checkpointed words carry the
                # attempt's marker: the hand posts
                # guard-styled text, and the marker is
                # what survives that styling for the
                # readback to find.
                alarm["recovery_comment_attempted_at"] = hand.now()
                alarm["recovery_comment_body"] = \
                    f"{comment}\n\n{_recovery_marker(alarm, repo, int(number), comment)}"
                if checkpoint is not None:
                    checkpoint()
        if not alarm.get("recovery_commented"):
            sent = alarm.get("recovery_comment_body") if not hand.dry_run() else None
            try:
                made = gh.comment({"repo": repo, "number": number,
                                   "body": sent if isinstance(sent, str) else comment}, judge=False)
            except (hand.Refused, hand.HandError) as error:
                return {"issue_error": scrub(getattr(error, "reason", None) or str(error))}
            if _is_preview(made):
                return {"preview": True, "issue_error": "dry-run preview: the recovery comment was rehearsed, not sent"}
            if not made.get("commented"):
                return {"issue_error": "the recovery comment was not confirmed; the next check tries again"}
            alarm["recovery_commented"] = True
    if (retry or expected) and not hand.dry_run():
        # The binding read above predates the
        # recovery comment and its checkpoint: an
        # operator who repurposed the issue during
        # that work must not meet a number-only
        # PATCH. Read the bound title again
        # immediately before dispatch; a changed
        # title keeps the confirmed comment
        # progress and leaves the issue open. The
        # final PATCH stays unconditional — GitHub
        # offers no conditional write — so this
        # narrows the window to the PATCH itself.
        from teeny_hands.gh.client import GitHubApi, split_repo
        try:
            owner, name = split_repo(repo)
            standing = GitHubApi.from_settings().issue(owner, name, int(number))
        except Exception:  # noqa: BLE001 - unverifiable state: do not close blind
            return {"issue_error": "the alarm issue's title could not be verified before"
                                   " its recovery close; the next check tries again"}
        if not isinstance(standing, Mapping):
            # A failed identity read (a 404 answers
            # None) proves nothing about who holds
            # this number now: the PATCH below is a
            # write by number, so it waits for a
            # readable identity like every other
            # live read on this path.
            return {"issue_error": "the alarm issue's title could not be verified before"
                                   " its recovery close; the next check tries again"}
        if isinstance(standing, Mapping):
            if standing.get("state") == "closed":
                # Closed between the binding read and
                # dispatch: as on the binding read,
                # only this incident's standing title
                # settles it as a verified close.
                settlement = _already_closed_settlement(standing, expected, attempted=retry)
                if settlement.get("already_closed_other_title"):
                    alarm["close_superseded_by_retitle"] = True
                    alarm["already_closed_other_title"] = True
                    if checkpoint is not None:
                        checkpoint()
                return settlement
            now_title = standing.get("title")
            if not isinstance(now_title, str):
                return {"issue_error": "the alarm issue's title could not be verified before"
                                       " its recovery close; the next check tries again"}
            if expected and now_title not in expected:
                alarm["close_superseded_by_retitle"] = True
                return {"retitled": True,
                        "issue_error": "the alarm issue was retitled for another incident "
                                       "before its recovery close was sent, so it is left open"}
    if not hand.dry_run():
        # Checkpoint the attempt immediately before
        # dispatch, after the recovery comment: a
        # PATCH that lands while its reply is lost,
        # reopened by an operator before the failure
        # returns, must still read as reopened after
        # the attempt — a stamp taken after the
        # dispatch would postdate that reopen and
        # the retry would close over it.
        alarm["close_attempted_at"] = hand.now()
        if checkpoint is not None:
            checkpoint()
    try:
        got = gh.close_issue({"repo": repo, "number": number}, judge=False)
    except (hand.Refused, hand.HandError) as error:
        if not _usable_stamp(alarm.get("close_attempted_at")):
            alarm["close_attempted_at"] = hand.now()
        return {"issue_error": scrub(getattr(error, "reason", None) or str(error))}
    if got.get("comment_posted"):
        alarm["recovery_commented"] = True
    if _is_preview(got):
        return {"preview": True, "issue_error": "dry-run preview: the close was rehearsed, not sent"}
    if got.get("closed_issue"):
        if expected and not hand.dry_run():
            # GitHub offers no conditional close, so
            # one call of race remains between the
            # binding read above and the PATCH: a
            # retitle landing in that call would
            # meet a number-only close. The close is
            # verified against the incident's bound
            # title once more now that it stands: a
            # readable title that is not this
            # incident's proves the close landed on
            # a repurposed issue, and the close this
            # call made is undone — the issue is
            # reopened and the obligation ends as
            # retitled, exactly as if the binding
            # read had caught it. A read that cannot
            # prove the title either way leaves the
            # confirmed close standing: the retry
            # path's binding read governs any later
            # attempt, and nothing here reopens on
            # a guess.
            # The close PATCH reply is the witness:
            # its own title dates the retitle to
            # before the PATCH answered. A title only
            # a later GET shows may be an operator's
            # retitle of the already-closed issue,
            # and reopening on it would undo a valid
            # close — or a newer operator close.
            witness_title = got.get("closed_title")
            # A closure confirmed only by the hand's
            # read-back carries no PATCH witness:
            # its title proves nothing about the
            # close this call made, so the fast
            # path below never applies and the
            # confirmation read decides.
            readback_only = bool(got.get("confirmed_by_readback"))
            if isinstance(witness_title, str) and witness_title in expected \
                    and not readback_only:
                return {}
            witness_at = got.get("closed_at")
            if isinstance(witness_title, str) and witness_title not in expected:
                # The PATCH witness already proves a wrong
                # close: the undo is owed from this moment,
                # whatever the confirmation read can still
                # prove. Persist it before reading again, so
                # a transient read failure (or another
                # retitle) cannot retire the obligation.
                alarm["undo_owed"] = {"repo": repo, "number": number,
                                      "closed_at": witness_at,
                                      "title": witness_title}
                if checkpoint is not None:
                    checkpoint()
            from teeny_hands.gh.client import GitHubApi, split_repo
            try:
                owner, name = split_repo(repo)
                api = GitHubApi.from_settings()
                after = api.issue(owner, name, int(number))
            except Exception:  # noqa: BLE001 - the witness stands; the undo stays owed
                if isinstance(witness_title, str) and witness_title not in expected:
                    alarm["close_superseded_by_retitle"] = True
                    return {"retitled": True, "undo_owed": True,
                            "issue_error": "the alarm issue was retitled for another incident "
                                           "as its recovery close landed, and reopening it "
                                           "could not be confirmed"}
                # No PATCH witness names this close (a
                # read-back-only confirmation, or a
                # reply without a title): a failed
                # confirmation read proves nothing
                # either way, so the close stays
                # retryable instead of retiring as a
                # verified success on no evidence.
                return {"issue_error": "the alarm issue's close could not be verified against "
                                       "this incident's title; the next check tries again"}
            if isinstance(after, Mapping) and after.get("state") == "closed":
                after_title = after.get("title")
                if isinstance(after_title, str) and after_title in expected \
                        and not (isinstance(witness_title, str) and witness_title not in expected):
                    # The confirmation read names the
                    # standing closure under this
                    # incident's own title, and no PATCH
                    # witness contradicts it: the close
                    # stands verified.
                    return {}
                if readback_only and isinstance(after_title, str) \
                        and after_title not in expected:
                    # The read-back confirmed a
                    # closure, but the standing
                    # title is not this incident's
                    # and no PATCH witness dates the
                    # retitle: a GET title can only
                    # hold this close pending, never
                    # authorize a reopen — persisting
                    # an undo from it would let the
                    # next check reopen a closure an
                    # operator may have made after a
                    # valid close. No undo is owed on
                    # this evidence; the binding read
                    # on the next check settles what
                    # it can prove.
                    return {"issue_error": "the alarm issue is already closed, but its title does not"
                                           " match this incident's, so whether this close made that"
                                           " closure cannot be verified; the close outcome stays"
                                           " unresolved and the next check tries again"}
                if not isinstance(witness_title, str) and isinstance(after_title, str) \
                        and after_title not in expected:
                    # No PATCH witness at all, and the
                    # confirmation read names another
                    # incident's title: nothing proves
                    # this close hit the right issue,
                    # and nothing authorizes undoing
                    # the standing closure either.
                    return {"issue_error": "the alarm issue is already closed, but its title does not"
                                           " match this incident's, so whether this close made that"
                                           " closure cannot be verified; the close outcome stays"
                                           " unresolved and the next check tries again"}
                witness_at = got.get("closed_at")
                same_closure = (isinstance(witness_at, str) and bool(witness_at)
                                and after.get("closed_at") == witness_at)
                if (isinstance(witness_title, str) and witness_title not in expected
                        and isinstance(after_title, str) and after_title == witness_title
                        and not same_closure):
                    # The PATCH witness names a repurposed
                    # issue, but no exact stamp ties the
                    # standing closure to this close: reopen
                    # nothing on a guess, and keep the undo
                    # owed explicitly — the issue may still
                    # be closed by this close. The obligation
                    # was checkpointed with the witness above.
                    alarm["close_superseded_by_retitle"] = True
                    return {"retitled": True, "undo_owed": True,
                            "issue_error": "the alarm issue was retitled for another incident "
                                           "as its recovery close landed and the closure "
                                           "this close made can no longer be identified; "
                                           "the issue may still be closed and reopening it "
                                           "stays owed for an operator to settle"}
                if (isinstance(witness_title, str) and witness_title not in expected
                        and isinstance(after_title, str) and after_title == witness_title
                        and same_closure):
                    # The undo obligation was persisted with
                    # the witness above, before this reopen
                    # is sent: a stop or a rejected reopen
                    # leaves a retryable record, never a
                    # retired one. The first compensation
                    # meets the same standing-closure
                    # verification a saved undo meets: an
                    # operator's reopen and reclose inside
                    # the witness's own second can leave a
                    # replacement closure under the same
                    # title and stamp, and reopening by
                    # number would undo their decision.
                    # Only a readable history with no
                    # reopen after the witness closure
                    # authorizes the reopen; anything
                    # else retains the obligation.
                    standing_check = _reopened_after(api, owner, name, int(number), str(witness_at))
                    if standing_check is not False:
                        alarm["close_superseded_by_retitle"] = True
                        return {"retitled": True, "undo_owed": True,
                                "issue_error": "the alarm issue was retitled for another incident "
                                               "as its recovery close landed and the closure "
                                               "this close made can no longer be identified; "
                                               "the issue may still be closed and reopening it "
                                               "stays owed for an operator to settle"
                                               if standing_check is True or standing_check == "ambiguous"
                                               else "the alarm issue was retitled for another incident "
                                               "as its recovery close landed, and reopening it "
                                               "could not be confirmed"}
                    # The history check alone never
                    # authorizes this reopen: the
                    # standing closure is re-read
                    # fresh after it, exactly as the
                    # saved undo's retry re-reads —
                    # a replacement closure the
                    # history read could not see (its
                    # events lagging, or a reclose
                    # inside the witness's second)
                    # shows here as a different
                    # closed_at or title, and
                    # reopening by number would undo
                    # it. Anything unverifiable keeps
                    # the obligation.
                    try:
                        fresh = api.issue(owner, name, int(number))
                    except Exception:  # noqa: BLE001 - unverifiable: the obligation stands
                        fresh = None
                    if not (isinstance(fresh, Mapping) and fresh.get("state") == "closed"
                            and fresh.get("title") == witness_title
                            and fresh.get("closed_at") == witness_at):
                        alarm["close_superseded_by_retitle"] = True
                        return {"retitled": True, "undo_owed": True,
                                "issue_error": "the alarm issue was retitled for another incident "
                                               "as its recovery close landed, and reopening it "
                                               "could not be confirmed"}
                    try:
                        reply = api.reopen_issue(owner, name, int(number))
                    except Exception:  # noqa: BLE001 - the wrong close is reported either way
                        alarm["close_superseded_by_retitle"] = True
                        return {"retitled": True, "undo_owed": True,
                                "issue_error": "the alarm issue was retitled for another incident "
                                               "as its recovery close landed, and reopening it "
                                               "could not be confirmed"}
                    confirmed = isinstance(reply, Mapping) and reply.get("state") == "open"
                    if not confirmed:
                        try:
                            back = api.issue(owner, name, int(number))
                        except Exception:  # noqa: BLE001 - unconfirmed keeps the obligation
                            back = None
                        confirmed = isinstance(back, Mapping) and back.get("state") == "open"
                    if not confirmed:
                        alarm["close_superseded_by_retitle"] = True
                        return {"retitled": True, "undo_owed": True,
                                "issue_error": "the alarm issue was retitled for another incident "
                                               "as its recovery close landed, and reopening it "
                                               "could not be confirmed"}
                    # Settlement: the history is read
                    # once more before the undo
                    # retires. A replacement closure
                    # the pre-reopen reads could not
                    # see (events lagging behind a
                    # same-second reclose) stands in
                    # the history now, and this
                    # reopen may have undone an
                    # operator's closure instead of
                    # the witnessed one: the
                    # obligation stays, marked for an
                    # operator, instead of retiring
                    # as settled. An unreadable
                    # history keeps the obligation
                    # for the next check's standing
                    # read to settle.
                    replacement = _replacement_closure(api, owner, name, int(number),
                                                       str(witness_at))
                    if replacement is not False:
                        if replacement:
                            alarm["undo_owed"] = {**alarm["undo_owed"], "operator": True} \
                                if isinstance(alarm.get("undo_owed"), Mapping) else alarm.get("undo_owed")
                        # As the resumed settlement:
                        # the confirmed reopen
                        # invalidates the stale
                        # listing independently of
                        # the attribution verdict, and
                        # a failure stays owed beside
                        # the undo.
                        _forget_listing_or_mark(alarm, owner, name)
                        alarm["close_superseded_by_retitle"] = True
                        if checkpoint is not None:
                            checkpoint()
                        return {"retitled": True, "undo_owed": True,
                                "issue_error": "the alarm issue was retitled for another incident "
                                               "as its recovery close landed; it was reopened, "
                                               "but a later closure stands in its history, so "
                                               "whether the reopen undid the right closure "
                                               "stays owed for an operator to settle"
                                               if replacement else
                                               "the alarm issue was retitled for another incident "
                                               "as its recovery close landed, and reopening it "
                                               "could not be confirmed"}
                    # The reopen stands confirmed: the
                    # stale closed listing is invalidated
                    # before the terminal checkpoint, so
                    # a checkpoint save that fails cannot
                    # skip the invalidation and leave the
                    # pre-reopen listing cached. The
                    # superseded mark rides the same
                    # checkpoint, so the written state
                    # keeps this recovered record out of
                    # the active slot (save() demotes it).
                    if not _forget_issue_listing(owner, name):
                        alarm["cache_forget_owed"] = {"repo": f"{owner}/{name}"}
                        alarm.pop("undo_owed", None)
                        alarm["close_superseded_by_retitle"] = True
                        if checkpoint is not None:
                            checkpoint()
                        return {"retitled": True, "cache_pending": True,
                                "issue_error": "the alarm issue was reopened; clearing the stale "
                                               "issue listing is still owed"}
                    alarm.pop("undo_owed", None)
                    alarm["close_superseded_by_retitle"] = True
                    if checkpoint is not None:
                        checkpoint()
                    return {"retitled": True,
                            "issue_error": "the alarm issue was retitled for another incident "
                                           "as its recovery close landed, so the close was "
                                           "undone and it is left open"}
            if isinstance(witness_title, str) and witness_title not in expected:
                if isinstance(after, Mapping) and after.get("state") == "open":
                    # Already open again: nothing is owed a
                    # reopen; the retitle still ends the
                    # record as superseded, never as a
                    # successful close of the alarm. The
                    # reopen this read confirms invalidates
                    # the stale closed listing before the
                    # terminal checkpoint, as above.
                    if not _forget_issue_listing(owner, name):
                        alarm["cache_forget_owed"] = {"repo": f"{owner}/{name}"}
                        alarm.pop("undo_owed", None)
                        alarm["close_superseded_by_retitle"] = True
                        if checkpoint is not None:
                            checkpoint()
                        return {"retitled": True, "cache_pending": True,
                                "issue_error": "the alarm issue was reopened; clearing the stale "
                                               "issue listing is still owed"}
                    alarm.pop("undo_owed", None)
                    alarm["close_superseded_by_retitle"] = True
                    if checkpoint is not None:
                        checkpoint()
                    return {"retitled": True,
                            "issue_error": "the alarm issue was retitled for another incident "
                                           "as its recovery close landed, so the close was "
                                           "undone and it is left open"}
                # The title changed again (or the read cannot
                # name the standing closure): the PATCH
                # witness's obligation stays pending.
                alarm["close_superseded_by_retitle"] = True
                return {"retitled": True, "undo_owed": True,
                        "issue_error": "the alarm issue was retitled for another incident "
                                       "as its recovery close landed and the closure "
                                       "this close made can no longer be identified; "
                                       "the issue may still be closed and reopening it "
                                       "stays owed for an operator to settle"}
            if not isinstance(witness_title, str):
                # No PATCH witness names the closure
                # (a read-back-only confirmation, or
                # a reply that reported closed
                # without its title), and the
                # confirmation read could not name a
                # standing closure this close can be
                # verified against: the outcome stays
                # retryable rather than retiring as a
                # verified success on no evidence.
                return {"issue_error": "the alarm issue's close could not be verified against "
                                       "this incident's title; the next check tries again"}
        return {}
    # Sent but unconfirmed (or proven unsent): the
    # pre-dispatch attempt stamp stands, so the
    # retry verifies the issue's reopen events
    # against the moment this attempt was sent.
    if not _usable_stamp(alarm.get("close_attempted_at")):
        alarm["close_attempted_at"] = hand.now()
    if got.get("close_not_sent"):
        return {"issue_error": "the close was not sent; the next check tries again"}
    return {"issue_error": "the close was not confirmed; the next check tries again"}


def _settle_model_record(state: Json, alarm: Json, now: float, holds: int, errors: Mapping[str, int]) -> bool:
    """Finishes one recovered model alarm's GitHub side: files its
    stored notice if a live attempt left it unfiled, then closes
    its issue. True when nothing live is owed any more. The record
    is one incident's own — the active alarm at its recovery, or a
    retired record from `pending_recovery` — and every value it
    needs (first failure, recovery moment, notice, comment
    progress) is stored on the record, so a successor outage
    starting meanwhile changes none of them. A DRY_RUN preview
    settles nothing: the record keeps its issue number, its
    `issue_error` and its pending state for the next live check."""
    # The recovery moment is the first healthy check's:
    # retries of a pending close or notice keep it, so
    # the span the operators read does not grow with
    # every retry.
    first = _model_first(alarm, state)
    recovered_at = alarm.setdefault("recovered_at", now)
    down = _down_span(alarm, first, recovered_at)
    _verify_adopted_issue(alarm, "model")
    if alarm.get("issue_repo_unverified"):
        _publish_owed_model_alarm(state, alarm, now, holds, errors)
        _recovered_once(alarm, first, recovered_at, holds, errors,
                        "the alarm's adopted GitHub issue could not be verified yet;"
                        " the next check tries again.")
        return False
    if not alarm.get("issue") \
            and str(alarm.get("issue_error") or "").startswith("not sent yet"):
        # This version checkpointed the notice and
        # stopped somewhere around sending. The
        # recovery that reaches here proves the
        # incident ended — it does not prove anyone
        # filed this notice, and the "not sent yet"
        # checkpoint reads the same whether the POST
        # never ran or landed before its issue number
        # was saved. That holds on normal recovery
        # too, not only when an older checker
        # recovered the lane (`recovered_by`): a
        # create GitHub accepted while this version
        # stopped before saving its reply must be
        # reconciled from its saved operation before
        # any title adoption is judged, or the
        # adoption can stay ambiguous beside the
        # very filing the hand could prove. The
        # saved operation is reconciled before the
        # obligation ends: a landed create is
        # adopted and closed below, an unproven one
        # stays pending, and only a proven-unsent
        # create retires here — and that retirement
        # is the older checker's recovery only; on
        # normal recovery a proven-unsent create
        # falls through to the filing branch below,
        # which files the stored notice and closes
        # it with the recovery.
        verdict = _reconcile_saved_create(alarm, _model_notice(state, alarm, holds, errors))
        if verdict == "uncertain":
            alarm["pending"] = "notice"
            _publish_owed_model_alarm(state, alarm, now, holds, errors)
            _recovered_once(alarm, first, recovered_at, holds, errors,
                            "the alarm's checkpointed GitHub notice could not be reconciled yet"
                            " (whether its create landed is unknown); the next check tries again.")
            return False
        if verdict == "not_sent":
            # This version's create provably never
            # sent — but the older checker may have
            # filed the incident's notice under its
            # own operation. Adopt that filing (the
            # close below records the recovery on
            # it) instead of retiring over it; only
            # when no such issue stands does the
            # obligation retire here.
            adopted = _adopt_existing_notice(alarm, _model_notice(state, alarm, holds, errors),
                                             _model_sibling_evidence(state, alarm))
            if adopted == "unreadable":
                alarm["pending"] = "notice"
                _publish_owed_model_alarm(state, alarm, now, holds, errors)
                _recovered_once(alarm, first, recovered_at, holds, errors,
                                "the alarm's checkpointed GitHub notice could not be reconciled"
                                " against the repository yet; the next check tries again.")
                return False
            if adopted != "adopted" and alarm.get("recovered_by"):
                alarm["pending"] = None
                alarm["superseded_by_rollback"] = True
                _publish_owed_model_alarm(state, alarm, now, holds, errors)
                _recovered_once(alarm, first, recovered_at, holds, errors,
                                "the alarm's GitHub notice was checkpointed but its create is proven"
                                " never to have been sent, and the older checker that recovered the"
                                " incident filed no notice of its own for it, so no notice is filed"
                                " now and this stimulus is its record.")
                return True
            # Normal recovery with a proven-unsent
            # create and no filing to adopt: the
            # stored notice is filed by the branch
            # below and closed with the recovery, as
            # any unfiled notice is.
        # "opened": the checkpointed create landed and
        # its issue is adopted above; the close below
        # records the recovery on it.
    if not alarm.get("issue") and alarm.get("issue_error"):
        # The alarm's GitHub notice never landed — the
        # hand could not record its intent while the
        # model was down — and recovery must not clear
        # the alarm as though it had: one attempt files
        # the stored notice now, and the close below
        # records the recovery on it, so the incident
        # reaches the operators either way. An attempt
        # that still cannot file it (or only previews
        # it under DRY_RUN, which preserves the error)
        # keeps the record pending: the next check
        # tries again instead of the notice being
        # dropped with the alarm.
        if _stored_notice(alarm) is None:
            error = str(alarm.get("issue_error") or "")
            if not error.startswith(("not sent", "refused")):
                # A legacy alarm whose create outcome is
                # unknown: the old create carried no
                # identity this notice could reconcile
                # under, so building a fresh payload
                # could open a second issue beside one
                # that landed. As cron recovery does,
                # the obligation ends explicitly instead
                # of re-creating on a guess.
                alarm["pending"] = None
                alarm["legacy_no_payload"] = True
                _publish_owed_model_alarm(state, alarm, now, holds, errors)
                _recovered_once(alarm, first, recovered_at, holds, errors,
                                f"the alarm's GitHub notice could not be confirmed as filed ({error})"
                                " and no notice payload survived the upgrade, so it cannot be retried"
                                " without risking a duplicate; this stimulus is its record.")
                return True
        notice = _model_notice(state, alarm, holds, errors)
        if str(alarm.get("issue_error") or "").startswith(("not sent", "refused")):
            # Reconcile before sending: an older
            # checker may already have filed (and
            # closed) this incident's notice under
            # its own operation while this version
            # was away; sending the saved create
            # would open a second notice beside it.
            # A refusal proves this record sent
            # nothing, so it reconciles the same way.
            verdict = _adopt_existing_notice(alarm, notice, _model_sibling_evidence(state, alarm))
            if verdict == "unreadable":
                alarm["pending"] = "notice"
                _publish_owed_model_alarm(state, alarm, now, holds, errors)
                _recovered_once(alarm, first, recovered_at, holds, errors,
                                "the alarm's checkpointed GitHub notice could not be reconciled"
                                " against the repository yet; the next check tries again.")
                return False
        if not alarm.get("issue"):
            _open_issue(alarm, notice, checkpoint=lambda: save(state))
        if not alarm.get("issue") and alarm.get("issue_error"):
            alarm["pending"] = "notice"
            _publish_owed_model_alarm(state, alarm, now, holds, errors)
            _recovered_once(alarm, first, recovered_at, holds, errors,
                            f"the alarm's GitHub notice could not be filed ({alarm['issue_error']});"
                            + (f" the guard currently refuses the notice ({alarm['issue_refusal']});"
                               if alarm.get("issue_refusal") else "")
                            + " the next check tries again.")
            return False
    _publish_owed_model_alarm(state, alarm, now, holds, errors)
    closed = _close_issue(alarm, f"The model answers again. It was not answering for {down}. Closing.",
                          checkpoint=lambda: save(state))
    if closed.get("retitled") and closed.get("cache_pending"):
        # The reopen stands confirmed; only the
        # stale listing invalidation is owed, so
        # the recovery stimulus names that debt —
        # never a reopen still owed — and the
        # record stays pending for the cache retry.
        alarm["pending"] = "close"
        alarm["issue_error"] = closed["issue_error"]
        _recovered_once(alarm, first, recovered_at, holds, errors,
                        "the alarm issue was retitled as its recovery close landed and "
                        "reopened; clearing the stale issue listing is still owed; "
                        "the next check tries again.")
        return False
    if closed.get("retitled") and closed.get("undo_owed"):
        alarm["pending"] = "close"
        alarm["issue_error"] = closed["issue_error"]
        _recovered_once(alarm, first, recovered_at, holds, errors,
                        "the alarm issue was retitled as its recovery close landed and "
                        "reopening it is still owed; the next check tries again.")
        return False
    if closed.get("retitled"):
        alarm["pending"] = None
        alarm["issue_error"] = None
        if closed.get("already_closed_other_title"):
            _recovered_once(alarm, first, recovered_at, holds, errors,
                            f"the alarm issue {_alarm_repo(alarm)}#{alarm['issue']} was already "
                            "closed under another title before any close was sent, so it "
                            "stands closed for the operators.")
            return True
        _recovered_once(alarm, first, recovered_at, holds, errors,
                        f"the alarm issue {_alarm_repo(alarm)}#{alarm['issue']} was retitled for"
                        " another incident, so it is left open for the operators.")
        return True
    if closed.get("reopened"):
        alarm["pending"] = None
        alarm["issue_error"] = None
        _recovered_once(alarm, first, recovered_at, holds, errors,
                        f"the alarm issue {_alarm_repo(alarm)}#{alarm['issue']} was reopened after"
                        " the recovery close, so it is left open for the operators.")
        return True
    if closed:
        # The issue is open and its number is on the
        # record: keep the record pending so a later
        # check retries the close — without opening
        # anything again, and without reposting a
        # confirmed recovery comment — instead of the
        # number surviving only in this check's output.
        # A preview keeps the earlier live error: the
        # rehearsal neither closed anything nor failed
        # at anything new.
        alarm["pending"] = "close"
        if not closed.get("preview") or not alarm.get("issue_error"):
            alarm["issue_error"] = closed["issue_error"]
        _recovered_once(alarm, first, recovered_at, holds, errors,
                        f"closing the alarm issue {_alarm_repo(alarm)}#{alarm['issue']} failed"
                        f" ({alarm['issue_error']}); the next check tries again.")
        return False
    alarm["pending"] = None
    alarm["issue_error"] = None
    issue = f"the alarm issue {_alarm_repo(alarm)}#{alarm['issue']} was closed." if alarm.get("issue") else ""
    _recovered_once(alarm, first, recovered_at, holds, errors, issue)
    return True


def _drive_model_pendings(state: Json, now: float, holds: int, errors: Mapping[str, int],
                          include_slot: bool, lane_healthy: bool = True) -> tuple[Json | None, list[Json], list[Json]]:
    """Retries the GitHub work of model incidents already
    recovered: the retired records in `pending_recovery`, and —
    when INCLUDE_SLOT — the alarm slot itself while it holds a
    pending recovery (a failing check below the successor's alarm
    threshold still owes the old incident its retries). Each
    record settles or stays on its own; settled records leave the
    list, and a settled slot is freed. The settled slot record (or
    None), the records still pending, and the records this call
    settled."""
    settled_slot = None
    if include_slot and _is_pending_recovery(state.get("alarm")):
        slot = state["alarm"]
        if _settle_model_record(state, slot, now, holds, errors):
            settled_slot = slot
            state["alarm"] = None
    records = _pending_list(state, "pending_recovery")
    # A record with no recovery moment is an active
    # alarm restored beside a successor: it settles
    # only once the model answers again.
    settled = [r for r in records
               if (r.get("recovered_at") is not None or lane_healthy)
               and _settle_model_record(state, r, now, holds, errors)]
    done = {id(r) for r in settled}
    records[:] = [r for r in records if id(r) not in done]
    _mark_settled(state, ([settled_slot] if settled_slot else []) + settled, now)
    _remember_model_incidents(state, ([settled_slot] if settled_slot else []) + settled)
    return settled_slot, records, settled


def _down_span(alarm: Mapping[str, Any], first: float, recovered_at: float) -> str:
    """How long the outage lasted, in words: exact for a
    record that captured the first healthy probe, an
    upper bound for one restored against a later
    `last_ok_at` (`recovered_by`), which only proves the
    model had recovered by then."""
    if alarm.get("recovered_by"):
        return (f"at most {_span(recovered_at - first)}, from {_when(first)}; "
                f"it had recovered by {_when(recovered_at)}")
    return f"about {_span(recovered_at - first)}, from {_when(first)} to {_when(recovered_at)}"


def _recovered_once(alarm: Json, first: float, recovered_at: float, holds: int,
                    errors: Mapping[str, int], issue: str) -> None:
    """The recovery stimulus, recorded once however many
    checks the pending close or notice takes: retries
    finish the GitHub side without telling the mind the
    model recovered again."""
    if alarm.get("recovered_noted"):
        return
    alarm["recovered_noted"] = True
    down = _down_span(alarm, first, recovered_at)
    stimuli.add(
        "health", "recovered", alarm["ref"],
        f"health: your model answers again. it was not answering for {down}. while it was out the guard held"
        f" what the judge could not read ({holds} in the last hour) and these cron runs failed: {_crons(errors)}."
        f" {issue}".rstrip(),
        payload={"first_failed_at": first, "recovered_at": recovered_at,
                 "recovered_by": bool(alarm.get("recovered_by")), "issue": _confirmed_issue(alarm)},
    )


# --- stuck cron jobs ----------------------------------------------------------------------------


def _stuck(stale: list[Json]) -> str:
    return ", ".join(f"{job['name']} (next run was {job['next_run']})" for job in stale)


def _rearm_line(rearmed: list[str], rearm_errors: Mapping[str, str], caught: Mapping[str, Any]) -> str:
    """What became of each stuck job: re-armed, and then caught up now or
    left for its next slot (or a later check, or the end of the quiet hours)."""
    line = f"re-armed: {', '.join(rearmed)}." if rearmed else "none was re-armed."
    done = caught.get("caught_up") or []
    if done:
        line += " caught up now: " + ", ".join(f"{c['name']} (its {c['slot']} slot)" for c in done) + "."
    now = {c["name"] for c in done}
    for name in rearmed:
        if name in now:
            continue
        if name in (caught.get("pending") or []):
            line += f" {name} is caught up at a later check."
        elif name in (caught.get("deferred") or []):
            line += f" {name} is caught up once the quiet hours end."
        else:
            line += f" {name} waits for its next slot."
    line += "".join(f" could not re-arm {name}: {why}." for name, why in rearm_errors.items())
    line += "".join(f" could not catch up {name}: {why}." for name, why in (caught.get("errors") or {}).items())
    return line


def _catch_up(rearmed: list[str], provider_back: bool = False) -> Json:
    """Runs a missed slot of a `catch_up` job once now (bin/lib/catch_up.py),
    with the schedule files bin/seed-cron seeds from."""
    import catch_up
    import cron_policy
    brain = Path(os.environ["OPENHUMAN_WORKSPACE"]) if os.environ.get("OPENHUMAN_WORKSPACE") else hand.root() / "brain"
    if not (brain / "cron.toml").is_file():
        return {"caught_up": [], "pending": [], "deferred": [], "errors": {}}
    try:
        desired = cron_policy.load(brain / "cron.toml", hand.root() / "evals" / "cron.pinned.toml",
                                   os.environ.get("CALENDAR_TZ", ""))
    except Exception as error:  # noqa: BLE001 - an invalid file is bin/doctor's to report; nothing is caught up
        return {"caught_up": [], "pending": [], "deferred": [], "errors": {"schedule": scrub(str(error))}}
    return catch_up.run(desired, hand.core, rearmed=rearmed, provider_back=provider_back)


def _cron_issue(stale: list[Json], rearmed: list[str], rearm_errors: Mapping[str, str],
                caught: Mapping[str, Any]) -> Json:
    since = min(job["next_run"] for job in stale)
    return {
        "repo": _repo(),
        "title": f"Teeny's cron jobs stopped running (since {since})",
        "body": (
            f"The pinned health check (bin/health) found enabled cron jobs whose next run is more than"
            f" {STALE_SECS // 60} minutes in the past with no run holding their slot: the core's scheduler is"
            " not running them.\n\n"
            f"- stuck: {_stuck(stale)}\n"
            f"- {_rearm_line(rearmed, rearm_errors, caught)}\n\n"
            "A job is re-armed by patching its own schedule back through the core (`cron_update`), which moves"
            " its next run to the next slot; bin/seed-cron does the same at every boot. A job whose schedule"
            " says `catch_up = true` (brain/cron.toml, evals/cron.pinned.toml) then has the slot it missed run"
            " once now (`cron_run`, bin/lib/catch_up.py), if that slot is recent enough; any other job waits"
            " for its next slot. Look for a claim the core never released (a run cut off by a restart) with"
            " `bin/crons`.\n\n"
            "This issue is closed by the same check once every enabled job is current again."
        ),
    }


def _cron_notice(alarm: Mapping[str, Any], stale: list[Json], rearmed: list[str],
                 rearm_errors: Mapping[str, str], caught: Mapping[str, Any]) -> Json:
    """The cron alarm's GitHub notice, kept on the alarm
    with one stable create identity per incident: a
    retry — while the jobs are stuck or at recovery —
    reconciles against the hand's ledger instead of
    filing a second issue when the first attempt's
    answer was lost."""
    notice = _cron_issue(stale, rearmed, rearm_errors, caught)
    notice["op"] = hashlib.sha256(str(alarm["ref"]).encode()).hexdigest()[:32]
    return notice


def _cron_recovered_once(alarm: Json, recovered_at: float, closed_line: str,
                         still_stale: list[str] | None = None) -> None:
    """The cron recovery stimulus, recorded once however
    many checks the pending notice or close takes. The
    full-recovery wording is reserved for a readable
    scan with no stale jobs (`still_stale` empty): a
    scan that still shows other jobs stale, or one
    that could not be read (`still_stale` None), says
    only what it proved about this alarm's jobs."""
    if alarm.get("recovered_noted"):
        return
    alarm["recovered_noted"] = True
    if still_stale:
        text = (f"health: the cron jobs this alarm named run on schedule again; other enabled"
                f" jobs are still stale ({', '.join(still_stale)}).{closed_line}")
    elif still_stale is None:
        text = (f"health: the cron jobs this alarm named recovered; the latest scan could not"
                f" confirm every enabled job is on schedule.{closed_line}")
    else:
        text = f"health: every cron job runs on schedule again.{closed_line}"
    stimuli.add("health", "recovered", alarm["ref"], text,
                payload={"opened_at": alarm["opened_at"], "recovered_at": recovered_at,
                         "issue": _confirmed_issue(alarm)})


def _legacy_cron_notice(alarm: Mapping[str, Any]) -> Json:
    """A retryable notice for a cron alarm saved before notices
    were stored: the stuck jobs' names and times were never kept,
    so the title names the alarm's own opening and the body says
    the details are gone. The `op` derives from the alarm's `ref`
    exactly as the old watcher derived it, so the identity is the
    incident's own."""
    return {
        "repo": _repo(),
        "op": hashlib.sha256(str(alarm["ref"]).encode()).hexdigest()[:32],
        "title": f"Teeny's cron jobs stopped running (since {_when(alarm['opened_at'])})",
        "body": (
            "The pinned health check (bin/health) found enabled cron jobs whose next run was more than"
            f" {STALE_SECS // 60} minutes in the past with no run holding their slot. This alarm was"
            " saved by an older check that did not store its notice, so which jobs were stuck is no"
            " longer recorded; the notice is filed at recovery so the incident still reaches the"
            " operators.\n\n"
            "This issue is closed by the same check once every enabled job is current again."
        ),
    }


def _settle_cron_record(alarm: Json, now: float, checkpoint: Callable[[], None] | None = None,
                        still_stale: list[str] | None = None) -> bool:
    """Finishes one recovered cron alarm's GitHub side, as
    `_settle_model_record` does for the model's: files the stored
    notice if a live attempt left it unfiled, then closes its
    issue. True when nothing live is owed any more.

    A legacy alarm (saved before notices were stored) with a
    create error and no notice is migrated, never left pending
    with nothing to retry: when the stored error proves no POST
    was sent (`not sent`, `refused`), a reconstructed notice is
    filed and closed with the recovery; when the outcome is
    uncertain, the original title is unrecoverable and filing a
    different one could duplicate a POST that landed, so the
    notice obligation ends explicitly — `legacy_no_payload` on
    the record, the error kept in the recovery stimulus, and the
    alarm clears instead of waiting forever."""
    recovered_at = alarm.setdefault("recovered_at", now)
    # The recovery wording this settlement may claim:
    # full recovery only on a readable scan with no
    # stale jobs; other jobs still stale are named,
    # never swept into this alarm's recovery.
    own_jobs = {name for name in alarm.get("stale_jobs") or [] if isinstance(name, str)}
    others_stale = None if still_stale is None else [n for n in still_stale if n not in own_jobs]
    _verify_adopted_issue(alarm, "cron")
    if alarm.get("issue_repo_unverified"):
        _publish_owed_cron_alarm(alarm)
        _cron_recovered_once(alarm, recovered_at,
                             " the alarm's adopted GitHub issue could not be verified yet;"
                             " the next check tries again.", still_stale=others_stale)
        return False
    if not alarm.get("issue") \
            and str(alarm.get("issue_error") or "").startswith("not sent yet"):
        # As on the model lane: the notice was
        # checkpointed and this version stopped around
        # sending; the recovery proves the jobs
        # recovered, not that anyone filed this
        # notice. That holds on normal recovery too,
        # not only when an older checker recovered
        # the lane (`recovered_by`): a create GitHub
        # accepted while this version stopped before
        # saving its reply is reconciled from its
        # saved operation first — a landed create is
        # adopted and closed below, an unproven one
        # stays pending, and only a proven-unsent
        # create retires here, and only under the
        # older checker's recovery; on normal
        # recovery it falls through to the filing
        # branch below.
        verdict = _reconcile_saved_create(alarm, _stored_notice(alarm) or _legacy_cron_notice(alarm))
        if verdict == "uncertain":
            alarm["pending"] = "notice"
            _publish_owed_cron_alarm(alarm)
            _cron_recovered_once(alarm, recovered_at,
                                 " the alarm's checkpointed GitHub notice could not be reconciled"
                                 " yet (whether its create landed is unknown); the next check"
                                 " tries again.", still_stale=others_stale)
            return False
        if verdict == "not_sent":
            adopted = _adopt_existing_notice(alarm, _stored_notice(alarm) or _legacy_cron_notice(alarm))
            if adopted == "none":
                # The older checker may have filed and
                # cleared its slot between checks,
                # under a title this record's saved
                # one does not match: reconcile that
                # filing before calling this notice
                # superseded.
                adopted = _adopt_legacy_cron_notice(alarm, _stored_notice(alarm) or _legacy_cron_notice(alarm))
            if adopted == "adopted":
                _apply_matching_rollback_progress(alarm)
            if adopted == "unreadable":
                # The legacy listing could not settle
                # it, but the preserved rollback issue
                # is checked by number before deferring:
                # it may already be this incident's
                # notice, readable even when the
                # listing is not.
                if _reconcile_rollback_issue(
                        alarm, _stored_notice(alarm) or _legacy_cron_notice(alarm)) == "adopted":
                    adopted = "adopted"
            if adopted == "unreadable":
                alarm["pending"] = "notice"
                _publish_owed_cron_alarm(alarm)
                _cron_recovered_once(alarm, recovered_at,
                                     " the alarm's checkpointed GitHub notice could not be reconciled"
                                     " against the repository yet; the next check tries again.",
                                     still_stale=others_stale)
                return False
            if adopted != "adopted" and alarm.get("recovered_by"):
                alarm["pending"] = None
                alarm["superseded_by_rollback"] = True
                _publish_owed_cron_alarm(alarm)
                _cron_recovered_once(alarm, recovered_at,
                                     " the alarm's GitHub notice was checkpointed but its create is"
                                     " proven never to have been sent, and the older checker that"
                                     " recovered the incident filed no notice of its own for it, so"
                                     " no notice is filed now and this stimulus is its record.",
                                     still_stale=others_stale)
                return True
            # Normal recovery with a proven-unsent
            # create and no filing to adopt: the
            # stored notice is filed by the branch
            # below and closed with the recovery.
        # "opened": adopted above; the close below
        # records the recovery on it.
    if not alarm.get("issue") and alarm.get("issue_error"):
        notice = _stored_notice(alarm)
        if notice is None:
            error = str(alarm.get("issue_error") or "")
            if error.startswith(("not sent", "refused")):
                notice = _legacy_cron_notice(alarm)
                alarm["notice"] = notice
            else:
                alarm["pending"] = None
                alarm["legacy_no_payload"] = True
                _publish_owed_cron_alarm(alarm)
                _cron_recovered_once(
                    alarm, recovered_at,
                    f" the alarm's GitHub notice could not be confirmed as filed ({error}) and no notice payload"
                    " survived the upgrade, so it cannot be retried without risking a duplicate;"
                    " this stimulus is its record.", still_stale=others_stale)
                return True
        if str(alarm.get("issue_error") or "").startswith(("not sent", "refused")):
            # Both errors prove this record sent
            # nothing, so an older checker may already
            # hold this incident's notice: reconcile
            # by exact title, and against the rollback
            # issue preserved across the handoff,
            # before sending a second one.
            verdict = _adopt_existing_notice(alarm, notice)
            if verdict == "adopted":
                # An exact-title adoption of the very
                # issue the rollback evidence names
                # carries its saved close progress
                # too: a close the slot completed
                # (and an operator reopened) is not
                # commented on or closed again.
                _apply_matching_rollback_progress(alarm)
            if verdict == "none":
                verdict = _reconcile_rollback_issue(alarm, notice)
            if verdict == "none":
                # No slot ever stood beside this
                # record, so no issue number was
                # preserved: reconcile a legacy
                # filing made and cleared between
                # checks before sending a second
                # notice for the same incident.
                verdict = _adopt_legacy_cron_notice(alarm, notice)
                if verdict == "adopted":
                    _apply_matching_rollback_progress(alarm)
            if verdict == "unreadable":
                alarm["pending"] = "notice"
                _publish_owed_cron_alarm(alarm)
                _cron_recovered_once(alarm, recovered_at,
                                     " the alarm's checkpointed GitHub notice could not be reconciled"
                                     " against the repository yet; the next check tries again.",
                                     still_stale=others_stale)
                return False
        if not alarm.get("issue"):
            _open_issue(alarm, notice, checkpoint=checkpoint)
        if not alarm.get("issue") and alarm.get("issue_error"):
            alarm["pending"] = "notice"
            _publish_owed_cron_alarm(alarm)
            _cron_recovered_once(alarm, recovered_at,
                                 f" the alarm's GitHub notice could not be filed ({alarm['issue_error']});"
                                 " the next check tries again.", still_stale=others_stale)
            return False
    _publish_owed_cron_alarm(alarm)
    if others_stale:
        close_comment = ("The cron jobs this alarm named are on schedule again. Other enabled"
                         f" jobs are still stale ({', '.join(others_stale)}) and have their own"
                         " alarm. Closing.")
    elif others_stale is None:
        close_comment = ("The cron jobs this alarm named recovered; the latest scan could not"
                         " confirm every enabled job is on schedule. Closing.")
    else:
        close_comment = "Every enabled cron job is on schedule again. Closing."
    closed = _close_issue(alarm, close_comment, checkpoint=checkpoint)
    if closed.get("retitled") and closed.get("cache_pending"):
        alarm["pending"] = "close"
        alarm["issue_error"] = closed["issue_error"]
        _cron_recovered_once(alarm, recovered_at,
                             " the alarm issue was retitled as its recovery close landed"
                             " and reopened; clearing the stale issue listing is still"
                             " owed; the next check tries again.",
                             still_stale=others_stale)
        return False
    if closed.get("retitled") and closed.get("undo_owed"):
        alarm["pending"] = "close"
        alarm["issue_error"] = closed["issue_error"]
        _cron_recovered_once(alarm, recovered_at,
                             " the alarm issue was retitled as its recovery close landed"
                             " and reopening it is still owed; the next check tries again.",
                             still_stale=others_stale)
        return False
    if closed.get("retitled"):
        alarm["pending"] = None
        alarm["issue_error"] = None
        if closed.get("already_closed_other_title"):
            _cron_recovered_once(alarm, recovered_at,
                                 " the alarm issue was already closed under another title"
                                 " before any close was sent, so it stands closed for"
                                 " the operators.", still_stale=others_stale)
            return True
        _cron_recovered_once(alarm, recovered_at,
                             " the alarm issue was retitled for another incident,"
                             " so it is left open for the operators.", still_stale=others_stale)
        return True
    if closed.get("reopened"):
        alarm["pending"] = None
        alarm["issue_error"] = None
        _cron_recovered_once(alarm, recovered_at,
                             " the alarm issue was reopened after the recovery close,"
                             " so it is left open for the operators.", still_stale=others_stale)
        return True
    if closed:
        # Keep the record and its issue number: a later
        # check retries the close (never reposting a
        # confirmed comment) instead of the issue
        # standing open with nothing left to close it.
        # A preview keeps the earlier live error.
        alarm["pending"] = "close"
        if not closed.get("preview") or not alarm.get("issue_error"):
            alarm["issue_error"] = closed["issue_error"]
        _cron_recovered_once(alarm, recovered_at,
                             f" closing the alarm issue failed ({alarm['issue_error']});"
                             " the next check tries again.", still_stale=others_stale)
        return False
    alarm["pending"] = None
    alarm["issue_error"] = None
    closed_line = " the alarm issue was closed." if alarm.get("issue") else ""
    _cron_recovered_once(alarm, recovered_at, closed_line, still_stale=others_stale)
    return True


def _cron_continuity(record: Mapping[str, Any], stale: list[Json]) -> str:
    """Whether RECORD's cron incident is the one the
    current stale listing shows ("same"), a predecessor
    whose jobs recovered and stuck again ("successor"),
    or cannot be told ("unknown"). Job-name overlap
    alone proves nothing — the same job sticks again
    after recovering. The evidence: an overlapping job
    whose missed slot (`next_ms`) still predates the
    record's opening never ran since, so its outage is
    continuous; an overlapping job with a run recorded
    after the record opened recovered in between. A
    job re-armed without running moves its slot without
    a run, so slot movement alone is not recovery, and
    an unreadable run history proves nothing."""
    record_jobs = {n for n in record.get("stale_jobs") or [] if isinstance(n, str)}
    by_name = {str(job["name"]): job for job in stale}
    overlap = record_jobs & set(by_name)
    if not overlap:
        return "successor"
    opened_at = record.get("opened_at")
    if not _usable_stamp(opened_at):
        return "unknown"
    opened_ms = float(opened_at) * 1000
    for name in overlap:
        next_ms = by_name[name].get("next_ms")
        if isinstance(next_ms, (int, float)) and next_ms <= opened_ms:
            return "same"
    try:
        names = {job["id"]: job.get("name") for job in cron_store.jobs()}
        runs = cron_store.runs()
    except cron_store.Unavailable:
        return "unknown"
    ran = set()
    for run in runs:
        name = names.get(str(run.get("job_id")))
        if name not in overlap:
            continue
        at = run.get("finished_ms") or run.get("started_ms")
        if isinstance(at, (int, float)) and at > opened_ms:
            ran.add(name)
    if ran and ran == overlap:
        return "successor"
    return "unknown"


def _drive_cron_pendings(state: Json, now: float, lane_healthy: bool = True,
                         still_stale: list[str] | None = None) -> tuple[list[Json], list[Json]]:
    """Retries the retired cron records in
    `cron_pending_recovery`, each on its own. The records still
    pending, and the ones this check settled."""
    records = _pending_list(state, "cron_pending_recovery")
    slot = state.get("cron_alarm")
    slot_jobs = {n for n in slot.get("stale_jobs") or [] if isinstance(n, str)} \
        if isinstance(slot, dict) else set()
    for record in records:
        if record.get("handoff_unresolved") or isinstance(record.get("rollback_issue"), Mapping):
            record_jobs = {n for n in record.get("stale_jobs") or [] if isinstance(n, str)}
            if isinstance(slot, dict) and isinstance(slot.get("issue"), int):
                # Preserve the rollback checker's filed
                # issue on the record while the slot
                # still stands: once the slot settles
                # and disappears, its issue number is
                # the only evidence that this outage
                # already has a notice, and releasing
                # the handoff without it would let the
                # record file a second one beside it.
                # The slot's settlement progress rides
                # along — its recovery comment, its
                # close attempt, its opening moment —
                # so adoption can tell a close still
                # owed from one the slot completed, and
                # a later incident's issue from this
                # one's. A completed close is stamped
                # when the slot settles (see
                # `_watch_crons`), after this drive.
                preserved = record.get("rollback_issue")
                record["rollback_issue"] = {
                    "number": slot["issue"],
                    "repo": slot.get("repo") if isinstance(slot.get("repo"), str) else _alarm_repo(slot),
                    **({"slot_opened_at": float(slot["opened_at"])}
                       if _usable_stamp(slot.get("opened_at")) else {}),
                    **({"recovery_commented": True} if slot.get("recovery_commented") else {}),
                    **({"recovery_comment_body": slot["recovery_comment_body"]}
                       if isinstance(slot.get("recovery_comment_body"), str) else {}),
                    **({"recovery_comment_attempted_at": float(slot["recovery_comment_attempted_at"])}
                       if _usable_stamp(slot.get("recovery_comment_attempted_at")) else {}),
                    **({"close_attempted_at": float(slot["close_attempted_at"])}
                       if _usable_stamp(slot.get("close_attempted_at")) else {}),
                    **({"closed": True}
                       if isinstance(preserved, Mapping) and preserved.get("closed") else {}),
                }
            if isinstance(slot, dict) and _cron_handoff(record, slot) == "successor":
                # The records now prove separate
                # incidents (a recovery recorded before
                # the slot opened, or disjoint jobs):
                # the slot's issue is the later
                # incident's and settles nothing here,
                # so the preserved evidence goes with
                # the handoff and this record files its
                # own notice.
                record.pop("handoff_unresolved", None)
                record.pop("rollback_issue", None)
            # Only evidence clears the handoff: the
            # slot alarm gone, or a recorded job list
            # disjoint from the record's. A standing
            # slot whose job list is missing proves
            # nothing about which incident it is, so
            # the record stays unresolved beside it.
            elif not isinstance(slot, dict) or (slot_jobs and not (record_jobs & slot_jobs)):
                # The slot alarm that made the handoff
                # unverifiable no longer stands: the
                # record's obligation is its own again
                # and settles on its own evidence. A
                # standing-but-disjoint slot is another
                # incident, so its preserved issue goes
                # with the handoff; a vanished slot's
                # issue stays for settlement to
                # reconcile before it files anything.
                record.pop("handoff_unresolved", None)
                if isinstance(slot, dict):
                    record.pop("rollback_issue", None)
    # A record with no recovery moment is an active
    # alarm restored beside a successor: it settles
    # only once its lane reports healthy, never while
    # the jobs are still stuck. A record whose handoff
    # to the standing slot alarm could not be verified
    # does not settle — filing its notice could open a
    # second one beside the slot's — until the slot
    # alarm is gone.
    settled = [r for r in records
               if not r.get("handoff_unresolved")
               and (r.get("recovered_at") is not None or lane_healthy)
               and _settle_cron_record(r, now, checkpoint=lambda: save(state),
                                       still_stale=still_stale)]
    done = {id(r) for r in settled}
    records[:] = [r for r in records if id(r) not in done]
    _mark_settled(state, settled, now)
    return records, settled


def _cron_alarm_stimulus(alarm: Json, stale: list[Json], rearmed: list[str],
                         rearm_errors: Mapping[str, str], caught: Mapping[str, Any], out: Json) -> None:
    """The cron alarm's initial stimulus, tracked on
    the alarm (`alarm_noted`) as the model lane's is:
    a stop after the notice checkpoint retries it
    under the saved ref, deduplicated there."""
    stimuli.add(
        "health", "alarm", alarm["ref"],
        f"health alarm: these cron jobs stopped running: {_stuck(stale)}."
        f" {_rearm_line(rearmed, rearm_errors, caught)} {_issue_line(alarm)}",
        payload={"stale_crons": out["stale_crons"], "rearmed": rearmed, "rearm_errors": rearm_errors,
                 "caught_up": out["caught_up"], "issue": _confirmed_issue(alarm)},
    )
    alarm["alarm_noted"] = True


def _watch_crons(state: Json, now: float, provider_back: bool = False) -> Json:
    """Finds and re-arms stuck cron jobs, and raises, keeps or clears their
    alarm. What goes on the check's line."""
    listing = stale_crons(now)
    listing_ok = listing is not None
    stale = listing or []
    rearmed, rearm_errors = rearm(stale)
    try:
        caught = _catch_up(rearmed, provider_back)
    except Exception as error:  # noqa: BLE001 - a failed catch-up never stops the watch
        caught = {"caught_up": [], "errors": {"catch-up": scrub(f"{type(error).__name__}: {error}")}}
    out: Json = {"stale_crons": [{"name": job["name"], "next_run": job["next_run"]} for job in stale],
                 "rearmed": rearmed, "caught_up": caught.get("caught_up") or [], "cron_alarm": None}
    if rearm_errors:
        out["rearm_errors"] = rearm_errors
    for key in ("pending", "deferred", "errors"):
        if caught.get(key):
            out[f"catch_up_{key}"] = caught[key]
    if not listing_ok:
        out["cron_listing_unavailable"] = True
    alarm = state.get("cron_alarm")
    if stale and alarm and not _is_pending_recovery(alarm):
        known_jobs = alarm.get("stale_jobs")
        continuity = _cron_continuity(alarm, stale) \
            if isinstance(known_jobs, list) and known_jobs else "same"
        if continuity == "successor":
            # A live alarm restored beside an empty slot
            # whose stuck jobs are gone — or whose jobs
            # ran since it opened and are stuck again:
            # the predecessor recovered while this
            # version was away (its slot survived a
            # rolled-back primary, or the older checker
            # saw the jobs healthy with the slot empty
            # and recorded no recovery), so it retires
            # as recovered work and the jobs stuck now
            # raise a fresh alarm below instead of
            # inheriting the predecessor's notice and
            # ref. Job-name overlap alone never adopts:
            # continuity is the evidence.
            alarm["recovered_at"] = now
            alarm["recovered_by"] = True
            alarm.pop("handoff_unresolved", None)
            _pending_list(state, "cron_pending_recovery").append(alarm)
            alarm = None
        elif continuity == "unknown":
            # Continuity cannot be verified: the alarm
            # stands and its stimulus still tells the
            # mind, but its notice filing stays
            # unresolved rather than opening a notice
            # that may duplicate a predecessor's.
            alarm["handoff_unresolved"] = True
        else:
            alarm.pop("handoff_unresolved", None)
    if stale and _is_pending_recovery(alarm):
        # The slot holds a previous incident whose
        # GitHub recovery is unfinished, and the jobs
        # are stuck again: retire that record to
        # `cron_pending_recovery`, where its notice
        # and close keep retrying on their own, and
        # let the new incident raise its own alarm —
        # its own ref, stimulus and notice — instead
        # of reusing the old record and overwriting
        # its unfiled notice.
        _pending_list(state, "cron_pending_recovery").append(alarm)
        alarm = None
    pending, settled = _drive_cron_pendings(
        state, now, lane_healthy=listing_ok and not stale,
        still_stale=[job["name"] for job in stale] if listing_ok else None)
    if stale and alarm:
        if not alarm.get("issue") and not alarm.get("handoff_unresolved"):
            # The stored first notice, verbatim: the
            # oldest stuck job recovering first must
            # not retitle the retry under the hand's
            # reconciliation. A legacy alarm with no
            # stored notice gets one built (and stored)
            # from the jobs stuck now.
            _open_issue(alarm, _stored_notice(alarm) or _cron_notice(alarm, stale, rearmed, rearm_errors, caught),
                        checkpoint=lambda: save(state))
        if not alarm.get("alarm_noted"):
            # As on the model lane: a stop after the
            # notice checkpoint but before the stimulus
            # leaves the raise untold; retry it under
            # the saved ref (deduplicated there).
            _cron_alarm_stimulus(alarm, stale, rearmed, rearm_errors, caught, out)
        out["cron_alarm"] = "open"
    elif stale:
        # A save that could not reach the sidecar
        # published this incident's live record in the
        # pending list instead of the slot: adopt it
        # back rather than raising a second alarm (a
        # second notice identity) for the same jobs.
        records = _pending_list(state, "cron_pending_recovery")
        adopted = None
        for record in list(records):
            if record.get("recovered_at") is not None \
                    or not isinstance(record.get("stale_jobs"), list) \
                    or not (set(record["stale_jobs"]) & {job["name"] for job in stale}):
                continue
            # Adoption needs incident continuity, not
            # job-name overlap: a predecessor whose
            # jobs ran since it opened (the older
            # checker saw them healthy with the slot
            # empty and recorded no recovery) retires
            # as recovered work, and the jobs stuck
            # now raise a fresh alarm below instead of
            # inheriting its notice and ref. An
            # unverifiable continuity adopts the
            # record with its filing unresolved.
            continuity = _cron_continuity(record, stale)
            if continuity == "successor":
                record["recovered_at"] = now
                record["recovered_by"] = True
                record.pop("handoff_unresolved", None)
                continue
            adopted = record
            if continuity == "unknown":
                adopted["handoff_unresolved"] = True
            else:
                adopted.pop("handoff_unresolved", None)
            break
        if adopted is not None:
            records.remove(adopted)
            alarm = adopted
            state["cron_alarm"] = alarm
            if not alarm.get("issue") and not alarm.get("handoff_unresolved"):
                _open_issue(alarm, _stored_notice(alarm) or _cron_notice(alarm, stale, rearmed, rearm_errors, caught),
                            checkpoint=lambda: save(state))
            if not alarm.get("alarm_noted"):
                _cron_alarm_stimulus(alarm, stale, rearmed, rearm_errors, caught, out)
            out["cron_alarm"] = "open"
        else:
            alarm = {"ref": f"cron:{int(now)}", "opened_at": now, "issue": None,
                     "stale_jobs": [job["name"] for job in stale]}
            roster_now = _cron_job_roster()
            if roster_now is not None:
                # The filing-time roster travels with
                # the record: identity verdicts fold
                # over it, so removing a job later
                # cannot turn its ambiguous notice
                # into another job's.
                alarm["cron_roster"] = sorted(roster_now)
                alarm["cron_roster_seen"] = sorted(roster_now)
            alarm["notice"] = _cron_notice(alarm, stale, rearmed, rearm_errors, caught)
            state["cron_alarm"] = alarm
            _open_issue(alarm, alarm["notice"], checkpoint=lambda: save(state))
            _cron_alarm_stimulus(alarm, stale, rearmed, rearm_errors, caught, out)
            out["cron_alarm"] = "raised"
    elif alarm:
        if not listing_ok and alarm.get("recovered_at") is None:
            # The listing could not be read, so no
            # recovery is confirmed: the alarm stands
            # (its notice is never filed-and-closed on
            # an unread scan). Records that already
            # carry a recovery moment settled above.
            out["cron_alarm"] = "open"
        elif _settle_cron_record(alarm, now, checkpoint=lambda: save(state),
                                 still_stale=[] if listing_ok else None):
            _mark_settled(state, [alarm], now)
            if isinstance(alarm.get("issue"), int):
                # The slot settled after this check's
                # pending drive preserved its issue:
                # stamp its confirmed settlement onto
                # that evidence, so the next check's
                # adoption settles a completed close
                # without a second comment or PATCH. A
                # close an operator's reopen superseded
                # completed nothing, and stamps no
                # completion.
                for record in _pending_list(state, "cron_pending_recovery"):
                    evidence = record.get("rollback_issue")
                    if isinstance(evidence, dict) and evidence.get("number") == alarm["issue"]:
                        if alarm.get("recovery_commented"):
                            evidence["recovery_commented"] = True
                        if isinstance(alarm.get("recovery_comment_body"), str):
                            evidence["recovery_comment_body"] = alarm["recovery_comment_body"]
                        if _usable_stamp(alarm.get("recovery_comment_attempted_at")):
                            evidence["recovery_comment_attempted_at"] = \
                                float(alarm["recovery_comment_attempted_at"])
                        if _usable_stamp(alarm.get("close_attempted_at")):
                            evidence["close_attempted_at"] = float(alarm["close_attempted_at"])
                        if alarm.get("close_superseded_by_retitle"):
                            # A close superseded by a
                            # retitle completed nothing:
                            # the retitle outcome itself
                            # is what the evidence
                            # preserves, so a pending
                            # record adopting it settles
                            # as retitled — never as a
                            # completed close a later
                            # check could report reopened
                            # when the new title still
                            # matches the cron family.
                            evidence["close_superseded_by_retitle"] = True
                            if alarm.get("already_closed_other_title"):
                                # The distinct disposition
                                # rides with it: the issue
                                # was already closed under
                                # another title before any
                                # close was sent, and the
                                # adopting record must say
                                # that — never that the
                                # issue was left open.
                                evidence["already_closed_other_title"] = True
                        elif not alarm.get("close_superseded_by_reopen"):
                            evidence["closed"] = True
            if alarm.get("legacy_no_payload"):
                out["legacy_notice_dropped"] = True
                out["cron_issue_error"] = alarm.get("issue_error")
            out["cron_alarm"] = "clear_pending" if pending else "cleared"
            alarm = None
        else:
            # The slot's close did not settle — its
            # recovery comment may have landed while
            # the PATCH failed. Stamp that partial
            # progress onto the preserved evidence
            # before the save demotes the slot, so
            # the record that retries the close
            # retries the PATCH alone and never
            # posts the comment a second time. No
            # completion is stamped: the close is
            # still owed.
            if isinstance(alarm.get("issue"), int):
                for record in _pending_list(state, "cron_pending_recovery"):
                    evidence = record.get("rollback_issue")
                    if isinstance(evidence, dict) and evidence.get("number") == alarm["issue"]:
                        if alarm.get("recovery_commented"):
                            evidence["recovery_commented"] = True
                        if isinstance(alarm.get("recovery_comment_body"), str):
                            evidence["recovery_comment_body"] = alarm["recovery_comment_body"]
                        if _usable_stamp(alarm.get("recovery_comment_attempted_at")):
                            evidence["recovery_comment_attempted_at"] = \
                                float(alarm["recovery_comment_attempted_at"])
                        if _usable_stamp(alarm.get("close_attempted_at")):
                            evidence["close_attempted_at"] = float(alarm["close_attempted_at"])
            out["issue_error"] = alarm.get("issue_error")
            out["cron_alarm"] = "clear_pending"
    elif pending or settled:
        out["cron_alarm"] = "clear_pending" if pending else "cleared"
    if pending:
        out["cron_pending_recovery"] = len(pending)
    state["cron_alarm"] = alarm
    if alarm:
        out.update(cron_issue=_confirmed_issue(alarm), cron_issue_error=alarm.get("issue_error"),
                   cron_issue_refusal=alarm.get("issue_refusal"))
    elif pending:
        out.update(cron_issue=_confirmed_issue(pending[0]), cron_issue_error=pending[0].get("issue_error"),
                   cron_issue_refusal=pending[0].get("issue_refusal"))
    return out


# --- playbook drafts the model provider failed ------------------------------------------------


def _at(line: Mapping[str, Any]) -> float | None:
    try:
        when = dt.datetime.fromisoformat(str(line["at"]).replace("Z", "+00:00"))
    except (KeyError, ValueError):
        return None
    return (when if when.tzinfo else when.replace(tzinfo=dt.timezone.utc)).timestamp()


def _answered(line: Mapping[str, Any]) -> bool:
    """Whether a run's line shows the model answered its draft."""
    return (line.get("ok") is True and "actions" in line) or str(line.get("error") or "").startswith(
        "the draft is not usable JSON")


def act_outage(now: float) -> Json:
    """The playbook runs the model provider failed since a draft was last
    answered, across every playbook: `runs` (one run's quick retries count
    once), `since` and `last` (when the first and the last failed), `by` (per
    playbook), `provider` and `error` (the last one's class and scrubbed
    error), and `answered_at` (the last answered draft, or None)."""
    events: list[tuple[float, str, Json]] = []
    for path in sorted((hand.state_dir() / "act").glob("*/runs.jsonl")):
        for line in _lines(path)[-500:]:
            at = _at(line)
            if at is not None and at >= now - ACT_LOOKBACK_SECS and (
                    line.get("failure") == "provider" or _answered(line)):
                events.append((at, path.parent.name, line))
    events.sort(key=lambda e: e[0])
    answered_at = next((at for at, _, line in reversed(events) if _answered(line)), None)
    lost = [(at, name, line) for at, name, line in events if answered_at is None or at > answered_at]
    runs, by, seen = 0, {}, {}
    for at, name, _ in lost:
        if name not in seen or at - seen[name] >= ACT_RETRY_SECS:
            runs += 1
            by[_named(name)] = by.get(_named(name), 0) + 1
        seen[name] = at
    out: Json = {"runs": runs, "answered_at": answered_at}
    if lost:
        last = lost[-1][2]
        out.update(since=lost[0][0], last=lost[-1][0], by=by, provider=_named(last.get("provider")),
                   error=scrub(str(last.get("stderr") or last.get("error") or "")))
    return out


def _setting_int(name: str, default: int) -> int:
    try:
        return max(1, int(hand.setting(name, str(default)) or default))
    except ValueError:
        return default


def _act_issue(outage: Mapping[str, Any]) -> Json:
    return {
        "repo": _repo(),
        "title": f"Teeny's playbook drafts fail on the model provider (since {_when(outage['since'])})",
        "body": (
            "The pinned health check (bin/health) reads the playbook runs (bin/act). The model provider failed"
            f" the draft of the last {outage['runs']} run(s) in a row, and no draft was answered between them.\n\n"
            f"- failing since: {_when(outage['since'])}\n"
            f"- by playbook: {_counts(outage['by'])}\n"
            f"- kind: {outage['provider']}\n"
            f"- last error: {outage['error']}\n\n"
            "Each of those runs lost its slot: no post, comment or note was made. Check the model provider's"
            " balance and key (bin/spine). The health probe's one-word question may still be answered: a draft"
            " is a much larger turn. Once a draft is answered again, a Moltbook post that lost its slot is made"
            " up once, within its window (`make_up_hours`, brain/cron.toml).\n\n"
            "This issue is closed by the same check when a draft is answered again."
        ),
    }


def _watch_act(state: Json, now: float) -> tuple[Json, Json]:
    """Raises, keeps or clears the alarm on playbook drafts the model
    provider failed. What goes on the check's line, and the outage."""
    outage = act_outage(now)
    alarm = state.get("act_alarm")
    # A recovery whose close could not be verified
    # is retained work, held apart from the active
    # alarm: the record carries its own recovery
    # moment and closing words, so its close is
    # retried from that saved recovery on every
    # check — never gated on the answered draft
    # still standing in the rolling log window,
    # and never occupying the alarm slot a new
    # outage needs for its own ref, issue and
    # notification state.
    # Pending recoveries are keyed by incident
    # ref: a later outage's failed close never
    # overwrites an earlier incident's retained
    # recovery, and each record retires on its
    # own settlement. A pre-keying single record
    # migrates under its own ref.
    recoveries: Json = {}
    stored = state.get("act_recovery")
    if isinstance(stored, dict) and stored.get("ref"):
        recoveries[str(stored["ref"])] = stored
    elif isinstance(stored, dict):
        recoveries = {str(k): v for k, v in stored.items() if isinstance(v, dict)}
    if isinstance(alarm, dict) and str(alarm.get("ref")) in recoveries:
        # The written form mirrors a retained
        # recovery into the free alarm slot for
        # the older checker (see save): beside
        # its recovery record the slot copy is
        # that mirror, not a standing alarm, and
        # the recovery record governs the close.
        alarm = None
    recovery_closed: Json | None = None
    for ref in sorted(recoveries):
        recovery = recoveries[ref]
        state["act_recovery"] = recoveries
        closed = _close_issue(recovery, str(recovery.get("close_note") or
                                            "A playbook draft was answered again. Closing."),
                              checkpoint=lambda: save(state))
        if closed.get("issue_error") and not (closed.get("retitled") and not closed.get("undo_owed") and not closed.get("cache_pending")) and not closed.get("reopened"):
            recovery["issue_error"] = closed["issue_error"]
        else:
            recovery_closed = closed or {"closed": True}
            recoveries.pop(ref, None)
    state["act_recovery"] = recoveries or None
    runs = outage["runs"]
    due = runs >= _setting_int("ACT_ALARM_RUNS", ACT_ALARM_RUNS) or (
        runs >= 2 and outage["last"] - outage["since"] >= 60 * _setting_int("ACT_ALARM_MINUTES", ACT_ALARM_MINUTES))
    out: Json = {"act_outage": None, "act_alarm": None}
    if runs:
        out["act_outage"] = {"runs": runs, "since": _iso(int(outage["since"] * 1000)), "by": outage["by"],
                             "provider": outage["provider"]}
    if alarm and runs == 0 and outage["answered_at"] is not None:
        down = f"from {_when(alarm['since'])} to {_when(outage['answered_at'])}"
        note = f"A playbook draft was answered again. The drafts failed {down}. Closing."
        # The recovery transition is checkpointed
        # before any GitHub write: the incident moves
        # to its retained recovery record and the
        # alarm slot frees in the saved state first,
        # so a stop during the close leaves the
        # predecessor retrying from its recovery
        # record while a successor outage raises its
        # own alarm — never a predecessor stranded in
        # the slot with its close half-sent and the
        # successor unraised. The recovery stimulus
        # rides the same checkpoint (`recovered` on
        # the record), so it is told once.
        record = {**alarm, "recovered_at": outage["answered_at"], "close_note": note,
                  "pending": True}
        if not record.get("recovered"):
            stimuli.add("health", "recovered", record["ref"],
                        f"health: your playbook drafts are answered again. the model provider failed them {down}.",
                        payload={"since": record["since"], "recovered_at": now, "issue": _confirmed_issue(record)})
            record["recovered"] = True
        recoveries[str(record.get("ref"))] = record
        state["act_recovery"] = recoveries
        state["act_alarm"] = None
        alarm = None
        save(state)
        closed = _close_issue(record, note, checkpoint=lambda: save(state))
        out.update(closed)
        if closed.get("issue_error") and not (closed.get("retitled") and not closed.get("undo_owed") and not closed.get("cache_pending")) and not closed.get("reopened"):
            # The close could not be verified or
            # confirmed: the retained record keeps
            # the error and retries this close on
            # later checks, while the alarm slot
            # stays free for a new outage's own
            # alarm (its own ref, issue and
            # notification state).
            record["issue_error"] = closed["issue_error"]
            out["act_alarm"] = "closing"
        else:
            recoveries.pop(str(record.get("ref")), None)
            state["act_recovery"] = recoveries or None
            # A predecessor recovery still standing
            # keeps the lane closing: this record's
            # settled close does not finish the
            # lane's recovery work while another
            # record retries its own.
            out["act_alarm"] = "closing" if recoveries else "cleared"
        save(state)
    elif alarm:
        if not alarm.get("issue") and runs:
            _open_issue(alarm, _act_issue(outage))
        out["act_alarm"] = "open"
    elif due and not state.get("failures"):
        alarm = {"ref": f"act:{int(outage['since'])}", "opened_at": now, "since": outage["since"], "issue": None}
        _open_issue(alarm, _act_issue(outage))
        stimuli.add(
            "health", "alarm", alarm["ref"],
            f"health alarm: the model provider failed the draft of your last {runs} playbook run(s) in a row,"
            f" since {_when(outage['since'])} ({_counts(outage['by'])}; {outage['provider']}). those slots made"
            f" nothing. last error: {outage['error']}. {_issue_line(alarm)}",
            payload={"runs": runs, "since": outage["since"], "by": outage["by"], "provider": outage["provider"],
                     "issue": _confirmed_issue(alarm)},
        )
        out["act_alarm"] = "raised"
    state["act_alarm"] = alarm
    if recovery_closed is not None:
        # A retained recovery settled this check:
        # report its disposition. With no successor
        # alarm it is this lane's outcome; beside
        # one it rides separately, never overwriting
        # the successor's status. While another
        # recovery still stands pending the lane is
        # closing, never cleared: one settled close
        # does not finish the lane's recovery work.
        if recoveries and not alarm:
            out["act_alarm"] = "closing"
            out["act_recovery_closed"] = recovery_closed
        elif recoveries:
            # A successor alarm stands: its status is
            # the lane's, and the settled recovery
            # rides separately instead of overwriting
            # the successor's raised/open status with
            # the recovery's closing one.
            out["act_recovery_closed"] = recovery_closed
        elif not alarm and out["act_alarm"] is None:
            out["act_alarm"] = "cleared"
            if recovery_closed.get("retitled") or recovery_closed.get("reopened"):
                out.update(recovery_closed)
        else:
            out["act_recovery_closed"] = recovery_closed
    shown = alarm if alarm else (next(iter(recoveries.values())) if recoveries else None)
    if isinstance(shown, dict):
        out.update(act_issue=_confirmed_issue(shown), act_issue_error=shown.get("issue_error"))
        if not alarm and out["act_alarm"] is None:
            out["act_alarm"] = "closing"
    return out, outage


# --- memory: CortexDB's embeddings ---------------------------------------------------------------


def _cortex_url() -> str | None:
    try:
        env = hand._parse_env_file((hand.secrets_dir() / "spine.env").read_text(encoding="utf-8"))
    except OSError:
        return None
    return (env.get("CORTEX_API_URL") or "").strip().rstrip("/") or None


def memory_status(now: float) -> Json | None:
    """What CortexDB says of its embedding provider (`/v1/admin/ready`):
    `ok`, `degraded` (a failure, but a success within MEMORY_OUTAGE_SECS),
    `down` (no success in that long) or `unreachable`. None without
    CortexDB configured."""
    import urllib.error
    import urllib.request

    url = _cortex_url()
    if not url:
        return None
    try:
        with urllib.request.urlopen(f"{url}/v1/admin/ready", timeout=MEMORY_TIMEOUT) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        # Anything but the expected objects is a malformed answer, read here, not after the handler.
        if not isinstance(body, dict):
            raise ValueError("the readiness answer is not an object")
        checks = body.get("checks")
        embeddings = (checks.get("embeddings") if isinstance(checks, dict) else None) or {}
        if not isinstance(embeddings, dict):
            raise ValueError("checks.embeddings is not an object")
    except (OSError, ValueError, urllib.error.URLError, AttributeError) as exc:
        return {"embeddings": "unreachable", "error": scrub(str(exc))}
    last_ok_ms = embeddings.get("last_success_ms")
    last_ok = last_ok_ms / 1000 if isinstance(last_ok_ms, (int, float)) and last_ok_ms > 0 else None
    out: Json = {"fail_count": embeddings.get("fail_count"),
                 "last_embed_ok": _iso(int(last_ok * 1000)) if last_ok else None}
    if embeddings.get("ok") is True:
        out["embeddings"] = "ok"
    elif last_ok is not None and now - last_ok < MEMORY_OUTAGE_SECS:
        out["embeddings"] = "degraded"
    else:
        out["embeddings"] = "down"
        out["error"] = scrub(str(embeddings.get("last_error") or ""))
    return out


def _memory_issue(alarm: Mapping[str, Any], status: Mapping[str, Any]) -> Json:
    return {
        "repo": _repo(),
        "title": f"Teeny's memory has no embeddings (since {_when(alarm['since'])})",
        "body": (
            "The pinned health check (bin/health) reads CortexDB's /v1/admin/ready every 15 minutes. Its"
            f" embedding provider has not answered for {MEMORY_OUTAGE_SECS // 60} minutes or more,"
            f" {alarm['checks']} checks in a row.\n\n"
            f"- failing since: {_when(alarm['since'])}\n"
            f"- state: {status.get('embeddings')}\n"
            f"- last embedding that worked: {status.get('last_embed_ok') or 'unknown'}\n"
            f"- last error: {status.get('error') or 'none given'}\n\n"
            "Until it answers, what Teeny learns is not indexed and recall before each turn comes back late"
            " or empty. The embedding model is pinned on the first memory (deploy/compose.yaml), so the fix is"
            " the provider: its balance, or another seller of the same model. Changing the model means"
            " re-embedding everything stored.\n\n"
            "This issue is closed by the same check when an embedding works again."
        ),
    }


def _watch_memory(state: Json, now: float) -> Json:
    """Raises, keeps or clears the alarm on CortexDB's embeddings."""
    status = memory_status(now)
    alarm = state.get("memory_alarm")
    out: Json = {"memory": None, "memory_alarm": None}
    # A recovery whose close could not be verified
    # is retained work, held apart from the active
    # alarm (as in _watch_act): the record carries
    # its own recovery moment and closing words, so
    # its close is retried from that saved recovery
    # on every check — never occupying the alarm
    # slot a new outage needs for its own ref, issue
    # and notification state. Pending recoveries are
    # keyed by incident ref, and a slot alarm an
    # older save left already told recovered is
    # that same retained work: it moves to its
    # record here instead of standing in the slot
    # as a live alarm.
    recoveries: Json = {}
    stored = state.get("memory_recovery")
    if isinstance(stored, dict) and stored.get("ref"):
        recoveries[str(stored["ref"])] = stored
    elif isinstance(stored, dict):
        recoveries = {str(k): v for k, v in stored.items() if isinstance(v, dict)}
    if isinstance(alarm, dict) and alarm.get("recovered"):
        record = {**alarm, "recovered_at": alarm.get("recovered_at") or now,
                  "close_note": alarm.get("close_note") or "An embedding worked again. Closing.",
                  "pending": True}
        recoveries[str(record.get("ref"))] = record
        alarm = None
        state["memory_alarm"] = None
    recovery_closed: Json | None = None
    for ref in sorted(recoveries):
        recovery = recoveries[ref]
        state["memory_recovery"] = recoveries
        closed = _close_issue(recovery, str(recovery.get("close_note") or
                                            "An embedding worked again. Closing."),
                              checkpoint=lambda: save(state))
        if closed.get("issue_error") and not (closed.get("retitled") and not closed.get("undo_owed") and not closed.get("cache_pending")) and not closed.get("reopened"):
            recovery["issue_error"] = closed["issue_error"]
        else:
            recovery_closed = closed or {"closed": True}
            recoveries.pop(ref, None)
    state["memory_recovery"] = recoveries or None
    if status is None:
        if alarm:
            state["memory_alarm"] = None
            alarm = None
        if recoveries:
            out["memory_alarm"] = "closing"
        elif recovery_closed is not None:
            out["memory_alarm"] = "cleared"
            if recovery_closed.get("retitled") or recovery_closed.get("reopened"):
                out.update(recovery_closed)
        shown = next(iter(recoveries.values())) if recoveries else None
        if isinstance(shown, dict):
            out.update(memory_issue=_confirmed_issue(shown), memory_issue_error=shown.get("issue_error"))
        return out
    fails = status.pop("fail_count", None)
    before = state.get("memory_fail_count")
    if isinstance(fails, int):
        status["embed_failures"] = max(0, fails - before) if isinstance(before, int) and fails >= before else None
        state["memory_fail_count"] = fails
    out["memory"] = status
    bad = status["embeddings"] in ("down", "unreachable")
    if not bad:
        state["memory_down"] = 0
        state["memory_down_since"] = None
        if alarm:
            down = f"from {_when(alarm['since'])} to {_when(now)}"
            note = f"An embedding worked again. Memory had none {down}. Closing."
            # The recovery transition is checkpointed
            # before any GitHub write: the incident
            # moves to its retained recovery record
            # and the alarm slot frees in the saved
            # state first, so a stop (or a failed
            # first-close read) during the close
            # leaves the predecessor retrying from its
            # recovery record while a successor outage
            # raises its own alarm. The recovery is
            # told once, under the record's
            # `recovered` flag on the same checkpoint.
            record = {**alarm, "recovered_at": now, "close_note": note, "pending": True}
            if not record.get("recovered"):
                stimuli.add("health", "recovered", record["ref"],
                            f"health: your memory embeds again; recall works. it had no embeddings {down}.",
                            payload={"since": record["since"], "recovered_at": now, "issue": _confirmed_issue(record)})
                record["recovered"] = True
            recoveries[str(record.get("ref"))] = record
            state["memory_recovery"] = recoveries
            state["memory_alarm"] = None
            alarm = None
            save(state)
            closed = _close_issue(record, note, checkpoint=lambda: save(state))
            out.update(closed)
            if closed.get("issue_error") and not (closed.get("retitled") and not closed.get("undo_owed") and not closed.get("cache_pending")) and not closed.get("reopened"):
                record["issue_error"] = closed["issue_error"]
                out["memory_alarm"] = "closing"
            else:
                recoveries.pop(str(record.get("ref")), None)
                state["memory_recovery"] = recoveries or None
                # A predecessor recovery still standing
                # keeps the lane closing: this record's
                # settled close does not finish the
                # lane's recovery work while another
                # record retries its own.
                out["memory_alarm"] = "closing" if recoveries else "cleared"
            save(state)
        elif recoveries:
            out["memory_alarm"] = "closing"
        elif recovery_closed is not None:
            out["memory_alarm"] = "cleared"
            if recovery_closed.get("retitled") or recovery_closed.get("reopened"):
                out.update(recovery_closed)
        state["memory_alarm"] = None
        shown = next(iter(recoveries.values())) if recoveries else None
        if isinstance(shown, dict):
            out.update(memory_issue=_confirmed_issue(shown), memory_issue_error=shown.get("issue_error"))
        return out
    state["memory_down"] = int(state.get("memory_down") or 0) + 1
    state["memory_down_since"] = state.get("memory_down_since") or now
    if alarm:
        alarm["checks"] = state["memory_down"]
        if not alarm.get("issue"):
            _open_issue(alarm, _memory_issue(alarm, status))
        out["memory_alarm"] = "open"
    elif state["memory_down"] >= MEMORY_FAILURES_TO_ALARM:
        since = state["memory_down_since"]
        alarm = {"ref": f"memory:{int(since)}", "opened_at": now, "since": since, "issue": None,
                 "checks": state["memory_down"]}
        _open_issue(alarm, _memory_issue(alarm, status))
        stimuli.add(
            "health", "alarm", alarm["ref"],
            f"health alarm: your memory has had no embeddings since {_when(since)} ({state['memory_down']} checks"
            f" in a row; cortexdb says {status['embeddings']}). what you learn is not indexed and recall before"
            f" each turn comes back late or empty, so lean on MEMORY.md and say so rather than guess."
            f" {_issue_line(alarm)}",
            payload={"since": since, "embeddings": status["embeddings"], "issue": _confirmed_issue(alarm)},
        )
        out["memory_alarm"] = "raised"
    state["memory_alarm"] = alarm
    if recovery_closed is not None:
        # A retained recovery settled this check:
        # beside a successor alarm its outcome rides
        # separately, never overwriting the
        # successor's status; with no successor it
        # is the lane's outcome while the new outage
        # still counts toward its threshold.
        if alarm:
            out["memory_recovery_closed"] = recovery_closed
        elif recoveries:
            out["memory_alarm"] = "closing"
            out["memory_recovery_closed"] = recovery_closed
        else:
            out["memory_alarm"] = "cleared"
            if recovery_closed.get("retitled") or recovery_closed.get("reopened"):
                out.update(recovery_closed)
    elif recoveries and not alarm:
        out["memory_alarm"] = "closing"
    shown = alarm if alarm else (next(iter(recoveries.values())) if recoveries else None)
    if isinstance(shown, dict):
        out.update(memory_issue=_confirmed_issue(shown), memory_issue_error=shown.get("issue_error"))
    return out


# --- playbooks that fail for their own reasons ---------------------------------------------------


def _error_class(line: Mapping[str, Any]) -> str:
    """What kind of failure a run's line records, in bin/act's own words:
    its `error` up to the first colon (after which it quotes a parse error
    or a hand's output), scrubbed, and only when it reads as a plain name.
    Never `stderr`, `stdout` or `answer`: those can carry a stranger's text."""
    head = scrub(str(line.get("error") or "").split(":", 1)[0])
    return _named(head) if head else "unknown"


def _playbook_runs(now: float) -> dict[str, Json]:
    """Per playbook, the failed runs at the end of its log: `runs` (one run's
    quick retries count once; 0 when it ended in an ok run or has no failure
    of its own), `since` and `last` (when the first and the latest failed),
    `error` (the latest one's class), `ok_at` (the ok run that ended
    them, or None) and `recent` (whether any run inside PLAYBOOK_LOOKBACK_SECS
    failed, of any kind). Runs older than that are ignored. A skip is no run. A provider failure ends the count and
    is not an ok: it is the act alarm's, and says nothing of the playbook."""
    out: dict[str, Json] = {}
    for path in sorted((hand.state_dir() / "act").glob("*/runs.jsonl")):
        timed = [(at, line) for line in _lines(path)[-PLAYBOOK_LOG_LINES:]
                 if (at := _at(line)) is not None and at >= now - PLAYBOOK_LOOKBACK_SECS]
        timed.sort(key=lambda e: e[0])
        found: Json = {"runs": 0, "ok_at": None, "recent": any(line.get("ok") is False for _, line in timed)}
        newer = None
        for at, line in reversed(timed):
            if line.get("ok") is True:
                if "skipped" in line:
                    continue
                found["ok_at"] = at
                break
            if line.get("ok") is not False or line.get("failure") == "provider":
                break
            if newer is None:
                found.update(last=at, error=_error_class(line))
            if newer is None or newer - at >= ACT_RETRY_SECS:
                found["runs"] += 1
            found["since"] = newer = at
        out[_named(path.parent.name)] = found
    return out


def playbook_failures(now: float) -> dict[str, Json]:
    """The playbooks whose latest runs failed for a reason that is not the
    model provider's: `{playbook: {runs, since, last, error}}`, `error`
    the class of the last failure (`_error_class`)."""
    return {book: {k: v for k, v in found.items() if k != "ok_at"}
            for book, found in _playbook_runs(now).items() if found["runs"]}


def _playbook_issue(book: str, found: Mapping[str, Any]) -> Json:
    return {
        "repo": _repo(),
        "title": f"Teeny's playbook {book} has failed {found['runs']} runs in a row (since {_when(found['since'])})",
        "body": (
            f"The pinned health check (bin/health) reads the playbook runs (bin/act). The last {found['runs']}"
            f" run(s) of the {book} playbook in a row failed, and the model provider was not the cause:"
            " its drafts were not refused for money or a key.\n\n"
            f"- failing since: {_when(found['since'])}\n"
            f"- last failure: {_when(found['last'])}\n"
            f"- kind of error: {found['error']}\n\n"
            f"Each of those runs lost its slot: nothing {book} makes was made. Read the last lines of"
            f" state/act/{book}/runs.jsonl for the whole error, and the playbook's inputs and prompt. A message"
            " the core's prompt screen holds, an input that fails, or a draft that is not JSON look like this.\n\n"
            "This issue is closed by the same check when the playbook has an ok run again."
        ),
    }


def _watch_playbooks(state: Json, now: float) -> Json:
    """Raises, keeps or clears the alarm of each playbook that fails runs in
    a row for its own reasons. What goes on the check's line, `{playbook:
    "raised"|"open"|"cleared"}`, or None."""
    found = _playbook_runs(now)
    threshold = _setting_int("PLAYBOOK_ALARM_RUNS", PLAYBOOK_ALARM_RUNS)
    alarms: Json = dict(state.get("playbook_alarm") or {})
    # Retained recovery work, apart from the active
    # alarms (as in _watch_act): a playbook whose
    # recovery close could not be verified keeps
    # its close in its own record — recovery
    # moment and closing words persisted — retried
    # every check, while the alarm slot stays free
    # for a new run of failures to raise its own
    # alarm with its own ref, issue and
    # notification state.
    recoveries: Json = {}
    for _book, _value in dict(state.get("playbook_recovery") or {}).items():
        if isinstance(_value, dict) and _value.get("ref"):
            recoveries[_book] = {str(_value["ref"]): _value}
        elif isinstance(_value, dict):
            recoveries[_book] = {str(k): v for k, v in _value.items() if isinstance(v, dict)}
    for _book in list(alarms):
        _alarm = alarms.get(_book)
        if isinstance(_alarm, dict) and str(_alarm.get("ref")) in (recoveries.get(_book) or {}):
            # The written form mirrors a retained
            # recovery into the free alarm slot for
            # the older checker (see save): beside
            # its recovery record the slot copy is
            # that mirror, not a standing alarm,
            # and the recovery record governs.
            alarms.pop(_book)
    out: dict[str, str] = {}
    problems: list[str] = []
    for book in sorted(set(alarms) | set(recoveries) | {b for b, f in found.items() if f["runs"] >= threshold}):
        settled = False
        for _ref in sorted(recoveries.get(book) or {}):
            recovery = recoveries[book][_ref]
            state["playbook_recovery"] = recoveries
            closed = _close_issue(recovery, str(recovery.get("close_note") or
                                                f"The {book} playbook had an ok run again. Closing."),
                                  checkpoint=lambda: save(state))
            if closed.get("issue_error") and not (closed.get("retitled") and not closed.get("undo_owed") and not closed.get("cache_pending")) and not closed.get("reopened"):
                recovery["issue_error"] = closed["issue_error"]
                out[book] = "closing"
                problems += [f"{book}: {closed['issue_error']}"]
            else:
                recoveries[book].pop(_ref, None)
                settled = True
                if closed:
                    problems += [f"{book}: {closed['issue_error']}"]
                if recoveries.get(book):
                    # One settled predecessor does not
                    # clear the playbook while another
                    # recovery still retries its close.
                    out[book] = "closing"
        if recoveries.get(book) == {}:
            recoveries.pop(book, None)
        # The lane's status is settled only once
        # every retained close has run: a record
        # that kept the lane closing, followed by
        # the last settle, leaves nothing closing.
        if recoveries.get(book):
            out[book] = "closing"
        elif out.get(book) == "closing" or settled:
            # A retained close that settled this
            # check cleared the lane even when it
            # was the only one: reporting nothing
            # would read as a lane that never
            # alarmed. A standing alarm below still
            # overwrites this with its own status.
            out[book] = "cleared"
        now_found, alarm = found.get(book) or {"runs": 0, "ok_at": None, "recent": False}, alarms.get(book)
        if alarm and not now_found["runs"] and (now_found["ok_at"] is not None or not now_found["recent"]):
            if now_found["ok_at"] is not None:
                down = f"from {_when(alarm['since'])} to {_when(now_found['ok_at'])}"
                note, said = (f"The {book} playbook had an ok run again. Its runs failed {down}. Closing.",
                              f"health: your {book} playbook runs again. its runs failed {down}.")
            else:
                days = PLAYBOOK_LOOKBACK_SECS // 86400
                note = (f"The {book} playbook has had no failed run for {days} days (it may have been retired or"
                        f" unscheduled). Its runs failed since {_when(alarm['since'])}. Closing.")
                said = (f"health: your {book} playbook has had no failed run for {days} days. its runs failed"
                        f" since {_when(alarm['since'])}. closing the alarm.")
            # As in _watch_act: the recovery
            # transition is checkpointed before any
            # GitHub write — the incident moves to
            # the playbook's retained recovery record
            # (recovery moment and closing words
            # persisted, recovery stimulus told once
            # under its `recovered` flag) and the
            # alarm slot clears in the saved state —
            # so a stop during the close leaves the
            # predecessor retrying from its record
            # while a new run of failures raises its
            # own alarm instead of reusing this one's
            # ref and suppressed recovery stimulus.
            record = {**alarm,
                      "recovered_at": now_found["ok_at"] if now_found["ok_at"] is not None else now,
                      "close_note": note, "pending": True}
            if not record.get("recovered"):
                stimuli.add("health", "recovered", record["ref"], said,
                            payload={"playbook": book, "since": record["since"], "recovered_at": now,
                                     "issue": _confirmed_issue(record)})
                record["recovered"] = True
            recoveries.setdefault(book, {})[str(record.get("ref"))] = record
            alarms.pop(book, None)
            state["playbook_alarm"] = alarms
            state["playbook_recovery"] = recoveries
            save(state)
            closed = _close_issue(record, note, checkpoint=lambda: save(state))
            if closed.get("issue_error") and not (closed.get("retitled") and not closed.get("undo_owed") and not closed.get("cache_pending")) and not closed.get("reopened"):
                record["issue_error"] = closed["issue_error"]
                out[book] = "closing"
                problems += [f"{book}: {closed['issue_error']}"]
            else:
                recoveries[book].pop(str(record.get("ref")), None)
                if recoveries.get(book) == {}:
                    recoveries.pop(book, None)
                # As in the act lane: a predecessor
                # recovery still standing keeps this
                # playbook closing, never cleared.
                out[book] = "closing" if recoveries.get(book) else "cleared"
                problems += [f"{book}: {closed['issue_error']}"] if closed else []
            state["playbook_alarm"] = alarms
            state["playbook_recovery"] = recoveries
            save(state)
        elif alarm:
            if not alarm.get("issue") and now_found["runs"]:
                _open_issue(alarm, _playbook_issue(book, now_found))
            problems += [f"{book}: {alarm['issue_error']}"] if alarm.get("issue_error") else []
            out[book] = "open"
        elif not state.get("failures"):
            alarm = alarms[book] = {"ref": f"playbook:{book}:{int(now_found['since'])}", "opened_at": now,
                                    "since": now_found["since"], "issue": None}
            _open_issue(alarm, _playbook_issue(book, now_found))
            stimuli.add(
                "health", "alarm", alarm["ref"],
                f"health alarm: your {book} playbook failed its last {now_found['runs']} run(s) in a row, since"
                f" {_when(now_found['since'])}, and the model provider was not the cause. those slots made"
                f" nothing. kind of error: {now_found['error']}. {_issue_line(alarm)}",
                payload={"playbook": book, "runs": now_found["runs"], "since": now_found["since"],
                         "error": now_found["error"], "issue": _confirmed_issue(alarm)},
            )
            problems += [f"{book}: {alarm['issue_error']}"] if alarm.get("issue_error") else []
            out[book] = "raised"
    state["playbook_alarm"] = alarms
    state["playbook_recovery"] = recoveries
    return {"playbook_alarm": out or None, "playbook_issue_error": "; ".join(problems) or None}


# --- yesterday, as one stimulus (docs/roadmap.md, A4) ------------------------------------------

#: A name that may go into the stimulus as it is: a job, playbook, check or
#: category name Teeny's own code chose. Anything else is counted as "other".
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._:/()=,-]{0,79}")


def _named(name: Any) -> str:
    return name if isinstance(name, str) and _NAME.fullmatch(name) else "other"


def _stamp(at: float) -> str:
    return dt.datetime.fromtimestamp(at, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")


def _in(line: Mapping[str, Any], since: float, until: float) -> bool:
    """Whether a runs.jsonl line's `at` (ISO, UTC) falls in [since, until)."""
    at = line.get("at")
    if not isinstance(at, str):
        return False
    try:
        when = dt.datetime.fromisoformat(at.replace("Z", "+00:00"))
    except ValueError:
        return False
    if when.tzinfo is None:
        when = when.replace(tzinfo=dt.timezone.utc)
    return since <= when.timestamp() < until


def _lines(path: Path) -> list[Json]:
    try:
        raw = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out = []
    for line in raw:
        try:
            value = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if isinstance(value, dict):
            out.append(value)
    return out


def act_failures(since: float, until: float) -> dict[str, int]:
    """Playbook runs (state/act/<name>/runs.jsonl, bin/act) that failed in
    [since, until), by playbook."""
    out: dict[str, int] = {}
    for path in sorted((hand.state_dir() / "act").glob("*/runs.jsonl")):
        n = sum(1 for line in _lines(path) if line.get("ok") is False and _in(line, since, until))
        if n:
            out[_named(path.parent.name)] = out.get(_named(path.parent.name), 0) + n
    return out


def failed_beats(since: float, until: float) -> int:
    """Beats of the mind (state/tick/runs.jsonl) that failed in [since, until)."""
    return sum(1 for line in _lines(hand.state_dir() / "tick" / "runs.jsonl")
               if line.get("kind") == "failed" and _in(line, since, until))


def doctor_checks() -> dict[str, list[str]]:
    """The last doctor report's checks that are not ok, by status (`fail`,
    `warn`): their names only, never their detail."""
    try:
        report = json.loads((hand.state_dir() / "doctor.json").read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return {}
    out: dict[str, list[str]] = {}
    for c in report.get("checks", []) if isinstance(report, dict) else []:
        if isinstance(c, dict) and c.get("status") not in ("ok", None):
            out.setdefault(_named(c.get("status")), []).append(_named(c.get("check")))
    return out


def holds_by_category(since: float, until: float) -> dict[str, int]:
    """Guard holds made in [since, until), as `<direction> <category>`: never
    their text or reason."""
    try:
        conn = hand.db()
        try:
            rows = conn.execute(
                "SELECT direction, category, count(*) FROM guard_holds WHERE at >= ? AND at < ?"
                " GROUP BY direction, category ORDER BY direction, category",
                (_stamp(since), _stamp(until)),
            ).fetchall()
        finally:
            conn.close()
    except sqlite3.OperationalError:  # no holds table yet
        return {}
    out: dict[str, int] = {}
    for direction, category, n in rows:
        key = f"{_named(direction)} {_named(category)}"
        out[key] = out.get(key, 0) + int(n)
    return out


def model_cost() -> Json | None:
    """What the model cost over the last day, from the core's cost report
    (as hands/wallet costs reads it); None when the core could not say.
    With `unpriced_calls`, calls the core has no price for, `usd` is a floor."""
    try:
        report = hand.core("cost_report", {"days": 1}, timeout=PROBE_TIMEOUT)
    except Exception:  # noqa: BLE001 - a cost the core cannot give is left out, not fatal
        return None
    totals = report.get("totals") if isinstance(report, Mapping) else None
    if not isinstance(totals, Mapping):
        return None
    try:
        unpriced = int(totals.get("unpriced_calls") or 0)
        return {"usd": round(float(totals.get("cost_usd") or 0.0), 4), "calls": int(totals.get("calls") or 0),
                **({"unpriced_calls": unpriced} if unpriced else {})}
    except (TypeError, ValueError):
        return None


def _counts(counts: Mapping[str, int]) -> str:
    return ", ".join(f"{name} {n}" for name, n in counts.items()) or "none"


def daily() -> Json:
    """Yesterday (UTC) as one `health · daily` stimulus, once per day."""
    with hand.lock("health"):
        until = hand.day_start()
        since = until - 86400
        day = dt.datetime.fromtimestamp(since, dt.timezone.utc).strftime("%Y-%m-%d")
        cost = model_cost()
        crons = cron_errors(since, until)
        acts = act_failures(since, until)
        beats = failed_beats(since, until)
        doctor = doctor_checks()
        holds = holds_by_category(since, until)
        trouble = bool(crons or acts or beats or doctor.get("fail") or holds)
        spent = (f"the model cost ${cost['usd']:.2f} over {cost['calls']} call(s)" if cost
                 else "what the model cost is unknown (the core did not say)")
        if cost and cost.get("unpriced_calls"):
            spent = (f"the model cost at least ${cost['usd']:.2f}; {cost['unpriced_calls']} of {cost['calls']} calls unpriced,"
                     " so the real cost is not known")
        doctor_line = "; ".join(f"{status}: {', '.join(names)}" for status, names in doctor.items()) or "all ok"
        text = (
            f"health, yesterday ({day} UTC): {spent}. failed cron runs: {_counts(crons)}."
            f" failed playbook runs: {_counts(acts)}. failed beats of your mind: {beats}."
            f" the doctor: {doctor_line}. guard holds: {_counts(holds)}."
            " these are counts and names only, never what was held or said."
        )
        if trouble:
            text += " if one of these is yours to look into, it is in your own logs and ledgers."
        payload = {"day": day, "cost": cost, "cron_errors": crons, "act_failures": acts, "failed_beats": beats,
                   "doctor": doctor, "holds": holds, "trouble": trouble}
        added = stimuli.add("health", "daily", f"daily:{day}", text, payload=payload)
        return {"ok": True, "daily": day, "added": added, **payload}


# --- the check ------------------------------------------------------------------------------------


def _rescreen() -> Json:
    """The re-screen's counts; a re-screen that broke is reported, and the
    health check still answers."""
    try:
        return {"rescreen": rescreen.run()}
    except Exception as error:  # noqa: BLE001 - the watcher must not fall over its own errand
        return {"rescreen": None, "rescreen_error": scrub(f"{type(error).__name__}: {error}")}


# --- the fallback route (docs/roadmap.md, A18) ----------------------------------------------

#: Failed probes in a row after which the core is switched to the fallback model.
FAILURES_TO_FALLBACK = 2
#: Where a switch is noted for the night's diary page (bin/lib/reflect.py).
NOTES = "diary-notes.jsonl"
#: The workloads bin/spine points at the model, every one of them.
_PROVIDERS = ("chat_provider", "reasoning_provider", "agentic_provider", "coding_provider", "vision_provider",
              "memory_provider")


def routes() -> tuple[str | None, str | None, str | None]:
    """(the main model, the fallback model, the fallback's context window),
    from secrets/spine.env as bin/spine reads it: SPINE_MODEL, and
    SPINE_FALLBACK_MODEL, a second model on the same endpoint. No fallback
    (or one equal to the main) is no fallback."""
    try:
        env = hand._parse_env_file((hand.secrets_dir() / "spine.env").read_text(encoding="utf-8"))
    except OSError:
        return None, None, None
    main = (env.get("SPINE_MODEL") or "").strip() or None
    fallback = (env.get("SPINE_FALLBACK_MODEL") or "").strip() or None
    window = (env.get("SPINE_FALLBACK_CONTEXT_WINDOW") or "").strip() or None
    return main, (fallback if fallback != main else None), window


def use_model(model: str, window: str | None = None) -> None:
    """Points every workload of the running core at MODEL on its endpoint,
    as bin/spine does at boot. The next turn (a beat, a judge call) runs on
    it."""
    provider = f"local-openai:{model}"
    hand.core("config_update_model_settings", {"default_model": model, **{p: provider for p in _PROVIDERS}},
              timeout=PROBE_TIMEOUT)
    if window and window.isdigit() and int(window) > 0:
        # The write replaces the whole registry: written alone, the fallback's
        # entry would drop the main model's window and the studio's, and each
        # of them would be budgeted at 4,096 tokens and refused
        # (bin/lib/model_window.py). Read first, add, write back.
        try:
            registry = model_window.registry_of(hand.core("get_config", {}, timeout=PROBE_TIMEOUT))
        except (hand.CoreError, model_window.WindowError):
            registry = []
        hand.core("inference_update_model_settings",
                  {"model_registry": model_window.merged(registry, {model: int(window)})}, timeout=PROBE_TIMEOUT)


def note(text: str, now: float) -> None:
    """One line for the night's diary page (state/diary-notes.jsonl; the
    reflection adds the notes since the last one), written by this script,
    never by a model."""
    with (hand.state_dir() / NOTES).open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"at": now, "text": text}, ensure_ascii=False) + "\n")


def _switch(state: Json, model: str, route: str, now: float, window: str | None, why: str) -> None:
    use_model(model, window)
    if state.get("route", "main") != route:
        text = (f"my model stopped answering, so the spine moved me to the fallback model, {model}. {why}"
                if route == "fallback" else f"my main model, {model}, answers again; the spine moved me back to it.")
        note(text, now)
        stimuli.add("health", "route", f"route:{route}:{int(now)}", text,
                    payload={"route": route, "model": model})
    state.update(route=route, route_model=model, route_since=now)


def reroute(state: Json, error: str | None, now: float) -> Json:
    """After the probe: FAILURES_TO_FALLBACK failures in a row and a
    fallback that answers move the core to it; on the fallback, a main
    model that answers moves it back. Each move is a diary note and a
    `health · route` stimulus. Nothing without SPINE_FALLBACK_MODEL. A
    reboot puts the core back on the main model (bin/spine); the next
    failures move it again."""
    main, fallback, window = routes()
    if not main or not fallback:
        return {}
    route = state.get("route", "main")
    out: Json = {"route": route}
    try:
        if error is not None and int(state.get("failures") or 0) >= FAILURES_TO_FALLBACK:
            if probe(fallback) is None:
                _switch(state, fallback, "fallback", now, window, f"the main one said: {error}")
            elif route == "fallback" and probe(main) is None:
                _switch(state, main, "main", now, None, "")
            else:
                out["route_error"] = "the fallback model did not answer either"
        elif error is None and route == "fallback" and probe(main) is None:
            _switch(state, main, "main", now, None, "")
    except Exception as exc:  # noqa: BLE001 - a failed switch is reported, never raised
        out["route_error"] = scrub(f"the switch failed: {exc}")
    out["route"] = state.get("route", "main")
    return out


def check() -> Json:
    with hand.lock("health"):
        now = hand.now()
        state = load()
        error, attempts, failed = probe_until_answered()
        holds = judge_holds(now - WINDOW_SECS)
        errors = cron_errors(now - WINDOW_SECS)
        out: Json = {"ok": True, "healthy": error is None, "judge_holds": holds, "cron_errors": errors,
                     "alarm": None, "issue": None, "rescreen": None, "probe_attempts": attempts,
                     "moltbook_unverified": moltbook_unverified(now - MOLTBOOK_WINDOW_SECS)}
        state["probe_attempts"] = attempts
        _stamp_model_watch(state, now)
        if error is None and failed:
            out["probe_retried"] = failed[0]
            state.update(last_retried_at=now, last_retried_error=failed[0])
        alarm = state.get("alarm")
        if error is None:
            # The healthy probe resets the streak
            # before any recovery checkpoint saves: a
            # stop after that checkpoint must not leave
            # the old count and first-failure time for
            # the next failed probe to raise under the
            # recovered incident's ref and create `op`.
            # The incident's own first failure rides its
            # alarm record, so recovery loses nothing.
            state.update(failures=0, first_failed_at=None, last_ok_at=now, last_error=None)
            slot_settled = False
            settled_issue = None
            if alarm:
                if _settle_model_record(state, alarm, now, holds, errors):
                    _mark_settled(state, [alarm], now)
                    slot_settled = True
                    settled_issue = alarm.get("issue")
                    alarm = None
                else:
                    # The recovery is real but its GitHub
                    # side is not finished (the notice
                    # unfiled or the issue unclosed): the
                    # alarm stays, so the next check
                    # retries it instead of the incident
                    # ending unrecorded.
                    out.update(alarm="clear_pending", issue=_confirmed_issue(alarm),
                               issue_error=alarm.get("issue_error"),
                               issue_refusal=alarm.get("issue_refusal"))
            state["alarm"] = alarm
            _, pending, settled = _drive_model_pendings(state, now, holds, errors, include_slot=False)
            if pending:
                out["pending_recovery"] = len(pending)
                if not alarm:
                    out.update(alarm="clear_pending", issue=_confirmed_issue(pending[0]),
                               issue_error=pending[0].get("issue_error"),
                               issue_refusal=pending[0].get("issue_refusal"))
            elif slot_settled:
                out.update(alarm="cleared", issue=settled_issue)
            elif settled:
                out.update(alarm="cleared", issue=settled[-1].get("issue"))
            state["alarm"] = alarm
            out.update(_rescreen())
        else:
            state.update(failures=int(state.get("failures") or 0) + 1, last_failed_at=now, last_error=error)
            state["first_failed_at"] = state.get("first_failed_at") or now
            out["error"] = error
            if state["failures"] >= FAILURES_TO_ALARM:
                if _is_pending_recovery(alarm):
                    # A new outage reached the alarm
                    # threshold while the last incident's
                    # GitHub recovery is unfinished:
                    # retire that record to
                    # `pending_recovery`, where its
                    # notice and close keep retrying on
                    # their own, and raise the new
                    # incident with its own ref, stimulus
                    # and notice instead of reusing the
                    # old alarm (whose ref would make
                    # `stimuli.add` drop the new alarm
                    # and recovery as duplicates).
                    _pending_list(state, "pending_recovery").append(alarm)
                    alarm = None
                if alarm is None:
                    # A save that could not reach the
                    # sidecar published this incident's
                    # live record in the pending list
                    # instead of the slot: adopt it back
                    # under its own ref rather than
                    # raising a fresh alarm beside it.
                    records = _pending_list(state, "pending_recovery")
                    ref = f"outage:{int(state['first_failed_at'])}"
                    for record in records:
                        if record.get("ref") == ref and record.get("recovered_at") is None:
                            records.remove(record)
                            alarm = record
                            # In its slot before `_open_issue`
                            # checkpoints, as cron adoption
                            # does: a checkpoint that cannot
                            # reach the sidecar saves the
                            # incident from the slot back
                            # into the pending list, never
                            # into neither place.
                            state["alarm"] = alarm
                            break
                if alarm:
                    if not alarm.get("issue"):
                        _open_issue(alarm, _model_notice(state, alarm, holds, errors),
                                    checkpoint=lambda: save(state))
                    if not alarm.get("alarm_noted"):
                        _alarm_stimulus(state, alarm, now, holds, errors)
                    out["alarm"] = "open"
                else:
                    alarm = _raise(state, now, holds, errors)
                    out["alarm"] = "raised"
                state["alarm"] = alarm
                # The refusal rides beside the error:
                # on a retry whose create stands
                # uncertain, `alarm_noted` sends no
                # new stimulus, so this output is the
                # only place the standing guard
                # refusal can be seen.
                out.update(issue=_confirmed_issue(alarm), issue_error=alarm.get("issue_error"),
                           issue_refusal=alarm.get("issue_refusal"),
                           issue_dry_run=alarm.get("issue_dry_run"))
            # Recovered incidents' GitHub work retries
            # on failing checks too: a successor outage
            # (or a blip below its threshold) never
            # pauses the old incident's notice or close.
            _, pending, _ = _drive_model_pendings(state, now, holds, errors, include_slot=True,
                                                  lane_healthy=False)
            alarm = state.get("alarm")
            if pending:
                out["pending_recovery"] = len(pending)
                out.setdefault("pending_issue_error", pending[0].get("issue_error"))
        out["failures"] = state["failures"]
        out.update(reroute(state, error, now))
        watched, outage = _watch_act(state, now)
        out.update(watched)
        out.update(_watch_playbooks(state, now))
        out.update(_watch_memory(state, now))
        out.update(_watch_crons(state, now, provider_back=error is None and outage["runs"] == 0))
        save(state)
        return out


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv not in ([], ["daily"], ["runway"]):
        hand.emit({"ok": False, "error": "usage: bin/health [daily|runway]"})
        return 2
    if argv == ["runway"]:
        # Runway as a sense (docs/roadmap.md, S2): teeny_hands/runway.py.
        from teeny_hands import runway
        try:
            out = runway.daily()
        except hand.Refused as refused:
            hand.emit({"ok": False, "refused": refused.reason, **refused.detail})
            return 2
        except Exception as error:  # noqa: BLE001 - one JSON line, whatever happened
            hand.emit({"ok": False, "error": scrub(f"{type(error).__name__}: {error}")})
            return 1
        hand.emit({"ok": True, **out})
        return 0
    try:
        out = daily() if argv == ["daily"] else check()
    except Exception as error:  # noqa: BLE001 - one JSON line, whatever happened
        hand.emit({"ok": False, "error": scrub(f"{type(error).__name__}: {error}")})
        return 1
    hand.emit(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
