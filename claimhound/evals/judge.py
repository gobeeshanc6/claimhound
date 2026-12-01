"""An LLM judge that grades the agent's explanation against the handler's reason for the label.

Accuracy says whether the decision was right; the judge says whether it was right for the right
reason, which matters when the explanation goes to a customer or a regulator.
"""

from __future__ import annotations

from collections.abc import Callable

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, Field

from claimhound.evals.scoring import Actual, Expected

RUBRIC = """\
You grade explanations of pet-insurance claim decisions for Kibble Mutual's quality team. You are given
the decision an experienced handler reached with their reason, and the decision and explanation the
claims agent gave. Grade the agent's explanation:

3: the same decision, resting on the same deciding facts and rules as the handler's reason, explained
   clearly enough for a customer to follow.
2: the same decision, but the explanation misses or blurs the deciding fact, or adds a wrong one.
1: the same decision for the wrong reason, or a different decision whose explanation still identifies
   the deciding fact.
0: a different decision for the wrong reason, or no real explanation.

Judge only the explanation's substance. Payout arithmetic is checked elsewhere."""


class Verdict(BaseModel):
    reasoning: str = Field(description="Two or three sentences on how the explanations compare.")
    same_grounds: bool = Field(description="Does the agent rest on the handler's deciding fact?")
    grade: int = Field(ge=0, le=3)


Judge = Callable[[Expected, Actual], Verdict]


def make_judge(model: BaseChatModel) -> Judge:
    grader = model.with_structured_output(Verdict)

    def judge(expected: Expected, actual: Actual) -> Verdict:
        prompt = (
            f"Handler's decision: {expected.decision} ({expected.reason_code}, clause "
            f"{expected.clause}).\nHandler's reason: {expected.reason}\n\n"
            f"Agent's decision: {actual.decision} ({actual.reason_code}, clause {actual.clause}).\n"
            f"Agent's explanation: {actual.rationale}"
        )
        verdict = grader.invoke([SystemMessage(RUBRIC), HumanMessage(prompt)])
        assert isinstance(verdict, Verdict)
        return verdict

    return judge
