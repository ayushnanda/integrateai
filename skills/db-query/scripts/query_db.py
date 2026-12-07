#!/usr/bin/env python3
"""DB Query skill script: read-only, allowlisted, size- and time-bounded MongoDB queries with field masking.

Connection and policy come from the environment (set by IncidentPilot from services.yaml):
    INCIDENTPILOT_MONGO_URI              connection string (use a user with the `read` role only)
    INCIDENTPILOT_MONGO_DB               database name
    INCIDENTPILOT_ALLOWED_COLLECTIONS    comma-separated allowlist
    INCIDENTPILOT_MASKED_FIELDS          comma-separated field names to mask (case-insensitive)
    INCIDENTPILOT_MAX_DOCS               default 50
    INCIDENTPILOT_QUERY_TIMEOUT_MS       default 5000

Usage:
    query_db.py describe COLLECTION
    query_db.py count COLLECTION [--filter JSON]
    query_db.py find COLLECTION [--filter JSON] [--projection JSON] [--limit N]
    query_db.py aggregate COLLECTION --pipeline JSON
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from bson import ObjectId, json_util
from bson.decimal128 import Decimal128

# Aggregation stages that only read and reshape documents of the queried collection.
ALLOWED_STAGES = frozenset({"$match", "$project", "$group", "$sort", "$limit", "$skip", "$count", "$unwind",
                            "$addFields", "$set", "$unset", "$sortByCount", "$bucket", "$sample"})
# Operators that write, execute server-side JavaScript or read other collections.
FORBIDDEN_OPERATORS = frozenset({"$out", "$merge", "$where", "$function", "$accumulator", "$lookup", "$graphLookup",
                                 "$unionWith"})


class QueryRejected(ValueError):
    """The query is not a bounded read of an allowed collection."""


@dataclass(frozen=True)
class Policy:
    allowed_collections: frozenset[str]
    masked_fields: frozenset[str] = field(default_factory=frozenset)
    max_docs: int = 50
    timeout_ms: int = 5000

    @classmethod
    def from_env(cls) -> Policy:
        def csv(name: str) -> frozenset[str]:
            return frozenset(v.strip() for v in os.environ.get(name, "").split(",") if v.strip())

        return cls(allowed_collections=csv("INCIDENTPILOT_ALLOWED_COLLECTIONS"),
                   masked_fields=frozenset(f.lower() for f in csv("INCIDENTPILOT_MASKED_FIELDS")),
                   max_docs=int(os.environ.get("INCIDENTPILOT_MAX_DOCS", "50")),
                   timeout_ms=int(os.environ.get("INCIDENTPILOT_QUERY_TIMEOUT_MS", "5000")))


class ReadOnlyQuery:
    def __init__(self, db, policy: Policy):
        self.db = db
        self.policy = policy

    def describe(self, collection: str) -> dict[str, Any]:
        col = self._collection(collection)
        sample = col.find_one({}, max_time_ms=self.policy.timeout_ms)
        return {"collection": collection,
                "estimated_documents": col.estimated_document_count(maxTimeMS=self.policy.timeout_ms),
                "fields": sorted(sample) if sample else [], "sample": self.mask(sample) if sample else None}

    def count(self, collection: str, filter: dict | None = None) -> dict[str, Any]:
        filter = self._checked_filter(filter)
        return {"collection": collection, "filter": filter,
                "count": self._collection(collection).count_documents(filter, maxTimeMS=self.policy.timeout_ms)}

    def find(self, collection: str, filter: dict | None = None, projection: dict | None = None,
             limit: int | None = None) -> dict[str, Any]:
        col = self._collection(collection)
        filter = self._checked_filter(filter)
        if projection is not None and not isinstance(projection, dict):
            raise QueryRejected("projection must be a JSON object")
        limit = max(1, min(limit or self.policy.max_docs, self.policy.max_docs))
        docs = list(col.find(filter, projection).limit(limit).max_time_ms(self.policy.timeout_ms))
        total = col.count_documents(filter, maxTimeMS=self.policy.timeout_ms)
        return {"collection": collection, "filter": filter, "total_matches": total, "returned": len(docs),
                "documents": [self.mask(d) for d in docs]}

    def aggregate(self, collection: str, pipeline: list) -> dict[str, Any]:
        col = self._collection(collection)
        if not isinstance(pipeline, list) or not pipeline:
            raise QueryRejected("pipeline must be a non-empty JSON array of stages")
        for stage in pipeline:
            if not isinstance(stage, dict) or len(stage) != 1:
                raise QueryRejected("each pipeline stage must be an object with exactly one key")
            name = next(iter(stage))
            if name not in ALLOWED_STAGES:
                raise QueryRejected(f"stage {name} is not allowed; read-only stages only: {sorted(ALLOWED_STAGES)}")
            _reject_forbidden(stage[name])
        docs = list(col.aggregate([*pipeline, {"$limit": self.policy.max_docs}], maxTimeMS=self.policy.timeout_ms))
        return {"collection": collection, "returned": len(docs), "documents": [self.mask(d) for d in docs]}

    def mask(self, value: Any) -> Any:
        """Replace sensitive fields at any depth and convert BSON types to JSON-safe values."""
        if isinstance(value, dict):
            return {k: "***" if str(k).lower() in self.policy.masked_fields else self.mask(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self.mask(v) for v in value]
        if isinstance(value, ObjectId | Decimal128):
            return str(value)
        if isinstance(value, datetime | date):
            return value.isoformat()
        if isinstance(value, bytes):
            return f"<{len(value)} bytes>"
        return value

    def _collection(self, name: str):
        if name not in self.policy.allowed_collections:
            raise QueryRejected(f"collection {name!r} is not allowed; allowed: {sorted(self.policy.allowed_collections)}")
        return self.db[name]

    @staticmethod
    def _checked_filter(filter: dict | None) -> dict:
        filter = filter or {}
        if not isinstance(filter, dict):
            raise QueryRejected("filter must be a JSON object")
        _reject_forbidden(filter)
        return filter


def _reject_forbidden(node: Any) -> None:
    if isinstance(node, dict):
        for key, value in node.items():
            if key in FORBIDDEN_OPERATORS:
                raise QueryRejected(f"operator {key} is not allowed (read-only)")
            _reject_forbidden(value)
    elif isinstance(node, list):
        for value in node:
            _reject_forbidden(value)


def _json_arg(value: str) -> Any:
    try:
        return json_util.loads(value)
    except (ValueError, TypeError) as exc:
        raise argparse.ArgumentTypeError(f"invalid JSON: {exc}") from exc


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Read-only MongoDB queries for incident investigation.")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("describe", "count", "find", "aggregate"):
        cmd = commands.add_parser(name)
        cmd.add_argument("collection")
        if name in ("count", "find"):
            cmd.add_argument("--filter", type=_json_arg, default={})
        if name == "find":
            cmd.add_argument("--projection", type=_json_arg)
            cmd.add_argument("--limit", type=int)
        if name == "aggregate":
            cmd.add_argument("--pipeline", type=_json_arg, required=True)
    args = parser.parse_args(argv)

    uri, database = os.environ.get("INCIDENTPILOT_MONGO_URI"), os.environ.get("INCIDENTPILOT_MONGO_DB")
    if not uri or not database:
        print(json.dumps({"error": "INCIDENTPILOT_MONGO_URI and INCIDENTPILOT_MONGO_DB must be set"}), file=sys.stderr)
        return 2

    from pymongo import MongoClient  # imported late so --help works without pymongo
    from pymongo.errors import PyMongoError

    policy = Policy.from_env()
    try:
        with MongoClient(uri, serverSelectionTimeoutMS=5000, tz_aware=True) as client:
            query = ReadOnlyQuery(client[database], policy)
            if args.command == "describe":
                result = query.describe(args.collection)
            elif args.command == "count":
                result = query.count(args.collection, args.filter)
            elif args.command == "find":
                result = query.find(args.collection, args.filter, args.projection, args.limit)
            else:
                result = query.aggregate(args.collection, args.pipeline)
    except QueryRejected as exc:
        print(json.dumps({"error": f"query rejected: {exc}"}), file=sys.stderr)
        return 3
    except PyMongoError as exc:
        print(json.dumps({"error": f"database error: {type(exc).__name__}: {exc}"[:500]}), file=sys.stderr)
        return 4
    print(json.dumps(result, indent=1, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
