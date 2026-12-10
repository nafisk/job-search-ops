# Local Excel tracker

> **Required when selected:** Python 3.10+ and a private `.xlsx` path. No Node or third-party Excel packages are required (the built-in pure-Python OOXML writer handles cell edits, native hyperlinks, hidden columns, and summary recalculation directly).
> **Computer use:** None for workbook writes. Keep the file closed in other apps during a write.

Set `tracker.provider` to `local_xlsx` and choose a stable, absolute workbook path during [onboarding](../ONBOARDING.md) — either inside your private data repository (`<DATA_ROOT>/tracker/Job Tracker.xlsx`) or inside the gitignored `private/` folder. All selected sources share that workbook. Keep settings and run history in the `0700` installation directory.

The built-in pure-Python OOXML writer applies planned edits directly to worksheet XML, restores native `Jobs` hyperlink relationships, keeps the `Job Key` column hidden, recalculates the `Daily Summary` formula cache, and independently reopens and verifies every saved byte. (An optional `--node` / `--node-modules` flag remains available only for legacy `@oai/artifact-tool` compatibility.)

## Create and use the workbook

Run these commands from `Application Discovery/support`:

```sh
python3 -m job_search_ops local-init --config /absolute/private/config.json
python3 -m job_search_ops local-sync --config /absolute/private/config.json
```

`local-init` creates the tracker from the supplied blank template and records its actual saved-file readback. It refuses to replace an existing unrecognized file. This first version supports this template and its ordinary cell edits; importing arbitrary workbooks, macros, external workbook links, embedded objects, charts, pivots and protected sheets requires a separate migration.

The coordinator runs `local-sync` for queued findings. The writer applies the [shared job and source-event rules](handoffs.md) and preserves manual status, contact and notes fields.

**Close the workbook before a scheduled run or sync.** Use one writing host, and do not edit the file simultaneously through another app or a synced copy. The writer checks Excel/LibreOffice lock files and the entire original file's hash. Its lock protects this package's writers; it cannot lock out every external editor.

## Apply reviewed tracking changes

Tracking-only configurations can update existing rows or record an actual application without running discovery. The coordinator first reads the actual workbook and checks the selected application/interview sources. It saves a private plan:

```json
{
  "workbook_id": "local:your-installation-id",
  "expected_file_sha256": "actual-sha256-of-the-reviewed-xlsx",
  "updates": [{
    "job_key": "example:req-1",
    "field": "Application Status",
    "old_value": "Applied",
    "new_value": "Interviewing",
    "evidence_ref": "private run manifest and exact reviewed message reference"
  }]
}
```

```sh
python3 -m job_search_ops local-update --config /absolute/private/config.json --plan /absolute/private/tracking-plan.json
```

Only Application Status, Notes and Referral Contact are accepted. Every change needs the expected old value and an evidence reference. A changed file or old value stops the update; review fresh evidence before making a new plan. The file adapter does not infer status or contact anyone. Committed tracking receipts join the shared receipt checkpoint automatically. The [report](report.md) freezes them alongside discovery receipts, including recovery of older committed local tracking journals. Delivery acknowledges only that frozen set.

When a confirmed application is absent from the tracker, use `updates: []` and add `new_records` to the same plan:

```json
"new_records": [{
  "job_key": "example:req-1",
  "company": "Example Company",
  "title": "Software Engineer",
  "url": "https://careers.example.com/jobs/req-1",
  "status": "Applied",
  "observed_at": "2026-10-19T09:00:00-04:00",
  "evidence_ref": "private manifest: exact application confirmation",
  "role_evidence_ref": "private manifest: independently verified official role page"
}]
```

New records require both application evidence and a verified role identity/link; the allowed statuses are Applied, Interviewing, Rejected and Closed. They are labeled **Tracking evidence** with `not_screened` provenance. They are not qualified discovery recommendations.

Read the private accepted aliases using [role-state](tracking.md#save-to-google-sheets), substituting the local workbook ID. A duplicate key, URL or previously accepted alternate ID/URL is rejected before changing the workbook. Use the returned canonical Job Key and fresh expected old values to update the existing row; the original role link and unrelated manual fields stay intact. Conflicting identities require reconciliation. Later discovery merges into the accepted row. Keep unmatched email facts in the private run record and brief until the role identity can be verified.

## Save proof and recovery

The writer exports a sibling candidate file, reopens it with artifact-tool, and independently reads the actual OOXML. It compares planned values, role-specific links, all other cell contents, untouched cell formatting, frozen panes, merged cells and column widths/visibility. It keeps a backup, checks the original file again, atomically replaces it, and verifies the final bytes before recording success. Literal text beginning with `=` stays literal text. ISO-looking evidence text uses constant-text formulas to prevent automatic date conversion; the exact original text and saved formula result are both checked. Ordinary job dates remain numeric Excel dates.

For an interrupted save or receipt, follow [local Excel recovery](upgrade-and-recovery.md#uncertain-local-excel-write).
