# Run Blind company research

Run the [source checks](../docs/operations.md#start-a-discovery-source) with the `blind` gate. Use public company sources and your saved policy. Supplied ratings require no Blind login. Use the `blind` source key and generated `prompts/blind.md` filename.

## Setup

Review the [starter list](blind-companies.json) or use the [example format](../support/config/examples/rated-companies.json) for your own list. Bind the reviewed private copy to `sources.rated_companies_path`. Research enabled companies only.

In the handoff, use `rating_origin: "user_supplied"`, set `rating_as_of` to the supplied date or `"unknown"`, and map `url` to `careers_url`. Verify careers URLs during research.

In coordinated mode, use the main search profile plus Blind's rating threshold and bound policy version. A standalone run uses its saved base and stretch thresholds.

## Reuse saved portal routes

Read `private.refs.blind_search_sources` from the runtime profile. Match the employer and scope. Use the saved `step` order within each route type. Track each confirmed location and remote work scope separately. [Build or recheck routes](ONBOARDING.md#4-build-reusable-career-urls).

### Fallback order

1. **Reuse the working route and resume its cursor.** Use a verified public employer or recruiting-board feed when available. Compare listing IDs and changes with the last verified inventory. Continue saved exact-posting and page cursors, and keep a bounded check for new listings for every assigned company.
2. **Open the official filtered job board.** Read returned listings and resume pagination for the unresolved scope. An HTML page with a usable list is enough. Use the approved public browser for filters, JavaScript-rendered boards or missing descriptions. Confirm filters, changing posting IDs and an end-of-list marker for the scope.
3. **Follow the official careers site to a different public route.** Look for a moved board, a narrower location or role filter, an employer-branded ATS board, or an exact requisition page. Bind an alternate route only after its employer, sample posting and scope are verified. Reuse the last route that worked and keep the old attempt history.
4. **Search the official employer and ATS domains.** Search by employer, location, role families and known requisition IDs. Open the exact official descriptions and verify availability. A public job index may supply an exact lead to verify against the employer. Index results alone leave inventory coverage partial.
5. **Record the unresolved scope.** A 403, rate limit, sign-in wall, shell with no listings, repeated page or stale link triggers a different approved public route for that scope, or a recorded gap. Respect access restrictions and rate limits. Keep one shared retry ledger across workers and methods. Store the last successful route, missing page or posting ID and next action. Report a verified zero only after the full scoped search and exact screening are complete.

## Every run

1. **Freeze the assignment.** Record the run ID, cutoff, enabled companies, routes and policy version. Load seen history and unresolved sources. Account for each enabled company in the assigned scope.
2. **Read official sources.** Follow the fallback order. Use exact official postings for decisions. Recheck saved jobs outside the board's readable scope on the official detail page. Use the [source coverage rules](../docs/operations.md#completion-and-source-gaps) for gaps and closures.
3. **Screen and deduplicate.** Follow [screening](../support/toolkit/SCREENING.md) using the full posting and saved criteria. Deduplicate by employer and requisition or verified canonical URL. Keep rating provenance and first-seen, last-verified and last-reported dates. Preserve material changes and relistings.
4. **Queue the results.** Record scope, check date, counts, gaps and resume cursor per company. Apply any [tracker admission rule](../docs/handoffs.md#tracker-admission), then send the `blind` packet through the [producer handoff](../docs/handoffs.md#producer-handoff). For a coordinator assignment, return the receipt and gaps to the coordinator. For a standalone run, list new verified matches with company/rating, title, location, years, exact link and whether the job is queued or saved. Label any stretch.

The coordinator imports ready packets. **Rated Companies** holds targets and ratings, **Rated Search Coverage** records attempts and gaps, and **Job Sources** stores accepted sightings. For a separate Blind schedule or manual run, explain when central will import the queue.
