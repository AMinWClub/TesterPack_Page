# Automatic tester allocation V2 on expiry

Original allocation base: `fac170e8def756d8d8b2cb79b0055d00f03b967e`.
Fail-open correction base: `113f18af9bb4e44d78754a742eea60089d82d863`.

Deploy both workers together with `data/auto_tester/` and `data/default_packs/`.
Publish the initial MongoDB snapshot explicitly as described below. Keep the
existing selection indexes. There are no new runtime packages or schedules. Enable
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

## Routing and purchase research

Both accepted-SMS expiry and the independent 70-minute paid timeout call the
same AutoRelease. Timely customer submissions retain `تستر انتخابی` and their
saved recommendations. For eligible expired orders with an empty recommendation
slot, the route is:

1. Classify `preference` if at least one fragrance has two or more independent
   purchases and at least 50% of all order–fragrance events. Otherwise use
   `general`. Total events count once per normalized fragrance per order,
   including the current paid order, with no lookback window. At most two
   fragrances can qualify.
2. For preference customers, minimize distance to one reference within each
   gender quota. With two mapped references, dynamic programming considers
   disjoint assignments within each gender and combines the tables at exactly
   five scents per reference. Equal costs favor higher commercial scores.
   A reference can be sold out. With one usable reference use it for all ten.
   Record the unavailable PIDs. With no usable reference or a failed allocation
   continue to the default pack.
3. General customers start with the effective default pack. Choose the pack of
   the requested gender with the fewest unusable items. An order-ID seeded
   shuffle breaks ties. Reserve all valid originals first. Each replacement
   keeps the removed item's gender. For a commercial item try its own list
   in source rank order, then the other list, then nearest matrix neighbor.
   For an olfactory pack go straight to the nearest neighbor of the removed PID.
4. Missing, unreadable, invalid, future-only or unrepairable configurations
   go to the original Hybrid Diversity algorithm. A pack that fails final
   validation cannot be committed. Exhaustion triggers guarded state-only release.

The original `fragrance_research_v2.py` and preference report were available
for inspection. Segmentation uses the case-sensitive `id` prefixes OR and IP,
a valid paid ISO string or BSON datetime through now, and the original
duplicate-order filter. Composite cancelled states are excluded case-insensitively,
as are known unpaid, failed and refunded states. Duplicate valid order IDs are
discarded within the customer's retrieved history. Require aligned `product_id`
and `product_name` arrays. Keep names containing `عطر`, excluding `شمع`
and tester packs (`پک` or `بسته` with `تستر`). Skip explicit nonpositive
quantities when the quantity array is aligned. Unknown quantity or volume does
not disqualify an item. Full names are Unicode-normalized with Persian letters,
whitespace, case and pipe spacing normalized. Merge matching names and known
PID aliases, preferring an in-matrix identity. Outside-matrix fragrances count
toward share and can qualify as favorites.

This is a product-name heuristic. Inconsistent labels can miss a scent or merge
two scents. The research used a separate order snapshot. The worker uses one
indexed phone query on the configured order collection, normally
`preprocess_orders`, plus the current document. Confirm that this collection
contains the full history and the research fields. Duplicate IDs across different
phones and missing archived orders cannot be detected from this query.
The exclusion pass is intentionally broader and independent of those positive
preference filters. In particular known purchases from undated legacy orders
still block a scent. Neither missing stock nor an incomplete pack relaxes exclusions.

## Publishing default packs

### Version 2 · olfactory packs

[data/default_packs/v2.json](data/default_packs/v2.json) becomes eligible after
import at **2026-12-15 00:00 UTC** (03:30 Tehran). Each original PID belongs
to the high-conversion dataset. Each item contains only a string `pid`.
All three packs use `olfactory` repair. A missing item is replaced by the
nearest eligible same-gender scent in the full matrix, preserving valid
originals and customer exclusions. A replacement can fall outside the
conversion dataset.

| Pack | Gender | Canonical PIDs in order |
| --- | --- | --- |
| M1 | men | 5811, 7725, 6843, 7647, 7575, 7598, 6389, 7079, 7693, 5315 |
| W1 | women | 5804, 6409, 5817, 5993, 7248, 5338, 5257, 4380, 7494, 7509 |
| X1 | mix (4 men, 6 women) | 5901, 6389, 7079, 5315, 5247, 6409, 6085, 7259, 5257, 5252 |

### Version 1 · commercial packs

The original seed remains [data/default_packs/v1.json](data/default_packs/v1.json).
It uses the original conversion workbook's **within-gender rank**. Both workbook
SHA-256 hashes were checked against the bundled metadata. The first ten rows of
each conversion sheet met the matrix gender, uniqueness and live stock criteria
at seed verification. All items have role `conversion`. Ranks run left to right.
Men's conversion rows 14 and 15 map product codes 6204 and 4189 to the
same research PID 6204. The bundled Hybrid row keeps its original score and
rank metadata. Commercial replacement uses `source_rank=14`, the first
occurrence. Duplicate men's repeat identities 6086 and 6204 already use
their first ranks (12 and 9).

| Pack | Gender | Conversion ranks | Canonical PIDs |
| --- | --- | --- | --- |
| M1 | men | 1–10 | 5562, 7263, 7745, 5811, 7712, 7038, 7725, 6843, 6225, 7272 |
| W1 | women | 1–10 | 6072, 6944, 5247, 5261, 5804, 5392, 5840, 6409, 5248, 5480 |
| X1 | mix | men 1–4, women 1–6 | 5562, 7263, 7745, 5811, 6072, 6944, 5247, 5261, 5804, 5392 |

### Validation and publication

Each input contains a positive integer `version`, timezone-qualified ISO
`effective_from` at millisecond precision, and a complete `packs` array.
Version 1 has one pack per gender. Later versions support multiple packs of
each gender. Give each pack a unique `pack_id` (1–48 ASCII letters, digits,
hyphens or underscores), a `gender` of men, women or mix, a `strategy` and
ten distinct canonical fragrances in `items`. For `commercial`, every item
contains a string `pid` and `role` of conversion or repeat. For `olfactory`,
each item contains only `pid`. Unknown PIDs, alias duplicates, wrong quotas,
missing genders and invalid structures invalidate the whole snapshot.
Run the schema validator and the V2 tests offline. The tests additionally
verify exact composition, conversion membership and all 30 replacement slots.

```bash
python -m app.workers.default_packs --validate data/default_packs/v2.json
python -m unittest tests.test_auto_allocation.DefaultPackV2Tests -v
```

Confirm `APP_ENV` and `MONGODB_URI` point to the intended environment before
running the import. The existing V1 document stays unchanged.

```bash
python -m app.workers.default_packs --import data/default_packs/v2.json
python -m app.workers.default_packs --inspect
```

`--inspect` shows the currently effective snapshot. To inspect the stored V2
document even before activation, run this read-only query in the same environment.

```bash
python -c "from app.config import MONGODB_URI, MONGODB_DB_NAME; from pymongo import MongoClient; from bson.json_util import dumps; print(dumps(MongoClient(MONGODB_URI)[MONGODB_DB_NAME].tester_default_packs.find_one({'version': 2}), indent=2))"
```

Only import creates indexes and inserts a single complete document including
`created_at` and MongoDB `_id`. Identical reimports are idempotent. Conflicting
content for an existing version is rejected. Publish corrections as new complete
versions, including rollbacks. No scheduled publisher exists. At first use per
worker run the latest effective date at or before MongoDB `$$NOW` wins, with
higher version breaking ties. The snapshot or failure is cached for that run.
Changes become visible on the next run. Stock is always read per order.

Grant the publisher find, insert and createIndex on `tester_default_packs`
and permission to create the collection if absent. Grant workers find only
on this collection. Withhold update and delete permissions on published
versions. Indexes are unique `{version: 1}` and
`{effective_from: -1, version: -1}`. Keep existing order find/update,
products_api and legacy products read access, notification permissions,
and tester_selections find, listIndexes, insert and update permissions.

## Shared constraints and Hybrid Diversity fallback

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
  The four audited duplicate-URL aliases and workbook alias 4189 → 6204
  are treated as equivalent identities.
- Stock: existing `eligible_products()` rule on `products_api` with exact source
  names, no duplicate PID rows or ambiguous scent names. This is eligibility,
  not a reservation of ten physical units. Unmapped/ambiguous candidate names
  are skipped, not fatal to the whole allocation.
- Only for Hybrid Diversity, target three conversion and three repeat roles with distinct products, then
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
original requested gender, algorithm/data versions, and strategy details. Existing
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

New audits identify `algorithm=auto-allocation-v2`, the original `segment`
and actual `strategy` (preference, default_pack or hybrid_fallback). They include
`total_purchase_events`, `reference_perfumes` with purchase counts and shares,
`unavailable_reference_pids` and chronological `fallback_reasons`. Preference
audits store the per-PID reference assignment and distance. Default audits store
`pack_id`, `pack_version`, `pack_strategy` and replacements with original and
replacement PIDs, reason and method. Hybrid retains quotas and score. Frozen
`hybrid-v1` audits use their existing validation and are never migrated.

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

Only after a successful state-only release on allocation error, try a bounded
250 ms write of `tester_auto_failure` to an existing selection. It cannot replace
a prepared audit, a previous failure, or submitted/submitting evidence. No
selection is created for this optional record. Failure to save it is logged.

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
`customer_segment` (event and reference counts), `reference_outside_matrix`,
`preference_allocated`, `default_pack_selected` (version, ID, preserved and
replaced counts), `default_pack_replacement` (reason and method),
`allocation_fallback` (strategy, next strategy and reason),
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
python -m unittest tests.test_auto_tester tests.test_auto_allocation -v
python -m unittest tests.test_tester_release tests.test_paid_timeout -v
python -m pytest -q tests
# Only on an isolated local MongoDB with test credentials and delivery disabled
APP_ENV=local TESTER_RUN_MONGO_INTEGRATION=1 TESTER_RUN_CATALOG_INTEGRATION=1 ZAYA_ENABLED=false TESTER_AUTO_SELECTION_ENABLED=false python -m pytest -q tests/test_tester_release_integration.py tests/test_catalog_integration.py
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
by that process lock. Verify the default pack import with `--inspect`, both
expiry paths and their logs on staging. Confirm history completeness and stock
before enabling both workers. The auto integration fixtures enable the switch
locally for their own cases. Production stock and order field shapes were
checked read-only. Publication and release tests used disposable MongoDB data.
