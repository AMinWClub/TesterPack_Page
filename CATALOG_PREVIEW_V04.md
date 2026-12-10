# Catalog preview — UI v04

This isolated preview uses the supplied `sorrad-tester-ui-v04.html` intro, animated 3D pack, order-card shell and questionnaire paper. It does not replace the live token-linked page or the existing `/` catalog.

## Run

Start the project normally with the existing `.env` and MongoDB connection, for example:

```bash
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Open `http://127.0.0.1:8000/catalog-v2`. On a deployment, use `/catalog-v2` on the same origin. If your reverse proxy explicitly whitelists paths, allow this route as well. No new environment variables, migrations, imports or worker changes are needed. Keep `TESTER_SELECTION_FLOW_VERSION=1` until the actual flow is integrated.

## Preview behavior

- Clicking the pack or Start preserves the supplied animation and moves the physical pack to its dock.
- The preview reads the bundled version-2 JSON bank (`data/sorrad_selected_questions_v2.json`), not MongoDB. Question 131 is always first. One random olfactory question, one random eligible second-anchor section/question, and three randomly chosen unused sections supply the other five questions; their order is shuffled. Each page request has a new sample. The form is stable within that page; answers are local to the page only. No assignment sequences, `opened_at`, or production data are modified.
- All options are rendered as text radio inputs, including questions with future `image_cards` / `color_swatches` presentation metadata. Previous/next navigation retains answers locally. After submitting all six answers, the preview matches a fixed ten-perfume pack via POST `/api/tester/preview/match`. It displays the result and offers a JSON download; the prior manual catalog remains optional and independent.
- The second stage reuses the existing catalog scripts and CSS, GET `/api/tester/catalog` and GET `/api/tester/perfumes/{pid}`. Search, filters, product details and local selection are available. The manual selection limit uses the customer share of the configured `TESTER_SELECTION_COUNT`, rounded up for odd totals. For a pack of 10, the customer can choose 5 fragrances. Order identity fields are placeholders; there is no real order, countdown, persistence or final submission.
- The original `/`, `/frontend/index.html` and token routes retain their prior behavior. The preview has no-store and the existing restrictive CSP. Pack and paper images are external static WebP assets extracted unchanged from the supplied HTML. No inline executable script or new dependencies are required.

## Verification

```bash
python -m unittest tests.test_catalog_preview tests.test_questionnaire_bank tests.test_questionnaire_cache tests.test_questionnaire_flow_rules -v
node --check frontend/catalog-preview.js
```

Manually check `/catalog-v2` on desktop and a small mobile viewport: start animation, six questions, previous/next, catalog search/filter, perfume detail, add/remove and selection dock. Reload to verify a fresh random form. Check the browser network panel: preview uses POST `/api/tester/preview/match` and GET catalog/detail requests, and never invokes `/api/tester/selection/…`.

See [PACK_MATCHER.md](PACK_MATCHER.md) for the fixed pack data and scoring rules.
