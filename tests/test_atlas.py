"""End-to-end analysis of tests/fixtures/atlas, a realistic sample project.

The project combines all supported features in a typical layout, so these
tests guard the overall result while the parser or analyzer change.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from cmake_deps import (Analyzer, Kind, declared_packages, find_cycles, root_targets,
                        transitive_deps)

ATLAS = Path(__file__).parent / "fixtures" / "atlas"


@pytest.fixture(scope="module")
def an():
    return Analyzer(ATLAS).run()


@pytest.fixture(scope="module")
def g(an):
    return an.g


def nodes_of(g, kind):
    return {n for n, k in g.nodes(data="kind") if k is kind}


def test_no_warnings(an):
    assert an.warnings == []


def test_project_name(g):
    assert g.nodes["CMakeLists.txt"]["project"] == "Atlas"


def test_targets_and_types(g):
    types = {n: g.nodes[n]["type"] for n in nodes_of(g, Kind.TARGET)}
    assert types == {
        "atlas_core": "library:static",
        "atlas::core": "library:alias",
        "atlas_net": "library:shared",
        "atlas::net": "library:alias",
        "atlas_ui": "library:static",
        "atlas_viewer": "executable",
        "atlas-cli": "executable",
        "generate_docs": "custom",
        "atlas_tests": "executable",
    }
    # Created inside a wrapper function, which is not evaluated.
    assert "atlas_png_plugin" not in g


def test_file_hierarchy(g):
    rel = {(u, v): r for u, v, r in g.edges(data="relation")
           if g.nodes[u]["kind"] is Kind.FILE and g.nodes[v]["kind"] is Kind.FILE}
    assert rel == {
        ("CMakeLists.txt", "cmake/ProjectOptions.cmake"): "include",
        ("CMakeLists.txt", "cmake/Dependencies.cmake"): "include",
        ("CMakeLists.txt", "libs/CMakeLists.txt"): "add_subdirectory",
        ("CMakeLists.txt", "apps/CMakeLists.txt"): "add_subdirectory",
        ("CMakeLists.txt", "tests/CMakeLists.txt"): "add_subdirectory",
        ("libs/CMakeLists.txt", "libs/core/CMakeLists.txt"): "add_subdirectory",
        ("libs/CMakeLists.txt", "libs/net/CMakeLists.txt"): "add_subdirectory",
        ("libs/CMakeLists.txt", "libs/ui/CMakeLists.txt"): "add_subdirectory",
        ("apps/CMakeLists.txt", "apps/viewer/CMakeLists.txt"): "add_subdirectory",
        ("apps/CMakeLists.txt", "apps/cli/CMakeLists.txt"): "add_subdirectory",
    }


def test_links_with_visibility(g):
    links = {(u, v): d.get("visibility") for u, v, d in g.edges(data=True)
             if d["relation"] == "link"}
    assert links == {
        ("atlas_core", "fmt::fmt"): "PUBLIC",
        ("atlas_core", "ZLIB::ZLIB"): "PRIVATE",
        ("atlas_core", "Threads::Threads"): "PRIVATE",
        ("atlas_net", "atlas::core"): "PUBLIC",
        ("atlas_net", "PkgConfig::CURL"): "PRIVATE",
        ("atlas_net", "nlohmann_json::nlohmann_json"): "PRIVATE",
        ("atlas_net", "crypt32"): "PRIVATE",
        ("atlas_net", "ws2_32"): "PRIVATE",
        ("atlas_ui", "atlas::core"): "PUBLIC",
        ("atlas_ui", "Qt6::Widgets"): "PUBLIC",  # from ${UI_QT_LIBS}
        ("atlas_ui", "Qt6::Gui"): "PUBLIC",
        ("atlas_ui", "Qt6::Svg"): "INTERFACE",
        ("atlas_viewer", "atlas_ui"): "PRIVATE",
        ("atlas_viewer", "atlas::net"): "PRIVATE",
        ("atlas_viewer", "spdlog::spdlog"): "PRIVATE",
        ("atlas-cli", "atlas::net"): "PRIVATE",
        ("atlas-cli", "spdlog::spdlog"): "PRIVATE",
        ("atlas_tests", "atlas::core"): "PRIVATE",
        ("atlas_tests", "atlas::net"): "PRIVATE",
    }


def test_conditions(g):
    found = {(u, v): e.condition for u, v, d in g.edges(data=True) for e in d["evidence"]
             if e.condition}
    assert found == {
        ("atlas_net", "crypt32"): "WIN32",
        ("atlas_net", "ws2_32"): "PLATFORM_ID:Windows",
        ("CMakeLists.txt", "tests/CMakeLists.txt"): "ATLAS_BUILD_TESTS",
        ("tests/CMakeLists.txt", "atlas_tests"): "ATLAS_BUILD_TESTS",
        ("atlas_tests", "atlas::core"): "ATLAS_BUILD_TESTS",
        ("atlas_tests", "atlas::net"): "ATLAS_BUILD_TESTS",
    }


def test_sources(g):
    assert [s.path for s in g.nodes["atlas_core"]["sources"]] == [
        "libs/core/src/geometry.cpp", "libs/core/src/tile.cpp"]


def test_aliases_and_build_order(g):
    assert g.edges["atlas::core", "atlas_core"]["relation"] == "alias"
    assert g.edges["atlas::net", "atlas_net"]["relation"] == "alias"
    assert g.edges["atlas-cli", "generate_docs"]["relation"] == "build-order"


def test_declared_packages_with_versions(g):
    found = {n: (g.nodes[n]["via"], g.nodes[n]["version"]) for n in declared_packages(g)}
    assert found == {
        "Threads": ("find_package", ""),
        "ZLIB": ("find_package", "1.2.11"),
        "Qt6": ("find_package", "6.5"),
        "PkgConfig": ("find_package", ""),
        "libcurl": ("pkg-config", ">=7.80"),
        "fmt": ("FetchContent", "10.2.1"),
        "spdlog": ("CPM", "1.13.0"),
        "nlohmann_json": ("CPM", "3.11.3"),
    }


def test_components(g):
    def comps(pkg):
        return {v for v in g.successors(pkg) if g.edges[pkg, v]["relation"] == "component"}
    assert comps("Qt6") == {"Qt6::Core", "Qt6::Gui", "Qt6::Widgets", "Qt6::Svg"}
    assert comps("ZLIB") == {"ZLIB::ZLIB"}
    assert comps("fmt") == {"fmt::fmt"}
    assert comps("spdlog") == {"spdlog::spdlog"}
    assert comps("PkgConfig::CURL") == {"libcurl"}


def test_unresolved_names(g):
    assert nodes_of(g, Kind.UNKNOWN) == {"crypt32", "ws2_32"}


def test_roots_and_cycles(g):
    assert root_targets(g) == ["atlas-cli", "atlas_tests", "atlas_viewer"]
    assert find_cycles(g) == []


def test_transitive_dependencies(g):
    deps = transitive_deps(g, "atlas_viewer")
    assert {"atlas_core", "atlas_net", "fmt::fmt", "ZLIB::ZLIB", "libcurl",
            "Qt6::Widgets", "spdlog::spdlog"} <= deps
    assert "atlas-cli" not in deps
