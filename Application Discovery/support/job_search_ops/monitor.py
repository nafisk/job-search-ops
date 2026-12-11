"""Read-only, local telemetry shared by the dashboard and the frozen morning brief."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
import datetime as dt
import hashlib
import json
from pathlib import Path
import re
from zoneinfo import ZoneInfo

from . import daily, queue as q, setup

LABELS = {"linkedin": "LinkedIn", "careers_dataset": "Careers", "blind": "Blind",
          "email": "Gmail", "portal": "Portals", "coordinator": "Coordinator"}


@dataclass
class Day:
    saved: int | None = None
    sources: Counter = field(default_factory=Counter)
    staged: int | None = None
    dupes: int | None = None
    applied: int | None = None
    backlog: int | None = None
    cache: float | None = None

    @property
    def excluded(self):
        if self.dupes is not None and self.applied is not None:
            return self.dupes + self.applied
        return None


@dataclass
class Issue:
    icon: str
    label: str
    why: str
    fix: str
    blocked: bool = False
    count: int = 0


@dataclass
class Monitor:
    day: dt.date
    runs: list
    missing: list
    week: dict
    current: Day
    issues: list = field(default_factory=list)
    sources: list = field(default_factory=list)
    queued: int | None = 0
    split: Counter = field(default_factory=Counter)
    prep: Counter = field(default_factory=Counter)


def _time(value):
    try:
        return q.timestamp(value)
    except q.ProtocolError:
        return None


def _count(value):
    return value if type(value) is int and value >= 0 else None


def _read(path):
    return q.read(path) if path.is_file() else {}


def history(root):
    """Join stage and count records by attempt ID, retaining both kinds of evidence."""
    runs = {}
    metrics = root / "evidence/metrics.jsonl"
    if metrics.exists():
        for line in metrics.read_text().splitlines():
            if not line.strip():
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                runs["damaged-log"] = dict(source="metrics log", slot="Unreadable entry",
                                            status="failed", stages={}, started="")
                continue
            key = entry.get("run_id") if isinstance(entry, dict) else None
            if not isinstance(key, str) or not key:
                continue
            status = entry.get("status") or entry.get("outcome")
            result = {"complete": "ok", "complete_with_exceptions": "partial"}.get(status, status or "unknown")
            if result == "ok" and (entry.get("gmail_coverage_gap") or entry.get("gmail_gap") or entry.get("gmail_status") == "unavailable"):
                result = "partial"
            runs[key] = dict(run_id=key, source=entry.get("source") or key.split("-")[0],
                             slot=entry.get("slot_key") or entry.get("recorded_at", "")[:16],
                             status=result, stages={}, started=entry.get("recorded_at", ""), metrics=entry)
    for path in (root / "state/run-health").glob("*.json"):
        run = q.read(path)
        key = run["run_id"]
        runs[key] = dict(run, metrics=runs.get(key, {}).get("metrics", {}))
    return sorted(runs.values(), key=lambda r: _time(r["started"]) or dt.datetime.min.replace(tzinfo=dt.timezone.utc),
                  reverse=True)


def gaps(root, runs, now=None):
    plan = _read(root / "monitor-slots.json")
    if not plan:
        return []
    now = (now or q.timestamp(q.now())).astimezone(ZoneInfo(plan["timezone"]))
    since = q.timestamp(plan["effective_at"])
    missing = []
    for offset in range(7):
        day = now.date() - dt.timedelta(days=offset)
        for hhmm, source in plan["slots"].items():
            slot = f"{day}-{hhmm}"
            due = dt.datetime.strptime(slot, "%Y-%m-%d-%H%M").replace(tzinfo=now.tzinfo)
            if due < since or now < due + dt.timedelta(minutes=45):
                continue
            match = next((r for r in runs if r["slot"] == slot and r["source"] == source), None)
            if not match or match["status"] == "running":
                missing.append(f"{slot} · {source}")
    return missing


def _morning(root, wb, day, runs):
    attempts = [r for r in runs if r["slot"] == f"{day}-0600" and r["source"] == "coordinator"]
    result = Day()
    if not attempts:
        return result
    # Use distinct verified writes first. A retried metrics entry is not another save.
    writes = list(daily.saved_runs(root, wb, str(day), attempts))
    metrics = next((r["metrics"] for r in attempts if r["metrics"]), {})
    if writes:
        for write in writes:
            result.sources.update(write["sources"])
        result.saved = result.sources.total()
    else:
        result.saved = _count(metrics.get("new_roles"))
        split = metrics.get("new_roles_by_source") or {}
        if isinstance(split, dict) and all(_count(v) is not None for v in split.values()) and sum(split.values()) == result.saved:
            result.sources.update(split)
    result.backlog = _count(metrics.get("backlog_roles"))
    result.staged = _count(metrics.get("staged"))
    result.dupes = _count(metrics.get("duplicates"))
    result.applied = _count(metrics.get("already_applied"))
    # These dispositions concern intake only. Brief suppression includes older backlog.
    dispositions = Counter()
    for rid in ([w["run_id"] for w in writes] or [attempts[0]["run_id"]]):
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,159}", rid):
            continue
        path = root / "evidence/runs" / rid / "coordinator/dedup-and-exclusions.json"
        if path.is_file() and path.resolve().is_relative_to(root.resolve()):
            items = q.read(path)
            if isinstance(items, list):
                dispositions["present"] += 1
                for item in items:
                    reason = item.get("disposition", "")
                    if reason.startswith("duplicate"):
                        dispositions["duplicate"] += 1
                    elif reason == "already_applied":
                        dispositions["applied"] += 1
    if dispositions:
        result.dupes, result.applied = dispositions["duplicate"], dispositions["applied"]
    if result.saved is not None and result.excluded is not None and result.staged is None:
        result.staged = result.saved + result.excluded
    return result


def _collectors(config, report):
    root = Path(config["instance_root"])
    day = report.day
    # The 17:00 handoff belongs to tomorrow. Never count a consumed or unverifiable packet.
    if (root / "staging/linkedin/slots" / f"{day}-1700.json").is_file():
        evening = daily.inputs(config, str(day + dt.timedelta(days=1)))["collector_slots"][0]
        if evening.get("status") == "unverified":
            report.queued = None
            report.issues.append(Issue("clock", "5 PM Queue", "Unverified", "Check packet", True))
        elif evening.get("consumed") is False:
            packet = daily.verified(Path(evening["packet"]), dict(path=evening["packet"], sha256=evening["sha256"]))
            report.queued = evening["staged"]
            report.split.update(j.get("apply_type") for j in packet["jobs"])
    current = report.current
    if current.staged is None and current.saved is not None and (root / "staging").exists():
        intake = daily.inputs(config, str(day))
        if all("staged" in slot for slot in intake["collector_slots"]):
            current.staged = intake["staged_verified"]
    for run in report.runs:
        if run["source"] == "linkedin" and run["slot"].startswith(f"{day}-"):
            rate = run["metrics"].get("seen_cache_hit_rate")
            if type(rate) in (float, int) and 0 <= rate <= 1:
                current.cache = rate
                break


def _boards(root, name):
    data = _read(root / "state" / name)
    boards = data.get("boards", {})
    failures = Counter()
    for board in boards.values():
        status = board.get("status")
        code = board.get("last_http_status")
        error = type(code) is int and 400 <= code <= 599
        if status in (None, "healthy") and not (error or board.get("consecutive_failures") or board.get("failure_class")):
            continue
        provider = str(board.get("provider") or "ATS").replace("-", " ").title()
        if status == "quarantined":
            why, fix = "Quarantined", "Review board"
        else:
            why = f"HTTP {code}" if error else "Fetch failed"
            fix = "Review board" if status == "needs_repair" else "Auto-retry"
        failures[provider, why, fix] += 1
    ratio = f"{len(boards) - failures.total()}/{len(boards)}" if boards else ""
    return data.get("updated_at"), ratio, failures


def _sources(config, report, cp, now):
    root = Path(config["instance_root"])
    selected = config.get("discovery", {})
    modules = config.get("modules", {})
    sources = cp.get("sources", {})
    latest = {}
    for run in report.runs:
        latest.setdefault(run["source"], run)
    central = latest.get("coordinator", {})
    stages = central.get("stages", {})
    metrics = central.get("metrics", {})

    def add(label, stamp, ratio="", blocked=False):
        checked = _time(stamp)
        age = (now - checked).total_seconds() / 3600 if checked and checked <= now else None
        report.sources.append((label, age, ratio, blocked))
        icon = {"Gmail": "mail", "Calendar": "calendar"}.get(label, "board")
        if blocked:
            reason = "Unavailable" if age is None else f"Detached ({int(age)}h)"
            report.issues.append(Issue(icon, label, reason, "Reconnect", True))
        elif age is None or age > 24:
            reason = "No scan" if age is None else f"{int(age)}h stale"
            report.issues.append(Issue(icon, label, reason, "Next scan", age is None or age >= 48))

    marker = root / "staging/linkedin/slots"
    linked = latest.get("linkedin", {})
    stamps = [linked.get("finished"), linked.get("metrics", {}).get("recorded_at"),
              sources.get("linkedin", {}).get("checked_at")]
    last = max((p for p in marker.glob("*.json") if p.stem[:10] <= str(report.day)), default=None)
    if last:
        slot = q.read(last)
        if slot.get("terminal"):
            stamps.append(slot.get("updated_at"))
    if selected.get("linkedin", bool(last or linked or "linkedin" in sources)):
        stamp = max((t for t in map(_time, stamps) if t and t <= now), default=None)
        add("LinkedIn", stamp.isoformat() if stamp else None,
            blocked=linked.get("status") in ("blocked", "failed") or stages.get("linkedin") == "blocked")
    failures = Counter()
    for key, filename, enabled in (("careers_dataset", "top-500-health.json", selected.get("careers_dataset")),
                                    ("blind", "board-health.json", modules.get("blind"))):
        if enabled is False or (not enabled and not (root / "state" / filename).exists()):
            continue
        stamp, ratio, problems = _boards(root, filename)
        add(LABELS[key], stamp, ratio, stages.get("careers" if key == "careers_dataset" else key) == "blocked")
        failures.update(problems)
    for (provider, why, fix), count in failures.most_common():
        report.issues.append(Issue("board", provider, why, fix, fix == "Review board", count))

    mail = _read(root / "state/applied-history.json")
    if (selected.get("email") or config.get("tracking", {}).get("gmail") or mail.get("last_gmail_sync_at")
            or "email" in sources or metrics.get("gmail_gap") or metrics.get("gmail_status")
            or any(stages.get(s) in ("blocked", "failed") for s in ("alerts", "receipts"))):
        coverage = str(sources.get("email", {}).get("coverage", ""))
        blocked = (any(stages.get(s) in ("blocked", "failed") for s in ("alerts", "receipts"))
                   or bool(metrics.get("gmail_gap")) or metrics.get("gmail_status") == "unavailable"
                   or (coverage.startswith(("unavailable", "blocked")) and stages.get("alerts") != "ok"))
        add("Gmail", mail.get("last_gmail_sync_at"), blocked=blocked)
    calendar = root.parent.parent / "gmail-calendar-scan/state.json"
    if not calendar.parent.is_dir():
        calendar = root.parent / "gmail-calendar-scan/state.json"
    if calendar.is_file() or calendar.parent.is_dir() or modules.get("calendar"):
        try:
            scan = _read(calendar)
            cutoff = scan.get("last_successful_cutoff")
        except (OSError, ValueError, AttributeError):
            cutoff = None
        add("Calendar", cutoff)


def _delivery(root, report, cp):
    confirmed = set()
    pending = set()
    for path in (root / "state/delivery").glob("*.json"):
        item = q.read(path)
        intent = item.get("delivery_intent") or {}
        channel = intent.get("channel")
        if not channel:
            continue
        for kind in (("chat", "email") if channel == "both" else (channel,)):
            if item.get("status") == "delivered" or kind in item.get("delivery_receipts", {}):
                confirmed.add((item.get("brief_id"), kind))
            else:
                pending.add(kind)
    for key, kind in (("report", "chat"), ("companion_email", "email")):
        receipt = cp.get(key) or {}
        if not receipt:
            continue
        identity = (receipt.get("brief_id") or cp.get("last_run_id"), kind)
        if receipt.get("status") == "delivered":
            confirmed.add(identity)
        elif receipt.get("status") not in ("skipped", "disabled", "not_requested") and identity not in confirmed:
            pending.add(kind)
    seen = set()
    for run in report.runs:
        if run["status"] == "running" or (run["source"], run["slot"]) in seen:
            continue
        seen.add((run["source"], run["slot"]))
        for kind in ("chat", "email"):
            status = run["stages"].get(kind) or run["metrics"].get(kind + "_status")
            if kind == "email":
                status = run["metrics"].get("companion_email_status", status)
            if status in (None, "ok", "delivered", "confirmed", "skipped", "disabled", "not_requested"):
                continue
            if (run.get("run_id"), kind) not in confirmed:
                pending.add("5 PM Chat" if kind == "chat" and run["slot"].endswith("-1700") else kind)
    for kind in sorted(pending):
        email = kind == "email"
        report.issues.append(Issue("mail" if email else "chat", kind.title() if kind.islower() else kind,
                                   "Unconfirmed", "Check Sent" if email else "Check thread"))


def collect(config, day):
    root = Path(config["instance_root"])
    plan = _read(root / "monitor-slots.json")
    tz = ZoneInfo(plan.get("timezone") or config["_profile"]["timezone"])
    now = q.timestamp(q.now()).astimezone(tz)
    if day != now.date():
        now = dt.datetime.combine(day, dt.time.max, tz)
    since = _time(plan.get("effective_at"))
    start = day - dt.timedelta(days=6)
    if since:
        start = max(start, since.astimezone(tz).date())
    runs = [r for r in history(root) if not r["started"] or
            (since or dt.datetime.min.replace(tzinfo=tz)) <= (_time(r["started"]) or now) <= now]
    wb = setup.runtime_profile(config)["trackers"]["jobs"]["workbook_id"] if runs else None
    week = {}
    for offset in range(7):
        date = start + dt.timedelta(days=offset)
        week[date] = _morning(root, wb, date, runs) if date <= day else Day()
    report = Monitor(day, runs, gaps(root, runs, now), week, week.get(day, Day()))
    cp = _read(root / "checkpoints/discovery.json")
    if report.current.backlog is None:
        report.current.backlog = _count(cp.get("save", {}).get("backlog_roles"))
    if report.current.backlog is None:
        report.current.backlog = _count(_read(root / "state/candidate-snapshot.json").get("candidate_count"))
    _collectors(config, report)
    _sources(config, report, cp, now)
    _delivery(root, report, cp)
    for source in ("coordinator", "careers_dataset", "linkedin"):
        latest = next((r for r in runs if r["source"] == source), None)
        if latest and latest["status"] in ("blocked", "failed") and not any(
                i.label == LABELS[source] and i.blocked for i in report.issues):
            report.issues.append(Issue("clock", LABELS[source], latest["status"].title(), "Check run", True))
    for gap in report.missing:
        slot, source = gap.split(" · ")
        unfinished = any(r["slot"] == slot and r["source"] == source for r in runs)
        reason = "Unfinished" if unfinished else "Missing"
        report.issues.append(Issue("clock", LABELS.get(source, "Run"), f"{reason} {slot[5:10]} {slot[-4:-2]}:{slot[-2:]}",
                                   "Resume run" if unfinished else "Check schedule", True))
    path = root / "state/preparation.json"
    if not path.exists():
        report.issues.append(Issue("prep", "Auto-Prep", "No state", "6 AM run"))
    else:
        report.prep.update(row["state"] for row in q.read(path).values())
        if report.prep["hold"] or report.prep["overflow"]:
            holds, overflow = report.prep["hold"], report.prep["overflow"]
            reason = f"{holds} held" if holds else f"{overflow} overflow"
            report.issues.append(Issue("prep", "Auto-Prep", reason, "Review holds" if holds else "Carry forward"))
    report.issues.sort(key=lambda item: not item.blocked)
    return report


def standup(report, saved, backlog):
    """Only aggregate counts and fixed labels can cross into a delivery body."""
    alerts = []
    for label in ("Gmail", "Calendar", "LinkedIn", "Careers", "Blind"):
        issue = next((i for i in report.issues if i.label == label and not i.count and i.icon != "clock"), None)
        if issue:
            alerts.append(label + (" stale" if issue.why.endswith(" stale") else " unavailable"))
    boards = sum(i.count for i in report.issues)
    throttled = sum(i.count for i in report.issues if i.why == "HTTP 429")
    if boards:
        alerts.insert(1, f"{boards} board{'s' if boards != 1 else ''} " + ("429" if throttled == boards else "flagged"))
    if any(i.icon == "clock" and i.why in ("Blocked", "Failed") for i in report.issues):
        alerts.insert(0, "run blocked")
    if report.queued is None:
        alerts.append("queue unverified")
    if report.missing:
        alerts.append(f"{len(report.missing)} overdue")
    if any(i.why == "Unconfirmed" for i in report.issues):
        alerts.append("delivery unconfirmed")
    if any(i.icon == "prep" for i in report.issues):
        alerts.append("check prep")
    if len(alerts) > 3:
        alerts = alerts[:2] + [f"+{len(alerts) - 2} more"]
    staged = report.current.staged
    intake = f" ({staged} staged)" if staged is not None else ""
    queue = f"{report.queued} queued" if report.queued is not None else "check queue"
    return [f"Daily Standup · {report.day:%b} {report.day.day} · {saved} saved{intake} · {backlog} backlog",
            ("Alerts · " + " · ".join(alerts) if alerts else "All systems healthy") + f" · Next · {queue}"]


def frozen_standup(root, report):
    """Prefer the actual verified morning lines even when health has changed since delivery."""
    for attempt in report.runs:
        rid = attempt.get("run_id", "")
        if (attempt["source"] != "coordinator" or attempt["slot"] != f"{report.day}-0600"
                or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,159}", rid)):
            continue
        folder = root / "evidence/runs" / rid / "coordinator/brief"
        path = folder / "public-snapshot.json"
        if not path.is_file() or not path.resolve().is_relative_to(root.resolve()):
            continue
        proof = _read(folder / "pre-send-verification.json")
        raw = path.read_bytes()
        if proof.get("chat_and_mime_match") is True and proof.get("snapshot_sha256") == hashlib.sha256(raw).hexdigest():
            snapshot = json.loads(raw)
            if snapshot.get("run_date") == str(report.day) and snapshot.get("standup"):
                return snapshot["standup"]
    return None
