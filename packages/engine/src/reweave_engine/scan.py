"""The scan pipeline: a directory in, an `AuditReport` out.

One orchestration used by every caller — the `reweave-audit` CLI today, the Celery worker in
Phase 2, the repo-level eval harness in `benchmarks/`. Keeping it in the engine rather than in
the CLI is what stops the API and the CLI from drifting into two subtly different products.

The pipeline is D5 stage 1 end to end: parse → normalize → fingerprint → candidates → judge,
then resolve → cluster → rank. Stages 2 and 3 slot in at the judging step without changing the
shape of anything around them.
"""

from __future__ import annotations

import os
import time
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

from reweave_engine.cluster import file_churn, rank_clusters
from reweave_engine.detector import LoadedUnit, PairDetector
from reweave_engine.fingerprint import (
    DEFAULT_CANDIDATE_BUDGET,
    CandidateSet,
    generate_candidates,
    signature,
)
from reweave_engine.git import run_git
from reweave_engine.normalize import normalize_unit, shingles
from reweave_engine.parsing import (
    DEFAULT_MIN_LINES,
    ExtractedUnit,
    extract_units,
    is_tsx_path,
    language_for_path,
)
from reweave_engine.paths import is_test_path
from reweave_engine.report.model import (
    SCHEMA_VERSION,
    AuditReport,
    ClusterReport,
    Coverage,
    Evidence,
    UnitRef,
)
from reweave_engine.resolve import build_symbol_graph
from reweave_engine.signals import dispatches_through_self
from reweave_engine.structural import AstStructuralDetector
from reweave_shared import Finding

#: Directories never worth scanning. Vendored and generated trees produce enormous numbers of
#: real-but-useless duplicates (D16's `generated_or_vendored`), so skipping them up front is
#: cheaper than excluding them at the adjudication stage.
SKIP_DIRS: Final[frozenset[str]] = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        "node_modules",
        "dist",
        "build",
        "out",
        "vendor",
        "__pycache__",
        ".venv",
        "venv",
        ".tox",
        ".mypy_cache",
        ".pytest_cache",
        ".next",
        ".nuxt",
        "coverage",
        "site-packages",
        ".terraform",
    }
)


def _git_listed_files(root: Path) -> list[Path] | None:
    """Files git would show for ``root``: tracked, plus untracked-but-not-ignored.

    Asking git is the only way to honour ``.gitignore`` exactly — nested ignore files, negation,
    global excludes — without reimplementing its matcher. Returns None when git cannot answer,
    and also when ``root`` is itself ignored by an enclosing repository: someone scanning a
    directory their dotfiles repo ignores wants that directory scanned, not an empty result.
    """
    if run_git(root, "rev-parse", "--is-inside-work-tree") != "true\n":
        return None
    if run_git(root, "check-ignore", "-q", ".") is not None:
        return None
    listed = run_git(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard")
    if listed is None:
        return None
    return [Path(entry) for entry in listed.split("\0") if entry]


def _walked_files(root: Path, skip_dirs: frozenset[str]) -> list[Path]:
    """Every file under ``root``, never descending into a skipped directory.

    Pruning during the walk rather than filtering after it is the point: a JavaScript project's
    ``node_modules`` can hold more files than the rest of the repository combined, and visiting
    each one just to discard it was most of the scan's wall time.
    """
    found: list[Path] = []
    for directory, subdirectories, filenames in os.walk(root):
        subdirectories[:] = [name for name in subdirectories if name not in skip_dirs]
        base = Path(directory).relative_to(root)
        found.extend(base / name for name in filenames)
    return found


def discover_files(
    root: Path,
    *,
    skip_dirs: frozenset[str] = SKIP_DIRS,
    include_tests: bool = False,
) -> dict[str, str]:
    """Read every supported source file under ``root``, keyed by repo-relative path.

    Inside a git work tree, the file list comes from git, so anything ``.gitignore`` excludes is
    excluded here too — build output, caches, local clones of other projects. ``SKIP_DIRS``
    applies on top, for vendored trees that are committed anyway. Outside git, the directory is
    walked with ``SKIP_DIRS`` alone.

    Test code is excluded by default. Parallel test cases repeat themselves on purpose, each
    pinning a distinct contract, so they dominate the candidate list while almost never being
    worth consolidating — measured on a real repository, they were five of eight false positives.
    """
    listed = _git_listed_files(root)
    candidates = listed if listed is not None else _walked_files(root, skip_dirs)

    files: dict[str, str] = {}
    # Sorted as paths, not strings, so the order — and with it unit indices, candidate order and
    # every downstream tie-break — matches what a sorted directory walk produces.
    for relative in sorted(candidates):
        if any(part in skip_dirs for part in relative.parts[:-1]):
            continue
        if not include_tests and is_test_path(relative):
            continue
        if language_for_path(relative) is None:
            continue
        path = root / relative
        if not path.is_file():
            # Tracked but deleted from the working tree, or a submodule's directory entry.
            continue
        try:
            files[str(relative)] = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            # An unreadable file is a coverage gap, not a crash.
            continue
    return files


def _to_ref(unit: object) -> UnitRef:
    # Accepts a shared CodeUnit; kept structural so the report layer never imports the engine's
    # internal types into its own signature.
    return UnitRef(
        path=unit.path,  # type: ignore[attr-defined]
        start_line=unit.span.start_line,  # type: ignore[attr-defined]
        end_line=unit.span.end_line,  # type: ignore[attr-defined]
        name=unit.name,  # type: ignore[attr-defined]
        language=unit.language.value,  # type: ignore[attr-defined]
    )


def grammar_key(unit: ExtractedUnit) -> str:
    """The grammar a unit is parsed with, as reported: its language, or `tsx` for `.tsx` files."""
    return "tsx" if is_tsx_path(unit.unit.path) else unit.unit.language.value


@dataclass(frozen=True, slots=True)
class Detection:
    findings: list[Finding]
    """The surfaceable findings."""
    candidates: CandidateSet
    """Whose counts describe what was and was not compared."""
    parse_errors: list[bool]
    """Per unit, in input order: did its standalone parse contain an error?"""


def detect_duplicates(
    units: list[ExtractedUnit],
    *,
    detector: PairDetector | None = None,
    budget: int = DEFAULT_CANDIDATE_BUDGET,
) -> Detection:
    """Run candidate generation and judging."""
    active = detector or AstStructuralDetector()
    normalized = [
        normalize_unit(unit.text, unit.unit.language, tsx=is_tsx_path(unit.unit.path))
        for unit in units
    ]
    signatures = [signature(shingles(item.tokens, 4)) for item in normalized]
    candidates = generate_candidates(
        signatures, budget=budget, exact_keys=[item.body_key for item in normalized]
    )

    findings: list[Finding] = []
    for left_index, right_index in candidates.pairs:
        left, right = units[left_index], units[right_index]
        finding = active.judge(LoadedUnit(left.unit, left.text), LoadedUnit(right.unit, right.text))
        if finding.is_surfaceable:
            findings.append(finding)

    return Detection(findings, candidates, [item.parse_error for item in normalized])


def scan(
    root: Path,
    *,
    detector: PairDetector | None = None,
    min_lines: int = DEFAULT_MIN_LINES,
    budget: int = DEFAULT_CANDIDATE_BUDGET,
    use_git: bool = True,
    max_clusters: int | None = None,
    include_tests: bool = False,
    tool_version: str = "0.0.0",
) -> AuditReport:
    """Scan a directory and produce an audit report."""
    started = time.perf_counter()
    root = root.resolve()

    files = discover_files(root, include_tests=include_tests)
    units: list[ExtractedUnit] = []
    for path, source in files.items():
        units.extend(extract_units(source, path, min_lines=min_lines))

    active = detector or AstStructuralDetector()
    detection = detect_duplicates(units, detector=active, budget=budget)
    findings, candidates = detection.findings, detection.candidates
    units_by_language: Counter[str] = Counter()
    parse_errors_by_language: Counter[str] = Counter()
    for unit, parse_error in zip(units, detection.parse_errors, strict=True):
        units_by_language[grammar_key(unit)] += 1
        parse_errors_by_language[grammar_key(unit)] += parse_error

    graph = build_symbol_graph(files)

    # Churn is optional and its absence is reported, never silently rendered as zero.
    churn: dict[str, int] = {}
    churn_available = False
    if use_git:
        churn = file_churn(root)
        churn_available = bool(churn)

    ranked = rank_clusters(findings, graph, churn)
    if max_clusters is not None:
        ranked = ranked[:max_clusters]

    by_key = {(u.unit.path, u.unit.span.start_line): u for u in units}

    clusters: list[ClusterReport] = []
    for item in ranked:
        dispatches = any(
            dispatches_through_self(
                found.text, found.unit.language, tsx=is_tsx_path(found.unit.path)
            )
            for unit in item.cluster.units
            if (found := by_key.get((unit.path, unit.span.start_line))) is not None
        )
        untraced = sorted(
            {hole.reason.value for path in item.cluster.paths for hole in graph.holes_for(path)}
        )
        clusters.append(
            ClusterReport(
                cluster_id=item.cluster.cluster_id,
                units=[_to_ref(unit) for unit in item.cluster.units],
                removable_lines=item.blast_radius.removable_lines,
                call_sites=item.blast_radius.call_sites,
                churn=item.blast_radius.churn if churn_available else None,
                score=round(item.blast_radius.score, 2),
                score_method=item.blast_radius.method,
                imports_traced=item.blast_radius.imports_traced,
                untraced_reasons=untraced,
                edge_density=item.cohesion.edge_density,
                weakest_edge=item.cohesion.weakest_edge,
                dispatches_through_self=dispatches,
                evidence=[_evidence(finding) for finding in item.findings[:3]],
            )
        )

    coverage = Coverage(
        files_scanned=len(files),
        units_extracted=len(units),
        lines_in_units=sum(unit.line_count for unit in units),
        candidate_pairs=candidates.considered,
        total_possible_pairs=len(units) * (len(units) - 1) // 2,
        candidates_truncated=candidates.truncated,
        oversized_buckets=candidates.oversized_buckets,
        units_in_oversized_buckets=candidates.units_in_oversized_buckets,
        files_fully_resolved=sum(1 for path in files if graph.is_fully_resolved(path)),
        unresolved_by_reason={
            reason.value: count
            for reason, count in sorted(
                graph.unresolved_by_reason.items(), key=lambda item: item[0].value
            )
        },
        churn_available=churn_available,
        units_by_language=dict(sorted(units_by_language.items())),
        unit_parse_errors_by_language={
            language: count for language, count in sorted(parse_errors_by_language.items()) if count
        },
    )

    return AuditReport(
        schema_version=SCHEMA_VERSION,
        tool_version=tool_version,
        generated_at=datetime.now(UTC).isoformat(timespec="seconds"),
        root=str(root),
        detector=active.name,
        duration_seconds=round(time.perf_counter() - started, 2),
        coverage=coverage,
        clusters=clusters,
    )


def _evidence(finding: Finding) -> Evidence:
    return Evidence(
        left=_to_ref(finding.left),
        right=_to_ref(finding.right),
        structural_percent=finding.metrics.structural.percent,
        structural_method=finding.metrics.structural.method,
        textual_percent=finding.metrics.textual.percent,
        textual_method=finding.metrics.textual.method,
        rationale=finding.rationale,
    )
