import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from reviewlab import pipeline, team_model

ROOT = Path(__file__).resolve().parents[1]
BASE = "https://test.invalid/api/v1"
ROW = {"path": "app.py", "line": 2, "issue": "race",
       "evidence": "切换后写入当前工程", "test": "切换后断言两个值"}


def response(items):
    text = json.dumps({"findings": items})
    return json.dumps({"choices": [{"finish_reason": "stop", "message": {"content": text}}]}).encode()


class TeamModelTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.repo = Path(temp.name) / "repo"
        self.repo.mkdir()
        settings = patch.dict(os.environ, {"PR_LAB_BASE_URL": BASE, "PR_LAB_MODEL": "test-model",
                                           "PR_LAB_TOKEN_FIELD": "max_tokens"})
        settings.start()
        self.addCleanup(settings.stop)
        key = patch.object(team_model.model, "api_key", return_value="mock-test-key")
        network = patch.object(team_model.model, "request_review", return_value=response([ROW, ROW]))
        self.key, self.send = key.start(), network.start()
        self.addCleanup(key.stop)
        self.addCleanup(network.stop)
        self.git("init", "-b", "main")
        self.change("app.py", b"# baseline\n")
        self.change("app.py", b"# baseline\nprint('new')\n")
        self.args = (self.repo, "HEAD~1", "HEAD")

    def git(self, *args):
        subprocess.check_call(["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                               "-c", "commit.gpgSign=false", "-c", "core.hooksPath=/dev/null", *args],
                              cwd=self.repo, stdout=subprocess.DEVNULL)

    def change(self, name, content):
        (self.repo / name).write_bytes(content)
        self.git("add", "-f", name)
        self.git("commit", "-m", "fixture")

    def test_default_preview_never_calls_api_or_reads_key(self):
        os.environ.pop("PR_LAB_BASE_URL")
        preview = team_model.review(*self.args)
        self.assertTrue(preview["preview"])
        self.assertIsNone(preview["digest"])
        self.assertEqual(preview["request"]["max_tokens"], 2048)
        with self.assertRaises(ValueError):
            team_model.review(*self.args, "0"*64)
        self.send.assert_not_called()
        self.key.assert_not_called()

    def test_exact_approval_and_integration(self):
        preview = team_model.review(*self.args)
        result = team_model.review(*self.args, preview["digest"])
        self.send.assert_called_once_with(BASE + "/chat/completions", "mock-test-key", preview["request"])
        self.assertEqual(result["findings"], [dict(ROW, source="test-model")])
        self.assertNotIn("mock-test-key", str(result))
        path = self.repo.parent / "review.json"
        path.write_text(json.dumps(result), encoding="utf8")
        observed = pipeline.local(*self.args, findings=path)
        self.assertEqual(observed["signal_count"], 1)
        self.assertEqual(observed["proof"], "unverified")
        self.assertEqual(observed["tier"], "priority")
        finding = observed["findings"][0]
        self.assertEqual(finding["side"], "RIGHT")
        self.assertEqual(finding["evidence"], ROW["evidence"])
        self.assertEqual(finding["test"], ROW["test"])
        self.assertEqual(team_model.verify_report(*self.args, result),
                         [dict(ROW, source="test-model", side="RIGHT")])
        self.key.assert_called_once()
        self.send.assert_called_once()

    def test_reject_changed_destination_ref_model_or_prompt(self):
        digest = team_model.prepare(*self.args)["digest"]
        for key, value in (("PR_LAB_BASE_URL", "https://other.invalid/v1"), ("PR_LAB_MODEL", "other"),
                           ("PR_LAB_TOKEN_FIELD", "max_completion_tokens")):
            with patch.dict(os.environ, {key: value}), self.assertRaises(ValueError):
                team_model.review(*self.args, digest)
        with patch.object(team_model, "PROMPT", "other"), self.assertRaises(ValueError):
            team_model.review(*self.args, digest)
        self.change("app.py", b"print(3)\n")
        with self.assertRaises(ValueError):
            team_model.review(*self.args, digest)
        self.send.assert_not_called()
        self.key.assert_not_called()

    def test_block_sensitive_binary_or_large_content(self):
        for name, content in ((".env.production", b"visible"),
                              ("credentials.json", b"{}"),
                              ("sample.py", b"password = 'synthetic-value'\n"),
                              ("sample.csv", b"123\x00data"),
                              ("long.py", b"text\n" * 401),
                              ("one.txt", b"abc " * 9000)):
            with self.subTest(name=name):
                self.change(name, content)
                with self.assertRaises(ValueError):
                    team_model.review(*self.args)
        self.send.assert_not_called()

    def test_executable_and_deletion(self):
        self.git("update-index", "--chmod=+x", "app.py")
        self.git("commit", "-m", "mode")
        with self.assertRaises(ValueError):
            team_model.review(*self.args)
        self.change("plain.txt", b"line\n")
        self.git("rm", "plain.txt")
        self.git("commit", "-m", "delete")
        preview = team_model.review(*self.args)
        entry, = json.loads(preview["request"]["messages"][1]["content"])
        self.assertEqual((entry["added_lines"], entry["deleted_lines"]), ([], [1]))
        deleted = dict(ROW, path="plain.txt", line=1, side="LEFT")
        self.assertEqual(team_model.findings(response([deleted]), preview, "mock-test-key"),
                         [dict(deleted, source="test-model")])
        for item in (dict(deleted, side="RIGHT"), dict(deleted, line=0),
                     dict(deleted, line=True), dict(ROW, path="plain.txt", line=1)):
            with self.subTest(item=item), self.assertRaises(ValueError):
                team_model.findings(response([item]), preview, "mock-test-key")
        self.send.assert_not_called()

    def test_reject_untrusted_and_wrong_locations(self):
        preview = team_model.review(*self.args)
        for item in (dict(ROW, path="other.py"), dict(ROW, line=1), dict(ROW, line=True),
                     dict(ROW, line=123), dict(ROW, evidence="\x1b[32m"), dict(ROW, issue=""),
                     dict(ROW, evidence="mock-test-key"), dict(ROW, approved=True),
                     dict(ROW, test="password = 'synthetic'"), dict(ROW, evidence="test.invalid")):
            with self.subTest(item=item), self.assertRaises(ValueError):
                team_model.findings(response([item]), preview, "mock-test-key")
        self.assertEqual(team_model.findings(response([]), preview, "mock-test-key"), [])
        with self.assertRaises(ValueError):
            team_model.findings(b"not JSON", preview, "mock-test-key")

    def test_multiple_hunks_and_cli(self):
        lines = [f"{i}\n" for i in range(24)]
        self.change("app.py", "".join(lines).encode())
        lines[1], lines[-1] = "changed\n", "changed later\n"
        self.change("app.py", "".join(lines).encode())
        output = subprocess.check_output([sys.executable, "team_review.py", "--repo", str(self.repo),
                                          "--base", "HEAD~1", "--json"], cwd=ROOT)
        preview = json.loads(output)
        files = json.loads(preview["request"]["messages"][1]["content"])
        self.assertEqual(files[0]["added_lines"], [2, 24])
        self.assertEqual(files[0]["deleted_lines"], [2, 24])
        self.assertTrue(preview["preview"])

    def test_sided_anchors_keep_distinct_evidence_and_tests(self):
        self.change("app.py", b"unchanged\n\n---old\ntail")
        self.change("app.py", b"unchanged\n\n+++new\nextra\ntail")
        preview = team_model.prepare(*self.args)
        entry, = json.loads(preview["request"]["messages"][1]["content"])
        self.assertEqual(entry["deleted_lines"], [3])
        self.assertEqual(entry["added_lines"], [3, 4])
        left = dict(ROW, line=3, side="LEFT")
        right = dict(ROW, line=3, side="RIGHT")
        alternate = dict(right, test="新断言")
        self.send.return_value = response([left, right, right, alternate])
        report = team_model.review(*self.args, preview["digest"])
        verified = team_model.verify_report(*self.args, report)
        self.assertEqual([r["side"] for r in verified], ["LEFT", "RIGHT", "RIGHT"])
        old, new = pipeline.merge_findings(verified)
        self.assertEqual((old["side"], new["side"]), ("LEFT", "RIGHT"))
        self.assertEqual([d["test"] for d in new["details"]], [ROW["test"], alternate["test"]])
        for item in (dict(left, line=4), dict(right, line=5), dict(right, side="left"),
                     dict(right, side=[]), dict(ROW, line=3)):
            with self.subTest(item=item), self.assertRaises(ValueError):
                team_model.findings(response([item]), preview, "mock-test-key")

    def test_deleted_secret_still_blocked(self):
        self.change("app.py", b"password = 'synthetic-value'\n")
        self.change("app.py", b"")
        with self.assertRaises(ValueError):
            team_model.review(*self.args)
        self.send.assert_not_called()
        self.key.assert_not_called()

    def test_cli_select_model_gateway_and_verify_without_key(self):
        cli = [sys.executable, "team_review.py", "--repo", str(self.repo), "--base", "HEAD~1",
               "--base-url", "https://gateway.invalid/v1/chat/completions",
               "--model", "vendor/example:version", "--token-field", "max_completion_tokens",
               "--json"]
        preview = json.loads(subprocess.check_output(cli, cwd=ROOT))
        request = preview["request"]
        self.assertEqual(preview["endpoint"], "https://gateway.invalid/v1/chat/completions")
        self.assertEqual(request["model"], "vendor/example:version")
        self.assertNotIn("max_tokens", request)
        self.assertEqual(request["max_completion_tokens"], 2048)
        report = {k: preview[k] for k in ("base", "head", "merge_base", "digest")}
        report.update(model=request["model"], observe_only=True,
                      findings=[dict(ROW, source=request["model"])])
        path = self.repo.parent / "report.json"
        path.write_text(json.dumps(report), encoding="utf-8")
        cmd = cli + ["--verify-report", str(path)]
        verified = json.loads(subprocess.check_output(cmd, cwd=ROOT))
        self.assertEqual(verified["findings"], [dict(ROW, source=request["model"], side="RIGHT")])
        self.assertEqual(subprocess.run(cmd + ["--model", "different"], capture_output=True,
                                        cwd=ROOT).returncode, 2)
        self.assertEqual(subprocess.run(cmd + ["--send-approved", "invalid"], capture_output=True,
                                        cwd=ROOT).returncode, 2)

    def test_strict_report_rejects_stale_untrusted_or_malformed_rows(self):
        preview = team_model.prepare(*self.args)
        row = dict(ROW, source="test-model")
        report = {k: preview[k] for k in ("base", "head", "merge_base", "digest")}
        report.update(observe_only=True, model="test-model", findings=[row])
        with patch.object(team_model, "prepare", return_value=preview):
            self.assertEqual(team_model.verify_report(*self.args, dict(report, findings=[])), [])
            for field in ("base", "head", "merge_base", "digest", "model", "observe_only"):
                with self.subTest(field=field), self.assertRaises(ValueError):
                    team_model.verify_report(*self.args, dict(report, **{field: "wrong"}))
            for invalid in (None, {}, dict(report, approved=True), dict(report, observe_only=1),
                            dict(report, findings="none"), dict(report, findings=[row] * 9)):
                with self.assertRaises(ValueError):
                    team_model.verify_report(*self.args, invalid)
            for invalid in (None, [], dict(ROW), dict(row, source="other"), dict(row, line=1),
                            dict(row, line=True), dict(row, side="LEFT"), dict(row, path=["app.py"]),
                            dict(row, issue=[]), dict(row, evidence="  "), dict(row, test="x"*301),
                            dict(row, test="TEST.INVALID"), dict(row, test="token = 'synthetic'"),
                            dict(row, evidence="bad\nline"), dict(row, approved=True)):
                with self.subTest(row=invalid), self.assertRaises(ValueError):
                    team_model.verify_report(*self.args, dict(report, findings=[invalid]))
        for key, value in (("PR_LAB_BASE_URL", ""), ("PR_LAB_BASE_URL", "https://other.invalid"),
                           ("PR_LAB_MODEL", "another"), ("PR_LAB_TOKEN_FIELD", "max_completion_tokens")):
            with patch.dict(os.environ, {key: value}), self.assertRaises(ValueError):
                team_model.verify_report(*self.args, report)
        self.change("app.py", b"new version\n")
        with self.assertRaises(ValueError):
            team_model.verify_report(*self.args, report)
        self.send.assert_not_called()
        self.key.assert_not_called()

    def test_refusal_truncation_duplicate_keys_and_multiple_answers_are_errors(self):
        preview = team_model.prepare(*self.args)
        choice, = json.loads(response([]))["choices"]
        for envelope in ({"choices": [choice, choice]}, {"choices": [choice], "error": "failed"},
                         {"choices": [dict(choice, finish_reason="length")]},
                         {"choices": [dict(choice, finish_reason=None)]},
                         {"choices": [{"message": choice["message"]}]},
                         {"choices": [{"message": dict(choice["message"], refusal="refused")}]},
                         {"choices": [{"message": {"content": '{"findings":[],"findings":[]}'}}]}):
            with self.assertRaises(ValueError):
                team_model.findings(json.dumps(envelope), preview, "mock-test-key")


if __name__ == "__main__":
    unittest.main()
