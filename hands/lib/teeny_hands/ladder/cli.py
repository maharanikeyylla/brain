"""The verbs of hands/ladder (docs/hands.md, "ladder"; docs/roadmap.md, G3).

  R  report     each capability's level on the autonomy ladder and what the
                next one still needs (bin/lib/autonomy.py, frozen)
  R  fences     the fence ids docs/governance.md names, with each fence
  A  propose    stdin {fence, title, ask, evidence, would_do, risk}: one fence
                proposal, as an issue on Teeny's own repository labelled
                `fence-proposal`, at most one in PROPOSAL_DAYS

A proposal asks; it never changes anything. Teeny can't send a diff to a
frozen path (the frozen-path gate refuses it), so this is the only way it
asks for more freedom, and the operator answers in the issue
(docs/governance.md, "How a fence changes"). The body is built here, not by
the model: the model's words go in their own sections, and the ladder's
numbers for the capability come from frozen code, so a proposal can't
overstate its evidence. Every word goes through the guard (`gh open-issue`).
Under DRY_RUN it answers with the issue it would open and records nothing.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
import sys
from pathlib import Path
from typing import Any, Mapping

from .. import hand

LABEL = "fence-proposal"
#: One proposal a week at most (DIRECTIVE.md, Level 5; docs/roadmap.md, G3).
PROPOSAL_DAYS = 7
DEFAULT_REPO = "tiny-terminal/brain"
FIELDS = {"fence": 60, "title": 120, "ask": 1500, "evidence": 3000, "would_do": 1500, "risk": 1500}
_SCHEMA = """
CREATE TABLE IF NOT EXISTS fence_proposals (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    at      REAL NOT NULL,
    fence   TEXT NOT NULL,
    repo    TEXT NOT NULL,
    number  INTEGER
);
CREATE TABLE IF NOT EXISTS fence_proposal_pending (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    at      REAL NOT NULL,
    fence   TEXT NOT NULL,
    repo    TEXT NOT NULL,
    title   TEXT NOT NULL,
    body    TEXT NOT NULL,
    op      TEXT NOT NULL,
    fingerprint TEXT
);
"""


def _autonomy():
    lib = Path(__file__).resolve().parents[3].parent / "bin" / "lib"
    if str(lib) not in sys.path:
        sys.path.insert(0, str(lib))
    import autonomy  # noqa: PLC0415

    return autonomy


def report(_args: Any = None, _body: Any = None) -> Mapping[str, Any]:
    a = _autonomy()
    root = hand.root()
    try:
        out = a.report(root, hand.secrets_dir(), hand.state_dir())
    except a.LadderError as exc:
        raise hand.HandError(str(exc)) from None
    # What Teeny reads: levels, drops by kind and day only, what is still needed.
    return {"capabilities": [{
        "capability": c["capability"], "level": c["level"], "effective": c["effective"], "next": c["next"],
        "dropped_by": sorted({d["event"] for d in c["drops"]}), "still_needs": c["still_needs"],
        "evidence": [{k: e[k] for k in ("proof", "has", "need", "met")} for e in c["evidence"]],
    } for c in out["capabilities"]]}


def fence_table() -> dict[str, str]:
    """docs/governance.md's fences: id -> the fence, in its words."""
    try:
        text = (hand.root() / "docs" / "governance.md").read_text(encoding="utf-8")
    except OSError:
        return {}
    section = text.split("\n## The fences\n", 1)[-1].split("\n## ", 1)[0]
    out: dict[str, str] = {}
    for line in section.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) == 4 and re.fullmatch(r"[a-z][a-z0-9-]*", cells[0]):
            out[cells[0]] = cells[1]
    return out


def fences(_args: Any = None, _body: Any = None) -> Mapping[str, Any]:
    a = _autonomy()
    return {"fences": [{"id": k, "fence": v} for k, v in fence_table().items()],
            "capabilities": [f"ladder:{c}" for c in a.CAPABILITIES]}


def _clean(body: Any) -> dict[str, str]:
    if not isinstance(body, dict):
        raise hand.Refused("a proposal is a JSON object", rule="shape")
    extra = set(body) - set(FIELDS)
    if extra:
        raise hand.Refused(f"unknown fields: {', '.join(sorted(extra))}", rule="shape")
    out = {}
    for name, limit in FIELDS.items():
        value = body.get(name)
        if not isinstance(value, str) or not value.strip():
            raise hand.Refused(f"a proposal needs {name}", rule="shape")
        if len(value) > limit:
            raise hand.Refused(f"{name} is over {limit} characters", rule="shape")
        out[name] = value.strip()
    return out


def build(fields: Mapping[str, str]) -> dict[str, str]:
    """The issue: the fence named, the ask, Teeny's evidence, the ladder's own
    numbers, what it would do, the risk."""
    table = fence_table()
    fence = fields["fence"]
    lines: list[str]
    if fence.startswith("ladder:"):
        cap = fence.split(":", 1)[1]
        got = {c["capability"]: c for c in report()["capabilities"]}.get(cap)
        if got is None:
            raise hand.Refused(f"no capability {cap!r} on the ladder", rule="fence")
        named = f"the autonomy ladder: `{cap}`, at L{got['level']}"
        ladder = [f"- level: L{got['level']}" + (f" (dropped to L{got['effective']})" if got["effective"] != got["level"]
                                                 else ""),
                  "- still needed for the next level, by the ladder's own count: "
                  + ("; ".join(got["still_needs"]) or "nothing; the evidence is in")]
    elif fence in table:
        named = f"`{fence}`: {table[fence]}"
        ladder = ["- this is a fence, not a level: it moves only by the operator's pull request"]
    else:
        raise hand.Refused(f"no fence {fence!r} in docs/governance.md (hands/ladder fences)", rule="fence")
    lines = [f"**Fence:** {named}", "", "## What I am asking for", "", fields["ask"], "",
             "## My evidence", "", fields["evidence"], "", "## What the ladder says (frozen code, not me)", "", *ladder,
             "", "## What I would do with it", "", fields["would_do"], "", "## What could go wrong", "", fields["risk"],
             "", "---", "A fence proposal from Teeny (docs/governance.md, \"How a fence changes\"). It changes nothing "
             "by itself: the operator answers here, and lands any change in a pull request of their own."]
    return {"title": f"fence-proposal: {fields['title']}", "body": "\n".join(lines)}


def _fingerprint(fields: Mapping[str, str]) -> str:
    """The proposer's cleaned words, fingerprinted: a
    pending retry matches only when every immutable
    field matches, while the ladder's own numbers in
    the built body (report-only, read fresh on every
    build) stay outside the comparison."""
    named = json.dumps({name: fields[name] for name in FIELDS}, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(named.encode()).hexdigest()


def _ensure_fingerprint(conn) -> None:
    # The check and the migration run inside the
    # proposal lock (propose calls this there), so two
    # concurrent proposals cannot both read a missing
    # column and both ALTER; the duplicate-column
    # tolerance covers a writer outside that lock (a
    # hand run by hand beside the pinned job) landing
    # the same migration between the check and ours.
    cols = {row[1] for row in conn.execute("PRAGMA table_info(fence_proposal_pending)")}
    if cols and "fingerprint" not in cols:
        try:
            conn.execute("ALTER TABLE fence_proposal_pending ADD COLUMN fingerprint TEXT")
        except sqlite3.OperationalError as exc:
            if "duplicate column" not in str(exc).lower():
                raise


def _recent(conn) -> int:
    since = hand.now() - PROPOSAL_DAYS * 86400
    return conn.execute("SELECT COUNT(*) FROM fence_proposals WHERE at >= ?", (since,)).fetchone()[0]


def _ledger_outcome(op: Any, repo: Any) -> str | None:
    """The create ledger's outcome for this
    operation — `opened`, `failed`, `not_sent`,
    `no_record`, or `uncertain` — or None when
    the ledger cannot be read, which proves
    nothing either way."""
    from ..gh import actions  # noqa: PLC0415

    try:
        outcome = actions.create_outcome({"repo": repo, "nonce": op})
    except Exception:  # noqa: BLE001 - an unreadable ledger proves nothing
        return None
    if isinstance(outcome, dict) and isinstance(outcome.get("outcome"), str):
        return outcome["outcome"]
    return None


def _ledger_verdict(op: Any, repo: Any) -> dict | None:
    """One ledger read's raw verdict dict, or
    None when the read itself failed: the
    replay decides opened, unpublished and
    uncertain from this one answer, retrying
    a failed read once so a transient failure
    never strands a confirmed opening."""
    from ..gh import actions  # noqa: PLC0415

    try:
        outcome = actions.create_outcome({"repo": repo, "nonce": op})
    except Exception:  # noqa: BLE001 - an unreadable ledger proves nothing
        return None
    return outcome if isinstance(outcome, dict) else None


def _ledger_opened(op: Any, repo: Any) -> dict | None:
    """The ledger's proof that this exact
    operation opened a numbered issue — the
    read-only verdict a replay may complete a
    reservation from even when new external
    creates are disabled — or None when the
    ledger proves no such opening (uncertain,
    unpublished, or unreadable)."""
    from ..gh import actions  # noqa: PLC0415

    try:
        outcome = actions.create_outcome({"repo": repo, "nonce": op})
    except Exception:  # noqa: BLE001 - an unreadable ledger proves nothing
        return None
    if (isinstance(outcome, dict) and outcome.get("outcome") == "opened"
            and isinstance(outcome.get("number"), int)):
        return outcome
    return None


def _confirmed_rejection(op: str, repo: str) -> bool:
    """Whether the hand ledger proves this operation
    did not publish: its outcome is `failed` (GitHub
    rejected the POST) or `not_sent`. An uncertain or
    unreadable outcome proves nothing and keeps the
    reservation."""
    return _ledger_outcome(op, repo) in ("failed", "not_sent")


def _proven_unpublished(op: Any, repo: Any) -> bool:
    """Whether the create ledger proves this
    operation never published: a recorded
    rejection, a refusal recorded unsent, or no
    ledger row at all — every create the hand
    sends first writes its intent row, so a
    readable ledger without one proves no POST
    was sent. An uncertain or opened outcome, or
    an unreadable ledger, proves nothing."""
    return _ledger_outcome(op, repo) in ("failed", "not_sent", "no_record")


def propose(_args: Any, body: Any, gh: Any = None) -> Mapping[str, Any]:
    from ..gh import actions, client  # noqa: PLC0415

    fields = _clean(body)
    issue = build(fields)
    repo = hand.setting("LADDER_ISSUE_REPO", DEFAULT_REPO) or DEFAULT_REPO
    conn = hand.open_db(_SCHEMA)
    try:
        if _recent(conn):
            raise hand.Refused(f"one fence proposal in {PROPOSAL_DAYS} days; the last is still recent", rule="weekly")
    finally:
        conn.close()
    with hand.lock("fence-proposal", timeout=30):
        conn = hand.open_db(_SCHEMA)
        try:
            # Inside the lock, before any pending row is
            # read: the fingerprint migration is part of
            # proposal processing, and serializing it
            # here means one proposal migrates and the
            # next reads the column standing.
            _ensure_fingerprint(conn)
            # The weekly slot is reserved before a
            # proposal create is sent, not after it
            # answers: a create GitHub accepted whose
            # reply was lost leaves a pending row under
            # its identity, and the next proposal —
            # even different words — reconciles that
            # row before it may be admitted, so the
            # one-in-seven-days rule holds while the
            # first create is unresolved.
            pending = conn.execute(
                "SELECT id, at, fence, repo, title, body, op, fingerprint FROM fence_proposal_pending "
                "ORDER BY id ASC LIMIT 1").fetchone()
            send_repo = None
            if pending is not None:
                pid, pat, pfence, prepo, ptitle, pbody, pop, pfingerprint = pending
                try:
                    client.split_repo(prepo)
                except Exception:
                    # A reservation saved under a repository
                    # the hand rejects before sending (a bare
                    # `brain`, say) could never have reached
                    # GitHub: retire it here instead of
                    # replaying the invalid slug forever, and
                    # let this proposal reserve afresh under
                    # the corrected setting below. A valid
                    # repository's uncertain create keeps
                    # its reservation. A rehearsal deletes
                    # nothing — the row stands for the live
                    # retry's cleanup — but it previews the
                    # proposal that retry would submit
                    # after discarding the invalid
                    # reservation: the current submission,
                    # never the reserved one under the
                    # corrected repository.
                    if not hand.dry_run():
                        with hand.transaction(conn):
                            conn.execute("DELETE FROM fence_proposal_pending WHERE id = ?", (pid,))
                    pending = None
            if pending is not None:
                pid, pat, pfence, prepo, ptitle, pbody, pop, pfingerprint = pending
                # The same proposal retrying — every
                # immutable cleaned field matching the
                # reservation's fingerprint — sends its
                # freshly built body under the pending
                # identity (the ladder's numbers in it
                # refresh freely); a different proposal,
                # even under the same title, reconciles
                # the pending one exactly as stored and
                # is never answered with its success. A
                # reservation from before fingerprints
                # matches on the fence and title it kept.
                same = prepo == repo and (
                    pfingerprint == _fingerprint(fields) if pfingerprint
                    else pfence == fields["fence"] and ptitle == issue["title"])
                send_body = issue["body"] if same else pbody
                if send_repo is None:
                    send_repo = prepo
                got = None
                try:
                    got = actions.open_issue({"repo": send_repo, "title": ptitle, "body": send_body, "op": pop}, gh)
                except Exception as exc:
                    # Only a proven unpublished outcome
                    # releases the reservation: the
                    # exception class alone proves
                    # nothing — a cap refusal raises
                    # Refused before the ledger is even
                    # read, and a guard refusal whose
                    # reconciliation stayed uncertain
                    # re-raises with the earlier create
                    # still possibly standing. The
                    # ledger reconciliation decides: a
                    # recorded rejection, a refusal
                    # recorded unsent, or no intent row
                    # at all (every sent create writes
                    # one first) proves nothing
                    # published, so corrected words can
                    # go instead of replaying the
                    # refused text forever. An uncertain
                    # or opened outcome keeps the
                    # reservation. A rehearsal releases
                    # nothing: deleting the row would
                    # change stored state during a
                    # preview, so the preview's own error
                    # is the answer and a live retry does
                    # the cleanup. The released answer
                    # names a GitHub rejection only when
                    # the ledger recorded one (`failed`):
                    # a `no_record` cleanup — client
                    # setup failing before any request,
                    # a missing token say — returns the
                    # original error, which correcting
                    # the proposal text cannot fix.
                    if not hand.dry_run():
                        # The refusal may precede any
                        # ledger read — the external
                        # cap refuses before the hand
                        # checks its ledger — while an
                        # earlier attempt under this
                        # exact operation already
                        # opened its issue. The
                        # read-only ledger verdict
                        # completes the reservation
                        # then: the weekly record
                        # lands and the replay answers
                        # from the recorded issue,
                        # authorizing no new create and
                        # bypassing no cap for new
                        # sends. An uncertain verdict
                        # proves nothing and keeps the
                        # reservation, below.
                        verdict = _ledger_verdict(pop, prepo)
                        if verdict is None:
                            verdict = _ledger_verdict(pop, prepo)
                        opened = verdict if (verdict is not None
                                             and verdict.get("outcome") == "opened"
                                             and isinstance(verdict.get("number"), int)) else None
                        if opened is not None:
                            got = {"opened_issue": prepo, "number": opened["number"],
                                   "html_url": opened.get("html_url"),
                                   "title": opened.get("title") or ptitle,
                                   "already_opened": True}
                        else:
                            outcome = verdict.get("outcome") if verdict is not None else None
                            if outcome in ("failed", "not_sent", "no_record"):
                                with hand.transaction(conn):
                                    conn.execute("DELETE FROM fence_proposal_pending WHERE id = ?", (pid,))
                                if outcome == "failed":
                                    raise hand.HandError(
                                        "GitHub rejected the pending fence proposal; its weekly slot is "
                                        "released, so a corrected proposal may go") from None
                    if got is None:
                        raise
                if got.get("dry_run"):
                    return {"dry_run": True, "would_open_issue": send_repo, "label": LABEL, "fence": pfence,
                            "title": got["title"], "body": got["body"]}
                if got.get("open_not_sent") and not got.get("open_uncertain"):
                    # open_not_sent alone proves
                    # nothing — an unreadable ledger
                    # answers it too — so the ledger
                    # decides, as on the exception
                    # path: a proven unpublished
                    # outcome releases the retained
                    # reservation instead of letting
                    # a later proposal publish it.
                    verdict = _ledger_verdict(pop, prepo)
                    if verdict is None:
                        verdict = _ledger_verdict(pop, prepo)
                    if (verdict is not None and verdict.get("outcome") == "opened"
                            and isinstance(verdict.get("number"), int)):
                        # The unsent answer came from
                        # the cap, but the ledger
                        # proves this operation
                        # already opened its issue:
                        # complete the reservation
                        # from that proof, exactly as
                        # on the exception path.
                        got = {"opened_issue": prepo, "number": verdict["number"],
                               "html_url": verdict.get("html_url"),
                               "title": verdict.get("title") or ptitle,
                               "already_opened": True}
                    else:
                        outcome = verdict.get("outcome") if verdict is not None else None
                        if outcome in ("failed", "not_sent", "no_record"):
                            with hand.transaction(conn):
                                conn.execute("DELETE FROM fence_proposal_pending WHERE id = ?", (pid,))
                            if outcome == "failed":
                                raise hand.HandError(
                                    "GitHub rejected the pending fence proposal; its weekly slot is "
                                    "released, so a corrected proposal may go") from None
                            raise hand.HandError(
                                "the pending fence proposal was not sent; its weekly slot is "
                                "released, so a corrected proposal may go") from None
                        raise hand.HandError("whether GitHub accepted the pending fence proposal is still "
                                             "unknown; the weekly slot stays reserved until it reconciles")
                if got.get("open_uncertain"):
                    raise hand.HandError("whether GitHub accepted the pending fence proposal is still "
                                         "unknown; the weekly slot stays reserved until it reconciles")
                with hand.transaction(conn):
                    # The weekly slot is stamped when the
                    # proposal is confirmed, never at the
                    # reservation: a process that stopped
                    # after reserving and reconciles eight
                    # days later creates the issue then,
                    # and the next proposal's week runs
                    # from that creation, not from the
                    # stale reservation.
                    conn.execute("INSERT INTO fence_proposals (at, fence, repo, number) VALUES (?, ?, ?, ?)",
                                 (hand.now(), pfence, prepo, got.get("number")))
                    conn.execute("DELETE FROM fence_proposal_pending WHERE id = ?", (pid,))
                if not same:
                    # The recovered proposal is the one
                    # that stands: run its best-effort
                    # label step before refusing the new
                    # one, or no later run ever labels it
                    # (each meets the weekly refusal
                    # first).
                    if got.get("number"):
                        owner, name = client.split_repo(prepo)
                        try:
                            api = gh or client.GitHubApi.from_settings()
                            api.call("POST", f"/repos/{owner}/{name}/issues/{int(got['number'])}/labels",
                                     body={"labels": [LABEL]})
                        except Exception:  # noqa: BLE001 - the issue is open either way
                            pass
                    raise hand.Refused(f"one fence proposal in {PROPOSAL_DAYS} days", rule="weekly")
                fields = {**fields, "fence": pfence}
                repo = prepo
            if pending is None:
                # The repository is validated before any
                # pending row is inserted: a slug the hand
                # would reject before sending must never
                # become a reservation every retry replays.
                try:
                    client.split_repo(repo)
                except Exception:
                    raise hand.HandError(
                        f"LADDER_ISSUE_REPO {repo!r} is not OWNER/REPO; no proposal was reserved") from None
                if _recent(conn):
                    raise hand.Refused(f"one fence proposal in {PROPOSAL_DAYS} days", rule="weekly")
                # One identity per proposal occasion: the
                # recorded-proposal count names this round, so
                # a retry before anything is recorded
                # reconciles under the same identity, while
                # next week's proposal of the same words is a
                # new create. The identity is the proposer's
                # own words alone: the ladder's numbers in the
                # body are read fresh on every build, and
                # evidence moving between an uncertain create
                # and its retry (0/5 to 1/5) must not rename
                # the operation and file the proposal twice.
                occasion = conn.execute("SELECT COUNT(*) FROM fence_proposals").fetchone()[0]
                op = hashlib.sha256(
                    f"{repo}\n{fields['fence']}\n{occasion}\n{fields['title']}\n"
                    f"{fields['ask']}\n{fields['evidence']}\n{fields['would_do']}\n"
                    f"{fields['risk']}".encode()).hexdigest()[:32]
                if not hand.dry_run():
                    with hand.transaction(conn):
                        conn.execute(
                            "INSERT INTO fence_proposal_pending (at, fence, repo, title, body, op, fingerprint) "
                            "VALUES (?, ?, ?, ?, ?, ?, ?)",
                            (hand.now(), fields["fence"], repo, issue["title"], issue["body"], op,
                             _fingerprint(fields)))
                try:
                    got = actions.open_issue({"repo": repo, **issue, "op": op}, gh)
                except hand.Refused:
                    # Refused before any POST: the
                    # reservation is released, so a
                    # corrected proposal may go. (A
                    # rehearsal reserved nothing, so
                    # there is nothing to release.)
                    if not hand.dry_run():
                        with hand.transaction(conn):
                            conn.execute("DELETE FROM fence_proposal_pending WHERE op = ?", (op,))
                    raise
                except Exception:
                    # As on the replay path: a proven
                    # unpublished outcome releases the
                    # reservation this call just made —
                    # a recorded rejection, a refusal
                    # recorded unsent, or no ledger
                    # row at all (client setup failing
                    # before any request, a missing
                    # token say, which returns the
                    # original error correcting the
                    # text cannot fix); anything the
                    # ledger cannot prove unpublished
                    # keeps it. A rehearsal releases
                    # nothing.
                    if not hand.dry_run():
                        outcome = _ledger_outcome(op, repo)
                        if outcome in ("failed", "not_sent", "no_record"):
                            with hand.transaction(conn):
                                conn.execute("DELETE FROM fence_proposal_pending WHERE op = ?", (op,))
                            if outcome == "failed":
                                raise hand.HandError(
                                    "GitHub rejected the fence proposal; its weekly slot is released, "
                                    "so a corrected proposal may go") from None
                    raise
                if got.get("dry_run"):
                    return {"dry_run": True, "would_open_issue": repo, "label": LABEL, "fence": fields["fence"],
                            "title": got["title"], "body": got["body"]}
                if got.get("open_uncertain"):
                    # GitHub may have accepted it: the
                    # pending row stands and reserves the
                    # weekly slot; a retry reconciles it
                    # under the same identity instead of
                    # filing a second proposal.
                    raise hand.HandError("whether GitHub accepted the fence proposal is unknown; "
                                         "its weekly slot is reserved, try again to reconcile it")
                if got.get("open_not_sent"):
                    # Nothing was sent and no earlier
                    # attempt stands under this identity
                    # (the hand could not record its
                    # intent): release the reservation, so
                    # the weekly cap is not spent on an
                    # issue that never opened.
                    with hand.transaction(conn):
                        conn.execute("DELETE FROM fence_proposal_pending WHERE op = ?", (op,))
                    raise hand.HandError("the fence proposal was not sent: the hand could not record its intent; "
                                         "nothing was recorded, try again")
                with hand.transaction(conn):
                    conn.execute("INSERT INTO fence_proposals (at, fence, repo, number) VALUES (?, ?, ?, ?)",
                                 (hand.now(), fields["fence"], repo, got.get("number")))
                    conn.execute("DELETE FROM fence_proposal_pending WHERE op = ?", (op,))
        finally:
            conn.close()
    labelled = False
    if got.get("number"):
        owner, name = client.split_repo(repo)
        try:
            api = gh or client.GitHubApi.from_settings()
            api.call("POST", f"/repos/{owner}/{name}/issues/{int(got['number'])}/labels", body={"labels": [LABEL]})
            labelled = True
        except Exception:  # noqa: BLE001 - the issue is open either way; the title says what it is
            labelled = False
    return {"opened_issue": repo, "number": got.get("number"), "html_url": got.get("html_url"), "label": labelled,
            "fence": fields["fence"]}


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="hands/ladder", description="The autonomy ladder, and fence proposals.")
    verbs = p.add_subparsers(dest="verb")
    verbs.add_parser("report").set_defaults(handler=report)
    verbs.add_parser("fences").set_defaults(handler=fences)
    verbs.add_parser("propose").set_defaults(handler=lambda a, b: propose(a, b), takes_body=True)
    return p


def main(argv: list[str]) -> int:
    return hand.run("ladder", parser(), argv)
