# Run Application Discovery

Load the private installation from [onboarding](ONBOARDING.md). The coordinator is the only tracker writer. Follow the saved plan for [Blind picks](<Blind Company Research/run.md>), [Top 500 boards](<Careers Dataset/run.md>), [Gmail alerts](helpers/email-discovery.md) and [LinkedIn Jobs](helpers/linkedin-discovery.md). Use only selected sources. [Referral searches](helpers/referral-portals.md) are on demand. Keep existing separate Blind schedules until an approved cutover.

Use sub-agents for independent source collection and evidence review where supported. Give each worker a distinct scope and evidence path. Use the coordinator's model at high reasoning when available. Never run a sub-agent at ultra reasoning. The coordinator owns the shared queue, tracker writes and report delivery.

## Every run

**Run this check before source access or dispatch.** Run it from `Application Discovery/support/`.

```sh
python3 -m job_search_ops run-check --config /absolute/private/config.json --workflow main
```

If a preference change holds the workflow, follow the [manual pilot procedure](docs/preferences.md). An existing uncertain effect can still be reconciled. Unaffected Blind research can proceed under its own `blind` check.

1. **Load the run plan.** Read the private config, generated runtime profile, bindings and unfinished journals. Verify identities and access for this run. Reconcile uncertain effects, then freeze each selected source window using its checkpoint, overlap and configured timezone.
2. **Collect findings.** Pass the run ID, scope, cutoff, policy version and absolute paths. Check the Blind gate before Blind work. Use the authorized [fallback](docs/handoffs.md#producer-handoff) if needed.

   - **Split schedule.** Follow [scheduled intake](docs/scheduled.md#collection-and-handoff). Use the verified, unconsumed evening and morning LinkedIn results and Top 500 results. Check each slot separately. Collect selected Blind and Gmail results in parallel. Retry only missing work.
   - **Manual or unsplit run.** Start `daily_discovery` or just the source requested. For LinkedIn, coordinate both feeds and record coverage separately. Keep independent sources running if another is blocked.

   At the cutoff, report gaps and use the verified results available, including any from separate Blind runs. Late arrivals wait for the next intake.

3. **Track applications first if selected.** When Gmail, Calendar or Apple Messages tracking is enabled, run the [tracking runbook](docs/tracking.md) and refresh `applied-history.json` (Gmail receipts, workbook statuses, and confirmed/skipped ledger outcomes) **before** final screening and brief rendering so recent submissions and user skips are never re-presented.
4. **Screen and save.** Review full postings using [screening](support/toolkit/SCREENING.md) and any [tracker admission rule](docs/handoffs.md#tracker-admission). Keep source policy, Blind rating provenance and stretch labels. Deduplicate by employer and requisition or verified URLs and aliases, and exclude active company cooloffs and confirmed prior applications/skips. Verify and archive any [handoff staged outside the shared queue](docs/handoffs.md#producer-handoff) before acknowledging it. Use the selected writer, [local Excel](docs/local-excel.md) or [Google Sheets](docs/sheets-protocol.md), and confirm the save by readback. New matches start **New**.

   If referral matching is enabled, write **Available** for a unique employer match and leave the field blank otherwise. Report `referral_gap` and ambiguous employers in `referral_review`. Qualified jobs are saved either way.

   After the save, [export accepted jobs](docs/discovery-export.md) if a destination is configured. For an export-only request, use that guide directly. Report export failures alongside the tracker outcome.
5. **Report verified results.** Follow the [brief and delivery steps](docs/report.md). Use `render-brief` (which enforces the final applied/skipped/cooloff check, tags ambiguous Gmail matches cleanly, and can include still-unapplied prior rows) and `verify-brief`, with compact filters and public links for saved jobs. Include selected tracking updates and surface actionable gaps separately. The saved notification preference controls quiet scheduled runs. Report actionable failures and decisions even when there are no new jobs. Confirm delivery against the frozen brief before advancing the baseline.
6. **Preparation when explicitly configured.** Follow [scheduled operations](docs/scheduled.md#plan-zero-essay-preparation) and the private preparation guide after tracker verification. Use confirmed chat readback or the verified frozen brief during the active morning run. Keep email delivery independent. Retain overflow for subsequent review, require fresh identity and eligibility checks, and pause before submission.

## Continue safely after gaps

Record the gap, attempts spent, resume cursor and next action. Share the three-attempt budget across methods and workers. See [source coverage and retry rules](docs/operations.md#completion-and-source-gaps).

Keep the journal, ownership and queue after an uncertain write or send. Follow [recovery](docs/upgrade-and-recovery.md) before retrying. If standalone Blind queues findings, tell the user when central will import them or how to request a manual import.

The user reviews and submits applications. Keep discovery read-only on application sites. Only a separately enabled preparation step may upload an approved résumé or prefill a supported form. Essay drafting, outreach, bookings and RSVPs are outside this workflow.

## Supporting details

See [agent setup](docs/agent-setup.md), [tools](docs/tools.md) and [verification](docs/verification.md). Use the [native evidence guide](docs/native-evidence.md) for Google connector readback.
