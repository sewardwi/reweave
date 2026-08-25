"""Reading source spans for a report's evidence block.

Lives in the report layer, not the scan layer, so the dependency runs one way: ``scan`` builds a
report, ``report`` renders one, and nothing points back. It previously sat in ``scan`` and the
renderer imported it, which formed a cycle that only stayed quiet because every existing caller
happened to import the two modules in a lucky order.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import Final

from reweave_engine.report.model import UnitRef

#: Cap on how much source travels into a report. Local-only today, but the same renderer serves
#: the hosted scorecard in Phase 2, where D10 caps evidence snippets.
MAX_EVIDENCE_CHARS: Final = 1_400


def read_snippet(root: Path, ref: UnitRef, *, max_chars: int = MAX_EVIDENCE_CHARS) -> str:
    """Read a unit's source for side-by-side evidence. Unreadable files yield an empty string."""
    try:
        lines = (root / ref.path).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    body = "\n".join(lines[ref.start_line - 1 : ref.end_line])
    if len(body) > max_chars:
        return body[:max_chars] + "\n…"
    return body


def iter_snippets(root: Path, refs: Iterable[UnitRef]) -> dict[str, str]:
    return {ref.location: read_snippet(root, ref) for ref in refs}
