# Pack Matcher v1.2 and live allocation

Run the existing server and open `/catalog-v2` to try the six-question form, pack allocation, and manual catalog. The preview checks inventory and keeps selections in memory. Developers can call the separate read-only `POST /api/tester/preview/match` endpoint for the full ten-perfume match, ranking, mapping fingerprint, and scores.

## Data
`data/tester_packs.json` is the versioned inventory of 28 packs, with gender, group label and 280 source slots. Preview and live requests share the 60-second process-local cache over the targeted `fragrantica_products` query. String PID takes precedence over its numeric representation. Missing eligible core features return a retryable 503. Preview scores are null when an item's active scoring fields are all missing. Partially known perfumes retain neutral imputation in the score.

## Scoring
- Build the profile with the mapping for the assigned questionnaire version and its existing evidence weights (1/.7/.35).
- Gender filters packs only. For every eligible core perfume evaluate each signal using recorded accord strength / 100, tag weight / 3, binary note ID presence across all four note lists, ordinal proximity for scent categories, expected ordinal proximity from sillage votes, day/night share, or normalized longevity. Negative signals use 1 minus recorded presence/avoidance. Absence from a recorded list is not proof of physical absence; missing fields receive neutral .5.
- Deduplicate identical signals by strongest weight. First remove signals with missing values or no variation among known eligible core values from ranking. Then drop weaker conflicting same-field target values or overlapping positive/negative alternatives using only the remaining informative signals. Preserve all raw evidence (including direct dislikes) in the profile.
- Within a field/polarity, weighted-average satisfaction with maximum constituent weight as its total budget. This caps repeated signals; it is a provisional heuristic, not a calibrated probability. Across ordinary groups use weighted mean. Direct negative note/accord signals are excluded from that mean: risk is the maximum of their evidence weight × recorded presence (unknown presence remains .5). If both ordinary and direct-negative signals are active, the perfume score is `(ordinary_score + 2 * (1 - risk)) / 3`; with direct negatives alone it is `1 - risk`. This prioritizes explicit dislikes without excluding fixed packs or changing the core aggregation. Longevity is a tie-break only when primary signals exist (otherwise the sole ranking criterion).
- Pack score = 0.6 * mean(top two core scores) + 0.4 * mean(all four core scores). Other six perfumes never affect pack rank. Exact ties select uniformly at random; no informative signal uses random eligible pack and null score with explicit fallback flag. Evidence weight and counts are diagnostics, not confidence probabilities.

## Allocation

The production allocation algorithm gets the matched pack, individual matcher
scores, and fresh eligible product IDs from `products_api`. The table specifies
how many slots to fill from each band.

| Matcher capacity | Core | Near | Medium | Far |
|---:|---:|---:|---:|---:|
| 1 | 1 | 0 | 0 | 0 |
| 2 | 2 | 0 | 0 | 0 |
| 3 | 2 | 1 | 0 | 0 |
| 4 | 2 | 1 | 1 | 0 |
| 5 | 2 | 1 | 1 | 1 |
| 6 | 3 | 1 | 1 | 1 |
| 7 | 3 | 2 | 1 | 1 |
| 8 | 4 | 2 | 1 | 1 |
| 9 | 4 | 2 | 2 | 1 |
| 10 | 4 | 2 | 2 | 2 |

Core slots use descending score with randomized ties. The other bands use a
random order. Missing slots are filled from their own band first, then from the
nearest band with surplus eligible products. When two bands are equally near,
the band closer to Core is tried first. Both actual and canonical PIDs must be
unique. Product queries and final orders use the actual PID.

Production Flow v2 excludes the linked order's `product_id` values and their
known pack aliases from the available slots. An active saved match with a
purchased perfume keeps its other slots and fills the gap from the same pack
when possible. If that pack has insufficient stock, allocation falls back to
an eligible pack while reserving the customer's manual choices.

Allocation v2 attempts the original match first. Other packs are grouped by their
score and longevity tie-breaker using Matcher v1.2's strict `1e-9` tolerance for
both values. Groups follow the rank of their highest-ranked member and candidates
are shuffled within each group. When there are no informative signals, all
remaining gender-eligible packs are shuffled together. A successful fallback
records both pack IDs and the substitutions. Exhausting eligible packs returns
the retryable `pack_unavailable` error.

Final submission revalidates the frozen allocation. A stock loss at that point
returns a recoverable error and preserves the saved pack. The intended policy for
a future update is whole-pack replacement. See the [production questionnaire
flow](QUESTIONNAIRE_FLOW.md) for deployment, data, and API details.

## Production logs

The `uvicorn.error.pack_matcher` logger records matching start, saved result
reuse, concurrent attempts, lease acquisition and recovery, fallback, alternative
allocation, completion, and failures. Records contain UTC timestamps and
monotonic elapsed milliseconds. They include the internal selection ID and any
available version, capacity, signal, pack, and substitution fields. Errors include
the application error code and exception type. Records omit customer contact
details, tokens, answers, profiles, ranked candidate lists, and exception messages.

Each message contains a JSON object and the same fields are available as Python
`LogRecord` attributes. Standard Uvicorn and Gunicorn Uvicorn-worker handlers can
collect the messages in the service log, including under systemd. Enable INFO for
this logger or its parent in any custom logging configuration to capture routine
events. Recoverable errors use WARNING and unexpected failures use ERROR.

## Tests
`python -m unittest tests.test_pack_matching tests.test_pack_allocation tests.test_catalog_preview tests.test_questionnaire_mapping -v`
`node --check frontend/catalog-preview.js`

With a test DB, verify that `/catalog-v2` allocates its configured share, hides those items and aliases in the manual catalog, and offers a retry on stock failure. Use the diagnostic endpoint to inspect the full ten-perfume result.
