#!/usr/bin/env python3
# /// script
# requires-python = ">=3.9"
# dependencies = ["networkx", "rich", "typer"]
# ///
"""
cmake_deps.py - Recursively determine the dependencies of a CMake project.

Static analysis (no configure run required, --build-dir and --preset add
the results of one, see cmake_deps_build):
  * follows add_subdirectory() and include() recursively
  * collects targets (add_library / add_executable / add_custom_target)
  * collects target_link_libraries() and add_dependencies()
  * collects external packages: find_package(), pkg_check_modules(),
    pkg_search_module(), FetchContent_Declare(), ExternalProject_Add(),
    CPMAddPackage(), CPMFindPackage()

Optional, each in its own module:
  * --includes: headers used without linking their target (cmake_deps_findings)
  * --uncaptured: files that belong to no target (cmake_deps_uncaptured)
  * --check: exit code and baseline file for CI (cmake_deps_check)

Note: conditions are recorded as text but not evaluated, so all if()/else()
branches appear in the result (over-approximation).
Variables are only resolved from plain set(), list(APPEND|PREPEND) and
file(GLOB) calls.

Libraries:
  networkx   - graph, transitivity, cycles, JSON export
  rich       - tree/table output
  typer      - CLI

Install: uv tool install .   (or: pip install .)
"""
from __future__ import annotations

import fnmatch
import glob
import json
import os
import re
import sys
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Dict, Iterable, Iterator, List, Optional, Tuple

import networkx as nx
import typer
from networkx.readwrite import json_graph
from rich.console import Console
from rich.markup import escape
from rich.table import Table
from rich.tree import Tree

from cmake_deps_build import Build, BuildError, load_build
from cmake_deps_check import (EXIT_CODE, CheckResult, check_report, load_baseline,
                              write_baseline)
from cmake_deps_conditions import (ConditionStack, Terms, expand_genex, join_terms, merge_terms,
                                   split_items)
from cmake_deps_findings import COMPILED_SUFFIXES, HEADER_SUFFIXES, Report, analyze_includes
from cmake_deps_html import render_html
from cmake_deps_model import (FILE_RELATIONS, LINK_RELATIONS, LIST_ATTRIBUTES, SCHEMA_VERSION,
                              DefineEntry, Evidence, Kind, PathEntry, activity_text, add_evidence,
                              edge_description, edge_relations, edge_sites, edge_text, file_id, has_relation,
                              path_key, plain_graph, relation_subgraph, set_activity, summarize_edges)
from cmake_deps_presets import configure_preset
from cmake_deps_sources import VISIBILITIES, definition_sources, target_sources_groups
from cmake_deps_uncaptured import CATEGORIES, UncapturedFile, find_uncaptured

try:  # Python >= 3.9
    from typing import Annotated
except ImportError:  # pragma: no cover
    from typing_extensions import Annotated

console = Console()
app = typer.Typer(add_completion=False, help=__doc__.strip().split("\n\n")[0])

# --------------------------------------------------------------------------- #
# Constants
# --------------------------------------------------------------------------- #
_VAR_RE = re.compile(r"\$\{([A-Za-z0-9_.+-]+)\}")
_VAR_TOKEN_RE = re.compile(r"(\$\{|\})")
_GLOB_CHARS = frozenset("*?[")

# target_link_libraries(): visibility keywords and their normalized form
_TLL_VISIBILITY = {
    "PUBLIC": "PUBLIC", "PRIVATE": "PRIVATE", "INTERFACE": "INTERFACE",
    "LINK_PUBLIC": "PUBLIC", "LINK_PRIVATE": "PRIVATE",
    "LINK_INTERFACE_LIBRARIES": "INTERFACE",
}
# target_link_libraries(): keywords that restrict the next item to configurations
_TLL_CONFIG_KEYWORDS: dict[str, Terms] = {
    "debug": ("CONFIG:Debug",), "optimized": ("NOT CONFIG:Debug",), "general": ()}

_FILE_SUFFIXES = COMPILED_SUFFIXES | HEADER_SUFFIXES

# Evidence shown per finding in the terminal
_MAX_EVIDENCE = 3
# Evidence per finding in the HTML export
_MAX_HTML_EVIDENCE = 20
# Characters of a condition shown in the terminal and in DOT labels
_MAX_CONDITION = 80
# Files shown per category of --uncaptured
_MAX_FILES = 20

# A file is analyzed again for every other directory or condition it is
# included from. The limit keeps nested conditional includes from exploding.
MAX_CONTEXTS_PER_FILE = 200

_TARGET_TYPES = ("STATIC", "SHARED", "MODULE", "INTERFACE", "OBJECT", "IMPORTED", "ALIAS")

# find_package() keywords that end a component list
_FIND_PACKAGE_KEYWORDS = {
    "EXACT", "QUIET", "MODULE", "CONFIG", "NO_MODULE", "NO_POLICY_SCOPE", "GLOBAL",
    "REGISTRY_VIEW", "NAMES", "CONFIGS", "HINTS", "PATHS", "PATH_SUFFIXES",
    "NO_DEFAULT_PATH", "NO_PACKAGE_ROOT_PATH", "NO_CMAKE_PATH",
    "NO_CMAKE_ENVIRONMENT_PATH", "NO_SYSTEM_ENVIRONMENT_PATH",
    "NO_CMAKE_PACKAGE_REGISTRY", "NO_CMAKE_BUILDS_PATH", "NO_CMAKE_SYSTEM_PATH",
    "NO_CMAKE_INSTALL_PREFIX", "NO_CMAKE_SYSTEM_PACKAGE_REGISTRY",
    "CMAKE_FIND_ROOT_PATH_BOTH", "ONLY_CMAKE_FIND_ROOT_PATH",
    "NO_CMAKE_FIND_ROOT_PATH", "BYPASS_PROVIDER",
}
# find_package() keywords that start a component list
_FIND_PACKAGE_COMPONENT_KEYWORDS = {"COMPONENTS", "OPTIONAL_COMPONENTS", "REQUIRED"}

_PKG_CONFIG_KEYWORDS = {"REQUIRED", "QUIET", "IMPORTED_TARGET", "GLOBAL",
                        "NO_CMAKE_PATH", "NO_CMAKE_ENVIRONMENT_PATH"}
_PKG_CONFIG_MODULE_RE = re.compile(r"^([^<>=]+?)\s*((?:[<>]=?|=).*)?$")


# --------------------------------------------------------------------------- #
# CMake parsing
# --------------------------------------------------------------------------- #
# A small tokenizer for the CMake language as described in cmake-language(7):
# command invocations with bracket, quoted and unquoted arguments, plus line
# and bracket comments. Control flow needs no special treatment, because
# if()/foreach()/while() are ordinary commands and all branches are analyzed.
@dataclass(frozen=True)
class Command:
    name: str
    args: List[str]
    file: Path
    line: int


class CMakeSyntaxError(ValueError):
    """Invalid CMake syntax; `line` is where the offending construct starts."""

    def __init__(self, message: str, line: int):
        super().__init__(f"line {line}: {message}")
        self.line = line


_IDENTIFIER_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_BRACKET_OPEN_RE = re.compile(r"\[(=*)\[")
_SPACE = frozenset(" \t")
_WHITESPACE = frozenset(" \t\r\n")
# Characters that end an unquoted argument (a '"' inside one is legacy syntax).
_UNQUOTED_END = frozenset(" \t\r\n()#")
# Decoded escape sequences; "\;" stays escaped so it is no list separator.
_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", ";": "\\;"}
# function()/macro() bodies are definitions, not invocations.
_DEFINITION_END = {"function": "endfunction", "macro": "endmacro"}


class _Tokenizer:
    def __init__(self, text: str):
        self.text = text
        self.pos = 0
        self.line = 1

    def _peek(self) -> str:
        return self.text[self.pos:self.pos + 1]

    def _take(self, end: int) -> str:
        """Consume text up to `end`, keeping the line counter in sync."""
        chunk = self.text[self.pos:end]
        self.line += chunk.count("\n")
        self.pos = end
        return chunk

    def _bracket(self, what: str) -> Optional[str]:
        """Content of a [=[ ... ]=] bracket at the current position, or None."""
        m = _BRACKET_OPEN_RE.match(self.text, self.pos)
        if not m:
            return None
        close = f"]{m.group(1)}]"
        end = self.text.find(close, m.end())
        if end < 0:
            raise CMakeSyntaxError(f"unterminated bracket {what}", self.line)
        self._take(m.end())
        content = self._take(end)
        self._take(end + len(close))
        # A newline directly after the opening bracket is not part of the content.
        for newline in ("\r\n", "\n"):
            if content.startswith(newline):
                return content[len(newline):]
        return content

    def _skip_comment(self) -> None:
        """Skip a '#' line comment or a '#[[ ... ]]' bracket comment."""
        self.pos += 1
        if self._bracket("comment") is None:
            end = self.text.find("\n", self.pos)
            self.pos = len(self.text) if end < 0 else end

    def _escape(self) -> str:
        """Decode the escape sequence that starts with the backslash at pos."""
        ch = self.text[self.pos + 1:self.pos + 2]
        if not ch:
            raise CMakeSyntaxError("backslash at end of input", self.line)
        self._take(self.pos + 2)
        return _ESCAPES.get(ch, ch)

    def _quoted(self) -> str:
        """A "quoted argument" starting at pos, with escapes decoded."""
        start_line = self.line
        self.pos += 1
        out: List[str] = []
        while True:
            ch = self._peek()
            if not ch:
                raise CMakeSyntaxError("unterminated quoted argument", start_line)
            if ch == '"':
                self.pos += 1
                return "".join(out)
            if ch == "\\":
                rest = self.text[self.pos + 1:self.pos + 3]
                if rest.startswith("\n") or rest == "\r\n":  # line continuation
                    self._take(self.pos + 1 + (2 if rest == "\r\n" else 1))
                else:
                    out.append(self._escape())
            else:
                out.append(ch)
                self._take(self.pos + 1)

    def _unquoted(self) -> str:
        out: List[str] = []
        while (ch := self._peek()) and ch not in _UNQUOTED_END:
            if ch == "\\":
                out.append(self._escape())
            elif ch == '"':
                # Legacy form such as -DNAME="My App": the quotes stay in the value.
                start = self.pos
                self._quoted()
                out.append(self.text[start:self.pos])
            else:
                out.append(ch)
                self.pos += 1
        return "".join(out)

    def _arguments(self, start_line: int) -> List[str]:
        """Arguments after the opening '(' up to the matching ')'."""
        args: List[str] = []
        depth = 0
        while True:
            ch = self._peek()
            if not ch:
                raise CMakeSyntaxError("missing ')'", start_line)
            if ch in _WHITESPACE:
                self._take(self.pos + 1)
            elif ch == "#":
                self._skip_comment()
            elif ch == "(":
                depth += 1
                args.append("(")
                self.pos += 1
            elif ch == ")":
                self.pos += 1
                if depth == 0:
                    return args
                depth -= 1
                args.append(")")
            elif ch == '"':
                args.append(self._quoted())
            elif ch == "[" and (content := self._bracket("argument")) is not None:
                args.append(content)
            else:
                args.append(self._unquoted())

    def commands(self) -> Iterator[Tuple[str, List[str], int]]:
        """(lowercased name, arguments, line) of every command invocation."""
        while ch := self._peek():
            if ch in _WHITESPACE:
                self._take(self.pos + 1)
            elif ch == "#":
                self._skip_comment()
            else:
                m = _IDENTIFIER_RE.match(self.text, self.pos)
                if not m:
                    raise CMakeSyntaxError(f"unexpected character {ch!r}", self.line)
                line = self.line
                self.pos = m.end()
                while self._peek() and self._peek() in _SPACE:
                    self.pos += 1
                if self._peek() != "(":
                    raise CMakeSyntaxError(f"expected '(' after {m.group(0)!r}", line)
                self.pos += 1
                yield m.group(0).lower(), self._arguments(line), line


def parse_commands(text: str, file: Path = Path("<string>")) -> Iterator[Command]:
    """Commands of CMake source `text`; function()/macro() bodies are skipped.

    Raises CMakeSyntaxError for invalid syntax.
    """
    open_blocks: List[str] = []  # expected end commands of nested definitions
    for name, args, line in _Tokenizer(text).commands():
        if name in _DEFINITION_END:
            open_blocks.append(_DEFINITION_END[name])
        elif open_blocks:
            if name == open_blocks[-1]:
                open_blocks.pop()
        else:
            yield Command(name, args, file, line)


def iter_commands(path: Path) -> Iterator[Command]:
    """Commands of a CMake file; see parse_commands()."""
    return parse_commands(path.read_text(encoding="utf-8", errors="replace"), path)


def _conditions_by_line(text: str) -> dict[int, Terms]:
    """Condition of the command that starts at each line, unconditional ones omitted.

    The body of a function starts without a condition: what surrounds its
    definition does not hold for its calls.
    """
    stacks = [ConditionStack()]
    ends: list[str] = []
    out: dict[int, Terms] = {}
    for name, args, line in _Tokenizer(text).commands():
        if ends and name == ends[-1]:
            ends.pop()
            stacks.pop()
        elif not stacks[-1].feed(name, args) and stacks[-1].terms:
            out[line] = stacks[-1].terms
        if name in _DEFINITION_END:
            ends.append(_DEFINITION_END[name])
            stacks.append(ConditionStack())
    return out


def _keyword_value(args: list[str], keyword: str) -> str:
    """Value following `keyword` in an argument list, or ''."""
    try:
        return args[args.index(keyword) + 1]
    except (ValueError, IndexError):
        return ""


def _split_items(args: list[str]) -> list[str]:
    """Like _split_list(), but keeps generator expressions in one piece."""
    return [item for arg in args for item in split_items(arg)]


def _split_list(args: list[str]) -> list[str]:
    """Flatten CMake ';'-lists (produced by variable expansion) into single items."""
    return [item for arg in args for item in arg.split(";") if item]


# --------------------------------------------------------------------------- #
# Analysis
# --------------------------------------------------------------------------- #
# List item -> alternative conditions, each a tuple of terms
ItemConditions = Dict[str, Tuple[Terms, ...]]
ALWAYS: tuple[Terms, ...] = ((),)


@dataclass
class Scope:
    """A CMake variable scope. add_subdirectory() creates a child, include() shares it."""
    vars: dict[str, str] = field(default_factory=dict)
    parent: Optional[Scope] = None
    # Variable -> list item -> conditions under which the item was added.
    # Items that are always present are missing.
    conditions: dict[str, ItemConditions] = field(default_factory=dict)
    # include_directories() of this directory and the targets it applies to
    include_dirs: list[PathEntry] = field(default_factory=list)
    targets: list[str] = field(default_factory=list)

    def child(self) -> Scope:
        return Scope(dict(self.vars), parent=self, conditions=dict(self.conditions),
                     include_dirs=list(self.include_dirs))

    def set(self, name: str, value: Optional[str], parent_scope: bool = False,
            conditions: Optional[ItemConditions] = None) -> None:
        scope = self.parent if parent_scope else self
        if scope is None:
            return
        if conditions:
            scope.conditions[name] = conditions
        else:
            scope.conditions.pop(name, None)
        if value is None:
            scope.vars.pop(name, None)
        else:
            scope.vars[name] = value

    def expand(self, s: str) -> str:
        """Replace ${VAR} references in one pass, nested ones from the inside out.

        Substituted values are not expanded again: they were expanded when they
        were set, and rescanning a value that contains its own unresolved name
        would grow exponentially. Undefined references stay in the text.
        """
        if "${" not in s:
            return s
        stack: List[List[str]] = [[]]  # text parts; one level per open "${"
        for token in _VAR_TOKEN_RE.split(s):
            if token == "${":
                stack.append([])
            elif token == "}" and len(stack) > 1:
                name = "".join(stack.pop())
                stack[-1].append(self.vars.get(name, f"${{{name}}}"))
            else:
                stack[-1].append(token)
        # An unclosed "${" is plain text.
        return "${".join("".join(parts) for parts in stack)


@dataclass
class Context:
    """State passed to every command handler."""
    scope: Scope
    file_id: str
    source_dir: Path  # CMAKE_CURRENT_SOURCE_DIR – unchanged by include()
    line: int = 0
    conditions: ConditionStack = field(default_factory=ConditionStack)
    # About the current command: variables it uses and conditions of their items
    variables: frozenset[str] = frozenset()
    items: ItemConditions = field(default_factory=dict)
    # Set while commands of a configured build are replayed
    build: Optional[Build] = None
    via: str = ""

    def applies(self, terms: Terms) -> Iterator[dict[str, str]]:
        """Evidence fields that say when the command holds under additional `terms`."""
        if self.build is None:
            yield {"condition": join_terms(merge_terms(self.terms, terms))}
            return
        decided = self.build.evaluate(terms)
        if decided:
            condition = join_terms(merge_terms(self.terms, decided[0]))
            for config in decided[1]:
                yield {"condition": condition, "preset": self.build.name, "config": config,
                       "origin": "trace"}

    @property
    def terms(self) -> Terms:
        """Condition under which the current command runs."""
        return self.conditions.terms

    def enter(self, cmd: Command) -> None:
        """Make `cmd` the current command and trace conditional variable values."""
        self.line = cmd.line
        self.items = {}
        self.variables = frozenset(v for arg in cmd.args if "${" in arg
                                   for v in _VAR_RE.findall(arg))
        if self.scope.conditions.keys().isdisjoint(self.variables):
            return
        for arg in cmd.args:
            for name in _VAR_RE.findall(arg):
                known = self.scope.conditions.get(name, {})
                if arg == f"${{{name}}}":
                    self.items.update(known)
                elif len(known) == 1:  # part of a longer name such as lib${SUFFIX}
                    for item in split_items(self.scope.expand(arg)):
                        self.items[item] = next(iter(known.values()))
        for arg in cmd.args:
            if "${" not in arg:
                self.items.pop(arg, None)  # also named directly, so always present


class Analyzer:
    def __init__(self, root: Path, module_paths: Optional[list[Path]] = None):
        self.root = root.resolve()
        self.module_paths = list(module_paths or [])
        self.g = nx.DiGraph()
        self._contexts: dict[str, list[tuple[Path, frozenset[str]]]] = {}
        self._active: list[str] = []  # files being processed, outermost first
        self._parsed: dict[str, list[Command]] = {}
        self._line_terms: dict[Path, dict[int, Terms]] = {}
        self.builds: list[Build] = []
        # C/C++ files in calls of unknown commands, mostly wrapper functions -> "file:line"
        self.mentioned: dict[str, str] = {}
        self.warnings: list[str] = []
        self._ids: dict[str, str] = {}  # path_key() -> file ID as first seen

    # -- Graph helpers ------------------------------------------------------ #
    def _add_node(self, name: str, kind: Kind, **attrs) -> None:
        """Add or update a node; a known node is never downgraded to UNKNOWN."""
        if kind is Kind.UNKNOWN and name in self.g:
            return
        self.g.add_node(name, kind=kind, **attrs)

    def _add_edge(self, u: str, v: str, relation: str, ctx: Context, visibility: str = "",
                  terms: Terms = ()) -> None:
        """Record that the command at `ctx` establishes `relation` between u and v.

        `terms` restrict the edge further than the command itself.
        """
        for when in ctx.applies(terms):
            add_evidence(self.g, u, v, Evidence(relation, visibility, ctx.file_id, ctx.line,
                                                via=ctx.via, **when))

    def _resolve(self, item: str, ctx: Context) -> Iterator[tuple[str, Terms, bool]]:
        """Values of one argument item as (value, conditions, resolved).

        Unsupported generator expressions are reported and yielded unresolved.
        """
        expanded = expand_genex(item)
        if expanded is None and (ctx.build is None or not self._has_warning(ctx)):
            self._warn(ctx, f"generator expression not evaluated: {item}")
        for alternative in ctx.items.get(item, ALWAYS):
            if expanded is None:
                yield item, alternative, False
                continue
            for value, terms in expanded:
                yield value, merge_terms(alternative, terms), not _VAR_RE.search(value)

    def _path_entries(self, items: Iterable[str], ctx: Context, visibility: str,
                      file_set: str = "") -> list[PathEntry]:
        new = []
        for item in items:
            for value, terms, resolved in self._resolve(item, ctx):
                if "INSTALL_INTERFACE" in terms:
                    continue  # relative to the installation, not to the sources
                path = self._rel(Path(os.path.normpath(ctx.source_dir / value))) \
                    if resolved else value
                new += [PathEntry(path, visibility, ctx.file_id, ctx.line, file_set=file_set,
                                  resolved=resolved, **when) for when in ctx.applies(terms)]
        return new

    def _add_entries(self, target: str, attribute: str, new: Iterable[PathEntry],
                     front: bool = False) -> None:
        entries = self.g.nodes[target].setdefault(attribute, [])
        new = [e for e in dict.fromkeys(new) if e not in entries]
        at = 0 if front else len(entries)
        entries[at:at] = new

    def _add_paths(self, target: str, attribute: str, items: Iterable[str], ctx: Context,
                   visibility: str, file_set: str = "", front: bool = False) -> None:
        """Add source files or include directories to a target node."""
        self._add_entries(target, attribute, self._path_entries(items, ctx, visibility, file_set),
                          front)

    def _rel(self, p: Path) -> str:
        """Node ID of a file; spellings that differ only in case share one ID on Windows."""
        return self._ids.setdefault(path_key(p), file_id(p, self.root))

    def _warn(self, ctx: Context, message: str) -> None:
        self._warn_once(f"{ctx.file_id}:{ctx.line}: {message}")

    def _has_warning(self, ctx: Context) -> bool:
        return any(w.startswith(f"{ctx.file_id}:{ctx.line}: ") for w in self.warnings)

    def _warn_once(self, text: str) -> None:
        if text not in self.warnings:  # files can be analyzed several times
            self.warnings.append(text)

    # -- Recursion ---------------------------------------------------------- #
    def run(self, builds: Iterable[Build] = ()) -> Analyzer:
        """Analyze the project; `builds` add what is known from configured builds."""
        root = self.root.as_posix()  # CMake uses '/' on every platform
        scope = Scope({"CMAKE_SOURCE_DIR": root, "PROJECT_SOURCE_DIR": root,
                       "CMAKE_CURRENT_SOURCE_DIR": root})
        self._process(self.root / "CMakeLists.txt", scope, self.root)
        for build in builds:
            self._add_build(build)
        self._finalize()
        if self.builds:
            self._describe_builds()
        return self

    # -- Configured builds -------------------------------------------------- #
    def _add_build(self, build: Build) -> None:
        """Merge the trace and the File API data of a build into the graph."""
        self.builds.append(build)
        for text in build.warnings:
            self._warn_once(f"{build.name}: {text}")
        for inclusion in build.inclusions:
            ctx = self._replay_context(build, inclusion.site, inclusion.callers)
            fid = self._rel(inclusion.file)
            self._add_node(fid, Kind.FILE)
            self._add_edge(ctx.file_id, fid, inclusion.relation, ctx)
        for cmd in build.commands:
            ctx = self._replay_context(build, cmd.site, cmd.callers)
            ctx.source_dir = cmd.source_dir
            if cmd.origin != cmd.site:
                ctx.via = f"{self._rel(cmd.origin[0])}:{cmd.origin[1]}"
            getattr(self, f"_cmd_{cmd.name}")(list(cmd.args), ctx)
        self._add_file_api(build)

    def _replay_context(self, build: Build, site: tuple[Path, int],
                        callers: Iterable[tuple[Path, int]]) -> Context:
        """Context of a traced command. CMake does not trace else(), so the
        condition comes from the files on the call stack."""
        file, line = site
        fid = self._rel(file)
        self._add_node(fid, Kind.FILE)
        terms = merge_terms(*(self._terms_at(f, n) for f, n in callers))
        return Context(Scope(), fid, file.parent, line, ConditionStack(terms), build=build)

    def _terms_at(self, file: Path, line: int) -> Terms:
        if file not in self._line_terms:
            try:
                text = file.read_text(encoding="utf-8", errors="replace")
                self._line_terms[file] = _conditions_by_line(text)
            except (OSError, CMakeSyntaxError):
                self._line_terms[file] = {}
        return self._line_terms[file].get(line, ())

    def _add_file_api(self, build: Build) -> None:
        for target in build.targets:
            fid, line = self._site_fields(target.site)
            known = self.g.nodes.get(target.name, {}).get("kind")
            if known is not Kind.TARGET:
                if build.has_trace or known not in (None, Kind.UNKNOWN):
                    continue  # created by a generator or a package, not by the project
                self._add_node(target.name, Kind.TARGET, type=target.type, defined_in=fid)
            if fid:
                self._add_node(fid, Kind.FILE)
                for config in [""] if target.configs == build.configs else target.configs:
                    add_evidence(self.g, fid, target.name, Evidence(
                        "defines", "", fid, line, preset=build.name, config=config,
                        origin="fileapi"))
            node = self.g.nodes[target.name]
            for attribute, items in (("sources", target.sources),
                                     ("include_dirs", target.include_dirs)):
                node.setdefault(attribute, []).extend(
                    PathEntry(self._rel(Path(i.value)), "", *self._site_fields(i.site),
                              preset=build.name, config=i.config, origin="fileapi") for i in items)
            if target.defines:
                node.setdefault("defines", []).extend(
                    DefineEntry(i.value, *self._site_fields(i.site), preset=build.name,
                                config=i.config) for i in target.defines)

    def _site_fields(self, site: Optional[tuple[Path, int]]) -> tuple[str, int]:
        return (self._rel(site[0]), site[1]) if site else ("", 0)

    def _describe_builds(self) -> None:
        """Package versions, examined configurations and where each edge is active."""
        found: dict[str, list[str]] = {}
        for build in self.builds:
            for name, package in build.packages.items():
                node = self.g.nodes.get(name)
                if node is None or node["kind"] is not Kind.PACKAGE:
                    continue
                if package.conan:
                    node["via"] = "conan"
                if package.version and package.version not in found.setdefault(name, []):
                    found[name].append(package.version)
                    node["version"] = ", ".join(found[name])
                for config, directory in package.include_dirs:
                    entry = PathEntry(self._rel(directory), "INTERFACE", preset=build.name,
                                      config=config, origin="trace")
                    node.setdefault("include_dirs", []).append(entry)
        self.g.graph["configurations"] = [
            {"name": b.name, "build_dir": file_id(b.directory, self.root), "configs": b.configs,
             "system": b.system, "trace": b.has_trace, "file_api": b.has_reply}
            for b in self.builds]
        traced = {b.name: b.configs for b in self.builds if b.has_trace}
        if traced:
            set_activity(self.g, traced)

    def _process(self, file: Path, scope: Scope, source_dir: Path,
                 parent: Optional[Context] = None, relation: str = "") -> None:
        file = file.resolve()
        fid = self._rel(file)
        self._add_node(fid, Kind.FILE)
        if parent:
            self._add_edge(parent.file_id, fid, relation, parent)
        terms = parent.terms if parent else ()
        key = path_key(file)
        if key in self._active or not self._is_new_context(key, fid, source_dir, frozenset(terms)):
            return
        if key not in self._parsed:
            try:
                self._parsed[key] = list(iter_commands(file))
            except CMakeSyntaxError as e:
                self._warn_once(f"{fid}: parse error: {e}")
                return
            except OSError as e:
                self._warn_once(f"{fid}: cannot read: {e.strerror or e}")
                return

        # CMAKE_CURRENT_LIST_* point to the file being processed and are
        # restored afterwards (matters for include(), which shares the scope).
        saved = {k: scope.vars.get(k) for k in ("CMAKE_CURRENT_LIST_DIR", "CMAKE_CURRENT_LIST_FILE")}
        scope.vars.update(CMAKE_CURRENT_LIST_DIR=file.parent.as_posix(),
                          CMAKE_CURRENT_LIST_FILE=file.as_posix())
        ctx = Context(scope, fid, source_dir, conditions=ConditionStack(terms))
        self._active.append(key)
        for cmd in self._parsed[key]:
            if ctx.conditions.feed(cmd.name, cmd.args):
                continue
            handler = getattr(self, f"_cmd_{cmd.name}", None)
            args = [scope.expand(x) for x in cmd.args]
            if handler:
                ctx.enter(cmd)
                handler(args, ctx)
            else:
                for item in _split_list(args):
                    if os.path.splitext(item)[1].lower() in _FILE_SUFFIXES and "$" not in item:
                        path = Path(os.path.normpath(source_dir / item))
                        self.mentioned.setdefault(self._rel(path), f"{fid}:{cmd.line}")
        self._active.pop()
        for k, v in saved.items():
            scope.set(k, v)

    def _is_new_context(self, key: str, fid: str, source_dir: Path,
                        terms: frozenset[str]) -> bool:
        """Whether analyzing a file again can add something.

        It cannot if the file was already analyzed for the same directory
        under the same or a wider condition.
        """
        seen = self._contexts.setdefault(key, [])
        if any(d == source_dir and earlier <= terms for d, earlier in seen):
            return False
        if len(seen) >= MAX_CONTEXTS_PER_FILE:
            self._warn_once(f"{fid}: included in more than {MAX_CONTEXTS_PER_FILE} different "
                            "contexts, the remaining ones are not analyzed")
            return False
        seen.append((source_dir, terms))
        return True

    def _cmd_return(self, a: list[str], ctx: Context) -> None:
        if ctx.conditions.local_terms:
            self._warn(ctx, f"return() if {join_terms(ctx.conditions.local_terms)}: "
                            "conditions of later commands do not reflect this")

    def _finalize(self) -> None:
        """Classify namespaced references (Foo::Bar) that were never defined."""
        for n, d in list(self.g.nodes(data=True)):
            # Safety net: every node must have a kind, even if a handler
            # created it implicitly through add_edge().
            d.setdefault("kind", Kind.UNKNOWN)
            if "::" not in n or d["kind"] not in (Kind.UNKNOWN, Kind.PACKAGE):
                continue
            d["kind"] = Kind.PACKAGE
            prefix = n.split("::", 1)[0]
            if self.g.nodes.get(prefix, {}).get("kind") is Kind.PACKAGE \
                    and not self.g.has_edge(prefix, n):
                d.setdefault("via", "component")
                # Derived from the name, so cite the places that use it.
                for _, _, used in list(self.g.in_edges(n, data=True)):
                    for e in used["evidence"]:
                        add_evidence(self.g, prefix, n,
                                     replace(e, relation="component", visibility=""))

    # -- Variables ---------------------------------------------------------- #
    def _assign(self, ctx: Context, name: str, values: list[str], parent_scope: bool = False,
                added: Optional[list[str]] = None) -> None:
        """Set a variable and remember the conditions of its items.

        Items of the old value keep their conditions when they are taken over,
        because they are present even if this command does not run. `added`
        lists the new items; by default these are all that are not taken over.
        """
        value = ";".join(values)
        known = ctx.scope.conditions.get(name, {})
        if not (ctx.terms or ctx.items or known):
            ctx.scope.set(name, value, parent_scope)
            return
        old: set[str] = set()
        if added is not None or name in ctx.variables:
            old = set(split_items(ctx.scope.vars.get(name, "")))
        items = split_items(value)
        new = set(items) - old if added is None else set(_split_items(added))
        conditions: ItemConditions = {}
        for item in items:
            found = list(known.get(item, ALWAYS)) if item in old else []
            if item in new:
                found += [merge_terms(ctx.terms, x) for x in ctx.items.get(item, ALWAYS)]
            if () not in found:
                conditions[item] = tuple(dict.fromkeys(found))
        ctx.scope.set(name, value, parent_scope, conditions)

    def _cmd_set(self, a: list[str], ctx: Context) -> None:
        if not a:
            return
        name, values = a[0], a[1:]
        if "CACHE" in values:
            # Cache entries do not override an existing normal variable unless FORCE.
            if name in ctx.scope.vars and "FORCE" not in values:
                return
            values = values[:values.index("CACHE")]
            self._assign(ctx, name, values)
            return
        parent_scope = values[-1:] == ["PARENT_SCOPE"]
        if parent_scope:
            values = values[:-1]
        if values:
            self._assign(ctx, name, values, parent_scope)
        else:
            ctx.scope.set(name, None, parent_scope)

    def _cmd_unset(self, a: list[str], ctx: Context) -> None:
        if a:
            ctx.scope.set(a[0], None, parent_scope="PARENT_SCOPE" in a[1:])

    def _cmd_list(self, a: list[str], ctx: Context) -> None:
        if len(a) >= 3 and a[0] in ("APPEND", "PREPEND"):
            old = [v for v in ctx.scope.vars.get(a[1], "").split(";") if v]
            new = old + a[2:] if a[0] == "APPEND" else a[2:] + old
            self._assign(ctx, a[1], new, added=a[2:])

    def _cmd_file(self, a: list[str], ctx: Context) -> None:
        """file(GLOB ...) and file(GLOB_RECURSE ...); everything else is ignored."""
        if len(a) < 3 or a[0] not in ("GLOB", "GLOB_RECURSE"):
            return
        name, items = a[1], _split_list(a[2:])
        directories = a[0] == "GLOB"
        relative = ""
        patterns: list[str] = []
        while items:
            item = items.pop(0)
            if item == "LIST_DIRECTORIES" and items:
                directories = items.pop(0).upper() in ("TRUE", "ON", "YES", "1")
            elif item == "RELATIVE" and items:
                relative = items.pop(0)
            elif item != "CONFIGURE_DEPENDS":
                patterns.append(item)
        if any(_VAR_RE.search(p) for p in patterns + [relative]):
            return  # stays unknown
        found: set[str] = set()
        for pattern in patterns:
            if not os.path.isabs(pattern):
                pattern = os.path.join(glob.escape(str(ctx.source_dir)), pattern)
            if a[0] == "GLOB_RECURSE":
                pattern = os.path.join(os.path.dirname(pattern), "**", os.path.basename(pattern))
            found.update(p for p in glob.iglob(pattern, recursive=True)
                         if directories or not os.path.isdir(p))
        values = sorted(Path(os.path.relpath(p, relative) if relative else p).as_posix()
                        for p in found)
        self._assign(ctx, name, values)

    def _cmd_project(self, a: list[str], ctx: Context) -> None:
        if a:
            src = ctx.source_dir.as_posix()
            ctx.scope.vars.update({"PROJECT_NAME": a[0], "PROJECT_SOURCE_DIR": src,
                                   f"{a[0]}_SOURCE_DIR": src})
            self.g.nodes[ctx.file_id]["project"] = a[0]

    # -- File hierarchy ----------------------------------------------------- #
    def _cmd_add_subdirectory(self, a: list[str], ctx: Context) -> None:
        if not a:
            return
        sub = (ctx.source_dir / a[0]).resolve()
        lists = sub / "CMakeLists.txt"
        if not lists.is_file():
            self._warn(ctx, f"add_subdirectory({a[0]}) not found")
            return
        scope = ctx.scope.child()
        scope.vars["CMAKE_CURRENT_SOURCE_DIR"] = sub.as_posix()
        self._process(lists, scope, sub, ctx, "add_subdirectory")

    def _cmd_include(self, a: list[str], ctx: Context) -> None:
        if not a:
            return
        name = a[0]
        candidates: list[Path] = []
        if not name.endswith(".cmake"):
            # Module name: search CMAKE_MODULE_PATH and --module-path
            dirs = [Path(p) for p in ctx.scope.vars.get("CMAKE_MODULE_PATH", "").split(";") if p]
            candidates += [ctx.source_dir / d / f"{name}.cmake" for d in dirs + self.module_paths]
        # Relative file paths are resolved against CMAKE_CURRENT_SOURCE_DIR.
        candidates.append(ctx.source_dir / name)
        for c in candidates:
            if c.is_file():
                self._process(c, ctx.scope, ctx.source_dir, ctx, "include")
                return
        # Unresolved module names are assumed to be built-in CMake modules
        # (FetchContent, GNUInstallDirs, ...) and are silently ignored.
        if name.endswith(".cmake") and "OPTIONAL" not in a:
            self._warn(ctx, f"include({name}) not found")

    # -- Targets ------------------------------------------------------------ #
    def _define_target(self, a: list[str], ctx: Context, ttype: str) -> None:
        if not a or a[0].startswith("$"):
            return
        flags = [kw.lower() for kw in _TARGET_TYPES if kw in a[1:3]]
        kind = f"{ttype}:{','.join(flags)}" if flags else ttype
        self._add_node(a[0], Kind.TARGET, type=kind, defined_in=ctx.file_id)
        self._add_edge(ctx.file_id, a[0], "defines", ctx)
        if aliased := _keyword_value(a, "ALIAS"):
            self._add_node(aliased, Kind.UNKNOWN)
            self._add_edge(a[0], aliased, "alias", ctx)
        sources = definition_sources(_split_items(a[1:]), ttype)
        if sources:
            self._add_paths(a[0], "sources", sources, ctx, "PRIVATE")
        if ttype != "custom" and not {"ALIAS", "IMPORTED", "INTERFACE"} & set(a[1:3]):
            ctx.scope.targets.append(a[0])
            if ctx.scope.include_dirs:
                self._add_entries(a[0], "include_dirs", ctx.scope.include_dirs)

    def _cmd_add_library(self, a: list[str], ctx: Context) -> None:
        self._define_target(a, ctx, "library")

    def _cmd_add_executable(self, a: list[str], ctx: Context) -> None:
        self._define_target(a, ctx, "executable")

    def _cmd_add_custom_target(self, a: list[str], ctx: Context) -> None:
        self._define_target(a, ctx, "custom")

    def _cmd_target_link_libraries(self, a: list[str], ctx: Context) -> None:
        if len(a) < 2:
            return
        tgt, visibility = a[0], "PUBLIC"
        if _VAR_RE.search(tgt):
            return  # target name is an unresolved variable
        self._add_node(tgt, Kind.UNKNOWN)
        config: Terms = ()
        for item in _split_items(a[1:]):
            if item in _TLL_VISIBILITY:
                visibility = _TLL_VISIBILITY[item]
            elif item in _TLL_CONFIG_KEYWORDS:
                config = _TLL_CONFIG_KEYWORDS[item]
            else:
                self._add_dependency(tgt, item, "link", ctx, visibility, config)
                config = ()

    def _add_dependency(self, target: str, item: str, relation: str, ctx: Context,
                        visibility: str = "", terms: Terms = ()) -> None:
        if item.startswith("-"):
            return  # linker flag
        for dep, dep_terms, resolved in self._resolve(item, ctx):
            if resolved and not dep.startswith("-") and any(ctx.applies(dep_terms)):
                self._add_node(dep, Kind.UNKNOWN)
                self._add_edge(target, dep, relation, ctx, visibility, merge_terms(terms, dep_terms))

    def _cmd_target_sources(self, a: list[str], ctx: Context) -> None:
        if not a or _VAR_RE.search(a[0]):
            return
        self._add_node(a[0], Kind.UNKNOWN)
        for group in target_sources_groups(_split_items(a[1:])):
            if group.set_type == "HEADERS":
                # The base directories of a header set are include directories.
                known = any(e.file_set == group.file_set
                            for e in self.g.nodes[a[0]].get("include_dirs", ()))
                base_dirs = group.base_dirs or ([] if known else ["."])
                self._add_paths(a[0], "include_dirs", base_dirs, ctx, group.visibility,
                                group.file_set)
            self._add_paths(a[0], "sources", group.files, ctx, group.visibility, group.file_set)

    def _cmd_include_directories(self, a: list[str], ctx: Context) -> None:
        """Applies to all targets of this directory and the ones below it."""
        items = _split_items(a)
        new = self._path_entries([i for i in items if i not in ("BEFORE", "AFTER", "SYSTEM")],
                                 ctx, "PRIVATE")
        front = "BEFORE" in items
        at = 0 if front else len(ctx.scope.include_dirs)
        ctx.scope.include_dirs[at:at] = new
        for target in ctx.scope.targets:
            self._add_entries(target, "include_dirs", new, front)

    def _cmd_target_include_directories(self, a: list[str], ctx: Context) -> None:
        if not a or _VAR_RE.search(a[0]):
            return
        self._add_node(a[0], Kind.UNKNOWN)
        groups: list[tuple[str, list[str]]] = [("PUBLIC", [])]
        front = False
        for item in _split_items(a[1:]):
            if item in VISIBILITIES:
                groups.append((item, []))
            elif item in ("BEFORE", "AFTER"):
                front = item == "BEFORE"
            elif item != "SYSTEM":
                groups[-1][1].append(item)
        for visibility, dirs in reversed(groups) if front else groups:
            self._add_paths(a[0], "include_dirs", dirs, ctx, visibility, front=front)

    def _cmd_add_dependencies(self, a: list[str], ctx: Context) -> None:
        if len(a) < 2 or _VAR_RE.search(a[0]):
            return  # nothing to add, or the target name is an unresolved variable
        self._add_node(a[0], Kind.UNKNOWN)
        for dep in _split_items(a[1:]):
            self._add_dependency(a[0], dep, "build-order", ctx)

    # -- External packages -------------------------------------------------- #
    def _add_package(self, name: str, ctx: Context, via: str, version: str = "") -> None:
        self._add_node(name, Kind.PACKAGE, via=via, version=version)
        self._add_edge(ctx.file_id, name, via, ctx)

    def _add_component(self, package: str, component: str, ctx: Context) -> None:
        self._add_node(component, Kind.PACKAGE, via="component")
        self._add_edge(package, component, "component", ctx)

    def _cmd_find_package(self, a: list[str], ctx: Context) -> None:
        if not a:
            return
        name, rest = a[0], a[1:]
        version = ""
        if rest and re.match(r"^\d", rest[0]):
            version, rest = rest[0], rest[1:]
        self._add_package(name, ctx, "find_package", version)
        collecting = False
        for item in _split_list(rest):
            if item in _FIND_PACKAGE_COMPONENT_KEYWORDS:
                collecting = True
            elif item in _FIND_PACKAGE_KEYWORDS:
                collecting = False
            elif collecting:
                self._add_component(name, f"{name}::{item}", ctx)

    def _cmd_pkg_check_modules(self, a: list[str], ctx: Context) -> None:
        if not a:
            return
        prefix, rest = a[0], a[1:]
        modules = []
        for spec in _split_list(rest):
            if spec in _PKG_CONFIG_KEYWORDS:
                continue
            m = _PKG_CONFIG_MODULE_RE.match(spec)
            module, version = (m.group(1), m.group(2) or "") if m else (spec, "")
            self._add_package(module, ctx, "pkg-config", version)
            modules.append(module)
        if "IMPORTED_TARGET" in rest:
            imported = f"PkgConfig::{prefix}"
            self._add_node(imported, Kind.PACKAGE, via="imported-target")
            for module in modules:
                self._add_edge(imported, module, "component", ctx)

    _cmd_pkg_search_module = _cmd_pkg_check_modules

    def _cmd_fetchcontent_declare(self, a: list[str], ctx: Context) -> None:
        if a:
            self._add_package(a[0], ctx, "FetchContent", _keyword_value(a, "GIT_TAG"))

    def _cmd_externalproject_add(self, a: list[str], ctx: Context) -> None:
        if a:
            self._add_package(a[0], ctx, "ExternalProject", _keyword_value(a, "GIT_TAG"))

    def _cmd_cpmaddpackage(self, a: list[str], ctx: Context) -> None:
        if not a:
            return
        if len(a) == 1:  # short form: "gh:user/repo@1.2.3#tag"
            name, version = _parse_cpm_uri(a[0])
        else:
            uri = next((_keyword_value(a, k) for k in
                        ("GITHUB_REPOSITORY", "GITLAB_REPOSITORY", "BITBUCKET_REPOSITORY",
                         "GIT_REPOSITORY", "URL") if k in a), "")
            name, version = _parse_cpm_uri(uri) if uri else ("", "")
            name = _keyword_value(a, "NAME") or name
            version = _keyword_value(a, "VERSION") or _keyword_value(a, "GIT_TAG") or version
        if name:
            self._add_package(name, ctx, "CPM", version)
        else:
            self._warn(ctx, "CPMAddPackage(): could not determine package name")

    _cmd_cpmfindpackage = _cmd_cpmaddpackage


def _parse_cpm_uri(uri: str) -> tuple[str, str]:
    """Derive (name, version) from a CPM URI such as 'gh:fmtlib/fmt@10.0.0#v10'."""
    base, _, tag = uri.partition("#")
    version = ""
    head, sep, tail = base.rpartition("@")
    if sep and "/" not in tail and ":" not in tail:  # skip ssh URLs like git@host:x
        base, version = head, tail
    name = base.rstrip("/").split("/")[-1].split(":")[-1]
    if name.endswith(".git"):
        name = name[:-4]
    return name, version or tag


# --------------------------------------------------------------------------- #
# Graph queries
# --------------------------------------------------------------------------- #
def link_subgraph(g: nx.DiGraph) -> nx.DiGraph:
    """View of g restricted to target/package dependency edges."""
    return relation_subgraph(g, LINK_RELATIONS)


def match_nodes(g: nx.DiGraph, patterns: list[str]) -> set[str]:
    """Non-file nodes whose name matches any of `patterns`.

    A pattern containing *, ? or [ is a case-insensitive glob matched against
    the whole name; any other pattern is a case-insensitive substring.
    """
    pats = [p.lower() for p in patterns]

    def hit(name: str) -> bool:
        n = name.lower()
        return any(fnmatch.fnmatchcase(n, p) if _GLOB_CHARS & set(p) else p in n
                   for p in pats)

    return {n for n, k in g.nodes(data="kind") if k != Kind.FILE and hit(n)}


def relevant_nodes(g: nx.DiGraph, relations: frozenset[str], matches: set[str]) -> set[str]:
    """`matches` plus every node that reaches one of them along `relations`."""
    sub = relation_subgraph(g, relations)
    keep = set(matches)
    stack = [m for m in matches if m in sub]
    while stack:  # reverse BFS from all matches at once
        for pred in sub.predecessors(stack.pop()):
            if pred not in keep:
                keep.add(pred)
                stack.append(pred)
    return keep


def transitive_deps(g: nx.DiGraph, node: str) -> set[str]:
    link_g = link_subgraph(g)
    return nx.descendants(link_g, node) if node in link_g else set()


def root_targets(g: nx.DiGraph) -> list[str]:
    """Targets not linked by any other target.

    Works on the condensation of the target graph, so a cycle that nothing
    else links to (e.g. app → net → app) contributes one representative
    instead of disappearing from the overview.
    """
    targets = [n for n, k in g.nodes(data="kind") if k == Kind.TARGET]
    target_g = nx.DiGraph(link_subgraph(g).subgraph(targets))
    target_g.add_nodes_from(targets)
    cond = nx.condensation(target_g)
    return sorted(min(cond.nodes[scc]["members"])
                  for scc in cond.nodes if cond.in_degree(scc) == 0)


def find_cycles(g: nx.DiGraph) -> list[list[str]]:
    """Cycles in the link graph, each rotated to start at its smallest node."""
    cycles = []
    for c in nx.simple_cycles(link_subgraph(g)):
        i = c.index(min(c))
        cycles.append(c[i:] + c[:i])
    return sorted(cycles)


def declared_packages(g: nx.DiGraph) -> list[str]:
    """Packages declared directly by a CMake file (not components or imported targets)."""
    return sorted(n for n, d in g.nodes(data=True)
                  if d["kind"] == Kind.PACKAGE
                  and any(g.nodes[p]["kind"] == Kind.FILE for p in g.predecessors(n)))


# --------------------------------------------------------------------------- #
# Output
# --------------------------------------------------------------------------- #
_STYLE = {Kind.FILE: "cyan", Kind.TARGET: "bold green",
          Kind.PACKAGE: "magenta", Kind.UNKNOWN: "yellow"}
_DOT_COLORS = {Kind.FILE: "lightblue", Kind.TARGET: "palegreen",
               Kind.PACKAGE: "plum", Kind.UNKNOWN: "khaki"}


def _label(g: nx.DiGraph, n: str, highlight: bool = False) -> str:
    d = g.nodes[n]
    extra = d.get("type") or d.get("via") or ""
    if d.get("version"):
        extra += f" {d['version']}"
    style = _STYLE[d["kind"]] + (" reverse" if highlight else "")
    return f"[{style}]{escape(n)}[/]" + (f" [dim]{escape(extra)}[/]" if extra else "")


def _clip(text: str, length: int) -> str:
    return text if len(text) <= length else text[:length - 1] + "…"


def dep_tree(g: nx.DiGraph, start: str, relations: frozenset[str], max_depth: int,
             dedupe: bool = True, keep: Optional[set[str]] = None,
             highlight: frozenset[str] | set[str] = frozenset(),
             expanded: Optional[set[str]] = None) -> Tree:
    """Render the dependencies of `start` along `relations` as a rich Tree.

    With `dedupe`, a subtree already shown earlier is not expanded again;
    this keeps the output linear instead of exponential for large DAGs.
    Pass the same `expanded` set to several calls to share that memory
    across a forest of trees.
    With `keep`, only nodes in that set are shown (see relevant_nodes());
    nodes in `highlight` are rendered in reverse video.
    """
    tree = Tree(_label(g, start, start in highlight))
    if expanded is None:
        expanded = set()

    def children(node):
        return [s for s in sorted(g.successors(node))
                if has_relation(g.edges[node, s], relations)
                and (keep is None or s in keep)]

    def rec(node, branch, path, depth):
        if depth >= max_depth:
            return
        expanded.add(node)
        for succ in children(node):
            text = _label(g, succ, succ in highlight)
            d = g.edges[node, succ]
            condition = _clip(d.get("condition", ""), _MAX_CONDITION)
            notes = [n for n in (edge_text(d, relations), condition and f"if {condition}",
                                 activity_text(g, d)) if n]
            if notes:
                text += f" [dim]({escape('; '.join(notes))})[/]"
            if succ in path:
                branch.add(text + " [red]⟲ cycle[/]")
            elif dedupe and succ in expanded and children(succ):
                branch.add(text + " [dim]… (shown above)[/]")
            else:
                rec(succ, branch.add(text), path | {succ}, depth + 1)

    rec(start, tree, {start}, 0)
    return tree


def print_overview(g: nx.DiGraph, depth: int, dedupe: bool,
                   matches: Optional[set[str]] = None) -> None:
    """Target forest and package table; `matches` restricts both to --dep hits."""
    keep = relevant_nodes(g, LINK_RELATIONS, matches) if matches is not None else None
    roots = [r for r in root_targets(g) if keep is None or r in keep]
    title = "[bold]Targets[/] [dim](roots = not linked by any other target)[/]"
    if keep is not None:
        title += f" [dim]– {len(roots)} root(s) lead to a --dep match[/]"
    forest = Tree(title)
    expanded: set[str] = set()  # shared, so "shown above" also spans earlier roots
    for root in roots:
        forest.add(dep_tree(g, root, LINK_RELATIONS, depth, dedupe, keep,
                            matches or frozenset(), expanded))
    console.print(forest)

    packages = declared_packages(g)
    if matches is not None:
        packages = [p for p in packages if p in matches]
        if not packages:
            return
    table = Table("Package", "Version", "Source", "Declared in", title="External packages")
    for n in packages:
        d = g.nodes[n]
        files = sorted(p for p in g.predecessors(n) if g.nodes[p]["kind"] == Kind.FILE)
        table.add_row(escape(n), escape(d.get("version", "")), d["via"], escape(", ".join(files)))
    console.print(table)


def print_target(g: nx.DiGraph, target: str, depth: int, dedupe: bool,
                 matches: Optional[set[str]] = None) -> None:
    deps = transitive_deps(g, target)
    summary = f"\n[bold]{len(deps)}[/] transitive dependencies"
    if matches is not None:
        keep = relevant_nodes(g, LINK_RELATIONS, matches)
        if target not in keep:
            console.print(f"[yellow]Target '{escape(target)}' has no dependency matching --dep.[/]")
            return
        console.print(dep_tree(g, target, LINK_RELATIONS, depth, dedupe, keep, matches))
        summary += f", [bold]{len(deps & matches)}[/] matching --dep"
    else:
        console.print(dep_tree(g, target, LINK_RELATIONS, depth, dedupe))
    console.print(summary + ".")


def print_files(g: nx.DiGraph, top: str, depth: int, dedupe: bool,
                matches: Optional[set[str]] = None) -> None:
    keep = relevant_nodes(g, FILE_RELATIONS, matches) if matches is not None else None
    if keep is not None and top not in keep:
        console.print("[yellow]No file defines or declares a dependency matching --dep.[/]")
        return
    console.print(dep_tree(g, top, FILE_RELATIONS, depth, dedupe, keep, matches or frozenset()))


def print_findings(report: Report, target: Optional[str] = None) -> None:
    """Results of the include analysis, optionally of one target only."""
    findings = [f for f in report.findings if target in (None, f.target)]
    console.print(f"Include analysis: {len(findings)} finding{'' if len(findings) == 1 else 's'}")
    for f in findings:
        text = f"{f.kind}: {f.target} -> {f.owner or ' or '.join(f.candidates)}"
        notes = [f"{f.confidence} confidence"]
        if f.via:
            notes.append(f"via {' -> '.join(f.via)}")
        if f.active_in:
            notes.append(f"in {', '.join(f.active_in)}")
        console.print(f"  [yellow]{escape(text)}[/] [dim]({escape('; '.join(notes))})[/]")
        for e in f.evidence[:_MAX_EVIDENCE]:
            condition = f"  [dim]if {escape(e.condition)}[/]" if e.condition else ""
            console.print(f"    {escape(e.text)}{condition}", soft_wrap=True)
        if len(f.evidence) > _MAX_EVIDENCE:
            console.print(f"    [dim]and {len(f.evidence) - _MAX_EVIDENCE} more[/]")
    macros = sum(u.reason == "macro" for u in report.unresolved)
    if report.unresolved:
        console.print(f"  [dim]Unresolved #include lines: {len(report.unresolved)} "
                      f"({macros} with a macro), see the JSON export[/]")


def _dependencies(count: int) -> str:
    return f"{count or 'no'} undeclared dependenc{'y' if count == 1 else 'ies'}"


def print_check(result: CheckResult, targets: int) -> None:
    """Result of --check. `targets` shows whether there was anything to check."""
    notes = f" ({result.known} known from the baseline)" if result.known else ""
    if result.new:
        console.print(f"[red]Check failed: {_dependencies(len(result.new))}[/]{notes}")
    else:
        new = "new " if result.known else ""
        console.print(f"[green]Check passed: no {new}undeclared dependencies in {targets} "
                      f"target{'' if targets == 1 else 's'}[/]{notes}")
    for f in result.new:
        details = "; ".join([f"{f.confidence} confidence"]
                            + ([f"in {', '.join(f.active_in)}"] if f.active_in else []))
        console.print(escape(f"  {f.target} -> {f.owner} ({details}): {f.evidence[0].text}"),
                      soft_wrap=True)
    for target, owner in result.stale:
        console.print(f"  [dim]In the baseline, but no longer found: "
                      f"{escape(target)} -> {escape(owner)}[/]", soft_wrap=True)


def print_uncaptured(files: list[UncapturedFile]) -> None:
    """Files in no target. Headers are normally not listed in targets, so those
    that are included are only counted."""
    groups = {c: [f for f in files if f.category == c] for c in CATEGORIES}
    console.print("Files in no target: " + ", ".join(f"{len(v)} {k}" for k, v in groups.items()))
    for category, group in groups.items():
        shown = [f for f in group if category != "included-only" or not f.is_header]
        for f in shown[:_MAX_FILES]:
            notes = [f"{f.confidence} confidence"]
            if category == "inactive" and f.targets:
                notes.append(", ".join(f.targets) + (f" if {f.condition}" if f.condition else ""))
            elif f.targets:
                notes.append(f"may belong to {', '.join(f.targets)}")
            if f.mentioned_in:
                notes.append(f"mentioned in {f.mentioned_in}")
            if f.included_by:
                notes.append(f"included by {f.included_by}")
            if f.depends_on:
                notes.append(f"depends on {', '.join(f.depends_on)}")
            console.print(f"  [yellow]{category}: {escape(f.file)}[/] "
                          f"[dim]({escape('; '.join(notes))})[/]", soft_wrap=True)
        if len(shown) > _MAX_FILES:
            console.print(f"  [dim]and {len(shown) - _MAX_FILES} more, see the JSON export[/]")


def print_diagnostics(an: Analyzer, matches: Optional[set[str]] = None) -> None:
    """Cycles, unresolved names and warnings; `matches` limits the first two."""
    g = an.g
    cycles = find_cycles(g)
    if matches is not None:
        keep = relevant_nodes(g, LINK_RELATIONS, matches)
        cycles = [c for c in cycles if c[0] in keep]  # a cycle is relevant as a whole
    if cycles:
        console.print("[bold red]Cyclic dependencies:[/]")
        for c in cycles:
            console.print("  " + escape(" → ".join(c + [c[0]])))
    unknown = sorted(n for n, k in g.nodes(data="kind")
                     if k == Kind.UNKNOWN and (matches is None or n in matches))
    if unknown:
        console.print(f"[yellow]Unresolved (system libraries etc.):[/] {escape(', '.join(unknown))}")
    for w in an.warnings:
        console.print(f"[dim yellow]⚠ {escape(w)}[/]")


def export_json(g: nx.DiGraph, path: Path) -> None:
    data_graph = plain_graph(g)
    try:
        data = json_graph.node_link_data(data_graph, edges="edges")  # networkx >= 3.4
    except TypeError:
        data = json_graph.node_link_data(data_graph, link="edges")
    data = {"schema_version": SCHEMA_VERSION, **data}
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")


def _dot_quote(value: object) -> str:
    """A DOT double-quoted string (IDs like Qt6::Core need quoting)."""
    text = str(value).replace("\\", "\\\\").replace('"', '\\"')
    return '"' + text.replace("\n", "\\n") + '"'


def _dot_attrs(attrs: dict) -> str:
    return ", ".join(f"{k}={_dot_quote(v)}" for k, v in attrs.items() if v not in (None, ""))


# Edges that no CMake file declares are dashed and use these colors.
_DOT_FINDING_COLORS = {"undeclared": "red", "transitive-only": "orange"}


def export_dot(g: nx.DiGraph, path: Path) -> None:
    lines = ["digraph cmake_deps {", "  node [style=filled];"]
    for n, d in sorted(g.nodes(data=True)):
        kind = d["kind"]
        attrs = {**{k: v for k, v in d.items() if k not in LIST_ATTRIBUTES}, "kind": kind.value, "fillcolor": _DOT_COLORS[kind],
                 "shape": "note" if kind is Kind.FILE else "box"}
        lines.append(f"  {_dot_quote(n)} [{_dot_attrs(attrs)}];")
    for u, v, d in sorted(g.edges(data=True), key=lambda e: (e[0], e[1])):
        attrs = {k: x for k, x in d.items() if k not in ("evidence", "active_in")}
        condition = _clip(d.get("condition", ""), _MAX_CONDITION)
        activity = activity_text(g, d)
        attrs["active_in"] = ", ".join(d.get("active_in", ()))
        attrs["label"] = "\n".join(x for x in (
            ", ".join(edge_relations(d)), condition and f"if {condition}", activity) if x)
        findings = d.get("finding", "").split(", ")
        color = next((c for kind, c in _DOT_FINDING_COLORS.items() if kind in findings), "")
        if color:
            attrs.update(color=color, fontcolor=color, style="dashed")
        elif d.get("active_in") == []:
            attrs.update(color="gray", fontcolor="gray")
        lines.append(f"  {_dot_quote(u)} -> {_dot_quote(v)} [{_dot_attrs(attrs)}];")
    lines.append("}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def export_html(an: Analyzer, path: Path, top: str, patterns: Optional[list[str]] = None,
                report: Optional[Report] = None,
                uncaptured: Optional[list[UncapturedFile]] = None) -> None:
    """Write a self-contained, interactive HTML tree (see cmake_deps_html)."""
    g = an.g
    names = sorted(g.nodes)
    idx = {n: i for i, n in enumerate(names)}
    nodes = [{"n": n, "k": d["kind"].value, "t": d.get("type") or d.get("via") or "",
              "v": d.get("version", ""), "f": d.get("defined_in", "")}
             for n, d in ((n, g.nodes[n]) for n in names)]
    # Configurations are numbered; edges and findings refer to these numbers.
    labels: list[str] = []
    presets: list[tuple[str, list[int]]] = []
    numbers: dict[str, list[int]] = {}
    for c in g.graph.get("configurations", ()):
        if not c["trace"]:
            continue
        single = len(c["configs"]) < 2
        own = list(range(len(labels), len(labels) + max(len(c["configs"]), 1)))
        numbers[c["name"]] = own
        if not single:
            presets.append((c["name"], own))
        for number, config in zip(own, c["configs"] or [""]):
            numbers[f"{c['name']}/{config}"] = [number]
            labels.append(c["name"] if single else f"{c['name']}/{config}")

    def active(names: Optional[Iterable[str]]) -> Optional[list[int]]:
        """None if nothing is known about the configurations."""
        if names is None or not labels:
            return None
        return sorted({i for n in names for i in numbers.get(n, ())})

    # Includes that match no declared dependency are not edges but findings.
    edges = [[idx[u], idx[v], [r for r in edge_relations(d) if r != "header"],
              d.get("visibility", "").lower(),
              edge_description(d).replace(", header", ""), d.get("condition", ""),
              active(d.get("active_in")), edge_sites(d)[:_MAX_EVIDENCE]]
             for u, v, d in g.edges(data=True) if edge_relations(d) != ["header"]]
    findings = [{"k": f.kind, "t": idx[f.target], "o": idx.get(f.owner), "on": f.owner,
                 "c": f.candidates, "cf": f.confidence, "via": f.via,
                 # Seen only in a build without trace: nothing to filter by
                 "a": active(f.active_in) or None, "n": len(f.evidence),
                 "e": [[e.text, e.condition, e.confidence]
                       for e in f.evidence[:_MAX_HTML_EVIDENCE]]}
                for f in (report.findings if report else ())]
    lost = [{k: v for k, v in asdict(f).items() if k != "includes"} for f in uncaptured or ()]
    data: dict = {
        "title": g.nodes[top].get("project") or an.root.name,
        "generated": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "nodes": nodes,
        "edges": edges,
        "labels": labels,
        "presets": presets,
        "findings": findings,
        "uncaptured": lost,
        "views": {
            "targets": {"label": "Targets", "roots": [idx[r] for r in root_targets(g)],
                        "rels": sorted(LINK_RELATIONS),
                        "out_label": "Depends on", "in_label": "Used by",
                        "focus_label": "Show dependencies"},
            "files": {"label": "Files", "roots": [idx[top]], "rels": sorted(FILE_RELATIONS),
                      "out_label": "Includes and declares", "in_label": "Included or declared by",
                      "focus_label": "Show contents"},
        },
        "cycles": [[idx[n] for n in c] for c in find_cycles(g)],
        "warnings": an.warnings,
        "filter": " ".join(patterns or []),
    }
    if report or uncaptured is not None:
        data["views"]["findings"] = {"label": "Findings", "count": len(findings) + len(lost)}
    path.write_text(render_html(data), encoding="utf-8")


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
@app.command()
def main(
    source_dir: Annotated[Path, typer.Argument(
        exists=True, file_okay=False, help="Directory containing the top-level CMakeLists.txt")],
    target: Annotated[Optional[str], typer.Option(
        "--target", "-t", help="Show only the transitive dependencies of this target")] = None,
    files: Annotated[bool, typer.Option(
        "--files", help="Show the file hierarchy (add_subdirectory/include)")] = False,
    depth: Annotated[int, typer.Option("--depth", "-d", min=1, help="Maximum tree depth")] = 99,
    full: Annotated[bool, typer.Option(
        "--full", help="Repeat subtrees that were already shown")] = False,
    dep: Annotated[Optional[List[str]], typer.Option(
        "--dep", metavar="PATTERN",
        help="Only show subtrees leading to a dependency matching PATTERN "
             "(case-insensitive substring, or glob with * ? []). Repeatable.")] = None,
    module_path: Annotated[Optional[List[Path]], typer.Option(
        "--module-path", "-m", help="Additional CMAKE_MODULE_PATH directories")] = None,
    build_dir: Annotated[Optional[List[Path]], typer.Option(
        "--build-dir", metavar="DIR",
        help="Also read the File API reply and trace file of this build directory. "
             "Runs nothing. Repeatable.")] = None,
    preset: Annotated[Optional[List[str]], typer.Option(
        "--preset", metavar="NAME",
        help="Configure this CMake preset and use the result. This runs the project's CMake "
             "code and changes the build directory. Repeatable.")] = None,
    includes: Annotated[bool, typer.Option(
        "--includes", help="Scan the #include lines of all sources and report headers used "
                           "without linking their target")] = False,
    tlog: Annotated[bool, typer.Option(
        "--tlog", help="Also check the includes against the tlog files of an MSBuild build "
                       "(implies --includes, needs --build-dir or --preset)")] = False,
    uncaptured: Annotated[bool, typer.Option(
        "--uncaptured", help="List C/C++ files that belong to no target and what they "
                             "depend on")] = False,
    exclude: Annotated[Optional[List[str]], typer.Option(
        "--exclude", metavar="GLOB", help="Files or directories that --uncaptured ignores, "
                                          "relative to SOURCE_DIR. Repeatable.")] = None,
    check: Annotated[bool, typer.Option(
        "--check", help=f"Exit with code {EXIT_CODE} if a target uses headers of a target it "
                        "does not link (implies --includes)")] = False,
    baseline: Annotated[Optional[Path], typer.Option(
        "--baseline", metavar="FILE", dir_okay=False,
        help="Known undeclared dependencies that --check accepts")] = None,
    update_baseline: Annotated[bool, typer.Option(
        "--update-baseline", help="Write the current undeclared dependencies to the --baseline "
                                  "file (implies --includes)")] = False,
    dot: Annotated[Optional[Path], typer.Option(
        "--dot", help="Export the graph as Graphviz DOT")] = None,
    json_out: Annotated[Optional[Path], typer.Option(
        "--json", help="Export the graph as JSON")] = None,
    html_out: Annotated[Optional[Path], typer.Option(
        "--html", help="Export an interactive, self-contained HTML tree "
                       "(--dep becomes its initial filter)")] = None,
    quiet: Annotated[bool, typer.Option(
        "--quiet", "-q", help="Skip the terminal tree and diagnostics (useful with exports)")] = False,
) -> None:
    """Analyze SOURCE_DIR recursively and show its dependency graph."""
    # Redirected output on Windows often uses a legacy code page without
    # characters such as "→"; print "?" instead of failing.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")

    top = source_dir / "CMakeLists.txt"
    if not top.is_file():
        raise typer.BadParameter(f"No CMakeLists.txt in {source_dir}", param_hint="SOURCE_DIR")

    if tlog and not (build_dir or preset):
        raise typer.BadParameter("--tlog needs --build-dir or --preset", param_hint="--tlog")

    if exclude and not uncaptured:
        raise typer.BadParameter("--exclude needs --uncaptured", param_hint="--exclude")

    if update_baseline and not baseline:
        raise typer.BadParameter("--update-baseline needs --baseline")
    if update_baseline and (check or target):
        raise typer.BadParameter("--check and --target cannot be combined with --update-baseline")
    if baseline and not (check or update_baseline):
        raise typer.BadParameter("--baseline needs --check or --update-baseline")
    known: set[tuple[str, str]] = set()
    if check and baseline:
        try:
            known = load_baseline(baseline)
        except ValueError as e:
            raise typer.BadParameter(str(e)) from e
    includes = includes or tlog or check or update_baseline

    try:
        builds = [load_build(d, source_dir) for d in build_dir or ()]
        for name in preset or ():
            directory = configure_preset(source_dir, name, lambda line: typer.echo(line, err=True))
            builds.append(load_build(directory, source_dir, name))
    except BuildError as e:
        console.print(f"[red]{escape(str(e))}[/]")
        raise typer.Exit(1) from e

    an = Analyzer(source_dir, module_path).run(builds)
    g = an.g
    report: Optional[Report] = None
    lost: Optional[list[UncapturedFile]] = None
    if includes or uncaptured:
        report = analyze_includes(g, an.root, builds, tlog, record=includes)
        an.warnings += report.warnings
        if uncaptured and report.analysis:
            lost = find_uncaptured(report.analysis, exclude or (), an.mentioned)
            g.graph["uncaptured_files"] = [asdict(f) for f in lost]
    summarize_edges(g)
    top_id = an._rel(top.resolve())
    dedupe = not full

    matches: Optional[set[str]] = None
    if dep:
        matches = match_nodes(g, dep)
        if not matches:
            console.print(f"[red]No dependency matches --dep {escape(', '.join(dep))}.[/]")
            raise typer.Exit(1)
    if target and target not in g:
        console.print(f"[red]Target '{escape(target)}' not found.[/]")
        raise typer.Exit(1)

    if not quiet:
        if builds:
            names = [b.name + (f" ({', '.join(b.configs)})" if b.configs != [""] else "")
                     for b in builds]
            console.print(f"Examined configurations: {escape(', '.join(names))}")
        if files:
            print_files(g, top_id, depth, dedupe, matches)
        elif target:
            print_target(g, target, depth, dedupe, matches)
        else:
            print_overview(g, depth, dedupe, matches)
        if report and includes:
            print_findings(report, target)
        if lost is not None:
            print_uncaptured(lost)
        print_diagnostics(an, matches)

    if html_out:
        export_html(an, html_out, top_id, dep, report if includes else None, lost)
        console.print(f"HTML → {html_out}")
    if json_out:
        export_json(g, json_out)
        console.print(f"JSON → {json_out}")
    if dot:
        export_dot(g, dot)
        console.print(f"DOT → {dot}  (render: dot -Tsvg {dot} -o deps.svg)")

    if report and update_baseline and baseline:
        count = write_baseline(baseline, report)
        console.print(f"Baseline with {_dependencies(count)} → {baseline}", soft_wrap=True)
    if report and check:
        if quiet:  # else already shown
            for w in report.warnings:
                console.print(f"[dim yellow]⚠ {escape(w)}[/]", soft_wrap=True)
        result = check_report(report, known, target)
        targets = 1 if target else sum(k == Kind.TARGET for _, k in g.nodes(data="kind"))
        print_check(result, targets)
        if result.new:
            raise typer.Exit(EXIT_CODE)


if sys.version_info < (3, 10):  # pragma: no cover - exercised by the 3.9 CI job
    # With `from __future__ import annotations`, typer only sees strings on
    # Python 3.9 and silently drops the Annotated metadata (short flags, help
    # texts). Resolve the annotations eagerly so the CLI behaves the same.
    main.__annotations__ = {
        name: eval(hint, globals()) if isinstance(hint, str) else hint  # noqa: S307
        for name, hint in main.__annotations__.items()
    }


if __name__ == "__main__":
    app()
