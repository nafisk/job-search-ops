import datetime as dt
import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from job_search_ops import ats_fetcher as ats, dashboard, operations as ops, prefilter, queue as q, report_helpers as report

DAY = dt.date(2026, 12, 11)


class RunTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.cfg = {"instance_root": str(self.root),
                    "_profile": {"role_policy": {"families": ["backend"], "excluded_levels": ["staff"]}},
                    "tracker_admission": {"excluded_levels": ["Junior", "Entry Level"]}}
        self.job = dict(canonical_job_key="abc", posting_url="https://example.org/jobs/1", title="Backend",
                        company="Acme", first_seen="2026-11-01", referral_available=False,
                        application_evidence_status="unapplied_verified")

    def test_stage_accounting(self):
        def record(*args, finish=False):
            return ops.record(self.root, "coordinator", "a", "2026-12-11-0600", args, finish)
        self.assertEqual(record()["status"], "running")
        self.assertEqual(record("config=ok", "receipts=blocked", finish=True)["status"], "partial")
        self.assertRaises(q.ProtocolError, record, "receipts=ok")
        self.assertEqual(dashboard.history(self.root)[0]["stages"]["receipts"], "blocked")
        self.assertEqual(ops.summarize({"email": "failed", "tracker": "ok"}, True), "failed")
        self.assertEqual(ops.summarize({"config": "blocked"}, True), "blocked")
        self.assertEqual(ops.summarize({"email": "unknown"}, True), "partial")
        self.assertEqual(ops.summarize({"email": "ok"}, True), "ok")
        self.assertRaises(q.ProtocolError, ops.record, self.root, "linkedin", "../bad", "2026-12-11-0500", [])

    def test_inventory(self):
        roles = [dict(self.job, title="Junior Developer"), dict(self.job, level="Junior / SWE II"),
                 dict(self.job, title="Staff Engineer"), self.job]
        self.assertEqual(list(report.current_inventory(self.cfg, roles)), [self.job])
        self.assertGreater(ops.score(self.job, DAY, ["backend"]), ops.score(dict(self.job, title="Other"), DAY, ["backend"]))

    def test_prefilter(self):
        def good(title):
            return prefilter.evaluate_candidate({"title": title}, employer_patterns=[], title_patterns=[])[0]
        for title in ["Car Detailer", "Retail Sales Associate", "Online Grocery Pick-Up Clerk",
                      "Truck Driver - CDL Class A - Penske Logistics", "Target Security Specialist"]:
            self.assertFalse(good(title))
        self.assertTrue(good("Software Engineer, Retail Sales Associate Tools"))

    def test_cache_rebind_and_expire(self):
        route = dict(company_key="abc", company="ABC", provider="greenhouse", api_url="https://example.org/test")
        payload = {"jobs": [{"id": "1", "absolute_url": "https://example.org/job/1", "title": "Backend"}]}
        with patch.object(ats, "_http_json", return_value=payload) as http:
            ats._fetch_cached(self.root, route, 150)
            r = ats._fetch_cached(self.root, dict(route, rating=4.2), 150)
            self.assertEqual(http.call_count, 1)
            self.assertEqual(r["jobs"][0]["rating"], 4.2)
            with patch.object(ats.time, "time", return_value=ats.time.time()+9100):
                ats._fetch_cached(self.root, route, 150)
            self.assertEqual(http.call_count, 2)

    def test_disjoint_lanes_and_separate_history(self):
        routes = self.root / "boards.json"
        q.atomic(routes, [dict(company="ABC", provider="greenhouse", api_url="https://example.org/a"),
                          dict(company="DEF", provider="workday", api_url="https://example.org/b")])
        with patch.object(ats, "_http_json", return_value={"jobs": [{"id": "1", "absolute_url": "https://example.org/job/1"}]}), patch.object(ats, "_fetch_workday", return_value=([{"source_job_id":"22"}], 1)):
            def run(lane, target="snapshot.json"):
                return ats.run_ats_diff(self.cfg, routes, lane=lane, cache_minutes=150, snapshot_file=target, run_prefilter=False)
            self.assertEqual(run("fast")["routes_attempted"], 1)
            self.assertEqual(run("paced")["routes_attempted"], 1)
            self.assertEqual(run("fast")["new_jobs_detected"], 0)
            self.assertEqual(run("fast", "blind.json")["new_jobs_detected"], 1)
            self.assertEqual(len(q.read(self.root/"state/snapshot.json")["boards"]), 2)

    def test_freshness(self):
        url = self.job["posting_url"]
        obs = dict(url=url, evidence_url=url, status="closed", evidence="Position filled")
        with patch.object(ops, "inventory", return_value={"abc": self.job}):
            self.assertEqual(ops.freshness(self.cfg, DAY)["review"], [url])
            self.assertRaises(q.ProtocolError, ops.freshness, self.cfg, DAY, [obs])
            ops.freshness(self.cfg, DAY, [dict(obs, status="unknown")])
            self.assertTrue(list(report.current_inventory(self.cfg, [self.job])))
            ops.freshness(self.cfg, DAY, [dict(obs, confirmed_employer_closure=True)])
            self.assertFalse(list(report.current_inventory(self.cfg, [self.job])))

    def test_prep_overflow_without_email(self):
        cp = self.root / "checkpoints/discovery.json"
        folder = self.root / "evidence/runs/one/coordinator/brief"
        q.atomic(folder / "public-snapshot.json", dict(run_date=str(DAY), groups=[dict(roles=[dict(url=self.job["posting_url"])])]))
        sha = hashlib.sha256((folder / "public-snapshot.json").read_bytes()).hexdigest()
        q.atomic(folder / "pre-send-verification.json", dict(chat_and_mime_match=True, snapshot_sha256=sha))
        (folder / "chat-report.md").write_text("report")
        q.atomic(cp, dict(last_run_id="one", report=dict(status="delivered", brief_id="one",
                   body_sha256=hashlib.sha256(b"report").hexdigest()), companion_email=dict(status="failed")))
        jobs = {"abc":self.job}
        with patch.object(ops, "inventory", return_value=jobs):
            def plan(**changes):
                return ops.prep_plan(self.cfg, "one", DAY, changes)["review"]
            self.assertEqual(len(plan()), 1)
            self.assertTrue(plan(abc="overflow")[0]["overflow"])
            self.assertTrue(plan()[0]["overflow"])
            self.assertEqual(plan(abc="filled_ready"), [])
            self.assertRaises(q.ProtocolError, plan, abc="review")
            self.assertRaises(q.ProtocolError, ops.prep_plan, self.cfg, "other", DAY)
            self.assertRaises(q.ProtocolError, plan, abc="submitted")

    def test_preview_escapes(self):
        brief = dict(run_date=str(DAY), backlog_count=10, groups=[dict(roles=[
            dict(company="<b>", url="https://example.org/job", title="A & B")])])
        self.assertIn("&lt;b&gt;", dashboard.preview(brief, []))
        self.assertEqual(ops.date_of(46367), DAY)

    def test_long_workday_cooldown_does_not_retry_early(self):
        url = "https://example.myworkdayjobs.com/jobs"
        error = ats.urllib.error.HTTPError(url, 429, "Too Many Requests", {"Retry-After":"120"}, None)
        with patch.dict(ats._SHARD_COOLDOWN_UNTIL, {}, clear=True), patch.dict(ats._SHARD_LAST, {}, clear=True), \
                patch.object(ats.urllib.request, "urlopen", side_effect=error) as http:
            for _ in range(2):
                self.assertRaises(ats.urllib.error.HTTPError, ats._http_json, url)
            self.assertEqual(http.call_count, 1)

    def test_skipped_coverage_cannot_be_green(self):
        self.assertEqual(ops.summarize({"config":"ok", "regular":"skipped"}, True), "partial")
        self.assertEqual(ops.summarize({"tracker":"ok", "prep":"skipped"}, True), "ok")

    def test_earlier_interview_survives_later_rejection(self):
        record = dict(status="committed",receipt={"verified_at":"2026-12-10T06:00:00Z"},
                      plan={"updates":[dict(job_key="a", field="Application Status", old_value="Interviewing", new_value="Rejected")]})
        q.atomic(self.root / "state/writer/local-tracking/change.json", record)
        class Snapshot:
            def rows(self, tab):
                if tab == "Job Sources":
                    return []
                return [(1, {"Job Key":"a","Application Status":"Rejected","First Seen":46367,"Company":"Acme"})]
        counts, _ = dashboard.analytics(self.root, Snapshot(), DAY)
        self.assertEqual(counts["unknown"]["interviews"], 1)
        self.assertEqual(counts["unknown"]["applications"], 1)

    def test_prior_holds_and_confirmed_overflow(self):
        items = {k:dict(self.job, canonical_job_key=k, posting_url=self.job["posting_url"]+k) for k in "abc"}
        items["a"]["referral_available"] = True
        items["b"]["application_evidence_status"] = "company_title_ambiguous"
        ops.reconcile(self.cfg, items, {j["posting_url"] for j in items.values()}, "one", DAY, {"c":"overflow"})
        plan = ops.reconcile(self.cfg, items, set(), "two", DAY+dt.timedelta(days=1), {})
        self.assertEqual([j["canonical_job_key"] for j in plan["review"]], ["c"])
        self.assertEqual(set(plan["held"]), {"a", "b"})
        self.assertFalse(ops.reconcile(self.cfg, {}, set(), "three", DAY, {})["review"])
