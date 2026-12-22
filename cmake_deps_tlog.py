"""
cmake_deps_tlog.py - Read the tracking logs that MSBuild writes during a build.

CL.read.*.tlog lists the files the compiler opened for each source file:
a line starting with '^' names the source, the following lines what was read.
MSBuild writes all paths in upper case.
"""
from __future__ import annotations

from pathlib import Path
from typing import Dict, Set, Tuple

from cmake_deps_includes import read_text
from cmake_deps_model import path_key

# (target, config) -> key of the source file -> files read, by key
Reads = Dict[Tuple[str, str], Dict[str, Dict[str, str]]]


def read_tlogs(build: Path) -> Reads:
    """Files read per target, configuration and source, from <target>.dir/<config>/."""
    out: Reads = {}
    for log in sorted(build.rglob("*.tlog/*.tlog")):
        name = log.name.lower()
        config_dir = log.parent.parent
        target_dir = config_dir.parent.name
        if not name.startswith("cl.") or ".read." not in name or not target_dir.endswith(".dir") \
                or "CMakeFiles" in log.relative_to(build).parts:
            continue
        sources = out.setdefault((target_dir[:-len(".dir")], config_dir.name), {})
        current: Set[str] = set()
        for line in read_text(log).splitlines():
            if line.startswith("^"):
                current = {path_key(Path(p)) for p in line[1:].split("|") if p}
                for key in current:
                    sources.setdefault(key, {})
            elif line:
                for key in current:
                    sources[key][path_key(Path(line))] = line
    return out
