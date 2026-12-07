"""Measure how often IncidentPilot finds the culprit commit on the 10 demo incidents; writes eval/results.md.

    python -m eval.run --mode baseline   # no LLM: stack-trace files + recency heuristic (free, deterministic)
    python -m eval.run --mode agent      # the full agent with the LLM chosen by LLM_PROVIDER (costs tokens)
"""
from __future__ import annotations

import argparse
import importlib.util
import statistics
import sys
import tempfile
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from types import ModuleType

from demo.scenarios import REPO_NAME, BuiltScenario, build
from incidentpilot.agent import IncidentAgent, IncidentContext
from incidentpilot.git_tools import GitRepository, heuristic_suspects
from incidentpilot.llm import LLMClient
from incidentpilot.settings import DEFAULT_SKILLS_DIR, Settings
from incidentpilot.skills import SkillRegistry

EVAL_DIR = Path(__file__).parent


@dataclass
class Result:
    scenario: str
    top1: bool
    top3: bool
    file_ok: bool
    seconds: float
    tokens: int = 0
    error: str = ""


def load_log_analyzer() -> ModuleType:
    """The log-analyzer skill's script, imported as a module (it is a standalone script, not a package)."""
    path = DEFAULT_SKILLS_DIR / "log-analyzer" / "scripts" / "analyze_logs.py"
    spec = importlib.util.spec_from_file_location("analyze_logs", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses resolve their module by name
    spec.loader.exec_module(module)
    return module


def evaluate(mode: str, workdir: Path, llm: LLMClient | None = None, settings: Settings | None = None) -> list[Result]:
    repo_dir = workdir / REPO_NAME
    built = build(repo_dir)
    repo = GitRepository(repo_dir)
    analyzer = load_log_analyzer()
    agent = None
    if mode == "agent":
        settings = settings or Settings.from_env()
        agent = IncidentAgent(llm, SkillRegistry(settings.skills_dir, settings.skill_timeout_s), settings.max_tool_calls,
                              settings.lookback_days)

    results = []
    for b in built:
        log_file = workdir / f"{b.scenario.key}.log"
        log_file.write_text(b.log_text, encoding="utf-8")
        started = time.monotonic()
        try:
            if agent is None:
                _, groups = analyzer.analyze(log_file, b.window_from, b.window_to)
                top = groups[0]
                ranked = heuristic_suspects(repo, top.files_in_trace, top.first_seen)
                ids, root_file, tokens = [c.id for c in ranked], top.files_in_trace[0], 0
            else:
                context = IncidentContext(title=b.scenario.key, service=REPO_NAME, log_file=log_file, repo=repo,
                                          window_start=b.window_from, window_end=b.window_to)
                investigation = agent.investigate(context)
                ids = [c.id for c in investigation.suspects]
                root_file = investigation.rca.root_cause_file
                tokens = investigation.usage.input_tokens + investigation.usage.output_tokens
            results.append(score(b, ids, root_file, time.monotonic() - started, tokens))
        except Exception as exc:  # a failed investigation counts as a miss
            results.append(Result(b.scenario.key, False, False, False, time.monotonic() - started,
                                  error=f"{type(exc).__name__}: {exc}"[:150]))
    return results


def score(b: BuiltScenario, ids: list[str], root_file: str, seconds: float, tokens: int) -> Result:
    same_file = PurePosixPath(root_file.replace("\\", "/")).name == PurePosixPath(b.scenario.path).name
    return Result(b.scenario.key, ids[:1] == [b.bug_commit], b.bug_commit in ids[:3], same_file, seconds, tokens)


def to_markdown(title: str, results: list[Result]) -> str:
    def pct(attr: str) -> str:
        return f"{sum(getattr(r, attr) for r in results) / len(results):.0%}"

    def yes(flag: bool) -> str:
        return "yes" if flag else "no"

    lines = [f"## {title}", "", f"_Run {datetime.now(UTC):%Y-%m-%d %H:%M} UTC, {len(results)} incidents._", "",
             "| Metric | Value |", "|---|---|",
             f"| Culprit commit ranked #1 | {pct('top1')} |", f"| Culprit commit in top 3 | {pct('top3')} |",
             f"| Root-cause file correct | {pct('file_ok')} |",
             f"| Average time per incident | {statistics.mean(r.seconds for r in results):.1f} s |",
             f"| Average tokens per incident | {statistics.mean(r.tokens for r in results):,.0f} |", "",
             "| Incident | #1 | Top 3 | File | Time | Error |", "|---|---|---|---|---|---|"]
    lines += [f"| {r.scenario} | {yes(r.top1)} | {yes(r.top3)} | {yes(r.file_ok)} | {r.seconds:.1f} s | {r.error} |"
              for r in results]
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--mode", choices=["baseline", "agent"], default="baseline")
    args = parser.parse_args()

    llm, settings, title = None, None, "Baseline (no LLM)"
    if args.mode == "agent":
        from incidentpilot.llm import create_llm
        settings = Settings.from_env()
        llm = create_llm(settings)
        title = f"Agent ({llm.provider} `{llm.model}`)"
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        section = to_markdown(title, evaluate(args.mode, Path(tmp), llm, settings))
    print(section)
    write_results(EVAL_DIR / "results.md", section)


def write_results(path: Path, section: str) -> None:
    """Keep one section per mode in results.md: replace this run's section, keep the other one."""
    mode = section.removeprefix("## ").split(" ", 1)[0]  # "Baseline" or "Agent"
    sections = [section.removeprefix("## ")]
    if path.exists():
        previous = path.read_text(encoding="utf-8").split("\n## ")[1:]
        sections += [s for s in previous if s.split(" ", 1)[0] != mode]
    sections.sort(key=lambda s: not s.startswith("Baseline"))
    path.write_text(
        "# IncidentPilot evaluation\n\n10 seeded incidents in `demo-orders-service`, each with a known culprit commit. "
        "Six have a harmless later commit to the same file, so picking the newest commit is not enough.\n\n"
        + "\n".join(f"## {s.rstrip()}\n" for s in sections), encoding="utf-8")


if __name__ == "__main__":
    main()
