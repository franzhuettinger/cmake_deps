"""
cmake_deps_model.py - Shared graph model of cmake_deps.

The graph is a networkx DiGraph with one edge per node pair. Each edge holds
a list of `Evidence`: every place that establishes a relation between the two
nodes. `relation` and `visibility` on the edge summarize that list.

Other modules import from here, never from cmake_deps: that file also runs
as a script, where importing it again would create a second copy of it.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from enum import Enum
from pathlib import PurePath, PureWindowsPath
from typing import Dict, FrozenSet, List

import networkx as nx

# Version of the JSON export. 1: relation/visibility only (no version field).
# 2: adds `schema_version` and `evidence`; see "JSON format" in the README.
SCHEMA_VERSION = 2


class Kind(str, Enum):
    FILE = "file"
    TARGET = "target"
    PACKAGE = "package"
    UNKNOWN = "unknown"  # referenced in target_link_libraries() but never defined


# Edge relations
LINK_RELATIONS = frozenset({"link", "build-order", "alias", "component"})
PACKAGE_RELATIONS = frozenset({"find_package", "pkg-config", "FetchContent",
                               "ExternalProject", "CPM"})
FILE_RELATIONS = frozenset({"add_subdirectory", "include", "defines"}) | PACKAGE_RELATIONS

# One more relation, "header", says that a target includes headers of another
# one (see cmake_deps_findings). It is not a declared dependency.

# Where a piece of evidence comes from
ORIGINS = ("static", "trace", "fileapi", "include-scan", "tlog")

# Order in which relations and visibilities are listed; the first one present
# becomes the summary of an edge.
_RELATION_ORDER = ("link", "alias", "component", "build-order", "defines",
                   "add_subdirectory", "include", *sorted(PACKAGE_RELATIONS), "header")
_VISIBILITY_ORDER = ("PUBLIC", "INTERFACE", "PRIVATE", "")


@dataclass(frozen=True)
class Evidence:
    """One place that establishes a relation between two nodes.

    Empty strings mean "not known" or "not restricted"; `line` 0 is unknown.
    """
    relation: str
    visibility: str = ""  # PUBLIC, PRIVATE, INTERFACE
    file: str = ""        # file ID, see file_id()
    line: int = 0
    condition: str = ""   # CMake condition under which it applies
    preset: str = ""      # preset or build directory it was observed in
    config: str = ""      # '' with a preset means: all configurations
    origin: str = "static"
    via: str = ""         # "file:line" inside a wrapper function called at file and line

    def __post_init__(self) -> None:
        if self.origin not in ORIGINS:
            raise ValueError(f"unknown origin {self.origin!r}")


@dataclass(frozen=True)
class PathEntry:
    """A source file or include directory of a target.

    Targets keep them in the node attributes `sources` and `include_dirs`.
    `path` is a file ID, or the original text if `resolved` is False.
    """
    path: str
    visibility: str = ""
    file: str = ""        # where it is declared, like Evidence
    line: int = 0
    condition: str = ""
    preset: str = ""
    config: str = ""
    origin: str = "static"
    file_set: str = ""    # name of the target_sources() FILE_SET, if any
    resolved: bool = True


@dataclass(frozen=True)
class DefineEntry:
    """A preprocessor define of a target (node attribute `defines`)."""
    define: str
    file: str = ""
    line: int = 0
    preset: str = ""
    config: str = ""
    origin: str = "fileapi"


# Node attributes that hold lists of PathEntry or DefineEntry
LIST_ATTRIBUTES = ("sources", "include_dirs", "defines")


def _rank(order: tuple, value: str) -> int:
    return order.index(value) if value in order else len(order)


def add_evidence(g: nx.DiGraph, u: str, v: str, evidence: Evidence) -> None:
    """Add `evidence` to the edge u -> v (created if needed) and update its summary."""
    if not g.has_edge(u, v):
        g.add_edge(u, v, evidence=[])
    d = g.edges[u, v]
    if evidence in d["evidence"]:
        return
    d["evidence"].append(evidence)
    d["relation"] = edge_relations(d)[0]
    visibilities = edge_visibilities(d)
    if visibilities:
        d["visibility"] = visibilities[0]


def edge_relations(d: dict) -> List[str]:
    """Distinct relations of an edge, most important first."""
    found = {e.relation for e in d.get("evidence", ())} or {d["relation"]}
    return sorted(found, key=lambda r: (_rank(_RELATION_ORDER, r), r))


def edge_visibilities(d: dict) -> List[str]:
    """Distinct link visibilities of an edge, widest first."""
    found = {e.visibility for e in d.get("evidence", ())} or {d.get("visibility", "")}
    return sorted(found - {""}, key=lambda x: _rank(_VISIBILITY_ORDER, x))


def has_relation(d: dict, relations: FrozenSet[str]) -> bool:
    return not relations.isdisjoint(edge_relations(d))


def edge_text(d: dict, relations: FrozenSet[str]) -> str:
    """Short note for a tree branch, e.g. 'public, private, build-order'.

    A lone relation without visibility needs no note and yields ''.
    """
    shown = [r for r in edge_relations(d) if r in relations]
    visibilities = [v.lower() for v in edge_visibilities(d)] if "link" in shown else []
    others = [r for r in shown if r != "link" or not visibilities]
    return ", ".join(visibilities + (others if len(shown) > 1 else []))


def edge_description(d: dict) -> str:
    """All relations spelled out, e.g. 'link (public, private), build-order'."""
    visibilities = ", ".join(v.lower() for v in edge_visibilities(d))
    return ", ".join(f"{r} ({visibilities})" if r == "link" and visibilities else r
                     for r in edge_relations(d))


def edge_condition(d: dict) -> str:
    """Condition under which an edge holds, '' if it always applies.

    Alternatives are joined with OR. Includes only count if nothing else
    establishes the edge, because they do not declare a dependency.
    """
    evidence = [e for e in d.get("evidence", ()) if e.relation != "header"] or d.get("evidence", ())
    # A place without condition that was only seen in one configuration depends
    # on that configuration, see `active_in`.
    if any(not e.condition and not e.config for e in evidence):
        return ""
    conditions = list(dict.fromkeys(e.condition for e in evidence if e.condition))
    return conditions[0] if len(conditions) == 1 else " OR ".join(f"({c})" for c in conditions)


def edge_sites(d: dict) -> List[str]:
    """Distinct places that declare an edge, as "file:line"."""
    return list(dict.fromkeys(f"{e.file}:{e.line}" if e.line else e.file
                              for e in d.get("evidence", ()) if e.file and e.relation != "header"))


def summarize_edges(g: nx.DiGraph) -> None:
    """Set the edge attributes `condition` and, after an include analysis, `finding`."""
    for _, _, d in g.edges(data=True):
        d["condition"] = edge_condition(d)
    kinds: Dict[tuple, List[str]] = {}
    for f in g.graph.get("findings", ()):
        kinds.setdefault((f["target"], f["owner"]), []).append(f["kind"])
    for edge, found in kinds.items():
        if g.has_edge(*edge):
            g.edges[edge]["finding"] = ", ".join(dict.fromkeys(found))


# --------------------------------------------------------------------------- #
# Configurations
# --------------------------------------------------------------------------- #
def set_activity(g: nx.DiGraph, configurations: Dict[str, List[str]]) -> None:
    """Set `active_in` on every edge: where it was observed, [] for nowhere.

    `configurations` maps each traced preset to its configurations. An entry
    is "preset" if the edge holds in all of them, else "preset/config".
    """
    for _, _, d in g.edges(data=True):
        found: Dict[str, set] = {}
        for e in d["evidence"]:
            if e.preset in configurations:
                found.setdefault(e.preset, set()).update(
                    [e.config] if e.config else configurations[e.preset])
        d["active_in"] = []
        for preset, configs in configurations.items():
            active = [c for c in configs if c in found.get(preset, ())]
            d["active_in"] += [preset] if active == configs else [f"{preset}/{c}" for c in active]


def activity_text(g: nx.DiGraph, d: dict) -> str:
    """Note on where an edge holds; '' if it holds everywhere or nothing is known."""
    if "active_in" not in d:
        return ""
    if not d["active_in"]:
        return "not active in any examined configuration"
    traced = [c["name"] for c in g.graph.get("configurations", ()) if c["trace"]]
    return "" if d["active_in"] == traced else f"only in {', '.join(d['active_in'])}"


def relation_subgraph(g: nx.DiGraph, relations: FrozenSet[str]) -> nx.DiGraph:
    """View of g restricted to edges that have one of `relations`."""
    return g.edge_subgraph((u, v) for u, v, d in g.edges(data=True) if has_relation(d, relations))


def plain_graph(g: nx.DiGraph) -> nx.DiGraph:
    """Copy of g that only holds JSON-compatible attribute values."""
    out = nx.DiGraph(**g.graph)
    for n, d in g.nodes(data=True):
        paths = {k: [asdict(e) for e in d[k]] for k in LIST_ATTRIBUTES if k in d}
        out.add_node(n, **{**d, "kind": d["kind"].value, **paths})
    for u, v, d in g.edges(data=True):
        evidence: List[Dict] = [asdict(e) for e in d.get("evidence", ())]
        out.add_edge(u, v, **{**d, "evidence": evidence})
    return out


# --------------------------------------------------------------------------- #
# Paths
# --------------------------------------------------------------------------- #
def file_id(path: PurePath, root: PurePath) -> str:
    """Node ID of a file: relative to `root` if possible, always with '/'."""
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return path.as_posix()


def path_key(path: PurePath) -> str:
    """Key for comparing paths; Windows paths compare case-insensitively."""
    return str(path).lower() if isinstance(path, PureWindowsPath) else str(path)
