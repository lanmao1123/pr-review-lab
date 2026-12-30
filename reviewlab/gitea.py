"""Read-only Gitea v1 evidence. Never follows redirects or writes to a repository."""
import ipaddress
import json
import os
import re
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, Request, build_opener

from . import gate
from .model import NoRedirect, unique

_MAX_BYTES = 8 * 1024 * 1024
_PAGE_SIZE = 50
_MAX_PAGES = 10
_LOGIN = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}")


class GiteaError(ValueError):
    """Safe to print. Never include upstream data, tokens or request details."""


def _require(ok, message="Gitea 数据不完整或格式异常，已停止采集。"):
    if not ok:
        raise GiteaError(message)


def _positive(value):
    return type(value) is int and value > 0


def _identity(user):
    login = user["login"]
    _require(_positive(user["id"]) and _LOGIN.fullmatch(login))
    return user["id"], login.lower()


class _Client:
    def __init__(self, url, repo):
        msg = "请提供可信 Gitea 站点根地址，明文 HTTP 仅限数字回环地址。"
        _require(isinstance(url, str) and url.isascii() and url.isprintable()
                 and not any(c in url for c in " ?#@\\%"), msg)
        parsed = urlsplit(url)
        _require(parsed.hostname and parsed.port != 0 and not {".", ".."}.intersection(parsed.path.split("/")), msg)
        local = parsed.scheme == "http"
        if local:
            _require(ipaddress.ip_address(parsed.hostname).is_loopback, msg)
        else:
            _require(parsed.scheme == "https", msg)
        self.opener = build_opener(NoRedirect(), ProxyHandler({}) if local else ProxyHandler())
        self.root = url.rstrip("/") + "/api/v1/repos/" + repo
        self.token = os.getenv("GITEA_TOKEN")
        _require(self.token and re.fullmatch(r"[!-~]+", self.token), "请通过 GITEA_TOKEN 提供只读令牌。")
        self.requests = 0
        self.names, self.ids = {}, {}

    def identify(self, user):
        uid, login = _identity(user)
        _require(self.names.setdefault(uid, login) == login and self.ids.setdefault(login, uid) == uid,
                 "Gitea 账号名或用户编号与预期身份不一致。")
        return uid, login

    def pin_accounts(self, accounts):
        # Gitea logins can be renamed and reused. Pin persistent IDs on shared installations.
        raw = os.getenv("GITEA_ACCOUNT_IDS")
        if raw is None:
            return
        pins = json.loads(raw, object_pairs_hook=unique)
        _require(isinstance(pins, dict) and accounts <= {name.lower() for name in pins},
                 "GITEA_ACCOUNT_IDS 必须覆盖所有可信账号。")
        for login, uid in pins.items():
            self.identify({"login": login, "id": uid})

    def get(self, path):
        self.requests += 1
        _require(self.requests <= 80, "Gitea 请求数超过上限，请人工核对。")
        req = Request(self.root + path, headers={"Accept": "application/json"}, method="GET")
        req.add_unredirected_header("Authorization", "token " + self.token)
        try:
            with self.opener.open(req, timeout=15) as response:
                _require(response.status == 200)
                raw = response.read(_MAX_BYTES + 1)
                count = response.headers.get("X-Total-Count")
        except HTTPError as err:
            err.close()
            raise GiteaError(f"Gitea HTTP {int(err.code)}，请检查只读权限、资源和限额。") from None
        except Exception:
            raise GiteaError("Gitea 请求失败，已停止采集。") from None
        _require(len(raw) <= _MAX_BYTES, "Gitea 响应超限，拒绝截断数据。")
        return json.loads(raw.decode("utf-8"), object_pairs_hook=unique), count

    def listing(self, path):
        # Gitea caps the requested page size. Only X-Total-Count proves completeness.
        seen, total = {}, None
        for page in range(1, _MAX_PAGES + 1):
            rows, count = self.get(f"{path}?page={page}&limit={_PAGE_SIZE}")
            _require(count is not None and count.isdigit() and total in (None, int(count))
                     and isinstance(rows, list) and len(rows) <= _PAGE_SIZE, "Gitea 分页计数缺失或已变化。")
            total = int(count)
            for row in rows:
                _require(_positive(row["id"]) and row["id"] not in seen, "Gitea 分页记录重复或无效。")
                seen[row["id"]] = row
            if len(seen) == total:
                return [seen[k] for k in sorted(seen)]
            _require(rows and len(seen) < total, "Gitea 分页信息不完整。")
        raise GiteaError("Gitea 分页超限。")

    def can_write(self, identity):
        data, _ = self.get(f"/collaborators/{identity[1]}/permission")
        _require(self.identify(data["user"]) == identity, "Gitea 权限查询身份不匹配。")
        return data["permission"] in ("admin", "owner", "write")


def _reviews(client, pull, head, author, allowed, review_comments):
    candidates, objections, seen = {}, set(), []
    resolved, comment_ids = 0, set()
    known = type(review_comments) is int and review_comments >= 0
    for row in client.listing(pull + "/reviews"):
        rid, state, count = row["id"], row["state"], row.get("comments_count")
        seen.append(rid)
        if type(count) is not int or count < 0:
            known = False
        elif count:
            comments, _ = client.get(f"{pull}/reviews/{rid}/comments")
            _require(isinstance(comments, list) and len(comments) == count)
            for comment in comments:
                cid = comment["id"]
                _require(_positive(cid) and cid not in comment_ids and comment["pull_request_review_id"] == rid)
                comment_ids.add(cid)
                if "resolver" not in comment:
                    known = False
                elif comment["resolver"] is not None:
                    client.identify(comment["resolver"])
                    resolved += 1
        if state in ("COMMENT", "PENDING", "REQUEST_REVIEW"):
            continue
        _require(state in ("APPROVED", "REQUEST_CHANGES") and type(row["dismissed"]) is bool
                 and type(row["stale"]) is bool, "Gitea 审查状态无效。")
        uid, login = client.identify(row["user"])
        candidates.pop(login, None)
        if row["dismissed"]:
            continue
        if state == "REQUEST_CHANGES":
            objections.add(login)
        elif not row["stale"] and row["commit_id"] == head:
            objections.discard(login)
            if uid != author[0] and login in allowed:
                candidates[login] = (uid, rid)
    votes = {name: rid for name, (uid, rid) in candidates.items() if client.can_write((uid, name))}
    # Gitea 1.27 counts CommentTypeReview (including text-only approvals) on
    # the PR. Only the per-review comments_count counts CommentTypeCode.
    # A single review can include any number of separate inline comments.
    threads = len(comment_ids) - resolved if known and review_comments <= len(seen) else None
    return dict(approvals=sorted(votes), approval_ids=votes, seen_review_ids=seen,
                changes_requested=sorted(objections), unresolved_threads=threads)


def _statuses(client, snapshot, checks, service):
    # Newer evidence supersedes older records, including an untrusted or pending update.
    values, refs = dict.fromkeys(checks, "unknown"), {}
    prefix = f"PR#{snapshot['number']} base={snapshot['base']}"
    for row in client.listing("/statuses/" + snapshot["head"]):
        name = row["context"]
        if name not in values:
            continue
        refs[name] = row["id"]
        values[name] = "unknown"
        desc = row.get("description") or ""
        if client.identify(row["creator"])[1] != service or not (desc == prefix or desc.startswith(prefix + " ")):
            continue
        values[name] = {"success": "pass", "pending": "pending", "failure": "fail",
                        "error": "fail"}.get(row["status"], "unknown")
    return values, refs


def _revision(data):
    # Re-read mutable metadata after the last page of status and review evidence.
    refs = [(data[key]["sha"], data[key]["ref"], data[key]["repo"]["id"]) for key in ("base", "head")]
    return gate.policy_id([refs, data["number"], _identity(data["user"]), data["title"], data["body"],
                           data["state"], data["draft"], data["merged"], data["mergeable"],
                           data.get("merge_commit_sha"), data.get("updated_at"), data.get("review_comments")])


def _read(client, repo, number, policy, authors, service, expected_head, expected_base):
    pull = f"/pulls/{number}"
    data, _ = client.get(pull)
    base, head = data["base"], data["head"]
    _require(_positive(data["number"]) and data["number"] == number
             and base["repo"]["full_name"].lower() == repo.lower()
             and head["repo"]["full_name"].lower() == repo.lower()
             and _positive(base["repo"]["id"]) and head["repo"]["id"] == base["repo"]["id"],
             "仅接受同仓 Gitea PR，请核对仓库名和 PR 编号。")
    _require(expected_head in (None, head["sha"]) and expected_base in (None, base["sha"]),
             "Gitea PR 候选或基线版本已变化。")
    _require(data["state"] in ("open", "closed") and (not data["merged"] or data["state"] == "closed"))
    author = client.identify(data["user"])
    _require(author[1] != service, "Gitea 检查账号不能为自己的 PR 提供检查证据。")
    # Gitea's User object does not distinguish ordinary users from service accounts.
    human = author[1] in authors
    result = dict(source="gitea", repository=base["repo"]["full_name"], number=number, author=author[1],
                  author_human=human, author_trusted=human and client.can_write(author),
                  base=base["sha"], head=head["sha"], fork=False, draft=data["draft"],
                  merged=data["merged"], closed=data["state"] == "closed", mergeable=data["mergeable"],
                  merge_sha=data["merge_commit_sha"] if data["merged"] else None,
                  intent_id=gate.policy_id([client.root, base["repo"]["id"], base["ref"], head["ref"],
                                            data["title"], data["body"], author, sorted(authors), service]),
                  checks={}, approvals=[], changes_requested=[])
    gate.validate_snapshot(result)
    if not result["merged"]:
        result.update(_reviews(client, pull, result["head"], author,
                               {x.lower() for x in policy["reviewers"]}, data.get("review_comments")))
        result["checks"], result["status_ids"] = _statuses(client, result, policy["checks"], service)
    return gate.validate_snapshot(result), _revision(data)


def collect(base_url, repo, number, policy, *, expected_head=None, expected_base=None):
    """Collect two consistent, pinned observations. A failed read invalidates the whole result."""
    try:
        _require(gate.REPO.fullmatch(repo) and repo.split("/")[-1] not in (".", "..") and _positive(number),
                 "请提供 owner/repo 及正整数 PR 编号。")
        gate.validate_policy(policy)
        service = os.getenv("GITEA_STATUS_USER", "").lower()
        authors = {s.strip().lower() for s in os.getenv("GITEA_TRUSTED_AUTHORS", "").split(",") if s.strip()}
        _require(_LOGIN.fullmatch(service) and all(_LOGIN.fullmatch(x) for x in [*authors, *policy["reviewers"]])
                 and service not in authors.union(x.lower() for x in policy["reviewers"]),
                 "请配置独立的 GITEA_STATUS_USER，服务账号不得计入人工名单。")
        _require("github_actions" not in policy and not any(policy["checks"].values()),
                 "Gitea 不接受 GitHub App 策略，请另配独立策略。")
        client = _Client(base_url, repo)
        client.pin_accounts(authors | {service} | {user.lower() for user in policy["reviewers"]})
        args = client, repo, number, policy, authors, service, expected_head, expected_base
        result, version = _read(*args)
        _require((result, version) == _read(*args), "Gitea PR 或审批、检查证据在采集期间发生变化。")
        final, _ = client.get(f"/pulls/{number}")
        _require(_revision(final) == version, "Gitea PR 已变化，拒绝沿用旧结果。")
        _require(client.token not in json.dumps(result, ensure_ascii=False), "Gitea 结果与凭据重叠，拒绝输出。")
        return result
    except GiteaError:
        raise
    except (ValueError, AttributeError, KeyError, TypeError, RecursionError):
        raise GiteaError("Gitea 响应或采集配置缺少有效字段，已停止采集。") from None
