# PyInstaller spec (onedir). Build: uv run pyinstaller packaging/worklens.spec
# Paths are relative to this file (SPECPATH) so it works on Linux and Windows.
from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules

ROOT = Path(SPECPATH).resolve().parent  # noqa: F821 (provided by PyInstaller)
PKG = ROOT / "src" / "worklens"

datas = [
    (str(p), "worklens/report/fonts")
    for p in sorted((PKG / "report" / "fonts").iterdir())
    if p.suffix in {".ttf", ".txt", ".md"}
] + [(str(p), "worklens/digest/prompts") for p in sorted((PKG / "digest" / "prompts").glob("*.j2"))]

hiddenimports = (
    collect_submodules("keyring.backends")
    + collect_submodules("worklens")
    + collect_submodules("mcp")
    + [
        "tzdata",
        "tzlocal",
        "matplotlib.backends.backend_agg",
        "reportlab.pdfbase._fontdata",
        "questionary",
        "prompt_toolkit",
    ]
)

a = Analysis(  # noqa: F821
    [str(PKG / "__main__.py")],
    pathex=[str(ROOT / "src")],
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=["tests", "pytest", "tkinter"],
)
pyz = PYZ(a.pure)  # noqa: F821
exe = EXE(  # noqa: F821
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="worklens",
    console=True,
)
coll = COLLECT(  # noqa: F821
    exe,
    a.binaries,
    a.datas,
    name="worklens",
)
