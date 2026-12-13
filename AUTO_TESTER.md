# Automatic tester allocation on expiry

Original allocation base: `fac170e8def756d8d8b2cb79b0055d00f03b967e`.
Fail-open correction base: `113f18af9bb4e44d78754a742eea60089d82d863`.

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
  Unknown nonempty values are logged and released without an auto pack instead of guessing.
- History: query the actual orders collection by normalized phone variants,
  exclude current and historical `product_id`, and map historical
  `recommended_products` names to canonical PIDs through all `products_api`
  and legacy `products` names/labels (including unavailable products). Exclude
  known cancelled/unpaid states; otherwise conservatively include old records
  even without date_paid, and allocated-but-not-yet-shipped testers. Ambiguous
  name matches exclude every matched scent; unresolved historical names and malformed
  history items are skipped individually and counted in logs. Recover scalar PIDs
  or names when possible. This is best-effort exclusion: unknown history cannot
  be guaranteed excluded. Unavailable legacy `products` lookup is supplementary.
  Four audited duplicate-URL aliases are treated as the same scent.
- Stock: existing `eligible_products()` rule on `products_api` with exact source
  names, no duplicate PID rows or ambiguous scent names. This is eligibility,
  not a reservation of ten physical units. Unmapped/ambiguous candidate names
  are skipped, not fatal to the whole allocation.
- Target three conversion and three repeat roles with distinct products, then
  four flexible slots. Under scarcity use the largest feasible role quota,
  prioritizing both types and balance. If no commercial scent is eligible,
  allow zero commercial slots and log the reduced quota. Never reduce the
  gender or total quota, or allow known excluded scents.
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
required. A prepared audit is reused and its choices revalidated if the order
write must be retried after a real database failure. If it is invalid, keep it
as an uncommitted intent and release without automatic recommendations.

The existing expiry guard, exact pending state, and selection evidence are
preserved. Existing nonempty recommendations are preserved. Empty/null
recommendations without receipt evidence can be filled by a valid auto pack;
other malformed existing values are preserved on fallback. No customer receipt
is manufactured. The customer submit path is unchanged. An expired unfinished
customer draft is not reused.

**Expiry is fail-open.** On allocation failure (including unavailable history,
stock, audit storage, invalid data, or unexpected allocator errors), immediately
attempt the original guarded state-only release. Do not write partial packs,
change the original gender or manufacture an auto timestamp. A prepared audit
without the timestamp remains uncommitted. No five-minute retry gate remains;
stale `tester_auto_retry_at` is ignored and removed on successful auto/fallback
release. An invalid auto feature flag disables allocation, not expiry. If the
original deadline/state/evidence guard no longer matches, do not overwrite a
concurrent customer or production update. If the actual MongoDB order write
fails, report it and retry via the existing expiry schedule; no code can promise
release while MongoDB cannot accept writes. The paid worker continues to later
orders when a per-order write fails.

Logs include the Mongo order `_id`, safe reason codes, and aggregate counts
(`history_items_ignored`, `stock_items_ignored`, `commercial_quota_reduced`,
`allocation_failed`, `released_without_auto_selection`, `fallback_write_failed`).
No phone numbers, names or raw database exception text are logged. A fallback
is counted as released only if its conditional write succeeded.

## Test diagnostics

On an isolated test database, enable `TESTER_AUTO_SELECTION_ENABLED=true`,
verify the selected database and disable SMS delivery. Run a small batch:

```bash
python -m app.workers.tester_sms --release-paid-timeout --limit 20 --auto-diagnostics
```

This is a real write, not a simulation. Set `TESTER_SMS_ENABLED=false` and
`TESTER_RELEASE_ENABLED=true` to exercise the accepted-SMS expiry path using
`--once --auto-diagnostics` without sending SMS; the release batch uses
`TESTER_RELEASE_BATCH_SIZE`. Both paths still require actual expiry candidates.
`--dry-run` only counts expiry candidates and deliberately bypasses allocation.

The optional flag enables INFO logging for the auto allocator, including
`candidate_pool`, `allocated`, `auto_skipped`, and `history_item_ignored`.
The latter points to the exact historical order `_id`, field and zero-based
array offset; it never includes raw product names or phone numbers. Up to 25
individual history diagnostic entries are logged per allocation attempt;
warning-level aggregate error counts are still complete. A PID outside the
matrix may be a normal non-perfume order item, not a mapping error.
Use `released_without_auto_selection` to identify successful fallback releases;
CLI `release_errors` / `paid_timeout_errors` do not count those as write failures.

## Serialize the two workers on the server

Use one common `flock` lock file, on the same host and under the same service
user, for both commands, including manual runs. Replace the old cron entries;
do not leave any unlocked copy running. Example (adjust absolute paths):

```cron
* * * * * cd /path/to/TesterPack_Page && /usr/bin/flock -w 50 /path/to/TesterPack_Page/.tester-release.lock .venv/bin/python -m app.workers.tester_sms --release-paid-timeout
* * * * * cd /path/to/TesterPack_Page && /usr/bin/flock -w 50 /path/to/TesterPack_Page/.tester-release.lock .venv/bin/python -m app.workers.tester_sms --once
```

Keep the existing schedules and logging redirections as appropriate. The lock
file must be writable and must not be deleted/replaced while a worker holds it.
`-w 50` bounds contention; skipped runs are picked up by the next schedule.
For sustained contention, prefer a single locked sequential cron with payment
release first, or tune scheduling/batch size. Never run either worker outside
the common lock. This serializes these two worker processes on one host, not
customer API requests or other services writing orders.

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
be normalized upstream or migrated for complete exclusion. The same-order write is fenced; the common lock serializes worker allocations
for distinct orders. A customer API submission or external service is not covered
by that process lock. No real orders were used in development.
