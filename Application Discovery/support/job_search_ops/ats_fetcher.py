"""Concurrent deterministic public ATS fetcher & ID-diffing engine.

Supports Greenhouse, Ashby, Lever, SmartRecruiters, Workday CXS JSON, Eightfold
JSON (PCSX + Apply v2), Oracle Cloud HCM JSON, Jane Street JSON, and Snap JSON
boards from blind-search-sources.csv or any Top-500 careers dataset JSON/CSV.
Diffs live job IDs against state/board-snapshots.json so only newly appeared
postings consume LLM screening tokens, and tracks per-company health in
state/board-health.json.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import csv
import fcntl
from contextlib import contextmanager
import gzip
import os
import tempfile
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import html
import json
import math
from pathlib import Path
import re
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from . import queue as q
from .config import load_config
from .prefilter import prefilter_candidates


SNAPSHOT_FILE = "board-snapshots.json"
HEALTH_FILE = "board-health.json"
SUPPORTED_PROVIDERS = frozenset({
    "greenhouse",
    "ashby",
    "lever",
    "smartrecruiters",
    "workday",
    "eightfold",
    "oracle-hcm",
    "jane-street",
    "snap",
})
WINDOWED_PROVIDERS = frozenset({"workday", "eightfold", "oracle-hcm", "smartrecruiters"})
WINDOWED_HISTORY_CAP = 5000
TAG_STRIP = re.compile(r"<[^>]+>")
USER_AGENT = "job-search-ops/2.0 (+public-careers-discovery)"


def _strip_html(raw):
    if not raw:
        return ""
    text = TAG_STRIP.sub(" ", html.unescape(str(raw)))
    return " ".join(text.split())


def _posting_text(value, *, summary=False, conflict=False):
    # A readable description is still only board evidence, never an admission decision.
    text = str(value or "").strip()
    limit = 24000
    status = ("missing" if not text else "truncated" if len(text) > limit
              else "summary" if summary else "provided")
    return {"description": text[:limit], "description_status": status,
            "needs_detail": conflict or status != "provided"}


def _workplace(location, workplace, remote_hint=False):
    # The explicit workplace category takes precedence over broad "remote capable" flags.
    mode = str(workplace or "").strip()
    label = mode.lower().replace("-", "").replace(" ", "")
    onsite = any(word in label for word in ("hybrid", "onsite", "inoffice"))
    remote = label in ("remote", "fullyremote", "100%remote") or (not mode and remote_hint is True)
    conflict = onsite and (remote_hint is True or "remote" in label or "remote" in location.lower())
    display = "Hybrid" if "hybrid" in label else "Onsite"
    if remote and "remote" not in location.lower():
        location = f"{location} (Remote)" if location else "Remote"
    elif onsite and display.lower() not in location.lower():
        location = f"{location} ({display})" if location else display
    return {"location": location, "workplace_type": mode, "location_conflict": conflict}


def _ssl_context():
    for candidate in ("/etc/ssl/cert.pem", "/etc/ssl/certs/ca-certificates.crt"):
        if Path(candidate).is_file():
            return ssl.create_default_context(cafile=candidate)
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return ssl.create_default_context()


_SSL_CTX = _ssl_context()
_SHARD_LOCK = threading.Lock()
_SHARD_SEMS: dict[str, threading.Semaphore] = {}
_SHARD_LAST: dict[str, float] = {}
_SHARD_COOLDOWN_UNTIL: dict[str, float] = {}


def _rate_bucket(url):
    host = urllib.parse.urlparse(url).netloc.lower()
    if host.endswith(".myworkdayjobs.com"):
        # Workday enforces IP-wide burst limits across wd* shards; pace globally after response completion.
        return "workday:global", 1, 2.0
    if "eightfold.ai" in host or "/api/pcsx/" in url or "/api/apply/v2/" in url:
        return f"ef:{host}", 1, 0.45
    if "oraclecloud.com" in host or "/hcmRestApi/" in url:
        return f"oh:{host}", 2, 0.2
    return None, 0, 0.0


def _retry_delay(headers, default):
    value = headers.get("Retry-After") if headers else None
    if not value:
        return default
    try:
        seconds = float(value)
    except ValueError:
        try:
            seconds = parsedate_to_datetime(value).timestamp() - time.time()
        except (ValueError, TypeError, OverflowError):
            return default
    return max(1.0, seconds) if math.isfinite(seconds) else default


def _http_json(url, *, method="GET", body=None, timeout=15, retries=2):
    parsed = urllib.parse.urlparse(url)
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if parsed.netloc.lower().endswith(".myworkdayjobs.com"):
        origin = f"{parsed.scheme}://{parsed.netloc}"
        headers["Origin"] = origin
        headers["Referer"] = origin + "/"
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    bucket, limit, min_gap = _rate_bucket(url)
    is_workday = bool(bucket and bucket.startswith("workday:"))
    effective_retries = min(retries, 2)  # Three total attempts including the first request.
    sem = None
    if bucket:
        with _SHARD_LOCK:
            sem = _SHARD_SEMS.setdefault(bucket, threading.Semaphore(limit))
    last_exc = None
    for attempt in range(effective_retries + 1):
        try:
            if sem is not None:
                sem.acquire()
            try:
                if bucket:
                    while True:
                        with _SHARD_LOCK:
                            now_m = time.monotonic()
                            target = max(
                                _SHARD_LAST.get(bucket, 0.0) + min_gap,
                                _SHARD_COOLDOWN_UNTIL.get(bucket, 0.0),
                            )
                            wait = target - now_m
                        if wait <= 0:
                            break
                        if wait > 35:
                            raise urllib.error.HTTPError(url, 429, "Provider cooldown pending", {}, None)
                        time.sleep(wait)
                req = urllib.request.Request(url, data=data, headers=headers, method=method)
                with urllib.request.urlopen(req, timeout=timeout, context=_SSL_CTX) as resp:
                    return json.loads(resp.read().decode("utf-8", errors="replace"))
            finally:
                if bucket:
                    with _SHARD_LOCK:
                        _SHARD_LAST[bucket] = time.monotonic()
                if sem is not None:
                    sem.release()
        except urllib.error.HTTPError as exc:
            last_exc = exc
            if exc.reason == "Provider cooldown pending":
                raise
            if exc.code in {429, 502, 503, 504}:
                default_backoff = (10.0 if is_workday and exc.code == 429 else 2.5) * (attempt + 1)
                sleep_s = _retry_delay(exc.headers, default_backoff)
                if exc.code == 429:
                    exc.retry_deadline = time.time() + sleep_s
                if bucket and exc.code == 429:
                    with _SHARD_LOCK:
                        _SHARD_COOLDOWN_UNTIL[bucket] = max(
                            _SHARD_COOLDOWN_UNTIL.get(bucket, 0.0),
                            time.monotonic() + sleep_s,
                        )
                if sleep_s > 35 or attempt >= effective_retries:
                    raise
                if not bucket or exc.code != 429:
                    time.sleep(sleep_s)
                continue
            raise
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_exc = exc
            if attempt < effective_retries:
                time.sleep(0.8 * (attempt + 1))
                continue
            raise
    raise last_exc


def _slug(name):
    return re.sub(r"[^a-z0-9]+", "-", str(name or "").strip().lower()).strip("-")


def _iso_from_epoch(value):
    if value in (None, ""):
        return ""
    try:
        ts = float(value)
        if ts > 1e12:
            ts /= 1000.0
        if ts <= 0:
            return ""
        return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")
    except (ValueError, TypeError, OverflowError, OSError):
        return ""


def _workday_board_base(route):
    board_url = str(route.get("board_url") or "").strip().rstrip("/")
    if board_url:
        return board_url
    parsed = urllib.parse.urlparse(route["api_url"])
    # /wday/cxs/<tenant>/<site>/jobs -> https://<host>/<site>
    m = re.match(r"^/wday/cxs/[^/]+/([^/]+)/jobs/?$", parsed.path)
    if m:
        return f"{parsed.scheme}://{parsed.netloc}/{m.group(1)}"
    return f"{parsed.scheme}://{parsed.netloc}"


def load_board_routes(sources_path):
    """Extract one primary direct-API route per company (plus fallback-only companies)."""
    path = Path(sources_path)
    routes = {}
    all_companies = set()

    if path.suffix.lower() == ".json":
        data = json.loads(path.read_text(encoding="utf-8"))
        items = data.get("companies", data) if isinstance(data, dict) else data
        for item in items:
            comp = str(item.get("company") or item.get("name") or "").strip()
            if not comp:
                continue
            all_companies.add(comp)
            prov = str(item.get("provider") or item.get("ats") or "").strip().lower()
            api_url = str(item.get("api_url") or item.get("data_url") or item.get("url") or "").strip()
            if prov in SUPPORTED_PROVIDERS and api_url and comp not in routes:
                routes[comp] = {
                    "company": comp,
                    "company_key": _slug(comp),
                    "provider": prov,
                    "board_token": str(item.get("board_token") or "").strip(),
                    "api_url": api_url,
                    "board_url": str(item.get("board_url") or "").strip(),
                    "job_url_prefix": str(item.get("job_url_prefix") or "").strip(),
                    "max_pages": item.get("max_pages"),
                    "rating": item.get("rating"),
                }
    else:
        with path.open(encoding="utf-8-sig", newline="") as handle:
            for row in csv.DictReader(handle):
                comp = str(row.get("company") or "").strip()
                if not comp:
                    continue
                all_companies.add(comp)
                prov = str(row.get("provider") or "").strip().lower()
                if prov not in SUPPORTED_PROVIDERS:
                    continue
                # Prefer full board API URL over office-filtered duplicates
                api_url = str(row.get("api_url") or row.get("data_url") or row.get("url") or "").strip()
                if not api_url:
                    continue
                if comp not in routes:
                    rating_raw = str(row.get("rating") or "").strip()
                    try:
                        rating = float(rating_raw) if rating_raw else None
                    except ValueError:
                        rating = None
                    routes[comp] = {
                        "company": comp,
                        "company_key": _slug(comp),
                        "provider": prov,
                        "board_token": str(row.get("board_token") or "").strip(),
                        "api_url": api_url,
                        "board_url": str(row.get("board_url") or "").strip(),
                        "job_url_prefix": str(row.get("job_url_prefix") or "").strip(),
                        "max_pages": None,
                        "rating": rating,
                    }

    fallback = sorted(all_companies - set(routes))
    return list(routes.values()), fallback


def _parse_greenhouse(route, payload):
    jobs = []
    for item in payload.get("jobs", []):
        jid = str(item.get("id") or "").strip()
        url = str(item.get("absolute_url") or "").strip()
        if not jid or not url:
            continue
        loc = item.get("location", {})
        loc_name = loc.get("name", "") if isinstance(loc, dict) else str(loc or "")
        jobs.append({
            "job_key": f"{route['company_key']}:gh:{jid}",
            "source_job_id": jid,
            "company": route["company"],
            "company_key": route["company_key"],
            "title": str(item.get("title") or "").strip(),
            "location": loc_name.strip(),
            "url": url,
            "provider": "Official ATS",
            "updated_at": item.get("updated_at") or item.get("first_published") or "",
            **_posting_text(_strip_html(item.get("content", ""))),
            "rating": route.get("rating"),
        })
    return jobs


def _parse_ashby(route, payload):
    jobs = []
    for item in payload.get("jobs", []):
        jid = str(item.get("id") or "").strip()
        url = str(item.get("jobUrl") or item.get("applyUrl") or "").strip()
        if not jid or not url:
            continue
        loc = str(item.get("location") or "").strip()
        locations = [loc]
        for city in item.get("secondaryLocations") or []:
            city = str((city.get("location") if isinstance(city, dict) else city) or "").strip()
            if city and city not in locations:
                locations.append(city)
        workplace = _workplace("; ".join(filter(None, locations)), item.get("workplaceType"), item.get("isRemote"))
        desc = item.get("descriptionPlain") or _strip_html(item.get("descriptionHtml", ""))
        jobs.append({
            "job_key": f"{route['company_key']}:ashby:{jid}",
            "source_job_id": jid,
            "company": route["company"],
            "company_key": route["company_key"],
            "title": str(item.get("title") or "").strip(),
            **workplace,
            "url": url,
            "provider": "Official ATS",
            "updated_at": item.get("publishedAt") or item.get("updatedAt") or "",
            **_posting_text(desc, conflict=workplace["location_conflict"]),
            "rating": route.get("rating"),
        })
    return jobs


def _parse_lever(route, payload):
    items = payload if isinstance(payload, list) else payload.get("postings", [])
    jobs = []
    for item in items:
        jid = str(item.get("id") or "").strip()
        url = str(item.get("hostedUrl") or "").strip()
        if not jid or not url:
            continue
        cats = item.get("categories") or {}
        loc = str(cats.get("location") or "").strip()
        workplace = _workplace(loc, item.get("workplaceType"))
        desc = item.get("descriptionPlain") or _strip_html(item.get("description", ""))
        jobs.append({
            "job_key": f"{route['company_key']}:lever:{jid}",
            "source_job_id": jid,
            "company": route["company"],
            "company_key": route["company_key"],
            "title": str(item.get("text") or "").strip(),
            **workplace,
            "url": url,
            "provider": "Official ATS",
            "updated_at": _iso_from_epoch(item.get("createdAt")) or str(item.get("createdAt") or ""),
            **_posting_text(desc, summary=True),
            "rating": route.get("rating"),
        })
    return jobs


def _parse_smartrecruiters(route, payload):
    jobs = []
    for item in payload.get("content", []):
        jid = str(item.get("id") or "").strip()
        if not jid:
            continue
        company_id = route.get("board_token") or route["company"].replace(" ", "")
        url = f"https://jobs.smartrecruiters.com/{company_id}/{jid}"
        loc_obj = item.get("location") or {}
        parts = [loc_obj.get("city"), loc_obj.get("region"), loc_obj.get("country")]
        loc = ", ".join(str(x) for x in parts if x)
        jobs.append({
            "job_key": f"{route['company_key']}:sr:{jid}",
            "source_job_id": jid,
            "company": route["company"],
            "company_key": route["company_key"],
            "title": str(item.get("name") or "").strip(),
            **_workplace(loc, item.get("workplaceType"), loc_obj.get("remote")),
            "url": url,
            "provider": "Official ATS",
            "updated_at": str(item.get("releasedDate") or ""),
            **_posting_text(""),
            "rating": route.get("rating"),
        })
    return jobs


def _parse_workday_page(route, payload):
    base_url = _workday_board_base(route)
    jobs = []
    for item in payload.get("jobPostings", []):
        ext_path = str(item.get("externalPath") or "").strip()
        title = str(item.get("title") or "").strip()
        if not ext_path or not title:
            continue
        jid = ext_path.lstrip("/")
        if ext_path.startswith("http://") or ext_path.startswith("https://"):
            url = ext_path
        else:
            url = f"{base_url}{ext_path if ext_path.startswith('/') else '/' + ext_path}"
        loc = str(item.get("locationsText") or "").strip()
        jobs.append({
            "job_key": f"{route['company_key']}:wd:{jid}",
            "source_job_id": jid,
            "company": route["company"],
            "company_key": route["company_key"],
            "title": title,
            **_workplace(loc, item.get("remoteType")),
            "url": url,
            "provider": "Official ATS",
            "updated_at": str(item.get("postedOn") or ""),
            **_posting_text(""),
            "rating": route.get("rating"),
        })
    return jobs


def _parse_eightfold_page(route, payload):
    parsed = urllib.parse.urlparse(route["api_url"])
    origin = f"{parsed.scheme}://{parsed.netloc}"
    if isinstance(payload.get("data"), dict) and "positions" in payload["data"]:
        items = payload["data"].get("positions", [])
    else:
        items = payload.get("positions", [])
    jobs = []
    for item in items:
        jid = str(item.get("id") or "").strip()
        title = str(item.get("name") or item.get("posting_name") or "").strip()
        if not jid or not title:
            continue
        raw_url = str(item.get("canonicalPositionUrl") or item.get("positionUrl") or "").strip()
        if raw_url.startswith("http://") or raw_url.startswith("https://"):
            url = raw_url
        elif raw_url:
            url = f"{origin}{raw_url if raw_url.startswith('/') else '/' + raw_url}"
        else:
            url = f"{origin}/careers/job/{jid}"
        locs = item.get("locations") or item.get("standardizedLocations") or []
        if isinstance(locs, list) and locs:
            loc = "; ".join(str(x).strip() for x in locs if str(x).strip())
        else:
            loc = str(item.get("location") or "").strip()
        wlo = str(item.get("workLocationOption") or item.get("work_location_option") or "").lower()
        workplace = _workplace(loc, wlo)
        ts = item.get("postedTs") or item.get("t_create") or item.get("t_update") or item.get("creationTs")
        desc = _strip_html(item.get("job_description", ""))
        jobs.append({
            "job_key": f"{route['company_key']}:ef:{jid}",
            "source_job_id": jid,
            "company": route["company"],
            "company_key": route["company_key"],
            "title": title,
            **workplace,
            "url": url,
            "provider": "Official ATS",
            "updated_at": _iso_from_epoch(ts),
            **_posting_text(desc, conflict=workplace["location_conflict"]),
            "rating": route.get("rating"),
        })
    return jobs


def _parse_oracle_hcm_page(route, payload):
    items = payload.get("items", [])
    reqs = items[0].get("requisitionList", []) if items and isinstance(items[0], dict) else []
    prefix = str(route.get("job_url_prefix") or "").strip()
    if not prefix:
        board_url = str(route.get("board_url") or "").strip().rstrip("/")
        if board_url:
            prefix = f"{board_url}/job/"
        else:
            parsed = urllib.parse.urlparse(route["api_url"])
            m = re.search(r"siteNumber=([^,&;]+)", route["api_url"])
            site = m.group(1) if m else "CX"
            prefix = f"{parsed.scheme}://{parsed.netloc}/hcmUI/CandidateExperience/en/sites/{site}/job/"
    jobs = []
    for item in reqs:
        jid = str(item.get("Id") or "").strip()
        title = str(item.get("Title") or "").strip()
        if not jid or not title:
            continue
        loc = str(item.get("PrimaryLocation") or "").strip()
        wp = str(item.get("WorkplaceType") or "").strip()
        jobs.append({
            "job_key": f"{route['company_key']}:ohcm:{jid}",
            "source_job_id": jid,
            "company": route["company"],
            "company_key": route["company_key"],
            "title": title,
            **_workplace(loc, wp),
            "url": f"{prefix}{jid}",
            "provider": "Official ATS",
            "updated_at": str(item.get("PostedDate") or ""),
            **_posting_text(_strip_html(item.get("ShortDescriptionStr", "")), summary=True),
            "rating": route.get("rating"),
        })
    return jobs


def _parse_janestreet(route, payload):
    items = payload if isinstance(payload, list) else payload.get("jobs", [])
    jobs = []
    for item in items:
        jid = str(item.get("id") or "").strip()
        if not jid:
            continue
        url = f"https://www.janestreet.com/join-jane-street/position/{jid}/"
        jobs.append({
            "job_key": f"jane-street:{jid}",
            "source_job_id": jid,
            "company": route["company"],
            "company_key": route["company_key"],
            "title": str(item.get("position") or item.get("title") or "").strip(),
            "location": str(item.get("city") or item.get("location") or "").strip(),
            "url": url,
            "provider": "Official ATS",
            "updated_at": "",
            **_posting_text(_strip_html(item.get("overview", "")), summary=True),
            "rating": route.get("rating"),
        })
    return jobs


def _parse_snap(route, payload):
    items = payload if isinstance(payload, list) else payload.get("body", payload.get("jobs", []))
    jobs = []
    for raw_item in items if isinstance(items, list) else []:
        if not isinstance(raw_item, dict):
            continue
        item = raw_item.get("_source") if isinstance(raw_item.get("_source"), dict) else raw_item
        jid = str(item.get("id") or raw_item.get("_id") or item.get("requisitionId") or "").strip()
        url = str(item.get("absolute_url") or item.get("url") or "").strip()
        if not jid or not url:
            continue
        loc = item.get("primary_location") or item.get("location") or ""
        if isinstance(loc, dict):
            loc = loc.get("location") or loc.get("name") or ""
        jobs.append({
            "job_key": f"snap:{jid}",
            "source_job_id": jid,
            "company": route["company"],
            "company_key": route["company_key"],
            "title": str(item.get("title") or "").strip(),
            "location": str(loc).strip(),
            "url": url,
            "provider": "Official ATS",
            "updated_at": str(item.get("updated_at") or item.get("updatedAt") or ""),
            **_posting_text(_strip_html(item.get("description", ""))),
            "rating": route.get("rating"),
        })
    return jobs


PARSERS = {
    "greenhouse": _parse_greenhouse,
    "ashby": _parse_ashby,
    "lever": _parse_lever,
    "smartrecruiters": _parse_smartrecruiters,
    "workday": _parse_workday_page,
    "eightfold": _parse_eightfold_page,
    "oracle-hcm": _parse_oracle_hcm_page,
    "jane-street": _parse_janestreet,
    "snap": _parse_snap,
}


def _set_query_param(url, key, value):
    parsed = urllib.parse.urlsplit(url)
    pairs = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
    updated = [(k, v) for k, v in pairs if k != key]
    updated.append((key, str(value)))
    return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urllib.parse.urlencode(updated), parsed.fragment))


def _set_oracle_offset(url, offset, limit=25):
    if "offset=" in url:
        out = re.sub(r"offset=\d+", f"offset={offset}", url)
    else:
        out = re.sub(r"(finder=findReqs;[^&]+)", rf"\1,offset={offset}", url)
    if "limit=" not in out:
        out = re.sub(r"(finder=findReqs;[^&]+)", rf"\1,limit={limit}", out)
    return out


def _fetch_workday(route, *, timeout=15, seen_ids=None, max_pages=None):
    pages = int(max_pages or route.get("max_pages") or 2)
    limit = 20
    all_jobs = []
    seen_local = set()
    board_total = None
    for page in range(pages):
        body = {"appliedFacets": {}, "limit": limit, "offset": page * limit, "searchText": ""}
        payload = _http_json(route["api_url"], method="POST", body=body, timeout=timeout)
        if page == 0:
            board_total = payload.get("total")
        page_jobs = _parse_workday_page(route, payload)
        if not page_jobs:
            break
        page_new = 0
        for job in page_jobs:
            sid = job["source_job_id"]
            if sid in seen_local:
                continue
            seen_local.add(sid)
            all_jobs.append(job)
            if not seen_ids or sid not in seen_ids:
                page_new += 1
        if len(page_jobs) < limit:
            break
        if board_total is not None and (page + 1) * limit >= int(board_total):
            break
        # Early stop as soon as an entire newest-first page is already known
        if seen_ids and page_new == 0:
            break
    return all_jobs, board_total


def _fetch_eightfold(route, *, timeout=15, seen_ids=None, max_pages=None):
    pages = int(max_pages or route.get("max_pages") or 5)
    step = 10
    all_jobs = []
    seen_local = set()
    board_total = None
    for page in range(pages):
        page_url = _set_query_param(route["api_url"], "start", page * step)
        payload = _http_json(page_url, timeout=timeout)
        if page == 0:
            if isinstance(payload.get("data"), dict) and "count" in payload["data"]:
                board_total = payload["data"].get("count")
            elif "count" in payload:
                board_total = payload.get("count")
        page_jobs = _parse_eightfold_page(route, payload)
        if not page_jobs:
            break
        page_new = 0
        for job in page_jobs:
            sid = job["source_job_id"]
            if sid in seen_local:
                continue
            seen_local.add(sid)
            all_jobs.append(job)
            if not seen_ids or sid not in seen_ids:
                page_new += 1
        if len(page_jobs) < step:
            break
        if board_total is not None and (page + 1) * step >= int(board_total):
            break
        if seen_ids and page_new == 0:
            break
    return all_jobs, board_total


def _fetch_oracle_hcm(route, *, timeout=15, seen_ids=None, max_pages=None):
    pages = int(max_pages or route.get("max_pages") or 4)
    limit = 25
    all_jobs = []
    seen_local = set()
    board_total = None
    for page in range(pages):
        page_url = _set_oracle_offset(route["api_url"], page * limit, limit=limit)
        payload = _http_json(page_url, timeout=timeout)
        if page == 0:
            items = payload.get("items", [])
            if items and isinstance(items[0], dict):
                board_total = items[0].get("TotalJobsCount")
        page_jobs = _parse_oracle_hcm_page(route, payload)
        if not page_jobs:
            break
        page_new = 0
        for job in page_jobs:
            sid = job["source_job_id"]
            if sid in seen_local:
                continue
            seen_local.add(sid)
            all_jobs.append(job)
            if not seen_ids or sid not in seen_ids:
                page_new += 1
        if len(page_jobs) < limit:
            break
        if board_total is not None and (page + 1) * limit >= int(board_total):
            break
        if seen_ids and page_new == 0:
            break
    return all_jobs, board_total


def _fetch_smartrecruiters(route, *, timeout=15, seen_ids=None, max_pages=None):
    pages = int(max_pages or route.get("max_pages") or 5)
    limit = 100
    all_jobs = []
    seen_local = set()
    board_total = None
    for page in range(pages):
        page_url = _set_query_param(_set_query_param(route["api_url"], "limit", limit), "offset", page * limit)
        payload = _http_json(page_url, timeout=timeout)
        if page == 0:
            board_total = payload.get("totalFound")
        page_jobs = _parse_smartrecruiters(route, payload)
        if not page_jobs:
            break
        page_new = 0
        for job in page_jobs:
            sid = job["source_job_id"]
            if sid in seen_local:
                continue
            seen_local.add(sid)
            all_jobs.append(job)
            if not seen_ids or sid not in seen_ids:
                page_new += 1
        if len(page_jobs) < limit:
            break
        if board_total is not None and (page + 1) * limit >= int(board_total):
            break
        if seen_ids and page >= 1 and page_new == 0:
            break
    return all_jobs, board_total


def classify_failure(error_text, http_status=None):
    """Classify an ATS fetch failure into a recovery scenario."""
    if http_status == 429 or "429" in str(error_text):
        return "transient_rate_limit"
    if http_status in {404, 410} or "HTTP Error 404" in str(error_text) or "HTTP Error 410" in str(error_text):
        return "hard_not_found"
    if http_status in {400, 401, 403, 422} or any(f"HTTP Error {c}" in str(error_text) for c in (400, 401, 403, 422)):
        return "hard_rejected"
    if http_status in {500, 502, 503, 504} or any(k in str(error_text) for k in ("500", "502", "503", "504", "TimeoutError", "timed out", "URLError", "OSError")):
        return "transient_network"
    if any(k in str(error_text) for k in ("JSONDecodeError", "ValueError", "KeyError")):
        return "schema_drift"
    return "unknown_error"


def fetch_one_route(route, timeout=15, *, seen_ids=None, max_pages=None):
    started = time.monotonic()
    prov = route["provider"]
    try:
        board_total = None
        if prov == "workday":
            jobs, board_total = _fetch_workday(route, timeout=timeout, seen_ids=seen_ids, max_pages=max_pages)
        elif prov == "eightfold":
            jobs, board_total = _fetch_eightfold(route, timeout=timeout, seen_ids=seen_ids, max_pages=max_pages)
        elif prov == "oracle-hcm":
            jobs, board_total = _fetch_oracle_hcm(route, timeout=timeout, seen_ids=seen_ids, max_pages=max_pages)
        elif prov == "smartrecruiters":
            jobs, board_total = _fetch_smartrecruiters(route, timeout=timeout, seen_ids=seen_ids, max_pages=max_pages)
        else:
            payload = _http_json(route["api_url"], timeout=timeout)
            jobs = PARSERS[prov](route, payload)
            board_total = len(jobs)
        return {
            "company": route["company"],
            "company_key": route["company_key"],
            "provider": prov,
            "api_url": route["api_url"],
            "ok": True,
            "http_status": 200,
            "elapsed_ms": int((time.monotonic() - started) * 1000),
            "total_jobs": len(jobs),
            "board_total": board_total if board_total is not None else len(jobs),
            "jobs": jobs,
        }
    except (urllib.error.URLError, TimeoutError, ValueError, KeyError, OSError) as exc:
        http_status = exc.code if isinstance(exc, urllib.error.HTTPError) else None
        err_text = f"{type(exc).__name__}: {str(exc)[:180]}"
        throttle = {}
        if http_status == 429:
            bucket = _cooldown_bucket(route)
            with _SHARD_LOCK:
                until = _SHARD_COOLDOWN_UNTIL.get(bucket, 0)
            remaining = max(0, until - time.monotonic())
            deadline = vars(exc).get("retry_deadline")
            if deadline is None and exc.headers:
                delay = _retry_delay(exc.headers, 0)
                deadline = time.time() + delay if delay else None
            if remaining or deadline:
                deadline = max(time.time() + remaining, deadline or 0)
                # Protect timestamp conversion against an impossibly large server delay.
                deadline = min(deadline, 253402300799)
                throttle = dict(retry_at=datetime.fromtimestamp(deadline, timezone.utc).isoformat(),
                                deferred=exc.reason == "Provider cooldown pending")
        return {
            **throttle,
            "company": route["company"],
            "company_key": route["company_key"],
            "provider": prov,
            "api_url": route["api_url"],
            "ok": False,
            "http_status": http_status,
            "failure_class": classify_failure(err_text, http_status),
            "elapsed_ms": int((time.monotonic() - started) * 1000),
            "error": err_text,
            "total_jobs": 0,
            "board_total": 0,
            "jobs": [],
        }


def _merge_snapshot_ids(provider, prior_ids, live_ids):
    """Keep rolling union for windowed newest-first feeds so boundary wobble never false-triggers."""
    live_unique = list(dict.fromkeys(live_ids))
    if provider not in WINDOWED_PROVIDERS:
        return sorted(set(live_unique))
    live_set = set(live_unique)
    # Keep live window at front, followed by older remembered IDs, bounded to WINDOWED_HISTORY_CAP.
    merged = live_unique + [jid for jid in prior_ids if jid not in live_set]
    return merged[:WINDOWED_HISTORY_CAP]


def _fetch_cached(root, route, ttl, **kwargs):
    # Only stateless full inventories can be safely shared. Never cache a failure or empty parse.
    if not ttl or route["provider"] not in {"greenhouse", "ashby", "lever"}:
        return fetch_one_route(route, **kwargs)
    key = q.digest([2, route["company_key"], route["provider"], route["api_url"]])
    folder = root / "staging" / "board-cache"
    if folder.is_symlink() or folder.parent.is_symlink():
        raise q.ProtocolError("Unexpected cache symlink")
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = folder / (key + ".json.gz")
    if path.is_file() and not path.is_symlink():
        try:
            with gzip.open(path, "rt") as stream:
                data = json.load(stream)
            age = time.time() - data["fetched_at"]
            if (0 <= age < ttl * 60 and data["key"] == key and data["jobs"]
                    and data["jobs_digest"] == q.digest(data["jobs"])):
                jobs = [dict(j, company=route["company"], rating=route.get("rating")) for j in data["jobs"]]
                return dict(route, ok=True, jobs=jobs, http_status=200, elapsed_ms=0, cache_age_seconds=int(age),
                            total_jobs=len(jobs), board_total=len(jobs))
        except (ValueError, TypeError, KeyError, EOFError, OSError):
            pass  # Discard corrupt cache and obtain a live inventory.
    result = fetch_one_route(route, **kwargs)
    if result["ok"] and result["jobs"]:
        fd, tmp = tempfile.mkstemp(dir=folder)
        try:
            with os.fdopen(fd, "wb") as out:
                with gzip.GzipFile(fileobj=out, mode="wb", compresslevel=1) as stream:
                    stream.write(q.canonical({"key": key, "jobs": result["jobs"],
                                              "jobs_digest": q.digest(result["jobs"]), "fetched_at": time.time()}).encode())
            os.replace(tmp, path)
        finally:
            Path(tmp).unlink(missing_ok=True)
    return result


def _cooldown_bucket(route):
    bucket, _, _ = _rate_bucket(route["api_url"])
    return bucket or q.digest(route["api_url"])


def _save_cooldown(root, route, result):
    # A provider may throttle several boards at once. Keep the longest deadline across restarts.
    until = result.get("retry_at")
    if not until or result.get("deferred"):
        return
    with q.locked(root) as base:
        path = base / "board-cooldowns.json"
        if path.is_symlink():
            raise q.ProtocolError("Unexpected cooldown symlink")
        times = q.read(path) if path.exists() else {}
        bucket = _cooldown_bucket(route)
        if bucket not in times or q.timestamp(until) > q.timestamp(times[bucket]):
            times[bucket] = until
            q.atomic(path, times)


def _deferred(root, route):
    path = root / "state" / "board-cooldowns.json"
    if path.is_symlink():
        raise q.ProtocolError("Unexpected cooldown symlink")
    until = q.read(path).get(_cooldown_bucket(route)) if path.exists() else None
    if until and q.timestamp(until).timestamp() > time.time():
        return dict(route, ok=False, http_status=429, failure_class="transient_rate_limit",
                    elapsed_ms=0, error="Provider cooldown pending", deferred=True,
                    retry_at=until, jobs=[], total_jobs=0, board_total=0)
    return None


@contextmanager
def _progress_folder(root, run_id, lane):
    if run_id is None:
        yield None
        return
    if not isinstance(run_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", run_id):
        raise q.ProtocolError("Invalid ATS run ID")
    folder = root
    for part in ("staging", "board-progress", run_id, lane):
        folder = folder / part
        if folder.is_symlink():
            raise q.ProtocolError("Unexpected board progress symlink")
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Serialize only the same run and lane. Never hold the installation lock during network I/O.
    with open(folder / ".writer.lock", "a+", opener=lambda p, flags: os.open(p, flags | os.O_NOFOLLOW, 0o600)) as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise q.ProtocolError("This ATS run and lane already have a writer") from exc
        yield folder


class _Progress:
    """Publish immutable per-route diffs before touching shared snapshots."""
    def __init__(self, folder, run_id, lane, routes, options):
        self.folder = folder
        self.path = folder / "progress.json"
        self.contract = q.digest([1, run_id, lane, routes, options])
        self.index = dict(schema_version=1, run_id=run_id, lane=lane, contract=self.contract,
                          routes_total=len(routes), routes={})
        if self.path.is_symlink():
            raise q.ProtocolError("Unexpected board index symlink")
        if self.path.exists():
            prior = q.read(self.path)
            if prior.get("contract") != self.contract:
                raise q.ProtocolError("ATS run inputs changed. Choose a new run ID.")
            self.index["routes"] = {k: r for k, r in prior["routes"].items() if r["status"] == "ok"}

    def publish(self, status):
        self.index.update(status=status, routes_completed=len(self.index["routes"]), updated_at=q.now())
        q.atomic(self.path, self.index)

    def recover(self, route, snapshot):
        key = route["company_key"]
        entry = self.index["routes"].get(key)
        if not entry or entry["status"] != "ok":
            return None
        # Never use a filename supplied by a source or a corrupted checkpoint.
        digest = entry["digest"]
        if not re.fullmatch(r"[0-9a-f]{64}", digest) or entry["file"] != digest + ".json":
            raise q.ProtocolError("Invalid checkpoint reference")
        path = self.folder / entry["file"]
        if not path.is_file() or path.is_symlink():
            raise q.ProtocolError("Missing or unsafe checkpoint")
        record = q.read(path)
        res = record["result"]
        if (q.digest(record) != digest or record.get("contract") != self.contract
                or res.get("company_key") != key or not res["ok"] or not res["live_ids"]):
            raise q.ProtocolError("Mismatched route result")
        # A restart can happen before the snapshot commit or after it but before CLI output.
        if snapshot.get("board_receipt") == digest:
            if q.digest(snapshot["job_ids"]) != record["after_ids"]:
                raise q.ProtocolError("Recovered board history changed")
        elif record["before"] != q.digest(snapshot):
            raise q.ProtocolError("Cannot replay across a newer snapshot")
        if "cache_age_seconds" in res:
            age = max(0, time.time() - q.timestamp(record["checked_at"]).timestamp())
            res["cache_age_seconds"] += int(age)
        return dict(res, board_receipt=digest, recovered=True)

    def save(self, res, snapshot):
        key = res["company_key"]
        after = _merge_snapshot_ids(res["provider"], snapshot.get("job_ids", []), res["live_ids"])
        record = dict(contract=self.contract, checked_at=q.now(), result=res,
                      before=q.digest(snapshot), after_ids=q.digest(after))
        digest = q.digest(record)
        name = digest + ".json"
        q.atomic(self.folder / name, record)
        status = ("throttled" if res.get("retry_at") else "failed" if not res["ok"]
                  else "ok" if res["live_ids"] else "empty")
        self.index["routes"][key] = dict(company=res["company"], provider=res["provider"], status=status,
                                        file=name, digest=digest, retry_at=res.get("retry_at"))
        self.publish("running")
        res["board_receipt"] = digest


def _collect_route(root, route, cache_minutes, prior, timeout, max_pages):
    seen = set(prior.get("job_ids", ()))
    res = _deferred(root, route) or _fetch_cached(
        root, route, cache_minutes, timeout=timeout, seen_ids=seen, max_pages=max_pages)
    _save_cooldown(root, route, res)
    # Do not duplicate every historical posting in the progress spool.
    jobs = res.pop("jobs")
    res["live_ids"] = [job["source_job_id"] for job in jobs]
    res["new_jobs"] = [job for job in jobs if job["source_job_id"] not in seen]
    return res


def run_ats_diff(
    config_path_or_obj,
    sources_path,
    *,
    max_workers=10,
    timeout=15,
    update_snapshot=True,
    run_prefilter=True,
    snapshot_file=SNAPSHOT_FILE,
    health_file=HEALTH_FILE,
    max_pages=None,
    lane="all", cache_minutes=0, run_id=None,
):
    """Fetch all supported public ATS routes concurrently and emit only new/changed jobs."""
    config = load_config(config_path_or_obj) if isinstance(config_path_or_obj, (str, Path)) else config_path_or_obj
    root = Path(config["instance_root"])
    routes, fallback_companies = load_board_routes(sources_path)
    if lane not in ("all", "fast", "paced") or not 0 <= cache_minutes <= 180:
        raise q.ProtocolError("Invalid board lane or cache duration")
    if lane != "all":
        routes = [r for r in routes if (r["provider"] in {"workday", "eightfold"}) == (lane == "paced")]
        if lane == "paced":
            fallback_companies = []
    started = time.monotonic()

    for filename in (snapshot_file, health_file):
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,199}", filename):
            raise q.ProtocolError("Invalid board state filename")
    if snapshot_file == health_file or len({r["company_key"] for r in routes}) != len(routes):
        raise q.ProtocolError("Ambiguous ATS snapshot or company keys")
    with _progress_folder(root, run_id, lane) as folder:
        with q.locked(root) as base:
            snap_path = base / snapshot_file
            health_path = base / health_file
            if snap_path.is_symlink() or health_path.is_symlink():
                raise q.ProtocolError("Unexpected board state symlink")
            prior_lookup = q.read(snap_path)["boards"] if snap_path.exists() else {}
            prior_health = q.read(health_path)["boards"] if health_path.exists() else {}

        active_routes = []
        quarantined_skipped = []
        for route in routes:
            if prior_health.get(route["company_key"], {}).get("status") == "quarantined":
                quarantined_skipped.append(route["company"])
            else:
                active_routes.append(route)

        options = [snapshot_file, health_file, max_pages, update_snapshot]
        progress = _Progress(folder, run_id, lane, active_routes, options) if folder else None
        results = []
        pending = []
        for route in active_routes:
            prior = prior_lookup.get(route["company_key"], {})
            recovered = progress.recover(route, prior) if progress else None
            if recovered:
                results.append(recovered)
            else:
                pending.append(route)
        if progress:
            progress.publish("running")
        with ThreadPoolExecutor(max_workers=max(1, min(max_workers, 20))) as pool:
            futures = [pool.submit(_collect_route, root, route, cache_minutes,
                                   prior_lookup.get(route["company_key"], {}), timeout, max_pages)
                       for route in pending]
            for fut in as_completed(futures):
                result = fut.result()
                if progress:
                    progress.save(result, prior_lookup.get(result["company_key"], {}))
                results.append(result)
        results.sort(key=lambda r: r["company"].casefold())

        # Screen the raw diffs before advancing history. A failed screen must be safely replayable.
        new_jobs = [j for result in results for j in result["new_jobs"]]
        prefilter_summary = None
        candidates_for_llm = new_jobs
        if run_prefilter and new_jobs:
            pf = prefilter_candidates(config, new_jobs)
            prefilter_summary = {k: pf[k] for k in ("total", "kept_count", "rejected_count", "reasons")}
            candidates_for_llm = pf["keep_for_llm"]

        now_iso = q.now()
        with q.locked(root) as base:
            snapshots = q.read(snap_path) if snap_path.exists() else {"schema_version": 1, "boards": {}}
            health = q.read(health_path) if health_path.exists() else {"schema_version": 1, "boards": {}}
            prior_boards = snapshots.setdefault("boards", {})
            health_boards = health.setdefault("boards", {})
            # Other lanes may commit during collection. Only reject overlapping writers.
            for res in results:
                key = res["company_key"]
                if (prior_boards.get(key) != prior_lookup.get(key)
                        or health_boards.get(key) != prior_health.get(key)):
                    raise q.ProtocolError(f"Board state changed during fetch: {key}. Resume against current history.")

            failed_routes = []
            suspect_empty_routes = []
            repair_needed_routes = []
            ok_count = 0
            total_live = 0
            unchanged_skipped = 0

            for res in results:
                ck = res["company_key"]
                h = health_boards.setdefault(ck, {
                    "company": res["company"],
                    "provider": res["provider"],
                    "api_url": res["api_url"],
                    "status": "healthy",
                    "consecutive_failures": 0,
                    "consecutive_empty_parses": 0,
                    "repair_attempts": 0,
                })
                h["company"] = res["company"]
                h["provider"] = res["provider"]
                h["api_url"] = res["api_url"]

                if not res["ok"]:
                    fclass = res.get("failure_class") or classify_failure(res.get("error", ""), res.get("http_status"))
                    if not res.get("deferred"):
                        h["consecutive_failures"] = int(h.get("consecutive_failures", 0)) + 1
                    h["failure_class"] = fclass
                    h["last_error"] = res["error"]
                    if not res.get("deferred"):
                        h["last_http_status"] = res.get("http_status")
                        h["last_checked_at"] = now_iso
                    is_transient = fclass in {"transient_rate_limit", "transient_network"}
                    threshold = 3 if is_transient else 2
                    if res.get("retry_at"):
                        h["retry_at"] = res["retry_at"]
                    else:
                        h.pop("retry_at", None)
                    if h.get("status") != "quarantined":
                        if not res.get("deferred") and h["consecutive_failures"] >= threshold:
                            h["status"] = "needs_repair"
                            repair_needed_routes.append({
                                "company": res["company"], "company_key": ck, "provider": res["provider"],
                                "api_url": res["api_url"], "failure_class": fclass,
                                "consecutive_failures": h["consecutive_failures"], "error": res["error"],
                            })
                        else:
                            h["status"] = "transient_retry" if is_transient else "degraded_watching"
                    failed_routes.append({
                        "company": res["company"], "provider": res["provider"], "api_url": res["api_url"],
                        "failure_class": fclass, "consecutive_failures": h["consecutive_failures"],
                        "status": h["status"], "error": res["error"],
                        **({"retry_at": res["retry_at"], "deferred": res["deferred"]} if res.get("retry_at") else {}),
                    })
                    continue

                if (res.get("recovered") and prior_boards.get(ck, {}).get("board_receipt") == res["board_receipt"]
                        and h.get("board_receipt") == res["board_receipt"]):
                    ok_count += 1
                    total_live += len(res["live_ids"])
                    unchanged_skipped += len(res["live_ids"]) - len(res["new_jobs"])
                    continue
                h.pop("retry_at", None)
                # Never let a silent empty response erase a previously populated snapshot.
                prev_jobs = int(h.get("last_job_count") or len(prior_boards.get(ck, {}).get("job_ids", [])))
                if res["total_jobs"] == 0 and prev_jobs and not h.get("verified_empty_ok"):
                    h["consecutive_empty_parses"] = int(h.get("consecutive_empty_parses", 0)) + 1
                    h["consecutive_failures"] = int(h.get("consecutive_failures", 0)) + 1
                    h["failure_class"] = "suspect_empty_parse"
                    h["last_error"] = f"HTTP 200 parsed 0 jobs (previous count: {prev_jobs})"
                    h["last_checked_at"] = now_iso
                    if h["consecutive_empty_parses"] >= 2:
                        h["status"] = "needs_repair"
                        repair_needed_routes.append({
                            "company": res["company"], "company_key": ck, "provider": res["provider"],
                            "api_url": res["api_url"], "failure_class": "suspect_empty_parse",
                            "consecutive_failures": h["consecutive_failures"], "error": h["last_error"],
                        })
                    else:
                        h["status"] = "degraded_watching"
                    suspect_empty_routes.append({
                        "company": res["company"], "provider": res["provider"], "api_url": res["api_url"],
                        "previous_job_count": prev_jobs, "consecutive_empty_parses": h["consecutive_empty_parses"],
                    })
                    # Do NOT overwrite prior snapshot on a suspect empty parse!
                    continue

                ok_count += 1
                if progress:
                    h["board_receipt"] = res["board_receipt"]
                else:
                    h.pop("board_receipt", None)
                h["status"] = "healthy"
                h["consecutive_failures"] = 0
                h["consecutive_empty_parses"] = 0
                h["failure_class"] = None
                h["last_error"] = None
                h["last_http_status"] = 200
                h["last_checked_at"] = now_iso
                h["last_job_count"] = res["total_jobs"]
                h["board_total"] = res.get("board_total", res["total_jobs"])
                if res["total_jobs"] > 0:
                    h["verified_empty_ok"] = False

                prior_ids = prior_boards.get(ck, {}).get("job_ids", [])
                live_ids = res["live_ids"]
                total_live += len(live_ids)
                unchanged_skipped += len(live_ids) - len(res["new_jobs"])

                if update_snapshot:
                    prior_boards[ck] = {
                        "company": res["company"],
                        "provider": res["provider"],
                        "updated_at": now_iso,
                        **({"board_receipt": res["board_receipt"]} if progress else {}),
                        "job_ids": _merge_snapshot_ids(res["provider"], prior_ids, live_ids),
                    }

            if update_snapshot:
                snapshots["updated_at"] = now_iso
                q.atomic(snap_path, snapshots)
            health["updated_at"] = now_iso
            q.atomic(health_path, health)

        if progress:
            progress.publish("partial" if failed_routes or suspect_empty_routes or quarantined_skipped else "complete")

    return {
        "schema_version": 1,
        "checked_at": now_iso,
        "elapsed_seconds": round(time.monotonic() - started, 2),
        "lane": lane,
        "run_id": run_id,
        "routes_recovered": sum(bool(r.get("recovered")) for r in results),
        "retry_routes": [r for r in failed_routes if r.get("retry_at")],
        "details_required_count": sum(bool(j.get("needs_detail")) for j in candidates_for_llm),
        "cache_age_seconds": {r["company_key"]: r["cache_age_seconds"] for r in results if "cache_age_seconds" in r},
        "routes_attempted": len(active_routes),
        "routes_quarantined_skipped": len(quarantined_skipped),
        "routes_succeeded": ok_count,
        "routes_failed": len(failed_routes),
        "suspect_empty_routes_count": len(suspect_empty_routes),
        "repair_needed_count": len(repair_needed_routes),
        "fallback_only_companies_count": len(fallback_companies),
        "total_live_jobs_observed": total_live,
        "unchanged_jobs_skipped": unchanged_skipped,
        "new_jobs_detected": len(new_jobs),
        "prefilter_summary": prefilter_summary,
        "candidates_for_llm_count": len(candidates_for_llm),
        "failed_routes": failed_routes,
        "suspect_empty_routes": suspect_empty_routes,
        "repair_needed_routes": repair_needed_routes,
        "quarantined_skipped": quarantined_skipped,
        "fallback_only_companies": fallback_companies,
        "candidates_for_llm": candidates_for_llm,
    }
