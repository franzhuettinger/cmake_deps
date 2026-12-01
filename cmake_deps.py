#!/usr/bin/env python3
# /// script
# requires-python = ">=3.9,<3.15"
# dependencies = ["cmakelang", "networkx", "rich", "typer", "pydot"]
# ///
"""
cmake_deps.py - Recursively determine the dependencies of a CMake project.

Static analysis (no configure run required):
  * follows add_subdirectory() and include() recursively
  * collects targets (add_library / add_executable / add_custom_target)
  * collects target_link_libraries() and add_dependencies()
  * collects external packages: find_package(), pkg_check_modules(),
    pkg_search_module(), FetchContent_Declare(), ExternalProject_Add(),
    CPMAddPackage(), CPMFindPackage()

Note: all if()/else() branches are evaluated (over-approximation), and
variables are only resolved from plain set() / list(APPEND|PREPEND) calls.

Libraries:
  cmakelang  - lexer/parser for the CMake language
  networkx   - graph, transitivity, cycles, JSON/DOT export
  rich       - tree/table output
  typer      - CLI

Install: uv tool install .   (or: pip install .)
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Iterator, List, Optional

import networkx as nx
import typer
from cmakelang import lex, parse
from cmakelang.lex import TokenType
from cmakelang.parse.common import NodeType, TreeNode
from networkx.readwrite import json_graph
from rich.console import Console
from rich.markup import escape
from rich.table import Table
from rich.tree import Tree

try:  # Python >= 3.9
    from typing import Annotated
except ImportError:  # pragma: no cover
    from typing_extensions import Annotated

console = Console()
app = typer.Typer(add_completion=False, help=__doc__.strip().split("\n\n")[0])

# --------------------------------------------------------------------------- #
# Constants
# --------------------------------------------------------------------------- #
_SKIP_TOKENS = {TokenType.WHITESPACE, TokenType.NEWLINE, TokenType.COMMENT,
                TokenType.BRACKET_COMMENT}
_VAR_RE = re.compile(r"\$\{([A-Za-z0-9_.+-]+)\}")

# target_link_libraries(): visibility keywords and their normalized form
_TLL_VISIBILITY = {
    "PUBLIC": "PUBLIC", "PRIVATE": "PRIVATE", "INTERFACE": "INTERFACE",
    "LINK_PUBLIC": "PUBLIC", "LINK_PRIVATE": "PRIVATE",
    "LINK_INTERFACE_LIBRARIES": "INTERFACE",
}
# target_link_libraries(): per-configuration keywords (not dependencies)
_TLL_CONFIG_KEYWORDS = {"debug", "optimized", "general"}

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

# Edge relations
LINK_RELATIONS = frozenset({"link", "build-order", "alias", "component"})
PACKAGE_RELATIONS = frozenset({"find_package", "pkg-config", "FetchContent",
                               "ExternalProject", "CPM"})
FILE_RELATIONS = frozenset({"add_subdirectory", "include", "defines"}) | PACKAGE_RELATIONS


# --------------------------------------------------------------------------- #
# CMake parsing via cmakelang
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Command:
    name: str
    args: List[str]
    file: Path
    line: int


def _leaf_tokens(node) -> Iterator:
    """All leaf tokens of a subtree (cmakelang yields tokens or TreeNodes)."""
    for child in node.children:
        if isinstance(child, TreeNode):
            yield from _leaf_tokens(child)
        else:
            yield child


def _unquote(tok) -> str:
    s = tok.spelling
    if tok.type == TokenType.QUOTED_LITERAL:
        return s[1:-1]
    if tok.type == TokenType.BRACKET_ARGUMENT:
        return re.sub(r"^\[=*\[|\]=*\]$", "", s)
    return s


def iter_commands(path: Path) -> Iterator[Command]:
    """Yield all commands of a CMake file; function()/macro() bodies are skipped."""
    tokens = lex.tokenize(path.read_text(encoding="utf-8", errors="replace"))
    tree = parse.parse(tokens, parse.ParseContext())

    def walk(node):
        for child in node.children:
            if not isinstance(child, TreeNode):
                continue
            if child.node_type == NodeType.STATEMENT:
                fun = next(c for c in child.children
                           if isinstance(c, TreeNode) and c.node_type == NodeType.FUNNAME)
                args = [_unquote(t) for c in child.children
                        if isinstance(c, TreeNode) and c.node_type == NodeType.ARGGROUP
                        for t in _leaf_tokens(c) if t.type not in _SKIP_TOKENS]
                name_tok = fun.children[0]
                yield Command(name_tok.spelling.lower(), args, path, name_tok.begin.line)
            elif child.node_type == NodeType.FLOW_CONTROL:
                first = next(_leaf_tokens(child))
                if first.spelling.lower() in ("function", "macro"):
                    continue  # a definition, not an invocation
                yield from walk(child)
            else:
                yield from walk(child)

    yield from walk(tree)


def _keyword_value(args: list[str], keyword: str) -> str:
    """Value following `keyword` in an argument list, or ''."""
    try:
        return args[args.index(keyword) + 1]
    except (ValueError, IndexError):
        return ""


def _split_list(args: list[str]) -> list[str]:
    """Flatten CMake ';'-lists (produced by variable expansion) into single items."""
    return [item for arg in args for item in arg.split(";") if item]


# --------------------------------------------------------------------------- #
# Analysis
# --------------------------------------------------------------------------- #
class Kind(str, Enum):
    FILE = "file"
    TARGET = "target"
    PACKAGE = "package"
    UNKNOWN = "unknown"  # referenced in target_link_libraries() but never defined


@dataclass
class Scope:
    """A CMake variable scope. add_subdirectory() creates a child, include() shares it."""
    vars: dict[str, str] = field(default_factory=dict)
    parent: Optional[Scope] = None

    def child(self) -> Scope:
        return Scope(dict(self.vars), parent=self)

    def set(self, name: str, value: Optional[str], parent_scope: bool = False) -> None:
        scope = self.parent if parent_scope else self
        if scope is None:
            return
        if value is None:
            scope.vars.pop(name, None)
        else:
            scope.vars[name] = value

    def expand(self, s: str) -> str:
        for _ in range(5):  # resolve nested ${${x}} with a bounded depth
            new = _VAR_RE.sub(lambda m: self.vars.get(m.group(1), m.group(0)), s)
            if new == s:
                break
            s = new
        return s


@dataclass
class Context:
    """State passed to every command handler."""
    scope: Scope
    file_id: str
    source_dir: Path  # CMAKE_CURRENT_SOURCE_DIR – unchanged by include()
    line: int = 0


class Analyzer:
    def __init__(self, root: Path, module_paths: Optional[list[Path]] = None):
        self.root = root.resolve()
        self.module_paths = list(module_paths or [])
        self.g = nx.DiGraph()
        self.visited: set[Path] = set()
        self.warnings: list[str] = []

    # -- Graph helpers ------------------------------------------------------ #
    def _add_node(self, name: str, kind: Kind, **attrs) -> None:
        """Add or update a node; a known node is never downgraded to UNKNOWN."""
        if kind is Kind.UNKNOWN and name in self.g:
            return
        self.g.add_node(name, kind=kind, **attrs)

    def _rel(self, p: Path) -> str:
        try:
            return str(p.relative_to(self.root))
        except ValueError:
            return str(p)

    def _warn(self, ctx: Context, message: str) -> None:
        self.warnings.append(f"{ctx.file_id}:{ctx.line}: {message}")

    # -- Recursion ---------------------------------------------------------- #
    def run(self) -> Analyzer:
        scope = Scope({"CMAKE_SOURCE_DIR": str(self.root),
                       "PROJECT_SOURCE_DIR": str(self.root),
                       "CMAKE_CURRENT_SOURCE_DIR": str(self.root)})
        self._process(self.root / "CMakeLists.txt", scope, self.root, None, None)
        self._finalize()
        return self

    def _process(self, file: Path, scope: Scope, source_dir: Path,
                 parent: Optional[str], relation: Optional[str]) -> None:
        file = file.resolve()
        fid = self._rel(file)
        self._add_node(fid, Kind.FILE)
        if parent:
            self.g.add_edge(parent, fid, relation=relation)
        if file in self.visited:
            return
        self.visited.add(file)

        try:
            commands = list(iter_commands(file))
        except Exception as e:  # noqa: BLE001 - any parser failure becomes a warning
            self.warnings.append(f"{fid}: parse error: {e}")
            return

        # CMAKE_CURRENT_LIST_* point to the file being processed and are
        # restored afterwards (matters for include(), which shares the scope).
        saved = {k: scope.vars.get(k) for k in ("CMAKE_CURRENT_LIST_DIR", "CMAKE_CURRENT_LIST_FILE")}
        scope.vars.update(CMAKE_CURRENT_LIST_DIR=str(file.parent),
                          CMAKE_CURRENT_LIST_FILE=str(file))
        ctx = Context(scope, fid, source_dir)
        for cmd in commands:
            handler = getattr(self, f"_cmd_{cmd.name}", None)
            if handler:
                ctx.line = cmd.line
                handler([scope.expand(x) for x in cmd.args], ctx)
        for k, v in saved.items():
            scope.set(k, v)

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
                self.g.add_edge(prefix, n, relation="component")

    # -- Variables ---------------------------------------------------------- #
    def _cmd_set(self, a: list[str], ctx: Context) -> None:
        if not a:
            return
        name, values = a[0], a[1:]
        if "CACHE" in values:
            # Cache entries do not override an existing normal variable unless FORCE.
            if name in ctx.scope.vars and "FORCE" not in values:
                return
            values = values[:values.index("CACHE")]
            ctx.scope.set(name, ";".join(values))
            return
        parent_scope = values[-1:] == ["PARENT_SCOPE"]
        if parent_scope:
            values = values[:-1]
        ctx.scope.set(name, ";".join(values) if values else None, parent_scope)

    def _cmd_unset(self, a: list[str], ctx: Context) -> None:
        if a:
            ctx.scope.set(a[0], None, parent_scope="PARENT_SCOPE" in a[1:])

    def _cmd_list(self, a: list[str], ctx: Context) -> None:
        if len(a) >= 3 and a[0] in ("APPEND", "PREPEND"):
            old = [v for v in ctx.scope.vars.get(a[1], "").split(";") if v]
            new = old + a[2:] if a[0] == "APPEND" else a[2:] + old
            ctx.scope.set(a[1], ";".join(new))

    def _cmd_project(self, a: list[str], ctx: Context) -> None:
        if a:
            src = str(ctx.source_dir)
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
        scope.vars["CMAKE_CURRENT_SOURCE_DIR"] = str(sub)
        self._process(lists, scope, sub, ctx.file_id, "add_subdirectory")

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
                self._process(c, ctx.scope, ctx.source_dir, ctx.file_id, "include")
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
        self.g.add_edge(ctx.file_id, a[0], relation="defines")
        if aliased := _keyword_value(a, "ALIAS"):
            self._add_node(aliased, Kind.UNKNOWN)
            self.g.add_edge(a[0], aliased, relation="alias")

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
        for item in a[1:]:
            if item in _TLL_VISIBILITY:
                visibility = _TLL_VISIBILITY[item]
                continue
            if item in _TLL_CONFIG_KEYWORDS:
                continue
            for dep in filter(None, item.split(";")):
                if dep.startswith(("-", "$<")) or _VAR_RE.search(dep):
                    continue  # linker flags, generator expressions, unresolved variables
                self._add_node(dep, Kind.UNKNOWN)
                self.g.add_edge(tgt, dep, relation="link", visibility=visibility)

    def _cmd_add_dependencies(self, a: list[str], ctx: Context) -> None:
        if len(a) < 2 or _VAR_RE.search(a[0]):
            return  # nothing to add, or the target name is an unresolved variable
        self._add_node(a[0], Kind.UNKNOWN)
        for dep in _split_list(a[1:]):
            if _VAR_RE.search(dep):
                continue
            self._add_node(dep, Kind.UNKNOWN)
            self.g.add_edge(a[0], dep, relation="build-order")

    # -- External packages -------------------------------------------------- #
    def _add_package(self, name: str, ctx: Context, via: str, version: str = "") -> None:
        self._add_node(name, Kind.PACKAGE, via=via, version=version)
        self.g.add_edge(ctx.file_id, name, relation=via)

    def _add_component(self, package: str, component: str) -> None:
        self._add_node(component, Kind.PACKAGE, via="component")
        self.g.add_edge(package, component, relation="component")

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
                self._add_component(name, f"{name}::{item}")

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
                self.g.add_edge(imported, module, relation="component")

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
    return g.edge_subgraph((u, v) for u, v, r in g.edges(data="relation") if r in LINK_RELATIONS)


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


def _label(g: nx.DiGraph, n: str) -> str:
    d = g.nodes[n]
    extra = d.get("type") or d.get("via") or ""
    if d.get("version"):
        extra += f" {d['version']}"
    return f"[{_STYLE[d['kind']]}]{escape(n)}[/] [dim]{escape(extra)}[/]"


def dep_tree(g: nx.DiGraph, start: str, relations: frozenset[str],
             max_depth: int, dedupe: bool = True) -> Tree:
    """Render the dependencies of `start` along `relations` as a rich Tree.

    With `dedupe`, a subtree already shown earlier is not expanded again;
    this keeps the output linear instead of exponential for large DAGs.
    """
    tree = Tree(_label(g, start))
    expanded: set[str] = set()

    def children(node):
        return [s for s in sorted(g.successors(node))
                if g.edges[node, s].get("relation") in relations]

    def rec(node, branch, path, depth):
        if depth >= max_depth:
            return
        expanded.add(node)
        for succ in children(node):
            text = _label(g, succ)
            if vis := g.edges[node, succ].get("visibility"):
                text += f" [dim]({vis.lower()})[/]"
            if succ in path:
                branch.add(text + " [red]⟲ cycle[/]")
            elif dedupe and succ in expanded and children(succ):
                branch.add(text + " [dim]… (shown above)[/]")
            else:
                rec(succ, branch.add(text), path | {succ}, depth + 1)

    rec(start, tree, {start}, 0)
    return tree


def print_overview(g: nx.DiGraph, depth: int, dedupe: bool) -> None:
    forest = Tree("[bold]Targets[/] [dim](roots = not linked by any other target)[/]")
    for root in root_targets(g):
        forest.add(dep_tree(g, root, LINK_RELATIONS, depth, dedupe))
    console.print(forest)

    table = Table("Package", "Version", "Source", "Declared in", title="External packages")
    for n in declared_packages(g):
        d = g.nodes[n]
        files = sorted(p for p in g.predecessors(n) if g.nodes[p]["kind"] == Kind.FILE)
        table.add_row(escape(n), escape(d.get("version", "")), d["via"], escape(", ".join(files)))
    console.print(table)


def print_target(g: nx.DiGraph, target: str, depth: int, dedupe: bool) -> None:
    console.print(dep_tree(g, target, LINK_RELATIONS, depth, dedupe))
    console.print(f"\n[bold]{len(transitive_deps(g, target))}[/] transitive dependencies.")


def print_diagnostics(an: Analyzer) -> None:
    g = an.g
    cycles = find_cycles(g)
    if cycles:
        console.print("[bold red]Cyclic dependencies:[/]")
        for c in cycles:
            console.print("  " + escape(" → ".join(c + [c[0]])))
    unknown = sorted(n for n, k in g.nodes(data="kind") if k == Kind.UNKNOWN)
    if unknown:
        console.print(f"[yellow]Unresolved (system libraries etc.):[/] {escape(', '.join(unknown))}")
    for w in an.warnings:
        console.print(f"[dim yellow]⚠ {escape(w)}[/]")


def _plain_graph(g: nx.DiGraph) -> nx.DiGraph:
    """Copy of g with Enum attributes converted to plain strings."""
    out = nx.DiGraph(g)
    for _, d in out.nodes(data=True):
        d["kind"] = d["kind"].value
    return out


def export_json(g: nx.DiGraph, path: Path) -> None:
    data_graph = _plain_graph(g)
    try:
        data = json_graph.node_link_data(data_graph, edges="edges")  # networkx >= 3.4
    except TypeError:
        data = json_graph.node_link_data(data_graph, link="edges")
    path.write_text(json.dumps(data, indent=2))


def export_dot(g: nx.DiGraph, path: Path) -> None:
    out = _plain_graph(g)
    for n, d in out.nodes(data=True):
        kind = Kind(d["kind"])
        d.update(style="filled", fillcolor=_DOT_COLORS[kind],
                 shape="note" if kind is Kind.FILE else "box")
    for _, _, d in out.edges(data=True):
        d["label"] = d.get("relation", "")
    # DOT parsers choke on colons in node IDs (Qt6::Core) → quote all IDs
    out = nx.relabel_nodes(out, {n: f'"{n}"' for n in out.nodes})
    nx.drawing.nx_pydot.write_dot(out, path)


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
    module_path: Annotated[Optional[List[Path]], typer.Option(
        "--module-path", "-m", help="Additional CMAKE_MODULE_PATH directories")] = None,
    dot: Annotated[Optional[Path], typer.Option(
        "--dot", help="Export the graph as Graphviz DOT")] = None,
    json_out: Annotated[Optional[Path], typer.Option(
        "--json", help="Export the graph as JSON")] = None,
) -> None:
    """Analyze SOURCE_DIR recursively and show its dependency graph."""
    top = source_dir / "CMakeLists.txt"
    if not top.is_file():
        raise typer.BadParameter(f"No CMakeLists.txt in {source_dir}", param_hint="SOURCE_DIR")

    an = Analyzer(source_dir, module_path).run()
    g = an.g
    dedupe = not full

    if files:
        console.print(dep_tree(g, an._rel(top.resolve()), FILE_RELATIONS, depth, dedupe))
    elif target:
        if target not in g:
            console.print(f"[red]Target '{escape(target)}' not found.[/]")
            raise typer.Exit(1)
        print_target(g, target, depth, dedupe)
    else:
        print_overview(g, depth, dedupe)

    print_diagnostics(an)

    if json_out:
        export_json(g, json_out)
        console.print(f"JSON → {json_out}")
    if dot:
        export_dot(g, dot)
        console.print(f"DOT → {dot}  (render: dot -Tsvg {dot} -o deps.svg)")


if __name__ == "__main__":
    app()
