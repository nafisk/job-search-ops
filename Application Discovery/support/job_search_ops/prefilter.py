"""Deterministic zero-token pre-filter before LLM job-description screening.

Conservative by design: drops only unambiguous hard exclusions (excluded
employers, forbidden seniority/non-SWE titles, clearly non-US locations, and
unambiguous 5+ year mandatory minimums without a lower branch) and forwards all
borderline, range, or unstated-year postings to LLM review.
"""
from __future__ import annotations

import json
from pathlib import Path
import re

from .config import load_config


EXTRA_EXCLUDED_TITLES = (
    "vp",
    "vice president",
    "head of",
    "chief",
    "intern",
    "internship",
    "co-op",
    "coop",
    "distinguished",
    "fellow",
)

NON_ENG_TITLE_PATTERNS = tuple(
    re.compile(p, re.IGNORECASE)
    for p in (
        r"\baccount executive\b",
        r"\bsales representative\b",
        r"\bsales engineer\b",
        r"\bsolutions consultant\b",
        r"\bcustomer success\b",
        r"\btechnical recruiter\b",
        r"\brecruiter\b",
        r"\btalent acquisition\b",
        r"\bproduct designer\b",
        r"\bux designer\b",
        r"\bui/ux\b",
        r"\bgraphic designer\b",
        r"\blegal counsel\b",
        r"\bparalegal\b",
        r"\baccountant\b",
        r"\bmarketing\b",
        r"\bhuman resources\b",
        r"\bpeople partner\b",
        r"\boffice manager\b",
        r"\bexecutive assistant\b",
        r"\bnurse\b",
        r"\bphysician\b",
        # Exact occupations only. Do not discard software work on retail or logistics products.
        r"^(?:target security specialist|retail sales associate|(?:online )?grocery (?:pick[- ]?up )?clerk|car detailer|jewelry[/ ]sales specialist|truck driver(?: - cdl class [ab](?: - penske logistics)?)?)$",
        # Narrow anchored frontline/retail/warehouse occupations
        r"^(?:(?:seasonal|hourly|full[- ]?time|part[- ]?time|temporary|temp)\s+)*(?:retail associate|warehouse worker|package handler|cashier|delivery driver|store associate|fulfillment associate|stock clerk|grocery clerk|forklift operator)\b",
    )
)

US_LOCATION_SIGNALS = re.compile(
    r"\b(?:united states|u\.s\.a?\.?|us\b|new york|nyc|ny\b|manhattan|brooklyn|jersey city|"
    r"hoboken|california|san francisco|seattle|austin|boston|chicago|remote\s*[-–(]*\s*us|"
    r"us\s*[-–(]*\s*remote|remote,\s*united states|americas|north america)\b",
    re.IGNORECASE,
)

NON_US_LOCATION_SIGNALS = re.compile(
    r"\b(?:london|united kingdom|uk\b|england|manchester|edinburgh|toronto|vancouver|"
    r"montreal|ottawa|canada|berlin|munich|hamburg|germany|paris|france|dublin|ireland|"
    r"amsterdam|netherlands|india|bengaluru|bangalore|hyderabad|mumbai|pune|delhi|gurgaon|"
    r"noida|chennai|singapore|sydney|melbourne|australia|tokyo|japan|tel aviv|israel|"
    r"warsaw|krakow|poland|madrid|barcelona|spain|sao paulo|brazil|mexico city|mexico|"
    r"zurich|switzerland|stockholm|sweden|prague|czech|bucharest|romania|lisbon|portugal|"
    r"emea|apac|latam)\b",
    re.IGNORECASE,
)

# High-confidence 5+ year mandatory floor (never matches ranges like "2-5" or "3 to 6")
HIGH_YEARS_PATTERN = re.compile(
    r"(?:minimum(?:\s+of)?|at\s+least|requires?)\s+(\d{1,2})\+?\s*(?:years?|yrs?)\b|"
    r"(?<![\d\-–/])(\d{1,2})\+\s*(?:years?|yrs?)\s+of\s+(?:professional|industry|software|engineering|work|hands-on|relevant)",
    re.IGNORECASE,
)
LOW_RANGE_PATTERN = re.compile(
    r"(?<![\d])([0-3])\s*(?:-|–|to)\s*\d{1,2}\s*(?:years?|yrs?)\b|"
    r"(?<![\d])([0-2])\+\s*(?:years?|yrs?)\b",
    re.IGNORECASE,
)


def _normalize_employer_patterns(excluded_employers):
    patterns = []
    saw_amazon = False
    for raw in excluded_employers:
        clean = raw.strip()
        if not clean:
            continue
        low = clean.lower()
        if "amazon" in low or low == "aws":
            saw_amazon = True
        if "amazon-owned" in low:
            continue
        patterns.append(re.compile(r"\b" + re.escape(clean) + r"\b", re.IGNORECASE))
    if saw_amazon:
        patterns.append(re.compile(r"\bamazon web services\b", re.IGNORECASE))
    return patterns


def _is_us_only_scope(config):
    locs = (config.get("_profile") or {}).get("locations") or {}
    countries = [str(c).strip().lower() for c in locs.get("remote_countries", ()) if str(c).strip()]
    residency = str(locs.get("residency_region") or "").strip().lower()
    if countries and all(c in {"united states", "us", "usa", "u.s.", "u.s.a."} for c in countries):
        return True
    return "united states" in residency and not countries


def _normalize_title_patterns(config):
    terms = set(EXTRA_EXCLUDED_TITLES)
    admission = config.get("tracker_admission") or {}
    for t in admission.get("excluded_levels", ()):
        terms.add(t.strip().lower())
    for t in config["_profile"]["role_policy"].get("excluded_levels", ()):
        terms.add(t.strip().lower())
    return [re.compile(r"\b" + re.escape(t) + r"\.?\b", re.IGNORECASE) for t in sorted(terms) if t]


def read_candidates(path_or_data):
    if isinstance(path_or_data, (list, dict)):
        data = path_or_data
    else:
        raw = Path(path_or_data).read_text(encoding="utf-8").strip()
        if not raw:
            return []
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return [json.loads(line) for line in raw.splitlines() if line.strip()]
    if isinstance(data, dict):
        for key in ("jobs", "candidates", "postings", "items", "needs_processing"):
            if isinstance(data.get(key), list):
                return data[key]
        return []
    return list(data)


def evaluate_candidate(candidate, *, employer_patterns, title_patterns, active_cooloffs=None, high_years_cutoff=5, us_only_scope=True):
    company = str(candidate.get("company") or "").strip()
    title = str(candidate.get("title") or "").strip()
    location = str(candidate.get("location") or "").strip()
    description = str(candidate.get("description") or candidate.get("requirements") or "").strip()

    for pat in employer_patterns:
        if company and pat.search(company):
            return False, "excluded_employer", f"Employer matches excluded policy: {company}"

    if active_cooloffs and company:
        from .applied_cache import norm_company
        hit = active_cooloffs.get(norm_company(company))
        if hit:
            stage = f" after {hit['stage']}" if hit.get("stage") else ""
            return False, "company_cooloff", f"Company cooloff active until {hit['cooloff_until']} (rejected {hit['rejected_date']}{stage})"

    for pat in title_patterns:
        if title and pat.search(title):
            return False, "excluded_title", f"Title matches excluded level term: {pat.pattern}"

    for pat in NON_ENG_TITLE_PATTERNS:
        if title and pat.search(title):
            return False, "excluded_duties", f"Title matches non-target function: {title}"

    if us_only_scope and location and NON_US_LOCATION_SIGNALS.search(location) and not US_LOCATION_SIGNALS.search(location):
        return False, "excluded_location", f"Location is outside US scope: {location}"

    if description and not LOW_RANGE_PATTERN.search(description):
        matches = []
        for m in HIGH_YEARS_PATTERN.finditer(description):
            val = m.group(1) or m.group(2)
            if val and int(val) >= high_years_cutoff:
                matches.append(int(val))
        if matches and min(matches) >= high_years_cutoff:
            # Guard against "or equivalent" / PhD+MS alternate branches that need human/LLM judgment
            if not re.search(r"\b(?:or\s+equivalent|0\s*-\s*\d|new\s+grad|entry[- ]level)\b", description, re.IGNORECASE):
                return False, "excluded_years", f"Unambiguous mandatory minimum >= {min(matches)} years"

    return True, "keep", ""


def prefilter_candidates(config_path_or_obj, candidates_input, *, as_of=None):
    from .cooloff import active_cooloff_map
    config = load_config(config_path_or_obj) if isinstance(config_path_or_obj, (str, Path)) else config_path_or_obj
    candidates = read_candidates(candidates_input)
    employer_patterns = _normalize_employer_patterns(config["_profile"]["role_policy"].get("excluded_employers", ()))
    title_patterns = _normalize_title_patterns(config)
    active_cooloffs = active_cooloff_map(config["instance_root"], as_of=as_of)
    exp_cfg = (config["_profile"].get("role_policy") or {}).get("experience") or {}
    max_req = exp_cfg.get("max_required_years")
    high_years_cutoff = max(5, int(max_req) + 3) if isinstance(max_req, (int, float)) else 5
    us_only_scope = _is_us_only_scope(config)

    kept = []
    rejected = []
    reason_counts = {}
    for item in candidates:
        ok, code, detail = evaluate_candidate(
            item,
            employer_patterns=employer_patterns,
            title_patterns=title_patterns,
            active_cooloffs=active_cooloffs,
            high_years_cutoff=high_years_cutoff,
            us_only_scope=us_only_scope,
        )
        if ok:
            kept.append(item)
        else:
            reason_counts[code] = reason_counts.get(code, 0) + 1
            rejected.append({
                "job_key": item.get("job_key") or item.get("posting_id") or item.get("id"),
                "company": item.get("company", ""),
                "title": item.get("title", ""),
                "location": item.get("location", ""),
                "url": item.get("url", ""),
                "decision": code,
                "reason": detail,
            })

    return {
        "schema_version": 1,
        "policy_version": config["_profile"]["role_policy"]["version"],
        "total": len(candidates),
        "kept_count": len(kept),
        "rejected_count": len(rejected),
        "rejection_rate": round(len(rejected) / len(candidates), 4) if candidates else 0.0,
        "reasons": reason_counts,
        "keep_for_llm": kept,
        "rejected": rejected,
    }
