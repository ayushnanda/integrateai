import json

import pytest

from incidentpilot.errors import SkillError
from incidentpilot.skills import SkillRegistry


def test_real_skills_are_discovered(skills):
    assert {s.name for s in skills} == {"log-analyzer", "db-query"}
    assert skills.get("log-analyzer").scripts == ["analyze_logs.py"]
    assert "log-analyzer:" in skills.catalog()
    assert "## " in skills.get("db-query").instructions  # the SKILL.md body, without front matter


def test_run_passes_context_and_withholds_secrets(skills, demo_log, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-secret")
    run = skills.run("log-analyzer", "analyze_logs.py", ["analyze", "--top", "1"],
                     {"INCIDENTPILOT_LOG_FILE": str(demo_log)})
    assert run.ok, run.stderr
    assert json.loads(run.stdout)["error_groups"][0]["count"] > 0


def test_child_environment_is_minimal(tmp_path, monkeypatch):
    skill = tmp_path / "env-dump"
    (skill / "scripts").mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nname: env-dump\ndescription: test\n---\nbody\n", encoding="utf-8")
    (skill / "scripts" / "dump.py").write_text("import json, os\nprint(json.dumps(dict(os.environ)))\n",
                                               encoding="utf-8")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-secret")
    monkeypatch.setenv("SMTP_PASSWORD", "hunter2")
    run = SkillRegistry(tmp_path).run("env-dump", "dump.py", [], {"INCIDENTPILOT_LOG_FILE": "x"})
    env = json.loads(run.stdout)
    assert env["INCIDENTPILOT_LOG_FILE"] == "x"
    assert "ANTHROPIC_API_KEY" not in env and "SMTP_PASSWORD" not in env


@pytest.mark.parametrize(("script", "args"), [
    ("../../evil.py", []), ("query_db.py", []), ("analyze_logs.py", ["x"] * 31), ("analyze_logs.py", ["x" * 5000]),
    ("analyze_logs.py", "analyze"),
])
def test_run_rejects_bad_scripts_and_args(skills, script, args):
    with pytest.raises(SkillError):
        skills.run("log-analyzer", script, args)


def test_unknown_skill(skills):
    with pytest.raises(SkillError, match="unknown skill"):
        skills.get("shell")


@pytest.mark.parametrize("skill_md", [
    "no front matter", "---\nname: other\ndescription: x\n---\nbody", "---\nname: bad\n---\nbody",
])
def test_invalid_skill_definitions(tmp_path, skill_md):
    folder = tmp_path / "bad"
    folder.mkdir()
    (folder / "SKILL.md").write_text(skill_md, encoding="utf-8")
    with pytest.raises(SkillError):
        SkillRegistry(tmp_path)


def test_timeout(tmp_path):
    skill = tmp_path / "slow"
    (skill / "scripts").mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nname: slow\ndescription: test\n---\n", encoding="utf-8")
    (skill / "scripts" / "sleep.py").write_text("import time\ntime.sleep(10)\n", encoding="utf-8")
    with pytest.raises(SkillError, match="timed out"):
        SkillRegistry(tmp_path, timeout_s=1).run("slow", "sleep.py", [])
