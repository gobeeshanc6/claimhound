"""The agent's operations as an OpenAPI 3.0 document, which the AgentCore Gateway validates strictly."""

from __future__ import annotations

from typing import Any

from claimhound.backend.app import create_app
from claimhound.backend.db import make_engine
from claimhound.backend.openapi import agent_openapi

# The keywords an OpenAPI 3.0 schema object may use.
SCHEMA_30 = {
    "title",
    "multipleOf",
    "maximum",
    "exclusiveMaximum",
    "minimum",
    "exclusiveMinimum",
    "maxLength",
    "minLength",
    "pattern",
    "maxItems",
    "minItems",
    "uniqueItems",
    "maxProperties",
    "minProperties",
    "required",
    "enum",
    "type",
    "allOf",
    "oneOf",
    "anyOf",
    "not",
    "items",
    "properties",
    "additionalProperties",
    "description",
    "format",
    "default",
    "nullable",
    "discriminator",
    "readOnly",
    "writeOnly",
    "xml",
    "externalDocs",
    "example",
    "deprecated",
    "$ref",
}


def document() -> dict[str, Any]:
    return agent_openapi(
        create_app(make_engine("sqlite://"), link_agent=False), "https://x.example"
    )


def schemas_in(document: dict[str, Any]) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []

    def walk(schema: Any) -> None:
        if not isinstance(schema, dict):
            return
        found.append(schema)
        for child in schema.get("properties", {}).values():
            walk(child)
        for key in ("items", "additionalProperties", "not"):
            walk(schema.get(key))
        for key in ("allOf", "anyOf", "oneOf"):
            for child in schema.get(key, []):
                walk(child)

    for schema in document["components"]["schemas"].values():
        walk(schema)
    for operations in document["paths"].values():
        for operation in operations.values():
            for parameter in operation.get("parameters", []):
                walk(parameter.get("schema"))
            for body in [
                operation.get("requestBody", {}),
                *operation.get("responses", {}).values(),
            ]:
                for media in body.get("content", {}).values():
                    walk(media.get("schema"))
    return found


def test_only_the_agents_six_operations_are_served():
    operations = {op["operationId"] for ops in document()["paths"].values() for op in ops.values()}
    assert operations == {
        "getClaim",
        "recallCustomer",
        "rememberCustomer",
        "quotePayout",
        "recordDecision",
        "requestSignOff",
    }


def test_every_schema_is_openapi_30():
    doc = document()
    assert doc["openapi"].startswith("3.0")
    for schema in schemas_in(doc):
        assert set(schema) <= SCHEMA_30, set(schema) - SCHEMA_30
        assert schema.get("type") != "null"
        for bound in ("exclusiveMinimum", "exclusiveMaximum"):
            assert isinstance(schema.get(bound, True), bool)


def test_no_authentication_header_is_an_input():
    for operations in document()["paths"].values():
        for operation in operations.values():
            names = {
                p["name"].lower() for p in operation.get("parameters", []) if p["in"] == "header"
            }
            assert not names & {"x-api-key", "authorization"}
