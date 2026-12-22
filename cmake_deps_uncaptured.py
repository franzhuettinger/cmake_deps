"""
cmake_deps_uncaptured.py - Find C and C++ files that belong to no target.

Categories:
  orphan         in no target and not included by anything that is
  included-only  in no target, but reached through #include
  inactive       only in a target under a condition that holds in none of the
                 configured builds, or only included by such a file
"""
from __future__ import annotations

import fnmatch
import os
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Deque, Dict, Iterable, Iterator, List, Optional, Sequence, Set, Tuple

from cmake_deps_findings import COMPILED_SUFFIXES, HEADER_SUFFIXES, IncludeAnalysis
from cmake_deps_includes import Include

CATEGORIES = ("orphan", "inactive", "included-only")
_SKIPPED_DIRS = frozenset({".git", ".hg", ".svn", "CMakeFiles"})


@dataclass(frozen=True)
class FileInclude:
    """An #include of an orphan. The include path is unknown, so `headers` is
    only certain if `resolution` is "including-file"."""
    line: int
    text: str
    headers: Tuple[str, ...]
    resolution: str  # including-file, guessed, ambiguous or not-found


@dataclass(frozen=True)
class UncapturedFile:
    file: str
    category: str
    confidence: str
    targets: Tuple[str, ...] = ()     # inactive: where it is listed; orphan: where it may belong
    condition: str = ""               # inactive: the condition of that target's entry
    included_by: str = ""             # first "file:line" that includes it
    depends_on: Tuple[str, ...] = ()  # orphan: owners of the headers it includes
    includes: Tuple[FileInclude, ...] = ()
    mentioned_in: str = ""            # orphan: "file:line" of an unknown command naming it

    @property
    def is_header(self) -> bool:
        return Path(self.file).suffix.lower() in HEADER_SUFFIXES


def _project_files(root: Path, exclude: Sequence[str], build_dirs: Set[str]) -> Iterator[str]:
    """C and C++ files below `root`, relative with '/', without build directories."""
    patterns = [p.replace("\\", "/").rstrip("/") for p in exclude]

    def excluded(path: str) -> bool:
        return any(fnmatch.fnmatch(path, p) for p in patterns)

    for directory, subdirs, files in os.walk(root):
        relative = Path(directory).relative_to(root).as_posix()
        prefix = "" if relative == "." else f"{relative}/"
        subdirs[:] = sorted(
            d for d in subdirs
            if d not in _SKIPPED_DIRS and not excluded(prefix + d)
            and os.path.join(directory, d) not in build_dirs
            and not os.path.isfile(os.path.join(directory, d, "CMakeCache.txt")))
        for name in sorted(files):
            if os.path.splitext(name)[1].lower() in COMPILED_SUFFIXES | HEADER_SUFFIXES \
                    and not excluded(prefix + name):
                yield prefix + name


class _Search:
    def __init__(self, analysis: IncludeAnalysis, exclude: Sequence[str]):
        self.analysis = analysis
        root = analysis.root
        build_dirs = {str(b.directory) for b in analysis.builds if b.directory}
        self.files = {analysis.key(str(root / f)): f
                      for f in _project_files(root, exclude, build_dirs)}
        self.by_name: Dict[str, List[str]] = {}  # file name -> keys
        for key in self.files:
            self.by_name.setdefault(os.path.basename(key), []).append(key)

    def resolve(self, include: Include, file: str) -> FileInclude:
        """Find the headers of an #include without knowing the include path."""
        analysis = self.analysis
        if include.quoted:
            path = os.path.join(os.path.dirname(analysis.path(file)), include.name)
            if os.path.isfile(path):
                return self._result(include, [analysis.key(path)], "including-file")
        found = {analysis.key(p) for p in (os.path.join(analysis.path(d), include.name)
                                           for d in analysis.include_dirs()) if os.path.isfile(p)}
        if not found and not include.name.startswith("."):
            # Any project file whose path ends like this
            suffix = os.sep + os.path.normpath(analysis.key_of_text(include.name))
            found = {k for k in self.by_name.get(os.path.basename(suffix), ()) if k.endswith(suffix)}
        if not found:
            return FileInclude(include.line, include.name, (), "not-found")
        return self._result(include, sorted(found), "guessed" if len(found) == 1 else "ambiguous")

    def _result(self, include: Include, keys: List[str], resolution: str) -> FileInclude:
        return FileInclude(include.line, include.name,
                           tuple(self.analysis.names[k] for k in keys), resolution)

    def includes(self, file: str) -> List[FileInclude]:
        """Project headers and missing quoted ones; system headers are left out."""
        out = []
        for include in self.analysis.scan(file):
            if include.macro:
                out.append(FileInclude(include.line, include.name, (), "not-found"))
                continue
            if not include.quoted and self.analysis.is_system_name(include.name):
                continue
            result = self.resolve(include, file)
            if result.headers or include.quoted:
                out.append(result)
        return out

    def reach(self, start: Iterable[str], known: Dict[str, str]) -> Dict[str, str]:
        """Files included from `start` that are not in `known` -> including line."""
        found: Dict[str, str] = {}
        queue: Deque[str] = deque(start)
        done = set(queue)
        while queue:
            file = queue.popleft()
            for include in self.includes(file):
                if len(include.headers) != 1:
                    continue
                header = self.analysis.key(self.analysis.path_of_id(include.headers[0]))
                if header == file or header in known:
                    continue
                found.setdefault(header, f"{self.analysis.names[file]}:{include.line}")
                if header not in done:
                    done.add(header)
                    queue.append(header)
        return found


def find_uncaptured(analysis: IncludeAnalysis, exclude: Sequence[str] = (),
                    mentioned: Optional[Dict[str, str]] = None) -> List[UncapturedFile]:
    """Files of the project in no target, judged over all builds of `analysis`.

    `mentioned` maps files to the calls of unknown commands that name them.
    """
    search = _Search(analysis, exclude)
    g = analysis.g
    active: Set[str] = set()
    listed: Dict[str, List[Tuple[str, str]]] = {}  # file -> (target, condition)
    unknown: Dict[str, Set[str]] = {}  # directory -> targets with unknown sources
    examined = bool(analysis.builds)
    for name, d in g.nodes(data=True):
        entries = d.get("sources", ())
        observed = any(e.preset for e in entries)
        for e in entries:
            if not e.resolved:
                if not observed and d.get("defined_in"):
                    directory = os.path.dirname(analysis.path_of_id(d["defined_in"]))
                    unknown.setdefault(analysis.key(directory), set()).add(name)
                continue
            key = analysis.key(analysis.path_of_id(e.path))
            if e.preset or not examined:
                active.add(key)
            else:
                listed.setdefault(key, []).append((name, e.condition))

    # Files used by active sources, as found by the include analysis and tlogs
    included: Dict[str, str] = {}
    queue = deque(active)
    done = set(active)
    while queue:
        file = queue.popleft()
        for header, line in analysis.included.get(file, {}).items():
            if header not in done:
                done.add(header)
                included[header] = f"{analysis.names[file]}:{line}"
                queue.append(header)
    for reads in analysis.reads.values():
        for logs in reads.values():
            for source, read in logs.items():
                for key in read:
                    if key not in done and key in search.files:
                        done.add(key)
                        included[key] = analysis.names.get(source, "")
    inactive = [k for k in listed if k not in done]
    by_inactive = search.reach(inactive, included)

    out: List[UncapturedFile] = []
    orphans: List[str] = []
    for key, file in search.files.items():
        if key in active:
            continue
        if key in included:
            out.append(UncapturedFile(file, "included-only", "medium", included_by=included[key]))
        elif key in listed:
            targets = tuple(sorted({t for t, _ in listed[key]}))
            conditions = sorted({c for _, c in listed[key] if c})
            out.append(UncapturedFile(file, "inactive", "medium", targets, " OR ".join(
                f"({c})" if len(conditions) > 1 else c for c in conditions)))
        elif key in by_inactive:
            out.append(UncapturedFile(file, "inactive", "medium", included_by=by_inactive[key]))
        else:
            orphans.append(key)

    by_orphan = search.reach(orphans, included)
    mentioned = mentioned or {}
    # If an unknown command compiles a file, its headers are in use as well.
    uncertain = {} if examined else search.reach(
        [k for k in orphans if search.files[k] in mentioned], included)
    for key in orphans:
        includes = tuple(search.includes(key))
        owners = {o for i in includes for h in i.headers if i.resolution != "ambiguous"
                  for o in analysis.owners(analysis.key(analysis.path_of_id(h)))[0]}
        candidates = {t for p in Path(key).parents for t in unknown.get(str(p), ())}
        mention = mentioned.get(search.files[key], "")
        if examined:
            confidence = "low" if candidates else "high"
        else:
            confidence = "low" if candidates or mention or key in uncertain else "medium"
        out.append(UncapturedFile(search.files[key], "orphan", confidence,
                                  tuple(sorted(candidates)), "", by_orphan.get(key, ""),
                                  tuple(sorted(owners)), includes, mention))
    return sorted(out, key=lambda f: (CATEGORIES.index(f.category), f.file))
