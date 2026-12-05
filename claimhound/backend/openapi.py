"""The claim agent's operations as an OpenAPI document, for the AgentCore Gateway to serve as tools.

    uv run python -m claimhound.backend.openapi https://<function-url> > agent-api.json

Only the operations tagged "agent" are included. The document is written as OpenAPI 3.0 with
nullable fields rather than 3.1's `anyOf [..., null]`, and the authentication headers are left out of
the operations' inputs: the Gateway adds the agent's API key itself, as a bearer token, from
AgentCore Identity.
"""

from __future__ import annotations

import json
import sys
from typing import Any

from fastapi import FastAPI

AUTH_HEADERS = {"x-api-key", "authorization"}
# JSON Schema keywords that OpenAPI 3.0's schema objects don't allow (Pydantic emits some of them,
# such as propertyNames for a dict keyed by an enum). No field in the API has any of these names.
NOT_IN_OPENAPI_30 = {
    "propertyNames",
    "prefixItems",
    "unevaluatedProperties",
    "unevaluatedItems",
    "contentMediaType",
    "contentEncoding",
    "$schema",
    "$defs",
    "dependentRequired",
    "dependentSchemas",
    "if",
    "then",
    "else",
    "contains",
    "minContains",
    "maxContains",
}


def agent_openapi(app: FastAPI, server_url: str) -> dict[str, Any]:
    full = app.openapi()
    paths: dict[str, Any] = {}
    for path, operations in full["paths"].items():
        kept = {
            method: _without_auth_headers(operation)
            for method, operation in operations.items()
            if "agent" in operation.get("tags", [])
        }
        if kept:
            paths[path] = kept
    schemas = full.get("components", {}).get("schemas", {})
    used = _referenced(paths, schemas)
    document = {
        "openapi": "3.0.3",
        "info": {"title": "ClaimHound agent API", "version": full["info"]["version"]},
        "servers": [{"url": server_url.rstrip("/")}],
        "paths": paths,
        "components": {
            "schemas": {name: schemas[name] for name in sorted(used)},
            "securitySchemes": {"agentKey": {"type": "http", "scheme": "bearer"}},
        },
        "security": [{"agentKey": []}],
    }
    return _to_openapi_30(document)


def _without_auth_headers(operation: dict[str, Any]) -> dict[str, Any]:
    params = [
        p
        for p in operation.get("parameters", [])
        if not (p.get("in") == "header" and p.get("name", "").lower() in AUTH_HEADERS)
    ]
    trimmed = {key: value for key, value in operation.items() if key != "parameters"}
    return {**trimmed, "parameters": params} if params else trimmed


def _referenced(node: Any, schemas: dict[str, Any], found: set[str] | None = None) -> set[str]:
    found = set() if found is None else found
    if isinstance(node, dict):
        ref = node.get("$ref")
        if isinstance(ref, str) and ref.startswith("#/components/schemas/"):
            name = ref.rsplit("/", 1)[1]
            if name not in found:
                found.add(name)
                _referenced(schemas.get(name, {}), schemas, found)
        for value in node.values():
            _referenced(value, schemas, found)
    elif isinstance(node, list):
        for value in node:
            _referenced(value, schemas, found)
    return found


def _to_openapi_30(node: Any) -> Any:
    """`anyOf: [X, {type: null}]` becomes X with `nullable: true`; `const` becomes a one-value enum."""
    if isinstance(node, list):
        return [_to_openapi_30(value) for value in node]
    if not isinstance(node, dict):
        return node
    node = {key: _to_openapi_30(value) for key, value in node.items()}
    options = node.get("anyOf")
    if isinstance(options, list):
        real = [option for option in options if option != {"type": "null"}]
        if len(real) < len(options):
            rest = {key: value for key, value in node.items() if key != "anyOf"}
            if len(real) == 1:
                only = real[0]
                if "$ref" in only:  # a $ref can't carry siblings in 3.0: wrap it
                    return {**rest, "allOf": [only], "nullable": True}
                return {**only, **rest, "nullable": True}
            return {**rest, "anyOf": real, "nullable": True}
    for bound in ("Minimum", "Maximum"):  # 3.1's numeric exclusive bounds are 3.0's flags
        value = node.get(f"exclusive{bound}")
        if isinstance(value, int | float) and not isinstance(value, bool):
            node = {**node, bound.lower(): value, f"exclusive{bound}": True}
    node = {key: value for key, value in node.items() if key not in NOT_IN_OPENAPI_30}
    if "const" in node:
        node = {**{k: v for k, v in node.items() if k != "const"}, "enum": [node["const"]]}
    if "examples" in node and isinstance(node["examples"], list):
        node = {k: v for k, v in node.items() if k != "examples"}
    return node


if __name__ == "__main__":
    from claimhound.backend.app import create_app
    from claimhound.backend.db import make_engine

    url = sys.argv[1] if len(sys.argv) > 1 else "https://example.lambda-url.us-east-1.on.aws"
    print(json.dumps(agent_openapi(create_app(make_engine("sqlite://")), url), indent=1))
