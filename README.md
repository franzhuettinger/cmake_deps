# cmake-deps

[![Tests](https://github.com/franzhuettinger/cmake_deps/actions/workflows/tests.yml/badge.svg)](https://github.com/franzhuettinger/cmake_deps/actions/workflows/tests.yml)

Show the dependencies of a CMake project as a tree: targets, link relationships, external packages and included files. It also finds dependencies that are missing in the CMake files, such as headers used without linking their target.

`cmake-deps` reads the `CMakeLists.txt` files directly (static analysis). You don't need a configure run, a build directory or a working toolchain, so it also works on projects you cannot build locally. If you have a build directory, it can [add what CMake actually did](#configured-builds).

```text
Targets (roots = not linked by any other target)
└── app executable
    ├── Qt6::Widgets component (private)
    ├── core library:static (private)
    │   ├── Qt6::Core component (public)
    │   └── fmt::fmt component (public)
    └── net library:shared (private)
        ├── PkgConfig::GLIB imported-target (private)
        │   └── glib-2.0 pkg-config >=2.10
        └── Sample::core library:alias (private)
            └── core library:static … (shown above)
```

## Features

- Follows `add_subdirectory()` and `include()` recursively.
- Finds targets and their links (`target_link_libraries()` with `PUBLIC`/`PRIVATE`/`INTERFACE`, `add_dependencies()`, aliases).
- Finds external packages: `find_package()` (with version and components), `pkg_check_modules()`, `pkg_search_module()`, `FetchContent_Declare()`, `ExternalProject_Add()` and CPM.
- Keeps every place that establishes a dependency, with file and line, even if two targets are related in several ways.
- Shows the `if()` condition under which each dependency applies.
- Optionally compares with configured builds: finds targets from wrapper functions and shows which presets and configurations a dependency is active in.
- Optionally scans `#include` lines and finds [headers used without linking their target](#include-analysis).
- Optionally lists [source files that belong to no target](#files-in-no-target).
- [Fails a CI job](#checks-in-ci) when a new undeclared dependency appears.
- Detects cycles and lists unresolved names such as system libraries.
- `--dep zlib` cuts the output down to the parts that lead to specific dependencies, which matters in large projects.
- Exports an **interactive HTML tree** that needs no extra tools, as well as JSON and Graphviz DOT.

## Installation

Requires Python 3.9 or newer.

The recommended way is [uv](https://docs.astral.sh/uv/). It installs `cmake-deps` as a global command in its own environment and picks a compatible Python automatically:

```bash
uv tool install git+https://github.com/franzhuettinger/cmake_deps.git
```

If your shell cannot find `cmake-deps` afterwards, run `uv tool update-shell` once and open a new terminal.

Alternatively, use pip inside a virtual environment. Homebrew's Python on macOS does not allow installing into the system interpreter.

```bash
python3 -m venv .venv && source .venv/bin/activate
```

```bash
pip install "git+https://github.com/franzhuettinger/cmake_deps.git"
```

To pin a version, append a branch, tag or commit: `…/cmake_deps.git@<ref>`.

**Update** with `uv tool upgrade cmake-deps`. With pip, run the install command again with `--force-reinstall --no-deps`; without `--force-reinstall`, pip ignores new commits because the version number stays the same. **Uninstall** with `uv tool uninstall cmake-deps` or `pip uninstall cmake-deps`.

## Usage

```bash
cmake-deps SOURCE_DIR [OPTIONS]
```

`SOURCE_DIR` is the directory with the top-level `CMakeLists.txt`.

| Option | Description |
|--------|-------------|
| `-t`, `--target NAME` | Show only this target's dependency tree |
| `--files` | Show the file hierarchy and what each file defines or declares |
| `--dep PATTERN` | Show only branches that lead to a matching dependency; repeatable ([details](#filtering-by-dependency)) |
| `-d`, `--depth N` | Maximum tree depth (default: 99) |
| `--full` | Expand subtrees again that were already shown |
| `--build-dir DIR` | Also read this configured build directory; runs nothing; repeatable ([details](#configured-builds)) |
| `--preset NAME` | Configure this CMake preset and use the result; **runs the project's CMake code**; repeatable |
| `--includes` | Scan `#include` lines and compare them with the links ([details](#include-analysis)) |
| `--tlog` | Check the includes against the log files of an MSBuild build; implies `--includes`, needs `--build-dir` or `--preset` |
| `--uncaptured` | List C/C++ files that belong to no target ([details](#files-in-no-target)) |
| `--exclude GLOB` | Files or directories that `--uncaptured` ignores, relative to `SOURCE_DIR`; repeatable |
| `--check` | Exit with code 3 if there are undeclared dependencies; implies `--includes` ([details](#checks-in-ci)) |
| `--baseline FILE` | Known undeclared dependencies that `--check` accepts |
| `--update-baseline` | Write the current undeclared dependencies to the `--baseline` file; implies `--includes` |
| `-m`, `--module-path DIR` | Additional directory for `include()` modules; repeatable |
| `--html FILE` | Write the interactive HTML tree ([details](#interactive-html-tree)) |
| `--json FILE` | Write the complete graph as JSON ([format](#json-format)) |
| `--dot FILE` | Write the complete graph as Graphviz DOT |
| `-q`, `--quiet` | Skip the terminal output, e.g. when only exporting |

### Examples

```bash
# Overview of all targets and external packages
cmake-deps ~/src/myproject

# Dependencies of one target
cmake-deps ~/src/myproject -t myapp

# Only what leads to zlib or Qt
cmake-deps ~/src/myproject --dep zlib --dep Qt

# Headers that are used without linking their target
cmake-deps ~/src/myproject --includes

# Compare two CMake presets (runs the project's CMake code)
cmake-deps ~/src/myproject --preset debug --preset release

# Interactive HTML tree, no terminal output (macOS: open it with `open`)
cmake-deps ~/src/myproject --html deps.html -q && open deps.html

# Graphviz (requires the Graphviz `dot` tool)
cmake-deps ~/src/myproject --dot deps.dot -q && dot -Tsvg deps.dot -o deps.svg
```

### Terminal output

The default mode shows one tree per root target (a target that no other target links to) and a table of external packages. All modes then list cycles, unresolved names and warnings, such as an `add_subdirectory()` whose directory is missing.

The note in parentheses lists how a dependency is declared. `(public, private, build-order)` means that it is linked with different visibilities in different places and also appears in `add_dependencies()`. `if WIN32` shows the condition under which it applies; long conditions are shortened, the JSON export has the full text. With [configured builds](#configured-builds), `only in debug` names the presets and configurations it was found in.

Colors: green for targets, magenta for external packages and components, yellow for names that are referenced but not defined, cyan for CMake files. A dependency that appears more than once is expanded only the first time; later occurrences are marked `… (shown above)`. Use `--full` to expand every occurrence.

## Filtering by dependency

In large projects even `--depth 1` can print hundreds of lines. `--dep PATTERN` keeps only the branches that lead to a matching target or package and highlights the matches.

- A plain pattern matches every name that contains it, ignoring case. `zlib` matches `ZLIB` and `ZLIB::ZLIB`; `Qt` also matches names like `QtKeychain`.
- A glob with `*`, `?` or `[…]` must match the whole name, e.g. `--dep 'Qt6::*'`. Quote it so the shell doesn't expand it.
- Multiple `--dep` options are combined with OR.
- The filter works with the overview, `--target` and `--files`. The package table and the diagnostics are filtered as well.
- If nothing matches, `cmake-deps` says so and exits with status 1.

Exports always contain the complete graph. For `--html`, `--dep` sets the initial filter, which you can change in the page.

## Configured builds

Static analysis cannot see what wrapper functions create or which conditions are true. A configured build directory answers both. Pass several to compare them:

```bash
cmake-deps . --preset debug --preset release
```

```text
Examined configurations: debug (Debug), release (Release)
Targets (roots = not linked by any other target)
└── app executable
    ├── core library:static (private)
    ├── memcheck library:static (private; if ENABLE_MEMCHECK; only in debug)
    └── winsock library:static (private; if WIN32; not active in any examined configuration)
```

**`--preset NAME`** runs `cmake --preset NAME` with tracing enabled. This executes the project's CMake code and updates the preset's build directory. The command is printed first. `cmake-deps` never deletes anything, never uses `--fresh` and never runs `conan install`; if Conan's files are missing, run that yourself first. CMake's output goes to stderr.

**`--build-dir DIR`** only reads files and runs nothing. The directory needs a File API reply and a trace file named `cmake-deps-trace.json`. To create both, request the File API reply once:

```bash
cmake -E make_directory build/.cmake/api/v1/query/client-cmake-deps
```

```bash
cmake -E touch build/.cmake/api/v1/query/client-cmake-deps/codemodel-v2
```

Then configure as usual with these additional options:

```bash
cmake -B build --trace-expand --trace-format=json-v1 --trace-redirect=build/cmake-deps-trace.json
```

The trace provides targets, links and packages, including those from wrapper functions. The File API provides sources, include directories and defines per configuration. With only one of the two, the result is incomplete and a warning says so.

For packages from Conan's `CMakeDeps` generator, the package table shows `conan` as the source and the version that was found.

## Include analysis

`--includes` follows the `#include` lines of all sources and compares the headers a target uses with the targets it links. It needs no compiler, but is more accurate with a [configured build](#configured-builds), which provides the exact include paths.

```text
Include analysis: 2 findings
  undeclared: app -> net (medium confidence; in debug)
    app/main.cpp:4 -> app/client.h:2 -> net/include/net/socket.h  if defined(USE_NET)
  transitive-only: app -> core (medium confidence; via ui)
    app/main.cpp:2 -> core/include/core/types.h
```

| Finding | Meaning |
|---------|---------|
| `undeclared` | The target uses a header of a target it does not link, not even indirectly |
| `transitive-only` | The header is only available because a linked target passes it on with `PUBLIC` or `INTERFACE` |
| `ambiguous` | Several targets could own the header, and none of them is linked directly |
| `possibly-unused` | The target is linked, but none of its headers is used. **This is only a hint:** it can still be needed, for example for symbols declared elsewhere |

An `#include` counts for the target that owns the file it is written in. If a header of `ui` includes a header of `core`, that concerns `ui`, not everyone who uses `ui`.

**Who owns a header** is decided by the first rule that applies:

1. A target lists it in its sources or in a `FILE_SET` (high confidence).
2. A target exposes its directory as a `PUBLIC` or `INTERFACE` include directory; the most specific directory wins (medium). Headers of Conan packages are found the same way (high).
3. A target is defined in the nearest directory above it (low). This rule comes before rule 2 if that directory is more specific than any include directory, for example if a target exposes the whole source tree.

The confidence also drops to low if the include path is unknown and the header was found by searching the include directories of all targets (`"resolution": "guessed"`).

**`--tlog`** reads the `CL.read.*.tlog` files that MSBuild writes while compiling. Build the project first, then add `--tlog` to `--build-dir` or `--preset`. Includes that the compiler really read get high confidence, those it did not read get low confidence, and headers that the scan missed are added. Headers that come from a precompiled header do not appear in these files, so they are left unconfirmed. MSBuild does not log files below `%TEMP%` and `AppData`, so the project must be located elsewhere.

The scanner handles comments, raw strings, line continuations and include guards. It records `#if` conditions as text and skips `#if 0`. `#include MACRO` cannot be resolved and is listed in the JSON export. Headers of the system, the SDK and the standard library are ignored.

## Files in no target

`--uncaptured` lists the C and C++ files below `SOURCE_DIR` that no target contains. Pass all your presets, because a file counts as captured if any of them compiles it:

```bash
cmake-deps . --preset debug --preset release --uncaptured --exclude third_party
```

```text
Files in no target: 1 orphan, 1 inactive, 42 included-only
  orphan: old/legacy.cpp (high confidence; depends on core)
  inactive: src/win.cpp (medium confidence; core if WIN32)
  included-only: src/impl.cpp (medium confidence; included by src/core.cpp:12)
```

| Category | Meaning |
|----------|---------|
| `orphan` | In no target, and not included by any file that is |
| `inactive` | Only in a target under a condition that holds in none of the configured builds, or only included by such a file |
| `included-only` | In no target, but reached through `#include`. This is normal for headers, so the terminal only counts them; `.cpp` files are listed |

Orphans also show which targets they depend on. Their include path is unknown, so the headers are searched for next to the file, in the include directories of all targets and finally anywhere in the project. In the JSON export (`graph.uncaptured_files`), such matches are marked as `guessed` or `ambiguous`.

The confidence of an orphan is high with configured builds, medium without them, and low if it may belong to a target whose sources are unknown or is passed to an unknown function such as `my_add_library()`. Projects that use such functions therefore need a configured build for a useful result. Without configured builds, conditions are not decided, so there are no `inactive` files. Version control and build directories are skipped.

## Checks in CI

`--check` exits with code 3 if a target uses headers of a target it does not link, that is, if there is an `undeclared` finding. Other findings do not fail the check. Exports are still written.

```bash
cmake-deps . --preset debug --check --quiet
```

If a project already has undeclared dependencies, record them in a baseline file once and commit it:

```bash
cmake-deps . --preset debug --baseline deps-baseline.json --update-baseline
```

From then on, only new ones fail the check:

```bash
cmake-deps . --preset debug --check --baseline deps-baseline.json
```

The baseline contains pairs of target names, no lines, so it stays valid when code moves. It also means that further includes between a known pair are accepted. Entries that are no longer found are listed but do not fail the check; run `--update-baseline` to remove them. Always use the same presets for both commands.

- `--quiet` does not hide the result of the check.
- With `--target`, only that target is checked. `--update-baseline` always writes all targets, so it cannot be combined with `--target` or `--check`.
- All confidence levels count, except findings that `--tlog` refutes completely.
- The result names the number of targets that were checked. Targets from wrapper functions are missing without a configured build, so a passed check only covers what the analysis could see.
- Exit codes: 0 passed, 1 error (for example a failed configure run), 2 wrong usage or unreadable baseline, 3 undeclared dependencies.

## JSON format

`--json FILE` writes the graph in the networkx node-link format, with one edge per pair of nodes. `schema_version` identifies the format.

```json
{
  "source": "a", "target": "b", "relation": "link", "visibility": "PUBLIC", "condition": "",
  "evidence": [
    {"relation": "link", "visibility": "PUBLIC", "file": "CMakeLists.txt", "line": 3,
     "condition": "", "preset": "", "config": "", "origin": "static", "via": ""}
  ]
}
```

`evidence` lists every place that establishes the dependency. `relation` and `visibility` summarize it: links take precedence over other relations, and the widest visibility wins. `condition` on the edge is empty if at least one place applies unconditionally; otherwise the conditions of all places are joined with `OR`. File IDs always use `/`, on Windows too.

`origin` tells where evidence comes from: `static` (read from the CMake files), `trace` or `fileapi` (see [Configured builds](#configured-builds)). For the last two, `preset` names the preset or build directory. `config` is empty if the evidence holds in all its configurations. If a wrapper function created the dependency, `file` and `line` point to its call and `via` to the command inside it.

With configured builds, `graph.configurations` lists what was examined, and `active_in` on each edge lists where it holds: `"debug"` for a whole preset, `"debug/Release"` for a single configuration, or an empty list if it was found in none of them.

With `--includes`, edges get the additional relation `header`, with origin `include-scan` or `tlog`, for every header one target uses from another, and `finding` names the kind of finding, if any. It never affects the link tree. `graph.findings` holds the findings: `kind`, `target`, `owner` (or `candidates`), `method`, `confidence`, `via`, `active_in` and the `evidence` with its `chain` of `#include` lines. `graph.unresolved_includes` lists the lines that could not be resolved.

The `condition` of an `evidence` entry is the text of all conditions that have to hold, or empty if the dependency always applies:

- Nested `if()` blocks are joined with `AND`. `elseif()` and `else()` include the negated earlier branches, for example `NOT WIN32 AND APPLE`.
- Files added under a condition with `add_subdirectory()` or `include()` inherit it.
- List items that were added to a variable under a condition keep it when the variable is used later.
- Simple generator expressions appear as `CONFIG:Debug`, `PLATFORM_ID:Windows`, `BUILD_INTERFACE`, `INSTALL_INTERFACE` or `LINK_ONLY`.

Target nodes list their files in `sources` and their include directories in `include_dirs`. Each entry has the same fields as `evidence`, except that `path` replaces `relation`. `file_set` names the `FILE_SET`, if any. If `resolved` is `false`, `path` holds the original text because it could not be determined, for example for sources collected by a function. Configured builds add `defines` and the real paths.

**Changed in schema version 2** (version 1 had no `schema_version` field):

- `schema_version`, `evidence`, `condition`, `active_in`, `finding`, `sources`, `include_dirs` and `defines` are new.
- `relation` and `visibility` used to hold whatever was found last, so a link could be reported as `build-order`. They are now the summary described above.
- On Windows, file IDs used to contain backslashes.

## Interactive HTML tree

`--html FILE` writes a single HTML file that you can open in any browser, attach to an email or put on a wiki. It works offline and loads nothing from the internet, so no Graphviz and no server are needed.

- Mind-map layout: root targets on the left, dependencies to the right. Click a node to expand or collapse it. The line style shows the link visibility: solid for public, dashed for private, dotted for interface.
- The filter field works like `--dep`. Press `/` to jump into it.
- Clicking a node shows its details: type, version, defining file, direct dependencies and direct users.
- **Who uses this?** shows everything that depends on a node, directly or transitively, e.g. all targets affected by `ZLIB::ZLIB`.
- Each dependency shows its condition. The details add the file and line that declare it.
- With configured builds, a menu limits the page to one preset or configuration. Under "All configurations", dependencies that are active nowhere are faded.
- With `--includes`, undeclared dependencies appear as thick dashed red lines and `transitive-only` ones as orange lines. A checkbox hides them.
- With `--includes` or `--uncaptured`, the **Findings** view lists all results with their `#include` chains.
- Switch between the target graph and the file hierarchy. Cycles, unresolved names and warnings are listed in the header.

## Graphviz

`--dot FILE` writes one edge per pair of nodes, labeled with its relations, its condition and the configurations it is active in. Undeclared dependencies are dashed and red, `transitive-only` ones dashed and orange, and edges that are active in no configured build are gray. Files that belong to no target are not included.

## Limitations

Without a configured build, the analysis is an approximation:

- **Conditions:** they are recorded as text, not evaluated. All `if()`/`else()` branches are analyzed, so platform-specific dependencies appear together. Contradictory conditions are not detected, and a conditional `return()` is only reported as a warning.
- **Variables:** only plain `set()`, `unset()`, `list(APPEND|PREPEND)` and `file(GLOB)` are evaluated. Values from `option()`, the environment, `string()`, other `file()` calls or function results stay unknown. If several branches assign a variable with `set()`, only the last value is used.
- **Functions and macros:** their calls are not evaluated. Targets created inside wrapper functions such as `my_add_library()` are only detected with a [configured build](#configured-builds).
- **Generator expressions:** only simple ones are supported, see [JSON format](#json-format). Others are reported as a warning.
- **Ignored input:** linker flags, built-in CMake modules and the contents of fetched external packages are ignored.
- **Repeated includes:** a file is analyzed again only if it is included from another directory or under another condition, at most 200 times.

With `--includes`:

- **No preprocessor:** conditions are not evaluated, so an include counts even if its `#if` is never true.
- **Conditional links:** in static mode, a link counts as declared even if it only holds under a condition.
- **C++20 modules** are not followed.
- **Only includes are compared:** a missing link without a header, for example for a function declared by hand, is not found.

With `--uncaptured`:

- **"In no target" is relative:** it means in none of the targets that were found. Without a configured build, that excludes targets from wrapper functions.
- **Guessed includes:** the include path of an orphan is unknown, so its dependencies are estimates.

With configured builds:

- **Only what ran counts:** "not active" means not active in the builds you passed, not that a dependency is never used.
- **Conditions are still text:** they are taken from the source files. Inside a wrapper function they can refer to its parameters.
- **Generator expressions:** only the simple ones are decided per configuration. `optimized` and `debug` treat only `Debug` as a debug configuration.

## Development

```bash
git clone https://github.com/franzhuettinger/cmake_deps.git && cd cmake_deps
uv venv -p 3.13 && source .venv/bin/activate && uv pip install -e .
```

Without installing anything, `uv run cmake_deps.py SOURCE_DIR` runs the script directly. Its dependencies are declared inline (PEP 723).

Run the tests with `uv run pytest`. Most tests need no CMake installation: they use small CMake files in `tests/fixtures/` (one per syntax area, plus a sample project) and build further ones in temporary directories. The tests that run a real CMake are skipped if it is not installed, and the test with a real MSBuild build only runs on Windows. GitHub Actions runs them on Linux for every supported Python version, and on macOS and Windows for selected ones.

To measure test coverage, run `uv run pytest --cov`. Add `--cov-report=html` for a browsable report in `htmlcov/`. Each CI run shows the coverage table in its summary and attaches the HTML report as the `coverage-html` artifact.

The project has these source files:

- `cmake_deps.py` contains a small CMake tokenizer, the analysis and the CLI. Each supported CMake command has a handler method `_cmd_<command>()` in the `Analyzer` class. To support another command, add another such method.
- `cmake_deps_model.py` contains the graph model shared by all modules: node kinds, relations, evidence and file IDs. Other modules import from it, never from `cmake_deps.py`.
- `cmake_deps_build.py` reads configured build directories (trace and File API), `cmake_deps_presets.py` configures presets.
- `cmake_deps_includes.py` scans `#include` lines, `cmake_deps_tlog.py` reads MSBuild logs and `cmake_deps_findings.py` compares both with the links.
- `cmake_deps_uncaptured.py` finds files that belong to no target.
- `cmake_deps_check.py` compares findings with a baseline for `--check`.
- `cmake_deps_conditions.py` handles `if()` conditions and generator expressions.
- `cmake_deps_sources.py` reads source files from the arguments of target commands.
- `cmake_deps_html.py` contains the HTML/JavaScript template for `--html`.

Tests live in `tests/`. A new command handler should come with a test in `tests/test_analyzer.py`.

## License

MIT, see [LICENSE](LICENSE).
