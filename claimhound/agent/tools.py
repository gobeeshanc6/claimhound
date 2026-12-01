"""The claim agent's tools.

The document tools come from the context layer's MCP server, described as the server describes them.
Pricing and memory go through the backend, the system of record.
"""

from __future__ import annotations

from typing import Annotated, Any

from langchain_core.tools import BaseTool, ToolException, tool
from langgraph.prebuilt import InjectedState

from claimhound.agent.client import BackendRejected, ClaimsAPI
from claimhound.backend.schemas import LineCategory
from claimhound.context.client import ContextClient


def make_tools(api: ClaimsAPI, context: ContextClient) -> list[BaseTool]:
    @tool
    def quote_payout(
        lines: list[LineCategory], claim_id: Annotated[str, InjectedState("claim_id")]
    ) -> dict[str, Any]:
        """Classify every invoice line of this claim and get the payout the payout engine works out.

        Give each line_no exactly one category. Returns a quote_id (cite it in an approval), the payout
        and the steps of the calculation.
        """
        try:
            quote = api.quote(claim_id, [line.model_dump(mode="json") for line in lines])
        except BackendRejected as rejected:
            raise ToolException(str(rejected)) from None
        return {
            "quote_id": quote["id"],
            "payout": quote["payout"],
            "lines": [
                {
                    "line_no": line["line_no"],
                    "category": line["category"],
                    "covered": line["covered"],
                }
                for line in quote["lines"]
            ],
            "steps": quote["steps"],
        }

    @tool
    def recall_customer_history(
        claim: Annotated[dict[str, Any], InjectedState("claim")],
    ) -> list[str]:
        """What Kibble Mutual remembers about this customer's earlier claims, oldest first.

        Earlier claims can matter: a condition claimed before is not new, and they explain payments
        already made this policy year.
        """
        remembered = api.memories(claim["customer"]["id"])
        return [memory["text"] for memory in remembered] or ["No earlier claims are remembered."]

    return [*context.langchain_tools(), quote_payout, recall_customer_history]
