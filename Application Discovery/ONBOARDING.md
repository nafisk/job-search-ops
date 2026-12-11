# Set up Application Discovery

For the [video setup](../README.md#set-it-up-with-your-agent), choose **local Excel**, the **four sources** below and **chat reports**. Open the full repo on the host that will run the jobs. Check [Python and tool access](docs/tools.md#workflow-requirements) and [choose a private folder](../ONBOARDING.md#choose-where-your-private-data-lives). Reuse an existing installation when available.

## Choose your workflow

Reuse saved answers and ask one choice at a time. Select at least one discovery or tracking source.

| Choice | Confirm |
| --- | --- |
| Discovery | Gmail job alerts, Blind companies, LinkedIn Jobs feeds, Top Tech Careers (`careers_dataset`), or any combination. A referral list adds employer labels and can support searches for named companies. |
| Tracker | A private Excel file (Python is enough) or the Google account and workbook destination. |
| Tracking | Gmail, Calendar, Apple Messages, or off. Confirm scope and the initial window for selected sources. |
| Timing and reports | Timezone, manual or scheduled runs, and chat, self-email or both. Confirm schedule details and send permission when selected. |
| Export | Off, local Excel or Google Sheets. The [three-tab export](docs/discovery-export.md) uses a separate workbook. |
| Tracker admission | An optional [save rule](docs/handoffs.md#tracker-admission) for stricter experience or level limits than the research scope. |

## Confirm the search profile

For discovery, use [résumé intake](docs/resume-intake.md) to confirm experience, preferences and search requirements. Tracking-only setup can skip this.

Share your résumé, target roles, locations and limits in the setup chat. Confirm which preferences are strict. The remote backend role and two years of experience in the video are examples.

## Prepare selected sources

| Source | What to do | How to check it |
| --- | --- | --- |
| [Blind companies](<Blind Company Research/ONBOARDING.md>) | Confirm a rating cutoff and choose companies from the historical starter list or your own list. Save their career pages. | Open a saved company page and verify its search filters. |
| [Top 500](<Careers Dataset/run.md>) | Supply or build a private list of employer job boards with the agent. The repo does not include a current Top 500 list. | Verify the employer and a posting on a configured board. Count missing or blocked boards separately. |
| [LinkedIn alerts via Gmail](docs/linkedin-alerts.md) | Sign in to LinkedIn in the agent’s **internal browser**. Search by role and location, set daily email alerts to Gmail and connect Gmail MCP. | Verify the mailbox and pull a job link from a real incoming alert. If none has arrived, mark the check pending. |
| [LinkedIn Jobs](helpers/linkedin-discovery.md) | Use that same signed-in internal browser to read personalized job feeds directly. | Open each available feed and verify a job link. Flag any unavailable feed. |

For other setups, select just the sources you need. [Referral searches](docs/referrals.md), application tracking and emailing yourself a report are separate choices.

## Verify access

Verify the [selected tools](docs/tools.md) on the scheduled host. The user signs in. Gmail discovery needs search and read access for the selected mailbox. Only request send access for an explicitly selected self-email report. Do not grant delete, archive or modify access. For public boards with local Excel and chat only, skip Gmail and LinkedIn login.

Follow [agent setup](docs/agent-setup.md) and the [operating rules](docs/operations.md). Keep affected schedules off until the selected accounts, tools and pilot are verified.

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

Run a small pilot for each selected source. Verify the handoffs, reopen the workbook and compare it with the chat report. Where two sources found the same posting, check for one **Jobs** row and both sightings in **Job Sources**. For referrals, check one match and one unmatched job. Identify any untested steps.

For the video setup, confirm the [four daily runs](docs/scheduled.md#the-four-daily-runs) after the pilot and verify the saved schedules. Record results and gaps in the [private setup summary](../ONBOARDING.md#your-setup-summary).

## Optional prefill

Ask your agent to prepare forms if you want to avoid retyping details such as your name and email. This repo [queues eligible jobs for review](docs/scheduled.md#plan-zero-essay-preparation). Filling a form requires a separately configured browser tool and private preparation instructions. Enable that step explicitly. Use verified answers only, leave essays and missing information for manual review, and **stop before Submit**. You check the answers and submit.

## Your first run

Ask the configured main chat to follow [run.md](run.md) with the installation path from your summary. Use [preferences](docs/preferences.md) for later changes.
