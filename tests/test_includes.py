"""The include scanner: which #include lines a C/C++ file has and when they apply."""
from __future__ import annotations

import textwrap

import pytest

from cmake_deps_includes import read_text, scan_includes


def scan(text):
    return [(i.name, i.line, i.condition) for i in scan_includes(textwrap.dedent(text).lstrip("\n"))]


def test_forms():
    found = scan_includes('#include "a.h"\n#include <b/c.hpp>\n  #  include\t"d.h" // x\n'
                          '#import "e.h"\n#include_next <f.h>\n#include CONFIG_H\n#include"g.h"\n')
    assert [(i.name, i.quoted, i.macro) for i in found] == [
        ("a.h", True, False), ("b/c.hpp", False, False), ("d.h", True, False), ("e.h", True, False),
        ("f.h", False, False), ("CONFIG_H", False, True), ("g.h", True, False)]


def test_comments_and_strings_are_skipped():
    assert scan(r'''
        // #include "no1.h"
        /* #include "no2.h"
        #include "no3.h" */ #include "yes1.h"
        const char* s = "/*";
        #include "yes2.h"
        const char* t = "*/ \" // ";
        const char* r = R"x(
        #include "no4.h"
        )" )x";
        char c = '"';
        int n = 1'000'000; char d = L'\'';
        #include "yes3.h" /* tail */
        #include <sys//odd.h>
        ''') == [("yes1.h", 3, ""), ("yes2.h", 5, ""), ("yes3.h", 12, ""), ("sys//odd.h", 13, "")]


def test_line_continuations_keep_line_numbers():
    text = '#define X \\\n  1\n#inc\\\nlude "a.h"\n// comment \\\n#include "no.h"\n#include "b.h"\n'
    assert [(i.name, i.line) for i in scan_includes(text)] == [("a.h", 3), ("b.h", 7)]
    assert [(i.name, i.line) for i in scan_includes(text.replace("\n", "\r\n"))] == \
        [("a.h", 3), ("b.h", 7)]


def test_conditions():
    assert scan('''
        #ifdef _WIN32
        #include "w.h"
        #if A > 1 && defined(B)
        #include "ab.h"
        #endif
        #elif defined(__APPLE__)
        #include "m.h"
        #else
        #include "o.h"
        #endif
        #ifndef X
        #include "x.h"
        #else
        #include "y.h"
        #endif
        #include "z.h"
        ''') == [
        ("w.h", 2, "defined(_WIN32)"),
        ("ab.h", 4, "defined(_WIN32) && (A > 1 && defined(B))"),
        ("m.h", 7, "!defined(_WIN32) && defined(__APPLE__)"),
        ("o.h", 9, "!defined(_WIN32) && !defined(__APPLE__)"),
        ("x.h", 12, "!defined(X)"), ("y.h", 14, "defined(X)"), ("z.h", 16, "")]


@pytest.mark.parametrize("guard", ["#ifndef A_H\n#define A_H\n", "#if !defined(A_H)\n#define A_H 1\n",
                                   "// c\n#if !defined A_H\n\n# define A_H\n"])
def test_include_guard_is_no_condition(guard):
    assert [i.condition for i in scan_includes(guard + '#include "a.h"\n#endif\n')] == [""]


def test_disabled_code_is_skipped():
    assert scan('#if 0\n#include "no.h"\n#else\n#include "yes.h"\n#endif\n') == [("yes.h", 4, "")]


def test_unbalanced_conditionals_are_tolerated():
    assert scan('#endif\n#else\n#elif X\n#include "a.h"\n') == [("a.h", 4, "")]


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "utf-16"])
def test_encodings(tmp_path, encoding):
    path = tmp_path / "a.h"
    path.write_text('#include "ä.h"\n', encoding=encoding)
    assert [i.name for i in scan_includes(read_text(path))] == ["ä.h"]
