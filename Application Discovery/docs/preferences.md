# Change your saved preferences

Use the existing version-two installation and Python 3.10+. Follow [operating rules](operations.md).

Update criteria, disable sources, change reporting or switch between manual and scheduled runs using the supported updater. It preserves tracker and chat IDs, accepted rows, receipts and history. Changing accounts, tracker provider or path, installation location or unbound chats requires a reviewed migration.

## Agent procedure

Commands run from `Application Discovery/support/`.

1. Read the installed `config.json` and `profile.json`. Make separate private **`update-config.json` and `update-profile.json`** drafts; point the draft config at the draft profile. Change only the user's requested choices. Keep canonical files unchanged until apply.
When changing search criteria, locations or experience ceilings, increment `role_policy.version`. If rated target companies are enabled, also increment `blind_policy.version`; changing rated-only rules requires its version bump. This prevents a late producer packet from silently reusing old qualification decisions. Disabling an integration also sets its profile `enabled`/`required` to false and its connection/identity fields to null; the private backup retains prior bindings.

2. Finish unresolved writes and report delivery first. Before changing discovery criteria or disabling discovery, save and report queued packets under their original policy. Never delete queues or journals to make an update pass.
3. Review the plan:

```sh
python3 -m job_search_ops preferences-plan --config /absolute/private/config.json --candidate /absolute/private/update-config.json --output /absolute/private/preferences-plan.json
```

The plan shows exact changed fields, selected tool requirements, `pilot_required` workflows and schedule actions. A required pilot still holds execution when `schedule_actions` is empty. Preserve the returned `expected_digest`; it binds the plan to the current installation. New permissions/connections remain subject to the user's selected authorization.

4. Apply that exact reviewed plan, substituting its actual digest:

```sh
python3 -m job_search_ops preferences-apply --config /absolute/private/config.json --plan /absolute/private/preferences-plan.json --expected-digest EXPECTED_DIGEST
```

This updates only private local settings, execution plan, source policies, runtime profile and prompts. It writes a private backup before changes. If interrupted, rerun **the same command and plan**; ordinary queue work is blocked while the transaction is unfinished. Stale plans or unexpected file changes stop for inspection. The `.setup.lock` file is now a persistent operating-system lock; its presence alone is normal and process termination releases ownership. Do not delete it. Unrecognized legacy lock contents require inspection before migration. A completed replay does not repeat changes.

5. Recheck each affected workflow with `doctor --config /absolute/private/config.json --workflow main` (or `blind`), adding the current native evidence bundle. Tool readiness alone does not clear a pilot hold.
6. Run an **explicitly requested manual pilot** for each workflow in `pilot_required`. Use `preferences_update.update_id` from `installation.json` as `UPDATE_ID`:

```sh
python3 -m job_search_ops run-check --config /absolute/private/config.json --workflow main --pilot-update-id UPDATE_ID
```

Supply that same flag to the pilot's `enqueue`, `prepare`, `tracking-prepare`, `authorize-write`, `local-sync`, `local-update`, `brief-prepare` and `brief-sending` commands as applicable. The flag authorizes only that manual invocation; it does not change the saved gate. **Never put it in a schedule prompt or let a scheduled run declare itself a pilot.** Unaffected workflows continue normally.

7. Record actual new acceptance through `first-pass-record`. Both the captured accepted run manifest and its native evidence must contain the current `preferences_update_id`; adding the ID to an old receipt does not qualify. Verified acceptance clears that workflow's hold and records its `pilot_passes`, preserving the original first-pass history. Ordinary source work, queue submissions, new writes and report sends stay held until then. Existing uncertain effects can still be read back and reconciled.

Reuse unaffected pilot evidence for timing-only changes. Reconcile a requested pause immediately.

An existing Excel installation run by an external coordinator can update its tracker admission rule, `discovery.linkedin` selection, and policy versions with the verified workbook binding as its only CLI resource. The plan leaves external prompts and schedules with their owner. Verify the existing scheduler and its report destination on that host. Use the exact update ID and actual workbook and delivery readback for its replacement pilots. This records acceptance of the changed local policy or LinkedIn writer scope only. Managed chats, prompts, first-time setup and chat-backed source, account or schedule changes still use the regular binding process.

## Schedules

Local apply does **not** activate, pause, recreate or delete any automation. An existing timer may remain active, but the durable execution gate stops affected work before source access. Every scheduled invocation must run the [start check](operations.md#routine-operation).

- **No schedule bound:** a requested time produces `create_after_doctor_and_pilot`. Follow [agent setup](agent-setup.md#6-finish-manually-or-enable-chosen-schedules), then use `schedule-plan` and the selected scheduler.
- **Existing schedule:** the plan names its exact resource ID and before/after request. Read that automation through the scheduler, reconcile any drift, and update only reviewed fields. Retain its ID, chat, timing, activation and notification settings unless that field was requested to change. Disabling a scheduled workflow produces a requested pause, not deletion.
- Record actual saved readback with `preferences-schedule-record --config /absolute/private/config.json --update UPDATE_ID --workflow main --evidence /absolute/private/schedule-evidence.json --observation OBSERVATION_ID`. Use `blind` for the rated target company source. The [native evidence](native-evidence.md) must bind the installation and `preferences_update_id`, exact automation ID and saved prompt/timing/status. Verify the full saved recurrence: every day at the chosen local time, without alternate intervals, weekday limits or an end condition. Matching only the clock time is insufficient. Pending reconciliation stays visible and prevents another preferences update or new schedule plan.

If an automation update has an unknown outcome, read back that same ID before any retry. Do not create a replacement. Retain the local update backup and pending schedule actions until resolved.
