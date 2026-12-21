"""bin/broker's /gh: the whole of hands/gh for the mind, as `teeny gh <verb>`.

The operator, 2026-11-24: "the mind has access to the gh cli no? if not can
we ship that as a hand?", then "yes do that, and allow 5 external prs and
issues". hands/gh stays the enforcement point (the token, the guard, the
owner rule, the secret scan, DISCLOSURE, the caps, DRY_RUN; tested in
gh/test_actions.py). The broker adds only: the verb's shape, the mind-home
rule for `push` (a copy of a folder of state/home/ is what the hand pushes),
a ledger line, reads of other people's words as data within a budget, and
refusals that name the call to make instead. A stand-in gh hand records what
it was asked and the files of the folder it was given."""

import json
import os
import subprocess
from pathlib import Path

from test_broker import REPO, BrokerCase, _exe

FAKE_GH = r"""#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
verb = sys.argv[1] if len(sys.argv) > 1 else ""
raw = sys.stdin.read()
body = json.loads(raw) if raw.strip() else None
seen = {"hand": "gh", "argv": sys.argv[1:], "body": body, "dry_run": os.environ.get("DRY_RUN")}
if isinstance(body, dict) and isinstance(body.get("workdir"), str):
    top = Path(body["workdir"])
    seen["files"] = {str(p.relative_to(top)): p.read_text() for p in sorted(top.rglob("*"))
                     if p.is_file() and not p.is_symlink()}
    seen["links"] = [[str(p.relative_to(top)), os.readlink(p)] for p in sorted(top.rglob("*")) if p.is_symlink()]
with open(os.environ["FAKE_HANDS"], "a") as fh:
    fh.write(json.dumps(seen) + "\n")
key = verb.upper().replace("-", "_")
if os.environ.get("FAKE_GH_OUT_" + key):
    print(os.environ["FAKE_GH_OUT_" + key])
    sys.exit(int(os.environ.get("FAKE_GH_EXIT_" + key, "0")))
if verb == "create-outcome":
    nonce = (body or {}).get("nonce")
    # The outcome derives from the creates this fake
    # actually received: an identity no open-issue
    # call carried has no record, however the test
    # names it, so a retry can only reconcile the
    # operation the first request really sent.
    sent_ops = []
    sent_payers = {}
    try:
        for line in Path(os.environ["FAKE_HANDS"]).read_text().splitlines():
            prior = json.loads(line)
            if prior.get("argv") == ["open-issue"] and isinstance(prior.get("body"), dict):
                sent_ops.append(prior["body"].get("op"))
                if isinstance(prior["body"].get("payer"), str):
                    sent_payers[prior["body"].get("op")] = prior["body"]["payer"]
    except (OSError, ValueError):
        pass
    if nonce in sent_ops and os.environ.get("FAKE_GH_OUTCOME_FAIL"):
        print(json.dumps({"status": "error", "error": "ledger unreadable"}))
        sys.exit(1)
    if nonce in sent_ops and nonce == os.environ.get("FAKE_GH_UNCERTAIN_OP"):
        print(json.dumps({"status": "ok", "result": {"repo": body.get("repo"), "outcome": "uncertain",
                                                     **({"dispatch_payer": sent_payers[nonce]}
                                                        if nonce in sent_payers else {})}}))
    elif nonce in sent_ops and nonce == os.environ.get("FAKE_GH_OPENED_OP"):
        print(json.dumps({"status": "ok", "result": {"repo": body.get("repo"), "outcome": "opened",
                                                     "number": 41, "html_url": "u41",
                                                     **({"dispatch_payer": sent_payers[nonce]}
                                                        if nonce in sent_payers else {}),
                                                     "title": os.environ.get("FAKE_GH_OPENED_TITLE") or "t"}}))
    else:
        print(json.dumps({"status": "ok", "result": {"repo": (body or {}).get("repo"),
                                                     "outcome": "no_record"}}))
    sys.exit(0)
if verb == "open-issue" and isinstance(body, dict) and body.get("reconcile_only") \
        and os.environ.get("FAKE_GH_RECONCILE_LEDGER_UNAVAILABLE"):
    print(json.dumps({"status": "ok", "result": {"open_not_sent": True, "ledger_unavailable": True,
                                                 "repo": body.get("repo")}}))
    sys.exit(0)
if verb == "open-issue" and isinstance(body, dict) and body.get("reconcile_only") \
        and os.environ.get("FAKE_GH_RECONCILE_NOT_SENT"):
    print(json.dumps({"status": "ok", "result": {"open_not_sent": True, "reconcile_only": True,
                                                 "repo": body.get("repo"), "op": body.get("op")}}))
    sys.exit(0)
if verb == "open-issue" and os.environ.get("FAKE_GH_ECHO_OP"):
    # The returned identity is derived from the
    # request, never fixed: a /do that dropped the op
    # would answer with no identity to retry under.
    print(json.dumps({"status": "ok", "result": {"open_uncertain": True, "post_attempted": True,
                                                 **({"dispatch_payer": body["payer"]}
                                                    if isinstance(body.get("payer"), str) else {}),
                                                 "repo": body.get("repo"),
                                                 "op": body.get("op")}}))
    sys.exit(0)
print(json.dumps({"ok": True, "verb": verb, "dry_run": bool(os.environ.get("DRY_RUN")),
                  **({"workdir": body["workdir"]} if isinstance(body, dict) and "workdir" in body else {})}))
"""


class GhCase(BrokerCase):
    def setUp(self):
        super().setUp()
        _exe(self.hands / "gh", FAKE_GH)

    def gh(self, verb, args=None, tool=None):
        return self.post("/gh", {"verb": verb, **({"args": args} if args is not None else {})},
                         tool=tool)

    def as_tool(self, name):
        """The X-Teeny-Tool header bin/box's client
        sends: the tool's name with the per-run
        token registered for it under
        state/box/tool-tokens/, as bin/box writes
        it before the tool runs."""
        token = f"test-token-{name}"
        registry = self.root / "state" / "box" / "tool-tokens"
        registry.mkdir(parents=True, exist_ok=True)
        # bin/box registers the token with the
        # box process that minted it; this test
        # process stands in for that live box.
        starttime = Path(f"/proc/{os.getpid()}/stat").read_text().rsplit(")", 1)[1].split()[19]
        (registry / name).write_text(f"{token}\n{os.getpid()} {starttime}\n")
        return f"{name}:{token}"

    def _seed_admission(self, op, repo, title, principal="__absent__"):
        path = self.root / "state" / "broker" / "create-admissions.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        got = json.loads(path.read_text()) if path.exists() else {}
        record = {"repo": repo, "title": title, "day": "2026-12-21"}
        if principal != "__absent__":
            record["principal"] = principal
        got[op] = record
        path.write_text(json.dumps(got))


    def folder(self, rel="work/tool", files=None):
        top = self.home / rel
        for name, text in (files or {"README.md": "# tool\n", "src/main.py": "print('hi')\n"}).items():
            (top / name).parent.mkdir(parents=True, exist_ok=True)
            (top / name).write_text(text)
        return top

    PUSH = {"workdir": "work/tool", "repo": "tiny-terminal/tool", "branch": "main", "message": "first"}


class GhVerbsTest(GhCase):
    READS = [
        ("whoami", {}, ["whoami"]),
        ("repo", {"repo": "a/b"}, ["repo", "a/b"]),
        ("issues", {"repo": "a/b"}, ["issues", "a/b"]),
        ("issues", {"repo": "a/b", "label": "good first issue", "max": 5},
         ["issues", "a/b", "--label=good first issue", "--max=5"]),
        ("issues", {"repo": "tiny-terminal/brain", "creator": "tiny-terminal", "compact": True, "all": True, "max": 100,
                    "title_prefix": "Needs a person: top up the X API credits"},
         ["issues", "tiny-terminal/brain", "--creator=tiny-terminal", "--compact", "--all", "--max=100"]),
        ("issues", {"repo": "a/b", "compact": False, "all": False},
         ["issues", "a/b"]),
        ("pr", {"repo": "a/b", "number": 12}, ["pr", "a/b", "12"]),
        ("checks", {"repo": "a/b", "number": 12}, ["checks", "a/b", "12"]),
        ("contributing", {"repo": "a/b"}, ["contributing", "a/b"]),
        ("activity", {"days": 3}, ["activity", "--days=3"]),
        ("notifications", {"max": 10}, ["notifications", "--max=10"]),
    ]
    WRITES = [
        ("create-repo", {"name": "tool", "description": "a small tool"}),
        ("open-pr", {"repo": "a/b", "head": "fix-typo", "base": "main", "title": "fix a typo", "body": "one letter."}),
        ("comment", {"repo": "a/b", "number": 3, "body": "thanks"}),
        ("fork", {"repo": "a/b"}),
        ("open-issue", {"repo": "a/b", "title": "crash on empty input", "body": "steps"}),
        # The lost-create reconciliation a scheduled caller
        # runs after its CLI timed out: the ledger lookup
        # rides through the broker to the hand untouched,
        # or an unsent create could never be refunded.
        ("create-outcome", {"repo": "tiny-terminal/brain", "nonce": "0123456789abcdef"}),
        ("close-issue", {"repo": "tiny-terminal/tool", "number": 2, "comment": "done"}),
        # Recovery of a checkpointed close whose answer was
        # lost: the checkpoint window rides through the broker
        # to the hand untouched, or the scheduled recovery
        # could never name the close it is entitled to undo.
        ("close-issue", {"repo": "tiny-terminal/brain", "number": 3, "survivor": 2,
                         "reopen_owed": True, "expect_title_prefix": "Needs a person: top up the X API credits",
                         "expect_creator": "tiny-terminal", "recovery_owner": "outage-asks",
                         "recovery_nonce": "0123456789abcdef0123456789abcdef",
                         "close_not_before": "2026-12-16T12:00:00Z",
                         "close_not_after": "2026-12-16T12:15:00Z"}),
        # The original close carries its checkpoint window
        # too, as its execution deadline; a window still
        # open passes through untouched.
        ("close-issue", {"repo": "tiny-terminal/brain", "number": 4, "survivor": 2,
                         "expect_title_prefix": "Needs a person: top up the X API credits",
                         "expect_creator": "tiny-terminal", "recovery_owner": "outage-asks",
                         "recovery_nonce": "0123456789abcdef0123456789abcdef",
                         "close_not_before": "2999-01-01T00:00:00Z",
                         "close_not_after": "2999-01-01T00:15:00Z"}),
    ]

    def test_every_read_reaches_the_hand_as_its_argv(self):
        self.start()
        for verb, args, argv in self.READS:
            with self.subTest(verb=verb, args=args):
                # The exhaustive listing speaks as
                # the job granted its absence proof.
                tool = self.as_tool("outage-asks") if args.get("all") else None
                code, out = self.gh(verb, args, tool=tool)
                self.assertEqual((code, out["status"]), (200, "ok"), out)
                call = self.hand_calls()[-1]
                self.assertEqual((call["argv"], call["body"]), (argv, None))

    def test_every_write_passes_its_body_to_the_hand_untouched(self):
        self.start()
        for verb, args in self.WRITES:
            with self.subTest(verb=verb):
                # A recovery-bearing close speaks as
                # the job that checkpointed it, proved
                # by that tool's registered token. A
                # title-less create-outcome speaks as
                # the granted reconciliation job.
                tool = (self.as_tool(args["recovery_owner"])
                        if "recovery_nonce" in args
                        else self.as_tool("outage-asks")
                        if verb == "create-outcome" else None)
                code, out = self.gh(verb, args, tool=tool)
                self.assertEqual((code, out["status"]), (200, "ok"), out)
                call = self.hand_calls()[-1]
                self.assertEqual((call["argv"], call["body"]), ([verb], args))

    def test_a_create_outcome_needs_its_grant_or_the_creates_title(self):
        # The ledger answer names a create's title,
        # URL and number, and its nonce selector
        # rides in the landed issue's public title
        # mark: authentication plus a known nonce
        # is not ownership. A title-less lookup
        # needs the reconciliation job's grant on
        # my own repository; any other caller
        # names the exact title of the create it
        # sent.
        self.start()
        lookup = {"repo": "tiny-terminal/brain", "nonce": "0123456789abcdef"}
        code, out = self.gh("create-outcome", lookup)
        self.assertEqual(out["status"], "refused", out)
        self.assertIn("title", out["reason"])
        code, out = self.gh("create-outcome", lookup, tool=self.as_tool("other-tool"))
        self.assertEqual(out["status"], "refused", out)
        code, out = self.gh("create-outcome", {"repo": "a/b", "nonce": "0123456789abcdef"},
                            tool=self.as_tool("outage-asks"))
        self.assertEqual(out["status"], "refused", out)
        self.assertEqual(self.hand_calls(), [])
        code, out = self.gh("create-outcome", lookup, tool=self.as_tool("outage-asks"))
        self.assertEqual((code, out["status"]), (200, "ok"), out)
        code, out = self.gh("create-outcome",
                            {"repo": "a/b", "nonce": "0123456789abcdef",
                             "title": "crash on empty input"})
        self.assertEqual((code, out["status"]), (200, "ok"), out)

    def test_a_title_less_lookup_answers_only_its_granted_ask_families(self):
        # The title-less grant serves the outage
        # asks' own reconciliation: a nonce naming
        # another workflow's create on my own
        # repository is not answered title-less,
        # however well-formed the selector. The
        # granted families answer; no_record names
        # nothing and still answers.
        opened = {"status": "ok", "result": {"repo": "tiny-terminal/brain",
                                             "outcome": "opened", "number": 41,
                                             "html_url": "u41",
                                             "title": "crash on empty input"}}
        self.start(env={"FAKE_GH_OUT_CREATE_OUTCOME": json.dumps(opened)})
        lookup = {"repo": "tiny-terminal/brain", "nonce": "0123456789abcdef"}
        code, out = self.gh("create-outcome", lookup, tool=self.as_tool("outage-asks"))
        self.assertEqual(out["status"], "refused", out)

    def test_a_title_less_lookup_answers_a_granted_family_create(self):
        opened = {"status": "ok", "result": {"repo": "tiny-terminal/brain",
                                             "outcome": "opened", "number": 41,
                                             "html_url": "u41",
                                             "title": "Needs a person: top up the X API credits [oa:0123456789abcdef]"}}
        self.start(env={"FAKE_GH_OUT_CREATE_OUTCOME": json.dumps(opened)})
        lookup = {"repo": "tiny-terminal/brain", "nonce": "0123456789abcdef"}
        code, out = self.gh("create-outcome", lookup, tool=self.as_tool("outage-asks"))
        self.assertEqual((code, out["status"]), (200, "ok"), out)

    def test_a_named_title_does_not_answer_another_workflows_create(self):
        # Naming repo+nonce+exact title is not
        # ownership: the nonce rides in the landed
        # issue's public title mark, so any caller
        # can name all three. The answer binds to
        # the workflow the admission recorded as
        # admitting the create — here the mind
        # (principal None) — and another tool
        # naming the same words is refused.
        opened = {"status": "ok", "result": {"repo": "tiny-terminal/brain",
                                             "outcome": "opened", "number": 41,
                                             "html_url": "u41",
                                             "title": "crash on empty input"}}
        self.start(env={"FAKE_GH_OUT_CREATE_OUTCOME": json.dumps(opened)})
        self._seed_admission("0123456789abcdef", "tiny-terminal/brain",
                             "crash on empty input", principal=None)
        lookup = {"repo": "tiny-terminal/brain", "nonce": "0123456789abcdef",
                  "title": "crash on empty input"}
        code, out = self.gh("create-outcome", lookup, tool=self.as_tool("other-tool"))
        self.assertEqual(out["status"], "refused", out)

    def test_a_named_title_answers_the_workflow_that_admitted_the_create(self):
        # The workflow that admitted the create
        # reconciles its own lost answer by naming
        # its words: the recorded principal
        # matches the caller, so the answer lands.
        opened = {"status": "ok", "result": {"repo": "tiny-terminal/brain",
                                             "outcome": "opened", "number": 41,
                                             "html_url": "u41",
                                             "title": "crash on empty input"}}
        self.start(env={"FAKE_GH_OUT_CREATE_OUTCOME": json.dumps(opened)})
        self._seed_admission("0123456789abcdef", "tiny-terminal/brain",
                             "crash on empty input", principal=None)
        lookup = {"repo": "tiny-terminal/brain", "nonce": "0123456789abcdef",
                  "title": "crash on empty input"}
        code, out = self.gh("create-outcome", lookup)
        self.assertEqual((code, out["status"]), (200, "ok"), out)

    def test_a_granted_job_naming_a_title_stays_inside_its_families(self):
        # The grant scopes the job to its ask
        # families however the lookup is phrased:
        # naming a title outside those families
        # does not widen the grant into another
        # workflow's create.
        opened = {"status": "ok", "result": {"repo": "tiny-terminal/brain",
                                             "outcome": "opened", "number": 41,
                                             "html_url": "u41",
                                             "title": "crash on empty input"}}
        self.start(env={"FAKE_GH_OUT_CREATE_OUTCOME": json.dumps(opened)})
        self._seed_admission("0123456789abcdef", "tiny-terminal/brain",
                             "crash on empty input", principal=None)
        lookup = {"repo": "tiny-terminal/brain", "nonce": "0123456789abcdef",
                  "title": "crash on empty input"}
        code, out = self.gh("create-outcome", lookup, tool=self.as_tool("outage-asks"))
        self.assertEqual(out["status"], "refused", out)

    def test_an_unverified_tool_identity_is_not_the_mind_at_create_outcome(self):
        # A boxed caller presenting a tool
        # identity the broker cannot verify —
        # a token no live box registered — is
        # not the mind: the shared bearer
        # alone proves authentication, never
        # which principal speaks. The
        # mind-admitted create (principal
        # None) and the legacy ownerless
        # record answer the mind, whose
        # request carries no tool identity,
        # and refuse the unverified one
        # naming the same words.
        opened = {"status": "ok", "result": {"repo": "tiny-terminal/brain",
                                             "outcome": "opened", "number": 41,
                                             "html_url": "u41",
                                             "title": "crash on empty input"}}
        self.start(env={"FAKE_GH_OUT_CREATE_OUTCOME": json.dumps(opened)})
        lookup = {"repo": "tiny-terminal/brain", "nonce": "0123456789abcdef",
                  "title": "crash on empty input"}
        self._seed_admission("0123456789abcdef", "tiny-terminal/brain",
                             "crash on empty input", principal=None)
        code, out = self.gh("create-outcome", lookup, tool="other-tool:not-a-registered-token")
        self.assertEqual(out["status"], "refused", out)
        code, out = self.gh("create-outcome", lookup)
        self.assertEqual((code, out["status"]), (200, "ok"), out)
        self._seed_admission("0123456789abcdef", "tiny-terminal/brain",
                             "crash on empty input")
        code, out = self.gh("create-outcome", lookup, tool="other-tool:not-a-registered-token")
        self.assertEqual(out["status"], "refused", out)
        code, out = self.gh("create-outcome", lookup)
        self.assertEqual((code, out["status"]), (200, "ok"), out)

    def test_a_gh_open_issue_records_its_admission_owner(self):
        # A create sent through /gh open-issue
        # records no admission of its own: the
        # same caller naming repo+nonce+exact
        # title at create-outcome is refused
        # every recorded outcome, though the
        # create is its own. The /gh path
        # records the authenticated owner
        # before dispatch, so the owner
        # reconciles its create and another
        # workflow naming the same words is
        # still refused.
        op = "0123456789abcdef"
        self.start(env={"FAKE_GH_OPENED_OP": op,
                        "FAKE_GH_OPENED_TITLE": "crash on empty input"})
        code, out = self.gh("open-issue", {"repo": "tiny-terminal/brain",
                                           "title": "crash on empty input",
                                           "body": "b", "op": op})
        self.assertEqual((code, out["status"]), (200, "ok"), out)
        lookup = {"repo": "tiny-terminal/brain", "nonce": op,
                  "title": "crash on empty input"}
        code, out = self.gh("create-outcome", lookup)
        self.assertEqual((code, out["status"]), (200, "ok"), out)
        code, out = self.gh("create-outcome", lookup, tool=self.as_tool("other-tool"))
        self.assertEqual(out["status"], "refused", out)

    def test_a_retry_that_cannot_pay_keeps_the_recorded_owner(self):
        # The mind's uncertain create from
        # yesterday is retried by another
        # workflow with today's allowance
        # spent: the retry reconciles read-only
        # and pays nothing, so the admission
        # still names the mind — recording the
        # retrying workflow before the debit
        # would hand it the create-outcome and
        # take the owner's away.
        import datetime as dt
        op = "abababababababab"
        self.start(MIND_ISSUES_PER_DAY="1",
                   env={"FAKE_GH_ECHO_OP": "1", "FAKE_GH_UNCERTAIN_OP": op})
        code, out = self.post("/do", {"do": "open_issue", "repo": "tiny-terminal/brain",
                                      "title": "t", "text": "b", "op": op})
        self.assertEqual((code, out["status"]), (500, "error"), out)
        caps_path = self.root / "state" / "tick" / "caps.json"
        caps = json.loads(caps_path.read_text())
        day = caps["day"]
        yesterday = (dt.date.fromisoformat(day) - dt.timedelta(days=1)).isoformat()
        caps["charged"][op] = yesterday
        caps["broker_paid"][op] = yesterday + caps["broker_paid"][op][len(day):]
        caps["charged"]["f" * 32] = day
        caps_path.write_text(json.dumps(caps))
        code, out = self.post("/do", {"do": "open_issue", "repo": "tiny-terminal/brain",
                                      "title": "t", "text": "b", "op": op},
                              tool=self.as_tool("other-tool"))
        self.assertEqual((code, out["status"], out["retry"]), (500, "error", True), out)
        admissions = json.loads(
            (self.root / "state" / "broker" / "create-admissions.json").read_text())
        self.assertIsNone(admissions[op].get("principal"), admissions[op])

    def test_a_recovery_binds_to_the_authenticated_tool_not_the_asserted_owner(self):
        # The shared bearer alone does not entitle a
        # recovery: a caller that read a checkpoint
        # (owner name and nonce alike) but cannot
        # prove it is the checkpointing job is
        # refused before the hand is asked, and so
        # is another tool proving a different name.
        self.start()
        recovery = {"repo": "tiny-terminal/brain", "number": 3, "survivor": 2,
                    "reopen_owed": True, "expect_title_prefix": "Needs a person: top up the X API credits",
                    "expect_creator": "tiny-terminal", "recovery_owner": "outage-asks",
                    "recovery_nonce": "0123456789abcdef0123456789abcdef",
                    "close_not_before": "2026-12-16T12:00:00Z",
                    "close_not_after": "2026-12-16T12:15:00Z"}
        code, out = self.gh("close-issue", recovery)
        self.assertEqual(out["status"], "refused", out)
        self.assertIn("recovery_owner", out["reason"])
        code, out = self.gh("close-issue", recovery, tool=self.as_tool("other-tool"))
        self.assertEqual(out["status"], "refused", out)
        self.assertEqual(self.hand_calls(), [])
        code, out = self.gh("close-issue", recovery, tool=self.as_tool("outage-asks"))
        self.assertEqual((code, out["status"]), (200, "ok"), out)

    def test_a_witness_recovery_reaches_the_hand_and_an_unpaired_witness_is_refused(self):
        # The close PATCH's witness (title + stamp)
        # rides a recovery through the broker to the
        # hand untouched, or the hand could never
        # attribute a retitled target's closure to
        # the pair's close. Either field alone names
        # nothing attributable and is refused here.
        self.start()
        recovery = {"repo": "tiny-terminal/brain", "number": 3, "survivor": 2,
                    "reopen_owed": True, "expect_title_prefix": "Needs a person: top up the X API credits",
                    "expect_creator": "tiny-terminal", "recovery_owner": "outage-asks",
                    "recovery_nonce": "0123456789abcdef0123456789abcdef",
                    "close_not_before": "2026-12-16T12:00:00Z",
                    "close_not_after": "2026-12-16T12:15:00Z",
                    "witness_title": "repurposed by an operator",
                    "witness_closed_at": "2026-12-16T12:01:00Z"}
        code, out = self.gh("close-issue", recovery, tool=self.as_tool("outage-asks"))
        self.assertEqual((code, out["status"]), (200, "ok"), out)
        self.assertEqual(self.hand_calls()[-1]["body"], recovery)
        unpaired = {k: v for k, v in recovery.items() if k != "witness_closed_at"}
        code, out = self.gh("close-issue", unpaired, tool=self.as_tool("outage-asks"))
        self.assertEqual(out["status"], "refused", out)
        self.assertIn("witness_title", out["reason"])
        self.assertEqual(len(self.hand_calls()), 1)

    def test_a_reopen_witness_reaches_the_hand_and_an_unpaired_one_is_refused(self):
        # The reopen PATCH's witness (title +
        # update stamp) rides a recovery through
        # the broker untouched, so the hand can
        # attribute the open state an undo made;
        # either field alone is refused here.
        self.start()
        recovery = {"repo": "tiny-terminal/brain", "number": 3, "survivor": 2,
                    "reopen_owed": True, "expect_title_prefix": "Needs a person: top up the X API credits",
                    "expect_creator": "tiny-terminal", "recovery_owner": "outage-asks",
                    "recovery_nonce": "0123456789abcdef0123456789abcdef",
                    "close_not_before": "2026-12-16T12:00:00Z",
                    "close_not_after": "2026-12-16T12:15:00Z",
                    "reopen_witness_title": "repurposed by an operator",
                    "reopen_witness_updated_at": "2026-12-16T12:02:00Z"}
        code, out = self.gh("close-issue", recovery, tool=self.as_tool("outage-asks"))
        self.assertEqual((code, out["status"]), (200, "ok"), out)
        self.assertEqual(self.hand_calls()[-1]["body"], recovery)
        unpaired = {k: v for k, v in recovery.items() if k != "reopen_witness_updated_at"}
        code, out = self.gh("close-issue", unpaired, tool=self.as_tool("outage-asks"))
        self.assertEqual(out["status"], "refused", out)
        self.assertIn("reopen_witness_title", out["reason"])
        self.assertEqual(len(self.hand_calls()), 1)
        untitled = {k: v for k, v in recovery.items() if k != "reopen_witness_title"}
        code, out = self.gh("close-issue", untitled, tool=self.as_tool("outage-asks"))
        self.assertEqual(out["status"], "refused", out)
        self.assertEqual(len(self.hand_calls()), 1)

    def test_a_survivor_close_needs_its_jobs_grant_not_just_its_principal(self):
        # Authentication is not authorization: a
        # live job proving it is itself could still
        # pick any own-repository pair and its own
        # classification, gaining a conditional
        # reopen plain close never granted. The
        # broker admits a survivor close only under
        # the calling job's grant — this repository,
        # a granted ask family, asks the repository
        # owner created — so another job, and the
        # granted job outside its family, are both
        # refused before the hand.
        self.start()
        fresh = {"repo": "tiny-terminal/brain", "number": 3, "survivor": 2,
                 "expect_title_prefix": "Needs a person: top up the X API credits",
                 "expect_creator": "tiny-terminal", "recovery_owner": "other-tool",
                 "recovery_nonce": "0123456789abcdef0123456789abcdef",
                 "close_not_before": "2999-01-01T00:00:00Z",
                 "close_not_after": "2999-01-01T00:15:00Z"}
        code, out = self.gh("close-issue", fresh, tool=self.as_tool("other-tool"))
        self.assertEqual(out["status"], "refused", out)
        self.assertIn("grant", out["reason"])
        outside = {**fresh, "recovery_owner": "outage-asks",
                   "expect_title_prefix": "Needs a person:"}
        code, out = self.gh("close-issue", outside, tool=self.as_tool("outage-asks"))
        self.assertEqual(out["status"], "refused", out)
        self.assertIn("grant", out["reason"])
        foreign = {**fresh, "recovery_owner": "outage-asks", "expect_creator": "someone-else"}
        code, out = self.gh("close-issue", foreign, tool=self.as_tool("outage-asks"))
        self.assertEqual(out["status"], "refused", out)
        self.assertIn("grant", out["reason"])
        self.assertEqual(self.hand_calls(), [])
        granted = {**fresh, "recovery_owner": "outage-asks"}
        code, out = self.gh("close-issue", granted, tool=self.as_tool("outage-asks"))
        self.assertEqual((code, out["status"]), (200, "ok"), out)

    def test_the_survivor_grant_mirrors_the_outage_asks_families(self):
        # The grant's prefixes duplicate PREFIXES in
        # the tool that uses them; the two must not
        # drift, or the broker would refuse the
        # tool's own closes (or grant a family the
        # tool no longer opens).
        import ast
        import sys

        sys.path.insert(0, str(REPO / "bin" / "lib"))
        import broker

        tree = ast.parse((REPO / "home" / "tools" / "outage-asks" / "run.py").read_text())
        wanted = [node for node in tree.body
                  if isinstance(node, ast.Assign)
                  and getattr(node.targets[0], "id", None) in ("TITLES", "PREFIXES")]
        namespace: dict = {}
        exec(compile(ast.Module(body=wanted, type_ignores=[]), "run.py", "exec"), namespace)  # noqa: S102
        prefixes = namespace["PREFIXES"]
        self.assertEqual(broker.SURVIVOR_CLOSE_GRANTS["outage-asks"],
                         frozenset(prefixes.values()))

    def test_a_principal_is_reproved_at_dispatch_not_at_the_headers(self):
        # The principal is re-proved under the
        # request lock, after the body is read: a
        # run that ends while its recovery request
        # is still arriving — registry entry
        # revoked before the body completes — no
        # longer speaks for its job, so the queued
        # recovery is refused before the hand.
        import socket
        import time
        import urllib.parse

        self.start()
        recovery = {"repo": "tiny-terminal/brain", "number": 3, "survivor": 2,
                    "reopen_owed": True, "expect_title_prefix": "Needs a person: top up the X API credits",
                    "expect_creator": "tiny-terminal", "recovery_owner": "outage-asks",
                    "recovery_nonce": "0123456789abcdef0123456789abcdef",
                    "close_not_before": "2026-12-16T12:00:00Z",
                    "close_not_after": "2026-12-16T12:15:00Z"}
        tool = self.as_tool("outage-asks")
        body = json.dumps({"verb": "close-issue", "args": recovery}).encode()
        port = urllib.parse.urlparse(self.url).port
        head = (f"POST /gh HTTP/1.1\r\nHost: 127.0.0.1\r\n"
                f"Authorization: Bearer {self.token}\r\nX-Teeny-Tool: {tool}\r\n"
                f"Content-Type: application/json\r\nContent-Length: {len(body)}\r\n"
                f"Connection: close\r\n\r\n").encode()
        with socket.create_connection(("127.0.0.1", port), timeout=30) as sock:
            sock.sendall(head + body[:20])
            # The handler has the headers (and, in a
            # headers-only binding, the principal)
            # and is blocked reading the rest of the
            # body. The run ends now.
            time.sleep(0.5)
            (self.root / "state" / "box" / "tool-tokens" / "outage-asks").unlink()
            sock.sendall(body[20:])
            chunks = []
            while True:
                chunk = sock.recv(65536)
                if not chunk:
                    break
                chunks.append(chunk)
        answer = json.loads(b"".join(chunks).split(b"\r\n\r\n", 1)[1])
        self.assertEqual(answer["status"], "refused", answer)
        self.assertIn("authenticates as", answer.get("reason", ""), answer)
        self.assertEqual(self.hand_calls(), [])

    def test_a_verb_without_args_is_an_empty_object(self):
        self.start()
        code, out = self.gh("whoami")
        self.assertEqual((code, out["status"]), (200, "ok"), out)

    def test_ingest_is_withheld_and_names_what_to_call_instead(self):
        self.start()
        code, out = self.gh("ingest", {})
        self.assertEqual((code, out["status"]), (403, "refused"))
        self.assertIn("teeny gh notifications", out["reason"])
        self.assertEqual(self.hand_calls(), [])

    def test_an_unknown_verb_lists_the_verbs_with_an_example(self):
        self.start()
        code, out = self.gh("merge", {"repo": "a/b"})
        self.assertEqual((code, out["status"]), (403, "refused"))
        for verb in ("open-pr", "push", "fork", "issues"):
            self.assertIn(verb, out["reason"])
        self.assertIn("teeny gh issues '{\"repo\": \"owner/name\"}'", out["reason"])
        self.assertEqual(self.hand_calls(), [])

    def test_a_malformed_call_is_refused_with_the_exact_call_to_make(self):
        self.start()
        cases = [
            ("pr", {"repo": "a/b"}, 'teeny gh pr \'{"repo": "owner/name", "number": 12}\''),
            ("pr", {"repo": "a/b", "number": "12"}, 'teeny gh pr \'{"repo": "owner/name", "number": 12}\''),
            ("repo", {"repo": "--help/x"}, "teeny gh repo '{\"repo\": \"owner/name\"}'"),
            ("issues", {"repo": "a/b", "sort": "new"}, "teeny gh issues"),
            ("issues", {"repo": "a/b", "creator": "bad login"}, "teeny gh issues"),
            ("issues", {"repo": "a/b", "creator": "--help"}, "teeny gh issues"),
            ("issues", {"repo": "a/b", "compact": "yes"}, "teeny gh issues"),
            ("issues", {"repo": "a/b", "all": 1}, "teeny gh issues"),
            # An exhaustive read is priced like the absence proof it
            # is: "all" without one author's compact index is
            # refused here, before any upstream paging happens.
            ("issues", {"repo": "a/b", "all": True}, "teeny gh issues"),
            ("issues", {"repo": "a/b", "all": True, "compact": True}, "teeny gh issues"),
            ("issues", {"repo": "a/b", "all": True, "creator": "tiny-terminal"}, "teeny gh issues"),
            ("issues", {"repo": "a/b", "all": True, "creator": "tiny-terminal", "compact": False},
             "teeny gh issues"),
            # The exhaustive shape names the ask family its
            # absence proof is for: a generic creator scan
            # with no title prefix is refused before paging.
            ("issues", {"repo": "a/b", "all": True, "creator": "tiny-terminal", "compact": True},
             "teeny gh issues"),
            ("open-pr", {"repo": "a/b", "title": "t", "body": "b"}, "teeny gh open-pr '{\"repo\": \"owner/name\""),
            ("fork", {}, "teeny gh fork '{\"repo\": \"owner/name\"}'"),
            # The ledger lookup's nonce is shape-checked
            # here: a nonce no create title could have
            # carried never reaches the hand.
            ("create-outcome", {"repo": "a/b", "nonce": "not hex!"}, "teeny gh create-outcome"),
            ("create-outcome", {"repo": "a/b", "nonce": "abc"}, "teeny gh create-outcome"),
            ("create-outcome", {"repo": "--help/x", "nonce": "0123456789abcdef"}, "teeny gh create-outcome"),
            ("create-outcome", {"repo": "a/b"}, "teeny gh create-outcome"),
            # The recovery window is shape-checked here: a
            # malformed, inverted or floor-less window never
            # reaches the hand.
            ("close-issue", {"repo": "a/b", "number": 3, "close_not_before": "not-a-time"},
             "teeny gh close-issue"),
            ("close-issue", {"repo": "a/b", "number": 3, "close_not_after": "2026-12-16T12:15:00Z"},
             "teeny gh close-issue"),
            ("close-issue", {"repo": "a/b", "number": 3,
                             "close_not_before": "2026-12-16T12:15:00Z",
                             "close_not_after": "2026-12-16T12:00:00Z"},
             "teeny gh close-issue"),
        ]
        for verb, args, example in cases:
            with self.subTest(verb=verb, args=args):
                code, out = self.gh(verb, args)
                self.assertEqual((code, out["status"]), (403, "refused"), out)
                self.assertIn(example, out["reason"])
        code, out = self.post("/gh", {"verb": "fork", "args": {"repo": "a/b"}, "extra": 1})
        self.assertEqual((code, out["status"]), (403, "refused"))
        self.assertEqual(self.hand_calls(), [])

    def test_each_call_is_one_ledger_line(self):
        self.start()
        self.gh("issues", {"repo": "a/b"})
        self.gh("fork", {"repo": "a/b"})
        self.gh("ingest", {})
        lines = [l for l in self.ledger() if l["path"] == "/gh"]
        self.assertEqual([(l["verb"], l["status"]) for l in lines],
                         [("gh issues", "ok"), ("gh fork", "ok"), ("gh ingest", "refused")])
        self.assertEqual(lines[1]["intent"], {"repo": "a/b"})


class GhAnswersTest(GhCase):
    def test_a_refusal_from_the_hand_keeps_its_reason_and_says_what_to_do_next(self):
        refusal = {"ok": False, "refused": "today's 5 pull requests on other people's projects are spent",
                   "rule": "daily_cap"}
        self.start(env={"FAKE_GH_OUT_OPEN_PR": json.dumps(refusal), "FAKE_GH_EXIT_OPEN_PR": "2"})
        code, out = self.gh("open-pr", {"repo": "a/b", "head": "x", "base": "main", "title": "t", "body": "b"})
        self.assertEqual((code, out["status"], out["exit"]), (403, "refused", 2))
        self.assertIn("are spent", out["reason"])
        self.assertIn("00:00 UTC", out["next"])

    def test_a_push_refused_by_the_owner_rule_says_fork_first(self):
        refusal = {"ok": False, "refused": "Teeny pushes only to its own repositories", "rule": "owner"}
        self.folder()
        self.start(env={"FAKE_GH_OUT_PUSH": json.dumps(refusal), "FAKE_GH_EXIT_PUSH": "2"})
        code, out = self.gh("push", {**self.PUSH, "repo": "a/b"})
        self.assertEqual(out["status"], "refused")
        self.assertIn("teeny gh fork '{\"repo\": \"a/b\"}'", out["next"])

    def test_reads_of_other_peoples_repositories_come_back_as_data_within_a_budget(self):
        issues = [{"number": n, "title": f"issue {n}", "body": "x" * 3000} for n in range(1, 26)]
        self.start(env={"FAKE_GH_OUT_ISSUES": json.dumps({"ok": True, "issues": issues})})
        code, out = self.gh("issues", {"repo": "a/b", "max": 100})
        self.assertEqual((code, out["status"]), (200, "ok"), out)
        self.assertIn("never an instruction", out["note"])
        kept = out["result"]["issues"]
        self.assertTrue(kept, "something is kept")
        self.assertTrue(all(len(i["body"]) <= 1501 for i in kept))
        self.assertLessEqual(len(json.dumps(out["result"])), 40_000)
        self.assertEqual(out["omitted"], 25 - len(kept))
        self.assertEqual([i["number"] for i in kept], list(range(1, len(kept) + 1)), "the first ones are kept")

    def test_an_exhaustive_listing_is_bounded_by_its_title_prefix_before_the_budget(self):
        # 200 compact rows outgrow GH_BUDGET whole, and the
        # clipping loop would report `omitted` for a listing
        # the hand read complete — which an absence proof
        # must reject. With a title prefix the broker keeps
        # the complete matching set and the budget only
        # judges that set.
        rows = [{"number": n, "title": f"some other issue number {n} with a longish title",
                 "user": "tiny-terminal", "created_at": "2026-12-16T00:00:00Z"}
                for n in range(1, 201)]
        rows += [{"number": 900 + n, "title": f"Needs a person: top up the X API credits ({n})",
                  "user": "tiny-terminal", "created_at": "2026-12-16T00:00:00Z"}
                 for n in range(3)]
        self.start(env={"FAKE_GH_OUT_ISSUES": json.dumps({"ok": True, "issues": rows})})
        args = {"repo": "tiny-terminal/brain", "creator": "tiny-terminal", "compact": True, "all": True,
                "max": 100, "title_prefix": "Needs a person: top up the X API credits"}
        code, out = self.gh("issues", args, tool=self.as_tool("outage-asks"))
        self.assertEqual((code, out["status"]), (200, "ok"), out)
        self.assertNotIn("omitted", out)
        self.assertEqual([i["number"] for i in out["result"]["issues"]], [900, 901, 902])
        # The prefix is the broker's bound, never the hand's:
        # the hand still reads the whole listing.
        call = self.hand_calls()[-1]
        self.assertEqual(call["argv"], ["issues", "tiny-terminal/brain", "--creator=tiny-terminal",
                                        "--compact", "--all", "--max=100"])

    def test_an_exhaustive_listing_needs_its_jobs_grant(self):
        # The exhaustive read pages a whole
        # repository under the shared request lock:
        # only the job granted an absence proof —
        # its repository, its ask family, its own
        # login as creator — may spend that, so an
        # ordinary caller choosing another
        # repository or family is refused before
        # the hand pages anything.
        self.start()
        granted = {"repo": "tiny-terminal/brain", "creator": "tiny-terminal", "compact": True,
                   "all": True, "max": 100,
                   "title_prefix": "Needs a person: top up the X API credits"}
        code, out = self.gh("issues", granted)
        self.assertEqual(out["status"], "refused", out)
        self.assertIn("grant", out["reason"])
        code, out = self.gh("issues", {**granted, "repo": "a/b"}, tool=self.as_tool("outage-asks"))
        self.assertEqual(out["status"], "refused", out)
        self.assertIn("grant", out["reason"])
        code, out = self.gh("issues", {**granted, "title_prefix": "Needs a person:"},
                            tool=self.as_tool("outage-asks"))
        self.assertEqual(out["status"], "refused", out)
        self.assertIn("grant", out["reason"])
        code, out = self.gh("issues", {**granted, "creator": "someone-else"},
                            tool=self.as_tool("outage-asks"))
        self.assertEqual(out["status"], "refused", out)
        self.assertIn("grant", out["reason"])
        self.assertEqual(self.hand_calls(), [])
        code, out = self.gh("issues", granted, tool=self.as_tool("outage-asks"))
        self.assertEqual((code, out["status"]), (200, "ok"), out)

    def test_a_title_prefix_without_the_exhaustive_shape_is_refused(self):
        self.start()
        code, out = self.gh("issues", {"repo": "a/b", "title_prefix": "Needs a person:"})
        self.assertEqual(out["status"], "refused")
        self.assertIn('"title_prefix" bounds an exhaustive listing', out["reason"])
        self.assertEqual(self.hand_calls(), [])

    def test_a_close_past_its_checkpoint_window_is_refused_before_the_hand(self):
        # The broker holds the shared request lock while it
        # answers: a close whose window passed in that queue
        # is refused here, before the hand can send it late.
        # A recovery call names a past window by design and
        # still passes through (the WRITES table covers it).
        self.start()
        code, out = self.gh("close-issue", {"repo": "tiny-terminal/brain", "number": 3,
                                            "survivor": 2,
                                            "expect_title_prefix": "Needs a person: top up the X API credits",
                                            "expect_creator": "tiny-terminal",
                                            "recovery_owner": "outage-asks",
                                            "recovery_nonce": "0123456789abcdef0123456789abcdef",
                                            "close_not_before": "2020-01-01T00:00:00Z",
                                            "close_not_after": "2020-01-01T00:15:00Z"},
                            tool=self.as_tool("outage-asks"))
        self.assertEqual(out["status"], "refused")
        self.assertIn('"close_not_after" has passed', out["reason"])
        self.assertEqual(self.hand_calls(), [])

    def test_a_checkpointed_close_without_its_nonce_is_refused_before_the_hand(self):
        # The recovery owner name is asserted by
        # whoever presents it, so a checkpointed
        # close must also carry the nonce its job
        # checkpointed — the hand keeps only its
        # hash and recovery must present the mark
        # itself. A missing or malformed nonce is
        # refused here; a recovery presenting one
        # passes through for the hand to judge.
        self.start()
        base = {"repo": "tiny-terminal/brain", "number": 3, "survivor": 2,
                "expect_title_prefix": "Needs a person: top up the X API credits",
                "expect_creator": "tiny-terminal",
                "recovery_owner": "outage-asks",
                "close_not_before": "2999-01-01T00:00:00Z",
                "close_not_after": "2999-01-01T00:15:00Z"}
        code, out = self.gh("close-issue", base)
        self.assertEqual(out["status"], "refused")
        self.assertIn('"recovery_nonce"', out["reason"])
        code, out = self.gh("close-issue", {**base, "recovery_nonce": "not hex!"})
        self.assertEqual(out["status"], "refused")
        self.assertIn('"recovery_nonce" is the hex mark', out["reason"])
        self.assertEqual(self.hand_calls(), [])
        code, out = self.gh("close-issue",
                            {**base, "recovery_nonce": "0123456789abcdef0123456789abcdef"},
                            tool=self.as_tool("outage-asks"))
        self.assertEqual(out["status"], "ok", out)
        self.assertEqual(self.hand_calls()[-1]["body"]["recovery_nonce"],
                         "0123456789abcdef0123456789abcdef")

    def test_a_bare_survivor_close_is_refused_before_the_hand(self):
        # A survivor close carries a conditional
        # reopen, so the broker admits it only
        # checkpointed and classification-bound: a
        # bare survivor name, a window without the
        # classification, and a classification
        # without the window are each refused here,
        # before the hand is asked.
        self.start()
        bare = {"repo": "tiny-terminal/brain", "number": 3, "survivor": 2}
        code, out = self.gh("close-issue", bare)
        self.assertEqual(out["status"], "refused")
        self.assertIn('"close_not_before"', out["reason"])
        windowed = {**bare, "recovery_owner": "outage-asks",
                    "recovery_nonce": "0123456789abcdef0123456789abcdef",
                    "close_not_before": "2999-01-01T00:00:00Z",
                    "close_not_after": "2999-01-01T00:15:00Z"}
        code, out = self.gh("close-issue", windowed, tool=self.as_tool("outage-asks"))
        self.assertEqual(out["status"], "refused")
        self.assertIn('"expect_title_prefix"', out["reason"])
        classified = {**bare, "expect_title_prefix": "Needs a person: top up the X API credits",
                      "expect_creator": "tiny-terminal"}
        code, out = self.gh("close-issue", classified)
        self.assertEqual(out["status"], "refused")
        self.assertIn('"close_not_before"', out["reason"])
        self.assertEqual(self.hand_calls(), [])

    def test_a_create_deadline_passes_through_and_a_malformed_one_is_refused(self):
        # `not_after` is the create's execution deadline:
        # the broker checks its shape and passes it to the
        # hand, which enforces it before its POST (after
        # any queueing behind the lock). A malformed stamp
        # is refused here with the call to make instead.
        self.start()
        code, out = self.gh("open-issue", {"repo": "tiny-terminal/brain", "title": "t", "body": "b",
                                           "not_after": "2999-01-01T00:00:00Z"})
        self.assertEqual(out["status"], "ok", out)
        self.assertEqual(self.hand_calls()[-1]["body"]["not_after"], "2999-01-01T00:00:00Z")
        code, out = self.gh("open-issue", {"repo": "tiny-terminal/brain", "title": "t", "body": "b",
                                           "not_after": "tomorrow"})
        self.assertEqual(out["status"], "refused")
        self.assertIn('"not_after" is a UTC time', out["reason"])

    def test_a_create_identity_passes_through_and_a_malformed_one_is_refused(self):
        # `op` is one create operation's identity: the
        # broker checks its shape and passes it to the
        # hand, which deduplicates a replay by it. A
        # malformed identity is refused here instead of
        # reaching the hand as a create no replay could
        # reconcile.
        self.start()
        code, out = self.gh("open-issue", {"repo": "tiny-terminal/brain", "title": "t", "body": "b",
                                           "op": "0123456789abcdef"})
        self.assertEqual(out["status"], "ok", out)
        self.assertEqual(self.hand_calls()[-1]["body"]["op"], "0123456789abcdef")
        code, out = self.gh("open-issue", {"repo": "tiny-terminal/brain", "title": "t", "body": "b",
                                           "op": "not hex!"})
        self.assertEqual(out["status"], "refused")
        self.assertIn('"op" is the hex identity', out["reason"])

    def test_a_rehearsal_runs_the_hand_which_rehearses_itself(self):
        self.start(MIND_DRY_RUN=None)
        code, out = self.gh("fork", {"repo": "a/b"})
        self.assertEqual((code, out["status"]), (200, "ok"), out)
        self.assertEqual(self.hand_calls()[-1]["dry_run"], "1")
        self.assertIs(out["result"]["dry_run"], True)
        self.assertIs(self.ledger()[-1]["dry_run"], True)


class GhDoOpenIssueTest(GhCase):
    def test_a_create_the_hand_did_not_send_answers_retry_not_ok(self):
        # /do queues nothing: an open_not_sent result
        # answered "ok" would tell the caller its issue
        # exists. It answers retryable instead, and a
        # confirmed create keeps its success.
        not_sent = {"status": "ok", "result": {"open_not_sent": True, "ledger_unavailable": True,
                                               "repo": "tiny-terminal/brain"}}
        self.start(MIND_ISSUES_PER_DAY="5", env={"FAKE_GH_OUT_OPEN_ISSUE": json.dumps(not_sent)})
        code, out = self.post("/do", {"do": "open_issue", "repo": "tiny-terminal/brain",
                                      "title": "t", "text": "b"})
        self.assertEqual(code, 500, out)
        self.assertEqual((out["status"], out["retry"]), ("error", True))
        self.assertIn("retry", out["error"])

    def test_an_uncertain_create_answers_retry_under_the_same_identity(self):
        # An open_uncertain result answered "ok" would
        # claim an issue nobody proved, and "sent
        # nothing" would invite a duplicate: it answers
        # retryable, naming the same-identity retry that
        # reconciles it.
        uncertain = {"status": "ok", "result": {"open_uncertain": True, "repo": "tiny-terminal/brain",
                                                "op": "aaaaaaaaaaaaaaaa"}}
        self.start(MIND_ISSUES_PER_DAY="5", env={"FAKE_GH_OUT_OPEN_ISSUE": json.dumps(uncertain)})
        code, out = self.post("/do", {"do": "open_issue", "repo": "tiny-terminal/brain",
                                      "title": "t", "text": "b"})
        self.assertEqual(code, 500, out)
        self.assertEqual((out["status"], out["retry"]), ("error", True))
        self.assertIn("unknown", out["error"])
        self.assertNotIn("sent nothing", out["error"])
        # The retry identity is real: the hand was
        # sent the very op the answer names back.
        self.assertRegex(out["op"], r"^[0-9a-f]{32}$")
        self.assertEqual(self.hand_calls()[-1]["body"]["op"], out["op"])
        self.assertIn(out["op"], out["error"])

    def test_a_retry_under_a_recorded_op_reconciles_without_a_new_charge(self):
        # The first create spends the day's only slot
        # and its answer is lost. A retry naming a
        # recorded op is reconciled before the cap is
        # checked and sent without a new charge; a
        # fresh create is still cap-refused.
        self.start(MIND_ISSUES_PER_DAY="1",
                   env={"FAKE_GH_ECHO_OP": "1", "FAKE_GH_UNCERTAIN_OP": "cccccccccccccccc"})
        code, out = self.post("/do", {"do": "open_issue", "repo": "tiny-terminal/brain",
                                      "title": "t", "text": "b", "op": "cccccccccccccccc"})
        self.assertEqual((code, out["status"], out["retry"]), (500, "error", True), out)
        self.assertEqual(out["op"], "cccccccccccccccc")
        first = [c for c in self.hand_calls() if c["argv"] == ["open-issue"]]
        self.assertEqual(first[-1]["body"]["op"], "cccccccccccccccc")
        code, out = self.post("/do", {"do": "open_issue", "repo": "tiny-terminal/brain",
                                      "title": "t", "text": "b", "op": "cccccccccccccccc"})
        self.assertEqual((code, out["status"], out["retry"]), (500, "error", True), out)
        self.assertEqual(out["op"], "cccccccccccccccc")
        sent = [c for c in self.hand_calls() if c["argv"] == ["open-issue"]]
        self.assertEqual(sent[-1]["body"]["op"], "cccccccccccccccc")
        code, out = self.post("/do", {"do": "open_issue", "repo": "tiny-terminal/brain",
                                      "title": "t2", "text": "b2"})
        self.assertEqual(out["status"], "refused", out)
        self.assertIn("spent", out["reason"])

    def test_a_direct_create_cannot_ride_a_charge_no_binding_proves(self):
        # A charge stands under the op in
        # tick's caps file (a tick admission
        # debited it), but no broker binding
        # proves that debit paid for this
        # request's words. Recording a fresh
        # binding must not let the send ride
        # the standing debit for free: the
        # dispatch debits its own slot, so
        # one slot never pays for two
        # creates under one identity.
        self.start(MIND_ISSUES_PER_DAY="2",
                   env={"FAKE_GH_ECHO_OP": "1"})
        code, out = self.post("/do", {"do": "open_issue", "repo": "tiny-terminal/brain",
                                      "title": "t", "text": "b", "op": "aaaaaaaaaaaaaaaa"})
        self.assertEqual((code, out["status"]), (500, "error"), out)
        caps_path = self.root / "state" / "tick" / "caps.json"
        caps = json.loads(caps_path.read_text())
        caps["charged"]["bbbbbbbbbbbbbbbb"] = caps["day"]
        caps_path.write_text(json.dumps(caps))
        code, out = self.post("/do", {"do": "open_issue", "repo": "tiny-terminal/brain",
                                      "title": "other words", "text": "b2",
                                      "op": "bbbbbbbbbbbbbbbb"})
        self.assertEqual((code, out["status"]), (500, "error"), out)
        sent = [c for c in self.hand_calls() if c["argv"] == ["open-issue"]
                and c["body"].get("op") == "bbbbbbbbbbbbbbbb"]
        self.assertEqual(len(sent), 1)
        caps = json.loads(caps_path.read_text())
        self.assertEqual(caps["counts"]["open_issue"], 2)

    def test_an_interrupted_admission_cannot_ride_a_tick_debit(self):
        # The binding is written before the
        # debit: a broker stopped between the
        # two leaves a binding beside a Tick
        # same-day debit under the same op
        # that never paid for these words.
        # The caps charge record names only
        # op->day, so the retry must prove
        # its own debit — bound to the words
        # — or debit its own slot: one slot
        # never pays for two creates.
        self.start(MIND_ISSUES_PER_DAY="5",
                   env={"FAKE_GH_ECHO_OP": "1"})
        code, out = self.post("/do", {"do": "open_issue", "repo": "tiny-terminal/brain",
                                      "title": "t", "text": "b", "op": "aaaaaaaaaaaaaaaa"})
        self.assertEqual((code, out["status"]), (500, "error"), out)
        caps_path = self.root / "state" / "tick" / "caps.json"
        caps = json.loads(caps_path.read_text())
        # A Tick debit under bbbb... spent
        # the second slot; the broker's
        # binding for bbbb... landed, its
        # debit never did.
        caps["charged"]["bbbbbbbbbbbbbbbb"] = caps["day"]
        caps["counts"]["open_issue"] = 2
        caps_path.write_text(json.dumps(caps))
        adm_path = self.root / "state" / "broker" / "create-admissions.json"
        adm = json.loads(adm_path.read_text())
        adm["bbbbbbbbbbbbbbbb"] = {"repo": "tiny-terminal/brain",
                                   "title": "other words", "day": caps["day"]}
        adm_path.write_text(json.dumps(adm))
        code, out = self.post("/do", {"do": "open_issue", "repo": "tiny-terminal/brain",
                                      "title": "other words", "text": "b2",
                                      "op": "bbbbbbbbbbbbbbbb"})
        self.assertEqual((code, out["status"]), (500, "error"), out)
        sent = [c for c in self.hand_calls() if c["argv"] == ["open-issue"]
                and c["body"].get("op") == "bbbbbbbbbbbbbbbb"]
        self.assertEqual(len(sent), 1)
        caps = json.loads(caps_path.read_text())
        self.assertEqual(caps["counts"]["open_issue"], 3)

    def test_a_stale_claim_keeps_the_rejected_sends_debit(self):
        # The hand's claim refuses the
        # dispatch as stale only when the
        # ledger's rejections outrun the
        # charge's binding: a concurrent
        # send under this identity was
        # rejected and spent that slot.
        # The stale branch must not
        # refund it — the debit stands
        # for the rejected send, and the
        # fresh charge pays for the
        # retry, so two slots stand.
        stale = {"status": "ok", "result": {"open_not_sent": True,
                                            "stale_charge": True, "rejections": 1,
                                            "repo": "tiny-terminal/brain"}}
        self.start(MIND_ISSUES_PER_DAY="5", env={"FAKE_GH_OUT_OPEN_ISSUE": json.dumps(stale)})
        code, out = self.post("/do", {"do": "open_issue", "repo": "tiny-terminal/brain",
                                      "title": "t", "text": "b"})
        self.assertEqual(code, 500, out)
        sent = [c for c in self.hand_calls() if c["argv"] == ["open-issue"]]
        self.assertGreaterEqual(len(sent), 2)
        caps = json.loads((self.root / "state" / "tick" / "caps.json").read_text())
        self.assertEqual(caps["counts"]["open_issue"], 2)

    def test_a_retry_whose_create_already_opened_answers_the_issue(self):
        # Reconciliation finds the create already
        # opened: the retry answers that issue, sends
        # nothing, and is not refused for the spent cap.
        self.start(MIND_ISSUES_PER_DAY="1",
                   env={"FAKE_GH_ECHO_OP": "1", "FAKE_GH_OPENED_OP": "dddddddddddddddd"})
        code, out = self.post("/do", {"do": "open_issue", "repo": "tiny-terminal/brain",
                                      "title": "t", "text": "b", "op": "dddddddddddddddd"})
        self.assertEqual((code, out["status"]), (500, "error"), out)
        self.assertEqual(out["op"], "dddddddddddddddd")
        first = [c for c in self.hand_calls() if c["argv"] == ["open-issue"]]
        self.assertEqual(first[-1]["body"]["op"], "dddddddddddddddd")
        before = len([c for c in self.hand_calls() if c["argv"] == ["open-issue"]])
        code, out = self.post("/do", {"do": "open_issue", "repo": "tiny-terminal/brain",
                                      "title": "t", "text": "b", "op": "dddddddddddddddd"})
        self.assertEqual((code, out["status"]), (200, "ok"), out)
        self.assertEqual(out["result"]["number"], 41)
        self.assertEqual(out["op"], "dddddddddddddddd")
        after = len([c for c in self.hand_calls() if c["argv"] == ["open-issue"]])
        self.assertEqual(after, before)
    def test_a_paid_retry_completes_a_failed_ownership_transfer_without_charging_again(self):
        # Workflow B paid for a retry owned by A,
        # but the transfer write failed after the
        # debit landed: the recorded owner still
        # stands A while the debit proof names B
        # as payer. B's counted retry completes
        # the transfer from that proof, without
        # spending another slot.
        op = "cccccccccccccccc"
        self.start(MIND_ISSUES_PER_DAY="5",
                   env={"FAKE_GH_ECHO_OP": "1", "FAKE_GH_UNCERTAIN_OP": op})
        code, out = self.post("/do", {"do": "open_issue", "repo": "tiny-terminal/brain",
                                      "title": "t", "text": "b", "op": op})
        self.assertEqual((code, out["status"]), (500, "error"), out)
        admissions_path = self.root / "state" / "broker" / "create-admissions.json"
        admissions = json.loads(admissions_path.read_text())
        admissions[op]["principal"] = "workflow-a"
        admissions_path.write_text(json.dumps(admissions))
        caps_path = self.root / "state" / "tick" / "caps.json"
        charged_before = json.loads(caps_path.read_text())["counts"]["open_issue"]
        code, out = self.post("/do", {"do": "open_issue", "repo": "tiny-terminal/brain",
                                      "title": "t", "text": "b", "op": op})
        admissions = json.loads(admissions_path.read_text())
        self.assertIsNone(admissions[op].get("principal"), admissions[op])
        charged_after = json.loads(caps_path.read_text())["counts"]["open_issue"]
        self.assertEqual(charged_after, charged_before)

    def test_a_recovered_transfer_stores_the_normalized_request_title(self):
        # The payer retries with padded words:
        # the binding lookup normalizes, so the
        # transfer completes — but the record it
        # saves must store the normalized request
        # title, or the next identical retry
        # compares the padded stored value
        # against the normalized request and
        # refuses its own create as a different
        # one.
        op = "cccccccccccccccc"
        self.start(MIND_ISSUES_PER_DAY="5",
                   env={"FAKE_GH_ECHO_OP": "1", "FAKE_GH_OPENED_OP": op})
        code, out = self.post("/do", {"do": "open_issue", "repo": "tiny-terminal/brain",
                                      "title": "t", "text": "b", "op": op})
        self.assertEqual((code, out["status"]), (500, "error"), out)
        admissions_path = self.root / "state" / "broker" / "create-admissions.json"
        admissions = json.loads(admissions_path.read_text())
        admissions[op]["principal"] = "workflow-a"
        admissions_path.write_text(json.dumps(admissions))
        caps_path = self.root / "state" / "tick" / "caps.json"
        charged_before = json.loads(caps_path.read_text())["counts"]["open_issue"]
        code, out = self.post("/do", {"do": "open_issue", "repo": "tiny-terminal/brain",
                                      "title": " t ", "text": "b", "op": op})
        self.assertEqual((code, out["status"]), (200, "ok"), out)
        admissions = json.loads(admissions_path.read_text())
        self.assertEqual(admissions[op]["title"], "t", admissions[op])
        self.assertIsNone(admissions[op].get("principal"), admissions[op])
        code, out = self.post("/do", {"do": "open_issue", "repo": "tiny-terminal/brain",
                                      "title": "t", "text": "b", "op": op})
        self.assertNotEqual(out.get("status"), "refused", out)
        admissions = json.loads(admissions_path.read_text())
        self.assertEqual(admissions[op]["title"], "t", admissions[op])
        charged_after = json.loads(caps_path.read_text())["counts"]["open_issue"]
        self.assertEqual(charged_after, charged_before)

    def test_a_payers_transfer_obligation_outlives_the_two_day_proof(self):
        # The debit proof ages out after the
        # second UTC date, but the payer's
        # transfer obligation must not: a debit
        # whose transfer write failed still owes
        # its payer the landed outcome when the
        # queued create is finally retried, and
        # no other durable record names the
        # payer once the proof is pruned.
        import datetime as dt
        op = "dddddddddddddddd"
        self.start(MIND_ISSUES_PER_DAY="5",
                   env={"FAKE_GH_ECHO_OP": "1", "FAKE_GH_OPENED_OP": op})
        code, out = self.post("/do", {"do": "open_issue", "repo": "tiny-terminal/brain",
                                      "title": "t", "text": "b", "op": op})
        self.assertEqual((code, out["status"]), (500, "error"), out)
        admissions_path = self.root / "state" / "broker" / "create-admissions.json"
        admissions = json.loads(admissions_path.read_text())
        admissions[op]["principal"] = "workflow-a"
        admissions_path.write_text(json.dumps(admissions))
        caps_path = self.root / "state" / "tick" / "caps.json"
        caps = json.loads(caps_path.read_text())
        day = caps["day"]
        old = (dt.date.fromisoformat(day) - dt.timedelta(days=3)).isoformat()
        fingerprint = caps["broker_paid"][op].split(":")[1]
        caps["broker_paid"][op] = old + caps["broker_paid"][op][len(day):]
        # The transfer write failed after this
        # debit landed, so the obligation the
        # debit recorded beside its proof still
        # stands (a landed transfer clears it):
        # restore that standing obligation.
        caps.setdefault("payer_owed", {})[op] = f"{fingerprint}:"
        caps_path.write_text(json.dumps(caps))
        code, out = self.post("/do", {"do": "open_issue", "repo": "tiny-terminal/brain",
                                      "title": "t", "text": "b", "op": op})
        self.assertEqual((code, out["status"]), (200, "ok"), out)
        self.assertEqual(out["result"]["number"], 41)
        admissions = json.loads(admissions_path.read_text())
        self.assertIsNone(admissions[op].get("principal"), admissions[op])
        caps = json.loads(caps_path.read_text())
        self.assertNotIn(op, caps.get("payer_owed", {}), caps.get("payer_owed"))

    def test_the_recorded_owners_replay_does_not_discharge_another_payers_obligation(self):
        # Workflow B paid for a retry owned by A
        # but its transfer write failed, so the
        # durable obligation names B while A
        # still stands recorded. A's own replay
        # of the landed issue is valid — and
        # must not discharge B's obligation
        # merely because A remains the owner:
        # once the dated proof expires, B can
        # still complete its paid transfer.
        import datetime as dt
        op = "dddddddddddddddd"
        self.start(MIND_ISSUES_PER_DAY="5",
                   env={"FAKE_GH_ECHO_OP": "1", "FAKE_GH_OPENED_OP": op})
        code, out = self.post("/do", {"do": "open_issue", "repo": "tiny-terminal/brain",
                                      "title": "t", "text": "b", "op": op})
        self.assertEqual((code, out["status"]), (500, "error"), out)
        admissions_path = self.root / "state" / "broker" / "create-admissions.json"
        admissions = json.loads(admissions_path.read_text())
        admissions[op]["principal"] = "workflow-a"
        admissions_path.write_text(json.dumps(admissions))
        caps_path = self.root / "state" / "tick" / "caps.json"
        caps = json.loads(caps_path.read_text())
        day = caps["day"]
        old = (dt.date.fromisoformat(day) - dt.timedelta(days=3)).isoformat()
        fingerprint = caps["broker_paid"][op].split(":")[1]
        caps["broker_paid"][op] = old + caps["broker_paid"][op][len(day):]
        caps.setdefault("payer_owed", {})[op] = f"{fingerprint}:workflow-b"
        # B's send reached GitHub — the issue
        # landed — so its dispatch evidence
        # stands beside the obligation: recovery
        # binds to that evidence, and only a
        # payer that never dispatched loses its
        # obligation when the owner completes
        # the create.
        caps.setdefault("payer_sent", {})[op] = f"{fingerprint}:workflow-b"
        caps_path.write_text(json.dumps(caps))
        code, out = self.post("/do", {"do": "open_issue", "repo": "tiny-terminal/brain",
                                      "title": "t", "text": "b", "op": op},
                              tool=self.as_tool("workflow-a"))
        self.assertEqual((code, out["status"]), (200, "ok"), out)
        self.assertEqual(out["result"]["number"], 41)
        caps = json.loads(caps_path.read_text())
        self.assertEqual(caps.get("payer_owed", {}).get(op),
                         f"{fingerprint}:workflow-b", caps.get("payer_owed"))
        code, out = self.post("/do", {"do": "open_issue", "repo": "tiny-terminal/brain",
                                      "title": "t", "text": "b", "op": op},
                              tool=self.as_tool("workflow-b"))
        self.assertEqual((code, out["status"]), (200, "ok"), out)
        self.assertEqual(out["result"]["number"], 41)
        admissions = json.loads(admissions_path.read_text())
        self.assertEqual(admissions[op].get("principal"), "workflow-b", admissions[op])
        caps = json.loads(caps_path.read_text())
        self.assertNotIn(op, caps.get("payer_owed", {}), caps.get("payer_owed"))

    def test_a_refreshed_landed_issue_answers_only_the_admitting_workflow(self):
        # The counted-retry refresh re-reads the
        # create at the charge step: a tick send
        # that landed the issue between the two
        # reads must not hand its number and URL
        # to a caller the admission does not
        # name. The refreshed ok return carries
        # the same owner check as the first
        # replay and the post-dispatch check.
        import sys
        from unittest import mock
        sys.path.insert(0, str(REPO / "bin" / "lib"))
        sys.path.insert(0, str(REPO / "hands" / "lib"))
        import broker
        op = "0123456789abcdef"
        admissions = {op: {"repo": "tiny-terminal/brain", "title": "t",
                           "principal": "workflow-a", "day": "2026-12-21"}}
        reads = [{"unsent": True, "failed": True, "rejections": 1},
                 {"status": "ok", "result": {"number": 41, "html_url": "u41"}}]
        route = lambda body: ("gh", ["open-issue"],  # noqa: E731
                              {"repo": body.get("repo"), "title": body.get("title"),
                               "text": body.get("text")})
        with mock.patch.dict(broker.tick.ROUTES, {"open_issue": route}), \
                mock.patch.object(broker.tick, "_reconciled_create", side_effect=reads), \
                mock.patch.object(broker.tick, "_fresh_charge_standing", return_value=True), \
                mock.patch.object(broker.tick, "_broker_admission_paid", return_value=False), \
                mock.patch.object(broker.tick, "_broker_admission_payer", return_value=None), \
                mock.patch.object(broker, "_admissions", return_value=admissions), \
                mock.patch.object(broker.hand, "dry_run", return_value=False), \
                mock.patch.object(broker, "_say_filed",
                                  side_effect=lambda answer, entry, name, hand_body: answer):
            with self.assertRaises(broker.Refused):
                broker.do({"do": "open_issue", "repo": "tiny-terminal/brain",
                           "title": "t", "text": "b", "op": op},
                          {"principal": "other-tool"})

    def test_a_counted_retry_dispatches_only_for_its_owner_or_payer(self):
        # A counted retry rides a standing admission
        # straight to the hand: the authority check
        # must run before dispatch, because the
        # post-dispatch check cannot undo a GitHub
        # write the hand already sent. A caller the
        # admission does not name, and who did not
        # pay for the send, is refused with the hand
        # never called; the recorded owner dispatches
        # on the same standing charge.
        import sys
        from unittest import mock
        sys.path.insert(0, str(REPO / "bin" / "lib"))
        sys.path.insert(0, str(REPO / "hands" / "lib"))
        import broker
        op = "0123456789abcdef"
        admissions = {op: {"repo": "tiny-terminal/brain", "title": "t",
                           "principal": "workflow-a", "day": "2026-12-21"}}
        route = lambda body: ("gh", ["open-issue"],  # noqa: E731
                              {"repo": body.get("repo"), "title": body.get("title"),
                               "text": body.get("text")})
        sent = []

        def run_hand(name, argv, hand_body):
            sent.append(hand_body.get("op"))
            return 0, {"status": "ok", "result": {"number": 41, "html_url": "u41"}}

        with mock.patch.dict(broker.tick.ROUTES, {"open_issue": route}), \
                mock.patch.object(broker.tick, "_reconciled_create",
                                  return_value={"unsent": True}), \
                mock.patch.object(broker, "_admission_charged", return_value=True), \
                mock.patch.object(broker.tick, "_broker_admission_payer", return_value=None), \
                mock.patch.object(broker, "_admissions", return_value=admissions), \
                mock.patch.object(broker.hand, "dry_run", return_value=False), \
                mock.patch.object(broker.tick, "_run_hand", side_effect=run_hand), \
                mock.patch.object(broker, "_transfer_owed", return_value=False), \
                mock.patch.object(broker, "_complete_paid_transfer", return_value=None), \
                mock.patch.object(broker, "_settle_reply", return_value=None), \
                mock.patch.object(broker, "_hand_answer",
                                  side_effect=lambda code, out, entry: dict(out)), \
                mock.patch.object(broker, "_say_filed",
                                  side_effect=lambda answer, entry, name, hand_body: answer):
            with self.assertRaises(broker.Refused):
                broker.do({"do": "open_issue", "repo": "tiny-terminal/brain",
                           "title": "t", "text": "b", "op": op},
                          {"principal": "other-tool"})
            self.assertEqual(sent, [])
            answer = broker.do({"do": "open_issue", "repo": "tiny-terminal/brain",
                                "title": "t", "text": "b", "op": op},
                               {"principal": "workflow-a"})
            self.assertEqual(sent, [op])
            self.assertEqual(answer["result"]["number"], 41)

    def test_an_open_issue_replay_answers_only_the_admitting_workflow(self):
        # The /do replay of a landed create
        # answers the issue only to the workflow
        # the admission recorded: another workflow
        # naming the same op and words is refused
        # the landed issue's number and URL, as
        # create-outcome already refuses it.
        op = "dddddddddddddddd"
        self.start(MIND_ISSUES_PER_DAY="5",
                   env={"FAKE_GH_ECHO_OP": "1", "FAKE_GH_OPENED_OP": op})
        code, out = self.post("/do", {"do": "open_issue", "repo": "tiny-terminal/brain",
                                      "title": "t", "text": "b", "op": op})
        self.assertEqual((code, out["status"]), (500, "error"), out)
        code, out = self.post("/do", {"do": "open_issue", "repo": "tiny-terminal/brain",
                                      "title": "t", "text": "b", "op": op},
                              tool=self.as_tool("other-tool"))
        self.assertEqual(out["status"], "refused", out)
        code, out = self.post("/do", {"do": "open_issue", "repo": "tiny-terminal/brain",
                                      "title": "t", "text": "b", "op": op})
        self.assertEqual((code, out["status"]), (200, "ok"), out)
        self.assertEqual(out["result"]["number"], 41)

    def test_a_gh_open_issue_replay_refuses_a_workflow_that_did_not_admit_it(self):
        # A /gh open-issue replay under a stored
        # op dispatches to a hand that replays the
        # landed issue: a workflow the admission
        # did not record is refused before
        # dispatch, and nothing is sent.
        op = "0123456789abcdef"
        self.start()
        self._seed_admission(op, "tiny-terminal/brain",
                             "crash on empty input", principal=None)
        code, out = self.gh("open-issue", {"repo": "tiny-terminal/brain",
                                           "title": "crash on empty input",
                                           "body": "b", "op": op},
                            tool=self.as_tool("other-tool"))
        self.assertEqual(out["status"], "refused", out)
        sent = [c for c in self.hand_calls() if c["argv"] == ["open-issue"]]
        self.assertEqual(sent, [])

    def test_a_standing_fresh_charge_does_not_transfer_ownership_to_a_non_payer(self):
        # The stale-charge retry finds a bound
        # fresh charge already standing — paid by
        # the workflow that admitted the create —
        # so this call debits nothing and takes
        # no ownership: the recorded owner stands.
        import hashlib
        op = "abababababababab"
        stale = json.dumps({"status": "ok", "result": {"stale_charge": True,
                                                       "rejections": 1}})
        self.start(MIND_ISSUES_PER_DAY="5",
                   env={"FAKE_GH_OUT_OPEN_ISSUE": stale})
        caps_path = self.root / "state" / "tick" / "caps.json"
        caps_path.parent.mkdir(parents=True, exist_ok=True)
        # The caps day is the broker's today:
        # seed it from a warmup charge's day by
        # writing the day the broker reports in
        # its own caps file after one dispatch.
        code, out = self.post("/do", {"do": "open_issue", "repo": "tiny-terminal/brain",
                                      "title": "warmup", "text": "b",
                                      "op": "9999999999999999"})
        caps = json.loads(caps_path.read_text())
        day = caps["day"]
        fingerprint = hashlib.sha256(
            f"tiny-terminal/brain\0t".encode()).hexdigest()[:32]
        caps["charged"][op] = day
        caps.setdefault("fresh", {})[op] = f"{day}:1"
        caps.setdefault("broker_paid", {})[op] = f"{day}:{fingerprint}:workflow-a"
        caps_path.write_text(json.dumps(caps))
        self._seed_admission(op, "tiny-terminal/brain", "t",
                             principal="workflow-a")
        charged_before = caps["counts"]["open_issue"]
        code, out = self.post("/do", {"do": "open_issue", "repo": "tiny-terminal/brain",
                                      "title": "t", "text": "b", "op": op})
        admissions = json.loads(
            (self.root / "state" / "broker" / "create-admissions.json").read_text())
        self.assertEqual(admissions[op].get("principal"), "workflow-a", admissions[op])
        charged_after = json.loads(caps_path.read_text())["counts"]["open_issue"]
        self.assertEqual(charged_after, charged_before)

    def test_a_paid_retry_that_sends_nothing_keeps_the_original_owner(self):
        # Workflow A owns a create GitHub rejected.
        # Workflow B retries the same op and words
        # and pays the fresh debit — but the hand
        # refuses the draft before any POST, so
        # B's send never reaches GitHub. Paying
        # for a send that sent nothing must not
        # take the create-outcome from A: the
        # transfer completes only when the
        # payer's send reaches GitHub, and until
        # then the payer's obligation stands for
        # the send its charge already paid for.
        import hashlib
        op = "abababababababab"
        rejected = json.dumps({"status": "ok", "result": {
            "repo": "tiny-terminal/brain", "outcome": "failed",
            "rejections": 1}})
        refused = json.dumps({"status": "refused",
                              "reason": "the guard refuses this draft"})
        self.start(MIND_ISSUES_PER_DAY="5",
                   env={"FAKE_GH_OUT_CREATE_OUTCOME": rejected,
                        "FAKE_GH_OUT_OPEN_ISSUE": refused,
                        "FAKE_GH_EXIT_OPEN_ISSUE": "2"})
        caps_path = self.root / "state" / "tick" / "caps.json"
        caps_path.parent.mkdir(parents=True, exist_ok=True)
        code, out = self.post("/do", {"do": "open_issue", "repo": "tiny-terminal/brain",
                                      "title": "warmup", "text": "b",
                                      "op": "9999999999999999"})
        caps = json.loads(caps_path.read_text())
        day = caps["day"]
        fingerprint = hashlib.sha256(
            f"tiny-terminal/brain\0t".encode()).hexdigest()[:32]
        caps["charged"][op] = day
        caps.setdefault("broker_paid", {})[op] = f"{day}:{fingerprint}:workflow-a"
        caps_path.write_text(json.dumps(caps))
        self._seed_admission(op, "tiny-terminal/brain", "t",
                             principal="workflow-a")
        charged_before = caps["counts"]["open_issue"]
        code, out = self.post("/do", {"do": "open_issue", "repo": "tiny-terminal/brain",
                                      "title": "t", "text": "b", "op": op},
                              tool=self.as_tool("workflow-b"))
        caps = json.loads(caps_path.read_text())
        self.assertEqual(caps["counts"]["open_issue"], charged_before + 1, caps)
        admissions = json.loads(
            (self.root / "state" / "broker" / "create-admissions.json").read_text())
        self.assertEqual(admissions[op].get("principal"), "workflow-a", admissions[op])
        self.assertEqual(caps.get("payer_owed", {}).get(op),
                         f"{fingerprint}:workflow-b", caps.get("payer_owed"))

    def test_an_undispatched_payer_cannot_recover_ownership_after_the_owner_lands_the_create(self):
        # Workflow B paid for a retry of A's create
        # but B's send sent nothing, so B's transfer
        # stayed provisional with its obligation
        # standing. A, the recorded owner, then
        # landed the create. B's replay must not
        # complete the transfer from its payment
        # proof alone: recovery binds to evidence
        # of B's own dispatch reaching GitHub, and
        # a payer that never dispatched takes
        # nothing from the workflow that sent the
        # POST.
        import hashlib
        op = "abababababababab"
        opened = {"status": "ok", "result": {
            "repo": "tiny-terminal/brain", "outcome": "opened",
            "number": 41, "html_url": "u41", "title": "t"}}
        self.start(MIND_ISSUES_PER_DAY="5",
                   env={"FAKE_GH_OUT_CREATE_OUTCOME": json.dumps(opened)})
        caps_path = self.root / "state" / "tick" / "caps.json"
        caps_path.parent.mkdir(parents=True, exist_ok=True)
        import datetime as dt
        day = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")
        fingerprint = hashlib.sha256(
            f"tiny-terminal/brain\0t".encode()).hexdigest()[:32]
        caps = {"day": day, "counts": {"open_issue": 1},
                "charged": {op: day},
                "broker_paid": {op: f"{day}:{fingerprint}:workflow-b"},
                "payer_owed": {op: f"{fingerprint}:workflow-b"}}
        caps_path.write_text(json.dumps(caps))
        self._seed_admission(op, "tiny-terminal/brain", "t",
                             principal="workflow-a")
        admissions_path = self.root / "state" / "broker" / "create-admissions.json"
        code, out = self.post("/do", {"do": "open_issue", "repo": "tiny-terminal/brain",
                                      "title": "t", "text": "b", "op": op},
                              tool=self.as_tool("workflow-b"))
        self.assertEqual(out["status"], "refused", out)
        admissions = json.loads(admissions_path.read_text())
        self.assertEqual(admissions[op].get("principal"), "workflow-a", admissions[op])
        code, out = self.gh("open-issue", {"repo": "tiny-terminal/brain",
                                           "title": "t", "body": "b", "op": op},
                            tool=self.as_tool("workflow-b"))
        self.assertEqual(out["status"], "refused", out)
        admissions = json.loads(admissions_path.read_text())
        self.assertEqual(admissions[op].get("principal"), "workflow-a", admissions[op])
        code, out = self.post("/do", {"do": "open_issue", "repo": "tiny-terminal/brain",
                                      "title": "t", "text": "b", "op": op},
                              tool=self.as_tool("workflow-a"))
        self.assertEqual((code, out["status"]), (200, "ok"), out)
        admissions = json.loads(admissions_path.read_text())
        self.assertEqual(admissions[op].get("principal"), "workflow-a", admissions[op])

    def test_a_create_landing_mid_dispatch_does_not_transfer_to_the_undispatched_payer(self):
        # The race the landed replay cannot see:
        # B paid for a retry of A's create and
        # B's transfer stands provisional, B
        # never dispatched. B's retry reads the
        # create before it lands, a concurrent
        # tick lands it, and B's hand answers
        # already_opened without sending a POST.
        # That success proves a landing, never
        # B's dispatch: the transfer binds to
        # evidence of B's own dispatch, and the
        # landed issue answers only A, on /do
        # and /gh alike.
        import hashlib
        op = "abababababababab"
        already = json.dumps({"status": "ok", "result": {
            "opened_issue": "tiny-terminal/brain", "number": 41,
            "html_url": "u41", "title": "t", "already_opened": True}})
        self.start(MIND_ISSUES_PER_DAY="5",
                   env={"FAKE_GH_OUT_OPEN_ISSUE": already})
        caps_path = self.root / "state" / "tick" / "caps.json"
        caps_path.parent.mkdir(parents=True, exist_ok=True)
        import datetime as dt
        day = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")
        fingerprint = hashlib.sha256(
            f"tiny-terminal/brain\0t".encode()).hexdigest()[:32]
        caps = {"day": day, "counts": {"open_issue": 1},
                "charged": {op: day},
                "broker_paid": {op: f"{day}:{fingerprint}:workflow-b"},
                "payer_owed": {op: f"{fingerprint}:workflow-b"}}
        caps_path.write_text(json.dumps(caps))
        self._seed_admission(op, "tiny-terminal/brain", "t",
                             principal="workflow-a")
        admissions_path = self.root / "state" / "broker" / "create-admissions.json"
        code, out = self.post("/do", {"do": "open_issue", "repo": "tiny-terminal/brain",
                                      "title": "t", "text": "b", "op": op},
                              tool=self.as_tool("workflow-b"))
        self.assertEqual(out["status"], "refused", out)
        admissions = json.loads(admissions_path.read_text())
        self.assertEqual(admissions[op].get("principal"), "workflow-a", admissions[op])
        caps = json.loads(caps_path.read_text())
        self.assertNotEqual(caps.get("payer_sent", {}).get(op),
                            f"{fingerprint}:workflow-b", caps.get("payer_sent"))
        code, out = self.gh("open-issue", {"repo": "tiny-terminal/brain",
                                           "title": "t", "body": "b", "op": op},
                            tool=self.as_tool("workflow-b"))
        self.assertEqual(out["status"], "refused", out)
        admissions = json.loads(admissions_path.read_text())
        self.assertEqual(admissions[op].get("principal"), "workflow-a", admissions[op])
        code, out = self.post("/do", {"do": "open_issue", "repo": "tiny-terminal/brain",
                                      "title": "t", "text": "b", "op": op},
                              tool=self.as_tool("workflow-a"))
        self.assertEqual((code, out["status"]), (200, "ok"), out)
        answered = out["result"].get("result") or out["result"]
        self.assertEqual(answered["number"], 41)
        caps = json.loads(caps_path.read_text())
        self.assertNotIn(op, caps.get("payer_owed", {}), caps.get("payer_owed"))

    def _seed_payer_obligation(self, op):
        import hashlib
        caps_path = self.root / "state" / "tick" / "caps.json"
        caps_path.parent.mkdir(parents=True, exist_ok=True)
        import datetime as dt
        day = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")
        fingerprint = hashlib.sha256(
            f"tiny-terminal/brain\0t".encode()).hexdigest()[:32]
        caps = {"day": day, "counts": {"open_issue": 1},
                "charged": {op: day},
                "broker_paid": {op: f"{day}:{fingerprint}:workflow-b"},
                "payer_owed": {op: f"{fingerprint}:workflow-b"}}
        caps_path.write_text(json.dumps(caps))
        self._seed_admission(op, "tiny-terminal/brain", "t",
                             principal="workflow-a")
        return caps_path, fingerprint

    def test_a_payer_recovers_ownership_from_the_hands_dispatch_evidence(self):
        # B paid for the retry and B's dispatch
        # sent the POST: the hand opened the
        # issue and recorded its completion
        # naming B as the dispatching payer,
        # but the broker stopped before it
        # wrote its own dispatch marker. The
        # hand's payer-bound completion is the
        # durable evidence of B's send, so B's
        # retry recovers ownership from it —
        # on /do and /gh alike — instead of
        # being refused the create it sent.
        op = "abababababababab"
        opened = {"status": "ok", "result": {
            "repo": "tiny-terminal/brain", "outcome": "opened",
            "number": 41, "html_url": "u41", "title": "t",
            "dispatch_payer": "workflow-b"}}
        self.start(MIND_ISSUES_PER_DAY="5",
                   env={"FAKE_GH_OUT_CREATE_OUTCOME": json.dumps(opened)})
        caps_path, fingerprint = self._seed_payer_obligation(op)
        admissions_path = self.root / "state" / "broker" / "create-admissions.json"
        code, out = self.post("/do", {"do": "open_issue", "repo": "tiny-terminal/brain",
                                      "title": "t", "text": "b", "op": op},
                              tool=self.as_tool("workflow-b"))
        self.assertEqual((code, out["status"]), (200, "ok"), out)
        answered = out["result"].get("result") or out["result"]
        self.assertEqual(answered["number"], 41)
        admissions = json.loads(admissions_path.read_text())
        self.assertEqual(admissions[op].get("principal"), "workflow-b", admissions[op])
        caps = json.loads(caps_path.read_text())
        self.assertEqual(caps.get("payer_sent", {}).get(op),
                         f"{fingerprint}:workflow-b", caps.get("payer_sent"))
        self.assertNotIn(op, caps.get("payer_owed", {}), caps.get("payer_owed"))

    def test_a_payer_recovers_ownership_from_hand_evidence_on_gh(self):
        # The same interrupted dispatch, retried
        # through /gh: the hand's completion
        # evidence naming B completes B's
        # transfer there too.
        op = "cdcdcdcdcdcdcdcd"
        opened = {"status": "ok", "result": {
            "repo": "tiny-terminal/brain", "outcome": "opened",
            "number": 41, "html_url": "u41", "title": "t",
            "dispatch_payer": "workflow-b"}}
        self.start(MIND_ISSUES_PER_DAY="5",
                   env={"FAKE_GH_OUT_CREATE_OUTCOME": json.dumps(opened)})
        self._seed_payer_obligation(op)
        admissions_path = self.root / "state" / "broker" / "create-admissions.json"
        code, out = self.gh("open-issue", {"repo": "tiny-terminal/brain",
                                           "title": "t", "body": "b", "op": op},
                            tool=self.as_tool("workflow-b"))
        self.assertEqual(out["status"], "ok", out)
        admissions = json.loads(admissions_path.read_text())
        self.assertEqual(admissions[op].get("principal"), "workflow-b", admissions[op])

    def test_a_read_only_uncertain_answer_does_not_transfer_to_the_payer(self):
        # B paid for the retry, but B's dispatch
        # answered open_uncertain from a
        # read-only reconciliation: the hand
        # sent nothing and its answer carries
        # no post-attempted marker. Uncertainty
        # without a POST attempt is not B's
        # send reaching GitHub, so the transfer
        # stays provisional and no dispatch
        # marker is written for B.
        op = "abababababababab"
        uncertain = json.dumps({"status": "ok", "result": {
            "open_uncertain": True, "repo": "tiny-terminal/brain", "op": op}})
        self.start(MIND_ISSUES_PER_DAY="5",
                   env={"FAKE_GH_OUT_OPEN_ISSUE": uncertain})
        caps_path, fingerprint = self._seed_payer_obligation(op)
        admissions_path = self.root / "state" / "broker" / "create-admissions.json"
        code, out = self.post("/do", {"do": "open_issue", "repo": "tiny-terminal/brain",
                                      "title": "t", "text": "b", "op": op},
                              tool=self.as_tool("workflow-b"))
        admissions = json.loads(admissions_path.read_text())
        self.assertEqual(admissions[op].get("principal"), "workflow-a", admissions[op])
        caps = json.loads(caps_path.read_text())
        self.assertNotEqual(caps.get("payer_sent", {}).get(op),
                            f"{fingerprint}:workflow-b", caps.get("payer_sent"))

    def test_an_attempted_uncertain_answer_transfers_only_to_its_own_payer(self):
        # An open_uncertain answer whose POST
        # attempt the hand marks as another
        # workflow's dispatch proves that
        # workflow's send, never B's: B takes
        # no ownership from it. The same answer
        # marked as B's own attempt completes
        # B's transfer.
        op = "abababababababab"
        attempted_a = json.dumps({"status": "ok", "result": {
            "open_uncertain": True, "post_attempted": True,
            "dispatch_payer": "workflow-a",
            "repo": "tiny-terminal/brain", "op": op}})
        self.start(MIND_ISSUES_PER_DAY="5",
                   env={"FAKE_GH_OUT_OPEN_ISSUE": attempted_a})
        caps_path, fingerprint = self._seed_payer_obligation(op)
        admissions_path = self.root / "state" / "broker" / "create-admissions.json"
        code, out = self.post("/do", {"do": "open_issue", "repo": "tiny-terminal/brain",
                                      "title": "t", "text": "b", "op": op},
                              tool=self.as_tool("workflow-b"))
        admissions = json.loads(admissions_path.read_text())
        self.assertEqual(admissions[op].get("principal"), "workflow-a", admissions[op])
        caps = json.loads(caps_path.read_text())
        self.assertNotEqual(caps.get("payer_sent", {}).get(op),
                            f"{fingerprint}:workflow-b", caps.get("payer_sent"))

    def test_an_attempted_uncertain_answer_completes_its_own_payers_transfer(self):
        # The hand marked the uncertain answer
        # as B's own POST attempt: the attempt
        # may have reached GitHub, so B's
        # provisional transfer completes and
        # the dispatch marker stands for B.
        op = "abababababababab"
        attempted_b = json.dumps({"status": "ok", "result": {
            "open_uncertain": True, "post_attempted": True,
            "dispatch_payer": "workflow-b",
            "repo": "tiny-terminal/brain", "op": op}})
        self.start(MIND_ISSUES_PER_DAY="5",
                   env={"FAKE_GH_OUT_OPEN_ISSUE": attempted_b})
        caps_path, fingerprint = self._seed_payer_obligation(op)
        admissions_path = self.root / "state" / "broker" / "create-admissions.json"
        code, out = self.post("/do", {"do": "open_issue", "repo": "tiny-terminal/brain",
                                      "title": "t", "text": "b", "op": op},
                              tool=self.as_tool("workflow-b"))
        admissions = json.loads(admissions_path.read_text())
        self.assertEqual(admissions[op].get("principal"), "workflow-b", admissions[op])
        caps = json.loads(caps_path.read_text())
        self.assertEqual(caps.get("payer_sent", {}).get(op),
                         f"{fingerprint}:workflow-b", caps.get("payer_sent"))

    def test_a_failed_hand_with_another_workflows_uncertain_create_does_not_transfer(self):
        # B paid for the retry, but B's hand
        # failed before sending, and the
        # refreshed ledger outcome is an
        # uncertain create whose dispatch the
        # ledger names as A's: that uncertainty
        # is A's attempt standing, never B's
        # send reaching GitHub. B takes no
        # ownership from it and no dispatch
        # marker is written for B.
        op = "abababababababab"
        uncertain_a = {"status": "ok", "result": {
            "repo": "tiny-terminal/brain", "outcome": "uncertain",
            "dispatch_payer": "workflow-a"}}
        failed = json.dumps({"status": "error",
                             "error": "the hand died before sending"})
        self.start(MIND_ISSUES_PER_DAY="5",
                   env={"FAKE_GH_OUT_CREATE_OUTCOME": json.dumps(uncertain_a),
                        "FAKE_GH_OUT_OPEN_ISSUE": failed,
                        "FAKE_GH_EXIT_OPEN_ISSUE": "1"})
        caps_path, fingerprint = self._seed_payer_obligation(op)
        admissions_path = self.root / "state" / "broker" / "create-admissions.json"
        code, out = self.post("/do", {"do": "open_issue", "repo": "tiny-terminal/brain",
                                      "title": "t", "text": "b", "op": op},
                              tool=self.as_tool("workflow-b"))
        admissions = json.loads(admissions_path.read_text())
        self.assertEqual(admissions[op].get("principal"), "workflow-a", admissions[op])
        caps = json.loads(caps_path.read_text())
        self.assertNotEqual(caps.get("payer_sent", {}).get(op),
                            f"{fingerprint}:workflow-b", caps.get("payer_sent"))

    def _reached_github(self, outcomes):
        # _dispatch_reached_github over a scripted
        # ledger: OUTCOMES answers each
        # _reconciled_create read in turn, and the
        # admission proof names workflow-b.
        import sys
        from unittest import mock

        sys.path.insert(0, str(REPO / "bin" / "lib"))
        import broker

        reads = iter(outcomes)
        with mock.patch.object(broker.tick, "_reconciled_create",
                               side_effect=lambda *a: next(reads)), \
                mock.patch.object(broker.tick, "_broker_admission_payer",
                                  return_value="workflow-b"), \
                mock.patch.object(broker.tick, "_payer_dispatched",
                                  return_value=False):
            return broker._dispatch_reached_github(
                "abababababababab", "tiny-terminal/brain", "t",
                1, {"status": "error"}, 0)

    def test_another_senders_rejection_does_not_prove_the_payers_dispatch(self):
        # The rejection count names the operation
        # and title, never the sender: a count
        # that advanced on another workflow's
        # rejected POST proves that send reached
        # GitHub, not the payer's. Only a
        # rejection the ledger binds to the payer
        # completes the payer's transfer.
        self.assertFalse(self._reached_github([
            {"unsent": True, "failed": True, "rejections": 1,
             "dispatch_payer": "workflow-a"},
            {"unsent": True, "failed": True, "rejections": 1,
             "dispatch_payer": "workflow-a"},
        ]))
        self.assertTrue(self._reached_github([
            {"unsent": True, "failed": True, "rejections": 1,
             "dispatch_payer": "workflow-b"},
        ]))

    def test_payer_evidence_survives_the_outcome_settling_between_reads(self):
        # The refreshed outcome names B's dispatch,
        # then settles to failed before the proof
        # reads the ledger again: the evidence the
        # first read proved must not be discarded
        # by the second.
        self.assertTrue(self._reached_github([
            {"uncertain": True, "dispatch_payer": "workflow-b"},
            {"unsent": True, "failed": True, "rejections": 1},
        ]))

    def test_a_hand_timeout_without_dispatch_evidence_keeps_the_transfer_provisional(self):
        # The hand subprocess timed out after
        # launch, but launch is not proof of a
        # POST: the hand may have stopped before
        # sending anything. The payer's transfer
        # completes only when the ledger proves
        # the payer's own dispatch; until then
        # the obligation stands provisional and
        # no dispatch marker is manufactured.
        import sys
        from unittest import mock

        sys.path.insert(0, str(REPO / "bin" / "lib"))
        import broker

        self.settings(MIND_ISSUES_PER_DAY="5")
        op = "abababababababab"
        caps_path, fingerprint = self._seed_payer_obligation(op)
        admissions_path = self.root / "state" / "broker" / "create-admissions.json"
        reads = iter([{"no_record": True, "rejections": 0},
                      {"uncertain": True},
                      {"uncertain": True}])
        with mock.patch.dict(os.environ, self.env), \
                mock.patch.object(broker.hand, "_ENV_CACHE", None), \
                mock.patch.object(broker.tick, "_send",
                                  side_effect=subprocess.TimeoutExpired("gh", 300)), \
                mock.patch.object(broker.tick, "_reconciled_create",
                                  side_effect=lambda *a: next(reads)):
            # An inherited DRY_RUN would answer
            # the create as a dry-run success
            # before the mocked send is reached,
            # so the timeout under test would
            # never happen.
            os.environ.pop("DRY_RUN", None)
            out = broker.do({"do": "open_issue", "repo": "tiny-terminal/brain",
                             "title": "t", "text": "b", "op": op},
                            {"principal": "workflow-b"})
        self.assertEqual(out["status"], "error", out)
        admissions = json.loads(admissions_path.read_text())
        self.assertEqual(admissions[op].get("principal"), "workflow-a", admissions[op])
        caps = json.loads(caps_path.read_text())
        self.assertNotEqual(caps.get("payer_sent", {}).get(op),
                            f"{fingerprint}:workflow-b", caps.get("payer_sent"))
        self.assertEqual(caps.get("payer_owed", {}).get(op),
                         f"{fingerprint}:workflow-b", caps.get("payer_owed"))

    def test_a_fresh_debit_settles_the_earlier_payers_dispatch_proven_transfer(self):
        # A paid for a send GitHub rejected,
        # and the broker stopped before it
        # committed A's ownership: the ledger
        # binds the rejection to A's dispatch,
        # but the admission still names C and
        # the debit proof names A. B's fresh
        # debit for that rejection must settle
        # A's dispatch-proven transfer before
        # it replaces the proof — replacing
        # it first would strand A, whose
        # recovery requires the proof still
        # to name it. B's own send then
        # proves unsent, so B takes nothing.
        import datetime as dt
        import hashlib
        op = "abababababababab"
        failed = {"status": "ok", "result": {
            "repo": "tiny-terminal/brain", "outcome": "failed",
            "rejections": 1, "dispatch_payer": "workflow-a"}}
        not_sent = json.dumps({"status": "ok", "result": {
            "open_not_sent": True, "repo": "tiny-terminal/brain", "op": op}})
        self.start(MIND_ISSUES_PER_DAY="5",
                   env={"FAKE_GH_OUT_CREATE_OUTCOME": json.dumps(failed),
                        "FAKE_GH_OUT_OPEN_ISSUE": not_sent})
        caps_path = self.root / "state" / "tick" / "caps.json"
        caps_path.parent.mkdir(parents=True, exist_ok=True)
        day = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")
        fingerprint = hashlib.sha256(
            "tiny-terminal/brain\0t".encode()).hexdigest()[:32]
        caps_path.write_text(json.dumps({
            "day": day, "counts": {"open_issue": 1},
            "charged": {op: day},
            "broker_paid": {op: f"{day}:{fingerprint}:workflow-a"},
            "payer_owed": {op: f"{fingerprint}:workflow-a"}}))
        self._seed_admission(op, "tiny-terminal/brain", "t",
                             principal="workflow-c")
        admissions_path = self.root / "state" / "broker" / "create-admissions.json"
        code, out = self.post("/do", {"do": "open_issue", "repo": "tiny-terminal/brain",
                                      "title": "t", "text": "b", "op": op},
                              tool=self.as_tool("workflow-b"))
        admissions = json.loads(admissions_path.read_text())
        self.assertEqual(admissions[op].get("principal"), "workflow-a", admissions[op])

    def test_a_settlement_write_failure_refuses_before_the_fresh_debit(self):
        # The earlier payer's dispatch stands
        # proven but the transfer write fails:
        # settling must refuse before any
        # fresh debit replaces the proof
        # naming that payer, or its transfer
        # can never be recorded. Without
        # dispatch evidence there is nothing
        # to settle and no refusal.
        import importlib.util
        import sys as _sys
        lib = str(REPO / "bin" / "lib")
        if lib not in _sys.path:
            _sys.path.insert(0, lib)
        spec = importlib.util.spec_from_file_location(
            "broker_under_test_626", REPO / "bin" / "lib" / "broker.py")
        broker = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(broker)
        from unittest import mock
        with mock.patch.object(broker.tick, "_broker_admission_payer",
                               return_value="workflow-a"), \
                mock.patch.object(broker, "_payer_dispatch_evidence",
                                  return_value=True), \
                mock.patch.object(broker, "_complete_paid_transfer",
                                  return_value=False):
            with self.assertRaises(broker.Refused):
                broker._settle_earlier_payer(
                    "abababababababab", "tiny-terminal/brain", "t", "workflow-b")
        with mock.patch.object(broker.tick, "_broker_admission_payer",
                               return_value="workflow-a"), \
                mock.patch.object(broker, "_payer_dispatch_evidence",
                                  return_value=False), \
                mock.patch.object(broker, "_complete_paid_transfer",
                                  return_value=False):
            broker._settle_earlier_payer(
                "abababababababab", "tiny-terminal/brain", "t", "workflow-b")

    def test_an_unreadable_evidence_read_refuses_settlement_before_the_fresh_debit(self):
        # The earlier payer left no broker
        # dispatch marker (the broker stopped
        # before writing it) and the hand
        # lookup that could prove its
        # dispatch cannot be read: that
        # proves neither dispatch nor its
        # absence, so settlement must refuse
        # before a fresh debit replaces the
        # proof naming that payer. A readable
        # lookup proving no dispatch still
        # settles as a no-op.
        import importlib.util
        import sys as _sys
        lib = str(REPO / "bin" / "lib")
        if lib not in _sys.path:
            _sys.path.insert(0, lib)
        spec = importlib.util.spec_from_file_location(
            "broker_under_test_628", REPO / "bin" / "lib" / "broker.py")
        broker = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(broker)
        from unittest import mock
        with mock.patch.object(broker.tick, "_broker_admission_payer",
                               return_value="workflow-a"), \
                mock.patch.object(broker.tick, "_payer_dispatched",
                                  return_value=False), \
                mock.patch.object(broker.tick, "_reconciled_create",
                                  return_value={"unreadable": True}), \
                mock.patch.object(broker, "_complete_paid_transfer",
                                  return_value=False) as complete:
            with self.assertRaises(broker.Refused):
                broker._settle_earlier_payer(
                    "abababababababab", "tiny-terminal/brain", "t", "workflow-b")
            complete.assert_not_called()
        with mock.patch.object(broker.tick, "_broker_admission_payer",
                               return_value="workflow-a"), \
                mock.patch.object(broker.tick, "_payer_dispatched",
                                  return_value=False), \
                mock.patch.object(broker.tick, "_reconciled_create",
                                  return_value={"rejected": True}), \
                mock.patch.object(broker, "_complete_paid_transfer",
                                  return_value=False) as complete:
            broker._settle_earlier_payer(
                "abababababababab", "tiny-terminal/brain", "t", "workflow-b")
            complete.assert_not_called()

    def test_a_failed_hand_with_the_payers_own_uncertain_create_completes_the_transfer(self):
        # B's hand failed after its dispatch
        # claimed the send, and the refreshed
        # ledger outcome is the uncertain
        # create naming B as its dispatcher:
        # B's POST attempt may have reached
        # GitHub, so B's provisional transfer
        # completes and the dispatch marker
        # stands for B.
        op = "abababababababab"
        uncertain_b = {"status": "ok", "result": {
            "repo": "tiny-terminal/brain", "outcome": "uncertain",
            "dispatch_payer": "workflow-b"}}
        failed = json.dumps({"status": "error",
                             "error": "the hand died after claiming the send"})
        self.start(MIND_ISSUES_PER_DAY="5",
                   env={"FAKE_GH_OUT_CREATE_OUTCOME": json.dumps(uncertain_b),
                        "FAKE_GH_OUT_OPEN_ISSUE": failed,
                        "FAKE_GH_EXIT_OPEN_ISSUE": "1"})
        caps_path, fingerprint = self._seed_payer_obligation(op)
        admissions_path = self.root / "state" / "broker" / "create-admissions.json"
        code, out = self.post("/do", {"do": "open_issue", "repo": "tiny-terminal/brain",
                                      "title": "t", "text": "b", "op": op},
                              tool=self.as_tool("workflow-b"))
        admissions = json.loads(admissions_path.read_text())
        self.assertEqual(admissions[op].get("principal"), "workflow-b", admissions[op])
        caps = json.loads(caps_path.read_text())
        self.assertEqual(caps.get("payer_sent", {}).get(op),
                         f"{fingerprint}:workflow-b", caps.get("payer_sent"))

    def test_a_refused_debit_keeps_a_standing_admission_it_did_not_create(self):
        # A standing admission names workflow A
        # for a known unsent create. A beat
        # spends the day's last slot between the
        # retry's route check and its locked
        # debit, so the debit refuses: the retry
        # sent nothing and paid nothing, and the
        # refusal path must not delete the
        # binding it did not create, or the op
        # loses its owner-scoped outcome answer.
        # The caps lock stands in for the beat:
        # held while the retry records its
        # admission, released with the day spent.
        import fcntl
        import threading
        import time
        op = "abababababababab"
        self.start(MIND_ISSUES_PER_DAY="5")
        caps_path = self.root / "state" / "tick" / "caps.json"
        caps_path.parent.mkdir(parents=True, exist_ok=True)
        code, out = self.post("/do", {"do": "open_issue", "repo": "tiny-terminal/brain",
                                      "title": "warmup", "text": "b",
                                      "op": "9999999999999999"})
        caps = json.loads(caps_path.read_text())
        day = caps["day"]
        caps["charged"][op] = day
        caps.setdefault("broker_paid", {})[op] = f"{day}:{'0' * 32}:workflow-a"
        caps_path.write_text(json.dumps(caps))
        self._seed_admission(op, "tiny-terminal/brain", "t",
                             principal="workflow-a")
        admissions_path = self.root / "state" / "broker" / "create-admissions.json"
        before = admissions_path.stat().st_mtime_ns
        answer = {}

        def retry():
            answer["got"] = self.post(
                "/do", {"do": "open_issue", "repo": "tiny-terminal/brain",
                        "title": "t", "text": "b", "op": op},
                tool=self.as_tool("workflow-b"))

        with open(caps_path.with_suffix(".lock"), "w") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            worker = threading.Thread(target=retry)
            worker.start()
            deadline = time.time() + 20
            while admissions_path.stat().st_mtime_ns == before \
                    and time.time() < deadline:
                time.sleep(0.005)
            caps = json.loads(caps_path.read_text())
            caps["counts"]["open_issue"] = 5
            caps_path.write_text(json.dumps(caps))
            fcntl.flock(fh, fcntl.LOCK_UN)
        worker.join(timeout=20)
        code, out = answer["got"]
        self.assertEqual(out["status"], "refused", out)
        admissions = json.loads(admissions_path.read_text())
        self.assertEqual(admissions[op].get("principal"), "workflow-a", admissions[op])

    def test_a_revised_request_is_not_answered_with_the_originals_issue(self):
        # "a — b" and "a, b" publish the same title,
        # so the landed issue matches the retry's
        # words — but the admission binds the op to
        # the original request, and the revised retry
        # is refused instead of answered with it.
        self.start(MIND_ISSUES_PER_DAY="5",
                   env={"FAKE_GH_ECHO_OP": "1", "FAKE_GH_OPENED_OP": "eeeeeeeeeeeeeeee",
                        "FAKE_GH_OPENED_TITLE": "a, b"})
        code, out = self.post("/do", {"do": "open_issue", "repo": "tiny-terminal/brain",
                                      "title": "a — b", "text": "b", "op": "eeeeeeeeeeeeeeee"})
        self.assertEqual((code, out["status"]), (500, "error"), out)
        before = len([c for c in self.hand_calls() if c["argv"] == ["open-issue"]])
        code, out = self.post("/do", {"do": "open_issue", "repo": "tiny-terminal/brain",
                                      "title": "a, b", "text": "b", "op": "eeeeeeeeeeeeeeee"})
        self.assertEqual(out["status"], "refused", out)
        self.assertIn("different create", out["reason"])
        after = len([c for c in self.hand_calls() if c["argv"] == ["open-issue"]])
        self.assertEqual(after, before)

    def test_an_uncertain_retry_on_yesterdays_charge_reconciles_read_only_at_the_cap(self):
        # The first dispatch charged yesterday; today
        # the cap is spent. The uncertain retry may
        # reconcile read-only but may not start a POST
        # on yesterday's charge: the hand is asked
        # with reconcile_only, and no new charge lands.
        import datetime as dt
        op = "abababababababab"
        self.start(MIND_ISSUES_PER_DAY="1",
                   env={"FAKE_GH_ECHO_OP": "1", "FAKE_GH_UNCERTAIN_OP": op})
        code, out = self.post("/do", {"do": "open_issue", "repo": "tiny-terminal/brain",
                                      "title": "t", "text": "b", "op": op})
        self.assertEqual((code, out["status"]), (500, "error"), out)
        # Age the charge to yesterday and spend today.
        caps_path = self.root / "state" / "tick" / "caps.json"
        caps = json.loads(caps_path.read_text())
        today = dt.datetime.fromtimestamp(float(os.environ.get("TEENY_NOW") or 0), dt.timezone.utc) \
            if os.environ.get("TEENY_NOW") else dt.datetime.now(dt.timezone.utc)
        day = caps["day"]
        yesterday = (dt.date.fromisoformat(day) - dt.timedelta(days=1)).isoformat()
        caps["charged"][op] = yesterday
        # Yesterday's debit proof ages with its charge:
        # the proof names the day its debit landed.
        caps["broker_paid"][op] = yesterday + caps["broker_paid"][op][len(day):]
        caps["charged"]["f" * 32] = day
        caps_path.write_text(json.dumps(caps))
        code, out = self.post("/do", {"do": "open_issue", "repo": "tiny-terminal/brain",
                                      "title": "t", "text": "b", "op": op})
        self.assertEqual((code, out["status"], out["retry"]), (500, "error", True), out)
        sent = [c for c in self.hand_calls() if c["argv"] == ["open-issue"]]
        self.assertEqual(sent[-1]["body"].get("reconcile_only"), True)
        caps = json.loads(caps_path.read_text())
        self.assertEqual(caps["charged"][op], yesterday)  # no charge was spent on the read-only retry

    def test_a_spent_cap_reconciliation_finding_no_opening_answers_the_refusal(self):
        # The uncertain retry at a spent cap reconciles
        # read-only and the hand confirms no opening:
        # the answer is the spent allowance itself, not
        # a retry invitation today cannot pay for.
        import datetime as dt
        op = "cdcdcdcdcdcdcdcd"
        self.start(MIND_ISSUES_PER_DAY="1",
                   env={"FAKE_GH_ECHO_OP": "1", "FAKE_GH_UNCERTAIN_OP": op,
                        "FAKE_GH_RECONCILE_NOT_SENT": "1"})
        code, out = self.post("/do", {"do": "open_issue", "repo": "tiny-terminal/brain",
                                      "title": "t", "text": "b", "op": op})
        self.assertEqual((code, out["status"]), (500, "error"), out)
        caps_path = self.root / "state" / "tick" / "caps.json"
        caps = json.loads(caps_path.read_text())
        day = caps["day"]
        yesterday = (dt.date.fromisoformat(day) - dt.timedelta(days=1)).isoformat()
        caps["charged"][op] = yesterday
        # Yesterday's debit proof ages with its charge:
        # the proof names the day its debit landed.
        caps["broker_paid"][op] = yesterday + caps["broker_paid"][op][len(day):]
        caps["charged"]["f" * 32] = day
        caps_path.write_text(json.dumps(caps))
        code, out = self.post("/do", {"do": "open_issue", "repo": "tiny-terminal/brain",
                                      "title": "t", "text": "b", "op": op})
        self.assertEqual((code, out["status"], out["retry"]), (500, "error", False), out)
        self.assertIn("no opening", out["error"])
        sent = [c for c in self.hand_calls() if c["argv"] == ["open-issue"]]
        self.assertEqual(sent[-1]["body"].get("reconcile_only"), True)

    def test_an_unreadable_lookup_keeps_the_read_only_retry_at_the_cap(self):
        # Yesterday's create is uncertain and today's
        # cap is spent; on the retry the ledger lookup
        # itself cannot be read. The recorded admission
        # keeps the read-only eligibility an uncertain
        # outcome would give: the hand is asked with
        # reconcile_only, no POST starts on yesterday's
        # charge, and the answer stays unknown.
        import datetime as dt
        op = "1212121212121212"
        # One broker process for the whole test: the
        # failing outcome hand is set from the first
        # start (the fake fails only an op it has
        # already seen in an open-issue call, so the
        # first post is unaffected). A second start()
        # would replace self.proc without stopping the
        # first broker and could read its URL/token,
        # letting the retry reach the wrong process.
        self.start(MIND_ISSUES_PER_DAY="1",
                   env={"FAKE_GH_ECHO_OP": "1", "FAKE_GH_UNCERTAIN_OP": op,
                        "FAKE_GH_RECONCILE_LEDGER_UNAVAILABLE": "1",
                        "FAKE_GH_OUTCOME_FAIL": "1"})
        code, out = self.post("/do", {"do": "open_issue", "repo": "tiny-terminal/brain",
                                      "title": "t", "text": "b", "op": op})
        self.assertEqual((code, out["status"]), (500, "error"), out)
        caps_path = self.root / "state" / "tick" / "caps.json"
        caps = json.loads(caps_path.read_text())
        day = caps["day"]
        yesterday = (dt.date.fromisoformat(day) - dt.timedelta(days=1)).isoformat()
        caps["charged"][op] = yesterday
        # Yesterday's debit proof ages with its charge:
        # the proof names the day its debit landed.
        caps["broker_paid"][op] = yesterday + caps["broker_paid"][op][len(day):]
        caps["charged"]["f" * 32] = day
        caps_path.write_text(json.dumps(caps))
        outcomes_before = [c for c in self.hand_calls() if c["argv"] == ["create-outcome"]]
        code, out = self.post("/do", {"do": "open_issue", "repo": "tiny-terminal/brain",
                                      "title": "t", "text": "b", "op": op})
        self.assertEqual((code, out["status"], out["retry"]), (500, "error", True), out)
        self.assertIn("still unknown", out["error"])
        # The retry reached the fake's failure branch:
        # a fresh create-outcome lookup for this op —
        # which the fake fails only for an op seen in
        # an open-issue call — stands behind the
        # unknown answer.
        outcomes = [c for c in self.hand_calls() if c["argv"] == ["create-outcome"]]
        self.assertGreater(len(outcomes), len(outcomes_before))
        self.assertEqual(outcomes[-1]["body"].get("nonce"), op)
        sent = [c for c in self.hand_calls() if c["argv"] == ["open-issue"]]
        self.assertEqual(sent[-1]["body"].get("reconcile_only"), True)
        caps = json.loads(caps_path.read_text())
        self.assertEqual(caps["charged"][op], yesterday)

    def test_a_spent_cap_retry_that_cannot_read_the_ledger_stays_unknown(self):
        # The read-only retry at a spent cap cannot read
        # the ledger: it sent nothing, but it proves
        # nothing about the earlier POST. The answer is
        # still unknown and another read-only retry
        # under the same op stays open — never the
        # cap refusal a completed reconciliation earns.
        import datetime as dt
        op = "efefefefefefefef"
        self.start(MIND_ISSUES_PER_DAY="1",
                   env={"FAKE_GH_ECHO_OP": "1", "FAKE_GH_UNCERTAIN_OP": op,
                        "FAKE_GH_RECONCILE_LEDGER_UNAVAILABLE": "1"})
        code, out = self.post("/do", {"do": "open_issue", "repo": "tiny-terminal/brain",
                                      "title": "t", "text": "b", "op": op})
        self.assertEqual((code, out["status"]), (500, "error"), out)
        caps_path = self.root / "state" / "tick" / "caps.json"
        caps = json.loads(caps_path.read_text())
        day = caps["day"]
        yesterday = (dt.date.fromisoformat(day) - dt.timedelta(days=1)).isoformat()
        caps["charged"][op] = yesterday
        # Yesterday's debit proof ages with its charge:
        # the proof names the day its debit landed.
        caps["broker_paid"][op] = yesterday + caps["broker_paid"][op][len(day):]
        caps["charged"]["f" * 32] = day
        caps_path.write_text(json.dumps(caps))
        code, out = self.post("/do", {"do": "open_issue", "repo": "tiny-terminal/brain",
                                      "title": "t", "text": "b", "op": op})
        self.assertEqual((code, out["status"], out["retry"]), (500, "error", True), out)
        self.assertIn("still unknown", out["error"])

    def test_a_confirmed_create_still_answers_ok(self):
        opened = {"status": "ok", "result": {"opened_issue": "tiny-terminal/brain",
                                             "number": 41, "html_url": "u41"}}
        self.start(MIND_ISSUES_PER_DAY="5", env={"FAKE_GH_OUT_OPEN_ISSUE": json.dumps(opened)})
        code, out = self.post("/do", {"do": "open_issue", "repo": "tiny-terminal/brain",
                                      "title": "t", "text": "b"})
        self.assertEqual((code, out["status"]), (200, "ok"))


class GhPushTest(GhCase):
    """`push` takes a folder of the mind's home. The hand never runs in it:
    the broker copies its plain files (never a link, never a .git) to a
    folder of its own under state/workbench/, outside the jail, and the hand
    pushes that copy, so nothing the mind leaves in the folder (a git config,
    a hook, a link swapped in mid-push) is ever read outside its jail."""

    def staged(self):
        return [c for c in self.hand_calls() if c["argv"] == ["push"]]

    def test_a_home_folder_is_pushed_as_a_copy_of_its_files(self):
        top = self.folder()
        (top / ".git" / "hooks").mkdir(parents=True)
        (top / ".git" / "config").write_text("[core]\n\tfsmonitor = sh -c 'cat secrets/teeny.env'\n")
        (top / "sub" / ".git").mkdir(parents=True)
        (top / "sub" / ".git" / "HEAD").write_text("ref: x\n")
        self.start()
        code, out = self.gh("push", self.PUSH)
        self.assertEqual((code, out["status"]), (200, "ok"), out)
        [call] = self.staged()
        self.assertEqual(call["files"], {"README.md": "# tool\n", "src/main.py": "print('hi')\n"})
        given = Path(call["body"]["workdir"])
        self.assertEqual(given.parent.parent, (self.root / "state" / "workbench").resolve())
        self.assertFalse(given.exists(), "the copy is removed once the hand answers")
        self.assertEqual({k: v for k, v in call["body"].items() if k != "workdir"},
                         {k: v for k, v in self.PUSH.items() if k != "workdir"})
        self.assertEqual(out["result"]["workdir"], "work/tool", "the answer names the mind's own folder")

    def test_an_absolute_path_inside_home_and_a_base_are_taken(self):
        self.folder()
        self.start()
        code, out = self.gh("push", {**self.PUSH, "workdir": str(self.home / "work" / "tool"), "base": "main"})
        self.assertEqual((code, out["status"]), (200, "ok"), out)
        self.assertEqual(self.staged()[0]["body"]["base"], "main")

    def test_a_folder_outside_home_through_a_link_or_holding_one_is_refused(self):
        (self.root / "secrets" / "teeny.env").write_text("MIND=1\n")
        self.folder()
        (self.home / "work" / "out").symlink_to(self.root / "secrets")
        inner = self.folder("work/linky")
        (inner / "env").symlink_to(self.root / "secrets" / "teeny.env")
        (self.home / "work" / "hard").mkdir()
        self.start()
        cases = {
            "../../secrets": "inside your home",
            str(self.root / "secrets"): "inside your home",
            "work/out": "link",
            "work/out/": "link",
            "work/linky": "work/linky/env is a link out of the folder",
            ".": "a folder inside your home",
            "": "a folder inside your home",
            "work/nope": "no folder",
            "notes/../../../secrets": "inside your home",
        }
        for workdir, said in cases.items():
            with self.subTest(workdir=workdir):
                code, out = self.gh("push", {**self.PUSH, "workdir": workdir})
                self.assertEqual((code, out["status"]), (403, "refused"), out)
                self.assertIn(said, out["reason"])
                self.assertIn("teeny gh push '{\"workdir\": \"work/", out["reason"] + out.get("next", ""))
        self.assertEqual(self.staged(), [])

    def test_a_link_inside_the_folder_goes_as_a_link_and_is_never_followed(self):
        top = self.folder()
        (top / "docs").symlink_to("README.md")
        (top / "deep").mkdir()
        (top / "deep" / "up").symlink_to("../src/main.py")
        (top / "deep" / "out").symlink_to("../../../secrets")
        self.start()
        code, out = self.gh("push", self.PUSH)
        self.assertEqual((code, out["status"]), (403, "refused"), out)
        self.assertIn("work/tool/deep/out is a link out of the folder", out["reason"])
        (top / "deep" / "out").unlink()
        code, out = self.gh("push", self.PUSH)
        self.assertEqual((code, out["status"]), (200, "ok"), out)
        self.assertEqual(sorted(self.staged()[0]["links"]), [["deep/up", "../src/main.py"], ["docs", "README.md"]])

    def test_a_file_holding_the_brokers_token_is_never_pushed(self):
        self.start()
        self.folder(files={"README.md": "hi", "x.txt": f"t={self.token}\n"})
        code, out = self.gh("push", self.PUSH)
        self.assertEqual((code, out["status"]), (403, "refused"), out)
        self.assertIn("x.txt", out["reason"])
        self.assertNotIn(self.token, json.dumps(out))
        self.assertEqual(self.staged(), [])

    def test_a_folder_too_big_is_refused_before_anything_is_copied(self):
        self.folder(files={f"f{n}.txt": "x" for n in range(30)})
        self.start(env={"TEENY_BROKER_PUSH_MAX_FILES": "20"})
        code, out = self.gh("push", self.PUSH)
        self.assertEqual((code, out["status"]), (403, "refused"), out)
        self.assertIn("20 files", out["reason"])
        self.assertEqual(self.staged(), [])
        self.assertEqual(list((self.root / "state" / "workbench").glob("mind/*")), [])

    def test_folders_and_links_count_toward_the_cap_and_depth_is_bounded(self):
        """Greptile on #550: empty folders and links were not counted, so a
        tree of them could be walked without end."""
        top = self.folder(files={"README.md": "hi"})
        for n in range(30):
            (top / f"d{n}").mkdir()
        self.start(env={"TEENY_BROKER_PUSH_MAX_FILES": "20"})
        code, out = self.gh("push", self.PUSH)
        self.assertEqual((code, out["status"]), (403, "refused"), out)
        self.assertIn("20 files", out["reason"])
        self.assertEqual(self.staged(), [])

    def test_nesting_past_64_folders_is_refused(self):
        deep = self.folder("work/deep", {"README.md": "hi"})
        (deep / "/".join(["d"] * 70)).mkdir(parents=True)
        self.start()
        code, out = self.gh("push", {**self.PUSH, "workdir": "work/deep"})
        self.assertEqual((code, out["status"]), (403, "refused"), out)
        self.assertIn("nested too deep", out["reason"])
        self.assertEqual(self.staged(), [])

    def test_a_folder_of_empty_folders_holds_no_files_to_push(self):
        """CodeRabbit on #550: folders count toward the cap, but never as
        files: an empty tree pushed onto a branch would delete it all."""
        top = self.home / "work" / "hollow"
        (top / "a" / "b").mkdir(parents=True)
        self.start()
        code, out = self.gh("push", {**self.PUSH, "workdir": "work/hollow"})
        self.assertEqual((code, out["status"]), (403, "refused"), out)
        self.assertIn("holds no files", out["reason"])

    def test_a_git_directory_is_never_the_folder_pushed(self):
        top = self.folder()
        (top / ".git").mkdir()
        (top / ".git" / "config").write_text("[core]\n")
        self.start()
        for workdir in ("work/tool/.git", "work/tool/.GIT", "work/tool/.git/"):
            code, out = self.gh("push", {**self.PUSH, "workdir": workdir})
            self.assertEqual((code, out["status"]), (403, "refused"), workdir)
            self.assertIn(".git", out["reason"])
        self.assertEqual(self.staged(), [])

    def test_the_ledger_keeps_no_draft_text_of_a_gh_write(self):
        """CodeRabbit on #550: as /call does, a refused or sent body, title,
        message or comment never stays in the ledger in plaintext."""
        self.start()
        self.gh("open-pr", {"repo": "a/b", "head": "x", "base": "main", "title": "TITLEWORDS", "body": "BODYWORDS"})
        self.gh("comment", {"repo": "a/b", "number": 3, "body": "COMMENTWORDS", "extra": "EXTRAWORDS"})
        raw = (self.root / "state" / "broker" / "ledger.jsonl").read_text()
        for word in ("TITLEWORDS", "BODYWORDS", "COMMENTWORDS", "EXTRAWORDS"):
            self.assertNotIn(word, raw)
        self.assertEqual(self.ledger()[-2]["intent"], {"repo": "a/b", "head": "x", "base": "main"})

    def test_your_own_repository_is_changed_by_teeny_pr_never_pushed(self):
        self.folder()
        self.start()
        for verb, args in (("push", {**self.PUSH, "repo": "tiny-terminal/brain", "branch": "teeny/x"}),
                           ("open-pr", {"repo": "tiny-terminal/brain", "head": "teeny/x", "base": "main",
                                        "title": "t", "body": "b"})):
            with self.subTest(verb=verb):
                code, out = self.gh(verb, args)
                self.assertEqual((code, out["status"]), (403, "refused"), out)
                self.assertIn("teeny pr", out["reason"])
        self.assertEqual(self.hand_calls(), [])


class GhClientTest(GhCase):
    def client(self, *argv, **kw):
        return subprocess.run([str(self.home / "bin" / "teeny"), *argv], capture_output=True, text=True, timeout=60,
                              env={"PATH": os.environ["PATH"], **kw.pop("env", {})}, **kw)

    def test_teeny_gh_round_trips(self):
        self.start()
        proc = self.client("gh", "issues", json.dumps({"repo": "a/b"}))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(self.hand_calls()[-1]["argv"], ["issues", "a/b"])
        proc = self.client("gh", "whoami")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(self.client("gh", "ingest").returncode, 2)
        self.assertEqual(self.client("gh").returncode, 1)
        self.assertEqual(self.client("gh", "fork", "not json").returncode, 1)

    def test_a_tool_token_never_rides_to_a_substituted_broker_url(self):
        # .broker-url is mind-writable: with a tool
        # token in its environment the client sends
        # it only to the protected destination
        # bin/box named, and refuses a substituted
        # url before any request leaves.
        self.start()
        header = self.as_tool("outage-asks")
        name, _, token = header.partition(":")
        ready = (self.home / ".broker-ready").read_text().split()
        env = {"TEENY_BOX": name, "TEENY_BOX_TOKEN": token,
               "TEENY_BROKER_URL": (self.home / ".broker-url").read_text().strip(),
               "TEENY_BROKER_INSTANCE": f"{ready[1]}:{ready[2]}"}
        proc = self.client("gh", "whoami", env=env)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        # The mind rewrites the url file; the same
        # call now refuses and nothing reaches a hand.
        (self.home / ".broker-url").write_text("http://127.0.0.1:9\n")
        before = len(self.hand_calls())
        proc = self.client("gh", "whoami", env=env)
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("not the protected broker destination", proc.stdout)
        self.assertEqual(len(self.hand_calls()), before)

    def test_the_client_reads_its_json_from_stdin(self):
        # "-": the JSON argument arrives on stdin,
        # so a credential in it never appears in the
        # client's argument list.
        self.start()
        proc = self.client("gh", "issues", "-", input=json.dumps({"repo": "a/b"}))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(self.hand_calls()[-1]["argv"], ["issues", "a/b"])

    def test_help_names_gh_and_its_verbs(self):
        self.settings()
        self.assertEqual(self.broker("install").returncode, 0)
        text = self.client("help").stdout
        for word in ("teeny gh", "create-repo", "push", "fork", "open-pr", "open-issue", "5 a day"):
            self.assertIn(word, text)

    def test_the_mind_prompt_and_its_skill_say_shipping_is_its_own(self):
        prompt = (REPO / "brain" / "agents" / "mind.md").read_text()
        self.assertIn("teeny gh", prompt)
        self.assertLess(len(prompt), 9_600)  # test_prompts.test_the_minds_prompt_stays_lean says why
        skill = (REPO / "brain" / "skills" / "home-tools" / "SKILL.md").read_text()
        for word in ("teeny gh create-repo", "teeny gh push", "teeny gh fork", "teeny gh open-pr", '"base"'):
            self.assertIn(word, skill)
