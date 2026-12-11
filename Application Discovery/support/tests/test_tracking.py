"""Offline protocol regression tests; NativeConnector is not a live pilot."""
import copy
import datetime as dt
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from job_search_ops import applied_cache as cache, google_tracking as tracking, operations as ops, queue, sheets
from test_pipeline import NativeConnector, WORKBOOK, STAMP, packet, policies


def application(key="example:req-1"):
    return {"job_key": key, "company": "Example Company", "title": "Software Engineer", "url": "https://careers.example.com/jobs/" + key.split(":")[-1], "status": "Applied", "observed_at": STAMP, "evidence_ref": "private application confirmation", "role_evidence_ref": "private official role readback"}


class TrackingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.connector = NativeConnector()
        # A tracking-only installation has no discovery source policies.
        queue.atomic(queue.storage(self.root) / "approved-policies.json", {"schema_version": 1, "workbook_id": WORKBOOK, "timezone": "UTC", "sources": {}})

    def plan(self, updates=None, additions=None):
        return {"workbook_id": WORKBOOK, "expected_state_sha256": tracking.review(self.connector.snapshot(), WORKBOOK)["expected_state_sha256"], "updates": updates or [], "new_records": additions or []}

    def prepare(self, plan):
        return tracking.prepare(self.root, WORKBOOK, self.connector.snapshot(), plan)

    def save(self, plan):
        journal = self.prepare(plan)
        payload = sheets.authorize_write(self.root, journal["journal_id"], self.connector.snapshot())
        self.connector.apply(payload["requests"])
        return sheets.verify_and_commit(self.root, journal["journal_id"], self.connector.snapshot())

    def update(self, old="Applied", new="Interviewing", field="Application Status"):
        return {"job_key": "example:req-1", "field": field, "old_value": old, "new_value": new, "evidence_ref": "private tracking review"}

    def test_tracking_only_application_then_update_replay_and_no_discovery_claim(self):
        plan = self.plan(additions=[application()])
        receipt = self.save(plan)
        self.assertEqual(receipt["new_records"], [application()])
        self.assertEqual(receipt["new_jobs"], [])
        self.assertEqual(receipt["operation"], "tracking")
        self.assertEqual(self.prepare(plan)["status"], "committed")
        self.assertEqual(sheets.reconcile(self.root, receipt["receipt_id"], self.connector.snapshot()), receipt)
        state = sheets.Snapshot(self.connector.snapshot(), WORKBOOK).state()
        self.assertEqual(state["Jobs"]["rows"][0]["values"]["Source"], "Tracking evidence")
        self.assertEqual(state["Job Sources"]["rows"][0]["values"]["Qualification Tier"], "not_screened")
        self.connector.set("Jobs", 4, "Notes", "Keep a private manual note")
        result = self.save(self.plan(updates=[self.update()]))
        self.assertEqual(result["tracking_changes"][0]["company"], "Example Company")
        row = sheets.Snapshot(self.connector.snapshot(), WORKBOOK).rows("Jobs")[0][1]
        self.assertEqual(row["Application Status"], "Interviewing")
        self.assertEqual(row["Notes"], "Keep a private manual note")
        self.assertEqual(row["Seen Count"], 1)

    def test_plan_rejects_stale_workbook_value_identity_and_noop(self):
        self.save(self.plan(additions=[application()]))
        plan = self.plan(updates=[self.update()])
        self.connector.set("Jobs", 4, "Notes", "Later manual edit")
        with self.assertRaisesRegex(queue.ProtocolError, "changed since tracking review"):
            self.prepare(plan)
        for item in (self.update("Saved"), self.update("Applied", "Applied"), self.update("Applied", "unknown")):
            with self.assertRaises(queue.ProtocolError):
                self.prepare(self.plan(updates=[item]))
        with self.assertRaisesRegex(queue.ProtocolError, "Duplicate tracking"):
            self.prepare(self.plan(updates=[self.update(), self.update()]))
        with self.assertRaisesRegex(queue.ProtocolError, "already exists"):
            self.prepare(self.plan(additions=[application()]))
        with self.assertRaises(queue.ProtocolError):
            tracking.prepare(self.root, "wrong-workbook", self.connector.snapshot(), self.plan(updates=[self.update()]))
        self.connector.update(self.connector.cell("Jobs", 4, "Job Link"), {"userEnteredValue": sheets.hyperlink("https://careers.example.com/jobs/wrong")})
        with self.assertRaisesRegex(queue.ProtocolError, "independent accepted"):
            self.prepare(self.plan(updates=[self.update()]))

    def test_manual_edit_before_authorization_cannot_be_overwritten(self):
        self.save(self.plan(additions=[application()]))
        journal = self.prepare(self.plan(updates=[self.update()]))
        self.connector.set("Jobs", 4, "Application Status", "Rejected")
        with self.assertRaisesRegex(queue.ProtocolError, "User edit"):
            sheets.authorize_write(self.root, journal["journal_id"], self.connector.snapshot())
        sheets.cancel_unattempted(self.root, journal["journal_id"], "central")
        changed = self.save(self.plan(updates=[self.update("Rejected", "Closed")]))
        self.assertEqual(changed["updates"][0]["old_value"], "Rejected")

    def test_uncertain_write_waits_then_reconciles_without_duplicate(self):
        journal = self.prepare(self.plan(additions=[application()]))
        payload = sheets.authorize_write(self.root, journal["journal_id"], self.connector.snapshot())
        self.assertEqual(sheets.reconcile(self.root, journal["journal_id"], self.connector.snapshot())["status"], "awaiting_settlement")
        with self.assertRaises(queue.ProtocolError):
            sheets.authorize_write(self.root, journal["journal_id"], self.connector.snapshot())
        with self.assertRaisesRegex(queue.ProtocolError, "Reconcile"):
            queue.release_claim(self.root, WORKBOOK, "central")
        self.connector.apply(payload["requests"])
        receipt = sheets.reconcile(self.root, journal["journal_id"], self.connector.snapshot())
        self.assertEqual(receipt["status"], "saved")
        self.assertEqual(sheets.verify_and_commit(self.root, journal["journal_id"], self.connector.snapshot()), receipt)
        self.assertEqual(len(sheets.Snapshot(self.connector.snapshot(), WORKBOOK).rows("Jobs")), 1)
        self.assertEqual(len(queue.prepare_brief(self.root, "once")["receipt_ids"]), 1)

    def test_settled_failure_can_retry_but_mixed_effect_is_conflict(self):
        journal = self.prepare(self.plan(additions=[application()]))
        payload = sheets.authorize_write(self.root, journal["journal_id"], self.connector.snapshot())
        settlement = {"journal_id": journal["journal_id"], "attempt_id": payload["attempt_id"], "verified_at": queue.now(), "kind": "native_terminal_failure", "response": {"error": {"code": 403}}}
        self.assertEqual(sheets.reconcile(self.root, journal["journal_id"], self.connector.snapshot(), settlement)["status"], "retryable")
        payload = sheets.authorize_write(self.root, journal["journal_id"], self.connector.snapshot())
        self.connector.apply(payload["requests"])
        self.connector.set("Jobs", 4, "Notes", "Concurrent user note")
        self.assertEqual(sheets.reconcile(self.root, journal["journal_id"], self.connector.snapshot())["status"], "conflict")
        with self.assertRaises(queue.ProtocolError):
            sheets.authorize_write(self.root, journal["journal_id"], self.connector.snapshot())
        self.assertEqual(queue.prepare_brief(self.root, "no-unverified")["receipt_ids"], [])

    def test_partial_insertion_cannot_repeat_geometry_change(self):
        self.connector = NativeConnector(rows=5)
        self.save(self.plan(additions=[application()]))
        journal = self.prepare(self.plan(additions=[application("example:req-2")]))
        payload = sheets.authorize_write(self.root, journal["journal_id"], self.connector.snapshot())
        self.connector.apply([request for request in payload["requests"] if "insertDimension" in request])
        self.assertEqual(sheets.reconcile(self.root, journal["journal_id"], self.connector.snapshot())["status"], "conflict")

    def test_concurrent_human_append_is_preserved_and_receipt_withheld(self):
        self.save(self.plan(additions=[application()]))
        journal = self.prepare(self.plan(additions=[application("example:req-2")]))
        payload = sheets.authorize_write(self.root, journal["journal_id"], self.connector.snapshot())
        # A human enters an unrelated complete row after authorization but
        # before the connector processes the insert. Never overwrite this row.
        self.connector.set("Jobs", 5, "Company", "Human Company")
        self.connector.set("Jobs", 5, "Title", "Human Engineer")
        self.connector.set("Jobs", 5, "Job Key", "human:req-3")
        self.connector.update(self.connector.cell("Jobs", 5, "Job Link"), {"userEnteredValue": sheets.hyperlink("https://careers.example.com/jobs/human-3")})
        self.connector.set("Jobs", 5, "Notes", "Keep this human note")
        self.connector.apply(payload["requests"])
        self.assertEqual(sheets.cellvalue(self.connector.cell("Jobs", 6, "Notes")), "Keep this human note")
        with self.assertRaisesRegex(queue.ProtocolError, "Readback differs"):
            sheets.verify_and_commit(self.root, journal["journal_id"], self.connector.snapshot())
        self.assertEqual(sheets.reconcile(self.root, journal["journal_id"], self.connector.snapshot())["status"], "conflict")

    def test_discovery_waits_for_tracking_and_preserves_accepted_application(self):
        journal = self.prepare(self.plan(additions=[application()]))
        with self.assertRaisesRegex(queue.ProtocolError, "tracking journal"):
            sheets.prepare(self.root, WORKBOOK, self.connector.snapshot(), "central")
        payload = sheets.authorize_write(self.root, journal["journal_id"], self.connector.snapshot())
        self.connector.apply(payload["requests"])
        sheets.verify_and_commit(self.root, journal["journal_id"], self.connector.snapshot())
        queue.configure_policies(self.root, WORKBOOK, policies())
        queue.enqueue(self.root, packet())
        discovery = sheets.prepare(self.root, WORKBOOK, self.connector.snapshot(), "central")
        payload = sheets.authorize_write(self.root, discovery["journal_id"], self.connector.snapshot())
        self.connector.apply(payload["requests"])
        receipt = sheets.verify_and_commit(self.root, discovery["journal_id"], self.connector.snapshot())
        row = sheets.Snapshot(self.connector.snapshot(), WORKBOOK).rows("Jobs")[0][1]
        self.assertEqual(row["Application Status"], "Applied")
        self.assertEqual(row["Seen Count"], 2)
        self.assertEqual(receipt["new_jobs"], [])

    def render(self, brief, body=None, tracking_updates=None):
        snapshot = self.root / "public.json"
        snapshot.write_text(json.dumps({"tracking_updates": brief["tracking_summary"] if tracking_updates is None else tracking_updates}))
        path = self.root / "body.md"
        if body is None:
            body = "\n".join(" | ".join(item.values()) for item in brief["tracking_summary"])
            body += "\n" + "\n".join(" | ".join(job[key] for key in ("company", "title", "url")) for receipt in brief["receipts"] for job in receipt.get("new_jobs", []))
        path.write_text(body)
        return {"channel": "chat", "thread_id": "central", "snapshot_path": str(snapshot), "chat_body_path": str(path)}, body

    def delivered(self, brief, intent, body):
        queue.mark_brief_sending(self.root, brief["brief_id"], intent)
        native = {"thread": {"id": "central"}, "turns": [{"status": "completed", "completedAt": int(time.time()), "items": [{"type": "agentMessage", "phase": "final_answer", "id": brief["brief_id"], "text": body}]}]}
        return queue.confirm_brief_delivery(self.root, brief["brief_id"], {"verified_at": queue.now(), "native_chat_readback": native})

    def test_mixed_report_freezes_tracking_and_late_receipt_is_next(self):
        queue.configure_policies(self.root, WORKBOOK, policies())
        queue.enqueue(self.root, packet())
        discovery = sheets.prepare(self.root, WORKBOOK, self.connector.snapshot(), "central")
        payload = sheets.authorize_write(self.root, discovery["journal_id"], self.connector.snapshot())
        self.connector.apply(payload["requests"])
        discovered = sheets.verify_and_commit(self.root, discovery["journal_id"], self.connector.snapshot())
        tracked = self.save(self.plan(updates=[self.update("New", "Applied")]))
        brief = queue.prepare_brief(self.root, "mixed")
        self.assertEqual(set(brief["receipt_ids"]), {discovered["receipt_id"], tracked["receipt_id"]})
        late = self.save(self.plan(updates=[self.update()]))
        self.assertEqual(queue.prepare_brief(self.root, "mixed"), brief)
        intent, body = self.render(brief, tracking_updates=[])
        with self.assertRaisesRegex(queue.ProtocolError, "tracking_updates"):
            queue.mark_brief_sending(self.root, "mixed", intent)
        intent, body = self.render(brief, body="Example Company Software Engineer https://careers.example.com/jobs/req-1")
        with self.assertRaisesRegex(queue.ProtocolError, "omits a saved tracking"):
            queue.mark_brief_sending(self.root, "mixed", intent)
        intent, body = self.render(brief)
        self.delivered(brief, intent, body)
        next_brief = queue.prepare_brief(self.root, "later")
        self.assertEqual(next_brief["receipt_ids"], [late["receipt_id"]])
        intent, body = self.render(next_brief)
        self.delivered(next_brief, intent, body)
        self.assertEqual(queue.prepare_brief(self.root, "empty")["receipt_ids"], [])

    def test_private_notes_and_contacts_are_not_required_in_report(self):
        self.save(self.plan(additions=[application()]))
        old = sheets.Snapshot(self.connector.snapshot(), WORKBOOK).rows("Jobs")[0][1]["Notes"]
        self.save(self.plan(updates=[self.update(old, "personal confidential detail", "Notes"), self.update("", "someone@example.com", "Referral Contact")]))
        brief = queue.prepare_brief(self.root, "private")
        public = json.dumps(brief["tracking_summary"])
        self.assertNotIn("personal confidential", public)
        self.assertNotIn("someone@example.com", public)
        self.assertNotIn("private application", public)
        intent, body = self.render(brief)
        self.delivered(brief, intent, body)

    def test_legacy_local_receipts_are_selected_once(self):
        item = application()
        receipt = {"status": "saved", "operation": "tracking", "provider": "local_xlsx", "receipt_id": "legacy-local", "workbook_id": WORKBOOK, "updates": [], "new_records": [item]}
        record = {"status": "committed", "workbook_id": WORKBOOK, "receipt": receipt}
        base = queue.storage(self.root)
        queue.atomic(base / "writer/local-tracking/legacy.json", record)
        queue.atomic(base / "writer/receipts/legacy.json", receipt)
        brief = queue.prepare_brief(self.root, "legacy")
        self.assertEqual(brief["receipt_ids"], ["legacy-local"])
        intent, body = self.render(brief)
        self.delivered(brief, intent, body)
        self.assertEqual(queue.prepare_brief(self.root, "next")["receipt_ids"], [])

    def test_wrong_root_and_applying_preferences_do_not_create_state(self):
        wrong = self.root / "state"
        with self.assertRaisesRegex(queue.ProtocolError, "installation folder"):
            queue.prepare_brief(wrong, "wrong")
        self.assertFalse((wrong / "state").exists())
        queue.atomic(wrong / "preferences-update.json", {"status": "applying"})
        with self.assertRaisesRegex(queue.ProtocolError, "preferences-apply"):
            queue.pending(self.root)
        queue.atomic(wrong / "preferences-update.json", {"status": "applied"})
        self.assertEqual(queue.pending(self.root), [])


class PreparationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.cfg = {"instance_root": str(self.root), "_profile": {"role_policy": {"families": []}}}
        self.today = dt.date(2026, 12, 11)
        self.ledger = self.root / "applications.jsonl"
        self.uuid = "12345678-1234-1234-1234-123456789abc"
        self.ats = "https://jobs.ashbyhq.com/acme/" + self.uuid
        self.linkedin = "https://www.linkedin.com/jobs/view/12345/"
        self.job = dict(company="Acme", title="Software Engineer, Payment Operations", canonical_job_key="linkedin:12345",
                        posting_url=self.linkedin, referral_available=False, application_evidence_status="unapplied_verified",
                        first_seen="2026-11-01")

    def sync(self, *rows):
        self.ledger.write_text("\n".join(json.dumps(row) for row in rows))
        return cache.sync_applied_from_ledger(self.root, self.ledger)

    def test_preparation_alias_does_not_manufacture_application(self):
        first = dict(company="Acme, Inc.", app_id="acme:12345", req_id="12345", status="filled_ready",
                     url=self.ats.replace("/acme/", "/Acme/") + "/application?utm_source=board")
        result = self.sync(first)
        self.assertEqual(result["ledger_confirmed_ingested"], 0)
        self.assertEqual(result["ledger_preparation_holds"], 1)
        self.assertFalse(queue.read(self.root / "state/applied-history.json")["entries"])
        other = dict(self.job, canonical_job_key="acme:other", posting_url=self.ats.replace("abc", "def"))
        by_ats = dict(self.job, posting_url=self.ats, canonical_job_key="acme:role")
        roles = [self.job, by_ats, other]
        check = cache.check_applied(self.root, roles)
        self.assertEqual(check["verified_applied_count"], 0)
        self.assertEqual([p["match_kind"] for p in check["possible_prior_application"]], ["prior_preparation_review"] * 2)
        self.assertEqual(check["unapplied"], [other])
        from job_search_ops import report_helpers
        kept, _, _ = report_helpers._filter_roles_for_brief(
            self.root, [dict(by_ats, url=self.ats, job_key="acme:role")], as_of="2026-11-01")
        self.assertTrue(kept[0]["prior_preparation"])
        for text in report_helpers._format_role_item(kept[0]):
            self.assertIn("[Prior preparation — review before opening]", text)
            self.assertNotIn("check Gmail", text)
        self.sync(first, dict(first, app_id="acme:" + self.uuid, req_id=self.uuid, url=self.ats, status="submitted_by_user"))
        check = cache.check_applied(self.root, roles)
        self.assertEqual(check["verified_applied_count"], 2)
        self.assertEqual(check["unapplied"], [other])
        self.assertIsNone(check["last_gmail_sync_at"])

    def test_explicit_alias_and_split_match_urls(self):
        cache.update_applied(self.root, [
            dict(company="Acme", role=self.job["title"], url=self.ats, aliases=[dict(job_key="linkedin:12345", url=self.linkedin)]),
            dict(company="Different", url="https://simplify.jobs/matches?viewMatch=1"),
            dict(company="Different", url="https://example.com/jobs/7", status="filled_ready"),
        ])
        others = [dict(company="Different", url="https://simplify.jobs/matches?viewMatch=2"),
                  dict(company="Different", url="https://example.com/jobs/7"),
                  dict(self.job, canonical_job_key="acme:other", posting_url=self.ats.replace("abc", "def"))]
        check = cache.check_applied(self.root, [self.job, *others])
        self.assertEqual(check["verified_applied_count"], 1)
        self.assertEqual(check["unapplied"], others)

    def test_recheck_after_export_and_avoid_parallel_duplicates(self):
        def plan(*roles):
            return ops.reconcile(self.cfg, {j["canonical_job_key"]: j for j in roles},
                                 {j["posting_url"] for j in roles}, "run", self.today, ())
        other = dict(self.job, canonical_job_key="copy", posting_url=self.ats + "/application?utm_source=feed")
        self.assertEqual(len(plan(dict(self.job, application_url=self.ats), other)["review"]), 1)
        self.sync(dict(company="Acme", status="filled_ready", url=self.ats, linkedin_url=self.linkedin))
        result = plan(self.job, other)
        self.assertEqual(result["review"], [])
        self.assertCountEqual(result["held"], ["linkedin:12345", "copy"])

    def test_tracker_aliases_bind_even_before_application_status_changes(self):
        from job_search_ops import local_excel, setup
        cfg = dict(self.cfg, tracker={"path": "fixture"})
        profile = {"trackers": {"jobs": {"workbook_id": "test"}}}
        aliases = {"aliases": {"linkedin:12345": "acme:canonical"},
                   "alias_urls": {self.ats: "acme:canonical", self.linkedin: "acme:canonical"}}
        row = {"Job Key": "acme:canonical", "Company": "Acme", "Application Status": "New",
               "Title": self.job["title"], "Job Link": self.ats}
        with patch.object(setup, "runtime_profile", return_value=profile), \
             patch.object(sheets, "role_state", return_value=aliases), \
             patch.object(local_excel, "inspect_workbook") as inspect:
            inspect.return_value.rows.return_value = [(6, row)]
            cache.sync_applied_from_workbook(cfg)
            self.sync(dict(company="Acme", status="filled_ready", direct_apply_url=self.ats + "/application"))
            self.assertEqual(cache.check_applied(self.root, [self.job])["possible_prior_count"], 1)
            row["Application Status"] = "Applied"
            cache.sync_applied_from_workbook(cfg)
            self.assertEqual(cache.check_applied(self.root, [self.job])["verified_applied_count"], 1)

    def test_only_exact_application_destinations_are_indexed(self):
        self.assertEqual(cache.identity_keys(dict(direct_apply_url="https://example.org/jobs")), set())
        self.assertEqual(cache.identity_keys(dict(direct_apply_url="https://")), set())
        self.assertEqual(cache.identity_keys(dict(direct_apply_url="not a link")), set())
        self.sync(dict(company="Acme", status="filled_ready", url="https://job-boards.greenhouse.io/acme/jobs/12345"))
        self.assertEqual(cache.check_applied(self.root, [self.job])["unapplied"], [self.job])
        linked = dict(self.job, direct_apply_url="https://job-boards.greenhouse.io/acme/jobs/12345")
        self.assertEqual(cache.check_applied(self.root, [linked])["possible_prior_count"], 1)

    def test_ledger_retains_observed_alias_after_latest_submission_event(self):
        first = dict(company="Acme", app_id="acme:1", status="filled_ready", url=self.linkedin)
        self.sync(first, dict(first, status="submitted_by_user", url=self.ats))
        self.assertEqual(cache.check_applied(self.root, [self.job])["verified_applied_count"], 1)

    def test_soft_holds_survive_unknown_and_require_evidence(self):
        url = self.linkedin
        path = self.root / "state/freshness.json"
        def observe(status, **overrides):
            obs = dict(url=url, evidence_url=url, status=status, evidence="Reviewed source")
            ops.freshness(self.cfg, self.today, [dict(obs, **overrides)])
            return queue.read(path)[url]["status"]
        with patch.object(ops, "inventory", return_value={"key": self.job}):
            for status in ("review", "mismatch"):
                self.assertRaises(queue.ProtocolError, observe, status, evidence="")
                self.assertEqual(observe(status), status)
                self.assertEqual(observe("unknown"), status)
                self.assertRaises(queue.ProtocolError, observe, "closed")
                self.assertEqual(observe("live"), "live")
            self.assertEqual(observe("review"), "review")
            self.assertEqual(observe("closed", confirmed_employer_closure=True), "closed")


if __name__ == "__main__":
    unittest.main()
