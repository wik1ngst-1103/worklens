"""Secret and path redaction: the gate every text passes before leaving the machine.

Pure module (no I/O). Order of operations:

1. user ``extra_patterns``
2. PEM private-key blocks, then well-known token shapes (Anthropic/OpenAI, GitHub,
   AWS, Slack, JWT, Telegram, ...)
3. ``scheme://user:pass@`` credentials, ``Authorization:`` / ``Cookie:`` headers,
   ``key=value`` / ``"key": "value"`` / ``--password value`` assignments
4. high-entropy tokens (Shannon >= 4.0 on runs of >= 32 chars)
5. optional e-mail addresses
6. absolute paths -> relative to ``project_root`` / ``~`` / file name only

Secrets run before path rewriting so a secret inside a path or URL is still caught.
The output is a fixed point: ``redact_text(redact_text(x)) == redact_text(x)``.
Every pattern is linear-time (possessive quantifiers / anchored starts) so large
inputs cannot trigger catastrophic backtracking.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Sequence
from functools import lru_cache
from pathlib import Path

REDACTED = "[REDACTED]"

_PATH_CHARS = r"""[^\s"'`<>|;,(){}*?:]"""

# --- 2. PEM + token shapes -------------------------------------------------------------

# Linear: possessive header lines + base64 body (no '-', so the body stops at the END
# line), then an optional END line. A truncated block (no END) still has its body eaten.
_PEM = re.compile(
    r"-----BEGIN [A-Z0-9 ]{0,40}PRIVATE KEY(?: BLOCK)?-----[ \t]*+\r?\n?"
    r"(?:[A-Za-z][A-Za-z0-9-]*+:[^\n]*+\n)*+"  # Proc-Type / DEK-Info / Version headers
    r"[A-Za-z0-9+/=\s:,.]*+"
    r"(?:-----END [A-Z0-9 ]{0,40}PRIVATE KEY(?: BLOCK)?-----)?"
)

_B = r"(?<![A-Za-z0-9_-])"  # left boundary for token shapes
_E = r"(?![A-Za-z0-9_-])"  # right boundary
_TOKEN_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(p)
    for p in (
        # Known prefixes match with ANY tail: tool summaries are truncated before
        # redaction, so a secret may arrive cut short (e.g. "sk-ant-api03-Ab3x").
        _B + r"sk-ant-[A-Za-z0-9_-]++",
        _B + r"sk-[A-Za-z0-9_-]{8,}+",
        _B + r"gh[pousr]_[A-Za-z0-9]++",
        _B + r"github_pat_[A-Za-z0-9_]++",
        r"(?<![A-Za-z0-9])AKIA[0-9A-Z]{4,}+(?![a-z])",
        r"(?<![A-Za-z0-9])ASIA[0-9A-Z]{16}(?![A-Za-z0-9])",
        _B + r"xox[abposr]-[A-Za-z0-9-]++",
        _B + r"eyJ[A-Za-z0-9_-]{8,}+\.[A-Za-z0-9_-]{8,}+\.[A-Za-z0-9_-]{8,}+",
        r"(?<![0-9])[0-9]{8,10}:[A-Za-z0-9_-]{35}" + _E,
        _B + r"glpat-[A-Za-z0-9_-]{20,}+",
        _B + r"AIza[0-9A-Za-z_-]{35}" + _E,
        _B + r"[rs]k_(?:live|test)_[A-Za-z0-9]{16,}+",
        _B + r"npm_[A-Za-z0-9]{36}" + _E,
        _B + r"hf_[A-Za-z0-9]{30,}+",
    )
)

# --- 3. structural secrets ---------------------------------------------------------------

# scheme://user: then the rest of the token, possessively; the callback redacts up to the
# LAST '@' (passwords may contain '/', '@', '+', '=').
_URL_CREDS = re.compile(
    r"(?P<scheme>\b[A-Za-z][A-Za-z0-9+.-]{0,30}://)[^\s/@:\"'<>]++:[^\s\"'<>]*+"
)

_HOST_PORT = re.compile(r"[^:]*+:[0-9]{1,5}")

_AUTH_HEADER = re.compile(
    r"(?P<head>\b(?:Proxy-)?Authorization\\?[\"']?\s*+[:=]\s*+\\?[\"']?)"
    r"(?:(?P<scheme>Bearer|Basic|Token|Bot|Digest)\s++)?"
    r"(?P<val>\[REDACTED\]|[^\s\"'\\,;]++)",
    re.IGNORECASE,
)

# Cookie / Set-Cookie header values (session ids): the whole value up to the closing quote
# or end of line. The header name must be followed by ':' (prose like "Cookie consent" or
# "the Set-Cookie header" is left alone).
_COOKIE_HEADER = re.compile(
    r"(?P<head>(?<![\w-])(?:Set-)?Cookie\\?[\"']?\s*+:\s*+\\?[\"']?)(?P<val>[^\r\n\"'\\]++)",
    re.IGNORECASE,
)
# curl --cookie VALUE / --cookie=VALUE (quoted or bare)
_COOKIE_FLAG = re.compile(
    r"(?P<head>(?<![\w-])--cookie(?:\s++|=))"
    r"(?P<val>\"[^\"\r\n]*+\"|'[^'\r\n]*+'|[^\s\"']++)"
)

# A bare "Bearer <credential>" (no Authorization: prefix). The value must not be a plain
# word, so prose such as "Bearer tokens are ..." is left alone.
_BEARER = re.compile(r"(?P<head>(?<![\w-])Bearer\s++)(?P<val>[^\s\"'\\,;]++)")
_PLAIN_WORD = re.compile(r"[A-Za-z]++")

_SECRET_KEY_WORDS = re.compile(
    r"pass(?:word|wd|phrase)?|pwd|secret|token|api[_-]?key|apikey|access[_-]?key"
    r"|auth[_-]?key|private[_-]?key|credentials?|session[_-]?key|jwt",
    re.IGNORECASE,
)
_NOT_SECRET_KEY = re.compile(r"(?:tokens|token_count|token_limit|tokenizer)$", re.IGNORECASE)
# A key followed by a separator; the value is parsed separately with _KV_VALUE.
_KV_KEY = re.compile(
    r"(?<![A-Za-z0-9_.])(?P<key>[A-Za-z][A-Za-z0-9_.-]{0,80}+)"
    r"(?:\\?[\"'])?\s*+(?:[:=])(?![=:])[ \t]*+"
)
_KV_VALUE = re.compile(
    r"(?P<open>\\?\")(?P<v1>[^\"\\\n]*+)"
    r"|(?P<open2>\\?')(?P<v2>[^'\\\n]*+)"
    r"|(?P<v3>\[REDACTED\]|[^\s\"'&,;)}\]<>\\=][^\s\"'&,;)}\]<>\\]*+)"
)
_TYPE_HINTS = frozenset(
    {"str", "int", "bytes", "bool", "None", "SecretStr", "string", "number", "Any", "object"}
)
# curl -u user:pw / --user user:pw  -> keep the user part.
_USER_PASS_FLAG = re.compile(
    r"(?P<head>(?<![\w-])(?:-u|--user)(?:\s++|=)[\"']?+[^\s:\"']++:)(?P<pw>[^\s\"']++)"
)
_SSHPASS = re.compile(r"(?P<head>\bsshpass\s++-p[ \t]*+)(?P<pw>[^\s\"']++)")
# mysql-family command segment (up to a newline / pipe / ;/&); -pPASSWORD inside it.
_MYSQL_CMD = re.compile(r"\b(?:mysql|mysqldump|mysqladmin|mariadb)\b[^\n|;&]*+")
_MYSQL_P = re.compile(r"(?<=\s)-p(?P<pw>[^\s\"']++)")
_FLAG_SECRET = re.compile(
    r"(?P<flag>(?<![\w-])--?(?:password|passwd|pass|token|secret|api-key|api_key|apikey)\s++)"
    r"(?P<val>\[REDACTED\]|[^\s\"'-][^\s\"']*+)"
)

# --- 4. entropy ----------------------------------------------------------------------------

_CANDIDATE = re.compile(r"[A-Za-z0-9+/_=-]{32,}+")
_UUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
_HEX_SHA = re.compile(r"[0-9a-fA-F]{7,40}")
_IDENTIFIER = re.compile(
    r"[a-z][a-z0-9]*+(?:[_-][a-z0-9]++)++"  # snake_case / kebab-case
    r"|[A-Z][A-Z0-9]*+(?:_[A-Z0-9]++)++"  # SCREAMING_SNAKE
    r"|[A-Za-z][a-z]++(?:[A-Z][a-z]++|[0-9]{1,3})++"  # CamelCase
)
# A "path-like" segment: lowercase/kebab/snake/dotted words, CamelCase whose humps all
# have >= 2 lowercase letters, or a short ALLCAPS word; optional .ext suffixes. Random
# base64 segments (e.g. "wJalrXUtnFEMI", "K7MDENG") do not qualify.
_PATH_SEGMENT = re.compile(
    r"@?(?:[a-z0-9]++(?:[_-][a-z0-9]++)*+"
    r"|[A-Z]?[a-z]{2,}+(?:[A-Z][a-z]{2,}+|[0-9]{1,3}+)*+"
    r"|[A-Z]{2,12}+)"
    r"(?:\.[A-Za-z0-9]++)*+"
)
_ENTROPY_MIN = 4.0

# --- 5. e-mail -------------------------------------------------------------------------------

_EMAIL = re.compile(
    r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]{1,64}+@[A-Za-z0-9-]++(?:\.[A-Za-z0-9-]++)*"
    r"\.[A-Za-z]{2,}"
)

# --- 6. paths --------------------------------------------------------------------------------

_POSIX_ROOTS = "home|Users|mnt|opt|var|etc|tmp|srv|root|media|usr|private|Volumes|data|workspace"
# A home-dir user name containing spaces ("John Doe"): 2-4 words, only when a path
# separator follows, so ordinary prose after a path is not swallowed.
_SPACED_USER = r"[^\s\"'`<>|;,(){}*?:/\\]++(?: [^\s\"'`<>|;,(){}*?:/\\]++){1,3}(?=[/\\])"
_ABS_PATH = re.compile(
    # POSIX path under a known root; not inside a URL (but file:// is rewritten).
    r"(?P<posix>(?:(?<=file://)|(?<![\w.~/\\]))/"
    r"(?:(?:home|Users)/" + _SPACED_USER + r"|(?:" + _POSIX_ROOTS + r")(?![\w.$-]))"
    r"(?:/" + _PATH_CHARS + r"*+)?)"
    # Drive letter path: C:\..., C:/..., C:\\... (JSON-escaped)
    r"|(?P<drive>(?<![\w/\\])[A-Za-z]:(?:\\{1,2}|/)"
    r"(?:[Uu][Ss][Ee][Rr][Ss](?:\\{1,2}|/)" + _SPACED_USER + r")?"
    r"(?:" + _PATH_CHARS + r")*+)"
    # UNC path: \\server\share\...
    r"|(?P<unc>(?<![\w/\\])\\\\(?:\\\\)?[A-Za-z0-9._$-]++\\{1,2}(?:" + _PATH_CHARS + r")*+)"
)
_SEP = re.compile(r"[\\/]+")
_PATH_TRAILING = ".,"


def _shannon(s: str) -> float:
    n = len(s)
    return -sum((c / n) * math.log2(c / n) for c in Counter(s).values())


def _looks_random(tok: str) -> bool:
    if _UUID.fullmatch(tok) or _HEX_SHA.fullmatch(tok) or _IDENTIFIER.fullmatch(tok):
        return False
    if "/" in tok:
        segs = [s for s in tok.split("/") if s]
        if all(_PATH_SEGMENT.fullmatch(s) for s in segs):
            return False
    return _shannon(tok) >= _ENTROPY_MIN


def _sub_entropy(m: re.Match[str]) -> str:
    tok = m.group(0)
    return REDACTED if _looks_random(tok) else tok


def _sub_url_creds(m: re.Match[str]) -> str:
    whole = m.group(0)
    at = whole.rfind("@")
    if at < 0:
        return whole
    authority = whole[len(m.group("scheme")) : at].split("/", 1)
    if len(authority) == 2 and _HOST_PORT.fullmatch(authority[0]):
        return whole  # host:port/...@... is a URL path containing '@', not credentials
    return m.group("scheme") + REDACTED + whole[at:]


def _sub_head_pw(m: re.Match[str]) -> str:
    return m.group("head") + REDACTED


def _sub_mysql(m: re.Match[str]) -> str:
    return _MYSQL_P.sub(lambda p: "-p" + REDACTED, m.group(0))


def _sub_auth(m: re.Match[str]) -> str:
    scheme = m.group("scheme")
    return m.group("head") + (scheme + " " if scheme else "") + REDACTED


def _sub_cookie_flag(m: re.Match[str]) -> str:
    val = m.group("val")
    if len(val) >= 2 and val[0] in "\"'" and val[-1] == val[0]:
        return m.group("head") + val[0] + REDACTED + val[0]
    return m.group("head") + REDACTED


def _sub_bearer(m: re.Match[str]) -> str:
    val = m.group("val")
    if val == REDACTED or _PLAIN_WORD.fullmatch(val):
        return m.group(0)
    return m.group("head") + REDACTED


def _sub_flag(m: re.Match[str]) -> str:
    return m.group("flag") + REDACTED


def _redact_key_values(text: str) -> str:
    out: list[str] = []
    pos = 0  # everything before pos is already emitted
    for km in _KV_KEY.finditer(text):
        if km.start() < pos:
            continue
        key = km.group("key")
        if not _SECRET_KEY_WORDS.search(key) or _NOT_SECRET_KEY.search(key):
            continue
        vm = _KV_VALUE.match(text, km.end())
        if vm is None:
            continue
        group = "v1" if vm.group("open") else "v2" if vm.group("open2") else "v3"
        value = vm.group(group)
        if not value or value == REDACTED or value in _TYPE_HINTS:
            continue
        out.append(text[pos : vm.start(group)])
        out.append(REDACTED)
        pos = vm.end(group)
    out.append(text[pos:])
    return "".join(out)


def _split_abs(path: str) -> tuple[str, str, list[str]] | None:
    """Split an absolute path into (kind, anchor, segments); None if not absolute."""
    p = path.strip()
    if re.match(r"[A-Za-z]:[\\/]", p):
        return "drive", p[0].lower(), [s for s in _SEP.split(p[2:]) if s]
    if p.startswith("\\\\") or p.startswith("//"):
        segs = [s for s in _SEP.split(p) if s]
        if not segs:
            return None
        return "unc", segs[0].lower(), segs[1:]
    if p.startswith("/"):
        return "posix", "", [s for s in _SEP.split(p) if s]
    return None


def _same(kind: str, a: str, b: str) -> bool:
    return a == b if kind == "posix" else a.lower() == b.lower()


def _prefix_len(
    target: tuple[str, str, list[str]], prefix: tuple[str, str, list[str]] | None
) -> int | None:
    if prefix is None or target[0] != prefix[0] or target[1] != prefix[1]:
        return None
    tsegs, psegs = target[2], prefix[2]
    if len(psegs) > len(tsegs):
        return None
    if all(_same(target[0], a, b) for a, b in zip(tsegs, psegs, strict=False)):
        return len(psegs)
    return None


def _current_home() -> str:
    try:
        return str(Path.home())
    except (RuntimeError, KeyError, OSError):
        return ""


_Parsed = tuple[str, str, list[str]]


def _home_len(kind: str, anchor: str, segs: list[str], home: _Parsed | None) -> int | None:
    low = [s.lower() for s in segs]
    if kind == "posix":
        if len(segs) >= 2 and segs[0] in ("home", "Users"):
            return 2
        if segs and segs[0] == "root":
            return 1
    elif kind == "drive":
        if len(segs) >= 2 and low[0] == "users":
            return 2
    elif kind == "unc" and anchor in ("wsl$", "wsl.localhost"):
        if len(segs) >= 3 and low[1] == "home":
            return 3
        if len(segs) >= 2 and low[1] == "root":
            return 2
    return _prefix_len((kind, anchor, segs), home)


def _rewrite_path(raw: str, root: _Parsed | None, home: _Parsed | None) -> str:
    parsed = _split_abs(raw)
    if parsed is None:
        return raw
    kind, anchor, segs = parsed
    sep = "\\" if kind != "posix" and "\\" in raw else "/"
    n = _prefix_len(parsed, root)
    if n is not None and root is not None and root[2]:
        rest = segs[n:]
        return sep.join(rest) if rest else "."
    n = _home_len(kind, anchor, segs, home)
    if n is not None:
        rest = segs[n:]
        return "~" + sep + sep.join(rest) if rest else "~"
    return segs[-1] if segs else raw


def _redact_paths(text: str, project_root: str | None) -> str:
    root = _split_abs(project_root) if project_root else None
    home_str = _current_home()  # resolved once per call, not per match
    home = _split_abs(home_str) if home_str else None

    def sub(m: re.Match[str]) -> str:
        raw = m.group(0)
        stripped = raw.rstrip(_PATH_TRAILING)
        return _rewrite_path(stripped, root, home) + raw[len(stripped) :]

    return _ABS_PATH.sub(sub, text)


@lru_cache(maxsize=64)
def _compile_extra(patterns: tuple[str, ...]) -> tuple[re.Pattern[str], ...]:
    compiled: list[re.Pattern[str]] = []
    for p in patterns:
        try:
            compiled.append(re.compile(p))
        except re.error as exc:
            raise ValueError(f"invalid redact extra_patterns entry {p!r}: {exc}") from exc
    return tuple(compiled)


# end of a bare project root: end of text, a non-name char, or trailing dots/dashes that do
# not continue a name ("in /code/acme." -> root; "/code/acme.d", "/code/acme-old" -> siblings)
_ROOT_END = r"(?=$|[^\w.-]|[.-]+(?![\w-]))"


def scrub_root(text: str, root: str | None, name: str) -> str:
    """Replace a literal project ``root`` in ``text``: paths under it become relative and the
    bare root becomes the project ``name``. Siblings sharing the prefix stay intact.

    For roots outside the known path prefixes, which :func:`redact_text` would not shorten
    (single-segment paths, roots followed by punctuation).
    """
    if not root or root not in text:
        return text
    esc = re.escape(root)
    text = re.sub(esc + r"[\\/]+", "", text)
    return re.sub(esc + _ROOT_END, lambda _m: name, text)


def redact_text(
    text: str,
    *,
    project_root: str | None = None,
    extra_patterns: Sequence[str] = (),
    redact_emails: bool = False,
) -> str:
    """Return ``text`` with secrets replaced by ``[REDACTED]`` and absolute paths shortened."""
    for rx in _compile_extra(tuple(extra_patterns)):
        text = rx.sub(REDACTED, text)
    text = _PEM.sub(REDACTED, text)
    for rx in _TOKEN_PATTERNS:
        text = rx.sub(REDACTED, text)
    text = _URL_CREDS.sub(_sub_url_creds, text)
    text = _AUTH_HEADER.sub(_sub_auth, text)
    text = _COOKIE_HEADER.sub(lambda m: m.group("head") + REDACTED, text)
    text = _COOKIE_FLAG.sub(_sub_cookie_flag, text)
    text = _BEARER.sub(_sub_bearer, text)
    text = _USER_PASS_FLAG.sub(_sub_head_pw, text)
    text = _SSHPASS.sub(_sub_head_pw, text)
    text = _MYSQL_CMD.sub(_sub_mysql, text)
    text = _FLAG_SECRET.sub(_sub_flag, text)
    text = _redact_key_values(text)
    text = _CANDIDATE.sub(_sub_entropy, text)
    if redact_emails:
        text = _EMAIL.sub(REDACTED, text)
    return _redact_paths(text, project_root)
