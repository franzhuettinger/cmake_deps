"""
cmake_deps_check.py - Compare undeclared dependencies with a baseline file.

The baseline holds pairs of target names, no files or lines, so it stays
valid when code moves. It is meant to be committed to version control.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import AbstractSet, List, Optional, Set, Tuple

from cmake_deps_findings import Finding, Report

EXIT_CODE = 3  # 1 and 2 are errors and wrong usage
_VERSION = 1

Pair = Tuple[str, str]  # target, owner of the headers


@dataclass(frozen=True)
class CheckResult:
    new: List[Finding]
    known: int
    stale: List[Pair]  # in the baseline, but not found anymore


def _undeclared(report: Report) -> List[Finding]:
    """Undeclared dependencies, except those the compiler refuted (see --tlog)."""
    return [f for f in report.findings if f.kind == "undeclared"
            and not all(e.confirmed is False for e in f.evidence)]


def check_report(report: Report, known: AbstractSet[Pair],
                 target: Optional[str] = None) -> CheckResult:
    """Undeclared dependencies that are not in `known`, optionally of one target."""
    known = {p for p in known if target in (None, p[0])}
    findings = [f for f in _undeclared(report) if target in (None, f.target)]
    found = {(f.target, f.owner) for f in findings}
    return CheckResult([f for f in findings if (f.target, f.owner) not in known],
                       len(found & known), sorted(known - found))


def load_baseline(path: Path) -> Set[Pair]:
    """Read a baseline file; raises ValueError if that is not possible."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if data["version"] != _VERSION:
            raise ValueError(f"unknown version {data['version']}")
        return {(e["target"], e["owner"]) for e in data["undeclared"]}
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise ValueError(f"cannot read baseline {path}: {e}") from e


def write_baseline(path: Path, report: Report) -> int:
    """Write all undeclared dependencies to `path` and return their number."""
    pairs = sorted({(f.target, f.owner) for f in _undeclared(report)})
    data = {"version": _VERSION, "undeclared": [{"target": t, "owner": o} for t, o in pairs]}
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return len(pairs)
