"""只读采集 GitHub.com 的 PR、Check Runs 和审查记录，策略由调用者提供。"""
from collections.abc import Iterator
import json
import os
import re
from urllib.error import HTTPError
from urllib.request import Request, build_opener

from .model import NoRedirect, unique
from . import actions, gate, gitdiff

_MAX_BYTES = 8 * 1024 * 1024
_PAGE_SIZE = 100
_MAX_PAGES = 10
_LOGIN = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_-]{0,99}")
_REPO = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_-]{0,99}/(?!\.{1,2}$)[A-Za-z0-9_.-]{1,100}")


class GitHubError(ValueError):
    """无法得到可供评估的完整快照。消息不含上游响应、令牌或请求头。"""


def _require(condition, message="GitHub 数据不完整或格式异常，已停止采集。"):
    if not condition:
        raise GitHubError(message)


def _positive(value):
    return type(value) is int and value > 0


def _sha(value):
    _require(isinstance(value, str) and re.fullmatch(r"[0-9a-f]{40}", value))
    return value


class _Client:
    def __init__(self, repository):
        self.root = "https://api.github.com/repos/" + repository
        self.token = os.getenv("GH_TOKEN") or os.getenv("GITHUB_TOKEN")
        _require(not self.token or re.fullmatch(r"[!-~]+", self.token), "请检查 GitHub 令牌格式。")
        self.authenticated = bool(self.token)
        self.opener = build_opener(NoRedirect())
        self.requests = 0

    def get(self, path, *, author_permission=False):
        self.requests += 1
        _require(self.requests <= 60, "单次快照请求数超过上限，请转人工核对。")
        req = Request(self.root + path, method="GET", headers={
            "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2026-03-10",
            "User-Agent": "pr-review-lab",
        })
        if self.token:
            req.add_unredirected_header("Authorization", "Bearer " + self.token)
        try:
            with self.opener.open(req, timeout=15) as response:
                if response.status != 200:
                    raise ValueError()
                raw = response.read(_MAX_BYTES + 1)
                link = response.headers.get("Link", "")
        except HTTPError as error:
            error.close()
            if author_permission and error.code in (403, 404):
                return None, False
            raise GitHubError(f"GitHub HTTP {int(error.code)}，请检查访问权限、资源和限额。") from None
        except Exception:
            # 上游异常有时包含鉴权头、跳转目标或请求详情。
            raise GitHubError("GitHub 请求失败，已停止采集，未自动重试。") from None
        _require(len(raw) <= _MAX_BYTES, "GitHub 单页响应过大，未使用截断数据。")
        payload = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
        # 只读分页标记，绝不向响应给出的 URL 发请求。
        return payload, bool(re.search(r'\brel\s*=\s*"?next\b', link, re.I))

    def items(self, path, *, checks=False) -> Iterator[dict]:
        seen = set()
        total = None
        for page in range(1, _MAX_PAGES + 1):
            query = f"?per_page={_PAGE_SIZE}&page={page}" + ("&filter=all" if checks else "")
            rows, more = self.get(path + query)
            if checks:
                count = rows["total_count"]
                _require(type(count) is int and 0 <= count <= _PAGE_SIZE * _MAX_PAGES
                         and total in (None, count), "检查数量超限或采集期间有变化。")
                total = count
                rows = rows["check_runs"]
            _require(isinstance(rows, list) and len(rows) <= _PAGE_SIZE and (rows or not more))
            for row in rows:
                _require(_positive(row["id"]) and row["id"] not in seen,
                         "分页记录缺少 ID 或重复，已停止采集。")
                seen.add(row["id"])
                yield row
            if checks:
                _require(len(seen) <= total and not (more and len(seen) == total))
                if len(seen) == total:
                    return
                _require(rows and (more or len(rows) == _PAGE_SIZE), "GitHub 检查分页不完整。")
            elif not more and len(rows) < _PAGE_SIZE:
                return
        raise GitHubError("GitHub 分页超限，未使用不完整的审查或检查记录。")

    def can_write(self, identity, *, author=False):
        _, login, human = identity
        if not human or not self.authenticated:
            # GitHub 不接受匿名的权限查询。未知权限不提升作者或审查人资格。
            return False
        data, _ = self.get(f"/collaborators/{login}/permission", author_permission=author)
        if data is None and author:
            return False
        _require(_identity(data["user"]) == identity, "GitHub 权限与账号身份不匹配。")
        permission = data["permission"]
        _require(permission in ("admin", "write", "read", "none"))
        return permission in ("admin", "write")


def _identity(user):
    login = user["login"]
    _require(_positive(user["id"]) and isinstance(login, str)
             and user["type"] in ("User", "Bot", "Organization", "Mannequin")
             and _LOGIN.fullmatch(login.lower().removesuffix("[bot]")) and login.isascii())
    human = user["type"] == "User" and not login.lower().endswith("[bot]")
    return user["id"], login.lower(), human


def _pull(client, repository, number):
    data, _ = client.get(f"/pulls/{number}")
    base, head = data["base"], data["head"]
    canonical = base["repo"]["full_name"]
    _require(_positive(data["number"]) and data["number"] == number
             and _REPO.fullmatch(canonical) and canonical.lower() == repository.lower(),
             "GitHub 返回的仓库或 PR 编号不匹配。")
    _require(data["state"] in ("open", "closed") and type(data["draft"]) is bool
             and type(data["merged"]) is bool
             and (type(data["mergeable"]) is bool or data["mergeable"] is None)
             and (not data["merged"] or data["state"] == "closed"))
    author = _identity(data["user"])
    head_repo = (head.get("repo") or {}).get("full_name") or ""
    snapshot = {
        "source": "github", "head_ref": head["ref"], "repository": canonical, "number": number,
        "base": _sha(base["sha"]), "head": _sha(head["sha"]),
        "author": author[1], "author_human": author[2],
        "fork": head_repo.lower() != repository.lower(),
        "draft": data["draft"], "closed": data["state"] == "closed",
        "merged": data["merged"],
        # 未合并时 GitHub 也可能给出测试合并提交，不能将它当作实际结果。
        "merge_sha": _sha(data["merge_commit_sha"]) if data["merged"] else None,
    }
    snapshot["intent_id"] = gate.policy_id([base["ref"], head["ref"], data.get("title"), data.get("body")])
    snapshot["unresolved_threads"] = 0 if data.get("review_comments") == 0 else None
    revision = (author, base["ref"], head["ref"], head_repo, data.get("updated_at"), data.get("merge_commit_sha"))
    return snapshot, revision, data["mergeable"]


def _result(run, expected_app, head):
    app_id = (run.get("app") or {}).get("id")
    if not _positive(app_id) or app_id != expected_app or run.get("head_sha") != head:
        return "unknown"
    if run.get("status") in ("queued", "in_progress", "requested", "waiting", "pending"):
        return "pending"
    if run.get("status") != "completed":
        return "unknown"
    if run.get("conclusion") == "success":
        return "pass"
    if run.get("conclusion") in ("failure", "timed_out", "cancelled", "action_required", "startup_failure"):
        return "fail"
    return "unknown"


def _checks(client, snapshot, required, config, test_merge, active):
    head = snapshot["head"]
    evidence, cache, reasons = {}, {}, {}
    if config is not None:
        actions.validate(config, required)
    results = dict.fromkeys(required, "unknown")
    if not any(required.values()):
        return results, evidence, reasons
    # GitHub 对一个 ref 只返回最近 1000 个套件里的 runs，单看 run 总数无法发现截断。
    suites, _ = client.get(f"/commits/{head}/check-suites?per_page=1")
    count = suites["total_count"]
    _require(type(count) is int and 0 <= count <= 1000, "GitHub 检查套件数量异常或超限。")
    seen = set()
    for run in client.items(f"/commits/{head}/check-runs", checks=True):
        name = run["name"]
        _require(count > 0 and isinstance(name, str))
        if name in active:
            status = "unknown" if name in seen else _result(run, required[name], head)
            if name in seen:
                reasons[name] = "duplicate_check"
            evidence.pop(name, None)
            if required[name] == actions.APP_ID and status in ("pass", "fail"):
                if config and hasattr(client, "job_log"):
                    try:
                        evidence[name] = actions.verify(client, snapshot, config, run, test_merge, cache)
                    except GitHubError:
                        reasons[name] = "receipt_unavailable"
                        status = "unknown"
                    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
                        # A failed sibling can invalidate a green job. Keep independently proven failures.
                        reasons[name] = "invalid_receipt"
                        status = "unknown"
                elif status == "pass":
                    reasons[name] = "unverified_workflow"
                    status = "unknown"
            results[name] = status
            seen.add(name)
    if config:
        for name in active.intersection(config["events"]) - seen:
            reasons[name] = "missing_check"
        for event in set(config["events"].values()):
            names = [n for n, kind in config["events"].items() if kind == event and n in active]
            jobs = [evidence[n] for n in names if n in evidence]
            conflict = (len({j["run_id"] for j in jobs}) > 1
                        or len({j["job_id"] for j in jobs}) != len(jobs)
                        or any(j["event"] != event for j in jobs))
            for name in names:
                if conflict or (len(jobs) != len(names) and results[name] == "pass"):
                    results[name] = "unknown"
                    evidence.pop(name, None)
                    reasons[name] = "mixed_event_runs" if conflict else "incomplete_event"
    return results, evidence, reasons


def _reviews(client, number, head, author, allowed):
    # GitHub 按时间正序返回。按稳定账号 ID 合并，账号与登录名映射有变化则放弃快照。
    identities, logins, decisions = {author[0]: author}, {author[1]: author[0]}, {}
    review_ids, seen = {}, []
    for row in client.items(f"/pulls/{number}/reviews"):
        seen.append(row["id"])
        state = row["state"]
        if state in ("COMMENTED", "PENDING"):
            continue
        _require(state in ("APPROVED", "CHANGES_REQUESTED", "DISMISSED"), "发现未知审查状态。")
        identity = _identity(row["user"])
        uid, login, human = identity
        _require(identities.setdefault(uid, identity) == identity and logins.setdefault(login, uid) == uid,
                 "审查人账号在采集期间发生变化。")
        if not human or uid == author[0]:
            continue
        if state == "DISMISSED":
            decisions.pop(uid, None)
        elif state == "CHANGES_REQUESTED" or _sha(row["commit_id"]) == head:
            decisions[uid] = state
            review_ids[login] = row["id"]
        elif decisions.get(uid) == "APPROVED":
            decisions.pop(uid)
    approvals, rejected = [], []
    for uid, decision in decisions.items():
        login = identities[uid][1]
        if decision == "CHANGES_REQUESTED":
            # 批准名单限制谁可加票，不能借此隐藏其余真人尚未解除的异议。
            rejected.append(login)
        elif login in allowed or (not allowed and client.can_write(identities[uid])):
            approvals.append(login)
    return sorted(approvals), sorted(rejected), {u: review_ids[u] for u in approvals}, seen


def fetch_snapshot(repository: str, number: int, policy: dict, *, use_gh=False, repo=None) -> dict:
    """读取一致版本的观察快照。失败抛出 GitHubError，调用方不可沿用旧结果。"""
    _require(isinstance(repository, str) and _REPO.fullmatch(repository) and _positive(number),
             "请提供 owner/repo 格式的仓库名和正整数 PR 编号。")
    try:
        checks, reviewers = policy["checks"], policy["reviewers"]
        _require(isinstance(checks, dict) and isinstance(reviewers, list)
                 and all(isinstance(k, str) and k.strip() and (v is None or _positive(v))
                         for k, v in checks.items())
                 and all(isinstance(v, str) and _LOGIN.fullmatch(v) for v in reviewers),
                 "请检查受信任策略中的检查名称、GitHub App ID 与审查人。")
        allowed = {login.lower() for login in reviewers}
        if use_gh:
            from .gh_transport import CliClient
            client = CliClient(repository)
        else:
            client = _Client(repository)
        snapshot, revision, _ = _pull(client, repository, number)
        head, author = snapshot["head"], revision[0]
        trusted = client.can_write(author, author=True)
        approvals, changes, approval_ids, seen_ids = _reviews(client, number, head, author, allowed)
        if snapshot["merged"]:
            # A final (possibly squashed) merge is never the temporary PR test object.
            statuses, receipts, reasons = dict.fromkeys(checks, "unknown"), {}, {}
        else:
            active = set(checks)
            if policy.get("proof_required") and repo is not None:
                diff = gitdiff.inspect(repo, snapshot["base"], snapshot["head"])
                active = set(gate.required_checks(diff, policy))
            statuses, receipts, reasons = _checks(client, snapshot, checks, policy.get("github_actions"),
                                                 revision[-1], active)
        threads = client.discussions(snapshot) if use_gh else snapshot["unresolved_threads"]
        final, new_revision, mergeable = _pull(client, repository, number)
        _require(snapshot == final and revision == new_revision,
                 "采集期间 PR 版本或状态发生变化，请重新采集。")
        snapshot.update(author_trusted=trusted, approvals=approvals, changes_requested=changes,
                        checks=statuses, mergeable=mergeable, approval_ids=approval_ids,
                        action_receipts=receipts, unresolved_threads=threads, seen_review_ids=seen_ids,
                        check_reasons=reasons)
        _require(not client.token or client.token not in json.dumps(snapshot, ensure_ascii=False),
                 "GitHub 数据与凭据重叠，已停止输出。")
        return snapshot
    except GitHubError:
        raise
    except (AttributeError, KeyError, ValueError, TypeError, RecursionError):
        raise GitHubError("GitHub 响应或策略缺少有效字段，已停止采集。") from None
