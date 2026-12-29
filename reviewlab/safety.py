"""Line-local checks for source text. Never report matched strings."""
import re


_FORMAT = re.compile(
    r"(?i)-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----|(?<![a-z0-9])(?:gh[pousr]_|github_pat_|sk-|xox[baprs]-)[A-Za-z0-9_-]{10,}"
    r"|(?:AKIA|ASIA)[A-Z0-9]{16}|AIza[\w-]{30,}|eyJ[\w-]+\.[\w-]+\.[\w-]+"
    r"|\b(?:Bearer|Basic)\s+[A-Za-z0-9+_./~-]{6,}|\b[a-z][a-z0-9+.-]{0,31}://[^/:\s]+:[^/\s]+@"
)
_ASSIGN = re.compile(
    r"""(?ix)(?:auth(?:orization)?|password|passwd|pwd|api[._ -]?key|secret|token|client[._-]?key|"""
    r"""private[._-]?key|密钥|密码)["']?\s*(?::=?|=(?!=))\s*(?P<quote>["']?)(?P<value>[^\s"',;}\])]+)"""
)
_OPAQUE = re.compile(r"[a-zA-Z0-9+/=_-]{48,}")
_URL = re.compile(r"""https?://[^,;\s"'<>(\x60)\[\]{}]+""", re.I)
_REFERENCE = re.compile(r"""(?P<q>["']?)\$\{\{\s*(?:github|vars|env|secrets)\.[\w.-]+\s*\}\}(?P=q)""")
_LOOKUP = r"""os\.(?:getenv|environ\.get)\(\s*(?:"[A-Za-z_]\w*"|'[A-Za-z_]\w*')\s*\)"""
_ENV = re.compile(rf"{_LOOKUP}(?:\s+or\s+{_LOOKUP})*\s*(?:#.*)?")
_HEADER = re.compile(r"""(?P<q>["'])(?:Bearer|Basic)\s+(?P=q)\s*\+\s*""", re.I)
_VARIABLE = re.compile(
    r"""[a-zA-Z_]\w*(?:\.[a-zA-Z_]\w*|\[(?:"[A-Za-z_]\w*"|'[A-Za-z_]\w*')\])*\s*(?=$|[,})#])"""
)
# Some source strings contain nested example assignments. Match only the
# fixed invalid examples, leaving everything else on the line to be checked.
_DUMMY = re.compile(
    r"(?<=\")" r"(?:password|secret|token) " r"= '(?:sample-for-unit-test|synthetic-value|synthetic)'"
    r"(?=\"|\\n)"
)


def _literal(match):
    value = match["value"]
    line = match.string
    start = match.start("quote")
    header = _HEADER.match(line, start)
    if header and _VARIABLE.match(line, header.end()):
        return False
    ref = _REFERENCE.match(line, start)
    if ref and re.match(r"""\s*(?:[,'"}\])#]|$)""", line[ref.end():]):
        return False
    if match["quote"]:
        return not (line.startswith(match["quote"], match.end()) and value in {
            "synthetic-test-credential", "synthetic-fallback", "test-only-value", "mock"})
    if _ENV.fullmatch(line, start):
        return False
    if _VARIABLE.match(line, start) and value in {"None", "TOKEN", "FAKE["}:
        return False
    return len(value) >= 3


def _opaque(line):
    # Only relax the slash rule inside this URL's span, never elsewhere on the line.
    urls = iter(_URL.finditer(line))
    url = next(urls, None)
    for match in _OPAQUE.finditer(line):
        item = match[0]
        if re.fullmatch(r"[0-9a-fA-F]{64}|[a-z]+(?:_[a-z]+){3,}", item):
            continue
        if line.startswith(".py", match.end()) and re.fullmatch(r"[a-z_/]+", item):
            continue
        while url and url.end() <= match.start():
            url = next(urls, None)
        if url and url.start() <= match.start() and match.end() <= url.end():
            if all(len(part) < 48 or re.fullmatch(r"[a-z]+(?:-[a-z]+){3,}|[a-fA-F0-9]{64}", part)
                   for part in item.split("/")):
                continue
        return True
    return False


def sensitive(line, *, outbound=False, source=True):
    if source:
        line = _DUMMY.sub("", line)
    if _FORMAT.search(line):
        return True
    if any(not _VARIABLE.match(line, m.end()) for m in _HEADER.finditer(line)):
        return True
    if any(_literal(match) for match in _ASSIGN.finditer(line)):
        return True
    return outbound and _opaque(line)


def unsafe_outbound(text, *, source=True):
    return any(sensitive(line[1:] if line.startswith(("+", "-")) else line,
                         outbound=True, source=source) for line in text.split("\n"))
