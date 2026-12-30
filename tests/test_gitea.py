"""Synthetic responses at the read-only Gitea transport boundary."""
from io import BytesIO
import json
import os
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import OpenerDirector

from reviewlab import gate, gitea

REPO = "sample/code"
SITE = "http://127.0.0.1:3000/forge"
ROOT = SITE + "/api/v1/repos/" + REPO
PULL = "/pulls/7"
HEAD, BASE = "a" * 40, "b" * 40
REVIEWS = PULL + "/reviews?page=1&limit=50"
STATUSES = "/statuses/" + HEAD + "?page=1&limit=50"
AUTHOR = {"id": 1, "login": "writer"}
REVIEWER = {"id": 2, "login": "peer"}
SERVICE = {"id": 3, "login": "checks"}
TOKEN = "synthetic-test-credential"


def vote(idx=3, **updates):
    return dict({"id": idx, "user": REVIEWER, "commit_id": HEAD, "state": "APPROVED",
                 "dismissed": False, "stale": False, "comments_count": 0}, **updates)


def status(idx, name="ci", **updates):
    return dict({"id": idx, "creator": SERVICE, "status": "success", "context": name,
                 "description": f"PR#7 base={BASE} test"}, **updates)


class GiteaTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, GITEA_TOKEN=TOKEN, GITEA_STATUS_USER="checks",
                         GITEA_TRUSTED_AUTHORS="writer")
        env.start()
        os.environ.pop("GITEA_ACCOUNT_IDS", None)
        self.addCleanup(env.stop)
        transport = patch.object(OpenerDirector, "open", side_effect=self.serve)
        self.http = transport.start()
        self.addCleanup(transport.stop)
        self.policy = dict(gate.read_policy(), reviewers=["Peer"])
        self.pull = {"base": {"ref": "main", "repo": {"id": 7, "full_name": REPO}, "sha": BASE},
                     "head": {"ref": "feature", "repo": {"id": 7, "full_name": REPO}, "sha": HEAD},
                     "number": 7, "state": "open", "merged": False, "mergeable": True, "user": AUTHOR,
                     "title": "PR", "body": "", "draft": False, "review_comments": 0}
        self.pages = {
            PULL: self.pull,
            "/collaborators/writer/permission": {"permission": "admin", "user": AUTHOR},
            "/collaborators/peer/permission": {"permission": "write", "user": REVIEWER},
            REVIEWS: [vote()],
            STATUSES: [status(1), status(2, "ai-review"), status(3, "security")],
        }
        self.counts = {}
        self.second = {}
        self.seen = []

    def serve(self, req, timeout):
        self.assertEqual(req.get_method(), "GET")
        self.assertIsNone(req.data)
        self.assertTrue(req.full_url.startswith(ROOT + "/"))
        self.assertEqual(req.get_header("Authorization"), "token " + TOKEN)
        self.assertNotIn("Authorization", req.headers)
        path = req.full_url[len(ROOT):]
        data = self.second[path] if path in self.seen and path in self.second else self.pages[path]
        self.seen.append(path)
        if isinstance(data, Exception):
            raise data
        out = BytesIO(json.dumps(data).encode())
        out.status = 200
        out.headers = {"X-Total-Count": self.counts.get(path, str(len(data)))}
        return out

    def fetch(self, site=SITE, **kwargs):
        return gitea.collect(site, REPO, 7, self.policy, **kwargs)

    def test_ready_trusted_evidence(self):
        snap = self.fetch(expected_head=HEAD, expected_base=BASE)
        self.assertEqual(snap["approval_ids"], {"peer": 3})
        self.assertTrue(snap["author_trusted"])
        self.assertTrue(gate.decide(snap, {"paths": ["src/a.py"], "lines": 1}, self.policy)["ready"])

    def test_approvals_are_positive_only_for_current_trusted_and_distinct_accounts(self):
        for row in (vote(4, user=AUTHOR), vote(4, user=SERVICE), vote(4, dismissed=True),
                    vote(4, stale=True), vote(4, commit_id=BASE), vote(4, state="PENDING")):
            with self.subTest(row=row):
                self.pages[REVIEWS] = [row]
                self.assertEqual(self.fetch()["approvals"], [])
        self.pages[REVIEWS] = [vote(4), vote(3)]
        self.assertEqual(self.fetch()["approval_ids"], {"peer": 4})
        self.pages[REVIEWS].append(vote(5, dismissed=True))
        self.assertEqual(self.fetch()["approvals"], [])

    def test_account_pins_prevent_login_reuse_and_partial_mapping(self):
        os.environ["GITEA_ACCOUNT_IDS"] = json.dumps({"writer": 1, "peer": 2, "checks": 3})
        self.assertTrue(self.fetch()["author_trusted"])
        self.pages[STATUSES][0]["creator"] = dict(SERVICE, id=99)
        with self.assertRaisesRegex(gitea.GiteaError, "身份"):
            self.fetch()
        os.environ["GITEA_ACCOUNT_IDS"] = json.dumps({"writer": 1, "checks": 3})
        with self.assertRaisesRegex(gitea.GiteaError, "覆盖"):
            self.fetch()

    def test_renames_fail_even_without_pins_during_collection(self):
        for changed in (dict(REVIEWER, login="different"), dict(REVIEWER, id=4)):
            self.pages[REVIEWS] = [vote(1), vote(2, user=changed)]
            with self.assertRaisesRegex(gitea.GiteaError, "身份"):
                self.fetch()

    def test_service_account_separate_from_human_identities(self):
        self.policy["reviewers"] = ["Checks"]
        with self.assertRaises(gitea.GiteaError):
            self.fetch()
        self.http.assert_not_called()

    def test_status_service_cannot_attest_its_own_change(self):
        self.pull["user"] = SERVICE
        with self.assertRaisesRegex(gitea.GiteaError, "检查账号"):
            self.fetch()

    def test_human_lists_and_live_permissions(self):
        self.pages["/collaborators/peer/permission"]["permission"] = "read"
        self.assertEqual(self.fetch()["approvals"], [])
        os.environ.pop("GITEA_TRUSTED_AUTHORS")
        snap = self.fetch()
        self.assertFalse(snap["author_trusted"])
        self.assertFalse(gate.decide(snap, {"paths": ["docs/a.md"], "lines": 1}, self.policy)["ready"])

    def test_against_is_not_hidden_by_outdated_vote_or_allowlist(self):
        self.pages[REVIEWS] = [vote(2, state="REQUEST_CHANGES"), vote(3, commit_id=BASE)]
        self.policy["reviewers"] = []
        self.assertEqual(self.fetch()["changes_requested"], ["peer"])
        self.pages[REVIEWS].append(vote(4))
        self.assertEqual(self.fetch()["changes_requested"], [])
        self.assertEqual(self.fetch()["approvals"], [])

    def test_stale_objection_active_until_resolution(self):
        self.pages[REVIEWS] = [vote(2, state="REQUEST_CHANGES", stale=True, commit_id=BASE),
                               vote(3, state="COMMENT"), vote(4, stale=True)]
        snapshot = self.fetch()
        self.assertIn("changes_requested", gate.decide(snapshot, {"paths": ["docs/a.md"], "lines": 1},
                                                        self.policy)["blockers"])
        self.pages[REVIEWS][0]["dismissed"] = True
        self.assertEqual(self.fetch()["changes_requested"], [])
        self.assertEqual(self.fetch()["approvals"], [])

    def test_text_approvals_do_not_count_as_inline_threads(self):
        self.pull["review_comments"] = 2
        self.pages[REVIEWS] = [vote(1, body="Reviewed"), vote(2, body="Approved")]
        self.assertEqual(self.fetch()["unresolved_threads"], 0)
        self.pages[REVIEWS][1]["stale"] = True
        result = self.fetch()
        self.assertEqual(result["unresolved_threads"], 0)
        self.assertEqual(result["approvals"], [])

    def test_multiple_inline_comments_in_one_review(self):
        self.pull["review_comments"] = 1
        self.pages[REVIEWS] = [vote(state="COMMENT", comments_count=2)]
        self.pages[PULL + "/reviews/3/comments"] = [
            {"id": 12, "pull_request_review_id": 3, "resolver": REVIEWER},
            {"id": 13, "pull_request_review_id": 3, "resolver": None},
        ]
        snapshot = self.fetch()
        self.assertEqual(snapshot["unresolved_threads"], 1)
        self.assertIn("unresolved_threads", gate.decide(snapshot, {"paths": ["docs/a.md"], "lines": 1},
                                                       self.policy)["blockers"])

    def test_inline_comments_must_be_verifiably_resolved(self):
        path = PULL + "/reviews/3/comments"
        self.pull["review_comments"] = 2
        self.assertIsNone(self.fetch()["unresolved_threads"])
        self.pull["review_comments"] = 1
        self.pages[REVIEWS] = [vote(comments_count=1)]
        self.pages[path] = [{"id": 12, "pull_request_review_id": 3}]
        self.assertIsNone(self.fetch()["unresolved_threads"])
        self.pages[path][0]["resolver"] = None
        self.assertEqual(self.fetch()["unresolved_threads"], 1)
        self.pages[path][0]["resolver"] = REVIEWER
        self.assertEqual(self.fetch()["unresolved_threads"], 0)

    def test_last_status_creator_and_base_binding(self):
        for fields, expected in (({"status": "pending"}, "pending"), ({"status": "failure"}, "fail"),
                                 ({"creator": AUTHOR}, "unknown"), ({"description": f"PR#2 base={BASE}"}, "unknown"),
                                 ({"description": f"PR#7 base={HEAD}"}, "unknown"), ({"status": "warning"}, "unknown")):
            with self.subTest(fields=fields):
                self.pages[STATUSES] = [status(4, **fields), status(1)]
                self.assertEqual(self.fetch()["checks"], {"ci": expected, "security": "unknown",
                                                           "ai-review": "unknown"})

    def test_paging_handles_server_limit_and_rejects_truncation_or_duplicates(self):
        page2 = REVIEWS.replace("page=1", "page=2")
        self.counts[REVIEWS] = self.counts[page2] = "2"
        self.pages[page2] = [vote(8, state="REQUEST_CHANGES")]
        self.assertEqual(self.fetch()["changes_requested"], ["peer"])
        for rows in ([], [vote()]):
            self.pages[page2] = rows
            with self.assertRaises(gitea.GiteaError):
                self.fetch()
        self.counts[REVIEWS] = None
        with self.assertRaises(gitea.GiteaError):
            self.fetch()

    def test_host_and_credential_boundaries(self):
        for site in ("http://example.org", "http://localhost", "https://user@site", "https://site?debug",
                     "http://127.0.0.1%40site", "https://site/../path", "https://site/#frag"):
            with self.subTest(site=site), self.assertRaises(gitea.GiteaError):
                self.fetch(site)
        self.http.assert_not_called()
        self.pages[PULL] = HTTPError(SITE, 302, TOKEN, {}, None)
        with self.assertRaises(gitea.GiteaError) as err:
            self.fetch()
        self.assertNotIn(TOKEN, str(err.exception))
        self.assertTrue(any(isinstance(h, gitea.NoRedirect) for h in gitea._Client(SITE, REPO).opener.handlers))

    def test_inconsistent_or_retargeted_pr(self):
        for kwargs in ({"expected_head": BASE}, {"expected_base": HEAD}):
            with self.assertRaises(gitea.GiteaError):
                self.fetch(**kwargs)
        for path, after in ((PULL, dict(self.pull, title="changed")), (REVIEWS, []), (STATUSES, [])):
            self.seen.clear()
            self.second = {path: after}
            with self.assertRaises(gitea.GiteaError):
                self.fetch()
        self.second.clear()
        self.pull["head"]["repo"]["id"] = 8
        with self.assertRaises(gitea.GiteaError):
            self.fetch()

    def test_actual_merge_only(self):
        self.pull.update(merge_commit_sha="c" * 40)
        self.assertIsNone(self.fetch()["merge_sha"])
        self.pull.update(state="closed", merged=True)
        self.assertEqual(self.fetch()["merge_sha"], "c" * 40)
