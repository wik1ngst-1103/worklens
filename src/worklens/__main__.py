"""``python -m worklens`` (used by the OS schedulers when no entry point is on PATH)."""

from worklens.cli import app

if __name__ == "__main__":
    app(prog_name="worklens")
