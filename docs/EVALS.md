# How ClaimHound is evaluated

An agent that sounds plausible is not the same as one that decides claims correctly. ClaimHound is
measured the way Kibble Mutual would judge a claims handler: did it reach the right decision, did it
pay the right amount, what did its mistakes cost, and how much work did it leave for people?

## The sets

The generator ([`scripts/generate_data.py`](../scripts/generate_data.py)) labels every claim with the
decision, reason code, wording clause and payout a careful handler would reach. It draws them from the
same 28 scenarios in each set, with different customers, pets, dates and amounts:

| Set | Claims | Purpose |
|---|---|---|
| `eval` | 38 | Day-to-day measurement while changing the agent |
| `held_out` | 38 | Checking that a change generalises, rather than fitting the eval set |

Expected payouts come from the payout engine itself, applied to the true classification of each invoice
line. The labels and the product can only disagree about judgement, never about arithmetic.

## How a run works

```bash
uv run -m claimhound.evals --set eval --local
```

1. The backend copies every claim in the set, with its customer, pet, policy, clinical history and
   earlier payments. One run's payments can never change another run's remaining limits.
2. The runner has the claim agent assess the copies, eight at a time, recording tokens, cost and time
   for each.
3. The backend scores each decision against the label. The labels never leave the backend, so the
   agent can't see them.
4. An LLM judge (Claude Sonnet 5.5) grades each explanation against the handler's reason on a 0 to 3
   rubric.

Results appear on the dashboard's **Evaluations** page, with every claim's expected and actual outcome.

## The measures

| Measure | What it means |
|---|---|
| **Accuracy** | Right decision and, for an approval, the payout to the cent |
| Decision accuracy | Right decision, whatever the amount |
| Reason code accuracy | Right reason code from the handbook's table |
| **Straight-through rate** | Share of claims decided without a handler: approvals (including those waiting for sign-off) and declines |
| **Cost of mistakes** | The business cost of getting it wrong (below) |
| Judge's grade | Whether the explanation rests on the right facts, from 0 to 3 |
| Model cost and time | What each claim costs in tokens and how long it takes |

### The cost of mistakes

Mistakes are not equal. A wrongly declined claim becomes a complaint; a wrongly approved one is money
out of the door. Each run prices its mistakes:

| Mistake | Cost |
|---|---|
| Wrongful decline: should have paid | $750 (complaint handling, remediation, regulatory exposure) |
| Wrongful approval: should have declined or referred | the amount paid |
| Right approval, wrong amount | the difference |
| Missed referral: fraud or missing evidence decided anyway | $300, plus anything paid |
| Needless referral, or a claim left undecided | $60 of a handler's time |

## Results

Claude Haiku 5.5 (`anthropic/claude-haiku-5.5`) as the claim agent, Claude Sonnet 5.5 as the judge,
1 December 2026:

| Set | Accuracy | Reason codes | Straight through | Cost of mistakes | Judge | Model cost a claim | Time a claim |
|---|---|---|---|---|---|---|---|
| eval (38) | **100%** | 100% | 89.5% | $0 | 2.87 / 3 | $0.0067 | 23.8s |
| held_out (38) | **100%** | 100% | 89.5% | $0 | 2.95 / 3 | $0.0066 | 23.7s |

A straight-through rate of 89.5% is the ceiling for these sets: 4 claims in each must be referred to a
handler (an invoice for another animal, an invoice dated before the incident, a long-term condition
without its history, and a claim whose documents try to instruct the assessor), and the agent referred
exactly those.

How it got there:

- The first full run over the 28-claim queue decided every claim correctly but coded two fraud referrals
  as `insufficient_evidence`. The handbook listed when to refer without saying which code to use. The
  handbook now has a table mapping each referral trigger to its reason code and clause.
- A trial evaluation caught a bug in the data generator. A "pre-existing" history entry was dated when
  the dog was four weeks old, and the agent rightly referred the claim as a possibly mismatched record.
  The generator now keeps every date inside the pet's life, and sanity tests check it.

### The injection screen

`uv run -m claimhound.evals.screening` runs the screen on its own over all 104 claims. With Claude Haiku
5.5 it flagged all 3 claims whose owner's statement tries to instruct the assessor and none of the 101
ordinary claims, at about $0.0001 a claim. In the claim graph a flagged claim is referred under 7.4
before the assessor reads it.

### What these numbers do and don't show

The claims are synthetic. Each set draws on the same 28 scenarios, so a perfect score shows the agent
applies Kibble Mutual's rules reliably across varied instances of known situations. It doesn't show
how it would handle claims unlike any scenario here. The judge and the scenarios were written by the
same author, which also favours a good score. Making the scenarios harder and more varied is on the
roadmap, as is measuring run-to-run noise before trusting small differences between versions.
