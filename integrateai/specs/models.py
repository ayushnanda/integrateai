"""Normalized, format-independent description of a system's API.

Every spec format (OpenAPI today; Avro, GraphQL, ... later) is parsed into these
models, so mapping, codegen and the knowledge graph never see raw spec documents.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel


class FieldSpec(BaseModel):
    # Dotted path inside the entity: nested objects are flattened, e.g. "address.city".
    path: str
    type: str  # string | integer | number | boolean | array | object | any
    format: str | None = None  # date, date-time, email, ...
    description: str = ""
    example: Any = None
    required: bool = False
    nullable: bool = False
    enum: list[Any] | None = None

    @property
    def name(self) -> str:
        return self.path.rsplit(".", 1)[-1]


class Entity(BaseModel):
    name: str
    description: str = ""
    fields: list[FieldSpec] = []

    def field(self, path: str) -> FieldSpec | None:
        return next((f for f in self.fields if f.path == path), None)


class Endpoint(BaseModel):
    method: str  # upper-case: GET, POST, ...
    path: str
    operation_id: str | None = None
    summary: str = ""
    request_entity: str | None = None
    response_entity: str | None = None
    response_is_list: bool = False


class SystemSpec(BaseModel):
    name: str
    version: str
    base_url: str | None = None
    description: str = ""
    endpoints: list[Endpoint] = []
    entities: dict[str, Entity] = {}

    def entity(self, name: str) -> Entity | None:
        return self.entities.get(name)

    def endpoint(self, method: str, path: str) -> Endpoint | None:
        method = method.upper()
        return next((e for e in self.endpoints if e.method == method and e.path == path), None)
