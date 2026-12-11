"""Reusable packet precheck, prioritized brief renderer/verifier, and metrics logger."""
from __future__ import annotations

import datetime as dt
from email.utils import getaddresses
import hashlib
import html
from html.parser import HTMLParser
import json
import os
from pathlib import Path
from zoneinfo import ZoneInfo
import re

from . import queue as q
from .config import load_config


SOURCE_HEADINGS = (
    ("email", "Gmail alerts"),
    ("blind", "Blind company research"),
    ("linkedin", "LinkedIn Jobs"),
    ("careers_dataset", "Top Tech Careers"),
    ("portal", "Referral portals"),
)
SOURCE_ORDER = {key: idx for idx, (key, _) in enumerate(SOURCE_HEADINGS)}
SOURCE_LABEL = dict(SOURCE_HEADINGS)

AI_BACKEND_BOOST = re.compile(r"\b(?:applied\s+ai|ai\s+engineer|llm|ml\s+engineer|machine\s+learning|backend|back-end|distributed|platform|infrastructure)\b", re.IGNORECASE)


def _ordinal(day):
    if 11 <= (day % 100) <= 13:
        return f"{day}th"
    return f"{day}" + {1: "st", 2: "nd", 3: "rd"}.get(day % 10, "th")


def packet_precheck(root, packet_path):
    """Read-only validation of a staged packet against schema + approved-policies.json."""
    pkt = q.validate_packet(packet_path)
    base = Path(root).expanduser().resolve() / "state"
    policy = q.validate_policy(base, pkt)
    for job in pkt["jobs"]:
        host = q.urlsplit(job["url"]).hostname.rstrip(".")
        if host in {"api.ashbyhq.com", "api.lever.co", "boards-api.greenhouse.io"}:
            raise q.ProtocolError("Choose the public job page as the canonical posting URL and retain the API link as evidence")
    return {
        "schema_version": 1,
        "valid": True,
        "packet_id": pkt["packet_id"],
        "source": pkt["source"],
        "policy_id": policy["id"],
        "policy_version": policy["version"],
        "jobs_count": len(pkt["jobs"]),
        "coverage_count": len(pkt.get("coverage", [])),
    }


def _priority_key(role):
    has_ref = 0 if role.get("referral_available") else 1
    fresh = 0 if role.get("is_fresh_24h") else 1
    fit_boost = 0 if AI_BACKEND_BOOST.search(str(role.get("title", ""))) else 1
    return (has_ref, fresh, fit_boost, str(role.get("company", "")).casefold(), str(role.get("title", "")).casefold())


def _format_long_date(iso_date_str):
    d = dt.date.fromisoformat(str(iso_date_str)[:10])
    return f"{d.strftime('%B')} {d.day}, {d.year}"


def _format_role_item(role):
    """Build identical chat Markdown, plain-text, and HTML list strings for one role."""
    company = role["company"]
    title = role["title"]
    url_val = role["url"]
    has_ref = bool(role.get("referral_available", False))
    has_prior = bool(role.get("possible_prior_application") or role.get("prior_preparation"))
    label = ("[Prior preparation — review before opening]" if role.get("prior_preparation")
             else "[Possible prior application — check Gmail]")
    badges = (" [Referral available]" if has_ref else "") + (" " + label if has_prior else "")
    md_line = f"- {company} · [{title}](<{url_val}>){badges}"
    plain_line = f"- {company} · {title}{badges} ({url_val})"
    esc_b = ""
    if has_ref:
        esc_b += " <span>[Referral available]</span>"
    if has_prior:
        esc_b += f" <span>{label}</span>"
    html_line = f'<li>{html.escape(company)} &middot; <a href="{html.escape(url_val, quote=True)}">{html.escape(title)}</a>{esc_b}</li>'
    return md_line, plain_line, html_line


def _extract_job_link(raw_link):
    raw = str(raw_link or "")
    m = re.search(r'"(https?://[^"]+)"', raw)
    return m.group(1) if m else (raw if raw.startswith("http") else "")


def current_inventory(config, roles):
    """Reapply current title, reviewed level, employer and verified closure rules without editing history."""
    from .prefilter import _normalize_employer_patterns, _normalize_title_patterns
    titles = _normalize_title_patterns(config)
    employers = _normalize_employer_patterns(config["_profile"]["role_policy"].get("excluded_employers", []))
    path = Path(config["instance_root"]) / "state/freshness.json"
    checks = q.read(path) if path.exists() else {}
    for role in roles:
        url = role.get("posting_url") or role.get("url")
        if checks.get(url, {}).get("status") in {"closed", "mismatch", "review"}:
            continue
        if any(p.search(role.get("company") or "") for p in employers):
            continue
        if any(p.search(role.get(k) or "") for p in titles for k in ("title", "level")):
            continue
        yield role


def _filter_roles_for_brief(root, roles, *, as_of=None, blocklist_path=None, filter_applied=True):
    """Drop verified applied/skipped/cooloff roles and tag ambiguous prior applications."""
    from . import applied_cache, cooloff

    if not roles:
        return [], 0, 0

    candidates = []
    for idx, role in enumerate(roles):
        url_val = str(role.get("url") or role.get("posting_url") or "").strip()
        if not url_val:
            continue
        jk = str(role.get("job_key") or role.get("canonical_job_key") or f"__brief_{idx}").strip()
        cand = {
            "company": str(role.get("company") or "").strip(),
            "title": str(role.get("title") or "").strip(),
            "url": url_val,
            "job_key": jk,
            "source_job_id": str(role.get("source_job_id") or role.get("posting_id") or "").strip(),
            "source": str(role.get("source") or "email").strip().lower(),
            "referral_available": bool(role.get("referral_available", False)),
            "is_fresh_24h": bool(role.get("is_fresh_24h", False)),
            "first_seen": str(role.get("first_seen") or "").strip(),
            "possible_prior_application": bool(role.get("possible_prior_application", False)),
            "prior_preparation": bool(role.get("prior_preparation", False)),
            "aliases": role.get("aliases", []),
            "application_url": role.get("application_url", ""),
            "direct_apply_url": role.get("direct_apply_url", ""),
            "_synth_key": jk,
        }
        candidates.append(cand)

    if not filter_applied:
        for c in candidates:
            c.pop("_synth_key", None)
        return candidates, 0, 0

    active_cooloffs = cooloff.active_cooloff_map(root, as_of=as_of, blocklist_path=blocklist_path)
    ac = applied_cache.check_applied(root, candidates)
    verified_keys = {x.get("job_key") for x in ac["verified_applied"] if x.get("job_key")}
    prepared_keys = {p["candidate"].get("job_key") for p in ac["possible_prior_application"]
                     if p.get("match_kind") == "prior_preparation_review"}
    possible_keys = {
        p["candidate"].get("job_key")
        for p in ac["possible_prior_application"]
        if isinstance(p.get("candidate"), dict) and p["candidate"].get("job_key")
    }

    kept = []
    suppressed_applied = 0
    suppressed_cooloff = 0
    for cand in candidates:
        skey = cand.pop("_synth_key")
        if skey in verified_keys:
            suppressed_applied += 1
            continue
        if active_cooloffs.get(applied_cache.norm_company(cand["company"])):
            suppressed_cooloff += 1
            continue
        if skey in possible_keys:
            cand["possible_prior_application"] = True
            cand["prior_preparation"] = skey in prepared_keys
        kept.append(cand)
    return kept, suppressed_applied, suppressed_cooloff


def date_of(value):
    try:
        if str(value).replace(".", "", 1).isdigit():
            return dt.date(1899, 12, 30) + dt.timedelta(days=int(float(value)))
        return dt.date.fromisoformat(str(value)[:10])
    except (ValueError, OverflowError):
        return None


def _backlog_sort_key(role):
    has_ref = 0 if role.get("referral_available") else 1
    first_seen = date_of(role.get("first_seen"))
    ord_day = -first_seen.toordinal() if first_seen else 0
    return (has_ref, ord_day, str(role.get("company", "")).casefold(), str(role.get("title", "")).casefold())


def _load_unapplied_backlog(config, *, exclude_urls, exclude_keys, as_of=None, blocklist_path=None):
    """Load remaining unapplied `New` rows from Job Tracker.xlsx outside today's brief."""
    from . import applied_cache, local_excel, setup

    tracker = config.get("tracker") or {}
    if tracker.get("provider") != "local_xlsx" or not tracker.get("path"):
        return [], 0, 0
    wb_path = Path(tracker["path"])
    if not wb_path.is_file():
        return [], 0, 0

    wb_id = setup.runtime_profile(config)["trackers"]["jobs"]["workbook_id"]
    snap = local_excel.inspect_workbook(str(wb_path), wb_id)
    raw_backlog = []
    for _, row in snap.rows("Jobs"):
        status = str(row.get("Application Status") or "New").strip().casefold()
        if status != "new":
            continue
        url_val = _extract_job_link(row.get("Job Link"))
        if not url_val:
            continue
        jk = str(row.get("Job Key") or "").strip()
        if jk and jk in exclude_keys:
            continue
        variants = set(applied_cache._url_variants(url_val))
        if variants & exclude_urls:
            continue
        ref = str(row.get("Referral") or "").strip().casefold()
        li_m = re.search(r"linkedin\.com/jobs/view/(\d+)", url_val, re.IGNORECASE)
        raw_backlog.append({
            "level": str(row.get("Level") or ""),
            "company": str(row.get("Company") or "").strip(),
            "title": str(row.get("Title") or "").strip(),
            "url": url_val,
            "job_key": jk,
            "source_job_id": li_m.group(1) if li_m else "",
            "source": str(row.get("Source") or "workbook").strip().lower(),
            "first_seen": str(row.get("First Seen") or "").strip(),
            "referral_available": ref in {"yes", "available", "true"},
        })

    kept, sup_app, sup_cool = _filter_roles_for_brief(
        config["instance_root"],
        list(current_inventory(config, raw_backlog)),
        as_of=as_of,
        blocklist_path=blocklist_path,
        filter_applied=True,
    )
    kept.sort(key=_backlog_sort_key)
    cleaned = [
        {
            "company": r["company"],
            "title": r["title"],
            "url": r["url"],
            "referral_available": r["referral_available"],
            "possible_prior_application": r["possible_prior_application"],
            "prior_preparation": r["prior_preparation"],
            "first_seen": r.get("first_seen", ""),
            "source": r["source"],
        }
        for r in kept
    ]
    return cleaned, sup_app, sup_cool


def _default_filters_from_config(config):
    profile = config.get("_profile") or {}
    role_policy = profile.get("role_policy") or {}
    locs = profile.get("locations") or {}
    admission = config.get("tracker_admission") or {}
    blind = config.get("blind_policy") or {}

    families = ", ".join(role_policy.get("families") or ["target engineering"])
    preferred = ", ".join(role_policy.get("preferred_levels") or [])
    excluded = ", ".join(admission.get("excluded_levels") or role_policy.get("excluded_levels") or [])
    line1 = f"Target roles: {families}."
    if preferred:
        line1 += f" Preferred levels: {preferred}."
    if excluded:
        line1 += f" Excluded from saves: {excluded}."

    onsite = ", ".join(locs.get("onsite_regions") or [])
    remote = ", ".join(locs.get("remote_countries") or [])
    residency = str(locs.get("residency_region") or "").strip()
    loc_parts = []
    if onsite:
        loc_parts.append(f"{onsite} onsite or hybrid")
    if remote:
        loc_parts.append(f"{remote} remote" + (f" allowing {residency} residency" if residency else ""))
    line2 = (", or ".join(loc_parts) + ".") if loc_parts else "Configured target locations."

    max_years = (role_policy.get("experience") or {}).get("max_required_years")
    allow_unstated = admission.get("allow_unstated_years", True)
    min_rating = blind.get("min_rating")
    exp_parts = []
    if max_years is not None:
        exp_parts.append(f"{max_years} years or less when a minimum is stated.")
    if allow_unstated:
        exp_parts.append("Fully reviewed postings can leave years unstated.")
    if min_rating is not None and config.get("modules", {}).get("blind"):
        exp_parts.append(f"Blind companies rated {min_rating} or higher.")
    line3 = " ".join(exp_parts) or "Configured experience and quality thresholds."
    return [line1, line2, line3]


def render_brief(config_path_or_obj, run_date_str, input_path, out_dir, *, operational_note=None, include_unapplied_backlog=False, blocklist_path=None, filter_applied=True, standup=False):
    """Render identical prioritized chat markdown, plain-text, and HTML email bodies."""
    from . import applied_cache
    from .cooloff import newly_expired_cooloffs

    config = load_config(config_path_or_obj) if isinstance(config_path_or_obj, (str, Path)) else config_path_or_obj
    root = config["instance_root"]
    payload = q.read(input_path)
    roles = payload.get("roles", payload.get("jobs", [])) if isinstance(payload, dict) else list(payload)
    filters = (payload.get("filters") if isinstance(payload, dict) else None) or _default_filters_from_config(config)
    note = operational_note if operational_note is not None else (payload.get("operational_note") if isinstance(payload, dict) else None)
    if isinstance(payload, dict) and "cooloff_releases" in payload:
        cooloff_releases = list(payload["cooloff_releases"] or [])
    else:
        cooloff_releases = newly_expired_cooloffs(root, as_of=run_date_str)["newly_expired"]

    run_date = dt.date.fromisoformat(run_date_str)
    heading_date = f"{run_date.strftime('%B')} {run_date.day}, {run_date.year}"
    subject = f"Job Search {run_date.strftime('%B')} {_ordinal(run_date.day)}"

    # Final safety check against applied/skipped history and active cooloffs/blocklists
    filtered_roles, suppressed_applied, suppressed_cooloff = _filter_roles_for_brief(
        root,
        list(current_inventory(config, roles)),
        as_of=run_date_str,
        blocklist_path=blocklist_path,
        filter_applied=filter_applied,
    )

    # Deduplicate by normalized URL across sources, preserving primary source order
    seen_urls = set()
    kept_url_variants = set()
    kept_keys = set()
    grouped = {}
    for role in filtered_roles:
        url_val = role["url"]
        variants = set(applied_cache._url_variants(url_val)) or {url_val}
        if variants & seen_urls:
            continue
        seen_urls.update(variants)
        kept_url_variants.update(variants)
        if role.get("job_key") and not str(role["job_key"]).startswith("__brief_"):
            kept_keys.add(role["job_key"])
        src = role["source"]
        grouped.setdefault(src, []).append({
            "company": role["company"],
            "title": role["title"],
            "url": url_val,
            "referral_available": bool(role.get("referral_available", False)),
            "is_fresh_24h": bool(role.get("is_fresh_24h", False)),
            "possible_prior_application": bool(role.get("possible_prior_application", False)),
            "prior_preparation": bool(role.get("prior_preparation", False)),
            "source": src,
        })

    ordered_groups = []
    for src in sorted(grouped.keys(), key=lambda s: (SOURCE_ORDER.get(s, 99), s)):
        sorted_roles = sorted(grouped[src], key=_priority_key)
        ordered_groups.append({
            "source": src,
            "heading": SOURCE_LABEL.get(src, src.replace("_", " ").title()),
            "roles": sorted_roles,
        })

    # Optional still-unapplied backlog from prior days
    raw_backlog_override = (payload.get("backlog_roles") if isinstance(payload, dict) and "backlog_roles" in payload else (payload.get("unapplied_backlog") if isinstance(payload, dict) else None))
    backlog_roles = []
    if raw_backlog_override is not None:
        filtered_backlog, b_app, b_cool = _filter_roles_for_brief(
            root,
            list(current_inventory(config, raw_backlog_override or [])),
            as_of=run_date_str,
            blocklist_path=blocklist_path,
            filter_applied=filter_applied,
        )
        suppressed_applied += b_app
        suppressed_cooloff += b_cool
        deduped_backlog = []
        seen_backlog = set(kept_url_variants)
        for item in filtered_backlog:
            url_val = item["url"]
            variants = set(applied_cache._url_variants(url_val)) or {url_val}
            if variants & seen_backlog:
                continue
            jk = item.get("job_key") or ""
            if jk and not str(jk).startswith("__brief_") and jk in kept_keys:
                continue
            seen_backlog.update(variants)
            deduped_backlog.append({
                "company": item["company"],
                "title": item["title"],
                "url": url_val,
                "referral_available": bool(item.get("referral_available", False)),
                "possible_prior_application": bool(item.get("possible_prior_application", False)),
                "prior_preparation": bool(item.get("prior_preparation", False)),
                "first_seen": item.get("first_seen", ""),
                "source": item["source"],
            })
        deduped_backlog.sort(key=_backlog_sort_key)
        backlog_roles = deduped_backlog
    elif include_unapplied_backlog:
        backlog_roles, b_app, b_cool = _load_unapplied_backlog(
            config,
            exclude_urls=kept_url_variants,
            exclude_keys=kept_keys,
            as_of=run_date_str,
            blocklist_path=blocklist_path,
        )
        suppressed_applied += b_app
        suppressed_cooloff += b_cool

    # Build Markdown (chat), Plain Text (email), and HTML (email)
    md_lines = [f"## {heading_date}", "", "Filters:", ""]
    plain_lines = ["Filters:", ""]
    html_filters = []
    for f in filters:
        md_lines.append(f"- {f}")
        plain_lines.append(f"- {f}")
        html_filters.append(f"<li>{html.escape(f)}</li>")

    html_sections = []
    for grp in ordered_groups:
        md_lines.extend(["", f"**{grp['heading']}**", ""])
        plain_lines.extend(["", grp["heading"], ""])
        lis = []
        for r in grp["roles"]:
            md_l, pl_l, ht_l = _format_role_item(r)
            md_lines.append(md_l)
            plain_lines.append(pl_l)
            lis.append(ht_l)
        html_sections.append(f"<p><strong>{html.escape(grp['heading'])}</strong></p>\n<ul>\n" + "\n".join(lis) + "\n</ul>")

    if backlog_roles:
        b_heading = "Still unapplied from previous days"
        md_lines.extend(["", f"**{b_heading}**", ""])
        plain_lines.extend(["", b_heading, ""])
        b_lis = []
        for r in backlog_roles:
            md_l, pl_l, ht_l = _format_role_item(r)
            md_lines.append(md_l)
            plain_lines.append(pl_l)
            b_lis.append(ht_l)
        html_sections.append(f"<p><strong>{html.escape(b_heading)}</strong></p>\n<ul>\n" + "\n".join(b_lis) + "\n</ul>")

    if cooloff_releases:
        heading = "Cooloff ended — eligible to reapply"
        md_lines.extend(["", f"**{heading}**", ""])
        plain_lines.extend(["", heading, ""])
        c_lis = []
        for rel in cooloff_releases:
            comp = str(rel["company"]).strip()
            months = int(rel.get("cooloff_months", 6))
            ended_str = _format_long_date(rel["cooloff_until"])
            line = f"{comp} ({months}-month cooloff ended {ended_str})"
            md_lines.append(f"- {line}")
            plain_lines.append(f"- {line}")
            c_lis.append(f"<li>{html.escape(line)}</li>")
        html_sections.append(f"<p><strong>{html.escape(heading)}</strong></p>\n<ul>\n" + "\n".join(c_lis) + "\n</ul>")

    # Private operational notes are chat-only. Only approved public hold labels
    # are rendered in all formats. No free-form diagnostics go to email.
    if note:
        md_lines.extend(["", note.strip()])

    if standup:
        from . import monitor
        telemetry = monitor.collect(config, run_date)
        lines = monitor.standup(telemetry, sum(len(g["roles"]) for g in ordered_groups), len(backlog_roles))
        md_lines.extend(["", "  \n".join(lines)])
        plain_lines.extend(["", "\n".join(lines)])
        html_sections.append(_standup_html(lines))

    chat_md = "\n".join(md_lines) + "\n"
    plain_txt = "\n".join(plain_lines) + "\n"
    email_html = (
        '<div style="font-family:Arial,sans-serif;font-size:15px;line-height:1.55">\n'
        "  <p><strong>Filters:</strong></p>\n"
        "  <ul>\n    " + "\n    ".join(html_filters) + "\n  </ul>\n"
        "  " + "\n  ".join(html_sections) + "\n"
        "</div>\n"
    )

    out = Path(out_dir)
    out.mkdir(mode=0o700, parents=True, exist_ok=True)
    snapshot = {
        "schema_version": 1,
        "run_date": run_date_str,
        "heading": f"## {heading_date}",
        "subject": subject,
        "filters": filters,
        "groups": ordered_groups,
        "backlog_roles": backlog_roles,
        "backlog_count": len(backlog_roles),
        "cooloff_releases": cooloff_releases,
        "suppressed_applied_count": suppressed_applied,
        "suppressed_cooloff_count": suppressed_cooloff,
        "total_roles": sum(len(g["roles"]) for g in ordered_groups),
    }

    def write_private(path, text):
        path.write_text(text, encoding="utf-8")
        os.chmod(path, 0o600)

    if standup:
        snapshot["standup"] = lines
    q.atomic(out / "public-snapshot.json", snapshot)
    snap_sha = hashlib.sha256((out / "public-snapshot.json").read_bytes()).hexdigest()
    write_private(out / "chat-report.md", chat_md)
    write_private(out / "email.txt", plain_txt)
    write_private(out / "email.html", email_html)
    subject_info = {"subject": subject, "run_date": run_date_str, "snapshot_sha256": snap_sha}
    if standup:
        subject_info["file_sha256"] = {name: hashlib.sha256(body.encode()).hexdigest()
                                       for name, body in zip(BODY_FILES.values(), (chat_md, plain_txt, email_html))}
    q.atomic(out / "report-subject.json", subject_info)

    return {
        "schema_version": 1,
        "subject": subject,
        "total_roles": snapshot["total_roles"],
        "backlog_count": snapshot["backlog_count"],
        "suppressed_applied_count": suppressed_applied,
        "suppressed_cooloff_count": suppressed_cooloff,
        "snapshot_sha256": snap_sha,
        "files": {
            "snapshot": str(out / "public-snapshot.json"),
            "chat_md": str(out / "chat-report.md"),
            "email_txt": str(out / "email.txt"),
            "email_html": str(out / "email.html"),
            "subject_json": str(out / "report-subject.json"),
        },
    }


class _HTMLAnchorCheck(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.hrefs = []
        self.visible = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            href = dict(attrs).get("href")
            if href:
                self.hrefs.append(href)

    def handle_data(self, data):
        if data.strip():
            self.visible.append(data.strip())


BODY_FILES = {"text/markdown": "chat-report.md", "text/plain": "email.txt", "text/html": "email.html"}
ROLE_FLAGS = ("referral_available", "prior_preparation", "possible_prior_application")


def _standup_html(lines):
    return ('<p style="border-top:1px solid #e7e5e0;padding-top:10px;color:#235438">'
            + "<br>".join(html.escape(line) for line in lines) + "</p>")


def _verify_standup(subject, snapshot, snapshot_bytes, raw, bodies):
    # Compare against the freeze, never recompute from telemetry that can change before send.
    lines = snapshot.get("standup")
    if (not isinstance(lines, list) or len(lines) != 2 or not all(isinstance(s, str) for s in lines)
            or subject.get("snapshot_sha256") != hashlib.sha256(snapshot_bytes).hexdigest()):
        raise q.ProtocolError("Daily Standup snapshot changed")
    saved = sum(len(g["roles"]) for g in snapshot["groups"])
    backlog = len(snapshot.get("backlog_roles", []))
    day = dt.date.fromisoformat(snapshot["run_date"])
    heading = f"Daily Standup · {day:%b} {day.day} · {saved} saved"
    if not re.fullmatch(re.escape(heading) + rf"(?: \(\d+ staged\))? · {backlog} backlog", lines[0]):
        raise q.ProtocolError("Daily Standup differs from verified rows")
    blocks = ("  \n".join(lines), "\n".join(lines), _standup_html(lines))
    for mime, block in zip(BODY_FILES, blocks):
        digest = hashlib.sha256(raw[mime]).hexdigest()
        if (subject.get("file_sha256", {}).get(BODY_FILES[mime]) != digest
                or bodies[mime].count("Daily Standup · ") != 1 or bodies[mime].count(block) != 1):
            raise q.ProtocolError(f"Daily Standup or frozen body differs in {mime}")


def verify_role_bodies(roles, bodies):
    """Require the renderer's exact identity, link and badges on the same role line."""
    lines = {mime: set(body.splitlines()) for mime, body in bodies.items()}
    for role in roles:
        for mime, expected in zip(BODY_FILES, _format_role_item(role)):
            if mime in lines and expected not in lines[mime]:
                raise q.ProtocolError(f"Role identity or review labels differ in {mime}")


def verify_brief(config_path_or_obj, out_dir, verified_rows_path):
    """Deterministic pre-send parity & recipient verification across chat, plain, HTML, and workbook."""
    config = load_config(config_path_or_obj) if isinstance(config_path_or_obj, (str, Path)) else config_path_or_obj
    out = Path(out_dir)
    snapshot_bytes = (out / "public-snapshot.json").read_bytes()
    snapshot = json.loads(snapshot_bytes)
    proof = q.read(verified_rows_path)
    proof_rows = proof.get("rows") if isinstance(proof, dict) else proof
    if not isinstance(proof_rows, list) or not all(isinstance(r, dict) and isinstance(r.get("url"), str) for r in proof_rows):
        raise q.ProtocolError("Expected verified workbook rows with posting URLs")

    all_roles = [role for group in snapshot["groups"] for role in group["roles"]] + snapshot.get("backlog_roles", [])
    snap_links = [r["url"] for r in all_roles]
    rows = {r.get("url"): r for r in proof_rows}
    if len(rows) != len(proof_rows) or len(rows) != len(snap_links) or set(rows) != set(snap_links):
        raise q.ProtocolError("Snapshot URLs do not exactly match unique verified workbook rows")
    keys = {}
    for role in all_roles:
        row = rows[role["url"]]
        if (any(not role.get(k) or row.get(k) != role[k] for k in ("company", "title"))
                or any(type(row.get(k)) is not bool or row[k] is not role.get(k, False) for k in ROLE_FLAGS)):
            raise q.ProtocolError("Role identity or review labels differ from verified workbook rows")
        key = row.get("canonical_job_key") or row.get("job_key")
        if key:
            keys[role["url"]] = q.identifier(key, "verified Job Key")

    raw = {mime: (out / name).read_bytes() for mime, name in BODY_FILES.items()}
    bodies = {mime: data.decode("utf-8") for mime, data in raw.items()}
    subject_path = out / "report-subject.json"
    subject_info = q.read(subject_path) if subject_path.exists() else {}
    if "standup" in snapshot or "file_sha256" in subject_info:
        _verify_standup(subject_info, snapshot, snapshot_bytes, raw, bodies)
    verify_role_bodies(all_roles, bodies)
    md, plain, html_body = (bodies[mime] for mime in BODY_FILES)
    parser = _HTMLAnchorCheck()
    parser.feed(html_body)
    for field, text in (("referral_available", "[Referral available]"),
                        ("prior_preparation", "[Prior preparation — review before opening]"),
                        ("possible_prior_application", "[Possible prior application — check Gmail]")):
        expected = sum(bool(role.get(field)) for role in all_roles
                       if field != "possible_prior_application" or not role.get("prior_preparation"))
        if not (expected == md.count(text) == plain.count(text) == html.unescape(html_body).count(text)):
            raise q.ProtocolError("Role review labels differ across delivery formats")

    md_links = re.findall(r"\]\(<([^>]+)>\)", md)
    plain_links = re.findall(r"\((https?://[^\s]+)\)$", plain, re.MULTILINE)
    if not (snap_links == md_links == plain_links == parser.hrefs):
        raise q.ProtocolError("Rendered URL order or destinations differ across snapshot, chat markdown, plain text, and HTML")
    if not md.startswith(snapshot["heading"] + "\n\nFilters:\n"):
        raise q.ProtocolError("Chat report must start with the run date heading followed by Filters:")
    if not plain.startswith("Filters:\n") or not parser.visible or parser.visible[0] != "Filters:":
        raise q.ProtocolError("Both companion email bodies must start with Filters:")
    if snapshot.get("backlog_roles"):
        backlog_heading = "Still unapplied from previous days"
        if backlog_heading not in md or backlog_heading not in plain or backlog_heading not in html.unescape(html_body):
            raise q.ProtocolError("Rendered brief omits Still unapplied from previous days heading")
    for rel in snapshot.get("cooloff_releases", []):
        comp = str(rel.get("company") or "").strip()
        if comp and (comp not in md or comp not in plain or comp not in html.unescape(html_body)):
            raise q.ProtocolError(f"Rendered brief omits newly expired cooloff announcement for {comp}")

    recipient = config["_profile"]["identity"]["report_recipient"]
    if getaddresses([recipient]) != [("", recipient)]:
        raise q.ProtocolError("Saved report recipient is malformed")

    snap_sha = hashlib.sha256(snapshot_bytes).hexdigest()
    result = {
        "schema_version": 1,
        "verified_at": q.now(),
        "roles_verified": len(snap_links),
        "chat_and_mime_match": True,
        "sole_saved_recipient": recipient,
        "snapshot_sha256": snap_sha,
    }
    result["body_sha256"] = hashlib.sha256(raw["text/markdown"]).hexdigest()
    result["file_sha256"] = {BODY_FILES[mime]: hashlib.sha256(data).hexdigest() for mime, data in raw.items()}
    result["canonical_job_keys"] = keys
    if isinstance(proof, dict) and "workbook_sha256" in proof:
        tracker = config["tracker"]
        if tracker.get("provider") != "local_xlsx":
            raise q.ProtocolError("Workbook digest requires a local tracker")
        actual = hashlib.sha256(Path(tracker["path"]).read_bytes()).hexdigest()
        if actual != proof["workbook_sha256"]:
            raise q.ProtocolError("Workbook changed since row readback")
        result["workbook_sha256"] = actual
    q.atomic(out / "pre-send-verification.json", result)
    return result


def log_metrics(root, entry_input):
    entry = q.read(entry_input) if isinstance(entry_input, (str, Path)) else dict(entry_input)
    if not isinstance(entry, dict):
        raise q.ProtocolError("Metrics entry must be a JSON object")
    entry.setdefault("recorded_at", q.now())
    root_path = Path(root).expanduser().resolve()
    metrics_path = root_path / "evidence/metrics.jsonl"
    metrics_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with q.locked(root_path):
        with metrics_path.open("a", encoding="utf-8") as handle:
            handle.write(q.canonical(entry) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(metrics_path, 0o600)
    return {"schema_version": 1, "logged": True, "path": str(metrics_path), "recorded_at": entry["recorded_at"]}


def _detect_platform(url):
    low = str(url or "").lower()
    if "greenhouse.io" in low or "gh_jid=" in low:
        return "greenhouse"
    if "ashbyhq.com" in low:
        return "ashby"
    if "lever.co" in low:
        return "lever"
    if "myworkdayjobs.com" in low or "myworkdaysite.com" in low:
        return "workday"
    if "linkedin.com/jobs/view" in low:
        return "linkedin"
    if "smartrecruiters.com" in low:
        return "smartrecruiters"
    if "eightfold.ai" in low or "apply.careers.microsoft.com" in low or "jobs.nvidia.com" in low or "explore.jobs.netflix.net" in low:
        return "eightfold"
    if "oraclecloud.com" in low or "hcmui/candidateexperience" in low:
        return "oracle_hcm"
    return "custom_portal"


def _unapplied_status(last_sync, as_of, timezone):
    """A date-only cutoff uses local midnight for historical days and now for today."""
    try:
        synced = q.timestamp(last_sync)
    except q.ProtocolError:
        return "unapplied_local_only"
    zone = ZoneInfo(timezone)
    current = q.timestamp(q.now()).astimezone(zone)
    reference = current
    if as_of:
        at = dt.datetime.fromisoformat(str(as_of).replace("Z", "+00:00"))
        if len(str(as_of)) != 10 or at.date() != current.date():
            reference = at if at.tzinfo else at.replace(tzinfo=zone)
    age = reference.astimezone(dt.timezone.utc) - synced
    return "unapplied_verified" if dt.timedelta() <= age <= dt.timedelta(hours=36) else "unapplied_local_only"


def export_candidate_snapshot(config_path_or_obj, out_path=None, *, as_of=None, blocklist_path=None):
    """Export a versioned, read-only candidate snapshot from Job Tracker.xlsx for downstream consumers.

    Decouples discovery/tracking from any separate future auto-apply workflow:
    emits only `New` workbook rows annotated with applied-evidence check,
    6-month company cooloff flag, referral flag, and posting platform.
    """
    from . import applied_cache, cooloff, local_excel, setup, sheets
    config = load_config(config_path_or_obj) if isinstance(config_path_or_obj, (str, Path)) else config_path_or_obj
    root = Path(config["instance_root"])
    wb_id = setup.runtime_profile(config)["trackers"]["jobs"]["workbook_id"]
    wb_path = Path(config["tracker"]["path"])
    snap = local_excel.inspect_workbook(str(wb_path), wb_id)
    wb_sha = hashlib.sha256(wb_path.read_bytes()).hexdigest()
    active_cooloffs = cooloff.active_cooloff_map(root, as_of=as_of, blocklist_path=blocklist_path)

    alias_urls = {}
    for url, key in sheets.role_state(root, wb_id)["alias_urls"].items():
        alias_urls.setdefault(key, []).append(url)
    raw_new = []
    for row_num, row in snap.rows("Jobs"):
        status = str(row.get("Application Status") or "New").strip()
        if status.casefold() != "new":
            continue
        raw_link = str(row.get("Job Link") or "")
        m = re.search(r'"(https?://[^"]+)"', raw_link)
        url_val = m.group(1) if m else (raw_link if raw_link.startswith("http") else "")
        comp = str(row.get("Company") or "").strip()
        jk = str(row.get("Job Key") or "").strip()
        ref = str(row.get("Referral") or "").strip().casefold()
        li_m = re.search(r"linkedin\.com/jobs/view/(\d+)", url_val, re.IGNORECASE)
        raw_new.append({
            "row": row_num + 1,
            "alias_urls": sorted(alias_urls.get(jk, [])),
            "job_key": jk,
            "source_job_id": li_m.group(1) if li_m else "",
            "company": comp,
            "title": str(row.get("Title") or "").strip(),
            "url": url_val,
            "source": str(row.get("Source") or "").strip(),
            "location": str(row.get("Location") or "").strip(),
            "level": str(row.get("Level") or "").strip(),
            "first_seen": str(row.get("First Seen") or "").strip(),
            "last_seen": str(row.get("Last Seen") or "").strip(),
            "referral_available": ref in {"yes", "available", "true"},
            "platform": _detect_platform(url_val),
        })

    ac = applied_cache.check_applied(root, raw_new)
    verified_keys = {x.get("job_key") for x in ac["verified_applied"] if x.get("job_key")}
    default_status = _unapplied_status(ac.get("last_gmail_sync_at"), as_of, config["_profile"].get("timezone", "UTC"))
    possible_map = {}
    for p in ac["possible_prior_application"]:
        c = p.get("candidate", {})
        if c.get("job_key"):
            possible_map[c["job_key"]] = p.get("match_kind", "possible_prior_application")

    candidates = []
    excluded_applied = 0
    excluded_cooloff = 0
    eligible = list(current_inventory(config, raw_new))
    for item in eligible:
        if item["job_key"] in verified_keys:
            excluded_applied += 1
            continue
        cf_hit = active_cooloffs.get(applied_cache.norm_company(item["company"]))
        if cf_hit:
            excluded_cooloff += 1
            continue
        candidates.append({
            "canonical_job_key": item["job_key"],
            "company": item["company"],
            "title": item["title"],
            "posting_url": item["url"],
            "platform": item["platform"],
            "source": item["source"],
            "location": item["location"],
            "level": item["level"],
            "first_seen": item["first_seen"],
            "last_seen": item["last_seen"],
            "referral_available": item["referral_available"],
            "alias_urls": item["alias_urls"],
            "application_evidence_status": possible_map.get(item["job_key"], default_status),
        })

    payload = {
        "excluded_policy_or_closed": len(raw_new) - len(eligible),
        "schema_version": 1,
        "exported_at": q.now(),
        "workbook_id": wb_id,
        "workbook_sha256": wb_sha,
        "last_gmail_sync_at": ac.get("last_gmail_sync_at"),
        "workbook_new_rows": len(raw_new),
        "excluded_confirmed_applied": excluded_applied,
        "excluded_active_cooloff": excluded_cooloff,
        "candidate_count": len(candidates),
        "candidates": candidates,
    }
    target = Path(out_path) if out_path else (root / "state/candidate-snapshot.json")
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    q.atomic(target, payload)
    try:
        os.chmod(target, 0o600)
    except OSError:
        pass
    return {
        "schema_version": 1,
        "path": str(target),
        "exported_at": payload["exported_at"],
        "excluded_policy_or_closed": payload["excluded_policy_or_closed"],
        "workbook_sha256": wb_sha,
        "workbook_new_rows": len(raw_new),
        "excluded_confirmed_applied": excluded_applied,
        "excluded_active_cooloff": excluded_cooloff,
        "candidate_count": len(candidates),
    }
