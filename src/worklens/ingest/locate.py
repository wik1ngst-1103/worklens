"""Locate transcript files on disk."""

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path


def iter_transcript_files(
    projects_dir: Path, modified_after: datetime | None = None
) -> Iterator[Path]:
    """Yield every ``*.jsonl`` below ``projects_dir`` (including subagent dirs).

    Files whose mtime is older than ``modified_after`` are skipped.
    """
    if not projects_dir.is_dir():
        return
    threshold = None
    if modified_after is not None:
        if modified_after.tzinfo is None:
            modified_after = modified_after.replace(tzinfo=UTC)
        threshold = modified_after.timestamp()
    for path in sorted(projects_dir.rglob("*.jsonl")):
        try:
            if not path.is_file():
                continue
            if threshold is not None and path.stat().st_mtime < threshold:
                continue
        except OSError:
            continue
        yield path
