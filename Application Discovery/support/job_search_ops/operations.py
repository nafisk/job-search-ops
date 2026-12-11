"""Private, offline operations for split collectors. Never opens a browser, sends or applies."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
from pathlib import Path
from zoneinfo import ZoneInfo

from . import applied_cache, queue as q, setup, config as settings
from .report_helpers import AI_BACKEND_BOOST, BODY_FILES, ROLE_FLAGS, current_inventory, date_of

STAGES = {
    "linkedin": "config regular premium prior packet chat",
    "careers_dataset": "config fast paced portals prior packet chat",
    "coordinator": "config linkedin careers blind alerts receipts tracker chat email prep maintenance",
}
SYMBOL = dict(ok="✅", partial="🟡", blocked="⛔", failed="❌", skipped="➖", unknown="❓", running="⏳")


def check_install(config):
    """Compare generated artifacts without rewriting approvals or clearing pilot gates."""
    setup.load_instance(config)
    root = Path(config["instance_root"])
    expected = {"runtime-profile.json": setup.runtime_profile(config),
                "execution-plan.json": settings.execution_plan(config)}
    policies = root / "state/approved-policies.json"
    if policies.exists():
        workbook = expected["runtime-profile.json"]["trackers"]["jobs"]["workbook_id"]
        expected["state/approved-policies.json"] = setup._approved_policies(config, workbook)
    else:
        raise q.ProtocolError("Missing approved policy")
    drift = []
    for name, wanted in expected.items():
        path = root / name
        actual = q.read(path) if path.is_file() else {}
        drift.extend(f"{name}/{k}" for k, v in wanted.items() if actual.get(k) != v)
    return {"ready": not drift, "drift": drift}


def summarize(stages, finished):
    values = set(stages.values())
    if not finished:
        return "running"
    if "failed" in values:
        return "failed"
    if "blocked" in values:
        return "partial" if "ok" in values else "blocked"
    optional = {"prep", "maintenance"}
    if values & {"unknown", "partial", "running"} or any(
        result == "skipped" and step not in optional for step, result in stages.items()
    ):
        return "partial"
    return "ok" if "ok" in values else "skipped"


def ordered_stages(source, stages):
    order = STAGES.get(source, "").split()
    return {k: stages[k] for k in dict.fromkeys([*order, *stages]) if k in stages}


def record(root, source, run_id, slot, changes, finish=False):
    if source not in STAGES or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,159}", run_id):
        raise q.ProtocolError("Unexpected source or run ID")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}-\d{4}", slot):
        raise q.ProtocolError("Expected YYYY-MM-DD-HHMM slot")
    dt.datetime.strptime(slot, "%Y-%m-%d-%H%M")
    with q.locked(Path(root)) as base:
        path = base / "run-health" / (run_id + ".json")
        if path.parent.is_symlink() or path.is_symlink():
            raise q.ProtocolError("Unexpected health path")
        entry = q.read(path) if path.exists() else {
            "run_id": run_id, "source": source, "slot": slot, "started": q.now(),
            "stages": dict.fromkeys(STAGES[source].split(), "unknown")}
        if (source, slot) != (entry["source"], entry["slot"]):
            raise q.ProtocolError("Run ID already bound to another slot")
        entry["stages"] = ordered_stages(source, entry["stages"])
        if entry.get("finished"):
            if changes:
                raise q.ProtocolError("Closed run. Record a recovery attempt with its own ID")
            entry["strip"] = "  ".join(f"{SYMBOL[v]} {k}" for k, v in entry["stages"].items())
            return entry
        for item in changes:
            key, _, value = item.partition("=")
            if key not in entry["stages"] or value not in SYMBOL:
                raise q.ProtocolError("Unknown stage or result")
            entry["stages"][key] = value
        if finish:
            entry["finished"] = q.now()
        entry["status"] = summarize(entry["stages"], finish)
        entry["strip"] = "  ".join(f"{SYMBOL[v]} {k}" for k, v in entry["stages"].items())
        q.atomic(path, entry)
        return entry


def score(item, today, families):
    title = item["title"].casefold()
    family = any(f.casefold() in title for f in families)
    recent = date_of(item.get("first_seen")) == today or item.get("is_fresh_24h")
    return 4 * bool(item.get("referral_available")) + 2 * bool(recent) + int(family or bool(AI_BACKEND_BOOST.search(title)))


def inventory(config):
    setup.run_check(config, "main")
    root = Path(config["instance_root"])
    snap = q.read(root / "state/candidate-snapshot.json")
    if snap["workbook_id"] != setup.runtime_profile(config)["trackers"]["jobs"]["workbook_id"]:
        raise q.ProtocolError("Unexpected candidate workbook")
    if snap["workbook_sha256"] != hashlib.sha256(Path(config["tracker"]["path"]).read_bytes()).hexdigest():
        raise q.ProtocolError("Refresh candidate export after tracker changes")
    return {j["canonical_job_key"]: j for j in current_inventory(config, snap["candidates"])
            if j["canonical_job_key"] and j["posting_url"]}


def prep_plan(config, run_id, today, decisions=(), *, same_morning=False):
    """Persistent review list. Candidates always require fresh verification before any form action."""
    root = Path(config["instance_root"])
    jobs = inventory(config)
    if run_id == "carry-only":
        if same_morning:
            raise q.ProtocolError("Carry-only requires previously confirmed overflow")
        new = {}
    else:
        new = confirmed_roles(root, run_id, today, morning_config=config if same_morning else None)
    result = reconcile(config, jobs, new, run_id, today, decisions, same_morning=same_morning)
    result["basis"] = "carry-only" if run_id == "carry-only" else "frozen" if same_morning else "confirmed"
    return result


def _verify_morning(config, run_id, today, folder, proof):
    root = Path(config["instance_root"])
    current = q.timestamp(q.now()).astimezone(ZoneInfo(config["_profile"]["timezone"]))
    health = q.read(root / "state/run-health" / (run_id + ".json"))
    verified = q.timestamp(proof.get("verified_at")).astimezone(current.tzinfo)
    if (current.date() != today or current.hour >= 12 or verified.date() != today
            or health.get("run_id") != run_id or health.get("source") != "coordinator"
            or health.get("slot") != f"{today}-0600" or health.get("finished")
            or health.get("status") != "running" or not q.timestamp(health.get("started")) <= verified <= current):
        raise q.ProtocolError("Require today's active morning coordinator and fresh pre-send verification")
    actual = hashlib.sha256(Path(config["tracker"]["path"]).read_bytes()).hexdigest()
    if actual != proof.get("workbook_sha256"):
        raise q.ProtocolError("Verified workbook changed or missing post-save digest")
    for name in BODY_FILES.values():
        if proof.get("file_sha256", {}).get(name) != hashlib.sha256((folder / name).read_bytes()).hexdigest():
            raise q.ProtocolError("Frozen delivery body changed")


def confirmed_roles(root, run_id, today, *, morning_config=None):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,159}", run_id):
        raise q.ProtocolError("Invalid brief run ID")
    checkpoint = root / "checkpoints/discovery.json"
    cp = q.read(checkpoint) if checkpoint.is_file() else {}
    receipt = cp.get("report") or {}
    if morning_config is None:
        if cp.get("last_run_id") != run_id or receipt.get("brief_id") != run_id or receipt.get("status") != "delivered":
            raise q.ProtocolError("Require latest confirmed chat receipt")
    elif receipt.get("brief_id") == run_id and receipt.get("status") == "delivered":
        raise q.ProtocolError("Use confirmed mode for delivered reports")
    folder = root / "evidence/runs" / run_id / "coordinator/brief"
    try:
        data = (folder / "public-snapshot.json").read_bytes()
        proof = q.read(folder / "pre-send-verification.json")
        body = hashlib.sha256((folder / "chat-report.md").read_bytes()).hexdigest()
        if morning_config is not None:
            _verify_morning(morning_config, run_id, today, folder, proof)
    except OSError as exc:
        raise q.ProtocolError("Missing brief verification artifacts") from exc
    if proof.get("chat_and_mime_match") is not True or hashlib.sha256(data).hexdigest() != proof.get("snapshot_sha256"):
        raise q.ProtocolError("Brief verification required")
    check_receipt = morning_config is None or (receipt.get("brief_id") == run_id and "body_sha256" in receipt)
    if check_receipt and receipt.get("body_sha256") != body:
        raise q.ProtocolError("Expected confirmed chat body")
    if proof.get("body_sha256", body) != body:
        raise q.ProtocolError("Expected verified chat body")
    frozen = json.loads(data)
    if frozen["run_date"] != today.isoformat():
        raise q.ProtocolError("Expected current frozen brief")
    keys = proof.get("canonical_job_keys", {})
    return {j["url"]: keys.get(j["url"], j.get("canonical_job_key"))
            for g in frozen["groups"] for j in g["roles"] if not any(j.get(k) for k in ROLE_FLAGS)}


def _posting_destinations(job):
    # An application URL alone is not evidence that two postings are the same.
    return applied_cache._extract_urls({k: job.get(k) for k in ("posting_url", "alias_urls", "aliases")})


def _match_roles(jobs, new):
    destinations = {}
    for key, job in jobs.items():
        for url in _posting_destinations(job):
            destinations.setdefault(url, set()).add(key)
    matched, unmatched = set(), []
    for url in new:
        candidates = destinations.get(applied_cache._destination(url), set())
        key = new.get(url) if isinstance(new, dict) else None
        if len(candidates) == 1 and (not key or key in candidates):
            matched.update(candidates)
        else:
            unmatched.append(url)
    return matched, sorted(unmatched)


def reconcile(config, jobs, new, run_id, today, decisions, *, same_morning=False):
    matched, unmatched = _match_roles(jobs, new)
    with q.locked(Path(config["instance_root"])) as base:
        path = base / "preparation.json"
        records = q.read(path) if path.exists() else {}
        for key in sorted(matched):
            if key not in records:
                records[key] = {"first_run": run_id, "queued_at": today.isoformat(), "state": "review",
                                "url": jobs[key]["posting_url"]}
                if same_morning:
                    records[key]["pending_chat"] = run_id
            elif not same_morning:
                records[key].pop("pending_chat", None)
        for key, reason in dict(decisions).items():
            if key not in records or reason not in {"filled_ready", "manual", "overflow", "hold", "review"}:
                raise q.ProtocolError("Unknown preparation key or disposition")
            if run_id == "carry-only" and (records[key]["state"] != "overflow" or records[key].get("pending_chat")):
                raise q.ProtocolError("Carry-only decisions require confirmed overflow")
            if records[key]["state"] == "filled_ready" and reason != "filled_ready":
                raise q.ProtocolError("Cannot automatically reopen filled application")
            records[key].update(state=reason, updated=q.now())
        # Recheck after export. Another run may have prepared or submitted the same
        # destination through a different board or LinkedIn URL in the meantime.
        index = applied_cache.preparation_index(base)
        reserved = index.holds | set(index.confirmed)
        for key, item in records.items():
            if item["state"] == "filled_ready":
                reserved.update(item.get("identities", ()))
                reserved.update(applied_cache.identity_keys(dict(job_key=key, url=item["url"])))
        pending = []
        for key, item in records.items():
            if run_id == "carry-only" and item["state"] != "overflow":
                continue
            if item.get("pending_chat") and not (same_morning and item["pending_chat"] == run_id and key in matched):
                continue
            j = jobs.get(key)
            if (not j or applied_cache._destination(item["url"]) not in _posting_destinations(j)
                    or j.get("referral_available") is not False or j.get("possible_prior_application") or j.get("prior_preparation")
                    or j.get("application_evidence_status") not in {"unapplied_verified", "unapplied_local_only"}):
                if item["state"] in {"review", "overflow"}:
                    item.update(state="hold", updated=q.now())
                continue
            if item["state"] in {"review", "overflow"}:
                keys = index.expand(applied_cache.identity_keys(j))
                if keys & reserved:
                    item.update(state="hold", updated=q.now())
                    continue
                item["identities"] = sorted(keys)
                reserved.update(keys)
                pending.append(dict(j, priority=score(j, today, config["_profile"]["role_policy"]["families"]),
                                    overflow=item["state"] == "overflow"))
        q.atomic(path, records)
    # Stable ties keep the oldest original attempt first even when several batches overflow.
    pending.sort(key=lambda j: (not j["overflow"], records[j["canonical_job_key"]].get("queued_at", ""),
                                -j["priority"], j["canonical_job_key"]))
    return {"requires_live_checks": True, "review": pending, "unmatched_brief_urls": unmatched,
            "held": [k for k,v in records.items() if v["state"] == "hold"]}


def freshness(config, today, observations=(), limit=20):
    root = Path(config["instance_root"])
    jobs = inventory(config)
    if not isinstance(observations, (list, tuple)) or any(not isinstance(obs, dict) for obs in observations):
        raise q.ProtocolError("Expected a list of freshness evidence")
    with q.locked(root) as base:
        path = base / "freshness.json"
        checks = q.read(path) if path.exists() else {}
        for obs in observations:
            url = q.url(obs.get("url"))
            status = obs.get("status")
            if status not in {"live", "closed", "unknown", "mismatch", "review"} or url not in {j["posting_url"] for j in jobs.values()} | set(checks):
                raise q.ProtocolError("Unknown role or freshness status")
            q.url(obs.get("evidence_url"))
            q.text(obs.get("evidence"), "evidence", 500)
            if status == "closed" and obs.get("confirmed_employer_closure") is not True:
                raise q.ProtocolError("Closure requires verified employer evidence")
            prior = checks.get(url, {}).get("status")
            if prior in {"closed", "mismatch", "review"} and status not in {"live", "closed"}:
                continue
            checks[url] = {"checked": today.isoformat(), "status": status,
                           "evidence_url": obs["evidence_url"], "evidence": obs["evidence"]}
        if observations:
            q.atomic(path, checks)
        due = []
        for j in jobs.values():
            url = j["posting_url"]
            last = checks.get(url, {})
            age = today - (date_of(j["first_seen"]) or dt.date.min)
            since = today - (date_of(last.get("checked")) or dt.date.min)
            if age.days >= 14 and since.days >= 7 and last.get("status") not in {"closed", "mismatch", "review"}:
                due.append((last.get("checked", ""), url))
        return {"due": len(due), "review": [v for _, v in sorted(due)[:max(0, min(100, limit))]]}
