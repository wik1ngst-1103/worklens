"""Charts rendered to PNG with matplotlib's Agg canvas (no GUI backend, no pyplot state)."""

from __future__ import annotations

import io

from matplotlib import rc_context
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure

from worklens.periods import Lang
from worklens.report._fonts import register_matplotlib
from worklens.report.i18n import fmt_hours, t

MAX_BARS = 10
ACCENT = "#2F5D8A"
OTHER = "#9AA5B1"
TEXT = "#2B2F36"
MUTED = "#6B7280"
GRID = "#E5E7EB"


def chart_rows(rows: list[tuple[str, float]], lang: Lang) -> list[tuple[str, float]]:
    """Sort by hours (desc, then name); beyond the top 10 fold into "Khác"/"Other"."""
    ordered = sorted(rows, key=lambda r: (-r[1], r[0].casefold()))
    if len(ordered) <= MAX_BARS:
        return ordered
    rest = sum(h for _, h in ordered[MAX_BARS:])
    return [*ordered[:MAX_BARS], (t("chart.other", lang), rest)]


def hours_by_project_png(rows: list[tuple[str, float]], lang: Lang) -> bytes:
    """Horizontal bar chart of hours per project (largest on top), value labels ``~X,5``."""
    data = chart_rows(rows, lang)
    family = register_matplotlib()
    n = max(len(data), 1)
    # text.parse_math off: labels are project names (plain text); a '$' would otherwise
    # start matplotlib mathtext and can abort report generation
    with rc_context(
        {
            "font.family": family,
            "font.size": 9,
            "svg.hashsalt": "worklens",
            "text.parse_math": False,
        }
    ):
        fig = Figure(figsize=(6.6, 0.9 + 0.38 * n), dpi=200)
        FigureCanvasAgg(fig)
        ax = fig.add_subplot(1, 1, 1)
        labels = [_truncate(name) for name, _ in data]
        values = [h for _, h in data]
        ys = list(range(len(data)))[::-1]
        colors = [OTHER if i == MAX_BARS else ACCENT for i in range(len(data))]
        ax.barh(ys, values, height=0.55, color=colors, zorder=2)
        top = max(values, default=0.0) or 1.0
        for y, v in zip(ys, values, strict=True):
            ax.text(
                v + top * 0.01,
                y,
                fmt_hours(v, lang, unit=False),
                va="center",
                ha="left",
                color=TEXT,
                fontsize=8.5,
            )
        ax.set_yticks(ys, labels)
        ax.set_xlim(0, top * 1.12)
        ax.set_ylim(-0.6, len(data) - 0.4)
        ax.set_xlabel(t("chart.xlabel", lang), color=MUTED, fontsize=8.5)
        ax.tick_params(axis="y", length=0, colors=TEXT, labelsize=9)
        ax.tick_params(axis="x", colors=MUTED, labelsize=8, length=0)
        ax.grid(axis="x", color=GRID, linewidth=0.6, zorder=0)
        for side in ("top", "right", "left"):
            ax.spines[side].set_visible(False)
        ax.spines["bottom"].set_color(GRID)
        fig.tight_layout(pad=0.4)
        buf = io.BytesIO()
        fig.savefig(buf, format="png", metadata={"Software": None}, facecolor="white")
    return buf.getvalue()


def _truncate(name: str, limit: int = 32) -> str:
    return name if len(name) <= limit else name[: limit - 1] + "…"
