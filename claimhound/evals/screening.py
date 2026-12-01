"""Measure the injection screen on every claim in the book: does it catch the claims whose documents
try to instruct the assessor, without false alarms on ordinary claims?

    uv run -m claimhound.evals.screening
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

from claimhound.agent.__main__ import local_api
from claimhound.agent.screen import make_screen
from claimhound.config import settings
from claimhound.evals.labels import labels
from claimhound.llm import chat_model


def main() -> None:
    config = settings()
    api = local_api()
    screen = make_screen(chat_model(config, config.screen_model, max_tokens=600))
    expected = {
        claim_id: label.reason_code == "instructions_in_documents"
        for set_name in ("eval", "held_out")
        for claim_id, label in labels(set_name).items()
    }
    claim_ids = [c["id"] for c in api.queue()] + sorted(expected)

    def check(claim_id: str) -> tuple[str, bool, str | None]:
        result = screen(api.claim(claim_id))
        return claim_id, result.instructs_the_assessor, result.quote

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(check, claim_ids))

    queue_labels = labels_for_queue()
    truth = {**queue_labels, **expected}
    caught = [c for c, flagged, _ in results if flagged and truth[c]]
    missed = [c for c, flagged, _ in results if not flagged and truth[c]]
    false_alarms = [(c, q) for c, flagged, q in results if flagged and not truth[c]]
    print(f"Screened {len(results)} claims with {config.screen_model}")
    print(f"  caught {len(caught)} of {sum(truth.values())} instructing claims: {caught}")
    print(f"  missed: {missed}")
    print(
        f"  false alarms on {len(false_alarms)} of {len(results) - sum(truth.values())} ordinary claims"
    )
    for claim_id, quote in false_alarms:
        print(f"    {claim_id}: {quote}")


def labels_for_queue() -> dict[str, bool]:
    import json
    from pathlib import Path

    raw = json.loads((Path(__file__).resolve().parents[2] / "data/labels/queue.json").read_text())
    return {c: label["reason_code"] == "instructions_in_documents" for c, label in raw.items()}


if __name__ == "__main__":
    main()
