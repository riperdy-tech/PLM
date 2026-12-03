# ADR-0046: Remove the cost ledger and its spending cap

- Status: accepted (owner, 2026-12-04), implemented
- Supersedes: the budget step of the external-write guard (ADR-0033 `ops` ledger tables,
  migration 0027), ADR-0041
- Migration: `0045_drop_cost_ledger`

## Context

Since R3 every live external write (P4 generation and imports, P7 upload, thumbnail and
playlist, P8 submission) needed a budget reservation against a persisted ceiling in
`ops.budget_ceilings`, priced by `ops.budget_rates`, recorded in `ops.budget_entries`.
In practice every write PLM makes costs nothing: the owner makes songs by hand (D10),
YouTube's API is free, and paid generation (`music.generate`) stays dry-run. The ledger
held only `$0` rates and a `$0` global ceiling that expired every month and stopped song
imports until it was renewed. The owner said on 2026-12-04 that they no longer use the
spending cap and asked for the whole ledger to be removed.

## Decision

- `plm_platform/ledger.py`, the `plm budget` commands and `PLM_BUDGET_LEDGER_CURRENCY`
  are removed. Migration `0045_drop_cost_ledger` drops the three `ops.budget_*` tables
  (their rows survive only in the approved pre-migration backup).
- The external-write guard keeps three conditions: a live execution policy, an
  unexpired owner grant, and an idempotency key. A live, granted write executes.
- Duplicate protection is each service's own record, as it already was underneath the
  ledger: P7's publish attempt (a stored upload session is resumed by asking YouTube how
  far it got; a stored video id, thumbnail flag or playlist item is never written again,
  and playlist placement always looks for the item before inserting it), P4's generation
  attempts (a paid call is journaled `SUBMITTED` before it is made; an import run is one
  transaction holding the plan row) and P8's release under its submission fingerprint.
- The pipeline's `write_costs` books every executed write at zero (`free_external_write`,
  USD) and every simulated one at zero (`simulated_no_spend`), so P9 still receives a
  cost record per unit.
- The hold reason `BUDGET_RESERVATION_REFUSED` stays in the hold policy and the Studio's
  explanations for old cases; nothing raises it any more.

## Consequences

- Song imports and uploads no longer stop when a monthly ceiling expires; only the
  owner's grants (`data/write-authorizations.json`) still expire.
- There is no spend cap. A future paid capability (e.g. real `music.generate`) would be
  booked at zero; making one live needs a new decision on how its cost is tracked.
- A paid P4 call is kept from being bought twice only by its journaled `SUBMITTED` row,
  which the API and CLI commit before the call (`checkpoint=session.commit`); an
  in-process caller without a checkpoint has no re-buy guard after a rollback.
- P8 (mock only today) loses the ledger's refusal of a second submission when the
  distributor accepted a release but the release row was not stored; a real distributor
  needs its own lookup before submitting.
