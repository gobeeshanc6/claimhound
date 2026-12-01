"""The keep-or-roll-back rule, in code so neither the improver nor a hopeful handler can bend it.

A new version is compared with the current one on the held-out set, averaged over its runs. It is kept
when it is no worse than the current version on every measure, allowing each measure's tolerance, and
better than it on at least one measure by more than that measure's noise. Anything else is rolled back.
"""

from __future__ import annotations

from dataclasses import dataclass
from statistics import mean
from typing import Any

from pydantic import BaseModel


@dataclass(frozen=True)
class Measure:
    key: str
    label: str
    higher_is_better: bool
    noise: float  # a change smaller than this could be chance
    tolerance: float  # how much worse it may get while something else improves


# One claim in a 38-claim set moves a rate by 2.6 points: that is the noise for the rates.
MEASURES = [
    Measure("accuracy", "accuracy", True, noise=0.03, tolerance=0.0),
    Measure(
        "cost_of_mistakes_per_claim", "cost of mistakes a claim", False, noise=5.0, tolerance=0.0
    ),
    Measure("straight_through_rate", "straight-through rate", True, noise=0.03, tolerance=0.0),
    Measure("judge_grade", "judge's grade", True, noise=0.15, tolerance=0.1),
    Measure(
        "model_cost_per_claim_usd", "model cost a claim", False, noise=0.0005, tolerance=0.0005
    ),
    Measure("seconds_per_claim", "time a claim", False, noise=3.0, tolerance=5.0),
]


class Verdict(BaseModel):
    keep: bool
    reasons: list[str]
    current: dict[str, float]
    candidate: dict[str, float]


def averaged(runs: list[dict[str, Any]]) -> dict[str, float]:
    """The mean of each measure over several runs' metrics."""
    return {
        m.key: round(mean(float(run[m.key]) for run in runs if run.get(m.key) is not None), 4)
        for m in MEASURES
        if any(run.get(m.key) is not None for run in runs)
    }


def judge_change(
    current_runs: list[dict[str, Any]], candidate_runs: list[dict[str, Any]]
) -> Verdict:
    current, candidate = averaged(current_runs), averaged(candidate_runs)
    worse, better = [], []
    for m in MEASURES:
        if m.key not in current or m.key not in candidate:
            continue
        gain = candidate[m.key] - current[m.key]
        if not m.higher_is_better:
            gain = -gain
        if gain < -m.tolerance:
            worse.append(f"{m.label} got worse: {current[m.key]} to {candidate[m.key]}")
        elif gain > m.noise:
            better.append(f"{m.label} improved: {current[m.key]} to {candidate[m.key]}")
    if worse:
        return Verdict(keep=False, reasons=worse, current=current, candidate=candidate)
    if not better:
        return Verdict(
            keep=False,
            reasons=["No measure improved by more than its noise."],
            current=current,
            candidate=candidate,
        )
    return Verdict(keep=True, reasons=better, current=current, candidate=candidate)
