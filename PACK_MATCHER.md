# Pack Matcher V1 — isolated preview

Run the existing server, open `/catalog-v2`, and complete the existing six-question controlled-random form. The result is a complete ten-perfume fixed pack. A JSON download contains raw answers, mapping fingerprint, ranked packs, the chosen pack and its individual perfume scores. The old manual catalog remains an optional, independent UI test. No answers or results are written to MongoDB, and no order, SMS, token flow or existing purchase-history matcher is changed.

## Data
`data/tester_packs.json` is a versioned, compact copy of the management-approved `packs.json` (updated 2026-11-29T16:15:51.922Z): exact 28 pack IDs, gender, group label, 280 slots, 143 distinct PIDs, 94 distinct core PIDs. Only identification and band data are retained; no stale alternatives, distances, or audit fields. Do not replace fixed members silently. Live fragrance attributes are read from `fragrantica_products` via one batched `$in` query on cache miss (60-second process-local TTL). String PID takes precedence over numeric alias. Missing eligible core data blocks matching with 503. Missing exploratory scores are null. Stock and order submission are not checked because this is an isolated, read-only test. No new env settings or Mongo import required.

## Scoring
- Reuse `build_profile` and v2 mapping (1/.7/.35), existing controlled random selection.
- Gender filters packs only. For every eligible core perfume evaluate each signal using recorded accord strength / 100, tag weight / 3, binary note ID presence across all four note lists, ordinal proximity for scent categories, expected ordinal proximity from sillage votes, day/night share, or normalized longevity. Negative signals use 1 minus recorded presence/avoidance. Absence from a recorded list is not proof of physical absence; missing fields receive neutral .5.
- Deduplicate identical signals by strongest weight. Drop weaker conflicting same-field target values or overlapping positive/negative alternatives. Remove signals that have no variation among known eligible core values. Preserve raw evidence in the profile.
- Within a field/polarity, weighted-average satisfaction with maximum constituent weight as its total budget. This caps repeated signals; it is a provisional heuristic, not a calibrated probability. Across groups use weighted mean. Longevity is a tie-break only when primary signals exist (otherwise the sole ranking criterion).
- Pack score = 0.6 * mean(top two core scores) + 0.4 * mean(all four core scores). Other six perfumes never affect pack rank. Exact ties select uniformly at random; no informative signal uses random eligible pack and null score with explicit fallback flag. Evidence weight and counts are diagnostics, not confidence probabilities.
- This version is intentionally not a production stock allocator, demand-weighted policy or trained recommendation model. Versions and weights require real feedback validation.

## Tests
`python -m unittest tests.test_pack_matching tests.test_catalog_preview tests.test_questionnaire_mapping -v`
`node --check frontend/catalog-preview.js`

With the live DB, verify `/catalog-v2` returns the 10 perfumes, gender filter, download, and retry on temporary DB failure. The original manual catalog still works separately.
