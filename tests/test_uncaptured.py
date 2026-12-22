"""Files that belong to no target, their category and what they depend on."""
from __future__ import annotations

import json

import pytest
from fake_build import FakeBuild

from cmake_deps import Analyzer
from cmake_deps_build import load_build
from cmake_deps_findings import analyze_includes
from cmake_deps_uncaptured import find_uncaptured
from test_cli import run

PROJECT = {
    "CMakeLists.txt": """
        project(D)
        add_library(core core.cpp)
        target_include_directories(core PUBLIC include)
        if(WIN32)
          target_sources(core PRIVATE win.cpp)
        endif()
    """,
    "core.cpp": '#include "core.h"\n#include "impl.cpp"\n',
    "impl.cpp": "", "include/core.h": "",
    "win.cpp": '#include "win_only.h"\n', "win_only.h": "",
    "old/legacy.cpp": '#include "legacy.h"\n#include <core.h>\n#include <vector>\n#include "gone.h"\n',
    "old/legacy.h": "",
}


def find(root, *build_dirs, exclude=()):
    builds = [load_build(d, root) for d in build_dirs]
    an = Analyzer(root).run(builds)
    report = analyze_includes(an.g, an.root, builds)
    return an, find_uncaptured(report.analysis, exclude, an.mentioned)


def categories(files):
    return {f.file: f.category for f in files}


@pytest.fixture
def linux_build(project):
    root = project(PROJECT)
    b = FakeBuild(root)
    b.call("add_library", "core", "core.cpp", line=2)
    b.call("target_include_directories", "core", "PUBLIC", "include", line=3)
    return root, b.write_trace()


# -- Categories --------------------------------------------------------------- #
def test_categories_in_static_mode(project):
    # Conditions are not decided in static mode, so win.cpp counts as captured.
    files = find(project(PROJECT))[1]
    assert categories(files) == {
        "impl.cpp": "included-only", "include/core.h": "included-only",
        "win_only.h": "included-only", "old/legacy.cpp": "orphan", "old/legacy.h": "orphan"}
    assert {f.confidence for f in files} == {"medium"}


def test_inactive_files(linux_build):
    root, build = linux_build
    files = {f.file: f for f in find(root, build)[1]}
    assert files["win.cpp"].category == "inactive"
    assert (files["win.cpp"].targets, files["win.cpp"].condition) == (("core",), "WIN32")
    # Only reachable from an inactive file.
    assert (files["win_only.h"].category, files["win_only.h"].included_by) == ("inactive", "win.cpp:1")
    assert files["impl.cpp"].category == "included-only"
    assert files["old/legacy.cpp"].category == "orphan"


def test_union_of_all_builds(linux_build):
    root, one = linux_build
    b = FakeBuild(root, "build2", system="Windows")
    b.call("add_library", "core", "core.cpp", line=2)
    b.call("target_sources", "core", "PRIVATE", "win.cpp", line=5)
    found = categories(find(root, one, b.write_trace())[1])
    assert "win.cpp" not in found
    assert found["win_only.h"] == "included-only"


def test_included_by_names_the_line(project):
    files = {f.file: f for f in find(project(PROJECT))[1]}
    assert files["impl.cpp"].included_by == "core.cpp:2"
    assert files["old/legacy.h"].included_by == "old/legacy.cpp:1"  # itself an orphan


# -- What orphans depend on ---------------------------------------------------- #
def test_includes_of_orphans(project):
    f = next(f for f in find(project(PROJECT))[1] if f.file == "old/legacy.cpp")
    assert f.depends_on == ("core",)
    assert [(i.line, i.text, i.headers, i.resolution) for i in f.includes] == [
        (1, "legacy.h", ("old/legacy.h",), "including-file"),
        (2, "core.h", ("include/core.h",), "guessed"),
        (4, "gone.h", (), "not-found")]


def test_orphan_includes_are_matched_by_path_suffix(project):
    root = project({"CMakeLists.txt": "add_library(a a/a.cpp)", "a/a.cpp": "",
                    "a/deep/util/x.h": "", "b/deep/twice.h": "", "c/deep/twice.h": "",
                    "lost.cpp": '#include "util/x.h"\n#include "deep/twice.h"\n#include "til/x.h"\n'})
    f = next(f for f in find(root)[1] if f.file == "lost.cpp")
    assert [(i.headers, i.resolution) for i in f.includes] == [
        (("a/deep/util/x.h",), "guessed"),
        (("b/deep/twice.h", "c/deep/twice.h"), "ambiguous"), ((), "not-found")]


# -- Which files are looked at -------------------------------------------------- #
def test_excluded_directories(project):
    noise = {".git/x.cpp": "", "build/CMakeCache.txt": "", "build/gen.cpp": "", "sub/CMakeFiles/y.cpp": "",
             "third_party/z/z.cpp": "", "docs/readme.txt": "", "gen/a_generated.cpp": "", "keep.cpp": ""}
    root = project({"CMakeLists.txt": "project(D)", **noise})
    assert set(categories(find(root)[1])) == {"third_party/z/z.cpp", "gen/a_generated.cpp", "keep.cpp"}
    assert set(categories(find(root, exclude=["third_party", "*_generated.cpp"])[1])) == {"keep.cpp"}
    assert set(categories(find(root, exclude=["third_party/*", "gen/"])[1])) == {"keep.cpp"}


def test_files_of_custom_targets_are_captured(project):
    root = project({"CMakeLists.txt": "add_custom_target(x SOURCES a.h)", "a.h": ""})
    assert find(root)[1] == []


def test_unknown_sources_lower_the_confidence(project):
    root = project({"CMakeLists.txt": "add_subdirectory(a)", "b.cpp": "", "a/c.cpp": "",
                    "a/CMakeLists.txt": "add_library(a ${GENERATED_LIST})"})
    files = {f.file: f for f in find(root)[1]}
    assert (files["b.cpp"].confidence, files["b.cpp"].targets) == ("medium", ())
    assert (files["a/c.cpp"].confidence, files["a/c.cpp"].targets) == ("low", ("a",))


def test_files_passed_to_unknown_functions_are_uncertain(project):
    files = {"CMakeLists.txt": "project(D)\nset(S b.cpp)\nmy_add_library(x a.cpp ${S})\n",
             "a.cpp": '#include "a.h"\n', "a.h": "", "b.cpp": "", "c.cpp": ""}
    root = project(files)
    found = {f.file: (f.confidence, f.mentioned_in) for f in find(root)[1]}
    assert found == {"a.cpp": ("low", "CMakeLists.txt:3"), "b.cpp": ("low", "CMakeLists.txt:3"),
                     "a.h": ("low", ""),
                     "c.cpp": ("medium", "")}
    assert "a.cpp (low confidence; mentioned in CMakeLists.txt:3)" in run(root, "--uncaptured")
    # A configured build knows what the function did.
    build = FakeBuild(root).write_trace()
    assert {f.confidence for f in find(root, build)[1]} == {"high"}


# -- file(GLOB) ------------------------------------------------------------------ #
def test_glob_is_evaluated(project):
    root = project({"CMakeLists.txt": """
        file(GLOB SRC CONFIGURE_DEPENDS *.cpp ${CMAKE_CURRENT_SOURCE_DIR}/x/*.cc)
        file(GLOB_RECURSE ALL LIST_DIRECTORIES false RELATIVE ${CMAKE_SOURCE_DIR} deep/*.cpp)
        if(WIN32)
          file(GLOB WIN win/*.cpp)
        endif()
        file(READ x.txt CONTENT)
        file(GLOB NONE *.nothing)
        add_library(a ${SRC} ${ALL} ${WIN} ${NONE})
        """, "b.cpp": "", "a.cpp": "", "x/c.cc": "", "x/skip.cpp": "", "deep/d.cpp": "",
        "deep/er/e.cpp": "", "win/w.cpp": ""})
    an, files = find(root)
    assert [(s.path, s.condition) for s in an.g.nodes["a"]["sources"]] == [
        ("a.cpp", ""), ("b.cpp", ""), ("x/c.cc", ""), ("deep/d.cpp", ""), ("deep/er/e.cpp", ""),
        ("win/w.cpp", "WIN32")]
    assert categories(files) == {"x/skip.cpp": "orphan"}


# -- Command line ------------------------------------------------------------------ #
def test_output(linux_build, tmp_path):
    root, build = linux_build
    out = run(root, "--build-dir", build, "--uncaptured", "--json", tmp_path / "x.json")
    assert "Files in no target: 2 orphan, 2 inactive, 2 included-only" in out
    assert "orphan: old/legacy.cpp (high confidence; depends on core)" in out
    assert "inactive: win.cpp (medium confidence; core if WIN32)" in out
    assert "included-only: impl.cpp (medium confidence; included by core.cpp:2)" in out
    assert "include/core.h" not in out  # headers are normally not listed, so only counted
    assert "Include analysis" not in out
    data = json.loads((tmp_path / "x.json").read_text(encoding="utf-8"))
    assert {f["file"] for f in data["graph"]["uncaptured_files"]} == {
        "old/legacy.cpp", "old/legacy.h", "win.cpp", "win_only.h", "impl.cpp", "include/core.h"}
    assert "findings" not in data["graph"]
    assert not any(e["relation"] == "header" for e in data["edges"])
    assert "old/" not in run(root, "--uncaptured", "--exclude", "old")
    assert "--exclude needs --uncaptured" in run(root, "--exclude", "old", exit_code=2)


def test_long_lists_are_shortened(project):
    root = project({"CMakeLists.txt": "project(D)", **{f"f{i:02}.cpp": "" for i in range(25)}})
    out = run(root, "--uncaptured")
    assert out.count("orphan: ") == 20
    assert "and 5 more, see the JSON export" in out
