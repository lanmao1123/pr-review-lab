"""只用离线测试替身，不接触真实服务或凭据。"""
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from reviewlab import model
from tests.test_lab import cli, output

FAKE = {"PR_LAB_BASE_URL": "https://review.invalid/v1/", "PR_LAB_API_KEY": "test-only-value"}
RESULT = {"risk": "wrong_target", "reason": "写入了活动工程", "test": "切换至 B 并核对两个工程的值"}


def response(content, finish="stop"):
    return json.dumps({"choices": [{"finish_reason": finish, "message": {"content": content}}]}).encode()


@patch.dict(os.environ, FAKE, clear=True)
class ModelTests(unittest.TestCase):
    @patch("reviewlab.model.build_opener")
    def test_preview_and_missing_consent_do_not_connect(self, build):
        with patch("reviewlab.model.api_key", side_effect=AssertionError):
            for case in ("before", "after"):
                r = output("model", "--case", case, "--preview")
                self.assertTrue(r["preview"])
                diff_bytes = r["request"]["messages"][1]["content"].encode("utf-8")
                self.assertEqual(r["diff_sha256"], hashlib.sha256(diff_bytes).hexdigest())
                self.assertEqual(r["request"]["model"], "deepseek-flash")
                self.assertNotIn(FAKE["PR_LAB_API_KEY"], json.dumps(r))
                self.assertIn("save_current", r["request"]["messages"][1]["content"])
                self.assertEqual(cli("model", "--case", case)[0], 2)
        build.assert_not_called()

    @patch("reviewlab.model.build_opener")
    def test_post_contract(self, build):
        request = build.return_value.open
        reply = request.return_value.__enter__.return_value
        reply.status = 200
        reply.read.return_value = response("```json\n" + json.dumps(RESULT) + "\n```")
        r = output("model", "--case", "before", "--send-example")
        self.assertEqual(r["risk"], RESULT["risk"])
        self.assertEqual(r["diff_sha256"], model.PATCHES["before"])
        self.assertTrue(r["observe_only"])
        self.assertEqual(request.call_count, 1)
        req = request.call_args.args[0]
        self.assertEqual(req.method, "POST")
        self.assertEqual(req.full_url, "https://review.invalid/v1/chat/completions")
        self.assertEqual(req.get_header("Authorization"), "Bearer " + FAKE["PR_LAB_API_KEY"])
        self.assertEqual(json.loads(req.data), model.payload("before"))
        handler = build.call_args.args[0]
        self.assertIsNone(handler.redirect_request(req, None, 307, "", {}, "https://elsewhere.invalid/"))

    @patch("reviewlab.model.build_opener")
    def test_bad_endpoints(self, build):
        for url in ("", "http://example.invalid", "https://name@example.invalid", "https://foo.invalid/?k=x",
                    "https://foo.invalid:bad", "https://foo.invalid/#url"):
            os.environ["PR_LAB_BASE_URL"] = url
            self.assertEqual(cli("model", "--case", "before", "--send-example")[0], 2)
        build.assert_not_called()

    @patch("reviewlab.model.build_opener")
    def test_no_error_details(self, build):
        op = build.return_value.open
        secret = FAKE["PR_LAB_API_KEY"]
        for problem in (HTTPError(FAKE["PR_LAB_BASE_URL"], 302, secret, {}, None),
                        HTTPError(FAKE["PR_LAB_BASE_URL"], 401, secret, {}, None), OSError(secret)):
            op.side_effect = problem
            code, out, err = cli("model", "--case", "before", "--send-example")
            self.assertEqual(code, 2)
            self.assertNotIn(secret, out + err)
            self.assertNotIn("review.invalid", out + err)
        self.assertEqual(op.call_count, 3)

    @patch("reviewlab.model.request_review")
    def test_reject_invalid_output(self, request):
        for data in [b"x", response("not JSON"), response(json.dumps({**RESULT, "risk": "approve"})),
                     response(json.dumps({**RESULT, "extra": "invalid"})),
                     response(json.dumps({**RESULT, "reason": FAKE["PR_LAB_API_KEY"]})),
                     response(json.dumps({**RESULT, "reason": "x" * 601})),
                     response(json.dumps(RESULT), "length")]:
            request.return_value = data
            code, out, err = cli("model", "--case", "before", "--send-example")
            self.assertEqual(code, 2)
            self.assertNotIn(FAKE["PR_LAB_API_KEY"], out + err)

    @patch("reviewlab.model.request_review")
    def test_tampered_patch_is_not_sent(self, request):
        with tempfile.TemporaryDirectory() as temp, patch.object(model, "EXAMPLES", Path(temp)):
            Path(temp, "before.diff").write_text("changed", encoding="utf-8")
            self.assertEqual(cli("model", "--case", "before", "--send-example")[0], 2)
        request.assert_not_called()

    @patch("reviewlab.model.request_review")
    def test_terminal_input_and_text(self, request):
        del os.environ["PR_LAB_API_KEY"]
        with patch("sys.stdin.isatty", return_value=False):
            self.assertEqual(cli("model", "--case", "after", "--send-example")[0], 2)
            request.assert_not_called()
        request.return_value = response(json.dumps({**RESULT, "risk": "no_finding"}))
        with patch("sys.stdin.isatty", return_value=True), patch("getpass.getpass", return_value="fake-token"):
            code, out, err = cli("model", "--case", "after", "--send-example")
            self.assertEqual(code, 0)
            self.assertIn("本轮未发现", out)
            self.assertNotIn("fake-token", out + err)
