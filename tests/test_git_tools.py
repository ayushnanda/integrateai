from datetime import timedelta

import pytest

from demo.scenarios import REPO_NAME
from incidentpilot.git_tools import GitTools, heuristic_suspects
from incidentpilot.log_analyzer import analyze_file


@pytest.fixture
def git(config):
    return GitTools(config)


def test_commits_in_window_filtered_by_stack_trace_files(git, demo):
    b = demo.built[0]  # DiscountService bug + a later "Add debug logging" decoy
    commits = git.commits(REPO_NAME, b.window_from - timedelta(days=7), b.window_from, ["DiscountService.java"])
    assert [c.message for c in commits] == ["Add debug logging to DiscountService",
                                            "Normalize discount codes and round discounted totals",
                                            "Initial order service"]
    assert commits[1].id == b.bug_commit
    assert "src/main/java/com/demo/orders/DiscountService.java" in commits[1].files


def test_diff_for_one_file(git, demo):
    diff = git.diff(REPO_NAME, demo.built[0].bug_commit[:10], "DiscountService.java")
    assert "-        if (discountCode == null || discountCode.isBlank()) {" in diff
    assert "+        BigDecimal rate = RATES.getOrDefault(discountCode.trim()" in diff


@pytest.mark.parametrize("repo", ["../outside", "/etc", "missing-repo"])
def test_refuses_repos_outside_repos_dir(git, repo):
    with pytest.raises(ValueError):
        git.open(repo)


@pytest.mark.parametrize("commit_id", ["--output=/tmp/x", "HEAD~1", "abc", "0" * 40])
def test_refuses_bad_or_unknown_commit_ids(git, commit_id):
    with pytest.raises(ValueError):
        git.diff(REPO_NAME, commit_id)


def test_heuristic_ranks_newest_touching_commit_first(git, demo, tmp_path):
    """The baseline falls for the decoy; this is the gap the agent has to close."""
    b = demo.built[0]
    log = tmp_path / "x.log"
    log.write_text(b.log_text, encoding="utf-8")
    ranked = heuristic_suspects(git, REPO_NAME, analyze_file(log, b.window_from, b.window_to))
    assert ranked[0].message == "Add debug logging to DiscountService"
    assert ranked[1].id == b.bug_commit
