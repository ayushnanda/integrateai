from eval.run import evaluate, to_markdown


def test_baseline_finds_every_culprit_in_top_three(tmp_path):
    results = evaluate("baseline", tmp_path)
    assert len(results) == 10 and not any(r.error for r in results)
    assert all(r.top3 and r.file_ok for r in results)
    assert sum(r.top1 for r in results) == 4  # decoy commits fool the newest-commit heuristic
    assert "| Culprit commit in top 3 | 100% |" in to_markdown("Baseline", results)
