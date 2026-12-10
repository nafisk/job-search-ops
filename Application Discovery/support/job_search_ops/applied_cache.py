"""Shared incremental applied-history cache across all discovery collectors.

Replaces N+1 per-job Gmail searches with a local index synced from:
- Job Tracker.xlsx (Application Status in Applied/Interviewing/Offer/Rejected/Withdrawn)
- Mailbox-wide paginated Gmail receipt scans (advances last_gmail_sync_at)
- Targeted Gmail candidate checks (adds evidence WITHOUT advancing mailbox-wide watermark)
- Typed confirmed-submitted outcomes from application ledgers (`application-batch-state.json` or `applications.jsonl`;
  never ingests drafts, referral holds, or unresolved outcomes as Applied).
"""
from __future__ import annotations

import json
from pathlib import Path
import re

from . import queue as q
from .config import load_config
from .prefilter import read_candidates
from .seen_cache import APPLIED_STATUSES, SKIPPED_STATUSES, normalize_url


APPLIED_FILENAME = "applied-history.json"
CORP_SUFFIX = re.compile(r"\b(?:inc|llc|ltd|corp|corporation|co|technologies|technology|labs|ai|hq|io|com)\b\.?", re.IGNORECASE)
NON_ALNUM = re.compile(r"[^a-z0-9]+")
ROLE_STOPWORDS = frozenset({"the", "a", "an", "and", "or", "of", "for", "in", "at", "to", "us", "usa", "nyc", "remote", "hybrid", "onsite"})
GENERIC_ROLE_TOKENS = frozenset({
    "software", "engineer", "engineering", "developer", "swe", "sde",
    "backend", "back", "end", "frontend", "front", "fullstack", "full", "stack",
    "ai", "ml", "applied", "data", "platform", "systems", "infrastructure",
    "i", "ii", "iii", "1", "2", "3", "l2", "l3", "l4", "junior", "mid", "level",
    "associate", "entry", "early", "career", "new", "grad", "forward", "deployed",
})
CONFIRMED_LEDGER_STATES = frozenset({
    "submitted", "submitted_confirmed", "submitted_by_user", "applied", "applied_confirmed",
    "confirmed_submitted", "interviewing", "rejected", "offer", "withdrawn",
})
EXCLUDED_LEDGER_STATES = frozenset({"skip", "skipped", "skipped_ineligible", "closed"})
ALL_TERMINAL_STATES = CONFIRMED_LEDGER_STATES | EXCLUDED_LEDGER_STATES


def norm_company(name):
    text = CORP_SUFFIX.sub(" ", str(name or "").lower())
    return " ".join(NON_ALNUM.sub(" ", text).split())


def norm_role_tokens(title):
    cleaned = NON_ALNUM.sub(" ", str(title or "").lower()).split()
    return {tok for tok in cleaned if tok and tok not in ROLE_STOPWORDS}


def norm_role_phrase(title):
    return " ".join(sorted(norm_role_tokens(title)))


def _url_variants(u):
    variants = []
    if not u:
        return variants
    variants.append(u)
    if "ashbyhq.com/" in u and u.endswith("/application"):
        variants.append(u[:-len("/application")])
    elif "lever.co/" in u and u.endswith("/apply"):
        variants.append(u[:-len("/apply")])
    return variants


def _extract_urls(rec):
    urls = []
    for field in ("url", "canonical_url", "job_url", "application_url", "linkedin_url", "posting_url"):
        u = normalize_url(rec.get(field) or "")
        for v in _url_variants(u):
            if v and v not in urls:
                urls.append(v)
    for extra in (rec.get("aliases") or rec.get("alias_urls") or ()):
        if isinstance(extra, str) and extra.startswith("http"):
            u = normalize_url(extra)
            for v in _url_variants(u):
                if v and v not in urls:
                    urls.append(v)
    return urls


def _extract_ids(rec, urls):
    ids = []
    for field in ("posting_id", "source_job_id", "requisition_id", "req_id", "job_key"):
        val = str(rec.get(field) or "").strip()
        if val and val not in ids:
            ids.append(val)
    for u in urls:
        for pat, prefix in (
            (r"linkedin\.com/jobs/view/(\d+)", "linkedin"),
            (r"jobs\.ashbyhq\.com/[^/]+/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})", None),
            (r"jobs\.lever\.co/[^/]+/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})", None),
            (r"greenhouse\.io/[^/]+/jobs/(\d+)", None),
            (r"[?&]gh_jid=(\d+)", None),
        ):
            m = re.search(pat, u, re.IGNORECASE)
            if m:
                candidates = (m.group(1), f"{prefix}:{m.group(1)}") if prefix else (m.group(1),)
                for candidate in candidates:
                    if candidate not in ids:
                        ids.append(candidate)
    return ids


def _load(base):
    path = base / APPLIED_FILENAME
    if not path.exists():
        return {
            "schema_version": 2,
            "updated_at": q.now(),
            "last_gmail_sync_at": None,
            "last_targeted_check_at": None,
            "entries": {},
        }
    data = q.read(path)
    data.setdefault("entries", {})
    data.setdefault("last_targeted_check_at", None)
    return data


def update_applied(root, records_input, *, gmail_sync_at=None, mailbox_wide_sync_at=None, targeted_check_at=None):
    """Add or update confirmed applied records.

    Only `mailbox_wide_sync_at` (or legacy `gmail_sync_at`) advances `last_gmail_sync_at`.
    Targeted candidate lookups must pass `targeted_check_at` so they never falsely advance
    mailbox-wide coverage.
    """
    records = read_candidates(records_input)
    now_iso = q.now()
    with q.locked(root) as base:
        store = _load(base)
        entries = store["entries"]
        added = 0
        for rec in records:
            # Guard against blindly ingesting draft/hold/unknown records from a raw ledger
            raw_state = str(rec.get("state") or rec.get("application_state") or "").strip().lower()
            if raw_state and raw_state not in ALL_TERMINAL_STATES:
                continue
            company = str(rec.get("company") or "").strip()
            role = str(rec.get("role") or rec.get("title") or "").strip()
            urls = _extract_urls(rec)
            url_norm = urls[0] if urls else ""
            ids = _extract_ids(rec, urls)
            pid = str(rec.get("posting_id") or rec.get("source_job_id") or rec.get("requisition_id") or rec.get("req_id") or "").strip()
            if not company and not url_norm and not pid and not ids:
                continue
            comp_n = norm_company(company)
            tokens = sorted(norm_role_tokens(role))
            key = q.digest([comp_n, " ".join(tokens), pid, url_norm])
            prior = entries.get(key, {})
            merged_urls = list(dict.fromkeys(urls + list(prior.get("urls") or [])))
            merged_ids = list(dict.fromkeys(ids + list(prior.get("ids") or [])))
            record_kind = str(rec.get("record_kind") or ("skipped" if raw_state in EXCLUDED_LEDGER_STATES else prior.get("record_kind") or "applied")).strip().lower()
            entries[key] = {
                "company": company or prior.get("company", ""),
                "company_norm": comp_n or prior.get("company_norm", ""),
                "role": role or prior.get("role", ""),
                "role_tokens": tokens or prior.get("role_tokens", []),
                "posting_id": pid or prior.get("posting_id", ""),
                "ids": merged_ids,
                "url": url_norm or prior.get("url", ""),
                "urls": merged_urls,
                "record_kind": record_kind,
                "source": str(rec.get("source") or prior.get("source") or "manual").strip(),
                "evidence_ref": str(rec.get("evidence_ref") or prior.get("evidence_ref") or "").strip(),
                "applied_at": rec.get("applied_at") or prior.get("applied_at") or now_iso,
            }
            added += 1

        wide_ts = mailbox_wide_sync_at or gmail_sync_at
        if wide_ts:
            store["last_gmail_sync_at"] = wide_ts
        if targeted_check_at:
            store["last_targeted_check_at"] = targeted_check_at
        store["schema_version"] = 2
        store["updated_at"] = now_iso
        q.atomic(base / APPLIED_FILENAME, store)
        total = len(entries)
    return {
        "schema_version": 2,
        "updated": added,
        "total_entries": total,
        "last_gmail_sync_at": store.get("last_gmail_sync_at"),
        "last_targeted_check_at": store.get("last_targeted_check_at"),
    }


def sync_applied_from_workbook(config_path_or_obj):
    from . import local_excel, setup
    config = load_config(config_path_or_obj) if isinstance(config_path_or_obj, (str, Path)) else config_path_or_obj
    wb_id = setup.runtime_profile(config)["trackers"]["jobs"]["workbook_id"]
    snap = local_excel.inspect_workbook(config["tracker"]["path"], wb_id)
    records = []
    for row_num, row in snap.rows("Jobs"):
        status = str(row.get("Application Status") or "").strip().casefold()
        if status in APPLIED_STATUSES:
            record_kind = "applied"
        elif status in SKIPPED_STATUSES:
            record_kind = "skipped"
        else:
            continue
        raw_link = str(row.get("Job Link") or "")
        m = re.search(r'"(https?://[^"]+)"', raw_link)
        url_val = m.group(1) if m else (raw_link if raw_link.startswith("http") else "")
        li_m = re.search(r"linkedin\.com/jobs/view/(\d+)", url_val, re.IGNORECASE)
        records.append({
            "company": str(row.get("Company") or "").strip(),
            "role": str(row.get("Title") or "").strip(),
            "url": url_val,
            "job_key": str(row.get("Job Key") or "").strip(),
            "posting_id": li_m.group(1) if li_m else "",
            "record_kind": record_kind,
            "source": "workbook",
            "evidence_ref": f"Job Tracker.xlsx:Jobs!row{row_num + 1} ({row.get('Application Status')})",
        })
    result = update_applied(config["instance_root"], records)
    result["workbook_applied_rows"] = len(records)
    return result


def sync_applied_from_ledger(root, ledger_path):
    """Safely ingest ONLY terminal outcomes from JSON ledgers or append-only JSONL logs.

    Drafts, referral holds, screened, filled_ready, pending, and closed-tab/unknown outcomes are excluded.
    """
    path = Path(ledger_path)
    if not path.exists():
        return {"schema_version": 2, "ledger_confirmed_ingested": 0, "ledger_skipped_non_confirmed": 0}
    if path.suffix.lower() == ".jsonl":
        latest_by_key = {}
        for idx, line in enumerate(path.read_text(encoding="utf-8").splitlines()):
            line = line.strip()
            if not line:
                continue
            rec = json.loads(line)
            if not isinstance(rec, dict):
                continue
            urls = _extract_urls(rec)
            comp_n = norm_company(rec.get("company") or "")
            pid = str(rec.get("posting_id") or rec.get("requisition_id") or rec.get("req_id") or "").strip()
            dedup_key = (
                str(rec.get("app_id") or "").strip()
                or str(rec.get("job_key") or "").strip()
                or (urls[-1] if urls else "")
                or (f"{comp_n}::{pid}" if comp_n and pid else f"{comp_n}::{norm_role_phrase(rec.get('role') or rec.get('title') or '')}" or f"row:{idx}")
            )
            latest_by_key[dedup_key] = rec
        items = list(latest_by_key.values())
    else:
        raw = json.loads(path.read_text(encoding="utf-8"))
        items = raw.get("jobs", raw.get("applications", raw)) if isinstance(raw, dict) else raw
        if isinstance(items, dict):
            items = list(items.values())
    confirmed = []
    skipped = 0
    for rec in items if isinstance(items, list) else []:
        if not isinstance(rec, dict):
            continue
        state = str(rec.get("state") or rec.get("status") or rec.get("submission_status") or "").strip().lower()
        # Require explicit terminal outcome; never treat prepared/draft/hold/assumed as applied/skipped
        if state not in ALL_TERMINAL_STATES:
            skipped += 1
            continue
        record_kind = "skipped" if state in EXCLUDED_LEDGER_STATES else "applied"
        confirmed.append({
            "company": rec.get("company") or "",
            "role": rec.get("role") or rec.get("title") or "",
            "job_key": rec.get("job_key") or "",
            "posting_id": rec.get("posting_id") or rec.get("requisition_id") or rec.get("req_id") or "",
            "url": rec.get("canonical_url") or rec.get("job_url") or rec.get("url") or "",
            "application_url": rec.get("application_url") or "",
            "linkedin_url": rec.get("linkedin_url") or "",
            "aliases": rec.get("aliases") or [],
            "record_kind": record_kind,
            "source": "application_ledger",
            "evidence_ref": f"{path.name}:{rec.get('job_key') or rec.get('app_id') or rec.get('requisition_id') or rec.get('req_id') or state}",
            "applied_at": rec.get("submitted_at") or rec.get("confirmed_at") or rec.get("updated_at") or rec.get("ts") or "",
        })
    res = update_applied(root, confirmed)
    res["ledger_confirmed_ingested"] = len(confirmed)
    res["ledger_skipped_non_confirmed"] = skipped
    return res


def _scoped_id_keys(comp_n, rec_ids, urls):
    """Build employer-scoped ID keys (and globally unique linkedin:<id> keys)."""
    keys = set()
    for val in rec_ids:
        v = str(val or "").strip()
        if not v:
            continue
        if v.startswith("linkedin:") or ":" in v:
            keys.add(v.lower())
        if comp_n:
            keys.add(f"{comp_n}::{v.lower()}")
        # LinkedIn numeric IDs are globally unique only when URL is a LinkedIn job view
        if v.isdigit() and any("linkedin.com/jobs/view/" in u for u in urls):
            keys.add(f"linkedin:{v}")
    return keys


def _is_specific_title_match(cand_tokens, entry_tokens):
    """Return True ONLY on strong bidirectional match with specific non-generic tokens.

    Prevents generic titles like 'Software Engineer II' or 'Forward Deployed Software Engineer'
    from matching distinct requisitions at the same company.
    """
    if not cand_tokens or not entry_tokens:
        return False
    shared = cand_tokens & entry_tokens
    union = cand_tokens | entry_tokens
    if not union:
        return False
    jaccard = len(shared) / len(union)
    specific_shared = shared - GENERIC_ROLE_TOKENS
    # Exact identical title with at least one specific (non-generic) token (team/domain/req qualifier)
    if cand_tokens == entry_tokens and len(cand_tokens) >= 3 and len(specific_shared) >= 1:
        return True
    # High bidirectional similarity with >=3 shared tokens including >=2 specific tokens
    if jaccard >= 0.85 and len(shared) >= 3 and len(specific_shared) >= 2:
        return True
    return False


def check_applied(root, candidates_input):
    candidates = read_candidates(candidates_input)
    with q.locked(root) as base:
        store = _load(base)
        entries = list(store["entries"].values())
        last_sync = store.get("last_gmail_sync_at")
        last_targeted = store.get("last_targeted_check_at")

    by_scoped_id = {}
    by_url = {}
    by_company = {}
    for e in entries:
        comp_n = e.get("company_norm") or norm_company(e.get("company") or "")
        e_urls = list(dict.fromkeys([u for u in ([e.get("url")] + list(e.get("urls") or [])) if u]))
        e_ids = list(dict.fromkeys([i for i in ([e.get("posting_id")] + list(e.get("ids") or [])) if i]))
        for u in e_urls:
            by_url[u] = e
        for sk in _scoped_id_keys(comp_n, e_ids, e_urls):
            by_scoped_id[sk] = e
        if comp_n:
            by_company.setdefault(comp_n, []).append(e)

    verified_applied = []
    possible_prior = []
    unapplied = []

    for item in candidates:
        comp_n = norm_company(item.get("company") or "")
        cand_urls = _extract_urls(item)
        cand_ids = _extract_ids(item, cand_urls)
        cand_scoped = _scoped_id_keys(comp_n, cand_ids, cand_urls)
        cand_tokens = norm_role_tokens(item.get("title") or "")

        matched = None
        match_kind = None
        for sk in cand_scoped:
            if sk in by_scoped_id:
                matched, match_kind = by_scoped_id[sk], "exact_scoped_id"
                break
        if not matched:
            for u in cand_urls:
                if u in by_url:
                    matched, match_kind = by_url[u], "exact_url"
                    break
        if not matched and comp_n and comp_n in by_company:
            company_hits = by_company[comp_n]
            ambiguous_hit = None
            ambiguous_kind = None
            for e in company_hits:
                e_tokens = set(e.get("role_tokens") or ())
                e_pid = str(e.get("posting_id") or "").strip()
                c_pid = str(item.get("source_job_id") or item.get("posting_id") or "").strip()
                # If both have non-empty posting IDs and they differ, they are distinct requisitions!
                if e_pid and c_pid and e_pid != c_pid:
                    continue
                if not e_tokens:
                    if ambiguous_hit is None and e.get("record_kind", "applied") != "skipped":
                        ambiguous_hit, ambiguous_kind = e, "company_role_unspecified"
                    continue
                if _is_specific_title_match(cand_tokens, e_tokens):
                    matched, match_kind = e, "company_and_specific_role"
                    break
                # Loose title overlap or identical generic title -> review, never auto-exclude!
                overlap = len(cand_tokens & e_tokens)
                denom = max(1, min(len(cand_tokens), len(e_tokens)))
                if overlap >= 2 and (overlap / denom) >= 0.75:
                    ambiguous_hit, ambiguous_kind = e, "company_title_ambiguous"
            if not matched and ambiguous_hit is not None:
                possible_prior.append({
                    "candidate": item,
                    "match_kind": ambiguous_kind,
                    "matched_role": ambiguous_hit.get("role", ""),
                    "evidence_ref": ambiguous_hit.get("evidence_ref", ""),
                    "source": ambiguous_hit.get("source", ""),
                })
                continue

        if matched:
            verified_applied.append({
                "job_key": item.get("job_key") or item.get("posting_id") or "",
                "company": item.get("company", ""),
                "title": item.get("title", ""),
                "url": item.get("url", ""),
                "match_kind": match_kind,
                "record_kind": matched.get("record_kind", "applied"),
                "evidence_ref": matched.get("evidence_ref", ""),
                "source": matched.get("source", ""),
            })
        else:
            unapplied.append(item)

    return {
        "schema_version": 2,
        "last_gmail_sync_at": last_sync,
        "last_targeted_check_at": last_targeted,
        "total": len(candidates),
        "verified_applied_count": len(verified_applied),
        "possible_prior_count": len(possible_prior),
        "unapplied_count": len(unapplied),
        "verified_applied": verified_applied,
        "possible_prior_application": possible_prior,
        "unapplied": unapplied,
    }
