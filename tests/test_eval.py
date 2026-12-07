from conftest import FakeClaude, final, rca

from eval.run import evaluate, to_markdown
from incidentpilot.config import Config


def test_baseline_eval(tmp_path):
    results = evaluate("baseline", tmp_path, Config())
    assert len(results) == 10 and not any(r.error for r in results)
    assert sum(r.top1 for r in results) == 4  # misses the 6 incidents with a later decoy commit
    assert all(r.top3 for r in results)
    assert "Culprit commit ranked #1 | 40%" in to_markdown("baseline", results, "x")


def test_agent_eval_runs_with_a_fake_model(tmp_path):
    # A model that always blames the same (wrong) commit, just to exercise the pipeline.
    results = evaluate("agent", tmp_path, Config(fallbacks=False), client=FakeClaude(final(rca("HEAD"))))
    assert len(results) == 10 and all(r.error for r in results)  # "HEAD" is not a valid commit id
