"""Configurable company cooloff manager (default 6-month post-rejection waiting period).

Stored at <instance_root>/state/company-cooloffs.json (0600, atomic & locked).
Automatically enforced by prefilter.py across all discovery sources while
enabled=true and today < cooloff_until, and auto-expires on cooloff_until.
"""
from __future__ import annotations

import calendar
import datetime as dt
import json
from pathlib import Path
import re
from zoneinfo import ZoneInfo

from . import queue as q
from .applied_cache import norm_company
from .prefilter import read_candidates


COOLOFF_FILENAME = "company-cooloffs.json"
DEFAULT_MONTHS = 6


def add_months(start_date: dt.date, months: int) -> dt.date:
    if months < 0:
        raise q.ProtocolError("Cooloff months must be non-negative")
    total_months = (start_date.year * 12 + (start_date.month - 1)) + months
    year, month0 = divmod(total_months, 12)
    month = month0 + 1
    day = min(start_date.day, calendar.monthrange(year, month)[1])
    return dt.date(year, month, day)


def _today(as_of=None, timezone="UTC") -> dt.date:
    if as_of:
        return dt.date.fromisoformat(str(as_of)[:10])
    return dt.datetime.now(ZoneInfo(timezone)).date()


def _load(base: Path):
    path = base / COOLOFF_FILENAME
    if not path.exists():
        return {
            "schema_version": 1,
            "enabled": True,
            "default_months": DEFAULT_MONTHS,
            "timezone": "UTC",
            "updated_at": q.now(),
            "entries": {},
        }
    data = q.read(path)
    data.setdefault("enabled", True)
    data.setdefault("default_months", DEFAULT_MONTHS)
    data.setdefault("timezone", "UTC")
    data.setdefault("entries", {})
    return data


def parse_blocklist_holds(blocklist_path, *, as_of=None, timezone="UTC"):
    """Parse active company-wide holds from temporary-application-blocklists.md."""
    if not blocklist_path:
        return {}
    path = Path(blocklist_path).expanduser()
    if not path.is_file():
        return {}
    today = _today(as_of, timezone)
    holds = {}
    in_hold_section = False
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if line.startswith("## "):
            heading = line.lower()
            in_hold_section = ("one-week holds" in heading) or ("six-month holds" in heading)
            continue
        if not in_hold_section or not line.startswith("|"):
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if len(cells) < 5:
            continue
        company_col, scope_col, _, added_col, reconsider_col = cells[:5]
        notes_col = cells[5] if len(cells) > 5 else ""
        if company_col.lower() == "company" or set(company_col.replace("-", "").replace(" ", "")) <= {""}:
            continue
        if "company" not in scope_col.lower():
            continue
        try:
            until = dt.date.fromisoformat(reconsider_col[:10])
        except ValueError:
            continue
        if today >= until:
            continue
        m = re.match(r"^(.*?)\s*\(([^)]+)\)\s*$", company_col)
        if m:
            primary = m.group(1).strip()
            aliases = [a.strip() for a in re.split(r"[,;]", m.group(2)) if a.strip()]
        else:
            primary = company_col
            aliases = []
        entry = {
            "company": primary,
            "aliases": aliases,
            "rejected_date": added_col[:10],
            "cooloff_until": until.isoformat(),
            "stage": "Temporary blocklist hold",
            "notes": notes_col,
            "source": "blocklist",
            "active": True,
        }
        for name in [primary, *aliases]:
            key = norm_company(name)
            if key:
                holds[key] = entry
    return holds


def active_cooloff_map(root, *, as_of=None, blocklist_path=None):
    """Return {normalized_company_or_alias: entry} for currently active cooloffs."""
    base = Path(root).expanduser().resolve() / "state"
    path = base / COOLOFF_FILENAME
    active = {}
    tz = "America/New_York"
    if path.exists():
        data = q.read(path)
        tz = data.get("timezone", "America/New_York")
        if data.get("enabled", True):
            today = _today(as_of, tz)
            for entry in data.get("entries", {}).values():
                if not entry.get("active", True):
                    continue
                until_raw = entry.get("cooloff_until")
                if not until_raw:
                    continue
                try:
                    until = dt.date.fromisoformat(str(until_raw)[:10])
                except ValueError:
                    continue
                if today < until:
                    names = [entry.get("company", ""), *(entry.get("aliases") or ())]
                    for name in names:
                        key = norm_company(name)
                        if key:
                            active[key] = entry
    if blocklist_path:
        for key, entry in parse_blocklist_holds(blocklist_path, as_of=as_of, timezone=tz).items():
            active.setdefault(key, entry)
    return active


def set_cooloffs(root, records_input):
    """Add or update one or more company cooloff entries."""
    records = records_input if isinstance(records_input, list) else read_candidates(records_input)
    now_iso = q.now()
    with q.locked(root) as base:
        store = _load(base)
        entries = store["entries"]
        default_months = int(store.get("default_months", DEFAULT_MONTHS))
        updated = 0
        for rec in records:
            company = str(rec.get("company") or "").strip()
            rej_raw = str(rec.get("rejected_date") or "").strip()
            if not company or not rej_raw:
                raise q.ProtocolError("Each cooloff entry requires company and rejected_date (YYYY-MM-DD)")
            rej_date = dt.date.fromisoformat(rej_raw[:10])
            months = int(rec.get("cooloff_months", default_months))
            until = str(rec.get("cooloff_until") or add_months(rej_date, months).isoformat())[:10]
            dt.date.fromisoformat(until)  # validate
            key = norm_company(company)
            if not key:
                raise q.ProtocolError(f"Invalid company name: {company}")
            aliases = [str(a).strip() for a in (rec.get("aliases") or []) if str(a).strip()]
            entries[key] = {
                "company": company,
                "company_norm": key,
                "aliases": sorted(set(aliases)),
                "rejected_date": rej_date.isoformat(),
                "cooloff_months": months,
                "cooloff_until": until,
                "stage": str(rec.get("stage") or "").strip(),
                "role": str(rec.get("role") or "").strip(),
                "evidence_ref": str(rec.get("evidence_ref") or "").strip(),
                "notes": str(rec.get("notes") or "").strip(),
                "active": bool(rec.get("active", True)),
                "notified_expired_at": rec.get("notified_expired_at") or None,
                "updated_at": now_iso,
            }
            updated += 1
        store["updated_at"] = now_iso
        q.atomic(base / COOLOFF_FILENAME, store)
    return list_cooloffs(root) | {"updated": updated}


def remove_cooloff(root, company):
    key = norm_company(company)
    with q.locked(root) as base:
        store = _load(base)
        removed = store["entries"].pop(key, None) is not None
        store["updated_at"] = q.now()
        q.atomic(base / COOLOFF_FILENAME, store)
    return {"schema_version": 1, "company": company, "removed": removed, "remaining": len(store["entries"])}


def toggle_cooloff(root, enabled: bool, *, default_months: int | None = None):
    with q.locked(root) as base:
        store = _load(base)
        store["enabled"] = bool(enabled)
        if default_months is not None:
            if default_months < 1 or default_months > 36:
                raise q.ProtocolError("default_months must be between 1 and 36")
            store["default_months"] = int(default_months)
        store["updated_at"] = q.now()
        q.atomic(base / COOLOFF_FILENAME, store)
    return {"schema_version": 1, "enabled": store["enabled"], "default_months": store["default_months"], "total_entries": len(store["entries"])}


def list_cooloffs(root, *, as_of=None):
    with q.locked(root) as base:
        store = _load(base)
    today = _today(as_of, store.get("timezone", "America/New_York"))
    active = []
    expired = []
    for entry in sorted(store["entries"].values(), key=lambda e: (e.get("cooloff_until", ""), e.get("company", "").casefold())):
        until = dt.date.fromisoformat(entry["cooloff_until"])
        days_left = (until - today).days
        row = dict(entry, days_remaining=max(0, days_left))
        if store.get("enabled", True) and entry.get("active", True) and days_left > 0:
            active.append(row)
        else:
            expired.append(row)
    return {
        "schema_version": 1,
        "enabled": store.get("enabled", True),
        "default_months": store.get("default_months", DEFAULT_MONTHS),
        "as_of": today.isoformat(),
        "active_count": len(active),
        "expired_or_inactive_count": len(expired),
        "active": active,
        "expired_or_inactive": expired,
    }


def check_cooloffs(root, candidates_input, *, as_of=None):
    candidates = read_candidates(candidates_input)
    active = active_cooloff_map(root, as_of=as_of)
    blocked = []
    allowed = []
    for item in candidates:
        comp_n = norm_company(item.get("company") or "")
        hit = active.get(comp_n) if comp_n else None
        if hit:
            blocked.append({
                "job_key": item.get("job_key") or item.get("posting_id") or "",
                "company": item.get("company", ""),
                "title": item.get("title", ""),
                "url": item.get("url", ""),
                "cooloff_until": hit["cooloff_until"],
                "rejected_date": hit["rejected_date"],
                "stage": hit.get("stage", ""),
                "reason": f"Company cooloff active until {hit['cooloff_until']} (rejected {hit['rejected_date']})",
            })
        else:
            allowed.append(item)
    return {
        "schema_version": 1,
        "total": len(candidates),
        "blocked_count": len(blocked),
        "allowed_count": len(allowed),
        "blocked": blocked,
        "allowed": allowed,
    }


def newly_expired_cooloffs(root, *, as_of=None):
    """Return active cooloffs that have reached cooloff_until and have not been announced yet."""
    base = Path(root).expanduser().resolve() / "state"
    path = base / COOLOFF_FILENAME
    if not path.exists():
        return {"schema_version": 1, "as_of": _today(as_of).isoformat(), "count": 0, "newly_expired": []}
    store = q.read(path)
    today = _today(as_of, store.get("timezone", "America/New_York"))
    if not store.get("enabled", True):
        return {"schema_version": 1, "as_of": today.isoformat(), "count": 0, "newly_expired": []}
    ready = []
    for entry in sorted(store.get("entries", {}).values(), key=lambda e: (e.get("cooloff_until", ""), e.get("company", "").casefold())):
        if not entry.get("active", True) or entry.get("notified_expired_at"):
            continue
        until_raw = entry.get("cooloff_until")
        if not until_raw:
            continue
        try:
            until = dt.date.fromisoformat(str(until_raw)[:10])
        except ValueError:
            continue
        if today >= until:
            ready.append({
                "company": entry["company"],
                "company_norm": entry["company_norm"],
                "rejected_date": entry["rejected_date"],
                "cooloff_months": int(entry.get("cooloff_months", store.get("default_months", DEFAULT_MONTHS))),
                "cooloff_until": entry["cooloff_until"],
            })
    return {
        "schema_version": 1,
        "as_of": today.isoformat(),
        "count": len(ready),
        "newly_expired": ready,
    }


def ack_expired_cooloffs(root, *, companies=None, as_of=None):
    """Mark expired cooloffs as announced after verified morning brief delivery."""
    now_iso = q.now()
    wanted = {norm_company(c) for c in companies if str(c).strip()} if companies else None
    acked = []
    with q.locked(root) as base:
        store = _load(base)
        today = _today(as_of, store.get("timezone", "America/New_York"))
        for key, entry in store.get("entries", {}).items():
            if not entry.get("active", True) or entry.get("notified_expired_at"):
                continue
            if wanted is not None and key not in wanted:
                continue
            try:
                until = dt.date.fromisoformat(str(entry.get("cooloff_until", ""))[:10])
            except ValueError:
                continue
            if today >= until:
                entry["notified_expired_at"] = now_iso
                acked.append(entry["company"])
        if acked:
            store["updated_at"] = now_iso
            q.atomic(base / COOLOFF_FILENAME, store)
    return {"schema_version": 1, "acknowledged": acked, "acknowledged_count": len(acked), "acknowledged_at": now_iso}
