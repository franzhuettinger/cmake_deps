"""End-to-end: the cmake-deps command line and its exports."""
from __future__ import annotations

import json
import re

import pytest
from typer.testing import CliRunner

from cmake_deps import app

runner = CliRunner()

# typer forces colored help output when GITHUB_ACTIONS, FORCE_COLOR or
# PY_COLORS is set, so strip ANSI escape codes before asserting on text.
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


def run(*args, exit_code=0):
    result = runner.invoke(app, [str(a) for a in args])
    output = _ANSI_RE.sub("", result.output)
    assert result.exit_code == exit_code, output
    return output


def test_overview(sample_dir):
    out = run(sample_dir)
    assert "app executable" in out
    assert "core library:static (public)" not in out  # visibility belongs to the edge
    assert "Sample::core library:alias (private)" in out
    assert "Qt6::Core component (public)" in out
    assert "External packages" in out
    assert "Unresolved (system libraries etc.): m" in out


def test_target(sample_dir):
    out = run(sample_dir, "--target", "core")
    assert "app" not in out.split("transitive")[0]
    assert re.search(r"2\s+transitive dependencies", out)


def test_unknown_target_exits_1(sample_dir):
    assert "not found" in run(sample_dir, "-t", "nope", exit_code=1)


def test_files(sample_dir):
    out = run(sample_dir, "--files")
    assert "core/CMakeLists.txt" in out and "app/CMakeLists.txt" in out
    assert "ZLIB find_package" in out


def test_depth_limits_tree(sample_dir):
    out = run(sample_dir, "--depth", "1")
    assert "Sample::core" in out
    assert "Qt6::Core" not in out.split("External packages")[0]


def test_dep_filter(sample_dir):
    out = run(sample_dir, "--dep", "zlib")
    tree = out.split("External packages")[0]
    assert "ZLIB::ZLIB" in tree and "app" in tree
    assert "Qt6::Widgets" not in tree  # does not lead to zlib
    assert "Unresolved" not in out  # 'm' does not match


def test_dep_without_match_exits_1(sample_dir):
    assert "No dependency matches" in run(sample_dir, "--dep", "nothing", exit_code=1)


def test_shown_above_and_full(project):
    files = {"CMakeLists.txt": """
        add_library(base STATIC b.cpp)
        add_library(mid STATIC m.cpp)
        target_link_libraries(mid PUBLIC base)
        add_executable(a a.cpp)
        add_executable(b b.cpp)
        target_link_libraries(a PRIVATE mid)
        target_link_libraries(b PRIVATE mid)
    """}
    root = project(files)
    assert run(root).count("(shown above)") == 1
    assert "(shown above)" not in run(root, "--full")


def test_cycle_is_reported(project):
    root = project({"CMakeLists.txt": """
        add_library(a STATIC a.cpp)
        add_library(b STATIC b.cpp)
        target_link_libraries(a PUBLIC b)
        target_link_libraries(b PUBLIC a)
    """})
    out = run(root)
    assert "Cyclic dependencies" in out and "a → b → a" in out


def test_missing_cmakelists_is_rejected(tmp_path):
    run(tmp_path, exit_code=2)


def test_quiet_with_exports(sample_dir, tmp_path):
    html, js, dot = tmp_path / "d.html", tmp_path / "d.json", tmp_path / "d.dot"
    out = run(sample_dir, "-q", "--html", html, "--json", js, "--dot", dot)
    assert "app executable" not in out
    assert all(p.is_file() for p in (html, js, dot))


def test_json_export(sample_dir, tmp_path):
    path = tmp_path / "deps.json"
    run(sample_dir, "-q", "--json", path)
    data = json.loads(path.read_text(encoding="utf-8"))
    nodes = {n["id"]: n for n in data["nodes"]}
    assert nodes["app"]["kind"] == "target"
    assert nodes["ZLIB"]["kind"] == "package"
    links = {(e["source"], e["target"]): e for e in data["edges"]}
    assert links["app", "Sample::core"]["visibility"] == "PRIVATE"


def test_dot_export_quotes_namespaced_ids(sample_dir, tmp_path):
    path = tmp_path / "deps.dot"
    run(sample_dir, "-q", "--dot", path)
    text = path.read_text(encoding="utf-8")
    assert text.startswith(("digraph", "strict digraph"))
    assert '"Qt6::Core"' in text


def html_data(path):
    text = path.read_text(encoding="utf-8")
    m = re.search(r'<script type="application/json" id="cmake-deps-data">(.*?)</script>',
                  text, re.S)
    assert m, "embedded graph data not found"
    return text, json.loads(m.group(1))


def test_html_export(sample_dir, tmp_path):
    path = tmp_path / "deps.html"
    run(sample_dir, "-q", "--html", path, "--dep", "zlib", "--dep", "Qt")
    text, data = html_data(path)
    assert "http://" not in text and "https://" not in text  # fully self-contained
    assert data["title"] == "Sample"
    assert data["filter"] == "zlib Qt"
    names = [n["n"] for n in data["nodes"]]
    roots = [names[i] for i in data["views"]["targets"]["roots"]]
    assert roots == ["app"]
    assert names[data["views"]["files"]["roots"][0]] == "CMakeLists.txt"


def test_html_export_escapes_script_end_tags(project, tmp_path):
    root = project({"CMakeLists.txt": 'add_custom_target("x</script><b>")'})
    path = tmp_path / "deps.html"
    run(root, "-q", "--html", path)
    _, data = html_data(path)  # would fail to parse if the name closed the script tag
    assert "x</script><b>" in [n["n"] for n in data["nodes"]]


@pytest.mark.parametrize("flag", ["--help"])
def test_help(flag):
    out = run(flag)
    for option in ("--target", "--files", "--dep", "--depth", "--html", "--json", "--dot"):
        assert option in out


def test_dot_export_escapes_quotes(project, tmp_path):
    root = project({"CMakeLists.txt": 'add_custom_target([[say"hi]])'})
    path = tmp_path / "deps.dot"
    run(root, "-q", "--dot", path)
    assert r'"say\"hi" [' in path.read_text(encoding="utf-8")


def test_target_with_dep_filter(sample_dir):
    out = run(sample_dir, "-t", "app", "--dep", "zlib")
    assert "ZLIB::ZLIB" in out
    assert "Qt6::Widgets" not in out  # does not lead to zlib
    assert re.search(r"transitive dependencies,\s+1\s+matching --dep", out)


def test_target_without_matching_dependency(sample_dir):
    out = run(sample_dir, "-t", "core", "--dep", "Widgets")
    assert "has no dependency matching --dep" in out


def test_files_with_dep_that_no_file_declares(sample_dir):
    # The system library 'm' is only linked, never declared by a file.
    # The glob '[m]' matches exactly 'm' (a plain 'm' would match Sample::core).
    out = run(sample_dir, "--files", "--dep", "[m]")
    assert "No file defines or declares a dependency matching --dep" in out


def test_warnings_are_printed(project):
    root = project({"CMakeLists.txt": "add_subdirectory(missing)"})
    assert "⚠ CMakeLists.txt:1: add_subdirectory(missing) not found" in run(root)
