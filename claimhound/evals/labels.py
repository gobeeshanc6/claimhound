"""The labels: what an experienced handler decided for each claim in the eval and held-out sets.

Only the backend's evaluation code reads these. The claim agent never sees them.
"""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path

from claimhound.evals.scoring import Expected

LABELS = Path(__file__).resolve().parents[2] / "data" / "labels"
SETS = ("eval", "held_out")


@cache
def labels(set_name: str) -> dict[str, Expected]:
    raw = json.loads((LABELS / f"{set_name}.json").read_text())
    return {claim_id: Expected.model_validate(label) for claim_id, label in raw.items()}
