"""
cmake_deps_sources.py - Read source files from the arguments of target commands.

The functions take flat argument lists (';'-lists already split) without the
target name. They only sort arguments; paths are resolved by the analyzer.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Sequence

_LIBRARY_OPTIONS = frozenset({"STATIC", "SHARED", "MODULE", "OBJECT", "INTERFACE",
                              "EXCLUDE_FROM_ALL"})
_EXECUTABLE_OPTIONS = frozenset({"WIN32", "MACOSX_BUNDLE", "EXCLUDE_FROM_ALL"})
_CUSTOM_TARGET_KEYWORDS = frozenset({
    "COMMAND", "DEPENDS", "BYPRODUCTS", "WORKING_DIRECTORY", "COMMENT", "JOB_POOL",
    "JOB_SERVER_AWARE", "VERBATIM", "USES_TERMINAL", "COMMAND_EXPAND_LISTS", "SOURCES"})
VISIBILITIES = frozenset({"PUBLIC", "PRIVATE", "INTERFACE"})


@dataclass
class SourceGroup:
    """Files that share visibility and file set."""
    visibility: str
    file_set: str = ""
    set_type: str = ""  # HEADERS or CXX_MODULES
    base_dirs: List[str] = field(default_factory=list)
    files: List[str] = field(default_factory=list)


def definition_sources(args: Sequence[str], ttype: str) -> List[str]:
    """Sources named in add_library(), add_executable() or add_custom_target()."""
    if "IMPORTED" in args or "ALIAS" in args:
        return []
    if ttype == "custom":
        out, collecting = [], False
        for arg in args:
            if arg in _CUSTOM_TARGET_KEYWORDS:
                collecting = arg == "SOURCES"
            elif collecting:
                out.append(arg)
        return out
    options = _LIBRARY_OPTIONS if ttype == "library" else _EXECUTABLE_OPTIONS
    start = 0
    while start < len(args) and args[start] in options:
        start += 1
    return list(args[start:])


def target_sources_groups(args: Sequence[str]) -> List[SourceGroup]:
    """Groups of a target_sources() call in order of appearance."""
    groups: List[SourceGroup] = []
    visibility, keyword = "PRIVATE", ""  # keyword: the file set option being read
    for arg in args:
        if arg in VISIBILITIES:
            visibility, keyword = arg, ""
            groups.append(SourceGroup(visibility))
        elif arg == "FILE_SET":
            keyword = arg
            groups.append(SourceGroup(visibility))
        elif keyword and arg in ("TYPE", "BASE_DIRS", "FILES"):
            keyword = arg
        elif keyword == "FILE_SET":
            groups[-1].file_set = groups[-1].set_type = arg
        elif keyword == "TYPE":
            groups[-1].set_type = arg
        elif keyword == "BASE_DIRS":
            groups[-1].base_dirs.append(arg)
        else:
            if not groups:
                groups.append(SourceGroup(visibility))
            groups[-1].files.append(arg)
    return [g for g in groups if g.files or g.file_set]
