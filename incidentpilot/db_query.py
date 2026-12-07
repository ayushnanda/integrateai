"""Skill 2 - DB Query: read-only, allowlisted, size- and time-bounded MongoDB queries with masking.

Defence in depth: these checks run in code, and the connection should also use a Mongo user that only
has the `read` role."""
from datetime import date, datetime
from typing import Any

from bson import ObjectId
from bson.decimal128 import Decimal128
from pymongo.database import Database

from .config import Config

# Aggregation stages that only read and reshape documents of the queried collection.
ALLOWED_STAGES = {"$match", "$project", "$group", "$sort", "$limit", "$skip", "$count", "$unwind", "$addFields",
                  "$set", "$unset", "$sortByCount", "$bucket"}
# Operators that write, run server-side JavaScript, or read other collections.
FORBIDDEN_OPERATORS = {"$out", "$merge", "$where", "$function", "$accumulator", "$lookup", "$graphLookup",
                       "$unionWith"}


class QueryRejected(ValueError):
    pass


class DbQuery:
    def __init__(self, db: Database, config: Config):
        self.db = db
        self.config = config
        self._masked = {f.lower() for f in config.masked_fields}

    def query(self, collection: str, filter: dict | None = None, pipeline: list | None = None) -> dict[str, Any]:
        if collection not in self.config.allowed_collections:
            raise QueryRejected(f"collection {collection!r} is not allowed; use one of {self.config.allowed_collections}")
        filter = filter or {}
        if not isinstance(filter, dict):
            raise QueryRejected("filter must be an object")
        _reject_forbidden(filter)
        col, limit, timeout = self.db[collection], self.config.max_docs, self.config.query_timeout_ms

        if pipeline:
            if not isinstance(pipeline, list) or not all(isinstance(s, dict) and len(s) == 1 for s in pipeline):
                raise QueryRejected("pipeline must be a list of single-key stages")
            for stage in pipeline:
                name = next(iter(stage))
                if name not in ALLOWED_STAGES:
                    raise QueryRejected(f"stage {name} is not allowed (read-only stages only)")
                _reject_forbidden(stage[name])
            stages = ([{"$match": filter}] if filter else []) + pipeline + [{"$limit": limit}]
            docs = list(col.aggregate(stages, maxTimeMS=timeout))
            total = len(docs)
        else:
            docs = list(col.find(filter).limit(limit).max_time_ms(timeout))
            total = col.count_documents(filter, maxTimeMS=timeout)
        return {"collection": collection, "filter": filter, "total_matches": total, "returned": len(docs),
                "documents": [self.mask(d) for d in docs]}

    def mask(self, value: Any) -> Any:
        """Hide sensitive fields (by name, any depth) and make BSON values JSON-safe."""
        if isinstance(value, dict):
            return {k: "***" if str(k).lower() in self._masked else self.mask(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self.mask(v) for v in value]
        if isinstance(value, ObjectId | Decimal128):
            return str(value)
        if isinstance(value, datetime | date):
            return value.isoformat()
        return value


def _reject_forbidden(node: Any) -> None:
    if isinstance(node, dict):
        for key, value in node.items():
            if key in FORBIDDEN_OPERATORS:
                raise QueryRejected(f"operator {key} is not allowed (read-only)")
            _reject_forbidden(value)
    elif isinstance(node, list):
        for value in node:
            _reject_forbidden(value)
