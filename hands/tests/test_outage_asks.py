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
import json, os, re, sys, time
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
    verb = sys.argv[2]
    # The tool sends its JSON on stdin ("-"), never
    # argv: record the argv so a test can prove no
    # credential rode in the process list.
    body = json.loads(sys.stdin.read() if sys.argv[3] == "-" else sys.argv[3])
    entry = {"verb": verb, "body": body, "argv": sys.argv[1:]}
    raw_fd = os.environ.get("TEENY_BROKER_PIDFD")
    try:
        os.fstat(int(raw_fd))
        entry["pidfd_open"] = True
    except Exception:
        entry["pidfd_open"] = False
    if verb in ("open-issue", "close-issue"):
        # What the state file held at the moment GitHub was asked:
        # the write-ahead checkpoint must already be durable here.
        state_path = Path(os.environ["OUTAGE_ASKS_DIR"]) / "state.json"
        entry["state_at_open"] = json.loads(state_path.read_text()) if state_path.exists() else None
        entry["state_at_close"] = entry["state_at_open"]
        recovery_path = Path(os.environ["OUTAGE_ASKS_DIR"]) / "recovery.json"
        entry["recovery_at_close"] = json.loads(recovery_path.read_text()) if recovery_path.exists() else None
        work_path = Path(os.environ.get("OUTAGE_ASKS_WORK_FILE", ""))
        entry["work_at_close"] = json.loads(work_path.read_text()) if work_path.exists() else None
    with open(os.environ["FAKE_GH_LOG"], "a") as fh:
        fh.write(json.dumps(entry) + "\\n")
    if verb == "whoami":
        if os.environ.get("FAKE_WHOAMI") == "foreign":
            print(json.dumps({"status": "ok", "result": {"login": "other-owner",
                                                         "expected": "other-owner", "matches": True}}))
        elif os.environ.get("FAKE_WHOAMI") == "mismatch":
            print(json.dumps({"status": "ok", "result": {"login": "someone-else",
                                                         "expected": "tiny-terminal", "matches": False}}))
        else:
            print(json.dumps({"status": "ok", "result": {"login": "tiny-terminal",
                                                         "expected": "tiny-terminal", "matches": True}}))
        sys.exit(0)
    if verb == "issues":
        if os.environ.get("FAKE_SEARCH") == "fail":
            print(json.dumps({"status": "error"})); sys.exit(0)
        if os.environ.get("FAKE_SEARCH") == "fail_after_open":
            # The pre-create listing works; the post-create
            # duplicate check cannot read the listing.
            log = Path(os.environ["FAKE_GH_LOG"])
            if log.exists() and '"open-issue"' in log.read_text():
                print(json.dumps({"status": "error"})); sys.exit(0)
        issues_path = Path(os.environ["FAKE_ISSUES"])
        first_path = os.environ.get("FAKE_ISSUES_FIRST")
        if first_path:
            log_text = Path(os.environ["FAKE_GH_LOG"]).read_text()
            if log_text.count('"verb": "issues"') <= 1:
                issues_path = Path(first_path)
        issues = json.loads(issues_path.read_text())
        if body.get("creator"):
            issues = [i for i in issues if str(i.get("user", "")).lower() == body["creator"].lower()]
        if body.get("compact"):
            issues = [{k: i.get(k) for k in ("number", "title", "user", "created_at")} for i in issues]
        answer = {"status": "ok", "result": {"issues": issues}}
        if os.environ.get("FAKE_OMITTED"):
            answer["omitted"] = 2
        print(json.dumps(answer))
        sys.exit(0)
    if verb == "create-outcome":
        outcome = os.environ.get("FAKE_CREATE_OUTCOME", "not_sent")
        if outcome == "garbage":
            print("not json"); sys.exit(0)
        if outcome == "error":
            print(json.dumps({"status": "error"})); sys.exit(0)
        print(json.dumps({"status": "ok", "result": {"repo": body["repo"], "outcome": outcome}})); sys.exit(0)
    if verb == "open-issue":
        # The write-ahead checkpoint is already on disk
        # when the CLI starts: record what it saved, so a
        # test can prove the charged attempt carried its
        # unanswered outcome from the checkpoint itself.
        saved = json.loads((Path(os.environ["OUTAGE_ASKS_DIR"]) / "state.json").read_text())
        lane_saved = saved["lanes"]["x"]
        with open(os.environ["FAKE_GH_LOG"], "a") as fh:
            fh.write(json.dumps({"verb": "checkpoint-probe",
                                 "pending_outcome": lane_saved.get("pending_outcome"),
                                 "pending_nonce": lane_saved.get("pending_nonce")}) + "\\n")
        if os.environ.get("FAKE_OPEN") == "refuse":
            # The broker's definitive refusal: answered before
            # any GitHub write, so no create landed.
            print(json.dumps({"status": "refused", "reason": "daily cap"})); sys.exit(0)
        if os.environ.get("FAKE_OPEN") == "dryrun":
            print(json.dumps({"status": "ok", "result": {"dry_run": True,
                                                         "would_open_issue": body["repo"]}}))
            sys.exit(0)
        issues = json.loads(Path(os.environ["FAKE_ISSUES"]).read_text())
        number = max([i.get("number", 4241) for i in issues] + [4241]) + 1
        if os.environ.get("FAKE_OPEN") in ("race", "race_lost"):
            # Another writer with this identity created a matching
            # ask between the tool's absence check and its create:
            # the rival landed first, so it is the oldest. Its
            # title carries none of this create's nonce mark.
            rival = re.sub(r" \\[oa:[0-9a-f]+\\]$", "", body["title"])
            issues.append({"number": number, "title": rival, "user": "tiny-terminal",
                           "created_at": "2026-12-16T11:59:00Z"})
            number += 1
        issues.append({"number": number, "title": body["title"], "user": "tiny-terminal",
                       "created_at": os.environ.get("OUTAGE_ASKS_NOW", "2026-12-16T12:00:00Z")})
        Path(os.environ["FAKE_ISSUES"]).write_text(json.dumps(issues))
        if os.environ.get("FAKE_OPEN") in ("lost", "race_lost"):
            # The create committed; the reply never arrived.
            print("not json"); sys.exit(0)
        print(json.dumps({"status": "ok", "result": {"number": number}})); sys.exit(0)
    if verb == "close-issue":
        issues = json.loads(Path(os.environ["FAKE_ISSUES"]).read_text())
        survivor = body.get("survivor")
        if body.get("reopen_owed"):
            if os.environ.get("FAKE_CLOSE") == "terminal_refusal":
                # The hand proved the standing close is not
                # this tool's to undo (a person's closure):
                # terminal, with its reason.
                print(json.dumps({"status": "ok", "result": {"survivor_closed": True, "reopen_failed": True,
                                                             "undo_unconfirmed": True,
                                                             "recovery_terminal": True,
                                                             "terminal_reason": "foreign_close",
                                                             "number": body["number"],
                                                             "survivor": survivor}})); sys.exit(0)
            if os.environ.get("FAKE_CLOSE") == "restore_refusal":
                # The hand proved from the complete history
                # that the standing closure can never be
                # attributed to this tool's close: terminal
                # with restore_owed, target not reopened.
                print(json.dumps({"status": "ok", "result": {"survivor_closed": True, "reopen_failed": True,
                                                             "undo_unconfirmed": True,
                                                             "recovery_terminal": True,
                                                             "terminal_reason": "restore_replacement",
                                                             "restore_owed": True,
                                                             "number": body["number"],
                                                             "survivor": survivor}})); sys.exit(0)
            if os.environ.get("FAKE_CLOSE") == "reopen_unconfirmed_cleanup":
                # The reopen lands but the issue no
                # longer reads as the selected ask:
                # reopened, undo unconfirmed.
                print(json.dumps({"status": "ok", "result": {"survivor_closed": True, "reopened": True,
                                                             "undo_unconfirmed": True,
                                                             "classification_changed": True,
                                                             "number": body["number"],
                                                             "survivor": survivor}})); sys.exit(0)
            if os.environ.get("FAKE_CLOSE") == "left_open":
                # An operator reopened the repurposed
                # target and left it open: the hand
                # proves the acknowledgment from the
                # event history and settles the pair.
                print(json.dumps({"status": "ok", "result": {"operator_handoff_settled": True,
                                                             "left_open": True,
                                                             "target_state": "open",
                                                             "number": body["number"],
                                                             "survivor": survivor}})); sys.exit(0)
            if os.environ.get("FAKE_CLOSE") == "handoff":
                # The repurposed target stands open under
                # the witness title: an explicit operator
                # handoff, nonterminal.
                print(json.dumps({"status": "ok", "result": {"survivor_closed": True,
                                                             "undo_unconfirmed": True,
                                                             "operator_handoff": True,
                                                             "classification_changed": True,
                                                             "number": body["number"],
                                                             "survivor": survivor}})); sys.exit(0)
            if os.environ.get("FAKE_CLOSE") == "reopen_fail":
                print(json.dumps({"status": "ok", "result": {"survivor_closed": True, "reopen_failed": True,
                                                             "number": body["number"],
                                                             "survivor": survivor}})); sys.exit(0)
            if any(i.get("number") == survivor for i in issues):
                print(json.dumps({"status": "ok", "result": {"closed_issue": body["repo"],
                                                             "already_closed": True,
                                                             "number": body["number"]}})); sys.exit(0)
            if not any(i.get("number") == body["number"] for i in issues):
                prefix = body.get("expect_title_prefix") or "Needs a person: recovered ask"
                issues.append({"number": body["number"], "title": prefix + " (recovered)",
                               "user": "tiny-terminal",
                               "created_at": os.environ.get("OUTAGE_ASKS_NOW", "2026-12-16T12:00:00Z")})
                Path(os.environ["FAKE_ISSUES"]).write_text(json.dumps(issues))
            print(json.dumps({"status": "ok", "result": {"survivor_closed": True, "reopened": True,
                                                         "number": body["number"],
                                                         "survivor": survivor}})); sys.exit(0)
        if os.environ.get("FAKE_CLOSE") == "target_unverified" and survivor is not None:
            # The close PATCH lands but its reply cannot
            # verify the target against its classification:
            # classification_changed + close_unconfirmed +
            # target_unverified, with the PATCH witness.
            issues = [i for i in issues if i.get("number") != body["number"]]
            Path(os.environ["FAKE_ISSUES"]).write_text(json.dumps(issues))
            print(json.dumps({"status": "ok", "result": {"close_unconfirmed": True,
                                                         "classification_changed": True,
                                                         "target_unverified": True,
                                                         "witness_title": "Needs a person: top up the X API credits (X silent since 2026-12-14)",
                                                         "witness_closed_at": "2026-12-16T12:01:00Z",
                                                         "number": body["number"],
                                                         "survivor": survivor}})); sys.exit(0)
        if os.environ.get("FAKE_CLOSE") == "close_unconfirmed_both" and survivor is not None:
            # The close commits and the survivor closes too, but
            # the reply is lost: attribution is impossible.
            issues = [i for i in issues if i.get("number") not in (survivor, body["number"])]
            Path(os.environ["FAKE_ISSUES"]).write_text(json.dumps(issues))
            print(json.dumps({"status": "ok", "result": {"close_unconfirmed": True, "survivor_closed": True,
                                                         "number": body["number"],
                                                         "survivor": survivor}})); sys.exit(0)
        if os.environ.get("FAKE_CLOSE") == "both_close" and survivor is not None:
            # A person closes both asks while cleanup runs.
            issues = [i for i in issues if i.get("number") not in (survivor, body["number"])]
            Path(os.environ["FAKE_ISSUES"]).write_text(json.dumps(issues))
            print(json.dumps({"status": "ok", "result": {"survivor_closed": True,
                                                         "number": body["number"],
                                                         "survivor": survivor}})); sys.exit(0)
        if os.environ.get("FAKE_CLOSE") == "reopened_unconfirmed" and survivor is not None:
            # The survivor closes and the hand reopens the
            # duplicate, but the reopened issue no longer
            # reads as the selected ask: the reopen is
            # confirmed, the undo unconfirmed.
            issues = [i for i in issues if i.get("number") != survivor]
            Path(os.environ["FAKE_ISSUES"]).write_text(json.dumps(issues))
            print(json.dumps({"status": "ok", "result": {"survivor_closed": True, "reopened": True,
                                                         "undo_unconfirmed": True,
                                                         "classification_changed": True,
                                                         "number": body["number"],
                                                         "survivor": survivor}})); sys.exit(0)
        if survivor is not None:
            if os.environ.get("FAKE_CLOSE") == "survivor_race":
                # A person closes the survivor after the tool
                # listed it but before the hand checks it.
                issues = [i for i in issues if i.get("number") != survivor]
                Path(os.environ["FAKE_ISSUES"]).write_text(json.dumps(issues))
            if not any(i.get("number") == survivor for i in issues):
                print(json.dumps({"status": "ok", "result": {"survivor_closed": True,
                                                             "number": body["number"],
                                                             "survivor": survivor}})); sys.exit(0)
        issues = [i for i in issues if i.get("number") != body["number"]]
        Path(os.environ["FAKE_ISSUES"]).write_text(json.dumps(issues))
        print(json.dumps({"status": "ok", "result": {"closed_issue": body["repo"],
                                                     "number": body["number"]}})); sys.exit(0)
print(json.dumps({"status": "error"}))
'''


def pulse(*, x=None, receipts=None, moltbook=None, followers=None, failing=None, nothing=None,
          x_refusals=None, evidence_errors=None):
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
    if evidence_errors:
        outcomes["evidence_errors"] = evidence_errors
    out = {"status": "ok", "outcomes": outcomes, "jobs": []}
    if x_refusals is not None:
        out["x_refusals"] = x_refusals
    if receipts is not None:
        out["jobs"] = [receipts]
    return out


def x_section(newest_day, made=1, landed_at="auto"):
    rows = [{"at": newest_day, "text": "invented"}] if newest_day else []
    section = {"posts": {"made": made, "drew_people": made, "drew_nobody": 0,
                         "best": rows, "drew_nobody_examples": []},
               "replies": {"made": 0, "answered_back": 0, "no_answer": 0,
                           "answered_back_examples": [], "no_answer_examples": []}}
    if landed_at == "auto":
        landed_at = f"{newest_day}T10:00:00Z" if newest_day else None
    if landed_at is not None:
        section["last_landed_at"] = landed_at
    return section


def moltbook_up():
    return {"posts": [{"at": "2026-12-16", "status": "posted", "score": 3, "comments": 1}],
            "landed_posts": 1, "last_landed_at": "2026-12-16T09:00:00Z", "own_actions": 0,
            "comments": {"made": 1, "drew_a_reply": 0, "upvoted_only": 1,
                         "by_status": {"posted": 1}}}


def x_down_pulse():
    # Last X landing 2026-12-14 (over 30 hours before NOW), 402 standing.
    return pulse(x=x_section("2026-12-14"),
                 failing=[{"job": "teeny.tick", "failed_runs": 3,
                           "last_error": "refused: x_paused (402)"}],
                 receipts={"job": "receipts", "last": "ok", "last_at": "2026-12-16T11:00:00Z",
                           "runs": 2, "failed": 0},
                 moltbook=moltbook_up())


def all_up_pulse():
    return pulse(x=x_section("2026-12-16"),
                 receipts={"job": "receipts", "last": "ok", "last_at": "2026-12-16T11:00:00Z",
                           "runs": 2, "failed": 0},
                 moltbook=moltbook_up())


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

    def test_the_broker_launch_handle_reaches_the_client(self):
        # The box passes the verified broker
        # instance's pidfd to this tool; the
        # client the tool starts must inherit
        # that handle, or it holds the handle's
        # number without the handle and refuses
        # a live broker. subprocess.run closes
        # inherited descriptors unless pass_fds
        # names the handle, so every broker
        # call here must arrive with it open.
        read_end, write_end = os.pipe()
        self.addCleanup(os.close, read_end)
        self.addCleanup(os.close, write_end)
        self.pulse_file.write_text(json.dumps(x_down_pulse()))
        proc = subprocess.run([sys.executable, "-I", str(TOOL)],
                              capture_output=True, text=True, timeout=60,
                              pass_fds=(read_end,),
                              env={**self.env, "TEENY_BROKER_PIDFD": str(read_end)})
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        # The fake CLI's own entries carry argv;
        # the tool's checkpoint-probe marker in
        # the same log is not a client call.
        calls = [c for c in self.gh_calls() if "argv" in c]
        self.assertTrue(calls)
        self.assertTrue(all(c.get("pidfd_open") for c in calls), calls)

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
        # The title carries this attempt's nonce mark after the
        # lane's title: provenance for a later refund decision.
        self.assertRegex(opens[0]["body"]["title"],
                         r"^Needs a person: run hands/moltbook unlock \[oa:[0-9a-f]{16}\]$")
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

    def test_pulse_failure_replaces_a_stale_up_in_the_work_copy(self):
        # The mind reads the work copy, not stdout: an unreadable
        # pulse must replace a stale "up" there with unknown, and
        # nothing opens. With no recovery streak standing,
        # state.json is byte-identical afterwards.
        self.run_tool(all_up_pulse())
        self.assertEqual(json.loads(self.work.read_text())["lanes"]["x"]["status"], "up")
        state_before = (self.state_dir / "state.json").read_bytes()
        code, out, _ = self.run_tool(x_down_pulse(), FAKE_PULSE_MODE="exit1")
        self.assertEqual(code, 1)
        work = json.loads(self.work.read_text())
        self.assertTrue(all(lane["status"] == "unknown" for lane in work["lanes"].values()))
        self.assertEqual(work["ran_at"], out["ran_at"])
        self.assertEqual((self.state_dir / "state.json").read_bytes(), state_before)
        self.assertEqual(self.gh_calls("open-issue"), [])

    def test_pulse_failure_on_a_dry_run_writes_no_work_copy(self):
        code, out, _ = self.run_tool(x_down_pulse(), "--dry-run", FAKE_PULSE_MODE="garbage")
        self.assertEqual(code, 1)
        self.assertFalse(self.work.exists())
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

    def test_ask_failed_still_reconciles_a_create_whose_answer_was_lost(self):
        # Three refused opens exhaust the write cap, but the cap
        # is on writes, not on looking: when the listing later
        # shows the ask (the third create had committed while its
        # answer was lost), it is adopted with no new write.
        for _ in range(3):
            self.run_tool(x_down_pulse(), FAKE_OPEN="refuse")
        self.assertEqual(self.state()["lanes"]["x"]["phase"], "ask_failed")
        self.issues_file.write_text(json.dumps(
            [{"number": 555, "title": "Needs a person: top up the X API credits (X silent since 2026-12-14)",
              "user": "tiny-terminal", "created_at": "2026-12-16T11:59:00Z"}]))
        code, out, _ = self.run_tool(x_down_pulse())
        self.assertEqual(code, 0)
        self.assertEqual(out["lanes"]["x"]["issue"], 555)
        self.assertEqual(len(self.gh_calls("open-issue")), 3)
        self.assertEqual(self.state()["lanes"]["x"]["phase"], "asked")

    def test_a_closed_ask_reopens_once_then_a_second_close_acknowledges(self):
        self.run_tool(x_down_pulse())  # opens 4242
        self.issues_file.write_text("[]")  # a person closes it while still down
        code, out, _ = self.run_tool(x_down_pulse())
        self.assertEqual(out["opened"], [4242])
        self.assertIn("closed while the lane is still down", out["lanes"]["x"]["evidence"])
        self.issues_file.write_text("[]")  # closed again in the same outage
        code, out, _ = self.run_tool(x_down_pulse())
        self.assertEqual(out["opened"], [])
        self.assertIn("acknowledged", out["lanes"]["x"]["evidence"])
        self.assertEqual(self.state()["lanes"]["x"]["phase"], "acknowledged")
        self.assertEqual(len(self.gh_calls("open-issue")), 2)
        self.run_tool(all_up_pulse())
        code, out, _ = self.run_tool(all_up_pulse())
        self.assertEqual(out["lanes"]["x"]["status"], "up")

    def test_closing_an_ask_keeps_the_failed_open_budget(self):
        # Two failed opens, then a success: attempts stays 2 while
        # asked. Closing the ask must not refill the budget — one
        # more failed open spends it, and the lane goes ask_failed
        # instead of opening a sixth time in the outage.
        self.run_tool(x_down_pulse(), FAKE_OPEN="refuse")
        self.run_tool(x_down_pulse(), FAKE_OPEN="refuse")
        code, out, _ = self.run_tool(x_down_pulse())
        self.assertEqual(out["opened"], [4242])
        self.assertEqual(self.state()["lanes"]["x"]["attempts"], 2)
        self.issues_file.write_text("[]")  # a person closes it while still down
        code, out, _ = self.run_tool(x_down_pulse(), FAKE_OPEN="refuse")
        self.assertEqual(out["opened"], [])
        self.assertEqual(self.state()["lanes"]["x"]["attempts"], 3)
        self.assertEqual(self.state()["lanes"]["x"]["phase"], "ask_failed")
        self.assertEqual(len(self.gh_calls("open-issue")), 4)
        self.run_tool(x_down_pulse(), FAKE_OPEN="refuse")
        self.assertEqual(len(self.gh_calls("open-issue")), 4)  # read-only now

    def test_closing_an_adopted_ask_with_a_spent_budget_opens_nothing(self):
        # The budget was spent before the ask was adopted — three
        # failed opens, none of them pending — so its close goes
        # straight to ask_failed: no fresh ask.
        self.state_dir.mkdir(parents=True)
        (self.state_dir / "state.json").write_text(json.dumps({"lanes": {"x": {
            "phase": "ask_failed", "issue": None, "attempts": 3, "clean_runs": 0, "reopens": 0,
            "pending_open": False, "since": "2026-12-16T10:00:00Z", "recovered_at": None,
            "silent_since": "2026-12-14"}}}))
        self.issues_file.write_text(json.dumps(
            [{"number": 555, "title": "Needs a person: top up the X API credits (X silent since 2026-12-14)",
              "user": "tiny-terminal", "created_at": "2026-12-16T11:59:00Z"}]))
        self.run_tool(x_down_pulse())  # adopts 555
        record = self.state()["lanes"]["x"]
        self.assertEqual((record["phase"], record["attempts"]), ("asked", 3))
        self.issues_file.write_text("[]")  # closed while still down
        code, out, _ = self.run_tool(x_down_pulse())
        self.assertEqual(out["opened"], [])
        self.assertEqual(self.state()["lanes"]["x"]["phase"], "ask_failed")
        self.assertIn("budget", out["lanes"]["x"]["evidence"])
        self.assertEqual(self.gh_calls("open-issue"), [])

    def test_a_create_whose_answer_was_lost_is_not_charged_as_failed(self):
        # Two refused opens, then a create that commits at GitHub
        # while its reply is lost. The uncertain answer must keep
        # the pending mark: the next listing adopts the ask and
        # un-counts the attempt that produced it, so attempts is
        # 2 — and closing that ask earns one fresh ask instead of
        # an ask_failed refusal charged for a create that landed.
        self.run_tool(x_down_pulse(), FAKE_OPEN="refuse")
        self.run_tool(x_down_pulse(), FAKE_OPEN="refuse")
        code, out, _ = self.run_tool(x_down_pulse(), FAKE_OPEN="lost")
        self.assertEqual(code, 0)
        self.assertEqual(out["opened"], [])
        record = self.state()["lanes"]["x"]
        self.assertEqual((record["attempts"], record["pending_open"]), (3, True))
        code, out, _ = self.run_tool(x_down_pulse())  # the listing shows 4242
        self.assertEqual(out["lanes"]["x"]["issue"], 4242)
        record = self.state()["lanes"]["x"]
        self.assertEqual((record["phase"], record["attempts"], record["pending_open"]),
                         ("asked", 2, False))
        self.assertEqual(len(self.gh_calls("open-issue")), 3)
        self.issues_file.write_text("[]")  # a person closes it while still down
        code, out, _ = self.run_tool(x_down_pulse())
        self.assertEqual(out["opened"], [4242])
        self.assertEqual(self.state()["lanes"]["x"]["phase"], "asked")

    def test_a_rival_ask_created_mid_open_wins_and_mine_closes(self):
        # The absence check and the create are two broker calls:
        # a rival ask with this identity lands between them. The
        # post-create recheck keeps the oldest ask and closes the
        # newer duplicate, so exactly one ask stands.
        code, out, _ = self.run_tool(x_down_pulse(), FAKE_OPEN="race")
        self.assertEqual(code, 0)
        self.assertEqual(out["lanes"]["x"]["issue"], 4242)  # the rival, oldest
        self.assertEqual(out["opened"], [])  # mine (4243) was closed as the duplicate
        closes = self.gh_calls("close-issue")
        self.assertEqual(len(closes), 1)
        self.assertEqual(closes[0]["body"]["number"], 4243)
        self.assertIn("#4242", closes[0]["body"]["comment"])
        standing = json.loads(self.issues_file.read_text())
        self.assertEqual([i["number"] for i in standing], [4242])
        record = self.state()["lanes"]["x"]
        self.assertEqual((record["phase"], record["issue"]), ("asked", 4242))
        code, out, _ = self.run_tool(x_down_pulse())
        self.assertEqual(out["lanes"]["x"]["issue"], 4242)
        self.assertEqual(len(self.gh_calls("open-issue")), 1)
        self.assertEqual(len(self.gh_calls("close-issue")), 1)

    def test_duplicate_cleanup_retries_after_the_lane_recovers(self):
        # Concurrent creates leave two asks and the post-create
        # listing fails, so cleanup cannot run that run. The
        # debt stays pending independently of lane health: the
        # next runs are up, and they retry the listing and
        # close the duplicate instead of clearing the state
        # over two standing asks.
        code, out, _ = self.run_tool(x_down_pulse(), FAKE_OPEN="race",
                                     FAKE_SEARCH="fail_after_open")
        self.assertEqual(code, 0)
        self.assertEqual([i["number"] for i in json.loads(self.issues_file.read_text())],
                         [4242, 4243])
        record = self.state()["lanes"]["x"]
        self.assertEqual((record["phase"], record["dup_pending"]), ("asked", True))
        self.assertTrue(any("cleanup pending" in e for e in out["errors"]))
        code, out, _ = self.run_tool(all_up_pulse())  # clean run 1: cleanup runs first
        self.assertEqual(code, 0)
        self.assertEqual([i["number"] for i in json.loads(self.issues_file.read_text())], [4242])
        self.assertEqual(out["lanes"]["x"]["issue"], 4242)
        self.assertFalse(self.state()["lanes"]["x"]["dup_pending"])
        closes = self.gh_calls("close-issue")
        self.assertEqual(len(closes), 1)
        self.assertEqual(closes[0]["body"]["survivor"], 4242)
        code, out, _ = self.run_tool(all_up_pulse())  # recovery completes
        self.assertEqual(out["lanes"]["x"]["status"], "up")
        self.assertEqual([i["number"] for i in json.loads(self.issues_file.read_text())], [4242])
        self.assertEqual(len(self.gh_calls("close-issue")), 1)

    def test_cleanup_keeps_the_newer_ask_when_the_survivor_closes_first(self):
        # Two asks stand and cleanup is owed. A person closes
        # the oldest after the tool lists both but before the
        # hand closes the newer one: the survivor check stops
        # the close, the newer ask is promoted, and the lane
        # keeps an open ask instead of losing its last one.
        self.state_dir.mkdir(parents=True)
        (self.state_dir / "state.json").write_text(json.dumps({"lanes": {"x": {
            "phase": "asked", "issue": 4242, "attempts": 0, "clean_runs": 0, "reopens": 0,
            "pending_open": False, "pending_since": None, "dup_pending": True,
            "since": "2026-12-16T10:00:00Z", "recovered_at": None,
            "silent_since": "2026-12-14"}}}))
        self.issues_file.write_text(json.dumps([
            {"number": 4242, "title": "Needs a person: top up the X API credits (X silent since 2026-12-14)",
             "user": "tiny-terminal", "created_at": "2026-12-16T11:59:00Z"},
            {"number": 4243, "title": "Needs a person: top up the X API credits (X silent since 2026-12-14)",
             "user": "tiny-terminal", "created_at": "2026-12-16T12:00:00Z"}]))
        code, out, _ = self.run_tool(x_down_pulse(), FAKE_CLOSE="survivor_race")
        self.assertEqual(code, 0)
        self.assertEqual([i["number"] for i in json.loads(self.issues_file.read_text())], [4243])
        self.assertEqual(out["lanes"]["x"]["issue"], 4243)
        record = self.state()["lanes"]["x"]
        self.assertEqual((record["phase"], record["issue"], record["dup_pending"]),
                         ("asked", 4243, False))
        self.assertTrue(any("stands" in e for e in out["errors"]))
        self.assertEqual(self.gh_calls("open-issue"), [])

    def test_a_reopened_duplicate_that_no_longer_reads_as_the_ask_keeps_recovery_pending(self):
        # The survivor closes mid-cleanup and the hand
        # reopens the duplicate, but the reopened issue
        # no longer reads as the selected ask: the
        # report says the reopen happened and recovery
        # is pending — never that the ask could not be
        # reopened — and the checkpointed intent stays
        # for recovery's fresh read.
        self.state_dir.mkdir(parents=True)
        (self.state_dir / "state.json").write_text(json.dumps({"lanes": {"x": {
            "phase": "asked", "issue": 4242, "attempts": 0, "clean_runs": 0, "reopens": 0,
            "pending_open": False, "pending_since": None, "dup_pending": True,
            "since": "2026-12-16T10:00:00Z", "recovered_at": None,
            "silent_since": "2026-12-14"}}}))
        self.issues_file.write_text(json.dumps([
            {"number": 4242, "title": "Needs a person: top up the X API credits (X silent since 2026-12-14)",
             "user": "tiny-terminal", "created_at": "2026-12-16T11:59:00Z"},
            {"number": 4243, "title": "Needs a person: top up the X API credits (X silent since 2026-12-14)",
             "user": "tiny-terminal", "created_at": "2026-12-16T12:00:00Z"}]))
        code, out, _ = self.run_tool(x_down_pulse(), FAKE_CLOSE="reopened_unconfirmed")
        self.assertEqual(code, 0)
        self.assertTrue(any("was reopened" in e and "recovery pending" in e for e in out["errors"]))
        self.assertFalse(any("could not be reopened" in e for e in out["errors"]))
        record = self.state()["lanes"]["x"]
        # The reopened duplicate is the ask the lane
        # now tracks, and the checkpointed undo
        # obligation survives for recovery's fresh
        # read instead of being cleared as settled.
        self.assertEqual(record["issue"], 4243)
        self.assertEqual(record["dup_undo"], 4243)

    def test_a_definitive_refusal_clears_the_pending_mark_at_once(self):
        # The broker's `refused` answer is given before any
        # GitHub write: the create definitively did not land,
        # so the pending mark clears immediately and the
        # attempt stands — no later adoption can refund it.
        code, out, _ = self.run_tool(x_down_pulse(), FAKE_OPEN="refuse")
        self.assertEqual(code, 0)
        record = self.state()["lanes"]["x"]
        self.assertEqual((record["attempts"], record["pending_open"], record["pending_since"]),
                         (1, False, None))
        self.assertTrue(any("refused" in e for e in out["errors"]))

    def test_a_foreign_ask_outside_the_pending_window_does_not_refund(self):
        # The pending create was asked for at 10:00 and its
        # answer was lost. The ask that appears was created at
        # 11:30 — outside the window in which this create's own
        # issue could have landed — so another writer opened
        # it. It is adopted as the lane's ask, but the spent
        # budget is not refunded: closing it goes ask_failed
        # instead of opening a fourth time.
        self.state_dir.mkdir(parents=True)
        (self.state_dir / "state.json").write_text(json.dumps({"lanes": {"x": {
            "phase": "down", "issue": None, "attempts": 3, "clean_runs": 0, "reopens": 0,
            "pending_open": True, "pending_since": "2026-12-16T10:00:00Z",
            "dup_pending": False, "since": "2026-12-16T10:00:00Z", "recovered_at": None,
            "silent_since": "2026-12-14"}}}))
        self.issues_file.write_text(json.dumps(
            [{"number": 555, "title": "Needs a person: top up the X API credits (X silent since 2026-12-14)",
              "user": "tiny-terminal", "created_at": "2026-12-16T11:30:00Z"}]))
        code, out, _ = self.run_tool(x_down_pulse())
        self.assertEqual(code, 0)
        self.assertEqual(out["lanes"]["x"]["issue"], 555)
        record = self.state()["lanes"]["x"]
        self.assertEqual((record["phase"], record["attempts"], record["pending_open"]),
                         ("asked", 3, False))
        self.issues_file.write_text("[]")  # closed while still down
        code, out, _ = self.run_tool(x_down_pulse())
        self.assertEqual(out["opened"], [])
        self.assertEqual(self.state()["lanes"]["x"]["phase"], "ask_failed")
        self.assertEqual(self.gh_calls("open-issue"), [])

    def test_a_foreign_ask_inside_the_window_without_the_nonce_does_not_refund(self):
        # The pending create was asked for at 10:00 carrying
        # nonce aaaa...; the ask that appears at 10:05 is
        # inside the window but carries no mark of this
        # create, so another writer made it. Adopted all the
        # same, but the spent attempt is not refunded.
        self.state_dir.mkdir(parents=True)
        (self.state_dir / "state.json").write_text(json.dumps({"lanes": {"x": {
            "phase": "down", "issue": None, "attempts": 3, "clean_runs": 0, "reopens": 0,
            "pending_open": True, "pending_since": "2026-12-16T10:00:00Z",
            "pending_nonce": "aaaaaaaaaaaaaaaa", "pending_outcome": "answered",
            "dup_pending": True, "since": "2026-12-16T10:00:00Z", "recovered_at": None,
            "silent_since": "2026-12-14"}}}))
        self.issues_file.write_text(json.dumps(
            [{"number": 555, "title": "Needs a person: top up the X API credits (X silent since 2026-12-14)",
              "user": "tiny-terminal", "created_at": "2026-12-16T10:05:00Z"}]))
        code, out, _ = self.run_tool(x_down_pulse())
        self.assertEqual(code, 0)
        record = self.state()["lanes"]["x"]
        self.assertEqual((record["phase"], record["issue"], record["attempts"],
                          record["pending_open"], record["pending_nonce"]),
                         ("asked", 555, 3, False, None))

    def test_an_expired_unsent_create_refunds_when_its_answer_was_lost(self):
        # The create was checkpointed at 10:00 with its
        # deadline at 10:15, and the CLI timed out before
        # the queued request reached the hand: the hand
        # refused it unsent, but that answer never arrived
        # (`pending_outcome` "unknown"). A complete listing
        # at noon finds no nonce-bearing ask and the whole
        # window has passed, so the create definitively
        # never sent: its attempt is restored and the lane
        # asks again instead of going ask_failed at the cap.
        self.state_dir.mkdir(parents=True)
        (self.state_dir / "state.json").write_text(json.dumps({"lanes": {"x": {
            "phase": "down", "issue": None, "attempts": 3, "clean_runs": 0, "reopens": 0,
            "pending_open": True, "pending_since": "2026-12-16T10:00:00Z",
            "pending_nonce": "aaaaaaaaaaaaaaaa", "pending_outcome": "unknown",
            "dup_pending": True, "since": "2026-12-16T10:00:00Z", "recovered_at": None,
            "silent_since": "2026-12-14"}}}))
        self.issues_file.write_text("[]")
        code, out, _ = self.run_tool(x_down_pulse())
        self.assertEqual(code, 0)
        record = self.state()["lanes"]["x"]
        self.assertEqual((record["phase"], record["attempts"], record["pending_open"]),
                         ("asked", 2, False))
        self.assertEqual(len(self.gh_calls("open-issue")), 1)

    def test_an_answered_failed_create_keeps_its_attempt(self):
        # Same marks, but the broker answered `error`: the
        # hand attempted this create and GitHub rejected
        # it. The absent listing proves it never landed,
        # yet the attempt stands — the cap is what stops a
        # persistently failing create from retrying forever.
        self.state_dir.mkdir(parents=True)
        (self.state_dir / "state.json").write_text(json.dumps({"lanes": {"x": {
            "phase": "down", "issue": None, "attempts": 3, "clean_runs": 0, "reopens": 0,
            "pending_open": True, "pending_since": "2026-12-16T10:00:00Z",
            "pending_nonce": "aaaaaaaaaaaaaaaa", "pending_outcome": "answered",
            "dup_pending": True, "since": "2026-12-16T10:00:00Z", "recovered_at": None,
            "silent_since": "2026-12-14"}}}))
        self.issues_file.write_text("[]")
        code, out, _ = self.run_tool(x_down_pulse())
        self.assertEqual(code, 0)
        record = self.state()["lanes"]["x"]
        self.assertEqual((record["phase"], record["attempts"], record["pending_open"]),
                         ("ask_failed", 3, False))
        self.assertEqual(self.gh_calls("open-issue"), [])

    def _lost_create_state(self, phase="down"):
        self.state_dir.mkdir(parents=True)
        (self.state_dir / "state.json").write_text(json.dumps({"lanes": {"x": {
            "phase": phase, "issue": None, "attempts": 3, "clean_runs": 0, "reopens": 0,
            "pending_open": True, "pending_since": "2026-12-16T10:00:00Z",
            "pending_nonce": "aaaaaaaaaaaaaaaa", "pending_outcome": "unknown",
            "dup_pending": True, "since": "2026-12-16T10:00:00Z", "recovered_at": None,
            "silent_since": "2026-12-14"}}}))
        self.issues_file.write_text("[]")

    def test_a_lost_reply_after_a_rejected_create_keeps_its_attempt(self):
        # The hand sent this create and GitHub rejected it,
        # but the reply was lost: the empty listing looks
        # like an unsent create, yet the ledger's failed
        # record keeps the attempt charged, so repeated
        # lost replies still reach the cap.
        self._lost_create_state()
        code, out, _ = self.run_tool(x_down_pulse(), FAKE_CREATE_OUTCOME="failed")
        self.assertEqual(code, 0)
        record = self.state()["lanes"]["x"]
        self.assertEqual((record["phase"], record["attempts"], record["pending_open"]),
                         ("ask_failed", 3, False))
        self.assertEqual(self.gh_calls("open-issue"), [])

    def test_a_create_that_never_reached_the_hand_refunds(self):
        # No ledger row carries the nonce after the whole
        # window: the hand ledgers every create it
        # receives, so this one never arrived and its
        # attempt is restored.
        self._lost_create_state()
        code, out, _ = self.run_tool(x_down_pulse(), FAKE_CREATE_OUTCOME="no_record")
        self.assertEqual(code, 0)
        record = self.state()["lanes"]["x"]
        self.assertEqual((record["phase"], record["attempts"], record["pending_open"]),
                         ("asked", 2, False))
        self.assertEqual(len(self.gh_calls("open-issue")), 1)

    def test_an_unreadable_create_outcome_keeps_the_pending_marks(self):
        # The ledger cannot be read this run: nothing is
        # refunded on a guess, the nonce survives for the
        # next run, and no new create overwrites it.
        self._lost_create_state()
        code, out, _ = self.run_tool(x_down_pulse(), FAKE_CREATE_OUTCOME="garbage")
        self.assertEqual(code, 0)
        record = self.state()["lanes"]["x"]
        self.assertEqual((record["attempts"], record["pending_open"], record["pending_nonce"]),
                         (3, True, "aaaaaaaaaaaaaaaa"))
        self.assertEqual(self.gh_calls("open-issue"), [])

    def test_the_write_ahead_checkpoint_records_the_create_as_unanswered(self):
        # The checkpoint that charges the attempt also
        # saves `pending_outcome` "unknown": the fake CLI
        # reads the state file as the create starts and
        # finds the outcome already there, so a stop
        # between the checkpoint and the CLI starting
        # leaves a settlement the ledger can still judge.
        code, out, _ = self.run_tool(x_down_pulse())
        self.assertEqual(code, 0)
        probe = self.gh_calls("checkpoint-probe")[0]
        self.assertEqual(probe["pending_outcome"], "unknown")
        self.assertIsNotNone(probe["pending_nonce"])

    def test_a_pending_mark_with_no_outcome_settles_against_the_ledger(self):
        # A legacy mark — charged attempt and nonce saved
        # with no outcome, as an interruption between an
        # older checkpoint and the CLI left it — recorded
        # no answer, so it settles like "unknown": the
        # ledger's not-sent record refunds it instead of
        # the marks clearing unrefunded.
        self.state_dir.mkdir(parents=True)
        (self.state_dir / "state.json").write_text(json.dumps({"lanes": {"x": {
            "phase": "down", "issue": None, "attempts": 3, "clean_runs": 0, "reopens": 0,
            "pending_open": True, "pending_since": "2026-12-16T10:00:00Z",
            "pending_nonce": "aaaaaaaaaaaaaaaa",
            "dup_pending": True, "since": "2026-12-16T10:00:00Z", "recovered_at": None,
            "silent_since": "2026-12-14"}}}))
        self.issues_file.write_text("[]")
        code, out, _ = self.run_tool(x_down_pulse(), FAKE_CREATE_OUTCOME="not_sent")
        self.assertEqual(code, 0)
        record = self.state()["lanes"]["x"]
        self.assertEqual((record["phase"], record["attempts"], record["pending_open"]),
                         ("asked", 2, False))
        self.assertEqual(len(self.gh_calls("open-issue")), 1)

    def test_an_uncertain_create_outcome_keeps_its_attempt(self):
        # The hand wrote the create's intent but its
        # completion record was lost: the POST may have
        # been sent, so `uncertain` settles as charged —
        # refunding it would let a sent create slip the
        # cap exactly as a lost reply would.
        self._lost_create_state()
        code, out, _ = self.run_tool(x_down_pulse(), FAKE_CREATE_OUTCOME="uncertain")
        self.assertEqual(code, 0)
        record = self.state()["lanes"]["x"]
        self.assertEqual((record["phase"], record["attempts"], record["pending_open"]),
                         ("ask_failed", 3, False))
        self.assertEqual(self.gh_calls("open-issue"), [])

    def test_an_unreadable_outcome_beside_a_foreign_ask_keeps_the_marks(self):
        # One foreign ask stands and the ledger cannot be
        # read: the asked lane must not clear the pending
        # marks behind the adopted ask. They stay, with
        # the debt, and the next run's readable ledger
        # refunds the unsent create.
        self.state_dir.mkdir(parents=True)
        (self.state_dir / "state.json").write_text(json.dumps({"lanes": {"x": {
            "phase": "asked", "issue": 555, "attempts": 3, "clean_runs": 0, "reopens": 0,
            "pending_open": True, "pending_since": "2026-12-16T10:00:00Z",
            "pending_nonce": "aaaaaaaaaaaaaaaa", "pending_outcome": "unknown",
            "dup_pending": False, "since": "2026-12-16T10:00:00Z", "recovered_at": None,
            "silent_since": "2026-12-14"}}}))
        self.issues_file.write_text(json.dumps(
            [{"number": 555, "title": "Needs a person: top up the X API credits (X silent since 2026-12-14)",
              "user": "tiny-terminal", "created_at": "2026-12-16T10:05:00Z"}]))
        code, out, _ = self.run_tool(x_down_pulse(), FAKE_CREATE_OUTCOME="garbage")
        self.assertEqual(code, 0)
        record = self.state()["lanes"]["x"]
        self.assertEqual((record["phase"], record["issue"], record["attempts"],
                          record["pending_open"], record["pending_nonce"], record["dup_pending"]),
                         ("asked", 555, 3, True, "aaaaaaaaaaaaaaaa", True))
        code, out, _ = self.run_tool(x_down_pulse(), FAKE_CREATE_OUTCOME="not_sent")
        self.assertEqual(code, 0)
        record = self.state()["lanes"]["x"]
        self.assertEqual((record["phase"], record["issue"], record["attempts"], record["pending_open"]),
                         ("asked", 555, 2, False))

    def test_a_refund_below_the_cap_restores_a_failed_lane_to_down(self):
        # The third create's answer was lost, so the lane
        # sits in ask_failed at the cap. The ledger proves
        # the create never sent: the refund run restores
        # down without creating (the caller dispatched
        # this lane read-only), and the next down run
        # opens the ask.
        self._lost_create_state(phase="ask_failed")
        code, out, _ = self.run_tool(x_down_pulse(), FAKE_CREATE_OUTCOME="not_sent")
        self.assertEqual(code, 0)
        record = self.state()["lanes"]["x"]
        self.assertEqual((record["phase"], record["attempts"], record["pending_open"]),
                         ("down", 2, False))
        self.assertEqual(self.gh_calls("open-issue"), [])
        code, out, _ = self.run_tool(x_down_pulse(), FAKE_CREATE_OUTCOME="not_sent")
        self.assertEqual(code, 0)
        record = self.state()["lanes"]["x"]
        self.assertEqual(record["phase"], "asked")
        self.assertEqual(len(self.gh_calls("open-issue")), 1)

    def test_an_ask_carrying_the_pending_nonce_refunds_the_attempt(self):
        # The ask that appears carries this attempt's own
        # mark: it is the pending create's issue, so the
        # pre-counted attempt leaves the budget again.
        self.state_dir.mkdir(parents=True)
        (self.state_dir / "state.json").write_text(json.dumps({"lanes": {"x": {
            "phase": "down", "issue": None, "attempts": 3, "clean_runs": 0, "reopens": 0,
            "pending_open": True, "pending_since": "2026-12-16T10:00:00Z",
            "pending_nonce": "aaaaaaaaaaaaaaaa",
            "dup_pending": True, "since": "2026-12-16T10:00:00Z", "recovered_at": None,
            "silent_since": "2026-12-14"}}}))
        self.issues_file.write_text(json.dumps(
            [{"number": 555, "title": "Needs a person: top up the X API credits (X silent since 2026-12-14) [oa:aaaaaaaaaaaaaaaa]",
              "user": "tiny-terminal", "created_at": "2026-12-16T10:05:00Z"}]))
        code, out, _ = self.run_tool(x_down_pulse())
        self.assertEqual(code, 0)
        record = self.state()["lanes"]["x"]
        self.assertEqual((record["phase"], record["issue"], record["attempts"]),
                         ("asked", 555, 2))

    def test_a_nonce_ask_found_after_the_pending_window_still_refunds(self):
        # The nonce is provenance by itself: this create
        # lost its reply and its ask is stamped 40 minutes
        # after the write-ahead mark — outside the pending
        # window (a pre-deadline create, or writer/GitHub
        # clock skew). The matching mark still refunds the
        # attempt: only this create carried it, so the ask
        # is its own whenever reconciliation reads it.
        self.state_dir.mkdir(parents=True)
        (self.state_dir / "state.json").write_text(json.dumps({"lanes": {"x": {
            "phase": "down", "issue": None, "attempts": 3, "clean_runs": 0, "reopens": 0,
            "pending_open": True, "pending_since": "2026-12-16T10:00:00Z",
            "pending_nonce": "aaaaaaaaaaaaaaaa",
            "dup_pending": True, "since": "2026-12-16T10:00:00Z", "recovered_at": None,
            "silent_since": "2026-12-14"}}}))
        self.issues_file.write_text(json.dumps(
            [{"number": 555, "title": "Needs a person: top up the X API credits (X silent since 2026-12-14) [oa:aaaaaaaaaaaaaaaa]",
              "user": "tiny-terminal", "created_at": "2026-12-16T10:40:00Z"}]))
        code, out, _ = self.run_tool(x_down_pulse())
        self.assertEqual(code, 0)
        record = self.state()["lanes"]["x"]
        self.assertEqual((record["phase"], record["issue"], record["attempts"]),
                         ("asked", 555, 2))

    def test_the_refund_uses_the_survivors_creation_time_after_a_promotion(self):
        # An older ask (09:50, outside the window) stands
        # beside this create's own ask (10:01, inside it). A
        # person closes the older one during reconciliation,
        # promoting this create's ask: the refund must judge
        # the promoted ask's creation time, not the closed
        # one's. Legacy pending state (no nonce) isolates the
        # timestamp half of the check.
        self.state_dir.mkdir(parents=True)
        (self.state_dir / "state.json").write_text(json.dumps({"lanes": {"x": {
            "phase": "down", "issue": None, "attempts": 1, "clean_runs": 0, "reopens": 0,
            "pending_open": True, "pending_since": "2026-12-16T10:00:00Z",
            "dup_pending": False, "since": "2026-12-16T10:00:00Z", "recovered_at": None,
            "silent_since": "2026-12-14"}}}))
        self.issues_file.write_text(json.dumps([
            {"number": 4242, "title": "Needs a person: top up the X API credits (X silent since 2026-12-14)",
             "user": "tiny-terminal", "created_at": "2026-12-16T09:50:00Z"},
            {"number": 4243, "title": "Needs a person: top up the X API credits (X silent since 2026-12-14)",
             "user": "tiny-terminal", "created_at": "2026-12-16T10:01:00Z"}]))
        code, out, _ = self.run_tool(x_down_pulse(), FAKE_CLOSE="survivor_race")
        self.assertEqual(code, 0)
        record = self.state()["lanes"]["x"]
        self.assertEqual((record["phase"], record["issue"], record["attempts"]),
                         ("asked", 4243, 0))

    def test_no_survivor_is_recorded_when_every_ask_closes_mid_cleanup(self):
        # Both asks close while reconciliation runs: the
        # freshest listing proves no ask stands, so the tool
        # must not save the closed oldest as its issue or
        # claim the lane is asked.
        self.state_dir.mkdir(parents=True)
        (self.state_dir / "state.json").write_text(json.dumps({"lanes": {"x": {
            "phase": "down", "issue": None, "attempts": 0, "clean_runs": 0, "reopens": 0,
            "pending_open": False, "pending_since": None, "dup_pending": False,
            "since": "2026-12-16T10:00:00Z", "recovered_at": None,
            "silent_since": "2026-12-14"}}}))
        self.issues_file.write_text(json.dumps([
            {"number": 4242, "title": "Needs a person: top up the X API credits (X silent since 2026-12-14)",
             "user": "tiny-terminal", "created_at": "2026-12-16T11:59:00Z"},
            {"number": 4243, "title": "Needs a person: top up the X API credits (X silent since 2026-12-14)",
             "user": "tiny-terminal", "created_at": "2026-12-16T12:00:00Z"}]))
        code, out, _ = self.run_tool(x_down_pulse(), FAKE_CLOSE="both_close")
        self.assertEqual(code, 0)
        record = self.state()["lanes"]["x"]
        self.assertEqual((record["phase"], record["issue"], record["dup_pending"]),
                         ("down", None, False))
        self.assertTrue(any("no ask stands" in e for e in out["errors"]))
        self.assertEqual(self.gh_calls("open-issue"), [])

    def test_cleanup_owed_from_the_checkpoint_survives_a_lost_reply_and_recovery(self):
        # A rival create races this one and the create's reply
        # is lost, so no post-create listing ever runs. The
        # cleanup debt checkpointed before the create is sent
        # still triggers verification on the next, healthy
        # runs: the duplicate closes instead of two clean runs
        # discarding the pending record over two open asks.
        code, out, _ = self.run_tool(x_down_pulse(), FAKE_OPEN="race_lost")
        self.assertEqual(code, 0)
        self.assertEqual([i["number"] for i in json.loads(self.issues_file.read_text())],
                         [4242, 4243])
        record = self.state()["lanes"]["x"]
        self.assertEqual((record["pending_open"], record["dup_pending"]), (True, True))
        self.assertIsNotNone(record["pending_nonce"])
        code, out, _ = self.run_tool(all_up_pulse())  # clean run 1: cleanup runs first
        self.assertEqual(code, 0)
        self.assertEqual([i["number"] for i in json.loads(self.issues_file.read_text())], [4242])
        self.assertFalse(self.state()["lanes"]["x"]["dup_pending"])
        closes = self.gh_calls("close-issue")
        self.assertEqual(len(closes), 1)
        self.assertEqual(closes[0]["body"]["number"], 4243)
        code, out, _ = self.run_tool(all_up_pulse())  # recovery completes over one ask
        self.assertEqual(out["lanes"]["x"]["status"], "up")
        self.assertEqual([i["number"] for i in json.loads(self.issues_file.read_text())], [4242])

    def test_a_nonce_on_the_younger_duplicate_refunds_before_it_closes(self):
        # This create committed and lost its reply beside an
        # older racing ask: the nonce-bearing issue is the
        # younger duplicate cleanup closes. The refund must
        # be judged against it before it closes — checking
        # only the survivor would charge the successful
        # create as the third failure and suppress the
        # replacement the budget still allows.
        self.state_dir.mkdir(parents=True)
        (self.state_dir / "state.json").write_text(json.dumps({"lanes": {"x": {
            "phase": "down", "issue": None, "attempts": 3, "clean_runs": 0, "reopens": 0,
            "pending_open": True, "pending_since": "2026-12-16T10:00:00Z",
            "pending_nonce": "aaaaaaaaaaaaaaaa",
            "dup_pending": True, "since": "2026-12-16T10:00:00Z", "recovered_at": None,
            "silent_since": "2026-12-14"}}}))
        self.issues_file.write_text(json.dumps([
            {"number": 4242, "title": "Needs a person: top up the X API credits (X silent since 2026-12-14)",
             "user": "tiny-terminal", "created_at": "2026-12-16T09:59:00Z"},
            {"number": 4243, "title": "Needs a person: top up the X API credits (X silent since 2026-12-14) [oa:aaaaaaaaaaaaaaaa]",
             "user": "tiny-terminal", "created_at": "2026-12-16T10:01:00Z"}]))
        code, out, _ = self.run_tool(x_down_pulse())
        self.assertEqual(code, 0)
        # The oldest ask still stands; only the duplicate closed.
        self.assertEqual([i["number"] for i in json.loads(self.issues_file.read_text())], [4242])
        record = self.state()["lanes"]["x"]
        self.assertEqual((record["phase"], record["issue"], record["attempts"],
                          record["pending_open"], record["dup_pending"]),
                         ("asked", 4242, 2, False, False))
        # The refund was already durable when the close was
        # sent, not saved after it.
        at_close = self.gh_calls("close-issue")[0]["state_at_close"]["lanes"]["x"]
        self.assertEqual((at_close["attempts"], at_close["pending_open"]), (2, False))
        # A person closes the survivor while the lane is still
        # down: the refunded budget allows the one fresh ask.
        self.issues_file.write_text(json.dumps([]))
        code, out, _ = self.run_tool(x_down_pulse())
        self.assertEqual(code, 0)
        self.assertEqual(len(self.gh_calls("open-issue")), 1)
        self.assertEqual(self.state()["lanes"]["x"]["phase"], "asked")

    def test_checkpointed_cleanup_runs_when_pulse_cannot_be_read(self):
        # Pulse fails, so no lane is judged and nothing opens;
        # the owed duplicate cleanup still runs, because its
        # listing needs GitHub, not pulse.
        self.state_dir.mkdir(parents=True)
        (self.state_dir / "state.json").write_text(json.dumps({"lanes": {"x": {
            "phase": "asked", "issue": 4242, "attempts": 0, "clean_runs": 1, "reopens": 0,
            "pending_open": False, "pending_since": None, "dup_pending": True,
            "since": "2026-12-16T10:00:00Z", "recovered_at": None,
            "silent_since": "2026-12-14"}}}))
        self.issues_file.write_text(json.dumps([
            {"number": 4242, "title": "Needs a person: top up the X API credits (X silent since 2026-12-14)",
             "user": "tiny-terminal", "created_at": "2026-12-16T11:59:00Z"},
            {"number": 4243, "title": "Needs a person: top up the X API credits (X silent since 2026-12-14)",
             "user": "tiny-terminal", "created_at": "2026-12-16T12:00:00Z"}]))
        code, out, _ = self.run_tool(x_down_pulse(), FAKE_PULSE_MODE="exit1")
        self.assertEqual(code, 1)
        self.assertEqual(out["lanes"]["x"]["status"], "unknown")
        self.assertEqual([i["number"] for i in json.loads(self.issues_file.read_text())], [4242])
        record = self.state()["lanes"]["x"]
        self.assertEqual((record["dup_pending"], record["clean_runs"]), (False, 0))
        self.assertEqual(len(self.gh_calls("close-issue")), 1)
        self.assertEqual(self.gh_calls("open-issue"), [])

    def test_the_listing_deadline_budgets_for_the_doubled_read(self):
        # Proving absence reads the listing twice; the wait
        # for it must cover the doubled read inside the
        # broker's 300s hand limit, not the 60s a single
        # broker call gets.
        import importlib.util

        spec = importlib.util.spec_from_file_location("outage_asks_run", TOOL)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertGreater(module.LISTING_TIMEOUT, 60)
        self.assertLessEqual(module.LISTING_TIMEOUT, 300)
        # And find_asks really passes it: stub the broker call
        # and read the timeout off the exhaustive listing.
        seen = {}

        def fake_gh_call(verb, body, timeout=None):
            seen["timeout"] = timeout
            seen["body"] = body
            return {"issues": []}, False, False, True, True

        module.gh_call = fake_gh_call
        self.assertEqual(module.find_asks("x", None, "tiny-terminal"), ("absent", []))
        self.assertEqual(seen["timeout"], module.LISTING_TIMEOUT)
        # The listing names its title prefix, so the broker
        # can bound the exhaustive read to the matching set
        # before its answer budget clips it.
        self.assertEqual(seen["body"]["title_prefix"], module.PREFIXES["x"])

    def test_the_refund_is_judged_against_the_listing_that_selects_the_duplicate(self):
        # The first listing shows two non-nonce asks, so no
        # refund is owed against it. Between that listing and
        # reconciliation's fresh one, a person reopens the
        # nonce-bearing issue and closes the other duplicate:
        # the fresh listing selects the nonce-bearing issue
        # for closing, and the refund must be judged (and
        # saved) against that listing before it closes.
        self.state_dir.mkdir(parents=True)
        (self.state_dir / "state.json").write_text(json.dumps({"lanes": {"x": {
            "phase": "down", "issue": None, "attempts": 3, "clean_runs": 0, "reopens": 0,
            "pending_open": True, "pending_since": "2026-12-16T10:00:00Z",
            "pending_nonce": "aaaaaaaaaaaaaaaa",
            "dup_pending": True, "since": "2026-12-16T10:00:00Z", "recovered_at": None,
            "silent_since": "2026-12-14"}}}))
        first = self.home / "issues-first.json"
        first.write_text(json.dumps([
            {"number": 4242, "title": "Needs a person: top up the X API credits (X silent since 2026-12-14)",
             "user": "tiny-terminal", "created_at": "2026-12-16T09:59:00Z"},
            {"number": 4244, "title": "Needs a person: top up the X API credits (X silent since 2026-12-14)",
             "user": "tiny-terminal", "created_at": "2026-12-16T10:02:00Z"}]))
        self.issues_file.write_text(json.dumps([
            {"number": 4242, "title": "Needs a person: top up the X API credits (X silent since 2026-12-14)",
             "user": "tiny-terminal", "created_at": "2026-12-16T09:59:00Z"},
            {"number": 4243, "title": "Needs a person: top up the X API credits (X silent since 2026-12-14) [oa:aaaaaaaaaaaaaaaa]",
             "user": "tiny-terminal", "created_at": "2026-12-16T10:01:00Z"}]))
        code, out, _ = self.run_tool(x_down_pulse(), FAKE_ISSUES_FIRST=str(first))
        self.assertEqual(code, 0)
        self.assertEqual([i["number"] for i in json.loads(self.issues_file.read_text())], [4242])
        record = self.state()["lanes"]["x"]
        self.assertEqual((record["issue"], record["attempts"], record["pending_open"]), (4242, 2, False))
        closes = self.gh_calls("close-issue")
        self.assertEqual([c["body"]["number"] for c in closes], [4243])
        at_close = closes[0]["state_at_close"]["lanes"]["x"]
        self.assertEqual((at_close["attempts"], at_close["pending_open"]), (2, False))
        # The close carries the checkpoint's nonce,
        # and the private recovery file saved before
        # the close holds that same nonce: recovery
        # presents it, and the hand — which kept
        # only its hash — can tell this job's
        # recovery from any other caller naming the
        # same owner. The state checkpoint itself
        # never carries the credential.
        self.assertIsNone(at_close["dup_nonce"])
        self.assertEqual(closes[0]["body"]["recovery_nonce"],
                         closes[0]["recovery_at_close"]["x|4243|4242"])
        self.assertRegex(closes[0]["recovery_at_close"]["x|4243|4242"], r"^[0-9a-f]{32}$")
        # The credential never rode in argv: the
        # close's JSON arrived on stdin.
        self.assertEqual(closes[0]["argv"], ["gh", "close-issue", "-"])

    def test_a_failed_refund_checkpoint_stays_eligible_for_retry(self):
        # The refund's checkpoint fails beside a single
        # standing nonce-bearing ask: the debt must survive
        # for the next run instead of clearing behind the
        # one match, and the retry refunds without closing.
        import importlib.util

        spec = importlib.util.spec_from_file_location("outage_asks_run", TOOL)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        match = {"number": 4242, "title": "Needs a person: top up the X API credits [oa:aaaaaaaaaaaaaaaa]",
                 "user": "tiny-terminal", "created_at": "2026-12-16T10:01:00Z"}
        closes = []

        def fake_gh_call(verb, body, timeout=None):
            if verb == "issues":
                return {"issues": [match]}, False, False, True, True
            closes.append(body)
            return {"closed_issue": body["repo"], "number": body["number"]}, False, False, True, True

        module.gh_call = fake_gh_call
        record = module.fresh_lane()
        record.update(phase="down", attempts=3, pending_open=True,
                      pending_since="2026-12-16T10:00:00Z", pending_nonce="aaaaaaaaaaaaaaaa",
                      dup_pending=True, since="2026-12-16T10:00:00Z")
        errors = []

        def failing_checkpoint():
            raise OSError("disk gone")

        module.cleanup_duplicates("x", record, "tiny-terminal", errors, checkpoint=failing_checkpoint)
        self.assertEqual((record["dup_pending"], record["pending_open"], record["attempts"]), (True, True, 3))
        self.assertEqual(closes, [])
        module.cleanup_duplicates("x", record, "tiny-terminal", errors, checkpoint=lambda: None)
        self.assertEqual((record["dup_pending"], record["pending_open"], record["attempts"]), (False, False, 2))
        self.assertEqual(closes, [])

    def test_a_fresh_singleton_in_reconciliation_still_refunds_the_pending_attempt(self):
        # The first listing showed two other asks, so no
        # refund was owed against it; reconciliation's fresh
        # listing shows only the nonce-bearing issue. The
        # refund must be judged against that singleton
        # before it is returned as the survivor — returning
        # first lets the caller settle the pending attempt
        # against the hand's ledger as `opened`, clearing
        # its identity with all three attempts still charged.
        import importlib.util

        spec = importlib.util.spec_from_file_location("outage_asks_run", TOOL)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        nonce_ask = {"number": 4243, "title": "Needs a person: top up the X API credits [oa:aaaaaaaaaaaaaaaa]",
                     "user": "tiny-terminal", "created_at": "2026-12-16T10:01:00Z"}
        foreign_ask = {"number": 4242, "title": "Needs a person: top up the X API credits",
                       "user": "tiny-terminal", "created_at": "2026-12-16T09:59:00Z"}
        listing = {"issues": [nonce_ask]}
        closes = []

        def fake_gh_call(verb, body, timeout=None):
            if verb == "issues":
                return listing, False, False, True, True
            closes.append(body)
            return {"closed_issue": body["repo"], "number": body["number"]}, False, False, True, True

        module.gh_call = fake_gh_call
        foreign = [(4242, False, module.parse_time("2026-12-16T09:59:00Z"), None),
                   (4244, False, module.parse_time("2026-12-16T10:02:00Z"), None)]

        def pending_record():
            record = module.fresh_lane()
            record.update(phase="down", attempts=3, pending_open=True,
                          pending_since="2026-12-16T10:00:00Z", pending_nonce="aaaaaaaaaaaaaaaa",
                          dup_pending=True, since="2026-12-16T10:00:00Z")
            return record

        record = pending_record()
        kept, _stale, _created, _nonce, closed, _remaining, refund_ok = module.reconcile_duplicates(
            "x", foreign, [], "2026-12-16T10:00:00Z", "tiny-terminal",
            record=record, checkpoint=lambda: None)
        self.assertEqual((kept, refund_ok, record["attempts"], record["pending_open"]),
                         (4243, True, 2, False))
        self.assertEqual((closed, closes), ([], []))
        # A refund checkpoint that fails keeps the debt:
        # refund_ok is False and the pending attempt stands.
        def failing_checkpoint():
            raise OSError("disk gone")

        record = pending_record()
        _kept, _stale, _created, _nonce, _closed, _remaining, refund_ok = module.reconcile_duplicates(
            "x", foreign, [], "2026-12-16T10:00:00Z", "tiny-terminal",
            record=record, checkpoint=failing_checkpoint)
        self.assertEqual((refund_ok, record["attempts"], record["pending_open"]), (False, 3, True))
        # A singleton with no matching nonce refunds
        # nothing and closes nothing.
        listing["issues"] = [foreign_ask]
        record = pending_record()
        kept, _stale, _created, _nonce, closed, _remaining, refund_ok = module.reconcile_duplicates(
            "x", foreign, [], "2026-12-16T10:00:00Z", "tiny-terminal",
            record=record, checkpoint=lambda: None)
        self.assertEqual((kept, refund_ok, record["attempts"], record["pending_open"]),
                         (4242, True, 3, True))
        self.assertEqual((closed, closes), ([], []))

    def test_a_ledger_unwritable_close_is_not_a_window_expiry(self):
        # The hand could not record the close intent
        # (ledger_unwritable): nothing was sent, but the
        # cause is the ledger, not a passed window. The
        # unsent pair clears, cleanup stays pending, and
        # the run does not re-list and retry a fresh window
        # against a ledger that is still unwritable.
        import importlib.util

        spec = importlib.util.spec_from_file_location("outage_asks_run", TOOL)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        asks = [{"number": 4242, "title": "Needs a person: top up the X API credits",
                 "user": "tiny-terminal", "created_at": "2026-12-16T09:59:00Z"},
                {"number": 4243, "title": "Needs a person: top up the X API credits",
                 "user": "tiny-terminal", "created_at": "2026-12-16T10:01:00Z"}]
        calls = {"issues": 0, "close-issue": 0}

        def fake_gh_call(verb, body, timeout=None):
            calls[verb] += 1
            if verb == "issues":
                return {"issues": asks}, False, False, True, True
            return {"close_not_sent": True, "ledger_unwritable": True,
                    "number": body["number"], "survivor": body["survivor"]}, False, False, True, True

        module.gh_call = fake_gh_call
        record = module.fresh_lane()
        record.update(phase="asked", issue=4242, dup_pending=True, since="2026-12-16T10:00:00Z")
        errors = []
        module.cleanup_duplicates("x", record, "tiny-terminal", errors, checkpoint=lambda: None)
        # One cleanup listing and reconciliation's one
        # re-verification listing; no fresh-window retry.
        self.assertEqual(calls, {"issues": 2, "close-issue": 1})
        self.assertEqual((record["dup_pending"], record["dup_undo"]), (True, None))
        self.assertTrue(any("ledger" in error for error in errors), errors)
        self.assertFalse(any("window passed" in error for error in errors), errors)

    def test_an_unreadable_listing_breaks_the_terminal_refusal_streak(self):
        # One terminal refusal, then an unreadable listing:
        # the confirmations are not consecutive, so the
        # streak resets and the pair is retained. Two
        # consecutive terminal refusals still retire it.
        import importlib.util

        spec = importlib.util.spec_from_file_location("outage_asks_run", TOOL)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        mode = {"listing": "unreadable"}

        def fake_gh_call(verb, body, timeout=None):
            if verb == "issues":
                if mode["listing"] == "unreadable":
                    return None, 0, False, True, True
                return {"issues": []}, False, False, True, True
            return {"recovery_terminal": True, "terminal_reason": "foreign_close",
                    "number": body["number"], "survivor": body["survivor"]}, False, False, True, True

        module.gh_call = fake_gh_call
        record = module.fresh_lane()
        record.update(phase="asked", issue=4242, dup_pending=True,
                      dup_undo=4243, dup_survivor=4242, dup_refusals=1,
                      dup_since="2026-12-16T11:55:00Z", dup_until="2026-12-16T12:10:00Z",
                      since="2026-12-16T10:00:00Z")
        module.cleanup_duplicates("x", record, "tiny-terminal", [], checkpoint=lambda: None)
        self.assertEqual((record["dup_refusals"], record["dup_undo"], record["dup_pending"]),
                         (0, 4243, True))
        mode["listing"] = "absent"
        module.cleanup_duplicates("x", record, "tiny-terminal", [], checkpoint=lambda: None)
        self.assertEqual((record["dup_refusals"], record["dup_undo"]), (1, 4243))
        module.cleanup_duplicates("x", record, "tiny-terminal", [], checkpoint=lambda: None)
        self.assertEqual((record["dup_undo"], record["dup_retired"]["reason"]), (None, "foreign_close"))

    def test_the_run_budget_derives_from_the_box_timeout(self):
        # With BOX_TIMEOUT_SECS=120 the box stops the tool
        # at 120 seconds: the run's own deadline must sit
        # inside that (the save margin is then reserved by
        # the call timeouts), not at the 225-second local
        # cap. A box that allows more time, no box value,
        # or an unreadable one keeps the shorter local cap.
        import importlib.util
        import time
        from unittest import mock

        spec = importlib.util.spec_from_file_location("outage_asks_run", TOOL)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        with mock.patch.dict(os.environ, {"BOX_TIMEOUT_SECS": "120"}):
            self.assertEqual(module._run_budget_seconds(), 120)
        with mock.patch.dict(os.environ, {"BOX_TIMEOUT_SECS": "270"}):
            self.assertEqual(module._run_budget_seconds(), module.RUN_BUDGET_SECONDS)
        with mock.patch.dict(os.environ, {"BOX_TIMEOUT_SECS": "soon"}):
            self.assertEqual(module._run_budget_seconds(), module.RUN_BUDGET_SECONDS)
        with mock.patch.dict(os.environ):
            os.environ.pop("BOX_TIMEOUT_SECS", None)
            self.assertEqual(module._run_budget_seconds(), module.RUN_BUDGET_SECONDS)
        # And run() really sets its deadline from it.
        def unreadable_pulse():
            raise module.PulseUnreadable("no pulse in this test")

        module.read_pulse = unreadable_pulse
        with mock.patch.dict(os.environ, {"BOX_TIMEOUT_SECS": "120"}):
            before = time.monotonic()
            self.assertEqual(module.run(dry_run=True), 1)
            self.assertLessEqual(module._RUN_END - before, 120.5)
            self.assertGreaterEqual(module._RUN_END - before, 119)

    def test_lane_order_rotates_across_runs(self):
        # Every lane down: the first lane to list rotates
        # across runs, so a lane whose listing eats the
        # run budget cannot starve the others' searches
        # run after run.
        fixture = pulse(x=x_section("2026-12-14"),
                        failing=[{"job": "teeny.tick", "failed_runs": 3,
                                  "last_error": "refused: x_paused (402)"}],
                        receipts={"job": "receipts", "last": "error",
                                  "last_at": "2026-12-16T10:00:00Z", "runs": 3, "failed": 3,
                                  "last_failures": [{"at": "2026-12-16T10:00:00Z"},
                                                    {"at": "2026-12-16T08:00:00Z"}]},
                        followers={"moltbook.karma": {"from": 10, "to": 14}},
                        moltbook={"posts": [], "landed_posts": 0,
                                  "comments": {"made": 0, "by_status": {}}})
        first_prefixes = []
        for _run in range(3):
            self.gh_log.write_text("")
            code, out, _ = self.run_tool(fixture)
            self.assertEqual(code, 0)
            first_prefixes.append(self.gh_calls("issues")[0]["body"]["title_prefix"])
        self.assertEqual(first_prefixes,
                         ["Needs a person: top up the X API credits",
                          "Needs a person: find the secrets/ key my receipts match (see #1046)",
                          "Needs a person: run hands/moltbook unlock"])

    def test_a_checkpointed_close_is_recovered_instead_of_read_as_acknowledged(self):
        # An earlier close lost its answer after committing,
        # and the survivor closed too: both asks are gone,
        # but the checkpoint names the pair. Recovery reopens
        # the target; the replacement allowance is not spent
        # and the closure is not read as acknowledgement.
        self.state_dir.mkdir(parents=True)
        (self.state_dir / "state.json").write_text(json.dumps({"lanes": {"x": {
            "phase": "asked", "issue": 4242, "attempts": 1, "clean_runs": 0, "reopens": 0,
            "pending_open": False, "pending_since": None, "dup_pending": True,
            "dup_undo": 4243, "dup_survivor": 4242,
            "since": "2026-12-16T10:00:00Z", "recovered_at": None,
            "silent_since": "2026-12-14"}}}))
        self.issues_file.write_text(json.dumps([]))
        code, out, _ = self.run_tool(x_down_pulse())
        self.assertEqual(code, 0)
        closes = self.gh_calls("close-issue")
        self.assertEqual(len(closes), 1)
        self.assertEqual(closes[0]["body"].get("reopen_owed"), True)
        self.assertEqual([i["number"] for i in json.loads(self.issues_file.read_text())], [4243])
        record = self.state()["lanes"]["x"]
        self.assertEqual((record["phase"], record["issue"], record["reopens"],
                          record["dup_pending"], record["dup_undo"]),
                         ("asked", 4243, 0, False, None))
        self.assertEqual(self.gh_calls("open-issue"), [])

    def test_a_different_open_ask_does_not_clear_a_checkpointed_undo(self):
        # The recorded survivor disappeared and a
        # different matching ask stands open: that ask
        # proves nothing about this pair, so the undo
        # obligation is not discarded on its word — the
        # hand's named-survivor check runs (reopen_owed),
        # reopens the owed target, and only then does
        # ordinary duplicate cleanup settle the lane.
        self.state_dir.mkdir(parents=True)
        (self.state_dir / "state.json").write_text(json.dumps({"lanes": {"x": {
            "phase": "asked", "issue": 4242, "attempts": 1, "clean_runs": 0, "reopens": 0,
            "pending_open": False, "pending_since": None, "dup_pending": True,
            "dup_undo": 4243, "dup_survivor": 4242,
            "dup_since": "2026-12-16T11:55:00Z", "dup_until": "2026-12-16T12:10:00Z",
            "dup_nonce": "0123456789abcdef0123456789abcdef",
            "since": "2026-12-16T10:00:00Z", "recovered_at": None,
            "silent_since": "2026-12-14"}}}))
        self.issues_file.write_text(json.dumps(
            [{"number": 4244, "title": "Needs a person: top up the X API credits (X silent since 2026-12-14)",
              "user": "tiny-terminal", "created_at": "2026-12-16T11:00:00Z"}]))
        code, out, _ = self.run_tool(x_down_pulse())
        self.assertEqual(code, 0)
        recoveries = [c for c in self.gh_calls("close-issue") if c["body"].get("reopen_owed")]
        self.assertEqual(len(recoveries), 1)
        self.assertEqual((recoveries[0]["body"]["number"], recoveries[0]["body"]["survivor"]), (4243, 4242))
        # The recovery presents the checkpoint's
        # nonce: the hand kept only its hash, so
        # holding the checkpoint — not merely
        # naming its owner — is what entitles
        # this recovery to undo the close.
        self.assertEqual(recoveries[0]["body"]["recovery_nonce"],
                         "0123456789abcdef0123456789abcdef")
        record = self.state()["lanes"]["x"]
        self.assertEqual((record["issue"], record["dup_undo"], record["dup_pending"]), (4244, None, False))

    def test_the_recovery_nonce_lives_outside_the_state_checkpoint(self):
        # A state an older build saved with the
        # nonce inline: the run still recovers with
        # it, and its saves move the credential to
        # the private recovery file — the state
        # checkpoint a reader of the shared state
        # holds never contains it, and the recovery
        # file stands at 0600 in the tool's own
        # folder.
        import stat

        self.state_dir.mkdir(parents=True)
        (self.state_dir / "state.json").write_text(json.dumps({"lanes": {"x": {
            "phase": "asked", "issue": 4242, "attempts": 1, "clean_runs": 0, "reopens": 0,
            "pending_open": False, "pending_since": None, "dup_pending": True,
            "dup_undo": 4243, "dup_survivor": 4242,
            "dup_since": "2026-12-16T11:55:00Z", "dup_until": "2026-12-16T12:10:00Z",
            "dup_nonce": "0123456789abcdef0123456789abcdef",
            "since": "2026-12-16T10:00:00Z", "recovered_at": None,
            "silent_since": "2026-12-14"}}}))
        self.issues_file.write_text(json.dumps(
            [{"number": 4244, "title": "Needs a person: top up the X API credits (X silent since 2026-12-14)",
              "user": "tiny-terminal", "created_at": "2026-12-16T11:00:00Z"}]))
        code, out, _ = self.run_tool(x_down_pulse())
        self.assertEqual(code, 0)
        recoveries = [c for c in self.gh_calls("close-issue") if c["body"].get("reopen_owed")]
        self.assertEqual(recoveries[0]["body"]["recovery_nonce"],
                         "0123456789abcdef0123456789abcdef")
        self.assertNotIn("0123456789abcdef0123456789abcdef",
                         (self.state_dir / "state.json").read_text())
        recovery = self.state_dir / "recovery.json"
        self.assertEqual(stat.S_IMODE(recovery.stat().st_mode), 0o600)

    def test_a_cleared_pair_keeps_its_credential_until_the_checkpoint_commits(self):
        # The save that clears a pair must not drop
        # its credential before the cleared state is
        # durable: simulate the stop between the two
        # replacements by failing the state write
        # after the recovery write, and the pair on
        # disk still proves itself on the next run.
        import importlib.util

        spec = importlib.util.spec_from_file_location("outage_asks_run", TOOL)
        run = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(run)
        self.state_dir.mkdir(parents=True)
        path = self.state_dir / "state.json"
        nonce = "0123456789abcdef0123456789abcdef"
        pair = {"phase": "asked", "issue": 4242, "attempts": 1, "clean_runs": 0,
                "reopens": 0, "pending_open": False, "pending_since": None,
                "dup_pending": True, "dup_undo": 4243, "dup_survivor": 4242,
                "dup_since": "2026-12-16T11:55:00Z", "dup_until": "2026-12-16T12:10:00Z",
                "dup_nonce": nonce, "since": "2026-12-16T10:00:00Z",
                "recovered_at": None, "silent_since": "2026-12-14"}
        run.save_state(path, {"lanes": {"x": dict(pair)}})
        cleared = dict(pair, dup_undo=None, dup_survivor=None, dup_nonce=None,
                       dup_pending=False)
        real_replace = Path.replace

        def stopped(self_path, target):
            if self_path.name.startswith(".state-"):
                raise OSError("stopped between the replacements")
            return real_replace(self_path, target)

        Path.replace = stopped
        try:
            with self.assertRaises(OSError):
                run.save_state(path, {"lanes": {"x": cleared}})
        finally:
            Path.replace = real_replace
        # The committed checkpoint still names the
        # pair, and its credential survived the
        # interrupted save beside it.
        import datetime as dt

        state, rebuilt = run.load_state(
            path, dt.datetime(2026, 12, 16, tzinfo=dt.timezone.utc))
        self.assertFalse(rebuilt)
        self.assertEqual(state["lanes"]["x"]["dup_undo"], 4243)
        self.assertEqual(state["lanes"]["x"]["dup_nonce"], nonce)
        # A completed save then prunes the credential
        # the new checkpoint no longer names.
        run.save_state(path, {"lanes": {"x": cleared}})
        self.assertEqual(json.loads((self.state_dir / "recovery.json").read_text()), {})

    def test_saving_never_uses_path_chmod(self):
        # The jail refuses path-based chmod even on
        # the tool's own files: a save must hold its
        # 0600 modes through fchmod on the open
        # descriptor alone.
        import importlib.util

        spec = importlib.util.spec_from_file_location("outage_asks_run", TOOL)
        run = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(run)
        self.state_dir.mkdir(parents=True)
        path = self.state_dir / "state.json"
        real_chmod = os.chmod

        def refused(*args, **kwargs):
            raise PermissionError("path chmod refused by the jail")

        os.chmod = refused
        try:
            run.save_state(path, {"lanes": {"x": {
                "phase": "down", "issue": None, "attempts": 0, "clean_runs": 0,
                "reopens": 0, "pending_open": False, "pending_since": None,
                "dup_pending": True, "dup_undo": 4243, "dup_survivor": 4242,
                "dup_nonce": "0123456789abcdef0123456789abcdef",
                "since": None, "recovered_at": None, "silent_since": None}}})
        finally:
            os.chmod = real_chmod
        import stat
        self.assertEqual(stat.S_IMODE((self.state_dir / "recovery.json").stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    def test_a_reopen_beside_another_ask_keeps_cleanup_pending(self):
        # Recovery reopens the owed target while a different
        # matching ask stands: two asks now stand, so the
        # duplicate cleanup the reopen just created stays
        # owed until a fresh listing reconciles them — the
        # reopen itself must not clear `dup_pending`.
        self.state_dir.mkdir(parents=True)
        (self.state_dir / "state.json").write_text(json.dumps({"lanes": {"x": {
            "phase": "asked", "issue": 4242, "attempts": 1, "clean_runs": 0, "reopens": 0,
            "pending_open": False, "pending_since": None, "dup_pending": True,
            "dup_undo": 4243, "dup_survivor": 4242,
            "dup_since": "2026-12-16T11:55:00Z", "dup_until": "2026-12-16T12:10:00Z",
            "since": "2026-12-16T10:00:00Z", "recovered_at": None,
            "silent_since": "2026-12-14"}}}))
        self.issues_file.write_text(json.dumps(
            [{"number": 4244, "title": "Needs a person: top up the X API credits (X silent since 2026-12-14)",
              "user": "tiny-terminal", "created_at": "2026-12-16T11:00:00Z"}]))
        code, out, _ = self.run_tool(all_up_pulse())
        self.assertEqual(code, 0)
        recoveries = [c for c in self.gh_calls("close-issue") if c["body"].get("reopen_owed")]
        self.assertEqual(len(recoveries), 1)
        record = self.state()["lanes"]["x"]
        self.assertEqual(record["dup_undo"], None)
        # Both asks stand and cleanup is still owed; the
        # next run's listing settles the pair.
        self.assertEqual(sorted(i["number"] for i in json.loads(self.issues_file.read_text())),
                         [4243, 4244])
        self.assertTrue(record["dup_pending"])
        code, out, _ = self.run_tool(all_up_pulse())
        self.assertEqual(code, 0)
        self.assertEqual([i["number"] for i in json.loads(self.issues_file.read_text())], [4244])
        self.assertFalse(self.state()["lanes"]["x"]["dup_pending"])

    def _seed_pair(self, **extra):
        self.state_dir.mkdir(parents=True, exist_ok=True)
        lane = {"phase": "asked", "issue": 4242, "attempts": 1, "clean_runs": 0, "reopens": 0,
                "pending_open": False, "pending_since": None, "dup_pending": True,
                "dup_undo": 4243, "dup_survivor": 4242,
                "dup_since": "2026-12-16T11:55:00Z", "dup_until": "2026-12-16T12:10:00Z",
                "dup_nonce": "0123456789abcdef0123456789abcdef",
                "since": "2026-12-16T10:00:00Z", "recovered_at": None,
                "silent_since": "2026-12-14"}
        lane.update(extra)
        (self.state_dir / "state.json").write_text(json.dumps({"lanes": {"x": lane}}))

    def _ask(self, number, created="2026-12-16T11:59:00Z"):
        return {"number": number,
                "title": "Needs a person: top up the X API credits (X silent since 2026-12-14)",
                "user": "tiny-terminal", "created_at": created}

    def test_an_unverified_post_close_result_keeps_the_checkpoint_and_witness(self):
        # The close PATCH lands but its reply cannot
        # verify the target: classification_changed +
        # close_unconfirmed + target_unverified is a
        # post-close result, so the checkpointed pair
        # (and the PATCH witness) stays for recovery
        # instead of clearing as a pre-close refusal.
        self.state_dir.mkdir(parents=True)
        (self.state_dir / "state.json").write_text(json.dumps({"lanes": {"x": {
            "phase": "asked", "issue": 4242, "attempts": 0, "clean_runs": 0, "reopens": 0,
            "pending_open": False, "pending_since": None, "dup_pending": True,
            "since": "2026-12-16T10:00:00Z", "recovered_at": None,
            "silent_since": "2026-12-14"}}}))
        self.issues_file.write_text(json.dumps(
            [self._ask(4242), self._ask(4243, "2026-12-16T12:00:00Z")]))
        code, out, _ = self.run_tool(x_down_pulse(), FAKE_CLOSE="target_unverified")
        self.assertEqual(code, 0)
        record = self.state()["lanes"]["x"]
        self.assertEqual((record["dup_pending"], record["dup_undo"]), (True, 4243))
        self.assertEqual(record["dup_witness"],
                         {"target": 4243,
                          "witness_title": "Needs a person: top up the X API credits (X silent since 2026-12-14)",
                          "witness_closed_at": "2026-12-16T12:01:00Z"})

    def test_a_standing_survivor_is_confirmed_through_the_hand(self):
        # The survivor stands listed and the owed
        # target is closed: the pair clears only on
        # the hand's read of the target (already_closed),
        # with the checkpointed witness presented —
        # never on the survivor's listing alone.
        self._seed_pair(dup_witness={"target": 4243,
                                     "witness_title": "repurposed by an operator",
                                     "witness_closed_at": "2026-12-16T12:01:00Z"})
        self.issues_file.write_text(json.dumps([self._ask(4242)]))
        code, out, _ = self.run_tool(x_down_pulse())
        self.assertEqual(code, 0)
        recoveries = [c for c in self.gh_calls("close-issue") if c["body"].get("reopen_owed")]
        self.assertEqual(len(recoveries), 1)
        self.assertEqual((recoveries[0]["body"]["witness_title"],
                          recoveries[0]["body"]["witness_closed_at"]),
                         ("repurposed by an operator", "2026-12-16T12:01:00Z"))
        record = self.state()["lanes"]["x"]
        self.assertEqual((record["dup_undo"], record["dup_witness"]), (None, None))

    def test_an_incomplete_witness_is_not_presented_to_the_hand(self):
        # A checkpoint from before the witness pair
        # rule holds a title with no stamp: it names
        # nothing the hand can attribute, so recovery
        # presents no witness and the pair settles on
        # the ordinary attribution checks instead of
        # looping on a witness the broker refuses.
        self._seed_pair(dup_witness={"target": 4243,
                                     "witness_title": "repurposed by an operator"})
        self.issues_file.write_text(json.dumps([self._ask(4242)]))
        code, out, _ = self.run_tool(x_down_pulse())
        self.assertEqual(code, 0)
        recoveries = [c for c in self.gh_calls("close-issue") if c["body"].get("reopen_owed")]
        self.assertEqual(len(recoveries), 1)
        self.assertNotIn("witness_title", recoveries[0]["body"])
        self.assertNotIn("witness_closed_at", recoveries[0]["body"])
        record = self.state()["lanes"]["x"]
        self.assertEqual((record["dup_undo"], record["dup_witness"]), (None, None))

    def test_a_failed_reopen_beside_a_standing_survivor_keeps_the_pair(self):
        # Two runs: the survivor stands listed both
        # times and the hand's reopen fails both
        # times. The pair stays owed and the hand is
        # consulted on every run — the survivor's
        # listing never clears it locally.
        self._seed_pair()
        self.issues_file.write_text(json.dumps([self._ask(4242)]))
        for _ in range(2):
            code, out, _ = self.run_tool(x_down_pulse(), FAKE_CLOSE="reopen_fail")
            self.assertEqual(code, 0)
            record = self.state()["lanes"]["x"]
            self.assertEqual((record["dup_pending"], record["dup_undo"]), (True, 4243))
        recoveries = [c for c in self.gh_calls("close-issue") if c["body"].get("reopen_owed")]
        self.assertEqual(len(recoveries), 2)

    def test_an_operator_handoff_keeps_the_pair_without_retiring(self):
        # The hand hands the pair to an operator (the
        # repurposed target stands open under the
        # witness title): the pair stays owed, the
        # handoff is recorded, and no refusal counts
        # toward retirement.
        self._seed_pair(dup_witness={"target": 4243,
                                     "witness_title": "repurposed by an operator",
                                     "witness_closed_at": "2026-12-16T12:01:00Z"},
                        dup_refusals=1)
        self.issues_file.write_text(json.dumps([self._ask(4242)]))
        code, out, _ = self.run_tool(x_down_pulse(), FAKE_CLOSE="handoff")
        self.assertEqual(code, 0)
        record = self.state()["lanes"]["x"]
        self.assertEqual((record["dup_undo"], record["dup_handoff"], record["dup_refusals"]),
                         (4243, True, 0))
        self.assertTrue(any("handed to an operator" in e for e in out["errors"]), out)

    def test_a_left_open_acknowledgment_releases_the_pair(self):
        # The operator left the repurposed ask open
        # under its new title: the pair releases,
        # the handoff clears, and the still-down
        # lane files its replacement ask this run.
        self._seed_pair(dup_witness={"target": 4243,
                                     "witness_title": "repurposed by an operator",
                                     "witness_closed_at": "2026-12-16T12:01:00Z"},
                        dup_handoff=True)
        self.issues_file.write_text(json.dumps([self._ask(4242)]))
        code, out, _ = self.run_tool(x_down_pulse(), FAKE_CLOSE="left_open")
        self.assertEqual(code, 0)
        record = self.state()["lanes"]["x"]
        self.assertEqual((record["dup_undo"], record["dup_handoff"]), (None, None))
        self.assertTrue(any("stands open under its new title" in e for e in out["errors"]), out)
        self.assertTrue(any("pair is released" in e for e in out["errors"]), out)

    def test_a_left_open_settlement_is_not_read_as_acknowledged(self):
        # The operator settled the repurposed
        # issue, not the lane: with the pair
        # released and no matching ask standing,
        # the still-down lane files a fresh ask
        # instead of the missing ask being read
        # as the person's acknowledgement (the
        # lane had already spent its one reopen).
        self._seed_pair(dup_witness={"target": 4243,
                                     "witness_title": "repurposed by an operator",
                                     "witness_closed_at": "2026-12-16T12:01:00Z"},
                        dup_handoff=True, reopens=1)
        self.issues_file.write_text(json.dumps([]))
        code, out, _ = self.run_tool(x_down_pulse(), FAKE_CLOSE="left_open")
        self.assertEqual(code, 0)
        record = self.state()["lanes"]["x"]
        self.assertNotEqual(record["phase"], "acknowledged")
        self.assertEqual(record["dup_retired"]["reason"], "operator_left_open")
        self.assertEqual(record["reopens"], 1)
        self.assertEqual(record["phase"], "asked")

    def test_a_left_open_settlement_with_a_spent_budget_stops_at_ask_failed(self):
        # The failed-open budget belongs to the
        # outage: a left-open settlement does not
        # refill it, so a spent lane stops at
        # ask_failed instead of filing or being
        # read as acknowledged.
        self._seed_pair(dup_witness={"target": 4243,
                                     "witness_title": "repurposed by an operator",
                                     "witness_closed_at": "2026-12-16T12:01:00Z"},
                        dup_handoff=True, reopens=1, attempts=99)
        self.issues_file.write_text(json.dumps([]))
        code, out, _ = self.run_tool(x_down_pulse(), FAKE_CLOSE="left_open")
        self.assertEqual(code, 0)
        record = self.state()["lanes"]["x"]
        self.assertEqual(record["phase"], "ask_failed")

    def test_a_reopen_witness_is_presented_and_the_handoff_keeps_it(self):
        # An earlier undo reopened the target and
        # its compensating close is still owed: the
        # checkpointed reopen witness rides the
        # recovery to the hand, and the handoff
        # keeps the pair — reopen witness included —
        # instead of retiring over the open state.
        self._seed_pair(dup_reopen_witness={"target": 4243,
                                            "reopen_witness_title": "repurposed by an operator",
                                            "reopen_witness_updated_at": "2026-12-16T12:02:00Z"})
        self.issues_file.write_text(json.dumps([self._ask(4242)]))
        code, out, _ = self.run_tool(x_down_pulse(), FAKE_CLOSE="handoff")
        self.assertEqual(code, 0)
        recoveries = [c for c in self.gh_calls("close-issue") if c["body"].get("reopen_owed")]
        self.assertEqual(len(recoveries), 1)
        self.assertEqual((recoveries[0]["body"]["reopen_witness_title"],
                          recoveries[0]["body"]["reopen_witness_updated_at"]),
                         ("repurposed by an operator", "2026-12-16T12:02:00Z"))
        record = self.state()["lanes"]["x"]
        self.assertEqual((record["dup_undo"], record["dup_handoff"]), (4243, True))
        self.assertEqual(record["dup_reopen_witness"]["target"], 4243)

    def test_a_failed_recovery_keeps_the_obligation_and_spends_nothing(self):
        # Recovery itself fails this run: the obligation
        # stays checkpointed, the missing ask is not read as
        # acknowledged, and no replacement opens.
        self.state_dir.mkdir(parents=True)
        (self.state_dir / "state.json").write_text(json.dumps({"lanes": {"x": {
            "phase": "asked", "issue": 4242, "attempts": 1, "clean_runs": 0, "reopens": 0,
            "pending_open": False, "pending_since": None, "dup_pending": True,
            "dup_undo": 4243, "dup_survivor": 4242,
            "since": "2026-12-16T10:00:00Z", "recovered_at": None,
            "silent_since": "2026-12-14"}}}))
        self.issues_file.write_text(json.dumps([]))
        code, out, _ = self.run_tool(x_down_pulse(), FAKE_CLOSE="reopen_fail")
        self.assertEqual(code, 0)
        record = self.state()["lanes"]["x"]
        self.assertEqual((record["phase"], record["reopens"], record["dup_pending"], record["dup_undo"]),
                         ("asked", 0, True, 4243))
        self.assertEqual(self.gh_calls("open-issue"), [])

    def test_an_unconfirmed_cleanup_reopen_keeps_the_pair(self):
        # Cleanup's reopen lands but its undo is
        # unconfirmed against the ask's
        # classification: the pair stays owed and
        # the unconfirmed issue is not adopted as
        # the lane's ask. The answer is transient,
        # so the refusal count resets — retirement
        # needs consecutive terminal confirmations,
        # and a transient failure between two must
        # not retire the pair on nonconsecutive
        # ones. The report names the confirmed
        # reopen apart from the unconfirmed undo.
        self.state_dir.mkdir(parents=True)
        (self.state_dir / "state.json").write_text(json.dumps({"lanes": {"x": {
            "phase": "asked", "issue": 4242, "attempts": 1, "clean_runs": 0, "reopens": 0,
            "pending_open": False, "pending_since": None, "dup_pending": True,
            "dup_undo": 4243, "dup_survivor": 4242, "dup_refusals": 1,
            "since": "2026-12-16T10:00:00Z", "recovered_at": None,
            "silent_since": "2026-12-14"}}}))
        self.issues_file.write_text(json.dumps([]))
        code, out, _ = self.run_tool(x_down_pulse(), FAKE_CLOSE="reopen_unconfirmed_cleanup")
        self.assertEqual(code, 0)
        record = self.state()["lanes"]["x"]
        self.assertEqual((record["issue"], record["dup_undo"], record["dup_survivor"]),
                         (4242, 4243, 4242))
        self.assertEqual(record["dup_refusals"], 0)
        self.assertTrue(any("reopened, but its undo is unconfirmed" in e
                            for e in out["errors"]), out)

    def test_recovery_names_the_checkpoint_window_to_the_hand(self):
        # Both asks closed after a checkpointed duplicate
        # close: recovery through the broker names the exact
        # window that close was sent in, so the hand can tie
        # its undo to that close and no later one.
        self.state_dir.mkdir(parents=True)
        (self.state_dir / "state.json").write_text(json.dumps({"lanes": {"x": {
            "phase": "asked", "issue": 4242, "attempts": 1, "clean_runs": 0, "reopens": 0,
            "pending_open": False, "pending_since": None, "dup_pending": True,
            "dup_undo": 4243, "dup_survivor": 4242,
            "dup_since": "2026-12-16T11:55:00Z", "dup_until": "2026-12-16T12:10:00Z",
            "since": "2026-12-16T10:00:00Z", "recovered_at": None,
            "silent_since": "2026-12-14"}}}))
        self.issues_file.write_text(json.dumps([]))
        code, out, _ = self.run_tool(x_down_pulse())
        self.assertEqual(code, 0)
        closes = self.gh_calls("close-issue")
        self.assertEqual(len(closes), 1)
        self.assertEqual((closes[0]["body"].get("close_not_before"),
                          closes[0]["body"].get("close_not_after")),
                         ("2026-12-16T11:55:00Z", "2026-12-16T12:10:00Z"))
        record = self.state()["lanes"]["x"]
        self.assertEqual((record["issue"], record["dup_undo"], record["dup_until"], record["dup_refusals"]),
                         (4243, None, None, 0))

    def test_a_terminally_refused_recovery_retires_and_a_fresh_ask_opens(self):
        # A person closed the duplicate under their own
        # login and the survivor is gone: the hand refuses
        # recovery terminally. One confirmation keeps the
        # obligation, an ambiguous failure resets the count,
        # and two consecutive confirmations retire the pair
        # — recorded with its reason — so the lane asks
        # fresh instead of blocking behind a close nothing
        # may undo.
        self.state_dir.mkdir(parents=True)
        (self.state_dir / "state.json").write_text(json.dumps({"lanes": {"x": {
            "phase": "asked", "issue": 4242, "attempts": 1, "clean_runs": 0, "reopens": 0,
            "pending_open": False, "pending_since": None, "dup_pending": True,
            "dup_undo": 4243, "dup_survivor": 4242,
            "dup_since": "2026-12-16T11:55:00Z", "dup_until": "2026-12-16T12:10:00Z",
            "since": "2026-12-16T10:00:00Z", "recovered_at": None,
            "silent_since": "2026-12-14"}}}))
        self.issues_file.write_text(json.dumps([]))
        code, out, _ = self.run_tool(x_down_pulse(), FAKE_CLOSE="terminal_refusal")
        self.assertEqual(code, 0)
        record = self.state()["lanes"]["x"]
        self.assertEqual((record["dup_undo"], record["dup_refusals"], record["dup_pending"]),
                         (4243, 1, True))
        self.assertEqual(self.gh_calls("open-issue"), [])
        code, out, _ = self.run_tool(x_down_pulse(), FAKE_CLOSE="reopen_fail")
        self.assertEqual(code, 0)
        record = self.state()["lanes"]["x"]
        self.assertEqual((record["dup_undo"], record["dup_refusals"]), (4243, 0))
        self.assertEqual(self.gh_calls("open-issue"), [])
        code, out, _ = self.run_tool(x_down_pulse(), FAKE_CLOSE="terminal_refusal")
        self.assertEqual(code, 0)
        record = self.state()["lanes"]["x"]
        self.assertEqual((record["dup_undo"], record["dup_refusals"]), (4243, 1))
        code, out, _ = self.run_tool(x_down_pulse(), FAKE_CLOSE="terminal_refusal")
        self.assertEqual(code, 0)
        record = self.state()["lanes"]["x"]
        self.assertEqual((record["dup_undo"], record["dup_pending"], record["phase"]),
                         (None, False, "asked"))
        self.assertEqual((record["dup_retired"]["target"], record["dup_retired"]["reason"]),
                         (4243, "foreign_close"))
        self.assertEqual(len(self.gh_calls("open-issue")), 1)
        self.assertEqual(out["opened"], [record["issue"]])

    def test_a_restore_owed_recovery_replaces_the_ask_without_reopening(self):
        # The hand proved the standing closure can
        # never be attributed to this tool's close
        # (restore_owed): the pair retires at once —
        # the proof is permanent, not a count of
        # confirmations — and the still-down lane
        # files a replacement ask in the same run.
        # The unattributed target is never reopened:
        # no recovery answer claims a reopen, and the
        # standing ask afterwards is the fresh one.
        self.state_dir.mkdir(parents=True)
        (self.state_dir / "state.json").write_text(json.dumps({"lanes": {"x": {
            "phase": "asked", "issue": 4242, "attempts": 1, "clean_runs": 0, "reopens": 1,
            "pending_open": False, "pending_since": None, "dup_pending": True,
            "dup_undo": 4243, "dup_survivor": 4242,
            "dup_since": "2026-12-16T11:55:00Z", "dup_until": "2026-12-16T12:10:00Z",
            "since": "2026-12-16T10:00:00Z", "recovered_at": None,
            "silent_since": "2026-12-14"}}}))
        self.issues_file.write_text(json.dumps([]))
        code, out, _ = self.run_tool(x_down_pulse(), FAKE_CLOSE="restore_refusal")
        self.assertEqual(code, 0)
        record = self.state()["lanes"]["x"]
        self.assertEqual((record["dup_undo"], record["dup_pending"]), (None, False))
        self.assertEqual((record["dup_retired"]["target"], record["dup_retired"]["reason"]),
                         (4243, "restore_replacement"))
        recoveries = [c for c in self.gh_calls("close-issue") if c["body"].get("reopen_owed")]
        self.assertEqual(len(recoveries), 1)
        self.assertEqual(len(self.gh_calls("open-issue")), 1)
        self.assertEqual(out["opened"], [record["issue"]])
        self.assertNotEqual(record["issue"], 4243)

    def test_a_restore_retirement_keeps_cleanup_owed_beside_another_ask(self):
        # The restore proof retires this pair, but an
        # unrelated matching ask still stands beside
        # the survivor: retiring the pair settles
        # only the pair, so duplicate cleanup stays
        # owed (dup_pending) for the next run's
        # cleanup instead of reading as settled.
        self.state_dir.mkdir(parents=True)
        (self.state_dir / "state.json").write_text(json.dumps({"lanes": {"x": {
            "phase": "asked", "issue": 4242, "attempts": 1, "clean_runs": 0, "reopens": 1,
            "pending_open": False, "pending_since": None, "dup_pending": True,
            "dup_undo": 4243, "dup_survivor": 4242,
            "dup_since": "2026-12-16T11:55:00Z", "dup_until": "2026-12-16T12:10:00Z",
            "since": "2026-12-16T10:00:00Z", "recovered_at": None,
            "silent_since": "2026-12-14"}}}))
        # The recorded survivor is gone, but two
        # unrelated matching asks stand: the hand's
        # restore proof still retires the pair, and
        # the two standing asks keep cleanup owed.
        self.issues_file.write_text(json.dumps([
            {"number": 4244, "title": "Needs a person: top up the X API credits (X silent since 2026-12-14)",
             "user": "tiny-terminal", "created_at": "2026-12-16T12:01:00Z"},
            {"number": 4245, "title": "Needs a person: top up the X API credits (X silent since 2026-12-14)",
             "user": "tiny-terminal", "created_at": "2026-12-16T12:02:00Z"}]))
        # A clean pulse: the lane recovered, so no
        # replacement files this run and the owed
        # cleanup is the only thing left standing —
        # dup_pending must still be True at the end
        # of the run, not cleared by the retirement.
        code, out, _ = self.run_tool(all_up_pulse(), FAKE_CLOSE="restore_refusal")
        self.assertEqual(code, 0)
        record = self.state()["lanes"]["x"]
        self.assertEqual(record["dup_undo"], None)
        self.assertTrue(record["dup_pending"])
        self.assertEqual((record["dup_retired"]["target"], record["dup_retired"]["reason"]),
                         (4243, "restore_replacement"))
        self.assertEqual(self.gh_calls("open-issue"), [])

    def test_every_github_call_runs_inside_the_run_deadline(self):
        # Subsequent calls inherit the remaining deadline,
        # not an independent 60s: a call is capped to what
        # is left after the save margin, and once only the
        # margin remains no call starts at all.
        import importlib.util

        spec = importlib.util.spec_from_file_location("outage_asks_run", TOOL)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        seen = {}

        class Done:
            stdout = json.dumps({"status": "ok", "result": {"number": 1}})

        def fake_run(argv, **kwargs):
            seen["timeout"] = kwargs["timeout"]
            return Done()

        from unittest import mock

        with mock.patch.object(module.subprocess, "run", fake_run):
            module._RUN_END = module.time.monotonic() + 100
            result, _, _, _, _ = module.gh_call("open-issue", {"repo": "tiny-terminal/brain"})
            self.assertEqual(result, {"number": 1})
            self.assertLessEqual(seen["timeout"], 60)
            module._RUN_END = module.time.monotonic() + 30
            module.gh_call("close-issue", {"repo": "tiny-terminal/brain"}, timeout=240)
            self.assertLessEqual(seen["timeout"], 20)
            self.assertGreater(seen["timeout"], 19)
            module._RUN_END = module.time.monotonic() + 5
            seen.clear()
            self.assertEqual(module.gh_call("open-issue", {"repo": "tiny-terminal/brain"}),
                             (None, 0, False, False, False))
            self.assertEqual(seen, {})

    def test_a_create_the_deadline_prevents_from_starting_charges_no_attempt(self):
        # Caller level: the absence listing finishes with
        # time to spare, but the write-ahead checkpoint
        # consumes the rest of the call budget. The create
        # is never sent, so the pre-counted attempt and the
        # pending marks are restored (and the restoration
        # checkpointed) instead of the lane going
        # `ask_failed` on its third "failure".
        import importlib.util
        from unittest import mock

        spec = importlib.util.spec_from_file_location("outage_asks_run", TOOL)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        verbs = []

        class Done:
            def __init__(self, result):
                self.stdout = json.dumps({"status": "ok", "result": result})

        def fake_run(argv, **kwargs):
            verbs.append(argv[2])
            return Done({"issues": []})

        saves = []

        def checkpoint():
            saves.append((record["attempts"], record["pending_open"]))
            module._RUN_END = module.time.monotonic() + 5  # only the save margin remains

        record = module.fresh_lane()
        record.update(phase="down", attempts=2, since="2026-12-16T10:00:00Z",
                      silent_since="2026-12-14")
        errors, opened = [], []
        with mock.patch.object(module.subprocess, "run", fake_run):
            module._RUN_END = module.time.monotonic() + 3600
            outcome = module.try_ask("x", record, "x is silent", {}, "tiny-terminal",
                                     errors, opened, checkpoint=checkpoint,
                                     at=module.parse_time("2026-12-16T12:00:00Z"))
        self.assertEqual(outcome, "not_started")
        self.assertEqual(verbs, ["issues"])  # the create was never sent
        self.assertEqual((record["attempts"], record["pending_open"], record["phase"]),
                         (2, False, "down"))
        self.assertEqual(record["pending_nonce"], None)
        self.assertEqual(opened, [])
        # Write-ahead save carried the pre-count; the
        # restoration save carries it back.
        self.assertEqual(saves, [(3, True), (2, False)])
        self.assertTrue(any("not started" in error for error in errors))

    def test_a_create_refused_unsent_past_its_deadline_charges_no_attempt(self):
        # Caller level: the create carries `not_after` (the
        # pending window's end) and the hand answers
        # `open_not_sent` — it queued past its deadline.
        # Nothing landed, definitively, so the pre-counted
        # attempt is restored and the lane stays `down` for
        # a fresh judgement next run instead of publishing
        # a stale ask or spending the budget.
        import importlib.util
        from unittest import mock

        spec = importlib.util.spec_from_file_location("outage_asks_run", TOOL)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        calls = []

        class Done:
            def __init__(self, result):
                self.stdout = json.dumps({"status": "ok", "result": result})

        def fake_run(argv, **kwargs):
            # The JSON rides stdin now, never argv.
            calls.append((argv[2], json.loads(kwargs["input"])))
            if argv[2] == "open-issue":
                return Done({"open_not_sent": True, "deadline_passed": True})
            return Done({"issues": []})

        saves = []

        def checkpoint():
            saves.append((record["attempts"], record["pending_open"]))

        record = module.fresh_lane()
        record.update(phase="down", attempts=2, since="2026-12-16T10:00:00Z",
                      silent_since="2026-12-14")
        errors, opened = [], []
        with mock.patch.object(module.subprocess, "run", fake_run):
            module._RUN_END = module.time.monotonic() + 3600
            outcome = module.try_ask("x", record, "x is silent", {}, "tiny-terminal",
                                     errors, opened, checkpoint=checkpoint,
                                     at=module.parse_time("2026-12-16T12:00:00Z"))
        self.assertEqual(outcome, "not_started")
        create = [body for verb, body in calls if verb == "open-issue"]
        self.assertEqual(len(create), 1)
        self.assertEqual(create[0]["not_after"], "2026-12-16T12:15:00Z")
        self.assertEqual((record["attempts"], record["pending_open"], record["phase"]),
                         (2, False, "down"))
        self.assertEqual(record["pending_nonce"], None)
        self.assertEqual(opened, [])
        self.assertEqual(saves, [(3, True), (2, False)])
        self.assertTrue(any("not sent" in error for error in errors))

    def test_an_ambiguous_close_checkpoints_its_pair_for_recovery(self):
        # The hand's close commits, the survivor closes too,
        # and the reply is unusable: the run keeps the exact
        # pair checkpointed, and the next run recovers it.
        self.state_dir.mkdir(parents=True)
        (self.state_dir / "state.json").write_text(json.dumps({"lanes": {"x": {
            "phase": "asked", "issue": 4242, "attempts": 0, "clean_runs": 0, "reopens": 0,
            "pending_open": False, "pending_since": None, "dup_pending": True,
            "since": "2026-12-16T10:00:00Z", "recovered_at": None,
            "silent_since": "2026-12-14"}}}))
        self.issues_file.write_text(json.dumps([
            {"number": 4242, "title": "Needs a person: top up the X API credits (X silent since 2026-12-14)",
             "user": "tiny-terminal", "created_at": "2026-12-16T11:59:00Z"},
            {"number": 4243, "title": "Needs a person: top up the X API credits (X silent since 2026-12-14)",
             "user": "tiny-terminal", "created_at": "2026-12-16T12:00:00Z"}]))
        code, out, _ = self.run_tool(x_down_pulse(), FAKE_CLOSE="close_unconfirmed_both")
        self.assertEqual(code, 0)
        record = self.state()["lanes"]["x"]
        self.assertEqual((record["dup_pending"], record["dup_undo"], record["dup_survivor"]),
                         (True, 4243, 4242))
        # The checkpoint names the window its close was sent
        # in, so recovery can tie itself to that one close.
        self.assertEqual((record["dup_since"], record["dup_until"]),
                         ("2026-12-16T12:00:00Z", "2026-12-16T12:15:00Z"))
        # And the close itself carried that window as its
        # execution deadline, so a close queued past it is
        # refused instead of landing late.
        closes = self.gh_calls("close-issue")
        self.assertEqual((closes[0]["body"].get("close_not_before"),
                          closes[0]["body"].get("close_not_after")),
                         ("2026-12-16T12:00:00Z", "2026-12-16T12:15:00Z"))
        code, out, _ = self.run_tool(x_down_pulse())
        self.assertEqual(code, 0)
        self.assertEqual([i["number"] for i in json.loads(self.issues_file.read_text())], [4243])
        record = self.state()["lanes"]["x"]
        self.assertEqual((record["issue"], record["dup_pending"], record["dup_undo"]), (4243, False, None))

    def test_pulse_failure_cleanup_ignores_unknown_lanes_and_saves_unknown_first(self):
        # A state file holding an unrecognised lane with
        # cleanup owed must not crash the pulse-failure path,
        # and the unknown work copy is already on disk when
        # cleanup waits on GitHub.
        self.state_dir.mkdir(parents=True)
        (self.state_dir / "state.json").write_text(json.dumps({"lanes": {
            "typo": {"phase": "asked", "issue": 1, "attempts": 0, "clean_runs": 2, "reopens": 0,
                     "pending_open": False, "pending_since": None, "dup_pending": True,
                     "since": "2026-12-16T10:00:00Z", "recovered_at": None, "silent_since": None},
            "x": {"phase": "asked", "issue": 4242, "attempts": 0, "clean_runs": 1, "reopens": 0,
                  "pending_open": False, "pending_since": None, "dup_pending": True,
                  "since": "2026-12-16T10:00:00Z", "recovered_at": None,
                  "silent_since": "2026-12-14"}}}))
        self.issues_file.write_text(json.dumps([
            {"number": 4242, "title": "Needs a person: top up the X API credits (X silent since 2026-12-14)",
             "user": "tiny-terminal", "created_at": "2026-12-16T11:59:00Z"},
            {"number": 4243, "title": "Needs a person: top up the X API credits (X silent since 2026-12-14)",
             "user": "tiny-terminal", "created_at": "2026-12-16T12:00:00Z"}]))
        code, out, _ = self.run_tool(x_down_pulse(), FAKE_PULSE_MODE="exit1")
        self.assertEqual(code, 1)
        self.assertEqual(out["lanes"]["x"]["status"], "unknown")
        self.assertEqual([i["number"] for i in json.loads(self.issues_file.read_text())], [4242])
        closes = self.gh_calls("close-issue")
        self.assertEqual(len(closes), 1)
        self.assertEqual(closes[0]["work_at_close"]["lanes"]["x"]["status"], "unknown")
        self.assertEqual(self.state()["lanes"]["x"]["clean_runs"], 0)

    def test_a_dry_run_reports_pending_cleanup_and_closes_nothing(self):
        # --dry-run preserves the debt without acting on it:
        # no close is attempted and the state file is untouched.
        self.state_dir.mkdir(parents=True)
        state_text = json.dumps({"lanes": {"x": {
            "phase": "asked", "issue": 4242, "attempts": 0, "clean_runs": 0, "reopens": 0,
            "pending_open": False, "pending_since": None, "dup_pending": True,
            "since": "2026-12-16T10:00:00Z", "recovered_at": None,
            "silent_since": "2026-12-14"}}})
        (self.state_dir / "state.json").write_text(state_text)
        self.issues_file.write_text(json.dumps([
            {"number": 4242, "title": "Needs a person: top up the X API credits (X silent since 2026-12-14)",
             "user": "tiny-terminal", "created_at": "2026-12-16T11:59:00Z"},
            {"number": 4243, "title": "Needs a person: top up the X API credits (X silent since 2026-12-14)",
             "user": "tiny-terminal", "created_at": "2026-12-16T12:00:00Z"}]))
        code, out, _ = self.run_tool(all_up_pulse(), "--dry-run")
        self.assertEqual(code, 0)
        self.assertEqual(self.gh_calls("close-issue"), [])
        self.assertIn("duplicate cleanup is pending", out["lanes"]["x"]["evidence"])
        self.assertEqual((self.state_dir / "state.json").read_text(), state_text)

    def test_an_unreadable_pulse_breaks_the_recovery_count(self):
        # Clean, pulse unreadable, clean is not two consecutive
        # clean runs: the unreadable run is unknown for every lane
        # and breaks the streak, so recovery needs one more clean
        # run after it.
        self.run_tool(x_down_pulse())  # opens 4242, asked
        code, out, _ = self.run_tool(all_up_pulse())
        self.assertEqual(out["lanes"]["x"]["status"], "down")  # clean run 1 of 2
        code, out, _ = self.run_tool(x_down_pulse(), FAKE_PULSE_MODE="exit1")
        self.assertEqual(code, 1)
        self.assertEqual(self.state()["lanes"]["x"]["clean_runs"], 0)
        code, out, _ = self.run_tool(all_up_pulse())
        self.assertEqual(out["lanes"]["x"]["status"], "down")  # clean run 1 of 2 again
        self.assertIn("clean run 1 of 2", out["lanes"]["x"]["evidence"])
        code, out, _ = self.run_tool(all_up_pulse())
        self.assertEqual(out["lanes"]["x"]["status"], "up")
        self.assertEqual(self.state()["lanes"]["x"]["recovered_at"], NOW)

    def test_an_unreadable_state_breaks_the_recovery_count(self):
        # Clean, state unreadable, clean is not two
        # consecutive clean runs either: the
        # unreadable run judged nothing, so the
        # saved streak must not carry over it. The
        # checkpoint and its credential stand
        # untouched through the unreadable run, and
        # recovery still needs two clean runs after
        # it.
        self.run_tool(x_down_pulse())  # opens 4242, asked
        code, out, _ = self.run_tool(all_up_pulse())
        self.assertEqual(out["lanes"]["x"]["status"], "down")  # clean run 1 of 2
        self.assertEqual(self.state()["lanes"]["x"]["clean_runs"], 1)
        saved = (self.state_dir / "state.json").read_text()
        (self.state_dir / "state.json").rename(self.state_dir / "state.json.saved")
        (self.state_dir / "state.json").mkdir()
        code, out, _ = self.run_tool(all_up_pulse())
        self.assertEqual(code, 1)
        self.assertEqual(out["lanes"]["x"]["status"], "unknown")
        self.assertEqual((self.state_dir / "state.json.saved").read_text(), saved)
        (self.state_dir / "state.json").rmdir()
        (self.state_dir / "state.json.saved").rename(self.state_dir / "state.json")
        code, out, _ = self.run_tool(all_up_pulse())
        self.assertEqual(out["lanes"]["x"]["status"], "down")  # clean run 1 of 2 again
        self.assertIn("clean run 1 of 2", out["lanes"]["x"]["evidence"])
        code, out, _ = self.run_tool(all_up_pulse())
        self.assertEqual(out["lanes"]["x"]["status"], "up")
        self.assertEqual(self.state()["lanes"]["x"]["recovered_at"], NOW)

    def test_pulse_and_state_both_unreadable_break_the_recovery_count(self):
        # Clean, pulse unreadable AND state
        # unreadable, clean is still not two
        # consecutive clean runs: the doubly
        # unknown run judged nothing, so the
        # saved streak must break exactly as it
        # does when only the state is unreadable,
        # even though the pulse failure is the
        # error that surfaces first.
        self.run_tool(x_down_pulse())  # opens 4242, asked
        code, out, _ = self.run_tool(all_up_pulse())
        self.assertEqual(out["lanes"]["x"]["status"], "down")  # clean run 1 of 2
        self.assertEqual(self.state()["lanes"]["x"]["clean_runs"], 1)
        saved = (self.state_dir / "state.json").read_text()
        (self.state_dir / "state.json").rename(self.state_dir / "state.json.saved")
        (self.state_dir / "state.json").mkdir()
        code, out, _ = self.run_tool(x_down_pulse(), FAKE_PULSE_MODE="exit1")
        self.assertEqual(code, 1)
        self.assertEqual(out["lanes"]["x"]["status"], "unknown")
        self.assertEqual((self.state_dir / "state.json.saved").read_text(), saved)
        (self.state_dir / "state.json").rmdir()
        (self.state_dir / "state.json.saved").rename(self.state_dir / "state.json")
        code, out, _ = self.run_tool(all_up_pulse())
        self.assertEqual(out["lanes"]["x"]["status"], "down")  # clean run 1 of 2 again
        self.assertIn("clean run 1 of 2", out["lanes"]["x"]["evidence"])
        code, out, _ = self.run_tool(all_up_pulse())
        self.assertEqual(out["lanes"]["x"]["status"], "up")
        self.assertEqual(self.state()["lanes"]["x"]["recovered_at"], NOW)

    def test_the_open_is_write_ahead_in_the_state_file(self):
        # At the moment GitHub is asked to create, the state file
        # already holds the pre-counted attempt and the pending
        # mark, so an interruption after the create cannot lose
        # the counter. After the run, the successful attempt is
        # un-counted again.
        self.run_tool(x_down_pulse())
        opens = self.gh_calls("open-issue")
        self.assertEqual(len(opens), 1)
        at_open = opens[0]["state_at_open"]["lanes"]["x"]
        self.assertEqual((at_open["attempts"], at_open["pending_open"]), (1, True))
        settled = self.state()["lanes"]["x"]
        self.assertEqual((settled["attempts"], settled["pending_open"]), (0, False))

    def test_an_interrupted_replacement_is_adopted_with_its_counter(self):
        # The state a write-ahead checkpoint leaves when a run is
        # interrupted after GitHub created the replacement but
        # before the final save: reopens already 1, the attempt
        # pre-counted, pending_open set. The next run adopts the
        # replacement without resetting the counter, so closing it
        # acknowledges instead of asking a third time.
        self.state_dir.mkdir(parents=True)
        (self.state_dir / "state.json").write_text(json.dumps({"lanes": {"x": {
            "phase": "down", "issue": None, "attempts": 1, "clean_runs": 0, "reopens": 1,
            "pending_open": True, "since": "2026-12-16T10:00:00Z", "recovered_at": None,
            "silent_since": "2026-12-14"}}}))
        self.issues_file.write_text(json.dumps(
            [{"number": 999, "title": "Needs a person: top up the X API credits (X silent since 2026-12-14)",
              "user": "tiny-terminal", "created_at": "2026-12-16T11:30:00Z"}]))
        code, out, _ = self.run_tool(x_down_pulse())
        self.assertEqual(code, 0)
        self.assertEqual(out["lanes"]["x"]["issue"], 999)
        self.assertEqual(self.gh_calls("open-issue"), [])
        record = self.state()["lanes"]["x"]
        self.assertEqual((record["reopens"], record["attempts"], record["pending_open"]), (1, 0, False))
        self.issues_file.write_text("[]")  # the replacement is closed while still down
        code, out, _ = self.run_tool(x_down_pulse())
        self.assertEqual(out["opened"], [])
        self.assertEqual(self.state()["lanes"]["x"]["phase"], "acknowledged")
        self.assertEqual(self.gh_calls("open-issue"), [])

    def test_an_interrupted_create_that_never_landed_spends_its_attempt(self):
        # pending_open with a complete listing proving absence:
        # the pre-counted attempt stands as the third failed open,
        # so no further create is tried.
        self.state_dir.mkdir(parents=True)
        (self.state_dir / "state.json").write_text(json.dumps({"lanes": {"x": {
            "phase": "down", "issue": None, "attempts": 3, "clean_runs": 0, "reopens": 0,
            "pending_open": True, "since": "2026-12-16T10:00:00Z", "recovered_at": None,
            "silent_since": "2026-12-14"}}}))
        code, out, _ = self.run_tool(x_down_pulse())
        self.assertEqual(code, 0)
        self.assertEqual(self.gh_calls("open-issue"), [])
        record = self.state()["lanes"]["x"]
        self.assertEqual((record["phase"], record["attempts"], record["pending_open"]),
                         ("ask_failed", 3, False))

    def test_a_foreign_installation_publishes_nothing_here(self):
        # whoami matches its own configured account, but that
        # account does not own the destination repository.
        code, out, _ = self.run_tool(x_down_pulse(), FAKE_WHOAMI="foreign")
        self.assertEqual(code, 0)
        self.assertEqual(self.gh_calls("open-issue"), [])
        self.assertIsNone(out["lanes"]["x"]["issue"])
        self.assertTrue(any("not the owner" in e for e in out["errors"]))

    def test_corrupt_state_is_renamed_and_the_open_ask_is_adopted(self):
        self.state_dir.mkdir(parents=True)
        (self.state_dir / "state.json").write_text("{corrupt")
        self.issues_file.write_text(json.dumps(
            [{"number": 777, "title": "Needs a person: top up the X API credits (X silent since 2026-12-14)",
              "user": "tiny-terminal", "created_at": "2026-12-15T00:00:00Z"}]))
        code, out, _ = self.run_tool(x_down_pulse())
        self.assertEqual(code, 0)
        self.assertEqual(out["lanes"]["x"]["issue"], 777)
        self.assertEqual(self.gh_calls("open-issue"), [])
        self.assertTrue(list(self.state_dir.glob("state.json.bad-*")))

    def test_an_unreadable_state_stops_the_run_and_keeps_its_credential(self):
        # A state file that cannot be read (an I/O
        # error, not corrupt bytes) is not an empty
        # state: rebuilding empty would let the
        # next save prune the recovery credential
        # of a pair still owed its undo. The run
        # stops, writes no state, and the
        # credential and the unreadable file stand
        # for a later run or an operator reset.
        self.state_dir.mkdir(parents=True)
        (self.state_dir / "state.json").mkdir()
        nonce = "0123456789abcdef" * 2
        (self.state_dir / "recovery.json").write_text(json.dumps({"x|4243|4242": nonce}))
        code, out, _ = self.run_tool(x_down_pulse())
        self.assertEqual(code, 1)
        self.assertTrue(any("state" in e for e in out["errors"]))
        self.assertTrue((self.state_dir / "state.json").is_dir())
        self.assertEqual(list(self.state_dir.glob("state.json.bad-*")), [])
        self.assertEqual(json.loads((self.state_dir / "recovery.json").read_text()),
                         {"x|4243|4242": nonce})
        self.assertEqual(self.gh_calls("open-issue"), [])

    def test_failed_search_opens_nothing(self):
        code, out, _ = self.run_tool(x_down_pulse(), FAKE_SEARCH="fail")
        self.assertEqual(code, 0)
        self.assertEqual(out["lanes"]["x"]["status"], "down")
        self.assertIsNone(out["lanes"]["x"]["issue"])
        self.assertEqual(self.gh_calls("open-issue"), [])
        self.assertTrue(any("search" in e for e in out["errors"]))

    def test_second_run_while_locked_exits_3(self):
        self.state_dir.mkdir(parents=True, exist_ok=True)
        holder = subprocess.Popen(
            [sys.executable, "-c",
             "import fcntl,sys,time; f=open(sys.argv[1],'w'); fcntl.flock(f,fcntl.LOCK_EX); "
             "print('held',flush=True); time.sleep(10)", str(self.state_dir / "lock")],
            stdout=subprocess.PIPE, text=True, env=self.env)
        self.addCleanup(holder.kill)
        self.assertEqual(holder.stdout.readline().strip(), "held")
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
        # The old ask is still open, so the new outage re-adopts
        # it instead of opening a duplicate.
        code, out, _ = self.run_tool(x_down_pulse())
        self.assertEqual(out["opened"], [])
        self.assertEqual(out["lanes"]["x"]["issue"], 4242)
        self.assertEqual(self.state()["lanes"]["x"]["phase"], "asked")
        # A person closes the old ask; the next outage opens fresh.
        self.issues_file.write_text("[]")
        self.run_tool(all_up_pulse())
        self.run_tool(all_up_pulse())
        code, out, _ = self.run_tool(x_down_pulse())
        self.assertEqual(out["opened"], [4242])
        self.assertEqual(len(self.gh_calls("open-issue")), 2)

    def test_x_examples_without_a_landing_time_are_unknown(self):
        # Display examples exclude unsettled posts; an old example
        # day cannot prove 24 hours of silence on its own.
        fixture = pulse(x=x_section("2026-12-14", landed_at=None),
                        failing=[{"job": "teeny.tick", "failed_runs": 3,
                                  "last_error": "refused: x_paused (402)"}],
                        receipts={"job": "receipts", "last": "ok",
                                  "last_at": "2026-12-16T11:00:00Z", "runs": 1, "failed": 0},
                        moltbook=moltbook_up())
        code, out, _ = self.run_tool(fixture)
        self.assertEqual(code, 0)
        self.assertEqual(out["lanes"]["x"]["status"], "unknown")
        self.assertEqual(self.gh_calls("open-issue"), [])

    def test_structured_x_refusals_decide_and_bare_402_elsewhere_does_not(self):
        silent = pulse(nothing=["x"],
                       x_refusals={"codes": ["x_paused"], "refused": 4, "deferred": 1},
                       receipts={"job": "receipts", "last": "ok",
                                 "last_at": "2026-12-16T11:00:00Z", "runs": 1, "failed": 0},
                       moltbook=moltbook_up())
        code, out, _ = self.run_tool(silent)
        self.assertEqual(out["lanes"]["x"]["status"], "down")
        self.assertEqual(out["opened"], [4242])

        unrelated = pulse(nothing=["x"],
                          x_refusals={"codes": [], "refused": 0, "deferred": 0},
                          failing=[{"job": "bin/act hn", "failed_runs": 2,
                                    "last_error": "upstream answered 402"}],
                          receipts={"job": "receipts", "last": "ok",
                                    "last_at": "2026-12-16T11:00:00Z", "runs": 1, "failed": 0},
                          moltbook=moltbook_up())
        code, out, _ = self.run_tool(unrelated)
        # First clean run toward recovery, not a fresh down.
        self.assertEqual(out["lanes"]["x"]["status"], "down")
        self.assertIn("clean run 1 of 2", out["lanes"]["x"]["evidence"])
        code, out, _ = self.run_tool(unrelated)
        self.assertEqual(out["lanes"]["x"]["status"], "up")
        self.assertEqual(len(self.gh_calls("open-issue")), 1)

    def test_receipts_ok_run_dated_inside_24h_is_up_and_undated_is_unknown(self):
        base = {"job": "receipts", "last": "error", "last_at": "2026-12-16T10:00:00Z",
                "runs": 3, "failed": 2,
                "last_failures": [{"at": "2026-12-16T10:00:00Z"}, {"at": "2026-12-16T08:00:00Z"}]}
        dated = pulse(x=x_section("2026-12-16"), moltbook=moltbook_up(),
                      receipts={**base, "last_ok_at": "2026-12-16T06:00:00Z"})
        code, out, _ = self.run_tool(dated)
        self.assertEqual(out["lanes"]["receipts"]["status"], "up")

        undated = pulse(x=x_section("2026-12-16"), moltbook=moltbook_up(), receipts=base)
        code, out, _ = self.run_tool(undated)
        self.assertEqual(out["lanes"]["receipts"]["status"], "unknown")
        self.assertEqual(self.gh_calls("open-issue"), [])

    def test_moltbook_own_actions_are_read_side_life_and_hidden_landing_is_up(self):
        own_only = pulse(x=x_section("2026-12-16"),
                         receipts={"job": "receipts", "last": "ok",
                                   "last_at": "2026-12-16T11:00:00Z", "runs": 1, "failed": 0},
                         moltbook={"posts": [], "landed_posts": 0, "last_landed_at": None,
                                   "own_actions": 3,
                                   "comments": {"made": 0, "drew_a_reply": 0,
                                                "upvoted_only": 0, "by_status": {}}})
        code, out, _ = self.run_tool(own_only)
        self.assertEqual(out["lanes"]["moltbook"]["status"], "down")
        self.assertEqual(out["opened"], [4242])

        hidden = pulse(x=x_section("2026-12-16"),
                       receipts={"job": "receipts", "last": "ok",
                                 "last_at": "2026-12-16T11:00:00Z", "runs": 1, "failed": 0},
                       moltbook={"posts": [{"at": "2026-12-16", "status": "needs_verification",
                                            "score": None, "comments": None}] * 8,
                                 "landed_posts": 1, "last_landed_at": "2026-12-15T20:00:00Z",
                                 "own_actions": 0,
                                 "comments": {"made": 0, "drew_a_reply": 0,
                                              "upvoted_only": 0, "by_status": {}}})
        code, out, _ = self.run_tool(hidden)
        self.assertEqual(out["lanes"]["moltbook"]["status"], "down")  # clean run 1 of 2
        code, out, _ = self.run_tool(hidden)
        self.assertEqual(out["lanes"]["moltbook"]["status"], "up")
        self.assertEqual(len(self.gh_calls("open-issue")), 1)

    def test_foreign_matching_issue_is_not_adopted(self):
        self.issues_file.write_text(json.dumps(
            [{"number": 888, "title": "Needs a person: top up the X API credits (X silent since 2026-12-14)",
              "user": "someone-else", "created_at": "2026-12-16T00:00:00Z"}]))
        code, out, _ = self.run_tool(x_down_pulse())
        self.assertEqual(code, 0)
        self.assertEqual(out["opened"], [4242])
        self.assertEqual(out["lanes"]["x"]["issue"], 4242)

    def test_omitted_listing_proves_nothing(self):
        code, out, _ = self.run_tool(x_down_pulse(), FAKE_OMITTED="1")
        self.assertEqual(code, 0)
        self.assertIsNone(out["lanes"]["x"]["issue"])
        self.assertEqual(self.gh_calls("open-issue"), [])
        self.assertTrue(any("search" in e for e in out["errors"]))

    def test_rehearsal_counts_no_attempt(self):
        code, out, _ = self.run_tool(x_down_pulse(), FAKE_OPEN="dryrun")
        self.assertEqual(code, 0)
        self.assertEqual(out["lanes"]["x"]["attempts"], 0)
        self.assertEqual(self.state()["lanes"]["x"]["phase"], "down")
        self.assertTrue(any("rehearsing" in e for e in out["errors"]))
        code, out, _ = self.run_tool(x_down_pulse())
        self.assertEqual(out["opened"], [4242])

    def test_unknown_run_breaks_the_recovery_count(self):
        self.run_tool(x_down_pulse())
        code, out, _ = self.run_tool(all_up_pulse())
        self.assertIn("clean run 1 of 2", out["lanes"]["x"]["evidence"])
        blind = pulse(receipts={"job": "receipts", "last": "ok",
                                "last_at": "2026-12-16T11:00:00Z", "runs": 1, "failed": 0},
                      moltbook=moltbook_up())  # no x section at all
        code, out, _ = self.run_tool(blind)
        self.assertEqual(out["lanes"]["x"]["status"], "unknown")
        code, out, _ = self.run_tool(all_up_pulse())
        self.assertIn("clean run 1 of 2", out["lanes"]["x"]["evidence"])
        code, out, _ = self.run_tool(all_up_pulse())
        self.assertEqual(out["lanes"]["x"]["status"], "up")

    def test_dry_run_with_corrupt_state_renames_nothing(self):
        self.state_dir.mkdir(parents=True)
        (self.state_dir / "state.json").write_text("{corrupt")
        code, out, _ = self.run_tool(x_down_pulse(), "--dry-run")
        self.assertEqual(code, 0)
        self.assertEqual((self.state_dir / "state.json").read_text(), "{corrupt")
        self.assertEqual(list(self.state_dir.glob("state.json.bad-*")), [])

    def test_invalid_lane_record_is_rebuilt_not_fatal(self):
        self.state_dir.mkdir(parents=True)
        (self.state_dir / "state.json").write_text(json.dumps({"lanes": {"x": None}}))
        code, out, _ = self.run_tool(x_down_pulse())
        self.assertEqual(code, 0)
        self.assertEqual(out["opened"], [4242])
        self.assertTrue(list(self.state_dir.glob("state.json.bad-*")))

    def test_the_search_asks_for_my_own_compact_listing_read_whole(self):
        # The Major this pins: a full-body listing of every open
        # issue is cut by the broker's budget and proves nothing.
        # The search must ask for Teeny's own issues, compact, all
        # — both the absence check before the create and the
        # duplicate check after it.
        code, out, _ = self.run_tool(x_down_pulse())
        self.assertEqual(code, 0)
        searches = self.gh_calls("issues")
        self.assertEqual(len(searches), 2)
        for search in searches:
            self.assertEqual(search["body"], {"repo": "tiny-terminal/brain", "max": 100,
                                              "creator": "tiny-terminal",
                                              "compact": True, "all": True,
                                              "title_prefix": "Needs a person: top up the X API credits"})

    def test_an_unverified_identity_adopts_nothing_and_opens_nothing(self):
        # whoami's `expected` is configuration, not proof: with
        # matches false the standing ask is not adopted and no new
        # ask opens blind.
        self.issues_file.write_text(json.dumps(
            [{"number": 777, "title": "Needs a person: top up the X API credits (X silent since 2026-12-14)",
              "user": "tiny-terminal", "created_at": "2026-12-15T00:00:00Z"}]))
        code, out, _ = self.run_tool(x_down_pulse(), FAKE_WHOAMI="mismatch")
        self.assertEqual(code, 0)
        self.assertEqual(out["lanes"]["x"]["status"], "down")
        self.assertIsNone(out["lanes"]["x"]["issue"])
        self.assertEqual(self.gh_calls("open-issue"), [])
        self.assertTrue(any("search" in e for e in out["errors"]))

    def test_unreadable_refusals_are_unknown_and_break_the_recovery_count(self):
        self.run_tool(x_down_pulse())
        code, out, _ = self.run_tool(all_up_pulse())
        self.assertIn("clean run 1 of 2", out["lanes"]["x"]["evidence"])
        blind = pulse(nothing=["x"],
                      x_refusals={"codes": ["x_paused"], "refused": 2, "deferred": 0,
                                  "paused": True, "unreadable": True},
                      receipts={"job": "receipts", "last": "ok",
                                "last_at": "2026-12-16T11:00:00Z", "runs": 1, "failed": 0},
                      moltbook=moltbook_up())
        code, out, _ = self.run_tool(blind)
        self.assertEqual(out["lanes"]["x"]["status"], "unknown")
        self.assertIn("could not read", out["lanes"]["x"]["evidence"])
        code, out, _ = self.run_tool(all_up_pulse())
        self.assertIn("clean run 1 of 2", out["lanes"]["x"]["evidence"])

    def test_evidence_errors_make_silence_unknown_not_recovery(self):
        # A ledger pulse could not read: X silence and a missing
        # Moltbook section prove neither an outage nor a recovery.
        fixture = pulse(x=x_section("2026-12-14"),
                        x_refusals={"codes": [], "refused": 0, "deferred": 0, "paused": False},
                        evidence_errors=["DatabaseError"],
                        receipts={"job": "receipts", "last": "ok",
                                  "last_at": "2026-12-16T11:00:00Z", "runs": 1, "failed": 0},
                        nothing=["moltbook"],
                        followers={"moltbook.karma": {"from": 10, "to": 14}})
        code, out, _ = self.run_tool(fixture)
        self.assertEqual(code, 0)
        self.assertEqual(out["lanes"]["x"]["status"], "unknown")
        self.assertEqual(out["lanes"]["moltbook"]["status"], "unknown")
        self.assertEqual(self.gh_calls("open-issue"), [])

    def test_a_dated_landing_is_still_up_when_a_ledger_failed(self):
        # Positive proof stands: a landing dated inside 24 hours
        # is up even when another ledger behind outcomes failed.
        fixture = pulse(x=x_section("2026-12-16"), evidence_errors=["DatabaseError"],
                        receipts={"job": "receipts", "last": "ok",
                                  "last_at": "2026-12-16T11:00:00Z", "runs": 1, "failed": 0},
                        moltbook=moltbook_up())
        code, out, _ = self.run_tool(fixture)
        self.assertEqual(out["lanes"]["x"]["status"], "up")
        self.assertEqual(out["lanes"]["moltbook"]["status"], "up")

    def test_writes_stay_in_the_tool_folder_and_the_work_copy(self):
        self.run_tool(x_down_pulse())
        written = {str(p.relative_to(self.home)) for p in self.home.rglob("*") if p.is_file()}
        allowed = {"teeny", "pulse.json", "issues.json", "gh.jsonl",
                   "box/outage-asks/state.json", "box/outage-asks/lock",
                   "box/outage-asks/recovery.json",
                   "work/outage-asks.json"}
        self.assertLessEqual(written, allowed)


class RunUnitTest(unittest.TestCase):
    """home/tools/outage-asks/run.py at unit level: the
    client-error accounting, the scaled save margin,
    the pulse-failure checkpoint, and the deferred
    ledger cleanup."""

    def setUp(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("outage_run", TOOL)
        self.run_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.run_mod)
        self.run_mod._RUN_END = None
        self.run_mod._RUN_BUDGET = None
        self.run_mod._deferred_cleanup.clear()

    def _gh_answer(self, payload):
        from unittest import mock
        proc = mock.Mock(stdout=json.dumps(payload))
        with mock.patch.object(self.run_mod.subprocess, "run", return_value=proc):
            return self.run_mod.gh_call("open-issue", {"repo": "a/b"})

    def test_a_client_error_is_never_an_answered_attempt(self):
        # The client generated the error itself:
        # the broker never answered, so a create
        # it names was not attempted and stays
        # pending for create-outcome to settle.
        for kind in ("not_sent", "unanswered"):
            with self.subTest(kind=kind):
                result, _omitted, refused, started, answered = self._gh_answer(
                    {"status": "error", "client_error": kind, "error": "x"})
                self.assertIsNone(result)
                self.assertFalse(refused)
                self.assertTrue(started)
                self.assertFalse(answered)

    def test_a_broker_error_still_counts_as_answered(self):
        # The broker's own error status means the
        # hand ran and failed definitively: the
        # attempt stands charged.
        _result, _omitted, _refused, _started, answered = self._gh_answer(
            {"status": "error", "error": "the hand failed"})
        self.assertTrue(answered)

    def test_a_short_box_budget_still_starts_calls_and_listings(self):
        # BOX_TIMEOUT_SECS=10 or 15: the scaled
        # save margin leaves room to start the
        # pulse and a listing instead of the fixed
        # margin eating the whole budget.
        import time
        for budget in (10, 15):
            with self.subTest(budget=budget):
                self.run_mod._RUN_BUDGET = budget
                self.run_mod._RUN_END = time.monotonic() + budget
                self.assertIsNotNone(self.run_mod._call_timeout(60))
                self.assertIsNotNone(self.run_mod._listing_timeout())
                self.assertGreater(self.run_mod._listing_timeout(), 0)
        self.run_mod._RUN_BUDGET = 225
        self.run_mod._RUN_END = time.monotonic() + 225
        self.assertEqual(self.run_mod._save_margin(), self.run_mod.SAVE_MARGIN_SECONDS)

    def test_a_pulse_failure_with_owed_cleanup_saves_before_cleanup(self):
        # Owed duplicate cleanup spends GitHub
        # time: the rotated lane start persists
        # before the first cleanup listing, so a
        # stop inside it cannot hand the same
        # first slot to the next run.
        from unittest import mock
        mod = self.run_mod
        saved = []
        state = {"lanes": {"x": {"clean_runs": 0, "dup_pending": True,
                                 "issue": 41, "attempts": 0}},
                 "lane_order": ["x"]}
        order = []

        def cleanup(lane, record, login, errors, checkpoint=None):
            order.append(("cleanup", len(saved)))
            raise RuntimeError("stop inside cleanup")

        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(mod, "read_pulse",
                                  side_effect=mod.PulseUnreadable("no pulse")), \
                mock.patch.object(mod, "load_state", return_value=(state, False)), \
                mock.patch.object(mod, "_lane_order", return_value=["x"]), \
                mock.patch.object(mod, "own_dir", return_value=Path(tmp)), \
                mock.patch.object(mod, "save_state",
                                  side_effect=lambda path, s: saved.append(1)), \
                mock.patch.object(mod, "write_work_copy", return_value=None), \
                mock.patch.object(mod, "own_login", return_value="tiny-terminal"), \
                mock.patch.object(mod, "cleanup_duplicates", side_effect=cleanup):
            with self.assertRaises(RuntimeError):
                mod.run()
        self.assertEqual(order, [("cleanup", 1)])

    def test_fractional_landing_stamps_parse_and_judge_at_the_cutoff(self):
        # Landing stamps serialize with fractional
        # seconds so a landing near the 24-hour
        # cutoff is judged at its real moment:
        # parse_time accepts them, and judge_x
        # reads both sides of the cutoff through
        # that serialization instead of reporting
        # unknown or rounding the landing early.
        mod = self.run_mod
        stamp = mod.parse_time("2026-12-15T12:00:00.500000Z")
        self.assertIsNotNone(stamp)
        self.assertEqual(stamp.microsecond, 500000)
        at = mod.parse_time("2026-12-16T12:00:00Z")

        def pulse_with(landed_at):
            # Refusal evidence stands, so a landing
            # outside the window judges down instead
            # of unknown-for-want-of-evidence.
            return {"outcomes": {"x": x_section("2026-12-15", landed_at=landed_at)},
                    "x_refusals": {"codes": ["x_paused"]}}

        inside = mod.judge_x(pulse_with("2026-12-15T12:00:00.500000Z"), at)
        self.assertEqual(inside[0], "up")
        outside = mod.judge_x(pulse_with("2026-12-15T11:59:59.500000Z"), at)
        self.assertEqual(outside[0], "down")

    def test_fractional_receipts_failures_count_at_the_judge(self):
        # Pulse serializes receipts failure stamps with
        # milliseconds now: two recent .000Z failures
        # and no ok run in 24 hours judge down, not up
        # through a parser that cannot read them.
        mod = self.run_mod
        at = mod.parse_time("2026-12-16T12:00:00Z")
        pulse = {"jobs": [{"job": "receipts", "last": "error",
                           "last_at": "2026-12-16T10:00:00.000Z", "runs": 2, "failed": 2,
                           "last_failures": [{"at": "2026-12-16T10:00:00.000Z"},
                                             {"at": "2026-12-16T08:00:00.500Z"}]}]}
        self.assertEqual(mod.judge_receipts(pulse, at)[0], "down")

    def test_pulse_jobs_output_judges_down_at_the_receipts_judge(self):
        # Producer to judge, no hand-written stamps:
        # pulse.jobs() serializes the receipts
        # failures (fractional milliseconds from the
        # cron store) and judge_receipts() reads
        # that exact output back as down.
        sys.path.insert(0, str(REPO / "bin" / "lib"))
        import pulse
        from unittest import mock
        mod = self.run_mod
        at = mod.parse_time("2026-12-16T12:00:00Z")
        base_ms = int(at.timestamp() * 1000)
        core_jobs = [{"id": "r1", "name": "teeny.receipts", "job_type": "script",
                      "expression": "0 * * * *", "enabled": True}]
        core_runs = [
            {"job_id": "r1", "status": "error", "finished_ms": base_ms - 2 * 3600 * 1000 + 500},
            {"job_id": "r1", "status": "error", "finished_ms": base_ms - 4 * 3600 * 1000 + 250},
        ]
        with mock.patch.object(pulse.cron_store, "jobs", return_value=core_jobs), \
                mock.patch.object(pulse.cron_store, "runs", return_value=core_runs):
            jobs = pulse.jobs(at.timestamp() - 86400)
        self.assertEqual(mod.judge_receipts({"jobs": jobs}, at)[0], "down")

    def test_a_failed_checkpoint_stops_before_cleanup(self):
        # The early checkpoint cannot replace
        # state.json: the streak reset is not on
        # disk, so duplicate cleanup must not run
        # ahead of it — a stop inside cleanup
        # would leave the old streak standing.
        from unittest import mock
        mod = self.run_mod
        state = {"lanes": {"x": {"clean_runs": 3, "dup_pending": True,
                                 "issue": 41, "attempts": 0}},
                 "lane_order": ["x"]}
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(mod, "read_pulse", return_value={}), \
                mock.patch.object(mod, "load_state", return_value=(state, False)), \
                mock.patch.object(mod, "_lane_order", return_value=["x"]), \
                mock.patch.object(mod, "own_dir", return_value=Path(tmp)), \
                mock.patch.object(mod, "save_state", side_effect=OSError("disk full")), \
                mock.patch.object(mod, "write_work_copy", return_value=None), \
                mock.patch.object(mod, "own_login", return_value="tiny-terminal"), \
                mock.patch.object(mod, "cleanup_duplicates") as cleanup:
            try:
                mod.run()
            except OSError:
                pass
        cleanup.assert_not_called()
        self.assertEqual(state["lanes"]["x"]["clean_runs"], 0)

    def test_an_unknown_pulse_streak_reset_survives_a_stop_inside_cleanup(self):
        # A readable unknown pulse resets the
        # streak and checkpoints before cleanup:
        # a stop inside cleanup leaves the reset
        # on disk, so the next clean run cannot
        # count clean → unknown → clean as
        # recovery.
        from unittest import mock
        mod = self.run_mod
        state = {"lanes": {"x": {"clean_runs": 3, "dup_pending": True,
                                 "issue": 41, "attempts": 0}},
                 "lane_order": ["x"]}
        saved = []

        def cleanup(lane, record, login, errors, checkpoint=None):
            raise RuntimeError("stop inside cleanup")

        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(mod, "read_pulse", return_value={}), \
                mock.patch.object(mod, "load_state", return_value=(state, False)), \
                mock.patch.object(mod, "_lane_order", return_value=["x"]), \
                mock.patch.object(mod, "own_dir", return_value=Path(tmp)), \
                mock.patch.object(mod, "save_state",
                                  side_effect=lambda path, s: saved.append(json.loads(json.dumps(s)))), \
                mock.patch.object(mod, "write_work_copy", return_value=None), \
                mock.patch.object(mod, "own_login", return_value="tiny-terminal"), \
                mock.patch.object(mod, "cleanup_duplicates", side_effect=cleanup):
            with self.assertRaises(RuntimeError):
                mod.run()
        self.assertTrue(saved)
        self.assertEqual(saved[0]["lanes"]["x"]["clean_runs"], 0)

    def test_a_down_lane_streak_reset_survives_a_stop_inside_cleanup(self):
        # A down verdict breaks the recovery
        # streak exactly as an unknown one does:
        # the reset checkpoints before cleanup,
        # so a stop inside cleanup cannot leave
        # clean → down → clean reading as
        # consecutive clean runs.
        from unittest import mock
        mod = self.run_mod
        state = {"lanes": {"x": {"clean_runs": 3, "dup_pending": True,
                                 "issue": 41, "attempts": 0}},
                 "lane_order": ["x"]}
        saved = []

        def cleanup(lane, record, login, errors, checkpoint=None):
            raise RuntimeError("stop inside cleanup")

        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(mod, "read_pulse", return_value=x_down_pulse()), \
                mock.patch.object(mod, "load_state", return_value=(state, False)), \
                mock.patch.object(mod, "_lane_order", return_value=["x"]), \
                mock.patch.object(mod, "own_dir", return_value=Path(tmp)), \
                mock.patch.object(mod, "save_state",
                                  side_effect=lambda path, s: saved.append(json.loads(json.dumps(s)))), \
                mock.patch.object(mod, "write_work_copy", return_value=None), \
                mock.patch.object(mod, "own_login", return_value="tiny-terminal"), \
                mock.patch.object(mod, "cleanup_duplicates", side_effect=cleanup):
            with self.assertRaises(RuntimeError):
                mod.run()
        self.assertTrue(saved)
        self.assertEqual(saved[0]["lanes"]["x"]["clean_runs"], 0)

    def test_a_ledger_unwritable_cleanup_defers_the_second_reconcile(self):
        # The first reconciliation hits the
        # unwritable ledger and defers the lane;
        # the asked path's second reconciliation
        # this run is skipped, the debt stays
        # pending, and no second close is sent.
        from unittest import mock
        mod = self.run_mod
        errors = []
        record = {"dup_pending": True}
        result = {"close_not_sent": True, "ledger_unwritable": True}
        matches = [(41, False, "2026-12-16T11:00:00Z", None),
                   (42, False, "2026-12-16T11:30:00Z", None)]
        listing = {"issues": [
            {"number": 41, "title": "Needs a person: top up the X API credits (X silent since 2026-12-16)",
             "user": "tiny-terminal", "created_at": "2026-12-16T11:00:00Z"},
            {"number": 42, "title": "Needs a person: top up the X API credits (X silent since 2026-12-16)",
             "user": "tiny-terminal", "created_at": "2026-12-16T11:30:00Z"}]}
        closes = []

        def gh_call(verb, body, timeout=None):
            if verb == "issues":
                return listing, 0, False, True, True
            closes.append(verb)
            return result, 0, False, True, True

        with mock.patch.object(mod, "gh_call", side_effect=gh_call):
            remaining = mod.reconcile_duplicates(
                "x", matches, errors, login="tiny-terminal", record=record)[5]
        self.assertEqual(remaining, 1)
        self.assertIn("x", mod._deferred_cleanup)
        self.assertEqual(closes, ["close-issue"])


class BrokerClientErrorTest(unittest.TestCase):
    """bin/lib/broker_client.py: client-generated
    errors name whether the request was sent."""

    def setUp(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "broker_client", REPO / "bin" / "lib" / "broker_client.py")
        self.client = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.client)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        (self.home / ".broker-url").write_text("http://127.0.0.1:9")
        (self.home / ".broker-token").write_text("tok")
        self._env = dict(os.environ)
        os.environ.pop("TEENY_BOX", None)
        os.environ["TEENY_BROKER_HOME"] = str(self.home)
        self.addCleanup(self._restore_env)

    def _restore_env(self):
        # Exact restore: keys setup added (a
        # TEENY_BROKER_HOME that started unset) are
        # removed again, not merely overwritten.
        for key in list(os.environ):
            if key not in self._env:
                del os.environ[key]
        os.environ.update(self._env)

    def test_a_refused_connection_is_not_sent_and_a_timeout_is_unanswered(self):
        import urllib.error
        from unittest import mock

        def opener_raising(exc):
            opener = mock.Mock()
            opener.open.side_effect = exc
            return mock.Mock(return_value=opener)

        refused = urllib.error.URLError(ConnectionRefusedError("refused"))
        with mock.patch.object(self.client.urllib.request, "build_opener",
                               opener_raising(refused)):
            out = self.client._call("/gh", {})
        self.assertEqual(out["client_error"], "not_sent")
        timed_out = urllib.error.URLError(TimeoutError("timed out"))
        with mock.patch.object(self.client.urllib.request, "build_opener",
                               opener_raising(timed_out)):
            out = self.client._call("/gh", {})
        self.assertEqual(out["client_error"], "unanswered")

    def test_a_non_json_answer_is_unanswered(self):
        from unittest import mock
        resp = mock.MagicMock()
        resp.read.return_value = b"not json"
        opener = mock.Mock()
        opener.open.return_value.__enter__ = mock.Mock(return_value=resp)
        opener.open.return_value.__exit__ = mock.Mock(return_value=False)
        with mock.patch.object(self.client.urllib.request, "build_opener",
                               return_value=opener):
            out = self.client._call("/gh", {})
        self.assertEqual(out["client_error"], "unanswered")


class LastGoodQueueRepairTest(unittest.TestCase):
    """bin/lib/last_good.py: the deferred-queue repair runs
    before a last-good fallback may boot the older tick."""

    def setUp(self):
        import importlib.util

        spec = importlib.util.spec_from_file_location("last_good", REPO / "bin" / "lib" / "last_good.py")
        self.last_good = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.last_good)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "checkout"
        self.state = Path(tmp.name) / "state"
        self.root.mkdir()

        def git(*args):
            proc = subprocess.run(["git", "-C", str(self.root), *args],
                                  capture_output=True, text=True, check=True)
            return proc.stdout.strip()

        self.git = git
        git("init", "-q", "-b", "main")
        git("config", "user.name", "t")
        git("config", "user.email", "t@example.invalid")
        git("config", "commit.gpgsign", "false")
        (self.root / "f").write_text("good\n")
        git("add", "f")
        git("commit", "-q", "-m", "good")
        self.good = git("rev-parse", "HEAD")
        (self.root / "f").write_text("promoted\n")
        git("commit", "-q", "-am", "promoted")
        self.bad = git("rev-parse", "HEAD")
        self.queue_dir = self.state / "tick"
        self.queue_dir.mkdir(parents=True)

    def test_fallback_repairs_the_queue_before_booting_the_older_tick(self):
        # The current tick stopped after writing the fenced
        # terminal record and before rewriting the shared
        # queue: the plain twin of the decided reply_x and
        # the plain copy of the fenced create still stand in
        # deferred.json, where the older reader — which
        # reads only that file — would dispatch them.
        intent = {"repo": "tiny-terminal/brain", "title": "T", "text": "words"}
        (self.queue_dir / "deferred-fenced.json").write_text(json.dumps([
            {"do": "reply_x", "tick": "t1", "n": 0, "intent": {"text": "hi"},
             "terminal": {"status": "refused"}},
            {"do": "open_issue_fenced", "fenced": True, "op": "0123456789abcdef0123456789abcdef",
             "tick": "t2", "n": 1, "intent": intent}]))
        (self.queue_dir / "deferred.json").write_text(json.dumps([
            {"do": "reply_x", "tick": "t1", "n": 0, "intent": {"text": "hi"}},
            {"do": "open_issue", "tick": "t2", "n": 1, "intent": intent},
            {"do": "open_issue", "tick": "t4", "n": 0, "intent": {"repo": "tiny-terminal/brain",
                                                                   "title": "U", "text": "more"}},
            {"do": "post_x", "tick": "t3", "n": 0, "intent": {"text": "later"}}]))
        self.last_good.record(self.root, self.state, self.good)
        ok, _detail = self.last_good.fallback(self.root, self.state, "the doctor failed")
        self.assertTrue(ok)
        self.assertEqual(self.git("rev-parse", "HEAD"), self.good)
        shared = json.loads((self.queue_dir / "deferred.json").read_text())
        # The undecided post_x is a held publication:
        # it fences with the creates, because the
        # older reader would dispatch it before ever
        # checking its hold's age.
        self.assertEqual([(item["do"], item["tick"]) for item in shared], [])
        fenced = json.loads((self.queue_dir / "deferred-fenced.json").read_text())
        self.assertEqual(sorted(item["tick"] for item in fenced), ["t1", "t2", "t3", "t4"])
        moved = next(item for item in fenced if item["tick"] == "t4")
        self.assertEqual(moved["do"], "open_issue_fenced")
        held = next(item for item in fenced if item["tick"] == "t3")
        self.assertEqual(held["do"], "post_x")

    def test_an_unreadable_queue_keeps_the_older_tick_stopped(self):
        # The fenced file cannot be read: the merge cannot
        # run, so the fallback fails and the older tick is
        # never booted over an unrepaired queue.
        (self.queue_dir / "deferred-fenced.json").write_text("not json")
        (self.queue_dir / "deferred.json").write_text(json.dumps([
            {"do": "reply_x", "tick": "t1", "n": 0, "intent": {"text": "hi"}}]))
        self.last_good.record(self.root, self.state, self.good)
        ok, why = self.last_good.fallback(self.root, self.state, "the doctor failed")
        self.assertFalse(ok)
        self.assertIn("deferred", why)
        self.assertEqual(self.git("rev-parse", "HEAD"), self.bad)
        self.assertFalse((self.state / "spine-fallback.json").exists())


if __name__ == "__main__":
    unittest.main()


class BrokerClientHttpErrorBodyTest(unittest.TestCase):
    """An HTTP error whose body cannot be read is
    unanswered, never not_sent: the broker answered
    with headers, so the request was sent."""

    def test_unreadable_error_body_is_unanswered(self):
        import importlib.util
        import io
        import urllib.error
        from unittest import mock

        spec = importlib.util.spec_from_file_location(
            "broker_client_524", REPO / "bin" / "lib" / "broker_client.py")
        client = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(client)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        (home / ".broker-url").write_text("http://127.0.0.1:9")
        (home / ".broker-token").write_text("tok")
        env = dict(os.environ)
        os.environ.pop("TEENY_BOX", None)
        os.environ["TEENY_BROKER_HOME"] = str(home)
        def restore():
            for key in list(os.environ):
                if key not in env:
                    del os.environ[key]
            os.environ.update(env)
        self.addCleanup(restore)

        class BrokenBody(io.BytesIO):
            def read(self, *args):
                raise OSError("body lost")

        error = urllib.error.HTTPError("http://127.0.0.1:9/gh", 500, "boom", {}, BrokenBody())
        opener = mock.Mock()
        opener.open.side_effect = error
        with mock.patch.object(client.urllib.request, "build_opener",
                               mock.Mock(return_value=opener)):
            out = client._call("/gh", {})
        self.assertEqual(out["client_error"], "unanswered")
