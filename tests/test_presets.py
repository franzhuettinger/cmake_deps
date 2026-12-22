"""--preset: resolve the build directory and run the configure step."""
from __future__ import annotations

import json
import os
import shutil
import sys

import pytest

import cmake_deps_presets as presets
from cmake_deps_build import BuildError
from cmake_deps_presets import configure_preset, preset_build_dir
from test_cli import run


def write(root, name, **data):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"version": 6, **data}), encoding="utf-8")


@pytest.fixture
def root(project):
    return project({"CMakeLists.txt": "cmake_minimum_required(VERSION 3.20)\nproject(Demo NONE)\n"})


# -- Build directory --------------------------------------------------------- #
def test_macros_and_inheritance(root, monkeypatch):
    monkeypatch.setenv("OUT", "outer")
    write(root, "CMakePresets.json", include=["cmake/more.json"], configurePresets=[
        {"name": "base", "hidden": True, "binaryDir": "${sourceDir}/build/${presetName}",
         "environment": {"FLAVOR": "x", "NESTED": "$env{FLAVOR}-y"}},
        {"name": "debug", "inherits": "base"},
        {"name": "env", "inherits": ["base"], "binaryDir": "b/$env{NESTED}/$penv{OUT}/$env{OUT}"},
        {"name": "misc", "generator": "Ninja",
         "binaryDir": "${sourceParentDir}/${sourceDirName}-${generator}${dollar}"},
        {"name": "nodir"}, {"name": "odd", "binaryDir": "$vendor{x}"}])
    write(root, "cmake/more.json", configurePresets=[{"name": "inc", "binaryDir": "${fileDir}/b"}])
    write(root, "CMakeUserPresets.json", configurePresets=[{"name": "user", "inherits": "debug"}])
    assert preset_build_dir(root, "debug") == root / "build" / "debug"
    assert preset_build_dir(root, "user") == root / "build" / "user"
    assert preset_build_dir(root, "env") == root / "b" / "x-y" / "outer" / "outer"
    assert preset_build_dir(root, "misc") == root.parent / "proj-Ninja$"
    assert preset_build_dir(root, "inc") == root / "cmake" / "b"
    for name, text in [("nope", "available: debug, env, inc, misc, nodir, odd, user"),
                       ("base", "hidden"), ("nodir", "no binaryDir"), ("odd", "--build-dir")]:
        with pytest.raises(BuildError, match=text):
            preset_build_dir(root, name)


def test_missing_preset_files(root):
    with pytest.raises(BuildError, match="No CMakePresets.json"):
        preset_build_dir(root, "x")
    write(root, "CMakeUserPresets.json", include=["build/generators/CMakePresets.json"])
    with pytest.raises(BuildError, match="conan install"):
        preset_build_dir(root, "conan-default")
    (root / "CMakeUserPresets.json").write_text("{", encoding="utf-8")
    with pytest.raises(BuildError, match="CMakeUserPresets.json"):
        preset_build_dir(root, "x")


# -- Running CMake ----------------------------------------------------------- #
def fake_cmake(tmp_path, monkeypatch, body):
    script = tmp_path / "cmake.py"
    script.write_text(body, encoding="utf-8")
    monkeypatch.setattr(presets, "find_cmake", lambda: [sys.executable, str(script)])


def test_command_line(root, tmp_path, monkeypatch):
    write(root, "CMakePresets.json", configurePresets=[{"name": "p", "binaryDir": "b"}])
    fake_cmake(tmp_path, monkeypatch, "import os,sys\nprint(os.getcwd())\nprint(sys.argv[1:])\n")
    lines = []
    assert configure_preset(root, "p", lines.append) == root / "b"
    trace = root / "b" / "cmake-deps-trace.json"
    options = ["--preset", "p", "--trace-expand", "--trace-format=json-v1", f"--trace-redirect={trace}"]
    assert all(o in lines[0] for o in options)  # the command is announced first
    assert lines[1:] == [str(root), str(options)]
    assert (root / "b/.cmake/api/v1/query/client-cmake-deps/codemodel-v2").is_file()
    assert "--fresh" not in lines[0] and "-B" not in lines[0]


@pytest.mark.parametrize("message, hint", [
    ("Could not find toolchain file: generators/conan_toolchain.cmake", True), ("boom", False)])
def test_failed_configure(root, tmp_path, monkeypatch, message, hint):
    write(root, "CMakePresets.json", configurePresets=[{"name": "p", "binaryDir": "b"}])
    fake_cmake(tmp_path, monkeypatch, f"import sys\nprint({message!r})\nsys.exit(3)\n")
    with pytest.raises(BuildError, match="exit code 3") as info:
        configure_preset(root, "p", lambda line: None)
    assert ("conan install" in str(info.value)) == hint


def test_cmake_not_installed(root, monkeypatch):
    write(root, "CMakePresets.json", configurePresets=[{"name": "p", "binaryDir": "b"}])
    monkeypatch.setattr(shutil, "which", lambda name: None)
    with pytest.raises(BuildError, match="cmake was not found"):
        configure_preset(root, "p", lambda line: None)
    assert not (root / "b").exists()


# -- Real CMake -------------------------------------------------------------- #
# GitHub's runners have CMake, so a missing one must not go unnoticed there.
needs_cmake = pytest.mark.skipif(
    not shutil.which("cmake") and os.environ.get("GITHUB_ACTIONS") != "true",
    reason="cmake is not installed")


@needs_cmake
def test_real_cmake_end_to_end(project, tmp_path):
    """Uses the default generator, i.e. Visual Studio on the Windows CI runners."""
    root = project({
        "CMakeLists.txt": """
            cmake_minimum_required(VERSION 3.21)
            project(Demo C)
            function(demo_library name)
              add_library(${name} STATIC ${ARGN})
              target_link_libraries(${name} PUBLIC iface)
            endfunction()
            add_library(iface INTERFACE)
            target_include_directories(iface INTERFACE inc)
            file(GLOB SRC src/*.c)
            demo_library(wrapped ${SRC})
            if(WITH_EXTRA)
              add_library(extra STATIC src/a.c)
              target_link_libraries(wrapped PRIVATE extra)
            endif()
            target_link_libraries(wrapped PRIVATE $<$<CONFIG:Debug>:dbg_only>)
            add_library(dbg_only INTERFACE)
            target_compile_definitions(wrapped PRIVATE DEMO=1)
        """,
        "src/a.c": "int a(void) { return 0; }\n",
        "src/b.c": "int b(void) { return 0; }\n",
    })
    def preset(name, extra):
        return {"name": name, "binaryDir": "${sourceDir}/build/${presetName}",
                "cacheVariables": {"WITH_EXTRA": extra, "CMAKE_BUILD_TYPE": "Release"}}
    write(root, "CMakePresets.json", version=3,
          configurePresets=[preset("plain", "OFF"), preset("extra", "ON")])
    out = run(root, "--preset", "plain", "--preset", "extra", "--json", tmp_path / "x.json")
    assert "wrapped library:static" in out
    assert "extra library:static (private; if WITH_EXTRA; only in extra)" in out
    data = json.loads((tmp_path / "x.json").read_text(encoding="utf-8"))
    node, = [n for n in data["nodes"] if n["id"] == "wrapped"]
    for origin in ("trace", "fileapi"):
        assert {s["path"] for s in node["sources"] if s["origin"] == origin} == {"src/a.c", "src/b.c"}
    assert {i["path"] for i in node["include_dirs"] if i["origin"] == "fileapi"} == {"inc"}
    assert "DEMO=1" in {d["define"] for d in node["defines"]}
    edges = {(e["source"], e["target"]): e for e in data["edges"]}
    assert edges["wrapped", "iface"]["active_in"] == ["plain", "extra"]
    debug = edges["wrapped", "dbg_only"]["active_in"]
    multi = "Debug" in data["graph"]["configurations"][0]["configs"]
    if sys.platform == "win32":
        assert multi  # Visual Studio, not a single-configuration generator
        cache = (root / "build/plain/CMakeCache.txt").read_text(encoding="utf-8")
        assert "CMAKE_GENERATOR:INTERNAL=Visual Studio" in cache
    assert debug == (["plain/Debug", "extra/Debug"] if multi else [])
