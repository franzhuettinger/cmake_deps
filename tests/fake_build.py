"""Write build directories as CMake would: cache, File API reply and trace."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Dict, List, Sequence, Tuple

CMAKE_ROOT = "/opt/fake-cmake/share"


class FakeBuild:
    """Builds a trace command by command; `depth` is CMake's global_frame."""

    def __init__(self, root: Path, name: str = "build", configs: Sequence[str] = ("Debug", "Release"),
                 system: str = "Linux"):
        self.root = root
        self.dir = root / name
        self.dir.mkdir(parents=True, exist_ok=True)
        self.configs = list(configs)
        self.lines: List[dict] = [{"version": {"major": 1, "minor": 2}}]
        multi = len(self.configs) > 1
        (self.dir / "CMakeCache.txt").write_text(
            f"CMAKE_HOME_DIRECTORY:INTERNAL={root.as_posix()}\n"
            f"CMAKE_CACHEFILE_DIR:INTERNAL={self.dir.as_posix()}\n"
            + (f"CMAKE_CONFIGURATION_TYPES:STRING={';'.join(self.configs)}\n" if multi else
               f"CMAKE_BUILD_TYPE:STRING={''.join(self.configs)}\n"), encoding="utf-8")
        self.call("project", "Demo", file="CMakeLists.txt", line=1)
        info = self.dir / "CMakeFiles" / "3.29.6" / "CMakeSystem.cmake"
        info.parent.mkdir(parents=True)
        info.write_text(f'set(CMAKE_SYSTEM_NAME "{system}")\n', encoding="utf-8")

    def call(self, cmd: str, *args: str, file="CMakeLists.txt", line: int = 1, depth: int = 1,
             frame: int = 0) -> None:
        path = Path(file)
        text = path.as_posix() if path.is_absolute() or str(file).startswith("/") \
            else (self.root / path).as_posix()
        if not frame:
            frame = 1 if path.name == "CMakeLists.txt" else depth
        self.lines.append({"args": list(args), "cmd": cmd, "file": text, "line": line,
                           "frame": frame, "global_frame": depth, "time": 1.0})

    def write_trace(self) -> Path:
        path = self.dir / "cmake-deps-trace.json"
        path.write_text("".join(json.dumps(x) + "\n" for x in self.lines), encoding="utf-8")
        return self.dir

    def write_reply(self, targets: Dict[str, Dict[str, dict]]) -> Path:
        """`targets`: target name -> config -> partial File API target object."""
        reply = self.dir / ".cmake" / "api" / "v1" / "reply"
        reply.mkdir(parents=True)
        configurations = []
        for config in self.configs:
            refs = []
            for name, per_config in targets.items():
                if config not in per_config:
                    continue
                file = f"target-{name}-{config}.json"
                data = {"name": name, "type": "STATIC_LIBRARY",
                        "paths": {"source": ".", "build": "."}, **per_config[config]}
                (reply / file).write_text(json.dumps(data), encoding="utf-8")
                refs.append({"name": name, "jsonFile": file})
            configurations.append({"name": config, "targets": refs})
        (reply / "codemodel-v2-x.json").write_text(json.dumps({
            "paths": {"source": self.root.as_posix(), "build": self.dir.as_posix()},
            "configurations": configurations}), encoding="utf-8")
        for stamp, version in (("2020", 1), ("2024", 2)):  # only the newest index counts
            (reply / f"index-{stamp}.json").write_text(json.dumps({
                "cmake": {"paths": {"root": CMAKE_ROOT}},
                "objects": [{"kind": "codemodel", "version": {"major": version, "minor": 7},
                             "jsonFile": "codemodel-v2-x.json"}]}), encoding="utf-8")
        return self.dir


def compile_group(includes: Sequence[str] = (), defines: Sequence[str] = ()) -> dict:
    return {"includes": [{"path": p} for p in includes],
            "defines": [{"define": d} for d in defines]}


def backtrace(file: str, line: int) -> Tuple[dict, int]:
    """A one-command backtrace graph and the index of its node."""
    return {"commands": ["add_library"], "files": [file],
            "nodes": [{"file": 0}, {"file": 0, "line": line, "command": 0, "parent": 0}]}, 1
