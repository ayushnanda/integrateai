"""Read-only access to a service's git history: commits in a time window and their diffs."""
from __future__ import annotations

import hashlib
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path, PurePosixPath

from git import BadName, GitCommandError, InvalidGitRepositoryError, NoSuchPathError, Repo

from .errors import RepositoryError

log = logging.getLogger(__name__)
_COMMIT_ID = re.compile(r"^[0-9a-fA-F]{7,40}$")


@dataclass
class Commit:
    id: str
    author: str
    date: datetime
    message: str
    files: list[str]
    score: float = 0.0
    reason: str = ""

    @property
    def title(self) -> str:
        return self.message.splitlines()[0] if self.message else ""

    def to_dict(self) -> dict:
        return {"id": self.id, "author": self.author, "date": self.date.isoformat(), "message": self.title,
                "files": self.files, "score": self.score, "reason": self.reason}


class GitRepository:
    """A repository opened read-only. Every Repo handle is closed after use (GitPython keeps git processes)."""

    def __init__(self, path: Path, max_commits: int = 30, max_diff_chars: int = 8000):
        self.path = path
        self.max_commits = max_commits
        self.max_diff_chars = max_diff_chars
        try:
            Repo(path).close()
        except (InvalidGitRepositoryError, NoSuchPathError) as exc:
            raise RepositoryError(f"not a git repository: {path}") from exc

    @classmethod
    def open(cls, repo: str, cache_dir: Path, **limits) -> GitRepository:
        """Open a local clone, or mirror a git URL into cache_dir (fetching if already mirrored)."""
        if "://" not in repo and not repo.startswith("git@"):
            return cls(Path(repo), **limits)
        target = cache_dir / (re.sub(r"[^\w.-]", "_", repo.rstrip("/").split("/")[-1])
                              + "-" + hashlib.sha256(repo.encode()).hexdigest()[:8])
        try:
            if target.exists():
                with Repo(target) as mirror:
                    mirror.remote().fetch()
            else:
                log.info("cloning %s into %s", repo, target)
                Repo.clone_from(repo, target, mirror=True).close()
        except GitCommandError as exc:
            raise RepositoryError(f"could not clone or fetch {repo}: {exc.stderr.strip()[:300]}") from exc
        return cls(target, **limits)

    def commits(self, since: datetime, until: datetime, files: list[str] | None = None) -> list[Commit]:
        """Commits in [since, until], newest first; if files are given, only those touching one of them."""
        wanted = {_stem(f) for f in files or [] if f}
        found: list[Commit] = []
        with Repo(self.path) as repo:
            for c in repo.iter_commits("HEAD", since=since.isoformat(), until=until.isoformat()):
                changed = list(c.stats.files)
                if not wanted or any(_stem(f) in wanted for f in changed):
                    found.append(Commit(c.hexsha, c.author.name or "", c.committed_datetime, c.message.strip(), changed))
                    if len(found) >= self.max_commits:
                        break
        return found

    def commit(self, commit_id: str) -> Commit:
        _check_commit_id(commit_id)
        with Repo(self.path) as repo:
            try:  # GitPython resolves lazily: an unknown full SHA only fails when the commit is read
                c = repo.commit(commit_id)
                return Commit(c.hexsha, c.author.name or "", c.committed_datetime, c.message.strip(),
                              list(c.stats.files))
            except (BadName, ValueError) as exc:
                raise RepositoryError(f"unknown commit {commit_id}") from exc

    def diff(self, commit_id: str, file: str | None = None) -> str:
        commit = self.commit(commit_id)
        args = [commit.id, "--format=commit %H%nAuthor: %an%nDate: %cI%n%n%B", "--no-color"]
        if file:
            if file.startswith("-") or ".." in PurePosixPath(file.replace("\\", "/")).parts:
                raise RepositoryError(f"invalid file path {file!r}")
            args += ["--", file if "/" in file else f"*{file}"]
        with Repo(self.path) as repo:
            text = repo.git.show(*args)
        if len(text) > self.max_diff_chars:
            text = text[:self.max_diff_chars] + f"\n... [truncated {len(text) - self.max_diff_chars} characters]"
        return text


def rank(commits: list[Commit], trace_files: list[str], errors_started: datetime | None) -> list[Commit]:
    """Heuristic ranking: overlap with stack-trace files (frames higher in the stack weigh more) plus recency.
    Commits made after the errors started cannot have caused them and are dropped."""
    weight: dict[str, float] = {}
    for depth, name in enumerate(trace_files):
        weight.setdefault(_stem(name), 1.0 / (depth + 1))
    ranked = []
    for commit in commits:
        if errors_started and commit.date > errors_started:
            continue
        overlap = max((weight.get(_stem(f), 0.0) for f in commit.files), default=0.0)
        hours_before = (errors_started - commit.date).total_seconds() / 3600 if errors_started else 0.0
        commit.score = round(0.7 * overlap + 0.3 / (1 + hours_before / 24), 3)
        touched = [f for f in commit.files if _stem(f) in weight]
        commit.reason = f"touches {', '.join(touched)}" if touched else "touches no stack-trace file"
        ranked.append(commit)
    return sorted(ranked, key=lambda c: c.score, reverse=True)


def heuristic_suspects(repo: GitRepository, trace_files: list[str], errors_started: datetime,
                       lookback_days: int = 7) -> list[Commit]:
    """No-LLM baseline: commits touching the stack-trace files in the days before the errors, ranked."""
    since = errors_started - timedelta(days=lookback_days)
    return rank(repo.commits(since, errors_started, trace_files), trace_files, errors_started)


def _check_commit_id(commit_id: str) -> None:
    if not isinstance(commit_id, str) or not _COMMIT_ID.match(commit_id):
        raise RepositoryError("a commit id must be 7-40 hexadecimal characters")


def _stem(path: str) -> str:
    """'src/main/java/x/OrderService.java' | 'OrderService.java' | 'OrderService' -> 'orderservice'."""
    return PurePosixPath(path.replace("\\", "/")).name.split(".")[0].lower()
