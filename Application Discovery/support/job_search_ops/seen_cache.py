"""Shared persistent seen-postings & decision cache across all discovery sources.

Prevents collectors (LinkedIn 5p/5a, Blind, Gmail, Top-500 Careers) from
re-opening detail pages, sleeping >=1s per repeat card, re-running LLM
screening, or re-running applied checks on posting IDs already judged under the
active policy version.

Preserves identity-bearing query parameters (e.g., gh_jid, job_id, id, req)
while stripping tracking parameters (utm_*, refId, trackingId, trk, etc.).
"""
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from . import queue as q
from .config import load_config
from .prefilter import read_candidates


CACHE_FILENAME = "seen-postings-cache.json"
PERMANENT_DECISIONS = frozenset({"qualified_saved", "already_applied", "user_skipped"})
APPLIED_STATUSES = frozenset({"applied", "interviewing", "offer", "rejected", "withdrawn"})
SKIPPED_STATUSES = frozenset({"skip", "skipped", "closed"})
DEFAULT_TTL_DAYS = 14
IDENTITY_QUERY_KEYS = frozenset({
    "gh_jid", "jid", "jobid", "job_id", "id", "req", "reqid", "req_id",
    "requisitionid", "requisition_id", "position", "position_id", "p", "jk",
    "posting_id", "role_id", "vacancy_id", "job", "viewmatch",
})


def normalize_url(value):
    if not isinstance(value, str) or not value.strip():
        return ""
    raw = value.strip()
    m = re.search(r"linkedin\.com/jobs/view/(\d+)", raw, re.IGNORECASE)
    if m:
        return f"https://www.linkedin.com/jobs/view/{m.group(1)}/"
    try:
        parts = urlsplit(raw)
        if parts.scheme not in {"http", "https"} or not parts.hostname:
            return raw.rstrip("/")
        # Keep identity-bearing query parameters sorted; strip tracking/UTM params.
        kept_params = sorted(
            (k.lower(), v.strip())
            for k, v in parse_qsl(parts.query, keep_blank_values=False)
            if k.lower() in IDENTITY_QUERY_KEYS and v.strip()
        )
        query = urlencode(kept_params) if kept_params else ""
        return urlunsplit((parts.scheme.lower(), parts.hostname.lower(), parts.path.rstrip("/"), query, ""))
    except ValueError:
        return raw.rstrip("/")


def candidate_keys(item):
    keys = []
    jk = str(item.get("job_key") or "").strip()
    if jk:
        keys.append(jk)
    pid = str(item.get("source_job_id") or item.get("posting_id") or "").strip()
    url_norm = normalize_url(item.get("url") or "")
    if pid and (url_norm.startswith("https://www.linkedin.com/jobs/view/") or str(item.get("source") or "").lower() == "linkedin"):
        li_key = f"linkedin:{pid}"
        if li_key not in keys:
            keys.append(li_key)
    elif url_norm.startswith("https://www.linkedin.com/jobs/view/"):
        m = re.search(r"/view/(\d+)/$", url_norm)
        if m:
            li_key = f"linkedin:{m.group(1)}"
            if li_key not in keys:
                keys.append(li_key)
    if url_norm:
        u_key = f"url:{url_norm}"
        if u_key not in keys:
            keys.append(u_key)
    return keys


def _load_cache(base):
    path = base / CACHE_FILENAME
    if not path.exists():
        return {"schema_version": 1, "updated_at": q.now(), "entries": {}, "url_index": {}}
    data = q.read(path)
    data.setdefault("entries", {})
    data.setdefault("url_index", {})
    return data


def _is_fresh_hit(entry, policy_version, now_dt):
    decision = entry.get("decision")
    if decision in PERMANENT_DECISIONS:
        return True
    if policy_version and entry.get("policy_version") != policy_version:
        return False
    checked_at = entry.get("checked_at")
    if not checked_at:
        return False
    try:
        age_days = (now_dt - q.timestamp(checked_at)).total_seconds() / 86400.0
    except q.ProtocolError:
        return False
    ttl = entry.get("ttl_days", DEFAULT_TTL_DAYS)
    return 0 <= age_days <= ttl


def check_seen(root, candidates_input, *, policy_version=None):
    candidates = read_candidates(candidates_input)
    now_dt = dt.datetime.now(dt.timezone.utc)
    with q.locked(root) as base:
        if policy_version is None and (base / "approved-policies.json").exists():
            ap = q.read(base / "approved-policies.json")
            sources = ap.get("sources", {})
            first = next(iter(sources.values()), {})
            policy_version = first.get("version")
        cache = _load_cache(base)
        entries = cache["entries"]
        url_index = cache["url_index"]

        skipped = []
        needs_processing = []
        dirty = False
        now_iso = now_dt.isoformat()
        for item in candidates:
            hit_key = None
            hit_entry = None
            for k in candidate_keys(item):
                if k in entries:
                    hit_key = k
                    hit_entry = entries[k]
                    break
                if k.startswith("url:") and k[4:] in url_index:
                    mapped = url_index[k[4:]]
                    if mapped in entries:
                        hit_key = mapped
                        hit_entry = entries[mapped]
                        break
            if hit_entry and _is_fresh_hit(hit_entry, policy_version, now_dt):
                hit_entry["last_seen_at"] = now_iso
                hit_entry["seen_count"] = int(hit_entry.get("seen_count", 1)) + 1
                dirty = True
                skipped.append({
                    "cache_key": hit_key,
                    "decision": hit_entry.get("decision"),
                    "policy_version": hit_entry.get("policy_version"),
                    "company": item.get("company") or hit_entry.get("company", ""),
                    "title": item.get("title") or hit_entry.get("title", ""),
                    "url": item.get("url") or hit_entry.get("url", ""),
                    "source_job_id": item.get("source_job_id") or item.get("posting_id") or "",
                    "reason": hit_entry.get("reason", ""),
                })
            else:
                needs_processing.append(item)
        if dirty:
            cache["updated_at"] = now_iso
            q.atomic(base / CACHE_FILENAME, cache)

    return {
        "schema_version": 1,
        "policy_version": policy_version,
        "total": len(candidates),
        "cache_hits": len(skipped),
        "needs_check": len(needs_processing),
        "hit_rate": round(len(skipped) / len(candidates), 4) if candidates else 0.0,
        "skipped": skipped,
        "needs_processing": needs_processing,
    }


def update_seen(root, updates_input, *, policy_version=None, default_ttl_days=DEFAULT_TTL_DAYS):
    updates = read_candidates(updates_input, extra_wrappers=("entries",))
    now_iso = q.now()
    with q.locked(root) as base:
        if policy_version is None and (base / "approved-policies.json").exists():
            ap = q.read(base / "approved-policies.json")
            first = next(iter(ap.get("sources", {}).values()), {})
            policy_version = first.get("version")
        cache = _load_cache(base)
        entries = cache["entries"]
        url_index = cache["url_index"]
        updated = 0
        for index, item in enumerate(updates, 1):
            decision = q.text(item.get("decision"), f"seen update {index} decision").strip()
            if decision == "company_cooloff":
                continue
            keys = candidate_keys(item)
            if not keys:
                raise q.ProtocolError(f"Missing job identity in seen update {index}")
            primary = keys[0]
            prior = entries.get(primary, {})
            # Never downgrade a permanent qualified_saved or already_applied entry to a soft exclusion
            if prior.get("decision") in PERMANENT_DECISIONS and decision not in PERMANENT_DECISIONS:
                decision = prior["decision"]
            norm_url = normalize_url(item.get("url") or prior.get("url") or "")
            entry = {
                "decision": decision,
                "policy_version": item.get("policy_version") or policy_version or prior.get("policy_version"),
                "source": item.get("source") or prior.get("source", ""),
                "company": item.get("company") or prior.get("company", ""),
                "title": item.get("title") or prior.get("title", ""),
                "url": norm_url,
                "checked_at": item.get("checked_at") or now_iso,
                "last_seen_at": now_iso,
                "seen_count": int(prior.get("seen_count", 0)) + 1,
                "ttl_days": int(item.get("ttl_days", default_ttl_days)),
                "reason": str(item.get("reason") or prior.get("reason", ""))[:400],
            }
            if item.get("match_basis") or prior.get("match_basis"):
                entry["match_basis"] = str(item.get("match_basis") or prior.get("match_basis"))
            entries[primary] = entry
            if norm_url:
                url_index[norm_url] = primary
            for extra in keys[1:]:
                if not extra.startswith("url:"):
                    entries[extra] = entry
            updated += 1
        cache["updated_at"] = now_iso
        q.atomic(base / CACHE_FILENAME, cache)
        total_entries = len(entries)
    return {"schema_version": 1, "input_count": len(updates), "updated": updated,
            "skipped_cooloff": len(updates) - updated, "total_entries": total_entries}


def remove_seen(root, keys):
    """Explicitly clear specific cache keys (e.g., to undo an erroneous permanent exclusion)."""
    target = {str(k).strip() for k in keys if str(k).strip()}
    if not target:
        return {"schema_version": 1, "removed": []}
    removed = []
    with q.locked(root) as base:
        cache = _load_cache(base)
        entries = cache["entries"]
        url_index = cache["url_index"]
        for k in list(target):
            if k in entries:
                old = entries.pop(k)
                removed.append(k)
                u = old.get("url")
                if u and url_index.get(u) == k:
                    url_index.pop(u, None)
            elif k in url_index:
                mapped = url_index.pop(k)
                if mapped in entries:
                    entries.pop(mapped, None)
                    removed.append(mapped)
        if removed:
            cache["updated_at"] = q.now()
            q.atomic(base / CACHE_FILENAME, cache)
    return {"schema_version": 1, "removed": sorted(set(removed))}


def seed_from_workbook(config_path_or_obj):
    from . import local_excel, setup
    config = load_config(config_path_or_obj) if isinstance(config_path_or_obj, (str, Path)) else config_path_or_obj
    wb_id = setup.runtime_profile(config)["trackers"]["jobs"]["workbook_id"]
    snap = local_excel.inspect_workbook(config["tracker"]["path"], wb_id)
    policy_version = config["_profile"]["role_policy"]["version"]
    records = []
    for _, row in snap.rows("Jobs"):
        status = str(row.get("Application Status") or "").strip().casefold()
        if status in APPLIED_STATUSES:
            decision = "already_applied"
        elif status in SKIPPED_STATUSES:
            decision = "user_skipped"
        else:
            decision = "qualified_saved"
        raw_link = str(row.get("Job Link") or "")
        m = re.search(r'"(https?://[^"]+)"', raw_link)
        url_val = m.group(1) if m else (raw_link if raw_link.startswith("http") else "")
        records.append({
            "job_key": str(row.get("Job Key") or "").strip(),
            "company": str(row.get("Company") or "").strip(),
            "title": str(row.get("Title") or "").strip(),
            "url": url_val,
            "source": str(row.get("Source") or "").strip().lower(),
            "decision": decision,
            "policy_version": policy_version,
            "match_basis": "workbook_status" if decision in {"already_applied", "user_skipped"} else "workbook_saved",
            "reason": f"Seeded from Job Tracker.xlsx (Application Status: {row.get('Application Status') or 'New'})",
        })
    result = update_seen(config["instance_root"], records, policy_version=policy_version)
    result["workbook_rows_seeded"] = len(records)
    return result
