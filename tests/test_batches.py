"""No paid calls. Exercise coverage and recovery against disposable Git objects."""
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import unittest

from reviewlab import batches, gate


class BatchesTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.repo = self.root / "git"
        self.repo.mkdir()
        self.git("init", "-q", "-b", "main", "--template=")
        (self.repo / "old.txt").write_text("a\nb\nc")
        (self.repo / "x.py").write_text("a\n" * 60)
        self.base = self.commit()
        (self.repo / "old.txt").rename(self.repo / "new.txt")
        (self.repo / "x.py").write_text("new\n" + "a\n" * 58 + "other\n")
        (self.repo / "long.txt").write_text("汉字 " * 8000, encoding="utf-8")
        for i in range(15):
            (self.repo / f"item {i}.txt").write_text("line\n" * (403 if i == 0 else 1))
        self.head = self.commit()
        self.cfg = gate.read_policy()
        self.settings = dict(destination="a"*64, model="fixture", token_field="max_tokens")
        self.cache = self.root / "private"
        self.cache.mkdir(mode=0o700)

    def git(self, *args):
        return subprocess.check_output(["git", "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgSign=false",
                                        "-c", "user.name=Example", "-c", "user.email=example@example.invalid",
                                        *args], cwd=self.repo).decode().strip()

    def commit(self):
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "fixture")
        return self.git("rev-parse", "HEAD")

    def plan(self, **options):
        return batches.prepare(self.repo, self.base, self.head, self.cfg, **{**self.settings, **options})

    def test_complete_and_bounded(self):
        plan = self.plan()
        self.assertTrue(plan["covered"])
        self.assertEqual(len(plan["files"]), 19)
        seen, fragments = set(), []
        kinds = set()
        for b in plan["batches"]:
            kinds.add(b["kind"])
            self.assertLessEqual(len(b["paths"]), 12)
            self.assertLessEqual(b["lines"], 400)
            body = b["request"]["messages"][1]["content"]
            self.assertLessEqual(len(body.encode()), 32768)
            self.assertEqual(b["body_sha256"], hashlib.sha256(batches.encode(b["request"])).hexdigest())
            if b["kind"] != "detail":
                continue
            for item in json.loads(body):
                for side, key in (("LEFT", "deleted_lines"), ("RIGHT", "added_lines")):
                    for line in item[key]:
                        seen.add((item["path"], side, line))
                if item["path"] == "long.txt":
                    fragments.extend(row[3] for row in item["patch"] if row[0] == "+")
        self.assertEqual(kinds, {"detail", "cross"})
        self.assertEqual(len(seen), plan["lines"])
        self.assertEqual("".join(fragments), "汉字 " * 8000)
        self.assertIn(("old.txt", "LEFT", 3), seen)
        self.assertIn(("new.txt", "RIGHT", 3), seen)
        self.assertIn(("x.py", "RIGHT", 60), seen)

    def test_changed_binding(self):
        initial = self.plan()["digest"]
        self.assertNotEqual(initial, self.plan(destination="b"*64)["digest"])
        self.assertNotEqual(initial, self.plan(model="another")["digest"])
        self.cfg["max_lines"] += 1
        self.assertNotEqual(initial, self.plan()["digest"])

    def test_unsupported_blocks_entire_send(self):
        for name, content in (("binary", b"nul\0"), ("empty", b""),
                              ("docs.md", ("password" + " = 'invalid-example'").encode())):
            (self.repo / name).write_bytes(content)
        self.head = self.commit()
        plan = self.plan()
        self.assertFalse(plan["covered"])
        self.assertEqual(len(plan["gaps"]), 3)
        self.assertNotIn("invalid-example", json.dumps(plan))
        with self.assertRaises(ValueError):
            batches.execute(plan, self.cache, plan["digest"], self.fail)

    def test_manual_consent_failure_resume_and_tamper(self):
        plan = self.plan()
        with self.assertRaises(ValueError):
            batches.execute(plan, self.cache, "b"*64, self.fail)
        calls = []
        def send(request):
            calls.append(request)
            if len(calls) == 2:
                raise TimeoutError()
            return []

        partial = batches.execute(plan, self.cache, plan["digest"], send)
        self.assertFalse(partial["complete"])
        self.assertEqual(len(calls), 2)
        resumed = batches.execute(plan, self.cache, plan["digest"], send)
        self.assertTrue(resumed["complete"])
        self.assertEqual(len(calls), len(plan["batches"]) + 1)
        self.assertTrue(batches.execute(plan, self.cache, plan["digest"], self.fail)["complete"])
        plan["batches"][0]["request"]["model"] = "other"
        with self.assertRaises(ValueError):
            batches.execute(plan, self.cache, plan["digest"], self.fail)

    def test_typographic_spaces_but_no_control_characters(self):
        note = self.repo / "note.md"
        note.write_text("heading\u3000label", encoding="utf8")
        self.head = self.commit()
        self.assertTrue(self.plan()["covered"])
        note.write_text("heading\u202elabel", encoding="utf8")
        self.head = self.commit()
        self.assertFalse(self.plan()["covered"])

    def test_session_partial_and_recovery_in_gate(self):
        from reviewlab import demo, flow
        snapshot = dict(demo.sample(), base=self.base, head=self.head, approvals=["reviewer"])
        snapshot["checks"]["ai-review"] = "unknown"
        # Keep the local 16,384 character ceiling while exercising a >32KiB UTF-8 row.
        (self.repo / "long.txt").write_text("汉字 " * 5000, encoding="utf-8")
        self.head = snapshot["head"] = self.commit()
        history = self.root / "report.sqlite"
        def run(**kw):
            return flow.assess(self.repo, snapshot, self.cfg, history=history, **kw)
        def failed(_):
            raise TimeoutError()
        def session(send):
            return batches.Session(self.settings, self.cache, self.plan()["digest"], send)
        result = run(batch=session(failed))
        self.assertIn("incomplete_review", result["blockers"])
        self.assertFalse(run()["ready"])
        from unittest.mock import patch
        provider = batches.ProviderSession(self.settings, self.cache, self.plan(source="provider")["digest"])
        with patch.object(batches, "send_once", return_value=[]) as transport:
            ready = run(batch=provider)
            self.assertTrue(transport.called)
        self.assertTrue(ready["ready"])
        self.assertTrue(ready["coverage"]["complete"])
        self.assertIn("unknown:ai-review", run()["pending"])
        self.assertNotIn("request", ready["coverage"]["batches"][0])

    def test_forged_cache_and_wrong_position(self):
        plan = self.plan()
        def wrong(_):
            return [dict(path="absent", line=20, side="LEFT", source="fixture",
                         issue="other", evidence="unbound", test="should reject")]
        self.assertFalse(batches.execute(plan, self.cache, plan["digest"], wrong)["complete"])
        out = batches.execute(plan, self.cache, plan["digest"], lambda _: [])
        self.assertTrue(out["complete"])
        file = next(self.cache.glob("*.json"))
        file.write_text("{}")
        self.assertFalse(batches.execute(plan, self.cache, plan["digest"], self.fail)["complete"])

    def test_preview_cli_and_changed_destination(self):
        from contextlib import redirect_stdout
        import io
        import os
        from unittest.mock import patch
        from reviewlab import demo
        from reviewlab.__main__ import main
        snapshot = self.root / "test.json"
        snapshot.write_text(json.dumps(dict(demo.sample(), base=self.base, head=self.head)))
        out = self.root / "preview.json"
        args = ["run", "--snapshot", str(snapshot), "--repo", str(self.repo), "--expect-base", self.base,
                "--expect-head", self.head, "--out", str(out), "--batch-preview"]
        with patch.dict(os.environ, {"PR_LAB_BASE_URL": "https://test.invalid/v1"}), \
                patch.object(batches.provider, "api_key", side_effect=AssertionError), redirect_stdout(io.StringIO()):
            self.assertEqual(main(args), 0)
            preview = json.loads(out.read_text(encoding="utf8"))
            self.assertNotIn("https://test.invalid", str(preview))
            self.assertTrue(preview["covered"])
            os.environ["PR_LAB_BASE_URL"] = "https://wrong.invalid"
            with self.assertRaises(ValueError):
                batches.send_once(preview["batches"][0]["request"], preview["destination"])

    def test_cached_false_positive_stays_closed_until_fresh_observation(self):
        from reviewlab import demo, flow
        self.head = self.commit_smaller()
        snapshot = dict(demo.sample(), base=self.base, head=self.head, approvals=["peer"])
        snapshot["checks"]["ai-review"] = "unknown"
        history = self.root / "runs.sqlite"
        def run(**kw):
            return flow.assess(self.repo, snapshot, self.cfg, history=history, **kw)
        def suspect(request):
            entry = next((f for f in json.loads(request["messages"][1]["content"]) if f["path"] == "new.txt"), None)
            if not entry or not entry["added_lines"]:
                return []
            return [dict(path="new.txt", line=1, side="RIGHT", source="fixture",
                         issue="example", evidence="possible mismatch", test="run fixture")]
        session = batches.Session(self.settings, self.cache, self.plan()["digest"], suspect)
        report = run(batch=session)
        self.assertIn("open_findings", report["blockers"])
        run(history_mode="simulation", disposition=dict(binding=report["disposition_binding"], items=[
            dict(id=report["findings"][0]["id"], decision="false_positive", evidence="tested control case")]))
        replay = run(batch=session)
        self.assertFalse(replay["findings"])
        self.assertFalse(replay["ready"])
        self.assertEqual(replay["review_source"], "simulation")

    def commit_smaller(self):
        (self.repo / "long.txt").write_text("small")
        return self.commit()

    def test_hidden_paths_in_preview_reports_and_cli(self):
        import io
        from contextlib import redirect_stdout, redirect_stderr
        from unittest.mock import patch
        from reviewlab import demo, flow, render
        from reviewlab.__main__ import main
        bad = ["secret-file.bin", "password-blank", "bad\tname"]
        for name, content in zip(bad, [b"x\0", b"", b"test"]):
            (self.repo / name).write_bytes(content)
        (self.repo / bad[-1]).chmod(0o755)
        self.head = self.commit()
        plan = self.plan()
        self.assertFalse(plan["covered"])
        snapshot = dict(demo.sample(), base=self.base, head=self.head)
        src = self.root / "input.json"
        src.write_text(json.dumps(snapshot))
        report = flow.assess(self.repo, snapshot, self.cfg)
        views = [json.dumps(plan), batches.markdown(plan), json.dumps(report), render.markdown(report)]
        for opt in ([], ["--json"]):
            out = self.root / ("plan" + str(len(opt)))
            buf = io.StringIO()
            args = ["run", "--batch-preview", "--repo", str(self.repo), "--snapshot", str(src),
                    "--expect-base", self.base, "--expect-head", self.head, "--out", str(out)]
            with patch.object(batches, "settings", return_value=self.settings), \
                    redirect_stdout(buf), redirect_stderr(buf):
                self.assertEqual(main(args + opt), 1)
            views.extend([buf.getvalue(), out.read_text()])
        for view in views:
            for name in bad:
                self.assertNotIn(name, view)
                self.assertNotIn(json.dumps(name)[1:-1], view)

    def test_long_added_and_removed_between_context_lines(self):
        contents = []
        for char in ("甲", "乙"):
            contents.append(char * 12000)
            (self.repo / "wide.txt").write_text("before\n" + contents[-1] + "\nafter\n", encoding="utf8")
            self.base, self.head = self.head, self.commit()
        plan = self.plan()
        self.assertTrue(plan["covered"])
        rows = [row for b in plan["batches"] if b["kind"] == "detail"
                for row in json.loads(b["request"]["messages"][1]["content"])[0]["patch"]]
        for mark, expected in zip("-+", contents):
            selected = [r for r in rows if r[0] == mark]
            self.assertTrue(all(r[1] == 2 for r in selected))
            self.assertEqual("".join(r[3] for r in selected), expected)
        self.assertEqual([r[3] for r in rows if r[0] == " "], ["before", "after"])

    def test_cross_samples_split_by_utf8_bytes(self):
        samples = [batches._file(("字"*70 + "/")*6 + str(i), [["+", 1, 0, "汉"*590]]) for i in range(11)]
        groups = list(batches._cross(samples))
        self.assertTrue(all(2 <= len(group) and batches._fits(group) for group in groups))
        self.assertEqual({f["path"] for group in groups for f in group}, {f["path"] for f in samples})

    def test_simulated_cache_cannot_count_as_provider(self):
        from reviewlab import demo, flow, render
        from unittest.mock import patch
        self.head = self.commit_smaller()
        snapshot = dict(demo.sample(), base=self.base, head=self.head, approvals=["peer"])
        snapshot["checks"]["ai-review"] = "unknown"
        history = self.root / "runs.sqlite"
        demo_plan = self.plan()
        session = batches.Session(self.settings, self.cache, demo_plan["digest"], lambda request: [])
        sim = flow.assess(self.repo, snapshot, self.cfg, batch=session, history=history)
        self.assertFalse(sim["ready"])
        self.assertEqual(sim["checks"]["ai-review"], "unknown")
        self.assertEqual(sim["coverage"]["source"], "simulation")
        self.assertIn("模拟", render.markdown(sim))
        provider_plan = self.plan(source="provider")
        self.assertNotEqual(demo_plan["digest"], provider_plan["digest"])
        with self.assertRaises(ValueError):
            batches.execute(provider_plan, self.cache, provider_plan["digest"], lambda _: [])
        real_path = batches.ProviderSession(self.settings, self.cache, provider_plan["digest"])
        # Mock the transport only; no credentials or actual requests.
        with patch.object(batches, "send_once", return_value=[]) as transport:
            result = flow.assess(self.repo, snapshot, self.cfg, batch=real_path, history=history)
            self.assertTrue(result["ready"])
            self.assertEqual(transport.call_count, len(provider_plan["batches"]))
            self.assertEqual(result["coverage"]["source"], "provider")
            target = self.cache / (provider_plan["batches"][0]["digest"] + ".json")
            data = json.loads(target.read_text())
            del data["source"]
            target.write_text(json.dumps(data))
            self.assertFalse(flow.assess(self.repo, snapshot, self.cfg, batch=real_path, history=history)["ready"])

    def test_finish_reason_must_be_explicit(self):
        from unittest.mock import patch
        url = "https://test.invalid/v1/chat/completions"
        request = self.plan()["batches"][0]["request"]
        for finish, content, accepted in ((None, '{"findings":[]}', False), ("length", '{"findings":[]}', False),
                                          ("stop", "", False), ("stop", '{"findings":[]}', True)):
            choice = {"message": {"content": content}}
            if finish:
                choice["finish_reason"] = finish
            raw = json.dumps({"choices": [choice]}).encode()
            with patch.object(batches.provider, "endpoint", return_value=url), \
                    patch.object(batches.provider, "api_key", return_value="synthetic-test-credential"), \
                    patch.object(batches.provider, "request_review", return_value=raw):
                if accepted:
                    self.assertEqual(batches.send_once(request, batches._sha(url.encode())), [])
                else:
                    with self.assertRaises(ValueError):
                        batches.send_once(request, batches._sha(url.encode()))

    def test_cross_progress_from_actual_receipts(self):
        from reviewlab import demo, flow, render
        self.head = self.commit_smaller()
        def assess():
            snap = dict(demo.sample(), base=self.base, head=self.head)
            plan = self.plan()
            def stop(_):
                raise TimeoutError()
            session = batches.Session(self.settings, self.cache, plan["digest"], stop)
            return render.markdown(flow.assess(self.repo, snap, self.cfg, batch=session))
        self.assertIn("跨文件节选 0/", assess())
        self.base = self.head
        (self.repo / "one").write_text("only")
        self.head = self.commit()
        self.assertNotIn("跨文件", assess())

    def test_provider_rejects_injected_sender_even_in_shared_executor(self):
        provider = self.plan(source="provider")
        with self.assertRaises(ValueError):
            batches._execute(provider, self.cache, provider["digest"], lambda _: [])

    def test_trim_optional_context_for_pure_add_and_delete(self):
        unchanged = "序"*8000 + "\n"
        added = "字"*12000
        for text in (unchanged, unchanged + added + "\n"):
            (self.repo / "ctx.txt").write_text(text, encoding="utf8")
            self.base, self.head = self.head, self.commit()
        for side in ("+", "-"):
            if side == "-":
                (self.repo / "ctx.txt").write_text(unchanged, encoding="utf8")
                self.base, self.head = self.head, self.commit()
            with self.subTest(side=side):
                plan = self.plan()
                self.assertTrue(plan["covered"])
                self.assertEqual(plan["files"][0]["context_chars_omitted"], 8000)
                self.assertIn("8000", batches.markdown(plan))
                rebuilt = ""
                for b in plan["batches"]:
                    self.assertTrue(0 < b["bytes"] <= 32768)
                    self.assertTrue(0 < b["lines"] <= 400)
                    self.assertTrue(0 < len(b["paths"]) <= 12)
                    entry, = json.loads(b["request"]["messages"][1]["content"])
                    for mark, number, offset, chunk, *_ in entry["patch"]:
                        if mark == " ":
                            continue
                        self.assertEqual((mark, number, offset), (side, 2, len(rebuilt)))
                        rebuilt += chunk
                self.assertEqual(rebuilt, added)

    def test_history_modes_and_refresh(self):
        from reviewlab import demo, flow, render
        from unittest.mock import patch
        self.head = self.commit_smaller()
        snapshot = dict(demo.sample(), base=self.base, head=self.head, approvals=["peer"])
        snapshot["checks"]["ai-review"] = "unknown"
        history = self.root / "journal.sqlite"
        plan = self.plan()
        provider = batches.ProviderSession(self.settings, self.cache, self.plan(source="provider")["digest"])
        def run(**opts):
            return flow.assess(self.repo, snapshot, self.cfg, history=history, **opts)
        def issue(body, *_):
            f = json.loads(body["messages"][1]["content"])[0]
            if not f["added_lines"]:
                return []
            return [dict(path=f["path"], side="RIGHT", line=f["added_lines"][0], issue="example",
                         test="verify", evidence="failure", source="fixture")]
        simulated = run(batch=batches.Session(self.settings, self.cache, plan["digest"], issue))
        self.assertTrue(simulated["findings"])
        self.assertFalse(run()["findings"])
        with patch.object(batches, "send_once", return_value=[]):
            self.assertTrue(run(batch=provider)["ready"])
        replay = run(history_mode="simulation")
        self.assertTrue(replay["findings"])
        self.assertIn("模拟", render.markdown(replay))
        with self.assertRaises(ValueError):
            render.public_summary(dict(replay, source="github"))
        cache = self.root / "second"
        cache.mkdir(mode=0o700)
        fresh = batches.ProviderSession(self.settings, cache, provider.approved)
        with patch.object(batches, "send_once", side_effect=issue):
            actual = run(batch=fresh)
        self.assertTrue(actual["findings"])
        self.assertNotEqual(actual["disposition_binding"], simulated["disposition_binding"])
        def timeout(body):
            raise TimeoutError()
        run(batch=batches.Session(self.settings, cache, plan["digest"], timeout))
        self.assertIn("incomplete_review", run(history_mode="simulation")["blockers"])
        current = run()
        self.assertFalse(current["incomplete_review"])
        self.assertEqual(current["findings"], actual["findings"])

    def test_sensitive_context_rejected_before_budget_trim(self):
        first = "序"*8000 + " " + "pass" + "word = 'invalid-example'\n"
        file = self.repo / "context.txt"
        file.write_text(first, encoding="utf8")
        self.base = self.commit()
        file.write_text(first + "字"*12000 + "\n", encoding="utf8")
        self.head = self.commit()
        plan = self.plan()
        self.assertFalse(plan["covered"])
        self.assertEqual(plan["gaps"][0]["reason"], "unsafe_content")
        self.assertNotIn("invalid-example", json.dumps(plan))
