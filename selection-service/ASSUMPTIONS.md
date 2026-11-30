# Assumptions and open questions

## Adopted from the board (A1–A7)

- A1: intake closes at the configured deadline; an organizer may close it explicitly.
- A2: coordinator makes the decision after the round's configured minimum reviews.
- A3: requested revision is represented as a new proposal version and requires review against that version.
- A4: confirmation period is configured by `CONFIRMATION_DAYS`; blank means no expiry deadline is set. Coordinators trigger expiry with `POST /confirmations/expire`.
- A5: the decision is stored and visible in the speaker view independently of email.
- A6: one round per conference edition (database unique constraint).
- A7: edition and account identifiers are external IDs; only needed proposal snapshots/IDs are stored.

## Open questions from the board

- Q1: obtain approval for the selected scope (submissions and review).
- Q2: per-speaker submission limit is unspecified; not enforced.
- Q3: minimum review count is supplied when creating each round; aggregation is a human coordinator decision, not an invented score formula.
- Q4: post-decision withdrawal is not enabled; accepted proposals decline participation, and confirmed proposals use the post-confirmation decline flow.
- Q5: confirmation duration is organizer configuration, not a hardcoded constant. An expiry sweep endpoint exists; no scheduled worker is included.
- Q6: replacement after a decline is a manual organizer/program responsibility; event tells the program to free the slot.
- Q7: authors are supplied in proposal content; account verification against an external author directory is not integrated. The submitting account is recorded separately and must appear among authors.
- Q8: substantive changes after deadline need committee approval. The MVP allows a new version only after a revision request, then requires committee approval before re-review.
- Q9: external adapters are local demos only; whether demos are acceptable for the course remains for the user/instructor.
- Q10: load, SLO, availability and recovery targets are unspecified.
- Q11: the MVP role source is the identity service's edition-scoped permission groups. How those groups will be provisioned from a production account/committee directory remains open.
- Q12: accounting is outside the selected context.
- Q13: in-progress access/review behavior after revocation is unspecified.

Additional implementation limitations are listed in README and TESTING.
