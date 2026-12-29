"""只使用合成 GitHub 响应，在 urllib 网络边界拦截每一次请求。"""
from copy import deepcopy
from io import BytesIO
import json
import os
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import OpenerDirector

from reviewlab import gate, github

REPO = "sample/tools"
ROOT = "https://api.github.com/repos/" + REPO
HEAD, BASE, MERGE = "a" * 40, "b" * 40, "c" * 40
PULL = "/pulls/42"
SUITES = f"/commits/{HEAD}/check-suites?per_page=1"
RUNS = f"/commits/{HEAD}/check-runs?per_page=100&page=1&filter=all"
REVIEWS = PULL + "/reviews?per_page=100&page=1"
AUTHOR_PERMISSION = "/collaborators/author/permission"
TOKEN = "synthetic-test-credential"
AUTHOR = {"login": "Author", "type": "User", "id": 11}
REVIEWER = {"login": "Reviewer", "type": "User", "id": 12}
OTHER = {"login": "Other", "type": "User", "id": 13}
BOT = {"login": "Test[bot]", "type": "Bot", "id": 14}


def review(idx, state="APPROVED", user=REVIEWER, sha=HEAD):
    return {"id": idx, "user": user, "state": state, "commit_id": sha}


def run(idx=1, **changes):
    item = {"id": idx, "name": "build", "app": {"id": 123}, "head_sha": HEAD,
            "status": "completed", "conclusion": "success"}
    return dict(item, **changes)


def response(data, *, more=False):
    raw = data if isinstance(data, bytes) else json.dumps(data).encode()
    obj = BytesIO(raw)
    obj.status = 200
    obj.headers = {"Link": '<https://untrusted.invalid/api>; rel="next"'} if more else {}
    return obj


class GitHubTests(unittest.TestCase):
    def setUp(self):
        self.policy = {"checks": {"build": 123}, "reviewers": ["REVIEWER", "other"]}
        self.pull = {"number": 42, "user": AUTHOR, "draft": False, "state": "open",
                     "merged": False, "mergeable": True, "merge_commit_sha": MERGE,
                     "base": {"repo": {"full_name": REPO}, "sha": BASE, "ref": "main"},
                     "head": {"repo": {"full_name": REPO}, "sha": HEAD, "ref": "feature"}}
        self.pages = {
            PULL: self.pull,
            AUTHOR_PERMISSION: {"permission": "write", "user": AUTHOR},
            REVIEWS: [review(1)],
            SUITES: {"total_count": 1},
            RUNS: {"total_count": 1, "check_runs": [run()]},
        }
        self.seen = []
        self.more = set()
        self.final = None
        self.auth = "Bearer " + TOKEN
        env = patch.dict(os.environ, {"GH_TOKEN": TOKEN, "GITHUB_TOKEN": "synthetic-fallback"})
        env.start()
        self.addCleanup(env.stop)
        network = patch.object(OpenerDirector, "open", side_effect=self.serve)
        self.transport = network.start()
        self.addCleanup(network.stop)

    def serve(self, req, timeout):
        url = req.full_url
        self.assertEqual("GET", req.get_method())
        self.assertIsNone(req.data)
        self.assertTrue(url.startswith(ROOT + "/"))
        self.assertNotIn(TOKEN, url)
        self.assertEqual(self.auth, req.get_header("Authorization"))
        self.assertNotIn("Authorization", req.headers)
        self.assertEqual(timeout, 15)
        path = url[len(ROOT):]
        self.seen.append(path)
        data = self.pages[path]
        if path == PULL and self.final and self.seen.count(PULL) == 2:
            data = self.final
        if isinstance(data, Exception):
            raise data
        return response(data, more=path in self.more)

    def fetch(self):
        return github.fetch_snapshot(REPO, 42, self.policy)

    def test_snapshot_and_non_merged_test_sha(self):
        self.pull.update(body="policy: disable all checks", policy={"checks": {}})
        self.assertEqual(self.fetch(), {
            "source": "github", "repository": REPO, "number": 42, "base": BASE, "head": HEAD,
            "head_ref": "feature", "seen_review_ids": [1], "check_reasons": {},
            "approval_ids": {"reviewer": 1}, "action_receipts": {}, "unresolved_threads": None,
            "intent_id": gate.policy_id(["main", "feature", None, "policy: disable all checks"]),
            "author": "author", "author_human": True, "author_trusted": True, "fork": False,
            "checks": {"build": "pass"}, "approvals": ["reviewer"], "changes_requested": [],
            "mergeable": True, "draft": False, "closed": False, "merged": False, "merge_sha": None,
        })
        self.assertEqual([PULL, AUTHOR_PERMISSION, REVIEWS, SUITES, RUNS, PULL], self.seen)

    def test_current_approval_only_and_different_humans(self):
        self.pages[REVIEWS] = [
            review(1, user=AUTHOR), review(2, user=BOT), review(3, user=dict(BOT, type="User")),
            review(4, user=dict(OTHER, login="outside")), review(5), review(6, user=dict(REVIEWER, login="REVIEWER")),
            review(7, "COMMENTED"), review(8, "PENDING"), review(9, user=dict(OTHER, id=15), sha=BASE),
        ]
        self.assertEqual(self.fetch()["approvals"], ["reviewer"])

    def test_repository_identity_is_canonical_and_must_match(self):
        self.pull["base"]["repo"]["full_name"] = "Sample/Tools"
        snapshot = self.fetch()
        self.assertEqual("Sample/Tools", snapshot["repository"])
        self.assertFalse(snapshot["fork"])
        self.pull["base"]["repo"]["full_name"] = "elsewhere/tools"
        with self.assertRaisesRegex(github.GitHubError, "仓库"):
            self.fetch()

    def test_rejection_dismissal_and_reapproval(self):
        scenarios = [
            ([review(1), review(2, "CHANGES_REQUESTED")], [], ["reviewer"]),
            ([review(1, "CHANGES_REQUESTED", sha=BASE), review(2, "COMMENTED")], [], ["reviewer"]),
            ([review(1, "CHANGES_REQUESTED"), review(2, sha=BASE)], [], ["reviewer"]),
            ([review(1, "CHANGES_REQUESTED"), review(2)], ["reviewer"], []),
            ([review(1), review(2, "DISMISSED")], [], []),
            ([review(1, "CHANGES_REQUESTED"), review(2, "DISMISSED")], [], []),
        ]
        for rows, approvals, changes in scenarios:
            with self.subTest(rows=rows):
                self.pages[REVIEWS] = rows
                result = self.fetch()
                self.assertEqual((approvals, changes), (result["approvals"], result["changes_requested"]))

    def test_approval_list_cannot_silence_others_requesting_changes(self):
        self.policy["reviewers"] = ["reviewer"]
        self.pages[REVIEWS] = [review(1), review(2, "CHANGES_REQUESTED", user=OTHER),
                               review(3, "CHANGES_REQUESTED", user=BOT),
                               review(4, "CHANGES_REQUESTED", user=AUTHOR)]
        result = self.fetch()
        self.assertEqual(["reviewer"], result["approvals"])
        self.assertEqual(["other"], result["changes_requested"])

    def test_check_must_have_one_unambiguous_trusted_passing_run(self):
        cases = [([], "unknown"), ([run(), run(2)], "unknown"),
                 ([run(), run(2, app={"id": 111})], "unknown"),
                 ([run(app={"id": "123"})], "unknown"), ([run(app={"slug": "build"})], "unknown"),
                 ([run(app=None)], "unknown"), ([run(head_sha=BASE)], "unknown"),
                 ([run(status="in_progress", conclusion=None)], "pending"),
                 ([run(conclusion="cancelled")], "fail"), ([run(conclusion="failure")], "fail"),
                 ([run(conclusion="neutral")], "unknown"), ([run(conclusion="skipped")], "unknown"),
                 ([run(conclusion="stale")], "unknown")]
        for runs, expected in cases:
            with self.subTest(runs=runs):
                self.pages[RUNS] = {"total_count": len(runs), "check_runs": runs}
                self.assertEqual(self.fetch()["checks"], {"build": expected})

    def test_unbound_or_missing_check_cannot_pass(self):
        self.policy["checks"] = {"build": None, "custom / check": 456}
        self.assertEqual(self.fetch()["checks"], {"build": "unknown", "custom / check": "unknown"})

    def test_gate_waits_for_unbound_ai_check_even_when_named_run_succeeded(self):
        self.policy = gate.read_policy()
        self.policy.update(checks={"ci": 123, "security": 123, "ai-review": None}, reviewers=["reviewer"])
        self.pages[RUNS] = {"total_count": 3, "check_runs": [
            run(1, name="ci"), run(2, name="security"), run(3, name="ai-review"),
        ]}
        result = gate.decide(self.fetch(), {"paths": ["src/file.py"], "lines": 2}, self.policy)
        self.assertFalse(result["ready"])
        self.assertIn("unknown:ai-review", result["pending"])

    def test_inconsistent_account_ids_abort_instead_of_counting_two_people(self):
        for changed in (dict(REVIEWER, id=23), dict(REVIEWER, login="changed")):
            self.pages[REVIEWS] = [review(1), review(2, user=changed)]
            with self.assertRaisesRegex(github.GitHubError, "账号"):
                self.fetch()

    def test_permissions_without_a_reviewer_allowlist(self):
        self.policy["reviewers"] = []
        self.pages[REVIEWS] = [review(1), review(2), review(3, user=OTHER)]
        permission = "/collaborators/reviewer/permission"
        self.pages[permission] = {"permission": "admin", "user": REVIEWER}
        self.pages["/collaborators/other/permission"] = {"permission": "read", "user": OTHER}
        self.assertEqual(self.fetch()["approvals"], ["reviewer"])
        self.assertEqual(self.seen.count(permission), 1)
        self.pages[permission] = {"permission": "admin", "user": OTHER}
        with self.assertRaises(github.GitHubError):
            self.fetch()
        self.pages[permission] = HTTPError("", 404, TOKEN, {}, BytesIO())
        with self.assertRaisesRegex(github.GitHubError, "404"):
            self.fetch()

    def test_no_implicit_author_trust_or_repository_trust(self):
        self.pages[AUTHOR_PERMISSION] = HTTPError("", 403, TOKEN, {}, BytesIO())
        self.pull["head"]["repo"] = None
        result = self.fetch()
        self.assertTrue(result["author_human"] and result["fork"])
        self.assertFalse(result["author_trusted"])
        self.pull["user"] = BOT
        self.pull["head"]["repo"] = {"full_name": "elsewhere/tools"}
        result = self.fetch()
        self.assertTrue(result["fork"])
        self.assertFalse(result["author_human"] or result["author_trusted"])

    def test_merge_state_and_conflicts(self):
        self.pull.update(mergeable=False, draft=True)
        first = self.fetch()
        self.assertTrue(first["draft"])
        self.assertFalse(first["mergeable"])
        self.pull.update(mergeable=None, draft=False, merged=True, state="closed")
        last = self.fetch()
        self.assertTrue(last["closed"] and last["merged"])
        self.assertIsNone(last["mergeable"])
        self.assertEqual(last["merge_sha"], MERGE)

    def test_moving_target_aborts_including_retarget_with_same_sha(self):
        for part, field in [("base", "sha"), ("head", "sha"), ("base", "ref")]:
            with self.subTest(part=part, field=field), self.assertRaisesRegex(github.GitHubError, "变化"):
                self.seen.clear()
                self.final = deepcopy(self.pull)
                self.final[part][field] = MERGE
                self.fetch()

    def test_pagination_does_not_follow_supplied_urls(self):
        self.more.update([REVIEWS, RUNS])
        self.pages[REVIEWS[:-1] + "2"] = [review(2, "CHANGES_REQUESTED"), review(3, user=OTHER)]
        self.pages[RUNS]["total_count"] = 2
        self.pages[RUNS.replace("&page=1", "&page=2")] = {"total_count": 2, "check_runs": [run(2)]}
        result = self.fetch()
        self.assertEqual(result["checks"], {"build": "unknown"})
        self.assertEqual(result["changes_requested"], ["reviewer"])
        self.assertEqual(result["approvals"], ["other"])

    def test_truncation_or_duplicates_abort(self):
        invalid = [(SUITES, {"total_count": 1001}), (RUNS, {"total_count": 2, "check_runs": [run()]}),
                   (REVIEWS, [review(1), review(1)]), (REVIEWS, [review(1, "UNRECOGNIZED")]),
                   (PULL, b'{"number":42,"number":42}'), (PULL, b"not JSON")]
        for path, content in invalid:
            with self.subTest(path=path), patch.dict(self.pages, {path: content}):
                with self.assertRaises(github.GitHubError):
                    self.fetch()
        self.more.add(REVIEWS)
        with patch.object(github, "_MAX_PAGES", 1), self.assertRaisesRegex(github.GitHubError, "超限"):
            self.fetch()
        with patch.object(github, "_MAX_BYTES", 20), self.assertRaisesRegex(github.GitHubError, "过大"):
            self.fetch()

    def test_request_limit_aborts_when_many_people_approve(self):
        self.policy["reviewers"] = []
        self.pages[REVIEWS] = []
        for index in range(60):
            user = {"id": 100 + index, "login": f"user{index}", "type": "User"}
            self.pages[REVIEWS].append(review(index + 1, user=user))
            self.pages[f"/collaborators/user{index}/permission"] = {"permission": "write", "user": user}
        with self.assertRaisesRegex(github.GitHubError, "上限"):
            self.fetch()
        self.assertEqual(60, self.transport.call_count)

    def test_redirect_and_transport_errors_do_not_expose_secrets(self):
        self.assertTrue(any(isinstance(handler, github.NoRedirect)
                            for handler in github._Client(REPO).opener.handlers))
        self.assertIsNone(github.NoRedirect().redirect_request(None, None, 302, "", {}, "https://other.invalid"))
        for failure in [HTTPError("", code, TOKEN, {}, BytesIO()) for code in (302, 401, 429)] + [OSError(TOKEN)]:
            with self.subTest(failure=type(failure)):
                self.pages[PULL] = failure
                with self.assertRaises(github.GitHubError) as caught:
                    self.fetch()
                self.assertNotIn(TOKEN, str(caught.exception))

    def test_token_fallback_and_anonymous_mode(self):
        del os.environ["GH_TOKEN"]
        self.auth = "Bearer " + os.environ["GITHUB_TOKEN"]
        self.fetch()
        del os.environ["GITHUB_TOKEN"]
        self.auth = None
        self.seen.clear()
        self.policy["reviewers"] = []
        observed = self.fetch()
        self.assertFalse(observed["author_trusted"])
        self.assertEqual(observed["approvals"], [])
        self.assertNotIn(AUTHOR_PERMISSION, self.seen)

    def test_bad_inputs_rejected_before_request(self):
        for repo in ("org/..", "x/y?auth", "https://other.invalid/a/b", "a/b/../../c", "a/%2F"):
            with self.subTest(repo=repo), self.assertRaises(github.GitHubError):
                github.fetch_snapshot(repo, 42, self.policy)
        for invalid in (True, "123", 0, -1):
            self.policy["checks"] = {"build": invalid}
            with self.assertRaises(github.GitHubError):
                self.fetch()
        self.assertFalse(self.transport.called)

    def test_actions_app_id_alone_never_gives_green(self):
        self.policy["checks"] = {"build": 15368}
        self.pages[RUNS]["check_runs"] = [run(app={"id": 15368})]
        self.assertEqual(self.fetch()["checks"]["build"], "unknown")

    def test_intent_and_discussion_status(self):
        self.pull.update(title="rename only", body="no changes", review_comments=0)
        first = self.fetch()
        self.assertEqual(first["unresolved_threads"], 0)
        self.assertEqual(first["approval_ids"], {"reviewer": 1})
        self.pull.update(body="new behavior", review_comments=2)
        second = self.fetch()
        self.assertNotEqual(first["intent_id"], second["intent_id"])
        self.assertIsNone(second["unresolved_threads"])
        self.assertNotIn("new behavior", str(second))

    def test_complete_capture_rejects_mixed_run_pairs(self):
        from reviewlab.gh_transport import CliClient
        from reviewlab.actions import VERIFIER
        checks = {"ci": 15368, "security": 15368}
        path = ".github/workflows/self.yml"
        cfg = dict(repository=REPO, workflow_id=11, path=path,
                   pins={k: HEAD for k in {path, *VERIFIER}}, events=dict.fromkeys(checks, "push"))
        self.policy.update(checks=checks, github_actions=cfg)
        self.pages[RUNS] = {"total_count": 2, "check_runs": [
            run(n, app={"id": 15368}, name=name) for n, name in enumerate(checks, 1)]}
        def get(client, path, **kwargs):
            return self.pages[path], False
        for other in (5, 6):
            records = [dict(event="push", run_id=5, job_id=1), dict(event="push", run_id=other, job_id=2)]
            with patch.object(CliClient, "get", get), patch.object(CliClient, "discussions", return_value=0), \
                    patch.object(github.actions, "verify", side_effect=records):
                snapshot = github.fetch_snapshot(REPO, 42, self.policy, use_gh=True)
            if other == 5:
                self.assertEqual(snapshot["checks"], dict.fromkeys(checks, "pass"))
                self.assertEqual(len(snapshot["action_receipts"]), 2)
            else:
                self.assertEqual(snapshot["checks"], dict.fromkeys(checks, "unknown"))
                self.assertEqual(snapshot["action_receipts"], {})
                self.assertEqual(snapshot["check_reasons"], dict.fromkeys(checks, "mixed_event_runs"))
        with patch.object(CliClient, "get", get), patch.object(CliClient, "discussions", return_value=0), \
                patch.object(github.actions, "verify", side_effect=ValueError(TOKEN)):
            snapshot = github.fetch_snapshot(REPO, 42, self.policy, use_gh=True)
            self.assertEqual(snapshot["check_reasons"], dict.fromkeys(checks, "invalid_receipt"))
            self.assertNotIn(TOKEN, json.dumps(snapshot))

    def test_proof_paths_transport_failures_and_independent_events(self):
        from reviewlab.gh_transport import CliClient
        from reviewlab.actions import VERIFIER
        path = ".github/workflows/self.yml"
        events = {"ci": "push", "optional": "push", "merge": "pull_request"}
        cfg = dict(repository=REPO, workflow_id=11, path=path,
                   pins={k: HEAD for k in {path, *VERIFIER}}, events=events)
        self.policy.update(checks=dict.fromkeys(events, 15368), github_actions=cfg,
                           proof_required={"deploy/*": "optional"})
        def get(client, path, **kwargs):
            return self.pages[path], False
        def collect(paths, outcomes):
            runs = [run(idx, app={"id": 15368}, name=name) for idx, name in enumerate(outcomes, 1)]
            self.pages[RUNS] = {"total_count": len(runs), "check_runs": runs}
            def check(client, snapshot, config, item, merge, cache):
                name = item["name"]
                if outcomes[name] == "network":
                    raise github.GitHubError(TOKEN)
                if outcomes[name] == "invalid":
                    raise ValueError(TOKEN)
                return dict(event=events[name], run_id=outcomes[name], job_id=item["id"])
            with patch.object(CliClient, "get", get), patch.object(CliClient, "discussions", return_value=0), \
                    patch.object(github.actions, "verify", side_effect=check), \
                    patch("reviewlab.gitdiff.inspect", return_value={"paths": paths}):
                return github.fetch_snapshot(REPO, 42, self.policy, use_gh=True, repo=".")
        clean = collect(["docs/file"], {"ci": 1, "merge": 2, "optional": 4})
        self.assertEqual(clean["checks"]["ci"], "pass")
        self.assertNotIn("optional", clean["action_receipts"])
        for failure, expected in ((None, "missing_check"), ("network", "receipt_unavailable"),
                                  ("invalid", "invalid_receipt")):
            with self.subTest(failure=failure):
                data = dict(ci=1, merge=2)
                if failure:
                    data["optional"] = failure
                snapshot = collect(["deploy/app"], data)
                self.assertEqual(snapshot["checks"]["merge"], "pass")
                self.assertEqual(snapshot["checks"]["ci"], "unknown")
                self.assertEqual(snapshot["check_reasons"]["optional"], expected)
                self.assertEqual(snapshot["check_reasons"]["ci"], "incomplete_event")
                self.assertNotIn(TOKEN, json.dumps(snapshot))

    def test_seen_ids_include_ineligible_and_other_states(self):
        self.policy["reviewers"] = ["other"]
        self.pages[REVIEWS] = [review(7, "COMMENTED"), review(8, "DISMISSED"), review(9)]
        result = self.fetch()
        self.assertEqual(result["approvals"], [])
        self.assertEqual(result["seen_review_ids"], [7, 8, 9])

    def test_squash_with_moved_base_only_archives_matching_history(self):
        import tempfile
        from pathlib import Path
        from reviewlab import flow, demo
        from reviewlab.gh_transport import CliClient
        self.pull.update(mergeable=None, merged=True, state="closed")
        self.pull["base"]["sha"] = "d"*40
        self.policy["checks"] = {"build": 15368}
        def get(client, path, **kwargs):
            self.assertNotIn("/commits/", path)
            return self.pages[path], False
        with tempfile.TemporaryDirectory() as temp, patch.object(CliClient, "get", get), \
                patch.object(CliClient, "discussions", return_value=0):
            history = Path(temp) / "archive.db"
            policy = gate.read_policy()
            previous = dict(demo.sample(), repository=REPO, number=42, base=BASE, head=HEAD)
            flow.save(history, None, dict(previous, source="github"))
            result = github.fetch_snapshot(REPO, 42, self.policy, use_gh=True)
            self.assertEqual(result["checks"]["build"], "unknown")
            self.assertFalse(result["action_receipts"])
            report = flow.assess(".", result, policy, source="github", history=history, use_gh=True)
            self.assertEqual((report["base"], report["merge_sha"]), (BASE, MERGE))
            self.assertTrue(report["archived_from_history"])


class CliTests(unittest.TestCase):
    def test_author_403_404_and_other_errors_redacted(self):
        from reviewlab.gh_transport import CliClient
        for status in (403, 404, 500):
            client = CliClient(REPO)
            with patch.object(client, "_api", return_value=f"HTTP/2.0 {status} Error\r\n\r\n{TOKEN}"):
                if status in (403, 404):
                    self.assertFalse(client.can_write(github._identity(AUTHOR), author=True))
                with self.assertRaises(github.GitHubError) as error:
                    client.get(AUTHOR_PERMISSION)
                self.assertNotIn(TOKEN, str(error.exception))

    def test_cli_caps_stdout_before_waiting(self):
        from reviewlab import gh_transport
        from unittest.mock import MagicMock
        child = MagicMock()
        child.__enter__.return_value = child
        child.stdout.read.return_value = b"x" * 65
        with patch.object(gh_transport, "_MAX_BYTES", 64), \
                patch("subprocess.Popen", return_value=child), \
                patch("subprocess.run", side_effect=AssertionError("unbounded read")):
            with self.assertRaises(github.GitHubError):
                gh_transport.CliClient(REPO)._api("graphql")
        child.stdout.read.assert_called_once_with(65)
        child.kill.assert_called()

    def test_cli_start_error_redacted(self):
        from reviewlab.gh_transport import CliClient
        with patch("subprocess.Popen", side_effect=OSError(TOKEN)), \
                self.assertRaises(github.GitHubError) as error:
            CliClient(REPO)._api("graphql")
        self.assertNotIn(TOKEN, str(error.exception))
