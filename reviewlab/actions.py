"""GitHub Actions evidence. Verify trusted pins, run metadata and the checkout receipt."""
import json
import re

from .gate import require, _valid_path
from .model import unique

APP_ID = 15368
VERIFIER = {"tools/isolated.py", "tools/self_verify.py", "reviewlab/__init__.py", "reviewlab/gitdiff.py",
            "reviewlab/model.py", "reviewlab/safety.py", "reviewlab/team_model.py"}
_RECEIPT = re.compile(r"^[0-9T:.-]+Z (\{.*\"tested\":.*\})\s*$")


def validate(config, checks):
    require(isinstance(config, dict) and set(config) == {"repository", "workflow_id", "path", "pins", "events"}
            and isinstance(config["repository"], str) and type(config["workflow_id"]) is int
            and config["workflow_id"] > 0 and _valid_path(config["path"])
            and config["path"].startswith(".github/workflows/")
            and isinstance(config["pins"], dict) and {config["path"], *VERIFIER} <= config["pins"].keys()
            and all(_valid_path(p) and isinstance(sha, str) and re.fullmatch("[0-9a-f]{40}", sha)
                    for p, sha in config["pins"].items())
            and isinstance(config["events"], dict) and config["events"]
            and all(checks.get(name) == APP_ID and event in ("push", "pull_request")
                    for name, event in config["events"].items()), "Actions 必须绑定可信工作流、对象与事件")


def verify(client, snapshot, config, check, test_merge, cache):
    """Only called for an unambiguous Check Run. No URLs from response data are followed."""
    def get(path):
        if path not in cache:
            cache[path] = client.get(path)[0]
        return cache[path]

    repo = snapshot["repository"]
    event = config["events"].get(check["name"])
    base, head = snapshot["base"], snapshot["head"]
    job = check["id"]
    link = re.fullmatch(rf"https://github\.com/{re.escape(repo)}/actions/runs/([1-9][0-9]*)/job/{job}",
                        check["details_url"])
    require(link and event and repo == config["repository"] and snapshot.get("fork") is False,
            "工作流来源不明")
    run_id = int(link[1])
    run = get(f"/actions/runs/{run_id}")
    require(run["id"] == run_id and run["workflow_id"] == config["workflow_id"]
            and run["path"] == config["path"] and run["event"] == event
            and run["repository"]["full_name"] == run["head_repository"]["full_name"] == repo
            and run["head_sha"] == check["head_sha"] == head
            and run["check_suite_id"] == check["check_suite"]["id"]
            and run["head_branch"] == snapshot["head_ref"]
            and run["status"] == "completed" and run["run_attempt"] == 1,
            "检查工作流、提交或执行轮次不符")
    task = get(f"/actions/jobs/{job}")
    require(task["id"] == job and task["run_id"] == run_id and task["run_attempt"] == 1
            and task["head_branch"] == run["head_branch"] and task["head_sha"] == head
            and task["name"] == check["name"] and task["status"] == check["status"] == "completed"
            and task["conclusion"] == check["conclusion"]
            and task["check_run_url"] == f"https://api.github.com/repos/{repo}/check-runs/{job}",
            "检查与独立任务记录不一致")
    require(run["conclusion"] == "success" or check["conclusion"] != "success",
            "父运行未成功，不能使用通过结论")
    tested = head
    receipt = {"event": event, "head": head}
    if event == "pull_request":
        require(isinstance(test_merge, str) and re.fullmatch("[0-9a-f]{40}", test_merge)
                and any(pr["number"] == snapshot["number"] and pr["base"]["sha"] == base
                        and pr["head"]["sha"] == head for pr in run["pull_requests"]), "PR 版本不符")
        tested = test_merge
        commit = get(f"/commits/{tested}")
        require(commit["sha"] == tested and [p["sha"] for p in commit["parents"]] == [base, head],
                "临时合并对象不符")
        comparison = get(f"/compare/{base}...{head}?per_page=1")
        receipt.update(base=base, merge_base=comparison["merge_base_commit"]["sha"])
    receipt["tested"] = tested
    tree = get(f"/git/trees/{tested}?recursive=1")
    files = {item["path"]: item["sha"] for item in tree["tree"]
             if item["type"] == "blob" and item["mode"] == "100644"}
    require(tree["truncated"] is False and all(files.get(p) == pin for p, pin in config["pins"].items()),
            "未验证实际工作流及受信文件")
    evidence = [json.loads(m[1], object_pairs_hook=unique) for line in client.job_log(job).splitlines()
                if (m := _RECEIPT.fullmatch(line))]
    require(evidence == [receipt], "缺少唯一且匹配的检出日志")
    return dict(receipt, job_id=job, run_id=run_id, attempt=task["run_attempt"],
                run_conclusion=run["conclusion"], url=check["details_url"], workflow_id=run["workflow_id"])
