import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SITE = ROOT / "site"
ALLOWED_HOSTS = ("https://github.com/", "https://pypi.org/")


def _html() -> str:
    return (SITE / "index.html").read_text(encoding="utf-8")


def _site_text_files() -> list[Path]:
    return [p for p in SITE.rglob("*") if p.suffix in {".html", ".css", ".js"}]


def test_site_files_exist() -> None:
    for name in (
        "index.html",
        "styles.css",
        "tokens.css",
        "base.css",
        "main.js",
        "assets/favicon.svg",
        "assets/report-page1.webp",
        "assets/report-page2.webp",
        "assets/sample-report.pdf",
        "assets/fonts/noto-sans-regular.woff2",
        "assets/fonts/noto-sans-bold.woff2",
        "assets/fonts/OFL.txt",
    ):
        assert (SITE / name).is_file(), name


def test_hero_in_both_languages() -> None:
    html = _html()
    assert "Báo cáo công việc Claude Code tự động gửi Telegram mỗi tuần" in html
    assert "Claude Code work reports, sent to Telegram every week" in html


def test_language_toggle_and_install_tabs() -> None:
    html = _html()
    assert 'id="lang-toggle"' in html
    assert 'data-set-lang="en"' in html and 'data-set-lang="vi"' in html
    assert 'role="tablist"' in html
    assert html.count('role="tab"') == 2
    assert html.count('role="tabpanel"') == 2
    js = (SITE / "main.js").read_text(encoding="utf-8")
    assert "localStorage" in js and "navigator.language" in html + js


def test_footer_links_and_disclaimer() -> None:
    html = _html()
    footer = html[html.index("<footer") :]
    assert "Not affiliated with Anthropic" in footer
    assert "https://github.com/wik1ngst-1103/worklens" in footer
    assert "https://pypi.org/project/worklens/" in footer
    assert "LICENSE" in footer


def test_meta_and_favicon() -> None:
    html = _html()
    assert '<meta name="description"' in html
    assert 'property="og:title"' in html
    assert 'rel="icon"' in html


def test_no_external_scripts_styles_or_fonts() -> None:
    html = _html()
    for tag in re.findall(r"<(?:script|link|img|source|iframe)\b[^>]*>", html):
        for url in re.findall(r'(?:src|href)="([^"]+)"', tag):
            assert not url.startswith(("http://", "https://", "//")), tag
    for path in _site_text_files():
        text = path.read_text(encoding="utf-8")
        for url in re.findall(r"""url\(\s*['"]?([^'")]+)""", text):
            assert not url.startswith(("http://", "https://", "//")), (path, url)
        assert '@import url("http' not in text
        assert "fonts.googleapis" not in text
    for url in re.findall(r'href="(https?://[^"]+)"', html):
        assert url.startswith(ALLOWED_HOSTS), url


def test_pages_workflow() -> None:
    wf = (ROOT / ".github" / "workflows" / "pages.yml").read_text(encoding="utf-8")
    for needle in (
        "workflow_dispatch",
        "site/**",
        "pages: write",
        "id-token: write",
        "actions/configure-pages",
        "actions/upload-pages-artifact",
        "path: site",
        "actions/deploy-pages",
        "group: pages",
    ):
        assert needle in wf, needle


def test_site_sample_pdf_matches_example() -> None:
    site_pdf = (SITE / "assets" / "sample-report.pdf").read_bytes()
    example_pdf = (ROOT / "examples" / "sample-report.pdf").read_bytes()
    assert site_pdf == example_pdf, (
        "site/assets/sample-report.pdf is out of date; copy examples/sample-report.pdf"
    )


def test_localized_attributes_have_vietnamese() -> None:
    html = _html()
    for tag in re.findall(r"<img\b[^>]*>", html):
        alt = re.search(r'\balt="([^"]*)"', tag)
        if alt and alt.group(1):
            assert "data-alt-vi=" in tag, tag
    for tag in re.findall(r"<[a-z]+\b[^>]*\baria-label=\"[^\"]*\"[^>]*>", html):
        if 'aria-label="WorkLens"' in tag or "Ngôn ngữ" in tag:
            continue
        assert "data-aria-label-vi=" in tag, tag
