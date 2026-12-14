# Production questionnaire selection flow

## Deployment status

Version 1 remains the default and keeps the existing full manual selection UI.
Version 2 uses the same SMS link format and serves the questionnaire UI at that
link. The standalone `/catalog-v2` previews the same transition, manual catalog
and confirmation with a randomly generated form and in-memory selections.

The link's `flow_version` and total `required_count` are frozen on initial issuance
(`ensure_selection`, `$setOnInsert`). Existing links without a version are treated
as the historical flow; no migration is performed. Changing the environment does
not upgrade/downgrade already issued links. New v2 links store `customer_count =
ceil(total/2)` and `matcher_count = floor(total/2)`; the customer gets the extra
slot for odd totals. With a total of 1, the matcher is skipped after the form.
New v2 links accept a total of 1–21 (at most ten matcher slots). Version 1
continues to accept the original range of 1–498.

Deploy the API and worker with `TESTER_SELECTION_FLOW_VERSION=1` for an initial
rollout. Set the intended `APP_ENV` and publish the current bank as shown below. In staging, verify a newly
issued link can load its assigned form, match against eligible stock, and submit
the combined pack. To opt in for new production links, set
`TESTER_SELECTION_FLOW_VERSION=2` for the process that issues links and keep
`TESTER_SELECTION_COUNT` at 21 or less. Reverting the setting to 1 changes future
issuance. Already-issued v2 links still require the v2-capable API. The existing
Cron schedule, release rules, deadlines, collections and indexes apply.

## Bank and assignment

Deploy API code that supports questionnaire bank v4 on every instance before
publishing it in the target `APP_ENV`:

```bash
python -m app.services.questionnaire import --version 4
```

This is safe to repeat for the same bank. Before publication, new orders receive
the latest available prior bank. After publication, new assignments use bank v4
and its own sequence. Saved assignments use their original bank and schedule.
`TESTER_SELECTION_FLOW_VERSION=2` enables the staged flow independently of the
bank version. The first active authenticated context allocates the six questions.
Subsequent contexts read that same assignment. An expired or
awaiting-SMS context does not allocate a questionnaire. A deadline can expire
while an assignment is being allocated; that assignment may remain unused, but
the selection-stage mutation is deadline-guarded. Do not delete assignment rows.
Allocation balances forms assigned to visitors, not necessarily completed forms
or individual answers. Abandonment can still skew actual response counts; adaptive
response-based balancing and reporting are deliberately outside this phase.

## First open only

For links created after deployment, `opened_at` is absent until the first valid
`POST /api/tester/selection/context` (including a valid late/expired context).
MongoDB's `$currentDate` and `opened_at: {$exists: false}` atomically set it once.
Refreshes, repeat visits, and concurrent requests cannot overwrite it. No visit
counter, event collection, or last-open timestamp. This measures a valid context
request, not SMS delivery, human presence, or a bare GET/prefetch. Historical links
without `flow_version` are deliberately not backfilled (their true first open is
unknown). A direct submit request is not an open event.

## Selection state

All draft state is stored in `tester_selections`, not in the order document.
`status` keeps its existing operational meaning. V2 uses the independent
`flow_stage`: `not_started` → `questionnaire` → `matching` → `customer_selection`
→ `confirmation` → `completed`. Incomplete drafts can move from confirmation back
to customer_selection. `flow_revision` is an optimistic concurrency version. The
questionnaire stores immutable `version`, `question_ids`, a separate answer
`revision`, `answers` keyed by question ID (`value`, `answered_at`), `started_at`,
and `completed_at`. Every successful changed answer is saved immediately; a
changed answer replaces its previous value. This is not a history of clicks.

All draft mutations require the linked token, pending selection/order, an accepted
SMS, the existing effective deadline, the expected stage and revision. The MongoDB
write also compares the revision, stage, status, and server deadline atomically.
The existing order-level final write retains its own authoritative payment deadline
and pending guard. Since selection and order are separate documents on standalone
MongoDB, a concurrent external order-state change could leave a draft/assignment
behind, but cannot permit an invalid final order write. Drafts remain available in
our data even when the order is released without a customer submission.

## API contract (all paths under `/api/tester/selection/`)

All calls use JSON POST and the existing bearer-by-link token. The `context`
response is unchanged for v1; for v2 the `selection` object additionally contains
`flow_version`, `flow_stage`, `flow_revision`, split capacities, and saved
questionnaire/matcher/customer data as applicable. An active v2 context includes
`questions` with the assigned definitions and options. The UI restores those
questions, saved answers, and the customer draft from context. Matcher allocates
its share for the final order. Stage 2 excludes those items, the perfumes bought
in the linked order (`product_id`), and their known alias PIDs from the catalog.
The backend enforces the same exclusion on drafts and submission. The review,
confirmation, and selection counters show
the customer's manual selections and capacity.

| Endpoint | Body (in addition to `token`) | Behavior |
|---|---|---|
| `context` | none | First open, lazy assignment, recover state |
| `questionnaire/answer` | `revision`, `question_id`, `value` | Save a valid answer for an assigned question |
| `questionnaire/complete` | `revision` | Lock the six answers and profile, run matching, return current context |
| `match` | `revision` | Retry a pending match or return the already-completed selection |
| `draft` | `revision`, `pids` | Save entire current customer draft, including empty list |
| `submit` | `pids` | For v2, customer PIDs only, exactly matching the full saved draft; for v1, same full pack as before |

`revision` is the integer `selection.flow_revision` from the last response, NOT the
questionnaire's separate answer revision. On successful step updates the API returns
an updated context. On a `flow_changed`/409 or an ambiguous network error, reload
context and reconcile before retrying; stale writes cannot replace newer answers
or selections. Mutating a locked form is forbidden. `draft` rejects duplicate IDs,
invalid/out-of-stock catalog products and matcher-owned products. A full draft
moves to `confirmation`; a subsequent removal reopens customer_selection.

## Matching, persistence and retry

`questionnaire/complete` saves the profile and answer revision before running
Matcher v1.2. The coordinator reads trusted inputs through `matcher_input()`, uses
the shared perfume feature cache and targeted eligible-stock queries, and writes
the full allocation using `store_matcher_result()`. See the [mapping
contract](QUESTIONNAIRE_MAPPING.md) and [pack allocation rules](PACK_MATCHER.md).

The existing `tester_selections.matcher` object records the matcher version,
mapping and pack versions and SHA-256 fingerprints, allocation version, profile,
answer revision, original and allocated pack IDs, allocated pack score, fallback
reasons, signal and group counts, actual PIDs, source slots, substitutions, known
alias PIDs, names, and completion time. Full rankings and per-perfume scores are
transient. The public matcher object contains status, selected PIDs and names,
completion time, and canonical alias PIDs. In active Stage 2, the selection also
includes `purchased_excluded_pids` from the linked order. The browser applies all
three lists before building filter options, search results, counts, or pages.
The production selection logs are described in
[PACK_MATCHER.md](PACK_MATCHER.md).

A 30-second MongoDB lease limits concurrent matching attempts. The committed
write checks lease ownership, revisions, stage and deadline in the same selection
document. A lost response can be recovered through context or a repeated
`match`, which returns the saved result. If an active saved result includes a
bought perfume, the server replaces the conflicting slots and keeps eligible
manual choices. A purchased perfume in a saved manual draft is removed and
the customer can fill the slot again. The final submission keeps the full split
capacity. During an active attempt, a competing
request can receive `matching_in_progress` (409). A temporary data or stock
failure returns a retryable 503 and retains the locked answers and profile.
Refreshing at the matching stage restores the retry panel. The existing flow
handles expired, awaiting-SMS, invalid, and completed links.

Previously assigned bank-v1 forms retain their original questions and saved
answers. Those forms lack the anchored v2 profile. A nonzero-capacity link in that
state returns `unsupported_matcher_setup` if matching is requested and requires
support review.

## Final write and recovery

The v2 submit validates the saved full customer draft and the locked matcher
result, combines them in matcher-then-customer order, and revalidates all products
against live catalog data. If a matcher product becomes unavailable after
allocation, submission returns a recoverable error and preserves the frozen
selection. A future policy may replace the whole pack. On a successful write it
freezes `selection_breakdown: {matcher_pids,
customer_pids}` in the same atomic intent write as the existing `selected_pids`,
`selected_names`, and `expires_at`. The existing immutable submission/recovery
logic writes the same combined array of exact product names to
`preprocess_orders.recommended_products`, with the same existing release state,
marker and timestamp fields. A successful v2 receipt sets `flow_stage=completed`.
The success screen and refreshed receipt display only `selection_breakdown.customer_pids`.
The browser matches each PID to its saved name in the combined `selected_pids` and
`selected_names` arrays. The receipt is independent of current catalog names and
stock. Repeated v2 submit requests compare the saved customer
subset, not the full combined list. No draft, answer, or matcher result writes
anything to the order. If the customer abandons the flow, the existing release
logic applies and the original default tester type remains unchanged.

## Tests

```bash
python -m unittest tests.test_questionnaire_bank tests.test_questionnaire_flow_rules -v
python -m unittest tests.test_questionnaire_flow tests.test_selections tests.test_selection_history -v
# Use a development MongoDB connection with permission for isolated temporary DBs:
TESTER_RUN_QUESTIONNAIRE_FLOW_INTEGRATION=1 python -m unittest tests.test_questionnaire_flow_integration -v
```

The integration suite creates/drops a UUID-named test database, never the configured
application DB. It uses the real matcher and synthetic stock and fragrance features.
Historical regression fixtures omit the version field to exercise pre-deployment
links. To exercise both screen sizes and verify restoration and receipt rendering:

```bash
python -m tests.selection_preview --port 8791 --flow-v2
# In a second terminal:
node tests/test_questionnaire_frontend.cjs
```


## Performance follow-up

- Existing assignments still read their assignment row and verify its sequence and
  IDs. Validated immutable question banks are cached per database object and bank
  version, per process (300-second TTL, at most 16 entries). Responses receive deep
  copies of question definitions. Missing/invalid banks are not cached; after TTL
  expiry a failed refresh fails closed. New allocations and CLI import/stats keep
  their fresh bank checks. Do not edit an imported version in place.
- Successful mutations reuse their server-validated form for the response when
  its version and IDs still match. Token/order/status and the Mongo clock are read
  again after the write, but a second assignment lookup and a second complete
  context refresh are avoided. Deadline predicates, revisions and intent recovery
  are unchanged. This is not a cache of order state or customer answers.
- Draft, matcher-result and final submission product validation now query only
  the requested PID variants with the unchanged `PRODUCT_FILTER`, projecting
  only `pid` and `name`. No stock cache, limit, or duplicate suppression. Catalog
  browsing and existing personalized recommendations still use the full catalog.
  A non-unique index on `products_api.pid` is recommended if no suitable index
  already exists; inspect indexes and explain in the deployment database. No
  automatic DDL is performed by this patch.

```bash
python -m unittest tests.test_questionnaire_cache tests.test_questionnaire_bank tests.test_questionnaire_flow_rules -v
python -m unittest tests.test_questionnaire_product_lookup tests.test_questionnaire_flow tests.test_selections -v
```
