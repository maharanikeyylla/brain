"""The credit pause (x/credit.py, issue #686): one 402 from X stops every
call that costs credits, one probe at a time asks again, and a refused call
changes nothing it would have to undo."""

from __future__ import annotations

import json
import os
import threading
from unittest import mock

from .support import HOUR, MINUTE, T0, Guard, Scratch, me
from .test_dms import DmTest, NOW
from .test_mentions import MENTIONS, IngestBase, page
from .test_peers import SEARCH, PeersBase, found
from .test_reply import Replying
from teeny_hands import hand
from teeny_hands.x import credit, dms, mentions, peers, posting_rules, publish
from teeny_hands.x.client import XApi, XError, XPaused

OUT = {"title": "CreditsDepleted"}
WHO = "/2/users/me"
POST = "/2/tweets/5"


def row() -> dict | None:
    conn = credit.open_db(credit.SCHEMA)
    try:
        got = conn.execute("SELECT * FROM x_credit_pause").fetchone()
        return dict(got) if got else None
    finally:
        conn.close()


class CreditTest(Scratch):
    def setUp(self):
        super().setUp()
        self.at(T0)
        self.probe = me(self.x)
        self.read = self.x.route("GET", POST, OUT, status=402)

    def call(self):
        return XApi.from_settings().call("GET", POST)

    def refused(self) -> XPaused:
        with self.assertRaises(XPaused) as caught:
            self.call()
        return caught.exception

    def test_one_402_pauses_for_a_quarter_hour_and_says_when_it_tries_again(self):
        why = self.refused()
        self.assertEqual(why.detail, {"rule": "x_paused", "status": 402, "wait_seconds": 900.0,
                                      "next_at": "2026-09-14T07:15:00Z"})
        self.assertIn("2026-09-14T07:15:00Z", why.reason)
        self.assertIsInstance(why, hand.Refused)  # exit 2
        self.assertIsInstance(why, XError)

    def test_nothing_reaches_x_while_it_lasts(self):
        self.refused()
        self.at(T0 + 14 * MINUTE)
        self.assertEqual(self.refused().detail["wait_seconds"], 60.0)
        self.assertEqual(len(self.x.requests()), 1)

    def test_other_answers_start_no_pause(self):
        for status in (400, 401, 403, 404, 429, 500, 503):
            self.read.status = status
            with self.assertRaises(XError) as caught:
                self.call()
            self.assertNotIsInstance(caught.exception, XPaused)
            self.assertIsNone(row())

    def test_a_good_probe_ends_it_and_the_call_goes_on(self):
        self.refused()
        self.read.status, self.read.body = 200, {"data": {"id": "5"}}
        self.at(T0 + 15 * MINUTE)
        self.assertEqual(self.call()["data"]["id"], "5")
        self.assertIsNone(row())
        self.call()
        self.assertEqual(len(self.x.requests("GET", WHO)), 1)

    def test_the_wait_doubles_on_each_402_up_to_an_hour(self):
        self.refused()
        self.probe.status = 402
        now, waits = T0, []
        for _ in range(5):
            now = row()["until"]
            self.at(now)
            waits.append(self.refused().detail["wait_seconds"] / 60)
        self.assertEqual(waits, [30, 60, 60, 60, 60])
        self.assertEqual(len(self.x.requests("GET", POST)), 1)
        # A success clears it, so the next 402 starts at the bottom again.
        self.probe.status = 200
        self.at(now + HOUR)
        self.assertEqual(self.refused().detail["wait_seconds"], 900.0)
        self.assertEqual(row()["strikes"], 1)

    def test_a_probe_x_could_not_answer_proves_nothing(self):
        self.refused()
        for n, status in enumerate((429, 503, 403), 1):
            self.probe.status = status
            self.at(T0 + n * 15 * MINUTE)
            self.assertEqual(self.refused().detail["wait_seconds"], 900.0)
            self.assertEqual(row()["strikes"], 1)

    def test_one_probe_at_a_time(self):
        self.refused()
        self.read.status = 200
        self.probe.delay = 0.3
        self.at(T0 + 15 * MINUTE)
        got = []

        def go():
            try:
                self.call()
                got.append("went")
            except XPaused:
                got.append("refused")

        threads = [threading.Thread(target=go) for _ in range(6)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(sorted(got), ["refused"] * 5 + ["went"])
        self.assertEqual(len(self.x.requests("GET", WHO)), 1)

    def test_a_prober_that_died_costs_only_its_lease(self):
        self.refused()
        self.at(T0 + 15 * MINUTE)
        at, token = credit.enter()
        self.assertTrue(token)
        self.assertEqual(self.refused().detail["wait_seconds"], credit.PROBE_LEASE)
        self.read.status = 200
        self.at(T0 + 15 * MINUTE + credit.PROBE_LEASE)
        self.call()
        # And its late answer changes nothing in a pause that is not its own.
        self.read.status = 402
        self.refused()
        credit.probed(token, 200)
        self.assertEqual(row()["strikes"], 1)

    def pause_file(self) -> dict:
        path = self.root / "state" / "home" / "work" / "x-pause.json"
        return json.loads(path.read_text(encoding="utf-8"))

    def test_a_402_is_mirrored_into_the_minds_pause_file(self):
        # CodeRabbit on #1354: a 402 a reply hears while the post queue is
        # empty records the pause in SQLite only, so the mind — which looks
        # at work/x-pause.json — retries X during it. The hand mirrors the
        # pause into that file, in the drain's shape.
        self.assertEqual(self.refused().detail["wait_seconds"], 900.0)
        stored = self.pause_file()
        self.assertEqual(stored, {"paused": True, "next_try": T0 + 900,
                                  "seen_at": T0, "rule": "x_paused", "source": "hand",
                                  "credit_until": T0 + 900, "gap_until": None,
                                  "hold_rule": None})

    def test_a_doubled_wait_rewrites_the_mirror_and_a_good_probe_clears_it(self):
        self.refused()
        self.probe.status = 402
        self.at(T0 + 15 * MINUTE)
        self.assertEqual(self.refused().detail["wait_seconds"], 1800.0)
        self.assertEqual(self.pause_file()["next_try"], T0 + 45 * MINUTE)
        self.probe.status = 200
        self.read.status, self.read.body = 200, {"data": {"id": "5"}}
        self.at(T0 + 45 * MINUTE)
        self.assertEqual(self.call()["data"]["id"], "5")
        self.assertIsNone(row())
        self.assertFalse(self.pause_file()["paused"])
        self.assertIsNone(self.pause_file()["next_try"])

    def test_a_good_probe_leaves_a_drain_written_gap_pause_alone(self):
        self.refused()
        path = self.root / "state" / "home" / "work" / "x-pause.json"
        gap = {"paused": True, "next_try": T0 + 6 * 3600, "seen_at": T0,
               "rule": "gap", "source": "refusal"}
        path.write_text(json.dumps(gap, sort_keys=True) + "\n", encoding="utf-8")
        self.read.status, self.read.body = 200, {"data": {"id": "5"}}
        self.at(T0 + 15 * MINUTE)
        self.assertEqual(self.call()["data"]["id"], "5")
        self.assertIsNone(row())
        stored = self.pause_file()
        self.assertEqual(stored["rule"], "gap")
        self.assertEqual(stored["next_try"], T0 + 6 * 3600)
        self.assertEqual(stored["gap_until"], T0 + 6 * 3600)
        self.assertIsNone(stored["credit_until"])
        self.assertEqual(stored["source"], "refusal")

    def test_a_402_during_a_gap_keeps_both_deadlines(self):
        # CodeRabbit on #1354: a credit pause starting during an
        # original-post gap used to replace the gap record, so the
        # drain lost the gap's deadline and could call the broker as
        # soon as credit recovered. The record now keeps both: credit
        # governs until its deadline, then the gap governs staged
        # posts until its own.
        path = self.root / "state" / "home" / "work" / "x-pause.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(
            {"paused": True, "next_try": T0 + 6 * 3600, "seen_at": T0,
             "rule": "gap", "source": "refusal"}, sort_keys=True) + "\n",
            encoding="utf-8")
        self.refused()
        stored = self.pause_file()
        self.assertEqual(stored["rule"], "x_paused")
        self.assertEqual(stored["credit_until"], T0 + 900)
        self.assertEqual(stored["gap_until"], T0 + 6 * 3600)
        self.assertEqual(stored["next_try"], T0 + 900)
        self.read.status, self.read.body = 200, {"data": {"id": "5"}}
        self.at(T0 + 15 * MINUTE)
        self.assertEqual(self.call()["data"]["id"], "5")
        stored = self.pause_file()
        self.assertEqual(stored["rule"], "gap", "credit recovered; the gap still holds staged posts")
        self.assertEqual(stored["next_try"], T0 + 6 * 3600)
        self.assertIsNone(stored["credit_until"])

    def test_a_deeply_nested_pause_file_does_not_abort_a_good_probe(self):
        # CodeRabbit on #1354: json.loads raises RecursionError, not
        # ValueError, on a pause file nested past the interpreter's
        # limit. The mirror read used to let it escape probed(), rolling
        # back the probe's delete. The unreadable file is left for the
        # drain to quarantine; the probe still clears the DB pause.
        self.refused()
        path = self.root / "state" / "home" / "work" / "x-pause.json"
        nested = "[" * 1500 + "]" * 1500
        path.write_text(nested, encoding="utf-8")
        self.read.status, self.read.body = 200, {"data": {"id": "5"}}
        self.at(T0 + 15 * MINUTE)
        self.assertEqual(self.call()["data"]["id"], "5")
        self.assertIsNone(row())
        self.assertEqual(path.read_text(encoding="utf-8"), nested,
                         "the corrupt mirror is left for the drain to quarantine")

    def test_publishing_reads_the_committed_row_not_a_stale_deadline(self):
        # CodeRabbit on #1354: ran_out() used to publish the deadline it
        # read inside its transaction, after releasing it — a probe that
        # extended the pause in between could be overwritten by the
        # older deadline. Publishing re-reads the committed row.
        self.refused()
        conn = credit.open_db(credit.SCHEMA)
        try:
            conn.execute("UPDATE x_credit_pause SET strikes = 2, until = ? WHERE id = 1",
                         (T0 + 2700,))
            conn.commit()
        finally:
            conn.close()
        credit._publish_pause_file()
        self.assertEqual(self.pause_file()["credit_until"], T0 + 2700)
        conn = credit.open_db(credit.SCHEMA)
        try:
            conn.execute("DELETE FROM x_credit_pause WHERE id = 1")
            conn.commit()
        finally:
            conn.close()
        credit._publish_pause_file()
        self.assertFalse(self.pause_file()["paused"])

    def test_a_failed_commit_publishes_nothing(self):
        # CodeRabbit on #1354: the mirror used to be replaced inside
        # the probe transaction, so a COMMIT failure left the file
        # cleared while the DB row remained. Publishing happens only
        # after a successful commit.
        self.refused()
        before = self.pause_file()
        self.at(T0 + 15 * MINUTE)
        _at, token = credit.enter()
        self.assertTrue(token)
        import contextlib
        import sqlite3

        @contextlib.contextmanager
        def failing_transaction(conn):
            # The fake must transact like hand.transaction does: the
            # connection runs with isolation_level=None, so a bare
            # yield would let the probe's DELETE commit before the
            # injected failure, and the test would pass over a deleted
            # row. Begin, roll back, then fail the commit.
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            conn.execute("ROLLBACK")
            raise sqlite3.Error("commit failed")

        with mock.patch.object(hand, "transaction", failing_transaction):
            credit.probed(token, 200)
        kept = row()
        self.assertIsNotNone(kept, "the failed commit leaves the pause row in SQLite")
        self.assertEqual(kept["until"], T0 + 900)
        self.assertEqual(self.pause_file(), before,
                         "the mirror still says what the database says")

    def test_a_good_probe_keeps_the_rule_on_a_deadline_free_gap_hold(self):
        # CodeRabbit on #1354: a deadline-free {"paused": true,
        # "rule": "gap"} record was republished by a successful probe
        # with rule null, so the drain reported the hold as x_paused
        # instead of gap. The rule the hold already carries stands.
        self.refused()
        path = self.root / "state" / "home" / "work" / "x-pause.json"
        path.write_text(json.dumps(
            {"paused": True, "rule": "gap", "source": "refusal"},
            sort_keys=True) + "\n", encoding="utf-8")
        self.read.status, self.read.body = 200, {"data": {"id": "5"}}
        self.at(T0 + 15 * MINUTE)
        self.assertEqual(self.call()["data"]["id"], "5")
        stored = self.pause_file()
        self.assertTrue(stored["paused"])
        self.assertEqual(stored["rule"], "gap")
        self.assertIsNone(stored["next_try"])

    def test_a_402_over_a_deadline_free_gap_hold_keeps_the_hold(self):
        # CodeRabbit on #1354: publishing a credit deadline over a
        # deadline-free gap hold replaced it with a plain credit
        # record, so the hold was gone once the credit deadline
        # passed and the drain could dispatch what the hold blocks.
        # The hold keeps its rule in hold_rule, apart from the
        # governing credit deadline, and governs again after it.
        path = self.root / "state" / "home" / "work" / "x-pause.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(
            {"paused": True, "rule": "gap", "source": "refusal"},
            sort_keys=True) + "\n", encoding="utf-8")
        self.refused()
        stored = self.pause_file()
        self.assertEqual(stored["rule"], "x_paused", "credit governs while it stands")
        self.assertEqual(stored["credit_until"], T0 + 900)
        self.assertEqual(stored["hold_rule"], "gap")
        self.read.status, self.read.body = 200, {"data": {"id": "5"}}
        self.at(T0 + 15 * MINUTE)
        self.assertEqual(self.call()["data"]["id"], "5")
        stored = self.pause_file()
        self.assertTrue(stored["paused"], "credit recovered; the gap hold still stands")
        self.assertEqual(stored["rule"], "gap")
        self.assertEqual(stored["hold_rule"], "gap")
        self.assertIsNone(stored["next_try"])
        self.assertIsNone(stored["credit_until"])

    def test_a_padded_valid_pause_record_is_not_quarantined(self):
        # CodeRabbit on #1354: the mirror read took only the first
        # 4096 bytes, so a valid record padded past that prefix
        # failed to decode, was set aside as corrupt, and lost its
        # gap deadline. The complete record is read before it is
        # judged, the way the drain reads it.
        path = self.root / "state" / "home" / "work" / "x-pause.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        record = {"paused": True, "next_try": T0 + 6 * 3600, "seen_at": T0,
                  "rule": "gap", "source": "refusal"}
        path.write_text(" " * 4096 + json.dumps(record, sort_keys=True) + "\n",
                        encoding="utf-8")
        self.refused()
        stored = self.pause_file()
        self.assertEqual(stored["credit_until"], T0 + 900)
        self.assertEqual(stored["gap_until"], T0 + 6 * 3600,
                         "the padded record's gap deadline survives the publish")
        self.assertFalse(path.with_name("x-pause.json.bad").exists(),
                         "a valid record is not set aside")

    def test_an_oversized_not_paused_record_cannot_hide_a_credit_pause(self):
        # CodeRabbit on #1354: a valid record padded past the mirror's
        # 4 MiB read limit made _publish_pause_file return without
        # writing, so the drain read "not paused" while SQLite held
        # the credit deadline. The mirror reads the oversized record
        # whole and publishes the deadline over it.
        path = self.root / "state" / "home" / "work" / "x-pause.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(" " * (4 * 1024 * 1024 + 1) + '{"paused": false}\n',
                        encoding="utf-8")
        self.refused()
        stored = self.pause_file()
        self.assertTrue(stored["paused"])
        self.assertEqual(stored["rule"], "x_paused")
        self.assertEqual(stored["credit_until"], T0 + 900,
                         "the credit deadline is published over the oversized record")
        self.assertFalse(path.with_name("x-pause.json.bad").exists(),
                         "a valid oversized record is merged, not set aside")

    def test_an_oversized_gap_hold_survives_a_credit_publish(self):
        # CodeRabbit on #1354: publishing a credit deadline over an
        # oversized record must keep the deadline-free gap hold the
        # record carries, the way a record inside the read limit does.
        path = self.root / "state" / "home" / "work" / "x-pause.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        record = {"paused": True, "next_try": None, "seen_at": T0,
                  "rule": "gap", "source": "refusal"}
        path.write_text(" " * (4 * 1024 * 1024 + 1)
                        + json.dumps(record, sort_keys=True) + "\n",
                        encoding="utf-8")
        self.refused()
        stored = self.pause_file()
        self.assertEqual(stored["credit_until"], T0 + 900)
        self.assertEqual(stored["hold_rule"], "gap",
                         "the oversized record's gap hold survives the publish")
        self.assertFalse(path.with_name("x-pause.json.bad").exists())

    def test_an_oversized_pause_record_is_read_within_a_memory_budget(self):
        # CodeRabbit on #1354: the oversized retry read the whole
        # record into memory (chunks, joined bytes, decoded text), so
        # a large sparse x-pause.json could raise MemoryError out of
        # the publish and turn a 402 into an error instead of
        # XPaused. The record is now scanned whole in bounded memory:
        # a valid oversized gap hold still survives the publish, and
        # the scan's peak stays far below the record's size.
        import tracemalloc
        path = self.root / "state" / "home" / "work" / "x-pause.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        record = {"paused": True, "next_try": None, "seen_at": T0,
                  "rule": "gap", "source": "refusal"}
        padding = 16 * 1024 * 1024
        path.write_text(" " * padding + json.dumps(record, sort_keys=True) + "\n",
                        encoding="utf-8")
        tracemalloc.start()
        try:
            self.refused()
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        self.assertLess(peak, padding // 4,
                        "the oversized record is scanned, not held whole")
        stored = self.pause_file()
        self.assertEqual(stored["credit_until"], T0 + 900)
        self.assertEqual(stored["hold_rule"], "gap",
                         "the oversized record's gap hold survives the publish")
        self.assertFalse(path.with_name("x-pause.json.bad").exists())

    def test_a_huge_sparse_pause_record_still_answers_xpaused(self):
        # CodeRabbit on #1354: a sparse x-pause.json has a large
        # apparent size and no record in it. The publish must judge
        # it corrupt without allocating its apparent size, set it
        # aside, publish the credit deadline, and still let the 402
        # answer XPaused.
        path = self.root / "state" / "home" / "work" / "x-pause.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "wb") as fh:
            fh.truncate(64 * 1024 * 1024)
        why = self.refused()
        self.assertEqual(why.detail["next_at"], "2026-09-14T07:15:00Z")
        stored = self.pause_file()
        self.assertEqual(stored["credit_until"], T0 + 900,
                         "the credit deadline is published over the sparse record")
        self.assertTrue(path.with_name("x-pause.json.bad").exists(),
                        "the sparse record is set aside as corrupt")

    def test_an_oversized_record_is_judged_whole_not_by_its_prefix(self):
        # CodeRabbit on #1354: bounded memory must not become
        # prefix-based judgement. A record whose valid opening is
        # followed, past the padding, by trailing garbage is corrupt
        # as a whole: it is set aside and the credit deadline is
        # published, instead of the prefix's gap hold being merged.
        path = self.root / "state" / "home" / "work" / "x-pause.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        record = {"paused": True, "next_try": None, "seen_at": T0,
                  "rule": "gap", "source": "refusal"}
        path.write_text(" " * (8 * 1024 * 1024)
                        + json.dumps(record, sort_keys=True) + " trailing\n",
                        encoding="utf-8")
        self.refused()
        stored = self.pause_file()
        self.assertEqual(stored["credit_until"], T0 + 900)
        self.assertIsNone(stored["hold_rule"],
                          "a record corrupt at its tail keeps no gap hold")
        self.assertTrue(path.with_name("x-pause.json.bad").exists())

    def test_setting_a_corrupt_mirror_aside_never_follows_a_work_link(self):
        # CodeRabbit on #1354: the corrupt mirror was renamed by
        # path, so a link swapped in for work/ after the corrupt
        # read could carry the rename to a file outside the mind's
        # home. The rename goes through the folder's descriptor.
        outside = self.root / "outside"
        outside.mkdir(parents=True)
        (outside / "x-pause.json").write_text("{not json", encoding="utf-8")
        work = self.root / "state" / "home" / "work"
        work.parent.mkdir(parents=True, exist_ok=True)
        if work.is_dir() and not work.is_symlink():
            import shutil
            shutil.rmtree(work)
        os.symlink(outside, work)
        credit._set_aside_pause_file()
        self.assertTrue((outside / "x-pause.json").exists(),
                        "the file outside the home is not renamed")
        self.assertFalse((outside / "x-pause.json.bad").exists())

    def test_an_active_credit_pause_replaces_a_corrupt_mirror(self):
        # CodeRabbit on #1354: a 402 heard while x-pause.json held
        # malformed JSON committed the pause but left the corrupt
        # mirror; the next empty-queue drain set it aside and reported
        # no pause for the rest of the wait. Publishing over a corrupt
        # record sets it aside and writes the credit deadline.
        self.refused()
        path = self.root / "state" / "home" / "work" / "x-pause.json"
        path.write_text("{not json", encoding="utf-8")
        credit._publish_pause_file()
        stored = self.pause_file()
        self.assertTrue(stored["paused"])
        self.assertEqual(stored["rule"], "x_paused")
        self.assertEqual(stored["credit_until"], T0 + 900)
        bad = path.with_name("x-pause.json.bad")
        self.assertEqual(bad.read_text(encoding="utf-8"), "{not json")

    def test_a_zero_padded_exponent_keeps_its_gap_deadline(self):
        # CodeRabbit on #1354: `2000000000e` followed by 129 zeros is
        # 2000000000.0 to json.loads (and to the drain), but the
        # bounded scanner counted the exponent's leading zeros,
        # read it as 1_000_000, and dropped the resulting infinity
        # as an unusable deadline — the gap ended early once credit
        # recovered. The exponent is valued by its significant
        # digits, so padding changes nothing.
        path = self.root / "state" / "home" / "work" / "x-pause.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        padded = "2000000000e" + "0" * 129
        path.write_text(
            '{"paused": true, "next_try": %s, "seen_at": %s, '
            '"rule": "gap", "source": "refusal"}\n' % (padded, T0),
            encoding="utf-8")
        self.refused()
        stored = self.pause_file()
        self.assertEqual(stored["gap_until"], 2000000000.0,
                         "the padded exponent reads as the deadline it names")
        self.assertEqual(stored["credit_until"], T0 + 900)
        self.assertFalse(path.with_name("x-pause.json.bad").exists(),
                         "a valid record is not set aside")
        scanned = credit._scan_pause_record(
            [('{"paused": true, "gap_until": 2000000000e-'
              + "0" * 129 + '9}').encode("utf-8")])
        self.assertEqual(scanned["gap_until"], 2.0,
                         "a padded negative exponent keeps its value too")

    def test_publishing_reads_the_row_under_the_pause_lock(self):
        # CodeRabbit on #1354: the publisher read the committed row
        # before taking the pause lock, so a delayed clear could
        # overwrite a newer 402's pause: it read the missing row,
        # waited on the lock while the 402 committed and published,
        # then wrote the clear state it saw first. The row is read
        # under the lock, so the observation and its write are one
        # step and the newer pause stands.
        from teeny_hands import mind_home
        self.refused()
        conn = credit.open_db(credit.SCHEMA)
        try:
            conn.execute("DELETE FROM x_credit_pause WHERE id = 1")
            conn.commit()
        finally:
            conn.close()
        publisher = threading.Thread(target=credit._publish_pause_file)
        with mind_home.locked(("work",), "x-pause.json"):
            publisher.start()
            publisher.join(0.3)
            self.assertTrue(publisher.is_alive(),
                            "the publisher waits for the pause lock")
            conn = credit.open_db(credit.SCHEMA)
            try:
                conn.execute(
                    "INSERT INTO x_credit_pause (id, since, strikes, until) "
                    "VALUES (1, ?, 2, ?)", (T0, T0 + 3600))
                conn.commit()
            finally:
                conn.close()
        publisher.join(5)
        self.assertFalse(publisher.is_alive())
        stored = self.pause_file()
        self.assertTrue(stored["paused"],
                        "the newer 402's pause is not cleared by the delayed publisher")
        self.assertEqual(stored["credit_until"], T0 + 3600)

    def test_a_failed_replacement_write_leaves_the_corrupt_mirror_standing(self):
        # CodeRabbit on #1354: the corrupt mirror was renamed aside
        # before its replacement was written, so a failed write left
        # no live pause file at all and pause-status reported
        # paused:false while SQLite still held the pause. The
        # corrupt bytes are now copied aside and the live name stays
        # until the replacement is atomically renamed over it, so a
        # failed write leaves the corrupt file standing to be
        # reported as corruption.
        from teeny_hands import mind_home
        self.refused()
        path = self.root / "state" / "home" / "work" / "x-pause.json"
        path.write_text("{not json", encoding="utf-8")
        real_write = mind_home.write

        def fail_write(parts, name, text, mode=0o644):
            if name == "x-pause.json":
                raise mind_home.HomeError("could not write x-pause.json")
            return real_write(parts, name, text, mode)

        with mock.patch.object(mind_home, "write", fail_write):
            credit._publish_pause_file()
        self.assertEqual(path.read_text(encoding="utf-8"), "{not json",
                         "the live name remains until a replacement is ready")
        bad = path.with_name("x-pause.json.bad")
        self.assertEqual(bad.read_text(encoding="utf-8"), "{not json",
                         "the corrupt bytes are preserved aside")
        credit._publish_pause_file()
        stored = self.pause_file()
        self.assertTrue(stored["paused"])
        self.assertEqual(stored["credit_until"], T0 + 900)

    def test_a_digit_run_split_across_chunks_keeps_its_deadline(self):
        # CodeRabbit on #1354: a digit run past the number keep cap,
        # split by a chunk boundary, still answered the prefix that
        # fit as its exact text, so the token was valued from the
        # truncated prefix. With the boundary after 100 exponent
        # zeros, `200000000e` + 129 zeros + `1` scanned as
        # 200000000 — a past deadline — instead of 2000000000, and
        # the drain could call the broker once credit recovered. A
        # run past the cap now answers no text, so the token is
        # valued by magnitude from the whole run.
        payload = (" " * 65387
                   + '{"paused":true,"rule":"gap","next_try":200000000e'
                   + "0" * 129 + "1}").encode("utf-8")
        chunks = [payload[at:at + 65536]
                  for at in range(0, len(payload), 65536)]
        scanned = credit._scan_pause_record(chunks)
        self.assertEqual(scanned["next_try"], 2000000000.0,
                         "the split exponent keeps the deadline it names")

    def test_a_large_exponent_cancelling_a_long_fraction_keeps_its_deadline(self):
        # CodeRabbit on #1354: the exponent was clamped on its own
        # at 1_000_000, so a large exponent cancelling a long
        # fractional prefix read as underflow: `0.` + 9,999,990
        # zeros + `2000000000e10000000` is the finite deadline
        # 2000000000 to json.loads, but scanned as 0.0 and the gap
        # ended at once. Overflow and underflow are now judged
        # from the mantissa's scale and the exponent together.
        token = "0." + "0" * 9999990 + "2000000000e10000000"
        scanned = credit._scan_pause_record(
            [('{"paused": true, "gap_until": %s}' % token).encode("utf-8")])
        self.assertEqual(scanned["gap_until"], 2000000000.0,
                         "the cancelling exponent keeps its deadline")
        scanned = credit._scan_pause_record(
            [('{"paused": true, "gap_until": %s}'
              % ("0." + "0" * 9999990 + "2000000000e20000000")).encode("utf-8")])
        self.assertEqual(scanned["gap_until"], float("inf"),
                         "a combined magnitude past the range still overflows")
        scanned = credit._scan_pause_record(
            [b'{"paused": true, "gap_until": 2000000000e-10000000}'])
        self.assertEqual(scanned["gap_until"], 0.0,
                         "a combined magnitude past the range still underflows")

    def test_fractional_zeros_keep_their_place_in_an_oversized_mantissa(self):
        # CodeRabbit on #1354: the magnitude path concatenated the
        # integer and fraction significant digits directly, dropping
        # the fraction's leading zeros: `2.` + 129 zeros + `9e9`
        # scanned as 2900000000.0 where json.loads reads
        # 2000000000.0, so the drain would wait 900,000,000 seconds
        # past the gap deadline the record names.
        scanned = credit._scan_pause_record(
            [('{"paused": true, "gap_until": %s}'
              % ("2." + "0" * 129 + "9e9")).encode("utf-8")])
        self.assertEqual(scanned["gap_until"], 2000000000.0,
                         "the fractional zeros keep their place")
        scanned = credit._scan_pause_record(
            [b'{"paused": true, "gap_until": 2.0e9}'])
        self.assertEqual(scanned["gap_until"], 2000000000.0,
                         "an ordinary short mantissa is unchanged")

    def test_archiving_a_sparse_corrupt_mirror_reads_its_data_not_its_holes(self):
        # CodeRabbit on #1354: the set-aside copy read every
        # apparent byte of a sparse mirror, holes included, while
        # the pause lock was held — a 1 TiB sparse file meant
        # millions of reads of zeros before the credit deadline
        # could publish. The copy is hole-aware now, so the publish
        # reads the mirror's data and seeks past its holes.
        self.refused()
        path = self.root / "state" / "home" / "work" / "x-pause.json"
        apparent = 256 * 1024 * 1024
        with open(path, "wb") as fh:
            fh.write(b"{not json")
            fh.truncate(apparent)
        real_read = os.read
        read_total = 0

        def counting_read(fd, count):
            nonlocal read_total
            chunk = real_read(fd, count)
            read_total += len(chunk)
            return chunk

        with mock.patch.object(os, "read", counting_read):
            credit._publish_pause_file()
        stored = self.pause_file()
        self.assertEqual(stored["credit_until"], T0 + 900,
                         "the credit deadline is published over the sparse record")
        self.assertLess(read_total, apparent // 8,
                        "the publish reads data, not the sparse holes")
        bad = path.with_name("x-pause.json.bad")
        if bad.exists():
            self.assertEqual(bad.stat().st_size, apparent)
            with open(bad, "rb") as fh:
                self.assertEqual(fh.read(9), b"{not json")

    def test_a_corrupt_mirror_past_the_backup_limit_is_left_unbacked_up(self):
        # CodeRabbit on #1354: the set-aside copy's work was
        # unbounded, so a huge corrupt mirror held the pause lock
        # for as long as it took to read. The backup is best-effort
        # and bounded now: past the limit it is logged and skipped,
        # the live file stays until its replacement is ready, and
        # the credit deadline still publishes.
        self.refused()
        path = self.root / "state" / "home" / "work" / "x-pause.json"
        path.write_bytes(b"x" * (32 * 1024 * 1024))
        credit._publish_pause_file()
        stored = self.pause_file()
        self.assertTrue(stored["paused"])
        self.assertEqual(stored["credit_until"], T0 + 900,
                         "publication goes on without the backup")
        self.assertFalse(path.with_name("x-pause.json.bad").exists(),
                         "a backup past its limit leaves no partial copy")

    def test_the_broken_store_fallback_never_shortens_the_mirror(self):
        # CodeRabbit on #1354: with SQLite unavailable, ran_out
        # published its 15-minute fallback over a mirrored pause that
        # ran longer, so the drain could call the broker before the
        # longer pause ended. The fallback keeps the later deadline;
        # a database-backed publish still clears it.
        self.refused()
        path = self.root / "state" / "home" / "work" / "x-pause.json"
        longer = {"paused": True, "next_try": T0 + 3600, "seen_at": T0,
                  "rule": "x_paused", "source": "hand",
                  "credit_until": T0 + 3600, "gap_until": None}
        path.write_text(json.dumps(longer, sort_keys=True) + "\n", encoding="utf-8")
        credit._publish_pause_file(T0 + 900)
        self.assertEqual(self.pause_file()["credit_until"], T0 + 3600)
        shorter = dict(longer, next_try=T0 + 300, credit_until=T0 + 300)
        path.write_text(json.dumps(shorter, sort_keys=True) + "\n", encoding="utf-8")
        credit._publish_pause_file(T0 + 900)
        self.assertEqual(self.pause_file()["credit_until"], T0 + 900)

    def test_the_pause_lock_is_exclusive(self):
        # The hand and the drain hold the same lock file for every
        # read-check-write of x-pause.json, so a check and its write
        # cannot interleave with the other writer's.
        from teeny_hands import mind_home
        entered = threading.Event()
        release = threading.Event()
        second_got_in = []

        def hold():
            with mind_home.locked(("work",), "x-pause.json"):
                entered.set()
                release.wait(5)

        def contend():
            with mind_home.locked(("work",), "x-pause.json"):
                second_got_in.append(True)

        holder = threading.Thread(target=hold)
        holder.start()
        self.assertTrue(entered.wait(5))
        contender = threading.Thread(target=contend)
        contender.start()
        contender.join(0.3)
        self.assertEqual(second_got_in, [], "the second writer waits for the lock")
        release.set()
        holder.join(5)
        contender.join(5)
        self.assertEqual(second_got_in, [True])

    def test_calls_already_under_way_neither_lengthen_nor_end_it(self):
        first = credit.ran_out()
        self.at(T0 + MINUTE)
        self.assertEqual(credit.ran_out(), first)
        self.assertEqual(row()["strikes"], 1)

    def test_a_broken_store_never_stops_a_call(self):
        self.read.status = 200
        with mock.patch.object(credit, "open_db", side_effect=OSError("disk")):
            self.call()
            self.read.status = 402
            self.refused()


class WritesTest(Replying):
    def pause(self):
        credit.ran_out()

    def assert_paused(self, fn, *args):
        with self.assertRaises(hand.Refused) as caught:
            fn(*args)
        self.assertEqual(caught.exception.detail["rule"], "x_paused")

    def test_every_write_is_refused_before_the_guard_and_x(self):
        self.configure(X_LIKES="1", REPLY_MIN_INTERVAL_MS="45000")
        self.pause()
        self.assert_paused(publish.post, {"text": "gm"})
        self.assert_paused(publish.thread, {"posts": ["one", "two"]})
        self.assert_paused(publish.reply, "5", {"text": "hi"})
        self.assert_paused(publish.like, "5")
        self.assertEqual((self.guard.calls, self.x.requests()), ([], []))
        self.assertEqual(self.table("x_posts") + self.table("x_replies"), [])

    def test_a_402_on_the_send_uses_nothing_up_and_the_same_call_works_later(self):
        self.created.status, self.created.body = 402, OUT
        self.assert_paused(publish.reply, "5", {"text": "hi"})
        self.assertEqual((self.table("x_replies"), self.table("x_posts")), ([], []))
        self.created.status, self.created.body = 201, {"data": {"id": "99"}}
        self.at(T0 + 15 * MINUTE)
        self.assertEqual(publish.reply("5", {"text": "hi"})["id"], "99")

    def test_a_post_or_a_thread_stopped_by_402_takes_no_slot(self):
        self.created.status, self.created.body = 402, OUT
        self.assert_paused(publish.post, {"text": "gm"})
        self.at(T0 + 16 * MINUTE)
        self.assert_paused(publish.thread, {"posts": ["one", "two"]})
        self.assertEqual(self.table("x_posts"), [])
        self.created.status, self.created.body = 201, {"data": {"id": "99"}}
        self.at(T0 + 32 * MINUTE)
        self.assertEqual(publish.post({"text": "gm"})["id"], "99")

    def test_a_thread_cut_mid_way_still_says_what_went_out(self):
        calls = []

        def create(self_, text, **_):
            calls.append(text)
            if len(calls) > 1:
                raise XPaused(T0 + 900)
            return "99"

        with mock.patch.object(XApi, "create_post", create):
            with self.assertRaises(hand.HandError) as caught:
                publish.thread({"posts": ["one", "two"]})
        self.assertNotIsInstance(caught.exception, XPaused)
        self.assertEqual(caught.exception.detail["sent"], 1)

    def test_the_slot_is_shut_while_it_lasts_and_open_when_its_wait_ends(self):
        self.pause()
        self.assertEqual(publish.slot()["rule"], "x_paused")
        self.at(T0 + 15 * MINUTE)
        self.assertTrue(publish.slot()["open"])

    def test_a_403_is_still_final_for_the_post_and_pauses_nothing(self):
        self.created.status, self.created.body = 403, {"title": "Forbidden"}
        with self.assertRaises(hand.Refused) as caught:
            publish.reply("5", {"text": "hi"})
        self.assertEqual(caught.exception.detail["rule"], "x_refused")
        self.assertIsNone(row())

    def test_dry_run_and_twitr_writes_are_not_paused(self):
        self.pause()
        self.assertIsNotNone(credit.writes_paused())
        self.configure(X_TWITR_WRITES="1")
        self.assertIsNone(credit.writes_paused())
        self.configure(DRY_RUN="1")
        self.assertIsNone(credit.writes_paused())
        self.assertTrue(publish.post({"text": "gm"})["dry_run"])

    def test_a_community_search_the_pause_stopped_is_no_verdict(self):
        self.configure(X_QUOTE_COMMUNITY_ONLY="1")
        conn = hand.db()
        posting_rules.ensure_schema(conn)

        def search(*_a, **_k):
            raise XPaused(T0 + 900)

        with self.assertRaises(XPaused):
            posting_rules.check_community(conn, "42", "someone", "gm", search)


class MentionsTest(IngestBase):
    def test_a_pause_skips_the_poll_loses_nothing_and_still_offers_what_is_queued(self):
        self.x.route("GET", MENTIONS, page(("11", "8", "wen moon")))
        mentions.ingest(offer=False)
        credit.ran_out()
        out = mentions.ingest()
        self.assertEqual((out["poll"]["rule"], out["offered"]), ("x_paused", 1))
        self.assertEqual(len(self.x.requests("GET", MENTIONS)), 1)
        self.x.route("GET", MENTIONS, page(("12", "8", "again")))
        self.at(T0 + 15 * MINUTE)
        self.assertEqual(mentions.ingest()["new"], {"pending": 1})
        self.assertEqual(self.x.requests("GET", MENTIONS)[-1].query["since_id"], "11")


class PeersTest(PeersBase):
    def test_a_paused_search_is_not_kept_as_one_that_found_nothing(self):
        self.peers_file("alice\n")
        search = self.x.route("GET", SEARCH, OUT, status=402)
        self.assertIn("402", peers.read()["errors"][0]["error"])
        self.assertEqual(self.table("x_peer_searches"), [])
        search.status, search.body = 200, found(("201", "alice", "a build", T0))
        self.at(T0 + 15 * MINUTE)
        self.assertEqual([p["id"] for p in peers.read(reuse_hours=12)["posts"]], ["201"])


class DmsTest(DmTest):
    def test_dms_wait_whole_and_go_on_after(self):
        self.received(("e1", "hey teeny", "200", 1))
        credit.ran_out()
        self.assertEqual(self.ingest()["new"], {"pending": 1})  # reading what came in costs nothing
        self.assertEqual(self.x.requests(), [])
        self.assertEqual(dms.pending()["conversations"], [])
        with self.assertRaises(XPaused):
            dms.send({"conversation_id": dms.db().execute("SELECT conversation_id c FROM x_dm_messages").fetchone()["c"],
                      "text": "hi"}, api=self.api(), session=self.session)
        self.assertEqual(self.rows("SELECT count(*) FROM x_dm_sent"), [(0,)])
        os.environ["TEENY_NOW"] = str(NOW + 15 * MINUTE)
        self.assertEqual(len(dms.pending()["conversations"]), 1)

    def test_a_poll_the_pause_cut_short_stays_due_so_its_events_are_not_lost(self):
        # A poll-only event has no inbox row: if the poll were marked done before
        # the run could read it, nothing would fetch it again for a day.
        self.x.route("GET", "/2/chat/conversations", {"data": []})
        self.x.route("GET", "/2/users/200/public_keys", OUT, status=402)

        class Needs:
            def __init__(self, me_id, fetch):
                self.fetch = fetch

            def decrypt(self, *_):
                self.fetch(["200"])
                return []

        with mock.patch.object(dms, "_poll", lambda api, token: ({"c": ["ev"]}, {})), \
                mock.patch.object(dms.xchat, "Session", Needs), self.assertRaises(XPaused):
            dms.ingest(poll=True, api=self.api())
        self.assertEqual(self.rows("SELECT count(*) FROM x_dm_polls"), [(0,)])
        self.configure(X_DM_POLL_HOURS="1")
        self.assertTrue(dms._poll_due(dms.db()))

    def test_a_message_whose_key_the_pause_kept_back_stays_queued(self):
        self.received(("e1", "hey teeny", "200", 1))

        class Swallows:
            def __init__(self, me_id, fetch):
                self.fetch = fetch

            def decrypt(self, *_):
                try:
                    self.fetch(["200"])
                except Exception:  # noqa: BLE001 - as the SDK may
                    pass
                return []

        self.x.route("GET", "/2/users/200/public_keys", OUT, status=402)
        with mock.patch.object(dms.xchat, "Session", Swallows), self.assertRaises(XPaused):
            dms.ingest(api=self.api())
        self.assertEqual(self.rows("SELECT count(*) FROM x_dm_inbox"), [(1,)])
