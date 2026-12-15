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
import re
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
TOOL = REPO / "home" / "tools" / "x-silence" / "run.py"

FAKE_CLI = """#!/bin/sh
if [ "$1" = pulse ]; then
  if [ -f "$FAKE_DIR/pulse-gate" ]; then cap=$(cat "$FAKE_DIR/pulse-gate"); case $cap in ''|*[!0-9]*) cap=600;; esac; n=0; while [ ! -f "$FAKE_DIR/pulse-release" ] && [ "$n" -lt "$cap" ]; do sleep 0.1; n=$((n + 1)); done; fi
  if [ -f "$FAKE_DIR/sleep" ]; then sleep "$(cat "$FAKE_DIR/sleep")"; fi
  cat "$FAKE_DIR/pulse.json"
  exit 0
fi
if [ "$1" = gh ]; then
  echo "$2 $3" >> "$FAKE_DIR/gh-calls.log"
  if [ -f "$FAKE_DIR/gh-fail" ]; then echo '{"status": "error"}'; exit 0; fi
  if [ "$2" = issues ]; then
    BODY="$3" python3 -c 'import json,os; p=os.environ["FAKE_DIR"]+"/gh-issues.json"; items=json.load(open(p)) if os.path.exists(p) else [{"number": 1, "title": "an old issue", "created_at": "2020-01-01T00:00:00Z", "labels": []}, {"number": 2, "title": "an old alarm", "created_at": "2020-01-01T00:00:00Z", "labels": ["x-silence"]}]; label=json.loads(os.environ["BODY"]).get("label"); items=[i for i in items if label in (i.get("labels") or [])] if label else items; q=os.environ["FAKE_DIR"]+"/gh-omitted"; omitted=int(open(q).read()) if os.path.exists(q) else 0; r=os.environ["FAKE_DIR"]+"/gh-raw-page"; raw=int(open(r).read()) if os.path.exists(r) else len(items); nxt=os.path.exists(os.environ["FAKE_DIR"]+"/gh-next-page"); print(json.dumps({"status":"ok","result":{"issues":items,"raw":raw,"complete":raw<=100 and not nxt},"omitted":omitted}))'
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
    BODY="$3" python3 -c 'import json,os; p=os.environ["FAKE_DIR"]+"/gh-issues.json"; items=json.load(open(p)) if os.path.exists(p) else []; number=json.loads(os.environ["BODY"]).get("number"); items=[i for i in items if i.get("number") != number]; json.dump(items, open(p, "w"))'
    echo '{"status": "ok", "result": {"closed_issue": "tiny-terminal/brain", "number": 4242}}'
    exit 0
  fi
  echo '{"status": "ok", "result": {"closed_issue": "tiny-terminal/brain", "number": 4242}}'
  exit 0
fi
if [ "$1" = wake ]; then
  echo "wake $2" >> "$FAKE_DIR/gh-calls.log"
  name=$(printf %s "$2" | cut -d'"' -f4)
  if ! printf %s "$name" | grep -Eq '^[a-z0-9][a-z0-9-]{0,31}$'; then
    echo '{"status": "refused", "reason": "name is 1 to 32 lowercase letters, digits and dashes, starting with a letter or digit"}'
    exit 0
  fi
  if [ -f "$FAKE_DIR/wake-refuse" ]; then echo '{"status": "refused", "reason": "the wake cap refused"}'; exit 0; fi
  if [ -f "$FAKE_DIR/wake-already" ]; then echo '{"status": "refused", "reason": "a wake named x-probe is already set: drop it first"}'; exit 0; fi
  echo '{"status": "ok", "wake": "x-probe", "job": {}}'
  exit 0
fi
if [ "$1" = drop-wake ]; then
  echo "drop-wake $2" >> "$FAKE_DIR/gh-calls.log"
  if ! printf %s "$2" | grep -Eq '^[a-z0-9][a-z0-9-]{0,31}$'; then
    echo '{"status": "refused", "reason": "name is 1 to 32 lowercase letters, digits and dashes, starting with a letter or digit"}'
    exit 0
  fi
  if [ ! -f "$FAKE_DIR/wake-drop-fails" ]; then rm -f "$FAKE_DIR/wake-already"; fi
  echo '{"status": "ok"}'
  exit 0
fi
exit 9
"""


TOOL_DRIVER = '''import importlib.util, os, sys
spec = importlib.util.spec_from_file_location("x_silence_run", os.environ["X_SILENCE_TOOL"])
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
real_save = mod.save_json
fake_dir = os.environ["FAKE_DIR"]

def save_json(path, value):
    # Fault injection at save time only: a ledger read or the
    # check lock is never blocked, and the failure does not
    # depend on filesystem permissions a privileged runner
    # could override. The control files live in FAKE_DIR.
    name = str(path)
    if name.endswith("alarms.json") and os.path.exists(
            os.path.join(fake_dir, "fail-ledger-save")):
        raise OSError("injected ledger save failure")
    ledger_counter = os.path.join(fake_dir, "fail-ledger-saves")
    if name.endswith("alarms.json") and os.path.exists(ledger_counter):
        left = int(open(ledger_counter).read() or 0)
        if left > 0:
            open(ledger_counter, "w").write(str(left - 1))
            raise OSError("injected ledger save failure")
    counter = os.path.join(fake_dir, "fail-work-saves")
    if name.endswith("x-silence.json") and os.path.exists(counter):
        left = int(open(counter).read() or 0)
        if left > 0:
            open(counter, "w").write(str(left - 1))
            raise OSError("injected work save failure")
    after = os.path.join(fake_dir, "fail-work-saves-after")
    if name.endswith("x-silence.json") and os.path.exists(after):
        done_path = os.path.join(fake_dir, "work-saves-done")
        done = int(open(done_path).read() or 0) if os.path.exists(done_path) else 0
        if done >= int(open(after).read() or 0):
            raise OSError("injected work save failure after the allowed saves")
        open(done_path, "w").write(str(done + 1))
    return real_save(path, value)

mod.save_json = save_json
raise SystemExit(mod.main())
'''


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
        self.driver = self.dir / "run-tool.py"
        self.driver.write_text(TOOL_DRIVER)
        self.own = self.dir / "tool"
        self.own.mkdir()
        self.work = self.dir / "work" / "x-silence.json"

    def tearDown(self):
        self.tmp.cleanup()

    def env(self, now, **extra):
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "TEENY_CLI": str(self.cli),
               "FAKE_DIR": str(self.dir), "X_SILENCE_TOOL": str(TOOL), "X_SILENCE_DIR": str(self.own),
               "X_SILENCE_WORK_FILE": str(self.work), "X_SILENCE_NOW": now}
        env.update(extra)
        return env

    def pulse(self, answer):
        (self.dir / "pulse.json").write_text(answer if isinstance(answer, str) else json.dumps(answer))

    def run_tool(self, now, *argv, **extra):
        proc = subprocess.run([sys.executable, "-I", str(self.driver), *(argv or ("check",))],
                              capture_output=True, text=True, env=self.env(now, **extra), timeout=60)
        out = json.loads(proc.stdout) if proc.stdout.strip() else None
        return proc.returncode, out, proc.stderr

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
        return [c for c in lines if not c.startswith(("wake ", "drop-wake ", "issues ", "repo "))]

    def wake_calls(self):
        log = self.dir / "gh-calls.log"
        lines = log.read_text().splitlines() if log.exists() else []
        return [c for c in lines if c.startswith(("wake ", "drop-wake "))]

    def alarms(self):
        return json.loads((self.own / "alarms.json").read_text())

    def fail_ledger_saves(self):
        # The driver raises at the ledger save itself, so the
        # ledger read and the check lock before it still work
        # and no filesystem permission decides the outcome.
        (self.dir / "fail-ledger-save").write_text("1")

    def heal_ledger_saves(self):
        (self.dir / "fail-ledger-save").unlink()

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
        # CodeRabbit on #1967: an open that created the issue while
        # its answer was lost was retried blind, leaving a duplicate
        # issue. The retry searches the open issues for the
        # silence's title first and adopts the issue that stands.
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

    def test_a_page_shortened_by_a_pull_request_is_not_proof_of_absence(self):
        # CodeRabbit on #1966, same lookup here: the hand drops
        # pull requests from the page it fetched, so a full page
        # of 100 with one pull request on it comes back as 99
        # issues and reads as "not full" — the alarm can stand
        # past it, and a no-match opened a duplicate. What
        # proves absence is the page's reach: it holds every
        # open item created after its oldest item, and an alarm
        # was created after the silence began. A page of 99
        # reaching only to after the silence proves nothing;
        # the same page reaching back past it does.
        self.pulse(pulse_with(posts=3, day="2026-12-13"))
        self.run_tool("2026-12-14T07:00:00Z")
        short = [{"number": 5000 + n, "title": f"other {n}",
                  "created_at": "2026-12-14T07:00:00Z",
                  "labels": ["x-silence"]} for n in range(99)]
        (self.dir / "gh-issues.json").write_text(json.dumps(short))
        (self.dir / "gh-raw-page").write_text("100")
        (self.dir / "gh-next-page").write_text("1")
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
        # CodeRabbit on #1966, same lookup here: the hand drops
        # pull requests after fetching the page, so a first page
        # of 100 pull requests filters to an empty list with
        # nothing omitted, and an older unlabelled alarm can
        # stand on the next page. An empty list has no oldest
        # issue to bound the page's reach, so it proves
        # nothing and opens nothing.
        self.pulse(pulse_with(posts=3, day="2026-12-13"))
        self.run_tool("2026-12-14T07:00:00Z")
        (self.dir / "gh-issues.json").write_text("[]")
        (self.dir / "gh-raw-page").write_text("100")
        (self.dir / "gh-next-page").write_text("1")
        code, out, _ = self.run_tool("2026-12-14T07:30:00Z")
        self.assertEqual(code, 0, out)
        self.assertTrue(out["silent"])
        self.assertIsNone(out["issue"],
                          "an empty filtered listing opens nothing")
        self.assertEqual([c for c in self.gh_calls() if "open-issue" in c], [])

    def test_the_first_alarm_opens_without_a_labelled_witness(self):
        # CodeRabbit on #1967: absence needed both listings to
        # prove it, but with no labelled issue open the labelled
        # list is empty and an empty list proves nothing — the
        # first alarm could never open, and closing the last
        # labelled alarm put the next silence in the same state.
        # The unlabelled page reaching past the silence holds
        # every issue created after it began, labelled or not,
        # so it proves absence on its own.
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

    def test_an_alarm_opens_when_the_repository_has_no_open_issues(self):
        # CodeRabbit on #1967: a repository with no open issue
        # at all returned an empty unfiltered listing on every
        # check, and an empty listing proved nothing, so the
        # first alarm could never open. The hand now reports
        # the raw page's own size: an empty page that came
        # back short of the size asked for is complete, and
        # zero raw items prove absence.
        self.pulse(pulse_with(posts=3, day="2026-12-13"))
        self.run_tool("2026-12-14T07:00:00Z")
        (self.dir / "gh-issues.json").write_text("[]")
        code, out, _ = self.run_tool("2026-12-14T07:30:00Z")
        self.assertEqual(code, 0, out)
        self.assertEqual(out["issue"], 4242,
                         "a genuinely empty repository lets the alarm open")

    def test_a_full_raw_page_is_not_proved_complete_by_a_separate_count(self):
        # CodeRabbit on #1967: completeness was proved by
        # equality with a repository count read and cached
        # apart from the page. A full raw page of pull
        # requests and one newer issue filters to that one
        # issue; the newer items then close, the count falls
        # to one, and the equal counts read as proof the
        # older alarm the page missed is absent. The page's
        # own raw size decides now: a full page that does
        # not reach the silence proves nothing, and no
        # repository read is spent on the lookup at all. The
        # same listing from a short raw page is complete.
        self.pulse(pulse_with(posts=3, day="2026-12-13"))
        self.run_tool("2026-12-14T07:00:00Z")
        (self.dir / "gh-issues.json").write_text(json.dumps(
            [{"number": 6000, "title": "a newer issue",
              "created_at": "2026-12-14T07:00:00Z", "labels": []}]))
        (self.dir / "gh-raw-page").write_text("100")
        (self.dir / "gh-next-page").write_text("1")
        code, out, _ = self.run_tool("2026-12-14T07:30:00Z")
        self.assertEqual(code, 0, out)
        self.assertIsNone(out["issue"],
                          "a full page short of the silence opens nothing")
        self.assertEqual([c for c in self.gh_calls() if "open-issue" in c], [])
        log = (self.dir / "gh-calls.log").read_text().splitlines()
        self.assertEqual([c for c in log if c.startswith("repo ")], [],
                         "the lookup spends no repository read")
        # The same full page as a final page — its own Link
        # header carries no next page — is complete: exactly
        # 100 newer items no longer leave the alarm unproven
        # for ever.
        (self.dir / "gh-next-page").unlink()
        code, out, _ = self.run_tool("2026-12-14T07:45:00Z")
        self.assertEqual(code, 0, out)
        self.assertEqual(out["issue"], 4242,
                         "a full final page is complete, so it opens")
        # The short-page half runs on a fresh silence, not
        # the alarm above: a landing ends that silence, and
        # the next one comes due with one recent issue in a
        # raw page of one. The complete short page must
        # send the create during that run — reusing the
        # issue the full-final-page check opened would
        # prove nothing about the short page.
        self.pulse(pulse_with(posts=4, day="2026-12-14"))
        code, out, _ = self.run_tool("2026-12-14T09:00:00Z")
        self.assertEqual(code, 0, out)
        self.assertFalse(out["silent"], "the landing ended the first silence")
        (self.dir / "gh-issues.json").write_text(json.dumps(
            [{"number": 6000, "title": "a recent issue",
              "created_at": "2026-12-14T14:00:00Z", "labels": []}]))
        (self.dir / "gh-raw-page").write_text("1")
        opens_before = len([c for c in self.gh_calls() if "open-issue" in c])
        code, out, _ = self.run_tool("2026-12-14T15:30:00Z")
        self.assertEqual(code, 0, out)
        self.assertEqual(out["silence_id"], "2026-12-14T09:00:00Z",
                         "the fresh silence is the one being alarmed")
        self.assertEqual(
            len([c for c in self.gh_calls() if "open-issue" in c]),
            opens_before + 1,
            "a short raw page is complete, so this run sends the create")
        self.assertEqual(out["issue"], 4243,
                         "the create this run sent opened the fresh alarm")

    def test_a_carried_end_rebuilds_its_silence_after_the_ledger_is_lost(self):
        # CodeRabbit on #1966/#1967: an ending publication
        # whose silence_id and issue stand null carried the
        # first end, then the ledger was lost. Restoration
        # visited only entries already in the ledger (and
        # pruning dropped the carried end for the missing
        # entry), so the standing issue stayed open and
        # untracked, and the rebuilt baseline at the
        # silence's start made the ended silence active and
        # probe-eligible again. The carried end now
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
             "probes": 0, "probe_missing": False,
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

    def test_a_new_create_defers_to_another_silences_attempt_sidecar(self):
        # CodeRabbit on #1967: with the ledger save failing,
        # a new silence's attempt record overwrote the
        # sidecar still carrying a different silence's
        # attempt and first end — that silence's only
        # durable trace — stranding its issue untracked.
        # The create now defers while the sidecar names
        # another silence, and the carried record stands.
        self.pulse(pulse_with(posts=3, day="2026-12-13"))
        self.run_tool("2026-12-14T07:00:00Z")
        sidecar = self.work.parent / ".x-silence.attempt.json"
        carried = {"silence_id": "2026-12-12T00:00:00Z",
                   "open_attempted_at": "2026-12-12T07:00:00Z",
                   "ended_at": "2026-12-12T08:00:00Z"}
        sidecar.write_text(json.dumps(carried), encoding="utf-8")
        self.fail_ledger_saves()
        try:
            code, out, _ = self.run_tool("2026-12-14T07:30:00Z")
        finally:
            self.heal_ledger_saves()
        self.assertEqual([c for c in self.gh_calls() if "open-issue" in c], [],
                         "no create is sent over another silence's sidecar")
        self.assertEqual(json.loads(sidecar.read_text()), carried,
                         "the carried attempt and end stand untouched")

    def test_a_carried_end_for_a_later_silence_floors_the_baseline(self):
        # CodeRabbit on #1967: the baseline advance looked
        # up a carried ending only by the saved baseline,
        # so an ending carried for a later silence was
        # missed — the older baseline stood, the ended
        # silence stayed open, and the open path could
        # target the older silence. The latest valid
        # carried end now floors the baseline first.
        self.seed_and_open()
        sid = "2026-12-13T23:59:59Z"
        ledger = self.alarms()
        ledger["silences"][sid] = {"state": "alarm_pending",
                                   "open_attempted_at": "2026-12-14T07:30:00Z"}
        ledger["seen"]["last_landed_at"] = "2026-12-12T23:59:59Z"
        (self.own / "alarms.json").write_text(json.dumps(ledger), encoding="utf-8")
        self.work.write_text(json.dumps(
            {"checked_at": "2026-12-14T09:00:00Z", "silent": True,
             "last_landed_at": "2026-12-12T23:59:59Z",
             "silent_hours": 33.0,
             "silence_id": sid, "issue": None,
             "ended_recovery": {sid: "2026-12-14T09:00:00Z"},
             "probes": 0, "probe_missing": False,
             "publication": "later-silence-publication"}), encoding="utf-8")
        self.pulse(pulse_with(posts=3, day="2026-12-12"))
        code, out, _ = self.run_tool("2026-12-14T15:30:00Z")
        self.assertEqual(code, 0, out)
        self.assertEqual(out["last_landed_at"], "2026-12-14T09:00:00Z",
                         "the carried ending floors the baseline")
        entry = self.alarms()["silences"][sid]
        self.assertEqual(entry["state"], "closed",
                         "the later silence was reconciled and closed")
        self.assertEqual(entry["ended_at"], "2026-12-14T09:00:00Z")
        comments = [c for c in self.gh_calls() if c.startswith("comment")]
        self.assertEqual(len(comments), 1)
        self.assertIn("9.0 hours", comments[0])
        self.assertTrue(any("close-issue" in c and '"number": 4242' in c
                            for c in self.gh_calls()))
        self.assertEqual(out["silence_id"], "2026-12-14T09:00:00Z",
                         "the open path targets the silence from the "
                         "carried ending, not the older baseline")

    def test_a_deferred_create_persists_no_retry_timestamp(self):
        # CodeRabbit on #1967: record_attempt() set
        # open_attempted_at before either store was tried,
        # so when the ledger save failed and the sidecar
        # guard deferred the create, the run's final ledger
        # save persisted the timestamp anyway — a refresh
        # five minutes later proved absence and was still
        # blocked by the 11-minute retry guard for a
        # create that was never sent. The prior value is
        # restored on either failure return now.
        self.pulse(pulse_with(posts=3, day="2026-12-13"))
        self.run_tool("2026-12-14T07:00:00Z")
        sid = "2026-12-13T23:59:59Z"
        sidecar = self.work.parent / ".x-silence.attempt.json"
        carried = {"silence_id": "2026-12-14T06:00:00Z",
                   "open_attempted_at": "2026-12-14T06:30:00Z"}
        sidecar.write_text(json.dumps(carried), encoding="utf-8")
        (self.dir / "fail-ledger-saves").write_text("1")
        code, out, _ = self.run_tool("2026-12-14T07:30:00Z")
        self.assertEqual(code, 0, out)
        self.assertEqual([c for c in self.gh_calls() if "open-issue" in c], [],
                         "no create is sent over another silence's sidecar")
        entry = self.alarms()["silences"][sid]
        self.assertNotIn("open_attempted_at", entry,
                         "the deferred create left no retry timestamp")
        carried_entry = self.alarms()["silences"]["2026-12-14T06:00:00Z"]
        self.assertEqual(carried_entry["open_attempted_at"],
                         "2026-12-14T06:30:00Z",
                         "the other silence's carried attempt settled "
                         "into the ledger, untouched by the deferral")
        code, out, _ = self.run_tool("2026-12-14T07:35:00Z")
        self.assertEqual(code, 0, out)
        self.assertEqual(out["issue"], 4242,
                         "five minutes later the create is not blocked "
                         "by a guard for an attempt never sent")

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
        # The ledger already records the ending; only the
        # work file still carries it, so the cleanup
        # republish is the second work write of the run.
        ledger = self.alarms()
        ledger["silences"][sid] = {"state": "closed", "issue": 4242,
                                   "opened_at": "2026-12-14T07:30:00Z",
                                   "ended_at": "2026-12-14T09:00:00Z",
                                   "close_commented": True}
        ledger["seen"]["last_landed_at"] = "2026-12-14T09:00:00Z"
        (self.own / "alarms.json").write_text(json.dumps(ledger), encoding="utf-8")
        self.work.write_text(json.dumps(
            {"checked_at": "2026-12-14T09:00:00Z", "silent": False,
             "last_landed_at": "2026-12-14T09:00:00Z", "silent_hours": 0.0,
             "silence_id": None, "issue": None,
             "ended_recovery": {sid: "2026-12-14T09:00:00Z"},
             "probes": 0, "probe_missing": False,
             "publication": "before-cleanup"}), encoding="utf-8")
        (self.dir / "fail-work-saves-after").write_text("1")
        code, out, _ = self.run_tool("2026-12-14T09:30:00Z")
        self.assertEqual(code, 0, out)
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

    def test_a_check_without_the_lock_runs_nothing(self):
        # CodeRabbit on #1967: when the lock file could not be
        # opened (a directory in its place here) the check ran
        # anyway, and two callers could reconcile the same
        # pending alarm and both open an issue. A lock failure
        # that is not contention fails the check and runs
        # nothing.
        self.pulse(pulse_with(posts=3, day="2026-12-13"))
        self.run_tool("2026-12-14T07:00:00Z")
        (self.own / ".x-silence.lock").unlink()
        (self.own / ".x-silence.lock").mkdir()
        code, out, _ = self.run_tool("2026-12-14T07:30:00Z")
        self.assertEqual(code, 2)
        self.assertEqual([c for c in self.gh_calls() if "open-issue" in c], [],
                         "no issue opens without the lock")

    def test_no_create_is_sent_without_a_durable_attempt(self):
        # CodeRabbit on #1967: the attempt was saved
        # best-effort before the create, so a create GitHub
        # accepted while its answer was lost left no
        # open_attempted_at behind and the next check could
        # open a duplicate against the cached absence. The
        # attempt must be durable (ledger, or the attempt
        # record beside the work file) before any create is
        # sent; with both stores blocked here, nothing opens.
        self.pulse(pulse_with(posts=3, day="2026-12-13"))
        self.run_tool("2026-12-14T07:00:00Z")
        (self.work.parent / ".x-silence.attempt.json").mkdir()
        self.fail_ledger_saves()
        try:
            code, out, _ = self.run_tool("2026-12-14T07:30:00Z")
        finally:
            self.heal_ledger_saves()
        self.assertEqual([c for c in self.gh_calls() if "open-issue" in c], [],
                         "no create is sent without a durable attempt")

    def test_a_clipped_listing_that_reaches_the_silence_proves_absence(self):
        # CodeRabbit on #1967: 100 full issue records outgrow
        # the broker's 20,000-character budget, so the broker
        # clips the listing and the checker rejected it even
        # when the returned issues already reached the silence
        # start. The broker cuts lists from their end, so what
        # returns is a newest-first prefix and everything
        # omitted is older than it: a prefix reaching the
        # silence proves absence, a prefix that does not reach
        # it still proves nothing.
        self.pulse(pulse_with(posts=3, day="2026-12-13"))
        self.run_tool("2026-12-14T07:00:00Z")
        (self.dir / "gh-omitted").write_text("7")
        recent = [{"number": 5000 + n, "title": f"other {n}",
                   "created_at": "2026-12-14T07:00:00Z",
                   "labels": []} for n in range(5)]
        (self.dir / "gh-issues.json").write_text(json.dumps(recent))
        code, out, _ = self.run_tool("2026-12-14T07:30:00Z")
        self.assertEqual(code, 0, out)
        self.assertIsNone(out["issue"],
                          "a clipped prefix short of the silence "
                          "opens nothing")
        (self.dir / "gh-issues.json").write_text(json.dumps(
            [{"number": 1, "title": "an old issue",
              "created_at": "2020-01-01T00:00:00Z", "labels": []}]))
        code, out, _ = self.run_tool("2026-12-14T08:00:00Z")
        self.assertEqual(code, 0, out)
        self.assertEqual(out["issue"], 4242,
                         "a clipped prefix reaching the silence "
                         "proves absence, so it opens")

    def test_an_uncertain_open_is_not_retried_against_a_stale_listing(self):
        # CodeRabbit on #1967: an open whose answer was lost
        # could be retried against a listing cached before it
        # landed, opening a duplicate. The attempt is recorded
        # at the create write, and the next create waits until
        # the absence check postdates the attempt by more than
        # the cache span; a standing issue is still adopted at
        # once (covered by the lost-answer test above).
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

    def test_a_pending_ending_is_recorded_before_the_lookup_answers(self):
        # CodeRabbit on #1967: a pending entry whose issue
        # lookup was unreadable when a landing ended its
        # silence kept no ending time, so the next landing
        # stretched the silence in the closing comment. The
        # first ending is recorded before the lookup answers.
        self.pulse(pulse_with(posts=3, day="2026-12-13"))
        self.run_tool("2026-12-14T07:00:00Z")
        (self.dir / "gh-open-lost").write_text("1")
        code, out, _ = self.run_tool("2026-12-14T07:30:00Z")
        self.assertEqual(code, 0, out)
        self.assertIsNone(out["issue"])
        (self.dir / "gh-open-lost").unlink()
        self.pulse(pulse_with(posts=4, day="2026-12-14"))
        (self.dir / "gh-fail").write_text("1")
        code, out, _ = self.run_tool("2026-12-14T08:00:00Z")
        self.assertEqual(code, 0, out)
        self.assertFalse(out["silent"])
        entry = self.alarms()["silences"]["2026-12-13T23:59:59Z"]
        self.assertEqual(entry["state"], "alarm_pending",
                         "the unreadable lookup retires nothing")
        self.assertEqual(entry["ended_at"], "2026-12-14T08:00:00Z",
                         "the first ending stands in the ledger")
        (self.dir / "gh-fail").unlink()
        self.pulse(pulse_with(posts=5, day="2026-12-14"))
        code, out, _ = self.run_tool("2026-12-14T08:30:00Z")
        self.assertEqual(code, 0, out)
        entry = self.alarms()["silences"]["2026-12-13T23:59:59Z"]
        self.assertEqual(entry["state"], "closed")
        self.assertEqual(entry["issue"], 4242)
        self.assertTrue(any(
            "landed again at 2026-12-14T08:00:00Z" in call
            and "8.0 hours" in call for call in self.gh_calls()),
            "the closing comment reports the first ending, "
            "not the later landing")

    def test_the_issue_listings_are_fetched_once_per_check(self):
        # CodeRabbit on #1967: each ended pending entry fetched
        # the same two listing pages again, so accumulated
        # pending entries could spend the check budget on
        # repeated broker timeouts. One fetch serves the check.
        sid_a = "2026-12-12T23:59:59Z"
        sid_b = "2026-12-13T23:59:59Z"
        (self.own / "alarms.json").write_text(json.dumps(
            {"silences": {sid_a: {"state": "alarm_pending"},
                          sid_b: {"state": "alarm_pending"}},
             "seen": {"count": 3, "last_landed_at": sid_b, "examples": [],
                      "unnamed": 0, "kinds": {"posts": 3, "replies": 0},
                      "buckets": {"drew_people": 0, "drew_nobody": 3,
                                  "answered_back": 0, "no_answer": 0}}}),
            encoding="utf-8")
        self.work.parent.mkdir(parents=True, exist_ok=True)
        self.work.write_text(json.dumps(
            {"checked_at": "2026-12-14T07:30:00Z", "silent": True,
             "last_landed_at": sid_b, "silent_hours": 7.5,
             "silence_id": sid_b, "issue": None, "probes": 0,
             "probe_missing": False}), encoding="utf-8")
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

    def test_an_unconfirmed_shared_seed_takes_the_newest_legacy_snapshot(self):
        # CodeRabbit on #1967: with no confirmed shared
        # snapshot, importing the mind ledger's issue first
        # made its 01:00 snapshot look confirmed, so the box
        # ledger's 08:00 baseline was refused and an unchanged
        # pulse count stood as a landing ending B. The shared
        # snapshot is classified before any import, and the
        # baseline is the most recent confirmed legacy
        # observation whatever the import order.
        earlier = "2026-12-14T01:00:00Z"
        later = "2026-12-14T08:00:00Z"
        mindhome = self.dir / "mindhome"
        mindhome.mkdir()
        (mindhome / "alarms.json").write_text(json.dumps(
            {"silences": {earlier: {"state": "alarmed", "issue": 4242,
                                    "opened_at": "2026-12-14T07:00:00Z"}},
             "seen": {"count": 2, "last_landed_at": earlier, "examples": [],
                      "unnamed": 0, "kinds": {"posts": 2, "replies": 0},
                      "buckets": {"drew_people": 0, "drew_nobody": 2,
                                  "answered_back": 0, "no_answer": 0}}}),
            encoding="utf-8")
        box_ledger = self.dir / "state" / "box" / "tools" / "x-silence" / "alarms.json"
        box_ledger.parent.mkdir(parents=True)
        box_ledger.write_text(json.dumps(
            {"silences": {later: {"state": "alarmed", "issue": 7777,
                                  "opened_at": "2026-12-14T14:30:00Z"}},
             "seen": {"count": 3, "last_landed_at": later, "examples": [],
                      "unnamed": 0, "kinds": {"posts": 3, "replies": 0},
                      "buckets": {"drew_people": 0, "drew_nobody": 3,
                                  "answered_back": 0, "no_answer": 0}}}),
            encoding="utf-8")
        self.work.parent.mkdir(parents=True, exist_ok=True)
        self.work.write_text(json.dumps(
            {"checked_at": "2026-12-14T14:30:00Z", "silent": True,
             "last_landed_at": later, "silent_hours": 6.5, "silence_id": later,
             "issue": 7777, "probes": 0, "probe_missing": False}), encoding="utf-8")
        self.pulse(pulse_with(posts=3, day="2026-12-14"))
        out = self.run_from_mindhome("2026-12-14T15:00:00Z")
        self.assertTrue(out["silent"], "nothing new landed, so B still stands")
        self.assertEqual(out["last_landed_at"], later,
                         "the newest legacy baseline is taken")
        self.assertEqual(out["issue"], 7777)
        shared = json.loads((self.work.parent / "x-silence-alarms.json").read_text())
        self.assertEqual(shared["silences"][later]["state"], "alarmed",
                         "B was not ended by a manufactured landing")
        self.assertEqual(shared["silences"][earlier]["state"], "closed",
                         "A was imported and ended by the 08:00 landing")
        self.assertEqual(shared["silences"][earlier].get("ended_at"), later)
        self.assertFalse(any("close-issue" in call and '"number": 7777' in call
                             for call in self.gh_calls()),
                         "B's issue was not closed")

    def test_a_pending_alarm_whose_open_landed_is_closed_not_forgotten(self):
        # A lost open whose issue stands when a landing ends
        # the silence: the ending run reconciles the pending
        # entry against the listing, adopts the issue, and
        # closes it with its length instead of marking the
        # entry closed and forgetting the issue.
        self.pulse(pulse_with(posts=3, day="2026-12-13"))
        self.run_tool("2026-12-14T07:00:00Z")
        (self.dir / "gh-open-lost").write_text("1")
        code, out, _ = self.run_tool("2026-12-14T07:30:00Z")
        self.assertEqual(code, 0, out)
        self.assertIsNone(out["issue"])
        (self.dir / "gh-open-lost").unlink()
        self.pulse(pulse_with(posts=4, day="2026-12-14"))
        code, out, _ = self.run_tool("2026-12-14T08:00:00Z")
        self.assertEqual(code, 0, out)
        self.assertFalse(out["silent"])
        entry = self.alarms()["silences"]["2026-12-13T23:59:59Z"]
        self.assertEqual(entry["state"], "closed")
        self.assertEqual(entry["issue"], 4242, "the landed open was adopted")
        closes = [c for c in self.gh_calls() if "close-issue" in c]
        self.assertEqual(len(closes), 1, "and closed, not forgotten")
        self.assertEqual((self.dir / "gh-open-count").read_text().strip(), "1")

    def test_a_pending_alarm_retires_only_after_two_absences(self):
        # The open never landed (the broker refused it), then
        # a landing ends the silence. One absence could be a
        # listing cached before the open would have landed, so
        # the entry retires only on a second absence a cache
        # span later.
        self.pulse(pulse_with(posts=3, day="2026-12-13"))
        self.run_tool("2026-12-14T07:00:00Z")
        (self.dir / "gh-fail").write_text("1")
        code, out, _ = self.run_tool("2026-12-14T07:30:00Z")
        self.assertEqual(code, 0, out)
        self.assertIsNone(out["issue"])
        (self.dir / "gh-fail").unlink()
        self.pulse(pulse_with(posts=4, day="2026-12-14"))
        code, out, _ = self.run_tool("2026-12-14T08:00:00Z")
        self.assertEqual(code, 0, out)
        self.assertFalse(out["silent"])
        entry = self.alarms()["silences"]["2026-12-13T23:59:59Z"]
        self.assertEqual(entry["state"], "alarm_pending",
                         "one absence does not retire it")
        code, out, _ = self.run_tool("2026-12-14T08:05:00Z")
        self.assertEqual(code, 0, out)
        entry = self.alarms()["silences"]["2026-12-13T23:59:59Z"]
        self.assertEqual(entry["state"], "alarm_pending",
                         "nor a second inside the cache span")
        code, out, _ = self.run_tool("2026-12-14T08:30:00Z")
        self.assertEqual(code, 0, out)
        entry = self.alarms()["silences"]["2026-12-13T23:59:59Z"]
        self.assertEqual(entry["state"], "closed",
                         "the second absence past the span retires it")

    def test_a_reply_landing_as_a_post_ages_out_ends_the_silence(self):
        # CodeRabbit on #1967: a landing netted in the total count
        # was missed. A reply landing while a post ages out of the
        # window keeps the total and the unnamed count level, but
        # the replies kind grows, and that ends the silence.
        self.seed_and_open()
        self.pulse(pulse_with(posts=2, replies=1, day="2026-12-13"))
        code, out, _ = self.run_tool("2026-12-14T08:00:00Z")
        self.assertEqual(code, 0, out)
        self.assertFalse(out["silent"], "the replies count grew: something landed")
        self.assertEqual(out["last_landed_at"], "2026-12-14T08:00:00Z")
        self.assertEqual(self.alarms()["silences"]["2026-12-13T23:59:59Z"]["state"], "closed")

    def craft_open_silence(self):
        """An open silence whose ledger stands at four posts: one
        drew people, two drew nobody, one unnamed, last landed at
        the end of 2026-12-13."""
        import hashlib
        mark = hashlib.sha256(b"posts|2026-12-13|x").hexdigest()[:16]
        settled = hashlib.sha256(b"posts|2026-12-13|w").hexdigest()[:16]
        engaged = hashlib.sha256(b"posts|2026-12-13|y").hexdigest()[:16]
        sid = "2026-12-13T23:59:59Z"
        ledger = {"silences": {sid: {"state": "alarmed", "issue": 4242,
                                     "opened_at": "2026-12-14T07:30:00Z"}},
                  "seen": {"count": 4, "last_landed_at": sid,
                           "examples": [mark, settled, engaged],
                           "unnamed": 1, "kinds": {"posts": 4, "replies": 0},
                           "buckets": {"drew_people": 1, "drew_nobody": 2,
                                       "answered_back": 0, "no_answer": 0},
                           "best_examples": [engaged], "best_complete": True,
                           "settled_complete": True}}
        (self.own / "alarms.json").write_text(json.dumps(ledger), encoding="utf-8")
        self.work.parent.mkdir(parents=True, exist_ok=True)
        self.work.write_text(json.dumps(
            {"checked_at": "2026-12-14T07:30:00Z", "silent": True,
             "last_landed_at": sid, "silent_hours": 7.5, "silence_id": sid,
             "issue": 4242, "probes": 0, "probe_missing": False}), encoding="utf-8")
        return sid

    def test_a_settling_landing_netted_against_an_ageing_out_ends_the_silence(self):
        # CodeRabbit on #1967: a landing that settles into
        # drew_nobody while the drew_people post ages out and a
        # fresh landing holds the unnamed count level nets every
        # total. Pulse names the settled post with an identity I
        # have not seen, and the engaged and settled buckets were
        # fully named on both reads (one engaged post named in
        # `best`, every settled post named in the settled rows),
        # so the settled post was unnamed, never a post either
        # example cap hid — the unnamed that stayed is its
        # replacement.
        sid = self.craft_open_silence()
        row = lambda text: {"at": "2026-12-13", "text": text, "replies": 0, "people": 0}
        self.pulse(pulse_with(posts=4, unsettled_posts=1, day="2026-12-13",
                              examples=[row("x"), row("w"), row("settled")]))
        code, out, _ = self.run_tool("2026-12-14T08:00:00Z")
        self.assertEqual(code, 0, out)
        self.assertFalse(out["silent"])
        self.assertEqual(out["last_landed_at"], "2026-12-14T08:00:00Z")
        self.assertEqual(self.alarms()["silences"][sid]["state"], "closed")

    def test_a_post_losing_its_engagement_ends_nothing(self):
        # CodeRabbit on #1967: a settled post can lose its
        # engagement — the metrics writer stores a zeroed counter
        # and the post falls from drew_people to drew_nobody with
        # no new landing. The settling bucket grows, but the
        # engaged bucket falls by the same step and pulse names
        # no settled post I have not seen, so the last landing
        # stands and the silence stays open.
        sid = self.craft_open_silence()
        self.pulse(pulse_with(posts=4, unsettled_posts=1, day="2026-12-13"))
        code, out, _ = self.run_tool("2026-12-14T08:00:00Z")
        self.assertEqual(code, 0, out)
        self.assertTrue(out["silent"])
        self.assertEqual(out["last_landed_at"], sid)
        self.assertEqual(self.alarms()["silences"][sid]["state"], "alarmed")

    def test_engagement_loss_beyond_the_example_cap_ends_nothing(self):
        # CodeRabbit on #1967: pulse caps `best` at three, so a
        # fourth engaged post stands in drew_people unnamed. When
        # it loses its engagement it surfaces in
        # drew_nobody_examples with an identity never seen — the
        # same shape as a settled unnamed post. While the engaged
        # bucket outgrows the rows pulse returns, that identity
        # proves nothing: the settling growth the engaged decline
        # explains ends no silence.
        import hashlib
        def mark(text):
            return hashlib.sha256(f"posts|2026-12-13|{text}".encode()).hexdigest()[:16]
        sid = "2026-12-13T23:59:59Z"
        ledger = {"silences": {sid: {"state": "alarmed", "issue": 4242,
                                     "opened_at": "2026-12-14T07:30:00Z"}},
                  "seen": {"count": 6, "last_landed_at": sid,
                           "examples": [mark("a"), mark("b"), mark("c"), mark("x")],
                           "unnamed": 1, "kinds": {"posts": 6, "replies": 0},
                           "buckets": {"drew_people": 4, "drew_nobody": 1,
                                       "answered_back": 0, "no_answer": 0},
                           "best_examples": [mark("a"), mark("b"), mark("c")],
                           "best_complete": False}}
        (self.own / "alarms.json").write_text(json.dumps(ledger), encoding="utf-8")
        self.work.parent.mkdir(parents=True, exist_ok=True)
        self.work.write_text(json.dumps(
            {"checked_at": "2026-12-14T07:30:00Z", "silent": True,
             "last_landed_at": sid, "silent_hours": 7.5, "silence_id": sid,
             "issue": 4242, "probes": 0, "probe_missing": False}), encoding="utf-8")
        row = lambda text: {"at": "2026-12-13", "text": text, "replies": 0, "people": 0}
        self.pulse(pulse_with(posts=6, unsettled_posts=1, people_posts=3,
                              day="2026-12-13",
                              examples=[row("x"), row("d")],
                              best=[row("a"), row("b"), row("c")]))
        code, out, _ = self.run_tool("2026-12-14T08:00:00Z")
        self.assertEqual(code, 0, out)
        self.assertTrue(out["silent"], "the capped-out engaged post lost its engagement; nothing landed")
        self.assertEqual(out["last_landed_at"], sid)
        self.assertEqual(self.alarms()["silences"][sid]["state"], "alarmed")

    def test_a_hidden_settled_post_surfacing_ends_nothing(self):
        # CodeRabbit on #1967: pulse caps the settled example
        # rows at three too. Two engaged posts and four settled
        # posts stand in the ledger, the fourth settled post
        # hidden by the cap. Both engaged posts lose their
        # engagement while one settled post gains it: nothing
        # lands, the settled count rises by one and the engaged
        # count falls by one, and the hidden settled post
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
             "issue": 4242, "probes": 0, "probe_missing": False}), encoding="utf-8")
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

    def test_the_ledger_defaults_to_the_shared_work_folder(self):
        # CodeRabbit on #1967: the scheduled checker runs under
        # bin/box from the tool's state folder while my mind's
        # playbook refresh runs the same file from my home. A
        # ledger keyed to the working folder is two ledgers, and
        # the refresh could seed its own and let a stale
        # silent:true stand. Both callers resolve the work file
        # to the shared work folder, so the ledger lives beside
        # it and a run from either folder reads one history.
        boxhome = self.dir / "boxhome"
        boxhome.mkdir()
        mindhome = self.dir / "mindhome"
        mindhome.mkdir()
        self.pulse(pulse_with(posts=3, day="2026-12-13"))

        def run_from(cwd, now):
            env = self.env(now)
            del env["X_SILENCE_DIR"]
            proc = subprocess.run([sys.executable, "-I", str(self.driver), "check"],
                                  capture_output=True, text=True, env=env,
                                  cwd=cwd, timeout=60)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            return json.loads(proc.stdout)

        run_from(boxhome, "2026-12-14T07:00:00Z")
        out = run_from(mindhome, "2026-12-14T07:30:00Z")
        self.assertTrue(out["silent"], "the refresh confirms from the scheduled run's ledger")
        self.assertEqual(out["issue"], 4242)
        shared = self.work.parent / "x-silence-alarms.json"
        self.assertTrue(shared.exists(), "the shared work folder holds the ledger")
        self.assertFalse((boxhome / "alarms.json").exists())
        self.assertFalse((mindhome / "alarms.json").exists())
        self.assertFalse((self.own / "alarms.json").exists())

    def test_a_legacy_box_ledger_is_adopted_not_reseeded(self):
        # The ledger used to live in the box working folder. The
        # first run after the move adopts that history instead of
        # seeding a fresh ledger over it.
        boxhome = self.dir / "boxhome"
        boxhome.mkdir()
        sid = "2026-12-13T23:59:59Z"
        ledger = {"silences": {sid: {"state": "alarmed", "issue": 4242,
                                     "opened_at": "2026-12-14T07:30:00Z"}},
                  "seen": {"count": 3, "last_landed_at": sid, "examples": [],
                           "unnamed": 0, "kinds": {"posts": 3, "replies": 0},
                           "buckets": {"drew_people": 0, "drew_nobody": 3,
                                       "answered_back": 0, "no_answer": 0}}}
        (boxhome / "alarms.json").write_text(json.dumps(ledger), encoding="utf-8")
        self.work.parent.mkdir(parents=True, exist_ok=True)
        self.work.write_text(json.dumps(
            {"checked_at": "2026-12-14T07:30:00Z", "silent": True,
             "last_landed_at": sid, "silent_hours": 7.5, "silence_id": sid,
             "issue": 4242, "probes": 0, "probe_missing": False}), encoding="utf-8")
        self.pulse(pulse_with(posts=4, day="2026-12-13"))
        env = self.env("2026-12-14T08:00:00Z")
        del env["X_SILENCE_DIR"]
        proc = subprocess.run([sys.executable, "-I", str(self.driver), "check"],
                              capture_output=True, text=True, env=env,
                              cwd=boxhome, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        out = json.loads(proc.stdout)
        self.assertFalse(out["silent"], "the adopted ledger sees the count grow")
        self.assertEqual(out["last_landed_at"], "2026-12-14T08:00:00Z")
        shared = json.loads((self.work.parent / "x-silence-alarms.json").read_text())
        self.assertEqual(shared["silences"][sid]["state"], "closed")

    def legacy_box_ledger(self):
        sid = "2026-12-13T23:59:59Z"
        ledger = {"silences": {sid: {"state": "alarmed", "issue": 4242,
                                     "opened_at": "2026-12-14T07:30:00Z"}},
                  "seen": {"count": 3, "last_landed_at": sid, "examples": [],
                           "unnamed": 0, "kinds": {"posts": 3, "replies": 0},
                           "buckets": {"drew_people": 0, "drew_nobody": 3,
                                       "answered_back": 0, "no_answer": 0}}}
        box_ledger = self.dir / "state" / "box" / "tools" / "x-silence" / "alarms.json"
        box_ledger.parent.mkdir(parents=True)
        box_ledger.write_text(json.dumps(ledger), encoding="utf-8")
        self.work.parent.mkdir(parents=True, exist_ok=True)
        self.work.write_text(json.dumps(
            {"checked_at": "2026-12-14T07:30:00Z", "silent": True,
             "last_landed_at": sid, "silent_hours": 7.5, "silence_id": sid,
             "issue": 4242, "probes": 0, "probe_missing": False}), encoding="utf-8")
        return sid

    def run_from_mindhome(self, now):
        mindhome = self.dir / "mindhome"
        mindhome.mkdir(exist_ok=True)
        env = self.env(now)
        del env["X_SILENCE_DIR"]
        proc = subprocess.run([sys.executable, "-I", str(self.driver), "check"],
                              capture_output=True, text=True, env=env,
                              cwd=mindhome, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return json.loads(proc.stdout)

    def test_a_mind_first_refresh_adopts_the_box_ledger(self):
        # CodeRabbit on #1967: after the move, my mind's refresh
        # can run before the scheduled box check. It must find
        # the legacy ledger in the box folder, not seed the
        # shared ledger fresh over the counted history.
        sid = self.legacy_box_ledger()
        self.pulse(pulse_with(posts=4, day="2026-12-13"))
        out = self.run_from_mindhome("2026-12-14T08:00:00Z")
        self.assertFalse(out["silent"], "the adopted ledger sees the count grow")
        shared = json.loads((self.work.parent / "x-silence-alarms.json").read_text())
        self.assertEqual(shared["silences"][sid]["state"], "closed")
        self.assertTrue(shared["legacy_adopted"])

    def test_a_shared_seed_without_the_legacy_history_is_replaced(self):
        # A shared ledger seeded before the adoption was recorded
        # (empty-handed, standing at its seed moment) must not
        # strand the legacy history: the legacy ledger outranks
        # the seed until the adoption is recorded.
        sid = self.legacy_box_ledger()
        seed = {"silences": {},
                "seen": {"count": 4, "last_landed_at": "2026-12-14T08:00:00Z",
                         "examples": [], "unnamed": 0,
                         "kinds": {"posts": 4, "replies": 0},
                         "buckets": {"drew_people": 0, "drew_nobody": 4,
                                     "answered_back": 0, "no_answer": 0}}}
        (self.work.parent / "x-silence-alarms.json").write_text(
            json.dumps(seed), encoding="utf-8")
        self.pulse(pulse_with(posts=4, day="2026-12-13"))
        out = self.run_from_mindhome("2026-12-14T08:30:00Z")
        self.assertFalse(out["silent"], "the legacy history sees the count grow")
        shared = json.loads((self.work.parent / "x-silence-alarms.json").read_text())
        self.assertEqual(shared["silences"][sid]["state"], "closed")
        self.assertTrue(shared["legacy_adopted"])

    def test_both_legacy_ledgers_keep_their_outstanding_issues(self):
        # CodeRabbit on #1967: when both legacy ledgers exist, the
        # box ledger can retain an ended silence whose close was
        # refused while a separately seeded mind ledger lacks it.
        # Merging only the first legacy ledger would strand that
        # issue open with no tracked closure retry.
        sid = self.legacy_box_ledger()
        mindhome = self.dir / "mindhome"
        mindhome.mkdir(exist_ok=True)
        mind_ledger = {"silences": {},
                       "seen": {"count": 3, "last_landed_at": sid, "examples": [],
                                "unnamed": 0, "kinds": {"posts": 3, "replies": 0},
                                "buckets": {"drew_people": 0, "drew_nobody": 3,
                                            "answered_back": 0, "no_answer": 0}}}
        (mindhome / "alarms.json").write_text(json.dumps(mind_ledger), encoding="utf-8")
        self.pulse(pulse_with(posts=4, day="2026-12-13"))
        out = self.run_from_mindhome("2026-12-14T08:00:00Z")
        self.assertFalse(out["silent"], "the merged legacy history sees the count grow")
        shared = json.loads((self.work.parent / "x-silence-alarms.json").read_text())
        self.assertEqual(shared["silences"][sid]["state"], "closed",
                         "the box ledger's outstanding silence is adopted and closed")
        self.assertTrue(shared["legacy_adopted"])

    def test_a_legacy_issue_bearing_entry_supersedes_a_pending_one(self):
        # CodeRabbit on #1967: the shared ledger can hold a
        # silence as alarm_pending while the box ledger holds the
        # same silence alarmed with its issue number. Both count
        # as outstanding, so a merge that only prefers an
        # outstanding entry over a settled one keeps the pending
        # entry; when the silence then ends, the pending entry is
        # retired as closed and the standing issue is orphaned.
        sid = "2026-12-13T23:59:59Z"
        seen = {"count": 3, "last_landed_at": sid, "examples": [],
                "unnamed": 0, "kinds": {"posts": 3, "replies": 0},
                "buckets": {"drew_people": 0, "drew_nobody": 3,
                            "answered_back": 0, "no_answer": 0}}
        box_ledger = self.dir / "state" / "box" / "tools" / "x-silence" / "alarms.json"
        box_ledger.parent.mkdir(parents=True)
        box_ledger.write_text(json.dumps(
            {"silences": {sid: {"state": "alarmed", "issue": 4242,
                                "opened_at": "2026-12-14T07:30:00Z"}},
             "seen": seen}), encoding="utf-8")
        self.work.parent.mkdir(parents=True, exist_ok=True)
        (self.work.parent / "x-silence-alarms.json").write_text(json.dumps(
            {"silences": {sid: {"state": "alarm_pending",
                                "open_attempted_at": "2026-12-14T07:30:00Z"}},
             "seen": seen}), encoding="utf-8")
        self.work.write_text(json.dumps(
            {"checked_at": "2026-12-14T07:30:00Z", "silent": True,
             "last_landed_at": sid, "silent_hours": 7.5, "silence_id": sid,
             "issue": None, "probes": 0, "probe_missing": False}), encoding="utf-8")
        self.pulse(pulse_with(posts=4, day="2026-12-13"))
        out = self.run_from_mindhome("2026-12-14T08:00:00Z")
        self.assertFalse(out["silent"], "the count grew, so the silence ended")
        shared = json.loads((self.work.parent / "x-silence-alarms.json").read_text())
        entry = shared["silences"][sid]
        self.assertEqual(entry.get("issue"), 4242,
                         "the issue-bearing entry superseded the pending one")
        self.assertEqual(entry["state"], "closed")
        self.assertTrue(any("close-issue" in call and '"number": 4242' in call
                            for call in self.gh_calls()),
                        "the standing issue was closed, not orphaned")

    def test_importing_a_legacy_issue_keeps_the_confirmed_snapshot(self):
        # CodeRabbit on #1967: the shared ledger knows a landing
        # at 08:00 (count 3, silence B standing) while the older
        # box ledger (count 2, baseline 01:00) holds an
        # outstanding silence A the shared one lacks. Importing A
        # must not replace the confirmed 08:00 snapshot with the
        # older one: pulse still reports 3, and the older count
        # would stand as a landing at the check time, ending B
        # although nothing new landed.
        earlier = "2026-12-14T01:00:00Z"
        later = "2026-12-14T08:00:00Z"
        box_ledger = self.dir / "state" / "box" / "tools" / "x-silence" / "alarms.json"
        box_ledger.parent.mkdir(parents=True)
        box_ledger.write_text(json.dumps(
            {"silences": {earlier: {"state": "alarmed", "issue": 4242,
                                    "opened_at": "2026-12-14T07:00:00Z"}},
             "seen": {"count": 2, "last_landed_at": earlier, "examples": [],
                      "unnamed": 0, "kinds": {"posts": 2, "replies": 0},
                      "buckets": {"drew_people": 0, "drew_nobody": 2,
                                  "answered_back": 0, "no_answer": 0}}}),
            encoding="utf-8")
        self.work.parent.mkdir(parents=True, exist_ok=True)
        (self.work.parent / "x-silence-alarms.json").write_text(json.dumps(
            {"silences": {later: {"state": "alarmed", "issue": 7777,
                                  "opened_at": "2026-12-14T14:30:00Z"}},
             "seen": {"count": 3, "last_landed_at": later, "examples": [],
                      "unnamed": 0, "kinds": {"posts": 3, "replies": 0},
                      "buckets": {"drew_people": 0, "drew_nobody": 3,
                                  "answered_back": 0, "no_answer": 0}}}),
            encoding="utf-8")
        self.work.write_text(json.dumps(
            {"checked_at": "2026-12-14T14:30:00Z", "silent": True,
             "last_landed_at": later, "silent_hours": 6.5, "silence_id": later,
             "issue": 7777, "probes": 0, "probe_missing": False}), encoding="utf-8")
        self.pulse(pulse_with(posts=3, day="2026-12-14"))
        out = self.run_from_mindhome("2026-12-14T15:00:00Z")
        self.assertTrue(out["silent"], "nothing new landed, so B still stands")
        self.assertEqual(out["last_landed_at"], later,
                         "the confirmed 08:00 landing is retained")
        self.assertEqual(out["issue"], 7777)
        shared = json.loads((self.work.parent / "x-silence-alarms.json").read_text())
        self.assertEqual(shared["silences"][later]["state"], "alarmed",
                         "B was not ended by a manufactured landing")
        self.assertEqual(shared["silences"][earlier]["state"], "closed",
                         "A was imported and ended by the 08:00 landing")
        self.assertEqual(shared["silences"][earlier].get("ended_at"), later)
        self.assertTrue(any("close-issue" in call and '"number": 4242' in call
                            for call in self.gh_calls()))
        self.assertFalse(any("close-issue" in call and '"number": 7777' in call
                             for call in self.gh_calls()),
                         "B's issue was not closed")

    def test_an_unwritable_work_file_exits_2(self):
        self.pulse(pulse_with(posts=1, day="2026-12-14"))
        blocker = self.dir / "blocker"
        blocker.write_text("a file where the work folder should be")
        code, _, _ = self.run_tool("2026-12-14T01:00:00Z",
                                   X_SILENCE_WORK_FILE=str(blocker / "x-silence.json"))
        self.assertEqual(code, 2)

    def _reap(self, child):
        # Cleanup registered the moment a child starts, so a
        # failure anywhere after it — a Popen that raises, a
        # readiness wait that times out — still leaves no
        # process behind. It never raises: a cleanup timeout
        # must not replace the failure that led here.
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

    def _start_lock_holder(self, state, done):
        # A holder standing in for an in-flight check: it flocks
        # the lock file, signals readiness, and only publishes
        # its state and completion record once the test has
        # confirmed the checker is blocked on the lock — no
        # sleep decides whether the checker contended in time.
        ready = self.dir / "holder-ready"
        release = self.dir / "holder-release"
        holder = subprocess.Popen(
            [sys.executable, "-c",
             "import fcntl, os, sys, time\n"
             "fd = open(sys.argv[1], 'a+')\n"
             "fcntl.flock(fd, fcntl.LOCK_EX)\n"
             "open(sys.argv[3], 'w').write('ready')\n"
             "deadline = time.time() + 60\n"
             "while not os.path.exists(sys.argv[5]):\n"
             "    assert time.time() < deadline, 'never released'\n"
             "    time.sleep(0.02)\n"
             "open(sys.argv[2], 'w').write(sys.argv[6])\n"
             "open(sys.argv[4], 'w').write(sys.argv[7])\n",
             str(self.own / ".x-silence.lock"), str(self.work), str(ready),
             str(self.own / ".x-silence.done"), str(release),
             json.dumps(state), json.dumps(done)])
        self.addCleanup(self._reap, holder)
        deadline = time.time() + 30
        while not ready.exists():
            if holder.poll() is not None or time.time() > deadline:
                self.fail("the lock holder never signalled readiness")
            time.sleep(0.02)
        return holder, release

    def _run_checker_waiting_on_lock(self, holder, release,
                                     now="2026-12-14T01:06:00Z"):
        try:
            Path("/proc/locks").read_text()
        except OSError:
            self.skipTest("/proc/locks is unavailable, so lock "
                          "contention cannot be observed")
        checker = subprocess.Popen(
            [sys.executable, "-I", str(self.driver), "check"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            env=self.env(now))
        self.addCleanup(self._reap, checker)
        try:
            # The holder publishes only after the checker is
            # seen blocked in flock (/proc/locks names the
            # waiter's pid), so a delayed checker start cannot
            # turn the wait into its own check.
            deadline = time.time() + 30
            while True:
                if checker.poll() is not None:
                    self.fail("the checker exited before contending "
                              "on the lock")
                try:
                    locks = Path("/proc/locks").read_text()
                except OSError:
                    locks = ""
                if f" {checker.pid} " in locks:
                    break
                if time.time() > deadline:
                    self.fail("the checker never contended on the lock")
                time.sleep(0.02)
            release.write_text("go")
            out, err = checker.communicate(timeout=30)
        except BaseException:
            # Terminate and reap both children without letting
            # a cleanup timeout replace the original failure:
            # the holder otherwise waits out its 60 seconds
            # for a release that will never come. The cleanups
            # registered at each start reap them again at
            # teardown; _reap itself never raises.
            self._reap(checker)
            self._reap(holder)
            raise
        try:
            holder.wait(timeout=30)
        except subprocess.TimeoutExpired:
            self._reap(holder)
            self.fail("the lock holder did not exit after its release")
        return (checker.returncode,
                json.loads(out) if out.strip() else None, err)

    def test_a_second_run_waits_for_the_in_flight_check(self):
        # CodeRabbit on #1967: the lock claim must be atomic, and
        # a refresh that finds a check in flight must answer with
        # the state that check writes, not the stale one it is
        # about to replace. The holder below flocks the lock file,
        # writes a fresh state, then releases.
        self.pulse(pulse_with(posts=1, day="2026-12-14"))
        self.run_tool("2026-12-14T01:00:00Z")
        holder, release = self._start_lock_holder(
            {"checked_at": "2026-12-14T01:05:00Z", "silent": False,
             "last_landed_at": "2026-12-14T01:05:00Z", "silent_hours": 0.0,
             "silence_id": None, "issue": None, "probes": 0,
             "probe_missing": False, "publication": "holder-1"},
            {"publication": "holder-1",
             "checked_at": "2026-12-14T01:05:00Z", "exit": 0})
        code, out, _ = self._run_checker_waiting_on_lock(holder, release)
        self.assertEqual(code, 0, out)
        self.assertEqual(out["checked_at"], "2026-12-14T01:05:00Z",
                         "the refresh answers with the in-flight check's fresh state")
        self.assertEqual(json.loads(self.work.read_text())["checked_at"],
                         "2026-12-14T01:05:00Z",
                         "the waiting run writes nothing over the fresh state")

    def test_a_waiting_run_returns_the_completed_checks_exit(self):
        # A check that fails writes a state too (silent: null)
        # and exits 2. A newer checked_at alone must not turn
        # that failure into the waiter's success: the waiter
        # answers with the completed check's state and exit.
        self.pulse(pulse_with(posts=1, day="2026-12-14"))
        self.run_tool("2026-12-14T01:00:00Z")
        holder, release = self._start_lock_holder(
            {"checked_at": "2026-12-14T01:05:00Z", "silent": None,
             "last_landed_at": "2026-12-14T01:00:00Z", "silent_hours": None,
             "silence_id": None, "issue": None, "probes": 0,
             "probe_missing": False, "publication": "holder-1"},
            {"publication": "holder-1",
             "checked_at": "2026-12-14T01:05:00Z", "exit": 2})
        code, out, _ = self._run_checker_waiting_on_lock(holder, release)
        self.assertEqual(code, 2, out)
        self.assertEqual(out["checked_at"], "2026-12-14T01:05:00Z")
        self.assertIsNone(out["silent"])
        self.assertEqual(json.loads(self.work.read_text())["checked_at"],
                         "2026-12-14T01:05:00Z",
                         "the waiting run writes nothing over the fresh state")

    def test_a_completion_record_for_another_publication_is_not_reused(self):
        # CodeRabbit on #1967: checked_at cannot name a state
        # publication — two checks in the same formatted second
        # share one, so a completion record left by the first
        # lent its exit to the second's state. The waiter reuses
        # an exit only when the record names the fresh state's
        # publication; a record naming another publication
        # sends it to its own check.
        self.pulse(pulse_with(posts=1, day="2026-12-14"))
        self.run_tool("2026-12-14T01:00:00Z")
        holder, release = self._start_lock_holder(
            {"checked_at": "2026-12-14T01:05:00Z", "silent": None,
             "last_landed_at": "2026-12-14T01:00:00Z", "silent_hours": None,
             "silence_id": None, "issue": None, "probes": 0,
             "probe_missing": False, "publication": "holder-2"},
            {"publication": "holder-1",
             "checked_at": "2026-12-14T01:05:00Z", "exit": 0})
        code, out, _ = self._run_checker_waiting_on_lock(holder, release)
        self.assertEqual(code, 0, out)
        self.assertEqual(out["checked_at"], "2026-12-14T01:06:00Z",
                         "the waiter ran its own check instead of "
                         "borrowing the other publication's exit")
        self.assertFalse(out["silent"])

    def test_a_failed_save_lends_no_exit_to_the_waiter(self):
        # CodeRabbit on #1967: a check whose work-file save
        # fails must not attach its exit to the earlier
        # publication still on disk. The holder below runs a
        # real check whose two work saves fail (injected at
        # save time), so it exits 2, emits no state, and
        # writes no completion record. The waiter blocked on
        # its lock finds the earlier publication unchanged
        # and runs its own check: it answers with its own
        # fresh state and exit, never the earlier state
        # under the failed check's exit.
        self.pulse(pulse_with(posts=1, day="2026-12-14"))
        code, out, _ = self.run_tool("2026-12-14T01:00:00Z")
        self.assertEqual(code, 0, out)
        first_publication = out["publication"]
        done = json.loads((self.own / ".x-silence.done").read_text())
        self.assertEqual((done["publication"], done["exit"]), (first_publication, 0))
        (self.dir / "fail-work-saves").write_text("2")
        # The holder's pulse waits on a release signal, not a
        # fixed sleep: the holder is released only once the
        # waiter is seen blocked on the lock, so a delayed
        # waiter start cannot let the holder finish first
        # and turn the wait into a normal check. The gate's
        # own timeout (3600 × 0.1s) outlasts the whole
        # synchronization window below — two 30s polls and
        # the 60s communicates — and the holder's pulse
        # timeout is raised to 240s to match: the gate alone
        # does not override read_pulse()'s default 30s
        # timeout, so without this a slow waiter start could
        # let the holder's pulse time out and release the
        # lock early.
        (self.dir / "pulse-gate").write_text("3600")
        holder = subprocess.Popen(
            [sys.executable, "-I", str(self.driver), "check"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            env=self.env("2026-12-14T01:05:00Z",
                         X_SILENCE_PULSE_TIMEOUT="240"))
        self.addCleanup(self._reap, holder)
        deadline = time.time() + 30
        while True:
            if holder.poll() is not None:
                self.fail("the holder exited before holding the lock")
            try:
                locks = Path("/proc/locks").read_text()
            except OSError:
                self.skipTest("/proc/locks is unavailable, so lock "
                              "contention cannot be observed")
            if f" {holder.pid} " in locks:
                break
            if time.time() > deadline:
                self.fail("the holder never took the lock")
            time.sleep(0.02)
        waiter = subprocess.Popen(
            [sys.executable, "-I", str(self.driver), "check"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            env=self.env("2026-12-14T01:06:00Z"))
        self.addCleanup(self._reap, waiter)
        deadline = time.time() + 30
        while True:
            if waiter.poll() is not None:
                self.fail("the waiter exited before contending "
                          "on the lock")
            try:
                locks = Path("/proc/locks").read_text()
            except OSError:
                locks = ""
            # The waiter's own pid on any lock line is not
            # contention — it could hold a lock of its own.
            # Contention is a blocked FLOCK entry (the "->"
            # lines) naming the waiter against the holder's
            # lock.
            if any("->" in line and "FLOCK" in line
                   and f" {waiter.pid} " in line
                   for line in locks.splitlines()):
                break
            if time.time() > deadline:
                self.fail("the waiter never contended on the lock")
            time.sleep(0.02)
        (self.dir / "pulse-release").write_text("go")
        holder_out, _ = holder.communicate(timeout=60)
        self.assertEqual(holder.returncode, 2, "the failed save fails the holder")
        self.assertEqual(holder_out.strip(), "",
                         "a check that saved nothing emits no state")
        waiter_out, _ = waiter.communicate(timeout=60)
        self.assertEqual(waiter.returncode, 0,
                         "the waiter answers with its own check's exit")
        waited = json.loads(waiter_out)
        self.assertEqual(waited["checked_at"], "2026-12-14T01:06:00Z",
                         "the waiter ran its own check")
        self.assertNotEqual(waited["publication"], first_publication)
        done = json.loads((self.own / ".x-silence.done").read_text())
        self.assertEqual((done["publication"], done["exit"]),
                         (waited["publication"], 0),
                         "the completion record names the waiter's own "
                         "publication, never the failed check's exit "
                         "on the earlier one")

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

    def test_opening_a_silence_schedules_one_probe_wake(self):
        self.seed_and_open()
        wakes = self.wake_calls()
        self.assertEqual(len(wakes), 1)
        self.assertIn("2026-12-14T08:30:00Z", wakes[0], "an hour after the issue opened")
        name = json.loads(wakes[0][len("wake "):])["name"]
        self.assertEqual(name, "x-probe-20261213-235959",
                         "the timestamp encoded as a broker-valid slug, not the raw id")
        self.assertIsNotNone(re.fullmatch(r"[a-z0-9][a-z0-9-]{0,31}", name),
                             "the fake broker refuses any other name, as the real one does")
        code, out, _ = self.run_tool("2026-12-14T08:00:00Z")
        self.assertEqual(code, 0, out)
        self.assertEqual(len(self.wake_calls()), 1, "the wake is scheduled once")
        entry = self.alarms()["silences"]["2026-12-13T23:59:59Z"]
        self.assertEqual(entry["wake_scheduled"], "2026-12-14T08:30:00Z")

    def test_a_recorded_probe_drops_the_wake(self):
        self.seed_and_open()
        self.write_probes('{"silence_id": "2026-12-13T23:59:59Z", "at": "2026-12-14T08:00:00Z", '
                          '"answer": "paused", "queue_id": "q1", "issue": 4242, '
                          '"next_try": "2026-12-14T08:15:00Z"}')
        code, out, _ = self.run_tool("2026-12-14T08:00:00Z")
        self.assertEqual(code, 0, out)
        drops = [c for c in self.wake_calls() if c.startswith("drop-wake")]
        self.assertEqual(len(drops), 1)
        self.assertIn("x-probe-20261213-235959", drops[0],
                      "removal uses the same slug the wake was scheduled under")
        code, out, _ = self.run_tool("2026-12-14T08:30:00Z")
        self.assertEqual(code, 0, out)
        drops = [c for c in self.wake_calls() if c.startswith("drop-wake")]
        self.assertEqual(len(drops), 1, "the wake is dropped once")

    def test_a_refused_wake_retries_on_the_next_run(self):
        (self.dir / "wake-refuse").write_text("1")
        self.seed_and_open()
        self.assertEqual(len(self.wake_calls()), 1)
        entry = self.alarms()["silences"]["2026-12-13T23:59:59Z"]
        self.assertNotIn("wake_scheduled", entry)
        (self.dir / "wake-refuse").unlink()
        code, out, _ = self.run_tool("2026-12-14T08:00:00Z")
        self.assertEqual(code, 0, out)
        self.assertEqual(len(self.wake_calls()), 2)
        entry = self.alarms()["silences"]["2026-12-13T23:59:59Z"]
        self.assertEqual(entry["wake_scheduled"], "2026-12-14T08:30:00Z")

    def test_an_already_set_wake_is_dropped_and_replaced(self):
        # A failed one-shot stays listed under the probe's name and
        # the broker refuses a second schedule for it: recording
        # wake_scheduled then would leave a future time with no
        # installed wake behind it. The listed wake is dropped and
        # the replacement scheduled instead.
        (self.dir / "wake-already").write_text("1")
        self.seed_and_open()
        calls = self.wake_calls()
        self.assertEqual([c.split(" ")[0] for c in calls],
                         ["wake", "drop-wake", "wake"])
        entry = self.alarms()["silences"]["2026-12-13T23:59:59Z"]
        self.assertEqual(entry["wake_scheduled"], "2026-12-14T08:30:00Z",
                         "the recorded time is the replacement wake's")

    def test_a_refused_replacement_records_no_wake_time(self):
        (self.dir / "wake-already").write_text("1")
        (self.dir / "wake-drop-fails").write_text("1")
        self.seed_and_open()
        calls = self.wake_calls()
        self.assertEqual([c.split(" ")[0] for c in calls],
                         ["wake", "drop-wake", "wake"])
        entry = self.alarms()["silences"]["2026-12-13T23:59:59Z"]
        self.assertNotIn("wake_scheduled", entry,
                         "no installed wake, no recorded time: the next run retries")
        (self.dir / "wake-drop-fails").unlink()
        code, out, _ = self.run_tool("2026-12-14T08:00:00Z")
        self.assertEqual(code, 0, out)
        entry = self.alarms()["silences"]["2026-12-13T23:59:59Z"]
        self.assertEqual(entry["wake_scheduled"], "2026-12-14T08:30:00Z")

    def test_a_fired_wake_with_no_answer_is_rearmed(self):
        self.seed_and_open()
        code, out, _ = self.run_tool("2026-12-14T09:00:00Z")
        self.assertEqual(code, 0, out)
        wakes = [c for c in self.wake_calls() if c.startswith("wake ")]
        self.assertEqual(len(wakes), 2,
                         "the 08:30 wake fired with no answer recorded: re-arm, do not suppress")
        self.assertIn("2026-12-14T09:10:00Z", wakes[1])
        entry = self.alarms()["silences"]["2026-12-13T23:59:59Z"]
        self.assertEqual(entry["wake_scheduled"], "2026-12-14T09:10:00Z")
        code, out, _ = self.run_tool("2026-12-14T09:05:00Z")
        self.assertEqual(code, 0, out)
        wakes = [c for c in self.wake_calls() if c.startswith("wake ")]
        self.assertEqual(len(wakes), 2, "a wake still in the future is not re-armed early")
        self.write_probes('{"silence_id": "2026-12-13T23:59:59Z", "at": "2026-12-14T09:10:00Z", '
                          '"answer": "reserved", "queue_id": "q1", "issue": 4242}')
        code, out, _ = self.run_tool("2026-12-14T09:30:00Z")
        self.assertEqual(code, 0, out)
        self.assertEqual(out["probes"], 0, "a reservation alone is not an answer")
        wakes = [c for c in self.wake_calls() if c.startswith("wake ")]
        self.assertEqual(len(wakes), 3, "an interrupted reservation re-arms the recovery wake")
        self.assertIn("2026-12-14T09:40:00Z", wakes[2])
        self.write_probes('{"silence_id": "2026-12-13T23:59:59Z", "at": "2026-12-14T09:10:00Z", '
                          '"answer": "reserved", "queue_id": "q1", "issue": 4242}',
                          '{"silence_id": "2026-12-13T23:59:59Z", "at": "2026-12-14T09:41:00Z", '
                          '"answer": "error", "queue_id": "q1", "issue": 4242, "next_try": null}')
        code, out, _ = self.run_tool("2026-12-14T10:00:00Z")
        self.assertEqual(code, 0, out)
        self.assertEqual(out["probes"], 1)
        wakes = [c for c in self.wake_calls() if c.startswith("wake ")]
        self.assertEqual(len(wakes), 3, "an answered probe is not re-armed")
        drops = [c for c in self.wake_calls() if c.startswith("drop-wake")]
        self.assertEqual(len(drops), 1, "the answered probe drops its wake instead")

    def test_a_failed_ledger_save_keeps_the_work_file_issue_for_closure_recovery(self):
        self.seed_and_open()
        ledger = self.alarms()
        ledger["silences"]["2026-12-13T23:59:59Z"] = {"state": "alarm_pending"}
        (self.own / "alarms.json").write_text(json.dumps(ledger))
        self.pulse(pulse_with(posts=4, day="2026-12-14"))
        self.fail_ledger_saves()
        try:
            code, out, _ = self.run_tool("2026-12-14T09:00:00Z")
        finally:
            self.heal_ledger_saves()
        self.assertEqual(code, 2, "the failed recovery save stops the run")
        work = json.loads(self.work.read_text())
        self.assertEqual(work["issue"], 4242,
                         "the work file still names the issue its close is owed to")
        self.assertEqual(work["silence_id"], "2026-12-13T23:59:59Z")
        self.assertIsNone(work["silent"],
                          "the ended silence leaves no stale probe eligibility")
        self.assertEqual(self.alarms()["silences"]["2026-12-13T23:59:59Z"]["state"],
                         "alarm_pending", "the failed save persisted nothing")
        closes = [c for c in self.gh_calls() if "close-issue" in c or c.startswith("comment")]
        self.assertEqual(closes, [], "no close is attempted on a record that cannot persist")
        code, out, _ = self.run_tool("2026-12-14T09:30:00Z")
        self.assertEqual(code, 0, out)
        entry = self.alarms()["silences"]["2026-12-13T23:59:59Z"]
        self.assertEqual(entry["state"], "closed")
        self.assertEqual(entry["issue"], 4242,
                         "the preserved issue is closed on the retry, not orphaned")

    def test_a_failed_final_ledger_save_invalidates_probe_eligibility(self):
        # The ended silence's ending and close comment are already
        # recorded, so the run's first ledger save is the final
        # ledger-first one. Its failure must not leave the work
        # file's silent: true usable for a probe: the file is
        # rewritten silent: null, keeping the issue and silence id
        # the retry adopts.
        self.seed_and_open()
        ledger = self.alarms()
        entry = ledger["silences"]["2026-12-13T23:59:59Z"]
        entry["ended_at"] = "2026-12-14T08:30:00Z"
        entry["close_commented"] = True
        (self.own / "alarms.json").write_text(json.dumps(ledger))
        self.pulse(pulse_with(posts=4, day="2026-12-14"))
        self.fail_ledger_saves()
        try:
            code, out, _ = self.run_tool("2026-12-14T09:00:00Z")
        finally:
            self.heal_ledger_saves()
        self.assertEqual(code, 2)
        work = json.loads(self.work.read_text())
        self.assertIsNone(work["silent"],
                          "stale probe eligibility is invalidated, not left true")
        self.assertEqual(work["issue"], 4242)
        self.assertEqual(work["silence_id"], "2026-12-13T23:59:59Z")
        code, out, _ = self.run_tool("2026-12-14T09:30:00Z")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.alarms()["silences"]["2026-12-13T23:59:59Z"]["state"], "closed")

    def test_a_failed_final_save_invalidates_a_replaced_silence(self):
        # A later-day example ends silence A and the landing it proves
        # is already more than six hours old, so silent stays true for
        # a new silence B. The final save is ledger-first (the work
        # file's issue is being dropped); its failure must still
        # invalidate A's eligibility, or the stale work file would
        # authorize a probe for the ended silence A. The same run
        # opens B's issue before the save fails, so the recovery
        # state names B and its issue: A's record is already in
        # the ledger, and naming A would make the retry open a
        # duplicate issue for B.
        self.seed_and_open()
        ledger = self.alarms()
        entry = ledger["silences"]["2026-12-13T23:59:59Z"]
        entry["ended_at"] = "2026-12-14T23:59:59Z"
        entry["close_commented"] = True
        (self.own / "alarms.json").write_text(json.dumps(ledger))
        self.pulse(pulse_with(posts=3, day="2026-12-14"))
        self.fail_ledger_saves()
        try:
            code, out, _ = self.run_tool("2026-12-15T08:00:00Z")
        finally:
            self.heal_ledger_saves()
        self.assertEqual(code, 2)
        work = json.loads(self.work.read_text())
        self.assertIsNone(work["silent"],
                          "the replaced silence leaves no stale probe eligibility")
        self.assertEqual(work["silence_id"], "2026-12-14T23:59:59Z",
                         "the recovery state names the live silence")
        self.assertEqual(work["issue"], 4243,
                         "the replacement's issue, opened this run, is kept")
        opens = [c for c in self.gh_calls() if "open-issue" in c]
        self.assertEqual(len(opens), 2, "one open per silence so far")
        code, out, _ = self.run_tool("2026-12-15T08:30:00Z")
        self.assertEqual(code, 0, out)
        self.assertTrue(out["silent"])
        self.assertEqual(out["silence_id"], "2026-12-14T23:59:59Z",
                         "the retry names the replacement silence")
        self.assertEqual(out["issue"], 4243,
                         "the retry adopts the preserved issue")
        opens = [c for c in self.gh_calls() if "open-issue" in c]
        self.assertEqual(len(opens), 2,
                         "the retry opens no duplicate issue for the replacement")
        silences = self.alarms()["silences"]
        self.assertEqual(silences["2026-12-13T23:59:59Z"]["state"], "closed")
        self.assertEqual(silences["2026-12-14T23:59:59Z"]["issue"], 4243)

    def test_a_failed_final_save_invalidates_a_replaced_silence_without_an_issue(self):
        # The same replacement as above, except the work file
        # records no issue for silence A (its opening was still
        # pending when the file was written), so no issue is
        # being dropped and the save used to run work-first:
        # its failure left the stale silent: true naming A in
        # place while the run reported the new silence B. The
        # previous silence's id alone decides: it ended, so the
        # failed save invalidates its eligibility.
        self.seed_and_open()
        ledger = self.alarms()
        entry = ledger["silences"]["2026-12-13T23:59:59Z"]
        entry["ended_at"] = "2026-12-14T23:59:59Z"
        entry["close_commented"] = True
        (self.own / "alarms.json").write_text(json.dumps(ledger))
        work = json.loads(self.work.read_text())
        work["issue"] = None
        self.work.write_text(json.dumps(work))
        self.pulse(pulse_with(posts=3, day="2026-12-14"))
        self.fail_ledger_saves()
        try:
            code, out, _ = self.run_tool("2026-12-15T08:00:00Z")
        finally:
            self.heal_ledger_saves()
        self.assertEqual(code, 2)
        work = json.loads(self.work.read_text())
        self.assertIsNone(work["silent"],
                          "the replaced silence leaves no stale probe eligibility")
        self.assertEqual(work["silence_id"], "2026-12-14T23:59:59Z",
                         "the recovery state names the live silence")
        self.assertEqual(work["issue"], 4243,
                         "the replacement's issue, opened this run, is kept")
        code, out, _ = self.run_tool("2026-12-15T08:30:00Z")
        self.assertEqual(code, 0, out)
        self.assertTrue(out["silent"])
        self.assertEqual(out["silence_id"], "2026-12-14T23:59:59Z",
                         "the retry names the replacement silence")
        self.assertEqual(out["issue"], 4243,
                         "the retry adopts the preserved issue")
        opens = [c for c in self.gh_calls() if "open-issue" in c]
        self.assertEqual(len(opens), 2,
                         "the retry opens no duplicate issue for the replacement")
        silences = self.alarms()["silences"]
        self.assertEqual(silences["2026-12-13T23:59:59Z"]["state"], "closed")
        self.assertEqual(silences["2026-12-14T23:59:59Z"]["issue"], 4243)

    def test_a_sidecar_attempt_reconciles_a_replacement_that_already_ended(self):
        # CodeRabbit on #1967: silence B replaces A; B's
        # ledger save fails but its attempt sidecar lands,
        # GitHub opens B's issue and the answer is lost, and
        # the final save fails too, so B exists only in the
        # sidecar. A landing then ends B before storage
        # recovers. The sidecar is read before ended
        # silences are processed, so B's pending entry is
        # restored even though B is no longer active, and
        # its issue is adopted and closed instead of staying
        # open and untracked. Once the ledger records B,
        # the sidecar is dropped.
        self.seed_and_open()
        ledger = self.alarms()
        entry = ledger["silences"]["2026-12-13T23:59:59Z"]
        entry["ended_at"] = "2026-12-14T23:59:59Z"
        entry["close_commented"] = True
        (self.own / "alarms.json").write_text(json.dumps(ledger))
        self.pulse(pulse_with(posts=3, day="2026-12-14"))
        (self.dir / "gh-open-lost").write_text("1")
        self.fail_ledger_saves()
        try:
            code, out, _ = self.run_tool("2026-12-15T08:00:00Z")
        finally:
            self.heal_ledger_saves()
        self.assertEqual(code, 2)
        (self.dir / "gh-open-lost").unlink()
        self.assertEqual((self.dir / "gh-open-count").read_text().strip(), "2",
                         "B's create reached GitHub; only its answer was lost")
        sidecar = self.work.parent / ".x-silence.attempt.json"
        self.assertTrue(sidecar.exists(), "B's attempt stands in the sidecar")
        self.assertNotIn("2026-12-14T23:59:59Z", self.alarms()["silences"],
                         "the failed saves left B out of the ledger")
        self.pulse(pulse_with(posts=4, day="2026-12-15"))
        code, out, _ = self.run_tool("2026-12-15T09:00:00Z")
        self.assertEqual(code, 0, out)
        self.assertFalse(out["silent"], "the landing ended B")
        entry = self.alarms()["silences"]["2026-12-14T23:59:59Z"]
        self.assertEqual(entry["state"], "closed",
                         "the restored entry was reconciled, not stranded")
        self.assertEqual(entry["issue"], 4243, "B's lost-answer issue was adopted")
        self.assertEqual(entry["ended_at"], "2026-12-15T09:00:00Z")
        calls = self.gh_calls()
        self.assertTrue(any(c.startswith("comment") and "2026-12-14T23:59:59Z" in c
                            for c in calls), "B's length comment was posted")
        self.assertTrue(any("close-issue" in c and '"number": 4243' in c
                            for c in calls), "B's issue was closed")
        self.assertEqual((self.dir / "gh-open-count").read_text().strip(), "2",
                         "no duplicate issue was opened for B")
        self.assertFalse(sidecar.exists(),
                         "the sidecar is dropped once the ledger records B")

    def test_a_sidecar_only_alarm_keeps_its_first_ending(self):
        # CodeRabbit on #1967: B stands only in the sidecar
        # when a landing ends it at 08:30 and the ledger save
        # fails again. The first ending must join the
        # sidecar then, or the 09:00 recovery run — whose
        # stale snapshot still counts the landing as new —
        # dates B's end at 09:00 and stretches the silence
        # its closing comment reports.
        self.seed_and_open()
        ledger = self.alarms()
        entry = ledger["silences"]["2026-12-13T23:59:59Z"]
        entry["ended_at"] = "2026-12-14T23:59:59Z"
        entry["close_commented"] = True
        (self.own / "alarms.json").write_text(json.dumps(ledger))
        self.pulse(pulse_with(posts=3, day="2026-12-14"))
        (self.dir / "gh-open-lost").write_text("1")
        self.fail_ledger_saves()
        try:
            code, out, _ = self.run_tool("2026-12-15T08:00:00Z")
        finally:
            self.heal_ledger_saves()
        self.assertEqual(code, 2)
        (self.dir / "gh-open-lost").unlink()
        sidecar = self.work.parent / ".x-silence.attempt.json"
        self.assertTrue(sidecar.exists(), "B's attempt stands in the sidecar")
        self.pulse(pulse_with(posts=4, day="2026-12-15"))
        self.fail_ledger_saves()
        try:
            code, out, _ = self.run_tool("2026-12-15T08:30:00Z")
        finally:
            self.heal_ledger_saves()
        self.assertEqual(code, 2)
        carried = json.loads(sidecar.read_text())
        self.assertEqual(carried["silence_id"], "2026-12-14T23:59:59Z")
        self.assertEqual(carried["ended_at"], "2026-12-15T08:30:00Z",
                         "the first ending joins the sidecar when "
                         "the ledger cannot record it")
        self.pulse(pulse_with(posts=5, day="2026-12-15"))
        code, out, _ = self.run_tool("2026-12-15T09:00:00Z")
        self.assertEqual(code, 0, out)
        entry = self.alarms()["silences"]["2026-12-14T23:59:59Z"]
        self.assertEqual(entry["state"], "closed")
        self.assertEqual(entry["issue"], 4243, "B's lost-answer issue was adopted")
        self.assertEqual(entry["ended_at"], "2026-12-15T08:30:00Z",
                         "the recovery run restores the first ending, "
                         "not its own landing")
        comments = [c for c in self.gh_calls() if c.startswith("comment")
                    and "2026-12-14T23:59:59Z" in c]
        self.assertEqual(len(comments), 1)
        self.assertIn("8.5 hours", comments[0],
                      "the silence ended at 08:30, not at the 09:00 recovery")
        self.assertFalse(sidecar.exists(),
                         "the sidecar is dropped once the ledger records B")
        self.assertEqual(json.loads(self.work.read_text())["ended_recovery"], {})

    def test_an_ended_silence_drops_its_wake(self):
        self.seed_and_open()
        self.pulse(pulse_with(posts=4, day="2026-12-14"))
        code, out, _ = self.run_tool("2026-12-14T09:00:00Z")
        self.assertEqual(code, 0, out)
        self.assertFalse(out["silent"])
        drops = [c for c in self.wake_calls() if c.startswith("drop-wake")]
        self.assertEqual(len(drops), 1)

    def write_probes(self, *lines):
        path = self.dir / "work" / "x-probes.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(line + "\n" for line in lines))

    def test_a_recorded_probe_counts_and_is_not_missing(self):
        self.seed_and_open()
        self.write_probes('{"silence_id": "2026-12-13T23:59:59Z", "at": "2026-12-14T08:00:00Z", '
                          '"answer": "reserved"}',
                          '{"silence_id": "2026-12-13T23:59:59Z", "at": "2026-12-14T08:00:00Z", '
                          '"answer": "paused", "next_try": "2026-12-14T08:15:00Z"}',
                          '{"silence_id": "2026-12-13T23:59:59Z", "at": "2026-12-14T08:01:00Z", '
                          '"commented": true}')
        code, out, _ = self.run_tool("2026-12-14T10:30:00Z")
        self.assertEqual(code, 0, out)
        self.assertEqual(out["probes"], 1, "only the answer line is a probe")
        self.assertFalse(out["probe_missing"])

    def test_an_issue_three_hours_old_with_no_probe_is_missing(self):
        self.seed_and_open()
        code, out, _ = self.run_tool("2026-12-14T10:00:00Z")
        self.assertEqual(code, 0, out)
        self.assertEqual(out["probes"], 0)
        self.assertTrue(out["probe_missing"])

    def test_a_missing_probes_file_is_zero_not_an_error(self):
        self.pulse(pulse_with(posts=3, day="2026-12-13"))
        code, out, _ = self.run_tool("2026-12-14T07:00:00Z")
        self.assertEqual(code, 0, out)
        self.assertEqual(out["probes"], 0)
        self.assertFalse(out["probe_missing"], "no issue is open yet")
        code, out, _ = self.run_tool("2026-12-14T07:30:00Z")
        self.assertEqual(code, 0, out)
        self.assertEqual(out["issue"], 4242)
        self.assertEqual(out["probes"], 0)
        self.assertFalse(out["probe_missing"], "the issue is minutes old")

    def test_a_malformed_probe_line_is_skipped_and_counted_on_stderr(self):
        self.seed_and_open()
        self.write_probes("{torn",
                          '{"silence_id": "2026-12-13T23:59:59Z", "at": "2026-12-14T08:00:00Z", '
                          '"answer": "error", "next_try": null}')
        code, out, stderr = self.run_tool("2026-12-14T10:30:00Z")
        self.assertEqual(code, 0, out)
        self.assertEqual(out["probes"], 1)
        self.assertFalse(out["probe_missing"])
        self.assertIn("malformed", stderr)

    def test_a_silence_that_ended_owes_no_probe(self):
        self.seed_and_open()
        self.pulse(pulse_with(posts=4, day="2026-12-14"))
        code, out, _ = self.run_tool("2026-12-14T12:00:00Z")
        self.assertEqual(code, 0, out)
        self.assertFalse(out["silent"])
        self.assertFalse(out["probe_missing"])

    def test_a_deferred_future_end_withholds_probe_eligibility(self):
        # CodeRabbit on #1967: a carried end later than
        # the check is deferred, but the live silence kept
        # its older baseline — with the pulse X section
        # unreadable the check published silent: true for
        # a silence a recorded landing already ended, and
        # the playbook would probe it. While the end
        # stands deferred the check publishes silent: null
        # and keeps the end carried for reconciliation.
        self.seed_and_open()
        sid = "2026-12-13T23:59:59Z"
        published = json.loads(self.work.read_text())
        published["ended_recovery"] = {sid: "2026-12-14T20:00:00Z"}
        self.work.write_text(json.dumps(published))
        self.pulse(pulse_with(posts=3, day="2026-12-13"))
        code, out, _ = self.run_tool("2026-12-14T15:30:00Z")
        self.assertEqual(code, 0, out)
        self.assertIsNone(out["silent"],
                          "a deferred end withholds probe eligibility")
        self.assertEqual(out["silence_id"], sid,
                         "the standing silence is still named")
        self.assertEqual(out["issue"], 4242,
                         "the issue its close is owed to is kept")
        self.assertFalse(out["probe_missing"],
                         "no probe is owed, so none is missing")
        entry = self.alarms()["silences"][sid]
        self.assertEqual(entry["state"], "alarmed",
                         "the issue is not closed against a future end")
        self.assertNotIn("ended_at", entry)
        self.assertEqual([c for c in self.gh_calls() if "close-issue" in c], [])
        published = json.loads(self.work.read_text())
        self.assertEqual(published["ended_recovery"],
                         {sid: "2026-12-14T20:00:00Z"},
                         "the future end stays carried, not dropped")

    def test_the_playbook_and_the_mind_line_are_in_place(self):
        playbook = (REPO / "brain" / "playbooks" / "x-silent.md").read_text()
        self.assertIn("one probe per silence", playbook)
        for answer in ("landed", "paused", "402", "refused", "error", "nothing_staged"):
            self.assertIn(answer, playbook)
        self.assertIn('"answer": "reserved"', playbook, "the probe is reserved before the attempt")
        self.assertIn("sent <id>", playbook, "a landed probe closes its queue entry")
        self.assertIn("refused <id>", playbook, "a failed probe records its refusal on the entry")
        self.assertIn('"commented": true', playbook, "the comment is tracked separately")
        self.assertIn("35 minutes", playbook, "a stale silence file proves nothing")
        self.assertIn("If `issue` is null, I do not probe yet", playbook)
        self.assertIn("needs-rewrite", playbook, "a refused or unproven draft is never resent unchanged")
        self.assertIn('"queue_id"', playbook, "the reservation names the queue entry it may have sent")
        self.assertIn("exclusively", playbook, "one wake claims the silence, the rest stand down")
        self.assertIn("stored on the answer line", playbook, "the comment retry keeps its issue")
        self.assertIn("within two hours", playbook, "the probe is due inside two hours")
        self.assertIn("mkdir -p work/x-probe-claims", playbook,
                      "the claim directory is created before the exclusive claim")
        self.assertIn("reclaims it", playbook,
                      "a stale recovery claim is a lease a later wake reclaims")
        self.assertIn("only while the answer line is still missing", playbook,
                      "recovery re-checks for an answer before acting")
        self.assertIn("whatever `work/x-silence.json` now says", playbook,
                      "owed comments and recoveries dispatch after the silence ends")
        self.assertIn("before the inbox pass selects a staged draft", playbook,
                      "a reserved draft is never re-selected while its reservation is unfinished")
        self.assertIn("does not stop comment-only work", playbook,
                      "an answered probe's existing claim never blocks its owed comment")
        self.assertIn("comment lease", playbook,
                      "comment-only retries run past the probe claim under their own lease")
        self.assertIn("fcntl.flock", playbook,
                      "a stale lease is reclaimed only inside a serialized lock")
        self.assertIn("withholds an entry whose reservation is unfinished", playbook,
                      "post-queue next itself keeps reserved drafts unselected")
        mind = (REPO / "brain" / "agents" / "mind.md").read_text()
        self.assertIn("`work/x-probes.jsonl` first, whatever `x-silence.json` says: an answer with "
                      "no `commented` line owes a comment; a reservation with no answer is "
                      "interrupted. Follow `x-silent` for either: comment/recovery only, "
                      "never a new probe for it, recovering before the inbox picks one, never "
                      "retaking a reserved one; owed work blocks no new silence: `silent: true`, "
                      "no answer for its `silence_id` still gets its one probe now (woken in "
                      "the hour). Silence open: no X retry, nothing else.", mind)

    def test_the_job_and_playbook_are_named_with_their_siblings(self):
        architecture = (REPO / "docs" / "architecture.md").read_text()
        self.assertIn("`x-silence`", architecture)
        self.assertIn("`x-silent`", architecture)

    def test_usage_exits_1(self):
        code, _, stderr = self.run_tool("2026-12-14T01:00:00Z", "bogus")
        self.assertEqual(code, 1)
        self.assertIn("usage", stderr)


if __name__ == "__main__":
    unittest.main()
