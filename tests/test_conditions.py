"""Conditions on evidence: if() blocks, inherited conditions, generator expressions."""
from __future__ import annotations

import pytest

from cmake_deps_conditions import ConditionStack, expand_genex, join_terms, split_items


def conditions(an, u, v):
    return [e.condition for e in an.g.edges[u, v]["evidence"]]


def stack_text(*commands):
    stack = ConditionStack()
    for name, *args in commands:
        assert stack.feed(name, args)
    return join_terms(stack.terms)


# -- Condition text --------------------------------------------------------- #
@pytest.mark.parametrize("commands, expected", [
    ([("if", "WIN32")], "WIN32"),
    ([("if", "WIN32"), ("endif",)], ""),
    ([("if", "WIN32"), ("else",)], "NOT WIN32"),
    ([("if", "NOT", "WIN32"), ("else",)], "WIN32"),
    ([("if", "WIN32"), ("elseif", "APPLE")], "NOT WIN32 AND APPLE"),
    ([("if", "WIN32"), ("elseif", "APPLE"), ("else",)], "NOT WIN32 AND NOT APPLE"),
    ([("if", "A"), ("if", "B")], "A AND B"),
    ([("if", "A", "OR", "B")], "A OR B"),
    ([("if", "A", "OR", "B"), ("if", "C")], "(A OR B) AND C"),
    ([("if", "A", "OR", "B"), ("else",)], "NOT (A OR B)"),
    ([("if", "NOT", "(", "A", "OR", "B", ")"), ("else",)], "A OR B"),
    ([("if", "NOT", "A", "AND", "B"), ("else",)], "NOT (NOT A AND B)"),
    ([("if", "(", "A", "OR", "B", ")", "AND", "C")], "(A OR B) AND C"),
    ([("if", "(", "A", ")", "OR", "(", "B", ")")], "(A) OR (B)"),
    ([("if", "X", "STREQUAL", "a b")], 'X STREQUAL "a b"'),
    ([("if", "X", "STREQUAL", "")], 'X STREQUAL ""'),
    ([("if", "A"), ("if", "A")], "A"),
])
def test_condition_text(commands, expected):
    assert stack_text(*commands) == expected


def test_unbalanced_blocks_are_tolerated():
    stack = ConditionStack(("BASE",))
    for name in ("endif", "else", "elseif"):
        stack.feed(name, ["X"])
    assert stack.terms == ("BASE",)
    assert not stack.feed("set", ["X"])


# -- if() blocks ------------------------------------------------------------ #
def test_edges_carry_their_condition(analyze):
    an = analyze({"CMakeLists.txt": """
        target_link_libraries(a PUBLIC always)
        if(WIN32)
          target_link_libraries(a PUBLIC win)
          if(NOT MINGW)
            add_dependencies(a msvc)
          endif()
        elseif(APPLE)
          target_link_libraries(a PUBLIC mac)
        else()
          target_link_libraries(a PUBLIC other)
        endif()
        target_link_libraries(a PUBLIC after)
    """})
    assert {v: conditions(an, "a", v) for v in an.g.successors("a")} == {
        "always": [""], "win": ["WIN32"], "msvc": ["WIN32 AND NOT MINGW"],
        "mac": ["NOT WIN32 AND APPLE"], "other": ["NOT WIN32 AND NOT APPLE"], "after": [""]}


def test_condition_keeps_variable_names(analyze):
    an = analyze({"CMakeLists.txt": """
        set(MODE fast)
        if("${MODE}" STREQUAL "fast")
          target_link_libraries(a b)
        endif()
    """})
    assert conditions(an, "a", "b") == ["${MODE} STREQUAL fast"]


def test_conditions_are_inherited_by_nested_files(analyze):
    an = analyze({
        "CMakeLists.txt": """
            if(A)
              add_subdirectory(sub)
              include(mod.cmake)
              find_package(Foo)
            endif()
            target_link_libraries(x y)
        """,
        "sub/CMakeLists.txt": "if(B)\n add_library(s s.cpp)\nendif()\n",
        "mod.cmake": "find_package(Bar COMPONENTS Core)",
    })
    top = "CMakeLists.txt"
    assert conditions(an, top, "sub/CMakeLists.txt") == ["A"]
    assert conditions(an, top, "mod.cmake") == ["A"]
    assert conditions(an, top, "Foo") == ["A"]
    assert conditions(an, "sub/CMakeLists.txt", "s") == ["A AND B"]
    assert conditions(an, "mod.cmake", "Bar") == ["A"]
    assert conditions(an, "Bar", "Bar::Core") == ["A"]
    assert conditions(an, "x", "y") == [""]


def test_derived_component_edges_inherit_the_condition(analyze):
    an = analyze({"CMakeLists.txt": """
        find_package(Foo)
        if(A)
          target_link_libraries(x Foo::Bar)
        endif()
    """})
    assert conditions(an, "Foo", "Foo::Bar") == ["A"]


# -- Repeated inclusion ------------------------------------------------------ #
def test_second_inclusion_under_other_condition_is_kept(analyze):
    an = analyze({
        "CMakeLists.txt": """
            if(A)
              include(mod.cmake)
            endif()
            if(B)
              include(mod.cmake)
            endif()
        """,
        "mod.cmake": "target_link_libraries(x y)",
    })
    assert conditions(an, "x", "y") == ["A", "B"]


def test_narrower_inclusion_adds_nothing(analyze):
    an = analyze({
        "CMakeLists.txt": "include(mod.cmake)\nif(A)\n include(mod.cmake)\nendif()\n",
        "mod.cmake": "target_link_libraries(x y)",
    })
    assert conditions(an, "x", "y") == [""]
    assert conditions(an, "CMakeLists.txt", "mod.cmake") == ["", "A"]


def test_file_included_from_two_directories_resolves_paths_for_both(analyze):
    an = analyze({
        "CMakeLists.txt": "add_subdirectory(one)\nadd_subdirectory(two)\n",
        "one/CMakeLists.txt": "set(NAME one)\ninclude(../mod.cmake)\n",
        "two/CMakeLists.txt": "set(NAME two)\ninclude(../mod.cmake)\n",
        "mod.cmake": "add_library(${NAME} src.cpp)",
    })
    assert [s.path for s in an.g.nodes["one"]["sources"]] == ["one/src.cpp"]
    assert [s.path for s in an.g.nodes["two"]["sources"]] == ["two/src.cpp"]


def test_recursive_include_under_conditions_terminates(analyze):
    an = analyze({
        "CMakeLists.txt": "include(a.cmake)",
        "a.cmake": "if(X)\n include(b.cmake)\nendif()\n",
        "b.cmake": "if(Y)\n include(a.cmake)\nendif()\ntarget_link_libraries(x y)\n",
    })
    assert conditions(an, "x", "y") == ["X"]
    assert conditions(an, "b.cmake", "a.cmake") == ["X AND Y"]


def test_number_of_contexts_per_file_is_limited(analyze, monkeypatch):
    monkeypatch.setattr("cmake_deps.MAX_CONTEXTS_PER_FILE", 3)
    calls = "".join(f"if(C{i})\n include(mod.cmake)\nendif()\n" for i in range(5))
    an = analyze({"CMakeLists.txt": calls, "mod.cmake": "target_link_libraries(x y)"})
    assert conditions(an, "x", "y") == ["C0", "C1", "C2"]
    assert len(an.warnings) == 1 and an.warnings[0].startswith("mod.cmake: included in more than 3")


def test_warnings_are_not_repeated(analyze):
    an = analyze({
        "CMakeLists.txt": "if(A)\n include(m.cmake)\nelse()\n include(m.cmake)\nendif()\n",
        "m.cmake": "add_subdirectory(nope)",
    })
    assert an.warnings == ["m.cmake:1: add_subdirectory(nope) not found"]


def test_conditional_return_is_reported(analyze):
    an = analyze({"CMakeLists.txt": """
        if(NOT WIN32)
          return()
        endif()
        target_link_libraries(a b)
    """})
    assert an.warnings == ["CMakeLists.txt:2: return() if NOT WIN32: "
                           "conditions of later commands do not reflect this"]
    assert conditions(an, "a", "b") == [""]


# -- Conditional variable values --------------------------------------------- #
def test_list_items_remember_where_they_were_added(analyze):
    an = analyze({"CMakeLists.txt": """
        set(LIBS base)
        if(WIN32)
          list(APPEND LIBS win)
        else()
          set(LIBS ${LIBS} posix)
        endif()
        set(ALL ${LIBS} more)
        target_link_libraries(a PRIVATE ${ALL})
        target_link_libraries(b PRIVATE win ${LIBS})
    """})
    assert {v: conditions(an, "a", v) for v in an.g.successors("a")} == {
        "base": [""], "win": ["WIN32"], "posix": ["NOT WIN32"], "more": [""]}
    assert conditions(an, "b", "win") == [""]  # also named literally


def test_same_item_from_two_branches(analyze):
    an = analyze({"CMakeLists.txt": """
        if(A)
          list(APPEND LIBS x)
        endif()
        if(B)
          list(APPEND LIBS x)
        endif()
        target_link_libraries(a ${LIBS})
    """})
    assert conditions(an, "a", "x") == ["A", "B"]


def test_unconditional_set_clears_old_conditions(analyze):
    an = analyze({"CMakeLists.txt": """
        if(A)
          set(LIB x)
        endif()
        set(LIB x)
        target_link_libraries(a ${LIB})
    """})
    assert conditions(an, "a", "x") == [""]


def test_condition_of_a_name_part(analyze):
    an = analyze({"CMakeLists.txt": """
        if(A)
          set(SUFFIX _d)
        endif()
        target_link_libraries(a lib${SUFFIX})
    """})
    assert conditions(an, "a", "lib_d") == ["A"]


def test_conditional_value_from_subdirectory(analyze):
    an = analyze({
        "CMakeLists.txt": "add_subdirectory(sub)\ntarget_link_libraries(a ${LIB})\n",
        "sub/CMakeLists.txt": "if(A)\n set(LIB x PARENT_SCOPE)\nendif()\n",
    })
    assert conditions(an, "a", "x") == ["A"]


# -- Generator expressions --------------------------------------------------- #
@pytest.mark.parametrize("text, expected", [
    ("plain", [("plain", ())]),
    ("$<$<CONFIG:Debug>:x>", [("x", ("CONFIG:Debug",))]),
    ("$<$<CONFIG:Debug,Release>:x;y>", [("x", ("CONFIG:Debug,Release",)),
                                        ("y", ("CONFIG:Debug,Release",))]),
    ("$<$<PLATFORM_ID:Windows>:x>", [("x", ("PLATFORM_ID:Windows",))]),
    ("$<BUILD_INTERFACE:x>", [("x", ("BUILD_INTERFACE",))]),
    ("$<INSTALL_INTERFACE:x>", [("x", ("INSTALL_INTERFACE",))]),
    ("$<LINK_ONLY:x>", [("x", ("LINK_ONLY",))]),
    ("$<LINK_ONLY:$<$<CONFIG:Debug>:x>>", [("x", ("LINK_ONLY", "CONFIG:Debug"))]),
    ("$<$<CONFIG:Debug>:>", []),
    ("$<$<NOT:$<CONFIG:Debug>>:x>", None),
    ("$<$<BOOL:ON>:x>", None),
    ("$<TARGET_OBJECTS:x>", None),
    ("dir/$<CONFIG>/x", None),
    ("$<$<CONFIG:Debug>:x>.lib", None),
    ("$<$<CONFIG:Debug>:x", None),
])
def test_expand_genex(text, expected):
    assert expand_genex(text) == expected


def test_split_items_keeps_generator_expressions_together():
    assert split_items("a;$<$<CONFIG:Debug>:b;c>;;d") == ["a", "$<$<CONFIG:Debug>:b;c>", "d"]


def test_generator_expressions_become_conditional_edges(analyze):
    an = analyze({"CMakeLists.txt": """
        if(A)
          target_link_libraries(a PRIVATE $<$<CONFIG:Debug>:dbg;-lm>)
        endif()
        target_link_libraries(a INTERFACE $<$<BOOL:ON>:nope>)
        add_dependencies(a $<$<CONFIG:Debug>:order>)
    """})
    assert conditions(an, "a", "dbg") == ["A AND CONFIG:Debug"]
    assert conditions(an, "a", "order") == ["CONFIG:Debug"]
    assert set(an.g.successors("a")) == {"dbg", "order"}
    assert an.warnings == ["CMakeLists.txt:4: generator expression not evaluated: "
                           "$<$<BOOL:ON>:nope>"]


def test_debug_and_optimized_keywords_apply_to_the_next_item(analyze):
    an = analyze({"CMakeLists.txt": """
        set(LIBS debug d optimized o general g)
        target_link_libraries(a ${LIBS} rest)
    """})
    assert {v: conditions(an, "a", v) for v in an.g.successors("a")} == {
        "d": ["CONFIG:Debug"], "o": ["NOT CONFIG:Debug"], "g": [""], "rest": [""]}
