"""
cmake_deps_findings.py - Compare the headers targets use with what they link.

For every target, the #include lines of its files are followed through the
project. Each header is assigned to the target that owns it, and the owner is
compared with the targets that are linked. An #include counts for the target
that owns the file it is written in, not for everyone who includes that file.

Nothing here is certain: every piece of evidence names how it was found, and
a header with several possible owners is reported as ambiguous.
"""
from __future__ import annotations

import os
from collections import deque
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Deque, Dict, Iterable, List, Optional, Set, Tuple

import networkx as nx

from cmake_deps_build import Build
from cmake_deps_includes import Include, join_conditions, read_text, scan_includes
from cmake_deps_model import Evidence, Kind, PathEntry, add_evidence, file_id, path_key
from cmake_deps_tlog import Reads, read_tlogs

KINDS = ("undeclared", "transitive-only", "ambiguous", "possibly-unused")
_CONFIDENCE = ("low", "medium", "high")
# How sure each way of finding the owner is
_OWNER_CONFIDENCE = {"source-list": "high", "package": "high", "include-path": "medium",
                     "directory": "low"}
COMPILED_SUFFIXES = frozenset({
    ".c", ".cc", ".cpp", ".cxx", ".c++", ".m", ".mm", ".cu", ".ixx", ".cppm"})
HEADER_SUFFIXES = frozenset({
    ".h", ".hh", ".hpp", ".hxx", ".h++", ".inl", ".ipp", ".tpp", ".txx", ".inc"})
# Never searched in the include paths of unrelated targets
_C_HEADERS = frozenset(f"{n}.h" for n in (
    "assert complex ctype errno fenv float inttypes iso646 limits locale math setjmp signal stdalign "
    "stdarg stdatomic stdbool stddef stdint stdio stdlib stdnoreturn string tgmath threads time "
    "uchar wchar wctype unistd windows").split())


@dataclass(frozen=True)
class IncludeEvidence:
    """How a target comes to use a header.

    `chain` lists the #include lines from the source file on as "file:line";
    a chain without line numbers comes from a tlog, which does not name them.
    """
    chain: Tuple[str, ...]
    header: str = ""
    condition: str = ""      # preprocessor conditions along the chain
    resolution: str = ""     # including-file, include-path, guessed or tlog
    confidence: str = "low"
    confirmed: Optional[bool] = None  # whether the compiler read it according to a tlog

    @property
    def text(self) -> str:
        return " -> ".join(self.chain + ((self.header,) if self.header else ()))


@dataclass
class Finding:
    kind: str
    target: str
    owner: str                          # '' if ambiguous
    candidates: Tuple[str, ...] = ()    # possible owners of an ambiguous header
    method: str = ""                    # how the owner was determined
    confidence: str = "low"
    via: Tuple[str, ...] = ()           # transitive-only: the path that passes the header on
    active_in: Tuple[str, ...] = ()     # like `active_in` of edges; empty in static mode
    evidence: List[IncludeEvidence] = field(default_factory=list)


@dataclass(frozen=True)
class Unresolved:
    file: str
    line: int
    text: str
    reason: str  # macro or not-found


@dataclass
class Report:
    findings: List[Finding] = field(default_factory=list)
    unresolved: List[Unresolved] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    analysis: Optional[IncludeAnalysis] = field(default=None, repr=False)


@dataclass(frozen=True)
class _Context:
    """One configuration to analyze; the static one has no preset."""
    preset: str = ""
    config: str = ""
    traced: bool = False

    def covers(self, entry: object) -> bool:
        """Whether a PathEntry or Evidence holds in this configuration."""
        preset, config = entry.preset, entry.config  # type: ignore[attr-defined]
        return preset == self.preset and config in ("", self.config)


@dataclass(frozen=True)
class _Link:
    passes_on: bool       # usage requirements reach the targets linking this one
    interface_only: bool  # the target itself does not use it
    site: str


@dataclass(frozen=True)
class _Use:
    """A header used by a target; `owners` is empty if nobody claims it."""
    owners: Tuple[str, ...]
    method: str
    chain: Tuple[str, ...]
    source: str  # key of the file the chain starts in
    header: str  # key
    terms: Tuple[str, ...]
    resolution: str


@dataclass(frozen=True)
class _Search:
    """Include directories of a target. If not `exact`, there may be more."""
    dirs: Tuple[str, ...]
    exact: bool


class IncludeAnalysis:
    def __init__(self, g: nx.DiGraph, root: Path, builds: List[Build], tlog: bool, record: bool):
        self.g = g
        self.root = root
        self.builds = builds
        self.record = record  # add `header` relations to the graph
        self.report = Report()
        self.names: Dict[str, str] = {}  # path key -> file ID
        self.targets = [n for n, d in g.nodes(data=True) if d["kind"] is Kind.TARGET
                        and not {"alias", "imported", "custom"} & set(_type_parts(d))]
        self.scans: Dict[str, List[Include]] = {}
        self.exists: Dict[str, bool] = {}
        self.owner_cache: Dict[str, Tuple[Tuple[str, ...], str]] = {}
        self.search_cache: Dict[Tuple[Tuple[str, ...], str], Optional[str]] = {}
        # file -> headers it includes and the line, for all configurations
        self.included: Dict[str, Dict[str, int]] = {}
        self.unresolved: Dict[Tuple[str, int], Unresolved] = {}
        self.canonical = {n: self._canonical(n) for n in g}
        self.reads: Dict[str, Reads] = {}
        if tlog:
            self._load_tlogs()
        self._index_owners()

    # -- Paths ---------------------------------------------------------------- #
    def key(self, path: str) -> str:
        """Comparison key of an absolute path; remembers how it is written."""
        path = os.path.normpath(path)
        key = path_key(Path(path))
        if key not in self.names:
            self.names[key] = file_id(Path(path), self.root)
        return key

    def path(self, key: str) -> str:
        """Absolute path of a key, spelled as it was first seen."""
        return self.path_of_id(self.names[key])

    def path_of_id(self, name: str) -> str:
        return os.path.join(str(self.root), name)

    @staticmethod
    def key_of_text(path: str) -> str:
        """A relative path in the notation of keys."""
        return path_key(Path(path))

    def include_dirs(self) -> Iterable[str]:
        """Keys of all directories that some target exposes."""
        return self.public_dirs

    @staticmethod
    def is_system_name(name: str) -> bool:
        """Whether <name> looks like a header of the C or C++ standard library."""
        return name in _C_HEADERS or "." not in name

    def _entry_key(self, entry: PathEntry) -> str:
        return self.key(self.path_of_id(entry.path))

    def _is_file(self, path: str) -> bool:
        if path not in self.exists:
            self.exists[path] = os.path.isfile(path)
        return self.exists[path]

    def _in_project(self, key: str) -> bool:
        return not os.path.isabs(self.names[key])

    # -- Header owners ---------------------------------------------------------- #
    def _index_owners(self) -> None:
        self.listed: Dict[str, Set[str]] = {}       # file -> targets listing it
        self.public_dirs: Dict[str, Set[str]] = {}  # directory -> targets exposing it
        self.target_dirs: Dict[str, Set[str]] = {}  # directory -> targets defined there
        self.package_dirs: Dict[str, Set[str]] = {}
        for n in self.g:
            d = self.g.nodes[n]
            if d["kind"] is not Kind.TARGET or self.canonical[n] != n:
                continue
            for entry in d.get("include_dirs", ()):
                if entry.resolved and entry.visibility in ("PUBLIC", "INTERFACE"):
                    self.public_dirs.setdefault(self._entry_key(entry), set()).add(n)
        for n in self.targets:
            d = self.g.nodes[n]
            for entry in d.get("sources", ()):
                if entry.resolved:
                    self.listed.setdefault(self._entry_key(entry), set()).add(n)
            if d.get("defined_in"):
                directory = self.key(os.path.dirname(os.path.join(str(self.root), d["defined_in"])))
                self.target_dirs.setdefault(directory, set()).add(n)
        for build in self.builds:
            for name, package in build.packages.items():
                for _, directory in package.include_dirs:
                    self.package_dirs.setdefault(self.key(str(directory)), set()).add(name)
        self.with_headers = {n for index in (self.public_dirs, self.package_dirs)
                             for names in index.values() for n in names}
        self.with_headers |= {n for n in self.targets for e in self.g.nodes[n].get("sources", ())
                              if e.visibility in ("PUBLIC", "INTERFACE")
                              and Path(e.path).suffix.lower() in HEADER_SUFFIXES}
        self.build_dirs = {self.key(str(b.directory)) for b in self.builds} - {self.key(str(self.root))}

    def owners(self, header: str) -> Tuple[Tuple[str, ...], str]:
        """Possible owners of a file and the method that found them."""
        if header not in self.owner_cache:
            self.owner_cache[header] = self._find_owners(header)
        return self.owner_cache[header]

    def _find_owners(self, header: str) -> Tuple[Tuple[str, ...], str]:
        if header in self.listed:
            return tuple(sorted(self.listed[header])), "source-list"
        parents = [str(p) for p in Path(header).parents]
        generated = not self.build_dirs.isdisjoint(parents)
        for directory in parents:  # the most specific one first
            if directory in self.package_dirs:
                return tuple(sorted(self.package_dirs[directory])), "package"
            if directory in self.public_dirs:
                return tuple(sorted(self.public_dirs[directory])), "include-path"
            # A target whose own directory is nearer than any include path is a
            # better match than one that exposes e.g. the whole source tree.
            if directory in self.target_dirs and not generated and self._in_project(header):
                return tuple(sorted(self.target_dirs[directory])), "directory"
        return (), ""

    # -- Graph ------------------------------------------------------------------ #
    def _canonical(self, node: str) -> str:
        """The target behind an alias or the package behind a component."""
        seen = {node}
        while True:
            following = [v for _, v, d in self.g.out_edges(node, data=True)
                         if any(e.relation == "alias" for e in d["evidence"])]
            if not following and self.g.nodes[node]["kind"] is Kind.PACKAGE:
                following = [u for u, _, d in self.g.in_edges(node, data=True)
                             if any(e.relation == "component" for e in d["evidence"])]
            if not following or following[0] in seen:
                return node
            node = following[0]
            seen.add(node)

    def _links(self, context: _Context) -> Dict[str, Dict[str, _Link]]:
        links: Dict[str, Dict[str, _Link]] = {}
        for u, v, d in self.g.edges(data=True):
            for e in d["evidence"]:
                if e.relation != "link" or not (
                        context.covers(e) if context.traced else e.origin == "static"):
                    continue
                source, target = self.canonical[u], self.canonical[v]
                if source == target:
                    continue
                known = links.setdefault(source, {}).get(target)
                passes_on = e.visibility != "PRIVATE" and "LINK_ONLY" not in e.condition
                links[source][target] = _Link(
                    passes_on or (known is not None and known.passes_on),
                    e.visibility == "INTERFACE" and (known is None or known.interface_only),
                    known.site if known else f"{e.file}:{e.line}")
        return links

    @staticmethod
    def _reach(links: Dict[str, Dict[str, _Link]], start: str) -> Dict[str, Tuple[str, ...]]:
        """Targets whose usage requirements reach `start` -> path of targets in between."""
        found: Dict[str, Tuple[str, ...]] = {v: () for v in links.get(start, ())}
        queue = deque(found)
        while queue:
            node = queue.popleft()
            for v, link in links.get(node, {}).items():
                if link.passes_on and v not in found and v != start:
                    found[v] = found[node] + (node,)
                    queue.append(v)
        return found

    # -- Per configuration -------------------------------------------------------- #
    def _entries(self, target: str, attribute: str, context: _Context) -> List[PathEntry]:
        """Entries of a target in a configuration, from the best source available."""
        entries = self.g.nodes[target].get(attribute, ())
        if context.preset:
            observed = [e for e in entries if context.covers(e)]
            precise = [e for e in observed if e.origin == "fileapi"]
            if attribute == "include_dirs" and precise:
                return precise
            if observed or context.traced:
                return observed
        return [e for e in entries if e.origin == "static"]

    def _search(self, target: str, context: _Context, reach: Iterable[str]) -> _Search:
        own = self._entries(target, "include_dirs", context)
        if any(e.origin == "fileapi" for e in own):
            return _Search(tuple(dict.fromkeys(self._entry_key(e) for e in own)), True)
        entries = own + [e for n in reach for e in self._entries(n, "include_dirs", context)
                         if e.visibility in ("PUBLIC", "INTERFACE")]
        return _Search(tuple(dict.fromkeys(self._entry_key(e) for e in entries if e.resolved)), False)

    def _contexts(self) -> List[_Context]:
        return [_Context(b.name, c, b.has_trace) for b in self.builds for c in b.configs]

    # -- Traversal ---------------------------------------------------------------- #
    def scan(self, key: str) -> List[Include]:
        if key not in self.scans:
            try:
                self.scans[key] = scan_includes(read_text(self.root / self.names[key]))
            except OSError:
                self.scans[key] = []
        return self.scans[key]

    def _resolve(self, include: Include, file: str, search: _Search) -> Tuple[List[str], str]:
        """Files an #include may refer to, normally one, and how they were found."""
        if include.quoted:
            path = os.path.join(os.path.dirname(str(self.root / self.names[file])), include.name)
            if self._is_file(path):
                return [self.key(path)], "including-file"
        cached = (search.dirs, include.name)
        if cached not in self.search_cache:
            self.search_cache[cached] = next(
                (self.key(p) for p in (os.path.join(str(self.root), self.names[d], include.name)
                                        for d in search.dirs) if self._is_file(p)), None)
        found = self.search_cache[cached]
        if found:
            return [found], "include-path"
        if search.exact or (not include.quoted and self.is_system_name(include.name)):
            return [], ""
        # The include path is incomplete in static mode: look at what others expose.
        paths = [os.path.join(str(self.root), self.names[d], include.name) for d in self.public_dirs]
        return sorted({self.key(p) for p in paths if self._is_file(p)}), "guessed"

    def _collect(self, sources: Dict[str, List[str]], searches: Dict[str, _Search]) -> Dict[str, List[_Use]]:
        """Follow the includes of all targets; returns the uses per target."""
        uses: Dict[str, List[_Use]] = {t: [] for t in searches}
        # `muted`: below a header without a clear owner, whose includes nobody answers for
        State = Tuple[str, str, Tuple[str, ...], Tuple[str, ...], str, bool]
        queue: Deque[State] = deque((t, f, (), (), f, False) for t, files in sources.items()
                                    for f in files)
        seen: Set[Tuple[str, str, bool]] = {(s[0], s[1], s[5]) for s in queue}
        while queue:
            target, file, chain, terms, source, muted = queue.popleft()
            for include in self.scan(file):
                site = chain + (f"{self.names[file]}:{include.line}",)
                if include.macro:
                    self._note_unresolved(file, include, "macro")
                    continue
                headers, resolution = self._resolve(include, file, searches[target])
                if not headers:
                    if include.quoted:
                        self._note_unresolved(file, include, "not-found")
                    continue
                for header in headers:
                    self.included.setdefault(file, {}).setdefault(header, include.line)
                owners, method = self.owners(headers[0])
                if len(headers) > 1:
                    owners = tuple(sorted({o for h in headers for o in self.owners(h)[0]}))
                condition = terms + include.terms
                own = not owners or target in owners
                if not own and not muted:
                    uses[target].append(_Use(owners, method, site, source, headers[0], condition,
                                             resolution))
                for header in headers:
                    if not self._in_project(header):
                        continue
                    if own:
                        state: State = (target, header, site, condition, source, muted)
                    elif len(owners) == 1 and owners[0] in searches:
                        state = (owners[0], header, (), (), header, False)
                    else:
                        state = (target, header, site, condition, source, True)
                    mark = (state[0], state[1], state[5])
                    if mark not in seen:
                        seen.add(mark)
                        queue.append(state)
        return uses

    def _note_unresolved(self, file: str, include: Include, reason: str) -> None:
        name = self.names[file]
        self.unresolved.setdefault((name, include.line),
                                   Unresolved(name, include.line, include.name, reason))

    # -- Tlogs ---------------------------------------------------------------------- #
    def _load_tlogs(self) -> None:
        for build in self.builds:
            reads = read_tlogs(build.directory) if build.directory else {}
            if not reads:
                self.report.warnings.append(f"{build.name}: no MSBuild tlog files found; they "
                                            "appear after a build with the Visual Studio generator")
            self.reads[build.name] = reads

    def _confirmed(self, use: _Use, target: str, context: _Context) -> Optional[bool]:
        logs = self.reads.get(context.preset, {}).get((target, context.config), {})
        if any(use.header in read for read in logs.values()):
            return True
        read = logs.get(use.source)
        # Headers inside a precompiled header do not appear in the log, and
        # MSBuild leaves out everything below %TEMP% and AppData. Without any
        # header of the project, the log proves nothing.
        if read is None or any(name.lower().endswith(".pch") for name in read.values()):
            return None
        prefix = path_key(self.root).rstrip(os.sep) + os.sep
        if not any(key.startswith(prefix) and key not in logs for r in logs.values() for key in r):
            return None
        return False

    def _closure(self, start: str) -> Set[str]:
        seen = {start}
        stack = [start]
        while stack:
            for header in self.included.get(stack.pop(), ()):
                if header not in seen:
                    seen.add(header)
                    stack.append(header)
        return seen

    def _missed(self, target: str, context: _Context, known: Set[str]) -> List[_Use]:
        """Headers the compiler read although the scan found no way to them."""
        out = []
        logs = self.reads.get(context.preset, {}).get((target, context.config), {})
        for source, read in logs.items():
            if source not in self.names:
                continue
            closure = self._closure(source)
            for key, path in read.items():
                if key in closure or key in known:
                    continue
                if key not in self.names:
                    path = str(Path(path).resolve())  # restores upper and lower case on Windows
                    key = self.key(path)
                owners, method = self.owners(key)
                if owners and target not in owners:
                    known.add(key)
                    out.append(_Use(owners, method, (self.names[source],), source, key, (), "tlog"))
        return out

    # -- Findings --------------------------------------------------------------------- #
    def run(self) -> Report:
        contexts = self._contexts()
        observed = {t for t in self.targets
                    if any(e.preset for e in self.g.nodes[t].get("sources", ()))}
        found: Dict[Tuple[str, str, Tuple[str, ...]], Finding] = {}
        active: Dict[Tuple[str, str, Tuple[str, ...]], List[_Context]] = {}
        used: Set[Tuple[str, str]] = set()
        collected: Dict[object, Dict[str, List[_Use]]] = {}
        # Targets that no build contains are still analyzed with the static data.
        for context in contexts + [_Context()]:
            targets = [t for t in self.targets if bool(context.preset) == (t in observed)
                       or (context.preset and not self.g.nodes[t].get("sources"))]
            links = self._links(context)
            reach = {t: self._reach(links, t) for t in self.targets}
            sources = {t: [self._entry_key(e) for e in self._entries(t, "sources", context)
                           if self._is_scanned(e)] for t in targets}
            searches = {t: self._search(t, context, reach[t]) for t in self.targets}
            # Configurations often differ only in flags, so share the slow part.
            signature = (tuple((t, tuple(s)) for t, s in sources.items()), tuple(searches.items()))
            if signature not in collected:
                collected[signature] = self._collect(sources, searches)
            for target, uses in collected[signature].items():
                if self.reads:
                    uses = uses + self._missed(target, context, {u.header for u in uses})
                for use in uses:
                    self._classify(use, target, context, links, reach, found, active)
                complete = sources.get(target) and all(
                    e.resolved for e in self._entries(target, "sources", context))
                if complete:
                    self._find_unused(target, uses, context, links, found, active, used)
        self._finish(found, active, used)
        return self.report

    @staticmethod
    def _is_scanned(entry: PathEntry) -> bool:
        """Compiled files and the project's headers, but no listed SDK headers."""
        suffix = Path(entry.path).suffix.lower()
        return entry.resolved and (suffix in COMPILED_SUFFIXES or (
            suffix in HEADER_SUFFIXES and not os.path.isabs(entry.path)))

    def _classify(self, use: _Use, target: str, context: _Context,
                  links: Dict[str, Dict[str, _Link]], reach: Dict[str, Dict[str, Tuple[str, ...]]],
                  found: Dict, active: Dict) -> None:
        direct = links.get(target, {})
        if len(use.owners) == 1:
            owner = use.owners[0]
            if self.record and owner in self.g:
                file, _, line = use.chain[-1].rpartition(":")
                add_evidence(self.g, target, owner, Evidence(
                    "header", "", file or line, int(line) if file else 0,
                    join_conditions(use.terms),
                    origin="tlog" if use.resolution == "tlog" else "include-scan"))
        if any(o in direct for o in use.owners):
            return
        via: Tuple[str, ...] = ()
        if len(use.owners) > 1:
            kind, owner = "ambiguous", ""
        elif use.owners[0] in reach[target]:
            kind, owner = "transitive-only", use.owners[0]
            via = reach[target][owner]
        elif use.owners[0] not in self.g and use.resolution == "include-path":
            # A package that only other packages depend on: its include path
            # can only have arrived through one of them.
            kind, owner = "transitive-only", use.owners[0]
        else:
            kind, owner = "undeclared", use.owners[0]
        key = (kind, target, use.owners)
        finding = found.setdefault(key, Finding(
            kind, target, owner, use.owners if not owner else (), use.method, via=via))
        _add_once(active.setdefault(key, []), context)

        confidence = _OWNER_CONFIDENCE.get(use.method, "low")
        if use.resolution == "guessed" or kind == "ambiguous":
            confidence = "low"
        elif use.resolution == "tlog":
            confidence = "medium"  # the compiler read it, but maybe through a foreign header
        confirmed = self._confirmed(use, target, context)
        if confirmed is not None and kind != "ambiguous" and use.resolution != "tlog":
            confidence = "high" if confirmed else "low"
        new = IncludeEvidence(use.chain, self.names[use.header], join_conditions(use.terms),
                              use.resolution, confidence, confirmed)
        for i, old in enumerate(finding.evidence):
            if (old.chain, old.header) == (new.chain, new.header):
                # Another configuration: keep what is known best.
                if new.confirmed or (old.confirmed is False and new.confirmed is None):
                    finding.evidence[i] = new
                return
        finding.evidence.append(new)

    def _find_unused(self, target: str, uses: List[_Use], context: _Context,
                     links: Dict[str, Dict[str, _Link]], found: Dict, active: Dict,
                     used: Set[Tuple[str, str]]) -> None:
        direct = links.get(target, {})
        owners = {o for use in uses for o in use.owners}
        for dep, link in direct.items():
            if link.interface_only or not self._has_headers(dep):
                continue
            # What `dep` passes on counts too, unless it is linked directly anyway.
            passed_on = {v for v, path in self._reach(links, dep).items()
                         if links[dep][(path + (v,))[0]].passes_on} - set(direct)
            if dep in owners or not owners.isdisjoint(passed_on):
                used.add((target, dep))
                continue
            key = ("possibly-unused", target, (dep,))
            found.setdefault(key, Finding("possibly-unused", target, dep, evidence=[
                IncludeEvidence((link.site,))]))
            _add_once(active.setdefault(key, []), context)

    def _has_headers(self, node: str) -> bool:
        return node in self.with_headers

    def _finish(self, found: Dict, active: Dict, used: Set[Tuple[str, str]]) -> None:
        for key, finding in found.items():
            if finding.kind == "possibly-unused" and (finding.target, finding.owner) in used:
                continue
            finding.confidence = max((e.confidence for e in finding.evidence), key=_CONFIDENCE.index)
            finding.active_in = tuple(self._labels(active[key]))
            finding.evidence.sort(key=lambda e: -_CONFIDENCE.index(e.confidence))
            self.report.findings.append(finding)
        self.report.findings.sort(key=lambda f: (KINDS.index(f.kind), f.target, f.owner, f.candidates))
        self.report.unresolved = [self.unresolved[k] for k in sorted(self.unresolved)]
        unknown = [t for t in self.targets
                   if any(not e.resolved for e in self.g.nodes[t].get("sources", ()))
                   and not any(e.preset for e in self.g.nodes[t].get("sources", ()))]
        if unknown:
            more = ", ..." if len(unknown) > 5 else ""
            self.report.warnings.append(
                f"some source files of {len(unknown)} target{'s' if len(unknown) > 1 else ''} are "
                f"unknown, use --preset or --build-dir: {', '.join(sorted(unknown)[:5])}{more}")

    def _labels(self, contexts: List[_Context]) -> List[str]:
        labels = []
        for build in self.builds:
            configs = [c.config for c in contexts if c.preset == build.name]
            if configs == build.configs:
                labels.append(build.name)
            else:
                labels += [f"{build.name}/{c}" for c in configs]
        return labels


def _type_parts(node: dict) -> List[str]:
    return node.get("type", "").replace(":", ",").split(",")


def _add_once(items: list, item: object) -> None:
    if item not in items:
        items.append(item)


def analyze_includes(g: nx.DiGraph, root: Path, builds: Iterable[Build] = (),
                     tlog: bool = False, record: bool = True) -> Report:
    """Find includes that do not match the declared links.

    Adds a `header` relation to `g` for every header a target uses from
    another one, and stores the findings in the graph attributes. Without
    `record`, the graph stays as it is.
    """
    analysis = IncludeAnalysis(g, root, list(builds), tlog, record)
    report = analysis.run()
    report.analysis = analysis
    if not record:
        return report
    g.graph["findings"] = [asdict(f) for f in report.findings]
    g.graph["unresolved_includes"] = [asdict(u) for u in report.unresolved]
    return report
