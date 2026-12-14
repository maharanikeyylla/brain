"""Tests for the post-queue drain (issue #1336).

The tool is loaded from source, never imported as a module: its folder name
has a dash. The broker is faked: TEENY_CLI points at a small script in the
temporary home that logs its calls and answers from a control file the test
writes, so no test posts anything or depends on the clock.
"""
from __future__ import annotations

import contextlib
import fcntl
import importlib.util
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[2]
TOOL = REPO / "home" / "tools" / "post-queue" / "run.py"

_spec = importlib.util.spec_from_file_location("post_queue", TOOL)
post_queue = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(post_queue)

T0 = "2026-12-03T06:00:00Z"
T1 = "2026-12-03T07:00:00Z"
T2 = "2026-12-03T12:00:00Z"

FAKE_BROKER = '''#!/usr/bin/env python3
"""A stand-in for $TEENY_CLI: log the call, answer from the control file."""
import json, os, sys, time
with open(os.environ["FAKE_TEENY_CALLS"], "a", encoding="utf-8") as f:
    f.write(json.dumps(sys.argv[1:]) + "\\n")
control = json.load(open(os.environ["FAKE_TEENY_CONTROL"]))
time.sleep(control.get("sleep", 0))
out = control.get("stdout", {})
sys.stdout.write(out if isinstance(out, str) else json.dumps(out))
sys.stdout.flush()
sys.exit(control.get("exit", 0))
'''


def epoch(iso):
    return post_queue.parse_time(iso).timestamp()


def ok_answer():
    return {"status": "ok", "exit": 0, "result": {"ok": True, "id": "1870000000000000000"}}


def refused_answer(rule, next_at=None):
    result = {"ok": False, "refused": f"refused: {rule}", "rule": rule}
    if next_at is not None:
        result["next_at"] = next_at
    return {"status": "refused", "exit": 2, "result": result, "reason": f"refused: {rule}"}


class PostQueueDrainTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.queue = str(self.home / "work" / "post-queue.jsonl")
        self.pause = str(self.home / "work" / "x-pause.json")
        self.calls = self.home / "calls.jsonl"
        self.control = self.home / "control.json"
        self.control.write_text(json.dumps({"stdout": ok_answer()}), encoding="utf-8")
        self.calls.write_text("", encoding="utf-8")
        broker = self.home / "bin" / "teeny"
        broker.parent.mkdir(parents=True)
        broker.write_text(FAKE_BROKER, encoding="utf-8")
        broker.chmod(0o755)
        patch = mock.patch.dict(os.environ, {
            "TEENY_CLI": str(broker),
            "FAKE_TEENY_CONTROL": str(self.control),
            "FAKE_TEENY_CALLS": str(self.calls),
            # The drain lock's default is the working folder; point it at
            # the temporary home so no test writes into the checkout.
            "POST_QUEUE_DRAIN_LOCK": str(self.home / "drain.lock"),
            # An inherited pause-file override would point drain and
            # pause-status outside the fixture: clear it, so the tests
            # exercise the default path they assert on.
            "POST_QUEUE_PAUSE_FILE": "",
        })
        patch.start()
        self.addCleanup(patch.stop)
        self.addCleanup(self.tmp.cleanup)

    def run_tool(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = post_queue.main(["--queue", self.queue, *argv])
        text = out.getvalue()
        return code, json.loads(text) if text.strip() else None

    def stage(self, ref, text="hello world, this is a staged post", now=T0):
        draft = self.home / ref
        draft.parent.mkdir(parents=True, exist_ok=True)
        draft.write_text(text, encoding="utf-8")
        code, data = self.run_tool("add", ref, "0", "--now", now)
        self.assertEqual(code, 0, data)
        return data["entry"]

    def drain(self, now=T1):
        return self.run_tool("drain", "--now", now)

    def set_broker(self, stdout, exit=0, sleep=0):
        self.control.write_text(
            json.dumps({"stdout": stdout, "exit": exit, "sleep": sleep}), encoding="utf-8")

    def broker_calls(self):
        return [json.loads(line) for line in
                self.calls.read_text(encoding="utf-8").splitlines() if line.strip()]

    def pause_file(self):
        return json.loads(Path(self.pause).read_text(encoding="utf-8"))

    def entry(self, entry_id):
        return next(e for e in post_queue.load_queue(self.queue) if e["id"] == entry_id)

    def write_pause(self, paused, next_try, source="refusal"):
        Path(self.pause).parent.mkdir(parents=True, exist_ok=True)
        Path(self.pause).write_text(json.dumps({
            "paused": paused, "next_try": next_try, "seen_at": epoch(T0),
            "rule": "x_paused" if paused else None,
            "source": source if paused else None}), encoding="utf-8")

    def test_pause_active_makes_no_do_call(self):
        self.stage("notes/draft.md")
        self.write_pause(True, epoch(T2))
        code, data = self.drain(now=T1)
        self.assertEqual(code, 0)
        self.assertEqual(data["skipped"], "x_paused")
        self.assertTrue(data["paused"])
        self.assertEqual(data["next_try"], epoch(T2))
        self.assertEqual(data["sent"], 0)
        self.assertEqual(self.broker_calls(), [])

    def test_a_deadline_free_gap_hold_keeps_its_rule(self):
        # CodeRabbit on #1354: refresh rewrote a deadline-free
        # {"paused": true, "rule": "gap"} hold with rule null, so the
        # drain reported it as x_paused. The rule stands.
        self.stage("notes/draft.md")
        Path(self.pause).parent.mkdir(parents=True, exist_ok=True)
        Path(self.pause).write_text(json.dumps(
            {"paused": True, "rule": "gap", "source": "refusal"}), encoding="utf-8")
        code, data = self.drain(now=T1)
        self.assertEqual(code, 0)
        self.assertTrue(data["paused"])
        self.assertEqual(data["skipped"], "gap")
        self.assertEqual(self.pause_file()["rule"], "gap")
        self.assertEqual(self.broker_calls(), [])

    def test_queue_and_pause_paths_naming_one_file_are_refused(self):
        # CodeRabbit on #1354: --queue and --pause-file naming the
        # same file make the queue lock and the pause lock one lock,
        # and the drain waited on itself. Refused before either lock.
        self.stage("notes/draft.md")
        code, data = self.run_tool("drain", "--pause-file", self.queue, "--now", T1)
        self.assertEqual(code, 1)
        self.assertIsNone(data)
        self.assertEqual(self.broker_calls(), [])

    def test_a_draft_ref_with_a_nul_is_deferred_not_a_crash(self):
        # CodeRabbit on #1354: a hand-edited ref with an embedded NUL
        # passed the plain-path checks and realpath raised ValueError
        # out of the drain, leaving the entry to be selected again.
        entry = self.stage("notes/draft.md")
        entries = post_queue.load_queue(self.queue)
        entries[0]["ref"] = "notes/\x00draft.md"
        post_queue.save_queue(self.queue, entries)
        code, data = self.drain(now=T1)
        self.assertEqual(code, 1)
        self.assertIsNone(data)
        kept = self.entry(entry["id"])
        self.assertEqual(kept["status"], "queued")
        self.assertIsNotNone(kept["next_try"], "the entry is deferred, not crashed on")
        self.assertEqual(self.broker_calls(), [])

    def test_an_unauthorised_broker_never_parks_the_draft(self):
        # CodeRabbit on #1354: the broker's 401 refusal carries its
        # structured reason at the top level; recorded as `other`,
        # three runs with mismatched credentials parked the draft and
        # fixing the credentials did not revive it. Authentication
        # failures defer like a failed call instead.
        entry = self.stage("notes/draft.md")
        self.set_broker({"status": "refused", "reason": "unauthorised"})
        for now in (T1, "2026-12-03T07:15:01Z", "2026-12-03T07:30:02Z"):
            code, data = self.drain(now=now)
            self.assertEqual(code, 1)
            self.assertIsNone(data)
        kept = self.entry(entry["id"])
        self.assertEqual(kept["status"], "queued")
        self.assertEqual(kept["refusals"], [])
        self.assertEqual(len(self.broker_calls()), 3)

    def test_a_deliberate_route_refusal_still_counts_as_other(self):
        entry = self.stage("notes/draft.md")
        self.set_broker({"status": "refused", "reason": "the studio route is disabled"})
        code, data = self.drain(now=T1)
        self.assertEqual(code, 0)
        self.assertEqual(data["refused"], "other")
        self.assertEqual(self.entry(entry["id"])["refusal_count"], 1)

    def test_a_pause_published_during_draft_read_stops_dispatch(self):
        # CodeRabbit on #1354: the pause was checked at selection
        # only, so a credit pause a reply published while the draft
        # was read still let the broker call through. The pause is
        # rechecked immediately before dispatch.
        entry = self.stage("notes/draft.md")
        real_read = post_queue.read_draft

        def publish_then_read(ref):
            self.write_pause(True, epoch(T2), source="hand")
            return real_read(ref)

        with mock.patch.object(post_queue, "read_draft", publish_then_read):
            code, data = self.drain(now=T1)
        self.assertEqual(code, 0)
        self.assertTrue(data["paused"])
        self.assertEqual(data["sent"], 0)
        self.assertEqual(data["skipped"], "x_paused")
        self.assertEqual(self.broker_calls(), [])
        self.assertEqual(self.entry(entry["id"])["status"], "queued")

    def test_a_hand_mirrored_credit_pause_blocks_the_drain(self):
        # CodeRabbit on #1354: the hand mirrors its SQLite credit pause into
        # work/x-pause.json (hands/lib/teeny_hands/x/credit.py), so a 402 a
        # reply hears while the queue is empty still stops the drain.
        self.stage("notes/draft.md")
        self.write_pause(True, epoch(T2), source="hand")
        code, data = self.drain(now=T1)
        self.assertEqual(code, 0)
        self.assertEqual(data["skipped"], "x_paused")
        self.assertTrue(data["paused"])
        self.assertEqual(data["sent"], 0)
        self.assertEqual(self.broker_calls(), [])

    def test_x_paused_refusal_writes_the_refusal_next_try(self):
        entry = self.stage("notes/draft.md")
        self.set_broker(refused_answer("x_paused", next_at="2026-12-03T08:00:00Z"))
        code, data = self.drain(now=T1)
        self.assertEqual(code, 0)
        self.assertEqual(data["refused"], "x_paused")
        self.assertTrue(data["paused"])
        self.assertEqual(data["next_try"], epoch("2026-12-03T08:00:00Z"))
        stored = self.pause_file()
        self.assertEqual(stored["source"], "refusal")
        self.assertEqual(stored["rule"], "x_paused")
        self.assertEqual(self.entry(entry["id"])["status"], "queued")

    def test_success_after_a_pause_sends_and_clears_it(self):
        entry = self.stage("notes/draft.md")
        self.write_pause(True, epoch(T0))  # next_try already past: not active
        code, data = self.drain(now=T1)
        self.assertEqual(code, 0)
        self.assertEqual(data["sent"], 1)
        self.assertFalse(data["paused"])
        self.assertIsNone(data["next_try"])
        self.assertEqual(self.entry(entry["id"])["status"], "sent")
        self.assertFalse(self.pause_file()["paused"])
        calls = self.broker_calls()
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], "do")
        self.assertEqual(json.loads(calls[0][1]),
                         {"do": "post_x", "text": "hello world, this is a staged post"})

    def test_one_run_sends_at_most_one_post(self):
        for i in range(3):
            self.stage(f"notes/d{i}.md")
        code, data = self.drain(now=T1)
        self.assertEqual(code, 0)
        self.assertEqual(data["sent"], 1)
        self.assertEqual(data["left"], 2)
        self.assertEqual(len(self.broker_calls()), 1)
        sent = [e for e in post_queue.load_queue(self.queue) if e["status"] == "sent"]
        self.assertEqual(len(sent), 1)

    def test_x_paused_is_a_known_refusal_reason(self):
        self.assertIn("x_paused", post_queue.REASONS)
        entry = self.stage("notes/draft.md")
        code, data = self.run_tool("refused", entry["id"], "--reason", "x_paused", "--now", T1)
        self.assertEqual(code, 0)
        # An x_paused refusal waits like a cap, one interval out: a credit
        # outage is not the post's fault, so it never parks the entry.
        self.assertEqual(data["entry"]["status"], "waiting")
        self.assertEqual(data["entry"]["next_try"], "2026-12-03T07:15:00Z")
        self.assertEqual(data["entry"]["refusals"][-1]["reason"], "x_paused")

    def test_three_x_paused_refusals_never_park_the_entry(self):
        entry = self.stage("notes/draft.md")
        for _ in range(3):
            code, data = self.run_tool("refused", entry["id"], "--reason", "x_paused",
                                       "--now", T1)
            self.assertEqual(code, 0)
        stored = self.entry(entry["id"])
        self.assertEqual(stored["status"], "waiting")
        self.assertEqual(stored["next_try"], "2026-12-03T07:15:00Z")
        self.assertEqual(stored["refusal_count"], 3)

    def test_cron_has_the_drain_every_15_minutes(self):
        import tomllib
        cron = tomllib.loads((REPO / "brain" / "cron.toml").read_text(encoding="utf-8"))
        job = cron["jobs"]["post-queue-drain"]
        # Offset :07 so the drain does not share tasks-desk's "*/15" slot:
        # seed-cron refuses two enabled jobs on the same schedule.
        self.assertEqual(job["schedule"], "7-59/15 * * * *")
        self.assertEqual(job["command"], "bin/box post-queue drain")

    def test_mind_prompt_contains_the_line_verbatim(self):
        # The maintainer asked for this line shorter, so it no longer
        # matches issue #1336 word for word: the prompt must stay under
        # 9,400 bytes, and the pause still means next_try ahead.
        # CodeRabbit on #1354: only a credit pause (rule x_paused) stops
        # all X work. A gap pause holds staged posts only: the drain waits
        # queue-wide for the slot, but replies are never subject to the
        # gap, so they still go.
        line = ("Staged X posts go into post-queue with add; I never arm a wake to retry one. "
                "While a credit pause is active (work/x-pause.json, rule x_paused, next_try ahead), "
                "I do nothing on X: the drain sends it. "
                "A gap pause holds staged posts only; replies still go.")
        text = (REPO / "brain" / "agents" / "mind.md").read_text(encoding="utf-8")
        self.assertIn(line, text)
        self.assertNotIn("While the X pause is active", text)

    def test_docs_say_staged_posts_wait_in_post_queue(self):
        text = (REPO / "docs" / "mind.md").read_text(encoding="utf-8")
        self.assertIn("Staged X posts wait in post-queue", text)

    def test_x_paused_refusal_without_a_usable_next_try_uses_one_interval(self):
        cases = [
            ("no next-try in the body", {}),
            ("a non-numeric next-try", {"next_at": "soon"}),
            ("a next-try in the past", {"next_at": T0}),
        ]
        for i, (label, extra) in enumerate(cases):
            with self.subTest(label=label):
                # Each case must reach the broker: without clearing the
                # pause the first case wrote, the later cases would stop
                # at the paused branch and pass without exercising the
                # fallback at all.
                Path(self.pause).unlink(missing_ok=True)
                self.stage(f"notes/case{i}.md")
                result = {"ok": False, "refused": "paused", "rule": "x_paused", **extra}
                self.set_broker({"status": "refused", "exit": 2,
                                 "result": result, "reason": "paused"})
                before = len(self.broker_calls())
                code, data = self.drain(now=T1)
                self.assertEqual(code, 0)
                self.assertEqual(len(self.broker_calls()), before + 1)
                self.assertEqual(data["next_try"], epoch(T1) + 900)
                self.assertEqual(self.pause_file()["source"], "interval")

    def test_missing_pause_file_is_treated_as_not_paused(self):
        entry = self.stage("notes/draft.md")
        self.assertFalse(Path(self.pause).exists())
        code, data = self.drain(now=T1)
        self.assertEqual(code, 0)
        self.assertEqual(data["sent"], 1)
        self.assertTrue(Path(self.pause).exists())
        self.assertFalse(self.pause_file()["paused"])

    def test_corrupt_pause_file_is_set_aside_and_the_run_exits_2(self):
        entry = self.stage("notes/draft.md")
        Path(self.pause).parent.mkdir(parents=True, exist_ok=True)
        Path(self.pause).write_text("{not json", encoding="utf-8")
        code, data = self.drain(now=T1)
        self.assertEqual(code, 2)
        self.assertEqual(data["sent"], 1)
        self.assertTrue(Path(self.pause + ".bad").exists())
        self.assertFalse(self.pause_file()["paused"])

    def test_an_oversized_not_paused_record_is_not_trusted(self):
        # CodeRabbit on #1354: a valid record padded past the hand
        # mirror's 4 MiB read limit parsed as "not paused" here while
        # the hand's store held an active credit deadline, so the
        # drain dispatched and pause-status reported no pause. An
        # oversized "not paused" is not a record either writer made:
        # it is set aside as corrupt, and pause-status says so
        # instead of reporting no pause.
        entry = self.stage("notes/draft.md")
        Path(self.pause).parent.mkdir(parents=True, exist_ok=True)
        Path(self.pause).write_text(
            " " * (4 * 1024 * 1024 + 1) + '{"paused": false}\n',
            encoding="utf-8")
        code, _ = self.run_tool("pause-status", "--now", T1)
        self.assertEqual(code, 2,
                         "pause-status reports the oversized record, not no pause")
        self.assertTrue(Path(self.pause + ".bad").exists())
        self.assertFalse(Path(self.pause).exists())

    def test_an_oversized_gap_hold_is_still_honoured(self):
        # CodeRabbit on #1354: the oversized-record rule must not
        # drop a valid gap hold. A record past the mirror's read
        # limit that pauses is judged whole and honoured.
        self.stage("notes/draft.md")
        Path(self.pause).parent.mkdir(parents=True, exist_ok=True)
        record = {"paused": True, "next_try": None, "seen_at": epoch(T0),
                  "rule": "gap", "source": "refusal"}
        Path(self.pause).write_text(
            " " * (4 * 1024 * 1024 + 1) + json.dumps(record) + "\n",
            encoding="utf-8")
        code, data = self.drain(now=T1)
        self.assertEqual(code, 0)
        self.assertTrue(data["paused"])
        self.assertEqual(data["sent"], 0)
        self.assertEqual(data["skipped"], "gap")
        self.assertFalse(Path(self.pause + ".bad").exists(),
                         "a valid oversized hold is not quarantined")

    def test_deeply_nested_pause_file_is_set_aside_and_the_run_exits_2(self):
        # json recurses per nesting level, so a pause file nested past the
        # interpreter's limit raises RecursionError, not ValueError: the
        # drain must set it aside the same way it does a broken file.
        entry = self.stage("notes/draft.md")
        Path(self.pause).parent.mkdir(parents=True, exist_ok=True)
        Path(self.pause).write_text("[" * 10000 + "]" * 10000, encoding="utf-8")
        code, data = self.drain(now=T1)
        self.assertEqual(code, 2)
        self.assertEqual(data["sent"], 1)
        self.assertTrue(Path(self.pause + ".bad").exists())
        self.assertFalse(self.pause_file()["paused"])
        # The pause-status run must move its own corrupt file: remove
        # the drain's .bad first, or the assertions would pass on the
        # file the drain left even if pause-status moved nothing.
        Path(self.pause + ".bad").unlink()
        nested = "[" * 10000 + "]" * 10000
        Path(self.pause).write_text(nested, encoding="utf-8")
        code, _ = self.run_tool("pause-status", "--now", T1)
        self.assertEqual(code, 2)
        self.assertFalse(Path(self.pause).exists(), "pause-status moved its own corrupt file")
        self.assertEqual(Path(self.pause + ".bad").read_text(encoding="utf-8"), nested)

    def test_pause_file_with_huge_next_try_is_set_aside_and_the_run_exits_2(self):
        # math.isfinite raises OverflowError on an int past float range
        # (10**400), so a pause file carrying one must be corrupt, not a
        # crash: every later run would hit the same file otherwise.
        entry = self.stage("notes/draft.md")
        Path(self.pause).parent.mkdir(parents=True, exist_ok=True)
        Path(self.pause).write_text(json.dumps(
            {"paused": True, "next_try": 10 ** 400, "seen_at": epoch(T0)}),
            encoding="utf-8")
        code, data = self.drain(now=T1)
        self.assertEqual(code, 2)
        self.assertEqual(data["sent"], 1)
        self.assertTrue(Path(self.pause + ".bad").exists())
        self.assertFalse(self.pause_file()["paused"])
        Path(self.pause + ".bad").unlink()
        huge = json.dumps({"paused": True, "next_try": 10 ** 400, "seen_at": epoch(T0)})
        Path(self.pause).write_text(huge, encoding="utf-8")
        code, _ = self.run_tool("pause-status", "--now", T1)
        self.assertEqual(code, 2)
        self.assertFalse(Path(self.pause).exists(), "pause-status moved its own corrupt file")
        self.assertEqual(Path(self.pause + ".bad").read_text(encoding="utf-8"), huge)

    def test_gap_refusal_with_huge_next_at_falls_back_to_one_interval(self):
        # A refusal body carrying next_at past float range must not crash
        # the drain in pause_next_try: it waits one interval out instead.
        entry = self.stage("notes/draft.md")
        self.set_broker(refused_answer("gap", next_at=10 ** 400))
        code, data = self.drain(now=T1)
        self.assertEqual(code, 0)
        self.assertEqual(data["refused"], "gap")
        self.assertTrue(data["paused"])
        self.assertEqual(data["next_try"], epoch(T1) + 900)
        stored = self.pause_file()
        self.assertEqual(stored["rule"], "gap")
        self.assertEqual(stored["source"], "interval")
        kept = self.entry(entry["id"])
        self.assertEqual(kept["status"], "queued")
        self.assertEqual(kept["refusals"], [])

    def test_a_failed_do_call_keeps_the_entry_queued(self):
        cases = [
            ("non-zero exit, no JSON", {"stdout": "boom\n", "exit": 1, "sleep": 0}),
            ("garbage stdout", {"stdout": "not json at all", "exit": 0, "sleep": 0}),
            ("timeout", {"stdout": ok_answer(), "exit": 0, "sleep": 5}),
        ]
        for i, (label, control) in enumerate(cases):
            with self.subTest(label=label):
                # A fresh entry per case: a failed run defers the entry one
                # interval out, so the same entry would not be due again
                # at the same time.
                entry = self.stage(f"notes/fail{i}.md")
                self.control.write_text(json.dumps(control), encoding="utf-8")
                with mock.patch.object(post_queue, "DO_TIMEOUT_SECS", 1):
                    code, _ = self.drain(now=T1)
                self.assertEqual(code, 1)
                stored = self.entry(entry["id"])
                self.assertEqual(stored["status"], "queued")
                self.assertEqual(stored["next_try"], "2026-12-03T07:15:00Z")
                self.assertFalse(Path(self.pause).exists())

    def test_cap_and_voice_refusals_use_the_existing_path(self):
        cases = [
            ("daily_cap", "cap", "waiting", "2026-12-04T00:00:00Z"),
            ("voice", "voice", "needs-rewrite", None),
        ]
        for hand_rule, reason, status, next_try in cases:
            with self.subTest(rule=hand_rule):
                entry = self.stage(f"notes/{hand_rule}.md")
                self.set_broker(refused_answer(hand_rule))
                code, data = self.drain(now=T1)
                self.assertEqual(code, 0)
                self.assertEqual(data["refused"], reason)
                stored = self.entry(entry["id"])
                self.assertEqual(stored["status"], status)
                self.assertEqual(stored["next_try"], next_try)
                self.assertFalse(Path(self.pause).exists())

    def test_gap_refusal_waits_queue_wide_until_next_at(self):
        # A gap refusal is queue-wide, not the post's fault, so the drain
        # waits until the slot opens the way an x_paused refusal does, and
        # the entry is left untouched: no refusal recorded, no retry pushed.
        entry = self.stage("notes/draft.md")
        self.set_broker(refused_answer("gap", next_at=T2))
        code, data = self.drain(now=T1)
        self.assertEqual(code, 0)
        self.assertEqual(data["refused"], "gap")
        self.assertTrue(data["paused"])
        self.assertEqual(data["next_try"], epoch(T2))
        stored = self.pause_file()
        self.assertEqual(stored["rule"], "gap")
        self.assertEqual(stored["source"], "refusal")
        kept = self.entry(entry["id"])
        self.assertEqual(kept["status"], "queued")
        self.assertIsNone(kept["next_try"])
        self.assertEqual(kept["refusals"], [])
        # While the gap pause is active the drain makes no do call at all.
        self.set_broker(ok_answer())
        before = len(self.broker_calls())
        code, data = self.drain(now="2026-12-03T07:15:00Z")
        self.assertEqual(code, 0)
        self.assertEqual(data["skipped"], "gap")
        self.assertEqual(len(self.broker_calls()), before)
        # At the slot's opening time the entry goes out.
        code, data = self.drain(now=T2)
        self.assertEqual(code, 0)
        self.assertEqual(data["sent"], 1)
        self.assertEqual(self.entry(entry["id"])["status"], "sent")

    def test_gap_refusal_without_a_usable_next_try_uses_one_interval(self):
        entry = self.stage("notes/draft.md")
        self.set_broker(refused_answer("gap"))
        code, data = self.drain(now=T1)
        self.assertEqual(code, 0)
        self.assertEqual(data["refused"], "gap")
        self.assertTrue(data["paused"])
        self.assertEqual(data["next_try"], epoch(T1) + 900)
        self.assertEqual(self.pause_file()["source"], "interval")
        self.assertEqual(self.entry(entry["id"])["status"], "queued")
        self.assertEqual(self.entry(entry["id"])["refusals"], [])

    def test_three_due_entries_survive_repeated_gap_refusals(self):
        # The maintainer's example: A, B and C are due, one post goes out,
        # and the runs after it hit the gap again and again. No entry is
        # parked for it: each gap refusal waits queue-wide until the slot
        # opens, and every entry eventually posts.
        ids = [self.stage(f"notes/{name}.md")["id"] for name in ("a", "b", "c")]
        slot2 = "2026-12-03T17:00:00Z"
        # One post goes out at S.
        code, data = self.drain(now=T1)
        self.assertEqual(code, 0)
        self.assertEqual(data["sent"], 1)
        # The next run hits the gap: the drain waits until the slot opens
        # instead of handing the next due entry a refusal.
        self.set_broker(refused_answer("gap", next_at=T2))
        code, data = self.drain(now="2026-12-03T07:15:00Z")
        self.assertEqual(code, 0)
        self.assertEqual(data["refused"], "gap")
        self.assertTrue(data["paused"])
        self.assertEqual(data["next_try"], epoch(T2))
        # Runs before the slot opens make no do call at all.
        before = len(self.broker_calls())
        code, data = self.drain(now="2026-12-03T07:30:00Z")
        self.assertEqual(code, 0)
        self.assertEqual(data["skipped"], "gap")
        self.assertEqual(len(self.broker_calls()), before)
        # At the slot, the next entry goes out, opening a new gap.
        self.set_broker(ok_answer())
        code, data = self.drain(now=T2)
        self.assertEqual(code, 0)
        self.assertEqual(data["sent"], 1)
        self.set_broker(refused_answer("gap", next_at=slot2))
        code, data = self.drain(now="2026-12-03T12:15:00Z")
        self.assertEqual(code, 0)
        self.assertEqual(data["refused"], "gap")
        self.assertEqual(data["next_try"], epoch(slot2))
        # At the second slot, the last entry goes out.
        self.set_broker(ok_answer())
        code, data = self.drain(now=slot2)
        self.assertEqual(code, 0)
        self.assertEqual(data["sent"], 1)
        self.assertEqual(data["left"], 0)
        stored = {e["id"]: e for e in post_queue.load_queue(self.queue)}
        for entry_id in ids:
            self.assertEqual(stored[entry_id]["status"], "sent")
            self.assertEqual(stored[entry_id]["refusals"], [])
            self.assertEqual(stored[entry_id]["refusal_count"], 0)

    def test_empty_queue_makes_no_do_call(self):
        code, data = self.drain(now=T1)
        self.assertEqual(code, 0)
        self.assertEqual(data, {"ok": True, "sent": 0, "refused": None, "paused": False,
                                "next_try": None, "left": 0})
        self.assertEqual(self.broker_calls(), [])

    def test_two_drains_at_once_second_is_skipped(self):
        self.stage("notes/draft.md")
        lock = self.home / "drain.lock"
        fd = os.open(lock, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            code, data = self.drain(now=T1)
            self.assertEqual(code, 0)
            self.assertEqual(data, {"ok": True, "skipped": "locked"})
            self.assertEqual(self.broker_calls(), [])
        finally:
            os.close(fd)

    def test_unwritable_pause_file_still_records_the_queue_result(self):
        entry = self.stage("notes/draft.md")
        Path(self.pause).mkdir(parents=True, exist_ok=True)  # a directory, not a file
        code, data = self.drain(now=T1)
        self.assertEqual(code, 1)
        self.assertEqual(data["sent"], 1)
        self.assertEqual(self.entry(entry["id"])["status"], "sent")

    def test_missing_draft_is_a_clean_failure(self):
        code, data = self.run_tool("add", "notes/gone.md", "0", "--now", T0)
        self.assertEqual(code, 0)
        entry = data["entry"]
        code, _ = self.drain(now=T1)
        self.assertEqual(code, 1)
        self.assertEqual(self.broker_calls(), [])
        stored = self.entry(entry["id"])
        self.assertEqual(stored["status"], "queued")
        self.assertEqual(stored["next_try"], "2026-12-03T07:15:00Z")

    def test_a_draft_symlinked_outside_the_home_is_refused(self):
        outside = tempfile.TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        secret = Path(outside.name) / "secret.md"
        secret.write_text("this must never be posted", encoding="utf-8")
        link = self.home / "notes" / "draft.md"
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(secret)
        code, data = self.run_tool("add", "notes/draft.md", "0", "--now", T0)
        self.assertEqual(code, 0)
        entry = data["entry"]
        code, _ = self.drain(now=T1)
        self.assertEqual(code, 1)
        self.assertEqual(self.broker_calls(), [])
        stored = self.entry(entry["id"])
        self.assertEqual(stored["status"], "queued")
        self.assertEqual(stored["next_try"], "2026-12-03T07:15:00Z")

    def test_a_failed_draft_lets_the_next_entry_through(self):
        code, data = self.run_tool("add", "notes/gone.md", "1", "--now", T0)
        self.assertEqual(code, 0)
        first = data["entry"]
        second = self.stage("notes/draft.md")
        code, _ = self.drain(now=T1)
        self.assertEqual(code, 1)
        self.assertEqual(self.broker_calls(), [])
        self.assertEqual(self.entry(first["id"])["status"], "queued")
        self.assertEqual(self.entry(first["id"])["next_try"], "2026-12-03T07:15:00Z")
        code, data = self.drain(now=T1)
        self.assertEqual(code, 0)
        self.assertEqual(data["sent"], 1)
        self.assertEqual(self.entry(second["id"])["status"], "sent")
        self.assertEqual(self.entry(first["id"])["status"], "queued")

    def test_a_stale_pause_is_cleared_when_the_queue_is_empty(self):
        self.write_pause(True, epoch(T0))  # next_try already past: not active
        code, data = self.drain(now=T1)
        self.assertEqual(code, 0)
        self.assertFalse(data["paused"])
        self.assertFalse(self.pause_file()["paused"])

    def test_a_hand_pause_mirrored_while_waiting_for_the_lock_survives(self):
        # CodeRabbit on #1354 (12:39:45Z): the drain reads an expired pause,
        # then waits for the queue lock while an X reply hears a 402 and
        # the hand mirrors a fresh credit pause into work/x-pause.json; the
        # drain must not clear that fresh pause with paused: false, or a
        # later wake retries X during the SQLite pause.
        self.stage("notes/draft.md")
        self.write_pause(True, epoch(T0))  # next_try already past: not active
        real_locked = post_queue.locked

        @contextlib.contextmanager
        def locked_with_hand_pause(path):
            with real_locked(path):
                # The hand's 402 lands while the drain holds the queue lock.
                self.write_pause(True, epoch(T2), source="hand")
                yield

        with mock.patch.object(post_queue, "locked", locked_with_hand_pause):
            code, data = self.drain(now=T1)
        self.assertEqual(code, 0)
        self.assertTrue(data["paused"])
        self.assertEqual(data["sent"], 0)
        self.assertEqual(self.broker_calls(), [])
        stored = self.pause_file()
        self.assertTrue(stored["paused"])
        self.assertEqual(stored["next_try"], epoch(T2))
        self.assertEqual(stored["source"], "hand")

    def test_a_hand_pause_mirrored_during_a_send_survives(self):
        # Same race at the send's clear: a reply hears a 402 while the
        # drain's broker call is in flight, and the hand mirrors a fresh
        # pause; the drain must not clear it just because its own send
        # succeeded.
        self.stage("notes/draft.md")
        real_call_broker = post_queue.call_broker

        def call_broker_then_hand_pause(cli, text):
            kind, detail = real_call_broker(cli, text)
            self.write_pause(True, epoch(T2), source="hand")
            return kind, detail

        with mock.patch.object(post_queue, "call_broker", call_broker_then_hand_pause):
            code, data = self.drain(now=T1)
        self.assertEqual(code, 0)
        self.assertEqual(data["sent"], 1)
        # The run reports the pause it preserved, not paused: false.
        self.assertTrue(data["paused"])
        self.assertEqual(data["next_try"], epoch(T2))
        stored = self.pause_file()
        self.assertTrue(stored["paused"])
        self.assertEqual(stored["next_try"], epoch(T2))
        self.assertEqual(stored["source"], "hand")

    def test_a_stale_pause_is_cleared_before_a_gap_refusal(self):
        entry = self.stage("notes/draft.md")
        self.write_pause(True, epoch(T0))  # next_try already past: not active
        self.set_broker(refused_answer("gap"))
        code, data = self.drain(now=T1)
        self.assertEqual(code, 0)
        self.assertEqual(data["refused"], "gap")
        # The stale pause is cleared at the start of the run, and the gap
        # refusal writes a fresh queue-wide wait in its place.
        self.assertTrue(data["paused"])
        self.assertEqual(data["next_try"], epoch(T1) + 900)
        stored = self.pause_file()
        self.assertTrue(stored["paused"])
        self.assertEqual(stored["rule"], "gap")
        self.assertEqual(self.entry(entry["id"])["status"], "queued")

    def test_a_stale_pause_is_replaced_by_a_fresh_refusal(self):
        entry = self.stage("notes/draft.md")
        self.write_pause(True, epoch(T0))  # next_try already past: not active
        self.set_broker(refused_answer("x_paused", next_at=T2))
        code, data = self.drain(now=T1)
        self.assertEqual(code, 0)
        self.assertEqual(data["refused"], "x_paused")
        self.assertTrue(data["paused"])
        self.assertEqual(data["next_try"], epoch(T2))
        self.assertEqual(self.pause_file()["next_try"], epoch(T2))

    def test_a_pause_without_a_next_try_never_crashes_the_drain(self):
        self.stage("notes/draft.md")
        Path(self.pause).parent.mkdir(parents=True, exist_ok=True)
        Path(self.pause).write_text(json.dumps({"paused": True}), encoding="utf-8")
        code, data = self.drain(now=T1)
        self.assertEqual(code, 0)
        self.assertTrue(data["paused"])
        self.assertIsNone(data["next_try"])
        self.assertEqual(self.broker_calls(), [])

    def test_a_filed_studio_pitch_closes_the_entry_as_pitched(self):
        # The maintainer on #1354 (13:36:13Z): with the studio on,
        # tick._post_x files a post_x as a studio pitch and the broker
        # answers status ok with filed: studio_pitch. The drain used to
        # count that as failed, defer the entry and exit 1, forever: the
        # next run got studio_pitch_already_filed and did the same. A
        # filed pitch closes the entry — the words are with the studio
        # now, and the drain's job for it is done.
        for filed in ("studio_pitch", "studio_pitch_already_filed"):
            with self.subTest(filed=filed):
                entry = self.stage(f"notes/{filed}.md")
                self.set_broker({"status": "ok",
                                 "result": {"ok": True, "id": "1870000000000000000"},
                                 "filed": filed,
                                 "message": "filed as a pitch for the studio (STUDIO=1), not posted"})
                code, data = self.drain(now=T1)
                self.assertEqual(code, 0)
                self.assertEqual(data["sent"], 0)
                self.assertEqual(data["pitched"], 1)
                self.assertEqual(data["filed"], filed)
                stored = self.entry(entry["id"])
                self.assertEqual(stored["status"], "pitched")
                self.assertIsNone(stored["next_try"])
                self.assertEqual(stored["events"][-1]["result"], "pitched")
                self.assertEqual(stored["events"][-1]["reason"], filed)
                self.assertEqual(stored["refusals"], [])
                self.assertFalse(Path(self.pause).exists())

    def test_a_pitched_entry_is_never_offered_again(self):
        entry = self.stage("notes/draft.md")
        self.set_broker({"status": "ok",
                         "result": {"ok": True, "id": "1870000000000000000"},
                         "filed": "studio_pitch",
                         "message": "filed as a pitch for the studio (STUDIO=1), not posted"})
        code, data = self.drain(now=T1)
        self.assertEqual(code, 0)
        self.assertEqual(data["left"], 0)
        # The closed entry is never offered again: the next run makes no
        # do call, and the same ref can be staged afresh.
        before = len(self.broker_calls())
        self.set_broker(ok_answer())
        code, data = self.drain(now="2026-12-03T07:15:00Z")
        self.assertEqual(code, 0)
        self.assertEqual(len(self.broker_calls()), before)
        code, data = self.run_tool("add", "notes/draft.md", "0",
                                   "--now", "2026-12-03T07:15:00Z")
        self.assertEqual(code, 0)
        self.assertFalse(data["already_queued"])

    def test_a_rehearsed_post_stays_queued_and_exits_0(self):
        # The same loop for dry_run: a rehearsal sends nothing, so the
        # entry must stay queued for a live run — but it is not a
        # failure, so the run exits 0 instead of deferring the entry
        # and going red on every run.
        cases = [
            ("a rehearsed post",
             {"status": "ok", "result": {"dry_run": True, "ok": True}}),
            # The broker rehearses a studio pitch itself and answers at
            # the top level: status ok, dry_run, would_file, no result.
            ("a rehearsed pitch",
             {"status": "ok", "dry_run": True,
              "would_file": "studio_pitch",
              "message": "would be filed as a pitch for the studio (STUDIO=1), not posted"}),
        ]
        for i, (label, answer) in enumerate(cases):
            with self.subTest(label=label):
                # A fresh ref per case: the first case's entry is sent by
                # the live run at the end, and a queued entry blocks
                # re-adding the same ref.
                entry = self.stage(f"notes/rehearsed{i}.md")
                self.set_broker(answer)
                # A rehearsal touches neither the queue nor the pause file.
                pause_before = (Path(self.pause).read_bytes()
                                if Path(self.pause).exists() else None)
                code, data = self.drain(now=T1)
                self.assertEqual(code, 0)
                self.assertEqual(data["sent"], 0)
                self.assertTrue(data["rehearsed"])
                self.assertEqual(data["left"], 1)
                stored = self.entry(entry["id"])
                self.assertEqual(stored["status"], "queued")
                self.assertIsNone(stored["next_try"])
                self.assertEqual(stored["refusals"], [])
                pause_after = (Path(self.pause).read_bytes()
                               if Path(self.pause).exists() else None)
                self.assertEqual(pause_after, pause_before)
                # The next live run sends it: the rehearsal lost nothing.
                self.set_broker(ok_answer())
                code, data = self.drain(now="2026-12-03T07:15:00Z")
                self.assertEqual(code, 0)
                self.assertEqual(data["sent"], 1)
                self.assertEqual(self.entry(entry["id"])["status"], "sent")

    def test_a_broker_refusal_without_a_result_is_recorded_as_other(self):
        # CodeRabbit on #1354: with STUDIO=1 and no studio job enabled,
        # the broker refuses before any hand runs — status refused, a
        # reason, no result. The drain used to call that a failed do
        # call, defer the entry and exit 1, never recording the refusal.
        entry = self.stage("notes/draft.md")
        self.set_broker({"status": "refused",
                         "reason": "the studio is off: no studio job in the active cron is enabled"})
        code, data = self.drain(now=T1)
        self.assertEqual(code, 0)
        self.assertEqual(data["refused"], "other")
        stored = self.entry(entry["id"])
        self.assertEqual(stored["refusals"][-1]["reason"], "other")
        self.assertFalse(Path(self.pause).exists())
        # The `other` policy applies: three such refusals park the entry.
        for _ in range(2):
            code, data = self.drain(now=T1)
            self.assertEqual(code, 0)
        self.assertEqual(self.entry(entry["id"])["status"], "parked")

    def test_stats_counts_pitched_entries_and_events(self):
        entry = self.stage("notes/draft.md")
        self.set_broker({"status": "ok",
                         "result": {"ok": True, "id": "1870000000000000000"},
                         "filed": "studio_pitch",
                         "message": "filed as a pitch for the studio (STUDIO=1), not posted"})
        code, data = self.drain(now=T1)
        self.assertEqual(code, 0)
        self.assertEqual(data["pitched"], 1)
        code, data = self.run_tool("stats", "--now", T1)
        self.assertEqual(code, 0)
        self.assertEqual(data["pitched"], 1)
        self.assertEqual(data["sent"], 0)
        code, data = self.run_tool("stats", "--days", "7", "--now", T1)
        self.assertEqual(code, 0)
        self.assertEqual(data["pitched"], 1)
        self.assertEqual(data["posted"], 0)
        self.assertEqual(data["by_day"]["2026-12-03"]["pitched"], 1)

    def test_a_pause_published_while_waiting_for_the_lock_governs(self):
        # The first read sees no pause file at all; the hand mirrors a
        # credit pause while the drain waits for the queue lock. The
        # drain re-reads the pause inside the lock, so the fresh pause
        # governs — not only when the first record was expired.
        self.stage("notes/draft.md")
        self.assertFalse(Path(self.pause).exists())
        real_locked = post_queue.locked

        @contextlib.contextmanager
        def locked_with_hand_pause(path):
            with real_locked(path):
                self.write_pause(True, epoch(T2), source="hand")
                yield

        with mock.patch.object(post_queue, "locked", locked_with_hand_pause):
            code, data = self.drain(now=T1)
        self.assertEqual(code, 0)
        self.assertTrue(data["paused"])
        self.assertEqual(data["sent"], 0)
        self.assertEqual(self.broker_calls(), [])

    def test_a_valid_pause_replacing_a_corrupt_one_is_not_quarantined(self):
        # The drain's first read sees corruption, but the hand replaces
        # the file with a valid pause before the quarantine runs: only
        # a record still corrupt under the pause lock is set aside.
        self.stage("notes/draft.md")
        Path(self.pause).parent.mkdir(parents=True, exist_ok=True)
        Path(self.pause).write_text("{not json", encoding="utf-8")
        real_locked = post_queue.locked

        @contextlib.contextmanager
        def locked_with_valid_pause(path):
            with real_locked(path):
                self.write_pause(True, epoch(T2), source="hand")
                yield

        with mock.patch.object(post_queue, "locked", locked_with_valid_pause):
            code, data = self.drain(now=T1)
        self.assertEqual(code, 0)
        self.assertTrue(data["paused"])
        self.assertEqual(data["sent"], 0)
        self.assertFalse(Path(self.pause + ".bad").exists(),
                         "the valid replacement was not quarantined")
        self.assertEqual(self.broker_calls(), [])

    def test_credit_governs_until_its_deadline_then_the_gap_governs(self):
        # A record keeping both deadlines: the drain waits for the
        # credit deadline first (the probe is due then), and staged
        # posts stay held by the gap after credit recovers.
        self.stage("notes/draft.md")
        Path(self.pause).parent.mkdir(parents=True, exist_ok=True)
        Path(self.pause).write_text(json.dumps({
            "paused": True, "next_try": epoch(T1) + 900, "seen_at": epoch(T0),
            "rule": "x_paused", "source": "hand",
            "credit_until": epoch(T1) + 900, "gap_until": epoch(T2)}),
            encoding="utf-8")
        code, data = self.drain(now=T1)
        self.assertEqual(code, 0)
        self.assertEqual(data["skipped"], "x_paused")
        self.assertEqual(data["next_try"], epoch(T1) + 900)
        code, data = self.drain(now="2026-12-03T07:30:00Z")
        self.assertEqual(code, 0)
        self.assertEqual(data["skipped"], "gap")
        self.assertEqual(data["next_try"], epoch(T2))
        self.assertEqual(self.broker_calls(), [])
        code, data = self.drain(now=T2)
        self.assertEqual(code, 0)
        self.assertEqual(data["sent"], 1)

    def test_an_indefinite_gap_hold_outlives_the_credit_deadline(self):
        # A deadline-free gap hold standing beside a credit deadline:
        # credit governs until its deadline, then the hold governs
        # again — publishing the deadline did not end it, so the
        # staged post stays held after credit recovers.
        self.stage("notes/draft.md")
        Path(self.pause).parent.mkdir(parents=True, exist_ok=True)
        Path(self.pause).write_text(json.dumps({
            "paused": True, "next_try": epoch(T1) + 900, "seen_at": epoch(T0),
            "rule": "x_paused", "source": "hand",
            "credit_until": epoch(T1) + 900, "gap_until": None,
            "hold_rule": "gap"}),
            encoding="utf-8")
        code, data = self.drain(now=T1)
        self.assertEqual(code, 0)
        self.assertEqual(data["skipped"], "x_paused")
        self.assertEqual(data["sent"], 0)
        code, data = self.drain(now="2026-12-03T07:30:00Z")
        self.assertEqual(code, 0)
        self.assertEqual(data["skipped"], "gap",
                         "the credit deadline passed; the gap hold still governs")
        self.assertEqual(data["sent"], 0)
        self.assertEqual(self.broker_calls(), [])
        stored = json.loads(Path(self.pause).read_text(encoding="utf-8"))
        self.assertTrue(stored["paused"])
        self.assertEqual(stored["rule"], "gap")
        self.assertEqual(stored["hold_rule"], "gap")
        self.assertIsNone(stored["next_try"])
        self.assertIsNone(stored["credit_until"])

    def test_a_fifo_pause_file_is_unreadable_without_blocking(self):
        # A named pipe at the pause path: open() would wait for a
        # writer. The drain and pause-status treat it as corrupt,
        # without blocking, and pause-status says it could not be set
        # aside (only a regular file is moved).
        entry = self.stage("notes/draft.md")
        Path(self.pause).parent.mkdir(parents=True, exist_ok=True)
        os.mkfifo(self.pause)
        code, data = self.drain(now=T1)
        self.assertEqual(code, 2)
        self.assertEqual(data["sent"], 1)
        self.assertEqual(self.entry(entry["id"])["status"], "sent")
        Path(self.pause).unlink()
        os.mkfifo(self.pause)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code, _ = self.run_tool("pause-status", "--now", T1)
        self.assertEqual(code, 2)
        self.assertIn("could not be set aside", err.getvalue())
        self.assertNotIn("set aside as", err.getvalue())

    def test_pause_status_says_when_a_corrupt_pause_cannot_be_moved(self):
        Path(self.pause).mkdir(parents=True, exist_ok=True)  # a directory, not a file
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code, _ = self.run_tool("pause-status", "--now", T1)
        self.assertEqual(code, 2)
        self.assertIn("could not be set aside", err.getvalue())
        self.assertNotIn("set aside as", err.getvalue())
        self.assertFalse(Path(self.pause + ".bad").exists())

    def test_a_fifo_draft_is_deferred_not_blocked_on(self):
        # A staged ref naming a named pipe: reading it would wait for a
        # writer while the drain holds the queue lock. It is refused
        # as an unreadable draft and deferred like a missing one.
        fifo = self.home / "notes" / "pipe.md"
        fifo.parent.mkdir(parents=True, exist_ok=True)
        os.mkfifo(fifo)
        code, data = self.run_tool("add", "notes/pipe.md", "0", "--now", T0)
        self.assertEqual(code, 0)
        entry = data["entry"]
        code, _ = self.drain(now=T1)
        self.assertEqual(code, 1)
        self.assertEqual(self.broker_calls(), [])
        stored = self.entry(entry["id"])
        self.assertEqual(stored["status"], "queued")
        self.assertEqual(stored["next_try"], "2026-12-03T07:15:00Z")

    def test_pause_status_prints_the_file(self):
        code, data = self.run_tool("pause-status", "--now", T1)
        self.assertEqual(code, 0)
        self.assertEqual(data, {"paused": False, "next_try": None, "seen_at": epoch(T1),
                                "rule": None, "source": None,
                                "credit_until": None, "gap_until": None,
                                "hold_rule": None})
        self.write_pause(True, epoch(T2), source="interval")
        code, data = self.run_tool("pause-status", "--now", T1)
        self.assertEqual(code, 0)
        self.assertTrue(data["paused"])
        self.assertEqual(data["next_try"], epoch(T2))
        Path(self.pause).write_text("{broken", encoding="utf-8")
        code, _ = self.run_tool("pause-status", "--now", T1)
        self.assertEqual(code, 2)
        self.assertTrue(Path(self.pause + ".bad").exists())


if __name__ == "__main__":
    unittest.main()
