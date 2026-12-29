import json
import unittest
from copy import deepcopy

from reviewlab import actions

REPO = "example/widget"
BASE, HEAD, MERGE, ROOT = (v*40 for v in "abcd")
PATH = ".github/workflows/check.yml"
PIN = "e" * 40


class ActionsTests(unittest.TestCase):
    def setUp(self):
        self.config = dict(repository=REPO, path=PATH, workflow_id=11, pins={PATH: PIN},
                           events={"test": "pull_request"})
        self.snapshot = dict(repository=REPO, number=3, base=BASE, head=HEAD, fork=False, head_ref="feature")
        self.check = dict(name="test", status="completed", conclusion="success", check_suite={"id": 5}, id=9, head_sha=HEAD,
                          details_url=f"https://github.com/{REPO}/actions/runs/4/job/9")
        self.run = dict(id=4, head_branch="feature", path=PATH, workflow_id=11, check_suite_id=5, head_sha=HEAD,
                        repository={"full_name": REPO}, head_repository={"full_name": REPO},
                        event="pull_request", status="completed", conclusion="success", run_attempt=1,
                        pull_requests=[dict(number=3, base={"sha": BASE}, head={"sha": HEAD})])
        self.report = dict(event="pull_request", base=BASE, head=HEAD, merge_base=ROOT, tested=MERGE)
        self.tree = dict(truncated=False, tree=[dict(path=PATH, type="blob", mode="100644", sha=PIN)])
        self.job = dict(id=9, run_id=4, run_attempt=1, name="test", head_branch="feature", head_sha=HEAD,
                        status="completed", conclusion="success",
                        check_run_url=f"https://api.github.com/repos/{REPO}/check-runs/9")
        self.responses = {"/actions/jobs/9": self.job, "/actions/runs/4": self.run, f"/git/trees/{MERGE}?recursive=1": self.tree,
                          f"/commits/{MERGE}": dict(sha=MERGE, parents=[{"sha": BASE}, {"sha": HEAD}]),
                          f"/compare/{BASE}...{HEAD}?per_page=1": dict(merge_base_commit={"sha": ROOT})}

    def get(self, url):
        return self.responses[url], False

    def job_log(self, job):
        self.assertEqual(job, 9)
        return "2026-01-01T00:00:00.000Z " + json.dumps(self.report)

    def verify(self):
        return actions.verify(self, self.snapshot, self.config, self.check, MERGE, {})

    def test_pins_and_event(self):
        self.assertEqual(self.verify()["tested"], MERGE)
        for obj, key, value in ((self.run, "path", "other"), (self.run, "workflow_id", 12),
                                (self.run, "event", "push"), (self.run, "head_sha", BASE),
                                (self.run, "pull_requests", []), (self.check, "id", 8),
                                (self.run, "head_repository", {"full_name": "other/repo"}),
                                (self.run, "check_suite_id", 6), (self.report, "tested", HEAD),
                                (self.report, "merge_base", HEAD), (self.report, "head", BASE),
                                (self.tree, "truncated", True), (self.tree["tree"][0], "sha", HEAD)):
            before = deepcopy(obj[key])
            with self.subTest(key=key), self.assertRaises(ValueError):
                obj[key] = value
                self.verify()
            obj[key] = before

    def test_push_only_tests_head(self):
        self.run.update(event="push", pull_requests=[])
        self.config["events"]["test"] = "push"
        self.responses[f"/git/trees/{HEAD}?recursive=1"] = self.tree
        self.report = dict(event="push", head=HEAD, tested=HEAD)
        self.assertEqual(self.verify()["tested"], HEAD)
        self.report.update(tested=MERGE)
        with self.assertRaises(ValueError):
            self.verify()

    def test_job_parent_run_and_event_must_agree(self):
        for target, field, bad in ((self.job, "name", "other"), (self.job, "id", 22),
                                   (self.job, "run_id", 7), (self.job, "run_attempt", 2),
                                   (self.job, "head_branch", "other"), (self.job, "head_sha", BASE),
                                   (self.job, "status", "in_progress"), (self.job, "conclusion", "failure"),
                                   (self.job, "check_run_url", "https://example.invalid"),
                                   (self.run, "head_branch", "other"), (self.run, "conclusion", "failure"),
                                   (self.run, "run_attempt", 2), (self.run, "event", "pull_request_target")):
            before = target[field]
            with self.subTest(field=field), self.assertRaises(ValueError):
                target[field] = bad
                self.verify()
            target[field] = before
        self.responses[f"/commits/{MERGE}"]["parents"].reverse()
        with self.assertRaises(ValueError):
            self.verify()

    def test_unpinned_loader_rejected(self):
        with self.assertRaises(ValueError):
            actions.validate(self.config, {"test": actions.APP_ID})
