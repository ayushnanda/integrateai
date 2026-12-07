"""The service registry (services.yaml): which repository and database belong to which service.

    services:
      orders-service:
        repo: ../orders-service               # local clone, or a git URL (cloned read-only into a cache)
        database:                             # optional
          uri_env: ORDERS_MONGO_URI           # name of the env variable holding the connection string
          name: orders
          allowed_collections: [orders, customers]
          masked_fields: [email, phone]       # optional, defaults below
"""
from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .errors import ConfigError

DEFAULT_MASKED_FIELDS = ("email", "phone", "password", "token", "secret", "cardNumber", "iban", "address")


class DatabaseConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    uri_env: str = Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")
    name: str = Field(min_length=1)
    allowed_collections: tuple[str, ...] = Field(min_length=1)
    masked_fields: tuple[str, ...] = DEFAULT_MASKED_FIELDS
    max_docs: int = Field(50, ge=1, le=500)
    timeout_ms: int = Field(5000, ge=100, le=60_000)

    def uri(self, env: Mapping[str, str] | None = None) -> str:
        value = (os.environ if env is None else env).get(self.uri_env, "").strip()
        if not value:
            raise ConfigError(f"environment variable {self.uri_env} (MongoDB URI) is not set")
        return value


class ServiceConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    repo: str = Field(min_length=1)
    database: DatabaseConfig | None = None


def load_services(path: Path) -> dict[str, ServiceConfig]:
    """Load services.yaml. Relative repo paths are resolved against the file's folder."""
    if not path.is_file():
        raise ConfigError(f"services file not found: {path}")
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        raise ConfigError(f"{path} is not valid YAML: {exc}") from exc
    raw = data.get("services") if isinstance(data, dict) else None
    if not isinstance(raw, dict) or not raw:
        raise ConfigError(f"{path} must contain a non-empty 'services' mapping")

    services = {}
    for name, entry in raw.items():
        if not isinstance(entry, dict):
            raise ConfigError(f"service {name!r} in {path} must be a mapping")
        repo = str(entry.get("repo", ""))
        if repo and not _is_url(repo) and not Path(repo).is_absolute():
            repo = str((path.parent / repo).resolve())
        try:
            services[name] = ServiceConfig.model_validate({**entry, "name": name, "repo": repo})
        except ValidationError as exc:
            problems = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors())
            raise ConfigError(f"service {name!r} in {path}: {problems}") from exc
    return services


def _is_url(repo: str) -> bool:
    return "://" in repo or repo.startswith("git@")
