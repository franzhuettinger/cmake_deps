"""--check: exit code and baseline file."""
from __future__ import annotations

import json

import pytest
from fake_build import FakeBuild

from cmake_deps_check import check_report, load_baseline
from cmake_deps_findings import Finding, IncludeEvidence, Report
from test_cli import run
from test_output import PROJECT


def report(*pairs, confirmed=None):
    return Report([Finding("undeclared", t, o, evidence=[IncludeEvidence(("x.cpp:1",), confirmed=confirmed)])
                   for t, o in pairs])


# -- Comparison -------------------------------------------------------------------- #
def test_new_known_and_stale():
    result = check_report(report(("a", "b"), ("a", "c")), {("a", "c"), ("x", "y")})
    assert [(f.target, f.owner) for f in result.new] == [("a", "b")]
    assert (result.known, result.stale) == (1, [("x", "y")])


def test_only_undeclared_counts():
    r = report(("a", "b"))
    r.findings[0].kind = "transitive-only"
    assert check_report(r, set()).new == []


def test_includes_refuted_by_the_compiler_do_not_count():
    assert check_report(report(("a", "b"), confirmed=False), set()).new == []
    assert len(check_report(report(("a", "b"), confirmed=True), set()).new) == 1


def test_target_limits_the_check():
    result = check_report(report(("a", "b"), ("c", "b")), {("x", "y")}, "c")
    assert [f.target for f in result.new] == ["c"]
    assert result.stale == []


# -- Command line --------------------------------------------------------------------- #
def test_check_fails_on_undeclared(project, tmp_path):
    root = project(PROJECT)
    out = run(root, "--check", "-q", "--json", tmp_path / "x.json", exit_code=3)
    assert "Check failed: 1 undeclared dependency" in out
    assert "app -> net (low confidence): main.cpp:2 -> net/include/net.h" in out
    assert (tmp_path / "x.json").is_file()  # exports are written anyway
    run(root, "--check", "-q", "-t", "both")


def test_check_passes(project):
    root = project({**PROJECT, "main.cpp": ""})
    assert "Check passed: no undeclared dependencies in 4 targets" in run(root, "--check", "-q")


def test_baseline_round_trip(project, tmp_path):
    root, path = project(PROJECT), tmp_path / "baseline.json"
    assert "Baseline with 1 undeclared dependency" in run(root, "-q", "--baseline", path, "--update-baseline")
    assert json.loads(path.read_text(encoding="utf-8")) == {
        "version": 1, "undeclared": [{"target": "app", "owner": "net"}]}
    assert "1 known from the baseline" in run(root, "-q", "--check", "--baseline", path)
    (root / "both.cpp").write_text('#include "net.h"\n')
    out = run(root, "-q", "--check", "--baseline", path, exit_code=3)
    assert "both -> net" in out and "app -> net" not in out
    (root / "main.cpp").write_text("")
    (root / "both.cpp").write_text("")
    assert "no longer found: app -> net" in run(root, "-q", "--check", "--baseline", path)


def test_unknown_sources_are_mentioned_even_if_quiet(project):
    root = project({"CMakeLists.txt": "add_library(a ${SRC})"})
    assert "source files of 1 target" in run(root, "-q", "--check").replace("\n", " ")


def test_check_with_a_configured_build(project):
    root = project(PROJECT)
    b = FakeBuild(root)
    b.call("add_library", "net", "net/net.cpp", line=2)
    b.call("target_include_directories", "net", "PUBLIC", "net/include", line=3)
    b.call("add_executable", "app", "main.cpp", line=6)
    assert "in build" in run(root, "-q", "--check", "--build-dir", b.write_trace(), exit_code=3)


@pytest.mark.parametrize("text", ["{", "[]", '{"version": 2, "undeclared": []}',
                                  '{"version": 1, "undeclared": [{"target": "a"}]}'])
def test_broken_baseline(tmp_path, text):
    path = tmp_path / "b.json"
    path.write_text(text)
    with pytest.raises(ValueError, match="b.json"):
        load_baseline(path)


@pytest.mark.parametrize("args, message", [
    (["--update-baseline"], "--update-baseline needs --baseline"),
    (["--baseline", "x.json"], "--baseline needs --check or --update-baseline"),
    (["--check", "--baseline", "missing.json"], "missing.json"),
    (["--check", "--baseline", "x.json", "--update-baseline"], "cannot be combined"),
    (["-t", "app", "--baseline", "x.json", "--update-baseline"], "cannot be combined"),
])
def test_usage_errors(project, args, message):
    assert message in run(project(PROJECT), *args, exit_code=2).replace("\n", " ")
