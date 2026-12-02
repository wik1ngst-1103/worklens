"""Render :class:`ReportData` to an A4 PDF (spec §6.10 items 1-9).

Every string drawn passes :func:`redact_text` (defense in depth, with the user's redact
options), has the known project roots scrubbed, and is XML-escaped before it reaches
ReportLab's Paragraph markup, so LLM/brief text can neither leak secrets/paths nor inject
markup.
"""

from __future__ import annotations

import io
import re
from collections.abc import Sequence
from datetime import timedelta
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import (
    CondPageBreak,
    Flowable,
    Image,
    KeepTogether,
    ListFlowable,
    ListItem,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from worklens.periods import Lang
from worklens.redact import redact_text
from worklens.report._fonts import FACES, register_reportlab
from worklens.report.charts import hours_by_project_png
from worklens.report.i18n import fmt_date, fmt_hours, t
from worklens.report.model import ProjectSection, ReportData

PAGE_W, PAGE_H = A4
MARGIN_X = 18 * mm
MARGIN_TOP = 18 * mm
MARGIN_BOTTOM = 20 * mm
FRAME_PAD = 6  # SimpleDocTemplate's default frame padding
CONTENT_W = PAGE_W - 2 * MARGIN_X - 2 * FRAME_PAD

TEXT = colors.HexColor("#2B2F36")
MUTED = colors.HexColor("#6B7280")
ACCENT = colors.HexColor("#2F5D8A")
RULE = colors.HexColor("#D9DEE5")
HEADER_BG = colors.HexColor("#EEF2F6")
NOTE_BG = colors.HexColor("#FFF7E6")
NOTE_BORDER = colors.HexColor("#E8C77A")

_ONE_DAY = timedelta(days=1)
MAX_CELL_CHARS = 800

REGULAR, BOLD, ITALIC = FACES["regular"][0], FACES["bold"][0], FACES["italic"][0]


# --- text hygiene --------------------------------------------------------------------------


class _Clean:
    """Redact + scrub project roots + XML-escape for Paragraph markup."""

    def __init__(self, data: ReportData) -> None:
        self._opts = data.redact
        roots = {
            p.ref.id: p.ref.name
            for p in data.projects
            if p.ref.id and not p.ref.id.startswith("alias:")
        }
        # longest first so nested roots are replaced by the most specific project
        self._roots = sorted(roots.items(), key=lambda kv: -len(kv[0]))

    def text(self, s: str) -> str:
        for root, name in self._roots:
            if root in s:
                esc = re.escape(root)
                s = re.sub(esc + r"[\\/]+", "", s)
                s = re.sub(esc + r"(?=$|[^\w.-])", name.replace("\\", "\\\\"), s)
        return redact_text(
            s, extra_patterns=self._opts.extra_patterns, redact_emails=self._opts.redact_emails
        )

    def __call__(self, s: str) -> str:
        """Clean + escape, never truncated (for paragraphs, which split across pages)."""
        return escape(self.text(s))

    def cell(self, s: str) -> str:
        """Clean + escape for a table cell, capped at ``MAX_CELL_CHARS``: a table row cannot
        split across pages, so an over-long LLM field would otherwise abort the layout."""
        s = self.text(s)
        if len(s) > MAX_CELL_CHARS:
            s = s[: MAX_CELL_CHARS - 1].rstrip() + "…"
        return escape(s)


# --- styles --------------------------------------------------------------------------------


def _styles() -> dict[str, ParagraphStyle]:
    base = ParagraphStyle(
        "base", fontName=REGULAR, fontSize=9.5, leading=13.5, textColor=TEXT, alignment=TA_LEFT
    )

    def s(name: str, **kw: Any) -> ParagraphStyle:
        return ParagraphStyle(name, parent=base, **kw)

    return {
        "body": base,
        "title": s("title", fontName=BOLD, fontSize=19, leading=24, spaceAfter=4),
        "meta": s("meta", fontSize=9, leading=13, textColor=MUTED),
        "project_meta": s("project_meta", fontSize=9, leading=13, textColor=MUTED, keepWithNext=1),
        "h2": s(
            "h2",
            fontName=BOLD,
            fontSize=13,
            leading=17,
            textColor=ACCENT,
            spaceBefore=14,
            spaceAfter=6,
            keepWithNext=1,
        ),
        "h3": s(
            "h3",
            fontName=BOLD,
            fontSize=11,
            leading=15,
            spaceBefore=10,
            spaceAfter=2,
            keepWithNext=1,
        ),
        "h4": s(
            "h4",
            fontName=BOLD,
            fontSize=9.5,
            leading=13,
            spaceBefore=6,
            spaceAfter=3,
            keepWithNext=1,
        ),
        "small": s("small", fontSize=8.5, leading=11.5, textColor=MUTED),
        "cell": s("cell", fontSize=8.5, leading=11.5),
        "cell_head": s("cell_head", fontName=BOLD, fontSize=8.5, leading=11.5),
        "kpi_value": s("kpi_value", fontName=BOLD, fontSize=15, leading=19, textColor=ACCENT),
        "kpi_label": s("kpi_label", fontSize=8.5, leading=11, textColor=MUTED),
        "note": s("note", fontSize=9, leading=12.5),
    }


# --- building blocks -----------------------------------------------------------------------


def _table(
    header: Sequence[str],
    rows: Sequence[Sequence[str]],
    widths: Sequence[float],
    st: dict[str, ParagraphStyle],
) -> Table:
    """Table with Paragraph cells (wrapping) and a shaded, repeating header row.

    ``header`` and ``rows`` must already be escaped markup.
    """
    data = [[Paragraph(h, st["cell_head"]) for h in header]]
    data += [[Paragraph(c, st["cell"]) for c in r] for r in rows]
    tbl = Table(data, colWidths=[w * CONTENT_W for w in widths], repeatRows=1)
    tbl.setStyle(
        TableStyle(
            [
                ("FONTNAME", (0, 0), (-1, -1), REGULAR),
                ("BACKGROUND", (0, 0), (-1, 0), HEADER_BG),
                ("LINEBELOW", (0, 0), (-1, 0), 0.6, RULE),
                ("LINEBELOW", (0, 1), (-1, -1), 0.4, RULE),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 5),
                ("RIGHTPADDING", (0, 0), (-1, -1), 5),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ]
        )
    )
    return tbl


def _bullets(items: Sequence[str], st: dict[str, ParagraphStyle]) -> ListFlowable:
    return ListFlowable(
        [ListItem(Paragraph(i, st["body"]), leftIndent=12) for i in items],
        bulletType="bullet",
        bulletFontName=REGULAR,
        bulletFontSize=10,
        bulletColor=MUTED,
        leftIndent=12,
        start="•",
    )


def _note_box(markup: str, st: dict[str, ParagraphStyle]) -> Table:
    tbl = Table([[Paragraph(markup, st["note"])]], colWidths=[CONTENT_W])
    tbl.setStyle(
        TableStyle(
            [
                ("FONTNAME", (0, 0), (-1, -1), REGULAR),
                ("BACKGROUND", (0, 0), (-1, -1), NOTE_BG),
                ("LINEBEFORE", (0, 0), (0, -1), 2.5, NOTE_BORDER),
                ("LEFTPADDING", (0, 0), (-1, -1), 8),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ]
        )
    )
    return tbl


def _kpis(data: ReportData, st: dict[str, ParagraphStyle]) -> Table:
    lang = data.lang
    cells = [
        (str(data.totals.projects), t("kpi.projects", lang)),
        (str(data.totals.sessions), t("kpi.sessions", lang)),
        (fmt_hours(data.totals.hours, lang), t("kpi.hours", lang)),
    ]
    row = [
        [Paragraph(escape(v), st["kpi_value"]), Paragraph(escape(k), st["kpi_label"])]
        for v, k in cells
    ]
    gap = 4 * mm
    w = (CONTENT_W - 2 * gap) / 3
    inner = [Table([[v], [k]], colWidths=[w]) for v, k in row]
    for tb in inner:
        tb.setStyle(
            TableStyle(
                [
                    ("FONTNAME", (0, 0), (-1, -1), REGULAR),
                    ("BACKGROUND", (0, 0), (-1, -1), HEADER_BG),
                    ("LEFTPADDING", (0, 0), (-1, -1), 9),
                    ("TOPPADDING", (0, 0), (0, 0), 7),
                    ("BOTTOMPADDING", (0, -1), (-1, -1), 7),
                ]
            )
        )
    outer = Table([[inner[0], "", inner[1], "", inner[2]]], colWidths=[w, gap, w, gap, w])
    outer.setStyle(
        TableStyle(
            [
                ("FONTNAME", (0, 0), (-1, -1), REGULAR),
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("RIGHTPADDING", (0, 0), (-1, -1), 0),
            ]
        )
    )
    return outer


class _Rule(Flowable):
    def __init__(self, color: colors.Color = ACCENT, width: float = 1.2) -> None:
        super().__init__()
        self.color, self.line_w = color, width

    def wrap(self, aw: float, ah: float) -> tuple[float, float]:
        self._aw = aw
        return aw, self.line_w + 2

    def draw(self) -> None:
        self.canv.setStrokeColor(self.color)
        self.canv.setLineWidth(self.line_w)
        self.canv.line(0, 1, self._aw, 1)


# --- page furniture ------------------------------------------------------------------------


def _numbered_canvas(lang: Lang, note: str) -> type[Canvas]:
    """Canvas that draws "page X/N" + the estimate note once the page count is known."""

    class NumberedCanvas(Canvas):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            self._saved: list[dict[str, Any]] = []

        def showPage(self) -> None:  # noqa: N802 (ReportLab API)
            self._saved.append(dict(self.__dict__))
            self._startPage()

        def save(self) -> None:
            total = len(self._saved)
            for state in self._saved:
                self.__dict__.update(state)
                self._footer(total)
                super().showPage()
            super().save()

        def _footer(self, total: int) -> None:
            self.saveState()
            self.setStrokeColor(RULE)
            self.setLineWidth(0.5)
            y = MARGIN_BOTTOM - 8 * mm
            self.line(MARGIN_X + FRAME_PAD, y + 4 * mm, PAGE_W - MARGIN_X - FRAME_PAD, y + 4 * mm)
            self.setFillColor(MUTED)
            self.setFont(ITALIC, 7.5)
            self.drawString(MARGIN_X + FRAME_PAD, y, note)
            self.setFont(REGULAR, 7.5)
            page = t("footer.page", lang).format(page=self._pageNumber, total=total)
            self.drawRightString(PAGE_W - MARGIN_X - FRAME_PAD, y, page)
            self.restoreState()

    return NumberedCanvas


# --- sections ------------------------------------------------------------------------------


def _sections(data: ReportData, st: dict[str, ParagraphStyle]) -> list[Flowable]:
    lang = data.lang
    c = _Clean(data)
    out: list[Flowable] = []
    num = 0

    def heading(key: str) -> None:
        nonlocal num
        num += 1
        out.append(CondPageBreak(40 * mm))
        out.append(Paragraph(f"{num}. {escape(t(key, lang))}", st["h2"]))

    def para(markup: str, style: str = "body") -> None:
        out.append(Paragraph(markup, st[style]))

    def items_or_none(items: Sequence[str]) -> None:
        if items:
            out.append(_bullets([c(i) for i in items], st))
        else:
            para(escape(t("empty.items", lang)), "small")

    # 1. title block
    period = data.period
    label = period.label(lang)
    first = period.start.date()
    last = (period.end - _ONE_DAY).date()
    para(f"{escape(t('title', lang))} · {escape(label)}", "title")
    meta = [f"{escape(t('meta.period', lang))}: {fmt_date(first, lang)} – {fmt_date(last, lang)}"]
    if data.author.strip():
        meta.append(f"{escape(t('meta.author', lang))}: {c(data.author)}")
    meta.append(f"{escape(t('meta.generated', lang))}: {fmt_date(data.generated_at, lang)}")
    para(" &nbsp;·&nbsp; ".join(meta), "meta")
    out.append(Spacer(1, 3 * mm))
    out.append(_Rule())
    if data.data_since is not None:
        since = data.data_since.astimezone(period.start.tzinfo)
        out.append(Spacer(1, 3 * mm))
        out.append(_note_box(escape(t("data_since", lang).format(date=fmt_date(since, lang))), st))

    # 2. executive summary
    heading("section.summary")
    out.append(_kpis(data, st))
    out.append(Spacer(1, 3 * mm))
    if not data.projects:
        para(escape(t("empty.period", lang)))
    elif data.summary is not None and data.summary.executive_summary.strip():
        for chunk in data.summary.executive_summary.split("\n\n"):
            if chunk.strip():
                para(c(chunk.strip()))
    else:
        para(escape(t("summary.no_llm" if not data.llm else "summary.no_digest", lang)), "small")

    if data.projects:
        # 3. time allocation
        heading("section.time")
        png = hours_by_project_png([(c.text(p.ref.name), p.hours) for p in data.projects], lang)
        img = Image(io.BytesIO(png))
        scale = CONTENT_W / img.imageWidth
        img.drawWidth, img.drawHeight = CONTENT_W, img.imageHeight * scale
        out.append(img)

        # 4. per-project details
        heading("section.projects")
        for p in data.projects:
            out.extend(_project(p, data, c, st))

    # 5. techniques
    heading("section.techniques")
    if data.techniques:
        rows = [
            [c.cell(r.name), c.cell("; ".join(r.where)), c.cell(r.purpose)] for r in data.techniques
        ]
        out.append(
            _table(
                [escape(t(k, lang)) for k in ("col.technique", "col.where", "col.purpose")],
                rows,
                (0.22, 0.42, 0.36),
                st,
            )
        )
    else:
        para(escape(t("empty.items", lang)), "small")

    # 6. research (hidden when empty)
    if data.research:
        heading("section.research")
        for r in data.research:
            block: list[Flowable] = [
                Paragraph(f"{c(r.topic)} <font color='#6B7280'>· {c(r.project)}</font>", st["h4"])
            ]
            for key, value in (
                ("research.summary", r.summary),
                ("research.why", r.why),
                ("research.applied_to", r.applied_to),
                ("research.sources", ", ".join(r.sources)),
            ):
                if value.strip():
                    block.append(
                        Paragraph(f"<b>{escape(t(key, lang))}:</b> {c(value)}", st["body"])
                    )
            out.append(KeepTogether(block))

    # 7. blockers
    if data.sections.blockers:
        heading("section.blockers")
        items_or_none(data.blockers)

    # 8. next period plan: the summary's plan when present, else per-project next steps
    if data.sections.next_steps:
        heading("section.next_steps")
        plan = data.summary.next_period_plan if data.summary is not None else []
        items_or_none(plan or data.next_steps)

    # 9. appendix
    if data.appendix is not None:
        heading("section.appendix")
        out.append(Paragraph(escape(t("appendix.sessions", lang)), st["h4"]))
        if data.appendix.sessions:
            rows = [
                [
                    fmt_date(s.date, lang),
                    c.cell(s.project),
                    c.cell(s.title) if s.title else escape(t("appendix.untitled", lang)),
                    fmt_hours(s.hours, lang, unit=False),
                ]
                for s in data.appendix.sessions
            ]
            out.append(
                _table(
                    [
                        escape(t(k, lang))
                        for k in ("col.date", "col.project", "col.title", "col.hours")
                    ],
                    rows,
                    (0.15, 0.22, 0.51, 0.12),
                    st,
                )
            )
        else:
            para(escape(t("empty.items", lang)), "small")
        out.append(Paragraph(escape(t("appendix.commits", lang)), st["h4"]))
        if data.appendix.commits:
            rows = [
                [fmt_date(k.date, lang), c.cell(k.project), escape(k.sha), c.cell(k.subject)]
                for k in data.appendix.commits
            ]
            out.append(
                _table(
                    [
                        escape(t(k, lang))
                        for k in ("col.date", "col.project", "col.sha", "col.message")
                    ],
                    rows,
                    (0.15, 0.22, 0.12, 0.51),
                    st,
                )
            )
        else:
            para(escape(t("empty.items", lang)), "small")
    return out


def _project(
    p: ProjectSection, data: ReportData, c: _Clean, st: dict[str, ParagraphStyle]
) -> list[Flowable]:
    """One project block. Headings keep with what follows; tables split across pages."""
    lang = data.lang
    d = p.digest
    out: list[Flowable] = [Paragraph(c(p.ref.name), st["h3"])]
    meta = []
    if d is not None and d.domain.strip():
        meta.append(f"{escape(t('project.domain', lang))}: {c(d.domain)}")
    meta.append(f"{escape(t('project.hours', lang))}: {fmt_hours(p.hours, lang)}")
    out.append(Paragraph(" &nbsp;·&nbsp; ".join(meta), st["project_meta"]))
    if d is None:
        out.append(Paragraph(escape(t("project.no_digest", lang)), st["small"]))
        return out
    if d.scope.strip():
        out.append(
            Paragraph(f"<b>{escape(t('project.scope', lang))}:</b> {c(d.scope)}", st["body"])
        )
    if d.features:
        out.append(Paragraph(escape(t("project.features", lang)), st["h4"]))
        rows = [
            [
                c.cell(f.name),
                escape(t(f"status.{f.status}", lang)),
                c.cell(f.description),
                fmt_hours(p.feature_hours.get(f.name, 0.0), lang, unit=False),
            ]
            for f in d.features
        ]
        out.append(
            _table(
                [
                    escape(t(k, lang))
                    for k in ("col.feature", "col.status", "col.description", "col.hours")
                ],
                rows,
                (0.27, 0.14, 0.47, 0.12),
                st,
            )
        )
    if d.bugfixes:
        out.append(Paragraph(escape(t("project.bugfixes", lang)), st["h4"]))
        rows = [[c.cell(b.title), c.cell(b.cause), c.cell(b.fix)] for b in d.bugfixes]
        out.append(
            _table(
                [escape(t(k, lang)) for k in ("col.bug", "col.cause", "col.fix")],
                rows,
                (0.32, 0.34, 0.34),
                st,
            )
        )
    if d.growth:
        out.append(Paragraph(escape(t("project.growth", lang)), st["h4"]))
        out.append(_bullets([c(g) for g in d.growth], st))
    out.append(Spacer(1, 2 * mm))
    return out


# --- entry point ---------------------------------------------------------------------------


def render_pdf(data: ReportData, out_path: Path) -> Path:
    """Write the report to ``out_path`` (parent dirs created); returns the path."""
    register_reportlab()
    st = _styles()
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    clean = _Clean(data)
    title = f"{t('title', data.lang)} · {data.period.label(data.lang)}"
    doc = SimpleDocTemplate(
        str(out_path),
        pagesize=A4,
        leftMargin=MARGIN_X,
        rightMargin=MARGIN_X,
        topMargin=MARGIN_TOP,
        bottomMargin=MARGIN_BOTTOM,
        title=title,
        author=clean.text(data.author),
        creator="worklens",
        initialFontName=REGULAR,  # no stray Helvetica resource
        lang=data.lang,
    )
    doc.build(
        _sections(data, st),
        canvasmaker=_numbered_canvas(data.lang, t("footer.note", data.lang)),
    )
    return out_path
