"""FTS5 search over items, with Vietnamese diacritic-insensitive matching."""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime

from worklens.store.repo import _load, _ts

_TOKEN_RE = re.compile(r"\w+", re.UNICODE)
_D_MAP = str.maketrans({"đ": "d", "Đ": "D"})
SNIPPET_LEN = 160


def fold(s: str) -> str:
    """Map characters FTS5's unicode61 does not decompose (đ/Đ); FTS does the rest."""
    return s.translate(_D_MAP)


def tokens(query: str) -> list[str]:
    return _TOKEN_RE.findall(fold(query))


def fts_query(query: str) -> str | None:
    """Safe FTS5 expression: every token quoted, prefix-matched, AND-ed."""
    toks = tokens(query)
    if not toks:
        return None
    return " ".join(f'"{t}"*' for t in toks)


@dataclass(frozen=True)
class SearchHit:
    project: str
    project_id: str
    type: str
    title: str
    snippet: str
    period_start: datetime
    period_end: datetime


def _fold_lower(s: str) -> str:
    import unicodedata

    out = unicodedata.normalize("NFD", fold(s).lower())
    return "".join(c for c in out if not unicodedata.combining(c))


def make_snippet(text: str, toks: list[str], width: int = SNIPPET_LEN) -> str:
    """Window of the ORIGINAL text around the first token match (diacritic-insensitive)."""
    if len(text) <= width:
        return text
    # per-character folding keeps indexes aligned with the original string
    folded = "".join(_fold_lower(c) or c for c in text)
    pos = -1
    if len(folded) == len(text):
        for t in toks:
            p = folded.find(_fold_lower(t))
            if p >= 0 and (pos < 0 or p < pos):
                pos = p
    pos = max(pos, 0)
    start = max(0, pos - width // 4)
    end = min(len(text), start + width)
    start = max(0, end - width)
    snip = text[start:end].strip()
    return ("..." if start > 0 else "") + snip + ("..." if end < len(text) else "")


def search(
    conn: sqlite3.Connection,
    query: str,
    *,
    project: str | None = None,
    type: str | None = None,
    start: datetime | None = None,
    end: datetime | None = None,
    limit: int = 20,
) -> list[SearchHit]:
    expr = fts_query(query)
    if expr is None:
        return []
    sql = [
        "SELECT i.type, i.title, i.body, i.period_start, i.period_end, i.project_id,",
        "       COALESCE(p.name, i.project_id) AS pname",
        "FROM items_fts f",
        "JOIN items i ON i.id = f.item_id",
        "LEFT JOIN projects p ON p.id = i.project_id",
        "WHERE items_fts MATCH ?",
    ]
    args: list[object] = [expr]
    if project is not None:
        sql.append("AND (i.project_id = ? OR p.name = ?)")
        args += [project, project]
    if type is not None:
        sql.append("AND i.type = ?")
        args.append(type)
    if start is not None:
        sql.append("AND i.period_end > ?")
        args.append(_ts(start))
    if end is not None:
        sql.append("AND i.period_start < ?")
        args.append(_ts(end))
    sql.append("ORDER BY bm25(items_fts), i.id LIMIT ?")
    args.append(limit)
    toks = tokens(query)
    hits: list[SearchHit] = []
    for r in conn.execute(" ".join(sql), args):
        hay = r["body"] if r["body"] else r["title"]
        if not any(_fold_lower(t) in _fold_lower(hay) for t in toks):
            hay = r["title"] if r["title"] else hay
        hits.append(
            SearchHit(
                project=r["pname"],
                project_id=r["project_id"],
                type=r["type"],
                title=r["title"],
                snippet=make_snippet(hay, toks),
                period_start=_load(r["period_start"]),
                period_end=_load(r["period_end"]),
            )
        )
    return hits
