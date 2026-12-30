"""Read-only Gitea CLI through the actual decision, history and outcome layers."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import unittest
from unittest.mock import patch

from reviewlab import flow, gate, gitea, outcomes, render
from reviewlab.__main__ import main
from tests import test_flow, test_ship

URL = "https://forge.example.org"


class GiteaFlowTests(unittest.TestCase):
    git = test_flow.FlowTests.git
    change = test_flow.FlowTests.change

    def setUp(self):
        test_flow.FlowTests.setUp(self)
        self.snapshot.update(source="gitea", head=self.change("if paused: return\nsave()\n"),
                             approval_ids={"peer": 3}, approvals=["peer"], status_ids={"ci": 2})
        self.args = ["ship", "--gitea-url", URL, "--gitea", self.snapshot["repository"],
                     "--repo", str(self.repo), "--pr", "17", "--history", str(self.history),
                     "--expect-base", self.base, "--expect-head", self.snapshot["head"],
                     "--json", "--require-ready"]

    def run_cli(self, args, expected):
        output, errors = StringIO(), StringIO()
        with redirect_stdout(output), redirect_stderr(errors):
            self.assertEqual(main(args), expected, errors.getvalue())
        return json.loads(output.getvalue()) if expected != 2 else errors.getvalue()

    def test_cli_refresh_revoke_archive_and_trace(self):
        with patch.object(gitea, "collect", return_value=self.snapshot) as get:
            report = self.run_cli(self.args, 0)
            self.assertEqual(get.call_args.kwargs["expected_head"], self.snapshot["head"])
            self.assertEqual(report["status_ids"], {"ci": 2})
            self.assertIn("Gitea 分支保护", render.markdown(report))
            self.snapshot.update(approvals=[], approval_ids={})
            self.assertFalse(self.run_cli(self.args, 1)["ready"])
            self.snapshot.update(approvals=["peer"], approval_ids={"peer": 4})
            self.assertTrue(self.run_cli(self.args, 0)["ready"])
            self.snapshot.update(merged=True, closed=True, merge_sha="e" * 40)
            archive = self.run_cli(self.args, 1)
            self.assertEqual(archive["status"], "merged")
            self.assertEqual(outcomes.register({"reports": [archive]})["reports"][0]["source"], "gitea")

    def test_history_bound_to_site_and_options_fail_closed(self):
        with patch.object(gitea, "collect", return_value=self.snapshot) as get:
            for args in [self.args[:1] + self.args[3:], self.args + ["--use-gh"]]:
                self.run_cli(args, 2)
            get.assert_not_called()
            self.run_cli(self.args, 0)
            self.assertIn("站点", self.run_cli(self.args + ["--gitea-url", "https://other.example.org"], 2))

    def test_model_cannot_replace_missing_gitea_receipt(self):
        self.snapshot["checks"]["ai-review"] = "unknown"
        result = gate.decide(self.snapshot, {"paths": ["docs/help.md"], "lines": 1},
                             self.rules, review_origin="crew")
        self.assertFalse(result["ready"])
        self.assertIn("unknown:ai-review", result["pending"])


class GiteaRefreshTests(unittest.TestCase):
    git = test_ship.ShipTests.git
    change = test_ship.ShipTests.change
    assess = test_ship.ShipTests.assess
    setUp = test_ship.ShipTests.setUp

    def test_changed_head_during_review_aborts(self):
        self.snapshot["source"] = "gitea"
        with patch.object(gitea, "collect", return_value=dict(self.snapshot, head="f" * 40)):
            with self.assertRaisesRegex(ValueError, "PR 已变化"):
                self.assess(source="gitea", gitea_url=URL)
        last = flow.prior(self.history, self.snapshot)[1]
        self.assertTrue(last["crew_interrupted"])
        self.assertFalse(last["ready"])
