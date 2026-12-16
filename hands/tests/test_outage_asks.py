"""home/tools/outage-asks: one issue per dead channel, naming the
person's fix. Every pulse fixture here is invented; a fake broker
CLI stands in for $TEENY_CLI and records every gh call."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
TOOL = REPO / "home" / "tools" / "outage-asks" / "run.py"
NOW = "2026-12-16T12:00:00Z"

FAKE_CLI = '''#!/usr/bin/env python3
import json, os, sys, time
from pathlib import Path
mode = os.environ.get("FAKE_PULSE_MODE", "ok")
if sys.argv[1] == "pulse":
    if mode == "exit1":
        sys.exit(1)
    if mode == "garbage":
        print("not json"); sys.exit(0)
    if mode == "slow":
        time.sleep(5); print("{}"); sys.exit(0)
    print(Path(os.environ["FAKE_PULSE"]).read_text()); sys.exit(0)
if sys.argv[1] == "gh":
    verb, body = sys.argv[2], json.loads(sys.argv[3])
    with open(os.environ["FAKE_GH_LOG"], "a") as fh:
        fh.write(json.dumps({"verb": verb, "body": body}) + "\\n")
    if verb == "issues":
        if os.environ.get("FAKE_SEARCH") == "fail":
            print(json.dumps({"status": "error"})); sys.exit(0)
        issues = json.loads(Path(os.environ["FAKE_ISSUES"]).read_text())
        print(json.dumps({"status": "ok", "result": {"issues": issues, "complete": True, "raw": len(issues)}}))
        sys.exit(0)
    if verb == "open-issue":
        if os.environ.get("FAKE_OPEN") == "refuse":
            print(json.dumps({"status": "error", "refused": "daily cap"})); sys.exit(0)
        print(json.dumps({"status": "ok", "result": {"number": 4242}})); sys.exit(0)
print(json.dumps({"status": "error"}))
'''


def pulse(*, x=None, receipts=None, moltbook=None, followers=None, failing=None, nothing=None):
    outcomes = {}
    if x is not None:
        outcomes["x"] = x
    if moltbook is not None:
        outcomes["moltbook"] = moltbook
    if followers is not None:
        outcomes["followers"] = followers
    if failing is not None:
        outcomes["failing"] = failing
    if nothing:
        outcomes["nothing_recorded"] = nothing
    out = {"status": "ok", "outcomes": outcomes, "jobs": []}
    if receipts is not None:
        out["jobs"] = [receipts]
    return out


def x_section(newest_day, made=1):
    rows = [{"at": newest_day, "text": "invented"}] if newest_day else []
    return {"posts": {"made": made, "drew_people": made, "drew_nobody": 0,
                      "best": rows, "drew_nobody_examples": []},
            "replies": {"made": 0, "answered_back": 0, "no_answer": 0,
                        "answered_back_examples": [], "no_answer_examples": []}}


def x_down_pulse():
    # Last X landing 2026-12-14 (over 30 hours before NOW), 402 standing.
    return pulse(x=x_section("2026-12-14"),
                 failing=[{"job": "teeny.tick", "failed_runs": 3,
                           "last_error": "refused: x_paused (402)"}],
                 receipts={"job": "receipts", "last": "ok", "last_at": "2026-12-16T11:00:00Z",
                           "runs": 2, "failed": 0},
                 moltbook={"posts": [{"at": "2026-12-16", "status": "posted", "score": 3, "comments": 1}],
                           "comments": {"made": 1, "drew_a_reply": 0, "upvoted_only": 1,
                                        "by_status": {"posted": 1}}})


def all_up_pulse():
    return pulse(x=x_section("2026-12-16"),
                 receipts={"job": "receipts", "last": "ok", "last_at": "2026-12-16T11:00:00Z",
                           "runs": 2, "failed": 0},
                 moltbook={"posts": [{"at": "2026-12-16", "status": "posted", "score": 3, "comments": 1}],
                           "comments": {"made": 1, "drew_a_reply": 0, "upvoted_only": 1,
                                        "by_status": {"posted": 1}}})


BANNED_IN_BODY = ("sk-", "api_key", "api-key", "balance", "wallet", "seed", "password",
                  "token=", "config value", "X_API", "TINY", "$")


class OutageAsksTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.state_dir = self.home / "box" / "outage-asks"
        self.work = self.home / "work" / "outage-asks.json"
        self.cli = self.home / "teeny"
        self.cli.write_text(FAKE_CLI)
        self.cli.chmod(0o755)
        self.pulse_file = self.home / "pulse.json"
        self.issues_file = self.home / "issues.json"
        self.issues_file.write_text("[]")
        self.gh_log = self.home / "gh.jsonl"
        self.env = {**os.environ, "TEENY_CLI": str(self.cli),
                    "OUTAGE_ASKS_DIR": str(self.state_dir),
                    "OUTAGE_ASKS_WORK_FILE": str(self.work),
                    "OUTAGE_ASKS_NOW": NOW,
                    "FAKE_PULSE": str(self.pulse_file),
                    "FAKE_ISSUES": str(self.issues_file),
                    "FAKE_GH_LOG": str(self.gh_log)}

    def run_tool(self, fixture, *args, **env):
        self.pulse_file.write_text(json.dumps(fixture))
        proc = subprocess.run([sys.executable, "-I", str(TOOL), *args],
                              capture_output=True, text=True, timeout=60,
                              env={**self.env, **env})
        lines = proc.stdout.splitlines()
        self.assertEqual(len(lines), 1, proc.stdout + proc.stderr)
        return proc.returncode, json.loads(lines[0]), proc.stderr

    def gh_calls(self, verb=None):
        if not self.gh_log.exists():
            return []
        calls = [json.loads(line) for line in self.gh_log.read_text().splitlines()]
        return [c for c in calls if verb is None or c["verb"] == verb]

    def state(self):
        return json.loads((self.state_dir / "state.json").read_text())

    def assert_body_private(self, body):
        for banned in BANNED_IN_BODY:
            self.assertNotIn(banned, body)
        self.assertNotIn("secrets/", body)

    def test_x_down_opens_exactly_one_ask_with_the_fixed_title(self):
        code, out, _ = self.run_tool(x_down_pulse())
        self.assertEqual(code, 0)
        self.assertEqual(out["lanes"]["x"]["status"], "down")
        self.assertEqual(out["opened"], [4242])
        opens = self.gh_calls("open-issue")
        self.assertEqual(len(opens), 1)
        self.assertTrue(opens[0]["body"]["title"].startswith("Needs a person: top up the X API credits"))
        self.assertIn("x_paused", opens[0]["body"]["body"])
        self.assertIn("I will stop asking once this lane recovers.", opens[0]["body"]["body"])
        self.assert_body_private(opens[0]["body"]["body"])

    def test_running_twice_on_the_same_down_fixture_opens_once(self):
        self.run_tool(x_down_pulse())
        code, out, _ = self.run_tool(x_down_pulse())
        self.assertEqual(code, 0)
        self.assertEqual(out["opened"], [])
        self.assertEqual(len(self.gh_calls("open-issue")), 1)
        self.assertEqual(out["lanes"]["x"]["issue"], 4242)

    def test_x_silence_without_a_refusal_is_up(self):
        fixture = pulse(x=x_section("2026-12-14"), failing=[],
                        receipts={"job": "receipts", "last": "ok",
                                  "last_at": "2026-12-16T11:00:00Z", "runs": 1, "failed": 0},
                        moltbook={"posts": [{"at": "2026-12-16", "status": "posted",
                                             "score": 1, "comments": 0}],
                                  "comments": {"made": 0, "by_status": {}}})
        code, out, _ = self.run_tool(fixture)
        self.assertEqual(code, 0)
        self.assertEqual(out["lanes"]["x"]["status"], "up")
        self.assertEqual(self.gh_calls("open-issue"), [])

    def test_receipts_down_opens_the_ask_naming_1046(self):
        fixture = pulse(x=x_section("2026-12-16"),
                        receipts={"job": "receipts", "last": "error",
                                  "last_at": "2026-12-16T10:00:00Z", "runs": 3, "failed": 3,
                                  "last_failures": [{"at": "2026-12-16T10:00:00Z"},
                                                    {"at": "2026-12-16T08:00:00Z"},
                                                    {"at": "2026-12-16T06:00:00Z"}]},
                        moltbook={"posts": [{"at": "2026-12-16", "status": "posted",
                                             "score": 1, "comments": 0}],
                                  "comments": {"made": 0, "by_status": {}}})
        code, out, _ = self.run_tool(fixture)
        self.assertEqual(code, 0)
        self.assertEqual(out["lanes"]["receipts"]["status"], "down")
        opens = self.gh_calls("open-issue")
        self.assertEqual(len(opens), 1)
        self.assertIn("#1046", opens[0]["body"]["body"])
        self.assert_body_private(opens[0]["body"]["body"])

    def test_moltbook_lock_opens_unlock_and_quiet_lane_is_up(self):
        locked = pulse(x=x_section("2026-12-16"),
                       receipts={"job": "receipts", "last": "ok",
                                 "last_at": "2026-12-16T11:00:00Z", "runs": 1, "failed": 0},
                       moltbook={"posts": [{"at": "2026-12-15", "status": "verification_failed",
                                            "score": None, "comments": None}],
                                 "comments": {"made": 1, "drew_a_reply": 0, "upvoted_only": 0,
                                              "by_status": {"verification_failed": 1}}},
                       followers={"moltbook.karma": {"from": 10, "to": 14}})
        code, out, _ = self.run_tool(locked)
        self.assertEqual(code, 0)
        self.assertEqual(out["lanes"]["moltbook"]["status"], "down")
        opens = self.gh_calls("open-issue")
        self.assertEqual(opens[0]["body"]["title"], "Needs a person: run hands/moltbook unlock")
        self.assert_body_private(opens[0]["body"]["body"])

        quiet = pulse(x=x_section("2026-12-16"),
                      receipts={"job": "receipts", "last": "ok",
                                "last_at": "2026-12-16T11:00:00Z", "runs": 1, "failed": 0},
                      nothing=["moltbook"])
        code, out, _ = self.run_tool(quiet)
        self.assertEqual(code, 0)
        # First quiet run after the ask: one clean run is not recovery yet.
        self.assertEqual(out["lanes"]["moltbook"]["status"], "down")
        code, out, _ = self.run_tool(quiet)
        self.assertEqual(code, 0)
        self.assertEqual(out["lanes"]["moltbook"]["status"], "up")
        self.assertEqual(len(self.gh_calls("open-issue")), 1)

    def test_dry_run_prints_json_and_writes_nothing(self):
        code, out, _ = self.run_tool(x_down_pulse(), "--dry-run")
        self.assertEqual(code, 0)
        self.assertEqual(out["lanes"]["x"]["status"], "down")
        self.assertEqual(self.gh_calls("open-issue"), [])
        self.assertFalse((self.state_dir / "state.json").exists())
        self.assertFalse(self.work.exists())

    def test_pulse_failure_modes_exit_1_and_open_nothing(self):
        for mode, extra in (("exit1", {}), ("garbage", {}),
                            ("slow", {"OUTAGE_ASKS_PULSE_TIMEOUT": "0.2"})):
            code, out, _ = self.run_tool(x_down_pulse(), FAKE_PULSE_MODE=mode, **extra)
            self.assertEqual(code, 1, mode)
            self.assertTrue(all(lane["status"] == "unknown" for lane in out["lanes"].values()))
        self.assertEqual(self.gh_calls("open-issue"), [])
        self.assertFalse((self.state_dir / "state.json").exists())

    def test_missing_pulse_field_is_unknown_and_opens_nothing(self):
        fixture = pulse(x=x_section("2026-12-14"))  # no jobs row, no refusal fields
        fixture.pop("jobs")
        code, out, _ = self.run_tool(fixture)
        self.assertEqual(code, 0)
        self.assertEqual(out["lanes"]["receipts"]["status"], "unknown")
        self.assertIn("jobs", out["lanes"]["receipts"]["evidence"])
        self.assertEqual(out["lanes"]["x"]["status"], "unknown")
        self.assertEqual(self.gh_calls("open-issue"), [])

    def test_refused_opens_count_attempts_and_stop_at_three(self):
        for _ in range(4):
            code, out, _ = self.run_tool(x_down_pulse(), FAKE_OPEN="refuse")
            self.assertEqual(code, 0)
        self.assertEqual(len(self.gh_calls("open-issue")), 3)
        self.assertEqual(out["lanes"]["x"]["attempts"], 3)
        self.assertEqual(self.state()["lanes"]["x"]["phase"], "ask_failed")

    def test_corrupt_state_is_renamed_and_the_open_ask_is_adopted(self):
        self.state_dir.mkdir(parents=True)
        (self.state_dir / "state.json").write_text("{corrupt")
        self.issues_file.write_text(json.dumps(
            [{"number": 777, "title": "Needs a person: top up the X API credits (X silent since 2026-12-14)",
              "created_at": "2026-12-15T00:00:00Z"}]))
        code, out, _ = self.run_tool(x_down_pulse())
        self.assertEqual(code, 0)
        self.assertEqual(out["lanes"]["x"]["issue"], 777)
        self.assertEqual(self.gh_calls("open-issue"), [])
        self.assertTrue(list(self.state_dir.glob("state.json.bad-*")))

    def test_failed_search_opens_nothing(self):
        code, out, _ = self.run_tool(x_down_pulse(), FAKE_SEARCH="fail")
        self.assertEqual(code, 0)
        self.assertEqual(out["lanes"]["x"]["status"], "down")
        self.assertIsNone(out["lanes"]["x"]["issue"])
        self.assertEqual(self.gh_calls("open-issue"), [])
        self.assertTrue(any("search" in e for e in out["errors"]))

    def test_second_run_while_locked_exits_3(self):
        holder = subprocess.Popen(
            [sys.executable, "-c",
             "import fcntl,sys,time; f=open(sys.argv[1],'w'); fcntl.flock(f,fcntl.LOCK_EX); "
             "print('held',flush=True); time.sleep(10)", str(self.state_dir / "lock")],
            stdout=subprocess.PIPE, text=True, env=self.env)
        self.addCleanup(holder.kill)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        holder.stdout.readline()
        code, out, _ = self.run_tool(x_down_pulse())
        self.assertEqual(code, 3)
        self.assertEqual(self.gh_calls("open-issue"), [])

    def test_flap_needs_two_clean_runs_and_a_new_outage_asks_again(self):
        self.run_tool(x_down_pulse())
        code, out, _ = self.run_tool(all_up_pulse())
        self.assertEqual(out["lanes"]["x"]["status"], "down")  # one clean run is not recovery
        self.assertEqual(out["lanes"]["x"]["issue"], 4242)
        code, out, _ = self.run_tool(all_up_pulse())
        self.assertEqual(out["lanes"]["x"]["status"], "up")
        self.assertIsNone(out["lanes"]["x"]["issue"])
        self.assertEqual(self.state()["lanes"]["x"]["recovered_at"], NOW)
        code, out, _ = self.run_tool(x_down_pulse())
        self.assertEqual(out["opened"], [4242])
        self.assertEqual(len(self.gh_calls("open-issue")), 2)

    def test_writes_stay_in_the_tool_folder_and_the_work_copy(self):
        self.run_tool(x_down_pulse())
        written = {str(p.relative_to(self.home)) for p in self.home.rglob("*") if p.is_file()}
        allowed = {"teeny", "pulse.json", "issues.json", "gh.jsonl",
                   "box/outage-asks/state.json", "box/outage-asks/lock",
                   "work/outage-asks.json"}
        self.assertLessEqual(written, allowed)


if __name__ == "__main__":
    unittest.main()
