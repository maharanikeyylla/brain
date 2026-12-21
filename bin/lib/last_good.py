"""The last-good boot (docs/evolve.md, "Phase C", restart): when the doctor
or the boot fails on a checkout bin/evolve just promoted, bin/spine boots the
commit that ran before it.

    python3 bin/lib/last_good.py record ROOT STATE COMMIT [GEN]
    python3 bin/lib/last_good.py fallback ROOT STATE REASON
    python3 bin/lib/last_good.py status STATE

`record` writes STATE/last-good ({commit, gen, at}): bin/evolve calls it
with the outgoing commit just before it restarts the core on a promotion.

`fallback` is bin/spine's: it checks out STATE/last-good's commit, detached,
in ROOT and records STATE/spine-fallback.json ({from, to, reason, at}). It
exits 0 when it switched (bin/spine then boots again, once), and 1 when there
is nothing to fall back to: no last-good, the checkout already at it, a
fallback already done for it, tracked edits in the checkout (never thrown
away), or a lab spine (SPINE_LAB=1). Only a promotion writes last-good, and
promotion is off unless EVOLVE_AUTO_PROMOTE=1, so a checkout that never
promoted never falls back.

Before it may switch, `fallback` repairs the deferred queue the older tick
is about to read (docs/mind.md, "A rollback that puts an older tick back in
charge"): the merge bin/lib/tick.py's `_load_deferred` performs — fenced
terminal records merge their plain twins away by admission identity, fenced
creates merge their shared copies away, and records the current reader
keeps fenced move out of the shared file — is run once over
STATE/tick/deferred.json and STATE/tick/deferred-fenced.json and the merged
queue is saved. The repair runs under the tick lock a beat holds for its
whole run (STATE/locks/tick.lock): a detached beat can still be inside
`resume` while the core is stopped, and its persisted outcome must not be
overwritten by a repair working from an earlier snapshot. While that lock
is busy the repair does not run at all. The repair is a required step, not a courtesy: when a queue
file cannot be read or the merged queue cannot be written, `fallback` fails
and the older tick stays stopped, because that tick reads only
deferred.json and would dispatch a decided record's plain twin — an expired
or refused `reply_x` or `post_x` publishing as if never decided.

While STATE/spine-fallback.json exists, bin/evolve files one public issue
about it (generations go on: they build from main in Teeny's own clone) and
evolve-watch opens the revert pull request. The operator clears it (deletes
the file) once main is good again.
"""

from __future__ import annotations

import datetime as dt
import fcntl
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path


def iso() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _git(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(root), "-c", "core.hooksPath=/dev/null", *args],
                          capture_output=True, text=True)


def _write(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _read(path: Path) -> dict | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


class _QueueUnreadable(Exception):
    """A deferred-queue file exists but cannot be read as the
    queue it is. Distinct from a missing file (an empty
    queue): the repair must not guess at what it held."""


def _read_queue(path: Path) -> list[dict]:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    except UnicodeDecodeError as exc:
        raise _QueueUnreadable(f"{path.name}: not UTF-8 text") from exc
    except OSError as exc:
        raise _QueueUnreadable(f"{path.name}: {type(exc).__name__}") from exc
    try:
        items = json.loads(text)
    except (ValueError, RecursionError) as exc:
        # A queue nested past the decoder's
        # recursion limit is unreadable, never a
        # traceback: it meets the same refusal a
        # malformed queue meets.
        raise _QueueUnreadable(f"{path.name}: not JSON") from exc
    if not isinstance(items, list):
        raise _QueueUnreadable(f"{path.name}: not a list")
    return [item for item in items if isinstance(item, dict)]


def _write_queue(path: Path, items: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(items, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _queue_key(item: dict) -> str:
    return json.dumps(item, ensure_ascii=False, sort_keys=True, default=str)


def _op_key(item: dict) -> str | None:
    op = item.get("op")
    return op if isinstance(op, str) and re.fullmatch(r"[0-9a-f]{8,64}", op) else None


def _create_key(item: dict) -> str:
    """A create's identity apart from the stamps that say
    where it lives (bin/lib/tick.py `_create_key`)."""
    return _queue_key({key: value for key, value in item.items() if key not in ("do", "fenced")})


def _admitting_key(item: dict) -> str:
    """A create's admitting identity apart from every stamp
    a checkpoint adds after admission (bin/lib/tick.py
    `_admitting_key`)."""
    return _queue_key({key: value for key, value in item.items()
                       if key not in ("do", "fenced", "op", "may_have_published",
                                      "rule", "counted")})


def _issue_op(tick_value, n, intent: dict) -> str:
    """One admitted issue create's stable operation identity
    (bin/lib/tick.py `_issue_op`)."""
    named = json.dumps({"tick": str(tick_value), "n": n, "repo": intent.get("repo"),
                        "title": intent.get("title"), "text": intent.get("text")},
                       ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(named.encode()).hexdigest()[:32]


def _admission(item: dict) -> str:
    return f"{item.get('tick')}:{item.get('n', 0)}"


def _preserve_admission_proof(state: Path) -> None:
    """Copy every caps charge and fresh-charge
    binding into admission-proof.json, where the
    older caps writer cannot replace them: the
    older writer rewrites the shared caps file
    without the per-operation charges, and a
    same-day forward deployment must still find
    the slot each create paid for. The queue's
    `counted` flag is no substitute — its
    checkpoint can precede the actual debit — so
    only charges the caps file itself records
    are copied. Every caps charge is copied, not
    only the fenced queue creates': a direct
    Broker create debits the shared cap without
    ever standing in the queue, and its
    operation binding alone does not prove
    payment — a retry that still needs to send
    would pay again or be refused at the cap.
    The fresh-charge binding rides beside the
    charge: a create that already paid for its
    next send after a rejection is bound to that
    rejection count, and the charge date alone
    would leave the forward tick debiting the
    retry twice or denying it at the cap. The
    broker's debit proof rides beside them
    too: it alone ties a broker debit to the
    admission words it paid for, and losing
    it leaves the same-day retry paying twice
    or refused at the cap. A released
    charge's tombstone rides as well, and
    the released operation's charge, binding
    and proof drop out of the sidecar: the
    live tombstone masks the copied payment
    only while the caps file survives, and
    an older writer dropping the tombstone
    would let the forward reader resurrect
    the released slot as paid. A charge the
    caps file records again the same day
    after its release stands over its spent
    tombstone, exactly as the caps writer
    reads it."""
    proof_path = state / "tick" / "admission-proof.json"
    caps = _read(state / "tick" / "caps.json") or {}
    charged = caps.get("charged") if isinstance(caps.get("charged"), dict) else {}
    caps_fresh = caps.get("fresh") if isinstance(caps.get("fresh"), dict) else {}
    caps_paid = caps.get("broker_paid") if isinstance(caps.get("broker_paid"), dict) else {}
    caps_owed = caps.get("payer_owed") if isinstance(caps.get("payer_owed"), dict) else {}
    caps_sent = caps.get("payer_sent") if isinstance(caps.get("payer_sent"), dict) else {}
    caps_released = caps.get("released") if isinstance(caps.get("released"), dict) else {}
    proof = _read(proof_path) or {}
    proof_charged = proof.get("charged") if isinstance(proof.get("charged"), dict) else {}
    proof_charged = {str(k): str(v) for k, v in proof_charged.items() if isinstance(v, str)}
    proof_fresh = proof.get("fresh") if isinstance(proof.get("fresh"), dict) else {}
    proof_fresh = {str(k): str(v) for k, v in proof_fresh.items() if isinstance(v, str)}
    proof_paid = proof.get("broker_paid") if isinstance(proof.get("broker_paid"), dict) else {}
    proof_paid = {str(k): str(v) for k, v in proof_paid.items() if isinstance(v, str)}
    proof_owed = proof.get("payer_owed") if isinstance(proof.get("payer_owed"), dict) else {}
    proof_owed = {str(k): str(v) for k, v in proof_owed.items() if isinstance(v, str)}
    proof_sent = proof.get("payer_sent") if isinstance(proof.get("payer_sent"), dict) else {}
    proof_sent = {str(k): str(v) for k, v in proof_sent.items() if isinstance(v, str)}
    proof_released = proof.get("released") if isinstance(proof.get("released"), dict) else {}
    proof_released = {str(k): str(v) for k, v in proof_released.items() if isinstance(v, str)}
    for op, day in charged.items():
        if isinstance(day, str):
            proof_charged[str(op)] = day
    for op, binding in caps_fresh.items():
        if isinstance(binding, str):
            proof_fresh[str(op)] = binding
    for op, binding in caps_paid.items():
        if isinstance(binding, str):
            proof_paid[str(op)] = binding
    if isinstance(caps.get("payer_owed"), dict):
        # A caps file carrying the payer_owed
        # map names the complete obligation
        # snapshot: an obligation it no
        # longer names was discharged, and
        # merging it into the sidecar's older
        # map would keep the discharged copy
        # alive for a later older-writer
        # rewrite to resurrect. Only a caps
        # file an older writer left without
        # the key falls back to the sidecar's
        # map, merged below.
        proof_owed = {str(op): binding for op, binding in caps_owed.items()
                      if isinstance(binding, str)}
    else:
        for op, binding in caps_owed.items():
            if isinstance(binding, str):
                proof_owed[str(op)] = binding
    if isinstance(caps.get("payer_sent"), dict):
        # The dispatch evidence snapshots whole
        # like the obligations: a caps file
        # carrying the map names the complete
        # record, and merging an older sidecar
        # copy would resurrect evidence a later
        # payer's dispatch overwrote.
        proof_sent = {str(op): binding for op, binding in caps_sent.items()
                      if isinstance(binding, str)}
    else:
        for op, binding in caps_sent.items():
            if isinstance(binding, str):
                proof_sent[str(op)] = binding
    for op, day in caps_released.items():
        if isinstance(day, str):
            proof_released[str(op)] = day
    # A tombstone beside a same-day charge the
    # caps file itself records is spent: the
    # operation was charged again after its
    # release, and that charge stands. Every
    # other tombstone takes its operation's
    # copied charge, binding and proof with
    # it, so the sidecar never resurrects a
    # released slot once the caps file's own
    # tombstone is gone.
    proof_released = {op: d for op, d in proof_released.items()
                      if charged.get(op) != d}
    proof_charged = {op: d for op, d in proof_charged.items()
                     if proof_released.get(op) != d}
    proof_fresh = {op: b for op, b in proof_fresh.items()
                   if proof_released.get(op) != b.split(":", 1)[0]}
    proof_paid = {op: b for op, b in proof_paid.items()
                  if proof_released.get(op) != b.split(":", 1)[0]}
    # A released operation's payer obligation
    # drops with its proof: the slot came
    # back, so no transfer is owed its payer.
    proof_owed = {op: b for op, b in proof_owed.items()
                  if op not in proof_released}
    proof_sent = {op: b for op, b in proof_sent.items()
                  if op not in proof_released}
    if proof_charged or proof_fresh or proof_paid or proof_released or proof_owed \
            or proof_sent or isinstance(caps.get("payer_owed"), dict):
        _write(proof_path, {"charged": proof_charged, "fresh": proof_fresh,
                            "broker_paid": proof_paid, "released": proof_released,
                            "payer_owed": proof_owed, "payer_sent": proof_sent})


def _repair_deferred_queue(state: Path) -> tuple[bool, str]:
    """Merge the deferred queue once, as the current tick's
    `_load_deferred` + `_save_deferred` would, and save the
    merged queue: fenced terminal records merge their plain
    twins away by admission identity, fenced creates merge
    their shared copies away by operation and admitting
    identity, and records the current reader keeps fenced
    (creates, decided records) move out of the shared file
    the older reader dispatches from. Returns (True, "")
    when the queue the older tick will read is safe, and
    (False, why) when a queue file cannot be read or the
    merged queue cannot be written — the caller then keeps
    the older tick stopped."""
    shared_path = state / "tick" / "deferred.json"
    fenced_path = state / "tick" / "deferred-fenced.json"
    orphan_path = state / "tick" / "terminal-orphans.json"
    if not shared_path.exists() and not fenced_path.exists() and not orphan_path.exists():
        # No queue stands to repair, but a
        # direct Broker create charges the
        # shared cap without ever creating
        # these files: its admission proof
        # is still owed before the older
        # tick boots, or the older caps
        # writer erases the payment.
        try:
            _preserve_admission_proof(state)
        except OSError as exc:
            return False, (f"the deferred queue could not be repaired ({type(exc).__name__}); "
                           "the older tick stays stopped")
        return True, ""
    try:
        fenced_raw = _read_queue(fenced_path)
        shared_raw = _read_queue(shared_path)
        # Terminal orphans are decisions the current
        # reader made but could not land in the
        # queue: reconcile them here, or the older
        # reader — which never reads the sidecar —
        # would dispatch the pending copy beside a
        # refusal already made. An unreadable
        # sidecar stops the fallback like any
        # unreadable queue file.
        orphans = _read_queue(orphan_path)
    except _QueueUnreadable as exc:
        return False, f"the deferred queue could not be repaired ({exc}); the older tick stays stopped"
    fenced_ops: set[str] = set()
    fenced_create_keys: set[str] = set()
    fenced_admitting_keys: set[str] = set()
    fenced_terminal_admissions: set[str] = set()
    seen: set[str] = set()
    orphan_terminal_admissions = {_admission(o) for o in orphans
                                  if isinstance(o.get("terminal"), dict)}
    for raw in fenced_raw:
        item = {**raw, "do": "open_issue", "fenced": True} \
            if raw.get("do") == "open_issue_fenced" else {**raw, "fenced": True}
        if not isinstance(item.get("terminal"), dict) \
                and _admission(item) in orphan_terminal_admissions:
            # The terminal orphan outranks this
            # undecided checkpoint: leave it out of
            # the dedup index so the orphan itself
            # moves in below, instead of being
            # skipped as the checkpoint's duplicate
            # while the checkpoint is dropped.
            continue
        op = _op_key(item)
        if op is not None:
            if op in fenced_ops:
                continue
            fenced_ops.add(op)
        elif _queue_key(item) in seen:
            continue
        seen.add(_queue_key(item))
        if item.get("do") == "open_issue":
            fenced_create_keys.add(_create_key(item))
            fenced_admitting_keys.add(_admitting_key(item))
        if isinstance(item.get("terminal"), dict):
            fenced_terminal_admissions.add(_admission(item))
    queued: list[dict] = []
    moved: list[dict] = []

    def move_fenced(stored: dict, normalized: dict) -> None:
        op = _op_key(normalized)
        if op is not None:
            if op in fenced_ops:
                return
            fenced_ops.add(op)
        elif _queue_key(normalized) in seen:
            return
        seen.add(_queue_key(normalized))
        moved.append(stored)

    for orphan in orphans:
        # The orphan record joins the fenced file,
        # where the current reader finalizes it;
        # its plain twin merges away below.
        move_fenced({**orphan, "fenced": True}, {**orphan, "fenced": True})

    for item in shared_raw:
        op = _op_key(item)
        if op is None and item.get("do") == "open_issue" \
                and (_create_key(item) in fenced_create_keys
                     or _admitting_key(item) in fenced_admitting_keys
                     or _issue_op(item.get("tick"), item.get("n", 0),
                                  item.get("intent") or {}) in fenced_ops):
            continue  # the shared copy of a fenced create: the fenced checkpoint wins
        if op is not None and op in fenced_ops:
            continue  # the fenced copy of this operation is the checkpoint
        if isinstance(item.get("terminal"), dict) and _queue_key(item) in seen:
            continue  # the fenced twin of this decided record already stands
        if _admission(item) in fenced_terminal_admissions:
            continue  # the plain twin of a fenced terminal record: already decided
        if _admission(item) in orphan_terminal_admissions:
            continue  # the plain twin of a terminal orphan: already decided
        if item.get("do") == "open_issue_fenced":
            move_fenced({**item, "fenced": True}, {**item, "do": "open_issue", "fenced": True})
            continue
        if item.get("do") == "open_issue":
            # Every create is fenced from the older reader:
            # a plain create still queued when its hold
            # expires would be published stale by a rollback.
            move_fenced({**item, "do": "open_issue_fenced", "fenced": True},
                        {**item, "fenced": True})
            continue
        if isinstance(item.get("terminal"), dict):
            # A decided outcome lives fenced whatever its
            # verb: the older reader ignores the terminal
            # record and would dispatch the work again.
            move_fenced(item, {**item, "fenced": True})
            continue
        if item.get("do") in ("reply_x", "post_x", "post_moltbook", "comment_moltbook",
                              "reply_mail"):
            # An undecided held publication lives
            # fenced too — X, Moltbook and mail
            # alike: the older reader dispatches
            # it before it ever checks the hold's
            # age, so a post whose hold expires
            # before its first beat would publish
            # late, and a mail reply held by a
            # judge outage would be sent late as
            # a first send no second-answer
            # refusal can stop. Fenced, it waits
            # where only a reader that enforces
            # expiry before dispatch can reach
            # it — dispatching it fresh or
            # refusing it expired.
            move_fenced(item, {**item, "fenced": True})
            continue
        queued.append(item)
    try:
        _preserve_admission_proof(state)
        # The fenced file lands first: a stop between the
        # writes leaves the shared copies beside the fenced
        # records that merge them away, never a record in
        # neither file — and this fallback has not yet
        # reported success, so no older tick has booted.
        fenced_out = [i for i in fenced_raw
                      if isinstance(i.get("terminal"), dict)
                      or _admission(i) not in orphan_terminal_admissions]
        if moved or len(fenced_out) != len(fenced_raw):
            _write_queue(fenced_path, [*fenced_out, *moved])
        if shared_path.exists():
            _write_queue(shared_path, queued)
        if orphans:
            # Every orphan record now stands fenced
            # (or already did): the sidecar clears
            # last, after both queue writes land.
            orphan_path.unlink(missing_ok=True)
    except OSError as exc:
        return False, (f"the deferred queue could not be repaired ({type(exc).__name__}); "
                       "the older tick stays stopped")
    return True, ""


def record(root: Path, state: Path, commit: str, gen: str | None = None) -> dict:
    full = _git(root, "rev-parse", "--verify", f"{commit}^{{commit}}")
    if full.returncode != 0:
        raise SystemExit(f"last-good: {commit} is not a commit in {root}")
    value = {"commit": full.stdout.strip(), "gen": gen, "at": iso()}
    _write(state / "last-good", value)
    return value


#: Seconds `fallback` waits for the tick lock before
#: keeping the older tick stopped, mirroring the wait
#: bin/lib/tick.py's `beat` allows before it reports
#: another beat still running.
_TICK_LOCK_TIMEOUT_SECS = 5.0


def _tick_lock(state: Path):
    """The tick lock a beat holds for its whole run
    (bin/lib/tick.py `beat`, via teeny_hands.hand's
    `lock("tick")`: an exclusive flock on
    STATE/locks/tick.lock), taken the same way, or
    None when a beat still holds it after the wait.
    The caller closes the returned file to release."""
    locks = state / "locks"
    locks.mkdir(parents=True, exist_ok=True)
    fh = open(locks / "tick.lock", "a+")
    deadline = time.monotonic() + _TICK_LOCK_TIMEOUT_SECS
    while True:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fh
        except BlockingIOError:
            if time.monotonic() > deadline:
                fh.close()
                return None
            time.sleep(0.2)


def fallback(root: Path, state: Path, reason: str) -> tuple[bool, str]:
    if os.environ.get("SPINE_LAB") == "1":
        return False, "a lab spine never falls back"
    good = _read(state / "last-good")
    if not good or not isinstance(good.get("commit"), str):
        return False, "no state/last-good"
    head = _git(root, "rev-parse", "HEAD")
    if head.returncode != 0:
        return False, f"{root} is not a git checkout"
    head_sha = head.stdout.strip()
    if head_sha == good["commit"]:
        return False, "the checkout is already at last-good"
    done = _read(state / "spine-fallback.json")
    if done and done.get("to") == good["commit"]:
        return False, "already fell back to last-good once"
    dirty = _git(root, "status", "--porcelain", "--untracked-files=no")
    if dirty.returncode != 0 or dirty.stdout.strip():
        return False, "the checkout has tracked edits; not throwing them away"
    # The repair rewrites the queue from the snapshot
    # it reads, so it must be exclusive with a beat:
    # a detached beat can still be inside `resume`
    # (bin/spine stops only the core), persist a
    # decided outcome, and remove its item — and an
    # unlocked repair would then rewrite deferred.json
    # from its earlier snapshot, re-adding the plain
    # item with no terminal record for the older
    # reader to dispatch again. The beat holds the
    # tick lock for its whole run; take the same lock
    # for the repair and the switch. While a beat
    # holds it, the queue is not repaired at all: the
    # older tick stays stopped and the next boot
    # retries the fallback.
    lock_fh = _tick_lock(state)
    if lock_fh is None:
        return False, ("the tick lock is busy (a beat is still running); the deferred queue was not "
                       "repaired and the older tick stays stopped")
    try:
        repaired, repair_detail = _repair_deferred_queue(state)
        if not repaired:
            return False, repair_detail
        switched = _git(root, "checkout", "-q", "--detach", good["commit"])
        if switched.returncode != 0:
            return False, f"git checkout failed: {switched.stderr.strip()[-200:]}"
        _write(state / "spine-fallback.json", {"from": head_sha, "to": good["commit"], "gen": good.get("gen"),
                                              "reason": reason[:300], "at": iso()})
        return True, f"checked out last-good {good['commit'][:12]} (was {head_sha[:12]})"
    finally:
        fcntl.flock(lock_fh, fcntl.LOCK_UN)
        lock_fh.close()


def main(argv: list[str]) -> int:
    if len(argv) >= 4 and argv[0] == "record":
        print(json.dumps(record(Path(argv[1]), Path(argv[2]), argv[3], argv[4] if len(argv) > 4 else None)))
        return 0
    if len(argv) == 4 and argv[0] == "fallback":
        ok, detail = fallback(Path(argv[1]), Path(argv[2]), argv[3])
        print(detail, file=sys.stderr)
        return 0 if ok else 1
    if len(argv) == 2 and argv[0] == "status":
        state = Path(argv[1])
        print(json.dumps({"last_good": _read(state / "last-good"), "fallback": _read(state / "spine-fallback.json")}))
        return 0
    print(__doc__.split("\n\n")[1], file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
