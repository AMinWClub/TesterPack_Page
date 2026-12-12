# Pack Matcher v1.2 and live allocation

Run the existing server, open `/catalog-v2`, and complete the six-question controlled-random form to preview a full ten-perfume pack. Its JSON export includes raw answers, the mapping fingerprint, ranked packs and individual scores for the chosen pack. This preview skips inventory validation and persistence. Live Flow v2 uses the same scoring with the order's saved profile and checks current inventory before allocating its share of the pack.

## Data
`data/tester_packs.json` is the versioned inventory of 28 packs, with gender, group label and 280 source slots. Preview and live requests share the 60-second process-local cache over the targeted `fragrantica_products` query. String PID takes precedence over its numeric representation. Missing eligible core features return a retryable 503. Preview scores are null when an item's active scoring fields are all missing. Partially known perfumes retain neutral imputation in the score.

## Scoring
- Reuse `build_profile` and v2 mapping (1/.7/.35), existing controlled random selection.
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

If a whole pack cannot meet the capacity, allocation tries the next permitted
pack in matcher ranking order. A successful fallback records both pack IDs and
the substitutions in the selection document. Exhausting eligible packs returns
a retryable `pack_unavailable` error, leaving the allocated list unset. Once the
allocation is saved, final submission revalidates its stock and never regenerates
it. See the [production questionnaire flow](QUESTIONNAIRE_FLOW.md) for deployment,
data, and API details.

## Tests
`python -m unittest tests.test_pack_matching tests.test_pack_allocation tests.test_catalog_preview tests.test_questionnaire_mapping -v`
`node --check frontend/catalog-preview.js`

With the live DB, verify `/catalog-v2` returns the 10 perfumes, gender filter, download, and retry on temporary DB failure. The original manual catalog still works separately.
