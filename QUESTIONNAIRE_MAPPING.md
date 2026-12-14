# Questionnaire mapping and profile contract

The mapping defines how questionnaire choices become a server-side preference
profile. The matcher consumes this profile to rank its versioned pack inventory.
See [scoring and allocation](PACK_MATCHER.md).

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
- `data/sorrad_selected_questions_v3.json` and `data/questionnaire_mappings/v3.json`:
  bank v3 adds the aromatic family preference in question 851 and orchid as a
  liked or disliked note in questions 871 and 881. Aromatic measures recorded
  `mainAccords` strength. Orchid measures presence of note ID `154`. The new
  choices use strong evidence (`1.0`). Bank v3 keeps the six-question schedule.
- `data/questionnaire_mappings/v4.json` binds version 4 to the same question
  definitions and signals as v3, with a different six-question assignment policy.

Deploy the v4-compatible API to every instance, then publish the bank in the
intended environment from the repo root:

```bash
python -m app.services.questionnaire import --version 4
python -m app.services.questionnaire stats --version 4
```

Import publishes an immutable bank using the existing collections and index.
The staged flow uses the latest published supported bank for new assignments
and the saved bank and mapping for existing ones. Bank v4 takes effect for
new assignments on import. The `/catalog-v2` preview uses the bundled bank
and mapping and can exercise the new schedule before publication.
Flow v2 keeps `TESTER_SELECTION_FLOW_VERSION=2` independently of the bank version.

## Allocation

The base form starts with question 131, uses one question from olfactory_preferences (anchor 1),
one from the eligible desired_identity/sensory_preferences/fragrance_behavior
sections (anchor 2), plus three distinct unused sections. The existing atomic
sequence allocation is retained. The anchored schedule rotates anchor-2 sections and
covers all 30 pairs of (anchor-2 section, remaining section triple) per 30-form
block. Each role rotates its questions independently: anchor 1, each anchor-2
section, and each free section. Prefix counts within each role/group differ
by at most one; combined counts need not be equal because anchors are favored.
The five questions after gender are deterministically rotated. Historical
allocation does not need to be scanned. Research-only questions are still
eligible for free slots; no extra cap is imposed. The balance applies to
assignments, not answers received. Bank v4 then replaces the first displayed
question from personality, visual preferences, or lifestyle with question 861
(disliked fragrance family). If the initial form already contains question 861,
the replacement is question 851 (preferred fragrance family). This leaves six
distinct question IDs, including two from olfactory preferences. The preview
applies the same replacement to a randomly sampled base form in memory.

## Server-only profile interface

For direct offline use:

```python
from app.services.questionnaire.mapping import build_profile, load_mapping

mapping = load_mapping(4)  # defensive copy; cached validated data
# questions: the six public definitions in displayed order
# answers: {"131": "masculine", ...} with all six IDs, string keys and values
profile = build_profile(questions, answers, questionnaire_version=4)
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
order ID and revision fields. Live matching reads this saved profile for both
the initial attempt and retries. Legacy bank assignments have `profile=None`
and keep their original questions and answers.

The result writer preserves the profile and checks current catalog eligibility,
count, uniqueness, revision and deadline. Public selection endpoints expose
the assigned form and selectable products. The standalone preview exports the
matcher diagnostics for a synthetic form without saving responses. See the
[production flow](QUESTIONNAIRE_FLOW.md).

## Tests

```bash
python -m unittest tests.test_questionnaire_mapping tests.test_questionnaire_bank tests.test_questionnaire_cache tests.test_questionnaire_flow_rules tests.test_catalog_preview -v
python -m unittest tests.test_questionnaire_flow -v
```

Use the existing opt-in MongoDB tests against disposable development databases
as documented in QUESTIONNAIRE.md and QUESTIONNAIRE_FLOW.md. They are necessary
to verify actual persistence, concurrency and API behavior before rollout.
