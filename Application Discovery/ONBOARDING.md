# Set up Application Discovery

Use the full repo, a [compatible Python runtime](docs/tools.md#workflow-requirements), and one of three private data storage paths (scaffolded via `python3 -m job_search_ops init-data-dir`):

1. **New private data repo** (recommended for Git backup & multi-machine sync): `init-data-dir --dest ~/Developer/agent-data/job-search-data --git-root ~/Developer/agent-data --git-init`
2. **Existing private data repo subfolder**: `init-data-dir --dest /path/to/private-repo/job-search-data`
3. **Local gitignored folder inside this repo** (simplest single-machine setup): `init-data-dir --dest ./private/job-search-data`

If you move or clone your private data repo onto another machine (such as a 24/7 sandbox PC), run `python3 -m job_search_ops rebind-root --instance <new-instance-dir> --map <old-prefix>=<new-prefix>` to update all paths and integrity digests cleanly.

## Choose your workflow

Reuse saved answers and ask one choice at a time. Select at least one discovery or tracking source.

| Choice | Confirm |
| --- | --- |
| Discovery | Gmail job alerts, Blind companies, LinkedIn Jobs feeds, Top Tech Careers (`careers_dataset`), or any combination. A referral list adds employer labels and can support searches for named companies. |
| Tracker | A local Excel path (built-in pure-Python OOXML writer — no Node needed) or the Google account and workbook destination. |
| Tracking | Gmail, Calendar, Apple Messages, or off. Confirm scope and the initial window for selected sources. |
| Timing and reports | Timezone, manual or scheduled runs, and chat, self-email or both. Confirm schedule details and send permission when selected. |
| Export | Off, local Excel or Google Sheets. The [three-tab export](docs/discovery-export.md) uses a separate workbook. |
| Tracker admission | An optional [save rule](docs/handoffs.md#tracker-admission) for stricter experience or level limits than the research scope. |

## Confirm the search profile

For discovery, use [résumé intake](docs/resume-intake.md) to confirm experience, preferences and search requirements. Tracking-only setup can skip this.

Set `discovery.coordinated` to `true` for a shared Gmail and Blind search profile. Set `discovery.linkedin` to `true` to add the signed-in LinkedIn Jobs lists, and `discovery.careers_dataset` to `true` to add public JSON ATS board diffing + priority custom portals (see [split collectors & recovery](docs/split-collectors.md)). Set `discovery.portals` to `true` for on-demand portal searches. The private list supports referral labels whether portal searches are enabled or disabled.

## Prepare selected sources

- [Top Tech Careers](<Careers Dataset/run.md>) diffs public JSON ATS boards (Greenhouse, Ashby, Workday, Oracle HCM, Eightfold, Lever, SmartRecruiters) and sweeps priority custom portals.
- [Split collectors & recovery](docs/split-collectors.md) explains standalone scheduled collectors, shared optimization caches, built-in 6:00 a.m. catch-up recovery, and background ATS board repair.
- [LinkedIn Jobs](helpers/linkedin-discovery.md) reads job-title links from up to ten pages of each personalized Jobs list in the authorized browser.

- [LinkedIn alerts](docs/linkedin-alerts.md) verifies saved searches and Gmail delivery.
- [Referral setup](docs/referrals.md) covers employer labels and reusable portal searches.
- [Blind setup](<Blind Company Research/ONBOARDING.md>) covers company selection, ratings and saved career URLs.

## Connect only what you need

Follow [agent setup](docs/agent-setup.md) to check the [selected tools](docs/tools.md) and show the planned resources. The [operating rules](docs/operations.md) cover setup permissions.

## Give this to your agent

```text
Read Application Discovery/ONBOARDING.md. Reuse my saved choices and ask only
for missing information. For discovery, start with my résumé and confirm my
search criteria. Ask for my referral companies if I want matching.

I authorize setup and a small pilot for the features I select, including the
tracker, chats and documented handoffs. If I choose LinkedIn alerts, I authorize
the selected searches and narrow routing rules in its setup guide.

Use manual runs and chat reports by default. Create only schedules I request
after the pilot. Save my setup summary with the first-run request.
```

## Before setup is complete

Verify the tracker, handoffs and pilot by readback. For referral labels, check one match and one unmatched job. Verify any requested schedules after the pilot. Record verified results and pending work in the [private setup summary](../ONBOARDING.md#your-setup-summary).

## Your first run

Ask the configured main chat to follow [run.md](run.md) with the installation path from your summary. Use [preferences](docs/preferences.md) for later changes.
