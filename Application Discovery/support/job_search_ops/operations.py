"""Private, offline operations for split collectors. Never opens a browser, sends or applies."""
from __future__ import annotations

import datetime as dt
import hashlib
import re
from pathlib import Path

from . import applied_cache, queue as q, setup, config as settings
from .report_helpers import AI_BACKEND_BOOST, current_inventory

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
        if entry.get("finished"):
            if changes:
                raise q.ProtocolError("Closed run. Record a recovery attempt with its own ID")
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


def date_of(value):
    try:
        if str(value).replace(".", "", 1).isdigit():
            return dt.date(1899, 12, 30) + dt.timedelta(days=int(float(value)))
        return dt.date.fromisoformat(str(value)[:10])
    except (ValueError, OverflowError):
        return None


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


def prep_plan(config, run_id, today, decisions=()):
    """Persistent review list. Candidates always require fresh verification before any form action."""
    root = Path(config["instance_root"])
    jobs = inventory(config)
    new = set() if run_id == "carry-only" else confirmed_roles(root, run_id, today)
    return reconcile(config, jobs, new, run_id, today, decisions)


def confirmed_roles(root, run_id, today):
    cp = q.read(root / "checkpoints/discovery.json")
    receipt = cp.get("report", {})
    if (cp.get("last_run_id") != run_id or receipt.get("brief_id") != run_id or receipt.get("status") != "delivered"
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]+", run_id)):
        raise q.ProtocolError("Require latest confirmed chat receipt")
    folder = root / "evidence/runs" / run_id / "coordinator/brief"
    brief = folder / "public-snapshot.json"
    proof = q.read(folder / "pre-send-verification.json")
    if not proof.get("chat_and_mime_match") or hashlib.sha256(brief.read_bytes()).hexdigest() != proof["snapshot_sha256"]:
        raise q.ProtocolError("Brief verification required")
    if receipt.get("body_sha256") != hashlib.sha256((folder / "chat-report.md").read_bytes()).hexdigest():
        raise q.ProtocolError("Expected confirmed chat body")
    frozen = q.read(brief)
    if frozen["run_date"] != today.isoformat():
        raise q.ProtocolError("Expected current frozen brief")
    return {j["url"] for g in frozen["groups"] for j in g["roles"]
            if not j.get("referral_available") and not j.get("possible_prior_application")}


def reconcile(config, jobs, new, run_id, today, decisions):
    with q.locked(Path(config["instance_root"])) as base:
        path = base / "preparation.json"
        records = q.read(path) if path.exists() else {}
        for key, job in jobs.items():
            if job["posting_url"] in new and key not in records:
                records[key] = {"first_run": run_id, "queued_at": today.isoformat(), "state": "review", "url": job["posting_url"]}
        for key, reason in dict(decisions).items():
            if key not in records or reason not in {"filled_ready", "manual", "overflow", "hold", "review"}:
                raise q.ProtocolError("Unknown preparation key or disposition")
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
            j = jobs.get(key)
            if not j or j["posting_url"] != item["url"] or j["referral_available"] or j["application_evidence_status"] != "unapplied_verified":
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
    return {"requires_live_checks": True, "review": pending, "held": [k for k,v in records.items() if v["state"] == "hold"]}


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
