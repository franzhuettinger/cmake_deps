"""Low-level helpers: reading commands from CMake files and small parsers."""
from __future__ import annotations

import textwrap

import pytest

from cmake_deps import _keyword_value, _parse_cpm_uri, _split_list, iter_commands


def commands(tmp_path, text):
    path = tmp_path / "CMakeLists.txt"
    path.write_text(textwrap.dedent(text).lstrip())
    return list(iter_commands(path))


def test_command_names_are_lowercased_and_lines_recorded(tmp_path):
    cmds = commands(tmp_path, """
        PROJECT(Foo)

        Add_Library(foo STATIC a.cpp)
    """)
    assert [(c.name, c.line) for c in cmds] == [("project", 1), ("add_library", 3)]
    assert cmds[1].args == ["foo", "STATIC", "a.cpp"]


def test_quoted_and_bracket_arguments_are_unquoted(tmp_path):
    cmds = commands(tmp_path, """
        set(A "quoted value" [[bracket]] [==[deep]==] plain)
    """)
    assert cmds[0].args == ["A", "quoted value", "bracket", "deep", "plain"]


def test_comments_are_ignored(tmp_path):
    cmds = commands(tmp_path, """
        # a comment
        set(A x # trailing comment
            y)
        #[[ bracket
            comment ]]
    """)
    assert [c.args for c in cmds] == [["A", "x", "y"]]


def test_function_and_macro_bodies_are_skipped(tmp_path):
    cmds = commands(tmp_path, """
        function(my_add name)
          add_library(${name} STATIC x.cpp)
        endfunction()
        macro(my_macro)
          add_executable(inside main.cpp)
        endmacro()
        add_library(outside STATIC y.cpp)
    """)
    assert [c.name for c in cmds] == ["add_library"]
    assert cmds[0].args[0] == "outside"


def test_if_branches_are_all_visited(tmp_path):
    cmds = commands(tmp_path, """
        if(WIN32)
          add_library(win STATIC a.cpp)
        elseif(APPLE)
          add_library(mac STATIC a.cpp)
        else()
          add_library(other STATIC a.cpp)
        endif()
    """)
    names = [c.args[0] for c in cmds if c.name == "add_library"]
    assert names == ["win", "mac", "other"]


@pytest.mark.parametrize("uri, expected", [
    ("gh:fmtlib/fmt@10.0.0", ("fmt", "10.0.0")),
    ("gh:fmtlib/fmt#v10", ("fmt", "v10")),
    ("gh:fmtlib/fmt@10.0.0#v10", ("fmt", "10.0.0")),
    ("gitlab:group/proj", ("proj", "")),
    ("https://github.com/nlohmann/json.git", ("json", "")),
    ("git@github.com:catchorg/Catch2.git", ("Catch2", "")),
    ("catchorg/Catch2", ("Catch2", "")),
])
def test_parse_cpm_uri(uri, expected):
    assert _parse_cpm_uri(uri) == expected


def test_split_list_flattens_cmake_lists():
    assert _split_list(["a;b", "c", "", "d;;e"]) == ["a", "b", "c", "d", "e"]


def test_keyword_value():
    args = ["NAME", "fmt", "VERSION"]
    assert _keyword_value(args, "NAME") == "fmt"
    assert _keyword_value(args, "VERSION") == ""  # keyword without value
    assert _keyword_value(args, "GIT_TAG") == ""  # missing keyword
