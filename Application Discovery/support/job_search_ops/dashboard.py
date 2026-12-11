"""Read-only tracker analytics and a self-contained offline dashboard."""
from __future__ import annotations
import collections
import datetime as dt
from html import escape
import json
import os
from pathlib import Path
import tempfile

from . import local_excel, queue as q, setup, sheets
from .operations import date_of, ordered_stages, score, SYMBOL
from .report_helpers import SOURCE_LABEL


def analytics(root, snap, today):
    # Recover discovery channel from actual packet event IDs, never from ATS brand.
    events = {}
    for path in (root / "state/queue/done").glob("*.json"):
        packet = q.read(path)["packet"]
        for job in packet["jobs"]:
            for e in job["sightings"]:
                events[sheets.event_key(packet["source"], e["id"])] = packet["source"]
    first = {}
    for _, row in snap.rows("Job Sources"):
        source = events.get(row["Source Event Key"])
        key = row["Job Key"]
        when = q.timestamp(row["Observed At"])
        first[key] = min((when, source or "unknown"), first.get(key, (when, source or "unknown")))
    milestones = collections.defaultdict(set)
    for path in (root / "state/writer/local-tracking").glob("*.json"):
        entry = q.read(path)
        if entry.get("status") != "committed" or not entry.get("receipt", {}).get("verified_at"):
            continue
        for event in entry["plan"]["updates"]:
            if event["field"] == "Application Status":
                milestones[event["job_key"]].update(str(event[k]).casefold() for k in ("old_value","new_value"))
    funnel = collections.defaultdict(collections.Counter)
    hires = collections.defaultdict(lambda: [0, 0])
    seen = set()
    for _, row in snap.rows("Jobs"):
        key = row["Job Key"]
        if key in seen or not key:
            continue
        seen.add(key)
        channel = first.get(key, (None, "unknown"))[1]
        count = funnel[channel]
        count["saved"] += 1
        status = milestones[key] | {str(row["Application Status"]).casefold()}
        if status & {"applied", "interviewing", "offer", "rejected", "withdrawn"}:
            count["applications"] += 1
        if status & {"interviewing", "offer"}:
            count["interviews"] += 1
        day = date_of(row["First Seen"])
        if day and 0 <= (today - day).days < 14:
            hires[row["Company"]][(today - day).days // 7] += 1
    changes = [(k, a, b) for k, (a, b) in hires.items() if a >= 3 and a >= b + 2]
    return funnel, sorted(changes, key=lambda v: (v[2]-v[1], v[0]))


def history(root):
    runs = {}
    metrics = root / "evidence/metrics.jsonl"
    if metrics.exists():
        for line in metrics.read_text().splitlines():
            if not line.strip():
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                # A damaged legacy line must not hide current stage reports.
                runs["damaged-log"] = dict(source="metrics log", slot="Unreadable entry",
                                            status="failed", stages={}, started="")
                continue
            key = entry.get("run_id")
            if not key:
                continue
            status = entry.get("status") or entry.get("outcome")
            result = {"complete": "ok", "complete_with_exceptions": "partial"}.get(status, status or "unknown")
            if result == "ok" and (entry.get("gmail_coverage_gap") or entry.get("gmail_gap") or entry.get("gmail_status") == "unavailable"):
                result = "partial"
            runs[key] = dict(run_id=key, source=entry.get("source") or key.split("-")[0],
                             slot=entry.get("slot_key") or entry.get("recorded_at", "")[:16],
                             status=result, stages={}, started=entry.get("recorded_at", ""))
    for path in (root / "state/run-health").glob("*.json"):
        run = q.read(path)
        runs[run["run_id"]] = run
    return sorted(runs.values(), key=lambda r: r["started"], reverse=True)


def gaps(root, runs):
    """Detect missing or abandoned attempts at the next dashboard refresh."""
    plan = root / "monitor-slots.json"
    if not plan.exists():
        return []
    from zoneinfo import ZoneInfo
    slots = q.read(plan)
    now = dt.datetime.now(ZoneInfo(slots["timezone"]))
    since = q.timestamp(slots["effective_at"])
    missing = []
    for offset in range(7):
        day = now.date() - dt.timedelta(days=offset)
        for hhmm, source in slots["slots"].items():
            slot = f"{day}-{hhmm}"
            due = dt.datetime.strptime(slot, "%Y-%m-%d-%H%M").replace(tzinfo=now.tzinfo)
            if due < since or now < due + dt.timedelta(minutes=45):
                continue
            matches = [r for r in runs if r["slot"] == slot and r["source"] == source]
            if not matches or matches[0]["status"] == "running":
                missing.append(f"{slot} · {source}")
    return missing


STYLE = """
*{box-sizing:border-box}body{font:15px/1.5 system-ui,sans-serif;margin:0;color:#172f39;background:#f4f6f5}
main{max-width:1080px;margin:auto;padding:32px 22px 70px}header{background:#123641;color:#fff;border-radius:20px;padding:28px 32px}
h1{font-size:clamp(25px,4vw,35px);line-height:1.2;letter-spacing:-.04em;margin:8px 0}
h2{font-size:20px;letter-spacing:-.03em;margin:0 0 12px}
h3{font-size:15px;margin:18px 0 4px}p{margin:8px 0;color:#516673;font-size:14px}
header p{color:#cfdfdf}small{font-size:12px;font-weight:700;letter-spacing:.09em;text-transform:uppercase}
header small{color:#8ee4cc}section{background:white;margin-top:16px;padding:22px;border-radius:16px;border:1px solid #dce4e3}
table{width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums;font-size:14px}
td,th{border-bottom:1px solid #e5eeed;text-align:right;padding:10px 7px}th{color:#526975;font-size:13px}
td:first-child,th:first-child{text-align:left}tr:last-child td{border:0}
a{color:#066453;text-decoration-thickness:1px;text-underline-offset:3px}
.strip{display:flex;flex-wrap:wrap;gap:7px;margin:12px 0}.chip{background:#eff3f5;border-radius:7px;padding:6px 9px;font-size:13px;font-weight:550}
.ok{background:#e2f6ed;color:#145f47}.partial,.running{background:#fff0cd;color:#845313}.failed,.blocked{background:#ffe7df;color:#8d3227}
.flex{display:grid;grid-template-columns:1fr 1fr;gap:16px}.flex section{min-width:0}
summary{cursor:pointer;font-weight:600}li{padding:6px 0}ul{padding-left:19px}.scroll{overflow-x:auto}
.meter{display:flex;height:10px;background:#e1e9eb;border-radius:8px;overflow:hidden;margin:14px 0}
.meter i{background:#169777}details{padding:10px 0;border-top:1px solid #e4eeec}
@media(max-width:700px){main{padding:15px 9px}header,section{padding:16px}.flex{display:block}td,th{padding:8px 4px}}
"""


def badge(key, status):
    status = status if status in SYMBOL else "unknown"
    return f'<span class="chip {status}">{SYMBOL[status]} {escape(key)}</span>'


def strip(stages, source=None):
    stages = ordered_stages(source, stages)
    return '<div class="strip">' + ''.join(badge(k, v) for k, v in stages.items()) + '</div>'


def preview(brief, families):
    today = dt.date.fromisoformat(brief["run_date"])
    roles = [j for g in brief["groups"] for j in g["roles"]]
    ranked = sorted(roles, key=lambda j: -score(j, today, families))
    def link(j):
        url = escape(q.url(j["url"]), quote=True)
        flag = (" · Prior preparation" if j.get("prior_preparation") else
                " · Check prior application" if j.get("possible_prior_application") else
                " · Referral" if j.get("referral_available") else "")
        return f'<li><strong>{escape(j["company"])}</strong> · <a href="{url}" rel="noreferrer">{escape(j["title"])}</a>{flag}</li>'
    holds = [j for j in ranked if j.get("possible_prior_application")]
    clean = [j for j in ranked if not j.get("possible_prior_application")]
    top = clean[:5]
    rest = clean[5:]
    def listing(items):
        return ''.join(link(j) for j in items)
    prior = brief["backlog_count"]
    parts = [f'<section><small>Brief preview · {today:%B %d} · archived snapshot</small>',
             f'<h2>{len(roles)} new roles · {prior} earlier roles in the tracker</h2>',
             f'<div class="meter"><i style="width:{100*len(roles)/max(1,len(roles)+prior):.3f}%"></i></div>',
             '<p>Ranked by referral, freshness and title fit. Historical listing links may have changed.</p>']
    if top:
        parts += ['<h3>Review first</h3><ul>', listing(top), '</ul>']
    for label, group in [("Other new roles", rest), ("Check application history", holds)]:
        if group:
            parts.append(f'<details><summary>{label} · {len(group)}</summary><ul>{listing(group)}</ul></details>')
    return ''.join(parts) + '</section>'


def render(config, today, preview_path=None, example=None, example_note=None):
    root = Path(config["instance_root"])
    wb = setup.runtime_profile(config)["trackers"]["jobs"]["workbook_id"]
    snap = local_excel.inspect_workbook(config["tracker"]["path"], wb)
    funnel, changes = analytics(root, snap, today)
    runs = history(root)
    heading = "Morning brief preview" if preview_path else "Discovery monitor"
    parts = ['<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">',
             f'<title>{heading}</title><style>{STYLE}</style><main><header><small>Job Search Ops · {today:%d %b %Y}</small>',
             f'<h1>{heading}</h1><p>Private snapshot · Local tracker and run evidence</p></header>']
    alarms = gaps(root, runs)
    if alarms:
        parts.append('<section><h2>Missing or unfinished after 45 minutes</h2>' +
                     strip({s: "unknown" for s in alarms}) + '</section>')
    if preview_path:
        parts.append(preview(q.read(preview_path), config["_profile"]["role_policy"]["families"]))
    current = example or (runs[0] if runs else None)
    if current:
        parts += ['<section><small>Run health</small>',
                  f'<h2>{escape(current["slot"])} · {escape(current["source"])} {badge(current["status"],current["status"])}</h2>',
                  strip(current["stages"], current["source"]), '<p>✅ Verified　🟡 Partial　⛔ Blocked　❌ Failed　➖ Skipped　❓ Unknown　⏳ Running</p>']
        if example and example_note:
            parts.append(f'<p>{escape(example_note)}</p>')
        parts.append('</section>')
    if not preview_path and (root / "staging/linkedin/slots").is_dir() and (root / "staging/careers_dataset/slots").is_dir():
        from .daily import inputs, saved_runs
        rollup = inputs(config, today.isoformat())
        writes = list(saved_runs(root, wb, today.isoformat(), runs))
        parts.append('<section><h2>Verified tracker additions</h2>')
        if not writes:
            parts.append('<p>No verified morning save receipt available.</p>')
        for write in writes:
            label = "Morning run" if len(writes) == 1 else escape(write["run_id"])
            breakdown = " · ".join(f"{escape(SOURCE_LABEL.get(k, k))} {v}" for k, v in write["sources"].items())
            parts.append(f'<p><b>{label} · {write["saved"]} added</b><br>{breakdown}</p>')
        parts.append('</section>')
        parts.append('<section><h2>Morning inputs</h2><p>Includes the previous evening. Staged counts precede duplicate and application checks.</p>')
        for stage in rollup["collector_slots"]:
            label = stage["slot"] + " · " + SOURCE_LABEL.get(stage["source"], stage["source"])
            if "staged" not in stage:
                parts.append('<p>' + badge(label, "unknown") + ' Check source evidence</p>')
                continue
            status = "ok" if stage["status"] == "complete" else "partial"
            count = str(stage["staged"]) + " staged"
            if "sightings" in stage:
                count += f' · {stage["sightings"]} sightings · {stage["unique"]} unique IDs'
            parts.append('<p>' + badge(label, status) + ' ' + count + (' · processed' if stage["consumed"] else ' · pending') + '</p>')
        if rollup["linkedin_unique_verified"] is not None:
            parts.append(f'<p><b>{rollup["linkedin_unique_verified"]} distinct LinkedIn postings across both scans</b></p>')
        parts.append('</section>')
    queue_path = root / "state/preparation.json"
    if queue_path.exists():
        counts = collections.Counter(r["state"] for r in q.read(queue_path).values())
        parts.append('<section><h2>Preparation queue</h2><div class="strip">')
        for state in ("overflow", "review", "hold", "manual", "filled_ready"):
            parts.append(f'<span class="chip">{state.replace("_"," ").capitalize()} · {counts[state]}</span>')
        parts.append('</div><p>Last recorded dispositions. A prepared form does not confirm submission.</p></section>')
    parts.append('<section><h2>Source performance</h2><div class="scroll"><table><tr><th>First source</th><th>Saved</th><th>Applied¹</th><th>Reached interview or offer</th><th>Share of applied</th></tr>')
    for key, counts in sorted(funnel.items(), key=lambda x: -x[1]["saved"]):
        n, m = counts["applications"], counts["interviews"]
        pct = f"{m/n:.1%}" if n else "—"
        parts.append(f'<tr><td>{escape(SOURCE_LABEL.get(key,"Unattributed"))}</td><td>{counts["saved"]}</td><td>{n}</td><td>{m}</td><td>{pct}</td></tr>')
    parts.append('</table></div><p>¹ Includes applied, interviewing, offer, rejected and withdrawn statuses. Each job counts once by earliest recorded source. Includes past interview stages in verified tracking updates. Unrecorded stage changes are unknown.</p></section>')
    parts.append('<section><h2>Companies with more new matches</h2><p>Last seven days versus the previous seven. At least three new matches and an increase of two or more. Coverage changes can affect volume.</p>')
    if not changes:
        parts.append('<p>No increases above threshold.</p>')
    for company, a, b in changes:
        parts.append(f'<div><strong>{escape(company)}</strong>　{b} → {a}</div>')
    parts.append('</section><section><h2>Run history</h2><p>Each retry has its own row. Older runs show only the recorded result.</p>')
    for entry in runs:
        parts.append(f'<details><summary>{badge(entry["status"],entry["status"])}　{escape(entry["slot"])} · {escape(entry["source"])}</summary>{strip(entry["stages"], entry["source"])}</details>')
    return "".join(parts) + "</section></main></html>", changes


def write(config, today):
    html, changes = render(config, today)
    folder = Path(config["instance_root"]) / "evidence"
    if folder.is_symlink():
        raise q.ProtocolError("Unexpected evidence path")
    folder.mkdir(mode=0o700, exist_ok=True)
    target = folder / "monitor.html"
    fd, temp = tempfile.mkstemp(dir=folder)
    try:
        with os.fdopen(fd, "w") as out:
            out.write(html)
        os.replace(temp, target)
    finally:
        Path(temp).unlink(missing_ok=True)
    return {"dashboard": str(target), "company_increases": changes, "missing_or_unfinished": gaps(folder.parent, history(folder.parent))}
