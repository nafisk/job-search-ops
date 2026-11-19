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

Confirm the [search profile](../ONBOARDING.md#confirm-the-search-profile) and rating threshold. Ask what roles the user is targeting and which title variants or adjacent roles to include. Confirm location, remote eligibility, work mode, job type, level and the maximum required experience. Record hard requirements and preferences. Ask once for criteria that apply across companies and record any company-specific exceptions.

Confirm separate base and stretch limits for standalone research. Use [tracker admission](../docs/handoffs.md#tracker-admission) when some research matches belong only in chat.

For a fresh installation, create an owner-only `inputs/blind-search-sources.csv` in the private installation folder. Start with the [header below](#save-the-reusable-routes) and set its absolute path in `private.refs.blind_search_sources` in the draft profile before `init`. Bind the reviewed company list separately in `sources.rated_companies_path`. Reuse an existing route file and its path. If an installed profile lacks the binding, stage the route file privately and review the binding change through the [migration guide](../docs/upgrade-and-recovery.md).

## 3. Verify the selected tools and handoff

| Selection | Check |
| --- | --- |
| Blind research | Public page reads, browser controls, Python and private files |
| Local Excel | [Writer runtime](../docs/local-excel.md) and actual save/readback |
| Google Sheets | Central's Drive/Sheets connection, workbook identity and save/readback |
| Separate research chat | Its workspace and [handoff](../docs/handoffs.md#producer-handoff) to central |
| Scheduled runs | The requested schedule, after tool checks and the pilot |

Use `doctor --workflow blind` with the saved config and evidence. Central checks its own selected capabilities before saving. Run the [mandatory start check](run.md) before source access.

## 4. Build reusable career URLs

During setup, check every enabled company in the reviewed list against its confirmed search scope. Start with a representative employer to confirm the method, then work through the rest. Record an entry or a named gap for every company and scope.

1. **Open the official jobs board.** Start at the company's careers page and follow its open-roles link, including an employer-linked hiring platform or parent-company board. Check that it lists postings for the intended employer or team. Record the working broad entry, one or more exact posting links or IDs, and any visible filters and pagination. Wait for results to load on dynamic pages.
2. **Apply filters in the browser.** Use the board's controls one at a time for each approved scope, such as NYC and eligible U.S. remote. Try location, remote, team or keywords, employment type and level where available. Record the exact selected labels, the values the site puts in the address, and how the results change. Use the values observed on that site. Keep a broader route if titles, years of experience or level labels can hide eligible roles. Screen those requirements in the full postings.
3. **Reopen the first-page URL in a clean tab.** Verify that it restores the intended filters and compare exact posting IDs with the original search. Open a representative posting and confirm its employer, role and location. If the address includes a selected job, session data or a later page, test a clean first-page URL before saving it. Save only a public URL that passes readback. Use the [portal checks](../support/toolkit/PORTALS.md#live-recipe-acceptance) to validate pagination and distinguish a real empty result from a loading or inaccessible page.
4. **Save the route that worked.** If the filters persist, save the filtered URL. If they reset, reopen the public board and verify the clicks needed to reapply them. If a filtered board omits part of the scope, retain the verified broader board or a fallback for the omitted scope. Use official public search as a fallback when the board is blocked or a provider's company filter cannot be verified.

### Save the reusable routes

Use one row per route. Keep the employer name and rating from the reviewed list. Number `step` in the order the runner should try the routes, and use `scope` for the geography the route actually covers.

```csv
step,company,rating,scope,source_type,url,search_or_filter,instructions
```

| `source_type` | What to save |
| --- | --- |
| `filtered_portal` | The verified first-page URL and restored filters. In `instructions`, note any additional screening or uncovered scopes. |
| `job_board` | The working public listing URL, exact controls to reapply any filters, and how to reach more results. A broad HTML board works here. Record a structured source only when its public URL, results and pagination have been verified. |
| `career_page` | The official starting page and the link or control that leads toward open jobs. |
| `official_site_search` | An official search page or a query restricted to the official domain, with any limits. Open exact official postings before using a result. |

Keep browser evidence in the private installation. Record the checked date, employer and scope, observed and reopened URLs, restored controls, sample posting IDs, pagination status and any blocker or resume step. Preserve existing CSV columns and fallback rows when updating the file. Verify the resulting list covers every enabled employer and flag routes still awaiting validation. A working first-page URL is reusable for discovery. Each run still needs to check live pagination and screen current postings.

## 5. Pilot research, then save through central

1. Run a small real search and record gaps.
2. Verify the packet reached central. Have central save any accepted jobs and read them back. Record the actual [pilot evidence](../docs/agent-setup.md#5-pilot-the-selected-path).
3. For an existing preference change, follow the [replacement-pilot steps](../docs/preferences.md). Use the coordinator schedule if running in coordinated mode. A separate Blind timer needs a central run to import its packets.

Save the [private setup summary](../../ONBOARDING.md#your-setup-summary) with the actual config, company list, source CSV, route evidence, tracker and chat bindings, verified or pending checks, timing and exact run requests.

## Use the results

Ask the research chat to follow the [Blind runbook](run.md). After a standalone run, ask central to [import ready packets](../run.md) with the paths from the setup summary.

## Change preferences

Follow [preference updates](../docs/preferences.md) for company, policy and timing changes. Revalidate only the routes affected by changed criteria, company lists or careers sites. Preserve private list and history paths. Update the setup summary after verification.
