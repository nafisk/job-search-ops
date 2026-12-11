"""Local command entrypoint. Connected operations are performed by the selected agent tools."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
import tempfile

from .config import ConfigError, execution_plan, load_config, no_symlink, read_json, require
from .host_evidence import load_evidence, verify


def parser():
    root = argparse.ArgumentParser(description="Local setup, queue, and tracker write helpers. No network calls or schedule activation.")
    commands = root.add_subparsers(dest="command", required=True)
    def command(name, description, fields=()):
        p = commands.add_parser(name, help=description)
        p.add_argument("--output", help="Save JSON to this private path instead of stdout")
        if name in {"run-check", "enqueue", "prepare", "tracking-prepare", "authorize-write", "local-sync", "local-update", "brief-prepare", "brief-sending", "discovery-export-plan"}:
            p.add_argument("--pilot-update-id", help="Only for an explicitly requested manual replacement pilot; never save this flag in schedules")
        for field in fields:
            p.add_argument("--" + field, required=True)
        return p
    command("run-check", "Check whether the selected workflow may run before accessing sources", ("config", "workflow"))
    command("role-state", "Read accepted job aliases and private referral history", ("root", "workbook"))
    command("preferences-plan", "Review a same-installation settings change", ("config", "candidate"))
    command("preferences-apply", "Apply or resume the exact reviewed local settings change", ("config", "plan", "expected-digest"))
    command("preferences-schedule-record", "Record native readback of an existing schedule update", ("config", "update", "workflow", "evidence", "observation"))
    p = command("referrals-prepare", "Plan selected companies into the watchlist and portal registry", ("config",))
    p.add_argument("--snapshot", help="Required native readback for Google; local reads its bound workbook")
    command("referrals-retry", "Rearm a settled failed Google seed after exact unchanged readback", ("config", "snapshot", "settlement"))
    command("referrals-cancel", "Archive an unattempted referral seed for replanning", ("config",))
    command("referrals-authorize", "Check fresh Google watchlist before the exact seed write", ("config", "snapshot"))
    p = command("referrals-commit", "Verify saved referral rows before publishing their registry", ("config",))
    p.add_argument("--snapshot", help="Required native Google readback; local reads its bound workbook")
    command("tracking-review", "Review exact Google job identities and current manual fields", ("workbook", "snapshot"))
    p = command("tracking-prepare", "Prepare an evidence-backed Google tracking change journal", ("root", "workbook", "snapshot", "plan"))
    p.add_argument("--owner", default="central")
    command("init", "Initialize a private instance without connecting accounts", ("config",))
    command("setup-plan", "Review selected storage, sources, chats, permissions and schedules without effects", ("config",))
    command("discovery-export-plan", "Read the selected export destination and accepted posting rows", ("config",))
    command("discovery-export-merge-status", "Preserve manual application status in a prepared export", ("plan", "current"))
    p = command("discovery-export-select", "Select the destination for the next discovery export", ("config", "destination"))
    p.add_argument("--local-path", help="Absolute private path to a separate Excel export")
    p.add_argument("--spreadsheet-id", help="Verified native Google Sheets export ID")
    p.add_argument("--google-identity", help="Observed identity of the connected Google account")
    p = command("doctor", "Check installed tools and current native evidence", ("config",))
    p.add_argument("--evidence"); p.add_argument("--check-staging", action="store_true")
    p.add_argument("--workflow", choices=("main", "blind"), help="Check only this workflow’s dependencies")
    command("prompts", "Write prompts using verified real resource bindings", ("config",))
    command("runtime-profile", "Resolve the strict toolkit profile with actual resource bindings", ("config",))
    p = command("schedule-plan", "Prepare only selected schedules after verified first passes", ("config",))
    p.add_argument("--evidence")
    p.add_argument("--workflow", choices=("main", "blind"), help="Prepare only this workflow’s schedule")
    for name, description in (("referrals-local", "Seed and verify the selected private Excel watchlist"),
                              ("local-init", "Create and verify the selected private Excel tracker"),
                              ("local-sync", "Merge queued discoveries into the selected private Excel tracker"),
                              ("local-update", "Apply an evidence-backed tracking update to the selected private Excel tracker")):
        p = command(name, description, ("config",))
        p.add_argument("--node", default=None, help="Optional Node binary for legacy artifact-tool engine; omit to use built-in pure-Python OOXML writer")
        p.add_argument("--node-modules", default=None, help="Optional node_modules containing @oai/artifact-tool")
        if name == "local-update": p.add_argument("--plan", required=True)
    command("resource-intent", "Reserve a resource effect before invoking a native tool", ("config", "kind", "key", "request"))
    command("resource-uncertain", "Record an unknown creation outcome", ("config", "kind", "key"))
    command("resource-record", "Record a native resource readback", ("config", "kind", "key", "evidence", "observation"))
    command("first-pass-record", "Record acceptance of an actual live initial run", ("config", "workflow", "evidence", "observation"))
    command("snapshot", "Assemble native metadata and request/CellData response pairs", ("metadata", "reads"))
    command("bootstrap", "Prepare native formatting for an empty imported tracker", ("snapshot",))
    command("enqueue", "Validate and queue a source packet", ("root", "packet"))
    command("pending", "List queued imports", ("root",))
    command("prepare", "Prepare the sole-writer native batch", ("root", "workbook", "snapshot", "owner"))
    for name in ("authorize-write", "commit", "reconcile"):
        p = command(name, "Check fresh native state against the durable write journal", ("root", "journal", "snapshot"))
        if name == "reconcile": p.add_argument("--settlement", help="Saved evidence that an uncertain native operation has terminated")
    command("cancel-unattempted", "Cancel an unattempted journal after inspection", ("root", "journal", "owner"))
    command("release-claim", "Release a resolved workbook writer claim", ("root", "workbook", "owner"))
    command("brief-prepare", "Reserve newly saved roles for one brief", ("root", "brief"))
    command("brief-cancel", "Release an unattempted brief without acknowledging receipts", ("root", "brief"))
    command("brief-sending", "Record an intended delivery before sending", ("root", "brief", "delivery"))
    command("brief-reconcile", "Verify an external historical delivery and record only named receipts without sending", ("config", "brief", "evidence"))
    command("brief-delivered", "Commit exact successful delivery evidence", ("root", "brief", "evidence"))
    # Optimization & pluggable-producer helpers
    command("prefilter", "Deterministic zero-token pre-filter before LLM job screening", ("config", "input"))
    p = command("seen-cache-check", "Split candidates into already-seen cache hits vs needs processing", ("root", "input"))
    p.add_argument("--policy-version")
    p = command("seen-cache-update", "Record screening or exclusion outcomes in state/seen-postings-cache.json", ("root", "input"))
    p.add_argument("--policy-version")
    p.add_argument("--ttl-days", type=int, default=14)
    command("seen-cache-seed-workbook", "Seed state/seen-postings-cache.json from bound local Job Tracker.xlsx", ("config",))
    command("seen-cache-remove", "Remove specific keys from state/seen-postings-cache.json (comma-separated)", ("root", "keys"))
    command("applied-cache-check", "Check candidates locally against state/applied-history.json", ("root", "input"))
    p = command("applied-cache-update", "Update state/applied-history.json with verified applied records", ("root", "input"))
    p.add_argument("--gmail-sync-at")
    p.add_argument("--mailbox-wide-sync-at")
    p.add_argument("--targeted-check-at")
    command("applied-cache-sync-workbook", "Sync applied rows from Job Tracker.xlsx into state/applied-history.json", ("config",))
    command("applied-cache-sync-ledger", "Safely ingest ONLY confirmed-submitted records from an application ledger JSON", ("root", "ledger"))
    p = command("export-candidates", "Export a versioned read-only candidate snapshot from Job Tracker.xlsx", ("config",))
    p.add_argument("--out-path")
    p.add_argument("--as-of")
    p.add_argument("--blocklist")
    command("packet-precheck", "Read-only validate a staged packet against schema and approved-policies.json", ("root", "packet"))
    p = command("render-brief", "Render prioritized chat, plain-text, and HTML briefs with identical URLs", ("config", "run-date", "input", "out-dir"))
    p.add_argument("--standup", action="store_true", help="Freeze a two-line daily scorecard with the links in every format")
    p.add_argument("--operational-note")
    p.add_argument("--include-backlog", action="store_true")
    p.add_argument("--blocklist")
    p.add_argument("--no-filter-applied", action="store_true")
    command("verify-brief", "Verify chat/plain/HTML parity, snapshot hash, and recipient before sending", ("config", "out-dir", "verified-rows"))
    command("check-install", "Check approved bindings and generated configuration", ("config",))
    p = command("run-status", "Record private stage results for one scheduled attempt", ("root","source","run-id","slot"))
    p.add_argument("--stage", action="append", default=[])
    p.add_argument("--finish", action="store_true")
    command("daily-inputs", "Verify previous evening and morning collector evidence without consuming it", ("config", "as-of"))
    p = command("ops-dashboard", "Refresh private HTML and local source analytics", ("config","as-of"))
    p.add_argument("--html-out", help="Write HTML here instead of the private monitor (JSON uses --output)")
    p = command("prep-plan", "Reconcile the preparation review queue", ("config","run-id","as-of"))
    p.add_argument("--decisions")
    p.add_argument("--same-morning", action="store_true",
                   help="Use the active morning coordinator’s verified frozen brief before final chat readback. "
                        "Does not acknowledge delivery. Otherwise require confirmed chat or carry-only overflow.")
    p = command("freshness", "List stale URLs or record exact employer evidence", ("config","as-of"))
    p.add_argument("--observations")
    p.add_argument("--limit", type=int, default=20)
    command("metrics-log", "Append one run health record to evidence/metrics.jsonl", ("root", "entry"))
    p = command("ats-diff", "Concurrently fetch public ATS JSON boards and emit only new pre-filtered postings", ("config", "sources"))
    p.add_argument("--run-id", help="Stable recovery ID for this board snapshot and lane")
    p.add_argument("--lane", choices=("all", "fast", "paced"), default="all")
    p.add_argument("--cache-minutes", type=int, default=0)
    p.add_argument("--no-snapshot-update", action="store_true")
    p.add_argument("--no-prefilter", action="store_true")
    p.add_argument("--max-workers", type=int, default=10)
    p.add_argument("--snapshot-file", default="board-snapshots.json")
    p.add_argument("--health-file", default="board-health.json")
    p.add_argument("--max-pages", type=int)
    p = command("cooloff-list", "List active and expired company cooloffs", ("root",))
    p.add_argument("--as-of")
    p = command("cooloff-set", "Add or update company cooloff(s) from --input JSON or --company/--rejected-date", ("root",))
    p.add_argument("--input")
    p.add_argument("--company")
    p.add_argument("--rejected-date")
    p.add_argument("--months", type=int, default=6)
    p.add_argument("--stage", default="")
    p.add_argument("--role", default="")
    p.add_argument("--evidence-ref", default="")
    p.add_argument("--notes", default="")
    p.add_argument("--aliases", default="")
    command("cooloff-remove", "Remove a company from state/company-cooloffs.json", ("root", "company"))
    p = command("cooloff-toggle", "Enable or disable company cooloff filtering", ("root", "enabled"))
    p.add_argument("--default-months", type=int)
    p = command("cooloff-check", "Filter candidates against active company cooloffs", ("root", "input"))
    p.add_argument("--as-of")
    p = command("cooloff-newly-expired", "List unannounced cooloffs that have reached cooloff_until", ("root",))
    p.add_argument("--as-of")
    p = command("cooloff-ack-expired", "Mark newly expired cooloffs as announced after verified brief delivery", ("root",))
    p.add_argument("--companies")
    p.add_argument("--as-of")
    p = command("ats-repair-candidates", "List broken ATS endpoints eligible for bounded sub-agent repair", ("root",))
    p.add_argument("--health-file", default="board-health.json")
    p.add_argument("--max-per-run", type=int, default=3)
    p.add_argument("--max-attempts", type=int, default=2)
    p.add_argument("--cooldown-days", type=int, default=7)
    p.add_argument("--as-of")
    p = command("ats-repair-apply", "Live-verify and atomically apply a repaired ATS endpoint", ("root", "sources", "company", "provider", "api-url"))
    p.add_argument("--board-url", default="")
    p.add_argument("--board-token", default="")
    p.add_argument("--job-url-prefix", default="")
    p.add_argument("--health-file", default="board-health.json")
    p.add_argument("--skip-live-verify", action="store_true")
    p.add_argument("--notes", default="")
    p = command("ats-repair-record", "Record a non-fix ATS repair outcome (failed, verified_empty_ok, waf_blocked, moved_to_custom_portal, quarantine)", ("root", "company", "outcome"))
    p.add_argument("--sources")
    p.add_argument("--fallback-csv")
    p.add_argument("--health-file", default="board-health.json")
    p.add_argument("--max-attempts", type=int, default=2)
    p.add_argument("--cooldown-days", type=int, default=7)
    p.add_argument("--notes", default="")
    p.add_argument("--as-of")
    p = command("init-data-dir", "Scaffold a private data directory (new repo, existing repo subdir, or local private/)", ())
    p.add_argument("--dest", required=True, help="Target data directory path")
    p.add_argument("--git-init", action="store_true", help="Initialize a new Git repo if not already inside one")
    p.add_argument("--git-root", help="Optional enclosing Git repo root (e.g. ~/Developer/agent-data)")
    p.add_argument("--ignore", action="append", default=[], help="Extra .gitignore entries to ensure")
    p = command("rebind-root", "Rewrite installation paths and recompute integrity digests after moving data", ())
    p.add_argument("--instance", required=True, help="New instance_root directory path")
    p.add_argument("--map", dest="path_maps", action="append", required=True, help="Path rewrite rule old_prefix=new_prefix (repeatable)")
    return root


def one_observation(args):
    observations = [r for r in load_evidence(args.evidence) if r.observation_id == args.observation]
    if len(observations) != 1:
        raise ConfigError("evidence: choose one unique observation ID")
    return observations[0]


def run(args):
    from .setup import execution_context
    with execution_context(pilot_update_id=getattr(args, "pilot_update_id", None)):
        return run_command(args)


def run_command(args):
    name = args.command
    if name == "preferences-apply":
        from .preferences import apply_preferences
        return apply_preferences(args.config, read_json(args.plan), args.expected_digest), 0
    config = load_config(args.config) if hasattr(args, "config") else None
    if name == "brief-reconcile":
        from .queue import reconcile_delivery
        return reconcile_delivery(config, args.brief, read_json(args.evidence)), 0
    if name == "daily-inputs":
        from .daily import inputs
        return inputs(config, args.as_of), 0
    if name == "run-status":
        from .operations import record
        return record(args.root, args.source, args.run_id, args.slot, args.stage, args.finish), 0
    if name == "check-install":
        from .operations import check_install
        result = check_install(config)
        return result, 0 if result["ready"] else 2
    if name in {"ops-dashboard", "prep-plan", "freshness"}:
        import datetime
        from . import operations, dashboard
        day = datetime.date.fromisoformat(args.as_of)
        if name == "ops-dashboard":
            return dashboard.write(config, day, args.html_out), 0
        if name == "freshness":
            return operations.freshness(config, day, read_json(args.observations) if args.observations else (), args.limit), 0
        return operations.prep_plan(config, args.run_id, day, read_json(args.decisions) if args.decisions else (),
                                    same_morning=args.same_morning), 0
    if name == "doctor":
        from .doctor import run_doctor
        result = run_doctor(config, load_evidence(args.evidence) if args.evidence else (), verify,
                            check_staging=args.check_staging, workflow=args.workflow)
        return result, 0 if result["ready"] else 2
    if config is not None:
        from . import setup
        if name == "run-check": result = setup.run_check(config, args.workflow)
        elif name.startswith("preferences-"):
            from . import preferences
            if name == "preferences-plan":
                result = preferences.preference_plan(config, load_config(args.candidate))
            else:
                result = preferences.record_schedule_reconciliation(config, args.update, args.workflow, one_observation(args), verify)
        elif name.startswith("referrals-"):
            from . import referrals
            from .snapshots import read_data
            snapshot = read_data(args.snapshot) if getattr(args, "snapshot", None) else None
            if name == "referrals-retry": result = referrals.retry_google(config, snapshot, read_json(args.settlement))
            elif name == "referrals-cancel": result = referrals.cancel_unattempted(config)
            elif name == "referrals-prepare": result = referrals.prepare(config, snapshot)
            elif name == "referrals-authorize": result = referrals.authorize(config, snapshot)
            elif name == "referrals-commit": result = referrals.commit(config, snapshot)
            else: result = referrals.local_seed(config, args.node, args.node_modules)
        elif name == "setup-plan": result = setup.setup_plan(config)
        elif name.startswith("discovery-export-"):
            from . import discovery_export
            if name == "discovery-export-plan":
                result = discovery_export.prepare(config)
            else:
                result = discovery_export.select(config, args.destination, local=args.local_path,
                                                 spreadsheet_id=args.spreadsheet_id, google_identity=args.google_identity)
        elif name == "init": result = setup.init_instance(config)
        elif name == "prompts": result = setup.prepare_prompts(config)
        elif name == "runtime-profile": result = setup.runtime_profile(config)
        elif name == "schedule-plan": result = setup.prepare_schedules(config, load_evidence(args.evidence) if args.evidence else (), verify, workflow=args.workflow)
        elif name in {"local-init", "local-sync", "local-update"}:
            require(execution_plan(config)["tracker"]["provider"] == "local_xlsx", "tracker", "local Excel is not selected")
            from . import local_excel
            if name == "local-init":
                intent = setup.prepare_resource(config, "tracker", "tracker", {"provider": "local_xlsx", "path": config["tracker"]["path"]})
                if intent["action"] == "reuse_verified":
                    local_excel.inspect_workbook(config["tracker"]["path"], intent["resource_id"])
                    result = intent
                else:
                    result = setup.record_local_tracker(config, local_excel.initialize(config, args.node, args.node_modules))
            else:
                workbook = setup.runtime_profile(config)["trackers"]["jobs"]["workbook_id"]
                if name == "local-sync":
                    result = local_excel.merge(config["instance_root"], workbook, config["tracker"]["path"], args.node, args.node_modules)
                else:
                    require(bool(execution_plan(config)["tracking"]), "tracking", "tracking is not selected")
                    result = local_excel.update_tracking(config["instance_root"], workbook, config["tracker"]["path"], read_json(args.plan), args.node, args.node_modules)
        elif name == "resource-intent": result = setup.prepare_resource(config, args.kind, args.key, read_json(args.request))
        elif name == "resource-uncertain": result = setup.mark_resource_uncertain(config, args.kind, args.key)
        elif name == "resource-record": result = setup.record_resource(config, args.kind, args.key, one_observation(args), verify)
        elif name == "first-pass-record": result = setup.record_first_pass(config, args.workflow, one_observation(args), verify)
        elif name == "prefilter":
            from . import prefilter
            result = prefilter.prefilter_candidates(config, args.input)
        elif name == "seen-cache-seed-workbook":
            from . import seen_cache
            result = seen_cache.seed_from_workbook(config)
        elif name == "applied-cache-sync-workbook":
            from . import applied_cache
            result = applied_cache.sync_applied_from_workbook(config)
        elif name == "export-candidates":
            from . import report_helpers
            result = report_helpers.export_candidate_snapshot(config, args.out_path, as_of=args.as_of, blocklist_path=args.blocklist)
        elif name == "render-brief":
            from . import report_helpers
            result = report_helpers.render_brief(
                config,
                args.run_date,
                args.input,
                args.out_dir,
                standup=args.standup,
                operational_note=args.operational_note,
                include_unapplied_backlog=args.include_backlog,
                blocklist_path=args.blocklist,
                filter_applied=not args.no_filter_applied,
            )
        elif name == "verify-brief":
            from . import report_helpers
            result = report_helpers.verify_brief(config, args.out_dir, args.verified_rows)
        elif name == "ats-diff":
            from . import ats_fetcher
            result = ats_fetcher.run_ats_diff(config, args.sources, max_workers=args.max_workers,
                                              update_snapshot=not args.no_snapshot_update,
                                              run_prefilter=not args.no_prefilter,
                                              snapshot_file=args.snapshot_file,
                                              health_file=args.health_file,
                                              max_pages=args.max_pages, lane=args.lane, cache_minutes=args.cache_minutes,
                                              run_id=args.run_id)
        else: raise ConfigError("command: unsupported setup operation")
        return result, 0
    if name == "discovery-export-merge-status":
        from .discovery_export import merge_status
        from .snapshots import read_data
        return merge_status(read_data(args.plan), read_data(args.current)), 0
    if name == "snapshot":
        from .snapshots import assemble, read_data
        return assemble(read_data(args.metadata), read_data(args.reads)), 0
    if name == "bootstrap":
        from .bootstrap import plan
        from .snapshots import read_data
        return plan(read_data(args.snapshot)), 0
    from . import queue, sheets
    if name in {"prepare", "tracking-prepare", "authorize-write", "commit", "reconcile"}:
        # Match the queue's existing root normalization (including platform symlink aliases).
        # Installation config validation still rejects user-configured symlinks.
        manifest_path = no_symlink(Path(args.root).expanduser().resolve() / "installation.json")
        if manifest_path.exists():
            binding = read_json(manifest_path).get("resources", {}).get("tracker:tracker", {})
            require(binding.get("provider") != "local_xlsx", "tracker", "use local-sync or local-update for this installation")
    if name == "tracking-review":
        from .google_tracking import review
        from .snapshots import read_data
        return review(read_data(args.snapshot), args.workbook), 0
    if name == "tracking-prepare":
        from . import setup
        from .google_tracking import prepare
        from .snapshots import read_data
        installed = load_config(no_symlink(Path(args.root).expanduser().resolve() / "config.json"))
        require(Path(installed["instance_root"]) == Path(args.root).expanduser().resolve(), "instance", "use the installed root")
        require(bool(execution_plan(installed)["tracking"]), "tracking", "tracking is not selected")
        require(execution_plan(installed)["tracker"]["provider"] == "google_sheets", "tracker", "Google Sheets is not selected")
        binding = setup.load_instance(installed)["resources"].get("tracker:tracker", {})
        require(binding.get("status") == "verified" and binding.get("resource_id") == args.workbook,
                "tracker", "tracking must use the verified installed workbook")
        return prepare(args.root, args.workbook, read_data(args.snapshot), read_json(args.plan), args.owner), 0
    if name == "role-state": result = sheets.role_state(args.root, args.workbook)
    elif name == "enqueue": result = queue.enqueue(args.root, args.packet)
    elif name == "pending": result = queue.pending(args.root)
    elif name == "prepare": result = sheets.prepare(args.root, args.workbook, args.snapshot, args.owner)
    elif name == "authorize-write": result = sheets.authorize_write(args.root, args.journal, args.snapshot)
    elif name == "commit": result = sheets.verify_and_commit(args.root, args.journal, args.snapshot)
    elif name == "reconcile": result = sheets.reconcile(args.root, args.journal, args.snapshot, settlement=read_json(args.settlement) if args.settlement else None)
    elif name == "cancel-unattempted": result = sheets.cancel_unattempted(args.root, args.journal, args.owner)
    elif name == "release-claim": result = queue.release_claim(args.root, args.workbook, args.owner)
    elif name == "brief-prepare": result = queue.prepare_brief(args.root, args.brief)
    elif name == "brief-cancel": result = queue.cancel_brief(args.root, args.brief)
    elif name == "brief-sending": result = queue.mark_brief_sending(args.root, args.brief, read_json(args.delivery))
    elif name == "brief-delivered": result = queue.confirm_brief_delivery(args.root, args.brief, read_json(args.evidence))
    elif name == "seen-cache-check":
        from . import seen_cache
        result = seen_cache.check_seen(args.root, args.input, policy_version=args.policy_version)
    elif name == "seen-cache-update":
        from . import seen_cache
        result = seen_cache.update_seen(args.root, args.input, policy_version=args.policy_version, default_ttl_days=args.ttl_days)
    elif name == "seen-cache-remove":
        from . import seen_cache
        keys = [k.strip() for k in args.keys.split(",") if k.strip()]
        result = seen_cache.remove_seen(args.root, keys)
    elif name == "applied-cache-check":
        from . import applied_cache
        result = applied_cache.check_applied(args.root, args.input)
    elif name == "applied-cache-update":
        from . import applied_cache
        result = applied_cache.update_applied(
            args.root, args.input,
            gmail_sync_at=args.gmail_sync_at,
            mailbox_wide_sync_at=args.mailbox_wide_sync_at,
            targeted_check_at=args.targeted_check_at,
        )
    elif name == "applied-cache-sync-ledger":
        from . import applied_cache
        result = applied_cache.sync_applied_from_ledger(args.root, args.ledger)
    elif name == "packet-precheck":
        from . import report_helpers
        result = report_helpers.packet_precheck(args.root, args.packet)
    elif name == "metrics-log":
        from . import report_helpers
        result = report_helpers.log_metrics(args.root, args.entry)
    elif name == "cooloff-list":
        from . import cooloff
        result = cooloff.list_cooloffs(args.root, as_of=args.as_of)
    elif name == "cooloff-set":
        from . import cooloff
        if args.input:
            result = cooloff.set_cooloffs(args.root, args.input)
        else:
            aliases = [a.strip() for a in args.aliases.split(",") if a.strip()]
            result = cooloff.set_cooloffs(args.root, [{
                "company": args.company, "rejected_date": args.rejected_date,
                "cooloff_months": args.months, "stage": args.stage, "role": args.role,
                "evidence_ref": args.evidence_ref, "notes": args.notes, "aliases": aliases,
            }])
    elif name == "cooloff-remove":
        from . import cooloff
        result = cooloff.remove_cooloff(args.root, args.company)
    elif name == "cooloff-toggle":
        from . import cooloff
        flag = str(args.enabled).strip().lower() in {"1", "true", "yes", "on"}
        result = cooloff.toggle_cooloff(args.root, flag, default_months=args.default_months)
    elif name == "cooloff-check":
        from . import cooloff
        result = cooloff.check_cooloffs(args.root, args.input, as_of=args.as_of)
    elif name == "cooloff-newly-expired":
        from . import cooloff
        result = cooloff.newly_expired_cooloffs(args.root, as_of=args.as_of)
    elif name == "cooloff-ack-expired":
        from . import cooloff
        comps = [c.strip() for c in args.companies.split(",") if c.strip()] if args.companies else None
        result = cooloff.ack_expired_cooloffs(args.root, companies=comps, as_of=args.as_of)
    elif name == "ats-repair-candidates":
        from . import ats_repair
        result = ats_repair.list_repair_candidates(
            args.root, health_file=args.health_file, max_per_run=args.max_per_run,
            max_attempts=args.max_attempts, cooldown_days=args.cooldown_days, as_of=args.as_of,
        )
    elif name == "ats-repair-apply":
        from . import ats_repair
        result = ats_repair.apply_repair(
            args.root, args.sources, args.company, args.provider, args.api_url,
            board_url=args.board_url, board_token=args.board_token, job_url_prefix=args.job_url_prefix,
            health_file=args.health_file, verify_live=not args.skip_live_verify, notes=args.notes,
        )
    elif name == "ats-repair-record":
        from . import ats_repair
        result = ats_repair.record_repair_outcome(
            args.root, args.company, args.outcome, sources_path=args.sources,
            fallback_csv_path=args.fallback_csv, health_file=args.health_file,
            max_attempts=args.max_attempts, cooldown_days=args.cooldown_days,
            notes=args.notes, as_of=args.as_of,
        )
    elif name == "init-data-dir":
        from . import data_repo
        result = data_repo.init_data_dir(args.dest, git_init=args.git_init, git_root=args.git_root, extra_ignores=args.ignore)
    elif name == "rebind-root":
        from . import data_repo
        pairs = []
        for item in args.path_maps:
            if "=" not in item:
                raise ConfigError("map: expected old_prefix=new_prefix")
            old, new = item.split("=", 1)
            pairs.append((old, new))
        result = data_repo.rebind_root(args.instance, pairs)
    else: raise ConfigError("command: unsupported operation")
    return result, 0


def emit(result, output):
    body = json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    if not output:
        print(body, end="")
        return
    target = Path(output).absolute()
    if any(p.is_symlink() for p in (target, *target.parents)):
        raise ConfigError("output: symlink paths are not supported")
    fd, tmp = tempfile.mkstemp(prefix=".result-", dir=target.parent)
    try:
        with os.fdopen(fd, "w") as stream:
            stream.write(body); stream.flush(); os.fsync(stream.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, target)
    finally:
        if os.path.exists(tmp): os.unlink(tmp)


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        result, code = run(args)
        emit(result, args.output)
        return code
    except (ValueError, OSError) as error:
        print(json.dumps({"error": str(error), "effects": "No connected operation was performed by this CLI."}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
