"""I skip a ledger line nested too deeply instead of crashing the pulse.

A line nested deeper than this interpreter can parse (json recurses per
level) is corrupt data to ignore, the same as a line that is not JSON: the
pulse still counts the good lines instead of crashing with a RecursionError
traceback. The deep line is built as text: json.dumps itself recurses and
would fail before the tool ever saw it.
"""

import json
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "bin" / "lib"))

import pulse  # noqa: E402

T0 = 1_795_996_800.0  # 2026-11-30T00:00:00Z
DEEP = "[" * 20000 + "]" * 20000


class PulseDeepLines(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        env = mock.patch.dict(os.environ, {"TEENY_ROOT": str(self.root), "TEENY_NOW": str(T0)})
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(self.tmp.cleanup)

    def write(self, *parts, text):
        path = self.root.joinpath("state", *parts)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def test_a_tick_beat_line_nested_too_deeply_is_skipped_not_a_traceback(self):
        self.write("tick", "runs.jsonl", text=DEEP + "\n" + json.dumps(
            {"at": 1_795_910_400, "kind": "failed", "error": "boom"}) + "\n")
        got = pulse._tick_failures(T0 - 86400)
        self.assertEqual(got, {"failed": 1, "last_error": "boom",
                               "last_failures": [{"at": "2026-11-29T00:00:00.000Z"}]})

    def test_an_act_run_line_nested_too_deeply_is_skipped_not_a_traceback(self):
        self.write("act", "mybook", "runs.jsonl", text=DEEP + "\n" + json.dumps(
            {"at": 1_795_910_400, "ok": False, "error": "bad"}) + "\n")
        got = pulse._act_failures(T0 - 86400)
        self.assertEqual(got, {"mybook": {"failed": 1, "last_error": "bad",
                                          "last_failures": [{"at": "2026-11-29T00:00:00.000Z"}]}})

    def test_an_inbox_pass_line_nested_too_deeply_is_skipped_not_a_traceback(self):
        self.write("mind", "inbox-pass.jsonl", text=DEEP + "\n" + json.dumps(
            {"at": "2026-11-29T10:00:00.000Z", "agent": "mind", "block": True, "owed": True}) + "\n")
        got = pulse.inbox_passes(T0 - 86400)
        self.assertEqual(got, {"wakes_given_the_block": 1, "wakes_that_skipped_it": 1,
                               "last_skipped": ["2026-11-29T10:00:00.000Z"]})


class XRefusals(PulseDeepLines):
    """pulse._x_refusals: `codes` stands only while the credit wall
    stands now, and a ledger that cannot be read says so."""

    def db(self, *, paused=False, landed_at=None, malformed=False, probe_ok_at=None, cleared_since=None):
        path = self.root / "state" / "hands.db"
        path.parent.mkdir(parents=True, exist_ok=True)
        if malformed:
            path.write_bytes(b"not a database at all")
            return
        conn = sqlite3.connect(path)
        conn.executescript(
            "CREATE TABLE x_credit_pause (id INTEGER PRIMARY KEY CHECK (id = 1), since REAL NOT NULL,"
            " strikes INTEGER NOT NULL, until REAL NOT NULL, probe TEXT, probe_until REAL NOT NULL DEFAULT 0);"
            "CREATE TABLE x_posts (id TEXT PRIMARY KEY, kind TEXT, text TEXT, created_at REAL);"
            "CREATE TABLE x_mentions (id TEXT PRIMARY KEY, seen_at REAL);")
        if paused:
            conn.execute("INSERT INTO x_credit_pause VALUES (1, ?, 2, ?, NULL, 0)", (T0 - 7200, T0 + 900))
        if probe_ok_at is not None:
            conn.execute("CREATE TABLE x_credit_probe (id INTEGER PRIMARY KEY CHECK (id = 1),"
                         " last_ok REAL NOT NULL, cleared_since REAL)")
            conn.execute("INSERT INTO x_credit_probe VALUES (1, ?, ?)", (probe_ok_at, cleared_since))
        if landed_at is not None:
            conn.execute("INSERT INTO x_posts VALUES ('p1', 'post', 'gm', ?)", (landed_at,))
        conn.commit()
        conn.close()

    def refused(self, at, prev_at=None, action_at=None, book="xpost"):
        # A run record is stamped at completion, so `at` only bounds
        # the refusal from above; `prev_at` writes the previous run
        # of the same playbook, whose completion bounds it below.
        action = {"status": "refused", "result": {"rule": "x_paused"}}
        if action_at is not None:
            action["at"] = action_at
        lines = ""
        if prev_at is not None:
            lines += json.dumps({"at": prev_at, "ok": True, "actions": []}) + "\n"
        lines += json.dumps({"at": at, "ok": True, "actions": [action]}) + "\n"
        self.write("act", book, "runs.jsonl", text=lines)

    def test_a_standing_pause_row_is_the_wall(self):
        self.db(paused=True)
        got = pulse._x_refusals(T0 - 2 * 86400)
        self.assertEqual((got["codes"], got["paused"]), (["x_paused"], True))
        self.assertNotIn("unreadable", got)

    def test_a_refusal_before_a_successful_probe_is_history(self):
        # The probe answered 2xx and deleted the row; X has been
        # quiet since. The day-old refusal must not re-raise the
        # wall on its own.
        self.db(paused=False)
        self.refused(T0 - 30 * 3600)
        got = pulse._x_refusals(T0 - 2 * 86400)
        self.assertEqual((got["codes"], got["refused"]), ([], 1))
        self.assertIn("last_refusal_at", got)

    def test_a_fresh_refusal_after_the_last_landing_is_a_wall(self):
        # No row, but calls keep reaching X and keep being refused:
        # the refusal is known to postdate the last landing (the
        # previous run finished after it) and is fresh, so the wall
        # stands.
        self.db(paused=False, landed_at=T0 - 3600)
        self.refused(T0 - 600, prev_at=T0 - 1800)
        got = pulse._x_refusals(T0 - 2 * 86400)
        self.assertEqual(got["codes"], ["x_paused"])

    def test_a_landing_after_the_refusal_settles_it(self):
        self.db(paused=False, landed_at=T0 - 300)
        self.refused(T0 - 1800)
        got = pulse._x_refusals(T0 - 2 * 86400)
        self.assertEqual(got["codes"], [])

    def test_a_successful_probe_settles_a_fresh_refusal(self):
        # The refusal is fresh and no landing followed it, but the
        # credit probe answered 2xx after it and deleted the pause
        # row: the refusal is settled history, not a live wall.
        self.db(paused=False, probe_ok_at=T0 - 600)
        self.refused(T0 - 1800)
        got = pulse._x_refusals(T0 - 2 * 86400)
        self.assertEqual(got["codes"], [])
        self.assertIn("last_probe_ok_at", got)

    def test_a_refusal_after_the_last_probe_still_stands(self):
        # The wall whose store could not keep its row: the refusal
        # is known to postdate the last successful probe (the
        # previous run finished after it), so it stands.
        self.db(paused=False, probe_ok_at=T0 - 1800)
        self.refused(T0 - 600, prev_at=T0 - 1200)
        got = pulse._x_refusals(T0 - 2 * 86400)
        self.assertEqual(got["codes"], ["x_paused"])

    def test_a_refusal_whose_run_merely_finished_after_the_probe_settles(self):
        # The run record is stamped at completion: this refusal's
        # run finished after the probe answered, but the previous
        # run finished before it, so the refusal itself may predate
        # the probe. Ambiguous legacy timing is not proof of a
        # post-probe refusal, and no false outage is raised.
        self.db(paused=False, probe_ok_at=T0 - 1800)
        self.refused(T0 - 600, prev_at=T0 - 3600)
        got = pulse._x_refusals(T0 - 2 * 86400)
        self.assertEqual((got["codes"], got["refused"]), ([], 1))

    def test_a_lone_refusal_run_after_the_probe_settles_without_a_bound(self):
        # No previous run in the ledger bounds the refusal below,
        # so a run finishing after the probe proves nothing about
        # when inside it the refusal happened.
        self.db(paused=False, probe_ok_at=T0 - 1800)
        self.refused(T0 - 600)
        got = pulse._x_refusals(T0 - 2 * 86400)
        self.assertEqual((got["codes"], got["refused"]), ([], 1))

    def test_an_action_timestamp_decides_over_the_run_completion(self):
        # Where a record keeps the action's own time, that time is
        # compared: a refusal before the probe settles even though
        # its run finished after it, and one after the probe stands.
        self.db(paused=False, probe_ok_at=T0 - 1800)
        self.refused(T0 - 600, action_at=T0 - 2400)
        got = pulse._x_refusals(T0 - 2 * 86400)
        self.assertEqual(got["codes"], [])
        self.refused(T0 - 600, action_at=T0 - 900)
        got = pulse._x_refusals(T0 - 2 * 86400)
        self.assertEqual(got["codes"], ["x_paused"])

    def test_a_standing_pause_row_outranks_an_old_probe(self):
        self.db(paused=True, probe_ok_at=T0 - 86400)
        got = pulse._x_refusals(T0 - 2 * 86400)
        self.assertEqual((got["codes"], got["paused"]), (["x_paused"], True))

    def test_a_standing_pause_row_is_never_settled_by_a_probe(self):
        # The hand writes the probe time and deletes the row it
        # cleared in one transaction, and pulse reads row and
        # probe in one snapshot, so a row standing in the
        # snapshot is the current pause — even when a probe
        # record names that row's `since` as cleared (a
        # successor stamped with the same `since` after a
        # backward clock step). The probe settles refusals
        # recorded before it; it never hides a standing row.
        self.db(paused=True, probe_ok_at=T0 - 3600, cleared_since=T0 - 7200)
        got = pulse._x_refusals(T0 - 2 * 86400)
        self.assertEqual((got["codes"], got["paused"]), (["x_paused"], True))
        self.assertIn("paused_since", got)

    def test_a_successor_pause_is_not_suppressed_by_the_earlier_probe(self):
        # A 402 already in flight when the probe answered
        # inserts its row after the probe deletes the prior
        # pause, but its stamp predates the probe. Timing alone
        # would read this live pause as cleared; identity does
        # not — the probe cleared an earlier row (or, in a store
        # written before `cleared_since`, names none), so the
        # standing row is the wall and the hand is refusing
        # calls on it now.
        self.db(paused=True, probe_ok_at=T0 - 3600, cleared_since=T0 - 86400)
        got = pulse._x_refusals(T0 - 2 * 86400)
        self.assertEqual((got["codes"], got["paused"]), (["x_paused"], True))

    def test_a_probe_without_a_cleared_row_settles_nothing(self):
        # A store written before `cleared_since` existed: the
        # probe names no row, so a standing pause row is never
        # settled by timing alone.
        self.db(paused=True, probe_ok_at=T0 - 3600)
        got = pulse._x_refusals(T0 - 2 * 86400)
        self.assertEqual((got["codes"], got["paused"]), (["x_paused"], True))

    def test_freshness_and_post_proof_judge_the_same_refusal(self):
        # The probe answered 122 minutes ago. One playbook's
        # refusal is known to postdate it but is 121 minutes old —
        # stale. Another playbook's refusal is 119 minutes old —
        # fresh — but its previous run finished before the probe,
        # so it may predate the probe. Together they must not make
        # a wall: the fresh record is ambiguous and the proven one
        # is history.
        self.db(paused=False, probe_ok_at=T0 - 122 * 60)
        self.refused(T0 - 121 * 60, prev_at=T0 - 121 * 60 - 30, book="xpost")
        self.refused(T0 - 119 * 60, prev_at=T0 - 150 * 60, book="xreply")
        got = pulse._x_refusals(T0 - 2 * 86400)
        self.assertEqual((got["codes"], got["refused"]), ([], 2))
        # The same shape with the proven refusal itself fresh does
        # stand: the newest post-proof record carries both tests.
        self.refused(T0 - 60 * 60, prev_at=T0 - 61 * 60, book="xpost")
        got = pulse._x_refusals(T0 - 2 * 86400)
        self.assertEqual(got["codes"], ["x_paused"])

    def test_a_malformed_deferred_file_is_unreadable_not_a_crash(self):
        self.db(paused=True)
        self.write("tick", "deferred.json", text='{"items": 1}')
        got = pulse._x_refusals(T0 - 2 * 86400)
        self.assertEqual((got["deferred"], got["unreadable"]), (0, True))

    def test_a_malformed_ledger_is_unreadable_and_refusals_still_count(self):
        self.db(malformed=True)
        self.refused(T0 - 30 * 3600)
        got = pulse._x_refusals(T0 - 2 * 86400)
        self.assertEqual((got["refused"], got["unreadable"]), (1, True))
        self.assertEqual(got["codes"], ["x_paused"])  # the row could not be read either way


if __name__ == "__main__":
    unittest.main()
