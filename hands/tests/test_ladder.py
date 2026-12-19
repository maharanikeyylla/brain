"""hands/ladder: the autonomy ladder Teeny reads, and the fence proposal it
may file (docs/roadmap.md, G3; docs/governance.md, "How a fence changes").

A dry run produces an issue body that names the fence, the evidence and the
risk; a proposal for a fence the charter doesn't name is refused; one a week
at most; live, it opens one issue on Teeny's own repository and labels it
`fence-proposal`. GitHub is a stand-in."""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
sys.path.insert(0, str(REPO / "hands" / "lib"))
sys.path.insert(0, str(REPO / "bin" / "lib"))

import playbook  # noqa: E402
from teeny_hands import hand  # noqa: E402
from teeny_hands.ladder import cli  # noqa: E402

PROPOSAL = {
    "fence": "browser-deny",
    "title": "let the browser read one forum the deny list blocks",
    "ask": "take the forum's host off the browser's deny list",
    "evidence": "three browse tasks this week stopped at a link to it (L3.browser_week 4/7)",
    "would_do": "read the threads where agent builders compare tools",
    "risk": "a docs page could carry injected instructions; the operator task stays read-only and its notes are data",
}


class FakeGitHub:
    def __init__(self):
        self.opened: list[tuple] = []
        self.calls: list[tuple] = []

    def open_issue(self, owner, name, title, body):
        self.opened.append((owner, name, title, body))
        return {"number": 41, "html_url": f"https://github.com/{owner}/{name}/issues/41"}

    def call(self, method, path, query=(), body=None):
        self.calls.append((method, path, body))
        return [{"name": "fence-proposal"}]


class LadderTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        for part in ("evals", "docs", "secrets", "state"):
            (self.root / part).mkdir()
        shutil.copy(REPO / "evals" / "autonomy.toml", self.root / "evals")
        shutil.copy(REPO / "docs" / "governance.md", self.root / "docs")
        self.env = mock.patch.dict(os.environ, {"TEENY_ROOT": str(self.root)})
        self.env.start()
        os.environ.pop("DRY_RUN", None)
        self.secrets("SAFETY_JUDGE=0\n")

    def tearDown(self):
        self.env.stop()
        hand._ENV_CACHE = None
        self.tmp.cleanup()

    def secrets(self, text: str) -> None:
        (self.root / "secrets" / "teeny.env").write_text(text)
        hand._ENV_CACHE = None

    def test_the_report_is_what_frozen_code_counts(self):
        caps = {c["capability"]: c for c in cli.report()["capabilities"]}
        self.assertEqual(caps["merge"]["level"], 4)
        self.assertTrue(any("L5.human_merged 0/5" in s for s in caps["merge"]["still_needs"]))

    def test_fences_are_the_charters(self):
        out = cli.fences()
        ids = {f["id"] for f in out["fences"]}
        self.assertTrue({"guard", "wallet-caps", "browser-deny", "ladder", "reviewer"} <= ids)
        self.assertIn("ladder:merge", out["capabilities"])

    def test_a_dry_run_names_the_fence_the_evidence_and_the_risk(self):
        out = cli.propose(None, dict(PROPOSAL))
        self.assertTrue(out["dry_run"])
        self.assertEqual((out["would_open_issue"], out["label"]), ("tiny-terminal/brain", "fence-proposal"))
        self.assertTrue(out["title"].startswith("fence-proposal: "))
        body = out["body"]
        self.assertIn("**Fence:** `browser-deny`: The browser opens public https pages only, never a host on", body)
        self.assertIn("## My evidence\n\n" + PROPOSAL["evidence"], body)
        self.assertIn("## What could go wrong\n\n" + PROPOSAL["risk"], body)
        self.assertIn("## What I would do with it", body)
        # A rehearsal opens nothing and counts nothing.
        self.assertEqual(cli.propose(None, dict(PROPOSAL))["dry_run"], True)

    def test_a_level_proposal_carries_the_ladders_own_count(self):
        out = cli.propose(None, {**PROPOSAL, "fence": "ladder:merge"})
        self.assertIn("`merge`, at L4", out["body"])
        self.assertIn("L5.human_merged 0/5", out["body"])

    def test_an_unknown_fence_or_capability_is_refused(self):
        for fence in ("the-off-switch", "ladder:everything"):
            with self.assertRaises(hand.Refused):
                cli.propose(None, {**PROPOSAL, "fence": fence})

    def test_every_field_is_needed_and_nothing_else_is_taken(self):
        for missing in ("evidence", "risk", "fence"):
            body = dict(PROPOSAL)
            body.pop(missing)
            with self.assertRaises(hand.Refused):
                cli.propose(None, body)
        with self.assertRaises(hand.Refused):
            cli.propose(None, {**PROPOSAL, "labels": ["approved"]})
        with self.assertRaises(hand.Refused):
            cli.propose(None, {**PROPOSAL, "risk": "x" * 2000})

    def test_live_it_opens_one_labelled_issue_a_week(self):
        self.secrets("SAFETY_JUDGE=0\nDRY_RUN=0\nGITHUB_TOKEN=t\n")
        gh = FakeGitHub()
        out = cli.propose(None, dict(PROPOSAL), gh)
        self.assertEqual((out["number"], out["label"]), (41, True))
        self.assertEqual(gh.opened[0][:2], ("tiny-terminal", "brain"))
        self.assertEqual(gh.calls, [("POST", "/repos/tiny-terminal/brain/issues/41/labels", {"labels": ["fence-proposal"]})])
        with self.assertRaises(hand.Refused) as refused:
            cli.propose(None, dict(PROPOSAL), gh)
        self.assertEqual(refused.exception.detail.get("rule"), "weekly")
        self.assertEqual(len(gh.opened), 1)
        os.environ["TEENY_NOW"] = str(hand.now() + 8 * 86400)
        try:
            cli.propose(None, dict(PROPOSAL), gh)
        finally:
            os.environ.pop("TEENY_NOW")
        self.assertEqual(len(gh.opened), 2)

    def pending_rows(self):
        conn = hand.open_db(cli._SCHEMA)
        try:
            return conn.execute("SELECT repo, op FROM fence_proposal_pending").fetchall()
        finally:
            conn.close()

    def seed_pending(self, repo: str):
        conn = hand.open_db(cli._SCHEMA)
        try:
            cli._ensure_fingerprint(conn)
            with hand.transaction(conn):
                conn.execute(
                    "INSERT INTO fence_proposal_pending (at, fence, repo, title, body, op, fingerprint) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (hand.now(), PROPOSAL["fence"], repo, "fence-proposal: seeded", "seeded body",
                     "cccccccccccccccccccccccccccccccc", cli._fingerprint(cli._clean(dict(PROPOSAL)))))
        finally:
            conn.close()

    def test_an_invalid_issue_repository_reserves_nothing(self):
        # LADDER_ISSUE_REPO=brain is not OWNER/REPO:
        # the proposal is refused before any pending
        # row exists, so correcting the setting lets
        # the next proposal go instead of replaying
        # the invalid slug.
        self.secrets("SAFETY_JUDGE=0\nDRY_RUN=0\nGITHUB_TOKEN=<redacted>\nLADDER_ISSUE_REPO=brain\n")
        with self.assertRaises(hand.HandError):
            cli.propose(None, dict(PROPOSAL), FakeGitHub())
        self.assertEqual(self.pending_rows(), [])

    def test_a_pending_row_under_an_invalid_repository_is_retired(self):
        # A reservation saved under `brain` could never
        # have reached GitHub: the next proposal
        # retires it and files under the corrected
        # repository instead of replaying the slug.
        self.secrets("SAFETY_JUDGE=0\nDRY_RUN=0\nGITHUB_TOKEN=<redacted>\n")
        self.seed_pending("brain")
        gh = FakeGitHub()
        out = cli.propose(None, dict(PROPOSAL), gh)
        self.assertEqual(out["number"], 41)
        self.assertEqual(gh.opened[0][:2], ("tiny-terminal", "brain"))
        self.assertEqual(self.pending_rows(), [])

    def test_a_dry_run_never_releases_a_pending_reservation(self):
        # The hand refuses the replayed proposal and an
        # old confirmed rejection stands in the ledger:
        # a rehearsal still changes no stored state —
        # the reservation survives the preview and only
        # a live retry releases it.
        from teeny_hands.gh import actions
        self.seed_pending("tiny-terminal/brain")
        with mock.patch.object(actions, "open_issue", side_effect=hand.Refused("held", rule="test")), \
                mock.patch.object(actions, "create_outcome", return_value={"outcome": "failed"}):
            with self.assertRaises(hand.Refused):
                cli.propose(None, dict(PROPOSAL), FakeGitHub())
        self.assertEqual(len(self.pending_rows()), 1)
        self.secrets("SAFETY_JUDGE=0\nDRY_RUN=0\nGITHUB_TOKEN=<redacted>\n")
        with mock.patch.object(actions, "open_issue", side_effect=hand.Refused("held", rule="test")), \
                mock.patch.object(actions, "create_outcome", return_value={"outcome": "failed"}):
            with self.assertRaises(hand.HandError):
                cli.propose(None, dict(PROPOSAL), FakeGitHub())
        self.assertEqual(self.pending_rows(), [])

    def test_a_dry_run_never_retires_an_invalid_repository_reservation(self):
        # A pending reservation saved under a
        # repository the hand rejects could never
        # have reached GitHub, so a live retry
        # retires it — but a rehearsal changes no
        # stored state: the preview leaves the row
        # standing, and only that retry cleans it.
        # The preview itself is the proposal the
        # live call would submit after discarding
        # the invalid reservation — the current
        # submission B, title, body, and fence —
        # never the reserved proposal A under the
        # corrected repository.
        self.seed_pending("brain")
        other = {**PROPOSAL, "fence": "ladder:merge",
                 "title": "let merges land without a person",
                 "ask": "merge a green pull request without waiting for a person",
                 "evidence": "nine merges this month waited on a person (L5.human_merged 0/5)",
                 "would_do": "merge the next green pull request myself",
                 "risk": "a bad merge could land; the checks stay the gate"}
        out = cli.propose(None, dict(other), FakeGitHub())
        self.assertTrue(out.get("dry_run"))
        self.assertEqual(out.get("would_open_issue"), "tiny-terminal/brain")
        self.assertEqual(out.get("fence"), "ladder:merge")
        self.assertEqual(out.get("title"), "fence-proposal: let merges land without a person")
        self.assertIn("## What I am asking for\n\n" + other["ask"], out["body"])
        self.assertIn("## My evidence\n\n" + other["evidence"], out["body"])
        self.assertIn("`merge`, at L4", out["body"])
        self.assertNotIn("seeded body", out["body"])
        self.assertEqual(len(self.pending_rows()), 1)
        self.secrets("SAFETY_JUDGE=0\nDRY_RUN=0\nGITHUB_TOKEN=<redacted>\n")
        gh = FakeGitHub()
        cli.propose(None, dict(other), gh)
        self.assertEqual(len(gh.opened), 1)
        self.assertEqual(gh.opened[0][2], "fence-proposal: let merges land without a person")
        self.assertEqual(self.pending_rows(), [])

    def test_a_cap_refusal_on_replay_records_the_confirmed_proposal(self):
        # External creates were disabled after
        # GitHub accepted the reserved proposal:
        # the replay meets the cap before the
        # ledger is read, but the read-only
        # ledger proves this exact operation
        # opened issue 41. The reservation
        # completes and the weekly record lands
        # without authorizing any new create,
        # instead of the saved row blocking every
        # later proposal while the cap is off.
        from teeny_hands.gh import actions
        self.secrets("SAFETY_JUDGE=0\nDRY_RUN=0\nGITHUB_TOKEN=<redacted>\n")
        self.seed_pending("tiny-terminal/brain")
        with mock.patch.object(actions, "open_issue",
                               side_effect=hand.Refused("cap", rule="external-cap")), \
                mock.patch.object(actions, "create_outcome",
                                  return_value={"outcome": "opened", "number": 41,
                                                "html_url": "https://x/41",
                                                "title": "fence-proposal: seeded"}) as outcome:
            out = cli.propose(None, dict(PROPOSAL), FakeGitHub())
        self.assertEqual(out["number"], 41)
        self.assertEqual(self.pending_rows(), [])
        outcome.assert_called_with({"repo": "tiny-terminal/brain",
                                    "nonce": "cccccccccccccccccccccccccccccccc"})
        conn = hand.open_db(cli._SCHEMA)
        try:
            recorded = [tuple(r) for r in conn.execute("SELECT repo, number FROM fence_proposals")]
        finally:
            conn.close()
        self.assertEqual(recorded, [("tiny-terminal/brain", 41)])

    def test_an_unsent_replay_answer_still_reconciles_an_opened_ledger(self):
        # The cap answers open_not_sent instead
        # of raising: the ledger's opened
        # verdict still completes the
        # reservation rather than leaving it
        # pending forever.
        from teeny_hands.gh import actions
        self.secrets("SAFETY_JUDGE=0\nDRY_RUN=0\nGITHUB_TOKEN=<redacted>\n")
        self.seed_pending("tiny-terminal/brain")
        with mock.patch.object(actions, "open_issue",
                               return_value={"open_not_sent": True, "number": None}), \
                mock.patch.object(actions, "create_outcome",
                                  return_value={"outcome": "opened", "number": 41,
                                                "html_url": "https://x/41",
                                                "title": "fence-proposal: seeded"}) as outcome:
            out = cli.propose(None, dict(PROPOSAL), FakeGitHub())
        self.assertEqual(out["number"], 41)
        self.assertEqual(self.pending_rows(), [])
        outcome.assert_called_with({"repo": "tiny-terminal/brain",
                                    "nonce": "cccccccccccccccccccccccccccccccc"})

    def test_a_second_ledger_read_opened_completes_the_reservation(self):
        # The first ledger read fails
        # transiently; the retry confirms the
        # opening, and that confirmation
        # completes the reservation instead of
        # re-raising the cap refusal.
        from teeny_hands.gh import actions
        self.secrets("SAFETY_JUDGE=0\nDRY_RUN=0\nGITHUB_TOKEN=<redacted>\n")
        self.seed_pending("tiny-terminal/brain")
        with mock.patch.object(actions, "open_issue",
                               side_effect=hand.Refused("cap", rule="external-cap")), \
                mock.patch.object(actions, "create_outcome",
                                  side_effect=[RuntimeError("unreadable"),
                                               {"outcome": "opened", "number": 41,
                                                "html_url": "https://x/41",
                                                "title": "fence-proposal: seeded"}]):
            out = cli.propose(None, dict(PROPOSAL), FakeGitHub())
        self.assertEqual(out["number"], 41)
        self.assertEqual(self.pending_rows(), [])

    def test_a_cap_refusal_on_replay_records_a_recovered_proposal_then_refuses(self):
        # The same confirmed recovery under a
        # different new proposal: the recovered
        # issue is recorded first, and only then
        # does the weekly refusal answer the new
        # proposal \u2014 the reservation never
        # survives to block it forever.
        from teeny_hands.gh import actions
        self.secrets("SAFETY_JUDGE=0\nDRY_RUN=0\nGITHUB_TOKEN=<redacted>\n")
        conn = hand.open_db(cli._SCHEMA)
        try:
            cli._ensure_fingerprint(conn)
            with hand.transaction(conn):
                conn.execute(
                    "INSERT INTO fence_proposal_pending (at, fence, repo, title, body, op, fingerprint) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (hand.now(), PROPOSAL["fence"], "someone/project", "fence-proposal: seeded",
                     "seeded body", "cccccccccccccccccccccccccccccccc", "a-different-proposal"))
        finally:
            conn.close()
        with mock.patch.object(actions, "open_issue",
                               side_effect=hand.Refused("cap", rule="external-cap")), \
                mock.patch.object(actions, "create_outcome",
                                  return_value={"outcome": "opened", "number": 41,
                                                "html_url": "https://x/41",
                                                "title": "fence-proposal: seeded"}) as outcome:
            with self.assertRaises(hand.Refused) as refused:
                cli.propose(None, dict(PROPOSAL), FakeGitHub())
        self.assertEqual(refused.exception.detail["rule"], "weekly")
        outcome.assert_called_with({"repo": "someone/project",
                                    "nonce": "cccccccccccccccccccccccccccccccc"})
        self.assertEqual(self.pending_rows(), [])
        conn = hand.open_db(cli._SCHEMA)
        try:
            recorded = [tuple(r) for r in conn.execute("SELECT repo, number FROM fence_proposals")]
        finally:
            conn.close()
        self.assertEqual(recorded, [("someone/project", 41)])

    def test_a_guard_refusal_on_replay_releases_the_reservation(self):
        # The process stopped after reserving A;
        # the replay meets a guard refusal, and the
        # ledger reconciliation proves no earlier
        # create stands: no intent row exists, and
        # every sent create writes one first, so
        # nothing published. The proven unpublished
        # outcome — never the refusal alone —
        # releases the reservation live, so
        # corrected words can go instead of
        # replaying the refused draft forever. A
        # rehearsal still releases nothing.
        from teeny_hands.gh import actions
        self.seed_pending("tiny-terminal/brain")
        with mock.patch.object(actions, "open_issue", side_effect=hand.Refused("held", rule="test")), \
                mock.patch.object(actions, "create_outcome", return_value={"outcome": "no_record"}):
            with self.assertRaises(hand.Refused):
                cli.propose(None, dict(PROPOSAL), FakeGitHub())
        self.assertEqual(len(self.pending_rows()), 1)
        self.secrets("SAFETY_JUDGE=0\nDRY_RUN=0\nGITHUB_TOKEN=<redacted>\n")
        with mock.patch.object(actions, "open_issue", side_effect=hand.Refused("held", rule="test")), \
                mock.patch.object(actions, "create_outcome", return_value={"outcome": "no_record"}):
            # The ledger confirms no GitHub
            # rejection — nothing was sent — so the
            # guard's own refusal is the answer,
            # never a claim GitHub rejected it; the
            # reservation is still released.
            with self.assertRaises(hand.Refused):
                cli.propose(None, dict(PROPOSAL), FakeGitHub())
        self.assertEqual(self.pending_rows(), [])

    def test_a_missing_token_on_replay_returns_the_setup_error_and_releases(self):
        # The process stopped after saving the
        # reservation and before any create reached
        # the ledger. On retry the GitHub token is
        # unavailable, so client setup fails before
        # any request reaches GitHub: the ledger's
        # `no_record` proves the reservation
        # unpublished and releases it, but the
        # caller hears the setup error that
        # actually happened — correcting the
        # proposal text cannot fix a missing token,
        # and GitHub rejected nothing.
        self.secrets("SAFETY_JUDGE=0\nDRY_RUN=0\n")
        self.seed_pending("tiny-terminal/brain")
        with self.assertRaises(hand.HandError) as caught:
            cli.propose(None, dict(PROPOSAL))
        self.assertIn("GITHUB_TOKEN", str(caught.exception))
        self.assertNotIn("rejected", str(caught.exception))
        self.assertEqual(self.pending_rows(), [])

    def test_a_fresh_setup_error_releases_the_reservation_it_just_made(self):
        # A fresh propose whose client setup
        # fails before any POST (a missing token)
        # raises after saving its reservation: the
        # ledger's no_record proves nothing was
        # published, so the fresh reservation is
        # released with the original setup error —
        # never kept for the next proposal to
        # publish in its place.
        from teeny_hands.gh import actions
        self.secrets("SAFETY_JUDGE=0\nDRY_RUN=0\nGITHUB_TOKEN=<redacted>\n")
        with mock.patch.object(actions, "open_issue",
                               side_effect=hand.HandError("GITHUB_TOKEN is not set")), \
                mock.patch.object(actions, "create_outcome", return_value={"outcome": "no_record"}):
            with self.assertRaises(hand.HandError) as caught:
                cli.propose(None, dict(PROPOSAL), FakeGitHub())
        self.assertIn("GITHUB_TOKEN", str(caught.exception))
        self.assertEqual(self.pending_rows(), [])

    def test_a_pending_replay_open_not_sent_releases_on_a_proven_outcome(self):
        # The replay's send claim rolled back and
        # the hand answered open_not_sent without
        # writing a create record: the ledger
        # lookup decides, and no_record releases
        # the retained reservation. The same
        # answer over an unreadable ledger keeps
        # it — open_not_sent alone proves nothing.
        from teeny_hands.gh import actions
        self.secrets("SAFETY_JUDGE=0\nDRY_RUN=0\nGITHUB_TOKEN=<redacted>\n")
        self.seed_pending("tiny-terminal/brain")
        with mock.patch.object(actions, "open_issue", return_value={"open_not_sent": True}), \
                mock.patch.object(actions, "create_outcome", return_value={"outcome": "no_record"}):
            with self.assertRaises(hand.HandError):
                cli.propose(None, dict(PROPOSAL), FakeGitHub())
        self.assertEqual(self.pending_rows(), [])
        self.seed_pending("tiny-terminal/brain")
        with mock.patch.object(actions, "open_issue", return_value={"open_not_sent": True}), \
                mock.patch.object(actions, "create_outcome", side_effect=RuntimeError("unreadable")):
            with self.assertRaises(hand.HandError):
                cli.propose(None, dict(PROPOSAL), FakeGitHub())
        self.assertEqual(len(self.pending_rows()), 1)

    def test_a_refusal_with_an_uncertain_create_keeps_the_reservation(self):
        # A cap refusal raises Refused before the
        # ledger is read, and the earlier create
        # may already have opened: the exception
        # class alone must never release the
        # reservation, or the opened proposal
        # would go unrecorded and the weekly rule
        # would pass a second one.
        from teeny_hands.gh import actions
        self.seed_pending("tiny-terminal/brain")
        self.secrets("SAFETY_JUDGE=0\nDRY_RUN=0\nGITHUB_TOKEN=<redacted>\n")
        with mock.patch.object(actions, "open_issue", side_effect=hand.Refused("held", rule="test")), \
                mock.patch.object(actions, "create_outcome", return_value={"outcome": "uncertain"}):
            with self.assertRaises(hand.Refused):
                cli.propose(None, dict(PROPOSAL), FakeGitHub())
        self.assertEqual(len(self.pending_rows()), 1)

    def test_a_different_fence_under_the_same_title_is_not_the_pending_proposals_success(self):
        # Proposal A was reserved, then the process
        # stopped. Proposal B shares A's title but
        # names a different fence: B reconciles A as
        # stored and is refused for the week — A's
        # issue is never reported as B's submission.
        self.secrets("SAFETY_JUDGE=0\nDRY_RUN=0\nGITHUB_TOKEN=<redacted>\n")
        gh = FakeGitHub()
        fields = cli._clean(dict(PROPOSAL))
        issue = cli.build(fields)
        conn = hand.open_db(cli._SCHEMA)
        try:
            cli._ensure_fingerprint(conn)
            with hand.transaction(conn):
                conn.execute(
                    "INSERT INTO fence_proposal_pending (at, fence, repo, title, body, op, fingerprint) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (hand.now(), fields["fence"], "tiny-terminal/brain", issue["title"], issue["body"],
                     "0123456789abcdef" * 2, cli._fingerprint(fields)))
        finally:
            conn.close()
        other = dict(PROPOSAL)
        other["fence"] = "ladder:merge" if fields["fence"] != "ladder:merge" else "ladder:push"
        with self.assertRaises(hand.Refused) as refused:
            cli.propose(None, other, gh)
        self.assertEqual(refused.exception.detail.get("rule"), "weekly")
        self.assertEqual(len(gh.opened), 1)
        self.assertTrue(gh.opened[0][3].startswith(issue["body"]))  # A's stored body, not B's
        self.assertIn("browser-deny", gh.opened[0][3])

    def test_the_fingerprint_migration_tolerates_a_duplicate_column_race(self):
        # The column check and the ALTER are serialized
        # inside the proposal lock, and a writer
        # outside it landing the same migration between
        # the check and ours is tolerated, never a
        # crashed proposal.
        import sqlite3

        conn = hand.open_db(cli._SCHEMA)
        try:
            cli._ensure_fingerprint(conn)
            cli._ensure_fingerprint(conn)  # standing column: no second ALTER, no error
        finally:
            conn.close()

        class Racing:
            def execute(self, sql, *args):
                if sql.startswith("PRAGMA"):
                    return [(0, "id", "INTEGER", 0, None, 1)]
                raise sqlite3.OperationalError("duplicate column name: fingerprint")

        cli._ensure_fingerprint(Racing())  # tolerated

    def test_a_retry_eight_days_after_reserving_stamps_the_creation_time(self):
        # The process stopped after saving the
        # reservation but before sending; the retry
        # eight days later creates the issue then, so
        # the weekly slot runs from the creation, and
        # a second proposal that week is refused.
        self.secrets("SAFETY_JUDGE=0\nDRY_RUN=0\nGITHUB_TOKEN=<redacted>\n")
        gh = FakeGitHub()
        now = hand.now()
        fields = cli._clean(dict(PROPOSAL))
        issue = cli.build(fields)
        conn = hand.open_db(cli._SCHEMA)
        try:
            with hand.transaction(conn):
                conn.execute(
                    "INSERT INTO fence_proposal_pending (at, fence, repo, title, body, op) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (now - 8 * 86400, fields["fence"], "tiny-terminal/brain",
                     issue["title"], issue["body"], "0123456789abcdef" * 2))
        finally:
            conn.close()
        out = cli.propose(None, dict(PROPOSAL), gh)
        self.assertEqual(out["number"], 41)
        conn = hand.open_db(cli._SCHEMA)
        try:
            at = conn.execute("SELECT at FROM fence_proposals").fetchone()[0]
        finally:
            conn.close()
        self.assertGreaterEqual(at, now)
        with self.assertRaises(hand.Refused) as refused:
            cli.propose(None, {**PROPOSAL, "fence": "ladder:merge"}, gh)
        self.assertEqual(refused.exception.detail.get("rule"), "weekly")
        self.assertEqual(len(gh.opened), 1)

    def test_a_create_the_hand_did_not_send_records_no_proposal(self):
        # The hand could not record its create (the
        # claim transaction rolled back), so it sent
        # nothing: the proposal is not recorded, the
        # weekly cap is not spent, and a retry opens.
        self.secrets("SAFETY_JUDGE=0\nDRY_RUN=0\nGITHUB_TOKEN=<redacted>\n")
        gh = FakeGitHub()
        with mock.patch("teeny_hands.gh.actions._claim_create_send", return_value=("ledger_unavailable", {})):
            with self.assertRaises(hand.HandError):
                cli.propose(None, dict(PROPOSAL), gh)
        self.assertEqual(gh.opened, [])
        out = cli.propose(None, dict(PROPOSAL), gh)
        self.assertEqual(out["number"], 41)

    def test_a_retry_keeps_its_identity_when_the_ladder_report_moves(self):
        # The ladder's own numbers are read fresh on every
        # build: evidence moving (0/5 to 1/5) between an
        # uncertain create and its retry must not rename
        # the operation and file the proposal twice.
        self.secrets("SAFETY_JUDGE=0\nDRY_RUN=0\nGITHUB_TOKEN=t\n")
        seen = []

        def uncertain(body, gh=None, judge=True):
            seen.append(body)
            return {"open_uncertain": True, "repo": body["repo"], "op": body["op"]}

        def report_with(needs):
            return {"capabilities": [{"capability": "merge", "level": 4, "effective": 4, "next": 5,
                                      "dropped_by": [], "still_needs": [needs], "evidence": []}]}

        proposal = {**PROPOSAL, "fence": "ladder:merge"}
        with mock.patch("teeny_hands.gh.actions.open_issue", side_effect=uncertain):
            with mock.patch.object(cli, "report", return_value=report_with("L5.human_merged 0/5")):
                with self.assertRaises(hand.HandError):
                    cli.propose(None, dict(proposal), FakeGitHub())
            with mock.patch.object(cli, "report", return_value=report_with("L5.human_merged 1/5")):
                with self.assertRaises(hand.HandError):
                    cli.propose(None, dict(proposal), FakeGitHub())
        self.assertEqual(len(seen), 2)
        self.assertIn("0/5", seen[0]["body"])
        self.assertIn("1/5", seen[1]["body"])  # the report moved on
        self.assertEqual(seen[0]["op"], seen[1]["op"])  # the identity did not

    def test_the_playbook_parses_and_can_only_propose(self):
        got = playbook.load(REPO / "brain", "fence-proposal", REPO / "hands")
        self.assertEqual(got["output"], "hand:ladder propose")
        self.assertEqual(playbook.VERB_OUTPUTS["ladder"], ("propose",))

    def test_the_hand_is_frozen(self):
        import frozen

        patterns = frozen.parse_patterns((REPO / "evals" / "frozen.txt").read_text())
        for path in ("hands/ladder", "hands/lib/teeny_hands/ladder/cli.py"):
            self.assertIsNotNone(frozen.frozen_pattern(path, patterns), path)
        self.assertIsNone(frozen.frozen_pattern("brain/playbooks/fence-proposal.md", patterns))


if __name__ == "__main__":
    unittest.main()
