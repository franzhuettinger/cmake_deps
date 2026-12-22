"""
cmake_deps_build.py - Read an existing CMake build directory.

Two sources are used, and nothing is executed:
  * the trace file cmake-deps-trace.json: every command CMake ran, with
    expanded arguments, including those inside wrapper functions
  * the File API reply: sources, include paths and defines per configuration

The File API is not used for link edges: its `dependencies` mix direct and
transitive ones and omit imported and interface libraries.
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Set, Tuple

from cmake_deps_conditions import Terms
from cmake_deps_model import file_id, path_key

TRACE_FILE = "cmake-deps-trace.json"
QUERY_FILE = ".cmake/api/v1/query/client-cmake-deps/codemodel-v2"
_REPLY_DIR = ".cmake/api/v1/reply"

# Commands from the trace that have a handler in the analyzer. The packages
# among them run other commands internally, which are not part of the project.
_PACKAGE_COMMANDS = frozenset({
    "find_package", "pkg_check_modules", "pkg_search_module", "fetchcontent_declare",
    "externalproject_add", "cpmaddpackage", "cpmfindpackage"})
_REPLAYED = _PACKAGE_COMMANDS | {
    "add_library", "add_executable", "add_custom_target", "add_dependencies",
    "target_link_libraries", "target_sources", "target_include_directories"}
# Whatever runs inside these commands is not part of the project either.
_OPAQUE = _PACKAGE_COMMANDS | {
    "project", "enable_language", "try_compile", "try_run", "fetchcontent_makeavailable"}
_INCLUSIONS = frozenset({"include", "add_subdirectory"})

_CACHE_RE = re.compile(r"^([^#/:=][^:=]*):[A-Z]+=(.*)$", re.M)
_CONAN_VARIABLE_RE = re.compile(r"^.+?_(PACKAGE_FOLDER|INCLUDE_DIRS)_([A-Z0-9_]+)$")
_TARGET_TYPES = {
    "EXECUTABLE": "executable", "STATIC_LIBRARY": "library:static",
    "SHARED_LIBRARY": "library:shared", "MODULE_LIBRARY": "library:module",
    "OBJECT_LIBRARY": "library:object", "INTERFACE_LIBRARY": "library:interface",
    "UTILITY": "custom"}


class BuildError(Exception):
    """A build directory cannot be read or created; the message is for the user."""


# --------------------------------------------------------------------------- #
# Data
# --------------------------------------------------------------------------- #
Site = Tuple[Path, int]  # file and line


@dataclass(frozen=True)
class TraceCommand:
    """A command that belongs to the project.

    `site` is where the project calls it: for a command inside a wrapper
    function, the outermost call of that function. `origin` is where the
    command itself is written. `callers` lists all project files and lines
    on the call stack, outermost first.
    """
    name: str
    args: Tuple[str, ...]
    site: Site
    origin: Site
    source_dir: Path
    callers: Tuple[Site, ...]


@dataclass(frozen=True)
class Inclusion:
    """A project file run by include() or add_subdirectory()."""
    relation: str
    site: Site
    file: Path
    callers: Tuple[Site, ...]


@dataclass
class Package:
    """What find_package() found."""
    version: str = ""
    conan: bool = False
    include_dirs: List[Tuple[str, Path]] = field(default_factory=list)  # (config, directory)


@dataclass(frozen=True)
class Item:
    """A source file, include directory or define of a target; config '' means all."""
    value: str
    config: str = ""
    site: Optional[Site] = None


@dataclass
class BuildTarget:
    name: str
    type: str
    configs: List[str] = field(default_factory=list)
    site: Optional[Site] = None
    sources: List[Item] = field(default_factory=list)
    include_dirs: List[Item] = field(default_factory=list)
    defines: List[Item] = field(default_factory=list)


@dataclass
class Build:
    """One configured build directory; `name` is the preset or the directory."""
    name: str
    directory: Optional[Path]
    configs: List[str] = field(default_factory=lambda: [""])
    system: str = ""
    has_trace: bool = False
    has_reply: bool = False
    commands: List[TraceCommand] = field(default_factory=list)
    inclusions: List[Inclusion] = field(default_factory=list)
    packages: Dict[str, Package] = field(default_factory=dict)
    targets: List[BuildTarget] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)

    def evaluate(self, terms: Terms) -> Optional[Tuple[Terms, List[str]]]:
        """Decide generator expression conditions for this build.

        Returns the conditions that remain open and the configurations in
        which the rest holds ([""] for all), or None if it never holds.
        """
        remaining: List[str] = []
        configs = list(self.configs)
        for term in terms:
            negated = term.startswith("NOT CONFIG:")
            kind, _, value = term[4 if negated else 0:].partition(":")
            names = {v.lower() for v in value.split(",")}
            if kind == "CONFIG":
                configs = [c for c in configs if (c.lower() in names) != negated]
            elif kind == "PLATFORM_ID" and self.system:
                if self.system.lower() not in names:
                    return None
            elif term == "INSTALL_INTERFACE":
                return None
            elif term != "BUILD_INTERFACE":
                remaining.append(term)
        if not configs:
            return None
        return tuple(remaining), [""] if configs == self.configs else configs


# --------------------------------------------------------------------------- #
# Paths
# --------------------------------------------------------------------------- #
class _Paths:
    """Maps paths as CMake wrote them to resolved ones and tells project files apart.

    CMake keeps the spelling it was called with, e.g. through a symbolic link,
    so known prefixes are replaced instead of resolving every single path.
    """

    def __init__(self, root: Path, build: Path):
        self.root = root
        self.build = build
        self.excluded = [build] if build != root else [root / "CMakeFiles", root / ".cmake"]
        self._prefixes: List[Tuple[str, Path]] = []
        self._cache: Dict[str, Tuple[Path, bool]] = {}

    def add_prefix(self, written: str, actual: Path) -> None:
        if written:
            self._prefixes.append((path_key(Path(written)), actual))
            self._prefixes.sort(key=lambda p: -len(p[0]))  # most specific first

    def _lookup(self, text: str) -> Tuple[Path, bool]:
        if text not in self._cache:
            path = Path(os.path.normpath(text))
            key = path_key(path)
            for prefix, actual in self._prefixes:
                if key == prefix or key.startswith(prefix.rstrip(os.sep) + os.sep):
                    rest = str(path)[len(prefix):].lstrip(os.sep)
                    path = actual / rest if rest else actual
                    break
            in_project = _is_below(path, self.root) and \
                not any(_is_below(path, x) for x in self.excluded)
            self._cache[text] = path, in_project
        return self._cache[text]

    def actual(self, text: str) -> Path:
        return self._lookup(text)[0]

    def in_project(self, text: str) -> bool:
        return self._lookup(text)[1]


def _is_below(path: Path, directory: Path) -> bool:
    key, parent = path_key(path), path_key(directory)
    return key == parent or key.startswith(parent.rstrip(os.sep) + os.sep)


# --------------------------------------------------------------------------- #
# Trace
# --------------------------------------------------------------------------- #
class _Frame:
    """A command on the call stack with what its nested commands inherit."""
    __slots__ = ("cmd", "site", "origin", "list_dir", "callers", "foreign", "visible")

    def __init__(self, entry: dict, parent: Optional[_Frame], paths: _Paths):
        text = entry["file"]
        file, in_project = paths.actual(text), paths.in_project(text)
        self.cmd = entry["cmd"].lower()
        self.origin: Site = (file, entry["line"])
        self.callers: Tuple[Site, ...] = parent.callers if parent else ()
        if in_project:
            self.callers += (self.origin,)
        # `frame` restarts at 1 in the CMakeLists.txt of every directory.
        self.list_dir: Path = file.parent if entry.get("frame", 1) == 1 or not parent \
            else parent.list_dir
        self.foreign: bool = parent is not None and (parent.foreign or parent.cmd in _OPAQUE)
        in_function = parent is not None and parent.cmd not in _INCLUSIONS
        # Functions of packages count if the project calls them.
        self.visible: bool = in_project or (in_function and parent.visible)
        self.site: Site = parent.site if in_function and parent.visible else self.origin


def _read_trace(path: Path, build: Build, paths: _Paths) -> None:
    """Fill `build` with the project's commands, inclusions and packages."""
    stack: List[_Frame] = []
    packages: List[str] = []  # per stack level: package being loaded there
    inclusions: Set[Tuple[Site, Path]] = set()
    with path.open(encoding="utf-8", errors="replace") as lines:
        for number, line in enumerate(lines):
            try:
                entry = json.loads(line)
            except ValueError:
                build.warnings.append(f"{path.name} is incomplete: line {number + 1} cannot be "
                                      "read, the rest is ignored")
                return
            if number == 0:
                version = entry.get("version", {}).get("major")
                if version != 1:
                    raise BuildError(f"{path}: unsupported trace format (version {version})")
                continue
            if "cmd" not in entry:
                continue
            depth = entry.get("global_frame", entry.get("frame", 1)) - 1
            del stack[depth:], packages[depth:]
            parent = stack[-1] if stack else None
            frame = _Frame(entry, parent, paths)
            args = entry["args"]
            package = packages[-1] if packages else ""
            stack.append(frame)
            packages.append(args[0] if frame.cmd == "find_package" and args else package)
            if package and frame.cmd == "set":
                _read_package_variable(args, frame.origin[0], build, package)
            if frame.foreign or not frame.visible:
                continue
            if parent and parent.cmd in _INCLUSIONS and (parent.site, frame.origin[0]) not in inclusions:
                inclusions.add((parent.site, frame.origin[0]))
                if parent.visible and parent.origin[0] != frame.origin[0]:
                    build.inclusions.append(
                        Inclusion(parent.cmd, parent.site, frame.origin[0], parent.callers))
            if frame.cmd in _REPLAYED:
                build.commands.append(TraceCommand(frame.cmd, tuple(args), frame.site, frame.origin,
                                                   frame.list_dir, frame.callers))


def _read_package_variable(args: List[str], file: Path, build: Build, package: str) -> None:
    """Version and Conan data from the files that find_package(`package`) loads."""
    if len(args) < 2:
        return
    name = file.name.lower()
    if args[0] == "PACKAGE_VERSION" and name.endswith("version.cmake"):
        build.packages.setdefault(package, Package()).version = args[1]
    elif name.endswith("-data.cmake"):  # written by Conan's CMakeDeps generator
        m = _CONAN_VARIABLE_RE.match(args[0])
        if m:
            info = build.packages.setdefault(package, Package())
            info.conan = True
            if m.group(1) == "INCLUDE_DIRS":
                config = next((c for c in build.configs if c.upper() == m.group(2)),
                              m.group(2).capitalize())
                for item in ";".join(args[1:]).split(";"):
                    if item and (config, Path(item)) not in info.include_dirs:
                        info.include_dirs.append((config, Path(item)))


# --------------------------------------------------------------------------- #
# File API
# --------------------------------------------------------------------------- #
def _load_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise BuildError(f"Cannot read {path}: {e}") from e


def _find_codemodel(reply: Path) -> Optional[dict]:
    # The reply with the lexicographically last name is the current one.
    index = max(reply.glob("index-*.json"), default=None, key=lambda p: p.name)
    if index is None:
        return None
    for obj in _load_json(index).get("objects", []):
        if obj.get("kind") == "codemodel" and obj["version"]["major"] == 2:
            return _load_json(reply / obj["jsonFile"])
    return None


def _backtrace_site(target: dict, index: Optional[int], source: Path, paths: _Paths) -> Optional[Site]:
    """Project location of a backtrace node: the outermost function call."""
    graph = target.get("backtraceGraph", {})
    nodes, commands = graph.get("nodes", []), graph.get("commands", [])
    site = None
    while index is not None and index < len(nodes) and "command" in nodes[index]:
        node = nodes[index]
        if commands[node["command"]].lower() in _INCLUSIONS:
            break
        site = paths.actual(str(source / graph["files"][node["file"]])), node.get("line", 0)
        index = node.get("parent")
    return site


def _read_codemodel(model: dict, reply: Path, build: Build, paths: _Paths) -> None:
    source = Path(model["paths"]["source"])
    build.configs = [c["name"] for c in model["configurations"]] or [""]
    # target -> attribute -> config -> items in their original order
    found: Dict[str, Dict[str, Dict[str, List[Item]]]] = {}
    targets: Dict[str, BuildTarget] = {}
    for configuration in model["configurations"]:
        config = configuration["name"]
        for ref in configuration["targets"]:
            data = _load_json(reply / ref["jsonFile"])
            if data.get("isGeneratorProvided") or \
                    not paths.in_project(str(source / data["paths"]["source"])):
                continue  # ALL_BUILD, ZERO_CHECK, ... or a fetched project

            def site(entry: dict, data: dict = data) -> Optional[Site]:
                return _backtrace_site(data, entry.get("backtrace"), source, paths)

            name = data["name"]
            target = targets.setdefault(name, BuildTarget(
                name, _TARGET_TYPES.get(data["type"], "library"), site=site(data)))
            target.configs.append(config)
            groups = data.get("compileGroups", [])
            lists = {
                "sources": [Item(str(paths.actual(str(source / s["path"]))), site=site(s))
                            for s in data.get("sources", ()) if _is_real_source(s)],
                "include_dirs": [Item(str(paths.actual(str(source / i["path"]))), site=site(i))
                                 for g in groups for i in g.get("includes", ())],
                "defines": [Item(d["define"], site=site(d))
                            for g in groups for d in g.get("defines", ())],
            }
            for attribute, items in lists.items():
                found.setdefault(name, {}).setdefault(attribute, {})[config] = \
                    list(dict.fromkeys(items))
    for name, target in targets.items():
        everywhere = target.configs == build.configs
        for attribute, per_config in found[name].items():
            setattr(target, attribute, _merge_configs(per_config, everywhere,
                                                      ordered=attribute == "include_dirs"))
        build.targets.append(target)


def _is_real_source(source: dict) -> bool:
    """Generators add custom command rules and CMakeLists.txt to the sources."""
    path = source["path"]
    return not (source.get("isGenerated") and path.endswith(".rule")) \
        and Path(path).name != "CMakeLists.txt"


def _merge_configs(per_config: Dict[str, List[Item]], everywhere: bool, ordered: bool) -> List[Item]:
    """Combine items per configuration; config '' stands for all configurations.

    With `ordered`, lists are only combined if they are identical, because
    the search order within each configuration has to survive.
    """
    lists = list(per_config.values())
    if ordered:
        if everywhere and all(items == lists[0] for items in lists):
            return lists[0]
        return [Item(i.value, config, i.site) for config, items in per_config.items() for i in items]
    out: List[Item] = []
    for item in dict.fromkeys(i for items in lists for i in items):
        configs = [c for c, items in per_config.items() if item in items]
        if everywhere and len(configs) == len(per_config):
            configs = [""]
        out += [Item(item.value, c, item.site) for c in configs]
    return out


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #
def load_build(directory: Path, root: Path, name: str = "") -> Build:
    """Read `directory`, a build directory of the project in `root`."""
    directory, root = directory.resolve(), root.resolve()
    cache_file = directory / "CMakeCache.txt"
    if not cache_file.is_file():
        raise BuildError(f"{directory} is not a CMake build directory (no CMakeCache.txt)")
    cache = dict(_CACHE_RE.findall(cache_file.read_text(encoding="utf-8", errors="replace")))
    home = cache.get("CMAKE_HOME_DIRECTORY", "")
    if path_key(Path(home).resolve()) != path_key(root):
        raise BuildError(f"{directory} belongs to {home}, not to {root}")

    paths = _Paths(root, directory)
    paths.add_prefix(home, root)
    paths.add_prefix(cache.get("CMAKE_CACHEFILE_DIR", ""), directory)

    build = Build(name or file_id(directory, root), directory)
    types = cache.get("CMAKE_CONFIGURATION_TYPES") or cache.get("CMAKE_BUILD_TYPE", "")
    build.configs = [c for c in types.split(";") if c] or [""]
    build.system = _system_name(directory)

    trace = directory / TRACE_FILE
    model = _find_codemodel(directory / _REPLY_DIR)
    if model is None and not trace.is_file():
        raise BuildError(
            f"{directory} has neither a File API reply nor {TRACE_FILE}. Create them with\n"
            f"  cmake -E make_directory {_quoted(directory / Path(QUERY_FILE).parent)}\n"
            f"  cmake -E touch {_quoted(directory / QUERY_FILE)}\n"
            f"  cmake {' '.join(trace_options(directory))} {_quoted(directory)}")
    if model:
        build.has_reply = True
        paths.add_prefix(model["paths"]["source"], root)
        paths.add_prefix(model["paths"]["build"], directory)
        _read_codemodel(model, directory / _REPLY_DIR, build, paths)
    else:
        build.warnings.append("no File API reply: sources, include paths and defines per "
                              "configuration are missing")
    if trace.is_file():
        build.has_trace = True
        _read_trace(trace, build, paths)
        _check_age(trace, build, root)
    else:
        build.warnings.append("no trace file: links cannot be checked, and targets from wrapper "
                              "functions have no links")
    return build


def trace_options(directory: Path) -> List[str]:
    return ["--trace-expand", "--trace-format=json-v1",
            f"--trace-redirect={directory / TRACE_FILE}"]


def _quoted(path: Path) -> str:
    return f'"{path}"' if " " in str(path) else str(path)


def _system_name(directory: Path) -> str:
    """CMAKE_SYSTEM_NAME, e.g. Windows, Linux or Darwin; '' if unknown."""
    for file in sorted(directory.glob("CMakeFiles/*/CMakeSystem.cmake"), reverse=True):
        m = re.search(r'set\(CMAKE_SYSTEM_NAME "([^"]+)"\)',
                      file.read_text(encoding="utf-8", errors="replace"))
        if m:
            return m.group(1)
    return ""


def _check_age(trace: Path, build: Build, root: Path) -> None:
    """Warn if a project file changed after the trace was written."""
    written = trace.stat().st_mtime
    files: Iterable[Path] = dict.fromkeys(
        [root / "CMakeLists.txt"] + [i.file for i in build.inclusions])
    changed = [f for f in files if f.is_file() and f.stat().st_mtime > written]
    if changed:
        more = f" (and {len(changed) - 1} more)" if len(changed) > 1 else ""
        build.warnings.append(f"{file_id(changed[0], root)}{more} changed after the last "
                              "configure run, results may be outdated")
