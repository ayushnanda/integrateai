"""Agent skills: folders with a SKILL.md (YAML front matter + instructions) and optional scripts/.

The agent sees each skill's name and description up front, reads the full SKILL.md only when it decides to use
the skill (`load_skill`), and runs the skill's scripts through `run`. Scripts run as separate processes with:
  - no shell, a fixed interpreter and only scripts from the skill's own scripts/ folder;
  - a minimal environment (no API keys or other secrets of this process) plus the incident context;
  - a timeout and bounded output.
"""
from __future__ import annotations

import logging
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import yaml

from .errors import SkillError

log = logging.getLogger(__name__)

_FRONT_MATTER = re.compile(r"\A---\s*\n(?P<meta>.*?)\n---\s*\n(?P<body>.*)\Z", re.DOTALL)
_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
# Variables a Python subprocess needs to start on each platform; everything else is withheld.
_BASE_ENV_KEYS = ("PATH", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "TEMP", "TMP", "HOME", "USERPROFILE", "LANG", "LC_ALL")
MAX_ARGS, MAX_ARG_CHARS, MAX_OUTPUT_CHARS = 30, 4000, 50_000


@dataclass(frozen=True)
class Skill:
    name: str
    description: str
    path: Path
    instructions: str

    @property
    def scripts(self) -> list[str]:
        folder = self.path / "scripts"
        return sorted(p.name for p in folder.glob("*.py")) if folder.is_dir() else []


@dataclass(frozen=True)
class SkillRun:
    exit_code: int
    stdout: str
    stderr: str

    @property
    def ok(self) -> bool:
        return self.exit_code == 0


class SkillRegistry:
    def __init__(self, skills_dir: Path, timeout_s: int = 60):
        self.timeout_s = timeout_s
        self._skills = {s.name: s for s in (_load_skill(p.parent) for p in sorted(skills_dir.glob("*/SKILL.md")))}
        if not self._skills:
            raise SkillError(f"no skills found in {skills_dir}")
        log.debug("loaded skills: %s", ", ".join(self._skills))

    def __iter__(self):
        return iter(self._skills.values())

    def get(self, name: str) -> Skill:
        try:
            return self._skills[name]
        except KeyError:
            raise SkillError(f"unknown skill {name!r}; available: {', '.join(self._skills)}") from None

    def catalog(self) -> str:
        """The short list the agent sees before loading any skill."""
        return "\n".join(f"- {s.name}: {s.description}" for s in self)

    def run(self, skill_name: str, script: str, args: list[str], context: dict[str, str] | None = None) -> SkillRun:
        skill = self.get(skill_name)
        if script not in skill.scripts:
            raise SkillError(f"skill {skill_name!r} has no script {script!r}; scripts: {skill.scripts}")
        if not isinstance(args, list) or len(args) > MAX_ARGS or not all(isinstance(a, str) for a in args):
            raise SkillError(f"args must be a list of at most {MAX_ARGS} strings")
        if any(len(a) > MAX_ARG_CHARS for a in args):
            raise SkillError(f"each argument must be at most {MAX_ARG_CHARS} characters")

        env = {k: os.environ[k] for k in _BASE_ENV_KEYS if k in os.environ}
        env |= context or {}
        command = [sys.executable, "-I", "-X", "utf8", str(skill.path / "scripts" / script), *args]
        try:
            completed = subprocess.run(command, cwd=skill.path, env=env, capture_output=True, text=True,
                                       encoding="utf-8", errors="replace", timeout=self.timeout_s, check=False)
        except subprocess.TimeoutExpired as exc:
            raise SkillError(f"{skill_name}/{script} timed out after {self.timeout_s}s") from exc
        return SkillRun(completed.returncode, completed.stdout[:MAX_OUTPUT_CHARS], completed.stderr[:MAX_OUTPUT_CHARS])


def _load_skill(folder: Path) -> Skill:
    text = (folder / "SKILL.md").read_text(encoding="utf-8")
    match = _FRONT_MATTER.match(text)
    if match is None:
        raise SkillError(f"{folder / 'SKILL.md'} must start with YAML front matter between '---' lines")
    try:
        meta = yaml.safe_load(match["meta"]) or {}
    except yaml.YAMLError as exc:
        raise SkillError(f"{folder / 'SKILL.md'}: invalid front matter: {exc}") from exc
    name, description = str(meta.get("name", "")), str(meta.get("description", "")).strip()
    if not _NAME.match(name) or name != folder.name:
        raise SkillError(f"{folder / 'SKILL.md'}: 'name' must be lowercase-hyphenated and equal the folder name")
    if not description:
        raise SkillError(f"{folder / 'SKILL.md'}: 'description' is required")
    return Skill(name=name, description=description, path=folder.resolve(), instructions=match["body"].strip())
