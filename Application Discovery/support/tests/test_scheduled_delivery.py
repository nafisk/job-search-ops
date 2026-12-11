"""Deterministic scheduled intake, frozen brief, delivery and preparation regressions."""
import copy
import datetime as dt
import hashlib
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from job_search_ops import applied_cache, daily, dashboard, local_excel, operations as ops
from job_search_ops import queue as q, report_helpers as report, setup, sheets
from job_search_ops.__main__ import parser, run_command
from test_pipeline import packet


DAY = dt.date(2026, 12, 11)
NOW = "2026-12-11T11:20:00Z"
PROFILE = {"trackers": {"jobs": {"workbook_id": "workbook"}}}


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


class ScheduledTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.book = self.root / "jobs.xlsx"
        self.book.write_bytes(b"reopened workbook")
        self.cfg = dict(instance_root=str(self.root), tracker=dict(path=str(self.book), provider="local_xlsx"),
                        report=dict(delivery="chat"),
                        _profile=dict(role_policy=dict(families=[]), timezone="America/New_York",
                                      identity=dict(report_recipient="test@example.org")))
        self.folder = self.root / "evidence/runs/morning/coordinator/brief"
        self.job = dict(company="A & B", title="Software Engineer", url="https://example.org/job/1",
                        referral_available=False, possible_prior_application=False, prior_preparation=False)
        self.candidate = dict(company=self.job["company"], title=self.job["title"], posting_url=self.job["url"],
                              canonical_job_key="key", referral_available=False,
                              application_evidence_status="unapplied_local_only")
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.clock = self.stack.enter_context(patch.object(q, "now", return_value=NOW))

    def render(self):
        self.rows = [dict(self.job, canonical_job_key="key"),
                     dict(self.job, company="Another", url="https://example.org/job/2", referral_available=True),
                     dict(self.job, company="Third", url="https://example.org/job/3", possible_prior_application=True),
                     dict(self.job, company="Fourth", url="https://example.org/job/4", prior_preparation=True,
                          possible_prior_application=True)]
        report.render_brief(self.cfg, str(DAY), {"roles": self.rows[:2], "backlog_roles": self.rows[2:]},
                            self.folder, filter_applied=False)
        self.proof = dict(rows=self.rows, workbook_sha256=sha(self.book))
        self.verified = report.verify_brief(self.cfg, self.folder, self.proof)

    def native(self):
        item = dict(type="assistant_message", runId="run", sourceThreadId="central", status="completed",
                    text=(self.folder / "chat-report.md").read_text().rstrip("\n"), createdBy="agent",
                    position=8, messageId="message:provider%3A1", itemId="item", textTruncated=False,
                    visibility="local", updatedAt="2026-12-11T11:18:00.000Z")
        return dict(thread=dict(threadId="central", activeRunId=None), hasMore=False,
                    items=[item, dict(item, position=3, messageId="comment", text="Working")],
                    recentRuns=[dict(runId="run", status="completed", completedAt="2026-12-11T11:18:00.010Z")])

    def delivery(self):
        return dict(channel="chat", thread_id="central", snapshot_path=str(self.folder / "public-snapshot.json"),
                    chat_body_path=str(self.folder / "chat-report.md"), body_sha256=self.verified["body_sha256"],
                    snapshot_sha256=self.verified["snapshot_sha256"])

    def test_t3_only_final_completed_local_message_counts(self):
        self.render()
        self.clock.return_value = "2026-12-11T11:16:00Z"
        q.prepare_brief(self.root, "daily")
        q.mark_brief_sending(self.root, "daily", self.delivery())
        self.clock.return_value = NOW

        def confirm(native, **extras):
            evidence = dict(native_chat_readback={"structuredContent": native}, verified_at=NOW, **extras)
            return q.confirm_brief_delivery(self.root, "daily", evidence)

        for field, value in (("phase", "commentary"), ("status", "running"), ("type", "user_message"),
                             ("visibility", "inherited"), ("textTruncated", True), ("text", "different"),
                             ("sourceThreadId", "wrong"), ("runId", "other"), ("subagentId", "child"),
                             ("updatedAt", "2026-12-10T11:00:00Z")):
            with self.subTest(field=field):
                raw = self.native()
                raw["items"][0][field] = value
                self.assertRaises(q.ProtocolError, confirm, raw)
        for section, field, value in (("thread", "threadId", "wrong"), ("thread", "activeRunId", "run"),
                                      ("run", "status", "running"), ("run", "completedAt", None),
                                      ("run", "completedAt", "2026-12-12T11:00:00Z")):
            raw = self.native()
            (raw["thread"] if section == "thread" else raw["recentRuns"][0])[field] = value
            self.assertRaises(q.ProtocolError, confirm, raw)
        raw = self.native()
        raw["items"].append(dict(raw["items"][0], position=10, messageId="later", text="Actual final"))
        self.assertRaises(q.ProtocolError, confirm, raw)
        self.assertRaises(q.ProtocolError, confirm, dict(self.native(), hasMore=True))
        isolated = self.native()
        isolated["thread"]["itemCount"] = 21
        isolated["items"] = isolated["items"][:1]
        self.assertRaises(q.ProtocolError, confirm, isolated)
        self.assertRaises(q.ProtocolError, confirm, self.native(), body_sha256="bad")
        self.assertRaises(q.ProtocolError, confirm, self.native(), snapshot_sha256="bad")
        self.assertEqual(confirm(self.native())["delivery_evidence"]["message_id"], "message:provider%3A1")

    def test_historical_import_exact_receipts_no_replay_or_partial_write(self):
        self.render()
        saved = dict(status="saved", workbook_id="workbook", verified_at="2026-12-11T11:00:00Z",
                     new_jobs=[dict(self.job, job_key="key")])
        for key in ("one", "two"):
            q.atomic(self.root / f"state/writer/receipts/{key}.json", dict(saved, receipt_id=key))
        manifest = dict(resources={k: dict(status="verified", resource_id=v) for k, v in
                                   [("tracker:tracker", "workbook"), ("chat:central", "central")]})
        evidence = dict(receipt_ids=["one"], attempted_at="2026-12-11T11:16:00Z", verified_at=NOW,
                        delivery=self.delivery(), native_chat_readback=self.native())
        path = self.root / "historical.json"
        args = parser().parse_args(["brief-reconcile", "--config", "config.json", "--brief", "external",
                                    "--evidence", str(path)])
        with patch.object(setup, "load_instance", return_value=manifest), \
                patch("job_search_ops.__main__.load_config", return_value=self.cfg):
            for change in (dict(receipt_ids=["unknown"]), dict(receipt_ids=["one", "one"]),
                           dict(attempted_at="2026-12-11T10:00:00Z"), dict(native_chat_readback={}),
                           dict(delivery=dict(self.delivery(), channel="email")),
                           dict(delivery=dict(self.delivery(), thread_id="other")),
                           dict(delivery=dict(self.delivery(), snapshot_sha256="bad"))):
                q.atomic(path, dict(evidence, **change))
                self.assertRaises(q.ProtocolError, run_command, args)
                self.assertEqual(list((self.root / "state/delivery").glob("*.json")), [])
            q.atomic(path, evidence)
            result, code = run_command(args)
            self.assertEqual((code, result["status"], result["receipt_ids"]), (0, "delivered", ["one"]))
            self.assertRaises(q.ProtocolError, run_command, args)
            self.assertRaises(q.ProtocolError, q.reconcile_delivery, self.cfg, "again", evidence)
            self.assertRaisesRegex(q.ProtocolError, "already acknowledged", q.reconcile_delivery,
                                   self.cfg, "reuse", dict(evidence, receipt_ids=["two"]))
            self.assertEqual(q.prepare_brief(self.root, "next")["receipt_ids"], ["two"])
            self.assertRaisesRegex(q.ProtocolError, "reserved", q.reconcile_delivery,
                                   self.cfg, "conflict", dict(evidence, receipt_ids=["two"]))

    def test_dual_channel_reconciliation_requires_both_before_writing(self):
        self.render()
        self.cfg["report"]["delivery"] = "both"
        q.atomic(self.root / "state/writer/receipts/one.json",
                 dict(status="saved", workbook_id="workbook", verified_at="2026-12-11T11:00:00Z",
                      receipt_id="one", new_jobs=[dict(self.job, job_key="key")]))
        manifest = dict(resources={k: dict(status="verified", resource_id=v) for k, v in
                                   [("tracker:tracker", "workbook"), ("chat:central", "central")]})
        delivery = dict(self.delivery(), channel="both", recipient="test@example.org", subject="Daily",
                        plain_body_path=str(self.folder / "email.txt"), html_body_path=str(self.folder / "email.html"))
        evidence = dict(receipt_ids=["one"], attempted_at="2026-12-11T11:16:00Z", verified_at=NOW,
                        delivery=delivery, native_chat_readback=self.native())
        with patch.object(setup, "load_instance", return_value=manifest):
            self.assertRaisesRegex(q.ProtocolError, "every selected channel", q.reconcile_delivery,
                                   self.cfg, "external", evidence)
            self.assertFalse(list((self.root / "state/delivery").glob("*.json")))
            parts = [dict(mimeType=mime, body=dict(content=(self.folder / name).read_text()))
                     for mime, name in report.BODY_FILES.items() if mime != "text/markdown"]
            payload = dict(headers=[dict(name="To", value=delivery["recipient"]), dict(name="Subject", value="Daily")],
                           parts=parts)
            evidence["native_sent_readback"] = dict(id="sent", internalDate=int(q.timestamp(NOW).timestamp()*1000),
                                                     labelIds=["SENT"], payload=payload)
            result = q.reconcile_delivery(self.cfg, "external", evidence)
            self.assertEqual(set(result["delivery_receipts"]), {"chat", "email"})
            self.assertEqual(result["status"], "delivered")

    def morning(self):
        ops.record(self.root, "coordinator", "morning", f"{DAY}-0600", ["tracker=ok"])
        self.render()
        q.atomic(self.root / "state/candidate-snapshot.json",
                 dict(workbook_id="workbook", workbook_sha256=sha(self.book), candidates=[self.candidate]))
        self.stack.enter_context(patch.object(setup, "run_check"))
        self.stack.enter_context(patch.object(setup, "runtime_profile", return_value=PROFILE))

    def test_same_morning_does_not_acknowledge_or_leak_into_carry(self):
        self.morning()
        cp = self.root / "checkpoints/discovery.json"
        q.atomic(cp, dict(last_run_id="previous", report=dict(brief_id="previous", status="delivered")))
        before = cp.read_bytes()
        self.assertRaises(q.ProtocolError, ops.prep_plan, self.cfg, "morning", DAY)
        plan = ops.prep_plan(self.cfg, "morning", DAY, {"key": "overflow"}, same_morning=True)
        self.assertEqual((plan["basis"], plan["review"][0]["canonical_job_key"]), ("frozen", "key"))
        self.assertEqual(before, cp.read_bytes())
        self.assertFalse(list((self.root / "state/delivery").glob("*.json")))
        self.assertFalse(ops.prep_plan(self.cfg, "carry-only", DAY)["review"])
        q.atomic(cp, dict(last_run_id="morning", report=dict(brief_id="morning", status="delivered",
                                                            body_sha256=self.verified["body_sha256"])))
        self.assertEqual(ops.prep_plan(self.cfg, "morning", DAY)["basis"], "confirmed")
        self.assertTrue(ops.prep_plan(self.cfg, "carry-only", DAY)["review"][0]["overflow"])

    def test_same_morning_rejects_bad_artifacts_late_and_finished_runs(self):
        self.morning()
        def reject():
            self.assertRaises(q.ProtocolError, ops.prep_plan, self.cfg, "morning", DAY, same_morning=True)
        path = self.folder / "pre-send-verification.json"
        for field, value in (("chat_and_mime_match", 1), ("workbook_sha256", "bad"), ("file_sha256", {}),
                             ("snapshot_sha256", "bad"), ("verified_at", "2026-12-10T11:00:00Z")):
            q.atomic(path, dict(self.verified, **{field: value}))
            reject()
        path.unlink()
        reject()
        q.atomic(path, self.verified)
        for filename in report.BODY_FILES.values():
            file = self.folder / filename
            old = file.read_bytes()
            file.write_bytes(old + b"changed")
            reject()
            file.write_bytes(old)
        snapshot = self.folder / "public-snapshot.json"
        original = snapshot.read_bytes()
        q.atomic(snapshot, dict(q.read(snapshot), run_date="2026-12-10"))
        q.atomic(path, dict(self.verified, snapshot_sha256=sha(snapshot)))
        reject()
        snapshot.write_bytes(original)
        q.atomic(path, self.verified)
        self.clock.return_value = "2026-12-11T17:00:00Z"
        reject()
        self.clock.return_value = NOW
        ops.record(self.root, "coordinator", "morning", f"{DAY}-0600", [], finish=True)
        reject()
        self.assertFalse((self.root / "state/preparation.json").exists())

    def test_role_identity_and_badges_on_each_line_and_workbook_row(self):
        self.render()
        for field in ("company", "title", "url", *report.ROLE_FLAGS):
            rows = copy.deepcopy(self.rows)
            rows[0][field] = True if field in report.ROLE_FLAGS else "wrong"
            self.assertRaises(q.ProtocolError, report.verify_brief, self.cfg, self.folder, dict(self.proof, rows=rows))
        self.assertRaises(q.ProtocolError, report.verify_brief, self.cfg, self.folder, dict(self.proof, workbook_sha256="bad"))
        for filename in report.BODY_FILES.values():
            path = self.folder / filename
            original = path.read_text()
            for before, after in (("Another", "Different"), ("Software Engineer", "Developer"),
                                  ("[Prior preparation — review before opening]", "[Possible prior application — check Gmail]"),
                                  ("[Referral available]", "[Possible prior application — check Gmail]")):
                changed = original.replace(after, "TEMP").replace(before, after).replace("TEMP", before)
                path.write_text(changed)
                self.assertRaises(q.ProtocolError, report.verify_brief, self.cfg, self.folder, self.proof)
            path.write_text(original)
        self.assertTrue(report.verify_brief(self.cfg, self.folder, self.proof)["chat_and_mime_match"])

    def test_admission_requires_active_evidence_and_excludes_superseded_refs(self):
        scope = self.root / "staging/careers_dataset"
        folder = scope / "runs/current"
        slot = f"{DAY}-0400"
        common = dict(slot_key=slot, source="careers_dataset", run_id="current")
        pkt = packet("careers_dataset", "current")
        source = folder / "source-packet.json"
        ready = folder / "ready.json"

        def collect(excluded=(), **changes):
            q.atomic(source, pkt)
            manifest = dict(common, workbook_id=pkt["workbook_id"], packet_path=str(source),
                            packet_sha256=sha(source), policy_version="v1", status="complete",
                            research_only=False, writer_policy_status="active", applied_check_evidence=["cache"])
            manifest.update(changes)
            q.atomic(ready, manifest)
            q.atomic(scope / "slots" / (slot + ".json"), dict(common, terminal=True, manifest_path=str(ready),
                                                           manifest_sha256=sha(ready), superseded_run_ids=["old"]))
            return daily.slot_input(self.root, pkt["workbook_id"], "careers_dataset", slot, [], excluded)

        with patch.object(report, "packet_precheck") as precheck:
            self.assertEqual(collect()[0]["staged"], 1)
            for bad in (dict(research_only=None), dict(research_only=0), dict(writer_policy_status="held"),
                        dict(applied_check_evidence="  "), dict(applied_check_evidence=[]),
                        dict(superseded_run_ids=["current"]), dict(excluded=["current"])):
                self.assertRaises(q.ProtocolError, collect, **bad)
            pkt["packet_id"] = "old"
            self.assertRaises(q.ProtocolError, collect)
            precheck.assert_called_once()

    def test_linkedin_direct_apply_requires_valid_specific_alias(self):
        pkt = packet("linkedin")
        job = pkt["jobs"][0]
        job.update(provider="LinkedIn", source_job_id="12", url="https://www.linkedin.com/jobs/view/12/")
        q.validate_packet(pkt)
        for kind in ("easy_apply", "external_ats", "external_portal"):
            job.update(apply_type=kind)
            q.validate_packet(pkt)
        job["apply_type"] = "unknown"
        self.assertRaises(q.ProtocolError, q.validate_packet, pkt)
        job.update(apply_type="external_ats", direct_apply_url=self.job["url"])
        self.assertRaises(q.ProtocolError, q.validate_packet, pkt)
        alias = dict(job_key="example:123", url=self.job["url"] + "?utm_source=feed",
                     evidence_url=job["url"], quote="Apply for role 123")
        job["aliases"] = [alias]
        q.validate_packet(pkt)
        alias["url"] = self.job["url"] + "2"
        self.assertRaises(q.ProtocolError, q.validate_packet, pkt)
        for invalid in ("https://example.org/jobs/", "https://example.org/careers?utm_source=feed", "not a URL"):
            alias["url"] = job["direct_apply_url"] = invalid
            self.assertRaises(q.ProtocolError, q.validate_packet, pkt)

    def test_normalized_alias_key_conflicts_and_unmatched_diagnostics(self):
        alias = "https://www.linkedin.com/jobs/view/123/"
        jobs = {"key": dict(self.candidate, alias_urls=[alias])}
        def plan(links):
            return ops.reconcile(self.cfg, jobs, links, "morning", DAY, ())
        url = alias + "?trk=feed"
        self.assertEqual(plan({url: "wrong"})["unmatched_brief_urls"], [url])
        self.assertFalse(plan({"https://example.org/jobs": "key"})["review"])
        jobs["other"] = dict(jobs["key"], canonical_job_key="other", posting_url="https://example.org/job/2")
        self.assertEqual(plan({url})["unmatched_brief_urls"], [url])
        del jobs["other"]
        matched = plan({url: "key"})
        self.assertFalse(matched["unmatched_brief_urls"])
        self.assertEqual(matched["review"][0]["posting_url"], self.job["url"])
        jobs["key"]["posting_url"] += "/?utm_source=board"
        self.assertEqual(len(plan({self.job["url"]})["review"]), 1)

    def test_carry_only_and_local_only_keep_review_and_prior_holds_separate(self):
        states = ["unapplied_local_only", "unapplied_verified", "company_title_ambiguous",
                  "company_role_unspecified", "prior_preparation", "prior_preparation_review", "unknown"]
        jobs = {str(i): dict(self.candidate, canonical_job_key=str(i), application_evidence_status=status,
                             posting_url=f"https://example.org/jobs/{i}") for i, status in enumerate(states)}
        plan = ops.reconcile(self.cfg, jobs, {j["posting_url"] for j in jobs.values()}, "morning", DAY, {"0": "overflow"})
        self.assertEqual([j["canonical_job_key"] for j in plan["review"]], ["0", "1"])
        self.assertCountEqual(plan["held"], ["2", "3", "4", "5", "6"])
        with patch.object(ops, "inventory", return_value=jobs):
            carry = ops.prep_plan(self.cfg, "carry-only", DAY)
            self.assertEqual([j["canonical_job_key"] for j in carry["review"]], ["0"])
            self.assertRaises(q.ProtocolError, ops.prep_plan, self.cfg, "carry-only", DAY, {"1": "overflow"})
        self.assertEqual(q.read(self.root / "state/preparation.json")["1"]["state"], "review")

    def test_export_uses_wide_gmail_sync_age_and_verified_tracker_aliases(self):
        row = {"Job Key": "key", "Company": "Acme", "Title": "Software Engineer", "Job Link": self.job["url"]}
        alias = "https://example.org/alias/1"
        with patch.object(setup, "runtime_profile", return_value=PROFILE), \
                patch.object(sheets, "role_state", return_value={"alias_urls": {alias: "key"}}), \
                patch.object(local_excel, "inspect_workbook") as inspect:
            inspect.return_value.rows.return_value = [(5, row)]
            for sync, expected in ((None, "unapplied_local_only"), ("bad", "unapplied_local_only"),
                                   ("2026-12-09T23:19:59Z", "unapplied_local_only"),
                                   ("2026-12-09T23:20:00Z", "unapplied_verified"), (NOW, "unapplied_verified")):
                with self.subTest(sync=sync):
                    applied_cache.update_applied(self.root, [], mailbox_wide_sync_at=sync, targeted_check_at=NOW)
                    result = report.export_candidate_snapshot(self.cfg, as_of=str(DAY))
                    candidate = q.read(result["path"])["candidates"][0]
                    self.assertEqual(candidate["application_evidence_status"], expected)
                    self.assertEqual(candidate["alias_urls"], [alias])
        self.assertEqual(report._unapplied_status("2026-12-09T23:20:00Z", NOW, "UTC"), "unapplied_verified")

    def test_mixed_excel_serial_and_iso_backlog_recency(self):
        dates = [46367, "2026-12-12", "46366.5", "2026-12-09", "invalid"]
        ordered = sorted([dict(first_seen=d) for d in dates], key=report._backlog_sort_key)
        self.assertEqual([j["first_seen"] for j in ordered], ["2026-12-12", 46367, "46366.5", "2026-12-09", "invalid"])

    def test_stage_order_survives_json_and_example_note_is_optional_and_escaped(self):
        with patch.object(setup, "runtime_profile", return_value=PROFILE), \
                patch.object(local_excel, "inspect_workbook"), patch.object(dashboard, "analytics", return_value=({}, [])):
            for source, order in ops.STAGES.items():
                args = (self.root, source, source, f"{DAY}-0600")
                ops.record(*args, ["config=ok"])
                entry = ops.record(*args, ["chat=partial"], finish=True)
                self.assertEqual(entry["strip"].split()[1::2], order.split())
                self.assertEqual(ops.record(*args, [])["strip"], entry["strip"])
                saved = q.read(self.root / f"state/run-health/{source}.json")
                html, _ = dashboard.render(self.cfg, DAY, example=saved)
                expected = dashboard.strip({k: entry["stages"][k] for k in order.split()})
                self.assertGreaterEqual(html.count(expected), 2)
                self.assertNotIn("reconstruction", html)
                html, _ = dashboard.render(self.cfg, DAY, example=saved, example_note="<test>")
                self.assertIn("&lt;test&gt;", html)
