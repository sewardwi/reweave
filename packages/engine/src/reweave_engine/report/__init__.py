"""JSON and static HTML renderers for the audit report (Phase 1/2)."""

from reweave_engine.report.html import render_html
from reweave_engine.report.model import (
    SCHEMA_VERSION,
    AuditReport,
    ClusterReport,
    Coverage,
    Evidence,
    UnitRef,
)
from reweave_engine.report.snippets import MAX_EVIDENCE_CHARS, read_snippet

__all__ = [
    "MAX_EVIDENCE_CHARS",
    "SCHEMA_VERSION",
    "AuditReport",
    "ClusterReport",
    "Coverage",
    "Evidence",
    "UnitRef",
    "read_snippet",
    "render_html",
]
