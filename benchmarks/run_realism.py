#!/usr/bin/env python
"""Realism suite: scan pinned public repositories and check the engine's health on real code.

The pair benchmark measures judgments on curated snippets. It cannot see a bug in how a whole
repository is read. Three such bugs went unnoticed through Phase 1, each found by chance:

* `.tsx` was fingerprinted with the plain TypeScript grammar. That put 44% of one repository's
  functions on an error-riddled tree, and the corpus had no `.tsx` pair to notice.
* `from pkg import module` in a src-layout package was read as external, so files looked fully
  traced when they were not.
* JS/TS default imports were never recorded, so their callers vanished silently.

Each would have shown up as a number moving on a real repository. This suite records those
numbers for a fixed set of repositories, chosen for their shape (src-layout Python, a Python
monorepo, a React/TSX monorepo, a CommonJS library, and one large repository for scale), and
checks them against expectations in ``realism.toml``.

It is not a quality gate and not in CI: it needs the network on first run, and the slow repos
take minutes. Run it before merging anything that changes parsing, extraction or resolution.

Usage:
    python benchmarks/run_realism.py [--repo NAME ...] [--all] [--json reports/realism.json]
"""

from __future__ import annotations

import argparse
import json
import sys
import tomllib
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Annotated, Literal, cast

from pydantic import BaseModel, ConfigDict, Field

from reweave_engine.git import run_git
from reweave_engine.resolve import SymbolGraph, build_symbol_graph
from reweave_engine.scan import discover_files, scan

SPEC_PATH = Path(__file__).parent / "realism.toml"
CACHE_ROOT = Path(__file__).parent / ".cache" / "realism"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Expectations(_Strict):
    """Health bounds. Each catches a whole class of bug, not one instance."""

    max_parse_error_share: dict[str, float] = Field(default_factory=dict[str, float])
    min_fully_resolved_share: float | None = None
    min_cross_file_references: int | None = None
    min_units: int | None = None


class CallSitesFact(_Strict):
    """Call sites checked by hand: `name` in `path` has at least `min` resolved call sites, all
    of them in `caller` when it is given. Name the caller whenever the fact is about one import
    path; a total can be met by callers the fact was never about."""

    kind: Literal["call_sites"]
    path: str
    name: str
    caller: str | None = None
    min: int = Field(default=1, ge=1)
    why: str
    known_gap: str | None = None
    """Set when the engine is known to get this wrong. Reported, not failed, until it passes;
    then the run fails until this field is removed, so a fix is never left unrecorded."""


class ResolutionFact(_Strict):
    """Whether a file is fully resolved, checked by hand, and the hole that stops it if not."""

    kind: Literal["resolution"]
    path: str
    fully_resolved: bool
    reason: str | None = None
    why: str
    known_gap: str | None = None


class ScannedFact(_Strict):
    """Whether a file is read at all. A directory dropped by discovery loses every duplicate in
    it without a trace in the report, so this is checked by name."""

    kind: Literal["scanned"]
    path: str
    scanned: bool
    why: str
    known_gap: str | None = None


Fact = Annotated[CallSitesFact | ResolutionFact | ScannedFact, Field(discriminator="kind")]


class RepoSpec(_Strict):
    name: str
    url: str
    commit: str = Field(min_length=40, max_length=40, description="a full SHA; a ref would drift")
    license: str
    shape: str
    slow: bool = False
    expect: Expectations = Field(default_factory=Expectations)
    fact: list[Fact] = Field(default_factory=list[Fact])


class Spec(_Strict):
    repo: list[RepoSpec]


@dataclass(frozen=True)
class Check:
    repo: str
    check: str
    value: str
    bound: str
    status: Literal["pass", "FAIL", "known gap", "FIXED: remove known_gap"]


def load_spec(path: Path = SPEC_PATH) -> Spec:
    return Spec.model_validate(tomllib.loads(path.read_text(encoding="utf-8")))


def checkout(repo: RepoSpec, cache_root: Path) -> Path:
    """A detached work tree at exactly the pinned commit, fetched shallowly on first use.

    Git runs through the engine's `run_git`, which stops a cloned repository's config from
    making us run anything. Nothing in the clone is executed: the suite parses source, it never
    builds or runs it.
    """
    dest = cache_root / repo.name

    def git(*args: str) -> str:
        out = run_git(dest, *args, timeout_seconds=600.0)
        if out is None:
            msg = f"{repo.name}: `git {' '.join(args)}` failed in {dest}"
            raise RuntimeError(msg)
        return out.strip()

    if not (dest / ".git").exists():
        dest.mkdir(parents=True, exist_ok=True)
        git("init", "-q")
        git("remote", "add", "origin", repo.url)
    if (run_git(dest, "rev-parse", "HEAD") or "").strip() != repo.commit:
        git("fetch", "-q", "--depth", "1", "origin", repo.commit)
        git("-c", "advice.detachedHead=false", "checkout", "-q", "--detach", "FETCH_HEAD")
    return dest


@dataclass(frozen=True)
class Observed:
    """What fact checks need beyond the metrics: the graph and the set of files read."""

    graph: SymbolGraph
    files: frozenset[str]


def measure(root: Path) -> tuple[dict[str, object], Observed]:
    """Scan a checkout and return its health metrics, plus what the fact checks look at."""
    report = scan(root, use_git=False)
    coverage = report.coverage
    # The scan builds the same graph internally but does not expose it; rebuilding costs about
    # a second on a 300k-line repository, far less than the scan around it.
    files = discover_files(root)
    graph = build_symbol_graph(files)
    holes: dict[str, int] = {}
    for path in files:
        for record in graph.holes_for(path):
            holes[record.reason.value] = holes.get(record.reason.value, 0) + 1
    traced = sum(cluster.imports_traced for cluster in report.clusters)
    metrics: dict[str, object] = {
        "files": coverage.files_scanned,
        "units": coverage.units_extracted,
        "units_by_language": coverage.units_by_language,
        "parse_error_share": {
            language: round(coverage.parse_error_share(language), 4)
            for language in coverage.units_by_language
        },
        "fully_resolved_share": round(coverage.files_fully_resolved / coverage.files_scanned, 4)
        if coverage.files_scanned
        else 0.0,
        "references": len(graph.references),
        "cross_file_references": sum(1 for r in graph.references if r.from_path != r.target_path),
        "holes_by_reason": dict(sorted(holes.items())),
        "clusters": len(report.clusters),
        "clusters_traced": traced,
        "candidates_truncated": coverage.candidates_truncated,
        "units_in_oversized_buckets": coverage.units_in_oversized_buckets,
        "scan_seconds": report.duration_seconds,
    }
    return metrics, Observed(graph, frozenset(files))


def _bounded(repo: str, check: str, value: float, bound: float, *, at_most: bool) -> Check:
    ok = value <= bound if at_most else value >= bound
    return Check(
        repo,
        check,
        f"{value:g}",
        f"{'≤' if at_most else '≥'} {bound:g}",
        "pass" if ok else "FAIL",
    )


def _fact_status(
    holds: bool, known_gap: str | None
) -> Literal["pass", "FAIL", "known gap", "FIXED: remove known_gap"]:
    if known_gap is None:
        return "pass" if holds else "FAIL"
    return "FIXED: remove known_gap" if holds else "known gap"


def evaluate(repo: RepoSpec, metrics: dict[str, object], observed: Observed) -> list[Check]:
    graph = observed.graph
    checks: list[Check] = []
    expect = repo.expect
    shares = cast("dict[str, float]", metrics["parse_error_share"])
    for language, bound in sorted(expect.max_parse_error_share.items()):
        share = shares.get(language)
        if not isinstance(share, float):
            checks.append(Check(repo.name, f"parse errors ({language})", "no units", "", "FAIL"))
            continue
        checks.append(_bounded(repo.name, f"parse errors ({language})", share, bound, at_most=True))
    for field, bound in (
        ("fully_resolved_share", expect.min_fully_resolved_share),
        ("cross_file_references", expect.min_cross_file_references),
        ("units", expect.min_units),
    ):
        if bound is not None:
            value = metrics[field]
            assert isinstance(value, (int, float))
            checks.append(_bounded(repo.name, field, float(value), float(bound), at_most=False))

    for fact in repo.fact:
        if isinstance(fact, CallSitesFact):
            sites = graph.call_sites(fact.path, fact.name)
            count = sum(1 for site in sites if fact.caller in (None, site.from_path))
            label = f"calls to {fact.name}" + (
                f" from {Path(fact.caller).name}" if fact.caller else ""
            )
            checks.append(
                Check(
                    repo.name,
                    label,
                    str(count),
                    f"≥ {fact.min}",
                    _fact_status(count >= fact.min, fact.known_gap),
                )
            )
        elif isinstance(fact, ScannedFact):
            read = fact.path in observed.files
            checks.append(
                Check(
                    repo.name,
                    f"scanned {fact.path}",
                    "read" if read else "skipped",
                    "read" if fact.scanned else "skipped",
                    _fact_status(read == fact.scanned, fact.known_gap),
                )
            )
        else:
            reasons = sorted({hole.reason.value for hole in graph.holes_for(fact.path)})
            holds = (not reasons) == fact.fully_resolved and (
                fact.reason is None or fact.reason in reasons
            )
            expected = "fully resolved" if fact.fully_resolved else (fact.reason or "a hole")
            checks.append(
                Check(
                    repo.name,
                    f"resolution of {fact.path}",
                    ", ".join(reasons) or "fully resolved",
                    expected,
                    _fact_status(holds, fact.known_gap),
                )
            )
    return checks


def render(repo: RepoSpec, metrics: dict[str, object], checks: list[Check]) -> str:
    lines = [
        "",
        f"  {repo.name}  ({repo.shape}, {repo.commit[:7]})",
        f"    files {metrics['files']}  units {metrics['units']}  "
        f"clusters {metrics['clusters']} ({metrics['clusters_traced']} traced)  "
        f"scan {metrics['scan_seconds']}s",
        f"    parse errors {metrics['parse_error_share']}",
        f"    fully resolved {metrics['fully_resolved_share']}  "
        f"cross-file refs {metrics['cross_file_references']}  holes {metrics['holes_by_reason']}",
    ]
    if metrics["candidates_truncated"] or metrics["units_in_oversized_buckets"]:
        lines.append(
            f"    truncated {metrics['candidates_truncated']}  "
            f"units in oversized buckets {metrics['units_in_oversized_buckets']}"
        )
    lines.extend(
        f"    {check.status:<24} {check.check:<52} {check.value:>16}  {check.bound}"
        for check in checks
    )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", action="append", help="only these repositories (repeatable)")
    parser.add_argument("--all", action="store_true", help="include the slow repositories")
    parser.add_argument("--cache-dir", type=Path, default=CACHE_ROOT, help=argparse.SUPPRESS)
    parser.add_argument("--json", dest="json_out", help="also write metrics and checks here")
    args = parser.parse_args(argv)

    spec = load_spec()
    known = {repo.name for repo in spec.repo}
    unknown = set(args.repo or ()) - known
    if unknown:
        print(f"error: unknown repo(s) {sorted(unknown)}; known: {sorted(known)}", file=sys.stderr)
        return 2
    selected = [
        repo
        for repo in spec.repo
        if (repo.name in args.repo if args.repo else args.all or not repo.slow)
    ]

    results: dict[str, object] = {}
    all_checks: list[Check] = []
    for repo in selected:
        root = checkout(repo, args.cache_dir)
        metrics, observed = measure(root)
        checks = evaluate(repo, metrics, observed)
        all_checks.extend(checks)
        results[repo.name] = {
            "commit": repo.commit,
            "metrics": metrics,
            "checks": [asdict(c) for c in checks],
        }
        print(render(repo, metrics, checks))

    if args.json_out:
        out = Path(args.json_out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")

    failing = [c for c in all_checks if c.status in ("FAIL", "FIXED: remove known_gap")]
    gaps = sum(c.status == "known gap" for c in all_checks)
    print(
        f"\n  {len(all_checks) - len(failing) - gaps} pass · {gaps} known gap · "
        f"{len(failing)} failing\n"
    )
    return 1 if failing else 0


if __name__ == "__main__":
    raise SystemExit(main())
