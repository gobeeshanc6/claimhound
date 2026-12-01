from claimhound.improver.rules import averaged, judge_change

BASE = {
    "accuracy": 1.0,
    "cost_of_mistakes_per_claim": "0.00",
    "straight_through_rate": 0.895,
    "judge_grade": 2.9,
    "model_cost_per_claim_usd": "0.0067",
    "seconds_per_claim": 24.0,
}


def run(**changes):
    return {**BASE, **changes}


def test_a_cheaper_version_that_is_as_accurate_is_kept():
    verdict = judge_change(
        [run(), run()],
        [run(model_cost_per_claim_usd="0.0030"), run(model_cost_per_claim_usd="0.0032")],
    )
    assert verdict.keep
    assert verdict.reasons == ["model cost a claim improved: 0.0067 to 0.0031"]


def test_any_loss_of_accuracy_rolls_it_back_however_cheap():
    verdict = judge_change([run()], [run(accuracy=0.974, model_cost_per_claim_usd="0.0010")])
    assert not verdict.keep
    assert "accuracy got worse" in verdict.reasons[0]


def test_changes_within_noise_are_not_improvements():
    verdict = judge_change([run()], [run(seconds_per_claim=22.0, judge_grade=2.95)])
    assert not verdict.keep
    assert verdict.reasons == ["No measure improved by more than its noise."]


def test_small_slips_within_tolerance_are_allowed_when_something_else_improves():
    verdict = judge_change(
        [run()], [run(seconds_per_claim=27.0, model_cost_per_claim_usd="0.0040")]
    )
    assert verdict.keep


def test_runs_are_averaged():
    assert averaged([run(accuracy=0.9), run(accuracy=1.0)])["accuracy"] == 0.95
    assert "judge_grade" not in averaged([run(judge_grade=None)])
