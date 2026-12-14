"""home/tools/x-silence: one issue when nothing lands on X for 6 hours (#1961).

Each test runs the tool as the box would, with a fake `$TEENY_CLI` whose
`pulse` answers what the test puts in a file and whose `gh` verbs record
what the tool asked for. Time is pinned with X_SILENCE_NOW.
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
TOOL = REPO / "home" / "tools" / "x-silence" / "run.py"

FAKE_CLI = """#!/bin/sh
if [ "$1" = pulse ]; then
  if [ -f "$FAKE_DIR/sleep" ]; then sleep "$(cat "$FAKE_DIR/sleep")"; fi
  cat "$FAKE_DIR/pulse.json"
  exit 0
fi
if [ "$1" = gh ]; then
  echo "$2 $3" >> "$FAKE_DIR/gh-calls.log"
  if [ -f "$FAKE_DIR/gh-fail" ]; then echo '{"status": "error"}'; exit 0; fi
  if [ "$2" = open-issue ]; then echo '{"status": "ok", "number": 4242}'; exit 0; fi
  echo '{"status": "ok"}'
  exit 0
fi
exit 9
"""


def pulse_with(posts=0, replies=0, day=None):
    section = {"posts": {"made": posts, "drew_people": 0, "drew_replies": 0, "drew_nobody": 0,
                         "best": [], "drew_nobody_examples": []},
               "replies": {"made": replies, "answered_back": 0, "no_answer": 0,
                           "answered_back_examples": [], "no_answer_examples": []}}
    if day is not None:
        section["posts"]["drew_nobody_examples"] = [{"at": day, "text": "x", "replies": 0, "people": 0}]
    return {"status": "ok", "outcomes": {"x": section}}


class XSilenceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        cli = self.dir / "bin" / "teeny"
        cli.parent.mkdir()
        cli.write_text(FAKE_CLI)
        cli.chmod(0o755)
        self.cli = cli
        self.own = self.dir / "tool"
        self.own.mkdir()
        self.work = self.dir / "work" / "x-silence.json"

    def tearDown(self):
        self.tmp.cleanup()

    def env(self, now, **extra):
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "TEENY_CLI": str(self.cli),
               "FAKE_DIR": str(self.dir), "X_SILENCE_DIR": str(self.own),
               "X_SILENCE_WORK_FILE": str(self.work), "X_SILENCE_NOW": now}
        env.update(extra)
        return env

    def pulse(self, answer):
        (self.dir / "pulse.json").write_text(answer if isinstance(answer, str) else json.dumps(answer))

    def run_tool(self, now, *argv, **extra):
        proc = subprocess.run([sys.executable, "-I", str(TOOL), *(argv or ("check",))],
                              capture_output=True, text=True, env=self.env(now, **extra), timeout=60)
        out = json.loads(proc.stdout) if proc.stdout.strip() else None
        return proc.returncode, out, proc.stderr

    def gh_calls(self):
        log = self.dir / "gh-calls.log"
        return log.read_text().splitlines() if log.exists() else []

    def alarms(self):
        return json.loads((self.own / "alarms.json").read_text())

    def test_seven_hours_silent_opens_exactly_one_issue(self):
        self.pulse(pulse_with(posts=3, day="2026-12-13"))
        code, out, _ = self.run_tool("2026-12-14T07:00:00Z")
        self.assertEqual(code, 0, out)
        self.assertTrue(out["silent"])
        self.assertEqual(out["last_landed_at"], "2026-12-13T23:59:59Z")
        self.assertEqual(out["silence_id"], "2026-12-13T23:59:59Z")
        self.assertEqual(out["issue"], 4242)
        calls = self.gh_calls()
        self.assertEqual(len(calls), 1)
        self.assertIn("open-issue", calls[0])
        self.assertIn("X silent since 2026-12-13T23:59:59Z", calls[0])
        code, out, _ = self.run_tool("2026-12-14T07:30:00Z")
        self.assertEqual(code, 0, out)
        self.assertEqual(out["issue"], 4242)
        self.assertEqual(len(self.gh_calls()), 1, "a second run opens none")

    def test_a_landed_post_closes_the_issue_with_its_length(self):
        self.pulse(pulse_with(posts=3, day="2026-12-13"))
        self.run_tool("2026-12-14T07:00:00Z")
        self.pulse(pulse_with(posts=4, day="2026-12-14"))
        code, out, _ = self.run_tool("2026-12-14T09:00:00Z")
        self.assertEqual(code, 0, out)
        self.assertFalse(out["silent"])
        self.assertIsNone(out["issue"])
        calls = self.gh_calls()
        self.assertEqual(len(calls), 2)
        self.assertIn("close-issue", calls[1])
        self.assertIn("9.0 hours", calls[1])
        self.assertEqual(self.alarms()["silences"]["2026-12-13T23:59:59Z"]["state"], "closed")

    def test_five_hours_silent_writes_false_and_calls_nothing(self):
        self.pulse(pulse_with(posts=1, day="2026-12-14"))
        self.run_tool("2026-12-14T01:00:00Z")
        code, out, _ = self.run_tool("2026-12-14T05:00:00Z")
        self.assertEqual(code, 0, out)
        self.assertFalse(out["silent"])
        self.assertEqual(out["silent_hours"], 4.0)
        self.assertEqual(self.gh_calls(), [])

    def test_pulse_failure_exits_2_and_keeps_the_last_landing(self):
        self.pulse(pulse_with(posts=1, day="2026-12-14"))
        self.run_tool("2026-12-14T01:00:00Z")
        self.pulse("not json")
        code, out, _ = self.run_tool("2026-12-14T02:00:00Z")
        self.assertEqual(code, 2)
        self.assertIsNone(out["silent"])
        self.assertEqual(out["last_landed_at"], "2026-12-14T01:00:00Z")
        self.assertEqual(self.gh_calls(), [])

    def test_pulse_timeout_exits_2(self):
        self.pulse(pulse_with(posts=1, day="2026-12-14"))
        (self.dir / "sleep").write_text("3")
        code, out, _ = self.run_tool("2026-12-14T01:00:00Z", X_SILENCE_PULSE_TIMEOUT="1")
        self.assertEqual(code, 2)
        self.assertIsNone(out["silent"])

    def test_no_landed_posts_and_no_history_never_alarms(self):
        self.pulse({"status": "ok", "outcomes": {"nothing_recorded": ["x"]}})
        code, out, _ = self.run_tool("2026-12-14T07:00:00Z")
        self.assertEqual(code, 2)
        self.assertIsNone(out["silent"])
        self.assertIsNone(out["last_landed_at"])
        self.assertEqual(self.gh_calls(), [])

    def test_no_landed_in_window_runs_from_the_known_landing(self):
        self.pulse(pulse_with(posts=1, day="2026-12-14"))
        self.run_tool("2026-12-14T01:00:00Z")
        self.pulse({"status": "ok", "outcomes": {"nothing_recorded": ["x"]}})
        code, out, _ = self.run_tool("2026-12-14T08:00:00Z")
        self.assertEqual(code, 0, out)
        self.assertTrue(out["silent"])
        self.assertEqual(out["silence_id"], "2026-12-14T01:00:00Z")
        self.assertEqual(out["issue"], 4242)

    def test_a_refused_open_stays_pending_and_retries(self):
        (self.dir / "gh-fail").write_text("1")
        self.pulse(pulse_with(posts=3, day="2026-12-13"))
        code, out, _ = self.run_tool("2026-12-14T07:00:00Z")
        self.assertEqual(code, 0, out)
        self.assertTrue(out["silent"])
        self.assertIsNone(out["issue"])
        self.assertEqual(self.alarms()["silences"][out["silence_id"]]["state"], "alarm_pending")
        (self.dir / "gh-fail").unlink()
        code, out, _ = self.run_tool("2026-12-14T07:30:00Z")
        self.assertEqual(code, 0, out)
        self.assertEqual(out["issue"], 4242)
        opens = [c for c in self.gh_calls() if "open-issue" in c]
        self.assertEqual(len(opens), 2)

    def test_corrupt_alarms_rebuilds_and_opens_nothing(self):
        (self.own / "alarms.json").write_text("{torn")
        self.pulse(pulse_with(posts=3, day="2026-12-13"))
        code, out, stderr = self.run_tool("2026-12-14T07:00:00Z")
        self.assertEqual(code, 0, out)
        self.assertTrue(out["silent"])
        self.assertIsNone(out["issue"])
        self.assertIn("corrupt", stderr)
        self.assertEqual(self.gh_calls(), [])
        self.assertEqual(self.alarms()["silences"][out["silence_id"]]["state"], "alarm_pending")

    def test_an_unwritable_work_file_exits_2(self):
        self.pulse(pulse_with(posts=1, day="2026-12-14"))
        blocker = self.dir / "blocker"
        blocker.write_text("a file where the work folder should be")
        code, _, _ = self.run_tool("2026-12-14T01:00:00Z",
                                   X_SILENCE_WORK_FILE=str(blocker / "x-silence.json"))
        self.assertEqual(code, 2)

    def test_a_fresh_lock_makes_the_second_run_write_nothing(self):
        self.pulse(pulse_with(posts=1, day="2026-12-14"))
        self.run_tool("2026-12-14T01:00:00Z")
        before = self.work.read_text()
        (self.own / ".x-silence.lock").write_text("held\n")
        import datetime as dt
        stamp = dt.datetime(2026, 12, 14, 1, 0, tzinfo=dt.timezone.utc).timestamp()
        os.utime(self.own / ".x-silence.lock", (stamp, stamp))
        code, out, _ = self.run_tool("2026-12-14T01:05:00Z")
        self.assertEqual(code, 0)
        self.assertEqual(self.work.read_text(), before)
        self.assertEqual(out["checked_at"], "2026-12-14T01:00:00Z")

    def write_probes(self, *lines):
        path = self.dir / "work" / "x-probes.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(line + "\n" for line in lines))

    def test_a_recorded_probe_counts_and_is_not_missing(self):
        self.pulse(pulse_with(posts=3, day="2026-12-13"))
        self.run_tool("2026-12-14T07:00:00Z")
        self.write_probes('{"silence_id": "2026-12-13T23:59:59Z", "at": "2026-12-14T08:00:00Z", '
                          '"answer": "paused", "next_try": "2026-12-14T08:15:00Z"}')
        code, out, _ = self.run_tool("2026-12-14T10:30:00Z")
        self.assertEqual(code, 0, out)
        self.assertEqual(out["probes"], 1)
        self.assertFalse(out["probe_missing"])

    def test_an_issue_three_hours_old_with_no_probe_is_missing(self):
        self.pulse(pulse_with(posts=3, day="2026-12-13"))
        self.run_tool("2026-12-14T07:00:00Z")
        code, out, _ = self.run_tool("2026-12-14T10:00:00Z")
        self.assertEqual(code, 0, out)
        self.assertEqual(out["probes"], 0)
        self.assertTrue(out["probe_missing"])

    def test_a_missing_probes_file_is_zero_not_an_error(self):
        self.pulse(pulse_with(posts=3, day="2026-12-13"))
        code, out, _ = self.run_tool("2026-12-14T07:00:00Z")
        self.assertEqual(code, 0, out)
        self.assertEqual(out["probes"], 0)
        self.assertFalse(out["probe_missing"], "the issue is minutes old")

    def test_a_malformed_probe_line_is_skipped_and_counted_on_stderr(self):
        self.pulse(pulse_with(posts=3, day="2026-12-13"))
        self.run_tool("2026-12-14T07:00:00Z")
        self.write_probes("{torn",
                          '{"silence_id": "2026-12-13T23:59:59Z", "at": "2026-12-14T08:00:00Z", '
                          '"answer": "error", "next_try": null}')
        code, out, stderr = self.run_tool("2026-12-14T10:30:00Z")
        self.assertEqual(code, 0, out)
        self.assertEqual(out["probes"], 1)
        self.assertFalse(out["probe_missing"])
        self.assertIn("malformed", stderr)

    def test_a_silence_that_ended_owes_no_probe(self):
        self.pulse(pulse_with(posts=3, day="2026-12-13"))
        self.run_tool("2026-12-14T07:00:00Z")
        self.pulse(pulse_with(posts=4, day="2026-12-14"))
        code, out, _ = self.run_tool("2026-12-14T12:00:00Z")
        self.assertEqual(code, 0, out)
        self.assertFalse(out["silent"])
        self.assertFalse(out["probe_missing"])

    def test_the_playbook_and_the_mind_line_are_in_place(self):
        playbook = (REPO / "brain" / "playbooks" / "x-silent.md").read_text()
        self.assertIn("one probe per silence", playbook)
        for answer in ("landed", "paused", "402", "refused", "error", "nothing_staged"):
            self.assertIn(answer, playbook)
        mind = (REPO / "brain" / "agents" / "mind.md").read_text()
        self.assertIn("When `work/x-silence.json` says `silent: true` and its `silence_id` has no line "
                      "in `work/x-probes.jsonl`, follow `x-silent` once; while that silence is open, "
                      "arm no X retry and send nothing else to X.", mind)

    def test_usage_exits_1(self):
        code, _, stderr = self.run_tool("2026-12-14T01:00:00Z", "bogus")
        self.assertEqual(code, 1)
        self.assertIn("usage", stderr)


if __name__ == "__main__":
    unittest.main()
