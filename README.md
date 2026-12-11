# Job Search Ops

Get one morning shortlist in chat and Excel. Your agent checks four sources against your preferences, combines duplicate listings and flags anything it couldn't verify. You review and submit each application.

[![Watch the walkthrough. Four sources feed one coordinator, one Excel tracker and your application review.](media/workflow.png)](media/job-search-ops.mp4)

**[Watch the walkthrough (1:33)](media/job-search-ops.mp4)** · [Download MP4 (7.4 MB)](https://raw.githubusercontent.com/nafisk/job-search-ops/main/media/job-search-ops.mp4) · [Captions](media/job-search-ops.srt) · [Full-size diagram](media/workflow.png)

## Set it up with your agent

Open the full repo in your agent on the machine that will run the automation. Use macOS or Linux with Python 3.10+. Paste this into chat.

```text
Read ONBOARDING.md and walk me through Application Discovery as shown
in the video. Use local Excel, all four sources and a morning chat report.
Reuse my saved choices and ask one question at a time. Run a small test
and show me the saved jobs and any gaps before enabling the four daily
runs in my time zone. Leave prefill off until I ask. Never submit for me.
```

1. **Set your preferences.** Share your résumé, target roles, locations and limits in chat. Choose [where to save your private data](ONBOARDING.md#choose-where-your-private-data-lives).
2. **Connect the [four sources](<Application Discovery/ONBOARDING.md#prepare-selected-sources>).** Choose companies using Blind ratings and supply or build your Top 500 company list. Sign in to LinkedIn in the agent’s **internal browser** for direct searches. Send daily LinkedIn alerts to Gmail and have the agent use Gmail MCP to pull a job link from a real alert.
3. **Test, then schedule.** Check the saved workbook and chat report. Set the [daily schedule](<Application Discovery/docs/scheduled.md#the-four-daily-runs>) in your time zone. LinkedIn runs at 5 PM and 5 AM, Top 500 at 4 AM, and the coordinator adds Blind and Gmail at 6 AM. Keep the host online and signed in.

If three sources find the same opening, you get one **Jobs** row with the links recorded in **Job Sources**. [Optional prefill](<Application Discovery/ONBOARDING.md#optional-prefill>) saves retyping on supported forms and stops before submission.

## Other ways to use this repo

Choose fewer sources, run manually or use Google Sheets in [Application Discovery](<Application Discovery/README.md>). For a standalone review, go straight to [résumé feedback](Resume/README.md) or [LinkedIn profile feedback](LinkedIn/README.md).
