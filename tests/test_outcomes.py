"""从已合并记录到复验，全部使用合成样本和临时目录。"""
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
import io
import json
from pathlib import Path
import tempfile
import unittest

from reviewlab import gate, outcomes as o
from reviewlab.policy import load


class OutcomesTest(unittest.TestCase):
    def setUp(self):
        self.history = load(o.EXAMPLES / "history.json")
        self.baseline = gate.read_policy(o.EXAMPLES / "baseline.json")
        self.candidate = gate.read_policy(o.EXAMPLES / "candidate.json")
        self.sets = o.freeze(self.history, "synthetic-1")
        self.batch = load(o.EXAMPLES / "calibration-review.json")
        self.blind_batch = load(o.EXAMPLES / "blind-review.json")

    def compare(self, **options):
        return o.evaluate(self.sets["calibration"], self.baseline, self.candidate,
                          **{"candidate_findings": self.batch, **options})

    def blind(self, **options):
        return o.evaluate(self.sets["blind"], self.baseline, self.candidate,
                          **{"candidate_findings": self.blind_batch, **options})

    def test_ambiguous_release_never_assigns_incident_implicitly(self):
        cases = self.history.pop("cases")
        ledger = o.register(self.history)
        first, other, unresolved = o.trace(ledger, release="v1")
        self.assertIsNone(first["case_id"])
        self.assertEqual(other["events"], [])
        self.assertEqual(len(unresolved["unattributed"]), 4)
        with self.assertRaisesRegex(ValueError, "人工归因"):
            o.freeze(ledger, "v1")
        ledger = o.register(ledger, {"cases": cases})
        first, other = o.trace(ledger, release="v1")
        self.assertEqual(first["report"]["number"], 101)
        self.assertEqual(first["report"]["head"], cases[0]["head"])
        self.assertEqual([e["kind"] for e in first["events"]], ["incident", "rollback", "fix"])
        self.assertEqual([e["kind"] for e in other["events"]], ["normal"])
        self.assertEqual({e["kind"] for e in ledger["events"]}, set(o.KINDS))
        self.assertEqual(o.freeze(ledger, "synthetic-1"), self.sets)

    def test_duplicate_rows_or_orphans_rejected(self):
        for table in o.TABLES:
            with self.subTest(table=table), self.assertRaises(ValueError):
                o.register(self.history, {table: self.history[table][:1]})
        orphan = dict(self.history["events"][0], id="pending")
        with self.assertRaisesRegex(ValueError, "未归因"):
            o.freeze(o.register(self.history, {"events": [orphan]}), "v1")
        unobserved = dict(self.history["releases"][0], release="another")
        with self.assertRaisesRegex(ValueError, "尚无观察结果"):
            o.freeze(o.register(self.history, {"releases": [unobserved]}), "v1")

    def test_malformed_evidence_or_inconsistent_versions(self):
        invalid = [
            ("reports", {"merged": 1}), ("reports", {"complete": False}), ("reports", {"status": "waiting"}),
            ("reports", {"merge_sha": None}), ("reports", {"head": "1234567"}),
            ("reports", {"repository": "invalid"}), ("reports", {"findings": None}),
            ("releases", {"merges": ["a" * 40]}), ("events", {"kind": "other"}),
            ("events", {"release": "other"}), ("events", {"evidence": ""}),
            ("events", {"observed_at": "2025-12-31T00:00:00Z"}),
            ("cases", {"events": ["E4"]}), ("cases", {"events": ["E5"]}),
            ("cases", {"expected_findings": []}), ("cases", {"reviewer": "  "}),
            ("cases", {"head": "a" * 40}), ("cases", {"number": 103}),
            ("cases", {"events": ["E1", "E1"]}), ("cases", {"expected_risk": "unknown"}),
        ]
        for table, changes in invalid:
            with self.subTest(table=table, changes=changes), self.assertRaises(ValueError):
                history = deepcopy(self.history)
                history[table][0].update(changes)
                o.register(history)

    def test_missing_controls_or_adverse_cases_do_not_pass(self):
        self.history["cases"][0]["expected_findings"] = []
        for event in self.history["events"][:3]:
            event["kind"] = "normal"
        with self.assertRaisesRegex(ValueError, "缺陷样本和正常对照"):
            o.freeze(self.history, "other")

    def test_split_leakage(self):
        for changes in ({"group": "save"}, {"split": "calibration"}):
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, "泄漏"):
                history = deepcopy(self.history)
                history["cases"][3].update(changes)
                o.register(history)
        duplicate = self.history["reports"][0]["head"]
        self.history["reports"][3]["head"] = self.history["reports"][3]["prediction"]["head"] = duplicate
        with self.assertRaisesRegex(ValueError, "重复"):
            o.register(self.history)

    def test_input_omits_outcomes_and_prior_predictions(self):
        features = o.inputs(self.sets["blind"])
        self.assertEqual(len(features["cases"]), 3)
        for row in features["cases"]:
            self.assertEqual(set(row), {"case_id", "number", "repository", "base", "head", "change"})
        self.assertNotIn("C101", json.dumps(self.sets["blind"]))
        self.assertNotIn("C201", json.dumps(self.sets["calibration"]))

    def test_snapshot_or_batch_version_mismatch(self):
        for key, value in (("version", "v2"), ("split", "blind"), ("dataset_id", "b" * 64)):
            with self.subTest(dataset=key), self.assertRaises(ValueError):
                o.inputs(dict(self.sets["calibration"], **{key: value}))
            with self.subTest(batch=key), self.assertRaises(ValueError):
                self.compare(candidate_findings=dict(self.batch, **{key: value}))
        self.sets["calibration"]["ledger"]["cases"][0]["expected_risk"] = "normal"
        with self.assertRaisesRegex(ValueError, "摘要"):
            self.compare()

    def test_results_must_be_complete_unique_and_version_pinned(self):
        original = self.batch["results"]
        for rows in (original[1:], original + original[:1]):
            with self.assertRaises(ValueError):
                self.compare(candidate_findings=dict(self.batch, results=rows))
        for field, value in (("case_id", "C201"), ("head", original[1]["head"]), ("base", "a"*40),
                             ("complete", 1), ("findings", None)):
            with self.subTest(field=field), self.assertRaises(ValueError):
                rows = [dict(original[0], **{field: value}), *original[1:]]
                self.compare(candidate_findings=dict(self.batch, results=rows))
        self.batch["results"][0]["findings"][0]["path"] = "unrelated.py"
        with self.assertRaises(ValueError):
            self.compare()

    def test_external_status_only_needs_separate_review(self):
        self.history["reports"][0]["review_source"] = "check"
        self.sets = o.freeze(self.history, "synthetic-1")
        with self.assertRaisesRegex(ValueError, "缺少审查来源"):
            self.compare()
        batch = dict(self.batch, dataset_id=self.sets["calibration"]["dataset_id"])
        result = self.compare(baseline_findings=batch, candidate_findings=batch)
        self.assertTrue(result["passed"])

    def test_defect_detection_and_classification_are_independent(self):
        only_rules = self.compare(candidate_findings=None)
        self.assertEqual(only_rules["baseline"]["counts"],
                         dict(misses=1, false_positives=1, under=2, over=1))
        self.assertEqual(only_rules["candidate"]["counts"],
                         dict(misses=1, false_positives=1, under=0, over=0))
        self.assertEqual(only_rules["candidate"]["false_alarm_rate"], 0.5)
        self.assertEqual(only_rules["candidate"]["errors"][0]["risk"], "high")
        self.assertFalse(only_rules["passed"])
        self.candidate = self.baseline
        only_reviewer = self.compare()
        self.assertEqual(only_reviewer["candidate"]["counts"],
                         dict(misses=0, false_positives=0, under=2, over=1))

    def test_exact_issue_matching_deduplicates_sources_but_respects_side(self):
        findings = self.batch["results"][0]["findings"]
        findings.append(dict(findings[0], source="model", evidence="second"))
        self.assertEqual(self.compare()["candidate"]["matched"], 1)
        findings[0]["side"] = "LEFT"
        result = self.compare()
        self.assertEqual(result["candidate"]["counts"]["false_positives"], 1)
        self.assertEqual(result["regressions"], ["C101"])

    def test_regression_gate_cannot_offset_a_new_error_with_an_old_fix(self):
        self.batch["results"][1]["findings"] = [{"issue": "other", "path": "storage/save.py", "line": 9}]
        result = self.compare(limits=dict.fromkeys(o.METRICS, 5))
        self.assertEqual(result["delta"]["false_positives"], 0)
        self.assertEqual(result["exceeded"], [])
        self.assertEqual(result["regressions"], ["C102"])
        self.assertFalse(result["passed"])

    def test_replay_classifier_limits_and_signal_terms(self):
        result = self.compare(candidate_findings=None, limits=dict.fromkeys(o.METRICS, 1))
        self.assertTrue(result["passed"])
        with self.assertRaises(ValueError):
            self.compare(limits=dict.fromkeys(o.METRICS, -1))
        self.candidate["signal_terms"] = {"extra": {"side": "added", "paths": ["*"], "contains": ["term"]}}
        with self.assertRaisesRegex(ValueError, "重新采集"):
            self.compare()
        self.baseline = self.candidate
        with self.assertRaisesRegex(ValueError, "重新采集"):
            self.compare()

    def test_blind_requires_unchanged_passing_calibration(self):
        calibration = self.compare()
        result = self.blind(calibration=calibration)
        self.assertEqual(result["baseline"]["recall"], 0.5)
        self.assertEqual(result["candidate"]["matched"], 2)
        self.assertTrue(result["passed"])
        self.assertFalse(result["adopted"])
        self.assertEqual(result["calibration_id"], calibration["report_id"])
        for report in (None, result, dict(calibration, passed=False), dict(calibration, delta={}),
                       self.compare(limits=dict.fromkeys(o.METRICS, 1))):
            with self.assertRaisesRegex(ValueError, "盲测"):
                self.blind(calibration=report)
        with self.assertRaisesRegex(ValueError, "盲测"):
            self.blind(calibration=calibration,
                       candidate_findings=dict(self.blind_batch, reviewer_version="different"))
        self.candidate["max_lines"] += 1
        with self.assertRaisesRegex(ValueError, "盲测"):
            self.blind(calibration=calibration)

    def test_cli_workflow_and_no_overwrite(self):
        def run(*args, expected=0):
            output, errors = io.StringIO(), io.StringIO()
            with redirect_stdout(output), redirect_stderr(errors):
                code = o.main(list(map(str, args)))
            self.assertEqual(code, expected, errors.getvalue())
            return json.loads(output.getvalue()) if output.getvalue() else None

        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            examples = o.EXAMPLES
            ledger, dataset = directory / "ledger.json", directory / "sets"
            report, batch, partial = (directory / name for name in ("report.json", "batch.json", "one.json"))
            row = self.history["reports"].pop(0)
            report.write_text(json.dumps(dict(row, raw_log="do-not-copy")), encoding="utf-8")
            batch.write_text(json.dumps(self.history), encoding="utf-8")
            run("import", "--report", report, "--out", partial)
            self.assertNotIn("do-not-copy", partial.read_text(encoding="utf-8"))
            run("import", "--ledger", partial, "--input", batch, "--out", ledger)
            self.assertEqual(len(run("trace", "--ledger", ledger, "--release", "v1")["trace"]), 2)
            args = ["freeze", "--ledger", ledger, "--out", dataset, "--version", "synthetic-1"]
            self.assertEqual(run(*args)["dataset_id"], self.batch["dataset_id"])
            run(*args, expected=2)
            policies = ["--baseline", examples / "baseline.json", "--candidate", examples / "candidate.json"]
            cal = ["evaluate", "--dataset", dataset / "calibration.json", *policies]
            run(*cal, expected=1)
            outfile = directory / "calibration-report.json"
            args = [*cal, "--candidate-findings", examples / "calibration-review.json", "--out", outfile]
            self.assertTrue(run(*args)["passed"])
            before = outfile.read_bytes()
            run(*args, expected=2)
            self.assertEqual(outfile.read_bytes(), before)
            self.assertTrue(run("evaluate", "--dataset", dataset / "blind.json", *policies,
                                "--candidate-findings", examples / "blind-review.json",
                                "--calibration", outfile)["passed"])
            self.assertTrue(run("demo")["passed"])

    def test_test_artifact_links_release_fix_merge_and_simulated_events(self):
        report = self.history["reports"][0]
        artifact = dict(prerelease=True, pr=report["number"], fix_sha=report["head"],
                        target_sha=report["merge_sha"], sha256="b"*64)
        release = dict(self.history["releases"][0], test_artifact=artifact, merges=[report["merge_sha"]])
        events = [dict(self.history["events"][0], id=kind, kind=kind, simulated=True) for kind in o.KINDS]
        evidence = dict(reports=[report], releases=[release], events=events)
        trace = o.trace(o.register(evidence))
        self.assertEqual(trace[0]["test_artifact"], artifact)
        self.assertEqual(len(trace[1]["unattributed"]), len(o.KINDS))
        for key, value in (("prerelease", False), ("pr", 99), ("target_sha", report["head"]),
                           ("fix_sha", report["base"]), ("sha256", "invalid")):
            with self.subTest(key=key), self.assertRaises(ValueError):
                o.register(dict(evidence, releases=[dict(release, test_artifact=dict(artifact, **{key:value}))]))
        for event in (self.history["events"][0], dict(events[0], simulated=False)):
            with self.assertRaises(ValueError):
                o.register(dict(evidence, events=[event]))

    def test_incomplete_or_simulated_review_not_a_live_merge_observation(self):
        for key, value in (("history_mode", "simulation"), ("review_origin", "simulation"),
                           ("incomplete_review", True)):
            with self.subTest(key=key), self.assertRaises(ValueError):
                o.register(dict(reports=[dict(self.history["reports"][0], **{key:value})]))

    def test_score_denominators_are_explicit(self):
        for score in (self.compare()["baseline"], self.compare()["candidate"]):
            self.assertEqual(score["denominators"], {
                "expected_findings": score["matched"] + score["counts"]["misses"],
                "predicted_findings": score["matched"] + score["counts"]["false_positives"],
                "controls": score["controls"], "risk_cases": score["cases"]})

    def test_false_alarm_preserved_after_disposition_and_sources_stratified(self):
        normal = next(r for r in self.history["reports"] if r["number"] == 103)
        predicted = deepcopy(normal["findings"])
        self.assertTrue(predicted)
        normal.update(source="github", findings=[], prediction=dict(
            head=normal["head"], base=normal["base"], findings=predicted, source="report"))
        for report in self.history["reports"]:
            if report is not normal:
                report["source"] = "synthetic"
        control = next(r for r in self.history["cases"] if r["number"] == 103)
        for event in self.history["events"]:
            if event["id"] in control["events"]:
                event["simulated"] = True
        dataset = o.freeze(self.history, "mixed")["calibration"]
        result = o.evaluate(dataset, self.baseline, self.candidate)
        for group in ("baseline", "candidate"):
            score = result[group]
            self.assertEqual(score["counts"]["false_positives"], 1)
            self.assertEqual(score["denominators"]["predicted_findings"], 1)
            observed = score["by_source"]["github:simulated"]
            self.assertEqual(observed["denominators"]["controls"], 1)
            self.assertEqual(observed["counts"]["false_positives"], 1)
            self.assertEqual(score["by_source"]["synthetic:simulated"]["denominators"]["risk_cases"], 2)
        self.assertNotIn("prediction", json.dumps(o.inputs(dataset)))
        self.assertNotIn("simulated", json.dumps(o.inputs(dataset)))
        for event in self.history["events"]:
            if event["id"] in control["events"]:
                event["simulated"] = False
        dataset = o.freeze(self.history, "observed")["calibration"]
        self.assertIn("github:observed", o.evaluate(dataset, self.baseline, self.candidate)["candidate"]["by_source"])

    def test_no_original_prediction_requires_separate_batch(self):
        report = self.history["reports"][0]
        report["source"] = "github"
        report.pop("prediction", None)
        dataset = o.freeze(self.history, "synthetic-1")["calibration"]
        with self.assertRaises(ValueError):
            o.evaluate(dataset, self.baseline, self.candidate)
        separate = dict(self.batch, dataset_id=dataset["dataset_id"])
        self.assertTrue(o.evaluate(dataset, self.baseline, self.candidate, baseline_findings=separate,
                                   candidate_findings=separate)["passed"])
        report["prediction"] = dict(head="c"*40, base=report["base"], source="live", findings=[])
        with self.assertRaises(ValueError):
            o.register(self.history)
