"""Temporary Git objects, fake provider envelopes and read-only platform snapshots."""
from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from reviewlab import flow, gate, model, render, repair, ship
from reviewlab.__main__ import main
from tests import test_flow


def response(data, finish="stop"):
    return json.dumps({"choices": [{"finish_reason": finish, "message": {
        "content": json.dumps(data, ensure_ascii=False)}}]}).encode()


CLEAN = response({"findings": []})
IMPACT = response({"worst": "money_or_data", "reason": "写入的目标可能改变"})
FIND = response({"findings": [dict(path="editor.py", line=1, side="RIGHT", issue="wrong_target",
                                    evidence="写入时取错了目标", test="切换项目并检查原值")]})


class ShipTests(unittest.TestCase):
    # Share the disposable Git fixture, not the test cases.
    git = test_flow.FlowTests.git
    change = test_flow.FlowTests.change

    def setUp(self):
        test_flow.FlowTests.setUp(self)
        self.snapshot.update(head=self.change("save()\n"), approvals=["writer", "peer", "peer[bot]"])
        self.snapshot["checks"]["ai-review"] = "unknown"
        self.plan = ship.plan(self.repo, self.snapshot, self.rules)
        self.cred = patch.object(model, "api_key", return_value="FAKE-CREDENTIAL-FOR-TEST")
        self.key = self.cred.start()
        self.addCleanup(self.cred.stop)
        api = patch.object(model, "request_review", side_effect=[CLEAN, CLEAN, IMPACT])
        self.api = api.start()
        self.addCleanup(api.stop)

    def assess(self, approved=True, **kwargs):
        return flow.assess(self.repo, self.snapshot, self.rules, history=self.history, ship_mode=True,
                           expected_base=self.base, expected_head=self.snapshot["head"],
                           crew_approved=self.plan["digest"] if approved else None, **kwargs)

    def test_three_passes_dedup_and_unresolved_refresh(self):
        self.api.side_effect = [FIND, FIND, IMPACT]
        report = self.assess()
        self.assertEqual(len(report["findings"]), 1)
        self.assertEqual(list(report["ship"]["crew"]["origins"].values()), [["find", "contract"]])
        self.assertEqual(report["status"], "blocked")
        self.assertEqual(report["checks"]["ai-review"], "fail")
        self.assertTrue(report["steward"])
        prompt = repair.prepare(self.repo, report)["request"]["messages"][0]["content"]
        self.assertIn("Fix the class", prompt)
        self.assertIn("money", report["ship"]["crew"]["worst"])
        self.assertEqual(self.assess(False)["status"], "blocked")
        self.assertEqual(self.api.call_count, 3)
        self.assertNotIn("FAKE-CREDENTIAL", json.dumps(report))
        self.assertNotIn("FAKE-CREDENTIAL", render.markdown(report))

    def test_floor_survives_next_head_and_old_votes_do_not(self):
        self.snapshot.update(approvals=["peer", "other"], approval_ids={"peer": 2, "other": 3})
        report = self.assess()
        self.assertEqual((report["risk"], report["status"]), ("high", "ready"))
        self.assertTrue(self.assess(False)["ready"])
        self.snapshot.update(head=self.change("save(1)\n"))
        self.snapshot["checks"]["ai-review"] = "pass"
        result = self.assess(False)
        self.assertEqual(result["quorum"]["missing"], 2)
        self.assertEqual(result["status"], "waiting")
        self.assertEqual(result["ship"]["floor_risk"], "high")
        self.assertIsNone(result["ship"]["crew"])
        self.snapshot.update(approval_ids={"peer": 4, "other": 5})
        self.assertTrue(self.assess(False)["ready"])
        with self.assertRaises(ValueError):
            flow.assess(self.repo, self.snapshot, self.rules, history=self.history)

    def test_invalid_impact_does_not_leave_a_pass(self):
        for bad in (response({}, "length"), response({"worst": "none", "reason": "bad"}),
                    response({"worst": "feature", "reason": "FAKE-CREDENTIAL-FOR-TEST"}), b"null"):
            self.api.side_effect = [CLEAN, CLEAN, bad]
            with self.assertRaises(ValueError):
                self.assess()
            self.assertTrue(flow.prior(self.history, self.snapshot)[1]["incomplete_review"])

    def test_changed_consent_and_unsafe_inputs_before_api(self):
        for update in ({"draft": True}, {"fork": True}, {"intent_id": "f"*64}, {"number": 31}):
            with patch.dict(self.snapshot, update), self.assertRaises(ValueError):
                self.assess()
        with patch.dict(self.rules, {"max_files": 32}), self.assertRaises(ValueError):
            self.assess()
        with patch.dict(os.environ, {"PR_LAB_MODEL": "other-model"}), self.assertRaises(ValueError):
            self.assess()
        self.key.assert_not_called()
        self.api.assert_not_called()

    def test_partial_failure_and_stale_platform(self):
        self.api.side_effect = [CLEAN, ValueError("unavailable")]
        with self.assertRaises(ValueError):
            self.assess()
        self.api.side_effect = [CLEAN, CLEAN, IMPACT]
        with patch("reviewlab.github.fetch_snapshot", return_value=dict(self.snapshot, head="c"*40)):
            with self.assertRaises(ValueError):
                self.assess(source="github")
        self.assertTrue(flow.prior(self.history, self.snapshot)[1]["incomplete_review"])

    def test_no_resurrection_of_previous_pass_after_interruption(self):
        self.snapshot.update(approvals=["peer", "other"], approval_ids={"peer": 2, "other": 3})
        self.assertTrue(self.assess()["ready"])
        self.api.side_effect = [FIND, CLEAN, ValueError("late failure")]
        with self.assertRaises(ValueError):
            self.assess()
        stale = self.assess(False)
        self.assertEqual(stale["status"], "blocked")
        self.assertIn("incomplete_review", stale["blockers"])
        self.assertEqual(len(stale["findings"]), 1)
        self.api.side_effect = [CLEAN, CLEAN, IMPACT]
        retried = self.assess()
        self.assertFalse(retried["incomplete_review"])
        self.assertIn("open_findings", retried["blockers"])

    def test_unidentified_snapshot_votes_never_count(self):
        self.snapshot.update(approvals=["peer", "other"])
        self.assertEqual(self.assess()["quorum"]["missing"], 2)
        self.snapshot.update(head=self.change("save(1)\n"))
        self.assertEqual(self.assess(False)["quorum"]["missing"], 2)

    def test_check_source_and_ci_cannot_be_waived(self):
        self.snapshot["checks"]["ci"] = "fail"
        self.rules["checks"]["ai-review"] = 42
        self.plan = ship.plan(self.repo, self.snapshot, self.rules)
        result = self.assess()
        self.assertEqual(result["checks"]["ai-review"], "unknown")
        self.assertEqual(result["status"], "blocked")

    def test_cli_preview_no_model_and_private_output(self):
        snapshot, out = self.root / "snapshot.json", self.root / "preview.json"
        snapshot.write_text(json.dumps(self.snapshot))
        with redirect_stdout(StringIO()):
            self.assertEqual(main(["ship", "--repo", str(self.repo), "--snapshot", str(snapshot),
                                   "--expect-base", self.base, "--expect-head", self.snapshot["head"],
                                   "--crew-preview", "--out", str(out)]), 0)
        self.assertEqual(json.loads(out.read_text()), self.plan)
        self.assertEqual(len(self.plan["requests"]), 3)
        self.api.assert_not_called()
        self.key.assert_not_called()

    def test_demo(self):
        rows = ship.demo()
        self.assertEqual([r["status"] for r in rows],
                         ["ready", "waiting", "blocked", "waiting", "waiting", "ready", "merged"])
        self.assertEqual([r["quorum"]["reviews_needed"] for r in rows], [0, 1, 2, 2, 2, 2, 2])
        self.api.assert_not_called()
