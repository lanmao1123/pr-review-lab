"""End-to-end git, status updates, re-review, archive and repair. Only disposable repos."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from reviewlab import demo, flow, gate, inspection, outcomes, repair, steward, team_model
from reviewlab.__main__ import main


class FlowTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.repo = self.root / "fixture"
        self.repo.mkdir()
        self.history = self.root / "runs.sqlite"
        self.git("init", "-b", "main", "--template=")
        self.rules = gate.read_policy()
        (self.repo / "policy.json").write_text(json.dumps(self.rules), encoding="utf-8")
        self.base = self.change("if paused: return\nwrite()\n")
        self.first = self.change("write()\n")
        self.snapshot = dict(demo.sample(), base=self.base, head=self.first)
        self.cfg = patch.dict(os.environ, {"PR_LAB_BASE_URL": "https://mock.invalid/v1",
                                          "PR_LAB_MODEL": "fixture-model"})
        self.cfg.start()
        self.addCleanup(self.cfg.stop)

    def git(self, *args):
        return subprocess.check_output(["git", "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgSign=false",
                                        "-c", "user.name=Tester", "-c", "user.email=test@example.invalid", *args],
                                       cwd=self.repo, stderr=subprocess.PIPE).decode().strip()

    def change(self, text, path="editor.py"):
        (self.repo / path).write_text(text, encoding="utf-8")
        self.git("add", ".")
        self.git("commit", "-m", "fixture")
        return self.git("rev-parse", "HEAD")

    def assess(self, **opts):
        return flow.assess(self.repo, self.snapshot, self.rules, history=self.history, **opts)

    def test_high_risk_deletion_block_repair_refresh_and_merged_archive(self):
        self.snapshot["checks"]["ci"] = "fail"
        self.snapshot["approvals"] = ["peer"]
        first = self.assess()
        self.assertEqual(first["change"]["signals"], ["guard_removed"])
        self.assertEqual((first["risk"], first["status"]), ("high", "blocked"))
        self.assertEqual(first["steward"][0]["check"], "ci")
        self.assertEqual(self.assess()["revision"]["round"], 1)
        self.snapshot.update(head=self.change("if paused: return\nif locked: return\nwrite()\n"), approvals=[])
        self.snapshot["checks"]["ci"] = "pass"
        second = self.assess()
        self.assertEqual(second["revision"]["mode"], "delta")
        self.assertEqual(second["revision"]["round"], 2)
        self.assertEqual(second["pending"], ["review_required"])
        self.snapshot["approvals"] = ["peer"]
        ready = self.assess()
        self.assertTrue(ready["ready"])
        self.snapshot.update(base=self.snapshot["head"], merged=True, merge_sha=self.snapshot["head"])
        merged = self.assess()
        self.assertEqual(merged["base"], self.base)
        self.assertEqual(merged["status"], "merged")
        self.assertFalse(merged["ready"])
        self.assertEqual(outcomes.register({"reports": [merged]})["reports"][0]["risk"], "normal")
        self.snapshot.update(merged=False, merge_sha=None)
        with self.assertRaises(ValueError):
            self.assess()

    def test_fallback_after_missing_history_and_policy_update(self):
        previous = self.assess()
        previous["head"] = "9" * 40
        rev = inspection.revision(self.repo, self.snapshot, previous["change"], self.rules, previous)
        self.assertEqual((rev["mode"], rev["round"]), ("full", 2))
        self.rules["max_lines"] += 1
        self.assertEqual(self.assess()["revision"]["reapproval"], "base_or_policy_changed")

    def test_scope_expands_then_escalates_and_rejects_delayed_event(self):
        self.snapshot["checks"]["security"] = "fail"
        self.assess()
        self.snapshot["head"] = self.change("some other change\n", "b.rs")
        second = self.assess()
        self.assertEqual(second["revision"]["reapproval"], "scope_or_risk_changed")
        self.snapshot["head"] = self.change("again\n", "b.rs")
        third = self.assess()
        self.assertEqual(third["status"], "escalated")
        self.assertEqual([t["action"] for t in third["steward"]], ["manual_replan"])
        self.snapshot["head"] = self.first
        with self.assertRaises(ValueError):
            self.assess()

    def test_scan_local_no_secret_snippets(self):
        text = "password = 'sample-for-unit-test'\n<<<<<<< ours\n"
        self.snapshot["head"] = self.change(text)
        result = self.assess()
        self.assertIn("security_alert", result["blockers"])
        self.assertIn("conflict_marker", result["blockers"])
        self.assertNotIn("sample-for-unit-test", json.dumps(result))

    def test_repo_specific_signal_terms_old_and_new(self):
        self.rules.update(signal_terms={"persistence": {"paths": ["*.py"], "side": "removed",
                                                        "contains": ["paused"]}})
        self.rules["high_signals"].append("persistence")
        self.assertIn("persistence", self.assess()["change"]["signals"])
        self.snapshot["head"] = self.change("reopen()\n")
        self.rules["signal_terms"]["add"] = {"paths": ["*.py"], "side": "added", "contains": ["reopen("]}
        self.assertIn("add", self.assess()["change"]["signals"])

    def test_binary_or_incomplete_scan_is_not_a_pass(self):
        (self.repo / "widget.dat").write_bytes(b"\0\xff\xff")
        self.snapshot.update(head=self.change("write(1)\n"), approvals=["peer"])
        self.assertIn("scan_incomplete", self.assess()["blockers"])

    def test_same_version_forged_empty_import_does_not_clear_known_findings(self):
        preview = team_model.prepare(self.repo, self.base, self.first)
        report = {k: preview[k] for k in ("base", "head", "merge_base", "digest")}
        report.update(observe_only=True, model="fixture-model", findings=[
            dict(path="editor.py", line=1, side="LEFT", source="fixture-model",
                 issue="guard", evidence="missing guard", test="pause then write")])
        self.snapshot["approvals"] = ["peer"]
        self.assertIn("open_findings", self.assess(review=report)["blockers"])
        self.assertEqual(self.assess()["finding_delta"]["repeated"], 1)
        report.update(findings=[])
        self.assertFalse(self.assess(review=report)["ready"])
        report.update(head="7"*40)
        with self.assertRaises(ValueError):
            self.assess(review=report)

    def paid(self, source="snapshot"):
        approved = team_model.prepare(self.repo, self.base, self.first)["digest"]
        response = {"choices": [{"message": {"content": '{"findings":[]}'}, "finish_reason": "stop"}]}
        with patch.object(team_model.model, "api_key", return_value="unit-test-not-key"), \
                patch.object(team_model.model, "request_review", return_value=json.dumps(response).encode()):
            return self.assess(source=source, approved=approved)

    def test_live_result_reuse_bound_to_policy_endpoint_and_version(self):
        self.snapshot["checks"]["ai-review"] = "unknown"
        result = self.paid()
        self.assertEqual(result["pending"], ["review_required"])
        self.snapshot["approvals"] = ["peer"]
        with patch.object(team_model.model, "request_review", side_effect=AssertionError("unexpected network")):
            self.assertTrue(self.assess()["ready"])
            os.environ["PR_LAB_MODEL"] = "different"
            self.assertIn("unknown:ai-review", self.assess()["pending"])

    def test_recheck_github_after_model_rejects_stale_head(self):
        self.snapshot.update(approvals=["peer"])
        with patch.object(flow.github, "fetch_snapshot", return_value=dict(self.snapshot, approvals=[])):
            self.assertEqual(self.paid(source="github")["status"], "waiting")
        with patch.object(flow.github, "fetch_snapshot", return_value=dict(self.snapshot, head="c"*40)):
            with self.assertRaises(ValueError):
                self.paid(source="github")

    def test_same_path_scale_growth_needs_full_review(self):
        self.rules["max_lines"] = 3
        self.snapshot["head"] = self.change("if paused: return\nwrite()\nread()\n")
        self.assertEqual(self.assess()["risk"], "normal")
        self.snapshot["head"] = self.change("if paused: return\nwrite()\n" + "read()\n"*6)
        changed = self.assess()
        self.assertEqual(changed["risk"], "high")
        self.assertEqual(changed["revision"]["mode"], "full")

    def test_history_does_not_use_an_unrelated_database(self):
        import sqlite3
        con = sqlite3.connect(self.history)
        try:
            con.execute("CREATE TABLE other (id INTEGER)")
            with self.assertRaises(ValueError):
                self.assess()
            tables = list(con.execute("SELECT name FROM sqlite_master WHERE type='table'"))
            self.assertEqual(tables, [("other",)])
        finally:
            con.close()

    def test_concurrent_guard(self):
        stale, _ = flow.prior(self.history, self.snapshot)
        r = self.assess()
        with self.assertRaises(ValueError):
            flow.save(self.history, stale, r)

    def test_temporary_index_applies_patch_and_resolves_conflict_without_changing_repo(self):
        self.git("checkout", "-b", "other", self.base)
        incoming = self.change("if frozen: return\nwrite()\n")
        patch_file = self.root / "fix.patch"
        patch_file.write_text(self.git("diff", self.first, incoming) + "\n", encoding="utf-8")
        (self.repo / "editor.py").write_text("my unsaved change\n", encoding="utf-8")
        def capture():
            return (self.git("rev-parse", "HEAD"), self.git("status", "--porcelain"),
                    self.git("count-objects", "-v"), self.git("diff"))
        before = capture()
        data = steward.probe(self.repo, incoming, self.first, patch_file)
        self.assertTrue(data["patch_applies"])
        self.assertEqual(data["conflicts"], ["editor.py"])
        self.assertEqual(data["remaining_conflicts"], [])
        self.assertEqual(data["changed"], ["editor.py"])
        patch_file.write_text("not a patch", encoding="utf-8")
        self.assertFalse(steward.probe(self.repo, incoming, self.first, patch_file)["patch_applies"])
        self.assertEqual(before, capture())

    def _blocked(self):
        self.snapshot["checks"]["ci"] = "fail"
        return self.assess()

    def test_steward_model_proposes_only_on_explicit_digest(self):
        before = self.git("rev-parse", "HEAD")
        r = self._blocked()
        text = self.git("diff", self.first, self.base) + "\n"
        reply = {"choices": [{"message": {"content": json.dumps({"patch": text})}}]}
        out = self.root / "verified.patch"
        with patch.object(team_model.model, "api_key", return_value="local-only") as key, \
                patch.object(team_model.model, "request_review", return_value=json.dumps(reply).encode()) as send:
            preview = repair.suggest(self.repo, r, diagnosis="unexpected write")
            self.assertTrue(preview["preview"])
            digest = preview["digest"]
            self.assertNotEqual(digest, team_model.prepare(self.repo, self.base, self.first)["digest"])
            with self.assertRaises(ValueError):
                repair.suggest(self.repo, r, diagnosis="updated", approved=digest, output=out)
            with self.assertRaises(ValueError):
                repair.suggest(self.repo, r, diagnosis="unexpected write", approved=digest,
                               output=self.repo / "bad.patch")
            key.assert_not_called()
            send.assert_not_called()
            result = repair.suggest(self.repo, r, diagnosis="unexpected write", approved=digest, output=out)
            self.assertTrue(result["requires_review"])
            self.assertFalse(result["tested"])
            self.assertFalse(result["applied_to_worktree"])
            self.assertEqual(out.read_bytes(), text.encode())
            with self.assertRaises(ValueError):
                repair.suggest(self.repo, r, diagnosis="unexpected write", approved=digest, output=out)
            send.assert_called_once()
        self.assertEqual(self.git("rev-parse", "HEAD"), before)
        self.assertEqual(self.git("status", "--porcelain"), "")

    def test_repair_rejects_bad_response_unsafe_input_and_out_of_scope(self):
        r = self._blocked()
        for reason in ("manual_replan", "failed:security", "scan_incomplete"):
            with self.assertRaises(ValueError):
                repair.suggest(self.repo, dict(r, blockers=[reason]))
        with self.assertRaises(ValueError):
            repair.suggest(self.repo, r, diagnosis=" ".join(("authorization:", "Bearer", "example-value")))
        other = self.change("different\n", "policy.json")
        bad_patch = self.git("diff", self.first, other) + "\n"
        out = self.root / "out.patch"
        digest = repair.suggest(self.repo, r)["digest"]
        with patch.object(team_model.model, "api_key", return_value="test-secret"), \
                patch.object(team_model.model, "request_review") as send:
            for text in ("bad", "test-secret", "new file mode 100644", bad_patch):
                reply = {"choices": [{"message": {"content": json.dumps({"patch": text})}}]}
                send.return_value = json.dumps(reply).encode()
                with self.assertRaises(ValueError):
                    repair.suggest(self.repo, r, approved=digest, output=out)
                self.assertFalse(out.exists())

    def test_repair_rejects_ambiguous_answers_and_refusals(self):
        choice = {"message": {"content": json.dumps({"patch": "some text"})}}
        for obj in ({"choices": [choice, choice]}, {"choices": [choice], "error": "upstream"},
                    {"choices": [dict(choice, message=dict(choice["message"], refusal="refused"))]}):
            with self.subTest(obj), self.assertRaises(ValueError):
                repair._patch(json.dumps(obj).encode(), "test-not-a-key")

    def test_conflict_preview_includes_both_sides(self):
        self.git("checkout", "-b", "other", self.base)
        self.snapshot.update(base=self.change("if offline: return\nwrite()\n"), mergeable=False)
        report = self.assess()
        preview = repair.prepare(self.repo, report)
        body = json.loads(preview["request"]["messages"][1]["content"])
        self.assertIn("offline", body["base_changes"][0]["patch"])
        self.assertIn("paused", body["candidate"][0]["patch"])

    def test_cli_snapshot_base_policy_and_exit_codes(self):
        source = self.root / "source.json"
        output = self.root / "out.json"
        source.write_text(json.dumps(self.snapshot))
        args = ["run", "--repo", str(self.repo), "--snapshot", str(source),
                "--expect-base", self.base, "--base-policy", "policy.json", "--json"]
        with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            self.assertEqual(main(args), 0)
            self.assertEqual(main(args + ["--require-ready"]), 1)
            self.assertEqual(main(args + ["--expect-head", "e"*40]), 2)
            self.snapshot.update(approvals=["peer"])
            source.write_text(json.dumps(self.snapshot))
            self.assertEqual(main(args + ["--require-ready", "--out", str(output)]), 0)
            self.assertTrue(json.loads(output.read_text())["ready"])
            self.assertEqual(main(args + ["--out", str(output)]), 2)
            self.assertEqual(main(args + ["--history", str(self.repo / "state.sqlite")]), 2)

    def setup_issue(self):
        preview = team_model.prepare(self.repo, self.base, self.first)
        report = {k: preview[k] for k in ("base", "head", "merge_base", "digest")}
        report.update(observe_only=True, model="fixture-model", findings=[
            dict(path="editor.py", line=1, side="LEFT", source="fixture-model",
                 issue="guard", evidence="missing guard", test="pause then write")])
        self.snapshot["approvals"] = ["peer"]
        self.assertIn("open_findings", self.assess(review=report)["blockers"])

    def test_advance_base(self):
        self.setup_issue()
        self.git("checkout", "-b", "base2", self.base)
        self.snapshot["base"] = self.change("elsewhere\n", "other.txt")
        self.assertIn("open_findings", self.assess()["blockers"])

    def test_advance_head(self):
        self.setup_issue()
        self.snapshot["head"] = self.change("elsewhere\n", "other.txt")
        self.assertIn("open_findings", self.assess()["blockers"])

    def test_live_empty(self):
        self.setup_issue()
        self.assertIn("open_findings", self.paid()["blockers"])

    def test_disposition_is_bound_to_prior_record_and_current_version(self):
        self.setup_issue()
        current = self.assess()
        self.assertEqual(current["finding_delta"]["repeated"], 1)
        finding = current["findings"][0]
        record = dict(binding=current["disposition_binding"], items=[
            dict(id=finding["id"], decision="false_positive", evidence="explicit counterexample in fixture")])
        self.snapshot["head"] = self.change("if paused: return\nwrite(2)\n")
        with self.assertRaises(ValueError):
            self.assess(disposition=record)
        revised = self.assess()
        self.assertEqual(revised["findings"][0]["origin_head"], self.first)
        record["binding"] = revised["disposition_binding"]
        record["items"][0].update(decision="fixed", evidence="regression test passes with original guard")
        with self.assertRaises(ValueError):
            self.assess(disposition=dict(record, items=[dict(record["items"][0], evidence="")]))
        self.snapshot["checks"]["ci"] = "fail"
        with self.assertRaises(ValueError):
            self.assess(disposition=record)
        self.snapshot["checks"]["ci"] = "pass"
        result = self.assess(disposition=record)
        self.assertEqual(result["findings"], [])
        self.assertEqual(result["dispositions"][0]["finding"]["id"], finding["id"])
        self.assertEqual(self.assess()["dispositions"], result["dispositions"])
        with self.assertRaises(ValueError):
            self.assess(disposition=record)

    def test_same_head_intent_change_needs_new_approval(self):
        self.snapshot.update(approvals=["peer"], approval_ids={"peer": 4}, intent_id="a"*64)
        self.assertTrue(self.assess()["ready"])
        self.snapshot.update(intent_id="b"*64)
        result = self.assess()
        self.assertEqual(result["revision"]["reapproval"], "intent_changed")
        self.assertFalse(result["ready"])
        self.assertFalse(self.assess()["ready"])
        self.snapshot.update(approval_ids={"peer": 9})
        self.assertTrue(self.assess()["ready"])

    def test_same_head_base_change_does_not_reuse_approval(self):
        self.snapshot.update(approvals=["peer"])
        self.assertTrue(self.assess()["ready"])
        self.git("checkout", "-b", "target", self.base)
        self.snapshot["base"] = self.change("edit\n", "other.txt")
        self.assertFalse(self.assess()["ready"])
        self.assertFalse(self.assess()["ready"])

    def test_reobserved_on_new_head_cannot_claim_fixed_there(self):
        self.setup_issue()
        first = self.assess()["findings"][0]
        self.snapshot["head"] = self.change("unrelated\n", "other.txt")
        preview = team_model.prepare(self.repo, self.base, self.snapshot["head"])
        report = {k: preview[k] for k in ("base", "head", "merge_base", "digest")}
        report.update(observe_only=True, model="fixture-model", findings=[
            {k: first[k] for k in ("path", "line", "issue", "evidence", "test", "side", "source")}])
        self.assess(review=report)
        same = self.assess()
        with self.assertRaises(ValueError):
            self.assess(disposition=dict(binding=same["disposition_binding"], items=[
                dict(id=first["id"], decision="fixed", evidence="unrelated change passed CI")]))

    def test_public_summary_uses_only_fixed_labels_and_counts(self):
        from reviewlab import render
        self.setup_issue()
        report = self.assess()
        with self.assertRaises(ValueError):
            render.public_summary(report)
        injection = "@anyone ![x](https://example.invalid/) <!-- -->"
        report.update(source="github", reasons=[injection])
        report["quorum"]["voters"] = [injection]
        report["findings"][0]["issue"] = injection
        report["checks"][injection] = "unknown"
        report["pending"].append("unknown:" + injection)
        text = render.public_summary(report)
        self.assertNotIn("anyone", text)
        self.assertNotIn("example.invalid", text)
        self.assertIn(self.first, text)
        self.assertIn("高风险", text)
        self.assertIn("阻断", text)
        self.assertIn("Orca", text)
        with self.assertRaises(ValueError):
            render.public_summary(dict(report, head=injection))

    def test_all_seen_ids_retired_even_before_permission_granted(self):
        self.snapshot.update(intent_id="a"*64, seen_review_ids=[9])
        self.assess()
        self.snapshot.update(intent_id="b"*64)
        self.assess()
        self.snapshot.update(approvals=["peer"], approval_ids={"peer": 9})
        self.assertFalse(self.assess()["ready"])
        self.snapshot.update(approval_ids={"peer": 10}, seen_review_ids=[9, 10])
        self.assertTrue(self.assess()["ready"])

    def test_known_id_cannot_move_between_heads(self):
        self.snapshot.update(approvals=["peer"], approval_ids={"peer": 3})
        self.assertTrue(self.assess()["ready"])
        self.snapshot["head"] = self.change("write(3)\n")
        self.assertFalse(self.assess()["ready"])
        self.assertFalse(self.assess()["ready"])
        self.snapshot["approval_ids"]["peer"] = 4
        self.assertTrue(self.assess()["ready"])

    def test_threads_missing_does_not_clear_last_blocker(self):
        self.snapshot.update(approvals=["peer"], unresolved_threads=1)
        self.assertIn("unresolved_threads", self.assess()["blockers"])
        del self.snapshot["unresolved_threads"]
        self.assertIn("discussions_unknown", self.assess()["pending"])
        self.snapshot["unresolved_threads"] = 0
        self.assertTrue(self.assess()["ready"])

    def test_merge_archive_needs_matching_history(self):
        self.assess()
        self.snapshot.update(head=self.change("other()\n"), merged=True, merge_sha="c"*40)
        with self.assertRaises(ValueError):
            self.assess()

    def test_cached_false_positive_survives_empty_import_but_not_fresh_result(self):
        from reviewlab import batches
        settings = dict(destination="d"*64, model="fixture-model", token_field="max_tokens")
        cache = self.root / "cache"
        cache.mkdir(mode=0o700)
        def response(_):
            return [dict(path="editor.py", line=1, side="LEFT", source="fixture-model",
                         issue="guard", evidence="missing guard", test="verify")]
        plan = batches.prepare(self.repo, self.base, self.first, self.rules, **settings)
        session = batches.Session(settings, cache, plan["digest"], response)
        first = self.assess(batch=session)
        preview = team_model.prepare(self.repo, self.base, self.first)
        report = {k: preview[k] for k in ("base", "head", "merge_base", "digest")}
        report.update(observe_only=True, model="fixture-model", findings=[])
        current = self.assess(review=report, history_mode="simulation")
        self.assess(history_mode="simulation", disposition=dict(binding=current["disposition_binding"], items=[
            dict(id=first["findings"][0]["id"], decision="false_positive", evidence="assertion passed")]))
        self.assertEqual(self.assess(batch=session)["findings"], [])
        for cached in cache.glob("*.json"):
            cached.unlink()
        self.assertIn("open_findings", self.assess(batch=session)["blockers"])

    def test_upgrade_blocks_legacy_mixed_chain_even_after_clean_looking_refresh(self):
        import sqlite3
        self.setup_issue()
        real = self.assess()
        for failed in (False, True):
            db = self.root / f"legacy-{failed}.sqlite"
            original = dict(real, retired_review_id=8, last_review_id=9)
            original.pop("history_mode", None)
            flow.save(db, None, original)
            simulated = dict(original, review_origin="simulation", review_source="simulation",
                             coverage={"source": "simulation"}, incomplete_review=failed)
            if not failed:
                simulated["findings"] = original["findings"] + [dict(original["findings"][0], issue="other")]
            flow.save(db, 1, simulated)
            flow.save(db, 2, dict(simulated, review_origin=None, review_source="check", coverage=None))
            with self.subTest(failed=failed), self.assertRaisesRegex(ValueError, "迁移"):
                flow.assess(self.repo, self.snapshot, self.rules, history=db)
            with self.subTest(unchanged=failed), sqlite3.connect(db) as con:
                rows = con.execute("SELECT body FROM runs ORDER BY id").fetchall()
                self.assertEqual(len(rows), 3)
                self.assertEqual(json.loads(rows[0][0]), original)

    def test_old_single_digest_never_grants_pass_after_upgrade(self):
        self.snapshot.update(approvals=["peer"], approval_ids={"peer": 9})
        self.snapshot["checks"]["ai-review"] = "unknown"
        result = self.paid()
        self.assertTrue(result["ready"])
        for validator in (None, "legacy"):
            for issue in (False, True):
                db = self.root / f"{validator}-{issue}.sqlite"
                old = dict(result, retired_review_id=9)
                old.pop("history_mode", None)
                old.pop("single_validator", None)
                if validator:
                    old["single_validator"] = validator
                if issue:
                    old["findings"] = [dict(path="editor.py", line=1, side="LEFT", issue="guard",
                                            source="fixture-model", evidence="old guard", test="verify")]
                flow.save(db, None, old)
                upgraded = flow.assess(self.repo, self.snapshot, self.rules, history=db)
                self.assertEqual(upgraded["checks"]["ai-review"], "unknown")
                self.assertEqual(bool(upgraded["findings"]), issue)
                self.assertEqual(upgraded["quorum"]["voters"], [])
                self.assertEqual(upgraded["retired_review_id"], 9)

    def test_same_head_disposition_does_not_replace_original_prediction(self):
        self.setup_issue()
        first = self.assess()
        item = first["findings"][0]
        self.assess(disposition=dict(binding=first["disposition_binding"], items=[
            dict(id=item["id"], decision="false_positive", evidence="verified normal control")]))
        self.snapshot.update(merged=True, merge_sha="e"*40)
        archived = self.assess()
        self.assertFalse(archived["findings"])
        merged = outcomes.register({"reports": [archived]})["reports"][0]
        self.assertEqual(merged["prediction"]["findings"][0]["issue"], item["issue"])
        self.assertEqual(merged["source"], "snapshot")

    def test_legacy_refresh_cannot_drop_proven_open_issue_or_retired_id(self):
        self.setup_issue()
        db = self.root / "old-rows.sqlite"
        record = self.assess()
        record.pop("history_mode", None)
        record.update(retired_review_id=8, last_review_id=10)
        flow.save(db, None, record)
        flow.save(db, 1, dict(record, findings=[], retired_review_id=None, last_review_id=0))
        self.snapshot.update(approval_ids={"peer": 8})
        upgraded = flow.assess(self.repo, self.snapshot, self.rules, history=db)
        self.assertIn("open_findings", upgraded["blockers"])
        self.assertEqual(upgraded["findings"], record["findings"])
        self.assertEqual(upgraded["quorum"]["voters"], [])
        self.assertEqual(upgraded["last_review_id"], 10)
        self.assertEqual(upgraded["retired_review_id"], 8)
