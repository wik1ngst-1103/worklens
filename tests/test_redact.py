import random
import re
import string
import time
from pathlib import Path

import pytest

import worklens.redact as redact_mod
from worklens.redact import REDACTED, redact_text

CORPUS = Path(__file__).parent / "fixtures" / "secrets_corpus.txt"

_rng = random.Random(20261201)
ALNUM = string.ascii_letters + string.digits
URLSAFE = ALNUM + "_-"


def _rand(n: int, alphabet: str = ALNUM) -> str:
    return "".join(_rng.choice(alphabet) for _ in range(n))


# Obviously-fake values, assembled at runtime so no token-shaped literal is committed.
FAKE: dict[str, str] = {
    "SK_ANT": "sk-" + "ant-" + "api03-" + _rand(80, URLSAFE),
    "SK": "sk-" + "proj-" + _rand(48),
    "GHP": "gh" + "p_" + _rand(36),
    "GHO": "gh" + "o_" + _rand(36),
    "GITHUB_PAT": "github_" + "pat_" + _rand(22) + "_" + _rand(59),
    "AKIA": "AK" + "IA" + _rand(16, string.ascii_uppercase + string.digits),
    "XOXB": "xo"
    + "xb-"
    + _rand(12, string.digits)
    + "-"
    + _rand(12, string.digits)
    + "-"
    + _rand(24),
    "JWT": "ey"
    + "J"
    + _rand(30, URLSAFE)
    + "."
    + "ey"
    + "J"
    + _rand(60, URLSAFE)
    + "."
    + _rand(43, URLSAFE),
    "TG": "1" + _rand(8, string.digits) + ":" + "AA" + _rand(33, URLSAFE),
    "PASS": "hunter2-not-a-real-pw",
    "PASS2": "letmein-fake-value",
    "HIGH": _rand(40, ALNUM + "+/"),
    # AWS-secret-access-key shape: 40 chars of base64 with '/' inside.
    "AWS_SECRET": _rand(13) + "/" + _rand(7) + "/" + _rand(18),
    "SLASHPW": "abc/def" + "+g==",
}
_PLACEHOLDER = re.compile(r"\{([A-Z0-9_]+)\}")


def _corpus() -> list[tuple[str, str, list[str]]]:
    out = []
    for raw in CORPUS.read_text(encoding="utf-8").splitlines():
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        names = [n for n in _PLACEHOLDER.findall(raw) if n in FAKE]
        assert names, f"corpus line without placeholder: {raw!r}"
        filled = _PLACEHOLDER.sub(lambda m: FAKE.get(m.group(1), m.group(0)), raw)
        out.append((raw, filled, [FAKE[n] for n in names]))
    return out


CORPUS_CASES = _corpus()


@pytest.mark.parametrize(
    ("template", "filled", "secrets"), CORPUS_CASES, ids=[c[0][:50] for c in CORPUS_CASES]
)
def test_corpus_secrets_redacted(template: str, filled: str, secrets: list[str]) -> None:
    out = redact_text(filled)
    for s in secrets:
        assert s not in out, f"{template!r} leaked: {out!r}"
    assert REDACTED in out


def test_redacted_token_is_exact() -> None:
    assert REDACTED == "[REDACTED]"


@pytest.mark.parametrize(
    "secret",
    [
        FAKE["SK_ANT"],
        FAKE["SK"],
        FAKE["GHP"],
        FAKE["GHO"],
        FAKE["GITHUB_PAT"],
        FAKE["AKIA"],
        FAKE["XOXB"],
        FAKE["JWT"],
        FAKE["TG"],
    ],
    ids=["sk-ant", "sk", "ghp", "gho", "github_pat", "akia", "xoxb", "jwt", "telegram"],
)
def test_each_spec_pattern_redacted_standalone(secret: str) -> None:
    out = redact_text(f"value {secret} end")
    assert out == f"value {REDACTED} end"


def test_key_value_keeps_key() -> None:
    assert redact_text("password=hunter2") == "password=[REDACTED]"
    assert redact_text("token: abc123") == "token: [REDACTED]"
    assert redact_text('{"password": "x y z"}') == '{"password": "[REDACTED]"}'
    assert redact_text("SECRET_KEY='abc'") == "SECRET_KEY='[REDACTED]'"


def test_url_credentials_redacted() -> None:
    assert redact_text("postgres://u:p@h/db") == "postgres://[REDACTED]@h/db"
    out = redact_text("redis://admin:p@ss:w0rd@cache:6379/0")
    assert out == "redis://[REDACTED]@cache:6379/0"


def test_authorization_header_keeps_scheme() -> None:
    assert redact_text("Authorization: Bearer abc.def") == "Authorization: Bearer [REDACTED]"


def test_pem_block_redacted() -> None:
    body = "\n".join(_rand(64, ALNUM + "+/") for _ in range(5))
    pem = "-----BEGIN " + "RSA PRIVATE KEY-----\n" + body + "\n-----END " + "RSA PRIVATE KEY-----"
    out = redact_text(f"key:\n{pem}\nafter")
    assert "PRIVATE KEY" not in out
    for line in body.splitlines():
        assert line not in out
    assert out == f"key:\n{REDACTED}\nafter"


def test_pgp_private_key_block_redacted() -> None:
    body = "\n".join(_rand(64, ALNUM + "+/") for _ in range(4))
    head = "-----BEGIN " + "PGP PRIVATE KEY BLOCK-----"
    tail = "-----END " + "PGP PRIVATE KEY BLOCK-----"
    pgp = head + "\nVersion: GnuPG v2\nComment: fake-test-key\n\n" + body + "\n=abcd\n" + tail
    out = redact_text(f"key:\n{pgp}\nafter")
    assert out == f"key:\n{REDACTED}\nafter"


def test_encrypted_pem_headers_redacted() -> None:
    body = "\n".join(_rand(64, ALNUM + "+/") for _ in range(3))
    pem = (
        "-----BEGIN " + "RSA PRIVATE KEY-----\nProc-Type: 4,ENCRYPTED\n"
        "DEK-Info: AES-128-CBC,0123456789ABCDEF\n\n" + body + "\n-----END " + "RSA PRIVATE KEY-----"
    )
    assert redact_text(pem + " done") == REDACTED + " done"


def test_base64_with_slashes_redacted() -> None:
    aws_doc = "wJalrXUtnFEMI" + "/K7MDENG/" + "bPxRfiCY" + "EXAMPLEKEY"
    assert redact_text(f"the key {aws_doc} ok") == f"the key {REDACTED} ok"
    mixed = "AbCdEfGhIjKlMnOpQrStUvWxYz012345" + "/abcdEFGH"
    assert redact_text(f"x {mixed} y") == f"x {REDACTED} y"


def test_bash_credential_flags() -> None:
    assert redact_text("curl -u admin:pw1 https://x.io") == "curl -u admin:[REDACTED] https://x.io"
    assert redact_text("curl --user admin:pw1 x") == "curl --user admin:[REDACTED] x"
    assert redact_text("mysql -u root -ps3cret db") == "mysql -u root -p[REDACTED] db"
    assert redact_text("sshpass -p pw1 ssh host") == "sshpass -p [REDACTED] ssh host"
    assert redact_text("ssh -p 2222 host && ls -p") == "ssh -p 2222 host && ls -p"


def test_url_password_with_slash() -> None:
    out = redact_text("postgres://u:" + "abc/def" + "+g==@db/app")
    assert out == "postgres://[REDACTED]@db/app"
    out = redact_text('{"url": "postgres://u:p@db/app", "mail": "a@b.com"}')
    assert out == '{"url": "postgres://[REDACTED]@db/app", "mail": "a@b.com"}'
    text = "GET https://registry.example.org:443/@types/node"
    assert redact_text(text) == text


def test_truncated_pem_block_redacted() -> None:
    body = "\n".join(_rand(64, ALNUM + "+/") for _ in range(3))
    pem = "-----BEGIN " + "OPENSSH PRIVATE KEY-----\n" + body
    out = redact_text(pem)
    for line in body.splitlines():
        assert line not in out


def test_telegram_token() -> None:
    tok = "123456789" + ":" + "AA" + "b" * 10 + _rand(23, URLSAFE)
    assert redact_text(f"bot{tok}/getMe") == f"bot{REDACTED}/getMe"


def test_high_entropy_32_chars_redacted() -> None:
    tok = _rand(32, ALNUM)
    assert redact_text(f"see {tok} here") == f"see {REDACTED} here"


def test_high_entropy_short_not_redacted() -> None:
    tok = _rand(20, ALNUM)
    assert redact_text(f"see {tok} here") == f"see {tok} here"


@pytest.mark.parametrize(
    "text",
    [
        "def calculate_total(items):\n    return sum(i.price for i in items)",
        "session 3f1c2a9e-8b7d-4c6e-9f0a-1b2c3d4e5f60 resumed",
        "commit 9fceb02d0ae598e95dc970b74767f19372d61af8 and abc1234",
        "sha256 e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
        "test_brief_redacts_secrets_in_commands_with_long_name passed",
        "class AbstractSingletonProxyFactoryBeanConfiguration: pass",
        "npm i @typescript-eslint/eslint-plugin-react-hooks eslint-config-prettier",
        "import x from 'node_modules/@types/react/index'",
        "padding AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA== ok",
        "Hôm nay mình đã sửa lỗi đăng nhập và viết thêm kiểm thử cho mô-đun báo cáo.",
        "GET /api/v1/users/42/orders returned 200",
        "see https://example.com/home/docs/Users/guide.html for details",
        "src/components/ProductList/ProductListItem/ProductListItemPrice.tsx",
        "max_tokens=4096 temperature=0.2",
        "def login(password: str) -> bool:",
    ],
)
def test_normal_code_not_mangled(text: str) -> None:
    assert redact_text(text) == text


def test_long_snake_case_identifier_not_redacted() -> None:
    ident = "test_brief_redacts_secrets_in_commands_with_long_name"
    assert redact_text(ident) == ident
    scream = "WORKLENS_DEFAULT_REPORT_LANGUAGE_FALLBACK_SETTING"
    assert redact_text(scream) == scream


def test_paths_relativized_posix() -> None:
    root = "/home/alice/work/shop-api"
    assert redact_text("edit /home/alice/work/shop-api/src/app.py", project_root=root) == (
        "edit src/app.py"
    )
    assert redact_text("cd /home/alice/work/shop-api", project_root=root) == "cd ."
    assert redact_text("open /home/alice/notes/todo.md") == "open ~/notes/todo.md"
    assert redact_text("open /Users/alice/Desktop/a.png") == "open ~/Desktop/a.png"
    assert redact_text("cat /etc/nginx/nginx.conf") == "cat nginx.conf"
    assert redact_text("run /opt/tools/bin/run.sh now") == "run run.sh now"
    assert redact_text("at /mnt/data/proj/x.py:42.") == "at x.py:42."


def test_paths_home_does_not_expose_username() -> None:
    out = redact_text("cd /home/alice and C:\\Users\\alice")
    assert "alice" not in out
    assert out == "cd ~ and ~"


def test_paths_relativized_windows() -> None:
    root = "c:\\users\\alice\\proj"
    out = redact_text("edit C:\\Users\\alice\\proj\\src\\a.py", project_root=root)
    assert out == "edit src\\a.py"
    assert redact_text("edit C:\\Users\\alice\\proj\\src\\a.py") == "edit ~\\proj\\src\\a.py"
    assert redact_text("open D:/Users/alice/x.py") == "open ~/x.py"
    assert redact_text("tool E:\\tools\\bin\\run.exe") == "tool run.exe"
    out = redact_text("cp C:/Users/alice/proj/a.txt .", project_root="C:\\Users\\alice\\proj")
    assert out == "cp a.txt ."


def test_paths_username_with_spaces() -> None:
    out = redact_text("edit C:\\Users\\John Doe\\proj\\a.py")
    assert out == "edit ~\\proj\\a.py"
    out = redact_text(
        "edit C:\\Users\\John Doe\\proj\\a.py", project_root="C:\\Users\\John Doe\\proj"
    )
    assert out == "edit a.py"
    assert redact_text("open /Users/Jane Q Smith/notes/x.md") == "open ~/notes/x.md"
    out = redact_text("ls /home/John Doe/proj/src/a.py", project_root="/home/John Doe/proj")
    assert out == "ls src/a.py"
    # prose after a single-word user path is not swallowed
    assert redact_text("cd /home/alice and C:\\Users\\bob") == "cd ~ and ~"


def test_paths_wsl_unc_home() -> None:
    out = redact_text("open \\\\wsl$\\Ubuntu\\home\\alice\\notes\\todo.md")
    assert out == "open ~\\notes\\todo.md"
    assert redact_text("\\\\fileserver\\share\\docs\\plan.docx") == "plan.docx"


def test_paths_current_home(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(redact_mod, "_current_home", lambda: "/srv/homes/bob")
    assert redact_text("ls /srv/homes/bob/code/a.py") == "ls ~/code/a.py"


def test_file_url_path_rewritten() -> None:
    out = redact_text("file:///home/alice/proj/index.html")
    assert "alice" not in out


def test_url_paths_untouched() -> None:
    text = "fetch https://cdn.example.com/var/opt/home/x.js and /api/v1/users"
    assert redact_text(text) == text


def test_secret_inside_path_or_url_caught() -> None:
    ghp = FAKE["GHP"]
    out = redact_text(f"cat /tmp/{ghp}/creds.txt")
    assert ghp not in out
    out = redact_text(f"https://user:{FAKE['PASS']}@example.com/home/alice")
    assert FAKE["PASS"] not in out


def test_extra_patterns() -> None:
    out = redact_text("ticket ACME-INTERNAL-7731 open", extra_patterns=[r"ACME-INTERNAL-\d+"])
    assert out == "ticket [REDACTED] open"


def test_invalid_extra_pattern_raises() -> None:
    with pytest.raises(ValueError, match=r"\(unclosed"):
        redact_text("x", extra_patterns=["(unclosed"])


def test_emails_optional() -> None:
    text = "contact dev.team+ops@example.co.uk"
    assert redact_text(text) == text
    assert redact_text(text, redact_emails=True) == "contact [REDACTED]"


def test_idempotent() -> None:
    samples = [filled for _, filled, _ in CORPUS_CASES] + [
        "edit /home/alice/work/shop-api/src/app.py",
        "edit C:\\Users\\alice\\proj\\src\\a.py",
        "open \\\\wsl$\\Ubuntu\\home\\alice\\notes\\todo.md",
        "cat /etc/nginx/nginx.conf",
        "contact dev@example.com",
    ]
    for s in samples:
        for kwargs in ({}, {"project_root": "/home/alice/work/shop-api", "redact_emails": True}):
            once = redact_text(s, **kwargs)  # type: ignore[arg-type]
            assert redact_text(once, **kwargs) == once, s  # type: ignore[arg-type]


def test_large_input_fast() -> None:
    chunk = "\n".join(filled for _, filled, _ in CORPUS_CASES)
    chunk += "\nnormal prose with /home/alice/x.py and words " + "a" * 500 + " tokentoken" * 50
    big = (chunk + "\n") * (200_000 // len(chunk) + 1)
    start = time.perf_counter()
    out = redact_text(big, project_root="/home/alice")
    assert time.perf_counter() - start < 1.0
    assert FAKE["SK_ANT"] not in out
    pathological_inputs = (
        "a" * 200_000,
        "token" * 40_000,
        "/home/" * 30_000,
        "x=" * 100_000,
        ("-----BEGIN " + "PRIVATE KEY-----x") * 7_000,
        "a://b:" * 33_000,
        "mysql -p" * 25_000,
        "C:\\Users\\a b " * 15_000,
        "/home/a b c d e " * 12_000,
    )
    for pathological in pathological_inputs:
        start = time.perf_counter()
        redact_text(pathological)
        assert time.perf_counter() - start < 1.0, pathological[:10]


# Tool summaries are cut to 300 chars before redaction, so a secret can arrive truncated.
_TRUNCATED = [
    ("sk-" + "ant-api03-Ab3x", "Ab3x"),
    ("Bearer " + "sk-" + "ant-api03-Ab3x", "Ab3x"),
    ("curl -H 'Authorization: Bearer " + "sk-" + "ant-a", "ant-a"),
    ("key " + "sk-" + "proj-Ab3xQ9zL", "Ab3xQ9zL"),
    ("gh" + "p_Ab3xQ9", "Ab3xQ9"),
    ("git push https://" + "github_" + "pat_11ABCD", "11ABCD"),
    ("xox" + "b-1234-56", "1234-56"),
    ("AWS " + "AKIA" + "IOSF", "IOSF"),
    ("Bearer " + "abc123def456", "abc123def456"),
]


@pytest.mark.parametrize(("text", "tail"), _TRUNCATED)
def test_truncated_token_prefixes_redacted(text: str, tail: str) -> None:
    out = redact_text(text)
    assert tail not in out and REDACTED in out, out
    assert redact_text(out) == out


@pytest.mark.parametrize(
    "text",
    [
        "Bearer tokens are sent in the Authorization header",
        "use the Bearer scheme",
        "risk-assessment and task-runner-config",
        "ASIAN market report",
        "ghost_town and github_actions",
    ],
)
def test_truncation_patterns_no_false_positives(text: str) -> None:
    assert redact_text(text) == text


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("worked in /code/acme.", "worked in acme."),
        ("worked in /code/acme...", "worked in acme..."),
        ("cd /code/acme-", "cd acme-"),
        ("see /code/acme/src/a.py", "see src/a.py"),
        ("repo /code/acme, done", "repo acme, done"),
        ("path=/code/acme;", "path=acme;"),
        ("/code/acme", "acme"),
        ("(/code/acme)", "(acme)"),
        ("cd /code/acme-old && ls", "cd /code/acme-old && ls"),
        ("ls /code/acme.d/conf", "ls /code/acme.d/conf"),
        ("ls /code/acmexyz", "ls /code/acmexyz"),
        ("ls /code/acme_2", "ls /code/acme_2"),
    ],
)
def test_scrub_root_boundaries(text: str, expected: str) -> None:
    from worklens.redact import scrub_root

    assert scrub_root(text, "/code/acme", "acme") == expected


def test_scrub_root_windows_and_backslash_name() -> None:
    from worklens.redact import scrub_root

    assert scrub_root("C:\\code\\acme. x", "C:\\code\\acme", "a\\b") == "a\\b. x"
    assert scrub_root("C:\\code\\acme\\src\\m.py", "C:\\code\\acme", "acme") == "src\\m.py"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            'curl -H "Cookie: sessionid=abc123; csrftoken=xyz789" https://x.io',
            'curl -H "Cookie: [REDACTED]" https://x.io',
        ),
        ("Set-Cookie: sid=31d4d96e407aad42; Path=/; HttpOnly", "Set-Cookie: [REDACTED]"),
        ('{"cookie": "session=s3cr3t"}', '{"cookie": "[REDACTED]"}'),
        ("curl --cookie 'sid=abc; theme=dark' x", "curl --cookie '[REDACTED]' x"),
        ("curl --cookie=sid=abc x", "curl --cookie=[REDACTED] x"),
    ],
)
def test_cookie_headers_redacted(text: str, expected: str) -> None:
    out = redact_text(text)
    assert out == expected
    assert redact_text(out) == out


@pytest.mark.parametrize(
    "text",
    [
        "Cookie consent banner fixed",
        "the Set-Cookie header sets cookies",
        "read cookies from document.cookie in the browser",
    ],
)
def test_cookie_prose_untouched(text: str) -> None:
    assert redact_text(text) == text
