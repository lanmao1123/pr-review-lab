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
        settings = patch.dict(os.environ, {"PR_LAB_BASE_URL": BASE, "PR_LAB_MODEL": "test-model"})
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

    def test_reject_changed_destination_ref_model_or_prompt(self):
        digest = team_model.prepare(*self.args)["digest"]
        for key, value in (("PR_LAB_BASE_URL", "https://other.invalid/v1"), ("PR_LAB_MODEL", "other")):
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
        with self.assertRaises(ValueError):
            team_model.review(*self.args)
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
        self.assertTrue(preview["preview"])


if __name__ == "__main__":
    unittest.main()
