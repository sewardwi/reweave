"""The audit report: what a scan produces, as data.

Rendered forms (JSON, HTML) are projections of this. Two rules shape it:

* **Every number names its computation (D17).** Similarity measurements carry their method
  string; the blast-radius roll-up carries its formula version. There is no field for a
  letter grade or a Debt Score — those are Phase 2 composites and inventing one here, before
  the formula is published, is exactly what D17 forbids.
* **Unavailable is not zero.** ``churn`` is ``None`` when git history could not be read, not
  ``0``. A report that shows "0 commits" for a repository it never managed to inspect is
  telling the reader something false.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from typing import Any, Final

SCHEMA_VERSION = "reweave.audit/v2"


@dataclass(frozen=True, slots=True)
class UnitRef:
    """A code unit, located precisely enough to open in an editor."""

    path: str
    start_line: int
    end_line: int
    name: str
    language: str

    @property
    def location(self) -> str:
        return f"{self.path}:{self.start_line}"

    @property
    def line_count(self) -> int:
        return self.end_line - self.start_line + 1


@dataclass(frozen=True, slots=True)
class Evidence:
    """One adjudicated pair inside a cluster, with the measurements that produced it."""

    left: UnitRef
    right: UnitRef
    structural_percent: int
    structural_method: str
    textual_percent: int
    textual_method: str
    rationale: str


@dataclass(frozen=True, slots=True)
class ClusterReport:
    cluster_id: str
    units: list[UnitRef]
    removable_lines: int
    call_sites: int
    churn: int | None
    score: float
    score_method: str
    imports_traced: bool
    """Every import in the cluster's own files could be followed. Says nothing about callers
    in other files, and nothing about whether a merge is safe."""
    untraced_reasons: list[str]
    """Why not, as `UnresolvedReason` values. External packages never appear: they cannot
    hide a caller of repo code."""
    edge_density: float
    weakest_edge: float
    dispatches_through_self: bool
    evidence: list[Evidence]

    @property
    def unit_count(self) -> int:
        return len(self.units)

    @property
    def is_fully_connected(self) -> bool:
        """False when the cluster was assembled by transitive linking rather than by every
        member matching every other — the shape that hides a non-duplicate in the group."""
        return self.edge_density >= 1.0


#: The share of a language's functions failing to parse on their own above which a report says
#: so. Measured healthy baselines are 0% for Python and 1.0% for superset's TSX, and the TSX
#: grammar bug put one repository at 44%. Below the line is the stray construct a grammar lags
#: behind; above it, something systematic is degrading the comparison.
PARSE_ERROR_NOTE_SHARE: Final[float] = 0.02

LANGUAGE_NAMES: Final[dict[str, str]] = {
    "python": "Python",
    "typescript": "TypeScript",
    "javascript": "JavaScript",
    "tsx": "TSX",
}


@dataclass(frozen=True, slots=True)
class Coverage:
    """What the scan actually looked at — the honesty section of the report."""

    files_scanned: int
    units_extracted: int
    lines_in_units: int
    candidate_pairs: int
    total_possible_pairs: int
    candidates_truncated: bool
    files_fully_resolved: int
    unresolved_by_reason: dict[str, int] = field(default_factory=dict[str, int])
    churn_available: bool = True
    oversized_buckets: int = 0
    """LSH buckets too large to enumerate pair by pair, and so skipped."""
    units_in_oversized_buckets: int = 0
    """Functions that sat in a skipped bucket; some of their matches may be missing."""
    units_by_language: dict[str, int] = field(default_factory=dict[str, int])
    """Extracted functions per grammar. `tsx` is its own key: it is parsed with its own grammar,
    and the one time that went wrong it was invisible inside a pooled TypeScript figure."""
    unit_parse_errors_by_language: dict[str, int] = field(default_factory=dict[str, int])
    """Functions whose standalone syntax tree contained an error, per grammar. Their similarity
    is measured on a partial tree. Languages with none are omitted."""

    def parse_error_share(self, language: str) -> float:
        units = self.units_by_language.get(language, 0)
        return self.unit_parse_errors_by_language.get(language, 0) / units if units else 0.0

    def parse_error_summary(self) -> str | None:
        """`TypeScript 348 of 2,101 (17%), TSX 96 of 1,095 (9%)` for every language over
        `PARSE_ERROR_NOTE_SHARE`, or None when none is."""
        parts = [
            f"{LANGUAGE_NAMES.get(language, language)} {errors:,} of "
            f"{self.units_by_language[language]:,} ({round(100 * share)}%)"
            for language, errors in self.unit_parse_errors_by_language.items()
            if (share := self.parse_error_share(language)) >= PARSE_ERROR_NOTE_SHARE
        ]
        return ", ".join(parts) or None

    @property
    def resolution_percent(self) -> int:
        if self.files_scanned == 0:
            return 0
        return round(100 * self.files_fully_resolved / self.files_scanned)


@dataclass(frozen=True, slots=True)
class AuditReport:
    schema_version: str
    tool_version: str
    generated_at: str
    root: str
    detector: str
    duration_seconds: float
    coverage: Coverage
    clusters: list[ClusterReport]

    @property
    def total_removable_lines(self) -> int:
        return sum(cluster.removable_lines for cluster in self.clusters)

    @property
    def duplicated_line_percent(self) -> float:
        if self.coverage.lines_in_units == 0:
            return 0.0
        return 100 * self.total_removable_lines / self.coverage.lines_in_units

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def to_json(self, *, indent: int = 2) -> str:
        """Stable JSON: sorted keys so two runs of the same scan diff cleanly."""
        return json.dumps(self.to_dict(), indent=indent, sort_keys=True) + "\n"
