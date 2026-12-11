"""Unit tests for deterministic prefilter, seen cache, applied cache, report helpers, and ATS diff."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from job_search_ops import applied_cache, ats_fetcher, ats_repair, cooloff, prefilter, queue as q, report_helpers, seen_cache, setup
from job_search_ops.config import load_config


class OptimizationToolkitTests(unittest.TestCase):
    def setUp(self):
        from test_setup import SetupTests
        self.h = SetupTests(methodName="runTest")
        self.h.setUp()
        self.addCleanup(self.h.doCleanups)
        self.h.settings.update(
            schema_version=2,
            tracker={"provider": "google_sheets", "path": None},
            discovery={"email": True, "portals": False, "coordinated": True, "linkedin": True, "careers_dataset": True},
            tracking={"gmail": False},
            tracker_admission={"required_years_below": 3, "allow_unstated_years": True,
                               "excluded_levels": ["senior", "sr", "staff", "lead", "principal", "manager", "director"]},
        )
        self.h.profile["schema_version"] = 2
        self.h.profile["locations"] = {
            "onsite_regions": ["New York City"],
            "remote_countries": ["United States"],
            "residency_region": "New York, United States",
            "allow_relocation": False,
        }
        self.h.profile["role_policy"]["excluded_employers"] = ["ExcludedCo", "ExcludedCloud"]
        for entry in self.h.settings["schedules"].values():
            entry.update(enabled=False, local_time=None)
        self.h.save_sources()
        self.h.config = load_config(self.h.config_path)
        setup.init_instance(self.h.config)
        q.configure_policies(
            self.h.root,
            "wb-test-1",
            {
                "email": {"id": "core", "version": "core-v1", "max_required_years": 2, "allow_unstated_years": True,
                          "allowed_tiers": ["core"], "forbidden_title_patterns": [r"(?i)\bstaff\b"]},
                "linkedin": {"id": "core", "version": "core-v1", "max_required_years": 2, "allow_unstated_years": True,
                             "allowed_tiers": ["core"], "forbidden_title_patterns": [r"(?i)\bstaff\b"]},
                "careers_dataset": {"id": "core", "version": "core-v1", "max_required_years": 2, "allow_unstated_years": True,
                                    "allowed_tiers": ["core"], "forbidden_title_patterns": [r"(?i)\bstaff\b"]},
            },
            "America/New_York",
        )
        ap_path = self.h.root / "state/approved-policies.json"
        ap = json.loads(ap_path.read_text())
        ap["tracker_admission"] = self.h.settings["tracker_admission"]
        ap_path.write_text(json.dumps(ap))
        self.config = load_config(self.h.root / "config.json")

    def test_prefilter_drops_hard_exclusions_and_keeps_borderline_and_valid(self):
        candidates = [
            {"job_key": "1", "company": "ExcludedCo", "title": "Software Engineer", "location": "New York, NY"},
            {"job_key": "2", "company": "PayCo", "title": "Senior Backend Engineer", "location": "New York, NY"},
            {"job_key": "3", "company": "PayCo", "title": "Account Executive", "location": "New York, NY"},
            {"job_key": "4", "company": "PayCo", "title": "Software Engineer", "location": "London, UK"},
            {"job_key": "5", "company": "PayCo", "title": "Software Engineer", "location": "New York, NY",
             "description": "Minimum of 7+ years of software engineering experience required."},
            {"job_key": "6", "company": "PayCo", "title": "Software Engineer II", "location": "New York, NY",
             "description": "2+ years building distributed Python backend services."},
            {"job_key": "7", "company": "ModelLab", "title": "Applied AI Engineer", "location": "US Remote",
             "description": "No fixed years minimum. 2-5 years or equivalent experience."},
        ]
        res = prefilter.prefilter_candidates(self.config, candidates)
        self.assertEqual(res["total"], 7)
        self.assertEqual(res["rejected_count"], 5)
        self.assertEqual({x["job_key"] for x in res["keep_for_llm"]}, {"6", "7"})
        self.assertEqual(res["reasons"], {
            "excluded_employer": 1, "excluded_title": 1, "excluded_duties": 1,
            "excluded_location": 1, "excluded_years": 1
        })

    def test_seen_entries_import_and_empty_inputs(self):
        path = self.h.base / "updates.json"
        rows = [{"job_key": f"job:{i}", "decision": "excluded"} for i in range(27)]
        path.write_text(json.dumps({"entries": rows}))
        self.assertEqual(seen_cache.update_seen(self.h.root, path)["updated"], 27)
        self.assertEqual(seen_cache.check_seen(self.h.root, rows)["cache_hits"], 27)
        with self.assertRaises(ValueError):
            applied_cache.update_applied(self.h.root, path)
        for empty in ([], {"entries": []}, {"jobs": []}, [{"decision": "company_cooloff"}]):
            self.assertEqual(seen_cache.update_seen(self.h.root, empty)["updated"], 0)

    def test_invalid_seen_updates_do_not_partially_write(self):
        row = {"job_key": "job:1", "decision": "excluded"}
        for bad in ({"unknown": []}, {"entries": {}}, {"entries": [None]}, {"jobs": [], "entries": [row]},
                    [row, {"job_key": "job:2", "outcome": "excluded"}], [row, {"decision": "excluded"}]):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                seen_cache.update_seen(self.h.root, bad)
        self.assertEqual(seen_cache.check_seen(self.h.root, [row])["cache_hits"], 0)

    def test_candidate_jsonl_zero_one_many(self):
        path = self.h.base / "rows.jsonl"
        for count in (0, 1, 2):
            rows = [{"job_key": str(i)} for i in range(count)]
            path.write_text("\n".join(map(json.dumps, rows)))
            self.assertEqual(prefilter.read_candidates(path), rows)

    def test_seen_cache_hits_and_policy_invalidation(self):
        seen_cache.update_seen(self.h.root, [
            {"job_key": "linkedin:1001", "url": "https://www.linkedin.com/jobs/view/1001/?refId=abc",
             "decision": "excluded_years", "policy_version": "core-v1"},
            {"job_key": "linkedin:1002", "url": "https://www.linkedin.com/jobs/view/1002/",
             "decision": "qualified_saved", "policy_version": "core-v1"},
        ], policy_version="core-v1")
        # Same policy version: both hit (even via tracking URL)
        check1 = seen_cache.check_seen(self.h.root, [
            {"source_job_id": "1001", "source": "linkedin", "url": "https://www.linkedin.com/jobs/view/1001/"},
            {"source_job_id": "1002", "source": "linkedin", "url": "https://www.linkedin.com/jobs/view/1002/"},
            {"source_job_id": "1003", "source": "linkedin", "url": "https://www.linkedin.com/jobs/view/1003/"},
        ], policy_version="core-v1")
        self.assertEqual(check1["cache_hits"], 2)
        self.assertEqual(check1["needs_check"], 1)
        # Policy bump: soft exclusion invalidates, permanent qualified_saved stays hit
        check2 = seen_cache.check_seen(self.h.root, [
            {"source_job_id": "1001", "source": "linkedin"},
            {"source_job_id": "1002", "source": "linkedin"},
        ], policy_version="core-v2")
        self.assertEqual(check2["cache_hits"], 1)
        self.assertEqual(check2["needs_check"], 1)

    def test_applied_cache_distinguishes_exact_role_and_company_only(self):
        applied_cache.update_applied(self.h.root, [
            {"company": "FinCo, Inc.", "role": "Software Engineer II - Identity", "posting_id": "10000042",
             "source": "gmail", "evidence_ref": "gmail:msg-1"},
            {"company": "PayCo", "role": "", "source": "gmail", "evidence_ref": "gmail:msg-2"},
        ], gmail_sync_at="2026-12-05T17:00:00+00:00")
        res = applied_cache.check_applied(self.h.root, [
            {"company": "FinCo", "title": "Software Engineer II - Identity", "source_job_id": "10000042"},
            {"company": "PayCo", "title": "Backend Engineer", "source_job_id": "9999"},
            {"company": "CloudAI", "title": "Software Engineer, Backend", "source_job_id": "8888"},
        ])
        self.assertEqual(res["verified_applied_count"], 1)
        self.assertEqual(res["possible_prior_count"], 1)
        self.assertEqual(res["unapplied_count"], 1)
        self.assertEqual(res["last_gmail_sync_at"], "2026-12-05T17:00:00+00:00")

    def test_packet_precheck_and_render_verify_brief_and_metrics(self):
        pkt = {
            "schema_version": 1,
            "packet_id": "careers-test-1",
            "workbook_id": "wb-test-1",
            "source": "careers_dataset",
            "observed_at": "2026-12-05T17:00:00Z",
            "policy": {"id": "core", "version": "core-v1", "source": "careers_dataset"},
            "jobs": [{
                "job_key": "acme:123",
                "source_job_id": "123",
                "company": "Acme AI",
                "title": "Applied AI Engineer",
                "url": "https://jobs.ashbyhq.com/acme/123",
                "provider": "Official ATS",
                "location": "New York, NY",
                "level": "Mid-level",
                "fit_reason": "Applied AI backend role.",
                "qualification": {
                    "decision": "QUALIFY", "tier": "core", "required_years": 2,
                    "checked_at": "2026-12-05T17:00:00Z",
                    "evidence": {
                        "identity": {"url": "https://jobs.ashbyhq.com/acme/123", "quote": "Applied AI Engineer"},
                        "requirements": {"url": "https://jobs.ashbyhq.com/acme/123", "quote": "2+ years Python"},
                        "location": {"url": "https://jobs.ashbyhq.com/acme/123", "quote": "New York, NY"},
                        "availability": {"url": "https://jobs.ashbyhq.com/acme/123", "quote": "Apply"},
                    },
                },
                "sightings": [{"id": "acme-123-1", "observed_at": "2026-12-05T17:00:00Z"}],
            }],
        }
        pkt_path = self.h.base / "careers-pkt.json"
        pkt_path.write_text(json.dumps(pkt))
        pre = report_helpers.packet_precheck(self.h.root, pkt_path)
        self.assertTrue(pre["valid"])
        self.assertEqual(pre["source"], "careers_dataset")

        roles_in = self.h.base / "roles.json"
        roles_in.write_text(json.dumps({"roles": [
            {"source": "linkedin", "company": "Beta", "title": "Full Stack Engineer", "url": "https://www.linkedin.com/jobs/view/2001/", "referral_available": False},
            {"source": "linkedin", "company": "Alpha", "title": "Backend Engineer", "url": "https://www.linkedin.com/jobs/view/2002/", "referral_available": True},
            {"source": "careers_dataset", "company": "Acme AI", "title": "Applied AI Engineer", "url": "https://jobs.ashbyhq.com/acme/123", "referral_available": False},
        ]}))
        out_dir = self.h.base / "rendered"
        rendered = report_helpers.render_brief(self.config, "2026-12-06", roles_in, out_dir)
        self.assertEqual(rendered["subject"], "Job Search December 6th")
        md = (out_dir / "chat-report.md").read_text()
        self.assertIn("**LinkedIn Jobs**", md)
        self.assertIn("**Top Tech Careers**", md)
        # Referral-available role is prioritized first within LinkedIn Jobs
        self.assertLess(md.index("Alpha"), md.index("Beta"))

        verified_rows = self.h.base / "verified.json"
        rows = [dict(role, prior_preparation=False, possible_prior_application=False)
                for role in q.read(roles_in)["roles"]]
        q.atomic(verified_rows, {"rows": rows})
        ver = report_helpers.verify_brief(self.config, out_dir, verified_rows)
        self.assertTrue(ver["chat_and_mime_match"])
        self.assertEqual(ver["roles_verified"], 3)

        logged = report_helpers.log_metrics(self.h.root, {"source": "linkedin", "cache_hits": 120})
        self.assertTrue(logged["logged"])
        self.assertTrue(Path(logged["path"]).is_file())

    def test_ats_diff_detects_only_new_ids_on_second_run(self):
        sources = self.h.base / "boards.json"
        sources.write_text(json.dumps([
            {"company": "Acme", "provider": "greenhouse", "api_url": "https://boards-api.greenhouse.io/v1/boards/acme/jobs?content=true", "rating": 4.2},
            {"company": "CustomPortal", "provider": "", "api_url": "https://custom.example.com/careers"},
        ]))
        payload1 = {"jobs": [
            {"id": 101, "title": "Software Engineer", "absolute_url": "https://job-boards.greenhouse.io/acme/jobs/101",
             "location": {"name": "New York, NY"}, "content": "<p>2+ years Python</p>"},
            {"id": 102, "title": "Senior Staff Engineer", "absolute_url": "https://job-boards.greenhouse.io/acme/jobs/102",
             "location": {"name": "New York, NY"}, "content": "<p>8+ years</p>"},
        ]}
        payload2 = {"jobs": payload1["jobs"] + [
            {"id": 103, "title": "Applied AI Engineer", "absolute_url": "https://job-boards.greenhouse.io/acme/jobs/103",
             "location": {"name": "US Remote"}, "content": "<p>Build LLM apps</p>"},
        ]}
        with patch.object(ats_fetcher, "_http_json", side_effect=[payload1, payload2]):
            r1 = ats_fetcher.run_ats_diff(self.config, sources, max_workers=2)
            r2 = ats_fetcher.run_ats_diff(self.config, sources, max_workers=2)
        self.assertEqual(r1["routes_succeeded"], 1)
        self.assertEqual(r1["fallback_only_companies_count"], 1)
        self.assertEqual(r1["new_jobs_detected"], 2)
        self.assertEqual(r1["candidates_for_llm_count"], 1)  # Senior Staff dropped by prefilter
        self.assertEqual(r2["unchanged_jobs_skipped"], 2)
        self.assertEqual(r2["new_jobs_detected"], 1)
        self.assertEqual(r2["candidates_for_llm"][0]["source_job_id"], "103")

    def test_six_month_company_cooloff_blocks_in_prefilter_and_auto_expires(self):
        cooloff.set_cooloffs(self.h.root, [
            {"company": "BetaAI", "aliases": ["BetaAI Labs"], "rejected_date": "2026-11-17",
             "cooloff_months": 6, "stage": "System Design", "role": "Software Engineer, Integrations"},
            {"company": "GammaSys", "rejected_date": "2026-08-31", "cooloff_months": 6, "stage": "System Design"},
        ])
        listed = cooloff.list_cooloffs(self.h.root, as_of="2026-12-05")
        self.assertEqual(listed["active_count"], 2)
        until_map = {e["company"]: e["cooloff_until"] for e in listed["active"]}
        self.assertEqual(until_map["BetaAI"], "2027-05-17")
        self.assertEqual(until_map["GammaSys"], "2027-02-28")  # Month-end clamping!

        cands = [
            {"job_key": "1", "company": "BetaAI Labs", "title": "Backend Engineer", "location": "New York, NY"},
            {"job_key": "2", "company": "CloudAI", "title": "Backend Engineer", "location": "New York, NY"},
        ]
        # Active before 2027-05-17
        pf_active = prefilter.prefilter_candidates(self.config, cands, as_of="2026-12-05")
        self.assertEqual(pf_active["reasons"].get("company_cooloff"), 1)
        self.assertEqual([c["company"] for c in pf_active["keep_for_llm"]], ["CloudAI"])

        # Auto-expires on 2027-05-17
        pf_expired = prefilter.prefilter_candidates(self.config, cands, as_of="2027-05-17")
        self.assertEqual(pf_expired["rejected_count"], 0)
        self.assertEqual(len(pf_expired["keep_for_llm"]), 2)

        # Toggle off disables cooloff filtering without losing entries
        cooloff.toggle_cooloff(self.h.root, False)
        pf_off = prefilter.prefilter_candidates(self.config, cands, as_of="2026-12-05")
        self.assertEqual(pf_off["rejected_count"], 0)
        cooloff.toggle_cooloff(self.h.root, True)

        # Newly expired announcement lifecycle: none before expiry, announced once on expiry, suppressed after ack
        self.assertEqual(cooloff.newly_expired_cooloffs(self.h.root, as_of="2027-02-27")["count"], 0)
        exp = cooloff.newly_expired_cooloffs(self.h.root, as_of="2027-02-28")
        self.assertEqual([e["company"] for e in exp["newly_expired"]], ["GammaSys"])

        roles_in = self.h.base / "cooloff-roles.json"
        roles_in.write_text(json.dumps({"roles": []}))
        out_dir = self.h.base / "cooloff-brief"
        report_helpers.render_brief(self.config, "2027-02-28", roles_in, out_dir)
        md = (out_dir / "chat-report.md").read_text()
        self.assertIn("**Cooloff ended — eligible to reapply**", md)
        self.assertIn("GammaSys (6-month cooloff ended February 28, 2027)", md)
        verified_empty = self.h.base / "empty-rows.json"
        verified_empty.write_text(json.dumps({"rows": []}))
        report_helpers.verify_brief(self.config, out_dir, verified_empty)

        ack = cooloff.ack_expired_cooloffs(self.h.root, as_of="2027-02-28")
        self.assertEqual(ack["acknowledged"], ["GammaSys"])
        self.assertEqual(cooloff.newly_expired_cooloffs(self.h.root, as_of="2027-03-01")["count"], 0)

    def test_workday_eightfold_oracle_hcm_and_rolling_union_zero_churn(self):
        sources = self.h.base / "top500-sample.json"
        sources.write_text(json.dumps([
            {
                "company": "Intel", "provider": "workday",
                "api_url": "https://intel.wd1.myworkdayjobs.com/wday/cxs/intel/External/jobs",
                "board_url": "https://intel.wd1.myworkdayjobs.com/External",
            },
            {
                "company": "Microsoft", "provider": "eightfold",
                "api_url": "https://apply.careers.microsoft.com/api/pcsx/search?domain=microsoft.com&query=&location=United+States&start=0&sort_by=timestamp",
            },
            {
                "company": "Dell", "provider": "oracle-hcm",
                "api_url": "https://enterpriseplatform.dell.com/hcmRestApi/resources/latest/recruitingCEJobRequisitions?onlyData=true&expand=requisitionList.secondaryLocations&finder=findReqs;siteNumber=careers,limit=25,offset=0,sortBy=POSTING_DATES_DESC",
                "job_url_prefix": "https://enterpriseplatform.dell.com/hcmUI/CandidateExperience/en/sites/careers/job/",
            },
        ]))

        # Simulate 3 runs for Workday where job A drops off the window on run 2 and re-enters on run 3
        wd_run1 = {"total": 2, "jobPostings": [
            {"title": "Software Engineer", "externalPath": "/job/US/SWE_JR1", "locationsText": "New York, NY", "postedOn": "Posted Today", "bulletFields": ["Spotlight Job", "JR1"]},
            {"title": "Backend Engineer", "externalPath": "/job/US/BE_JR2", "locationsText": "US Remote", "postedOn": "Posted Yesterday", "bulletFields": ["JR2"]},
        ]}
        wd_run2 = {"total": 2, "jobPostings": [
            {"title": "Applied AI Engineer", "externalPath": "/job/US/AI_JR3", "locationsText": "New York, NY", "postedOn": "Posted Today", "bulletFields": ["JR3"]},
            {"title": "Software Engineer", "externalPath": "/job/US/SWE_JR1", "locationsText": "New York, NY", "postedOn": "Posted Yesterday", "bulletFields": ["JR1"]},
        ]}
        wd_run3 = {"total": 2, "jobPostings": [
            {"title": "Applied AI Engineer", "externalPath": "/job/US/AI_JR3", "locationsText": "New York, NY", "postedOn": "Posted Yesterday", "bulletFields": ["JR3"]},
            {"title": "Backend Engineer", "externalPath": "/job/US/BE_JR2", "locationsText": "US Remote", "postedOn": "Posted 2 Days Ago", "bulletFields": ["JR2"]},
        ]}
        ef_payload = {"data": {"count": 1, "positions": [
            {"id": 9001, "name": "Software Engineer II", "locations": ["United States, New York, New York"], "postedTs": 1796450400, "positionUrl": "/careers/job/9001"}
        ]}}
        oh_payload = {"items": [{"TotalJobsCount": 1, "requisitionList": [
            {"Id": "R3001", "Title": "Software Engineer", "PrimaryLocation": "New York, United States", "PostedDate": "2026-12-05", "WorkplaceType": "Remote"}
        ]}]}

        wd_iter = iter([wd_run1, wd_run2, wd_run3])
        def fake_http(url, *, method="GET", body=None, timeout=15, retries=1):
            if "myworkdayjobs.com" in url:
                return next(wd_iter)
            if "microsoft.com" in url:
                return ef_payload
            return oh_payload

        with patch.object(ats_fetcher, "_http_json", side_effect=fake_http):
            r1 = ats_fetcher.run_ats_diff(self.config, sources, max_workers=1, snapshot_file="test-snap.json")
            r2 = ats_fetcher.run_ats_diff(self.config, sources, max_workers=1, snapshot_file="test-snap.json")
            r3 = ats_fetcher.run_ats_diff(self.config, sources, max_workers=1, snapshot_file="test-snap.json")

        self.assertEqual(r1["routes_succeeded"], 3)
        self.assertEqual(r1["new_jobs_detected"], 4)
        urls_r1 = {j["company"]: j["url"] for j in r1["candidates_for_llm"]}
        self.assertEqual(urls_r1["Intel"], "https://intel.wd1.myworkdayjobs.com/External/job/US/BE_JR2")
        self.assertEqual(urls_r1["Microsoft"], "https://apply.careers.microsoft.com/careers/job/9001")
        self.assertEqual(urls_r1["Dell"], "https://enterpriseplatform.dell.com/hcmUI/CandidateExperience/en/sites/careers/job/R3001")
        # Run 2 detects ONLY genuinely new JR3
        self.assertEqual(r2["new_jobs_detected"], 1)
        self.assertEqual(r2["candidates_for_llm"][0]["source_job_id"], "job/US/AI_JR3")
        # Run 3: JR2 bounced back into window -> rolling union guarantees ZERO false-positive churn!
        self.assertEqual(r3["new_jobs_detected"], 0)
        self.assertEqual(r3["unchanged_jobs_skipped"], 4)

    def test_ats_self_healing_repair_retries_cooldown_silent_empty_and_quarantine(self):
        import urllib.error
        sources = self.h.base / "top500-repair.json"
        fallback_csv = self.h.base / "top500-fallback.csv"
        sources.write_text(json.dumps({
            "schema_version": 1,
            "companies": [
                {"priority_rank": 10, "employer_id": "us:broken404.com", "company": "Broken404", "provider": "greenhouse",
                 "board_token": "oldslug", "api_url": "https://boards-api.greenhouse.io/v1/boards/oldslug/jobs?content=true",
                 "board_url": "https://job-boards.greenhouse.io/oldslug"},
                {"priority_rank": 20, "employer_id": "us:rate429.com", "company": "Rate429", "provider": "workday",
                 "board_token": "r429/Ext", "api_url": "https://r429.wd5.myworkdayjobs.com/wday/cxs/r429/Ext/jobs",
                 "board_url": "https://r429.wd5.myworkdayjobs.com/Ext"},
                {"priority_rank": 30, "employer_id": "us:emptyboard.com", "company": "EmptyBoard", "provider": "greenhouse",
                 "board_token": "emptyb", "api_url": "https://boards-api.greenhouse.io/v1/boards/emptyb/jobs?content=true",
                 "board_url": "https://job-boards.greenhouse.io/emptyb"},
            ],
        }))

        # Seed EmptyBoard with 6 active jobs first so a subsequent 0-job response triggers silent-empty guard
        six_jobs = {"jobs": [
            {"id": i, "title": f"Software Engineer {i}", "absolute_url": f"https://job-boards.greenhouse.io/emptyb/jobs/{i}",
             "location": {"name": "New York, NY"}} for i in range(1, 7)
        ]}

        def run1_http(url, **kw):
            if "oldslug" in url:
                raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
            if "r429" in url:
                raise urllib.error.HTTPError(url, 429, "Too Many Requests", {}, None)
            return six_jobs

        def run2_http(url, **kw):
            if "oldslug" in url:
                raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
            if "r429" in url:
                raise urllib.error.HTTPError(url, 429, "Too Many Requests", {}, None)
            return {"jobs": []}  # Silent empty parse #1

        def run3_http(url, **kw):
            if "oldslug" in url:
                raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
            if "r429" in url:
                raise urllib.error.HTTPError(url, 429, "Too Many Requests", {}, None)
            return {"jobs": []}  # Silent empty parse #2

        with patch.object(ats_fetcher, "_http_json", side_effect=run1_http):
            r1 = ats_fetcher.run_ats_diff(self.config, sources, max_workers=1, snapshot_file="rep-snap.json", health_file="rep-health.json")
        # After 1 failure, neither 404 nor 429 should trigger repair yet
        self.assertEqual(r1["repair_needed_count"], 0)

        with patch.object(ats_fetcher, "_http_json", side_effect=run2_http):
            r2 = ats_fetcher.run_ats_diff(self.config, sources, max_workers=1, snapshot_file="rep-snap.json", health_file="rep-health.json")
        # Run 2: Broken404 hits 2 consecutive 404s -> needs_repair! Rate429 still transient_retry (needs 3). EmptyBoard has 1 suspect empty (snapshot preserved!).
        self.assertEqual([x["company"] for x in r2["repair_needed_routes"]], ["Broken404"])
        self.assertEqual(r2["suspect_empty_routes_count"], 1)
        snap = json.loads((self.h.root / "state/rep-snap.json").read_text())
        self.assertEqual(len(snap["boards"]["emptyboard"]["job_ids"]), 6)  # Snapshot NOT wiped!

        # Run 3: EmptyBoard hits 2nd suspect empty -> needs_repair! Rate429 hits 3rd 429 -> needs_repair!
        with patch.object(ats_fetcher, "_http_json", side_effect=run3_http):
            r3 = ats_fetcher.run_ats_diff(self.config, sources, max_workers=1, snapshot_file="rep-snap.json", health_file="rep-health.json")
        self.assertEqual(r3["repair_needed_count"], 3)

        # Per-run cap (max_per_run=2) limits sub-agent fanout even when 3 are waiting
        cands = ats_repair.list_repair_candidates(self.h.root, health_file="rep-health.json", max_per_run=2, as_of="2026-12-05")
        self.assertEqual(cands["eligible_count"], 2)
        self.assertEqual(cands["total_waiting_repair"], 3)
        self.assertEqual(cands["candidates"][0]["company"], "Broken404")  # hard_not_found prioritized first

        # Attempt 1 fails on Broken404 -> cooldown blocks immediate retry for 7 days
        f1 = ats_repair.record_repair_outcome(self.h.root, "Broken404", "failed", sources_path=sources, fallback_csv_path=fallback_csv,
                                              health_file="rep-health.json", notes="Careers page timed out", as_of="2026-12-05")
        self.assertEqual(f1["final_status"], "needs_repair")
        self.assertEqual(f1["repair_attempts"], 1)
        cands_next_day = ats_repair.list_repair_candidates(self.h.root, health_file="rep-health.json", max_per_run=5, as_of="2026-12-06")
        self.assertNotIn("Broken404", [c["company"] for c in cands_next_day["candidates"]])
        self.assertEqual(cands_next_day["skipped_cooldown"][0]["company"], "Broken404")

        # Attempt 2 fails after cooldown -> auto-quarantined & demoted to fallback CSV!
        f2 = ats_repair.record_repair_outcome(self.h.root, "Broken404", "failed", sources_path=sources, fallback_csv_path=fallback_csv,
                                              health_file="rep-health.json", notes="Confirmed moved to custom WAF portal", as_of="2026-12-13")
        self.assertEqual(f2["final_status"], "quarantined")
        self.assertTrue(f2["demoted_to_fallback"])
        self.assertTrue(fallback_csv.is_file())
        self.assertIn("Broken404", fallback_csv.read_text())

        # EmptyBoard confirmed genuinely 0 open roles -> verified_empty_ok resets to healthy
        ok_empty = ats_repair.record_repair_outcome(self.h.root, "EmptyBoard", "verified_empty_ok",
                                                    health_file="rep-health.json", notes="Hiring freeze confirmed", as_of="2026-12-05")
        self.assertEqual(ok_empty["final_status"], "healthy")

        # Rate429 repaired to Eightfold with live verification -> updates JSON board & resets health
        with patch.object(ats_fetcher, "_http_json", return_value={"data": {"count": 1, "positions": [
            {"id": 77, "name": "Software Engineer", "locations": ["New York, NY"], "postedTs": 1796450400, "positionUrl": "/careers/job/77"}
        ]}}):
            rep = ats_repair.apply_repair(
                self.h.root, sources, "Rate429", "eightfold",
                "https://r429.eightfold.ai/api/pcsx/search?domain=r429.com&query=&location=United+States&start=0&sort_by=timestamp",
                board_url="https://r429.eightfold.ai/careers", board_token="r429.eightfold.ai",
                health_file="rep-health.json", notes="Switched from rate-limited Workday to Eightfold", as_of="2026-12-05",
            )
        self.assertEqual(rep["action"], "repaired")
        self.assertEqual(rep["verified_page_jobs"], 1)
        updated_src = json.loads(sources.read_text())
        self.assertEqual([c["company"] for c in updated_src["companies"]], ["Rate429", "EmptyBoard"])
        self.assertEqual(updated_src["companies"][0]["provider"], "eightfold")
        self.assertTrue((self.h.root / "evidence/ats-repair-history.jsonl").is_file())

    def test_identity_urls_scoped_applied_watermark_ledger_and_narrow_prefilter(self):
        # 1. seen_cache.normalize_url preserves identity query params and strips UTM/refId
        u1 = seen_cache.normalize_url("https://careers.example.com/job?id=R100&utm_source=linkedin")
        u2 = seen_cache.normalize_url("https://careers.example.com/job?id=R200&refId=xyz")
        self.assertNotEqual(u1, u2)
        self.assertEqual(u1, "https://careers.example.com/job?id=R100")
        self.assertEqual(u2, "https://careers.example.com/job?id=R200")

        # 2. applied_cache: targeted check never advances last_gmail_sync_at; no broad-title false positives; employer-scoped IDs
        applied_cache.update_applied(self.h.root, [
            {"company": "CloudCorp", "role": "Software Engineer II - Agents and Platforms", "source": "gmail", "evidence_ref": "gmail:m1"},
            {"company": "DataCorp Technologies", "role": "Backend Software Engineer - Application Development", "source": "gmail", "evidence_ref": "gmail:p1"},
            {"company": "CompanyA", "role": "Platform Engineer", "posting_id": "12345", "source": "gmail", "evidence_ref": "gmail:a1"},
        ], mailbox_wide_sync_at="2026-12-06T09:00:00Z")
        t_res = applied_cache.update_applied(self.h.root, [], targeted_check_at="2026-12-06T10:35:00Z")
        self.assertEqual(t_res["last_gmail_sync_at"], "2026-12-06T09:00:00Z")
        self.assertEqual(t_res["last_targeted_check_at"], "2026-12-06T10:35:00Z")

        chk = applied_cache.check_applied(self.h.root, [
            {"company": "CloudCorp", "title": "Software Engineer II", "source_job_id": "10000101", "url": "https://www.linkedin.com/jobs/view/10000101/"},
            {"company": "DataCorp Technologies", "title": "Backend Software Engineer - Core", "source_job_id": "10000102", "url": "https://www.linkedin.com/jobs/view/10000102/"},
            {"company": "CompanyB", "title": "Platform Engineer", "source_job_id": "12345", "url": "https://companyb.com/jobs/12345"},
            {"company": "CompanyA", "title": "Platform Engineer", "source_job_id": "12345", "url": "https://companya.com/jobs/12345"},
        ])
        self.assertEqual(chk["verified_applied_count"], 1)
        self.assertEqual(chk["verified_applied"][0]["company"], "CompanyA")
        self.assertNotIn("DataCorp Technologies", [x["company"] for x in chk["verified_applied"]])
        self.assertNotIn("CloudCorp", [x["company"] for x in chk["verified_applied"]])

        # 3. sync_applied_from_ledger ingests ONLY confirmed submitted states, never drafts/holds/unknowns
        ledger = self.h.base / "ledger.json"
        ledger.write_text(json.dumps({"jobs": [
            {"company": "CodeHost", "role": "Software Engineer II, Enterprise Server", "requisition_id": "2026-7503",
             "linkedin_url": "https://www.linkedin.com/jobs/view/10000103/", "state": "submitted_confirmed"},
            {"company": "PayCo", "role": "Backend Engineer", "job_key": "payco:draft1", "state": "draft"},
            {"company": "FruitCo", "role": "Software Engineer", "job_key": "fruitco:hold1", "state": "referral_hold"},
            {"company": "SocialCo", "role": "SWE", "job_key": "socialco:unk1", "state": "closed_tab_assumed"},
        ]}))
        lres = applied_cache.sync_applied_from_ledger(self.h.root, ledger)
        self.assertEqual(lres["ledger_confirmed_ingested"], 1)
        self.assertEqual(lres["ledger_skipped_non_confirmed"], 3)
        gh_chk = applied_cache.check_applied(self.h.root, [
            {"company": "CodeHost", "title": "Software Engineer II, Enterprise Server", "source_job_id": "10000103", "url": "https://www.linkedin.com/jobs/view/10000103/"},
            {"company": "FruitCo", "title": "Software Engineer", "job_key": "fruitco:hold1", "url": "https://jobs.fruitco.example/1"},
        ])
        self.assertEqual(gh_chk["verified_applied_count"], 1)
        self.assertEqual(gh_chk["verified_applied"][0]["company"], "CodeHost")
        self.assertEqual(gh_chk["unapplied_count"], 1)

        # 4. Narrow anchored prefilter drops retail/warehouse noise while preserving specialized developer titles
        pf = prefilter.prefilter_candidates(self.config, [
            {"job_key": "n1", "company": "RetailCo", "title": "Seasonal Retail Associate", "location": "New York, NY"},
            {"job_key": "n2", "company": "ShipCo", "title": "Part-Time Package Handler", "location": "New York, NY"},
            {"job_key": "k1", "company": "TradeCo", "title": "Quantitative Developer", "location": "New York, NY"},
            {"job_key": "k2", "company": "FundCo", "title": "Desk Developer", "location": "New York, NY"},
        ])
        self.assertEqual({x["job_key"] for x in pf["keep_for_llm"]}, {"k1", "k2"})
        self.assertEqual(pf["reasons"].get("excluded_duties"), 2)

        # 5. seen_cache.remove_seen clears erroneous permanent exclusion
        seen_cache.update_seen(self.h.root, [{"job_key": "linkedin:10000102", "decision": "already_applied"}])
        rem = seen_cache.remove_seen(self.h.root, ["linkedin:10000102"])
        self.assertEqual(rem["removed"], ["linkedin:10000102"])
        self.assertEqual(seen_cache.check_seen(self.h.root, [{"job_key": "linkedin:10000102"}])["needs_check"], 1)

    def test_jsonl_ledger_sync_collapses_latest_and_matches_ats_variants(self):
        ashby_uuid = "11111111-2222-3333-4444-555555555555"
        lever_uuid = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
        jsonl_path = self.h.base / "applications.jsonl"
        events = [
            {"app_id": f"flowstack:{ashby_uuid}", "company": "FlowStack", "req_id": ashby_uuid,
             "title": "Software Engineer, Compute Operations",
             "url": f"https://jobs.ashbyhq.com/flowstack/{ashby_uuid}/application", "status": "filled_ready", "ts": "2026-12-06T10:00:00Z"},
            {"app_id": f"flowstack:{ashby_uuid}", "company": "FlowStack", "req_id": ashby_uuid,
             "title": "Software Engineer, Compute Operations",
             "url": f"https://jobs.ashbyhq.com/flowstack/{ashby_uuid}/application", "status": "submitted_by_user", "ts": "2026-12-07T12:00:00Z"},
            {"app_id": f"healthco:{lever_uuid}", "company": "HealthCo", "req_id": lever_uuid,
             "title": "Backend Software Engineer II", "url": f"https://jobs.lever.co/healthco/{lever_uuid}", "status": "withdrawn"},
            {"app_id": "temp:99", "company": "TempCo", "req_id": "99", "title": "SWE",
             "url": "https://jobs.ashbyhq.com/tempco/99999999-9999-9999-9999-999999999999", "status": "filled_ready"},
            {"app_id": "temp:99", "company": "TempCo", "req_id": "99", "title": "SWE",
             "url": "https://jobs.ashbyhq.com/tempco/99999999-9999-9999-9999-999999999999", "status": "screened"},
            {"app_id": "educorp:1008392", "company": "EduCorp", "req_id": "1008392",
             "title": "Software Engineer", "url": "https://www.educorp.example/careers?gh_jid=1008392", "status": "skipped"},
        ]
        jsonl_path.write_text("\n".join(json.dumps(e) for e in events) + "\n")
        res = applied_cache.sync_applied_from_ledger(self.h.root, jsonl_path)
        self.assertEqual(res["ledger_confirmed_ingested"], 3)
        self.assertEqual(res["ledger_skipped_non_confirmed"], 1)

        chk = applied_cache.check_applied(self.h.root, [
            {"company": "FlowStack", "title": "Software Engineer, Compute Operations", "source_job_id": "10000201",
             "url": f"https://jobs.ashbyhq.com/flowstack/{ashby_uuid}"},
            {"company": "HealthCo", "title": "Backend Software Engineer II",
             "url": f"https://jobs.lever.co/healthco/{lever_uuid}/apply"},
            {"company": "TempCo", "title": "SWE",
             "url": "https://jobs.ashbyhq.com/tempco/99999999-9999-9999-9999-999999999999"},
            {"company": "EduCorp", "title": "Software Engineer, Admin Dashboard",
             "url": "https://job-boards.greenhouse.io/educorp/jobs/1008392"},
        ])
        self.assertEqual(chk["verified_applied_count"], 3)
        by_co = {x["company"]: x["record_kind"] for x in chk["verified_applied"]}
        self.assertEqual(by_co, {"FlowStack": "applied", "HealthCo": "applied", "EduCorp": "skipped"})
        self.assertEqual([u["company"] for u in chk["unapplied"]], ["TempCo"])

    def test_blocklist_markdown_holds_enforced_with_aliases(self):
        bl = self.h.base / "temporary-application-blocklists.md"
        bl.write_text(
            "# Temporary application blocklists\n\n"
            "## One-week holds\n\n"
            "| Company | Scope | Requisition or posting link | Added (Eastern) | Reconsider on (Eastern) | Reason or release note |\n"
            "| --- | --- | --- | --- | --- | --- |\n"
            "| ExpiredCo | Company-wide | All | 2026-11-30 | 2026-12-07 | Expired today |\n\n"
            "## Six-month holds\n\n"
            "| Company | Scope | Requisition or posting link | Added (Eastern) | Reconsider on (Eastern) | Reason or release note |\n"
            "| --- | --- | --- | --- | --- | --- |\n"
            "| HoldCorp (HoldCorp Technologies) | Company-wide | All requisitions | 2026-12-07 | 2027-06-07 | Waitlist |\n\n"
            "## Applying the holds\n"
        )
        active = cooloff.active_cooloff_map(self.h.root, as_of="2026-12-07", blocklist_path=bl)
        self.assertIn("holdcorp", active)
        self.assertIn(applied_cache.norm_company("HoldCorp Technologies"), active)
        self.assertNotIn("expiredco", active)

    def test_render_and_verify_brief_filters_applied_cooloff_tags_gmail_and_renders_backlog(self):
        applied_cache.update_applied(self.h.root, [
            {"company": "AppliedCo", "role": "Backend Engineer", "url": "https://jobs.ashbyhq.com/applied/11111111-1111-1111-1111-111111111111", "source": "gmail"},
            {"company": "SkipCo", "role": "Platform Engineer", "url": "https://jobs.ashbyhq.com/skipco/22222222-2222-2222-2222-222222222222", "state": "skipped", "source": "application_ledger"},
            {"company": "AmbigCo", "role": "", "source": "gmail", "evidence_ref": "gmail:ambig-1"},
        ])
        cooloff.set_cooloffs(self.h.root, [
            {"company": "CoolCo", "rejected_date": "2026-12-01", "cooloff_months": 6, "stage": "Final"}
        ])
        bl = self.h.base / "blocklist.md"
        bl.write_text(
            "## Six-month holds\n\n"
            "| Company | Scope | Requisition or posting link | Added (Eastern) | Reconsider on (Eastern) | Reason |\n"
            "| --- | --- | --- | --- | --- | --- |\n"
            "| HoldCo (HoldCo Labs) | Company-wide | All | 2026-12-07 | 2027-06-07 | Waitlist |\n"
        )
        brief_in = self.h.base / "brief-in.json"
        brief_in.write_text(json.dumps({
            "roles": [
                {"source": "linkedin", "company": "AppliedCo", "title": "Backend Engineer", "url": "https://jobs.ashbyhq.com/applied/11111111-1111-1111-1111-111111111111/application"},
                {"source": "linkedin", "company": "CoolCo", "title": "AI Engineer", "url": "https://jobs.ashbyhq.com/coolco/1"},
                {"source": "email", "company": "AmbigCo", "title": "Product Engineer", "url": "https://jobs.ashbyhq.com/ambigco/1"},
                {"source": "careers_dataset", "company": "FreshCo", "title": "Distributed Systems Engineer", "url": "https://jobs.ashbyhq.com/freshco/1", "is_fresh_24h": True},
            ],
            "backlog_roles": [
                {"source": "careers_dataset", "company": "FreshCo", "title": "Distributed Systems Engineer", "url": "https://jobs.ashbyhq.com/freshco/1"},
                {"source": "email", "company": "SkipCo", "title": "Platform Engineer", "url": "https://jobs.ashbyhq.com/skipco/22222222-2222-2222-2222-222222222222"},
                {"source": "linkedin", "company": "HoldCo Labs", "title": "Backend Engineer", "url": "https://www.linkedin.com/jobs/view/9990001/"},
                {"source": "linkedin", "company": "OldCo", "title": "Full Stack Engineer", "url": "https://www.linkedin.com/jobs/view/9990002/", "referral_available": True, "first_seen": "2026-12-04"},
            ],
        }))
        out_dir = self.h.base / "rendered-full"
        res = report_helpers.render_brief(self.config, "2026-12-07", brief_in, out_dir, blocklist_path=bl)
        self.assertEqual(res["total_roles"], 2)
        self.assertEqual(res["backlog_count"], 1)
        self.assertEqual(res["suppressed_applied_count"], 2)
        self.assertEqual(res["suppressed_cooloff_count"], 2)

        md = (out_dir / "chat-report.md").read_text()
        plain = (out_dir / "email.txt").read_text()
        html_txt = (out_dir / "email.html").read_text()
        for body in (md, plain, html_txt):
            self.assertIn("AmbigCo", body)
            self.assertIn("[Possible prior application — check Gmail]", body)
            self.assertIn("Still unapplied from previous days", body)
            self.assertIn("OldCo", body)
            self.assertIn("[Referral available]", body)
            for gone in ("AppliedCo", "CoolCo", "SkipCo", "HoldCo"):
                self.assertNotIn(gone, body)

        verified = self.h.base / "verified-full.json"
        source = q.read(brief_in)
        rows = [dict(r, referral_available=r.get("referral_available", False), prior_preparation=False,
                     possible_prior_application=r["company"] == "AmbigCo")
                for r in [*source["roles"][2:], source["backlog_roles"][-1]]]
        q.atomic(verified, {"rows": rows})
        ver = report_helpers.verify_brief(self.config, out_dir, verified)
        self.assertTrue(ver["chat_and_mime_match"])
        self.assertEqual(ver["roles_verified"], 3)


if __name__ == "__main__":
    unittest.main()
