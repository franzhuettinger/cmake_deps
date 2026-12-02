# CMakeDeps

`cmake_deps.py` **recursively determines the dependencies of a CMake project**: targets, link relationships, included files and external packages. It reads the `CMakeLists.txt` files directly (static analysis), so no `cmake` configure run and no build directory are needed.

Results are printed as a colored tree or table in the terminal. The graph can optionally be exported as JSON or Graphviz DOT.

---

## Features

- **Recursive file analysis:** follows `add_subdirectory()` and `include()` (including lookup via `CMAKE_MODULE_PATH`)
- **Targets:** detects `add_library()`, `add_executable()` and `add_custom_target()`, including the target type (`STATIC`, `SHARED`, `INTERFACE`, `OBJECT`, `IMPORTED`, `ALIAS` …)
- **Target dependencies:** `target_link_libraries()` (with `PUBLIC`/`PRIVATE`/`INTERFACE` visibility; the legacy `LINK_*` keywords are normalized) and `add_dependencies()`
- **External packages:**
  - `find_package()` (with version and components after `COMPONENTS`, `OPTIONAL_COMPONENTS` or `REQUIRED`)
  - `pkg_check_modules()` / `pkg_search_module()` (version constraints such as `glib-2.0>=2.10` are split off; `IMPORTED_TARGET` creates a `PkgConfig::<prefix>` node)
  - `FetchContent_Declare()` and `ExternalProject_Add()` (version taken from `GIT_TAG`)
  - `CPMAddPackage()` / `CPMFindPackage()` (short form like `gh:user/repo@1.2.3#tag` as well as the keyword form)
- **Variable resolution:** `set()` (including `CACHE` and `PARENT_SCOPE`), `unset()`, `list(APPEND|PREPEND)`, and nested `${${x}}` up to 5 levels
- **Namespaced references** such as `fmt::fmt` are attached to their package (`fmt`) when it was declared
- **Cycle detection** in the link graph
- **List of unresolved references**, e.g. system libraries such as `pthread` or `m`
- **Export** as an interactive HTML tree (no extra tools needed), JSON (networkx node-link format) or DOT (Graphviz)

## Installation

Requires **Python 3.9 – 3.14**. Python 3.15 is not supported yet because the `cmakelang` parser (latest release 0.6.13) fails on it. The package metadata enforces this range, so an installer on 3.15 refuses with a clear error instead of producing an empty analysis.

Installing the project provides the `cmake-deps` command. You can install it straight from GitHub or from a local checkout.

### Directly from GitHub

No clone and no PyPI release are needed. pip and uv build the package straight from the repository.

As a global command-line tool with [uv](https://docs.astral.sh/uv/) (recommended):

```bash
uv tool install git+https://github.com/franzhuettinger/cmake_deps.git
```

With pip, inside a virtual environment (see [below](#with-pip-in-a-virtual-environment) for why on macOS):

```bash
pip install "git+https://github.com/franzhuettinger/cmake_deps.git"
```

To install a specific branch, tag or commit, append `@<ref>` to the URL, e.g. `…/cmake_deps.git@v0.1.0`.

Update to the latest version on GitHub:

```bash
uv tool upgrade cmake-deps
```

```bash
pip install --force-reinstall --no-deps "git+https://github.com/franzhuettinger/cmake_deps.git"
```

The version number only changes with a release, so pip needs `--force-reinstall` to pick up new commits. `--no-deps` leaves the dependencies alone.

### From a local checkout

Run the commands in this and the following sections from the repository root.

#### As a global command-line tool (recommended)

With uv:

```bash
uv tool install .
```

uv creates an isolated environment, picks a compatible Python (downloading one if necessary) and links `cmake-deps` into `~/.local/bin`. If that directory is not on your `PATH` yet, add it once and open a new shell:

```bash
uv tool update-shell
```

Update after pulling changes, or uninstall:

```bash
uv tool install --reinstall .
```

```bash
uv tool uninstall cmake-deps
```

Alternatively with [pipx](https://pipx.pypa.io/): `pipx install .` (use `--python python3.13` if your default Python is 3.15).

#### With pip in a virtual environment

Homebrew's Python on macOS does not allow `pip install` into the system interpreter (PEP 668), so use a virtual environment:

```bash
python3.13 -m venv .venv
```

```bash
source .venv/bin/activate
```

```bash
pip install .
```

The uv equivalent:

```bash
uv venv -p 3.13 && source .venv/bin/activate && uv pip install .
```

`cmake-deps` is then available while the environment is active. For development, `pip install -e .` (or `uv pip install -e .`) installs the project in editable mode so changes to `cmake_deps.py` take effect immediately.

### Without installing

The script contains [inline script metadata (PEP 723)](https://peps.python.org/pep-0723/), so uv can run it directly and installs the dependencies on the fly:

```bash
uv run cmake_deps.py SOURCE_DIR
```

### Dependencies

| Library     | Purpose                                         |
|-------------|-------------------------------------------------|
| `cmakelang` | Lexer/parser for the CMake language             |
| `networkx`  | Graph, transitivity, cycles, JSON/DOT export    |
| `rich`      | Tree and table output in the terminal           |
| `typer`     | Command-line interface                          |
| `pydot`     | DOT export (only needed for `--dot`)            |

All dependencies are installed automatically by the methods above. The HTML export needs nothing else. Only rendering the DOT file additionally requires [Graphviz](https://graphviz.org/), e.g. via `brew install graphviz`.

## Usage

```bash
cmake-deps SOURCE_DIR [OPTIONS]
```

Without installing, use `uv run cmake_deps.py` instead of `cmake-deps`.

`SOURCE_DIR` is the directory that contains the top-level `CMakeLists.txt`.

### Options

| Option | Short | Description |
|--------|-------|-------------|
| `--target NAME` | `-t` | Show only the dependency tree of this target, plus the number of its transitive dependencies |
| `--files` | | Show the file hierarchy (`add_subdirectory`/`include`) together with the targets and packages each file defines or declares |
| `--depth N` | `-d` | Maximum tree depth (default: 99) |
| `--full` | | Repeat subtrees that were already shown (see below) |
| `--dep PATTERN` | | Only show subtrees that lead to a dependency matching `PATTERN`; can be given multiple times (see [Filtering by dependency](#filtering-by-dependency)) |
| `--module-path DIR` | `-m` | Additional directory for `include()` modules; can be given multiple times |
| `--json FILE` | | Export the complete graph as JSON |
| `--dot FILE` | | Export the complete graph as Graphviz DOT |
| `--html FILE` | | Export an interactive, self-contained HTML tree (see [Interactive HTML tree](#interactive-html-tree)) |
| `--quiet` | `-q` | Skip the terminal tree and diagnostics; useful together with the exports |
| `--help` | | Show help |

### Examples

Overview of all targets and external packages:

```bash
cmake-deps ~/src/myproject
```

Transitive dependencies of a single target:

```bash
cmake-deps ~/src/myproject -t myapp
```

File structure of the project, limited to 3 levels:

```bash
cmake-deps ~/src/myproject --files -d 3
```

Only the targets that (transitively) depend on zlib or Qt:

```bash
cmake-deps ~/src/myproject --dep zlib --dep Qt
```

Create an interactive HTML tree without printing to the terminal, and open it:

```bash
cmake-deps ~/src/myproject --html deps.html -q
```

```bash
open deps.html
```

Export the graph and render it as SVG (requires Graphviz):

```bash
cmake-deps ~/src/myproject --dot deps.dot --json deps.json
```

```bash
dot -Tsvg deps.dot -o deps.svg
```

## Interactive HTML tree

`--html FILE` writes a single, self-contained HTML file. It needs neither Graphviz nor a server nor internet access: the graph is embedded in the file, and everything is drawn with plain JavaScript and SVG. You can open it in any browser, attach it to a mail or put it on a wiki.

- **Mind-map layout:** root targets on the left, dependencies to the right, colored like the terminal output. Line style shows the link visibility (solid public, dashed private, dotted interface).
- **Expand and collapse** by clicking a node, or use *Expand all* / *Collapse all*. Collapsed nodes show how many children they have (`+4`). As in the terminal, a subtree that already appears higher up stays collapsed and is marked `↑ shown above`, but you can still open it.
- **Filter field** with the same rules as `--dep`. If you pass `--dep` together with `--html`, it becomes the initial filter. Press `/` to jump into the field.
- **Details panel:** clicking a node shows its type, version, defining file, direct dependencies and direct users, all clickable.
- **Who uses this?** shows a reverse tree with everything that depends on the selected node, directly or transitively, e.g. all targets affected by `ZLIB::ZLIB`. In this view the filter only highlights matches instead of hiding branches.
- **Targets / Files** switches between the link graph and the file hierarchy (`add_subdirectory`/`include` and what each file declares).
- **Diagnostics** (cycles, unresolved names, warnings) are listed in a collapsible section in the header.
- Light and dark mode follow the system setting.

## Output

### Default mode (without `--target` / `--files`)

1. **Target forest:** one tree of link dependencies per root target, i.e. a target that no other target links to. If a group of targets only link to each other in a cycle (e.g. `app → net → app`), one of them is used as the root so the group still shows up.
2. **"External packages" table:** package name, version, source (`find_package`, `FetchContent`, `CPM` …) and the files that declare it.

All modes then print:

- **Cyclic dependencies** (red), e.g. `app → net → app`
- **Unresolved names** (yellow): referenced in `target_link_libraries()` but never defined. These are usually system libraries.
- **Warnings**, e.g. for an `add_subdirectory()`/`include()` that was not found, or a parse error

### Repeated subtrees

A dependency that several targets share is expanded only the first time it appears in the output, also across the trees of different root targets. Later occurrences are marked `… (shown above)`. This keeps the output small for large projects, where a fully expanded tree can grow exponentially. Use `--full` to expand every occurrence.

### Filtering by dependency

In large projects even `--depth 1` can produce hundreds of lines. `--dep PATTERN` restricts the output to what matters for specific dependencies:

- **Matching:** a pattern matches every target, package or unresolved name (not file paths) that contains it, ignoring case. `--dep zlib` matches `ZLIB` and `ZLIB::ZLIB`; `--dep Qt` matches `Qt6`, `Qt6::Core`, but also e.g. `QtKeychain` or `myqtwidgets`. For exact control, use a glob with `*`, `?` or `[…]`, which must match the whole name (again ignoring case): `--dep 'Qt6::*'`. Quote globs so the shell does not expand them.
- **Several patterns** are combined with OR: `--dep zlib --dep Qt` shows everything that leads to zlib *or* Qt.
- **Trees** keep only the branches that lead to a match; matches are highlighted in reverse video. Below a match, the tree only continues if it leads to another match.
- **Default mode** shows only the root targets that lead to a match, and the package table only lists matching packages.
- **`--target`** shows the filtered tree of that target and how many of its transitive dependencies match.
- **`--files`** shows only the files that define or declare a match, plus the files that include them.
- **Diagnostics:** only cycles on a path to a match and only matching unresolved names are listed. Warnings are always shown.
- If no name matches any pattern, the tool reports this and exits with status 1.

`--dep` does not reduce the exports: `--json` and `--dot` always contain the complete graph, and `--html` embeds the complete graph with `--dep` as its initial, changeable filter.

### Colors

| Color   | Node kind | Meaning |
|---------|-----------|---------|
| Cyan    | `file`    | CMake file |
| Green   | `target`  | Target defined in the project |
| Magenta | `package` | External package or package component (e.g. `Qt6::Core`) |
| Yellow  | `unknown` | Referenced but not defined |

The DOT export uses light blue, pale green, plum and khaki for the same categories. Files are drawn as `note` shapes, everything else as `box`.

## Graph model

Internally the script builds a directed `networkx.DiGraph`. Every edge has a `relation` attribute:

| `relation` | From → To | Source |
|------------|-----------|--------|
| `add_subdirectory` | file → file | `add_subdirectory()` |
| `include` | file → file | `include()` |
| `defines` | file → target | `add_library()` / `add_executable()` / `add_custom_target()` |
| `link` | target → target/package | `target_link_libraries()`, with an additional `visibility` attribute |
| `build-order` | target → target | `add_dependencies()` |
| `alias` | alias target → target | `add_library(X ALIAS Y)` |
| `find_package`, `pkg-config`, `FetchContent`, `ExternalProject`, `CPM` | file → package | the respective command |
| `component` | package → component | `find_package(… COMPONENTS …)`, `PkgConfig::<prefix>` → module, `fmt` → `fmt::fmt` |

The **link relations** `link`, `build-order`, `alias` and `component` are used for target trees, the transitive closure and cycle detection.

Node attributes: `kind` (`file`/`target`/`package`/`unknown`), plus `type`, `defined_in`, `via`, `version` and `project` depending on the kind.

Undefined names with a namespace (`Foo::Bar`) are classified as `package` at the end of the analysis.

## Code structure

| Section | Contents |
|---------|----------|
| **Constants** | CMake keyword sets and the edge relation groups (`LINK_RELATIONS`, `FILE_RELATIONS`, …) |
| **CMake parsing** (`iter_commands`) | Tokenizes and parses a file with `cmakelang` and yields each command as `Command(name, args, file, line)`. Bodies of `function()`/`macro()` are skipped. |
| **`Scope`** | Variable scope with `${VAR}` expansion and a link to its parent for `PARENT_SCOPE`. `add_subdirectory()` creates a child scope; `include()` shares the caller's scope (as CMake does). |
| **`Context`** | State passed to each command handler: scope, current file, `CMAKE_CURRENT_SOURCE_DIR` and line number. |
| **`Analyzer`** | Walks the files recursively and calls the matching handler `_cmd_<name>(args, ctx)` for each command. Supporting a new command means adding another `_cmd_…` method. |
| **Graph queries** | `relation_subgraph`, `link_subgraph`, `transitive_deps`, `root_targets`, `find_cycles`, `declared_packages`, plus `match_nodes` and `relevant_nodes` for `--dep` |
| **Output** | `dep_tree` (rich tree with cycle marker `⟲`), `print_overview`, `print_target`, `print_files`, `print_diagnostics`, `export_json`, `export_dot`, `export_html` |
| **CLI** (`main`) | `typer` command that selects the mode and triggers the exports |
| **`cmake_deps_html.py`** | HTML/CSS/JavaScript template of the interactive tree; `render_html()` embeds the graph data as JSON |

## Limitations

The analysis is static on purpose and therefore an approximation:

- **`if()`/`else()`:** all branches are evaluated. This over-approximates, so platform-specific dependencies all appear at once.
- **Variables:** only the commands listed under *Features* are evaluated. Values from `option()`, the environment, `string()`, `file()` or function results remain unknown. Entries with unresolved `${…}` are ignored in `target_link_libraries()`.
- **Functions and macros:** their definitions are skipped and their calls are not evaluated. Targets created inside wrapper functions (e.g. `my_add_library()`) are therefore not detected.
- **Each file is analyzed only once**, even if it is included from several places with different variables.
- **Generator expressions** (`$<…>`) and linker flags (`-l…`, `-Wl,…`) are ignored.
- **Built-in CMake modules** (e.g. `include(FetchContent)`) are not followed and are skipped silently.
- **Contents of external packages** (e.g. sources fetched by `FetchContent`) are not analyzed, only their declaration.
- `target_include_directories()`, `target_sources()` and similar commands are not evaluated.
