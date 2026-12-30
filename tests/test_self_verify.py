"""Only invalid generated samples. Never contact a live provider."""
import hashlib
from pathlib import Path
import unittest


class SelfVerifyTests(unittest.TestCase):
    def test_workflow(self):
        workflow = Path(__file__).resolve().parents[1] / ".github/workflows/self-verify.yml"
        text = workflow.read_text(encoding="utf-8")
        for item in ("pull_request:", "push:", "verify/**", "feat/portable-review-workflow",
                     "contents: read", "github.event.pull_request.base.sha",
                     "github.event.pull_request.head.sha", "tools/isolated.py"):
            self.assertIn(item, text)
        self.assertEqual(text.count("persist-credentials: false"), 2)
        self.assertEqual(text.count('python3 -I -S "$verifier" --revision'), 2)
        self.assertEqual(text.count('python3 -I -S "$verifier"\n'), 1)
        self.assertNotIn("python3 -m tools.self_verify", text)
        self.assertEqual(text.count('test "$(git rev-parse HEAD)" = "$GITHUB_SHA"'), 2)
        self.assertEqual(text.count("ref: ${{ github.sha }}"), 2)
        self.assertEqual(text.count("actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1"), 2)
        for item in ("pull_request_target", "secrets.", ": write", "PR_LAB_", "self-hosted"):
            self.assertNotIn(item, text)

    def test_scan_code_and_dependencies(self):
        from tools.self_verify import scan
        for code in ("import external_package", "from external_package import xyz", "import os as s\ns.system(x)",
                     "eval(x)", "from subprocess import run as go\ngo(args, shell=True)",
                     "import subprocess\nsubprocess.run(args, shell=flag)", "bad syntax here"):
            with self.subTest(code=code):
                self.assertTrue(scan("tests/file.py", code.encode()))
        self.assertFalse(scan("app.py", b"from pathlib import Path\nimport json"))
        for name in ("requirements-dev.txt", "pyproject.toml", ".env.local", "key.pem"):
            self.assertTrue(scan(name, b"x"))
        for data in (b"binary\x00", bytes([255])):
            self.assertTrue(scan("file", data))

    def test_realistic_patterns_do_not_leak(self):
        from tools.self_verify import scan
        for value in ("ghp" + "_" + "a" * 36, "sk" + "-" + "Z" * 32, "AKIA" + "Q" * 16,
                      " ".join(("Bearer", "A" * 29)), "-----BEGIN " + "PRIVATE KEY-----",
                      "client_secret" + " = " + "not-valid-001", "https://example.invalid/?token=" + "NoRealKey",
                      "https://user" + ":invalid@example.invalid", "password" + " = 'unit-invalid'"):
            for name in ("tests/fixture.txt", "docs/example.md"):
                result = scan(name, value.encode())
                self.assertTrue(result)
                self.assertNotIn(value, str(result))

    def test_safe_source_examples(self):
        from tools.self_verify import scan
        for line in ("def test_unusually_long_function_name_that_is_only_a_test_identifier(): pass",
                     "https://example.invalid/docs/with-a-long-path/to-a-normal-document",
                     hashlib.sha256(b"example").hexdigest(), "GH_TOKEN: ${{ github.token }}",
                     'TOKEN = "synthetic-test-credential"', 'token' + ' = os.getenv("GH_TOKEN")'):
            self.assertFalse(scan("docs/example.md", line.encode()))

    def test_local_and_outbound_are_separate(self):
        from unittest.mock import patch
        from reviewlab import inspection, team_model
        diff = {"merge_base": "a"*40, "head": "b"*40}
        safe = ("def test_a_very_long_identifier_that_does_not_contain_a_password(): pass",
                hashlib.sha256(b"test").hexdigest(), "GH_TOKEN: ${{ github.token }}",
                "https://example.invalid/docs/with-a-long-path/to-a-normal-document",
                'TOKEN = "synthetic-test-credential"')
        bad = ("sk" + "-" + "A"*40, "password" + " = 'synthetic-value'",
               "token" + " = " + hashlib.sha256(b"not a real key").hexdigest(),
               "https://example.invalid/a?api_key=" + "test-invalid")
        for body in safe + bad:
            data = ("@@ -0,0 +1 @@\n+" + body + "\n").encode()
            with patch.object(inspection.gitdiff, "read_git", return_value=data):
                count, signals = inspection._scan_file(".", diff, "tests/file.txt", {})
                self.assertEqual(count, 1)
                self.assertEqual("security_alert" in signals, body in bad)
                if body in bad:
                    with self.assertRaises(ValueError):
                        team_model.patch_for(".", diff, "docs/change.md")
                else:
                    self.assertEqual(team_model.patch_for(".", diff, "docs/change.md")["added_lines"], [1])
        with self.assertRaises(ValueError):
            team_model.patch_for(".", diff, ".env.local")

    def test_extra_outbound_checks_cover_removed_and_context_lines(self):
        from reviewlab import safety
        opaque = ("aA1+" * 14)
        self.assertFalse(safety.sensitive(opaque))
        for prefix in ("-", "+", " "):
            self.assertTrue(safety.unsafe_outbound(prefix + opaque))
        self.assertTrue(safety.unsafe_outbound("https://example.invalid/" + opaque))
        self.assertTrue(safety.unsafe_outbound('TOKEN' + ' = "synthetic-fallback ' + opaque + '"'))
        self.assertTrue(safety.unsafe_outbound('TOKEN' + ' = "synthetic-fallback" ' + opaque))


class SourceBoundaryTests(unittest.TestCase):
    def check_text(self, line, *, local, outbound):
        from unittest.mock import patch
        from reviewlab import inspection, team_model
        from tools.self_verify import scan
        diff = {"merge_base": "a"*40, "head": "b"*40}
        for path in ("tests/token_case.py", "docs/sample.md"):
            with self.subTest(path=path, step="index"):
                self.assertEqual("credential_pattern" in scan(path, line.encode()), local)
            for side, fmt in (("+", "@@ -0,0 +1 @@\n+{}\n"),
                              ("-", "@@ -1 +0,0 @@\n-{}\n"),
                              (" ", "@@ -1 +1,2 @@\n {}\n+change\n")):
                data = fmt.format(line).encode()
                with self.subTest(path=path, side=side), patch.object(
                        inspection.gitdiff, "read_git", return_value=data):
                    _, signals = inspection._scan_file(".", diff, path, {})
                    self.assertEqual("security_alert" in signals, local and side == "+")
                    if outbound:
                        with self.assertRaises(ValueError):
                            team_model.patch_for(".", diff, path)
                    else:
                        self.assertEqual(team_model.patch_for(".", diff, path)["patch"], data.decode())

    def test_only_complete_env_lookups(self):
        field = "password" + " = "
        dummy = repr("invalid" + "-unit-value")
        for getter in ("os.getenv", "os.environ.get"):
            call = getter + "('APP_PASS')"
            self.check_text(field + call, local=False, outbound=False)
            for rhs in (getter + "('APP_PASS', " + dummy + ")", call + " or " + dummy,
                        call + " + " + dummy, call[:-1] + ",", getter + "('X', default=" + dummy + ")"):
                with self.subTest(rhs=rhs):
                    self.check_text(field + rhs, local=True, outbound=True)

    def test_only_variable_bearer_assembly(self):
        for quote in ("'", '"'):
            prefix = quote + "Bearer" + " " + quote + " + "
            key = "Authorization" + ": "
            self.check_text(key + prefix + "self.token", local=False, outbound=False)
            dummy = repr("invalid" + "-unit-value")
            for suffix in (dummy, "key + " + dummy, "(key or " + dummy + ")", "key or " + dummy):
                for label in (key, "headers = "):
                    with self.subTest(quote=quote, suffix=suffix, label=label):
                        self.check_text(label + prefix + suffix, local=True, outbound=True)

    def test_quoted_actions_and_mixed_content(self):
        for quote in ("", "'", '"'):
            label = "GH_TOKEN" + ": "
            expr = quote + "$" + "{{ github.token }}" + quote
            self.check_text(label + expr, local=False, outbound=False)
            self.check_text(label + expr + " password" + "=invalid-sample", local=True, outbound=True)
            self.check_text(label + expr + " + 'invalid-extra'", local=True, outbound=True)
        digest = hashlib.sha256(b"not a key").hexdigest()
        self.check_text(digest, local=False, outbound=False)
        self.check_text("secret" + " = " + digest, local=True, outbound=True)

    def test_url_scope(self):
        url = "https://example.invalid/docs/some-directory/path/to/a-normal-document/with-many-parts"
        opaque = "Z3+/" * 16
        self.check_text(url, local=False, outbound=False)
        for value in (url + " " + opaque, opaque + " " + url, url + "') " + opaque,
                      url + "," + opaque, url + ";" + opaque):
            self.check_text(value, local=False, outbound=True)


class IndexTests(unittest.TestCase):
    def run_scan(self, entries, *blobs, prefix=b""):
        from unittest.mock import patch
        from tools import self_verify
        data = iter(blobs)

        def read(repo, *args):
            if args == ("rev-parse", "--show-prefix"):
                return prefix
            if args == ("ls-files", "--stage", "-z"):
                return entries
            return next(data)

        with patch.object(self_verify.gitdiff, "read_git", side_effect=read), patch("builtins.print"):
            return self_verify.main()

    def test_incomplete_index_or_data(self):
        row = b"100644 " + b"a"*40 + b" 0\tfile.md\0"
        for entries, blobs in ((b"", []), (row[:-1], []), (row, [b"2", b"x"]),
                               (row, [b"2097153"]), (row*9, [b"2097152", b" " * 2097152]*8 + [b"2097152"])):
            with self.subTest(entries=len(entries), blobs=len(blobs)), self.assertRaises(ValueError):
                self.run_scan(entries, *blobs)

    def test_illegal_modes_and_conflicts(self):
        row = b"100644 " + b"a"*40 + b" 0\tfile.md\0"
        for entry in (row.replace(b"100644", b"120000"), row.replace(b"100644", b"100755"),
                      row.replace(b"100644", b"160000"), row.replace(b" 0\t", b" 2\t")):
            self.assertEqual(self.run_scan(entry), 1)

    def test_subdirectory_never_silently_scans_subset(self):
        row = b"100644 " + b"a"*40 + b" 0\tfile.md\0"
        self.assertEqual(self.run_scan(row, b"1", b"x"), 0)
        with self.assertRaises(ValueError):
            self.run_scan(row, b"1", b"x", prefix=b"tests/\n")


class RevisionTests(unittest.TestCase):
    def test_verify_push_and_pr_event(self):
        from unittest.mock import patch
        from tools import self_verify
        base, head, merge, ancestor = (c * 40 for c in "abcd")
        push = dict(GITHUB_EVENT_NAME="push", GITHUB_SHA=head, PUSH_HEAD=head)
        pull = dict(GITHUB_EVENT_NAME="pull_request", GITHUB_SHA=merge, PR_BASE=base, PR_HEAD=head)

        def verify(event, checkout, parents=(base, head), roots=(ancestor,)):
            answers = [checkout.encode(), " ".join(parents).encode(), "\n".join(roots).encode()]
            with patch.object(self_verify.gitdiff, "read_git", side_effect=answers):
                return self_verify.verify_revision(event)

        self.assertEqual(verify(push, head), {"event": "push", "tested": head, "head": head})
        self.assertEqual(verify(pull, merge), {"event": "pull_request", "tested": merge,
                                               "base": base, "head": head, "merge_base": ancestor})
        for event, checkout in ((push, base), (dict(push, PUSH_HEAD=base), head),
                                (dict(push, GITHUB_EVENT_NAME="other"), head), (pull, head),
                                (dict(pull, PR_BASE=head), merge), (dict(pull, PR_HEAD=base), merge)):
            with self.subTest(event=event), self.assertRaises(ValueError):
                verify(event, checkout)
        for parents, roots in (((head, base), (ancestor,)), ((base, head), (ancestor, head)),
                               ((base, head), ()), ((base,), (ancestor,))):
            with self.assertRaises(ValueError):
                verify(pull, merge, parents, roots)

    def test_candidate_packages_do_not_load_in_verifier(self):
        import os
        import json
        import sys
        import subprocess
        import tempfile
        root = Path(__file__).resolve().parents[1]
        policy = json.loads((root / "examples/github/self-gate.json").read_text())
        paths = policy["github_actions"]["pins"]
        self.assertIn("tools/isolated.py", paths)
        with tempfile.TemporaryDirectory() as tmp:
            def git(*args):
                return subprocess.check_output(["git", "-c", "core.hooksPath=/dev/null",
                     "-c", "user.name=Example", "-c", "user.email=example@example.invalid",
                     "-c", "commit.gpgSign=false", *args], cwd=tmp).decode().strip()
            git("init", "-q", "--template=", "-b", "main")
            for name, sha in paths.items():
                path = Path(tmp) / name
                path.parent.mkdir(exist_ok=True, parents=True)
                path.write_bytes((root / name).read_bytes())
                self.assertEqual(git("hash-object", name), sha)
            for path in ("tools/__init__.py", "json/__init__.py", "reviewlab/safety/__init__.py"):
                f = Path(tmp) / path
                f.parent.mkdir(exist_ok=True, parents=True)
                f.write_text("raise RuntimeError('shadow module loaded')")
            git("add", ".")
            git("commit", "-qm", "fixture")
            head = git("rev-parse", "HEAD")
            env = dict(os.environ, GITHUB_EVENT_NAME="push", PUSH_HEAD=head, GITHUB_SHA=head, PYTHONPATH=tmp)
            def invoke(*args):
                output = subprocess.check_output([sys.executable, "-I", "-S", "tools/isolated.py", *args],
                                                 cwd=tmp, env=env)
                return json.loads(output)
            self.assertEqual(invoke("--revision")["tested"], head)
            self.assertEqual(invoke(), {"entries": len(paths) + 3, "issues": {}})
