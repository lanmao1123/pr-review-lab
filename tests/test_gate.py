import unittest

from reviewlab import demo, gate, render, steward


class GateTests(unittest.TestCase):
    def setUp(self):
        self.s = demo.sample()
        self.cfg = gate.read_policy()
        self.c = {"paths": ["src/a.py"], "lines": 3, "warnings": [], "signals": []}

    def result(self):
        return gate.decide(self.s, self.c, self.cfg)

    def test_synthetic_acceptance(self):
        rows = demo.demo()
        self.assertEqual([r["quorum"]["policy_people"] for r in rows[:3]], [0, 1, 2])
        self.assertEqual([r["status"] for r in rows], [
            "ready", "waiting", "blocked", "waiting", "blocked", "ready", "merged"])
        self.assertTrue(all("合成" in render.demo_table([r]) for r in rows))
        self.assertIn("旧请求", render.markdown(rows[2]))

    def test_only_trusted_author_can_have_zero_peer_reviews(self):
        self.c["paths"] = ["docs/usage.md"]
        self.assertTrue(self.result()["ready"])
        self.s.update(author_trusted=False)
        self.assertEqual(self.result()["pending"], ["review_required"])
        self.s.update(author_trusted=True, fork=True)
        self.assertFalse(self.result()["ready"])
        self.s.update(fork=False, author_human=False)
        self.assertFalse(self.result()["ready"])

    def test_people_count_distinct_from_review_count(self):
        self.cfg["min_reviews"]["normal"] = 0
        self.assertTrue(self.result()["ready"])
        self.c["paths"] = ["src/Auth/acl.ts"]
        self.s.update(author_human=False, approvals=["WRITER", "assistant[bot]", "a", "A"])
        q = self.result()["quorum"]
        self.assertEqual((q["reviews_needed"], q["missing"], q["voters"]), (2, 1, ["a"]))
        self.s["approvals"].append("B")
        self.assertTrue(self.result()["ready"])
        self.cfg["reviewers"] = ["a"]
        self.assertFalse(self.result()["ready"])

    def test_unresolved_changes_never_outvoted(self):
        self.s.update(approvals=["one", "two", "THREE"], changes_requested=["three"])
        self.assertEqual(self.result()["status"], "blocked")
        self.assertEqual(self.result()["quorum"]["voters"], ["one", "two"])

    def test_failed_check_is_independent_of_quorum(self):
        self.s["approvals"] = ["alice", "bob"]
        for check in self.s["checks"]:
            with self.subTest(check):
                self.s["checks"][check] = "fail"
                self.assertIn(f"failed:{check}", self.result()["blockers"])
                self.s["checks"][check] = "pending"
                self.assertEqual(self.result()["status"], "waiting")
                self.s["checks"][check] = "pass"
        self.s["checks"].pop("ci")
        self.assertIn("unknown:ci", self.result()["pending"])

    def test_unknown_conflict_draft_closed(self):
        self.s.update(approvals=["alice"], mergeable=None)
        self.assertEqual(self.result()["status"], "waiting")
        self.s.update(mergeable=False)
        self.assertEqual(steward.tasks(self.result())[0]["action"], "resolve_conflicts")
        self.s.update(mergeable=True, draft=True)
        self.assertFalse(self.result()["ready"])
        self.s.update(closed=True)
        self.assertEqual(self.result()["status"], "closed")

    def test_path_specific_proof_and_roles(self):
        self.cfg.update(roles={"security": "sast", "ci": "test", "ai": "cr"},
                        checks={"sast": 1, "test": 2, "cr": 3, "contract": 4},
                        proof_required={"**/*.py": "contract"})
        self.s.update(checks={"sast": "pass", "test": "pass", "cr": "pass"}, approvals=["peer"])
        self.assertIn("unknown:contract", self.result()["pending"])
        self.c["paths"] = ["src/data.go"]
        self.assertTrue(self.result()["ready"])
        self.c["paths"].append("other/data.py")
        self.s["checks"]["contract"] = "pass"
        self.assertTrue(self.result()["ready"])

    def test_scale_is_a_floor_not_a_bypass(self):
        self.c["paths"] = ["docs/ok.md"]
        self.c["lines"] = self.cfg["max_lines"] + 1
        self.assertEqual(self.result()["risk"], "high")
        self.c["lines"] = 1
        for signal in ("security_alert", "conflict_marker", "scan_incomplete"):
            self.c["signals"] = [signal]
            self.assertIn(signal, self.result()["blockers"])
        self.c["paths"] = []
        self.assertIn("empty_diff", self.result()["blockers"])

    def test_reject_malformed_configuration(self):
        for invalid in ({"roles": dict(gate.DEFAULT_ROLES, ai="ci")}, {"max_lines": True},
                        {"version": 2}, {"min_review": {}}, {"max_rounds": -1},
                        {"proof_required": {"docs/*": "ci"}}, {"checks": {"test": True}},
                        {"signal_terms": {"bad": {"side": "left"}}},
                        {"people": {"low": 1, "normal": 0, "high": 2}}):
            with self.subTest(invalid), self.assertRaises(ValueError):
                gate.validate_policy({**self.cfg, **invalid})
        for bad_path in ("", "../other", r"src\a", "/root/file", "readme\nfoo"):
            with self.subTest(bad_path), self.assertRaises(ValueError):
                gate.classify(dict(self.c, paths=[bad_path]), self.cfg)

    def test_reject_partial_snapshot(self):
        for value in ({"merged": "false"}, {"number": True}, {"mergeable": 1}, {"merge_sha": "a"*40},
                      {"head": "abc"}, {"base": "x"*40}, {"author": ""}, {"approvals": [""]},
                      {"repository": "org/.."}, {"checks": {"ci": True}}):
            with self.subTest(value), self.assertRaises(ValueError):
                gate.validate_snapshot({**self.s, **value})

    def test_markdown_escapes_untrusted_text(self):
        self.c["paths"] = ["src/<tag>![x](http)/@org/a.md"]
        r = self.result()
        r.update(source="snapshot", steward=[])
        md = render.markdown(r)
        for raw in ["![x]", "@org", "<tag>"]:
            self.assertNotIn(raw, md)

    def test_missing_fork_never_counts_author(self):
        del self.s["fork"]
        for path, approvals in (("docs/usage.md", []), ("auth/check.py", ["peer"])):
            with self.subTest(path=path):
                self.c["paths"] = [path]
                self.s.update(approvals=approvals)
                result = self.result()
                self.assertFalse(result["ready"])
                self.assertFalse(result["quorum"]["author_counts"])

    def test_discussions_and_round_cap(self):
        self.s.update(approvals=["peer"], unresolved_threads=1)
        self.assertIn("unresolved_threads", self.result()["blockers"])
        self.s.update(unresolved_threads=None)
        self.assertIn("discussions_unknown", self.result()["pending"])
        self.s.update(unresolved_threads=0)
        self.assertTrue(self.result()["ready"])
        with self.assertRaises(ValueError):
            gate.validate_policy(dict(self.cfg, max_rounds=4))

    def test_shared_approval_id_rejected(self):
        self.s.update(approvals=["one", "two"], approval_ids={"one": 7, "two": 7})
        with self.assertRaises(ValueError):
            self.result()

    def test_simulation_cannot_supply_or_claim_pass(self):
        self.s.update(approvals=["peer"])
        result = gate.decide(self.s, self.c, self.cfg, review_origin="simulation")
        self.assertEqual(result["checks"]["ai-review"], "unknown")
        self.assertFalse(result["ready"])

    def test_single_origin_needs_current_validator(self):
        self.s["checks"]["ai-review"] = "unknown"
        row = gate.decide(self.s, self.c, self.cfg, review_origin="single")
        self.assertEqual(row["checks"]["ai-review"], "unknown")
