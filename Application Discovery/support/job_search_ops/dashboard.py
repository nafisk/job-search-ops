"""Read-only tracker analytics and a self-contained offline dashboard."""
from __future__ import annotations
import collections
import datetime as dt
from html import escape
import os
from pathlib import Path
import tempfile

from . import local_excel, queue as q, setup, sheets
from .operations import date_of, ordered_stages, score, SYMBOL
from .config import no_symlink
from . import monitor
from .monitor import history, gaps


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


STYLE = """
:root {
  --paper:#FAF8F5; --ink:#232e28; --sub:#626a64; --rule:#E7E5E0;
  --forest:#15803D; --leaf:#15803D; --ochre:#db993c; --amber:#B45309;
  --clay:#BE123C; --stone:#919891;
  --book:"Iowan Old Style","Palatino Linotype",Georgia,serif;
}
* {box-sizing:border-box}
body {margin:0;background:var(--paper);color:var(--ink);font:14px/1.35 -apple-system,BlinkMacSystemFont,"Segoe UI",Arial,sans-serif;font-variant-numeric:tabular-nums}
main {width:min(100% - 36px,1000px);margin:24px auto;display:grid;gap:16px}
h1,h2,figure,p {margin:0}
h1,h2,.number,time {font:normal 1em/1.08 var(--book);letter-spacing:-.035em}
h1 {font-size:clamp(34px,5vw,44px)}
h2 {font-size:clamp(22px,3vw,27px)}
b,th {font-weight:620}
svg {display:block}
header,.row,.legend,.outcomes,.chat,.brand {display:flex;align-items:center}
header {justify-content:space-between;gap:12px;padding:0 2px 4px}
.brand {gap:13px}
.brand svg {width:54px}
time {font-size:19px;letter-spacing:-.015em;color:#48564e}
.panel {background:#FFFFFF;border:1px solid var(--rule);border-radius:18px;overflow:hidden}
.hero {padding:20px 24px 22px}
.metrics {display:grid;grid-template-columns:1.48fr repeat(3,1fr);align-items:end}
.metric {text-align:center;color:var(--sub);font-weight:500;font-size:13px;padding-bottom:3px}
.metric+.metric {border-left:1px solid var(--rule)}
.number {display:block;color:var(--ink);font-size:clamp(35px,5vw,47px);margin-bottom:6px}
.saved {text-align:left}
.saved .number {color:var(--forest);font-size:clamp(62px,9vw,78px);line-height:.98;letter-spacing:-.06em}
.saved em {font:normal .47em/1 var(--book);letter-spacing:-.035em}
.saved b,.outcomes b {color:var(--ink)}
.flow {margin-top:19px;padding-top:15px;border-top:1px solid var(--rule)}
.outcomes {gap:18px;color:var(--sub);font-size:13px}
.outcomes span:first-child {color:var(--ink);font-weight:600}
.outcomes svg {width:24px;color:#8d968f;margin-right:auto}
.key {display:inline-block;background:var(--leaf);border-radius:3px;width:9px;height:9px;margin-right:6px}
.duplicate {background:var(--ochre)}
.applied {background:var(--stone)}
.bar {margin-top:11px;height:12px;width:100%;border-radius:6px}
table {width:100%;table-layout:fixed;border-collapse:collapse;text-align:left}
thead th,.label {font:650 11px/1.3 -apple-system,BlinkMacSystemFont,"Segoe UI",Arial,sans-serif;color:var(--sub);letter-spacing:.115em;text-transform:uppercase}
th,td {padding:11px 12px;vertical-align:middle}
th:first-child {width:34%;padding-left:24px}
thead th {padding-block:15px 12px}
tbody tr {border-top:1px solid var(--rule)}
tbody tr.blocked {background:#fff1f2}
tbody tr.blocked td {color:var(--clay);font-weight:600}
tbody td:last-child {color:#47534b}
th span {font-weight:450;color:var(--sub);margin-left:3px}
.row {gap:10px}
.row svg,.chat svg {width:17px;height:17px;color:#65776b;fill:none;stroke:currentColor;stroke-width:1.6;stroke-linecap:round;stroke-linejoin:round;flex:none}
tbody tr.blocked svg {color:var(--clay)}
td:nth-child(2) {color:var(--amber)}
td:nth-child(2)::before {content:"";display:inline-block;width:8px;height:8px;border-radius:50%;margin:0 9px 1px 0;background:var(--ochre)}
tr.blocked td:nth-child(2)::before {background:#c6543b}
.charts {display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:16px}
.charts figure {padding:20px 18px 16px}
.legend {gap:16px;color:var(--sub);font-size:12px;margin:15px 0 0}
.graph {width:100%;height:auto}
.graph text {font-size:12px;fill:var(--sub)}
.graph .dark {fill:var(--ink);font-weight:600}
.graph .ok {fill:var(--forest);font-weight:600}
.graph .late {fill:var(--amber);font-weight:600}
.graph .bad {fill:var(--clay)}
.graph .white {fill:#fff;font-size:15px;font-weight:bold}
.recap {display:grid;grid-template-columns:1fr 1fr;padding:19px 22px}
.recap section+section {border-left:1px solid var(--rule);padding-left:23px}
.recap .label {margin-bottom:9px}
.recap .number {font-size:30px;margin-bottom:4px}
.recap small {color:var(--sub);font-size:12.5px}
.queue .number {color:var(--forest)}
.stages {display:flex;align-items:flex-start;justify-content:space-between;text-align:center}
.stages i {font:19px/30px var(--book);color:#86928a}
.chat {gap:18px;background:#eff5ee;color:#2e4738;padding:14px 22px;font-size:13px;line-height:1.65}
.chat .label {display:flex;align-items:center;gap:8px;color:var(--forest)}
.chat p {border-left:1px solid #cedccf;padding-left:18px}
.chat svg {color:inherit}
@media(min-width:880px){
  .charts figure {padding:24px}
  .graph {max-width:380px;margin:auto}
  .legend {max-width:380px;margin:19px auto 0}
  .hero {padding:22px 30px 24px}
  .metric,.outcomes {font-size:15px}
  .recap {padding:22px 30px}
  .chat {padding-inline:30px}
  th:first-child {padding-left:30px}
}
@media(max-width:680px){
  main {width:calc(100% - 24px);gap:12px;margin:16px auto}
  .hero {padding:16px}
  .metrics {grid-template-columns:1.6fr repeat(3,1fr)}
  .metric,.outcomes {font-size:12px}
  .number {font-size:30px}
  .saved .number {font-size:50px}
  .outcomes {gap:10px}
  .charts {grid-template-columns:1fr;gap:12px}
  .graph,.legend {max-width:360px;margin-inline:auto}
  .recap {padding:16px}
  .recap section+section {padding-left:14px}
  .recap small {font-size:11px}
  th:first-child {padding-left:14px}
  th,td {padding:10px 5px;font-size:13px}
}
@media(max-width:540px){
  h1 {font-size:26px}
  .brand {gap:7px}
  .brand svg {width:36px}
  time {font-family:inherit;font-size:12px;font-weight:500;line-height:1.3;text-align:right}
  time span {display:block}
  .metrics {grid-template-columns:repeat(3,1fr);row-gap:18px}
  .saved {grid-column:1/-1;text-align:center}
  .metric:nth-child(2) {border:none}
  .outcomes {justify-content:space-between;gap:4px;font-size:11px}
  .outcomes svg {width:15px;margin-right:0}
  .key {width:7px;height:7px;margin-right:4px}
  .row svg {display:none}
  th,td {font-size:12px}
  th:first-child {width:31%;padding-left:10px}
  th:nth-child(2) {width:36%}
  td:nth-child(2)::before {width:6px;height:6px;margin-right:4px}
  .recap {grid-template-columns:1fr;gap:14px}
  .recap section+section {padding:14px 0 0;border:0;border-top:1px solid var(--rule)}
  .chat {gap:9px;font-size:12px;padding:12px}
  .chat p {padding-left:10px}
  .chat .label {font-size:0;gap:0}
}

.badge,.chip {display:inline-block;padding:5px 10px;border-radius:14px;font-size:12px;font-weight:600}
.badge {margin-left:auto}
.ok,.healthy {color:var(--forest);background:#eff8ef}
.partial,.running {color:var(--amber);background:#fff6e5}
.blocked,.failed {color:var(--clay);background:#fff1f2}
.bar {background:var(--rule);overflow:hidden}
th,td {overflow-wrap:anywhere}
.outcomes {flex-wrap:wrap}
summary {cursor:pointer}
details {padding:14px 18px}
details details {border-top:1px solid var(--rule);padding:10px 0}
.strip {display:flex;flex-wrap:wrap;gap:5px;margin-top:8px}
@media(max-width:540px){
  header {flex-wrap:wrap;gap:6px}
  time {width:100%;text-align:left;padding-left:43px}
  time span {display:inline}
  .badge {font-size:11px}
}
"""

SUNRISE = '''<svg viewBox="0 0 64 64" aria-hidden="true">
        <circle cx="32" cy="32" r="32" fill="#e7eee5"/>
        <path d="M19 37a13 13 0 0 1 26 0" fill="#e4ac58"/>
        <g fill="none" stroke-linecap="round" stroke-width="2">
          <path stroke="#a96819" d="M32 13v6m-11-3 3 5m-11 3 5 3m25-11-3 5m11 3-5 3"/>
          <path stroke="#226343" d="M10 37h44M15 43h34M23 49h18"/>
        </g>
      </svg>
      <h1>Morning Brief</h1>'''

ICONS = {
    'mail': '<rect x="1.5" y="3.5" width="17" height="13" rx="2"/><path d="m2 5 8 6 8-6"/>',
    'board': '<rect x="2" y="2.5" width="16" height="15" rx="2"/><path d="M2 7h16m-13-2.25h.2m2.5 0h.2"/>',
    'calendar': '<rect x="2" y="4" width="16" height="14" rx="2"/><path d="M6 2v4m8-4v4M2 9h16m-12 4h2m4 0h2"/>',
    'chat': '<path d="M5 3h10q3 0 3 3v6q0 3-3 3H8l-5 3v-4q-1-.5-1-3V6q0-3 3-3Z"/>',
    'prep': '<path d="M7 4H4v14h12V4h-3M7 11l2 2 4-5"/><rect x="7" y="2" width="6" height="4" rx="1"/>',
    'preview': '<path d="M5 3h10q3 0 3 3v6q0 3-3 3H8l-5 3v-4q-1-.5-1-3V6q0-3 3-3Z M6 8h8M6 11h5"/>',
    'clock': '<circle cx="10" cy="10" r="8"/><path d="M10 5v5l3 2"/>',
    'ok': '<path d="m3 10 5 5 9-10"/>',
}


def icon(name):
    return f'<svg viewBox="0 0 20 20" aria-hidden="true">{ICONS[name]}</svg>'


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


def _value(n):
    return "—" if n is None else str(n)


def _hero(day):
    split = " · ".join(f"<b>{day.sources[key]}</b> {label}" for key, label in monitor.LABELS.items()
                       if day.sources[key])
    rate = f"{day.saved / day.staged:.1%}" if day.staged and day.saved is not None else "—"
    cache = f"{day.cache:.1%}" if day.cache is not None else "—"
    metrics = "".join(f'<div class="metric"><span class="number">{v}</span>{label}</div>'
                      for label, v in (("Yield", rate), ("Cache", cache), ("Backlog", _value(day.backlog))))
    outcomes = [(day.saved, "saved", "", "leaf"), (day.dupes, "dupes", "duplicate", "ochre"),
                (day.applied, "applied", "applied", "stone")]
    labels, bars = [], []
    x = 0
    scale = max(day.staged or 0, sum(n or 0 for n, *_ in outcomes), 1)
    for n, label, key, color in outcomes:
        labels.append(f'<span><i class="key {key}"></i><b>{_value(n)}</b> {label}</span>')
        if n:
            width = n * 690 / scale
            bars.append(f'<rect x="{x:.2f}" width="{width:.2f}" height="12" fill="var(--{color})" stroke="white"/>')
            x += width
    return f'''<section class="panel hero" aria-label="Job search">
    <div class="metrics"><div class="metric saved"><h2 class="number">{_value(day.saved)} <em>saved</em></h2>
    {split or "—"}</div>{metrics}</div>
    <figure class="flow"><figcaption class="outcomes"><span>{_value(day.staged)} staged</span>
    <svg viewBox="0 0 24 14" aria-hidden="true"><path d="M1 7H22M16 1l6 6-6 6" fill="none" stroke="currentColor" stroke-width="1.5"/></svg>
    {"".join(labels)}</figcaption>
    <svg class="bar" viewBox="0 0 690 12" preserveAspectRatio="none" aria-hidden="true">{"".join(bars)}</svg>
    </figure></section>'''


def _issues(issues):
    rows = []
    for issue in issues:
        count = f' <span>({issue.count})</span>' if issue.count else ""
        style = ' class="blocked"' if issue.blocked else ""
        rows.append(f'<tr{style}><th scope="row"><div class="row">{icon(issue.icon)}'
                    f'<div>{escape(issue.label)}{count}</div></div></th>'
                    f'<td>{escape(issue.why)}</td><td>{escape(issue.fix)}</td></tr>')
    if not rows:
        rows.append(f'<tr class="healthy"><th colspan="3"><div class="row">{icon("ok")}All systems healthy</div></th></tr>')
    return ('<section class="panel" aria-label="Issues"><table><thead><tr>'
            '<th scope="col">Issue</th><th scope="col">Why</th><th scope="col">Fix</th></tr></thead>'
            f'<tbody>{"".join(rows)}</tbody></table></section>')


def _trend(report):
    top = max((d.saved or 0) + (d.excluded or 0) for d in report.week.values())
    step = max(1, (top + 4) // 5)
    parts = []
    for i in range(6):
        y = 154 - 27 * i
        parts.append(f'<path stroke="var(--rule)" d="M25 {y}H299"/>'
                     f'<text x="22" y="{y+4}" text-anchor="end">{i*step}</text>')
    for i, (date, day) in enumerate(report.week.items()):
        x = 43.5 + 39 * i
        caption = f"{date:%b} {date.day}" if not i or date.day == 1 else str(date.day)
        style = ' class="ok"' if date == report.day else ""
        parts.append(f'<g text-anchor="middle"><text x="{x}" y="175"{style}>{caption}</text>')
        if day.saved is None:
            parts.append(f'<rect x="{x-11.5}" y="19" width="23" height="135" rx="5" fill="#fcfbf8" '
                         f'stroke="#cdcec7" stroke-dasharray="3 4"><title>{date} pending</title></rect>')
        else:
            y = 154
            parts.append(f'<title>{date} · {day.saved} saved · {_value(day.excluded)} excluded</title>')
            for n, color, style in ((day.saved, "leaf", "white"), (day.excluded, "ochre", "dark")):
                if not n:
                    continue
                height = n * 27 / step
                y -= height
                parts.append(f'<rect x="{x-13.5}" y="{y:.2f}" width="27" height="{height:.2f}" fill="var(--{color})"/>')
                if height >= 15:
                    parts.append(f'<text x="{x}" y="{y+height/2+4:.2f}" class="{style}">{n}</text>')
            if y == 154:
                parts.append(f'<text x="{x}" y="149">0</text>')
        parts.append("</g>")
    return f'''<figure class="panel"><h2>7-Day Saves &amp; Exclusions</h2>
    <div class="legend"><span><i class="key"></i>Saved</span><span><i class="key duplicate"></i>Excluded</span></div>
    <svg class="graph" viewBox="0 0 300 181" role="img" aria-label="Daily saves and exclusions">
    {"".join(parts)}</svg></figure>'''


def _health(sources):
    rows = []
    for i, (label, age, ratio, blocked) in enumerate(sources):
        y = 53 + 34 * i
        cls = "bad" if blocked or age is None or age >= 48 else "late" if age > 24 else "ok"
        color = {"bad": "var(--clay)", "late": "var(--ochre)", "ok": "url(#today)"}[cls]
        hours = "—" if age is None else f"{int(age)}h" if age >= 1 else "<1h"
        rows.append(f'<g><title>{label} · {escape(hours)} {ratio}</title>'
                    f'<text x="0" y="{y+4}" class="dark">{label}</text>'
                    f'<rect x="68" y="{y-5}" width="156" height="10" rx="5" fill="#eeeee9"/>')
        if age is not None:
            width = max(4, min(age, 48) * 3.25)
            rows.append(f'<rect x="68" y="{y-5}" width="{width:.2f}" height="10" rx="5" fill="{color}"/>')
        rows.append(f'<text x="299" y="{y+4}" text-anchor="end" class="{cls}">{ratio or escape(hours)}</text></g>')
    return f'''<figure class="panel"><h2>Source Health</h2>
    <svg class="graph" viewBox="0 0 300 212" role="img" aria-label="Source freshness and healthy boards">
    <defs><pattern id="today" patternUnits="userSpaceOnUse" width="5" height="5">
    <rect width="5" height="5" fill="#dceee3"/><path d="M-1 1l2-2M0 5l5-5M4 6l2-2" stroke="#65a27d" stroke-width="1.6"/>
    </pattern></defs><text x="68" y="27">0h</text><text x="146" y="27" text-anchor="middle" class="late">24h</text>
    <text x="224" y="27" text-anchor="middle" class="bad">48h</text>{"".join(rows)}
    <path d="M146 35V202" stroke="#b87520" stroke-dasharray="3 3"/>
    <path d="M224 35V202" stroke="#c37764" stroke-dasharray="3 3"/></svg></figure>'''


def _recap(root, report, funnel):
    total = collections.Counter()
    for counts in funnel.values():
        total.update(counts)
    stages = "<i>→</i>".join(f'<div><span class="number">{total[key]}</span><small>{title}</small></div>'
                             for key, title in (("saved", "Saved"), ("applications", "Applied"),
                                                ("interviews", "Interview / offer")))
    queue = f"{report.queued} staged" if report.queued else "No pending queue"
    if report.queued is None:
        queue = "Queue unverified"
    split = " · ".join(f"{report.split[key]} {label}" for key, label in
                       (("external_ats", "ATS"), ("easy_apply", "Easy Apply"), ("external_portal", "Portal"))
                       if report.split[key])
    prep = report.prep
    if prep:
        split += ("<br>" if split else "") + f'{prep["filled_ready"]} ready · {prep["hold"]} held · {prep["overflow"]} overflow'
    lines = monitor.frozen_standup(root, report) or monitor.standup(
        report, _value(report.current.saved), _value(report.current.backlog))
    return f'''<footer class="panel"><div class="recap">
    <section class="queue"><h2 class="label">5 PM queue</h2><div class="number">{queue}</div><small>{split}</small></section>
    <section><h2 class="label">All-time conversion</h2><div class="stages">{stages}</div></section></div>
    <div class="chat"><h2 class="label">{icon("preview")}Chat</h2>
    <p>{escape(lines[0])}<br>{escape(lines[1])}</p></div></footer>'''


def render(config, today, preview_path=None, example=None, example_note=None, *, report=None):
    root = Path(config["instance_root"])
    wb = setup.runtime_profile(config)["trackers"]["jobs"]["workbook_id"]
    snap = local_excel.inspect_workbook(config["tracker"]["path"], wb)
    funnel, changes = analytics(root, snap, today)
    report = report or monitor.collect(config, today)
    status, label = ("ok", "Healthy")
    if report.issues:
        status, label = ("blocked", "Blocked") if report.issues[0].blocked else ("partial", "Needs review")
    date = f"{today:%b} {today.day}, {today.year}"
    parts = [f'''<!doctype html><html lang="en"><head><meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1"><meta name="color-scheme" content="light">
    <title>Morning Brief · {date}</title><style>{STYLE}</style></head><body><main>
    <header><div class="brand">{SUNRISE}</div><span class="badge {status}">{label}</span>
    <time datetime="{today}"><span>{today:%A},</span> {date}</time></header>''',
             _hero(report.current), _issues(report.issues), '<div class="charts">',
             _trend(report), _health(report.sources), '</div>', _recap(root, report, funnel)]
    if preview_path:
        parts.append(preview(q.read(preview_path), config["_profile"]["role_policy"]["families"]))
    if example:
        parts.append(strip(example["stages"], example["source"]) + escape(example_note or ""))
    if report.runs:
        parts.append(f'<details class="panel"><summary>Attempt history · {len(report.runs)}</summary>')
        for entry in report.runs:
            parts.append(f'<details><summary>{badge(entry["status"],entry["status"])} '
                         f'{escape(entry["slot"])} · {escape(entry["source"])}</summary>'
                         f'{strip(entry["stages"], entry["source"])}</details>')
        parts.append("</details>")
    return "".join(parts) + "</main></body></html>", changes


def write(config, today, html_out=None):
    report = monitor.collect(config, today)
    html, changes = render(config, today, report=report)
    target = no_symlink(html_out or Path(config["instance_root"]) / "evidence/monitor.html")
    if not html_out:
        target.parent.mkdir(mode=0o700, exist_ok=True)
    fd, temp = tempfile.mkstemp(dir=target.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            out.write(html)
        os.replace(temp, target)
    finally:
        Path(temp).unlink(missing_ok=True)
    return {"dashboard": str(target), "company_increases": changes, "missing_or_unfinished": report.missing}
