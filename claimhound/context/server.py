"""The context layer as an MCP server: Kibble Mutual's governed documents and plan schedule.

    uv run -m claimhound.context.server              # Streamable HTTP on 127.0.0.1:8020/mcp
    uv run -m claimhound.context.server --stdio      # for an MCP host such as Claude Desktop

Every answer carries its provenance: the owning team, the source and when it was last reviewed. The
business owns this content and the server is its only door, so the claim agent and any other MCP
client read the same rules, with the same audit trail of where they came from.
"""

from __future__ import annotations

import argparse
from typing import Any, Literal

import yaml
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from claimhound.context import documents
from claimhound.domain.plans import CONTEXT_DIR, schedule

server = MCPServer(
    name="kibble-context",
    instructions=(
        "Kibble Mutual's governed business context for pet-insurance claims: the policy wording, "
        "the claims assessment handbook and the plan schedule. Cite sections by number."
    ),
)


def _provenance(name: str) -> dict[str, Any]:
    document = documents.documents()[name]
    return {
        "owner": document.owner,
        "source": document.source,
        "last_reviewed": document.last_reviewed.isoformat(),
        "version": document.version,
    }


@server.tool(structured_output=True)
def list_documents() -> list[dict[str, Any]]:
    """List the governed documents available, with each one's owner, source and review date."""
    plan_meta, _ = yaml.safe_load_all((CONTEXT_DIR / "plans.yaml").read_text())
    listed = [
        {"document": name, "title": document.title, **_provenance(name)}
        for name, document in documents.documents().items()
    ]
    return [*listed, {"document": "plan_schedule", **plan_meta}]


@server.tool(structured_output=True)
def search_policy_documents(query: str) -> list[dict[str, Any]]:
    """Search Kibble Mutual's policy wording and claims assessment handbook.

    Returns the best-matching numbered sections, each with a snippet and its owner. Read a section in
    full with read_policy_section before relying on it.
    """
    return [
        {**hit.model_dump(), "owner": _provenance(hit.document)["owner"]}
        for hit in documents.search(query)
    ]


@server.tool(structured_output=True)
def read_policy_section(
    document: Literal["policy_wording", "claims_handbook"], section: str
) -> dict[str, Any]:
    """Read one numbered section in full, for example document="policy_wording", section="6.1".

    A top-level number such as "2" reads a whole handbook section.
    """
    try:
        found = documents.read_section(document, section)
    except KeyError:
        raise ToolError(f"There is no section {section!r} in {document}.") from None
    return {
        "document": document,
        "section": found.id,
        "title": found.title,
        "text": found.text,
        **_provenance(document),
    }


@server.tool(structured_output=True)
def get_plan(plan_id: Literal["ACCIDENT", "CLASSIC", "PREMIER"]) -> dict[str, Any]:
    """The plan schedule for one plan: annual limit, excess, what it covers, sub-limits, co-payment."""
    plan_meta, _ = yaml.safe_load_all((CONTEXT_DIR / "plans.yaml").read_text())
    plan = schedule().plan(plan_id)
    return {
        **plan.model_dump(mode="json"),
        "approval_limit": str(schedule().approval_limit),
        "waiting_periods_days": schedule().waiting_periods_days.model_dump(),
        "owner": plan_meta["owner"],
        "source": plan_meta["source"],
        "last_reviewed": str(plan_meta["last_reviewed"]),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Serve Kibble Mutual's context layer over MCP.")
    parser.add_argument("--stdio", action="store_true", help="talk over stdin/stdout")
    parser.add_argument("--port", type=int, default=8020)
    args = parser.parse_args()
    if args.stdio:
        server.run("stdio")
    else:
        server.run("streamable-http", port=args.port)


if __name__ == "__main__":
    main()
