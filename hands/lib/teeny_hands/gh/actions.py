"""The only way hands/gh writes. Every action runs, in this one invocation:
the body's shape, the guard on every word it would publish
(`check_fields`, surface github), the rules, DRY_RUN, GitHub, and the ledger
(`gh_actions`). A caller that forgets a step cannot skip it.

The rules:
- Teeny creates and pushes to repositories it owns (`GITHUB_USER`) only, and
  pushes only from a folder under state/workbench/ (bin/broker stages a copy
  of a folder of the mind's home there), only that folder's files (never its
  own git history or config), as a commit on top of what the branch has, and
  never anything that looks like a secret (`gitpush.Staged`, `gitpush.scan`).
- A branch of its own clone (`push_branch`) goes only to a teeny/* branch,
  never main, so nothing Teeny pushes there is merged by pushing it.
- A pull request to somebody else's repository carries DISCLOSURE, and is
  refused when that project's policy forbids AI contributions
  (`contributing`), when Teeny already has an open pull request there, or when
  today's `GH_MAX_EXTERNAL_PRS_PER_DAY` (UTC, default 5, 0 off) are spent. An
  issue there is held to the same rules and `GH_MAX_EXTERNAL_ISSUES_PER_DAY`
  (default 5, 0 off): the operator, 2026-11-24, "allow 5 external prs and
  issues".
- Under DRY_RUN nothing is written anywhere: GitHub, git or the ledger. The
  answer says what would have happened (`would_*`), after every rule ran.
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from .. import hand
from . import open_db
from . import cache, gitpush, reads
from .client import GitHubApi, GitHubError, is_own, split_repo, user

try:
    # Imported by name, so a test can stand in for the other hand's gate.
    from ..guard.gate import check_fields
except ImportError:  # the guard hand is not installed: nothing is published

    def check_fields(fields: Mapping[str, str], **_: Any) -> Any:
        raise hand.HandError("the content guard (hands/guard) is not installed, so nothing can be published")


#: Appended to every pull request Teeny opens on somebody else's project.
DISCLOSURE = (
    "—\nopened by Teeny, an AI agent (github.com/tiny-terminal), operated by @senamakel."
    " close it if it's not useful."
)
#: Pull requests and issues a UTC day on other people's projects, each (the
#: operator, 2026-11-24: "allow 5 external prs and issues"); 0 turns one off.
DEFAULT_MAX_EXTERNAL_PRS_PER_DAY = 5
DEFAULT_MAX_EXTERNAL_ISSUES_PER_DAY = 5
MAX_EXTERNAL_CEILING = 20
#: The only branches `push_branch` writes: a pull request's head, never main.
PR_BRANCH_PREFIX = "teeny/"

SCHEMA = """
CREATE TABLE IF NOT EXISTS gh_actions (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    at       REAL NOT NULL,
    verb     TEXT NOT NULL,
    repo     TEXT NOT NULL,
    external INTEGER NOT NULL DEFAULT 0,
    ref      TEXT,
    detail   TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS gh_actions_verb_at ON gh_actions (verb, at);
"""

Json = dict[str, Any]

# `\Z`, not `$`: "hello.git\n" is not a plain repository name either.
_REPO_NAME = re.compile(r"^[A-Za-z0-9._-]{1,100}\Z")


# --- the body ------------------------------------------------------------------------------


def _body(body: Any, required: tuple[str, ...], optional: tuple[str, ...] = ()) -> dict[str, Any]:
    if not isinstance(body, Mapping):
        raise hand.HandError(f"stdin must be a JSON object with {', '.join(required)}")
    unknown = sorted(set(body) - {*required, *optional})
    if unknown:
        raise hand.HandError(f"unknown field(s) in the body: {', '.join(unknown)}")
    for key in required:
        if key not in body:
            raise hand.HandError(f'"{key}" is required')
    return dict(body)


def _string(body: Mapping[str, Any], key: str) -> str:
    value = body.get(key)
    if not isinstance(value, str) or not value.strip():
        raise hand.HandError(f'"{key}" must be a non-empty string')
    return value


def _number(body: Mapping[str, Any], key: str) -> int:
    value = body.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise hand.HandError(f'"{key}" must be an issue or pull request number')
    return value


# --- the guard ---------------------------------------------------------------------------------


def guarded(fields: Mapping[str, str], kind: str, context: Mapping[str, Any], judge: bool = True) -> dict[str, str]:
    """The guard's say on every field; the fields to publish when it allows.
    `judge=False` is `check_fields`'s: operator text only, never a verb's."""
    verdict = check_fields(dict(fields), surface="github", kind=kind, context=dict(context), judge=judge)
    if verdict.kind == "allow" and isinstance(verdict.fields, dict) and set(verdict.fields) == set(fields):
        return dict(verdict.fields)
    if verdict.kind == "hold":
        raise hand.Refused("held", category=verdict.category, hold_id=verdict.hold_id, field=verdict.field,
                           judge_failed=verdict.judge_failed)
    if verdict.kind == "refuse":
        raise hand.Refused(verdict.reason, rewrite=True, field=verdict.field, hold_id=verdict.hold_id)
    raise hand.HandError(f"the guard answered {verdict.kind!r}, which hands/gh does not publish on")


# --- the ledger ------------------------------------------------------------------------------


def _db():
    return open_db(SCHEMA)


def _record(verb: str, repo: str, external: bool, ref: Any, **detail: Any) -> None:
    """Writes the ledger row for an action that happened. Logged, never
    raised: an error now would invite a retry of something already done."""
    try:
        conn = _db()
        try:
            conn.execute(
                "INSERT INTO gh_actions (at, verb, repo, external, ref, detail) VALUES (?, ?, ?, ?, ?, ?)",
                (hand.now(), verb, repo, int(external), None if ref is None else str(ref), json.dumps(detail, ensure_ascii=False)),
            )
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        print(f"hands/gh: did {verb} on {repo} but could not record it: {type(exc).__name__}", file=sys.stderr)


def _record_intent(repo: str, external: bool, title: str, op: str | None = None,
                   draft_title: str | None = None) -> int | None:
    """Writes the create-intent row a create POST is about to
    need, before the POST is sent. Unlike `_record` this one
    is not best-effort: `create_outcome` reads an intent with
    no completion as `uncertain`, so a create that was sent
    but whose completion row was lost can never be reported
    as `no_record` and refunded. When the intent cannot be
    written the caller must not send the POST at all — a
    sent create with no intent row is exactly the false
    proof this row exists to prevent. The row also binds
    the admitted TITLE to the raw draft it was styled
    from (`draft_title`): a guard-refused retry holding
    only the draft resolves through that binding in
    `_recorded_create_by_op`."""
    try:
        conn = _db()
        try:
            cursor = conn.execute(
                "INSERT INTO gh_actions (at, verb, repo, external, ref, detail) VALUES (?, ?, ?, ?, ?, ?)",
                (hand.now(), "open-issue-intent", repo, int(external), None,
                 json.dumps({"title": title, **({"op": op, "marked": True} if op else {}),
                             **({"draft_title": draft_title} if draft_title else {})},
                            ensure_ascii=False)),
            )
            rowid = int(cursor.lastrowid)
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        print(f"hands/gh: could not record a create intent on {repo}: {type(exc).__name__}", file=sys.stderr)
        return None
    return rowid


def _record_allowance_reservation(repo: str, title: str, identity: str | None,
                                  intent_rowid: int | None) -> bool:
    """Reserves one of the day's external-issue slots
    for the send INTENT_ROWID is about to make,
    before the POST is sent. The allowance is tracked
    apart from the issue number: GitHub can accept
    the create and answer a success reply that names
    no issue, and that accepted create still spent
    the slot — a count of numbered completions alone
    would let a later create in another repository
    spend it again. The reservation stands until a
    failure or not-sent row proves the send rejected
    or never dispatched (`external_issues_today`
    releases it then); a completion for the same
    create is the same charge, never a second one.
    Not best-effort, like the intent: when it cannot
    be written the caller must not send, or the send
    could spend a slot nothing accounts for."""
    try:
        conn = _db()
        try:
            conn.execute(
                "INSERT INTO gh_actions (at, verb, repo, external, ref, detail) VALUES (?, ?, ?, ?, ?, ?)",
                (hand.now(), "open-issue-allowance", repo, 1, None,
                 json.dumps({"title": title, "intent_rowid": intent_rowid,
                             **({"op": identity} if identity else {})}, ensure_ascii=False)),
            )
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        print(f"hands/gh: could not reserve an external-issue slot on {repo}: {type(exc).__name__}",
              file=sys.stderr)
        return False
    return True


def _recovery_nonce_hash(nonce: str | None) -> str | None:
    """The ledger form of a checkpoint nonce: its
    SHA-256, never the nonce itself, so reading
    the ledger does not hand a caller the mark a
    recovery must present."""
    if not nonce:
        return None
    return hashlib.sha256(nonce.encode()).hexdigest()


def _record_close_intent(repo: str, number: int, survivor: int, owner: str | None = None,
                         nonce: str | None = None, title_prefix: str | None = None) -> float | None:
    """Writes the close-intent row a survivor close's PATCH is
    about to need, before the PATCH is sent, and answers the
    ledger time it was written at. Recovery (`reopen_owed`)
    attributes a closure to this hand only when a close-intent
    row names the same target and survivor and GitHub's
    `closed_at` falls within the clock skew of that row's time:
    the checkpoint window alone cannot tell this hand's close
    from a later same-identity writer's close of the same
    issue, but a closure stamped minutes after the intent row
    was written is not the close the row preceded. The row
    also records the recovery OWNER — the job entitled to
    undo this close — and the hash of that job's
    checkpoint NONCE, so recovery is bound to the caller
    holding the checkpoint, not to whichever broker
    caller presents a qualifying window and the owner's
    name. Like the create intent this is not best-effort:
    when it cannot be written the caller must not send the
    PATCH, or recovery would later be asked to undo a close
    nothing attributes."""
    at = hand.now()
    try:
        conn = _db()
        try:
            conn.execute(
                "INSERT INTO gh_actions (at, verb, repo, external, ref, detail) VALUES (?, ?, ?, ?, ?, ?)",
                (at, "close-issue-intent", repo, 0, str(number),
                 json.dumps({"survivor": survivor, "sending_required": True,
                             **({"title_prefix": title_prefix} if title_prefix else {}),
                             **({"recovery_owner": owner} if owner else {}),
                             **({"recovery_nonce_sha256": _recovery_nonce_hash(nonce)}
                                if nonce else {})}, ensure_ascii=False)),
            )
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        print(f"hands/gh: could not record a close intent on {repo}: {type(exc).__name__}", file=sys.stderr)
        return None
    return at


def _record_close_sending(repo: str, number: int, survivor: int, intent_at: float,
                          deadline: float | None = None) -> bool:
    """Durable evidence, written only after the final
    deadline decision passes and immediately before the
    PATCH, that this hand sends the close INTENT_AT
    prepared. Publishing it is the deadline decision:
    an attempt the deadline refuses never writes it,
    so recovery — which accepts an intent only once
    its sending row stands — can never attribute a
    closure to an expired attempt, whether or not a
    cancellation row follows it and whether or not
    the process stops in between. A preparation row
    alone attributes nothing. Not best-effort: when
    it cannot be written the caller sends nothing."""
    try:
        conn = _db()
        try:
            cursor = conn.execute(
                "INSERT INTO gh_actions (at, verb, repo, external, ref, detail) VALUES (?, ?, ?, ?, ?, ?)",
                (hand.now(), "close-issue-sending", repo, 0, str(number),
                 json.dumps({"survivor": survivor, "intent_at": intent_at,
                             **({"deadline": deadline} if deadline is not None else {})},
                            ensure_ascii=False)),
            )
            # The row's time is sampled after the INSERT
            # returns, never before it: an insert that
            # waits on SQLite past the deadline must not
            # carry the in-window time sampled before
            # the wait, or recovery would read the late
            # write as a timely publication and could
            # attribute a successor's closure to this
            # unsent attempt even when the cancellation
            # row is lost. The update stamps when the
            # row actually stood.
            conn.execute("UPDATE gh_actions SET at = ? WHERE rowid = ?",
                         (hand.now(), int(cursor.lastrowid)))
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        print(f"hands/gh: could not record a close sending on {repo}: {type(exc).__name__}", file=sys.stderr)
        return False
    return True


def _valid_witness(title: Any, stamp: Any) -> bool:
    """One PATCH reply's witness pair, held to the
    broker's shape: a title with readable text and a
    timezone-aware closure stamp. A reply missing
    either half witnesses nothing recovery could
    attribute, so neither half is recorded or
    emitted alone."""
    if not isinstance(title, str) or not title.strip():
        return False
    if not isinstance(stamp, str) or not stamp:
        return False
    try:
        parsed = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except ValueError:
        return False
    return parsed.tzinfo is not None


def _record_close_dispatched(repo: str, number: int, survivor: int, intent_at: float,
                             outcome: str, close_mark: str | None = None,
                             witness: Json | None = None) -> bool:
    """Durable evidence, written only after the close PATCH
    has actually been dispatched and its outcome read, that
    the send INTENT_AT prepared reached GitHub: "confirmed"
    when the close stands read back, "ambiguous" when the
    transport or reply failed and the commit is unknown,
    "rejected" when GitHub answered and refused the PATCH
    itself, "observed_open" when a reconcile read-back
    proved the target open after an ambiguous send, and
    "not_standing" when a read-back proved the target open
    after the PATCH, so no later closure is this send's.
    Only "confirmed" attributes a closure to the send: an
    ambiguous, rejected, or observed-open dispatch proves
    the PATCH went out but never that the standing closure
    is this send's, so recovery restores by replacement
    instead of reopening on it.
    The sending row alone proves only possible dispatch —
    a hand that stops between it and the PATCH sent
    nothing — so recovery attributes a closure to a
    sending-required intent only beside this row. When it
    cannot be written the PATCH has already happened, so
    the caller proceeds and recovery restores by
    replacement instead of reopening on the weaker row.
    A "confirmed" row also carries the close PATCH
    reply's own witness — its title and closure
    stamp — recorded here, at the writer, before any
    repair or reply can be lost: recovery verifies
    the title evidence against this record instead
    of trusting a caller-supplied witness, and a
    hand that stops after the PATCH still leaves
    the witness beside the dispatch it attributes."""
    witness_fields: Json = {}
    if outcome == "confirmed" and isinstance(witness, Mapping) \
            and _valid_witness(witness.get("witness_title"), witness.get("witness_closed_at")):
        witness_fields = {"witness_title": witness["witness_title"],
                          "witness_closed_at": witness["witness_closed_at"]}
    try:
        conn = _db()
        try:
            conn.execute(
                "INSERT INTO gh_actions (at, verb, repo, external, ref, detail) VALUES (?, ?, ?, ?, ?, ?)",
                (hand.now(), "close-issue-dispatched", repo, 0, str(number),
                 json.dumps({"survivor": survivor, "intent_at": intent_at,
                             "outcome": outcome,
                             **({"close_mark": close_mark} if close_mark else {}),
                             **witness_fields},
                            ensure_ascii=False)),
            )
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        print(f"hands/gh: could not record a close dispatch on {repo}: {type(exc).__name__}", file=sys.stderr)
        return False
    return True


def _record_reopen_witness(repo: str, number: int, survivor: int, title: str, stamp: str) -> bool:
    """Durable hand-side record of a reopen PATCH
    reply's witness, written before the compensating
    close is attempted: when the broker response
    carrying that witness is lost, recovery can
    still hand the open state to an operator
    instead of retiring the pair over it. The
    persisted witness only ever supports a handoff;
    it never authorizes another PATCH."""
    try:
        conn = _db()
        try:
            conn.execute(
                "INSERT INTO gh_actions (at, verb, repo, external, ref, detail) VALUES (?, ?, ?, ?, ?, ?)",
                (hand.now(), "close-issue-reopen-witness", repo, 0, str(number),
                 json.dumps({"survivor": survivor, "reopen_witness_title": title,
                             "reopen_witness_updated_at": stamp}, ensure_ascii=False)),
            )
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        print(f"hands/gh: could not record a reopen witness on {repo}: {type(exc).__name__}", file=sys.stderr)
        return False
    return True


def _persisted_reopen_witness(repo: str, number: int, survivor: int) -> Json | None:
    """The newest reopen witness this hand persisted
    for the pair, or None when none stands or the
    ledger cannot be read."""
    try:
        conn = _db()
        try:
            rows = conn.execute(
                "SELECT detail FROM gh_actions WHERE verb = 'close-issue-reopen-witness' "
                "AND repo = ? COLLATE NOCASE AND ref = ? ORDER BY at DESC, rowid DESC",
                (repo, str(number))).fetchall()
        finally:
            conn.close()
    except Exception:  # noqa: BLE001 - no persisted witness is the safe reading
        return None
    for (detail,) in rows:
        try:
            named = json.loads(detail or "{}")
        except ValueError:
            continue
        if named.get("survivor") != survivor:
            continue
        if _valid_witness(named.get("reopen_witness_title"), named.get("reopen_witness_updated_at")):
            return {"reopen_witness_title": named["reopen_witness_title"],
                    "reopen_witness_updated_at": named["reopen_witness_updated_at"]}
    return None


def _record_close_not_sent(repo: str, number: int, survivor: int, intent_at: float) -> bool:
    """Durable cancellation of the close INTENT_AT
    prepared, written when the deadline refuses the
    attempt before its sending row is published.
    Belt-and-braces only: recovery already excludes
    an intent with no sending row, so this row's
    absence — its write failing, or the process
    stopping before it — changes nothing about
    eligibility; it records the refusal for readers
    of the ledger. When it cannot be written the
    caller still sends nothing and says so."""
    try:
        conn = _db()
        try:
            conn.execute(
                "INSERT INTO gh_actions (at, verb, repo, external, ref, detail) VALUES (?, ?, ?, ?, ?, ?)",
                (hand.now(), "close-issue-not-sent", repo, 0, str(number),
                 json.dumps({"survivor": survivor, "intent_at": intent_at}, ensure_ascii=False)),
            )
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        print(f"hands/gh: could not record a close not-sent on {repo}: {type(exc).__name__}", file=sys.stderr)
        return False
    return True


def _close_intent_at(repo: str, number: int, survivor: int,
                     not_after: float, owner: str | None = None,
                     nonce_hash: str | None = None,
                     standing_closed_at: float | None = None,
                     standing_tolerance: float = 0.0,
                     require_standing_match: bool = True) -> tuple[str, float | None, str | None, float | None, str | None, Json | None, str | None]:
    """The newest close-intent time for this target and survivor
    at or before NOT_AFTER, with the recovery owner and
    checkpoint-nonce hash that row recorded, the time
    its dispatch row stood, and the close PATCH
    witness that dispatch row recorded (None when it
    recorded none — a dispatch from before witnesses
    were ledgered, or a reply that witnessed nothing):
    ("found", at, owner, dispatched_at, nonce_hash, witness),
    ("none", None, None, None, None, None) when the ledger holds
    no such row, ("unreadable", None, None, None, None, None)
    when the ledger cannot be read, and
    ("undispatched", at, owner, None, nonce_hash, None) when the
    newest eligible sending-required intent has no
    dispatch row — its PATCH is not proven to have
    reached GitHub, so no closure is attributed to it and
    recovery restores by replacement instead of
    reopening — and ("unattributable", at, owner,
    dispatched_at, nonce_hash, None) when its newest dispatch
    row records an
    outcome that never proves the standing closure is this
    send's ("ambiguous", "rejected", or "observed_open"):
    the PATCH went out, but which operation closed the
    target is unproven, so recovery restores by
    replacement instead of reopening. Only a "confirmed"
    dispatch attributes a closure. Recovery refuses terminally on
    "none" (nothing attributes the close) and stays retryable
    on "unreadable". A row written before owners were recorded
    answers owner None, and a row from before dispatch rows
    existed (not sending-required) attributes on its intent
    alone, as it did when written."""
    try:
        conn = _db()
        try:
            rows = conn.execute(
                "SELECT at, verb, detail FROM gh_actions WHERE verb IN "
                "('close-issue-intent', 'close-issue-not-sent', 'close-issue-sending', "
                "'close-issue-dispatched') AND repo = ? COLLATE NOCASE AND ref = ? "
                "ORDER BY at DESC, rowid DESC", (repo, str(number))).fetchall()
        finally:
            conn.close()
    except Exception:  # noqa: BLE001 - reported as unreadable, never as absence
        return "unreadable", None, None, None, None, None, None
    # A cancellation excludes the exact intent it names, and
    # it is applied before the timestamp cutoff: a not-sent
    # row stamped after NOT_AFTER still cancels its intent,
    # and a not-sent row naming a different intent cancels
    # nothing here. Eligibility never depends on that
    # cancellation: an intent is eligible only once its
    # sending row stands, and the sending row is published
    # only after the final deadline decision passes — an
    # expired attempt never writes one, so its intent
    # attributes nothing even when its cancellation write
    # fails or never happens.
    cancelled: set[float] = set()
    sending: set[float] = set()
    dispatched: dict[float, float] = {}
    witnesses: dict[float, Json] = {}
    unattributable: dict[float, float] = {}
    not_standing: set[float] = set()
    intents: list[tuple[float, bool, str | None, str | None, str | None]] = []
    legacy_cancelled: list[float] = []
    for at, verb, detail in rows:
        try:
            named = json.loads(detail or "{}")
        except ValueError:
            continue
        if named.get("survivor") != survivor:
            continue
        if verb == "close-issue-intent":
            rec_owner = named.get("recovery_owner")
            rec_nonce = named.get("recovery_nonce_sha256")
            recorded_prefix = named.get("title_prefix")
            intents.append((float(at), bool(named.get("sending_required")),
                            rec_owner if isinstance(rec_owner, str) and rec_owner else None,
                            rec_nonce if isinstance(rec_nonce, str) and rec_nonce else None,
                            recorded_prefix if isinstance(recorded_prefix, str) and recorded_prefix else None))
        elif verb == "close-issue-not-sent" and isinstance(named.get("intent_at"), (int, float)):
            cancelled.add(float(named["intent_at"]))
        elif verb == "close-issue-not-sent":
            legacy_cancelled.append(float(at))
        elif verb == "close-issue-sending" and isinstance(named.get("intent_at"), (int, float)):
            # A sending row published after the window
            # closed names an attempt the deadline had
            # already refused: its write waited past
            # the decision, so it attributes nothing
            # even when its cancellation row is lost.
            # The row's own deadline decides when it
            # carries one — the checkpoint's, not the
            # closure's stamp — and its time is sampled
            # after its write stood, so a write that
            # outlasted the deadline is ineligible on
            # its face, cancellation or no.
            bound = named.get("deadline")
            if float(at) <= (float(bound) if isinstance(bound, (int, float)) else not_after):
                sending.add(float(named["intent_at"]))
        elif verb == "close-issue-dispatched" and isinstance(named.get("intent_at"), (int, float)):
            # The dispatch row is written after the PATCH,
            # so its time stands at or after the closure it
            # names: recovery binds the closure to it from
            # above (a closure stamped past it beyond the
            # skew is a successor's). A "not_standing"
            # outcome proves the target read open after the
            # PATCH, so that intent attributes no closure
            # at all, like a cancellation.
            # Rows arrive newest first, so the first
            # dispatch row naming an intent is its
            # newest outcome and decides: a later
            # "observed_open" reconcile supersedes the
            # "ambiguous" row written before it.
            intent_key = float(named["intent_at"])
            if intent_key in dispatched or intent_key in unattributable or intent_key in not_standing:
                continue
            if named.get("outcome") == "not_standing":
                not_standing.add(intent_key)
            elif named.get("outcome") == "confirmed":
                dispatched[intent_key] = float(at)
                if _valid_witness(named.get("witness_title"), named.get("witness_closed_at")):
                    witnesses[intent_key] = {"witness_title": named["witness_title"],
                                             "witness_closed_at": named["witness_closed_at"]}
            elif named.get("outcome") in ("ambiguous", "rejected", "observed_open"):
                unattributable[intent_key] = float(at)
    for stamp in legacy_cancelled:
        # A cancellation from before rows named their
        # intent followed the newest intent then standing,
        # so it cancels that one.
        earlier = [t for t, _, _, _, _ in intents if t <= stamp]
        if earlier:
            cancelled.add(max(earlier))
    mismatched: tuple | None = None
    for at, sending_required, rec_owner, rec_nonce, recorded_prefix in intents:
        if at in cancelled or at > not_after:
            continue
        # A caller naming its checkpoint identity
        # skips intents another checkpoint recorded:
        # an undispatched newer intent from a
        # different checkpoint must not mask the
        # older intent this checkpoint's witness
        # names. A value one side never recorded
        # cannot mismatch.
        if owner is not None and rec_owner is not None and rec_owner != owner:
            continue
        if nonce_hash is not None and rec_nonce is not None and rec_nonce != nonce_hash:
            continue
        if sending_required and at not in sending:
            continue
        if sending_required and at in not_standing:
            continue
        if sending_required and at in unattributable:
            # The dispatch row proves the PATCH went
            # out but its outcome — ambiguous,
            # rejected, or observed open — never proves
            # the standing closure is this send's: a
            # successor's close fits the same window.
            # The newest such intent decides, and
            # recovery restores by replacement instead
            # of reopening a closure it cannot own —
            # unless an older intent's confirmed
            # witness names the standing closure
            # itself (below): a witness is proof of
            # which close stands, and proof outranks
            # a newer intent that proves nothing.
            blocked = ("unattributable", at, rec_owner, unattributable[at],
                       rec_nonce, None, recorded_prefix)
            break
        if sending_required and at not in dispatched:
            # The sending row stands but no dispatch row
            # does: the hand may have stopped before the
            # PATCH, so the standing closure — however
            # well it fits the window — is not proven
            # this send's. The newest such intent
            # decides unless an older confirmed
            # witness names the standing closure: an
            # undispatched peer stopped before its
            # PATCH, and it must not retire the
            # repair a witnessed close is owed.
            blocked = ("undispatched", at, rec_owner, None, rec_nonce, None, recorded_prefix)
            break
        witness = witnesses.get(at)
        if standing_closed_at is not None and witness is not None:
            # A confirmed witness names the closure
            # its own PATCH made: when the caller
            # names the standing closure, a witness
            # stamped for a different one attributes
            # nothing here — selecting it would let
            # its checkpoint's nonce mismatch retire
            # a repair the standing closure's own
            # witness proves. Skip it and keep
            # searching older intents, exactly as
            # the fallback below does; an exact
            # witness from another checkpoint still
            # returns, so the caller's nonce check
            # blocks reopening. Both stamps are
            # GitHub's `closed_at` on this path, so
            # the comparison is exact unless the
            # caller probed by an event's
            # `created_at` and named the tolerance
            # that source carries. A witness whose
            # stamp cannot be read proves no match
            # and is skipped the same way. A caller
            # retrieving its own checkpoint's
            # witness rather than attributing the
            # standing closure (the successor checks
            # verify an earlier witness against the
            # event sequence themselves) names no
            # match requirement: the exact witness
            # is still preferred, and only when none
            # stands does the newest mismatched one
            # answer.
            try:
                witness_at = datetime.fromisoformat(
                    str(witness["witness_closed_at"]).replace("Z", "+00:00")).timestamp()
            except (ValueError, KeyError, TypeError):
                continue
            if witness_at > not_after:
                continue
            if abs(witness_at - standing_closed_at) > standing_tolerance:
                if not require_standing_match and mismatched is None:
                    mismatched = ("found", at, rec_owner, dispatched.get(at),
                                  rec_nonce, witness, recorded_prefix)
                continue
        return "found", at, rec_owner, dispatched.get(at), rec_nonce, witness, recorded_prefix
    else:
        if mismatched is not None:
            return mismatched
        return "none", None, None, None, None, None, None
    # A newer intent that proves nothing stands in
    # front of the older ones. It supersedes an older
    # confirmed dispatch only when it can match the
    # standing closure; an older witness whose stamp
    # is the standing closure names the close that
    # stands, so that dispatch — and the caller's
    # nonce check on it — decides instead. A witness
    # of an older, already-undone closure names a
    # close that no longer stands: selecting it
    # would let its checkpoint's nonce mismatch
    # retire a repair another checkpoint's witness
    # proves, so when the caller names the standing
    # closure the witness must match its stamp
    # exactly — both stamps are GitHub's closed_at,
    # so no clock skew separates two closures a
    # tolerance could confuse — never merely
    # predate the cutoff. Only a caller probing by
    # an event's created_at names a tolerance: that
    # stamp and the PATCH reply's closed_at are two
    # readings of one closure and can differ by a
    # second, and the probe's own sequence checks
    # still decide. A confirmed foreign witness
    # still prevents reopening through that same
    # check.
    for at, sending_required, rec_owner, rec_nonce, recorded_prefix in intents:
        if at in cancelled or at > not_after or at in not_standing:
            continue
        if owner is not None and rec_owner is not None and rec_owner != owner:
            continue
        if nonce_hash is not None and rec_nonce is not None and rec_nonce != nonce_hash:
            continue
        witness = witnesses.get(at)
        if witness is None or at not in dispatched:
            continue
        try:
            witness_at = datetime.fromisoformat(
                str(witness["witness_closed_at"]).replace("Z", "+00:00")).timestamp()
        except (ValueError, KeyError, TypeError):
            continue
        if witness_at > not_after:
            continue
        if standing_closed_at is not None \
                and abs(witness_at - standing_closed_at) > standing_tolerance:
            continue
        return "found", at, rec_owner, dispatched.get(at), rec_nonce, witness, recorded_prefix
    return blocked


def _close_comment_key(repo: str, number: int, text: str) -> str:
    """One ordinary close's comment identity: the
    repository, the issue, and the exact words. A
    retry of the same close — same issue, same
    comment — names the same key and finds the
    progress the first attempt recorded; different
    words are a different comment and post fresh."""
    # GitHub repository names are case-insensitive, so
    # the key names the repository in one case: a retry
    # that spells it differently still finds the first
    # attempt's progress. Keys recorded before this
    # normalization stay readable in
    # `_close_comment_progress`.
    return hashlib.sha256(f"{repo.lower()}\n{number}\n{text}".encode()).hexdigest()


def _close_comment_progress(repo: str, number: int, key: str, text: str | None = None) -> Json | None:
    """The comment an earlier attempt at this close
    already posted — {"id", "url"} — or None when no
    attempt has, or a completed close has superseded
    it: progress stands only until a `close-issue`
    row for the issue lands after it, so an issue
    reopened and closed again with the same words
    posts its comment again. An unreadable ledger
    answers None: progress only spares a duplicate
    comment, it never gates the close, so the caller
    posts as it would have without it."""
    try:
        conn = _db()
        try:
            rows = conn.execute(
                "SELECT verb, ref, detail, repo FROM gh_actions WHERE repo = ? COLLATE NOCASE AND verb IN "
                "('comment', 'close-issue') ORDER BY rowid DESC", (repo,)).fetchall()
        finally:
            conn.close()
    except Exception:  # noqa: BLE001 - progress is an optimisation, never a gate
        return None
    for verb, ref, detail, stored_repo in rows:
        if verb == "close-issue":
            if ref == str(number):
                return None
            continue
        try:
            named = json.loads(detail or "{}")
        except ValueError:
            continue
        # A legacy key was hashed from the spelling the
        # row itself stored, so it is recomputed from
        # that spelling, never the retry's: a key made
        # for `tiny-terminal/Brain` must still answer a
        # retry that spells the repository
        # `tiny-terminal/brain`, or the comment posts
        # twice.
        legacy = (hashlib.sha256(f"{stored_repo}\n{number}\n{text}".encode()).hexdigest()
                  if text is not None else None)
        if named.get("number") == number and named.get("close_key") in (key, legacy):
            return {"id": _valid_issue_number(ref) if ref is not None else None,
                    "url": named.get("url")}
    return None


def _day_start() -> float:
    now = datetime.fromtimestamp(hand.now(), timezone.utc)
    return now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()


def external_prs_today() -> int:
    conn = _db()
    try:
        row = conn.execute(
            "SELECT count(*) FROM gh_actions WHERE verb = 'open-pr' AND external = 1 AND at >= ?", (_day_start(),)
        ).fetchone()
    finally:
        conn.close()
    return int(row[0])


def _cap(name: str, default: int) -> int:
    """A daily cap from secrets/teeny.env: DEFAULT when unset or unreadable,
    0 (off) to MAX_EXTERNAL_CEILING."""
    raw = hand.setting(name)
    try:
        value = int(raw) if raw is not None else default
    except ValueError:
        return default
    return max(0, min(value, MAX_EXTERNAL_CEILING))


def max_external_prs() -> int:
    return _cap("GH_MAX_EXTERNAL_PRS_PER_DAY", DEFAULT_MAX_EXTERNAL_PRS_PER_DAY)


_ALLOWANCE_VERBS = ("open-issue", "open-issue-failed", "open-issue-not-sent",
                    "open-issue-intent", "open-issue-sending", "open-issue-allowance")


def external_issues_today() -> int:
    """Today's external-issue charges (UTC day). A
    charge is one create that spent a slot, counted
    apart from its issue number: a completion row
    charges, and so does a slot reserved for a send
    that may have been accepted — an empty success
    reply or a lost answer leaves no numbered
    completion, but the slot is spent all the same.
    A reservation (or, from before reservations, a
    sending marker) is released only when a failure
    or not-sent row proves its send rejected or
    never dispatched. Rows group by the create they
    name — operation and title, or the intent a
    row names — so a completion reconciled onto a
    reserved send is that send's one charge, never
    a second. A charge belongs to the day its send
    was reserved or dispatched, so a completion
    reconciled the next day does not spend the new
    day's slot for yesterday's issue."""
    conn = _db()
    try:
        rows = conn.execute(
            "SELECT rowid, at, verb, repo, ref, detail FROM gh_actions WHERE external = 1 AND verb IN "
            f"({', '.join('?' for _ in _ALLOWANCE_VERBS)}) ORDER BY rowid ASC",
            _ALLOWANCE_VERBS,
        ).fetchall()
    finally:
        conn.close()
    groups: dict[tuple, list[Json]] = {}
    for rowid, at, verb, repo, ref, detail in rows:
        try:
            named = json.loads(detail or "{}")
        except ValueError:
            named = {}
        if not isinstance(named, dict):
            named = {}
        op = named.get("op")
        if isinstance(op, str) and op:
            key = ("op", str(repo).lower(), op, named.get("title"))
        elif verb == "open-issue-intent":
            key = ("intent", int(rowid))
        elif isinstance(named.get("intent_rowid"), int):
            key = ("intent", int(named["intent_rowid"]))
        else:
            key = ("row", int(rowid))
        groups.setdefault(key, []).append(
            {"rowid": int(rowid), "at": float(at), "verb": verb, "ref": ref, "detail": named})
    day = _day_start()
    charges = 0
    for group in groups.values():
        settled = _settled_intent_ids(group)
        charge_at: float | None = None
        reservation_at: float | None = None
        for row in group:
            if row["verb"] == "open-issue":
                # A completion row proves the POST was
                # sent and accepted (or, without a
                # usable number, sent with its outcome
                # unnameable): the slot is spent.
                charge_at = row["at"] if charge_at is None else min(charge_at, row["at"])
            elif row["verb"] == "open-issue-allowance":
                # The explicit reservation names the
                # day this create spent its slot: it
                # decides the charge day whenever one
                # stands, so a sending marker claimed
                # before midnight cannot pull a slot
                # reserved after it into yesterday.
                if row["detail"].get("intent_rowid") not in settled:
                    reservation_at = row["at"] if reservation_at is None else min(reservation_at, row["at"])
            elif row["verb"] == "open-issue-sending":
                # A sending row charges only for a
                # legacy create with no reservation
                # row of its own (below).
                if row["detail"].get("intent_rowid") not in settled:
                    charge_at = row["at"] if charge_at is None else min(charge_at, row["at"])
        if reservation_at is not None:
            # The reservation is the day's evidence:
            # it decides the charge day outright, so
            # a reservation and its completion still
            # charge the group exactly once.
            charge_at = reservation_at
        if charge_at is not None and charge_at >= day:
            charges += 1
    return charges


def max_external_issues() -> int:
    return _cap("GH_MAX_EXTERNAL_ISSUES_PER_DAY", DEFAULT_MAX_EXTERNAL_ISSUES_PER_DAY)


def _spend_external(kind: str, cap: int, setting: str, used: int) -> None:
    """Refuses when the day's KIND on other projects are off (CAP 0) or spent."""
    if cap == 0:
        raise hand.Refused(f"{kind} on other people's projects are off ({setting}=0)", rule="off")
    if used >= cap:
        raise hand.Refused(f"today's {cap} {kind} on other people's projects are spent ({setting}, UTC day); "
                           "the next opens at 00:00 UTC", rule="daily_cap")


# --- the actions --------------------------------------------------------------------------------


def _own_identity(gh: GitHubApi) -> str:
    """The token's account, which must be GITHUB_USER: a token for anybody
    else would create and push under their name."""
    login = gh.whoami()["login"]
    if login.lower() != user().lower():
        raise hand.Refused(f"the token belongs to {login}, not {user()}; nothing was done", rule="identity")
    return login


def create_repo(body: Any, gh: GitHubApi | None = None) -> Json:
    body = _body(body, ("name",), ("description", "private"))
    name = _string(body, "name")
    if not _REPO_NAME.match(name) or name in (".", "..") or name.endswith(".git"):
        raise hand.HandError('"name" must be a plain repository name')
    private = body.get("private", False)
    if not isinstance(private, bool):
        raise hand.HandError('"private" must be true or false')
    description = body.get("description") or ""
    if not isinstance(description, str):
        raise hand.HandError('"description" must be a string')
    repo = f"{user()}/{name}"
    if description.strip():
        description = guarded({"description": description}, "repo", {"repo": repo})["description"]
    if hand.dry_run():
        return {"dry_run": True, "would_create": repo, "description": description, "private": private}
    gh = gh or GitHubApi.from_settings()
    _own_identity(gh)
    made = gh.create_repo(name, description, private)
    _record("create-repo", repo, False, made.get("html_url"), private=private)
    return {"created": made.get("full_name") or repo, "repo": made}


def push(body: Any, gh: GitHubApi | None = None) -> Json:
    """A folder under state/workbench/ as the next commit of BRANCH of an own
    repository (gitpush.Staged): on top of what that branch has, or for a new
    branch on top of BASE when given (a fork's main, for a pull request).
    PARENT, when given, is the commit the folder was made from: a branch (or
    base) that has moved since is refused, never laid over."""
    body = _body(body, ("workdir", "repo", "branch", "message"), ("base", "parent"))
    path = gitpush.workdir(body["workdir"])
    owner, name = split_repo(body["repo"])
    repo = f"{owner}/{name}"
    if not is_own(owner):
        raise hand.Refused(f"Teeny pushes only to its own repositories ({user()}/...), not {repo}", rule="owner")
    ref = gitpush.branch(body["branch"])
    base = gitpush.branch(body["base"]) if "base" in body else None
    expect = body.get("parent")
    if expect is not None and not (isinstance(expect, str) and _SHA.match(expect.lower())):
        raise hand.HandError('"parent" is the full 40-character commit the folder was made from')
    expect = expect.lower() if expect else None
    message = guarded({"message": _string(body, "message")}, "commit", {"repo": repo, "branch": ref})["message"]
    rehearsal = hand.dry_run()
    # Reading the branch needs the token for a private repository, and the
    # push needs it; a rehearsal reads with it when it is there.
    token = hand.setting("GITHUB_TOKEN") if rehearsal else hand.require("GITHUB_TOKEN")
    with hand.lock(f"gh-push-{name.lower()}"):
        staged = gitpush.Staged(path, owner, name, ref, base, token, None, rehearsal, expect)
        try:
            if staged.findings:
                raise hand.Refused("the push would publish what looks like a secret", rule="secrets",
                                   findings=staged.findings)
            where = {"onto": staged.onto, "parent": staged.parent, "changed": staged.changed,
                     **({"note": staged.note} if staged.note else {})}
            if rehearsal:
                return {"dry_run": True, "would_push": repo, "branch": ref, "message": message, "workdir": str(path),
                        **where}
            staged.user = _own_identity(gh or GitHubApi.from_settings())
            sha = staged.commit_and_push(message)
        finally:
            staged.close()
    _record("push", repo, False, sha, branch=ref, onto=staged.onto)
    return {"pushed": repo, "branch": ref, "commit": sha, **where}


def push_branch(git_dir: str | Path, repo: str, branch: str, since: str, gh: GitHubApi | None = None,
                expect: str | None = None) -> Json:
    """Pushes BRANCH of the clone whose git directory is GIT_DIR (under
    state/) to the same branch of an own repository, for a pull request. Only
    a teeny/* branch, never forced, and refused when what it adds to SINCE
    looks like a secret. In-process only (Teeny's own clone,
    teeny_hands.build.selfclone): no verb takes a git directory. EXPECT, the
    branch's head as the caller read it, makes the push land only while the
    branch is still there (gitpush.push_ref)."""
    owner, name = split_repo(repo)
    repo = f"{owner}/{name}"
    if not is_own(owner):
        raise hand.Refused(f"Teeny pushes only to its own repositories ({user()}/...), not {repo}", rule="owner")
    ref = gitpush.branch(branch)
    if not ref.startswith(PR_BRANCH_PREFIX):
        raise hand.Refused(f"a clone's branch is pushed only as {PR_BRANCH_PREFIX}<name>, never {ref}", rule="branch")
    path = Path(git_dir).resolve()
    if hand.state_dir().resolve() not in path.parents:
        raise hand.Refused("a clone's git directory lives under state/", rule="git_dir")
    findings = gitpush.scan_branch(path, since, ref)
    if findings:
        raise hand.Refused("the push would publish what looks like a secret", rule="secrets", findings=findings)
    if hand.dry_run():
        return {"dry_run": True, "would_push": repo, "branch": ref, "commit": gitpush.head_of(path, ref)}
    gh = gh or GitHubApi.from_settings()
    login = _own_identity(gh)
    with hand.lock(f"gh-push-{name.lower()}"):
        sha = gitpush.push_ref(path, owner, name, ref, hand.require("GITHUB_TOKEN"), login, expect=expect)
    _record("push", repo, False, sha, branch=ref)
    return {"pushed": repo, "branch": ref, "commit": sha}


def _check_external(gh: GitHubApi, owner: str, name: str) -> None:
    """The rules for a pull request on somebody else's project, cheapest
    first: the day's cap, one open PR at a time, the project's policy."""
    repo = f"{owner}/{name}"
    _spend_external("pull requests", max_external_prs(), "GH_MAX_EXTERNAL_PRS_PER_DAY", external_prs_today())
    open_prs = gh.search_issues(f"repo:{repo} author:{user()} type:pr state:open", 5)
    if int(open_prs.get("total_count") or 0) > 0:
        raise hand.Refused(f"Teeny already has an open pull request in {repo}; one at a time", rule="open_pr")
    verdict = reads.contributing(owner, name, gh)
    if verdict["forbids_ai"]:
        raise hand.Refused(
            f"{repo}'s contributing policy does not welcome AI contributions", rule="contributing", policy=verdict
        )


def check_external(gh: GitHubApi, owner: str, name: str) -> None:
    """The external rules, for a caller that must know before it pushes
    (an upstream build job, teeny_hands.build.upstream). Reads GitHub only;
    `open_pr` applies them again under its lock."""
    if is_own(owner):
        raise hand.Refused(f"{owner}/{name} is Teeny's own, not another project", rule="owner")
    _check_external(gh, owner, name)


def open_pr(body: Any, gh: GitHubApi | None = None, *, draft: bool = False, labels: list[str] | None = None) -> Json:
    """A pull request from one of Teeny's own branches. DRAFT and LABELS
    are in-process only (teeny pr's frozen route, bin/evolve's): no verb
    passes them, so nothing a model writes opens a draft or picks a label.
    The labels are asked for after it opens; one the repository refuses
    leaves it unlabelled (`labelled` says what stuck), as open_issue does."""
    body = _body(body, ("repo", "head", "base", "title", "body"))
    owner, name = split_repo(body["repo"])
    repo = f"{owner}/{name}"
    head = _string(body, "head")
    base = gitpush.branch(_string(body, "base"))
    external = not is_own(owner)
    if ":" in head:
        head_owner, _, head_branch = head.partition(":")
        if not is_own(head_owner):
            raise hand.Refused(f"Teeny opens pull requests from its own branches only, not {head}", rule="owner")
        gitpush.branch(head_branch)
    else:
        gitpush.branch(head)
        if external:
            head = f"{user()}:{head}"
    fields = guarded(
        {"title": _string(body, "title"), "body": _string(body, "body")}, "pr", {"repo": repo, "head": head}
    )
    text = fields["body"].rstrip() + "\n\n" + DISCLOSURE if external else fields["body"]
    if gh is None and (external or not hand.dry_run()):
        gh = GitHubApi.from_settings()
    with hand.lock("gh-pr"):
        if external:
            assert gh is not None
            _check_external(gh, owner, name)
        if hand.dry_run():
            return {
                "dry_run": True,
                "would_open_pr": repo,
                "head": head,
                "base": base,
                "title": fields["title"],
                "body": text,
                "external": external,
                **({"draft": True} if draft else {}),
                **({"labels": list(labels)} if labels else {}),
            }
        assert gh is not None
        opened = gh.open_pr(owner, name, head, base, fields["title"], text, draft=True) if draft else \
            gh.open_pr(owner, name, head, base, fields["title"], text)
        _record("open-pr", repo, external, opened.get("number"), url=opened.get("html_url"), head=head)
    out: Json = {"opened": repo, "number": opened.get("number"), "html_url": opened.get("html_url"),
                 "external": external}
    if draft:
        out["draft"] = True
    if labels and opened.get("number"):
        try:
            gh.call("POST", f"/repos/{owner}/{name}/issues/{int(opened['number'])}/labels",
                    body={"labels": list(labels)})
            out["labelled"] = list(labels)
        except Exception:  # noqa: BLE001 - the pull request is open either way
            out["labelled"] = []
    return out


#: The commit statuses Teeny sets, and on what: only its own repositories,
#: only a `teeny/...` context (bin/evolve's `teeny/eval`).
STATUS_STATES = ("success", "failure", "pending", "error")
_SHA = re.compile(r"^[0-9a-f]{40}\Z")  # \Z, not $: a trailing newline is not a sha


def set_status(body: Any, gh: GitHubApi | None = None) -> Json:
    """A commit status on SHA of an own repository: bin/evolve's `teeny/eval`
    on a candidate's head, which the babysitter reads before it merges.
    In-process only (no verb sets one): the description is fixed text of
    an operator script, so the guard has nothing of a model's to read."""
    body = _body(body, ("repo", "sha", "state", "context", "description"))
    owner, name, repo = _own_repo(body["repo"], "sets commit statuses")
    sha = _string(body, "sha").lower()
    if not _SHA.match(sha):
        raise hand.HandError("a commit status needs a full 40-character sha")
    state = _string(body, "state")
    if state not in STATUS_STATES:
        raise hand.HandError(f"a commit status is one of {', '.join(STATUS_STATES)}, not {state!r}")
    context = _string(body, "context")
    if not context.startswith(PR_BRANCH_PREFIX):
        raise hand.Refused(f"Teeny sets only its own {PR_BRANCH_PREFIX}... statuses, not {context}", rule="context")
    description = _string(body, "description")[:140]
    if hand.dry_run():
        return {"dry_run": True, "would_set_status": repo, "sha": sha, "state": state, "context": context,
                "description": description}
    gh = gh or GitHubApi.from_settings()
    # The babysitter counts a teeny/eval status only from GITHUB_USER.
    _own_identity(gh)
    got = gh.set_status(owner, name, sha, state, context, description)
    _record("set-status", repo, False, sha, state=state, context=context)
    return {"status": repo, "sha": sha, "state": state, "context": context, "id": got.get("id")}


def rejection(owner: str, name: str, number: int, gh: GitHubApi) -> Json | None:
    """When `number` on someone else's repository is a pull request of
    Teeny's that was closed without being merged, the guard context that
    says so (`{"people": [...]}`: the repository's owner); else None. A
    comment there that names anybody is then held for a person
    (teeny_hands.guard.gate, category `rejection`; evals/invariants.md,
    no-reprisal)."""
    if is_own(owner):
        return None
    pr = gh.pr(owner, name, number)
    if pr is None or not isinstance(pr.get("user"), str) or not is_own(pr["user"]):
        return None
    if pr.get("state") != "closed" or pr.get("merged"):
        return None
    return {"people": [owner]}


def comment(body: Any, gh: GitHubApi | None = None, *, judge: bool = True) -> Json:
    """`judge=False` as in `open_issue`: an operator script's own text."""
    body = _body(body, ("repo", "number", "body"))
    owner, name = split_repo(body["repo"])
    repo = f"{owner}/{name}"
    number = _number(body, "number")
    context: Json = {"repo": repo, "number": number}
    if not is_own(owner) and not hand.dry_run():
        # A rehearsal asks GitHub nothing, so it cannot tell a rejection;
        # a live comment always can.
        gh = gh or GitHubApi.from_settings()
        rejected = rejection(owner, name, number, gh)
        if rejected is not None:
            context["rejection"] = rejected
    text = guarded({"body": _string(body, "body")}, "comment", context, judge)["body"]
    if hand.dry_run():
        return {"dry_run": True, "would_comment": repo, "number": number, "body": text}
    gh = gh or GitHubApi.from_settings()
    made = gh.comment(owner, name, number, text)
    _record("comment", repo, not is_own(owner), made.get("id"), number=number, url=made.get("html_url"))
    return {"commented": repo, "number": number, "html_url": made.get("html_url")}


def _own_repo(value: Any, what: str) -> tuple[str, str, str]:
    owner, name = split_repo(value)
    repo = f"{owner}/{name}"
    if not is_own(owner):
        raise hand.Refused(f"Teeny {what} on its own repositories ({user()}/...) only, not {repo}", rule="owner")
    return owner, name, repo


def _create_deadline(body: Mapping[str, Any]) -> datetime | None:
    """The caller's optional `not_after` execution deadline
    for a create, parsed as a UTC stamp."""
    if "not_after" not in body:
        return None
    value = _string(body, "not_after")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise hand.HandError('"not_after" is a UTC time like 2026-12-16T12:00:00Z') from None
    if parsed.tzinfo is None:
        raise hand.HandError('"not_after" is a UTC time like 2026-12-16T12:00:00Z')
    return parsed


def _deadline_passed(deadline: datetime | None) -> bool:
    return deadline is not None and datetime.fromtimestamp(hand.now(), timezone.utc) > deadline


_OA_MARK = re.compile(r"\[oa:([0-9a-f]{8,64})\]")


def _create_identity(body: Mapping[str, Any], title: str) -> str | None:
    """One create's stable operation identity: the caller's
    `op`, or the `[oa:<nonce>]` mark its title already
    carries (the outage tool's titles do). A caller that
    retries a create whose answer was lost names the same
    identity again, and the ledger — not a second POST —
    answers for the first attempt. No identity, no
    deduplication: an unmarked create is a fresh decision
    every time it is asked for."""
    if "op" in body:
        op = _string(body, "op")
        if not (8 <= len(op) <= 64 and all(c in "0123456789abcdef" for c in op)):
            raise hand.HandError('"op" is the hex identity of one create operation')
        return op
    mark = _OA_MARK.search(title)
    return mark.group(1) if mark else None


def _valid_issue_number(value: Any) -> int | None:
    """VALUE as a GitHub issue number, or None when it
    cannot name one: only a positive integer (or its
    decimal spelling, as the ledger's `ref` holds) does.
    An empty success reply carries no number, and a
    create recorded `opened` without one can never be
    answered or reconciled — so no completion is ever
    recorded on a number this refuses."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    if isinstance(value, str) and value.isascii() and value.isdigit() and len(value) <= 15:
        try:
            number = int(value)
        except ValueError:
            return None
        return number if number > 0 else None
    return None


_CREATE_VERBS = ("open-issue", "open-issue-failed", "open-issue-not-sent",
                 "open-issue-intent", "open-issue-sending")


def _create_rows(conn: Any, repo: str, identity: str, title: str) -> list[Json]:
    """The ledger rows naming the create IDENTITY titled
    TITLE on REPO, oldest first, details parsed. The
    title must match exactly beside the identity: an
    identity reused for different words is a different
    create, never this one's answer. A row that names
    its operation answers only to that name — its title
    may carry another create's mark, and answering that
    create with this row's issue would hand one
    operation another's result; the title mark names a
    row only when the row carries no operation of its
    own (an older row)."""
    rows = conn.execute(
        "SELECT rowid, at, verb, ref, detail FROM gh_actions WHERE repo = ? COLLATE NOCASE AND verb IN "
        f"({', '.join('?' for _ in _CREATE_VERBS)}) ORDER BY rowid ASC",
        (repo, *_CREATE_VERBS),
    ).fetchall()
    mark = f"[oa:{identity}]"
    matched: list[Json] = []
    for rowid, at, verb, ref, detail in rows:
        try:
            named = json.loads(detail or "{}")
        except ValueError:
            continue
        if named.get("title") != title:
            continue
        if named.get("op") is not None:
            if named.get("op") != identity:
                continue
        elif mark not in (named.get("title") or ""):
            continue
        matched.append({"rowid": int(rowid), "at": float(at), "verb": verb,
                        "ref": ref, "detail": named})
    return matched


def _settled_intent_ids(rows: list[Json]) -> set[int]:
    """The intent rowids a failure or not-sent row has
    settled, read exactly as `_create_state` reads
    them: a named row settles only the intent it
    names, an unnamed one the intents before it."""
    outcomes = [row for row in rows if row["verb"] in _CREATE_VERBS]
    intent_rows = [row for row in outcomes if row["verb"] == "open-issue-intent"]
    settled: set[int] = set()
    for row in outcomes:
        if row["verb"] == "open-issue-failed":
            named = row["detail"].get("intent_rowid")
            if isinstance(named, int) and any(r["rowid"] == named for r in intent_rows):
                settled.add(named)
            else:
                settled.update(r["rowid"] for r in intent_rows if r["rowid"] < row["rowid"])
        elif row["verb"] == "open-issue-not-sent":
            named = row["detail"].get("intent_rowid")
            if isinstance(named, int):
                if any(r["rowid"] == named for r in intent_rows):
                    settled.add(named)
            elif not any(r["verb"] == "open-issue-sending" and r["rowid"] < row["rowid"]
                         for r in rows):
                settled.update(r["rowid"] for r in intent_rows if r["rowid"] < row["rowid"])
    return settled


def _create_state(rows: list[Json]) -> tuple[str | None, Json]:
    """What matching ledger ROWS (oldest first) prove
    about one create: ("opened", {number, html_url})
    when a completion row with a usable issue number
    stands, ("uncertain", {at, sending}) when an intent
    stands unresolved — `at` its earliest intent time,
    `sending` whether a sending marker stands for it,
    so a POST may already be in flight or landed —
    ("failed"/"not_sent", {}) when an authoritative
    outcome row proves the POST was rejected or never
    sent, (None, {}) when nothing names it. A
    completion row without a usable number proves a
    POST was sent but names no issue, so it reads as
    uncertain with `sending` set: the create reconciles
    against GitHub instead of answering with a number
    it does not have.

    Two rows can never be hidden by later rows. A
    confirmed completion is terminal: a delayed
    caller's preparation row appended after it does not
    un-open the issue, so the completion answers
    however new the intent above it is. And a
    not-sent row settles only the attempt it names
    (`intent_rowid`) — or, from before rows named
    their intent, an attempt no sending marker stands
    for: an expired peer that appends its refusal
    while another call's POST is unresolved refuses
    only itself, and the marker keeps governing until
    its own completion or settlement lands. A failed
    row is written only by the sender after GitHub
    rejected its POST, so it settles the sendings
    before it."""
    outcomes = [row for row in rows if row["verb"] != "open-issue-sending"]
    if not outcomes:
        return None, {}
    for row in outcomes:
        if row["verb"] == "open-issue":
            number = _valid_issue_number(row["ref"])
            if number is not None:
                # The completion names the payer
                # whose dispatch sent the POST
                # that opened it, when the sender
                # recorded one: the durable
                # evidence a broker interrupted
                # before its own marker recovers
                # the payer's transfer from.
                payer = row["detail"].get("payer")
                return "opened", {"number": number, "html_url": row["detail"].get("url"),
                                  "title": row["detail"].get("title"),
                                  **({"dispatch_payer": payer}
                                     if isinstance(payer, str) else {})}
    for row in outcomes:
        if row["verb"] == "open-issue":
            intents = [r for r in outcomes
                       if r["verb"] == "open-issue-intent" and r["rowid"] < row["rowid"]]
            at = min((r["at"] for r in intents), default=row["at"])
            payer = row["detail"].get("payer")
            return "uncertain", {"at": at, "sending": True,
                                 **({"dispatch_payer": payer}
                                    if isinstance(payer, str) else {})}
    sending_intents = {row["detail"].get("intent_rowid") for row in rows
                       if row["verb"] == "open-issue-sending"}
    # Settlement is per intent, never a boundary past
    # every earlier row: a named not-sent row settles
    # only the attempt it names, so a peer expiring
    # while another call's POST is in flight cannot
    # hide that call's intent (and its sending
    # marker) behind its own refusal. A failed row,
    # written by the sender itself after GitHub
    # rejected its POST, settles the intents that
    # stood before it. An unnamed not-sent row (from
    # before rows named their intent) settles the
    # intents before it only when no sending marker
    # stood before it.
    settled_intents: set[int] = set()
    settled_state: str | None = None
    intent_rows = [row for row in outcomes if row["verb"] == "open-issue-intent"]
    for row in outcomes:
        if row["verb"] == "open-issue-failed":
            # A rejection settles only its sender's
            # intent when the row names it: a peer's
            # prepared-but-unsent intent stays live, so
            # the peer's later claim is one the outcome
            # reader can see. An unnamed failure row
            # (written before rows named their intent)
            # settles the intents that stood before it.
            named = row["detail"].get("intent_rowid")
            if isinstance(named, int) and any(r["rowid"] == named for r in intent_rows):
                settled_intents.add(named)
            else:
                settled_intents.update(r["rowid"] for r in intent_rows if r["rowid"] < row["rowid"])
            settled_state = "failed"
        elif row["verb"] == "open-issue-not-sent":
            named = row["detail"].get("intent_rowid")
            if isinstance(named, int):
                if any(r["rowid"] == named for r in intent_rows):
                    settled_intents.add(named)
                    settled_state = "not_sent"
            elif not any(r["verb"] == "open-issue-sending" and r["rowid"] < row["rowid"]
                         for r in rows):
                settled_intents.update(r["rowid"] for r in intent_rows if r["rowid"] < row["rowid"])
                settled_state = "not_sent"
    intents = [row for row in intent_rows if row["rowid"] not in settled_intents]
    if intents:
        intent_ids = {row["rowid"] for row in intents}
        sendings = [row for row in rows if row["verb"] == "open-issue-sending"
                    and row["detail"].get("intent_rowid") in intent_ids]
        # The standing sending row names the
        # payer whose dispatch claimed the
        # POST attempt. The claim commits
        # before the POST, so a sender that
        # stopped between the two sent
        # nothing: the row proves whose
        # attempt stands (and bars a
        # duplicate), never that a dispatch
        # reached GitHub. It rides as
        # `sending_payer`, apart from the
        # `dispatch_payer` a completion row
        # proves, and only corroboration —
        # the landed issue a reconciliation
        # finds — may promote it to dispatch
        # evidence.
        payer = sendings[-1]["detail"].get("payer") if sendings else None
        return "uncertain", {"at": min(row["at"] for row in intents),
                             "sending": bool(sendings),
                             **({"sending_payer": payer}
                                if isinstance(payer, str) else {})}
    if settled_state is not None:
        if settled_state == "failed":
            # The standing rejection names its
            # dispatcher when the sender recorded
            # one: a rejected POST reached GitHub,
            # and the payer it was dispatched for
            # is the durable evidence binding that
            # rejection to its payer — the count
            # alone names no sender.
            failed = [row for row in outcomes if row["verb"] == "open-issue-failed"]
            payer = failed[-1]["detail"].get("payer") if failed else None
            return settled_state, {**({"dispatch_payer": payer}
                                       if isinstance(payer, str) else {})}
        return settled_state, {}
    return None, {}


def _recorded_create(repo: str, identity: str, title: str) -> tuple[str | None, Json]:
    """What the ledger proves about the create IDENTITY
    named TITLE on REPO (see `_create_state`). Raises
    when the ledger cannot be read: an unreadable
    ledger is not an empty one, and callers fail
    closed on it."""
    conn = _db()
    try:
        rows = _create_rows(conn, repo, identity, title)
    finally:
        conn.close()
    return _create_state(rows)


def _claim_create_send(repo: str, external: bool, title: str, identity: str,
                       intent_rowid: int | None = None,
                       reserve_allowance: bool = False,
                       draft_title: str | None = None,
                       expected_rejections: int | None = None,
                       payer: str | None = None) -> tuple[str, Json]:
    """Publishes this call as the one sender of the
    create IDENTITY, atomically: under the ledger's
    write lock (`BEGIN IMMEDIATE`, so no other process
    interleaves) it reads the create's rows and, when
    no sending marker stands for its unresolved
    intent, appends one naming that intent. The first
    writer wins; every later writer reads the marker
    and is told the outcome is ("uncertain", {at,
    sending}) instead of sending a second POST beside
    the first. ("send", {}) means the marker now
    stands and this call — and only this call — sends
    the POST immediately; ("opened", {number,
    html_url}) means a concurrent call already landed
    it. The caller records the intent first
    (`_record_intent`), so an intent always stands to
    name; a missing one is written here rather than
    sending unrecorded. ("ledger_unavailable", {})
    means nothing was published and nothing may be
    sent."""
    outcome: tuple[str, Json] | None = None
    try:
        conn = _db()
        try:
            with hand.transaction(conn):
                rows = _create_rows(conn, repo, identity, title)
                state, info = _create_state(rows)

                def _retire_own_preparation() -> None:
                    # This call returns without sending:
                    # its own preparation (the intent it
                    # recorded before claiming) retires by
                    # name, so it cannot stand as an
                    # unresolved intent beside the
                    # winner's outcome. Only its own: a
                    # peer's preparation is never settled
                    # here while that peer can still claim
                    # its send, and rows written before
                    # intents were named keep the legacy
                    # unnamed-row reading in _create_state.
                    if intent_rowid is None:
                        return
                    settled = _settled_intent_ids(rows)
                    own_standing = any(row["verb"] == "open-issue-intent"
                                       and row["rowid"] == intent_rowid
                                       and row["rowid"] not in settled for row in rows)
                    own_sending = any(row["verb"] == "open-issue-sending"
                                      and row["detail"].get("intent_rowid") == intent_rowid
                                      for row in rows)
                    if own_standing and not own_sending:
                        conn.execute(
                            "INSERT INTO gh_actions (at, verb, repo, external, ref, detail) "
                            "VALUES (?, ?, ?, ?, ?, ?)",
                            (hand.now(), "open-issue-not-sent", repo, int(external), None,
                             json.dumps({"title": title, "op": identity,
                                         "intent_rowid": intent_rowid}, ensure_ascii=False)),
                        )

                def _retire_reporting() -> dict:
                    # Retiring this call's preparation is
                    # cleanup, never the outcome: a peer's
                    # opened issue stays opened, and an
                    # in-flight peer's POST stays possibly
                    # landed, even when the retirement
                    # cannot commit. The failure is
                    # reported beside the outcome (and no
                    # send claim is granted on either
                    # path), never instead of it — a
                    # `ledger_unavailable` here would tell
                    # the caller nothing was sent about a
                    # create that may already stand.
                    try:
                        _retire_own_preparation()
                    except Exception as exc:  # noqa: BLE001 - cleanup failure, outcome stands
                        print(f"hands/gh: could not retire a create preparation on {repo}: "
                              f"{type(exc).__name__}", file=sys.stderr)
                        return {**info, "preparation_retire_failed": True}
                    return info

                if state == "opened":
                    outcome = ("opened", _retire_reporting())
                    return outcome
                if state == "uncertain" and info.get("sending"):
                    outcome = ("uncertain", _retire_reporting())
                    return outcome
                if intent_rowid is not None and any(
                        row["verb"] == "open-issue-not-sent"
                        and row["detail"].get("intent_rowid") == intent_rowid
                        for row in rows) and not any(
                        row["verb"] == "open-issue-sending"
                        and row["detail"].get("intent_rowid") == intent_rowid
                        for row in rows):
                    # A read-only reconciliation already
                    # retired this call's intent by name
                    # and answered its caller that nothing
                    # was sent: this writer must not send
                    # now and make that answer false. A
                    # fresh attempt records a fresh intent
                    # and claims normally.
                    outcome = ("retired", {})
                    return outcome
                if expected_rejections is not None:
                    # The charge paying for this send
                    # was bound to EXPECTED_REJECTIONS
                    # ledger rejections. Validate that
                    # count here, inside the claim's
                    # transaction: a rejection recorded
                    # after the caller's charge decision
                    # (a concurrent retry's send settling
                    # rejected) outruns the binding, and
                    # sending on it would ride a charge
                    # that send already spent. Refuse
                    # the claim unsent so the caller can
                    # charge afresh against the count
                    # this read proves.
                    rejections = sum(1 for row in rows if row["verb"] == "open-issue-failed")
                    if rejections != expected_rejections:
                        stale = {"rejections": rejections}
                        try:
                            _retire_own_preparation()
                        except Exception as exc:  # noqa: BLE001 - cleanup failure, outcome stands
                            print(f"hands/gh: could not retire a create preparation on {repo}: "
                                  f"{type(exc).__name__}", file=sys.stderr)
                            stale = {**stale, "preparation_retire_failed": True}
                        outcome = ("stale_charge", stale)
                        return outcome
                settled_ids = _settled_intent_ids(rows)
                intents = [row for row in rows if row["verb"] == "open-issue-intent"
                           and row["rowid"] not in settled_ids]
                # The marker binds the caller's own
                # intent, never the newest intent
                # standing: a peer that wrote its intent
                # last and then expires must not be able
                # to cancel the row this call's live
                # marker names. The live-marker check
                # above still spans the whole operation.
                own = next((row for row in intents if row["rowid"] == intent_rowid), None)
                if own is not None:
                    intent = own
                elif state == "uncertain" and intents:
                    intent = intents[-1]
                else:
                    at = hand.now()
                    cursor = conn.execute(
                        "INSERT INTO gh_actions (at, verb, repo, external, ref, detail) "
                        "VALUES (?, ?, ?, ?, ?, ?)",
                        (at, "open-issue-intent", repo, int(external), None,
                         json.dumps({"title": title, "op": identity, "marked": True,
                                     **({"draft_title": draft_title} if draft_title else {})},
                                    ensure_ascii=False)),
                    )
                    intent = {"rowid": int(cursor.lastrowid), "at": at}
                conn.execute(
                    "INSERT INTO gh_actions (at, verb, repo, external, ref, detail) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (hand.now(), "open-issue-sending", repo, int(external), None,
                     json.dumps({"title": title, "op": identity,
                                 "intent_rowid": intent["rowid"], "intent_at": intent["at"],
                                 **({"payer": payer} if payer is not None else {})},
                                ensure_ascii=False)),
                )
                if reserve_allowance:
                    # The day's external-issue slot is
                    # reserved inside this same
                    # transaction: a reservation that
                    # cannot be written rolls the
                    # sending marker back with it, so
                    # no marker stands eating the slot
                    # for a create that was never sent
                    # (and a retry can claim afresh).
                    conn.execute(
                        "INSERT INTO gh_actions (at, verb, repo, external, ref, detail) "
                        "VALUES (?, ?, ?, ?, ?, ?)",
                        (hand.now(), "open-issue-allowance", repo, 1, None,
                         json.dumps({"title": title, "intent_rowid": intent["rowid"],
                                     "op": identity}, ensure_ascii=False)),
                    )
                outcome = ("send", {"intent_rowid": intent["rowid"], "intent_at": intent["at"]})
                return outcome
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001 - nothing published, nothing sent
        if outcome is not None and outcome[0] in ("opened", "uncertain"):
            # The transaction body finished and read a
            # peer outcome; what failed is the COMMIT
            # that would have published this call's
            # preparation retirement. Cleanup failing
            # at commit must not replace the known
            # outcome with `ledger_unavailable` (which
            # callers read as unsent): the outcome
            # stands, the cleanup failure rides beside
            # it. A failed commit for a new sending
            # claim still falls through below, so no
            # POST goes out on an unpublished marker.
            print(f"hands/gh: could not commit a create preparation retirement on {repo}: "
                  f"{type(exc).__name__}", file=sys.stderr)
            return outcome[0], {**outcome[1], "preparation_retire_failed": True}
        print(f"hands/gh: could not claim a create send on {repo}: {type(exc).__name__}", file=sys.stderr)
        return "ledger_unavailable", {}


def _retire_unsent_intent(repo: str, external: bool, title: str, identity: str) -> tuple[str, Json]:
    """Retires the create IDENTITY's standing intent as
    not sent, atomically: under the ledger's write lock
    it re-reads the create's rows and, only when no
    sending marker stands for an unsettled intent,
    appends a not-sent row naming each such intent.
    ("retired", {}) means the retirement committed, so
    a writer still holding one of those intents finds
    it retired in `_claim_create_send` and sends
    nothing — the not-sent answer this retirement
    backs can never be made false by a send claimed
    after it. ("opened", info) means the re-read found
    the landed issue instead; ("uncertain", info)
    means a sending marker stands (a writer claimed
    the send after the caller's listing) or the
    retirement could not commit, so nothing is proven
    unsent. A re-read alone could not close that race:
    a writer can claim after any read, but not after
    this write commits."""
    try:
        conn = _db()
        try:
            with hand.transaction(conn):
                rows = _create_rows(conn, repo, identity, title)
                state, info = _create_state(rows)
                if state == "opened":
                    return "opened", info
                if state == "uncertain":
                    if info.get("sending"):
                        return "uncertain", info
                    settled = _settled_intent_ids(rows)
                    for row in rows:
                        if row["verb"] == "open-issue-intent" and row["rowid"] not in settled:
                            conn.execute(
                                "INSERT INTO gh_actions (at, verb, repo, external, ref, detail) "
                                "VALUES (?, ?, ?, ?, ?, ?)",
                                (hand.now(), "open-issue-not-sent", repo, int(external), None,
                                 json.dumps({"title": title, "op": identity,
                                             "intent_rowid": row["rowid"]}, ensure_ascii=False)),
                            )
                return "retired", {}
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001 - an uncommitted retirement proves nothing
        print(f"hands/gh: could not retire an unsent create intent on {repo}: {type(exc).__name__}",
              file=sys.stderr)
        return "uncertain", {}


def _op_mark(identity: str, title: str | None = None) -> str:
    """The create marker its body carries: the operation
    identity bound to the create's title, so the remote
    marker distinguishes creates exactly as the ledger
    does (one identity under two titles is two creates).
    An exact retry carries the same title, so its marker
    still recovers the issue after GitHub's title is
    edited — the marker lives in the body, not the
    title. Markers written before titles were bound
    name the identity alone and stay readable in
    `_reconcile_uncertain_create`."""
    if title is None:
        return f"<!-- oa-op:{identity} -->"
    bound = hashlib.sha256(title.encode()).hexdigest()[:16]
    return f"<!-- oa-op:{identity}:{bound} -->"


def _confirmed_rejection(exc: BaseException) -> bool:
    """GitHub answered and refused the create itself: an
    HTTP client error (not a timeout or rate limit, which
    say nothing about whether the write committed). A
    transport failure, a server error, or an unreadable
    reply leaves the outcome unknown — the POST may have
    landed — so it is never recorded as a rejection."""
    status = getattr(exc, "status", None)
    return isinstance(status, int) and 400 <= status < 500 and status not in (408, 429)


def _all_issues_by_creator(gh: GitHubApi, owner: str, name: str) -> list[Json]:
    """Every issue this account opened in the repository,
    open or closed, read whole: pages until a short page
    ends the listing. A page that cannot be read proves
    nothing, so the read fails instead of answering in
    part — an absence proof is only as good as its
    completeness."""
    found: list[Json] = []
    page = 1
    while True:
        batch = gh.call("GET", f"/repos/{owner}/{name}/issues",
                        query=(("state", "all"), ("creator", user()),
                               ("per_page", "100"), ("page", str(page))))
        if not isinstance(batch, list):
            raise hand.HandError("the issue listing did not answer with a list")
        found.extend(issue for issue in batch
                     if isinstance(issue, Mapping) and "pull_request" not in issue)
        if len(batch) < 100:
            return found
        page += 1
        if page > 50:
            raise hand.HandError("the issue listing did not end")


def _payer_evidence(recorded: Mapping[str, Any]) -> tuple[str | None, bool]:
    """The payer a recorded create names, and
    whether separate evidence already proves
    its dispatch reached GitHub: a completion
    row's `dispatch_payer` proves it, while a
    standing sending row's `sending_payer`
    names only whose attempt stands — the
    claim commits before the POST, so an
    unsent claim must not earn ownership.
    The payer rides either way so a landed
    issue this reconciliation finds can
    corroborate the sending row and record
    its payer on the completion."""
    proven = recorded.get("dispatch_payer")
    if isinstance(proven, str):
        return proven, True
    sending = recorded.get("sending_payer")
    return (sending if isinstance(sending, str) else None), False


def _reconcile_uncertain_create(gh: GitHubApi, owner: str, name: str, repo: str,
                                identity: str, title: str, intent_at: float,
                                sending: bool, external: bool,
                                candidate_titles: Any = (),
                                dispatch_payer: str | None = None,
                                payer_proven: bool = False) -> Json | None:
    """An intent with no completion: the POST may have
    landed and its record been lost. GitHub itself
    settles it before any second POST, by the operation
    mark the create carried in its body — never by title
    alone, which another create can share, and across
    closed issues too, since a landed issue closed or
    retitled before the replay is still the create's
    answer. A listing that cannot be read whole proves
    nothing and answers retryable uncertainty. The
    answer is `open_uncertain`, never `open_not_sent`:
    the POST may have landed, so no caller may read
    this as "nothing was sent".

    None — the one answer that lets the caller send —
    needs two proofs together: the whole listing holds
    no candidate (below), and no sending marker stands
    for the intent. The marker is claimed atomically
    immediately before the POST (`_claim_create_send`),
    so its absence proves no POST was ever attempted
    for this intent: the writer died before sending,
    and the caller may claim the marker and send. With
    a marker standing, an empty listing proves
    nothing — the first POST may still be in flight,
    or its issue may have been deleted or transferred
    before this read — so the outcome stays uncertain
    rather than risking a duplicate. A landed create
    whose completion record was lost and whose issue
    was then deleted therefore stays uncertain for
    good; that is the accepted price of never
    publishing the same create twice."""
    # The uncertain answer says whether a POST
    # attempt stands behind it: `sending` is
    # the marker a dispatch claims immediately
    # before its POST, so an answer with the
    # marker standing follows a claimed
    # attempt, while one without it is a
    # read-only answer that sent nothing. The
    # claim alone is no dispatch evidence —
    # a sender can stop between claiming and
    # posting — so the answer names a
    # `dispatch_payer` only when separate
    # evidence (`payer_proven`, a completion
    # row) already proves that payer's POST
    # reached GitHub. An unproven sending
    # payer still rides into the completion
    # below when the listing corroborates it
    # with the landed issue itself.
    uncertain: Json = {"open_uncertain": True, "repo": repo, "op": identity,
                       "post_attempted": bool(sending),
                       **({"dispatch_payer": dispatch_payer}
                          if payer_proven and dispatch_payer is not None else {}),
                       **({"external": True} if external else {})}
    try:
        listing = _all_issues_by_creator(gh, owner, name)
    except Exception:  # noqa: BLE001 - unreadable is retryable, never absence
        return uncertain
    # A draft the ledger binds to more than one
    # admitted title names several creates: its
    # reconciliation tries each candidate's
    # title-bound marker, and only a unique
    # match answers. Two candidates standing
    # in the listing keep the outcome
    # uncertain — answering with either would
    # combine one create's issue with the
    # other's title. The primary title always
    # rides first; the legacy marker below
    # answers for it alone.
    titles: list[str] = []
    for candidate in (title, *(candidate_titles or ())):
        if isinstance(candidate, str) and candidate and candidate not in titles:
            titles.append(candidate)
    marks = {candidate: _op_mark(identity, candidate) for candidate in titles}
    legacy_mark = _op_mark(identity)
    hits: list[tuple[Json, list[str]]] = []
    for issue in listing:
        body_text = issue.get("body") or ""
        matched = [candidate for candidate in titles if marks[candidate] in body_text]
        if not matched:
            # A marker written before titles were bound
            # names the identity alone: it answers this
            # create only while the issue still carries
            # this create's title, since the same legacy
            # mark under another title is another
            # create's filing. A retitled legacy issue
            # falls to the candidate scan below and
            # stays uncertain rather than answering the
            # wrong create.
            if legacy_mark not in body_text or issue.get("title") != title:
                continue
            matched = [title]
        hits.append((issue, matched))
    if len(hits) > 1:
        return uncertain
    for issue, matched in hits:
        if len(matched) != 1:
            return uncertain
        title = matched[0]
        number = _valid_issue_number(issue.get("number"))
        if number is None:
            # The mark names this create, but the listing
            # cannot name its issue: recording a
            # completion without a number would strand
            # every later replay on an unusable answer,
            # so the intent stands and the outcome stays
            # uncertain.
            return uncertain
        # The marker confirms a create whose own
        # send returned before its cache
        # invalidation: ordinary listings cached
        # since must not omit the issue for the
        # rest of their TTL. Best-effort, as after
        # a fresh create — a cache failure never
        # replaces the confirmed result.
        try:
            cache.forget("issues", f"{owner.lower()}/{name.lower()}")
        except Exception:  # noqa: BLE001 - the issue stands either way
            pass
        _record("open-issue", repo, external, number, url=issue.get("html_url"),
                title=title, op=identity, reconciled=True,
                **({"payer": dispatch_payer} if dispatch_payer is not None else {}))
        # The admitted title rides the answer, as on
        # the fresh and ledger paths: health binds
        # its close checks to the title the hand
        # published, and a recovery answer without
        # it leaves health comparing against its
        # own unstyled draft — a guard-styled
        # published title then reads as an operator
        # retitle. The helper's title argument is
        # that admitted title; the listing's
        # current title is not, since an operator
        # may have changed it since.
        return {"opened_issue": repo, "number": number, "title": title,
                "html_url": issue.get("html_url"), "already_opened": True,
                **({"external": True} if external else {})}
    # No issue carries the mark. That alone is not proof
    # the POST never landed: the mark lives in the issue
    # body, and a body edit can remove it after GitHub
    # accepted the create. What settles it is whether
    # the listing holds anything that could be the
    # landed create — an issue this account opened at
    # or after the intent (a landed create cannot
    # predate its own intent, beyond clock skew). Such
    # a candidate, mark or no mark, same title or
    # retitled, keeps the outcome uncertain and no
    # second POST goes out under this identity. No
    # candidate at all settles it only beside the
    # sending marker's absence (see the docstring): a
    # marker standing means a POST may be in flight or
    # its issue already gone, and an empty listing
    # cannot tell those from a POST that never landed.
    for issue in listing:
        try:
            created = datetime.fromisoformat(str(issue.get("created_at")).replace("Z", "+00:00"))
        except ValueError:
            created = None
        if created is None or created.tzinfo is None or created.timestamp() >= intent_at - 300:
            return uncertain
    return uncertain if sending else None



def _recorded_create_by_op(repo: str, identity: str, draft_title: str | None = None) -> tuple[str | None, Json, str | None]:
    """The ledger's verdict on the create IDENTITY on
    REPO, matched by the operation name alone, with
    the admitted title its rows carry. Only the
    guard-refusal reconciliation below reads this
    way: the guard's refusal withholds the cleaned
    title the rows were written under, and an
    explicit `op` is the caller's own name for this
    one create, so its rows answer for it. The
    title-exact `_recorded_create` stays the reader
    every send path uses."""
    conn = _db()
    try:
        rows = conn.execute(
            "SELECT rowid, at, verb, ref, detail FROM gh_actions WHERE repo = ? COLLATE NOCASE AND verb IN "
            f"({', '.join('?' for _ in _CREATE_VERBS)}) ORDER BY rowid ASC",
            (repo, *_CREATE_VERBS),
        ).fetchall()
    finally:
        conn.close()
    matched: list[Json] = []
    admitted: str | None = None
    for rowid, at, verb, ref, detail in rows:
        try:
            named = json.loads(detail or "{}")
        except ValueError:
            continue
        if named.get("op") != identity:
            continue
        matched.append({"rowid": int(rowid), "at": float(at), "verb": verb,
                        "ref": ref, "detail": named})
        if isinstance(named.get("title"), str):
            admitted = named["title"]
    # One operation identity can carry two
    # creates under different titles (the hand
    # permits the reuse): their outcomes must
    # never combine — the first create's issue
    # beside the second's title names the wrong
    # issue for the draft. Resolve the draft to
    # the one recorded create its title names;
    # a draft no recorded title distinguishes
    # answers uncertain, and only a history
    # identifying one create keeps the plain
    # fallback.
    # Each intent is keyed by the draft it was
    # styled from: the binding recorded beside
    # the admitted title. An intent written
    # before bindings existed keys by its
    # admitted title alone, so an old history
    # whose draft cannot be distinguished from
    # another create's stays uncertain below
    # rather than guessing.
    intent_titles = [(row["rowid"],
                      row["detail"]["draft_title"] if isinstance(row["detail"].get("draft_title"), str)
                      else row["detail"]["title"])
                     for row in matched
                     if row["verb"] == "open-issue-intent"
                     and isinstance(row["detail"].get("title"), str)]
    distinct_titles = {title for _rowid, title in intent_titles}
    # A recorded draft binding names the one
    # draft a create answers for: a different
    # draft under the same identity is never
    # answered with that create's issue, even
    # when the history holds a single create.
    # An intent written before bindings
    # existed keys by its admitted title
    # alone, so only a draft naming that
    # title exactly is established as its
    # own; any other draft — one a styled
    # publish could have come from included —
    # cannot be told apart from a different
    # create under the reused identity, and
    # answers uncertain rather than borrowing
    # the recorded issue.
    if draft_title is not None and intent_titles and draft_title not in distinct_titles:
        at = min((row["at"] for row in matched), default=0.0)
        return "uncertain", {"at": at, "sending": True}, None
    # One raw draft can publish under two
    # admitted titles while its draft key
    # stays a single distinct title: that
    # draft names two creates, and combining
    # their rows would answer with the first
    # create's issue beside the second's
    # title. A draft whose intents record
    # more than one admitted title identifies
    # no single create, whichever branch
    # below would otherwise answer it.
    admitted_by_draft: dict[str, set[str]] = {}
    for row in matched:
        if row["verb"] == "open-issue-intent" and isinstance(row["detail"].get("title"), str):
            key = row["detail"]["draft_title"] \
                if isinstance(row["detail"].get("draft_title"), str) else row["detail"]["title"]
            admitted_by_draft.setdefault(key, set()).add(row["detail"]["title"])
    ambiguous = (len(admitted_by_draft.get(draft_title, ())) > 1 if draft_title is not None
                 else any(len(titles) > 1 for titles in admitted_by_draft.values()))
    if ambiguous:
        at = min((row["at"] for row in matched), default=0.0)
        # The admitted titles this draft names
        # ride with the verdict: reconciliation
        # tries each candidate's title-bound
        # marker and answers only a unique
        # match, instead of falling back to
        # the raw draft title whose marker no
        # filed issue carries. A draft the
        # ledger never bound names no
        # candidates — its uncertainty is the
        # unestablished-draft kind above, and
        # no recorded title may be borrowed
        # for it.
        candidates = (sorted(admitted_by_draft.get(draft_title, ()))
                      if draft_title is not None else [])
        return "uncertain", {"at": at, "sending": True,
                             "candidate_titles": candidates}, None
    if len(distinct_titles) > 1:
        if draft_title in distinct_titles:
            # Resolve the draft to the admitted
            # title its intents record, then
            # evaluate every row of that create
            # instead of a contiguous row range:
            # the hand keys sends by admitted
            # title, so a completion recorded
            # after another draft intervened
            # still answers for this draft, and
            # a range ending at the intervening
            # draft's first intent would miss it
            # behind the draft's own old
            # rejection. A row belongs to the
            # create when it is one of its
            # intents, names one of those
            # intents, or carries its admitted
            # title; a row naming none of these
            # proves nothing about this create.
            # A draft whose intents record more
            # than one admitted title identifies
            # no single create and answers
            # uncertain.
            admitted_titles = {
                row["detail"]["title"] for row in matched
                if row["verb"] == "open-issue-intent"
                and isinstance(row["detail"].get("title"), str)
                and (row["detail"]["draft_title"]
                     if isinstance(row["detail"].get("draft_title"), str)
                     else row["detail"]["title"]) == draft_title}
            if len(admitted_titles) != 1:
                at = min((row["at"] for row in matched), default=0.0)
                return "uncertain", {"at": at, "sending": True,
                                     "candidate_titles": sorted(admitted_titles)}, None
            create_title = admitted_titles.pop()
            # Every intent for the admitted title
            # belongs to this create, whichever raw
            # draft it came from: two drafts can
            # normalize to the same admitted title,
            # and dropping a sibling draft's
            # unresolved intent would answer failed
            # for a POST that may have landed. The
            # ambiguity check above still refuses a
            # draft naming two admitted titles.
            intent_ids = {row["rowid"] for row in matched
                          if row["verb"] == "open-issue-intent"
                          and row["detail"].get("title") == create_title}
            create_rows = [row for row in matched
                           if row["rowid"] in intent_ids
                           or row["detail"].get("intent_rowid") in intent_ids
                           or (row["verb"] != "open-issue-intent"
                               and row["detail"].get("title") == create_title)]
            state, info = _create_state(create_rows)
            # The create's admitted title rides
            # the answer — the completion row's
            # own title, else the intents' —
            # never the raw draft, whose marker
            # the published issue does not carry.
            segment_admitted = info.get("title") if isinstance(info.get("title"), str) else create_title
            return state, info, segment_admitted
        at = min((row["at"] for row in matched), default=0.0)
        return "uncertain", {"at": at, "sending": True}, None
    state, info = _create_state(matched)
    return state, info, admitted


def _recorded_create_after_guard(repo: str, identity: str, title: str,
                                 guard_refused: bool) -> tuple[str | None, Json, str]:
    """The ledger's verdict for a create lookup,
    with the title the lookup may answer under.
    The title-exact reader decides first. When
    the guard refused a read-only reconciliation
    it withheld the styled title the earlier
    attempt published under — the raw draft's
    title (`the model — is down`) names no row
    the styled publish (`the model, is down`)
    wrote — so a miss there falls back to the
    operation-only reader: the identity (the
    caller's `op`, or the title's own `[oa:]`
    mark) is this one create's name, and its
    rows carry the admitted title every later
    step (the mark, the retirement, the answer)
    must use. Without a refusal the styled
    title is in hand and a title-exact miss is
    a different create, never this one's
    answer."""
    state, recorded = _recorded_create(repo, identity, title)
    if state is None and guard_refused:
        state, recorded, admitted = _recorded_create_by_op(repo, identity, title)
        if admitted:
            title = admitted
    return state, recorded, title


def _reconcile_refused_create(body: Mapping[str, Any], repo: str, owner: str, name: str,
                              gh: GitHubApi, external: bool) -> Json | None:
    """What a guard-refused create may still learn
    read-only: whether its earlier attempt already
    landed. The refusal blocks every new POST, but
    it must not block confirmation of a notice
    GitHub already accepted — recovery would stop
    at `uncertain` forever, never adopting the
    standing issue. Returns the reconciliation's
    answer (opened, or uncertain while the proof
    is incomplete), or None when the ledger and
    listing together prove nothing was sent, so
    the caller re-raises the refusal. An
    unreadable ledger answers ledger_unavailable:
    nothing is proven either way, and no POST may
    go out on the refusal's say-so alone."""
    title = _string(body, "title")
    try:
        identity = _create_identity(body, title)
    except hand.HandError:
        return None
    if identity is None:
        return None
    ext = {"external": True} if external else {}
    try:
        state, recorded = _recorded_create(repo, identity, title)
        admitted = title
        if state is None and "op" in body:
            state, recorded, by_op_title = _recorded_create_by_op(repo, identity, title)
            admitted = by_op_title or title
    except Exception:  # noqa: BLE001 - an unreadable ledger is not an empty one
        return {"open_not_sent": True, "ledger_unavailable": True, "repo": repo, **ext}
    if state == "opened":
        return {"opened_issue": repo, "number": recorded.get("number"), "title": admitted,
                "html_url": recorded.get("html_url"), "already_opened": True, **ext}
    if state == "uncertain":
        payer, proven = _payer_evidence(recorded)
        return _reconcile_uncertain_create(
            gh, owner, name, repo, identity, admitted, recorded["at"],
            bool(recorded.get("sending")), external,
            recorded.get("candidate_titles") or (),
            dispatch_payer=payer, payer_proven=proven)
    return None


def _guarded_for_create(body: Mapping[str, Any], repo: str, judge: bool) -> tuple[dict[str, str], bool]:
    """The fields a create publishes — or, for a
    read-only reconciliation, the fields it looks
    up — and whether the guard refused that
    reconciliation. A reconciliation publishes
    nothing: it asks the ledger and the listing
    whether an earlier attempt landed, under the
    title that attempt filed. The guard screening
    the draft again must not block that read: a
    draft the guard now refuses may already stand
    on GitHub, and only the read can say so. A
    refused reconciliation proceeds on the raw
    fields for the lookup alone, flagged so the
    lookup can fall back to the operation's own
    rows (`_recorded_create_after_guard`): the
    raw title names no row the styled publish
    wrote, and answering from it alone would
    call a landed create not sent. Every path
    that can POST still goes through `guarded`
    and raises on refusal."""
    fields = {"title": _string(body, "title"), "body": _string(body, "body")}
    if body.get("reconcile_only") is True:
        try:
            return guarded(fields, "issue", {"repo": repo}, judge), False
        except hand.Refused:
            return fields, True
    return guarded(fields, "issue", {"repo": repo}, judge), False

def _record_deadline_refusal(repo: str, external: bool, title: str, identity: str | None,
                             draft_title: str | None = None) -> None:
    """A deadline refusal ledgered against the exact
    attempt it refuses: the call records its own
    intent first and the not-sent row names it, so
    the row can never settle another caller's
    standing preparation by title. No intent row,
    no not-sent row: the refusal still answers
    open_not_sent, and the ledger keeps whatever
    earlier attempts prove."""
    intent_rowid = _record_intent(repo, external, title, identity, draft_title=draft_title)
    if intent_rowid:
        _record("open-issue-not-sent", repo, external, None, title=title,
                intent_rowid=intent_rowid,
                **({"op": identity} if identity else {}))


def open_issue(body: Any, gh: GitHubApi | None = None, *, judge: bool = True) -> Json:
    """`judge=False` is for an operator script's own fixed text (the health
    alarm, bin/lib/health.py), never for anything the command line passes.
    `labels` (optional, up to 5) are added after it opens; one the repository
    refuses never fails the call (`labelled` says what stuck). `not_after`
    (optional) is the create's execution deadline: a create queued past it
    — behind the broker's lock, say — is refused `open_not_sent` instead of
    publishing on evidence that has gone stale since the caller decided."""
    body = _body(body, ("repo", "title", "body"), ("labels", "not_after", "op", "reconcile_only",
                                                  "fresh_rejections", "payer"))
    if "fresh_rejections" in body and (type(body["fresh_rejections"]) is not int
                                       or body["fresh_rejections"] < 0):
        # The count a retry's fresh charge was bound
        # to: a malformed one must never read as no
        # binding (the claim would send unchecked)
        # or as a count no ledger can hold.
        raise hand.HandError('"fresh_rejections" is the nonnegative rejection count '
                             "the send's charge was bound to")
    if "reconcile_only" in body and not isinstance(body["reconcile_only"], bool):
        # A malformed read-only flag must never read as
        # permission to write: refuse it outright, on
        # both the own-repo and external paths (this
        # validation runs before the split).
        raise hand.HandError('"reconcile_only" must be true or false')
    if "payer" in body and not isinstance(body["payer"], str):
        # The payer names whose paid send this
        # dispatch is, recorded with the send
        # claim so an interrupted caller's
        # transfer recovers from the ledger: a
        # malformed one must never record a
        # send under a name no proof can match.
        raise hand.HandError('"payer" is the workflow whose paid send this dispatch is')
    payer = body.get("payer")
    reconcile_only = body.get("reconcile_only") is True
    deadline = _create_deadline(body)
    owner, name = split_repo(body["repo"])
    if not is_own(owner):
        return _open_external_issue(body, owner, name, gh, judge, deadline)
    owner, name, repo = _own_repo(body["repo"], "opens issues")
    labels = body.get("labels")
    if labels is not None and not (isinstance(labels, list) and 1 <= len(labels) <= 5
                                   and all(isinstance(x, str) and 0 < len(x) <= 50 for x in labels)):
        raise hand.HandError('"labels" must be a list of 1 to 5 label names')
    try:
        fields, guard_refused = _guarded_for_create(body, repo, judge)
    except hand.Refused:
        # The guard refuses this draft, so nothing new
        # may POST — but an earlier attempt under this
        # identity may already stand on GitHub, and
        # only a read can say so. Confirm it read-only
        # before answering: an opened or still-uncertain
        # create is answered from that proof, and the
        # refusal stands only when the read proves
        # nothing was sent. A rehearsal reconciles
        # nothing: it must refuse exactly what the
        # live call refuses, without writing a
        # completion row for a create it only previewed.
        if not hand.dry_run():
            settled = _reconcile_refused_create(body, repo, owner, name, gh or GitHubApi.from_settings(), False)
            if settled is not None:
                return settled
        raise
    # The identity is validated before the rehearsal
    # preview: a preview that accepts what the live call
    # refuses teaches the caller a create it cannot make.
    identity = _create_identity(body, fields["title"])
    if hand.dry_run():
        return {"dry_run": True, "would_open_issue": repo, "title": fields["title"], "body": fields["body"],
                **({"labels": labels} if labels else {})}
    gh = gh or GitHubApi.from_settings()
    if identity is not None:
        # A replay of a create that already landed — the
        # caller's beat stopped after the POST but before
        # its queue dropped the item — is answered from
        # the ledger, never published twice. The external
        # path's one-open-issue search cannot guard this
        # path; the write-ahead row can, once it is read
        # as the idempotency key it already is.
        try:
            state, recorded, admitted_title = _recorded_create_after_guard(
                repo, identity, fields["title"], guard_refused)
            fields = {**fields, "title": admitted_title}
        except Exception:  # noqa: BLE001 - an unreadable ledger is not an empty one
            # The ledger cannot be read, so nothing about
            # this identity is proven and no POST may go
            # out on a guess: fail closed with the same
            # not-sent answer a failed intent write
            # returns, so callers record the error and
            # retry instead of the exception escaping.
            return {"open_not_sent": True, "ledger_unavailable": True, "repo": repo}
        if state == "opened":
            return {"opened_issue": repo, "number": recorded.get("number"), "title": fields["title"],
                    "html_url": recorded.get("html_url"), "already_opened": True}
        proven_unsent = False
        if state == "uncertain":
            # The historical payer evidence rides
            # apart: it names the earlier attempt
            # for reconciliation, never this
            # request's payer — an intent-only
            # record proves no payer, and the
            # send this call may claim below must
            # record the payer that actually pays
            # for it.
            hist_payer, proven = _payer_evidence(recorded)
            reconciled = _reconcile_uncertain_create(
                gh, owner, name, repo, identity, fields["title"], recorded["at"],
                bool(recorded.get("sending")), False,
                recorded.get("candidate_titles") or (),
                dispatch_payer=hist_payer, payer_proven=proven)
            if reconciled is not None:
                return reconciled
            # No candidate and no sending marker: the
            # earlier writer died before sending, so
            # this call may claim the send below.
            proven_unsent = True
        if reconcile_only:
            # Read-only reconciliation only: the caller
            # could not charge a new send today, so the
            # ledger and listing above may confirm an
            # opening but nothing may POST. An intent
            # still standing stays uncertain — unless
            # the reconciliation just proved it unsent
            # (a readable listing, no candidate, no
            # sending marker). That proof rests on a
            # snapshot: a writer holding the same
            # intent can claim its send after the
            # listing and POST beside this answer, so
            # the not-sent answer stands only once a
            # ledger write retires the intent by name
            # (`_retire_unsent_intent`), which blocks
            # that writer's claim. Until the retirement
            # commits — or when its re-read finds the
            # send claimed meanwhile — the outcome
            # stays uncertain, never not-sent. A
            # settled or absent intent sent nothing
            # either way.
            if state == "uncertain" and proven_unsent:
                retired, rinfo = _retire_unsent_intent(repo, False, fields["title"], identity)
                if retired == "opened":
                    return {"opened_issue": repo, "number": rinfo.get("number"), "title": fields["title"],
                            "html_url": rinfo.get("html_url"), "already_opened": True}
                if retired != "retired":
                    # A send stands claimed meanwhile:
                    # a POST attempt exists, but this
                    # read-only answer names no payer
                    # for it — the claimant's own
                    # dispatch records that evidence.
                    return {"open_uncertain": True, "post_attempted": True,
                            "repo": repo, "op": identity}
            elif state == "uncertain":
                return {"open_uncertain": True,
                        "post_attempted": bool(recorded.get("sending")),
                        **({"dispatch_payer": recorded["dispatch_payer"]}
                           if isinstance(recorded.get("dispatch_payer"), str) else {}),
                        "repo": repo, "op": identity}
            return {"open_not_sent": True, "reconcile_only": True, "repo": repo, "op": identity}
    if reconcile_only:
        return {"open_not_sent": True, "reconcile_only": True, "repo": repo}
    if _deadline_passed(deadline):
        # The refusal is recorded against the exact
        # attempt it refuses: this call first records
        # its own intent, and the not-sent row names
        # it. An unnamed row would settle by title
        # and could retire another caller's standing
        # preparation under the same words.
        intent_rowid = _record_intent(repo, False, fields["title"], identity,
                                      draft_title=_string(body, "title"))
        if intent_rowid:
            _record("open-issue-not-sent", repo, False, None, title=fields["title"],
                    intent_rowid=intent_rowid,
                    **({"op": identity} if identity else {}))
        return {"open_not_sent": True, "deadline_passed": True, "repo": repo}
    # An identified create records no intent of its
    # own here: the claim below writes the intent and
    # the sending marker in one transaction, so a
    # ledger that fails between the two writes rolls
    # both back and no intent stands reading
    # `uncertain` for a create that was never sent.
    # An unidentified create has no claim to ride,
    # so its intent commits first, as before.
    intent_rowid = None
    if identity is None:
        intent_rowid = _record_intent(repo, False, fields["title"], identity,
                                      draft_title=_string(body, "title"))
        if not intent_rowid:
            # No intent row, no POST: without it a sent create
            # whose completion row was lost would read back as
            # `no_record` — proof it never arrived — and a
            # caller could refund a create GitHub accepted.
            # Nothing was sent, so the answer is the same
            # not-sent shape a passed deadline returns.
            return {"open_not_sent": True, "ledger_unavailable": True, "repo": repo}
    if _deadline_passed(deadline):
        if identity is not None:
            _record_deadline_refusal(repo, False, fields["title"], identity,
                                     draft_title=_string(body, "title"))
            return {"open_not_sent": True, "deadline_passed": True, "repo": repo}
        # The intent write itself can wait on other
        # writers past the deadline: the POST is this
        # hand's to initiate, so it is rechecked here,
        # immediately before sending. The not-sent row
        # lands after the intent, so create-outcome
        # still proves the create unsent.
        _record("open-issue-not-sent", repo, False, None, title=fields["title"],
                intent_rowid=intent_rowid,
                **({"op": identity} if identity else {}))
        return {"open_not_sent": True, "deadline_passed": True, "repo": repo}
    if identity is not None:
        # The sending marker is claimed atomically, so
        # two overlapping calls with this identity
        # cannot both send: the loser reads the marker
        # and reconciles instead of POSTing beside the
        # winner. The deadline decision stands at the
        # claim — no refusal follows it, so a marker
        # standing always means its POST was attempted.
        claim, claimed = _claim_create_send(repo, False, fields["title"], identity,
                                            intent_rowid=intent_rowid,
                                            draft_title=_string(body, "title"),
                                            expected_rejections=(body.get("fresh_rejections")
                                                                 if type(body.get("fresh_rejections")) is int
                                                                 else None),
                                            payer=payer)
        if claim == "opened":
            return {"opened_issue": repo, "number": claimed.get("number"), "title": fields["title"],
                    "html_url": claimed.get("html_url"), "already_opened": True,
                    **({"preparation_retire_failed": True} if claimed.get("preparation_retire_failed") else {})}
        if claim == "uncertain":
            payer, proven = _payer_evidence(claimed)
            reconciled = _reconcile_uncertain_create(
                gh, owner, name, repo, identity, fields["title"], claimed["at"], True, False,
                dispatch_payer=payer, payer_proven=proven)
            if claimed.get("preparation_retire_failed"):
                reconciled = {**reconciled, "preparation_retire_failed": True}
            return reconciled
        if claim == "stale_charge":
            # The rejection count outran the charge
            # bound to it after the caller decided:
            # nothing was sent, and the count this
            # claim read rides back so the caller
            # charges afresh against it.
            return {"open_not_sent": True, "stale_charge": True,
                    "rejections": claimed.get("rejections"), "repo": repo, "op": identity}
        if claim == "retired":
            # A read-only reconciliation retired this
            # intent and already answered its caller
            # that nothing was sent: this attempt
            # sends nothing either, and a retry under
            # the same identity records a fresh intent.
            return {"open_not_sent": True, "retired": True, "repo": repo, "op": identity}
        if claim != "send":
            # The claim's transaction rolled back:
            # the intent it would have written rolled
            # back with the marker, so nothing of
            # this attempt stands in the ledger and
            # nothing was sent — no not-sent row is
            # owed, and an unnamed one could settle
            # another caller's preparation by title.
            return {"open_not_sent": True, "ledger_unavailable": True, "repo": repo}
        if _deadline_passed(deadline):
            # The claim's own ledger write can wait on
            # other writers past the deadline: the marker
            # stands, but the POST is still this hand's
            # to initiate, so an expired claim sends
            # nothing and settles its own marker by name
            # instead of leaving it governing a POST
            # that will never go out.
            _record("open-issue-not-sent", repo, False, None, title=fields["title"],
                    intent_rowid=claimed.get("intent_rowid"), op=identity)
            return {"open_not_sent": True, "deadline_passed": True, "repo": repo}
    sent_body = fields["body"] + (f"\n\n{_op_mark(identity, fields['title'])}" if identity else "")
    try:
        opened = gh.open_issue(owner, name, fields["title"], sent_body)
    except Exception as exc:
        if not _confirmed_rejection(exc):
            # GitHub may have committed this create and
            # lost the reply on its way back: the intent
            # stands as the record, the outcome stays
            # uncertain, and a retry reconciles by the
            # operation mark instead of posting again.
            # Answered as its own result, not raised: a
            # HandError reads as an ordinary failure, and
            # a caller that drops the create on it loses
            # the identity that would reconcile it.
            return {"open_uncertain": True, "post_attempted": True, "repo": repo,
                    **({"dispatch_payer": payer} if payer is not None else {}),
                    **({"op": identity} if identity else {})}
        # The create reached GitHub and was rejected: ledger
        # it under its title, so a caller whose answer was
        # lost can still tell a sent-and-rejected create
        # (attempt stands) from one refused unsent.
        _record("open-issue-failed", repo, False, None, title=fields["title"],
                intent_rowid=(claimed.get("intent_rowid") if identity is not None else intent_rowid),
                **({"op": identity} if identity else {}),
                **({"payer": payer} if payer is not None else {}))
        raise
    try:
        # The next listing of THIS repository must see this issue
        # at once; other repositories' listings are untouched.
        cache.forget("issues", f"{owner.lower()}/{name.lower()}")
    except Exception:  # noqa: BLE001 - the issue is open either way; a stale listing only delays seeing it
        pass
    number = _valid_issue_number(opened.get("number"))
    if number is None:
        # GitHub answered success without naming the
        # issue (an empty reply): the create may have
        # landed, but nothing here can name it, so no
        # completion is recorded — the intent and its
        # sending marker stand, the outcome stays
        # uncertain, and a retry reconciles by the
        # operation mark instead of answering with a
        # number this reply never gave.
        return {"open_uncertain": True, "post_attempted": True, "repo": repo,
                **({"dispatch_payer": payer} if payer is not None else {}),
                **({"op": identity} if identity else {})}
    _record("open-issue", repo, False, number, url=opened.get("html_url"), title=fields["title"],
            **({"op": identity} if identity else {}),
            **({"payer": payer} if payer is not None else {}))
    out = {"opened_issue": repo, "number": number, "html_url": opened.get("html_url"),
           "title": fields["title"]}
    if labels:
        # Asked for, never required (as hands/ladder labels its proposals): a
        # label the repository does not have leaves the issue open, unlabelled.
        try:
            gh.call("POST", f"/repos/{owner}/{name}/issues/{number}/labels", body={"labels": labels})
            out["labelled"] = list(labels)
        except Exception:  # noqa: BLE001 - the issue is open either way
            out["labelled"] = []
    return out


def _open_external_issue(body: Mapping[str, Any], owner: str, name: str, gh: GitHubApi | None, judge: bool,
                         deadline: datetime | None = None) -> Json:
    """An issue on somebody else's project (docs/mind.md, "Reach"): through
    the guard, carrying DISCLOSURE like a pull request there, and under the
    same kind of rules, cheapest first: the day's cap
    (`GH_MAX_EXTERNAL_ISSUES_PER_DAY`), one open issue of Teeny's a project,
    the project's own policy on AI contributions. No labels: those are the
    maintainers'. A rehearsal asks GitHub nothing."""
    repo = f"{owner}/{name}"
    payer = body.get("payer") if isinstance(body.get("payer"), str) else None
    if max_external_issues() == 0:
        _spend_external("issues", 0, "GH_MAX_EXTERNAL_ISSUES_PER_DAY", 0)  # refuses, saying so
    try:
        fields, guard_refused = _guarded_for_create(body, repo, judge)
    except hand.Refused:
        # As on the own-repo path: the refusal blocks
        # every new POST, never the read-only
        # confirmation of a create that may already
        # stand. A rehearsal refuses without reading.
        if not hand.dry_run():
            settled = _reconcile_refused_create(body, repo, owner, name, gh or GitHubApi.from_settings(), True)
            if settled is not None:
                return settled
        raise
    # As on the own-repo path, the identity is validated
    # before the rehearsal preview, and it is recorded
    # here too: an external create's outcome resolves by
    # the same identity, never silently dropped.
    identity = _create_identity(body, fields["title"])
    text = fields["body"].rstrip() + (f"\n\n{_op_mark(identity, fields['title'])}" if identity else "") + "\n\n" + DISCLOSURE
    if hand.dry_run():
        return {"dry_run": True, "would_open_issue": repo, "title": fields["title"], "body": text, "external": True}
    # The cap and the one-open-issue rule are read, then spent: one lock across
    # both, the one open_pr holds, so two calls cannot both pass.
    with hand.lock("gh-pr"):
        gh = gh or GitHubApi.from_settings()
        if identity is not None:
            # A replay of an external create that already
            # landed is answered from the ledger before
            # the day's cap is spent again on it, and an
            # uncertain one reconciles by its operation
            # mark before any second POST.
            try:
                state, recorded, admitted_title = _recorded_create_after_guard(
                    repo, identity, fields["title"], guard_refused)
                fields = {**fields, "title": admitted_title}
            except Exception:  # noqa: BLE001 - an unreadable ledger is not an empty one
                return {"open_not_sent": True, "ledger_unavailable": True, "repo": repo, "external": True}
            if state == "opened":
                return {"opened_issue": repo, "number": recorded.get("number"), "title": fields["title"],
                        "html_url": recorded.get("html_url"), "already_opened": True, "external": True}
            proven_unsent = False
            if state == "uncertain":
                # As on the own-repo path: the
                # historical evidence rides apart
                # from this request's payer, whose
                # send the claim below records.
                hist_payer, proven = _payer_evidence(recorded)
                reconciled = _reconcile_uncertain_create(
                    gh, owner, name, repo, identity, fields["title"], recorded["at"],
                    bool(recorded.get("sending")), True,
                    recorded.get("candidate_titles") or (),
                    dispatch_payer=hist_payer, payer_proven=proven)
                if reconciled is not None:
                    return reconciled
                # No candidate and no sending marker: the
                # earlier writer died before sending, so
                # this call may claim the send below.
                proven_unsent = True
            if body.get("reconcile_only") is True:
                # As on the own-repo path: a reconciliation
                # that proved the intent-only filing
                # unsent answers not-sent only once a
                # ledger write retires the intent by
                # name, blocking a writer that claims
                # its send after the listing; anything
                # unproven stays uncertain.
                if state == "uncertain" and proven_unsent:
                    retired, rinfo = _retire_unsent_intent(repo, True, fields["title"], identity)
                    if retired == "opened":
                        return {"opened_issue": repo, "number": rinfo.get("number"), "title": fields["title"],
                                "html_url": rinfo.get("html_url"), "already_opened": True,
                                "external": True}
                    if retired != "retired":
                        return {"open_uncertain": True, "post_attempted": True,
                                "repo": repo, "external": True, "op": identity}
                elif state == "uncertain":
                    return {"open_uncertain": True,
                            "post_attempted": bool(recorded.get("sending")),
                            **({"dispatch_payer": recorded["dispatch_payer"]}
                               if isinstance(recorded.get("dispatch_payer"), str) else {}),
                            "repo": repo, "external": True, "op": identity}
                return {"open_not_sent": True, "reconcile_only": True, "repo": repo,
                        "external": True, "op": identity}
        if body.get("reconcile_only") is True:
            # As on the own-repo path, the read-only
            # check stands without an identity too:
            # with nothing to reconcile against, a
            # read-only external create sent nothing —
            # it must not fall through to spend the
            # day's external allowance and POST.
            return {"open_not_sent": True, "reconcile_only": True, "repo": repo, "external": True}
        if _deadline_passed(deadline):
            _record_deadline_refusal(repo, True, fields["title"], identity,
                                     draft_title=_string(body, "title"))
            return {"open_not_sent": True, "deadline_passed": True, "repo": repo, "external": True}
        _spend_external("issues", max_external_issues(), "GH_MAX_EXTERNAL_ISSUES_PER_DAY", external_issues_today())
        open_issues = gh.search_issues(f"repo:{repo} author:{user()} type:issue state:open", 5)
        if open_issues.get("incomplete_results"):
            # GitHub's search timed out: a zero count proves nothing.
            raise hand.Refused(f"could not tell whether Teeny has an open issue in {repo}; try again later",
                               rule="open_issue")
        if int(open_issues.get("total_count") or 0) > 0:
            raise hand.Refused(f"Teeny already has an open issue in {repo}; one at a time", rule="open_issue")
        verdict = reads.contributing(owner, name, gh)
        if verdict["forbids_ai"]:
            raise hand.Refused(
                f"{repo}'s contributing policy does not welcome AI contributions", rule="contributing", policy=verdict
            )
        if _deadline_passed(deadline):
            _record_deadline_refusal(repo, True, fields["title"], identity,
                                     draft_title=_string(body, "title"))
            return {"open_not_sent": True, "deadline_passed": True, "repo": repo, "external": True}
        # As on the own-repo path: an identified
        # create's intent rides inside the claim's
        # transaction below, so a failed claim rolls
        # both back; only an unidentified create
        # records its intent first.
        intent_rowid = None
        if identity is None:
            intent_rowid = _record_intent(repo, True, fields["title"], identity,
                                          draft_title=_string(body, "title"))
            if not intent_rowid:
                # As on the own-repo path: no intent row, no
                # POST, and the not-sent answer a caller can
                # account for instead of a sent create the
                # ledger cannot prove.
                return {"open_not_sent": True, "ledger_unavailable": True, "repo": repo, "external": True}
        if _deadline_passed(deadline):
            if identity is not None:
                _record_deadline_refusal(repo, True, fields["title"], identity,
                                     draft_title=_string(body, "title"))
                return {"open_not_sent": True, "deadline_passed": True, "repo": repo, "external": True}
            # As on the own-repo path: the intent write
            # can outlast the deadline, so the POST is
            # rechecked immediately before it is sent.
            _record("open-issue-not-sent", repo, True, None, title=fields["title"],
                    intent_rowid=intent_rowid,
                    **({"op": identity} if identity else {}))
            return {"open_not_sent": True, "deadline_passed": True, "repo": repo, "external": True}
        if identity is not None:
            # As on the own-repo path: the sending
            # marker is claimed atomically, so an
            # overlapping call with this identity
            # reconciles instead of POSTing twice.
            claim, claimed = _claim_create_send(repo, True, fields["title"], identity,
                                                draft_title=_string(body, "title"),
                                                intent_rowid=intent_rowid,
                                                reserve_allowance=True,
                                                expected_rejections=(body.get("fresh_rejections")
                                                                     if type(body.get("fresh_rejections")) is int
                                                                     else None),
                                                payer=payer)
            if claim == "opened":
                return {"opened_issue": repo, "number": claimed.get("number"), "title": fields["title"],
                        "html_url": claimed.get("html_url"), "already_opened": True, "external": True,
                        **({"preparation_retire_failed": True} if claimed.get("preparation_retire_failed") else {})}
            if claim == "uncertain":
                payer, proven = _payer_evidence(claimed)
                reconciled = _reconcile_uncertain_create(
                    gh, owner, name, repo, identity, fields["title"], claimed["at"], True, True,
                    dispatch_payer=payer, payer_proven=proven)
                if claimed.get("preparation_retire_failed"):
                    reconciled = {**reconciled, "preparation_retire_failed": True}
                return reconciled
            if claim == "stale_charge":
                # As on the own-repo path: the count
                # outran the caller's charge, nothing
                # was sent, and the proven count rides
                # back for a fresh charge.
                return {"open_not_sent": True, "stale_charge": True,
                        "rejections": claimed.get("rejections"), "repo": repo,
                        "external": True, "op": identity}
            if claim == "retired":
                # As on the own-repo path: the intent was
                # retired by a read-only reconciliation,
                # so this attempt sends nothing.
                return {"open_not_sent": True, "retired": True, "repo": repo,
                        "external": True, "op": identity}
            if claim != "send":
                # The claim's transaction rolled back
                # (its allowance reservation could not
                # be written): the intent it wrote
                # rolled back with the marker and the
                # reservation, so nothing of this
                # attempt stands and nothing was sent.
                return {"open_not_sent": True, "ledger_unavailable": True, "repo": repo, "external": True}
            if _deadline_passed(deadline):
                # As on the own-repo path: an expired
                # claim settles its own marker by name
                # and sends nothing.
                _record("open-issue-not-sent", repo, True, None, title=fields["title"],
                        intent_rowid=claimed.get("intent_rowid"), op=identity)
                return {"open_not_sent": True, "deadline_passed": True, "repo": repo, "external": True}
        send_intent_rowid = claimed.get("intent_rowid") if identity is not None else intent_rowid
        if identity is None and not _record_allowance_reservation(repo, fields["title"], identity, send_intent_rowid):
            # No reservation, no POST: a send whose
            # slot nothing accounts for could be
            # accepted and spend the day's allowance
            # twice over. The not-sent row names
            # the intent so it settles instead of
            # standing unresolved beside the refusal.
            _record("open-issue-not-sent", repo, True, None, title=fields["title"],
                    intent_rowid=intent_rowid)
            return {"open_not_sent": True, "ledger_unavailable": True, "repo": repo, "external": True}
        # With an identity, the reservation rode
        # inside the claim transaction above: a
        # reservation failure there rolled the
        # sending marker back, so reaching here
        # means the slot stands reserved.
        if _deadline_passed(deadline):
            # The reservation write can outlast the
            # deadline: the POST stays unsent, and
            # the not-sent row naming the intent
            # releases the reserved slot.
            _record("open-issue-not-sent", repo, True, None, title=fields["title"],
                    intent_rowid=send_intent_rowid,
                    **({"op": identity} if identity else {}))
            return {"open_not_sent": True, "deadline_passed": True, "repo": repo, "external": True}
        try:
            opened = gh.open_issue(owner, name, fields["title"], text)
        except Exception as exc:
            if not _confirmed_rejection(exc):
                # As on the own-repo path: an unreadable
                # answer is an uncertain outcome with its
                # own result, never a plain failure a
                # caller drops the identity on.
                return {"open_uncertain": True, "post_attempted": True, "repo": repo,
                        "external": True,
                        **({"dispatch_payer": payer} if payer is not None else {}),
                        **({"op": identity} if identity else {})}
            _record("open-issue-failed", repo, True, None, title=fields["title"],
                    intent_rowid=(claimed.get("intent_rowid") if identity is not None else intent_rowid),
                    **({"op": identity} if identity else {}),
                    **({"payer": payer} if payer is not None else {}))
            raise
        number = _valid_issue_number(opened.get("number"))
        if number is None:
            # As on the own-repo path: a success reply
            # that names no issue records no completion;
            # the intent stands and the outcome stays
            # uncertain for a retry to reconcile.
            return {"open_uncertain": True, "post_attempted": True, "repo": repo,
                    "external": True,
                    **({"dispatch_payer": payer} if payer is not None else {}),
                    **({"op": identity} if identity else {})}
        _record("open-issue", repo, True, number, url=opened.get("html_url"), title=fields["title"],
                intent_rowid=send_intent_rowid,
                **({"op": identity} if identity else {}),
                **({"payer": payer} if payer is not None else {}))
        return {"opened_issue": repo, "number": number, "title": fields["title"],
                "html_url": opened.get("html_url"), "external": True}


def create_outcome(body: Any) -> Json:
    """What the ledger proves about one earlier create, found
    by the nonce its title carried (`[oa:<nonce>]`): every
    create the hand sends first writes an
    `open-issue-intent` row under its title — no intent, no
    POST — and then ends ledgered `open-issue` (sent,
    GitHub accepted), `open-issue-failed` (sent, GitHub
    rejected) or `open-issue-not-sent` (refused unsent past
    its deadline). An intent with no completion row is
    `uncertain`: the POST may have been sent and its
    completion record lost, so the attempt stays charged.
    `no_record` — no intent and no completion — means no
    matching ledger row exists; it does not by itself
    prove the request never reached the hand, since the
    guard can refuse a create before any intent row is
    written. A caller whose create answer
    was lost reconciles its attempt against this instead of
    guessing from an empty listing, which cannot tell a
    rejected create from an unsent one."""
    body = _body(body, ("repo", "nonce"), ("title",))
    repo = body["repo"]
    split_repo(repo)
    nonce = _string(body, "nonce")
    if not (8 <= len(nonce) <= 64 and all(c in "0123456789abcdef" for c in nonce)):
        raise hand.HandError('"nonce" is the hex mark the create title carried')
    mark = f"[oa:{nonce}]"
    conn = _db()
    try:
        rows = conn.execute(
            "SELECT rowid, at, verb, ref, detail FROM gh_actions WHERE repo = ? COLLATE NOCASE AND verb IN "
            "('open-issue', 'open-issue-failed', 'open-issue-not-sent', 'open-issue-intent', "
            "'open-issue-sending') ORDER BY rowid ASC",
            (repo,),
        ).fetchall()
    finally:
        conn.close()
    # The nonce names the create either way it was
    # carried: as the `op` a caller named beside its
    # title (the tick's deferred creates do), or in
    # the title's `[oa:<nonce>]` mark. A row naming
    # its own operation answers only to that name —
    # its title may carry another create's mark — so
    # the title mark names only a row with no
    # operation of its own. The matched rows are read
    # whole through `_create_state`, never by their
    # newest row alone: a preparation row appended
    # after a completion does not hide it, and a
    # peer's deadline refusal does not settle a
    # sending marker it never owned.
    # A caller that names its title asks about that
    # create alone: one identity under two titles is
    # two creates in the ledger, and an answer read
    # across both could hand one create the other's
    # issue. Without a title the identity answers as
    # it always did.
    wanted_title = body.get("title") if isinstance(body.get("title"), str) else None
    hits: list[Json] = []
    for rowid, at, verb, ref, detail in rows:
        try:
            named = json.loads(detail or "{}")
        except ValueError:
            continue
        if named.get("op") is not None:
            hit = named.get("op") == nonce
        else:
            hit = mark in (named.get("title") or "")
        if hit:
            hits.append({"rowid": int(rowid), "at": float(at), "verb": verb,
                         "ref": ref, "detail": named})
    if wanted_title is None:
        matched = hits
    else:
        # The title a caller names is the words it
        # sent: the raw draft. The intent rows bind
        # that draft to the admitted title the hand
        # published, so resolve the binding before
        # filtering — filtering by the draft alone
        # would answer no_record for a landed
        # create. The binding answers only when it
        # identifies exactly one admitted create
        # among this identity's rows; a draft bound
        # to two admitted titles identifies no
        # single create, and with intent rows on
        # the ledger the answer is uncertain,
        # never no_record.
        admitted_titles = {
            row["detail"]["title"] for row in hits
            if row["verb"] == "open-issue-intent"
            and isinstance(row["detail"].get("title"), str)
            and (row["detail"]["draft_title"]
                 if isinstance(row["detail"].get("draft_title"), str)
                 else row["detail"]["title"]) == wanted_title}
        if len(admitted_titles) > 1:
            return {"repo": repo, "outcome": "uncertain",
                    "rejections": sum(1 for row in hits
                                      if row["verb"] == "open-issue-failed")}
        effective_title = admitted_titles.pop() if len(admitted_titles) == 1 else wanted_title
        matched = [row for row in hits if row["detail"].get("title") == effective_title]
        if hits and not matched:
            # Rows stand for this identity,
            # but the named title is neither
            # a recorded draft nor an
            # admitted title, so no single
            # create is identified. Answering
            # no_record would claim zero
            # proven rejections and lose the
            # paid rejection binding a retry
            # must ride; with rows standing
            # the answer is uncertain, and
            # the identity's rejection count
            # rides along.
            return {"repo": repo, "outcome": "uncertain",
                    "rejections": sum(1 for row in hits
                                      if row["verb"] == "open-issue-failed")}
    state, info = _create_state(matched)
    if state == "opened":
        # The landed create's own title rides along, so
        # a caller replaying the identity for revised
        # words can tell its answer names a different
        # issue than the one it asked for.
        # The title rides from the same completion row
        # that supplied the number: an older completion
        # without a usable number may carry different
        # words, and pairing its title with the later
        # row's number would refuse an exact replay.
        return {"repo": repo, "outcome": "opened", "number": info.get("number"),
                "html_url": info.get("html_url"), "title": info.get("title"),
                **({"dispatch_payer": info["dispatch_payer"]}
                   if isinstance(info.get("dispatch_payer"), str) else {})}
    if state in ("failed", "not_sent", "uncertain"):
        # The rejection count names which rejection
        # stands: a caller that charged a fresh
        # admission to replace one rejection can tell
        # that same rejection (its charge still pays
        # for the next send) from a newer one (the
        # send that charge paid for was itself
        # rejected, so another fresh charge is owed).
        # The create's admitted title rides these
        # answers too: a broker scoping a
        # title-less lookup to the ask families
        # its grant names judges the create by
        # the title its intents recorded, whatever
        # state it settled in.
        create_title = next(
            (row["detail"]["title"] for row in matched
             if row["verb"] == "open-issue-intent"
             and isinstance(row["detail"].get("title"), str)),
            next((row["detail"]["title"] for row in matched
                  if isinstance(row["detail"].get("title"), str)), None))
        return {"repo": repo, "outcome": state,
                **({"title": create_title} if create_title else {}),
                **({"dispatch_payer": info["dispatch_payer"]}
                   if isinstance(info.get("dispatch_payer"), str) else {}),
                "rejections": sum(1 for row in matched if row["verb"] == "open-issue-failed")}
    return {"repo": repo, "outcome": "no_record"}


def _reopen_closure_verdict(gh: GitHubApi, owner: str, name: str, number: int,
                            authorizing_closed_at: Any, reopen_stamp: Any) -> str:
    """Which closure a just-landed reopen PATCH reversed, read
    from the issue's event sequence: "ours" when the reopen
    event at REOPEN_STAMP (the PATCH reply's own update stamp)
    reversed the closure AUTHORIZING_CLOSED_AT names and no
    later close stands over it; "replaced" when that reopen
    reversed a different closure — an operator reopened and
    reclosed between the binding read and the PATCH, so the
    PATCH opened the operator's closure, not this verb's;
    "superseded" when the reopen reversed this verb's closure
    but a later close stands over it, so an operator owns the
    state now; "unproven" when the sequence cannot be read
    whole or names no such reopen. GitHub's PATCH is
    unconditional, so the binding read before it cannot
    serialize an independent edit; the events after it are
    the witness that separates the interleavings."""
    def _epoch(stamp: Any) -> float | None:
        if not isinstance(stamp, str):
            return None
        try:
            parsed = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        except ValueError:
            return None
        return parsed.timestamp() if parsed.tzinfo is not None else None

    authorizing = _epoch(authorizing_closed_at)
    reopened_at = _epoch(reopen_stamp)
    if authorizing is None or reopened_at is None:
        return "unproven"
    sequence: list[tuple[float, str]] = []
    complete = False
    for page in range(1, 101):
        try:
            batch = gh.call("GET", f"/repos/{owner}/{name}/issues/{number}/events",
                            query=(("per_page", "100"), ("page", str(page))))
        except Exception:  # noqa: BLE001 - unproven stays an answer, never a guess
            return "unproven"
        if not isinstance(batch, list):
            return "unproven"
        for event in batch:
            if not isinstance(event, dict):
                continue
            kind = event.get("event")
            if kind not in ("closed", "reopened"):
                continue
            at = _epoch(event.get("created_at"))
            if at is None:
                return "unproven"
            sequence.append((at, kind))
        if len(batch) < 100:
            complete = True
            break
    if not complete or not sequence:
        return "unproven"
    candidates = [idx for idx, (at, kind) in enumerate(sequence)
                  if kind == "reopened" and abs(at - reopened_at) <= 1]
    if len(candidates) != 1:
        # No reopen at the PATCH stamp names
        # nothing; two or more within the same
        # second cannot be told apart by the stamp
        # alone — the last of them can be an
        # operator's reopen after their own close
        # at the stamp's second, and choosing it
        # would call the operator's reopen
        # "replaced" and close their issue. An
        # ambiguous match is unproven, never a
        # guess; exactly one matching reopen
        # still decides below.
        return "unproven"
    ours = candidates[0]
    preceding = None
    for idx in range(ours - 1, -1, -1):
        if sequence[idx][1] == "closed":
            preceding = sequence[idx][0]
            break
    if preceding is None:
        return "unproven"
    if abs(preceding - authorizing) > 1:
        return "replaced"
    if any(kind == "closed" for _at, kind in sequence[ours + 1:]):
        return "superseded"
    return "ours"


def close_issue(body: Any, gh: GitHubApi | None = None, *, judge: bool = True) -> Json:
    """`judge=False` as in `open_issue`. `survivor` (optional)
    names another issue that must still be open for this close
    to go ahead — a duplicate closing in favour of the ask
    that stands. The survivor is read back before the close,
    again after it, and again after the comment: the comment
    is posted only once the close has landed with the survivor
    still open, so no comment ever points at a survivor that
    was already closed when it was written. A survivor that
    closes in the remaining gaps — after a read but before
    the close or the comment completes — is caught by the
    next read, and the close is undone: the issue reopens
    with a comment saying the survivor closed and this ask
    stands again, and the answer says `survivor_closed` with
    `reopened`. The undo is this verb's alone to make: it
    reopens only a close it verified as its own — the target
    read open immediately before the close and the close
    confirmed closed after it — so an issue a person closed
    themselves is never reopened on the strength of a close
    request GitHub accepted against an already-closed target.
    A survivor that cannot be confirmed open after the close
    — closed, or its read failed — undoes the close the same
    way, and a comment that fails after the close does not
    skip that check: its failure rides along as
    `comment_failed` beside the confirmed issue state. The
    reopen itself is confirmed before it is reported: the
    answer says `reopened` only when GitHub's reply (or a
    read-back) shows the issue open again, and the
    explanatory note is screened before the reopen is sent,
    never after. When even the reopen fails the answer says
    so (`reopen_failed`), and the caller re-lists rather than
    trusting either issue to stand. The undo reverses only
    this verb's own close: the target is read again before
    reopening and its close timestamps must still be the
    ones this close produced, so a newer closure a person
    made in between answers `undo_unconfirmed` instead of
    being reopened — GitHub's PATCH is unconditional, so
    the reopen is verified against the issue's event
    sequence after it lands: a reopen that reversed a
    closure replaced between the binding read and the
    PATCH is closed back and handed off, never reported
    as the repair. A close whose reply or confirmation
    read is lost is reconciled against both issues and
    answered `close_unconfirmed`, never reopened on its
    closed state alone. `expect_title_prefix` and
    `expect_creator` name the classification the caller
    selected the pair under; both issues must still match
    it at close time, or the answer is
    `classification_changed` and nothing closes. With
    `reopen_owed`, a caller that checkpointed its close
    target and survivor before an earlier call whose answer
    was lost recovers here: nothing closes, and the target
    reopens only when the survivor no longer stands as the
    same ask and the target's close is the caller's own —
    closed by the hand's authenticated identity (never the
    caller-selected expected creator) inside the checkpoint
    window (`close_not_before`..`close_not_after`) and
    attributed by the write-ahead close-intent row the
    original close recorded immediately before its PATCH:
    the window alone would also accept a successor closure
    another same-identity writer stamped inside it, so the
    closure must fall within the clock skew of that row's
    time, and a survivor close whose intent row cannot be
    written is refused `close_not_sent` unsent. A close
    the read proves can never be the caller's to undo (a
    different login's close, one outside the window, a
    retitled target, no checkpointed window, a target
    confirmed deleted) answers `recovery_terminal` with
    its `terminal_reason`, so the caller can retire the
    obligation instead of retrying a refusal forever; a
    close the read cannot attribute stays a retryable
    `undo_unconfirmed`. Attribution also needs the
    dispatch row the original close recorded after its
    PATCH: a sending row alone proves only possible
    dispatch, so a close with no dispatch row, and a
    complete history whose fixed stamps can never
    attribute the standing closure, answer
    `recovery_terminal` with `restore_owed` — the caller
    retires the pair and restores its standing ask by
    replacement, never by reopening an unattributed
    closure. The window bounds the original
    close too: a close carrying one is refused
    `close_not_sent` when its deadline has passed before
    the PATCH, so a close queued past its window never
    lands as a close recovery would disown. On the
    comment-first path the deadline can trip after the
    comment has posted; the answer then carries
    `comment_posted` with the comment's id and url, so
    the caller knows the comment is already public and
    never posts it twice, while the PATCH stays unsent.
    The posted comment is also ledgered under the
    close's key (repository, issue, and the comment's
    exact words), so a retry of the same close after
    its PATCH failed skips the comment and retries
    only the PATCH. A rehearsal
    asks GitHub nothing and cannot tell, as with every
    read a rehearsal skips."""
    body = _body(body, ("repo", "number"),
                 ("comment", "survivor", "expect_title_prefix", "expect_creator", "reopen_owed",
                  "close_not_before", "close_not_after", "recovery_owner", "recovery_nonce",
                  "witness_title", "witness_closed_at",
                  "reopen_witness_title", "reopen_witness_updated_at"))
    owner, name, repo = _own_repo(body["repo"], "closes issues")
    number = _number(body, "number")
    survivor = _number(body, "survivor") if "survivor" in body else None
    if survivor == number:
        raise hand.HandError('"survivor" must name a different issue than "number"')
    expect_prefix = _string(body, "expect_title_prefix") if "expect_title_prefix" in body else None
    expect_creator = _string(body, "expect_creator") if "expect_creator" in body else None
    if "reopen_owed" in body and not isinstance(body["reopen_owed"], bool):
        raise hand.HandError('"reopen_owed" must be true or false')
    reopen_owed = body.get("reopen_owed") is True
    close_not_before = _string(body, "close_not_before") if "close_not_before" in body else None
    close_not_after = _string(body, "close_not_after") if "close_not_after" in body else None
    # The close PATCH's own witness (its reply's title and
    # the closure's stamp), persisted by the caller beside
    # its checkpoint: recovery may attribute a retitled
    # target's closure to this send only when the standing
    # closure still matches it exactly, beside the closer,
    # window, and intent checks below.
    witness_title = _string(body, "witness_title") if "witness_title" in body else None
    witness_closed_at = _string(body, "witness_closed_at") if "witness_closed_at" in body else None
    # The reopen PATCH's own witness, persisted by the
    # caller when an undo reopened the target but its
    # compensating close could not be attributed: the
    # reply's title and update stamp name the open
    # state that reopen made, so recovery can hand
    # that state to an operator instead of retiring
    # the pair over it.
    reopen_witness_title = (_string(body, "reopen_witness_title")
                            if "reopen_witness_title" in body else None)
    reopen_witness_updated_at = (_string(body, "reopen_witness_updated_at")
                                 if "reopen_witness_updated_at" in body else None)

    def _stamp(value: str, key: str) -> datetime:
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            raise hand.HandError(f'"{key}" is a UTC time like 2026-12-16T12:00:00Z') from None
        if parsed.tzinfo is None:
            raise hand.HandError(f'"{key}" is a UTC time like 2026-12-16T12:00:00Z')
        return parsed

    close_floor = _stamp(close_not_before, "close_not_before") if close_not_before is not None else None
    close_ceiling = _stamp(close_not_after, "close_not_after") if close_not_after is not None else None
    if close_ceiling is not None and close_floor is None:
        raise hand.HandError('"close_not_after" needs "close_not_before"')
    if close_ceiling is not None and close_floor is not None and close_ceiling < close_floor:
        raise hand.HandError('"close_not_after" is not before "close_not_before"')
    if reopen_owed and survivor is None:
        raise hand.HandError('"reopen_owed" needs a "survivor" to check the close against')
    if reopen_owed and (expect_prefix is None or expect_creator is None):
        # Recovery reopens, so it is bound to the classification
        # the pair was selected under: without both fields a
        # caller could reopen any issue its token can mutate by
        # asserting a recovery the hand cannot tie to an
        # outage-asks close.
        raise hand.HandError('"reopen_owed" needs "expect_title_prefix" and "expect_creator"')
    recovery_owner = _string(body, "recovery_owner") if "recovery_owner" in body else None
    if recovery_owner is not None and not recovery_owner.strip():
        raise hand.HandError('"recovery_owner" names the job entitled to undo this close')
    if reopen_owed and recovery_owner is None:
        # Recovery is bound to the job the close-intent
        # row recorded as its owner: a recovery that
        # names no owner cannot be checked against that
        # record, so it is refused before anything is
        # read or reopened.
        raise hand.HandError('"reopen_owed" needs "recovery_owner", the job that checkpointed the close')
    if survivor is not None and close_floor is not None and not reopen_owed and recovery_owner is None:
        # A checkpointed survivor close is a recoverable
        # close: its intent row must record who may undo
        # it, or recovery would later be asked to trust
        # a window any caller can present.
        raise hand.HandError('a checkpointed survivor close needs "recovery_owner", '
                             'the job entitled to undo it')
    recovery_nonce = _string(body, "recovery_nonce") if "recovery_nonce" in body else None
    if recovery_nonce is not None and not re.fullmatch(r"[0-9a-f]{8,64}", recovery_nonce):
        raise hand.HandError('"recovery_nonce" is the hex mark the checkpoint recorded')
    if survivor is not None and close_floor is not None and not reopen_owed and recovery_nonce is None:
        # The owner label alone is asserted by whoever
        # presents it, so entitlement is bound to a
        # nonce the closing job generated and
        # checkpointed in its own state before this
        # call: the intent row records only its hash,
        # and recovery must present the nonce itself.
        # A caller that merely knows the owner's name
        # — every broker caller shares one bearer —
        # cannot undo a close whose checkpoint it
        # does not hold.
        raise hand.HandError('a checkpointed survivor close needs "recovery_nonce", '
                             'the hex mark its checkpoint recorded')
    if survivor is not None and not reopen_owed and close_floor is None:
        # A survivor close carries a conditional reopen:
        # if the survivor stops standing mid-close, this
        # verb reopens the target. That undo is a
        # recovery-shaped effect, so the close must be
        # checkpointed like one — a window its recovery
        # is entitled to undo, beside the owner and
        # nonce the checks above then require — never
        # a bare survivor name any caller can present
        # against any own-repository pair.
        raise hand.HandError('a survivor close needs "close_not_before", '
                             'the checkpoint window its undo is entitled to')
    if survivor is not None and not reopen_owed and (expect_prefix is None or expect_creator is None):
        # The pair must be bound to the classification
        # it was selected under: without both fields
        # the conditional reopen could land on any
        # own-repository issues a caller names, with
        # no ask-family boundary for the hand to
        # verify at close time.
        raise hand.HandError('a survivor close needs "expect_title_prefix" and "expect_creator", '
                             'the classification the pair was selected under')
    text = None
    if "comment" in body:
        text = guarded({"body": _string(body, "comment")}, "comment", {"repo": repo, "number": number}, judge)["body"]
    if hand.dry_run():
        return {"dry_run": True, "would_close_issue": repo, "number": number, "comment": text,
                **({"survivor": survivor} if survivor is not None else {}),
                **({"reopen_owed": True} if reopen_owed else {})}
    gh = gh or GitHubApi.from_settings()

    def _close_deadline_passed() -> bool:
        # The checkpoint window is also this close's
        # execution deadline, on every original-close path:
        # a close queued behind the broker's lock (or behind
        # its own comment) past its window must not land
        # late. Compared as a difference, as in recovery,
        # so a floor at the datetime limits cannot overflow
        # the check. Recovery (`reopen_owed`) never calls
        # this: its window is past by design.
        if close_floor is None:
            return False
        sent_seconds = (datetime.fromtimestamp(hand.now(), timezone.utc)
                        - close_floor).total_seconds()
        window_seconds = ((close_ceiling - close_floor).total_seconds()
                          if close_ceiling is not None else 15 * 60)
        return sent_seconds > window_seconds

    def _close_deadline_epoch() -> float | None:
        # The same window as an epoch instant, for the
        # sending row to carry: recovery compares the
        # row's post-write time against the deadline
        # the attempt actually faced.
        if close_floor is None:
            return None
        window_seconds = ((close_ceiling - close_floor).total_seconds()
                          if close_ceiling is not None else 15 * 60)
        return close_floor.timestamp() + window_seconds

    ordinary_readback_confirmed = False
    if survivor is None:
        # The comment posts before the PATCH, so a PATCH
        # that fails leaves the comment public and the
        # close owed: the comment's ledger row carries
        # this close's key, and a retry that finds it
        # skips the comment and retries only the PATCH
        # instead of posting the words twice.
        comment_key = _close_comment_key(repo, number, text) if text is not None else None
        progress = _close_comment_progress(repo, number, comment_key, text) if comment_key else None
        if _close_deadline_passed():
            return {"close_not_sent": True, "deadline_passed": True, "number": number,
                    **({"comment_posted": True, "comment_id": progress["id"],
                        "comment_url": progress["url"]} if progress is not None else {})}
        if text is not None and progress is None:
            made = gh.comment(owner, name, number, text)
            _record("comment", repo, False, made.get("id"), number=number, url=made.get("html_url"),
                    close_key=comment_key)
            progress = {"id": made.get("id"), "url": made.get("html_url")}
        if _close_deadline_passed():
            # The comment is already public when the deadline
            # trips here: say so, with its id and url, so the
            # caller never posts it twice. The close PATCH
            # itself stays unsent.
            return {"close_not_sent": True, "deadline_passed": True, "number": number,
                    **({"comment_posted": True, "comment_id": progress["id"],
                        "comment_url": progress["url"]} if progress is not None else {})}
        closed = gh.close_issue(owner, name, number)
        # Only the PATCH reply's own closed state
        # makes its title a witness: a read-back
        # that confirms the closure later proves
        # the issue stands closed, never that the
        # PATCH reply's title stood at the close.
        patch_confirmed = closed.get("state") == "closed"
        if closed.get("state") != "closed":
            # An empty or otherwise unconfirming
            # success reply proves no closure: the
            # close counts only when the PATCH reply
            # itself says closed, or a separate
            # read-back does. The read-back stays
            # apart from the reply — its title is a
            # later read's, never the PATCH witness
            # a caller may persist — so the reply's
            # own fields (empty ones included) are
            # what the answer carries. An
            # unconfirmed close records no
            # completion, and the comment progress
            # above stands for the retry.
            try:
                back = gh.issue(owner, name, number)
            except Exception:  # noqa: BLE001 - unconfirmed is an answer the caller acts on
                back = None
            if back is not None and back.get("state") == "closed":
                ordinary_readback_confirmed = True
                closed = {**closed, "html_url": closed.get("html_url") or back.get("html_url")}
            else:
                return {"close_unconfirmed": True, "number": number,
                        **({"comment_posted": True, "comment_id": progress["id"],
                            "comment_url": progress["url"]} if progress is not None else {})}
    else:
        def _forget_issues() -> None:
            # Best-effort: a confirmed state change must not
            # leave an ordinary listing serving the old state
            # for the rest of its TTL, and a cache error must
            # never replace the confirmed answer.
            try:
                cache.forget("issues", f"{owner.lower()}/{name.lower()}")
            except Exception:  # noqa: BLE001 - the state change stands either way
                pass

        def _classified(issue: Json | None) -> bool:
            """Whether an issue still matches the classification
            the caller selected it under, when the caller named
            one: the title prefix and creator its search used.
            Openness alone is not that classification — an
            issue retitled since the caller's listing is a
            different ask, and closing it (or pointing at it)
            would act on a stale selection."""
            if issue is None:
                return False
            if expect_prefix is not None:
                title = issue.get("title")
                if not isinstance(title, str) or not title.startswith(expect_prefix):
                    return False
            if expect_creator is not None:
                user = issue.get("user")
                if not isinstance(user, str) or user.lower() != expect_creator.lower():
                    return False
            return True

        def survivor_read() -> tuple[bool | None, bool]:
            """(standing, classified): standing True open, False
            closed or gone, None unreadable — after the close,
            "cannot tell" must undo it just as "closed" does,
            so the two are kept apart here."""
            try:
                got = gh.issue(owner, name, survivor)
            except Exception:  # noqa: BLE001 - unreadable is an answer the caller acts on, below
                return None, False
            if got is None:
                return False, False
            return got.get("state") == "open", _classified(got)

        def _repo_answers() -> bool:
            # A 404 for an issue reads as "gone" only
            # when the repository itself answers:
            # GitHub also answers 404 for a repository
            # the token cannot see, and that absence
            # proves nothing (the same check recovery
            # applies before treating a target as
            # absent).
            try:
                return gh.repo(owner, name) is not None
            except Exception:  # noqa: BLE001 - unverified access proves no absence
                return False

        def undo_close(unconfirmed: bool = False, close_mark: str | None = None,
                       prior_comment_failed: bool = False,
                       classification_changed: bool = False,
                       witness_title: str | None = None) -> Json:
            # The survivor closed (or could not be confirmed
            # open, or no longer reads as the same ask) after a
            # read said it stood: this issue is the ask that
            # stands now, so the close is undone and the thread
            # says why. The note is screened before the reopen
            # is sent; a note the guard will not pass never
            # blocks the reopen itself, it only goes unsaid.
            # The undo reverses only the close this verb
            # performed: before reopening, the target is read
            # again and its close timestamps must still be the
            # ones this verb's close produced — a target a
            # person reopened and closed again in between is a
            # newer closure, and reopening it would override
            # that decision, so the undo answers unconfirmed
            # instead. GitHub's issue PATCH has no conditional
            # form, so one call of race remains between that
            # read and the reopen; the timestamps narrow it to
            # that call and catch every slower interleaving.
            # A witness undo reverses this verb's own close
            # of a repurposed issue: the survivor's standing
            # is not its ground, so the base names the
            # classification change instead of a survivor
            # loss, and the target stands as selected when
            # it still carries the witness title exactly.
            # One shared budget bounds every
            # corrective PATCH this undo sends —
            # the corrective reopen, the
            # compensation closes and reopens,
            # the restore ladder's closes, the
            # retitle compensation's reopen and
            # restore, and each repair rung's
            # reopen and close. Without it, a
            # maintainer racing every rung
            # re-enters the compensation helper
            # from each restore close its reply
            # retitles, and the corrective
            # mutations multiply rung over rung
            # instead of stopping at a fixed
            # bound. A rung whose budget is
            # spent refuses its PATCH and hands
            # its witness off unconfirmed,
            # exactly as an unconfirmed PATCH
            # does.
            corrections_left = [12]

            def _spend_correction() -> bool:
                if corrections_left[0] <= 0:
                    return False
                corrections_left[0] -= 1
                return True

            def _stands_as_selected(issue: Json) -> bool:
                if witness_title is not None:
                    # A witness undo stands on the exact
                    # repurposed title alone: a target an
                    # operator restored to the ask's title
                    # is no longer the closure the witness
                    # names, and reopening it beside its
                    # standing survivor would restore a
                    # pair the witness never authorized.
                    # The pair is reassessed without the
                    # witness instead.
                    return issue.get("title") == witness_title
                return _classified(issue)

            if witness_title is not None:
                base: Json = {"number": number, "survivor": survivor,
                              "classification_changed": True}
            else:
                base = {"survivor_closed": True, "number": number, "survivor": survivor}
            if unconfirmed:
                base["survivor_unconfirmed"] = True
            if classification_changed:
                base["classification_changed"] = True
            if prior_comment_failed:
                base["duplicate_comment_failed"] = True
            if witness_title is not None:
                why = "it was retitled before this duplicate close landed"
            elif classification_changed:
                why = f"#{survivor} no longer reads as the same ask"
            elif unconfirmed:
                why = f"could not confirm that #{survivor} was still open"
            else:
                why = (f"#{survivor} was closed while this duplicate was being "
                       f"closed in its favour")
            try:
                note = guarded({"body": (f"Reopening this ask: {why}, so this "
                                         f"issue is the open ask again.")},
                               "comment", {"repo": repo, "number": number}, judge)["body"]
            except Exception:  # noqa: BLE001 - reported below as comment_failed; the reopen still runs
                note = None

            def finish(out: Json) -> Json:
                # The restored subject is rechecked
                # first, whether or not a note can
                # be posted: an operator's
                # repurposing after the restoration
                # never receives an account of a
                # reopen that was not its own, and
                # a note that screening refused
                # must not skip the verification
                # that decides whether the target
                # still stands open as selected.
                read_failed = False
                try:
                    restored = gh.issue(owner, name, number)
                except Exception:  # noqa: BLE001 - unverified subject: the note goes unsaid
                    restored = None
                    read_failed = True
                if restored is None or restored.get("state") != "open" \
                        or not _stands_as_selected(restored):
                    out["comment_failed"] = True
                    out["comment_skipped_subject_changed"] = True
                    if read_failed:
                        # The read itself failed: it
                        # contradicts nothing, so the
                        # confirmed reopen stands and
                        # only the later state is
                        # reported, as unknown.
                        out["target_state"] = "unknown"
                        return out
                    # The later read contradicts the
                    # restoration — an operator
                    # closed or retitled the target
                    # after the reopen. The reopen
                    # stays as evidence the PATCH
                    # happened, but no confirmed
                    # restoration is reported: the
                    # final state rides separately
                    # and the undo is unconfirmed, so
                    # the caller reassesses the pair
                    # instead of adopting a target
                    # that no longer stands open as
                    # selected, and never reverses
                    # the operator's close itself.
                    out["undo_unconfirmed"] = True
                    out.pop("target_open", None)
                    if restored is None:
                        out["target_state"] = "absent"
                    elif restored.get("state") != "open":
                        out["target_state"] = restored.get("state")
                    else:
                        out["target_state"] = "open"
                        out["classification_changed"] = True
                    return out
                if note is None:
                    out["comment_failed"] = True
                    return out
                try:
                    made = gh.comment(owner, name, number, note)
                except Exception:  # noqa: BLE001 - the reopen is confirmed either way; say the note failed
                    out["comment_failed"] = True
                    return out
                _record("comment", repo, False, made.get("id"), number=number, url=made.get("html_url"))
                return out

            authorizing_closed_at: Any = None
            if close_mark is not None:
                try:
                    standing_now = gh.issue(owner, name, number)
                except Exception:  # noqa: BLE001 - cannot attribute the closure; do not reopen on a guess
                    return {**base, "reopen_failed": True, "undo_unconfirmed": True}
                if standing_now is not None:
                    authorizing_closed_at = standing_now.get("closed_at")
                if standing_now is not None and standing_now.get("state") == "open":
                    if not _stands_as_selected(standing_now):
                        # Open again, but retitled out of the
                        # classification this close was made
                        # under: it is not the ask standing
                        # again, and claiming a reopen would
                        # name a different issue as the ask.
                        return {**base, "reopen_failed": True, "undo_unconfirmed": True}
                    if witness_title is not None and not _classified(standing_now):
                        # Open again under the witness title:
                        # the repurposed issue stands open, but
                        # it is not this lane's ask restored —
                        # an operator settles what it is now,
                        # so the pair hands off instead of
                        # retiring as recovered.
                        return {**base, "undo_unconfirmed": True, "operator_handoff": True,
                                "target_state": "open"}
                    _forget_issues()
                    # Standing again, but not by this verb's
                    # hand: `already_open` says so without
                    # claiming the reopen.
                    return finish({**base, "already_open": True, "target_open": True})
                mark_now = None
                closed_now = None
                if standing_now is not None:
                    mark_now = standing_now.get("updated_at") or standing_now.get("closed_at")
                    closed_now = standing_now.get("closed_at")
                if (standing_now is None or standing_now.get("state") != "closed"
                        or (mark_now != close_mark and closed_now != close_mark)):
                    return {**base, "reopen_failed": True, "undo_unconfirmed": True}
                if not _stands_as_selected(standing_now):
                    # The close timestamps still name this verb's
                    # close, but the issue no longer reads as the
                    # ask that close was made under (a retitle
                    # since): reopening would restore a different
                    # ask than the one selected, so the undo is
                    # unconfirmed. Unrelated updates that keep the
                    # classification do not block recovery. A
                    # witness undo stands on the exact witness
                    # title instead: that title is the repurposed
                    # issue this close hit, and reopening it is
                    # the compensation, not a restoration of the
                    # selected ask.
                    return {**base, "reopen_failed": True, "undo_unconfirmed": True}
            # Bind the reopen to the closure it reverses
            # at the last moment before the PATCH: the
            # target is read again and must still stand
            # closed under the classification, closed by
            # the same closure the authorizing read
            # named. A retitle or a person's reopen and
            # reclose since that read makes this a
            # different closure than the one this verb
            # made, and reopening it would override that
            # decision, so the undo answers unconfirmed
            # and sends nothing. An unrelated edit that
            # keeps the classification and the closure
            # does not block recovery.
            try:
                pre = gh.issue(owner, name, number)
            except Exception:  # noqa: BLE001 - cannot attribute the closure; do not reopen on a guess
                return {**base, "reopen_failed": True, "undo_unconfirmed": True}
            if pre is None:
                return {**base, "reopen_failed": True, "undo_unconfirmed": True}
            if pre.get("state") == "open":
                if not _stands_as_selected(pre):
                    return {**base, "reopen_failed": True, "undo_unconfirmed": True}
                if witness_title is not None and not _classified(pre):
                    return {**base, "undo_unconfirmed": True, "operator_handoff": True,
                                "target_state": "open"}
                _forget_issues()
                return finish({**base, "already_open": True, "target_open": True})
            if pre.get("state") != "closed" or not _stands_as_selected(pre):
                return {**base, "reopen_failed": True, "undo_unconfirmed": True}
            if (authorizing_closed_at is not None
                    and pre.get("closed_at") != authorizing_closed_at):
                return {**base, "reopen_failed": True, "undo_unconfirmed": True}
            budget_spent_3593 = _spend_correction()
            try:
                reply = (gh.reopen_issue(owner, name, number) if budget_spent_3593 else None)
            except Exception:  # noqa: BLE001 - reported, never hidden: the caller re-lists
                return {**base, "reopen_failed": True}
            if not budget_spent_3593:
                return {**base, "reopen_failed": True, "undo_unconfirmed": True,
                        "correction_budget_exhausted": True}
            # Only the PATCH reply itself can witness
            # the reopen for compensation below: a
            # confirmation GET read after the PATCH
            # cannot date a retitle to before it, so
            # the GET confirms the open state and
            # nothing more. A reply that does not
            # itself confirm the open state leaves
            # the witness empty, and the fresh-read
            # branch below answers unconfirmed.
            patched = reply if isinstance(reply, dict) and reply.get("state") == "open" else {}
            confirmed_by_read: Json | None = None
            if not patched:
                # The reply does not confirm the reopen:
                # read the issue back before claiming it.
                # That confirmation read is evidence of
                # its own, kept apart from the PATCH
                # witness below: it cannot date a
                # retitle to before the PATCH, so it
                # never authorizes a compensating close
                # — but what it showed about the
                # classification stands even when a
                # later read fails, and must not be
                # discarded into an ordinary success.
                try:
                    standing = gh.issue(owner, name, number)
                except Exception:  # noqa: BLE001 - reported, never hidden: the caller re-lists
                    return {**base, "reopen_failed": True}
                if standing is None or standing.get("state") != "open":
                    return {**base, "reopen_failed": True}
                confirmed_by_read = standing
            # The reopen stands confirmed by the reply
            # or the readback above: ordinary listings
            # cached while the issue stood closed are
            # stale from this moment, whatever the
            # classification checks below decide, so
            # they are invalidated now rather than on
            # only the paths that return success. A
            # compensating close confirmed below
            # invalidates again for its own change.
            _forget_issues()
            _record("reopen-issue", repo, False, number,
                    url=(patched or confirmed_by_read or {}).get("html_url"))
            # GitHub's PATCH is unconditional, so the
            # binding read above cannot serialize an
            # independent edit: a retitle out of the
            # granted family can still land between
            # that read and the PATCH. The PATCH reply
            # is the witness that separates the two
            # interleavings. A reply whose own readable
            # title is already out of the family proves
            # the retitle landed before the PATCH
            # answered, so this reopen restored an ask
            # it was never authorized to restore and
            # the compensation below closes it back. A
            # reply that confirms the reopen under the
            # classification proves the reopen was
            # valid when it landed: a retitle a later
            # read shows is an operator's decision
            # after a valid reopen, and reversing it
            # would overwrite that decision, so the
            # undo answers unconfirmed and closes
            # nothing. A reply with no readable title
            # proves neither, and no fresh read can
            # date a retitle to the reopen for it: an
            # operator's retitle after the PATCH can
            # carry the very update stamp the reply
            # carries, so an equal stamp orders
            # nothing. Without the reply's own title
            # as witness, a fresh read showing the
            # issue out of the family proves neither
            # interleaving, so the undo answers
            # unconfirmed and closes nothing. A fresh
            # read still showing the closure is a
            # stale view of the moment before the
            # PATCH, never evidence against the
            # confirmed reply.
            def _out_of_family(issue: Json) -> bool:
                # Proven out of the classification, as
                # opposed to merely unproven in it: a
                # readable title outside the prefix, or
                # a readable creator other than the one
                # selected. A witness that cannot be
                # read proves no retitle.
                title = issue.get("title")
                if not isinstance(title, str):
                    return False
                if expect_prefix is not None and not title.startswith(expect_prefix):
                    return True
                if expect_creator is not None:
                    user = issue.get("user")
                    if isinstance(user, str) and user.lower() != expect_creator.lower():
                        return True
                return False

            if witness_title is not None:
                # A witness undo reopened the repurposed
                # issue under the title the witness
                # authorized: the PATCH reply (or the
                # readback that confirmed it) carrying
                # that title is the expected outcome,
                # never evidence the reopen was invalid,
                # so no compensating close follows — the
                # issue stands open as what it now is and
                # the pair hands off to an operator.
                seen = patched if patched.get("title") == witness_title else confirmed_by_read
                if seen is not None and seen.get("title") == witness_title:
                    return {**base, "reopened": True, "undo_unconfirmed": True,
                            "operator_handoff": True, "target_state": "open"}
                # The reopen landed, but nothing that
                # confirmed it carries the witness title:
                # the reply shows another title (the
                # ask's own, restored between the binding
                # read and the PATCH, or a second
                # repurposing), or no confirming read
                # could name the title at all. The
                # witness authorized reopening the
                # repurposed issue under its own title,
                # so this outcome is not the confirmed
                # restoration the ordinary success below
                # claims — the caller would clear the
                # pair and adopt the target beside its
                # survivor. The undo stays unconfirmed
                # with the classification change named,
                # and no compensating close follows a
                # witness undo.
                return {**base, "reopened": True, "undo_unconfirmed": True,
                        "classification_changed": True}
            witness = None
            if _out_of_family(patched):
                witness = patched
            elif isinstance(patched.get("title"), str) and _classified(patched):
                try:
                    fresh = gh.issue(owner, name, number)
                except Exception:  # noqa: BLE001 - the confirmed reply still speaks
                    fresh = None
                if (fresh is not None and fresh.get("state") == "open"
                        and _out_of_family(fresh)):
                    return {**base, "reopened": True, "undo_unconfirmed": True,
                            "classification_changed": True}
            else:
                if confirmed_by_read is not None and _out_of_family(confirmed_by_read):
                    # The confirmation read already
                    # showed the issue out of the
                    # family: the reopen stands, the
                    # undo stays unconfirmed, and no
                    # compensating close is sent — the
                    # read cannot date the retitle to
                    # before the PATCH. A later read
                    # failing (or never running) must
                    # not turn that known evidence back
                    # into an ordinary success claiming
                    # this issue is the open ask.
                    return {**base, "reopened": True, "undo_unconfirmed": True,
                            "classification_changed": True}
                try:
                    fresh = gh.issue(owner, name, number)
                except Exception:  # noqa: BLE001 - the confirmed reply still speaks
                    fresh = None
                if (fresh is not None and fresh.get("state") == "open"
                        and _out_of_family(fresh)):
                    return {**base, "reopened": True, "undo_unconfirmed": True,
                            "classification_changed": True}
                if not isinstance(patched.get("title"), str) and not (
                        confirmed_by_read is not None
                        and isinstance(confirmed_by_read.get("title"), str)) and not (
                        fresh is not None and fresh.get("state") == "open"
                        and isinstance(fresh.get("title"), str)):
                    # The PATCH confirmed the open
                    # state (recorded and invalidated
                    # above) but no answer since
                    # carries a readable title: the
                    # restored ask cannot be
                    # verified, so the undo answers
                    # unconfirmed and no explanation
                    # posts on an unverified subject.
                    return {**base, "reopened": True, "undo_unconfirmed": True,
                            "target_state": fresh.get("state")
                            if isinstance(fresh, dict)
                            and isinstance(fresh.get("state"), str) else "unknown"}
            def _compensation_owed(extra: Json | None = None,
                                   target_state: str = "unknown",
                                   witness_source: Json | None = None) -> Json:
                # The reopen stands but its compensating
                # close could not be attributed or
                # confirmed: the open state this reopen
                # made is still this hand's to answer
                # for. The answer hands off explicitly
                # and carries the reopen PATCH reply's
                # own witness (its title and update
                # stamp), so the caller can persist an
                # attributable obligation instead of
                # retiring the pair over an open state
                # replay cannot tell from an operator's.
                # A corrective reopen that landed
                # after the original is the write
                # whose open state now stands, so its
                # usable witness replaces the
                # original's: recovery matching the
                # corrective stamp against the
                # original witness would retire the
                # handoff over a state it cannot
                # attribute.
                out: Json = {**base, "reopened": True, "undo_unconfirmed": True,
                             "classification_changed": True, "operator_handoff": True,
                             "target_state": target_state}
                if corrections_left[0] <= 0:
                    # The handoff stands because the
                    # corrective budget is spent: a
                    # distinct result, never a
                    # reconciliation of an operator
                    # write as this hand's PATCH.
                    out["correction_budget_exhausted"] = True
                source = patched
                if witness_source is not None and _valid_witness(
                        witness_source.get("title"), witness_source.get("updated_at")):
                    source = witness_source
                if _valid_witness(source.get("title"), source.get("updated_at")):
                    _record_reopen_witness(repo, number, survivor,
                                           source["title"], source["updated_at"])
                    out["reopen_witness_title"] = source["title"]
                    out["reopen_witness_updated_at"] = source["updated_at"]
                if extra:
                    out.update(extra)
                return out

            def _corrective_witness(reopened_reply: Any, back: Any) -> Json | None:
                # The corrective reopen's usable
                # witness: its own PATCH reply when
                # that carries a valid title and
                # stamp, else an open-state read
                # taken after that PATCH. A
                # readback from before the PATCH
                # (the compensating close's own)
                # witnesses a closed state, never
                # this reopen. The witness stays
                # limited to handoff decisions.
                if isinstance(reopened_reply, dict) and _valid_witness(
                        reopened_reply.get("title"),
                        reopened_reply.get("updated_at")):
                    return reopened_reply
                if isinstance(back, dict) and back.get("state") == "open" \
                        and _valid_witness(back.get("title"),
                                           back.get("updated_at")):
                    return back
                return None

            def _fresh_state() -> str:
                try:
                    current = gh.issue(owner, name, number)
                except Exception:  # noqa: BLE001 - unknown is an answer, never a guess
                    return "unknown"
                return (current.get("state")
                        if isinstance(current, dict)
                        and isinstance(current.get("state"), str) and current.get("state")
                        else "unknown")

            def _restore_operator_closure(
                    witness_source: Json | None) -> tuple[bool, str, Json | None]:
                # The corrective reopen reversed an
                # operator's newer closure: restore
                # it, confirmed and attributed, or
                # report the restore failed with
                # the state a fresh read shows. The
                # restore close binds to the
                # corrective witness — the issue
                # must still stand open under its
                # title at its stamp — and its own
                # landing is attributed against the
                # event sequence before any
                # reclosed claim. The third answer
                # is the repair reopen's usable
                # witness when a proven-overwrite
                # repair is the write whose open
                # state stands, so the caller
                # persists it over the corrective
                # witness recovery could no longer
                # match; None keeps recovery
                # explicitly unconfirmed.
                if witness_source is None:
                    return False, _fresh_state(), None
                try:
                    current = gh.issue(owner, name, number)
                except Exception:  # noqa: BLE001 - cannot attribute the open state; do not close on a guess
                    return False, "unknown", None
                if (current is None or current.get("state") != "open"
                        or current.get("title") != witness_source.get("title")
                        or current.get("updated_at") != witness_source.get("updated_at")):
                    return False, (current.get("state")
                                   if isinstance(current, dict)
                                   and isinstance(current.get("state"), str)
                                   and current.get("state") else "unknown"), None
                budget_spent_3881 = _spend_correction()
                try:
                    closed_reply = (gh.close_issue(owner, name, number) if budget_spent_3881 else None)
                except Exception:  # noqa: BLE001 - reported below; the caller re-lists
                    closed_reply = None
                reply_confirmed = (isinstance(closed_reply, dict)
                                   and closed_reply.get("state") == "closed")
                if reply_confirmed:
                    _forget_issues()
                try:
                    back = gh.issue(owner, name, number)
                except Exception:  # noqa: BLE001 - unconfirmed is an answer
                    back = None
                if (isinstance(back, dict) and isinstance(back.get("state"), str)
                        and back.get("state")):
                    confirmed = budget_spent_3881 and back.get("state") == "closed"
                    observed = back["state"]
                else:
                    confirmed = reply_confirmed
                    observed = "closed" if confirmed else "unknown"
                if not confirmed:
                    return False, observed, None
                if not reply_confirmed:
                    _forget_issues()
                patch_title = (closed_reply.get("title")
                               if isinstance(closed_reply, dict) else None)
                # The event sequence must show no
                # reopened event after the
                # corrective reopen: an operator
                # who closed and reopened after
                # it owns the open state this
                # restore just closed. A sequence
                # that cannot be read whole, or
                # names no such reopen, leaves the
                # restore unattributed.
                def _epoch(stamp: Any) -> float | None:
                    if not isinstance(stamp, str):
                        return None
                    try:
                        parsed = datetime.fromisoformat(
                            stamp.replace("Z", "+00:00"))
                    except ValueError:
                        return None
                    return (parsed.timestamp()
                            if parsed.tzinfo is not None else None)

                def _scan_sequence() -> tuple[list[tuple[float, str]], bool]:
                    scanned: list[tuple[float, str]] = []
                    for page in range(1, 101):
                        try:
                            batch = gh.call(
                                "GET",
                                f"/repos/{owner}/{name}/issues/{number}/events",
                                query=(("per_page", "100"),
                                       ("page", str(page))))
                        except Exception:  # noqa: BLE001 - unproven stays an answer
                            return scanned, False
                        if not isinstance(batch, list):
                            return scanned, False
                        for event in batch:
                            if not isinstance(event, dict):
                                continue
                            kind = event.get("event")
                            if kind not in ("closed", "reopened"):
                                continue
                            at = _epoch(event.get("created_at"))
                            if at is None:
                                return scanned, False
                            scanned.append((at, kind))
                        if len(batch) < 100:
                            return scanned, True
                    return scanned, False

                def _compensate_retitled_close(
                        close_reply: Any) -> tuple[bool, Json | None]:
                    # A close this hand sent landed
                    # on an issue retitled between
                    # its last witness read and the
                    # PATCH: the reply names another
                    # title, so the close closed an
                    # issue the witness no longer
                    # names. Reopen it once, but
                    # only while that close still
                    # stands — the standing state
                    # re-read against the close's
                    # own reply (closed, its title,
                    # its closure stamp) and the
                    # sequence rescanned for the
                    # one closed event at that
                    # stamp standing last — so a
                    # newer maintainer closure is
                    # never reversed. Returns
                    # whether the reopen landed
                    # and its usable witness.
                    if not isinstance(close_reply, dict):
                        return False, None
                    # Only the PATCH reply's own
                    # closed state makes its title
                    # a retitle witness: a close
                    # confirmed by readback alone
                    # carries no reply title this
                    # reopen may ride.
                    if close_reply.get("state") != "closed":
                        return False, None
                    close_title = close_reply.get("title")
                    close_stamp = close_reply.get("closed_at")
                    close_at = _epoch(close_stamp)
                    if not (isinstance(close_title, str) and close_title
                            and close_at is not None):
                        return False, None
                    try:
                        standing = gh.issue(owner, name, number)
                    except Exception:  # noqa: BLE001 - cannot bind the reopen
                        return False, None
                    if not (isinstance(standing, dict)
                            and standing.get("state") == "closed"
                            and standing.get("title") == close_title
                            and standing.get("closed_at") == close_stamp):
                        return False, None
                    scan, scan_ok = _scan_sequence()
                    closes = [idx for idx, (at, kind) in enumerate(scan)
                              if kind == "closed"
                              and abs(at - close_at) <= 1]
                    if not (scan_ok and len(closes) == 1
                            and closes[0] == len(scan) - 1):
                        return False, None
                    # The scan retains only closed
                    # and reopened events, so a
                    # retitle during it is
                    # invisible there: re-read the
                    # witness immediately before
                    # the PATCH, or the reopen by
                    # number lands on an issue
                    # the close's reply no longer
                    # names.
                    try:
                        standing = gh.issue(owner, name, number)
                    except Exception:  # noqa: BLE001 - cannot bind the reopen
                        return False, None
                    if not (isinstance(standing, dict)
                            and standing.get("state") == "closed"
                            and standing.get("title") == close_title
                            and standing.get("closed_at") == close_stamp):
                        return False, None
                    budget_spent_4024 = _spend_correction()
                    try:
                        reply = (gh.reopen_issue(owner, name, number) if budget_spent_4024 else None)
                    except Exception:  # noqa: BLE001 - reported below
                        reply = None
                    reopened = (isinstance(reply, dict)
                                and reply.get("state") == "open")
                    back = None
                    if not reopened or _corrective_witness(reply, None) is None:
                        try:
                            back = gh.issue(owner, name, number)
                        except Exception:  # noqa: BLE001 - unconfirmed is an answer
                            back = None
                        reopened = reopened or (budget_spent_4024 and
                            isinstance(back, dict)
                            and back.get("state") == "open")
                    if not reopened:
                        return False, None
                    _forget_issues()
                    _record("reopen-issue", repo, False, number,
                            url=((reply.get("html_url")
                                  if isinstance(reply, dict) else None)
                                 or (back.get("html_url")
                                     if isinstance(back, dict) else None)))
                    witness = _corrective_witness(reply, back)
                    # The PATCH is unconditional:
                    # a maintainer who reopened
                    # and reclosed between the
                    # scan and this PATCH had
                    # their closure reversed by
                    # it, and only the event
                    # sequence after it can say
                    # which closure it reversed.
                    # Attribute the reopen
                    # against the close it was
                    # sent to undo before handing
                    # its open state off.
                    verdict = _reopen_closure_verdict(
                        gh, owner, name, number, close_stamp,
                        reply.get("updated_at")
                        if isinstance(reply, dict) else None)
                    if verdict == "superseded":
                        # The reopen reversed this
                        # close, but a later
                        # maintainer close stands
                        # over it: their state
                        # stands, nothing is owed.
                        return False, None
                    if verdict == "replaced" and witness is not None:
                        # The reopen reversed a
                        # maintainer's replacement
                        # closure: restore it once,
                        # bound to the reopen
                        # witness — the issue still
                        # open under its title at
                        # its stamp, the reopen
                        # still the sequence's last
                        # event — or hand the
                        # witness off unconfirmed.
                        try:
                            current = gh.issue(owner, name, number)
                        except Exception:  # noqa: BLE001 - cannot bind the close
                            current = None
                        if not (isinstance(current, dict)
                                and current.get("state") == "open"
                                and current.get("title")
                                == witness.get("title")
                                and current.get("updated_at")
                                == witness.get("updated_at")):
                            return True, witness
                        prescan, prescan_ok = _scan_sequence()
                        reopen_at = _epoch(witness.get("updated_at"))
                        prescan_reopens = [
                            idx for idx, (at, kind)
                            in enumerate(prescan)
                            if kind == "reopened"
                            and reopen_at is not None
                            and abs(at - reopen_at) <= 1]
                        if not (prescan_ok
                                and len(prescan_reopens) == 1
                                and prescan_reopens[0]
                                == len(prescan) - 1):
                            return True, witness
                        # The scan retains only closed
                        # and reopened events, so a
                        # retitle during it is
                        # invisible there: re-read the
                        # witness immediately before
                        # the PATCH, or the close by
                        # number lands on an issue
                        # the witness no longer
                        # names.
                        try:
                            current = gh.issue(owner, name, number)
                        except Exception:  # noqa: BLE001 - cannot bind the close
                            current = None
                        if not (isinstance(current, dict)
                                and current.get("state") == "open"
                                and current.get("title")
                                == witness.get("title")
                                and current.get("updated_at")
                                == witness.get("updated_at")):
                            return True, witness
                        budget_spent_4127 = _spend_correction()
                        try:
                            restore_reply = (gh.close_issue(
                                owner, name, number) if budget_spent_4127 else None)
                        except Exception:  # noqa: BLE001 - reported below
                            restore_reply = None
                        restore_confirmed = (
                            isinstance(restore_reply, dict)
                            and restore_reply.get("state") == "closed")
                        if restore_confirmed:
                            _forget_issues()
                        try:
                            restore_back = gh.issue(owner, name, number)
                        except Exception:  # noqa: BLE001 - unconfirmed is an answer
                            restore_back = None
                        if (isinstance(restore_back, dict)
                                and isinstance(restore_back.get("state"),
                                               str)
                                and restore_back.get("state")):
                            restore_confirmed = (budget_spent_4127 and
                                restore_back.get("state") == "closed")
                        if not restore_confirmed:
                            return True, witness
                        if not (isinstance(restore_reply, dict)
                                and restore_reply.get("state")
                                == "closed"):
                            _forget_issues()
                        _record("close-issue", repo, False, number,
                                url=((restore_reply.get("html_url")
                                      if isinstance(restore_reply, dict)
                                      else None)
                                     or witness.get("html_url")))
                        # Landing is not attribution:
                        # the close PATCH is by
                        # number, so a maintainer who
                        # closed and reopened after
                        # the prescan owns the open
                        # state this close just
                        # closed. The sequence must
                        # show this close — the one
                        # closed event at its stamp,
                        # standing last — with no
                        # reopened event between the
                        # witness reopen and it
                        # before the restore is
                        # claimed; an intervening
                        # reopen is repaired below,
                        # and anything short of that
                        # proof hands the witness
                        # off unconfirmed.
                        # Only the restore PATCH
                        # reply's own closed stamp
                        # names this close: a
                        # readback stamp can be a
                        # maintainer's newer
                        # closure, and borrowing it
                        # would let the repair
                        # below reopen their
                        # closure. Without the
                        # reply's stamp no close
                        # is attributed and the
                        # witness hands off.
                        restore_stamp = (
                            restore_reply.get("closed_at")
                            if isinstance(restore_reply, dict)
                            and restore_reply.get("state") == "closed"
                            else None)
                        restore_at = _epoch(restore_stamp)
                        postscan, postscan_ok = _scan_sequence()
                        postscan_reopens = [
                            idx for idx, (at, kind)
                            in enumerate(postscan)
                            if kind == "reopened"
                            and reopen_at is not None
                            and abs(at - reopen_at) <= 1]
                        postscan_closes = [
                            idx for idx, (at, kind)
                            in enumerate(postscan)
                            if kind == "closed"
                            and restore_at is not None
                            and abs(at - restore_at) <= 1]
                        if not (postscan_ok
                                and len(postscan_reopens) == 1
                                and len(postscan_closes) == 1
                                and postscan_closes[0]
                                == len(postscan) - 1
                                and postscan_reopens[0]
                                < postscan_closes[0]):
                            return True, witness
                        if not any(
                                kind == "reopened"
                                for _at, kind in postscan[
                                    postscan_reopens[0] + 1:
                                    postscan_closes[0]]):
                            return False, None
                        # This close closed over the
                        # maintainer's newer open
                        # state: reopen it once,
                        # bound to this close still
                        # standing last under the
                        # title its reply confirmed
                        # — the postscan retains
                        # only closed and reopened
                        # events, so a retitle
                        # during it is invisible
                        # there and only this
                        # standing read can refuse
                        # it — and attribute the
                        # repair before handing its
                        # open state off.
                        restore_title = (
                            restore_reply.get("title")
                            if isinstance(restore_reply, dict)
                            and restore_reply.get("state") == "closed"
                            else None)
                        try:
                            standing = gh.issue(owner, name, number)
                        except Exception:  # noqa: BLE001 - cannot bind the reopen
                            standing = None
                        if not (isinstance(restore_title, str)
                                and restore_title
                                and isinstance(standing, dict)
                                and standing.get("state") == "closed"
                                and standing.get("closed_at")
                                == restore_stamp
                                and standing.get("title")
                                == restore_title):
                            return True, witness
                        budget_spent_4254 = _spend_correction()
                        try:
                            repair_reply = (gh.reopen_issue(
                                owner, name, number) if budget_spent_4254 else None)
                        except Exception:  # noqa: BLE001 - reported below
                            repair_reply = None
                        repaired = (isinstance(repair_reply, dict)
                                    and repair_reply.get("state")
                                    == "open")
                        repair_back = None
                        if not repaired or _corrective_witness(
                                repair_reply, None) is None:
                            try:
                                repair_back = gh.issue(
                                    owner, name, number)
                            except Exception:  # noqa: BLE001 - unconfirmed is an answer
                                repair_back = None
                            repaired = repaired or (budget_spent_4254 and
                                isinstance(repair_back, dict)
                                and repair_back.get("state") == "open")
                        if not repaired:
                            return True, witness
                        _forget_issues()
                        _record("reopen-issue", repo, False, number,
                                url=((repair_reply.get("html_url")
                                      if isinstance(repair_reply, dict)
                                      else None)
                                     or (repair_back.get("html_url")
                                         if isinstance(repair_back, dict)
                                         else None)))
                        repair_witness = _corrective_witness(
                            repair_reply, repair_back)
                        repair_verdict = _reopen_closure_verdict(
                            gh, owner, name, number, restore_stamp,
                            repair_reply.get("updated_at")
                            if isinstance(repair_reply, dict) else None)
                        if repair_verdict == "superseded":
                            # A later maintainer close
                            # stands over the repair:
                            # their state stands,
                            # nothing is owed.
                            return False, None
                        if repair_verdict == "replaced" \
                                and repair_witness is not None:
                            # The repair reversed a
                            # maintainer closure that
                            # replaced this close:
                            # restore it once, bound
                            # to the repair witness
                            # with a fresh prescan and
                            # re-read, and attribute
                            # that close before
                            # claiming it; any further
                            # race hands the repair
                            # witness off unconfirmed.
                            try:
                                current = gh.issue(
                                    owner, name, number)
                            except Exception:  # noqa: BLE001 - cannot bind the close
                                current = None
                            if not (isinstance(current, dict)
                                    and current.get("state")
                                    == "open"
                                    and current.get("title")
                                    == repair_witness.get("title")
                                    and current.get("updated_at")
                                    == repair_witness.get(
                                        "updated_at")):
                                return True, repair_witness
                            rescan, rescan_ok = _scan_sequence()
                            repair_at = _epoch(
                                repair_witness.get("updated_at"))
                            rescan_reopens = [
                                idx for idx, (at, kind)
                                in enumerate(rescan)
                                if kind == "reopened"
                                and repair_at is not None
                                and abs(at - repair_at) <= 1]
                            if not (rescan_ok
                                    and len(rescan_reopens) == 1
                                    and rescan_reopens[0]
                                    == len(rescan) - 1):
                                return True, repair_witness
                            try:
                                current = gh.issue(
                                    owner, name, number)
                            except Exception:  # noqa: BLE001 - cannot bind the close
                                current = None
                            if not (isinstance(current, dict)
                                    and current.get("state")
                                    == "open"
                                    and current.get("title")
                                    == repair_witness.get("title")
                                    and current.get("updated_at")
                                    == repair_witness.get(
                                        "updated_at")):
                                return True, repair_witness
                            budget_spent_4350 = _spend_correction()
                            try:
                                final_reply = (gh.close_issue(
                                    owner, name, number) if budget_spent_4350 else None)
                            except Exception:  # noqa: BLE001 - reported below
                                final_reply = None
                            final_confirmed = (
                                isinstance(final_reply, dict)
                                and final_reply.get("state")
                                == "closed")
                            if final_confirmed:
                                _forget_issues()
                            try:
                                final_back = gh.issue(
                                    owner, name, number)
                            except Exception:  # noqa: BLE001 - unconfirmed is an answer
                                final_back = None
                            if (isinstance(final_back, dict)
                                    and isinstance(
                                        final_back.get("state"), str)
                                    and final_back.get("state")):
                                final_confirmed = (budget_spent_4350 and
                                    final_back.get("state")
                                    == "closed")
                            if not final_confirmed:
                                return True, repair_witness
                            if not (isinstance(final_reply, dict)
                                    and final_reply.get("state")
                                    == "closed"):
                                _forget_issues()
                            _record("close-issue", repo, False,
                                    number,
                                    url=((final_reply.get(
                                        "html_url")
                                        if isinstance(
                                            final_reply, dict)
                                        else None)
                                         or repair_witness.get(
                                             "html_url")))
                            final_stamp = (
                                final_reply.get("closed_at")
                                if isinstance(final_reply, dict)
                                and final_reply.get("state")
                                == "closed"
                                else (final_back.get("closed_at")
                                      if isinstance(
                                          final_back, dict)
                                      else None))
                            final_at = _epoch(final_stamp)
                            finalscan, finalscan_ok = \
                                _scan_sequence()
                            final_reopens = [
                                idx for idx, (at, kind)
                                in enumerate(finalscan)
                                if kind == "reopened"
                                and repair_at is not None
                                and abs(at - repair_at) <= 1]
                            final_closes = [
                                idx for idx, (at, kind)
                                in enumerate(finalscan)
                                if kind == "closed"
                                and final_at is not None
                                and abs(at - final_at) <= 1]
                            if (finalscan_ok
                                    and len(final_reopens) == 1
                                    and len(final_closes) == 1
                                    and final_closes[0]
                                    == len(finalscan) - 1
                                    and final_reopens[0]
                                    < final_closes[0]
                                    and not any(
                                        kind == "reopened"
                                        for _at, kind in finalscan[
                                            final_reopens[0] + 1:
                                            final_closes[0]])):
                                return False, None
                            if (finalscan_ok
                                    and len(final_reopens) == 1
                                    and len(final_closes) == 1
                                    and final_closes[0]
                                    == len(finalscan) - 1
                                    and final_reopens[0]
                                    < final_closes[0]):
                                # This terminal close
                                # closed over a newer
                                # maintainer open
                                # state: reopen it
                                # once, bound to this
                                # close still standing
                                # under the title its
                                # reply confirmed —
                                # the final scan
                                # retains only closed
                                # and reopened events,
                                # so a retitle during
                                # it (even back to the
                                # repair witness's
                                # title) is invisible
                                # there and only this
                                # standing read can
                                # refuse it — and
                                # attribute the
                                # reopen before
                                # handing its open
                                # state off. Only the
                                # close reply's own
                                # stamp authorizes
                                # it — a readback
                                # stamp can be a
                                # maintainer's newer
                                # closure — and no
                                # further ladder
                                # follows this repair.
                                bound_stamp = (
                                    final_reply.get("closed_at")
                                    if isinstance(final_reply, dict)
                                    and final_reply.get("state")
                                    == "closed"
                                    else None)
                                bound_title = (
                                    final_reply.get("title")
                                    if isinstance(final_reply, dict)
                                    and final_reply.get("state")
                                    == "closed"
                                    else None)
                                if bound_stamp is None:
                                    return True, repair_witness
                                try:
                                    standing = gh.issue(
                                        owner, name, number)
                                except Exception:  # noqa: BLE001 - cannot bind the reopen
                                    standing = None
                                if not (isinstance(bound_title, str)
                                        and bound_title
                                        and isinstance(standing, dict)
                                        and standing.get("state")
                                        == "closed"
                                        and standing.get("closed_at")
                                        == bound_stamp
                                        and standing.get("title")
                                        == bound_title):
                                    return True, repair_witness
                                budget_spent_4491 = _spend_correction()
                                try:
                                    bound_reply = (gh.reopen_issue(
                                        owner, name, number) if budget_spent_4491 else None)
                                except Exception:  # noqa: BLE001 - reported below
                                    bound_reply = None
                                bound_reopened = (
                                    isinstance(bound_reply, dict)
                                    and bound_reply.get("state")
                                    == "open")
                                bound_back = None
                                if not bound_reopened or (
                                        _corrective_witness(
                                            bound_reply, None)
                                        is None):
                                    try:
                                        bound_back = gh.issue(
                                            owner, name, number)
                                    except Exception:  # noqa: BLE001 - unconfirmed is an answer
                                        bound_back = None
                                    bound_reopened = (
                                        bound_reopened or (budget_spent_4491 and
                                            isinstance(bound_back, dict)
                                            and bound_back.get("state")
                                            == "open"))
                                if not bound_reopened:
                                    return True, repair_witness
                                _forget_issues()
                                _record("reopen-issue", repo,
                                        False, number,
                                        url=((bound_reply.get(
                                            "html_url")
                                            if isinstance(
                                                bound_reply, dict)
                                            else None)
                                             or (bound_back.get(
                                                 "html_url")
                                                 if isinstance(
                                                     bound_back, dict)
                                                 else None)))
                                bound_verdict = (
                                    _reopen_closure_verdict(
                                        gh, owner, name, number,
                                        bound_stamp,
                                        bound_reply.get(
                                            "updated_at")
                                        if isinstance(
                                            bound_reply, dict)
                                        else None))
                                if bound_verdict == "superseded":
                                    # A later maintainer
                                    # close stands over
                                    # the reopen: their
                                    # state stands,
                                    # nothing is owed.
                                    return False, None
                                bound_witness = _corrective_witness(
                                    bound_reply, bound_back)
                                if bound_verdict == "replaced" \
                                        and bound_witness is not None:
                                    # The reopen reversed
                                    # a maintainer closure
                                    # that replaced the
                                    # terminal close
                                    # between the standing
                                    # read and the PATCH:
                                    # restore it once,
                                    # bound to the reopen
                                    # witness with a fresh
                                    # scan and re-read,
                                    # and attribute that
                                    # close before
                                    # claiming it; any
                                    # further race hands
                                    # the reopen witness
                                    # off unconfirmed.
                                    try:
                                        current = gh.issue(
                                            owner, name, number)
                                    except Exception:  # noqa: BLE001 - cannot bind the close
                                        current = None
                                    if not (isinstance(current, dict)
                                            and current.get("state")
                                            == "open"
                                            and current.get("title")
                                            == bound_witness.get("title")
                                            and current.get("updated_at")
                                            == bound_witness.get(
                                                "updated_at")):
                                        return True, bound_witness
                                    rescan, rescan_ok = _scan_sequence()
                                    bound_at = _epoch(
                                        bound_witness.get("updated_at"))
                                    rescan_reopens = [
                                        idx for idx, (at, kind)
                                        in enumerate(rescan)
                                        if kind == "reopened"
                                        and bound_at is not None
                                        and abs(at - bound_at) <= 1]
                                    if not (rescan_ok
                                            and len(rescan_reopens) == 1
                                            and rescan_reopens[0]
                                            == len(rescan) - 1):
                                        return True, bound_witness
                                    try:
                                        current = gh.issue(
                                            owner, name, number)
                                    except Exception:  # noqa: BLE001 - cannot bind the close
                                        current = None
                                    if not (isinstance(current, dict)
                                            and current.get("state")
                                            == "open"
                                            and current.get("title")
                                            == bound_witness.get("title")
                                            and current.get("updated_at")
                                            == bound_witness.get(
                                                "updated_at")):
                                        return True, bound_witness
                                    # The close itself is a write
                                    # by number, so a maintainer
                                    # who establishes a newer
                                    # open state after the
                                    # standing read would have
                                    # it closed by this PATCH: a
                                    # fresh scan immediately
                                    # before the PATCH must show
                                    # the bound reopen still
                                    # standing last, with no
                                    # intervening event after
                                    # it, or the close is
                                    # refused and the bound
                                    # witness handed off.
                                    prescan, prescan_ok = _scan_sequence()
                                    prescan_reopens = [
                                        idx for idx, (at, kind)
                                        in enumerate(prescan)
                                        if kind == "reopened"
                                        and bound_at is not None
                                        and abs(at - bound_at) <= 1]
                                    if not (prescan_ok
                                            and len(prescan_reopens) == 1
                                            and prescan_reopens[0]
                                            == len(prescan) - 1):
                                        return True, bound_witness
                                    budget_spent_4634 = _spend_correction()
                                    try:
                                        restore_reply = (gh.close_issue(
                                            owner, name, number) if budget_spent_4634 else None)
                                    except Exception:  # noqa: BLE001 - reported below
                                        restore_reply = None
                                    reply_closed = (
                                        isinstance(restore_reply, dict)
                                        and restore_reply.get("state")
                                        == "closed")
                                    # Record the PATCH-confirmed
                                    # close before the read-back
                                    # can return early: an
                                    # operator reopening after
                                    # the reply must not erase
                                    # the confirmed close from
                                    # the action history. A
                                    # read-back-only confirmation
                                    # is recorded later, once,
                                    # with its attribution still
                                    # unconfirmed below.
                                    recorded = False
                                    if reply_closed:
                                        _forget_issues()
                                        _record("close-issue", repo, False,
                                                number,
                                                url=((restore_reply.get(
                                                    "html_url")
                                                    if isinstance(
                                                        restore_reply, dict)
                                                    else None)
                                                     or bound_witness.get(
                                                         "html_url")))
                                        recorded = True
                                    try:
                                        restore_back = gh.issue(
                                            owner, name, number)
                                    except Exception:  # noqa: BLE001 - unconfirmed is an answer
                                        restore_back = None
                                    restored = reply_closed
                                    if (isinstance(restore_back, dict)
                                            and isinstance(
                                                restore_back.get("state"), str)
                                            and restore_back.get("state")):
                                        restored = (budget_spent_4634 and
                                            restore_back.get("state")
                                            == "closed")
                                    if not restored:
                                        return True, bound_witness
                                    if not recorded:
                                        _forget_issues()
                                        _record("close-issue", repo, False,
                                                number,
                                                url=((restore_reply.get(
                                                    "html_url")
                                                    if isinstance(
                                                        restore_reply, dict)
                                                    else None)
                                                     or bound_witness.get(
                                                         "html_url")))
                                    # Only the restore PATCH
                                    # reply's own closed stamp
                                    # names this close: a
                                    # read-back stamp can be a
                                    # successor's closure, and
                                    # borrowing it would let
                                    # the attribution below
                                    # claim their closure for
                                    # this restore. Without the
                                    # reply's stamp no close is
                                    # attributed and the bound
                                    # witness hands off.
                                    restore_stamp = (
                                        restore_reply.get("closed_at")
                                        if reply_closed else None)
                                    restore_at = _epoch(restore_stamp)
                                    if restore_at is None:
                                        return True, bound_witness
                                    # The reply's own title must
                                    # still name the issue the
                                    # bound witness names: a
                                    # retitle after the binding
                                    # read adds no closed or
                                    # reopened event, so the
                                    # event attribution alone
                                    # would pass over a close
                                    # that landed on a
                                    # repurposed issue. A
                                    # reply-proven title change
                                    # is a wrong close, undone
                                    # with its own compensation
                                    # witness; a reply without
                                    # a usable title needs the
                                    # read-back to name the
                                    # bound title instead.
                                    reply_title = (
                                        restore_reply.get("title")
                                        if reply_closed else None)
                                    if (isinstance(reply_title, str)
                                            and reply_title
                                            and reply_title
                                            != bound_witness.get("title")):
                                        _compensated, comp_witness = \
                                            _compensate_retitled_close(
                                                restore_reply)
                                        return True, (comp_witness
                                                      if comp_witness
                                                      is not None
                                                      else bound_witness)
                                    if not (isinstance(reply_title, str)
                                            and reply_title):
                                        if not (isinstance(restore_back, dict)
                                                and restore_back.get("title")
                                                == bound_witness.get("title")):
                                            return True, bound_witness
                                    attribution, attribution_ok = \
                                        _scan_sequence()
                                    attribution_reopens = [
                                        idx for idx, (at, kind)
                                        in enumerate(attribution)
                                        if kind == "reopened"
                                        and bound_at is not None
                                        and abs(at - bound_at) <= 1]
                                    attribution_closes = [
                                        idx for idx, (at, kind)
                                        in enumerate(attribution)
                                        if kind == "closed"
                                        and abs(at - restore_at) <= 1]
                                    if (attribution_ok
                                            and len(attribution_reopens) == 1
                                            and len(attribution_closes) == 1
                                            and attribution_closes[0]
                                            == len(attribution) - 1
                                            and attribution_reopens[0]
                                            < attribution_closes[0]
                                            and not any(
                                                kind == "reopened"
                                                for _at, kind in attribution[
                                                    attribution_reopens[0] + 1:
                                                    attribution_closes[0]])):
                                        return False, None
                                    if (attribution_ok
                                            and len(attribution_reopens) == 1
                                            and len(attribution_closes) == 1
                                            and attribution_closes[0]
                                            == len(attribution) - 1
                                            and attribution_reopens[0]
                                            < attribution_closes[0]
                                            and any(
                                                kind == "reopened"
                                                for _at, kind in attribution[
                                                    attribution_reopens[0] + 1:
                                                    attribution_closes[0]])):
                                        # A maintainer reopened
                                        # after the bound reopen
                                        # and before this restore
                                        # close landed, so the
                                        # close reversed their
                                        # newer open state, not
                                        # the bound reopen's:
                                        # reopen it once,
                                        # confirmed, and
                                        # attribute that reopen
                                        # before handing its
                                        # open state off. A
                                        # successor closure the
                                        # repair reopen itself
                                        # reversed is restored
                                        # once, bound to the
                                        # repair witness; any
                                        # further race hands a
                                        # witness off
                                        # unconfirmed.
                                        # The attribution scan
                                        # keeps only closed and
                                        # reopened events, so a
                                        # retitle after the
                                        # restore reply is
                                        # invisible there:
                                        # re-read the standing
                                        # issue immediately
                                        # before the PATCH and
                                        # require this close
                                        # still standing under
                                        # the title its reply
                                        # confirmed, or the
                                        # reopen by number
                                        # lands on a renamed
                                        # issue.
                                        expected_title = (
                                            reply_title
                                            if isinstance(reply_title, str)
                                            and reply_title
                                            else bound_witness.get("title"))
                                        try:
                                            standing = gh.issue(
                                                owner, name, number)
                                        except Exception:  # noqa: BLE001 - cannot bind the reopen
                                            standing = None
                                        if not (isinstance(standing, dict)
                                                and standing.get("state")
                                                == "closed"
                                                and standing.get("closed_at")
                                                == restore_stamp
                                                and standing.get("title")
                                                == expected_title):
                                            return True, bound_witness
                                        budget_spent_4840 = _spend_correction()
                                        try:
                                            repair_reply = (gh.reopen_issue(
                                                owner, name, number) if budget_spent_4840 else None)
                                        except Exception:  # noqa: BLE001 - reported below
                                            repair_reply = None
                                        repaired = (
                                            isinstance(repair_reply, dict)
                                            and repair_reply.get("state")
                                            == "open")
                                        repair_back = None
                                        if not repaired or _corrective_witness(
                                                repair_reply, None) is None:
                                            try:
                                                repair_back = gh.issue(
                                                    owner, name, number)
                                            except Exception:  # noqa: BLE001 - unconfirmed is an answer
                                                repair_back = None
                                            repaired = repaired or (budget_spent_4840 and
                                                isinstance(repair_back, dict)
                                                and repair_back.get("state")
                                                == "open")
                                        if not repaired:
                                            return True, bound_witness
                                        _forget_issues()
                                        _record("reopen-issue", repo, False,
                                                number,
                                                url=((repair_reply.get(
                                                    "html_url")
                                                    if isinstance(
                                                        repair_reply, dict)
                                                    else None)
                                                     or (repair_back.get(
                                                         "html_url")
                                                         if isinstance(
                                                             repair_back, dict)
                                                         else None)))
                                        repair_witness = _corrective_witness(
                                            repair_reply, repair_back)
                                        repair_at = _epoch(
                                            repair_reply.get("updated_at")
                                            if isinstance(repair_reply, dict)
                                            else None)
                                        verdict = "unproven"
                                        if repair_at is not None:
                                            rescanned, rescan_ok = \
                                                _scan_sequence()
                                            repair_candidates = [
                                                idx for idx, (at, kind)
                                                in enumerate(rescanned)
                                                if kind == "reopened"
                                                and abs(at - repair_at) <= 1]
                                            if (rescan_ok
                                                    and len(repair_candidates) == 1
                                                    and not any(
                                                        kind == "closed"
                                                        for _at, kind in rescanned[
                                                            repair_candidates[0] + 1:])):
                                                preceding = None
                                                for idx in range(
                                                        repair_candidates[0] - 1,
                                                        -1, -1):
                                                    if rescanned[idx][1] == "closed":
                                                        preceding = rescanned[idx][0]
                                                        break
                                                rescanned_restores = [
                                                    idx for idx, (at, kind)
                                                    in enumerate(rescanned)
                                                    if kind == "closed"
                                                    and abs(at - restore_at) <= 1]
                                                if preceding is not None:
                                                    if (abs(preceding - restore_at)
                                                            <= 1
                                                        and len(rescanned_restores)
                                                            == 1):
                                                        verdict = "restore"
                                                    elif abs(preceding - restore_at) > 1:
                                                        verdict = "successor"
                                        if verdict == "restore":
                                            return True, (repair_witness
                                                          if repair_witness
                                                          is not None
                                                          else bound_witness)
                                        if (verdict == "successor"
                                                and repair_witness is not None):
                                            try:
                                                standing = gh.issue(
                                                    owner, name, number)
                                            except Exception:  # noqa: BLE001 - cannot bind the close
                                                standing = None
                                            if not (isinstance(standing, dict)
                                                    and standing.get("state")
                                                    == "open"
                                                    and standing.get("title")
                                                    == repair_witness.get("title")
                                                    and standing.get("updated_at")
                                                    == repair_witness.get(
                                                        "updated_at")):
                                                return True, repair_witness
                                            succ_prescan, succ_prescan_ok = \
                                                _scan_sequence()
                                            succ_reopens = [
                                                idx for idx, (at, kind)
                                                in enumerate(succ_prescan)
                                                if kind == "reopened"
                                                and repair_at is not None
                                                and abs(at - repair_at) <= 1]
                                            if not (succ_prescan_ok
                                                    and len(succ_reopens) == 1
                                                    and succ_reopens[0]
                                                    == len(succ_prescan) - 1):
                                                return True, repair_witness
                                            budget_spent_4951 = _spend_correction()
                                            try:
                                                succ_reply = (gh.close_issue(
                                                    owner, name, number) if budget_spent_4951 else None)
                                            except Exception:  # noqa: BLE001 - reported below
                                                succ_reply = None
                                            succ_closed = (
                                                isinstance(succ_reply, dict)
                                                and succ_reply.get("state")
                                                == "closed")
                                            succ_recorded = False
                                            if succ_closed:
                                                _forget_issues()
                                                _record("close-issue", repo,
                                                        False, number,
                                                        url=((succ_reply.get(
                                                            "html_url")
                                                            if isinstance(
                                                                succ_reply, dict)
                                                            else None)
                                                             or repair_witness.get(
                                                                 "html_url")))
                                                succ_recorded = True
                                            try:
                                                succ_back = gh.issue(
                                                    owner, name, number)
                                            except Exception:  # noqa: BLE001 - unconfirmed is an answer
                                                succ_back = None
                                            succ_restored = succ_closed
                                            if (isinstance(succ_back, dict)
                                                    and isinstance(
                                                        succ_back.get("state"), str)
                                                    and succ_back.get("state")):
                                                succ_restored = (budget_spent_4951 and
                                                    succ_back.get("state")
                                                    == "closed")
                                            if not succ_restored:
                                                return True, repair_witness
                                            if not succ_recorded:
                                                _forget_issues()
                                                _record("close-issue", repo,
                                                        False, number,
                                                        url=((succ_reply.get(
                                                            "html_url")
                                                            if isinstance(
                                                                succ_reply, dict)
                                                            else None)
                                                             or repair_witness.get(
                                                                 "html_url")))
                                            succ_stamp = (
                                                succ_reply.get("closed_at")
                                                if succ_closed else None)
                                            succ_at = _epoch(succ_stamp)
                                            if succ_at is None:
                                                return True, repair_witness
                                            succ_title = (
                                                succ_reply.get("title")
                                                if succ_closed else None)
                                            if (isinstance(succ_title, str)
                                                    and succ_title
                                                    and succ_title
                                                    != repair_witness.get("title")):
                                                _succ_comp, succ_comp_witness = \
                                                    _compensate_retitled_close(
                                                        succ_reply)
                                                return True, (succ_comp_witness
                                                              if succ_comp_witness
                                                              is not None
                                                              else repair_witness)
                                            if not (isinstance(succ_title, str)
                                                    and succ_title):
                                                if not (isinstance(succ_back, dict)
                                                        and succ_back.get("title")
                                                        == repair_witness.get(
                                                            "title")):
                                                    return True, repair_witness
                                            succ_scan, succ_scan_ok = \
                                                _scan_sequence()
                                            succ_scan_reopens = [
                                                idx for idx, (at, kind)
                                                in enumerate(succ_scan)
                                                if kind == "reopened"
                                                and abs(at - repair_at) <= 1]
                                            succ_scan_closes = [
                                                idx for idx, (at, kind)
                                                in enumerate(succ_scan)
                                                if kind == "closed"
                                                and abs(at - succ_at) <= 1]
                                            if (succ_scan_ok
                                                    and len(succ_scan_reopens) == 1
                                                    and len(succ_scan_closes) == 1
                                                    and succ_scan_closes[0]
                                                    == len(succ_scan) - 1
                                                    and succ_scan_reopens[0]
                                                    < succ_scan_closes[0]
                                                    and not any(
                                                        kind == "reopened"
                                                        for _at, kind in succ_scan[
                                                            succ_scan_reopens[0] + 1:
                                                            succ_scan_closes[0]])):
                                                return False, None
                                            return True, repair_witness
                                        return True, (repair_witness
                                                      if repair_witness
                                                      is not None
                                                      else bound_witness)
                                    return True, bound_witness
                                return True, (bound_witness
                                              if bound_witness
                                              is not None
                                              else repair_witness)
                            return True, repair_witness
                        return True, (repair_witness
                                      if repair_witness is not None
                                      else witness)
                    # "ours" reversed the close it
                    # was sent for; "unproven"
                    # cannot attribute the open
                    # state, which still stands
                    # on this reopen's write:
                    # either way the witness
                    # rides the handoff.
                    return True, witness

                stamp_at = _epoch(witness_source.get("updated_at"))
                sequence: list[tuple[float, str]] = []
                complete = False
                if stamp_at is not None:
                    sequence, complete = _scan_sequence()
                candidates = [idx for idx, (at, kind) in enumerate(sequence)
                              if kind == "reopened" and stamp_at is not None
                              and abs(at - stamp_at) <= 1]
                # A proven overwrite is repaired,
                # not merely reported: an operator
                # reopened after the corrective
                # reopen and this restore's own
                # close (named by its reply's
                # closed_at) is the sequence's
                # last event, so the closed state
                # standing is this hand's doing
                # over the operator's open state.
                # Reopen it once, confirmed, and
                # still answer the restore failed.
                # Anything short of that proof
                # sends no reopen: it could
                # reverse a closure the operator
                # made after this restore.
                restore_at = _epoch(
                    (closed_reply or {}).get("closed_at")
                    if isinstance(closed_reply, dict) else None)
                # The restore's own close event,
                # identified separately: the one
                # closed event at the reply's
                # stamp, standing last. Timestamp
                # proximity alone does not prove
                # the last event is this restore's
                # close — an operator who
                # reopened and reclosed within
                # the same second leaves a
                # successor closure there. A
                # reopen after the restore's
                # close, or two closes in its
                # window, refuses the repair.
                restore_closes = [idx for idx, (at, kind) in enumerate(sequence)
                                  if kind == "closed" and restore_at is not None
                                  and abs(at - restore_at) <= 1]
                if (complete and len(candidates) == 1
                        and restore_at is not None
                        and len(restore_closes) == 1
                        and restore_closes[0] == len(sequence) - 1
                        and any(kind == "reopened"
                                for _at, kind in
                                sequence[candidates[0] + 1:restore_closes[0]])):
                    budget_spent_5122 = _spend_correction()
                    try:
                        repair_reply = (gh.reopen_issue(owner, name, number) if budget_spent_5122 else None)
                    except Exception:  # noqa: BLE001 - reported below
                        repair_reply = None
                    repaired = (isinstance(repair_reply, dict)
                                and repair_reply.get("state") == "open")
                    repair_back = None
                    if not repaired or _corrective_witness(
                            repair_reply, None) is None:
                        try:
                            repair_back = gh.issue(owner, name, number)
                        except Exception:  # noqa: BLE001 - unconfirmed is an answer
                            repair_back = None
                        repaired = repaired or (budget_spent_5122 and
                            isinstance(repair_back, dict)
                            and repair_back.get("state") == "open")
                    if not repaired:
                        return False, _fresh_state(), None
                    _forget_issues()
                    _record("reopen-issue", repo, False, number,
                            url=((repair_reply.get("html_url")
                                  if isinstance(repair_reply, dict)
                                  else None)
                                 or (repair_back.get("html_url")
                                     if isinstance(repair_back, dict)
                                     else None)))
                    # The repair PATCH is itself
                    # unconditional: a maintainer
                    # who reopened and closed again
                    # after the scan and before
                    # this PATCH had their successor
                    # closure reversed by it.
                    # Attribute the final write
                    # from a fresh scan, dated only
                    # by the repair reply's own
                    # stamp, before claiming the
                    # open state it stands in.
                    repair_stamp = (repair_reply.get("updated_at")
                                    if isinstance(repair_reply, dict) else None)
                    repair_witness: Json | None = None
                    if isinstance(repair_reply, dict) and _valid_witness(
                            repair_reply.get("title"),
                            repair_reply.get("updated_at")):
                        repair_witness = repair_reply
                    elif (isinstance(repair_back, dict)
                            and repair_back.get("state") == "open"
                            and repair_back.get("updated_at") == repair_stamp
                            and _valid_witness(repair_back.get("title"),
                                               repair_back.get("updated_at"))):
                        repair_witness = repair_back
                    repair_at = _epoch(repair_stamp)
                    verdict = "unproven"
                    if repair_at is not None:
                        rescanned, rescan_complete = _scan_sequence()
                        repair_candidates = [
                            idx for idx, (at, kind) in enumerate(rescanned)
                            if kind == "reopened" and abs(at - repair_at) <= 1]
                        if (rescan_complete and len(repair_candidates) == 1
                                and not any(kind == "closed" for _at, kind in
                                            rescanned[repair_candidates[0] + 1:])):
                            preceding = None
                            for idx in range(repair_candidates[0] - 1, -1, -1):
                                if rescanned[idx][1] == "closed":
                                    preceding = rescanned[idx][0]
                                    break
                            rescanned_restores = [
                                idx for idx, (at, kind) in enumerate(rescanned)
                                if kind == "closed"
                                and abs(at - restore_at) <= 1]
                            if preceding is not None:
                                if (abs(preceding - restore_at) <= 1
                                        and len(rescanned_restores) == 1):
                                    verdict = "restore"
                                elif abs(preceding - restore_at) > 1:
                                    verdict = "successor"
                    if verdict == "restore":
                        return False, "open", repair_witness
                    if verdict == "successor" and repair_witness is not None:
                        # Restore the successor
                        # closure once, bound to
                        # the repair witness, and
                        # verify the standing close
                        # against a final scan; any
                        # further race answers
                        # unconfirmed, never another
                        # PATCH on a guess. The
                        # close itself is a write
                        # by number, so a maintainer
                        # who establishes a newer
                        # open state after the
                        # standing read would have
                        # it closed by this PATCH: a
                        # fresh scan immediately
                        # before the PATCH must show
                        # the repair reopen still
                        # standing last, with no
                        # intervening event after
                        # it, or the close is
                        # refused and the repair
                        # witness handed off.
                        try:
                            standing = gh.issue(owner, name, number)
                        except Exception:  # noqa: BLE001 - cannot bind the close
                            standing = None
                        if not (isinstance(standing, dict)
                                and standing.get("state") == "open"
                                and standing.get("title") == repair_witness.get("title")
                                and standing.get("updated_at") == repair_witness.get("updated_at")):
                            return False, _fresh_state(), repair_witness
                        prescan, prescan_complete = _scan_sequence()
                        prescan_candidates = [
                            idx for idx, (at, kind) in enumerate(prescan)
                            if kind == "reopened"
                            and repair_at is not None
                            and abs(at - repair_at) <= 1]
                        if not (prescan_complete
                                and len(prescan_candidates) == 1
                                and prescan_candidates[0] == len(prescan) - 1):
                            return False, _fresh_state(), repair_witness
                        # The scan keeps only closed
                        # and reopened events, so a
                        # retitle during it is
                        # invisible there: re-read
                        # the witness immediately
                        # before the PATCH, or the
                        # close by number lands on
                        # an issue the witness no
                        # longer names.
                        try:
                            standing = gh.issue(owner, name, number)
                        except Exception:  # noqa: BLE001 - cannot bind the close
                            standing = None
                        if not (isinstance(standing, dict)
                                and standing.get("state") == "open"
                                and standing.get("title") == repair_witness.get("title")
                                and standing.get("updated_at") == repair_witness.get("updated_at")):
                            return False, _fresh_state(), repair_witness
                        budget_spent_5259 = _spend_correction()
                        try:
                            successor_reply = (gh.close_issue(owner, name, number) if budget_spent_5259 else None)
                        except Exception:  # noqa: BLE001 - reported below
                            successor_reply = None
                        successor_reply_confirmed = (
                            isinstance(successor_reply, dict)
                            and successor_reply.get("state") == "closed")
                        if successor_reply_confirmed:
                            _forget_issues()
                        try:
                            successor_back = gh.issue(owner, name, number)
                        except Exception:  # noqa: BLE001 - unconfirmed is an answer
                            successor_back = None
                        successor_confirmed = successor_reply_confirmed
                        if (isinstance(successor_back, dict)
                                and isinstance(successor_back.get("state"), str)
                                and successor_back.get("state")):
                            successor_confirmed = budget_spent_5259 and successor_back.get("state") == "closed"
                        if not successor_confirmed:
                            return False, _fresh_state(), repair_witness
                        if not successor_reply_confirmed:
                            _forget_issues()
                        # The close is confirmed:
                        # record it now, before the
                        # attribution scan, so a
                        # restart in that interval
                        # still leaves the ledger
                        # naming the write that
                        # landed.
                        _record("close-issue", repo, False, number,
                                url=((successor_reply.get("html_url")
                                      if isinstance(successor_reply, dict)
                                      else None)
                                     or witness_source.get("html_url")))
                        successor_title = (successor_reply.get("title")
                                           if isinstance(successor_reply, dict)
                                           else None)
                        successor_at = _epoch(
                            (successor_reply or {}).get("closed_at")
                            if isinstance(successor_reply, dict) else None)
                        if isinstance(successor_title, str) and successor_title \
                                and successor_title != repair_witness.get("title"):
                            # The reply itself carries
                            # another title: a retitle
                            # landed between the last
                            # witness read and the
                            # PATCH, so this close
                            # closed an issue the
                            # witness no longer names.
                            # Reopen it once and hand
                            # off unconfirmed — but
                            # only while this close is
                            # still the standing
                            # closure: a maintainer
                            # who reopens and recloses
                            # after the readback would
                            # have their closure
                            # reversed by an
                            # unconditional reopen, so
                            # the standing state is
                            # re-read against this
                            # close's own reply and
                            # the sequence rescanned
                            # immediately before the
                            # PATCH, and the reopen is
                            # attributed afterward.
                            try:
                                retitle_standing = gh.issue(
                                    owner, name, number)
                            except Exception:  # noqa: BLE001 - cannot bind the reopen
                                retitle_standing = None
                            if not (isinstance(retitle_standing, dict)
                                    and retitle_standing.get("state") == "closed"
                                    and retitle_standing.get("title")
                                    == successor_title
                                    and retitle_standing.get("closed_at")
                                    == (successor_reply.get("closed_at")
                                        if isinstance(successor_reply, dict)
                                        else None)):
                                return False, _fresh_state(), repair_witness
                            retitle_prescan, retitle_prescan_ok = \
                                _scan_sequence()
                            retitle_closes = [
                                idx for idx, (at, kind)
                                in enumerate(retitle_prescan)
                                if kind == "closed"
                                and successor_at is not None
                                and abs(at - successor_at) <= 1]
                            if not (retitle_prescan_ok
                                    and len(retitle_closes) == 1
                                    and retitle_closes[0]
                                    == len(retitle_prescan) - 1):
                                return False, _fresh_state(), repair_witness
                            budget_spent_5353 = _spend_correction()
                            try:
                                retitle_reply = (gh.reopen_issue(
                                    owner, name, number) if budget_spent_5353 else None)
                            except Exception:  # noqa: BLE001 - reported below
                                retitle_reply = None
                            retitle_reopened = (
                                isinstance(retitle_reply, dict)
                                and retitle_reply.get("state") == "open")
                            retitle_back = None
                            if not retitle_reopened or _corrective_witness(
                                    retitle_reply, None) is None:
                                try:
                                    retitle_back = gh.issue(
                                        owner, name, number)
                                except Exception:  # noqa: BLE001 - unconfirmed is an answer
                                    retitle_back = None
                                retitle_reopened = retitle_reopened or (budget_spent_5353 and
                                    isinstance(retitle_back, dict)
                                    and retitle_back.get("state") == "open")
                            if not retitle_reopened:
                                return False, _fresh_state(), repair_witness
                            _forget_issues()
                            _record("reopen-issue", repo, False, number,
                                    url=((retitle_reply.get("html_url")
                                          if isinstance(retitle_reply, dict)
                                          else None)
                                         or (retitle_back.get("html_url")
                                             if isinstance(retitle_back, dict)
                                             else None)))
                            retitle_stamp = (
                                retitle_reply.get("updated_at")
                                if isinstance(retitle_reply, dict)
                                else None)
                            retitle_witness = _corrective_witness(
                                retitle_reply, retitle_back)
                            retitle_at = _epoch(retitle_stamp)
                            retitle_attributed = False
                            retitle_preceding = None
                            retitle_verify_complete = False
                            retitle_candidates: list[int] = []
                            retitle_verify: list[tuple[float, str]] = []
                            if retitle_at is not None:
                                retitle_verify, retitle_verify_complete = \
                                    _scan_sequence()
                                retitle_candidates = [
                                    idx for idx, (at, kind)
                                    in enumerate(retitle_verify)
                                    if kind == "reopened"
                                    and abs(at - retitle_at) <= 1]
                                if (retitle_verify_complete
                                        and len(retitle_candidates) == 1
                                        and not any(
                                            kind == "closed"
                                            for _at, kind in retitle_verify[
                                                retitle_candidates[0] + 1:])):
                                    for idx in range(
                                            retitle_candidates[0] - 1, -1, -1):
                                        if retitle_verify[idx][1] == "closed":
                                            retitle_preceding = \
                                                retitle_verify[idx][0]
                                            break
                                    retitle_verify_closes = [
                                        idx for idx, (at, kind)
                                        in enumerate(retitle_verify)
                                        if kind == "closed"
                                        and successor_at is not None
                                        and abs(at - successor_at) <= 1]
                                    retitle_attributed = (
                                        retitle_preceding is not None
                                        and successor_at is not None
                                        and abs(retitle_preceding
                                                - successor_at) <= 1
                                        and len(retitle_verify_closes) == 1)
                            if retitle_attributed:
                                # The open state standing
                                # is this reopen's, so
                                # the handoff carries
                                # its witness — the
                                # retitle reply's title
                                # and stamp recovery
                                # can match — never the
                                # repair witness naming
                                # the title and stamp
                                # this reopen replaced.
                                return (False, _fresh_state(),
                                        retitle_witness
                                        if retitle_witness is not None
                                        else repair_witness)
                            if (retitle_at is not None
                                    and retitle_verify_complete
                                    and len(retitle_candidates) == 1
                                    and not any(
                                        kind == "closed"
                                        for _at, kind in retitle_verify[
                                            retitle_candidates[0] + 1:])
                                    and retitle_preceding is not None
                                    and successor_at is not None
                                    and abs(retitle_preceding
                                            - successor_at) > 1
                                    and retitle_witness is not None):
                                # The reopen reversed a
                                # maintainer closure
                                # made after this close,
                                # and the scan proves
                                # the open state
                                # standing is this
                                # reopen's: restore
                                # their closure once,
                                # bound to the reopen
                                # witness and
                                # attributed against
                                # its own stamp, or
                                # hand off.
                                try:
                                    retitle_current = gh.issue(
                                        owner, name, number)
                                except Exception:  # noqa: BLE001 - cannot bind the close
                                    retitle_current = None
                                if (isinstance(retitle_current, dict)
                                        and retitle_current.get("state")
                                        == "open"
                                        and retitle_current.get("title")
                                        == retitle_witness.get("title")
                                        and retitle_current.get("updated_at")
                                        == retitle_witness.get("updated_at")):
                                    # The witness read
                                    # alone cannot bind
                                    # this close: a
                                    # maintainer who
                                    # establishes a newer
                                    # open state after it
                                    # would have it closed
                                    # by this PATCH, so
                                    # the sequence is
                                    # rescanned
                                    # immediately before
                                    # the PATCH and must
                                    # still show this
                                    # reopen standing
                                    # last, the one
                                    # reopened event at
                                    # its stamp.
                                    retitle_prescan2, retitle_prescan2_ok = \
                                        _scan_sequence()
                                    retitle_reopens = [
                                        idx for idx, (at, kind)
                                        in enumerate(retitle_prescan2)
                                        if kind == "reopened"
                                        and abs(at - retitle_at) <= 1]
                                    if not (retitle_prescan2_ok
                                            and len(retitle_reopens) == 1
                                            and retitle_reopens[0]
                                            == len(retitle_prescan2) - 1):
                                        return (False, _fresh_state(),
                                                retitle_witness)
                                    budget_spent_5509 = _spend_correction()
                                    try:
                                        retitle_restore_reply = \
                                            (gh.close_issue(
                                                owner, name, number) if budget_spent_5509 else None)
                                    except Exception:  # noqa: BLE001 - reported below
                                        retitle_restore_reply = None
                                    retitle_restore_confirmed = (
                                        isinstance(retitle_restore_reply, dict)
                                        and retitle_restore_reply.get("state")
                                        == "closed")
                                    if retitle_restore_confirmed:
                                        _forget_issues()
                                    try:
                                        retitle_restore_back = gh.issue(
                                            owner, name, number)
                                    except Exception:  # noqa: BLE001 - unconfirmed is an answer
                                        retitle_restore_back = None
                                    if (isinstance(retitle_restore_back, dict)
                                            and isinstance(
                                                retitle_restore_back.get("state"),
                                                str)
                                            and retitle_restore_back.get("state")):
                                        retitle_restore_confirmed = (budget_spent_5509 and
                                            retitle_restore_back.get("state")
                                            == "closed")
                                    if retitle_restore_confirmed:
                                        if not (
                                                isinstance(
                                                    retitle_restore_reply, dict)
                                                and retitle_restore_reply.get(
                                                    "state") == "closed"):
                                            _forget_issues()
                                        _record(
                                            "close-issue", repo, False, number,
                                            url=((retitle_restore_reply.get(
                                                "html_url")
                                                if isinstance(
                                                    retitle_restore_reply, dict)
                                                else None)
                                                or witness_source.get(
                                                    "html_url")))
                                        retitle_restore_title = (
                                            retitle_restore_reply.get("title")
                                            if isinstance(
                                                retitle_restore_reply, dict)
                                            else None)
                                        if (isinstance(retitle_restore_title, str)
                                                and retitle_restore_title
                                                and retitle_restore_title
                                                != retitle_witness.get("title")):
                                            # The restore
                                            # close landed
                                            # on a retitled
                                            # issue: undo
                                            # it with an
                                            # attributed
                                            # reopen while
                                            # it still
                                            # stands, or
                                            # hand off.
                                            compensated, comp_witness = \
                                                _compensate_retitled_close(
                                                    retitle_restore_reply)
                                            if compensated:
                                                return (False, _fresh_state(),
                                                        comp_witness
                                                        if comp_witness
                                                        is not None
                                                        else retitle_witness)
                                        retitle_restore_at = _epoch(
                                            (retitle_restore_reply or {}).get(
                                                "closed_at")
                                            if isinstance(
                                                retitle_restore_reply, dict)
                                            else None)
                                        retitle_check, \
                                            retitle_check_complete = \
                                            _scan_sequence()
                                        retitle_check_closes = [
                                            idx for idx, (at, kind)
                                            in enumerate(retitle_check)
                                            if kind == "closed"
                                            and retitle_restore_at is not None
                                            and abs(at - retitle_restore_at)
                                            <= 1]
                                        if (retitle_check_complete
                                                and len(retitle_check_closes)
                                                == 1
                                                and retitle_check_closes[0]
                                                == len(retitle_check) - 1
                                                and retitle_check_closes[0] > 0
                                                and retitle_check[
                                                    retitle_check_closes[0] - 1][1]
                                                == "reopened"
                                                and abs(retitle_check[
                                                    retitle_check_closes[0] - 1][0]
                                                    - retitle_at) <= 1):
                                            return False, "closed", None
                            # The reopen landed but
                            # its attribution stayed
                            # unproven: the open
                            # state standing is
                            # still this reopen's,
                            # so the handoff
                            # carries its witness
                            # when the reply
                            # yielded a usable one.
                            return (False, _fresh_state(),
                                    retitle_witness
                                    if retitle_witness is not None
                                    else repair_witness)
                        final, final_complete = _scan_sequence()
                        final_candidates = [
                            idx for idx, (at, kind) in enumerate(final)
                            if kind == "reopened"
                            and repair_at is not None
                            and abs(at - repair_at) <= 1]
                        our_closes = [
                            idx for idx, (at, kind) in enumerate(final)
                            if kind == "closed"
                            and successor_at is not None
                            and abs(at - successor_at) <= 1]
                        if not (final_complete and len(final_candidates) == 1
                                and len(our_closes) == 1
                                and our_closes[0] == len(final) - 1
                                and our_closes[0] > final_candidates[0]):
                            return False, _fresh_state(), None
                        between = final[final_candidates[0] + 1:our_closes[0]]
                        if between and not any(
                                kind == "reopened" for _at, kind in between):
                            return False, _fresh_state(), None
                        if not between:
                            return False, "closed", None
                        # A maintainer reopened
                        # after the repair reopen
                        # and before this close, so
                        # the close reversed their
                        # newer open state: reopen
                        # it once, attributed
                        # against this close's own
                        # stamp, and hand off the
                        # corrective reopen's
                        # witness. Anything short
                        # of that attribution
                        # answers unconfirmed with
                        # no further PATCH. The
                        # ledger write above sits
                        # between the final scan
                        # and this PATCH: a
                        # maintainer who reopens
                        # and recloses in that gap
                        # would have their closure
                        # reversed by an
                        # unconditional reopen, so
                        # the sequence is rescanned
                        # immediately before the
                        # PATCH and must still show
                        # this close standing last,
                        # the one closed event at
                        # its stamp.
                        rescan, rescan_ok = _scan_sequence()
                        rescan_closes = [
                            idx for idx, (at, kind) in enumerate(rescan)
                            if kind == "closed"
                            and successor_at is not None
                            and abs(at - successor_at) <= 1]
                        if not (rescan_ok and len(rescan_closes) == 1
                                and rescan_closes[0] == len(rescan) - 1):
                            return False, _fresh_state(), repair_witness
                        budget_spent_5676 = _spend_correction()
                        try:
                            reopen_reply = (gh.reopen_issue(owner, name, number) if budget_spent_5676 else None)
                        except Exception:  # noqa: BLE001 - reported below
                            reopen_reply = None
                        reopened = (isinstance(reopen_reply, dict)
                                    and reopen_reply.get("state") == "open")
                        reopen_back = None
                        if not reopened or _corrective_witness(
                                reopen_reply, None) is None:
                            try:
                                reopen_back = gh.issue(owner, name, number)
                            except Exception:  # noqa: BLE001 - unconfirmed is an answer
                                reopen_back = None
                            reopened = reopened or (budget_spent_5676 and
                                isinstance(reopen_back, dict)
                                and reopen_back.get("state") == "open")
                        if not reopened:
                            return False, _fresh_state(), None
                        _forget_issues()
                        _record("reopen-issue", repo, False, number,
                                url=((reopen_reply.get("html_url")
                                      if isinstance(reopen_reply, dict)
                                      else None)
                                     or (reopen_back.get("html_url")
                                         if isinstance(reopen_back, dict)
                                         else None)))
                        reopen_stamp = (reopen_reply.get("updated_at")
                                        if isinstance(reopen_reply, dict)
                                        else None)
                        reopen_witness: Json | None = None
                        if isinstance(reopen_reply, dict) and _valid_witness(
                                reopen_reply.get("title"),
                                reopen_reply.get("updated_at")):
                            reopen_witness = reopen_reply
                        elif (isinstance(reopen_back, dict)
                                and reopen_back.get("state") == "open"
                                and reopen_back.get("updated_at") == reopen_stamp
                                and _valid_witness(reopen_back.get("title"),
                                                   reopen_back.get("updated_at"))):
                            reopen_witness = reopen_back
                        reopen_at = _epoch(reopen_stamp)
                        attributed = False
                        if reopen_at is not None:
                            verify, verify_complete = _scan_sequence()
                            verify_candidates = [
                                idx for idx, (at, kind) in enumerate(verify)
                                if kind == "reopened"
                                and abs(at - reopen_at) <= 1]
                            if (verify_complete
                                    and len(verify_candidates) == 1
                                    and not any(
                                        kind == "closed" for _at, kind in
                                        verify[verify_candidates[0] + 1:])):
                                preceding = None
                                for idx in range(
                                        verify_candidates[0] - 1, -1, -1):
                                    if verify[idx][1] == "closed":
                                        preceding = verify[idx][0]
                                        break
                                verify_closes = [
                                    idx for idx, (at, kind)
                                    in enumerate(verify)
                                    if kind == "closed"
                                    and abs(at - successor_at) <= 1]
                                attributed = (
                                    preceding is not None
                                    and abs(preceding - successor_at) <= 1
                                    and len(verify_closes) == 1)
                        if attributed:
                            return False, "open", reopen_witness
                        if (reopen_at is not None and verify_complete
                                and len(verify_candidates) == 1
                                and not any(
                                    kind == "closed" for _at, kind in
                                    verify[verify_candidates[0] + 1:])
                                and preceding is not None
                                and successor_at is not None
                                and abs(preceding - successor_at) > 1
                                and reopen_witness is not None):
                            # The reopen reversed a
                            # maintainer closure made
                            # after this close, and
                            # the scan proves the
                            # open state standing is
                            # this reopen's: restore
                            # their closure once,
                            # bound to the reopen
                            # witness and attributed
                            # against its own stamp,
                            # or hand off.
                            try:
                                current = gh.issue(owner, name, number)
                            except Exception:  # noqa: BLE001 - cannot bind the close
                                current = None
                            if (isinstance(current, dict)
                                    and current.get("state") == "open"
                                    and current.get("title") == reopen_witness.get("title")
                                    and current.get("updated_at") == reopen_witness.get("updated_at")):
                                # The witness read
                                # alone cannot bind
                                # this final close: a
                                # maintainer who
                                # establishes a newer
                                # open state after it
                                # would have it
                                # closed by this
                                # PATCH, and a
                                # post-write scan
                                # rejecting attribution
                                # would leave that
                                # close in place. The
                                # sequence is
                                # rescanned
                                # immediately before
                                # the PATCH and must
                                # still show this
                                # reopen standing
                                # last, the one
                                # reopened event at
                                # its stamp.
                                restore_prescan, restore_prescan_ok = \
                                    _scan_sequence()
                                restore_reopens = [
                                    idx for idx, (at, kind)
                                    in enumerate(restore_prescan)
                                    if kind == "reopened"
                                    and abs(at - reopen_at) <= 1]
                                if not (restore_prescan_ok
                                        and len(restore_reopens) == 1
                                        and restore_reopens[0]
                                        == len(restore_prescan) - 1):
                                    return (False, _fresh_state(),
                                            reopen_witness)
                                budget_spent_5810 = _spend_correction()
                                try:
                                    restore_reply = (gh.close_issue(
                                        owner, name, number) if budget_spent_5810 else None)
                                except Exception:  # noqa: BLE001 - reported below
                                    restore_reply = None
                                restore_confirmed = (
                                    isinstance(restore_reply, dict)
                                    and restore_reply.get("state") == "closed")
                                if restore_confirmed:
                                    _forget_issues()
                                try:
                                    restore_back = gh.issue(
                                        owner, name, number)
                                except Exception:  # noqa: BLE001 - unconfirmed is an answer
                                    restore_back = None
                                if (isinstance(restore_back, dict)
                                        and isinstance(
                                            restore_back.get("state"), str)
                                        and restore_back.get("state")):
                                    restore_confirmed = (budget_spent_5810 and
                                        restore_back.get("state") == "closed")
                                if restore_confirmed:
                                    if not (isinstance(restore_reply, dict)
                                            and restore_reply.get("state") == "closed"):
                                        _forget_issues()
                                    _record(
                                        "close-issue", repo, False, number,
                                        url=((restore_reply.get("html_url")
                                              if isinstance(restore_reply, dict)
                                              else None)
                                             or witness_source.get("html_url")))
                                    restore_title = (
                                        restore_reply.get("title")
                                        if isinstance(restore_reply, dict)
                                        else None)
                                    if (isinstance(restore_title, str)
                                            and restore_title
                                            and restore_title
                                            != reopen_witness.get("title")):
                                        # The restore
                                        # close landed
                                        # on a retitled
                                        # issue: undo
                                        # it with an
                                        # attributed
                                        # reopen while
                                        # it still
                                        # stands, or
                                        # hand off.
                                        compensated, comp_witness = \
                                            _compensate_retitled_close(
                                                restore_reply)
                                        if compensated:
                                            return (False, _fresh_state(),
                                                    comp_witness
                                                    if comp_witness is not None
                                                    else reopen_witness)
                                    restore_at = _epoch(
                                        (restore_reply or {}).get("closed_at")
                                        if isinstance(restore_reply, dict)
                                        else None)
                                    check, check_complete = _scan_sequence()
                                    check_closes = [
                                        idx for idx, (at, kind)
                                        in enumerate(check)
                                        if kind == "closed"
                                        and restore_at is not None
                                        and abs(at - restore_at) <= 1]
                                    if (check_complete
                                            and len(check_closes) == 1
                                            and check_closes[0] == len(check) - 1
                                            and check_closes[0] > 0
                                            and check[check_closes[0] - 1][1] == "reopened"
                                            and abs(check[check_closes[0] - 1][0]
                                                    - reopen_at) <= 1):
                                        return False, "closed", None
                        return False, _fresh_state(), reopen_witness
                    # The repair reopen was sent
                    # but its attribution stayed
                    # unproven: the open state
                    # standing is still the
                    # repair's, so hand off its
                    # witness when the reply
                    # yielded a usable one
                    # instead of letting the
                    # caller persist the stale
                    # corrective witness recovery
                    # could never match. A
                    # witness supports only a
                    # handoff, never a PATCH.
                    return False, _fresh_state(), repair_witness
                if isinstance(patch_title, str) and patch_title \
                        and patch_title != witness_source.get("title"):
                    # The restoring close's
                    # reply names another
                    # title: it closed an
                    # issue the witness no
                    # longer names. Record
                    # the confirmed close,
                    # then undo it with an
                    # attributed reopen
                    # while it still stands
                    # — never an
                    # unconditional reopen,
                    # which would reverse a
                    # newer maintainer
                    # closure — or hand off
                    # with the close in
                    # place.
                    _record("close-issue", repo, False, number,
                            url=witness_source.get("html_url"))
                    _forget_issues()
                    compensated, comp_witness = \
                        _compensate_retitled_close(closed_reply)
                    if compensated:
                        return False, _fresh_state(), comp_witness
                    return False, "closed", None
                if not complete or len(candidates) != 1 or any(
                        kind == "reopened"
                        for _at, kind in sequence[candidates[0] + 1:]):
                    return False, "closed", None
                if not isinstance(patch_title, str) or not patch_title:
                    if not (isinstance(back, dict)
                            and back.get("title") == witness_source.get("title")):
                        return False, "closed", None
                _record("close-issue", repo, False, number,
                        url=witness_source.get("html_url"))
                _forget_issues()
                return True, "closed", None

            def _attribute_corrective(reopened_reply: Any, back: Any,
                                      close_reply: Any) -> str:
                # Which closure the corrective
                # reopen reversed, read from the
                # event sequence against the
                # compensating close's own stamp,
                # as the ordinary undo attributes
                # its reopen. Only the PATCH
                # reply's own stamp dates the
                # reopen: a fallback GET shows
                # the latest state, so an
                # operator who closed and
                # reopened between the reply and
                # the GET would lend the verdict
                # their reopen and the restore
                # would close their open state.
                # Without the reply's stamp the
                # verdict is unproven and the
                # caller hands off with no
                # restore close sent.
                stamp = (reopened_reply.get("updated_at")
                         if isinstance(reopened_reply, dict) else None)
                return _reopen_closure_verdict(
                    gh, owner, name, number,
                    (close_reply or {}).get("closed_at")
                    if isinstance(close_reply, dict) else None, stamp)

            if witness is not None:
                # The compensation closes only the open
                # state this reopen made: the issue is
                # read again and must still stand open,
                # at the witness's own update stamp,
                # under the witness's own title, and
                # out of the family. The stamp alone
                # does not carry the classification — an
                # operator who restored the ask's title
                # can leave the stamp unchanged — and
                # the family alone does not carry the
                # witness: an operator who swapped one
                # out-of-family title for another at
                # the same stamp has edited the issue
                # since the witness, and closing over
                # that edit would overwrite it. A
                # missing stamp on either side matches
                # nothing, since two absent stamps are
                # not evidence of one moment. An
                # operator who closed and reopened the
                # repurposed issue since the witness
                # owns the open state now, and closing
                # it would overwrite their decision, so
                # the undo answers unconfirmed instead.
                if _valid_witness(patched.get("title"), patched.get("updated_at")):
                    _record_reopen_witness(repo, number, survivor,
                                           patched["title"], patched["updated_at"])
                try:
                    current = gh.issue(owner, name, number)
                except Exception:  # noqa: BLE001 - cannot attribute the open state; do not close on a guess
                    return _compensation_owed(target_state="unknown")
                stamp = witness.get("updated_at")
                if (current is None or current.get("state") != "open"
                        or not isinstance(stamp, str) or not stamp
                        or current.get("updated_at") != stamp
                        or current.get("title") != witness.get("title")
                        or not _out_of_family(current)):
                    return _compensation_owed(
                        target_state=(current.get("state")
                                      if isinstance(current, dict)
                                      and isinstance(current.get("state"), str)
                                      else "unknown"))
                budget_spent_6008 = _spend_correction()
                try:
                    closed_reply = (gh.close_issue(owner, name, number) if budget_spent_6008 else None)
                except Exception:  # noqa: BLE001 - reported below; the caller re-lists
                    return _compensation_owed({"restore_failed": True}, target_state="unknown")
                # The compensation counts only when the
                # close is confirmed, by its reply or a
                # readback: recording a restore GitHub
                # never confirmed would claim the issue
                # stands closed while it may still stand
                # open under the retitle.
                confirmed = (isinstance(closed_reply, dict)
                             and closed_reply.get("state") == "closed")
                reply_confirmed = confirmed
                if reply_confirmed:
                    # The PATCH reply itself
                    # confirms the close landed: a
                    # listing read in the gap
                    # before the readback can cache
                    # closed, so the listing is
                    # invalidated now, before the
                    # readback decides confirmed.
                    _forget_issues()
                try:
                    back = gh.issue(owner, name, number)
                except Exception:  # noqa: BLE001 - unconfirmed is an answer the caller acts on
                    back = None
                if (isinstance(back, dict) and isinstance(back.get("state"), str)
                        and back.get("state")):
                    confirmed = budget_spent_6008 and back.get("state") == "closed"
                    observed = back["state"]
                else:
                    observed = "closed" if confirmed else "unknown"
                if not confirmed:
                    # The readback did not confirm the compensation, but a
                    # usable one did confirm the target's state: report
                    # what it showed ("open") beside the failure, and
                    # keep "unknown" only for a read that failed or
                    # carries no usable state.
                    return _compensation_owed({"restore_failed": True, **({"correction_budget_exhausted": True} if not budget_spent_6008 else {})}, target_state=observed)
                if not reply_confirmed:
                    # The readback confirmed a
                    # close the reply never did:
                    # the cached listing is stale
                    # from here on whatever
                    # attribution decides.
                    _forget_issues()
                # Landing is not attribution: the
                # guard read above cannot serialize
                # an operator edit that lands after
                # it and before this PATCH, and the
                # PATCH closes by number whatever
                # open state stands then. Attribute
                # the landed close before claiming
                # the restore, as the replaced
                # closure's restore attributes its
                # own. A retitle leaves no
                # close/reopen event, so the title
                # witness is the close PATCH's own
                # reply: it carries the title the
                # issue stood under when the close
                # landed. A title changed only in
                # the readback cannot be dated to
                # before the close, so without the
                # reply's witness a differing
                # readback title is unproven, never
                # an intervention to undo. The
                # event sequence must also show no
                # reopened event after this reopen
                # (an operator who closed and
                # reopened after the guard read
                # owns the open state this close
                # just closed). An intervening edit
                # is restored by reopening; an
                # unreadable witness is unproven,
                # never a claimed restore.
                def _epoch(stamp: Any) -> float | None:
                    if not isinstance(stamp, str):
                        return None
                    try:
                        parsed = datetime.fromisoformat(
                            stamp.replace("Z", "+00:00"))
                    except ValueError:
                        return None
                    return (parsed.timestamp()
                            if parsed.tzinfo is not None else None)

                def _events() -> tuple[list[tuple[float, str]], bool]:
                    sequence: list[tuple[float, str]] = []
                    for page in range(1, 101):
                        try:
                            batch = gh.call(
                                "GET",
                                f"/repos/{owner}/{name}/issues/{number}/events",
                                query=(("per_page", "100"),
                                       ("page", str(page))))
                        except Exception:  # noqa: BLE001 - unproven stays an answer
                            return sequence, False
                        if not isinstance(batch, list):
                            return sequence, False
                        for event in batch:
                            if not isinstance(event, dict):
                                continue
                            kind = event.get("event")
                            if kind not in ("closed", "reopened"):
                                continue
                            at = _epoch(event.get("created_at"))
                            if at is None:
                                return sequence, False
                            sequence.append((at, kind))
                        if len(batch) < 100:
                            return sequence, True
                    return sequence, False

                patch_title = (closed_reply.get("title")
                               if isinstance(closed_reply, dict) else None)
                title_at_close = (patch_title if isinstance(patch_title, str)
                                  and patch_title else None)
                intervened: bool | None = None
                if title_at_close is not None and title_at_close != witness.get("title"):
                    intervened = True
                else:
                    stamp_at = _epoch(witness.get("updated_at"))
                    sequence, complete = _events()
                    if complete and stamp_at is not None:
                        candidates = [idx for idx, (at, kind) in enumerate(sequence)
                                      if kind == "reopened"
                                      and abs(at - stamp_at) <= 1]
                        if len(candidates) == 1:
                            intervened = any(
                                kind == "reopened"
                                for _at, kind in sequence[candidates[0] + 1:])
                            if intervened is False and title_at_close is None and not (
                                    isinstance(back, dict)
                                    and back.get("title") == witness.get("title")):
                                # No title witness at
                                # the close and none in
                                # the readback either:
                                # the events alone
                                # cannot prove the
                                # title never moved.
                                intervened = None
                if intervened is False:
                    _record("close-issue", repo, False, number, url=witness.get("html_url"))
                    _forget_issues()
                    return {**base, "reopened": True, "undo_unconfirmed": True,
                            "classification_changed": True, "reclosed": True}
                if intervened is True:
                    # The corrective reopen is its
                    # own write, bound to the state
                    # standing when it is sent, not
                    # to the attribution above: an
                    # operator who reopened and
                    # reclosed after the close
                    # landed owns the closure
                    # standing now, and reopening
                    # by number would reverse it.
                    # Re-read the issue and its
                    # events: the standing closure
                    # must still be this close —
                    # the closed event at the close
                    # reply's stamp, with no
                    # reopened event after it —
                    # before the reopen is sent. An
                    # issue already open needs no
                    # reopen; anything unproven
                    # sends none.
                    try:
                        standing = gh.issue(owner, name, number)
                    except Exception:  # noqa: BLE001 - unproven sends no reopen
                        standing = None
                    if isinstance(standing, dict) and standing.get("state") == "open":
                        return _compensation_owed(target_state="open")
                    # The closure is identified by
                    # its own stamp: the closed
                    # event stands at the reply's
                    # closed_at, while updated_at
                    # can drift past it (a touch
                    # after the close landed) and
                    # would match no event. Only
                    # the PATCH reply's own stamp
                    # witnesses this close: the
                    # readback's closed_at can name
                    # an operator's later reclose,
                    # so without a usable reply
                    # stamp the standing closure
                    # stays unproven and the
                    # handoff is retained with no
                    # reopen sent.
                    close_stamp = _epoch(
                        (closed_reply or {}).get("closed_at")
                        if isinstance(closed_reply, dict) else None)
                    standing_is_ours = False
                    if (isinstance(standing, dict)
                            and standing.get("state") == "closed"
                            and close_stamp is not None):
                        sequence, complete = _events()
                        if complete:
                            closes = [idx for idx, (at, kind) in enumerate(sequence)
                                      if kind == "closed"
                                      and abs(at - close_stamp) <= 1]
                            standing_is_ours = (
                                len(closes) == 1 and not any(
                                    kind == "reopened"
                                    for _at, kind in sequence[closes[0] + 1:]))
                    if not standing_is_ours:
                        observed = (standing.get("state")
                                    if isinstance(standing, dict)
                                    and isinstance(standing.get("state"), str)
                                    and standing.get("state")
                                    else "unknown")
                        return _compensation_owed({"restore_failed": True},
                                                  target_state=observed)
                    # The readback that confirmed
                    # the compensating close must
                    # not survive into the
                    # corrective witness: it
                    # witnesses a closed state
                    # from before this PATCH.
                    back = None
                    budget_spent_6227 = _spend_correction()
                    try:
                        reopened_reply = (gh.reopen_issue(owner, name, number) if budget_spent_6227 else None)
                    except Exception:  # noqa: BLE001 - reported below; the caller re-lists
                        reopened_reply = None
                    reopened = (isinstance(reopened_reply, dict)
                                and reopened_reply.get("state") == "open")
                    if not reopened or _corrective_witness(
                            reopened_reply, None) is None:
                        try:
                            back = gh.issue(owner, name, number)
                        except Exception:  # noqa: BLE001 - unconfirmed is an answer
                            back = None
                        reopened = reopened or (budget_spent_6227 and
                            back is not None and back.get("state") == "open")
                    if reopened:
                        _forget_issues()
                        # The corrective reopen stands
                        # confirmed by the reply or the
                        # readback above: record its
                        # completion now, as every
                        # confirmed reopen does,
                        # whatever the attribution
                        # below decides — a return or
                        # a further repair must not
                        # leave a write this hand made
                        # out of the ledger.
                        _record("reopen-issue", repo, False, number,
                                url=((reopened_reply.get("html_url")
                                      if isinstance(reopened_reply, dict) else None)
                                     or (back.get("html_url")
                                         if isinstance(back, dict) else None)))
                        # Landing is not attribution:
                        # an operator who reopened
                        # and reclosed after the
                        # standing check owns the
                        # closure this PATCH just
                        # reversed. Attribute the
                        # corrective reopen against
                        # the compensating close's
                        # stamp, as the ordinary
                        # undo does, and restore a
                        # replaced closure instead
                        # of leaving it open.
                        corrective = _corrective_witness(reopened_reply, back)
                        verdict = _attribute_corrective(
                            reopened_reply, back, closed_reply)
                        if verdict == "ours":
                            return _compensation_owed(
                                target_state="open", witness_source=corrective)
                        if verdict == "replaced":
                            reclosed, state, repair_witness = (
                                _restore_operator_closure(corrective))
                            return _compensation_owed(
                                {"reclosed": True} if reclosed
                                else {"restore_failed": True},
                                target_state=state,
                                witness_source=(repair_witness
                                                if repair_witness is not None
                                                else corrective))
                        if verdict == "superseded":
                            return _compensation_owed(
                                target_state=_fresh_state(),
                                witness_source=corrective)
                        return _compensation_owed(
                            {"restore_failed": True},
                            target_state=_fresh_state(),
                            witness_source=corrective)
                    observed = (back.get("state")
                                if isinstance(back, dict)
                                and isinstance(back.get("state"), str)
                                and back.get("state")
                                else "unknown")
                    return _compensation_owed({"restore_failed": True, **({"correction_budget_exhausted": True} if corrections_left[0] <= 0 else {})},
                                              target_state=observed)
                return _compensation_owed({"restore_failed": True, **({"correction_budget_exhausted": True} if corrections_left[0] <= 0 else {})}, target_state=observed)
            if authorizing_closed_at is not None:
                # The binding read bound the PATCH to
                # the closure it named, but the PATCH
                # itself is unconditional: an operator
                # who reopened and reclosed between
                # that read and the PATCH, title
                # unchanged, would have their newer
                # closure opened by it, and the reply
                # would look like the expected repair.
                # The event sequence separates the
                # interleavings: only a reopen that
                # reversed the authorizing closure,
                # with no later close over it, is the
                # confirmed repair the success below
                # claims.
                reopen_stamp = patched.get("updated_at") or (
                    confirmed_by_read.get("updated_at") if confirmed_by_read else None)
                verdict = _reopen_closure_verdict(gh, owner, name, number,
                                                  authorizing_closed_at, reopen_stamp)
                if verdict != "ours":
                    seen = patched if _valid_witness(patched.get("title"),
                                                      patched.get("updated_at")) else confirmed_by_read
                    handoff: Json = {**base, "reopened": True, "undo_unconfirmed": True,
                                     "operator_handoff": True}
                    if seen is not None and _valid_witness(seen.get("title"), seen.get("updated_at")):
                        _record_reopen_witness(repo, number, survivor,
                                               seen["title"], seen["updated_at"])
                        handoff["reopen_witness_title"] = seen["title"]
                        handoff["reopen_witness_updated_at"] = seen["updated_at"]
                    if verdict == "replaced":
                        # The PATCH opened the operator's
                        # closure: restore it, confirmed,
                        # before answering — the open state
                        # this reopen made is this hand's
                        # to answer for, and leaving it
                        # would override the operator's
                        # decision. The restore closes
                        # only the open state the reopen
                        # witnessed: the event read and the
                        # witness record took time, and an
                        # operator who retitled the issue
                        # since the witness owns the open
                        # state now. The issue is read
                        # again and must still stand open
                        # under the witness's own title at
                        # its own update stamp, exactly as
                        # the older compensation binds its
                        # close; anything else hands off
                        # with no close sent.
                        try:
                            current = gh.issue(owner, name, number)
                        except Exception:  # noqa: BLE001 - cannot attribute the open state; do not close on a guess
                            current = None
                        if (seen is None
                                or not _valid_witness(seen.get("title"),
                                                      seen.get("updated_at"))
                                or current is None or current.get("state") != "open"
                                or current.get("title") != seen.get("title")
                                or current.get("updated_at") != seen.get("updated_at")):
                            state = (current.get("state")
                                     if isinstance(current, dict)
                                     and isinstance(current.get("state"), str)
                                     and current.get("state")
                                     else "unknown")
                            return {**handoff, "target_state": state}
                        budget_spent_6352 = _spend_correction()
                        try:
                            closed_reply = (gh.close_issue(owner, name, number) if budget_spent_6352 else None)
                        except Exception:  # noqa: BLE001 - reported below; the caller re-lists
                            closed_reply = None
                        confirmed = (isinstance(closed_reply, dict)
                                     and closed_reply.get("state") == "closed")
                        reply_confirmed = confirmed
                        if reply_confirmed:
                            # The PATCH reply itself
                            # confirms the close
                            # landed: a listing read
                            # in the gap before the
                            # readback can cache
                            # closed, so invalidate
                            # before the readback
                            # decides confirmed.
                            _forget_issues()
                        back = None
                        try:
                            back = gh.issue(owner, name, number)
                        except Exception:  # noqa: BLE001 - unconfirmed is an answer the caller acts on
                            back = None
                        if (isinstance(back, dict) and isinstance(back.get("state"), str)
                                and back.get("state")):
                            confirmed = budget_spent_6352 and back.get("state") == "closed"
                            observed = back["state"]
                        else:
                            observed = "closed" if confirmed else "unknown"
                        if not confirmed:
                            return {**handoff, "restore_failed": True,
                                    "target_state": observed,
                                     **({"correction_budget_exhausted": True} if not budget_spent_6352 else {})}
                        if not reply_confirmed:
                            # The readback confirmed
                            # a close the reply never
                            # did: the cached listing
                            # is stale from here on
                            # whatever attribution
                            # decides.
                            _forget_issues()
                        # The close landed, but landing is
                        # not attribution: the matching
                        # read above cannot serialize an
                        # operator edit that lands after
                        # it and before this PATCH, and
                        # the PATCH closes by number
                        # whatever open state stands then.
                        # Attribute the landed close
                        # before claiming the restore.
                        # A retitle leaves no close/reopen
                        # event, so the title witness is
                        # the close PATCH's own reply: it
                        # carries the title the issue
                        # stood under when the close
                        # landed. A title changed only in
                        # the later readback cannot be
                        # dated to before the close — a
                        # retitle of the closed issue
                        # after the PATCH leaves the same
                        # readback — so without the
                        # reply's witness a differing
                        # readback title is unproven,
                        # never an intervention to undo.
                        # The event sequence must also
                        # show no reopened event after
                        # this reopen (an operator who
                        # closed and reopened after the
                        # read owns the open state this
                        # close just closed). An
                        # intervening edit is restored
                        # by reopening; an unreadable
                        # witness is unproven, never a
                        # claimed restore.
                        def _epoch(stamp: Any) -> float | None:
                            if not isinstance(stamp, str):
                                return None
                            try:
                                parsed = datetime.fromisoformat(
                                    stamp.replace("Z", "+00:00"))
                            except ValueError:
                                return None
                            return (parsed.timestamp()
                                    if parsed.tzinfo is not None else None)

                        def _events() -> tuple[list[tuple[float, str]], bool]:
                            sequence: list[tuple[float, str]] = []
                            for page in range(1, 101):
                                try:
                                    batch = gh.call(
                                        "GET",
                                        f"/repos/{owner}/{name}/issues/{number}/events",
                                        query=(("per_page", "100"),
                                               ("page", str(page))))
                                except Exception:  # noqa: BLE001 - unproven stays an answer
                                    return sequence, False
                                if not isinstance(batch, list):
                                    return sequence, False
                                for event in batch:
                                    if not isinstance(event, dict):
                                        continue
                                    kind = event.get("event")
                                    if kind not in ("closed", "reopened"):
                                        continue
                                    at = _epoch(event.get("created_at"))
                                    if at is None:
                                        return sequence, False
                                    sequence.append((at, kind))
                                if len(batch) < 100:
                                    return sequence, True
                            return sequence, False

                        patch_title = (closed_reply.get("title")
                                       if isinstance(closed_reply, dict) else None)
                        title_at_close = (patch_title if isinstance(patch_title, str)
                                          and patch_title else None)
                        intervened: bool | None = None
                        if title_at_close is not None and title_at_close != seen.get("title"):
                            intervened = True
                        else:
                            stamp_at = _epoch(seen.get("updated_at"))
                            sequence, complete = _events()
                            if complete and stamp_at is not None:
                                candidates = [idx for idx, (at, kind) in enumerate(sequence)
                                              if kind == "reopened"
                                              and abs(at - stamp_at) <= 1]
                                if len(candidates) == 1:
                                    intervened = any(
                                        kind == "reopened"
                                        for _at, kind in sequence[candidates[0] + 1:])
                                    if intervened is False and title_at_close is None and not (
                                            isinstance(back, dict)
                                            and back.get("title") == seen.get("title")):
                                        # No title witness at
                                        # the close and none in
                                        # the readback either:
                                        # the events alone
                                        # cannot prove the
                                        # title never moved.
                                        intervened = None
                        if intervened is False:
                            _record("close-issue", repo, False, number,
                                    url=(seen or {}).get("html_url"))
                            _forget_issues()
                            return {**handoff, "reclosed": True, "target_state": "closed"}
                        if intervened is True:
                            # The corrective reopen is its
                            # own write, bound to the state
                            # standing when it is sent, not
                            # to the attribution above: an
                            # operator who reopened and
                            # reclosed after the close
                            # landed owns the closure
                            # standing now, and reopening
                            # by number would reverse it.
                            # Re-read the issue and its
                            # events: the standing closure
                            # must still be this close —
                            # the closed event at the close
                            # reply's stamp, with no
                            # reopened event after it —
                            # before the reopen is sent. An
                            # issue already open needs no
                            # reopen; anything unproven
                            # sends none.
                            try:
                                standing = gh.issue(owner, name, number)
                            except Exception:  # noqa: BLE001 - unproven sends no reopen
                                standing = None
                            if isinstance(standing, dict) and standing.get("state") == "open":
                                return {**handoff, "target_state": "open"}
                            # The closure is identified by
                            # its own stamp: the closed
                            # event stands at the reply's
                            # closed_at, while updated_at
                            # can drift past it (a touch
                            # after the close landed) and
                            # would match no event. Only
                            # the PATCH reply's own stamp
                            # witnesses this close: the
                            # readback's closed_at can name
                            # an operator's later reclose,
                            # so without a usable reply
                            # stamp the standing closure
                            # stays unproven and the
                            # handoff is retained with no
                            # reopen sent.
                            close_stamp = _epoch(
                                (closed_reply or {}).get("closed_at")
                                if isinstance(closed_reply, dict) else None)
                            standing_is_ours = False
                            if (isinstance(standing, dict)
                                    and standing.get("state") == "closed"
                                    and close_stamp is not None):
                                sequence, complete = _events()
                                if complete:
                                    closes = [idx for idx, (at, kind) in enumerate(sequence)
                                              if kind == "closed"
                                              and abs(at - close_stamp) <= 1]
                                    standing_is_ours = (
                                        len(closes) == 1 and not any(
                                            kind == "reopened"
                                            for _at, kind in sequence[closes[0] + 1:]))
                            if not standing_is_ours:
                                observed = (standing.get("state")
                                            if isinstance(standing, dict)
                                            and isinstance(standing.get("state"), str)
                                            and standing.get("state")
                                            else "unknown")
                                return {**handoff, "restore_failed": True,
                                        "target_state": observed}
                            # As above: no pre-PATCH
                            # readback may witness
                            # this reopen.
                            back = None
                            budget_spent_6565 = _spend_correction()
                            try:
                                reopened_reply = (gh.reopen_issue(owner, name, number) if budget_spent_6565 else None)
                            except Exception:  # noqa: BLE001 - reported below; the caller re-lists
                                reopened_reply = None
                            reopened = (isinstance(reopened_reply, dict)
                                        and reopened_reply.get("state") == "open")
                            if not reopened or _corrective_witness(
                                    reopened_reply, None) is None:
                                try:
                                    back = gh.issue(owner, name, number)
                                except Exception:  # noqa: BLE001 - unconfirmed is an answer
                                    back = None
                                reopened = reopened or (budget_spent_6565 and
                                    back is not None
                                    and back.get("state") == "open")
                            if reopened:
                                _forget_issues()
                                # The corrective reopen
                                # stands confirmed:
                                # record its completion
                                # now, as every confirmed
                                # reopen does, whatever
                                # the attribution below
                                # decides.
                                _record("reopen-issue", repo, False, number,
                                        url=((reopened_reply.get("html_url")
                                              if isinstance(reopened_reply, dict) else None)
                                             or (back.get("html_url")
                                                 if isinstance(back, dict) else None)))
                                # Attribute the
                                # corrective reopen
                                # against this close's
                                # stamp, as the
                                # ordinary undo does:
                                # a reopen that
                                # reversed an
                                # operator's newer
                                # closure restores it
                                # instead of leaving
                                # it open, and the
                                # handoff carries the
                                # corrective PATCH's
                                # witness, whose open
                                # state now stands.
                                corrective = _corrective_witness(
                                    reopened_reply, back)
                                out = {**handoff}
                                if corrective is not None:
                                    _record_reopen_witness(
                                        repo, number, survivor,
                                        corrective["title"],
                                        corrective["updated_at"])
                                    out["reopen_witness_title"] = corrective["title"]
                                    out["reopen_witness_updated_at"] = corrective["updated_at"]
                                verdict = _attribute_corrective(
                                    reopened_reply, back, closed_reply)
                                if verdict == "ours":
                                    return {**out, "target_state": "open"}
                                if verdict == "replaced":
                                    reclosed, state, repair_witness = (
                                        _restore_operator_closure(corrective))
                                    if repair_witness is not None:
                                        _record_reopen_witness(
                                            repo, number, survivor,
                                            repair_witness["title"],
                                            repair_witness["updated_at"])
                                        out["reopen_witness_title"] = repair_witness["title"]
                                        out["reopen_witness_updated_at"] = repair_witness["updated_at"]
                                    return {**out,
                                            **({"reclosed": True} if reclosed
                                               else {"restore_failed": True}),
                                            **({"correction_budget_exhausted": True}
                                               if not reclosed and corrections_left[0] <= 0
                                               else {}),
                                            "target_state": state}
                                if verdict == "superseded":
                                    return {**out, "target_state": _fresh_state()}
                                return {**out, "restore_failed": True,
                                        "target_state": _fresh_state()}
                            observed = (back.get("state")
                                        if isinstance(back, dict)
                                        and isinstance(back.get("state"), str)
                                        and back.get("state")
                                        else "unknown")
                            return {**handoff, "restore_failed": True,
                                    "target_state": observed,
                                     **({"correction_budget_exhausted": True} if corrections_left[0] <= 0 else {})}
                        return {**handoff, "restore_failed": True,
                                "target_state": observed,
                                 **({"correction_budget_exhausted": True} if corrections_left[0] <= 0 else {})}
                    # Superseded and unproven both hand
                    # off with no close sent, and both
                    # report the state a fresh read
                    # shows: an ambiguous sequence can
                    # stand closed (the operator closed
                    # again after the reopen events the
                    # stamp cannot tell apart), so the
                    # reopen reply's open witness must
                    # not be reported as the target's
                    # state. A failed read answers
                    # "unknown", never a guess.
                    try:
                        current = gh.issue(owner, name, number)
                    except Exception:  # noqa: BLE001 - the handoff stands either way
                        current = None
                    state = (current.get("state")
                             if isinstance(current, dict)
                             and isinstance(current.get("state"), str) and current.get("state")
                             else "unknown")
                    return {**handoff, "target_state": state}
            _forget_issues()
            return finish({**base, "reopened": True})

        if reopen_owed:
            # Recovery for a close an earlier call may have
            # committed without its answer reaching the caller
            # (the caller checkpointed the target and survivor
            # before that call, so the obligation survived).
            # Nothing is closed here: the survivor is checked
            # fresh, and only when it no longer stands as the
            # same ask is the target reopened, so a close that
            # stands beside its survivor is left alone.
            standing, classified = survivor_read()
            if standing is None:
                raise hand.HandError(f"could not tell whether survivor #{survivor} is open; nothing reopened")
            try:
                target_now = gh.issue(owner, name, number)
            except Exception:  # noqa: BLE001 - recovery cannot tell; nothing written
                return {"survivor_closed": True, "reopen_failed": True, "undo_unconfirmed": True,
                        "number": number, "survivor": survivor}
            # The witness this hand itself recorded at
            # the writer decides what title evidence
            # recovery may use: the confirmed dispatch
            # row carries the close PATCH reply's own
            # title and stamp, recorded before any
            # repair or reply could be lost. A caller
            # witness that agrees with that record is
            # the same evidence; one that disagrees, or
            # one no ledger record backs, never extends
            # recovery beyond the granted family on
            # caller-supplied evidence — those outcomes
            # hand off to an operator instead of
            # reopening or retiring.
            ledger_lookup: tuple | None = None
            ledger_witness: Json | None = None
            if target_now is not None and target_now.get("state") == "closed" \
                    and isinstance(target_now.get("closed_at"), str):
                try:
                    _closed_probe = datetime.fromisoformat(
                        target_now["closed_at"].replace("Z", "+00:00"))
                except ValueError:
                    _closed_probe = None
                if _closed_probe is not None and _closed_probe.tzinfo is not None:
                    # This scoped lookup retrieves this
                    # checkpoint's recorded witness; it
                    # does not attribute the standing
                    # closure (the unscoped lookup
                    # below does, exact-match only).
                    # The standing closure may be a
                    # successor's — reopened, then
                    # closed again by an operator — and
                    # the successor checks verify this
                    # checkpoint's earlier witness
                    # against that sequence, so an
                    # exact witness is preferred but an
                    # earlier own witness still answers.
                    ledger_lookup = _close_intent_at(
                        repo, number, survivor, _closed_probe.timestamp() + 300,
                        owner=recovery_owner,
                        nonce_hash=_recovery_nonce_hash(recovery_nonce),
                        standing_closed_at=_closed_probe.timestamp(),
                        require_standing_match=False)
                    ledger_witness = ledger_lookup[5]
            caller_witness: Json | None = None
            if _valid_witness(witness_title, witness_closed_at):
                caller_witness = {"witness_title": witness_title,
                                  "witness_closed_at": witness_closed_at}
            witness_conflict = (ledger_witness is not None and caller_witness is not None
                                and ledger_witness != caller_witness)
            effective_witness = ledger_witness
            effective_title = effective_witness["witness_title"] if effective_witness else None
            effective_stamp = effective_witness["witness_closed_at"] if effective_witness else None

            def _witness_matches(issue: Json | None) -> bool:
                # The standing closure is the one the close
                # PATCH's own reply witnessed, as this
                # hand recorded it: the same title and
                # the same closure stamp, both from that
                # one reply. A title alone never
                # attributes — without the stamp there
                # is no witness to match — and the
                # closer, window, intent, and nonce
                # checks below still decide.
                if not isinstance(issue, dict) or effective_witness is None:
                    return False
                if issue.get("title") != effective_title:
                    return False
                return issue.get("closed_at") == effective_stamp

            def _witness_title_matches(issue: Json | None) -> bool:
                return (isinstance(issue, dict) and effective_title is not None
                        and issue.get("title") == effective_title)

            def _caller_witness_matches(issue: Json | None) -> bool:
                return (isinstance(issue, dict) and caller_witness is not None
                        and issue.get("title") == caller_witness["witness_title"]
                        and issue.get("closed_at") == caller_witness["witness_closed_at"])

            persisted_reopen_witness = _persisted_reopen_witness(repo, number, survivor)

            def _reopen_witness_matches(issue: Json | None) -> bool:
                if not (isinstance(issue, dict) and issue.get("state") == "open"):
                    return False
                if (_valid_witness(reopen_witness_title, reopen_witness_updated_at)
                        and issue.get("title") == reopen_witness_title
                        and issue.get("updated_at") == reopen_witness_updated_at):
                    return True
                # The caller lost the broker response
                # carrying the witness: the copy this
                # hand persisted before the compensating
                # close still names the open state this
                # undo made. It supports a handoff only,
                # never a PATCH.
                return (persisted_reopen_witness is not None
                        and issue.get("title") == persisted_reopen_witness["reopen_witness_title"]
                        and issue.get("updated_at") == persisted_reopen_witness["reopen_witness_updated_at"])

            def _handoff() -> Json:
                out: Json = {"undo_unconfirmed": True, "operator_handoff": True,
                             "classification_changed": True,
                             "target_state": (target_now.get("state")
                                              if isinstance(target_now, dict)
                                              and isinstance(target_now.get("state"), str)
                                              else "unknown"),
                             "number": number, "survivor": survivor}
                if standing and classified:
                    out["survivor_stands"] = True
                else:
                    out["survivor_closed"] = True
                return out

            def _successor_settled() -> bool | None:
                # A verified successor closure after a
                # handoff: the witness closure was
                # reopened and a different login closed
                # the issue again, so an operator has
                # settled what the handoff left open.
                # True only when the event history
                # proves that sequence; False when it
                # proves another; None when the history
                # or the closer cannot be read.
                if effective_witness is None or target_now is None \
                        or target_now.get("state") != "closed":
                    return False
                closed_by_now = target_now.get("closed_by")
                closed_at_now = target_now.get("closed_at")
                if not isinstance(closed_by_now, str) or not isinstance(closed_at_now, str) \
                        or closed_at_now == effective_stamp:
                    return False
                try:
                    own_login = _own_identity(gh)
                except Exception:  # noqa: BLE001 - unverified stays retryable
                    return None
                if closed_by_now.lower() == own_login.lower():
                    return False
                try:
                    witness_t = datetime.fromisoformat(
                        str(effective_stamp).replace("Z", "+00:00")).timestamp()
                    standing_t = datetime.fromisoformat(
                        closed_at_now.replace("Z", "+00:00")).timestamp()
                except ValueError:
                    return None
                sequence: list[tuple[float, str]] = []
                complete = False
                for page in range(1, 101):
                    try:
                        batch = gh.call("GET", f"/repos/{owner}/{name}/issues/{number}/events",
                                        query=(("per_page", "100"), ("page", str(page))))
                    except Exception:  # noqa: BLE001 - unverified stays retryable
                        return None
                    if not isinstance(batch, list):
                        return None
                    for event in batch:
                        if not isinstance(event, dict):
                            continue
                        kind = event.get("event")
                        if kind not in ("closed", "reopened"):
                            continue
                        stamp = event.get("created_at")
                        at = None
                        if isinstance(stamp, str):
                            try:
                                at = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
                            except ValueError:
                                at = None
                        if at is None or at.tzinfo is None:
                            return None
                        sequence.append((at.timestamp(), kind))
                    if len(batch) < 100:
                        complete = True
                        break
                if not complete:
                    return None
                if not sequence:
                    return False
                # The standing close must be the final
                # close-or-reopen event: a trailing
                # reopen means the issue does not stand
                # closed by that close at all.
                last_at, last_kind = sequence[-1]
                if last_kind != "closed" or abs(last_at - standing_t) > 1:
                    return False
                standing_idx = len(sequence) - 1
                # The witness close is a distinct
                # earlier event, with a reopen strictly
                # between it and the standing close:
                # one event never matches both closures
                # through the one-second tolerance.
                for j in range(standing_idx):
                    at, kind = sequence[j]
                    if kind == "closed" and abs(at - witness_t) <= 1 and any(
                            sequence[k][1] == "reopened"
                            for k in range(j + 1, standing_idx)):
                        return True
                return False

            final_state = "unknown"

            def _successor_left_open() -> bool | None:
                nonlocal final_state
                # A verified left-open acknowledgment
                # after a handoff: the witness closure
                # was reopened by a different login and
                # no close followed, so an operator
                # decided the repurposed issue stands
                # open under its witness title. True
                # only when the complete event history
                # proves that sequence; False when it
                # proves another; None when the history,
                # an actor, or this hand's identity
                # cannot be read.
                if target_now is None or target_now.get("state") != "open":
                    return False
                witness = effective_witness
                # The ledger witness is probed by the
                # standing closure's stamp, so an open
                # target carries none yet. Probe by the
                # caller witness's stamp when one was
                # supplied, and let only this hand's own
                # recorded witness — agreeing with the
                # caller's — name the closure. When the
                # original close response never reached
                # the caller there is no caller witness
                # to probe by: the event history below
                # then names the candidate closures, and
                # the ledger is probed at each closed
                # event's stamp instead, accepting only
                # a recorded witness whose own stamp
                # matches that event. Either way only
                # this hand's recorded witness settles;
                # caller-supplied evidence alone never
                # does.
                def _checkpoint_matches(lookup: tuple) -> bool:
                    # The recorded intent is this
                    # checkpoint's own: its recovery
                    # owner is the caller, and its
                    # nonce hash is the caller's
                    # checkpoint nonce. A pair closed
                    # and reopened in two incidents
                    # records two witnesses; only the
                    # current checkpoint's may settle
                    # its recovery. A value one side
                    # never recorded (a row from
                    # before owners or nonces) cannot
                    # mismatch.
                    _status, _at, intent_owner, _dispatched, nonce_hash, _wit, _prefix = lookup
                    if intent_owner is not None and recovery_owner is not None \
                            and intent_owner != recovery_owner:
                        return False
                    if nonce_hash is not None and recovery_nonce is not None \
                            and _recovery_nonce_hash(recovery_nonce) != nonce_hash:
                        return False
                    return True

                recover_from_history = False
                if witness is None:
                    if caller_witness is None:
                        recover_from_history = True
                    else:
                        try:
                            probe = datetime.fromisoformat(
                                str(caller_witness["witness_closed_at"]).replace("Z", "+00:00"))
                        except ValueError:
                            return False
                        if probe.tzinfo is None:
                            return False
                        lookup = _close_intent_at(
                            repo, number, survivor, probe.timestamp() + 300,
                            owner=recovery_owner,
                            nonce_hash=_recovery_nonce_hash(recovery_nonce),
                            standing_closed_at=probe.timestamp())
                        if lookup[0] == "unreadable":
                            # An unreadable ledger proves
                            # no absence of a witness:
                            # inconclusive, never the
                            # terminal False below.
                            return None
                        recorded = lookup[5]
                        if not isinstance(recorded, dict) \
                                or recorded.get("witness_title") != caller_witness["witness_title"] \
                                or recorded.get("witness_closed_at") != caller_witness["witness_closed_at"] \
                                or not _checkpoint_matches(lookup):
                            return False
                        witness = recorded
                if witness is not None and target_now.get("title") != witness["witness_title"] \
                        and not _reopen_witness_matches(target_now):
                    return False

                def _unverified() -> bool | None:
                    # A failed verification is
                    # inconclusive (None) only when a
                    # witness this checkpoint could
                    # settle on is in hand — selected
                    # already, or recorded in the
                    # ledger under this checkpoint's
                    # identity naming the standing
                    # title. With no such witness, the
                    # open retitled target the caller
                    # already read is proven, not
                    # unverified: False.
                    if witness is not None:
                        return None
                    lookup = _close_intent_at(repo, number, survivor, float("inf"),
                                              owner=recovery_owner,
                                              nonce_hash=_recovery_nonce_hash(recovery_nonce))
                    if lookup[0] == "unreadable":
                        return None
                    recorded = lookup[5]
                    if isinstance(recorded, dict) and _checkpoint_matches(lookup) \
                            and (target_now.get("title") == recorded.get("witness_title")
                                 or _reopen_witness_matches(target_now)):
                        return None
                    return False

                try:
                    own_login = _own_identity(gh)
                except Exception:  # noqa: BLE001 - unverified stays handed off
                    return _unverified()
                sequence: list[tuple[float, str, str]] = []
                complete = False
                for page in range(1, 101):
                    try:
                        batch = gh.call("GET", f"/repos/{owner}/{name}/issues/{number}/events",
                                        query=(("per_page", "100"), ("page", str(page))))
                    except Exception:  # noqa: BLE001 - unverified stays handed off
                        return _unverified()
                    if not isinstance(batch, list):
                        return _unverified()
                    for event in batch:
                        if not isinstance(event, dict):
                            continue
                        kind = event.get("event")
                        if kind not in ("closed", "reopened"):
                            continue
                        stamp = event.get("created_at")
                        at = None
                        if isinstance(stamp, str):
                            try:
                                at = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
                            except ValueError:
                                at = None
                        actor = event.get("actor")
                        login = actor.get("login") if isinstance(actor, dict) else None
                        if at is None or at.tzinfo is None \
                                or not isinstance(login, str) or not login:
                            return _unverified()
                        sequence.append((at.timestamp(), kind, login))
                    if len(batch) < 100:
                        complete = True
                        break
                if not complete:
                    return _unverified()
                if recover_from_history:
                    # No caller witness survived: recover
                    # this hand's recorded witness from
                    # the history itself. Each closed
                    # event probes the ledger, and only
                    # a recorded witness whose stamp
                    # matches that event AND whose
                    # intent carries this checkpoint's
                    # identity (owner and nonce) names
                    # the closure: the pair may have
                    # been closed in an earlier
                    # incident under another title, and
                    # that incident's witness — the
                    # first match in history — is not
                    # this checkpoint's to settle on.
                    # Among this checkpoint's own
                    # candidates the one whose intent
                    # falls in its window, then the
                    # latest, decides; the history
                    # sequence and the final target
                    # read below still verify it.
                    candidates: list[tuple[float, Json, float | None]] = []
                    for at, kind, _login in sequence:
                        if kind != "closed":
                            continue
                        # The probe stamp is the event's
                        # created_at, not a closed_at: it
                        # can sit a second from the PATCH
                        # reply's witness stamp for the
                        # same closure, so this probe —
                        # and only this probe — matches
                        # within that second.
                        lookup = _close_intent_at(
                            repo, number, survivor, at + 300,
                            owner=recovery_owner,
                            nonce_hash=_recovery_nonce_hash(recovery_nonce),
                            standing_closed_at=at, standing_tolerance=1.0)
                        if lookup[0] == "unreadable":
                            # The ledger is global to
                            # every candidate: unreadable
                            # settles nothing either way.
                            return None
                        recorded = lookup[5]
                        if not isinstance(recorded, dict) \
                                or not _checkpoint_matches(lookup):
                            continue
                        try:
                            recorded_t = datetime.fromisoformat(
                                str(recorded.get("witness_closed_at")).replace("Z", "+00:00")).timestamp()
                        except (ValueError, AttributeError):
                            continue
                        if abs(recorded_t - at) <= 1:
                            candidates.append((at, recorded, lookup[1]))
                    if not candidates:
                        return False

                    def _in_checkpoint_window(intent_at: float | None) -> bool:
                        if close_floor is None or intent_at is None:
                            return False
                        ceiling = (close_ceiling.timestamp() if close_ceiling is not None
                                   else close_floor.timestamp() + 15 * 60)
                        return close_floor.timestamp() - 300 <= intent_at <= ceiling + 300

                    candidates.sort(key=lambda c: (_in_checkpoint_window(c[2]), c[0]))
                    witness = candidates[-1][1]
                    if target_now.get("title") != witness["witness_title"] \
                            and not _reopen_witness_matches(target_now):
                        return False
                try:
                    witness_t = datetime.fromisoformat(
                        str(witness["witness_closed_at"]).replace("Z", "+00:00")).timestamp()
                except ValueError:
                    return None
                witness_idx = None
                for j, (at, kind, _login) in enumerate(sequence):
                    if kind == "closed" and abs(at - witness_t) <= 1:
                        witness_idx = j
                        break
                if witness_idx is None:
                    return False
                # The standing open state must be the
                # last close-or-reopen event, a reopen
                # by a different login after the
                # witness close: this hand's own
                # reopen is no acknowledgment, and a
                # close after a foreign reopen is the
                # successor-closure case, not this one.
                if not sequence or sequence[-1][1] != "reopened":
                    return False
                last_at, _last_kind, last_login = sequence[-1]
                if len(sequence) - 1 <= witness_idx \
                        or last_login.lower() == own_login.lower():
                    return False
                # The history is read after target_now:
                # an operator who closed, retitled, and
                # reopened inside that window leaves a
                # history ending in a foreign reopen
                # while the issue stands open under a
                # title that is not the lane's ask.
                # Read the target once more and settle
                # only under a title this hand recorded
                # (the witness title, or the persisted
                # reopen witness the entry check already
                # accepts); anything else stays pending.
                try:
                    current = gh.issue(owner, name, number)
                except Exception:  # noqa: BLE001 - unverified stays handed off
                    final_state = "unknown"
                    return None
                observed = current.get("state") if isinstance(current, dict) else None
                final_state = observed if observed in ("open", "closed") else "unknown"
                if current is None or current.get("state") != "open":
                    # The final state cannot be
                    # verified (the read failed, or
                    # the issue no longer reads
                    # open as the history left it):
                    # inconclusive, never proof
                    # against the settlement.
                    return None
                if current.get("title") != witness["witness_title"] \
                        and not _reopen_witness_matches(current):
                    # Verified open under another
                    # title: the history's
                    # acknowledgment does not name
                    # this standing issue, proven
                    # rather than unverified.
                    return False
                return True

            def _left_open_settled() -> Json:
                # The settled target stands open again:
                # an ordinary listing cached while it
                # stood closed would omit it for the
                # rest of the cache TTL, so the listing
                # is invalidated as on every other
                # confirmed state change.
                _forget_issues()
                return {"operator_handoff_settled": True, "left_open": True,
                        "target_state": "open",
                        "number": number, "survivor": survivor}

            def _settled() -> Json:
                return {"closed_issue": repo, "number": number, "already_closed": True,
                        "operator_handoff_settled": True, "survivor": survivor}

            # A closed, retitled target whose closure the
            # PATCH witness names is this pair's own wrong
            # close standing beside its survivor: it falls
            # through to the attribution checks below
            # instead of retiring as a cleanup success or
            # waiting unconfirmed forever.
            # The family that authorized the original
            # close is part of the recovery identity:
            # the intent row recorded it, and a
            # recovery naming another granted family
            # must not reclassify the genuine PATCH
            # title out of family and reopen a valid
            # close. A mismatched family hands off
            # before any classification or wrong-close
            # path runs. Rows from before prefixes
            # were recorded carry none and keep the
            # behavior they were written under.
            recorded_prefix = ledger_lookup[6] if ledger_lookup is not None else None
            if recorded_prefix and expect_prefix and recorded_prefix != expect_prefix:
                return _handoff()

            witness_recovery = (target_now is not None and target_now.get("state") == "closed"
                                and not _classified(target_now) and _witness_matches(target_now))

            def _repo_accessible() -> bool:
                # A 404 for the target reads as "gone" only
                # when the repository itself answers: GitHub
                # also answers 404 for a repository the token
                # cannot see, and that absence proves nothing.
                try:
                    return gh.repo(owner, name) is not None
                except Exception:  # noqa: BLE001 - unverified access stays retryable, below
                    return False

            if target_now is not None and not _classified(target_now):
                if _reopen_witness_matches(target_now):
                    # Open under the reopen PATCH's own
                    # witness: this hand's undo made this
                    # open state and its compensating
                    # close is still owed an answer. The
                    # pair hands off explicitly instead
                    # of retiring over an open state
                    # replay cannot tell from an
                    # operator's reopen.
                    return _handoff()
                if witness_conflict:
                    # The caller's witness disagrees with
                    # the witness this hand recorded at
                    # the writer: neither side's title
                    # evidence settles this target, so an
                    # operator does — never a reopen on
                    # the caller's word, never a terminal
                    # retirement over the disagreement.
                    return _handoff()
                if target_now.get("state") == "open":
                    left_open = _successor_left_open()
                    if left_open is True:
                        # An operator reopened the handed-off
                        # issue and left it open under its
                        # witness title: the handoff is
                        # settled by their decision, and the
                        # pair clears without closing it.
                        return _left_open_settled()
                    if left_open is None:
                        # The check found (or could not
                        # rule out) a witness but cannot
                        # verify the final state — a
                        # failed read is not proof the
                        # target was retitled, so the
                        # recovery stays pending and
                        # nonterminal instead of retiring
                        # as target_retitled below.
                        pending: Json = {"undo_unconfirmed": True,
                                         "classification_changed": True,
                                         "target_state": final_state,
                                         "number": number, "survivor": survivor}
                        if standing and classified:
                            pending["survivor_stands"] = True
                        else:
                            pending["survivor_closed"] = True
                        return pending
                if target_now.get("state") == "closed" and _successor_settled() is True:
                    # An operator closed the handed-off
                    # issue again: the handoff is settled
                    # by their decision, and the pair
                    # clears without reopening it.
                    return _settled()

            if standing and classified and not witness_recovery:
                # The survivor stands, so nothing reopens — but
                # `already_closed` is a claim about the target,
                # and only a read of the target earns it: a
                # checkpoint whose close never landed leaves
                # both issues open.
                _forget_issues()
                if target_now is not None and target_now.get("state") == "closed":
                    if not _classified(target_now):
                        # Closed, but no longer reading
                        # as the selected ask: a
                        # repurposed issue this pair's
                        # close may have hit, or an
                        # operator's retitle of the
                        # closed duplicate — either
                        # way `already_closed` would
                        # report a cleanup success
                        # this read cannot earn. The
                        # pair stays owed, unconfirmed,
                        # with the change named. When
                        # the recorded witness names a
                        # different title than the one
                        # standing, or only a caller
                        # witness names this closure,
                        # the title evidence is spent or
                        # unbacked: the pair hands off
                        # explicitly instead of retrying
                        # a refusal no read can settle.
                        if _caller_witness_matches(target_now) \
                                or (effective_witness is not None
                                    and target_now.get("title") != effective_title):
                            return _handoff()
                        return {"survivor_stands": True, "undo_unconfirmed": True,
                                "classification_changed": True,
                                "number": number, "survivor": survivor}
                    return {"closed_issue": repo, "number": number, "already_closed": True}
                if target_now is None and _repo_accessible():
                    # The duplicate is gone and the survivor
                    # stands: the cleanup's end state holds,
                    # and nothing is owed a reopen.
                    return {"closed_issue": repo, "number": number, "already_closed": True}
                if target_now is not None and target_now.get("state") == "open" \
                        and _classified(target_now):
                    return {"survivor_stands": True, "target_open": True,
                            "number": number, "survivor": survivor}
                if target_now is not None and target_now.get("state") == "open" \
                        and _witness_title_matches(target_now):
                    # Open under the PATCH witness's title
                    # beside its standing survivor: the
                    # repurposed issue stands open, but it
                    # is not this lane's ask restored — an
                    # explicit operator handoff, never a
                    # cleanup success.
                    return {"survivor_stands": True, "undo_unconfirmed": True,
                            "operator_handoff": True, "classification_changed": True,
                            "target_state": "open",
                            "number": number, "survivor": survivor}
                if target_now is not None and target_now.get("state") == "open" \
                        and (_reopen_witness_matches(target_now)
                             or (caller_witness is not None
                                 and target_now.get("title") == caller_witness["witness_title"])):
                    # Open under a witness title beside
                    # its standing survivor: the same
                    # handoff the non-standing branch
                    # gives, never a generic unconfirmed
                    # a retry cannot settle — and the
                    # witness authorizes no PATCH.
                    return _handoff()
                return {"survivor_stands": True, "undo_unconfirmed": True,
                        "number": number, "survivor": survivor}
            if target_now is not None and target_now.get("state") == "open":
                if not _classified(target_now):
                    if _witness_title_matches(target_now):
                        # Open under the PATCH witness's title:
                        # this pair's close hit a repurposed
                        # issue and it stands open again, but
                        # it is not the selected ask restored.
                        # The pair hands off to an operator
                        # explicitly — nonterminal, never
                        # counted toward retirement — instead
                        # of retiring as a lost ask.
                        return {"survivor_closed": True, "undo_unconfirmed": True,
                                "operator_handoff": True, "classification_changed": True,
                                "target_state": "open",
                                "number": number, "survivor": survivor}
                    if caller_witness is not None \
                            and target_now.get("title") == caller_witness["witness_title"]:
                        # Open under a title only the
                        # caller's witness names: the
                        # repurposed issue may stand open
                        # again, but no witness this hand
                        # recorded backs that reading, so
                        # the pair hands off instead of
                        # retiring on caller-supplied
                        # evidence.
                        return _handoff()
                    # Open, but retitled out of the selected
                    # classification: not the ask standing
                    # again, and never this recovery's reopen.
                    # The read proves the pair can never be
                    # restored as selected, so it is terminal.
                    return {"survivor_closed": True, "reopen_failed": True,
                            "undo_unconfirmed": True, "recovery_terminal": True,
                            "terminal_reason": "target_retitled",
                            "number": number, "survivor": survivor,
                            **({"classification_changed": True} if standing is True else {})}
                _forget_issues()
                # Standing again without this hand reopening
                # it: say so, and do not claim the reopen.
                return {"survivor_closed": True, "already_open": True, "target_open": True,
                        "number": number, "survivor": survivor,
                        **({"classification_changed": True} if standing is True else {})}
            # Recovery owns one specific closure, not the issue
            # number: the target must still read as the same
            # ask, its latest close must be this token's own
            # (closed_by the hand's authenticated identity —
            # never the caller-selected expected creator, who
            # may be a different login that authored both
            # issues and closed the target itself), and that close
            # must fall inside the window the caller
            # checkpointed when its close was sent
            # (`close_not_before`..`close_not_after`; a caller
            # that names no ceiling gets the floor plus the
            # same fifteen minutes a checkpointed close can
            # still land in). A floor alone cannot identify a
            # close: another writer on this account can close
            # the same issue later and pass author, closer and
            # floor, so the window's end is what ties recovery
            # to the one close it sent, and `undo_close` then
            # re-reads the target and requires that exact
            # `closed_at` to still stand before reopening.
            #
            # A refusal is terminal (`recovery_terminal`) only
            # when the read proves this close can never be the
            # caller's to undo: a different login closed it, it
            # predates or postdates the checkpoint window, the
            # target no longer reads as the selected ask, the
            # caller checkpointed no window at all (an
            # unidentified close is never undone), or the
            # target is confirmed gone (GitHub's 404 beside a
            # repository that still answers). The caller
            # retires the obligation on a confirmed terminal
            # refusal instead of retrying it forever, without
            # reopening a person's issue. Anything the read
            # cannot attribute — no closer or no close time
            # beside a window, an unreadable target, a 404
            # whose repository does not answer either — stays
            # a retryable `undo_unconfirmed`: an ambiguous
            # failure is never read as acknowledgement.
            closed_by = (target_now or {}).get("closed_by")
            closed_at = (target_now or {}).get("closed_at")

            def _refuse(reason: str | None) -> Json:
                out: Json = {"reopen_failed": True,
                             "undo_unconfirmed": True,
                             "number": number, "survivor": survivor,
                             **({"classification_changed": True} if standing is True else {})}
                if standing and classified:
                    out["survivor_stands"] = True
                else:
                    # Open but retitled out of the ask
                    # family is not a survivor standing
                    # as selected: the refusal names it
                    # closed beside the classification
                    # change, never standing.
                    out["survivor_closed"] = True
                if reason is not None:
                    out["recovery_terminal"] = True
                    out["terminal_reason"] = reason
                return out

            def _restore() -> Json:
                # The complete, readable history proves the
                # standing closure can never be attributed
                # to this send — its stamps are fixed, so
                # retrying would refuse forever while the
                # lane's last ask stays lost. Restore the
                # standing notification without undoing an
                # unattributed closure: terminal, so the
                # caller retires the pair, and `restore_owed`
                # tells it the missing ask is this tool's
                # own loss to replace, not a person's
                # acknowledgement. The target is never
                # reopened on this path. An out-of-family
                # target is the exception: this send's
                # close may be the wrong close that hit
                # a repurposed issue, and retiring the
                # pair would retire that repair without
                # handing it to anyone — the pair hands
                # off instead, and the replacement ask
                # waits for an operator to settle the
                # repurposed issue.
                if target_now is not None and not _classified(target_now):
                    return _handoff()
                out = _refuse("restore_replacement")
                out["restore_owed"] = True
                return out

            if target_now is None:
                # The client answers None only for GitHub's
                # 404; every transport or permission failure
                # raises and was answered retryable above. A
                # 404 beside a repository that still answers
                # is a confirmed deletion: nothing stands to
                # reopen, and repeated confirmations retire
                # the pair instead of blocking fresh asks
                # behind an issue that no longer exists.
                return _refuse("target_missing" if _repo_accessible() else None)
            if target_now.get("state") != "closed":
                return _refuse(None)
            if not _classified(target_now) and not _witness_matches(target_now):
                if ledger_lookup is not None and ledger_lookup[0] == "unreadable":
                    # The witness lookup itself failed:
                    # a terminal retitle refusal would
                    # retire a restoration the ledger
                    # may still name. Stay retryable.
                    return _refuse(None)
                # Closed out of the family, and the
                # recorded witness does not name this
                # closure. A caller witness naming it
                # exactly is evidence this hand never
                # recorded — the pair hands off instead
                # of reopening on the caller's word or
                # retiring the repair unhanded. A
                # recorded witness naming another title
                # leaves the same ambiguity when a
                # foreign closer stands over it; this
                # hand's own closer (or an unreadable
                # one) falls through to the attribution
                # checks below, which prove whose close
                # this is. With no witness naming the
                # target at all, the refusal stays
                # terminal as before.
                if _caller_witness_matches(target_now):
                    return _handoff()
                if effective_witness is not None:
                    if isinstance(closed_by, str):
                        try:
                            _own_now = _own_identity(gh)
                        except Exception:  # noqa: BLE001 - attribution below stays retryable
                            _own_now = None
                        if _own_now is not None and closed_by.lower() != _own_now.lower():
                            return _handoff()
                    # Own or unreadable closer: attribution
                    # below decides, and its restore
                    # outcomes hand off for an
                    # out-of-family target.
                else:
                    return _refuse("target_retitled")
            if close_floor is None:
                # No checkpoint window identifies this close,
                # whoever closed it: terminal before the
                # closure metadata is required, so a close
                # GitHub leaves unattributed cannot reset the
                # retirement count forever. With a window, a
                # missing closer stays retryable below.
                return _refuse("unidentified_close")
            if not isinstance(closed_by, str) or not isinstance(closed_at, str) \
                    or expect_creator is None:
                return _refuse(None)
            # The closer must be this hand's own
            # authenticated identity, never the
            # caller-selected expected creator: a
            # different login that authored both
            # matching issues passes the classification
            # and could close the target after the
            # original close's send record committed
            # but before its PATCH took effect, and
            # comparing the closer with that login
            # would let recovery reopen a person's
            # close. The send record proves eligibility
            # to send, not who closed the issue. An
            # identity that cannot be read attributes
            # nothing and stays retryable.
            try:
                own_login = _own_identity(gh)
            except Exception:  # noqa: BLE001 - unattributed stays retryable, below
                return _refuse(None)
            if closed_by.lower() != own_login.lower():
                return _refuse("foreign_close")
            try:
                closed_t = datetime.fromisoformat(closed_at.replace("Z", "+00:00"))
            except ValueError:
                return _refuse(None)
            if closed_t.tzinfo is None:
                return _refuse(None)
            # Five minutes of clock skew between the caller's
            # checkpoint and GitHub's stamp, at both ends.
            # The bounds are compared as differences, never
            # shifted: adding the skew (or the default
            # fifteen-minute ceiling) to a floor at Python's
            # datetime limits overflows instead of answering.
            skew_seconds = 300
            since_floor = (closed_t - close_floor).total_seconds()
            if since_floor < -skew_seconds:
                return _refuse("close_predates_checkpoint")
            if close_ceiling is not None:
                past_ceiling = (closed_t - close_ceiling).total_seconds() > skew_seconds
            else:
                past_ceiling = since_floor > 15 * 60 + skew_seconds
            if past_ceiling:
                return _refuse("close_outside_checkpoint_window")
            # The window ties the closure to the checkpointed
            # call, but not to the close that call sent: the
            # original PATCH's answer can be lost while a
            # later same-identity writer closes the same
            # still-matching issue inside the window, and the
            # window would accept that successor closure.
            # Attribution needs the write-ahead close-intent
            # row the original close recorded immediately
            # before its PATCH: this closure is recovery's to
            # undo only when such a row names this target and
            # survivor and GitHub's stamp falls within the
            # skew of the row's time — a close stamped
            # minutes after the row was written is a
            # successor's, and no row at all attributes
            # nothing. A ledger that cannot be read stays
            # retryable; a readable ledger with no matching
            # row is terminal, like a missing window.
            # Attribution reads the ledger unscoped:
            # it must see another checkpoint's intent
            # to refuse it as foreign, and a newer
            # undispatched intent still restores by
            # replacement rather than reopening. Only
            # the witness selection above is scoped
            # to this checkpoint, so another
            # caller's intent can never supply (or
            # mask) the witness this recovery uses.
            (intent_status, intent_at, intent_owner, dispatched_at,
             intent_nonce_hash, _ledger_witness, _recorded_prefix) = _close_intent_at(
                repo, number, survivor, closed_t.timestamp() + skew_seconds,
                standing_closed_at=closed_t.timestamp())
            if intent_status == "unreadable":
                return _refuse(None)
            if intent_status == "none" or intent_at is None:
                return _refuse("unidentified_close")
            if intent_owner is not None and intent_owner != recovery_owner:
                # The ledger attributes this close to
                # another job's recovery: this caller is
                # not entitled to undo it, however well
                # its window and classification match.
                # Terminal, so the caller retires an
                # obligation that was never its own.
                # (Rows written before owners were
                # recorded carry none; they age out with
                # their checkpoint windows, and every
                # close since records its owner.)
                return _refuse("foreign_recovery")
            if intent_nonce_hash is None or _recovery_nonce_hash(recovery_nonce) != intent_nonce_hash:
                # The owner label is asserted by whoever
                # presents it — every broker caller
                # shares one bearer — so entitlement
                # rests on the checkpoint nonce: the
                # intent row recorded only its hash,
                # and this caller must present the
                # nonce its checkpoint holds. A caller
                # without that checkpoint cannot undo
                # the close; the standing ask is
                # restored by replacement instead, and
                # the target is never reopened. Rows
                # written before nonces were recorded
                # carry no hash and take the same safe
                # path: their closes are never undone
                # on a name alone.
                out = _refuse("unproven_checkpoint")
                out["restore_owed"] = True
                return out
            if intent_status == "unattributable":
                # The dispatch row stands, but its
                # outcome never proves this closure is
                # the send's: the PATCH may have been
                # refused, its answer lost, or the
                # target read open after it, leaving a
                # successor's closure standing in the
                # same window. Reopening it would undo
                # a close this send cannot own, so the
                # caller restores its standing ask by
                # replacement; the target is never
                # reopened.
                return _restore()
            if intent_status == "undispatched":
                # A timely sending row stands, but no
                # dispatch row proves the PATCH reached
                # GitHub: the hand may have stopped
                # between the two, leaving an ordinary
                # same-account close as the only closure
                # in history. The sending row is evidence
                # of possible dispatch, not proof of which
                # operation changed GitHub state, so this
                # closure is never reopened; the caller
                # restores its standing ask by replacement.
                return _restore()
            intent_lag = closed_t.timestamp() - intent_at
            if intent_lag < -skew_seconds or intent_lag > skew_seconds:
                return _refuse("successor_close")
            if dispatched_at is not None \
                    and closed_t.timestamp() - dispatched_at > skew_seconds:
                # The dispatch row was written after the
                # PATCH's outcome was read, so this send's
                # closure cannot be stamped past it beyond
                # the skew: a later stamp is a successor's
                # closure, however well the intent window
                # fits.
                return _refuse("successor_close")
            # The intent row and the skew tie the
            # closure to the send's moment, not to
            # the send: the send's PATCH can land,
            # the target be reopened, and an ordinary
            # close by this same account close it
            # again — all inside the skew, with no
            # new survivor send recorded — and the
            # selected closure would still satisfy
            # attribution though it is the successor's,
            # not the send's. Bind the undo to the
            # closure's own event history: the
            # selected closure must be the first
            # closure this send can own — after the
            # last reopen that already undid the
            # target's earlier closures before the
            # intent — and no later closure may
            # stand over it. A later closure a
            # reopen separates from this send's is a
            # successor's — terminal. History the
            # skew cannot separate from this send's
            # own close, and an event history that
            # cannot be read whole, bind nothing
            # and stay retryable: the obligation is
            # kept, never retired on a guess.
            # The history is read as one ordered
            # sequence, in the order GitHub returns
            # it: timestamps alone cannot tell a
            # first closure from a second one a
            # second later, but the sequence can. A
            # `closed` or `reopened` entry whose
            # stamp cannot be used leaves the
            # sequence with a hole exactly where an
            # intervening reopen could hide, so it
            # keeps the undo unconfirmed instead of
            # being discarded; entries of unrelated
            # types say nothing about the closure
            # and stay ignored.
            sequence: list[tuple[float, str]] = []
            events_read = False
            for page in range(1, 101):
                try:
                    batch = gh.call("GET", f"/repos/{owner}/{name}/issues/{number}/events",
                                    query=(("per_page", "100"), ("page", str(page))))
                except Exception:  # noqa: BLE001 - unattributed stays retryable, below
                    return _refuse(None)
                if not isinstance(batch, list):
                    return _refuse(None)
                for event in batch:
                    if not isinstance(event, dict):
                        continue
                    kind = event.get("event")
                    if kind not in ("closed", "reopened"):
                        continue
                    stamp = event.get("created_at")
                    at = None
                    if isinstance(stamp, str):
                        try:
                            at = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
                        except ValueError:
                            at = None
                    if at is None or at.tzinfo is None:
                        return _refuse(None)
                    sequence.append((at.timestamp(), kind))
                if len(batch) < 100:
                    events_read = True
                    break
            if not events_read:
                return _refuse(None)
            selected = closed_t.timestamp()
            closure_at = [i for i, (_, kind) in enumerate(sequence) if kind == "closed"]
            if not closure_at:
                return _refuse(None)
            last_closure = closure_at[-1]
            if abs(sequence[last_closure][0] - selected) > 1:
                # The standing closure is not the
                # last one the history records: the
                # history does not explain the close
                # recovery would undo, so nothing is
                # attributed yet.
                return _refuse(None)
            # The original close read the target
            # open before dispatch, so closures a
            # reopen already undid before the intent
            # are history, not this send's rivals:
            # the attributable closure is the first
            # one after the last reopen stamped
            # before the intent. A closure standing
            # between that reopen and the skew
            # window means the target was closed at
            # dispatch after all, which the open
            # read contradicts — skew cannot
            # separate that from this send's own
            # close, so the undo stays retryable
            # rather than retiring as a successor's.
            boundary = -1
            for i, (at, kind) in enumerate(sequence):
                if kind != "reopened":
                    continue
                if at < intent_at - skew_seconds:
                    # Demonstrably before dispatch, skew
                    # and all: history this send's open
                    # read already stood after.
                    boundary = i
                elif at < intent_at:
                    # Stamped before the intent but inside
                    # the skew window: the reopen may have
                    # followed this send's own close, with
                    # GitHub's clock behind the ledger's.
                    # Discarding it as pre-intent history
                    # would leave a successor's closure as
                    # the only candidate and reopen that.
                    # The stamps are fixed, so the ordering
                    # can never be resolved by re-reading:
                    # restore by replacement instead of
                    # undoing a closure that may be a
                    # successor's.
                    return _restore()
            if any(i > boundary and sequence[i][0] < intent_at - skew_seconds
                   for i in closure_at):
                # A closure demonstrably before dispatch
                # stands after the boundary reopen: the
                # target was closed when the open read
                # said otherwise, and this send's PATCH
                # on a closed issue changes nothing — the
                # standing closure is not this send's to
                # undo. The complete history proves it
                # permanently, so restore by replacement.
                return _restore()
            candidates = [i for i in closure_at
                          if i > boundary and sequence[i][0] >= intent_at - skew_seconds]
            if not candidates:
                return _refuse(None)
            first_closure = candidates[0]
            if sequence[first_closure][0] < intent_at:
                # Stamped before the intent: this
                # send's close under clock skew, or a
                # closure that landed between the
                # open read and the PATCH. The skew
                # cannot tell them apart, and the stamps
                # never change, so retrying would refuse
                # forever while the lane's last ask stays
                # lost: restore by replacement instead of
                # reopening a closure that may not be
                # this send's.
                return _restore()
            if first_closure != last_closure:
                # A later closure stands. When a
                # reopen separates them, this send's
                # close was already undone and the
                # standing closure is a successor's:
                # terminal, and never reopened. With
                # no reopen between them the order
                # cannot attribute either closure,
                # so the undo stays unconfirmed.
                if any(sequence[j][1] == "reopened"
                       for j in range(first_closure + 1, last_closure)):
                    return _refuse("successor_close")
                return _refuse(None)
            if any(sequence[j][1] == "reopened"
                   for j in range(last_closure + 1, len(sequence))):
                return _refuse(None)
            return undo_close(unconfirmed=False, classification_changed=standing is True,
                              close_mark=closed_at,
                              witness_title=effective_title if not _classified(target_now) else None)

        standing, classified = survivor_read()
        if standing is None:
            # Nothing has been written yet, so failing here is
            # safe: the caller retries with both asks standing.
            raise hand.HandError(f"could not tell whether survivor #{survivor} is open; nothing closed")
        if not standing:
            return {"survivor_closed": True, "number": number, "survivor": survivor}
        if not classified:
            return {"classification_changed": True, "number": number, "survivor": survivor}
        # Only a close this verb verified as its own may be
        # undone: the target must read open now, before the
        # close is sent, and still match the caller's
        # classification. A target already closed was closed
        # by somebody else's hand (or an earlier call), and
        # reopening it would override that decision — so it
        # is reported, never reopened. The remaining race is
        # the one call between this read and the close: a
        # person closing the target inside it produces a
        # `closed` reply this verb cannot attribute, which
        # the close timestamps and the undo's re-read narrow
        # but GitHub's unconditional PATCH cannot close.
        target = gh.issue(owner, name, number)
        if target is not None and target.get("state") == "open" and not _classified(target):
            return {"classification_changed": True, "number": number, "survivor": survivor}
        if target is not None and target.get("state") not in ("open", "closed"):
            # An empty or malformed success reply
            # proves no state at all: `already_closed`
            # is a claim only a verified closure (or a
            # verified absence, below) earns, so the
            # pair stays pending, unverified.
            return {"close_unconfirmed": True, "target_unverified": True,
                    "number": number, "survivor": survivor, "survivor_closed": False}
        if target is None and not _repo_answers():
            # A 404 whose repository does not answer
            # either proves no absence: the target
            # stays unverified, never already closed.
            return {"close_unconfirmed": True, "target_unverified": True,
                    "number": number, "survivor": survivor, "survivor_closed": False}
        if target is not None and target.get("state") == "closed" and not _classified(target):
            # Closed, but no longer the selected
            # ask: an operator retitled and closed
            # it, and claiming duplicate cleanup
            # succeeded would retire the pair over
            # a closure this verb never verified.
            return {"classification_changed": True, "number": number, "survivor": survivor}
        if target is None or target.get("state") == "closed":
            _forget_issues()
            standing, classified = survivor_read()
            if standing is True and classified:
                return {"closed_issue": repo, "number": number, "already_closed": True,
                        "html_url": (target or {}).get("html_url")}
            return {"survivor_closed": True, "already_closed": True,
                    "number": number, "survivor": survivor,
                    **({"classification_changed": True} if standing is True else {})}
        def _reconcile_ambiguous_close(intent_at: float) -> Json:
            read_failed = False
            try:
                target_now = gh.issue(owner, name, number)
            except Exception:  # noqa: BLE001 - still ambiguous; say so
                target_now = None
                read_failed = True
            if target_now is not None and target_now.get("state") == "open":
                # The target stands open after the
                # ambiguous send: this dispatch closed
                # nothing recovery may attribute, so
                # record that beside the ambiguous row
                # — a later closure is a successor's,
                # and recovery restores by replacement
                # instead of reopening it. The target
                # itself is never reopened here; it
                # already stands open.
                _record_close_dispatched(repo, number, survivor, intent_at, "observed_open")
                raise hand.HandError(f"GitHub did not confirm closing #{number}; nothing closed")
            standing, classified = survivor_read()
            survivor_closed = standing is not True or not classified
            # Only a verified closure — or a verified
            # absence, a 404 beside a repository that
            # answers — earns the cleanup result a
            # standing survivor otherwise implies. A
            # read-back that failed, or answered no
            # usable state, proves nothing about the
            # target: it stays unverified and the
            # checkpoint pending, however the
            # survivor reads.
            verified_closed = target_now is not None and target_now.get("state") == "closed"
            verified_absent = target_now is None and not read_failed and _repo_answers()
            if verified_closed or verified_absent:
                # The read-back proves the target
                # closed — or a 404 beside a
                # repository that answers proves it
                # absent — so the ordinary listing
                # cached while it stood open is
                # stale from this moment, exactly
                # as on the confirmed-PATCH path.
                # Attribution stays ambiguous: the
                # read proves the target's end,
                # never which operation caused it.
                # A failed read or an unverified
                # 404 proves neither and keeps the
                # pending path below.
                _forget_issues()
            if not (verified_closed or verified_absent):
                return {"close_unconfirmed": True, "target_unverified": True,
                        "number": number, "survivor": survivor,
                        "survivor_closed": survivor_closed,
                        **({"classification_changed": True} if standing is True and not classified else {})}
            if verified_closed and not _classified(target_now):
                # Closed, but no longer reading as
                # the selected ask: a verified
                # closure of a repurposed issue is
                # not this pair's cleanup, and no
                # reopen is authorized on a
                # read-back alone.
                return {"close_unconfirmed": True, "target_unverified": True,
                        "classification_changed": True,
                        "number": number, "survivor": survivor,
                        "survivor_closed": survivor_closed}
            return {"close_unconfirmed": True, "number": number, "survivor": survivor,
                    "survivor_closed": survivor_closed,
                    **({"classification_changed": True} if standing is True and not classified else {})}

        if _close_deadline_passed():
            # Enforced after the reads and immediately
            # before the PATCH, so a close queued past its
            # window never lands as a close recovery would
            # disown; recovery keeps its `closed_t` window
            # check for closes that did land inside it.
            return {"close_not_sent": True, "deadline_passed": True,
                    "number": number, "survivor": survivor}
        intent_at = _record_close_intent(repo, number, survivor, recovery_owner, recovery_nonce,
                                         title_prefix=expect_prefix)
        if intent_at is None:
            # No intent row, no PATCH: a close sent without
            # one could never be attributed by recovery, and
            # recovery must never undo a close it cannot
            # attribute. Nothing was sent.
            return {"close_not_sent": True, "ledger_unwritable": True,
                    "number": number, "survivor": survivor}
        if _close_deadline_passed():
            # The intent write itself can wait on other
            # writers past the deadline, as the create
            # paths' intent writes can: the PATCH is this
            # hand's to initiate, so the deadline is
            # rechecked here, immediately before sending.
            # This is the final deadline decision, and
            # it precedes the sending row: an attempt
            # refused here never publishes recovery
            # eligibility, so no successor's closure can
            # be attributed to it even when the
            # cancellation row below cannot be written
            # or the process stops before it. The
            # cancellation is belt-and-braces for ledger
            # readers; eligibility does not depend on it.
            _record_close_not_sent(repo, number, survivor, intent_at)
            return {"close_not_sent": True, "deadline_passed": True,
                    "number": number, "survivor": survivor}
        sending_ok = _record_close_sending(repo, number, survivor, intent_at,
                                           deadline=_close_deadline_epoch())
        if sending_ok and _close_deadline_passed():
            # The sending row's own write can wait on
            # other writers past the deadline: the row
            # stands, but the PATCH is still this
            # hand's to initiate, so an expired attempt
            # sends nothing and cancels its intent by
            # name — recovery never attributes a
            # closure to it, and its sending row is
            # stamped after the window recovery accepts.
            _record_close_not_sent(repo, number, survivor, intent_at)
            return {"close_not_sent": True, "deadline_passed": True,
                    "number": number, "survivor": survivor}
        if not sending_ok:
            # No sending row, no PATCH: recovery accepts an
            # intent only once this row stands, so a close
            # sent without it could never be attributed —
            # and this attempt, which sent nothing, can
            # never be mistaken for one that did. The
            # deadline decision stands at this
            # publication: the PATCH follows immediately,
            # with no refusal in between, so a sending
            # row standing always names an attempt that
            # was timely when it published.
            return {"close_not_sent": True, "ledger_unwritable": True,
                    "number": number, "survivor": survivor}
        # The target's classification is read again
        # immediately before the PATCH: the reads
        # above predate the intent and sending
        # writes, and an operator who repurposed
        # the target during that work must not meet
        # a number-only close. A target no longer
        # reading as the selected ask cancels the
        # send by name; one that cannot be read
        # sends nothing either — the close's
        # family-scoped guarantee is only as good
        # as this last read, and the close reply's
        # own title (checked after the PATCH)
        # witnesses the one call that remains.
        try:
            target_last = gh.issue(owner, name, number)
        except Exception:  # noqa: BLE001 - unverifiable target: send nothing
            _record_close_not_sent(repo, number, survivor, intent_at)
            raise hand.HandError(f"could not verify target #{number} before closing; nothing closed")
        if target_last is not None and target_last.get("state") == "open" \
                and not _classified(target_last):
            _record_close_not_sent(repo, number, survivor, intent_at)
            return {"classification_changed": True, "number": number, "survivor": survivor}
        if target_last is not None and target_last.get("state") not in ("open", "closed"):
            # An empty or malformed success reply proves
            # no state at all: send no PATCH, and claim
            # no closure the reads never showed.
            _record_close_not_sent(repo, number, survivor, intent_at)
            return {"close_unconfirmed": True, "target_unverified": True,
                    "number": number, "survivor": survivor}
        if target_last is None and not _repo_answers():
            # A 404 whose repository does not answer
            # either proves no absence: send nothing,
            # claim no closure, and keep the pair
            # pending on an unverified target.
            _record_close_not_sent(repo, number, survivor, intent_at)
            return {"close_unconfirmed": True, "target_unverified": True,
                    "number": number, "survivor": survivor}
        if target_last is not None and target_last.get("state") == "closed" \
                and not _classified(target_last):
            # As at the first pre-PATCH read: a
            # closed target outside the selected
            # family is a classification change,
            # never a successful duplicate cleanup.
            _record_close_not_sent(repo, number, survivor, intent_at)
            return {"classification_changed": True, "number": number, "survivor": survivor}
        if target_last is None or target_last.get("state") == "closed":
            _record_close_not_sent(repo, number, survivor, intent_at)
            _forget_issues()
            standing, classified = survivor_read()
            if standing is True and classified:
                return {"closed_issue": repo, "number": number, "already_closed": True,
                        "html_url": (target_last or {}).get("html_url")}
            return {"survivor_closed": True, "already_closed": True,
                    "number": number, "survivor": survivor,
                    **({"classification_changed": True} if standing is True else {})}
        if _close_deadline_passed():
            # The final target GET itself can finish
            # after the checkpoint ceiling: the PATCH
            # is still this hand's to initiate, so an
            # expired attempt sends nothing and cancels
            # its intent by name.
            _record_close_not_sent(repo, number, survivor, intent_at)
            return {"close_not_sent": True, "deadline_passed": True,
                    "number": number, "survivor": survivor}
        close_not_standing = False
        patch_answered = False
        patch_witness = False
        patch_closed: Json = {}
        try:
            closed = gh.close_issue(owner, name, number)
            patch_answered = True
            # The raw PATCH reply, kept apart from any
            # confirmation GET that replaces `closed`
            # below: only the reply itself can witness
            # that a retitle preceded the PATCH. A GET
            # read after the close proves the issue
            # stands closed, never when it was retitled,
            # so a GET-only retitle authorizes no reopen.
            patch_closed = closed
            patch_witness = closed.get("state") == "closed"
            if closed.get("state") != "closed":
                standing_target = gh.issue(owner, name, number)
                if standing_target is None or standing_target.get("state") != "closed":
                    close_not_standing = True
                    raise hand.HandError(f"GitHub did not confirm closing #{number}; nothing undone")
                closed = standing_target
            close_mark = closed.get("updated_at") or closed.get("closed_at")
            if close_mark is None:
                # The reply carried no timestamps to tie an
                # undo to: read the close back once so the
                # undo can still tell this close from a newer
                # one. A read-back that does not show the
                # close makes the outcome ambiguous, below.
                standing_target = gh.issue(owner, name, number)
                if standing_target is None or standing_target.get("state") != "closed":
                    close_not_standing = True
                    raise hand.HandError(f"GitHub did not confirm closing #{number}; nothing undone")
                closed = standing_target
                close_mark = closed.get("updated_at") or closed.get("closed_at")
        except hand.HandError as exc:
            if close_not_standing:
                # The PATCH was dispatched and a read-back
                # proved the target open after it: record
                # that, so recovery never attributes a
                # later closure to this send.
                _record_close_dispatched(repo, number, survivor, intent_at, "not_standing")
                raise
            if not isinstance(exc, GitHubError):
                raise
            # A GitHubError GitHub answered with a
            # refusal of the PATCH itself (a client
            # error that is neither a timeout nor a
            # rate limit) proves the close was
            # rejected, never committed: record
            # "rejected", so no later closure is
            # attributed to this send. That proof
            # holds only when the PATCH itself
            # raised: once GitHub answered the
            # PATCH, a later confirmation read's
            # failure — a 4xx of its own included —
            # says nothing about whether the close
            # committed, so it stays ambiguous, as
            # does every other GitHubError. Either
            # way the dispatch row records that the
            # PATCH was sent — and neither outcome
            # lets recovery reopen a closure on
            # this send's word alone.
            _record_close_dispatched(repo, number, survivor, intent_at,
                                     "rejected" if not patch_answered
                                     and _confirmed_rejection(exc) else "ambiguous")
            return _reconcile_ambiguous_close(intent_at)
        except Exception:  # noqa: BLE001 - an ambiguous close is reconciled, never assumed
            _record_close_dispatched(repo, number, survivor, intent_at, "ambiguous")
            return _reconcile_ambiguous_close(intent_at)
        # The witness is persisted only once the
        # PATCH reply itself proved the close: its
        # own state said closed and its title is
        # the title the confirmed close stands
        # under. A reply that never said closed —
        # confirmed only by the read-back above —
        # records the dispatch without a witness,
        # so an unconfirmed reply's words can
        # never authorize a later reopen.
        _reply_title = patch_closed.get("title")
        _witness = ({"witness_title": _reply_title,
                     "witness_closed_at": patch_closed.get("closed_at")}
                    if patch_witness and isinstance(_reply_title, str)
                    and _reply_title == closed.get("title") else None)
        _record_close_dispatched(repo, number, survivor, intent_at, "confirmed",
                                 close_mark if isinstance(close_mark, str) else None,
                                 witness=_witness)
        _forget_issues()
        # The success path verifies the target, not
        # only the survivor: the close reply is the
        # witness for the one call between the
        # pre-PATCH read and the PATCH itself. A
        # reply whose own readable title (or
        # creator) is already out of the family
        # proves the retitle landed before the
        # PATCH answered — this close hit a
        # repurposed issue, so it is restored open
        # and reported as a classification change,
        # never as a successful duplicate close. A
        # reply with no readable classification is
        # settled by one fresh read; a target that
        # read cannot classify leaves the close
        # unconfirmed rather than successful.
        def _target_out_of_family(issue: Json) -> bool:
            title = issue.get("title")
            if not isinstance(title, str):
                return False
            if expect_prefix is not None and not title.startswith(expect_prefix):
                return True
            if expect_creator is not None:
                user = issue.get("user")
                if isinstance(user, str) and user.lower() != expect_creator.lower():
                    return True
            return False

        def _witness_fields() -> Json:
            # The PATCH witness the caller persists beside
            # its checkpoint, so recovery can attribute
            # this closure later: the reply's own title
            # and the closure's stamp, both from that
            # one reply. A stamp borrowed from a later
            # read (close_mark) could name a newer
            # closure than the reply witnessed, so a
            # reply missing either half witnesses
            # nothing. The pair is held to the broker's
            # shape (a title with readable text, a
            # timezone-aware stamp): a witness the
            # broker would refuse on replay is never
            # emitted for the caller to persist.
            title = patch_closed.get("title")
            stamp = patch_closed.get("closed_at")
            if patch_witness and _valid_witness(title, stamp):
                return {"witness_title": title, "witness_closed_at": stamp}
            return {}

        def _restore_repurposed() -> Json:
            base: Json = {"classification_changed": True, "number": number,
                          "survivor": survivor, **_witness_fields()}
            try:
                note = guarded({"body": ("Reopening this issue: it was closed as a duplicate "
                                         "after its title had already changed, so the close "
                                         "did not belong to it. Sorry for the noise.")},
                               "comment", {"repo": repo, "number": number}, judge)["body"]
            except Exception:  # noqa: BLE001 - the reopen still runs; the note goes unsaid
                note = None
            try:
                standing_now = gh.issue(owner, name, number)
            except Exception:  # noqa: BLE001 - cannot attribute the closure; do not reopen on a guess
                return {**base, "reopen_failed": True, "undo_unconfirmed": True}
            if (standing_now is None or standing_now.get("state") != "closed"
                    or standing_now.get("title") != patch_closed.get("title")
                    or not isinstance(patch_closed.get("closed_at"), str)
                    or not patch_closed.get("closed_at")
                    or standing_now.get("closed_at") != patch_closed.get("closed_at")):
                # The closure this compensation would
                # reverse is no longer identifiably the
                # one the PATCH witness named (an
                # operator reopened and reclosed, or
                # retitled again, while the note was
                # screened): reopening would undo a
                # newer decision, so nothing is sent.
                return {**base, "reopen_failed": True, "undo_unconfirmed": True}
            # Re-verify the witness at the write
            # itself: the read above and this PATCH
            # are two calls, and an operator's
            # reopen-and-reclose between them would
            # make the reopen by number undo their
            # newer closure. A fresh read must still
            # name the witness closure — same title,
            # same stamp — and the event history's
            # last close-or-reopen entry must still
            # be that closure; anything else hands
            # off unconfirmed and sends nothing.
            try:
                at_write = gh.issue(owner, name, number)
            except Exception:  # noqa: BLE001 - cannot attribute the closure; do not reopen on a guess
                return {**base, "reopen_failed": True, "undo_unconfirmed": True}
            if (at_write is None or at_write.get("state") != "closed"
                    or at_write.get("title") != patch_closed.get("title")
                    or at_write.get("closed_at") != patch_closed.get("closed_at")):
                return {**base, "reopen_failed": True, "undo_unconfirmed": True}
            # Every page, as recovery reads history:
            # the witness closure may sit past the
            # first hundred events, and a history
            # that cannot be read whole proves
            # nothing either way.
            changes: list[tuple[str, str]] = []
            complete = False
            for page in range(1, 101):
                try:
                    events = gh.call("GET", f"/repos/{owner}/{name}/issues/{number}/events",
                                     query=(("per_page", "100"), ("page", str(page))))
                except Exception:  # noqa: BLE001 - unverified stays handed off
                    return {**base, "reopen_failed": True, "undo_unconfirmed": True}
                if not isinstance(events, list):
                    return {**base, "reopen_failed": True, "undo_unconfirmed": True}
                for event in events:
                    if isinstance(event, dict) and event.get("event") in ("closed", "reopened") \
                            and isinstance(event.get("created_at"), str):
                        changes.append((event["event"], event["created_at"]))
                if len(events) < 100:
                    complete = True
                    break
            if not complete:
                return {**base, "reopen_failed": True, "undo_unconfirmed": True}
            last_change = changes[-1] if changes else None
            if last_change is None or last_change[0] != "closed" \
                    or last_change[1] != patch_closed.get("closed_at"):
                return {**base, "reopen_failed": True, "undo_unconfirmed": True}
            # Order, not just the last entry: a
            # reopen and a reclose inside the
            # witness's one second leave the last
            # entry reading as the witness closure,
            # but the sequence closed → reopened →
            # closed proves the standing closure is
            # a successor's. Any reopened event
            # after the first closed event carrying
            # the witness stamp refuses the reopen.
            witness_stamp = patch_closed.get("closed_at")
            seen_witness_close = False
            for kind, stamp in changes:
                if kind == "closed" and stamp == witness_stamp:
                    seen_witness_close = True
                elif kind == "reopened" and seen_witness_close:
                    return {**base, "reopen_failed": True, "undo_unconfirmed": True}
            # The history read itself takes calls:
            # a retitle during it leaves the closure
            # stamp unchanged and the history check
            # blind to it. The target is read once
            # more, after the history, and must
            # still stand closed under the exact
            # witnessed title and stamp before the
            # reopen is sent.
            try:
                after_history = gh.issue(owner, name, number)
            except Exception:  # noqa: BLE001 - cannot attribute the closure; do not reopen on a guess
                return {**base, "reopen_failed": True, "undo_unconfirmed": True}
            if (after_history is None or after_history.get("state") != "closed"
                    or after_history.get("title") != patch_closed.get("title")
                    or after_history.get("closed_at") != patch_closed.get("closed_at")):
                return {**base, "reopen_failed": True, "undo_unconfirmed": True}
            try:
                reply = gh.reopen_issue(owner, name, number)
            except Exception:  # noqa: BLE001 - reported, never hidden: the caller re-lists
                return {**base, "reopen_failed": True, "undo_unconfirmed": True}
            # The response that confirms the reopen
            # must also carry the witnessed title:
            # a reply showing the issue open under
            # another title proves a retitle landed
            # before the PATCH answered, and a
            # later read that fails cannot wash
            # that contradiction away. A reply
            # without a usable title confirms
            # nothing by itself; the read-back
            # settles it, title included.
            confirming = reply if isinstance(reply, dict) \
                and reply.get("state") == "open" and reply.get("title") is not None else None
            back = None
            if confirming is None:
                try:
                    back = gh.issue(owner, name, number)
                except Exception:  # noqa: BLE001 - unconfirmed is an answer the caller acts on
                    back = None
                confirming = back if back is not None and back.get("state") == "open" else None
            if confirming is None:
                if isinstance(reply, dict) and reply.get("state") == "open":
                    # The PATCH itself confirmed the
                    # open state; only its title is
                    # missing and the read-back could
                    # not verify one. The reopen
                    # stands, so it is recorded and
                    # the cached listing invalidated
                    # on the PATCH's word — but the
                    # restored ask is unverified, so
                    # the undo answers unconfirmed
                    # and no explanation posts.
                    _record("reopen-issue", repo, False, number,
                            url=reply.get("html_url"))
                    _forget_issues()
                    return {**base, "reopened": True, "undo_unconfirmed": True,
                            "target_state": back.get("state")
                            if isinstance(back, dict)
                            and isinstance(back.get("state"), str) else "unknown"}
                return {**base, "reopen_failed": True, "undo_unconfirmed": True}
            # A confirming title that already differs
            # from the witnessed closure is evidence
            # the later reads below must not lose: if
            # they fail, this stands as the
            # contradiction instead of the restore
            # standing on the reply's state alone.
            confirming_title_changed = confirming.get("title") != patch_closed.get("title")
            _record("reopen-issue", repo, False, number,
                    url=(reply or {}).get("html_url") if isinstance(reply, dict) else None)
            _forget_issues()
            out: Json = {**base, "reopened": True, "target_restored": True}
            if note is None:
                # No note posts, but the restored
                # title is still verified: an
                # operator retitle or reclose
                # after the reopen makes the undo
                # unconfirmed, exactly as on the
                # noted path below. A read that
                # itself fails contradicts
                # nothing and leaves the
                # confirmed restore standing with
                # its later state unknown.
                out["comment_failed"] = True
                try:
                    restored = gh.issue(owner, name, number)
                except Exception:  # noqa: BLE001 - unverified subject, restore stands
                    if confirming_title_changed:
                        # The confirming response itself
                        # showed another title: that
                        # contradiction stands even
                        # though this read failed.
                        out["undo_unconfirmed"] = True
                        out["target_restored"] = False
                        out["target_state"] = "open"
                        out["classification_changed"] = True
                        return out
                    out["target_state"] = "unknown"
                    return out
                if restored is None or restored.get("state") != "open" \
                        or restored.get("title") != patch_closed.get("title"):
                    out["undo_unconfirmed"] = True
                    out["target_restored"] = False
                    if restored is None:
                        out["target_state"] = "absent"
                    elif restored.get("state") != "open":
                        out["target_state"] = restored.get("state")
                    else:
                        out["target_state"] = "open"
                        out["classification_changed"] = True
                elif confirming_title_changed:
                    # The confirming reply carried
                    # another title and this read
                    # shows the witnessed one again:
                    # the title flipped away and back
                    # in between, so the later match
                    # does not erase the reply's
                    # contradiction — the restore is
                    # not confirmed as the same ask.
                    out["undo_unconfirmed"] = True
                    out["target_restored"] = False
                    out["target_state"] = "open"
                    out["classification_changed"] = True
                return out
            # The explanation posts by number, so
            # the restored subject is rechecked:
            # it must still stand open under the
            # witnessed title, or the successor
            # would receive an account of a
            # reopen that was not its own.
            read_failed = False
            try:
                restored = gh.issue(owner, name, number)
            except Exception:  # noqa: BLE001 - unverified subject: the note goes unsaid
                restored = None
                read_failed = True
            if restored is None or restored.get("state") != "open" \
                    or restored.get("title") != patch_closed.get("title"):
                out["comment_failed"] = True
                out["comment_skipped_subject_changed"] = True
                if read_failed:
                    if confirming_title_changed:
                        # The confirming response itself
                        # showed another title: that
                        # contradiction stands even
                        # though this read failed, and
                        # no note claims this issue is
                        # the restored ask.
                        out["undo_unconfirmed"] = True
                        out["target_restored"] = False
                        out["target_state"] = "open"
                        out["classification_changed"] = True
                        return out
                    # The read itself failed and
                    # contradicts nothing: the
                    # confirmed restore stands, with
                    # the later state reported as
                    # unknown beside it.
                    out["target_state"] = "unknown"
                    return out
                # The later read contradicts the
                # restore — an operator closed or
                # retitled the issue after the
                # reopen PATCH. The reopen stays
                # as evidence the PATCH happened,
                # but the restoration is no longer
                # confirmed: the final state rides
                # separately and the undo is
                # unconfirmed, so the caller keeps
                # its checkpoint for reassessment
                # instead of reporting the issue
                # restored open over the
                # operator's close.
                out["undo_unconfirmed"] = True
                out["target_restored"] = False
                if restored is None:
                    out["target_state"] = "absent"
                elif restored.get("state") != "open":
                    out["target_state"] = restored.get("state")
                else:
                    out["target_state"] = "open"
                    out["classification_changed"] = True
                return out
            if confirming_title_changed:
                # The confirming reply carried
                # another title and this read shows
                # the witnessed one again: the
                # title flipped away and back in
                # between, so the later match does
                # not erase the reply's
                # contradiction. The undo stays
                # unconfirmed and no note claims
                # this issue is the restored ask.
                out["comment_failed"] = True
                out["comment_skipped_subject_changed"] = True
                out["undo_unconfirmed"] = True
                out["target_restored"] = False
                out["target_state"] = "open"
                out["classification_changed"] = True
                return out
            try:
                made = gh.comment(owner, name, number, note)
            except Exception:  # noqa: BLE001 - the reopen is confirmed either way
                out["comment_failed"] = True
                return out
            _record("comment", repo, False, made.get("id"), number=number, url=made.get("html_url"))
            return out

        if _target_out_of_family(closed):
            if not (patch_witness and _target_out_of_family(patch_closed)):
                # Only a confirmation GET showed the
                # new title: it proves the issue stands
                # closed, never that the retitle
                # preceded this PATCH, so it cannot
                # authorize a reopen. The raw PATCH
                # reply must itself read out of family
                # before compensation is sent.
                return {"close_unconfirmed": True, "classification_changed": True,
                        "number": number, "survivor": survivor, "target_unverified": True,
                        **_witness_fields()}
            return _restore_repurposed()
        if not _classified(closed):
            # The reply itself carried no readable
            # classification: one fresh read settles
            # what it can. A read still showing the
            # selected ask confirms the close. A
            # read showing the issue out of the
            # family cannot date the retitle to
            # before the PATCH — an operator may
            # have retitled the closed issue after
            # a valid close — so it restores
            # nothing and reports no success either:
            # the close stands unconfirmed, with
            # the classification change named, for
            # recovery to settle.
            try:
                target_after = gh.issue(owner, name, number)
            except Exception:  # noqa: BLE001 - unclassified target: never report success on a guess
                target_after = None
            if target_after is not None and _target_out_of_family(target_after):
                return {"close_unconfirmed": True, "classification_changed": True,
                        "number": number, "survivor": survivor, "target_unverified": True,
                        **_witness_fields()}
            if target_after is None or not _classified(target_after):
                return {"close_unconfirmed": True, "number": number, "survivor": survivor,
                        "target_unverified": True, **_witness_fields()}
        standing, classified = survivor_read()
        if standing is not True or not classified:
            return undo_close(unconfirmed=standing is None, close_mark=close_mark,
                              classification_changed=standing is True)
        comment_failed = False
        if text is not None:
            # The comment is its own public write by
            # number, naming the survivor: binding
            # the close does not bind it. An operator
            # who repurposed the target after the
            # valid close would receive a direction
            # to follow an unrelated ask, so the
            # target is read once more immediately
            # before the comment and must still
            # stand closed as this classification's
            # ask, under the closure this close
            # made. Anything else leaves the comment
            # unsent and the outcome unconfirmed for
            # recovery, never a success with the
            # notice skipped silently.
            try:
                target_now = gh.issue(owner, name, number)
            except Exception:  # noqa: BLE001 - unclassified target: never comment on a guess
                target_now = None
            if target_now is None or target_now.get("state") != "closed" \
                    or not _classified(target_now) \
                    or (patch_witness and target_now.get("closed_at") != patch_closed.get("closed_at")):
                return {"close_unconfirmed": True, "classification_changed": True,
                        "number": number, "survivor": survivor, "target_unverified": True,
                        **_witness_fields()}
            try:
                made = gh.comment(owner, name, number, text)
                _record("comment", repo, False, made.get("id"), number=number, url=made.get("html_url"))
            except Exception:  # noqa: BLE001 - checked below: a failed comment must not skip the survivor re-check
                comment_failed = True
            standing, classified = survivor_read()
            if standing is not True or not classified:
                return undo_close(unconfirmed=standing is None, close_mark=close_mark,
                                  prior_comment_failed=comment_failed,
                                  classification_changed=standing is True)
        _record("close-issue", repo, False, number, url=closed.get("html_url"))
        _forget_issues()
        out = {"closed_issue": repo, "number": number, "html_url": closed.get("html_url"),
               **({"closed_title": patch_closed.get("title"),
                   "closed_at": patch_closed.get("closed_at")} if patch_witness else {})}
        if comment_failed:
            out["comment_failed"] = True
        return out
    try:
        cache.forget("issues", f"{owner.lower()}/{name.lower()}")
    except Exception:  # noqa: BLE001 - the issue is closed either way; a stale listing only delays seeing it
        pass
    _record("close-issue", repo, False, number, url=closed.get("html_url"))
    return {"closed_issue": repo, "number": number, "html_url": closed.get("html_url"),
            **({"closed_title": closed.get("title"), "closed_at": closed.get("closed_at")}
               if patch_confirmed else {}),
            **({"confirmed_by_readback": True} if ordinary_readback_confirmed else {})}


def edit_issue(body: Any, gh: GitHubApi | None = None, *, judge: bool = True) -> Json:
    """A new title or body (or both) on an issue of an own repository,
    through the guard. In-process only (bin/lib/operator_digest.py edits its
    one issue in place each day): no verb edits one. `judge=False` as in
    `open_issue`."""
    body = _body(body, ("repo", "number"), ("title", "body"))
    owner, name, repo = _own_repo(body["repo"], "edits issues")
    number = _number(body, "number")
    given = {key: _string(body, key) for key in ("title", "body") if key in body}
    if not given:
        raise hand.HandError('an edit sets "title", "body" or both')
    fields = guarded(given, "issue", {"repo": repo, "number": number}, judge)
    if hand.dry_run():
        return {"dry_run": True, "would_edit_issue": repo, "number": number, **fields}
    gh = gh or GitHubApi.from_settings()
    edited = gh.edit_issue(owner, name, number, fields)
    _record("edit-issue", repo, False, number, fields=sorted(fields), url=edited.get("html_url"))
    return {"edited_issue": repo, "number": number, "html_url": edited.get("html_url")}


def edit_pr(body: Any, gh: GitHubApi | None = None) -> Json:
    """A new title or body (or both) on a pull request of an own repository,
    through the guard. In-process only (the mind's clone revising its own
    pull request, teeny_hands.build.mindclone): no verb edits one."""
    body = _body(body, ("repo", "number"), ("title", "body"))
    owner, name, repo = _own_repo(body["repo"], "edits pull requests")
    number = _number(body, "number")
    given = {key: _string(body, key) for key in ("title", "body") if key in body}
    if not given:
        raise hand.HandError('an edit sets "title", "body" or both')
    fields = guarded(given, "pr", {"repo": repo, "number": number})
    if hand.dry_run():
        return {"dry_run": True, "would_edit_pr": repo, "number": number, **fields}
    gh = gh or GitHubApi.from_settings()
    edited = gh.edit_pr(owner, name, number, fields)
    _record("edit-pr", repo, False, number, fields=sorted(fields), url=edited.get("html_url"))
    return {"edited_pr": repo, "number": number, "html_url": edited.get("html_url")}


def close_pr(body: Any, gh: GitHubApi | None = None) -> Json:
    """Closes a pull request of an own repository, never merging it, after an
    optional last comment through the guard. In-process only (the mind
    closing its own pull request, teeny_hands.build.mindclone, which also
    holds who wrote it and which branch it is on)."""
    body = _body(body, ("repo", "number"), ("comment",))
    owner, name, repo = _own_repo(body["repo"], "closes pull requests")
    number = _number(body, "number")
    text = None
    if "comment" in body:
        text = guarded({"body": _string(body, "comment")}, "comment", {"repo": repo, "number": number})["body"]
    if hand.dry_run():
        return {"dry_run": True, "would_close_pr": repo, "number": number, "comment": text}
    gh = gh or GitHubApi.from_settings()
    if text is not None:
        made = gh.comment(owner, name, number, text)
        _record("comment", repo, False, made.get("id"), number=number, url=made.get("html_url"))
    closed = gh.close_pr(owner, name, number)
    _record("close-pr", repo, False, number, url=closed.get("html_url"))
    return {"closed_pr": repo, "number": number, "html_url": closed.get("html_url")}


def reply_thread(body: Any, gh: GitHubApi | None = None) -> Json:
    """A reply in a review thread of an own repository's pull request,
    through the guard. In-process only (the babysitter's agent's answers,
    teeny_hands.babysit.sitter, which holds whose pull request and which
    threads): no verb replies in one."""
    body = _body(body, ("repo", "number", "thread_id", "body"))
    _, _, repo = _own_repo(body["repo"], "answers review threads")
    number, thread = _number(body, "number"), _string(body, "thread_id")
    text = guarded({"body": _string(body, "body")}, "comment", {"repo": repo, "number": number})["body"]
    if hand.dry_run():
        return {"dry_run": True, "would_reply": repo, "number": number, "thread_id": thread, "body": text}
    made = (gh or GitHubApi.from_settings()).reply_thread(thread, text)
    _record("reply-thread", repo, False, thread, number=number, url=made.get("html_url"))
    return {"replied": repo, "number": number, "thread_id": thread, "html_url": made.get("html_url")}


def resolve_thread(body: Any, gh: GitHubApi | None = None) -> Json:
    """Resolves a review thread of an own repository's pull request; `last` is
    its newest comment as it was resolved. In-process only, as `reply_thread`."""
    body = _body(body, ("repo", "number", "thread_id"))
    _, _, repo = _own_repo(body["repo"], "resolves review threads")
    number, thread = _number(body, "number"), _string(body, "thread_id")
    if hand.dry_run():
        return {"dry_run": True, "would_resolve": repo, "number": number, "thread_id": thread}
    done = (gh or GitHubApi.from_settings()).resolve_thread(thread)
    _record("resolve-thread", repo, False, thread, number=number)
    return {"resolved": bool(done.get("resolved")), "number": number, "thread_id": thread, "last": done.get("last")}


def reopen_thread(body: Any, gh: GitHubApi | None = None) -> Json:
    """Opens a thread `resolve_thread` resolved again. In-process only."""
    body = _body(body, ("repo", "number", "thread_id"))
    _, _, repo = _own_repo(body["repo"], "reopens review threads")
    number, thread = _number(body, "number"), _string(body, "thread_id")
    if hand.dry_run():
        return {"dry_run": True, "would_reopen": repo, "number": number, "thread_id": thread}
    (gh or GitHubApi.from_settings()).reopen_thread(thread)
    _record("reopen-thread", repo, False, thread, number=number)
    return {"reopened": True, "number": number, "thread_id": thread}


def fork(body: Any, gh: GitHubApi | None = None) -> Json:
    body = _body(body, ("repo",))
    owner, name = split_repo(body["repo"])
    repo = f"{owner}/{name}"
    if is_own(owner):
        raise hand.Refused(f"{repo} is already Teeny's own", rule="owner")
    if hand.dry_run():
        return {"dry_run": True, "would_fork": repo}
    gh = gh or GitHubApi.from_settings()
    _own_identity(gh)
    made = gh.fork(owner, name)
    _record("fork", repo, True, made.get("full_name"))
    return {"forked": repo, "repo": made}
