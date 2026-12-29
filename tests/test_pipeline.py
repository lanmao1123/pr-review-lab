import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from reviewlab import pipeline


ROOT = Path(__file__).resolve().parents[1]
GOOD = {"A": 12, "B": 10}
BAD = {"A": 10, "B": 12}


class ExerciseTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        for case, risk in (("before", "wrong_target"), ("after", "no_finding")):
            self.save(case, risk)

    def save(self, case, risk, digest=None):
        doc = dict(case=case, model="fixture", observe_only=True, risk=risk,
                   reason="候选发现", test="请切换工程验证",
                   diff_sha256=digest or pipeline.model.PATCHES[case])
        (self.root / (case + ".json")).write_text(json.dumps(doc), encoding="utf-8")

    @patch("reviewlab.model.request_review", side_effect=AssertionError("不能联网"))
    def test_known_examples(self, _):
        report = pipeline.replay(self.root)
        self.assertTrue(report["observe_only"] and report["regression_resolved"])
        before, after = report["cases"]
        self.assertEqual(before["signal_count"], 3)
        self.assertEqual(len(before["findings"]), 1)
        self.assertEqual(before["result"], "request_fix")
        self.assertEqual(after["result"], "recheck_passed")
        self.assertEqual([before["switched"], after["switched"]], [BAD, GOOD])
        self.assertEqual([before["control"], after["control"]], [GOOD, GOOD])
        self.assertEqual(after["policy"]["status"], "manual_review")

    def test_proof_control(self):
        self.assertEqual(pipeline.prove([GOOD]*4, [GOOD, BAD]*2), "reproduced")
        for left, right in (([BAD]*4, [GOOD, BAD]*2), ([GOOD]*4, [BAD]*4),
                            ([GOOD]*4, [GOOD, BAD, GOOD, GOOD]), ([], [BAD])):
            self.assertEqual(pipeline.prove(left, right), "unverified")

    def test_stale_result_rejected(self):
        self.save("before", "wrong_target", "0"*64)
        with self.assertRaises(ValueError):
            pipeline.replay(self.root)

    def test_disagreement_not_hidden(self):
        self.save("after", "wrong_target")
        result = pipeline.replay(self.root)
        self.assertFalse(result["regression_resolved"])
        self.assertEqual(result["cases"][1]["result"], "needs_evidence")
        self.assertEqual(result["cases"][1]["proof"], "not_reproduced")

    def test_missing_keeps_manual(self):
        (self.root / "after.json").unlink()
        self.assertFalse(pipeline.replay(self.root)["regression_resolved"])

    def test_usage(self):
        output = subprocess.check_output([sys.executable, "cr.py", "--reviews", str(self.root), "--json"],
                                         cwd=ROOT)
        self.assertTrue(json.loads(output)["regression_resolved"])
        run = subprocess.run([sys.executable, "cr.py", "--base", "main"], capture_output=True, cwd=ROOT)
        self.assertEqual(run.returncode, 2)


class LocalTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.record = self.root / "findings.json"
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.git("init", "-b", "main")
        target = self.repo / "app.py"
        target.write_text("value = 1\n", encoding="utf8")
        self.git("add", "app.py")
        self.git("commit", "-m", "base")
        target.write_text('raise RuntimeError("do not import")\n', encoding="utf8")
        self.git("commit", "-am", "candidate")
        item = dict(path="app.py", line=1, issue="unexpected_error", source="fixture")
        self.doc = dict(base=self.git("rev-parse", "HEAD~1"), head=self.git("rev-parse", "HEAD"),
                        findings=[item, {**item, "source": "second"}])

    def git(self, *args):
        return subprocess.check_output(["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                                        "-c", "commit.gpgSign=false", "-c", "core.hooksPath=/dev/null", *args],
                                       cwd=self.repo, text=True).strip()

    def observe(self):
        self.record.write_text(json.dumps(self.doc), encoding="utf-8")
        return pipeline.local(self.repo, "HEAD~1", "HEAD", self.record)

    def test_real_commits_unchanged_and_never_proven(self):
        report = self.observe()
        self.assertEqual(report["proof"], "unverified")
        self.assertEqual(report["tier"], "priority")
        self.assertEqual(report["policy"]["status"], "manual_review")
        self.assertEqual([x["sources"] for x in report["findings"]], [["fixture", "second"]])
        self.assertEqual(self.git("status", "--porcelain"), "")

    def test_mismatched_path_or_version(self):
        self.doc["findings"][0]["path"] = "wrong.py"
        with self.assertRaises(ValueError):
            self.observe()
        self.doc["findings"] = []
        for field in ("base", "head"):
            saved = self.doc[field]
            self.doc[field] = "1"*40
            with self.assertRaises(ValueError):
                self.observe()
            self.doc[field] = saved

    def test_import_line_side_and_preserve_evidence_per_source(self):
        one, two = self.doc["findings"]
        one.update(evidence="第一条触发条件", test="第一种断言")
        two.update(evidence="第二条触发条件", test="第二种断言")
        self.doc["findings"] += [dict(one, side="LEFT"), dict(two)]
        new, old = self.observe()["findings"]
        self.assertEqual((new["side"], old["side"]), ("RIGHT", "LEFT"))
        self.assertEqual(new["sources"], ["fixture", "second"])
        self.assertEqual([row["test"] for row in new["details"]], [one["test"], two["test"]])
        self.assertEqual(old["evidence"], one["evidence"])
        self.assertEqual(old["test"], one["test"])

    def test_import_rejects_unbound_or_untrusted_details(self):
        row = self.doc["findings"][0]
        for invalid in (dict(row, side="old"), dict(row, line=3), dict(row, line=True),
                        dict(row, issue="secret = 'synthetic'"), dict(row, evidence="漏了测试"),
                        dict(row, evidence="风险", test="两\n行"), dict(row, approved=True)):
            self.doc["findings"] = [invalid]
            with self.subTest(row=invalid), self.assertRaises(ValueError):
                self.observe()
        self.doc["findings"] = []
        self.doc.update(merge_base="0"*40)
        with self.assertRaises(ValueError):
            self.observe()
        self.doc.update(merge_base=self.doc["base"], observe_only=True)
        with self.assertRaises(ValueError):
            self.observe()  # 不允许损坏的团队报告降级成人工格式。

    def test_duplicate_json_field_does_not_echo_raw_value(self):
        self.record.write_text('{"untrusted-label":1,"untrusted-label":2}', encoding="utf-8")
        with self.assertRaises(ValueError) as caught:
            pipeline.read_json(self.record)
        self.assertNotIn("untrusted-label", str(caught.exception))

    def test_historical_team_reports_only_replay_exact_unchanged_observations(self):
        with patch.object(pipeline.team_model, "changed_lines", return_value={"RIGHT": [8]}), \
                patch.object(pipeline.team_model, "verify_report", side_effect=ValueError) as strict:
            for case, count in (("before", 1), ("after", 0)):
                path = ROOT / "data" / "recorded" / "team" / (case + ".json")
                diff = dict(base=pipeline.BASE, head=pipeline.HEADS[case], merge_base=pipeline.BASE,
                            paths=(pipeline.TARGET,))
                self.assertEqual(len(pipeline.external(path, diff, self.repo)), count)
                strict.assert_not_called()
                doc = pipeline.read_json(path)
                doc["digest"] = "0" * 64
                self.record.write_text(json.dumps(doc), encoding="utf-8")
                with self.assertRaises(ValueError):
                    pipeline.external(self.record, diff, self.repo)
                strict.assert_called_once()
                strict.reset_mock()


if __name__ == "__main__":
    unittest.main()
