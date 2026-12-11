# Split-Source Collectors & Daily Coordinator Recovery

Use [the four daily runs](scheduled.md#the-four-daily-runs) for timing, readiness checks, monitoring and preparation. Run only selected sources.

Independent staged collectors (for example, 4:00 a.m. Top Tech Careers and 5:00 a.m. / 5:00 p.m. LinkedIn Jobs) run outside the 6:00 a.m. daily coordinator while sharing the same `<instance_root>/state/` caches and keeping the daily coordinator as the **sole writer** of the tracker workbook.

## Shared Optimization Caches (`<instance_root>/state/`)

Use the read-only `daily-inputs` check in [scheduled operations](scheduled.md) to verify both LinkedIn slots and the morning careers handoff before merging. Keep the original collector evidence immutable. Distinguish postings across feeds by ID and preserve all source sightings.

Each LinkedIn handoff must bind the path and SHA-256 of regular.json and premium.json under the run's linkedin evidence folder. Record feed, total_card_sightings, and ordered pages with page, active_page, count and cards containing id or source_job_id. Verify the active page in the browser. Short feeds need end_evidence. Never treat a Viewed badge as identity or evidence of a decision.

Write decision batches as a list or an object with an entries list. Each item needs decision, job identity and evidence per the cache contract. Reconcile input_count with the submitted count and updated plus skipped_cooloff. Resolve any discrepancy before declaring the cache current. Keep inaccessible details on the recovery list.


- `seen-postings-cache.json` (`seen-cache-check` / `seen-cache-update` / `seen-cache-seed-workbook`) — skips already-evaluated postings under the active policy version.
- `applied-history.json` (`applied-cache-check` / `applied-cache-update` / `applied-cache-sync-workbook` / `applied-cache-sync-ledger`) — suppresses already-applied and user-skipped roles across workbook, mail receipts, and application ledgers.
- `company-cooloffs.json` (`cooloff-list` / `cooloff-set` / `cooloff-remove` / `cooloff-toggle` / `cooloff-newly-expired` / `cooloff-ack-expired`) — enforces post-rejection waiting periods automatically and announces when a cooloff ends.
- `board-snapshots.json` & `board-health.json` (Blind) and `top-500-snapshots.json` & `top-500-health.json` (Careers Dataset) — zero-token ATS diffing and board health tracking.

## Standalone LinkedIn Collectors (Morning & Evening Slots)

1. Freeze slot (`05:00` or `17:00`), cutoff, unique `run_id`, and approved `sources.linkedin` policy version.
2. Serialize browser access via `<instance_root>/staging/linkedin/browser-lane.lock` with ≥1s pacing between actions; close all task-owned tabs before releasing the lock.
3. Use the [verified internal browser session](../helpers/linkedin-discovery.md) for the walkthrough. Read both personalized LinkedIn feeds (**Jobs based on your preferences** and **Jobs where you're more likely to hear back**) through pages 1–10 each or a verified earlier end, deduplicating posting IDs while preserving per-feed sightings.
4. Run `seen-cache-check` → `prefilter` BEFORE opening full detail panes so only genuinely new, in-scope postings consume detail reads and LLM screening.
5. Run `applied-cache-sync-workbook`, `applied-cache-sync-ledger` (if configured), bounded incremental mail receipt sync (if selected), and `applied-cache-check` to exclude verified already-applied roles.
6. Validate `<staging>/runs/<run_id>/source-packet.json` with `packet-precheck`, publish `ready.json` (`research_only: false`) + slot marker (`YYYY-MM-DD-0500.json` or `YYYY-MM-DD-1700.json`), and log metrics.
7. Deduplicate collector chat links across runs via `staging/linkedin/reported-links.json` (locked with `reported-links.lock`).

## Daily Coordinator (Combined Save, Built-In Recovery & Delivery)

1. **Pre-flight & Active-Run Wait:** Pass both `run-check` gates (`main` and `blind`) and verify workbook binding. If a morning collector (`0400` Careers or `0500` LinkedIn) is still running, wait cleanly (up to 25 minutes) rather than colliding.
2. **Built-In Inline Catch-Up Recovery:** If an expected morning/overnight collector slot (`0400` Careers, `0500` LinkedIn, or prior `1700` LinkedIn even if `0500` succeeded) has no terminal manifest and is NOT actively running (failed or never started), retry only the missing slot within the allowed budget. Keep a missing or unverified window visible. A later scan cannot prove what was available earlier.
3. **Parallel Direct Sources:** Run selected Gmail alert discovery, Blind `ats-diff` with bounded fallbacks and optional receipt tracking in parallel.
4. **Sole Workbook Write & Status Sync:**
   - Intake all unconsumed staged packets (`research_only: false`), verify `ready.json` + SHA-256 + `packet-precheck`, deduplicate cross-source, enqueue, and run `local-sync` (uses the built-in pure-Python OOXML writer — no Node runtime required).
   - Sync application-status updates from confirmed mail receipts + ledgers via `local-update` (propose new post-interview cooloffs in chat rather than auto-mutating `company-cooloffs.json`).
   - Refresh `applied-history.json`, `seen-postings-cache.json`, export `state/candidate-snapshot.json` (`export-candidates`), and log metrics.
5. **Deterministic Brief & Companion Email:**
   - Run `render-brief --include-backlog` (with `--blocklist` if configured) and `verify-brief` against reopened workbook `Jobs → Job Link` rows to guarantee exact parity across chat markdown, plain text, and HTML email.
   - Deliver the combined report in chat and, only if enabled, by companion self-email with Sent readback, then call `cooloff-ack-expired`.
6. **Post-Delivery Silent ATS Self-Healing:** Run `ats-repair-candidates --max-per-run 3` on `board-health.json` and `top-500-health.json` quietly after delivery so broken board URLs stay repaired automatically.
