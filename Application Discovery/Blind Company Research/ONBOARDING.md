# Set up Blind company research

Use the shared Application Discovery installation with local Excel or Google Sheets. Follow the [operating rules](../docs/operations.md) and [tool requirements](../../ONBOARDING.md#tools-for-your-choices). Supplied ratings require no Blind account.

```text
Set up Blind company research using this guide. Reuse my private installation
if I have one and ask one choice at a time. I authorize the tracker, chats,
documented delegation and small pilot for the features I select. Create only
schedules I request after the pilot. Save my setup summary and run requests.
```

## 1. Choose or reuse the shared installation

For a new setup, choose a durable private folder and tracker. Follow [agent setup](../docs/agent-setup.md) with `modules.blind` enabled and central available to save results. Email, referrals and tracking are optional. Manual runs and chat reports are the defaults.

For an existing setup, use the canonical config and keep its tracker, bindings and history. Use [preferences](../docs/preferences.md) for changes. Review a migration for an unbound chat or new storage/account.

## 2. Choose companies and job criteria

Use the [103-company starter](blind-companies.json) or bring a list. The starter ratings are historical and their original dates are unknown. Copy the reviewed targets to a private file and keep personal notes there. Reuse any existing private list.

Ask once for target roles, title variants, adjacent roles, locations, work modes, remote eligibility, job type, level and the experience ceiling. Record requirements, preferences and company exceptions in the [search profile](../ONBOARDING.md#confirm-the-search-profile).

Confirm the rating threshold and, for standalone research, base and stretch limits. Use [tracker admission](../docs/handoffs.md#tracker-admission) for matches that belong only in chat.

Before `init`, bind the private company list in `sources.rated_companies_path`. Create owner-only `inputs/blind-search-sources.csv` in the private installation using the [header below](#save-the-reusable-routes). Set its absolute path in the draft profile’s `private.refs.blind_search_sources`.

Reuse a bound CSV. If an installed profile has no binding, stage the file privately and follow the [migration guide](../docs/upgrade-and-recovery.md).

## 3. Verify the selected tools and handoff

| Selection | Check |
| --- | --- |
| Blind research | Public page reads, browser controls, Python and private files |
| Local Excel | [Writer runtime](../docs/local-excel.md) and actual save/readback |
| Google Sheets | Central's Drive/Sheets connection, workbook identity and save/readback |
| Separate research chat | Its workspace and [handoff](../docs/handoffs.md#producer-handoff) to central |
| Scheduled runs | The requested schedule, after tool checks and the pilot |

Use `doctor --workflow blind` with the saved config and evidence. Central checks its own capabilities before saving. Run the [Blind start check](../docs/operations.md#start-a-discovery-source) before opening job sites.

## 4. Build reusable career URLs

Start with one employer, then repeat for every enabled company and approved scope. Record a route or a specific gap for each.

1. Follow the employer’s careers link to its job board. Wait for the listings to load, then record the public board URL and sample posting IDs. On shared boards, confirm the employer or team.
2. Apply supported filters one at a time. Record the labels, the URL values the site uses and how the results change. Keep a broader search if filters could hide eligible jobs. Check experience and other unsupported criteria in the full postings.
3. Reopen the public first-page URL in a clean tab after removing any session data, selected job or later-page state. Check that the filters return and compare posting IDs. Open one posting to verify the employer, role and location. Use the [portal checks](../support/toolkit/PORTALS.md#live-recipe-acceptance) for pagination and empty results.
4. Save the route below. Keep a broader board or fallback for any scope the filter misses.

### Save the reusable routes

Use one row per route, with the reviewed company name and rating. Set `step` to the order to try each route and `scope` to the geography it covers.

```csv
step,company,rating,scope,source_type,url,search_or_filter,instructions
```

| `source_type` | What to save |
| --- | --- |
| `filtered_portal` | First-page URL and the filters it restores. |
| `job_board` | Public listing URL. If filters reset, save the tested clicks and how to reach more results. A rendered HTML board is enough. |
| `career_page` | Official careers page and the link or control that leads to open jobs. |
| `official_site_search` | Official search page or a query limited to the official domain when the board is blocked or the company filter fails. Verify exact postings. |

Keep the date, company, scope, observed and reopened URLs, restored filters, posting IDs, pagination status and blockers or resume steps in private evidence. Preserve existing CSV columns and fallback rows. Each run checks live pagination and screens current postings.

## 5. Pilot research, then save through central

1. Run a small real search and record gaps.
2. Verify the packet reached central. Have central save any accepted jobs and read them back. Record the actual [pilot evidence](../docs/agent-setup.md#5-pilot-the-selected-path).
3. For an existing preference change, follow the [replacement-pilot steps](../docs/preferences.md). Use the coordinator schedule if running in coordinated mode. A separate Blind timer needs a central run to import its packets.

Include the company list, CSV and route evidence in the [private setup summary](../../ONBOARDING.md#your-setup-summary).

## Use the results

Ask the research chat to follow the [Blind runbook](run.md). After a standalone run, ask central to [import ready packets](../run.md) with the paths from the setup summary.

## Change preferences

Follow [preference updates](../docs/preferences.md). Recheck affected routes when criteria, companies or career sites change, then update the setup summary.
