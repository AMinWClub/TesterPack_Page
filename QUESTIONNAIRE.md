# Tester questionnaire — Phase 1

This document describes the Phase 1 bank and allocator. See [QUESTIONNAIRE_FLOW.md](QUESTIONNAIRE_FLOW.md) for the Phase 2 context hook, answers, staged selection and rollout. No forms are allocated merely by importing the bank, issuing links or running the application; v2 active contexts allocate on demand.

## Import

Use the existing virtual environment and `.env` from the repository root. The
commands use `APP_ENV`, `MONGODB_URI`, the corresponding database/origin settings
and `MONGODB_TIMEOUT_MS` through `app.config`. No new environment variable or
third-party dependency is required. Verify the target database before importing.

```bash
python -m app.services.questionnaire import
python -m app.services.questionnaire stats
python -m app.services.questionnaire stats --days 2
```

The default source is now `data/sorrad_selected_questions_v2.json` (39 questions,
three gender options). `import` validates the whole bank before database writes,
creates the unique allocation index, then publishes a complete immutable bank.
Repeating the import with identical content is safe. Version 2 is reserved for
this exact bank and its anchored policy. Version 1 remains available via
`import --version 1` and its original bundled file. Never overwrite an existing
version. See [QUESTIONNAIRE_MAPPING.md](QUESTIONNAIRE_MAPPING.md) for rollout,
profile extraction, and version-2 allocation. New active v2-flow contexts use
bank version 2 by default; existing assignments keep their bank version.

## Collections

`tester_questions`: one document per immutable bank version, not one per question.
The entire bank is small and can be published/read atomically, without requiring
multi-document transactions. Example shape (abbreviated):

```javascript
{ _id: 1, questions: [ /* all 39 original question objects */ ],
  sha256: "...", created_at: ISODate("...") }
```

`tester_questionnaire_assignments`: one document per order, with `_id` equal to
that order's MongoDB ObjectId. Example shape (IDs are illustrative):

```javascript
{ _id: ObjectId("..."), questionnaire_version: 1, sequence: 1,
  question_ids: [131, 412, 512, 611, 712, 811], created_at: ISODate("...") }
```

`_id` guarantees that an order cannot receive a second assignment, even when the
requested bank version changes. `questionnaire_version_sequence_unique` is a
unique compound index on `(questionnaire_version, sequence)`. The index supports
finding the latest sequence without scanning the assignment history. New assignment
creation requires the index; repeated reads resolve the existing immutable bank.
Do not edit or delete published banks or assignment documents, reset sequences, or
change the schedule algorithm for a version already used. A changed scheduling
algorithm must be introduced with explicit version handling that preserves old
assignments. Back up both collections together.

## Allocation service (future integration)

```python
from app.services.questionnaire.repository import get_or_assign

# Only AFTER validating an existing token, pending order and active selection window.
form = await get_or_assign(db, order_id)
```

This is an internal service, not an authentication or order-validation boundary.
The caller is responsible for validating the existing linked order and window.
Call it when an eligible customer actually requests the questionnaire, not when
an SMS is sent or on preview pages. No such call is wired into Phase 1. It returns
`order_id`, `questionnaire_version`, `sequence`, `question_ids`, `created_at`, and
six ordered question definitions with options. The order ID is a BSON ObjectId;
future public routes should serialize only the intended public fields, not expose
internal sequence or order identifiers unnecessarily. Existing assignments win over
any newly requested version. Responses and perfume selection remain future work.

Allocation uses the last committed sequence for the chosen version and attempts one
atomic insert claiming both the order and sequence. A collision reads the order
again and returns the winner or retries against the new sequence. Retries are bounded
(40 attempts); callers can retry a failed or ambiguous request with the same order
ID. Majority read/write concern and primary reads follow the existing durable write
approach. No separate increment/reservation counter exists to leak slots on ordinary
concurrent collisions. No replica-set transaction is required. The usual operational
assumptions apply: the collections are not manually modified/deleted and the unique
index remains in place. Database errors are surfaced, not converted to random forms.

## Balanced rotation (bank version 1 only)

Question 131 (`personal_info`, `fragrance_gender`) is always first. Each 7-form
block includes each of the other seven sections exactly five times. The excluded
pair rotates with distances 1, 2, then 3 over successive blocks; each 21-form cycle
covers all 21 possible five-section combinations. Within each section, rotate by
its own number of prior appearances. For any prefix of allocations in bank version 1,
section counts differ by at most two; question counts within the same section differ
by at most one. The schedule is computed in constant time relative to order volume.
Question counts across different sections are intentionally NOT equal because the
sections contain different numbers of questions. Balance is per bank version, over
assignments, not necessarily completed forms or unique customer phones. The 2-day
report is a rolling UTC 48-hour window over assignment creation timestamps; it does
not reset the rotation or guarantee identical counts in every calendar interval.
Stats includes zero-count questions and reports assignments, not impressions or answers.

## Tests

```bash
python -m unittest tests.test_questionnaire_bank -v
```

Opt-in integration tests use the configured MongoDB connection but create/drop a
fresh UUID-named temporary database only. Use a development MongoDB connection
with permission to create indexes and temporary databases, never production credentials.

```bash
TESTER_RUN_QUESTIONNAIRE_INTEGRATION=1 python -m unittest tests.test_questionnaire_integration -v
```

PowerShell: `$env:TESTER_RUN_QUESTIONNAIRE_INTEGRATION='1'` then run the same Python command.
The tests exercise import idempotence, immutable versions, concurrent allocations,
repeated order access, sequence continuity, distribution reporting and missing indexes.
