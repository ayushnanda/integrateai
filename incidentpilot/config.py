import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Config:
    # [llm]
    model: str = "claude-opus-5-5"
    effort: str = "high"
    max_tokens: int = 16000
    max_tool_calls: int = 10
    fallbacks: bool = True
    # [database]
    mongo_uri: str = "mongodb://localhost:27017"
    database: str = "orders_service"
    allowed_collections: list[str] = field(default_factory=lambda: ["orders", "customers", "payments"])
    masked_fields: list[str] = field(default_factory=lambda: ["email", "phone", "password", "token"])
    max_docs: int = 50
    query_timeout_ms: int = 5000
    # [git]
    repos_dir: Path = Path("repos")
    lookback_days: int = 7
    max_commits: int = 30
    max_diff_chars: int = 8000
    # [output]
    reports_dir: Path = Path("rca")

    def __post_init__(self):
        self.repos_dir, self.reports_dir = Path(self.repos_dir), Path(self.reports_dir)


def load_config(path: str | Path = "config.toml") -> Config:
    """Read config.toml (sections are only for readability) and take secrets from the environment."""
    path = Path(path)
    data = tomllib.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    values = {key: value for section in data.values() for key, value in section.items()}
    values["mongo_uri"] = os.environ.get("MONGO_URI", Config.mongo_uri)
    return Config(**values)
