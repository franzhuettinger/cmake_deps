"""Analyzer: how CMake commands end up as nodes and edges in the graph."""
from __future__ import annotations

import os

import pytest

from cmake_deps import Analyzer, Kind


def kind(an, name):
    return an.g.nodes[name]["kind"]


def edge(an, u, v):
    return an.g.edges[u, v]


# -- Targets ---------------------------------------------------------------- #
@pytest.mark.parametrize("command, expected_type", [
    ("add_library(t STATIC a.cpp)", "library:static"),
    ("add_library(t SHARED a.cpp)", "library:shared"),
    ("add_library(t INTERFACE)", "library:interface"),
    ("add_library(t SHARED IMPORTED)", "library:shared,imported"),
    ("add_library(t a.cpp)", "library"),
    ("add_executable(t main.cpp)", "executable"),
    ("add_custom_target(t COMMAND echo)", "custom"),
])
def test_target_types(analyze, command, expected_type):
    an = analyze({"CMakeLists.txt": command})
    assert kind(an, "t") is Kind.TARGET
    assert an.g.nodes["t"]["type"] == expected_type
    assert an.g.nodes["t"]["defined_in"] == "CMakeLists.txt"
    assert edge(an, "CMakeLists.txt", "t")["relation"] == "defines"


def test_alias_target(analyze):
    an = analyze({"CMakeLists.txt": """
        add_library(core STATIC a.cpp)
        add_library(My::core ALIAS core)
    """})
    assert an.g.nodes["My::core"]["type"] == "library:alias"
    assert edge(an, "My::core", "core")["relation"] == "alias"
    assert kind(an, "core") is Kind.TARGET  # not downgraded by the alias


def test_link_visibility(analyze):
    an = analyze({"CMakeLists.txt": """
        add_library(a STATIC a.cpp)
        target_link_libraries(a b PUBLIC c PRIVATE d INTERFACE e
                              LINK_PRIVATE f LINK_PUBLIC g)
    """})
    vis = {v: edge(an, "a", v)["visibility"] for v in an.g.successors("a")}
    assert vis == {"b": "PUBLIC", "c": "PUBLIC", "d": "PRIVATE", "e": "INTERFACE",
                   "f": "PRIVATE", "g": "PUBLIC"}
    assert all(edge(an, "a", v)["relation"] == "link" for v in vis)


def test_link_ignores_flags_genex_config_keywords_and_unresolved_vars(analyze):
    an = analyze({"CMakeLists.txt": """
        add_library(a STATIC a.cpp)
        target_link_libraries(a PRIVATE -pthread $<$<CONFIG:Debug>:dbg>
                              debug dlib optimized olib ${UNSET_VAR})
    """})
    assert set(an.g.successors("a")) == {"dlib", "olib"}


def test_link_resolves_list_variables(analyze):
    an = analyze({"CMakeLists.txt": """
        set(LIBS x y)
        list(APPEND LIBS z)
        add_library(a STATIC a.cpp)
        target_link_libraries(a PRIVATE ${LIBS})
    """})
    assert set(an.g.successors("a")) == {"x", "y", "z"}


def test_link_on_unresolved_target_variable_is_skipped(analyze):
    an = analyze({"CMakeLists.txt": "target_link_libraries(${UNKNOWN} PRIVATE x)"})
    assert "x" not in an.g


def test_undefined_link_targets_are_unknown(analyze):
    an = analyze({"CMakeLists.txt": """
        add_executable(app main.cpp)
        target_link_libraries(app PRIVATE m)
    """})
    assert kind(an, "m") is Kind.UNKNOWN


def test_target_defined_after_use_becomes_target(analyze):
    an = analyze({"CMakeLists.txt": """
        add_executable(app main.cpp)
        target_link_libraries(app PRIVATE late)
        add_library(late STATIC late.cpp)
    """})
    assert kind(an, "late") is Kind.TARGET


def test_add_dependencies(analyze):
    an = analyze({"CMakeLists.txt": """
        add_executable(app main.cpp)
        add_dependencies(app gen1 gen2 ${UNSET})
    """})
    assert {v: edge(an, "app", v)["relation"] for v in an.g.successors("app")} == {
        "gen1": "build-order", "gen2": "build-order"}


def test_add_dependencies_on_undefined_target_has_kind(analyze):
    # Regression: nodes created only via add_dependencies() lacked a 'kind'
    # attribute and crashed declared_packages() with KeyError: 'kind'.
    an = analyze({"CMakeLists.txt": "add_dependencies(never_defined other)"})
    assert all("kind" in d for _, d in an.g.nodes(data=True))
    assert kind(an, "never_defined") is Kind.UNKNOWN


# -- External packages ------------------------------------------------------ #
def test_find_package_with_version_and_components(analyze):
    an = analyze({"CMakeLists.txt": """
        find_package(Qt6 6.5 REQUIRED COMPONENTS Core Widgets OPTIONAL_COMPONENTS Svg CONFIG)
    """})
    qt = an.g.nodes["Qt6"]
    assert (qt["kind"], qt["via"], qt["version"]) == (Kind.PACKAGE, "find_package", "6.5")
    assert edge(an, "CMakeLists.txt", "Qt6")["relation"] == "find_package"
    comps = {v for v in an.g.successors("Qt6")}
    assert comps == {"Qt6::Core", "Qt6::Widgets", "Qt6::Svg"}
    assert all(edge(an, "Qt6", c)["relation"] == "component" for c in comps)


def test_find_package_single_component_form(analyze):
    an = analyze({"CMakeLists.txt": "find_package(Boost REQUIRED filesystem)"})
    assert set(an.g.successors("Boost")) == {"Boost::filesystem"}


def test_pkg_check_modules_with_versions_and_imported_target(analyze):
    an = analyze({"CMakeLists.txt": """
        pkg_check_modules(GLIB REQUIRED IMPORTED_TARGET glib-2.0>=2.10 gio-2.0)
    """})
    glib = an.g.nodes["glib-2.0"]
    assert (glib["kind"], glib["via"], glib["version"]) == (Kind.PACKAGE, "pkg-config", ">=2.10")
    assert an.g.nodes["gio-2.0"]["version"] == ""
    assert an.g.nodes["PkgConfig::GLIB"]["via"] == "imported-target"
    assert set(an.g.successors("PkgConfig::GLIB")) == {"glib-2.0", "gio-2.0"}


def test_pkg_search_module_without_imported_target(analyze):
    an = analyze({"CMakeLists.txt": "pkg_search_module(SSL openssl)"})
    assert an.g.nodes["openssl"]["via"] == "pkg-config"
    assert "PkgConfig::SSL" not in an.g


def test_fetchcontent_and_externalproject(analyze):
    an = analyze({"CMakeLists.txt": """
        FetchContent_Declare(fmt GIT_REPOSITORY https://github.com/fmtlib/fmt GIT_TAG 10.2.1)
        ExternalProject_Add(legacy URL https://example.com/legacy.tgz)
    """})
    assert (an.g.nodes["fmt"]["via"], an.g.nodes["fmt"]["version"]) == ("FetchContent", "10.2.1")
    assert (an.g.nodes["legacy"]["via"], an.g.nodes["legacy"]["version"]) == ("ExternalProject", "")


@pytest.mark.parametrize("command, name, version", [
    ('CPMAddPackage("gh:fmtlib/fmt@10.0.0")', "fmt", "10.0.0"),
    ("CPMAddPackage(NAME json GITHUB_REPOSITORY nlohmann/json VERSION 3.11.2)", "json", "3.11.2"),
    ("CPMAddPackage(GITHUB_REPOSITORY catchorg/Catch2 GIT_TAG v3.4.0)", "Catch2", "v3.4.0"),
    ("CPMFindPackage(NAME spdlog GIT_REPOSITORY https://github.com/gabime/spdlog.git)",
     "spdlog", ""),
])
def test_cpm(analyze, command, name, version):
    an = analyze({"CMakeLists.txt": command})
    d = an.g.nodes[name]
    assert (d["kind"], d["via"], d["version"]) == (Kind.PACKAGE, "CPM", version)


def test_cpm_without_name_warns(analyze):
    an = analyze({"CMakeLists.txt": "CPMAddPackage(OPTIONS FOO)"})
    assert any("could not determine package name" in w for w in an.warnings)


def test_namespaced_names_become_package_components(analyze):
    an = analyze({"CMakeLists.txt": """
        find_package(ZLIB)
        add_executable(app main.cpp)
        target_link_libraries(app PRIVATE ZLIB::ZLIB Other::thing)
    """})
    assert kind(an, "ZLIB::ZLIB") is Kind.PACKAGE
    assert edge(an, "ZLIB", "ZLIB::ZLIB")["relation"] == "component"
    assert kind(an, "Other::thing") is Kind.PACKAGE  # no declaring package known
    assert list(an.g.predecessors("Other::thing")) == ["app"]


# -- Variables and scopes --------------------------------------------------- #
def test_project_sets_name_and_source_dir(analyze):
    an = analyze({"CMakeLists.txt": """
        project(Demo)
        add_library(${PROJECT_NAME}_core STATIC a.cpp)
    """})
    assert an.g.nodes["CMakeLists.txt"]["project"] == "Demo"
    assert "Demo_core" in an.g


def test_unset_and_cache(analyze):
    an = analyze({"CMakeLists.txt": """
        set(A first)
        set(A ignored CACHE STRING "")
        add_library(${A} STATIC a.cpp)
        set(B forced CACHE STRING "" FORCE)
        add_library(${B} STATIC a.cpp)
        unset(A)
        add_library(${A}_after STATIC a.cpp)
    """})
    assert {"first", "forced"} <= set(an.g)
    assert "first_after" not in an.g  # unset() removed the variable


def test_add_subdirectory_creates_child_scope(analyze):
    an = analyze({
        "CMakeLists.txt": """
            set(NAME top)
            add_subdirectory(sub)
            add_library(after_${NAME} STATIC a.cpp)
            add_library(from_parent_${UP} STATIC a.cpp)
        """,
        "sub/CMakeLists.txt": """
            add_library(sub_${NAME} STATIC a.cpp)
            set(NAME changed)
            set(UP raised PARENT_SCOPE)
        """,
    })
    assert {"sub_top", "after_top", "from_parent_raised"} <= set(an.g)
    assert edge(an, "CMakeLists.txt", "sub/CMakeLists.txt")["relation"] == "add_subdirectory"
    assert an.g.nodes["sub_top"]["defined_in"] == "sub/CMakeLists.txt"


def test_include_shares_scope_and_resolves_relative_to_source_dir(analyze):
    an = analyze({
        "CMakeLists.txt": "add_subdirectory(lib)",
        "lib/CMakeLists.txt": """
            include(cmake/deps.cmake)
            add_library(lib_${FROM_INCLUDE} STATIC a.cpp)
        """,
        "lib/cmake/deps.cmake": """
            set(FROM_INCLUDE yes)
            include(more.cmake)
            add_library(list_dir_${CMAKE_CURRENT_LIST_DIR} STATIC a.cpp)
        """,
        # Relative to CMAKE_CURRENT_SOURCE_DIR (lib/), not to the including file.
        "lib/more.cmake": "find_package(Threads)",
    })
    assert "lib_yes" in an.g
    assert edge(an, "lib/CMakeLists.txt", "lib/cmake/deps.cmake")["relation"] == "include"
    assert edge(an, "lib/cmake/deps.cmake", "lib/more.cmake")["relation"] == "include"
    assert "Threads" in an.g
    list_dir = next(n for n in an.g if n.startswith("list_dir_"))
    assert list_dir.endswith("lib/cmake")


def test_include_module_via_cmake_module_path_and_cli_module_path(analyze, tmp_path):
    extra = tmp_path / "extra"
    extra.mkdir()
    (extra / "FromCli.cmake").write_text("find_package(CliPkg)")
    an = analyze({
        "CMakeLists.txt": """
            list(APPEND CMAKE_MODULE_PATH ${CMAKE_CURRENT_SOURCE_DIR}/cmake)
            include(FromModulePath)
            include(FromCli)
            include(GNUInstallDirs)
        """,
        "cmake/FromModulePath.cmake": "find_package(ModPkg)",
    }, module_paths=[extra])
    assert {"ModPkg", "CliPkg"} <= set(an.g)
    assert an.warnings == []  # built-in modules such as GNUInstallDirs are silent


def test_repeated_include_is_processed_once(analyze):
    an = analyze({
        "CMakeLists.txt": """
            include(common.cmake)
            add_subdirectory(sub)
        """,
        "sub/CMakeLists.txt": "include(../common.cmake)",
        "common.cmake": "add_custom_target(once)",
    })
    assert set(an.g.predecessors("common.cmake")) == {"CMakeLists.txt", "sub/CMakeLists.txt"}
    assert list(an.g.predecessors("once")) == ["common.cmake"]


def test_missing_files_produce_warnings(analyze):
    an = analyze({"CMakeLists.txt": """
        add_subdirectory(nope)
        include(missing.cmake)
        include(optional.cmake OPTIONAL)
    """})
    assert an.warnings == ["CMakeLists.txt:1: add_subdirectory(nope) not found",
                           "CMakeLists.txt:2: include(missing.cmake) not found"]


def test_every_node_has_a_kind(sample_dir):
    an = Analyzer(sample_dir).run()
    assert all(isinstance(d.get("kind"), Kind) for _, d in an.g.nodes(data=True))


def test_list_prepend(analyze):
    an = analyze({"CMakeLists.txt": """
        set(LIBS b)
        list(PREPEND LIBS a)
        list(REMOVE_ITEM LIBS b)
        add_library(${LIBS} STATIC x.cpp)
    """})
    assert "a;b" in an.g  # only APPEND/PREPEND are evaluated


def test_find_package_names_after_ending_keyword_are_not_components(analyze):
    an = analyze({"CMakeLists.txt": "find_package(Foo CONFIG Bar)"})
    assert list(an.g.successors("Foo")) == []


def test_parse_error_becomes_warning_and_analysis_continues(analyze):
    an = analyze({
        "CMakeLists.txt": """
            add_subdirectory(broken)
            add_library(ok STATIC a.cpp)
        """,
        "broken/CMakeLists.txt": "add_library(x STATIC a.cpp",  # missing ')'
    })
    assert "ok" in an.g
    assert an.warnings == ["broken/CMakeLists.txt: parse error: line 1: missing ')'"]


@pytest.mark.parametrize("command", [
    "set()", "unset()", "list(APPEND)", "project()", "add_subdirectory()", "include()",
    "add_library()", "add_executable()", "target_link_libraries(a)", "add_dependencies(a)",
    "find_package()", "pkg_check_modules()", "FetchContent_Declare()",
    "ExternalProject_Add()", "CPMAddPackage()",
])
def test_commands_without_arguments_are_ignored(analyze, command):
    an = analyze({"CMakeLists.txt": command})
    assert list(an.g.nodes) == ["CMakeLists.txt"]
    assert an.warnings == []


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0,
                    reason="needs file permissions that root ignores")
def test_unreadable_file_becomes_warning(project):
    root = project({"CMakeLists.txt": "add_subdirectory(locked)\nadd_library(ok STATIC a.cpp)",
                    "locked/CMakeLists.txt": "add_library(hidden STATIC a.cpp)"})
    locked = root / "locked" / "CMakeLists.txt"
    locked.chmod(0)
    try:
        an = Analyzer(root).run()
    finally:
        locked.chmod(0o644)
    assert "ok" in an.g and "hidden" not in an.g
    assert an.warnings == ["locked/CMakeLists.txt: cannot read: Permission denied"]
