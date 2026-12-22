"""Findings: compare the headers a target uses with the targets it links."""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest
from conftest import write_project
from fake_build import FakeBuild, compile_group

from cmake_deps import Analyzer
from cmake_deps_build import load_build
from cmake_deps_findings import analyze_includes
from cmake_deps_includes import read_text
from test_cli import run


def lib(name, extra=""):
    return f"""
        add_library({name} {name}.cpp)
        target_include_directories({name} PUBLIC include)
        {extra}
    """


def three_libs(app_links, **files):
    """app next to a, b and c; a links b PUBLIC and c PRIVATE."""
    return {
        "CMakeLists.txt": "\n".join(f"add_subdirectory({d})" for d in ("a", "b", "c", "app")),
        "a/CMakeLists.txt": lib("a", "target_link_libraries(a PUBLIC b PRIVATE c)"),
        "b/CMakeLists.txt": lib("b"), "c/CMakeLists.txt": lib("c"),
        "a/a.cpp": '#include "a/a.h"\n#include "b/b.h"\n#include "c/c.h"\n', "b/b.cpp": "", "c/c.cpp": "",
        "a/include/a/a.h": "", "b/include/b/b.h": "", "c/include/c/c.h": "",
        "app/CMakeLists.txt": f"add_executable(app main.cpp)\ntarget_link_libraries(app PRIVATE {app_links})",
        **files}


def check(root, *build_dirs, tlog=False):
    builds = [load_build(d, root) for d in build_dirs]
    an = Analyzer(root).run(builds)
    return an, analyze_includes(an.g, an.root, builds, tlog)


def brief(report, *kinds):
    return [(f.kind, f.target, f.owner) for f in report.findings if not kinds or f.kind in kinds]


# -- The finding kinds ------------------------------------------------------- #
def test_undeclared(project):
    root = project(three_libs("b", **{"app/main.cpp": '// x\n#include <vector>\n#include "../c/include/c/c.h"\n'
                                                      '#include "b/b.h"\n'}))
    _, report = check(root)
    f, = report.findings
    assert (f.kind, f.target, f.owner, f.method, f.confidence) == \
        ("undeclared", "app", "c", "include-path", "medium")
    e, = f.evidence
    assert (e.chain, e.header, e.condition) == (("app/main.cpp:3",), "c/include/c/c.h", "")
    assert e.text == "app/main.cpp:3 -> c/include/c/c.h"


def test_transitive_only(project):
    root = project(three_libs("a", **{"app/main.cpp": '#include "a/a.h"\n#include "b/b.h"\n'}))
    _, report = check(root)
    f, = report.findings
    assert (f.kind, f.target, f.owner, f.via) == ("transitive-only", "app", "b", ("a",))


def test_private_dependencies_are_not_passed_on(project):
    root = project(three_libs("a", **{"app/main.cpp": '#include "a/a.h"\n#include "../c/include/c/c.h"\n'}))
    assert brief(check(root)[1]) == [("undeclared", "app", "c")]


def test_possibly_unused(project):
    root = project(three_libs("a b", **{"app/main.cpp": '#include "b/b.h"\n'}))
    _, report = check(root)
    # a passes b on, but b is linked directly, so a itself is not needed.
    f, = report.findings
    assert (f.kind, f.target, f.owner, f.confidence) == ("possibly-unused", "app", "a", "low")
    assert f.evidence[0].text == "app/CMakeLists.txt:2"


def test_umbrella_targets_are_not_unused(project):
    root = project(three_libs("a", **{"app/main.cpp": '#include "b/b.h"\n'}))
    assert brief(check(root)[1]) == [("transitive-only", "app", "b")]


def test_no_unused_hint_without_knowledge(project):
    files = three_libs("a noheaders m", **{"app/main.cpp": '#include "a/a.h"\n'})
    files["CMakeLists.txt"] += "\nadd_subdirectory(n)\nadd_library(g ${UNKNOWN})\ntarget_link_libraries(g b)\n"
    files["n/CMakeLists.txt"] = "add_library(noheaders n.cpp)"
    files["n/n.cpp"] = ""
    assert brief(check(project(files))[1]) == []


def test_clean_project_and_alias(project):
    files = three_libs("X::a", **{"app/main.cpp": '#include "a/a.h"\n'})
    files["a/CMakeLists.txt"] += "add_library(X::a ALIAS a)\n"
    assert check(project(files))[1].findings == []


# -- Header owners ------------------------------------------------------------ #
def test_ambiguous_header(project):
    files = {
        "CMakeLists.txt": "\n".join(f"add_subdirectory({d})" for d in ("x", "y", "app")),
        "x/CMakeLists.txt": "add_library(x x.cpp)\ntarget_include_directories(x PUBLIC ../include)",
        "y/CMakeLists.txt": "add_library(y y.cpp)\ntarget_include_directories(y PUBLIC ../include)",
        "x/x.cpp": "", "y/y.cpp": "", "include/shared.h": "",
        "app/CMakeLists.txt": "add_executable(app main.cpp)",
        "app/main.cpp": '#include "../include/shared.h"\n'}
    _, report = check(project(files))
    f, = report.findings
    assert (f.kind, f.target, f.owner, f.candidates) == ("ambiguous", "app", "", ("x", "y"))
    # Linking one of the candidates settles the question.
    files["app/CMakeLists.txt"] += "\ntarget_link_libraries(app y)"
    assert check(project(files))[1].findings == []


def test_source_list_wins_over_include_path(project):
    files = three_libs("c", **{"app/main.cpp": '#include "../b/include/b/b.h"\n#include "c/c.h"\n'})
    files["c/CMakeLists.txt"] += "target_sources(c PUBLIC FILE_SET HEADERS FILES ../b/include/b/b.h)\n"
    assert brief(check(project(files))[1], "undeclared", "transitive-only", "ambiguous") == []


def test_nearest_target_directory_is_the_last_resort(project):
    files = {"CMakeLists.txt": "add_subdirectory(x)\nadd_subdirectory(app)",
             "x/CMakeLists.txt": "add_library(x x.cpp)", "x/x.cpp": "", "x/detail/x.h": "",
             "app/CMakeLists.txt": "add_executable(app main.cpp)",
             "app/main.cpp": '#include "../x/detail/x.h"\n'}
    f, = check(project(files))[1].findings
    assert (f.kind, f.owner, f.method, f.confidence) == ("undeclared", "x", "directory", "low")


def test_broad_include_path_does_not_claim_other_targets(project):
    files = {"CMakeLists.txt": "add_library(core core.cpp)\ntarget_include_directories(core PUBLIC .)\n"
                               "add_subdirectory(x)",
             "core.cpp": "", "core.h": "",
             "x/CMakeLists.txt": "add_library(x x.cpp)\ntarget_link_libraries(x core)",
             "x/x.cpp": '#include "x/x.h"\n#include "core.h"\n', "x/x.h": ""}
    assert check(project(files))[1].findings == []


# -- Traversal ---------------------------------------------------------------- #
def test_chain_through_own_headers_and_condition(project):
    root = project(three_libs("b", **{
        "app/main.cpp": '#include "one.h"\n#include "b/b.h"\n', "app/one.h": '// x\n#include "two.h"\n#include "one.h"\n',
        "app/two.h": '#ifdef USE_C\n#include "../c/include/c/c.h"\n#endif\n'}))
    e, = check(root)[1].findings[0].evidence
    assert e.text == "app/main.cpp:1 -> app/one.h:2 -> app/two.h:2 -> c/include/c/c.h"
    assert e.condition == "defined(USE_C)"


def test_includes_in_foreign_headers_belong_to_their_owner(project):
    files = three_libs("a", **{"app/main.cpp": '#include "a/a.h"\n'})
    files["CMakeLists.txt"] += "\nadd_subdirectory(d)"
    files.update({"d/CMakeLists.txt": lib("d"), "d/d.cpp": "", "d/include/d/d.h": "",
                  "a/include/a/a.h": '#include "../../../d/include/d/d.h"\n'})
    _, report = check(project(files))
    f, = report.findings
    assert (f.kind, f.target, f.owner) == ("undeclared", "a", "d")
    assert [e.text for e in f.evidence] == ["a/a.cpp:1 -> a/include/a/a.h:1 -> d/include/d/d.h"]


def test_unresolved_includes_are_listed(project):
    root = project(three_libs("b", **{
        "app/main.cpp": '#include CONFIG_H\n#include "missing.h"\n#include <system.h>\n#include "b/b.h"\n'}))
    _, report = check(root)
    assert [(u.file, u.line, u.text, u.reason) for u in report.unresolved] == [
        ("app/main.cpp", 1, "CONFIG_H", "macro"), ("app/main.cpp", 2, "missing.h", "not-found")]


def test_unknown_include_path_uses_all_targets_as_hint(project):
    # Static mode cannot know every include path, so the match is only a hint.
    root = project(three_libs("b", **{"app/main.cpp": '#include <c/c.h>\n#include "b/b.h"\n#include <string.h>\n',
                                      "c/include/string.h": ""}))
    f, = check(root)[1].findings
    assert (f.kind, f.owner, f.confidence, f.evidence[0].resolution) == ("undeclared", "c", "low", "guessed")


def test_include_directories_command(project):
    files = {"CMakeLists.txt": "include_directories(one)\nadd_library(early e.cpp)\n"
                               "include_directories(BEFORE two)\nadd_subdirectory(s)\n",
             "e.cpp": "", "s/CMakeLists.txt": "add_library(late l.cpp)", "s/l.cpp": ""}
    an = Analyzer(project(files)).run()
    for target in ("early", "late"):
        assert [(e.path, e.visibility) for e in an.g.nodes[target]["include_dirs"]] == [
            ("two", "PRIVATE"), ("one", "PRIVATE")]


def test_listed_headers_outside_the_project_are_not_scanned(project, tmp_path):
    sdk = tmp_path / "sdk.h"
    sdk.write_text('#include "nowhere.h"\n')
    root = project({"CMakeLists.txt": f"add_library(a a.cpp {sdk.as_posix()})",
                    "a.cpp": f'#include "{sdk.as_posix()}"\n'})
    assert check(root)[1].unresolved == []


def test_public_header_sets_count_for_unused_links(project):
    files = three_libs("n b", **{"app/main.cpp": '#include "b/b.h"\n'})
    files["CMakeLists.txt"] += "\nadd_subdirectory(n)"
    files["n/CMakeLists.txt"] = "add_library(n n.cpp)\ntarget_sources(n PUBLIC n.h)"
    files.update({"n/n.cpp": "", "n/n.h": ""})
    assert brief(check(project(files))[1]) == [("possibly-unused", "app", "n")]


# -- Graph and command line --------------------------------------------------- #
def test_header_edges_do_not_change_the_link_tree(project, tmp_path):
    root = project(three_libs("b", **{"app/main.cpp": '#include "../c/include/c/c.h"\n#include "b/b.h"\n'}))
    out = run(root, "--includes", "--json", tmp_path / "x.json", "--dot", tmp_path / "x.dot",
              "--html", tmp_path / "x.html")
    assert "undeclared: app -> c (medium confidence)" in out
    assert "app/main.cpp:1 -> c/include/c/c.h" in out
    assert "└── b library (private)" in out and "c library (header)" not in out
    data = json.loads((tmp_path / "x.json").read_text(encoding="utf-8"))
    edge, = [e for e in data["edges"] if (e["source"], e["target"]) == ("app", "c")]
    assert (edge["relation"], edge["evidence"][0]["origin"]) == ("header", "include-scan")
    f, = data["graph"]["findings"]
    assert f["kind"] == "undeclared"
    assert f["evidence"][0]["chain"] == ["app/main.cpp:1"]
    assert "Include" not in run(root)  # only on request


def test_target_option_limits_findings(project):
    root = project(three_libs("a", **{"app/main.cpp": '#include "b/b.h"\n'}))
    assert "transitive-only" in run(root, "--includes", "-t", "app")
    assert "transitive-only" not in run(root, "--includes", "-t", "b")


def test_unknown_sources_are_reported(project):
    root = project({"CMakeLists.txt": "add_library(a ${SRC})"})
    assert any("source files of 1 target" in w for w in check(root)[1].warnings)


# -- Configured builds -------------------------------------------------------- #
def configured(root, name, links, configs=("Debug", "Release"), inc=("b/include", "c/include")):
    b = FakeBuild(root, name, configs)
    for d in ("a", "b", "c", "app"):
        b.call("add_subdirectory", d, line=1)
        kind = "add_executable" if d == "app" else "add_library"
        source = "main.cpp" if d == "app" else f"{d}.cpp"
        b.call(kind, d, source, file=f"{d}/CMakeLists.txt", line=1, depth=2)
        if d != "app":
            b.call("target_include_directories", d, "PUBLIC", "include", file=f"{d}/CMakeLists.txt",
                   line=2, depth=2)
    b.call("target_link_libraries", "app", "PRIVATE", *links, file="app/CMakeLists.txt", line=2, depth=2)
    b.write_trace()
    group = compile_group([(root / i).as_posix() for i in inc])
    b.write_reply({"app": {c: {"type": "EXECUTABLE", "sources": [{"path": "app/main.cpp"}],
                               "compileGroups": [group]} for c in configs}})
    return b.dir


def test_findings_name_their_configurations(project):
    root = project(three_libs("b c", **{"app/main.cpp": '#include "b/b.h"\n#include "c/c.h"\n'}))
    one = configured(root, "one", ["b", "c"])
    two = configured(root, "two", ["b", "$<$<CONFIG:Debug>:c>"])
    an, report = check(root, one, two)
    f, = [f for f in report.findings if f.target == "app"]
    assert (f.kind, f.owner, f.active_in) == ("undeclared", "c", ("two/Release",))
    assert f.evidence[0].resolution == "include-path"
    assert "active_in" not in an.g.edges["app", "c"] or an.g.edges["app", "c"]["active_in"] == \
        ["one", "two/Debug"]


def test_no_guessing_with_known_include_paths(project):
    root = project(three_libs("b", **{"app/main.cpp": '#include "b/b.h"\n#include <c/c.h>\n'}))
    build = configured(root, "one", ["b"], inc=["b/include"])
    assert [f for f in check(root, build)[1].findings if f.target == "app"] == []


def test_conan_package_headers(project, tmp_path):
    root = project({"CMakeLists.txt": "project(D)\nfind_package(acme)\nadd_executable(app main.cpp)\n",
                    "main.cpp": "#include <acme/a.h>\n#include <inner/i.h>\n"})
    for name in ("acme", "inner"):
        (tmp_path / name / "include" / name).mkdir(parents=True)
        (tmp_path / name / "include" / name / f"{name[0]}.h").write_text("")
    b = FakeBuild(root)
    b.call("find_package", "acme", line=2)
    for depth, name in ((2, "acme"), (3, "inner")):
        data = b.dir / f"{name}-release-data.cmake"
        if name == "inner":
            b.call("find_package", "inner", file=b.dir / "acme-config.cmake", depth=2)
        for var in ("PACKAGE_FOLDER", "INCLUDE_DIRS"):
            b.call("set", f"{name}_{var}_RELEASE", (tmp_path / name / "include").as_posix(),
                   file=data, depth=depth)
    b.call("add_executable", "app", "main.cpp", line=3)
    b.write_trace()
    b.write_reply({"app": {c: {"type": "EXECUTABLE", "sources": [{"path": "main.cpp"}], "compileGroups": [
        compile_group([(tmp_path / n / "include").as_posix() for n in ("acme", "inner")])]}
        for c in b.configs}})
    _, report = check(root, b.dir)
    # inner is not linked, but its include path arrived through a package.
    assert brief(report) == [("undeclared", "app", "acme"), ("transitive-only", "app", "inner")]
    assert {f.method for f in report.findings} == {"package"}


# -- MSBuild tlogs ------------------------------------------------------------ #
def write_tlog(build, target, config, source, *read):
    path = build / f"{target}.dir" / config / f"{target}.tlog" / "CL.read.1.tlog"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(f"{x}\n" for x in (f"^{source}", *read)), encoding="utf-16")


@pytest.fixture
def tlog_project(project):
    root = project(three_libs("b", **{
        "app/main.cpp": '#include "b/b.h"\n#ifdef USE_C\n#include "c/c.h"\n#endif\n#include HIDDEN\n'}))
    return root, configured(root, "one", ["b"], configs=["Debug"])


def test_tlog_confirms_and_refutes(tlog_project):
    root, build = tlog_project
    source, header = root / "app/main.cpp", root / "c/include/c/c.h"
    write_tlog(build, "app", "Debug", source, header, root / "b/include/b/b.h")
    f, = [f for f in check(root, build, tlog=True)[1].findings if f.target == "app"]
    assert (f.owner, f.confidence, f.evidence[0].confirmed) == ("c", "high", True)
    write_tlog(build, "app", "Debug", source, root / "b/include/b/b.h")
    f, = [f for f in check(root, build, tlog=True)[1].findings if f.target == "app"]
    assert (f.confidence, f.evidence[0].confirmed) == ("low", False)
    # A log without any project header proves nothing, see MSBuild and %TEMP%.
    write_tlog(build, "app", "Debug", source, "/sdk/stdio.h")
    f, = [f for f in check(root, build, tlog=True)[1].findings if f.target == "app"]
    assert (f.confidence, f.evidence[0].confirmed) == ("medium", None)
    # With a precompiled header the log is incomplete and refutes nothing.
    write_tlog(build, "app", "Debug", source, build / "app.pch")
    f, = [f for f in check(root, build, tlog=True)[1].findings if f.target == "app"]
    assert (f.confidence, f.evidence[0].confirmed) == ("medium", None)


def test_tlog_finds_headers_the_scan_missed(tlog_project):
    root, build = tlog_project
    write_tlog(build, "app", "Debug", root / "app/main.cpp", root / "a/include/a/a.h")
    f = next(f for f in check(root, build, tlog=True)[1].findings if f.owner == "a" and f.target == "app")
    assert (f.kind, f.evidence[0].text, f.evidence[0].resolution) == \
        ("undeclared", "app/main.cpp -> a/include/a/a.h", "tlog")


def test_tlog_option_needs_a_build(tlog_project):
    root, build = tlog_project
    assert "--tlog needs --build-dir or --preset" in run(root, "--tlog", exit_code=2)
    assert "no MSBuild tlog files" in run(root, "--tlog", "--build-dir", build)


@pytest.mark.skipif(sys.platform != "win32", reason="MSBuild writes tlogs only on Windows")
def test_real_msbuild_tlog(tmp_path):
    # MSBuild does not log files below %TEMP%, where pytest puts tmp_path.
    with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as d:
        check_real_msbuild_tlog(Path(d), tmp_path)


def check_real_msbuild_tlog(root, tmp_path):
    write_project(root, {
        "CMakeLists.txt": """
            cmake_minimum_required(VERSION 3.21)
            project(Demo C)
            add_library(used STATIC used/used.c)
            target_include_directories(used PUBLIC used)
            add_executable(app main.c)
            target_include_directories(app PRIVATE used)
        """,
        "used/used.c": "int used(void) { return 0; }\n", "used/Used.h": "#define USED 1\n",
        "main.c": '#define NAME "Used.h"\n#include NAME\nint main(void) { return USED - 1; }\n',
        "CMakePresets.json": json.dumps({"version": 3, "configurePresets": [
            {"name": "p", "binaryDir": "${sourceDir}/build"}]})})
    subprocess.run([shutil.which("cmake"), "--preset", "p"], cwd=root, check=True)
    subprocess.run([shutil.which("cmake"), "--build", "build", "--config", "Debug"], cwd=root, check=True)
    run(root, "--preset", "p", "--tlog", "--json", tmp_path / "x.json", "-q")
    findings = json.loads((tmp_path / "x.json").read_text(encoding="utf-8"))["graph"]["findings"]
    logs = [read_text(p)[:1500] for p in (root / "build").rglob("CL.read.*.tlog")]
    assert [(f["kind"], f["target"], f["owner"], f["evidence"][0]["header"]) for f in findings] == [
        ("undeclared", "app", "used", "used/Used.h")], logs
