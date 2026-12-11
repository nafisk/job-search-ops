# Set up your job-search workflows

Choose the workflows you need. Ask the agent to reuse confirmed answers and follow each selected guide.

| Goal | Guide |
| --- | --- |
| Review a resume | [Resume](Resume/README.md) |
| Audit or edit a LinkedIn profile | [LinkedIn](LinkedIn/README.md) |
| Find openings and track applications | [Application Discovery](<Application Discovery/ONBOARDING.md>) |

Use supplied files for resume and LinkedIn content reviews. For operational workflows, keep the complete repo or reviewed release ZIP contents in a permanent folder the agent can access.

For the [video walkthrough](media/job-search-ops.mp4), choose [Application Discovery](<Application Discovery/ONBOARDING.md>), local Excel and all four sources. They share one tracker. You can also choose individual sources or add referral searches.

## Ask your agent to guide setup

```text
Read ONBOARDING.md and guide me through the workflows I choose. Reuse my
setup and confirmed answers. Explain the tools and permissions I need.

I authorize the documented setup for my choices, including the required
trackers, selected chats and delegation. Ask before installing software,
adding connections or expanding access. Preserve unrelated workflows.
Keep discovery and tracking within the selected scope.
Save my private setup summary with any blockers and the exact next request.
```

## Tools for your choices

| Tool | When to use it |
| --- | --- |
| Local files and [Python 3.10+](https://www.python.org/downloads/) | Operational workflows. The shared runtime requires POSIX file locking through `fcntl` and IANA timezone data. |
| Public search and page reads | Job research. |
| Browser controls | Use the agent’s internal browser for LinkedIn in the walkthrough. Sign in yourself. The agent verifies the selected session and preserves existing tabs and edits. |
| Google Drive and Sheets connector | A Google tracker or Sheets discovery export. Verify the account, workbook and permitted operations. |
| [Excel runtime](<Application Discovery/docs/local-excel.md>) | Built-in pure-Python OOXML writer (no Node or third-party Excel packages required). |
| Gmail or Calendar connectors | Gmail MCP for LinkedIn alerts. Tracking and sending yourself reports are separate choices. Calendar for selected interview tracking. |
| [Mac Messages MCP](https://github.com/carterlasalle/mac_messages_mcp) | Selected Messages tracking. Follow the [Messages setup guide](<Application Discovery/docs/messages.md>). |

Use the selected guide's access checks and report any missing access that affects the requested work. See [Application Discovery tools](<Application Discovery/docs/tools.md>).

## Choose where your private data lives

Share your résumé and preferences in your agent’s private setup chat. Pick one permanent location for your profile, workbook and history. Keep personal files out of the public repository’s tracked files.

- **In this checkout** use `private/job-search-data/` at the repo root. Git and release exports ignore `private/`.
- **In a separate private repo** choose a `job-search-data/` folder there.
- **Elsewhere on this machine** choose a folder only your account can read.

For a new setup, have the agent run this from `Application Discovery/support/` with the full path you chose.

```sh
python3 -m job_search_ops init-data-dir --dest "/absolute/path/to/job-search-data"
```

To initialize a new private Git repo on request, add `--git-root /absolute/path/to/parent --git-init`. If you move the data, run `python3 -m job_search_ops rebind-root --instance <new-instance-dir> --map <old-prefix>=<new-prefix>` and verify the new paths before resuming.

## Reuse an existing setup

Provide the private configuration or ledger path. Read its choices and verification records before asking for missing information. Preserve active settings, trackers and history. Use owner-only permissions on `instance/` and `tracker/` and keep one authoritative configuration per workflow.

## Your setup summary

Update `private/setup-summary.md` if you use the checkout's private folder. Otherwise, put the summary in your private setup folder. Preserve unrelated entries. For supplied-content reviews, return the handoff in chat.

Include these items:

1. Selected workflows, verified setup, actual pilot results and outstanding gaps.
2. The actual tracker file path or verified workbook link.
3. Absolute links to the canonical settings, ledger and runbook. Keep credentials and private correspondence out of the summary.
4. Assigned chats, ownership and manual mode or verified schedules.
5. One copyable next request with actual paths and scope, or the step needed to unblock setup.

Read the linked records when resuming. Follow the current verification state and holds. A summary grants no permission.
