"""Variable references: Scope.expand() follows CMake's single-pass evaluation."""
from __future__ import annotations

import pytest

from cmake_deps import Scope


@pytest.mark.parametrize("text, expected", [
    ("plain", "plain"),
    ("${A}", "1"),
    ("x${A}y${B}z", "x1y2z"),
    ("${UNDEFINED}", "${UNDEFINED}"),  # kept, so callers can skip unresolved names
    ("${NAME_${A}}", "one"),  # nested references are resolved from the inside out
    ("${${PTR}}", "1"),
    ("${NAME_${UNDEFINED}}", "${NAME_${UNDEFINED}}"),
    ("$<$<CONFIG:Debug>:${A}>", "$<$<CONFIG:Debug>:1>"),
    ("$ENV{HOME} } ${", "$ENV{HOME} } ${"),
    ("${unclosed ${A}", "${unclosed 1"),
    ("${EMPTY}", ""),
])
def test_expand(text, expected):
    scope = Scope({"A": "1", "B": "2", "PTR": "A", "NAME_1": "one", "EMPTY": ""})
    assert scope.expand(text) == expected


def test_values_are_not_expanded_again():
    # CMake evaluates references once, when the command runs.
    scope = Scope({"A": "${B}", "B": "late"})
    assert scope.expand("${A}") == "${B}"


def test_self_reference_of_undefined_variable_grows_linearly():
    # Regression: the value keeps the unresolved "${LIBS}". Expanding it again
    # inside its own value made the string explode and hung large projects.
    scope = Scope()
    for _ in range(4):
        scope.set("LIBS", scope.expand("${LIBS};a;b"))
    assert scope.vars["LIBS"] == "${LIBS}" + ";a;b" * 4


def test_accumulated_list_with_undefined_start(analyze):
    an = analyze({"CMakeLists.txt": """
        set(LIBS ${LIBS} one)
        set(LIBS ${LIBS} two)
        add_library(a STATIC a.cpp)
        target_link_libraries(a PRIVATE ${LIBS})
    """})
    assert set(an.g.successors("a")) == {"one", "two"}
