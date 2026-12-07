"""Graph queries: roots, cycles, --dep matching and package listing."""
from __future__ import annotations

import networkx as nx

from cmake_deps import (LINK_RELATIONS, Analyzer, Kind, declared_packages, find_cycles,
                        match_nodes, relevant_nodes, root_targets, transitive_deps)


def graph(*edges, kinds=None):
    """Tiny link graph; every node is a target unless `kinds` says otherwise."""
    g = nx.DiGraph()
    for u, v in edges:
        g.add_edge(u, v, relation="link")
    for n in g.nodes:
        g.nodes[n]["kind"] = (kinds or {}).get(n, Kind.TARGET)
    return g


def test_root_targets():
    g = graph(("app", "core"), ("tool", "core"), ("core", "base"))
    assert root_targets(g) == ["app", "tool"]


def test_root_targets_keeps_isolated_cycle():
    # app <-> net is linked by nothing else; it must not vanish from the overview.
    g = graph(("app", "net"), ("net", "app"), ("net", "base"))
    assert root_targets(g) == ["app"]


def test_root_targets_ignores_packages():
    g = graph(("app", "ZLIB"), kinds={"ZLIB": Kind.PACKAGE})
    assert root_targets(g) == ["app"]


def test_find_cycles_are_rotated_and_sorted():
    g = graph(("c", "a"), ("a", "b"), ("b", "c"), ("y", "x"), ("x", "y"))
    assert find_cycles(g) == [["a", "b", "c"], ["x", "y"]]


def test_find_cycles_ignores_file_edges():
    g = graph(("a", "b"))
    g.add_edge("b", "a", relation="defines")
    assert find_cycles(g) == []


def test_transitive_deps():
    g = graph(("app", "core"), ("core", "base"), ("other", "x"))
    assert transitive_deps(g, "app") == {"core", "base"}
    assert transitive_deps(g, "missing") == set()


def test_match_nodes_substring_is_case_insensitive():
    g = graph(("app", "ZLIB::ZLIB"), ("app", "QtKeychain"), ("app", "Qt6::Core"))
    assert match_nodes(g, ["zlib"]) == {"ZLIB::ZLIB"}
    assert match_nodes(g, ["qt"]) == {"QtKeychain", "Qt6::Core"}


def test_match_nodes_glob_matches_whole_name():
    g = graph(("app", "Qt6::Core"), ("app", "QtKeychain"), ("app", "libqt6"))
    assert match_nodes(g, ["qt6::*"]) == {"Qt6::Core"}
    assert match_nodes(g, ["qt?keychain"]) == set()
    assert match_nodes(g, ["qt[k]eychain"]) == {"QtKeychain"}


def test_match_nodes_combines_patterns_and_skips_files():
    g = graph(("app", "zlib"), ("app", "png"), kinds={"app": Kind.TARGET})
    g.add_node("zlib.cmake", kind=Kind.FILE)
    assert match_nodes(g, ["zlib", "png"]) == {"zlib", "png"}


def test_relevant_nodes_are_matches_and_their_ancestors():
    g = graph(("app", "core"), ("core", "zlib"), ("app", "ui"), ("ui", "qt"), ("tool", "zlib"))
    assert relevant_nodes(g, LINK_RELATIONS, {"zlib"}) == {"zlib", "core", "app", "tool"}


def test_declared_packages(sample_dir):
    g = Analyzer(sample_dir).run().g
    # Components (Qt6::Core) and link-only names are not declared packages.
    assert declared_packages(g) == ["Qt6", "ZLIB"]
