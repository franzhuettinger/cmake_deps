"""Conditions, configurations and findings in the terminal, JSON, DOT and HTML output."""
from __future__ import annotations

import json

import pytest
from fake_build import FakeBuild

from cmake_deps_model import Evidence, add_evidence, edge_condition
from test_cli import html_data, run

import networkx as nx

PROJECT = {
    "CMakeLists.txt": """
        project(D)
        add_library(net net/net.cpp)
        target_include_directories(net PUBLIC net/include)
        add_library(win win.cpp)
        add_library(both both.cpp)
        add_executable(app main.cpp)
        target_link_libraries(app PRIVATE both)
        if(WIN32)
          target_link_libraries(app PRIVATE win)
        endif()
    """,
    "net/net.cpp": '#include "net.h"\n', "net/include/net.h": "", "win.cpp": "", "both.cpp": "",
    "main.cpp": '#ifdef USE_NET\n#include "net.h"\n#endif\n', "old.cpp": '#include "net.h"\n',
}


@pytest.fixture
def two_presets(project):
    """`linux` has two configurations, `windows` one; only the latter links win."""
    root = project(PROJECT)
    dirs = []
    for name, configs in (("linux", ("Debug", "Release")), ("windows", ("Debug",))):
        b = FakeBuild(root, name, configs)
        b.call("add_library", "net", "net/net.cpp", line=2)
        b.call("target_include_directories", "net", "PUBLIC", "net/include", line=3)
        b.call("add_library", "win", "win.cpp", line=4)
        b.call("add_library", "both", "both.cpp", line=5)
        b.call("add_executable", "app", "main.cpp", line=6)
        b.call("target_link_libraries", "app", "PRIVATE", "both", line=7)
        if name == "windows":
            b.call("target_link_libraries", "app", "PRIVATE", "win", line=9)
        dirs += ["--build-dir", b.write_trace()]
    return root, dirs


# -- Conditions of an edge ----------------------------------------------------- #
@pytest.mark.parametrize("evidence, expected", [
    ([("link", "WIN32", "")], "WIN32"),
    ([("link", "WIN32", ""), ("link", "WIN32", "")], "WIN32"),
    ([("link", "A", ""), ("link", "B OR C", "")], "(A) OR (B OR C)"),
    ([("link", "A", ""), ("link", "", "")], ""),              # one place always applies
    ([("link", "CONFIG:Debug", ""), ("link", "", "Debug")], "CONFIG:Debug"),
    ([("link", "A", ""), ("header", "", "")], "A"),           # includes declare nothing
    ([("header", "defined(X)", "")], "defined(X)"),
])
def test_edge_condition(evidence, expected):
    g = nx.DiGraph()
    for line, (relation, condition, config) in enumerate(evidence):
        add_evidence(g, "a", "b", Evidence(relation, line=line, condition=condition, config=config))
    assert edge_condition(g.edges["a", "b"]) == expected


def test_terminal_shows_conditions(project, two_presets):
    root, dirs = two_presets
    assert "win library (private; if WIN32)" in run(root)
    assert "win library (private; if WIN32; only in windows)" in run(root, *dirs)
    assert "both library (private)" in run(root, *dirs)


def test_long_conditions_are_shortened_in_the_terminal(project):
    name = "A" * 200
    root = project({"CMakeLists.txt": f"add_library(a a.c)\nif({name})\ntarget_link_libraries(a b)\nendif()"})
    out = run(root).replace("\n", "")
    assert name not in out and "AAA…" in out


# -- JSON and DOT --------------------------------------------------------------- #
def test_json_edges_summarize_condition_and_finding(two_presets, tmp_path):
    root, dirs = two_presets
    run(root, *dirs, "-q", "--includes", "--json", tmp_path / "x.json")
    edges = {(e["source"], e["target"]): e
             for e in json.loads((tmp_path / "x.json").read_text(encoding="utf-8"))["edges"]}
    assert edges["app", "win"]["condition"] == "WIN32"
    assert edges["app", "both"]["condition"] == ""
    assert edges["app", "net"]["finding"] == "undeclared"
    assert "finding" not in edges["app", "win"]
    assert "finding" not in edges["CMakeLists.txt", "net"]


def test_dot(two_presets, tmp_path):
    root, dirs = two_presets
    run(root, *dirs, "-q", "--includes", "--dot", tmp_path / "x.dot")
    lines = {x.split(" [")[0].strip(): x for x in
             (tmp_path / "x.dot").read_text(encoding="utf-8").splitlines() if "->" in x}
    win, net, both = (lines[f'"app" -> "{t}"'] for t in ("win", "net", "both"))
    assert 'label="link\\nif WIN32\\nonly in windows"' in win and 'active_in="windows"' in win
    assert 'finding="undeclared"' in net and 'style="dashed"' in net and 'color="red"' in net
    assert "color=" not in both and 'label="link"' in both


def test_dot_greys_out_inactive_edges(two_presets, tmp_path):
    root, dirs = two_presets
    run(root, *dirs[:2], "-q", "--dot", tmp_path / "x.dot")
    line, = [x for x in (tmp_path / "x.dot").read_text(encoding="utf-8").splitlines()
             if '"app" -> "win"' in x]
    assert 'color="gray"' in line and "not active in any examined configuration" in line


# -- HTML --------------------------------------------------------------------------- #
def test_html_data(two_presets, tmp_path):
    root, dirs = two_presets
    run(root, *dirs, "-q", "--includes", "--uncaptured", "--html", tmp_path / "x.html")
    _, data = html_data(tmp_path / "x.html")
    names = [n["n"] for n in data["nodes"]]
    assert data["labels"] == ["linux/Debug", "linux/Release", "windows"]
    assert data["presets"] == [["linux", [0, 1]]]
    edges = {(names[e[0]], names[e[1]]): e[5:] for e in data["edges"]}
    assert edges["app", "win"][:2] == ["WIN32", [2]]
    assert "CMakeLists.txt:9" in edges["app", "win"][2]
    assert edges["app", "both"][:2] == ["", [0, 1, 2]]
    assert ("app", "net") not in edges  # not declared, so only a finding
    f, = [f for f in data["findings"] if f["k"] == "undeclared"]
    assert (names[f["t"]], names[f["o"]], f["a"]) == ("app", "net", [0, 1, 2])
    assert f["e"][0][:2] == ["main.cpp:2 -> net/include/net.h", "defined(USE_NET)"]
    assert [(u["file"], u["category"], u["depends_on"]) for u in data["uncaptured"]] == [
        ("old.cpp", "orphan", ["net"]), ("net/include/net.h", "included-only", [])]
    assert data["views"]["findings"]["count"] == len(data["findings"]) + 2


def test_html_without_builds_and_findings(project, tmp_path):
    run(project(PROJECT), "-q", "--html", tmp_path / "x.html")
    _, data = html_data(tmp_path / "x.html")
    assert (data["labels"], data["presets"], data["findings"], data["uncaptured"]) == ([], [], [], [])
    assert "findings" not in data["views"]
    assert all(e[6] is None for e in data["edges"])  # nothing known about configurations


def test_html_limits_the_evidence(project, tmp_path):
    files = dict(PROJECT, **{"main.cpp": '#include "net.h"\n' * 30})
    run(project(files), "-q", "--includes", "--html", tmp_path / "x.html")
    f, = [f for f in html_data(tmp_path / "x.html")[1]["findings"] if f["k"] == "undeclared"]
    assert (len(f["e"]), f["n"]) == (20, 30)
