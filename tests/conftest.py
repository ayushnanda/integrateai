"""Shared fixtures: the demo repository, its log and the real skills."""
from __future__ import annotations

from pathlib import Path

import pytest

from demo.scenarios import DEMO_SCENARIO, REPO_NAME, BuiltScenario, build
from incidentpilot.git_tools import GitRepository
from incidentpilot.settings import DEFAULT_SKILLS_DIR
from incidentpilot.skills import SkillRegistry


@pytest.fixture(scope="session")
def demo_build(tmp_path_factory) -> tuple[Path, list[BuiltScenario]]:
    repo_dir = tmp_path_factory.mktemp("repos") / REPO_NAME
    return repo_dir, build(repo_dir)


@pytest.fixture(scope="session")
def demo_repo(demo_build) -> GitRepository:
    return GitRepository(demo_build[0])


@pytest.fixture(scope="session")
def demo(demo_build) -> BuiltScenario:
    return next(b for b in demo_build[1] if b.scenario is DEMO_SCENARIO)


@pytest.fixture
def demo_log(tmp_path, demo) -> Path:
    path = tmp_path / "app.log"
    path.write_text(demo.log_text, encoding="utf-8")
    return path


@pytest.fixture(scope="session")
def skills() -> SkillRegistry:
    return SkillRegistry(DEFAULT_SKILLS_DIR, timeout_s=60)
