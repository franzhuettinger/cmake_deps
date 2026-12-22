"""Edge model: several pieces of evidence per edge, plus platform-neutral file IDs."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path, PurePosixPath, PureWindowsPath

import networkx as nx
import pytest

from cmake_deps import Analyzer, relation_subgraph
from cmake_deps_model import (LINK_RELATIONS, PACKAGE_RELATIONS, Evidence, add_evidence,
                              edge_relations, edge_text, file_id, path_key)
from test_cli import html_data, run

REPO = Path(__file__).parent.parent

# One node pair, three relations: the case that a plain edge attribute loses.
MULTI = {"CMakeLists.txt": """
    add_library(a a.cpp)
    add_library(b b.cpp)
    target_link_libraries(a PUBLIC b)
    if(WIN32)
      target_link_libraries(a PRIVATE b)
    endif()
    add_dependencies(a b)
"""}


# -- Evidence --------------------------------------------------------------- #
def test_all_relations_of_a_pair_are_kept(analyze):
    evidence = analyze(MULTI).g.edges["a", "b"]["evidence"]
    assert [(e.relation, e.visibility, e.file, e.line) for e in evidence] == [
        ("link", "PUBLIC", "CMakeLists.txt", 3),
        ("link", "PRIVATE", "CMakeLists.txt", 5),
        ("build-order", "", "CMakeLists.txt", 7),
    ]
    assert {e.origin for e in evidence} == {"static"}


def test_summary_prefers_links_and_widest_visibility(analyze):
    edge = analyze(MULTI).g.edges["a", "b"]
    assert (edge["relation"], edge["visibility"]) == ("link", "PUBLIC")


def test_summary_does_not_depend_on_order():
    g = nx.DiGraph()
    for ev in (Evidence("build-order"), Evidence("link", "PRIVATE"), Evidence("link", "PUBLIC")):
        add_evidence(g, "a", "b", ev)
    assert (g.edges["a", "b"]["relation"], g.edges["a", "b"]["visibility"]) == ("link", "PUBLIC")


def test_identical_evidence_is_stored_once():
    g = nx.DiGraph()
    add_evidence(g, "a", "b", Evidence("link", "PUBLIC", "f", 1))
    add_evidence(g, "a", "b", Evidence("link", "PUBLIC", "f", 1))
    add_evidence(g, "a", "b", Evidence("link", "PUBLIC", "f", 1, origin="trace"))
    assert [e.origin for e in g.edges["a", "b"]["evidence"]] == ["static", "trace"]


def test_unknown_origin_is_rejected():
    with pytest.raises(ValueError, match="origin"):
        Evidence("link", origin="guess")


def test_relation_filter_looks_at_all_evidence():
    g = nx.DiGraph()
    add_evidence(g, "a", "b", Evidence("link", "PUBLIC"))
    add_evidence(g, "a", "b", Evidence("build-order"))
    assert edge_relations(g.edges["a", "b"]) == ["link", "build-order"]
    assert list(relation_subgraph(g, frozenset({"build-order"})).edges) == [("a", "b")]
    assert list(relation_subgraph(g, PACKAGE_RELATIONS).edges) == []


def test_edge_text():
    g = nx.DiGraph()
    add_evidence(g, "a", "b", Evidence("link", "PRIVATE"))
    assert edge_text(g.edges["a", "b"], LINK_RELATIONS) == "private"
    add_evidence(g, "a", "b", Evidence("link", "PUBLIC"))
    add_evidence(g, "a", "b", Evidence("build-order"))
    assert edge_text(g.edges["a", "b"], LINK_RELATIONS) == "public, private, build-order"
    add_evidence(g, "a", "c", Evidence("alias"))
    assert edge_text(g.edges["a", "c"], LINK_RELATIONS) == ""  # a lone relation needs no text


def test_every_edge_of_a_project_names_file_and_line():
    g = Analyzer(REPO / "tests" / "fixtures" / "atlas").run().g
    for u, v, d in g.edges(data=True):
        assert d["evidence"], (u, v)
        assert all(e.file and e.line for e in d["evidence"]), (u, v)


# -- Output ----------------------------------------------------------------- #
def test_terminal_shows_all_relations(project):
    assert "b library (public, private, build-order)" in run(project(MULTI))


def test_json_has_schema_version_and_evidence(project, tmp_path):
    path = tmp_path / "deps.json"
    run(project(MULTI), "-q", "--json", path)
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["schema_version"] == 2
    assert data["multigraph"] is False
    edge, = [e for e in data["edges"] if (e["source"], e["target"]) == ("a", "b")]
    assert (edge["relation"], edge["visibility"]) == ("link", "PUBLIC")
    assert edge["evidence"][1] == {
        "relation": "link", "visibility": "PRIVATE", "file": "CMakeLists.txt", "line": 5,
        "condition": edge["evidence"][1]["condition"], "preset": "", "config": "",
        "origin": "static", "via": ""}
    assert len(edge["evidence"]) == 3


def test_dot_lists_all_relations(project, tmp_path):
    path = tmp_path / "deps.dot"
    run(project(MULTI), "-q", "--dot", path)
    line, = [x for x in path.read_text(encoding="utf-8").splitlines() if '"a" -> "b"' in x]
    assert 'label="link, build-order"' in line
    assert "Evidence(" not in line


def test_html_has_all_relations(project, tmp_path):
    path = tmp_path / "deps.html"
    run(project(MULTI), "-q", "--html", path)
    _, data = html_data(path)
    names = [n["n"] for n in data["nodes"]]
    edge, = [e for e in data["edges"] if (names[e[0]], names[e[1]]) == ("a", "b")]
    assert edge[2:5] == [["link", "build-order"], "public", "link (public, private), build-order"]


# -- Paths ------------------------------------------------------------------ #
@pytest.mark.parametrize("path, root, expected", [
    (PurePosixPath("/p/libs/CMakeLists.txt"), PurePosixPath("/p"), "libs/CMakeLists.txt"),
    (PurePosixPath("/other/x.cmake"), PurePosixPath("/p"), "/other/x.cmake"),
    (PureWindowsPath(r"C:\p\libs\CMakeLists.txt"), PureWindowsPath(r"C:\p"), "libs/CMakeLists.txt"),
    (PureWindowsPath(r"c:\P\Libs\x.cmake"), PureWindowsPath(r"C:\p"), "Libs/x.cmake"),
    (PureWindowsPath(r"D:\x\y.cmake"), PureWindowsPath(r"C:\p"), "D:/x/y.cmake"),
])
def test_file_ids_use_forward_slashes(path, root, expected):
    assert file_id(path, root) == expected


def test_path_key_ignores_case_only_on_windows():
    assert path_key(PureWindowsPath(r"C:\Proj\A.h")) == path_key(PureWindowsPath("c:/proj/a.H"))
    assert path_key(PurePosixPath("/A.h")) != path_key(PurePosixPath("/a.h"))


def test_same_windows_file_keeps_one_id(tmp_path):
    an = Analyzer(tmp_path)
    an.root = PureWindowsPath(r"C:\proj")
    assert an._rel(PureWindowsPath(r"C:\proj\Libs\CMakeLists.txt")) == "Libs/CMakeLists.txt"
    assert an._rel(PureWindowsPath(r"c:\PROJ\libs\cmakelists.txt")) == "Libs/CMakeLists.txt"


def test_cmake_path_variables_use_forward_slashes(analyze):
    an = analyze({"CMakeLists.txt": """
        project(Demo)
        add_custom_target(${CMAKE_SOURCE_DIR}|${CMAKE_CURRENT_LIST_FILE}|${Demo_SOURCE_DIR})
        add_subdirectory(sub)
    """, "sub/CMakeLists.txt": "add_custom_target(sub|${CMAKE_CURRENT_SOURCE_DIR})"})
    assert not [n for n in an.g if "\\" in n]


# -- Running as a script ---------------------------------------------------- #
def script(*args, encoding="utf-8"):
    env = {**os.environ, "PYTHONIOENCODING": encoding, "PYTHONUTF8": "0", "COLUMNS": "120"}
    return subprocess.run([sys.executable, str(REPO / "cmake_deps.py"), *map(str, args)],
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)


def test_direct_script_call(project):
    done = script(project(MULTI))
    assert done.returncode == 0, done.stderr.decode()
    assert "b library (public, private, build-order)" in done.stdout.decode("utf-8")


@pytest.mark.parametrize("encoding", ["cp1252", "cp437", "ascii"])
def test_redirected_output_survives_legacy_encodings(project, encoding):
    # Windows uses such code pages when the output goes to a file or pipe.
    root = project({"CMakeLists.txt": """
        add_library(a a.cpp)
        add_library(b b.cpp)
        target_link_libraries(a b)
        target_link_libraries(b a)
        add_subdirectory(missing)
    """})
    done = script(root, encoding=encoding)
    assert done.returncode == 0, done.stderr.decode(encoding, "replace")
    assert b"Cyclic dependencies" in done.stdout
    assert script("--help", encoding=encoding).returncode == 0
