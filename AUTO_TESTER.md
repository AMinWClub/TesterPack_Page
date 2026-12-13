# Automatic tester allocation on expiry

Base: `fac170e8def756d8d8b2cb79b0055d00f03b967e` (TesterPack_Page main).

Deploy both worker changes together, including `data/auto_tester/`. No extra
runtime Python packages, migrations, collections or recurring commands. Existing
selection indexes are required. Enable
explicitly in the actual `.env` used by **both** cron processes:

```dotenv
TESTER_AUTO_SELECTION_ENABLED=true
```

The existing `--once` and `--release-paid-timeout` commands continue to run on
schedule. `TESTER_SELECTION_COUNT` remains unchanged; automatic allocation has
its own fixed ten-scent capacity. The flag defaults to false for safe rollout;
false restores the prior state-only expiry behaviour. Do not mix old and new
worker versions or flags during rollout. Dry-run and paid-date backfill remain
read-only with respect to allocation; dry-run counts expiry candidates, not
successful allocations.

## Data and policy

- `data/auto_tester/catalog.json`: PID order, gender classification, canonical
  aliases, commercial metadata and source-file hashes. `distance.f32.zlib` is
  the research `working_distances.npz` **distance** matrix, stored as compressed
  little-endian float32 (not a newly estimated distance). The loader checks its
  SHA-256, size, symmetry, diagonal and range. The source formula is `combined`.
- Both Excel files' first two gender sheets supply commercial candidates (all
  200 source rows map to the research IDs/aliases). Conversion uses reported
  purchase rate (purchases divided by recommendations with a subsequent order),
  repeat uses repeat-buyer volume rank and repeat-order/all-order rate. Scores
  blend volume rank and within-sheet rate percentile equally. The third repeat
  rate-only sheet is not used as it lacks PID. No rates are extrapolated.
- Gender classification follows the supplied commercial workbook method:
  sum female+moreFemale and male+moreMale votes; compare both to unisex.
  Unisex-dominant/tied/unknown fragrances are **not** counted in strict male or
  female quotas. Ten male, ten female, or exactly four male/six female for mix.
  Order labels accepted by `request_gender()` include male/female/mix and
  common Persian equivalents, including `تستر عطرهای مردانه`,
  `تستر عطرهای زنانه`, and `تستر عطرهای میکس` (also with
  `( هم زنانه هم مردانه )`). Explicit no-tester/blank/missing releases as before.
  Unknown nonempty values require review instead of guessing.
- History: query the actual orders collection by normalized phone variants,
  exclude current and historical `product_id`, and map historical
  `recommended_products` names to canonical PIDs through all `products_api`
  and legacy `products` names/labels (including unavailable products). Exclude
  known cancelled/unpaid states; otherwise conservatively include old records
  even without date_paid, and allocated-but-not-yet-shipped testers. Ambiguous
  name matches exclude every matched scent; unresolved historical names defer.
  Four audited duplicate-URL aliases are treated as the same scent.
- Stock: existing `eligible_products()` rule on `products_api` with exact source
  names, no duplicate PID rows or ambiguous scent names. This is eligibility,
  not a reservation of ten physical units.
- Target three conversion and three repeat roles with distinct products, then
  four flexible slots. Under scarcity use the largest feasible role quota,
  prioritizing both types and balance. At least one commercial scent is mandatory;
  never reduce the gender or total quota, or allow excluded scents.
- Hybrid objective: `0.45 * minimum_pair_distance + 0.40 * mean_pair_distance +
  0.15 * mean_commercial_score`. Six seeded greedy starts, exact remaining-quota
  feasibility, then up to two same-gender local-swap passes. This is a bounded
  heuristic, not a proof of global optimality.

## Writes and failures

On expiry, the full `tester_auto_selection` audit is stored once on the
existing `tester_selections` document, matched by the actual order `_id` in
`order_id`. It includes canonical/physical PIDs, exact `selected_names`, the
original requested gender, algorithm/data versions, quotas and score. Existing
customer status, questionnaire, token, draft and receipt fields remain intact.
If the payment timeout has no selection document, an audit-only document is
upserted with `status="auto_only"`, `required_count=10`, `created_at` and a
unique non-token `token_hash` sentinel (`auto-only:...`) to satisfy the existing
unique non-sparse token index. It has no valid public token or token version.

The audit is frozen **before** the order is released. Both workers use the same
unique order index and majority writes; concurrent allocation attempts reuse the
first persisted winner. The existing unique `order_id` and `token_hash` indexes
must be present (run `--create-indexes` if missing). No index is created during
allocation. The payment worker still needs no SMS credentials or token secret.

One conditional order update then writes `recommended_products` (exact names),
`tester_gender` (one of `تستر اتوماتیک مردانه`, `تستر اتوماتیک زنانه`,
`تستر اتوماتیک میکس`, according to the original request),
`tester_auto_selected_at` (MongoDB server time) and `state="not_seen"` together.
Successful customer submissions still use `تستر انتخابی`. Automatic result labels
are not accepted as fresh request labels. **No `tester_auto_selection` object is written
to the order.** The timestamp on the order is authoritative evidence of a committed
auto allocation; an audit without that timestamp is only a prepared intent,
not proof of dispatch. No cross-document transaction or post-release write is
required. On retry the frozen audit is reused and its exact choices revalidated
against current history, gender and stock. If a frozen choice is no longer
eligible the order stays pending for review; do not silently replace the audit.
To discard an invalid prepared intent manually, stop both release workers,
verify the order is still pending with no auto timestamp/recommendations or
customer receipt, and remove only `tester_auto_selection` on that selection
before retrying. Never reset a committed allocation.

The existing expiry guard, exact pending state, and selection evidence are
preserved; input phone, product list, gender and field existence/value/type are
checked again. Existing nonempty recommendations are preserved, and malformed/
null/empty existing recommendations or inconsistent evidence require review.
No customer receipt is manufactured. The customer submit path is unchanged.
An expired unfinished customer draft is not reused.

When a valid full pack cannot be made, the order remains pending, error count
increases, and a reason code is logged (no customer data). The paid worker
sets a five-minute `tester_auto_retry_at` on allocation errors to avoid
starving later orders. The SMS release already advances by keyset. Fix the
catalog/history/stock issue, then retry. Do not disable the flag as a normal
fallback if guaranteed selection is required.

## Verification / rollout

```bash
python -m unittest tests.test_auto_tester -v
python -m unittest tests.test_tester_release tests.test_paid_timeout -v
```

Run the repository's full suite and MongoDB integration suite before enabling
in production. Inspect actual `tester_gender`, cancellation statuses and legacy
`products` schema/permissions on a staging database. Ensure the orders
collection has an index on `phone` (do not create automatically at runtime).
Test actual production/fulfillment consumption of `tester_gender` and names.
The original system's indexed phone lookup is retained; historical formatting
outside the explicit variants (e.g. arbitrarily spaced/hyphenated strings) must
be normalized upstream or migrated for complete exclusion. The change fences
concurrent writes to the same order, but does not serialize different orders
with the same phone; simultaneous allocations for two distinct orders may use
the same scent until the other allocation is visible. No real orders were used
in development.
