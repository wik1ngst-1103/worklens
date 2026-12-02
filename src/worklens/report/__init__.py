"""PDF work report: data model, builder, charts, rendering and i18n (spec §6.10)."""

from worklens.report.builder import build_report, report_filename
from worklens.report.model import ReportData
from worklens.report.pdf import render_pdf

__all__ = ["ReportData", "build_report", "render_pdf", "report_filename"]
