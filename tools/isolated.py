"""Load only verifier blobs from the tested commit, outside the candidate import tree."""
import os
from pathlib import Path
import re
import runpy
import subprocess
import sys
import tempfile

FILES = ("tools/self_verify.py", "reviewlab/__init__.py", "reviewlab/gitdiff.py",
         "reviewlab/model.py", "reviewlab/safety.py", "reviewlab/team_model.py")


def main():
    sha = os.environ.get("GITHUB_SHA", "")
    if not sys.flags.isolated or not sys.flags.no_site or not re.fullmatch("[0-9a-f]{40}", sha):
        sys.exit("Expected isolated verifier and a fixed commit")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        if root.is_relative_to(Path.cwd().resolve()):
            sys.exit("Verifier directory must be outside the checkout")
        for name in FILES:
            target = root / name
            target.parent.mkdir(exist_ok=True)
            with target.open("xb") as stream:
                subprocess.run(["git", "--no-replace-objects", "cat-file", "blob", sha + ":" + name],
                               stdout=stream, check=True, timeout=15)
        (root / "tools/__init__.py").touch()
        sys.path.insert(0, str(root))
        runpy.run_module("tools.self_verify", run_name="__main__")


if __name__ == "__main__":
    main()
