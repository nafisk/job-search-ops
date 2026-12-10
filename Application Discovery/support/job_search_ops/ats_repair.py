"""Bounded self-healing ATS endpoint repair & quarantine manager.

Prevents infinite retry loops while letting sub-agents diagnose and repair
broken JSON ATS routes with strict per-run budgets, per-company retry caps,
cooldown windows, live re-verification before applying changes, and automatic
quarantine/demotion to fallback routes when an endpoint is unrepairable.
"""
from __future__ import annotations

import csv
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path

from . import ats_fetcher, queue as q


REPAIR_HISTORY_FILE = "ats-repair-history.jsonl"
DEFAULT_MAX_PER_RUN = 3
DEFAULT_MAX_ATTEMPTS = 2
DEFAULT_COOLDOWN_DAYS = 7
DEFAULT_QUARANTINE_RECHECK_DAYS = 30

PLAYBOOKS = {
    "hard_not_found": (
        "HTTP 404/410: endpoint moved or ATS migrated. Fetch company careers_url, follow redirects, "
        "inspect embedded ATS links (Greenhouse/Ashby/Lever/Workday/Eightfold/Oracle HCM/SmartRecruiters), "
        "verify company identity, and call ats-repair-apply if a live JSON endpoint is found; else ats-repair-record --outcome failed (or moved_to_custom_portal)."
    ),
    "hard_rejected": (
        "HTTP 400/401/403/422: Workday site renamed or WAF/auth added. Check careers_url for updated "
        "Workday site name or alternate public JSON ATS embed. If confirmed WAF/login-gated, call "
        "ats-repair-record --outcome waf_blocked to demote cleanly to fallback."
    ),
    "schema_drift": (
        "Non-JSON or unexpected JSON schema returned. Inspect live response; check whether endpoint now "
        "returns HTML (moved to custom portal) or changed JSON fields. If alternate JSON ATS exists, call "
        "ats-repair-apply; if parser code needs a field update, record outcome=failed with exact sample keys."
    ),
    "suspect_empty_parse": (
        "HTTP 200 parsed 0 jobs on a previously active board. Check live careers page to confirm whether "
        "company genuinely has 0 open roles (call ats-repair-record --outcome verified_empty_ok) OR migrated "
        "to a new ATS/schema (call ats-repair-apply or outcome=failed)."
    ),
    "transient_rate_limit": (
        "Persistent HTTP 429 across >=3 runs. Do NOT quarantine a working Workday board as waf_blocked solely "
        "because of a 429 burst limit; test it gently once after a cooldown to confirm it returns 200 OK, or "
        "switch to an alternate public JSON ATS if available."
    ),
    "transient_network": (
        "Persistent 5xx/timeout/DNS failure across >=3 runs. Check careers_url for domain change or ATS migration; "
        "if found call ats-repair-apply, else record outcome=failed."
    ),
}


def _now_dt(as_of=None):
    if as_of:
        s = str(as_of).strip()
        if len(s) == 10:
            return datetime.fromisoformat(s + "T00:00:00+00:00")
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    return datetime.now(timezone.utc)


def _iso(dt):
    return dt.astimezone(timezone.utc).isoformat()


def _parse_iso(val):
    if not val:
        return None
    try:
        return datetime.fromisoformat(str(val).replace("Z", "+00:00"))
    except ValueError:
        return None


def _append_history(root, record):
    ev_dir = Path(root) / "evidence"
    ev_dir.mkdir(parents=True, exist_ok=True)
    hist = ev_dir / REPAIR_HISTORY_FILE
    with hist.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, sort_keys=True) + "\n")
    try:
        os.chmod(hist, 0o600)
    except OSError:
        pass


def list_repair_candidates(
    root,
    *,
    health_file=ats_fetcher.HEALTH_FILE,
    max_per_run=DEFAULT_MAX_PER_RUN,
    max_attempts=DEFAULT_MAX_ATTEMPTS,
    cooldown_days=DEFAULT_COOLDOWN_DAYS,
    as_of=None,
):
    """Return bounded list of broken ATS routes eligible for a sub-agent repair pass."""
    now = _now_dt(as_of)
    health_path = Path(root) / "state" / health_file
    if not health_path.exists():
        return {
            "schema_version": 1,
            "checked_at": _iso(now),
            "eligible_count": 0,
            "max_per_run": max_per_run,
            "max_attempts": max_attempts,
            "cooldown_days": cooldown_days,
            "candidates": [],
            "skipped_cooldown": [],
            "exhausted_needs_quarantine": [],
        }

    health = q.read(health_path)
    boards = health.get("boards", {})
    eligible = []
    skipped_cooldown = []
    exhausted = []

    for ck, entry in sorted(boards.items()):
        if entry.get("status") != "needs_repair":
            continue
        attempts = int(entry.get("repair_attempts", 0))
        if attempts >= max_attempts:
            exhausted.append({"company": entry.get("company", ck), "company_key": ck, "repair_attempts": attempts})
            continue
        next_ok = _parse_iso(entry.get("next_repair_eligible_at"))
        if next_ok and now < next_ok:
            skipped_cooldown.append({
                "company": entry.get("company", ck),
                "company_key": ck,
                "next_repair_eligible_at": entry.get("next_repair_eligible_at"),
            })
            continue
        fclass = entry.get("failure_class") or "unknown_error"
        eligible.append({
            "company": entry.get("company", ck),
            "company_key": ck,
            "provider": entry.get("provider", ""),
            "api_url": entry.get("api_url", ""),
            "failure_class": fclass,
            "consecutive_failures": int(entry.get("consecutive_failures", 0)),
            "repair_attempts": attempts,
            "remaining_attempts": max_attempts - attempts,
            "last_error": entry.get("last_error", ""),
            "playbook": PLAYBOOKS.get(fclass, PLAYBOOKS["hard_not_found"]),
        })

    # Prioritize hard breaks and schema drift over persistent transients
    prio = {"hard_not_found": 0, "schema_drift": 1, "suspect_empty_parse": 2, "hard_rejected": 3, "transient_network": 4, "transient_rate_limit": 5}
    eligible.sort(key=lambda x: (prio.get(x["failure_class"], 9), -x["consecutive_failures"], x["company"].casefold()))
    capped = eligible[: max(0, int(max_per_run))]

    return {
        "schema_version": 1,
        "checked_at": _iso(now),
        "eligible_count": len(capped),
        "total_waiting_repair": len(eligible),
        "max_per_run": max_per_run,
        "max_attempts": max_attempts,
        "cooldown_days": cooldown_days,
        "candidates": capped,
        "skipped_cooldown": skipped_cooldown,
        "exhausted_needs_quarantine": exhausted,
    }


def apply_repair(
    root,
    sources_path,
    company,
    provider,
    api_url,
    *,
    board_url="",
    board_token="",
    job_url_prefix="",
    health_file=ats_fetcher.HEALTH_FILE,
    verify_live=True,
    notes="",
    as_of=None,
):
    """Independently verify a repaired ATS endpoint live, then atomically update sources & health."""
    now = _now_dt(as_of)
    now_iso = _iso(now)
    prov = str(provider or "").strip().lower()
    if prov not in ats_fetcher.SUPPORTED_PROVIDERS:
        raise ValueError(f"Unsupported provider '{prov}'. Allowed: {sorted(ats_fetcher.SUPPORTED_PROVIDERS)}")
    api_u = str(api_url or "").strip()
    if not api_u.startswith("http://") and not api_u.startswith("https://"):
        raise ValueError("api_url must start with http:// or https://")

    ck = ats_fetcher._slug(company)
    probe_route = {
        "company": company,
        "company_key": ck,
        "provider": prov,
        "board_token": str(board_token or "").strip(),
        "api_url": api_u,
        "board_url": str(board_url or "").strip(),
        "job_url_prefix": str(job_url_prefix or "").strip(),
        "max_pages": 1,
        "rating": None,
    }

    verified_jobs = None
    board_total = None
    if verify_live:
        res = ats_fetcher.fetch_one_route(probe_route, timeout=12, max_pages=1)
        if not res["ok"]:
            raise ValueError(f"Live verification failed for {company} ({prov}): {res.get('error')}")
        if res["total_jobs"] <= 0:
            raise ValueError(f"Live verification returned 0 jobs for {company} ({prov}); refusing to apply unverified empty route.")
        verified_jobs = res["total_jobs"]
        board_total = res.get("board_total", verified_jobs)

    src = Path(sources_path)
    old_route = None
    with q.locked(root) as base:
        if src.suffix.lower() == ".json":
            data = json.loads(src.read_text(encoding="utf-8"))
            items = data.get("companies", data) if isinstance(data, dict) else data
            updated = False
            for item in items:
                if ats_fetcher._slug(item.get("company") or item.get("name")) == ck:
                    old_route = {
                        "provider": item.get("provider"),
                        "board_token": item.get("board_token"),
                        "api_url": item.get("api_url"),
                        "board_url": item.get("board_url"),
                    }
                    item["provider"] = prov
                    item["api_url"] = api_u
                    if board_url:
                        item["board_url"] = board_url
                    if board_token:
                        item["board_token"] = board_token
                    if job_url_prefix:
                        item["job_url_prefix"] = job_url_prefix
                    if board_total is not None:
                        item["verified_board_total"] = board_total
                    item["discovery_source"] = "auto_repaired"
                    item["checked_at"] = now_iso
                    updated = True
                    break
            if not updated:
                raise ValueError(f"Company '{company}' not found in {src}")
            if isinstance(data, dict):
                counts = {}
                for it in items:
                    p = it.get("provider", "unknown")
                    counts[p] = counts.get(p, 0) + 1
                if "by_provider" in data:
                    data["by_provider"] = dict(sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])))
                data["total_verified_json_boards"] = len(items)
                data["updated_at"] = now_iso
            q.atomic(src, data)
        else:
            raise ValueError("apply_repair currently supports JSON board datasets (e.g., top-500-ats-boards.json)")

        health_path = base / health_file
        health = q.read(health_path) if health_path.exists() else {"schema_version": 1, "boards": {}}
        boards = health.setdefault("boards", {})
        h = boards.setdefault(ck, {"company": company})
        h.update({
            "company": company,
            "provider": prov,
            "api_url": api_u,
            "status": "healthy",
            "consecutive_failures": 0,
            "consecutive_empty_parses": 0,
            "failure_class": None,
            "last_error": None,
            "repair_attempts": 0,
            "next_repair_eligible_at": None,
            "last_repaired_at": now_iso,
            "last_checked_at": now_iso,
            "verified_empty_ok": False,
        })
        if board_total is not None:
            h["board_total"] = board_total
            h["last_job_count"] = verified_jobs
        health["updated_at"] = now_iso
        q.atomic(health_path, health)

    audit = {
        "timestamp": now_iso,
        "action": "repaired",
        "company": company,
        "company_key": ck,
        "old_route": old_route,
        "new_route": {"provider": prov, "board_token": board_token, "api_url": api_u, "board_url": board_url},
        "verified_page_jobs": verified_jobs,
        "board_total": board_total,
        "notes": notes,
    }
    _append_history(root, audit)
    return audit


def _demote_to_fallback(sources_path, fallback_csv_path, ck, reason, now_iso):
    """Remove quarantined company from JSON boards and append/update it in fallback CSV."""
    src = Path(sources_path)
    if not src.exists() or src.suffix.lower() != ".json":
        return False
    data = json.loads(src.read_text(encoding="utf-8"))
    items = data.get("companies", data) if isinstance(data, dict) else data
    removed = None
    kept = []
    for item in items:
        if ats_fetcher._slug(item.get("company") or item.get("name")) == ck and removed is None:
            removed = item
        else:
            kept.append(item)
    if removed is None:
        return False
    if isinstance(data, dict):
        data["companies"] = kept
        data["total_verified_json_boards"] = len(kept)
        counts = {}
        for it in kept:
            p = it.get("provider", "unknown")
            counts[p] = counts.get(p, 0) + 1
        if "by_provider" in data:
            data["by_provider"] = dict(sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])))
        data["updated_at"] = now_iso
        q.atomic(src, data)
    else:
        q.atomic(src, kept)

    if fallback_csv_path:
        fb = Path(fallback_csv_path)
        fieldnames = ["priority_rank", "employer_id", "company", "tech_fit", "industry", "route_type", "preferred_filtered_url", "careers_url", "notes"]
        rows = []
        if fb.exists():
            with fb.open(encoding="utf-8-sig", newline="") as handle:
                rows = list(csv.DictReader(handle))
        existing = {ats_fetcher._slug(r.get("company", "")) for r in rows}
        if ck not in existing:
            rows.append({
                "priority_rank": removed.get("priority_rank", ""),
                "employer_id": removed.get("employer_id", ""),
                "company": removed.get("company", ""),
                "tech_fit": removed.get("tech_fit", ""),
                "industry": removed.get("industry", ""),
                "route_type": "quarantined_to_fallback",
                "preferred_filtered_url": "",
                "careers_url": removed.get("board_url", ""),
                "notes": f"Quarantined on {now_iso[:10]}: {reason}",
            })
            rows.sort(key=lambda r: int(r["priority_rank"]) if str(r.get("priority_rank", "")).isdigit() else 999999)
            tmp = fb.with_suffix(".csv.tmp")
            with tmp.open("w", encoding="utf-8", newline="") as handle:
                w = csv.DictWriter(handle, fieldnames=fieldnames)
                w.writeheader()
                w.writerows(rows)
            os.replace(tmp, fb)
            try:
                os.chmod(fb, 0o600)
            except OSError:
                pass
    return True


def record_repair_outcome(
    root,
    company,
    outcome,
    *,
    sources_path=None,
    fallback_csv_path=None,
    health_file=ats_fetcher.HEALTH_FILE,
    max_attempts=DEFAULT_MAX_ATTEMPTS,
    cooldown_days=DEFAULT_COOLDOWN_DAYS,
    notes="",
    as_of=None,
):
    """Record a non-repair outcome (failed, verified_empty_ok, waf_blocked, moved_to_custom_portal, quarantine)."""
    now = _now_dt(as_of)
    now_iso = _iso(now)
    out = str(outcome or "").strip().lower()
    allowed = {"failed", "verified_empty_ok", "waf_blocked", "moved_to_custom_portal", "quarantine"}
    if out not in allowed:
        raise ValueError(f"Unsupported outcome '{out}'. Allowed: {sorted(allowed)}")

    ck = ats_fetcher._slug(company)
    demoted = False
    with q.locked(root) as base:
        health_path = base / health_file
        health = q.read(health_path) if health_path.exists() else {"schema_version": 1, "boards": {}}
        boards = health.setdefault("boards", {})
        h = boards.setdefault(ck, {"company": company, "status": "needs_repair", "repair_attempts": 0})
        h["last_repair_attempt_at"] = now_iso
        h["last_repair_notes"] = notes

        if out == "verified_empty_ok":
            h["status"] = "healthy"
            h["verified_empty_ok"] = True
            h["consecutive_failures"] = 0
            h["consecutive_empty_parses"] = 0
            h["failure_class"] = None
            h["last_error"] = None
            h["repair_attempts"] = 0
            h["next_repair_eligible_at"] = None
        elif out == "failed":
            attempts = int(h.get("repair_attempts", 0)) + 1
            h["repair_attempts"] = attempts
            if attempts >= max_attempts:
                h["status"] = "quarantined"
                h["quarantined_at"] = now_iso
                h["quarantine_reason"] = f"Exhausted max repair attempts ({attempts}/{max_attempts}): {notes}".strip(": ")
                h["recheck_after"] = _iso(now + timedelta(days=DEFAULT_QUARANTINE_RECHECK_DAYS))
                if sources_path:
                    demoted = _demote_to_fallback(sources_path, fallback_csv_path, ck, h["quarantine_reason"], now_iso)
            else:
                h["status"] = "needs_repair"
                h["next_repair_eligible_at"] = _iso(now + timedelta(days=cooldown_days))
        else:
            # waf_blocked, moved_to_custom_portal, quarantine -> immediate terminal quarantine
            h["repair_attempts"] = int(h.get("repair_attempts", 0)) + 1
            h["status"] = "quarantined"
            h["quarantined_at"] = now_iso
            h["quarantine_reason"] = f"{out}: {notes}".strip(": ")
            h["recheck_after"] = _iso(now + timedelta(days=DEFAULT_QUARANTINE_RECHECK_DAYS))
            if sources_path:
                demoted = _demote_to_fallback(sources_path, fallback_csv_path, ck, h["quarantine_reason"], now_iso)

        health["updated_at"] = now_iso
        q.atomic(health_path, health)
        final_status = h["status"]
        final_attempts = int(h.get("repair_attempts", 0))
        next_eligible = h.get("next_repair_eligible_at")

    audit = {
        "timestamp": now_iso,
        "action": out,
        "company": company,
        "company_key": ck,
        "final_status": final_status,
        "repair_attempts": final_attempts,
        "next_repair_eligible_at": next_eligible,
        "demoted_to_fallback": demoted,
        "notes": notes,
    }
    _append_history(root, audit)
    return audit
