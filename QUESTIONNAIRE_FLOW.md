# Questionnaire selection flow — backend phase

## Deployment status

The existing frontend and matcher are unchanged. Leave
`TESTER_SELECTION_FLOW_VERSION=1` (the default) in production until the v2 UI and
real matcher are ready. Version 1 retains the current full manual selection;
new version-1 links also record their first validated context request. Version 2
is available for isolated development/API tests only. Do not issue v2 links to
customers yet: no matching algorithm or questionnaire UI has been connected.

The link's `flow_version` and total `required_count` are frozen on initial issuance
(`ensure_selection`, `$setOnInsert`). Existing links without a version are treated
as the historical flow; no migration is performed. Changing the environment does
not upgrade/downgrade already issued links. New v2 links store `customer_count =
ceil(total/2)` and `matcher_count = floor(total/2)`; the customer gets the extra
slot for odd totals. With a total of 1, the matcher is skipped after the form.
The original `TESTER_SELECTION_COUNT` bounds (1–498) remain unchanged.

No Cron schedule, release algorithm, selection deadline, frontend or
`preprocess_orders` contract changes. The only Cron-side code change is stamping
new selection documents at issuance. Restart/redeploy the API after applying.
The next Cron invocation uses the new issuance code. No new dependency is needed.

## Bank and assignment

Before testing v2, import the existing immutable bank into the correct APP_ENV:

```bash
python -m app.services.questionnaire import
```

This is safe to repeat for the same bank. Existing unique assignment index is
required. No assignment is created at SMS/link issuance. On the first active,
authenticated context request, the existing `get_or_assign` allocates the order's
six questions. Subsequent contexts read that same assignment. An expired or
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
`questions` with the assigned question definitions/options. The matcher PIDs in
`selection.matcher.selected_pids` are the exclusion list the future UI must remove
from the shared catalog; the backend rejects them even if a client sends them.
The public cached catalog itself remains unchanged.

| Endpoint | Body (in addition to `token`) | Behavior |
|---|---|---|
| `context` | none | First open, lazy assignment, recover state |
| `questionnaire/answer` | `revision`, `question_id`, `value` | Save a valid answer for an assigned question |
| `questionnaire/complete` | `revision` | Require all six valid answers, lock them, move to matching |
| `draft` | `revision`, `pids` | Save entire current customer draft, including empty list |
| `submit` | `pids` | For v2, customer PIDs only, exactly matching the full saved draft; for v1, same full pack as before |

`revision` is the integer `selection.flow_revision` from the last response, NOT the
questionnaire's separate answer revision. On successful step updates the API returns
an updated context. On a `flow_changed`/409 or an ambiguous network error, reload
context and reconcile before retrying; stale writes cannot replace newer answers
or selections. Mutating a locked form is forbidden. `draft` rejects duplicate IDs,
invalid/out-of-stock catalog products and matcher-owned products. A full draft
moves to `confirmation`; a subsequent removal reopens customer_selection.

## Matcher integration seam (server only)

There is deliberately no public route to post matcher output and no random/old
matcher fallback. After completion, an actual matcher will use:

```python
from app.services.questionnaire.flow import matcher_input, store_matcher_result

# Trusted server code, with a valid token and latest context revision.
inputs = await matcher_input(db, settings, token, revision)
# TODO: implement the real matcher with inputs["profile"], inputs["required_count"],
# etc. Version-1 bank assignments have profile=None and require explicit handling.
# Do NOT use placeholder results in production.
# Once the matcher has produced a real result:
# await store_matcher_result(db, settings, token, inputs["flow_revision"],
#     answer_revision=inputs["answer_revision"], version="real-model-version", pids=chosen_pids)
```

See [QUESTIONNAIRE_MAPPING.md](QUESTIONNAIRE_MAPPING.md) for the profile contract.
The internal result writer checks the exact count, uniqueness, answer revision,
stage and effective deadline. One result is committed; concurrent or stale
results cannot overwrite it. Both halves are currently validated against the
existing eligible tester catalog; the future matcher candidate universe has not
been specified. If a matcher pick becomes unavailable, final submission fails
closed with `products_unavailable`; no automatic replacement is implemented.
Define the real candidate/replacement/error policy with the matcher phase. A
failed/unimplemented matcher leaves the v2 flow in `matching`; production must
remain on v1 until those decisions and the UI are implemented.

## Final write and recovery

The v2 submit validates the saved full customer draft and the locked matcher
result, combines them in matcher-then-customer order, and revalidates all products
against live catalog data. It freezes `selection_breakdown: {matcher_pids,
customer_pids}` in the same atomic intent write as the existing `selected_pids`,
`selected_names`, and `expires_at`. The existing immutable submission/recovery
logic writes the same combined array of exact product names to
`preprocess_orders.recommended_products`, with the same existing release state,
marker and timestamp fields. No new order fields. A successful v2 receipt sets
`flow_stage=completed`. Repeated v2 submit requests compare the saved customer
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
application DB. Test fixture matcher results are intentionally synthetic and exist
only in tests. Historical regression fixtures explicitly omit the version field to
preserve tests of pre-deployment behavior. New link issuance and first-open behavior
have separate tests.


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
