"""Measure how often IncidentPilot finds the culprit on the 10 demo incidents; writes eval/results.md.

    python -m eval.run --mode baseline   # no LLM: newest-commit-touching-the-trace heuristic (free)
    python -m eval.run --mode agent      # the full agent (calls the Claude API, costs tokens)
"""
import argparse
import statistics
import tempfile
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

import mongomock

from demo.scenarios import REPO_NAME, build
from demo.seed import seed
from incidentpilot.agent import Incident, IncidentAgent
from incidentpilot.config import Config, load_config
from incidentpilot.db_query import DbQuery
from incidentpilot.git_tools import GitTools, heuristic_suspects
from incidentpilot.log_analyzer import analyze_file


@dataclass
class Result:
    scenario: str
    top1: bool
    top3: bool
    file_ok: bool
    seconds: float
    tokens: int = 0
    error: str = ""


def evaluate(mode: str, workdir: Path, config: Config, client=None) -> list[Result]:
    config.repos_dir = workdir / "repos"
    git = GitTools(config)
    db = mongomock.MongoClient(tz_aware=True)[config.database]
    seed(db)
    agent = None
    if mode == "agent":
        if client is None:
            import anthropic
            client = anthropic.Anthropic()
        agent = IncidentAgent(client, config, DbQuery(db, config), git)

    results = []
    for b in build(config.repos_dir / REPO_NAME):
        log = workdir / f"{b.scenario.key}.log"
        log.write_text(b.log_text, encoding="utf-8")
        started = time.monotonic()
        try:
            if agent is None:
                groups = analyze_file(log, b.window_from, b.window_to)
                ranked = heuristic_suspects(git, REPO_NAME, groups)
                ids, root_file, tokens = [c.id for c in ranked], groups[0].files_in_trace[0], 0
            else:
                inv = agent.investigate(Incident(b.scenario.key, REPO_NAME, log, REPO_NAME, b.window_from, b.window_to))
                ids, root_file = [c.id for c in inv.suspects], inv.rca.root_cause_file
                tokens = inv.usage["input_tokens"] + inv.usage["output_tokens"]
            same_file = PurePosixPath(root_file.replace("\\", "/")).name == PurePosixPath(b.scenario.path).name
            results.append(Result(b.scenario.key, ids[:1] == [b.bug_commit], b.bug_commit in ids[:3], same_file,
                                  time.monotonic() - started, tokens))
        except Exception as e:  # a failed investigation counts as a miss
            results.append(Result(b.scenario.key, False, False, False, time.monotonic() - started,
                                  error=f"{type(e).__name__}: {e}"[:150]))
    return results


def to_markdown(mode: str, results: list[Result], model: str) -> str:
    def pct(attr: str) -> str:
        return f"{sum(getattr(r, attr) for r in results) / len(results):.0%}"

    title = "Agent" + f" (`{model}`)" if mode == "agent" else "Baseline (no LLM)"
    lines = [f"## {title}", "", f"_Run {datetime.now(UTC):%Y-%m-%d %H:%M} UTC, {len(results)} incidents._", "",
             "| Metric | Value |", "|---|---|",
             f"| Culprit commit ranked #1 | {pct('top1')} |", f"| Culprit commit in top 3 | {pct('top3')} |",
             f"| Root-cause file correct | {pct('file_ok')} |",
             f"| Average time per incident | {statistics.mean(r.seconds for r in results):.1f} s |",
             f"| Average tokens per incident | {statistics.mean(r.tokens for r in results):,.0f} |", "",
             "| Incident | #1 | Top 3 | File | Time | Error |", "|---|---|---|---|---|---|"]
    lines += [f"| {r.scenario} | {'yes' if r.top1 else 'no'} | {'yes' if r.top3 else 'no'} | {'yes' if r.file_ok else 'no'} "
              f"| {r.seconds:.1f} s | {r.error} |" for r in results]
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--mode", choices=["baseline", "agent"], default="baseline")
    args = parser.parse_args()
    config = load_config()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        section = to_markdown(args.mode, evaluate(args.mode, Path(tmp), config), config.model)
    print(section)
    out = Path(__file__).parent / f"results-{args.mode}.md"
    out.write_text(section, encoding="utf-8")
    parts = [p.read_text(encoding="utf-8") for m in ("baseline", "agent")
             if (p := Path(__file__).parent / f"results-{m}.md").exists()]
    (Path(__file__).parent / "results.md").write_text(
        "# IncidentPilot evaluation\n\n10 seeded incidents in `demo-orders-service`, each with a known culprit "
        "commit. Six have a harmless later commit to the same file, so picking the newest commit is not enough.\n\n"
        + "\n".join(parts), encoding="utf-8")


if __name__ == "__main__":
    main()
