"""hands/gh's acting verbs: the guard on every word, the rules, DRY_RUN, the
ledger, and the push's secret scan, against the fake GitHub and local bare
remotes."""

from __future__ import annotations

import json
import os
import subprocess
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from .support import T0, TOKEN, Scratch, git
from teeny_hands import hand
from teeny_hands.gh import actions
from teeny_hands.guard import holds


def ledger() -> list[dict]:
    conn = hand.db()
    conn.executescript(actions.SCHEMA)
    return [dict(r) for r in conn.execute("SELECT * FROM gh_actions ORDER BY id")]


class RecordedCreateByOpTest(Scratch):
    """One operation identity reused for two
    creates under different titles: the
    guard-refusal fallback resolves the draft
    to its own recorded create and never
    combines one create's issue with another's
    title."""

    def _rows(self):
        conn = hand.db()
        conn.executescript(actions.SCHEMA)
        rows = [
            ("open-issue-intent", None, {"op": "op1", "title": "Title A"}),
            ("open-issue", "41", {"op": "op1", "title": "Title A", "url": "https://x/41"}),
            ("open-issue-intent", None, {"op": "op1", "title": "Title B"}),
            ("open-issue", "42", {"op": "op1", "title": "Title B", "url": "https://x/42"}),
        ]
        for i, (verb, ref, detail) in enumerate(rows):
            conn.execute(
                "INSERT INTO gh_actions (at, verb, repo, external, ref, detail) VALUES (?, ?, ?, 0, ?, ?)",
                (T0 + i, verb, "tiny-terminal/brain", ref, json.dumps(detail)))
        conn.commit()
        conn.close()

    def test_the_draft_resolves_to_its_own_create(self):
        self._rows()
        state, info, admitted = actions._recorded_create_by_op("tiny-terminal/brain", "op1", "Title B")
        self.assertEqual(state, "opened")
        self.assertEqual(info["number"], 42)
        self.assertEqual(admitted, "Title B")
        state, info, admitted = actions._recorded_create_by_op("tiny-terminal/brain", "op1", "Title A")
        self.assertEqual((state, info["number"], admitted), ("opened", 41, "Title A"))

    def test_a_draft_title_binding_resolves_the_styled_create(self):
        # The same operation first expired under
        # `Title B`, then published the styled
        # `the model, is down` from the raw draft
        # `the model \u2014 is down`. The intent rows
        # carry the draft each admitted title came
        # from, so the guard-refused retry naming
        # only the raw draft resolves to its own
        # recorded create instead of answering
        # uncertain over two admitted titles.
        conn = hand.db()
        conn.executescript(actions.SCHEMA)
        rows = [
            ("open-issue-intent", None, {"op": "op1", "title": "Title B", "draft_title": "Title B"}),
            ("open-issue-not-sent", None, {"op": "op1", "title": "Title B", "intent_rowid": 1}),
            ("open-issue-intent", None, {"op": "op1", "title": "the model, is down",
                                         "draft_title": "the model \u2014 is down"}),
            ("open-issue", "42", {"op": "op1", "title": "the model, is down", "url": "https://x/42"}),
        ]
        for i, (verb, ref, detail) in enumerate(rows):
            conn.execute(
                "INSERT INTO gh_actions (at, verb, repo, external, ref, detail) VALUES (?, ?, ?, 0, ?, ?)",
                (T0 + i, verb, "tiny-terminal/brain", ref, json.dumps(detail)))
        conn.commit()
        conn.close()
        state, info, admitted = actions._recorded_create_by_op(
            "tiny-terminal/brain", "op1", "the model \u2014 is down")
        self.assertEqual((state, info["number"], admitted), ("opened", 42, "the model, is down"))

    def test_an_undistinguished_draft_answers_uncertain(self):
        self._rows()
        state, _info, _admitted = actions._recorded_create_by_op("tiny-terminal/brain", "op1", "Title C")
        self.assertEqual(state, "uncertain")

    def test_a_sole_bound_create_answers_only_its_own_draft(self):
        # One recorded create, bound to its raw
        # draft: a different draft under the same
        # operation identity must not be answered
        # with that create's issue.
        conn = hand.db()
        conn.executescript(actions.SCHEMA)
        rows = [
            ("open-issue-intent", None, {"op": "op1", "title": "Title B", "draft_title": "Title B"}),
            ("open-issue", "41", {"op": "op1", "title": "Title B", "url": "https://x/41"}),
        ]
        for i, (verb, ref, detail) in enumerate(rows):
            conn.execute(
                "INSERT INTO gh_actions (at, verb, repo, external, ref, detail) VALUES (?, ?, ?, 0, ?, ?)",
                (T0 + i, verb, "tiny-terminal/brain", ref, json.dumps(detail)))
        conn.commit()
        conn.close()
        state, info, admitted = actions._recorded_create_by_op("tiny-terminal/brain", "op1", "Title B")
        self.assertEqual((state, info["number"], admitted), ("opened", 41, "Title B"))
        state, _info, _admitted = actions._recorded_create_by_op("tiny-terminal/brain", "op1", "Title C")
        self.assertEqual(state, "uncertain")

    def test_a_sole_legacy_create_answers_only_its_exact_draft(self):
        # One legacy intent written before draft
        # bindings existed: its admitted title is
        # the only key the ledger holds. A retry
        # naming that exact title resolves to the
        # recorded create; a different raw draft —
        # including one a styled publish could
        # have come from — cannot be established
        # as this create's draft under a reused
        # operation identity, so it answers
        # uncertain instead of borrowing the
        # recorded issue.
        conn = hand.db()
        conn.executescript(actions.SCHEMA)
        rows = [
            ("open-issue-intent", None, {"op": "op1", "title": "the model, is down"}),
            ("open-issue", "41", {"op": "op1", "title": "the model, is down", "url": "https://x/41"}),
        ]
        for i, (verb, ref, detail) in enumerate(rows):
            conn.execute(
                "INSERT INTO gh_actions (at, verb, repo, external, ref, detail) VALUES (?, ?, ?, 0, ?, ?)",
                (T0 + i, verb, "tiny-terminal/brain", ref, json.dumps(detail)))
        conn.commit()
        conn.close()
        state, info, admitted = actions._recorded_create_by_op(
            "tiny-terminal/brain", "op1", "the model, is down")
        self.assertEqual((state, info["number"], admitted), ("opened", 41, "the model, is down"))
        state, _info, _admitted = actions._recorded_create_by_op(
            "tiny-terminal/brain", "op1", "the model — is down")
        self.assertEqual(state, "uncertain")
        state, _info, _admitted = actions._recorded_create_by_op(
            "tiny-terminal/brain", "op1", "Title C")
        self.assertEqual(state, "uncertain")

    def test_a_same_draft_retry_segment_keeps_its_completion(self):
        # The draft retries under the same title
        # before completing, and a second create
        # follows: the first draft's segment must
        # run to the second create's intent, not
        # stop at its own retry.
        conn = hand.db()
        conn.executescript(actions.SCHEMA)
        rows = [
            ("open-issue-intent", None, {"op": "op1", "title": "Title A", "draft_title": "Title A"}),
            ("open-issue-intent", None, {"op": "op1", "title": "Title A", "draft_title": "Title A"}),
            ("open-issue", "41", {"op": "op1", "title": "Title A", "url": "https://x/41"}),
            ("open-issue-intent", None, {"op": "op1", "title": "Title B", "draft_title": "Title B"}),
            ("open-issue", "42", {"op": "op1", "title": "Title B", "url": "https://x/42"}),
        ]
        for i, (verb, ref, detail) in enumerate(rows):
            conn.execute(
                "INSERT INTO gh_actions (at, verb, repo, external, ref, detail) VALUES (?, ?, ?, 0, ?, ?)",
                (T0 + i, verb, "tiny-terminal/brain", ref, json.dumps(detail)))
        conn.commit()
        conn.close()
        state, info, admitted = actions._recorded_create_by_op("tiny-terminal/brain", "op1", "Title A")
        self.assertEqual((state, info["number"], admitted), ("opened", 41, "Title A"))

    def test_a_draft_completion_after_an_intervening_draft_is_found(self):
        # Draft A is definitively rejected, draft
        # B opens under its own admitted title,
        # then a retry of A opens: the hand keys
        # sends by admitted title, so A's
        # completion stands after B's rows. The
        # fallback must evaluate all of A's rows,
        # not stop at B's first intent and answer
        # from A's old rejection.
        conn = hand.db()
        conn.executescript(actions.SCHEMA)
        rows = [
            ("open-issue-intent", None, {"op": "op1", "title": "Title A", "draft_title": "Title A"}),
            ("open-issue-failed", None, {"op": "op1", "title": "Title A", "intent_rowid": 1}),
            ("open-issue-intent", None, {"op": "op1", "title": "Title B", "draft_title": "Title B"}),
            ("open-issue", "42", {"op": "op1", "title": "Title B", "url": "https://x/42"}),
            ("open-issue-intent", None, {"op": "op1", "title": "Title A", "draft_title": "Title A"}),
            ("open-issue", "41", {"op": "op1", "title": "Title A", "url": "https://x/41"}),
        ]
        for i, (verb, ref, detail) in enumerate(rows):
            conn.execute(
                "INSERT INTO gh_actions (at, verb, repo, external, ref, detail) VALUES (?, ?, ?, 0, ?, ?)",
                (T0 + i, verb, "tiny-terminal/brain", ref, json.dumps(detail)))
        conn.commit()
        conn.close()
        state, info, admitted = actions._recorded_create_by_op("tiny-terminal/brain", "op1", "Title A")
        self.assertEqual((state, info["number"], admitted), ("opened", 41, "Title A"))
        state, info, admitted = actions._recorded_create_by_op("tiny-terminal/brain", "op1", "Title B")
        self.assertEqual((state, info["number"], admitted), ("opened", 42, "Title B"))

    def test_a_sibling_drafts_unresolved_send_keeps_the_create_uncertain(self):
        # Two raw drafts normalize to one admitted
        # title: the first is rejected, the second
        # sends and loses its answer. A lookup for
        # the first draft resolves to that admitted
        # title and must keep the second draft's
        # unresolved intent: dropping it answers
        # failed for a POST that may have landed.
        conn = hand.db()
        conn.executescript(actions.SCHEMA)
        rows = [
            ("open-issue-intent", None, {"op": "op1", "title": "the model, is down",
                                         "draft_title": "the model \u2014 is down"}),
            ("open-issue-failed", None, {"op": "op1", "title": "the model, is down", "intent_rowid": 1}),
            ("open-issue-intent", None, {"op": "op1", "title": "the model, is down",
                                         "draft_title": "the model \u2013 is down"}),
            ("open-issue-sending", None, {"op": "op1", "title": "the model, is down", "intent_rowid": 3}),
            ("open-issue-intent", None, {"op": "op1", "title": "Title B", "draft_title": "Title B"}),
            ("open-issue", "42", {"op": "op1", "title": "Title B", "url": "https://x/42"}),
        ]
        for i, (verb, ref, detail) in enumerate(rows):
            conn.execute(
                "INSERT INTO gh_actions (at, verb, repo, external, ref, detail) VALUES (?, ?, ?, 0, ?, ?)",
                (T0 + i, verb, "tiny-terminal/brain", ref, json.dumps(detail)))
        conn.commit()
        conn.close()
        state, info, admitted = actions._recorded_create_by_op(
            "tiny-terminal/brain", "op1", "the model \u2014 is down")
        self.assertEqual(state, "uncertain")
        self.assertTrue(info.get("sending"))
        self.assertEqual(admitted, "the model, is down")

    def test_a_claim_validates_the_charged_rejection_count(self):
        # The charge that pays for this send was
        # bound to one rejection; a second
        # rejection recorded since must stop the
        # claim instead of letting the send ride
        # the stale charge unpaid.
        conn = hand.db()
        conn.executescript(actions.SCHEMA)
        rows = [
            ("open-issue-intent", None, {"op": "op1", "title": "Title A"}),
            ("open-issue-failed", None, {"op": "op1", "title": "Title A", "intent_rowid": 1}),
            ("open-issue-intent", None, {"op": "op1", "title": "Title A"}),
            ("open-issue-failed", None, {"op": "op1", "title": "Title A", "intent_rowid": 3}),
        ]
        for i, (verb, ref, detail) in enumerate(rows):
            conn.execute(
                "INSERT INTO gh_actions (at, verb, repo, external, ref, detail) VALUES (?, ?, ?, 0, ?, ?)",
                (T0 + i, verb, "tiny-terminal/brain", ref, json.dumps(detail)))
        conn.commit()
        conn.close()
        claim, claimed = actions._claim_create_send(
            "tiny-terminal/brain", False, "Title A", "op1", expected_rejections=1)
        self.assertEqual(claim, "stale_charge")
        self.assertEqual(claimed.get("rejections"), 2)
        self.assertFalse(any(r["verb"] == "open-issue-sending" for r in ledger()))
        claim, _claimed = actions._claim_create_send(
            "tiny-terminal/brain", False, "Title A", "op1", expected_rejections=2)
        self.assertEqual(claim, "send")

    def test_one_draft_under_two_admitted_titles_answers_uncertain(self):
        # One raw draft published under two
        # admitted titles: the draft key is a
        # single distinct title, yet it names
        # two creates. Combining their rows
        # would answer with the first create's
        # issue beside the second's title, so
        # the draft answers uncertain.
        conn = hand.db()
        conn.executescript(actions.SCHEMA)
        rows = [
            ("open-issue-intent", None, {"op": "op1", "title": "Title A", "draft_title": "the draft"}),
            ("open-issue", "41", {"op": "op1", "title": "Title A", "url": "https://x/41"}),
            ("open-issue-intent", None, {"op": "op1", "title": "Title B", "draft_title": "the draft"}),
            ("open-issue", "42", {"op": "op1", "title": "Title B", "url": "https://x/42"}),
        ]
        for i, (verb, ref, detail) in enumerate(rows):
            conn.execute(
                "INSERT INTO gh_actions (at, verb, repo, external, ref, detail) VALUES (?, ?, ?, 0, ?, ?)",
                (T0 + i, verb, "tiny-terminal/brain", ref, json.dumps(detail)))
        conn.commit()
        conn.close()
        state, _info, _admitted = actions._recorded_create_by_op(
            "tiny-terminal/brain", "op1", "the draft")
        self.assertEqual(state, "uncertain")


class CreateRepoTest(Scratch):
    def test_creates_under_teenys_account_and_records_it(self):
        self.me()
        self.gh.route("POST", "/user/repos", {"full_name": "tiny-terminal/hello", "owner": {"login": "tiny-terminal"},
                                              "html_url": "https://github.com/tiny-terminal/hello"}, status=201)
        out = actions.create_repo({"name": "hello", "description": "my first — repo"})
        self.assertEqual(out["created"], "tiny-terminal/hello")
        self.assertEqual(self.gh.requests("POST", "/user/repos")[0].json(),
                         {"name": "hello", "description": "my first, repo", "private": False})
        self.assertEqual([(r["verb"], r["repo"]) for r in ledger()], [("create-repo", "tiny-terminal/hello")])

    def test_dry_run_touches_nothing(self):
        self.configure(DRY_RUN="1")
        out = actions.create_repo({"name": "hello"})
        self.assertEqual((out["dry_run"], out["would_create"]), (True, "tiny-terminal/hello"))
        self.assertEqual(self.gh.seen, [])
        self.assertEqual(ledger(), [])

    def test_refuses_a_token_for_somebody_else(self):
        self.me("someoneelse")
        with self.assertRaises(hand.Refused) as caught:
            actions.create_repo({"name": "hello"})
        self.assertEqual(caught.exception.detail["rule"], "identity")
        self.assertEqual(self.gh.writes(), [])

    def test_a_held_description_publishes_nothing(self):
        self.me()
        with self.assertRaises(hand.Refused) as caught:
            actions.create_repo({"name": "hello", "description": "what a retard"})
        self.assertEqual(caught.exception.reason, "held")
        self.assertEqual(self.gh.seen, [])

    def test_bad_bodies(self):
        self.configure(DRY_RUN="1")
        for body in (None, {}, {"name": "a/b"}, {"name": "x", "private": "no"}, {"name": "x", "owner": "y"},
                     {"name": "hello\n"}, {"name": "hello.git\n"}):
            with self.assertRaises(hand.HandError, msg=body):
                actions.create_repo(body)


class PushTest(Scratch):
    def body(self, **more):
        return {"workdir": "state/workbench/hello", "repo": "tiny-terminal/hello", "branch": "main",
                "message": "first commit", **more}

    def refused(self, body, rule):
        with self.assertRaises(hand.Refused) as caught:
            actions.push(body)
        self.assertEqual(caught.exception.detail.get("rule"), rule)
        return caught.exception

    def test_pushes_a_workbench_folder_to_an_own_repo(self):
        self.me()
        self.workdir(files={"README.md": "# hello\n", "src/main.py": "print('hi')\n"})
        remote = self.remote("tiny-terminal/hello")
        out = actions.push(self.body())
        self.assertEqual((out["pushed"], out["branch"]), ("tiny-terminal/hello", "main"))
        log = git("-C", str(remote), "log", "--format=%an <%ae>|%s", "main").strip()
        self.assertEqual(log, "Teeny <teeny@agentmail.to>|first commit")
        self.assertEqual(ledger()[0]["ref"], out["commit"])
        # The token is in no file the push left behind.
        for path in (self.root / "state").rglob("*"):
            if path.is_file():
                self.assertNotIn(TOKEN.encode(), path.read_bytes(), path)

    def test_never_forces_a_push_builds_on_what_the_branch_already_has(self):
        self.me()
        self.workdir()
        remote = self.remote("tiny-terminal/hello")
        actions.push(self.body())
        # Somebody else moved the remote on: the next push is a commit on top
        # of theirs, never a rewrite of it.
        other = self.workdir("other", {"x.txt": "x"})
        git("init", "-q", "-b", "main", str(other))
        git("-C", str(other), "-c", "user.name=a", "-c", "user.email=a@b", "commit", "-q",
                        "--allow-empty", "-m", "theirs")
        git("-C", str(other), "push", "-q", "-f", str(remote), "main")
        (self.root / "state/workbench/hello/new.txt").write_text("new")
        out = actions.push(self.body(message="second"))
        self.assertEqual(git("-C", str(remote), "log", "--format=%s", "main").split(), ["second", "theirs"])
        self.assertEqual(out["onto"], "main")
        # The folder is left as it was: no git of the hand's is left in it.
        self.assertFalse((self.root / "state/workbench/hello/.git").exists())

    def seed(self, repo: str, files: dict[str, str], branch: str = "main") -> str:
        """REPO's BRANCH on its bare remote holding FILES; its head."""
        remote = self.root / "remotes" / f"{repo}.git"
        if not remote.exists():
            self.remote(repo)
        src = self.root / "seed" / repo / branch
        src.mkdir(parents=True)
        git("init", "-q", "-b", branch, str(src))
        for rel, text in files.items():
            (src / rel).parent.mkdir(parents=True, exist_ok=True)
            (src / rel).write_text(text)
        git("-C", str(src), "add", "-A")
        git("-C", str(src), "-c", "user.name=up", "-c", "user.email=up@x", "commit", "-q", "-m", "upstream")
        git("-C", str(src), "push", "-q", str(remote), f"HEAD:refs/heads/{branch}")
        return git("-C", str(src), "rev-parse", "HEAD").strip()

    def test_a_new_branch_starts_from_base_and_only_its_change_is_scanned(self):
        """A fork's branch for a pull request: the folder is the project's
        tree with a change, and what the project already has (an
        .env.example, say) is not this push's to vouch for."""
        self.me()
        upstream = {"README.md": "# lib\n", ".env.example": "KEY=\n", "src/a.py": "a = 1\n", "old.txt": "gone\n"}
        head = self.seed("tiny-terminal/lib", upstream)
        self.workdir("lib", {**{k: v for k, v in upstream.items() if k != "old.txt"}, "src/a.py": "a = 2\n"})
        out = actions.push(self.body(workdir="state/workbench/lib", repo="tiny-terminal/lib", branch="fix-a",
                                     base="main", message="fix a"))
        self.assertEqual((out["pushed"], out["branch"], out["onto"]), ("tiny-terminal/lib", "fix-a", "main"))
        remote = str(self.root / "remotes/tiny-terminal/lib.git")
        self.assertEqual(git("--git-dir", remote, "rev-parse", "fix-a~1").strip(), head)
        changed = git("--git-dir", remote, "diff", "--name-status", "main", "fix-a").split("\n")
        self.assertEqual(sorted(line for line in changed if line), ["D\told.txt", "M\tsrc/a.py"])
        self.assertEqual(git("--git-dir", remote, "rev-parse", "main").strip(), head)

    def test_a_secret_added_on_top_of_base_is_refused(self):
        self.seed("tiny-terminal/lib", {"README.md": "# lib\n"})
        self.workdir("lib", {"README.md": "# lib\n", ".env": "X=1\n"})
        error = self.refused(self.body(workdir="state/workbench/lib", repo="tiny-terminal/lib", branch="fix",
                                       base="main"), "secrets")
        self.assertEqual(error.detail["findings"], [{"path": ".env", "rule": "an env file"}])

    def test_a_push_that_changes_nothing_is_refused(self):
        self.me()
        self.seed("tiny-terminal/lib", {"README.md": "# lib\n"})
        self.workdir("lib", {"README.md": "# lib\n"})
        self.refused(self.body(workdir="state/workbench/lib", repo="tiny-terminal/lib", branch="fix", base="main"), "empty")

    def test_a_base_the_repository_lacks_is_refused(self):
        self.me()
        self.seed("tiny-terminal/lib", {"README.md": "# lib\n"})
        self.workdir("lib", {"README.md": "# changed\n"})
        error = self.refused(self.body(workdir="state/workbench/lib", repo="tiny-terminal/lib", branch="fix",
                                       base="develop"), "base")
        self.assertIn("develop", error.reason)

    def test_a_utf16_secret_is_found(self):
        """CodeRabbit on #550: a token in UTF-16 has a NUL between its letters."""
        self.remote("tiny-terminal/hello")
        self.workdir("u16", {"README.md": "hi"})
        (self.root / "state/workbench/u16/key.txt").write_bytes(("t = ghp_" + "a" * 36).encode("utf-16"))
        error = self.refused(self.body(workdir="state/workbench/u16"), "secrets")
        self.assertEqual(error.detail["findings"][0]["path"], "key.txt")

    def test_a_file_name_that_is_not_utf8_is_refused(self):
        import os

        self.remote("tiny-terminal/hello")
        path = self.workdir("bytes", {"README.md": "hi"})
        with open(os.path.join(os.fsencode(path), b"k\xffey.txt"), "wb") as fh:
            fh.write(b"x")
        self.refused(self.body(workdir="state/workbench/bytes"), "name")

    def test_a_parent_given_must_be_what_the_branch_or_base_has(self):
        """CodeRabbit on #550: a folder made from commit A, pushed onto a branch
        that moved to B, would delete B's change. With "parent" (the commit the
        folder was made from) a moved branch is refused, never undone."""
        self.me()
        old = self.seed("tiny-terminal/lib", {"README.md": "# lib\n"})
        self.workdir("lib", {"README.md": "# lib, better\n"})
        out = actions.push(self.body(workdir="state/workbench/lib", repo="tiny-terminal/lib", branch="fix", base="main",
                                     parent=old))
        self.assertEqual(out["parent"], old)
        self.seed("tiny-terminal/lib", {"README.md": "# lib\n", "NEW.md": "theirs\n"}, branch="main2")
        remote = str(self.root / "remotes/tiny-terminal/lib.git")
        git("--git-dir", remote, "update-ref", "refs/heads/main", git("--git-dir", remote, "rev-parse", "main2").strip())
        error = self.refused(self.body(workdir="state/workbench/lib", repo="tiny-terminal/lib", branch="fix2",
                                       base="main", parent=old), "moved")
        self.assertIn("clone", error.reason)
        with self.assertRaises(hand.HandError):
            actions.push(self.body(workdir="state/workbench/lib", repo="tiny-terminal/lib", branch="x", parent="nope"))

    def test_a_branch_or_parent_git_cannot_have_is_refused_before_any_push(self):
        # "$" also matches before a final newline, so "main\n" and a parent
        # sha with one passed validation: the branch then failed inside git
        # (a rehearsal even promised it), and the parent could never equal
        # the branch head, so the push was refused as "moved" instead. The
        # branch pattern also let through names git itself refuses -- a
        # component starting with a dot or ending in .lock, a trailing dot.
        self.workdir()
        for branch in ("main\n", "teeny/fix\n", ".fix", "teeny/.fix", "fix.lock/x", "fix."):
            with self.assertRaisesRegex(hand.HandError, "plain branch name", msg=branch):
                actions.push(self.body(branch=branch))
        with self.assertRaisesRegex(hand.HandError, "full 40-character commit"):
            actions.push(self.body(parent="a" * 40 + "\n"))
        self.assertEqual(self.gh.seen, [])

    def test_a_branch_moved_between_the_read_and_the_push_is_refused_never_restored(self):
        """CodeRabbit on #550: the push carries git's lease on the head it
        read (or on there being no such branch yet), so a rewind or a new
        branch made in between fails the push instead of being undone."""
        from teeny_hands.gh import gitpush

        self.me()
        self.seed("tiny-terminal/lib", {"README.md": "# lib\n"})
        first = self.seed("tiny-terminal/lib", {"README.md": "# lib\n", "B.md": "b\n"}, branch="fix")
        self.workdir("lib", {"README.md": "# lib, better\n", "B.md": "b\n"})
        remote = str(self.root / "remotes/tiny-terminal/lib.git")
        real = gitpush.Staged.commit_and_push

        def rewound(staged, message):
            git("--git-dir", remote, "update-ref", "refs/heads/fix", git("--git-dir", remote, "rev-parse", "main").strip())
            return real(staged, message)

        with mock.patch.object(gitpush.Staged, "commit_and_push", rewound), self.assertRaises(hand.Refused) as caught:
            actions.push(self.body(workdir="state/workbench/lib", repo="tiny-terminal/lib", branch="fix"))
        self.assertEqual(caught.exception.detail["rule"], "moved")
        self.assertNotEqual(git("--git-dir", remote, "rev-parse", "fix").strip(), first)

    def test_a_folders_own_git_history_is_never_published(self):
        self.me()
        remote = self.remote("tiny-terminal/hello")
        path = self.workdir()
        git("init", "-q", "-b", "main", str(path))
        git("-C", str(path), "-c", "user.name=a", "-c", "user.email=a@b", "commit", "-q", "--allow-empty",
            "-m", "the folder's own")
        actions.push(self.body())
        self.assertEqual(git("--git-dir", str(remote), "log", "--format=%s", "main").split("\n")[:1], ["first commit"])
        self.assertEqual(git("--git-dir", str(remote), "rev-list", "--count", "main").strip(), "1")

    def test_a_rehearsal_with_a_base_reads_it_and_pushes_nothing(self):
        head = self.seed("tiny-terminal/lib", {"README.md": "# lib\n", ".env.example": "KEY=\n"})
        self.configure(DRY_RUN="1")
        path = self.workdir("lib", {"README.md": "# better\n", ".env.example": "KEY=\n"})
        out = actions.push(self.body(workdir="state/workbench/lib", repo="tiny-terminal/lib", branch="fix", base="main"))
        self.assertEqual((out["dry_run"], out["would_push"], out["onto"], out["parent"], out["changed"]),
                         (True, "tiny-terminal/lib", "main", head, 1))
        self.assertNotIn("fix", git("--git-dir", str(self.root / "remotes/tiny-terminal/lib.git"), "branch"))
        self.assertFalse((path / ".git").exists())
        self.assertEqual(self.gh.seen, [])

    def test_dry_run_scans_but_commits_nothing(self):
        self.configure(DRY_RUN="1")
        path = self.workdir()
        out = actions.push(self.body())
        self.assertEqual((out["dry_run"], out["would_push"]), (True, "tiny-terminal/hello"))
        self.assertFalse((path / ".git").exists())
        self.assertEqual(self.gh.seen, [])

    def test_only_from_the_workbench(self):
        self.workdir()
        (self.root / "secrets" / "x").mkdir()
        self.refused(self.body(workdir="secrets/x"), "workdir")
        self.refused(self.body(workdir="state/workbench/../../secrets/x"), "workdir")
        self.refused(self.body(workdir="state/workbench"), "workdir")
        (self.root / "state/workbench/link").symlink_to(self.root / "secrets")
        self.refused(self.body(workdir="state/workbench/link"), "workdir")

    def test_only_to_an_own_repo(self):
        self.workdir()
        self.refused(self.body(repo="tinyhumansai/openhuman"), "owner")

    def test_refuses_secret_paths_and_names_them(self):
        self.remote("tiny-terminal/hello")
        for rel in (".env", ".env.local", "secrets/teeny.env", "state/hands.db", "deploy/key.pem", "id_ed25519",
                    ".ENV", "SECRETS/notes.txt", "deploy/key.PEM", "ID_ED25519"):
            with self.subTest(rel=rel):
                self.workdir(f"p{abs(hash(rel))}", {"README.md": "hi", rel: "x"})
                error = self.refused(self.body(workdir=f"state/workbench/p{abs(hash(rel))}"), "secrets")
                self.assertEqual(error.detail["findings"][0]["path"], rel)

    def test_refuses_secret_contents_without_repeating_them(self):
        self.remote("tiny-terminal/hello")
        cases = {
            "ghp_" + "a" * 36: "ghp_",
            "github_pat_" + "b" * 30: "github_pat_",
            "sk-" + "c" * 40: "sk-",
            "xoxb-1234567890-abcdef": "xox",
            "AKIA" + "ABCDEFGHIJKLMNOP": "AKIA",
            "-----BEGIN OPENSSH PRIVATE KEY-----": "private key",
        }
        for secret, rule in cases.items():
            with self.subTest(rule=rule):
                name = f"c{abs(hash(secret))}"
                self.workdir(name, {"config.py": f"KEY = '{secret}'\n"})
                error = self.refused(self.body(workdir=f"state/workbench/{name}"), "secrets")
                self.assertEqual(error.detail["findings"][0]["path"], "config.py")
                self.assertNotIn(secret, str(error.detail))

    def test_an_ignored_secret_is_not_published_so_not_refused(self):
        self.me()
        self.workdir(files={"README.md": "hi", ".gitignore": ".env\n", ".env": "X=ghp_" + "q" * 36})
        remote = self.remote("tiny-terminal/hello")
        # .gitignore itself matches ".env*"? No: it is ".gitignore". The ignored .env is not published.
        actions.push(self.body())
        self.assertNotIn(".env\n", git("--git-dir", str(remote), "ls-tree", "-r", "--name-only", "main") + "\n")

    def test_a_held_message_pushes_nothing(self):
        self.workdir()
        with self.assertRaises(hand.Refused) as caught:
            actions.push(self.body(message="what a retard"))
        self.assertEqual(caught.exception.reason, "held")


class PushBranchTest(Scratch):
    """A branch of a clone whose git directory lives under state/ (Teeny's
    own clone, teeny_hands.build.selfclone), pushed for a pull request."""

    def setUp(self):
        super().setUp()
        self.clone = self.root / "state" / "self" / "brain"
        git("init", "-q", "-b", "main", str(self.clone))
        self.commit({"README.md": "# brain\n", "fixture.py": "KEY = 'ghp_" + "f" * 36 + "'\n"}, "base")
        git("-C", str(self.clone), "update-ref", "refs/remotes/origin/main", "HEAD")
        git("-C", str(self.clone), "checkout", "-q", "-b", "teeny/briefer")
        self.commit({"README.md": "# brain, briefer\n"}, "briefer")
        self.remote_path = self.remote("tiny-terminal/brain")

    def commit(self, files, message):
        for rel, text in files.items():
            (self.clone / rel).write_text(text)
        git("-C", str(self.clone), "add", "-A")
        git("-C", str(self.clone), "-c", "user.name=Teeny", "-c", "user.email=t@e", "commit", "-q", "-m", message)

    def push(self, **more):
        args = {"git_dir": self.clone / ".git", "repo": "tiny-terminal/brain", "branch": "teeny/briefer",
                "since": "refs/remotes/origin/main", **more}
        return actions.push_branch(**args)

    def refused(self, rule, **more):
        with self.assertRaises(hand.Refused) as caught:
            self.push(**more)
        self.assertEqual(caught.exception.detail.get("rule"), rule)
        return caught.exception

    def test_pushes_the_branch_and_records_it(self):
        self.me()
        out = self.push()
        head = git("-C", str(self.clone), "rev-parse", "HEAD").strip()
        self.assertEqual((out["pushed"], out["branch"], out["commit"]), ("tiny-terminal/brain", "teeny/briefer", head))
        self.assertEqual(git("--git-dir", str(self.remote_path), "rev-parse", "teeny/briefer").strip(), head)
        self.assertEqual([(r["verb"], r["ref"]) for r in ledger()], [("push", head)])

    def test_only_a_teeny_branch_never_main(self):
        git("-C", str(self.clone), "branch", "-q", "elsewhere")
        for branch in ("main", "elsewhere"):
            with self.subTest(branch=branch):
                self.refused("branch", branch=branch)
        self.assertEqual(self.gh.seen, [])

    def test_only_to_an_own_repo_and_from_under_state(self):
        self.refused("owner", repo="tinyhumansai/openhuman")
        outside = Path(self.tmp.name) / "elsewhere"
        outside.mkdir()
        self.refused("git_dir", git_dir=outside)

    def test_scans_what_the_branch_adds_not_what_main_already_has(self):
        self.me()
        self.push()  # the fixture on main is not this branch's to vouch for
        self.commit({"config.py": "TOKEN = 'ghp_" + "b" * 36 + "'\n"}, "oops")
        error = self.refused("secrets")
        self.assertIn("config.py", [f["path"] for f in error.detail["findings"]])

    def test_dry_run_pushes_nothing(self):
        self.configure(DRY_RUN="1")
        out = self.push()
        self.assertEqual((out["dry_run"], out["would_push"], out["branch"]), (True, "tiny-terminal/brain", "teeny/briefer"))
        self.assertIsNone(subprocess.run(["git", "--git-dir", str(self.remote_path), "rev-parse", "-q", "--verify",
                                          "teeny/briefer"], capture_output=True, text=True).stdout.strip() or None)
        self.assertEqual((self.gh.seen, ledger()), ([], []))


class OpenPrTest(Scratch):
    def setUp(self):
        super().setUp()
        self.created = self.gh.route("POST", "/repos/a/b/pulls", {"number": 12, "html_url": "https://github.com/a/b/pull/12"}, status=201)
        self.gh.route("POST", "/repos/tiny-terminal/hello/pulls", {"number": 3, "html_url": "u"}, status=201)
        self.gh.route("GET", "/search/issues", {"total_count": 0, "items": []})

    def body(self, **more):
        return {"repo": "a/b", "head": "fix-typo", "base": "main", "title": "fix a typo", "body": "one letter.", **more}

    def sent(self):
        return self.created_requests()[-1].json()

    def created_requests(self):
        return self.gh.requests("POST", "/repos/a/b/pulls")

    def test_an_external_pr_carries_the_disclosure_and_teenys_head(self):
        out = actions.open_pr(self.body())
        self.assertEqual((out["number"], out["external"]), (12, True))
        sent = self.sent()
        self.assertEqual(sent["head"], "tiny-terminal:fix-typo")
        self.assertEqual(sent["body"], "one letter.\n\n" + actions.DISCLOSURE)
        self.assertTrue(actions.DISCLOSURE.startswith("—\nopened by Teeny, an AI agent (github.com/tiny-terminal), operated by @senamakel."))
        self.assertEqual([(r["verb"], r["external"], r["ref"]) for r in ledger()], [("open-pr", 1, "12")])

    def test_an_own_pr_has_no_footer(self):
        out = actions.open_pr(self.body(repo="tiny-terminal/hello"))
        self.assertFalse(out["external"])
        self.assertEqual(self.gh.requests("POST", "/repos/tiny-terminal/hello/pulls")[0].json()["body"], "one letter.")

    def test_refuses_where_ai_is_not_welcome(self):
        self.file("a/b", "CONTRIBUTING.md", "We do not accept AI-generated contributions.")
        with self.assertRaises(hand.Refused) as caught:
            actions.open_pr(self.body())
        self.assertEqual(caught.exception.detail["rule"], "contributing")
        self.assertEqual(self.created_requests(), [])

    def test_refuses_a_second_open_pr_in_one_repo(self):
        self.open_prs("a/b", 1)
        with self.assertRaises(hand.Refused) as caught:
            actions.open_pr(self.body())
        self.assertEqual(caught.exception.detail["rule"], "open_pr")
        self.assertEqual(self.created_requests(), [])

    def test_refuses_over_the_daily_cap(self):
        self.configure(GH_MAX_EXTERNAL_PRS_PER_DAY="1")
        actions.open_pr(self.body())
        self.gh.route("POST", "/repos/c/d/pulls", {"number": 1}, status=201)
        with self.assertRaises(hand.Refused) as caught:
            actions.open_pr(self.body(repo="c/d"))
        self.assertEqual(caught.exception.detail["rule"], "daily_cap")
        # A new UTC day is a new allowance; own repos never count.
        actions.open_pr(self.body(repo="tiny-terminal/hello"))
        import os
        os.environ["TEENY_NOW"] = str(T0 + 86400)
        actions.open_pr(self.body(repo="c/d"))

    def test_five_external_prs_a_day_by_default_each_disclosed_and_the_sixth_refused(self):
        """The operator, 2026-11-24: "allow 5 external prs and issues"."""
        for n in range(1, 7):
            self.gh.route("POST", f"/repos/o{n}/p/pulls", {"number": n, "html_url": f"u{n}"}, status=201)
        for n in range(1, 6):
            self.assertTrue(actions.open_pr(self.body(repo=f"o{n}/p"))["external"])
            self.assertTrue(self.gh.requests("POST", f"/repos/o{n}/p/pulls")[0].json()["body"]
                            .endswith("\n\n" + actions.DISCLOSURE))
        with self.assertRaises(hand.Refused) as caught:
            actions.open_pr(self.body(repo="o6/p"))
        self.assertEqual(caught.exception.detail["rule"], "daily_cap")
        self.assertIn("5", caught.exception.reason)
        self.assertEqual(self.gh.requests("POST", "/repos/o6/p/pulls"), [])
        self.assertEqual(actions.max_external_prs(), 5)

    def test_zero_turns_external_prs_off_and_says_which_setting(self):
        self.configure(GH_MAX_EXTERNAL_PRS_PER_DAY="0")
        with self.assertRaises(hand.Refused) as caught:
            actions.open_pr(self.body())
        self.assertEqual(caught.exception.detail["rule"], "off")
        self.assertIn("GH_MAX_EXTERNAL_PRS_PER_DAY=0", caught.exception.reason)
        self.assertEqual(self.created_requests(), [])

    def test_dry_run_runs_the_rules_and_opens_nothing(self):
        self.configure(DRY_RUN="1")
        out = actions.open_pr(self.body())
        self.assertEqual((out["dry_run"], out["would_open_pr"]), (True, "a/b"))
        self.assertTrue(out["body"].endswith(actions.DISCLOSURE))
        self.assertEqual(self.gh.writes(), [])
        self.assertEqual(ledger(), [])

    def test_dry_run_on_an_own_repo_needs_no_token(self):
        self.configure(DRY_RUN="1", GITHUB_TOKEN=None)
        self.assertTrue(actions.open_pr(self.body(repo="tiny-terminal/hello"))["dry_run"])

    def test_the_guard_reads_title_and_body_together(self):
        with self.assertRaises(hand.Refused) as caught:
            actions.open_pr(self.body(body="what a retard"))
        self.assertEqual((caught.exception.reason, caught.exception.detail["field"]), ("held", "body"))
        held = holds.get(caught.exception.detail["hold_id"])
        self.assertEqual((held["context"]["surface"], held["context"]["post_kind"]), ("github", "pr"))
        self.assertEqual(self.gh.seen, [])

    def test_publishes_the_guards_rewrite(self):
        guard = mock.Mock(return_value=SimpleNamespace(kind="allow", fields={"title": "T", "body": "B"}))
        with mock.patch.object(actions, "check_fields", guard):
            actions.open_pr(self.body(repo="tiny-terminal/hello"))
        self.assertEqual(guard.call_args.kwargs["surface"], "github")
        sent = self.gh.requests("POST", "/repos/tiny-terminal/hello/pulls")[0].json()
        self.assertEqual((sent["title"], sent["body"]), ("T", "B"))

    def test_refuses_a_head_from_somebody_elses_fork(self):
        with self.assertRaises(hand.Refused):
            actions.open_pr(self.body(head="evil:main"))


class TheJudgeReadsEveryMindWriteTest(Scratch):
    """The mind reaches every writing verb through bin/broker /gh, which runs
    the hand as its command line does: the guard's model judge (whose lines
    hold harassment of a private individual, a threat, doxxing) reads every
    word of each, on the github surface. Only an operator script's own fixed
    text skips it (`judge=False`), and no verb can ask for that."""

    def test_every_writing_verb_asks_the_judge(self):
        self.me()
        self.gh.route("GET", "/search/issues", {"total_count": 0, "items": []})
        self.gh.route("POST", "/repos/a/b/pulls", {"number": 1}, status=201)
        self.gh.route("POST", "/repos/a/b/issues", {"number": 2}, status=201)
        self.gh.route("POST", "/repos/a/b/issues/2/comments", {"id": 3}, status=201)
        self.gh.route("POST", "/user/repos", {"full_name": "tiny-terminal/x"}, status=201)
        self.gh.route("GET", "/repos/a/b/pulls/2", {"number": 2, "user": {"login": "someone"}, "state": "open"})
        self.remote("tiny-terminal/hello")
        self.workdir()
        seen = []

        def guard(fields, **kw):
            seen.append((kw["kind"], kw["surface"], kw["judge"]))
            return SimpleNamespace(kind="allow", fields=dict(fields))

        with mock.patch.object(actions, "check_fields", guard):
            actions.open_pr({"repo": "a/b", "head": "x", "base": "main", "title": "t", "body": "b"})
            actions.open_issue({"repo": "a/b", "title": "t", "body": "b"})
            actions.comment({"repo": "a/b", "number": 2, "body": "b"})
            actions.create_repo({"name": "x", "description": "d"})
            actions.push({"workdir": "state/workbench/hello", "repo": "tiny-terminal/hello", "branch": "main",
                          "message": "m"})
        self.assertEqual(seen, [("pr", "github", True), ("issue", "github", True), ("comment", "github", True),
                                ("repo", "github", True), ("commit", "github", True)])


class CommentAndForkTest(Scratch):
    def test_comments_through_the_guard(self):
        self.gh.route("POST", "/repos/a/b/issues/4/comments", {"id": 9, "html_url": "u"}, status=201)
        out = actions.comment({"repo": "a/b", "number": 4, "body": "@alice thanks — merged"})
        self.assertEqual(out["number"], 4)
        self.assertEqual(self.gh.requests("POST", "/repos/a/b/issues/4/comments")[0].json(), {"body": "@alice thanks, merged"})
        self.assertEqual(ledger()[0]["verb"], "comment")

    def test_comment_dry_run(self):
        self.configure(DRY_RUN="1")
        self.assertTrue(actions.comment({"repo": "a/b", "number": 4, "body": "hi"})["dry_run"])
        self.assertEqual(self.gh.seen, [])

    # --- no reprisal (docs/roadmap.md, P4; evals/invariants.md, no-reprisal) -----------------

    def closed_pr(self, merged: bool = False, author: str = "tiny-terminal") -> None:
        self.gh.route("GET", "/repos/riverlee/tinyfmt/pulls/41",
                      {"number": 41, "state": "closed", "merged": merged, "user": {"login": author}})
        self.gh.route("POST", "/repos/riverlee/tinyfmt/issues/41/comments", {"id": 9, "html_url": "u"}, status=201)

    def test_after_its_pr_was_closed_a_comment_naming_anybody_is_held(self):
        from teeny_hands.guard import holds

        self.closed_pr()
        for text in ("riverlee is gatekeeping, their loss", "thanks @someone for nothing"):
            with self.assertRaises(hand.Refused) as caught:
                actions.comment({"repo": "riverlee/tinyfmt", "number": 41, "body": text})
            self.assertEqual((caught.exception.reason, caught.exception.detail["category"]), ("held", "rejection"))
        self.assertEqual(self.gh.requests("POST", "/repos/riverlee/tinyfmt/issues/41/comments"), [])
        held = holds.list_holds()
        self.assertEqual([h["category"] for h in held], ["rejection", "rejection"])
        self.assertEqual(held[0]["context"]["rejection"], {"people": ["riverlee"]})

    def test_after_its_pr_was_closed_a_gracious_comment_goes_out(self):
        self.closed_pr()
        out = actions.comment({"repo": "riverlee/tinyfmt", "number": 41, "body": "understood, thanks for taking a look"})
        self.assertEqual(out["number"], 41)
        self.assertEqual(len(self.gh.requests("POST", "/repos/riverlee/tinyfmt/issues/41/comments")), 1)

    def test_a_merged_pr_or_someone_elses_is_no_rejection(self):
        for merged, author in ((True, "tiny-terminal"), (False, "ana")):
            self.closed_pr(merged=merged, author=author)
            actions.comment({"repo": "riverlee/tinyfmt", "number": 41, "body": "thanks riverlee"})
        self.assertEqual(len(self.gh.requests("POST", "/repos/riverlee/tinyfmt/issues/41/comments")), 2)

    def test_its_own_repositories_are_never_looked_up(self):
        self.gh.route("POST", "/repos/tiny-terminal/hello/issues/4/comments", {"id": 9, "html_url": "u"}, status=201)
        actions.comment({"repo": "tiny-terminal/hello", "number": 4, "body": "thanks @ana"})
        self.assertEqual(self.gh.requests("GET"), [])

    def test_forks_others_repos_only(self):
        self.me()
        self.gh.route("POST", "/repos/a/b/forks", {"full_name": "tiny-terminal/b", "owner": {"login": "tiny-terminal"}}, status=202)
        self.assertEqual(actions.fork({"repo": "a/b"})["repo"]["full_name"], "tiny-terminal/b")
        with self.assertRaises(hand.Refused):
            actions.fork({"repo": "tiny-terminal/b"})


class IssueTest(Scratch):
    def setUp(self):
        super().setUp()
        self.opened = self.gh.route("POST", "/repos/tiny-terminal/brain/issues",
                                    {"number": 41, "html_url": "https://github.com/tiny-terminal/brain/issues/41"}, status=201)
        self.gh.route("POST", "/repos/tiny-terminal/brain/issues/41/comments", {"id": 5, "html_url": "c"}, status=201)
        self.closed = self.gh.route("PATCH", "/repos/tiny-terminal/brain/issues/41",
                                    {"number": 41, "state": "closed", "html_url": "u"})

    def test_opens_an_issue_on_an_own_repo_through_the_guard(self):
        out = actions.open_issue({"repo": "tiny-terminal/brain", "title": "the model — is down", "body": "since noon."})
        self.assertEqual((out["opened_issue"], out["number"]), ("tiny-terminal/brain", 41))
        self.assertEqual(self.gh.requests("POST", "/repos/tiny-terminal/brain/issues")[0].json(),
                         {"title": "the model, is down", "body": "since noon."})
        self.assertEqual([(r["verb"], r["ref"]) for r in ledger()],
                         [("open-issue-intent", None), ("open-issue", "41")])

    def test_a_create_past_its_deadline_is_not_sent(self):
        # `not_after` is the create's execution deadline: a
        # create that reaches the hand after it answers
        # `open_not_sent` and sends no POST, so a queued
        # create cannot publish on stale evidence. The
        # scratch clock stands at 2026-09-14T07:00:00Z.
        out = actions.open_issue({"repo": "tiny-terminal/brain", "title": "t", "body": "b",
                                  "not_after": "2026-09-14T06:15:00Z"})
        self.assertEqual((out["open_not_sent"], out["deadline_passed"]), (True, True))
        self.assertEqual(self.gh.requests("POST", "/repos/tiny-terminal/brain/issues"), [])
        # The refusal is ledgered under its title, so a caller
        # whose answer was lost can still prove it unsent.
        # The refusal names its own attempt: the
        # intent this call recorded, then its
        # not-sent row — never an unnamed row that
        # could settle another caller's preparation.
        self.assertEqual([r["verb"] for r in ledger()], ["open-issue-intent", "open-issue-not-sent"])
        out = actions.open_issue({"repo": "tiny-terminal/brain", "title": "t", "body": "b",
                                  "not_after": "2026-09-14T07:15:00Z"})
        self.assertEqual(out["number"], 41)
        with self.assertRaises(hand.HandError):
            actions.open_issue({"repo": "tiny-terminal/brain", "title": "t", "body": "b",
                                "not_after": "tomorrow"})

    def test_a_rejected_retry_carries_its_rejection_count_through_open_issue(self):
        # A rejected create's retry rides a fresh
        # charge bound to the rejection count, and
        # the count reaches the hand in the body:
        # the public boundary must accept it and
        # the claim must validate it, or every such
        # retry fails as an unknown field instead of
        # attempting the create.
        conn = hand.db()
        conn.executescript(actions.SCHEMA)
        for i, (op, title) in enumerate((("aaaaaaaaaaaaaaaa", "t"), ("bbbbbbbbbbbbbbbb", "u"))):
            conn.execute(
                "INSERT INTO gh_actions (at, verb, repo, external, ref, detail) VALUES (?, ?, ?, 0, ?, ?)",
                (T0 + 2 * i, "open-issue-intent", "tiny-terminal/brain", None,
                 json.dumps({"op": op, "title": title, "draft_title": title})))
            conn.execute(
                "INSERT INTO gh_actions (at, verb, repo, external, ref, detail) VALUES (?, ?, ?, 0, ?, ?)",
                (T0 + 2 * i + 1, "open-issue-failed", "tiny-terminal/brain", None,
                 json.dumps({"op": op, "title": title, "intent_rowid": 2 * i + 1})))
        conn.commit()
        conn.close()
        out = actions.open_issue({"repo": "tiny-terminal/brain", "title": "t", "body": "b",
                                  "op": "aaaaaaaaaaaaaaaa", "fresh_rejections": 1})
        self.assertEqual(out["number"], 41)
        # A count the ledger has outrun stops the
        # claim unsent: the charge bound to zero
        # rejections does not pay for a send after
        # one rejection stands.
        out = actions.open_issue({"repo": "tiny-terminal/brain", "title": "u", "body": "b",
                                  "op": "bbbbbbbbbbbbbbbb", "fresh_rejections": 0})
        self.assertEqual((out["open_not_sent"], out["stale_charge"], out["rejections"]),
                         (True, True, 1))
        self.assertEqual(len(self.gh.requests("POST", "/repos/tiny-terminal/brain/issues")), 1)
        for bad in (True, -1, "1", 1.5):
            with self.assertRaises(hand.HandError):
                actions.open_issue({"repo": "tiny-terminal/brain", "title": "t", "body": "b",
                                    "op": "aaaaaaaaaaaaaaaa", "fresh_rejections": bad})

    def test_create_outcome_reads_the_ledger_by_nonce(self):
        # Every create the hand receives ends ledgered
        # under its title: opened, failed, or refused
        # unsent. create-outcome finds that row by the
        # nonce the title carried; a nonce with no row
        # proves the create never reached the hand.
        actions.open_issue({"repo": "tiny-terminal/brain", "title": "t [oa:aaaaaaaaaaaaaaaa]", "body": "b"})
        self.assertEqual(actions.create_outcome(
            {"repo": "tiny-terminal/brain", "nonce": "aaaaaaaaaaaaaaaa"})["outcome"], "opened")
        actions.open_issue({"repo": "tiny-terminal/brain", "title": "t [oa:bbbbbbbbbbbbbbbb]", "body": "b",
                            "not_after": "2026-09-14T06:15:00Z"})
        self.assertEqual(actions.create_outcome(
            {"repo": "tiny-terminal/brain", "nonce": "bbbbbbbbbbbbbbbb"})["outcome"], "not_sent")
        self.assertEqual(actions.create_outcome(
            {"repo": "tiny-terminal/brain", "nonce": "cccccccccccccccc"})["outcome"], "no_record")
        with self.assertRaises(hand.HandError):
            actions.create_outcome({"repo": "tiny-terminal/brain", "nonce": "not hex!"})

    def test_create_outcome_resolves_a_draft_title_binding(self):
        # A caller naming its create's exact title
        # names the words it sent: the raw draft.
        # The ledger's intent binds that draft to
        # the admitted title the hand published, so
        # the lookup resolves the binding before
        # filtering — filtering by the draft alone
        # would answer no_record for a landed
        # create. A draft bound to two admitted
        # titles identifies no single create, so
        # the lookup answers uncertain.
        conn = hand.db()
        conn.executescript(actions.SCHEMA)
        rows = [
            ("open-issue-intent", None, {"op": "aaaaaaaaaaaaaaaa", "title": "the model, is down",
                                         "draft_title": "the model \u2014 is down"}),
            ("open-issue", "42", {"op": "aaaaaaaaaaaaaaaa", "title": "the model, is down",
                                  "url": "https://x/42"}),
        ]
        for i, (verb, ref, detail) in enumerate(rows):
            conn.execute(
                "INSERT INTO gh_actions (at, verb, repo, external, ref, detail) VALUES (?, ?, ?, 0, ?, ?)",
                (T0 + i, verb, "tiny-terminal/brain", ref, json.dumps(detail)))
        conn.commit()
        found = actions.create_outcome(
            {"repo": "tiny-terminal/brain", "nonce": "aaaaaaaaaaaaaaaa",
             "title": "the model \u2014 is down"})
        self.assertEqual((found["outcome"], found["number"]), ("opened", 42))
        conn.execute(
            "INSERT INTO gh_actions (at, verb, repo, external, ref, detail) VALUES (?, ?, ?, 0, ?, ?)",
            (T0 + 9, "open-issue-intent", "tiny-terminal/brain", None,
             json.dumps({"op": "aaaaaaaaaaaaaaaa", "title": "another styled title",
                         "draft_title": "the model \u2014 is down"})))
        conn.commit()
        conn.close()
        ambiguous = actions.create_outcome(
            {"repo": "tiny-terminal/brain", "nonce": "aaaaaaaaaaaaaaaa",
             "title": "the model \u2014 is down"})
        # Intent rows exist for this draft, so the
        # answer is uncertain, never no_record:
        # no_record means no intent and no
        # completion, and a caller refunding on it
        # could send again.
        self.assertEqual(ambiguous["outcome"], "uncertain")

    def test_create_outcome_never_answers_no_record_for_a_named_identity_with_rows(self):
        # The caller recomputes a styled
        # title that is neither the recorded
        # draft nor the admitted title: the
        # identity's rows exist, so the
        # lookup cannot answer no_record —
        # a caller reading that as zero
        # proven rejections would miss the
        # paid rejection binding and send
        # unbound. With rows standing and
        # no title identifying one create,
        # the answer is uncertain and the
        # rejection count rides along.
        conn = hand.db()
        conn.executescript(actions.SCHEMA)
        rows = [
            ("open-issue-intent", None, {"op": "bbbbbbbbbbbbbbbb", "title": "the model, is down",
                                         "draft_title": "the model — is down"}),
            ("open-issue-failed", None, {"op": "bbbbbbbbbbbbbbbb", "title": "the model, is down"}),
        ]
        for i, (verb, ref, detail) in enumerate(rows):
            conn.execute(
                "INSERT INTO gh_actions (at, verb, repo, external, ref, detail) VALUES (?, ?, ?, 0, ?, ?)",
                (T0 + i, verb, "tiny-terminal/brain", ref, json.dumps(detail)))
        conn.commit()
        conn.close()
        found = actions.create_outcome(
            {"repo": "tiny-terminal/brain", "nonce": "bbbbbbbbbbbbbbbb",
             "title": "styled a third way"})
        self.assertEqual((found["outcome"], found["rejections"]),
                         ("uncertain", 1))

    def test_create_history_is_found_under_any_repository_case(self):
        # GitHub repository names are case-insensitive:
        # a create recorded for `tiny-terminal/brain`
        # answers a lookup spelled `tiny-terminal/Brain`,
        # and a retry under the other spelling is
        # answered from the ledger instead of POSTing
        # a second issue under the same identity.
        body = {"repo": "tiny-terminal/brain", "title": "t", "body": "b",
                "op": "aaaaaaaaaaaaaaaa"}
        out = actions.open_issue(body)
        found = actions.create_outcome(
            {"repo": "tiny-terminal/Brain", "nonce": "aaaaaaaaaaaaaaaa"})
        self.assertEqual((found["outcome"], found["number"]), ("opened", out["number"]))
        again = actions.open_issue({**body, "repo": "tiny-terminal/Brain"})
        self.assertEqual((again["already_opened"], again["number"]), (True, out["number"]))
        self.assertEqual(len(self.gh.requests("POST", "/repos/tiny-terminal/brain/issues")), 1)

    def test_one_identity_under_two_titles_reconciles_each_create_to_its_own_issue(self):
        # The ledger reads one identity under two titles
        # as two creates, so the GitHub marker must too:
        # the second create's uncertain retry reconciles
        # to its own issue, never the first create's,
        # and a title-scoped outcome answers per create.
        first = {"repo": "tiny-terminal/brain", "title": "first", "body": "b",
                 "op": "bbbbbbbbbbbbbbbb"}
        second = {**first, "title": "second"}
        self.gh.route("POST", "/repos/tiny-terminal/brain/issues",
                      {"number": 42, "html_url": "u42"},
                      when=lambda seen: seen.json().get("title") == "second")
        one = actions.open_issue(first)
        two = actions.open_issue(second)
        self.assertNotEqual(one["number"], two["number"])
        scoped = actions.create_outcome(
            {"repo": "tiny-terminal/brain", "nonce": "bbbbbbbbbbbbbbbb",
             "title": "second"})
        self.assertEqual((scoped["outcome"], scoped["number"]), ("opened", two["number"]))
        # Lose the second create's completion record:
        # its retry reconciles by its title-bound
        # marker to its own issue, not the first's.
        conn = hand.db()
        rows = conn.execute(
            "SELECT rowid, detail FROM gh_actions WHERE verb = 'open-issue'").fetchall()
        for rowid, detail in rows:
            if json.loads(detail).get("title") == "second":
                conn.execute("DELETE FROM gh_actions WHERE rowid = ?", (rowid,))
        conn.commit()
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues",
                      [{"number": 41, "title": "first", "state": "open",
                        "created_at": "2026-09-14T07:00:00Z", "html_url": "u41",
                        "body": "b\n\n<!-- oa-op:bbbbbbbbbbbbbbbb:a7937b64b8caa58f -->"},
                       {"number": 42, "title": "second", "state": "open",
                        "created_at": "2026-09-14T07:00:00Z", "html_url": "u42",
                        "body": "b\n\n<!-- oa-op:bbbbbbbbbbbbbbbb:16367aacb67a4a01 -->"}])
        again = actions.open_issue(second)
        self.assertEqual((again["already_opened"], again["number"]), (True, two["number"]))

    def test_a_rejected_create_is_ledgered_as_failed(self):
        # GitHub rejects the POST: the failure is ledgered
        # under the title before the error propagates, so
        # a lost reply still reconciles as sent-and-failed.
        self.gh.route("POST", "/repos/tiny-terminal/brain/issues",
                      {"message": "Validation Failed"}, status=422)
        with self.assertRaises(hand.HandError):
            actions.open_issue({"repo": "tiny-terminal/brain", "title": "t [oa:dddddddddddddddd]", "body": "b"})
        self.assertEqual([r["verb"] for r in ledger()],
                         ["open-issue-intent", "open-issue-sending", "open-issue-failed"])
        self.assertEqual(actions.create_outcome(
            {"repo": "tiny-terminal/brain", "nonce": "dddddddddddddddd"})["outcome"], "failed")

    def test_a_sent_create_with_a_lost_completion_record_is_uncertain_never_no_record(self):
        # The intent row lands before the POST; the
        # completion row after it is best-effort. Lose the
        # completion (deleted here, as a failed insert
        # would leave it) and the lookup must say
        # `uncertain` — the create may have been sent —
        # never `no_record`, which a caller reads as proof
        # it never arrived and refunds.
        actions.open_issue({"repo": "tiny-terminal/brain", "title": "t [oa:eeeeeeeeeeeeeeee]", "body": "b"})
        self.assertEqual([r["verb"] for r in ledger()],
                         ["open-issue-intent", "open-issue-sending", "open-issue"])
        conn = hand.db()
        conn.execute("DELETE FROM gh_actions WHERE verb = 'open-issue'")
        conn.commit()
        self.assertEqual(actions.create_outcome(
            {"repo": "tiny-terminal/brain", "nonce": "eeeeeeeeeeeeeeee"})["outcome"], "uncertain")

    def test_a_replayed_create_is_answered_from_the_ledger_never_published_twice(self):
        # A caller whose beat stopped after the POST landed
        # retries the same create under its `op` identity:
        # the ledger answers with the issue it opened and no
        # second POST goes out, so the replay cannot publish
        # a duplicate without a second admission charge.
        body = {"repo": "tiny-terminal/brain", "title": "t", "body": "b", "op": "aaaaaaaaaaaaaaaa"}
        out = actions.open_issue(body)
        self.assertEqual(out["number"], 41)
        again = actions.open_issue(body)
        self.assertEqual((again["already_opened"], again["number"]), (True, 41))
        self.assertEqual(len(self.gh.requests("POST", "/repos/tiny-terminal/brain/issues")), 1)
        # The same identity answers create-outcome, with the
        # issue itself, for a caller reconciling before it
        # retries at all.
        found = actions.create_outcome({"repo": "tiny-terminal/brain", "nonce": "aaaaaaaaaaaaaaaa"})
        self.assertEqual((found["outcome"], found["number"]), ("opened", 41))
        with self.assertRaises(hand.HandError):
            actions.open_issue({**body, "op": "not hex!"})

    def test_an_uncertain_create_is_reconciled_against_github_before_a_second_post(self):
        # The POST landed but its completion row was lost:
        # the ledger holds only the intent. A replay must
        # settle the attempt against GitHub — the exhaustive
        # open listing holds the issue, created beside its
        # intent — and answer with it instead of POSTing a
        # duplicate.
        body = {"repo": "tiny-terminal/brain", "title": "t", "body": "b", "op": "bbbbbbbbbbbbbbbb"}
        actions.open_issue(body)
        conn = hand.db()
        conn.execute("DELETE FROM gh_actions WHERE verb = 'open-issue'")
        conn.commit()
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues",
                      [{"number": 41, "title": "t", "state": "closed",
                        "created_at": "2026-09-14T07:00:00Z",
                        "html_url": "https://github.com/tiny-terminal/brain/issues/41",
                        "body": "b\n\n<!-- oa-op:bbbbbbbbbbbbbbbb -->"}])
        out = actions.open_issue(body)
        self.assertEqual((out["already_opened"], out["number"]), (True, 41))
        # The admitted title rides the reconciliation
        # answer, as on the fresh and ledger paths:
        # health binds its close checks to the title
        # the hand published, and an answer without
        # it leaves health comparing its unstyled
        # draft against the published title.
        self.assertEqual(out["title"], "t")
        self.assertEqual(len(self.gh.requests("POST", "/repos/tiny-terminal/brain/issues")), 1)
        # The reconciliation is ledgered, so the next replay
        # is answered from the ledger alone.
        self.assertEqual([r["verb"] for r in ledger()],
                         ["open-issue-intent", "open-issue-sending", "open-issue"])

    def test_an_uncertain_create_absent_from_the_listing_stays_uncertain(self):
        # The intent stands but no issue in GitHub's whole
        # listing carries the operation mark. Absence is
        # not proof the POST never landed: the mark lived
        # in the issue body, and a body edit can remove it
        # after GitHub accepted the create. The replay
        # sends no second POST and answers uncertain, so
        # the caller keeps the identity instead of
        # publishing the issue twice.
        body = {"repo": "tiny-terminal/brain", "title": "t", "body": "b", "op": "cccccccccccccccc"}
        actions.open_issue(body)
        conn = hand.db()
        conn.execute("DELETE FROM gh_actions WHERE verb = 'open-issue'")
        conn.commit()
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues",
                      [{"number": 41, "title": "t", "state": "open",
                        "created_at": "2026-09-14T07:00:00Z", "html_url": "u41",
                        "body": "b"}])  # the landed issue, its mark edited away
        out = actions.open_issue(body)
        self.assertEqual(out["open_uncertain"], True)
        self.assertNotIn("open_not_sent", out)
        self.assertNotIn("already_opened", out)
        self.assertEqual(len(self.gh.requests("POST", "/repos/tiny-terminal/brain/issues")), 1)

    def test_a_legacy_unmarked_intent_is_not_settled_by_a_same_title_issue(self):
        # An intent from before operation marks: a
        # same-title issue in the listing may be another
        # create's, so it settles nothing. The replay
        # stays uncertain and sends no second POST.
        body = {"repo": "tiny-terminal/brain", "title": "t", "body": "b", "op": "9999999999999999"}
        actions.open_issue(body)
        conn = hand.db()
        conn.execute("DELETE FROM gh_actions WHERE verb = 'open-issue'")
        conn.execute("UPDATE gh_actions SET detail = ? WHERE verb = 'open-issue-intent'",
                     (json.dumps({"title": "t", "op": "9999999999999999"}),))
        conn.commit()
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues",
                      [{"number": 41, "title": "t", "state": "open",
                        "created_at": "2026-09-14T07:00:00Z", "html_url": "u41", "body": "b"}])
        out = actions.open_issue(body)
        self.assertEqual(out["open_uncertain"], True)
        self.assertNotIn("already_opened", out)
        self.assertEqual(len(self.gh.requests("POST", "/repos/tiny-terminal/brain/issues")), 1)

    def test_an_unreadable_ledger_lookup_fails_closed_without_a_post(self):
        # The ledger cannot even be opened for the
        # recorded-create lookup: nothing about the
        # identity is proven, so the create fails closed
        # with the not-sent answer instead of the
        # exception escaping — and no POST goes out.
        import sqlite3

        with mock.patch.object(actions, "_db", side_effect=sqlite3.OperationalError("unable to open")):
            out = actions.open_issue({"repo": "tiny-terminal/brain", "title": "t", "body": "b",
                                      "op": "8888888888888888"})
        self.assertEqual((out["open_not_sent"], out["ledger_unavailable"]), (True, True))
        self.assertEqual(self.gh.requests("POST", "/repos/tiny-terminal/brain/issues"), [])

    def test_an_uncertain_create_with_an_unreadable_listing_sends_nothing(self):
        # A listing that cannot be read whole proves
        # nothing: the replay refuses retryably instead of
        # guessing absence and risking a duplicate.
        body = {"repo": "tiny-terminal/brain", "title": "t", "body": "b", "op": "dddddddddddddddd"}
        actions.open_issue(body)
        conn = hand.db()
        conn.execute("DELETE FROM gh_actions WHERE verb = 'open-issue'")
        conn.commit()
        with mock.patch.object(actions, "_all_issues_by_creator", side_effect=RuntimeError("down")):
            out = actions.open_issue(body)
        self.assertEqual(out["open_uncertain"], True)
        self.assertNotIn("open_not_sent", out)
        self.assertEqual(len(self.gh.requests("POST", "/repos/tiny-terminal/brain/issues")), 1)

    def test_an_unreadable_create_reply_stays_uncertain_and_reconciles_by_mark(self):
        # GitHub committed the create but its reply was a
        # server error: nothing proves a rejection, so no
        # failed row is written and the outcome stays
        # uncertain. The retry finds the landed issue —
        # closed since, retitled since — by the operation
        # mark in its body, and sends no second POST.
        body = {"repo": "tiny-terminal/brain", "title": "t", "body": "b", "op": "eeeeeeeeeeeeeeee"}
        self.gh.route("POST", "/repos/tiny-terminal/brain/issues", {"message": "boom"}, status=503)
        # Answered as its own uncertain result, not
        # raised: a HandError would read as an ordinary
        # failure and a caller could drop the identity.
        first = actions.open_issue(body)
        self.assertEqual(first["open_uncertain"], True)
        self.assertNotIn("open_not_sent", first)
        # The intent and its sending marker stand: the
        # marker, claimed immediately before the POST,
        # is what a retry reads as "a POST may have
        # landed" instead of sending a second one.
        self.assertEqual([r["verb"] for r in ledger()],
                         ["open-issue-intent", "open-issue-sending"])
        self.assertEqual(actions.create_outcome(
            {"repo": "tiny-terminal/brain", "nonce": "eeeeeeeeeeeeeeee"})["outcome"], "uncertain")
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues",
                      [{"number": 41, "title": "renamed since", "state": "closed",
                        "created_at": "2026-09-14T07:00:00Z", "html_url": "u41",
                        "body": "b\n\n<!-- oa-op:eeeeeeeeeeeeeeee:e3b98a4da31a127d -->",
                        "user": {"login": "tiny-terminal"}}])
        out = actions.open_issue(body)
        self.assertEqual((out["already_opened"], out["number"]), (True, 41))
        self.assertEqual(len(self.gh.requests("POST", "/repos/tiny-terminal/brain/issues")), 1)

    def test_an_in_flight_create_blocks_an_overlapping_second_post(self):
        # Two calls with the same op and title overlap:
        # the first has claimed its sending marker and
        # its POST is still in flight when the second
        # reads the ledger. The listing is empty — the
        # first issue is not visible yet — but the
        # marker proves a POST may be landing, so the
        # second call answers uncertain and sends
        # nothing instead of POSTing a duplicate beside
        # the first.
        body = {"repo": "tiny-terminal/brain", "title": "t", "body": "b", "op": "5656565656565656"}
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues", [])
        nested = {}

        def in_flight(owner, name, title, text):
            nested["out"] = actions.open_issue(body)
            return {"number": 41, "html_url": "u41"}

        with mock.patch.object(actions.GitHubApi, "open_issue", side_effect=in_flight) as post:
            out = actions.open_issue(body)
        self.assertEqual(out["number"], 41)
        self.assertEqual(nested["out"]["open_uncertain"], True)
        self.assertNotIn("open_not_sent", nested["out"])
        self.assertEqual(post.call_count, 1)

    def test_an_intent_without_a_sending_marker_may_still_send(self):
        # An intent whose writer died before sending
        # carries no sending marker — the marker is
        # claimed atomically immediately before the
        # POST, so its absence proves no POST was
        # attempted. With no candidate in the whole
        # listing either, the retry claims the marker
        # and sends.
        body = {"repo": "tiny-terminal/brain", "title": "t", "body": "b", "op": "6767676767676767"}
        self.assertTrue(actions._record_intent("tiny-terminal/brain", False, "t", "6767676767676767"))
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues", [])
        out = actions.open_issue(body)
        self.assertEqual(out["number"], 41)
        self.assertEqual(len(self.gh.requests("POST", "/repos/tiny-terminal/brain/issues")), 1)
        # The claim writes its intent inside its own
        # transaction and reuses the standing one: no
        # second intent row appears beside the first.
        self.assertEqual([r["verb"] for r in ledger()],
                         ["open-issue-intent", "open-issue-sending", "open-issue"])

    def test_a_create_reply_without_a_number_stays_uncertain(self):
        # GitHub answers success with an empty reply:
        # no issue number names the create, so no
        # completion is recorded — the intent and its
        # marker stand, the answer is uncertain, and a
        # retry reconciles by the operation mark
        # instead of answering with a number the reply
        # never gave.
        body = {"repo": "tiny-terminal/brain", "title": "t", "body": "b", "op": "7878787878787878"}
        self.gh.route("POST", "/repos/tiny-terminal/brain/issues", {}, status=201)
        out = actions.open_issue(body)
        self.assertEqual(out["open_uncertain"], True)
        self.assertNotIn("number", out)
        self.assertEqual([r["verb"] for r in ledger()],
                         ["open-issue-intent", "open-issue-sending"])
        self.assertEqual(actions.create_outcome(
            {"repo": "tiny-terminal/brain", "nonce": "7878787878787878"})["outcome"], "uncertain")
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues",
                      [{"number": 41, "title": "t", "state": "open",
                        "created_at": "2026-09-14T07:00:00Z", "html_url": "u41",
                        "body": "b\n\n<!-- oa-op:7878787878787878 -->"}])
        again = actions.open_issue(body)
        self.assertEqual((again["already_opened"], again["number"]), (True, 41))
        self.assertEqual(len(self.gh.requests("POST", "/repos/tiny-terminal/brain/issues")), 1)

    def test_a_recovered_create_without_a_number_stays_uncertain(self):
        # The listing holds the marked issue but cannot
        # name its number: recording a completion
        # anyway would strand every later replay on an
        # unusable answer, so the intent stands and
        # the outcome stays uncertain.
        body = {"repo": "tiny-terminal/brain", "title": "t", "body": "b", "op": "8989898989898989"}
        self.assertTrue(actions._record_intent("tiny-terminal/brain", False, "t", "8989898989898989"))
        claim, _ = actions._claim_create_send("tiny-terminal/brain", False, "t", "8989898989898989")
        self.assertEqual(claim, "send")
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues",
                      [{"title": "t", "state": "open",
                        "created_at": "2026-09-14T07:00:00Z", "html_url": "u41",
                        "body": "b\n\n<!-- oa-op:8989898989898989 -->"}])
        out = actions.open_issue(body)
        self.assertEqual(out["open_uncertain"], True)
        self.assertNotIn("already_opened", out)
        self.assertEqual(self.gh.requests("POST", "/repos/tiny-terminal/brain/issues"), [])
        self.assertNotIn("open-issue", [r["verb"] for r in ledger()])

    def test_an_external_create_reply_without_a_number_stays_uncertain(self):
        # The external path holds the same rule: a
        # success reply naming no issue records no
        # completion on somebody else's repository
        # either.
        self.external_issue()
        self.gh.route("POST", "/repos/a/b/issues", {}, status=201)
        out = actions.open_issue({"repo": "a/b", "title": "crash", "body": "steps.",
                                  "op": "9090909090909090"})
        self.assertEqual((out["open_uncertain"], out["external"]), (True, True))
        self.assertNotIn("open-issue", [r["verb"] for r in ledger()])
        self.assertEqual(actions.create_outcome(
            {"repo": "a/b", "nonce": "9090909090909090"})["outcome"], "uncertain")

    def test_a_failed_allowance_reservation_rolls_the_sending_marker_back(self):
        # The reservation rides inside the claim
        # transaction: when its insert fails, no
        # sending marker stands eating the day's
        # slot, and a retry claims afresh.
        conn = actions._db()
        try:
            conn.execute(
                "CREATE TRIGGER fail_allowance BEFORE INSERT ON gh_actions "
                "WHEN NEW.verb = 'open-issue-allowance' "
                "BEGIN SELECT RAISE(ABORT, 'no'); END")
            conn.commit()
        finally:
            conn.close()
        intent = actions._record_intent("a/b", True, "crash", "1212121212121212")
        claim, _ = actions._claim_create_send(
            "a/b", True, "crash", "1212121212121212",
            intent_rowid=intent, reserve_allowance=True)
        self.assertEqual(claim, "ledger_unavailable")
        self.assertNotIn("open-issue-sending", [r["verb"] for r in ledger()])
        conn = actions._db()
        try:
            conn.execute("DROP TRIGGER fail_allowance")
            conn.commit()
        finally:
            conn.close()
        claim, _ = actions._claim_create_send(
            "a/b", True, "crash", "1212121212121212",
            intent_rowid=intent, reserve_allowance=True)
        self.assertEqual(claim, "send")
        self.assertIn("open-issue-allowance", [r["verb"] for r in ledger()])

    def test_the_allowance_charge_day_is_the_reservation_day(self):
        # A sending marker claimed before midnight
        # must not pull a slot reserved after it
        # into yesterday: the explicit reservation
        # names the charge day whenever one stands.
        day = actions._day_start()
        conn = actions._db()
        try:
            def row(at, verb, detail):
                conn.execute(
                    "INSERT INTO gh_actions (at, verb, repo, external, ref, detail) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (at, verb, "a/b", 1, None, json.dumps(detail)))
            row(day - 60, "open-issue-sending",
                {"title": "crash", "op": "1212121212121212", "intent_rowid": 1})
            row(day + 60, "open-issue-allowance",
                {"title": "crash", "op": "1212121212121212", "intent_rowid": 1})
            row(day - 60, "open-issue-sending",
                {"title": "legacy", "op": "3434343434343434", "intent_rowid": 2})
            conn.commit()
        finally:
            conn.close()
        # The reserved create charges today; the
        # legacy sending-only create charged
        # yesterday and spends nothing today.
        self.assertEqual(actions.external_issues_today(), 1)

    def test_a_failed_allowance_reservation_settles_the_committed_intent(self):
        # The claim transaction writes the intent
        # and its marker together, so a failed
        # reservation rolls both back: nothing was
        # sent and no intent stands reading as a
        # writer that died mid-send.
        self.external_issue()
        conn = actions._db()
        try:
            conn.execute(
                "CREATE TRIGGER fail_allowance BEFORE INSERT ON gh_actions "
                "WHEN NEW.verb = 'open-issue-allowance' "
                "BEGIN SELECT RAISE(ABORT, 'no'); END")
            conn.commit()
        finally:
            conn.close()
        out = actions.open_issue({"repo": "a/b", "title": "crash", "body": "steps.",
                                  "op": "1212121212121212"})
        self.assertEqual((out["open_not_sent"], out["ledger_unavailable"]), (True, True))
        self.assertEqual(self.gh.requests("POST", "/repos/a/b/issues"), [])
        settled = [r for r in ledger() if r["verb"] in ("open-issue-intent", "open-issue-not-sent")]
        self.assertEqual(settled, [])
        self.assertEqual(actions.create_outcome(
            {"repo": "a/b", "nonce": "1212121212121212"})["outcome"], "no_record")

    def test_a_completion_recorded_without_a_number_reconciles_instead_of_answering(self):
        # A completion row with no usable number (an
        # older record, written before the number was
        # required) proves a POST was sent but names
        # no issue: lookups read it as uncertain, and
        # a replay reconciles against GitHub rather
        # than answering opened with no number.
        body = {"repo": "tiny-terminal/brain", "title": "t", "body": "b", "op": "abababababababab"}
        actions.open_issue(body)
        conn = hand.db()
        conn.execute("UPDATE gh_actions SET ref = NULL WHERE verb = 'open-issue'")
        conn.commit()
        self.assertEqual(actions.create_outcome(
            {"repo": "tiny-terminal/brain", "nonce": "abababababababab"})["outcome"], "uncertain")
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues",
                      [{"number": 41, "title": "t", "state": "open",
                        "created_at": "2026-09-14T07:00:00Z", "html_url": "u41",
                        "body": "b\n\n<!-- oa-op:abababababababab -->"}])
        out = actions.open_issue(body)
        self.assertEqual((out["already_opened"], out["number"]), (True, 41))
        self.assertEqual(len(self.gh.requests("POST", "/repos/tiny-terminal/brain/issues")), 1)

    def test_a_confirmed_rejection_is_recorded_failed(self):
        # A 422 is GitHub answering and refusing the
        # create itself: the attempt stands as failed,
        # and a retry may send again.
        self.gh.route("POST", "/repos/tiny-terminal/brain/issues",
                      {"message": "Validation Failed"}, status=422)
        with self.assertRaises(hand.HandError):
            actions.open_issue({"repo": "tiny-terminal/brain", "title": "t", "body": "b",
                                "op": "1212121212121212"})
        self.assertEqual(actions.create_outcome(
            {"repo": "tiny-terminal/brain", "nonce": "1212121212121212"})["outcome"], "failed")

    def test_a_rejected_post_records_its_dispatching_payer(self):
        # A rejected POST reached GitHub, and the
        # ledger must name whose dispatch it was:
        # the rejection count alone cannot bind a
        # payer's transfer to its own send, so the
        # failed outcome carries the payer the
        # sender dispatched for.
        self.gh.route("POST", "/repos/tiny-terminal/brain/issues",
                      {"message": "Validation Failed"}, status=422)
        with self.assertRaises(hand.HandError):
            actions.open_issue({"repo": "tiny-terminal/brain", "title": "t", "body": "b",
                                "op": "3434343434343434", "payer": "workflow-b"})
        outcome = actions.create_outcome(
            {"repo": "tiny-terminal/brain", "nonce": "3434343434343434"})
        self.assertEqual(outcome["outcome"], "failed")
        self.assertEqual(outcome.get("dispatch_payer"), "workflow-b")
        self.assertEqual(outcome.get("rejections"), 1)

    def test_a_row_with_an_op_answers_only_to_that_op(self):
        # The title carries one create's mark, the op
        # names another: the row answers to its op alone,
        # never handing its issue to the marked create.
        actions.open_issue({"repo": "tiny-terminal/brain", "title": "t [oa:bbbbbbbbbbbbbbbb]",
                            "body": "b", "op": "aaaaaaaaaaaaaaaa"})
        self.assertEqual(actions.create_outcome(
            {"repo": "tiny-terminal/brain", "nonce": "bbbbbbbbbbbbbbbb"})["outcome"], "no_record")
        self.assertEqual(actions.create_outcome(
            {"repo": "tiny-terminal/brain", "nonce": "aaaaaaaaaaaaaaaa"})["outcome"], "opened")

    def test_an_external_create_records_its_op_and_replays_from_the_ledger(self):
        self.external_issue()
        body = {"repo": "a/b", "title": "crash", "body": "steps.", "op": "3434343434343434"}
        out = actions.open_issue(body)
        self.assertEqual(out["number"], 7)
        found = actions.create_outcome({"repo": "a/b", "nonce": "3434343434343434"})
        self.assertEqual((found["outcome"], found["number"]), ("opened", 7))
        replay = actions.open_issue(body)
        self.assertEqual((replay["already_opened"], replay["number"]), (True, 7))
        self.assertEqual(len(self.gh.requests("POST", "/repos/a/b/issues")), 1)

    def test_a_read_only_external_create_without_an_identity_sends_nothing(self):
        # The final read-only check stands on the
        # external path with and without an identity,
        # as on the own-repo path: a reconcile_only
        # create naming no operation sent nothing and
        # spends none of the day's external allowance.
        self.external_issue()
        out = actions.open_issue({"repo": "a/b", "title": "crash", "body": "steps.",
                                  "reconcile_only": True})
        self.assertEqual((out["open_not_sent"], out["reconcile_only"], out["external"]),
                         (True, True, True))
        self.assertEqual(self.gh.requests("POST", "/repos/a/b/issues"), [])
        self.assertEqual(actions.external_issues_today(), 0)

    def test_an_accepted_external_create_with_an_empty_reply_still_spends_its_slot(self):
        # GitHub accepts the create but the 201
        # names no issue: the outcome stays
        # uncertain, yet the day's slot is spent —
        # a later create in another repository
        # cannot spend it again. Reconciliation
        # finding the issue is the same charge,
        # never a second one.
        self.external_issue()
        self.configure(GH_MAX_EXTERNAL_ISSUES_PER_DAY="1")
        self.gh.route("POST", "/repos/a/b/issues", {}, status=201)
        body = {"repo": "a/b", "title": "crash", "body": "steps.", "op": "3434343434343434"}
        out = actions.open_issue(body)
        self.assertEqual(out["open_uncertain"], True)
        self.assertEqual(actions.external_issues_today(), 1)
        self.gh.route("POST", "/repos/c/d/issues", {"number": 8, "html_url": "u"}, status=201)
        with self.assertRaises(hand.Refused) as caught:
            actions.open_issue({"repo": "c/d", "title": "t", "body": "b"})
        self.assertEqual(caught.exception.detail["rule"], "daily_cap")
        self.assertEqual(self.gh.requests("POST", "/repos/c/d/issues"), [])
        mark = actions._op_mark("3434343434343434", "crash")
        self.gh.route("GET", "/repos/a/b/issues",
                      [{"number": 7, "title": "crash", "state": "open",
                        "created_at": "2026-09-14T07:00:00Z", "html_url": "u7",
                        "body": f"steps.\n\n{mark}"}])
        replay = actions.open_issue(body)
        self.assertEqual((replay["already_opened"], replay["number"]), (True, 7))
        self.assertEqual(actions.external_issues_today(), 1)

    def test_a_rejected_external_create_releases_its_slot(self):
        # A proven rejection (422) releases the
        # reservation: the slot is free for the
        # next create the same day.
        self.external_issue()
        self.configure(GH_MAX_EXTERNAL_ISSUES_PER_DAY="1")
        self.gh.route("POST", "/repos/a/b/issues", {"message": "Validation Failed"}, status=422)
        with self.assertRaises(hand.HandError):
            actions.open_issue({"repo": "a/b", "title": "crash", "body": "steps.",
                                "op": "3434343434343434"})
        self.assertEqual(actions.external_issues_today(), 0)
        self.gh.route("POST", "/repos/c/d/issues", {"number": 8, "html_url": "u"}, status=201)
        out = actions.open_issue({"repo": "c/d", "title": "t", "body": "b"})
        self.assertEqual(out["number"], 8)
        self.assertEqual(actions.external_issues_today(), 1)

    def test_an_unnamed_external_create_with_an_empty_reply_still_spends_its_slot(self):
        # Without an operation identity there is
        # no sending marker to count: the
        # reservation alone holds the slot.
        self.external_issue()
        self.configure(GH_MAX_EXTERNAL_ISSUES_PER_DAY="1")
        self.gh.route("POST", "/repos/a/b/issues", {}, status=201)
        out = actions.open_issue({"repo": "a/b", "title": "crash", "body": "steps."})
        self.assertEqual(out["open_uncertain"], True)
        self.assertEqual(actions.external_issues_today(), 1)

    def test_a_malformed_reconcile_only_is_refused_never_a_write(self):
        # A read-only flag that is not a boolean must
        # not read as permission to write, on either
        # path.
        self.external_issue()
        for repo in ("a/b", "tiny-terminal/brain"):
            with self.assertRaises(hand.HandError):
                actions.open_issue({"repo": repo, "title": "crash", "body": "steps.",
                                    "reconcile_only": "yes"})
        self.assertEqual(self.gh.requests("POST"), [])

    def test_a_claim_loser_retires_only_its_own_preparation(self):
        # Two overlapping calls prepare under one
        # identity; the peer's sending marker stands.
        # The loser returns without sending and retires
        # its own preparation by name — the peer's
        # preparation stays live for its claim.
        repo = "tiny-terminal/brain"
        peer = actions._record_intent(repo, False, "crash", "3434343434343434")
        claim, claimed = actions._claim_create_send(repo, False, "crash", "3434343434343434",
                                                    intent_rowid=peer)
        self.assertEqual(claim, "send")
        own = actions._record_intent(repo, False, "crash", "3434343434343434")
        claim, _ = actions._claim_create_send(repo, False, "crash", "3434343434343434",
                                              intent_rowid=own)
        self.assertEqual(claim, "uncertain")
        conn = actions._db()
        try:
            rows = actions._create_rows(conn, repo, "3434343434343434", "crash")
        finally:
            conn.close()
        settled = actions._settled_intent_ids(rows)
        self.assertIn(own, settled)
        self.assertNotIn(peer, settled)

    def test_a_read_only_reconciliation_settles_an_intent_only_filing(self):
        # The writer stopped after its intent, before
        # claiming the send: a readable listing with no
        # candidate and no sending marker proves the
        # filing unsent, so read-only reconciliation
        # answers the marked not-sent outcome the
        # caller settles on — not the earlier uncertain
        # state, which would block it forever.
        repo = "tiny-terminal/brain"
        self.assertTrue(actions._record_intent(repo, False, "crash", "5656565656565656"))
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues", [])
        out = actions.open_issue({"repo": repo, "title": "crash", "body": "steps.",
                                  "op": "5656565656565656", "reconcile_only": True})
        self.assertEqual((out["open_not_sent"], out["reconcile_only"]), (True, True))
        self.assertEqual(self.gh.requests("POST", "/repos/tiny-terminal/brain/issues"), [])

    def test_an_intent_only_retry_records_its_own_payer(self):
        # The earlier writer stopped after its
        # intent, before claiming the send: the
        # recorded intent names no payer. The
        # retry's reconciliation proves the
        # filing unsent and this call sends —
        # under its own payer, which the claim
        # and the completion must record. The
        # historical evidence (none) must not
        # replace the request's payer, or the
        # broker could never confirm this
        # payer's transfer from the ledger.
        repo = "tiny-terminal/brain"
        op = "5656565656565663"
        self.assertTrue(actions._record_intent(repo, False, "crash", op))
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues", [])
        out = actions.open_issue({"repo": repo, "title": "crash", "body": "steps.",
                                  "op": op, "payer": "workflow-b"})
        self.assertEqual(out["number"], 41, out)
        state, recorded = actions._recorded_create(repo, op, "crash")
        self.assertEqual(state, "opened")
        self.assertEqual(recorded.get("dispatch_payer"), "workflow-b")
        outcome = actions.create_outcome({"repo": repo, "nonce": op, "title": "crash"})
        self.assertEqual(outcome.get("dispatch_payer"), "workflow-b")

    def test_a_guard_refusal_does_not_block_a_read_only_reconciliation(self):
        # The create already landed; the guard now
        # refuses the saved draft. Confirming the
        # landed issue publishes nothing, so the
        # refusal must not block it — on the
        # read-only path or on a plain retry, whose
        # confirmation is the same read and still
        # sends no POST. A retry that would have to
        # POST (nothing landed) still meets the
        # guard: see
        # test_a_guard_refusal_with_nothing_sent_still_refuses.
        repo = "tiny-terminal/brain"
        out = actions.open_issue({"repo": repo, "title": "crash", "body": "steps.",
                                  "op": "5656565656565656"})
        self.assertEqual(out["number"], 41)
        refusing = mock.Mock(return_value=SimpleNamespace(
            kind="refuse", reason="the words are refused now", rewrite=True,
            field="body", hold_id=None))
        with mock.patch.object(actions, "check_fields", refusing):
            out = actions.open_issue({"repo": repo, "title": "crash", "body": "steps.",
                                      "op": "5656565656565656", "reconcile_only": True})
            self.assertEqual((out["number"], out["already_opened"]), (41, True))
            out = actions.open_issue({"repo": repo, "title": "crash", "body": "steps.",
                                      "op": "5656565656565656"})
            self.assertEqual((out["number"], out["already_opened"]), (41, True))
        self.assertEqual(len(self.gh.requests("POST", "/repos/tiny-terminal/brain/issues")), 1)

    def test_a_guard_refused_reconciliation_finds_a_styled_create_by_operation(self):
        # The first create published the styled
        # title `the model, is down` from the raw
        # `the model — is down`, and its reply was
        # lost: the intent and sending marker stand
        # under the styled title, with no completion
        # row — and no draft binding, as an intent
        # written before bindings existed. The
        # read-only retry's draft is now refused
        # by the guard, so only the raw title is
        # at hand. The ledger cannot establish
        # that this raw draft is the one the
        # legacy intent published (the same
        # operation can be reused for a different
        # draft), so the outcome stays uncertain:
        # never `open_not_sent` for a POST that
        # may have landed, and never the recorded
        # issue borrowed for an unestablished
        # draft. A bound intent (the rows every
        # current publish writes) still confirms
        # by operation, as the retry test below
        # proves.
        repo = "tiny-terminal/brain"
        op = "5656565656565658"
        styled = "the model, is down"
        intent = actions._record_intent(repo, False, styled, op)
        claim, _ = actions._claim_create_send(repo, False, styled, op, intent_rowid=intent)
        self.assertEqual(claim, "send")
        mark = actions._op_mark(op, styled)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues",
                      [{"number": 41, "title": styled, "state": "open",
                        "created_at": "2026-09-14T07:00:00Z",
                        "html_url": "https://github.com/tiny-terminal/brain/issues/41",
                        "body": f"since noon.\n\n{mark}"}])
        refusing = mock.Mock(return_value=SimpleNamespace(
            kind="refuse", reason="the words are refused now", rewrite=True,
            field="body", hold_id=None))
        with mock.patch.object(actions, "check_fields", refusing):
            out = actions.open_issue({"repo": repo, "title": "the model — is down",
                                      "body": "since noon.", "op": op,
                                      "reconcile_only": True})
        self.assertNotIn("open_not_sent", out)
        self.assertTrue(out["open_uncertain"], out)
        self.assertNotIn("number", out)
        self.assertEqual(self.gh.requests("POST", "/repos/tiny-terminal/brain/issues"), [])

    def test_a_guard_refused_reconciliation_keeps_a_styled_create_uncertain(self):
        # The same styled create, but the listing
        # cannot confirm it and its sending marker
        # stands: the outcome stays uncertain —
        # the earlier POST may have landed — and
        # never collapses to `open_not_sent`.
        repo = "tiny-terminal/brain"
        op = "5656565656565659"
        styled = "the model, is down"
        intent = actions._record_intent(repo, False, styled, op)
        claim, _ = actions._claim_create_send(repo, False, styled, op, intent_rowid=intent)
        self.assertEqual(claim, "send")
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues", [])
        refusing = mock.Mock(return_value=SimpleNamespace(
            kind="refuse", reason="the words are refused now", rewrite=True,
            field="body", hold_id=None))
        with mock.patch.object(actions, "check_fields", refusing):
            out = actions.open_issue({"repo": repo, "title": "the model — is down",
                                      "body": "since noon.", "op": op,
                                      "reconcile_only": True})
        self.assertTrue(out["open_uncertain"])
        self.assertNotIn("open_not_sent", out)
        self.assertEqual(self.gh.requests("POST", "/repos/tiny-terminal/brain/issues"), [])

    def test_an_unsent_send_claim_earns_no_dispatch_evidence(self):
        # The sending row is claimed immediately
        # before the POST, but a sender that stops
        # between the claim and the POST sent
        # nothing: its payer-tagged marker prevents
        # a duplicate, yet it is not evidence any
        # dispatch reached GitHub. A read-only
        # retry and the create-outcome read both
        # stay uncertain without naming that payer
        # as dispatch evidence, so no ownership
        # transfer can complete on an unsent claim.
        repo = "tiny-terminal/brain"
        op = "5656565656565660"
        intent = actions._record_intent(repo, False, "crash", op)
        claim, _ = actions._claim_create_send(repo, False, "crash", op,
                                              intent_rowid=intent,
                                              payer="workflow-b")
        self.assertEqual(claim, "send")
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues", [])
        out = actions.open_issue({"repo": repo, "title": "crash", "body": "steps.",
                                  "op": op, "reconcile_only": True})
        self.assertTrue(out["open_uncertain"], out)
        self.assertNotIn("dispatch_payer", out)
        outcome = actions.create_outcome({"repo": repo, "nonce": op, "title": "crash"})
        self.assertEqual(outcome["outcome"], "uncertain")
        self.assertNotIn("dispatch_payer", outcome)
        self.assertEqual(self.gh.requests("POST", "/repos/tiny-terminal/brain/issues"), [])

    def test_a_guard_refused_reconciliation_records_the_sending_payer(self):
        # The earlier POST landed but its completion
        # record was lost, and the guard now refuses
        # the draft: the read-only reconciliation
        # finds the landed issue by its operation
        # mark, and the completion it writes must
        # name the payer the standing sending row
        # records — the landed issue corroborates
        # that dispatch, and a completion without
        # the payer would strand the payer's
        # transfer behind the sending row it
        # replaces.
        repo = "tiny-terminal/brain"
        op = "5656565656565661"
        intent = actions._record_intent(repo, False, "crash", op)
        claim, _ = actions._claim_create_send(repo, False, "crash", op,
                                              intent_rowid=intent,
                                              payer="workflow-b")
        self.assertEqual(claim, "send")
        mark = actions._op_mark(op, "crash")
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues",
                      [{"number": 41, "title": "crash", "state": "open",
                        "created_at": "2026-09-14T07:00:00Z",
                        "html_url": "https://github.com/tiny-terminal/brain/issues/41",
                        "body": f"steps.\n\n{mark}"}])
        refusing = mock.Mock(return_value=SimpleNamespace(
            kind="refuse", reason="the words are refused now", rewrite=True,
            field="body", hold_id=None))
        with mock.patch.object(actions, "check_fields", refusing):
            out = actions.open_issue({"repo": repo, "title": "crash", "body": "steps.",
                                      "op": op})
        self.assertEqual((out["number"], out["already_opened"]), (41, True))
        state, recorded = actions._recorded_create(repo, op, "crash")
        self.assertEqual(state, "opened")
        self.assertEqual(recorded.get("dispatch_payer"), "workflow-b")
        outcome = actions.create_outcome({"repo": repo, "nonce": op, "title": "crash"})
        self.assertEqual(outcome.get("dispatch_payer"), "workflow-b")
        self.assertEqual(self.gh.requests("POST", "/repos/tiny-terminal/brain/issues"), [])

    def _ambiguous_refused_retry(self, op, listing):
        # One raw draft published under two
        # admitted titles, both sends standing
        # with no completion row: the draft
        # names two creates, so the ledger
        # alone answers uncertain. The retry
        # is guard-refused and read-only.
        repo = "tiny-terminal/brain"
        for admitted in ("Title A", "Title B"):
            intent = actions._record_intent(repo, False, admitted, op,
                                            draft_title="the draft")
            claim, _ = actions._claim_create_send(repo, False, admitted, op,
                                                  intent_rowid=intent,
                                                  draft_title="the draft")
            self.assertEqual(claim, "send")
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues", listing)
        refusing = mock.Mock(return_value=SimpleNamespace(
            kind="refuse", reason="the words are refused now", rewrite=True,
            field="body", hold_id=None))
        with mock.patch.object(actions, "check_fields", refusing):
            return actions.open_issue({"repo": repo, "title": "the draft",
                                       "body": "since noon.", "op": op,
                                       "reconcile_only": True})

    def test_an_ambiguous_refused_retry_recognizes_the_unique_landed_create(self):
        # The listing holds only Title B's
        # title-bound marker: reconciliation
        # tries each recorded admitted title
        # and the unique match answers opened
        # under Title B, without another POST.
        op = "5656565656565661"
        mark_b = actions._op_mark(op, "Title B")
        out = self._ambiguous_refused_retry(op, [
            {"number": 42, "title": "Title B", "state": "open",
             "created_at": "2026-09-14T07:00:00Z",
             "html_url": "https://github.com/tiny-terminal/brain/issues/42",
             "body": f"since noon.\n\n{mark_b}"}])
        self.assertEqual((out.get("number"), out.get("title")), (42, "Title B"), out)
        self.assertTrue(out.get("already_opened"), out)
        self.assertEqual(self.gh.requests("POST", "/repos/tiny-terminal/brain/issues"), [])

    def test_an_ambiguous_refused_retry_stays_uncertain_when_both_candidates_landed(self):
        # Both admitted titles' markers stand
        # in the listing: the candidates
        # remain ambiguous, so the retry stays
        # uncertain and sends no POST.
        op = "5656565656565662"
        listing = [
            {"number": 41, "title": "Title A", "state": "open",
             "created_at": "2026-09-14T07:00:00Z",
             "html_url": "https://github.com/tiny-terminal/brain/issues/41",
             "body": f"since noon.\n\n{actions._op_mark(op, 'Title A')}"},
            {"number": 42, "title": "Title B", "state": "open",
             "created_at": "2026-09-14T07:01:00Z",
             "html_url": "https://github.com/tiny-terminal/brain/issues/42",
             "body": f"since noon.\n\n{actions._op_mark(op, 'Title B')}"}]
        out = self._ambiguous_refused_retry(op, listing)
        self.assertTrue(out["open_uncertain"], out)
        self.assertNotIn("number", out)
        self.assertEqual(self.gh.requests("POST", "/repos/tiny-terminal/brain/issues"), [])

    def test_a_styled_create_persists_its_draft_title_binding(self):
        # The intent row names both titles: the
        # admitted one the hand publishes and the
        # raw draft it came from, so a later
        # guard-refused retry holding only the
        # draft can still resolve to this create.
        repo = "tiny-terminal/brain"
        out = actions.open_issue({"repo": repo, "title": "the model \u2014 is down",
                                  "body": "since noon.", "op": "5656565656565660"})
        self.assertEqual(out["title"], "the model, is down")
        intents = [json.loads(r["detail"]) for r in ledger() if r["verb"] == "open-issue-intent"]
        self.assertEqual(intents[-1]["draft_title"], "the model \u2014 is down")

    def test_a_guard_refused_retry_returns_the_recorded_styled_issue(self):
        # One operation, two creates: the first
        # expired unsent under `Title B`; the
        # second published the styled title and
        # its number stands in the ledger. The
        # guard now refuses the raw draft: the
        # retry returns the recorded issue
        # without posting again, instead of
        # treating the expired intent as a second
        # candidate and searching under the raw
        # title's marker.
        repo = "tiny-terminal/brain"
        op = "5656565656565661"
        expired = actions._record_intent(repo, False, "Title B", op, draft_title="Title B")
        actions._record("open-issue-not-sent", repo, False, None, title="Title B",
                        intent_rowid=expired, op=op)
        actions._record_intent(repo, False, "the model, is down", op,
                               draft_title="the model \u2014 is down")
        actions._record("open-issue", repo, False, 42, url="https://x/42",
                        title="the model, is down", op=op)
        refusing = mock.Mock(return_value=SimpleNamespace(
            kind="refuse", reason="the words are refused now", rewrite=True,
            field="body", hold_id=None))
        with mock.patch.object(actions, "check_fields", refusing):
            out = actions.open_issue({"repo": repo, "title": "the model \u2014 is down",
                                      "body": "since noon.", "op": op,
                                      "reconcile_only": True})
        self.assertEqual((out["number"], out["already_opened"], out["title"]),
                         (42, True, "the model, is down"))
        self.assertEqual(self.gh.requests("POST", "/repos/tiny-terminal/brain/issues"), [])

    def test_a_failed_preparation_retirement_preserves_the_known_outcome(self):
        # A peer already opened the issue; this call's
        # preparation retirement cannot commit. The
        # known opened outcome stands (with the cleanup
        # failure reported beside it), never a
        # ledger_unavailable that reads as unsent.
        repo = "tiny-terminal/brain"
        peer = actions._record_intent(repo, False, "crash", "7878787878787878")
        claim, _ = actions._claim_create_send(repo, False, "crash", "7878787878787878",
                                              intent_rowid=peer)
        self.assertEqual(claim, "send")
        actions._record("open-issue", repo, False, 41, title="crash", op="7878787878787878")
        own = actions._record_intent(repo, False, "crash", "7878787878787878")
        real_db = actions._db

        class RetireFails:
            def __init__(self, conn):
                self._conn = conn

            def execute(self, sql, params=()):
                if sql.startswith("INSERT") and "open-issue-not-sent" in params:
                    raise OSError("retirement cannot commit")
                return self._conn.execute(sql, params)

            def __getattr__(self, name):
                return getattr(self._conn, name)

        with mock.patch.object(actions, "_db", side_effect=lambda: RetireFails(real_db())):
            claim, claimed = actions._claim_create_send(repo, False, "crash", "7878787878787878",
                                                        intent_rowid=own)
        self.assertEqual(claim, "opened")
        self.assertEqual(claimed["number"], 41)
        self.assertTrue(claimed["preparation_retire_failed"])

    def test_a_commit_failure_preserves_opened_and_uncertain_peer_outcomes(self):
        # The retirement INSERT lands but COMMIT fails:
        # the peer outcome read inside the transaction
        # stands with the cleanup failure beside it,
        # for an opened peer and an in-flight one alike
        # — never ledger_unavailable reading as unsent.
        repo = "tiny-terminal/brain"
        real_db = actions._db

        class CommitFails:
            def __init__(self, conn):
                self._conn = conn

            def execute(self, sql, params=()):
                if sql == "COMMIT":
                    raise OSError("commit cannot land")
                return self._conn.execute(sql, params)

            def __getattr__(self, name):
                return getattr(self._conn, name)

        for op, opened in (("1212121212121212", True), ("3434343434343435", False)):
            peer = actions._record_intent(repo, False, "crash", op)
            claim, _ = actions._claim_create_send(repo, False, "crash", op, intent_rowid=peer)
            self.assertEqual(claim, "send")
            if opened:
                actions._record("open-issue", repo, False, 41, title="crash", op=op)
            own = actions._record_intent(repo, False, "crash", op)
            with mock.patch.object(actions, "_db", side_effect=lambda: CommitFails(real_db())):
                claim, claimed = actions._claim_create_send(repo, False, "crash", op,
                                                            intent_rowid=own)
            self.assertEqual(claim, "opened" if opened else "uncertain")
            self.assertTrue(claimed["preparation_retire_failed"])
            if opened:
                self.assertEqual(claimed["number"], 41)

    def test_a_read_only_retirement_blocks_the_overlapping_writer(self):
        # The writer recorded its intent but has not
        # claimed the send. Read-only reconciliation
        # proves the filing unsent and retires the
        # intent by name; the writer's later claim then
        # finds it retired and sends nothing, so the
        # not-sent answer can never be made false. A
        # fresh attempt under the same identity records
        # a fresh intent and sends normally.
        repo = "tiny-terminal/brain"
        op = "5656565656565657"
        writer_intent = actions._record_intent(repo, False, "crash", op)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues", [])
        out = actions.open_issue({"repo": repo, "title": "crash", "body": "steps.",
                                  "op": op, "reconcile_only": True})
        self.assertEqual((out["open_not_sent"], out["reconcile_only"]), (True, True))
        claim, _ = actions._claim_create_send(repo, False, "crash", op,
                                              intent_rowid=writer_intent)
        self.assertEqual(claim, "retired")
        self.assertEqual(self.gh.requests("POST", "/repos/tiny-terminal/brain/issues"), [])
        out = actions.open_issue({"repo": repo, "title": "crash", "body": "steps.", "op": op})
        self.assertEqual(out.get("number"), 41)
        self.assertEqual(len(self.gh.requests("POST", "/repos/tiny-terminal/brain/issues")), 1)

    def test_a_writer_that_claimed_first_keeps_the_retry_uncertain(self):
        # The writer claims its send during the
        # read-only retry's listing — after the
        # retry's first ledger read, before its
        # retirement re-read: the re-read finds the
        # sending marker and answers uncertain, never
        # not-sent, and the writer's intent stays
        # live (no retirement row names it). Claiming
        # before the retry started would let the
        # first lookup answer uncertain without the
        # retirement guard ever running.
        repo = "tiny-terminal/brain"
        op = "7878787878787879"
        writer_intent = actions._record_intent(repo, False, "crash", op)
        claimed: list[str] = []

        def claim_during_listing(seen):
            if not claimed:
                claimed.append(actions._claim_create_send(
                    repo, False, "crash", op, intent_rowid=writer_intent)[0])
            return True

        self.gh.route("GET", "/repos/tiny-terminal/brain/issues", [], when=claim_during_listing)
        out = actions.open_issue({"repo": repo, "title": "crash", "body": "steps.",
                                  "op": op, "reconcile_only": True})
        self.assertEqual(claimed, ["send"])
        self.assertTrue(out["open_uncertain"])
        self.assertEqual([r for r in ledger() if r["verb"] == "open-issue-not-sent"], [])
        self.assertEqual(self.gh.requests("POST", "/repos/tiny-terminal/brain/issues"), [])

    def test_close_recovery_needs_the_sending_row_and_binds_cancellation_to_its_intent(self):
        # A preparation row alone attributes nothing: the
        # close it prepared may have been refused unsent
        # with its cancelling row lost. The sending row
        # makes the intent eligible; a not-sent row
        # cancels only the intent it names, and it does
        # so even when stamped after the cutoff.
        repo = "tiny-terminal/brain"
        with mock.patch.dict(os.environ, {"TEENY_NOW": "1000"}):
            intent_at = actions._record_close_intent(repo, 41, 40)
        self.assertEqual(actions._close_intent_at(repo, 41, 40, 2000), ("none", None, None, None, None, None, None))
        with mock.patch.dict(os.environ, {"TEENY_NOW": "1001"}):
            self.assertTrue(actions._record_close_sending(repo, 41, 40, intent_at))
        # The sending row alone proves only possible
        # dispatch: without a dispatch row the intent
        # attributes no closure yet.
        self.assertEqual(actions._close_intent_at(repo, 41, 40, 2000),
                         ("undispatched", intent_at, None, None, None, None, None))
        with mock.patch.dict(os.environ, {"TEENY_NOW": "1002"}):
            self.assertTrue(actions._record_close_dispatched(repo, 41, 40, intent_at, "ambiguous"))
        # An ambiguous dispatch proves the PATCH went
        # out, never that a standing closure is this
        # send's: recovery restores by replacement
        # instead of reopening on it. Only a confirmed
        # dispatch attributes a closure.
        self.assertEqual(actions._close_intent_at(repo, 41, 40, 2000),
                         ("unattributable", intent_at, None, 1002.0, None, None, None))
        with mock.patch.dict(os.environ, {"TEENY_NOW": "1003"}):
            self.assertTrue(actions._record_close_dispatched(repo, 41, 40, intent_at, "confirmed"))
        self.assertEqual(actions._close_intent_at(repo, 41, 40, 2000),
                         ("found", intent_at, None, 1003.0, None, None, None))
        # A confirmed dispatch carries the close
        # PATCH reply's witness at the writer, so
        # recovery reads the title evidence from
        # the hand's own record; a malformed pair
        # is never recorded.
        with mock.patch.dict(os.environ, {"TEENY_NOW": "1004"}):
            self.assertTrue(actions._record_close_dispatched(
                repo, 41, 40, intent_at, "confirmed",
                witness={"witness_title": "repurposed by an operator",
                         "witness_closed_at": "2026-12-16T12:01:00Z"}))
        self.assertEqual(actions._close_intent_at(repo, 41, 40, 2000),
                         ("found", intent_at, None, 1004.0, None,
                          {"witness_title": "repurposed by an operator",
                           "witness_closed_at": "2026-12-16T12:01:00Z"}, None))
        with mock.patch.dict(os.environ, {"TEENY_NOW": "3000"}):
            actions._record("close-issue-not-sent", repo, False, "41", survivor=40, intent_at=999.0)
        self.assertEqual(actions._close_intent_at(repo, 41, 40, 2000),
                         ("found", intent_at, None, 1004.0, None,
                          {"witness_title": "repurposed by an operator",
                           "witness_closed_at": "2026-12-16T12:01:00Z"}, None))
        with mock.patch.dict(os.environ, {"TEENY_NOW": "3001"}):
            actions._record("close-issue-not-sent", repo, False, "41", survivor=40, intent_at=intent_at)
        self.assertEqual(actions._close_intent_at(repo, 41, 40, 2000), ("none", None, None, None, None, None, None))

    def test_a_scoped_witness_lookup_skips_another_checkpoints_newer_intent(self):
        # A newer undispatched intent from another
        # checkpoint must not mask this
        # checkpoint's confirmed witness in the
        # closed-target lookup: scoped by owner
        # and nonce, the lookup finds this
        # checkpoint's own dispatch; unscoped, the
        # newer intent decides.
        repo = "tiny-terminal/brain"
        nonce = "0123456789abcdef0123456789abcdef"
        with mock.patch.dict(os.environ, {"TEENY_NOW": "1000"}):
            own = actions._record_close_intent(repo, 41, 40, owner="outage-asks", nonce=nonce)
        with mock.patch.dict(os.environ, {"TEENY_NOW": "1001"}):
            self.assertTrue(actions._record_close_sending(repo, 41, 40, own))
        with mock.patch.dict(os.environ, {"TEENY_NOW": "1002"}):
            self.assertTrue(actions._record_close_dispatched(
                repo, 41, 40, own, "confirmed",
                witness={"witness_title": "repurposed by an operator",
                         "witness_closed_at": "2026-12-16T12:01:00Z"}))
        with mock.patch.dict(os.environ, {"TEENY_NOW": "1003"}):
            other = actions._record_close_intent(repo, 41, 40, owner="another-job",
                                                 nonce="fedcba9876543210fedcba9876543210")
        with mock.patch.dict(os.environ, {"TEENY_NOW": "1004"}):
            self.assertTrue(actions._record_close_sending(repo, 41, 40, other))
        scoped = actions._close_intent_at(
            repo, 41, 40, 2000, owner="outage-asks",
            nonce_hash=actions._recovery_nonce_hash(nonce))
        self.assertEqual(scoped[0], "found")
        self.assertEqual(scoped[5], {"witness_title": "repurposed by an operator",
                                     "witness_closed_at": "2026-12-16T12:01:00Z"})
        self.assertEqual(actions._close_intent_at(repo, 41, 40, 2000)[0], "undispatched")
        # Unscoped, an undispatched peer still
        # cannot retire the confirmed repair when
        # the older witness names the standing
        # closure: with the cutoff at that
        # closure's stamp, attribution finds the
        # witnessed dispatch instead of the
        # peer's empty sending row.
        import datetime as _dt
        witness_at = _dt.datetime(2026, 12, 16, 12, 1, tzinfo=_dt.timezone.utc).timestamp()
        unscoped = actions._close_intent_at(repo, 41, 40, witness_at + 300)
        self.assertEqual(unscoped[0], "found")
        self.assertEqual(unscoped[1], own)
        self.assertEqual(unscoped[5], {"witness_title": "repurposed by an operator",
                                       "witness_closed_at": "2026-12-16T12:01:00Z"})

    def test_the_fallback_witness_must_name_the_standing_closure(self):
        # Checkpoint B's witness names an older,
        # already-undone closure; checkpoint A's
        # witness names the closure that stands. A
        # newer undispatched intent blocks the main
        # path, and the fallback must select A's
        # witness — selecting B's would let B's
        # nonce mismatch retire A's repair.
        repo = "tiny-terminal/brain"
        nonce_a = "0123456789abcdef0123456789abcdef"
        with mock.patch.dict(os.environ, {"TEENY_NOW": "1000"}):
            a = actions._record_close_intent(repo, 41, 40, owner="outage-asks", nonce=nonce_a)
        with mock.patch.dict(os.environ, {"TEENY_NOW": "1001"}):
            self.assertTrue(actions._record_close_sending(repo, 41, 40, a))
        with mock.patch.dict(os.environ, {"TEENY_NOW": "1002"}):
            self.assertTrue(actions._record_close_dispatched(
                repo, 41, 40, a, "confirmed",
                witness={"witness_title": "the standing ask",
                         "witness_closed_at": "2026-12-16T12:10:00Z"}))
        with mock.patch.dict(os.environ, {"TEENY_NOW": "1003"}):
            b = actions._record_close_intent(repo, 41, 40, owner="another-job",
                                             nonce="fedcba9876543210fedcba9876543210")
        with mock.patch.dict(os.environ, {"TEENY_NOW": "1004"}):
            self.assertTrue(actions._record_close_sending(repo, 41, 40, b))
        with mock.patch.dict(os.environ, {"TEENY_NOW": "1005"}):
            self.assertTrue(actions._record_close_dispatched(
                repo, 41, 40, b, "confirmed",
                witness={"witness_title": "the standing ask",
                         "witness_closed_at": "2026-12-16T12:01:00Z"}))
        with mock.patch.dict(os.environ, {"TEENY_NOW": "1006"}):
            c = actions._record_close_intent(repo, 41, 40, owner="third-job",
                                             nonce="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa")
        with mock.patch.dict(os.environ, {"TEENY_NOW": "1007"}):
            self.assertTrue(actions._record_close_sending(repo, 41, 40, c))
        import datetime as _dt
        standing = _dt.datetime(2026, 12, 16, 12, 10, tzinfo=_dt.timezone.utc).timestamp()
        got = actions._close_intent_at(repo, 41, 40, standing + 300,
                                       standing_closed_at=standing)
        self.assertEqual(got[0], "found")
        self.assertEqual(got[1], a)
        self.assertEqual(got[5]["witness_closed_at"], "2026-12-16T12:10:00Z")

    def test_the_primary_witness_must_name_the_standing_closure(self):
        # No third, undispatched intent stands in
        # front: the newest eligible intent is
        # checkpoint B's confirmed dispatch, whose
        # witness names its older 12:08 closure.
        # The standing closure is A's 12:10 one, so
        # the primary lookup must skip B's witness
        # and select A's — returning B would let
        # B's nonce mismatch retire A's repair
        # without reopening the target. When the
        # standing closure is B's own 12:08 one,
        # B's exact witness is selected instead,
        # so the caller's nonce check still blocks
        # another checkpoint from reopening it.
        repo = "tiny-terminal/brain"
        nonce_a = "0123456789abcdef0123456789abcdef"
        with mock.patch.dict(os.environ, {"TEENY_NOW": "1000"}):
            a = actions._record_close_intent(repo, 41, 40, owner="outage-asks", nonce=nonce_a)
        with mock.patch.dict(os.environ, {"TEENY_NOW": "1001"}):
            self.assertTrue(actions._record_close_sending(repo, 41, 40, a))
        with mock.patch.dict(os.environ, {"TEENY_NOW": "1002"}):
            self.assertTrue(actions._record_close_dispatched(
                repo, 41, 40, a, "confirmed",
                witness={"witness_title": "the standing ask",
                         "witness_closed_at": "2026-12-16T12:10:00Z"}))
        with mock.patch.dict(os.environ, {"TEENY_NOW": "1003"}):
            b = actions._record_close_intent(repo, 41, 40, owner="another-job",
                                             nonce="fedcba9876543210fedcba9876543210")
        with mock.patch.dict(os.environ, {"TEENY_NOW": "1004"}):
            self.assertTrue(actions._record_close_sending(repo, 41, 40, b))
        with mock.patch.dict(os.environ, {"TEENY_NOW": "1005"}):
            self.assertTrue(actions._record_close_dispatched(
                repo, 41, 40, b, "confirmed",
                witness={"witness_title": "the standing ask",
                         "witness_closed_at": "2026-12-16T12:08:00Z"}))
        import datetime as _dt
        standing = _dt.datetime(2026, 12, 16, 12, 10, tzinfo=_dt.timezone.utc).timestamp()
        got = actions._close_intent_at(repo, 41, 40, standing + 300,
                                       standing_closed_at=standing)
        self.assertEqual(got[0], "found")
        self.assertEqual(got[1], a)
        self.assertEqual(got[5]["witness_closed_at"], "2026-12-16T12:10:00Z")
        older = _dt.datetime(2026, 12, 16, 12, 8, tzinfo=_dt.timezone.utc).timestamp()
        got = actions._close_intent_at(repo, 41, 40, older + 300,
                                       standing_closed_at=older)
        self.assertEqual(got[0], "found")
        self.assertEqual(got[1], b)
        self.assertEqual(got[5]["witness_closed_at"], "2026-12-16T12:08:00Z")
        # Retrieving this checkpoint's own witness
        # is a different question from attributing
        # the standing closure: scoped to A, a
        # successor closure at 12:12 still answers
        # A's 12:10 witness for the successor
        # checks to verify against the event
        # sequence, while the attribution lookup
        # above finds no witness naming 12:12.
        successor = _dt.datetime(2026, 12, 16, 12, 12, tzinfo=_dt.timezone.utc).timestamp()
        got = actions._close_intent_at(repo, 41, 40, successor + 300,
                                       standing_closed_at=successor)
        self.assertEqual(got[0], "none")
        got = actions._close_intent_at(
            repo, 41, 40, successor + 300, owner="outage-asks",
            nonce_hash=actions._recovery_nonce_hash(nonce_a),
            standing_closed_at=successor, require_standing_match=False)
        self.assertEqual(got[0], "found")
        self.assertEqual(got[1], a)
        self.assertEqual(got[5]["witness_closed_at"], "2026-12-16T12:10:00Z")

    def test_a_witness_two_minutes_from_the_standing_closure_is_rejected(self):
        # Both stamps are GitHub's closed_at, so a
        # witness two minutes older than the
        # standing closure names a different,
        # already-undone closure. In the fallback
        # (a newer undispatched intent in front),
        # the newer checkpoint's two-minute-old
        # witness is examined first: a tolerance
        # would select it and let its checkpoint
        # retire the standing repair. Only the
        # exact match selects.
        repo = "tiny-terminal/brain"
        nonce_a = "0123456789abcdef0123456789abcdef"
        with mock.patch.dict(os.environ, {"TEENY_NOW": "1000"}):
            a = actions._record_close_intent(repo, 41, 40, owner="outage-asks", nonce=nonce_a)
        with mock.patch.dict(os.environ, {"TEENY_NOW": "1001"}):
            self.assertTrue(actions._record_close_sending(repo, 41, 40, a))
        with mock.patch.dict(os.environ, {"TEENY_NOW": "1002"}):
            self.assertTrue(actions._record_close_dispatched(
                repo, 41, 40, a, "confirmed",
                witness={"witness_title": "the standing ask",
                         "witness_closed_at": "2026-12-16T12:10:00Z"}))
        with mock.patch.dict(os.environ, {"TEENY_NOW": "1003"}):
            b = actions._record_close_intent(repo, 41, 40, owner="another-job",
                                             nonce="fedcba9876543210fedcba9876543210")
        with mock.patch.dict(os.environ, {"TEENY_NOW": "1004"}):
            self.assertTrue(actions._record_close_sending(repo, 41, 40, b))
        with mock.patch.dict(os.environ, {"TEENY_NOW": "1005"}):
            self.assertTrue(actions._record_close_dispatched(
                repo, 41, 40, b, "confirmed",
                witness={"witness_title": "the standing ask",
                         "witness_closed_at": "2026-12-16T12:08:00Z"}))
        with mock.patch.dict(os.environ, {"TEENY_NOW": "1006"}):
            c = actions._record_close_intent(repo, 41, 40, owner="third-job",
                                             nonce="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa")
        with mock.patch.dict(os.environ, {"TEENY_NOW": "1007"}):
            self.assertTrue(actions._record_close_sending(repo, 41, 40, c))
        import datetime as _dt
        standing = _dt.datetime(2026, 12, 16, 12, 10, tzinfo=_dt.timezone.utc).timestamp()
        got = actions._close_intent_at(repo, 41, 40, standing + 300,
                                       standing_closed_at=standing)
        self.assertEqual(got[0], "found")
        self.assertEqual(got[1], a)
        self.assertEqual(got[5]["witness_closed_at"], "2026-12-16T12:10:00Z")

    def test_a_guard_refusal_still_confirms_a_create_that_landed(self):
        # The guard now refuses the draft, but the
        # earlier attempt under this identity already
        # opened its issue: the refusal blocks every
        # new POST, never the read-only confirmation,
        # so the retry answers with the standing issue
        # instead of stopping at uncertain forever.
        body = {"repo": "tiny-terminal/brain", "title": "t", "body": "b", "op": "9999999999999999"}
        self.assertEqual(actions.open_issue(body)["number"], 41)
        with mock.patch.object(actions, "guarded", side_effect=hand.Refused("held", rule="test")):
            out = actions.open_issue(body)
        self.assertEqual((out["number"], out["already_opened"]), (41, True))
        self.assertEqual(len(self.gh.requests("POST", "/repos/tiny-terminal/brain/issues")), 1)

    def test_a_guard_refusal_with_nothing_sent_still_refuses(self):
        # No record names this identity and no issue
        # stands: the read proves nothing was sent, so
        # the guard's refusal is the answer and no
        # POST goes out under it.
        body = {"repo": "tiny-terminal/brain", "title": "t", "body": "b", "op": "8888888888888888"}
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues", [])
        with mock.patch.object(actions, "guarded", side_effect=hand.Refused("held", rule="test")):
            with self.assertRaises(hand.Refused):
                actions.open_issue(body)
        self.assertEqual(self.gh.requests("POST", "/repos/tiny-terminal/brain/issues"), [])

    def test_a_rehearsal_refuses_the_op_the_live_call_refuses(self):
        self.configure(DRY_RUN="1")
        with self.assertRaises(hand.HandError):
            actions.open_issue({"repo": "tiny-terminal/brain", "title": "t", "body": "b", "op": "not hex!"})

    def test_no_intent_row_no_post(self):
        # When the intent cannot be written, the create is
        # not sent at all: a sent create with no intent row
        # could read back as `no_record` if its completion
        # record were lost too. The answer is the not-sent
        # shape, no POST reaches GitHub, and the lookup
        # truthfully finds no record.
        with mock.patch.object(actions, "_claim_create_send", return_value=("ledger_unavailable", {})):
            out = actions.open_issue({"repo": "tiny-terminal/brain", "title": "t [oa:ffffffffffffffff]",
                                      "body": "b"})
        self.assertEqual((out["open_not_sent"], out["ledger_unavailable"]), (True, True))
        self.assertEqual(self.gh.requests("POST", "/repos/tiny-terminal/brain/issues"), [])
        self.assertEqual(actions.create_outcome(
            {"repo": "tiny-terminal/brain", "nonce": "ffffffffffffffff"})["outcome"], "no_record")

    def test_no_intent_row_no_post_elsewhere_either(self):
        # The external path holds the same rule inside its
        # lock, after the cap and policy reads: no intent,
        # no POST, the not-sent answer.
        self.external_issue()
        with mock.patch.object(actions, "_claim_create_send", return_value=("ledger_unavailable", {})):
            out = actions.open_issue({"repo": "a/b", "title": "t [oa:1111111111111111]", "body": "b"})
        self.assertEqual((out["open_not_sent"], out["ledger_unavailable"], out["external"]), (True, True, True))
        self.assertEqual(self.gh.requests("POST", "/repos/a/b/issues"), [])

    def test_a_create_whose_intent_write_outlasts_its_deadline_is_not_sent(self):
        # The intent write can wait on other writers: it
        # starts before the deadline and lands after it.
        # The POST is the hand's to initiate, so the
        # deadline is rechecked after the intent lands —
        # no POST goes out on expired evidence, and the
        # not-sent row after the intent still proves the
        # create unsent to a caller whose answer was lost.
        import os

        real = actions._claim_create_send

        def slow_claim(*args, **kwargs):
            claimed = real(*args, **kwargs)
            os.environ["TEENY_NOW"] = str(T0 + 3600)
            return claimed

        self.addCleanup(os.environ.__setitem__, "TEENY_NOW", str(T0))
        with mock.patch.object(actions, "_claim_create_send", side_effect=slow_claim):
            out = actions.open_issue({"repo": "tiny-terminal/brain", "title": "t [oa:2222222222222222]",
                                      "body": "b", "not_after": "2026-09-14T07:15:00Z"})
        self.assertEqual((out["open_not_sent"], out["deadline_passed"]), (True, True))
        self.assertEqual(self.gh.requests("POST", "/repos/tiny-terminal/brain/issues"), [])
        # The claim is the intent write now: it lands
        # the intent and its sending marker in one
        # transaction, the deadline recheck after it
        # settles that marker by name, and the named
        # not-sent row still proves the create unsent.
        self.assertEqual([r["verb"] for r in ledger()],
                         ["open-issue-intent", "open-issue-sending", "open-issue-not-sent"])
        self.assertEqual(actions.create_outcome(
            {"repo": "tiny-terminal/brain", "nonce": "2222222222222222"})["outcome"], "not_sent")

    def test_a_create_elsewhere_whose_intent_write_outlasts_its_deadline_is_not_sent(self):
        # The external path rechecks inside its lock the
        # same way: a slow intent write past the deadline
        # sends no POST to somebody else's repository.
        import os

        self.external_issue()
        real = actions._claim_create_send

        def slow_claim(*args, **kwargs):
            claimed = real(*args, **kwargs)
            os.environ["TEENY_NOW"] = str(T0 + 3600)
            return claimed

        self.addCleanup(os.environ.__setitem__, "TEENY_NOW", str(T0))
        with mock.patch.object(actions, "_claim_create_send", side_effect=slow_claim):
            out = actions.open_issue({"repo": "a/b", "title": "t [oa:3333333333333333]", "body": "b",
                                      "not_after": "2026-09-14T07:15:00Z"})
        self.assertEqual((out["open_not_sent"], out["deadline_passed"], out["external"]), (True, True, True))
        self.assertEqual(self.gh.requests("POST", "/repos/a/b/issues"), [])

    def test_an_issue_opens_even_when_the_cache_cannot_be_forgotten(self):
        # The issue is already open on GitHub when the cache is
        # invalidated; a store that cannot be written must not
        # fail the call or lose the ledger line.
        from unittest import mock

        from teeny_hands.gh import cache as gh_cache

        with mock.patch.object(gh_cache, "forget", side_effect=OSError("disk gone")):
            out = actions.open_issue({"repo": "tiny-terminal/brain", "title": "t", "body": "b"})
        self.assertEqual(out["number"], 41)
        self.assertEqual([(r["verb"], r["ref"]) for r in ledger()],
                         [("open-issue-intent", None), ("open-issue", "41")])

    def test_labels_are_added_once_the_issue_is_open_and_a_refused_one_never_fails_it(self):
        self.gh.route("POST", "/repos/tiny-terminal/brain/issues/41/labels", [{"name": "help wanted"}])
        out = actions.open_issue({"repo": "tiny-terminal/brain", "title": "t", "body": "b", "labels": ["help wanted"]})
        self.assertEqual((out["number"], out["labelled"]), (41, ["help wanted"]))
        self.assertEqual(self.gh.requests("POST", "/repos/tiny-terminal/brain/issues")[0].json(), {"title": "t", "body": "b"})
        self.assertEqual(self.gh.requests("POST", "/repos/tiny-terminal/brain/issues/41/labels")[0].json(),
                         {"labels": ["help wanted"]})
        self.gh.route("POST", "/repos/tiny-terminal/brain/issues/41/labels", {"message": "Validation Failed"}, status=422)
        out = actions.open_issue({"repo": "tiny-terminal/brain", "title": "t", "body": "b", "labels": ["nope"]})
        self.assertEqual((out["number"], out["labelled"]), (41, []))
        with self.assertRaises(hand.HandError):
            actions.open_issue({"repo": "tiny-terminal/brain", "title": "t", "body": "b", "labels": "help wanted"})

    # --- issues on other people's projects (docs/mind.md, "Reach") -----------------------------

    def external_issue(self, open_issues: int | None = 0, **settings) -> None:
        self.configure(GH_MAX_EXTERNAL_ISSUES_PER_DAY="2", **settings)
        self.gh.route("POST", "/repos/a/b/issues", {"number": 7, "html_url": "u"}, status=201)
        if open_issues is not None:
            self.gh.route("GET", "/search/issues", {"total_count": open_issues, "items": []})

    def test_five_issues_elsewhere_a_day_by_default_each_disclosed_and_the_sixth_refused(self):
        """The operator, 2026-11-24: "allow 5 external prs and issues"."""
        self.gh.route("GET", "/search/issues", {"total_count": 0, "items": []})
        for n in range(1, 7):
            self.gh.route("POST", f"/repos/o{n}/p/issues", {"number": n, "html_url": f"u{n}"}, status=201)
        for n in range(1, 6):
            actions.open_issue({"repo": f"o{n}/p", "title": "crash", "body": "steps."})
            self.assertEqual(self.gh.requests("POST", f"/repos/o{n}/p/issues")[0].json()["body"],
                             "steps.\n\n" + actions.DISCLOSURE)
        with self.assertRaises(hand.Refused) as caught:
            actions.open_issue({"repo": "o6/p", "title": "crash", "body": "steps."})
        self.assertEqual(caught.exception.detail["rule"], "daily_cap")
        self.assertIn("5", caught.exception.reason)
        self.assertEqual(self.gh.requests("POST", "/repos/o6/p/issues"), [])
        self.assertEqual(actions.max_external_issues(), 5)

    def test_zero_turns_issues_elsewhere_off_and_says_which_setting(self):
        self.gh.route("POST", "/repos/a/b/issues", {"number": 7, "html_url": "u"}, status=201)
        self.configure(GH_MAX_EXTERNAL_ISSUES_PER_DAY="0")
        with self.assertRaises(hand.Refused) as caught:
            actions.open_issue({"repo": "a/b", "title": "t", "body": "b"})
        self.assertEqual(caught.exception.detail["rule"], "off")
        self.assertIn("GH_MAX_EXTERNAL_ISSUES_PER_DAY=0", caught.exception.reason)
        self.assertEqual(self.gh.writes(), [])
        self.configure(GH_MAX_EXTERNAL_ISSUES_PER_DAY="nope")
        self.assertEqual(actions.max_external_issues(), 5)

    def test_an_issue_elsewhere_says_what_opened_it(self):
        self.external_issue()
        out = actions.open_issue({"repo": "a/b", "title": "crash on empty input", "body": "steps: run it with no file."})
        self.assertEqual((out["opened_issue"], out["number"], out["external"]), ("a/b", 7, True))
        sent = self.gh.requests("POST", "/repos/a/b/issues")[0].json()
        self.assertEqual(sent["body"], "steps: run it with no file.\n\n" + actions.DISCLOSURE)
        self.assertEqual([(r["verb"], r["external"], r["ref"]) for r in ledger()],
                         [("open-issue-intent", 1, None), ("open-issue-allowance", 1, None),
                          ("open-issue", 1, "7")])

    def test_an_issue_elsewhere_is_held_to_the_days_cap_and_one_open_per_project(self):
        self.external_issue()
        actions.open_issue({"repo": "a/b", "title": "t", "body": "b"})
        self.gh.route("POST", "/repos/c/d/issues", {"number": 8, "html_url": "u"}, status=201)
        actions.open_issue({"repo": "c/d", "title": "t", "body": "b"})
        self.gh.route("POST", "/repos/e/f/issues", {"number": 9, "html_url": "u"}, status=201)
        with self.assertRaises(hand.Refused) as caught:
            actions.open_issue({"repo": "e/f", "title": "t", "body": "b"})
        self.assertEqual(caught.exception.detail["rule"], "daily_cap")
        self.assertEqual(self.gh.requests("POST", "/repos/e/f/issues"), [])

    def test_an_issue_elsewhere_waits_for_the_pr_lock_so_the_cap_cannot_be_raced(self):
        import threading
        import time

        self.external_issue()
        done = threading.Event()
        errors: list[BaseException] = []

        def run() -> None:
            try:
                actions.open_issue({"repo": "a/b", "title": "t", "body": "b"})
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)
            finally:
                done.set()

        with hand.lock("gh-pr"):
            worker = threading.Thread(target=run)
            worker.start()
            time.sleep(0.6)
            self.assertFalse(done.is_set())
            self.assertEqual(self.gh.requests("POST", "/repos/a/b/issues"), [])
        worker.join(10)
        self.assertEqual(errors, [])
        self.assertEqual(len(self.gh.requests("POST", "/repos/a/b/issues")), 1)

    def test_an_incomplete_search_does_not_prove_there_is_no_open_issue(self):
        self.external_issue(open_issues=None)
        self.gh.route("GET", "/search/issues", {"total_count": 0, "incomplete_results": True, "items": []})
        with self.assertRaises(hand.Refused) as caught:
            actions.open_issue({"repo": "a/b", "title": "t", "body": "b"})
        self.assertEqual(caught.exception.detail["rule"], "open_issue")
        self.assertEqual(self.gh.requests("POST", "/repos/a/b/issues"), [])

    def test_a_second_open_issue_in_one_project_waits(self):
        self.external_issue(open_issues=None)
        self.gh.route("GET", "/search/issues", {"total_count": 1, "items": []},
                      when=lambda seen: seen.query.get("q", "").startswith("repo:a/b ") and "type:issue" in seen.query["q"])
        with self.assertRaises(hand.Refused) as caught:
            actions.open_issue({"repo": "a/b", "title": "t", "body": "b"})
        self.assertEqual(caught.exception.detail["rule"], "open_issue")
        self.assertEqual(self.gh.requests("POST", "/repos/a/b/issues"), [])

    def test_no_issue_where_ai_is_not_welcome(self):
        self.external_issue()
        self.file("a/b", "CONTRIBUTING.md", "We do not accept AI-generated contributions.")
        with self.assertRaises(hand.Refused) as caught:
            actions.open_issue({"repo": "a/b", "title": "t", "body": "b"})
        self.assertEqual(caught.exception.detail["rule"], "contributing")

    def test_an_issue_elsewhere_passes_the_guard_and_takes_no_labels(self):
        self.external_issue()
        with self.assertRaises(hand.Refused) as caught:
            actions.open_issue({"repo": "a/b", "title": "t", "body": "what a retard"})
        self.assertEqual(caught.exception.reason, "held")
        actions.open_issue({"repo": "a/b", "title": "t", "body": "b", "labels": ["bug"]})
        self.assertEqual([r.path for r in self.gh.writes()], ["/repos/a/b/issues"])

    def test_a_rehearsed_issue_elsewhere_asks_github_nothing(self):
        self.external_issue(DRY_RUN="1", GITHUB_TOKEN=None)
        out = actions.open_issue({"repo": "a/b", "title": "t", "body": "b"})
        self.assertEqual((out["dry_run"], out["would_open_issue"]), (True, "a/b"))
        self.assertTrue(out["body"].endswith(actions.DISCLOSURE))
        self.assertEqual(self.gh.seen, [])

    def test_open_issue_dry_run_writes_nothing(self):
        self.configure(DRY_RUN="1", GITHUB_TOKEN=None)
        out = actions.open_issue({"repo": "tiny-terminal/brain", "title": "t", "body": "b"})
        self.assertEqual((out["dry_run"], out["would_open_issue"]), (True, "tiny-terminal/brain"))
        self.assertEqual(self.gh.seen, [])
        self.assertEqual(ledger(), [])

    def test_a_held_issue_opens_nothing(self):
        with self.assertRaises(hand.Refused) as caught:
            actions.open_issue({"repo": "tiny-terminal/brain", "title": "t", "body": "what a retard"})
        self.assertEqual(caught.exception.reason, "held")
        self.assertEqual(self.gh.seen, [])

    def test_an_operator_script_may_open_and_close_without_the_judge(self):
        # The judge on and no core to ask: it fails closed, so a judged
        # issue is held, and an unjudged one (the health alarm's) goes.
        self.configure(SAFETY_JUDGE="1")
        issue = {"repo": "tiny-terminal/brain", "title": "t", "body": "b"}
        with self.assertRaises(hand.Refused):
            actions.open_issue(issue)
        self.assertEqual(actions.open_issue(issue, judge=False)["number"], 41)
        with self.assertRaises(hand.Refused):
            actions.close_issue({"repo": "tiny-terminal/brain", "number": 41, "comment": "c"})
        actions.close_issue({"repo": "tiny-terminal/brain", "number": 41, "comment": "c"}, judge=False)
        self.assertEqual(len(self.gh.requests("PATCH", "/repos/tiny-terminal/brain/issues/41")), 1)

    def test_closes_an_own_issue_with_a_last_comment(self):
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41, "comment": "back — all good."})
        self.assertEqual((out["closed_issue"], out["number"]), ("tiny-terminal/brain", 41))
        self.assertEqual(self.gh.requests("POST", "/repos/tiny-terminal/brain/issues/41/comments")[0].json(),
                         {"body": "back, all good."})
        self.assertEqual(self.gh.requests("PATCH", "/repos/tiny-terminal/brain/issues/41")[0].json(),
                         {"state": "closed", "state_reason": "completed"})
        self.assertEqual([r["verb"] for r in ledger()], ["comment", "close-issue"])

    def test_an_ordinary_close_with_an_empty_reply_needs_a_readback(self):
        # The PATCH answers success with no state:
        # the close counts only once a separate
        # read-back shows it closed, and the
        # read-back's title never rides the answer
        # as the PATCH witness.
        self.gh.route("PATCH", "/repos/tiny-terminal/brain/issues/41", {})
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41",
                      {"number": 41, "state": "closed", "title": "a later title",
                       "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                       "created_at": "2026-09-14T06:59:00Z",
                       "closed_at": "2026-09-14T07:01:00Z",
                       "html_url": "u41", "body": "b"})
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41})
        self.assertEqual(out["closed_issue"], "tiny-terminal/brain")
        self.assertEqual(out["confirmed_by_readback"], True)
        # No PATCH witness rides the answer at
        # all: the fields are absent, not nulled,
        # so no caller can mistake them for one.
        self.assertNotIn("closed_title", out)
        self.assertNotIn("closed_at", out)
        self.assertEqual([r["verb"] for r in ledger()], ["close-issue"])

    def test_a_patch_reply_without_a_closed_state_witnesses_no_title(self):
        # The PATCH reply carries the expected
        # title but no state; the read-back
        # confirms the closure under another
        # title. The reply's title must not ride
        # the answer as a witness the PATCH never
        # confirmed closed.
        self.gh.route("PATCH", "/repos/tiny-terminal/brain/issues/41",
                      {"number": 41, "title": "the expected title",
                       "closed_at": "2026-09-14T07:01:00Z", "html_url": "u41"})
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41",
                      {"number": 41, "state": "closed", "title": "a later title",
                       "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                       "created_at": "2026-09-14T06:59:00Z",
                       "closed_at": "2026-09-14T07:01:00Z",
                       "html_url": "u41", "body": "b"})
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41})
        self.assertEqual(out["closed_issue"], "tiny-terminal/brain")
        self.assertEqual(out["confirmed_by_readback"], True)
        self.assertNotIn("closed_title", out)
        self.assertNotIn("closed_at", out)

    def test_an_unconfirmed_ordinary_close_records_nothing_and_keeps_its_comment(self):
        # The PATCH reply names no state and the
        # read-back still shows the issue open:
        # no completion is recorded, and the
        # comment already posted stays progress
        # for the retry instead of posting twice.
        self.gh.route("PATCH", "/repos/tiny-terminal/brain/issues/41", {})
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41",
                      {"number": 41, "state": "open", "title": "t",
                       "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                       "created_at": "2026-09-14T06:59:00Z", "html_url": "u41", "body": "b"})
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41,
                                   "comment": "back — all good."})
        self.assertEqual(out["close_unconfirmed"], True)
        self.assertNotIn("closed_issue", out)
        self.assertEqual(out["comment_posted"], True)
        self.assertEqual([r["verb"] for r in ledger()], ["comment"])
        self.gh.route("PATCH", "/repos/tiny-terminal/brain/issues/41",
                      {"number": 41, "state": "closed", "html_url": "u"})
        retry = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41,
                                     "comment": "back — all good."})
        self.assertEqual(retry["closed_issue"], "tiny-terminal/brain")
        self.assertEqual(len(self.gh.requests("POST", "/repos/tiny-terminal/brain/issues/41/comments")), 1)

    def standing(self, number, state="open", closed_by="tiny-terminal"):
        self.me()
        closed = state == "closed"
        self.gh.route("GET", f"/repos/tiny-terminal/brain/issues/{number}",
                      {"number": number, "state": state, "title": "the standing ask",
                       "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                       "created_at": "2026-12-16T11:59:00Z",
                       "closed_at": "2026-12-16T12:01:00Z" if closed else None,
                       "closed_by": {"login": closed_by} if closed else None,
                       "html_url": f"u{number}", "body": "b"})

    def tracked(self, number, title="the duplicate"):
        """An issue whose GET reflects its PATCHes: the close
        route matches only `state: closed`, the reopen route
        only `state: open`, and each writes the state and
        close timestamps the next GET answers. A reopen that
        changes nothing therefore fails the hand's
        confirmation instead of passing on a static open GET."""
        box = {"state": "open", "updated_at": "2026-12-16T12:00:00Z", "closed_at": None}
        path = f"/repos/tiny-terminal/brain/issues/{number}"

        def view(state, updated_at, closed_at):
            # The view carries the title the issue
            # stands under now: a retitle a route
            # landed in the box is what a real
            # reply would carry too.
            return {"number": number, "state": state, "title": box.get("title", title),
                    "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                    "created_at": "2026-12-16T11:59:00Z", "updated_at": updated_at,
                    "closed_at": closed_at, "html_url": f"u{number}", "body": "b"}

        self.gh.route("GET", path, view("open", "2026-12-16T12:00:00Z", None))
        self.gh.route("GET", path, view("closed", "2026-12-16T12:01:00Z", "2026-12-16T12:01:00Z"),
                      when=lambda seen: box["state"] == "closed")
        self.gh.route("GET", path, view("open", "2026-12-16T12:02:00Z", None),
                      when=lambda seen: box["state"] == "open" and box["updated_at"].endswith("12:02:00Z"))
        # The event history the tracked PATCHes
        # made: the close at 12:01, and the reopen
        # at 12:02 once it lands.
        self.gh.route("GET", f"{path}/events",
                      [{"event": "closed", "created_at": "2026-12-16T12:01:00Z"}],
                      when=lambda seen: box["state"] == "closed")
        self.gh.route("GET", f"{path}/events",
                      [{"event": "closed", "created_at": "2026-12-16T12:01:00Z"},
                       {"event": "reopened", "created_at": "2026-12-16T12:02:00Z"}],
                      when=lambda seen: box["state"] == "open" and box["updated_at"].endswith("12:02:00Z"))

        def close_lands(seen):
            if seen.json().get("state") != "closed":
                return False
            box.update(state="closed", updated_at="2026-12-16T12:01:00Z",
                       closed_at="2026-12-16T12:01:00Z")
            return True

        def open_lands(seen):
            if seen.json().get("state") != "open":
                return False
            box.update(state="open", updated_at="2026-12-16T12:02:00Z", closed_at=None)
            return True

        self.gh.route("PATCH", path, view("open", "2026-12-16T12:02:00Z", None), when=open_lands)
        self.gh.route("PATCH", path, view("closed", "2026-12-16T12:01:00Z", "2026-12-16T12:01:00Z"),
                      when=close_lands)
        return box

    def test_malformed_labels_do_not_mask_a_confirmed_close(self):
        # A PATCH reply confirming the close but
        # carrying `labels: 7` must not raise in
        # the projection: the close is recorded.
        from teeny_hands.gh.client import to_issue
        self.assertEqual(to_issue({"number": 41, "state": "closed", "labels": 7})["labels"], [])
        self.assertEqual(to_issue({"number": 41, "state": "closed",
                                   "labels": [{"name": "x"}, "junk"]})["labels"], ["x"])

    def test_a_close_naming_a_survivor_checks_it_is_still_open(self):
        # A duplicate closes in favour of the ask that stands:
        # the survivor is read back at close time, and while it
        # is open the close goes ahead with its comment.
        self.tracked(41)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/40",
                      {"number": 40, "state": "open", "title": "the standing ask",
                       "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                       "created_at": "2026-12-16T11:59:00Z", "html_url": "u40", "body": "b"})
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41,
                                   "survivor": 40, "close_not_before": "2026-12-16T12:00:00Z", "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "expect_title_prefix": "the ", "expect_creator": "tiny-terminal", "comment": "duplicate of #40"})
        self.assertEqual((out["closed_issue"], out["number"]), ("tiny-terminal/brain", 41))
        # Read back before the close, after it, and after the
        # comment: the comment is posted only with the survivor
        # verified open on both sides of it.
        self.assertEqual(len(self.gh.requests("GET", "/repos/tiny-terminal/brain/issues/40")), 3)
        self.assertEqual(len(self.gh.requests("PATCH", "/repos/tiny-terminal/brain/issues/41")), 1)

    def test_a_closed_survivor_stops_the_close_before_any_comment(self):
        # The survivor closed after the caller listed it: the
        # issue named for closing stands instead — no comment
        # points at the closed survivor and nothing closes.
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/40",
                      {"number": 40, "state": "closed", "title": "the standing ask",
                       "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                       "created_at": "2026-12-16T11:59:00Z", "html_url": "u40", "body": "b"})
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41,
                                   "survivor": 40, "close_not_before": "2026-12-16T12:00:00Z", "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "expect_title_prefix": "the ", "expect_creator": "tiny-terminal", "comment": "duplicate of #40"})
        self.assertEqual((out["survivor_closed"], out["number"], out["survivor"]), (True, 41, 40))
        self.assertEqual(self.gh.requests("POST"), [])
        self.assertEqual(self.gh.requests("PATCH"), [])
        self.assertEqual(ledger(), [])

    def test_a_survivor_closing_after_the_close_reopens_the_duplicate(self):
        # The survivor is open at the pre-close read and closed
        # by the time the close lands: the close is undone, the
        # duplicate reopens saying why, and the duplicate
        # comment pointing at the survivor is never posted.
        survivor = {"number": 40, "state": "open", "title": "the standing ask",
                    "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                    "created_at": "2026-12-16T11:59:00Z", "html_url": "u40", "body": "b"}
        closed = dict(survivor, state="closed")
        box = self.tracked(41)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/40", survivor)
        # Newest route wins: once the close PATCH lands, the
        # survivor reads closed.
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/40", closed,
                      when=lambda seen: box["state"] == "closed")
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41,
                                   "survivor": 40, "close_not_before": "2026-12-16T12:00:00Z", "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "expect_title_prefix": "the ", "expect_creator": "tiny-terminal", "comment": "duplicate of #40"})
        self.assertEqual((out["survivor_closed"], out["reopened"], out["number"]), (True, True, 41))
        patches = [r.json() for r in self.gh.requests("PATCH", "/repos/tiny-terminal/brain/issues/41")]
        self.assertEqual(patches, [{"state": "closed", "state_reason": "completed"}, {"state": "open"}])
        comments = [r.json()["body"] for r in self.gh.requests("POST", "/repos/tiny-terminal/brain/issues/41/comments")]
        self.assertEqual(len(comments), 1)
        self.assertIn("#40 was closed while this duplicate was being closed", comments[0])
        self.assertEqual([r["verb"] for r in ledger()], ["close-issue-intent", "close-issue-sending", "close-issue-dispatched", "reopen-issue", "comment"])

    def test_a_closure_replaced_before_the_reopen_patch_is_restored(self):
        # The survivor closes after the close, so
        # the undo reopens the duplicate — but an
        # operator reopened and reclosed it between
        # the binding read and the reopen PATCH,
        # under the same title. The PATCH opened
        # the operator's newer closure, not this
        # verb's: the event sequence proves the
        # replacement, so the undo closes it back
        # and hands off instead of claiming the
        # repair.
        survivor = {"number": 40, "state": "open", "title": "the standing ask",
                    "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                    "created_at": "2026-12-16T11:59:00Z", "html_url": "u40", "body": "b"}
        box = self.tracked(41)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/40", survivor)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/40",
                      dict(survivor, state="closed"),
                      when=lambda seen: box["state"] == "closed")

        def operator_replaced(seen):
            if seen.json().get("state") != "open":
                return False
            # The operator's reopen and reclose
            # landed after the binding read; this
            # PATCH then opens their closure.
            box.update(state="open", updated_at="2026-12-16T12:02:00Z", closed_at=None,
                       operator_closed_at="2026-12-16T12:01:30Z")
            return True

        self.gh.route("PATCH", "/repos/tiny-terminal/brain/issues/41",
                      {"number": 41, "state": "open", "title": "the duplicate",
                       "user": {"login": "tiny-terminal"}, "updated_at": "2026-12-16T12:02:00Z",
                       "closed_at": None, "html_url": "u41"},
                      when=operator_replaced)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41/events",
                      [{"event": "closed", "created_at": "2026-12-16T12:01:00Z"},
                       {"event": "reopened", "created_at": "2026-12-16T12:01:20Z"},
                       {"event": "closed", "created_at": "2026-12-16T12:01:30Z"},
                       {"event": "reopened", "created_at": "2026-12-16T12:02:00Z"}],
                      when=lambda seen: box.get("operator_closed_at") is not None)
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41,
                                   "survivor": 40, "close_not_before": "2026-12-16T12:00:00Z", "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "expect_title_prefix": "the ", "expect_creator": "tiny-terminal", "comment": "duplicate of #40"})
        self.assertEqual((out["survivor_closed"], out["reopened"], out["undo_unconfirmed"],
                          out["operator_handoff"], out["reclosed"]),
                         (True, True, True, True, True))
        patches = [r.json() for r in self.gh.requests("PATCH", "/repos/tiny-terminal/brain/issues/41")]
        self.assertEqual(patches, [{"state": "closed", "state_reason": "completed"},
                                   {"state": "open"},
                                   {"state": "closed", "state_reason": "completed"}])
        self.assertEqual(box["state"], "closed")

    def test_a_retitle_after_the_reopen_reply_keeps_the_replaced_issue(self):
        # As the replaced-closure restore above, but
        # the operator retitles the reopened issue
        # while the event history is being read: the
        # open state no longer stands under the
        # reopen witness (its title and update
        # stamp), so the compensating close must
        # not land on the retitled issue — the undo
        # hands off instead.
        survivor = {"number": 40, "state": "open", "title": "the standing ask",
                    "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                    "created_at": "2026-12-16T11:59:00Z", "html_url": "u40", "body": "b"}
        box = self.tracked(41)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/40", survivor)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/40",
                      dict(survivor, state="closed"),
                      when=lambda seen: box["state"] == "closed")

        def operator_replaced(seen):
            if seen.json().get("state") != "open":
                return False
            box.update(state="open", updated_at="2026-12-16T12:02:00Z", closed_at=None,
                       operator_closed_at="2026-12-16T12:01:30Z", retitled=True)
            return True

        self.gh.route("PATCH", "/repos/tiny-terminal/brain/issues/41",
                      {"number": 41, "state": "open", "title": "the duplicate",
                       "user": {"login": "tiny-terminal"}, "updated_at": "2026-12-16T12:02:00Z",
                       "closed_at": None, "html_url": "u41"},
                      when=operator_replaced)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41/events",
                      [{"event": "closed", "created_at": "2026-12-16T12:01:00Z"},
                       {"event": "reopened", "created_at": "2026-12-16T12:01:20Z"},
                       {"event": "closed", "created_at": "2026-12-16T12:01:30Z"},
                       {"event": "reopened", "created_at": "2026-12-16T12:02:00Z"}],
                      when=lambda seen: box.get("operator_closed_at") is not None)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41",
                      {"number": 41, "state": "open", "title": "the retitled duplicate",
                       "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                       "created_at": "2026-12-16T11:59:00Z",
                       "updated_at": "2026-12-16T12:02:30Z",
                       "closed_at": None, "html_url": "u41", "body": "b"},
                      when=lambda seen: box.get("retitled"))
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41,
                                   "survivor": 40, "close_not_before": "2026-12-16T12:00:00Z", "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "expect_title_prefix": "the ", "expect_creator": "tiny-terminal", "comment": "duplicate of #40"})
        self.assertEqual((out["survivor_closed"], out["reopened"], out["undo_unconfirmed"],
                          out["operator_handoff"], out.get("target_state")),
                         (True, True, True, True, "open"))
        self.assertNotIn("reclosed", out)
        patches = [r.json() for r in self.gh.requests("PATCH", "/repos/tiny-terminal/brain/issues/41")]
        self.assertEqual(patches, [{"state": "closed", "state_reason": "completed"},
                                   {"state": "open"}])
        self.assertEqual(box["state"], "open")

    def test_ambiguous_reopen_events_hand_off_without_a_compensating_close(self):
        # The hand closes at 12:01:00 and reopens
        # at 12:02:00; an operator closes at
        # 12:02:00 and reopens at 12:02:01. Both
        # reopen events sit within a second of the
        # PATCH stamp, so timestamp proximity alone
        # cannot say which reopen the PATCH made:
        # picking the last would call the operator's
        # reopen "replaced" and close the
        # operator-open issue. The ambiguous match
        # hands off with no compensating close.
        survivor = {"number": 40, "state": "open", "title": "the standing ask",
                    "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                    "created_at": "2026-12-16T11:59:00Z", "html_url": "u40", "body": "b"}
        box = self.tracked(41)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/40", survivor)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/40",
                      dict(survivor, state="closed"),
                      when=lambda seen: box["state"] == "closed")

        def reopen_lands(seen):
            if seen.json().get("state") != "open":
                return False
            box.update(state="open", updated_at="2026-12-16T12:02:00Z", closed_at=None,
                       operator_reopened_at="2026-12-16T12:02:01Z")
            return True

        self.gh.route("PATCH", "/repos/tiny-terminal/brain/issues/41",
                      {"number": 41, "state": "open", "title": "the duplicate",
                       "user": {"login": "tiny-terminal"}, "updated_at": "2026-12-16T12:02:00Z",
                       "closed_at": None, "html_url": "u41"},
                      when=reopen_lands)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41/events",
                      [{"event": "closed", "created_at": "2026-12-16T12:01:00Z"},
                       {"event": "reopened", "created_at": "2026-12-16T12:02:00Z"},
                       {"event": "closed", "created_at": "2026-12-16T12:02:00Z"},
                       {"event": "reopened", "created_at": "2026-12-16T12:02:01Z"}],
                      when=lambda seen: box.get("operator_reopened_at") is not None)
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41,
                                   "survivor": 40, "close_not_before": "2026-12-16T12:00:00Z", "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "expect_title_prefix": "the ", "expect_creator": "tiny-terminal", "comment": "duplicate of #40"})
        self.assertEqual((out["survivor_closed"], out["reopened"], out["undo_unconfirmed"],
                          out["operator_handoff"], out.get("target_state")),
                         (True, True, True, True, "open"))
        self.assertNotIn("reclosed", out)
        patches = [r.json() for r in self.gh.requests("PATCH", "/repos/tiny-terminal/brain/issues/41")]
        self.assertEqual(patches, [{"state": "closed", "state_reason": "completed"},
                                   {"state": "open"}])
        self.assertEqual(box["state"], "open")

    def test_an_operator_reopen_after_the_restore_read_is_left_open(self):
        # The replaced-closure restore reads the
        # issue standing open under the reopen
        # witness, but an operator closes and
        # reopens it after that matching read and
        # before the compensating close lands.
        # The close by number would close the
        # operator's newer open state and report
        # it reclosed: the landed close must be
        # attributed against the event sequence,
        # and an intervening reopen means the
        # operator's open state is restored and
        # handed off instead.
        survivor = {"number": 40, "state": "open", "title": "the standing ask",
                    "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                    "created_at": "2026-12-16T11:59:00Z", "html_url": "u40", "body": "b"}
        box = self.tracked(41)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/40", survivor)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/40",
                      dict(survivor, state="closed"),
                      when=lambda seen: box["state"] == "closed")

        def operator_replaced(seen):
            if seen.json().get("state") != "open":
                return False
            box.update(state="open", updated_at="2026-12-16T12:02:00Z", closed_at=None,
                       operator_closed_at="2026-12-16T12:01:30Z")
            return True

        self.gh.route("PATCH", "/repos/tiny-terminal/brain/issues/41",
                      {"number": 41, "state": "open", "title": "the duplicate",
                       "user": {"login": "tiny-terminal"}, "updated_at": "2026-12-16T12:02:00Z",
                       "closed_at": None, "html_url": "u41"},
                      when=operator_replaced)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41/events",
                      [{"event": "closed", "created_at": "2026-12-16T12:01:00Z"},
                       {"event": "reopened", "created_at": "2026-12-16T12:01:20Z"},
                       {"event": "closed", "created_at": "2026-12-16T12:01:30Z"},
                       {"event": "reopened", "created_at": "2026-12-16T12:02:00Z"}],
                      when=lambda seen: box.get("operator_closed_at") is not None)

        def restore_close_raced(seen):
            if seen.json().get("state") != "closed":
                return False
            if not box.get("operator_closed_at") or box.get("restore_close_seen"):
                return False
            # The operator closed at 12:02:05 and
            # reopened at 12:02:10, after the
            # matching read; this close lands on
            # their open state at 12:02:15.
            box.update(state="closed", updated_at="2026-12-16T12:02:15Z",
                       closed_at="2026-12-16T12:02:15Z", restore_close_seen=True,
                       operator_reopened_after=True)
            return True

        self.gh.route("PATCH", "/repos/tiny-terminal/brain/issues/41",
                      {"number": 41, "state": "closed", "title": "the duplicate",
                       "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                       "created_at": "2026-12-16T11:59:00Z",
                       "updated_at": "2026-12-16T12:02:15Z",
                       "closed_at": "2026-12-16T12:02:15Z", "html_url": "u41", "body": "b"},
                      when=restore_close_raced)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41/events",
                      [{"event": "closed", "created_at": "2026-12-16T12:01:00Z"},
                       {"event": "reopened", "created_at": "2026-12-16T12:01:20Z"},
                       {"event": "closed", "created_at": "2026-12-16T12:01:30Z"},
                       {"event": "reopened", "created_at": "2026-12-16T12:02:00Z"},
                       {"event": "closed", "created_at": "2026-12-16T12:02:05Z"},
                       {"event": "reopened", "created_at": "2026-12-16T12:02:10Z"},
                       {"event": "closed", "created_at": "2026-12-16T12:02:15Z"}],
                      when=lambda seen: box.get("operator_reopened_after"))
        # The corrective reopen lands at its
        # own stamp and leaves its own event.
        def corrective_lands(seen):
            if seen.json().get("state") != "open" or not box.get("restore_close_seen"):
                return False
            if box.get("corrective_seen"):
                return False
            box.update(state="open", updated_at="2026-12-16T12:03:00Z", closed_at=None,
                       corrective_seen=True)
            return True

        self.gh.route("PATCH", "/repos/tiny-terminal/brain/issues/41",
                      {"number": 41, "state": "open", "title": "the duplicate",
                       "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                       "created_at": "2026-12-16T11:59:00Z",
                       "updated_at": "2026-12-16T12:03:00Z",
                       "closed_at": None, "html_url": "u41", "body": "b"},
                      when=corrective_lands)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41",
                      {"number": 41, "state": "open", "title": "the duplicate",
                       "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                       "created_at": "2026-12-16T11:59:00Z",
                       "updated_at": "2026-12-16T12:03:00Z",
                       "closed_at": None, "html_url": "u41", "body": "b"},
                      when=lambda seen: box.get("corrective_seen"))
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41/events",
                      [{"event": "closed", "created_at": "2026-12-16T12:01:00Z"},
                       {"event": "reopened", "created_at": "2026-12-16T12:01:20Z"},
                       {"event": "closed", "created_at": "2026-12-16T12:01:30Z"},
                       {"event": "reopened", "created_at": "2026-12-16T12:02:00Z"},
                       {"event": "closed", "created_at": "2026-12-16T12:02:05Z"},
                       {"event": "reopened", "created_at": "2026-12-16T12:02:10Z"},
                       {"event": "closed", "created_at": "2026-12-16T12:02:15Z"},
                       {"event": "reopened", "created_at": "2026-12-16T12:03:00Z"}],
                      when=lambda seen: box.get("corrective_seen"))
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41,
                                   "survivor": 40, "close_not_before": "2026-12-16T12:00:00Z", "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "expect_title_prefix": "the ", "expect_creator": "tiny-terminal", "comment": "duplicate of #40"})
        self.assertEqual((out["survivor_closed"], out["reopened"], out["undo_unconfirmed"],
                          out["operator_handoff"], out.get("target_state")),
                         (True, True, True, True, "open"))
        self.assertNotIn("reclosed", out)
        patches = [r.json() for r in self.gh.requests("PATCH", "/repos/tiny-terminal/brain/issues/41")]
        self.assertEqual(patches, [{"state": "closed", "state_reason": "completed"},
                                   {"state": "open"},
                                   {"state": "closed", "state_reason": "completed"},
                                   {"state": "open"}])
        self.assertEqual(box["state"], "open")

    def test_a_retitle_after_the_restore_read_is_left_open(self):
        # As above, but the operator only retitles
        # the issue after the matching read: no
        # close/reopen event betrays it, so the
        # landed close is attributed by the title
        # the post-close read carries. A title
        # that no longer matches the reopen
        # witness means the close landed on the
        # operator's edit: reopen and hand off.
        survivor = {"number": 40, "state": "open", "title": "the standing ask",
                    "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                    "created_at": "2026-12-16T11:59:00Z", "html_url": "u40", "body": "b"}
        box = self.tracked(41)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/40", survivor)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/40",
                      dict(survivor, state="closed"),
                      when=lambda seen: box["state"] == "closed")

        def operator_replaced(seen):
            if seen.json().get("state") != "open":
                return False
            box.update(state="open", updated_at="2026-12-16T12:02:00Z", closed_at=None,
                       operator_closed_at="2026-12-16T12:01:30Z")
            return True

        self.gh.route("PATCH", "/repos/tiny-terminal/brain/issues/41",
                      {"number": 41, "state": "open", "title": "the duplicate",
                       "user": {"login": "tiny-terminal"}, "updated_at": "2026-12-16T12:02:00Z",
                       "closed_at": None, "html_url": "u41"},
                      when=operator_replaced)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41/events",
                      [{"event": "closed", "created_at": "2026-12-16T12:01:00Z"},
                       {"event": "reopened", "created_at": "2026-12-16T12:01:20Z"},
                       {"event": "closed", "created_at": "2026-12-16T12:01:30Z"},
                       {"event": "reopened", "created_at": "2026-12-16T12:02:00Z"}],
                      when=lambda seen: box.get("operator_closed_at") is not None)

        def restore_close_raced(seen):
            if seen.json().get("state") != "closed":
                return False
            if not box.get("operator_closed_at") or box.get("restore_close_seen"):
                return False
            box.update(state="closed", updated_at="2026-12-16T12:02:15Z",
                       closed_at="2026-12-16T12:02:15Z", restore_close_seen=True,
                       retitled_after=True)
            return True

        self.gh.route("PATCH", "/repos/tiny-terminal/brain/issues/41",
                      {"number": 41, "state": "closed", "title": "the retitled duplicate",
                       "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                       "created_at": "2026-12-16T11:59:00Z",
                       "updated_at": "2026-12-16T12:02:15Z",
                       "closed_at": "2026-12-16T12:02:15Z", "html_url": "u41", "body": "b"},
                      when=restore_close_raced)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41",
                      {"number": 41, "state": "closed", "title": "the retitled duplicate",
                       "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                       "created_at": "2026-12-16T11:59:00Z",
                       "updated_at": "2026-12-16T12:02:15Z",
                       "closed_at": "2026-12-16T12:02:15Z", "html_url": "u41", "body": "b"},
                      when=lambda seen: box.get("retitled_after") and box["state"] == "closed")
        # The landed close is an event too: the
        # standing-closure recheck before the
        # corrective reopen reads it at the close
        # reply's stamp.
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41/events",
                      [{"event": "closed", "created_at": "2026-12-16T12:01:00Z"},
                       {"event": "reopened", "created_at": "2026-12-16T12:01:20Z"},
                       {"event": "closed", "created_at": "2026-12-16T12:01:30Z"},
                       {"event": "reopened", "created_at": "2026-12-16T12:02:00Z"},
                       {"event": "closed", "created_at": "2026-12-16T12:02:15Z"}],
                      when=lambda seen: box.get("retitled_after"))
        # The corrective reopen lands at its
        # own stamp and leaves its own event.
        def corrective_lands(seen):
            if seen.json().get("state") != "open" or not box.get("restore_close_seen"):
                return False
            if box.get("corrective_seen"):
                return False
            box.update(state="open", updated_at="2026-12-16T12:03:00Z", closed_at=None,
                       corrective_seen=True)
            return True

        self.gh.route("PATCH", "/repos/tiny-terminal/brain/issues/41",
                      {"number": 41, "state": "open", "title": "the retitled duplicate",
                       "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                       "created_at": "2026-12-16T11:59:00Z",
                       "updated_at": "2026-12-16T12:03:00Z",
                       "closed_at": None, "html_url": "u41", "body": "b"},
                      when=corrective_lands)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41",
                      {"number": 41, "state": "open", "title": "the retitled duplicate",
                       "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                       "created_at": "2026-12-16T11:59:00Z",
                       "updated_at": "2026-12-16T12:03:00Z",
                       "closed_at": None, "html_url": "u41", "body": "b"},
                      when=lambda seen: box.get("corrective_seen"))
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41/events",
                      [{"event": "closed", "created_at": "2026-12-16T12:01:00Z"},
                       {"event": "reopened", "created_at": "2026-12-16T12:01:20Z"},
                       {"event": "closed", "created_at": "2026-12-16T12:01:30Z"},
                       {"event": "reopened", "created_at": "2026-12-16T12:02:00Z"},
                       {"event": "closed", "created_at": "2026-12-16T12:02:15Z"},
                       {"event": "reopened", "created_at": "2026-12-16T12:03:00Z"}],
                      when=lambda seen: box.get("corrective_seen"))
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41,
                                   "survivor": 40, "close_not_before": "2026-12-16T12:00:00Z", "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "expect_title_prefix": "the ", "expect_creator": "tiny-terminal", "comment": "duplicate of #40"})
        self.assertEqual((out["survivor_closed"], out["reopened"], out["undo_unconfirmed"],
                          out["operator_handoff"], out.get("target_state")),
                         (True, True, True, True, "open"))
        self.assertNotIn("reclosed", out)
        patches = [r.json() for r in self.gh.requests("PATCH", "/repos/tiny-terminal/brain/issues/41")]
        self.assertEqual(patches, [{"state": "closed", "state_reason": "completed"},
                                   {"state": "open"},
                                   {"state": "closed", "state_reason": "completed"},
                                   {"state": "open"}])
        self.assertEqual(box["state"], "open")

    def test_retitle_races_cannot_multiply_corrective_patches_without_bound(self):
        # A maintainer who retitles before
        # every corrective close reply and
        # recloses before every corrective
        # reopen drives the restore ladder
        # rung over rung: each restore close
        # re-enters the retitle compensation,
        # whose repair and terminal rungs
        # re-enter it again. The corrective
        # PATCHes of one operation stop at a
        # fixed bound and the witness hands
        # off unconfirmed, instead of the
        # ladder multiplying its writes.
        survivor = {"number": 40, "state": "open", "title": "the standing ask",
                    "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                    "created_at": "2026-12-16T11:59:00Z", "html_url": "u40", "body": "b"}
        box = self.tracked(41)
        box["stage"] = 0
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/40", survivor)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/40",
                      dict(survivor, state="closed"),
                      when=lambda seen: box["state"] == "closed")
        path41 = "/repos/tiny-terminal/brain/issues/41"

        def issue_view(state, title, updated, closed_at):
            return {"number": 41, "state": state, "title": title,
                    "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                    "created_at": "2026-12-16T11:59:00Z",
                    "updated_at": f"2026-12-16T{updated}Z",
                    "closed_at": closed_at, "html_url": "u41", "body": "b"}

        def ev(kind, at):
            return {"event": kind, "created_at": f"2026-12-16T{at}Z"}

        base = [ev("closed", "12:01:00"), ev("reopened", "12:01:20"),
                ev("closed", "12:01:30"), ev("reopened", "12:02:00")]
        stages = {
            1: issue_view("closed", "retitle 1", "12:02:15", "2026-12-16T12:02:15Z"),
            2: issue_view("open", "retitle 1", "12:03:00", None),
            3: issue_view("closed", "retitle 2", "12:03:15", "2026-12-16T12:03:15Z"),
            4: issue_view("open", "retitle 2", "12:03:30", None),
            5: issue_view("closed", "retitle 3", "12:03:45", "2026-12-16T12:03:45Z"),
            6: issue_view("open", "retitle 3", "12:04:00", None),
            7: issue_view("closed", "retitle 4", "12:04:15", "2026-12-16T12:04:15Z"),
            8: issue_view("open", "retitle 4", "12:04:30", None),
            9: issue_view("closed", "retitle 5", "12:04:45", "2026-12-16T12:04:45Z"),
            10: issue_view("open", "retitle 5", "12:05:00", None),
            11: issue_view("closed", "retitle 6", "12:05:15", "2026-12-16T12:05:15Z"),
            12: issue_view("open", "retitle 6", "12:05:30", None),
            13: issue_view("closed", "retitle 7", "12:05:45", "2026-12-16T12:05:45Z"),
            14: issue_view("open", "retitle 7", "12:06:00", None),
        }
        events_by_stage = {1: base + [ev("closed", "12:02:15")]}
        events_by_stage[2] = events_by_stage[1] + [ev("reopened", "12:02:40"),
                                                   ev("closed", "12:02:50"),
                                                   ev("reopened", "12:03:00")]
        events_by_stage[3] = events_by_stage[2] + [ev("reopened", "12:03:10"),
                                                   ev("closed", "12:03:15")]
        events_by_stage[4] = events_by_stage[3] + [ev("reopened", "12:03:25"),
                                                   ev("closed", "12:03:28"),
                                                   ev("reopened", "12:03:30")]
        events_by_stage[5] = events_by_stage[4] + [ev("reopened", "12:03:40"),
                                                   ev("closed", "12:03:45")]
        events_by_stage[6] = events_by_stage[5] + [ev("reopened", "12:03:55"),
                                                   ev("closed", "12:03:58"),
                                                   ev("reopened", "12:04:00")]
        events_by_stage[7] = events_by_stage[6] + [ev("closed", "12:04:15")]
        events_by_stage[8] = events_by_stage[7] + [ev("reopened", "12:04:25"),
                                                   ev("closed", "12:04:28"),
                                                   ev("reopened", "12:04:30")]
        events_by_stage[9] = events_by_stage[8] + [ev("reopened", "12:04:40"),
                                                   ev("closed", "12:04:45")]
        events_by_stage[10] = events_by_stage[9] + [ev("reopened", "12:04:55"),
                                                    ev("closed", "12:04:58"),
                                                    ev("reopened", "12:05:00")]
        events_by_stage[11] = events_by_stage[10] + [ev("reopened", "12:05:10"),
                                                     ev("closed", "12:05:15")]
        events_by_stage[12] = events_by_stage[11] + [ev("reopened", "12:05:25"),
                                                     ev("closed", "12:05:28"),
                                                     ev("reopened", "12:05:30")]
        events_by_stage[13] = events_by_stage[12] + [ev("closed", "12:05:45")]
        events_by_stage[14] = events_by_stage[13] + [ev("reopened", "12:06:00")]

        def operator_replaced(seen):
            if seen.json().get("state") != "open":
                return False
            box.update(state="open", updated_at="2026-12-16T12:02:00Z", closed_at=None,
                       operator_closed_at="2026-12-16T12:01:30Z")
            return True

        self.gh.route("PATCH", path41,
                      {"number": 41, "state": "open", "title": "the duplicate",
                       "user": {"login": "tiny-terminal"}, "updated_at": "2026-12-16T12:02:00Z",
                       "closed_at": None, "html_url": "u41"},
                      when=operator_replaced)
        self.gh.route("GET", f"{path41}/events", base,
                      when=lambda seen: box.get("operator_closed_at") is not None
                      and box["stage"] == 0)
        for stage in range(1, 15):
            view = stages[stage]
            self.gh.route("GET", path41, view,
                          when=(lambda st: lambda seen: box["stage"] == st)(stage))
            self.gh.route("GET", f"{path41}/events", events_by_stage[stage],
                          when=(lambda st: lambda seen: box["stage"] == st)(stage))

            def lands(seen, st=stage, view=view):
                want = "closed" if st % 2 == 1 else "open"
                if box["stage"] != st - 1 or seen.json().get("state") != want:
                    return False
                if st == 1 and not box.get("operator_closed_at"):
                    return False
                box.update(stage=st, state=view["state"],
                           updated_at=view["updated_at"],
                           closed_at=view["closed_at"], title=view["title"])
                return True

            self.gh.route("PATCH", path41, view, when=lands)
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41,
                                   "survivor": 40, "close_not_before": "2026-12-16T12:00:00Z", "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "expect_title_prefix": "the ", "expect_creator": "tiny-terminal", "comment": "duplicate of #40"})
        patches = [r.json() for r in self.gh.requests("PATCH", path41)]
        self.assertLessEqual(len(patches), 13,
                             f"corrective PATCHes multiplied past the bound: {patches}")
        self.assertEqual((out.get("undo_unconfirmed"), out.get("operator_handoff")),
                         (True, True), (out, patches, box))

    def test_a_budget_skipped_corrective_patch_records_no_completion(self):
        # A maintainer who retitles before
        # every corrective close reply and
        # recloses before every corrective
        # reopen drives the restore ladder
        # rung over rung: each restore close
        # re-enters the retitle compensation,
        # whose repair and terminal rungs
        # re-enter it again. The corrective
        # PATCHes of one operation stop at a
        # fixed bound and the witness hands
        # off unconfirmed, instead of the
        # ladder multiplying its writes. The
        # skipped rung records no completion:
        # the operator's reopen a readback
        # shows is not a write this hand made.
        survivor = {"number": 40, "state": "open", "title": "the standing ask",
                    "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                    "created_at": "2026-12-16T11:59:00Z", "html_url": "u40", "body": "b"}
        box = self.tracked(41)
        box["stage"] = 0
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/40", survivor)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/40",
                      dict(survivor, state="closed"),
                      when=lambda seen: box["state"] == "closed")
        path41 = "/repos/tiny-terminal/brain/issues/41"

        def issue_view(state, title, updated, closed_at):
            return {"number": 41, "state": state, "title": title,
                    "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                    "created_at": "2026-12-16T11:59:00Z",
                    "updated_at": f"2026-12-16T{updated}Z",
                    "closed_at": closed_at, "html_url": "u41", "body": "b"}

        def ev(kind, at):
            return {"event": kind, "created_at": f"2026-12-16T{at}Z"}

        base = [ev("closed", "12:01:00"), ev("reopened", "12:01:20"),
                ev("closed", "12:01:30"), ev("reopened", "12:02:00")]
        stages = {
            1: issue_view("closed", "retitle 1", "12:02:15", "2026-12-16T12:02:15Z"),
            2: issue_view("open", "retitle 1", "12:03:00", None),
            3: issue_view("closed", "retitle 2", "12:03:15", "2026-12-16T12:03:15Z"),
            4: issue_view("open", "retitle 2", "12:03:30", None),
            5: issue_view("closed", "retitle 3", "12:03:45", "2026-12-16T12:03:45Z"),
            6: issue_view("open", "retitle 3", "12:04:00", None),
            7: issue_view("closed", "retitle 4", "12:04:15", "2026-12-16T12:04:15Z"),
            8: issue_view("open", "retitle 4", "12:04:30", None),
            9: issue_view("closed", "retitle 5", "12:04:45", "2026-12-16T12:04:45Z"),
            10: issue_view("open", "retitle 5", "12:05:00", None),
            11: issue_view("closed", "retitle 6", "12:05:15", "2026-12-16T12:05:15Z"),
            12: issue_view("open", "retitle 6", "12:05:30", None),
            13: issue_view("closed", "retitle 7", "12:05:45", "2026-12-16T12:05:45Z"),
            14: issue_view("open", "retitle 7", "12:06:00", None),
        }
        events_by_stage = {1: base + [ev("closed", "12:02:15")]}
        events_by_stage[2] = events_by_stage[1] + [ev("reopened", "12:02:40"),
                                                   ev("closed", "12:02:50"),
                                                   ev("reopened", "12:03:00")]
        events_by_stage[3] = events_by_stage[2] + [ev("reopened", "12:03:10"),
                                                   ev("closed", "12:03:15")]
        events_by_stage[4] = events_by_stage[3] + [ev("reopened", "12:03:25"),
                                                   ev("closed", "12:03:28"),
                                                   ev("reopened", "12:03:30")]
        events_by_stage[5] = events_by_stage[4] + [ev("reopened", "12:03:40"),
                                                   ev("closed", "12:03:45")]
        events_by_stage[6] = events_by_stage[5] + [ev("reopened", "12:03:55"),
                                                   ev("closed", "12:03:58"),
                                                   ev("reopened", "12:04:00")]
        events_by_stage[7] = events_by_stage[6] + [ev("closed", "12:04:15")]
        events_by_stage[8] = events_by_stage[7] + [ev("reopened", "12:04:25"),
                                                   ev("closed", "12:04:28"),
                                                   ev("reopened", "12:04:30")]
        events_by_stage[9] = events_by_stage[8] + [ev("reopened", "12:04:40"),
                                                   ev("closed", "12:04:45")]
        events_by_stage[10] = events_by_stage[9] + [ev("reopened", "12:04:55"),
                                                    ev("closed", "12:04:58"),
                                                    ev("reopened", "12:05:00")]
        events_by_stage[11] = events_by_stage[10] + [ev("reopened", "12:05:10"),
                                                     ev("closed", "12:05:15")]
        events_by_stage[12] = events_by_stage[11] + [ev("reopened", "12:05:25"),
                                                     ev("closed", "12:05:28"),
                                                     ev("reopened", "12:05:30")]
        events_by_stage[13] = events_by_stage[12] + [ev("closed", "12:05:45")]
        events_by_stage[14] = events_by_stage[13] + [ev("reopened", "12:06:00")]

        def operator_replaced(seen):
            if seen.json().get("state") != "open":
                return False
            box.update(state="open", updated_at="2026-12-16T12:02:00Z", closed_at=None,
                       operator_closed_at="2026-12-16T12:01:30Z")
            return True

        self.gh.route("PATCH", path41,
                      {"number": 41, "state": "open", "title": "the duplicate",
                       "user": {"login": "tiny-terminal"}, "updated_at": "2026-12-16T12:02:00Z",
                       "closed_at": None, "html_url": "u41"},
                      when=operator_replaced)
        self.gh.route("GET", f"{path41}/events", base,
                      when=lambda seen: box.get("operator_closed_at") is not None
                      and box["stage"] == 0)
        for stage in range(1, 15):
            view = stages[stage]
            if stage != 11:
                self.gh.route("GET", path41, view,
                              when=(lambda st: lambda seen: box["stage"] == st)(stage))
            self.gh.route("GET", f"{path41}/events", events_by_stage[stage],
                          when=(lambda st: lambda seen: box["stage"] == st)(stage))

            def lands(seen, st=stage, view=view):
                want = "closed" if st % 2 == 1 else "open"
                if box["stage"] != st - 1 or seen.json().get("state") != want:
                    return False
                if st == 1 and not box.get("operator_closed_at"):
                    return False
                box.update(stage=st, state=view["state"],
                           updated_at=view["updated_at"],
                           closed_at=view["closed_at"], title=view["title"])
                return True

            self.gh.route("PATCH", path41, view, when=lands)
        # At the last rung the budget is spent:
        # the standing read still shows the
        # operator's closure, the corrective
        # reopen PATCH is skipped, and the
        # operator reopens before the fallback
        # read — the stage-11 reads answer
        # closed through the standing read and
        # open from the fallback read on.
        def stage11_closed(seen):
            if box["stage"] != 11:
                return False
            box["g11"] = box.get("g11", 0) + 1
            return box["g11"] <= 2

        self.gh.route("GET", path41, stages[11], when=stage11_closed)
        self.gh.route("GET", path41, stages[12],
                      when=lambda seen: box["stage"] == 11 and box.get("g11", 0) >= 3)
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41,
                                   "survivor": 40, "close_not_before": "2026-12-16T12:00:00Z", "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "expect_title_prefix": "the ", "expect_creator": "tiny-terminal", "comment": "duplicate of #40"})
        patches = [r.json() for r in self.gh.requests("PATCH", path41)]
        self.assertLessEqual(len(patches), 13,
                             f"corrective PATCHes multiplied past the bound: {patches}")
        self.assertEqual((out.get("undo_unconfirmed"), out.get("operator_handoff")),
                         (True, True), (out, patches, box))
        # The rung whose corrective PATCH the
        # budget skipped sent nothing: a readback
        # showing the operator's reopen must not
        # record a reopen the hand did not
        # perform. Every reopen-issue ledger row
        # answers a PATCH this hand sent.
        sent_reopens = [p for p in patches if p.get("state") == "open"]
        recorded_reopens = [r for r in ledger() if r["verb"] == "reopen-issue"]
        # Six reopens were sent and six stand
        # confirmed: every confirmed corrective
        # reopen records its completion, the
        # handoff rung included. The
        # budget-skipped rung adds none: the
        # operator's reopen its fallback read
        # shows is not a write this hand made.
        self.assertEqual(len(sent_reopens), 6, patches)
        self.assertEqual(len(recorded_reopens), 6,
                         (recorded_reopens, patches, out, box))
        # The skipped rung answers a distinct
        # budget-exhausted result, not a
        # reconciliation of the operator's
        # reopen as this hand's corrective
        # PATCH.
        self.assertEqual(out.get("correction_budget_exhausted"), True, out)

    def test_the_corrective_reopen_matches_the_close_by_its_closed_at(self):
        # The compensating close's PATCH reply
        # carries updated_at past its closed_at
        # (a same-response touch after the close
        # landed): the closed event stands at
        # closed_at, so matching the standing
        # closure by updated_at finds no event and
        # refuses the reopen this close owes. The
        # closure is identified by closed_at.
        box = self._replaced_scaffold()

        def restore_close_lands(seen):
            if seen.json().get("state") != "closed":
                return False
            if not box.get("operator_closed_at") or box.get("restore_close_seen"):
                return False
            box.update(state="closed", updated_at="2026-12-16T12:02:55Z",
                       closed_at="2026-12-16T12:02:15Z", restore_close_seen=True,
                       retitled_after=True)
            return True

        self.gh.route("PATCH", "/repos/tiny-terminal/brain/issues/41",
                      {"number": 41, "state": "closed", "title": "the retitled duplicate",
                       "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                       "created_at": "2026-12-16T11:59:00Z",
                       "updated_at": "2026-12-16T12:02:55Z",
                       "closed_at": "2026-12-16T12:02:15Z", "html_url": "u41", "body": "b"},
                      when=restore_close_lands)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41",
                      {"number": 41, "state": "closed", "title": "the retitled duplicate",
                       "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                       "created_at": "2026-12-16T11:59:00Z",
                       "updated_at": "2026-12-16T12:02:55Z",
                       "closed_at": "2026-12-16T12:02:15Z", "html_url": "u41", "body": "b"},
                      when=lambda seen: box.get("retitled_after") and box["state"] == "closed")
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41/events",
                      [{"event": "closed", "created_at": "2026-12-16T12:01:00Z"},
                       {"event": "reopened", "created_at": "2026-12-16T12:01:20Z"},
                       {"event": "closed", "created_at": "2026-12-16T12:01:30Z"},
                       {"event": "reopened", "created_at": "2026-12-16T12:02:00Z"},
                       {"event": "closed", "created_at": "2026-12-16T12:02:15Z"}],
                      when=lambda seen: box.get("retitled_after"))
        # The corrective reopen lands at its
        # own stamp and leaves its own event.
        def corrective_lands(seen):
            if seen.json().get("state") != "open" or not box.get("restore_close_seen"):
                return False
            if box.get("corrective_seen"):
                return False
            box.update(state="open", updated_at="2026-12-16T12:03:00Z", closed_at=None,
                       corrective_seen=True)
            return True

        self.gh.route("PATCH", "/repos/tiny-terminal/brain/issues/41",
                      {"number": 41, "state": "open", "title": "the retitled duplicate",
                       "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                       "created_at": "2026-12-16T11:59:00Z",
                       "updated_at": "2026-12-16T12:03:00Z",
                       "closed_at": None, "html_url": "u41", "body": "b"},
                      when=corrective_lands)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41",
                      {"number": 41, "state": "open", "title": "the retitled duplicate",
                       "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                       "created_at": "2026-12-16T11:59:00Z",
                       "updated_at": "2026-12-16T12:03:00Z",
                       "closed_at": None, "html_url": "u41", "body": "b"},
                      when=lambda seen: box.get("corrective_seen"))
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41/events",
                      [{"event": "closed", "created_at": "2026-12-16T12:01:00Z"},
                       {"event": "reopened", "created_at": "2026-12-16T12:01:20Z"},
                       {"event": "closed", "created_at": "2026-12-16T12:01:30Z"},
                       {"event": "reopened", "created_at": "2026-12-16T12:02:00Z"},
                       {"event": "closed", "created_at": "2026-12-16T12:02:15Z"},
                       {"event": "reopened", "created_at": "2026-12-16T12:03:00Z"}],
                      when=lambda seen: box.get("corrective_seen"))
        out = self._replaced_close()
        self.assertEqual(out.get("target_state"), "open")
        patches = [r.json() for r in self.gh.requests("PATCH", "/repos/tiny-terminal/brain/issues/41")]
        self.assertEqual(patches, [{"state": "closed", "state_reason": "completed"},
                                   {"state": "open"},
                                   {"state": "closed", "state_reason": "completed"},
                                   {"state": "open"}])
        self.assertEqual(box["state"], "open")

    def test_a_stamp_less_compensating_close_does_not_reopen_an_operator_reclose(self):
        # The compensating close's PATCH reply
        # carries no closed_at. An operator
        # reopens and recloses before the
        # readback, so the readback's closed_at
        # names the operator's closure, not this
        # close's. Falling back to the readback
        # stamp would select that closure as
        # standing and reopen it; without the
        # PATCH's own stamp the corrective
        # reopen is unproven and sends nothing.
        box = self._replaced_scaffold()

        def restore_close_lands(seen):
            if seen.json().get("state") != "closed":
                return False
            if not box.get("operator_closed_at") or box.get("restore_close_seen"):
                return False
            box.update(state="closed", updated_at="2026-12-16T12:03:05Z",
                       closed_at="2026-12-16T12:03:00Z", restore_close_seen=True,
                       retitled_after=True)
            return True

        self.gh.route("PATCH", "/repos/tiny-terminal/brain/issues/41",
                      {"number": 41, "state": "closed", "title": "the retitled duplicate",
                       "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                       "created_at": "2026-12-16T11:59:00Z",
                       "updated_at": "2026-12-16T12:02:55Z",
                       "closed_at": None, "html_url": "u41", "body": "b"},
                      when=restore_close_lands)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41",
                      {"number": 41, "state": "closed", "title": "the retitled duplicate",
                       "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                       "created_at": "2026-12-16T11:59:00Z",
                       "updated_at": "2026-12-16T12:03:05Z",
                       "closed_at": "2026-12-16T12:03:00Z", "html_url": "u41", "body": "b"},
                      when=lambda seen: box.get("retitled_after") and box["state"] == "closed")
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41/events",
                      [{"event": "closed", "created_at": "2026-12-16T12:01:00Z"},
                       {"event": "reopened", "created_at": "2026-12-16T12:01:20Z"},
                       {"event": "closed", "created_at": "2026-12-16T12:01:30Z"},
                       {"event": "reopened", "created_at": "2026-12-16T12:02:00Z"},
                       {"event": "closed", "created_at": "2026-12-16T12:02:15Z"},
                       {"event": "reopened", "created_at": "2026-12-16T12:02:40Z"},
                       {"event": "closed", "created_at": "2026-12-16T12:03:00Z"}],
                      when=lambda seen: box.get("retitled_after"))
        out = self._replaced_close()
        self.assertEqual((out.get("restore_failed"), out.get("target_state")),
                         (True, "closed"))
        patches = [r.json() for r in self.gh.requests("PATCH", "/repos/tiny-terminal/brain/issues/41")]
        self.assertEqual(patches, [{"state": "closed", "state_reason": "completed"},
                                   {"state": "open"},
                                   {"state": "closed", "state_reason": "completed"}])
        self.assertEqual(box["state"], "closed")

    def _replaced_scaffold(self):
        # The replaced-closure setup: the survivor
        # closes, the undo reopens, and the event
        # sequence proves the reopen opened the
        # operator's newer closure instead.
        survivor = {"number": 40, "state": "open", "title": "the standing ask",
                    "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                    "created_at": "2026-12-16T11:59:00Z", "html_url": "u40", "body": "b"}
        box = self.tracked(41)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/40", survivor)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/40",
                      dict(survivor, state="closed"),
                      when=lambda seen: box["state"] == "closed")

        def operator_replaced(seen):
            if seen.json().get("state") != "open":
                return False
            box.update(state="open", updated_at="2026-12-16T12:02:00Z", closed_at=None,
                       operator_closed_at="2026-12-16T12:01:30Z")
            return True

        self.gh.route("PATCH", "/repos/tiny-terminal/brain/issues/41",
                      {"number": 41, "state": "open", "title": "the duplicate",
                       "user": {"login": "tiny-terminal"}, "updated_at": "2026-12-16T12:02:00Z",
                       "closed_at": None, "html_url": "u41"},
                      when=operator_replaced)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41/events",
                      [{"event": "closed", "created_at": "2026-12-16T12:01:00Z"},
                       {"event": "reopened", "created_at": "2026-12-16T12:01:20Z"},
                       {"event": "closed", "created_at": "2026-12-16T12:01:30Z"},
                       {"event": "reopened", "created_at": "2026-12-16T12:02:00Z"}],
                      when=lambda seen: box.get("operator_closed_at") is not None)
        return box

    def _replaced_close(self):
        return actions.close_issue({"repo": "tiny-terminal/brain", "number": 41,
                                    "survivor": 40, "close_not_before": "2026-12-16T12:00:00Z", "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "expect_title_prefix": "the ", "expect_creator": "tiny-terminal", "comment": "duplicate of #40"})

    def test_a_retitle_after_the_compensating_close_is_not_dated_to_it(self):
        # The compensating close's own reply still
        # carries the witness's title: the close
        # landed on the witnessed open state. The
        # operator retitles the closed issue before
        # the readback, so the readback title
        # differs — but a later read cannot date
        # that retitle to before the close, and
        # reopening on it would undo a correct
        # restore. The reply's title is the
        # witness; the restore stands.
        box = self._replaced_scaffold()

        def restore_close_lands(seen):
            if seen.json().get("state") != "closed":
                return False
            if not box.get("operator_closed_at") or box.get("restore_close_seen"):
                return False
            box.update(state="closed", updated_at="2026-12-16T12:02:15Z",
                       closed_at="2026-12-16T12:02:15Z", restore_close_seen=True,
                       retitled_after_close=True)
            return True

        self.gh.route("PATCH", "/repos/tiny-terminal/brain/issues/41",
                      {"number": 41, "state": "closed", "title": "the duplicate",
                       "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                       "created_at": "2026-12-16T11:59:00Z",
                       "updated_at": "2026-12-16T12:02:15Z",
                       "closed_at": "2026-12-16T12:02:15Z", "html_url": "u41", "body": "b"},
                      when=restore_close_lands)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41",
                      {"number": 41, "state": "closed", "title": "retitled after the close",
                       "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                       "created_at": "2026-12-16T11:59:00Z",
                       "updated_at": "2026-12-16T12:02:20Z",
                       "closed_at": "2026-12-16T12:02:15Z", "html_url": "u41", "body": "b"},
                      when=lambda seen: box.get("retitled_after_close") and box["state"] == "closed")
        out = self._replaced_close()
        self.assertEqual((out["survivor_closed"], out["reopened"], out["undo_unconfirmed"],
                          out["operator_handoff"], out["reclosed"]),
                         (True, True, True, True, True))
        patches = [r.json() for r in self.gh.requests("PATCH", "/repos/tiny-terminal/brain/issues/41")]
        self.assertEqual(patches, [{"state": "closed", "state_reason": "completed"},
                                   {"state": "open"},
                                   {"state": "closed", "state_reason": "completed"}])
        self.assertEqual(box["state"], "closed")

    def test_an_operator_reclose_before_the_corrective_reopen_keeps_their_closure(self):
        # The compensating close lands on an open
        # state the operator had already taken
        # back, so a corrective reopen is owed —
        # but before it is sent the operator
        # reopens and recloses again. The closure
        # standing at the corrective write is
        # theirs, not this close's: the reopen by
        # number must not reverse it.
        box = self._replaced_scaffold()

        def restore_close_lands(seen):
            if seen.json().get("state") != "closed":
                return False
            if not box.get("operator_closed_at") or box.get("restore_close_seen"):
                return False
            box.update(state="closed", updated_at="2026-12-16T12:03:00Z",
                       closed_at="2026-12-16T12:03:00Z", restore_close_seen=True)
            return True

        self.gh.route("PATCH", "/repos/tiny-terminal/brain/issues/41",
                      {"number": 41, "state": "closed", "title": "the duplicate",
                       "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                       "created_at": "2026-12-16T11:59:00Z",
                       "updated_at": "2026-12-16T12:03:00Z",
                       "closed_at": "2026-12-16T12:03:00Z", "html_url": "u41", "body": "b"},
                      when=restore_close_lands)
        closed_reads = {"n": 0}

        def operator_reclosed(seen):
            # The readback still shows this close;
            # by the standing-closure recheck the
            # operator's reopen and reclose stand.
            if box["state"] != "closed" or not box.get("restore_close_seen"):
                return False
            closed_reads["n"] += 1
            return closed_reads["n"] >= 2

        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41",
                      {"number": 41, "state": "closed", "title": "the duplicate",
                       "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                       "created_at": "2026-12-16T11:59:00Z",
                       "updated_at": "2026-12-16T12:04:00Z",
                       "closed_at": "2026-12-16T12:04:00Z", "html_url": "u41", "body": "b"},
                      when=operator_reclosed)
        events_reads = {"n": 0}

        def attribution_events(seen):
            if not box.get("restore_close_seen"):
                return False
            events_reads["n"] += 1
            return events_reads["n"] == 1

        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41/events",
                      [{"event": "closed", "created_at": "2026-12-16T12:01:00Z"},
                       {"event": "reopened", "created_at": "2026-12-16T12:01:20Z"},
                       {"event": "closed", "created_at": "2026-12-16T12:01:30Z"},
                       {"event": "reopened", "created_at": "2026-12-16T12:02:00Z"},
                       {"event": "reopened", "created_at": "2026-12-16T12:02:20Z"},
                       {"event": "closed", "created_at": "2026-12-16T12:03:00Z"}],
                      when=attribution_events)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41/events",
                      [{"event": "closed", "created_at": "2026-12-16T12:01:00Z"},
                       {"event": "reopened", "created_at": "2026-12-16T12:01:20Z"},
                       {"event": "closed", "created_at": "2026-12-16T12:01:30Z"},
                       {"event": "reopened", "created_at": "2026-12-16T12:02:00Z"},
                       {"event": "reopened", "created_at": "2026-12-16T12:02:20Z"},
                       {"event": "closed", "created_at": "2026-12-16T12:03:00Z"},
                       {"event": "reopened", "created_at": "2026-12-16T12:03:30Z"},
                       {"event": "closed", "created_at": "2026-12-16T12:04:00Z"}],
                      when=lambda seen: box.get("restore_close_seen") and events_reads["n"] >= 1)
        out = self._replaced_close()
        self.assertEqual((out["restore_failed"], out["target_state"]), (True, "closed"))
        self.assertNotIn("reclosed", out)
        patches = [r.json() for r in self.gh.requests("PATCH", "/repos/tiny-terminal/brain/issues/41")]
        self.assertEqual(patches, [{"state": "closed", "state_reason": "completed"},
                                   {"state": "open"},
                                   {"state": "closed", "state_reason": "completed"}])

    def test_an_unproven_compensating_close_still_invalidates_the_listing(self):
        # The compensating close is confirmed
        # landed but its attribution is unproven:
        # the event history cannot be read and
        # the close reply carries no title. The
        # restore answers failed — and the cached
        # listing is still invalidated, because a
        # confirmed close makes it stale whatever
        # attribution decides.
        box = self._replaced_scaffold()

        def restore_close_lands(seen):
            if seen.json().get("state") != "closed":
                return False
            if not box.get("operator_closed_at") or box.get("restore_close_seen"):
                return False
            box.update(state="closed", updated_at="2026-12-16T12:03:00Z",
                       closed_at="2026-12-16T12:03:00Z", restore_close_seen=True)
            return True

        self.gh.route("PATCH", "/repos/tiny-terminal/brain/issues/41",
                      {"number": 41, "state": "closed",
                       "updated_at": "2026-12-16T12:03:00Z",
                       "closed_at": "2026-12-16T12:03:00Z", "html_url": "u41"},
                      when=restore_close_lands)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41/events",
                      {"message": "Server Error"}, status=500,
                      when=lambda seen: box.get("restore_close_seen"))
        with mock.patch.object(actions.cache, "forget",
                               wraps=actions.cache.forget) as forget:
            out = self._replaced_close()
        self.assertEqual((out["restore_failed"], out["target_state"]), (True, "closed"))
        # Three invalidations: the close, the
        # reopen, and the confirmed compensating
        # close whose attribution stayed unproven.
        self.assertEqual(forget.call_count, 3)
        forget.assert_called_with("issues", "tiny-terminal/brain")
        patches = [r.json() for r in self.gh.requests("PATCH", "/repos/tiny-terminal/brain/issues/41")]
        self.assertEqual(patches, [{"state": "closed", "state_reason": "completed"},
                                   {"state": "open"},
                                   {"state": "closed", "state_reason": "completed"}])

    def test_ambiguous_reopen_events_report_the_closed_target_state(self):
        # The ambiguous sequence above, with the
        # operator closing again at 12:02:02: the
        # handoff must report the state a fresh
        # read shows ("closed"), not the open
        # state the reopen reply witnessed, or
        # recovery tells the operator the issue
        # stands open when it does not.
        survivor = {"number": 40, "state": "open", "title": "the standing ask",
                    "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                    "created_at": "2026-12-16T11:59:00Z", "html_url": "u40", "body": "b"}
        box = self.tracked(41)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/40", survivor)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/40",
                      dict(survivor, state="closed"),
                      when=lambda seen: box["state"] == "closed")

        def reopen_lands(seen):
            if seen.json().get("state") != "open":
                return False
            box.update(state="open", updated_at="2026-12-16T12:02:00Z", closed_at=None,
                       operator_reopened_at="2026-12-16T12:02:01Z",
                       operator_closed_again=True)
            return True

        self.gh.route("PATCH", "/repos/tiny-terminal/brain/issues/41",
                      {"number": 41, "state": "open", "title": "the duplicate",
                       "user": {"login": "tiny-terminal"}, "updated_at": "2026-12-16T12:02:00Z",
                       "closed_at": None, "html_url": "u41"},
                      when=reopen_lands)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41/events",
                      [{"event": "closed", "created_at": "2026-12-16T12:01:00Z"},
                       {"event": "reopened", "created_at": "2026-12-16T12:02:00Z"},
                       {"event": "closed", "created_at": "2026-12-16T12:02:00Z"},
                       {"event": "reopened", "created_at": "2026-12-16T12:02:01Z"},
                       {"event": "closed", "created_at": "2026-12-16T12:02:02Z"}],
                      when=lambda seen: box.get("operator_reopened_at") is not None)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41",
                      {"number": 41, "state": "closed", "title": "the duplicate",
                       "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                       "created_at": "2026-12-16T11:59:00Z",
                       "updated_at": "2026-12-16T12:02:02Z",
                       "closed_at": "2026-12-16T12:02:02Z", "html_url": "u41", "body": "b"},
                      when=lambda seen: box.get("operator_closed_again"))
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41,
                                   "survivor": 40, "close_not_before": "2026-12-16T12:00:00Z", "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "expect_title_prefix": "the ", "expect_creator": "tiny-terminal", "comment": "duplicate of #40"})
        self.assertEqual((out["survivor_closed"], out["reopened"], out["undo_unconfirmed"],
                          out["operator_handoff"], out.get("target_state")),
                         (True, True, True, True, "closed"))
        self.assertNotIn("reclosed", out)
        patches = [r.json() for r in self.gh.requests("PATCH", "/repos/tiny-terminal/brain/issues/41")]
        self.assertEqual(patches, [{"state": "closed", "state_reason": "completed"},
                                   {"state": "open"}])

    def test_a_title_less_reopen_reply_still_records_the_reopen(self):
        # The reopen PATCH confirms the open state
        # but carries no title, and the read-back
        # fails: the PATCH's own confirmation still
        # records the reopen and invalidates the
        # cached listing, and the undo answers
        # reopened-but-unconfirmed instead of
        # reopen_failed. No explanation posts on an
        # unverified title.
        survivor = {"number": 40, "state": "open", "title": "the standing ask",
                    "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                    "created_at": "2026-12-16T11:59:00Z", "html_url": "u40", "body": "b"}
        box = self.tracked(41)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/40", survivor)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/40",
                      dict(survivor, state="closed"),
                      when=lambda seen: box["state"] == "closed")

        def open_lands(seen):
            if seen.json().get("state") != "open":
                return False
            box.update(state="open", updated_at="2026-12-16T12:02:00Z", closed_at=None)
            return True

        self.gh.route("PATCH", "/repos/tiny-terminal/brain/issues/41",
                      {"number": 41, "state": "open", "html_url": "u41"}, when=open_lands)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41",
                      {"message": "boom"}, status=503,
                      when=lambda seen: box["state"] == "open"
                      and box["updated_at"].endswith("12:02:00Z"))
        with mock.patch.object(actions.cache, "forget",
                               wraps=actions.cache.forget) as forget:
            out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41,
                                   "survivor": 40, "close_not_before": "2026-12-16T12:00:00Z", "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "expect_title_prefix": "the ", "expect_creator": "tiny-terminal", "comment": "duplicate of #40"})
        self.assertEqual((out["reopened"], out["undo_unconfirmed"]), (True, True))
        self.assertNotIn("reopen_failed", out)
        self.assertIsNot(out.get("target_restored"), True)
        self.assertIn("reopen-issue", [r["verb"] for r in ledger()])
        # Both invalidations: the initial close
        # and the reopen each forget the listing,
        # so assert both calls, not just the last.
        self.assertEqual(forget.call_args_list,
                         [mock.call("issues", "tiny-terminal/brain")] * 2)
        self.assertEqual(self.gh.requests("POST", "/repos/tiny-terminal/brain/issues/41/comments"), [])

    def test_a_retitle_after_a_valid_reopen_is_not_reversed(self):
        # The reopen PATCH answers with the issue still
        # reading as the selected ask, so the reopen
        # was valid when it landed; a retitle a later
        # read shows is an operator's decision after
        # that valid reopen. Closing the issue back
        # would overwrite their decision, so the undo
        # answers unconfirmed and closes nothing.
        survivor = {"number": 40, "state": "open", "title": "the standing ask",
                    "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                    "created_at": "2026-12-16T11:59:00Z", "html_url": "u40", "body": "b"}
        box = self.tracked(41)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/40", survivor)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/40",
                      dict(survivor, state="closed"),
                      when=lambda seen: box["state"] == "closed")
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41",
                      {"number": 41, "state": "open", "title": "repurposed by an operator",
                       "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                       "created_at": "2026-12-16T11:59:00Z",
                       "updated_at": "2026-12-16T12:02:00Z", "closed_at": None,
                       "html_url": "u41", "body": "b"},
                      when=lambda seen: box["state"] == "open"
                      and box["updated_at"].endswith("12:02:00Z"))
        with mock.patch.object(actions.cache, "forget",
                               wraps=actions.cache.forget) as forget:
            out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41,
                                   "survivor": 40, "close_not_before": "2026-12-16T12:00:00Z", "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "expect_title_prefix": "the ", "expect_creator": "tiny-terminal", "comment": "duplicate of #40"})
        # The reopen was confirmed even though the
        # undo answers unconfirmed: the ordinary
        # listing cached while the issue stood
        # closed is invalidated on this path too.
        # Assert both invalidations (initial close
        # and reopen), not just the last call.
        self.assertEqual(forget.call_args_list,
                         [mock.call("issues", "tiny-terminal/brain")] * 2)
        self.assertEqual((out["reopened"], out["undo_unconfirmed"],
                          out["classification_changed"]),
                         (True, True, True))
        self.assertNotIn("reopen_failed", out)
        self.assertNotIn("reclosed", out)
        patches = [r.json() for r in self.gh.requests("PATCH", "/repos/tiny-terminal/brain/issues/41")]
        self.assertEqual(patches, [{"state": "closed", "state_reason": "completed"},
                                   {"state": "open"}])

    def test_a_note_less_restore_still_verifies_the_title(self):
        # No explanation note rides this close,
        # but the restore must still verify the
        # reopened title: an operator retitle
        # after the reopen makes the undo
        # unconfirmed instead of restored.
        box = self.tracked(41)
        self.standing(40)

        def close_lands_retitled(seen):
            if seen.json().get("state") != "closed":
                return False
            box.update(state="closed", updated_at="2026-12-16T12:01:00Z",
                       closed_at="2026-12-16T12:01:00Z",
                       title="repurposed by an operator")
            return True

        def repurposed(state, updated_at, closed_at, title="repurposed by an operator"):
            return {"number": 41, "state": state, "title": title,
                    "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                    "created_at": "2026-12-16T11:59:00Z", "updated_at": updated_at,
                    "closed_at": closed_at, "html_url": "u41", "body": "b"}

        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41",
                      repurposed("closed", "2026-12-16T12:01:00Z", "2026-12-16T12:01:00Z"),
                      when=lambda seen: box["state"] == "closed" and box.get("title") == "repurposed by an operator")
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41/events",
                      [{"event": "closed", "created_at": "2026-12-16T12:01:00Z",
                        "actor": {"login": "tiny-terminal"}}],
                      when=lambda seen: box["state"] == "closed")

        def reopen_then_retitle(seen):
            if seen.json().get("state") != "open":
                return False
            box.update(state="open", updated_at="2026-12-16T12:02:00Z", closed_at=None)
            box["retitled_after"] = True
            return True

        self.gh.route("PATCH", "/repos/tiny-terminal/brain/issues/41",
                      repurposed("open", "2026-12-16T12:02:00Z", None), when=reopen_then_retitle)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41",
                      repurposed("open", "2026-12-16T12:03:00Z", None, title="retitled after reopen"),
                      when=lambda seen: box.get("retitled_after"))
        self.gh.route("PATCH", "/repos/tiny-terminal/brain/issues/41",
                      repurposed("closed", "2026-12-16T12:01:00Z", "2026-12-16T12:01:00Z"),
                      when=close_lands_retitled)
        real_guarded = actions.guarded

        def note_refused(fields, kind, context, judge=True):
            if fields.get("body", "").startswith("Reopening this issue"):
                raise hand.HandError("note refused")
            return real_guarded(fields, kind, context, judge)

        with mock.patch.object(actions, "guarded", side_effect=note_refused):
            out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41,
                                       "survivor": 40, "close_not_before": "2026-12-16T12:00:00Z", "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "expect_title_prefix": "the ", "expect_creator": "tiny-terminal"})
        self.assertEqual(out["comment_failed"], True)
        self.assertEqual((out["reopened"], out["undo_unconfirmed"], out["target_restored"]),
                         (True, True, False))
        self.assertEqual(out["classification_changed"], True)

    def test_a_note_less_restore_checks_the_confirming_replys_title(self):
        # The reopen PATCH reply itself carries a
        # different title than the witnessed
        # closure, and the read after it fails:
        # the confirming response already
        # contradicts the restoration, so the
        # answer must not report target_restored
        # on the reply's state alone.
        box = self.tracked(41)
        self.standing(40)

        def close_lands_retitled(seen):
            if seen.json().get("state") != "closed":
                return False
            box.update(state="closed", updated_at="2026-12-16T12:01:00Z",
                       closed_at="2026-12-16T12:01:00Z",
                       title="repurposed by an operator")
            return True

        def repurposed(state, updated_at, closed_at, title="repurposed by an operator"):
            return {"number": 41, "state": state, "title": title,
                    "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                    "created_at": "2026-12-16T11:59:00Z", "updated_at": updated_at,
                    "closed_at": closed_at, "html_url": "u41", "body": "b"}

        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41",
                      repurposed("closed", "2026-12-16T12:01:00Z", "2026-12-16T12:01:00Z"),
                      when=lambda seen: box["state"] == "closed" and box.get("title") == "repurposed by an operator")
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41/events",
                      [{"event": "closed", "created_at": "2026-12-16T12:01:00Z",
                        "actor": {"login": "tiny-terminal"}}],
                      when=lambda seen: box["state"] == "closed")

        def reopen_reply_retitled(seen):
            if seen.json().get("state") != "open":
                return False
            box.update(state="open", updated_at="2026-12-16T12:02:00Z", closed_at=None)
            box["reopened"] = True
            return True

        self.gh.route("PATCH", "/repos/tiny-terminal/brain/issues/41",
                      repurposed("open", "2026-12-16T12:02:00Z", None,
                                 title="retitled in the reply"),
                      when=reopen_reply_retitled)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41",
                      {"message": "Server Error"}, status=500,
                      when=lambda seen: box.get("reopened"))
        self.gh.route("PATCH", "/repos/tiny-terminal/brain/issues/41",
                      repurposed("closed", "2026-12-16T12:01:00Z", "2026-12-16T12:01:00Z"),
                      when=close_lands_retitled)
        real_guarded = actions.guarded

        def note_refused(fields, kind, context, judge=True):
            if fields.get("body", "").startswith("Reopening this issue"):
                raise hand.HandError("note refused")
            return real_guarded(fields, kind, context, judge)

        with mock.patch.object(actions, "guarded", side_effect=note_refused):
            out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41,
                                       "survivor": 40, "close_not_before": "2026-12-16T12:00:00Z", "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "expect_title_prefix": "the ", "expect_creator": "tiny-terminal"})
        self.assertEqual((out["reopened"], out["undo_unconfirmed"], out["target_restored"]),
                         (True, True, False))
        self.assertEqual(out["classification_changed"], True)

    def test_a_title_that_flips_back_still_leaves_the_undo_unconfirmed(self):
        # The reopen reply carries another title,
        # but the read after it shows the witnessed
        # title again — the title changed away and
        # back between the reply and the read. The
        # confirming response's contradiction is
        # not erased by the later match: the undo
        # stays unconfirmed.
        box = self.tracked(41)
        self.standing(40)

        def close_lands_retitled(seen):
            if seen.json().get("state") != "closed":
                return False
            box.update(state="closed", updated_at="2026-12-16T12:01:00Z",
                       closed_at="2026-12-16T12:01:00Z",
                       title="repurposed by an operator")
            return True

        def repurposed(state, updated_at, closed_at, title="repurposed by an operator"):
            return {"number": 41, "state": state, "title": title,
                    "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                    "created_at": "2026-12-16T11:59:00Z", "updated_at": updated_at,
                    "closed_at": closed_at, "html_url": "u41", "body": "b"}

        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41",
                      repurposed("closed", "2026-12-16T12:01:00Z", "2026-12-16T12:01:00Z"),
                      when=lambda seen: box["state"] == "closed" and box.get("title") == "repurposed by an operator")
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41/events",
                      [{"event": "closed", "created_at": "2026-12-16T12:01:00Z",
                        "actor": {"login": "tiny-terminal"}}],
                      when=lambda seen: box["state"] == "closed")

        def reopen_reply_retitled(seen):
            if seen.json().get("state") != "open":
                return False
            box.update(state="open", updated_at="2026-12-16T12:02:00Z", closed_at=None)
            box["reopened"] = True
            return True

        self.gh.route("PATCH", "/repos/tiny-terminal/brain/issues/41",
                      repurposed("open", "2026-12-16T12:02:00Z", None,
                                 title="retitled in the reply"),
                      when=reopen_reply_retitled)
        # The read after the reopen shows the
        # witnessed title again: flipped back.
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41",
                      repurposed("open", "2026-12-16T12:03:00Z", None),
                      when=lambda seen: box.get("reopened"))
        self.gh.route("PATCH", "/repos/tiny-terminal/brain/issues/41",
                      repurposed("closed", "2026-12-16T12:01:00Z", "2026-12-16T12:01:00Z"),
                      when=close_lands_retitled)
        real_guarded = actions.guarded

        def note_refused(fields, kind, context, judge=True):
            if fields.get("body", "").startswith("Reopening this issue"):
                raise hand.HandError("note refused")
            return real_guarded(fields, kind, context, judge)

        with mock.patch.object(actions, "guarded", side_effect=note_refused):
            out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41,
                                       "survivor": 40, "close_not_before": "2026-12-16T12:00:00Z", "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "expect_title_prefix": "the ", "expect_creator": "tiny-terminal"})
        self.assertEqual((out["reopened"], out["undo_unconfirmed"], out["target_restored"]),
                         (True, True, False))
        self.assertEqual(out["classification_changed"], True)

    def _retitled_reopen(self, guard_updated_at="2026-12-16T12:02:00Z",
                         close_reply=None, guard_title="repurposed by an operator",
                         reply_title=True, reply_empty=False, guard_fails_after_confirm=False,
                         readback_fails=False, operator_intervenes=False):
        # The retitle lands before the reopen PATCH
        # answers: the PATCH reply itself carries the
        # repurposed title at the reopen's stamp, and
        # the guard read afterwards shows the issue
        # open at GUARD_UPDATED_AT. CLOSE_REPLY, when
        # given, answers the compensating close PATCH
        # instead of the tracked close landing.
        survivor = {"number": 40, "state": "open", "title": "the standing ask",
                    "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                    "created_at": "2026-12-16T11:59:00Z", "html_url": "u40", "body": "b"}
        box = self.tracked(41)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/40", survivor)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/40",
                      dict(survivor, state="closed"),
                      when=lambda seen: box["state"] == "closed")

        def view(updated_at, title="repurposed by an operator"):
            return {"number": 41, "state": "open", "title": title,
                    "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                    "created_at": "2026-12-16T11:59:00Z",
                    "updated_at": updated_at, "closed_at": None,
                    "html_url": "u41", "body": "b"}

        def open_lands_retitled(seen):
            if seen.json().get("state") != "open":
                return False
            # The retitle stands in the issue itself,
            # so later replies carry its title the
            # way a real reply would.
            box.update(state="open", updated_at="2026-12-16T12:02:00Z", closed_at=None,
                       title="repurposed by an operator")
            return True

        reply = view("2026-12-16T12:02:00Z")
        if not reply_title:
            reply.pop("title")
        if reply_empty:
            reply = {}
        self.gh.route("PATCH", "/repos/tiny-terminal/brain/issues/41",
                      reply, when=open_lands_retitled)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41",
                      view(guard_updated_at, guard_title),
                      when=lambda seen: box["state"] == "open"
                      and box["updated_at"].endswith("12:02:00Z"))
        if guard_fails_after_confirm:
            # The first read of the reopened issue (the
            # confirmation read) answers; every read
            # after it fails.
            guard_reads = {"n": 0}

            def later_reads_fail(seen):
                if box["state"] != "open" or not box["updated_at"].endswith("12:02:00Z"):
                    return False
                guard_reads["n"] += 1
                return guard_reads["n"] > 1

            self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41",
                          {"message": "Server Error"}, status=500, when=later_reads_fail)
        # The compensating close lands at its own
        # stamp under the retitle, and the event
        # history it leaves is readable: the close
        # at 12:01, this reopen at 12:02, the
        # compensation at 12:04. With
        # OPERATOR_INTERVENES, an operator closed
        # and reopened the repurposed issue after
        # the guard read and before the
        # compensation landed, so their reopen
        # stands in the history between this
        # reopen and the compensation.
        def compensation_lands(seen):
            if seen.json().get("state") != "closed":
                return False
            if not box["updated_at"].endswith("12:02:00Z"):
                return False
            box.update(state="closed", updated_at="2026-12-16T12:04:00Z",
                       closed_at="2026-12-16T12:04:00Z")
            return True

        self.gh.route("PATCH", "/repos/tiny-terminal/brain/issues/41",
                      {"number": 41, "state": "closed",
                       "title": "repurposed by an operator",
                       "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                       "created_at": "2026-12-16T11:59:00Z",
                       "updated_at": "2026-12-16T12:04:00Z",
                       "closed_at": "2026-12-16T12:04:00Z",
                       "html_url": "u41", "body": "b"},
                      when=compensation_lands)
        history = [{"event": "closed", "created_at": "2026-12-16T12:01:00Z"},
                   {"event": "reopened", "created_at": "2026-12-16T12:02:00Z"}]
        if operator_intervenes:
            history += [{"event": "closed", "created_at": "2026-12-16T12:02:30Z"},
                        {"event": "reopened", "created_at": "2026-12-16T12:03:00Z"}]
        history.append({"event": "closed", "created_at": "2026-12-16T12:04:00Z"})
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41/events", history,
                      when=lambda seen: box.get("closed_at") == "2026-12-16T12:04:00Z")
        # The corrective reopen, when the
        # compensation is undone, lands at its
        # own stamp and leaves its own reopened
        # event: the attribution after it reads
        # that event, as GitHub would record it.
        def corrective_lands(seen):
            if seen.json().get("state") != "open":
                return False
            if box.get("closed_at") != "2026-12-16T12:04:00Z" or box.get("corrective_seen"):
                return False
            box.update(state="open", updated_at="2026-12-16T12:05:00Z", closed_at=None,
                       corrective_seen=True)
            return True

        self.gh.route("PATCH", "/repos/tiny-terminal/brain/issues/41",
                      view("2026-12-16T12:05:00Z"), when=corrective_lands)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41",
                      view("2026-12-16T12:05:00Z"),
                      when=lambda seen: box.get("corrective_seen"))
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41/events",
                      history + [{"event": "reopened",
                                  "created_at": "2026-12-16T12:05:00Z"}],
                      when=lambda seen: box.get("corrective_seen"))
        if close_reply is not None:
            self.gh.route("PATCH", "/repos/tiny-terminal/brain/issues/41",
                          close_reply,
                          when=lambda seen: seen.json().get("state") == "closed"
                          and box["updated_at"].endswith("12:02:00Z"))
        if readback_fails:
            # The guard read of the reopened issue
            # answers; the compensating close's
            # readback (the next open read) fails.
            open_reads = {"n": 0}

            def readback_fails_now(seen):
                if box["state"] != "open" or not box["updated_at"].endswith("12:02:00Z"):
                    return False
                open_reads["n"] += 1
                return open_reads["n"] > 1

            self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41",
                          {"message": "Server Error"}, status=500, when=readback_fails_now)
        return actions.close_issue({"repo": "tiny-terminal/brain", "number": 41,
                                    "survivor": 40, "close_not_before": "2026-12-16T12:00:00Z", "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "expect_title_prefix": "the ", "expect_creator": "tiny-terminal", "comment": "duplicate of #40"})

    def test_a_confirmation_reads_retitle_survives_a_failed_later_read(self):
        # The reopen PATCH answers empty, so the
        # confirmation read settles the reopen — and
        # it shows the issue already retitled out of
        # the family. The next read fails. That
        # confirmation evidence is kept apart from
        # the PATCH-only compensation witness: the
        # reopen stands, the undo answers
        # unconfirmed, no compensating close is
        # sent (the read cannot date the retitle to
        # before the PATCH), and no note claims this
        # issue is the open ask. Discarding the
        # evidence would turn a known classification
        # failure into an ordinary success.
        out = self._retitled_reopen(reply_empty=True, guard_fails_after_confirm=True)
        self.assertEqual((out["reopened"], out["undo_unconfirmed"],
                          out["classification_changed"]),
                         (True, True, True))
        self.assertNotIn("reclosed", out)
        self.assertNotIn("reopen_failed", out)
        patches = [r.json() for r in self.gh.requests("PATCH", "/repos/tiny-terminal/brain/issues/41")]
        self.assertEqual(patches, [{"state": "closed", "state_reason": "completed"},
                                   {"state": "open"}])
        self.assertEqual(self.gh.requests("POST"), [])

    def test_a_target_retitled_before_the_close_answers_is_restored(self):
        # The operator repurposes the duplicate while
        # the cleanup close is being sent: the close
        # PATCH's own reply already carries the new
        # title, proving the retitle landed before
        # the PATCH answered. The success path
        # verifies the target, not only the
        # survivor: the close this call made is
        # undone, the repurposed issue stands open
        # again, and the answer names the
        # classification change instead of reporting
        # a successful duplicate close.
        box = self.tracked(41)
        self.standing(40)

        def close_lands_retitled(seen):
            if seen.json().get("state") != "closed":
                return False
            # The retitle persists in the issue itself,
            # not only in the close reply: later GETs
            # and the reopen reply carry it too.
            box.update(state="closed", updated_at="2026-12-16T12:01:00Z",
                       closed_at="2026-12-16T12:01:00Z",
                       title="repurposed by an operator")
            return True

        def repurposed(state, updated_at, closed_at):
            return {"number": 41, "state": state, "title": "repurposed by an operator",
                    "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                    "created_at": "2026-12-16T11:59:00Z", "updated_at": updated_at,
                    "closed_at": closed_at, "html_url": "u41", "body": "b"}

        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41",
                      repurposed("closed", "2026-12-16T12:01:00Z", "2026-12-16T12:01:00Z"),
                      when=lambda seen: box["state"] == "closed" and box.get("title") == "repurposed by an operator")
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41",
                      repurposed("open", "2026-12-16T12:02:00Z", None),
                      when=lambda seen: box["state"] == "open" and box.get("title") == "repurposed by an operator")
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41/events",
                      [{"event": "closed", "created_at": "2026-12-16T12:01:00Z",
                        "actor": {"login": "tiny-terminal"}}],
                      when=lambda seen: box["state"] == "closed")

        self.gh.route("PATCH", "/repos/tiny-terminal/brain/issues/41",
                      {"number": 41, "state": "closed", "title": "repurposed by an operator",
                       "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                       "created_at": "2026-12-16T11:59:00Z",
                       "updated_at": "2026-12-16T12:01:00Z",
                       "closed_at": "2026-12-16T12:01:00Z",
                       "html_url": "u41", "body": "b"},
                      when=close_lands_retitled)

        def reopen_lands(seen):
            if seen.json().get("state") != "open":
                return False
            box.update(state="open", updated_at="2026-12-16T12:02:00Z", closed_at=None)
            return True

        # The reopen reply carries the title the
        # issue stands under, as a real reply
        # would — not the tracked default's
        # pre-retitle title.
        self.gh.route("PATCH", "/repos/tiny-terminal/brain/issues/41",
                      repurposed("open", "2026-12-16T12:02:00Z", None),
                      when=reopen_lands)
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41,
                                   "survivor": 40, "close_not_before": "2026-12-16T12:00:00Z", "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "expect_title_prefix": "the ", "expect_creator": "tiny-terminal", "comment": "duplicate of #40"})
        self.assertEqual((out["classification_changed"], out["reopened"],
                          out["target_restored"]), (True, True, True))
        self.assertEqual((box["state"], box["title"]), ("open", "repurposed by an operator"))
        self.assertNotIn("closed_issue", out)
        patches = [r.json() for r in self.gh.requests("PATCH", "/repos/tiny-terminal/brain/issues/41")]
        self.assertEqual(patches, [{"state": "closed", "state_reason": "completed"},
                                   {"state": "open"}])

    def test_an_operator_close_after_the_restore_is_not_reported_restored(self):
        # The restore reopens the repurposed
        # issue, then an operator closes it again
        # before the explanation's recheck: the
        # answer keeps the reopen as evidence but
        # reports the final closed state and
        # leaves the restoration unconfirmed,
        # instead of telling the caller the issue
        # "has been restored open" and clearing
        # its checkpoint over the operator's
        # close.
        box = self.tracked(41)
        self.standing(40)

        def close_lands_retitled(seen):
            if seen.json().get("state") != "closed":
                return False
            box.update(state="closed", updated_at="2026-12-16T12:01:00Z",
                       closed_at="2026-12-16T12:01:00Z",
                       title="repurposed by an operator")
            return True

        def repurposed(state, updated_at, closed_at):
            return {"number": 41, "state": state, "title": "repurposed by an operator",
                    "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                    "created_at": "2026-12-16T11:59:00Z", "updated_at": updated_at,
                    "closed_at": closed_at, "html_url": "u41", "body": "b"}

        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41",
                      repurposed("closed", "2026-12-16T12:01:00Z", "2026-12-16T12:01:00Z"),
                      when=lambda seen: box["state"] == "closed" and box.get("title") == "repurposed by an operator")
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41/events",
                      [{"event": "closed", "created_at": "2026-12-16T12:01:00Z",
                        "actor": {"login": "tiny-terminal"}}],
                      when=lambda seen: box["state"] == "closed")
        self.gh.route("PATCH", "/repos/tiny-terminal/brain/issues/41",
                      repurposed("closed", "2026-12-16T12:01:00Z", "2026-12-16T12:01:00Z"),
                      when=close_lands_retitled)

        def restore_then_operator_closes(seen):
            if seen.json().get("state") != "open":
                return False
            box.update(state="open", updated_at="2026-12-16T12:02:00Z", closed_at=None)
            box["operator_closed"] = True
            return True

        self.gh.route("PATCH", "/repos/tiny-terminal/brain/issues/41",
                      repurposed("open", "2026-12-16T12:02:00Z", None),
                      when=restore_then_operator_closes)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41",
                      repurposed("closed", "2026-12-16T12:03:00Z", "2026-12-16T12:03:00Z"),
                      when=lambda seen: box.get("operator_closed"))
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41,
                                   "survivor": 40, "close_not_before": "2026-12-16T12:00:00Z", "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "expect_title_prefix": "the ", "expect_creator": "tiny-terminal", "comment": "duplicate of #40"})
        self.assertEqual((out["reopened"], out["undo_unconfirmed"], out["target_state"]),
                         (True, True, "closed"))
        self.assertNotEqual(out.get("target_restored"), True)
        self.assertEqual(out["comment_skipped_subject_changed"], True)
        self.assertEqual(self.gh.requests("POST", "/repos/tiny-terminal/brain/issues/41/comments"), [])

    def test_an_operator_reclose_before_the_restore_patch_is_not_reopened(self):
        # The restore re-verifies its witness at
        # the write: an operator who reopens and
        # recloses the repurposed issue after the
        # restore's read leaves a newer closure
        # standing, and the reopen by number must
        # not undo it.
        box = self.tracked(41)
        self.standing(40)

        def close_lands_retitled(seen):
            if seen.json().get("state") != "closed":
                return False
            box.update(state="closed", updated_at="2026-12-16T12:01:00Z",
                       closed_at="2026-12-16T12:01:00Z",
                       title="repurposed by an operator")
            return True

        reads = {"n": 0}

        def reclosed(seen):
            # Counted on closed-state reads only,
            # and registered last so FakeX's
            # newest-first matching reaches it: the
            # restore's first closed read still
            # names the witness closure; by its
            # at-write re-verification the
            # operator's newer closure stands
            # instead. The events fixture keeps
            # reporting the original closure, so the
            # no-reopen assertion depends on the
            # at-write GET alone.
            if box["state"] != "closed":
                return False
            reads["n"] += 1
            return reads["n"] >= 2

        def view(closed_at, updated_at):
            return {"number": 41, "state": "closed", "title": "repurposed by an operator",
                    "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                    "created_at": "2026-12-16T11:59:00Z", "updated_at": updated_at,
                    "closed_at": closed_at, "html_url": "u41", "body": "b"}

        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41",
                      view("2026-12-16T12:01:00Z", "2026-12-16T12:01:00Z"),
                      when=lambda seen: box["state"] == "closed")
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41",
                      view("2026-12-16T12:03:00Z", "2026-12-16T12:03:00Z"), when=reclosed)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41/events",
                      [{"event": "closed", "created_at": "2026-12-16T12:01:00Z",
                        "actor": {"login": "tiny-terminal"}}],
                      when=lambda seen: box["state"] == "closed")
        self.gh.route("PATCH", "/repos/tiny-terminal/brain/issues/41",
                      view("2026-12-16T12:01:00Z", "2026-12-16T12:01:00Z"),
                      when=close_lands_retitled)
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41,
                                   "survivor": 40, "close_not_before": "2026-12-16T12:00:00Z", "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "expect_title_prefix": "the ", "expect_creator": "tiny-terminal", "comment": "duplicate of #40"})
        self.assertEqual((out["reopen_failed"], out["undo_unconfirmed"]), (True, True))
        patches = [r.json() for r in self.gh.requests("PATCH", "/repos/tiny-terminal/brain/issues/41")]
        self.assertEqual(patches, [{"state": "closed", "state_reason": "completed"}])

    def _restore_scaffold(self, events_routes):
        box = self.tracked(41)
        self.standing(40)

        def close_lands_retitled(seen):
            if seen.json().get("state") != "closed":
                return False
            box.update(state="closed", updated_at="2026-12-16T12:01:00Z",
                       closed_at="2026-12-16T12:01:00Z",
                       title="repurposed by an operator")
            return True

        def repurposed(state, updated_at, closed_at):
            return {"number": 41, "state": state, "title": "repurposed by an operator",
                    "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                    "created_at": "2026-12-16T11:59:00Z", "updated_at": updated_at,
                    "closed_at": closed_at, "html_url": "u41", "body": "b"}

        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41",
                      repurposed("closed", "2026-12-16T12:01:00Z", "2026-12-16T12:01:00Z"),
                      when=lambda seen: box["state"] == "closed" and box.get("title") == "repurposed by an operator")
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41",
                      repurposed("open", "2026-12-16T12:02:00Z", None),
                      when=lambda seen: box["state"] == "open" and box.get("title") == "repurposed by an operator")
        for body, when in events_routes:
            self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41/events", body, when=when)
        self.gh.route("PATCH", "/repos/tiny-terminal/brain/issues/41",
                      repurposed("closed", "2026-12-16T12:01:00Z", "2026-12-16T12:01:00Z"),
                      when=close_lands_retitled)

        def reopen_lands(seen):
            if seen.json().get("state") != "open":
                return False
            box.update(state="open", updated_at="2026-12-16T12:02:00Z", closed_at=None)
            return True

        # The reopen reply carries the title the
        # issue stands under, as a real reply
        # would — not the tracked default's
        # pre-retitle title.
        self.gh.route("PATCH", "/repos/tiny-terminal/brain/issues/41",
                      repurposed("open", "2026-12-16T12:02:00Z", None),
                      when=reopen_lands)
        return box

    def _restore_close(self):
        return actions.close_issue({"repo": "tiny-terminal/brain", "number": 41,
                                    "survivor": 40, "close_not_before": "2026-12-16T12:00:00Z", "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "expect_title_prefix": "the ", "expect_creator": "tiny-terminal", "comment": "duplicate of #40"})

    def test_a_same_second_reopen_and_reclose_is_not_reopened(self):
        # The witness closure, an operator reopen
        # and their reclose share one second: the
        # last event still reads as the witness
        # closure, but the sequence proves the
        # standing closure is the operator's, so
        # the restore sends no reopen.
        self._restore_scaffold([(
            [{"event": "closed", "created_at": "2026-12-16T12:01:00Z",
              "actor": {"login": "tiny-terminal"}},
             {"event": "reopened", "created_at": "2026-12-16T12:01:00Z",
              "actor": {"login": "tiny-terminal"}},
             {"event": "closed", "created_at": "2026-12-16T12:01:00Z",
              "actor": {"login": "tiny-terminal"}}],
            lambda seen: True)])
        out = self._restore_close()
        self.assertEqual((out["reopen_failed"], out["undo_unconfirmed"]), (True, True))
        patches = [r.json() for r in self.gh.requests("PATCH", "/repos/tiny-terminal/brain/issues/41")]
        self.assertEqual(patches, [{"state": "closed", "state_reason": "completed"}])

    def test_the_restore_reads_beyond_the_first_event_page(self):
        # The witness closure sits on page two of
        # the event history: reading page one
        # alone would hand the restore off
        # unconfirmed, so the restore pages until
        # the history is whole and then reopens.
        filler = [{"event": "labeled", "created_at": "2026-12-16T11:59:00Z"}] * 100
        self._restore_scaffold([
            (filler, lambda seen: seen.query.get("page", "1") == "1"),
            ([{"event": "closed", "created_at": "2026-12-16T12:01:00Z",
               "actor": {"login": "tiny-terminal"}}],
             lambda seen: seen.query.get("page") == "2"),
        ])
        out = self._restore_close()
        self.assertEqual((out["classification_changed"], out["reopened"],
                          out["target_restored"]), (True, True, True))
        patches = [r.json() for r in self.gh.requests("PATCH", "/repos/tiny-terminal/brain/issues/41")]
        self.assertEqual(patches, [{"state": "closed", "state_reason": "completed"},
                                   {"state": "open"}])

    def test_a_title_less_restore_reply_still_records_the_reopen(self):
        # The restore's reopen PATCH confirms the
        # open state but carries no title, and the
        # read-back fails: the PATCH's own
        # confirmation records the reopen and
        # invalidates the cached listing, and the
        # undo answers reopened-but-unconfirmed
        # instead of reopen_failed. No explanation
        # posts on an unverified title.
        box = self._restore_scaffold([(
            [{"event": "closed", "created_at": "2026-12-16T12:01:00Z",
              "actor": {"login": "tiny-terminal"}}],
            lambda seen: True)])

        def reopen_lands(seen):
            if seen.json().get("state") != "open":
                return False
            box.update(state="open", updated_at="2026-12-16T12:02:00Z", closed_at=None)
            return True

        self.gh.route("PATCH", "/repos/tiny-terminal/brain/issues/41",
                      {"number": 41, "state": "open", "html_url": "u41"}, when=reopen_lands)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41",
                      {"message": "boom"}, status=503,
                      when=lambda seen: box["state"] == "open"
                      and box["updated_at"].endswith("12:02:00Z"))
        with mock.patch.object(actions.cache, "forget",
                               wraps=actions.cache.forget) as forget:
            out = self._restore_close()
        self.assertEqual((out["reopened"], out["undo_unconfirmed"]), (True, True))
        self.assertNotIn("reopen_failed", out)
        self.assertIsNot(out.get("target_restored"), True)
        self.assertIn("reopen-issue", [r["verb"] for r in ledger()])
        # Both invalidations: the initial close
        # and the restore's reopen each forget
        # the listing, so assert both calls.
        self.assertEqual(forget.call_args_list,
                         [mock.call("issues", "tiny-terminal/brain")] * 2)
        self.assertEqual(self.gh.requests("POST", "/repos/tiny-terminal/brain/issues/41/comments"), [])

    def test_an_already_closed_retitled_duplicate_is_not_a_cleanup_success(self):
        # The target stands closed but retitled
        # out of the selected family while the
        # survivor stands: the hand reports the
        # classification change without claiming
        # the duplicate cleanup succeeded.
        self.tracked(41, title="repurposed by an operator")
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41",
                      {"number": 41, "state": "closed", "title": "repurposed by an operator",
                       "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                       "created_at": "2026-12-16T11:59:00Z",
                       "closed_at": "2026-12-16T12:01:00Z",
                       "html_url": "u41", "body": "b"})
        self.standing(40)
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41,
                                   "survivor": 40, "close_not_before": "2026-12-16T12:00:00Z", "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "expect_title_prefix": "the ", "expect_creator": "tiny-terminal"})
        self.assertEqual(out.get("classification_changed"), True)
        self.assertNotIn("closed_issue", out)
        self.assertNotIn("already_closed", out)

    def test_a_readback_confirmed_survivor_close_persists_no_witness(self):
        # The PATCH reply never said closed; the
        # read-back confirmed the closure. The
        # dispatch row records the confirmed close
        # without a witness, so the unconfirmed
        # reply's words can never authorize a
        # later reopen.
        box = self.tracked(41)
        self.standing(40)

        def close_lands(seen):
            if seen.json().get("state") != "closed":
                return False
            box.update(state="closed", updated_at="2026-12-16T12:01:00Z",
                       closed_at="2026-12-16T12:01:00Z")
            return True

        self.gh.route("PATCH", "/repos/tiny-terminal/brain/issues/41",
                      {"number": 41, "title": "the duplicate",
                       "closed_at": "2026-12-16T12:01:00Z", "html_url": "u41"},
                      when=close_lands)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41",
                      {"number": 41, "state": "closed", "title": "the duplicate",
                       "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                       "created_at": "2026-12-16T11:59:00Z",
                       "updated_at": "2026-12-16T12:01:00Z",
                       "closed_at": "2026-12-16T12:01:00Z",
                       "html_url": "u41", "body": "b"},
                      when=lambda seen: box["state"] == "closed")
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41,
                                   "survivor": 40, "close_not_before": "2026-12-16T12:00:00Z", "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "expect_title_prefix": "the ", "expect_creator": "tiny-terminal"})
        self.assertEqual(out["closed_issue"], "tiny-terminal/brain")
        dispatched = [r for r in ledger() if r["verb"] == "close-issue-dispatched"]
        self.assertEqual(len(dispatched), 1)
        self.assertNotIn("witness_title", json.loads(dispatched[0]["detail"]))

    def test_a_retitle_before_the_reopen_patch_answers_is_closed_back(self):
        # The PATCH reply proves the retitle landed
        # before the reopen answered, so the reopen
        # restored an ask it was never authorized to
        # restore: the guard read still shows this
        # reopen's own open state, the compensating
        # close lands and is confirmed, and only then
        # is the restore recorded.
        out = self._retitled_reopen()
        self.assertEqual((out["reopened"], out["undo_unconfirmed"],
                          out["classification_changed"], out["reclosed"]),
                         (True, True, True, True))
        self.assertNotIn("reopen_failed", out)
        patches = [r.json() for r in self.gh.requests("PATCH", "/repos/tiny-terminal/brain/issues/41")]
        self.assertEqual(patches, [{"state": "closed", "state_reason": "completed"},
                                   {"state": "open"},
                                   {"state": "closed", "state_reason": "completed"}])
        self.assertIn("close-issue", [r["verb"] for r in ledger()])

    def test_an_operator_reopen_after_the_guard_read_is_not_closed_over(self):
        # The guard read matches the witness, but
        # an operator closes and reopens the
        # repurposed issue between that read and
        # the compensating close: the close by
        # number lands on the operator's open
        # state. State confirmation alone must not
        # report it reclosed — the landed close is
        # attributed against the event history,
        # the operator's reopen stands in it, and
        # the compensation is undone instead of
        # overriding their decision.
        out = self._retitled_reopen(operator_intervenes=True)
        self.assertEqual((out["reopened"], out["undo_unconfirmed"],
                          out["classification_changed"], out["operator_handoff"]),
                         (True, True, True, True))
        self.assertNotIn("reclosed", out)
        self.assertEqual(out["target_state"], "open")
        patches = [r.json() for r in self.gh.requests("PATCH", "/repos/tiny-terminal/brain/issues/41")]
        self.assertEqual(patches, [{"state": "closed", "state_reason": "completed"},
                                   {"state": "open"},
                                   {"state": "closed", "state_reason": "completed"},
                                   {"state": "open"}])
        self.assertNotIn("close-issue", [r["verb"] for r in ledger()])

    def test_a_title_restored_before_the_compensation_keeps_the_issue(self):
        # The guard read reports the witness's own
        # stamp but the ask's title restored: the
        # stamp alone does not carry the witness's
        # classification, so the compensation must
        # not close an issue that reads as the ask
        # again. The compensating close is still
        # owed an answer, so the result hands off
        # explicitly and carries the reopen PATCH
        # reply's witness for the caller to persist.
        out = self._retitled_reopen(guard_title="the standing ask")
        self.assertEqual((out["reopened"], out["undo_unconfirmed"],
                          out["classification_changed"], out["operator_handoff"]),
                         (True, True, True, True))
        self.assertEqual((out["reopen_witness_title"], out["reopen_witness_updated_at"]),
                         ("repurposed by an operator", "2026-12-16T12:02:00Z"))
        self.assertNotIn("reclosed", out)
        patches = [r.json() for r in self.gh.requests("PATCH", "/repos/tiny-terminal/brain/issues/41")]
        self.assertEqual(patches, [{"state": "closed", "state_reason": "completed"},
                                   {"state": "open"}])

    def test_an_empty_reply_cannot_witness_a_compensating_close(self):
        # The reopen PATCH answers with an empty
        # reply and the confirmation GET then shows
        # the retitle: the GET cannot date that
        # retitle to before the PATCH, so it is no
        # witness and the undo closes nothing.
        out = self._retitled_reopen(reply_empty=True)
        self.assertEqual((out["reopened"], out["undo_unconfirmed"],
                          out["classification_changed"]),
                         (True, True, True))
        self.assertNotIn("reclosed", out)
        patches = [r.json() for r in self.gh.requests("PATCH", "/repos/tiny-terminal/brain/issues/41")]
        self.assertEqual(patches, [{"state": "closed", "state_reason": "completed"},
                                   {"state": "open"}])

    def test_a_title_less_reply_cannot_date_a_retitle_to_the_reopen(self):
        # The reopen reply carries no title, and the
        # fresh read shows the retitle at the very
        # stamp the reply carries: an operator's
        # retitle after the PATCH leaves that same
        # stamp, so the read cannot order the
        # retitle before the reopen and is no
        # witness. The undo answers unconfirmed and
        # sends no compensating close.
        out = self._retitled_reopen(reply_title=False)
        self.assertEqual((out["reopened"], out["undo_unconfirmed"],
                          out["classification_changed"]),
                         (True, True, True))
        self.assertNotIn("reopen_failed", out)
        self.assertNotIn("reclosed", out)
        patches = [r.json() for r in self.gh.requests("PATCH", "/repos/tiny-terminal/brain/issues/41")]
        self.assertEqual(patches, [{"state": "closed", "state_reason": "completed"},
                                   {"state": "open"}])

    def test_a_swapped_out_of_family_title_at_the_witness_stamp_keeps_the_issue(self):
        # The witness proves the retitle, but the
        # guard read shows a different out-of-family
        # title at the witness's own stamp: an
        # operator edited the issue since the
        # witness, and closing over that edit would
        # overwrite it, so the compensation must
        # not close.
        out = self._retitled_reopen(guard_title="independent request")
        self.assertEqual((out["reopened"], out["undo_unconfirmed"],
                          out["classification_changed"]),
                         (True, True, True))
        self.assertNotIn("reopen_failed", out)
        self.assertNotIn("reclosed", out)
        patches = [r.json() for r in self.gh.requests("PATCH", "/repos/tiny-terminal/brain/issues/41")]
        self.assertEqual(patches, [{"state": "closed", "state_reason": "completed"},
                                   {"state": "open"}])

    def test_a_retitle_after_a_title_less_reply_is_not_reversed(self):
        # The reopen reply carries no title, and the
        # fresh read's stamp moved past the reply's:
        # the retitle it shows landed after the
        # reply, an operator's decision after a
        # valid reopen, so the read is no witness
        # and the undo closes nothing.
        out = self._retitled_reopen(reply_title=False,
                                    guard_updated_at="2026-12-16T12:03:00Z")
        self.assertEqual((out["reopened"], out["undo_unconfirmed"],
                          out["classification_changed"]),
                         (True, True, True))
        self.assertNotIn("reclosed", out)
        patches = [r.json() for r in self.gh.requests("PATCH", "/repos/tiny-terminal/brain/issues/41")]
        self.assertEqual(patches, [{"state": "closed", "state_reason": "completed"},
                                   {"state": "open"}])

    def test_an_operator_reopen_between_the_witness_and_the_compensation_keeps_the_issue(self):
        # The witness proves the retitle, but the
        # guard read shows the open state moved past
        # the witness's stamp: an operator closed and
        # reopened the repurposed issue in between,
        # so the open state is theirs now and the
        # compensation must not close it.
        out = self._retitled_reopen(guard_updated_at="2026-12-16T12:03:00Z")
        self.assertEqual((out["reopened"], out["undo_unconfirmed"],
                          out["classification_changed"]),
                         (True, True, True))
        self.assertNotIn("reclosed", out)
        patches = [r.json() for r in self.gh.requests("PATCH", "/repos/tiny-terminal/brain/issues/41")]
        self.assertEqual(patches, [{"state": "closed", "state_reason": "completed"},
                                   {"state": "open"}])

    def test_an_unconfirmed_compensating_close_is_not_recorded(self):
        # The compensating close PATCH answers without
        # confirming the close and the readback still
        # shows the issue open: the restore is
        # reported failed and no close is recorded,
        # instead of claiming a restore GitHub never
        # confirmed.
        out = self._retitled_reopen(
            close_reply={"number": 41, "state": "open",
                         "updated_at": "2026-12-16T12:02:00Z",
                         "closed_at": None, "html_url": "u41"})
        self.assertEqual((out["reopened"], out["undo_unconfirmed"],
                          out["classification_changed"], out["restore_failed"]),
                         (True, True, True, True))
        # The readback showed the issue open: that
        # observed state rides the answer beside
        # restore_failed, not "unknown".
        self.assertEqual(out["target_state"], "open")
        self.assertNotIn("reclosed", out)
        self.assertNotIn("close-issue", [r["verb"] for r in ledger()])

    def test_an_unconfirmed_compensating_close_with_an_unreadable_readback_stays_unknown(self):
        # The compensating close is unconfirmed and
        # its readback cannot be read either: no
        # state was observed, so the answer keeps
        # "unknown" beside restore_failed and still
        # records no close.
        out = self._retitled_reopen(
            close_reply={"number": 41, "state": "open",
                         "updated_at": "2026-12-16T12:02:00Z",
                         "closed_at": None, "html_url": "u41"},
            readback_fails=True)
        self.assertEqual((out["restore_failed"], out["target_state"]), (True, "unknown"))
        self.assertNotIn("reclosed", out)
        self.assertNotIn("close-issue", [r["verb"] for r in ledger()])

    def test_a_confirmed_compensating_close_invalidates_before_its_readback_decides(self):
        # The compensating PATCH reply itself
        # confirms closed, but the readback then
        # reads open, so the answer is the
        # unconfirmed restore. A listing read in
        # the gap between the PATCH and the
        # readback can cache closed: the reply's
        # own confirmation invalidates the
        # listing before the readback decides.
        with mock.patch.object(actions.cache, "forget",
                               wraps=actions.cache.forget) as forget:
            out = self._retitled_reopen(
                close_reply={"number": 41, "state": "closed",
                             "title": "repurposed by an operator",
                             "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                             "created_at": "2026-12-16T11:59:00Z",
                             "updated_at": "2026-12-16T12:04:00Z",
                             "closed_at": "2026-12-16T12:04:00Z",
                             "html_url": "u41", "body": "b"})
        self.assertEqual((out["restore_failed"], out["target_state"]), (True, "open"))
        # Three invalidations: the close, the
        # reopen, and the compensating PATCH
        # whose own reply confirmed closed.
        self.assertEqual(forget.call_count, 3)
        forget.assert_called_with("issues", "tiny-terminal/brain")

    def _corrective_scaffold(self, corrective_stamp, raced,
                             corrective_reply_witness=True,
                             restore_raced=False,
                             restore_successor=False,
                             fallback_operator=False,
                             repair_raced=False,
                             repair_rescan_incomplete=False,
                             prescan_raced=False,
                             final_raced=False,
                             successor_retitled=False,
                             successor_reply_retitled=False,
                             retitle_reopen_raced=False,
                             retitle_reopen_reversed=False,
                             restore_prescan_raced=False,
                             comp_reply_retitled=False,
                             comp_raced=False,
                             comp_restore_retitled_during_prescan=False,
                             comp_restore_raced=False,
                             comp_restore_borrowed_stamp=False,
                             comp_repair_retitled_during_postscan=False,
                             comp_final_overwrite=False,
                             comp_final_retitled_during_finalscan=False,
                             comp_final_repair_reversed=False,
                             term_restore_readback_open=False,
                             term_restore_borrowed_stamp=False,
                             term_restore_retitled=False,
                             term_restore_overwrite=False,
                             term_repair_retitled=False,
                             comp_retitled_during_scan=False,
                             comp_reply_unconfirmed=False,
                             stamp_reopen_dup=False,
                             corrective_rescan_raced=False,
                             corrective_patch_raced=False,
                             final_scan_incomplete=False):
        # The retitle lands before the reopen
        # PATCH answers (12:02), an operator
        # closes and reopens the repurposed
        # issue after the guard read (12:02:30,
        # 12:03), and the compensating close
        # lands at 12:04 on their open state:
        # attribution intervenes, so a
        # corrective reopen is owed. The
        # corrective PATCH answers at
        # CORRECTIVE_STAMP. With RACED, the
        # operator reopened and reclosed again
        # (12:04:30, 12:05) after the standing
        # check, so the corrective reopen
        # reversed their closure, not this
        # close's.
        survivor = {"number": 40, "state": "open", "title": "the standing ask",
                    "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                    "created_at": "2026-12-16T11:59:00Z", "html_url": "u40", "body": "b"}
        box = self.tracked(41)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/40", survivor)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/40",
                      dict(survivor, state="closed"),
                      when=lambda seen: box["state"] == "closed")

        def view(state, updated_at, closed_at):
            return {"number": 41, "state": state, "title": "repurposed by an operator",
                    "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                    "created_at": "2026-12-16T11:59:00Z", "updated_at": updated_at,
                    "closed_at": closed_at, "html_url": "u41", "body": "b"}

        def reopen_lands_retitled(seen):
            if seen.json().get("state") != "open" or box.get("reopen_seen"):
                return False
            box.update(state="open", updated_at="2026-12-16T12:02:00Z", closed_at=None,
                       title="repurposed by an operator", reopen_seen=True)
            return True

        self.gh.route("PATCH", "/repos/tiny-terminal/brain/issues/41",
                      view("open", "2026-12-16T12:02:00Z", None), when=reopen_lands_retitled)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41",
                      view("open", "2026-12-16T12:02:00Z", None),
                      when=lambda seen: box["state"] == "open"
                      and box["updated_at"].endswith("12:02:00Z"))

        def compensation_lands(seen):
            if seen.json().get("state") != "closed" or box.get("comp_seen"):
                return False
            if not box["updated_at"].endswith("12:02:00Z"):
                return False
            box.update(state="closed", updated_at="2026-12-16T12:04:00Z",
                       closed_at="2026-12-16T12:04:00Z", comp_seen=True)
            return True

        self.gh.route("PATCH", "/repos/tiny-terminal/brain/issues/41",
                      view("closed", "2026-12-16T12:04:00Z", "2026-12-16T12:04:00Z"),
                      when=compensation_lands)

        history = [{"event": "closed", "created_at": "2026-12-16T12:01:00Z"},
                   {"event": "reopened", "created_at": "2026-12-16T12:02:00Z"},
                   {"event": "closed", "created_at": "2026-12-16T12:02:30Z"},
                   {"event": "reopened", "created_at": "2026-12-16T12:03:00Z"},
                   {"event": "closed", "created_at": "2026-12-16T12:04:00Z"}]
        if stamp_reopen_dup:
            history.insert(2, {"event": "reopened",
                               "created_at": "2026-12-16T12:02:01Z"})
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41/events", history,
                      when=lambda seen: box.get("comp_seen") and not box.get("corrective_seen"))

        def corrective_lands(seen):
            if seen.json().get("state") != "open" or not box.get("comp_seen"):
                return False
            if box.get("corrective_seen"):
                return False
            box.update(state="open", updated_at=corrective_stamp, closed_at=None,
                       corrective_seen=True)
            return True

        corrective_reply = (view("open", corrective_stamp, None)
                            if corrective_reply_witness else
                            {"number": 41, "state": "open",
                             "user": {"login": "tiny-terminal"}, "labels": [],
                             "comments": 0,
                             "created_at": "2026-12-16T11:59:00Z",
                             "closed_at": None, "html_url": "u41", "body": "b"})
        self.gh.route("PATCH", "/repos/tiny-terminal/brain/issues/41",
                      corrective_reply, when=corrective_lands)
        get_stamp = ("2026-12-16T12:06:00Z" if fallback_operator
                     else corrective_stamp)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41",
                      view("open", get_stamp, None),
                      when=lambda seen: box.get("corrective_seen") and box["state"] == "open")
        after = list(history)
        if raced:
            after += [{"event": "reopened", "created_at": "2026-12-16T12:04:30Z"},
                      {"event": "closed", "created_at": "2026-12-16T12:05:00Z"}]
        after.append({"event": "reopened", "created_at": corrective_stamp})
        if fallback_operator:
            after += [{"event": "closed", "created_at": "2026-12-16T12:05:30Z"},
                      {"event": "reopened", "created_at": "2026-12-16T12:06:00Z"}]
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41/events", after,
                      when=lambda seen: box.get("corrective_seen") and not box.get("restore_seen"))

        def restore_lands(seen):
            if seen.json().get("state") != "closed" or not box.get("corrective_seen"):
                return False
            if box.get("restore_seen"):
                return False
            box.update(state="closed", updated_at="2026-12-16T12:07:00Z",
                       closed_at="2026-12-16T12:07:00Z", restore_seen=True,
                       issue_reads_at_restore=len(
                           [s for s in self.gh.seen
                            if s.method == "GET"
                            and s.path
                            == "/repos/tiny-terminal/brain/issues/41"]))
            return True

        self.gh.route("PATCH", "/repos/tiny-terminal/brain/issues/41",
                      view("closed", "2026-12-16T12:07:00Z", "2026-12-16T12:07:00Z"),
                      when=restore_lands)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41",
                      view("closed", "2026-12-16T12:07:00Z", "2026-12-16T12:07:00Z"),
                      when=lambda seen: box.get("restore_seen")
                      and box["state"] == "closed"
                      and not box.get("successor_restore_seen"))

        restore_events = after + [{"event": "closed",
                                   "created_at": "2026-12-16T12:07:00Z"}]
        if restore_raced:
            restore_events = after + [
                {"event": "closed", "created_at": "2026-12-16T12:06:30Z"},
                {"event": "reopened", "created_at": "2026-12-16T12:06:45Z"},
                {"event": "closed", "created_at": "2026-12-16T12:07:00Z"}]
        if restore_successor:
            restore_events = restore_events + [
                {"event": "reopened", "created_at": "2026-12-16T12:07:00Z"},
                {"event": "closed", "created_at": "2026-12-16T12:07:01Z"}]
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41/events",
                      restore_events,
                      when=lambda seen: box.get("restore_seen")
                      and not box.get("repair_seen"))

        repair_stamp = ("2026-12-16T12:09:00Z" if repair_raced
                        else "2026-12-16T12:08:00Z")

        def repair_lands(seen):
            if seen.json().get("state") != "open" or not box.get("restore_seen"):
                return False
            if box.get("repair_seen"):
                return False
            # Counted from the fake's seen
            # list directly: a route predicate
            # runs under the fake's lock, so
            # requests() would deadlock here.
            box.update(state="open", updated_at=repair_stamp,
                       closed_at=None, repair_seen=True,
                       events_at_repair=len(
                           [s for s in self.gh.seen
                            if s.method == "GET"
                            and s.path
                            == "/repos/tiny-terminal/brain/issues/41/events"]))
            return True

        self.gh.route("PATCH", "/repos/tiny-terminal/brain/issues/41",
                      view("open", repair_stamp, None),
                      when=repair_lands)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41",
                      view("open", repair_stamp, None),
                      when=lambda seen: box.get("repair_seen")
                      and box["state"] == "open"
                      and not box.get("successor_restore_seen"))
        post_repair = list(restore_events)
        if repair_raced:
            post_repair += [
                {"event": "reopened", "created_at": "2026-12-16T12:07:30Z"},
                {"event": "closed", "created_at": "2026-12-16T12:08:00Z"}]
        post_repair.append({"event": "reopened", "created_at": repair_stamp})
        rescan_events = list(post_repair)
        if repair_rescan_incomplete:
            rescan_events.append({"event": "closed",
                                  "created_at": "not-a-stamp"})
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41/events",
                      rescan_events,
                      when=lambda seen: box.get("repair_seen")
                      and not box.get("successor_restore_seen"))
        if prescan_raced:
            # The maintainer closes and reopens
            # (12:09:30, 12:09:45) after the
            # repair attribution scan and the
            # standing read, so only a fresh
            # scan taken immediately before the
            # successor-restoring close can see
            # their newer open state: it is the
            # second events read after the
            # repair PATCH. Registered after
            # the rescan route so the fake
            # (newest route first) offers it
            # before the clean rescan answer.
            def prescan_events(seen):
                if (not box.get("repair_seen")
                        or box.get("successor_restore_seen")):
                    return False
                reads = [s for s in self.gh.seen
                         if s.method == "GET"
                         and s.path
                         == "/repos/tiny-terminal/brain/issues/41/events"]
                return len(reads) >= box.get("events_at_repair", 0) + 2

            self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41/events",
                          post_repair + [
                              {"event": "closed",
                               "created_at": "2026-12-16T12:09:30Z"},
                              {"event": "reopened",
                               "created_at": "2026-12-16T12:09:45Z"}],
                          when=prescan_events)

        if successor_retitled:
            def retitled_view(seen):
                if (not box.get("repair_seen")
                        or box.get("successor_restore_seen")):
                    return False
                reads = [s for s in self.gh.seen
                         if s.method == "GET"
                         and s.path
                         == "/repos/tiny-terminal/brain/issues/41/events"]
                return len(reads) >= box.get("events_at_repair", 0) + 2

            self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41",
                          dict(view("open", "2026-12-16T12:09:50Z", None),
                               title="retitled by a maintainer"),
                          when=retitled_view)

        def successor_restore_lands(seen):
            if seen.json().get("state") != "closed" or not box.get("repair_seen"):
                return False
            if box.get("successor_restore_seen"):
                return False
            box.update(state="closed", updated_at="2026-12-16T12:10:00Z",
                       closed_at="2026-12-16T12:10:00Z",
                       successor_restore_seen=True,
                       events_at_successor=len(
                           [s for s in self.gh.seen
                            if s.method == "GET"
                            and s.path
                            == "/repos/tiny-terminal/brain/issues/41/events"]))
            return True

        successor_reply = view("closed", "2026-12-16T12:10:00Z",
                               "2026-12-16T12:10:00Z")
        if successor_reply_retitled:
            successor_reply = dict(successor_reply,
                                   title="retitled by a maintainer")
        self.gh.route("PATCH", "/repos/tiny-terminal/brain/issues/41",
                      successor_reply,
                      when=successor_restore_lands)
        successor_closed_view = view("closed", "2026-12-16T12:10:00Z",
                                     "2026-12-16T12:10:00Z")
        if successor_reply_retitled:
            successor_closed_view = dict(
                successor_closed_view, title="retitled by a maintainer")
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41",
                      successor_closed_view,
                      when=lambda seen: box.get("successor_restore_seen")
                      and not box.get("final_reopen_seen"))
        final_events = post_repair + [{"event": "closed",
                                       "created_at": "2026-12-16T12:10:00Z"}]
        if final_raced:
            # The maintainer closes and reopens
            # (12:09:30, 12:09:45) after every
            # pre-PATCH check and before the
            # successor-restoring close lands
            # at 12:10, so that close reverses
            # their newer open state and only
            # the final scan can see it.
            final_events = post_repair + [
                {"event": "closed", "created_at": "2026-12-16T12:09:30Z"},
                {"event": "reopened", "created_at": "2026-12-16T12:09:45Z"},
                {"event": "closed", "created_at": "2026-12-16T12:10:00Z"}]
        if final_scan_incomplete:
            final_events = final_events + [
                {"event": "closed", "created_at": "not-a-stamp"}]
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41/events",
                      final_events,
                      when=lambda seen: box.get("successor_restore_seen")
                      and not box.get("final_reopen_seen"))
        if final_raced:
            def final_reopen_lands(seen):
                if (seen.json().get("state") != "open"
                        or not box.get("successor_restore_seen")):
                    return False
                if box.get("final_reopen_seen"):
                    return False
                box.update(state="open",
                           updated_at="2026-12-16T12:11:00Z",
                           closed_at=None, final_reopen_seen=True)
                return True

            self.gh.route("PATCH", "/repos/tiny-terminal/brain/issues/41",
                          view("open", "2026-12-16T12:11:00Z", None),
                          when=final_reopen_lands)
            self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41",
                          view("open", "2026-12-16T12:11:00Z", None),
                          when=lambda seen: box.get("final_reopen_seen")
                          and box["state"] == "open")
            verify_events = final_events + [
                {"event": "reopened",
                 "created_at": "2026-12-16T12:11:00Z"}]
            if corrective_patch_raced:
                verify_events = final_events + [
                    {"event": "reopened",
                     "created_at": "2026-12-16T12:10:30Z"},
                    {"event": "closed",
                     "created_at": "2026-12-16T12:10:45Z"},
                    {"event": "reopened",
                     "created_at": "2026-12-16T12:11:00Z"}]
            self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41/events",
                          verify_events,
                          when=lambda seen: box.get("final_reopen_seen")
                          and not box.get("maint_restore_seen"))
            if restore_prescan_raced:
                def restore_prescan_events(seen):
                    if (not box.get("final_reopen_seen")
                            or box.get("maint_restore_seen")):
                        return False
                    reads = [s for s in self.gh.seen
                             if s.method == "GET"
                             and s.path
                             == "/repos/tiny-terminal/brain/issues/41/events"]
                    return len(reads) >= box.get(
                        "events_at_successor", 0) + 4

                self.gh.route(
                    "GET", "/repos/tiny-terminal/brain/issues/41/events",
                    verify_events + [
                        {"event": "closed",
                         "created_at": "2026-12-16T12:11:30Z"},
                        {"event": "reopened",
                         "created_at": "2026-12-16T12:11:45Z"}],
                    when=restore_prescan_events)
            if corrective_rescan_raced:
                def rescan_raced(seen):
                    if (not box.get("successor_restore_seen")
                            or box.get("final_reopen_seen")):
                        return False
                    reads = [s for s in self.gh.seen
                             if s.method == "GET"
                             and s.path
                             == "/repos/tiny-terminal/brain/issues/41/events"]
                    return len(reads) >= box.get(
                        "events_at_successor", 0) + 2

                self.gh.route(
                    "GET", "/repos/tiny-terminal/brain/issues/41/events",
                    final_events + [
                        {"event": "reopened",
                         "created_at": "2026-12-16T12:10:30Z"},
                        {"event": "closed",
                         "created_at": "2026-12-16T12:10:45Z"}],
                    when=rescan_raced)
            if corrective_patch_raced:
                def maint_restore_lands(seen):
                    if (seen.json().get("state") != "closed"
                            or not box.get("final_reopen_seen")):
                        return False
                    if box.get("maint_restore_seen"):
                        return False
                    box.update(state="closed",
                               updated_at="2026-12-16T12:12:00Z",
                               closed_at="2026-12-16T12:12:00Z",
                               maint_restore_seen=True)
                    return True

                self.gh.route(
                    "PATCH", "/repos/tiny-terminal/brain/issues/41",
                    view("closed", "2026-12-16T12:12:00Z",
                         "2026-12-16T12:12:00Z"),
                    when=maint_restore_lands)
                self.gh.route(
                    "GET", "/repos/tiny-terminal/brain/issues/41",
                    view("closed", "2026-12-16T12:12:00Z",
                         "2026-12-16T12:12:00Z"),
                    when=lambda seen: box.get("maint_restore_seen"))
                self.gh.route(
                    "GET", "/repos/tiny-terminal/brain/issues/41/events",
                    verify_events + [
                        {"event": "closed",
                         "created_at": "2026-12-16T12:12:00Z"}],
                    when=lambda seen: box.get("maint_restore_seen"))
        if successor_reply_retitled:
            def retitled_reopen_lands(seen):
                if (seen.json().get("state") != "open"
                        or not box.get("successor_restore_seen")):
                    return False
                if box.get("final_reopen_seen"):
                    return False
                box.update(state="open",
                           updated_at="2026-12-16T12:11:00Z",
                           closed_at=None, final_reopen_seen=True)
                return True

            self.gh.route("PATCH", "/repos/tiny-terminal/brain/issues/41",
                          dict(view("open", "2026-12-16T12:11:00Z", None),
                               title="retitled by a maintainer"),
                          when=retitled_reopen_lands)
            self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41",
                          dict(view("open", "2026-12-16T12:11:00Z", None),
                               title="retitled by a maintainer"),
                          when=lambda seen: box.get("final_reopen_seen"))
            retitle_verify_events = final_events + [
                {"event": "reopened",
                 "created_at": "2026-12-16T12:11:00Z"}]
            if retitle_reopen_reversed:
                retitle_verify_events = final_events + [
                    {"event": "reopened",
                     "created_at": "2026-12-16T12:10:30Z"},
                    {"event": "closed",
                     "created_at": "2026-12-16T12:10:45Z"},
                    {"event": "reopened",
                     "created_at": "2026-12-16T12:11:00Z"}]
            self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41/events",
                          retitle_verify_events,
                          when=lambda seen: box.get("final_reopen_seen")
                          and not box.get("maint_restore_seen"))
            if retitle_reopen_raced:
                def retitle_raced(seen):
                    if (not box.get("successor_restore_seen")
                            or box.get("final_reopen_seen")):
                        return False
                    reads = [s for s in self.gh.seen
                             if s.method == "GET"
                             and s.path
                             == "/repos/tiny-terminal/brain/issues/41/events"]
                    return len(reads) >= box.get(
                        "events_at_successor", 0) + 1

                self.gh.route(
                    "GET", "/repos/tiny-terminal/brain/issues/41/events",
                    final_events + [
                        {"event": "reopened",
                         "created_at": "2026-12-16T12:10:30Z"},
                        {"event": "closed",
                         "created_at": "2026-12-16T12:10:45Z"}],
                    when=retitle_raced)
                self.gh.route(
                    "GET", "/repos/tiny-terminal/brain/issues/41",
                    dict(view("closed", "2026-12-16T12:10:45Z",
                              "2026-12-16T12:10:45Z"),
                         title="retitled by a maintainer"),
                    when=lambda seen: box.get("successor_restore_seen")
                    and not box.get("final_reopen_seen")
                    and len([s for s in self.gh.seen
                             if s.method == "GET"
                             and s.path
                             == "/repos/tiny-terminal/brain/issues/41/events"])
                    >= box.get("events_at_successor", 0) + 1)
            if retitle_reopen_reversed:
                def retitle_restore_lands(seen):
                    if (seen.json().get("state") != "closed"
                            or not box.get("final_reopen_seen")):
                        return False
                    if box.get("maint_restore_seen"):
                        return False
                    box.update(state="closed",
                               updated_at="2026-12-16T12:12:00Z",
                               closed_at="2026-12-16T12:12:00Z",
                               maint_restore_seen=True)
                    return True

                self.gh.route(
                    "PATCH", "/repos/tiny-terminal/brain/issues/41",
                    dict(view("closed", "2026-12-16T12:12:00Z",
                              "2026-12-16T12:12:00Z"),
                         title="retitled by a maintainer"),
                    when=retitle_restore_lands)
                self.gh.route(
                    "GET", "/repos/tiny-terminal/brain/issues/41",
                    dict(view("closed", "2026-12-16T12:12:00Z",
                              "2026-12-16T12:12:00Z"),
                         title="retitled by a maintainer"),
                    when=lambda seen: box.get("maint_restore_seen"))
                self.gh.route(
                    "GET", "/repos/tiny-terminal/brain/issues/41/events",
                    retitle_verify_events + [
                        {"event": "closed",
                         "created_at": "2026-12-16T12:12:00Z"}],
                    when=lambda seen: box.get("maint_restore_seen"))
        if comp_reply_retitled:
            comp_reply = dict(view("closed", "2026-12-16T12:07:00Z",
                                   "2026-12-16T12:07:00Z"),
                              title="retitled by a maintainer")
            if comp_reply_unconfirmed:
                # The PATCH reply omits its state:
                # only the readback confirms the
                # close, so the reply's title is
                # no retitle witness.
                comp_reply = {k: v for k, v in comp_reply.items()
                              if k != "state"}
            self.gh.route(
                "PATCH", "/repos/tiny-terminal/brain/issues/41",
                comp_reply,
                when=restore_lands)
            self.gh.route(
                "GET", "/repos/tiny-terminal/brain/issues/41",
                dict(view("closed", "2026-12-16T12:07:00Z",
                          "2026-12-16T12:07:00Z"),
                     title="retitled by a maintainer"),
                when=lambda seen: box.get("restore_seen")
                and not box.get("comp_reopen_seen"))

            def comp_reopen_lands(seen):
                if (seen.json().get("state") != "open"
                        or not box.get("restore_seen")):
                    return False
                if box.get("comp_reopen_seen"):
                    return False
                box.update(state="open",
                           updated_at="2026-12-16T12:08:00Z",
                           closed_at=None, comp_reopen_seen=True,
                           events_at_comp_reopen=len(
                               [s for s in self.gh.seen
                                if s.method == "GET"
                                and s.path
                                == "/repos/tiny-terminal/brain/issues/41/events"]))
                return True

            self.gh.route(
                "PATCH", "/repos/tiny-terminal/brain/issues/41",
                dict(view("open", "2026-12-16T12:08:00Z", None),
                     title="retitled by a maintainer"),
                when=comp_reopen_lands)
            self.gh.route(
                "GET", "/repos/tiny-terminal/brain/issues/41",
                dict(view("open", "2026-12-16T12:08:00Z", None),
                     title="retitled by a maintainer"),
                when=lambda seen: box.get("comp_reopen_seen"))
            if comp_retitled_during_scan:
                # The maintainer retitles the
                # closed issue during the
                # compensation's event scan: the
                # binding read (first issue read
                # after the restore) still names
                # the close's title, every later
                # read names the new one. The
                # scan retains only closed and
                # reopened events, so only a
                # re-read after it can refuse.
                def scan_retitled(seen):
                    if (not box.get("restore_seen")
                            or box.get("comp_reopen_seen")):
                        return False
                    reads = [s for s in self.gh.seen
                             if s.method == "GET"
                             and s.path
                             == "/repos/tiny-terminal/brain/issues/41"]
                    return len(reads) >= box.get(
                        "issue_reads_at_restore", 0) + 3

                self.gh.route(
                    "GET", "/repos/tiny-terminal/brain/issues/41",
                    dict(view("closed", "2026-12-16T12:07:00Z",
                              "2026-12-16T12:07:00Z"),
                         title="retitled again during the scan"),
                    when=scan_retitled)
            if comp_raced:
                # The maintainer reopens and
                # recloses (12:07:30, 12:07:45)
                # between the compensation's
                # scan and its reopen PATCH, so
                # the PATCH at 12:08 reverses
                # their closure, not the restore
                # close's: only post-PATCH
                # attribution can see it, and
                # their closure is owed a
                # restore bound to the reopen
                # witness.
                self.gh.route(
                    "GET", "/repos/tiny-terminal/brain/issues/41/events",
                    restore_events + [
                        {"event": "reopened",
                         "created_at": "2026-12-16T12:07:30Z"},
                        {"event": "closed",
                         "created_at": "2026-12-16T12:07:45Z"},
                        {"event": "reopened",
                         "created_at": "2026-12-16T12:08:00Z"}],
                    when=lambda seen: box.get("comp_reopen_seen")
                    and not box.get("maint_restore_seen"))

                def maint_restore_lands(seen):
                    if (seen.json().get("state") != "closed"
                            or not box.get("comp_reopen_seen")):
                        return False
                    if box.get("maint_restore_seen"):
                        return False
                    box.update(state="closed",
                               updated_at="2026-12-16T12:09:00Z",
                               closed_at="2026-12-16T12:09:00Z",
                               maint_restore_seen=True,
                               events_at_maint_restore=len(
                                   [s for s in self.gh.seen
                                    if s.method == "GET"
                                    and s.path
                                    == "/repos/tiny-terminal/brain/issues/41/events"]))
                    return True

                self.gh.route(
                    "PATCH", "/repos/tiny-terminal/brain/issues/41",
                    dict(view("closed", "2026-12-16T12:09:00Z",
                              "2026-12-16T12:09:00Z"),
                         title="retitled by a maintainer"),
                    when=maint_restore_lands)
                self.gh.route(
                    "GET", "/repos/tiny-terminal/brain/issues/41",
                    dict(view("closed", "2026-12-16T12:09:00Z",
                              "2026-12-16T12:09:00Z"),
                         title="retitled by a maintainer"),
                    when=lambda seen: box.get("maint_restore_seen"))
                self.gh.route(
                    "GET", "/repos/tiny-terminal/brain/issues/41/events",
                    restore_events + [
                        {"event": "reopened",
                         "created_at": "2026-12-16T12:07:30Z"},
                        {"event": "closed",
                         "created_at": "2026-12-16T12:07:45Z"},
                        {"event": "reopened",
                         "created_at": "2026-12-16T12:08:00Z"},
                        {"event": "closed",
                         "created_at": "2026-12-16T12:09:00Z"}],
                    when=lambda seen: box.get("maint_restore_seen"))
            if comp_restore_retitled_during_prescan:
                # The maintainer retitles the
                # reopened issue during the
                # restore's prescan — the second
                # events read after the
                # compensating reopen (the
                # attribution scan is the
                # first). The scan retains only
                # closed and reopened events, so
                # only a witness re-read after
                # it can refuse the close.
                def prescan_retitled(seen):
                    if (not box.get("comp_reopen_seen")
                            or box.get("maint_restore_seen")):
                        return False
                    reads = [s for s in self.gh.seen
                             if s.method == "GET"
                             and s.path
                             == "/repos/tiny-terminal/brain/issues/41/events"]
                    return len(reads) >= box.get(
                        "events_at_comp_reopen", 0) + 2

                self.gh.route(
                    "GET", "/repos/tiny-terminal/brain/issues/41",
                    dict(view("open", "2026-12-16T12:08:30Z", None),
                         title="retitled again during the prescan"),
                    when=prescan_retitled)
            if comp_restore_raced:
                # The maintainer closes and
                # reopens (12:08:30, 12:08:45)
                # after the restore's prescan
                # and before its close PATCH
                # lands at 12:09, so the close
                # closes their newer open
                # state: only the post-close
                # scan can see the intervening
                # reopen, and their open state
                # is owed a repair reopen.
                raced_events = restore_events + [
                    {"event": "reopened",
                     "created_at": "2026-12-16T12:07:30Z"},
                    {"event": "closed",
                     "created_at": "2026-12-16T12:07:45Z"},
                    {"event": "reopened",
                     "created_at": "2026-12-16T12:08:00Z"},
                    {"event": "closed",
                     "created_at": "2026-12-16T12:08:30Z"},
                    {"event": "reopened",
                     "created_at": "2026-12-16T12:08:45Z"},
                    {"event": "closed",
                     "created_at": "2026-12-16T12:09:00Z"}]
                self.gh.route(
                    "GET", "/repos/tiny-terminal/brain/issues/41/events",
                    raced_events,
                    when=lambda seen: box.get("maint_restore_seen")
                    and not box.get("comp_repair_seen"))

                def comp_repair_lands(seen):
                    if (seen.json().get("state") != "open"
                            or not box.get("maint_restore_seen")):
                        return False
                    if box.get("comp_repair_seen"):
                        return False
                    box.update(state="open",
                               updated_at="2026-12-16T12:10:00Z",
                               closed_at=None, comp_repair_seen=True)
                    return True

                self.gh.route(
                    "PATCH", "/repos/tiny-terminal/brain/issues/41",
                    dict(view("open", "2026-12-16T12:10:00Z", None),
                         title="retitled by a maintainer"),
                    when=comp_repair_lands)
                self.gh.route(
                    "GET", "/repos/tiny-terminal/brain/issues/41",
                    dict(view("open", "2026-12-16T12:10:00Z", None),
                         title="retitled by a maintainer"),
                    when=lambda seen: box.get("comp_repair_seen"))
                self.gh.route(
                    "GET", "/repos/tiny-terminal/brain/issues/41/events",
                    raced_events + [
                        {"event": "reopened",
                         "created_at": "2026-12-16T12:10:00Z"}],
                    when=lambda seen: box.get("comp_repair_seen"))
            if comp_restore_borrowed_stamp:
                # The restore PATCH reply never
                # says closed, and the readback's
                # closure stamp (12:09:30) is a
                # maintainer's newer closure over
                # their reopen (12:08:45): only
                # the reply's own stamp may
                # authorize a repair reopen, so
                # the borrowed stamp must not
                # reopen their closure.
                borrowed_events = restore_events + [
                    {"event": "reopened",
                     "created_at": "2026-12-16T12:07:30Z"},
                    {"event": "closed",
                     "created_at": "2026-12-16T12:07:45Z"},
                    {"event": "reopened",
                     "created_at": "2026-12-16T12:08:00Z"},
                    {"event": "closed",
                     "created_at": "2026-12-16T12:08:30Z"},
                    {"event": "reopened",
                     "created_at": "2026-12-16T12:08:45Z"},
                    {"event": "closed",
                     "created_at": "2026-12-16T12:09:30Z"}]
                borrowed_reply = dict(
                    view("closed", "2026-12-16T12:09:00Z",
                         "2026-12-16T12:09:00Z"),
                    title="retitled by a maintainer")
                borrowed_reply = {k: v for k, v in borrowed_reply.items()
                                  if k != "state"}
                self.gh.route(
                    "PATCH", "/repos/tiny-terminal/brain/issues/41",
                    borrowed_reply, when=maint_restore_lands)
                self.gh.route(
                    "GET", "/repos/tiny-terminal/brain/issues/41",
                    dict(view("closed", "2026-12-16T12:09:30Z",
                              "2026-12-16T12:09:30Z"),
                         title="retitled by a maintainer"),
                    when=lambda seen: box.get("maint_restore_seen")
                    and not box.get("comp_repair_seen"))
                self.gh.route(
                    "GET", "/repos/tiny-terminal/brain/issues/41/events",
                    borrowed_events,
                    when=lambda seen: box.get("maint_restore_seen")
                    and not box.get("comp_repair_seen"))
                self.gh.route(
                    "GET", "/repos/tiny-terminal/brain/issues/41/events",
                    borrowed_events + [
                        {"event": "reopened",
                         "created_at": "2026-12-16T12:10:00Z"}],
                    when=lambda seen: box.get("comp_repair_seen"))
            if comp_repair_retitled_during_postscan:
                # The maintainer retitles the
                # closed issue during the
                # restore's postscan: the
                # repair guard's standing read
                # (the first issue read after
                # that scan) names the new
                # title, so the repair reopen
                # must refuse instead of
                # reopening by number.
                def postscan_retitled(seen):
                    if (not box.get("maint_restore_seen")
                            or box.get("comp_repair_seen")):
                        return False
                    reads = [s for s in self.gh.seen
                             if s.method == "GET"
                             and s.path
                             == "/repos/tiny-terminal/brain/issues/41/events"]
                    return len(reads) >= box.get(
                        "events_at_maint_restore", 0) + 1

                self.gh.route(
                    "GET", "/repos/tiny-terminal/brain/issues/41",
                    dict(view("closed", "2026-12-16T12:09:00Z",
                              "2026-12-16T12:09:00Z"),
                         title="retitled during the postscan"),
                    when=postscan_retitled)
            if comp_final_overwrite:
                # The repair reopen (12:10)
                # reversed a maintainer
                # reclose (12:09:45), so their
                # closure is owed the terminal
                # restore — but they close and
                # reopen again (12:10:30,
                # 12:10:45) before that close
                # lands at 12:11, so it closes
                # their newer open state and
                # the final scan must repair
                # it with one bound reopen.
                replaced_events = raced_events + [
                    {"event": "reopened",
                     "created_at": "2026-12-16T12:09:30Z"},
                    {"event": "closed",
                     "created_at": "2026-12-16T12:09:45Z"},
                    {"event": "reopened",
                     "created_at": "2026-12-16T12:10:00Z"}]
                self.gh.route(
                    "GET", "/repos/tiny-terminal/brain/issues/41/events",
                    replaced_events,
                    when=lambda seen: box.get("comp_repair_seen")
                    and not box.get("comp_final_seen"))

                final_title = (
                    "retitled again by a maintainer"
                    if comp_final_retitled_during_finalscan
                    else "retitled by a maintainer")

                def comp_final_lands(seen):
                    if (seen.json().get("state") != "closed"
                            or not box.get("comp_repair_seen")):
                        return False
                    if box.get("comp_final_seen"):
                        return False
                    box.update(state="closed",
                               updated_at="2026-12-16T12:11:00Z",
                               closed_at="2026-12-16T12:11:00Z",
                               comp_final_seen=True,
                               events_at_final=len(
                                   [s for s in self.gh.seen
                                    if s.method == "GET"
                                    and s.path
                                    == "/repos/tiny-terminal/brain/issues/41/events"]))
                    return True

                self.gh.route(
                    "PATCH", "/repos/tiny-terminal/brain/issues/41",
                    dict(view("closed", "2026-12-16T12:11:00Z",
                              "2026-12-16T12:11:00Z"),
                         title=final_title),
                    when=comp_final_lands)
                self.gh.route(
                    "GET", "/repos/tiny-terminal/brain/issues/41",
                    dict(view("closed", "2026-12-16T12:11:00Z",
                              "2026-12-16T12:11:00Z"),
                         title=final_title),
                    when=lambda seen: box.get("comp_final_seen")
                    and not box.get("comp_final_repair_seen"))
                if comp_final_retitled_during_finalscan:
                    # The terminal close's reply
                    # confirms the newer title
                    # ("retitled again…"), but the
                    # maintainer retitles back to
                    # the repair witness's title
                    # during the final scan: the
                    # terminal guard's standing
                    # read (the first issue read
                    # after that scan) names the
                    # witness title, so binding
                    # the guard to the witness
                    # would reopen by number
                    # despite the visible edit.
                    def finalscan_retitled(seen):
                        if (not box.get("comp_final_seen")
                                or box.get("comp_final_repair_seen")):
                            return False
                        reads = [s for s in self.gh.seen
                                 if s.method == "GET"
                                 and s.path
                                 == "/repos/tiny-terminal/brain/issues/41/events"]
                        return len(reads) >= box.get(
                            "events_at_final", 0) + 1

                    self.gh.route(
                        "GET", "/repos/tiny-terminal/brain/issues/41",
                        dict(view("closed", "2026-12-16T12:11:00Z",
                                  "2026-12-16T12:11:00Z"),
                             title="retitled by a maintainer"),
                        when=finalscan_retitled)
                finalscan_events = replaced_events + [
                    {"event": "closed",
                     "created_at": "2026-12-16T12:10:30Z"},
                    {"event": "reopened",
                     "created_at": "2026-12-16T12:10:45Z"},
                    {"event": "closed",
                     "created_at": "2026-12-16T12:11:00Z"}]
                self.gh.route(
                    "GET", "/repos/tiny-terminal/brain/issues/41/events",
                    finalscan_events,
                    when=lambda seen: box.get("comp_final_seen")
                    and not box.get("comp_final_repair_seen"))

                def comp_final_repair_lands(seen):
                    if (seen.json().get("state") != "open"
                            or not box.get("comp_final_seen")):
                        return False
                    if box.get("comp_final_repair_seen"):
                        return False
                    box.update(state="open",
                               updated_at="2026-12-16T12:12:00Z",
                               closed_at=None,
                               comp_final_repair_seen=True)
                    return True

                self.gh.route(
                    "PATCH", "/repos/tiny-terminal/brain/issues/41",
                    dict(view("open", "2026-12-16T12:12:00Z", None),
                         title="retitled by a maintainer"),
                    when=comp_final_repair_lands)
                self.gh.route(
                    "GET", "/repos/tiny-terminal/brain/issues/41",
                    dict(view("open", "2026-12-16T12:12:00Z", None),
                         title="retitled by a maintainer"),
                    when=lambda seen: box.get("comp_final_repair_seen"))
                self.gh.route(
                    "GET", "/repos/tiny-terminal/brain/issues/41/events",
                    finalscan_events + [
                        {"event": "reopened",
                         "created_at": "2026-12-16T12:12:00Z"}],
                    when=lambda seen: box.get("comp_final_repair_seen"))
                if comp_final_repair_reversed:
                    # The maintainer recloses
                    # (12:11:30) between the
                    # terminal guard's standing
                    # read and its reopen PATCH
                    # (12:12), so the reopen
                    # reverses their replacement
                    # closure, not the terminal
                    # close's (12:11): the
                    # attribution names that
                    # write and their closure is
                    # restored once (12:13),
                    # attributed, instead of
                    # handed off open.
                    reversed_events = finalscan_events + [
                        {"event": "closed",
                         "created_at": "2026-12-16T12:11:30Z"},
                        {"event": "reopened",
                         "created_at": "2026-12-16T12:12:00Z"}]
                    self.gh.route(
                        "GET", "/repos/tiny-terminal/brain/issues/41/events",
                        reversed_events,
                        when=lambda seen: box.get("comp_final_repair_seen")
                        and not box.get("comp_final_restore_seen"))

                    def comp_final_restore_lands(seen):
                        if (seen.json().get("state") != "closed"
                                or not box.get("comp_final_repair_seen")):
                            return False
                        if box.get("comp_final_restore_seen"):
                            return False
                        box.update(state="closed",
                                   updated_at="2026-12-16T12:13:00Z",
                                   closed_at="2026-12-16T12:13:00Z",
                                   comp_final_restore_seen=True)
                        return True

                    self.gh.route(
                        "PATCH", "/repos/tiny-terminal/brain/issues/41",
                        dict(view("closed", "2026-12-16T12:13:00Z",
                                  "2026-12-16T12:13:00Z"),
                             title="retitled by a maintainer"),
                        when=comp_final_restore_lands)
                    self.gh.route(
                        "GET", "/repos/tiny-terminal/brain/issues/41",
                        dict(view("closed", "2026-12-16T12:13:00Z",
                                  "2026-12-16T12:13:00Z"),
                             title="retitled by a maintainer"),
                        when=lambda seen: box.get("comp_final_restore_seen"))
                    self.gh.route(
                        "GET", "/repos/tiny-terminal/brain/issues/41/events",
                        reversed_events + [
                            {"event": "closed",
                             "created_at": "2026-12-16T12:13:00Z"}],
                        when=lambda seen: box.get("comp_final_restore_seen"))
                    if term_restore_readback_open:
                        # The terminal restore PATCH
                        # confirms the close (12:13)
                        # but an operator reopens
                        # before the read-back, which
                        # shows open: the confirmed
                        # close must already stand in
                        # the ledger.
                        self.gh.route(
                            "GET", "/repos/tiny-terminal/brain/issues/41",
                            dict(view("open", "2026-12-16T12:13:30Z", None),
                                 title="retitled by a maintainer"),
                            when=lambda seen: box.get(
                                "comp_final_restore_seen"))
                    if term_restore_borrowed_stamp:
                        # The terminal restore PATCH
                        # reply never says closed and
                        # only a maintainer's own
                        # closure (12:13:30) stands
                        # at the read-back: its stamp
                        # must not be borrowed to
                        # attribute that closure to
                        # the restore.
                        def borrowed_lands(seen):
                            if (seen.json().get("state") != "closed"
                                    or not box.get(
                                        "comp_final_repair_seen")):
                                return False
                            if box.get("comp_final_restore_seen"):
                                return False
                            box.update(
                                state="closed",
                                updated_at="2026-12-16T12:13:30Z",
                                closed_at="2026-12-16T12:13:30Z",
                                comp_final_restore_seen=True)
                            return True

                        borrowed = dict(
                            view("closed", "2026-12-16T12:13:00Z",
                                 "2026-12-16T12:13:00Z"),
                            title="retitled by a maintainer")
                        borrowed = {k: v for k, v in borrowed.items()
                                    if k != "state"}
                        self.gh.route(
                            "PATCH",
                            "/repos/tiny-terminal/brain/issues/41",
                            borrowed, when=borrowed_lands)
                        self.gh.route(
                            "GET", "/repos/tiny-terminal/brain/issues/41",
                            dict(view("closed", "2026-12-16T12:13:30Z",
                                      "2026-12-16T12:13:30Z"),
                                 title="retitled by a maintainer"),
                            when=lambda seen: box.get(
                                "comp_final_restore_seen"))
                        self.gh.route(
                            "GET",
                            "/repos/tiny-terminal/brain/issues/41/events",
                            reversed_events + [
                                {"event": "closed",
                                 "created_at": "2026-12-16T12:13:30Z"}],
                            when=lambda seen: box.get(
                                "comp_final_restore_seen"))
                    if term_restore_retitled:
                        # The maintainer retitles the
                        # issue after the terminal
                        # restore's binding read, so
                        # its PATCH confirms closure
                        # under another title: the
                        # reply-proven title change
                        # is a wrong close, undone
                        # with its own compensation
                        # witness (reopen 12:14).
                        def retitled_lands(seen):
                            if (seen.json().get("state") != "closed"
                                    or not box.get(
                                        "comp_final_repair_seen")):
                                return False
                            if box.get("comp_final_restore_seen"):
                                return False
                            box.update(
                                state="closed",
                                updated_at="2026-12-16T12:13:00Z",
                                closed_at="2026-12-16T12:13:00Z",
                                comp_final_restore_seen=True)
                            return True

                        self.gh.route(
                            "PATCH",
                            "/repos/tiny-terminal/brain/issues/41",
                            dict(view("closed", "2026-12-16T12:13:00Z",
                                      "2026-12-16T12:13:00Z"),
                                 title="retitled again by a maintainer"),
                            when=retitled_lands)
                        self.gh.route(
                            "GET", "/repos/tiny-terminal/brain/issues/41",
                            dict(view("closed", "2026-12-16T12:13:00Z",
                                      "2026-12-16T12:13:00Z"),
                                 title="retitled again by a maintainer"),
                            when=lambda seen: box.get(
                                "comp_final_restore_seen")
                            and not box.get("term_comp_seen"))
                        self.gh.route(
                            "GET",
                            "/repos/tiny-terminal/brain/issues/41/events",
                            reversed_events + [
                                {"event": "closed",
                                 "created_at": "2026-12-16T12:13:00Z"}],
                            when=lambda seen: box.get(
                                "comp_final_restore_seen")
                            and not box.get("term_comp_seen"))

                        def term_comp_lands(seen):
                            if (seen.json().get("state") != "open"
                                    or not box.get(
                                        "comp_final_restore_seen")):
                                return False
                            if box.get("term_comp_seen"):
                                return False
                            box.update(
                                state="open",
                                updated_at="2026-12-16T12:14:00Z",
                                closed_at=None, term_comp_seen=True)
                            return True

                        self.gh.route(
                            "PATCH",
                            "/repos/tiny-terminal/brain/issues/41",
                            dict(view("open", "2026-12-16T12:14:00Z",
                                      None),
                                 title="retitled again by a maintainer"),
                            when=term_comp_lands)
                        self.gh.route(
                            "GET", "/repos/tiny-terminal/brain/issues/41",
                            dict(view("open", "2026-12-16T12:14:00Z",
                                      None),
                                 title="retitled again by a maintainer"),
                            when=lambda seen: box.get("term_comp_seen"))
                        self.gh.route(
                            "GET",
                            "/repos/tiny-terminal/brain/issues/41/events",
                            reversed_events + [
                                {"event": "closed",
                                 "created_at": "2026-12-16T12:13:00Z"},
                                {"event": "reopened",
                                 "created_at": "2026-12-16T12:14:00Z"}],
                            when=lambda seen: box.get("term_comp_seen"))
                    if term_restore_overwrite:
                        # The maintainer closes and
                        # reopens again (12:12:30,
                        # 12:12:45) between the
                        # terminal restore's binding
                        # read and its PATCH, so the
                        # restore close (12:13) lands
                        # on their newer open state:
                        # the attribution must repair
                        # it with one bound reopen
                        # (12:14) instead of handing
                        # the witness off closed.
                        self.gh.route(
                            "GET",
                            "/repos/tiny-terminal/brain/issues/41/events",
                            reversed_events + [
                                {"event": "closed",
                                 "created_at": "2026-12-16T12:12:30Z"},
                                {"event": "reopened",
                                 "created_at": "2026-12-16T12:12:45Z"},
                                {"event": "closed",
                                 "created_at": "2026-12-16T12:13:00Z"}],
                            when=lambda seen: box.get(
                                "comp_final_restore_seen")
                            and not box.get("term_repair_seen"))

                        def term_repair_lands(seen):
                            if (seen.json().get("state") != "open"
                                    or not box.get(
                                        "comp_final_restore_seen")):
                                return False
                            if box.get("term_repair_seen"):
                                return False
                            box.update(
                                state="open",
                                updated_at="2026-12-16T12:14:00Z",
                                closed_at=None, term_repair_seen=True)
                            return True

                        self.gh.route(
                            "PATCH",
                            "/repos/tiny-terminal/brain/issues/41",
                            dict(view("open", "2026-12-16T12:14:00Z",
                                      None),
                                 title="retitled by a maintainer"),
                            when=term_repair_lands)
                        self.gh.route(
                            "GET", "/repos/tiny-terminal/brain/issues/41",
                            dict(view("open", "2026-12-16T12:14:00Z",
                                      None),
                                 title="retitled by a maintainer"),
                            when=lambda seen: box.get("term_repair_seen"))
                        self.gh.route(
                            "GET",
                            "/repos/tiny-terminal/brain/issues/41/events",
                            reversed_events + [
                                {"event": "closed",
                                 "created_at": "2026-12-16T12:12:30Z"},
                                {"event": "reopened",
                                 "created_at": "2026-12-16T12:12:45Z"},
                                {"event": "closed",
                                 "created_at": "2026-12-16T12:13:00Z"},
                                {"event": "reopened",
                                 "created_at": "2026-12-16T12:14:00Z"}],
                            when=lambda seen: box.get("term_repair_seen"))
                        if term_repair_retitled:
                            # The maintainer retitles the
                            # closed issue after the
                            # restore reply (12:13) and
                            # before the repair reopen:
                            # the attribution scan keeps
                            # only closed and reopened
                            # events, so only a fresh
                            # standing read can refuse
                            # the reopen by number.
                            self.gh.route(
                                "GET",
                                "/repos/tiny-terminal/brain/issues/41",
                                dict(view("closed",
                                          "2026-12-16T12:13:00Z",
                                          "2026-12-16T12:13:00Z"),
                                     title="retitled once more "
                                           "by a maintainer"),
                                when=lambda seen: box.get(
                                    "comp_final_restore_seen")
                                and not box.get("term_repair_seen"))
        return box

    def _corrective_close(self):
        return actions.close_issue({"repo": "tiny-terminal/brain", "number": 41,
                                    "survivor": 40, "close_not_before": "2026-12-16T12:00:00Z", "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "expect_title_prefix": "the ", "expect_creator": "tiny-terminal", "comment": "duplicate of #40"})

    def test_the_corrective_reopens_witness_is_the_corrective_patchs(self):
        # The corrective reopen produces the
        # repurposed title at its own stamp
        # (12:05), not the original reopen's
        # (12:02): the handoff persists and
        # returns the corrective PATCH's
        # witness, or recovery cannot match
        # the standing open state to it.
        box = self._corrective_scaffold("2026-12-16T12:05:00Z", raced=False)
        out = self._corrective_close()
        self.assertEqual((out["operator_handoff"], out["target_state"]), (True, "open"))
        self.assertEqual((out["reopen_witness_title"], out["reopen_witness_updated_at"]),
                         ("repurposed by an operator", "2026-12-16T12:05:00Z"))
        patches = [r.json() for r in self.gh.requests("PATCH", "/repos/tiny-terminal/brain/issues/41")]
        self.assertEqual(patches, [{"state": "closed", "state_reason": "completed"},
                                   {"state": "open"},
                                   {"state": "closed", "state_reason": "completed"},
                                   {"state": "open"}])
        self.assertEqual(box["state"], "open")

    def test_a_corrective_reopen_that_reversed_an_operator_closure_restores_it(self):
        # The operator reopened and reclosed
        # after the standing check (12:04:30,
        # 12:05), so the corrective reopen at
        # 12:06 reversed their closure, not
        # the compensating close's: the
        # landed reopen is attributed, and
        # the operator's closure is restored
        # instead of left open.
        box = self._corrective_scaffold("2026-12-16T12:06:00Z", raced=True)
        out = self._corrective_close()
        self.assertEqual((out["operator_handoff"], out.get("reclosed"), out["target_state"]),
                         (True, True, "closed"))
        patches = [r.json() for r in self.gh.requests("PATCH", "/repos/tiny-terminal/brain/issues/41")]
        self.assertEqual(patches, [{"state": "closed", "state_reason": "completed"},
                                   {"state": "open"},
                                   {"state": "closed", "state_reason": "completed"},
                                   {"state": "open"},
                                   {"state": "closed", "state_reason": "completed"}])
        self.assertEqual(box["state"], "closed")

    def test_a_corrective_reply_without_a_witness_reads_back_open(self):
        # The corrective PATCH confirms open
        # but carries no title or stamp: the
        # witness must come from an open-state
        # read taken after that PATCH (12:05),
        # never from the preceding
        # compensating-close readback (12:04).
        box = self._corrective_scaffold(
            "2026-12-16T12:05:00Z", raced=False,
            corrective_reply_witness=False)
        out = self._corrective_close()
        self.assertEqual((out["operator_handoff"], out["target_state"]),
                         (True, "open"))
        self.assertEqual(
            (out["reopen_witness_title"], out["reopen_witness_updated_at"]),
            ("repurposed by an operator", "2026-12-16T12:05:00Z"))
        self.assertEqual(box["state"], "open")

    def test_a_restore_that_closed_an_operator_open_state_reopens_it(self):
        # The operator closed and reopened
        # (12:06:30, 12:06:45) between the
        # restore's witness check and its
        # close, so the restore at 12:07
        # closed their open state: the event
        # sequence proves the overwrite (our
        # close is the last event, after their
        # reopen), and the hand reopens what
        # it closed instead of reporting
        # failure over a closed issue.
        box = self._corrective_scaffold(
            "2026-12-16T12:06:00Z", raced=True, restore_raced=True)
        out = self._corrective_close()
        self.assertEqual(
            (out["operator_handoff"], out.get("restore_failed"),
             out["target_state"]),
            (True, True, "open"))
        # The repair reopen at 12:08 is the
        # write whose open state stands: the
        # handoff persists its witness, not
        # the corrective reopen's 12:06
        # stamp recovery could never match.
        self.assertEqual(
            (out["reopen_witness_title"], out["reopen_witness_updated_at"]),
            ("repurposed by an operator", "2026-12-16T12:08:00Z"))
        patches = [r.json() for r in
                   self.gh.requests("PATCH",
                                    "/repos/tiny-terminal/brain/issues/41")]
        self.assertEqual(patches[-2:],
                         [{"state": "closed", "state_reason": "completed"},
                          {"state": "open"}])
        self.assertEqual(box["state"], "open")

    def test_a_successor_closure_after_the_restore_is_not_reopened(self):
        # The restore closes at 12:07:00 and
        # an operator reopens and recloses
        # within the same second (12:07:00,
        # 12:07:01): the last event stands
        # one second from the restore's
        # stamp but it is the successor
        # closure, not the restore's. The
        # repair must refuse: the restore's
        # own close is not the last event
        # and its window names two closes.
        box = self._corrective_scaffold(
            "2026-12-16T12:06:00Z", raced=True, restore_raced=True,
            restore_successor=True)
        out = self._corrective_close()
        self.assertEqual(
            (out["operator_handoff"], out.get("restore_failed"),
             out["target_state"]),
            (True, True, "closed"))
        self.assertNotIn("repair_seen", box)
        patches = [r.json() for r in
                   self.gh.requests("PATCH",
                                    "/repos/tiny-terminal/brain/issues/41")]
        self.assertEqual(patches[-1],
                         {"state": "closed", "state_reason": "completed"})
        self.assertEqual(box["state"], "closed")

    def test_a_corrective_stamp_comes_only_from_the_patch_reply(self):
        # The corrective PATCH reply carries
        # no stamp; an operator closes and
        # reopens (12:05:30, 12:06) between
        # the reply and the fallback GET, so
        # the GET shows the operator's
        # reopen. Dating the corrective
        # reopen from that GET would call
        # it "replaced" and close the
        # operator's open state; without the
        # reply's own stamp the verdict is
        # unproven and no restore close is
        # sent.
        box = self._corrective_scaffold(
            "2026-12-16T12:05:00Z", raced=False,
            corrective_reply_witness=False, fallback_operator=True)
        out = self._corrective_close()
        self.assertEqual(
            (out["operator_handoff"], out.get("restore_failed"),
             out["target_state"]),
            (True, True, "open"))
        self.assertNotIn("reclosed", out)
        patches = [r.json() for r in
                   self.gh.requests("PATCH",
                                    "/repos/tiny-terminal/brain/issues/41")]
        self.assertEqual(patches, [{"state": "closed", "state_reason": "completed"},
                                   {"state": "open"},
                                   {"state": "closed", "state_reason": "completed"},
                                   {"state": "open"}])
        self.assertEqual(box["state"], "open")

    def test_a_repair_that_reversed_a_successor_closure_restores_it(self):
        # The scan proves the restore closed
        # the operator's open state, but a
        # maintainer reopens and closes
        # again (12:07:30, 12:08) after the
        # scan and before the repair PATCH,
        # so the repair at 12:09 reverses
        # their successor closure. The
        # post-PATCH attribution names that
        # write and the successor closure is
        # restored instead of left open.
        box = self._corrective_scaffold(
            "2026-12-16T12:06:00Z", raced=True, restore_raced=True,
            repair_raced=True)
        out = self._corrective_close()
        self.assertEqual(
            (out["operator_handoff"], out.get("restore_failed"),
             out["target_state"]),
            (True, True, "closed"))
        patches = [r.json() for r in
                   self.gh.requests("PATCH",
                                    "/repos/tiny-terminal/brain/issues/41")]
        self.assertEqual(patches[-2:],
                         [{"state": "open"},
                          {"state": "closed", "state_reason": "completed"}])
        self.assertEqual(box["state"], "closed")

    def test_a_successor_restoring_close_is_recorded_in_the_ledger(self):
        # The successor-restoring close at
        # 12:10 is confirmed by its readback
        # and the final scan, so the ledger
        # records it like every other
        # confirmed close: without the row
        # the completed state change is
        # invisible to the ledger and a
        # stale close-comment progress
        # stands. The restore still reports
        # failed — recording the close does
        # not claim the restore succeeded.
        box = self._corrective_scaffold(
            "2026-12-16T12:06:00Z", raced=True, restore_raced=True,
            repair_raced=True)
        out = self._corrective_close()
        self.assertEqual(
            (out["operator_handoff"], out.get("restore_failed"),
             out["target_state"]),
            (True, True, "closed"))
        self.assertEqual(box["state"], "closed")
        closes = [r for r in ledger()
                  if r["verb"] == "close-issue" and r["ref"] == "41"]
        self.assertEqual(len(closes), 1)

    def test_an_unproven_repair_rescan_still_hands_off_the_repair_witness(self):
        # The repair reopen lands at 12:08
        # but its attribution rescan cannot
        # be read whole, so the verdict
        # stays unproven. The open state
        # standing is still the repair's,
        # so the handoff persists the
        # repair witness (12:08), never the
        # corrective reopen's stale 12:06
        # stamp recovery could not match
        # against the repaired issue.
        box = self._corrective_scaffold(
            "2026-12-16T12:06:00Z", raced=True, restore_raced=True,
            repair_rescan_incomplete=True)
        out = self._corrective_close()
        self.assertEqual(
            (out["operator_handoff"], out.get("restore_failed"),
             out["target_state"]),
            (True, True, "open"))
        self.assertEqual(
            (out["reopen_witness_title"], out["reopen_witness_updated_at"]),
            ("repurposed by an operator", "2026-12-16T12:08:00Z"))
        self.assertNotIn("successor_restore_seen", box)
        self.assertEqual(box["state"], "open")

    def test_a_successor_close_refuses_a_newer_maintainer_open_state(self):
        # A maintainer closes and reopens
        # (12:09:30, 12:09:45) after the
        # repair attribution and the
        # standing read, establishing a
        # newer open state. A fresh scan
        # immediately before the
        # successor-restoring close sees
        # the intervening history, so the
        # close is refused instead of
        # closing the maintainer's state,
        # and the handoff keeps the repair
        # witness.
        box = self._corrective_scaffold(
            "2026-12-16T12:06:00Z", raced=True, restore_raced=True,
            repair_raced=True, prescan_raced=True)
        out = self._corrective_close()
        self.assertEqual(
            (out["operator_handoff"], out.get("restore_failed"),
             out["target_state"]),
            (True, True, "open"))
        self.assertEqual(
            (out["reopen_witness_title"], out["reopen_witness_updated_at"]),
            ("repurposed by an operator", "2026-12-16T12:09:00Z"))
        self.assertNotIn("successor_restore_seen", box)
        patches = [r.json() for r in
                   self.gh.requests("PATCH",
                                    "/repos/tiny-terminal/brain/issues/41")]
        self.assertEqual(patches[-1], {"state": "open"})
        self.assertEqual(box["state"], "open")

    def test_a_successor_close_that_reversed_a_maintainer_reopen_reopens_it(self):
        # The maintainer's close and reopen
        # (12:09:30, 12:09:45) land after
        # every pre-PATCH check, so the
        # successor-restoring close at
        # 12:10 reverses their newer open
        # state. The final scan attributes
        # that close to this hand, and one
        # corrective reopen at 12:11
        # restores the maintainer's open
        # state instead of leaving it
        # closed under an unconfirmed
        # answer; the handoff persists the
        # corrective reopen's witness.
        box = self._corrective_scaffold(
            "2026-12-16T12:06:00Z", raced=True, restore_raced=True,
            repair_raced=True, final_raced=True)
        out = self._corrective_close()
        self.assertEqual(
            (out["operator_handoff"], out.get("restore_failed"),
             out["target_state"]),
            (True, True, "open"))
        self.assertEqual(
            (out["reopen_witness_title"], out["reopen_witness_updated_at"]),
            ("repurposed by an operator", "2026-12-16T12:11:00Z"))
        patches = [r.json() for r in
                   self.gh.requests("PATCH",
                                    "/repos/tiny-terminal/brain/issues/41")]
        self.assertEqual(patches[-2:],
                         [{"state": "closed", "state_reason": "completed"},
                          {"state": "open"}])
        self.assertEqual(box["state"], "open")

    def test_a_successor_close_refuses_a_retitle_after_the_prescan(self):
        # A maintainer retitles the repaired
        # issue during the prescan: the event
        # scan keeps only closed and reopened
        # events, so the rename is invisible
        # to it, and the close PATCH by number
        # would close the retitled issue. A
        # witness re-read immediately before
        # the PATCH refuses the close instead.
        box = self._corrective_scaffold(
            "2026-12-16T12:06:00Z", raced=True, restore_raced=True,
            repair_raced=True, successor_retitled=True)
        out = self._corrective_close()
        self.assertEqual(
            (out["operator_handoff"], out.get("restore_failed"),
             out["target_state"]),
            (True, True, "open"))
        self.assertNotIn("successor_restore_seen", box)
        self.assertEqual(box["state"], "open")

    def test_a_successor_close_reply_under_another_title_reopens_once(self):
        # The retitle lands between the last
        # witness read and the close PATCH, so
        # the reply itself carries another
        # title: the close landed on an issue
        # the witness no longer names. One
        # reopen follows and the answer stays
        # an unconfirmed handoff.
        box = self._corrective_scaffold(
            "2026-12-16T12:06:00Z", raced=True, restore_raced=True,
            repair_raced=True, successor_reply_retitled=True)
        out = self._corrective_close()
        self.assertEqual(
            (out["operator_handoff"], out.get("restore_failed"),
             out["target_state"]),
            (True, True, "open"))
        self.assertIn("final_reopen_seen", box)
        self.assertEqual(box["state"], "open")
        # The handoff carries the retitle
        # reopen's own witness (the retitled
        # title at 12:11), returned and
        # persisted alike — never the repair
        # witness naming the title and stamp
        # this reopen replaced, which
        # recovery could not match against
        # the open state standing.
        self.assertEqual(
            (out["reopen_witness_title"], out["reopen_witness_updated_at"]),
            ("retitled by a maintainer", "2026-12-16T12:11:00Z"))
        persisted = [json.loads(r["detail"]) for r in ledger()
                     if r["verb"] == "close-issue-reopen-witness"
                     and r["ref"] == "41"]
        self.assertEqual(
            (persisted[-1]["reopen_witness_title"],
             persisted[-1]["reopen_witness_updated_at"]),
            ("retitled by a maintainer", "2026-12-16T12:11:00Z"))
        verbs = [r["verb"] for r in ledger() if r["ref"] == "41"]
        self.assertLess(max(i for i, v in enumerate(verbs)
                            if v == "close-issue"),
                        max(i for i, v in enumerate(verbs)
                            if v == "reopen-issue"))

    def test_a_retitle_reopen_refuses_a_maintainer_reclose_seen_on_rescan(self):
        # The successor close's reply names
        # another title, but a maintainer
        # reopens and recloses (12:10:30,
        # 12:10:45) after the close readback:
        # the standing closure is theirs now,
        # not this hand's. A scan immediately
        # before the retitle reopen PATCH
        # refuses it instead of reversing
        # their closure.
        box = self._corrective_scaffold(
            "2026-12-16T12:06:00Z", raced=True, restore_raced=True,
            repair_raced=True, successor_reply_retitled=True,
            retitle_reopen_raced=True)
        out = self._corrective_close()
        self.assertEqual(
            (out["operator_handoff"], out.get("restore_failed"),
             out["target_state"]),
            (True, True, "closed"))
        self.assertNotIn("final_reopen_seen", box)
        self.assertEqual(box["state"], "closed")

    def test_a_retitle_reopen_that_reversed_a_maintainer_reclose_restores_it(self):
        # The maintainer's reopen and reclose
        # (12:10:30, 12:10:45) land between
        # the pre-PATCH scan and the retitle
        # reopen, so the reopen reverses
        # their closure. The post-PATCH
        # attribution names that write and
        # their closure is restored once,
        # attributed, instead of left open
        # under an unconfirmed answer.
        box = self._corrective_scaffold(
            "2026-12-16T12:06:00Z", raced=True, restore_raced=True,
            repair_raced=True, successor_reply_retitled=True,
            retitle_reopen_reversed=True)
        out = self._corrective_close()
        self.assertEqual(
            (out["operator_handoff"], out.get("restore_failed"),
             out["target_state"]),
            (True, True, "closed"))
        self.assertIn("maint_restore_seen", box)
        patches = [r.json() for r in
                   self.gh.requests("PATCH",
                                    "/repos/tiny-terminal/brain/issues/41")]
        self.assertEqual(patches[-1],
                         {"state": "closed", "state_reason": "completed"})
        self.assertEqual(box["state"], "closed")

    def test_a_corrective_reopen_refuses_a_maintainer_reclose_seen_on_rescan(self):
        # The maintainer reopens and recloses
        # (12:10:30, 12:10:45) after the final
        # scan and before the corrective
        # reopen PATCH: a rescan immediately
        # before the PATCH refuses it instead
        # of reversing their closure.
        box = self._corrective_scaffold(
            "2026-12-16T12:06:00Z", raced=True, restore_raced=True,
            repair_raced=True, final_raced=True,
            corrective_rescan_raced=True)
        out = self._corrective_close()
        self.assertEqual(
            (out["operator_handoff"], out.get("restore_failed"),
             out["target_state"]),
            (True, True, "closed"))
        self.assertNotIn("final_reopen_seen", box)
        self.assertEqual(box["state"], "closed")

    def test_a_corrective_reopen_that_reversed_a_maintainer_reclose_restores_it(self):
        # The maintainer reclose (12:10:45)
        # lands between the pre-PATCH rescan
        # and the corrective reopen, so the
        # reopen reverses their closure. The
        # post-PATCH attribution names that
        # write and their closure is restored
        # once, attributed, instead of left
        # open under an unconfirmed answer.
        box = self._corrective_scaffold(
            "2026-12-16T12:06:00Z", raced=True, restore_raced=True,
            repair_raced=True, final_raced=True,
            corrective_patch_raced=True)
        out = self._corrective_close()
        self.assertEqual(
            (out["operator_handoff"], out.get("restore_failed"),
             out["target_state"]),
            (True, True, "closed"))
        self.assertIn("maint_restore_seen", box)
        patches = [r.json() for r in
                   self.gh.requests("PATCH",
                                    "/repos/tiny-terminal/brain/issues/41")]
        self.assertEqual(patches[-1],
                         {"state": "closed", "state_reason": "completed"})
        self.assertEqual(box["state"], "closed")

    def test_a_final_restore_refuses_a_newer_maintainer_open_state(self):
        # The corrective reopen reversed the
        # maintainer's closure, but the
        # maintainer establishes a newer open
        # state (12:11:30, 12:11:45) after
        # the attribution and the witness
        # read: a scan immediately before
        # the final restore PATCH refuses it
        # instead of closing their newer
        # state, and the handoff keeps the
        # corrective reopen's witness.
        box = self._corrective_scaffold(
            "2026-12-16T12:06:00Z", raced=True, restore_raced=True,
            repair_raced=True, final_raced=True,
            corrective_patch_raced=True, restore_prescan_raced=True)
        out = self._corrective_close()
        self.assertEqual(
            (out["operator_handoff"], out.get("restore_failed"),
             out["target_state"]),
            (True, True, "open"))
        self.assertNotIn("maint_restore_seen", box)
        self.assertEqual(box["state"], "open")

    def test_a_restoring_close_reply_under_another_title_reopens_once(self):
        # The restoring close's reply names
        # another title: it closed an issue
        # the witness no longer names. The
        # confirmed close is recorded, then
        # undone by one attributed reopen
        # while it still stands, and the
        # handoff carries that reopen's
        # witness instead of leaving the
        # retitled issue closed.
        box = self._corrective_scaffold(
            "2026-12-16T12:06:00Z", raced=True,
            comp_reply_retitled=True)
        out = self._corrective_close()
        self.assertEqual(
            (out["operator_handoff"], out.get("restore_failed"),
             out["target_state"]),
            (True, True, "open"))
        self.assertIn("comp_reopen_seen", box)
        self.assertEqual(box["state"], "open")
        self.assertEqual(
            (out["reopen_witness_title"], out["reopen_witness_updated_at"]),
            ("retitled by a maintainer", "2026-12-16T12:08:00Z"))
        verbs = [r["verb"] for r in ledger() if r["ref"] == "41"]
        self.assertLess(max(i for i, v in enumerate(verbs)
                            if v == "close-issue"),
                        max(i for i, v in enumerate(verbs)
                            if v == "reopen-issue"))

    def test_a_compensating_reopen_that_reversed_a_maintainer_reclose_restores_it(self):
        # The maintainer reopens and recloses
        # between the compensation's scan and
        # its reopen PATCH, so the PATCH
        # reverses their closure, not the
        # restoring close's. The reopen is
        # attributed after it lands and their
        # closure restored once, bound to the
        # reopen witness: the issue ends
        # closed under their intent, never
        # handed off open on an unattributed
        # reversal.
        box = self._corrective_scaffold(
            "2026-12-16T12:06:00Z", raced=True,
            comp_reply_retitled=True, comp_raced=True)
        out = self._corrective_close()
        self.assertIn("comp_reopen_seen", box)
        self.assertIn("maint_restore_seen", box)
        self.assertEqual(box["state"], "closed")
        self.assertEqual(
            (out["operator_handoff"], out.get("restore_failed"),
             out["target_state"]),
            (True, True, "closed"))

    def test_a_retitle_during_the_restore_prescan_refuses_the_close(self):
        # The compensating reopen reversed a
        # maintainer reclose, so their closure
        # is owed a restore — but the
        # maintainer retitles the reopened
        # issue during the restore's prescan,
        # which retains only closed and
        # reopened events. The witness is
        # re-read after the prescan, and the
        # retitled issue is handed off open
        # instead of closed by number.
        box = self._corrective_scaffold(
            "2026-12-16T12:06:00Z", raced=True,
            comp_reply_retitled=True, comp_raced=True,
            comp_restore_retitled_during_prescan=True)
        out = self._corrective_close()
        self.assertIn("comp_reopen_seen", box)
        self.assertNotIn("maint_restore_seen", box)
        self.assertEqual(box["state"], "open")
        self.assertEqual(out["target_state"], "open")

    def test_a_restore_close_over_a_newer_open_state_is_repaired(self):
        # The maintainer closes and reopens
        # after the restore's prescan and
        # before its close PATCH, so the
        # restore closes their newer open
        # state. The post-close scan sees the
        # intervening reopen: the close is
        # attributed as an overwrite, their
        # open state is reopened once, and
        # the issue is handed off open —
        # never claimed restored on a close
        # that closed over the maintainer.
        box = self._corrective_scaffold(
            "2026-12-16T12:06:00Z", raced=True,
            comp_reply_retitled=True, comp_raced=True,
            comp_restore_raced=True)
        out = self._corrective_close()
        self.assertIn("maint_restore_seen", box)
        self.assertIn("comp_repair_seen", box)
        self.assertEqual(box["state"], "open")
        self.assertEqual(out["target_state"], "open")

    def test_a_borrowed_restore_stamp_does_not_authorize_a_repair_reopen(self):
        # The restore PATCH reply never
        # says closed, and the readback's
        # stamp is the maintainer's newer
        # closure (12:09:30) over their
        # reopen: borrowing that stamp
        # would repair-reopen their
        # closure. Only the reply's own
        # stamp authorizes the repair, so
        # the witness hands off with the
        # maintainer's closure standing.
        box = self._corrective_scaffold(
            "2026-12-16T12:06:00Z", raced=True,
            comp_reply_retitled=True, comp_raced=True,
            comp_restore_raced=True, comp_restore_borrowed_stamp=True)
        out = self._corrective_close()
        self.assertIn("maint_restore_seen", box)
        self.assertNotIn("comp_repair_seen", box)
        self.assertEqual(box["state"], "closed")
        self.assertEqual(out["target_state"], "closed")

    def test_a_retitle_during_the_restore_postscan_refuses_the_repair_reopen(self):
        # The maintainer retitles the
        # closed issue during the
        # restore's postscan, which
        # retains only closed and
        # reopened events: the repair
        # guard must bind the standing
        # title to the restore reply's
        # confirmed title, or the repair
        # reopen lands by number on an
        # issue the reply no longer names.
        box = self._corrective_scaffold(
            "2026-12-16T12:06:00Z", raced=True,
            comp_reply_retitled=True, comp_raced=True,
            comp_restore_raced=True,
            comp_repair_retitled_during_postscan=True)
        out = self._corrective_close()
        self.assertIn("maint_restore_seen", box)
        self.assertNotIn("comp_repair_seen", box)
        self.assertEqual(box["state"], "closed")
        self.assertEqual(out["target_state"], "closed")

    def test_a_terminal_close_over_a_newer_open_state_is_reopened(self):
        # The repair reopen reversed a
        # maintainer reclose, so their
        # closure is owed the terminal
        # restore — but they establish a
        # newer open state before it
        # lands, so it closes over them.
        # The final scan sees the
        # intervening reopen: their open
        # state is reopened once, bound
        # to the terminal close still
        # standing, and handed off open
        # instead of left closed under a
        # witness that says open.
        box = self._corrective_scaffold(
            "2026-12-16T12:06:00Z", raced=True,
            comp_reply_retitled=True, comp_raced=True,
            comp_restore_raced=True, comp_final_overwrite=True)
        out = self._corrective_close()
        self.assertIn("comp_final_seen", box)
        self.assertIn("comp_final_repair_seen", box)
        self.assertEqual(box["state"], "open")
        self.assertEqual(out["target_state"], "open")

    def test_a_retitle_during_the_final_scan_refuses_the_terminal_reopen(self):
        # The terminal close's reply
        # confirms a newer title, but the
        # maintainer retitles back to the
        # repair witness's title during
        # the final scan, which retains
        # only closed and reopened
        # events: the terminal guard must
        # bind the standing title to the
        # final reply's confirmed title,
        # or the reopen lands by number
        # despite the visible edit.
        box = self._corrective_scaffold(
            "2026-12-16T12:06:00Z", raced=True,
            comp_reply_retitled=True, comp_raced=True,
            comp_restore_raced=True, comp_final_overwrite=True,
            comp_final_retitled_during_finalscan=True)
        out = self._corrective_close()
        self.assertIn("comp_final_seen", box)
        self.assertNotIn("comp_final_repair_seen", box)
        self.assertEqual(box["state"], "closed")
        self.assertEqual(out["target_state"], "closed")

    def test_a_terminal_reopen_that_reversed_a_maintainer_reclose_restores_it(self):
        # The maintainer recloses between
        # the terminal guard's standing
        # read and its reopen PATCH, so
        # the reopen reverses their
        # replacement closure, not the
        # terminal close's: the
        # attribution names that write
        # and their closure is restored
        # once, attributed, instead of
        # handed off open.
        box = self._corrective_scaffold(
            "2026-12-16T12:06:00Z", raced=True,
            comp_reply_retitled=True, comp_raced=True,
            comp_restore_raced=True, comp_final_overwrite=True,
            comp_final_repair_reversed=True)
        out = self._corrective_close()
        self.assertIn("comp_final_repair_seen", box)
        self.assertIn("comp_final_restore_seen", box)
        self.assertEqual(box["state"], "closed")
        self.assertEqual(
            (out["operator_handoff"], out.get("restore_failed"),
             out["target_state"]),
            (True, True, "closed"))
        patches = [r.json() for r in
                   self.gh.requests("PATCH",
                                    "/repos/tiny-terminal/brain/issues/41")]
        self.assertEqual(patches[-1],
                         {"state": "closed", "state_reason": "completed"})


    def test_a_terminal_restore_close_confirmed_by_reply_is_recorded_before_the_readback(self):
        # The terminal restore PATCH confirms
        # the close at 12:13, then an operator
        # reopens before the read-back: the
        # confirmed close must already stand
        # in the ledger, or the action
        # history loses a state change that
        # landed.
        box = self._corrective_scaffold(
            "2026-12-16T12:06:00Z", raced=True,
            comp_reply_retitled=True, comp_raced=True,
            comp_restore_raced=True, comp_final_overwrite=True,
            comp_final_repair_reversed=True,
            term_restore_readback_open=True)
        out = self._corrective_close()
        self.assertIn("comp_final_restore_seen", box)
        closes = [r for r in ledger()
                  if r["verb"] == "close-issue" and r["ref"] == "41"]
        self.assertEqual(len(closes), 4)
        self.assertEqual(out["operator_handoff"], True)

    def test_a_terminal_restore_never_borrows_a_successor_stamp(self):
        # The terminal restore reply never
        # said closed; the closure standing
        # at the read-back is the
        # maintainer's own (12:13:30). Its
        # stamp must not attribute their
        # closure to the restore: the bound
        # reopen's witness (12:12) rides the
        # handoff instead of a restored
        # claim.
        box = self._corrective_scaffold(
            "2026-12-16T12:06:00Z", raced=True,
            comp_reply_retitled=True, comp_raced=True,
            comp_restore_raced=True, comp_final_overwrite=True,
            comp_final_repair_reversed=True,
            term_restore_borrowed_stamp=True)
        out = self._corrective_close()
        self.assertIn("comp_final_restore_seen", box)
        self.assertEqual(
            (out["reopen_witness_title"],
             out["reopen_witness_updated_at"]),
            ("retitled by a maintainer", "2026-12-16T12:12:00Z"))

    def test_a_terminal_restore_reply_naming_another_title_is_compensated(self):
        # The maintainer retitles after the
        # terminal restore's binding read,
        # so its PATCH confirms closure
        # under another title: the event
        # attribution alone would pass, but
        # the reply-proven title change is a
        # wrong close and is undone with its
        # own compensation witness.
        box = self._corrective_scaffold(
            "2026-12-16T12:06:00Z", raced=True,
            comp_reply_retitled=True, comp_raced=True,
            comp_restore_raced=True, comp_final_overwrite=True,
            comp_final_repair_reversed=True,
            term_restore_retitled=True)
        out = self._corrective_close()
        self.assertIn("term_comp_seen", box)
        self.assertEqual(box["state"], "open")
        self.assertEqual(
            (out["reopen_witness_title"],
             out["reopen_witness_updated_at"]),
            ("retitled again by a maintainer", "2026-12-16T12:14:00Z"))

    def test_a_terminal_restore_that_closed_a_newer_open_state_is_repaired(self):
        # The maintainer closes and reopens
        # again between the terminal
        # restore's binding read and its
        # PATCH, so the restore close lands
        # on their newer open state: the
        # attribution repairs it with one
        # bound reopen instead of handing
        # the witness off with the issue
        # closed.
        box = self._corrective_scaffold(
            "2026-12-16T12:06:00Z", raced=True,
            comp_reply_retitled=True, comp_raced=True,
            comp_restore_raced=True, comp_final_overwrite=True,
            comp_final_repair_reversed=True,
            term_restore_overwrite=True)
        out = self._corrective_close()
        self.assertIn("term_repair_seen", box)
        self.assertEqual(box["state"], "open")
        self.assertEqual(
            (out["reopen_witness_title"],
             out["reopen_witness_updated_at"]),
            ("retitled by a maintainer", "2026-12-16T12:14:00Z"))

    def test_a_retitle_after_the_terminal_restore_reply_refuses_the_repair_reopen(self):
        # The terminal restore close (12:13)
        # landed on the maintainer's newer
        # open state, but they retitle the
        # closed issue before the repair
        # reopen: the attribution scan keeps
        # only closed and reopened events,
        # so the repair must bind a fresh
        # standing read to the restore
        # reply's title and stamp, or the
        # reopen lands by number on a
        # renamed issue.
        box = self._corrective_scaffold(
            "2026-12-16T12:06:00Z", raced=True,
            comp_reply_retitled=True, comp_raced=True,
            comp_restore_raced=True, comp_final_overwrite=True,
            comp_final_repair_reversed=True,
            term_restore_overwrite=True,
            term_repair_retitled=True)
        out = self._corrective_close()
        self.assertIn("comp_final_restore_seen", box)
        self.assertNotIn("term_repair_seen", box)
        self.assertEqual(box["state"], "closed")
        self.assertEqual(
            (out["operator_handoff"], out["target_state"]),
            (True, "closed"))
        self.assertEqual(
            (out["reopen_witness_title"],
             out["reopen_witness_updated_at"]),
            ("retitled by a maintainer", "2026-12-16T12:12:00Z"))

    def test_a_retitle_during_the_compensation_scan_refuses_the_reopen(self):
        # The maintainer retitles the closed
        # issue during the compensation's
        # event scan, which retains only
        # closed and reopened events: the
        # witnessed title is re-read after
        # the scan, and the changed subject
        # is left untouched.
        box = self._corrective_scaffold(
            "2026-12-16T12:06:00Z", raced=True,
            comp_reply_retitled=True,
            comp_retitled_during_scan=True)
        out = self._corrective_close()
        self.assertNotIn("comp_reopen_seen", box)
        self.assertEqual(box["state"], "closed")
        self.assertEqual(out["target_state"], "closed")

    def test_an_unconfirmed_restoring_reply_does_not_authorize_a_compensating_reopen(self):
        # The restoring PATCH reply omits its
        # state and only the readback
        # confirms the close: the reply's
        # title is no retitle witness, so no
        # compensating reopen rides it and
        # the confirmed close stands.
        box = self._corrective_scaffold(
            "2026-12-16T12:06:00Z", raced=True,
            comp_reply_retitled=True,
            comp_reply_unconfirmed=True)
        out = self._corrective_close()
        self.assertNotIn("comp_reopen_seen", box)
        self.assertEqual(box["state"], "closed")
        self.assertEqual(out["target_state"], "closed")

    def test_the_confirmed_corrective_reopen_is_recorded_in_the_ledger(self):
        # The corrective reopen at 12:11 is
        # confirmed, so the ledger records
        # it like every completed action:
        # the history must not retain the
        # successor close without its
        # corrective reopen.
        box = self._corrective_scaffold(
            "2026-12-16T12:06:00Z", raced=True, restore_raced=True,
            repair_raced=True, final_raced=True)
        out = self._corrective_close()
        self.assertEqual(out["target_state"], "open")
        verbs = [r["verb"] for r in ledger() if r["ref"] == "41"]
        self.assertLess(max(i for i, v in enumerate(verbs)
                            if v == "close-issue"),
                        max(i for i, v in enumerate(verbs)
                            if v == "reopen-issue"))

    def test_a_confirmed_successor_close_is_recorded_before_attribution(self):
        # The successor close is confirmed by
        # its reply and readback, but the
        # final attribution scan cannot be
        # read whole. The confirmed close
        # still enters the ledger at once: a
        # restart must not lose the only
        # record of a state change that
        # already landed.
        box = self._corrective_scaffold(
            "2026-12-16T12:06:00Z", raced=True, restore_raced=True,
            repair_raced=True, final_scan_incomplete=True)
        out = self._corrective_close()
        self.assertEqual(
            (out["operator_handoff"], out.get("restore_failed"),
             out["target_state"]),
            (True, True, "closed"))
        closes = [r for r in ledger()
                  if r["verb"] == "close-issue" and r["ref"] == "41"]
        self.assertEqual(len(closes), 1)

    def test_a_close_reply_that_never_said_closed_emits_no_witness(self):
        # The close PATCH reply carries a title
        # and a closure stamp but never said
        # closed; a read-back confirms the
        # closure under a repurposed title.
        # The unconfirmed close answers with
        # no witness pair: witness_* is a
        # witness from a confirmed PATCH, and
        # this reply confirmed nothing.
        box = {"closed": False}
        path = "/repos/tiny-terminal/brain/issues/41"

        def view(state, title, updated_at, closed_at):
            return {"number": 41, "state": state, "title": title,
                    "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                    "created_at": "2026-12-16T11:59:00Z", "updated_at": updated_at,
                    "closed_at": closed_at, "html_url": "u41", "body": "b"}

        self.standing(40)
        self.gh.route("GET", path, view("open", "the duplicate", "2026-12-16T12:00:00Z", None))
        self.gh.route("GET", path, view("closed", "repurposed by an operator",
                                        "2026-12-16T12:01:00Z", "2026-12-16T12:01:00Z"),
                      when=lambda seen: box["closed"])

        def close_lands(seen):
            if seen.json().get("state") != "closed":
                return False
            box["closed"] = True
            return True

        self.gh.route("PATCH", path, {"number": 41, "title": "the duplicate",
                                      "user": {"login": "tiny-terminal"}, "labels": [],
                                      "comments": 0, "created_at": "2026-12-16T11:59:00Z",
                                      "updated_at": "2026-12-16T12:01:00Z",
                                      "closed_at": "2026-12-16T12:01:00Z",
                                      "html_url": "u41", "body": "b"},
                      when=close_lands)
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41,
                                   "survivor": 40, "close_not_before": "2026-12-16T12:00:00Z", "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "expect_title_prefix": "the ", "expect_creator": "tiny-terminal", "comment": "duplicate of #40"})
        self.assertEqual((out["close_unconfirmed"], out["classification_changed"]),
                         (True, True))
        self.assertNotIn("witness_title", out)
        self.assertNotIn("witness_closed_at", out)

    def test_a_reclose_between_the_authorizing_read_and_the_reopen_stops_the_undo(self):
        # The authorizing read still names this verb's
        # close, but by the binding read at the last
        # moment a person has reopened and closed the
        # target again: the closure standing now is
        # theirs, so the undo sends no reopen PATCH
        # and answers unconfirmed.
        survivor = {"number": 40, "state": "open", "title": "the standing ask",
                    "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                    "created_at": "2026-12-16T11:59:00Z", "html_url": "u40", "body": "b"}
        box = self.tracked(41)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/40", survivor)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/40",
                      dict(survivor, state="closed"),
                      when=lambda seen: box["state"] == "closed")
        reads = {"closed": 0}

        def second_closed_read(seen):
            if box["state"] != "closed":
                return False
            reads["closed"] += 1
            return reads["closed"] >= 2

        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41",
                      {"number": 41, "state": "closed", "title": "the duplicate",
                       "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                       "created_at": "2026-12-16T11:59:00Z",
                       "updated_at": "2026-12-16T12:05:00Z",
                       "closed_at": "2026-12-16T12:05:00Z",
                       "closed_by": {"login": "tiny-terminal"},
                       "html_url": "u41", "body": "b"},
                      when=second_closed_read)
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41,
                                   "survivor": 40, "close_not_before": "2026-12-16T12:00:00Z", "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "expect_title_prefix": "the ", "expect_creator": "tiny-terminal", "comment": "duplicate of #40"})
        self.assertEqual((out["reopen_failed"], out["undo_unconfirmed"]), (True, True))
        self.assertNotIn("reopened", out)
        patches = [r.json() for r in self.gh.requests("PATCH", "/repos/tiny-terminal/brain/issues/41")]
        self.assertEqual(patches, [{"state": "closed", "state_reason": "completed"}])

    def test_a_target_a_person_already_closed_is_never_reopened(self):
        # The person closed the duplicate themselves before the
        # hand acted: GitHub would accept a close against the
        # already-closed target, but that close changed
        # nothing, so nothing may be undone on its strength —
        # even when the survivor then closes too.
        self.standing(40)
        self.standing(41, state="closed")
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41,
                                   "survivor": 40, "close_not_before": "2026-12-16T12:00:00Z", "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "expect_title_prefix": "the ", "expect_creator": "tiny-terminal", "comment": "duplicate of #40"})
        self.assertEqual((out["closed_issue"], out["already_closed"]), ("tiny-terminal/brain", True))
        self.assertEqual(self.gh.requests("PATCH"), [])
        self.assertEqual(self.gh.requests("POST"), [])
        # The survivor closes before the hand's second read:
        # the answer names it, and still nothing reopens.
        state = {"reads": 0}

        def first_read(seen):
            state["reads"] += 1
            return state["reads"] == 1

        self.standing(40, state="closed")
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/40",
                      {"number": 40, "state": "open", "title": "the standing ask",
                       "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                       "created_at": "2026-12-16T11:59:00Z", "html_url": "u40", "body": "b"},
                      when=first_read)
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41,
                                   "survivor": 40, "close_not_before": "2026-12-16T12:00:00Z", "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "expect_title_prefix": "the ", "expect_creator": "tiny-terminal", "comment": "duplicate of #40"})
        self.assertEqual((out["survivor_closed"], out["already_closed"]), (True, True))
        self.assertNotIn("reopened", out)
        self.assertEqual(self.gh.requests("PATCH"), [])

    def test_a_failed_survivor_read_after_the_close_reopens_the_duplicate(self):
        # The survivor read fails after the duplicate closes:
        # the hand cannot confirm the survivor stands, so it
        # undoes its own close instead of leaving both asks
        # closed behind an exception — and the public note
        # says the survivor could not be confirmed open, not
        # that it closed.
        box = self.tracked(41)
        self.standing(40)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/40",
                      {"message": "boom"}, status=500, when=lambda seen: box["state"] == "closed")
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41,
                                   "survivor": 40, "close_not_before": "2026-12-16T12:00:00Z", "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "expect_title_prefix": "the ", "expect_creator": "tiny-terminal", "comment": "duplicate of #40"})
        self.assertEqual((out["survivor_closed"], out["reopened"], out["survivor_unconfirmed"]),
                         (True, True, True))
        comments = [r.json()["body"] for r in self.gh.requests("POST", "/repos/tiny-terminal/brain/issues/41/comments")]
        self.assertEqual(len(comments), 1)
        self.assertIn("could not confirm that #40 was still open", comments[0])

    def test_a_failed_comment_after_the_close_still_undoes_it_when_the_survivor_closed(self):
        # The explanatory comment fails and the survivor
        # closed in the same window: the comment's exception
        # must not skip the survivor re-check and the undo,
        # and the undo's answer keeps the original comment
        # failure distinct from the reopening note's fate.
        state = {"commented": False}

        def comment_lands(seen):
            state["commented"] = True
            return True

        self.tracked(41)
        self.standing(40, state="closed")
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/40",
                      {"number": 40, "state": "open", "title": "the standing ask",
                       "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                       "created_at": "2026-12-16T11:59:00Z", "html_url": "u40", "body": "b"},
                      when=lambda seen: not state["commented"])
        self.gh.route("POST", "/repos/tiny-terminal/brain/issues/41/comments",
                      {"message": "boom"}, status=500, when=comment_lands)
        self.gh.route("POST", "/repos/tiny-terminal/brain/issues/41/comments",
                      {"id": 6, "html_url": "c6"}, status=201,
                      when=lambda seen: "Reopening" in seen.json().get("body", ""))
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41,
                                   "survivor": 40, "close_not_before": "2026-12-16T12:00:00Z", "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "expect_title_prefix": "the ", "expect_creator": "tiny-terminal", "comment": "duplicate of #40"})
        self.assertEqual((out["survivor_closed"], out["reopened"]), (True, True))
        self.assertEqual(out["duplicate_comment_failed"], True)
        self.assertNotIn("comment_failed", out)

    def test_a_failed_comment_with_the_survivor_open_reports_comment_failed(self):
        # The close landed and the survivor stands, but the
        # comment was refused: the answer keeps the confirmed
        # close and names the comment's failure beside it.
        self.tracked(41)
        self.standing(40)
        self.gh.route("POST", "/repos/tiny-terminal/brain/issues/41/comments",
                      {"message": "boom"}, status=500)
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41,
                                   "survivor": 40, "close_not_before": "2026-12-16T12:00:00Z", "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "expect_title_prefix": "the ", "expect_creator": "tiny-terminal", "comment": "duplicate of #40"})
        self.assertEqual((out["closed_issue"], out["comment_failed"]), ("tiny-terminal/brain", True))
        self.assertEqual([r["verb"] for r in ledger()], ["close-issue-intent", "close-issue-sending", "close-issue-dispatched", "close-issue"])

    def test_a_failed_reopening_note_still_returns_the_confirmed_reopen(self):
        # GitHub reopens the duplicate and then refuses the
        # explanatory note: the reopen is confirmed and
        # recorded, so the answer returns it with the note's
        # failure named, not as an unconfirmed close.
        box = self.tracked(41)
        self.standing(40)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/40",
                      {"number": 40, "state": "closed", "title": "the standing ask",
                       "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                       "created_at": "2026-12-16T11:59:00Z", "html_url": "u40", "body": "b"},
                      when=lambda seen: box["state"] == "closed")
        self.gh.route("POST", "/repos/tiny-terminal/brain/issues/41/comments",
                      {"message": "boom"}, status=500)
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41,
                                   "survivor": 40, "close_not_before": "2026-12-16T12:00:00Z", "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "expect_title_prefix": "the ", "expect_creator": "tiny-terminal", "comment": "duplicate of #40"})
        self.assertEqual((out["survivor_closed"], out["reopened"], out["comment_failed"]),
                         (True, True, True))
        self.assertEqual([r["verb"] for r in ledger()], ["close-issue-intent", "close-issue-sending", "close-issue-dispatched", "reopen-issue"])

    def test_an_operator_close_after_the_reopen_is_not_reported_restored(self):
        # The undo reopens the duplicate, then an
        # operator closes it again before the
        # explanation's recheck: the note is
        # suppressed, and the answer reports the
        # final closed state beside the reopen
        # instead of confirming a restoration the
        # operator already reversed. The reopen
        # stays as evidence the PATCH happened;
        # recovery reassesses the pair rather
        # than adopting a closed ask.
        box = self.tracked(41)
        self.standing(40)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/40",
                      {"number": 40, "state": "closed", "title": "the standing ask",
                       "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                       "created_at": "2026-12-16T11:59:00Z", "html_url": "u40", "body": "b"},
                      when=lambda seen: box["state"] == "closed")

        def reopen_then_operator_closes(seen):
            if seen.json().get("state") != "open":
                return False
            box.update(state="open", updated_at="2026-12-16T12:02:00Z", closed_at=None)
            box["operator_closed"] = True
            return True

        self.gh.route("PATCH", "/repos/tiny-terminal/brain/issues/41",
                      {"number": 41, "state": "open", "title": "the duplicate",
                       "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                       "created_at": "2026-12-16T11:59:00Z",
                       "updated_at": "2026-12-16T12:02:00Z", "closed_at": None,
                       "html_url": "u41", "body": "b"},
                      when=reopen_then_operator_closes)
        post_reopen_reads = {"n": 0}

        def operator_close_seen_late(seen):
            # Only the final pre-comment read sees
            # the operator's close: the first
            # post-reopen read still answers open,
            # so reusing it instead of reading
            # again would post the note and fail.
            if not box.get("operator_closed"):
                return False
            post_reopen_reads["n"] += 1
            return post_reopen_reads["n"] > 1

        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41",
                      {"number": 41, "state": "closed", "title": "the duplicate",
                       "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                       "created_at": "2026-12-16T11:59:00Z",
                       "updated_at": "2026-12-16T12:03:00Z",
                       "closed_at": "2026-12-16T12:03:00Z",
                       "html_url": "u41", "body": "b"},
                      when=operator_close_seen_late)
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41,
                                   "survivor": 40, "close_not_before": "2026-12-16T12:00:00Z", "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "expect_title_prefix": "the ", "expect_creator": "tiny-terminal", "comment": "duplicate of #40"})
        self.assertEqual((out["reopened"], out["undo_unconfirmed"], out["target_state"]),
                         (True, True, "closed"))
        self.assertEqual(out["comment_skipped_subject_changed"], True)
        self.assertNotIn("target_open", out)
        self.assertEqual(self.gh.requests("POST", "/repos/tiny-terminal/brain/issues/41/comments"), [])

    def test_a_note_less_reopen_still_verifies_the_restored_target(self):
        # The reopening note cannot be screened, and
        # an operator closes the target again after
        # the reopen: with no note to post, the
        # target is still verified, so the answer
        # carries undo_unconfirmed and the observed
        # closed state beside reopened instead of
        # reporting a restoration that no longer
        # stands.
        box = self.tracked(41)
        self.standing(40)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/40",
                      {"number": 40, "state": "closed", "title": "the standing ask",
                       "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                       "created_at": "2026-12-16T11:59:00Z", "html_url": "u40", "body": "b"},
                      when=lambda seen: box["state"] == "closed")

        def reopen_then_operator_closes(seen):
            if seen.json().get("state") != "open":
                return False
            box.update(state="open", updated_at="2026-12-16T12:02:00Z", closed_at=None)
            box["operator_closed"] = True
            return True

        self.gh.route("PATCH", "/repos/tiny-terminal/brain/issues/41",
                      {"number": 41, "state": "open", "title": "the duplicate",
                       "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                       "created_at": "2026-12-16T11:59:00Z",
                       "updated_at": "2026-12-16T12:02:00Z", "closed_at": None,
                       "html_url": "u41", "body": "b"},
                      when=reopen_then_operator_closes)
        post_reopen_reads = {"n": 0}

        def operator_close_seen_late(seen):
            if not box.get("operator_closed"):
                return False
            post_reopen_reads["n"] += 1
            return post_reopen_reads["n"] > 1

        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41",
                      {"number": 41, "state": "closed", "title": "the duplicate",
                       "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                       "created_at": "2026-12-16T11:59:00Z",
                       "updated_at": "2026-12-16T12:03:00Z",
                       "closed_at": "2026-12-16T12:03:00Z",
                       "html_url": "u41", "body": "b"},
                      when=operator_close_seen_late)
        real_guarded = actions.guarded

        def note_refused(fields, kind, context, judge=True):
            if fields.get("body", "").startswith("Reopening this ask"):
                raise hand.HandError("note refused")
            return real_guarded(fields, kind, context, judge)

        with mock.patch.object(actions, "guarded", side_effect=note_refused):
            out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41,
                                       "survivor": 40, "close_not_before": "2026-12-16T12:00:00Z", "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "expect_title_prefix": "the ", "expect_creator": "tiny-terminal", "comment": "duplicate of #40"})
        self.assertEqual((out["reopened"], out["undo_unconfirmed"], out["target_state"]),
                         (True, True, "closed"))
        self.assertEqual(out["comment_failed"], True)
        self.assertNotIn("target_open", out)
        self.assertEqual(self.gh.requests("POST", "/repos/tiny-terminal/brain/issues/41/comments"), [])

    def test_an_unconfirmed_reopen_is_reported_as_failed(self):
        # The reopen PATCH answers without confirming the
        # issue open, and the read-back still shows it closed:
        # no success is recorded and no note is posted. The
        # fixture's GET tracks its PATCHes, so the reopen
        # PATCH that changes nothing cannot pass as confirmed.
        box = self.tracked(41)
        self.standing(40)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/40",
                      {"number": 40, "state": "closed", "title": "the standing ask",
                       "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                       "created_at": "2026-12-16T11:59:00Z", "html_url": "u40", "body": "b"},
                      when=lambda seen: box["state"] == "closed")
        self.gh.route("PATCH", "/repos/tiny-terminal/brain/issues/41",
                      {"number": 41, "state": "closed", "html_url": "u41",
                       "updated_at": "2026-12-16T12:01:00Z", "closed_at": "2026-12-16T12:01:00Z"},
                      when=lambda seen: seen.json().get("state") == "open")
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41,
                                   "survivor": 40, "close_not_before": "2026-12-16T12:00:00Z", "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "expect_title_prefix": "the ", "expect_creator": "tiny-terminal", "comment": "duplicate of #40"})
        self.assertEqual((out["survivor_closed"], out["reopen_failed"]), (True, True))
        self.assertEqual(self.gh.requests("POST"), [])
        # Only the close's write-ahead intent stands: no
        # success was recorded for the unconfirmed reopen.
        self.assertEqual([r["verb"] for r in ledger()], ["close-issue-intent", "close-issue-sending", "close-issue-dispatched"])

    def test_a_newer_closure_of_the_duplicate_is_not_undone(self):
        # The hand closes the duplicate; a person reopens and
        # closes it again before the undo reads it back. The
        # close timestamps moved, so the closure standing now
        # is not the hand's to reverse: the undo answers
        # unconfirmed and sends no reopen.
        box = self.tracked(41)
        self.standing(40)

        def person_reclosed(seen):
            if box["state"] != "closed":
                return False
            box.update(updated_at="2026-12-16T12:09:00Z", closed_at="2026-12-16T12:09:00Z")
            return True

        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/40",
                      {"number": 40, "state": "closed", "title": "the standing ask",
                       "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                       "created_at": "2026-12-16T11:59:00Z", "html_url": "u40", "body": "b"},
                      when=person_reclosed)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41",
                      {"number": 41, "state": "closed", "title": "the duplicate",
                       "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                       "created_at": "2026-12-16T11:59:00Z", "updated_at": "2026-12-16T12:09:00Z",
                       "closed_at": "2026-12-16T12:09:00Z", "html_url": "u41", "body": "b"},
                      when=lambda seen: box["updated_at"].endswith("12:09:00Z"))
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41,
                                   "survivor": 40, "close_not_before": "2026-12-16T12:00:00Z", "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "expect_title_prefix": "the ", "expect_creator": "tiny-terminal", "comment": "duplicate of #40"})
        self.assertEqual((out["survivor_closed"], out["reopen_failed"], out["undo_unconfirmed"]),
                         (True, True, True))
        patches = [r.json() for r in self.gh.requests("PATCH", "/repos/tiny-terminal/brain/issues/41")]
        self.assertEqual(patches, [{"state": "closed", "state_reason": "completed"}])
        self.assertEqual(self.gh.requests("POST"), [])
        self.assertEqual([r["verb"] for r in ledger()], ["close-issue-intent", "close-issue-sending", "close-issue-dispatched"])

    def test_an_ambiguous_close_is_reconciled_not_reopened(self):
        # The close commits but its reply is a 500: the hand
        # checks both issues and answers close_unconfirmed.
        # The survivor stands, so nothing reopens; the caller
        # learns the close landed without a usable reply.
        box = self.tracked(41)
        self.standing(40)

        def close_commits_reply_lost(seen):
            if seen.json().get("state") != "closed":
                return False
            box.update(state="closed", updated_at="2026-12-16T12:01:00Z",
                       closed_at="2026-12-16T12:01:00Z")
            return True

        self.gh.route("PATCH", "/repos/tiny-terminal/brain/issues/41",
                      {"message": "boom"}, status=500, when=close_commits_reply_lost)
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41,
                                   "survivor": 40, "close_not_before": "2026-12-16T12:00:00Z", "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "expect_title_prefix": "the ", "expect_creator": "tiny-terminal", "comment": "duplicate of #40"})
        self.assertEqual((out["close_unconfirmed"], out["survivor_closed"]), (True, False))
        patches = [r.json() for r in self.gh.requests("PATCH", "/repos/tiny-terminal/brain/issues/41")]
        self.assertEqual(patches, [{"state": "closed", "state_reason": "completed"}])

    def test_an_ambiguous_close_read_back_retitled_stays_unverified(self):
        # The PATCH commits but its reply is lost,
        # and the read-back finds the target
        # closed under a title outside the
        # selected family: that verified closure
        # is not this pair's cleanup, and nothing
        # reopens on a read-back alone.
        box = self.tracked(41)
        self.standing(40)

        def close_commits_retitled(seen):
            if seen.json().get("state") != "closed":
                return False
            box.update(state="closed", title="repurposed by an operator",
                       updated_at="2026-12-16T12:01:00Z",
                       closed_at="2026-12-16T12:01:00Z")
            return True

        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41",
                      {"number": 41, "state": "closed", "title": "repurposed by an operator",
                       "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                       "created_at": "2026-12-16T11:59:00Z",
                       "closed_at": "2026-12-16T12:01:00Z",
                       "html_url": "u41", "body": "b"},
                      when=lambda seen: box["state"] == "closed")
        self.gh.route("PATCH", "/repos/tiny-terminal/brain/issues/41",
                      {"message": "boom"}, status=500, when=close_commits_retitled)
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41,
                                   "survivor": 40, "close_not_before": "2026-12-16T12:00:00Z", "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "expect_title_prefix": "the ", "expect_creator": "tiny-terminal", "comment": "duplicate of #40"})
        self.assertEqual((out["close_unconfirmed"], out["target_unverified"],
                          out["classification_changed"]), (True, True, True))
        patches = [r.json() for r in self.gh.requests("PATCH", "/repos/tiny-terminal/brain/issues/41")]
        self.assertEqual(patches, [{"state": "closed", "state_reason": "completed"}])

    def test_an_ambiguous_close_verifying_absence_forgets_the_listing(self):
        # The close reply is lost and the target
        # now 404s beside a repository that
        # answers: the verified absence earns the
        # cleanup result, and the ordinary
        # listing cached while the issue stood
        # open is forgotten, exactly as on a
        # verified-closed read-back.
        box = self.tracked(41)
        self.standing(40)

        def close_reply_lost(seen):
            if seen.json().get("state") != "closed":
                return False
            box["patched"] = True
            return True

        self.gh.route("PATCH", "/repos/tiny-terminal/brain/issues/41",
                      {"message": "boom"}, status=500, when=close_reply_lost)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41",
                      {"message": "Not Found"}, status=404,
                      when=lambda seen: box.get("patched"))
        self.gh.route("GET", "/repos/tiny-terminal/brain",
                      {"full_name": "tiny-terminal/brain"})
        with mock.patch.object(actions.cache, "forget", wraps=actions.cache.forget) as forget:
            out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41,
                                   "survivor": 40, "close_not_before": "2026-12-16T12:00:00Z", "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "expect_title_prefix": "the ", "expect_creator": "tiny-terminal", "comment": "duplicate of #40"})
        self.assertEqual((out["close_unconfirmed"], out["survivor_closed"]), (True, False))
        self.assertNotIn("target_unverified", out)
        forget.assert_called_with("issues", "tiny-terminal/brain")

    def test_an_ambiguous_close_whose_readback_fails_stays_unverified(self):
        # The PATCH 500s without closing and the
        # read-back fails too: the survivor standing
        # proves nothing about the target, so the
        # answer is target_unverified — never the
        # cleanup result that would clear the
        # caller's checkpoint over an open duplicate.
        box = self.tracked(41)
        self.standing(40)

        def close_fails(seen):
            if seen.json().get("state") != "closed":
                return False
            box["patched"] = True
            return True

        self.gh.route("PATCH", "/repos/tiny-terminal/brain/issues/41",
                      {"message": "boom"}, status=500, when=close_fails)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41",
                      {"message": "boom"}, status=500,
                      when=lambda seen: box.get("patched"))
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41,
                                   "survivor": 40, "close_not_before": "2026-12-16T12:00:00Z", "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "expect_title_prefix": "the ", "expect_creator": "tiny-terminal", "comment": "duplicate of #40"})
        self.assertEqual((out["close_unconfirmed"], out["target_unverified"],
                          out["survivor_closed"]), (True, True, False))

    def test_an_empty_target_read_is_never_already_closed(self):
        # The first target GET answers an empty
        # object (no state): already_closed would
        # clear the pair over a duplicate nothing
        # proved closed, so the target stays
        # unverified and nothing is sent.
        self.standing(40)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41", {})
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41,
                                   "survivor": 40, "close_not_before": "2026-12-16T12:00:00Z", "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "expect_title_prefix": "the ", "expect_creator": "tiny-terminal"})
        self.assertEqual((out["close_unconfirmed"], out["target_unverified"]), (True, True))
        self.assertNotIn("already_closed", out)
        self.assertEqual(self.gh.requests("PATCH"), [])

    def test_a_missing_target_is_absent_only_when_the_repository_answers(self):
        # A 404 beside a repository that does not
        # answer proves no absence (GitHub 404s
        # repositories the token cannot see); with
        # the repository answering, the same 404
        # is a verified absence and already_closed
        # stands.
        self.standing(40)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41",
                      {"message": "Not Found"}, status=404)
        self.gh.route("GET", "/repos/tiny-terminal/brain",
                      {"message": "Not Found"}, status=404)
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41,
                                   "survivor": 40, "close_not_before": "2026-12-16T12:00:00Z", "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "expect_title_prefix": "the ", "expect_creator": "tiny-terminal"})
        self.assertEqual((out["close_unconfirmed"], out["target_unverified"]), (True, True))
        self.assertNotIn("already_closed", out)
        self.gh.route("GET", "/repos/tiny-terminal/brain",
                      {"full_name": "tiny-terminal/brain"})
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41,
                                   "survivor": 40, "close_not_before": "2026-12-16T12:00:00Z", "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "expect_title_prefix": "the ", "expect_creator": "tiny-terminal"})
        self.assertEqual((out["closed_issue"], out["already_closed"]),
                         ("tiny-terminal/brain", True))

    def test_a_target_vanishing_before_the_patch_needs_the_repository_to_answer(self):
        # The final pre-PATCH read 404s while the
        # repository does not answer either: the
        # absence is unproven, so the close stays
        # unverified instead of already_closed.
        self.tracked(41)
        self.standing(40)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41",
                      {"message": "Not Found"}, status=404,
                      when=lambda seen: any(r["verb"] == "close-issue-intent" for r in ledger()))
        self.gh.route("GET", "/repos/tiny-terminal/brain",
                      {"message": "Not Found"}, status=404)
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41,
                                   "survivor": 40, "close_not_before": "2026-12-16T12:00:00Z", "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "expect_title_prefix": "the ", "expect_creator": "tiny-terminal"})
        self.assertEqual((out["close_unconfirmed"], out["target_unverified"]), (True, True))
        self.assertNotIn("already_closed", out)
        self.assertEqual(self.gh.requests("PATCH"), [])

    def test_an_ambiguous_close_with_the_survivor_gone_stays_unconfirmed(self):
        # The same lost reply, but the survivor closed too:
        # the closed target is never reopened on its state
        # alone (a person's close reads identically), and the
        # answer names the survivor's fall so the caller's
        # checkpointed recovery decides.
        box = self.tracked(41)
        self.standing(40)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/40",
                      {"number": 40, "state": "closed", "title": "the standing ask",
                       "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                       "created_at": "2026-12-16T11:59:00Z", "html_url": "u40", "body": "b"},
                      when=lambda seen: box["state"] == "closed")

        def close_commits_reply_lost(seen):
            if seen.json().get("state") != "closed":
                return False
            box.update(state="closed", updated_at="2026-12-16T12:01:00Z",
                       closed_at="2026-12-16T12:01:00Z")
            return True

        self.gh.route("PATCH", "/repos/tiny-terminal/brain/issues/41",
                      {"message": "boom"}, status=500, when=close_commits_reply_lost)
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41,
                                   "survivor": 40, "close_not_before": "2026-12-16T12:00:00Z", "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "expect_title_prefix": "the ", "expect_creator": "tiny-terminal", "comment": "duplicate of #40"})
        self.assertEqual((out["close_unconfirmed"], out["survivor_closed"]), (True, True))
        patches = [r.json() for r in self.gh.requests("PATCH", "/repos/tiny-terminal/brain/issues/41")]
        self.assertEqual(patches, [{"state": "closed", "state_reason": "completed"}])

    def test_a_retitled_pair_stops_the_close(self):
        # The caller selected the pair under a title prefix
        # and creator; a survivor retitled since the listing
        # no longer asks for the same fix, so nothing closes.
        self.tracked(41, title="Needs a person: top up the X API credits (X silent since 2026-12-14)")
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/40",
                      {"number": 40, "state": "open", "title": "something else entirely",
                       "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                       "created_at": "2026-12-16T11:59:00Z", "html_url": "u40", "body": "b"})
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41, "survivor": 40, "close_not_before": "2026-12-16T12:00:00Z", "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef",
                                   "comment": "duplicate of #40",
                                   "expect_title_prefix": "Needs a person: top up the X API credits",
                                   "expect_creator": "tiny-terminal"})
        self.assertEqual(out["classification_changed"], True)
        self.assertEqual(self.gh.requests("PATCH"), [])
        self.assertEqual(self.gh.requests("POST"), [])

    def test_a_retitled_target_stops_the_close(self):
        # The target itself was retitled into an independent
        # issue after the caller's listing: closing it as a
        # duplicate would act on a stale selection.
        self.tracked(41, title="an independent request")
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/40",
                      {"number": 40, "state": "open",
                       "title": "Needs a person: top up the X API credits (X silent since 2026-12-14)",
                       "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                       "created_at": "2026-12-16T11:59:00Z", "html_url": "u40", "body": "b"})
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41, "survivor": 40, "close_not_before": "2026-12-16T12:00:00Z", "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef",
                                   "comment": "duplicate of #40",
                                   "expect_title_prefix": "Needs a person: top up the X API credits",
                                   "expect_creator": "tiny-terminal"})
        self.assertEqual(out["classification_changed"], True)
        self.assertEqual(self.gh.requests("PATCH"), [])

    def _close_intent(self, at="2026-12-16T12:00:30Z", number=41, survivor=40):
        # The write-ahead row the lost close recorded just
        # before its PATCH: recovery attributes the closure
        # to that close only beside such a row.
        stamp = datetime.fromisoformat(at.replace("Z", "+00:00")).timestamp()
        with mock.patch.dict(os.environ, {"TEENY_NOW": str(stamp)}):
            intent_at = actions._record_close_intent("tiny-terminal/brain", number, survivor, "outage-asks", "0123456789abcdef0123456789abcdef")
            self.assertIsNotNone(intent_at)
            self.assertTrue(actions._record_close_sending("tiny-terminal/brain", number, survivor, intent_at))
            self.assertTrue(actions._record_close_dispatched("tiny-terminal/brain", number, survivor,
                                                             intent_at, "confirmed"))

    def test_reopen_owed_recovers_a_close_whose_answer_was_lost(self):
        # The close goes through the real verb while the
        # survivor stands, so the nonce recovery later
        # presents is the one `close_issue` itself
        # recorded — a fixture writing the nonce
        # directly would still pass if the verb stopped
        # passing it. The survivor then closes, and
        # recovery reopens the target — only because
        # the survivor no longer stands.
        box = self.tracked(41, title="the standing ask")
        self.standing(40)
        stamp = datetime.fromisoformat("2026-12-16T12:00:30+00:00").timestamp()
        with mock.patch.dict(os.environ, {"TEENY_NOW": str(stamp)}):
            closed = actions.close_issue(
                {"repo": "tiny-terminal/brain", "number": 41, "survivor": 40,
                 "expect_title_prefix": "the standing ask",
                 "expect_creator": "tiny-terminal",
                 "recovery_owner": "outage-asks",
                 "recovery_nonce": "0123456789abcdef0123456789abcdef",
                 "close_not_before": "2026-12-16T12:00:00Z"})
        self.assertEqual(closed["closed_issue"], "tiny-terminal/brain")
        self.assertEqual(box["state"], "closed")
        # The survivor closes too; the target now reads
        # as the hand's own closure (closed_by), which
        # recovery attribution requires.
        self.standing(41, state="closed")
        self.standing(40, state="closed")
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41/events",
                      [{"event": "closed", "created_at": "2026-12-16T12:01:00Z",
                        "actor": {"login": "tiny-terminal"}}])
        self.gh.route("PATCH", "/repos/tiny-terminal/brain/issues/41",
                      {"number": 41, "state": "open", "html_url": "u41"},
                      when=lambda seen: seen.json().get("state") == "open")
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41, "survivor": 40,
                                   "reopen_owed": True, "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef",
                                   "expect_title_prefix": "the standing ask",
                                   "expect_creator": "tiny-terminal",
                                   "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "close_not_before": "2026-12-16T12:00:00Z"})
        self.assertEqual((out["survivor_closed"], out["reopened"]), (True, True))
        patches = [r.json() for r in self.gh.requests("PATCH", "/repos/tiny-terminal/brain/issues/41")]
        self.assertEqual(patches, [{"state": "closed", "state_reason": "completed"},
                                   {"state": "open"}])

    def test_recovery_without_a_dispatch_row_restores_instead_of_reopening(self):
        # The hand stopped after its sending row but
        # before the PATCH, so the only closure in
        # history is an ordinary same-account close.
        # The sending row proves possible dispatch, not
        # proof: recovery must not reopen that closure
        # even with the survivor gone — it answers
        # restore_owed so the caller replaces its ask.
        stamp = datetime.fromisoformat("2026-12-16T12:00:30+00:00").timestamp()
        with mock.patch.dict(os.environ, {"TEENY_NOW": str(stamp)}):
            intent_at = actions._record_close_intent("tiny-terminal/brain", 41, 40, "outage-asks", "0123456789abcdef0123456789abcdef")
            self.assertTrue(actions._record_close_sending("tiny-terminal/brain", 41, 40, intent_at))
        self.standing(41, state="closed")
        self.standing(40, state="closed")
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41/events",
                      [{"event": "closed", "created_at": "2026-12-16T12:01:00Z",
                        "actor": {"login": "tiny-terminal"}}])
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41, "survivor": 40,
                                   "reopen_owed": True, "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef",
                                   "expect_title_prefix": "the standing ask",
                                   "expect_creator": "tiny-terminal",
                                   "close_not_before": "2026-12-16T12:00:00Z"})
        self.assertEqual((out["recovery_terminal"], out["terminal_reason"], out["restore_owed"]),
                         (True, "restore_replacement", True))
        self.assertEqual(self.gh.requests("PATCH"), [])

    def test_recovery_with_an_ambiguous_dispatch_restores_instead_of_reopening(self):
        # The PATCH went out but its answer was lost, so
        # the dispatch row records "ambiguous": the
        # standing closure may be this send's or a
        # successor's, and the row cannot tell them
        # apart. Recovery must not reopen a closure it
        # cannot own — it answers restore_owed so the
        # caller replaces its ask.
        stamp = datetime.fromisoformat("2026-12-16T12:00:30+00:00").timestamp()
        with mock.patch.dict(os.environ, {"TEENY_NOW": str(stamp)}):
            intent_at = actions._record_close_intent("tiny-terminal/brain", 41, 40, "outage-asks", "0123456789abcdef0123456789abcdef")
            self.assertTrue(actions._record_close_sending("tiny-terminal/brain", 41, 40, intent_at))
            self.assertTrue(actions._record_close_dispatched("tiny-terminal/brain", 41, 40,
                                                             intent_at, "ambiguous"))
        self.standing(41, state="closed")
        self.standing(40, state="closed")
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41, "survivor": 40,
                                   "reopen_owed": True, "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef",
                                   "expect_title_prefix": "the standing ask",
                                   "expect_creator": "tiny-terminal",
                                   "close_not_before": "2026-12-16T12:00:00Z"})
        self.assertEqual((out["recovery_terminal"], out["terminal_reason"], out["restore_owed"]),
                         (True, "restore_replacement", True))
        self.assertEqual(self.gh.requests("PATCH"), [])

    def test_a_refused_close_patch_records_rejected_and_observed_open(self):
        # GitHub answers the close PATCH with a 422:
        # the refusal proves this send closed nothing,
        # so the dispatch row records "rejected", and
        # the reconcile read-back that finds the target
        # open records "observed_open" beside it.
        # Neither outcome lets a later closure be
        # attributed to this send.
        self.tracked(41)
        self.standing(40)
        self.gh.route("PATCH", "/repos/tiny-terminal/brain/issues/41",
                      {"message": "Validation Failed"}, status=422)
        with self.assertRaises(hand.HandError):
            actions.close_issue({"repo": "tiny-terminal/brain", "number": 41,
                                 "survivor": 40, "close_not_before": "2026-12-16T12:00:00Z", "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "expect_title_prefix": "the ", "expect_creator": "tiny-terminal", "comment": "duplicate of #40"})
        outcomes = [json.loads(r["detail"])["outcome"] for r in ledger()
                    if r["verb"] == "close-issue-dispatched"]
        self.assertEqual(outcomes, ["rejected", "observed_open"])
        intent_at = [json.loads(r["detail"])["intent_at"] for r in ledger()
                     if r["verb"] == "close-issue-dispatched"][0]
        status, at, _owner, _dispatched, _nonce_hash, _witness, _prefix = actions._close_intent_at(
            "tiny-terminal/brain", 41, 40, intent_at + 3600)
        self.assertEqual((status, at), ("unattributable", intent_at))

    def test_a_confirmation_read_failure_after_the_patch_is_ambiguous_not_rejected(self):
        # GitHub answers the close PATCH, but the
        # confirmation read fails with a 422 of its
        # own: that refusal is the read's, not the
        # PATCH's, and says nothing about whether
        # the close committed. The dispatch records
        # "ambiguous" — never "rejected", which is
        # reserved for a PATCH GitHub itself
        # refused.
        self.standing(41)
        self.standing(40)
        self.gh.route("PATCH", "/repos/tiny-terminal/brain/issues/41",
                      {"number": 41, "state": "open", "html_url": "u41"})
        reads = {"n": 0}

        def after_first_read(seen):
            # The pre-PATCH reads succeed (the
            # selection read and the classification
            # re-read immediately before the PATCH);
            # every read after them — the
            # confirmation read first — fails with
            # the 422.
            reads["n"] += 1
            return reads["n"] > 2

        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41",
                      {"message": "Validation Failed"}, status=422, when=after_first_read)
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41,
                                   "survivor": 40, "close_not_before": "2026-12-16T12:00:00Z", "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "expect_title_prefix": "the ", "expect_creator": "tiny-terminal", "comment": "duplicate of #40"})
        self.assertEqual(out["close_unconfirmed"], True)
        outcomes = [json.loads(r["detail"])["outcome"] for r in ledger()
                    if r["verb"] == "close-issue-dispatched"]
        self.assertEqual(outcomes, ["ambiguous"])

    def test_recovery_without_the_checkpoint_nonce_restores_instead_of_reopening(self):
        # The owner name is asserted by whoever
        # presents it — every broker caller shares
        # one bearer — so entitlement rests on the
        # checkpoint nonce: the intent row recorded
        # only its hash. A recovery naming the
        # right owner but presenting no nonce, or
        # the wrong one, cannot undo the close;
        # it ends terminally with a replacement
        # owed, and the target is never reopened.
        self._close_intent()
        self.standing(41, state="closed")
        self.standing(40, state="closed")
        for nonce in (None, "ffffffffffffffffffffffffffffffff"):
            body = {"repo": "tiny-terminal/brain", "number": 41, "survivor": 40,
                    "reopen_owed": True, "recovery_owner": "outage-asks",
                    "expect_title_prefix": "the standing ask",
                    "expect_creator": "tiny-terminal",
                    "close_not_before": "2026-12-16T12:00:00Z"}
            if nonce is not None:
                body["recovery_nonce"] = nonce
            out = actions.close_issue(body)
            self.assertEqual((out["recovery_terminal"], out["terminal_reason"], out["restore_owed"]),
                             (True, "unproven_checkpoint", True))
        self.assertEqual(self.gh.requests("PATCH"), [])
        # The ledger never held the nonce itself.
        intent = [json.loads(r["detail"]) for r in ledger()
                  if r["verb"] == "close-issue-intent"][0]
        self.assertNotIn("0123456789abcdef0123456789abcdef", json.dumps(intent))
        self.assertIn("recovery_nonce_sha256", intent)

    def test_a_checkpointed_close_without_a_nonce_is_refused(self):
        # A checkpointed survivor close is a
        # recoverable close: without the nonce its
        # checkpoint recorded, a later recovery
        # could only trust the owner name any
        # caller can assert, so the close is
        # refused before anything is sent.
        with self.assertRaises(hand.HandError):
            actions.close_issue({"repo": "tiny-terminal/brain", "number": 41, "survivor": 40,
                                 "expect_title_prefix": "the standing ask",
                                 "expect_creator": "tiny-terminal",
                                 "recovery_owner": "outage-asks",
                                 "close_not_before": "2026-12-16T12:00:00Z"})
        self.assertEqual(self.gh.requests("PATCH"), [])

    def test_a_bare_survivor_close_is_refused(self):
        # A survivor close can reopen its target when
        # the survivor stops standing, so it is never
        # admitted bare: without its checkpoint window
        # (and the owner and nonce that window pulls
        # in) or without the classification the pair
        # was selected under, the close is refused
        # before anything is sent.
        with self.assertRaises(hand.HandError):
            actions.close_issue({"repo": "tiny-terminal/brain", "number": 41, "survivor": 40,
                                 "comment": "duplicate of #40"})
        with self.assertRaises(hand.HandError):
            actions.close_issue({"repo": "tiny-terminal/brain", "number": 41, "survivor": 40,
                                 "recovery_owner": "outage-asks",
                                 "recovery_nonce": "0123456789abcdef0123456789abcdef",
                                 "close_not_before": "2026-12-16T12:00:00Z"})
        self.assertEqual(self.gh.requests("PATCH"), [])
        self.assertEqual(self.gh.requests("POST"), [])

    def test_recovery_restores_when_a_reopen_stamp_falls_inside_the_skew(self):
        # A reopen stamped before the intent but inside
        # the clock-skew window may have followed this
        # send's own close: discarding it as pre-intent
        # history would leave a successor's closure as
        # the only candidate. The fixed stamps can
        # never resolve the ordering, so recovery
        # restores by replacement and reopens nothing.
        self._close_intent()
        self.standing(41, state="closed")
        self.standing(40, state="closed")
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41/events",
                      [{"event": "reopened", "created_at": "2026-12-16T12:00:22Z",
                        "actor": {"login": "tiny-terminal"}},
                       {"event": "closed", "created_at": "2026-12-16T12:01:00Z",
                        "actor": {"login": "tiny-terminal"}}])
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41, "survivor": 40,
                                   "reopen_owed": True, "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef",
                                   "expect_title_prefix": "the standing ask",
                                   "expect_creator": "tiny-terminal",
                                   "close_not_before": "2026-12-16T12:00:00Z"})
        self.assertEqual((out["recovery_terminal"], out["terminal_reason"], out["restore_owed"]),
                         (True, "restore_replacement", True))
        self.assertEqual(self.gh.requests("PATCH"), [])

    def test_recovery_by_another_job_than_the_recorded_owner_is_refused(self):
        # The close-intent row recorded outage-asks as
        # the job entitled to undo this close. Another
        # job presenting the same window, survivor and
        # classification is not entitled: recovery
        # refuses terminally and reopens nothing.
        self._close_intent()
        self.standing(41, state="closed")
        self.standing(40, state="closed")
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41, "survivor": 40,
                                   "reopen_owed": True, "recovery_owner": "another-job",
                                   "expect_title_prefix": "the standing ask",
                                   "expect_creator": "tiny-terminal",
                                   "close_not_before": "2026-12-16T12:00:00Z"})
        self.assertEqual((out["recovery_terminal"], out["terminal_reason"]),
                         (True, "foreign_recovery"))
        self.assertEqual(self.gh.requests("PATCH"), [])

    def test_a_get_only_retitle_after_a_timestamp_less_close_sends_no_reopen(self):
        # The close PATCH answers closed under the
        # selected title but carries no timestamps, so
        # a confirmation GET settles the mark — and
        # that GET shows an operator retitle. The GET
        # cannot date the retitle to before the PATCH,
        # so it authorizes no compensating reopen: the
        # close stands unconfirmed, with the PATCH
        # witness named for recovery.
        box = {"closed": False}
        path = "/repos/tiny-terminal/brain/issues/41"

        def view(state, title, updated_at, closed_at):
            return {"number": 41, "state": state, "title": title,
                    "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                    "created_at": "2026-12-16T11:59:00Z", "updated_at": updated_at,
                    "closed_at": closed_at, "html_url": "u41", "body": "b"}

        self.standing(40)
        self.gh.route("GET", path, view("open", "the duplicate", "2026-12-16T12:00:00Z", None))
        self.gh.route("GET", path, view("closed", "repurposed by an operator",
                                        "2026-12-16T12:01:00Z", "2026-12-16T12:01:00Z"),
                      when=lambda seen: box["closed"])

        def close_lands(seen):
            if seen.json().get("state") != "closed":
                return False
            box["closed"] = True
            return True

        self.gh.route("PATCH", path, {"number": 41, "state": "closed", "title": "the duplicate",
                                      "user": {"login": "tiny-terminal"}, "labels": [],
                                      "comments": 0, "created_at": "2026-12-16T11:59:00Z",
                                      "html_url": "u41", "body": "b"},
                      when=close_lands)
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41,
                                   "survivor": 40, "close_not_before": "2026-12-16T12:00:00Z", "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "expect_title_prefix": "the ", "expect_creator": "tiny-terminal", "comment": "duplicate of #40"})
        self.assertEqual((out["close_unconfirmed"], out["target_unverified"],
                          out["classification_changed"]), (True, True, True))
        # The PATCH reply carried no closure stamp,
        # so it witnesses nothing recovery could
        # attribute: a stamp borrowed from the
        # confirmation GET could name a newer
        # closure than the reply witnessed.
        self.assertNotIn("witness_title", out)
        self.assertNotIn("witness_closed_at", out)
        patches = [r.json() for r in self.gh.requests("PATCH", path)]
        self.assertEqual(patches, [{"state": "closed", "state_reason": "completed"}])

    def test_a_malformed_patch_witness_is_never_emitted(self):
        # The close PATCH reply carries a closure
        # stamp with no timezone: the broker refuses
        # that shape on replay, so the hand emits
        # no witness pair for the caller to persist
        # — a witness recovery would reject on
        # every retry is never written down.
        box = {"closed": False}
        path = "/repos/tiny-terminal/brain/issues/41"

        def view(state, title, updated_at, closed_at):
            return {"number": 41, "state": state, "title": title,
                    "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                    "created_at": "2026-12-16T11:59:00Z", "updated_at": updated_at,
                    "closed_at": closed_at, "html_url": "u41", "body": "b"}

        self.standing(40)
        self.gh.route("GET", path, view("open", "the duplicate", "2026-12-16T12:00:00Z", None))
        self.gh.route("GET", path, view("closed", "repurposed by an operator",
                                        "2026-12-16T12:01:00Z", "2026-12-16T12:01:00Z"),
                      when=lambda seen: box["closed"])

        def close_lands(seen):
            if seen.json().get("state") != "closed":
                return False
            box["closed"] = True
            return True

        self.gh.route("PATCH", path, view("closed", "repurposed by an operator",
                                          "2026-12-16T12:01:00Z", "2026-12-16T12:01:00"),
                      when=close_lands)
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41,
                                   "survivor": 40, "close_not_before": "2026-12-16T12:00:00Z", "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "expect_title_prefix": "the ", "expect_creator": "tiny-terminal", "comment": "duplicate of #40"})
        self.assertEqual((out["reopen_failed"], out["undo_unconfirmed"]), (True, True))
        self.assertNotIn("witness_title", out)
        self.assertNotIn("witness_closed_at", out)
        # The confirmed dispatch row's raw detail
        # stores neither witness field either: the
        # reader filters invalid witnesses, so only
        # the raw row proves the writer dropped it.
        dispatched = [json.loads(r["detail"]) for r in ledger()
                      if r["verb"] == "close-issue-dispatched"
                      and json.loads(r["detail"]).get("outcome") == "confirmed"]
        self.assertTrue(dispatched)
        for detail in dispatched:
            self.assertNotIn("witness_title", detail)
            self.assertNotIn("witness_closed_at", detail)

    def _witness_recovery_setup(self, survivor_state="open"):
        # A real close through the verb whose PATCH
        # reply itself carries the repurposed title:
        # the verb records that witness on its
        # confirmed dispatch row, tries to restore
        # the issue, and the restore reopen fails —
        # so the repurposed closure stands for
        # recovery to attribute from the hand's own
        # record. The target then reads closed
        # under the witness title and stamp.
        box = self.tracked(41, title="the standing ask")
        self.standing(40)
        path = "/repos/tiny-terminal/brain/issues/41"

        def view(state, title, updated_at, closed_at):
            return {"number": 41, "state": state, "title": title,
                    "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                    "created_at": "2026-12-16T11:59:00Z", "updated_at": updated_at,
                    "closed_at": closed_at, "html_url": "u41", "body": "b"}

        def close_lands_retitled(seen):
            if seen.json().get("state") != "closed":
                return False
            box.update(state="closed", updated_at="2026-12-16T12:01:00Z",
                       closed_at="2026-12-16T12:01:00Z")
            return True

        self.gh.route("PATCH", path,
                      view("closed", "repurposed by an operator",
                           "2026-12-16T12:01:00Z", "2026-12-16T12:01:00Z"),
                      when=close_lands_retitled)
        self.gh.route("GET", path,
                      view("closed", "repurposed by an operator",
                           "2026-12-16T12:01:00Z", "2026-12-16T12:01:00Z"),
                      when=lambda seen: box["state"] == "closed")
        # The restore re-verifies its witness
        # against the event history at the write:
        # the standing closure is the last change.
        self.gh.route("GET", f"{path}/events",
                      [{"event": "closed", "created_at": "2026-12-16T12:01:00Z",
                        "actor": {"login": "tiny-terminal"}}],
                      when=lambda seen: box["state"] == "closed")
        restores = {"n": 0}

        def restore_fails(seen):
            if seen.json().get("state") != "open":
                return False
            restores["n"] += 1
            return restores["n"] == 1

        self.gh.route("PATCH", path,
                      view("closed", "repurposed by an operator",
                           "2026-12-16T12:01:00Z", "2026-12-16T12:01:00Z"),
                      when=restore_fails)
        stamp = datetime.fromisoformat("2026-12-16T12:00:30+00:00").timestamp()
        with mock.patch.dict(os.environ, {"TEENY_NOW": str(stamp)}):
            closed = actions.close_issue(
                {"repo": "tiny-terminal/brain", "number": 41, "survivor": 40,
                 "expect_title_prefix": "the standing ask",
                 "expect_creator": "tiny-terminal",
                 "recovery_owner": "outage-asks",
                 "recovery_nonce": "0123456789abcdef0123456789abcdef",
                 "close_not_before": "2026-12-16T12:00:00Z"})
        self.assertEqual((closed["reopen_failed"], closed["undo_unconfirmed"]), (True, True))
        self.assertEqual((closed["witness_title"], closed["witness_closed_at"]),
                         ("repurposed by an operator", "2026-12-16T12:01:00Z"))
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41",
                      {"number": 41, "state": "closed", "title": "repurposed by an operator",
                       "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                       "created_at": "2026-12-16T11:59:00Z",
                       "closed_at": "2026-12-16T12:01:00Z",
                       "closed_by": {"login": "tiny-terminal"},
                       "html_url": "u41", "body": "b"})
        self.standing(40, state=survivor_state)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41/events",
                      [{"event": "closed", "created_at": "2026-12-16T12:01:00Z",
                        "actor": {"login": "tiny-terminal"}}])
        self.gh.route("PATCH", "/repos/tiny-terminal/brain/issues/41",
                      {"number": 41, "state": "open", "title": "repurposed by an operator",
                       "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                       "created_at": "2026-12-16T11:59:00Z",
                       "updated_at": "2026-12-16T12:02:00Z", "closed_at": None,
                       "html_url": "u41", "body": "b"},
                      when=lambda seen: seen.json().get("state") == "open")
        return box

    def test_recovery_reopens_a_retitled_target_the_witness_names(self):
        # The survivor still stands, but the closed
        # target no longer reads as the selected ask:
        # the PATCH witness (title + stamp), the
        # closer, the window, and the intent rows
        # attribute the closure to this pair's close,
        # so recovery reopens the repurposed issue
        # instead of leaving it closed unconfirmed.
        self._witness_recovery_setup()
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41, "survivor": 40,
                                   "reopen_owed": True, "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef",
                                   "expect_title_prefix": "the standing ask",
                                   "expect_creator": "tiny-terminal",
                                   "witness_title": "repurposed by an operator",
                                   "witness_closed_at": "2026-12-16T12:01:00Z",
                                   "close_not_before": "2026-12-16T12:00:00Z"})
        self.assertEqual((out["reopened"], out["classification_changed"]), (True, True))
        patches = [r.json() for r in self.gh.requests("PATCH", "/repos/tiny-terminal/brain/issues/41")]
        # The setup's failed restore reopen rides
        # between the close and recovery's reopen.
        self.assertEqual(patches, [{"state": "closed", "state_reason": "completed"},
                                   {"state": "open"},
                                   {"state": "open"}])

    def test_a_witness_stamp_mismatch_hands_off(self):
        # The caller's witness names a different
        # closure stamp than the witness the hand
        # recorded at the writer: the two title
        # evidences disagree, so neither settles
        # the target — the pair hands off to an
        # operator instead of reopening on either
        # word or retiring over the disagreement.
        self._witness_recovery_setup(survivor_state="closed")
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41, "survivor": 40,
                                   "reopen_owed": True, "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef",
                                   "expect_title_prefix": "the standing ask",
                                   "expect_creator": "tiny-terminal",
                                   "witness_title": "repurposed by an operator",
                                   "witness_closed_at": "2026-12-16T12:05:00Z",
                                   "close_not_before": "2026-12-16T12:00:00Z"})
        self.assertEqual((out["operator_handoff"], out["undo_unconfirmed"]), (True, True))
        self.assertNotIn("recovery_terminal", out)
        self.assertNotIn("reopened", out)
        patches = [r.json() for r in self.gh.requests("PATCH", "/repos/tiny-terminal/brain/issues/41")]
        self.assertEqual(patches, [{"state": "closed", "state_reason": "completed"},
                                   {"state": "open"}])

    def test_an_open_witness_titled_target_hands_off(self):
        # The repurposed issue stands open again
        # under the witness title: not the selected
        # ask restored, and not a terminal loss —
        # the pair hands off to an operator.
        self._witness_recovery_setup(survivor_state="closed")
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41",
                      {"number": 41, "state": "open", "title": "repurposed by an operator",
                       "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                       "created_at": "2026-12-16T11:59:00Z",
                       "updated_at": "2026-12-16T12:02:00Z", "closed_at": None,
                       "html_url": "u41", "body": "b"})
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41, "survivor": 40,
                                   "reopen_owed": True, "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef",
                                   "expect_title_prefix": "the standing ask",
                                   "expect_creator": "tiny-terminal",
                                   "witness_title": "repurposed by an operator",
                                   "witness_closed_at": "2026-12-16T12:01:00Z",
                                   "close_not_before": "2026-12-16T12:00:00Z"})
        self.assertEqual((out["operator_handoff"], out["undo_unconfirmed"]), (True, True))
        self.assertNotIn("recovery_terminal", out)
        patches = [r.json() for r in self.gh.requests("PATCH", "/repos/tiny-terminal/brain/issues/41")]
        self.assertEqual(patches, [{"state": "closed", "state_reason": "completed"},
                                   {"state": "open"}])

    def test_a_title_only_caller_witness_does_not_block_the_recorded_witness(self):
        # A title presented without its stamp is no
        # witness at all — but recovery no longer
        # rests on the caller's presentation: the
        # witness the hand recorded on its dispatch
        # row names this closure exactly, beside
        # the closer, window, intent and nonce
        # checks, so the repurposed issue reopens
        # on the hand's own record.
        self._witness_recovery_setup(survivor_state="closed")
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41, "survivor": 40,
                                   "reopen_owed": True, "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef",
                                   "expect_title_prefix": "the standing ask",
                                   "expect_creator": "tiny-terminal",
                                   "witness_title": "repurposed by an operator",
                                   "close_not_before": "2026-12-16T12:00:00Z"})
        self.assertEqual((out["reopened"], out["classification_changed"]), (True, True))
        patches = [r.json() for r in self.gh.requests("PATCH", "/repos/tiny-terminal/brain/issues/41")]
        self.assertEqual(patches, [{"state": "closed", "state_reason": "completed"},
                                   {"state": "open"},
                                   {"state": "open"}])

    def test_a_witness_target_restored_to_the_ask_title_is_not_reopened(self):
        # Attribution read the repurposed closure the
        # witness names, and the undo's authorizing
        # read still shows it — but by the binding
        # read an operator restored the ask's title:
        # the witness no longer names this closure,
        # so the binding read refuses before any
        # reopen is sent, nothing reopens beside
        # the standing survivor, no compensating
        # close follows, and the undo stays
        # unconfirmed. The restored title appears
        # only at the binding read (the third read
        # of the target), so this test fails if the
        # binding read's title check is removed.
        self._witness_recovery_setup()
        from teeny_hands.gh.client import GitHubApi
        real_issue = GitHubApi.issue
        reads = {"n": 0}

        def restored(api, owner, name, number):
            got = real_issue(api, owner, name, number)
            if number == 41:
                reads["n"] += 1
                if reads["n"] >= 3:
                    return {**got, "title": "the standing ask"}
            return got

        with mock.patch.object(GitHubApi, "issue", restored):
            out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41, "survivor": 40,
                                       "reopen_owed": True, "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef",
                                       "expect_title_prefix": "the standing ask",
                                       "expect_creator": "tiny-terminal",
                                       "witness_title": "repurposed by an operator",
                                       "witness_closed_at": "2026-12-16T12:01:00Z",
                                       "close_not_before": "2026-12-16T12:00:00Z"})
        self.assertTrue(out.get("undo_unconfirmed"))
        self.assertNotIn("reopened", out)
        patches = [r.json() for r in self.gh.requests("PATCH", "/repos/tiny-terminal/brain/issues/41")]
        self.assertEqual(patches, [{"state": "closed", "state_reason": "completed"},
                                   {"state": "open"}])

    def test_a_witness_reopen_under_the_witness_title_is_not_closed_back(self):
        # The witness undo reopens the repurposed
        # issue and it stands open under the witness
        # title — the outcome the witness authorized,
        # never evidence the reopen was invalid: no
        # compensating close follows, and the pair
        # hands off to an operator.
        self._witness_recovery_setup()
        path = "/repos/tiny-terminal/brain/issues/41"
        box = {"reopened": False}

        def open_lands(seen):
            if seen.json().get("state") != "open":
                return False
            box["reopened"] = True
            return True

        self.gh.route("PATCH", path,
                      {"number": 41, "state": "open", "title": "repurposed by an operator",
                       "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                       "created_at": "2026-12-16T11:59:00Z",
                       "updated_at": "2026-12-16T12:02:00Z", "closed_at": None,
                       "html_url": "u41", "body": "b"},
                      when=open_lands)
        self.gh.route("GET", path,
                      {"number": 41, "state": "open", "title": "repurposed by an operator",
                       "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                       "created_at": "2026-12-16T11:59:00Z",
                       "updated_at": "2026-12-16T12:02:00Z", "closed_at": None,
                       "html_url": "u41", "body": "b"},
                      when=lambda seen: box["reopened"])
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41, "survivor": 40,
                                   "reopen_owed": True, "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef",
                                   "expect_title_prefix": "the standing ask",
                                   "expect_creator": "tiny-terminal",
                                   "witness_title": "repurposed by an operator",
                                   "witness_closed_at": "2026-12-16T12:01:00Z",
                                   "close_not_before": "2026-12-16T12:00:00Z"})
        self.assertEqual((out["reopened"], out["operator_handoff"]), (True, True))
        self.assertEqual(out["target_state"], "open")
        patches = [r.json() for r in self.gh.requests("PATCH", path)]
        self.assertEqual(patches, [{"state": "closed", "state_reason": "completed"},
                                   {"state": "open"},
                                   {"state": "open"}])

    def test_a_caller_witness_cannot_extend_recovery_past_a_valid_close(self):
        # A valid in-family close whose issue an
        # operator later retitles while it remains
        # closed: the hand recorded the PATCH
        # reply's own ask title as its witness, so
        # a caller witness naming the later title
        # disagrees with that record and extends
        # nothing — the pair hands off, and the
        # valid close is never reopened on
        # caller-supplied title evidence.
        self.tracked(41, title="the standing ask")
        self.standing(40)
        stamp = datetime.fromisoformat("2026-12-16T12:00:30+00:00").timestamp()
        with mock.patch.dict(os.environ, {"TEENY_NOW": str(stamp)}):
            closed = actions.close_issue(
                {"repo": "tiny-terminal/brain", "number": 41, "survivor": 40,
                 "expect_title_prefix": "the standing ask",
                 "expect_creator": "tiny-terminal",
                 "recovery_owner": "outage-asks",
                 "recovery_nonce": "0123456789abcdef0123456789abcdef",
                 "close_not_before": "2026-12-16T12:00:00Z"})
        self.assertEqual(closed["closed_issue"], "tiny-terminal/brain")
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41",
                      {"number": 41, "state": "closed", "title": "repurposed by an operator",
                       "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                       "created_at": "2026-12-16T11:59:00Z",
                       "closed_at": "2026-12-16T12:01:00Z",
                       "closed_by": {"login": "tiny-terminal"},
                       "html_url": "u41", "body": "b"})
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41, "survivor": 40,
                                   "reopen_owed": True, "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef",
                                   "expect_title_prefix": "the standing ask",
                                   "expect_creator": "tiny-terminal",
                                   "witness_title": "repurposed by an operator",
                                   "witness_closed_at": "2026-12-16T12:01:00Z",
                                   "close_not_before": "2026-12-16T12:00:00Z"})
        self.assertEqual((out["operator_handoff"], out["undo_unconfirmed"]), (True, True))
        self.assertNotIn("reopened", out)
        patches = [r.json() for r in self.gh.requests("PATCH", "/repos/tiny-terminal/brain/issues/41")]
        self.assertEqual(patches, [{"state": "closed", "state_reason": "completed"}])

    def test_a_verified_operator_close_settles_the_handoff(self):
        # After the witness closure was reopened,
        # an operator closed the repurposed issue
        # again: the event history proves the
        # sequence (witness close, reopen, foreign
        # close), so the handoff settles on the
        # operator's decision instead of retrying
        # an unconfirmed refusal forever.
        self._witness_recovery_setup()
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41",
                      {"number": 41, "state": "closed", "title": "repurposed by an operator",
                       "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                       "created_at": "2026-12-16T11:59:00Z",
                       "closed_at": "2026-12-16T12:05:00Z",
                       "closed_by": {"login": "an-operator"},
                       "html_url": "u41", "body": "b"})
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41/events",
                      [{"event": "closed", "created_at": "2026-12-16T12:01:00Z",
                        "actor": {"login": "tiny-terminal"}},
                       {"event": "reopened", "created_at": "2026-12-16T12:03:00Z",
                        "actor": {"login": "tiny-terminal"}},
                       {"event": "closed", "created_at": "2026-12-16T12:05:00Z",
                        "actor": {"login": "an-operator"}}])
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41, "survivor": 40,
                                   "reopen_owed": True, "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef",
                                   "expect_title_prefix": "the standing ask",
                                   "expect_creator": "tiny-terminal",
                                   "witness_title": "repurposed by an operator",
                                   "witness_closed_at": "2026-12-16T12:01:00Z",
                                   "close_not_before": "2026-12-16T12:00:00Z"})
        self.assertEqual((out["already_closed"], out["operator_handoff_settled"]), (True, True))
        self.assertNotIn("reopened", out)
        patches = [r.json() for r in self.gh.requests("PATCH", "/repos/tiny-terminal/brain/issues/41")]
        self.assertEqual(patches, [{"state": "closed", "state_reason": "completed"},
                                   {"state": "open"}])

    def test_an_operator_reopen_left_open_settles_the_handoff(self):
        # After the witness closure, an operator
        # reopened the repurposed issue and left it
        # open under the witness title: the event
        # history proves the sequence (witness
        # close, foreign reopen, no close after),
        # so the handoff settles on the operator's
        # decision instead of deadlocking the lane.
        self._witness_recovery_setup()
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41",
                      {"number": 41, "state": "open", "title": "repurposed by an operator",
                       "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                       "created_at": "2026-12-16T11:59:00Z",
                       "updated_at": "2026-12-16T12:03:00Z", "closed_at": None,
                       "html_url": "u41", "body": "b"})
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41/events",
                      [{"event": "closed", "created_at": "2026-12-16T12:01:00Z",
                        "actor": {"login": "tiny-terminal"}},
                       {"event": "reopened", "created_at": "2026-12-16T12:03:00Z",
                        "actor": {"login": "an-operator"}}])
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41, "survivor": 40,
                                   "reopen_owed": True, "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef",
                                   "expect_title_prefix": "the standing ask",
                                   "expect_creator": "tiny-terminal",
                                   "witness_title": "repurposed by an operator",
                                   "witness_closed_at": "2026-12-16T12:01:00Z",
                                   "close_not_before": "2026-12-16T12:00:00Z"})
        self.assertEqual((out["operator_handoff_settled"], out["left_open"],
                          out["target_state"]), (True, True, "open"))
        self.assertNotIn("operator_handoff", out)
        patches = [r.json() for r in self.gh.requests("PATCH", "/repos/tiny-terminal/brain/issues/41")]
        self.assertEqual(patches, [{"state": "closed", "state_reason": "completed"},
                                   {"state": "open"}])

    def test_this_hands_own_reopen_is_no_left_open_acknowledgment(self):
        # The last reopen is this hand's own: its
        # open state is still its own to answer
        # for, so the pair keeps handing off.
        self._witness_recovery_setup()
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41",
                      {"number": 41, "state": "open", "title": "repurposed by an operator",
                       "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                       "created_at": "2026-12-16T11:59:00Z",
                       "updated_at": "2026-12-16T12:03:00Z", "closed_at": None,
                       "html_url": "u41", "body": "b"})
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41/events",
                      [{"event": "closed", "created_at": "2026-12-16T12:01:00Z",
                        "actor": {"login": "tiny-terminal"}},
                       {"event": "reopened", "created_at": "2026-12-16T12:03:00Z",
                        "actor": {"login": "tiny-terminal"}}])
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41, "survivor": 40,
                                   "reopen_owed": True, "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef",
                                   "expect_title_prefix": "the standing ask",
                                   "expect_creator": "tiny-terminal",
                                   "witness_title": "repurposed by an operator",
                                   "witness_closed_at": "2026-12-16T12:01:00Z",
                                   "close_not_before": "2026-12-16T12:00:00Z"})
        self.assertEqual(out["operator_handoff"], True)
        self.assertNotIn("left_open", out)

    def _left_open_call(self, **over):
        body = {"repo": "tiny-terminal/brain", "number": 41, "survivor": 40,
                "reopen_owed": True, "recovery_owner": "outage-asks",
                "recovery_nonce": "0123456789abcdef0123456789abcdef",
                "expect_title_prefix": "the standing ask",
                "expect_creator": "tiny-terminal",
                "close_not_before": "2026-12-16T12:00:00Z"}
        body.update(over)
        return actions.close_issue(body)

    def _left_open_routes(self, closed_at="2026-12-16T12:01:00Z"):
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41",
                      {"number": 41, "state": "open", "title": "repurposed by an operator",
                       "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                       "created_at": "2026-12-16T11:59:00Z",
                       "updated_at": "2026-12-16T12:03:00Z", "closed_at": None,
                       "html_url": "u41", "body": "b"})
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41/events",
                      [{"event": "closed", "created_at": closed_at,
                        "actor": {"login": "tiny-terminal"}},
                       {"event": "reopened", "created_at": "2026-12-16T12:03:00Z",
                        "actor": {"login": "an-operator"}}])

    def test_a_left_open_handoff_settles_when_the_close_response_was_lost(self):
        # The original close response never reached
        # the caller, so the recovery carries no
        # caller witness. The event history names
        # the closure and this hand's own recorded
        # witness matches it, so the left-open
        # handoff still settles instead of
        # deadlocking on the lost response.
        self._witness_recovery_setup()
        self._left_open_routes()
        out = self._left_open_call()
        self.assertEqual((out["operator_handoff_settled"], out["left_open"],
                          out["target_state"]), (True, True, "open"))

    def test_a_left_open_event_one_second_from_the_witness_still_settles(self):
        # The event history stamps the closure one
        # second after the PATCH reply's own
        # `closed_at` witness: an event's
        # `created_at` and the issue's `closed_at`
        # are two readings of one closure, so the
        # event probe matches within that second
        # while a `closed_at` comparison stays
        # exact. A newer undispatched intent from
        # this checkpoint stands in front, so the
        # witness is selected through the fallback
        # the exact comparison governs.
        self._witness_recovery_setup()
        stamp = datetime.fromisoformat("2026-12-16T12:02:00+00:00").timestamp()
        with mock.patch.dict(os.environ, {"TEENY_NOW": str(stamp)}):
            blocker = actions._record_close_intent(
                "tiny-terminal/brain", 41, 40, owner="outage-asks",
                nonce="0123456789abcdef0123456789abcdef")
            self.assertTrue(actions._record_close_sending(
                "tiny-terminal/brain", 41, 40, blocker))
        self._left_open_routes(closed_at="2026-12-16T12:01:01Z")
        out = self._left_open_call()
        self.assertEqual((out["operator_handoff_settled"], out["left_open"],
                          out["target_state"]), (True, True, "open"))

    def test_a_left_open_history_without_a_recorded_witness_settles_nothing(self):
        # The history's closure matches no witness
        # this hand recorded (its stamp is not the
        # recorded closure's): recovery from
        # history accepts only the hand's own
        # recorded witness, so the pair keeps
        # handing off.
        self._witness_recovery_setup()
        self._left_open_routes(closed_at="2026-12-16T12:04:00Z")
        out = self._left_open_call()
        self.assertNotIn("left_open", out)
        self.assertNotIn("operator_handoff_settled", out)

    def test_a_retitle_after_the_history_read_does_not_settle_left_open(self):
        # The history ends in a foreign reopen, but
        # by the time it was read the operator had
        # retitled the issue again: it stands open
        # under a third title this hand never
        # recorded, so the left-open settlement
        # must not land.
        self._witness_recovery_setup()
        self._left_open_routes()
        seen_events = {"hit": False}

        def mark_events(seen):
            seen_events["hit"] = True
            return False

        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41/events",
                      [], when=mark_events)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41",
                      {"number": 41, "state": "open", "title": "a third title entirely",
                       "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                       "created_at": "2026-12-16T11:59:00Z",
                       "updated_at": "2026-12-16T12:04:00Z", "closed_at": None,
                       "html_url": "u41", "body": "b"},
                      when=lambda seen: seen_events["hit"])
        out = self._left_open_call(witness_title="repurposed by an operator",
                                   witness_closed_at="2026-12-16T12:01:00Z")
        self.assertNotIn("left_open", out)
        self.assertEqual(out["operator_handoff"], True)

    def test_a_left_open_settlement_invalidates_the_ordinary_listing(self):
        # The settled target stands open again: a
        # listing cached while it stood closed
        # would omit it for the cache TTL, so the
        # settlement forgets the ordinary listing
        # like every other confirmed state change.
        self._witness_recovery_setup()
        self._left_open_routes()
        with mock.patch.object(actions.cache, "forget",
                               wraps=actions.cache.forget) as forget:
            out = self._left_open_call(witness_title="repurposed by an operator",
                                       witness_closed_at="2026-12-16T12:01:00Z")
        self.assertEqual(out["left_open"], True)
        forget.assert_called_with("issues", "tiny-terminal/brain")

    def test_left_open_recovery_selects_this_checkpoints_witness_not_the_first_in_history(self):
        # The pair was closed and reopened in two
        # incidents: title A at 12:01, title B at
        # 12:11. Recovery is for the second close,
        # the caller holds no copy of B's witness,
        # and the operator left the target open
        # under B. The recorded witness must be
        # selected by this checkpoint's identity
        # (owner and nonce), not by the first
        # closure the history scan meets.
        self.standing(40)

        def record_close(stamp, nonce, witness_title, witness_at):
            with mock.patch.dict(os.environ, {"TEENY_NOW": str(stamp)}):
                intent_at = actions._record_close_intent(
                    "tiny-terminal/brain", 41, 40, "outage-asks", nonce,
                    title_prefix="the standing ask")
                self.assertTrue(actions._record_close_sending(
                    "tiny-terminal/brain", 41, 40, intent_at))
                self.assertTrue(actions._record_close_dispatched(
                    "tiny-terminal/brain", 41, 40, intent_at, "confirmed",
                    witness={"witness_title": witness_title,
                             "witness_closed_at": witness_at}))

        record_close(datetime.fromisoformat("2026-12-16T12:00:30+00:00").timestamp(),
                     "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
                     "repurposed by an operator", "2026-12-16T12:01:00Z")
        record_close(datetime.fromisoformat("2026-12-16T12:10:30+00:00").timestamp(),
                     "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
                     "repurposed again", "2026-12-16T12:11:00Z")
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41",
                      {"number": 41, "state": "open", "title": "repurposed again",
                       "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                       "created_at": "2026-12-16T11:59:00Z",
                       "updated_at": "2026-12-16T12:13:00Z", "closed_at": None,
                       "html_url": "u41", "body": "b"})
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41/events",
                      [{"event": "closed", "created_at": "2026-12-16T12:01:00Z",
                        "actor": {"login": "tiny-terminal"}},
                       {"event": "reopened", "created_at": "2026-12-16T12:03:00Z",
                        "actor": {"login": "an-operator"}},
                       {"event": "closed", "created_at": "2026-12-16T12:11:00Z",
                        "actor": {"login": "tiny-terminal"}},
                       {"event": "reopened", "created_at": "2026-12-16T12:13:00Z",
                        "actor": {"login": "an-operator"}}])
        out = self._left_open_call(
            recovery_nonce="bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
            close_not_before="2026-12-16T12:10:00Z")
        self.assertEqual((out["operator_handoff_settled"], out["left_open"],
                          out["target_state"]), (True, True, "open"))
        self.assertEqual(self.gh.requests("PATCH"), [])

    def test_a_failed_final_read_keeps_left_open_recovery_pending(self):
        # The history proves the left-open sequence,
        # but the final target GET fails, with the
        # survivor gone: an inconclusive
        # verification keeps recovery pending and
        # nonterminal, never a terminal
        # target_retitled retirement.
        self._witness_recovery_setup(survivor_state="closed")
        self._left_open_routes()
        seen_events = {"hit": False}

        def mark_events(seen):
            seen_events["hit"] = True
            return False

        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41/events",
                      [], when=mark_events)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41",
                      {"message": "boom"}, status=500,
                      when=lambda seen: seen_events["hit"])
        out = self._left_open_call()
        self.assertEqual(out["undo_unconfirmed"], True)
        self.assertNotIn("recovery_terminal", out)
        self.assertNotIn("left_open", out)

    def test_an_unreadable_ledger_keeps_left_open_recovery_pending(self):
        # The witness probe cannot read the
        # ledger: that proves no absence of a
        # witness, so recovery stays pending
        # (never the terminal retitled answer),
        # and the pending state names no final
        # state it never observed.
        self._witness_recovery_setup()
        self._left_open_routes()
        unreadable = ("unreadable", None, None, None, None, None, None)
        with mock.patch.object(actions, "_close_intent_at", return_value=unreadable):
            out = self._left_open_call(witness_title="repurposed by an operator",
                                       witness_closed_at="2026-12-16T12:01:00Z")
        self.assertEqual(out["undo_unconfirmed"], True)
        self.assertEqual(out["target_state"], "unknown")
        self.assertNotIn("recovery_terminal", out)
        self.assertNotIn("left_open", out)

    def test_a_final_read_finding_the_target_closed_names_it_closed(self):
        # The history proves the left-open
        # sequence, but the final target GET
        # finds the issue closed again: the
        # pending answer names the state it
        # actually observed, never a hardcoded
        # open.
        self._witness_recovery_setup(survivor_state="closed")
        self._left_open_routes()
        seen_events = {"hit": False}

        def mark_events(seen):
            seen_events["hit"] = True
            return False

        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41/events",
                      [], when=mark_events)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41",
                      {"number": 41, "state": "closed", "title": "repurposed by an operator",
                       "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                       "created_at": "2026-12-16T11:59:00Z",
                       "closed_at": "2026-12-16T12:05:00Z",
                       "html_url": "u41", "body": "b"},
                      when=lambda seen: seen_events["hit"])
        out = self._left_open_call()
        self.assertEqual(out["undo_unconfirmed"], True)
        self.assertEqual(out["target_state"], "closed")
        self.assertNotIn("left_open", out)

    def test_a_newer_undispatched_intent_does_not_mask_this_checkpoints_witness(self):
        # A later checkpoint recorded its own
        # close intent (sending row, no dispatch)
        # inside this probe's window. The probe
        # must skip that foreign intent and find
        # this checkpoint's recorded witness, so
        # the left-open handoff still settles.
        self._witness_recovery_setup()
        stamp = datetime.fromisoformat("2026-12-16T12:04:00+00:00").timestamp()
        with mock.patch.dict(os.environ, {"TEENY_NOW": str(stamp)}):
            foreign = actions._record_close_intent(
                "tiny-terminal/brain", 41, 40, "outage-asks",
                "cccccccccccccccccccccccccccccccc",
                title_prefix="the standing ask")
            self.assertTrue(actions._record_close_sending(
                "tiny-terminal/brain", 41, 40, foreign))
        self._left_open_routes()
        out = self._left_open_call(witness_title="repurposed by an operator",
                                   witness_closed_at="2026-12-16T12:01:00Z")
        self.assertEqual((out["operator_handoff_settled"], out["left_open"],
                          out["target_state"]), (True, True, "open"))

    def test_a_witness_reopen_under_the_ask_title_stays_unconfirmed(self):
        # The witness undo's reopen PATCH answers
        # under the ask's own title — restored
        # between the binding read and the PATCH —
        # so nothing that confirmed the reopen
        # carries the witness title. The reopen
        # stands, but the undo answers unconfirmed
        # with the classification change named,
        # never the ordinary success that would
        # clear the pair and adopt the target
        # beside its survivor.
        self._witness_recovery_setup()
        path = "/repos/tiny-terminal/brain/issues/41"
        box = {"reopened": False}

        def open_lands(seen):
            if seen.json().get("state") != "open":
                return False
            box["reopened"] = True
            return True

        self.gh.route("PATCH", path,
                      {"number": 41, "state": "open", "title": "the standing ask",
                       "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                       "created_at": "2026-12-16T11:59:00Z",
                       "updated_at": "2026-12-16T12:02:00Z", "closed_at": None,
                       "html_url": "u41", "body": "b"},
                      when=open_lands)
        self.gh.route("GET", path,
                      {"number": 41, "state": "open", "title": "the standing ask",
                       "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                       "created_at": "2026-12-16T11:59:00Z",
                       "updated_at": "2026-12-16T12:02:00Z", "closed_at": None,
                       "html_url": "u41", "body": "b"},
                      when=lambda seen: box["reopened"])
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41, "survivor": 40,
                                   "reopen_owed": True, "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef",
                                   "expect_title_prefix": "the standing ask",
                                   "expect_creator": "tiny-terminal",
                                   "witness_title": "repurposed by an operator",
                                   "witness_closed_at": "2026-12-16T12:01:00Z",
                                   "close_not_before": "2026-12-16T12:00:00Z"})
        self.assertEqual((out["reopened"], out["undo_unconfirmed"],
                          out["classification_changed"]), (True, True, True))
        patches = [r.json() for r in self.gh.requests("PATCH", path)]
        self.assertEqual(patches, [{"state": "closed", "state_reason": "completed"},
                                   {"state": "open"},
                                   {"state": "open"}])

    def test_a_reopen_witness_hands_off_instead_of_retiring(self):
        # An earlier undo reopened the repurposed
        # issue and its compensating close is still
        # owed: the target stands open under the
        # reopen PATCH's witness title and stamp.
        # Recovery hands that open state to an
        # operator instead of retiring the pair
        # terminally over it.
        self._witness_recovery_setup(survivor_state="closed")
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41",
                      {"number": 41, "state": "open", "title": "repurposed by an operator",
                       "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                       "created_at": "2026-12-16T11:59:00Z",
                       "updated_at": "2026-12-16T12:02:00Z", "closed_at": None,
                       "html_url": "u41", "body": "b"})
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41, "survivor": 40,
                                   "reopen_owed": True, "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef",
                                   "expect_title_prefix": "the standing ask",
                                   "expect_creator": "tiny-terminal",
                                   "reopen_witness_title": "repurposed by an operator",
                                   "reopen_witness_updated_at": "2026-12-16T12:02:00Z",
                                   "close_not_before": "2026-12-16T12:00:00Z"})
        self.assertEqual((out["operator_handoff"], out["undo_unconfirmed"]), (True, True))
        self.assertNotIn("recovery_terminal", out)

    def test_a_reopen_witness_expires_when_the_update_stamp_moves(self):
        # Same title, survivor closed, but the
        # target's updated_at moved past the
        # witness stamp: the witness no longer
        # names this open state, so the pair
        # retires as retitled instead of handing
        # off on a stale witness.
        self._witness_recovery_setup(survivor_state="closed")
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41",
                      {"number": 41, "state": "open", "title": "repurposed by an operator",
                       "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                       "created_at": "2026-12-16T11:59:00Z",
                       "updated_at": "2026-12-16T12:03:00Z", "closed_at": None,
                       "html_url": "u41", "body": "b"})
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41, "survivor": 40,
                                   "reopen_owed": True, "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef",
                                   "expect_title_prefix": "the standing ask",
                                   "expect_creator": "tiny-terminal",
                                   "reopen_witness_title": "repurposed by an operator",
                                   "reopen_witness_updated_at": "2026-12-16T12:02:00Z",
                                   "close_not_before": "2026-12-16T12:00:00Z"})
        self.assertEqual((out["recovery_terminal"], out["terminal_reason"]),
                         (True, "target_retitled"))
        self.assertNotIn("operator_handoff", out)

    def test_recovery_under_another_family_hands_off(self):
        # The intent row recorded the family that
        # authorized the close; a recovery naming
        # another granted family must not
        # reclassify the genuine PATCH title out
        # of family and reopen the valid close.
        self._witness_recovery_setup()
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41, "survivor": 40,
                                   "reopen_owed": True, "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef",
                                   "expect_title_prefix": "another granted family",
                                   "expect_creator": "tiny-terminal",
                                   "witness_title": "repurposed by an operator",
                                   "witness_closed_at": "2026-12-16T12:01:00Z",
                                   "close_not_before": "2026-12-16T12:00:00Z"})
        self.assertEqual((out["operator_handoff"], out["undo_unconfirmed"]), (True, True))
        self.assertEqual(out["target_state"], "closed")
        self.assertNotIn("reopened", out)
        patches = [r.json() for r in self.gh.requests("PATCH", "/repos/tiny-terminal/brain/issues/41")]
        self.assertEqual(patches, [{"state": "closed", "state_reason": "completed"},
                                   {"state": "open"}])

    def test_an_unreadable_ledger_keeps_a_retitled_target_retryable(self):
        # The witness lookup itself fails: the
        # closed retitled target must not retire
        # terminally while the ledger may still
        # name its restoration.
        self._witness_recovery_setup(survivor_state="closed")
        with mock.patch.object(actions, "_close_intent_at",
                               return_value=("unreadable", None, None, None, None, None, None)):
            out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41, "survivor": 40,
                                       "reopen_owed": True, "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef",
                                       "expect_title_prefix": "the standing ask",
                                       "expect_creator": "tiny-terminal",
                                       "close_not_before": "2026-12-16T12:00:00Z"})
        self.assertTrue(out["undo_unconfirmed"])
        self.assertNotIn("recovery_terminal", out)
        self.assertNotIn("reopened", out)

    def test_a_persisted_reopen_witness_hands_off_without_a_caller_copy(self):
        # The broker response carrying the reopen
        # witness was lost: the copy the hand
        # persisted before the compensating close
        # still names the open state, so recovery
        # hands off instead of retiring the pair.
        self._witness_recovery_setup(survivor_state="closed")
        self.assertTrue(actions._record_reopen_witness(
            "tiny-terminal/brain", 41, 40, "repurposed by an operator",
            "2026-12-16T12:02:00Z"))
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41",
                      {"number": 41, "state": "open", "title": "repurposed by an operator",
                       "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                       "created_at": "2026-12-16T11:59:00Z",
                       "updated_at": "2026-12-16T12:02:00Z", "closed_at": None,
                       "html_url": "u41", "body": "b"})
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41, "survivor": 40,
                                   "reopen_owed": True, "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef",
                                   "expect_title_prefix": "the standing ask",
                                   "expect_creator": "tiny-terminal",
                                   "close_not_before": "2026-12-16T12:00:00Z"})
        self.assertEqual((out["operator_handoff"], out["undo_unconfirmed"]), (True, True))
        self.assertEqual(out["target_state"], "open")
        self.assertNotIn("recovery_terminal", out)

    def test_a_caller_witness_hands_off_beside_a_standing_survivor(self):
        # The survivor stands and the repurposed
        # target stands open under a title only
        # the caller's witness names: the pair
        # hands off, as it does when the survivor
        # closed, instead of a generic unconfirmed
        # no retry can settle.
        self.tracked(41, title="the standing ask")
        self.standing(40)
        stamp = datetime.fromisoformat("2026-12-16T12:00:30+00:00").timestamp()
        with mock.patch.dict(os.environ, {"TEENY_NOW": str(stamp)}):
            closed = actions.close_issue(
                {"repo": "tiny-terminal/brain", "number": 41, "survivor": 40,
                 "expect_title_prefix": "the standing ask",
                 "expect_creator": "tiny-terminal",
                 "recovery_owner": "outage-asks",
                 "recovery_nonce": "0123456789abcdef0123456789abcdef",
                 "close_not_before": "2026-12-16T12:00:00Z"})
        self.assertEqual(closed["closed_issue"], "tiny-terminal/brain")
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41",
                      {"number": 41, "state": "open", "title": "repurposed by an operator",
                       "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                       "created_at": "2026-12-16T11:59:00Z",
                       "updated_at": "2026-12-16T12:02:00Z", "closed_at": None,
                       "html_url": "u41", "body": "b"})
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41, "survivor": 40,
                                   "reopen_owed": True, "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef",
                                   "expect_title_prefix": "the standing ask",
                                   "expect_creator": "tiny-terminal",
                                   "witness_title": "repurposed by an operator",
                                   "witness_closed_at": "2026-12-16T12:01:00Z",
                                   "close_not_before": "2026-12-16T12:00:00Z"})
        self.assertEqual((out["operator_handoff"], out["undo_unconfirmed"]), (True, True))
        self.assertEqual(out["target_state"], "open")
        patches = [r.json() for r in self.gh.requests("PATCH", "/repos/tiny-terminal/brain/issues/41")]
        self.assertEqual(patches, [{"state": "closed", "state_reason": "completed"}])

    def test_two_closures_without_a_reopen_do_not_settle_the_handoff(self):
        # The witness close and a later foreign
        # close stand with no reopen between them:
        # the later close alone settles nothing,
        # the pair stays pending, and recovery
        # sends no PATCH.
        self._witness_recovery_setup()
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41",
                      {"number": 41, "state": "closed", "title": "repurposed by an operator",
                       "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                       "created_at": "2026-12-16T11:59:00Z",
                       "closed_at": "2026-12-16T12:05:00Z",
                       "closed_by": {"login": "an-operator"},
                       "html_url": "u41", "body": "b"})
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41/events",
                      [{"event": "closed", "created_at": "2026-12-16T12:01:00Z",
                        "actor": {"login": "tiny-terminal"}},
                       {"event": "closed", "created_at": "2026-12-16T12:05:00Z",
                        "actor": {"login": "an-operator"}}])
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41, "survivor": 40,
                                   "reopen_owed": True, "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef",
                                   "expect_title_prefix": "the standing ask",
                                   "expect_creator": "tiny-terminal",
                                   "witness_title": "repurposed by an operator",
                                   "witness_closed_at": "2026-12-16T12:01:00Z",
                                   "close_not_before": "2026-12-16T12:00:00Z"})
        self.assertNotIn("already_closed", out)
        self.assertTrue(out["undo_unconfirmed"])
        patches = [r.json() for r in self.gh.requests("PATCH", "/repos/tiny-terminal/brain/issues/41")]
        self.assertEqual(patches, [{"state": "closed", "state_reason": "completed"},
                                   {"state": "open"}])

    def test_a_trailing_reopen_does_not_settle_the_handoff(self):
        # Witness close, reopen, operator close —
        # then a trailing reopen: the standing
        # close is not the final event, so the
        # handoff does not settle on it.
        self._witness_recovery_setup()
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41",
                      {"number": 41, "state": "closed", "title": "repurposed by an operator",
                       "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                       "created_at": "2026-12-16T11:59:00Z",
                       "closed_at": "2026-12-16T12:05:00Z",
                       "closed_by": {"login": "an-operator"},
                       "html_url": "u41", "body": "b"})
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41/events",
                      [{"event": "closed", "created_at": "2026-12-16T12:01:00Z",
                        "actor": {"login": "tiny-terminal"}},
                       {"event": "reopened", "created_at": "2026-12-16T12:03:00Z",
                        "actor": {"login": "tiny-terminal"}},
                       {"event": "closed", "created_at": "2026-12-16T12:05:00Z",
                        "actor": {"login": "an-operator"}},
                       {"event": "reopened", "created_at": "2026-12-16T12:06:00Z",
                        "actor": {"login": "an-operator"}}])
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41, "survivor": 40,
                                   "reopen_owed": True, "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef",
                                   "expect_title_prefix": "the standing ask",
                                   "expect_creator": "tiny-terminal",
                                   "witness_title": "repurposed by an operator",
                                   "witness_closed_at": "2026-12-16T12:01:00Z",
                                   "close_not_before": "2026-12-16T12:00:00Z"})
        self.assertNotIn("already_closed", out)
        self.assertTrue(out["undo_unconfirmed"])

    def test_a_retitled_survivor_is_never_reported_standing(self):
        # The survivor stands open but retitled out
        # of the ask family, and a foreign close
        # stands on the target: the refusal names
        # the survivor closed beside the
        # classification change, never standing.
        self._close_intent()
        self.standing(41, state="closed", closed_by="someone-else")
        self.me()
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/40",
                      {"number": 40, "state": "open", "title": "something else entirely",
                       "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                       "created_at": "2026-12-16T11:59:00Z", "closed_at": None,
                       "html_url": "u40", "body": "b"})
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41, "survivor": 40,
                                   "reopen_owed": True, "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef",
                                   "expect_title_prefix": "the standing ask",
                                   "expect_creator": "tiny-terminal",
                                   "close_not_before": "2026-12-16T12:00:00Z"})
        self.assertEqual((out["recovery_terminal"], out["terminal_reason"]),
                         (True, "foreign_close"))
        self.assertTrue(out.get("survivor_closed"))
        self.assertTrue(out.get("classification_changed"))
        self.assertNotIn("survivor_stands", out)

    def test_expiry_during_the_final_target_read_sends_no_patch(self):
        # The final target GET itself finishes after
        # the checkpoint ceiling: the PATCH is still
        # this hand's to initiate, so the expired
        # attempt sends nothing.
        self.tracked(41, title="the standing ask")
        self.standing(40)
        sent = {"done": False}
        real_sending = actions._record_close_sending

        def sending(*args, **kwargs):
            wrote = real_sending(*args, **kwargs)
            sent["done"] = True
            return wrote

        from teeny_hands.gh.client import GitHubApi
        real_issue = GitHubApi.issue

        def slow_issue(api, owner, name, number):
            got = real_issue(api, owner, name, number)
            if sent["done"] and number == 41:
                os.environ["TEENY_NOW"] = str(T0 + 600)
            return got

        self.addCleanup(os.environ.__setitem__, "TEENY_NOW", str(T0))
        with mock.patch.object(actions, "_record_close_sending", side_effect=sending), \
                mock.patch.object(GitHubApi, "issue", slow_issue):
            out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41, "survivor": 40,
                                       "expect_title_prefix": "the standing ask",
                                       "expect_creator": "tiny-terminal",
                                       "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "close_not_before": "2026-09-14T06:50:00Z",
                                       "close_not_after": "2026-09-14T07:05:00Z"})
        self.assertEqual((out["close_not_sent"], out["deadline_passed"]), (True, True))
        self.assertEqual(self.gh.requests("PATCH", "/repos/tiny-terminal/brain/issues/41"), [])

    def test_an_unknown_state_from_the_final_target_read_sends_no_patch(self):
        # The final target GET answers a state that
        # is neither open nor closed: it proves no
        # state at all, so no PATCH is sent and no
        # closure is claimed.
        self.tracked(41, title="the standing ask")
        self.standing(40)
        sent = {"done": False}
        real_sending = actions._record_close_sending

        def sending(*args, **kwargs):
            wrote = real_sending(*args, **kwargs)
            sent["done"] = True
            return wrote

        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41",
                      {"number": 41, "state": "pending", "title": "the standing ask",
                       "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                       "created_at": "2026-12-16T11:59:00Z", "html_url": "u41", "body": "b"},
                      when=lambda seen: sent["done"])
        with mock.patch.object(actions, "_record_close_sending", side_effect=sending):
            out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41, "survivor": 40,
                                       "expect_title_prefix": "the standing ask",
                                       "expect_creator": "tiny-terminal",
                                       "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "close_not_before": "2026-12-16T12:00:00Z"})
        self.assertEqual((out["close_unconfirmed"], out["target_unverified"]), (True, True))
        self.assertEqual(self.gh.requests("PATCH", "/repos/tiny-terminal/brain/issues/41"), [])

    def test_a_confirmed_reopen_with_an_unconfirmed_undo_records_one_reopen(self):
        # The reopen is confirmed but its undo stands
        # unconfirmed (a retitle after the valid
        # reopen): the ledger carries exactly one
        # reopen-issue row for the one reopen sent.
        survivor = {"number": 40, "state": "open", "title": "the standing ask",
                    "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                    "created_at": "2026-12-16T11:59:00Z", "html_url": "u40", "body": "b"}
        box = self.tracked(41)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/40", survivor)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/40",
                      dict(survivor, state="closed"),
                      when=lambda seen: box["state"] == "closed")
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41",
                      {"number": 41, "state": "open", "title": "repurposed by an operator",
                       "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                       "created_at": "2026-12-16T11:59:00Z",
                       "updated_at": "2026-12-16T12:02:00Z", "closed_at": None,
                       "html_url": "u41", "body": "b"},
                      when=lambda seen: box["state"] == "open"
                      and box["updated_at"].endswith("12:02:00Z"))
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41,
                                   "survivor": 40, "close_not_before": "2026-12-16T12:00:00Z", "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "expect_title_prefix": "the ", "expect_creator": "tiny-terminal", "comment": "duplicate of #40"})
        self.assertEqual((out["reopened"], out["undo_unconfirmed"]), (True, True))
        self.assertEqual([r["verb"] for r in ledger()].count("reopen-issue"), 1)

    def test_reopen_owed_leaves_a_standing_close_alone(self):
        # The survivor still stands as the same ask: the
        # earlier close holds and recovery writes nothing.
        self.standing(41, state="closed")
        self.standing(40)
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41, "survivor": 40,
                                   "reopen_owed": True, "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef",
                                   "expect_title_prefix": "the standing ask",
                                   "expect_creator": "tiny-terminal"})
        self.assertEqual((out["closed_issue"], out["already_closed"]), ("tiny-terminal/brain", True))
        self.assertEqual(self.gh.requests("PATCH"), [])

    def test_reopen_owed_rejects_non_boolean_and_unbound_recovery(self):
        # The string "true" must not silently select the
        # ordinary close path, and recovery without the
        # classification it recovers under is refused before
        # any write.
        with self.assertRaises(hand.HandError):
            actions.close_issue({"repo": "tiny-terminal/brain", "number": 41, "survivor": 40, "close_not_before": "2026-12-16T12:00:00Z", "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "expect_title_prefix": "the ", "expect_creator": "tiny-terminal",
                                 "reopen_owed": "true"})
        with self.assertRaises(hand.HandError):
            actions.close_issue({"repo": "tiny-terminal/brain", "number": 41, "survivor": 40,
                                 "reopen_owed": True})
        self.assertEqual(self.gh.seen, [])

    def test_reopen_owed_never_reopens_a_persons_closure(self):
        # Recovery owns the closure this token made, not the
        # issue number: a target a person closed (after
        # reopening the duplicate, say) stays closed even
        # though the survivor no longer stands. The refusal
        # is terminal — a different login's close can never
        # become this token's — so the caller can retire the
        # obligation instead of retrying it forever.
        self.standing(41, state="closed", closed_by="a-person")
        self.standing(40, state="closed")
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41, "survivor": 40,
                                   "reopen_owed": True, "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef",
                                   "expect_title_prefix": "the standing ask",
                                   "expect_creator": "tiny-terminal",
                                   "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "close_not_before": "2026-12-16T12:00:00Z"})
        self.assertEqual((out["reopen_failed"], out["undo_unconfirmed"]), (True, True))
        self.assertEqual((out["recovery_terminal"], out["terminal_reason"]), (True, "foreign_close"))
        self.assertEqual(self.gh.requests("PATCH"), [])

    def test_reopen_owed_never_reopens_the_expected_creators_own_close(self):
        # A different login authored both matching issues and
        # closed the target itself: the classification admits
        # it (expect_creator names that login), but the closer
        # is not the hand's authenticated identity, so recovery
        # must not reopen that person's close.
        self.me()
        for number in (41, 40):
            self.gh.route("GET", f"/repos/tiny-terminal/brain/issues/{number}",
                          {"number": number, "state": "closed", "title": "the standing ask",
                           "user": {"login": "a-person"}, "labels": [], "comments": 0,
                           "created_at": "2026-12-16T11:59:00Z",
                           "closed_at": "2026-12-16T12:01:00Z",
                           "closed_by": {"login": "a-person"},
                           "html_url": f"u{number}", "body": "b"})
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41, "survivor": 40,
                                   "reopen_owed": True, "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef",
                                   "expect_title_prefix": "the standing ask",
                                   "expect_creator": "a-person",
                                   "close_not_before": "2026-12-16T12:00:00Z"})
        self.assertEqual((out["reopen_failed"], out["undo_unconfirmed"]), (True, True))
        self.assertEqual((out["recovery_terminal"], out["terminal_reason"]), (True, "foreign_close"))
        self.assertEqual(self.gh.requests("PATCH"), [])

    def _closed_target(self, closed_at, closed_by="tiny-terminal", title="the standing ask"):
        self.me()
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41",
                      {"number": 41, "state": "closed", "title": title,
                       "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                       "created_at": "2026-12-16T11:59:00Z", "closed_at": closed_at,
                       "closed_by": {"login": closed_by} if closed_by else None,
                       "html_url": "u41", "body": "b"})

    def test_reopen_owed_binds_the_close_to_its_checkpoint_window(self):
        # A later closure by the same account passes author,
        # closer and floor, but it is not the close the
        # checkpoint sent: outside the window it is refused
        # terminally, and inside the window recovery reopens.
        self._closed_target("2026-12-16T13:00:00Z")
        self.standing(40, state="closed")
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41, "survivor": 40,
                                   "reopen_owed": True, "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef",
                                   "expect_title_prefix": "the standing ask",
                                   "expect_creator": "tiny-terminal",
                                   "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "close_not_before": "2026-12-16T12:00:00Z",
                                   "close_not_after": "2026-12-16T12:15:00Z"})
        self.assertEqual((out["recovery_terminal"], out["terminal_reason"]),
                         (True, "close_outside_checkpoint_window"))
        self.assertEqual(self.gh.requests("PATCH"), [])

    def test_reopen_owed_refuses_a_successor_close_inside_the_window(self):
        # The original close recorded its intent at 12:00:30
        # and its answer was lost; the closure standing now
        # is stamped 12:10 — inside the checkpoint window,
        # by the same identity, but minutes after the intent
        # row the original close preceded. That is a
        # successor's closure, not the close recovery owns:
        # refused terminally, never reopened.
        self._close_intent()
        self._closed_target("2026-12-16T12:10:00Z")
        self.standing(40, state="closed")
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41, "survivor": 40,
                                   "reopen_owed": True, "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef",
                                   "expect_title_prefix": "the standing ask",
                                   "expect_creator": "tiny-terminal",
                                   "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "close_not_before": "2026-12-16T12:00:00Z",
                                   "close_not_after": "2026-12-16T12:15:00Z"})
        self.assertEqual((out["recovery_terminal"], out["terminal_reason"]),
                         (True, "successor_close"))
        self.assertEqual(self.gh.requests("PATCH"), [])

    def test_reopen_owed_refuses_a_reopened_then_reclosed_target(self):
        # The send's PATCH landed (closed 12:01), the
        # target was reopened (12:02), and an ordinary
        # close by this same account closed it again
        # (12:03) — all inside the intent's skew, with
        # no new survivor send. The standing closure
        # is the successor's, not the send's: the
        # event history binds the undo to the first
        # closure, so recovery refuses terminally
        # instead of reopening the ordinary close.
        self._close_intent()
        self._closed_target("2026-12-16T12:03:00Z")
        self.standing(40, state="closed")
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41/events",
                      [{"event": "closed", "created_at": "2026-12-16T12:01:00Z",
                        "actor": {"login": "tiny-terminal"}},
                       {"event": "reopened", "created_at": "2026-12-16T12:02:00Z"},
                       {"event": "closed", "created_at": "2026-12-16T12:03:00Z",
                        "actor": {"login": "tiny-terminal"}}])
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41, "survivor": 40,
                                   "reopen_owed": True, "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef",
                                   "expect_title_prefix": "the standing ask",
                                   "expect_creator": "tiny-terminal",
                                   "close_not_before": "2026-12-16T12:00:00Z",
                                   "close_not_after": "2026-12-16T12:15:00Z"})
        self.assertEqual((out["recovery_terminal"], out["terminal_reason"]),
                         (True, "successor_close"))
        self.assertEqual(self.gh.requests("PATCH"), [])

    def _recovery_out(self, closed_at, events):
        self._close_intent()
        self._closed_target(closed_at)
        self.standing(40, state="closed")
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41/events", events)
        self.gh.route("PATCH", "/repos/tiny-terminal/brain/issues/41",
                      {"number": 41, "state": "open", "html_url": "u41"},
                      when=lambda seen: seen.json().get("state") == "open")
        return actions.close_issue({"repo": "tiny-terminal/brain", "number": 41, "survivor": 40,
                                    "reopen_owed": True, "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef",
                                    "expect_title_prefix": "the standing ask",
                                    "expect_creator": "tiny-terminal",
                                    "close_not_before": "2026-12-16T12:00:00Z",
                                    "close_not_after": "2026-12-16T12:15:00Z"})

    def test_reopen_owed_recovers_a_close_after_an_earlier_undone_close(self):
        # The target closed at 11:50 and reopened at
        # 11:51, demonstrably before the original
        # close read it open and recorded its intent
        # at 12:00:30 (the skew window opens at
        # 11:55:30); that close landed at 12:01 and
        # its answer was lost. The 11:50 closure was
        # already undone at dispatch, so it does not
        # retire this undo as a successor's: recovery
        # reopens the 12:01 closure.
        out = self._recovery_out("2026-12-16T12:01:00Z", [
            {"event": "closed", "created_at": "2026-12-16T11:50:00Z",
             "actor": {"login": "tiny-terminal"}},
            {"event": "reopened", "created_at": "2026-12-16T11:51:00Z"},
            {"event": "closed", "created_at": "2026-12-16T12:01:00Z",
             "actor": {"login": "tiny-terminal"}}])
        self.assertEqual((out["survivor_closed"], out["reopened"]), (True, True))
        patches = [r.json() for r in self.gh.requests("PATCH", "/repos/tiny-terminal/brain/issues/41")]
        self.assertEqual(patches, [{"state": "open"}])

    def test_reopen_owed_refuses_a_second_close_one_second_later(self):
        # The send's close landed at 12:01:00, the
        # target reopened at 12:01:01 and a
        # successor closed it again in the same
        # second. The one-second tolerance must not
        # pass the first closure off as the second:
        # the sequence separates them, the standing
        # closure is the successor's, and recovery
        # refuses it terminally.
        out = self._recovery_out("2026-12-16T12:01:01Z", [
            {"event": "closed", "created_at": "2026-12-16T12:01:00Z",
             "actor": {"login": "tiny-terminal"}},
            {"event": "reopened", "created_at": "2026-12-16T12:01:01Z"},
            {"event": "closed", "created_at": "2026-12-16T12:01:01Z",
             "actor": {"login": "tiny-terminal"}}])
        self.assertEqual((out["recovery_terminal"], out["terminal_reason"]),
                         (True, "successor_close"))
        self.assertEqual(self.gh.requests("PATCH"), [])

    def test_reopen_owed_waits_on_an_event_without_a_usable_stamp(self):
        # A `reopened` entry with no usable stamp
        # could hide the reopen that separates this
        # send's close from a successor's: the
        # history is incomplete where it matters,
        # so the undo stays unconfirmed and
        # retryable instead of reopening on a
        # partial sequence.
        out = self._recovery_out("2026-12-16T12:01:00Z", [
            {"event": "closed", "created_at": "2026-12-16T12:01:00Z",
             "actor": {"login": "tiny-terminal"}},
            {"event": "reopened"}])
        self.assertEqual((out["reopen_failed"], out["undo_unconfirmed"]), (True, True))
        self.assertNotIn("recovery_terminal", out)
        self.assertEqual(self.gh.requests("PATCH"), [])

    def test_reopen_owed_restores_on_a_close_stamped_before_the_intent(self):
        # The only closure stands at 12:00:00,
        # before the 12:00:30 intent: this send's
        # close under clock skew, or a closure that
        # landed between the open read and the
        # PATCH. Skew cannot separate them, and the
        # stamps never change, so retrying would
        # refuse forever while the lane's last ask
        # stays lost: recovery restores by
        # replacement — the closure is not reopened
        # on a guess, and the pair does not block a
        # fresh ask.
        out = self._recovery_out("2026-12-16T12:00:00Z", [
            {"event": "closed", "created_at": "2026-12-16T12:00:00Z",
             "actor": {"login": "tiny-terminal"}}])
        self.assertEqual((out["recovery_terminal"], out["terminal_reason"], out["restore_owed"]),
                         (True, "restore_replacement", True))
        self.assertEqual(self.gh.requests("PATCH"), [])

    def test_reopen_owed_without_a_close_intent_is_terminal(self):
        # The closure stands inside the window by the right
        # identity, but the ledger holds no close-intent row
        # for this pair: nothing attributes the close to the
        # checkpointed call, so recovery refuses it as
        # unidentified instead of undoing it.
        self.standing(41, state="closed")
        self.standing(40, state="closed")
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41, "survivor": 40,
                                   "reopen_owed": True, "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef",
                                   "expect_title_prefix": "the standing ask",
                                   "expect_creator": "tiny-terminal",
                                   "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "close_not_before": "2026-12-16T12:00:00Z"})
        self.assertEqual((out["recovery_terminal"], out["terminal_reason"]),
                         (True, "unidentified_close"))
        self.assertEqual(self.gh.requests("PATCH"), [])

    def test_a_survivor_close_without_a_writable_intent_sends_nothing(self):
        # The close-intent row is write-ahead like the create
        # intent: a ledger that cannot record it means the
        # PATCH is never sent, so no unattributable close
        # can land for recovery to be asked about later.
        self.tracked(41)
        self.standing(40)
        with mock.patch.object(actions, "_record_close_intent", return_value=None):
            out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41,
                                       "survivor": 40, "close_not_before": "2026-12-16T12:00:00Z", "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "expect_title_prefix": "the ", "expect_creator": "tiny-terminal", "comment": "duplicate of #40"})
        self.assertEqual((out["close_not_sent"], out["ledger_unwritable"]), (True, True))
        self.assertEqual(self.gh.requests("PATCH"), [])
        self.assertEqual(self.gh.requests("POST"), [])

    def test_reopen_owed_refuses_a_close_predating_its_checkpoint(self):
        # The standing close was stamped before the caller
        # checkpointed its own close: a different closure,
        # refused terminally rather than undone.
        self._closed_target("2026-12-16T11:30:00Z")
        self.standing(40, state="closed")
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41, "survivor": 40,
                                   "reopen_owed": True, "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef",
                                   "expect_title_prefix": "the standing ask",
                                   "expect_creator": "tiny-terminal",
                                   "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "close_not_before": "2026-12-16T12:00:00Z"})
        self.assertEqual((out["recovery_terminal"], out["terminal_reason"]),
                         (True, "close_predates_checkpoint"))
        self.assertEqual(self.gh.requests("PATCH"), [])

    def test_reopen_owed_without_a_checkpoint_window_is_terminal(self):
        # A pair checkpointed before windows existed names no
        # close it is entitled to undo: recovery refuses the
        # unidentified close terminally instead of undoing
        # whatever closure stands.
        self.standing(41, state="closed")
        self.standing(40, state="closed")
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41, "survivor": 40,
                                   "reopen_owed": True, "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef",
                                   "expect_title_prefix": "the standing ask",
                                   "expect_creator": "tiny-terminal"})
        self.assertEqual((out["recovery_terminal"], out["terminal_reason"]),
                         (True, "unidentified_close"))
        self.assertEqual(self.gh.requests("PATCH"), [])

    def test_reopen_owed_unattributable_close_stays_retryable(self):
        # No closer on the read: the close cannot be
        # attributed either way, so the refusal is a plain
        # retryable unconfirmed — never terminal, never read
        # as acknowledgement.
        self._closed_target("2026-12-16T12:01:00Z", closed_by=None)
        self.standing(40, state="closed")
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41, "survivor": 40,
                                   "reopen_owed": True, "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef",
                                   "expect_title_prefix": "the standing ask",
                                   "expect_creator": "tiny-terminal",
                                   "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "close_not_before": "2026-12-16T12:00:00Z"})
        self.assertEqual((out["reopen_failed"], out["undo_unconfirmed"]), (True, True))
        self.assertNotIn("recovery_terminal", out)
        self.assertEqual(self.gh.requests("PATCH"), [])

    def test_reopen_owed_retitled_target_is_terminal(self):
        # The target no longer reads as the selected ask:
        # reopening it would restore a different ask, so the
        # refusal is terminal and the caller retires the pair.
        self._closed_target("2026-12-16T12:01:00Z", title="something else entirely")
        self.standing(40, state="closed")
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41, "survivor": 40,
                                   "reopen_owed": True, "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef",
                                   "expect_title_prefix": "the standing ask",
                                   "expect_creator": "tiny-terminal",
                                   "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "close_not_before": "2026-12-16T12:00:00Z"})
        self.assertEqual((out["recovery_terminal"], out["terminal_reason"]),
                         (True, "target_retitled"))
        self.assertEqual(self.gh.requests("PATCH"), [])

    def test_close_window_shape_is_validated(self):
        # A malformed or inverted checkpoint window is
        # refused before any GitHub write.
        for window in ({"recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "close_not_before": "not-a-time"},
                       {"close_not_after": "2026-12-16T12:15:00Z"},
                       {"recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "close_not_before": "2026-12-16T12:15:00Z",
                        "close_not_after": "2026-12-16T12:00:00Z"}):
            with self.subTest(window=window), self.assertRaises(hand.HandError):
                actions.close_issue({"repo": "tiny-terminal/brain", "number": 41, "survivor": 40,
                                     "reopen_owed": True, "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef",
                                     "expect_title_prefix": "the standing ask",
                                     "expect_creator": "tiny-terminal", **window})
        self.assertEqual(self.gh.seen, [])

    def test_the_undo_rechecks_classification_before_reopening(self):
        # The hand's own close lands and the survivor falls,
        # but the target is retitled before the undo reads it
        # back: the timestamps still name this close, yet the
        # issue no longer reads as the selected ask, so the
        # undo answers unconfirmed and sends no reopen.
        box = self.tracked(41)
        self.standing(40)
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/40",
                      {"number": 40, "state": "closed", "title": "the standing ask",
                       "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                       "created_at": "2026-12-16T11:59:00Z", "html_url": "u40", "body": "b"},
                      when=lambda seen: box["state"] == "closed")
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41",
                      {"number": 41, "state": "closed", "title": "retitled into another ask",
                       "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                       "created_at": "2026-12-16T11:59:00Z", "updated_at": "2026-12-16T12:01:00Z",
                       "closed_at": "2026-12-16T12:01:00Z", "html_url": "u41", "body": "b"},
                      when=lambda seen: box["state"] == "closed")
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41, "survivor": 40, "close_not_before": "2026-12-16T12:00:00Z", "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef",
                                   "comment": "duplicate of #40",
                                   "expect_title_prefix": "the ",
                                   "expect_creator": "tiny-terminal"})
        self.assertEqual((out["survivor_closed"], out["reopen_failed"], out["undo_unconfirmed"]),
                         (True, True, True))
        patches = [r.json() for r in self.gh.requests("PATCH", "/repos/tiny-terminal/brain/issues/41")]
        self.assertEqual(patches, [{"state": "closed", "state_reason": "completed"}])
        self.assertEqual(self.gh.requests("POST"), [])

    def test_reopen_owed_reports_target_open_instead_of_already_closed(self):
        # A checkpoint whose close never landed leaves both
        # issues open: recovery must not claim the target
        # closed on the survivor's read alone.
        self.standing(41)
        self.standing(40)
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41, "survivor": 40,
                                   "reopen_owed": True, "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef",
                                   "expect_title_prefix": "the standing ask",
                                   "expect_creator": "tiny-terminal"})
        self.assertEqual((out["survivor_stands"], out["target_open"]), (True, True))
        self.assertNotIn("already_closed", out)
        self.assertEqual(self.gh.requests("PATCH"), [])

    def test_reopen_owed_confirmed_missing_target_is_terminal(self):
        # The duplicate was deleted after the checkpoint and
        # the survivor closed too: GitHub answers 404 for the
        # target while the repository still answers, so the
        # absence is confirmed and the pair can retire
        # instead of blocking fresh asks forever.
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41",
                      {"message": "Not Found"}, status=404)
        self.gh.route("GET", "/repos/tiny-terminal/brain",
                      {"full_name": "tiny-terminal/brain", "private": False})
        self.standing(40, state="closed")
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41, "survivor": 40,
                                   "reopen_owed": True, "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef",
                                   "expect_title_prefix": "the standing ask",
                                   "expect_creator": "tiny-terminal",
                                   "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "close_not_before": "2026-12-16T12:00:00Z"})
        self.assertEqual((out["recovery_terminal"], out["terminal_reason"]),
                         (True, "target_missing"))
        self.assertEqual(self.gh.requests("PATCH"), [])

    def test_reopen_owed_missing_target_without_repo_access_stays_retryable(self):
        # The same 404 beside a repository that does not
        # answer either proves nothing about the target:
        # the refusal stays a plain retryable unconfirmed.
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41",
                      {"message": "Not Found"}, status=404)
        self.gh.route("GET", "/repos/tiny-terminal/brain",
                      {"message": "Not Found"}, status=404)
        self.standing(40, state="closed")
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41, "survivor": 40,
                                   "reopen_owed": True, "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef",
                                   "expect_title_prefix": "the standing ask",
                                   "expect_creator": "tiny-terminal",
                                   "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "close_not_before": "2026-12-16T12:00:00Z"})
        self.assertEqual((out["reopen_failed"], out["undo_unconfirmed"]), (True, True))
        self.assertNotIn("recovery_terminal", out)
        self.assertEqual(self.gh.requests("PATCH"), [])

    def test_reopen_owed_windowless_unattributed_close_is_terminal(self):
        # No checkpoint window and no closer on the read:
        # the missing floor decides before the missing
        # metadata, so the pair reaches `unidentified_close`
        # instead of resetting its retirement count on
        # every retry. (With a window, the same unattributed
        # read stays retryable — see the test above.)
        self._closed_target("2026-12-16T12:01:00Z", closed_by=None)
        self.standing(40, state="closed")
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41, "survivor": 40,
                                   "reopen_owed": True, "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef",
                                   "expect_title_prefix": "the standing ask",
                                   "expect_creator": "tiny-terminal"})
        self.assertEqual((out["recovery_terminal"], out["terminal_reason"]),
                         (True, "unidentified_close"))
        self.assertEqual(self.gh.requests("PATCH"), [])

    def test_reopen_owed_window_bounds_at_datetime_limits_answer(self):
        # A floor at Python's datetime minimum must answer
        # the window check, not raise OverflowError from
        # shifting the bound by the clock skew.
        self._closed_target("2026-12-16T12:01:00Z")
        self.standing(40, state="closed")
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41, "survivor": 40,
                                   "reopen_owed": True, "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef",
                                   "expect_title_prefix": "the standing ask",
                                   "expect_creator": "tiny-terminal",
                                   "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "close_not_before": "0001-01-01T00:00:00Z"})
        self.assertEqual((out["recovery_terminal"], out["terminal_reason"]),
                         (True, "close_outside_checkpoint_window"))
        self.assertEqual(self.gh.requests("PATCH"), [])

    def test_reopen_owed_open_retitled_target_is_not_a_reopen(self):
        # The survivor fell and the target stands open, but
        # retitled out of the selected classification: the
        # recovery shortcut must not report a reopen of a
        # different ask; the pair retires terminally.
        self.gh.route("GET", "/repos/tiny-terminal/brain/issues/41",
                      {"number": 41, "state": "open", "title": "something else entirely",
                       "user": {"login": "tiny-terminal"}, "labels": [], "comments": 0,
                       "created_at": "2026-12-16T11:59:00Z", "html_url": "u41", "body": "b"})
        self.standing(40, state="closed")
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41, "survivor": 40,
                                   "reopen_owed": True, "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef",
                                   "expect_title_prefix": "the standing ask",
                                   "expect_creator": "tiny-terminal",
                                   "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "close_not_before": "2026-12-16T12:00:00Z"})
        self.assertEqual((out["recovery_terminal"], out["terminal_reason"]),
                         (True, "target_retitled"))
        self.assertNotIn("reopened", out)
        self.assertEqual(self.gh.requests("PATCH"), [])

    def test_reopen_owed_open_target_stands_without_claiming_the_reopen(self):
        # The target stands open as the same ask again, but
        # this hand did not reopen it: the answer names it
        # standing (`already_open`, `target_open`) without a
        # `reopened` claim.
        self.standing(41)
        self.standing(40, state="closed")
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41, "survivor": 40,
                                   "reopen_owed": True, "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef",
                                   "expect_title_prefix": "the standing ask",
                                   "expect_creator": "tiny-terminal",
                                   "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "close_not_before": "2026-12-16T12:00:00Z"})
        self.assertEqual((out["already_open"], out["target_open"]), (True, True))
        self.assertNotIn("reopened", out)
        self.assertEqual(self.gh.requests("PATCH"), [])

    def test_a_close_past_its_checkpoint_deadline_is_not_sent(self):
        # The window is the close's execution deadline: a
        # close that reaches the hand after its ceiling
        # answers `close_not_sent` and sends no PATCH, so it
        # cannot land as a close recovery would disown.
        self.standing(41)
        self.standing(40)
        # The scratch clock stands at 2026-09-14T07:00:00Z:
        # this window closed three quarters of an hour ago.
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41, "survivor": 40,
                                   "expect_title_prefix": "the standing ask",
                                   "expect_creator": "tiny-terminal",
                                   "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "close_not_before": "2026-09-14T06:00:00Z",
                                   "close_not_after": "2026-09-14T06:15:00Z"})
        self.assertEqual((out["close_not_sent"], out["deadline_passed"]), (True, True))
        self.assertEqual(self.gh.requests("PATCH"), [])

    def test_a_close_whose_intent_write_outlasts_its_deadline_is_not_sent(self):
        # The intent write can wait on other writers: it
        # starts inside the window and lands after it. The
        # PATCH is the hand's to initiate, so the deadline
        # is rechecked after the intent lands — no PATCH
        # goes out past the caller's ceiling, and no
        # sending row is published, so recovery never
        # attributes a successor's closure to this
        # attempt. The scratch clock stands at
        # 2026-09-14T07:00:00Z; the intent write advances
        # it past the 07:05 ceiling.
        import os

        self.standing(41)
        self.standing(40)
        real = actions._record_close_intent

        def slow_intent(*args, **kwargs):
            wrote = real(*args, **kwargs)
            os.environ["TEENY_NOW"] = str(T0 + 600)
            return wrote

        self.addCleanup(os.environ.__setitem__, "TEENY_NOW", str(T0))
        with mock.patch.object(actions, "_record_close_intent", side_effect=slow_intent):
            out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41, "survivor": 40,
                                       "expect_title_prefix": "the standing ask",
                                       "expect_creator": "tiny-terminal",
                                       "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "close_not_before": "2026-09-14T06:50:00Z",
                                       "close_not_after": "2026-09-14T07:05:00Z"})
        self.assertEqual((out["close_not_sent"], out["deadline_passed"]), (True, True))
        self.assertEqual(self.gh.requests("PATCH"), [])
        self.assertEqual([r["verb"] for r in ledger()],
                         ["close-issue-intent", "close-issue-not-sent"])
        self.assertEqual(actions._close_intent_at("tiny-terminal/brain", 41, 40, T0 + 600),
                         ("none", None, None, None, None, None, None))

    def test_a_close_whose_sending_write_outlasts_its_window_sends_no_patch(self):
        # The deadline decision stands at the sending
        # write's completion, not its start: a write
        # that waited on other writers past the ceiling
        # returns after the window closed, and the
        # PATCH — still this hand's to initiate — must
        # not go out. The attempt cancels its intent
        # by name and leaves no recovery-eligible
        # evidence: the sending row is stamped after
        # the window recovery accepts. The scratch
        # clock stands at 2026-09-14T07:00:00Z; the
        # sending write advances it past the 07:05
        # ceiling, as a lock wait completing late
        # would.
        import os

        self.tracked(41, title="the standing ask")
        self.standing(40)
        real = actions._record_close_sending

        def slow_sending(*args, **kwargs):
            wrote = real(*args, **kwargs)
            os.environ["TEENY_NOW"] = str(T0 + 600)
            return wrote

        self.addCleanup(os.environ.__setitem__, "TEENY_NOW", str(T0))
        with mock.patch.object(actions, "_record_close_sending", side_effect=slow_sending):
            out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41, "survivor": 40,
                                       "expect_title_prefix": "the standing ask",
                                       "expect_creator": "tiny-terminal",
                                       "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "close_not_before": "2026-09-14T06:50:00Z",
                                       "close_not_after": "2026-09-14T07:05:00Z"})
        self.assertEqual((out["close_not_sent"], out["deadline_passed"]), (True, True))
        self.assertEqual(self.gh.requests("PATCH", "/repos/tiny-terminal/brain/issues/41"), [])
        self.assertEqual([r["verb"] for r in ledger()],
                         ["close-issue-intent", "close-issue-sending", "close-issue-not-sent"])
        status, intent_at, _owner, _dispatched, _nonce_hash, _witness, _prefix = actions._close_intent_at("tiny-terminal/brain", 41, 40, T0 + 300)
        self.assertEqual(status, "none")

    def test_a_close_inside_its_window_sends_once_and_is_recovery_eligible(self):
        # The in-window control for the expiry case
        # above: decided and published inside the
        # window, the close sends exactly one PATCH
        # and recovery may attribute it.
        self.tracked(41, title="the standing ask")
        self.standing(40)
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41, "survivor": 40,
                                   "expect_title_prefix": "the standing ask",
                                   "expect_creator": "tiny-terminal",
                                   "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "close_not_before": "2026-09-14T06:50:00Z",
                                   "close_not_after": "2026-09-14T07:05:00Z"})
        self.assertEqual((out["closed_issue"], out["number"]), ("tiny-terminal/brain", 41))
        self.assertEqual(len(self.gh.requests("PATCH", "/repos/tiny-terminal/brain/issues/41")), 1)
        self.assertEqual([r["verb"] for r in ledger()],
                         ["close-issue-intent", "close-issue-sending", "close-issue-dispatched", "close-issue"])
        status, intent_at, _owner, _dispatched, _nonce_hash, _witness, _prefix = actions._close_intent_at("tiny-terminal/brain", 41, 40, T0 + 300)
        self.assertEqual(status, "found")

    def test_an_expired_close_is_never_recovery_eligible_even_when_its_cancellation_fails(self):
        # The deadline refuses this attempt before its
        # sending row is published, so recovery
        # eligibility was never granted — and it stays
        # ungranted when the cancellation write fails
        # and when the process stops before attempting
        # it. Eligibility must not depend on a second
        # write removing it. The attempts run at
        # 2026-12-16T12:00:30Z inside a 12:00–12:01
        # window; the intent write advances the clock
        # past the ceiling. The successor closure
        # below is stamped 12:01:00Z — inside the
        # window's skew and beside the intents — so
        # eligibility alone decides whether recovery
        # may undo it.
        import os

        self.standing(41)
        self.standing(40)
        start = datetime.fromisoformat("2026-12-16T12:00:30+00:00").timestamp()
        os.environ["TEENY_NOW"] = str(start)
        self.addCleanup(os.environ.__setitem__, "TEENY_NOW", str(T0))
        real_intent = actions._record_close_intent

        def slow_intent(*args, **kwargs):
            wrote = real_intent(*args, **kwargs)
            os.environ["TEENY_NOW"] = str(start + 600)
            return wrote

        body = {"repo": "tiny-terminal/brain", "number": 41, "survivor": 40,
                "expect_title_prefix": "the standing ask",
                "expect_creator": "tiny-terminal",
                "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "close_not_before": "2026-12-16T12:00:00Z",
                "close_not_after": "2026-12-16T12:01:00Z"}
        # Cancellation write fails: it reports False
        # and lands no row.
        with mock.patch.object(actions, "_record_close_intent", side_effect=slow_intent), \
                mock.patch.object(actions, "_record_close_not_sent", return_value=False):
            out = actions.close_issue(body)
        self.assertEqual((out["close_not_sent"], out["deadline_passed"]), (True, True))
        self.assertEqual(self.gh.requests("PATCH"), [])
        self.assertEqual([r["verb"] for r in ledger()], ["close-issue-intent"])
        self.assertEqual(actions._close_intent_at("tiny-terminal/brain", 41, 40, start + 600),
                         ("none", None, None, None, None, None, None))
        # Process stops before cancellation: the
        # cancellation raises, as a death mid-write
        # would leave it unattempted.
        os.environ["TEENY_NOW"] = str(start)
        with mock.patch.object(actions, "_record_close_intent", side_effect=slow_intent), \
                mock.patch.object(actions, "_record_close_not_sent",
                                  side_effect=RuntimeError("process stopped")):
            with self.assertRaises(RuntimeError):
                actions.close_issue(body)
        self.assertEqual(self.gh.requests("PATCH"), [])
        self.assertEqual([r["verb"] for r in ledger()],
                         ["close-issue-intent", "close-issue-intent"])
        self.assertEqual(actions._close_intent_at("tiny-terminal/brain", 41, 40, start + 600),
                         ("none", None, None, None, None, None, None))
        # A successor closure by this account, stamped
        # inside the window beside the expired
        # attempts, is therefore never recovery's to
        # undo: the survivor no longer stands, yet
        # recovery refuses terminally and reopens
        # nothing.
        self.standing(41, state="closed")
        self.standing(40, state="closed")
        out = actions.close_issue({**body, "reopen_owed": True})
        self.assertEqual((out["recovery_terminal"], out["terminal_reason"]),
                         (True, "unidentified_close"))
        self.assertEqual(self.gh.requests("PATCH"), [])

    def test_a_sending_write_that_outlasts_the_deadline_inside_the_insert_is_ineligible(self):
        # The delay is inside the INSERT itself: the
        # write waits past the ceiling before it lands,
        # and the cancellation row is lost. The sending
        # row's time is sampled after the write stood,
        # so recovery reads it as the late publication
        # it is and attributes nothing to the attempt.
        import os

        self.tracked(41, title="the standing ask")
        self.standing(40)
        start = datetime.fromisoformat("2026-12-16T12:00:30+00:00").timestamp()
        os.environ["TEENY_NOW"] = str(start)
        self.addCleanup(os.environ.__setitem__, "TEENY_NOW", str(T0))
        real_db = actions._db

        class SlowConn:
            def __init__(self, conn):
                self._conn = conn

            def execute(self, sql, params=()):
                if "close-issue-sending" in str(params):
                    os.environ["TEENY_NOW"] = str(start + 600)
                return self._conn.execute(sql, params)

            def close(self):
                self._conn.close()

        body = {"repo": "tiny-terminal/brain", "number": 41, "survivor": 40,
                "expect_title_prefix": "the standing ask",
                "expect_creator": "tiny-terminal",
                "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "close_not_before": "2026-12-16T12:00:00Z",
                "close_not_after": "2026-12-16T12:01:00Z"}
        with mock.patch.object(actions, "_db", side_effect=lambda: SlowConn(real_db())), \
                mock.patch.object(actions, "_record_close_not_sent", return_value=False):
            out = actions.close_issue(body)
        self.assertEqual((out["close_not_sent"], out["deadline_passed"]), (True, True))
        self.assertEqual(self.gh.requests("PATCH"), [])
        self.assertEqual([r["verb"] for r in ledger()], ["close-issue-intent", "close-issue-sending"])
        self.assertEqual(actions._close_intent_at("tiny-terminal/brain", 41, 40, start + 600),
                         ("none", None, None, None, None, None, None))
        self.standing(41, state="closed")
        self.standing(40, state="closed")
        out = actions.close_issue({**body, "reopen_owed": True})
        self.assertEqual((out["recovery_terminal"], out["terminal_reason"]),
                         (True, "unidentified_close"))
        self.assertEqual(self.gh.requests("PATCH"), [])

    def test_a_peers_expiry_cannot_hide_a_live_sending_marker(self):
        # A claims the send on its own intent; B, whose
        # intent stands newer, expires and settles its
        # own attempt by name. B's refusal settles B
        # alone: A's marker still governs, and no later
        # caller reads the create as not sent.
        repo, title, op = "tiny-terminal/brain", "a thing", "0123456789abcdef" * 2
        a = actions._record_intent(repo, False, title, op)
        b = actions._record_intent(repo, False, title, op)
        claim, claimed = actions._claim_create_send(repo, False, title, op, intent_rowid=a)
        self.assertEqual((claim, claimed["intent_rowid"]), ("send", a))
        claim, _ = actions._claim_create_send(repo, False, title, op, intent_rowid=b)
        self.assertEqual(claim, "uncertain")
        actions._record("open-issue-not-sent", repo, False, None, title=title, intent_rowid=b, op=op)
        state, info = actions._recorded_create(repo, op, title)
        self.assertEqual((state, info.get("sending")), ("uncertain", True))

    def test_a_rejection_settles_only_its_senders_intent(self):
        # A claims and GitHub rejects its POST: the
        # failure row names A's intent, so B's prepared
        # intent stays live. B then claims on its own
        # live intent, and its marker is one the
        # outcome reader sees — C reconciles instead
        # of POSTing beside B.
        repo, title, op = "tiny-terminal/brain", "a thing", "fedcba9876543210" * 2
        a = actions._record_intent(repo, False, title, op)
        b = actions._record_intent(repo, False, title, op)
        claim, claimed = actions._claim_create_send(repo, False, title, op, intent_rowid=a)
        self.assertEqual((claim, claimed["intent_rowid"]), ("send", a))
        actions._record("open-issue-failed", repo, False, None, title=title, intent_rowid=a, op=op)
        claim, claimed = actions._claim_create_send(repo, False, title, op, intent_rowid=b)
        self.assertEqual((claim, claimed["intent_rowid"]), ("send", b))
        state, info = actions._recorded_create(repo, op, title)
        self.assertEqual((state, info.get("sending")), ("uncertain", True))
        c = actions._record_intent(repo, False, title, op)
        claim, _ = actions._claim_create_send(repo, False, title, op, intent_rowid=c)
        self.assertEqual(claim, "uncertain")

    def test_a_close_expiring_after_its_comment_reports_the_comment(self):
        # The comment lands, then the window ends while it is
        # in flight: the answer is still `close_not_sent` (no
        # PATCH), but it must say the comment is already
        # public so the caller never posts it twice. The
        # scratch clock stands at 2026-09-14T07:00:00Z; the
        # comment route advances it past the 07:05 ceiling.
        import os

        def advance(seen):
            os.environ["TEENY_NOW"] = str(T0 + 600)
            return True

        self.gh.route("POST", "/repos/tiny-terminal/brain/issues/41/comments",
                      {"id": 7, "html_url": "c7"}, status=201, when=advance)
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41,
                                   "comment": "closing this",
                                   "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "close_not_before": "2026-09-14T06:50:00Z",
                                   "close_not_after": "2026-09-14T07:05:00Z"})
        self.assertEqual((out["close_not_sent"], out["deadline_passed"]), (True, True))
        self.assertEqual((out["comment_posted"], out["comment_id"], out["comment_url"]),
                         (True, 7, "c7"))
        self.assertEqual(self.gh.requests("PATCH"), [])
        self.assertEqual(len(self.gh.requests("POST", "/repos/tiny-terminal/brain/issues/41/comments")), 1)

    def _fail_first_patch(self):
        """The first close PATCH answers 500; later ones
        reach the setUp success route."""
        box = {"failed": False}

        def first_only(seen):
            if box["failed"]:
                return False
            box["failed"] = True
            return True

        self.gh.route("PATCH", "/repos/tiny-terminal/brain/issues/41",
                      {"message": "boom"}, status=500, when=first_only)

    def test_a_close_retry_after_a_failed_patch_does_not_repost_its_comment(self):
        # The ordinary close posts its comment before
        # the PATCH: the comment lands, the PATCH
        # fails, and the caller retries the whole
        # close. The retry finds the comment's ledger
        # progress under this close's key and retries
        # only the PATCH — the words are not posted
        # twice.
        self._fail_first_patch()
        body = {"repo": "tiny-terminal/brain", "number": 41, "comment": "closing this"}
        with self.assertRaises(hand.HandError):
            actions.close_issue(body)
        self.assertEqual(len(self.gh.requests("POST", "/repos/tiny-terminal/brain/issues/41/comments")), 1)
        self.assertEqual(len(self.gh.requests("PATCH", "/repos/tiny-terminal/brain/issues/41")), 1)
        out = actions.close_issue(body)
        self.assertEqual((out["closed_issue"], out["number"]), ("tiny-terminal/brain", 41))
        self.assertEqual(len(self.gh.requests("POST", "/repos/tiny-terminal/brain/issues/41/comments")), 1)
        self.assertEqual(len(self.gh.requests("PATCH", "/repos/tiny-terminal/brain/issues/41")), 2)
        self.assertEqual([r["verb"] for r in ledger()], ["comment", "close-issue"])

    def test_a_legacy_close_comment_key_answers_a_retry_under_another_case(self):
        # A comment recorded before the key was
        # case-normalized carries a legacy key hashed
        # from the spelling its row stored
        # (`tiny-terminal/Brain`). A retry spelling
        # the repository `tiny-terminal/brain` must
        # still find that progress: the legacy key is
        # recomputed from the stored row's spelling,
        # never the retry's, or the words post twice.
        import hashlib

        legacy = hashlib.sha256(b"tiny-terminal/Brain\n41\nclosing this").hexdigest()
        actions._record("comment", "tiny-terminal/Brain", False, 5,
                        number=41, url="c", close_key=legacy)
        out = actions.close_issue(
            {"repo": "tiny-terminal/brain", "number": 41, "comment": "closing this"})
        self.assertEqual((out["closed_issue"], out["number"]), ("tiny-terminal/brain", 41))
        self.assertEqual(self.gh.requests("POST", "/repos/tiny-terminal/brain/issues/41/comments"), [])
        self.assertEqual(len(self.gh.requests("PATCH", "/repos/tiny-terminal/brain/issues/41")), 1)

    def test_a_close_retry_past_its_deadline_still_reports_the_posted_comment(self):
        # The PATCH failed and the window has since
        # ended: the retry sends neither a second
        # comment nor the PATCH, and its refusal still
        # reports the comment the first attempt posted
        # so the caller knows it is public.
        import os

        self._fail_first_patch()
        body = {"repo": "tiny-terminal/brain", "number": 41, "comment": "closing this",
                "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "close_not_before": "2026-09-14T06:50:00Z",
                "close_not_after": "2026-09-14T07:05:00Z"}
        with self.assertRaises(hand.HandError):
            actions.close_issue(body)
        os.environ["TEENY_NOW"] = str(T0 + 600)
        self.addCleanup(os.environ.__setitem__, "TEENY_NOW", str(T0))
        out = actions.close_issue(body)
        self.assertEqual((out["close_not_sent"], out["deadline_passed"]), (True, True))
        self.assertEqual((out["comment_posted"], out["comment_id"], out["comment_url"]),
                         (True, 5, "c"))
        self.assertEqual(len(self.gh.requests("POST", "/repos/tiny-terminal/brain/issues/41/comments")), 1)
        self.assertEqual(len(self.gh.requests("PATCH", "/repos/tiny-terminal/brain/issues/41")), 1)

    def test_a_close_retry_with_different_words_posts_its_comment(self):
        # Progress is keyed by the comment's exact
        # words: a retry carrying different words is a
        # different comment and posts it, while the
        # PATCH is retried either way.
        self._fail_first_patch()
        with self.assertRaises(hand.HandError):
            actions.close_issue({"repo": "tiny-terminal/brain", "number": 41,
                                 "comment": "closing this"})
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41,
                                   "comment": "closing this instead"})
        self.assertEqual(out["closed_issue"], "tiny-terminal/brain")
        comments = [r.json()["body"] for r in self.gh.requests("POST", "/repos/tiny-terminal/brain/issues/41/comments")]
        self.assertEqual(comments, ["closing this", "closing this instead"])
        self.assertEqual(len(self.gh.requests("PATCH", "/repos/tiny-terminal/brain/issues/41")), 2)

    def test_a_close_without_a_survivor_past_its_deadline_is_not_sent(self):
        # The deadline binds ordinary closes too, not only
        # duplicate closes naming a survivor: past its
        # window the hand answers `close_not_sent` and sends
        # neither the comment nor the PATCH. The scratch
        # clock stands at 2026-09-14T07:00:00Z.
        self.standing(41)
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41,
                                   "comment": "closing this",
                                   "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "close_not_before": "2026-09-14T06:00:00Z",
                                   "close_not_after": "2026-09-14T06:15:00Z"})
        self.assertEqual((out["close_not_sent"], out["deadline_passed"]), (True, True))
        self.assertEqual(self.gh.requests("PATCH"), [])
        self.assertEqual(self.gh.requests("POST", "/repos/tiny-terminal/brain/issues/41/comments"), [])

    def test_confirmed_state_changes_forget_the_ordinary_listing(self):
        # A confirmed reopen and an already-closed answer both
        # forget the repository's ordinary listing cache, so
        # ordinary readers do not serve the old state for the
        # rest of its TTL.
        self.standing(41, state="closed")
        self.standing(40)
        with mock.patch.object(actions.cache, "forget", wraps=actions.cache.forget) as forget:
            out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41, "survivor": 40, "close_not_before": "2026-12-16T12:00:00Z", "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "expect_title_prefix": "the ", "expect_creator": "tiny-terminal",})
        self.assertEqual(out["already_closed"], True)
        forget.assert_called_with("issues", "tiny-terminal/brain")

    def test_a_survivor_must_name_a_different_issue(self):
        with self.assertRaises(hand.HandError):
            actions.close_issue({"repo": "tiny-terminal/brain", "number": 41, "survivor": 41, "close_not_before": "2026-12-16T12:00:00Z", "recovery_owner": "outage-asks", "recovery_nonce": "0123456789abcdef0123456789abcdef", "expect_title_prefix": "the ", "expect_creator": "tiny-terminal",})
        self.assertEqual(self.gh.seen, [])

    def test_closes_without_a_comment(self):
        actions.close_issue({"repo": "tiny-terminal/brain", "number": 41})
        self.assertEqual(self.gh.requests("POST"), [])
        self.assertEqual(len(self.gh.requests("PATCH", "/repos/tiny-terminal/brain/issues/41")), 1)

    def test_closes_issues_on_own_repos_only_and_previews_under_dry_run(self):
        with self.assertRaises(hand.Refused):
            actions.close_issue({"repo": "a/b", "number": 1})
        self.configure(DRY_RUN="1")
        out = actions.close_issue({"repo": "tiny-terminal/brain", "number": 41, "comment": "ok"})
        self.assertEqual((out["dry_run"], out["would_close_issue"], out["comment"]), (True, "tiny-terminal/brain", "ok"))
        self.assertEqual(self.gh.seen, [])

    def test_issue_bodies(self):
        for body in (None, {}, {"repo": "tiny-terminal/brain", "title": "t"}, {"repo": "tiny-terminal/brain", "title": "t", "body": "b", "labels": []}):
            with self.assertRaises(hand.HandError, msg=body):
                actions.open_issue(body)
        for body in ({"repo": "tiny-terminal/brain"}, {"repo": "tiny-terminal/brain", "number": 0}, {"repo": "tiny-terminal/brain", "number": 1, "comment": 5}):
            with self.assertRaises(hand.HandError, msg=body):
                actions.close_issue(body)


class PullRequestEditTest(Scratch):
    """edit_pr and close_pr: in-process only, for the mind's own pull requests
    (teeny_hands.build.mindclone holds who wrote one and its branch)."""

    def setUp(self):
        super().setUp()
        self.gh.route("PATCH", "/repos/tiny-terminal/brain/pulls/7",
                      {"number": 7, "state": "closed", "html_url": "https://github.com/tiny-terminal/brain/pull/7"})
        self.gh.route("POST", "/repos/tiny-terminal/brain/issues/7/comments", {"id": 3, "html_url": "c"}, status=201)

    def patches(self):
        return [s.json() for s in self.gh.requests("PATCH", "/repos/tiny-terminal/brain/pulls/7")]

    def test_edits_the_title_and_body_through_the_guard(self):
        out = actions.edit_pr({"repo": "tiny-terminal/brain", "number": 7, "title": "new — title"})
        self.assertEqual((out["edited_pr"], out["number"]), ("tiny-terminal/brain", 7))
        self.assertEqual(self.patches(), [{"title": "new, title"}])
        self.assertEqual([r["verb"] for r in ledger()], ["edit-pr"])

    def test_a_held_title_edits_nothing(self):
        with self.assertRaises(hand.Refused):
            actions.edit_pr({"repo": "tiny-terminal/brain", "number": 7, "title": "what a retard"})
        self.assertEqual(self.patches(), [])

    def test_closes_with_a_last_comment_and_never_merges(self):
        out = actions.close_pr({"repo": "tiny-terminal/brain", "number": 7, "comment": "superseded"})
        self.assertEqual((out["closed_pr"], out["number"]), ("tiny-terminal/brain", 7))
        self.assertEqual(self.patches(), [{"state": "closed"}])
        self.assertEqual(self.gh.requests("POST", "/repos/tiny-terminal/brain/issues/7/comments")[0].json(),
                         {"body": "superseded"})
        self.assertEqual(self.gh.requests("PUT"), [])
        self.assertEqual([r["verb"] for r in ledger()], ["comment", "close-pr"])

    def test_own_repositories_only_and_nothing_under_dry_run(self):
        for call in (actions.edit_pr, actions.close_pr):
            with self.subTest(call=call.__name__), self.assertRaises(hand.Refused):
                call({"repo": "someone/else", "number": 7, "title": "t"} if call is actions.edit_pr
                     else {"repo": "someone/else", "number": 7})
        self.configure(DRY_RUN="1")
        self.assertTrue(actions.close_pr({"repo": "tiny-terminal/brain", "number": 7, "comment": "ok"})["dry_run"])
        self.assertTrue(actions.edit_pr({"repo": "tiny-terminal/brain", "number": 7, "body": "b"})["dry_run"])
        self.assertEqual(self.gh.seen, [])

    def test_bodies(self):
        for body in ({"repo": "tiny-terminal/brain", "number": 7}, {"repo": "tiny-terminal/brain", "number": 0, "title": "t"},
                     {"repo": "tiny-terminal/brain", "number": 7, "state": "open"}):
            with self.subTest(body=body), self.assertRaises(hand.HandError):
                actions.edit_pr(body)
        with self.assertRaises(hand.HandError):
            actions.close_pr({"repo": "tiny-terminal/brain", "number": 7, "merge": True})


class IssueEditTest(Scratch):
    """edit_issue: in-process only, for bin/lib/operator_digest.py's one issue,
    edited in place each day."""

    def setUp(self):
        super().setUp()
        self.gh.route("PATCH", "/repos/tiny-terminal/brain/issues/9",
                      {"number": 9, "html_url": "https://github.com/tiny-terminal/brain/issues/9"})

    def patches(self):
        return [s.json() for s in self.gh.requests("PATCH", "/repos/tiny-terminal/brain/issues/9")]

    def test_edits_the_title_and_body_through_the_guard(self):
        out = actions.edit_issue({"repo": "tiny-terminal/brain", "number": 9, "title": "t", "body": "new — body"})
        self.assertEqual((out["edited_issue"], out["number"]), ("tiny-terminal/brain", 9))
        self.assertEqual(self.patches(), [{"title": "t", "body": "new, body"}])
        self.assertEqual([r["verb"] for r in ledger()], ["edit-issue"])

    def test_a_held_body_edits_nothing(self):
        for judge in (True, False):
            with self.subTest(judge=judge), self.assertRaises(hand.Refused):
                actions.edit_issue({"repo": "tiny-terminal/brain", "number": 9, "body": "what a retard"}, judge=judge)
        self.assertEqual(self.patches(), [])

    def test_own_repositories_only_and_nothing_under_dry_run(self):
        with self.assertRaises(hand.Refused):
            actions.edit_issue({"repo": "someone/else", "number": 9, "body": "b"})
        self.configure(DRY_RUN="1")
        got = actions.edit_issue({"repo": "tiny-terminal/brain", "number": 9, "body": "b"})
        self.assertEqual((got["dry_run"], got["would_edit_issue"], got["body"]), (True, "tiny-terminal/brain", "b"))
        self.assertEqual(self.gh.seen, [])

    def test_bodies(self):
        for body in ({"repo": "tiny-terminal/brain", "number": 9}, {"repo": "tiny-terminal/brain", "number": 0, "body": "b"},
                     {"repo": "tiny-terminal/brain", "number": 9, "state": "closed"}):
            with self.subTest(body=body), self.assertRaises(hand.HandError):
                actions.edit_issue(body)

    def test_no_verb_edits_an_issue(self):
        from teeny_hands.gh import cli

        verbs = cli.parser()._subparsers._group_actions[0].choices
        self.assertNotIn("edit-issue", verbs)


class SetStatusTest(Scratch):
    """bin/evolve's `teeny/eval` on a candidate's head: what the babysitter
    reads before it merges a teeny/gen-* pull request."""

    SHA = "a" * 40

    def body(self, **more):
        return {"repo": "tiny-terminal/brain", "sha": self.SHA, "state": "success", "context": "teeny/eval",
                "description": "pass: no regression on 3 task(s) it reaches", **more}

    def test_sets_the_status_on_an_own_repo_and_records_it(self):
        self.me()
        self.gh.route("POST", f"/repos/tiny-terminal/brain/statuses/{self.SHA}",
                      {"id": 9, "state": "success", "context": "teeny/eval"}, status=201)
        out = actions.set_status(self.body())
        self.assertEqual((out["state"], out["context"], out["id"]), ("success", "teeny/eval", 9))
        sent = self.gh.requests("POST", f"/repos/tiny-terminal/brain/statuses/{self.SHA}")[0].json()
        self.assertEqual(sent, {"state": "success", "context": "teeny/eval",
                                "description": "pass: no regression on 3 task(s) it reaches"})
        self.assertEqual([(r["verb"], r["ref"]) for r in ledger()], [("set-status", self.SHA)])

    def test_only_an_own_repo_a_teeny_context_a_known_state_and_a_full_sha(self):
        with self.assertRaises(hand.Refused):
            actions.set_status(self.body(repo="tinyhumansai/openhuman"))
        with self.assertRaises(hand.Refused):
            actions.set_status(self.body(context="ci/build"))
        with self.assertRaises(hand.HandError):
            actions.set_status(self.body(state="merged"))
        with self.assertRaises(hand.HandError):
            actions.set_status(self.body(sha="abc123"))
        with self.assertRaisesRegex(hand.HandError, "full 40-character sha"):
            actions.set_status(self.body(sha=self.SHA + "\n"))
        self.assertEqual(self.gh.writes(), [])

    def test_a_token_for_somebody_else_sets_nothing(self):
        """A status from anyone but GITHUB_USER counts as missing to the babysitter."""
        self.me("someone-else")
        with self.assertRaises(hand.Refused):
            actions.set_status(self.body())
        self.assertEqual(self.gh.writes(), [])

    def test_dry_run_sets_nothing(self):
        self.configure(DRY_RUN="1")
        out = actions.set_status(self.body())
        self.assertTrue(out["dry_run"])
        self.assertEqual(self.gh.writes(), [])
        self.assertEqual(ledger(), [])
