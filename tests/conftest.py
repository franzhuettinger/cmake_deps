"""Shared fixtures: build throwaway CMake projects and analyze them."""
from __future__ import annotations

import os
import textwrap
from pathlib import Path
from typing import Callable, Dict

import pytest
from rich.console import Console

import cmake_deps
from cmake_deps import Analyzer

ProjectFiles = Dict[str, str]


def pytest_runtest_logreport(report):
    """Show failed tests as annotations in the pull request when run by GitHub Actions."""
    if report.failed and os.environ.get("GITHUB_ACTIONS") == "true":
        text = str(report.longrepr)[-3000:]
        text = text.replace("%", "%25").replace("\r", "").replace("\n", "%0A")
        file, line, name = report.location
        file = file.replace("\\", "/")
        print(f"\n::error file={file},line={(line or 0) + 1},title={name}::{text}")


def write_project(root: Path, files: ProjectFiles) -> Path:
    """Write `files` (relative path -> CMake source) below `root`."""
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(text).lstrip(), encoding="utf-8")
    return root


@pytest.fixture
def project(tmp_path: Path) -> Callable[..., Path]:
    """Factory: project({"CMakeLists.txt": "..."}) -> project root directory."""
    def make(files: ProjectFiles) -> Path:
        return write_project(tmp_path / "proj", files)
    return make


@pytest.fixture
def analyze(project) -> Callable[..., Analyzer]:
    """Factory: analyze({"CMakeLists.txt": "..."}) -> finished Analyzer."""
    def run(files: ProjectFiles, module_paths=None) -> Analyzer:
        return Analyzer(project(files), module_paths).run()
    return run


@pytest.fixture(autouse=True)
def plain_console(monkeypatch):
    """Wide, colorless console so CLI output is stable and easy to assert on."""
    monkeypatch.setattr(cmake_deps, "console",
                        Console(width=200, color_system=None, highlight=False))


SAMPLE: ProjectFiles = {
    "CMakeLists.txt": """
        cmake_minimum_required(VERSION 3.20)
        project(Sample)
        find_package(ZLIB REQUIRED)
        find_package(Qt6 6.5 REQUIRED COMPONENTS Core Widgets)
        add_subdirectory(core)
        add_subdirectory(app)
    """,
    "core/CMakeLists.txt": """
        add_library(core STATIC core.cpp)
        add_library(Sample::core ALIAS core)
        target_link_libraries(core PUBLIC Qt6::Core PRIVATE ZLIB::ZLIB)
    """,
    "app/CMakeLists.txt": """
        add_executable(app main.cpp)
        target_link_libraries(app PRIVATE Sample::core Qt6::Widgets m)
    """,
}


@pytest.fixture
def sample_dir(project) -> Path:
    """A small project: app -> Sample::core -> core -> Qt6::Core, ZLIB::ZLIB."""
    return project(SAMPLE)
