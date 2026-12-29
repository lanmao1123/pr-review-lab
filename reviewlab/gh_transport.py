"""Explicit local gh integration. The credential stays with gh, never in the Python process."""
import json
import os
from pathlib import Path
import re
import subprocess
import threading

from .github import GitHubError, _Client, _MAX_BYTES, _require
from .model import unique


class CliClient(_Client):
    def __init__(self, repository):
        self.repository = repository
        self.token = None
        self.authenticated = True
        self.requests = 0

    def _api(self, *args):
        self.requests += 1
        _require(self.requests <= 60, "采集请求数超限")
        env = {k: os.environ[k] for k in ("PATH", "HOME", "SystemRoot", "USERPROFILE", "SSL_CERT_FILE",
               "https_proxy", "http_proxy", "HTTPS_PROXY", "HTTP_PROXY") if k in os.environ}
        env.update(GH_PROMPT_DISABLED="1", GH_NO_UPDATE_NOTIFIER="1", GH_NO_EXTENSION_UPDATE_NOTIFIER="1")
        try:
            with subprocess.Popen(["gh", "api", "--hostname", "github.com", *args], cwd=Path.home(),
                                  stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, env=env) as child:
                alarm = threading.Timer(30, child.kill)
                alarm.start()
                try:
                    raw = child.stdout.read(_MAX_BYTES + 1)
                    if len(raw) > _MAX_BYTES:
                        child.kill()
                        raise GitHubError("gh 响应超限")
                    code = child.wait(timeout=30)
                finally:
                    alarm.cancel()
            # gh exits nonzero for HTTP errors. Only the permission probe may downgrade these.
            _require(code == 0 or code == 1 and "--include" in args
                     and re.match(rb"HTTP/[\d.]+ (403|404)\b", raw), "gh 请求失败")
            return raw.decode("utf-8")
        except (OSError, UnicodeError, subprocess.SubprocessError):
            raise GitHubError("gh 读取失败，未输出上游内容") from None

    def get(self, path, *, author_permission=False):
        data = self._api("--include", "repos/" + self.repository + path)
        header, sep, body = data.partition("\r\n\r\n")
        if author_permission and sep and re.match(r"HTTP/[\d.]+ (403|404)\b", header):
            return None, False
        _require(sep and re.match(r"HTTP/[\d.]+ 200\b", header), "gh 响应异常")
        more = bool(re.search(r'^link:.*rel="next"', header, re.I | re.M))
        return json.loads(body, object_pairs_hook=unique), more

    def job_log(self, job):
        _require(type(job) is int and job > 0)
        # Raw terminal controls are never displayed. Only exact receipt lines are parsed.
        return self._api("--allow-escape-sequences", f"repos/{self.repository}/actions/jobs/{job}/logs")

    def discussions(self, snapshot):
        query = """query($owner:String!,$repo:String!,$number:Int!){
          repository(owner:$owner,name:$repo){ pullRequest(number:$number){
          headRefOid baseRefOid reviewThreads(first:100){totalCount nodes{isResolved}}}}}"""
        owner, name = self.repository.split("/")
        raw = self._api("graphql", "-f", "query=" + query, "-f", "owner=" + owner, "-f", "repo=" + name,
                        "-F", "number=" + str(snapshot["number"]))
        data = json.loads(raw, object_pairs_hook=unique)
        _require(not data.get("errors"))
        pull = data["data"]["repository"]["pullRequest"]
        threads = pull["reviewThreads"]
        _require(pull["headRefOid"] == snapshot["head"] and pull["baseRefOid"] == snapshot["base"]
                 and threads["totalCount"] == len(threads["nodes"])
                 and all(type(n["isResolved"]) is bool for n in threads["nodes"]), "讨论不完整或版本不符")
        return sum(not n["isResolved"] for n in threads["nodes"])
