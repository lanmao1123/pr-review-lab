"""Orchestrate one pinned revision. Optional private journal for incremental review."""
from contextlib import closing
import datetime as dt
import json
import os
from pathlib import Path
import sqlite3

from . import batches, gate, gitdiff, gitea, github, inspection, ship, steward, team_model
from .gate import require


def _journal(path):
    target = Path(path)
    if not target.exists():
        os.close(os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    require(target.is_file() and not target.is_symlink(), "请使用单独的普通历史库文件")
    con = sqlite3.connect(target, timeout=3)
    try:
        con.execute("PRAGMA trusted_schema = OFF")
        tables = {row[0] for row in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        require(tables <= {"runs"}, "请为审查历史单独指定数据库，不能混用其他数据库")
        con.execute("""CREATE TABLE IF NOT EXISTS runs (
            id INTEGER PRIMARY KEY, repo TEXT NOT NULL, pr INTEGER NOT NULL, at TEXT NOT NULL,
            head TEXT NOT NULL, body TEXT NOT NULL)""")
        con.execute("CREATE INDEX IF NOT EXISTS by_pr ON runs(repo,pr,id)")
        return con
    except Exception:
        con.close()
        raise


def _key(snapshot, mode):
    # The colon cannot occur in a validated repository name. Existing real histories keep their key.
    require(mode in ("trusted", "simulation"), "历史模式不受支持")
    prefix = "simulation:" if mode == "simulation" else ""
    return prefix + snapshot["repository"], snapshot["number"]


def _core(row):
    core = {k: row[k] for k in ("path", "line", "issue", "source", "evidence", "test")}
    core["side"] = row.get("side", "RIGHT")
    return core


def prior(path, snapshot, mode="trusted"):
    if not path:
        return None, None
    key = _key(snapshot, mode)
    with closing(_journal(path)) as con:
        # A legacy refresh could erase the simulation marker but keep findings or a timeout.
        # Check every row of this PR. Never rewrite or silently discard a mixed chain.
        previous = None
        high, floor = 0, None
        pending, closed = {}, []
        for row_id, body in con.execute("SELECT id,body FROM runs WHERE repo=? AND pr=? ORDER BY id", key):
            record = json.loads(body)
            coverage = record.get("coverage")
            require(record.get("history_mode", "trusted") == mode and
                    (mode == "simulation" or (
                        "simulation" not in (record.get("review_origin"), record.get("review_source"))
                        and (coverage is None or coverage.get("source") == "provider"))),
                    "历史链含未隔离的旧模拟记录或未知批次，先核实并迁移该 PR，原记录保留")
            # Reconstruct state even if an old refresh accidentally dropped an open finding.
            decisions = record.get("dispositions", [])
            require(decisions[:len(closed)] == closed, "处置链不连续，先核实并迁移历史")
            for item in decisions[len(closed):]:
                require(item.get("decision") in ("fixed", "false_positive")
                        and item.get("id") in pending and item.get("evidence"),
                        "历史处置缺少依据，先核实并迁移历史")
                pending.pop(item["id"])
            closed = decisions
            for issue in record.get("findings", []):
                key_id = gate.policy_id(_core(issue))
                require(issue.get("id", key_id) == key_id, "历史意见编号不符，先核实并迁移历史")
                first = pending.get(key_id, {}).get("origin_head", record["head"])
                pending[key_id] = dict(issue, origin_head=issue.get("origin_head", first),
                                       last_seen_head=issue.get("last_seen_head", record["head"]))
            if previous and previous["head"] != record["head"]:
                floor = high or None
            high = max(high, record.get("last_review_id", 0), record.get("retired_review_id") or 0)
            if record.get("retired_review_id") is not None:
                floor = max(floor or 0, record["retired_review_id"])
            previous = record
        if previous is None:
            return None, None
        previous.update(last_review_id=high, retired_review_id=floor, findings=list(pending.values()))
        if previous["head"] != snapshot["head"]:
            old = con.execute("SELECT 1 FROM runs WHERE repo=? AND pr=? AND head=? LIMIT 1",
                              (*key, snapshot["head"])).fetchone()
            require(not old, "收到已退役版本，拒绝覆盖新结果。确需回退时请维护者另建审查记录")
        require(not previous["merged"] or snapshot["merged"], "已合并 PR 不接受旧事件")
        return row_id, previous


def save(path, last_id, report):
    if not path:
        return
    key = _key(report, report.get("history_mode", "trusted"))
    with closing(_journal(path)) as con, con:
        con.execute("BEGIN IMMEDIATE")
        current = con.execute("SELECT max(id) FROM runs WHERE repo=? AND pr=?", key).fetchone()[0]
        require(current == last_id, "较新的检查已写入，丢弃并发旧结果并重新采集")
        now = dt.datetime.now(dt.timezone.utc).isoformat()
        return con.execute(
            "INSERT INTO runs(repo,pr,at,head,body) VALUES(?,?,?,?,?)",
            (*key, now, report["head"], json.dumps(report, ensure_ascii=False))).lastrowid


def _finding_ids(rows):
    # Line shifts should not re-open the same issue on the same side of the same file.
    return {(r["path"], r.get("side", "RIGHT"), r["issue"]) for r in rows}


def _approval_state(s, last, rev):
    # Re-reading the same review after a retarget must not reinstate it.
    same = last and last["head"] == s["head"]
    ids = s.get("approval_ids", {})
    seen = s.get("seen_review_ids", list(ids.values()))
    prior_max = (last or {}).get("last_review_id", 0)
    high = max([prior_max, *seen])
    floor = last.get("retired_review_id") if same else (prior_max or None)
    if same and rev["mode"] == "full":
        floor = high
    if floor is not None:
        s = dict(s, approvals=[user for user in s["approvals"] if ids.get(user, 0) > floor])
        s["approval_ids"] = {u: ids[u] for u in s["approvals"]}
    return s, floor, high


def _issues(s, policy, last, rows, disposition, coverage, mode):
    # A model cache describes one request. An unresolved finding belongs to the PR.
    pending = {}
    closed = list(last.get("dispositions", [])) if last else []
    cached_closed = set()
    if coverage:
        cached_closed = {item["id"] for item in closed
                         if coverage["digest"] in item["finding"].get("batch_digests", [])}
        fresh = {gate.policy_id(item) for part in coverage["batches"] if part["state"] == "reviewed"
                 for item in part["findings"]}
        cached_closed -= fresh
    for items, origin in (((last or {}).get("findings", []), last), (rows, s)):
        for row in items:
            core = _core(row)
            key = gate.policy_id(core)
            if origin is s and key in cached_closed:
                continue
            pending.setdefault(key, dict(core, id=key, origin_head=row.get("origin_head", origin["head"]),
                                         last_seen_head=row.get("last_seen_head", origin["head"])))
            digests = pending[key].setdefault("batch_digests", list(row.get("batch_digests", [])))
            if origin is s:
                pending[key]["last_seen_head"] = s["head"]
                if coverage and coverage["digest"] not in digests:
                    digests.append(coverage["digest"])

    def binding():
        return gate.policy_id({"mode": mode, "policy": gate.policy_id(policy), "open": list(pending.values()),
                               "closed": len(closed), **{k: s.get(k) for k in
                               ("repository", "number", "base", "head", "intent_id")}})

    if disposition is not None:
        require(last and not s["merged"] and not s.get("closed")
                and isinstance(disposition, dict) and set(disposition) == {"binding", "items"}
                and last.get("disposition_binding") == disposition["binding"] == binding()
                and isinstance(disposition["items"], list) and disposition["items"],
                "处置须对应本次版本、策略、意图与已记录的待核实意见")
        for item in disposition["items"]:
            require(isinstance(item, dict) and set(item) == {"id", "decision", "evidence"}
                    and isinstance(item["id"], str) and item["id"] in pending
                    and item["decision"] in ("fixed", "false_positive")
                    and team_model.safe_text(item["evidence"]), "需提供唯一发现、核实结论及脱敏复验证据")
            row = pending.pop(item["id"])
            if item["decision"] == "fixed":
                ci = policy.get("roles", gate.DEFAULT_ROLES)["ci"]
                require(row["last_seen_head"] != s["head"] and s["checks"].get(ci) == "pass",
                        "修复必须有新候选和本版通过的 CI")
            closed.append(dict(item, finding=row, base=s["base"], head=s["head"],
                               batch_digests=row["batch_digests"], binding=disposition["binding"]))
    return list(pending.values()), closed, binding()


def assess(repo, snapshot, policy, *, source="snapshot", history=None, review=None,
           approved=None, expected_head=None, expected_base=None, disposition=None, use_gh=False, batch=None,
           history_mode=None, ship_mode=False, crew_approved=None, gitea_url=None):
    s = gate.validate_snapshot(snapshot)
    gate.validate_policy(policy)
    require((source == "gitea") == bool(gitea_url), "Gitea 采集需绑定可信站点")
    if source == "gitea":
        require(s.get("source") == "gitea", "只接受原生 Gitea 快照")
        source_id = gate.policy_id(gitea_url.rstrip("/"))
    require(expected_head is None or expected_head == s["head"], "候选版本已经变化")
    require(expected_base is None or expected_base == s["base"], "基线已经变化")
    require(sum(x is not None for x in (review, approved, batch, disposition, crew_approved)) <= 1,
            "审查来源和处置操作必须分开")
    require(disposition is None or (history and review is None and approved is None and not s["merged"]),
            "处置需要单独运行，指定可信历史库，且 PR 未合并")
    if history_mode is None:
        history_mode = "simulation" if type(batch) is batches.Session else "trusted"
    simulated = history_mode == "simulation"
    require(history_mode in ("trusted", "simulation") and (approved is None or not simulated)
            and (batch is None or type(batch) is (batches.Session if simulated else batches.ProviderSession)),
            "模拟与实发的历史不能混用")
    require(crew_approved is None or (ship_mode and history and not simulated and
            expected_head == s["head"] and expected_base == s["base"] and not s["merged"]),
            "Ship 外发需要固定版本及独立可信历史")
    idx, last = prior(history, s, history_mode)
    require(not last or ("ship" in last) == ship_mode, "请为 ship 和 run 使用独立的历史库")
    if last:
        require(last["source"] == source, "请将不同来源的事件写入独立历史库")
        if source == "gitea":
            require(last.get("source_id") == source_id, "Gitea 站点变化，请使用独立历史库")
    if s["merged"]:
        require(last and last["head"] == s["head"], "合并归档需要相同候选的历史记录")
        # The base branch may have advanced since merge. Freeze evidence from the actual candidate.
        require(review is None and approved is None and batch is None, "合并事件只归档，不重新送审")
        require(not last["merged"] or s["merge_sha"] == last["merge_sha"], "合并记录冲突")
        result = dict(last, merged=True, status="merged", ready=False, merge_sha=s["merge_sha"],
                      steward=[], archived_from_history=True)
        save(history, idx, result)
        return result
    if ship_mode:
        # Without a review ID, a replayed snapshot cannot prove a new approval.
        s = dict(s, approvals=list(s.get("approval_ids", {})))
    diff = gitdiff.inspect(repo, s["base"], s["head"])
    require(diff["base"] == s["base"] and diff["head"] == s["head"], "Git 对象与 PR 版本不符")
    change = inspection.inspect_change(repo, diff, policy)
    rev = inspection.revision(repo, s, change, policy, last)
    ai = policy.get("roles", gate.DEFAULT_ROLES)["ai"]
    review_source = "check" if s["checks"].get(ai) in ("pass", "fail") else "unavailable"
    findings, live_digest = [], None
    coverage = crew = None
    if approved is not None or batch is not None or crew_approved is not None:
        require(not s["merged"] and not s.get("closed"), "关闭或合并后不可送审")
        if crew_approved is not None:
            def checkpoint(rows):
                # Persist BEFORE sending and after each positive result. A failed last
                # request must not resurrect a prior pass on the same commit.
                nonlocal idx
                pending, closed, binding = _issues(s, policy, last, rows, None, None, history_mode)
                current, floor, high = _approval_state(s, last, rev)
                marker = gate.decide(current, change, policy, findings=pending, revision=dict(rev),
                                     incomplete=True)
                if source == "gitea":
                    marker["source_id"] = source_id
                marker.update(history_mode=history_mode, source=source, review_source="unavailable",
                              crew_interrupted=True, incomplete_review=True, dispositions=closed,
                              disposition_binding=binding, intent_id=s.get("intent_id"),
                              prediction=last.get("prediction") if last and rev["mode"] == "refresh" else None,
                              last_review_id=high, retired_review_id=floor)
                ship.finish(marker, last, None, policy)
                idx = save(history, idx, marker)

            findings, crew = ship.review(repo, s, policy, crew_approved, checkpoint)
            review_source = "live"
        elif batch is not None:
            provider = type(batch) is batches.ProviderSession
            coverage = batch.run(repo, s, policy)
            require(coverage["source"] == ("provider" if provider else "simulation"), "分批来源不匹配")
            findings = coverage["findings"]
            review_source = "simulation" if not provider else ("live" if coverage["complete"] else "unavailable")
        else:
            review = team_model.review(repo, s["base"], s["head"], approved)
            live_digest = review["digest"]
            review_source = "live"
        if source in ("github", "gitea"):
            if source == "github":
                latest = github.fetch_snapshot(s["repository"], s["number"], policy, use_gh=use_gh, repo=repo)
            else:
                latest = gitea.collect(gitea_url, s["repository"], s["number"], policy,
                                       expected_head=s["head"], expected_base=s["base"])
            require(all(latest.get(k) == s.get(k) for k in ("repository", "number", "base", "head", "author", "intent_id")),
                    "模型返回时 PR 已变化。本次结果不再有效，请重新预览")
            s = gate.validate_snapshot(latest)
            require(not ship_mode or not any(s.get(k) for k in ("closed", "merged", "draft", "fork")),
                    "模型返回时 PR 已不可送审")
    if review is not None:
        findings = team_model.verify_report(repo, s["base"], s["head"], review)
        if approved is None:
            review_source = "report"
    if (last and rev["mode"] == "refresh" and approved is None and batch is None
            and crew_approved is None):
        if ship_mode and review is None and last["ship"]["crew"] and not any(
                s.get(k) for k in ("closed", "draft", "fork")):
            old = last["ship"]["crew"]
            if ship.plan(repo, s, policy)["digest"] == old["digest"]:
                crew = old
                review_source = "live"
        if review is None and last["review_source"] == "report":
            review_source = last["review_source"]
        if last.get("live_digest") and last.get("single_validator") == gate.SINGLE_VALIDATOR:
            preview = team_model.prepare(repo, s["base"], s["head"])
            if preview["digest"] == last["live_digest"]:
                live_digest = preview["digest"]
                review_source = "live"
    # Freeze the first complete pre-disposition prediction for this exact revision.
    # Open items may contain prior heads or omit adjudicated false alarms.
    prediction = last.get("prediction") if last and rev["mode"] == "refresh" else None
    reviewed = crew_approved is not None or review is not None or coverage is not None
    if not simulated and prediction is None and reviewed and (not coverage or coverage["complete"]):
        prediction = dict(base=s["base"], head=s["head"], findings=findings,
                          source="report" if review is not None and approved is None else "live")
    detected = _finding_ids(findings)
    findings, dispositions, binding = _issues(s, policy, last, findings, disposition, coverage, history_mode)
    batch_digest = coverage["digest"] if coverage else None
    if coverage is None and last and rev["mode"] == "refresh" and review is None:
        batch_digest = last.get("batch_digest")
    s, floor, high = _approval_state(s, last, rev)
    interrupted = bool(last and last.get("crew_interrupted") and crew_approved is None)
    incomplete = bool(last and last.get("incomplete_review") and not last.get("crew_interrupted"))
    if coverage:
        incomplete = not coverage["complete"]
    incomplete = interrupted or incomplete
    origin = "single" if live_digest else ("crew" if crew else None)
    if simulated:
        origin = review_source = "simulation"
    elif coverage and coverage["complete"]:
        origin = "provider"
    validator = gate.SINGLE_VALIDATOR if live_digest else None
    result = gate.decide(s, change, policy, findings=findings, review_origin=origin,
                         single_validator=validator,
                         revision=rev, incomplete=incomplete)
    before, now = _finding_ids(last["findings"] if last else []), _finding_ids(findings)
    result.update(merge_base=diff["merge_base"], source=source, review_source=review_source,
                  prediction=prediction, single_validator=validator,
                  history_mode=history_mode, check_reasons=s.get("check_reasons", {}) if source == "github" else {},
                  coverage=coverage, incomplete_review=incomplete, batch_digest=batch_digest,
                  action_receipts=s.get("action_receipts", {}) if source == "github" else {},
                  unresolved_threads=s.get("unresolved_threads"), disposition_binding=binding,
                  dispositions=dispositions, intent_id=s.get("intent_id"),
                  retired_review_id=floor, last_review_id=high, live_digest=live_digest,
                  signal_terms_id=gate.policy_id(policy.get("signal_terms", {})),
                  finding_delta={"new": len(now-before), "repeated": len(now & before),
                                 "not_redetected": len(before-detected) if reviewed else None})
    if source == "gitea":
        result.update(source_id=source_id, status_ids=s.get("status_ids", {}),
                      approval_ids=s.get("approval_ids", {}))
    if ship_mode:
        result["crew_interrupted"] = interrupted
        ship.finish(result, last, crew, policy)
    result["steward"] = steward.tasks(result)
    save(history, idx, result)
    return result
