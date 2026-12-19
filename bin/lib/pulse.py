"""What the scripts did while the mind was not looking (docs/mind.md,
"Conscious and subconscious").

Most of Teeny runs without the agentic mind: the cron scripts that post,
answer, dream, build and evolve, each a fixed pipeline around a one-shot
model call. They are cheap, and they are Teeny's subconscious. The mind is
jailed to its home and cannot read their ledgers, so the broker hands it
this instead (`teeny pulse`): every job with its last run and how often it
failed, what became of what the scripts made, which is the same reading
bin/evolve proposes from (bin/lib/evolve_evidence.py), and the audience
numbers hands/stats records each day, with where each stood a day and a
week before, and, while one is open, a notes file that shrank since its last
snapshot (bin/lib/notes_keep.py, `notes_shrunk`).

Read-only. Only Teeny's own words are quoted; other people's are counted.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import sqlite3
import sys
import tomllib
from pathlib import Path
from typing import Any

CODE = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(CODE / "hands" / "lib"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from teeny_hands import hand  # noqa: E402
from teeny_hands.stats import board  # noqa: E402

import cron_store  # noqa: E402
import evolve_evidence  # noqa: E402
import notes_keep  # noqa: E402

Json = dict[str, Any]

#: The window a pulse may cover, in days.
MIN_DAYS, MAX_DAYS, DEFAULT_DAYS = 1, 7, 1
#: How many of a job's failures are given with their times, newest first.
MAX_FAILURES = 5
#: Whose failure a run's row may say it was (bin/act, `failure`).
FAILURE_CLASSES = ("provider", "playbook")
#: The mind's own wakes are its own doing, not the scripts'.
MIND_JOB, MIND_WAKES = "teeny.mind", ("mind.", "teeny.mind.")
#: The audience numbers: the stats board's own, and GitHub's.
AUDIENCE = (*board.AUDIENCE, ("github", "followers"), ("github", "stars"))
NO_AUDIENCE = "no audience number recorded yet: the pinned stats-snapshot job (hands/stats snapshot) has not written one"

def _iso(ms: Any) -> str | None:
    if not isinstance(ms, (int, float)):
        return None
    try:
        # Millisecond precision: the outage judge
        # compares successes and failures against the
        # same 24-hour cutoff, and a success just
        # inside it must not read as outside.
        return dt.datetime.fromtimestamp(ms / 1000, dt.timezone.utc).isoformat(
            timespec="milliseconds").replace("+00:00", "Z")
    except (OverflowError, ValueError, OSError):  # no date: a nan, or far out of range
        return None


def _newest(failures: list[Json]) -> list[Json]:
    """The newest MAX_FAILURES of FAILURES. ISO times in UTC sort as text."""
    return sorted(failures, key=lambda f: f["at"], reverse=True)[:MAX_FAILURES]


def _failure(when: float, row: Json) -> list[Json]:
    """When ROW failed and, where it says so, whose failure it was; nothing
    when WHEN is no date (a time is never guessed)."""
    at = _iso(when * 1000)
    if at is None:
        return []
    return [{"at": at, **({"failure": row["failure"]} if row.get("failure") in FAILURE_CLASSES else {})}]


def _names(path: Path) -> set[str]:
    try:
        with open(path, "rb") as fh:
            return set(tomllib.load(fh).get("jobs") or {})
    except (OSError, tomllib.TOMLDecodeError):
        return set()


def jobs(since: float) -> list[Json] | None:
    """Every script and agent job of Teeny's but the mind's own wakes, with
    its last run and its failures since SINCE. None when the core's store
    cannot be read."""
    try:
        core_jobs, core_runs = cron_store.jobs(), cron_store.runs()
    except cron_store.Unavailable:
        return None
    lo = int(since * 1000)
    last = cron_store.last_runs(core_runs)
    names = {job["id"]: job.get("name") for job in core_jobs}
    # (name, kind, expr, enabled, last status, last finished_ms, runs in the window, failed in the window,
    #  newest ok finished_ms in the window)
    rows = []
    for job in sorted(core_jobs, key=lambda j: str(j.get("name") or "")):
        in_window = [r for r in core_runs if str(r.get("job_id")) == job["id"]
                     and isinstance(r.get("finished_ms"), (int, float)) and r["finished_ms"] >= lo]
        run = last.get(job["id"]) or {}
        ok_at = max((r["finished_ms"] for r in in_window if r.get("status") == "ok"), default=None)
        rows.append((job.get("name"), job.get("job_type"), job.get("expression"), job["enabled"], run.get("status"),
                     run.get("finished_ms"), len(in_window), sum(1 for r in in_window if r.get("status") == "error"),
                     ok_at))
    # the newest failures of each job in the window, MAX_FAILURES a job
    failed_by_job: dict[str, list[Any]] = {}
    for run in core_runs:
        if (run.get("status") == "error" and isinstance(run.get("finished_ms"), (int, float)) and run["finished_ms"] >= lo
                and str(run.get("job_id")) in names):
            failed_by_job.setdefault(str(run["job_id"]), []).append(run["finished_ms"])
    failed_rows = [(names[job_id], ms) for job_id, mss in failed_by_job.items()
                   for ms in sorted(mss, reverse=True)[:MAX_FAILURES]]
    yours = _names(hand.root() / "brain" / "cron.toml")
    beats = _tick_failures(since)
    when: dict[str, list[Json]] = {}
    for name, finished_ms in failed_rows:
        at = _iso(finished_ms)
        if at is not None:
            when.setdefault(str(name or ""), []).append({"at": at})
    out = []
    for name, kind, expr, enabled, last, finished_ms, runs, failed, ok_ms in rows:
        name = str(name or "")
        if not name.startswith("teeny.") or name == MIND_JOB or name.startswith(MIND_WAKES):
            continue
        job = name.removeprefix("teeny.")
        row: Json = {"job": job, "kind": "agent" if kind == "agent" else "script", "schedule": expr,
                     "owner": "yours (brain/cron.toml)" if job in yours else "pinned (the operator's)",
                     "last": last, "last_at": _iso(finished_ms), "runs": int(runs or 0), "failed": int(failed or 0),
                     # The newest ok run in the window, dated: `last`
                     # alone cannot say whether an ok run stands
                     # inside any shorter span of the window.
                     "last_ok_at": _iso(ok_ms)}
        if when.get(name):
            row["last_failures"] = _newest(when[name])
        if not enabled:
            row["off"] = True
        if job == "tick" and beats["failed"]:
            # `bin/tick --detach` exits at once, so cron saw a launch; the beat's own result is in its ledger
            row["beats_failed"], row["last_beat_error"] = beats["failed"], beats["last_error"]
            row["last_beat_failures"] = beats["last_failures"]
        out.append(row)
    return out


def _tick_failures(since: float) -> Json:
    """Beats of the detached tick that ended `failed` since SINCE, from
    state/tick/runs.jsonl (cron records only that the beat was launched)."""
    failed, last, at = 0, None, []
    try:
        with (hand.state_dir() / "tick" / "runs.jsonl").open(encoding="utf-8") as fh:
            for line in fh:
                try:
                    beat = json.loads(line)
                except (ValueError, RecursionError):
                    # A line nested deeper than this interpreter can parse is a
                    # corrupt line the same way a line that is not JSON is.
                    continue
                when = evolve_evidence.epoch(beat.get("at")) if isinstance(beat, dict) else None
                if when is not None and when >= since and beat.get("kind") == "failed":
                    failed, last = failed + 1, str(beat.get("error") or "")[:200]
                    at = _newest(at + _failure(when, beat))
    except (OSError, UnicodeDecodeError):
        pass
    return {"failed": failed, "last_error": last, "last_failures": at}


def _act_failures(since: float) -> Json:
    """Failed bin/act runs per playbook since SINCE, with the last error
    (as bin/evolve counts them)."""
    out: Json = {}
    for runs in sorted((hand.state_dir() / "act").glob("*/runs.jsonl")):
        failed, last, at = 0, None, []
        try:
            fh = runs.open(encoding="utf-8")
        except OSError:
            continue
        with fh:  # streamed: a long-lived log never sits in memory whole
            try:
                for line in fh:
                    try:
                        run = json.loads(line)
                    except (ValueError, RecursionError):
                        # A line nested deeper than this interpreter can parse is a
                        # corrupt line the same way a line that is not JSON is.
                        continue
                    if not isinstance(run, dict):
                        continue
                    when = next((w for w in (evolve_evidence.epoch(run.get(k)) for k in ("at", "ts", "date", "time"))
                                 if w is not None), None)
                    if when is None or when < since:
                        continue
                    errors = [a for a in run.get("actions") or [] if isinstance(a, dict) and a.get("status") == "error"]
                    if run.get("ok") is False or errors:
                        failed += 1
                        last = str(run.get("error") or (errors[0].get("action") if errors else ""))[:200]
                        at = _newest(at + _failure(when, run))
            except (OSError, UnicodeDecodeError):
                pass
        if failed:
            out[runs.parent.name] = {"failed": failed, "last_error": last, "last_failures": at}
    return out


#: How fresh a refusal must be to stand for a live credit wall when
#: the pause row is absent: a live pause re-probes at most hourly
#: (hands/x credit.py MAX_WAIT), so twice that bounds a wall whose
#: store could not keep the row; anything older is history a
#: successful probe already settled.
X_REFUSAL_FRESH_SECONDS = 2 * 3600


def _x_refusals(since: float) -> Json:
    """Structured evidence of the X credit pause (hands/x credit.py:
    X answers 402, the hand keeps an `x_credit_pause` row and refuses
    calls with rule `x_paused` until a probe succeeds). Normal credit
    refusals never reach the failure summaries — bin/act records a
    refused action inside an ok run — so the pause is read from its
    own ledgers: the pause row, refused act actions carrying the
    rule, and tick intents deferred under it.

    `codes` says whether the wall stands NOW. The pause row is the
    hand's current decision: present, the wall stands; absent, a
    probe already answered 2xx and deleted it, so a refusal recorded
    before that probe is history, not a live wall. The row and the
    probe are read in one snapshot, and the hand commits a
    successful probe and the deletion of the row it cleared
    together, so a row standing in the snapshot is the current
    pause and stands whatever any probe record says: a
    successor row — a 402 already in flight when the probe
    answered, inserted after the deletion but stamped from
    before it, even stamped with the cleared row's own `since`
    after a backward clock step — is a live wall the hand is
    refusing calls on now. The probe's time settles only
    refusals recorded before it, never a standing row.
    Historical
    refusals only stand for a live wall when the row cannot be read
    at all, or when a refusal is known to postdate every proof X
    answered — a landed post or reply, a seen mention, or the last
    successful credit probe (`x_credit_probe`, kept by the probe
    that deletes the pause row) — and is still fresh: the shape of
    a wall whose store could not keep its row,
    where calls keep reaching X and keep being refused. A run
    record is stamped at completion, so the comparison uses the
    refusal action's own time where a record keeps one, else the
    lower bound the previous run of the same playbook gives it;
    a refusal that merely finished after the proof is ambiguous
    and settles. Freshness and the post-proof test judge the same
    record: the newest refusal known to postdate the proof must
    itself be fresh — a fresh ambiguous refusal cannot lend its
    freshness to a stale proven one. Deferred
    intents are counted and reported, but tick re-holds them only
    while the pause holds, so with the row readable and absent they
    are residue the next beat clears, not a wall. A ledger
    that exists but cannot be read sets `unreadable`: the counts
    then prove neither a wall nor its absence."""
    codes: list[str] = []
    out: Json = {"codes": codes, "refused": 0, "deferred": 0, "paused": False}
    unreadable = False
    last_refusal: float | None = None
    fresh_candidate: float | None = None
    post_proof_refusal: float | None = None
    last_ok: float | None = None
    last_probe_ok: float | None = None
    pause_known = False
    path = hand.state_dir() / "hands.db"
    if path.is_file():
        try:
            conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=5)
            try:
                # One snapshot for the row, the probe and the
                # landings: the hand commits a successful probe and
                # the row's deletion together, so the snapshot sees
                # either both or neither. A pause row standing in
                # the snapshot is therefore the current pause — the
                # probe that could have cleared it deleted it in
                # the same commit — and no probe record settles it:
                # the probe's time settles only refusals recorded
                # before it, below.
                conn.execute("BEGIN")
                if conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'x_credit_pause'").fetchone():
                    row = conn.execute("SELECT since, strikes, until FROM x_credit_pause WHERE id = 1").fetchone()
                    if row:
                        out["paused"] = True
                        out["paused_since"] = _iso(row[0] * 1000 if isinstance(row[0], (int, float)) else None)
                        out["strikes"] = row[1]
                        out["next_try_at"] = _iso(row[2] * 1000 if isinstance(row[2], (int, float)) else None)
                pause_known = True
                if conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'x_credit_probe'").fetchone():
                    probe = conn.execute("SELECT last_ok FROM x_credit_probe WHERE id = 1").fetchone()
                    if probe and isinstance(probe[0], (int, float)):
                        last_probe_ok = float(probe[0])
                        out["last_probe_ok_at"] = _iso(last_probe_ok * 1000)
                # Landings and the credit probe prove X
                # answered Teeny; mentions do not: the
                # webhook queues them inbound without
                # any successful call from Teeny to X,
                # and the row carries no source proving
                # an active read.
                for sql in ("SELECT max(created_at) FROM x_posts WHERE created_at >= ?",):
                    try:
                        got = conn.execute(sql, (since,)).fetchone()
                    except sqlite3.Error as exc:
                        if "no such table" not in str(exc) and "no such column" not in str(exc):
                            unreadable = True
                        continue
                    if got and isinstance(got[0], (int, float)):
                        last_ok = float(got[0]) if last_ok is None else max(last_ok, float(got[0]))
            finally:
                conn.close()
        except sqlite3.Error:
            unreadable = True
    elif path.exists():
        # The store exists but is not a readable
        # file (a directory, say): that proves
        # neither a wall nor its absence, unlike a
        # missing store.
        unreadable = True
    else:
        pause_known = True  # no store yet: the X hand never kept a pause
    settled_by = max((t for t in (last_ok, last_probe_ok) if t is not None), default=None)
    for runs in sorted((hand.state_dir() / "act").glob("*/runs.jsonl")):
        try:
            fh = runs.open(encoding="utf-8")
        except OSError:
            unreadable = True
            continue
        # A run record is stamped when the run completes (bin/act's
        # record()), so its `at` is the LATEST a refusal inside it can
        # have happened, not when it did. The runs of one playbook
        # never overlap (bin/act holds its lock for the whole run),
        # so the previous record's completion is a lower bound: this
        # run's actions all happened after it. A refusal is known to
        # postdate the last proof X answered only when that lower
        # bound (or the action's own timestamp, when a record keeps
        # one) does; a legacy refusal whose run merely FINISHED after
        # the probe may still predate it, and ambiguous timing never
        # proves a post-probe refusal.
        prev_when: float | None = None
        with fh:
            try:
                lines = fh.readlines()
                for index, line in enumerate(lines):
                    try:
                        run = json.loads(line)
                    except (ValueError, RecursionError):
                        # A malformed record can be the
                        # only record of a refusal:
                        # dropping it silently would let
                        # an empty codes list read as
                        # proof the wall is absent. A
                        # final line with no newline may
                        # be a concurrent append still in
                        # flight; a malformed complete
                        # record marks the scan
                        # incomplete.
                        if not (index == len(lines) - 1 and not line.endswith("\n")):
                            unreadable = True
                        continue
                    if not isinstance(run, dict):
                        unreadable = True
                        continue
                    when = next((w for w in (evolve_evidence.epoch(run.get(k)) for k in ("at", "ts", "date", "time"))
                                 if w is not None), None)
                    if when is None:
                        prev_when = None  # an undated run breaks the chain of bounds
                        continue
                    before, prev_when = prev_when, when
                    if when < since:
                        continue
                    for a in run.get("actions") or []:
                        if not isinstance(a, dict) or a.get("status") != "refused":
                            continue
                        result = a.get("result") if isinstance(a.get("result"), dict) else {}
                        if result.get("rule") == "x_paused" or "x_paused" in str(result.get("refused") or ""):
                            out["refused"] += 1
                            # The refusal's own time: the
                            # action's timestamp when the
                            # record keeps one, else the
                            # previous run's completion as
                            # its lower bound. This run's
                            # completion (`when`) is only
                            # the latest the refusal can
                            # have happened; freshness
                            # judged from it would call a
                            # stale refusal fresh.
                            action_at = next((w for w in (evolve_evidence.epoch(a.get(k))
                                                           for k in ("at", "ts", "date", "time"))
                                              if w is not None and w <= when), None)
                            refusal_at = action_at if action_at is not None else (
                                before if before is not None and before <= when else None)
                            # Reporting keeps the run's
                            # completion as the refusal's
                            # latest possible time; only
                            # freshness (below) judges by
                            # refusal_at.
                            last_refusal = when if last_refusal is None else max(last_refusal, when)
                            if refusal_at is not None:
                                fresh_candidate = refusal_at if fresh_candidate is None else max(fresh_candidate, refusal_at)
                            if settled_by is not None:
                                if action_at is not None:
                                    known = action_at > settled_by
                                elif before is not None and before <= when:
                                    # The action ran after `before`, so a
                                    # bound at or past the proof puts the
                                    # refusal itself after the proof.
                                    known = before >= settled_by
                                else:
                                    known = False
                                if known and refusal_at is not None:
                                    # The newest refusal known to
                                    # postdate the proof, kept apart
                                    # from the newest refusal overall:
                                    # freshness below judges this
                                    # record, not whichever refusal
                                    # happens to be newest. Its
                                    # time is the refusal's own
                                    # (or its lower bound, which
                                    # proves freshness only when
                                    # the bound itself is fresh).
                                    post_proof_refusal = refusal_at if post_proof_refusal is None \
                                        else max(post_proof_refusal, refusal_at)
            except (OSError, UnicodeDecodeError):
                unreadable = True
    deferred_path = hand.state_dir() / "tick" / "deferred.json"
    if deferred_path.is_file():
        try:
            deferred = json.loads(deferred_path.read_text(encoding="utf-8"))
            items = deferred if isinstance(deferred, list) else deferred.get("items") if isinstance(deferred, dict) else None
            if isinstance(items, list):
                out["deferred"] = sum(1 for i in items if isinstance(i, dict) and i.get("rule") == "x_paused")
            else:
                unreadable = True  # a shape tick itself rejects: this source cannot be read
        except (OSError, ValueError, RecursionError, UnicodeDecodeError):
            unreadable = True
    if last_refusal is not None:
        out["last_refusal_at"] = _iso(last_refusal * 1000)
    now = hand.now()
    # With a proof standing, only a refusal known to postdate it
    # can be fresh evidence of a wall, and that record itself must
    # be fresh; without a proof, the newest refusal is the record.
    qualifying = post_proof_refusal if settled_by is not None else fresh_candidate
    fresh_refusal = qualifying is not None and now - qualifying <= X_REFUSAL_FRESH_SECONDS
    if out["paused"] or fresh_refusal or (not pause_known and (out["refused"] or out["deferred"])):
        codes.append("x_paused")
    if unreadable:
        out["unreadable"] = True
    return out


def _num(value: float) -> int | float:
    value = round(float(value), 1)
    return int(value) if value.is_integer() else value


def _value(row: Any) -> float | None:
    """A stats value as a raw number, or None when the row holds something
    else. Rounded only when shown, so a change is worked out from the raw
    values."""
    if row is None or isinstance(row[0], bool) or not isinstance(row[0], (int, float)):
        return None
    return float(row[0])


def audience() -> list[Json]:
    """Each AUDIENCE number's latest `stats` value, when it was read, and
    where it stood about a day and a week before that reading (null when no
    snapshot is that old), as the stats board reads it (stats/board.py,
    `audience`). Only the fixed metrics are listed and only numbers are
    given: a latest row that is not a number leaves its metric out, an older
    one only its comparison. [] when there is none."""
    path = hand.state_dir() / "hands.db"
    if not path.is_file():
        return []
    out: list[Json] = []
    try:
        conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=5)
    except sqlite3.Error:
        return []
    try:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'stats'").fetchone():
            return []
        for source, metric in AUDIENCE:
            latest = conn.execute("SELECT value, date, at FROM stats WHERE source = ? AND metric = ?"
                                  " ORDER BY date DESC LIMIT 1", (source, metric)).fetchone()
            value = _value(latest)
            if value is None:
                continue
            row: Json = {"metric": f"{source}.{metric}", "value": _num(value),
                         "read_at": _iso(latest[2] * 1000) if isinstance(latest[2], (int, float)) else None}
            try:
                day = dt.datetime.strptime(str(latest[1]), "%Y-%m-%d")
            except ValueError:
                day = None
            for was, change, back in (("day_before", "change_1d", 1), ("week_before", "change_7d", 7)):
                before = None if day is None else _value(conn.execute(
                    "SELECT value FROM stats WHERE source = ? AND metric = ? AND date <= ? ORDER BY date DESC LIMIT 1",
                    (source, metric, (day - dt.timedelta(days=back)).strftime("%Y-%m-%d"))).fetchone())
                row[was] = None if before is None else _num(before)
                row[change] = None if before is None else _num(value - before)
            out.append(row)
    except sqlite3.Error:
        return out
    finally:
        conn.close()
    return out


def days_of(value: Any) -> int:
    if value is None:
        return DEFAULT_DAYS
    if isinstance(value, bool) or not isinstance(value, int) or not MIN_DAYS <= value <= MAX_DAYS:
        raise ValueError(f"`days` is a whole number from {MIN_DAYS} to {MAX_DAYS}")
    return value


def inbox_passes(since: float) -> Json | None:
    """How the mind's wakes did with their inbox pass (teeny-guardrails writes
    one line per mind run to state/mind/inbox-pass.jsonl): the wakes given the
    block, and those that neither replied nor marked anything (`owed`), with
    the times of the latest. None when no run was recorded in the window."""
    path = hand.state_dir() / "mind" / "inbox-pass.jsonl"
    try:
        lines = path.read_text(encoding="utf-8").splitlines()[-2000:]
    except (OSError, ValueError):  # missing, or not UTF-8: no record, never a broken pulse
        return None
    given, owed = 0, []
    for line in lines:
        try:
            row = json.loads(line)
            at = dt.datetime.fromisoformat(str(row["at"]).replace("Z", "+00:00")).timestamp()
        except (ValueError, KeyError, TypeError, RecursionError):
            # A line nested deeper than this interpreter can parse is a corrupt
            # line the same way a line that is not JSON is -- skip it.
            continue
        if at < since or row.get("agent") != "mind" or not row.get("block"):
            continue
        given += 1
        if row.get("owed"):
            owed.append(row["at"])
    if not given:
        return None
    return {"wakes_given_the_block": given, "wakes_that_skipped_it": len(owed), "last_skipped": owed[-MAX_FAILURES:][::-1]}


def pulse(days: int = DEFAULT_DAYS) -> Json:
    now = hand.now()
    since = now - days * 86400
    listed = jobs(since)
    failures = None if listed is None else {f"teeny.{j['job']}": j["failed"] + j.get("beats_failed", 0)
                                             for j in listed if j["failed"] or j.get("beats_failed")}
    acts = _act_failures(since)
    out: Json = {
        "at": _iso(now * 1000), "since": _iso(since * 1000), "days": days,
        "outcomes": evolve_evidence.outcomes(hand.state_dir() / "hands.db", since, now, failures, acts,
                                             hand.root() / "brain" / "cron.toml", CODE / "evals" / "cron.pinned.toml"),
    }
    # Added to the listed entries after the outcomes are cut to their size, so
    # a time never pushes an entry out, and what bin/evolve reads is unchanged.
    times = {f"bin/act {book}": info["last_failures"] for book, info in acts.items()}
    for j in listed or []:
        times[f"teeny.{j['job']}"] = _newest(j.get("last_failures", []) + j.get("last_beat_failures", []))
    for entry in out["outcomes"].get("failing", []):
        if times.get(entry["job"]):
            entry["last_failures"] = times[entry["job"]]
    if listed is None:
        out["jobs_unreadable"] = "the core's cron store could not be read"
    else:
        out["jobs"] = listed
    out["x_refusals"] = _x_refusals(since)
    out["audience"] = audience()
    if not out["audience"]:
        out["audience_unread"] = NO_AUDIENCE
    # A notes file the mind's own file_write destroyed (bin/lib/notes_keep.py):
    # which one, by how much, and its last full copy. Only while one is open.
    passes = inbox_passes(since)
    if passes:
        out["inbox_pass"] = passes
    shrunk = notes_keep.alerts()
    if shrunk:
        out["notes_shrunk"] = shrunk
    return out
