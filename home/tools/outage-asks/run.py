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
the state is saved with the attempt pre-counted, a
`pending_open` mark, the time the create was asked for
(`pending_since`), the create's own mark (`pending_nonce`,
carried in the ask's title as `[oa:<nonce>]`), and a
`dup_pending` debt: duplicate verification is owed from the
moment the create can commit, so a racing create, a lost
reply or a stop before the final save cannot strand two
asks with nothing recorded. A run interrupted after GitHub created
the issue but before the final save therefore still records
the replacement and the budget as spent; the next run adopts
the created ask, un-counts the attempt that produced it, and
a later close acknowledges instead of asking a third time. A
create the broker definitively refuses — its `refused`
answer, given before any GitHub write — clears the pending
mark at once: nothing was created, so the attempt stands as
a failed open and no later adoption can refund it. A create
whose answer is lost keeps its pending mark for the same
reason — the issue may exist, so the attempt stays
pre-counted until a complete listing either finds the ask
or proves it never landed (the attempt stands). The refund
is the pending attempt's own: an adopted ask un-counts it
only when its title carries the pending attempt's nonce —
the mark only this create carried, so it refunds however
late the reconciliation reads the ask, as long as the ask
was not stamped before the create was asked for. The
create itself carries the pending window's end as its
execution deadline (`not_after`): queued behind the broker
past it, the hand refuses it unsent rather than publishing
on stale evidence, and that refusal restores the attempt.
When the CLI times out before the queued create reaches
the hand, the refusal's answer is lost with it, so the
pending mark records whether the broker answered at all.
An empty listing alone cannot settle an unanswered
create: a create the hand sent and GitHub rejected, its
reply lost, looks exactly like one refused unsent, and
refunding both would let repeated lost replies slip the
three-failed-open cap. The hand writes an intent row
before every create POST — no intent, no POST — and
ledgers the outcome under the title it carried —
opened, failed, or refused unsent — so after the whole
window a complete listing with no nonce-bearing ask is
settled against that ledger (`create-outcome`, reached
through the broker like every other gh verb): a not-sent
record, or no record at all once the hand's own limit
has passed, proves the create never sent and restores
its attempt, while a failed record, or an intent whose
completion record was lost (`uncertain`), keeps the
attempt charged. The write-ahead checkpoint itself
records the create as unanswered (`pending_outcome`
"unknown"), so a stop between that save and the CLI
starting settles the same way instead of clearing
unrefunded. An outcome the broker cannot answer leaves
the pending marks standing for the next run instead of
guessing — beside a foreign ask as much as beside an
empty listing.
A matching ask another writer
opened — inside the window or later — is still adopted, it
is the lane's ask either way, but author, title and timing
prove only that it may be adopted, never which create made
it, so it does not refund a create it did not come from.
The absence check and the create are still
two broker calls, so another writer with this identity can
create a matching ask between them; after a create the
listing is read again and any own duplicates beyond the
oldest are closed, so the oldest ask is the one that stands.
Cleanup is owed independently of lane health: the
`dup_pending` mark is checkpointed before the create is
sent and stays in the state file until a definitive
no-write answer or a complete listing proves at most one
ask stands; every later run — down, unknown, or up —
retries the listing and the close before anything else, so
a duplicate cannot outlive the outage merely because the
lane recovered, and recovery never clears the mark on its
own. A run whose pulse cannot be read is unknown for every
lane and opens nothing, but it still retries the owed
cleanup: GitHub's listing needs no pulse evidence, and two
asks must not stand for as long as pulse happens to fail.
The pending refund is judged against every standing match
before any duplicate closes, and checkpointed first: a
create that committed and lost its reply may be the
younger duplicate, and discarding it unchecked would
charge a successful create as a failed open. Before a
duplicate closes, the survivor is re-verified open — the listing is read again and the close
names the survivor to the GitHub hand, which reads it back
before and after closing and after commenting, undoing the
close (the duplicate reopens, saying why) when the survivor
closed in between — so a person closing the oldest ask in
between leaves the newer ask standing instead of
withdrawing the lane's last ask, and no comment points at
a survivor that was already closed. A listing that proves
no ask stands records no survivor at all: the lane keeps
its counters and asks again only through the ordinary
paths. Before a duplicate close is sent, its target,
survivor and the window the close is sent in are
checkpointed (`dup_undo`/`dup_survivor`/`dup_since`/
`dup_until`), so a close whose answer is lost is recovered
against that one close — the hand reopens the target only
when its close is this tool's own, stamped inside the
window, and its survivor no longer stands. A close the
hand proves is not this tool's to undo (a person's
closure, a later same-account close outside the window, a
retitled target, a pair checkpointed before windows
existed) retires the pair after two consecutive
confirmations, recorded with its reason, instead of
blocking fresh asks forever; an ambiguous failure keeps
the obligation and never reads as acknowledgement. Every
GitHub call runs inside the run's own deadline, keeping a
margin for the final state and report writes.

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

Writes only `state.json`, its lock and the private
`recovery.json` (0600, the checkpoint nonces alone — the
state checkpoint itself never carries them) in its own folder
(state/box/tools/outage-asks/ under bin/box) and the work copy
`state/home/work/outage-asks.json`. `--dry-run` opens nothing
and writes nothing, but still prints the result.

Stdout is one JSON object, also written to the work copy:
{"ran_at", "lanes": {"x"|"receipts"|"moltbook": {"status":
"down"|"up"|"unknown", "since", "evidence", "issue",
"attempts"}}, "opened": [...], "errors": [...]}

Exit codes: 0 the run finished (lanes may be down or unknown);
1 pulse failed, timed out after 60s, or was not JSON — nothing
opened, no lane is judged; any recovery streak is broken and
checkpointed duplicate cleanup still runs (it needs GitHub,
not pulse), and the unknown report still replaces the work
copy so a stale "up" never stands there;
2 state could not be written (any issue opened this run is
listed on stderr); 3 another run holds the lock.
"""
import datetime as dt
import fcntl
import json
import os
import re
import secrets
import subprocess
import sys
import time
from pathlib import Path

REPO = "tiny-terminal/brain"
PULSE_DAYS = 2
PULSE_TIMEOUT = 60
MAX_ATTEMPTS = 3
RECOVERY_RUNS = 2
#: How long after a create was asked for an adopted ask can
#: still be that create's own issue: the broker call times out
#: at 60s, so its issue is created within minutes of the
#: write-ahead mark; an ask created later came from another
#: writer and must not refund the pending attempt.
PENDING_WINDOW_SECONDS = 15 * 60
#: How long the tool waits for one exhaustive issue listing.
#: Proving absence reads the listing twice (the hand refuses
#: a listing that moved between passes), so the doubled read
#: needs a doubled budget: at 60s a slow two-page listing
#: timed out and a down lane opened nothing, run after run.
#: 240s sits under the broker's 300s hand limit and covers
#: many seconds a page; a listing that still cannot finish
#: proves nothing and opens nothing, exactly as before.
LISTING_TIMEOUT = 240
#: The box gives the whole run 240s by default; the run keeps
#: its own deadline inside the box's so a listing never starts
#: without time to finish and the report/state save always
#: runs. The box's wall clock is its BOX_TIMEOUT_SECS setting
#: (bin/lib/box.py clamps it to 1..270); when that value
#: reaches the tool's environment the run deadline derives
#: from it, and the call timeouts below reserve the save
#: margin inside it. The local cap stays the shorter bound
#: for a direct invocation and for a box that allows more
#: time than the cap.
RUN_BUDGET_SECONDS = 225
_RUN_END = None


def _run_budget_seconds():
    """Seconds this run may take: the local cap, shortened to
    the box's own timeout when the box's BOX_TIMEOUT_SECS
    stands in the environment. An absent or unreadable value
    keeps the local cap, exactly as the box keeps its own
    default for a value it cannot read."""
    raw = os.environ.get("BOX_TIMEOUT_SECS")
    if raw is None:
        return RUN_BUDGET_SECONDS
    try:
        box_timeout = int(raw)
    except ValueError:
        return RUN_BUDGET_SECONDS
    return min(RUN_BUDGET_SECONDS, max(1, min(box_timeout, 270)))
#: Seconds kept back from every GitHub call for the run's
#: final state save and report write: a call that eats the
#: whole budget would leave its own outcome unsaved.
SAVE_MARGIN_SECONDS = 10
#: This run's own budget, set in run(): the save
#: margin scales to it, so a short box timeout
#: still leaves room to start calls instead of
#: the fixed margin eating the whole budget.
_RUN_BUDGET = None
#: Lanes whose duplicate cleanup hit an unwritable
#: ledger this run: their second reconciliation
#: this run is deferred, never repeated against
#: the same unwritable ledger.
_deferred_cleanup = set()
#: How long after its checkpoint a duplicate close can still
#: be the close that checkpoint sent: the broker call times
#: out at 60s and the hand inside it at 300s, so the close
#: lands within minutes of the mark; fifteen minutes bounds
#: the window recovery may undo, the same bound the pending
#: create's window uses.
CLOSE_WINDOW_SECONDS = 15 * 60
#: Consecutive terminal recovery refusals (the hand proved
#: the close is not this tool's to undo) after which the
#: checkpointed pair retires: two runs confirm the refusal
#: independently, so one odd read never retires an
#: obligation, and an ambiguous failure resets the count.
RECOVERY_RETIRE_AFTER = 2


def _save_margin():
    """Seconds kept back for the final save: the
    full margin on a normal budget, scaled down
    (never below a second) when the run's own
    budget is short."""
    if _RUN_BUDGET:
        return min(SAVE_MARGIN_SECONDS, max(1.0, _RUN_BUDGET / 5))
    return SAVE_MARGIN_SECONDS


def _call_timeout(cap=60):
    """Seconds one GitHub call may still take, or None when
    only the save margin remains: every blocking call runs
    inside the run's own deadline, never on an independent
    timeout that could carry the run past the box's limit
    and strand its final save. A call that is never started
    wrote nothing, so refusing to start one needs no
    reconciliation; a call that times out mid-flight keeps
    the caller's existing ambiguous-write handling."""
    if _RUN_END is None:
        return cap
    remaining = _RUN_END - time.monotonic() - _save_margin()
    if remaining <= 0:
        return None
    return min(cap, remaining)


def _listing_timeout():
    """Seconds a listing may still take, or None when the run
    has no time to start one: a listing that cannot finish
    before the run deadline authorizes nothing."""
    if _RUN_END is None:
        return LISTING_TIMEOUT
    remaining = _RUN_END - time.monotonic() - _save_margin()
    if remaining < 1:
        return None
    return min(LISTING_TIMEOUT, remaining)
#: Clock skew allowed before the mark: GitHub's created_at and
#: this clock need not agree to the second.
PENDING_SKEW_SECONDS = 120
#: The mark a create carries in its title, naming the one
#: pending attempt that sent it: `[oa:<16 hex>]`. The nonce is
#: minted at the write-ahead checkpoint, so an adopted ask
#: refunds the pending attempt only when its title carries
#: that attempt's own mark — author, title and timing alone
#: prove an ask may be adopted, never which create made it,
#: and another writer's ask inside the window must not stand
#: in for a create that never landed.
NONCE = re.compile(r"\[oa:([0-9a-f]{16})\]\s*$")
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
        pass
    # Landing stamps carry fractional seconds now
    # (the X evidence serializes them so a landing
    # near the 24-hour cutoff is judged at its real
    # moment): accept them instead of reading the
    # stamp as unknown.
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=dt.timezone.utc)


def fmt_time(moment):
    return moment.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def now():
    seam = parse_time(os.environ.get("OUTAGE_ASKS_NOW"))
    return seam if seam is not None else dt.datetime.now(dt.timezone.utc)


def cli_path():
    return os.environ.get("TEENY_CLI", "bin/teeny")


def broker_pass_fds():
    """The launch handle the box passed this run,
    as pass_fds for the client it starts: the
    pidfd bound to the verified broker instance
    must reach the client as a handle, not only
    as the number in TEENY_BROKER_PIDFD —
    subprocess.run closes inherited descriptors
    by default, so without pass_fds the client
    holds the number with nothing behind it and
    refuses a live broker. A named handle this
    process does not actually hold passes
    nothing; the client then judges liveness
    without it, as before."""
    raw = os.environ.get("TEENY_BROKER_PIDFD")
    try:
        fd = int(raw)
        os.fstat(fd)
    except (TypeError, ValueError, OSError):
        return ()
    return (fd,)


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
    budget = _call_timeout(pulse_timeout())
    if budget is None:
        raise PulseUnreadable("no time left in the run to read pulse")
    try:
        proc = subprocess.run([cli_path(), "pulse", json.dumps({"days": PULSE_DAYS})],
                              capture_output=True, text=True, encoding="utf-8",
                              timeout=budget, pass_fds=broker_pass_fds())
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


def gh_call(verb, body, timeout=None):
    """One broker GitHub verb; (result dict or None, omitted
    count, refused, started, answered). `answered` is True
    when the broker returned a well-formed answer at all —
    an `error` status means the hand ran and failed
    definitively, so a create it names was attempted —
    and False when nothing usable came back (the CLI timed
    out or the transport broke), where the request may
    never have reached the hand. `refused` is the broker's
    definitive refusal — its `refused` status, answered
    before the hand writes anything — as opposed to an
    answer lost in transit or a failure mid-call, where a
    write may still have landed. Only a create's accounting
    cares, but the distinction is the broker's own, so it
    is kept whole. `started` is False only when the run's
    deadline left nothing but the save margin and the call
    was never sent: it wrote nothing and nothing was
    attempted, so a caller that pre-counted an attempt for
    it restores the count instead of charging a create the
    deadline prevented. The call runs inside the run's
    remaining deadline (see `_call_timeout`): `timeout`
    only caps it further."""
    budget = _call_timeout(timeout if timeout is not None else 60)
    if budget is None:
        return None, 0, False, False, False
    try:
        # The JSON rides stdin, never argv: a
        # recovery nonce in the argument list would
        # be readable in the process table by any
        # process of the same user for the call's
        # whole life.
        proc = subprocess.run([cli_path(), "gh", verb, "-"], input=json.dumps(body),
                              capture_output=True, text=True, encoding="utf-8", timeout=budget,
                              pass_fds=broker_pass_fds())
        answer = json.loads(proc.stdout)
    except (OSError, ValueError, RecursionError, UnicodeDecodeError, subprocess.TimeoutExpired):
        return None, 0, False, True, False
    if not isinstance(answer, dict):
        return None, 0, False, True, False
    if answer.get("status") == "refused":
        return None, 0, True, True, True
    if answer.get("client_error"):
        # The client generated this error itself:
        # the broker never answered (not_sent: the
        # request provably never left; unanswered:
        # its fate is unknown), so nothing here
        # proves the hand attempted anything. A
        # create it names stays pending and is
        # reconciled by create-outcome, never
        # charged as attempted.
        return None, 0, False, True, False
    if answer.get("status") != "ok":
        return None, 0, False, True, True
    result = answer.get("result")
    omitted = answer.get("omitted")
    return (result if isinstance(result, dict) else None,
            omitted if type(omitted) is int and omitted > 0 else 0, False, True, True)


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


def _lane_order(state):
    """This run's lane order, rotated from the last run's:
    the starting lane advances by one each run and the new
    start is left in `state["lane_start"]` for the caller
    to checkpoint. A down lane's exhaustive listing can
    eat most of a run's budget; in a fixed order the first
    lane would take that budget on every run and the lanes
    behind it would never finish a search, so no lane may
    hold the first slot twice in a row. Rotation changes
    only the order lanes are judged in — an incomplete
    listing still authorizes no create, whichever lane
    reads it."""
    lanes = list(JUDGES)
    start = state.get("lane_start", 0)
    start = start % len(lanes) if type(start) is int else 0
    state["lane_start"] = (start + 1) % len(lanes)
    return lanes[start:] + lanes[:start]

# --- state -------------------------------------------------------------------------

def fresh_lane():
    return {"phase": "up", "issue": None, "attempts": 0, "clean_runs": 0,
            "reopens": 0, "pending_open": False, "pending_since": None,
            "pending_nonce": None, "pending_outcome": None,
            "dup_pending": False, "dup_undo": None, "dup_survivor": None, "dup_commented": None,
            "dup_since": None,
            "dup_until": None, "dup_nonce": None, "dup_refusals": 0, "dup_retired": None, "since": None,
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
    if not isinstance(record.get("dup_pending", False), bool):
        return False
    if record.get("pending_outcome") is not None and record.get("pending_outcome") not in ("answered", "unknown"):
        return False
    for owed in ("dup_undo", "dup_survivor", "dup_commented"):
        if record.get(owed) is not None and type(record.get(owed)) is not int:
            return False
    for stamp in ("since", "recovered_at", "silent_since", "pending_since", "dup_since", "dup_until"):
        if record.get(stamp) is not None and not isinstance(record.get(stamp), str):
            return False
    if type(record.get("dup_refusals", 0)) is not int or record.get("dup_refusals", 0) < 0:
        return False
    if record.get("dup_retired") is not None and not isinstance(record.get("dup_retired"), dict):
        return False
    dup_nonce = record.get("dup_nonce")
    if dup_nonce is not None and not (isinstance(dup_nonce, str)
                                      and re.fullmatch(r"[0-9a-f]{8,64}", dup_nonce)):
        return False
    nonce = record.get("pending_nonce")
    if nonce is not None and not (isinstance(nonce, str) and re.fullmatch(r"[0-9a-f]{16}", nonce)):
        return False
    return True


def recovery_path(path):
    return path.with_name("recovery.json")


def _load_recovery_nonces(path):
    """The checkpoint nonces by lane, from the
    private recovery file beside the state: the
    recovery credential never rides in the state
    checkpoint itself, so a reader of the
    checkpoint — the report copy, a backup, any
    other hand on the shared state — holds the
    pair and its window but never the mark that
    proves ownership. An unreadable or malformed
    file answers no nonces: recovery then ends
    unproven at the hand instead of guessing."""
    try:
        value = json.loads(recovery_path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (ValueError, RecursionError, UnicodeDecodeError):
        return {}
    # Any other I/O error propagates: an unreadable
    # credential file is not an empty one, and
    # answering no nonces would let the next save
    # prune a credential it never read.
    if not isinstance(value, dict):
        return {}
    return {lane: nonce for lane, nonce in value.items()
            if isinstance(lane, str) and isinstance(nonce, str)
            and re.fullmatch(r"[0-9a-f]{8,64}", nonce)}


def _checkpoint_key(lane, record):
    """One checkpointed pair's identity in the
    recovery file: its lane and the two issues it
    names. Keyed by the pair, never the lane
    alone, so a lane's next pair never overwrites
    the credential of the pair still durable in
    the committed checkpoint."""
    return f"{lane}|{record.get('dup_undo')}|{record.get('dup_survivor')}"


def _state_nonces(state):
    return {_checkpoint_key(lane, record): record["dup_nonce"]
            for lane, record in state["lanes"].items()
            if isinstance(record, dict) and record.get("dup_nonce")
            and record.get("dup_undo") is not None}


def _committed_nonces(path):
    """The credentials the checkpoint already on
    disk still needs: its pairs, resolved against
    the recovery file as it stands (by checkpoint
    identity, or by lane for a file an older build
    wrote). Retained through the next save until
    the replacement checkpoint commits."""
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (ValueError, RecursionError, UnicodeDecodeError):
        return {}
    # Any other I/O error propagates: answering no
    # committed credentials would let the save
    # prune one it never read.
    if not isinstance(value, dict) or not isinstance(value.get("lanes"), dict):
        return {}
    stored = _load_recovery_nonces(path)
    kept = {}
    for lane, record in value["lanes"].items():
        if not isinstance(record, dict) or record.get("dup_undo") is None:
            continue
        nonce = stored.get(_checkpoint_key(lane, record)) or stored.get(lane) \
            or record.get("dup_nonce")
        if isinstance(nonce, str) and re.fullmatch(r"[0-9a-f]{8,64}", nonce):
            kept[_checkpoint_key(lane, record)] = nonce
    return kept


def _write_recovery(path, nonces):
    target = recovery_path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".recovery-{os.getpid()}.tmp")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        # fchmod on the open descriptor: the jail
        # refuses path-based chmod even on the
        # tool's own files, and the mode must hold
        # before the name lands.
        os.fchmod(fd, 0o600)
        os.write(fd, json.dumps(nonces, indent=1, sort_keys=True).encode("utf-8"))
    finally:
        os.close(fd)
    temporary.replace(target)


def _save_recovery_nonces(path, state):
    """The nonces alone, in their own file at
    0600, keyed by checkpoint identity. The
    first write retains every credential the
    committed checkpoint still names beside the
    new state's own, so a stop before the state
    replacement commits leaves no durable pair
    without its credential; `save_state` prunes
    to the new state's credentials only after
    that replacement lands."""
    _write_recovery(path, {**_committed_nonces(path), **_state_nonces(state)})


def load_state(path, at, dry_run=False):
    """(state, rebuilt): a corrupt state.json is renamed aside and the
    tool starts empty, but then no ask opens without a complete
    listing proving absence (see find_ask). A dry run renames
    nothing: it writes nothing. A state that cannot be read at
    all (an I/O error, not corrupt bytes) raises instead: an
    empty rebuild would let the next save commit fresh lanes
    and prune the recovery credential of a pair still owed
    its undo, so the run stops with the pair and credential
    standing until a later run or an operator reset."""
    if not path.exists():
        return {"lanes": {}}, False
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        text = None  # undecodable bytes are corrupt state, rebuilt below
    try:
        value = json.loads(text) if text is not None else None
        if value is None:
            raise ValueError("state is not decodable")
        if not isinstance(value, dict) or not isinstance(value.get("lanes"), dict):
            raise ValueError("state is not an object with lanes")
        if not all(_valid_lane(record) for record in value["lanes"].values()):
            raise ValueError("state holds an invalid lane record")
    except (ValueError, RecursionError, UnicodeDecodeError):
        if not dry_run:
            bad = path.with_name(f"state.json.bad-{at.strftime('%Y%m%dT%H%M%SZ')}")
            try:
                path.rename(bad)
            except OSError:
                pass
        return {"lanes": {}}, True
    nonces = _load_recovery_nonces(path)
    for lane, record in value["lanes"].items():
        # A checkpointed close pair is cleanup owed even
        # when an older state saved it without the pending
        # mark: both pulse paths dispatch on dup_pending.
        if record.get("dup_undo") is not None:
            record["dup_pending"] = True
        # The nonce lives in the private recovery
        # file; a state an older build saved with
        # it inline keeps working from that copy
        # until the next save moves it out.
        record["dup_nonce"] = nonces.get(_checkpoint_key(lane, record)) \
            or nonces.get(lane) or record.get("dup_nonce")
    return value, False


def streak_marker_path(path):
    return path.with_name("streak-broken.json")


def write_streak_marker(path, at):
    """Persist that a run judged nothing because the
    state could not be read, so its saved recovery
    streak must not carry over that run. The marker
    is its own file: the unreadable state, its
    checkpointed pair and the recovery credential
    stand untouched for a later run."""
    marker = streak_marker_path(path)
    marker.parent.mkdir(parents=True, exist_ok=True)
    temporary = marker.with_name(f".streak-broken-{os.getpid()}.tmp")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.fchmod(fd, 0o600)
        os.write(fd, json.dumps({"broken_at": fmt_time(at),
                                 "reason": "state could not be read"}).encode("utf-8"))
    finally:
        os.close(fd)
    temporary.replace(marker)


def streak_marker_stands(path):
    return streak_marker_path(path).exists()


def clear_streak_marker(path):
    """Consume the marker once a save has landed the
    streak reset it asked for. A marker that cannot
    be removed stands: the next run resets again,
    which only delays recovery by a run."""
    try:
        streak_marker_path(path).unlink(missing_ok=True)
    except OSError:
        pass


def save_state(path, state):
    # The credential lands in its private file
    # first; the checkpoint that follows carries
    # the pair and its window with the nonce
    # scrubbed out, so the state file alone never
    # proves ownership of a close.
    _save_recovery_nonces(path, state)
    written = {**state, "lanes": {lane: {**record, "dup_nonce": None}
                                   for lane, record in state["lanes"].items()}}
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".state-{os.getpid()}.tmp")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.fchmod(fd, 0o600)
        os.write(fd, json.dumps(written, indent=1, sort_keys=True).encode("utf-8"))
    finally:
        os.close(fd)
    temporary.replace(path)
    # The replacement checkpoint is durable: only
    # now may the credentials it no longer names
    # leave the recovery file.
    _write_recovery(path, _state_nonces(state))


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
    result, _, _, _, _ = gh_call("whoami", {})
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
    """("found", [(n, stale, created, nonce), ...] oldest first) /
    ("absent", []) / ("unreadable", []) for the lane's open
    asks, searched through the broker's gh read verb. Only
    Teeny's own issues can be its ask, so the search asks for
    that creator's listing alone, compact and whole: the hand
    pages through every one, and the index shape fits the
    broker's budget where bodies would be cut. Absence is
    proven only by a listing the broker passed on whole; the
    author check below still runs on every row. An own ask
    opened before this outage is stale — re-adopted, but named
    as such. Every match is returned, oldest first, with its
    creation time, so adoption, the pending-window test and
    duplicate reconciliation agree on which ask stands."""
    if login is None:
        return "unreadable", []
    budget = _listing_timeout()
    if budget is None:
        return "unreadable", []
    # The broker bounds the exhaustive listing to this
    # lane's title prefix before its answer budget applies,
    # so a repository with hundreds of the creator's open
    # issues still returns the complete matching set whole
    # instead of a clipped listing that proves nothing.
    listing, omitted, _, _, _ = gh_call("issues", {"repo": REPO, "max": 100, "creator": login,
                                             "compact": True, "all": True,
                                             "title_prefix": PREFIXES[lane]},
                                  timeout=budget)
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
            mark = NONCE.search(item["title"])
            matches.append((parse_time(item["created_at"]), item["number"],
                            mark.group(1) if mark else None))
    if not matches:
        return "absent", []
    matches.sort()
    return "found", [(number, started is not None and created < started, created, nonce)
                     for created, number, nonce in matches]


def find_ask(lane, since, login):
    """("found", n, stale) / ("absent", None, False) /
    ("unreadable", None, False): the lane's oldest open ask."""
    found, matches = find_asks(lane, since, login)
    if found != "found":
        return found, None, False
    number, stale, _created, _nonce = matches[0]
    return "found", number, stale


def reconcile_duplicates(lane, matches, errors, since=None, login=None, record=None, checkpoint=None):
    """Close own asks beyond the oldest; (kept, kept_stale,
    kept_created, kept_nonce, closed, remaining, refund_ok).
    `refund_ok` is False when a refund judged against a fresh
    listing inside reconciliation could not be saved, so the
    caller keeps the pending refund instead of clearing it on
    its first listing's verdict. `kept` is
    None when a fresh listing proves no ask stands at all:
    there is no survivor to record, and the caller must not
    save a closed issue as the lane's ask.

    The absence check and the create are separate broker calls,
    so another writer with this identity can land a matching ask
    between them. The oldest ask is the one that stands; each
    newer duplicate is closed with a comment naming it. The
    survivor is re-verified open immediately before each close:
    the listing is read again, and the close names the survivor
    to the hand, which refuses to comment or close when the
    survivor is no longer open. A person who closes the oldest
    ask in between therefore promotes the newer one instead of
    leaving the lane with no open ask. A close that fails, or a
    re-verification that cannot be read, leaves `remaining`
    above zero: the caller keeps the cleanup pending and the
    next run retries it.

    Before each close the target and survivor are checkpointed
    as `dup_undo`/`dup_survivor`: if the hand's answer is lost
    after its close commits, the obligation to reconcile that
    exact pair survives in the state file instead of a bare
    "cleanup owed" flag a later empty listing could clear.
    The pending refund is likewise re-judged against each
    fresh listing before a duplicate is chosen from it, so a
    nonce-bearing ask that reappears in the selecting listing
    is refunded before it can close. The close also names the
    classification this listing selected under (the lane's
    title prefix and the verified creator), and the hand
    refuses a pair that no longer matches it."""
    kept, kept_stale, kept_created, kept_nonce = matches[0]
    closed = []
    remaining = max(0, len(matches) - 1)
    refund_ok = True

    def checkpoint_intent(number, survivor):
        if record is None:
            return True
        record["dup_undo"] = number
        record["dup_survivor"] = survivor
        record["dup_pending"] = True
        # The window identifies the one close this checkpoint
        # is about to send: recovery may undo only a close
        # stamped inside it, so a later same-account closure
        # of the same issue is never mistaken for this one.
        sent = now()
        record["dup_since"] = fmt_time(sent)
        record["dup_until"] = fmt_time(sent + dt.timedelta(seconds=CLOSE_WINDOW_SECONDS))
        # The nonce is this checkpoint's proof of
        # ownership: generated here, saved in the
        # private recovery file (never in the state
        # checkpoint) before the close is sent, and
        # presented again at recovery. The hand
        # records only its hash, so a caller that
        # knows this tool's owner name but does not
        # hold this checkpoint cannot undo the
        # close.
        record["dup_nonce"] = secrets.token_hex(16)
        record["dup_refusals"] = 0
        if checkpoint is None:
            return True
        try:
            checkpoint()
        except OSError:
            return False
        return True

    def clear_intent():
        if record is None:
            return
        record["dup_undo"] = None
        record["dup_survivor"] = None
        record["dup_since"] = None
        record["dup_until"] = None
        record["dup_nonce"] = None
        record["dup_witness"] = None
        record["dup_reopen_witness"] = None
        record["dup_handoff"] = None
        record["dup_refusals"] = 0
        if checkpoint is not None:
            try:
                checkpoint()
            except OSError:
                pass  # the run's final save still carries it; a stale intent only re-reconciles

    def keep_witness(result, number):
        # The close PATCH's witness rides beside the
        # checkpointed pair, so recovery can attribute
        # a retitled target's closure to this close —
        # title and stamp together, never the title
        # alone. The reopen PATCH's witness rides the
        # same way when an undo reopened the target
        # but its compensating close is still owed:
        # it names the open state that reopen made,
        # so recovery hands that state to an operator
        # instead of retiring the pair over it.
        if record is None or result is None:
            return
        witness = {key: result[key] for key in ("witness_title", "witness_closed_at")
                   if isinstance(result.get(key), str) and result[key]}
        if witness:
            record["dup_witness"] = {"target": number, **witness}
        reopen_witness = {key: result[key] for key in ("reopen_witness_title",
                                                       "reopen_witness_updated_at")
                          if isinstance(result.get(key), str) and result[key]}
        if reopen_witness:
            record["dup_reopen_witness"] = {"target": number, **reopen_witness}
        if witness or reopen_witness:
            # Persist the witness now, not at the run's
            # final save: a stop before that save would
            # lose it, and the next run's recovery would
            # present the older checkpoint without the
            # witness that attributes this close.
            if checkpoint is not None:
                try:
                    checkpoint()
                except OSError:
                    pass  # the run's final save still carries it

    # One re-list and at most one close per round, bounded so a
    # listing that keeps changing cannot spin this run forever;
    # whatever is left stays pending for the next run.
    for _round in range(len(matches) + 2):
        if login is not None:
            found, fresh = find_asks(lane, since, login)
            if found == "unreadable":
                errors.append(f"{lane}: duplicate cleanup could not re-verify the survivor; still pending")
                break
            if found == "absent":
                kept, kept_stale, kept_created, kept_nonce = None, False, None, None
                remaining = 0  # nothing stands; there is no duplicate to close
                break
            matches = fresh
            kept, kept_stale, kept_created, kept_nonce = matches[0]
            if len(matches) <= 1:
                remaining = 0
                # The fresh singleton can be the pending
                # create's own issue even when the listing
                # reconciliation started from showed only
                # other asks: judge the refund against it
                # before returning it as the survivor, or
                # the caller settles the attempt against
                # the hand's ledger as `opened` and clears
                # its identity with the attempt still
                # charged. A singleton with no matching
                # nonce owes no refund and closes nothing;
                # a refund that cannot be saved keeps the
                # debt pending through `refund_ok`.
                if record is not None and not settle_pending_refund(record, matches, checkpoint):
                    refund_ok = False
                    errors.append(f"{lane}: the pending refund could not be saved; cleanup still pending")
                break
            if record is not None and not settle_pending_refund(record, matches, checkpoint):
                refund_ok = False
                errors.append(f"{lane}: the pending refund could not be saved; no duplicate closed")
                remaining = max(1, len(matches) - 1)
                break
        survivor, number = matches[0][0], matches[1][0]
        if login is None or record is None:
            # A survivor close must name the classification
            # it was selected under and carry its
            # checkpoint window, owner and nonce: without
            # the verified login or the record that holds
            # the checkpoint, this close cannot be bound
            # to its ask family, so it stays pending.
            errors.append(f"{lane}: duplicate cleanup could not bind the close to its ask; still pending")
            remaining = max(1, len(matches) - 1)
            break
        if not checkpoint_intent(number, survivor):
            errors.append(f"{lane}: duplicate cleanup could not be checkpointed; no duplicate closed")
            remaining = max(1, len(matches) - 1)
            break
        # This job is the recovery owner of every close it
        # checkpoints: the hand records it on the close
        # intent and refuses a later recovery from any
        # other caller, so the name rides with the close
        # and with its recovery alike. The checkpoint
        # nonce rides with it too: the hand keeps only
        # its hash, and recovery must present the nonce
        # itself, so the name alone never undoes this
        # close.
        body = {"repo": REPO, "number": number, "survivor": survivor,
                "recovery_owner": "outage-asks"}
        if record is not None and record.get("dup_nonce"):
            body["recovery_nonce"] = record["dup_nonce"]
        if record is None or record.get("dup_commented") != number:
            # A close whose deadline tripped after its comment
            # posted leaves that comment public on this
            # duplicate; naming it here keeps the retry from
            # posting the same words twice.
            body["comment"] = (f"Closing this duplicate outage ask: #{survivor} is the open ask "
                               f"for the {lane} lane, and one open ask per lane is the rule. "
                               "The fix is still asked for there.")
        if login is not None:
            body["expect_title_prefix"] = PREFIXES[lane]
            body["expect_creator"] = login
        if record is not None and record.get("dup_since"):
            # The checkpoint window rides with the close
            # itself, not only with its recovery: the broker
            # refuses a close queued past the window and the
            # hand re-checks the deadline before its PATCH,
            # so a late close never lands outside the window
            # recovery is entitled to undo.
            body["close_not_before"] = record["dup_since"]
            if record.get("dup_until"):
                body["close_not_after"] = record["dup_until"]
        result, _, close_refused, _, _ = gh_call("close-issue", body)
        window_until = parse_time(record.get("dup_until")) if record is not None else None
        window_passed = window_until is not None and now() > window_until
        if result is not None and result.get("close_not_sent") and result.get("ledger_unwritable"):
            # Nothing was sent because the hand could not
            # record the close intent — a ledger failure,
            # not a passed window. The unsent pair clears
            # and cleanup stays pending for a later run;
            # re-listing and checkpointing a fresh window
            # here would only repeat the same refusal
            # against a ledger that is still unwritable.
            # The fresh-window retry below stays reserved
            # for an actual deadline refusal.
            errors.append(f"{lane}: duplicate ask #{number} was not closed: the hand could not "
                          f"record its intent (ledger unwritable); cleanup still pending")
            _deferred_cleanup.add(lane)
            if record is not None and result.get("comment_posted"):
                record["dup_commented"] = number
            clear_intent()
            remaining = max(1, len(matches) - 1)
            break
        if (result is not None and result.get("close_not_sent")) or (close_refused and window_passed):
            # Nothing was sent: the close's deadline passed
            # in the broker's queue (its refusal, beside a
            # window this run can see has passed) or at the
            # hand's PATCH gate. The intent clears and the
            # next round re-lists and checkpoints a fresh
            # window; no recovery is owed for a close that
            # never left. A refusal beside a live window is
            # some other definitive refusal and keeps the
            # checkpointed intent below.
            errors.append(f"{lane}: duplicate ask #{number} was not closed: its checkpoint "
                          f"window passed before the close could be sent; re-listing")
            if record is not None and result is not None and result.get("comment_posted"):
                record["dup_commented"] = number
            clear_intent()
            if login is None:
                remaining = max(1, len(matches) - 1)
                break
            continue
        if result is not None and result.get("target_restored"):
            # The close hit a repurposed issue and the
            # hand restored it open: that is a
            # restoration to report and re-list from,
            # never a duplicate counted as closed.
            errors.append(f"{lane}: ask #{number} was retitled before its duplicate close "
                          f"landed and has been restored open; re-listing")
            clear_intent()
            if login is None:
                remaining = max(1, len(matches) - 1)
                break
            continue
        if result is not None and result.get("classification_changed") \
                and (result.get("reopen_failed") or result.get("undo_unconfirmed")) \
                and not result.get("survivor_closed"):
            # A post-close result the hand could not
            # settle: the repurposed issue may remain
            # closed by this pair's close, so the
            # checkpointed intent stays for recovery
            # instead of clearing as a pre-close
            # refusal.
            errors.append(f"{lane}: ask #{number} was retitled during its duplicate close "
                          f"and restoring it is unconfirmed; recovery pending")
            keep_witness(result, number)
            remaining = max(1, len(matches) - 1)
            break
        if result is not None and result.get("target_unverified") and result.get("close_unconfirmed"):
            # A post-close result the close reply could
            # not verify against its classification: the
            # PATCH was sent, so the checkpointed intent
            # (and the PATCH witness) stays for recovery
            # instead of clearing as a pre-close refusal.
            errors.append(f"{lane}: duplicate ask #{number} close could not be "
                          f"verified against its classification; recovery pending")
            keep_witness(result, number)
            remaining = max(1, len(matches) - 1)
            break
        if result is not None and result.get("classification_changed") and not result.get("reopened") and not result.get("survivor_closed"):
            # The pair no longer matches the classification
            # this listing selected under (a retitle between
            # listing and close): nothing closed. Re-listing
            # re-selects under the fresh classification.
            errors.append(f"{lane}: ask #{number} or #{survivor} no longer reads as this lane's ask; re-listing")
            clear_intent()
            if login is None:
                remaining = max(1, len(matches) - 1)
                break
            continue
        if result is not None and result.get("close_unconfirmed"):
            if result.get("target_unverified"):
                # The close reply carried no usable
                # classification and the target read
                # could not settle it: nothing proves
                # the duplicate closed as this lane's
                # ask, so the checkpoint stays for
                # recovery rather than clearing as a
                # confirmed cleanup.
                errors.append(f"{lane}: duplicate ask #{number} close could not be "
                              f"verified against its classification; recovery pending")
                keep_witness(result, number)
                remaining = max(1, len(matches) - 1)
                break
            if not result.get("survivor_closed"):
                # The duplicate is closed and the survivor
                # stands, whoever's close it was: the outcome
                # cleanup wanted holds, so the intent clears
                # and re-listing confirms the survivor.
                errors.append(f"{lane}: duplicate ask #{number} closed without a usable reply; #{survivor} stands")
                closed.append(number)
                if record is not None and record.get("dup_commented") == number:
                    record["dup_commented"] = None
                clear_intent()
                if login is None:
                    matches = [match for match in matches if match[0] != number]
                    kept, kept_stale, kept_created, kept_nonce = matches[0]
                    remaining = max(0, len(matches) - 1)
                    if remaining == 0:
                        break
                continue
            # Both may be closed and the close cannot be
            # attributed: the checkpointed intent stays, so
            # recovery (not an empty listing) decides next.
            errors.append(f"{lane}: duplicate ask #{number} may have closed without a usable reply "
                          f"and #{survivor} no longer stands; recovery pending")
            remaining = max(1, len(matches) - 1)
            break
        if result is not None and result.get("survivor_closed"):
            # The survivor closed between the listing and the
            # hand's check: this duplicate is the ask that
            # stands now. Re-listing promotes it; nothing was
            # closed or commented on. A reopen that failed —
            # or a confirmed reopen whose undo stands
            # unconfirmed because the issue no longer reads
            # as the selected ask — keeps the checkpointed
            # intent: the undo is still owed and recovery
            # retries it with a fresh read.
            if result.get("duplicate_comment_failed"):
                errors.append(f"{lane}: the duplicate comment for #{number} failed before its close was undone")
            if result.get("reopen_failed"):
                errors.append(f"{lane}: ask #{number} could not be reopened after #{survivor} closed; recovery pending")
                remaining = max(1, len(matches) - 1)
                break
            if result.get("operator_handoff"):
                # The undo reopened the target but its
                # compensating close could not be
                # attributed: the open state is handed
                # to an operator with its reopen
                # witness persisted, and the pair stays
                # owed — never retired over an open
                # state recovery cannot attribute.
                keep_witness(result, number)
                if record is not None:
                    record["dup_handoff"] = True
                errors.append(f"{lane}: ask #{number} was reopened after #{survivor} closed "
                              f"and its compensating close is handed to an operator; recovery pending")
                remaining = max(1, len(matches) - 1)
                break
            if result.get("undo_unconfirmed"):
                errors.append(f"{lane}: ask #{number} was reopened after #{survivor} closed "
                              f"but no longer reads as the selected ask; recovery pending")
                remaining = max(1, len(matches) - 1)
                break
            errors.append(f"{lane}: ask #{survivor} closed before duplicate #{number} "
                          f"could close; #{number} stands")
            clear_intent()
            if login is None:
                kept, kept_stale, kept_created, kept_nonce = matches[1]
                remaining = max(0, len(matches) - 2)
                break
            continue
        if result is None or result.get("dry_run"):
            if result is not None:
                clear_intent()  # a rehearsal sent no close; no recovery is owed
            errors.append(f"{lane}: duplicate ask #{number} could not be closed; #{survivor} stands")
            remaining = max(1, len(matches) - 1)
            break
        closed.append(number)
        if record is not None and record.get("dup_commented") == number:
            record["dup_commented"] = None
        clear_intent()
        if login is None:
            matches = [match for match in matches if match[0] != number]
            kept, kept_stale, kept_created, kept_nonce = matches[0]
            remaining = max(0, len(matches) - 1)
            if remaining == 0:
                break
    else:
        remaining = max(1, len(matches) - 1)
    return kept, kept_stale, kept_created, kept_nonce, closed, remaining, refund_ok


def expired_unsent_refund(record):
    """Settle a pending attempt whose create answer was lost.

    Returns True when the attempt was refunded, False when
    it was settled as a failed open (marks cleared either
    way), and None when the settlement could not be read
    and the pending marks stay for the next run.

    Only an unanswered create can refund here, and only
    on ledger evidence, never on the empty listing
    alone: the hand may have sent the create, GitHub may
    have rejected it, and the reply may still have been
    lost — the listing cannot tell that from a create
    refused unsent past its `not_after`, and refunding
    both lets repeated lost replies keep the charged
    count below MAX_ATTEMPTS forever. An unanswered
    create is `pending_outcome` "unknown" — saved with
    the write-ahead checkpoint itself, so a stop between
    that checkpoint and the CLI starting still records
    it — or a legacy mark with no outcome at all, which
    likewise recorded no answer. The hand writes an
    intent row before every create POST and ledgers the
    outcome under its nonce-bearing title (opened,
    failed, or not-sent), so after the whole pending
    window plus skew — past the hand's own time limit —
    `create-outcome` settles it: `not_sent` refunds,
    `no_record` refunds (no intent row exists, so the
    create never reached the hand), and `failed` or
    `uncertain` keeps the attempt charged (sent and
    rejected, or an intent whose completion record
    was lost — the POST may have been sent).
    `opened` settles as the successful create it
    proves, exactly as a received success reply
    would: the attempt refunds, and the confirmed
    issue is recorded so the normal closure and
    acknowledgement rules judge its close — an issue
    a person closed before the next listing is a
    closure to answer, not a failed open. Before the window passes the
    create may still land, so an unanswered attempt is
    not settled at all yet. An answered create never
    refunds here: the hand attempted it and its attempt
    stands."""
    asked_at = parse_time(record.get("pending_since"))
    window_passed = (asked_at is not None and now() > asked_at + dt.timedelta(
        seconds=PENDING_WINDOW_SECONDS + PENDING_SKEW_SECONDS))
    refund = False
    if record.get("pending_outcome") in ("unknown", None):
        if asked_at is not None and not window_passed:
            return None  # too early to judge: the marks stay; a later run settles it
        # A mark with no pending time at all names no
        # window the ledger could be judged past: it
        # settles as a failed open below, unrefunded.
        nonce = record.get("pending_nonce") if asked_at is not None else None
        if not nonce:
            # A legacy mark with no nonce names no ledger
            # row: no evidence, so no refund.
            pass
        else:
            result, _, _, _, answered = gh_call(
                "create-outcome", {"repo": REPO, "nonce": nonce})
            outcome = result.get("outcome") if isinstance(result, dict) else None
            if not answered or outcome not in ("opened", "failed", "not_sent", "no_record", "uncertain"):
                return None  # unreadable: the marks stay; the next run asks again
            refund = outcome in ("not_sent", "no_record", "opened")
            if outcome == "opened":
                number = result.get("number") if isinstance(result, dict) else None
                if isinstance(number, int):
                    record["issue"] = number
                    record["phase"] = "asked"
                    record["adopted_stale"] = False
    if refund:
        record["attempts"] = max(0, record.get("attempts", 0) - 1)
    record["pending_open"] = False
    record["pending_since"] = None
    record["pending_nonce"] = None
    record["pending_outcome"] = None
    return refund


def settle_pending_refund(record, matches, checkpoint=None):
    """Refund the pending attempt when ANY standing match is
    its own issue; True when the refund was settled (or none
    was owed), False when it was owed but could not be saved.

    Provenance is judged against every match, not only the
    survivor: a create that committed and lost its reply can
    stand beside an older racing ask, and duplicate cleanup
    closes the younger one — checking only the survivor
    would discard the nonce-bearing issue and charge the
    successful create as a failure, spending a budget that
    should still allow a replacement. Survivor selection is
    untouched: the oldest ask still stands, refunded or not.
    The refund is checkpointed before any duplicate closes,
    so the evidence is never discarded ahead of the saving;
    when the checkpoint fails the caller closes nothing this
    run and the debt stays pending."""
    if not record.get("pending_open"):
        return True
    if not any(pending_produced(record, created, nonce)
               for _number, _stale, created, nonce in matches):
        return True
    attempts = record.get("attempts", 0)
    since, nonce = record.get("pending_since"), record.get("pending_nonce")
    outcome = record.get("pending_outcome")
    record["attempts"] = max(0, attempts - 1)
    record["pending_open"] = False
    record["pending_since"] = None
    record["pending_nonce"] = None
    record["pending_outcome"] = None
    if checkpoint is not None:
        try:
            checkpoint()
        except OSError:
            # The refund exists only in memory; closing the
            # nonce-bearing duplicate now would destroy the
            # evidence a later run needs to refund it again.
            record.update(attempts=attempts, pending_open=True,
                          pending_since=since, pending_nonce=nonce,
                          pending_outcome=outcome)
            return False
    return True


def cleanup_duplicates(lane, record, login, errors, checkpoint=None):
    """Retry an owed duplicate cleanup, whatever the lane's
    health: re-list, close only asks beyond the oldest, and
    clear `dup_pending` only when the listing proves at most
    one ask stands. An unreadable listing keeps the debt.

    A checkpointed `dup_undo` is reconciled first: it names
    the exact target an earlier close may have committed
    without its answer arriving, and the checkpoint window
    (`dup_since`..`dup_until`) that close was sent in. While
    it stands, an empty listing proves nothing about
    acknowledgement — the pair is recovered through the
    hand's `reopen_owed`, which reopens the target only when
    its survivor no longer stands as the same ask and the
    target's close is this tool's own, stamped inside that
    window. A target found open again, or a survivor still
    standing beside its closed duplicate, clears the
    intent: the close stands or never landed. A close the
    hand proves is not this tool's to undo (its
    `recovery_terminal`) retires the pair after
    `RECOVERY_RETIRE_AFTER` consecutive confirmations —
    recorded in `dup_retired` with the reason — so a
    person's closure cannot block fresh asks forever, while
    an ambiguous failure keeps the obligation and resets
    the count."""
    found, matches = find_asks(lane, record.get("since"), login)
    if found == "unreadable":
        # An unreadable run confirms nothing about the
        # pair, so it breaks the terminal-refusal streak
        # like every other nonterminal answer: retirement
        # needs consecutive confirmations, and a terminal
        # refusal after this run must not retire the pair
        # on two confirmations that were never consecutive.
        # The pair itself is retained.
        if record.get("dup_refusals"):
            record["dup_refusals"] = 0
            if checkpoint is not None:
                try:
                    checkpoint()
                except OSError:
                    pass  # the run's final save still carries the reset
        errors.append(f"{lane}: duplicate cleanup could not read the listing; still pending")
        return
    owed = record.get("dup_undo")
    if owed is not None:
        survivor = record.get("dup_survivor")

        def clear_pair():
            record["dup_undo"] = None
            record["dup_survivor"] = None
            record["dup_since"] = None
            record["dup_until"] = None
            record["dup_nonce"] = None
            record["dup_witness"] = None
            record["dup_reopen_witness"] = None
            record["dup_handoff"] = None
            record["dup_refusals"] = 0

        if found == "found" and any(match[0] == owed for match in matches):
            # The owed target itself stands listed as a
            # matching ask: the close never landed or
            # was undone, and nothing is owed.
            clear_pair()
        elif survivor is None:
            record["dup_undo"] = None
            record["dup_nonce"] = None
        else:
            body = {"repo": REPO, "number": owed, "survivor": survivor, "reopen_owed": True,
                    "recovery_owner": "outage-asks"}
            witness = record.get("dup_witness")
            if isinstance(witness, dict) and witness.get("target") == owed:
                # The close PATCH's witness, so the hand
                # can attribute a retitled target's
                # closure to this pair's close instead
                # of retiring it unconfirmed. Title and
                # stamp are one witness from one reply:
                # an incomplete pair (a checkpoint from
                # before the pair rule) names nothing
                # the hand can attribute, so it is not
                # presented and the pair settles on the
                # ordinary attribution checks.
                if all(isinstance(witness.get(key), str) and witness[key]
                       for key in ("witness_title", "witness_closed_at")):
                    body["witness_title"] = witness["witness_title"]
                    body["witness_closed_at"] = witness["witness_closed_at"]
            reopen_witness = record.get("dup_reopen_witness")
            if isinstance(reopen_witness, dict) and reopen_witness.get("target") == owed:
                # The reopen PATCH's witness: the open
                # state an undo made whose compensating
                # close is still owed. Title and update
                # stamp together, as with the close
                # witness; an incomplete pair names
                # nothing the hand can attribute.
                if all(isinstance(reopen_witness.get(key), str) and reopen_witness[key]
                       for key in ("reopen_witness_title", "reopen_witness_updated_at")):
                    body["reopen_witness_title"] = reopen_witness["reopen_witness_title"]
                    body["reopen_witness_updated_at"] = reopen_witness["reopen_witness_updated_at"]
            if record.get("dup_nonce"):
                # The checkpoint's nonce proves this
                # recovery holds the checkpoint the
                # close was sent under; the hand
                # compares it against the hash its
                # intent row recorded. A pair
                # checkpointed before nonces existed
                # presents none, and the hand ends it
                # terminally with a replacement owed
                # instead of undoing on the name.
                body["recovery_nonce"] = record["dup_nonce"]
            if record.get("dup_since"):
                body["close_not_before"] = record["dup_since"]
                # A pair checkpointed before windows were
                # recorded still names its floor; its ceiling
                # is the same fifteen minutes the close could
                # have landed in. A pair with no checkpoint
                # time at all sends no window: the hand
                # refuses its unidentified close terminally
                # rather than undoing a close it cannot tie
                # to this checkpoint.
                until = record.get("dup_until")
                if not until:
                    floor = parse_time(record["dup_since"])
                    until = fmt_time(floor + dt.timedelta(seconds=CLOSE_WINDOW_SECONDS)) if floor else None
                if until:
                    body["close_not_after"] = until
            if login is not None:
                body["expect_title_prefix"] = PREFIXES[lane]
                body["expect_creator"] = login
            result, _, close_refused, _, _ = gh_call("close-issue", body)
            if result is not None and result.get("operator_handoff"):
                # The pair's close hit a repurposed issue
                # that stands open again under the witness
                # title: it is not this lane's ask
                # restored, and no retry settles what it
                # is now. The pair stays owed for an
                # operator, recorded as handed off, and
                # never counts toward retirement.
                record["dup_refusals"] = 0
                record["dup_handoff"] = True
                target_state = result.get("target_state")
                if target_state == "closed":
                    stands = ("stands closed under its new title; an operator must "
                              "decide whether to reopen it")
                elif target_state == "open":
                    stands = "stands open under its new title"
                else:
                    stands = ("its current state could not be confirmed; an operator "
                              "must verify whether it stands open or closed")
                errors.append(f"{lane}: ask #{owed} was retitled as its duplicate close "
                              f"landed and {stands}; handed to an operator")
                return
            if result is not None and result.get("undo_unconfirmed") \
                    and not result.get("recovery_terminal") and not result.get("restore_owed"):
                # The reopen stands but its undo could
                # not be confirmed against the ask's
                # classification: the pair stays owed
                # until a later run settles it, instead
                # of adopting an issue that may no
                # longer read as this lane's ask. This
                # is a transient, nonterminal answer,
                # so the refusal count resets as on
                # the ambiguous path below: retirement
                # needs consecutive terminal
                # confirmations, and a transient
                # failure between two of them must not
                # let the pair retire on two
                # nonconsecutive ones. The message
                # names the confirmed reopen apart
                # from the unconfirmed undo when the
                # hand confirmed the reopen itself.
                record["dup_refusals"] = 0
                if result.get("reopened"):
                    errors.append(f"{lane}: ask #{owed} reopened, but its undo is unconfirmed; "
                                  "its duplicate recovery stays pending")
                else:
                    errors.append(f"{lane}: ask #{owed} reopen is unconfirmed; its duplicate recovery stays pending")
                return
            if result is not None and (result.get("reopened") or result.get("target_open")):
                clear_pair()
                # The reopen may have landed beside another
                # matching ask (the listing this run read
                # predates it), so duplicate cleanup stays
                # owed: `dup_pending` clears only when a
                # fresh listing and reconciliation confirm
                # at most one matching ask stands.
                record["dup_pending"] = True
                if record.get("phase") == "asked":
                    record["issue"] = owed
                    record["adopted_stale"] = False
                errors.append(f"{lane}: ask #{owed} reopened; its duplicate close had lost its survivor")
                return
            if result is not None and result.get("operator_handoff_settled") \
                    and result.get("left_open"):
                # An operator reopened the repurposed
                # ask and left it open under its new
                # title: that decision settles the
                # handoff, so the pair releases and a
                # still-down lane files a replacement
                # ask this run. The operator settled
                # the repurposed issue, not the lane:
                # this is the tool's own notification
                # loss, never the person's
                # acknowledgement of the outage, so —
                # as on the restore path below — the
                # retirement is recorded and the lane's
                # one replacement is restored instead of
                # letting the asked-state branch read
                # the missing ask as acknowledged. The
                # failed-open budget is untouched: a
                # lane whose attempts are spent still
                # stops at ask_failed.
                record["dup_retired"] = {"target": owed, "survivor": survivor,
                                         "reason": "operator_left_open", "at": fmt_time(now())}
                clear_pair()
                record["dup_pending"] = len(matches) > 1
                record["reopens"] = 0
                if checkpoint is not None:
                    try:
                        checkpoint()
                    except OSError:
                        pass  # the run's final save still carries it
                errors.append(f"{lane}: ask #{owed} stands open under its new title "
                              "by an operator's decision; the pair is released")
                return
            if result is not None and result.get("already_closed"):
                clear_pair()
            elif result is not None and result.get("restore_owed"):
                # The hand proved from the complete history
                # that the standing closure can never be
                # attributed to this tool's close, so no
                # retry can ever reopen it — but the ask
                # it may have taken is this tool's own
                # loss, not a person's acknowledgement.
                # Retire the pair at once (the proof is
                # permanent, not a count of confirmations)
                # and restore the lane's replacement
                # budget, so a still-down lane files a
                # fresh ask this run instead of losing its
                # last standing notification behind an
                # unattributed closure. The target itself
                # is never reopened.
                record["dup_retired"] = {"target": owed, "survivor": survivor,
                                         "reason": "restore_replacement", "at": fmt_time(now())}
                clear_pair()
                # Retiring this pair settles only this
                # pair: another matching ask may still
                # stand beside the replacement, so
                # duplicate cleanup stays owed while
                # this run's listing holds more than
                # the one ask the replacement restores.
                record["dup_pending"] = len(matches) > 1
                record["reopens"] = 0
                if checkpoint is not None:
                    try:
                        checkpoint()
                    except OSError:
                        pass  # the run's final save still carries it
                errors.append(f"{lane}: ask #{owed} could not be attributed to this tool's close; "
                              "the pair retired so a fresh ask can stand in its place")
                return
            elif result is not None and result.get("recovery_terminal"):
                # The hand proved this close is not this
                # tool's to undo — a person's closure, one
                # outside the checkpoint window, a retitled
                # target, or no window to identify it by.
                # Retrying that refusal forever would block
                # fresh asks behind a pair nothing can
                # restore, so after RECOVERY_RETIRE_AFTER
                # consecutive confirmations the obligation
                # retires: the pair clears without reopening
                # anyone's issue, the retirement is recorded
                # with its reason, and the lane's ordinary
                # paths (one fresh ask, then acknowledgement)
                # judge the missing ask from there. An
                # ambiguous failure never counts toward this.
                reason = result.get("terminal_reason")
                reason = reason if isinstance(reason, str) and reason else "not_ours_to_undo"
                record["dup_refusals"] = record.get("dup_refusals", 0) + 1
                if record["dup_refusals"] >= RECOVERY_RETIRE_AFTER:
                    record["dup_retired"] = {"target": owed, "survivor": survivor,
                                             "reason": reason, "at": fmt_time(now())}
                    clear_pair()
                    # As on the restore path: retiring
                    # this pair does not prove the lane
                    # holds a single ask, so cleanup
                    # stays owed while the listing
                    # holds more than one match.
                    record["dup_pending"] = len(matches) > 1
                    if checkpoint is not None:
                        try:
                            checkpoint()
                        except OSError:
                            pass  # the run's final save still carries it
                    errors.append(f"{lane}: recovery of ask #{owed} retired ({reason}); "
                                  "the close is not this tool's to undo, so the pair no longer blocks a fresh ask")
                    return
                if checkpoint is not None:
                    try:
                        checkpoint()
                    except OSError:
                        pass  # the run's final save still carries the count
                errors.append(f"{lane}: ask #{owed} recovery refused as not this tool's close ({reason}, "
                              f"{record['dup_refusals']} of {RECOVERY_RETIRE_AFTER}); still pending")
                return
            else:
                # Ambiguous: the refusal count resets, so
                # retirement needs consecutive confirmations,
                # and the obligation stays for the next run.
                record["dup_refusals"] = 0
                errors.append(f"{lane}: ask #{owed} could not be recovered yet; still pending")
                return
    if found == "absent" or len(matches) <= 1:
        if found == "found" and not settle_pending_refund(record, matches, checkpoint):
            errors.append(f"{lane}: the pending refund could not be saved; cleanup still pending")
            return
        record["dup_pending"] = False
        if found == "found" and record.get("phase") == "asked":
            record["issue"] = matches[0][0]
            record["adopted_stale"] = matches[0][1]
        return
    if not settle_pending_refund(record, matches, checkpoint):
        errors.append(f"{lane}: the pending refund could not be saved; no duplicate closed")
        return
    kept, kept_stale, _created, _nonce, _closed, remaining, refund_ok = reconcile_duplicates(
        lane, matches, errors, record.get("since"), login, record=record, checkpoint=checkpoint)
    record["dup_pending"] = remaining > 0 or record.get("dup_undo") is not None or not refund_ok
    if kept is None:
        # No ask stands: the tracked issue is closed, not a
        # survivor. The record keeps naming it as the tracked
        # ask, so a down run reads its close as the person's
        # acknowledgement path, never as an open ask.
        return
    if record.get("phase") == "asked":
        record["issue"] = kept
        record["adopted_stale"] = kept_stale


def pending_produced(record, created, nonce=None):
    """Whether an adopted ask can be the pending create's own
    issue. Provenance first: when the pending attempt carries
    its nonce, only an ask whose title carries that same mark
    refunds it — another writer's ask inside the time window
    is adopted as the lane's ask all the same, but it does
    not refund a create it did not come from, so three failed
    opens stay spent. A state written before nonces existed
    carries no mark to test, so its adoption still refunds on
    the window alone — that era cannot prove the ask foreign.
    A matching nonce is provenance by itself: the mark is a
    fresh 64-bit value only this create carried, so its ask
    refunds however late the reconciliation reads it — a
    create that queued behind the broker, landed near its
    deadline and lost its reply is still this attempt's own
    issue when a later run finds it. Only the lower bound
    still applies to a nonce match: an ask stamped before
    the write-ahead mark (beyond clock skew) cannot be the
    create that mark preceded. The window's upper bound
    remains for the no-nonce era, whose only evidence is
    timing."""
    pending_nonce = record.get("pending_nonce")
    if pending_nonce is not None and nonce != pending_nonce:
        return False
    asked_at = parse_time(record.get("pending_since"))
    if asked_at is None:
        return True
    if created is None:
        return False
    delta = (created - asked_at).total_seconds()
    if pending_nonce is not None:
        return delta >= -PENDING_SKEW_SECONDS
    return -PENDING_SKEW_SECONDS <= delta <= PENDING_WINDOW_SECONDS


def ask_body(lane, evidence):
    return (f"My outage-asks tool found the {lane} lane down: {evidence}.\n\n"
            f"{ACTIONS[lane]}\n\n"
            "I will stop asking once this lane recovers.")


def try_ask(lane, record, evidence, facts, login, errors, opened, allow_write=True, checkpoint=None, at=None):
    if record.get("dup_undo") is not None:
        # A checkpointed close is still unreconciled: its
        # pair may both be closed by this tool's own hand.
        # Spending the replacement allowance, stopping on
        # spent attempts, or reading the closure as the
        # person's acknowledgement would all misread that
        # loss as the person's decision. Cleanup already
        # retried recovery this run; the next run retries.
        errors.append(f"{lane}: recovery of ask #{record['dup_undo']} is still pending; nothing opened")
        return
    found, matches = find_asks(lane, record.get("since"), login)
    if found == "found":
        number, stale, created, nonce = matches[0]
        # The refund is judged against every match before any
        # duplicate closes: this create's own issue may be the
        # younger duplicate cleanup is about to discard, and
        # its nonce is the evidence. When the refund cannot be
        # saved, nothing closes this run.
        settled = settle_pending_refund(record, matches, checkpoint)
        if not settled:
            errors.append(f"{lane}: the pending refund could not be saved; no duplicate closed")
            record["dup_pending"] = True
        if len(matches) > 1:
            if allow_write and settled:
                number, stale, created, nonce, _closed, remaining, refund_ok = reconcile_duplicates(
                    lane, matches, errors, record.get("since"), login, record=record, checkpoint=checkpoint)
                settled = settled and refund_ok
                record["dup_pending"] = remaining > 0 or record.get("dup_undo") is not None or not refund_ok
            else:
                # The write cap forbids closing here, but the
                # cleanup is still owed: it stays pending for a
                # later run, recovered or not.
                record["dup_pending"] = True
        else:
            # A failed refund checkpoint stays eligible for
            # retry: clearing the debt here would strand the
            # pending attempt behind a single standing ask
            # that no later run re-judges.
            record["dup_pending"] = not settled
        if number is None:
            # The freshest complete listing proves no ask
            # stands: every ask it first showed closed before
            # reconciliation finished. Nothing is adopted and
            # no closed issue is saved as the survivor; a
            # pending create never landed (or landed and was
            # closed), so its attempt stands.
            if record.get("dup_undo") is not None:
                record["dup_pending"] = True
                errors.append(f"{lane}: recovery of ask #{record['dup_undo']} is still pending; nothing adopted")
                return
            record["dup_pending"] = False
            record["issue"] = None
            if record.get("pending_open"):
                if expired_unsent_refund(record) is None:
                    # The ledger could not be read (or the
                    # window has not passed): the marks stay
                    # and the settlement is still owed.
                    record["dup_pending"] = True
                if record.get("attempts", 0) >= MAX_ATTEMPTS and record.get("phase") == "down":
                    record["phase"] = "ask_failed"
                elif record.get("attempts", 0) < MAX_ATTEMPTS and record.get("phase") == "ask_failed":
                    # The refund dropped the lane under the
                    # cap: it may ask again next run.
                    record["phase"] = "down"
            errors.append(f"{lane}: every ask closed before duplicate cleanup finished; no ask stands")
            return
        if record.get("pending_open"):
            # No standing match carried this attempt's nonce
            # (settle_pending_refund judged them all above):
            # the adopted ask came from another writer, so the
            # pending attempt stands as a failed open. When
            # the refund's save failed, the marks stay for the
            # next run instead of clearing here.
            if settled and expired_unsent_refund(record) is None:
                # The ledger could not be read: the pending
                # marks stay for the next run's settlement
                # instead of clearing behind the adopted ask.
                record["dup_pending"] = True
        record["issue"] = number
        record["phase"] = "asked"
        record["adopted_stale"] = stale
        return
    if found == "unreadable":
        errors.append(f"{lane}: open-issue search could not prove absence; nothing opened")
        return
    if record.get("pending_open"):
        # A complete listing proves the interrupted create never
        # landed, and no duplicate is owed — the same listing
        # proves at most one ask stands. The attempt stands as
        # a failed open, unless the hand's ledger proves the
        # create never sent: an outcome the CLI never saw,
        # judged after the whole pending window passed,
        # refunds it (see expired_unsent_refund).
        settled_refund = expired_unsent_refund(record)
        record["dup_pending"] = False
        if settled_refund is None:
            # The ledger could not be read: the pending
            # marks stay, and no new create may overwrite
            # the nonce the next run still needs.
            errors.append(f"{lane}: the lost create's outcome could not be read; nothing opened")
            return
        if record.get("phase") == "asked":
            # The ledger confirmed the lost create
            # opened, and the listing proves it no
            # longer stands: a person closed it while
            # the lane is down. The normal closure
            # rules judge it — one fresh ask, a
            # second close is the acknowledgement —
            # never the failed-open budget.
            if record.get("attempts", 0) >= MAX_ATTEMPTS:
                record["phase"] = "ask_failed"
                return
            if record.get("reopens", 0) >= 1:
                record["phase"] = "acknowledged"
                return
            record.update(phase="down", issue=None, reopens=record.get("reopens", 0) + 1)
        if record.get("attempts", 0) >= MAX_ATTEMPTS:
            record["phase"] = "ask_failed"
            return
        if record.get("phase") == "ask_failed":
            # The refund left attempts under the cap: the
            # lane is retryable again. This run still
            # honours the caller's write cap below, so the
            # next down run opens the ask.
            record["phase"] = "down"
    if not allow_write:
        # The write cap stands, but the read above already ran: a
        # create whose answer was lost would have been adopted.
        return
    dup_pending_before = record.get("dup_pending", False)
    if checkpoint is not None:
        # Write-ahead: the counters only exist in the state file,
        # so the attempt (and a replacement already counted in
        # `reopens`) is saved durably BEFORE GitHub is asked to
        # create. An interruption after the create then adopts
        # the ask with the counters already spent, instead of
        # forgetting the replacement was used.
        record["attempts"] = record.get("attempts", 0) + 1
        record["pending_open"] = True
        record["pending_since"] = fmt_time(at) if at is not None else record.get("pending_since")
        record["pending_nonce"] = secrets.token_hex(8)
        # The outcome is part of the same checkpoint: until
        # an answer is recorded the create is unanswered,
        # so a stop between this save and the CLI starting
        # leaves a pending attempt settlement can still
        # judge against the hand's ledger instead of
        # clearing it unrefunded for want of an outcome.
        record["pending_outcome"] = "unknown"
        # Duplicate verification is owed from the moment this
        # create can commit, not from the post-create listing:
        # a same-account create racing this one, a lost reply,
        # or a stop before the final save must not strand two
        # asks with no cleanup debt recorded. The mark clears
        # only on a definitive no-write answer or a complete
        # listing proving at most one ask stands.
        record["dup_pending"] = True
        try:
            checkpoint()
        except OSError as exc:
            record["attempts"] -= 1
            record["pending_open"] = False
            record["pending_since"] = None
            record["pending_nonce"] = None
            record["pending_outcome"] = None
            record["dup_pending"] = False
            errors.append(f"{lane}: state could not be checkpointed before opening ({exc}); nothing opened")
            return
    nonce = record.get("pending_nonce") or secrets.token_hex(8)
    if record.get("pending_open"):
        record["pending_nonce"] = nonce
    title = TITLES[lane].format(date=facts.get("silent_since") or record.get("silent_since") or "")
    title = f"{title} [oa:{nonce}]"
    create_body = {"repo": REPO, "title": title, "body": ask_body(lane, evidence)}
    asked_at = parse_time(record.get("pending_since")) or at
    if asked_at is not None:
        # The create carries its own execution deadline, the
        # end of the pending window it was checkpointed in:
        # a create queued behind the broker past that point
        # is refused unsent by the hand instead of publishing
        # an ask on outage evidence that may already have
        # recovered, and the refusal is definitive — nothing
        # landed, so the attempt is restored below rather
        # than spent.
        create_body["not_after"] = fmt_time(asked_at + dt.timedelta(seconds=PENDING_WINDOW_SECONDS))
    result, _, refused, started, answered = gh_call("open-issue", create_body)
    if not started:
        # The run's deadline left only the save margin
        # after the write-ahead checkpoint, so no create
        # was ever sent: the pre-counted attempt and the
        # pending marks are restored, and the restoration
        # is checkpointed so the state file does not keep
        # charging a create that never began. This is not
        # an uncertain failed create — nothing may have
        # landed — so the lane keeps its remaining attempts
        # for the next run instead of going `ask_failed`.
        if record.get("pending_open"):
            record["attempts"] -= 1
            record["pending_open"] = False
            record["pending_since"] = None
            record["pending_nonce"] = None
            record["pending_outcome"] = None
        record["dup_pending"] = dup_pending_before
        if checkpoint is not None:
            try:
                checkpoint()
            except OSError:
                pass  # the run's final save still carries the restoration
        errors.append(f"{lane}: open-issue not started (the run deadline left only "
                      f"the save margin); no attempt charged")
        return "not_started"
    if result is not None and result.get("open_not_sent"):
        # The create reached the hand after its deadline —
        # it queued behind the broker while the outage
        # evidence aged — and the hand refused it unsent.
        # Nothing landed, definitively, so the pre-counted
        # attempt is restored exactly as for a create the
        # run deadline never started: the next run re-judges
        # the lane on fresh evidence instead of this run
        # publishing a stale ask or spending the budget on
        # a create that never began.
        if record.get("pending_open"):
            record["attempts"] -= 1
            record["pending_open"] = False
            record["pending_since"] = None
            record["pending_nonce"] = None
            record["pending_outcome"] = None
        record["dup_pending"] = dup_pending_before
        if checkpoint is not None:
            try:
                checkpoint()
            except OSError:
                pass  # the run's final save still carries the restoration
        why = ("the hand could not record the create's intent, so it sent nothing"
               if result.get("ledger_unavailable") else "its deadline passed while queued")
        errors.append(f"{lane}: open-issue not sent ({why}); no attempt charged")
        return "not_started"
    if result is not None and result.get("dry_run"):
        # The broker is rehearsing: GitHub received no create, so
        # the live retry budget is untouched.
        if record.get("pending_open"):
            record["attempts"] -= 1
            record["pending_open"] = False
            record["pending_since"] = None
            record["pending_nonce"] = None
            record["pending_outcome"] = None
        record["dup_pending"] = False  # a rehearsal sent no create; nothing to verify
        errors.append(f"{lane}: broker rehearsing (dry-run); ask not attempted")
        return
    if refused:
        # The broker refused before any GitHub write: this
        # create definitively did not land. The pending mark
        # clears now and the attempt stands, so a matching ask
        # another writer opens later is adopted without
        # refunding a create that never happened.
        if not record.get("pending_open"):
            record["attempts"] += 1
        record["pending_open"] = False
        record["pending_since"] = None
        record["pending_nonce"] = None
        record["pending_outcome"] = None
        record["dup_pending"] = False  # refused before any write: no duplicate can be ours
        errors.append(f"{lane}: open-issue refused (attempt {record['attempts']})")
        if record["attempts"] >= MAX_ATTEMPTS:
            record["phase"] = "ask_failed"
        return
    number = result.get("number") if result else None
    if result is None or type(number) is not int:
        # An unusable answer is not proof the create failed:
        # GitHub may have committed it while the reply was lost.
        # The pending mark stays, so the next complete listing
        # reconciles — finding the ask inside the pending window
        # un-counts this attempt, proving absence lets it stand.
        # Clearing the mark here would charge a landed create
        # as a failed open.
        if not record.get("pending_open"):
            record["attempts"] += 1
        # Whether the broker answered at all decides what a
        # later absent listing may conclude: an answered
        # error means the hand attempted the create, while
        # silence leaves open that it expired unsent.
        record["pending_open"] = True
        record["pending_outcome"] = "answered" if answered else "unknown"
        record["dup_pending"] = True  # the create may have committed beside a racing one
        errors.append(f"{lane}: open-issue failed (attempt {record['attempts']})")
        if record["attempts"] >= MAX_ATTEMPTS:
            record["phase"] = "ask_failed"
        return
    if record.get("pending_open"):
        record["attempts"] -= 1  # the attempt produced the ask
        record["pending_open"] = False
        record["pending_since"] = None
        record["pending_nonce"] = None
        record["pending_outcome"] = None
    record["issue"] = number
    record["phase"] = "asked"
    record["adopted_stale"] = False
    opened.append(number)
    # Another writer with this identity may have created a
    # matching ask between the absence check above and this
    # create. Read the listing again and keep the oldest ask
    # only; a listing that cannot be read, or a close that
    # fails, leaves the cleanup pending for the next run —
    # recovered or not.
    found, matches = find_asks(lane, record.get("since"), login)
    if found == "found" and len(matches) > 1:
        kept, kept_stale, _created, _nonce, closed, remaining, refund_ok = reconcile_duplicates(
            lane, matches, errors, record.get("since"), login, record=record, checkpoint=checkpoint)
        record["dup_pending"] = remaining > 0 or record.get("dup_undo") is not None or not refund_ok
        if kept is None and record.get("dup_undo") is not None:
            errors.append(f"{lane}: recovery of ask #{record['dup_undo']} is still pending; no ask stands yet")
        elif kept is None:
            # Both asks closed while reconciliation ran: no
            # duplicate is owed, and the ask just opened stays
            # the tracked one, so the next down run reads its
            # close through the acknowledgement path instead
            # of this run claiming an open survivor.
            record["dup_pending"] = False
            errors.append(f"{lane}: ask #{number} and its duplicate both closed during cleanup; no ask stands")
        elif kept != number:
            record["issue"] = kept
            record["adopted_stale"] = kept_stale
            if number in closed:
                opened.remove(number)
    elif found == "found":
        record["dup_pending"] = False
    elif found == "unreadable":
        record["dup_pending"] = True
        errors.append(f"{lane}: duplicate check after opening could not read the listing; cleanup pending")
    else:
        record["dup_pending"] = True
        errors.append(f"{lane}: duplicate check after opening found no ask standing; cleanup pending")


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
    global _RUN_END, _RUN_BUDGET
    _RUN_BUDGET = _run_budget_seconds()
    _deferred_cleanup.clear()
    _RUN_END = time.monotonic() + _RUN_BUDGET
    try:
        # The box's own stop instant, on the same
        # monotonic clock: this run starts after
        # the box, so its deadline is the earlier
        # of its budget and the box's stop.
        _RUN_END = min(_RUN_END, float(os.environ["BOX_DEADLINE_MONOTONIC"]))
    except (KeyError, ValueError):
        pass
    at = now()
    errors = []
    opened = []
    try:
        pulse = read_pulse()
    except PulseUnreadable as exc:
        lanes_out = {lane: {"status": "unknown", "since": None, "evidence": str(exc),
                            "issue": None, "attempts": 0} for lane in JUDGES}
        if not dry_run:
            # The work copy is what the mind reads: an unknown run
            # must replace a stale "up" there, not just print. No
            # lane was judged, but the run is unknown for every
            # lane, so it breaks any recovery streak the state
            # file holds — clean, unreadable, clean is not two
            # consecutive clean runs. Checkpointed duplicate
            # cleanup runs anyway: it is owed independently of
            # pulse, its listing needs only GitHub, and two asks
            # must not stand for as long as pulse fails. Nothing
            # opens here — opening needs lane evidence this run
            # does not have — and the identity, survivor and
            # refund checks inside the cleanup are unchanged.
            try:
                state, _rebuilt = load_state(own_dir() / "state.json", at)
                lane_order = _lane_order(state)
                # A streak marker from an earlier
                # unreadable-state run is consumed
                # here too: this path's reset and
                # save land the same break.
                changed = streak_marker_stands(own_dir() / "state.json")
                for record in state["lanes"].values():
                    if record.get("clean_runs"):
                        record["clean_runs"] = 0
                        changed = True
                # The rotated lane start persists with the
                # saves this path already makes (a broken
                # streak, owed cleanup): a pulse failure
                # that judged nothing and owes nothing
                # writes no state, exactly as before.
                if changed:
                    save_state(own_dir() / "state.json", state)
                    clear_streak_marker(own_dir() / "state.json")
                # The unknown result is saved before cleanup
                # waits on GitHub: slow cleanup (or the box's
                # time limit inside it) must not decide whether
                # the streak reset and the unknown report land.
                try:
                    write_work_copy(report(at, lanes_out, opened, [str(exc), *errors]))
                except OSError as write_exc:
                    print(f"outage-asks: work copy could not be written: {write_exc}", file=sys.stderr)
                # Recognised lanes only, as the readable path
                # iterates: an unknown lane name in the state
                # file must not reach cleanup (or lanes_out).
                owed = [lane for lane in lane_order
                        if isinstance(state["lanes"].get(lane), dict)
                        and state["lanes"][lane].get("dup_pending")]
                if owed:
                    # Owed cleanup spends GitHub time
                    # before the final save: persist
                    # the rotated lane start (and the
                    # streak reset) first, so a stop
                    # inside the first listing cannot
                    # hand the same first slot to
                    # the next run again.
                    save_state(own_dir() / "state.json", state)
                    changed = True
                    login = own_login(errors)
                    for lane in owed:
                        record = state["lanes"][lane]
                        cleanup_duplicates(
                            lane, record, login, errors,
                            checkpoint=lambda: save_state(own_dir() / "state.json", state))
                        lanes_out[lane]["issue"] = record.get("issue")
                        lanes_out[lane]["attempts"] = record.get("attempts", 0)
                    changed = True
                if changed:
                    save_state(own_dir() / "state.json", state)
            except OSError as state_exc:
                # The pulse failed and the state path
                # failed with it: when load_state is
                # what raised, the state file cannot
                # carry the streak reset this unknown
                # run owes, so the marker records it
                # exactly as the readable-pulse
                # unreadable-state path does. When a
                # later save is what raised, the
                # marker is consumed by the next
                # readable run after its reset save
                # and changes nothing else.
                try:
                    write_streak_marker(own_dir() / "state.json", at)
                except OSError as marker_exc:
                    print(f"outage-asks: recovery streak invalidation could not be saved: {marker_exc}",
                          file=sys.stderr)
                print(f"outage-asks: recovery streak could not be broken: {state_exc}",
                      file=sys.stderr)
            result = report(at, lanes_out, opened, [str(exc), *errors])
            try:
                write_work_copy(result)
            except OSError as write_exc:
                print(f"outage-asks: work copy could not be written: {write_exc}", file=sys.stderr)
        else:
            result = report(at, lanes_out, opened, [str(exc)])
        print(json.dumps(result))
        return 1
    directory = own_dir()
    try:
        state, rebuilt = load_state(directory / "state.json", at, dry_run=dry_run)
    except OSError as exc:
        # The state could not be read: nothing is
        # judged, saved or pruned this run, so a
        # checkpointed pair and its credential
        # stand for a later run. The run still
        # judged nothing, so the saved recovery
        # streak must not carry over it — clean,
        # unreadable, clean is not two consecutive
        # clean runs, whatever the pulse said. The
        # state file itself cannot carry that
        # reset, so a separate marker records it
        # and the next readable run consumes it
        # before counting a clean run. The unknown
        # report still replaces a stale work copy.
        lanes_out = {lane: {"status": "unknown", "since": None,
                            "evidence": f"state could not be read: {exc}",
                            "issue": None, "attempts": 0} for lane in JUDGES}
        if not dry_run:
            try:
                write_streak_marker(directory / "state.json", at)
            except OSError as marker_exc:
                errors.append(f"recovery streak invalidation could not be saved: {marker_exc}")
        result = report(at, lanes_out, opened,
                        [f"state could not be read ({exc}); no state was saved", *errors])
        if not dry_run:
            try:
                write_work_copy(result)
            except OSError as write_exc:
                print(f"outage-asks: work copy could not be written: {write_exc}", file=sys.stderr)
        print(json.dumps(result))
        return 1
    lane_order = _lane_order(state)
    # Every lane is classified before the early
    # checkpoint: an unknown lane's streak reset is
    # saved with the rotated start, so a run stopped
    # inside GitHub cleanup cannot lose the reset and
    # let clean-unknown-clean read as consecutive
    # clean runs. Classification is local (pulse
    # only); duplicate cleanup below stays
    # independent of lane health, as before.
    # A marker from an unreadable-state run breaks
    # every saved streak before this run counts
    # anything: that run judged nothing, so no
    # clean run before it is consecutive with one
    # after it. The marker is consumed only once
    # a save below lands the reset.
    streak_broken = streak_marker_stands(directory / "state.json")
    judged = {}
    for lane in lane_order:
        record = state["lanes"].setdefault(lane, fresh_lane())
        for key, value in fresh_lane().items():
            record.setdefault(key, value)
        if streak_broken:
            record["clean_runs"] = 0
        judged[lane] = JUDGES[lane](pulse, at)
        if judged[lane][0] in ("unknown", "down"):
            # A down verdict breaks the recovery
            # streak exactly as an unknown one does:
            # reset it before the checkpoint too, or
            # a stop between the checkpoint and the
            # lane loop leaves clean → down → clean
            # reading as consecutive clean runs.
            record["clean_runs"] = 0
    checkpoint_failed = False
    if not dry_run:
        # Checkpoint the rotated start before any listing
        # spends the run's budget: a run the box stops
        # mid-listing must still hand the first slot to
        # the next lane, or the lane that ate the budget
        # keeps it on the next run too.
        try:
            save_state(directory / "state.json", state)
            if streak_broken:
                clear_streak_marker(directory / "state.json")
        except OSError:
            # The streak resets above are not on disk:
            # GitHub cleanup must not run ahead of
            # them, or a stop inside cleanup leaves
            # the old streak standing and a later
            # clean run counts clean → unknown →
            # clean as recovery. Cleanup waits for
            # a run whose checkpoint lands; the
            # final save still reports its own
            # failure.
            checkpoint_failed = True
            errors.append("state checkpoint failed before cleanup; duplicate cleanup deferred")
    login = own_login(errors)
    lanes_out = {}
    for lane in lane_order:
        judge = JUDGES[lane]
        record = state["lanes"].setdefault(lane, fresh_lane())
        for key, value in fresh_lane().items():
            record.setdefault(key, value)
        status, evidence, facts = judged[lane]
        if record.get("dup_pending"):
            # Duplicate cleanup is owed whatever the lane's
            # health: retry it before judging recovery, so a
            # recovered lane cannot strand a duplicate. A dry
            # run only reports the debt; it closes nothing.
            if dry_run:
                evidence += "; duplicate cleanup is pending (dry run: nothing closed)"
            elif checkpoint_failed:
                evidence += "; duplicate cleanup deferred (state checkpoint failed)"
            else:
                cleanup_duplicates(lane, record, login, errors,
                                   checkpoint=lambda: save_state(directory / "state.json", state))
        if status == "down":
            record["clean_runs"] = 0
            if record["phase"] in ("up", "recovered"):
                record.update(phase="down", issue=None, attempts=0, reopens=0, pending_open=False,
                              pending_since=None, pending_nonce=None,
                              since=fmt_time(at), silent_since=facts.get("silent_since"))
            if record["phase"] == "asked":
                # The local asked state never outranks GitHub: the
                # ask must still be open. A close while the lane is
                # down earns one fresh ask; a second close in the
                # same outage is the person's acknowledgement.
                found, matches = find_asks(lane, record.get("since"), login)
                if found == "found":
                    number, stale = matches[0][0], matches[0][1]
                    if len(matches) > 1:
                        if dry_run:
                            record["dup_pending"] = True
                        elif lane in _deferred_cleanup:
                            # This run's earlier cleanup
                            # already hit the unwritable
                            # ledger: reconciling again
                            # now would only repeat the
                            # same refusal. The debt
                            # stays pending for a later
                            # run; the re-list above
                            # still judged the standing
                            # ask.
                            errors.append(f"{lane}: duplicate cleanup deferred this run "
                                          f"(ledger unwritable); cleanup still pending")
                            record["dup_pending"] = True
                        elif checkpoint_failed:
                            # As at the owed-cleanup gate
                            # above: no duplicate closes
                            # while this run's streak
                            # resets are not on disk.
                            errors.append(f"{lane}: duplicate cleanup deferred this run "
                                          f"(state checkpoint failed); cleanup still pending")
                            record["dup_pending"] = True
                        elif settle_pending_refund(
                                record, matches,
                                checkpoint=lambda: save_state(directory / "state.json", state)):
                            number, stale, _created, _nonce, _closed, remaining, refund_ok = reconcile_duplicates(
                                lane, matches, errors, record.get("since"), login, record=record,
                                checkpoint=lambda: save_state(directory / "state.json", state))
                            record["dup_pending"] = remaining > 0 or record.get("dup_undo") is not None or not refund_ok
                        else:
                            errors.append(f"{lane}: the pending refund could not be saved; no duplicate closed")
                            record["dup_pending"] = True
                    else:
                        # One standing ask can still carry the
                        # pending attempt's nonce: judge the
                        # refund here too, and keep a failed
                        # checkpoint eligible for retry instead
                        # of clearing the debt behind it.
                        settled = dry_run or settle_pending_refund(
                            record, matches,
                            checkpoint=lambda: save_state(directory / "state.json", state))
                        if not settled:
                            errors.append(f"{lane}: the pending refund could not be saved; cleanup still pending")
                        # One standing ask settles the
                        # duplicate debt only when no pair
                        # is still owed recovery: a pair
                        # the hand has not settled (its
                        # reopen unconfirmed beside the
                        # standing survivor) keeps cleanup
                        # owed, or the obligation would
                        # strand behind a cleared mark.
                        record["dup_pending"] = not settled or record.get("dup_undo") is not None
                        if settled and record.get("pending_open"):
                            # The standing ask is another
                            # writer's, but the pending attempt
                            # still settles against the hand's
                            # ledger: a create refused unsent
                            # refunds even beside a foreign
                            # ask, and an unreadable ledger
                            # leaves the marks (and the debt)
                            # for the next run instead of
                            # clearing them here.
                            if expired_unsent_refund(record) is None:
                                record["dup_pending"] = True
                                errors.append(f"{lane}: the lost create's outcome could not be read; "
                                              f"its settlement is still pending")
                    if number is None:
                        found = "absent"  # reconciliation proved no ask stands
                    else:
                        record["issue"] = number
                        record["adopted_stale"] = stale
                if found == "absent" and record.get("dup_undo") is not None and not dry_run:
                    # The absence may be this tool's own
                    # unreconciled close, not the person's
                    # acknowledgement: spend neither the
                    # replacement nor the spent-attempts stop
                    # until recovery decides.
                    evidence += (f"; recovery of ask #{record['dup_undo']} is still pending, "
                                 "so the missing ask is not read as acknowledged")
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
                        checkpoint=lambda: save_state(directory / "state.json", state), at=at)
            elif record["phase"] == "ask_failed" and not dry_run:
                try_ask(lane, record, evidence, facts, login, errors, opened, allow_write=False, at=at)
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
                    # Recovery clears the outage counters, never
                    # an owed duplicate cleanup: `dup_pending`
                    # (and a checkpointed `dup_undo` with it)
                    # survives until recovery reconciles the
                    # pair, and up runs keep retrying.
                    record.update(phase="up", issue=None, attempts=0, clean_runs=0, reopens=0,
                                  pending_open=False, pending_since=None, pending_nonce=None,
                                  since=None, recovered_at=fmt_time(at))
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
            if streak_broken:
                clear_streak_marker(directory / "state.json")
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
