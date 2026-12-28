import contextlib
from io import StringIO
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from lab import main, replay
from reviewlab.claude import ask
from reviewlab.evaluation import evaluate, reproduce
from reviewlab.gitdiff import inspect
from reviewlab.policy import DATA, Change, assess, load, read_policy, valid_policy

ROOT = Path(__file__).resolve().parents[1]


def cli(*args):
    out, err = StringIO(), StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = main(args)
    return code, out.getvalue(), err.getvalue()


def output(*args):
    code, out, err = cli(*args, "--json")
    if code:
        raise AssertionError(err)
    return json.loads(out)


class RulesTest(unittest.TestCase):
    def test_replay_sources_match_policy(self):
        rows = replay()
        self.assertEqual([row["number"] for row in rows], [1663, 1703])
        self.assertEqual([len(row["paths"]) for row in rows], [6, 1])
        self.assertEqual([row["claude_approved"] for row in rows], [True, False])
        for r in rows:
            self.assertEqual(r["simulation"]["suggested_people"], r["seats"])
            self.assertEqual(r["seats"], 1 + r["extra"])
            self.assertIn(str(r["run"]), r["run_url"])

    def test_thresholds(self):
        for arg, value, expected in [("--files", "50", 1), ("--files", "51", 2),
                                     ("--lines", "4000", 1), ("--lines", "4001", 2)]:
            self.assertEqual(output("simulate", arg, value)["suggested_people"], expected)

    def test_protection(self):
        for path in (".github/workflows/release.yml", "nested/.claude/config", "src/AGENTS.md",
                     "src/Dockerfile.local", "scripts/release", "data/policy.json", "CODEOWNERS"):
            r = output("simulate", "--path", path)
            self.assertEqual(r["suggested_people"], 2)
            self.assertEqual(r["protected"], [path])

    def test_bad_inputs_fail_closed(self):
        for flag, value in (("--files", "0"), ("--files", "-1"), ("--lines", "-1"),
                            ("--path", "/outside"), ("--path", "../unsafe")):
            self.assertEqual(cli("simulate", flag, value)[0], 2)

    def test_missing_evidence(self):
        for k in ("author", "ci", "review"):
            invalid = ["bot", "external"] if k == "author" else ["fail"]
            for v in invalid + ["unknown"]:
                r = output("simulate", "--" + k, v)
                self.assertEqual(r["status"], "manual_review")
                self.assertTrue(r["observe_only"])

    def test_empty_change(self):
        self.assertEqual(assess(Change((), 0, "writer", "pass", "pass"),
                                read_policy())["suggested_people"], 2)

    def test_custom_proof(self):
        args = ("simulate", "--calibrated", "--path", "src/project/save.py")
        self.assertEqual(output(*args)["missing_proof"], ["target_verified"])
        self.assertEqual(output(*args, "--proof", "target_verified")["suggested_people"], 1)

    def test_bad_config(self):
        cfg = read_policy()
        for bad in ({"unknown": 1}, {"max_files": True}, {"protected_names": []},
                    {"protected_globs": "wrong"}, {"proof_required": {"x": 2}}):
            with self.assertRaises(ValueError):
                valid_policy({**cfg, **bad})
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "bad.json"
            path.write_text('{"max_lines":100,"max_lines":200}', encoding="utf8")
            with self.assertRaises(ValueError):
                load(path)
            self.assertEqual(cli("simulate", "--policy", str(path))[0], 2)


class OutcomesTest(unittest.TestCase):
    def test_counterexample(self):
        r = reproduce()
        self.assertTrue(r["weak_check"])
        self.assertFalse(r["target_verified"])
        self.assertEqual(r["actual"], {"A": 10, "B": 12})

    def test_eval(self):
        report = evaluate()
        self.assertEqual(report["n"], 6)
        self.assertEqual(len(report["before"]["misses"]), 3)
        self.assertEqual([o["id"] for o in report["after"]["misses"]], ["unit-error"])
        self.assertEqual(report["after"]["false_alarms"], [])
        self.assertFalse(report["passes_baseline"])
        self.assertEqual(cli("evaluate", "--require-baseline")[0], 1)
        self.assertEqual(output("demo")["evaluation"], report)

    def test_false_alarms_and_clean_baseline(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "cases.json"
            samples = load(DATA / "evaluation.json")
            samples = [samples[0], {**samples[1], "needs_attention": False}]
            path.write_text(json.dumps(samples), encoding="utf-8")
            r = evaluate(path)
            self.assertTrue(r["passes_baseline"])
            self.assertEqual(len(r["after"]["false_alarms"]), 1)
            self.assertEqual(cli("evaluate", "--dataset", str(path), "--require-baseline")[0], 0)
            path.write_text(json.dumps([samples[0]]), encoding="utf-8")
            self.assertEqual(cli("evaluate", "--dataset", str(path))[0], 2)

    def test_custom_calibration(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "extra.json"
            path.write_text(json.dumps({"proof_required": {"src/project/*": "units"}}), encoding="utf8")
            result = output("evaluate", "--calibration", str(path))
            self.assertEqual(len(result["after"]["misses"]), 0)
            self.assertEqual(len(result["after"]["false_alarms"]), 1)
            self.assertEqual(len(result["before"]["misses"]), 3)

    def test_observe_template_inactive(self):
        self.assertFalse((ROOT / ".claude/approvals.yml").exists())
        text = (ROOT / "examples/approvals.observe.yml").read_text(encoding="utf8")
        self.assertIn("mode: observe", text)

    @patch("reviewlab.claude.subprocess.run")
    def test_no_execution_by_default(self, run):
        self.assertEqual(cli("demo")[0], 0)
        self.assertEqual(cli("claude")[0], 2)
        run.assert_not_called()

    @patch.dict(os.environ, {"ANTHROPIC_API_KEY": "mock"})
    @patch("reviewlab.claude.shutil.which", return_value="claude")
    @patch("reviewlab.claude.subprocess.run")
    def test_controlled_cli(self, run, _):
        run.return_value = subprocess.CompletedProcess([], 0, "建议\x1b", "")
        self.assertEqual(ask(True), "建议 ")
        params = run.call_args.args[0]
        self.assertEqual(params[params.index("--tools")+1], "")
        for flag in ("--bare", "--disable-slash-commands", "--strict-mcp-config", "--max-budget-usd"):
            self.assertIn(flag, params)
        self.assertIn("store.active_id", run.call_args.kwargs["input"])
        with patch("reviewlab.claude.EXAMPLE", ROOT / "lab.py"), self.assertRaises(ValueError):
            ask(True)
        self.assertEqual(run.call_count, 1)
        run.return_value = subprocess.CompletedProcess([], 1, "ignored", "")
        with self.assertRaises(ValueError):
            ask(True)


@unittest.skipUnless(shutil.which("git"), "Git 未安装")
class GitTest(unittest.TestCase):
    def git(self, *args, data=None):
        env = {k:v for k,v in os.environ.items() if not k.startswith("GIT_")}
        env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
        return subprocess.check_output(["git", "-C", str(self.root), *args],
                                       input=data, env=env).decode().strip()

    def snapshot(self, parent=None):
        # 在临时仓库生成悬空测试对象，无用户分支或历史变更。
        self.git("add", "-A")
        tree = self.git("write-tree")
        data = f"tree {tree}\n"
        if parent:
            data += f"parent {parent}\n"
        actor = "Demo <example@example.invalid> 1700000000 +0000"
        data += f"author {actor}\ncommitter {actor}\n\nfixture\n"
        return self.git("hash-object", "-t", "commit", "-w", "--stdin", data=data.encode())

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.git("init", "-q")
        (self.root / "data.txt").write_text("start\n", encoding="utf8")
        self.base = self.snapshot()

    def test_git_counts_and_unknown_default(self):
        (self.root / "包含 空格.txt").write_text("one\ntwo\n", encoding="utf8")
        head = self.snapshot(self.base)
        args = ("check", "--repo", str(self.root), "--base", self.base, "--head", head)
        self.assertEqual(output(*args)["suggested_people"], 2)
        result = output(*args, "--author", "writer", "--review", "pass", "--ci", "pass")
        self.assertEqual(result["suggested_people"], 1)
        self.assertEqual(result["lines"], 2)
        self.assertEqual(result["paths"], ["包含 空格.txt"])
        self.assertEqual(result["head"], head)

    def test_binary_and_protected_move(self):
        (self.root / "CODEOWNERS").write_text("# rules\n", encoding="utf8")
        before = self.snapshot(self.base)
        (self.root / "CODEOWNERS").rename(self.root / "guide.txt")
        (self.root / "image.dat").write_bytes(b"a\x00b")
        head = self.snapshot(before)
        result = output("check", "--repo", str(self.root), "--base", before, "--head", head,
                        "--author", "writer", "--review", "pass", "--ci", "pass")
        self.assertIn("CODEOWNERS", result["protected"])
        self.assertEqual(result["files"], 3)
        self.assertTrue(result["warnings"])
        self.assertEqual(result["suggested_people"], 2)

    def test_bad_ref(self):
        with self.assertRaises(ValueError):
            inspect(self.root, "--help", self.base)
