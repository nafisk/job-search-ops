"""Offline regression coverage for the morning monitor and one frozen scorecard."""
import datetime as dt
import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET
import re

from job_search_ops import daily, dashboard, local_excel, monitor, queue as q, report_helpers as brief, setup
from job_search_ops.__main__ import parser, run_command

DAY = dt.date(2031, 4, 30)
NOW = f"{DAY}T18:00:00Z"


class MonitorTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.root = self.base / "data/instance"
        self.folder = self.root / "evidence/runs/am/coordinator"
        self.out = self.folder / "brief"
        self.calendar = self.base / "gmail-calendar-scan/state.json"
        self.book = self.base / "book.xlsx"
        self.book.write_bytes(b"local tracker")
        profile = q.read(Path(__file__).resolve().parents[1] / "config/legacy/profile.json")
        self.cfg = dict(instance_root=str(self.root), tracker=dict(provider="local_xlsx", path=str(self.book)),
                        _profile=dict(timezone="UTC", identity=profile["identity"], role_policy=dict(families=[])))
        for mock in (patch.object(q, "now", return_value=NOW),
                     patch.object(setup, "runtime_profile", return_value={"trackers": {"jobs": {"workbook_id": "book"}}}),
                     patch.object(local_excel, "inspect_workbook"),
                     patch.object(dashboard, "analytics", return_value=({"blind": dict(saved=48, applications=8, interviews=2)}, []))):
            mock.start()
            self.addCleanup(mock.stop)
        self.plan = dict(timezone="UTC", effective_at=f"{DAY}T00:01:00Z", slots={})
        q.atomic(self.root / "monitor-slots.json", self.plan)
        q.atomic(self.root / "state/preparation.json", {})
        self.role = dict(company="Example", title="Engineer", url="https://example.org/jobs/1",
                         referral_available=False, prior_preparation=False, possible_prior_application=False)
        self.prior = dict(self.role, url="https://example.org/jobs/2")
        self.proof = dict(rows=[self.role, self.prior], workbook_sha256=hashlib.sha256(self.book.read_bytes()).hexdigest())

    def metrics(self, source="coordinator", hour="0600", rid="am", **extra):
        brief.log_metrics(self.root, dict(run_id=rid, slot_key=f"{DAY}-{hour}", source=source,
                                          recorded_at=f"{DAY}T{hour[:2]}:10:00Z", status="complete", **extra))

    def page(self):
        return dashboard.render(self.cfg, DAY)[0]

    def test_baseline_keeps_backlog_and_conversion_without_reviving_old_saves(self):
        q.atomic(self.root / "checkpoints/discovery.json", {"save": dict(backlog_roles=42, new_roles=99)})
        q.atomic(self.root / "monitor-slots.json", dict(self.plan, effective_at=f"{DAY}T17:50:00Z",
                                                       slots={"0600": "coordinator", "1700": "linkedin"}))
        page = self.page()
        for mark in ("Morning Brief", "Apr 30, 2031", "— <em>saved", "42</span>Backlog", "48</span><small>Saved",
                     "No pending queue", "All systems healthy", "May 1", "7-Day Saves &amp; Exclusions",
                     "Source Health", "#FAF8F5", "#E7E5E0", "#15803D", "#B45309", "#BE123C"):
            self.assertIn(mark, page)
        self.assertNotIn("99 <em>", page)
        self.assertNotIn("Attempt history", page)
        self.assertEqual(page.count('stroke-dasharray="3 4"'), 7)
        self.assertEqual(page.count('<svg class="graph"'), 2)
        self.assertNotIn(str(self.root), page)
        self.assertNotIn(self.cfg["_profile"]["identity"]["report_recipient"], page)
        self.assertNotIn("<script", page)
        for svg in re.findall(r"<svg.*?</svg>", page, re.S):
            ET.fromstring(svg)
        self.metrics(new_roles=99)
        self.assertEqual(self.page(), page)

    def test_receipt_precedence_metrics_join_exclusions_and_verified_evening_queue(self):
        self.metrics(new_roles=88, backlog_roles=12, suppressed_applied_count=77)
        self.metrics("linkedin", "0500", "feed", seen_cache_hit_rate=.725)
        q.atomic(self.root / "state/run-health/am.json", dict(run_id="am", slot=f"{DAY}-0600",
                 status="ok", source="coordinator", started=f"{DAY}T06:00:00Z", stages={"tracker": "ok"}))
        q.atomic(self.folder / "local-sync-receipt.json", dict(workbook_id="book", verified_at=NOW,
                 status="saved", receipt_id="receipt", new_jobs=[dict(job_key=k, source=v) for k, v in
                 enumerate(["linkedin", "linkedin", "careers_dataset"])]))
        q.atomic(self.folder / "dedup-and-exclusions.json", [dict(disposition="duplicate_existing_workbook"),
                                                            dict(disposition="already_applied")])
        q.atomic(self.root / f"staging/linkedin/slots/{DAY}-1700.json", dict(terminal=True, updated_at=NOW))
        packet = self.base / "packet.json"
        q.atomic(packet, dict(jobs=[dict(apply_type="external_ats"), dict(apply_type="easy_apply")]))
        evening = dict(packet=str(packet), sha256=hashlib.sha256(packet.read_bytes()).hexdigest(),
                       staged=2, consumed=False)
        with patch.object(daily, "inputs", return_value=dict(collector_slots=[evening])) as inputs:
            page = self.page()
            inputs.assert_called_once_with(self.cfg, str(DAY + dt.timedelta(days=1)))
            evening["consumed"] = True
            self.assertIn("No pending queue", self.page())
        for text in ("3 <em>saved", "2</b> LinkedIn", "1</b> Careers", "60.0%", "72.5%", "12</span>Backlog",
                     "5 staged", "1</b> dupes", "1</b> applied", "3 saved · 2 excluded", "1 ATS · 1 Easy Apply",
                     "<details class=\"panel\"><summary>Attempt history · 2", "2 queued"):
            self.assertIn(text, page)
        self.assertEqual(page.count('stroke-dasharray="3 4"'), 6)
        self.assertNotIn("<details open", page)

    def test_unverified_evening_is_not_reported_as_empty(self):
        q.atomic(self.root / f"staging/linkedin/slots/{DAY}-1700.json", dict(terminal=False))
        page = self.page()
        self.assertIn("Queue unverified", page)
        self.assertIn("Check packet", page)
        self.assertNotIn("No pending queue", page)
        self.assertNotIn("0 queued", page)

    def test_zero_is_observed_and_rolls_forward(self):
        q.atomic(self.root / "monitor-slots.json", dict(self.plan, effective_at="2030-01-01T00:00:00Z"))
        self.metrics(new_roles=0, staged=0, duplicates=0, already_applied=0)
        page = self.page()
        self.assertIn("0 <em>saved", page)
        self.assertIn("—</span>Yield", page)
        self.assertIn("Apr 24", page)
        self.assertEqual(page.count('stroke-dasharray="3 4"'), 6)

    def test_calendar_mail_boards_delivery_and_preparation(self):
        q.atomic(self.root / "state/applied-history.json", dict(last_gmail_sync_at="2031-04-29T15:00:00Z"))
        q.atomic(self.calendar, dict(last_successful_cutoff="2031-04-28T15:00:00Z"))
        blocked = dict(provider="workday", status="transient_retry", last_http_status=429)
        q.atomic(self.root / "state/top-500-health.json", dict(updated_at=NOW,
                 boards=dict(a=blocked, b=blocked, c=dict(status="healthy"))))
        q.atomic(self.root / "state/board-health.json", dict(updated_at=NOW, boards=dict(
                 x=dict(provider="other", status="quarantined"), y=dict(provider="lever", status="needs_repair"))))
        q.atomic(self.root / "state/delivery/test.json", dict(status="sending", delivery_intent=dict(channel="both"),
                                                           delivery_receipts=dict(chat={})))
        q.atomic(self.root / "state/preparation.json", {k: dict(state=k) for k in ("hold", "overflow", "filled_ready")})
        page = self.page()
        for label in ("27h stale", "51h stale", "1/3", "0/2", "Workday <span>(2)", "HTTP 429", "Auto-retry",
                      "Quarantined", "Fetch failed", "Check Sent", "1 ready · 1 held · 1 overflow", 'class="blocked"'):
            self.assertIn(label, page)
        self.assertNotIn("Check thread", page)
        self.assertNotIn("All systems healthy", page)
        self.calendar.write_text("corrupt")
        self.assertIn("No scan", self.page())

    def test_slots_grace_and_recovery_are_local_and_inclusive(self):
        q.atomic(self.root / "monitor-slots.json", dict(timezone="America/New_York", effective_at=f"{DAY}T17:00:01Z",
                 slots={"1300": "linkedin", "1315": "coordinator", "1316": "linkedin"}))
        self.assertIn("Missing 04-30 13:15", self.page())
        self.assertEqual(monitor.gaps(self.root, []), [f"{DAY}-1315 · coordinator"])
        attempt = dict(slot=f"{DAY}-1315", started=f"{DAY}T17:16:00Z", status="running",
                       run_id="first", source="coordinator", stages={})
        q.atomic(self.root / "state/run-health/first.json", attempt)
        self.assertIn("Unfinished 04-30 13:15", self.page())
        q.atomic(self.root / "state/run-health/retry.json", dict(attempt, run_id="retry", started=NOW,
                                                                status="ok", stages={"chat": "unknown"}))
        self.assertNotIn("Unfinished", self.page())
        self.assertIn("Check thread", self.page())

    def test_html_out_preserves_default_and_uses_private_permissions(self):
        original = self.root / "evidence/monitor.html"
        original.parent.mkdir()
        original.write_text("preserved")
        target = self.base / "dry.html"
        args = parser().parse_args(["ops-dashboard", "--config", "cfg", "--as-of", str(DAY), "--html-out", str(target)])
        with patch("job_search_ops.__main__.load_config", return_value=self.cfg):
            result, code = run_command(args)
        self.assertEqual((code, result["dashboard"], result["missing_or_unfinished"]), (0, str(target), []))
        self.assertEqual(original.read_text(), "preserved")
        self.assertEqual(target.stat().st_mode & 0o777, 0o600)
        self.assertEqual(target.read_text(), self.page())
        dashboard.write(self.cfg, DAY)
        self.assertEqual(original.read_text(), target.read_text())

    def freeze(self, standup=True):
        self.metrics(new_roles=1, staged=2, duplicates=1, already_applied=0, backlog_roles=1,
                     gmail_gap="private-debug-value")
        payload = dict(roles=[self.role], backlog_roles=[self.prior], cooloff_releases=[], standup="untrusted-input")
        path = self.folder / "input.json"
        q.atomic(path, payload)
        args = parser().parse_args(["render-brief", "--config", "cfg", "--run-date", str(DAY), "--input", str(path),
                                    "--out-dir", str(self.out), "--operational-note", str(self.root),
                                    "--no-filter-applied"] + (["--standup"] if standup else []))
        with patch("job_search_ops.__main__.load_config", return_value=self.cfg):
            run_command(args)
        return q.read(self.out / "public-snapshot.json")

    def test_one_scorecard_frozen_across_all_formats_and_monitor(self):
        lines = self.freeze()["standup"]
        self.assertEqual(lines, ["Daily Standup · Apr 30 · 1 saved (2 staged) · 1 backlog",
                                 "Alerts · Gmail unavailable · Next · 0 queued"])
        for mime, name in brief.BODY_FILES.items():
            body = (self.out / name).read_text()
            self.assertEqual(body.count(lines[0]), 1)
            self.assertEqual(body.count(lines[1]), 1)
            self.assertIn(self.role["url"], body)
            self.assertIn(self.prior["url"], body)
            self.assertNotIn("untrusted-input", body)
            self.assertNotIn("private-debug-value", body)
            if mime != "text/markdown":
                self.assertNotIn(str(self.root), body)
        q.atomic(self.calendar, {})
        proof = brief.verify_brief(self.cfg, self.out, self.proof)
        self.assertEqual(proof["roles_verified"], 2)
        self.assertIn("<br>".join(lines), self.page())
        with self.assertRaises(q.ProtocolError):
            brief.verify_brief(self.cfg, self.out, dict(rows=[self.role]))

    def test_reject_changed_duplicate_missing_or_injected_scorecard(self):
        lines = self.freeze()["standup"]
        for name in brief.BODY_FILES.values():
            path = self.out / name
            original = path.read_text()
            for replacement in ("", "changed", lines[1] * 2, lines[1] + " extra"):
                with self.subTest(name=name, replacement=replacement), self.assertRaises(q.ProtocolError):
                    path.write_text(original.replace(lines[1], replacement))
                    brief.verify_brief(self.cfg, self.out, self.proof)
            path.write_text(original)
        snapshot = q.read(self.out / "public-snapshot.json")
        snapshot["standup"][1] = "changed"
        q.atomic(self.out / "public-snapshot.json", snapshot)
        with self.assertRaises(q.ProtocolError):
            brief.verify_brief(self.cfg, self.out, self.proof)

    def test_no_flag_keeps_legacy_bodies_and_snapshot(self):
        self.assertNotIn("standup", self.freeze(False))
        self.assertNotIn("file_sha256", q.read(self.out / "report-subject.json"))
        for name in brief.BODY_FILES.values():
            self.assertNotIn("Daily Standup", (self.out / name).read_text())
        self.assertTrue(brief.verify_brief(self.cfg, self.out, self.proof)["chat_and_mime_match"])
