"""Read-only git access for the agent, limited to repositories under the configured repos_dir."""
import re
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from pathlib import PurePosixPath

from git import BadName, Repo

from .config import Config
from .log_analyzer import ErrorGroup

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

    def to_dict(self) -> dict:
        return asdict(self) | {"date": self.date.isoformat(), "message": self.message.splitlines()[0]}


class GitTools:
    def __init__(self, config: Config):
        self.config = config
        self.repos_dir = config.repos_dir.resolve()

    def open(self, repo: str) -> Repo:
        """Open a repo by name (or path) and refuse anything outside repos_dir."""
        path = (self.repos_dir / repo).resolve()
        if not path.is_relative_to(self.repos_dir):
            raise ValueError(f"repository must be inside {self.repos_dir}")
        if not (path / ".git").exists():
            raise ValueError(f"not a git repository: {repo}")
        return Repo(path)

    def commits(self, repo: str, since: datetime, until: datetime, files: list[str] | None = None) -> list[Commit]:
        """Commits in [since, until], newest first; if files are given, only commits touching one of them."""
        wanted = {_stem(f) for f in files or []}
        out = []
        with self.open(repo) as r:  # closing matters: GitPython keeps git processes open per Repo
            for c in r.iter_commits("HEAD", since=since.isoformat(), until=until.isoformat()):
                changed = list(c.stats.files)
                if not wanted or any(_stem(f) in wanted for f in changed):
                    out.append(Commit(c.hexsha, c.author.name or "", c.committed_datetime, c.message.strip(), changed))
                if len(out) >= self.config.max_commits:
                    break
        return out

    def commit(self, repo: str, commit_id: str) -> Commit:
        if not _COMMIT_ID.match(commit_id or ""):
            raise ValueError("commit id must be 7-40 hex characters")
        with self.open(repo) as r:
            try:
                c = r.commit(commit_id)
            except (BadName, ValueError) as e:
                raise ValueError(f"unknown commit {commit_id}") from e
            return Commit(c.hexsha, c.author.name or "", c.committed_datetime, c.message.strip(), list(c.stats.files))

    def diff(self, repo: str, commit_id: str, file: str | None = None) -> str:
        commit = self.commit(repo, commit_id)
        args = [commit.id, "--format=commit %H%nAuthor: %an%nDate: %cI%n%n%B", "--no-color"]
        if file:
            if file.startswith("-") or ".." in PurePosixPath(file).parts:
                raise ValueError("invalid file path")
            args += ["--", file if "/" in file else f"*{file}"]
        with self.open(repo) as r:
            text = r.git.show(*args)
        limit = self.config.max_diff_chars
        return text if len(text) <= limit else text[:limit] + f"\n... [truncated {len(text) - limit} chars]"


def rank(commits: list[Commit], trace_files: list[str], errors_started: datetime | None) -> list[Commit]:
    """Baseline ranking: overlap with stack-trace files (higher frames weigh more) plus recency.
    A commit made after the errors started cannot have caused them."""
    weight = {}
    for depth, f in enumerate(trace_files):
        weight.setdefault(_stem(f), 1.0 / (depth + 1))
    ranked = []
    for c in commits:
        if errors_started and c.date > errors_started:
            continue
        overlap = max((weight.get(_stem(f), 0.0) for f in c.files), default=0.0)
        hours = (errors_started - c.date).total_seconds() / 3600 if errors_started else 0
        c.score = round(0.7 * overlap + 0.3 / (1 + hours / 24), 3)
        hit = [f for f in c.files if _stem(f) in weight]
        c.reason = f"touches {', '.join(hit)}" if hit else "touches no stack-trace file"
        ranked.append(c)
    return sorted(ranked, key=lambda c: c.score, reverse=True)


def heuristic_suspects(git: GitTools, repo: str, groups: list[ErrorGroup]) -> list[Commit]:
    """No-LLM baseline: commits touching the top error's stack-trace files before it started."""
    if not groups or not groups[0].first_seen:
        return []
    top = groups[0]
    since = top.first_seen - timedelta(days=git.config.lookback_days)
    return rank(git.commits(repo, since, top.first_seen, top.files_in_trace), top.files_in_trace, top.first_seen)


def _stem(path: str) -> str:
    """'src/main/java/x/OrderService.java' / 'OrderService.java' / 'OrderService' -> 'orderservice'."""
    return PurePosixPath(path.replace("\\", "/")).name.split(".")[0].lower()

