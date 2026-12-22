"""Source files and include directories recorded on targets."""
from __future__ import annotations

import json

from test_cli import html_data, run


def rows(an, target, key="sources"):
    return [(e.path, e.visibility, e.condition) for e in an.g.nodes[target].get(key, ())]


def test_sources_of_libraries_and_executables(analyze):
    an = analyze({
        "CMakeLists.txt": "add_subdirectory(lib)",
        "lib/CMakeLists.txt": """
            set(SRC b.cpp)
            if(WIN32)
              list(APPEND SRC win.cpp)
            endif()
            add_library(a STATIC EXCLUDE_FROM_ALL a.cpp ../shared/s.cpp ${SRC})
            add_executable(app WIN32 MACOSX_BUNDLE ${CMAKE_CURRENT_SOURCE_DIR}/main.cpp)
            add_custom_target(docs COMMAND doxygen x.cfg SOURCES readme.txt)
            add_library(Demo::a ALIAS a)
            add_library(ext SHARED IMPORTED)
            add_library(hdr INTERFACE)
        """})
    assert rows(an, "a") == [("lib/a.cpp", "PRIVATE", ""), ("shared/s.cpp", "PRIVATE", ""),
                             ("lib/b.cpp", "PRIVATE", ""), ("lib/win.cpp", "PRIVATE", "WIN32")]
    assert rows(an, "app") == [("lib/main.cpp", "PRIVATE", "")]
    assert rows(an, "docs") == [("lib/readme.txt", "PRIVATE", "")]
    assert rows(an, "Demo::a") == rows(an, "ext") == rows(an, "hdr") == []
    entry = an.g.nodes["a"]["sources"][0]
    assert (entry.file, entry.line, entry.origin, entry.resolved) == \
        ("lib/CMakeLists.txt", 5, "static", True)


def test_target_sources(analyze):
    an = analyze({"CMakeLists.txt": """
        add_library(a)
        if(UNIX)
          target_sources(a PRIVATE x.cpp y.cpp PUBLIC $<$<CONFIG:Debug>:d.cpp>)
        endif()
    """})
    assert rows(an, "a") == [("x.cpp", "PRIVATE", "UNIX"), ("y.cpp", "PRIVATE", "UNIX"),
                             ("d.cpp", "PUBLIC", "UNIX AND CONFIG:Debug")]


def test_target_sources_file_set(analyze):
    an = analyze({"CMakeLists.txt": """
        add_library(a)
        target_sources(a
          PRIVATE a.cpp
          PUBLIC FILE_SET HEADERS BASE_DIRS include FILES include/a.h include/b.h
          PUBLIC FILE_SET api TYPE HEADERS FILES api.h
          PRIVATE FILE_SET mods TYPE CXX_MODULES FILES m.cppm
          PRIVATE late.cpp)
        target_sources(a PUBLIC FILE_SET HEADERS FILES include/c.h)
    """})
    assert [(e.path, e.visibility, e.file_set) for e in an.g.nodes["a"]["sources"]] == [
        ("a.cpp", "PRIVATE", ""),
        ("include/a.h", "PUBLIC", "HEADERS"), ("include/b.h", "PUBLIC", "HEADERS"),
        ("api.h", "PUBLIC", "api"), ("m.cppm", "PRIVATE", "mods"),
        ("late.cpp", "PRIVATE", ""), ("include/c.h", "PUBLIC", "HEADERS")]
    # Header sets add their base directories (default: the source directory).
    assert rows(an, "a", "include_dirs") == [("include", "PUBLIC", ""), (".", "PUBLIC", "")]


def test_target_include_directories(analyze):
    an = analyze({"CMakeLists.txt": """
        add_library(a a.cpp)
        target_include_directories(a SYSTEM PUBLIC
          $<BUILD_INTERFACE:${CMAKE_CURRENT_SOURCE_DIR}/include> $<INSTALL_INTERFACE:include>
          PRIVATE src)
        if(WIN32)
          target_include_directories(a BEFORE PRIVATE first second)
        endif()
    """})
    assert rows(an, "a", "include_dirs") == [
        ("first", "PRIVATE", "WIN32"), ("second", "PRIVATE", "WIN32"),
        ("include", "PUBLIC", "BUILD_INTERFACE"), ("src", "PRIVATE", "")]


def test_unresolved_entries_are_marked(analyze):
    an = analyze({"CMakeLists.txt": """
        file(GLOB SRC *.cpp)
        add_library(a ${SRC} $<TARGET_OBJECTS:o>)
        target_include_directories(a PUBLIC ${GEN_DIR}/inc)
        target_sources(${UNKNOWN} PRIVATE x.cpp)
        target_include_directories(${UNKNOWN} PRIVATE x)
    """})
    node = an.g.nodes["a"]
    assert [(e.path, e.resolved) for e in node["sources"]] == [
        ("${SRC}", False), ("$<TARGET_OBJECTS:o>", False)]
    assert [(e.path, e.resolved) for e in node["include_dirs"]] == [("${GEN_DIR}/inc", False)]
    assert "${UNKNOWN}" not in an.g


def test_target_known_only_from_target_sources(analyze):
    an = analyze({"CMakeLists.txt": "target_sources(a PRIVATE x.cpp)\nadd_library(a y.cpp)\n"})
    assert [r[0] for r in rows(an, "a")] == ["x.cpp", "y.cpp"]
    assert an.g.nodes["a"]["kind"].value == "target"


def test_exports_handle_sources(project, tmp_path):
    root = project({"CMakeLists.txt": """
        add_library(a a.cpp)
        target_include_directories(a PUBLIC include)
    """})
    run(root, "-q", "--json", tmp_path / "d.json", "--dot", tmp_path / "d.dot",
        "--html", tmp_path / "d.html")
    data = json.loads((tmp_path / "d.json").read_text(encoding="utf-8"))
    node, = [n for n in data["nodes"] if n["id"] == "a"]
    assert node["sources"] == [{
        "path": "a.cpp", "visibility": "PRIVATE", "file": "CMakeLists.txt", "line": 1,
        "condition": "", "preset": "", "config": "", "origin": "static",
        "file_set": "", "resolved": True}]
    assert node["include_dirs"][0]["path"] == "include"
    assert "PathEntry" not in (tmp_path / "d.dot").read_text(encoding="utf-8")
    assert html_data(tmp_path / "d.html")
