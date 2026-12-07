from datetime import timedelta

import pytest

from incidentpilot.errors import RepositoryError
from incidentpilot.git_tools import GitRepository, heuristic_suspects


def test_commits_filtered_by_file_and_window(demo_repo, demo):
    started = demo.window_from + timedelta(hours=1)
    commits = demo_repo.commits(started - timedelta(days=1), started, ["DiscountService.java"])
    assert demo.bug_commit in [c.id for c in commits]
    assert all(any("DiscountService" in f for f in c.files) for c in commits)


def test_heuristic_ranks_culprit_in_top_three(demo_repo, demo):
    started = demo.window_from + timedelta(hours=1)
    ranked = heuristic_suspects(demo_repo, ["DiscountService.java", "OrderService.java"], started)
    assert demo.bug_commit in [c.id for c in ranked[:3]]
    assert all(c.date <= started for c in ranked)
    assert ranked == sorted(ranked, key=lambda c: c.score, reverse=True)


def test_commit_and_diff(demo_repo, demo):
    commit = demo_repo.commit(demo.bug_commit[:10])
    assert commit.id == demo.bug_commit and commit.title == demo.scenario.commit_message.splitlines()[0]
    diff = demo_repo.diff(demo.bug_commit, "DiscountService.java")
    assert diff.startswith(f"commit {demo.bug_commit}") and "DiscountService.java" in diff


@pytest.mark.parametrize("bad", ["xyz", "123", "--all", "0" * 40])
def test_invalid_or_unknown_commit(demo_repo, bad):
    with pytest.raises(RepositoryError):
        demo_repo.commit(bad)


@pytest.mark.parametrize("path", ["../secrets.txt", "--output=x"])
def test_diff_rejects_unsafe_paths(demo_repo, demo, path):
    with pytest.raises(RepositoryError):
        demo_repo.diff(demo.bug_commit, path)


def test_not_a_repository(tmp_path):
    with pytest.raises(RepositoryError):
        GitRepository(tmp_path)


def test_open_local_path(demo_build, tmp_path):
    assert GitRepository.open(str(demo_build[0]), tmp_path).path == demo_build[0]
