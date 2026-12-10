"""Specification of the CMake tokenizer (cmake-language(7)).

Each fixture in tests/fixtures/syntax/ covers one area of the language. The
expected results follow CMake's own rules, e.g. escape sequences are decoded
and single quotes have no special meaning.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from cmake_deps import CMakeSyntaxError, iter_commands, parse_commands

SYNTAX = Path(__file__).parent / "fixtures" / "syntax"


def commands(name: str):
    """(name, args, line) of every command in a syntax fixture."""
    return [(c.name, c.args, c.line) for c in iter_commands(SYNTAX / name)]


def parse(text: str):
    return [(c.name, c.args, c.line) for c in parse_commands(text)]


# -- Fixtures --------------------------------------------------------------- #
def test_basics():
    assert commands("basics.cmake") == [
        ("cmake_minimum_required", ["VERSION", "3.20"], 1),
        ("project", ["Demo", "VERSION", "1.2.3", "LANGUAGES", "CXX"], 2),  # lowercased
        ("add_library", ["core", "STATIC", "src/a.cpp", "src/b.cpp"], 3),  # multi-line, tab
        ("add_executable", ["app", "main.cpp"], 6),  # space before '('
        ("add_custom_target", ["only_name"], 7),
        ("enable_testing", [], 8),
        ("set", ["EMPTY", ""], 9),  # an empty quoted argument is kept
    ]


def test_comments():
    assert commands("comments.cmake") == [
        ("set", ["A", "x", "y", "z"], 5),
        ("set", ["B", "not # a comment"], 7),
        ("set", ["D", "end"], 9),
    ]


def test_quoted_arguments():
    assert commands("quoted.cmake") == [
        ("set", ["Q1", "plain text"], 1),
        ("set", ["Q2", 'escaped "quotes" and backslash \\'], 2),
        ("set", ["Q3", "tab\there\nnewline\rcr"], 3),
        ("set", ["Q4", "keeps list separator a\\;b and ; plain"], 4),  # \; stays escaped
        ("set", ["Q5", "dollar ${NOT_A_VAR} and ${A_VAR}"], 5),
        ("set", ["Q6", "line one\nline two"], 6),
        ("set", ["Q7", "continued line"], 8),  # backslash-newline continues the line
        ("set", ["Q8", "# not a comment ( not a paren )"], 10),
        ("set", ["Q9", ""], 11),
        ("message", ["STATUS", 'Install configuration: "${CMAKE_INSTALL_CONFIG_NAME}"'], 12),
        ("set", ["Q10", "after multi-line strings"], 13),
    ]


def test_bracket_arguments():
    assert commands("bracket.cmake") == [
        ("set", ["B1", "simple"], 1),
        ("set", ["B2", "contains ]] and ]=] inside"], 2),
        ("set", ["B3", 'first newline is dropped\nsecond "quoted" '
                       "${NOT_EXPANDED_BY_PARSER};semicolon"], 3),
        ("set", ["B4", ""], 6),
        ("set", ["B5", "after_bracket"], 7),
        ("file", ["WRITE", "out.txt", "a", "b"], 8),
    ]


def test_unquoted_arguments():
    assert commands("unquoted.cmake") == [
        ("target_link_libraries",
         ["app", "PRIVATE", "$<$<CONFIG:Debug>:dbg_lib>", "${LIBS}", "${PREFIX}_${SUFFIX}"], 1),
        ("target_compile_options", ["app", "PRIVATE", "-Wall", "-Wl,--as-needed"], 2),
        # Legacy quotes inside an unquoted argument are kept; "\ " is an escaped space.
        ("add_definitions", ['-DNAME="My App"', "-DPATH=a b"], 3),
        ("set", ["SINGLE", "'two", "words'"], 4),  # single quotes are not special
        ("set", ["ESC", "a\\;b", 'c"d', "e\\f"], 5),
        ("set", ["PATHS", "/usr/lib", "C:/Program Files/x", "item[1]"], 6),
        ("set", ["LIST", "a;b;c"], 7),  # lists are split later, not by the tokenizer
    ]


def test_parentheses_are_kept_as_arguments():
    assert commands("parens.cmake") == [
        ("if", ["(", "WIN32", "OR", "APPLE", ")", "AND", "NOT", "(", "MINGW", ")"], 1),
        ("set", ["X", "1"], 2),
        ("endif", [], 3),
        ("string", ["REGEX", "MATCH", "^([0-9]+)", "OUT", "${IN}"], 4),
        ("foreach", ["item", "IN", "ITEMS", "a", "b"], 5),
        ("endforeach", [], 6),
    ]


def test_function_and_macro_bodies_are_skipped():
    assert commands("blocks.cmake") == [
        ("my_add_library", ["core", "a.cpp"], 19),
        ("block", ["SCOPE_FOR", "VARIABLES"], 20),
        ("add_library", ["in_block", "STATIC", "z.cpp"], 21),
        ("endblock", [], 22),
        ("while", ["FALSE"], 23),
        ("add_library", ["in_while", "STATIC", "w.cpp"], 24),
        ("endwhile", [], 25),
    ]


# -- Files ------------------------------------------------------------------ #
def test_crlf_line_endings(tmp_path):
    path = tmp_path / "crlf.cmake"
    path.write_bytes(b'set(A x)\r\nset(B "a\r\nb")\r\nset(C [[\r\nc]])\r\n')
    assert [(c.name, c.args, c.line) for c in iter_commands(path)] == [
        ("set", ["A", "x"], 1),
        ("set", ["B", "a\nb"], 2),
        ("set", ["C", "c"], 4),
    ]


def test_invalid_utf8_is_tolerated(tmp_path):
    path = tmp_path / "latin1.cmake"
    path.write_bytes("# Autor: J\xfcrgen\nset(A x)\n".encode("latin-1"))
    assert [c.args for c in iter_commands(path)] == [["A", "x"]]


def test_commands_carry_their_file(tmp_path):
    path = tmp_path / "f.cmake"
    path.write_text("set(A x)")
    assert next(iter(iter_commands(path))).file == path


def test_empty_and_comment_only_input():
    assert parse("") == []
    assert parse("# only a comment\n\n#[[ and a bracket comment ]]\n") == []


def test_text_without_trailing_newline():
    assert parse("set(A x)") == [("set", ["A", "x"], 1)]


def test_comment_at_end_of_file_without_newline():
    assert parse("set(A x) # done") == [("set", ["A", "x"], 1)]


# -- Errors ----------------------------------------------------------------- #
@pytest.mark.parametrize("text, line, message", [
    ('set(A "unterminated)\n', 1, "unterminated quoted argument"),
    ("set(A x)\nset(B [[open\n", 2, "unterminated bracket argument"),
    ("#[[ open comment\nset(A x)\n", 1, "unterminated bracket comment"),
    ("add_library(x STATIC\n  a.cpp\n", 1, "missing ')'"),
    ("set(A b)\n@PLACEHOLDER@\n", 2, "unexpected character '@'"),
    ("set(A b))\n", 1, "unexpected character ')'"),
    ("set\n(A b)\n", 1, "expected '(' after 'set'"),
    ("set(A x\\", 1, "backslash at end of input"),
])
def test_syntax_errors(text, line, message):
    with pytest.raises(CMakeSyntaxError) as exc:
        parse(text)
    assert exc.value.line == line
    assert message in str(exc.value)
    assert str(exc.value).startswith(f"line {line}: ")
