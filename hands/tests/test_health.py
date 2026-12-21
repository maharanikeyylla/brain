"""bin/health: the pinned check that notices Teeny's model is not answering
(the 2026-11-11 outage: a revoked provider key, seven hours of failed turns
and judge holds, and nobody told). It asks the model through the core every
run (again, up to three attempts, after a failure that may pass); two
failed checks in a row raise one alarm, as a `health` stimulus and one issue
on tiny-terminal/brain, and the first answer after that closes both. Against a fake core, a fake GitHub and a pinned clock."""

import hashlib
import json
import os

# The cron readers go through bin/lib/cron_store.py; these tests build the old storage.db as their fixture.
os.environ.setdefault("TEENY_CRON_BACKEND", "sqlite")
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
sys.path.insert(0, str(HERE.parent / "lib"))
sys.path.insert(0, str(REPO / "bin" / "lib"))

from guard.support import FakeCore, error, result  # noqa: E402
from x.support import FakeX  # noqa: E402
from teeny_hands import hand, stimuli  # noqa: E402
from teeny_hands.guard import holds  # noqa: E402
import health  # noqa: E402

T0 = 1_794_398_400.0  # 2026-11-11T12:00:00Z
QUARTER = 900
TOKEN = "ghp_FAKEtokenFAKEtokenFAKEtoken0000"
DEAD = {"jsonrpc": "2.0", "id": 1, "error": {"message": "local-openai returned HTTP 401 (invalid_api_key)"}}
ALIVE = result({"response": "ok"})
# What the core said, live, when Surplus dropped the model's stream (2026-11-14).
CUT = error("model error: local-openai returned: provider stream ended before a completion signal")
ISSUES = "/repos/tiny-terminal/brain/issues"


class HealthTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "secrets").mkdir()
        (self.root / "state").mkdir()
        self._env = dict(os.environ)
        for key in ("DRY_RUN", "OPENHUMAN_CORE_URL", "OPENHUMAN_CORE_TOKEN", "TEENY_STORAGE", "OPENHUMAN_WORKSPACE"):
            os.environ.pop(key, None)
        os.environ["TEENY_ROOT"] = str(self.root)
        self.at(0)
        self.core = FakeCore(ALIVE)
        self.addCleanup(self.core.close)
        (self.root / "state" / "core.url").write_text(self.core.url + "\n")
        (self.root / "secrets" / "core.token").write_text("tok\n")
        self.gh = FakeX()
        self.addCleanup(self.gh.close)
        # Settlement reconciles a checkpointed create
        # against the repository listing before sending
        # it: by default no notice stands there yet.
        self.gh.route("GET", ISSUES, [])
        self.gh.route("POST", ISSUES, {"number": 41, "html_url": "https://github.com/tiny-terminal/brain/issues/41"}, status=201)
        self.gh.route("POST", f"{ISSUES}/41/comments", {"id": 5, "html_url": "c"}, status=201)
        self.gh.route("PATCH", f"{ISSUES}/41", {"number": 41, "state": "closed", "html_url": "u"})
        # The recovery close re-reads the issue's
        # identity before its comment and its
        # PATCH, and confirms the close after:
        # by default issue 41 stands open under
        # the active alarm's own title and reads
        # closed once the PATCH lands, as GitHub
        # would answer. A test proving a retitle
        # or a failed read routes its own answer
        # over this one.
        def issue41(title, closed, number=41):
            return {"number": number, "state": "closed" if closed else "open",
                    "title": title,
                    "closed_at": "2026-11-11T12:15:00Z" if closed else None,
                    "html_url": f"https://github.com/tiny-terminal/brain/issues/{number}",
                    "user": {"login": "tiny-terminal"}}

        def patched(path):
            # Only a PATCH the fake answered as a
            # closed issue closes anything: a PATCH
            # answered with an error leaves the
            # issue standing open, exactly as
            # GitHub would. Route match counts say
            # which answers were actually served.
            return any(route.method == "PATCH" and route.path == path
                       and route.status < 300 and isinstance(route.body, dict)
                       and route.body.get("state") == "closed"
                       and route.times[0] > 0
                       for route in self.gh.routes)

        def state_records():
            records = []
            try:
                state = json.loads((self.root / "state" / "health.json").read_text())
            except Exception:
                state = {}
            records += [state.get("alarm"), state.get("cron_alarm"), state.get("act_alarm")]
            for key in ("pending_recovery", "cron_pending_recovery", "act_recovery"):
                records += state.get(key) or []
            try:
                sidecar = json.loads((self.root / "state" / "health-pending.json").read_text())
            except Exception:
                sidecar = {}
            for key in ("model", "cron"):
                records += sidecar.get(key) or []
            return [record for record in records if isinstance(record, dict)]

        def record_title(number=41):
            for record in state_records():
                if record.get("issue") == number:
                    notice = record.get("notice") or {}
                    return record.get("verified_issue_title") or notice.get("title")
            return None

        def noticed_titles():
            # A record whose number is not bound yet
            # (a rollback notice the ledger adopted)
            # still names its issue by the title it
            # filed under.
            titles = set()
            for record in state_records():
                notice = record.get("notice") or {}
                if isinstance(notice.get("title"), str):
                    titles.add(notice["title"])
                if isinstance(record.get("verified_issue_title"), str):
                    titles.add(record["verified_issue_title"])
            return titles

        def posted_title(number):
            # The create that answered this number
            # carries its title: replay the fake's
            # own matching over the POSTs it served
            # to learn which number each one got.
            for seen_req in self.gh.seen:
                if seen_req.method != "POST" or not seen_req.path.endswith("/issues"):
                    continue
                for route in self.gh.routes:
                    if route.method == "POST" and route.path == seen_req.path \
                            and (route.when is None or route.when(seen_req)):
                        if isinstance(route.body, dict) and route.body.get("number") == number:
                            try:
                                posted = seen_req.json()
                            except Exception:
                                return None
                            if isinstance(posted, dict) and isinstance(posted.get("title"), str):
                                return posted["title"]
                        break
            return None

        def title_when(title, path, closed):
            number = int(path.rsplit("/", 1)[1])

            def when(seen):
                if patched(path) != closed:
                    return False
                bound = record_title(number) or posted_title(number)
                if bound is not None:
                    return bound == title
                if title in noticed_titles():
                    return True
                # A direct _close_issue test keeps its
                # alarm out of the state file: the
                # title its own GET route stands
                # under is the issue's title then.
                # Only routes the test itself added
                # (newer than this setup's) count.
                added = self.gh.routes[:len(self.gh.routes) - self._setup_route_count]
                for route in added:
                    if route.method == "GET" and route.path == path \
                            and isinstance(route.body, dict) and route.body.get("title"):
                        return route.body["title"] == title
                # An adoption test stands its filing in
                # the listing instead: the listed
                # issue's title is the issue's title.
                for route in added:
                    if route.method == "GET" and isinstance(route.body, list):
                        for row in route.body:
                            if isinstance(row, dict) and row.get("number") == number \
                                    and isinstance(row.get("title"), str):
                                return row["title"] == title
                # A notice filed this run carries its
                # title in the POST that created it.
                for seen_req in self.gh.seen:
                    if seen_req.method == "POST" and seen_req.path.endswith("/issues"):
                        try:
                            posted = seen_req.json()
                        except Exception:
                            continue
                        if isinstance(posted, dict) and isinstance(posted.get("title"), str):
                            return posted["title"] == title
                return False
            return when

        candidates = []
        import datetime as _dt
        for offset in range(-16, 9):
            candidates.append(f"Teeny's model is not answering (since {health._when(T0 + offset * QUARTER)})")
            candidates.append(f"Teeny's cron jobs stopped running (since {health._when(T0 + offset * QUARTER)})")
            iso = _dt.datetime.fromtimestamp(T0 + offset * QUARTER, _dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            candidates.append(f"Teeny's cron jobs stopped running (since {iso})")
            candidates.append(f"Teeny's model is not answering (since {iso})")
        iso = _dt.datetime.fromtimestamp(T0 - 4500, _dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        candidates.append(f"Teeny's cron jobs stopped running (since {iso})")
        for extra in (600, -600, 300, -300):
            candidates.append(f"Teeny's model is not answering (since {health._when(T0 + extra)})")
            candidates.append(f"Teeny's cron jobs stopped running (since {health._when(T0 + extra)})")
        for extra in range(-4500, 4501, 300):
            candidates.append(f"Teeny's playbook drafts fail on the model provider (since {health._when(T0 + extra)})")
            candidates.append(f"Teeny's memory has no embeddings (since {health._when(T0 + extra)})")
        candidates += [
            "Teeny's cron jobs stopped running (since 2026-11-11T11:30:00Z)",
            "Teeny's cron jobs stopped running (since 2026-11-11T11:45:00Z)",
            "Teeny's cron jobs stopped running (since 2026-11-11T14:00:00Z)",
            "Teeny's cron jobs stopped running (since 2026-11-12 09:00 UTC)",
            "Teeny's cron jobs stopped running (since x)",
            "Teeny's cron jobs stopped running",
            "Teeny's model is not answering (since 2026-11-12 09:00 UTC)",
            "Teeny's model is not answering (since x)",
            "Teeny's model is not answering",
            "Teeny's model stopped answering",
            "Teeny's playbook studio has failed 3 runs in a row",
            "Teeny's playbook drafts fail on the model provider (since 2026-11-11 12:00 UTC)",
            "Teeny's memory has no embeddings (since 2026-11-11 12:00 UTC)",
        ]
        for book in ("self-improve", "moltbook-daily", "moltbook-general"):
            for runs in (2, 3, 4, 5):
                for off in (-60 - 2 * 86400, -60 - 86400, -60, -2 * 86400, -86400, 0):
                    candidates.append(
                        f"Teeny's playbook {book} has failed {runs} runs in a row (since {health._when(T0 + off)})")
        for issues in (ISSUES, "/repos/tiny-terminal/other/issues"):
            for number in (41, 42, 43, 44, 45):
                path = f"{issues}/{number}"
                self.gh.route("GET", path, issue41(
                    f"Teeny's model is not answering (since {health._when(T0)})", False, number))
                self.gh.route("GET", path, issue41(
                    f"Teeny's model is not answering (since {health._when(T0)})", True, number),
                    when=lambda seen, p=path: patched(p))
                for title in candidates:
                    self.gh.route("GET", path, issue41(title, False, number),
                                  when=title_when(title, path, False))
                    self.gh.route("GET", path, issue41(title, True, number),
                                  when=title_when(title, path, True))
                    self.gh.route("PATCH", path, issue41(title, True, number),
                                  when=title_when(title, path, False))
        self._setup_route_count = len(self.gh.routes)
        # Adoption reads the issue's reopen history
        # and its comment progress before settling:
        # by default neither stands yet.
        self.gh.route("GET", f"{ISSUES}/41/events", [])
        self.gh.route("GET", f"{ISSUES}/41/comments", [])
        # The judge on, as in production: a judged alarm would be held
        # exactly when it is needed.
        self.configure()
        # The probe waits between its attempts; the fake core needs none.
        self.slept: list[float] = []
        sleep = mock.patch.object(health, "_sleep", self.slept.append, create=True)
        sleep.start()
        self.addCleanup(sleep.stop)
        # The cron roster the identity checks fold
        # over: by default only the job these
        # fixtures name; a test proving a folded
        # roster job patches its own roster in.
        roster = mock.patch.object(health, "_cron_job_roster", lambda: {"job-a"})
        roster.start()
        self.addCleanup(roster.stop)

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self._env)
        hand._ENV_CACHE = None
        self.tmp.cleanup()

    def configure(self, **overrides):
        values = {"GITHUB_TOKEN": TOKEN, "GITHUB_API_BASE": self.gh.base, "DRY_RUN": "0", "SAFETY_JUDGE": "1"}
        values.update(overrides)
        text = "".join(f"{k}={v}\n" for k, v in values.items() if v is not None)
        (self.root / "secrets" / "teeny.env").write_text(text)
        hand._ENV_CACHE = None

    def at(self, offset: float) -> None:
        os.environ["TEENY_NOW"] = str(T0 + offset)

    def model(self, reply) -> None:
        self.core.replies = [reply]

    def state(self) -> dict:
        return json.loads((self.root / "state" / "health.json").read_text())

    def inbox(self) -> list[dict]:
        return stimuli.recent()["stimuli"][::-1]

    def outage(self, checks: int = 2, reply=DEAD) -> list[dict]:
        """`checks` failed checks a quarter of an hour apart, from T0."""
        self.model(reply)
        outs = []
        for n in range(checks):
            self.at(n * QUARTER)
            outs.append(health.check())
        return outs

    # --- the probe ------------------------------------------------------------------------

    def test_a_healthy_check_asks_the_model_once_and_says_nothing(self):
        out = health.check()
        self.assertEqual((out["ok"], out["healthy"], out["failures"], out["alarm"]), (True, True, 0, None))
        self.assertEqual(len(self.core.calls), 1)
        call = self.core.calls[0]
        self.assertEqual(call["method"], "openhuman.inference_agent_chat_simple")
        self.assertLess(len(call["params"]["message"]), 200)
        self.assertEqual(self.state()["last_ok_at"], T0)
        self.assertEqual(self.inbox(), [])
        self.assertEqual(self.gh.seen, [])

    def sidecar(self, payload) -> None:
        (self.root / "state" / "health-pending.json").write_text(json.dumps(payload))

    def _rollback_record(self, op="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"):
        # A notice this version checkpointed before
        # stopping around its send, restored after the
        # older checker saw the lane healthy: recovery
        # evidence (`last_ok_at` past the opening) but
        # no proof anyone filed the notice.
        notice = {"repo": "tiny-terminal/brain", "op": op,
                  "title": "Teeny's model stopped answering",
                  "body": "the model did not answer."}
        self.sidecar({"model": [{"ref": f"outage:{T0}", "opened_at": T0,
                                 "first_failed_at": T0, "failures": 2,
                                 "last_error": "HTTP 401", "issue": None,
                                 "issue_error": "not sent yet: the notice is checkpointed"
                                                " and its create is owed",
                                 "notice": notice}],
                      "cron": []})
        (self.root / "state" / "health.json").write_text(json.dumps(
            {"failures": 0, "first_failed_at": None, "last_ok_at": T0 + 900,
             "last_error": None, "alarm": None, "pending_recovery": [],
             "cron_pending_recovery": []}))
        return notice

    def test_a_rollback_notice_whose_create_landed_is_adopted_and_closed(self):
        # The checkpointed POST landed before the stop:
        # recovery reconciles the saved operation,
        # adopts its issue and closes it — retiring the
        # notice on recovery evidence alone would leave
        # the landed issue open for a recovered lane.
        from teeny_hands.gh import actions
        notice = self._rollback_record()
        actions._record_intent(notice["repo"], False, notice["title"], notice["op"])
        actions._record("open-issue", notice["repo"], False, 41,
                        title=notice["title"], op=notice["op"])
        self.at(1800)
        out = health.check()
        self.assertEqual(out["alarm"], "cleared")
        self.assertEqual(self.state()["pending_recovery"], [])
        self.assertEqual(len(self.gh.requests("PATCH", f"{ISSUES}/41")), 1)
        self.assertEqual(self.gh.requests("POST", ISSUES), [])
        kinds = [(row["kind"], row["ref"]) for row in self.inbox()]
        self.assertIn(("alarm", f"outage:{T0}"), kinds)
        self.assertLess(kinds.index(("alarm", f"outage:{T0}")),
                        kinds.index(("recovered", f"outage:{T0}")))

    def test_a_rollback_notice_proven_unsent_retires_with_its_alarm_told(self):
        # No ledger record of the operation: the
        # read-only reconciliation proves the create
        # never landed, so the notice retires — and the
        # initial alarm stimulus, checkpointed but never
        # told, is published before the recovery one.
        self._rollback_record()
        self.at(1800)
        out = health.check()
        self.assertEqual(out["alarm"], "cleared")
        self.assertEqual(self.state()["pending_recovery"], [])
        self.assertEqual(self.gh.requests("POST", ISSUES), [])
        kinds = [(row["kind"], row["ref"]) for row in self.inbox()]
        self.assertIn(("alarm", f"outage:{T0}"), kinds)
        self.assertLess(kinds.index(("alarm", f"outage:{T0}")),
                        kinds.index(("recovered", f"outage:{T0}")))

    def test_a_rollback_notice_still_uncertain_stays_pending(self):
        # A sending marker stands and the listing finds
        # no issue: the POST may have landed, so the
        # record stays pending instead of retiring on
        # recovery evidence.
        from teeny_hands.gh import actions
        notice = self._rollback_record()
        intent = actions._record_intent(notice["repo"], False, notice["title"], notice["op"])
        claim, _ = actions._claim_create_send(notice["repo"], False, notice["title"],
                                              notice["op"], intent_rowid=intent)
        self.assertEqual(claim, "send")
        self.gh.route("GET", ISSUES, [])
        self.at(1800)
        out = health.check()
        self.assertEqual(out["alarm"], "clear_pending")
        self.assertEqual(len(self.state()["pending_recovery"]), 1)
        self.assertEqual(self.gh.requests("POST", ISSUES), [])

    def test_a_primary_pending_copy_and_slot_issue_merge_into_one_owner(self):
        # Sidecar failure published the live record in
        # the primary pending list; the older checker
        # filed its issue in the slot for the same
        # incident. The merge adopts that issue into
        # the pending copy: one owner, no second filing.
        (self.root / "state" / "health.json").write_text(json.dumps({
            "failures": 0, "first_failed_at": None, "last_ok_at": T0 + 900,
            "last_error": None,
            "alarm": {"ref": f"outage:{T0}", "opened_at": T0, "issue": 41},
            "pending_recovery": [{"ref": f"outage:{T0}", "opened_at": T0,
                                  "first_failed_at": T0, "issue": None,
                                  "recovered_at": T0 + 900,
                                  "issue_error": "not sent yet: owed",
                                  "notice": {"repo": "tiny-terminal/brain",
                                             "op": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
                                             "title": "Teeny's model stopped answering",
                                             "body": "down."}}],
            "cron_pending_recovery": []}))
        state = health.load()
        self.assertIsNone(state["alarm"])
        self.assertEqual(state["pending_recovery"][0]["issue"], 41)
        # The slot record carried no repository
        # evidence, so the adoption is provisional
        # until the issue verifies in the notice's
        # repository as this incident's notice.
        self.assertTrue(state["pending_recovery"][0]["issue_repo_unverified"])
        self.gh.route("GET", f"{ISSUES}/41",
                      {"number": 41, "state": "open", "title": "Teeny's model stopped answering",
                       "user": {"login": "tiny-terminal"}, "html_url": "u41"})
        self.at(1800)
        out = health.check()
        self.assertEqual(out["alarm"], "cleared")
        self.assertEqual(self.gh.requests("POST", ISSUES), [])
        self.assertEqual(len(self.gh.requests("PATCH", f"{ISSUES}/41")), 1)

    def test_a_notice_stays_pending_when_the_ledger_cannot_be_read(self):
        # open_not_sent with ledger_unavailable proves
        # nothing about the checkpointed create: the
        # record stays pending instead of retiring, so
        # a create that landed before its number was
        # saved keeps its recovery owner.
        notice = {"repo": "tiny-terminal/brain", "op": "cccccccccccccccccccccccccccccccc",
                  "title": "Teeny's model stopped answering", "body": "down."}
        alarm = {"ref": f"outage:{int(T0)}", "opened_at": T0, "first_failed_at": T0,
                 "failures": 2, "last_error": "HTTP 401", "issue": None,
                 "recovered_at": T0 + 900, "recovered_by": True,
                 "issue_error": "not sent yet: the notice is checkpointed and its create is owed",
                 "notice": notice}
        state = {"failures": 0, "first_failed_at": None, "last_error": None}
        with mock.patch.object(health.gh, "open_issue",
                               return_value={"open_not_sent": True, "ledger_unavailable": True}):
            self.assertFalse(health._settle_model_record(state, alarm, T0 + 1800, 0, {}))
        self.assertEqual(alarm["pending"], "notice")
        self.assertNotIn("superseded_by_rollback", alarm)

    def test_an_owed_alarm_published_after_recovery_reads_as_history(self):
        # The raise was checkpointed but never told;
        # published at recovery it describes the
        # incident in past tense, ending the duration
        # at the recovery moment (an upper bound when
        # recovered_by marks it), never as a model
        # that still cannot answer.
        alarm = {"ref": f"outage:{int(T0)}", "opened_at": T0, "first_failed_at": T0,
                 "failures": 2, "last_error": "HTTP 401", "issue": None,
                 "recovered_at": T0 + 900, "recovered_by": True}
        state = {"failures": 0, "first_failed_at": None, "last_error": None}
        health._alarm_stimulus(state, alarm, T0 + 1800, 0, {})
        (row,) = [r for r in self.inbox() if r["kind"] == "alarm"]
        self.assertIn("did not answer for at most 15 minutes", row["text"])
        self.assertIn("recovered by", row["text"])
        self.assertNotIn("has not answered", row["text"])
        self.assertNotIn("until the model answers", row["text"])

    def test_a_cron_handoff_merges_across_refs_on_continuity(self):
        # The older checker's cron ref differs from the
        # pending record's, but the jobs overlap and
        # no recovery stands between them: one owner,
        # the slot's issue adopted (provisionally, the
        # slot record carrying no repository evidence).
        (self.root / "state" / "health.json").write_text(json.dumps({
            "failures": 0, "first_failed_at": None, "last_ok_at": None, "last_error": None,
            "alarm": None, "pending_recovery": [],
            "cron_alarm": {"ref": f"cron:{int(T0 + 600)}", "opened_at": T0 + 600,
                           "issue": 41, "stale_jobs": ["job-a"]},
            "cron_pending_recovery": [{"ref": f"cron:{int(T0)}", "opened_at": T0,
                                       "issue": None, "stale_jobs": ["job-a"],
                                       "issue_error": "not sent yet: owed",
                                       "notice": {"repo": "tiny-terminal/brain",
                                                  "op": "dddddddddddddddddddddddddddddddd",
                                                  "title": "Teeny's cron jobs stopped running",
                                                  "body": "stuck."}}]}))
        state = health.load()
        self.assertEqual(state["cron_pending_recovery"], [])
        self.assertEqual(state["cron_alarm"]["issue"], 41)
        self.assertTrue(state["cron_alarm"]["issue_repo_unverified"])

    def test_an_unverified_adopted_issue_is_never_closed(self):
        # Issue 41 in the notice's repository is a
        # different incident's issue (the adopted
        # number came from a record with no repository
        # evidence, filed while the setting pointed
        # elsewhere): settlement drops the adoption,
        # files its own notice and closes that,
        # instead of closing the stranger's issue.
        self.gh.route("GET", f"{ISSUES}/41",
                      {"number": 41, "state": "open", "title": "an unrelated ask",
                       "user": {"login": "tiny-terminal"}, "html_url": "u41"})
        # The replacement notice is a different issue
        # from the provisional #41, so the close must
        # land on the replacement's own number.
        self.gh.route("POST", ISSUES, {"number": 42, "html_url": "u42"}, status=201)
        self.gh.route("POST", f"{ISSUES}/42/comments", {"id": 6, "html_url": "c42"}, status=201)
        self.gh.route("PATCH", f"{ISSUES}/42", {"number": 42, "state": "closed", "html_url": "u42"})
        alarm = {"ref": f"cron:{int(T0)}", "opened_at": T0, "issue": 41,
                 "issue_repo_unverified": True, "stale_jobs": ["job-a"],
                 "alarm_noted": True, "recovered_at": T0 + 900,
                 "notice": {"repo": "tiny-terminal/brain",
                            "op": "eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee",
                            "title": "Teeny's cron jobs stopped running (since x)",
                            "body": "stuck."}}
        self.assertTrue(health._settle_cron_record(alarm, T0 + 1800, still_stale=[]))
        self.assertEqual(len(self.gh.requests("POST", ISSUES)), 1)
        self.assertEqual(len(self.gh.requests("POST", f"{ISSUES}/42/comments")), 1)
        self.assertEqual(len(self.gh.requests("PATCH", f"{ISSUES}/42")), 1)
        self.assertEqual(len(self.gh.requests("PATCH", f"{ISSUES}/41")), 0)
        self.assertEqual(len(self.gh.requests("POST", f"{ISSUES}/41/comments")), 0)
        self.assertEqual(alarm["issue"], 42)
        self.assertNotIn("issue_repo_unverified", alarm)
        self.assertEqual(health._alarm_repo(alarm), "tiny-terminal/brain")

    def test_a_lane_titled_adopted_issue_stays_unverified(self):
        # The adopted number's issue carries the lane's
        # title shape but another incident's moment: a
        # lane prefix binds nothing, so the record
        # stays pending — nothing comments on, closes
        # or replaces it on a guess.
        self.gh.route("GET", f"{ISSUES}/41",
                      {"number": 41, "state": "open",
                       "title": "Teeny's cron jobs stopped running (since 2026-11-12 09:00 UTC)",
                       "user": {"login": "tiny-terminal"}, "html_url": "u41"})
        alarm = {"ref": f"cron:{int(T0)}", "opened_at": T0, "issue": 41,
                 "issue_repo_unverified": True, "stale_jobs": ["job-a"],
                 "alarm_noted": True, "recovered_at": T0 + 900,
                 "notice": {"repo": "tiny-terminal/brain",
                            "op": "eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee",
                            "title": "Teeny's cron jobs stopped running (since x)",
                            "body": "stuck."}}
        self.assertFalse(health._settle_cron_record(alarm, T0 + 1800, still_stale=[]))
        self.assertTrue(alarm["issue_repo_unverified"])
        self.assertEqual(alarm["pending"], "notice")
        self.assertEqual(len(self.gh.requests("POST", ISSUES)), 0)
        self.assertEqual(len(self.gh.requests("PATCH", f"{ISSUES}/41")), 0)
        self.assertEqual(len(self.gh.requests("POST", f"{ISSUES}/41/comments")), 0)

    def test_an_adopted_issue_bound_by_its_create_marker_is_closed(self):
        # No stored notice survives, but the issue body
        # carries this incident's create marker: that
        # binds it, and recovery closes it.
        ref = f"cron:{int(T0)}"
        op = hashlib.sha256(ref.encode()).hexdigest()[:32]
        self.gh.route("GET", f"{ISSUES}/41",
                      {"number": 41, "state": "open",
                       "title": "Teeny's cron jobs stopped running (since 2026-11-12 09:00 UTC)",
                       "body": f"stuck.\n\n<!-- oa-op:{op} -->",
                       "user": {"login": "tiny-terminal"}, "html_url": "u41"})
        alarm = {"ref": ref, "opened_at": T0, "issue": 41,
                 "issue_repo_unverified": True, "stale_jobs": ["job-a"],
                 "alarm_noted": True, "recovered_at": T0 + 900}
        self.assertTrue(health._settle_cron_record(alarm, T0 + 1800, still_stale=[]))
        self.assertNotIn("issue_repo_unverified", alarm)
        # The marker-bound verification also binds
        # the close retry's exact title, so a failed
        # first close retries against the filing's
        # own words instead of a title rebuilt from
        # `opened_at`.
        self.assertEqual(alarm["verified_issue_title"],
                         "Teeny's cron jobs stopped running (since 2026-11-12 09:00 UTC)")
        self.assertEqual(len(self.gh.requests("PATCH", f"{ISSUES}/41")), 1)

    def test_an_unverified_issue_is_not_announced_as_opened(self):
        # A provisionally adopted number is not a
        # confirmed issue: the stimulus says it could
        # not be verified yet and carries no number.
        alarm = {"ref": f"outage:{int(T0)}", "opened_at": T0, "first_failed_at": T0,
                 "failures": 2, "last_error": "HTTP 401", "issue": 41,
                 "issue_repo_unverified": True, "recovered_at": T0 + 900}
        state = {"failures": 0, "first_failed_at": None, "last_error": None}
        health._alarm_stimulus(state, alarm, T0 + 1800, 0, {})
        (row,) = [r for r in self.inbox() if r["kind"] == "alarm"]
        self.assertIn("could not be verified", row["text"])
        self.assertNotIn("#41", row["text"])
        self.assertNotIn("opened tiny-terminal/brain#41", row["text"])
        self.assertIsNone(health._confirmed_issue(alarm))

    def test_the_first_healthy_check_reads_as_history_too(self):
        # recovered_at == now (the first healthy check
        # publishes the owed alarm): still history.
        alarm = {"ref": f"outage:{int(T0)}", "opened_at": T0, "first_failed_at": T0,
                 "failures": 2, "last_error": "HTTP 401", "issue": None,
                 "recovered_at": T0 + 900}
        state = {"failures": 0, "first_failed_at": None, "last_error": None}
        health._alarm_stimulus(state, alarm, T0 + 900, 0, {})
        (row,) = [r for r in self.inbox() if r["kind"] == "alarm"]
        self.assertIn("did not answer", row["text"])
        self.assertNotIn("has not answered", row["text"])

    def test_a_close_retry_stops_when_the_issue_was_reopened(self):
        # The recovery close's answer was lost; an
        # operator reopened the issue afterwards. The
        # retry reads the reopen events first and
        # stops: no second close overrides the
        # operator.
        self.gh.route("GET", f"{ISSUES}/41",
                      {"number": 41, "state": "open",
                       "title": f"Teeny's model is not answering (since {health._when(T0)})",
                       "updated_at": "2026-11-11T12:10:00Z",
                       "user": {"login": "tiny-terminal"}, "html_url": "u41"})
        self.gh.route("GET", f"{ISSUES}/41/events",
                      [{"event": "closed", "created_at": "2026-11-11T12:02:00Z",
                        "actor": {"login": "tiny-terminal"}},
                       {"event": "reopened", "created_at": "2026-11-11T12:10:00Z"}])
        alarm = {"ref": f"outage:{int(T0)}", "issue": 41, "repo": "tiny-terminal/brain",
                 "recovery_commented": True, "close_attempted_at": T0}
        got = health._close_issue(alarm, "closing")
        self.assertTrue(got.get("reopened"))
        self.assertTrue(alarm["close_superseded_by_reopen"])
        self.assertEqual(len(self.gh.requests("PATCH", f"{ISSUES}/41")), 0)

    def test_a_close_retry_ignores_a_later_edit_without_a_reopen(self):
        # The recovery close's PATCH was rejected and
        # someone later edited the still-open issue:
        # `updated_at` moved, but no reopen event
        # stands, so the retry still owes its PATCH
        # instead of retiring the close as superseded.
        self.gh.route("GET", f"{ISSUES}/41",
                      {"number": 41, "state": "open",
                       "title": f"Teeny's model is not answering (since {health._when(T0)})",
                       "updated_at": "2026-11-11T12:40:00Z",
                       "user": {"login": "tiny-terminal"}, "html_url": "u41"})
        self.gh.route("GET", f"{ISSUES}/41/events", [])
        alarm = {"ref": f"outage:{int(T0)}", "issue": 41, "repo": "tiny-terminal/brain",
                 "recovery_commented": True, "close_attempted_at": T0}
        self.assertEqual(health._close_issue(alarm, "closing"), {})
        self.assertNotIn("close_superseded_by_reopen", alarm)
        self.assertEqual(len(self.gh.requests("PATCH", f"{ISSUES}/41")), 1)

    def test_a_close_retry_rejects_a_same_family_title_from_another_incident(self):
        # The still-open issue carries this lane's
        # title family but another incident's slot:
        # a family match would close another
        # incident's issue by number, so the retry
        # binds to this incident's exact title and
        # leaves the repurposed issue open.
        self.gh.route("GET", f"{ISSUES}/41",
                      {"number": 41, "state": "open",
                       "title": f"Teeny's model is not answering (since {health._when(T0 + 3600)})",
                       "updated_at": "2026-11-11T12:40:00Z",
                       "user": {"login": "tiny-terminal"}, "html_url": "u41"})
        self.gh.route("GET", f"{ISSUES}/41/events", [])
        alarm = {"ref": f"outage:{int(T0)}", "issue": 41, "repo": "tiny-terminal/brain",
                 "recovery_commented": True, "close_attempted_at": T0,
                 "notice": {"repo": "tiny-terminal/brain",
                            "title": f"Teeny's model is not answering (since {health._when(T0)})",
                            "body": "b"}}
        got = health._close_issue(alarm, "closing")
        self.assertFalse(got.get("reopened"))
        self.assertTrue(got.get("retitled"))
        self.assertTrue(alarm["close_superseded_by_retitle"])
        self.assertEqual(len(self.gh.requests("PATCH", f"{ISSUES}/41")), 0)

    def test_a_retitle_before_reconciliation_does_not_become_the_binding(self):
        # GitHub accepted the create, health lost the
        # reply, and an operator retitled the issue
        # before the hand reconciled the saved
        # operation by its marker. The binding is
        # the title this incident published — the
        # stored notice's — so the close retry reads
        # the replacement title as a retitle and
        # leaves the repurposed issue open, instead
        # of authorizing itself against the title
        # the lookup happened to find.
        self.gh.route("GET", f"{ISSUES}/41",
                      {"number": 41, "state": "open", "title": "repurposed by an operator",
                       "updated_at": "2026-11-11T12:40:00Z",
                       "user": {"login": "tiny-terminal"}, "html_url": "u41"})
        self.gh.route("GET", f"{ISSUES}/41/events", [])
        published = f"Teeny's model is not answering (since {health._when(T0)})"
        alarm = {"ref": f"outage:{int(T0)}", "issue": 41, "repo": "tiny-terminal/brain",
                 "notice": {"repo": "tiny-terminal/brain",
                            "op": "eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee",
                            "title": published, "body": "b"}}
        health._bind_verified_issue_title(alarm, published)
        self.assertEqual(alarm["verified_issue_title"], published)
        alarm.update(recovery_commented=True, close_attempted_at=T0)
        got = health._close_issue(alarm, "closing")
        self.assertTrue(got.get("retitled"))
        self.assertEqual(len(self.gh.requests("PATCH", f"{ISSUES}/41")), 0)

    def test_a_legacy_cron_close_without_a_verified_title_waits(self):
        # A cron alarm opened before upgrade carries
        # no stored notice and no verified title.
        # Its filed title names the earliest missed
        # slot, which `opened_at` (the check time)
        # cannot rebuild, so the retry waits as
        # unverified instead of misreading its own
        # filing as a retitle and retiring the close.
        self.gh.route("GET", f"{ISSUES}/41",
                      {"number": 41, "state": "open",
                       "title": "Teeny's cron jobs stopped running (since 2026-11-12 09:00 UTC)",
                       "updated_at": "2026-11-11T12:40:00Z",
                       "user": {"login": "tiny-terminal"}, "html_url": "u41"})
        alarm = {"ref": f"cron:{int(T0)}", "opened_at": T0 + 3600, "issue": 41,
                 "repo": "tiny-terminal/brain", "recovery_commented": True,
                 "close_attempted_at": T0 + 3600}
        got = health._close_issue(alarm, "closing")
        self.assertIn("identity could not be verified", got.get("issue_error", ""))
        self.assertNotIn("close_superseded_by_retitle", alarm)
        self.assertEqual(len(self.gh.requests("PATCH", f"{ISSUES}/41")), 0)

    def test_a_close_retry_binds_to_the_verified_title(self):
        # An adopted rollback filing carries its own
        # slot's title, bound verbatim when its
        # number was adopted: the retry matches that
        # verified title exactly and still closes,
        # where the stored notice's different title
        # alone would have ended the obligation.
        adopted = f"Teeny's model is not answering (since {health._when(T0 + 600)})"
        self.gh.route("GET", f"{ISSUES}/41",
                      {"number": 41, "state": "open", "title": adopted,
                       "updated_at": "2026-11-11T12:40:00Z",
                       "user": {"login": "tiny-terminal"}, "html_url": "u41"})
        self.gh.route("GET", f"{ISSUES}/41/events", [])
        alarm = {"ref": f"outage:{int(T0)}", "issue": 41, "repo": "tiny-terminal/brain",
                 "recovery_commented": True, "close_attempted_at": T0,
                 "verified_issue_title": adopted,
                 "notice": {"repo": "tiny-terminal/brain",
                            "title": f"Teeny's model is not answering (since {health._when(T0)})",
                            "body": "b"}}
        self.assertEqual(health._close_issue(alarm, "closing"), {})
        self.assertNotIn("close_superseded_by_retitle", alarm)
        self.assertEqual(len(self.gh.requests("PATCH", f"{ISSUES}/41")), 1)

    def test_a_close_retry_without_a_bindable_identity_waits(self):
        # No verified title, no stored notice, and no
        # exact title this record can rebuild: the
        # issue's identity cannot be verified, so
        # the retry waits instead of closing by
        # number — and does not retire the close as
        # superseded, since nothing proved a retitle.
        self.gh.route("GET", f"{ISSUES}/41",
                      {"number": 41, "state": "open",
                       "title": "Teeny's playbook studio has failed 3 runs in a row",
                       "updated_at": "2026-11-11T12:40:00Z",
                       "user": {"login": "tiny-terminal"}, "html_url": "u41"})
        alarm = {"ref": f"playbook:studio:{int(T0)}", "issue": 41,
                 "repo": "tiny-terminal/brain",
                 "recovery_commented": True, "close_attempted_at": T0}
        got = health._close_issue(alarm, "closing")
        self.assertIn("identity could not be verified", got.get("issue_error", ""))
        self.assertNotIn("close_superseded_by_retitle", alarm)
        self.assertEqual(len(self.gh.requests("PATCH", f"{ISSUES}/41")), 0)

    def test_a_close_retry_stops_when_the_issue_was_retitled(self):
        # The recovery close never landed and an
        # operator retitled the still-open issue for
        # another incident: no reopen event marks the
        # change, so the retry binds to the alarm's
        # identity instead — the stored notice's exact
        # title — and leaves the repurposed issue open
        # rather than closing it by number.
        self.gh.route("GET", f"{ISSUES}/41",
                      {"number": 41, "state": "open", "title": "a different incident",
                       "updated_at": "2026-11-11T12:40:00Z",
                       "user": {"login": "tiny-terminal"}, "html_url": "u41"})
        self.gh.route("GET", f"{ISSUES}/41/events", [])
        alarm = {"ref": f"outage:{int(T0)}", "issue": 41, "repo": "tiny-terminal/brain",
                 "recovery_commented": True, "close_attempted_at": T0,
                 "notice": {"repo": "tiny-terminal/brain",
                            "title": "Teeny's model is not answering (since x)",
                            "body": "b"}}
        got = health._close_issue(alarm, "closing")
        self.assertFalse(got.get("reopened"))
        self.assertTrue(got.get("retitled"))
        self.assertTrue(alarm["close_superseded_by_retitle"])
        self.assertEqual(len(self.gh.requests("PATCH", f"{ISSUES}/41")), 0)

    def test_a_first_close_stops_when_the_issue_was_repurposed(self):
        # A lost create's number was reconciled after
        # an operator retitled the issue for another
        # incident: no close was ever attempted, so no
        # retry guard stands — the first close binds
        # to the incident's published title all the
        # same and leaves the repurposed issue open
        # instead of commenting on and closing it by
        # number.
        self.gh.route("GET", f"{ISSUES}/41",
                      {"number": 41, "state": "open", "title": "a different incident",
                       "updated_at": "2026-11-11T12:40:00Z",
                       "user": {"login": "tiny-terminal"}, "html_url": "u41"})
        alarm = {"ref": f"outage:{int(T0)}", "issue": 41, "repo": "tiny-terminal/brain",
                 "verified_issue_title": "Teeny's model is not answering (since x)",
                 "notice": {"repo": "tiny-terminal/brain",
                            "title": "Teeny's model is not answering (since x)",
                            "body": "b"}}
        got = health._close_issue(alarm, "closing")
        self.assertFalse(got.get("reopened"))
        self.assertTrue(got.get("retitled"))
        self.assertIn("before its recovery close was sent", got["issue_error"])
        self.assertTrue(alarm["close_superseded_by_retitle"])
        self.assertEqual(len(self.gh.requests("PATCH", f"{ISSUES}/41")), 0)
        self.assertEqual(len(self.gh.requests("POST", f"{ISSUES}/41/comments")), 0)

    def test_a_close_attempt_is_checkpointed_before_dispatch(self):
        # The attempt stamp stands on the record
        # before the PATCH is sent, so a reopen that
        # follows a landed PATCH still reads after
        # the attempt on the next retry. Checkpoint
        # and PATCH are recorded in one sequence:
        # checking the stamp only after the close
        # returns would still pass if the PATCH
        # went out first and the checkpoint ran
        # afterwards.
        order = []
        stamps = []

        def checkpoint():
            order.append("checkpoint")
            stamps.append(alarm.get("close_attempted_at"))

        def record_close(seen):
            order.append("close")
            return True

        self.gh.route("PATCH", f"{ISSUES}/41",
                      {"number": 41, "state": "closed", "html_url": "u"},
                      when=record_close)
        alarm = {"ref": f"outage:{int(T0)}", "issue": 41, "repo": "tiny-terminal/brain",
                 "recovery_commented": True}
        got = health._close_issue(alarm, "closing", checkpoint=checkpoint)
        self.assertEqual(got, {})
        self.assertIn("checkpoint", order)
        self.assertIn("close", order)
        self.assertLess(order.index("checkpoint"), order.index("close"))
        self.assertTrue(stamps and all(isinstance(s, float) for s in stamps))
        self.assertEqual(alarm["close_attempted_at"], stamps[-1])

    def test_a_close_retry_finds_the_lost_close_already_landed(self):
        # The lost close did land: the retry reads
        # this incident's issue closed under its own
        # title and owes nothing more.
        self.gh.route("GET", f"{ISSUES}/41",
                      {"number": 41, "state": "closed",
                       "title": f"Teeny's model is not answering (since {health._when(T0)})",
                       "updated_at": "2026-11-11T12:05:00Z",
                       "user": {"login": "tiny-terminal"}, "html_url": "u41"})
        alarm = {"ref": f"outage:{int(T0)}", "issue": 41, "repo": "tiny-terminal/brain",
                 "recovery_commented": True, "close_attempted_at": T0}
        self.assertEqual(health._close_issue(alarm, "closing"), {})
        self.assertEqual(len(self.gh.requests("PATCH", f"{ISSUES}/41")), 0)

    def test_an_older_checkers_notice_is_adopted_instead_of_a_second_one(self):
        # This record's saved create is owed ("not sent
        # yet"), but the older checker already filed
        # and closed this incident's notice under its
        # own operation: settlement adopts that issue
        # by its exact title instead of opening a
        # second notice.
        title = f"Teeny's model is not answering (since {health._when(T0)})"
        self.gh.route("GET", ISSUES,
                      [{"number": 77, "state": "closed", "title": title,
                        "user": {"login": "tiny-terminal"}, "html_url": "u77",
                        "body": f"- failing since: {health._when(T0)}\n",
                        "created_at": "2026-11-11T12:05:00Z"}])
        self.gh.route("PATCH", f"{ISSUES}/77", {"number": 77, "state": "closed", "title": title, "closed_at": "2026-11-11T12:15:00Z", "html_url": "u77"})
        self.gh.route("GET", f"{ISSUES}/77", {"number": 77, "state": "closed", "title": title, "closed_at": "2026-11-11T12:10:00Z", "user": {"login": "tiny-terminal"}, "html_url": "u77"})
        alarm = {"ref": f"outage:{int(T0)}", "opened_at": T0, "first_failed_at": T0,
                 "failures": 2, "last_error": "HTTP 401", "issue": None,
                 "issue_error": "not sent yet: the notice is checkpointed and its create is owed",
                 "alarm_noted": True, "recovered_at": T0 + 900,
                 "notice": {"repo": "tiny-terminal/brain",
                            "op": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
                            "title": title, "body": "down."}}
        state = {"failures": 0, "first_failed_at": None, "last_error": None}
        self.assertTrue(health._settle_model_record(state, alarm, T0 + 1800, 0, {}))
        self.assertEqual(alarm["issue"], 77)
        self.assertEqual(len(self.gh.requests("POST", ISSUES)), 0)

    def test_a_missing_slot_job_list_keeps_the_handoff_unresolved(self):
        # The standing slot alarm carries no job list:
        # that proves nothing about which incident it
        # is, so the pending record's handoff stays
        # unresolved beside it instead of settling.
        record = {"ref": f"cron:{int(T0)}", "opened_at": T0, "issue": 41,
                  "stale_jobs": ["job-a"], "handoff_unresolved": True,
                  "recovered_at": T0 + 900, "alarm_noted": True}
        state = {"cron_alarm": {"ref": f"cron:{int(T0 + 600)}", "opened_at": T0 + 600},
                 "cron_pending_recovery": [record]}
        records, settled = health._drive_cron_pendings(state, T0 + 1800)
        self.assertEqual(settled, [])
        self.assertEqual(records, [record])
        self.assertTrue(record["handoff_unresolved"])

    def test_a_saved_title_that_only_prefixes_the_fetched_title_binds_nothing(self):
        # The stored notice carries the lane-wide title
        # and the adopted issue's title extends it with
        # another incident's moment: a prefix is not
        # this incident's evidence, so the adoption
        # stays unverified and nothing comments on or
        # closes the other incident's issue.
        self.gh.route("GET", f"{ISSUES}/41",
                      {"number": 41, "state": "open",
                       "title": "Teeny's cron jobs stopped running (since 2026-11-12 09:00 UTC)",
                       "user": {"login": "tiny-terminal"}, "html_url": "u41"})
        alarm = {"ref": f"cron:{int(T0)}", "opened_at": T0, "issue": 41,
                 "issue_repo_unverified": True, "stale_jobs": ["job-a"],
                 "alarm_noted": True, "recovered_at": T0 + 900,
                 "notice": {"repo": "tiny-terminal/brain",
                            "op": "eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee",
                            "title": "Teeny's cron jobs stopped running",
                            "body": "stuck."}}
        self.assertFalse(health._settle_cron_record(alarm, T0 + 1800, still_stale=[]))
        self.assertTrue(alarm["issue_repo_unverified"])
        self.assertEqual(alarm["pending"], "notice")
        self.assertEqual(len(self.gh.requests("POST", ISSUES)), 0)
        self.assertEqual(len(self.gh.requests("PATCH", f"{ISSUES}/41")), 0)
        self.assertEqual(len(self.gh.requests("POST", f"{ISSUES}/41/comments")), 0)

    def test_an_adopted_issue_bound_by_its_exact_title_is_closed(self):
        # The fetched title is the stored notice's
        # title exactly: that binds the adoption, and
        # recovery closes the issue.
        title = f"Teeny's cron jobs stopped running (since {health._when(T0)})"
        self.gh.route("GET", f"{ISSUES}/41",
                      {"number": 41, "state": "open", "title": title,
                       "user": {"login": "tiny-terminal"}, "html_url": "u41"})
        self.gh.route("POST", f"{ISSUES}/41/comments", {"id": 6, "html_url": "c41"}, status=201)
        self.gh.route("PATCH", f"{ISSUES}/41", {"number": 41, "state": "closed", "title": title, "closed_at": "2026-11-11T12:15:00Z", "html_url": "u41"})
        alarm = {"ref": f"cron:{int(T0)}", "opened_at": T0, "issue": 41,
                 "issue_repo_unverified": True, "stale_jobs": ["job-a"],
                 "alarm_noted": True, "recovered_at": T0 + 900,
                 "notice": {"repo": "tiny-terminal/brain",
                            "op": "eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee",
                            "title": title, "body": "stuck."}}
        self.assertTrue(health._settle_cron_record(alarm, T0 + 1800, still_stale=[]))
        self.assertNotIn("issue_repo_unverified", alarm)
        self.assertEqual(len(self.gh.requests("POST", ISSUES)), 0)
        self.assertEqual(len(self.gh.requests("PATCH", f"{ISSUES}/41")), 1)

    def test_the_issue_line_names_a_standing_guard_refusal(self):
        # A persistent guard refusal stands beside the
        # unresolved create in the health line, not
        # hidden inside it: the notice's words need
        # changing, not just another reconciliation.
        alarm = {"issue": None,
                 "issue_error": "uncertain: GitHub may have accepted it; the next check reconciles it",
                 "issue_refusal": "refused: held"}
        line = health._issue_line(alarm)
        self.assertIn("uncertain: GitHub may have accepted it", line)
        self.assertIn("the guard currently refuses the notice (refused: held)", line)
        alarm.pop("issue_refusal")
        self.assertNotIn("guard currently refuses", health._issue_line(alarm))

    def test_a_refused_notice_adopts_the_older_checkers_exact_title(self):
        # This record's create was refused (nothing
        # sent), but the older checker already filed
        # and closed this incident's notice: the
        # refusal reconciles by exact title the same
        # way a proven-unsent create does, instead of
        # opening a second notice.
        title = f"Teeny's cron jobs stopped running (since {health._when(T0)})"
        self.gh.route("GET", ISSUES,
                      [{"number": 77, "state": "closed", "title": title,
                        "user": {"login": "tiny-terminal"}, "html_url": "u77",
                        "body": "- stuck: job-a (next run was 2026-11-11T11:30:00Z)"}])
        self.gh.route("PATCH", f"{ISSUES}/77", {"number": 77, "state": "closed", "title": title, "closed_at": "2026-11-11T12:15:00Z", "html_url": "u77"})
        self.gh.route("GET", f"{ISSUES}/77", {"number": 77, "state": "closed", "title": title, "closed_at": "2026-11-11T12:10:00Z", "user": {"login": "tiny-terminal"}, "html_url": "u77"})
        alarm = {"ref": f"cron:{int(T0)}", "opened_at": T0, "issue": None,
                 "stale_jobs": ["job-a"], "cron_roster": ["job-a"],
                 "alarm_noted": True, "recovered_at": T0 + 900,
                 "issue_error": "refused: the daily issue cap is spent",
                 "notice": {"repo": "tiny-terminal/brain",
                            "op": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
                            "title": title, "body": "stuck."}}
        self.assertTrue(health._settle_cron_record(alarm, T0 + 1800, still_stale=[]))
        self.assertEqual(alarm["issue"], 77)
        self.assertEqual(len(self.gh.requests("POST", ISSUES)), 0)

    def test_the_rollback_issue_survives_the_handoff_and_is_adopted(self):
        # Two checks. First the rollback checker's slot
        # alarm stands beside the pending record with
        # its issue filed: the handoff stays unresolved
        # and the slot's issue is preserved on the
        # record. Then the slot settles and vanishes:
        # releasing the handoff reconciles the
        # preserved issue — filed under the rollback
        # checker's own moment, so no exact title
        # matches — and adopts it instead of opening
        # a second notice for the same outage.
        record = {"ref": f"cron:{int(T0)}", "opened_at": T0, "issue": None,
                  "stale_jobs": ["job-a"], "handoff_unresolved": True,
                  "recovered_at": T0 + 900, "alarm_noted": True,
                  "issue_error": "refused: the daily issue cap is spent",
                  "notice": {"repo": "tiny-terminal/brain",
                             "op": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
                             "title": f"Teeny's cron jobs stopped running (since {health._when(T0)})",
                             "body": "stuck."}}
        state = {"cron_alarm": {"ref": f"cron:{int(T0 + 600)}", "opened_at": T0 + 600,
                                "issue": 41, "repo": "tiny-terminal/brain"},
                 "cron_pending_recovery": [record]}
        records, settled = health._drive_cron_pendings(state, T0 + 1800)
        self.assertEqual(settled, [])
        self.assertTrue(record["handoff_unresolved"])
        self.assertEqual(record["rollback_issue"],
                         {"number": 41, "repo": "tiny-terminal/brain",
                          "slot_opened_at": T0 + 600})
        self.gh.route("GET", f"{ISSUES}/41",
                      {"number": 41, "state": "closed",
                       "title": f"Teeny's cron jobs stopped running (since {health._when(T0 + 600)})",
                       "user": {"login": "tiny-terminal"}, "html_url": "u41"})
        self.gh.route("PATCH", f"{ISSUES}/41", {"number": 41, "state": "closed", "html_url": "u41"})
        state["cron_alarm"] = None
        records, settled = health._drive_cron_pendings(state, T0 + 3600)
        self.assertEqual(settled, [record])
        self.assertEqual(record["issue"], 41)
        self.assertNotIn("rollback_issue", record)
        self.assertEqual(len(self.gh.requests("POST", ISSUES)), 0)
        self.assertEqual(len(self.gh.requests("POST", f"{ISSUES}/41/comments")), 0)

    def rollback_record(self, evidence: dict, **overrides) -> dict:
        record = {"ref": f"cron:{int(T0)}", "opened_at": T0, "issue": None,
                  "stale_jobs": ["job-a"], "cron_roster": ["job-a"],
                  "handoff_unresolved": True,
                  "recovered_at": T0 + 900, "alarm_noted": True,
                  "issue_error": "refused: the daily issue cap is spent",
                  "rollback_issue": evidence,
                  "notice": {"repo": "tiny-terminal/brain",
                             "op": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
                             "title": f"Teeny's cron jobs stopped running (since {health._when(T0)})",
                             "body": "stuck."}}
        record.update(overrides)
        return record

    def test_a_foreign_rollback_issue_is_not_adopted(self):
        # The preserved issue carries the lane's title
        # shape but another account filed it: adoption
        # refuses a foreign author and the record files
        # its own notice instead of writing to theirs.
        self.gh.route("POST", ISSUES, {"number": 42, "html_url": "u42"}, status=201)
        self.gh.route("POST", f"{ISSUES}/42/comments", {"id": 7, "html_url": "c42"}, status=201)
        self.gh.route("PATCH", f"{ISSUES}/42", {"number": 42, "state": "closed", "html_url": "u42"})
        self.gh.route("GET", f"{ISSUES}/41",
                      {"number": 41, "state": "open",
                       "title": f"Teeny's cron jobs stopped running (since {health._when(T0 + 600)})",
                       "user": {"login": "someone-else"}, "html_url": "u41"})
        record = self.rollback_record(
            {"number": 41, "repo": "tiny-terminal/brain", "slot_opened_at": T0 + 600})
        state = {"cron_alarm": None, "cron_pending_recovery": [record]}
        records, settled = health._drive_cron_pendings(state, T0 + 3600)
        self.assertEqual(settled, [record])
        self.assertNotIn("rollback_issue", record)
        self.assertEqual(len(self.gh.requests("POST", ISSUES)), 1)
        self.assertEqual(len(self.gh.requests("PATCH", f"{ISSUES}/41")), 0)

    def test_a_rollback_issue_is_not_adopted_when_the_identity_is_unknown(self):
        # The exact-title search reads the identity
        # fine and finds nothing; the preserved
        # issue reads back, but the identity lookup
        # inside its adoption fails: whether the
        # issue is ours is unproven, so nothing is
        # adopted and nothing is written — the record
        # stays pending with its evidence for the
        # next check instead of discarding it and
        # filing beside a notice that may be the
        # correct one.
        self.gh.route("GET", f"{ISSUES}/41",
                      {"number": 41, "state": "open",
                       "title": f"Teeny's cron jobs stopped running (since {health._when(T0 + 600)})",
                       "user": {"login": "tiny-terminal"}, "html_url": "u41"})
        record = self.rollback_record(
            {"number": 41, "repo": "tiny-terminal/brain", "slot_opened_at": T0 + 600})
        state = {"cron_alarm": None, "cron_pending_recovery": [record]}
        with mock.patch("teeny_hands.gh.client.user",
                        side_effect=["tiny-terminal", RuntimeError("unreadable")]):
            records, settled = health._drive_cron_pendings(state, T0 + 3600)
        self.assertEqual(settled, [])
        self.assertIsNone(record["issue"])
        self.assertIn("rollback_issue", record)
        self.assertEqual(len(self.gh.requests("GET", f"{ISSUES}/41")), 1)
        self.assertEqual(len(self.gh.requests("POST", ISSUES)), 0)
        self.assertEqual(len(self.gh.requests("POST", f"{ISSUES}/41/comments")), 0)
        self.assertEqual(len(self.gh.requests("PATCH", f"{ISSUES}/41")), 0)

    def test_a_rollback_issue_without_an_author_is_not_adopted(self):
        # The preserved issue's payload names no author:
        # the normalized login is unknown, so adoption
        # refuses and the record files its own notice.
        self.gh.route("POST", ISSUES, {"number": 42, "html_url": "u42"}, status=201)
        self.gh.route("POST", f"{ISSUES}/42/comments", {"id": 7, "html_url": "c42"}, status=201)
        self.gh.route("PATCH", f"{ISSUES}/42", {"number": 42, "state": "closed", "html_url": "u42"})
        self.gh.route("GET", f"{ISSUES}/41",
                      {"number": 41, "state": "open",
                       "title": f"Teeny's cron jobs stopped running (since {health._when(T0 + 600)})",
                       "html_url": "u41"})
        record = self.rollback_record(
            {"number": 41, "repo": "tiny-terminal/brain", "slot_opened_at": T0 + 600})
        state = {"cron_alarm": None, "cron_pending_recovery": [record]}
        records, settled = health._drive_cron_pendings(state, T0 + 3600)
        self.assertEqual(settled, [record])
        self.assertEqual(record["issue"], 42)
        self.assertEqual(len(self.gh.requests("PATCH", f"{ISSUES}/41")), 0)

    def test_the_adopted_rollback_issue_closes_in_its_verified_repo(self):
        # The notice targeted tiny-terminal/brain, but
        # the rollback checker filed its notice in
        # tiny-terminal/other: the recovery comment and
        # close land on that repository's #41, never on
        # the notice repository's same number.
        other = "/repos/tiny-terminal/other/issues"
        self.gh.route("GET", f"{other}/41",
                      {"number": 41, "state": "open",
                       "title": f"Teeny's cron jobs stopped running (since {health._when(T0 + 600)})",
                       "user": {"login": "tiny-terminal"}, "html_url": "u41"})
        self.gh.route("GET", f"{other}/41/events", [])
        self.gh.route("GET", f"{other}/41/comments", [])
        self.gh.route("POST", f"{other}/41/comments", {"id": 6, "html_url": "c41"}, status=201)
        self.gh.route("PATCH", f"{other}/41", {"number": 41, "state": "closed", "title": f"Teeny's cron jobs stopped running (since {health._when(T0 + 600)})", "closed_at": "2026-11-11T12:15:00Z", "html_url": "u41"})
        record = self.rollback_record(
            {"number": 41, "repo": "tiny-terminal/other", "slot_opened_at": T0 + 600})
        state = {"cron_alarm": None, "cron_pending_recovery": [record]}
        records, settled = health._drive_cron_pendings(state, T0 + 3600)
        self.assertEqual(settled, [record])
        self.assertEqual(record["issue"], 41)
        self.assertEqual(record["issue_repo"], "tiny-terminal/other")
        self.assertEqual(len(self.gh.requests("POST", f"{other}/41/comments")), 1)
        self.assertEqual(len(self.gh.requests("PATCH", f"{other}/41")), 1)
        self.assertEqual(len(self.gh.requests("PATCH", f"{ISSUES}/41")), 0)
        self.assertEqual(len(self.gh.requests("POST", f"{ISSUES}/41/comments")), 0)
        self.assertEqual(len(self.gh.requests("POST", ISSUES)), 0)

    def test_a_completed_rollback_close_is_not_repeated_after_a_reopen(self):
        # The slot closed its issue and settled; an
        # operator reopened it before this check. The
        # adoption settles without another comment or
        # PATCH, leaving the reopened issue open.
        self.gh.route("GET", f"{ISSUES}/41",
                      {"number": 41, "state": "open",
                       "title": f"Teeny's cron jobs stopped running (since {health._when(T0 + 600)})",
                       "user": {"login": "tiny-terminal"}, "html_url": "u41",
                       "updated_at": "2026-11-11T12:40:00Z"})
        record = self.rollback_record(
            {"number": 41, "repo": "tiny-terminal/brain", "slot_opened_at": T0 + 600,
             "recovery_commented": True, "closed": True, "close_attempted_at": T0 + 1200})
        state = {"cron_alarm": None, "cron_pending_recovery": [record]}
        records, settled = health._drive_cron_pendings(state, T0 + 3600)
        self.assertEqual(settled, [record])
        self.assertTrue(record["close_superseded_by_reopen"])
        self.assertEqual(len(self.gh.requests("POST", f"{ISSUES}/41/comments")), 0)
        self.assertEqual(len(self.gh.requests("PATCH", f"{ISSUES}/41")), 0)
        self.assertEqual(len(self.gh.requests("POST", ISSUES)), 0)

    def test_a_completed_rollback_close_settles_without_a_second_patch(self):
        # The slot's close completed and the issue
        # stands closed: adoption settles on that
        # evidence alone, sending no comment or PATCH.
        self.gh.route("GET", f"{ISSUES}/41",
                      {"number": 41, "state": "closed",
                       "title": f"Teeny's cron jobs stopped running (since {health._when(T0 + 600)})",
                       "user": {"login": "tiny-terminal"}, "html_url": "u41",
                       "closed_at": "2026-11-11T12:20:00Z"})
        record = self.rollback_record(
            {"number": 41, "repo": "tiny-terminal/brain", "slot_opened_at": T0 + 600,
             "recovery_commented": True, "closed": True, "close_attempted_at": T0 + 1200})
        state = {"cron_alarm": None, "cron_pending_recovery": [record]}
        records, settled = health._drive_cron_pendings(state, T0 + 3600)
        self.assertEqual(settled, [record])
        self.assertEqual(len(self.gh.requests("POST", f"{ISSUES}/41/comments")), 0)
        self.assertEqual(len(self.gh.requests("PATCH", f"{ISSUES}/41")), 0)
        self.assertEqual(len(self.gh.requests("POST", ISSUES)), 0)

    def test_a_rollback_close_still_owed_retries_after_adoption(self):
        # The slot commented but its close was never
        # confirmed, and the issue shows no touch after
        # the attempt: adoption carries the comment
        # progress and the attempt stamp, and the close
        # retries — the comment is not posted twice.
        self.gh.route("GET", f"{ISSUES}/41",
                      {"number": 41, "state": "open",
                       "title": f"Teeny's cron jobs stopped running (since {health._when(T0 + 600)})",
                       "user": {"login": "tiny-terminal"}, "html_url": "u41",
                       "updated_at": "2026-11-11T12:10:00Z"})
        self.gh.route("GET", f"{ISSUES}/41/events", [])
        self.gh.route("PATCH", f"{ISSUES}/41", {"number": 41, "state": "closed", "title": f"Teeny's cron jobs stopped running (since {health._when(T0 + 600)})", "closed_at": "2026-11-11T12:15:00Z", "html_url": "u41"})
        record = self.rollback_record(
            {"number": 41, "repo": "tiny-terminal/brain", "slot_opened_at": T0 + 600,
             "recovery_commented": True, "close_attempted_at": T0 + 1200})
        state = {"cron_alarm": None, "cron_pending_recovery": [record]}
        records, settled = health._drive_cron_pendings(state, T0 + 3600)
        self.assertEqual(settled, [record])
        self.assertEqual(len(self.gh.requests("POST", f"{ISSUES}/41/comments")), 0)
        self.assertEqual(len(self.gh.requests("PATCH", f"{ISSUES}/41")), 1)

    def test_an_exact_title_adoption_restores_the_saved_close_progress(self):
        # The rollback checker filed the same title
        # this record's notice carries, the slot
        # closed it, and an operator reopened it.
        # The exact-title search adopts it first —
        # but the preserved evidence names that very
        # issue, so its completed close stands: the
        # reopened issue is left open, with no second
        # comment and no second PATCH.
        title = f"Teeny's cron jobs stopped running (since {health._when(T0)})"
        self.gh.route("GET", ISSUES,
                      [{"number": 41, "state": "open", "title": title,
                        "user": {"login": "tiny-terminal"}, "html_url": "u41",
                        "body": "- stuck: job-a (next run was 2026-11-11T11:30:00Z)",
                        "created_at": "2026-11-11T12:10:00Z",
                        "updated_at": "2026-11-11T12:40:00Z"}])
        self.gh.route("GET", f"{ISSUES}/41",
                      {"number": 41, "state": "open", "title": title,
                       "user": {"login": "tiny-terminal"}, "html_url": "u41",
                       "updated_at": "2026-11-11T12:40:00Z"})
        # The saved close confirmation settles the
        # adoption on its own: the events read is
        # not owed first, so even an unreadable
        # history cannot hold the incident pending.
        self.gh.route("GET", f"{ISSUES}/41/events", {"message": "Server Error"}, status=500)
        record = self.rollback_record(
            {"number": 41, "repo": "tiny-terminal/brain", "slot_opened_at": T0 + 600,
             "recovery_commented": True, "closed": True, "close_attempted_at": T0 + 1200})
        state = {"cron_alarm": None, "cron_pending_recovery": [record]}
        records, settled = health._drive_cron_pendings(state, T0 + 3600)
        self.assertEqual(settled, [record])
        self.assertEqual(record["issue"], 41)
        # Settlement restores the saved close
        # progress: the attempt stamp is the slot's
        # own, not this check's moment.
        self.assertEqual(record["close_attempted_at"], T0 + 1200)
        self.assertTrue(record["close_superseded_by_reopen"])
        self.assertEqual(len(self.gh.requests("GET", f"{ISSUES}/41/events")), 0)
        self.assertEqual(len(self.gh.requests("POST", f"{ISSUES}/41/comments")), 0)
        self.assertEqual(len(self.gh.requests("PATCH", f"{ISSUES}/41")), 0)
        self.assertEqual(len(self.gh.requests("POST", ISSUES)), 0)

    def test_a_failed_rollback_close_keeps_its_comment_progress(self):
        # Through _watch_crons itself: the slot has
        # not commented when the check starts, the
        # check posts its recovery comment and the
        # close PATCH fails after the pending drive
        # took its snapshot. The failed settlement
        # stamps the comment progress (words and
        # attempt moment) onto the preserved
        # evidence, so when the slot vanishes the
        # adoption retries the PATCH alone — the
        # comment is not posted twice.
        self.storage([("j1", "teeny.mail-inbound", 3600, True)])
        title = f"Teeny's cron jobs stopped running (since {health._when(T0 + 600)})"
        self.gh.route("GET", f"{ISSUES}/41",
                      {"number": 41, "state": "open", "title": title,
                       "user": {"login": "tiny-terminal"}, "html_url": "u41",
                       "updated_at": "2026-11-11T12:10:00Z"})
        self.gh.route("GET", f"{ISSUES}/41/events", [])
        self.gh.route("PATCH", f"{ISSUES}/41", {"message": "Server Error"}, status=500)
        record = self.rollback_record(
            {"number": 41, "repo": "tiny-terminal/brain", "slot_opened_at": T0 + 600})
        slot = {"ref": f"cron:{int(T0 + 600)}", "opened_at": T0 + 600,
                "issue": 41, "repo": "tiny-terminal/brain", "stale_jobs": ["job-a"],
                "alarm_noted": True}
        state = {"cron_alarm": slot, "cron_pending_recovery": [record]}
        self.at(1800)
        out = health._watch_crons(state, T0 + 1800)
        self.assertEqual(out["cron_alarm"], "clear_pending")
        self.assertEqual(len(self.gh.requests("POST", f"{ISSUES}/41/comments")), 1)
        evidence = record["rollback_issue"]
        self.assertTrue(evidence["recovery_commented"])
        self.assertIn("health-recovery:", evidence["recovery_comment_body"])
        self.assertIn("recovery_comment_attempted_at", evidence)
        self.assertEqual(evidence["close_attempted_at"], T0 + 1800)
        self.gh.routes.pop(0)  # the PATCH succeeds now
        state["cron_alarm"] = None
        records, settled = health._drive_cron_pendings(state, T0 + 3600)
        self.assertEqual(settled, [record])
        self.assertEqual(len(self.gh.requests("POST", f"{ISSUES}/41/comments")), 1)
        self.assertEqual(len(self.gh.requests("PATCH", f"{ISSUES}/41")), 2)

    def test_a_lost_comment_reply_is_read_back_not_posted_twice(self):
        # GitHub accepts the recovery comment but
        # the reply is lost: the attempt was stamped
        # write-ahead, so the next check reads the
        # comment back off the issue and retries
        # only the close — the words are never
        # posted a second time.
        record = {"ref": f"cron:{int(T0)}", "opened_at": T0, "issue": 41,
                  "repo": "tiny-terminal/brain", "stale_jobs": ["job-a"],
                  "recovered_at": T0 + 900, "alarm_noted": True}
        self.gh.route("GET", f"{ISSUES}/41",
                      {"number": 41, "state": "open",
                       "title": f"Teeny's cron jobs stopped running (since {health._when(T0)})",
                       "user": {"login": "tiny-terminal"}, "html_url": "u41",
                       "updated_at": "2026-11-11T12:05:00Z"})
        state = {"cron_alarm": None, "cron_pending_recovery": [record]}
        self.gh.route("POST", f"{ISSUES}/41/comments", {"message": "reply lost"}, status=500)
        records, settled = health._drive_cron_pendings(state, T0 + 1800)
        self.assertEqual(settled, [])
        self.assertIn("recovery_comment_attempted_at", record)
        # The words GitHub holds are the POST's, not
        # the draft on the record: read those back.
        body = self.gh.requests("POST", f"{ISSUES}/41/comments")[0].json()["body"]
        self.assertIn("health-recovery:", body)
        self.gh.route("GET", f"{ISSUES}/41/comments",
                      [{"body": body, "user": {"login": "tiny-terminal"},
                        "created_at": "2026-11-11T12:05:00Z", "html_url": "c41"}])
        self.gh.route("GET", f"{ISSUES}/41",
                      {"number": 41, "state": "open",
                       "title": f"Teeny's cron jobs stopped running (since {health._when(T0)})",
                       "user": {"login": "tiny-terminal"}, "html_url": "u41",
                       "updated_at": "2026-11-11T12:05:00Z"})
        self.gh.route("PATCH", f"{ISSUES}/41", {"number": 41, "state": "closed", "title": f"Teeny's cron jobs stopped running (since {health._when(T0)})", "closed_at": "2026-11-11T12:15:00Z", "html_url": "u41"})
        records, settled = health._drive_cron_pendings(state, T0 + 3600)
        self.assertEqual(settled, [record])
        self.assertEqual(len(self.gh.requests("POST", f"{ISSUES}/41/comments")), 1)
        self.assertEqual(len(self.gh.requests("PATCH", f"{ISSUES}/41")), 1)

    def test_a_legacy_filing_made_and_cleared_between_checks_is_adopted(self):
        # The older checker filed this incident's
        # notice under the oldest slot still stale
        # at its own check — a different title from
        # this record's saved one — and closed it
        # on recovery, all between this version's
        # checks: no slot ever stood beside the
        # record, so nothing preserved its number.
        # The filing binds on its missed slot
        # predating this record's opening, and is
        # adopted instead of a second notice.
        self.gh.route("GET", ISSUES,
                      [{"number": 41, "state": "closed",
                        "title": "Teeny's cron jobs stopped running (since 2026-11-11T11:30:00Z)",
                        "user": {"login": "tiny-terminal"}, "html_url": "u41",
                        "body": "- stuck: job-a (next run was 2026-11-11T11:30:00Z)",
                        "created_at": "2026-11-11T12:05:00Z",
                        "closed_at": "2026-11-11T12:20:00Z"}])
        self.gh.route("GET", f"{ISSUES}/41",
                      {"number": 41, "state": "closed",
                       "title": "Teeny's cron jobs stopped running (since 2026-11-11T11:30:00Z)",
                       "user": {"login": "tiny-terminal"}, "html_url": "u41",
                       "closed_at": "2026-11-11T12:20:00Z"})
        record = self.rollback_record({}, handoff_unresolved=False)
        record.pop("rollback_issue")
        state = {"cron_alarm": None, "cron_pending_recovery": [record]}
        records, settled = health._drive_cron_pendings(state, T0 + 3600)
        self.assertEqual(settled, [record])
        self.assertEqual(record["issue"], 41)
        self.assertEqual(len(self.gh.requests("POST", ISSUES)), 0)
        self.assertEqual(len(self.gh.requests("POST", f"{ISSUES}/41/comments")), 0)

    def test_a_successor_legacy_filing_is_not_adopted(self):
        # A later incident's legacy notice: its
        # missed slot follows this record's
        # opening, so it binds nothing here and
        # this record files its own notice.
        self.gh.route("GET", ISSUES,
                      [{"number": 41, "state": "closed",
                        "title": "Teeny's cron jobs stopped running (since 2026-11-11T14:00:00Z)",
                        "user": {"login": "tiny-terminal"}, "html_url": "u41",
                        "body": "- stuck: job-a (next run was 2026-11-11T14:00:00Z)",
                        "created_at": "2026-11-11T14:05:00Z",
                        "closed_at": "2026-11-11T14:20:00Z"}])
        self.gh.route("POST", ISSUES, {"number": 42, "html_url": "u42"}, status=201)
        self.gh.route("POST", f"{ISSUES}/42/comments", {"id": 7, "html_url": "c42"}, status=201)
        self.gh.route("PATCH", f"{ISSUES}/42", {"number": 42, "state": "closed", "html_url": "u42"})
        record = self.rollback_record({}, handoff_unresolved=False)
        record.pop("rollback_issue")
        state = {"cron_alarm": None, "cron_pending_recovery": [record]}
        records, settled = health._drive_cron_pendings(state, T0 + 3600)
        self.assertEqual(settled, [record])
        self.assertEqual(record["issue"], 42)
        self.assertEqual(len(self.gh.requests("POST", ISSUES)), 1)

    def test_a_legacy_filing_for_another_job_is_not_adopted(self):
        # A timestamp-eligible legacy filing whose
        # stuck list names only another job: its
        # missed slot falls inside this record's
        # window, but it is a different incident's
        # notice, so this record files its own
        # instead of closing the other job's issue.
        self.gh.route("GET", ISSUES,
                      [{"number": 41, "state": "open",
                        "title": "Teeny's cron jobs stopped running (since 2026-11-11T11:30:00Z)",
                        "user": {"login": "tiny-terminal"}, "html_url": "u41",
                        "body": "- stuck: job-b (next run was 2026-11-11T11:30:00Z)",
                        "created_at": "2026-11-11T12:05:00Z"}])
        self.gh.route("POST", ISSUES, {"number": 42, "html_url": "u42"}, status=201)
        self.gh.route("POST", f"{ISSUES}/42/comments", {"id": 7, "html_url": "c42"}, status=201)
        self.gh.route("PATCH", f"{ISSUES}/42", {"number": 42, "state": "closed", "html_url": "u42"})
        record = self.rollback_record({}, handoff_unresolved=False)
        record.pop("rollback_issue")
        state = {"cron_alarm": None, "cron_pending_recovery": [record]}
        records, settled = health._drive_cron_pendings(state, T0 + 3600)
        self.assertEqual(settled, [record])
        self.assertEqual(record["issue"], 42)
        self.assertEqual(len(self.gh.requests("POST", f"{ISSUES}/41/comments")), 0)
        self.assertEqual(len(self.gh.requests("PATCH", f"{ISSUES}/41")), 0)

    def test_a_legacy_filing_without_incident_evidence_stays_pending(self):
        # A timestamp-eligible filing whose body
        # names no stuck job and slot proves neither
        # incident: the record stays pending rather
        # than adopting it or filing beside it.
        self.gh.route("GET", ISSUES,
                      [{"number": 41, "state": "open",
                        "title": "Teeny's cron jobs stopped running (since 2026-11-11T11:30:00Z)",
                        "user": {"login": "tiny-terminal"}, "html_url": "u41",
                        "body": "stuck.",
                        "created_at": "2026-11-11T12:05:00Z"}])
        record = self.rollback_record({}, handoff_unresolved=False)
        record.pop("rollback_issue")
        state = {"cron_alarm": None, "cron_pending_recovery": [record]}
        records, settled = health._drive_cron_pendings(state, T0 + 3600)
        self.assertEqual(settled, [])
        self.assertEqual(records, [record])
        self.assertEqual(record["pending"], "notice")
        self.assertEqual(len(self.gh.requests("POST", ISSUES)), 0)
        self.assertEqual(len(self.gh.requests("POST", f"{ISSUES}/41/comments")), 0)

    def test_a_legacy_filing_at_a_successor_slot_of_the_same_job_is_not_adopted(self):
        # The saved notice names job-a at its 11:30
        # slot; the filing names job-a at 11:45 —
        # the same job, a later incident's slot —
        # so the exact job-and-slot evidence refuses
        # it and this record files its own notice.
        self.gh.route("GET", ISSUES,
                      [{"number": 41, "state": "open",
                        "title": "Teeny's cron jobs stopped running (since 2026-11-11T11:45:00Z)",
                        "user": {"login": "tiny-terminal"}, "html_url": "u41",
                        "body": "- stuck: job-a (next run was 2026-11-11T11:45:00Z)",
                        "created_at": "2026-11-11T12:05:00Z"}])
        self.gh.route("POST", ISSUES, {"number": 42, "html_url": "u42"}, status=201)
        self.gh.route("POST", f"{ISSUES}/42/comments", {"id": 7, "html_url": "c42"}, status=201)
        self.gh.route("PATCH", f"{ISSUES}/42", {"number": 42, "state": "closed", "html_url": "u42"})
        record = self.rollback_record({}, handoff_unresolved=False)
        record.pop("rollback_issue")
        record["notice"]["body"] = "- stuck: job-a (next run was 2026-11-11T11:30:00Z)"
        state = {"cron_alarm": None, "cron_pending_recovery": [record]}
        records, settled = health._drive_cron_pendings(state, T0 + 3600)
        self.assertEqual(settled, [record])
        self.assertEqual(record["issue"], 42)
        self.assertEqual(len(self.gh.requests("PATCH", f"{ISSUES}/41")), 0)

    def test_an_exact_title_reopened_without_saved_progress_is_left_open(self):
        # No slot ever stood beside this record, so
        # no close progress was preserved: the
        # exact-title adoption still runs the reopen
        # check, and the operator's reopen stands.
        title = f"Teeny's cron jobs stopped running (since {health._when(T0)})"
        self.gh.route("GET", ISSUES,
                      [{"number": 41, "state": "open", "title": title,
                        "user": {"login": "tiny-terminal"}, "html_url": "u41",
                        "body": "- stuck: job-a (next run was 2026-11-11T11:30:00Z)",
                        "created_at": "2026-11-11T12:10:00Z",
                        "updated_at": "2026-11-11T12:40:00Z"}])
        self.gh.route("GET", f"{ISSUES}/41",
                      {"number": 41, "state": "open", "title": title,
                       "user": {"login": "tiny-terminal"}, "html_url": "u41",
                       "updated_at": "2026-11-11T12:40:00Z"})
        # The close carries the recovery comment
        # the close path posts with it: a recovery
        # close, reopened by an operator.
        self.gh.route("GET", f"{ISSUES}/41/events",
                      [{"event": "closed", "created_at": "2026-11-11T12:20:00Z",
                        "actor": {"login": "tiny-terminal"}},
                       {"event": "reopened", "created_at": "2026-11-11T12:30:00Z"}])
        self.gh.route("GET", f"{ISSUES}/41/comments",
                      [{"body": "Every enabled cron job is on schedule again. Closing.",
                        "user": {"login": "tiny-terminal"},
                        "created_at": "2026-11-11T12:19:55Z"}])
        record = self.rollback_record({}, handoff_unresolved=False)
        record.pop("rollback_issue")
        state = {"cron_alarm": None, "cron_pending_recovery": [record]}
        records, settled = health._drive_cron_pendings(state, T0 + 3600)
        self.assertEqual(settled, [record])
        self.assertEqual(record["issue"], 41)
        self.assertTrue(record["close_superseded_by_reopen"])
        self.assertEqual(len(self.gh.requests("POST", f"{ISSUES}/41/comments")), 0)
        self.assertEqual(len(self.gh.requests("PATCH", f"{ISSUES}/41")), 0)

    def test_a_reopen_during_the_outage_is_not_a_recovery_close(self):
        # The operator closed and reopened the
        # notice while the lane was still down
        # (both before recovered_at, T0 + 900):
        # no recovery close ever landed, so the
        # adoption settles normally — the recovery
        # comment is posted and the issue closed.
        title = f"Teeny's cron jobs stopped running (since {health._when(T0)})"
        self.gh.route("GET", ISSUES,
                      [{"number": 41, "state": "open", "title": title,
                        "user": {"login": "tiny-terminal"}, "html_url": "u41",
                        "body": "- stuck: job-a (next run was 2026-11-11T11:30:00Z)",
                        "created_at": "2026-11-11T12:02:00Z",
                        "updated_at": "2026-11-11T12:10:00Z"}])
        self.gh.route("GET", f"{ISSUES}/41/events",
                      [{"event": "closed", "created_at": "2026-11-11T12:05:00Z",
                        "actor": {"login": "operator"}},
                       {"event": "reopened", "created_at": "2026-11-11T12:10:00Z"}])
        self.gh.route("GET", f"{ISSUES}/41/comments", [])
        self.gh.route("POST", f"{ISSUES}/41/comments", {"id": 7, "html_url": "c41"}, status=201)
        self.gh.route("PATCH", f"{ISSUES}/41", {"number": 41, "state": "closed", "html_url": "u41"})
        record = self.rollback_record({}, handoff_unresolved=False)
        record.pop("rollback_issue")
        state = {"cron_alarm": None, "cron_pending_recovery": [record]}
        records, settled = health._drive_cron_pendings(state, T0 + 3600)
        self.assertEqual(settled, [record])
        self.assertEqual(record["issue"], 41)
        self.assertNotIn("close_superseded_by_reopen", record)
        self.assertEqual(len(self.gh.requests("POST", f"{ISSUES}/41/comments")), 1)
        self.assertEqual(len(self.gh.requests("PATCH", f"{ISSUES}/41")), 1)
        self.assertEqual(len(self.gh.requests("POST", ISSUES)), 0)

    def test_a_legacy_filing_binds_a_job_the_style_guard_renamed(self):
        # The saved notice names two jobs, with
        # `teeny.dyor` in the later slot; the older
        # hand's style guard drops `dyor`, so the
        # filed body names `teeny.` at that slot,
        # beside `job-a` verbatim at its own. The
        # verbatim entry anchors the filing to
        # this incident, so it is adopted instead
        # of a second notice being filed.
        self.gh.route("GET", ISSUES,
                      [{"number": 41, "state": "open",
                        "title": "Teeny's cron jobs stopped running (since 2026-11-11T11:30:00Z)",
                        "user": {"login": "tiny-terminal"}, "html_url": "u41",
                        "body": ("- stuck: job-a (next run was 2026-11-11T11:30:00Z), "
                                 "teeny. (next run was 2026-11-11T11:45:00Z)"),
                        "created_at": "2026-11-11T12:05:00Z"}])
        self.gh.route("GET", f"{ISSUES}/41/events", [])
        self.gh.route("POST", f"{ISSUES}/41/comments", {"id": 7, "html_url": "c41"}, status=201)
        self.gh.route("PATCH", f"{ISSUES}/41", {"number": 41, "state": "closed", "html_url": "u41"})
        record = self.rollback_record({}, handoff_unresolved=False)
        record.pop("rollback_issue")
        record["stale_jobs"] = ["job-a", "teeny.dyor"]
        record["notice"]["body"] = ("- stuck: job-a (next run was 2026-11-11T11:30:00Z), "
                                    "teeny.dyor (next run was 2026-11-11T11:45:00Z)")
        state = {"cron_alarm": None, "cron_pending_recovery": [record]}
        records, settled = health._drive_cron_pendings(state, T0 + 3600)
        self.assertEqual(settled, [record])
        self.assertEqual(record["issue"], 41)
        self.assertEqual(len(self.gh.requests("POST", ISSUES)), 0)
        self.assertEqual(len(self.gh.requests("PATCH", f"{ISSUES}/41")), 1)

    def test_a_style_folded_job_identity_stays_pending(self):
        # Two saved jobs fold into one published
        # name at the same slot: which job the
        # filing names is ambiguous, so the record
        # stays pending rather than adopting the
        # filing or filing beside it.
        self.gh.route("GET", ISSUES,
                      [{"number": 41, "state": "open",
                        "title": "Teeny's cron jobs stopped running (since 2026-11-11T11:45:00Z)",
                        "user": {"login": "tiny-terminal"}, "html_url": "u41",
                        "body": "- stuck: teeny. (next run was 2026-11-11T11:45:00Z)",
                        "created_at": "2026-11-11T12:05:00Z"}])
        record = self.rollback_record({}, handoff_unresolved=False)
        record.pop("rollback_issue")
        record["stale_jobs"] = ["teeny.dyor", "teeny.nfa"]
        record["notice"]["body"] = ("- stuck: teeny.dyor (next run was 2026-11-11T11:45:00Z), "
                                    "teeny.nfa (next run was 2026-11-11T11:45:00Z)")
        state = {"cron_alarm": None, "cron_pending_recovery": [record]}
        records, settled = health._drive_cron_pendings(state, T0 + 3600)
        self.assertEqual(settled, [])
        self.assertEqual(record["pending"], "notice")
        self.assertEqual(len(self.gh.requests("POST", ISSUES)), 0)

    def test_a_reopen_inside_the_tolerance_window_without_a_recovery_comment_settles(self):
        # The operator closed at 12:13 and reopened
        # at 12:14 while the lane was still down;
        # recovery landed at 12:15 (T0 + 900). The
        # close sits inside the old 300-second
        # tolerance of recovered_at, but no
        # recovery comment stands with it, so it
        # was no recovery close: the adoption
        # settles normally instead of skipping
        # the recovery comment and close.
        title = f"Teeny's cron jobs stopped running (since {health._when(T0)})"
        self.gh.route("GET", ISSUES,
                      [{"number": 41, "state": "open", "title": title,
                        "user": {"login": "tiny-terminal"}, "html_url": "u41",
                        "body": "- stuck: job-a (next run was 2026-11-11T11:30:00Z)",
                        "created_at": "2026-11-11T12:02:00Z",
                        "updated_at": "2026-11-11T12:14:00Z"}])
        self.gh.route("GET", f"{ISSUES}/41/events",
                      [{"event": "closed", "created_at": "2026-11-11T12:13:00Z",
                        "actor": {"login": "operator"}},
                       {"event": "reopened", "created_at": "2026-11-11T12:14:00Z"}])
        self.gh.route("GET", f"{ISSUES}/41/comments", [])
        self.gh.route("POST", f"{ISSUES}/41/comments", {"id": 7, "html_url": "c41"}, status=201)
        self.gh.route("PATCH", f"{ISSUES}/41", {"number": 41, "state": "closed", "html_url": "u41"})
        record = self.rollback_record({}, handoff_unresolved=False)
        record.pop("rollback_issue")
        state = {"cron_alarm": None, "cron_pending_recovery": [record]}
        records, settled = health._drive_cron_pendings(state, T0 + 3600)
        self.assertEqual(settled, [record])
        self.assertEqual(record["issue"], 41)
        self.assertNotIn("close_superseded_by_reopen", record)
        self.assertEqual(len(self.gh.requests("POST", f"{ISSUES}/41/comments")), 1)
        self.assertEqual(len(self.gh.requests("PATCH", f"{ISSUES}/41")), 1)

    def test_a_recovery_close_reopened_before_an_upper_bound_recovery_is_left_open(self):
        # The older checker closed the issue on
        # recovery at 12:20 with its recovery
        # comment, and an operator reopened it.
        # This record's recovered_at is a restored
        # upper bound two days later; the comment
        # paired with the close still proves the
        # recovery close, so the reopen stands
        # and no second comment or close lands.
        title = f"Teeny's cron jobs stopped running (since {health._when(T0)})"
        self.gh.route("GET", ISSUES,
                      [{"number": 41, "state": "open", "title": title,
                        "user": {"login": "tiny-terminal"}, "html_url": "u41",
                        "body": "- stuck: job-a (next run was 2026-11-11T11:30:00Z)",
                        "created_at": "2026-11-11T12:02:00Z",
                        "updated_at": "2026-11-11T12:30:00Z"}])
        self.gh.route("GET", f"{ISSUES}/41",
                      {"number": 41, "state": "open", "title": title,
                       "user": {"login": "tiny-terminal"}, "html_url": "u41",
                       "updated_at": "2026-11-11T12:30:00Z"})
        self.gh.route("GET", f"{ISSUES}/41/events",
                      [{"event": "closed", "created_at": "2026-11-11T12:20:00Z",
                        "actor": {"login": "tiny-terminal"}},
                       {"event": "reopened", "created_at": "2026-11-11T12:30:00Z"}])
        self.gh.route("GET", f"{ISSUES}/41/comments",
                      [{"body": "Every enabled cron job is on schedule again. Closing.",
                        "user": {"login": "tiny-terminal"},
                        "created_at": "2026-11-11T12:19:55Z"}])
        record = self.rollback_record({}, handoff_unresolved=False)
        record.pop("rollback_issue")
        record["recovered_at"] = T0 + 2 * 86400
        record["recovered_by"] = True
        state = {"cron_alarm": None, "cron_pending_recovery": [record]}
        records, settled = health._drive_cron_pendings(state, T0 + 2 * 86400 + 3600)
        self.assertEqual(settled, [record])
        self.assertEqual(record["issue"], 41)
        self.assertTrue(record["close_superseded_by_reopen"])
        self.assertEqual(len(self.gh.requests("POST", f"{ISSUES}/41/comments")), 0)
        self.assertEqual(len(self.gh.requests("PATCH", f"{ISSUES}/41")), 0)

    def test_a_rewritten_only_legacy_match_stays_pending(self):
        # The filing names only `teeny.` — the
        # form the guard makes of `teeny.dyor`,
        # and of `teeny.nfa`, which this record
        # never scanned. With no verbatim entry
        # anchoring the filing, the rewritten
        # name alone proves no identity: the
        # record stays pending.
        self.gh.route("GET", ISSUES,
                      [{"number": 41, "state": "open",
                        "title": "Teeny's cron jobs stopped running (since 2026-11-11T11:45:00Z)",
                        "user": {"login": "tiny-terminal"}, "html_url": "u41",
                        "body": "- stuck: teeny. (next run was 2026-11-11T11:45:00Z)",
                        "created_at": "2026-11-11T12:05:00Z"}])
        record = self.rollback_record({}, handoff_unresolved=False)
        record.pop("rollback_issue")
        record["stale_jobs"] = ["job-a", "teeny.dyor"]
        record["notice"]["body"] = ("- stuck: job-a (next run was 2026-11-11T11:30:00Z), "
                                    "teeny.dyor (next run was 2026-11-11T11:45:00Z)")
        state = {"cron_alarm": None, "cron_pending_recovery": [record]}
        records, settled = health._drive_cron_pendings(state, T0 + 3600)
        self.assertEqual(settled, [])
        self.assertEqual(record["pending"], "notice")
        self.assertEqual(len(self.gh.requests("POST", ISSUES)), 0)
        self.assertEqual(len(self.gh.requests("PATCH", f"{ISSUES}/41")), 0)

    def test_a_legacy_filing_binds_a_clean_dyor_job_the_guard_renamed(self):
        # `clean-dyor` is a valid pinned job name:
        # the guard's disclaimer rule turns
        # `teeny.clean-dyor` into `teeny.clean`
        # (its hyphen goes with the disclaimer),
        # so the filed body names `teeny.clean`
        # beside `job-a` verbatim. Deriving the
        # published form from the guard's own
        # transformation binds the filing.
        self.gh.route("GET", ISSUES,
                      [{"number": 41, "state": "open",
                        "title": "Teeny's cron jobs stopped running (since 2026-11-11T11:30:00Z)",
                        "user": {"login": "tiny-terminal"}, "html_url": "u41",
                        "body": ("- stuck: job-a (next run was 2026-11-11T11:30:00Z), "
                                 "teeny.clean (next run was 2026-11-11T11:45:00Z)"),
                        "created_at": "2026-11-11T12:05:00Z"}])
        self.gh.route("GET", f"{ISSUES}/41/events", [])
        self.gh.route("POST", f"{ISSUES}/41/comments", {"id": 7, "html_url": "c41"}, status=201)
        self.gh.route("PATCH", f"{ISSUES}/41", {"number": 41, "state": "closed", "html_url": "u41"})
        record = self.rollback_record({}, handoff_unresolved=False)
        record.pop("rollback_issue")
        record["stale_jobs"] = ["job-a", "teeny.clean-dyor"]
        record["notice"]["body"] = ("- stuck: job-a (next run was 2026-11-11T11:30:00Z), "
                                    "teeny.clean-dyor (next run was 2026-11-11T11:45:00Z)")
        state = {"cron_alarm": None, "cron_pending_recovery": [record]}
        records, settled = health._drive_cron_pendings(state, T0 + 3600)
        self.assertEqual(settled, [record])
        self.assertEqual(record["issue"], 41)
        self.assertEqual(len(self.gh.requests("POST", ISSUES)), 0)
        self.assertEqual(len(self.gh.requests("PATCH", f"{ISSUES}/41")), 1)

    def test_an_exact_match_beside_a_folded_twin_stays_pending(self):
        # The saved jobs `teeny.` and `teeny.dyor`
        # share a slot, and both publish as
        # `teeny.`: the filing's entry matches
        # `teeny.` exactly, but the published text
        # could equally be `teeny.dyor`'s, so the
        # exact match does not bypass the fold
        # check and the record stays pending.
        self.gh.route("GET", ISSUES,
                      [{"number": 41, "state": "open",
                        "title": "Teeny's cron jobs stopped running (since 2026-11-11T11:45:00Z)",
                        "user": {"login": "tiny-terminal"}, "html_url": "u41",
                        "body": "- stuck: teeny. (next run was 2026-11-11T11:45:00Z)",
                        "created_at": "2026-11-11T12:05:00Z"}])
        record = self.rollback_record({}, handoff_unresolved=False)
        record.pop("rollback_issue")
        record["stale_jobs"] = ["teeny.", "teeny.dyor"]
        record["notice"]["body"] = ("- stuck: teeny. (next run was 2026-11-11T11:45:00Z), "
                                    "teeny.dyor (next run was 2026-11-11T11:45:00Z)")
        state = {"cron_alarm": None, "cron_pending_recovery": [record]}
        records, settled = health._drive_cron_pendings(state, T0 + 3600)
        self.assertEqual(settled, [])
        self.assertEqual(record["pending"], "notice")
        self.assertEqual(len(self.gh.requests("POST", ISSUES)), 0)

    def test_a_plain_legacy_title_with_ambiguous_evidence_stays_pending(self):
        # A plain legacy title whose stuck list
        # matches only through the guard's
        # rewrite: the evidence is ambiguous, so
        # the filing is not adopted and the
        # record stays pending.
        self.gh.route("GET", ISSUES,
                      [{"number": 41, "state": "open",
                        "title": "Teeny's cron jobs stopped running",
                        "user": {"login": "tiny-terminal"}, "html_url": "u41",
                        "body": "- stuck: teeny. (next run was 2026-11-11T11:45:00Z)",
                        "created_at": "2026-11-11T12:05:00Z"}])
        record = self.rollback_record({}, handoff_unresolved=False)
        record.pop("rollback_issue")
        record["stale_jobs"] = ["job-a", "teeny.dyor"]
        record["notice"]["body"] = ("- stuck: job-a (next run was 2026-11-11T11:30:00Z), "
                                    "teeny.dyor (next run was 2026-11-11T11:45:00Z)")
        state = {"cron_alarm": None, "cron_pending_recovery": [record]}
        records, settled = health._drive_cron_pendings(state, T0 + 3600)
        self.assertEqual(settled, [])
        self.assertEqual(record["pending"], "notice")
        self.assertEqual(len(self.gh.requests("POST", ISSUES)), 0)
        self.assertEqual(len(self.gh.requests("PATCH", f"{ISSUES}/41")), 0)

    def test_a_recovery_comment_after_an_operator_reopen_keeps_the_close_owed(self):
        # An operator closed at 12:13 and reopened
        # at 12:14; the recovery comment landed at
        # 12:15 but its close did not. The comment
        # stands after the reopen, so it pairs with
        # no close: adoption preserves it as comment
        # progress and retries the close alone,
        # instead of reporting a recovery close
        # that never landed.
        title = f"Teeny's cron jobs stopped running (since {health._when(T0)})"
        self.gh.route("GET", ISSUES,
                      [{"number": 41, "state": "open", "title": title,
                        "user": {"login": "tiny-terminal"}, "html_url": "u41",
                        "body": "- stuck: job-a (next run was 2026-11-11T11:30:00Z)",
                        "created_at": "2026-11-11T12:02:00Z",
                        "updated_at": "2026-11-11T12:15:00Z"}])
        self.gh.route("GET", f"{ISSUES}/41/events",
                      [{"event": "closed", "created_at": "2026-11-11T12:13:00Z",
                        "actor": {"login": "operator"}},
                       {"event": "reopened", "created_at": "2026-11-11T12:14:00Z"}])
        self.gh.route("GET", f"{ISSUES}/41/comments",
                      [{"body": "Every enabled cron job is on schedule again. Closing.",
                        "user": {"login": "tiny-terminal"},
                        "created_at": "2026-11-11T12:15:00Z"}])
        self.gh.route("PATCH", f"{ISSUES}/41", {"number": 41, "state": "closed", "html_url": "u41"})
        record = self.rollback_record({}, handoff_unresolved=False)
        record.pop("rollback_issue")
        state = {"cron_alarm": None, "cron_pending_recovery": [record]}
        records, settled = health._drive_cron_pendings(state, T0 + 3600)
        self.assertEqual(settled, [record])
        self.assertEqual(record["issue"], 41)
        self.assertNotIn("close_superseded_by_reopen", record)
        self.assertEqual(len(self.gh.requests("POST", f"{ISSUES}/41/comments")), 0)
        self.assertEqual(len(self.gh.requests("PATCH", f"{ISSUES}/41")), 1)

    def test_an_exact_title_for_another_job_at_the_same_slot_is_not_adopted(self):
        # The cron title names the earliest missed
        # slot, not the job: a filing for job-b's
        # 11:30 slot carries this record's exact
        # title. The title only filters candidates;
        # its stuck list proves another incident,
        # so this record files its own notice
        # instead of retiring on job-b's.
        title = f"Teeny's cron jobs stopped running (since {health._when(T0)})"
        self.gh.route("GET", ISSUES,
                      [{"number": 41, "state": "closed", "title": title,
                        "user": {"login": "tiny-terminal"}, "html_url": "u41",
                        "body": "- stuck: job-b (next run was 2026-11-11T11:30:00Z)",
                        "created_at": "2026-11-11T12:05:00Z"}])
        self.gh.route("POST", ISSUES, {"number": 42, "html_url": "u42"}, status=201)
        self.gh.route("POST", f"{ISSUES}/42/comments", {"id": 7, "html_url": "c42"}, status=201)
        self.gh.route("PATCH", f"{ISSUES}/42", {"number": 42, "state": "closed", "html_url": "u42"})
        record = self.rollback_record({}, handoff_unresolved=False)
        record.pop("rollback_issue")
        state = {"cron_alarm": None, "cron_pending_recovery": [record]}
        records, settled = health._drive_cron_pendings(state, T0 + 3600)
        self.assertEqual(settled, [record])
        self.assertEqual(record["issue"], 42)
        self.assertEqual(len(self.gh.requests("POST", ISSUES)), 1)
        self.assertEqual(len(self.gh.requests("PATCH", f"{ISSUES}/41")), 0)

    def test_a_folded_roster_job_absent_from_the_first_scan_stays_pending(self):
        # The first scan recorded `teeny.clean`;
        # a live claim kept `teeny.clean-dyor` out
        # of it. The guard publishes the latter as
        # `teeny.clean`, so a later filing naming
        # `teeny.clean` at the same slot could be
        # either job's: the roster fold makes the
        # verbatim-looking match unproven, and the
        # record stays pending.
        self.gh.route("GET", ISSUES,
                      [{"number": 41, "state": "open",
                        "title": "Teeny's cron jobs stopped running (since 2026-11-11T11:30:00Z)",
                        "user": {"login": "tiny-terminal"}, "html_url": "u41",
                        "body": "- stuck: teeny.clean (next run was 2026-11-11T11:45:00Z)",
                        "created_at": "2026-11-11T12:05:00Z"}])
        record = self.rollback_record({}, handoff_unresolved=False)
        record.pop("rollback_issue")
        record["stale_jobs"] = ["job-a", "teeny.clean"]
        record["notice"]["body"] = ("- stuck: job-a (next run was 2026-11-11T11:30:00Z), "
                                    "teeny.clean (next run was 2026-11-11T11:45:00Z)")
        state = {"cron_alarm": None, "cron_pending_recovery": [record]}
        with mock.patch.object(health, "_cron_job_roster",
                               lambda: {"job-a", "teeny.clean", "teeny.clean-dyor"}):
            records, settled = health._drive_cron_pendings(state, T0 + 3600)
        self.assertEqual(settled, [])
        self.assertEqual(record["pending"], "notice")
        self.assertEqual(len(self.gh.requests("POST", ISSUES)), 0)
        self.assertEqual(len(self.gh.requests("PATCH", f"{ISSUES}/41")), 0)

    def test_a_clean_dyor_rewritten_only_match_stays_pending(self):
        # The filing names only `teeny.clean` —
        # the form the guard makes of the saved
        # `teeny.clean-dyor`. With no verbatim
        # entry anchoring it, the rewritten name
        # alone proves no identity: the record
        # stays pending and files no replacement.
        # (Were the guard's rewrite lost, the
        # filing would prove another incident and
        # a replacement would be filed instead.)
        self.gh.route("GET", ISSUES,
                      [{"number": 41, "state": "open",
                        "title": "Teeny's cron jobs stopped running (since 2026-11-11T11:45:00Z)",
                        "user": {"login": "tiny-terminal"}, "html_url": "u41",
                        "body": "- stuck: teeny.clean (next run was 2026-11-11T11:45:00Z)",
                        "created_at": "2026-11-11T12:05:00Z"}])
        record = self.rollback_record({}, handoff_unresolved=False)
        record.pop("rollback_issue")
        record["stale_jobs"] = ["job-a", "teeny.clean-dyor"]
        record["notice"]["body"] = ("- stuck: job-a (next run was 2026-11-11T11:30:00Z), "
                                    "teeny.clean-dyor (next run was 2026-11-11T11:45:00Z)")
        state = {"cron_alarm": None, "cron_pending_recovery": [record]}
        records, settled = health._drive_cron_pendings(state, T0 + 3600)
        self.assertEqual(settled, [])
        self.assertEqual(record["pending"], "notice")
        self.assertEqual(len(self.gh.requests("POST", ISSUES)), 0)
        self.assertEqual(len(self.gh.requests("PATCH", f"{ISSUES}/41")), 0)

    def test_a_legacy_adoption_with_a_saved_close_skips_the_events_read(self):
        # The preserved rollback evidence already
        # records this filing's completed close:
        # the legacy adoption settles on that
        # saved confirmation without owing an
        # events read, so a failing events read
        # cannot hold the record pending.
        self.gh.route("GET", ISSUES,
                      [{"number": 41, "state": "open",
                        "title": "Teeny's cron jobs stopped running (since 2026-11-11T11:30:00Z)",
                        "user": {"login": "tiny-terminal"}, "html_url": "u41",
                        "body": "- stuck: job-a (next run was 2026-11-11T11:30:00Z)",
                        "created_at": "2026-11-11T12:05:00Z"}])
        self.gh.route("GET", f"{ISSUES}/41/events", {"message": "Server Error"}, status=500)
        alarm = {"ref": f"cron:{int(T0)}", "opened_at": T0, "issue": None,
                 "stale_jobs": ["job-a"], "cron_roster": ["job-a"],
                 "recovered_at": T0 + 900,
                 "rollback_issue": {"number": 41, "repo": "tiny-terminal/brain",
                                    "closed": True, "recovery_commented": True,
                                    "close_attempted_at": T0 + 1200}}
        notice = {"repo": "tiny-terminal/brain",
                  "title": f"Teeny's cron jobs stopped running (since {health._when(T0)})",
                  "body": "stuck."}
        verdict = health._adopt_legacy_cron_notice(alarm, notice)
        self.assertEqual(verdict, "adopted")
        self.assertEqual(alarm["issue"], 41)
        self.assertTrue(alarm["rollback_close_completed"])
        self.assertEqual(len(self.gh.requests("GET", f"{ISSUES}/41/events")), 0)

    def test_an_exact_title_adoption_waits_when_events_cannot_be_read(self):
        title = f"Teeny's cron jobs stopped running (since {health._when(T0)})"
        self.gh.route("GET", ISSUES,
                      [{"number": 41, "state": "open", "title": title,
                        "user": {"login": "tiny-terminal"}, "html_url": "u41",
                        "body": "- stuck: job-a (next run was 2026-11-11T11:30:00Z)",
                        "created_at": "2026-11-11T12:10:00Z"}])
        self.gh.route("GET", f"{ISSUES}/41/events", {"message": "Server Error"}, status=500)
        record = self.rollback_record({}, handoff_unresolved=False)
        record.pop("rollback_issue")
        state = {"cron_alarm": None, "cron_pending_recovery": [record]}
        records, settled = health._drive_cron_pendings(state, T0 + 3600)
        self.assertEqual(settled, [])
        self.assertEqual(record["pending"], "notice")
        self.assertEqual(len(self.gh.requests("POST", ISSUES)), 0)
        self.assertEqual(len(self.gh.requests("POST", f"{ISSUES}/41/comments")), 0)

    def test_a_landed_recovery_comment_is_adopted_without_a_reopen(self):
        # The rollback checker posted the recovery
        # comment, its close PATCH failed, and its
        # slot cleared anyway: the issue stands open
        # and was never reopened. Adoption reads the
        # comment progress on its own, so settlement
        # retries only the close instead of posting
        # the comment a second time.
        title = f"Teeny's cron jobs stopped running (since {health._when(T0)})"
        self.gh.route("GET", ISSUES,
                      [{"number": 41, "state": "open", "title": title,
                        "user": {"login": "tiny-terminal"}, "html_url": "u41",
                        "body": "- stuck: job-a (next run was 2026-11-11T11:30:00Z)",
                        "created_at": "2026-11-11T12:10:00Z"}])
        self.gh.route("GET", f"{ISSUES}/41/events", [])
        self.gh.route("GET", f"{ISSUES}/41/comments",
                      [{"body": "Every enabled cron job is on schedule again. Closing.",
                        "user": {"login": "tiny-terminal"},
                        "created_at": "2026-11-11T12:20:00Z", "html_url": "c41"}])
        record = self.rollback_record({}, handoff_unresolved=False)
        record.pop("rollback_issue")
        state = {"cron_alarm": None, "cron_pending_recovery": [record]}
        records, settled = health._drive_cron_pendings(state, T0 + 3600)
        self.assertEqual(settled, [record])
        self.assertEqual(record["issue"], 41)
        self.assertTrue(record["recovery_commented"])
        self.assertEqual(len(self.gh.requests("POST", f"{ISSUES}/41/comments")), 0)
        self.assertEqual(len(self.gh.requests("PATCH", f"{ISSUES}/41")), 1)

    def test_a_removed_folded_job_keeps_its_notice_ambiguous(self):
        # The record's roster snapshot names both
        # `teeny.clean` and `teeny.clean-dyor` (the
        # guard publishes the second as the first);
        # the folded job has since been removed, so
        # the roster read now folds `teeny.clean`
        # only to itself. The verdict must not
        # change with that removal: the filing stays
        # unknown, since the removed job may have
        # filed it.
        slot = T0 - 1800
        entries = [("teeny.clean", slot)]
        alarm = {"cron_roster": ["teeny.clean", "teeny.clean-dyor"]}
        with mock.patch.object(health, "_cron_job_roster", lambda: {"teeny.clean"}):
            verdict = health._legacy_incident_evidence(
                entries, entries, entries, {"teeny.clean"}, T0,
                health._effective_roster(alarm))
        self.assertEqual(verdict, "unknown")
        # Without the snapshot there is no filing-time
        # identity evidence at all: the roster read
        # now must not stand in for it, so the same
        # filing stays unknown once the folded job is
        # gone — binding here was the false match,
        # since the removed job may have filed it.
        fresh = {}
        with mock.patch.object(health, "_cron_job_roster", lambda: {"teeny.clean"}):
            verdict = health._legacy_incident_evidence(
                entries, entries, entries, {"teeny.clean"}, T0,
                health._effective_roster(fresh))
        self.assertEqual(verdict, "unknown")
        # And no snapshot is cemented from that read:
        # a later look must not inherit today's roster
        # as filing-time proof.
        self.assertNotIn("cron_roster", fresh)

    def test_removal_before_any_snapshot_keeps_the_verdict_unknown(self):
        # A record opened while the roster could not
        # be read (or filed by an older checker) has
        # no snapshot. `teeny.clean-dyor` is removed
        # before this version's first look, so the
        # roster read now folds `teeny.clean` only to
        # itself. Backfilling that roster as the
        # snapshot would bind the removed job's
        # notice to `teeny.clean`; with no filing-time
        # evidence the verdict stays unknown however
        # the configured roster churns afterwards.
        slot = T0 - 1800
        entries = [("teeny.clean", slot)]
        alarm = {"opened_at": T0, "stale_jobs": ["teeny.clean"]}
        for roster_now in ({"teeny.clean"}, {"teeny.clean", "teeny.clean-dyor"}, set()):
            with mock.patch.object(health, "_cron_job_roster", lambda r=roster_now: r):
                self.assertIsNone(health._effective_roster(alarm))
                verdict = health._legacy_incident_evidence(
                    entries, entries, entries, {"teeny.clean"}, T0,
                    health._effective_roster(alarm))
            self.assertEqual(verdict, "unknown")
        self.assertNotIn("cron_roster", alarm)
        # The no-stuck-list path agrees: a body naming
        # the job verbatim binds nothing without
        # filing-time roster evidence.
        raw = {"body": "teeny.clean is stuck."}
        with mock.patch.object(health, "_cron_job_roster", lambda: {"teeny.clean"}):
            verdict = health._cron_title_evidence(
                {"opened_at": T0, "stale_jobs": ["teeny.clean"]},
                {"body": "stuck."}, raw)
        self.assertEqual(verdict, "unknown")

    def test_a_prior_model_incidents_issue_is_not_adopted(self):
        # The listing holds a same-account model
        # issue carrying this notice's title, but its
        # body names an earlier incident's first
        # failure and it was filed before this
        # incident began: the title alone must not
        # satisfy this record's checkpoint.
        notice = health._issue({"first_failed_at": T0, "failures": 2,
                                "last_error": "HTTP 401"}, 0, {})
        self.gh.route("GET", ISSUES,
                      [{"number": 41, "state": "open", "title": notice["title"],
                        "user": {"login": "tiny-terminal"}, "html_url": "u41",
                        "body": "- failing since: 2026-11-11 10:00 UTC\n",
                        "created_at": "2026-11-11T10:05:00Z"}])
        alarm = {"ref": f"outage:{int(T0)}", "opened_at": T0,
                 "first_failed_at": T0, "recovered_at": T0 + 900}
        self.assertEqual(health._adopt_existing_notice(alarm, notice), "none")
        self.assertNotIn("issue", alarm)
        # The same filing with this incident's own
        # evidence binds and is adopted.
        self.gh.route("GET", ISSUES,
                      [{"number": 41, "state": "open", "title": notice["title"],
                        "user": {"login": "tiny-terminal"}, "html_url": "u41",
                        "body": f"- failing since: {health._when(T0)}\n",
                        "created_at": "2026-11-11T12:05:00Z"}])
        self.assertEqual(health._adopt_existing_notice(alarm, notice), "adopted")
        self.assertEqual(alarm["issue"], 41)

    def test_verified_adoption_clears_the_create_refusal(self):
        # A refused retry leaves `issue_refusal`
        # beside the owed create. Once a verified
        # filing satisfies the notice obligation,
        # the refusal no longer describes the
        # record — every adoption path clears it
        # with the error, as a confirmed create
        # does — while an adoption that proves
        # nothing yet keeps it, because the notice
        # is still owed.
        refusal = "refused: held"
        notice = health._issue({"first_failed_at": T0, "failures": 2,
                                "last_error": "HTTP 401"}, 0, {})
        alarm = {"ref": f"outage:{int(T0)}", "opened_at": T0,
                 "first_failed_at": T0, "recovered_at": T0 + 900,
                 "issue_error": "not sent yet: the notice is checkpointed",
                 "issue_refusal": refusal}
        # No filing to adopt: the notice is still
        # owed, and the refusal stands.
        self.assertEqual(health._adopt_existing_notice(alarm, notice), "none")
        self.assertEqual(alarm["issue_refusal"], refusal)
        self.gh.route("GET", ISSUES,
                      [{"number": 41, "state": "open", "title": notice["title"],
                        "user": {"login": "tiny-terminal"}, "html_url": "u41",
                        "body": f"- failing since: {health._when(T0)}\n",
                        "created_at": "2026-11-11T12:05:00Z"}])
        self.assertEqual(health._adopt_existing_notice(alarm, notice), "adopted")
        self.assertEqual(alarm["issue"], 41)
        self.assertNotIn("issue_refusal", alarm)
        # The legacy cron search clears it too.
        alarm, legacy_notice = self._legacy_alarm_notice()
        alarm["issue_refusal"] = refusal
        self.gh.route("GET", ISSUES,
                      [{"number": 41, "state": "open",
                        "title": "Teeny's cron jobs stopped running (since 2026-11-11T11:30:00Z)",
                        "user": {"login": "tiny-terminal"}, "html_url": "u41",
                        "body": "- stuck: job-a (next run was 2026-11-11T11:30:00Z)",
                        "created_at": "2026-11-11T12:05:00Z"}])
        self.assertEqual(health._adopt_legacy_cron_notice(alarm, legacy_notice), "adopted")
        self.assertNotIn("issue_refusal", alarm)
        # So does the preserved rollback filing.
        record = self.rollback_record({"number": 41, "repo": "tiny-terminal/brain",
                                       "slot_opened_at": T0 + 600},
                                      issue_refusal=refusal)
        self.gh.route("GET", f"{ISSUES}/41",
                      {"number": 41, "state": "closed",
                       "title": f"Teeny's cron jobs stopped running (since {health._when(T0 + 600)})",
                       "user": {"login": "tiny-terminal"}, "html_url": "u41"})
        self.assertEqual(health._reconcile_rollback_issue(record, record["notice"]),
                         "adopted")
        self.assertNotIn("issue_refusal", record)
        # A number adopted with repository
        # evidence clears it; a provisional one
        # (no repository evidence) keeps it until
        # verification binds the issue.
        merged = {"issue_refusal": refusal}
        self.assertTrue(health._adopt_issue(
            merged, {"issue": 41, "issue_repo": "tiny-terminal/brain"}))
        self.assertNotIn("issue_refusal", merged)
        merged = {"issue_refusal": refusal}
        self.assertTrue(health._adopt_issue(merged, {"issue": 41}))
        self.assertTrue(merged["issue_repo_unverified"])
        self.assertEqual(merged["issue_refusal"], refusal)
        # Verification of the provisional adoption
        # is where its refusal clears; a
        # lane-titled stranger verifies nothing
        # and keeps it.
        alarm = {"ref": f"cron:{int(T0)}", "opened_at": T0, "issue": 41,
                 "issue_repo_unverified": True, "issue_refusal": refusal,
                 "stale_jobs": ["job-a"],
                 "notice": {"repo": "tiny-terminal/brain",
                            "op": "eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee",
                            "title": "Teeny's cron jobs stopped running (since x)",
                            "body": "stuck."}}
        self.gh.route("GET", f"{ISSUES}/41",
                      {"number": 41, "state": "open",
                       "title": "Teeny's cron jobs stopped running (since 2026-11-12 09:00 UTC)",
                       "user": {"login": "tiny-terminal"}, "html_url": "u41"})
        health._verify_adopted_issue(alarm, "cron")
        self.assertTrue(alarm["issue_repo_unverified"])
        self.assertEqual(alarm["issue_refusal"], refusal)
        self.gh.route("GET", f"{ISSUES}/41",
                      {"number": 41, "state": "open",
                       "title": "Teeny's cron jobs stopped running (since x)",
                       "user": {"login": "tiny-terminal"}, "html_url": "u41"})
        health._verify_adopted_issue(alarm, "cron")
        self.assertNotIn("issue_repo_unverified", alarm)
        self.assertNotIn("issue_refusal", alarm)

    def _filler_page(self, n=100):
        return [{"number": 1000 + i, "state": "open", "title": f"unrelated filing {i}",
                 "user": {"login": "tiny-terminal"}, "html_url": "u",
                 "body": "", "created_at": "2026-11-11T12:30:00Z"} for i in range(n)]

    def test_adoption_pages_past_the_first_hundred(self):
        # The same-incident filing sits beyond the
        # first hundred creator listings: adoption
        # pages the whole listing and adopts it
        # instead of opening a second notice.
        notice = health._issue({"first_failed_at": T0, "failures": 2,
                                "last_error": "HTTP 401"}, 0, {})
        self.gh.route("GET", ISSUES, self._filler_page(),
                      when=lambda seen: seen.query.get("page") == "1")
        self.gh.route("GET", ISSUES,
                      [{"number": 41, "state": "open", "title": notice["title"],
                        "user": {"login": "tiny-terminal"}, "html_url": "u41",
                        "body": f"- failing since: {health._when(T0)}\n",
                        "created_at": "2026-11-11T12:05:00Z"}],
                      when=lambda seen: seen.query.get("page") == "2")
        alarm = {"ref": f"outage:{int(T0)}", "opened_at": T0,
                 "first_failed_at": T0, "recovered_at": T0 + 900}
        self.assertEqual(health._adopt_existing_notice(alarm, notice), "adopted")
        self.assertEqual(alarm["issue"], 41)
        pages = [r.query.get("page") for r in self.gh.requests("GET", ISSUES)]
        self.assertIn("2", pages)

    def test_an_incomplete_adoption_listing_stays_pending(self):
        # Page two cannot be read: the listing is
        # incomplete, so absence is unproven and
        # the record stays pending instead of a
        # duplicate notice being opened.
        notice = health._issue({"first_failed_at": T0, "failures": 2,
                                "last_error": "HTTP 401"}, 0, {})
        self.gh.route("GET", ISSUES, self._filler_page(),
                      when=lambda seen: seen.query.get("page") == "1")
        self.gh.route("GET", ISSUES, {"message": "Server Error"}, status=500,
                      when=lambda seen: seen.query.get("page") == "2")
        alarm = {"ref": f"outage:{int(T0)}", "opened_at": T0,
                 "first_failed_at": T0, "recovered_at": T0 + 900}
        self.assertEqual(health._adopt_existing_notice(alarm, notice), "unreadable")
        self.assertNotIn("issue", alarm)

    def _legacy_alarm_notice(self):
        alarm = {"ref": f"cron:{int(T0)}", "opened_at": T0, "issue": None,
                 "stale_jobs": ["job-a"], "cron_roster": ["job-a"],
                 "recovered_at": T0 + 900,
                 "rollback_issue": {"number": 41, "repo": "tiny-terminal/brain",
                                    "closed": True, "recovery_commented": True,
                                    "close_attempted_at": T0 + 1200}}
        notice = {"repo": "tiny-terminal/brain",
                  "title": f"Teeny's cron jobs stopped running (since {health._when(T0)})",
                  "body": "stuck."}
        return alarm, notice

    def test_legacy_adoption_pages_past_the_first_hundred(self):
        # The bound legacy filing sits on page
        # two: legacy adoption pages the whole
        # creator listing and adopts it.
        alarm, notice = self._legacy_alarm_notice()
        self.gh.route("GET", ISSUES, self._filler_page(),
                      when=lambda seen: seen.query.get("page") == "1")
        self.gh.route("GET", ISSUES,
                      [{"number": 41, "state": "open",
                        "title": "Teeny's cron jobs stopped running (since 2026-11-11T11:30:00Z)",
                        "user": {"login": "tiny-terminal"}, "html_url": "u41",
                        "body": "- stuck: job-a (next run was 2026-11-11T11:30:00Z)",
                        "created_at": "2026-11-11T12:05:00Z"}],
                      when=lambda seen: seen.query.get("page") == "2")
        self.assertEqual(health._adopt_legacy_cron_notice(alarm, notice), "adopted")
        self.assertEqual(alarm["issue"], 41)

    def test_an_incomplete_legacy_listing_stays_pending(self):
        # Page two cannot be read: legacy adoption
        # proves no absence and stays pending.
        alarm, notice = self._legacy_alarm_notice()
        self.gh.route("GET", ISSUES, self._filler_page(),
                      when=lambda seen: seen.query.get("page") == "1")
        self.gh.route("GET", ISSUES, {"message": "Server Error"}, status=500,
                      when=lambda seen: seen.query.get("page") == "2")
        self.assertEqual(health._adopt_legacy_cron_notice(alarm, notice), "unreadable")
        self.assertIsNone(alarm["issue"])

    def test_a_same_minute_model_filing_from_an_earlier_incident_does_not_bind(self):
        # Two incidents start inside one minute: the
        # first fails at 12:00:10 and its notice is
        # filed at 12:00:40; a brief recovery ends
        # it and the second fails at 12:00:50. Both
        # bodies carry `12:00 UTC`, so the minute
        # alone cannot tell the filings apart — the
        # filing moment can: a notice GitHub
        # recorded before this incident's first
        # failure is not this incident's.
        alarm = {"opened_at": T0 + 50, "first_failed_at": T0 + 50}
        body = f"- failing since: {health._when(T0 + 50)}\n"
        verdict = health._model_title_evidence(
            alarm, {}, {"body": body, "created_at": "2026-11-11T12:00:40Z"})
        self.assertEqual(verdict, "unknown")
        verdict = health._model_title_evidence(
            alarm, {}, {"body": body, "created_at": "2026-11-11T11:54:00Z"})
        self.assertEqual(verdict, "other")
        verdict = health._model_title_evidence(
            alarm, {}, {"body": body, "created_at": "2026-11-11T12:00:55Z"})
        self.assertEqual(verdict, "bound")
        # A verified operation marker stays
        # authoritative over the filing moment.
        marker = hashlib.sha256(f"outage:{int(T0 + 50)}".encode()).hexdigest()[:32]
        verdict = health._model_title_evidence(
            alarm, {}, {"body": body + f"<!-- oa-op:{marker} -->\n",
                        "created_at": "2026-11-11T12:00:40Z"})
        self.assertEqual(verdict, "bound")

    def test_a_same_minute_successor_filing_past_the_recovery_limit_does_not_bind(self):
        # Incident A fails at 12:00:05 and recovers at
        # 12:00:40 with its notice unsent; a successor
        # starting at 12:00:50 shares the minute-level
        # title and failing-since line. The successor
        # first files at 13:05, past A's recovery
        # limit: the minute match is timestamp-only
        # evidence, so it must not bind the
        # successor's filing to A. A's own marker
        # still binds past the limit, and a marker
        # for a different incident proves "other"
        # instead of falling back to the minute.
        alarm = {"opened_at": T0 + 5, "first_failed_at": T0 + 5,
                 "recovered_at": T0 + 40}
        body = f"- failing since: {health._when(T0 + 5)}\n"
        verdict = health._model_title_evidence(
            alarm, {}, {"body": body, "created_at": "2026-11-11T13:05:00Z"})
        self.assertEqual(verdict, "other")
        verdict = health._model_title_evidence(
            alarm, {}, {"body": body, "created_at": "2026-11-11T12:30:00Z"})
        self.assertEqual(verdict, "bound")
        marker = hashlib.sha256(f"outage:{int(T0 + 5)}".encode()).hexdigest()[:32]
        verdict = health._model_title_evidence(
            alarm, {}, {"body": body + f"<!-- oa-op:{marker} -->\n",
                        "created_at": "2026-11-11T13:05:00Z"})
        self.assertEqual(verdict, "bound")
        foreign = hashlib.sha256(f"outage:{int(T0 + 50)}".encode()).hexdigest()[:32]
        verdict = health._model_title_evidence(
            alarm, {}, {"body": body + f"<!-- oa-op:{foreign} -->\n",
                        "created_at": "2026-11-11T12:30:00Z"})
        self.assertEqual(verdict, "other")

    def test_a_filing_a_sibling_incident_also_fits_binds_to_neither(self):
        # Incident A fails at 12:00:05 and recovers at
        # 12:00:40 with its notice unsent; a successor
        # B fails at 12:00:50, inside the same minute,
        # and is still live. A filing at 12:30 fits
        # A's recovery limit and B's window alike, so
        # timestamp evidence binds it to neither: the
        # verdict is unknown, not bound to A. A's own
        # marker still binds past that doubt.
        alarm = {"opened_at": T0 + 5, "first_failed_at": T0 + 5,
                 "recovered_at": T0 + 40}
        sibling = {"ref": f"outage:{int(T0 + 50)}", "opened_at": T0 + 50,
                   "first_failed_at": T0 + 50}
        body = f"- failing since: {health._when(T0 + 5)}\n"
        verdict = health._model_title_evidence(
            alarm, {}, {"body": body, "created_at": "2026-11-11T12:30:00Z"},
            [sibling])
        self.assertEqual(verdict, "unknown")
        verdict = health._model_title_evidence(
            alarm, {}, {"body": body, "created_at": "2026-11-11T12:30:00Z"})
        self.assertEqual(verdict, "bound")
        marker = hashlib.sha256(f"outage:{int(T0 + 5)}".encode()).hexdigest()[:32]
        verdict = health._model_title_evidence(
            alarm, {}, {"body": body + f"<!-- oa-op:{marker} -->\n",
                        "created_at": "2026-11-11T12:30:00Z"}, [sibling])
        self.assertEqual(verdict, "bound")
        # A sibling whose recovery limit the filing
        # passes fits nothing: with this incident
        # recovering later, a filing past the
        # sibling's limit but inside this incident's
        # binds here — while the still-live sibling
        # keeps the same filing ambiguous.
        later = {"opened_at": T0 + 5, "first_failed_at": T0 + 5,
                 "recovered_at": T0 + 1800}
        settled = {**sibling, "recovered_at": T0 + 55}
        verdict = health._model_title_evidence(
            later, {}, {"body": body, "created_at": "2026-11-11T13:05:00Z"},
            [settled])
        self.assertEqual(verdict, "bound")
        verdict = health._model_title_evidence(
            later, {}, {"body": body, "created_at": "2026-11-11T13:05:00Z"},
            [sibling])
        self.assertEqual(verdict, "unknown")

    def test_oa_op_prose_in_a_body_is_not_another_incidents_marker(self):
        # A notice body can quote a last-error line
        # that mentions "oa-op:" as prose. Only a
        # whole <!-- oa-op:... --> marker proves a
        # filing is another incident's; the prose
        # leaves the minute evidence to decide.
        alarm = {"opened_at": T0 + 5, "first_failed_at": T0 + 5,
                 "recovered_at": T0 + 40}
        body = (f"- failing since: {health._when(T0 + 5)}\n"
                "- last error: oa-op:deadbeef was refused\n")
        verdict = health._model_title_evidence(
            alarm, {}, {"body": body, "created_at": "2026-11-11T12:30:00Z"})
        self.assertEqual(verdict, "bound")

    def test_a_malformed_marker_like_text_is_not_an_operation_identity(self):
        # Only identities in the hand's grammar —
        # 8 to 64 lowercase hex — are operation
        # markers. Marker-like text outside it (a
        # quoted command, an uppercase or oversized
        # string) carries no identity: it must not
        # prove another incident's filing, and the
        # legacy minute evidence decides instead.
        # A well-formed foreign identity still
        # proves "other".
        alarm = {"opened_at": T0 + 5, "first_failed_at": T0 + 5,
                 "recovered_at": T0 + 40}
        minute = f"- failing since: {health._when(T0 + 5)}\n"
        for malformed in ("XYZ-not-hex!", "ABCDEF0123456789", "abc123",
                          "a" * 65, "ghijklmnop"):
            body = minute + f"<!-- oa-op:{malformed} -->\n"
            self.assertEqual(health._oa_ops(body), set())
            verdict = health._model_title_evidence(
                alarm, {}, {"body": body, "created_at": "2026-11-11T12:30:00Z"})
            self.assertEqual(verdict, "bound", malformed)
        foreign = hashlib.sha256(f"outage:{int(T0 + 50)}".encode()).hexdigest()[:32]
        verdict = health._model_title_evidence(
            alarm, {}, {"body": minute + f"<!-- oa-op:{foreign} -->\n",
                        "created_at": "2026-11-11T12:30:00Z"})
        self.assertEqual(verdict, "other")

    def test_the_adoption_scan_checks_past_an_ambiguous_filing_for_the_marker(self):
        # The listing's first exact-title filing
        # fits a same-minute sibling as well as
        # this incident, so it proves neither; a
        # later filing carries this incident's
        # exact operation marker, which binds
        # authoritatively. The scan must keep the
        # ambiguous candidate and look on instead
        # of leaving the record pending on the
        # first entry — and without the marked
        # filing, the ambiguous one alone leaves
        # the notice pending, never adopted.
        alarm = {"ref": f"outage:{int(T0 + 5)}", "opened_at": T0 + 5,
                 "first_failed_at": T0 + 5, "recovered_at": T0 + 40}
        sibling = {"ref": f"outage:{int(T0 + 50)}", "opened_at": T0 + 50,
                   "first_failed_at": T0 + 50}
        notice = health._issue({"first_failed_at": T0 + 5, "failures": 2,
                                "last_error": "HTTP 401"}, 0, {})
        marker = hashlib.sha256(f"outage:{int(T0 + 5)}".encode()).hexdigest()[:32]
        ambiguous = {"number": 42, "state": "open", "title": notice["title"],
                     "user": {"login": "tiny-terminal"}, "html_url": "u42",
                     "body": f"- failing since: {health._when(T0 + 5)}\n",
                     "created_at": "2026-11-11T12:30:00Z"}
        marked = {"number": 43, "state": "closed", "title": notice["title"],
                  "user": {"login": "tiny-terminal"}, "html_url": "u43",
                  "body": f"- failing since: {health._when(T0 + 5)}\n"
                          f"<!-- oa-op:{marker} -->\n",
                  "created_at": "2026-11-11T12:10:00Z"}
        self.gh.route("GET", ISSUES, [ambiguous, marked])
        self.assertEqual(
            health._adopt_existing_notice(alarm, notice, [sibling]), "adopted")
        self.assertEqual(alarm["issue"], 43)
        alarm.pop("issue")
        self.gh.route("GET", ISSUES, [ambiguous])
        self.assertEqual(
            health._adopt_existing_notice(alarm, notice, [sibling]), "unreadable")
        self.assertNotIn("issue", alarm)

    def test_sibling_evidence_survives_the_siblings_alarm_clearing(self):
        # A sibling incident that already settled
        # leaves the slot and the pending list,
        # but its filing evidence did not change:
        # the settled history keeps it known, so
        # a same-minute filing inside its window
        # still binds to neither incident instead
        # of binding here on the empty slot. And
        # where a rollback recovered this record
        # in a state with no history at all, the
        # empty slot is no proof either:
        # timestamp-only evidence stays unknown,
        # while this incident's marker still binds.
        alarm = {"ref": f"outage:{int(T0 + 5)}", "opened_at": T0 + 5,
                 "first_failed_at": T0 + 5, "recovered_at": T0 + 1800}
        sibling = {"ref": f"outage:{int(T0 + 50)}", "opened_at": T0 + 50,
                   "first_failed_at": T0 + 50, "recovered_at": T0 + 55}
        body = f"- failing since: {health._when(T0 + 5)}\n"
        raw = {"body": body, "created_at": "2026-11-11T12:30:00Z"}
        state = {"alarm": None, "pending_recovery": [],
                 "model_history": [sibling]}
        siblings = health._model_sibling_evidence(state, alarm)
        self.assertEqual(health._model_title_evidence(alarm, {}, raw, siblings),
                         "unknown")
        rolled = {**alarm, "recovered_by": True}
        self.assertIsNone(health._model_sibling_evidence(
            {"alarm": None, "pending_recovery": []}, rolled))
        self.assertEqual(health._model_title_evidence(rolled, {}, raw, None),
                         "unknown")
        marker = hashlib.sha256(f"outage:{int(T0 + 5)}".encode()).hexdigest()[:32]
        marked = {"body": body + f"<!-- oa-op:{marker} -->\n",
                  "created_at": "2026-11-11T12:30:00Z"}
        self.assertEqual(health._model_title_evidence(rolled, {}, marked, None),
                         "bound")
        # Settling remembers the incident once,
        # bounded, with the moments evidence needs.
        health._remember_model_incidents(state, [sibling, sibling])
        self.assertEqual(state["model_history"], [sibling])

    def test_a_ledger_outage_does_not_overwrite_an_uncertain_create(self):
        # A cron create whose reply was lost stands
        # `uncertain`; the next check cannot read the
        # hand's ledger and answers `open_not_sent`
        # with `ledger_unavailable`. That retry sent
        # nothing, but it proves nothing about the
        # first attempt: the uncertainty stands, so
        # recovery reconciles the saved operation
        # instead of taking the adoption path.
        alarm = {"ref": f"cron:{int(T0)}", "opened_at": T0,
                 "issue_error": "uncertain: GitHub may have accepted it; the next check reconciles it",
                 "notice": {"repo": "tiny-terminal/brain", "title": "t", "body": "b",
                            "op": "aaaaaaaaaaaaaaaa"}}
        with mock.patch.object(health.gh, "open_issue",
                               return_value={"open_not_sent": True,
                                             "ledger_unavailable": True}):
            health._open_issue(alarm, alarm["notice"])
        self.assertTrue(alarm["issue_error"].startswith("uncertain"))

    def test_history_without_watch_coverage_does_not_rule_out_a_rollback_sibling(self):
        # The older checker preserves `model_history`
        # without recording the incidents it clears:
        # an unrelated entry is no proof the rollback
        # interval is covered. A rollback-recovered
        # record beside such a history keeps its
        # timestamp-only match unresolved, while a
        # watch reaching from before the incident
        # opened lets the history speak.
        alarm = {"ref": f"outage:{int(T0 + 5)}", "opened_at": T0 + 5,
                 "first_failed_at": T0 + 5, "recovered_at": T0 + 1800,
                 "recovered_by": True}
        unrelated = {"ref": f"outage:{int(T0 - 7200)}", "opened_at": T0 - 7200,
                     "first_failed_at": T0 - 7200, "recovered_at": T0 - 7100}
        state = {"alarm": None, "pending_recovery": [],
                 "model_history": [unrelated]}
        self.assertIsNone(health._model_sibling_evidence(state, alarm))
        watched = {**state, "model_history_watch": [T0 - 8000, T0 + 1900]}
        self.assertIsNotNone(health._model_sibling_evidence(watched, alarm))

    def test_a_rollback_inside_the_coverage_gap_restarts_the_watch(self):
        # The older checker runs between two newer
        # checks: it clears a sibling incident while
        # preserving the watch and its mark. The next
        # newer check must not extend that watch over
        # the rollback interval — the saved mark no
        # longer matches the state the rollback
        # saved, so the watch restarts and the
        # history is not treated as complete: a
        # rollback-recovered record's timestamp-only
        # match stays unresolved.
        sibling = {"ref": f"outage:{int(T0 + 5)}", "opened_at": T0 + 5,
                   "first_failed_at": T0 + 5}
        state = {"alarm": sibling, "pending_recovery": [], "failures": 2,
                 "first_failed_at": T0 + 5, "last_ok_at": T0 - 60,
                 "last_error": "HTTP 401", "model_history": [],
                 "model_history_watch": [T0 - 8000, T0 + 100]}
        state["model_history_watch_mark"] = health._model_watch_mark(state)
        # An uninterrupted interval keeps the watch:
        # the pinned job runs every 900 seconds, so an
        # on-time check 900 seconds after the last
        # stamp extends the coverage instead of
        # restarting it.
        health._stamp_model_watch(state, T0 + 1000)
        self.assertEqual(state["model_history_watch"], [T0 - 8000, T0 + 1000])
        # The rollback settles the sibling and resets
        # the streak, preserving watch and mark. The
        # next check stands inside the coverage gap,
        # but the saved mark no longer matches the
        # state the rollback saved: that fingerprint
        # change alone restarts the watch.
        state.update(alarm=None, failures=0, first_failed_at=None,
                     last_ok_at=T0 + 1100, last_error=None)
        health._stamp_model_watch(state, T0 + 1300)
        self.assertEqual(state["model_history_watch"], [T0 + 1300, T0 + 1300])
        recovered = {**sibling, "recovered_at": T0 + 1200, "recovered_by": True}
        self.assertIsNone(health._model_sibling_evidence(state, recovered))

    def test_a_missed_check_gap_restarts_the_watch_even_with_a_matching_mark(self):
        # The mark matches, so no writer the mark can
        # see saved in between — but the gap is longer
        # than one pinned interval plus its slack: a
        # check was missed, and the interval cannot
        # read as covered on the mark alone.
        state = {"alarm": None, "pending_recovery": [], "failures": 0,
                 "first_failed_at": None, "last_ok_at": T0,
                 "last_error": None, "model_history": [],
                 "model_history_watch": [T0 - 8000, T0 + 100]}
        state["model_history_watch_mark"] = health._model_watch_mark(state)
        # Two pinned intervals pass with no check.
        health._stamp_model_watch(state, T0 + 100 + 1801)
        self.assertEqual(state["model_history_watch"], [T0 + 1901, T0 + 1901])

    def test_recovery_leaves_a_same_minute_successors_issue_unpatched(self):
        # The recovery path end to end: incident A
        # recovers with its notice checkpointed
        # unsent; successor B, live in the slot,
        # fails inside A's minute and its filing
        # at 12:30 fits both incidents. Settlement
        # must not adopt B's issue as A's, must
        # not close or comment on it, and must
        # keep A's notice pending — the filing
        # binds to neither on timestamp evidence.
        notice = health._issue({"first_failed_at": T0 + 5, "failures": 2,
                                "last_error": "HTTP 401"}, 0, {})
        alarm = {"ref": f"outage:{int(T0 + 5)}", "opened_at": T0 + 5,
                 "first_failed_at": T0 + 5, "failures": 2, "last_error": "HTTP 401",
                 "issue": None, "recovered_at": T0 + 40, "recovered_by": True,
                 "issue_error": "not sent yet: the notice is checkpointed and its create is owed",
                 "notice": {**notice, "op": "cccccccccccccccccccccccccccccccc"}}
        state = {"failures": 0, "first_failed_at": None, "last_error": None,
                 "model_history": [],
                 "alarm": {"ref": f"outage:{int(T0 + 50)}", "opened_at": T0 + 50,
                           "first_failed_at": T0 + 50}}
        self.gh.route("GET", ISSUES,
                      [{"number": 42, "state": "open", "title": notice["title"],
                        "user": {"login": "tiny-terminal"}, "html_url": "u42",
                        "body": f"- failing since: {health._when(T0 + 5)}\n",
                        "created_at": "2026-11-11T12:30:00Z"}])
        with mock.patch.object(health.gh, "open_issue",
                               return_value={"open_not_sent": True}) as reconcile:
            self.assertFalse(health._settle_model_record(state, alarm, T0 + 1800, 0, {}))
        # Settlement asks the hand read-only, exactly
        # once: a live create here would publish A's
        # notice over B's filing, and the mock would
        # have hidden it.
        reconcile.assert_called_once()
        self.assertIs(reconcile.call_args.args[0]["reconcile_only"], True)
        self.assertEqual(alarm["pending"], "notice")
        self.assertIsNone(alarm.get("issue"))
        self.assertEqual(self.gh.requests("PATCH"), [])
        self.assertEqual(self.gh.requests("POST"), [])

    def test_an_oversized_sidecar_stamp_is_skipped_without_aborting_the_restore(self):
        # A sidecar stamp with hundreds of digits
        # overflows the float conversion inside the
        # usability check: the record is malformed
        # and skipped, never a crash that loses the
        # valid record beside it.
        self.assertFalse(health._usable_stamp(10 ** 400))
        self.assertEqual(health._settled_refs({"settled_refs": {"a": 10 ** 400, "b": T0}}),
                         {"b": float(T0)})
        self.sidecar({"model": [
            {"ref": f"outage:{T0}", "opened_at": 10 ** 400, "issue_error": "refused"},
            {"ref": f"outage:{T0 + 60}", "opened_at": T0 + 60, "recovered_at": T0 + 120,
             "issue": 42, "issue_error": "the close was not confirmed", "pending": "close"}],
            "cron": []})
        state = health.load()
        self.assertEqual([r["ref"] for r in state["pending_recovery"]], [f"outage:{T0 + 60}"])

    def test_a_folded_job_added_and_removed_after_opening_keeps_its_notice_ambiguous(self):
        # The snapshot at opening names only
        # `teeny.clean`. `teeny.clean-dyor` is added
        # afterwards, observed by a later check, and
        # removed before reconciliation: opening
        # snapshot and roster-now both omit it, but
        # the record's observed rosters do not, so
        # its notice stays ambiguous instead of
        # binding to `teeny.clean` after the
        # removal. An unreadable roster-now proves
        # nothing either.
        slot = T0 - 1800
        entries = [("teeny.clean", slot)]
        alarm = {"cron_roster": ["teeny.clean"]}
        with mock.patch.object(health, "_cron_job_roster",
                               lambda: {"teeny.clean", "teeny.clean-dyor"}):
            self.assertEqual(health._effective_roster(alarm),
                             {"teeny.clean", "teeny.clean-dyor"})
        with mock.patch.object(health, "_cron_job_roster", lambda: {"teeny.clean"}):
            verdict = health._legacy_incident_evidence(
                entries, entries, entries, {"teeny.clean"}, T0,
                health._effective_roster(alarm))
        self.assertEqual(verdict, "unknown")
        with mock.patch.object(health, "_cron_job_roster", lambda: None):
            self.assertIsNone(health._effective_roster(alarm))

    def test_a_lost_comment_reply_is_found_on_a_later_page(self):
        # The recovery comment landed but sits past
        # the first hundred comments, and the second
        # page first cannot be read: the retry waits
        # on the incomplete read, then finds the
        # comment on page two instead of posting it
        # again.
        record = {"ref": f"cron:{int(T0)}", "opened_at": T0, "issue": 41,
                  "repo": "tiny-terminal/brain", "stale_jobs": ["job-a"],
                  "recovered_at": T0 + 900, "alarm_noted": True}
        self.gh.route("GET", f"{ISSUES}/41",
                      {"number": 41, "state": "open",
                       "title": f"Teeny's cron jobs stopped running (since {health._when(T0)})",
                       "user": {"login": "tiny-terminal"}, "html_url": "u41",
                       "updated_at": "2026-11-11T12:05:00Z"})
        state = {"cron_alarm": None, "cron_pending_recovery": [record]}
        self.gh.route("POST", f"{ISSUES}/41/comments", {"message": "reply lost"}, status=500)
        records, settled = health._drive_cron_pendings(state, T0 + 1800)
        self.assertEqual(settled, [])
        body = self.gh.requests("POST", f"{ISSUES}/41/comments")[0].json()["body"]
        fillers = [{"body": f"note {n}", "user": {"login": "tiny-terminal"},
                    "created_at": "2026-11-11T12:06:00Z", "html_url": f"c{n}"} for n in range(100)]
        self.gh.route("GET", f"{ISSUES}/41/comments", fillers,
                      when=lambda seen: seen.query.get("page") == "1")
        self.gh.route("GET", f"{ISSUES}/41/comments", {"message": "Server Error"}, status=500,
                      when=lambda seen: seen.query.get("page") == "2")
        records, settled = health._drive_cron_pendings(state, T0 + 2700)
        self.assertEqual(settled, [])
        self.assertEqual(len(self.gh.requests("POST", f"{ISSUES}/41/comments")), 1)
        self.gh.route("GET", f"{ISSUES}/41/comments",
                      [{"body": body, "user": {"login": "tiny-terminal"},
                        "created_at": "2026-11-11T12:05:00Z", "html_url": "c41"}],
                      when=lambda seen: seen.query.get("page") == "2")
        self.gh.route("GET", f"{ISSUES}/41",
                      {"number": 41, "state": "open",
                       "title": f"Teeny's cron jobs stopped running (since {health._when(T0)})",
                       "user": {"login": "tiny-terminal"}, "html_url": "u41",
                       "updated_at": "2026-11-11T12:05:00Z"})
        self.gh.route("PATCH", f"{ISSUES}/41", {"number": 41, "state": "closed", "title": f"Teeny's cron jobs stopped running (since {health._when(T0)})", "closed_at": "2026-11-11T12:15:00Z", "html_url": "u41"})
        records, settled = health._drive_cron_pendings(state, T0 + 3600)
        self.assertEqual(settled, [record])
        self.assertEqual(len(self.gh.requests("POST", f"{ISSUES}/41/comments")), 1)
        self.assertEqual(len(self.gh.requests("PATCH", f"{ISSUES}/41")), 1)

    def test_a_guard_styled_recovery_comment_is_read_back_by_its_marker(self):
        # The recovery comment names a still-stale
        # job `teeny.dyor`; the guard's house style
        # drops `dyor` from the words GitHub holds.
        # The marker survives, so the lost reply is
        # read back instead of posted a second time.
        record = {"ref": f"cron:{int(T0)}", "opened_at": T0, "issue": 41,
                  "repo": "tiny-terminal/brain", "stale_jobs": ["job-a"],
                  "recovered_at": T0 + 900, "alarm_noted": True}
        self.gh.route("GET", f"{ISSUES}/41",
                      {"number": 41, "state": "open",
                       "title": f"Teeny's cron jobs stopped running (since {health._when(T0)})",
                       "user": {"login": "tiny-terminal"}, "html_url": "u41",
                       "updated_at": "2026-11-11T12:05:00Z"})
        state = {"cron_alarm": None, "cron_pending_recovery": [record]}
        self.gh.route("POST", f"{ISSUES}/41/comments", {"message": "reply lost"}, status=500)
        records, settled = health._drive_cron_pendings(state, T0 + 1800, still_stale=["teeny.dyor"])
        self.assertEqual(settled, [])
        posted = self.gh.requests("POST", f"{ISSUES}/41/comments")[0].json()["body"]
        self.assertNotIn("dyor", posted)
        self.assertIn("health-recovery:", posted)
        self.gh.route("GET", f"{ISSUES}/41/comments",
                      [{"body": posted, "user": {"login": "tiny-terminal"},
                        "created_at": "2026-11-11T12:05:00Z", "html_url": "c41"}])
        self.gh.route("GET", f"{ISSUES}/41",
                      {"number": 41, "state": "open",
                       "title": f"Teeny's cron jobs stopped running (since {health._when(T0)})",
                       "user": {"login": "tiny-terminal"}, "html_url": "u41",
                       "updated_at": "2026-11-11T12:05:00Z"})
        self.gh.route("PATCH", f"{ISSUES}/41", {"number": 41, "state": "closed", "title": f"Teeny's cron jobs stopped running (since {health._when(T0)})", "closed_at": "2026-11-11T12:15:00Z", "html_url": "u41"})
        records, settled = health._drive_cron_pendings(state, T0 + 3600, still_stale=["teeny.dyor"])
        self.assertEqual(settled, [record])
        self.assertEqual(len(self.gh.requests("POST", f"{ISSUES}/41/comments")), 1)
        self.assertEqual(len(self.gh.requests("PATCH", f"{ISSUES}/41")), 1)

    def test_a_handed_off_comment_attempt_is_read_back_not_reposted(self):
        # The slot's comment landed but its reply
        # was lost, so no close was attempted. The
        # handoff carries the attempt moment with
        # its body, and the adopting record reads
        # the comment back instead of posting again.
        body = "Every enabled cron job is on schedule again. Closing."
        title = f"Teeny's cron jobs stopped running (since {health._when(T0 + 600)})"
        self.gh.route("GET", f"{ISSUES}/41",
                      {"number": 41, "state": "open", "title": title,
                       "user": {"login": "tiny-terminal"}, "html_url": "u41",
                       "updated_at": "2026-11-11T12:10:00Z"})
        self.gh.route("GET", f"{ISSUES}/41/events", [])
        self.gh.route("GET", f"{ISSUES}/41/comments",
                      [{"body": body, "user": {"login": "tiny-terminal"},
                        "created_at": "2026-11-11T12:20:00Z", "html_url": "c41"}])
        self.gh.route("PATCH", f"{ISSUES}/41", {"number": 41, "state": "closed", "title": title, "closed_at": "2026-11-11T12:15:00Z", "html_url": "u41"})
        record = self.rollback_record(
            {"number": 41, "repo": "tiny-terminal/brain", "slot_opened_at": T0 + 600})
        slot = {"ref": f"cron:{int(T0 + 600)}", "opened_at": T0 + 600,
                "issue": 41, "repo": "tiny-terminal/brain", "stale_jobs": ["job-a"],
                "recovery_comment_body": body, "recovery_comment_attempted_at": T0 + 1100}
        state = {"cron_alarm": slot, "cron_pending_recovery": [record]}
        records, settled = health._drive_cron_pendings(state, T0 + 1800)
        self.assertEqual(settled, [])
        self.assertEqual(record["rollback_issue"]["recovery_comment_attempted_at"], T0 + 1100)
        self.assertNotIn("recovery_commented", record["rollback_issue"])
        state["cron_alarm"] = None
        records, settled = health._drive_cron_pendings(state, T0 + 3600)
        self.assertEqual(settled, [record])
        self.assertEqual(len(self.gh.requests("POST", f"{ISSUES}/41/comments")), 0)
        self.assertEqual(len(self.gh.requests("PATCH", f"{ISSUES}/41")), 1)

    def test_a_saved_record_without_a_slot_opening_drops_its_rollback_issue(self):
        # A record saved before the preserved
        # evidence carried the slot's opening
        # moment: the standing slot is its
        # successor (this record recovered before
        # the slot opened), so loading drops the
        # preserved issue with the handoff instead
        # of letting the later issue settle this
        # earlier record on title shape alone.
        (self.root / "state" / "health.json").write_text(json.dumps({
            "failures": 0, "first_failed_at": None, "last_ok_at": None, "last_error": None,
            "alarm": None, "pending_recovery": [],
            "cron_alarm": {"ref": f"cron:{int(T0 + 1800)}", "opened_at": T0 + 1800,
                           "issue": 41, "repo": "tiny-terminal/brain"},
            "cron_pending_recovery": [
                {"ref": f"cron:{int(T0)}", "opened_at": T0, "issue": None,
                 "stale_jobs": ["job-a"], "handoff_unresolved": True,
                 "recovered_at": T0 + 900, "alarm_noted": True,
                 "issue_error": "refused: the daily issue cap is spent",
                 "rollback_issue": {"number": 41, "repo": "tiny-terminal/brain"},
                 "notice": {"repo": "tiny-terminal/brain",
                            "op": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
                            "title": f"Teeny's cron jobs stopped running (since {health._when(T0)})",
                            "body": "stuck."}}]}))
        state = health.load()
        (record,) = state["cron_pending_recovery"]
        self.assertNotIn("handoff_unresolved", record)
        self.assertNotIn("rollback_issue", record)

    def test_a_later_incidents_issue_does_not_settle_an_earlier_record(self):
        # The pending record recovered before the
        # legacy slot alarm (no job list) opened: the
        # records prove separate incidents on the
        # timestamps alone, so the handoff resolves as
        # a successor, the slot's issue is never read
        # for adoption, and the earlier record files
        # its own notice.
        self.gh.route("POST", ISSUES, {"number": 42, "html_url": "u42"}, status=201)
        self.gh.route("POST", f"{ISSUES}/42/comments", {"id": 7, "html_url": "c42"}, status=201)
        self.gh.route("PATCH", f"{ISSUES}/42", {"number": 42, "state": "closed", "html_url": "u42"})
        record = {"ref": f"cron:{int(T0)}", "opened_at": T0, "issue": None,
                  "stale_jobs": ["job-a"], "handoff_unresolved": True,
                  "recovered_at": T0 + 900, "alarm_noted": True,
                  "issue_error": "refused: the daily issue cap is spent",
                  "notice": {"repo": "tiny-terminal/brain",
                             "op": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
                             "title": f"Teeny's cron jobs stopped running (since {health._when(T0)})",
                             "body": "stuck."}}
        slot = {"ref": f"cron:{int(T0 + 1800)}", "opened_at": T0 + 1800,
                "issue": 41, "repo": "tiny-terminal/brain"}
        self.assertEqual(health._cron_handoff(record, slot), "successor")
        state = {"cron_alarm": slot, "cron_pending_recovery": [record]}
        records, settled = health._drive_cron_pendings(state, T0 + 3600)
        self.assertEqual(settled, [record])
        self.assertNotIn("handoff_unresolved", record)
        self.assertNotIn("rollback_issue", record)
        self.assertEqual(len(self.gh.requests("GET", f"{ISSUES}/41")), 0)
        self.assertEqual(len(self.gh.requests("POST", ISSUES)), 1)

    def test_a_cron_successor_does_not_inherit_the_predecessors_notice(self):
        # The predecessor's job ran after it opened
        # (the older checker saw it healthy with the
        # slot empty and recorded no recovery) and is
        # stuck again: continuity says successor, so
        # the predecessor retires as recovered work
        # and the stuck job raises a fresh alarm
        # instead of reusing the old notice and ref.
        (self.root / "state" / "health.json").write_text(json.dumps({
            "failures": 0, "first_failed_at": None, "last_ok_at": None, "last_error": None,
            "alarm": None, "pending_recovery": [], "cron_alarm": None,
            "cron_pending_recovery": [{"ref": f"cron:{int(T0 - 7200)}", "opened_at": T0 - 7200,
                                       "issue": None, "stale_jobs": ["teeny.mail-inbound"],
                                       "issue_error": "not sent yet: owed",
                                       "notice": {"repo": "tiny-terminal/brain",
                                                  "op": "ffffffffffffffffffffffffffffffff",
                                                  "title": "Teeny's cron jobs stopped running",
                                                  "body": "stuck."}}]}))
        self.storage([("j1", "teeny.mail-inbound", -4500, True)])
        db = sqlite3.connect(self.root / "brain" / "storage.db")
        db.execute("insert into docs (coll, id, body) values ('cron.runs', 'r1', ?)",
                   (json.dumps({"job_id": "j1", "status": "ok",
                                "started_ms": int((T0 - 3600) * 1000),
                                "finished_ms": int((T0 - 3500) * 1000), "seq": 1}),))
        db.commit()
        db.close()
        out = health.check()
        self.assertEqual(out["cron_alarm"], "raised")
        state = self.state()
        self.assertEqual(state["cron_alarm"]["ref"], f"cron:{int(T0)}")
        (predecessor,) = state["cron_pending_recovery"]
        self.assertEqual(predecessor["ref"], f"cron:{int(T0 - 7200)}")
        self.assertIsNotNone(predecessor["recovered_at"])

    def test_cron_recovery_wording_never_claims_full_recovery_over_stale_jobs(self):
        # A disjoint stale set: this alarm's jobs
        # recovered while another job is still stale.
        # The close comment and recovery stimulus name
        # the still-stale job instead of claiming every
        # job is on schedule.
        alarm = {"ref": "cron:1", "opened_at": T0, "issue": 41,
                 "stale_jobs": ["job-a"], "alarm_noted": True}
        with mock.patch.object(health, "_close_issue", return_value={}) as close:
            self.assertTrue(health._settle_cron_record(alarm, T0 + 900,
                                                       still_stale=["job-b"]))
        comment = close.call_args[0][1]
        self.assertIn("job-b", comment)
        self.assertNotIn("Every enabled cron job is on schedule again", comment)
        recovered = [row for row in self.inbox() if row["kind"] == "recovered"]
        self.assertIn("job-b", recovered[0]["text"])

    def test_an_adopted_model_alarm_is_in_its_slot_at_the_checkpoint(self):
        # Adoption from the pending list assigns the
        # slot before `_open_issue` checkpoints, so a
        # checkpoint save sees the incident in the slot
        # (and a sidecar-failure save demotes it back
        # to the pending list, never into neither).
        (self.root / "state" / "health.json").write_text(json.dumps({
            "failures": 1, "first_failed_at": T0, "last_ok_at": None,
            "last_error": "HTTP 401", "alarm": None,
            "pending_recovery": [{"ref": f"outage:{int(T0)}", "opened_at": T0,
                                  "first_failed_at": T0, "issue": None,
                                  "issue_error": "refused: could not record"}],
            "cron_pending_recovery": []}))
        seen = []
        real_save = health.save

        def capturing_save(state):
            import copy as _copy
            seen.append(_copy.deepcopy(state))
            return real_save(state)

        self.model(DEAD)
        self.at(900)
        with mock.patch.object(health, "save", capturing_save):
            health.check()
        self.assertTrue(seen)
        first = seen[0]
        self.assertEqual((first.get("alarm") or {}).get("ref"), f"outage:{int(T0)}")

    def test_a_restored_active_alarm_returns_to_its_slot_not_recovery(self):
        # The sidecar holds an active alarm whose
        # notice never filed, and health.json is gone.
        # While the model is still down the restored
        # alarm files its notice as the live alarm it
        # is — no recovery comment, no close — and
        # only the healthy check settles it.
        self.sidecar({"model": [{"ref": f"outage:{T0}", "opened_at": T0, "first_failed_at": T0,
                                 "issue": None, "issue_error": "refused: the hand could not record it"}],
                      "cron": []})
        state = health.load()
        self.assertEqual(state["alarm"]["ref"], f"outage:{T0}")
        self.assertEqual(state["pending_recovery"], [])
        self.model(DEAD)
        self.at(QUARTER)
        health.check()
        self.at(2 * QUARTER)
        health.check()
        self.assertEqual(len(self.gh.requests("POST", ISSUES)), 1)  # the notice, filed live
        self.assertEqual(self.gh.requests("PATCH"), [])  # nothing closed during the outage
        self.model(ALIVE)
        self.at(3 * QUARTER)
        health.check()
        self.assertEqual(len(self.gh.requests("PATCH", f"{ISSUES}/41")), 1)
        self.assertIsNone(self.state()["alarm"])

    def test_a_malformed_sidecar_record_is_skipped_without_losing_valid_ones(self):
        self.sidecar({"model": [{"ref": "x", "issue_error": "refused"},
                                {"ref": f"outage:{T0}", "opened_at": T0, "recovered_at": T0 + 60,
                                 "issue": 41, "issue_error": "the close was not confirmed",
                                 "pending": "close"}],
                      "cron": [{"ref": "cron:1", "issue_error": "refused"}]})
        state = health.load()
        self.assertEqual([r["ref"] for r in state["pending_recovery"]], [f"outage:{T0}"])
        self.assertEqual(state["cron_pending_recovery"], [])

    def test_sidecar_timestamps_recovery_cannot_use_are_skipped(self):
        # A NaN, a bool, a string recovered_at, and an
        # outage ref naming no usable moment each pass a
        # bare isinstance check and break recovery
        # later; each such record is skipped while the
        # valid record beside them restores.
        self.sidecar({"model": [
            {"ref": f"outage:{T0}", "opened_at": float("nan"), "issue_error": "refused"},
            {"ref": "outage:5", "opened_at": True, "issue_error": "refused"},
            {"ref": f"outage:{T0}", "opened_at": T0, "recovered_at": "soon",
             "issue": 41, "issue_error": "the close was not confirmed", "pending": "close"},
            {"ref": "outage:nan", "issue_error": "refused"},
            {"ref": f"outage:{T0 + 60}", "opened_at": T0 + 60, "recovered_at": T0 + 120,
             "issue": 42, "issue_error": "the close was not confirmed", "pending": "close"}],
            "cron": [{"ref": "cron:9", "opened_at": float("inf"), "issue_error": "refused"}]})
        state = health.load()
        self.assertEqual([r["ref"] for r in state["pending_recovery"]], [f"outage:{T0 + 60}"])
        self.assertEqual(state["cron_pending_recovery"], [])

    def test_a_rollback_recovery_in_the_primary_keeps_the_predecessor_out_of_the_slot(self):
        # The rollback checker cleared the alarm on a
        # healthy probe recorded in the primary, but
        # could not acknowledge the sidecar mirror.
        # Returning to head must not restore the
        # predecessor as the current alarm: it returns
        # as recovered work dated at that healthy
        # probe, and the slot stays free.
        self.sidecar({"model": [{"ref": f"outage:{T0}", "opened_at": T0, "first_failed_at": T0,
                                 "issue": None, "issue_error": "refused: the hand could not record it"}],
                      "cron": []})
        (self.root / "state" / "health.json").write_text(json.dumps(
            {**health.FRESH, "last_ok_at": T0 + 900, "alarm": None}))
        state = health.load()
        self.assertIsNone(state["alarm"])
        self.assertEqual([r["ref"] for r in state["pending_recovery"]], [f"outage:{T0}"])
        self.assertEqual(state["pending_recovery"][0]["recovered_at"], T0 + 900)

    def test_a_notice_that_cannot_be_checkpointed_is_not_sent(self):
        # The cron notice's create is owed only once
        # its checkpoint lands: a checkpoint failure
        # sends nothing, so the next check reconciles
        # the original operation instead of a create
        # nobody recorded.
        alarm = {"ref": "cron:1", "opened_at": T0, "issue": None}
        notice = {"repo": "tiny-terminal/brain", "title": "t", "body": "b", "op": "ab" * 16}
        sent = []
        with mock.patch.object(health.gh, "open_issue",
                               side_effect=lambda *a, **k: sent.append(a) or {"number": 41}):
            health._open_issue(alarm, notice, checkpoint=lambda: (_ for _ in ()).throw(OSError("full")))
        self.assertEqual(sent, [])
        self.assertIn("could not be checkpointed", alarm["issue_error"])
        self.assertEqual(alarm["notice"], notice)

    def test_a_failed_checkpoint_preserves_an_uncertain_create(self):
        # An earlier create's reply was lost and the
        # record stands `uncertain`; the retry's
        # checkpoint fails, so this attempt sent
        # nothing — but that proves nothing about the
        # earlier POST. The uncertainty stands, so
        # recovery reconciles the saved operation
        # instead of taking the adoption path.
        alarm = {"ref": "cron:1", "opened_at": T0, "issue": None,
                 "issue_error": "uncertain: GitHub may have accepted it; the next check reconciles it",
                 "notice": {"repo": "tiny-terminal/brain", "title": "t", "body": "b",
                            "op": "ab" * 16}}
        sent = []
        with mock.patch.object(health.gh, "open_issue",
                               side_effect=lambda *a, **k: sent.append(a) or {"number": 41}):
            health._open_issue(alarm, alarm["notice"],
                               checkpoint=lambda: (_ for _ in ()).throw(OSError("full")))
        self.assertEqual(sent, [])
        self.assertTrue(alarm["issue_error"].startswith("uncertain"))

    def test_a_saved_checkpoint_preserves_an_uncertain_create(self):
        # The retry's checkpoint succeeds this time:
        # the saved record must still carry the
        # earlier uncertainty, not a fresh
        # `not sent yet` that would send recovery
        # down the adoption path. And the binding
        # takes the title the hand published (its
        # styled create title), not the draft's.
        alarm = {"ref": "cron:1", "opened_at": T0, "issue": None,
                 "issue_error": "uncertain: GitHub may have accepted it; the next check reconciles it",
                 "notice": {"repo": "tiny-terminal/brain", "title": "draft title", "body": "b",
                            "op": "ab" * 16}}
        saved = []
        with mock.patch.object(health.gh, "open_issue",
                               return_value={"number": 41, "title": "published title"}):
            health._open_issue(alarm, alarm["notice"],
                               checkpoint=lambda: saved.append(alarm["issue_error"]))
        self.assertTrue(saved[0].startswith("uncertain"))
        self.assertEqual(alarm["verified_issue_title"], "published title")

    def test_a_recovered_record_never_occupies_the_published_active_slot(self):
        state = health.load()
        state["alarm"] = {"ref": f"outage:{T0}", "opened_at": T0, "recovered_at": T0 + 60,
                          "issue": 41, "issue_error": "the close was not confirmed", "pending": "close"}
        health.save(state)
        published = self.state()
        self.assertIsNone(published["alarm"])
        self.assertEqual([r["ref"] for r in published["pending_recovery"]], [f"outage:{T0}"])
        sidecar = json.loads((self.root / "state" / "health-pending.json").read_text())
        self.assertEqual([r["ref"] for r in sidecar["model"]], [f"outage:{T0}"])

    def test_a_sidecar_failure_publishes_the_primary_without_handing_off_the_slot(self):
        # The sidecar alone cannot be replaced while the
        # primary stays writable: refusing the whole save
        # would also refuse this check's probe and alarm
        # updates. The primary publishes with the owed
        # work in its pending lists (read back by the
        # next load, preserved-and-ignored by the older
        # checker), never in a slot the older checker
        # would clear unfiled.
        state = health.load()
        state["failures"] = 2
        state["alarm"] = {"ref": f"outage:{int(T0)}", "opened_at": T0, "issue": None,
                          "issue_error": "not sent yet: the notice is checkpointed and its create is owed"}
        (self.root / "state" / "health-pending.json").mkdir()
        health.save(state)
        published = self.state()
        self.assertEqual(published["failures"], 2)
        self.assertIsNone(published["alarm"])
        self.assertEqual([r["ref"] for r in published["pending_recovery"]], [f"outage:{int(T0)}"])

    def test_an_empty_answer_is_a_failure(self):
        self.model(result({"response": "  "}))
        out = health.check()
        self.assertFalse(out["healthy"])
        self.assertEqual(out["error"], "the model answered with nothing")

    def test_one_failure_is_not_an_alarm(self):
        (out,) = self.outage(1)
        self.assertEqual((out["ok"], out["healthy"], out["failures"], out["alarm"]), (True, False, 1, None))
        self.assertIn("HTTP 401 (invalid_api_key)", out["error"])
        self.assertEqual(self.state()["first_failed_at"], T0)
        self.assertEqual(self.inbox(), [])
        self.assertEqual(self.gh.seen, [])

    def test_an_answer_after_one_failure_starts_the_count_again(self):
        self.outage(1)
        self.model(ALIVE)
        self.at(QUARTER)
        self.assertEqual(health.check()["failures"], 0)
        self.model(DEAD)
        self.at(2 * QUARTER)
        self.assertEqual(health.check()["alarm"], None)
        self.assertEqual(self.inbox(), [])

    # --- asking again within one probe (2026-11-14) ----------------------------------------

    def test_a_probe_cut_once_then_answered_is_no_failure_and_says_it_was_asked_again(self):
        # Surplus closes a stream now and then in a window of minutes; on
        # 2026-11-14 two such probes in a row opened outage issue #256, which
        # closed itself fifteen minutes later.
        self.core.replies = [CUT, ALIVE]
        out = health.check()
        self.assertEqual((out["healthy"], out["failures"], out["alarm"]), (True, 0, None))
        self.assertEqual(out["probe_attempts"], 2)
        self.assertIn("provider stream ended", out["probe_retried"])
        self.assertEqual(len(self.core.calls), 2)
        self.assertEqual(self.slept, [health.PROBE_BACKOFFS[0]])
        self.assertEqual(self.state()["probe_attempts"], 2)
        self.assertEqual(self.state()["failures"], 0)

    def test_a_probe_answered_at_once_says_one_attempt(self):
        out = health.check()
        self.assertEqual((out["probe_attempts"], out.get("probe_retried")), (1, None))
        self.assertEqual(self.state()["probe_attempts"], 1)
        self.assertEqual(self.slept, [])

    def test_a_probe_cut_at_every_attempt_is_one_failure(self):
        (out,) = self.outage(1, reply=CUT)
        self.assertEqual((out["healthy"], out["failures"], out["alarm"]), (False, 1, None))
        self.assertIn("provider stream ended", out["error"])
        self.assertEqual(out["probe_attempts"], health.PROBE_ATTEMPTS)
        self.assertEqual(len(self.core.calls), 3)
        self.assertEqual(self.slept, list(health.PROBE_BACKOFFS))
        self.assertEqual(self.state()["probe_attempts"], 3)

    def test_an_outage_that_cuts_every_attempt_still_alarms_at_the_second_check(self):
        first, second = self.outage(2, reply=CUT)
        self.assertEqual((first["failures"], first["alarm"]), (1, None))
        self.assertEqual((second["failures"], second["alarm"], second["issue"]), (2, "raised", 41))

    def test_a_failure_that_will_not_pass_is_not_asked_again(self):
        (out,) = self.outage(1)  # a refused key (HTTP 401)
        self.assertEqual((out["failures"], out["probe_attempts"]), (1, 1))
        self.assertEqual(len(self.core.calls), 1)
        self.assertEqual(self.slept, [])

    def test_the_attempts_together_never_take_longer_than_the_probe_budget(self):
        # Every attempt times out, the worst case: each gets what is left of
        # PROBE_BUDGET (at most PROBE_TIMEOUT), and one that would get less
        # than MIN_PROBE_SECS is not made, so the check stays well inside the
        # core's 300 s for a cron shell call.
        clock = [1000.0]
        timeouts: list[float] = []

        def timed_out(method, params, timeout):
            timeouts.append(timeout)
            clock[0] += timeout
            raise hand.CoreError("core unreachable: timed out")

        def sleep(seconds):
            self.slept.append(seconds)
            clock[0] += seconds

        with mock.patch.object(health, "_sleep", sleep), \
                mock.patch.object(health.time, "monotonic", lambda: clock[0]), \
                mock.patch.object(health.hand, "core", timed_out):
            error_, attempts, errors = health.probe_until_answered()
        self.assertIn("timed out", error_)
        self.assertEqual(timeouts, [health.PROBE_TIMEOUT, health.PROBE_BUDGET - health.PROBE_TIMEOUT - health.PROBE_BACKOFFS[0]])
        self.assertEqual((attempts, len(errors)), (2, 2))
        self.assertLessEqual(clock[0] - 1000.0, health.PROBE_BUDGET)
        self.assertEqual(health.PROBE_BUDGET, 90.0)

    # --- the alarm ------------------------------------------------------------------------

    def test_the_second_failure_in_a_row_raises_one_alarm(self):
        first, second = self.outage(2)
        self.assertEqual((second["failures"], second["alarm"], second["issue"]), (2, "raised", 41))
        (alarm,) = self.inbox()
        self.assertEqual((alarm["surface"], alarm["kind"], alarm["ref"]), ("health", "alarm", f"outage:{int(T0)}"))
        self.assertIn("15 minutes", alarm["text"])
        self.assertIn("HTTP 401 (invalid_api_key)", alarm["text"])
        self.assertIn("tiny-terminal/brain#41", alarm["text"])
        (opened,) = self.gh.requests("POST", ISSUES)
        issue = opened.json()
        self.assertIn("2026-11-11 12:00 UTC", issue["title"])
        self.assertIn("HTTP 401 (invalid_api_key)", issue["body"])
        self.assertEqual(self.state()["alarm"]["issue"], 41)

    def test_the_alarm_does_not_wait_on_the_dead_judge(self):
        self.outage(2)
        # Only the two probes reached the core: the issue was not judged.
        self.assertEqual(len(self.core.calls), 2)
        self.assertEqual(holds.list_holds(), [])

    def test_an_open_alarm_files_nothing_more(self):
        outs = self.outage(4)
        self.assertEqual([o["alarm"] for o in outs], [None, "raised", "open", "open"])
        self.assertEqual(len(self.gh.requests("POST", ISSUES)), 1)
        self.assertEqual(len(self.inbox()), 1)
        self.assertEqual(outs[-1]["issue"], 41)

    def test_the_answer_coming_back_closes_the_alarm_and_the_issue(self):
        self.outage(3)
        self.model(ALIVE)
        self.at(3 * QUARTER)
        out = health.check()
        self.assertEqual((out["healthy"], out["failures"], out["alarm"], out["issue"]), (True, 0, "cleared", 41))
        alarm, back = self.inbox()
        self.assertEqual((back["surface"], back["kind"], back["ref"]), ("health", "recovered", alarm["ref"]))
        self.assertIn("45 minutes", back["text"])
        (comment,) = self.gh.requests("POST", f"{ISSUES}/41/comments")
        self.assertIn("answers again", comment.json()["body"])
        self.assertEqual(self.gh.requests("PATCH", f"{ISSUES}/41")[0].json()["state"], "closed")
        self.assertIsNone(self.state()["alarm"])
        # The next outage is a new alarm with a new issue.
        self.model(DEAD)
        for n in (4, 5):
            self.at(n * QUARTER)
            out = health.check()
        self.assertEqual(out["alarm"], "raised")
        self.assertEqual(len(self.gh.requests("POST", ISSUES)), 2)

    def test_under_dry_run_the_alarm_is_raised_and_no_issue_is_opened(self):
        self.configure(DRY_RUN="1")
        out = self.outage(2)[-1]
        self.assertEqual((out["alarm"], out["issue"]), ("raised", None))
        self.assertTrue(out["issue_dry_run"])
        self.assertEqual(self.gh.seen, [])
        self.assertIn("DRY_RUN", self.inbox()[0]["text"])

    def test_an_issue_github_refused_is_tried_again_on_the_next_check(self):
        self.gh.route("POST", ISSUES, {"message": "Server Error"}, status=500)
        out = self.outage(2)[-1]
        self.assertEqual((out["alarm"], out["issue"]), ("raised", None))
        self.assertIn("uncertain", out["issue_error"])
        self.gh.routes.pop(0)
        # The retry reconciles the uncertain attempt by
        # its operation mark. An empty listing proves
        # nothing while the first POST may still have
        # landed, so the alarm stays uncertain and no
        # second POST goes out.
        self.gh.route("GET", ISSUES, [])
        self.at(2 * QUARTER)
        out = health.check()
        self.assertEqual((out["alarm"], out["issue"]), ("open", None))
        self.assertIn("uncertain", out["issue_error"])
        self.assertEqual(len(self.gh.requests("POST", ISSUES)), 1)
        # The listing now shows the issue GitHub
        # accepted, carrying the first attempt's mark:
        # the same stored identity reconciles to it.
        landed = self.gh.requests("POST", ISSUES)[0].json()
        self.gh.route("GET", ISSUES, [{"number": 41, "body": landed["body"],
                                        "html_url": "https://github.com/tiny-terminal/brain/issues/41",
                                        "created_at": "2026-11-11T12:15:00Z"}])
        self.at(3 * QUARTER)
        out = health.check()
        self.assertEqual((out["alarm"], out["issue"]), ("open", 41))
        self.assertEqual(len(self.gh.requests("POST", ISSUES)), 1)
        self.assertEqual(len(self.inbox()), 1)

    def test_an_issue_the_hand_did_not_send_is_tried_again_on_the_next_check(self):
        # The hand could not record its intent and sent
        # nothing: the alarm records the failure and the
        # next check opens the issue, instead of the
        # alarm standing as though it had opened.
        with mock.patch("teeny_hands.gh.actions._claim_create_send", return_value=("ledger_unavailable", {})):
            out = self.outage(2)[-1]
        self.assertEqual((out["alarm"], out["issue"]), ("raised", None))
        self.assertIn("not sent", out["issue_error"])
        self.assertEqual(self.gh.requests("POST", ISSUES), [])
        self.at(2 * QUARTER)
        out = health.check()
        self.assertEqual((out["alarm"], out["issue"]), ("open", 41))

    def test_recovery_before_a_retry_still_files_the_alarm_notice(self):
        # The hand could not record its intent while the
        # model was down, and the model answers again
        # before any failing check retries: clearing the
        # alarm files the notice first and closes it with
        # the recovery, instead of the incident reaching
        # nobody on GitHub.
        with mock.patch("teeny_hands.gh.actions._claim_create_send", return_value=("ledger_unavailable", {})):
            out = self.outage(2)[-1]
        self.assertEqual((out["alarm"], out["issue"]), ("raised", None))
        self.model(ALIVE)
        self.at(2 * QUARTER)
        out = health.check()
        self.assertEqual((out["healthy"], out["alarm"], out["issue"]), (True, "cleared", 41))
        self.assertEqual(len(self.gh.requests("POST", ISSUES)), 1)
        (comment,) = self.gh.requests("POST", f"{ISSUES}/41/comments")
        self.assertIn("answers again", comment.json()["body"])
        self.assertEqual(self.gh.requests("PATCH", f"{ISSUES}/41")[0].json()["state"], "closed")

    def test_a_provisional_issue_number_is_omitted_from_the_recovery_result(self):
        # The adopted number cannot be verified as
        # this incident's issue, so settlement leaves
        # it provisional and sends no GitHub writes;
        # the result beside the pending error carries
        # no number either — it may name a different
        # issue — while the state keeps the
        # provisional number for the next attempt.
        self.gh.route("GET", f"{ISSUES}/41",
                      {"number": 41, "state": "open",
                       "title": "Teeny's model is not answering (since 2026-11-12 09:00 UTC)",
                       "user": {"login": "tiny-terminal"}, "html_url": "u41"})
        state = health.load()
        state["failures"] = 2
        state["first_failed_at"] = T0
        state["alarm"] = {"ref": f"outage:{int(T0)}", "opened_at": T0,
                          "first_failed_at": T0, "failures": 2,
                          "last_error": "HTTP 401", "issue": 41,
                          "issue_repo_unverified": True, "alarm_noted": True,
                          "notice": {"repo": "tiny-terminal/brain",
                                     "op": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
                                     "title": "Teeny's model is not answering (since x)",
                                     "body": "down."}}
        health.save(state)
        self.model(ALIVE)
        self.at(QUARTER)
        out = health.check()
        self.assertEqual((out["alarm"], out["issue"]), ("clear_pending", None))
        self.assertEqual(len(self.gh.requests("PATCH", f"{ISSUES}/41")), 0)
        self.assertEqual(len(self.gh.requests("POST", f"{ISSUES}/41/comments")), 0)
        records = self.state()["pending_recovery"]
        self.assertEqual(records[0]["issue"], 41)
        self.assertTrue(records[0]["issue_repo_unverified"])

    def test_a_failed_close_at_recovery_is_retried_by_the_next_check(self):
        # The recovery close fails: the alarm keeps its
        # issue number instead of clearing, so the next
        # healthy check retries the close — opening
        # nothing again — and the recovery is told once.
        self.outage(3)
        self.model(ALIVE)
        self.gh.route("PATCH", f"{ISSUES}/41", {"message": "Server Error"}, status=500)
        self.at(3 * QUARTER)
        out = health.check()
        self.assertEqual((out["alarm"], out["issue"]), ("clear_pending", 41))
        self.assertIn("issue_error", out)
        # The recovered record rides the pending list
        # in the published state, never the active slot.
        self.assertEqual(self.state()["pending_recovery"][0]["issue"], 41)
        self.gh.routes.pop(0)
        self.at(4 * QUARTER)
        out = health.check()
        self.assertEqual((out["alarm"], out["issue"]), ("cleared", 41))
        self.assertIsNone(self.state()["alarm"])
        self.assertEqual(len(self.gh.requests("POST", ISSUES)), 1)
        self.assertEqual(self.gh.requests("PATCH", f"{ISSUES}/41")[-1].json()["state"], "closed")
        recovered = [row for row in self.inbox() if row["kind"] == "recovered"]
        self.assertEqual(len(recovered), 1)

    def test_a_notice_that_still_cannot_be_filed_at_recovery_keeps_the_alarm(self):
        # The hand still cannot record its intent at
        # recovery: the alarm is not cleared over an
        # unfiled notice. The next healthy check files
        # it and closes it with the recovery.
        with mock.patch("teeny_hands.gh.actions._claim_create_send", return_value=("ledger_unavailable", {})):
            self.outage(2)
            self.model(ALIVE)
            self.at(2 * QUARTER)
            out = health.check()
        self.assertEqual((out["alarm"], out["issue"]), ("clear_pending", None))
        self.assertIn("issue_error", out)
        self.assertEqual(len(self.state()["pending_recovery"]), 1)
        self.assertEqual(self.gh.requests("POST", ISSUES), [])
        self.at(3 * QUARTER)
        out = health.check()
        self.assertEqual((out["alarm"], out["issue"]), ("cleared", 41))
        self.assertEqual(len(self.gh.requests("POST", ISSUES)), 1)
        self.assertEqual(self.gh.requests("PATCH", f"{ISSUES}/41")[0].json()["state"], "closed")

    def test_a_successor_outage_gets_its_own_alarm_while_the_first_notice_is_pending(self):
        # The first incident recovers with its notice
        # still unfiled, and a new outage starts before
        # the notice lands: the successor raises its
        # own alarm (its own ref, stimulus and notice)
        # instead of reusing the old record, and the
        # first incident's notice is still filed and
        # closed under its original identity.
        with mock.patch("teeny_hands.gh.actions._claim_create_send", return_value=("ledger_unavailable", {})):
            self.outage(2)
            self.model(ALIVE)
            self.at(2 * QUARTER)
            out = health.check()
        self.assertEqual(out["alarm"], "clear_pending")
        # Each incident's create answers its own issue
        # number, so a recovery that comments on or
        # closes the successor's issue instead of the
        # predecessor's cannot pass by both being #41.
        self.gh.route("POST", ISSUES, {"number": 42, "html_url": "https://github.com/tiny-terminal/brain/issues/42"},
                      status=201, when=lambda seen: "12:45" in seen.json()["title"])
        self.gh.route("POST", f"{ISSUES}/42/comments", {"id": 6, "html_url": "c"}, status=201)
        self.gh.route("PATCH", f"{ISSUES}/42", {"number": 42, "state": "closed", "html_url": "u"})
        self.model(DEAD)
        with mock.patch("teeny_hands.gh.actions._claim_create_send", return_value=("ledger_unavailable", {})):
            self.at(3 * QUARTER)
            self.assertEqual(health.check()["alarm"], None)
            self.at(4 * QUARTER)
            out = health.check()
        self.assertEqual(out["alarm"], "raised")
        alarms = [row for row in self.inbox() if row["kind"] == "alarm"]
        self.assertEqual([row["ref"] for row in alarms],
                         [f"outage:{int(T0)}", f"outage:{int(T0 + 3 * QUARTER)}"])
        self.assertEqual(self.state()["alarm"]["ref"], f"outage:{int(T0 + 3 * QUARTER)}")
        self.assertEqual([row["ref"] for row in self.state()["pending_recovery"]], [f"outage:{int(T0)}"])
        # The ledger records intents again: the next
        # failing check files the successor's notice
        # and, independently, the first incident's —
        # each under its own title — and closes the
        # first incident's issue.
        self.at(5 * QUARTER)
        out = health.check()
        self.assertEqual(out["alarm"], "open")
        titles = [row.json()["title"] for row in self.gh.requests("POST", ISSUES)]
        self.assertEqual(titles, ["Teeny's model is not answering (since 2026-11-11 12:45 UTC)",
                                  "Teeny's model is not answering (since 2026-11-11 12:00 UTC)"])
        self.assertEqual(self.state()["pending_recovery"], [])
        self.assertEqual(self.state()["alarm"]["issue"], 42)
        # The predecessor's recovery comment and close
        # land on its own issue (#41); the successor's
        # issue (#42) stays open while it is settled.
        self.assertEqual(len(self.gh.requests("POST", f"{ISSUES}/41/comments")), 1)
        self.assertEqual(len(self.gh.requests("PATCH", f"{ISSUES}/41")), 1)
        self.assertEqual(len(self.gh.requests("PATCH", f"{ISSUES}/42")), 0)
        self.model(ALIVE)
        self.at(6 * QUARTER)
        out = health.check()
        self.assertEqual(out["alarm"], "cleared")
        recovered = [row["ref"] for row in self.inbox() if row["kind"] == "recovered"]
        self.assertEqual(recovered, [f"outage:{int(T0)}", f"outage:{int(T0 + 3 * QUARTER)}"])
        self.assertEqual(len(self.gh.requests("PATCH", f"{ISSUES}/41")), 1)
        self.assertEqual(len(self.gh.requests("POST", f"{ISSUES}/42/comments")), 1)
        self.assertEqual(len(self.gh.requests("PATCH", f"{ISSUES}/42")), 1)

    def test_a_model_notice_retry_after_recovery_keeps_its_first_identity(self):
        # The notice's POST may have landed (500), and
        # the model recovers before the retry: recovery
        # resets the state's first failure, but the
        # retry reconciles the stored first notice —
        # same title, same op — instead of substituting
        # the alarm's opening time and filing a second
        # operation.
        self.gh.route("POST", ISSUES, {"message": "Server Error"}, status=500)
        self.outage(2)
        self.gh.routes.pop(0)
        self.gh.route("GET", ISSUES, [])
        self.model(ALIVE)
        self.at(2 * QUARTER)
        out = health.check()
        self.assertEqual(out["alarm"], "clear_pending")
        notice = self.state()["pending_recovery"][0]["notice"]
        self.assertEqual(notice["title"], "Teeny's model is not answering (since 2026-11-11 12:00 UTC)")
        self.assertEqual(notice["op"], hashlib.sha256(f"outage:{int(T0)}".encode()).hexdigest()[:32])
        landed = self.gh.requests("POST", ISSUES)[0].json()
        self.gh.route("GET", ISSUES, [{"number": 41, "body": landed["body"],
                                        "html_url": "https://github.com/tiny-terminal/brain/issues/41",
                                        "created_at": "2026-11-11T12:15:00Z"}])
        self.at(3 * QUARTER)
        out = health.check()
        self.assertEqual((out["alarm"], out["issue"]), ("cleared", 41))
        self.assertEqual(len(self.gh.requests("POST", ISSUES)), 1)

    def test_a_legacy_model_alarm_without_a_notice_files_the_original_incident(self):
        # An alarm saved before notices were stored,
        # with a create error and no issue: recovery
        # rebuilds the notice from the alarm's own ref
        # (the outage's first failure), not from the
        # reset state, and files and closes it.
        (self.root / "state" / "health.json").write_text(json.dumps({
            "alarm": {"ref": f"outage:{int(T0)}", "opened_at": T0 + QUARTER, "issue": None,
                      "issue_error": "not sent: the hand could not record its intent"}}))
        out = health.check()
        self.assertEqual((out["alarm"], out["issue"]), ("cleared", 41))
        (opened,) = self.gh.requests("POST", ISSUES)
        self.assertIn("2026-11-11 12:00 UTC", opened.json()["title"])
        self.assertEqual(self.gh.requests("PATCH", f"{ISSUES}/41")[0].json()["state"], "closed")

    def test_a_dry_run_close_preview_keeps_the_live_close_pending(self):
        # A live close fails, then the operator enables
        # DRY_RUN: the rehearsal's would_close_issue
        # sends no PATCH and must not clear the alarm
        # or its error — the next live check still has
        # the issue number to retry.
        self.outage(3)
        self.model(ALIVE)
        self.gh.route("PATCH", f"{ISSUES}/41", {"message": "Server Error"}, status=500)
        self.at(3 * QUARTER)
        out = health.check()
        self.assertEqual(out["alarm"], "clear_pending")
        live_error = self.state()["pending_recovery"][0]["issue_error"]
        self.assertTrue(live_error)
        self.configure(DRY_RUN="1")
        self.at(4 * QUARTER)
        out = health.check()
        self.assertEqual((out["alarm"], out["issue"]), ("clear_pending", 41))
        self.assertEqual(self.state()["pending_recovery"][0]["issue"], 41)
        self.assertEqual(self.state()["pending_recovery"][0]["issue_error"], live_error)
        self.assertEqual(self.state()["pending_recovery"][0]["pending"], "close")
        self.assertEqual(len(self.gh.requests("PATCH", f"{ISSUES}/41")), 1)
        self.configure(DRY_RUN="0")
        self.gh.routes.pop(0)
        self.at(5 * QUARTER)
        out = health.check()
        self.assertEqual((out["alarm"], out["issue"]), ("cleared", 41))
        self.assertEqual(self.gh.requests("PATCH", f"{ISSUES}/41")[-1].json()["state"], "closed")

    def test_a_dry_run_notice_preview_keeps_the_live_notice_pending(self):
        # A live notice attempt fails, then DRY_RUN
        # previews the retry: the preview clears
        # nothing — the error stands, recovery stays
        # pending, and the next live check files the
        # stored notice.
        with mock.patch("teeny_hands.gh.actions._claim_create_send", return_value=("ledger_unavailable", {})):
            self.outage(2)
        self.configure(DRY_RUN="1")
        self.at(2 * QUARTER)
        out = health.check()
        self.assertEqual(out["alarm"], "open")
        self.assertIn("not sent", self.state()["alarm"]["issue_error"])
        self.assertEqual(self.gh.requests("POST", ISSUES), [])
        self.model(ALIVE)
        self.at(3 * QUARTER)
        out = health.check()
        self.assertEqual(out["alarm"], "clear_pending")
        self.assertEqual(len(self.state()["pending_recovery"]), 1)
        self.configure(DRY_RUN="0")
        self.at(4 * QUARTER)
        out = health.check()
        self.assertEqual((out["alarm"], out["issue"]), ("cleared", 41))
        self.assertEqual(len(self.gh.requests("POST", ISSUES)), 1)

    def test_a_recovery_comment_is_not_reposted_when_only_the_close_fails(self):
        # The recovery comment lands and the close
        # PATCH fails: retries retry the close alone,
        # never a second copy of the comment.
        self.outage(3)
        self.model(ALIVE)
        self.gh.route("PATCH", f"{ISSUES}/41", {"message": "Server Error"}, status=500)
        self.at(3 * QUARTER)
        self.assertEqual(health.check()["alarm"], "clear_pending")
        self.assertEqual(len(self.gh.requests("POST", f"{ISSUES}/41/comments")), 1)
        self.at(4 * QUARTER)
        self.assertEqual(health.check()["alarm"], "clear_pending")
        self.assertEqual(len(self.gh.requests("POST", f"{ISSUES}/41/comments")), 1)
        self.assertEqual(len(self.gh.requests("PATCH", f"{ISSUES}/41")), 2)
        self.gh.routes.pop(0)
        self.at(5 * QUARTER)
        self.assertEqual(health.check()["alarm"], "cleared")
        self.assertEqual(len(self.gh.requests("POST", f"{ISSUES}/41/comments")), 1)

    def test_a_failed_recovery_comment_is_retried_before_the_close(self):
        # The comment itself fails: nothing is marked
        # commented, no close is attempted, and the
        # retry posts the comment and then closes.
        self.outage(3)
        self.model(ALIVE)
        self.gh.route("POST", f"{ISSUES}/41/comments", {"message": "Server Error"}, status=500)
        self.at(3 * QUARTER)
        self.assertEqual(health.check()["alarm"], "clear_pending")
        self.assertEqual(len(self.gh.requests("PATCH", f"{ISSUES}/41")), 0)
        self.gh.routes.pop(0)
        # The retry first reads the issue's comments
        # back: the failed POST landed nothing, so
        # the comment is posted again before closing.
        self.gh.route("GET", f"{ISSUES}/41/comments", [])
        self.at(4 * QUARTER)
        self.assertEqual(health.check()["alarm"], "cleared")
        self.assertEqual(len(self.gh.requests("POST", f"{ISSUES}/41/comments")), 2)
        self.assertEqual(self.gh.requests("PATCH", f"{ISSUES}/41")[0].json()["state"], "closed")

    def test_what_is_made_public_carries_no_secret_and_no_url(self):
        leaky = {"jsonrpc": "2.0", "id": 1, "error": {
            "message": "provider at http://10.0.0.5:8080/v1 said: Incorrect API key provided: sk-proj-abcdEFGH1234ijklMNOP5678"}}
        out = self.outage(2, leaky)[-1]
        sent = self.gh.requests("POST", ISSUES)[0].json()["body"]
        for where in (sent, self.inbox()[0]["text"], json.dumps(out), json.dumps(self.state())):
            self.assertNotIn("abcdEFGH1234", where)
            self.assertNotIn("10.0.0.5", where)
        self.assertIn("Incorrect API key provided", sent)

    def test_a_broken_state_file_is_a_fresh_start(self):
        (self.root / "state" / "health.json").write_text("{not json")
        self.assertEqual(health.check()["failures"], 0)

    # --- what else is failing ------------------------------------------------------------

    def test_the_alarm_counts_judge_holds_and_failed_cron_runs_of_the_last_hour(self):
        self.at(-2 * 3600)
        holds.record(direction="outbound", kind="draft", context={"surface": "x"}, category="unknown",
                     reason="the judge could not be reached: old", by="judge", text="t")
        self.at(-60)
        for reason in ("the judge could not be reached: openhuman.inference_agent_chat_simple: 401", "contains \"x\""):
            holds.record(direction="outbound", kind="draft", context={"surface": "x"}, category="unknown",
                         reason=reason, by="judge", text="t")
        storage = self.root / "brain" / "storage.db"
        storage.parent.mkdir()
        db = sqlite3.connect(storage)
        db.execute("create table docs (id text, coll text, body text, deleted integer default 0)")
        ms = int(T0 * 1000)
        rows = [("j1", "cron.jobs", {"name": "teeny.operator"}), ("j2", "cron.jobs", {"name": "teeny.tick"}),
                ("r1", "cron.runs", {"job_id": "j1", "status": "error", "finished_ms": ms - 60_000, "seq": 1}),
                ("r2", "cron.runs", {"job_id": "j1", "status": "error", "finished_ms": ms - 120_000, "seq": 2}),
                ("r3", "cron.runs", {"job_id": "j2", "status": "ok", "finished_ms": ms - 60_000, "seq": 3}),
                ("r4", "cron.runs", {"job_id": "j2", "status": "error", "finished_ms": ms - 7_200_000, "seq": 4})]
        db.executemany("insert into docs (id, coll, body) values (?, ?, ?)", [(i, c, json.dumps(b)) for i, c, b in rows])
        db.execute("insert into docs (id, coll, body) values ('t1', 'transcripts', 'not json')")
        db.commit()
        db.close()
        out = self.outage(2)[-1]
        self.assertEqual((out["judge_holds"], out["cron_errors"]), (1, {"teeny.operator": 2}))
        body = self.gh.requests("POST", ISSUES)[0].json()["body"]
        self.assertIn("teeny.operator (2)", body)
        self.assertIn("teeny.operator (2)", self.inbox()[0]["text"])

    # --- yesterday as one stimulus (docs/roadmap.md, A4) ---------------------------------
    # T0 is 12:00 UTC on 2026-11-11, so "yesterday" is 2026-11-10.

    def yesterday(self, cron=(), acts=(), beats=(), doctor=None, holds_at=()) -> None:
        """Fixtures for the day before T0: failed cron runs `(job name, hours
        before T0)`, bin/act lines `(playbook, ok, hours before T0)`, tick
        lines `(kind, hours before T0)`, a doctor report, and guard holds
        `(direction, category, hours before T0)`."""
        def iso(hours):
            return health._iso(int((T0 - hours * 3600) * 1000))
        if cron:
            storage = self.root / "brain" / "storage.db"
            storage.parent.mkdir(exist_ok=True)
            db = sqlite3.connect(storage)
            db.execute("create table docs (id text, coll text, body text, deleted integer default 0)")
            names = sorted({name for name, _ in cron})
            db.executemany("insert into docs (id, coll, body) values (?, 'cron.jobs', ?)",
                           [(f"j{n}", json.dumps({"name": name})) for n, name in enumerate(names)])
            for n, (name, hours) in enumerate(cron):
                body = {"job_id": f"j{names.index(name)}", "status": "error",
                        "finished_ms": int((T0 - hours * 3600) * 1000), "seq": n}
                db.execute("insert into docs (id, coll, body) values (?, 'cron.runs', ?)", (f"r{n}", json.dumps(body)))
            db.commit()
            db.close()
        for playbook, ok, hours in acts:
            folder = self.root / "state" / "act" / playbook
            folder.mkdir(parents=True, exist_ok=True)
            with open(folder / "runs.jsonl", "a") as fh:
                fh.write(json.dumps({"at": iso(hours), "ok": ok, "playbook": playbook, "error": "secret detail"}) + "\n")
        if beats:
            folder = self.root / "state" / "tick"
            folder.mkdir(parents=True, exist_ok=True)
            with open(folder / "runs.jsonl", "a") as fh:
                for kind, hours in beats:
                    fh.write(json.dumps({"at": iso(hours), "kind": kind, "error": "what the core said"}) + "\n")
                fh.write("not json\n")
        if doctor is not None:
            (self.root / "state" / "doctor.json").write_text(json.dumps(doctor))
        for direction, category, hours in holds_at:
            self.at(-hours * 3600)
            holds.record(direction=direction, kind="draft", context={"surface": "x"}, category=category,
                         reason="REASON-NEVER-SHOWN", by="screen", text="HELD-TEXT-NEVER-SHOWN")
        self.at(0)

    def costs(self, usd=0.42, calls=7) -> None:
        self.model(result({"totals": {"cost_usd": usd, "calls": calls}}))

    def test_a_failed_job_yesterday_is_one_daily_stimulus(self):
        self.yesterday(cron=[("teeny.mail-inbound", 20), ("teeny.mail-inbound", 14), ("teeny.tick", 2)])
        self.costs()
        out = health.daily()
        self.assertEqual((out["ok"], out["daily"], out["added"], out["trouble"]), (True, "2026-11-10", True, True))
        # The one 2 h before T0 is today's, not yesterday's.
        self.assertEqual(out["cron_errors"], {"teeny.mail-inbound": 2})
        (got,) = self.inbox()
        self.assertEqual((got["surface"], got["kind"], got["ref"]), ("health", "daily", "daily:2026-11-10"))
        self.assertIn("teeny.mail-inbound 2", got["text"])
        self.assertIn("$0.42 over 7 call(s)", got["text"])
        self.assertIn("yours to look into", got["text"])
        call = self.core.calls[-1]
        self.assertEqual((call["method"], call["params"]), ("openhuman.cost_report", {"days": 1}))
        self.assertEqual(self.gh.seen, [])

    def test_the_daily_stimulus_is_filed_once_a_day(self):
        self.yesterday(cron=[("teeny.tick", 20)])
        self.costs()
        self.assertTrue(health.daily()["added"])
        self.at(3600)
        self.assertFalse(health.daily()["added"])
        self.assertEqual(len(self.inbox()), 1)
        self.at(86400)
        self.assertEqual(health.daily()["daily"], "2026-11-11")
        self.assertEqual(len(self.inbox()), 2)

    def test_failed_playbooks_beats_doctor_checks_and_holds_are_counted_never_quoted(self):
        self.yesterday(
            acts=[("morning", False, 20), ("morning", False, 18), ("morning", True, 17), ("brief", False, 1)],
            beats=[("failed", 22), ("beat", 21), ("failed", 1)],
            doctor={"ok": False, "checks": [{"check": "cron rules", "status": "ok", "detail": "fine"},
                                            {"check": "pre-spine leftover", "status": "warn", "detail": "DETAIL-NEVER-SHOWN"},
                                            {"check": "agents have no tools", "status": "fail", "detail": "DETAIL-NEVER-SHOWN"}]},
            holds_at=[("outbound", "profanity", 20), ("outbound", "profanity", 19), ("inbound", "hate", 15),
                      ("outbound", "hate", 3), ("outbound", "a category\nwith a newline", 16)],
        )
        self.costs()
        out = health.daily()
        self.assertEqual(out["act_failures"], {"morning": 2})
        self.assertEqual(out["failed_beats"], 1)
        self.assertEqual(out["doctor"], {"warn": ["pre-spine leftover"], "fail": ["agents have no tools"]})
        self.assertEqual(out["holds"], {"inbound hate": 1, "outbound other": 1, "outbound profanity": 2})
        (got,) = self.inbox()
        for word in ("morning 2", "failed beats of your mind: 1", "fail: agents have no tools",
                     "outbound profanity 2", "inbound hate 1"):
            self.assertIn(word, got["text"])
        dumped = json.dumps(got)
        for secret in ("HELD-TEXT-NEVER-SHOWN", "REASON-NEVER-SHOWN", "DETAIL-NEVER-SHOWN", "secret detail",
                       "what the core said", "newline"):
            self.assertNotIn(secret, dumped)

    def test_a_line_nested_too_deeply_is_skipped_not_a_crash(self):
        # A runs.jsonl line or a doctor report nested deeper than the
        # interpreter can parse raises RecursionError, not ValueError:
        # the daily report must skip it, not traceback. The same gap
        # as #1028 (diary-days), in the health report's own readers.
        deep = "[" * 20000 + "]" * 20000
        self.yesterday(acts=[("morning", False, 20)], beats=[("failed", 22)],
                       doctor={"ok": False, "checks": [{"check": "cron rules", "status": "fail", "detail": "x"}]})
        folder = self.root / "state" / "act" / "morning"
        with open(folder / "runs.jsonl", "a") as fh:
            fh.write(deep + "\n")
        (self.root / "state" / "doctor.json").write_text(deep)
        self.costs()
        out = health.daily()
        self.assertEqual(out["act_failures"], {"morning": 1})
        self.assertEqual(out["failed_beats"], 1)
        self.assertEqual(out["doctor"], {})

    def test_a_quiet_day_still_says_what_it_cost(self):
        self.costs(usd=1.5, calls=40)
        out = health.daily()
        self.assertFalse(out["trouble"])
        (got,) = self.inbox()
        self.assertIn("$1.50 over 40 call(s)", got["text"])
        self.assertIn("failed cron runs: none", got["text"])
        self.assertNotIn("yours to look into", got["text"])

    def test_unpriced_calls_make_the_daily_cost_a_floor(self):
        self.model(result({"totals": {"cost_usd": 0, "calls": 10, "unpriced_calls": 10}}))
        out = health.daily()
        self.assertEqual(out["cost"], {"usd": 0.0, "calls": 10, "unpriced_calls": 10})
        text = self.inbox()[0]["text"]
        self.assertIn("at least $0.00; 10 of 10 calls unpriced", text)
        self.assertNotIn("cost $0.00", text)

    def test_an_all_priced_day_reads_as_it_did_before_the_unpriced_count(self):
        self.model(result({"totals": {"cost_usd": 1.5, "calls": 40, "unpriced_calls": 0}}))
        self.assertEqual(health.daily()["cost"], {"usd": 1.5, "calls": 40})
        self.assertIn("the model cost $1.50 over 40 call(s).", self.inbox()[0]["text"])

    def test_a_core_that_cannot_give_the_cost_still_files_the_day(self):
        self.model(DEAD)
        out = health.daily()
        self.assertIsNone(out["cost"])
        self.assertIn("unknown", self.inbox()[0]["text"])

    def test_the_daily_verb_by_the_command_line(self):
        self.costs()
        env = {**os.environ, "TEENY_ROOT": str(self.root)}
        proc = subprocess.run([str(REPO / "bin" / "health"), "daily"], capture_output=True, text=True, env=env, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout)["daily"], "2026-11-10")
        bad = subprocess.run([str(REPO / "bin" / "health"), "weekly"], capture_output=True, text=True, env=env, timeout=60)
        self.assertEqual(bad.returncode, 2)

    # --- Moltbook writes nobody can see ------------------------------------------------
    # 2026-11-12: Moltbook hides a write until its challenge is solved, and a
    # third of Teeny's writes were still unverified with nothing saying so.

    def moltbook_writes(self, *statuses: str, ago: float = 3600) -> None:
        from teeny_hands.moltbook import rules

        conn = rules.db()
        for n, status in enumerate(statuses):
            conn.execute("INSERT INTO moltbook_comments (comment_id, post_id, at, status) VALUES (?, 'p', ?, ?)",
                         (f"c{n}-{ago}", T0 - ago, status))
        conn.close()

    def test_unverified_moltbook_writes_of_the_last_day_are_counted_without_an_alarm(self):
        self.moltbook_writes("verified", "posted", "needs_verification", "verification_failed")
        self.moltbook_writes("needs_verification", "needs_verification", ago=2 * 86400)
        self.moltbook_writes("refused")
        out = health.check()
        self.assertEqual((out["moltbook_unverified"], out["healthy"], out["alarm"]), (2, True, None))
        self.assertEqual(self.inbox(), [])
        self.assertEqual(self.gh.seen, [])

    def test_moltbook_writes_at_least_nine_in_ten_verified_or_too_few_are_no_count(self):
        self.assertIsNone(health.check()["moltbook_unverified"])
        self.moltbook_writes("needs_verification", "verified")
        self.assertIsNone(health.check()["moltbook_unverified"])
        self.moltbook_writes(*["verified"] * 8, ago=60)
        self.assertIsNone(health.check()["moltbook_unverified"])

    def test_no_storage_yet_is_no_cron_errors(self):
        self.assertEqual(health.check()["cron_errors"], {})

    # --- jobs stuck behind their schedule ----------------------------------------------
    # 2026-11-11: the box rebooted mid-run; the dead runs' claims held three
    # jobs' slots and their next_run stayed in the past for 75 minutes.

    def storage(self, jobs, leases=()) -> None:
        """The core's storage.db with cron jobs `(id, name, next run in seconds
        from T0, enabled)` and occurrence leases on their next run `(job id,
        seconds since the holder last renewed it)`."""
        storage = self.root / "brain" / "storage.db"
        storage.parent.mkdir(exist_ok=True)
        storage.unlink(missing_ok=True)
        db = sqlite3.connect(storage)
        db.execute("create table docs (scope text default '', coll text, id text, created_ms integer default 0,"
                   " updated_ms integer default 0, deleted integer default 0, body text)")
        next_ms = {}
        for job_id, name, offset, enabled in jobs:
            next_ms[job_id] = int((T0 + offset) * 1000)
            body = {"name": name, "enabled": enabled, "next_run_ms": next_ms[job_id], "expression": "*/5 * * * *",
                    "schedule": {"kind": "cron", "expr": "*/5 * * * *", "tz": "UTC"}}
            db.execute("insert into docs (coll, id, body) values ('cron.jobs', ?, ?)", (job_id, json.dumps(body)))
        for job_id, renewed_ago in leases:
            renewed = int((T0 - renewed_ago) * 1000)
            body = {"holder": "token", "epoch": 1, "expires_ms": renewed + 7_200_000}
            db.execute("insert into docs (coll, id, updated_ms, body) values ('tsd.leases', ?, ?, ?)",
                       (f"cron/{job_id}%2F{next_ms[job_id]}", renewed, json.dumps(body)))
        db.commit()
        db.close()

    def cron_updates(self) -> list[dict]:
        return [c["params"] for c in self.core.calls if c["method"] == "openhuman.cron_update"]

    def test_a_job_stuck_behind_its_schedule_is_rearmed_and_raises_the_alarm(self):
        self.storage([("j1", "teeny.mail-inbound", -4500, True), ("j2", "teeny.tick", 120, True)],
                     leases=[("j1", 4480)])
        out = health.check()
        self.assertTrue(out["healthy"])
        self.assertEqual(out["stale_crons"], [{"name": "teeny.mail-inbound", "next_run": "2026-11-11T10:45:00Z"}])
        self.assertEqual(self.cron_updates(), [{"job_id": "j1", "patch": {
            "schedule": {"kind": "cron", "expr": "*/5 * * * *", "tz": "UTC"}}}])
        self.assertEqual(out["rearmed"], ["teeny.mail-inbound"])
        self.assertEqual(out["cron_alarm"], "raised")
        (alarm,) = self.inbox()
        self.assertEqual((alarm["surface"], alarm["kind"]), ("health", "alarm"))
        self.assertIn("teeny.mail-inbound", alarm["text"])
        self.assertIn("re-armed", alarm["text"])
        (opened,) = self.gh.requests("POST", ISSUES)
        self.assertIn("teeny.mail-inbound", opened.json()["body"])
        self.assertEqual(self.state()["cron_alarm"]["issue"], 41)

    def test_a_job_whose_run_is_still_going_is_not_stuck(self):
        # Its next run is twenty minutes past, but the run holding that slot
        # renewed its claim seconds ago: it is running, not stuck.
        self.storage([("j1", "teeny.builder", -1200, True)], leases=[("j1", 20)])
        out = health.check()
        self.assertEqual((out["stale_crons"], out["rearmed"], out["cron_alarm"]), ([], [], None))
        self.assertEqual(self.cron_updates(), [])
        self.assertEqual(self.inbox(), [])

    def test_a_job_a_little_late_or_disabled_is_not_stuck(self):
        self.storage([("j1", "teeny.heartbeat", -300, True), ("j2", "teeny.paused", -7200, False)])
        out = health.check()
        self.assertEqual((out["stale_crons"], out["cron_alarm"]), ([], None))
        self.assertEqual(self.cron_updates(), [])

    def test_a_stuck_job_of_the_core_raises_the_alarm_but_is_not_rearmed(self):
        self.storage([("s1", "memory_background", -4500, True)])
        out = health.check()
        self.assertEqual([s["name"] for s in out["stale_crons"]], ["memory_background"])
        self.assertEqual((out["rearmed"], out["cron_alarm"]), ([], "raised"))
        self.assertEqual(self.cron_updates(), [])

    def test_a_rearm_the_core_refused_is_reported(self):
        self.storage([("j1", "teeny.health", -4500, True)])
        self.core.replies = [ALIVE, {"jsonrpc": "2.0", "id": 1, "error": {"message": "Cron job 'j1' not found"}}]
        out = health.check()
        self.assertEqual(out["rearmed"], [])
        self.assertIn("not found", out["rearm_errors"]["teeny.health"])
        self.assertEqual(out["cron_alarm"], "raised")

    def test_the_cron_alarm_clears_once_every_job_is_current(self):
        self.storage([("j1", "teeny.mail-inbound", -4500, True)])
        self.assertEqual(health.check()["cron_alarm"], "raised")
        self.at(QUARTER)
        self.assertEqual(health.check()["cron_alarm"], "open")
        self.assertEqual(len(self.gh.requests("POST", ISSUES)), 1)
        self.storage([("j1", "teeny.mail-inbound", 2 * QUARTER + 60, True)])
        self.at(2 * QUARTER)
        out = health.check()
        self.assertEqual(out["cron_alarm"], "cleared")
        alarm, back = self.inbox()
        self.assertEqual((back["kind"], back["ref"]), ("recovered", alarm["ref"]))
        self.assertEqual(self.gh.requests("PATCH", f"{ISSUES}/41")[0].json()["state"], "closed")
        self.assertIsNone(self.state()["cron_alarm"])

    def test_a_cron_notice_that_never_landed_is_filed_at_recovery(self):
        # The cron alarm's create is refused while the
        # ledger cannot record its intent, and the
        # schedule recovers before any retry lands:
        # recovery files the stored notice first and
        # closes it, instead of clearing the alarm over
        # an incident GitHub never heard about. While
        # the ledger still refuses, the alarm stays
        # pending and the next check retries.
        self.storage([("j1", "teeny.mail-inbound", -4500, True)])
        with mock.patch("teeny_hands.gh.actions._claim_create_send", return_value=("ledger_unavailable", {})):
            out = health.check()
            self.assertEqual(out["cron_alarm"], "raised")
            self.assertEqual(self.gh.requests("POST", ISSUES), [])
            self.storage([("j1", "teeny.mail-inbound", QUARTER + 60, True)])
            self.at(QUARTER)
            out = health.check()
            self.assertEqual(out["cron_alarm"], "clear_pending")
            self.assertEqual(len(self.state()["cron_pending_recovery"]), 1)
            self.assertEqual(self.gh.requests("POST", ISSUES), [])
        self.storage([("j1", "teeny.mail-inbound", 3 * QUARTER + 3600, True)])
        self.at(2 * QUARTER)
        out = health.check()
        self.assertEqual(out["cron_alarm"], "cleared")
        self.assertIsNone(self.state()["cron_alarm"])
        self.assertEqual(len(self.gh.requests("POST", ISSUES)), 1)
        self.assertEqual(self.gh.requests("PATCH", f"{ISSUES}/41")[0].json()["state"], "closed")
        recovered = [row for row in self.inbox() if row["kind"] == "recovered"]
        self.assertEqual(len(recovered), 1)

    def test_a_successor_cron_outage_gets_its_own_alarm_while_the_first_close_is_pending(self):
        # The schedule recovers but the alarm issue
        # will not close, and the jobs stick again: the
        # successor raises its own alarm and notice,
        # the first incident's close keeps retrying
        # from the pending list (without reposting its
        # confirmed comment), and each incident gets
        # its own recovery stimulus.
        self.storage([("j1", "teeny.mail-inbound", -4500, True)])
        self.assertEqual(health.check()["cron_alarm"], "raised")
        # The successor's create answers its own number,
        # so its recovery cannot pass by landing on the
        # predecessor's #41.
        self.gh.route("POST", ISSUES, {"number": 42, "html_url": "https://github.com/tiny-terminal/brain/issues/42"},
                      status=201, when=lambda seen: "11:30" in seen.json()["title"])
        self.gh.route("POST", f"{ISSUES}/42/comments", {"id": 6, "html_url": "c"}, status=201)
        self.gh.route("PATCH", f"{ISSUES}/42", {"number": 42, "state": "closed", "html_url": "u"})
        self.storage([("j1", "teeny.mail-inbound", 3600, True)])
        self.gh.route("PATCH", f"{ISSUES}/41", {"message": "Server Error"}, status=500)
        self.at(QUARTER)
        self.assertEqual(health.check()["cron_alarm"], "clear_pending")
        self.storage([("j1", "teeny.mail-inbound", -1800, True)])
        self.at(2 * QUARTER)
        out = health.check()
        self.assertEqual(out["cron_alarm"], "raised")
        alarms = [row["ref"] for row in self.inbox() if row["kind"] == "alarm"]
        self.assertEqual(alarms, [f"cron:{int(T0)}", f"cron:{int(T0 + 2 * QUARTER)}"])
        titles = [row.json()["title"] for row in self.gh.requests("POST", ISSUES)]
        self.assertEqual(titles, ["Teeny's cron jobs stopped running (since 2026-11-11T10:45:00Z)",
                                  "Teeny's cron jobs stopped running (since 2026-11-11T11:30:00Z)"])
        self.assertEqual(len(self.state()["cron_pending_recovery"]), 1)
        self.assertEqual(self.state()["cron_pending_recovery"][0]["issue"], 41)
        self.assertEqual(self.state()["cron_alarm"]["issue"], 42)
        self.gh.routes.pop(0)
        self.storage([("j1", "teeny.mail-inbound", 7200, True)])
        self.at(3 * QUARTER)
        out = health.check()
        self.assertEqual(out["cron_alarm"], "cleared")
        self.assertEqual(self.state()["cron_pending_recovery"], [])
        recovered = [row["ref"] for row in self.inbox() if row["kind"] == "recovered"]
        self.assertEqual(recovered, [f"cron:{int(T0)}", f"cron:{int(T0 + 2 * QUARTER)}"])
        # Each incident's recovery comment lands on its
        # own issue, and each issue is closed once.
        self.assertEqual(len(self.gh.requests("POST", f"{ISSUES}/41/comments")), 1)
        self.assertEqual(len(self.gh.requests("POST", f"{ISSUES}/42/comments")), 1)
        self.assertEqual(len(self.gh.requests("PATCH", f"{ISSUES}/42")), 1)

    def test_a_cron_notice_retry_keeps_its_title_when_the_oldest_stuck_job_recovers(self):
        # Two jobs are stuck and the notice cannot be
        # filed; the older job recovers first. The
        # retry files the stored first notice — titled
        # by the oldest job as first seen — instead of
        # regenerating a title the hand would read as
        # a new operation.
        self.storage([("j1", "teeny.mail-inbound", -4500, True), ("j2", "teeny.tick", -3600, True)])
        with mock.patch("teeny_hands.gh.actions._claim_create_send", return_value=("ledger_unavailable", {})):
            self.assertEqual(health.check()["cron_alarm"], "raised")
        self.storage([("j1", "teeny.mail-inbound", 7200, True), ("j2", "teeny.tick", -3600, True)])
        self.at(QUARTER)
        out = health.check()
        self.assertEqual(out["cron_alarm"], "open")
        (opened,) = self.gh.requests("POST", ISSUES)
        self.assertIn("2026-11-11T10:45:00Z", opened.json()["title"])
        self.assertIn("2026-11-11T10:45:00Z", self.state()["cron_alarm"]["notice"]["title"])

    def test_a_legacy_cron_alarm_without_a_notice_files_a_reconstructed_one(self):
        # Saved by the old watcher: a create error, no
        # issue, no notice — and the error proves no
        # POST was sent. Recovery files a reconstructed
        # notice (titled by the alarm's opening) and
        # closes it, instead of pending forever with
        # nothing to retry.
        self.storage([])
        (self.root / "state" / "health.json").write_text(json.dumps({
            "cron_alarm": {"ref": f"cron:{int(T0)}", "opened_at": T0, "issue": None,
                           "issue_error": "not sent: the hand could not record its intent"}}))
        out = health.check()
        self.assertEqual(out["cron_alarm"], "cleared")
        (opened,) = self.gh.requests("POST", ISSUES)
        self.assertIn("2026-11-11 12:00 UTC", opened.json()["title"])
        self.assertEqual(self.gh.requests("PATCH", f"{ISSUES}/41")[0].json()["state"], "closed")
        self.assertIsNone(self.state()["cron_alarm"])

    def test_a_legacy_cron_alarm_with_an_uncertain_create_ends_explicitly(self):
        # The stored error leaves the create's outcome
        # uncertain and the original title is gone:
        # filing a different title could duplicate a
        # landed POST, so the obligation ends
        # explicitly — the alarm clears, the recovery
        # stimulus records why, and no later check is
        # stuck pending.
        self.storage([])
        (self.root / "state" / "health.json").write_text(json.dumps({
            "cron_alarm": {"ref": f"cron:{int(T0)}", "opened_at": T0, "issue": None,
                           "issue_error": "uncertain: GitHub may have accepted it; the next check reconciles it"}}))
        out = health.check()
        self.assertEqual(out["cron_alarm"], "cleared")
        self.assertTrue(out["legacy_notice_dropped"])
        self.assertEqual(self.gh.requests("POST", ISSUES), [])
        self.assertIsNone(self.state()["cron_alarm"])
        (back,) = [row for row in self.inbox() if row["kind"] == "recovered"]
        self.assertIn("no notice payload", back["text"])
        self.at(QUARTER)
        self.assertIsNone(health.check()["cron_alarm"])

    def test_a_stuck_job_is_watched_while_the_model_is_down(self):
        self.storage([("j1", "teeny.mail-inbound", -4500, True)])
        self.core.replies = [DEAD, result({})]
        out = health.check()
        self.assertFalse(out["healthy"])
        self.assertEqual((out["rearmed"], out["cron_alarm"]), (["teeny.mail-inbound"], "raised"))

    # --- a missed slot is caught up, not dropped (bin/lib/catch_up.py) -------------------
    # 2026-11-14: a deploy at 11:31 cut off teeny.moltbook-follow's 11:30 run;
    # the 11:45 check re-armed it and said "they run again at their next
    # slot": the day's follows were dropped. self-improve's slot was dropped
    # at boot by bin/seed-cron the same way, twice, and nothing said so.

    def daily(self, jobs, leases=(), catch_up=()):
        """storage.db with daily jobs `(id, name, "MM HH", next run in seconds
        from T0)` (UTC), dead claims `(job id, seconds since renewed)` on their
        next run, and the schedule files giving `catch_up` to the names listed."""
        storage = self.root / "brain" / "storage.db"
        storage.parent.mkdir(exist_ok=True)
        storage.unlink(missing_ok=True)
        db = sqlite3.connect(storage)
        db.execute("create table docs (scope text default '', coll text, id text, created_ms integer default 0,"
                   " updated_ms integer default 0, deleted integer default 0, body text)")
        pinned = ""
        next_ms = {}
        for job_id, name, at, offset in jobs:
            expr = f"{at} * * *"
            next_ms[job_id] = int((T0 + offset) * 1000)
            body = {"name": name, "enabled": True, "next_run_ms": next_ms[job_id], "expression": expr,
                    "schedule": {"kind": "cron", "expr": expr, "tz": "UTC"}}
            db.execute("insert into docs (coll, id, body) values ('cron.jobs', ?, ?)", (job_id, json.dumps(body)))
            short = name.removeprefix("teeny.")
            pinned += f'[jobs.{short}]\nschedule = "{expr}"\ncommand = "bin/heartbeat"\ntz = "UTC"\n'
            pinned += "catch_up = true\n\n" if name in catch_up else "\n"
        for job_id, renewed_ago in leases:
            renewed = int((T0 - renewed_ago) * 1000)
            body = {"holder": "token", "epoch": 1, "expires_ms": renewed + 7_200_000}
            db.execute("insert into docs (coll, id, updated_ms, body) values ('tsd.leases', ?, ?, ?)",
                       (f"cron/{job_id}%2F{next_ms[job_id]}", renewed, json.dumps(body)))
        db.commit()
        db.close()
        (self.root / "brain" / "cron.toml").write_text("")
        (self.root / "evals").mkdir(exist_ok=True)
        (self.root / "evals" / "cron.pinned.toml").write_text(pinned)

    def cron_runs(self) -> list[dict]:
        return [c["params"] for c in self.core.calls if c["method"] == "openhuman.cron_run"]

    def test_a_stuck_job_that_catches_up_runs_now_and_the_alarm_says_so(self):
        # follow's 11:45 run was cut off at 11:46 by a restart; post's 11:40 too.
        self.daily([("j1", "teeny.follow", "45 11", -900), ("j2", "teeny.post", "40 11", -1200)],
                   leases=[("j1", 840), ("j2", 840)], catch_up=("teeny.follow",))
        self.core.replies = [ALIVE, result({"job_id": "j1", "status": "queued"})]
        out = health.check()
        self.assertEqual(sorted(out["rearmed"]), ["teeny.follow", "teeny.post"])
        self.assertEqual(out["caught_up"], [{"name": "teeny.follow", "slot": "2026-11-11T11:45:00Z"}])
        self.assertEqual(self.cron_runs(), [{"job_id": "j1"}])
        self.assertEqual(out["cron_alarm"], "raised")
        (alarm,) = self.inbox()
        self.assertIn("caught up now: teeny.follow (its 2026-11-11T11:45:00Z slot)", alarm["text"])
        self.assertIn("teeny.post waits for its next slot", alarm["text"])
        self.assertNotIn("teeny.follow waits", alarm["text"])
        body = self.gh.requests("POST", ISSUES)[0].json()["body"]
        self.assertIn("caught up now: teeny.follow", body)
        self.assertIn("teeny.post waits for its next slot", body)

    def test_a_slot_dropped_at_boot_is_caught_up_by_the_next_check(self):
        # Boot re-armed it to tomorrow before any check saw it stale, and the
        # boot's own catch-up did not run (an older spine): not stale, still missed.
        self.daily([("j1", "teeny.self-improve", "40 11", 86400 - 1200)], catch_up=("teeny.self-improve",))
        out = health.check()
        self.assertEqual((out["stale_crons"], out["cron_alarm"]), ([], None))
        self.assertEqual(out["caught_up"], [{"name": "teeny.self-improve", "slot": "2026-11-11T11:40:00Z"}])
        self.assertEqual(self.cron_runs(), [{"job_id": "j1"}])
        self.at(QUARTER)
        self.assertEqual(health.check()["caught_up"], [])
        self.assertEqual(len(self.cron_runs()), 1)

    def test_a_job_without_catch_up_still_waits_for_its_next_slot(self):
        self.daily([("j2", "teeny.post", "40 11", -1200)], leases=[("j2", 840)])
        out = health.check()
        self.assertEqual((out["rearmed"], out["caught_up"]), (["teeny.post"], []))
        self.assertEqual(self.cron_runs(), [])
        (alarm,) = self.inbox()
        self.assertIn("teeny.post waits for its next slot", alarm["text"])

    # --- playbook drafts the model provider failed (bin/act's run logs) ----------------------
    # 2026-11-14, 06:10 to 09:15 UTC: every draft failed with HTTP 402
    # (insufficient_allowance), 27 failed lines across four Moltbook
    # playbooks, about nine runs lost, and the noon post never made up.

    LOST = {"ok": False, "error": "the draft turn failed", "failure": "provider", "provider": "payment",
            "stderr": "[oh] model error: local-openai returned HTTP 402 (insufficient_allowance): see"
                      " https://surplus.example/pay?key=sk-live-123"}
    ANSWERED = {"ok": True, "actions": [{"action": "skip", "reason": "nothing new"}], "left_today": 1}

    def act_runs(self, playbook, *runs):
        """Lines in state/act/<playbook>/runs.jsonl: `(seconds from T0, line)`."""
        path = self.root / "state" / "act" / playbook / "runs.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a") as fh:
            for offset, line in runs:
                at = health._iso(int((T0 + offset) * 1000))
                fh.write(json.dumps({"at": at, "playbook": playbook, **line}) + "\n")

    def act_alarms(self) -> list[dict]:
        return [s for s in self.inbox() if s["kind"] == "alarm" and s["ref"].startswith("act:")]

    def test_two_drafts_the_provider_failed_are_not_an_alarm(self):
        self.act_runs("moltbook-general", (-1200, self.LOST))
        self.act_runs("moltbook-threads", (-300, self.LOST))
        out = health.check()
        self.assertEqual((out["act_outage"]["runs"], out["act_alarm"]), (2, None))
        self.assertEqual((self.act_alarms(), self.gh.seen), ([], []))

    def test_one_runs_quick_retries_count_once(self):
        # The core's cron ran each failed run three times in twenty seconds.
        self.act_runs("moltbook-daily", (-600, self.LOST), (-594, self.LOST), (-588, self.LOST))
        out = health.check()
        self.assertEqual((out["act_outage"]["runs"], out["act_alarm"]), (1, None))

    def test_three_drafts_in_a_row_the_provider_failed_raise_one_alarm_while_the_probe_answers(self):
        self.act_runs("moltbook-general", (-3000, self.ANSWERED), (-1800, self.LOST))
        self.act_runs("moltbook-threads", (-1500, self.LOST))
        self.act_runs("moltbook-helpdesk", (-600, self.LOST))
        out = health.check()
        self.assertTrue(out["healthy"])
        self.assertEqual(out["act_outage"], {"runs": 3, "since": "2026-11-11T11:30:00Z", "provider": "payment",
                                             "by": {"moltbook-general": 1, "moltbook-threads": 1,
                                                    "moltbook-helpdesk": 1}})
        self.assertEqual((out["act_alarm"], out["act_issue"]), ("raised", 41))
        self.assertEqual(self.state()["act_alarm"]["issue"], 41)
        (alarm,) = self.act_alarms()
        self.assertIn("failed the draft of your last 3 playbook run(s) in a row", alarm["text"])
        (opened,) = self.gh.requests("POST", ISSUES)
        sent = opened.json()
        self.assertIn("playbook drafts fail on the model provider", sent["title"])
        self.assertIn("moltbook-helpdesk 1", sent["body"])
        self.assertNotIn("sk-live-123", sent["body"])
        self.assertNotIn("https://surplus", sent["body"])
        # The next check files nothing more.
        self.at(QUARTER)
        self.assertEqual(health.check()["act_alarm"], "open")
        self.assertEqual((len(self.gh.requests("POST", ISSUES)), len(self.act_alarms())), (1, 1))

    def test_two_failed_drafts_half_an_hour_apart_raise_it_too(self):
        self.act_runs("moltbook-general", (-2400, self.LOST), (-300, self.LOST))
        self.assertEqual(health.check()["act_alarm"], "raised")

    def test_the_thresholds_are_settings(self):
        self.configure(ACT_ALARM_RUNS="5", ACT_ALARM_MINUTES="90")
        self.act_runs("moltbook-general", (-2400, self.LOST), (-1200, self.LOST), (-300, self.LOST))
        self.assertEqual(health.check()["act_alarm"], None)

    def test_an_answered_draft_clears_the_alarm_and_closes_its_issue(self):
        self.act_runs("moltbook-general", (-2400, self.LOST), (-1200, self.LOST), (-300, self.LOST))
        health.check()
        self.act_runs("moltbook-general", (QUARTER - 60, self.ANSWERED))
        self.at(QUARTER)
        out = health.check()
        self.assertEqual((out["act_alarm"], out["act_outage"]), ("cleared", None))
        self.assertIsNone(self.state()["act_alarm"])
        self.assertEqual(self.gh.requests("PATCH", f"{ISSUES}/41")[0].json()["state"], "closed")
        self.assertIn("answered again", self.inbox()[-1]["text"])

    def test_a_failed_recovery_close_is_retained_apart_from_a_new_outage(self):
        # The recovery close cannot be verified: the
        # retained work moves to its own record —
        # recovery moment and closing words persisted
        # — and the alarm slot clears. A new outage
        # then raises its own alarm (its own ref and
        # issue) while the record keeps retrying,
        # and the retry settles from the saved
        # recovery even after the answered draft has
        # left the rolling log window: it never
        # depends on that draft still being readable,
        # and the new outage's recovery stimulus is
        # not suppressed by the old alarm's flag.
        self.act_runs("moltbook-general", (-300, self.ANSWERED))
        state = {"act_alarm": {"ref": "act:100", "opened_at": T0 - 3600,
                               "since": T0 - 3600, "issue": 41}}
        failing = {"issue_error": "the close was not confirmed; the next check tries again"}
        with mock.patch.object(health, "_close_issue", return_value=failing):
            out, _ = health._watch_act(state, T0)
        self.assertEqual(out["act_alarm"], "closing")
        self.assertIsNone(state["act_alarm"])
        recovery = state["act_recovery"]["act:100"]
        self.assertEqual((recovery["issue"], recovery["recovered_at"]), (41, T0 - 300))
        # A new outage raises its own alarm beside
        # the retained recovery.
        self.act_runs("moltbook-general", (60, self.LOST), (660, self.LOST), (1260, self.LOST))

        def opens(alarm, issue, checkpoint=None):
            alarm["issue"] = 42

        with mock.patch.object(health, "_close_issue", return_value=failing), \
                mock.patch.object(health, "_open_issue", side_effect=opens):
            out, _ = health._watch_act(state, T0 + 1320)
        self.assertEqual(out["act_alarm"], "raised")
        self.assertEqual(state["act_alarm"]["issue"], 42)
        self.assertNotEqual(state["act_alarm"]["ref"], "act:100")
        self.assertEqual(state["act_recovery"]["act:100"]["issue"], 41)
        # The successor's own recovery is exercised
        # while the predecessor's close is still
        # pending: its answered draft earns its own
        # recovered stimulus, and its failed close
        # is retained beside — never over — the
        # predecessor's record.
        self.act_runs("moltbook-general", (1500, self.ANSWERED))
        successor_ref = state["act_alarm"]["ref"]
        with mock.patch.object(health, "_close_issue", return_value=failing):
            out, _ = health._watch_act(state, T0 + 1560)
        recovered = [s for s in self.inbox() if s.get("kind") == "recovered"]
        self.assertEqual([s["ref"] for s in recovered].count(successor_ref), 1)
        self.assertEqual(sorted(state["act_recovery"]), sorted(["act:100", successor_ref]))
        self.assertEqual(state["act_recovery"]["act:100"]["issue"], 41)
        self.assertEqual(state["act_recovery"][successor_ref]["issue"], 42)
        # Two days on, the answered draft has left
        # the log window; the saved recoveries still
        # retry and settle, each on its own record.
        with mock.patch.object(health, "_close_issue", return_value={}) as close:
            out, _ = health._watch_act(state, T0 + 2 * 86400)
        self.assertIsNone(state["act_recovery"])
        self.assertEqual(sorted(c.args[0]["issue"] for c in close.call_args_list), [41, 42])
        self.assertIn("answered again", close.call_args.args[1])

    def test_a_failed_memory_recovery_close_is_retained_apart_from_a_new_outage(self):
        # Embeddings recover but the first close GET
        # fails: the recovery is checkpointed in its
        # own record before the close is sent and the
        # alarm slot frees, so a successor outage
        # raises its own alarm (its own ref, issue
        # and stimulus) while the retained record
        # keeps retrying its close on its own.
        old_ref = f"memory:{int(T0 - 3600)}"
        state = {"memory_alarm": {"ref": old_ref, "opened_at": T0 - 3600,
                                  "since": T0 - 3600, "issue": 41, "checks": 2},
                 "memory_down": 2, "memory_down_since": T0 - 3600}
        failing = {"issue_error": "the alarm issue's state could not be verified before"
                                  " its recovery close; the next check tries again"}

        def ok(now):
            return {"embeddings": "ok"}

        def down(now):
            return {"embeddings": "down", "error": "boom"}

        with mock.patch.object(health, "memory_status", side_effect=ok), \
                mock.patch.object(health, "_close_issue", return_value=failing):
            out = health._watch_memory(state, T0)
        self.assertEqual(out["memory_alarm"], "closing")
        self.assertIsNone(state["memory_alarm"])
        recovery = state["memory_recovery"][old_ref]
        self.assertEqual((recovery["issue"], recovery["recovered_at"]), (41, T0))
        self.assertIn("worked again", recovery["close_note"])
        # The recovery transition was checkpointed
        # before the close: the saved state already
        # holds the record with the slot free.
        saved = self.state()
        self.assertIsNone(saved["memory_alarm"])
        self.assertIn(old_ref, saved["memory_recovery"])
        # Embeddings fail again: two checks raise a
        # successor beside the retained recovery.
        def opens(alarm, issue, checkpoint=None):
            alarm["issue"] = 42

        with mock.patch.object(health, "memory_status", side_effect=down), \
                mock.patch.object(health, "_close_issue", return_value=failing), \
                mock.patch.object(health, "_open_issue", side_effect=opens):
            health._watch_memory(state, T0 + QUARTER)
            self.assertIsNone(state["memory_alarm"])
            out = health._watch_memory(state, T0 + 2 * QUARTER)
        self.assertEqual(out["memory_alarm"], "raised")
        self.assertEqual(state["memory_alarm"]["issue"], 42)
        self.assertNotEqual(state["memory_alarm"]["ref"], old_ref)
        self.assertEqual(state["memory_recovery"][old_ref]["issue"], 41)
        successor = state["memory_alarm"]["ref"]
        raised = [s for s in self.inbox() if s.get("kind") == "alarm" and s["ref"] == successor]
        self.assertEqual(len(raised), 1)
        # The retained close settles on its own
        # record while the successor stays open.
        with mock.patch.object(health, "memory_status", side_effect=down), \
                mock.patch.object(health, "_close_issue", return_value={}) as close:
            out = health._watch_memory(state, T0 + 3 * QUARTER)
        self.assertIsNone(state["memory_recovery"])
        self.assertEqual(close.call_args.args[0]["issue"], 41)
        self.assertEqual(out["memory_alarm"], "open")
        self.assertEqual(state["memory_alarm"]["issue"], 42)

    def test_the_watch_mark_survives_a_save_load_round_trip(self):
        # Control: an uninterrupted save/load
        # keeps the mark matching, so the next
        # on-time check extends the watch. A
        # rollback that settles the alarm in the
        # persisted file without recomputing the
        # mark restarts the coverage instead.
        sibling = {"ref": f"outage:{int(T0 + 5)}", "opened_at": T0 + 5,
                   "first_failed_at": T0 + 5}
        state = {**json.loads(json.dumps(health.FRESH)),
                 "alarm": sibling, "pending_recovery": [], "failures": 2,
                 "first_failed_at": T0 + 5, "last_ok_at": T0 - 60,
                 "last_error": "HTTP 401", "model_history": [],
                 "model_history_watch": [T0 - 8000, T0 + 100]}
        state["model_history_watch_mark"] = health._model_watch_mark(state)
        health.save(state)
        loaded = health.load()
        health._stamp_model_watch(loaded, T0 + 1000)
        self.assertEqual(loaded["model_history_watch"], [T0 - 8000, T0 + 1000])
        # The rollback settles the sibling in the
        # persisted state, preserving watch and
        # mark: the loaded mark no longer matches.
        persisted = self.state()
        persisted.update(alarm=None, failures=0, first_failed_at=None,
                         last_ok_at=T0 + 1100, last_error=None)
        (self.root / "state" / "health.json").write_text(json.dumps(persisted))
        loaded = health.load()
        health._stamp_model_watch(loaded, T0 + 1300)
        self.assertEqual(loaded["model_history_watch"], [T0 + 1300, T0 + 1300])

    def test_the_memory_recovery_is_checkpointed_before_its_close_is_sent(self):
        # At the moment the recovery close is
        # dispatched, the persisted state already
        # holds the slot free and the recovery
        # record for issue 41: a stop inside the
        # close cannot lose the obligation.
        old_ref = f"memory:{int(T0 - 3600)}"
        state = {"memory_alarm": {"ref": old_ref, "opened_at": T0 - 3600,
                                  "since": T0 - 3600, "issue": 41, "checks": 2},
                 "memory_down": 2, "memory_down_since": T0 - 3600}
        seen = {}

        def close(alarm, comment, checkpoint=None):
            saved = self.state()
            seen["memory_alarm"] = saved["memory_alarm"]
            seen["recovery"] = saved["memory_recovery"][old_ref]
            return {"issue_error": "the alarm issue's state could not be verified before "
                                   "its recovery close; the next check tries again"}

        with mock.patch.object(health, "memory_status",
                               side_effect=lambda now: {"embeddings": "ok"}), \
                mock.patch.object(health, "_close_issue", side_effect=close):
            health._watch_memory(state, T0)
        self.assertIsNone(seen["memory_alarm"])
        self.assertEqual(seen["recovery"]["issue"], 41)

    def _undo_alarm(self, **overrides):
        alarm = {"issue": 41, "ref": f"outage:{T0}", "first_failed_at": T0,
                 "close_attempted_at": T0 + QUARTER, "recovery_commented": True,
                 "undo_owed": {"repo": "tiny-terminal/brain", "number": 41,
                               "closed_at": "2026-11-11T12:15:00Z",
                               "title": "Another incident entirely"}}
        alarm.update(overrides)
        return alarm

    def _fake_api(self, standing, reopen_reply=None):
        from teeny_hands.gh.client import GitHubApi
        api = mock.Mock()
        api.issue.return_value = standing
        api.call.return_value = []
        api.reopen_issue.return_value = reopen_reply or {"state": "open"}
        patcher = mock.patch.object(GitHubApi, "from_settings", return_value=api)
        patcher.start()
        self.addCleanup(patcher.stop)
        return api

    def test_a_saved_undo_never_undoes_a_later_closure(self):
        # The saved title and closure stamp still
        # match, but the event history shows a
        # reopen after the owed closure: the
        # standing closure is a later one (an
        # operator's), and the saved obligation
        # alone must not reopen it. The obligation
        # stays for an operator to settle.
        alarm = self._undo_alarm()
        api = self._fake_api({"state": "closed", "title": "Another incident entirely",
                              "closed_at": "2026-11-11T12:15:00Z"})
        api.call.return_value = [{"event": "reopened", "created_at": "2026-11-11T12:20:00Z"},
                                 {"event": "closed", "created_at": "2026-11-11T12:15:00Z"}]
        out = health._close_issue(alarm, "Closing.")
        api.reopen_issue.assert_not_called()
        self.assertTrue(out.get("undo_owed"))

    def test_a_saved_undo_is_settled_before_the_already_closed_success(self):
        # A witnessed wrong close whose reopen failed:
        # the retry reads the issue still closed under
        # the retitle. The generic already-closed
        # success must not retire the saved undo while
        # that closure stands — the undo settles first
        # and the issue is reopened.
        alarm = self._undo_alarm()
        api = self._fake_api({"state": "closed", "title": "Another incident entirely",
                              "closed_at": "2026-11-11T12:15:00Z"})
        out = health._close_issue(alarm, "Closing.")
        api.reopen_issue.assert_called_once()
        self.assertNotIn("undo_owed", alarm)
        self.assertTrue(out.get("retitled"))
        self.assertNotIn("undo_owed", out)

    def test_a_saved_undo_reopen_settles_against_a_replacement_closure(self):
        # The retry's preflight reads pass — the
        # standing closure is still the owed one —
        # but the closure changes after the last
        # read: an operator recloses inside the
        # window and the retry's reopen by number
        # undoes their closure instead. Open state
        # alone must not retire the obligation as
        # repaired: like the immediate path, the
        # resumed reopen settles against the event
        # history first, and a replacement closure
        # keeps the debt for an operator.
        alarm = self._undo_alarm()
        api = self._fake_api({"state": "closed", "title": "Another incident entirely",
                              "closed_at": "2026-11-11T12:15:00Z"})
        api.call.side_effect = [
            [{"event": "closed", "created_at": "2026-11-11T12:15:00Z"}],
            [{"event": "closed", "created_at": "2026-11-11T12:15:00Z"},
             {"event": "closed", "created_at": "2026-11-11T12:25:00Z"}],
        ]
        out = health._close_issue(alarm, "Closing.")
        api.reopen_issue.assert_called_once()
        self.assertTrue(out.get("undo_owed"))
        self.assertIn("undo_owed", alarm)
        self.assertTrue(alarm["undo_owed"].get("operator"))

    def test_an_unreadable_settlement_history_keeps_the_undo_for_the_next_check(self):
        # Two checks: the retry's reopen lands but
        # the settlement history cannot be read, so
        # the undo stays owed without an operator
        # mark. The next check finds the issue open
        # and the history readable at last — and it
        # shows a replacement closure the unreadable
        # read could not. Open state alone must not
        # retire the obligation as repaired: the
        # open-standing settlement reads the history
        # first, and the replacement keeps the debt
        # for an operator.
        alarm = self._undo_alarm()
        api = self._fake_api({"state": "closed", "title": "Another incident entirely",
                              "closed_at": "2026-11-11T12:15:00Z"})
        api.call.side_effect = [
            [{"event": "closed", "created_at": "2026-11-11T12:15:00Z"}],
            RuntimeError("history unreadable"),
        ]
        out = health._close_issue(alarm, "Closing.")
        api.reopen_issue.assert_called_once()
        self.assertTrue(out.get("undo_owed"))
        self.assertIn("undo_owed", alarm)
        self.assertFalse(alarm["undo_owed"].get("operator"))
        api.issue.return_value = {"state": "open", "title": "Another incident entirely"}
        api.call.side_effect = [
            [{"event": "closed", "created_at": "2026-11-11T12:15:00Z"},
             {"event": "closed", "created_at": "2026-11-11T12:25:00Z"}],
        ]
        out = health._close_issue(alarm, "Closing.")
        self.assertTrue(out.get("undo_owed"))
        self.assertIn("undo_owed", alarm)
        self.assertTrue(alarm["undo_owed"].get("operator"))

    def test_an_open_standing_undo_with_unreadable_history_stays_owed(self):
        # The issue stands open at the retry, but
        # the event history cannot be read: nothing
        # proves the reopen undid the owed closure
        # rather than a replacement, so the undo
        # stays owed for the next check instead of
        # retiring on open state alone.
        alarm = self._undo_alarm()
        api = self._fake_api({"state": "open", "title": "Another incident entirely"})
        api.call.side_effect = RuntimeError("history unreadable")
        out = health._close_issue(alarm, "Closing.")
        api.reopen_issue.assert_not_called()
        self.assertTrue(out.get("undo_owed"))
        self.assertIn("undo_owed", alarm)
        self.assertFalse(alarm["undo_owed"].get("operator"))

    def test_a_replacement_verdict_still_invalidates_the_listing(self):
        # The retry's reopen lands and settlement
        # finds a replacement closure: the undo
        # stays owed for an operator, but the
        # reopen already stands confirmed, so the
        # stale closed listing is invalidated
        # independently of the attribution verdict.
        # A failed invalidation stays owed beside
        # the operator obligation — never as the
        # cache-only debt that would retire the
        # undo — and the operator guard retries it
        # on the next check.
        alarm = self._undo_alarm()
        api = self._fake_api({"state": "closed", "title": "Another incident entirely",
                              "closed_at": "2026-11-11T12:15:00Z"})
        api.call.side_effect = [
            [{"event": "closed", "created_at": "2026-11-11T12:15:00Z"}],
            [{"event": "closed", "created_at": "2026-11-11T12:15:00Z"},
             {"event": "closed", "created_at": "2026-11-11T12:25:00Z"}],
        ]
        with mock.patch.object(health, "_forget_issue_listing", return_value=False) as forget:
            out = health._close_issue(alarm, "Closing.")
        forget.assert_called_once_with("tiny-terminal", "brain")
        self.assertTrue(out.get("undo_owed"))
        self.assertTrue(alarm["undo_owed"].get("operator"))
        self.assertTrue(alarm["undo_owed"].get("forget_listing"))
        self.assertNotIn("cache_forget_owed", alarm)
        with mock.patch.object(health, "_forget_issue_listing", return_value=True) as forget:
            out = health._close_issue(alarm, "Closing.")
        forget.assert_called_once_with("tiny-terminal", "brain")
        self.assertTrue(out.get("undo_owed"))
        self.assertTrue(alarm["undo_owed"].get("operator"))
        self.assertNotIn("forget_listing", alarm["undo_owed"])

    def test_a_sidecar_operator_verdict_survives_an_equal_stage_merge(self):
        # The checkpoint updated the sidecar but
        # the primary replacement failed: both
        # copies stand at the undo stage, and the
        # sidecar's undo carries the operator
        # verdict the primary's lacks. The merge
        # must carry the verdict monotonically
        # between the matching undo records, or
        # the restored record bypasses the
        # operator guard and settles on open state.
        undo = {"repo": "tiny-terminal/brain", "number": 41,
                "closed_at": "2026-11-11T12:15:00Z",
                "title": "Another incident entirely"}
        primary = {"ref": f"outage:{int(T0)}", "opened_at": T0, "issue": 41,
                   "close_superseded_by_retitle": True, "undo_owed": dict(undo)}
        sidecar = {**primary, "undo_owed": {**undo, "operator": True,
                                            "forget_listing": True}}
        merged = health._merge_sidecar_progress(primary, sidecar)
        self.assertTrue(merged["undo_owed"].get("operator"))
        self.assertTrue(merged["undo_owed"].get("forget_listing"))
        # A primary copy that already settled its
        # undo into the cache debt keeps its
        # precedence: the stale sidecar undo,
        # operator verdict and all, revives
        # nothing over the later stage.
        settled = {**primary, "cache_forget_owed": {"repo": "tiny-terminal/brain"}}
        settled.pop("undo_owed")
        merged = health._merge_sidecar_progress(settled, sidecar)
        self.assertEqual(merged["cache_forget_owed"], {"repo": "tiny-terminal/brain"})
        self.assertNotIn("undo_owed", merged)

    def _closed_alarm(self, **overrides):
        alarm = {"issue": 41, "ref": f"outage:{int(T0)}", "first_failed_at": T0,
                 "close_attempted_at": T0 + QUARTER, "recovery_commented": True,
                 "verified_issue_title": f"Teeny's model is not answering (since {health._when(T0)})"}
        alarm.update(overrides)
        return alarm

    def test_an_already_closed_issue_under_this_incidents_title_settles(self):
        # The close landed (or an operator closed the
        # incident's own issue): the standing title is
        # this incident's, so the already-closed read
        # settles the close without another PATCH.
        alarm = self._closed_alarm()
        api = self._fake_api({"state": "closed", "title": alarm["verified_issue_title"],
                              "closed_at": "2026-11-11T12:15:00Z"})
        out = health._close_issue(alarm, "Closing.")
        self.assertEqual(out, {})
        api.reopen_issue.assert_not_called()
        api.close_issue.assert_not_called()
        self.assertEqual(self.gh.requests("PATCH"), [])

    def test_an_already_closed_issue_under_another_title_stays_unresolved(self):
        # The issue was retitled after the final GET,
        # the PATCH landed and its reply was lost: no
        # witness survived. `state=closed` alone must
        # not settle that closure as this incident's
        # successful close — the outcome stays
        # unresolved, the record stays pending, and
        # nothing reopens an issue health cannot
        # prove it closed.
        alarm = self._closed_alarm()
        api = self._fake_api({"state": "closed", "title": "Another incident entirely",
                              "closed_at": "2026-11-11T12:15:00Z"})
        out = health._close_issue(alarm, "Closing.")
        self.assertIn("unresolved", out.get("issue_error") or "")
        self.assertNotIn("retitled", out)
        self.assertNotIn("undo_owed", out)
        self.assertNotIn("close_superseded_by_retitle", alarm)
        self.assertNotIn("undo_owed", alarm)
        api.reopen_issue.assert_not_called()
        api.close_issue.assert_not_called()
        self.assertEqual(self.gh.requests("PATCH"), [])

    def test_an_already_closed_issue_with_an_unreadable_title_stays_unresolved(self):
        # A closed read whose title cannot be read
        # proves no verified close either: the
        # outcome stays unresolved instead of
        # settling on the state alone.
        alarm = self._closed_alarm()
        api = self._fake_api({"state": "closed", "title": None,
                              "closed_at": "2026-11-11T12:15:00Z"})
        out = health._close_issue(alarm, "Closing.")
        self.assertIn("unresolved", out.get("issue_error") or "")
        api.reopen_issue.assert_not_called()
        api.close_issue.assert_not_called()
        self.assertEqual(self.gh.requests("PATCH"), [])

    def test_an_already_closed_issue_under_another_title_retires_without_an_attempt(self):
        # No close was ever sent for this
        # incident, so a closure under another
        # title cannot be our lost-reply PATCH:
        # an operator closed it, and the alarm
        # retires without a write instead of
        # staying unresolved forever.
        alarm = self._closed_alarm(close_attempted_at=None)
        api = self._fake_api({"state": "closed", "title": "Another incident entirely",
                              "closed_at": "2026-11-11T12:15:00Z"})
        out = health._close_issue(alarm, "Closing.")
        self.assertTrue(out.get("retitled"))
        self.assertTrue(out.get("already_closed_other_title"))
        self.assertTrue(alarm["close_superseded_by_retitle"])
        api.reopen_issue.assert_not_called()
        api.close_issue.assert_not_called()
        self.assertEqual(self.gh.requests("PATCH"), [])

    def test_a_legacy_first_close_binds_the_standing_title_before_dispatch(self):
        # A legacy cron record binds no exact
        # title and has no attempt standing: the
        # first close reads the issue's identity,
        # persists the family-matching title as
        # the binding, and only then dispatches —
        # so a lost reply can settle on the retry.
        alarm = {"issue": 41, "ref": f"cron:{int(T0)}", "opened_at": T0,
                 "recovery_commented": True}
        title = f"Teeny's cron jobs stopped running (since {health._when(T0)})"
        api = self._fake_api({"state": "open", "title": title})
        checkpoints = []
        with mock.patch.object(health.gh, "close_issue",
                               return_value={"closed_issue": "tiny-terminal/brain",
                                             "closed_title": title,
                                             "closed_at": "2026-11-11T12:15:00Z"}) as close:
            out = health._close_issue(alarm, "Closing.",
                                      checkpoint=lambda: checkpoints.append(
                                          alarm.get("verified_issue_title")))
        self.assertEqual(out, {})
        self.assertEqual(alarm["verified_issue_title"], title)
        self.assertIn(title, checkpoints)
        close.assert_called_once()
        api.close_issue.assert_not_called()

    def test_a_legacy_first_close_under_another_family_writes_nothing(self):
        # The standing title is outside this
        # lane's family: the issue is another
        # incident's now, and the first close
        # retires without any write.
        alarm = {"issue": 41, "ref": f"cron:{int(T0)}", "opened_at": T0,
                 "recovery_commented": True}
        api = self._fake_api({"state": "open", "title": "Another incident entirely"})
        with mock.patch.object(health.gh, "close_issue") as close:
            out = health._close_issue(alarm, "Closing.")
        self.assertTrue(out.get("retitled"))
        self.assertTrue(alarm["close_superseded_by_retitle"])
        close.assert_not_called()
        api.close_issue.assert_not_called()
        self.assertEqual(self.gh.requests("PATCH"), [])

    def test_a_legacy_close_found_closed_under_its_family_title_settles(self):
        # The legacy issue already stands closed
        # under a title in this lane's family:
        # binding it settles the close with no
        # write at all.
        alarm = {"issue": 41, "ref": f"cron:{int(T0)}", "opened_at": T0,
                 "recovery_commented": True}
        title = f"Teeny's cron jobs stopped running (since {health._when(T0)})"
        api = self._fake_api({"state": "closed", "title": title,
                              "closed_at": "2026-11-11T12:15:00Z"})
        with mock.patch.object(health.gh, "close_issue") as close:
            out = health._close_issue(alarm, "Closing.")
        self.assertEqual(out, {})
        self.assertEqual(alarm["verified_issue_title"], title)
        close.assert_not_called()
        api.close_issue.assert_not_called()

    def test_a_readback_confirmed_close_under_another_title_stays_pending(self):
        # The hand confirmed the closure only by
        # read-back (no PATCH witness), and the
        # confirmation read finds the issue
        # closed under another title: a GET title
        # can only hold the close pending, never
        # authorize a reopen — persisting an undo
        # from it would let the next check reopen
        # a closure an operator may have made
        # after a valid close.
        alarm = {"issue": 41, "ref": f"outage:{int(T0)}", "first_failed_at": T0,
                 "recovery_commented": True}
        expected = f"Teeny's model is not answering (since {health._when(T0)})"
        standing = {"state": "open", "title": expected}
        after = {"state": "closed", "title": "Another incident entirely",
                 "closed_at": "2026-11-11T12:15:00Z"}
        api = mock.Mock()
        api.issue.side_effect = [standing, standing, after]
        from teeny_hands.gh.client import GitHubApi
        with mock.patch.object(GitHubApi, "from_settings", return_value=api), \
                mock.patch.object(health.gh, "close_issue",
                                  return_value={"closed_issue": "tiny-terminal/brain",
                                                "confirmed_by_readback": True}):
            out = health._close_issue(alarm, "Closing.")
        self.assertIn("unresolved", out.get("issue_error") or "")
        self.assertNotIn("undo_owed", out)
        self.assertNotIn("undo_owed", alarm)
        self.assertFalse(alarm.get("close_superseded_by_retitle"))
        api.reopen_issue.assert_not_called()
        api.close_issue.assert_not_called()
        # The retry reads the same standing
        # closure — same title, same closed_at —
        # and must reach the same pending answer:
        # a read-back alone never authorizes a
        # reopen, on the first check or any later
        # one, and no second close is sent.
        api.issue.side_effect = [after, after, after]
        with mock.patch.object(GitHubApi, "from_settings", return_value=api), \
                mock.patch.object(health.gh, "close_issue") as close_again:
            retry = health._close_issue(alarm, "Closing.")
        self.assertIn("unresolved", retry.get("issue_error") or "")
        self.assertNotIn("undo_owed", retry)
        self.assertNotIn("undo_owed", alarm)
        api.reopen_issue.assert_not_called()
        close_again.assert_not_called()

    def test_a_failed_confirmation_read_without_a_witness_stays_retryable(self):
        # A read-back-only confirmation carries no
        # PATCH witness: when the confirmation
        # read itself fails, nothing proves the
        # close hit this incident's issue, so the
        # outcome stays retryable instead of
        # retiring as a verified success.
        alarm = {"issue": 41, "ref": f"outage:{int(T0)}", "first_failed_at": T0,
                 "recovery_commented": True}
        expected = f"Teeny's model is not answering (since {health._when(T0)})"
        standing = {"state": "open", "title": expected}
        api = mock.Mock()
        api.issue.side_effect = [standing, standing, RuntimeError("down")]
        from teeny_hands.gh.client import GitHubApi
        with mock.patch.object(GitHubApi, "from_settings", return_value=api), \
                mock.patch.object(health.gh, "close_issue",
                                  return_value={"closed_issue": "tiny-terminal/brain",
                                                "confirmed_by_readback": True}):
            out = health._close_issue(alarm, "Closing.")
        self.assertIn("next check tries again", out.get("issue_error") or "")
        self.assertNotIn("undo_owed", alarm)
        api.reopen_issue.assert_not_called()

    def test_a_title_less_closed_reply_stays_pending_when_the_issue_reads_open(self):
        # A PATCH reply that reports closed without
        # its title carries no witness: when the
        # confirmation read then shows the issue
        # open, the close is unverified and stays
        # retryable — never a verified success on
        # a reply that named no closure.
        alarm = {"issue": 41, "ref": f"outage:{int(T0)}", "first_failed_at": T0,
                 "recovery_commented": True}
        expected = f"Teeny's model is not answering (since {health._when(T0)})"
        standing = {"state": "open", "title": expected}
        api = mock.Mock()
        api.issue.side_effect = [standing, standing, standing]
        from teeny_hands.gh.client import GitHubApi
        with mock.patch.object(GitHubApi, "from_settings", return_value=api), \
                mock.patch.object(health.gh, "close_issue",
                                  return_value={"closed_issue": "tiny-terminal/brain"}):
            out = health._close_issue(alarm, "Closing.")
        self.assertIn("next check tries again", out.get("issue_error") or "")
        self.assertNotIn("undo_owed", alarm)
        api.reopen_issue.assert_not_called()

    def test_a_failed_identity_read_before_the_comment_posts_nothing(self):
        # The binding read verified the title, but
        # the identity read immediately before the
        # recovery comment fails: the comment is a
        # public write by number that cannot be
        # withdrawn, so nothing posts and the
        # close waits.
        alarm = {"issue": 41, "ref": f"outage:{int(T0)}", "first_failed_at": T0}
        expected = f"Teeny's model is not answering (since {health._when(T0)})"
        standing = {"state": "open", "title": expected}
        api = mock.Mock()
        api.issue.side_effect = [standing, None]
        from teeny_hands.gh.client import GitHubApi
        with mock.patch.object(GitHubApi, "from_settings", return_value=api), \
                mock.patch.object(health.gh, "comment") as comment, \
                mock.patch.object(health.gh, "close_issue") as close:
            out = health._close_issue(alarm, "Closing.")
        self.assertIn("recovery comment", out.get("issue_error") or "")
        comment.assert_not_called()
        close.assert_not_called()
        self.assertFalse(alarm.get("recovery_commented"))

    def test_a_pre_upgrade_cron_title_binds_by_its_iso_missed_slot(self):
        # A pre-upgrade cron record's title carries
        # the earliest missed slot in ISO form
        # while its ref holds the check time: the
        # ISO stamp at or before opened_at binds,
        # so the recovery close runs instead of
        # waiting for a person forever.
        import datetime as dt
        missed = dt.datetime.fromtimestamp(T0, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        alarm = {"issue": 41, "ref": f"cron:{int(T0 + 3600)}", "opened_at": T0 + 3600,
                 "recovery_commented": True}
        title = f"Teeny's cron jobs stopped running (since {missed})"
        import datetime as dt
        created = dt.datetime.fromtimestamp(T0 + 30, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        api = self._fake_api({"state": "open", "title": title, "created_at": created})
        api.call.return_value = []
        with mock.patch.object(health.gh, "close_issue",
                               return_value={"closed_issue": "tiny-terminal/brain",
                                             "closed_title": title,
                                             "closed_at": "2026-11-11T12:15:00Z"}):
            out = health._close_issue(alarm, "Closing.")
        self.assertEqual(out, {})
        self.assertEqual(alarm.get("verified_issue_title"), title)
        api.reopen_issue.assert_not_called()

    def test_a_guard_styled_playbook_title_binds_its_legacy_record(self):
        # The old hand published the playbook title
        # through guard styling, which strips the
        # `-dyor` disclaimer from the name the ref
        # keeps raw: the styled title the guard
        # actually emits binds the legacy record.
        alarm = {"issue": 41, "ref": f"playbook:clean-dyor:{int(T0)}", "opened_at": T0,
                 "recovery_commented": True}
        title = f"Teeny's playbook clean has failed 4 runs in a row (since {health._when(T0)})"
        import datetime as dt
        created = dt.datetime.fromtimestamp(T0 + 30, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        api = self._fake_api({"state": "open", "title": title, "created_at": created})
        api.call.return_value = []
        with mock.patch.object(health.gh, "close_issue",
                               return_value={"closed_issue": "tiny-terminal/brain",
                                             "closed_title": title,
                                             "closed_at": "2026-11-11T12:15:00Z"}):
            out = health._close_issue(alarm, "Closing.")
        self.assertEqual(out, {})
        self.assertEqual(alarm.get("verified_issue_title"), title)
        api.reopen_issue.assert_not_called()

    def test_a_styled_title_collision_needs_independent_evidence(self):
        # `clean` and `clean-dyor` failing in the
        # same minute publish the same styled title:
        # the title alone cannot tell this record's
        # issue from the other playbook's. A rename
        # from another incident's alarm title proves
        # repurposing and settles as retitled; a
        # harmless edit restored to the standing
        # title does not. Without filing evidence
        # the close waits; a late filing ties to
        # the incident by its notice body, or asks
        # an operator when no evidence ties it.
        import datetime as dt
        title = f"Teeny's playbook clean has failed 4 runs in a row (since {health._when(T0)})"
        other = f"Teeny's playbook clean has failed 4 runs in a row (since {health._when(T0 - 3600)})"
        created = dt.datetime.fromtimestamp(T0 + 30, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        closed = {"closed_issue": "tiny-terminal/brain", "closed_title": title,
                  "closed_at": "2026-11-11T12:15:00Z"}
        alarm = {"issue": 41, "ref": f"playbook:clean-dyor:{int(T0)}", "opened_at": T0,
                 "recovery_commented": True}
        api = self._fake_api({"state": "open", "title": title, "created_at": created})
        api.call.return_value = [{"event": "renamed", "created_at": created,
                                  "rename": {"from": other, "to": title}}]
        with mock.patch.object(health.gh, "close_issue") as close:
            out = health._close_issue(alarm, "Closing.")
        self.assertTrue(out.get("retitled"))
        close.assert_not_called()
        # A one-way rename from a title outside the
        # playbook pattern into the standing title
        # is not a restored title: the number may
        # name a stranger's filing retitled to look
        # like this incident's, so the history
        # stays unresolved and nothing closes.
        alarm = {"issue": 41, "ref": f"playbook:clean-dyor:{int(T0)}", "opened_at": T0,
                 "recovery_commented": True}
        api = self._fake_api({"state": "open", "title": title, "created_at": created})
        api.call.return_value = [{"event": "renamed", "created_at": created,
                                  "rename": {"from": "Investigate imports", "to": title}}]
        with mock.patch.object(health.gh, "close_issue") as close:
            out = health._close_issue(alarm, "Closing.")
        self.assertIn("could not be verified", out.get("issue_error") or "")
        close.assert_not_called()
        # An edit that starts at this incident's
        # verified title and later restores it is
        # harmless: the operator's detour does not
        # change whose issue this is.
        alarm = {"issue": 41, "ref": f"playbook:clean-dyor:{int(T0)}", "opened_at": T0,
                 "recovery_commented": True}
        api = self._fake_api({"state": "open", "title": title, "created_at": created})
        api.call.return_value = [{"event": "renamed", "created_at": created,
                                  "rename": {"from": title, "to": "old"}},
                                 {"event": "renamed", "created_at": created,
                                  "rename": {"from": "old", "to": title}}]
        with mock.patch.object(health.gh, "close_issue", return_value=closed) as close:
            out = health._close_issue(alarm, "Closing.")
        self.assertEqual(out, {})
        close.assert_called_once()
        alarm = {"issue": 41, "ref": f"playbook:clean-dyor:{int(T0)}", "opened_at": T0,
                 "recovery_commented": True}
        api = self._fake_api({"state": "open", "title": title})
        api.call.return_value = []
        with mock.patch.object(health.gh, "close_issue") as close:
            out = health._close_issue(alarm, "Closing.")
        self.assertIn("could not be verified", out.get("issue_error") or "")
        close.assert_not_called()
        # The `clean` record itself is ambiguous:
        # it is the styled form `clean-dyor` could
        # produce, so a missing created_at leaves
        # it unverified too, while a prompt filing
        # with a readable history binds.
        alarm = {"issue": 41, "ref": f"playbook:clean:{int(T0)}", "opened_at": T0,
                 "recovery_commented": True}
        api = self._fake_api({"state": "open", "title": title})
        api.call.return_value = []
        with mock.patch.object(health.gh, "close_issue") as close:
            out = health._close_issue(alarm, "Closing.")
        self.assertIn("could not be verified", out.get("issue_error") or "")
        close.assert_not_called()
        alarm = {"issue": 41, "ref": f"playbook:clean:{int(T0)}", "opened_at": T0,
                 "recovery_commented": True}
        api = self._fake_api({"state": "open", "title": title, "created_at": created})
        api.call.return_value = []
        with mock.patch.object(health.gh, "close_issue", return_value=closed) as close:
            out = health._close_issue(alarm, "Closing.")
        self.assertEqual(out, {})
        close.assert_called_once()
        # A notice filed two hours after the alarm
        # opened (the first create met an outage)
        # binds on its body only when the body
        # distinguishes this playbook. The hand
        # styles the body before posting, so the
        # published body says `clean` — the very
        # name the `clean` playbook publishes too:
        # styling erased the distinction, so the
        # styled body ties nothing and an operator
        # must confirm the late filing.
        late = dt.datetime.fromtimestamp(T0 + 7200, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        styled_body = (f"The last 4 run(s) of the clean playbook in a row failed.\n\n"
                       f"- failing since: {health._when(T0)}\n")
        alarm = {"issue": 41, "ref": f"playbook:clean-dyor:{int(T0)}", "opened_at": T0,
                 "recovery_commented": True}
        api = self._fake_api({"state": "open", "title": title, "created_at": late,
                              "body": styled_body})
        api.call.return_value = []
        with mock.patch.object(health.gh, "close_issue") as close:
            out = health._close_issue(alarm, "Closing.")
        self.assertIn("operator must confirm", out.get("issue_error") or "")
        close.assert_not_called()
        # The raw name verbatim still distinguishes:
        # no neighbouring playbook publishes
        # `clean-dyor`, so a body carrying it (an
        # older, unstyled filing) ties the late
        # notice to this record.
        raw_body = (f"The last 4 run(s) of the clean-dyor playbook in a row failed.\n\n"
                    f"- failing since: {health._when(T0)}\n")
        alarm = {"issue": 41, "ref": f"playbook:clean-dyor:{int(T0)}", "opened_at": T0,
                 "recovery_commented": True}
        api = self._fake_api({"state": "open", "title": title, "created_at": late,
                              "body": raw_body})
        api.call.return_value = []
        with mock.patch.object(health.gh, "close_issue", return_value=closed) as close:
            out = health._close_issue(alarm, "Closing.")
        self.assertEqual(out, {})
        close.assert_called_once()
        # The collision from the other side: a
        # legacy `clean` alarm whose number now
        # resolves to `clean-dyor`'s late notice —
        # same minute, same run count, the same
        # published title and styled body. The
        # styled name cannot tell the two
        # playbooks apart, so the other
        # playbook's issue is never closed on it.
        alarm = {"issue": 41, "ref": f"playbook:clean:{int(T0)}", "opened_at": T0,
                 "recovery_commented": True}
        api = self._fake_api({"state": "open", "title": title, "created_at": late,
                              "body": styled_body})
        api.call.return_value = []
        with mock.patch.object(health.gh, "close_issue") as close:
            out = health._close_issue(alarm, "Closing.")
        self.assertIn("operator must confirm", out.get("issue_error") or "")
        close.assert_not_called()
        # A styled name no neighbour publishes
        # still ties its late filing: styling
        # rewrites this playbook's em dash, and
        # neither disclaimer-suffixed neighbour
        # publishes the rewritten form, so the
        # published body proves this record.
        odd_title = f"Teeny's playbook a, b, has failed 4 runs in a row (since {health._when(T0)})"
        odd_closed = {"closed_issue": "tiny-terminal/brain", "closed_title": odd_title,
                      "closed_at": "2026-11-11T12:15:00Z"}
        odd_body = (f"The last 4 run(s) of the a, b, playbook in a row failed.\n\n"
                    f"- failing since: {health._when(T0)}\n")
        alarm = {"issue": 41, "ref": f"playbook:a—b,:{int(T0)}", "opened_at": T0,
                 "recovery_commented": True}
        api = self._fake_api({"state": "open", "title": odd_title, "created_at": late,
                              "body": odd_body})
        api.call.return_value = []
        with mock.patch.object(health.gh, "close_issue", return_value=odd_closed) as close:
            out = health._close_issue(alarm, "Closing.")
        self.assertEqual(out, {})
        close.assert_called_once()
        alarm = {"issue": 41, "ref": f"playbook:clean-dyor:{int(T0)}", "opened_at": T0,
                 "recovery_commented": True}
        api = self._fake_api({"state": "open", "title": title, "created_at": late})
        api.call.return_value = []
        with mock.patch.object(health.gh, "close_issue") as close:
            out = health._close_issue(alarm, "Closing.")
        self.assertIn("operator must confirm", out.get("issue_error") or "")
        close.assert_not_called()

    def test_a_failed_first_identity_read_waits_instead_of_closing(self):
        # The first identity read answers no issue
        # (None) while a later read would succeed:
        # falling through would skip the
        # reopen-history check and could close an
        # issue an operator reopened. The close
        # stops at the first read — exactly one
        # identity read, no close sent.
        alarm = self._closed_alarm()
        api = self._fake_api(None)
        api.issue.side_effect = [None, {"state": "open",
                                        "title": alarm["verified_issue_title"]}]
        with mock.patch.object(health.gh, "close_issue") as close:
            out = health._close_issue(alarm, "Closing.")
        self.assertIn("could not be verified", out.get("issue_error") or "")
        self.assertEqual(api.issue.call_count, 1)
        close.assert_not_called()

    def test_the_retry_output_names_a_standing_guard_refusal(self):
        # First create uncertain, later retry
        # refused: `alarm_noted` sends no new
        # stimulus, so check()'s output itself must
        # carry the refusal beside the unresolved
        # create.
        with mock.patch.object(health.gh, "open_issue",
                               side_effect=[{"open_uncertain": True},
                                            hand.Refused("held", rule="test")]):
            outs = self.outage(2)
            self.at(2 * QUARTER)
            out = health.check()
        self.assertTrue(str(out.get("issue_error") or "").startswith("uncertain"))
        self.assertEqual(out.get("issue_refusal"), "refused: held")

    def test_an_ambiguous_reopen_names_the_operator_when_a_close_stands_in_the_window(self):
        # A reopen inside the one-second tolerance
        # whose followed close also stands inside
        # the attempt window cannot be ordered
        # automatically: the record asks for an
        # operator instead of promising the next
        # identical check will resolve it.
        import datetime as dt
        attempted = T0 + QUARTER
        stamp = dt.datetime.fromtimestamp(attempted, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        alarm = self._closed_alarm(close_attempted_at=attempted)
        api = mock.Mock()
        api.issue.return_value = {"state": "open", "title": alarm["verified_issue_title"]}
        api.call.return_value = [
            {"event": "closed", "created_at": stamp, "actor": {"login": "tiny-terminal"}},
            {"event": "reopened", "created_at": stamp, "actor": {"login": "tiny-terminal"}},
        ]
        from teeny_hands.gh.client import GitHubApi
        with mock.patch.object(GitHubApi, "from_settings", return_value=api), \
                mock.patch.object(health.gh, "close_issue") as close:
            out = health._close_issue(alarm, "Closing.")
        self.assertIn("operator must confirm", out.get("issue_error") or "")
        self.assertTrue(alarm.get("close_ambiguity_operator"))
        close.assert_not_called()

    def test_an_ambiguous_reopen_after_an_older_close_still_sends_the_close(self):
        # The reopen inside the tolerance followed
        # a close from before the attempt window:
        # no dispatch of ours landed in the
        # window, so the close is still owed and
        # the retry sends it instead of waiting
        # forever on the same events.
        import datetime as dt
        attempted = T0 + QUARTER
        reopen_stamp = dt.datetime.fromtimestamp(attempted, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        older_stamp = dt.datetime.fromtimestamp(attempted - 3600, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        alarm = self._closed_alarm(close_attempted_at=attempted)
        api = mock.Mock()
        api.issue.return_value = {"state": "open", "title": alarm["verified_issue_title"]}
        api.call.return_value = [
            {"event": "closed", "created_at": older_stamp, "actor": {"login": "tiny-terminal"}},
            {"event": "reopened", "created_at": reopen_stamp, "actor": {"login": "tiny-terminal"}},
        ]
        from teeny_hands.gh.client import GitHubApi
        with mock.patch.object(GitHubApi, "from_settings", return_value=api), \
                mock.patch.object(health.gh, "close_issue",
                                  return_value={"closed_issue": "tiny-terminal/brain",
                                                "closed_title": alarm["verified_issue_title"],
                                                "closed_at": reopen_stamp}) as close:
            out = health._close_issue(alarm, "Closing.")
        self.assertEqual(out, {})
        close.assert_called_once()
        self.assertFalse(alarm.get("close_ambiguity_operator"))

    def test_the_already_closed_disposition_survives_a_restart(self):
        # The already-closed-under-another-title
        # disposition persists distinctly: a later
        # check reading the saved record reports
        # the operator closure as it stands, not
        # as a close of ours undone and left open.
        # The second call reads the record as a
        # checkpoint saved it — a JSON round-trip,
        # not the dictionary the first call
        # mutated — so the restart path itself is
        # what carries the disposition.
        alarm = self._closed_alarm(close_attempted_at=None)
        before = json.loads(json.dumps(alarm))
        api = self._fake_api({"state": "closed", "title": "Another incident entirely",
                              "closed_at": "2026-11-11T12:15:00Z"})
        out = health._close_issue(alarm, "Closing.")
        self.assertTrue(out.get("already_closed_other_title"))
        self.assertTrue(alarm.get("already_closed_other_title"))
        saved = json.loads(json.dumps(alarm))
        # A newer terminal sidecar beside the older
        # primary copy keeps the distinct
        # disposition through the merge, not only
        # the generic retitle mark.
        merged = health._merge_sidecar_progress(before, saved)
        self.assertTrue(merged.get("already_closed_other_title"))
        self.assertTrue(merged.get("close_superseded_by_retitle"))
        api.issue.reset_mock()
        again = health._close_issue(saved, "Closing.")
        self.assertTrue(again.get("already_closed_other_title"))
        self.assertIn("already closed under another title", again.get("issue_error") or "")
        self.assertNotIn("undone", again.get("issue_error") or "")
        api.issue.assert_not_called()

    def test_a_legacy_playbook_close_binds_by_name_and_incident_time(self):
        # A pre-upgrade per-playbook record binds
        # no exact title: its ref names the
        # playbook and the incident moment, and
        # only the title shape that record filed
        # binds — never every title that merely
        # starts with the playbook family words.
        alarm = {"issue": 41, "ref": f"playbook:studio:{int(T0)}", "opened_at": T0,
                 "recovery_commented": True}
        title = f"Teeny's playbook studio has failed 4 runs in a row (since {health._when(T0)})"
        import datetime as dt
        created = dt.datetime.fromtimestamp(T0 + 30, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        api = self._fake_api({"state": "open", "title": title, "created_at": created})
        api.call.return_value = []
        with mock.patch.object(health.gh, "close_issue",
                               return_value={"closed_issue": "tiny-terminal/brain",
                                             "closed_title": title,
                                             "closed_at": "2026-11-11T12:15:00Z"}) as close:
            out = health._close_issue(alarm, "Closing.")
        self.assertEqual(out, {})
        self.assertEqual(alarm["verified_issue_title"], title)
        close.assert_called_once()
        api.close_issue.assert_not_called()

    def test_a_legacy_playbook_close_under_another_playbooks_title_waits(self):
        # The standing title names a different
        # playbook's incident: the family prefix
        # matches, but this record's name-and-time
        # evidence does not, so nothing binds and
        # nothing is written.
        alarm = {"issue": 41, "ref": f"playbook:studio:{int(T0)}", "opened_at": T0,
                 "recovery_commented": True}
        other = f"Teeny's playbook self-improve has failed 9 runs in a row (since {health._when(T0)})"
        api = self._fake_api({"state": "open", "title": other})
        with mock.patch.object(health.gh, "close_issue") as close:
            out = health._close_issue(alarm, "Closing.")
        self.assertIn("next check tries again", out.get("issue_error") or "")
        self.assertNotIn("verified_issue_title", alarm)
        close.assert_not_called()
        api.close_issue.assert_not_called()
        self.assertEqual(self.gh.requests("PATCH"), [])

    def test_a_legacy_cron_close_under_another_incidents_stamp_waits(self):
        # A family-matching cron title whose
        # "(since …)" stamp no stored moment of
        # this record reproduces is another
        # incident's filing: the prefix alone
        # never binds it as this incident's.
        alarm = {"issue": 41, "ref": f"cron:{int(T0)}", "opened_at": T0,
                 "recovery_commented": True}
        other = f"Teeny's cron jobs stopped running (since {health._when(T0 + QUARTER)})"
        api = self._fake_api({"state": "open", "title": other})
        with mock.patch.object(health.gh, "close_issue") as close:
            out = health._close_issue(alarm, "Closing.")
        self.assertIn("next check tries again", out.get("issue_error") or "")
        self.assertNotIn("verified_issue_title", alarm)
        close.assert_not_called()
        api.close_issue.assert_not_called()
        self.assertEqual(self.gh.requests("PATCH"), [])

    def test_a_retitle_before_the_recovery_comment_posts_nothing(self):
        # The recovery comment is a write by
        # number that cannot be taken back: an
        # issue repurposed after the binding read
        # must not receive this incident's words.
        alarm = {"issue": 41, "ref": f"outage:{int(T0)}", "first_failed_at": T0}
        expected = f"Teeny's model is not answering (since {health._when(T0)})"
        api = mock.Mock()
        api.issue.side_effect = [
            {"state": "open", "title": expected},
            {"state": "open", "title": "Another incident entirely"}]
        from teeny_hands.gh.client import GitHubApi
        with mock.patch.object(GitHubApi, "from_settings", return_value=api), \
                mock.patch.object(health.gh, "comment") as comment, \
                mock.patch.object(health.gh, "close_issue") as close:
            out = health._close_issue(alarm, "Closing.")
        self.assertTrue(out.get("retitled"))
        comment.assert_not_called()
        close.assert_not_called()
        api.reopen_issue.assert_not_called()

    def test_a_close_found_closed_under_another_title_at_dispatch_stays_unresolved(self):
        # The binding read sees the issue open under
        # this incident's title; by the final
        # pre-dispatch read it stands closed under
        # another title. That read must not settle
        # the close on the state alone either.
        alarm = self._closed_alarm()
        api = self._fake_api(None)
        api.call.return_value = []
        api.issue.side_effect = [
            {"state": "open", "title": alarm["verified_issue_title"]},
            {"state": "closed", "title": "Another incident entirely",
             "closed_at": "2026-11-11T12:15:00Z"}]
        out = health._close_issue(alarm, "Closing.")
        self.assertIn("unresolved", out.get("issue_error") or "")
        self.assertNotIn("undo_owed", alarm)
        api.reopen_issue.assert_not_called()
        self.assertEqual(self.gh.requests("PATCH"), [])

    def test_a_saved_undo_stays_owed_in_rehearsal(self):
        # DRY_RUN with a saved undo: the rehearsal
        # must not fall into the ordinary identity
        # read against the current repository,
        # where another repository's open issue
        # could retire the undo terminally.
        self.configure(DRY_RUN="1")
        alarm = self._undo_alarm()
        api = self._fake_api({"state": "open", "title": "Another incident entirely"})
        out = health._close_issue(alarm, "Closing.")
        self.assertEqual((out["preview"], out["undo_owed"]), (True, True))
        self.assertIn("undo_owed", alarm)
        api.issue.assert_not_called()
        api.reopen_issue.assert_not_called()

    def test_a_saved_retitle_outcome_decides_before_any_read(self):
        # The retitle outcome stands saved: a
        # restart must not re-read (and re-close)
        # an issue an operator may have restored.
        alarm = {"issue": 41, "ref": f"outage:{int(T0)}", "first_failed_at": T0,
                 "recovery_commented": True, "close_superseded_by_retitle": True}
        api = self._fake_api({"state": "open",
                              "title": f"Teeny's model is not answering (since {health._when(T0)})"})
        out = health._close_issue(alarm, "Closing.")
        self.assertTrue(out.get("retitled"))
        api.issue.assert_not_called()
        api.reopen_issue.assert_not_called()

    def test_a_failed_listing_invalidation_stays_owed_alone(self):
        # The reopen stands confirmed but the
        # listing invalidation does not commit:
        # only the invalidation stays owed, and
        # the next pass retries it alone — no
        # second GitHub reopen.
        alarm = self._undo_alarm()
        api = self._fake_api({"state": "open", "title": "Another incident entirely"})
        with mock.patch.object(health, "_forget_issue_listing", return_value=False):
            out = health._close_issue(alarm, "Closing.")
        self.assertEqual((out["retitled"], out["cache_pending"]), (True, True))
        self.assertNotIn("undo_owed", out)
        self.assertNotIn("undo_owed", alarm)
        self.assertEqual(alarm["cache_forget_owed"], {"repo": "tiny-terminal/brain"})
        api.reopen_issue.assert_not_called()
        api.issue.reset_mock()
        with mock.patch.object(health, "_forget_issue_listing", return_value=True):
            out = health._close_issue(alarm, "Closing.")
        self.assertTrue(out.get("retitled"))
        self.assertNotIn("undo_owed", out)
        self.assertNotIn("cache_forget_owed", alarm)
        api.issue.assert_not_called()
        api.reopen_issue.assert_not_called()

    def test_a_cache_pending_settlement_names_only_the_cache_debt(self):
        # The reopen stands confirmed and only the
        # listing invalidation is owed: the recovery
        # stimulus names the cache debt, never a
        # reopen still owed, and the record stays
        # pending so the next check retries the
        # invalidation alone.
        alarm = {"ref": "model:1", "issue": 41, "opened_at": T0 - 3600,
                 "since": T0 - 3600,
                 "recovered_at": T0 - 60, "pending": "close"}
        owed = {"retitled": True, "cache_pending": True,
                "issue_error": "the alarm issue was reopened; clearing the stale "
                               "issue listing is still owed"}
        with mock.patch.object(health, "_close_issue", return_value=owed):
            settled = health._settle_model_record({}, alarm, T0, 0, {})
        self.assertFalse(settled)
        self.assertEqual(alarm["pending"], "close")
        self.assertEqual(alarm["issue_error"], owed["issue_error"])
        said = [str(item) for item in self.inbox()]
        self.assertTrue(any("clearing the stale issue listing is still owed" in text
                            for text in said), said)
        self.assertFalse(any("reopening it is still owed" in text for text in said), said)

    def test_a_cache_only_record_restores_after_health_json_is_lost(self):
        # A checkpoint inside the close can leave a
        # cache-only record: issue present, no
        # pending or error yet, the undo replaced
        # by the cache debt. It is unfinished work,
        # so the sidecar restore brings it back
        # when health.json is gone instead of
        # retiring the invalidation retry.
        record = {"ref": "model:1", "issue": 41, "opened_at": T0 - 3600,
                  "since": T0 - 3600,
                  "recovered_at": T0 - 60, "pending": None, "issue_error": None,
                  "cache_forget_owed": {"repo": "tiny-terminal/brain"},
                  "close_superseded_by_retitle": True}
        self.assertTrue(health._unfinished(record))
        state = {"pending_recovery": [record]}
        health.save(state)
        health._path().unlink()
        restored = health.load()
        self.assertEqual([r["ref"] for r in restored.get("pending_recovery") or []],
                         ["model:1"])
        self.assertEqual(restored["pending_recovery"][0]["cache_forget_owed"],
                         {"repo": "tiny-terminal/brain"})

    def test_an_undo_without_a_matching_stamp_stays_owed(self):
        # No exact stamp ties the standing closure to
        # the close that owes the undo: nothing is
        # reopened on a guess, and the obligation
        # stays explicit — the issue may still be
        # closed by that close.
        alarm = self._undo_alarm()
        api = self._fake_api({"state": "closed", "title": "Another incident entirely",
                              "closed_at": None})
        out = health._close_issue(alarm, "Closing.")
        api.reopen_issue.assert_not_called()
        self.assertIn("undo_owed", alarm)
        self.assertTrue(out.get("undo_owed"))
        self.assertIn("may still be closed", out["issue_error"])

    def test_an_unconfirmed_reopen_keeps_the_undo_owed(self):
        # The reopen's reply does not read open and
        # the readback still shows the closure: the
        # undo is not settled by sending it.
        alarm = self._undo_alarm()
        api = self._fake_api({"state": "closed", "title": "Another incident entirely",
                              "closed_at": "2026-11-11T12:15:00Z"},
                             reopen_reply={"state": "closed"})
        out = health._close_issue(alarm, "Closing.")
        api.reopen_issue.assert_called_once()
        self.assertIn("undo_owed", alarm)
        self.assertTrue(out.get("undo_owed"))

    def _witness_close(self, after):
        # A close whose PATCH reply witnesses a
        # retitle (its own title is another
        # incident's), with the confirmation read
        # answering AFTER: the witness alone proves
        # the wrong close, whatever that read can
        # still prove.
        alarm = {"issue": 41, "ref": f"outage:{int(T0)}", "first_failed_at": T0,
                 "recovery_commented": True}
        expected = f"Teeny's model is not answering (since {health._when(T0)})"
        standing = {"state": "open", "title": expected}
        api = mock.Mock()
        sequence = []
        reads = iter([standing, standing, after])

        def issue(owner, name, number):
            sequence.append(("issue", number))
            got = next(reads)
            if isinstance(got, Exception):
                raise got
            return got

        api.issue.side_effect = issue
        from teeny_hands.gh.client import GitHubApi
        snapshots = []

        def checkpoint():
            snapshots.append(dict(alarm))
            sequence.append(("checkpoint", "undo_owed" in alarm))

        with mock.patch.object(GitHubApi, "from_settings", return_value=api), \
                mock.patch.object(health.gh, "close_issue",
                                  return_value={"closed_issue": "tiny-terminal/brain",
                                                "closed_title": "Another incident entirely",
                                                "closed_at": "2026-11-11T12:15:00Z"}):
            out = health._close_issue(alarm, "Closing.", checkpoint=checkpoint)
        return alarm, out, snapshots, sequence

    def test_a_failed_confirmation_read_keeps_the_witnessed_undo_owed(self):
        # The confirmation GET raises after the PATCH
        # witness proved the wrong close: the undo
        # was checkpointed with the witness, before
        # the read, and stays owed — a transient read
        # failure never retires it as a clean close.
        # The checkpoint carrying undo_owed precedes
        # the third issue() call (the confirmation
        # GET) in one ordered sequence: saving the
        # witness only in the GET's exception
        # handler would lose it if health stopped
        # while the GET was in progress, and this
        # ordering assertion fails on that shape.
        alarm, out, snapshots, sequence = self._witness_close(RuntimeError("read failed"))
        self.assertTrue(out.get("undo_owed"))
        self.assertEqual(alarm["undo_owed"]["title"], "Another incident entirely")
        self.assertTrue(any("undo_owed" in s for s in snapshots))
        issue_calls = [i for i, (kind, _v) in enumerate(sequence) if kind == "issue"]
        witnessed = [i for i, (kind, v) in enumerate(sequence)
                     if kind == "checkpoint" and v]
        self.assertTrue(witnessed)
        self.assertLess(witnessed[0], issue_calls[2])

    def test_a_second_retitle_keeps_the_witnessed_undo_owed(self):
        # The confirmation read shows yet another
        # title: the closure this close made can no
        # longer be identified, and the witness's
        # obligation stays pending for an operator.
        alarm, out, _, _seq = self._witness_close(
            {"state": "closed", "title": "A third incident", "closed_at": "2026-11-11T12:20:00Z"})
        self.assertTrue(out.get("undo_owed"))
        self.assertIn("undo_owed", alarm)

    def test_the_immediate_repair_re_reads_fresh_before_reopening(self):
        # The history check passes, but the fresh
        # re-read after it shows a different
        # closed_at: a replacement closure landed
        # between the confirmation read and the
        # reopen, and reopening by number would
        # undo it. The immediate repair must meet
        # the same fresh standing check the saved
        # undo meets, and keep the obligation.
        alarm = {"issue": 41, "ref": f"outage:{int(T0)}", "first_failed_at": T0,
                 "recovery_commented": True}
        expected = f"Teeny's model is not answering (since {health._when(T0)})"
        standing = {"state": "open", "title": expected}
        after = {"state": "closed", "title": "Another incident entirely",
                 "closed_at": "2026-11-11T12:15:00Z"}
        fresh = {"state": "closed", "title": "Another incident entirely",
                 "closed_at": "2026-11-11T12:20:00Z"}
        api = mock.Mock()
        api.issue.side_effect = [standing, standing, after, fresh]
        api.call.return_value = [{"event": "closed",
                                  "created_at": "2026-11-11T12:15:00Z"}]
        from teeny_hands.gh.client import GitHubApi
        with mock.patch.object(GitHubApi, "from_settings", return_value=api), \
                mock.patch.object(health.gh, "close_issue",
                                  return_value={"closed_issue": "tiny-terminal/brain",
                                                "closed_title": "Another incident entirely",
                                                "closed_at": "2026-11-11T12:15:00Z"}):
            out = health._close_issue(alarm, "Closing.")
        api.reopen_issue.assert_not_called()
        self.assertTrue(out.get("undo_owed"))
        self.assertIn("undo_owed", alarm)

    def test_an_already_reopened_witness_close_ends_superseded(self):
        # The confirmation read shows the repurposed
        # issue open again: nothing is owed a reopen,
        # and the record ends superseded by the
        # retitle, never as a successful close.
        alarm, out, _, _seq = self._witness_close(
            {"state": "open", "title": "Another incident entirely", "closed_at": None})
        self.assertTrue(out.get("retitled"))
        self.assertNotIn("undo_owed", out)
        self.assertNotIn("undo_owed", alarm)

    def test_an_owed_undo_alone_keeps_the_record_unfinished(self):
        # A recovered record whose only debt is an
        # owed undo is unfinished GitHub work: save()
        # demotes it out of the active slot and into
        # the pending sidecar, so a rollback checker
        # clearing the slot cannot retire the undo.
        alarm = {"ref": f"outage:{int(T0)}", "recovered_at": T0 + 900, "issue": 41,
                 "undo_owed": {"repo": "tiny-terminal/brain", "number": 41,
                               "closed_at": "2026-11-11T12:15:00Z",
                               "title": "Another incident entirely"}}
        self.assertTrue(health._unfinished(alarm))
        health.save({"alarm": alarm})
        written = json.loads(health._path().read_text())
        self.assertIsNone(written["alarm"])
        self.assertEqual([r["ref"] for r in written["pending_recovery"]], [alarm["ref"]])
        sidecar = json.loads(health._pending_sidecar_path().read_text())
        self.assertEqual([r["ref"] for r in sidecar["model"]], [alarm["ref"]])
        self.assertEqual([r["ref"] for r in health.load()["pending_recovery"]], [alarm["ref"]])

    def test_an_undo_retry_reads_the_saved_repository_and_number(self):
        # A legacy alarm carries no stored
        # repository of its own, and the setting
        # moved since the wrong close: the undo
        # retry reads the repository and number
        # the witness saved, never the setting's
        # new repository — judging it there would
        # report lost attribution against another
        # repository's same-numbered issue and
        # never check the original closure.
        # The alarm's own number deliberately
        # differs from the witness's: every undo
        # read must follow the saved number, and
        # a read of the alarm's number would
        # judge another issue entirely.
        alarm = {"issue": 99, "ref": f"outage:{int(T0)}", "first_failed_at": T0,
                 "recovery_commented": True,
                 "undo_owed": {"repo": "tiny-terminal/brain", "number": 41,
                               "closed_at": "2026-11-11T12:15:00Z",
                               "title": "Another incident entirely"}}
        api = mock.Mock()
        api.issue.return_value = {"state": "closed", "title": "Another incident entirely",
                                  "closed_at": "2026-11-11T12:15:00Z"}
        api.call.return_value = []
        api.reopen_issue.return_value = {"state": "open"}
        from teeny_hands.gh.client import GitHubApi
        with mock.patch.object(GitHubApi, "from_settings", return_value=api), \
                mock.patch.object(health, "_repo", return_value="tiny-terminal/elsewhere"):
            out = health._close_issue(alarm, "Closing.")
        self.assertTrue(out.get("retitled"))
        self.assertNotIn("undo_owed", alarm)
        # The standing read and the fresh
        # pre-dispatch re-read both judge the
        # saved repository, never the setting's.
        self.assertEqual([c.args for c in api.issue.call_args_list],
                         [("tiny-terminal", "brain", 41)] * 2)
        # The event-history reads — the one that
        # proves no reopen stands after the owed
        # closure, and the post-reopen settlement
        # read that proves no replacement closure
        # stands — target the saved issue too:
        # brain#41's events, never #99's.
        self.assertEqual([c.args for c in api._path.call_args_list],
                         [("repos", "tiny-terminal", "brain", "issues", "41", "events")] * 2)
        self.assertEqual(api.call.call_args.args[0], "GET")
        self.assertEqual(api.reopen_issue.call_args.args, ("tiny-terminal", "brain", 41))

    def test_an_undo_retry_stops_when_the_closure_moves_between_reads(self):
        # The first read shows the owed closure and
        # the history shows no reopen after it, but
        # the fresh pre-dispatch re-read shows a
        # newer closure: the standing closure is
        # no longer identifiably the owed one, so
        # nothing reopens and the undo stays owed.
        # The unchanged-closure case above is the
        # success control.
        alarm = self._undo_alarm(issue=99)
        owed = {"state": "closed", "title": "Another incident entirely",
                "closed_at": "2026-11-11T12:15:00Z"}
        newer = {"state": "closed", "title": "Another incident entirely",
                 "closed_at": "2026-11-11T12:20:00Z"}
        api = self._fake_api(owed)
        order = []
        reads = iter([owed, newer])

        def issue_read(owner, name, number):
            order.append(("issue", owner, name, number))
            return next(reads)

        def events_read(method, path, query=None):
            order.append(("events", method, path))
            return []

        api.issue.side_effect = issue_read
        api._path.side_effect = lambda *parts: "/".join(parts)
        api.call.side_effect = events_read
        out = health._close_issue(alarm, "Closing.")
        self.assertEqual(order, [("issue", "tiny-terminal", "brain", 41),
                                 ("events", "GET",
                                  "repos/tiny-terminal/brain/issues/41/events"),
                                 ("issue", "tiny-terminal", "brain", 41)])
        api.reopen_issue.assert_not_called()
        self.assertTrue(out.get("undo_owed"))
        self.assertIn("undo_owed", alarm)
        self.assertIn("could not be verified", out.get("issue_error") or "")

    def test_a_same_second_reopen_is_ambiguous_not_absent(self):
        # Event stamps carry one-second grain: a
        # reopen stamped in the owed closure's own
        # second may precede or follow it, so the
        # history proves neither ordering. Only a
        # reopen in a later second proves the
        # standing closure is a later one.
        api = mock.Mock()
        api._path.side_effect = lambda *parts: "/".join(parts)
        owed_at = "2026-11-11T12:15:00Z"
        api.call.return_value = [{"event": "reopened", "created_at": owed_at}]
        # Readable but ambiguous: distinct from
        # an unreadable history (None), so the
        # caller hands it to an operator instead
        # of promising the next check a retry
        # that reads the same history forever.
        self.assertEqual(health._reopened_after(api, "tiny-terminal", "brain", 41, owed_at),
                         "ambiguous")
        api.call.return_value = [{"event": "reopened", "created_at": "2026-11-11T12:15:01Z"}]
        self.assertTrue(health._reopened_after(api, "tiny-terminal", "brain", 41, owed_at))
        api.call.return_value = [{"event": "reopened", "created_at": "2026-11-11T12:14:59Z"}]
        self.assertFalse(health._reopened_after(api, "tiny-terminal", "brain", 41, owed_at))
        # A later reopen settles what the
        # same-second one leaves ambiguous.
        api.call.return_value = [{"event": "reopened", "created_at": owed_at},
                                 {"event": "reopened", "created_at": "2026-11-11T12:20:00Z"}]
        self.assertTrue(health._reopened_after(api, "tiny-terminal", "brain", 41, owed_at))

    def test_a_same_second_reopen_keeps_the_undo_owed(self):
        # The owed closure stands, but its history
        # carries a reopen in the closure's own
        # second: the standing closure cannot be
        # proven to be the owed one, so the undo
        # retry dispatches nothing and the
        # obligation stays for the next check.
        alarm = self._undo_alarm()
        api = self._fake_api({"state": "closed", "title": "Another incident entirely",
                              "closed_at": "2026-11-11T12:15:00Z"})
        api.call.return_value = [{"event": "reopened",
                                  "created_at": "2026-11-11T12:15:00Z"}]
        out = health._close_issue(alarm, "Closing.")
        api.reopen_issue.assert_not_called()
        self.assertTrue(out.get("undo_owed"))
        self.assertIn("undo_owed", alarm)

    def test_the_listing_is_invalidated_before_the_terminal_checkpoint(self):
        # The reopen stands confirmed and the
        # terminal checkpoint's save fails: the
        # stale closed listing was invalidated
        # before the checkpoint ran, so the failed
        # save cannot skip the invalidation and
        # leave the pre-reopen listing cached.
        alarm = {"issue": 41, "ref": f"outage:{int(T0)}", "first_failed_at": T0,
                 "recovery_commented": True}
        expected = f"Teeny's model is not answering (since {health._when(T0)})"
        standing = {"state": "open", "title": expected}
        after = {"state": "closed", "title": "Another incident entirely",
                 "closed_at": "2026-11-11T12:15:00Z"}
        api = mock.Mock()
        # The fourth read is the fresh standing
        # re-read after the history check: the
        # same closure still stands, so the
        # reopen proceeds.
        api.issue.side_effect = [standing, standing, after, after]
        # The first compensating reopen verifies
        # the standing closure against the event
        # history before dispatch: a readable
        # history with no reopen after the
        # witness closure authorizes it.
        api._path.side_effect = lambda *parts: "/".join(parts)
        api.call.return_value = []
        api.reopen_issue.return_value = {"state": "open"}
        from teeny_hands.gh.client import GitHubApi
        from teeny_hands.gh import cache as gh_cache
        order = []

        def checkpoint():
            order.append("checkpoint")
            # The terminal checkpoint is the third: the
            # attempt and the witness each checkpoint
            # before it, and only the terminal save's
            # failure is under test here.
            if order.count("checkpoint") == 3:
                raise OSError("save failed")

        def forget(*_args):
            # A committed invalidation answers True:
            # returning None would read as a failed
            # invalidation and run the cache-debt
            # branch instead of the successful one
            # this test promises.
            order.append("forget")
            return True

        with mock.patch.object(GitHubApi, "from_settings", return_value=api), \
                mock.patch.object(health.gh, "close_issue",
                                  return_value={"closed_issue": "tiny-terminal/brain",
                                                "closed_title": "Another incident entirely",
                                                "closed_at": "2026-11-11T12:15:00Z"}), \
                mock.patch.object(gh_cache, "forget", side_effect=forget):
            with self.assertRaises(OSError):
                health._close_issue(alarm, "Closing.", checkpoint=checkpoint)
        self.assertEqual(order, ["checkpoint", "checkpoint", "forget", "checkpoint"])
        # The invalidation committed, so no cache
        # debt stands on the record: the failed
        # terminal save is the only thing owed.
        self.assertNotIn("cache_forget_owed", alarm)

    def test_a_superseded_recovered_record_leaves_the_active_slot(self):
        # A recovered record whose close a retitle
        # superseded is finished work, but save()
        # still keeps it out of the written active
        # slot: a terminal checkpoint taken the
        # moment its undo settles must not publish
        # it as an active recovered alarm for a
        # rollback checker to close by number.
        alarm = {"ref": f"outage:{int(T0)}", "recovered_at": T0 + 900, "issue": 41,
                 "close_superseded_by_retitle": True}
        health.save({"alarm": alarm})
        written = json.loads(health._path().read_text())
        self.assertIsNone(written["alarm"])
        self.assertEqual([r["ref"] for r in written["pending_recovery"]], [alarm["ref"]])

    def test_a_settled_successor_reports_closing_while_a_predecessor_retries(self):
        # The predecessor's retained close still
        # fails while the active successor's close
        # settles: the lane reports closing, never
        # cleared — one settled close does not
        # finish the lane's recovery work.
        self.act_runs("moltbook-general", (-300, self.ANSWERED))
        state = {"act_alarm": {"ref": "act:200", "opened_at": T0 - 1800,
                               "since": T0 - 1800, "issue": 42},
                 "act_recovery": {"act:100": {"ref": "act:100", "opened_at": T0 - 3600,
                                              "since": T0 - 3600, "issue": 41,
                                              "recovered_at": T0 - 900,
                                              "close_note": "Closing.", "pending": True}}}

        def close(record, note, checkpoint=None):
            if record["issue"] == 41:
                return {"issue_error": "the close was not confirmed; the next check tries again"}
            return {}

        with mock.patch.object(health, "_close_issue", side_effect=close):
            out, _ = health._watch_act(state, T0)
        self.assertEqual(out["act_alarm"], "closing")
        self.assertEqual(sorted(state["act_recovery"]), ["act:100"])

    def test_a_settled_playbook_successor_reports_closing_while_a_predecessor_retries(self):
        # The playbook lane's same shape: the
        # predecessor recovery still retries while
        # the active alarm's close settles, so the
        # playbook reports closing, never cleared.
        state = {"playbook_alarm": {"book": {"ref": "playbook:book:2", "opened_at": T0 - 1800,
                                             "since": T0 - 1800, "issue": 42}},
                 "playbook_recovery": {"book": {"playbook:book:1": {
                     "ref": "playbook:book:1", "opened_at": T0 - 3600, "since": T0 - 3600,
                     "issue": 41, "recovered_at": T0 - 900, "close_note": "Closing.",
                     "pending": True}}}}

        def close(record, note, checkpoint=None):
            if record["issue"] == 41:
                return {"issue_error": "the close was not confirmed; the next check tries again"}
            return {}

        found = {"book": {"runs": 0, "ok_at": T0 - 300, "recent": True,
                          "since": T0 - 1800, "error": "boom"}}
        with mock.patch.object(health, "_playbook_runs", return_value=found), \
                mock.patch.object(health, "_close_issue", side_effect=close):
            out = health._watch_playbooks(state, T0)
        self.assertEqual(out["playbook_alarm"], {"book": "closing"})
        self.assertEqual(sorted(state["playbook_recovery"]["book"]), ["playbook:book:1"])

    def test_the_act_recovery_transition_is_saved_before_the_close(self):
        # A stop during the recovery close must find
        # the transition already saved: the incident
        # in its retained recovery record, the alarm
        # slot free — never a predecessor stranded in
        # the slot with its close half-sent.
        self.act_runs("moltbook-general", (-300, self.ANSWERED))
        state = {"act_alarm": {"ref": "act:100", "opened_at": T0 - 3600,
                               "since": T0 - 3600, "issue": 41}}
        seen = {}

        def close(record, note, checkpoint=None):
            seen.update(json.loads(health._path().read_text()))
            return {"issue_error": "the close was not confirmed; the next check tries again"}

        with mock.patch.object(health, "_close_issue", side_effect=close):
            out, _ = health._watch_act(state, T0)
        # The written slot stands free and the
        # recovery record itself is the governing
        # copy (see save).
        self.assertIsNone(seen["act_alarm"])
        self.assertEqual(seen["act_recovery"]["act:100"]["issue"], 41)
        self.assertTrue(seen["act_recovery"]["act:100"]["recovered"])
        self.assertEqual(out["act_alarm"], "closing")
        recovered = [s for s in self.inbox() if s.get("kind") == "recovered"]
        self.assertEqual([s["ref"] for s in recovered].count("act:100"), 1)

    def test_settled_playbook_recoveries_report_cleared(self):
        # Two retained closes both settle in one
        # check: the first settle leaves the lane
        # closing behind the second, and the last
        # settle clears it — the status is settled
        # after every retained close has run.
        state = {"failures": {"provider": True}, "playbook_recovery": {"book": {
            "playbook:book:1": {"ref": "playbook:book:1", "opened_at": T0 - 3600,
                                "since": T0 - 3600, "issue": 41,
                                "recovered_at": T0 - 900, "close_note": "Closing.",
                                "pending": True},
            "playbook:book:2": {"ref": "playbook:book:2", "opened_at": T0 - 1800,
                                "since": T0 - 1800, "issue": 42,
                                "recovered_at": T0 - 600, "close_note": "Closing.",
                                "pending": True}}}}
        found = {"book": {"runs": 0, "ok_at": T0 - 300, "recent": False,
                          "since": T0 - 1800, "last": T0 - 300, "error": "boom"}}
        with mock.patch.object(health, "_playbook_runs", return_value=found), \
                mock.patch.object(health, "_close_issue", return_value={}):
            out = health._watch_playbooks(state, T0)
        self.assertEqual(out["playbook_alarm"], {"book": "cleared"})
        self.assertNotIn("book", state["playbook_recovery"])

    def test_one_settled_playbook_recovery_reports_cleared(self):
        # A single retained close settles: the lane
        # cleared this check, so it reports cleared
        # instead of nothing.
        state = {"failures": {"provider": True}, "playbook_recovery": {"book": {
            "playbook:book:1": {"ref": "playbook:book:1", "opened_at": T0 - 3600,
                                "since": T0 - 3600, "issue": 41,
                                "recovered_at": T0 - 900, "close_note": "Closing.",
                                "pending": True}}}}
        found = {"book": {"runs": 0, "ok_at": T0 - 300, "recent": False,
                          "since": T0 - 1800, "last": T0 - 300, "error": "boom"}}
        with mock.patch.object(health, "_playbook_runs", return_value=found), \
                mock.patch.object(health, "_close_issue", return_value={}):
            out = health._watch_playbooks(state, T0)
        self.assertEqual(out["playbook_alarm"], {"book": "cleared"})
        self.assertNotIn("book", state["playbook_recovery"])

    def test_a_cache_pending_playbook_recovery_stays_retained(self):
        # The reopen stands confirmed and only the
        # listing invalidation is owed: the retained
        # record stays, with its error, so the next
        # check retries the invalidation instead of
        # the record retiring as settled.
        state = {"failures": {"provider": True}, "playbook_recovery": {"book": {
            "playbook:book:1": {"ref": "playbook:book:1", "opened_at": T0 - 3600,
                                "since": T0 - 3600, "issue": 41,
                                "recovered_at": T0 - 900, "close_note": "Closing.",
                                "pending": True}}}}
        found = {"book": {"runs": 0, "ok_at": T0 - 300, "recent": False,
                          "since": T0 - 1800, "last": T0 - 300, "error": "boom"}}
        owed = {"retitled": True, "cache_pending": True,
                "issue_error": "the alarm issue was reopened; clearing the stale "
                               "issue listing is still owed"}
        with mock.patch.object(health, "_playbook_runs", return_value=found), \
                mock.patch.object(health, "_close_issue", return_value=owed):
            out = health._watch_playbooks(state, T0)
        self.assertEqual(out["playbook_alarm"], {"book": "closing"})
        record = state["playbook_recovery"]["book"]["playbook:book:1"]
        self.assertEqual(record["issue_error"], owed["issue_error"])

    def test_a_saved_playbook_recovery_stays_in_its_record_not_the_alarm_slot(self):
        # The retained recovery rides only its own
        # record in the written state: the merge-base
        # load merges the whole state over its fresh
        # defaults and its save writes the state
        # whole, so the record survives a fallback
        # without occupying the alarm slot — a slot
        # copy would block a successor alarm, expose
        # records that owe more than a close to a
        # closer that knows only plain closes, and
        # lose the record's own repo. The slot stays
        # free, and a successor run of failures
        # raises its own alarm beside the record.
        state = {"playbook_alarm": {}, "playbook_recovery": {"book": {
            "playbook:book:1": {"ref": "playbook:book:1", "opened_at": T0 - 3600,
                                "since": T0 - 3600, "issue": 41,
                                "recovered_at": T0 - 900, "close_note": "Closing.",
                                "pending": True, "cache_forget_owed": True}}}}
        health.save(state)
        written = json.loads(health._path().read_text())
        self.assertNotIn("book", written["playbook_alarm"])
        record = written["playbook_recovery"]["book"]["playbook:book:1"]
        self.assertEqual(record["issue"], 41)
        self.assertTrue(record["cache_forget_owed"])
        self.assertEqual(state["playbook_alarm"], {})
        # A merge-base style load keeps the record,
        # and this version raises a successor alarm
        # in the free slot while the retained close
        # still retries from its record.
        loaded = {**json.loads(json.dumps(health.FRESH)), **written}
        found = {"book": {"runs": 99, "ok_at": None, "recent": True,
                          "since": T0 - 600, "last": T0 - 60, "error": "boom"}}
        opened = []

        def opens(alarm, issue, checkpoint=None):
            opened.append(alarm["ref"])
            alarm["issue"] = 43

        with mock.patch.object(health, "_playbook_runs", return_value=found), \
                mock.patch.object(health, "_close_issue",
                                  return_value={"issue_error": "the close was not confirmed"}), \
                mock.patch.object(health, "_open_issue", side_effect=opens):
            out = health._watch_playbooks(loaded, T0)
        self.assertEqual(out["playbook_alarm"], {"book": "raised"})
        self.assertEqual(opened, [f"playbook:book:{int(T0 - 600)}"])
        self.assertIn("playbook:book:1", loaded["playbook_recovery"]["book"])

    def test_a_fallback_playbook_watcher_raises_a_successor_and_keeps_the_predecessor(self):
        # The fallback's handoff, simulated step for
        # step (the merge-base watcher itself is not
        # imported): it loads the checkpoint by
        # merging the whole written state over its
        # fresh defaults, raises a successor into the
        # book's free alarm slot, and saves the state
        # whole. The predecessor recovery must still
        # be in that saved state afterwards — it
        # rides its own record, which the fallback
        # neither reads nor drops, and the free slot
        # is what lets the successor raise at all (a
        # slot mirror would stand in the successor's
        # place as a standing alarm).
        state = {"playbook_alarm": {}, "playbook_recovery": {"book": {
            "playbook:book:1": {"ref": "playbook:book:1", "opened_at": T0 - 3600,
                                "since": T0 - 3600, "issue": 41,
                                "recovered_at": T0 - 900, "close_note": "Closing.",
                                "pending": True, "cache_forget_owed": True}}}}
        health.save(state)
        written = json.loads(health._path().read_text())
        base_fresh = {"failures": 0, "first_failed_at": None, "last_failed_at": None,
                      "last_ok_at": None, "last_error": None, "alarm": None,
                      "cron_alarm": None, "act_alarm": None}
        loaded = {**base_fresh, **written}
        alarms = dict(loaded.get("playbook_alarm") or {})
        if "book" not in alarms:
            alarms["book"] = {"ref": f"playbook:book:{int(T0 - 600)}",
                              "opened_at": T0, "since": T0 - 600, "issue": 43}
        loaded["playbook_alarm"] = alarms
        health._path().write_text(json.dumps(loaded, indent=2, sort_keys=True) + "\n")
        saved = json.loads(health._path().read_text())
        self.assertEqual(saved["playbook_alarm"]["book"]["issue"], 43)
        record = saved["playbook_recovery"]["book"]["playbook:book:1"]
        self.assertEqual(record["issue"], 41)
        self.assertTrue(record["cache_forget_owed"])
        self.assertTrue(record["pending"])
        # This version loading the fallback's saved
        # state still finds the predecessor record
        # beside the successor alarm.
        reloaded = health.load()
        self.assertIn("playbook:book:1", reloaded["playbook_recovery"]["book"])
        self.assertEqual(reloaded["playbook_alarm"]["book"]["issue"], 43)

    def test_the_mirrored_playbook_slot_copy_is_not_a_second_alarm(self):
        # This version loading its own written form
        # finds the recovery in both places: the
        # slot copy is the older checker's mirror,
        # not a standing alarm, so the close runs
        # once from the recovery record and the
        # lane clears without a second transition.
        record = {"ref": "playbook:book:1", "opened_at": T0 - 3600,
                  "since": T0 - 3600, "issue": 41,
                  "recovered_at": T0 - 900, "close_note": "Closing.",
                  "pending": True, "recovered": True}
        state = {"failures": {"provider": True},
                 "playbook_alarm": {"book": dict(record)},
                 "playbook_recovery": {"book": {"playbook:book:1": record}}}
        closes = []

        def close(rec, note, checkpoint=None):
            closes.append(rec["issue"])
            return {}

        found = {"book": {"runs": 0, "ok_at": T0 - 300, "recent": True,
                          "since": T0 - 3600, "error": "boom"}}
        with mock.patch.object(health, "_playbook_runs", return_value=found), \
                mock.patch.object(health, "_close_issue", side_effect=close):
            out = health._watch_playbooks(state, T0)
        self.assertEqual(closes, [41])
        self.assertEqual(out["playbook_alarm"], {"book": "cleared"})
        self.assertNotIn("book", state["playbook_recovery"])
        self.assertNotIn("book", state["playbook_alarm"])

    def test_a_recovery_only_playbook_with_no_failures_does_not_crash_on_since(self):
        # A healthy book carrying only a retained
        # recovery: its runs carry no `since` (that
        # key is set only while failures stand), so
        # the raise branch must stay shut below the
        # failure threshold instead of reading a
        # `since` that is not there — the crash
        # would abort the check before its save.
        state = {"playbook_recovery": {"book": {
            "playbook:book:1": {"ref": "playbook:book:1", "opened_at": T0 - 3600,
                                "since": T0 - 3600, "issue": 41,
                                "recovered_at": T0 - 900, "close_note": "Closing.",
                                "pending": True}}}}
        found = {"book": {"runs": 0, "ok_at": T0 - 300, "recent": False}}
        with mock.patch.object(health, "_playbook_runs", return_value=found), \
                mock.patch.object(health, "_close_issue", return_value={}):
            out = health._watch_playbooks(state, T0)
        self.assertEqual(out["playbook_alarm"], {"book": "cleared"})
        self.assertNotIn("book", state["playbook_recovery"])

    def test_the_act_mirror_copy_leaves_the_shared_state_before_any_checkpoint(self):
        # A written form from an older save carries
        # recovery A's mirror in act_alarm: dropping
        # it only in a local variable would let the
        # checkpoint save inside recovery B's close
        # write the settled mirror back as a standing
        # alarm. The shared state itself clears
        # before any close runs.
        record_a = {"ref": "act:100", "opened_at": T0 - 3600, "since": T0 - 3600,
                    "issue": 41, "close_note": "Closing.", "pending": True}
        record_b = {"ref": "act:200", "opened_at": T0 - 1800, "since": T0 - 1800,
                    "issue": 42, "close_note": "Closing.", "pending": True}
        state = {"act_alarm": dict(record_a),
                 "act_recovery": {"act:100": record_a, "act:200": record_b}}
        self.act_runs("moltbook-general", (-300, self.ANSWERED))
        seen_slots = []

        def close(rec, note, checkpoint=None):
            seen_slots.append(state.get("act_alarm"))
            checkpoint()
            seen_slots.append(json.loads(health._path().read_text())["act_alarm"])
            return {}

        with mock.patch.object(health, "_close_issue", side_effect=close):
            health._watch_act(state, T0)
        self.assertEqual(seen_slots, [None, None, None, None])
        self.assertIsNone(state["act_alarm"])

    def test_the_playbook_mirror_copy_leaves_the_shared_state_before_any_checkpoint(self):
        # The playbook lane's same shape: the mirror
        # pop must land in state["playbook_alarm"]
        # before the recovery closes run, or a
        # checkpoint save inside another book's
        # close writes the settled mirror back as a
        # standing alarm.
        record = {"ref": "playbook:book:1", "opened_at": T0 - 3600,
                  "since": T0 - 3600, "issue": 41,
                  "recovered_at": T0 - 900, "close_note": "Closing.",
                  "pending": True, "recovered": True}
        other = {"ref": "playbook:other:1", "opened_at": T0 - 1800,
                 "since": T0 - 1800, "issue": 42,
                 "recovered_at": T0 - 600, "close_note": "Closing.",
                 "pending": True}
        state = {"failures": {"provider": True},
                 "playbook_alarm": {"book": dict(record)},
                 "playbook_recovery": {"book": {"playbook:book:1": record},
                                       "other": {"playbook:other:1": other}}}
        seen_slots = []

        def close(rec, note, checkpoint=None):
            seen_slots.append("book" in state["playbook_alarm"])
            checkpoint()
            written = json.loads(health._path().read_text())
            seen_slots.append("book" in written["playbook_alarm"])
            return {}

        found = {"book": {"runs": 0, "ok_at": T0 - 300, "recent": False},
                 "other": {"runs": 0, "ok_at": T0 - 300, "recent": False}}
        with mock.patch.object(health, "_playbook_runs", return_value=found), \
                mock.patch.object(health, "_close_issue", side_effect=close):
            health._watch_playbooks(state, T0)
        self.assertEqual(seen_slots, [False, False, False, False])
        self.assertNotIn("book", state["playbook_alarm"])

    def test_a_saved_act_recovery_stays_in_its_record_not_the_alarm_slot(self):
        # The act lane's same shape: the written
        # state keeps the retained recovery in its
        # own record with the alarm slot free (the
        # record survives a whole-state fallback
        # save on its own), and this version loading
        # that form closes it once from the record.
        record = {"ref": "act:100", "opened_at": T0 - 3600,
                  "since": T0 - 3600, "issue": 41,
                  "recovered_at": T0 - 900, "close_note": "Closing.",
                  "pending": True, "recovered": True,
                  "close_superseded_by_retitle": True}
        state = {"act_alarm": None, "act_recovery": {"act:100": record}}
        health.save(state)
        written = json.loads(health._path().read_text())
        self.assertIsNone(written["act_alarm"])
        self.assertEqual(written["act_recovery"]["act:100"]["issue"], 41)
        self.assertTrue(written["act_recovery"]["act:100"]["close_superseded_by_retitle"])
        self.assertIsNone(state["act_alarm"])
        self.act_runs("moltbook-general", (-300, self.ANSWERED))
        closes = []

        def close(rec, note, checkpoint=None):
            closes.append(rec["issue"])
            return {}

        with mock.patch.object(health, "_close_issue", side_effect=close):
            out, _ = health._watch_act(written, T0)
        self.assertEqual(closes, [41])
        self.assertEqual(out["act_alarm"], "cleared")
        self.assertIsNone(written["act_alarm"])
        self.assertIsNone(written["act_recovery"])

    def test_a_fallback_act_watcher_raises_a_successor_and_keeps_the_predecessor(self):
        # The act lane's fallback handoff, simulated
        # step for step as the merge-base watcher
        # runs it (the base watcher is not imported):
        # load by
        # merging the whole written state over the
        # merge-base fresh defaults, raise a
        # successor into the free act_alarm slot,
        # save the state whole. The predecessor
        # recovery record must remain in that saved
        # state — the fallback carries keys it does
        # not know through its load and save, and
        # the slot stands free for the successor
        # because the record no longer rides it as
        # a mirror.
        record = {"ref": "act:100", "opened_at": T0 - 3600,
                  "since": T0 - 3600, "issue": 41,
                  "recovered_at": T0 - 900, "close_note": "Closing.",
                  "pending": True, "recovered": True,
                  "close_superseded_by_retitle": True}
        state = {"act_alarm": None, "act_recovery": {"act:100": record}}
        health.save(state)
        written = json.loads(health._path().read_text())
        base_fresh = {"failures": 0, "first_failed_at": None, "last_failed_at": None,
                      "last_ok_at": None, "last_error": None, "alarm": None,
                      "cron_alarm": None, "act_alarm": None}
        loaded = {**base_fresh, **written}
        if not loaded.get("act_alarm"):
            loaded["act_alarm"] = {"ref": f"act:{int(T0 - 600)}",
                                   "opened_at": T0, "since": T0 - 600, "issue": 43}
        health._path().write_text(json.dumps(loaded, indent=2, sort_keys=True) + "\n")
        saved = json.loads(health._path().read_text())
        self.assertEqual(saved["act_alarm"]["issue"], 43)
        kept = saved["act_recovery"]["act:100"]
        self.assertEqual(kept["issue"], 41)
        self.assertTrue(kept["close_superseded_by_retitle"])
        self.assertTrue(kept["pending"])
        # This version loading the fallback's saved
        # state still finds the predecessor record
        # beside the successor alarm.
        reloaded = health.load()
        self.assertIn("act:100", reloaded["act_recovery"])
        self.assertEqual(reloaded["act_alarm"]["issue"], 43)

    def test_the_playbook_recovery_transition_is_saved_before_the_close(self):
        # As the act lane: the playbook's recovery
        # record and freed alarm slot are in the
        # saved state before its close is sent.
        state = {"playbook_alarm": {"book": {"ref": "playbook:book:1", "opened_at": T0 - 3600,
                                             "since": T0 - 3600, "issue": 41}}}
        seen = {}

        def close(record, note, checkpoint=None):
            seen.update(json.loads(health._path().read_text()))
            return {"issue_error": "the close was not confirmed; the next check tries again"}

        found = {"book": {"runs": 0, "ok_at": T0 - 300, "recent": True,
                          "since": T0 - 3600, "error": "boom"}}
        with mock.patch.object(health, "_playbook_runs", return_value=found), \
                mock.patch.object(health, "_close_issue", side_effect=close):
            out = health._watch_playbooks(state, T0)
        # The written slot stands free and the
        # recovery record itself is the governing
        # copy (see save).
        self.assertNotIn("book", seen["playbook_alarm"])
        self.assertEqual(seen["playbook_recovery"]["book"]["playbook:book:1"]["issue"], 41)
        self.assertEqual(out["playbook_alarm"], {"book": "closing"})

    def test_a_successor_alarm_keeps_its_status_beside_a_settled_recovery(self):
        # One retained recovery settles, another
        # still stands, and a successor outage raises
        # in the same check: the lane reports the
        # successor's raised status, with the settled
        # recovery riding separately — the recovery's
        # closing status never overwrites the
        # successor the output names.
        self.act_runs("moltbook-general", (-1800, self.LOST), (-1200, self.LOST), (-300, self.LOST))
        state = {"act_recovery": {
            "act:100": {"ref": "act:100", "issue": 41, "close_note": "Closing."},
            "act:200": {"ref": "act:200", "issue": 42, "close_note": "Closing."}}}

        def settle(recovery, note, checkpoint=None):
            if recovery["issue"] == 41:
                return {}
            return {"issue_error": "the close was not confirmed; the next check tries again"}

        def opens(alarm, issue, checkpoint=None):
            alarm["issue"] = 43

        with mock.patch.object(health, "_close_issue", side_effect=settle), \
                mock.patch.object(health, "_open_issue", side_effect=opens):
            out, _ = health._watch_act(state, T0)
        self.assertEqual(out["act_alarm"], "raised")
        self.assertEqual(out["act_recovery_closed"], {"closed": True})
        self.assertEqual(out["act_issue"], 43)

    def test_one_settled_recovery_beside_a_pending_one_reports_closing(self):
        # Two retained recoveries: one close settles,
        # the other still fails. The lane is closing,
        # never cleared, and the settled disposition
        # rides in act_recovery_closed.
        self.act_runs("moltbook-general", (-300, self.ANSWERED))
        state = {"act_recovery": {
            "act:100": {"ref": "act:100", "issue": 41, "close_note": "Closing."},
            "act:200": {"ref": "act:200", "issue": 42, "close_note": "Closing."}}}

        def settle(recovery, note, checkpoint=None):
            if recovery["issue"] == 41:
                return {}
            return {"issue_error": "the close was not confirmed; the next check tries again"}

        with mock.patch.object(health, "_close_issue", side_effect=settle):
            out, _ = health._watch_act(state, T0)
        self.assertEqual(out["act_alarm"], "closing")
        self.assertEqual(out["act_recovery_closed"], {"closed": True})
        self.assertEqual(sorted(state["act_recovery"]), ["act:200"])

    def test_a_playbooks_own_failures_are_no_provider_outage(self):
        own = {"ok": False, "error": "input feed failed", "failure": "playbook"}
        self.act_runs("moltbook-general", (-2400, own), (-1200, own), (-300, own))
        out = health.check()
        self.assertEqual((out["act_outage"], out["act_alarm"]), (None, None))

    def test_while_the_model_alarm_is_open_the_same_outage_files_one_issue(self):
        self.act_runs("moltbook-general", (-2400, self.LOST), (-1200, self.LOST), (-300, self.LOST))
        first, second = self.outage(2)
        self.assertEqual((second["alarm"], second["act_alarm"]), ("raised", None))
        self.assertEqual(second["act_outage"]["runs"], 3)
        self.assertEqual(len(self.gh.requests("POST", ISSUES)), 1)

    def noon(self, lost_at=-19800):
        """A noon post (06:30 UTC) with `make_up_hours = 6` whose run at
        `lost_at` from T0 the provider failed."""
        brain = self.root / "brain"
        (brain / "playbooks").mkdir(parents=True, exist_ok=True)
        (brain / "playbooks" / "noon.md").write_text('+++\ndescription = "x"\noutput = "post"\n+++\npost\n')
        storage = brain / "storage.db"
        storage.unlink(missing_ok=True)
        db = sqlite3.connect(storage)
        db.execute("create table docs (scope text default '', coll text, id text, created_ms integer default 0,"
                   " updated_ms integer default 0, deleted integer default 0, body text)")
        body = {"name": "teeny.noon", "enabled": True, "next_run_ms": int((T0 + 66600) * 1000),
                "schedule": {"kind": "cron", "expr": "30 6 * * *", "tz": "UTC"}}
        db.execute("insert into docs (coll, id, body) values ('cron.jobs', 'j9', ?)", (json.dumps(body),))
        run = {"job_id": "j9", "started_ms": int((T0 + lost_at) * 1000), "finished_ms": int((T0 + lost_at + 9) * 1000),
               "status": "ok"}
        db.execute("insert into docs (coll, id, body) values ('cron.runs', 'r1', ?)", (json.dumps(run),))
        db.commit()
        db.close()
        (brain / "cron.toml").write_text('[jobs.noon]\nschedule = "30 6 * * *"\ntz = "UTC"\ncommand = "bin/act noon"\n'
                                         "make_up_hours = 6\n")
        (self.root / "evals").mkdir(exist_ok=True)
        (self.root / "evals" / "cron.pinned.toml").write_text("")
        self.act_runs("noon", (lost_at + 10, self.LOST))

    def test_a_post_the_provider_lost_is_made_up_once_a_draft_is_answered_again(self):
        os.environ["TEENY_QUIET_HOURS"] = "off"
        self.noon()
        self.act_runs("moltbook-general", (-600, self.ANSWERED))
        self.core.replies = [ALIVE, result({"job_id": "j9", "status": "queued"})]
        out = health.check()
        self.assertEqual(out["caught_up"], [{"name": "teeny.noon", "slot": "2026-11-11T06:30:00Z",
                                             "lost": "provider"}])
        self.assertEqual(self.cron_runs(), [{"job_id": "j9"}])

    def test_a_lost_post_waits_while_the_drafts_still_fail(self):
        os.environ["TEENY_QUIET_HOURS"] = "off"
        self.noon()
        self.act_runs("moltbook-general", (-600, self.LOST))
        out = health.check()
        self.assertTrue(out["healthy"])
        self.assertEqual((out["caught_up"], self.cron_runs()), ([], []))

    # --- the re-screen -----------------------------------------------------------------------

    def outage_holds(self) -> tuple[int, int]:
        """An inbound mention and an own draft the judge held while it was
        down, ten minutes before T0."""
        self.at(-600)
        down = "the judge could not be reached: openhuman.inference_agent_chat_simple: core unreachable"
        mention = holds.record(direction="inbound", kind="message", context={"surface": "x", "post_id": "11"},
                               category="unknown", reason=down, by="judge", text="gm teeny")
        draft = holds.record(direction="outbound", kind="draft", context={"surface": "x"}, category="unknown",
                             reason="the judge answered in an unreadable shape", by="judge", text="gm frens")
        self.at(0)
        return mention["id"], draft["id"]

    def test_a_healthy_check_rescreens_what_the_outage_held(self):
        mention, draft = self.outage_holds()
        self.core.replies = [ALIVE, result({"response": json.dumps({"reason": "a greeting", "verdict": "clean"})})]
        out = health.check()
        self.assertTrue(out["healthy"])
        self.assertEqual({k: out["rescreen"][k] for k in ("checked", "cleared", "expired", "prohibited")},
                         {"checked": 2, "cleared": 1, "expired": 1, "prohibited": 0})
        self.assertEqual((holds.get(mention)["status"], holds.get(draft)["status"]), ("cleared", "expired"))
        # The probe, then the judge on the one inbound hold.
        self.assertEqual(len(self.core.calls), 2)

    def test_no_rescreen_runs_when_the_probe_failed(self):
        mention, draft = self.outage_holds()
        (out,) = self.outage(1)
        self.assertIsNone(out["rescreen"])
        self.assertEqual(len(self.core.calls), 1)
        for hold_id in (mention, draft):
            self.assertEqual((holds.get(hold_id)["status"], holds.get(hold_id)["rescreened_at"]), ("pending", None))

    def test_a_broken_rescreen_does_not_break_the_check(self):
        self.outage_holds()
        (self.root / "state" / "hands.db").unlink()
        (self.root / "state" / "hands.db").mkdir()
        out = health.check()
        self.assertTrue(out["healthy"])
        self.assertIn("rescreen_error", out)

    # --- the command ------------------------------------------------------------------------

    def test_bin_health_prints_one_json_line(self):
        env = {k: v for k, v in os.environ.items() if k != "TEENY_HANDS_DEBUG"}
        done = subprocess.run([str(REPO / "bin" / "health")], capture_output=True, text=True, env=env, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        lines = done.stdout.splitlines()
        self.assertEqual(len(lines), 1, done.stdout)
        self.assertEqual({k: json.loads(lines[0])[k] for k in ("ok", "healthy")}, {"ok": True, "healthy": True})


class RestoreValidationTest(unittest.TestCase):
    """The CR27 restore/validation fixes, at unit level."""

    def test_a_finite_but_unrenderable_stamp_is_not_usable(self):
        # 1e20 passes isfinite yet `_when` cannot render
        # it: validation must prove renderability.
        self.assertFalse(health._usable_stamp(1e20))
        self.assertFalse(health._usable_stamp(float("inf")))
        self.assertTrue(health._usable_stamp(T0))

    def test_a_model_ref_naming_an_unusable_moment_is_malformed(self):
        record = {"ref": "outage:inf", "opened_at": T0, "issue": None,
                  "issue_error": "not sent yet: the notice is checkpointed and its create is owed"}
        self.assertFalse(health._restorable(record, "model"))
        record = {"ref": f"outage:{int(T0)}", "opened_at": T0, "issue": None,
                  "issue_error": "not sent yet: the notice is checkpointed and its create is owed"}
        self.assertTrue(health._restorable(record, "model"))

    def test_model_first_skips_an_unrenderable_ref_moment(self):
        alarm = {"ref": "outage:inf", "opened_at": T0}
        self.assertEqual(health._model_first(alarm, {}), T0)
        alarm = {"ref": "outage:1e20", "opened_at": T0, "first_failed_at": 1e20}
        self.assertEqual(health._model_first(alarm, {}), T0)

    def test_a_restored_recovery_reports_an_upper_bound(self):
        exact = health._down_span({}, T0, T0 + 3600)
        bounded = health._down_span({"recovered_by": True}, T0, T0 + 3600)
        self.assertIn("about 60 minutes", exact)
        self.assertIn("at most 60 minutes", bounded)
        self.assertIn("recovered by", bounded)

    def test_an_unavailable_cron_listing_is_not_an_empty_scan(self):
        with mock.patch.object(health.cron_store, "jobs",
                               side_effect=health.cron_store.Unavailable("down")):
            self.assertIsNone(health.stale_crons(T0))

    def test_a_sidecar_failure_publishes_the_primary_without_the_slot(self):
        # The sidecar alone cannot be replaced: the
        # primary still publishes (probe/alarm updates
        # survive), carrying the owed record in its
        # pending list, never in the slot the older
        # checker would clear unfiled.
        with tempfile.TemporaryDirectory() as tmp:
            primary = Path(tmp) / "health.json"
            state = {**json.loads(json.dumps(health.FRESH)),
                     "failures": 2, "last_ok_at": T0,
                     "alarm": {"ref": f"outage:{int(T0)}", "opened_at": T0, "issue": None,
                               "issue_error": "not sent yet: the notice is checkpointed and its create is owed"}}
            with mock.patch.object(health, "_mirror_pendings", return_value=False), \
                    mock.patch.object(health, "_path", return_value=primary):
                health.save(state)
            written = json.loads(primary.read_text())
            self.assertEqual(written["failures"], 2)
            self.assertIsNone(written["alarm"])
            self.assertEqual([r["ref"] for r in written["pending_recovery"]],
                             [f"outage:{int(T0)}"])

    def _restore(self, state, payload):
        with tempfile.TemporaryDirectory() as tmp:
            sidecar = Path(tmp) / "health-pending.json"
            sidecar.write_text(json.dumps(payload))
            with mock.patch.object(health, "_pending_sidecar_path", return_value=sidecar):
                health._restore_pendings(state)
        return state

    def _pending_state(self, **overrides):
        state = {"alarm": None, "pending_recovery": [], "cron_alarm": None,
                 "cron_pending_recovery": [], "settled_refs": {}}
        state.update(overrides)
        return state

    def test_a_sidecar_undo_owed_reconciles_into_the_primary_pending_copy(self):
        # The sidecar replacement succeeded but the
        # primary replacement failed: the sidecar
        # holds the only copy of the witnessed
        # `undo_owed`, the primary still holds the
        # pre-PATCH record under the same ref. The
        # matching ref must not suppress the newer
        # sidecar progress on restart.
        ref = f"outage:{int(T0)}"
        primary = {"ref": ref, "opened_at": T0, "first_failed_at": T0,
                   "recovered_at": T0 + 900, "issue": 41, "pending": "close",
                   "issue_error": "the close was not confirmed"}
        sidecar_record = {**primary, "recovery_commented": True,
                          "close_attempted_at": T0 + 900,
                          "close_superseded_by_retitle": True,
                          "undo_owed": {"repo": "tiny-terminal/brain", "number": 41,
                                        "closed_at": "2026-11-11T12:15:00Z",
                                        "title": "Another incident entirely"}}
        state = self._pending_state(pending_recovery=[dict(primary)])
        self._restore(state, {"model": [sidecar_record], "cron": []})
        (record,) = state["pending_recovery"]
        self.assertEqual(record["undo_owed"]["title"], "Another incident entirely")
        self.assertTrue(record["close_superseded_by_retitle"])
        self.assertTrue(record["recovery_commented"])
        self.assertEqual(record["close_attempted_at"], T0 + 900)

    def test_a_sidecar_undo_owed_reconciles_into_the_primary_slot_copy(self):
        # The same lost primary replacement, with the
        # pre-PATCH record standing in the slot: the
        # sidecar's undo reaches the slot copy
        # instead of being suppressed by its ref.
        ref = f"outage:{int(T0)}"
        primary = {"ref": ref, "opened_at": T0, "first_failed_at": T0,
                   "recovered_at": T0 + 900, "issue": 41, "pending": "close",
                   "recovery_commented": True, "close_attempted_at": T0 + 900,
                   "issue_error": "the close was not confirmed"}
        sidecar_record = {**primary, "close_superseded_by_retitle": True,
                          "undo_owed": {"repo": "tiny-terminal/brain", "number": 41,
                                        "closed_at": "2026-11-11T12:15:00Z",
                                        "title": "Another incident entirely"}}
        state = self._pending_state(alarm=dict(primary))
        self._restore(state, {"model": [sidecar_record], "cron": []})
        held = state["alarm"] or state["pending_recovery"][0]
        self.assertEqual(held["undo_owed"]["title"], "Another incident entirely")

    def test_a_settled_ref_never_revives_from_a_stale_sidecar(self):
        # The settlement marker stands in the
        # primary: a stale sidecar mirror of the
        # settled record restores nothing, however
        # much progress it carries.
        ref = f"outage:{int(T0)}"
        sidecar_record = {"ref": ref, "opened_at": T0, "first_failed_at": T0,
                          "recovered_at": T0 + 900, "issue": 41, "pending": "close",
                          "close_superseded_by_retitle": True,
                          "undo_owed": {"repo": "tiny-terminal/brain", "number": 41,
                                        "closed_at": "2026-11-11T12:15:00Z",
                                        "title": "Another incident entirely"}}
        state = self._pending_state(settled_refs={ref: T0 + 2000})
        self._restore(state, {"model": [sidecar_record], "cron": []})
        self.assertEqual(state["pending_recovery"], [])
        self.assertIsNone(state["alarm"])

    def test_a_stale_sidecar_undo_does_not_revive_over_a_primary_cache_debt(self):
        # The primary copy is the newer one: its
        # undo already settled and only the listing
        # invalidation is owed. The stale sidecar's
        # `undo_owed` must not revive over that
        # later stage.
        ref = f"outage:{int(T0)}"
        primary = {"ref": ref, "opened_at": T0, "first_failed_at": T0,
                   "recovered_at": T0 + 900, "issue": 41, "pending": "close",
                   "recovery_commented": True, "close_attempted_at": T0 + 900,
                   "close_superseded_by_retitle": True,
                   "cache_forget_owed": {"repo": "tiny-terminal/brain"}}
        sidecar_record = {**primary,
                          "undo_owed": {"repo": "tiny-terminal/brain", "number": 41,
                                        "closed_at": "2026-11-11T12:15:00Z",
                                        "title": "Another incident entirely"}}
        sidecar_record.pop("cache_forget_owed")
        state = self._pending_state(pending_recovery=[dict(primary)])
        self._restore(state, {"model": [sidecar_record], "cron": []})
        (record,) = state["pending_recovery"]
        self.assertEqual(record["cache_forget_owed"], {"repo": "tiny-terminal/brain"})
        self.assertNotIn("undo_owed", record)

    def test_a_terminal_sidecar_record_reconciles_a_primary_still_holding_its_undo(self):
        # The sidecar copy reached the terminal
        # superseded stage (its undo settled,
        # no debt left) while the primary copy
        # still holds the owed undo: the
        # finished sidecar record must still
        # reconcile the primary copy instead of
        # being skipped as finished work.
        ref = f"outage:{int(T0)}"
        primary = {"ref": ref, "opened_at": T0, "first_failed_at": T0,
                   "recovered_at": T0 + 900, "issue": 41, "pending": "close",
                   "recovery_commented": True, "close_attempted_at": T0 + 900,
                   "close_superseded_by_retitle": True,
                   "undo_owed": {"repo": "tiny-terminal/brain", "number": 41,
                                 "closed_at": "2026-11-11T12:15:00Z",
                                 "title": "Another incident entirely"},
                   "issue_error": "reopening the retitled alarm issue could not be confirmed"}
        sidecar_record = {**primary}
        sidecar_record.pop("undo_owed")
        sidecar_record.pop("pending")
        sidecar_record.pop("issue_error")
        self.assertFalse(health._unfinished(sidecar_record))
        self.assertTrue(health._unfinished(primary))
        state = self._pending_state(pending_recovery=[dict(primary)])
        self._restore(state, {"model": [sidecar_record], "cron": []})
        (record,) = state["pending_recovery"]
        self.assertNotIn("undo_owed", record)
        self.assertTrue(record["close_superseded_by_retitle"])

    def test_a_terminal_sidecar_record_reconciles_the_slot_copy(self):
        # The same terminal sidecar record
        # beside a slot copy still holding its
        # undo: the slot copy reconciles too.
        ref = f"outage:{int(T0)}"
        primary = {"ref": ref, "opened_at": T0, "first_failed_at": T0,
                   "recovered_at": T0 + 900, "issue": 41, "pending": "close",
                   "recovery_commented": True, "close_attempted_at": T0 + 900,
                   "close_superseded_by_retitle": True,
                   "undo_owed": {"repo": "tiny-terminal/brain", "number": 41,
                                 "closed_at": "2026-11-11T12:15:00Z",
                                 "title": "Another incident entirely"},
                   "issue_error": "reopening the retitled alarm issue could not be confirmed"}
        sidecar_record = {**primary}
        sidecar_record.pop("undo_owed")
        sidecar_record.pop("pending")
        sidecar_record.pop("issue_error")
        state = self._pending_state(alarm=dict(primary))
        self._restore(state, {"model": [sidecar_record], "cron": []})
        held = state["alarm"] or state["pending_recovery"][0]
        self.assertNotIn("undo_owed", held)

    def test_a_malformed_issue_row_makes_the_creator_listing_unreadable(self):
        # A page carrying an issue row that cannot
        # be identified (no usable number, title or
        # state) proves no absence: the listing is
        # unreadable, never a complete final page a
        # caller could open a duplicate from.
        class Listing:
            def __init__(self, pages):
                self.pages = pages

            def _path(self, *parts):
                return "/" + "/".join(parts)

            def call(self, method, path, query=None):
                return self.pages[int(dict(query)["page"]) - 1]

        valid = {"number": 41, "title": "Teeny's model is not answering", "state": "open"}
        malformed = [
            {"title": "x", "state": "open"},
            {"number": 0, "title": "x", "state": "open"},
            {"number": True, "title": "x", "state": "open"},
            {"number": "41", "title": "x", "state": "open"},
            {"number": 42, "state": "open"},
            {"number": 42, "title": None, "state": "open"},
            {"number": 42, "title": "", "state": "open"},
            {"number": 42, "title": "x"},
            {"number": 42, "title": "x", "state": "weird"},
            None,
            "not a row",
        ]
        for row in malformed:
            with self.subTest(row=row):
                api = Listing([[valid, row]])
                self.assertIsNone(health._all_creator_issues(api, "tiny-terminal", "brain", "me"))
        # A malformed row on a later page poisons
        # the whole listing the same way.
        full = [{"number": n, "title": f"issue {n}", "state": "closed"} for n in range(1, 101)]
        api = Listing([full, [{"title": "Teeny's model is not answering", "state": "open"}]])
        self.assertIsNone(health._all_creator_issues(api, "tiny-terminal", "brain", "me"))

    def test_a_pull_request_row_is_skipped_by_the_creator_listing_validation(self):
        # A row positively identified as a pull
        # request is not an issue row: it carries no
        # issue identity to validate and never makes
        # the listing unreadable.
        class Listing:
            def _path(self, *parts):
                return "/" + "/".join(parts)

            def call(self, method, path, query=None):
                return [{"pull_request": {"url": "u"}},
                        {"number": 41, "title": "x", "state": "closed"}]

        got = health._all_creator_issues(Listing(), "tiny-terminal", "brain", "me")
        self.assertIsNotNone(got)
        self.assertEqual([row.get("number") for row in got], [None, 41])

    def test_a_malformed_pull_request_value_makes_the_listing_unreadable(self):
        # Only the mapping GitHub sends positively
        # identifies a pull request: a present but
        # malformed value proves no identity, so
        # the listing is unreadable instead of the
        # row slipping past issue validation.
        class Listing:
            def _path(self, *parts):
                return "/" + "/".join(parts)

            def call(self, method, path, query=None):
                return [{"pull_request": True, "number": 42,
                         "title": "x", "state": "open"}]

        self.assertIsNone(health._all_creator_issues(Listing(), "tiny-terminal", "brain", "me"))

    def test_an_empty_pull_request_marker_makes_the_listing_unreadable(self):
        # An empty pull_request mapping identifies
        # nothing: consumers read the marker by
        # truthiness, so the row could be dropped
        # from a listing still called complete.
        # Only a marker naming the pull request
        # by its own URLs skips issue validation.
        class Listing:
            def _path(self, *parts):
                return "/" + "/".join(parts)

            def call(self, method, path, query=None):
                return [{"pull_request": {}},
                        {"number": 41, "title": "x", "state": "closed"}]

        self.assertIsNone(health._all_creator_issues(Listing(), "tiny-terminal", "brain", "me"))

    def test_a_malformed_row_inside_a_full_page_makes_the_listing_unreadable(self):
        # The malformed row hides inside a full
        # 100-row page, with a valid short page
        # after it: the listing still proves no
        # absence.
        full = [{"number": n, "title": f"issue {n}", "state": "closed"} for n in range(1, 101)]
        full[57] = {"number": 58, "title": None, "state": "closed"}

        class Listing:
            def _path(self, *parts):
                return "/" + "/".join(parts)

            def call(self, method, path, query=None):
                page = int(dict(query)["page"])
                return full if page == 1 else [
                    {"number": 101, "title": "Teeny's model is not answering",
                     "state": "open"}]

        self.assertIsNone(health._all_creator_issues(Listing(), "tiny-terminal", "brain", "me"))


class RoutingCore:
    """A core whose model answers by name: `alive` is the set of models that
    answer. `inference_agent_chat_simple` runs on `model_override`, else on
    the model the core is set to; `config_update_model_settings` sets it.
    `inference_agent_chat` (a beat of the mind) runs on the set model."""

    def __init__(self, configured: str, alive: set[str]) -> None:
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        import threading

        self.configured, self.alive, self.calls = configured, set(alive), []
        #: The core's model windows: get_config reads them, and
        #: inference_update_model_settings replaces them whole, as the core does.
        self.registry = [{"id": configured, "provider": "local-openai", "context_window": 1048576, "vision": False},
                         {"id": "studio-model", "provider": "local-openai", "context_window": 1000000}]
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["content-length"])))
                fake.calls.append(body)
                data = json.dumps(fake.answer(body["method"].split(".", 1)[-1], body.get("params") or {})).encode()
                self.send_response(200)
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()

    def answer(self, method, params):
        if method == "config_update_model_settings":
            self.configured = params["default_model"]
            return result({"ok": True})
        if method == "inference_update_model_settings":
            self.registry = params["model_registry"]
            return result({"ok": True})
        if method == "get_config":
            return result({"config": {"model_registry": self.registry}})
        if method in ("inference_agent_chat_simple", "inference_agent_chat"):
            model = params.get("model_override") or self.configured
            if model in self.alive:
                return result({"response": f"ok from {model}"})
            return {"jsonrpc": "2.0", "id": 1, "error": {"message": f"{model}: HTTP 503"}}
        return result({})

    @property
    def url(self):
        return f"http://127.0.0.1:{self.server.server_port}"

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class FallbackRouteTest(unittest.TestCase):
    """docs/roadmap.md, A18: two failed checks in a row and a fallback model
    that answers move the core to it, with a diary note; the main model
    answering again moves it back. HealthTest's scratch and helpers, not its
    tests."""

    tearDown = HealthTest.tearDown
    configure = HealthTest.configure
    at = HealthTest.at
    inbox = HealthTest.inbox

    def setUp(self):
        HealthTest.setUp(self)
        self.core.close()
        self.core = RoutingCore("main-model", {"backup-model"})
        self.addCleanup(self.core.close)
        (self.root / "state" / "core.url").write_text(self.core.url + "\n")
        (self.root / "secrets" / "spine.env").write_text(
            "LADDER_URL=http://ladder/v1\nSPINE_MODEL=main-model\nSPINE_FALLBACK_MODEL=backup-model\n"
            "SPINE_FALLBACK_CONTEXT_WINDOW=128000\n")
        self.configure(DRY_RUN="1")

    def check_at(self, n):
        self.at(n * QUARTER)
        return health.check()

    def beat(self):
        """What a beat of the mind gets: a turn on the model the core is set to."""
        return hand.core("inference_agent_chat", {"message": "a beat", "agent_id": "teeny"}, timeout=5)

    def notes(self):
        path = self.root / "state" / "diary-notes.jsonl"
        return [json.loads(l) for l in path.read_text().splitlines()] if path.exists() else []

    def test_moving_to_the_fallback_keeps_every_other_models_window(self):
        # The registry write replaces the whole array: the fallback's window
        # written alone dropped the main model's and the studio's, and a turn
        # on either was then budgeted at 4,096 tokens and refused.
        self.check_at(0)
        self.check_at(1)
        self.assertEqual(self.core.configured, "backup-model")
        self.assertEqual({e["id"]: e["context_window"] for e in self.core.registry},
                         {"main-model": 1048576, "studio-model": 1000000, "backup-model": 128000})
        self.assertIs(self.core.registry[0]["vision"], False)

    def test_with_the_main_route_down_the_next_beat_runs_on_the_fallback(self):
        first = self.check_at(0)
        self.assertEqual((first["healthy"], first["route"]), (False, "main"))
        self.assertEqual(self.core.configured, "main-model")  # one failure is not two
        second = self.check_at(1)
        self.assertEqual(second["route"], "fallback", second)
        self.assertEqual(self.core.configured, "backup-model")
        self.assertEqual(self.beat()["response"], "ok from backup-model")
        settings = [c["params"] for c in self.core.calls if c["method"].endswith("config_update_model_settings")]
        self.assertEqual(settings[-1]["chat_provider"], "local-openai:backup-model")
        self.assertEqual(settings[-1]["agentic_provider"], "local-openai:backup-model")
        windows = [c["params"] for c in self.core.calls if c["method"].endswith("inference_update_model_settings")]
        self.assertEqual({e["id"]: e["context_window"] for e in windows[-1]["model_registry"]}["backup-model"], 128000)
        [note] = self.notes()
        self.assertIn("fallback model, backup-model", note["text"])
        self.assertEqual([s["kind"] for s in self.inbox() if s["surface"] == "health"][-1], "route")
        # The next check runs on the fallback and is healthy; main is asked
        # too, and while it is down nothing moves.
        third = self.check_at(2)
        self.assertEqual((third["healthy"], third["route"]), (True, "fallback"))
        self.assertEqual(len(self.notes()), 1)

    def test_back_on_main_once_it_answers_with_a_note(self):
        self.check_at(0)
        self.check_at(1)
        self.core.alive.add("main-model")
        out = self.check_at(2)
        self.assertEqual(out["route"], "main", out)
        self.assertEqual(self.core.configured, "main-model")
        self.assertEqual(self.beat()["response"], "ok from main-model")
        self.assertIn("answers again", self.notes()[-1]["text"])

    def test_no_fallback_model_no_switch(self):
        (self.root / "secrets" / "spine.env").write_text("SPINE_MODEL=main-model\n")
        self.check_at(0)
        out = self.check_at(1)
        self.assertNotIn("route", out)
        self.assertEqual(self.core.configured, "main-model")
        self.assertEqual(self.notes(), [])

    def test_a_fallback_that_is_down_too_is_not_switched_to(self):
        self.core.alive.clear()
        self.check_at(0)
        out = self.check_at(1)
        self.assertEqual(out["route"], "main")
        self.assertIn("did not answer either", out["route_error"])
        self.assertEqual(self.core.configured, "main-model")

    def test_after_a_reboot_back_on_main_the_failures_move_it_again(self):
        self.check_at(0)
        self.check_at(1)
        self.core.configured = "main-model"  # bin/spine boots on the main model
        self.check_at(2)
        out = self.check_at(3)
        self.assertEqual((out["route"], self.core.configured), ("fallback", "backup-model"))
        self.assertEqual(len(self.notes()), 1)  # already on the fallback: no second note

    def test_the_night_puts_the_notes_on_the_diary_page(self):
        import reflect

        self.check_at(0)
        self.check_at(1)
        text = reflect.diary_notes(T0 - 3600, T0 + 3600)
        self.assertTrue(text.startswith("## notes\n"))
        self.assertIn("backup-model", text)
        self.assertIsNone(reflect.diary_notes(T0 + 3600, T0 + 7200))


class ReopenedAfterTest(unittest.TestCase):
    """_reopened_after: a readable history with a
    reopen in the closure's own second is
    ambiguous — distinct from a transient read
    failure, which still answers None."""

    def _api(self, events):
        class Api:
            def _path(self, *parts):
                return "/".join(parts)

            def call(self, method, path, query=()):
                return events
        return Api()

    def test_a_same_second_reopen_is_ambiguous_not_unreadable(self):
        import health
        api = self._api([{"event": "reopened", "created_at": "2026-09-14T07:00:00Z"}])
        self.assertEqual(
            health._reopened_after(api, "o", "r", 1, "2026-09-14T07:00:00Z"), "ambiguous")

    def test_a_later_reopen_still_proves_the_replacement(self):
        import health
        api = self._api([{"event": "reopened", "created_at": "2026-09-14T07:00:01Z"}])
        self.assertIs(health._reopened_after(api, "o", "r", 1, "2026-09-14T07:00:00Z"), True)

    def test_a_clean_history_still_proves_no_reopen(self):
        import health
        api = self._api([{"event": "closed", "created_at": "2026-09-14T07:00:00Z"}])
        self.assertIs(health._reopened_after(api, "o", "r", 1, "2026-09-14T07:00:00Z"), False)


if __name__ == "__main__":
    unittest.main()
