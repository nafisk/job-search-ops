# Scheduled discovery operations

Use this procedure for installations with split collectors, an external scheduler and a local Excel tracker. See [initial setup](../ONBOARDING.md) first. This procedure grants no permissions. Browser, mail, chat and task controls come from the selected host. The Python commands only need the standard library. No model or vendor is required.

## The four daily runs

Use the user’s confirmed local time zone. The two LinkedIn checks catch new openings sooner. The coordinator handles duplicates.

| Time | What runs | What it hands off |
| --- | --- | --- |
| 5 PM the previous evening | [LinkedIn Jobs](../helpers/linkedin-discovery.md) | New matches from the signed-in feeds |
| 4 AM | [Top 500](<../Careers Dataset/run.md>) | Matches from the configured employer boards |
| 5 AM | LinkedIn Jobs again | Listings added overnight |
| 6 AM | Coordinator | Adds [Blind picks](<../Blind Company Research/run.md>) and [Gmail alerts](../helpers/email-discovery.md), checks all three earlier runs and saves the shortlist |

The coordinator matches employer and job ID or verified links. It reopens Excel to verify the saved rows, then posts the shortlist and any gaps in chat. Application receipt tracking and self-email run only if selected.

After the [pilot](agent-setup.md#5-pilot-the-selected-path), confirm the schedule with the user. Use the host’s scheduler for these four times. `schedule-plan` only covers the main and standalone Blind workflows. Reuse a matching main run at 6 AM and keep the separate Blind timer off in coordinated mode. Avoid duplicate timers. Keep the host online, signed in and able to access the private folder.

Verify each saved time, daily recurrence, time zone, chat, prompt, notifications and enabled state on the scheduled host. Check the first actual results. If scheduling is unavailable, keep manual mode and report the gap.

## First installation and changes

Keep the scheduler responsible for the time, enabled state, project, thread, host and a short request naming the source, slot, installation and this guide. Keep reusable code, tests and procedures in the engine. Keep personal settings, inputs, private capability bindings, receipts, staging and dashboard in the private installation. Use separate state per host. Configure a single writer per tracker. Never have a standby send or prepare applications against the primary account without explicit authorization.

The canonical config references the canonical profile. Change settings together via [preferences](preferences.md), including required version increments, backup, pilot and readback. Never edit digests to make a check pass. Run the two applicable run checks and `check-install` after generation and before enabling schedules. Compare selected tools from the actual scheduled host, including the mailbox identity. Use its authorized connector or authenticated local CLI only where the access policy permits it. If unavailable, hold the affected operation. No new login, scope expansion or credential copying in scheduled work.

For a host using split schedules, save a private `monitor-slots.json` next to config with timezone, effective_at (UTC ISO timestamp) and slots mapping local four-digit HHMM keys to source names. For the walkthrough use `{"1700":"linkedin","0400":"careers_dataset","0500":"linkedin","0600":"coordinator"}` for `slots`. Bind these to actual schedule readback. The dashboard checks the previous seven calendar days at refresh, with a 45-minute grace period. The next functioning job can surface a missing run. This is not an independent uptime service.

## Every attempt

Work from the engine's Application Discovery/support directory. Use absolute paths. Here ROOT is the private instance, CFG its config.json, DAY the frozen local date, ID a unique attempt ID and SLOT the scheduled local YYYY-MM-DD-HHMM. Keep the same ID for metrics, evidence and run status. Give recovery a new ID with its original slot.

1. **Before any gate**, record the start with `python3 -m job_search_ops run-status --root ROOT --source SOURCE --run-id ID --slot SLOT`. Run `run-check --config CFG --workflow main`, also blind for enabled Blind work, then `check-install --config CFG` and verify workbook identity. Never ignore a failed gate. Mark the affected stage blocked, retain unfinished work and follow the approved updater or recovery path. Unrelated checks and readback can proceed.
2. Update the same run-status command with repeated `--stage name=result` after each phase. At the end add `--finish` even on blocked or failed runs. Only report ok after actual evidence. Keep detailed causes, attempts and cursors under evidence/runs/ID. Use the normal metrics-log for counts. If recording is unavailable, show the status directly and flag missing telemetry.
3. Collectors can show the returned **strip** once in their own chat. For the morning coordinator, keep it in private evidence and include the two-line [Daily Standup](#verify-the-frozen-brief) with the links. Send no separate status message. Stage order is fixed. ✅ ok means verified, 🟡 partial means incomplete coverage, ⛔ blocked means no access, ❌ failed means an attempted action failed, ➖ skipped means intentionally inapplicable, ❓ unknown means missing evidence and ⏳ running means unfinished. Never give a green check for an unconfirmed send. If chat can only be confirmed next time, keep it unknown, compare the native final message on the next run and record the reconciliation as a separate recovery attempt. Never repeat a confirmed send.
4. After finishing, refresh `python3 -m job_search_ops ops-dashboard --config CFG --as-of DAY`. Review `missing_or_unfinished` and `company_increases` privately. The default output is the private `evidence/monitor.html`. Use `--html-out /absolute/private/preview.html` to write a different file without replacing the monitor. `--output` only redirects the JSON result. Keep private paths and diagnostics out of delivery bodies.

| SOURCE | Stage names in order |
|---|---|
| careers_dataset | config fast paced portals prior packet chat |
| linkedin | config regular premium prior packet chat |
| coordinator | config linkedin careers blind alerts receipts tracker chat email prep maintenance |

## Collection and handoff

Before coordinator intake, after setup gates, freeze the local day and cutoff. Run the following from support, substituting the private paths and date.

```sh
python3 -m job_search_ops daily-inputs --config CONFIG --as-of YYYY-MM-DD --output RUN_DIR/daily-inputs.json
```

Read the coverage field even on a successful command. Check yesterday's 17:00 and today's 05:00 LinkedIn feeds plus today's 04:00 company handoff. A missing or unverified slot is a gap. Continue unaffected lanes, retry after the normal wait and keep the gap visible until resolved. Preserve earlier outstanding recoveries. Intake only verified, unconsumed packets after normal approval checks. Run selected Blind research, Gmail alerts and optional receipt tracking independently. Preserve missing mail windows. Refresh this audit after intake to compare consumed IDs.

Record the daily total, source breakdown, duplicate and hold counts, actual tracker additions, backlog and coverage separately in the private run summary. Never label a later scan or a catch-up write as the day's result. For a historical replay use a disposable, isolated copy from just before intake, original slot receipts and cutoff-eligible evidence. Report any missing detail or partial routes. Never rewind production, resend a report, open forms or advance a live checkpoint for a replay.

For board collection, substitute a stable collector run ID for RUN_ID. Reuse it on an interrupted attempt with identical settings. For a new collection use a new ID. Within each lane, screen completed work while slower routes finish. Check the index at ROOT/staging/board-progress/RUN_ID/LANE/progress.json and verify the referenced result with the package's queue.digest before using result.new_jobs. Never publish partial progress as a complete manifest. Honor retry_at. Inspect the original posting for needs_detail or location_conflict. Hold unresolved requirements. Record distinct counts for directory size, attempted routes, successful boards, deferred routes and checked portals.

At admission require `research_only: false`, `writer_policy_status: "active"` and nonempty `applied_check_evidence` in ready.json. Keep superseded IDs in the slot marker or the source checkpoint's `superseded_run_ids` list. A replacement may list older attempts, but its own run and packet must not refer to one of those attempts. For LinkedIn, optional `apply_type` values are `easy_apply`, `external_ats` and `external_portal`. Each `direct_apply_url` needs a specific posting and matching [alias evidence](handoffs.md).

Preserve verified posting aliases and exact employer links. Recheck those destinations against both ledgers before preparation. Treat a preparation match as a review hold. Require an explicit confirmed outcome to change application status. Never bind a generic careers page or a title alone. Use freshness review for unresolved locations or identity and mismatch for a changed destination. Recheck the specific reason before clearing a hold with live evidence.


Use [split collectors](split-collectors.md), [operating rules](operations.md) and the installation's selected source guides. Preserve restrictions, rate limits and browser ownership. Use existing local caches before description review. Keep exact source keys, reviewed levels and employer links. Record unknowns explicitly. A targeted mail lookup never advances mailbox-wide sync. When mail is missing, mark prior partial, keep verified local exclusions and never claim a clean mailbox. Only pass fully reviewed roles. Verify packet and slot readback before reporting results.

- **careers_dataset** follows [Top Tech Careers](<../Careers Dataset/run.md>) and any approved private board instructions. Run two disjoint ats-diff commands concurrently with the same Top Tech snapshot and health names, page cap and cache setting. Use `--run-id RUN_ID --lane fast --max-workers 8 --cache-minutes 150` and `--run-id RUN_ID --lane paced --max-workers 2 --cache-minutes 150`. Save distinct outputs fast.json and paced.json in the run folder. Workday and Eightfold use paced. Begin screening fast results when ready. Use one browser sweep for priority portals. Join results by job key, account for every route, sum independent counts and publish one packet. Reuse a completed file on recovery. Never treat an incomplete lane as empty. If a lane is still running at the coordinator deadline, stage ready work with an explicit gap and ingest the late result once as a separate recovery packet.
- **linkedin** follows the [LinkedIn runbook](../helpers/linkedin-discovery.md) and [split collector steps](split-collectors.md), including both feeds, shared browser pacing, evidence-backed external Apply links and cross-slot chat suppression. Keep company-only and ambiguous matches separate. Preserve the previous failed manifest on retry.
- **coordinator** follows [run](../run.md), [split intake](split-collectors.md), selected [tracking](tracking.md), [report](report.md) and any approved private instructions. Start independent mail and Blind collection during any upstream wait. For Blind full-board ats-diff use `--run-id RUN_ID --cache-minutes 150` and its own snapshot and health files. Cached identical non-paginated endpoints can be up to 150 minutes old. Record the original observation age from cache_age_seconds. Recheck exact live employer links before admission. Use fresh lookups when required. Keep Blind rating, fallback coverage, separate policies, attribution and independent source checkpoints. Only central enqueues and writes Excel.

## Coordinator completion

Reconcile earlier effects. For selected Gmail features, verify mailbox identity and check alerts, receipts and authorized sending separately. Preserve unsynced windows when disconnected. Refresh ledger and workbook exclusions before screening. Apply high-confidence status changes against the post-save workbook hash. Never overwrite manual decisions. Use both confirmed ledgers when present. Refresh caches and export-candidates with the private blocklist. Cooloffs proposed from interviews need user review. Check current exclusions on every inventory refresh. Verify the exact rendered subset against reopened tracker rows, including the backlog. Freeze the scorecard during rendering. Never append status text afterward.

On the first coordinator run of the week (or catch up at the next available run), run `freshness --config CFG --as-of DAY --limit 20` after export. Check the returned exact posting URLs using already authorized read-only sources. Prioritize never checked listings aged 14 days or more, with at least seven days between checks. Save a JSON array of url, status (live, unknown, closed), evidence_url and short evidence. For closed require an explicit employer closure and confirmed_employer_closure=true. Timeouts, login prompts, challenge pages, transient errors and missing results are unknown. Run the same command with `--observations PATH` and refresh export after changes. Preserve Excel history. Record completion in private weekly evidence. Maintenance failures do not prevent delivery.

### Verify the frozen brief

Render once with the saved link input and the normal blocklist, if configured. Keep all selected channels on this single snapshot.

```sh
python3 -m job_search_ops render-brief --config CFG --run-date DAY --input INPUT --out-dir BRIEF_DIR --include-backlog --standup
```

For the 06:00 run, retain the verified `local-sync-receipt.json` and the intake-only `dedup-and-exclusions.json` list in `ROOT/evidence/runs/ID/coordinator`. Use a `disposition` of `duplicate_existing_workbook` or `already_applied` for those exclusions. Log `slot_key`, `source`, `run_id`, `new_roles`, `new_roles_by_source`, `staged`, `duplicates`, `already_applied` and `backlog_roles` when known. Record the LinkedIn `seen_cache_hit_rate` as a fraction. Keep backlog suppressions separate. The dashboard uses verified writes first, then recorded totals. Missing results stay blank. The seven-day chart starts at the local activation date and rolls forward after the first week. A pending 17:00 packet belongs to the next morning.

Keep the output in `ROOT/evidence/runs/ID/coordinator/brief`. After the last save, reopen the workbook. Build a private JSON object with its post-save `workbook_sha256` and a `rows` array containing exactly the displayed roles, including backlog. For each row include `company`, `title`, `url`, `canonical_job_key` from Job Key, and explicit booleans for `referral_available`, `prior_preparation` and `possible_prior_application`. Derive the flags from the verified referral field and current application and preparation checks. Keep the Job Key private. URL-only evidence is insufficient.

Run `verify-brief --config CFG --out-dir BRIEF_DIR --verified-rows ROWS`. Check the resulting pre-send-verification.json. It binds the workbook digest, public snapshot, chat and both email files to the row checks. If anything changes, repeat readback and verification. Follow [report delivery](report.md) for channel intents, native readback and acknowledgement. Keep cooloff and delivery baselines unchanged until the required confirmations arrive.

### Plan zero-essay preparation

Use preparation only when explicitly enabled with [separate form access and a private guide](../ONBOARDING.md#optional-prefill). Never wait on email for preparation.

- During the active 06:00 coordinator run, after tracker and brief verification and before finishing run-status, use `prep-plan --config CFG --run-id ID --as-of DAY --same-morning`. Repeat the flag when saving decisions in this session. This mode requires today's local date before noon, the matching unfinished coordinator slot, verification after run start, matching snapshot and body digests, and the same post-save workbook as the candidate export. It returns `basis: frozen`. It never confirms a send or changes the discovery checkpoint or delivery ledger. Keep chat unknown until post-turn readback.
- For standalone or later work use `prep-plan --config CFG --run-id ID --as-of DAY`. This requires checkpoints/discovery.json with matching last_run_id, report.brief_id, delivered report.status and exact report.body_sha256. After actual chat confirmation, rerun this command with the original ID and date before replacing the checkpoint. This makes verified overflow available for future runs. Never backdate the morning flag.
- On a quiet day use ID `carry-only` for previously confirmed overflow. Unresolved review items and unconfirmed morning entries stay out. Never admit arbitrary backlog rows. Investigate `unmatched_brief_urls` against accepted aliases and the current export. A key conflict, missing destination or ambiguous match requires review.

A missing, invalid, future or older than 36 hours mailbox-wide sync gives otherwise eligible candidates `unapplied_local_only`. A targeted lookup does not refresh this clock. A date-only export uses the current time for today and local midnight for historical dates. Use a timestamp with offset for an exact historical cutoff. Local-only candidates can enter review with the mail gap visible. Keep any prior preparation, ambiguous title or unspecified role on hold.

The output is a review list, never authorization. Recheck current ledger, application history, referrals, restrictions, employer limits, identity, live link, form and résumé before any action. Hold uncertain roles. Follow the private preparation guide. Preserve existing tabs and pause before submission. Use a single owner for the browser and queue. Re-run prep-plan with `--decisions PATH`, an object mapping canonical job keys to overflow, hold, manual or filled_ready. Use overflow only for verified capacity misses, and filled_ready only after ledger and form readback. Reconcile interrupted fills before retry. No essay generation, autonomous submission, outreach, booking or RSVP.


### Reconcile external delivery history without sending

For an existing CLI intent use `brief-delivered` with the original brief ID. Never cancel a send attempt. Only release an unattempted reservation with `brief-cancel` after checking its history. For a delivery made outside the CLI, work one historical brief at a time. Do not run a sender, replay a historical job or use `brief-prepare` to catch up.

1. Match the retained snapshot and bodies to the exact saved writer receipts for that workbook. Use the original intent time and digests. Obtain completed native readbacks for every configured channel, including Sent for email. With T3 retain the newest full messages page including the completed run in recentRuns. Increase the item and run limits as needed. A clipped item, isolated older message or earlier page cannot establish the final answer. Keep unresolved cases pending.
2. Build private evidence JSON with `receipt_ids` (a nonempty list), `attempted_at`, `verified_at`, `delivery` (the original [delivery intent fields](report.md#freeze-and-deliver) including channel, snapshot_sha256 and chat body_sha256 where applicable), and `native_chat_readback` and/or `native_sent_readback` as for brief-delivered. Use timezone-qualified times and original files. Never substitute today's render.
3. Run `python3 -m job_search_ops brief-reconcile --config CFG --brief ID --evidence PATH`. The command checks the installed destinations, timing, role and update coverage, hashes, receipt ownership and native messages. It writes one delivered record under state/delivery only after all selected channels verify. It rejects reused IDs, overlapping reservations and already acknowledged messages. It never changes checkpoints/discovery.json or sends anything. Read back the returned receipt IDs. Resolve any remaining discrepancy before preparing the next live brief.
