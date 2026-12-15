"""home/tools/x-silence: one issue when nothing lands on X for 6 hours (#1961).

Each test runs the tool as the box would, with a fake `$TEENY_CLI` whose
`pulse` answers what the test puts in a file and whose `gh` verbs record
what the tool asked for and answer in the broker's envelope
({"status": "ok", "result": {...}}). Time is pinned with X_SILENCE_NOW.
The first run of a tool with no ledger only seeds it and opens
nothing, so most tests run once to seed and again to open.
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
  if [ "$2" = issues ]; then
    BODY="$3" python3 -c 'import json,os; p=os.environ["FAKE_DIR"]+"/gh-issues.json"; items=json.load(open(p)) if os.path.exists(p) else [{"number": 1, "title": "an old issue", "created_at": "2020-01-01T00:00:00Z", "labels": []}, {"number": 2, "title": "an old alarm", "created_at": "2020-01-01T00:00:00Z", "labels": ["x-silence"]}]; label=json.loads(os.environ["BODY"]).get("label"); items=[i for i in items if label in (i.get("labels") or [])] if label else items; q=os.environ["FAKE_DIR"]+"/gh-omitted"; omitted=int(open(q).read()) if os.path.exists(q) else 0; print(json.dumps({"status":"ok","result":{"issues":items},"omitted":omitted}))'
    exit 0
  fi
  if [ "$2" = open-issue ]; then
    if [ -f "$FAKE_DIR/gh-dryrun" ]; then
      echo '{"status": "ok", "result": {"dry_run": true, "would_open_issue": "tiny-terminal/brain"}}'
      exit 0
    fi
    opens=$(cat "$FAKE_DIR/gh-open-count" 2>/dev/null || echo 0)
    opens=$((opens + 1))
    echo "$opens" > "$FAKE_DIR/gh-open-count"
    BODY="$3" NUM="$((4241 + opens))" python3 -c 'import json,os; p=os.environ["FAKE_DIR"]+"/gh-issues.json"; items=json.load(open(p)) if os.path.exists(p) else [{"number": 1, "title": "an old issue", "created_at": "2020-01-01T00:00:00Z", "labels": []}, {"number": 2, "title": "an old alarm", "created_at": "2020-01-01T00:00:00Z", "labels": ["x-silence"]}]; body=json.loads(os.environ["BODY"]); items.append({"number": int(os.environ["NUM"]), "title": body.get("title"), "created_at": "2026-12-14T07:30:00Z", "labels": body.get("labels") or []}); json.dump(items, open(p, "w"))'
    if [ -f "$FAKE_DIR/gh-open-lost" ]; then echo '{"status": "error"}'; exit 0; fi
    echo "{\\"status\\": \\"ok\\", \\"result\\": {\\"opened_issue\\": \\"tiny-terminal/brain\\", \\"number\\": $((4241 + opens))}}"
    exit 0
  fi
  if [ "$2" = comment ]; then
    if [ -f "$FAKE_DIR/gh-refuse-comment" ]; then
      echo '{"status": "refused", "reason": "the guard refused"}'
      exit 0
    fi
    echo '{"status": "ok", "result": {"commented": "tiny-terminal/brain", "number": 4242}}'
    exit 0
  fi
  if [ "$2" = close-issue ]; then
    if [ -f "$FAKE_DIR/gh-refuse-close" ]; then
      echo '{"status": "refused", "reason": "the guard refused"}'
      exit 0
    fi
    BODY="$3" python3 -c 'import json,os; p=os.environ["FAKE_DIR"]+"/gh-issues.json"; items=json.load(open(p)) if os.path.exists(p) else []; number=json.loads(os.environ["BODY"]).get("number"); items=[i for i in items if i.get("number") != number]; json.dump(items, open(p, "w"))' || { echo '{"status": "error"}'; exit 0; }
    echo '{"status": "ok", "result": {"closed_issue": "tiny-terminal/brain", "number": 4242}}'
    exit 0
  fi
  echo '{"status": "ok", "result": {"closed_issue": "tiny-terminal/brain", "number": 4242}}'
  exit 0
fi
exit 9
"""

# A driver that runs the tool with save_json wrapped so
# work-file saves fail after an allowance the test sets in
# fail-work-saves-after: the only way to fail the cleanup
# republish without failing the snapshot save before it.
DRIVER = """
import importlib.util, os, sys
spec = importlib.util.spec_from_file_location(
    "x_silence_run", os.environ["X_SILENCE_TOOL"])
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
real_save = mod.save_json
fake_dir = os.environ["FAKE_DIR"]
def save_json(path, value):
    after = os.path.join(fake_dir, "fail-work-saves-after")
    if str(path).endswith("x-silence.json") and os.path.exists(after):
        done_path = os.path.join(fake_dir, "work-saves-done")
        done = int(open(done_path).read() or 0) if os.path.exists(done_path) else 0
        if done >= int(open(after).read() or 0):
            raise OSError("injected work save failure after the allowed saves")
        open(done_path, "w").write(str(done + 1))
    return real_save(path, value)
mod.save_json = save_json
raise SystemExit(mod.main(sys.argv[1:]))
"""


def pulse_with(posts=0, replies=0, day=None, examples=None, unsettled_posts=0,
               unsettled_replies=0, answered=0, people_posts=0, best=None):
    """A pulse answer shaped like the producer's: `made` counts every
    landing, the named counts only the ones pulse can name (drawn
    people or settled), and the rest are unnamed."""
    if examples is None:
        examples = ([{"at": day, "text": "x", "replies": 0, "people": 0}] if day is not None else [])
    section = {"posts": {"made": posts, "drew_people": people_posts, "drew_replies": 0,
                         "drew_nobody": posts - unsettled_posts - people_posts,
                         "best": best or [], "drew_nobody_examples": examples},
               "replies": {"made": replies, "answered_back": answered,
                           "no_answer": replies - answered - unsettled_replies,
                           "answered_back_examples": [], "no_answer_examples": []}}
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

    def run_tool(self, now, *argv, user=None, tool=None, restore=None, **extra):
        try:
            proc = subprocess.run([sys.executable, "-I", str(tool or TOOL), *(argv or ("check",))],
                                  capture_output=True, text=True, env=self.env(now, **extra),
                                  timeout=60, user=user)
        finally:
            if restore is not None:
                restore()
        out = json.loads(proc.stdout) if proc.stdout.strip() else None
        return proc.returncode, out, proc.stderr

    def ledger_unwritable(self):
        """Make the ledger folder unwritable for the tool's run: the
        ledger still loads, but every save fails. The work folder
        stays writable, so only the fix keeps the work file intact.

        As root, the tool runs as nobody against a folder nobody
        cannot write, from a world-readable copy, since nobody may
        not be able to read the checkout. As anyone else the folder
        and ledger go read-only for the owner instead: switching
        user would need root and raise before the tool starts. The
        permissions come back when the run ends, so the recovery
        run that follows can save again."""
        if getattr(os, "geteuid", lambda: -1)() != 0:
            ledger = self.own / "alarms.json"
            # The check lock must stay takeable, or the run stops
            # at the lock instead of reaching the ledger failure
            # these tests exercise.
            (self.own / ".x-silence.lock").touch()
            (self.own / ".x-silence.lock").chmod(0o666)
            ledger.chmod(0o444)
            self.own.chmod(0o555)

            def restore():
                for path, mode in ((self.own, 0o755), (ledger, 0o644)):
                    try:
                        path.chmod(mode)
                    except FileNotFoundError:
                        pass  # tearDown already removed the tree

            self.addCleanup(restore)
            return {"restore": restore}
        self.dir.chmod(0o755)
        (self.dir / "bin").chmod(0o755)
        (self.dir / "pulse.json").chmod(0o644)
        log = self.dir / "gh-calls.log"
        if log.exists():
            log.chmod(0o666)
        # The fake issue store must stay writable to nobody, or
        # a close during the ledger failure cannot land and
        # the retry masks that the close was never exercised.
        for name in ("gh-issues.json", "gh-open-count"):
            store = self.dir / name
            if store.exists():
                store.chmod(0o666)
        self.work.parent.chmod(0o777)
        self.work.chmod(0o666)
        (self.own / "alarms.json").chmod(0o644)
        (self.own / ".x-silence.lock").touch()
        (self.own / ".x-silence.lock").chmod(0o666)
        self.own.chmod(0o755)
        tool_copy = self.dir / "x-silence-run.py"
        tool_copy.write_bytes(TOOL.read_bytes())
        tool_copy.chmod(0o644)
        return {"user": "nobody", "tool": tool_copy}

    def seed_and_open(self):
        """A silence from 2026-12-13, seeded at 07:00 and opened at 07:30."""
        self.pulse(pulse_with(posts=3, day="2026-12-13"))
        self.run_tool("2026-12-14T07:00:00Z")
        return self.run_tool("2026-12-14T07:30:00Z")

    def gh_calls(self):
        log = self.dir / "gh-calls.log"
        lines = log.read_text().splitlines() if log.exists() else []
        # The issues search is a read the open makes first, not a
        # write: the call assertions below count writes.
        return [c for c in lines if not c.startswith("issues ")]

    def alarms(self):
        return json.loads((self.own / "alarms.json").read_text())

    def test_seven_hours_silent_opens_exactly_one_issue(self):
        self.pulse(pulse_with(posts=3, day="2026-12-13"))
        code, out, _ = self.run_tool("2026-12-14T07:00:00Z")
        self.assertEqual(code, 0, out)
        self.assertTrue(out["silent"])
        self.assertEqual(out["last_landed_at"], "2026-12-13T23:59:59Z")
        self.assertEqual(out["silence_id"], "2026-12-13T23:59:59Z")
        self.assertIsNone(out["issue"], "the seed run opens nothing")
        self.assertEqual(self.gh_calls(), [])
        code, out, _ = self.run_tool("2026-12-14T07:30:00Z")
        self.assertEqual(code, 0, out)
        self.assertEqual(out["issue"], 4242)
        calls = self.gh_calls()
        self.assertEqual(len(calls), 1)
        self.assertIn("open-issue", calls[0])
        self.assertIn("X silent since 2026-12-13T23:59:59Z", calls[0])
        code, out, _ = self.run_tool("2026-12-14T08:00:00Z")
        self.assertEqual(code, 0, out)
        self.assertEqual(out["issue"], 4242)
        self.assertEqual(len(self.gh_calls()), 1, "a later run opens none")

    def test_a_landed_post_closes_the_issue_with_its_length(self):
        self.seed_and_open()
        self.pulse(pulse_with(posts=4, day="2026-12-14"))
        code, out, _ = self.run_tool("2026-12-14T09:00:00Z")
        self.assertEqual(code, 0, out)
        self.assertFalse(out["silent"])
        self.assertIsNone(out["issue"])
        calls = self.gh_calls()
        self.assertEqual(len(calls), 3)
        self.assertIn("comment", calls[1], "the length comment lands before the close")
        self.assertIn("9.0 hours", calls[1])
        self.assertIn("close-issue", calls[2])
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
        self.assertEqual(self.alarms()["seen"]["count"], 0, "an empty window saves a zero count")
        self.pulse(pulse_with(posts=1, day="2026-12-14"))
        code, out, _ = self.run_tool("2026-12-14T09:00:00Z")
        self.assertEqual(code, 0, out)
        self.assertFalse(out["silent"], "one landing after the empty window ends the silence")
        self.assertEqual(self.alarms()["silences"]["2026-12-14T01:00:00Z"]["state"], "closed")

    def test_an_empty_window_with_only_a_work_file_landing_does_not_crash(self):
        self.work.parent.mkdir(parents=True)
        self.work.write_text(json.dumps(
            {"checked_at": "2026-12-14T01:00:00Z", "silent": False,
             "last_landed_at": "2026-12-14T01:00:00Z", "silent_hours": 0.0,
             "silence_id": None, "issue": None}))
        self.pulse({"status": "ok", "outcomes": {"nothing_recorded": ["x"]}})
        code, out, _ = self.run_tool("2026-12-14T08:00:00Z")
        self.assertEqual(code, 0, out)
        self.assertTrue(out["silent"])
        self.assertEqual(self.alarms()["seen"]["count"], 0)

    def test_a_first_run_with_an_unnamed_landing_seeds_now(self):
        self.pulse(pulse_with(posts=1, unsettled_posts=1))
        code, out, _ = self.run_tool("2026-12-14T07:00:00Z")
        self.assertEqual(code, 0, out)
        self.assertFalse(out["silent"], "an unnamed landing may be minutes old")
        self.assertEqual(out["last_landed_at"], "2026-12-14T07:00:00Z")
        self.assertEqual(self.gh_calls(), [])

    def test_a_netted_landing_is_seen_by_its_new_example(self):
        old = [{"at": "2026-12-11", "text": "a", "replies": 0, "people": 0},
               {"at": "2026-12-13", "text": "b", "replies": 0, "people": 0}]
        self.pulse(pulse_with(posts=2, examples=old))
        self.run_tool("2026-12-14T07:00:00Z")
        new = [{"at": "2026-12-13", "text": "b", "replies": 0, "people": 0},
               {"at": "2026-12-14", "text": "c", "replies": 0, "people": 0}]
        self.pulse(pulse_with(posts=2, examples=new))
        code, out, _ = self.run_tool("2026-12-14T07:30:00Z")
        self.assertEqual(code, 0, out)
        self.assertFalse(out["silent"], "the count netted, but a new example row landed")
        self.assertEqual(out["last_landed_at"], "2026-12-14T07:30:00Z")
        self.assertEqual(self.gh_calls(), [])

    def test_an_unnamed_landing_that_nets_the_count_is_seen(self):
        self.pulse(pulse_with(posts=2, day="2026-12-13"))
        self.run_tool("2026-12-14T07:00:00Z")
        self.pulse(pulse_with(posts=2, day="2026-12-13", unsettled_posts=1))
        code, out, _ = self.run_tool("2026-12-14T07:30:00Z")
        self.assertEqual(code, 0, out)
        self.assertFalse(out["silent"], "the unnamed count grew: something landed")
        self.assertEqual(out["last_landed_at"], "2026-12-14T07:30:00Z")
        self.assertEqual(self.gh_calls(), [])

    def test_a_refused_open_stays_pending_and_retries(self):
        self.pulse(pulse_with(posts=3, day="2026-12-13"))
        self.run_tool("2026-12-14T07:00:00Z")
        (self.dir / "gh-fail").write_text("1")
        code, out, _ = self.run_tool("2026-12-14T07:30:00Z")
        self.assertEqual(code, 0, out)
        self.assertTrue(out["silent"])
        self.assertIsNone(out["issue"])
        self.assertEqual(self.alarms()["silences"][out["silence_id"]]["state"], "alarm_pending")
        (self.dir / "gh-fail").unlink()
        code, out, _ = self.run_tool("2026-12-14T08:00:00Z")
        self.assertEqual(code, 0, out)
        self.assertEqual(out["issue"], 4242)
        opens = [c for c in self.gh_calls() if "open-issue" in c]
        self.assertEqual(len(opens), 1,
                         "the failed run could not search either, so it opened nothing blind")

    def test_an_open_whose_answer_was_lost_is_adopted_not_duplicated(self):
        # An open that created the issue while its answer was lost
        # was retried blind, leaving a duplicate issue. The retry
        # searches the open issues for the silence's title first
        # and adopts the issue that stands.
        self.pulse(pulse_with(posts=3, day="2026-12-13"))
        self.run_tool("2026-12-14T07:00:00Z")
        (self.dir / "gh-open-lost").write_text("1")
        code, out, _ = self.run_tool("2026-12-14T07:30:00Z")
        self.assertEqual(code, 0, out)
        self.assertTrue(out["silent"])
        self.assertIsNone(out["issue"], "the lost answer opens nothing the tool can name")
        self.assertEqual((self.dir / "gh-open-count").read_text().strip(), "1")
        code, out, _ = self.run_tool("2026-12-14T08:00:00Z")
        self.assertEqual(code, 0, out)
        self.assertEqual(out["issue"], 4242, "the standing issue is adopted")
        self.assertEqual((self.dir / "gh-open-count").read_text().strip(), "1",
                         "no second issue was opened")
        entry = self.alarms()["silences"][out["silence_id"]]
        self.assertEqual(entry["state"], "alarmed")
        self.assertEqual(entry["opened_at"], "2026-12-14T07:30:00Z")

    def test_a_lost_open_is_reconciled_before_the_pending_alarm_retires(self):
        # CodeRabbit on #1966: if the open was accepted but its
        # answer lost, the entry stays alarm_pending with no
        # number. A landing before the next silent run must not
        # retire it as closed untracked: the standing issue is
        # reconciled first, then commented and closed.
        self.pulse(pulse_with(posts=3, day="2026-12-13"))
        self.run_tool("2026-12-14T07:00:00Z")
        (self.dir / "gh-open-lost").write_text("1")
        code, out, _ = self.run_tool("2026-12-14T07:30:00Z")
        self.assertEqual(code, 0, out)
        sid = out["silence_id"]
        self.assertEqual(self.alarms()["silences"][sid]["state"], "alarm_pending")
        self.pulse(pulse_with(posts=4, day="2026-12-14"))
        code, out, _ = self.run_tool("2026-12-14T08:00:00Z")
        self.assertEqual(code, 0, out)
        self.assertFalse(out["silent"])
        entry = self.alarms()["silences"][sid]
        self.assertEqual(entry["state"], "closed")
        self.assertEqual(entry["issue"], 4242, "the lost open was reconciled, not orphaned")
        self.assertTrue(any("close-issue" in c for c in self.gh_calls()))
        self.assertEqual((self.dir / "gh-open-count").read_text().strip(), "1")

    def test_a_retry_inside_the_listing_cache_window_adopts_the_standing_issue(self):
        # CodeRabbit on #1967, same lookup here: the cache-window
        # gate used to skip the search entirely, so a standing
        # issue waited out the window unadopted. The gate guards
        # only the create: a positive match is adopted at once,
        # inside the window or not.
        self.pulse(pulse_with(posts=3, day="2026-12-13"))
        self.run_tool("2026-12-14T07:00:00Z")
        (self.dir / "gh-open-lost").write_text("1")
        code, out, _ = self.run_tool("2026-12-14T07:30:00Z")
        self.assertEqual(code, 0, out)
        self.assertIsNone(out["issue"])
        code, out, _ = self.run_tool("2026-12-14T07:35:00Z")
        self.assertEqual(code, 0, out)
        self.assertTrue(out["silent"])
        self.assertEqual(out["issue"], 4242,
                         "the standing issue is adopted inside the window")
        self.assertEqual((self.dir / "gh-open-count").read_text().strip(), "1",
                         "adoption opens no duplicate")

    def test_an_uncertain_open_is_not_retried_against_a_stale_listing(self):
        # CodeRabbit on #1967, same lookup here: an open whose
        # answer was lost could be retried against a listing
        # cached before it landed, opening a duplicate. The
        # attempt is recorded at the create write, and the next
        # create waits until the absence check postdates the
        # attempt by more than the cache span.
        self.pulse(pulse_with(posts=3, day="2026-12-13"))
        self.run_tool("2026-12-14T07:00:00Z")
        (self.dir / "gh-open-lost").write_text("1")
        code, out, _ = self.run_tool("2026-12-14T07:30:00Z")
        self.assertEqual(code, 0, out)
        self.assertIsNone(out["issue"])
        self.assertEqual((self.dir / "gh-open-count").read_text().strip(), "1")
        (self.dir / "gh-open-lost").unlink()
        issues = json.loads((self.dir / "gh-issues.json").read_text())
        (self.dir / "gh-issues.json").write_text(json.dumps(
            [i for i in issues if i["number"] != 4242]))
        code, out, _ = self.run_tool("2026-12-14T07:35:00Z")
        self.assertEqual(code, 0, out)
        self.assertIsNone(out["issue"],
                          "absence inside the cache span opens nothing")
        self.assertEqual((self.dir / "gh-open-count").read_text().strip(), "1",
                         "no duplicate was opened against the stale listing")
        entry = self.alarms()["silences"][out["silence_id"]]
        self.assertEqual(entry["state"], "alarm_pending")
        self.assertEqual(entry["open_attempted_at"], "2026-12-14T07:30:00Z",
                         "the attempt stands at the create write")
        code, out, _ = self.run_tool("2026-12-14T07:45:00Z")
        self.assertEqual(code, 0, out)
        self.assertEqual(out["issue"], 4243,
                         "past the cache span the fresh absence opens")
        self.assertEqual((self.dir / "gh-open-count").read_text().strip(), "2")

    def test_a_reply_landing_as_a_post_ages_out_ends_the_silence(self):
        # CodeRabbit on #1966: a net-zero landing was missed when
        # both count signals stayed unchanged. A reply landing
        # while a post ages out of the window keeps the total and
        # the unnamed count level, but the replies kind grows, and
        # that ends the silence.
        self.seed_and_open()
        self.pulse(pulse_with(posts=2, replies=1, day="2026-12-13"))
        code, out, _ = self.run_tool("2026-12-14T08:00:00Z")
        self.assertEqual(code, 0, out)
        self.assertFalse(out["silent"], "the replies count grew: something landed")
        self.assertEqual(out["last_landed_at"], "2026-12-14T08:00:00Z")
        self.assertEqual(self.alarms()["silences"]["2026-12-13T23:59:59Z"]["state"], "closed")

    def craft_open_silence(self, best_complete=False, best_texts=()):
        """An open silence whose ledger stands at four posts: one
        drew people, two drew nobody, one unnamed, last landed at
        the end of 2026-12-13."""
        import hashlib
        mark = hashlib.sha256(b"posts|2026-12-13|x").hexdigest()[:16]
        settled = hashlib.sha256(b"posts|2026-12-13|w").hexdigest()[:16]
        # read_pulse names the engaged rows among the examples
        # too, so a ledger it wrote carries every best mark in
        # examples as well; a fixture that omits them stands in
        # a state the reader never produces.
        best = [hashlib.sha256(
            f"posts|2026-12-13|{text}".encode()).hexdigest()[:16]
            for text in best_texts]
        sid = "2026-12-13T23:59:59Z"
        ledger = {"silences": {sid: {"state": "alarmed", "issue": 4242,
                                     "opened_at": "2026-12-14T07:30:00Z"}},
                  "seen": {"count": 4, "last_landed_at": sid,
                           "examples": [mark, settled] + best,
                           "unnamed": 1, "kinds": {"posts": 4, "replies": 0},
                           "buckets": {"drew_people": 1, "drew_nobody": 2,
                                       "answered_back": 0, "no_answer": 0},
                           "best_examples": best,
                           "best_complete": best_complete,
                           "settled_complete": True}}
        (self.own / "alarms.json").write_text(json.dumps(ledger), encoding="utf-8")
        self.work.parent.mkdir(parents=True, exist_ok=True)
        self.work.write_text(json.dumps(
            {"checked_at": "2026-12-14T07:30:00Z", "silent": True,
             "last_landed_at": sid, "silent_hours": 7.5, "silence_id": sid,
             "issue": 4242}), encoding="utf-8")
        return sid

    def test_a_settling_landing_netted_against_an_ageing_out_ends_the_silence(self):
        # CodeRabbit on #1966: a landing that settles into
        # drew_nobody while the drew_people post ages out and a
        # fresh landing holds the unnamed count level nets every
        # total. The settling bucket grew with unnamed level: the
        # landing that replaced the settled one is the unnamed
        # that stayed.
        sid = self.craft_open_silence(best_complete=True, best_texts=("engaged",))
        row = lambda text: {"at": "2026-12-13", "text": text, "replies": 0, "people": 0}
        self.pulse(pulse_with(posts=4, unsettled_posts=1, day="2026-12-13",
                              examples=[row("x"), row("w"), row("settled-new")]))
        code, out, _ = self.run_tool("2026-12-14T08:00:00Z")
        self.assertEqual(code, 0, out)
        self.assertFalse(out["silent"])
        self.assertEqual(out["last_landed_at"], "2026-12-14T08:00:00Z")
        self.assertEqual(self.alarms()["silences"][sid]["state"], "closed")

    def test_lost_engagement_is_not_a_new_landing(self):
        # CodeRabbit on #1966: a settled post can move from
        # drew_people to drew_nobody when a later metrics
        # checkpoint loses its engagement, with count and unnamed
        # unchanged. That growth must not reset the last landing
        # or close the alarm: the newly settled mark is one pulse
        # already named among the engaged rows.
        sid = self.craft_open_silence(best_complete=True, best_texts=("engaged",))
        # The settled examples name all three settled posts —
        # x and w unchanged, engaged newly settled — so both
        # buckets read fully named and only the identity check
        # (engaged was already named, among the examples and
        # the engaged rows alike, as read_pulse leaves them)
        # keeps this from counting as a landing. A fixture with
        # a settled row missing would leave the settled bucket
        # capped and pass even with the identity check gone.
        row = lambda text: {"at": "2026-12-13", "text": text, "replies": 0, "people": 0}
        self.pulse(pulse_with(posts=4, unsettled_posts=1, day="2026-12-13",
                              examples=[row("x"), row("w"), row("engaged")]))
        code, out, _ = self.run_tool("2026-12-14T08:00:00Z")
        self.assertEqual(code, 0, out)
        self.assertTrue(out["silent"])
        self.assertEqual(out["last_landed_at"], sid)
        self.assertEqual(self.alarms()["silences"][sid]["state"], "alarmed")

    def test_a_hidden_settled_post_surfacing_is_not_a_new_landing(self):
        # CodeRabbit on #1967, same logic here: pulse caps the
        # settled example rows at three too. Two engaged posts
        # and four settled posts stand in the ledger, the fourth
        # settled post hidden by the cap. Both engaged posts lose
        # their engagement while one settled post gains it:
        # nothing lands, the settled count rises by one and the
        # engaged count falls by one, and the hidden settled post
        # surfaces in drew_nobody_examples with an identity never
        # seen. While the settled bucket outgrows the rows pulse
        # returns, that identity proves nothing.
        import hashlib
        def mark(text):
            return hashlib.sha256(f"posts|2026-12-13|{text}".encode()).hexdigest()[:16]
        sid = "2026-12-13T23:59:59Z"
        ledger = {"silences": {sid: {"state": "alarmed", "issue": 4242,
                                     "opened_at": "2026-12-14T07:30:00Z"}},
                  "seen": {"count": 7, "last_landed_at": sid,
                           "examples": [mark("s1"), mark("s2"), mark("s3"),
                                        mark("e1"), mark("e2")],
                           "unnamed": 1, "kinds": {"posts": 7, "replies": 0},
                           "buckets": {"drew_people": 2, "drew_nobody": 4,
                                       "answered_back": 0, "no_answer": 0},
                           "best_examples": [mark("e1"), mark("e2")],
                           "best_complete": True, "settled_complete": False}}
        (self.own / "alarms.json").write_text(json.dumps(ledger), encoding="utf-8")
        self.work.parent.mkdir(parents=True, exist_ok=True)
        self.work.write_text(json.dumps(
            {"checked_at": "2026-12-14T07:30:00Z", "silent": True,
             "last_landed_at": sid, "silent_hours": 7.5, "silence_id": sid,
             "issue": 4242}), encoding="utf-8")
        row = lambda text: {"at": "2026-12-13", "text": text, "replies": 0, "people": 0}
        self.pulse(pulse_with(posts=7, unsettled_posts=1, people_posts=1,
                              day="2026-12-13",
                              examples=[row("s1"), row("s2"), row("s4")],
                              best=[row("s3")]))
        code, out, _ = self.run_tool("2026-12-14T08:00:00Z")
        self.assertEqual(code, 0, out)
        self.assertTrue(out["silent"], "the capped-out settled post surfaced; nothing landed")
        self.assertEqual(out["last_landed_at"], sid)
        self.assertEqual(self.alarms()["silences"][sid]["state"], "alarmed")

    def test_engagement_moving_a_post_between_buckets_ends_nothing(self):
        # A post gaining engagement moves drew_nobody to
        # drew_people: discovery, not a landing. The silence stands.
        sid = self.craft_open_silence()
        self.pulse(pulse_with(posts=4, unsettled_posts=1, people_posts=2,
                              day="2026-12-13"))
        code, out, _ = self.run_tool("2026-12-14T08:00:00Z")
        self.assertEqual(code, 0, out)
        self.assertTrue(out["silent"])
        self.assertEqual(out["last_landed_at"], sid)
        self.assertEqual(self.alarms()["silences"][sid]["state"], "alarmed")

    def test_settling_alone_moves_no_landing(self):
        # The unnamed landing settles into drew_nobody: the bucket
        # grows but unnamed falls by the same step, so nothing new
        # landed and the last landing stands where it was.
        sid = self.craft_open_silence()
        self.pulse(pulse_with(posts=4, people_posts=1, day="2026-12-13"))
        code, out, _ = self.run_tool("2026-12-14T08:00:00Z")
        self.assertEqual(code, 0, out)
        self.assertTrue(out["silent"])
        self.assertEqual(out["last_landed_at"], sid)

    def test_a_dry_run_open_is_not_an_open(self):
        self.pulse(pulse_with(posts=3, day="2026-12-13"))
        self.run_tool("2026-12-14T07:00:00Z")
        (self.dir / "gh-dryrun").write_text("1")
        code, out, _ = self.run_tool("2026-12-14T07:30:00Z")
        self.assertEqual(code, 0, out)
        self.assertIsNone(out["issue"])
        self.assertEqual(self.alarms()["silences"][out["silence_id"]]["state"], "alarm_pending")

    def test_a_refused_close_stays_open_and_retries(self):
        self.seed_and_open()
        (self.dir / "gh-refuse-close").write_text("1")
        self.pulse(pulse_with(posts=4, day="2026-12-14"))
        code, out, _ = self.run_tool("2026-12-14T09:00:00Z")
        self.assertEqual(code, 0, out)
        self.assertFalse(out["silent"])
        entry = self.alarms()["silences"]["2026-12-13T23:59:59Z"]
        self.assertEqual(entry["state"], "alarmed", "a refused close is not a close")
        self.assertEqual(entry["issue"], 4242)
        (self.dir / "gh-refuse-close").unlink()
        code, out, _ = self.run_tool("2026-12-14T09:30:00Z")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.alarms()["silences"]["2026-12-13T23:59:59Z"]["state"], "closed")
        closes = [c for c in self.gh_calls() if "close-issue" in c]
        self.assertEqual(len(closes), 2)
        comments = [c for c in self.gh_calls() if c.startswith("comment")]
        self.assertEqual(len(comments), 1, "the retry closes alone, it does not repost the comment")

    def test_a_refused_close_keeps_the_first_ending_time(self):
        self.seed_and_open()
        (self.dir / "gh-refuse-close").write_text("1")
        self.pulse(pulse_with(posts=4, day="2026-12-14"))
        code, out, _ = self.run_tool("2026-12-14T09:00:00Z")
        self.assertEqual(code, 0, out)
        entry = self.alarms()["silences"]["2026-12-13T23:59:59Z"]
        self.assertEqual(entry["ended_at"], "2026-12-14T09:00:00Z")
        self.assertTrue(entry["close_commented"])
        (self.dir / "gh-refuse-close").unlink()
        self.pulse(pulse_with(posts=5, day="2026-12-14"))
        code, out, _ = self.run_tool("2026-12-14T10:00:00Z")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.alarms()["silences"]["2026-12-13T23:59:59Z"]["state"], "closed")
        comments = [c for c in self.gh_calls() if c.startswith("comment")]
        self.assertEqual(len(comments), 1)
        self.assertIn("9.0 hours", comments[0], "the silence ended at 09:00, not at the 10:00 retry")

    def test_a_refused_comment_waits_before_closing(self):
        self.seed_and_open()
        (self.dir / "gh-refuse-comment").write_text("1")
        self.pulse(pulse_with(posts=4, day="2026-12-14"))
        code, out, _ = self.run_tool("2026-12-14T09:00:00Z")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.alarms()["silences"]["2026-12-13T23:59:59Z"]["state"], "alarmed")
        closes = [c for c in self.gh_calls() if "close-issue" in c]
        self.assertEqual(closes, [], "no close before its comment lands")
        (self.dir / "gh-refuse-comment").unlink()
        code, out, _ = self.run_tool("2026-12-14T09:30:00Z")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.alarms()["silences"]["2026-12-13T23:59:59Z"]["state"], "closed")

    def test_a_newly_listed_example_from_the_same_day_is_not_a_landing(self):
        rows = [{"at": "2026-12-14", "text": t, "replies": 0, "people": 0} for t in "abc"]
        self.pulse(pulse_with(posts=4, examples=rows))
        code, out, _ = self.run_tool("2026-12-14T07:00:00Z")
        self.assertEqual(code, 0, out)
        self.assertEqual(out["last_landed_at"], "2026-12-14T07:00:00Z")
        churned = [{"at": "2026-12-14", "text": t, "replies": 0, "people": 0} for t in "dab"]
        self.pulse(pulse_with(posts=4, examples=churned))
        code, out, _ = self.run_tool("2026-12-14T14:00:00Z")
        self.assertEqual(code, 0, out)
        self.assertEqual(out["last_landed_at"], "2026-12-14T07:00:00Z",
                         "engagement surfaced an old post; nothing landed")
        self.assertTrue(out["silent"])
        self.assertEqual(out["issue"], 4242)

    def test_corrupt_recovery_keeps_the_baseline_and_the_issue_open(self):
        self.seed_and_open()
        (self.own / "alarms.json").write_text("{torn")
        self.pulse(pulse_with(posts=3, day="2026-12-13", unsettled_posts=1))
        code, out, stderr = self.run_tool("2026-12-14T08:00:00Z")
        self.assertEqual(code, 0, out)
        self.assertIn("corrupt", stderr)
        self.assertEqual(out["last_landed_at"], "2026-12-13T23:59:59Z",
                         "the work file's landing, not a recovery seed at now")
        self.assertTrue(out["silent"])
        self.assertEqual(out["issue"], 4242)
        entry = self.alarms()["silences"]["2026-12-13T23:59:59Z"]
        self.assertEqual(entry["state"], "alarmed", "recovery itself does not end the silence")
        closes = [c for c in self.gh_calls() if "close-issue" in c or c.startswith("comment")]
        self.assertEqual(closes, [])
        code, out, _ = self.run_tool("2026-12-14T08:30:00Z")
        self.assertEqual(code, 0, out)
        self.assertTrue(out["silent"], "the unchanged unnamed landing still ends nothing")
        self.assertEqual(out["issue"], 4242)

    def test_a_work_file_issue_is_adopted_before_ended_silences_close(self):
        self.seed_and_open()
        ledger = self.alarms()
        ledger["silences"]["2026-12-13T23:59:59Z"] = {"state": "alarm_pending"}
        (self.own / "alarms.json").write_text(json.dumps(ledger))
        self.pulse(pulse_with(posts=4, day="2026-12-14"))
        code, out, _ = self.run_tool("2026-12-14T09:00:00Z")
        self.assertEqual(code, 0, out)
        self.assertFalse(out["silent"])
        entry = self.alarms()["silences"]["2026-12-13T23:59:59Z"]
        self.assertEqual(entry["state"], "closed")
        self.assertEqual(entry["issue"], 4242, "the adopted issue was closed, not orphaned")
        calls = self.gh_calls()
        self.assertTrue(any(c.startswith("comment") for c in calls))
        self.assertTrue(any("close-issue" in c for c in calls))

    def test_an_adoption_that_cannot_be_saved_keeps_the_work_file_record(self):
        self.seed_and_open()
        ledger = self.alarms()
        ledger["silences"]["2026-12-13T23:59:59Z"] = {"state": "alarm_pending"}
        (self.own / "alarms.json").write_text(json.dumps(ledger))
        work_before = self.work.read_text()
        self.pulse(pulse_with(posts=4, day="2026-12-14"))
        code, out, stderr = self.run_tool("2026-12-14T09:00:00Z", **self.ledger_unwritable())
        self.assertEqual(code, 2, out)
        self.assertIn("could not record", stderr)
        self.assertEqual(out["silence_id"], "2026-12-13T23:59:59Z")
        self.assertEqual(out["issue"], 4242)
        self.assertEqual(self.work.read_text(), work_before,
                         "the work file stays the recovery record")
        self.assertEqual(self.alarms()["silences"]["2026-12-13T23:59:59Z"]["state"],
                         "alarm_pending", "nothing was recorded, so nothing may close")
        self.assertEqual([c for c in self.gh_calls() if c.startswith("comment")
                          or "close-issue" in c], [],
                         "the ended silence waits for a recorded adoption")
        code, out, _ = self.run_tool("2026-12-14T09:30:00Z")
        self.assertEqual(code, 0, out)
        entry = self.alarms()["silences"]["2026-12-13T23:59:59Z"]
        self.assertEqual(entry["state"], "closed")
        self.assertEqual(entry["issue"], 4242, "storage recovered: the issue is closed, not orphaned")

    def test_a_recovery_that_cannot_be_saved_keeps_the_work_file_record(self):
        self.seed_and_open()
        (self.own / "alarms.json").write_text("{torn")
        work_before = self.work.read_text()
        code, out, stderr = self.run_tool("2026-12-14T08:00:00Z", **self.ledger_unwritable())
        self.assertEqual(code, 2, out)
        self.assertIn("could not record", stderr)
        self.assertEqual(out["issue"], 4242)
        self.assertEqual(self.work.read_text(), work_before)
        code, out, _ = self.run_tool("2026-12-14T08:30:00Z")
        self.assertEqual(code, 0, out)
        self.assertEqual(out["issue"], 4242, "the recovered issue, not a second one")
        entry = self.alarms()["silences"]["2026-12-13T23:59:59Z"]
        self.assertEqual(entry["state"], "alarmed")
        self.assertEqual(entry["issue"], 4242)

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

    def test_alarms_that_are_not_utf8_are_corruption_not_a_crash(self):
        (self.own / "alarms.json").write_bytes(b"\xff\xfe{torn")
        self.pulse(pulse_with(posts=3, day="2026-12-13"))
        code, out, stderr = self.run_tool("2026-12-14T07:00:00Z")
        self.assertEqual(code, 0, out)
        self.assertIn("corrupt", stderr)
        self.assertEqual(self.gh_calls(), [])

    def test_corrupt_alarms_recovers_the_open_issue_from_the_work_file(self):
        self.seed_and_open()
        (self.own / "alarms.json").write_text("{torn")
        code, out, stderr = self.run_tool("2026-12-14T08:00:00Z")
        self.assertEqual(code, 0, out)
        self.assertIn("corrupt", stderr)
        self.assertEqual(out["issue"], 4242, "the recovered issue, not a second one")
        opens = [c for c in self.gh_calls() if "open-issue" in c]
        self.assertEqual(len(opens), 1)
        entry = self.alarms()["silences"]["2026-12-13T23:59:59Z"]
        self.assertEqual(entry["state"], "alarmed")
        self.assertEqual(entry["issue"], 4242)

    def test_the_ledger_defaults_to_the_working_folder(self):
        home = self.dir / "boxhome"
        home.mkdir()
        self.pulse(pulse_with(posts=1, day="2026-12-14"))
        env = self.env("2026-12-14T01:00:00Z")
        del env["X_SILENCE_DIR"]
        proc = subprocess.run([sys.executable, "-I", str(TOOL), "check"],
                              capture_output=True, text=True, env=env, cwd=home, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue((home / "alarms.json").exists(), "the box working folder holds the ledger")
        self.assertFalse((self.own / "alarms.json").exists())

    def test_an_unwritable_work_file_exits_2(self):
        self.pulse(pulse_with(posts=1, day="2026-12-14"))
        blocker = self.dir / "blocker"
        blocker.write_text("a file where the work folder should be")
        code, _, _ = self.run_tool("2026-12-14T01:00:00Z",
                                   X_SILENCE_WORK_FILE=str(blocker / "x-silence.json"))
        self.assertEqual(code, 2)

    def _reap(self, child):
        # Cleanup registered the moment a child starts, so a
        # failure anywhere after it still leaves no process
        # behind. It never raises: a cleanup timeout must
        # not replace the failure that led here.
        if child.poll() is not None:
            return
        child.terminate()
        try:
            child.wait(timeout=10)
        except subprocess.TimeoutExpired:
            child.kill()
            try:
                child.wait(timeout=10)
            except subprocess.TimeoutExpired:
                pass

    def run_behind_holder(self, state, completion_exit, waiter_now,
                          done_publication=None):
        """Run the tool while a holder flocks the lock file.

        The holder signals that it holds the lock, then waits —
        bounded — until /proc/locks shows the tool blocked on
        the flock, so the waiter is provably waiting before the
        holder writes its state (and, unless completion_exit is
        None, the completion record a finished check leaves) and
        lets go. Fixed sleeps cannot prove that: the holder
        could finish before the waiter ever tried the lock."""
        import time
        ready = self.dir / "holder-ready"
        saw_waiter = self.dir / "holder-saw-waiter"
        holder = subprocess.Popen(
            [sys.executable, "-c",
             "import fcntl, json, os, sys, time\n"
             "lock, work, ready, saw = sys.argv[1:5]\n"
             "state = json.loads(sys.argv[5])\n"
             "fd = open(lock, 'a+')\n"
             "fcntl.flock(fd, fcntl.LOCK_EX)\n"
             "open(ready, 'w').write('ready')\n"
             "inode = str(os.stat(lock).st_ino)\n"
             "deadline = time.time() + 25\n"
             "while time.time() < deadline and not os.path.exists(sys.argv[8]):\n"
             "    try:\n"
             "        locks = open('/proc/locks').read()\n"
             "    except OSError:\n"
             "        locks = ''\n"
             "    if any('->' in line and ':' + inode + ' ' in line\n"
             "           for line in locks.splitlines()):\n"
             "        open(saw, 'w').write('waiting')\n"
             "        break\n"
             "    time.sleep(0.02)\n"
             "open(work, 'w').write(json.dumps(state))\n"
             "if sys.argv[6] != 'none':\n"
             "    done = os.path.join(os.path.dirname(lock), '.x-silence.done')\n"
             "    open(done, 'w').write(json.dumps(\n"
             "        {'publication': sys.argv[7] or state.get('publication'),\n"
             "         'checked_at': state['checked_at'], 'exit': int(sys.argv[6])}))\n",
             str(self.own / ".x-silence.lock"), str(self.work), str(ready),
             str(saw_waiter), json.dumps(state),
             "none" if completion_exit is None else str(completion_exit),
             done_publication or "", str(self.dir / "holder-release")])
        self.addCleanup(self._reap, holder)
        waiter = None
        try:
            deadline = time.time() + 30
            while not ready.exists():
                if holder.poll() is not None or time.time() > deadline:
                    self.fail("the lock holder never signalled readiness")
                time.sleep(0.05)
            # Probe flock enforcement now, while the holder
            # provably holds the lock and no waiter exists yet
            # for it to spot and let go over: a second
            # exclusive flock must refuse. Where flock is not
            # enforced, blocking cannot be observed at all and
            # the skip below is the honest answer; everywhere
            # else a waiter finishing early is a failure.
            import fcntl
            probe = open(self.own / ".x-silence.lock", "a+")
            try:
                try:
                    fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    flock_enforced = False
                except BlockingIOError:
                    flock_enforced = True
            finally:
                probe.close()
            if not flock_enforced:
                (self.dir / "holder-release").write_text("release")
                self.skipTest("flock is not enforced on this "
                              "filesystem, so waiter blocking "
                              "cannot be observed")
            waiter = subprocess.Popen(
                [sys.executable, "-I", str(TOOL), "check"],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, env=self.env(waiter_now))
            self.addCleanup(self._reap, waiter)
            # Blocking proof: /proc/locks when readable, else
            # timing — an unblocked check finishes in well under
            # the grace below, so a waiter still running while
            # the holder holds the lock is waiting on it. A
            # waiter that finishes before the holder lets go is
            # not an unobservable case: the lock was not honored,
            # and that is the regression these tests exist to
            # reject, readable /proc/locks or not.
            grace_end = time.time() + 5
            while time.time() < grace_end and not saw_waiter.exists() \
                    and waiter.poll() is None:
                time.sleep(0.05)
            premature = waiter.poll() is not None and not saw_waiter.exists()
            (self.dir / "holder-release").write_text("release")
            stdout, stderr = waiter.communicate(timeout=60)
            if premature:
                self.fail("the waiter finished before the holder "
                          "released the lock: the flock was "
                          "bypassed or not honored")
            out = json.loads(stdout) if stdout.strip() else None
            result = (waiter.returncode, out, stderr)
        finally:
            # Reap without raising: a wait timeout here would
            # replace the readiness failure above with a
            # cleanup error. The registered cleanup reaps
            # again at teardown.
            self._reap(holder)
        return result

    def test_a_second_run_waits_for_the_in_flight_check(self):
        # CodeRabbit on #1966: the lock claim must be atomic, and
        # a second run must answer with the state the in-flight
        # check writes, not the stale one it is about to replace.
        self.pulse(pulse_with(posts=1, day="2026-12-14"))
        self.run_tool("2026-12-14T01:00:00Z")
        state = {"checked_at": "2026-12-14T01:05:00Z", "silent": False,
                 "last_landed_at": "2026-12-14T01:05:00Z", "silent_hours": 0.0,
                 "silence_id": None, "issue": None, "publication": "holder-1"}
        code, out, _ = self.run_behind_holder(state, 0, "2026-12-14T01:06:00Z")
        self.assertEqual(code, 0, out)
        self.assertEqual(out["checked_at"], "2026-12-14T01:05:00Z",
                         "the second run answers with the in-flight check's fresh state")
        self.assertEqual(json.loads(self.work.read_text())["checked_at"],
                         "2026-12-14T01:05:00Z",
                         "the waiting run writes nothing over the fresh state")

    def test_a_waiter_returns_the_failed_holders_exit_code(self):
        # CodeRabbit on #1966: a holder whose check failed wrote
        # a fresh state with silent: null and exited 2. The
        # waiter answered that state with exit 0, reporting a
        # failed check as a good one. The holder's completion
        # record carries its exit code, and the waiter returns
        # it.
        self.pulse(pulse_with(posts=1, day="2026-12-14"))
        self.run_tool("2026-12-14T01:00:00Z")
        state = {"checked_at": "2026-12-14T01:05:00Z", "silent": None,
                 "last_landed_at": "2026-12-14T01:00:00Z", "silent_hours": None,
                 "silence_id": None, "issue": None, "publication": "holder-1"}
        code, out, _ = self.run_behind_holder(state, 2, "2026-12-14T01:06:00Z")
        self.assertEqual(code, 2, out)
        self.assertEqual(out["checked_at"], "2026-12-14T01:05:00Z")
        self.assertIsNone(out["silent"])

    def test_a_waiter_checks_itself_when_the_holder_never_completed(self):
        # A holder that wrote a state but died before its
        # completion record leaves nothing trustworthy to answer
        # with: the waiter runs its own check from the holder's
        # state (its last landing stands), instead of blessing
        # the unfinished check with exit 0.
        self.pulse(pulse_with(posts=1, day="2026-12-14"))
        self.run_tool("2026-12-14T01:00:00Z")
        state = {"checked_at": "2026-12-14T01:05:00Z", "silent": False,
                 "last_landed_at": "2026-12-14T01:05:00Z", "silent_hours": 0.0,
                 "silence_id": None, "issue": None, "publication": "holder-1"}
        self.pulse("not json")
        code, out, _ = self.run_behind_holder(state, None, "2026-12-14T01:06:00Z")
        self.assertEqual(code, 2, out)
        self.assertEqual(out["checked_at"], "2026-12-14T01:06:00Z",
                         "the waiter checked itself")
        self.assertEqual(out["last_landed_at"], "2026-12-14T01:05:00Z",
                         "from the holder's landing, not its own stale read")

    def test_the_check_reloads_the_work_file_under_the_lock(self):
        # CodeRabbit on #1966: check() read the work file before
        # flocking and, when the flock came free at once, checked
        # from that read. A holder finishing between the read
        # and the flock left a newer landing in the file than
        # the one the check held, and a failed pulse then wrote
        # the older landing back over it. The work file is read
        # again under the lock.
        import datetime as dt
        import importlib.util
        spec = importlib.util.spec_from_file_location("x_silence_run", TOOL)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        stale = {"checked_at": "2026-12-14T01:00:00Z",
                 "last_landed_at": "2026-12-14T01:00:00Z"}
        fresh = {"checked_at": "2026-12-14T01:05:00Z",
                 "last_landed_at": "2026-12-14T01:05:00Z"}
        # The third read is the completion record's: check()
        # reads back the state it wrote to name its publication.
        reads = iter([stale, fresh, fresh])
        seen = {}
        module.load_previous = lambda path: next(reads)
        module.run_check = lambda at, folder, work, previous: seen.update(previous) or 0
        os.environ["X_SILENCE_DIR"] = str(self.own)
        try:
            code = module.check(dt.datetime(2026, 12, 14, 1, 6, tzinfo=dt.timezone.utc))
        finally:
            del os.environ["X_SILENCE_DIR"]
        self.assertEqual(code, 0)
        self.assertEqual(seen.get("last_landed_at"), "2026-12-14T01:05:00Z",
                         "the check ran from the state under the lock")

    def test_a_partial_issue_listing_is_not_proof_of_absence(self):
        # CodeRabbit on #1966: the broker clips a listing that
        # outgrows its budget and reports the drop in the
        # envelope's omitted count, which the tool discarded,
        # and a full page of 100 can hide the alarm issue past
        # the page. Either way a no-match read as "absent" and
        # the tool opened a duplicate. A partial listing whose
        # returned prefix does not reach the silence is
        # unreadable; a match in one is still adopted. (A
        # clipped prefix that does reach the silence proves
        # absence — see the clipped-listing test below.)
        self.pulse(pulse_with(posts=3, day="2026-12-13"))
        self.run_tool("2026-12-14T07:00:00Z")
        (self.dir / "gh-omitted").write_text("3")
        recent = [{"number": 5000 + n, "title": f"other {n}",
                   "created_at": "2026-12-14T07:00:00Z",
                   "labels": []} for n in range(5)]
        (self.dir / "gh-issues.json").write_text(json.dumps(recent))
        code, out, _ = self.run_tool("2026-12-14T07:30:00Z")
        self.assertEqual(code, 0, out)
        self.assertTrue(out["silent"])
        self.assertIsNone(out["issue"], "a clipped listing opens nothing")
        self.assertEqual([c for c in self.gh_calls() if "open-issue" in c], [])
        (self.dir / "gh-omitted").unlink()
        full = [{"number": 5000 + n, "title": f"other {n}",
                 "created_at": "2026-12-14T07:00:00Z",
                 "labels": ["x-silence"]} for n in range(100)]
        (self.dir / "gh-issues.json").write_text(json.dumps(full))
        code, out, _ = self.run_tool("2026-12-14T08:00:00Z")
        self.assertEqual(code, 0, out)
        self.assertIsNone(out["issue"], "a full page opens nothing")
        self.assertEqual([c for c in self.gh_calls() if "open-issue" in c], [])
        full[99] = {"number": 4242, "title": "X silent since 2026-12-13T23:59:59Z",
                    "created_at": "2026-12-14T07:30:00Z"}
        (self.dir / "gh-issues.json").write_text(json.dumps(full))
        code, out, _ = self.run_tool("2026-12-14T08:30:00Z")
        self.assertEqual(code, 0, out)
        self.assertEqual(out["issue"], 4242, "a match in a full page is still adopted")
        self.assertEqual([c for c in self.gh_calls() if "open-issue" in c], [])

    def test_the_first_alarm_opens_without_a_labelled_witness(self):
        # CodeRabbit on #1967, same lookup here: absence needed
        # both listings to prove it, but with no labelled issue
        # open the labelled list is empty and an empty list
        # proves nothing — the first alarm could never open.
        # The unlabelled page reaching past the silence holds
        # every issue created after it began, labelled or not.
        self.pulse(pulse_with(posts=3, day="2026-12-13"))
        self.run_tool("2026-12-14T07:00:00Z")
        (self.dir / "gh-issues.json").write_text(json.dumps(
            [{"number": 1, "title": "an old issue",
              "created_at": "2020-01-01T00:00:00Z", "labels": []}]))
        code, out, _ = self.run_tool("2026-12-14T07:30:00Z")
        self.assertEqual(code, 0, out)
        self.assertEqual(out["issue"], 4242,
                         "the first alarm opens on the unlabelled "
                         "page's reach alone")

    def test_a_clipped_listing_that_reaches_the_silence_proves_absence(self):
        # CodeRabbit on #1967, same lookup here: the broker
        # cuts lists from their end to fit its budget, so a
        # clipped listing is a newest-first prefix and
        # everything omitted is older than it. A prefix
        # reaching the silence proves absence; the alarm
        # pending indefinitely on `omitted` alone was the bug.
        self.pulse(pulse_with(posts=3, day="2026-12-13"))
        self.run_tool("2026-12-14T07:00:00Z")
        (self.dir / "gh-omitted").write_text("7")
        (self.dir / "gh-issues.json").write_text(json.dumps(
            [{"number": 1, "title": "an old issue",
              "created_at": "2020-01-01T00:00:00Z", "labels": []}]))
        code, out, _ = self.run_tool("2026-12-14T07:30:00Z")
        self.assertEqual(code, 0, out)
        self.assertEqual(out["issue"], 4242,
                         "a clipped prefix reaching the silence "
                         "proves absence, so it opens")

    def test_the_issue_listings_are_fetched_once_per_check(self):
        # CodeRabbit on #1967, same lookup here: each ended
        # pending entry fetched the same two listing pages
        # again, so accumulated pending entries could spend
        # the check budget on repeated broker timeouts. One
        # fetch serves the check.
        sid_a = "2026-12-12T23:59:59Z"
        sid_b = "2026-12-13T23:59:59Z"
        (self.own / "alarms.json").write_text(json.dumps(
            {"silences": {
                sid_a: {"state": "alarm_pending",
                        "open_attempted_at": "2026-12-14T07:30:00Z"},
                sid_b: {"state": "alarm_pending",
                        "open_attempted_at": "2026-12-14T07:30:00Z"}},
             "seen": {"count": 3, "last_landed_at": sid_b, "examples": [],
                      "unnamed": 0, "kinds": {"posts": 3, "replies": 0},
                      "buckets": {"drew_people": 0, "drew_nobody": 3,
                                  "answered_back": 0, "no_answer": 0}}}),
            encoding="utf-8")
        self.work.parent.mkdir(parents=True, exist_ok=True)
        self.work.write_text(json.dumps(
            {"checked_at": "2026-12-14T07:30:00Z", "silent": True,
             "last_landed_at": sid_b, "silent_hours": 7.5,
             "silence_id": sid_b, "issue": None}), encoding="utf-8")
        self.pulse(pulse_with(posts=4, day="2026-12-14"))
        code, out, _ = self.run_tool("2026-12-14T08:00:00Z")
        self.assertEqual(code, 0, out)
        lines = (self.dir / "gh-calls.log").read_text().splitlines()
        self.assertEqual(len([l for l in lines if l.startswith("issues ")]), 2,
                         "two listings fetched once for both entries")
        silences = self.alarms()["silences"]
        for sid in (sid_a, sid_b):
            self.assertEqual(silences[sid]["absent_since"],
                             "2026-12-14T08:00:00Z")
            self.assertEqual(silences[sid]["ended_at"],
                             "2026-12-14T08:00:00Z")

    def test_a_completion_record_for_another_publication_is_not_reused(self):
        # CodeRabbit on #1967, same lock here: checked_at
        # cannot name a state publication — two checks in the
        # same formatted second share one, so a completion
        # record left by the first lent its exit to the
        # second's state. The waiter reuses an exit only when
        # the record names the fresh state's publication.
        self.pulse(pulse_with(posts=1, day="2026-12-14"))
        self.run_tool("2026-12-14T01:00:00Z")
        state = {"checked_at": "2026-12-14T01:05:00Z", "silent": None,
                 "last_landed_at": "2026-12-14T01:00:00Z", "silent_hours": None,
                 "silence_id": None, "issue": None, "publication": "holder-2"}
        code, out, _ = self.run_behind_holder(
            state, 0, "2026-12-14T01:06:00Z", done_publication="holder-1")
        self.assertEqual(code, 0, out)
        self.assertEqual(out["checked_at"], "2026-12-14T01:06:00Z",
                         "the waiter ran its own check instead of "
                         "borrowing the other publication's exit")
        self.assertFalse(out["silent"])

    def test_a_page_shortened_by_a_pull_request_is_not_proof_of_absence(self):
        # CodeRabbit on #1966: the hand drops pull requests
        # from the page it fetched, so a full page of 100 with
        # one pull request on it comes back as 99 issues and
        # reads as "not full" — the alarm can stand past it.
        # What proves absence is the page's reach: it holds
        # every open item created after its oldest item, and
        # an alarm was created after the silence began. A page
        # of 99 that reaches only to after the silence proves
        # nothing; the same page reaching back past it does.
        self.pulse(pulse_with(posts=3, day="2026-12-13"))
        self.run_tool("2026-12-14T07:00:00Z")
        short = [{"number": 5000 + n, "title": f"other {n}",
                  "created_at": "2026-12-14T07:00:00Z",
                  "labels": ["x-silence"]} for n in range(99)]
        (self.dir / "gh-issues.json").write_text(json.dumps(short))
        code, out, _ = self.run_tool("2026-12-14T07:30:00Z")
        self.assertEqual(code, 0, out)
        self.assertIsNone(out["issue"],
                          "99 issues reaching only past the silence open nothing")
        self.assertEqual([c for c in self.gh_calls() if "open-issue" in c], [])
        short[98] = {"number": 5098, "title": "older than the silence",
                     "created_at": "2026-12-13T20:00:00Z",
                     "labels": ["x-silence"]}
        (self.dir / "gh-issues.json").write_text(json.dumps(short))
        code, out, _ = self.run_tool("2026-12-14T08:00:00Z")
        self.assertEqual(code, 0, out)
        self.assertEqual(out["issue"], 4242,
                         "a page reaching past the silence proves absence, so it opens")
        opens = [c for c in self.gh_calls() if "open-issue" in c]
        self.assertEqual(len(opens), 1)
        self.assertIn('"x-silence"', opens[0],
                      "the alarm carries the label the lookup searches under")

    def test_an_empty_filtered_listing_is_not_proof_of_absence(self):
        # CodeRabbit on #1966: the hand drops pull requests after
        # fetching the page, so a first page of 100 pull requests
        # filters to an empty list with nothing omitted, and an
        # older unlabelled alarm can stand on the next page. An
        # empty list has no oldest issue to bound the page's
        # reach, so it proves nothing: nothing opens on it, and a
        # pending alarm does not retire on it either.
        self.pulse(pulse_with(posts=3, day="2026-12-13"))
        self.run_tool("2026-12-14T07:00:00Z")
        (self.dir / "gh-issues.json").write_text("[]")
        code, out, _ = self.run_tool("2026-12-14T07:30:00Z")
        self.assertEqual(code, 0, out)
        self.assertTrue(out["silent"])
        self.assertIsNone(out["issue"],
                          "an empty filtered listing opens nothing")
        self.assertEqual([c for c in self.gh_calls() if "open-issue" in c], [])
        sid = self.craft_pending_silence()
        self.pulse(pulse_with(posts=4, day="2026-12-14"))
        code, out, _ = self.run_tool("2026-12-14T08:30:00Z")
        self.assertEqual(code, 0, out)
        entry = self.alarms()["silences"][sid]
        self.assertEqual(entry["state"], "alarm_pending",
                         "an empty listing retires nothing")
        self.assertNotIn("absent_since", entry,
                         "an empty listing records no absence")

    def craft_capped_settled_silence(self):
        """An open silence with the settled bucket capped: four
        settled posts stand in the ledger but only three example
        rows name them, one engaged post, one unnamed, last
        landed at the end of 2026-12-13."""
        import hashlib
        def mark(text, day="2026-12-13"):
            return hashlib.sha256(f"posts|{day}|{text}".encode()).hexdigest()[:16]
        sid = "2026-12-13T23:59:59Z"
        ledger = {"silences": {sid: {"state": "alarmed", "issue": 4242,
                                     "opened_at": "2026-12-14T07:30:00Z"}},
                  "seen": {"count": 6, "last_landed_at": sid,
                           "examples": [mark("s1"), mark("s2"), mark("s3"),
                                        mark("e1", "2026-12-12")],
                           "unnamed": 1, "kinds": {"posts": 6, "replies": 0},
                           "buckets": {"drew_people": 1, "drew_nobody": 4,
                                       "answered_back": 0, "no_answer": 0},
                           "best_examples": [mark("e1", "2026-12-12")],
                           "best_complete": True, "settled_complete": False}}
        (self.own / "alarms.json").write_text(json.dumps(ledger), encoding="utf-8")
        self.work.parent.mkdir(parents=True, exist_ok=True)
        self.work.write_text(json.dumps(
            {"checked_at": "2026-12-14T07:30:00Z", "silent": True,
             "last_landed_at": sid, "silent_hours": 7.5, "silence_id": sid,
             "issue": 4242}), encoding="utf-8")
        return sid

    def test_an_untakeable_lock_stops_the_check(self):
        # CodeRabbit on #1966: a lock that cannot be taken (here
        # the lock path is a directory) must stop the check, not
        # run it unlocked beside a holder.
        self.pulse(pulse_with(posts=1, day="2026-12-14"))
        (self.own / ".x-silence.lock").mkdir()
        code, out, stderr = self.run_tool("2026-12-14T08:00:00Z")
        self.assertEqual(code, 2, stderr)
        self.assertIsNone(out)
        self.assertFalse(self.work.exists())

    def test_a_capped_settled_bucket_still_sees_a_watermark_day_landing(self):
        # CodeRabbit on #1966: the engaged post ages out, the
        # unnamed post settles, and a fresh landing holds the
        # unnamed count level — the total is flat and the
        # settled bucket grows 4 to 5, but its example rows are
        # capped at three, so the completeness the tie-break
        # asked for is false and the landing was missed. The
        # newly named settled post landed on the watermark day:
        # it was the unnamed one, and the unnamed that stayed
        # is a landing.
        sid = self.craft_capped_settled_silence()
        row = lambda text, day="2026-12-13": {"at": day, "text": text, "replies": 0, "people": 0}
        self.pulse(pulse_with(posts=6, unsettled_posts=1, day="2026-12-13",
                              examples=[row("s1"), row("s2"), row("settled-new")]))
        code, out, _ = self.run_tool("2026-12-14T08:00:00Z")
        self.assertEqual(code, 0, out)
        self.assertFalse(out["silent"])
        self.assertEqual(out["last_landed_at"], "2026-12-14T08:00:00Z")
        self.assertEqual(self.alarms()["silences"][sid]["state"], "closed")

    def test_a_capped_settled_bucket_ignores_an_old_engagement_loss(self):
        # The same capped shape, but the newly named settled
        # post is an old one (2026-12-11, before the watermark
        # day) that lost its engagement: the settled bucket
        # grows on engagement loss alone, nothing landed, and
        # the watermark-day tie-break must not fire for it.
        sid = self.craft_capped_settled_silence()
        row = lambda text, day="2026-12-13": {"at": day, "text": text, "replies": 0, "people": 0}
        self.pulse(pulse_with(posts=6, unsettled_posts=1, day="2026-12-13",
                              examples=[row("s1"), row("s2"), row("old-loss", "2026-12-11")]))
        code, out, _ = self.run_tool("2026-12-14T08:00:00Z")
        self.assertEqual(code, 0, out)
        self.assertTrue(out["silent"], "an old post lost its engagement; nothing landed")
        self.assertEqual(out["last_landed_at"], sid)
        self.assertEqual(self.alarms()["silences"][sid]["state"], "alarmed")

    def test_a_capped_settled_bucket_ignores_a_known_watermark_day_loss(self):
        # The watermark-day tie-break's other exclusion: the
        # newly named settled post stands on the watermark day
        # itself, so the day rule cannot tell it from the
        # settling landing — but pulse already named it among
        # the engaged rows, in the examples and the best rows
        # alike as read_pulse leaves them. It lost its
        # engagement; nothing landed. With the identity
        # exclusions gone this reads as the capped landing
        # above and ends the silence.
        import hashlib
        def mark(text, day="2026-12-13"):
            return hashlib.sha256(f"posts|{day}|{text}".encode()).hexdigest()[:16]
        sid = "2026-12-13T23:59:59Z"
        ledger = {"silences": {sid: {"state": "alarmed", "issue": 4242,
                                     "opened_at": "2026-12-14T07:30:00Z"}},
                  "seen": {"count": 6, "last_landed_at": sid,
                           "examples": [mark("s1"), mark("s2"), mark("s3"),
                                        mark("e1")],
                           "unnamed": 1, "kinds": {"posts": 6, "replies": 0},
                           "buckets": {"drew_people": 1, "drew_nobody": 4,
                                       "answered_back": 0, "no_answer": 0},
                           "best_examples": [mark("e1")],
                           "best_complete": True, "settled_complete": False}}
        (self.own / "alarms.json").write_text(json.dumps(ledger), encoding="utf-8")
        self.work.parent.mkdir(parents=True, exist_ok=True)
        self.work.write_text(json.dumps(
            {"checked_at": "2026-12-14T07:30:00Z", "silent": True,
             "last_landed_at": sid, "silent_hours": 7.5, "silence_id": sid,
             "issue": 4242}), encoding="utf-8")
        row = lambda text: {"at": "2026-12-13", "text": text, "replies": 0, "people": 0}
        self.pulse(pulse_with(posts=6, unsettled_posts=1, day="2026-12-13",
                              examples=[row("s1"), row("s2"), row("e1")]))
        code, out, _ = self.run_tool("2026-12-14T08:00:00Z")
        self.assertEqual(code, 0, out)
        self.assertTrue(out["silent"],
                        "a known post on the watermark day lost its engagement")
        self.assertEqual(out["last_landed_at"], sid)
        self.assertEqual(self.alarms()["silences"][sid]["state"], "alarmed")

    def craft_pending_silence(self):
        """A pending alarm whose open was attempted at 07:30 and
        whose answer was lost, with the work file naming no
        issue for it."""
        self.seed_and_open()
        sid = "2026-12-13T23:59:59Z"
        ledger = self.alarms()
        ledger["silences"][sid] = {"state": "alarm_pending",
                                   "open_attempted_at": "2026-12-14T07:30:00Z"}
        (self.own / "alarms.json").write_text(json.dumps(ledger))
        self.work.write_text(json.dumps(
            {"checked_at": "2026-12-14T07:30:00Z", "silent": True,
             "last_landed_at": sid, "silent_hours": 7.5, "silence_id": sid,
             "issue": None}))
        return sid

    def test_a_pending_alarm_retires_only_after_two_absences(self):
        # CodeRabbit on #1966: the retirement gate ran from the
        # open attempt, but the listing cache starts when a
        # listing is written, so one absence could still be a
        # listing fetched before the open landed. The first
        # absence is recorded; only a second absence a cache
        # span later retires the entry.
        sid = self.craft_pending_silence()
        # Absence is proven by reach, not emptiness: the listings
        # hold an issue older than the silence in each search.
        (self.dir / "gh-issues.json").write_text(json.dumps([
            {"number": 1, "title": "an old issue",
             "created_at": "2020-01-01T00:00:00Z", "labels": []},
            {"number": 2, "title": "an old alarm",
             "created_at": "2020-01-01T00:00:00Z", "labels": ["x-silence"]}]))
        self.pulse(pulse_with(posts=4, day="2026-12-14"))
        code, out, _ = self.run_tool("2026-12-14T07:50:00Z")
        self.assertEqual(code, 0, out)
        entry = self.alarms()["silences"][sid]
        self.assertEqual(entry["state"], "alarm_pending",
                         "one absence, however old the attempt, retires nothing")
        self.assertEqual(entry["absent_since"], "2026-12-14T07:50:00Z")
        code, out, _ = self.run_tool("2026-12-14T08:00:00Z")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.alarms()["silences"][sid]["state"], "alarm_pending",
                         "a second absence inside the cache span still proves nothing")
        code, out, _ = self.run_tool("2026-12-14T08:05:00Z")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.alarms()["silences"][sid]["state"], "closed",
                         "two absences a cache span apart retire the alarm")

    def test_a_pending_alarm_keeps_the_first_ending_landing(self):
        # CodeRabbit on #1966: a landing ended a pending alarm
        # while the listing was unreadable, and the entry kept
        # no end time; the next landing then stretched the
        # silence the close comment reported. The first ending
        # landing is recorded before the lookup can defer.
        sid = self.craft_pending_silence()
        (self.dir / "gh-fail").write_text("1")
        self.pulse(pulse_with(posts=4, day="2026-12-14"))
        code, out, _ = self.run_tool("2026-12-14T07:35:00Z")
        self.assertEqual(code, 0, out)
        entry = self.alarms()["silences"][sid]
        self.assertEqual(entry["state"], "alarm_pending")
        self.assertEqual(entry["ended_at"], "2026-12-14T07:35:00Z",
                         "the first ending landing is kept while reconciliation waits")
        (self.dir / "gh-fail").unlink()
        self.pulse(pulse_with(posts=5, day="2026-12-14"))
        code, out, _ = self.run_tool("2026-12-14T08:00:00Z")
        self.assertEqual(code, 0, out)
        entry = self.alarms()["silences"][sid]
        self.assertEqual(entry["state"], "closed")
        self.assertEqual(entry["issue"], 4242, "the lost open was reconciled")
        comments = [c for c in self.gh_calls() if c.startswith("comment")]
        self.assertEqual(len(comments), 1)
        self.assertIn("7.6 hours", comments[0],
                      "the silence ended at 07:35, not at the 08:00 reconciliation")

    def test_first_end_survives_an_unwritable_ledger_folder(self):
        # CodeRabbit on #1966: the ended sidecar shares the
        # ledger's folder, so an unwritable folder lost both
        # saves while the work file still advanced
        # last_landed_at; the next landing then stretched the
        # silence. The first end is kept in shared work, keyed
        # by silence id, until a ledger save records it.
        sid = self.craft_pending_silence()
        (self.dir / "gh-fail").write_text("1")
        self.pulse(pulse_with(posts=4, day="2026-12-14"))
        code, out, _ = self.run_tool("2026-12-14T07:35:00Z",
                                     **self.ledger_unwritable())
        self.assertEqual(code, 2, out)
        recovery = self.work.parent / ".x-silence.ended-recovery.json"
        self.assertEqual(json.loads(recovery.read_text())[sid],
                         "2026-12-14T07:35:00Z",
                         "the first end survives outside the ledger folder")
        (self.dir / "gh-fail").unlink()
        self.pulse(pulse_with(posts=5, day="2026-12-14"))
        code, out, _ = self.run_tool("2026-12-14T08:00:00Z")
        self.assertEqual(code, 0, out)
        entry = self.alarms()["silences"][sid]
        self.assertEqual(entry["state"], "closed")
        self.assertEqual(entry["ended_at"], "2026-12-14T07:35:00Z")
        comments = [c for c in self.gh_calls() if c.startswith("comment")]
        self.assertEqual(len(comments), 1)
        self.assertIn("7.6 hours", comments[0],
                      "the silence ended at 07:35, not at the 08:00 landing")
        self.assertFalse(recovery.exists(),
                         "the recovery record is dropped once the ledger holds the end")

    def test_first_end_survives_an_unwritable_ledger_folder_when_alarmed(self):
        # The already-alarmed branch shares record_ended: the
        # same unwritable folder must not stretch its end
        # either. The first run's comment lands but its
        # recording cannot, so the retry comments again — with
        # the first end, not the retry's landing.
        self.seed_and_open()
        sid = "2026-12-13T23:59:59Z"
        self.pulse(pulse_with(posts=4, day="2026-12-14"))
        code, out, _ = self.run_tool("2026-12-14T07:35:00Z",
                                     **self.ledger_unwritable())
        self.assertEqual(code, 2, out)
        recovery = self.work.parent / ".x-silence.ended-recovery.json"
        self.assertEqual(json.loads(recovery.read_text())[sid],
                         "2026-12-14T07:35:00Z")
        store = json.loads((self.dir / "gh-issues.json").read_text())
        self.assertNotIn(4242, [i["number"] for i in store],
                         "the first check closed the issue while the ledger could not save")
        self.pulse(pulse_with(posts=5, day="2026-12-14"))
        code, out, _ = self.run_tool("2026-12-14T08:00:00Z")
        self.assertEqual(code, 0, out)
        entry = self.alarms()["silences"][sid]
        self.assertEqual(entry["state"], "closed")
        self.assertEqual(entry["ended_at"], "2026-12-14T07:35:00Z")
        comments = [c for c in self.gh_calls() if c.startswith("comment")]
        self.assertIn("7.6 hours", comments[-1],
                      "the silence ended at 07:35, not at the 08:00 retry")
        self.assertFalse(recovery.exists())

    def test_first_end_rides_the_work_file_when_both_fallbacks_fail(self):
        # CodeRabbit on #1966: with the ledger folder
        # unwritable and the recovery path blocked, neither
        # fallback saved the first end, yet the work file
        # still advanced last_landed_at. The end now rides in
        # that same work-file publication.
        sid = self.craft_pending_silence()
        (self.dir / "gh-fail").write_text("1")
        (self.work.parent / ".x-silence.ended-recovery.json").mkdir()
        self.pulse(pulse_with(posts=4, day="2026-12-14"))
        code, out, _ = self.run_tool("2026-12-14T07:35:00Z",
                                     **self.ledger_unwritable())
        self.assertEqual(code, 2, out)
        published = json.loads(self.work.read_text())
        self.assertEqual(published["last_landed_at"], "2026-12-14T07:35:00Z")
        self.assertEqual(published["ended_recovery"][sid],
                         "2026-12-14T07:35:00Z",
                         "the first end rides the publication that advances the landing")
        (self.dir / "gh-fail").unlink()
        (self.work.parent / ".x-silence.ended-recovery.json").rmdir()
        self.pulse(pulse_with(posts=5, day="2026-12-14"))
        code, out, _ = self.run_tool("2026-12-14T08:00:00Z")
        self.assertEqual(code, 0, out)
        entry = self.alarms()["silences"][sid]
        self.assertEqual(entry["state"], "closed")
        self.assertEqual(entry["ended_at"], "2026-12-14T07:35:00Z")
        comments = [c for c in self.gh_calls() if c.startswith("comment")]
        self.assertEqual(len(comments), 1)
        self.assertIn("7.6 hours", comments[0],
                      "the silence ended at 07:35, not at the 08:00 landing")
        published = json.loads(self.work.read_text())
        self.assertEqual(published["ended_recovery"], {},
                         "the carried end is dropped once the ledger holds it")

    def test_a_carried_end_survives_ledger_recovery(self):
        # CodeRabbit on #1966: prune_pending_ends dropped a
        # carried end whose entry was absent, so a missing
        # or corrupt ledger discarded the end before
        # recovery rebuilt the entry — the ledger had not
        # recorded it. The end stands until a save records
        # it on the rebuilt entry.
        self.seed_and_open()
        sid = "2026-12-13T23:59:59Z"
        published = json.loads(self.work.read_text())
        published["ended_recovery"] = {sid: "2026-12-14T07:35:00Z"}
        self.work.write_text(json.dumps(published))
        (self.own / "alarms.json").write_text("{corrupt")
        self.pulse(pulse_with(posts=4, day="2026-12-14"))
        code, out, _ = self.run_tool("2026-12-14T08:00:00Z")
        self.assertEqual(code, 0, out)
        entry = self.alarms()["silences"][sid]
        self.assertEqual(entry["state"], "closed",
                         "the rebuilt entry was reconciled")
        self.assertEqual(entry["ended_at"], "2026-12-14T07:35:00Z",
                         "the carried end survived ledger recovery")
        comments = [c for c in self.gh_calls() if c.startswith("comment")]
        self.assertEqual(len(comments), 1)
        self.assertIn("7.6 hours", comments[0],
                      "the silence ended at 07:35, not at the 08:00 recovery")
        published = json.loads(self.work.read_text())
        self.assertEqual(published["ended_recovery"], {},
                         "the carried end is dropped once the ledger holds it")

    def test_a_carried_end_rebuilds_its_silence_after_the_ledger_is_lost(self):
        # CodeRabbit on #1966/#1967: an ending publication
        # whose silence_id and issue stand null carried the
        # first end, then the ledger was lost. Restoration
        # visited only entries already in the ledger, so the
        # standing issue stayed open and untracked, and the
        # rebuilt baseline at the silence's start made the
        # ended silence active again. The carried end now
        # rebuilds a reconcilable entry and lands before
        # the baseline is committed: the issue is commented
        # and closed with the carried end, and a new
        # silence runs from that end.
        self.seed_and_open()
        sid = "2026-12-13T23:59:59Z"
        (self.own / "alarms.json").unlink()
        self.work.write_text(json.dumps(
            {"checked_at": "2026-12-14T09:00:00Z", "silent": None,
             "last_landed_at": "2026-12-14T09:00:00Z",
             "silent_hours": None,
             "silence_id": None, "issue": None,
             "ended_recovery": {sid: "2026-12-14T09:00:00Z"},
             "publication": "carried-end-publication"}), encoding="utf-8")
        self.pulse(pulse_with(posts=3, day="2026-12-13"))
        code, out, _ = self.run_tool("2026-12-14T15:30:00Z")
        self.assertEqual(code, 0, out)
        entry = self.alarms()["silences"][sid]
        self.assertEqual(entry["state"], "closed",
                         "the rebuilt entry was reconciled and closed")
        self.assertEqual(entry["ended_at"], "2026-12-14T09:00:00Z",
                         "the carried end stands, not this run's landing")
        comments = [c for c in self.gh_calls() if c.startswith("comment")]
        self.assertEqual(len(comments), 1)
        self.assertIn("9.0 hours", comments[0],
                      "the close reports the carried 09:00 ending")
        self.assertTrue(any("close-issue" in c and '"number": 4242' in c
                            for c in self.gh_calls()))
        self.assertEqual(out["silence_id"], "2026-12-14T09:00:00Z",
                         "the new silence runs from the carried end, "
                         "and the ended one is not reactivated")
        # The rebuilt ledger's first run only seeds, so the
        # fresh silence's alarm opens on the next check —
        # for the new silence, never a second issue for the
        # ended one.
        code, out, _ = self.run_tool("2026-12-14T16:00:00Z")
        self.assertEqual(code, 0, out)
        self.assertEqual(out["silence_id"], "2026-12-14T09:00:00Z")
        self.assertEqual(out["issue"], 4243,
                         "the fresh silence opened its own alarm")

    def _lose_the_ledger_after_the_ending_publication(self):
        # The shared setup of the two retry tests below: the
        # ending publication (silence_id and issue null, the
        # end carried, last_landed_at advanced to the
        # ending) stands, and the ledger that held the
        # attempt record is gone.
        self.seed_and_open()
        sid = "2026-12-13T23:59:59Z"
        (self.own / "alarms.json").unlink()
        self.work.write_text(json.dumps(
            {"checked_at": "2026-12-14T09:00:00Z", "silent": None,
             "last_landed_at": "2026-12-14T09:00:00Z",
             "silent_hours": None,
             "silence_id": None, "issue": None,
             "ended_recovery": {sid: "2026-12-14T09:00:00Z"},
             "publication": "carried-end-publication"}), encoding="utf-8")
        self.pulse(pulse_with(posts=3, day="2026-12-13"))
        return sid

    def test_a_rebuilt_entry_retries_after_an_unreadable_lookup(self):
        # CodeRabbit on #1966: when the rebuilt entry's
        # first reconciliation lookup is unreadable, the
        # check saves it pending without open_attempted_at.
        # The rebuilt mark lived only in memory, so the
        # next check retired the entry as never attempted
        # without another lookup and the standing issue
        # stayed open. The unknown-attempt mark is durable
        # now, so the retry reconciles and closes it.
        sid = self._lose_the_ledger_after_the_ending_publication()
        (self.dir / "gh-fail").write_text("1")
        code, out, _ = self.run_tool("2026-12-14T15:30:00Z")
        self.assertEqual(code, 0, out)
        entry = self.alarms()["silences"][sid]
        self.assertEqual(entry["state"], "alarm_pending",
                         "an unreadable lookup keeps the entry pending")
        self.assertEqual(entry["ended_at"], "2026-12-14T09:00:00Z")
        self.assertFalse(any("close-issue" in c and '"number": 4242' in c
                             for c in self.gh_calls()),
                         "nothing closed the standing issue yet")
        (self.dir / "gh-fail").unlink()
        code, out, _ = self.run_tool("2026-12-14T16:00:00Z")
        self.assertEqual(code, 0, out)
        entry = self.alarms()["silences"][sid]
        self.assertEqual(entry["state"], "closed",
                         "the retry reconciled the rebuilt entry")
        comments = [c for c in self.gh_calls() if c.startswith("comment")]
        self.assertEqual(len(comments), 1)
        self.assertIn("9.0 hours", comments[0],
                      "the close reports the carried 09:00 ending")
        self.assertTrue(any("close-issue" in c and '"number": 4242' in c
                            for c in self.gh_calls()),
                        "the standing issue was closed on the retry")

    def test_a_rebuilt_entry_retries_after_a_first_absence(self):
        # CodeRabbit on #1966: the same one-check memory
        # lost the rebuilt entry after a first absence —
        # the absence was recorded, then the next check
        # retired the entry without looking again, so a
        # listing fetched before the open landed could
        # strand the standing issue. The durable
        # unknown-attempt mark keeps the second lookup:
        # once the listing shows the issue, it is adopted,
        # commented and closed with the carried end.
        sid = self._lose_the_ledger_after_the_ending_publication()
        store = self.dir / "gh-issues.json"
        standing = store.read_text()
        items = [i for i in json.loads(standing)
                 if i.get("number") != 4242]
        store.write_text(json.dumps(items))
        code, out, _ = self.run_tool("2026-12-14T15:30:00Z")
        self.assertEqual(code, 0, out)
        entry = self.alarms()["silences"][sid]
        self.assertEqual(entry["state"], "alarm_pending",
                         "one absence does not retire the entry")
        self.assertEqual(entry["absent_since"], "2026-12-14T15:30:00Z")
        self.assertFalse(any("close-issue" in c and '"number": 4242' in c
                             for c in self.gh_calls()),
                         "nothing closed the standing issue yet")
        store.write_text(standing)
        code, out, _ = self.run_tool("2026-12-14T16:00:00Z")
        self.assertEqual(code, 0, out)
        entry = self.alarms()["silences"][sid]
        self.assertEqual(entry["state"], "closed",
                         "the second lookup found and closed it")
        comments = [c for c in self.gh_calls() if c.startswith("comment")]
        self.assertEqual(len(comments), 1)
        self.assertIn("9.0 hours", comments[0],
                      "the close reports the carried 09:00 ending")
        self.assertTrue(any("close-issue" in c and '"number": 4242' in c
                            for c in self.gh_calls()),
                        "the standing issue was closed on the retry")

    def test_a_failed_cleanup_publication_emits_the_saved_snapshot(self):
        # CodeRabbit on #1967: the cleanup republish reused
        # the saved snapshot's publication id and emitted
        # the cleaned state even when its write failed, so
        # the exit named a snapshot no reader could find on
        # disk. The cleanup is now its own publication,
        # emitted only once its write lands; a failed
        # cleanup emits the snapshot already saved.
        self.seed_and_open()
        sid = "2026-12-13T23:59:59Z"
        # The carried end is restored onto the entry in
        # memory and recorded by this run's final ledger
        # save, so the cleanup republish — dropping the end
        # the ledger now holds — is the second work write.
        self.work.write_text(json.dumps(
            {"checked_at": "2026-12-14T09:00:00Z", "silent": None,
             "last_landed_at": sid, "silent_hours": None,
             "silence_id": sid, "issue": 4242,
             "ended_recovery": {sid: "2026-12-14T09:00:00Z"},
             "publication": "before-cleanup"}), encoding="utf-8")
        driver = self.dir / "x-silence-driver.py"
        driver.write_text(DRIVER)
        (self.dir / "fail-work-saves-after").write_text("1")
        code, out, _ = self.run_tool("2026-12-14T09:30:00Z", tool=driver,
                                     X_SILENCE_TOOL=str(TOOL))
        self.assertEqual(code, 0, out)
        self.assertEqual(self.alarms()["silences"][sid]["state"], "closed",
                         "the run did its ending work")
        on_disk = json.loads(self.work.read_text())
        self.assertEqual(out["publication"], on_disk["publication"],
                         "the emitted snapshot is the one saved on disk")
        self.assertEqual(out["ended_recovery"], on_disk["ended_recovery"],
                         "a failed cleanup emits the saved snapshot, "
                         "carried end and all")
        self.assertNotEqual(on_disk["ended_recovery"], {},
                            "the cleanup write really was the one that failed")
        (self.dir / "fail-work-saves-after").unlink()
        code, out, _ = self.run_tool("2026-12-14T10:00:00Z")
        self.assertEqual(code, 0, out)
        on_disk = json.loads(self.work.read_text())
        self.assertEqual(out["publication"], on_disk["publication"])
        self.assertEqual(on_disk["ended_recovery"], {},
                         "with writes landing, the carried end is cleaned up")

    def test_an_invalid_carried_end_does_not_shadow_a_valid_one(self):
        # CodeRabbit on #1966: the earliest carried end was
        # chosen before any validity check, so a copy
        # recording the silence's own start as its end beat
        # a valid later end from another record and was
        # then rejected — the valid copy never rebuilt the
        # lost entry. Only ends after the start and no
        # later than the check compete now.
        self.seed_and_open()
        sid = "2026-12-13T23:59:59Z"
        (self.own / "alarms.json").unlink()
        (self.own / ".x-silence.ended.json").write_text(
            json.dumps({sid: "2026-12-14T09:00:00Z"}), encoding="utf-8")
        self.work.write_text(json.dumps(
            {"checked_at": "2026-12-14T09:00:00Z", "silent": None,
             "last_landed_at": "2026-12-14T09:00:00Z",
             "silent_hours": None,
             "silence_id": None, "issue": None,
             "ended_recovery": {sid: sid},
             "publication": "invalid-end-publication"}), encoding="utf-8")
        self.pulse(pulse_with(posts=3, day="2026-12-13"))
        code, out, _ = self.run_tool("2026-12-14T15:30:00Z")
        self.assertEqual(code, 0, out)
        entry = self.alarms()["silences"][sid]
        self.assertEqual(entry["state"], "closed",
                         "the valid carried end rebuilt and reconciled the entry")
        self.assertEqual(entry["ended_at"], "2026-12-14T09:00:00Z")
        comments = [c for c in self.gh_calls() if c.startswith("comment")]
        self.assertEqual(len(comments), 1)
        self.assertIn("9.0 hours", comments[0])
        self.assertTrue(any("close-issue" in c and '"number": 4242' in c
                            for c in self.gh_calls()))
        published = json.loads(self.work.read_text())
        self.assertEqual(published["ended_recovery"], {},
                         "the invalid copy is dropped, not carried on")

    def test_a_future_carried_end_is_deferred_not_published(self):
        # CodeRabbit on #1966: a carried end later than the
        # check passed validation, so an unchanged pulse
        # read as a new landing — the monitor published a
        # future last_landed_at and closed the standing
        # issue against an ending that has not happened. A
        # future end is deferred now, kept for a check
        # whose clock has caught up with it.
        self.seed_and_open()
        sid = "2026-12-13T23:59:59Z"
        published = json.loads(self.work.read_text())
        published["ended_recovery"] = {sid: "2026-12-14T20:00:00Z"}
        self.work.write_text(json.dumps(published))
        self.pulse(pulse_with(posts=3, day="2026-12-13"))
        code, out, _ = self.run_tool("2026-12-14T15:30:00Z")
        self.assertEqual(code, 0, out)
        self.assertEqual(out["last_landed_at"], sid,
                         "no future landing is published")
        entry = self.alarms()["silences"][sid]
        self.assertEqual(entry["state"], "alarmed",
                         "the standing issue is not closed against a future end")
        self.assertNotIn("ended_at", entry)
        self.assertEqual([c for c in self.gh_calls() if "close-issue" in c], [])
        published = json.loads(self.work.read_text())
        self.assertEqual(published["ended_recovery"], {sid: "2026-12-14T20:00:00Z"},
                         "the future end is deferred, not dropped")

    def test_a_superseded_future_end_settles_against_the_saved_end(self):
        # CodeRabbit on #1966: settlement kept every copy
        # that differed from the ledger's end, so when a
        # clock correction deferred a 20:00 copy and the
        # ledger then saved a 15:30 first end, the 20:00
        # copies stood for ever and the closed entry
        # never aged out. A copy at or after the durable
        # first end is superseded and settles with it.
        self.seed_and_open()
        sid = "2026-12-13T23:59:59Z"
        published = json.loads(self.work.read_text())
        published["ended_recovery"] = {sid: "2026-12-14T20:00:00Z"}
        self.work.write_text(json.dumps(published))
        (self.work.parent / ".x-silence.ended-recovery.json").write_text(
            json.dumps({sid: "2026-12-14T20:00:00Z"}))
        self.pulse(pulse_with(posts=4, day="2026-12-14"))
        code, out, _ = self.run_tool("2026-12-14T15:30:00Z")
        self.assertEqual(code, 0, out)
        entry = self.alarms()["silences"][sid]
        self.assertEqual(entry["state"], "closed",
                         "the 15:30 landing ended and closed the silence")
        self.assertLess(entry["ended_at"], "2026-12-14T20:00:00Z",
                        "the durable first end is earlier than the copy")
        published = json.loads(self.work.read_text())
        self.assertEqual(published["ended_recovery"], {},
                         "the superseded 20:00 copy settles against "
                         "the saved end instead of standing for ever")
        self.assertFalse(
            (self.work.parent / ".x-silence.ended-recovery.json").exists(),
            "the recovery file is cleared with the copy")

    def test_a_reconciled_silence_older_than_the_keep_window_stays_settled(self):
        # CodeRabbit on #1966: age pruning deleted a closed
        # entry older than the keep window before
        # settlement cleared its recovery copies, so the
        # next check rebuilt the settled silence as pending
        # and reconciled it again, forever. The entry now
        # stands until every copy is cleared against it.
        self.pulse(pulse_with(posts=3, day="2026-11-01"))
        self.run_tool("2026-11-02T07:00:00Z")
        self.run_tool("2026-11-02T07:30:00Z")
        sid = "2026-11-01T23:59:59Z"
        (self.own / "alarms.json").unlink()
        self.work.write_text(json.dumps(
            {"checked_at": "2026-11-02T09:00:00Z", "silent": None,
             "last_landed_at": "2026-11-02T09:00:00Z",
             "silent_hours": None,
             "silence_id": None, "issue": None,
             "ended_recovery": {sid: "2026-11-02T09:00:00Z"},
             "publication": "old-carried-end-publication"}), encoding="utf-8")
        self.pulse(pulse_with(posts=3, day="2026-11-01"))
        code, out, _ = self.run_tool("2026-12-14T15:30:00Z")
        self.assertEqual(code, 0, out)
        entry = self.alarms()["silences"][sid]
        self.assertEqual(entry["state"], "closed",
                         "the old silence was reconciled and closed")
        published = json.loads(self.work.read_text())
        self.assertEqual(published["ended_recovery"], {},
                         "settlement cleared the copy in the same check")
        code, out, _ = self.run_tool("2026-12-14T16:00:00Z")
        self.assertEqual(code, 0, out)
        self.assertNotIn(sid, self.alarms()["silences"],
                         "the settled entry is pruned, not rebuilt as pending")
        comments = [c for c in self.gh_calls() if c.startswith("comment")]
        self.assertEqual(len(comments), 1,
                         "the silence is reconciled once, not on every check")

    def test_a_surviving_recovery_end_reconciles_without_a_baseline(self):
        # CodeRabbit on #1966: with the ledger and the work
        # file both gone, an empty pulse left no landing
        # baseline, and the no-history exit stranded the
        # rebuilt entry in memory — its standing issue
        # stayed open on every check. A carried end is a
        # landing that happened, so the newest one now
        # stands as the baseline the reconciliation runs
        # from.
        self.seed_and_open()
        sid = "2026-12-13T23:59:59Z"
        (self.own / "alarms.json").unlink()
        self.work.unlink()
        (self.work.parent / ".x-silence.ended-recovery.json").write_text(
            json.dumps({sid: "2026-12-14T09:00:00Z"}), encoding="utf-8")
        self.pulse(pulse_with(posts=0))
        code, out, _ = self.run_tool("2026-12-14T15:30:00Z")
        self.assertEqual(code, 0, out)
        self.assertEqual(out["last_landed_at"], "2026-12-14T09:00:00Z",
                         "the carried end stands as the last landing known")
        entry = self.alarms()["silences"][sid]
        self.assertEqual(entry["state"], "closed",
                         "the rebuilt entry was reconciled and closed")
        self.assertEqual(entry["ended_at"], "2026-12-14T09:00:00Z")
        comments = [c for c in self.gh_calls() if c.startswith("comment")]
        self.assertEqual(len(comments), 1)
        self.assertIn("9.0 hours", comments[0])
        self.assertTrue(any("close-issue" in c and '"number": 4242' in c
                            for c in self.gh_calls()))

    def test_a_deeply_nested_recovery_record_is_malformed_not_fatal(self):
        # CodeRabbit on #1966: excessive JSON nesting raised
        # RecursionError past the recovery read's handler and
        # blocked every later check.
        self.seed_and_open()
        sid = "2026-12-13T23:59:59Z"
        nested = '{"x": ' + "[" * 5000 + "]" * 5000 + "}"
        (self.work.parent / ".x-silence.ended-recovery.json").write_text(nested)
        self.pulse(pulse_with(posts=3, day="2026-12-13"))
        code, out, stderr = self.run_tool("2026-12-14T08:00:00Z")
        self.assertEqual(code, 0, stderr)
        self.assertEqual(self.alarms()["silences"][sid]["state"], "alarmed")

    def test_a_recovery_timestamp_that_cannot_convert_to_utc_is_skipped(self):
        # CodeRabbit on #1966: 0001-01-01T00:30+01:00 parses
        # but its UTC conversion overflows; the check must
        # skip that record, not abort.
        self.seed_and_open()
        sid = "2026-12-13T23:59:59Z"
        (self.work.parent / ".x-silence.ended-recovery.json").write_text(
            json.dumps({sid: "0001-01-01T00:30:00+01:00"}))
        self.pulse(pulse_with(posts=3, day="2026-12-13"))
        code, out, stderr = self.run_tool("2026-12-14T08:00:00Z")
        self.assertEqual(code, 0, stderr)
        entry = self.alarms()["silences"][sid]
        self.assertEqual(entry["state"], "alarmed")
        self.assertNotIn("ended_at", entry,
                         "an unconvertible recovery end records nothing")

    def test_the_job_is_named_with_its_siblings(self):
        architecture = (REPO / "docs" / "architecture.md").read_text()
        self.assertIn("`x-silence`", architecture)

    def test_usage_exits_1(self):
        code, _, stderr = self.run_tool("2026-12-14T01:00:00Z", "bogus")
        self.assertEqual(code, 1)
        self.assertIn("usage", stderr)


if __name__ == "__main__":
    unittest.main()
