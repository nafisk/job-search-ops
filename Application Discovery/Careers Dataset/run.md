# Top Tech Careers Discovery Runbook (Standalone Staged Collector)

Run this collector on an independent schedule (for example, 4:00 a.m. local time) so its staged packet is ready before the daily combined coordinator run. All paths resolve from the active installation's `config.json` and `<DATA_ROOT>/inputs/`.

## Set up the Top 500 list

The name refers to your employer list. The repo includes the collector, and you supply the list or build it with your agent. Save it privately as `<DATA_ROOT>/inputs/top-500-ats-boards.json`. Use a JSON array with one object per employer. Include `company`, `provider` and the verified public `api_url` for each supported board. Use the employer’s official careers site to verify the route. Never guess a URL.

Keep reviewed custom sites in `inputs/top-500-fallback-routes.csv` if needed. Check one board and its posting links in the pilot. Report the number of employers configured, successfully checked and missed. A smaller list covers only those employers.

## Ownership & Safety Boundaries

- **Discovery only:** Never submit applications, send outreach, mutate mail, send email, or write the shared tracker workbook directly.
- **Sole workbook writer:** The daily coordinator alone owns the queue, workbook writes, checkpoints, consumed run IDs, and the combined morning brief and any opted-in companion email.
- **Clean chat output:** Post one concise final message listing only newly staged unapplied matches (`- Company · [Job Title](https://example.org/jobs/123)`), any held possible-prior-application roles, and a short `**Blocked:**` note only if something actually failed. Keep counts, cache stats, repairs, and artifact paths in private run evidence.

## Execution Flow

### 1. Pre-flight & Freeze Metadata
1. Run `python3 -m job_search_ops run-check --config <instance_root>/config.json --workflow main` and confirm the configured tracker binding read-only.
2. Freeze the slot (`YYYY-MM-DD-0400`), unique `run_id` (`careers-YYYY-MM-DD-0400-<shortid>`), and approved `sources.careers_dataset` policy version from `state/approved-policies.json`.

For split schedules use [scheduled operations](../docs/scheduled.md) for the two parallel invocations in place of the single full run below.

### 2. Tier 1 — Deterministic Public ATS JSON Diff
Run the concurrent JSON fetcher and ID differ against `<DATA_ROOT>/inputs/top-500-ats-boards.json` using isolated snapshot & health state:
```bash
python3 -m job_search_ops ats-diff \
  --config <instance_root>/config.json \
  --sources <DATA_ROOT>/inputs/top-500-ats-boards.json \
  --snapshot-file top-500-snapshots.json \
  --health-file top-500-health.json \
  --max-workers 10 \
  --max-pages 2 \
  --output <run_dir>/ats-diff-output.json
```
- Concurrently fetches active boards across Greenhouse, Ashby, Lever, Workday (globally paced with shared 429 cooldown), Eightfold, Oracle Cloud HCM, SmartRecruiters, Snap, and Jane Street.
- Diffs live job IDs against `state/top-500-snapshots.json` (rolling union for windowed feeds) so only newly posted roles proceed.
- Automatically runs `prefilter` (excluded employers, active company cooloffs in `state/company-cooloffs.json`, excluded levels/titles, non-target duties, out-of-scope locations, and high mandatory minimums).

### 3. Tier 2 — Priority Non-JSON Custom Portals (Optional Browser Sweep)
If `<DATA_ROOT>/inputs/top-500-fallback-routes.csv` includes priority custom portals not on cooloff, run a bounded browser sweep (acquiring `staging/linkedin/browser-lane.lock` and closing all opened tabs when done), passing extracted listings through `seen-cache-check` + `prefilter` before opening any detail page. Record blocked/challenged portals in `<run_dir>/coverage.json` without blocking Tier 1.

### 4. Seen Cache, Qualification & Applied Check
1. Run `seen-cache-check` on all surviving Tier 1 + Tier 2 candidates to skip postings already judged under the active policy version.
2. Open full job descriptions only for uncached candidates, screen strictly against `state/approved-policies.json` and the [screening guide](../support/toolkit/SCREENING.md), and update `state/seen-postings-cache.json` via `seen-cache-update`.
3. Filter out already-applied roles:
   - Run `applied-cache-sync-workbook`, `applied-cache-sync-ledger` (if an application ledger exists), and `applied-cache-check`.
   - Only if receipt tracking is enabled, perform one bounded incremental read-only mail check for recent application receipts since `last_gmail_sync_at`, update `applied-cache-update`, and exclude confirmed already-applied roles (marking them `already_applied` in `seen-cache-update`). Hold ambiguous company-only hits separately for user verification.

### 5. Validate & Stage Handoff Packet
1. Write `<instance_root>/staging/careers_dataset/runs/<run_id>/source-packet.json` with `source: "careers_dataset"`, matching `policy.version`, and verified non-empty `level` on every job.
2. Run `python3 -m job_search_ops packet-precheck --root <instance_root> --packet <source-packet.json>`.
3. Atomically publish `ready.json` (`writer_policy_status: "active"`, `research_only: false`, packet SHA-256, `applied_check_evidence`, coverage summary) and slot marker `staging/careers_dataset/slots/YYYY-MM-DD-0400.json`.
4. Log metrics via `metrics-log`.

### 6. Non-Blocking Self-Healing Repair Loop (Post-Stage)
After staging succeeds, run:
```bash
python3 -m job_search_ops ats-repair-candidates \
  --root <instance_root> \
  --health-file top-500-health.json \
  --max-per-run 3 --max-attempts 2 --cooldown-days 7
```
Repair at most 3 eligible broken boards per run (`ats-repair-apply` verifies live before updating the dataset; `ats-repair-record` handles confirmed empty/WAF/failed outcomes). Never quarantine a working Workday board over a temporary HTTP 429 burst limit.
