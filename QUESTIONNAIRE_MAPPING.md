# Questionnaire mapping and profile contract

This update does not implement the matcher. Candidate packs, catalog-field
normalization, positive/negative scoring, signal deduplication, fallback,
confidence, diversity, ranking, and replacement of unavailable picks remain
responsibilities of the future matcher.

## Files and deployment

- `data/sorrad_selected_questions.json`: untouched legacy bank v1.
- `data/sorrad_selected_questions_v2.json`: identical bank except question 131
  has `masculine`, `feminine`, `all` with the supplied labels.
- `data/questionnaire_mappings/v2.json`: supplied mapping, preserving all
  signals, weights, rationale, research-only answers and proposed rules.
  `source_sha256` is updated to the canonical fingerprint of the actual v2 bank;
  `original_source_sha256` retains the original reference, and
  `questionnaire_version: 2` binds it to the new bank. Mapping version remains
  `draft-v2`. The proposal status is not a claim of empirical validation.

Use the existing environment, from the repo root:

```bash
python -m app.services.questionnaire import --version 2
python -m app.services.questionnaire stats --version 2
```

Import creates an immutable version-2 document, using the existing collections
and index. It never edits v1. If v2 is already occupied by different data,
import refuses; do not delete or replace an assigned version. If v1 was manually
edited in MongoDB, check its integrity and historical assignments separately;
this patch does not repair or rewrite it. Back up before any manual migration.

No new environment setting, cron, dependency, collection or order field is needed.
Restart the web service to load the new code. Keep
`TESTER_SELECTION_FLOW_VERSION=1` until the real matcher and customer UI exist.
The preview works from local files even before the DB import; the real staged
flow requires the version-2 bank imported. An existing assignment is always
resolved using its stored version (v1 retains the original scheduler). Do not
edit the mapping or bank in place; introduce a new version and schedule for changes.

## Allocation

Question 131 is first, then one question from olfactory_preferences (anchor 1),
one from the eligible desired_identity/sensory_preferences/fragrance_behavior
sections (anchor 2), plus three distinct unused sections. The existing atomic
sequence allocation is retained. Version 2 rotates anchor-2 sections and
covers all 30 pairs of (anchor-2 section, remaining section triple) per 30-form
block. Each role rotates its questions independently: anchor 1, each anchor-2
section, and each free section. Prefix counts within each role/group differ
by at most one; combined counts need not be equal because anchors are favored.
The five questions after gender are deterministically rotated. Historical
allocation does not need to be scanned. Research-only questions are still
eligible for free slots; no extra cap is imposed. The balance applies to
assignments, not answers received. The preview instead uses the same anchor
eligibility with fresh random sampling, no database writes.

## Server-only profile interface

For direct offline use (including a future matcher lab):

```python
from app.services.questionnaire.mapping import build_profile, load_mapping

mapping = load_mapping()  # defensive copy; cached validated data
# questions: the six public definitions in displayed order
# answers: {"131": "masculine", ...} with all six IDs, string keys and values
profile = build_profile(questions, answers, questionnaire_version=2)
```

The engine checks the exact versioned question/option definitions, selected
values, and complete form. It returns `questionnaire_version`, `mapping_version`,
`mapping_sha256` (canonical JSON SHA-256), `filters.allowed_pack_genders`,
`positive_signals`, `negative_signals`, `raw_answers`. Each signal includes
`question_id`, `option_value`, `field`, `mode`, `values`, `evidence_level`,
`weight`, `polarity`. `raw_answers` retains selected value, displayed options
and matcher_use even when no scoring signal exists. An empty signal list is
valid; no matching or fallback recommendation is inferred. Profile extraction
is deterministic and never queries products or uses AI. The mapping is loaded
and validated once per process; output copies cannot mutate it.

In the real staged flow, `questionnaire/complete` stores this snapshot under
`tester_selections.matcher.profile` atomically with locking answers. Partial
answers continue to be saved exactly as before. The internal `matcher_input`
returns `profile` alongside the existing `required_count`, questions, answers,
order ID and revision fields. Legacy bank assignments have `profile=None`;
the caller must explicitly handle them, not silently apply the new mapping.

```python
from app.services.questionnaire.flow import matcher_input, store_matcher_result

inputs = await matcher_input(db, settings, token, revision)
# Your implementation chooses `pids` from the eligible pack/candidate policy.
# inputs['profile'] is the stored snapshot, inputs['required_count'] is the
# exact number of tester products to return, not a number of packs.
# await store_matcher_result(db, settings, token, inputs['flow_revision'],
#     answer_revision=inputs['answer_revision'], version='your-matcher-version', pids=pids)
```

The existing result writer preserves the snapshot and validates PIDs against
the current tester catalog, count, uniqueness, revision and deadline. If the
future pack universe differs from that catalog, revisit that eligibility
boundary explicitly. No new public endpoint is added; public context excludes
the internal profile. The preview remains local-only and does not persist
answers or invoke a matcher. `preprocess_orders.recommended_products` is unchanged.

## Tests

```bash
python -m unittest tests.test_questionnaire_mapping tests.test_questionnaire_bank tests.test_questionnaire_cache tests.test_questionnaire_flow_rules tests.test_catalog_preview -v
python -m unittest tests.test_questionnaire_flow -v
```

Use the existing opt-in MongoDB tests against disposable development databases
as documented in QUESTIONNAIRE.md and QUESTIONNAIRE_FLOW.md. They are necessary
to verify actual persistence, concurrency and API behavior before rollout.
