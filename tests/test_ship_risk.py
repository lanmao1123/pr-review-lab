"""Risk overlays consume only synthetic gate decisions."""
from copy import deepcopy
import unittest

from reviewlab import demo, gate, ship_risk


class ShipRiskTests(unittest.TestCase):
    def setUp(self):
        self.policy = gate.read_policy()
        self.snapshot = demo.sample()

    def report(self, *paths, **kwargs):
        change = dict(paths=list(paths), lines=1, warnings=[], signals=[])
        return gate.decide(self.snapshot, change, self.policy, **kwargs)

    def check(self, report, worst, tier, required):
        original = deepcopy(report)
        result = ship_risk.assess(report, worst)
        self.assertEqual(report, original)
        self.assertEqual((result["risk"], result["required"]), (tier, required))
        self.assertTrue(result["reasons"] and all(isinstance(r, str) and r for r in result["reasons"]))

    def test_only_clean_plain_docs_can_qualify(self):
        docs = self.report("docs/guide.rst", "README.md")
        self.check(docs, None, "low", 0)
        self.check(docs, "cosmetic", "low", 0)
        self.check(docs, "feature", "normal", 1)
        self.check(docs, "unknown", "normal", 1)
        self.policy["low_paths"] = ["*"]
        for path in ("module.py", "tests/test_ui.py", "docs/requirements.txt",
                     "docs/requirements/dev.txt", "docs/CMakeLists.txt", "docs/templates/example.md",
                     "docs/src/api.md", "config.md", "docs/robots.txt", "docs/llms.txt",
                         "docs/_includes/template.md", "docs/.well-known/security.txt"):
            with self.subTest(path=path):
                report = self.report("docs/guide.md", path)
                self.check(report, "cosmetic", "normal", 1)
                self.check(report, None, "normal", 1)

    def test_never_lower_the_existing_tier(self):
        self.policy["low_paths"] = []
        self.check(self.report("docs/start.md"), "cosmetic", "normal", 1)
        self.policy["high_paths"] = ["docs/*"]
        self.check(self.report("docs/start.md"), "cosmetic", "high", 2)

    def test_control_paths_even_when_policy_marks_everything_low(self):
        self.policy.update(low_paths=["*"], high_paths=[])
        for path in ("AGENTS.md", "docs/nested/Agents.MD", "docs/prompt.md", "docs/prompts/intro.md",
                     "docs/skills/doc.md", "docs/.claude/README.md", ".github/workflows/main.yml",
                     "ci/build.sh", ".gitlab-ci.yml", "app/Jenkinsfile", "docs/CODEOWNERS",
                     "reviewlab/ship_risk.py", "reviewlab/gate.py", "tools/self_verify.py",
                     "team_review.py", "cr.py", "data/gate.json", "data/policy.json",
                     "lib/oauth.py", "src/payment.ts", "db/migrations/a.sql"):
            with self.subTest(path=path):
                report = self.report(path, "README.md")
                report["revision"]["paths"] = ["README.md"]
                self.check(report, "cosmetic", "high", 2)

    def test_severe_semantic_impact_raises_even_docs(self):
        for worst in ("outage", "money_or_data", "access"):
            for path in ("docs/info.md", "business.py"):
                with self.subTest(path=path, worst=worst):
                    self.check(self.report(path), worst, "high", 2)

    def test_uncertainty_or_findings_prevent_low(self):
        for report in (self.report("README.md", findings=[{"issue": "example"}]),
                       self.report("README.md", incomplete=True),
                       self.report("README.md", review_origin="simulation"),
                       dict(self.report("README.md"), coverage={"complete": False}),
                       dict(self.report("README.md"), incomplete_review=True)):
            with self.subTest(report=report):
                self.check(report, None, "normal", 1)
        for status in ("fail", "unknown", "pending"):
            self.snapshot["checks"]["ci"] = status
            self.check(self.report("README.md"), "cosmetic", "normal", 1)

    def test_required_is_total_peer_votes_not_people_or_remaining_votes(self):
        self.snapshot.update(approvals=["writer", "peer", "PEER", "bot[bot]"])
        self.check(self.report("billing/payment.py"), None, "high", 2)
        self.snapshot.update(fork=True)
        self.check(self.report("README.md"), None, "low", 1)
        self.policy["min_reviews"] = dict(low=2, normal=2, high=2)
        self.check(self.report("README.md"), None, "low", 2)
        self.check(self.report("editor.py"), "feature", "normal", 2)
        self.snapshot["approvals"].append("other")
        self.check(self.report("editor.py"), "cosmetic", "normal", 2)
