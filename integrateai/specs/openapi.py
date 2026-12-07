"""OpenAPI 3.x → SystemSpec.

Scope (deliberately small): local `$ref`s, `allOf` merging, nullable in all three
common spellings, nested objects flattened to dotted paths, JSON request/response
bodies. External `$ref`s and non-JSON bodies are out of scope.
"""

from __future__ import annotations

import re
from typing import Any

from integrateai.specs.models import Endpoint, Entity, FieldSpec, SystemSpec

HTTP_METHODS = ("get", "post", "put", "patch", "delete")
# Nested objects deeper than this are kept as a single "object" field.
MAX_DEPTH = 4


class SpecError(ValueError):
    """The document is not a usable OpenAPI 3 spec."""


def parse_openapi(doc: Any) -> SystemSpec:
    if not isinstance(doc, dict):
        raise SpecError("spec must be a JSON object")
    version = doc.get("openapi")
    if not isinstance(version, str) or not version.startswith("3."):
        raise SpecError("only OpenAPI 3.x documents are supported (missing or invalid 'openapi' key)")
    info = doc.get("info")
    if not isinstance(info, dict) or not str(info.get("title") or "").strip():
        raise SpecError("spec must have info.title")
    if not isinstance(doc.get("paths"), dict):
        raise SpecError("spec must contain a 'paths' object")

    return _Parser(doc).parse()


class _Parser:
    def __init__(self, doc: dict[str, Any]):
        self.doc = doc
        self.entities: dict[str, Entity] = {}

    def parse(self) -> SystemSpec:
        info = self.doc["info"]
        schemas = (self.doc.get("components") or {}).get("schemas") or {}
        for name, schema in schemas.items():
            # Seed the stack with the schema's own ref so self-references stop at one level.
            self._register_entity(name, schema, (f"#/components/schemas/{name}",))

        endpoints = []
        for path, item in self.doc["paths"].items():
            if not isinstance(item, dict):
                continue
            for method in HTTP_METHODS:
                op = item.get(method)
                if isinstance(op, dict):
                    endpoints.append(self._endpoint(method, path, op))

        servers = self.doc.get("servers") or []
        base_url = servers[0].get("url") if servers and isinstance(servers[0], dict) else None
        return SystemSpec(
            name=str(info["title"]).strip(),
            version=str(info.get("version") or ""),
            base_url=base_url,
            description=str(info.get("description") or ""),
            endpoints=endpoints,
            entities=self.entities,
        )

    # -- schemas ---------------------------------------------------------------

    def _resolve(self, schema: Any, stack: tuple[str, ...] = ()) -> tuple[dict, str | None, tuple]:
        """Follow $refs. Returns (schema, ref name or None, stack incl. followed refs)."""
        ref_name = None
        while isinstance(schema, dict) and "$ref" in schema:
            ref = schema["$ref"]
            if not isinstance(ref, str) or not ref.startswith("#/"):
                raise SpecError(f"only local $refs are supported, got {ref!r}")
            if ref in stack:
                # Recursive schema (e.g. Category.parent: Category): stop expanding here.
                return {"type": "object"}, ref.rsplit("/", 1)[-1], stack
            stack = (*stack, ref)
            ref_name = ref.rsplit("/", 1)[-1]
            schema = self._lookup(ref)
        return (schema if isinstance(schema, dict) else {}), ref_name, stack

    def _lookup(self, ref: str) -> Any:
        node: Any = self.doc
        for part in ref[2:].split("/"):
            part = part.replace("~1", "/").replace("~0", "~")
            if not isinstance(node, dict) or part not in node:
                raise SpecError(f"unresolvable $ref {ref!r}")
            node = node[part]
        return node

    def _unwrap_nullable(self, schema: dict, stack: tuple) -> tuple[dict, bool, tuple]:
        nullable = bool(schema.get("nullable"))  # OpenAPI 3.0 spelling
        # 3.1 / FastAPI spelling: anyOf: [{...}, {type: null}]
        for key in ("anyOf", "oneOf"):
            options = schema.get(key)
            if isinstance(options, list):
                non_null = [o for o in options if not (isinstance(o, dict) and o.get("type") == "null")]
                if len(non_null) < len(options):
                    nullable = True
                if len(non_null) == 1:
                    inner, _, stack = self._resolve(non_null[0], stack)
                    merged = {k: v for k, v in schema.items() if k != key}
                    schema = {**inner, **merged}
        # 3.1 type list spelling: type: [string, null]
        if isinstance(schema.get("type"), list):
            types = [t for t in schema["type"] if t != "null"]
            nullable = nullable or len(types) < len(schema["type"])
            schema = {**schema, "type": types[0] if len(types) == 1 else "any"}
        return schema, nullable, stack

    def _merge_all_of(self, schema: dict, stack: tuple) -> tuple[dict, list[str], tuple]:
        """Properties + required list of an object schema, with allOf parts merged in."""
        properties = dict(schema.get("properties") or {})
        required = list(schema.get("required") or [])
        for part in schema.get("allOf") or []:
            resolved, _, part_stack = self._resolve(part, stack)
            part_props, part_required, _ = self._merge_all_of(resolved, part_stack)
            properties = {**part_props, **properties}
            required += part_required
        return properties, required, stack

    @staticmethod
    def _type_of(schema: dict, has_properties: bool) -> str:
        declared = schema.get("type")
        if isinstance(declared, str):
            return declared
        if has_properties:
            return "object"
        if "items" in schema:
            return "array"
        return "any"

    def _flatten(self, schema: dict, prefix: str, parent_required: bool, depth: int, stack: tuple) -> list[FieldSpec]:
        properties, required, stack = self._merge_all_of(schema, stack)
        fields: list[FieldSpec] = []
        for name, prop in properties.items():
            path = f"{prefix}{name}"
            is_required = parent_required and name in required
            resolved, _, prop_stack = self._resolve(prop, stack)
            resolved, nullable, prop_stack = self._unwrap_nullable(resolved, prop_stack)
            nested_props, _, _ = self._merge_all_of(resolved, prop_stack)
            field_type = self._type_of(resolved, bool(nested_props))

            # (A recursive $ref resolves to a bare {"type": "object"}, so it is never expanded.)
            if field_type == "object" and nested_props and depth < MAX_DEPTH:
                fields += self._flatten(resolved, f"{path}.", is_required, depth + 1, prop_stack)
                continue

            # Keys written next to a $ref describe *this field* and win over the shared schema's.
            own = prop if isinstance(prop, dict) else {}
            example = own.get("example", resolved.get("example"))
            for examples in (own.get("examples"), resolved.get("examples")):
                if example is None and isinstance(examples, list) and examples:
                    example = examples[0]
            description = (own.get("description") or resolved.get("description")
                           or own.get("title") or resolved.get("title") or "")
            fields.append(
                FieldSpec(
                    path=path,
                    type=field_type,
                    format=resolved.get("format"),
                    description=str(description),
                    example=example,
                    required=is_required,
                    nullable=nullable,
                    enum=resolved.get("enum"),
                )
            )
        return fields

    def _register_entity(self, name: str, schema: Any, stack: tuple = ()) -> Entity | None:
        if name in self.entities:
            return self.entities[name]
        resolved, _, stack = self._resolve(schema, stack)
        properties, _, _ = self._merge_all_of(resolved, stack)
        if not properties:
            return None  # enums, primitives, empty objects: not entities
        entity = Entity(
            name=name,
            description=str(resolved.get("description") or ""),
            fields=self._flatten(resolved, "", True, 1, stack),
        )
        self.entities[name] = entity
        return entity

    # -- endpoints -------------------------------------------------------------

    def _endpoint(self, method: str, path: str, op: dict) -> Endpoint:
        request_entity, _ = self._body_entity(
            ((op.get("requestBody") or {}).get("content") or {}), self._inline_name(method, path, op, "Request")
        )
        response_entity, is_list = None, False
        responses = op.get("responses") or {}
        for code in sorted(responses, key=lambda c: (not str(c).startswith("2"), str(c))):
            if str(code).startswith("2") or code == "default":
                content = (responses[code] or {}).get("content") or {}
                response_entity, is_list = self._body_entity(
                    content, self._inline_name(method, path, op, "Response")
                )
                if response_entity:
                    break
        return Endpoint(
            method=method.upper(),
            path=path,
            operation_id=op.get("operationId"),
            summary=str(op.get("summary") or op.get("description") or ""),
            request_entity=request_entity,
            response_entity=response_entity,
            response_is_list=is_list,
        )

    def _body_entity(self, content: dict, inline_name: str) -> tuple[str | None, bool]:
        media = content.get("application/json")
        if not isinstance(media, dict) or "schema" not in media:
            return None, False
        schema, ref_name, stack = self._resolve(media["schema"])
        is_list = False
        if schema.get("type") == "array" or "items" in schema:
            is_list = True
            schema, ref_name, stack = self._resolve(schema.get("items") or {}, stack)
        name = ref_name or inline_name
        entity = self._register_entity(name, schema, stack)
        return (entity.name if entity else None), is_list

    @staticmethod
    def _inline_name(method: str, path: str, op: dict, suffix: str) -> str:
        base = op.get("operationId") or f"{method}_{path}"
        words = re.split(r"[^A-Za-z0-9]+", str(base))
        return "".join(w[:1].upper() + w[1:] for w in words if w) + suffix
