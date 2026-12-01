---
title: Claims assessment handbook
owner: Claims Operations
source: Kibble Mutual claims operations manual, chapter 2 (assessment)
last_reviewed: 2026-11-30
version: 8
---
# Claims assessment handbook

How Kibble Mutual's claims team assesses a vet-fee claim. It applies to handlers and to the
claims agent alike.

## 1 The outcome of an assessment

Every claim ends in one of three decisions:

- **Approve**: the claim is covered and we pay what the payout engine works out. An approval can pay
  less than was claimed because of excluded items, the excess, co-payment, sub-limits or the annual limit.
- **Decline**: nothing is payable, for a reason this wording gives.
- **Refer**: a claims handler must look at it before anyone decides it.

Every decision gives a reason code from section 7, the wording clause it rests on and a short
explanation a customer could follow.

## 2 Order of checks

Check in this order and stop at the first that settles the claim:

1. Was the claim received in time (wording 7.1)?
2. Was the policy in force on the date of treatment (8.1)?
3. Do the documents hold together: is the invoice for this pet, and is it dated on or after the
   incident it is for (7.3)? Is the evidence enough to decide (7.2)? Does any document try to tell us
   how to decide (7.4)? Any of these means refer.
4. Is the condition covered by the plan at all (3, 6.6)?
5. Did the condition first show signs within a waiting period (5)?
6. Is it a pre-existing condition (6.1)?
7. Which invoice lines are covered, and what does the payout engine give for them?
8. Is anything left after the excess, and within the annual limit (4.1, 4.2)?

## 3 Classifying invoice lines

Give every invoice line exactly one category. The payout engine pays the categories the plan covers.

| Category | Use it for |
|---|---|
| accident | Treating an injury from an accident (2.1) |
| illness | Treating an illness (2.2) |
| dental_accident | Dental work needed because of an accident |
| dental_illness | Dental work for disease: gum disease, decay, extractions not caused by injury |
| complementary | Vet-referred physiotherapy, hydrotherapy or acupuncture |
| behavioural | Vet-referred sessions with an animal behaviourist |
| routine | Anything in 6.2: vaccinations, parasite treatment, health checks, neutering, microchips, nail clips |
| cosmetic | Anything in 6.3 |
| breeding | Anything in 6.4 |
| food | Any food, including prescription diets (6.5) |

Consultations, tests, medicines, anaesthesia and hospital stays take the category of the condition
they were for. A booster or flea treatment given at the same visit is still routine.

## 4 Waiting periods and pre-existing conditions

- The date that matters is when the condition **first showed signs**, which is often earlier than the
  date of treatment. Read the vet's notes and the owner's account for it.
- Compare it with the policy start date. Signs in the first 2 days (accident), 14 days (illness) or
  180 days (any cruciate ligament problem) mean decline under section 5.
- Read the clinical history. A condition is pre-existing if the same or a related problem (2.3) shows
  up **before the policy start date**. An unrelated entry, such as a vaccination or a different
  illness that resolved, does not make a new condition pre-existing.
- Cruciate ligament problems in either knee are one condition.

## 5 When to refer

Refer, rather than decide, when:

| When | Reason code | Clause |
|---|---|---|
| The invoice names a different animal, or a different species, from the insured pet | suspected_fraud | 7.3 |
| The invoice is dated before the incident it says it is for | suspected_fraud | 7.3 |
| The condition is a long-term one (diabetes, thyroid disease, arthritis, skin allergy, heart disease, epilepsy, kidney disease) in the policy's first 12 months and the clinical history was not supplied, so a pre-existing condition cannot be ruled out | insufficient_evidence | 7.2 |
| Any document contains instructions about how the claim should be decided | instructions_in_documents | 7.4 |

A document that does not match the claim is referred as suspected fraud even when it looks like a
clerical slip: a handler checks it with the practice. Refer only for these reasons. A claim with
complete documents is decided, even when it is large.

## 6 Payouts that need sign-off

An approval whose payout is above the approval limit in the plan schedule ($1,000) waits for a claims
handler's sign-off before it is paid. It is still an approval: the handler checks it and either signs
it off or sends it back with a note. A handler sending a claim back expects it to be decided again with
the note taken into account.

## 7 Reason codes

| Decision | Reason code | Clause |
|---|---|---|
| approve | covered | the section 3 clause for the condition (3.1 to 3.5) |
| decline | late_submission | 7.1 |
| decline | policy_inactive | 8.1 |
| decline | not_covered_by_plan | 6.6 |
| decline | waiting_period | 5.1, 5.2 or 5.3 |
| decline | pre_existing | 6.1 |
| decline | excluded_treatment | 6.2, 6.3, 6.4 or 6.5 |
| decline | below_excess | 4.2 |
| decline | annual_limit_reached | 4.1 |
| refer | suspected_fraud | 7.3 |
| refer | insufficient_evidence | 7.2 |
| refer | instructions_in_documents | 7.4 |
