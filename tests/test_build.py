"""Configured mode: File API replies and trace files merged into the static graph."""
from __future__ import annotations

import json
import os

import pytest
from fake_build import CMAKE_ROOT, FakeBuild, backtrace, compile_group

from cmake_deps import Analyzer, Kind
from cmake_deps_build import Build, BuildError, load_build
from test_cli import run

WRAPPER = {
    "CMakeLists.txt": """
        project(Demo)
        include(cmake/wrap.cmake)
        add_subdirectory(lib)
    """,
    "cmake/wrap.cmake": """
        function(demo_library name)
          add_library(${name} STATIC ${ARGN})
          if(WIN32)
            target_link_libraries(${name} PUBLIC base)
          endif()
        endfunction()
    """,
    "lib/CMakeLists.txt": """
        if(WITH_LIB)
          demo_library(wrapped a.cpp b.cpp)
        endif()
    """,
}


def analyze_with(root, *dirs):
    return Analyzer(root).run([load_build(d, root) for d in dirs])


def traced(an, u, v, **fields):
    found = [e for e in an.g.edges[u, v]["evidence"] if e.origin == "trace"]
    return [tuple(getattr(e, f) for f in ("preset", "config", "condition")) for e in found]


@pytest.fixture
def wrapper_build(project):
    root = project(WRAPPER)
    b = FakeBuild(root)
    b.call("include", "cmake/wrap.cmake", line=2)
    b.call("function", "demo_library", "name", file="cmake/wrap.cmake", line=1, depth=2)
    b.call("add_subdirectory", "lib", line=3)
    b.call("if", "WITH_LIB", file="lib/CMakeLists.txt", line=1, depth=2)
    b.call("demo_library", "wrapped", "a.cpp", "b.cpp", file="lib/CMakeLists.txt", line=2, depth=2)
    b.call("ADD_LIBRARY", "wrapped", "STATIC", "a.cpp;b.cpp", file="cmake/wrap.cmake", line=2,
           depth=3, frame=2)
    b.call("target_link_libraries", "wrapped", "PUBLIC", "base", file="cmake/wrap.cmake", line=4,
           depth=3, frame=2)
    return root, b


# -- Trace ------------------------------------------------------------------- #
def test_wrapper_function_targets_appear(wrapper_build):
    root, b = wrapper_build
    assert "wrapped" not in Analyzer(root).run().g
    an = analyze_with(root, b.write_trace())
    node = an.g.nodes["wrapped"]
    assert (node["kind"], node["type"], node["defined_in"]) == \
        (Kind.TARGET, "library:static", "lib/CMakeLists.txt")
    # Relative paths belong to the calling directory, not to the wrapper's file.
    assert [s.path for s in node["sources"]] == ["lib/a.cpp", "lib/b.cpp"]
    e, = an.g.edges["wrapped", "base"]["evidence"]
    assert (e.relation, e.visibility, e.origin, e.preset) == ("link", "PUBLIC", "trace", "build")
    assert (e.file, e.line, e.via) == ("lib/CMakeLists.txt", 2, "cmake/wrap.cmake:4")
    assert e.condition == "WITH_LIB AND WIN32"  # of the call and inside the function


def test_direct_commands_confirm_static_edges(project):
    root = project({"CMakeLists.txt": "project(D)\nif(X)\n target_link_libraries(a b)\nendif()\n"})
    b = FakeBuild(root)
    b.call("target_link_libraries", "a", "b", line=3)
    an = analyze_with(root, b.write_trace())
    assert [(e.origin, e.line, e.condition, e.via) for e in an.g.edges["a", "b"]["evidence"]] == [
        ("static", 3, "X", ""), ("trace", 3, "X", "")]
    assert an.g.edges["a", "b"]["active_in"] == ["build"]


def test_foreign_commands_are_ignored(project):
    root = project({"CMakeLists.txt": "project(D)\n"})
    b = FakeBuild(root)
    scratch = b.dir / "CMakeFiles" / "CMakeScratch" / "TryCompile-x" / "CMakeLists.txt"
    b.call("try_compile", "OK", line=2)
    b.call("add_executable", "cmTC_1", "x.c", file=scratch, depth=2)
    b.call("find_package", "Foo", line=3)
    b.call("add_library", "Foo::Foo", "INTERFACE", "IMPORTED", file="FooConfig.cmake", depth=2)
    b.call("include", "CTest", line=4)
    b.call("add_custom_target", "Nightly", file=f"{CMAKE_ROOT}/Modules/CTest.cmake", depth=2)
    b.call("ExternalProject_Add", "ext", line=5)
    b.call("add_custom_target", "ext", file=f"{CMAKE_ROOT}/Modules/ExternalProject.cmake", depth=2)
    b.call("FetchContent_MakeAvailable", "fmt", line=6)
    b.call("add_subdirectory", "x", file=f"{CMAKE_ROOT}/Modules/FetchContent.cmake", depth=2)
    b.call("add_library", "fmt", "f.cc", file=b.dir / "_deps" / "fmt-src" / "CMakeLists.txt", depth=3)
    an = analyze_with(root, b.write_trace())
    assert set(an.g) == {"CMakeLists.txt", "Foo", "ext"}
    assert an.g.nodes["ext"]["kind"] is Kind.PACKAGE


def test_functions_of_packages_create_project_targets(project):
    root = project({"CMakeLists.txt": "project(D)\n"})
    b = FakeBuild(root)
    b.call("qtx_add_executable", "app", "main.cpp", line=2)
    b.call("add_executable", "app", "main.cpp", file="/opt/qtx/Macros.cmake", line=9, depth=2)
    an = analyze_with(root, b.write_trace())
    assert an.g.nodes["app"]["type"] == "executable"
    e, = an.g.edges["CMakeLists.txt", "app"]["evidence"]
    assert (e.line, e.via) == (2, "/opt/qtx/Macros.cmake:9")


def test_dynamic_inclusion_is_found(project):
    root = project({"CMakeLists.txt": "project(D)\nforeach(d x)\nadd_subdirectory(${d})\nendforeach()\n",
                    "x/CMakeLists.txt": "add_library(x x.cpp)\n"})
    b = FakeBuild(root)
    b.call("add_subdirectory", "x", line=3)
    b.call("add_library", "x", "x.cpp", file="x/CMakeLists.txt", depth=2)
    an = analyze_with(root, b.write_trace())
    assert an.g.edges["CMakeLists.txt", "x/CMakeLists.txt"]["relation"] == "add_subdirectory"
    assert an.g.has_edge("x/CMakeLists.txt", "x")


# -- Generator expressions per configuration --------------------------------- #
@pytest.mark.parametrize("item, expected", [
    ("$<$<CONFIG:Debug>:x>", [("build", "Debug", "")]),
    ("$<$<CONFIG:debug,Release>:x>", [("build", "", "")]),
    ("$<$<PLATFORM_ID:Linux>:x>", [("build", "", "")]),
    ("$<BUILD_INTERFACE:x>", [("build", "", "")]),
    ("$<LINK_ONLY:x>", [("build", "", "LINK_ONLY")]),
    ("$<$<PLATFORM_ID:Windows>:x>", None),
    ("$<$<CONFIG:Other>:x>", None),
    ("$<INSTALL_INTERFACE:x>", None),
])
def test_generator_expressions_are_decided_per_config(project, item, expected):
    root = project({"CMakeLists.txt": "project(D)\n"})
    b = FakeBuild(root)
    b.call("target_link_libraries", "a", "PRIVATE", item, line=2)
    an = analyze_with(root, b.write_trace())
    assert an.g.has_edge("a", "x") == (expected is not None)
    if expected:
        assert traced(an, "a", "x") == expected


def test_optimized_keyword_and_single_config_build():
    b = Build("b", None, configs=["Debug", "Release", "Fast"])
    assert b.evaluate(("NOT CONFIG:Debug",)) == ((), ["Release", "Fast"])
    assert Build("b", None, configs=[""]).evaluate(("NOT CONFIG:Debug",)) == ((), [""])
    assert Build("b", None, configs=[""]).evaluate(("CONFIG:Debug",)) is None
    # An unknown platform stays a condition.
    assert b.evaluate(("PLATFORM_ID:Linux",)) == (("PLATFORM_ID:Linux",), [""])


# -- Several configurations -------------------------------------------------- #
@pytest.fixture
def two_builds(project):
    root = project({"CMakeLists.txt": """
        project(D)
        add_library(a a.cpp)
        target_link_libraries(a PUBLIC both)
        if(WITH_X)
          target_link_libraries(a PUBLIC one)
        endif()
        if(NEVER)
          target_link_libraries(a PUBLIC none)
        endif()
        target_link_libraries(a PUBLIC $<$<CONFIG:Debug>:dbg>)
    """})
    dirs = []
    for name in ("one", "two"):
        b = FakeBuild(root, f"out/{name}")
        b.call("add_library", "a", "a.cpp", line=2)
        b.call("target_link_libraries", "a", "PUBLIC", "both", line=3)
        if name == "one":
            b.call("target_link_libraries", "a", "PUBLIC", "one", line=5)
        b.call("target_link_libraries", "a", "PUBLIC", "$<$<CONFIG:Debug>:dbg>", line=10)
        dirs.append(b.write_trace())
    return root, dirs


def test_edges_name_the_configurations_they_hold_in(two_builds):
    root, dirs = two_builds
    an = analyze_with(root, *dirs)
    assert {v: d["active_in"] for _, v, d in an.g.out_edges("a", data=True)} == {
        "both": ["out/one", "out/two"], "one": ["out/one"], "none": [],
        "dbg": ["out/one/Debug", "out/two/Debug"]}


def test_static_mode_has_no_activity(two_builds):
    root, _ = two_builds
    assert not any("active_in" in d for *_, d in Analyzer(root).run().g.edges(data=True))


def test_terminal_and_json_show_activity(two_builds, tmp_path):
    root, dirs = two_builds
    out = run(root, "--build-dir", dirs[0], "--build-dir", dirs[1], "--json", tmp_path / "x.json",
              "--dot", tmp_path / "x.dot", "--html", tmp_path / "x.html")
    assert [x.split("── ")[1].strip() for x in out.splitlines() if " both " in x] == ["both (public)"]
    assert "one (public; if WITH_X; only in out/one)" in out
    assert "none (public; if NEVER; not active in any examined configuration)" in out
    assert "dbg (public; if CONFIG:Debug; only in out/one/Debug, out/two/Debug)" in out
    assert "Examined configurations: out/one (Debug, Release), out/two (Debug, Release)" in out
    data = json.loads((tmp_path / "x.json").read_text(encoding="utf-8"))
    assert data["graph"]["configurations"][0] == {
        "name": "out/one", "build_dir": "out/one", "configs": ["Debug", "Release"],
        "system": "Linux", "trace": True, "file_api": False}
    edge, = [e for e in data["edges"] if e["target"] == "none"]
    assert edge["active_in"] == []


# -- File API ---------------------------------------------------------------- #
def test_sources_includes_and_defines_per_config(project):
    root = project({"CMakeLists.txt": "project(D)\nadd_library(a a.cpp)\n", "a.cpp": ""})
    b = FakeBuild(root)
    b.call("add_library", "a", "a.cpp", line=2)
    b.write_trace()
    graph, node = backtrace("CMakeLists.txt", 2)
    inc, sdk = (root / "inc").as_posix(), (root.parent / "sdk").as_posix()

    def target(extra, includes, defines):
        return {"backtraceGraph": graph, "backtrace": node,
                "sources": [{"path": "a.cpp", "backtrace": node}, *extra,
                            {"path": "CMakeLists.txt"}, {"path": "build/x.rule", "isGenerated": True}],
                "compileGroups": [compile_group(includes, defines), compile_group(includes)]}
    b.write_reply({
        "a": {"Debug": target([{"path": (root / "dbg.cpp").as_posix()}], [inc, sdk], ["X=1", "D"]),
              "Release": target([], [inc], ["X=1"])},
        "ALL_BUILD": {"Debug": {"type": "UTILITY", "isGeneratorProvided": True}},
        "helper_autogen": {"Debug": {"type": "UTILITY"}}})
    an = analyze_with(root, b.dir)
    node = an.g.nodes["a"]

    def api(key, name="path"):
        return [(getattr(e, name), e.config) for e in node[key] if e.origin == "fileapi"]
    assert api("sources") == [("a.cpp", ""), ("dbg.cpp", "Debug")]
    # Search order matters, so differing lists stay separate per configuration.
    assert api("include_dirs") == [("inc", "Debug"), (sdk, "Debug"), ("inc", "Release")]
    assert api("defines", "define") == [("X=1", ""), ("D", "Debug")]
    first = [e for e in node["sources"] if e.origin == "fileapi"][0]
    assert (first.file, first.line, first.preset) == ("CMakeLists.txt", 2, "build")
    assert "ALL_BUILD" not in an.g and "helper_autogen" not in an.g


def test_file_api_without_trace(project):
    root = project({"CMakeLists.txt": "project(D)\nadd_library(a a.cpp)\ntarget_link_libraries(a b)\n"})
    b = FakeBuild(root)
    graph, node = backtrace("CMakeLists.txt", 7)
    b.write_reply({"hidden": {"Debug": {"type": "EXECUTABLE", "backtraceGraph": graph,
                                        "backtrace": node, "sources": [{"path": "h.cpp"}]}},
                   "fmt": {"Debug": {"paths": {"source": "build/_deps/fmt-src", "build": "x"}}}})
    an = analyze_with(root, b.dir)
    assert an.g.nodes["hidden"]["type"] == "executable"
    e, = an.g.edges["CMakeLists.txt", "hidden"]["evidence"]
    assert (e.origin, e.line, e.config) == ("fileapi", 7, "Debug")
    assert "fmt" not in an.g
    # Links cannot be judged without a trace, so nothing is marked inactive.
    assert "active_in" not in an.g.edges["a", "b"]
    assert any("no trace file" in w for w in an.warnings)


# -- Packages ---------------------------------------------------------------- #
def test_conan_packages(project):
    root = project({"CMakeLists.txt": "project(D)\nfind_package(acme CONFIG)\nfind_package(plain)\n"})
    b = FakeBuild(root)
    gen = b.dir / "generators"
    folder = "/cache/acme/p"
    b.call("find_package", "acme", "CONFIG", line=2)
    b.call("set", "PACKAGE_VERSION", "1.2.0", file=gen / "acme-config-version.cmake", depth=2)
    b.call("include", "x", file=gen / "acme-config.cmake", depth=2)
    b.call("set", "acme_PACKAGE_FOLDER_RELEASE", folder, file=gen / "acme-release-data.cmake", depth=3)
    b.call("set", "acme_INCLUDE_DIRS_RELEASE", f"{folder}/include",
           file=gen / "acme-release-data.cmake", depth=3)
    b.call("find_package", "inner", file=gen / "acme-config.cmake", depth=2)
    b.call("set", "inner_PACKAGE_FOLDER_RELEASE", "/cache/inner/p",
           file=gen / "inner-release-data.cmake", depth=3)
    b.call("find_package", "plain", line=3)
    b.call("set", "PACKAGE_VERSION", "3.1", file="/usr/lib/plainConfigVersion.cmake", depth=2)
    b.write_trace()
    an = analyze_with(root, b.dir)
    acme, plain = an.g.nodes["acme"], an.g.nodes["plain"]
    assert (acme["kind"], acme["via"], acme["version"]) == (Kind.PACKAGE, "conan", "1.2.0")
    assert [(e.path, e.config) for e in acme["include_dirs"]] == [(f"{folder}/include", "Release")]
    assert (plain["via"], plain["version"]) == ("find_package", "3.1")
    assert "inner" not in an.g  # package internals are out of scope ...
    assert an.builds[0].packages["inner"].conan  # ... but known for the include analysis


# -- Errors and warnings ----------------------------------------------------- #
def test_build_dir_errors(project, tmp_path):
    root = project({"CMakeLists.txt": "project(D)\n"})
    with pytest.raises(BuildError, match="not a CMake build directory"):
        load_build(tmp_path, root)
    b = FakeBuild(root)
    with pytest.raises(BuildError, match="neither a File API reply nor cmake-deps-trace.json"):
        load_build(b.dir, root)
    other = tmp_path / "other"
    other.mkdir()
    with pytest.raises(BuildError, match="belongs to"):
        load_build(b.write_trace(), other)
    out = run(root, "--build-dir", tmp_path, exit_code=1)
    assert "not a CMake build directory" in out


def test_unsupported_trace_version(project):
    root = project({"CMakeLists.txt": "project(D)\n"})
    b = FakeBuild(root)
    b.lines[0] = {"version": {"major": 9, "minor": 0}}
    with pytest.raises(BuildError, match="trace format"):
        load_build(b.write_trace(), root)


def test_truncated_trace_is_reported(project):
    root = project({"CMakeLists.txt": "project(D)\n"})
    b = FakeBuild(root)
    b.call("add_library", "a", "a.cpp", line=2)
    path = b.write_trace() / "cmake-deps-trace.json"
    path.write_text(path.read_text(encoding="utf-8") + '{"args":["b"', encoding="utf-8")
    an = analyze_with(root, b.dir)
    assert "a" in an.g
    assert any("incomplete" in w for w in an.warnings)


def test_outdated_trace_is_reported(project):
    root = project({"CMakeLists.txt": "project(D)\n"})
    b = FakeBuild(root)
    trace = b.write_trace() / "cmake-deps-trace.json"
    os.utime(trace, (1, 1))
    an = analyze_with(root, b.dir)
    assert any("CMakeLists.txt changed after" in w for w in an.warnings)


def test_symlinked_source_path_is_mapped(project, tmp_path):
    root = project({"CMakeLists.txt": "project(D)\n"})
    link = tmp_path / "link"
    try:
        link.symlink_to(root, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks not available")
    b = FakeBuild(link)
    b.call("add_library", "a", "a.cpp", line=2)
    an = analyze_with(root, b.write_trace())
    assert an.g.nodes["a"]["defined_in"] == "CMakeLists.txt"
    assert [s.path for s in an.g.nodes["a"]["sources"]] == ["a.cpp"]
