"""The claim agent's tools: reading the governed documents and pricing a classification."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from langchain_core.tools import BaseTool, ToolException, tool
from langgraph.prebuilt import InjectedState

from claimhound.agent.client import BackendRejected, ClaimsAPI
from claimhound.backend.schemas import LineCategory
from claimhound.context import documents


def make_tools(api: ClaimsAPI) -> list[BaseTool]:
    @tool
    def search_policy_documents(query: str) -> list[dict[str, Any]]:
        """Search Kibble Mutual's policy wording and claims assessment handbook.

        Returns the best-matching numbered sections, each with a snippet. Read a section in full with
        read_policy_section before relying on it.
        """
        return [hit.model_dump() for hit in documents.search(query)]

    @tool
    def read_policy_section(
        document: Literal["policy_wording", "claims_handbook"], section: str
    ) -> str:
        """Read one numbered section in full, for example document="policy_wording", section="6.1".

        A top-level number such as "2" reads a whole handbook section.
        """
        try:
            found = documents.read_section(document, section)
        except KeyError as missing:
            raise ToolException(str(missing)) from None
        return f"{document} {found.id} {found.title}\n\n{found.text}"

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

    return [search_policy_documents, read_policy_section, quote_payout]
