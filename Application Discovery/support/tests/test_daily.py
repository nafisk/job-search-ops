import datetime as dt
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from job_search_ops import daily, queue as q, prefilter, report_helpers, seen_cache


class DailyTests(unittest.TestCase):
    def test_previous_evening_across_calendar_boundary_and_separate_unconsumed(self):
        with tempfile.TemporaryDirectory() as temp:
            calls = []
            def collect(root, wb, src, slot, consumed, superseded):
                calls.append(slot)
                return dict(source=src, consumed=len(calls)==1, status="complete",
                            staged=3, unique=2), {"a","b"} if src == "linkedin" else set()
            with patch.object(daily.setup, "runtime_profile", return_value={"trackers":{"jobs":{"workbook_id":"a"}}}), patch.object(daily, "slot_input", side_effect=collect):
                result = daily.inputs({"instance_root":temp}, "2027-01-01")
            self.assertEqual(calls, ["2026-12-31-1700","2027-01-01-0400","2027-01-01-0500"])
            self.assertEqual(result["linkedin_unique_verified"], 2)
            self.assertEqual((result["staged_verified"],result["unconsumed_verified"]), (9,6))

    def test_missing_is_partial_and_not_a_zero_scan(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(daily.setup, "runtime_profile", return_value={"trackers":{"jobs":{"workbook_id":"a"}}}):
            res=daily.inputs({"instance_root":temp}, "2026-01-10")
            self.assertEqual(res["coverage"],"partial")
            self.assertIsNone(res["linkedin_unique_verified"])
            self.assertTrue(all("staged" not in v for v in res["collector_slots"]))

    def test_mixed_manifests_and_incomplete_cards(self):
        def make():
            return dict(feed="premium",total_cards=2,end_evidence="End of results",pages=[
                dict(page=1,cards=[{"id":"123"}]),dict(page=2,cards=[{"source_job_id":"124"}])])
        self.assertEqual(daily.feed_counts(make(),"premium"),(2,{"123","124"}))
        for change in ({"cards":[{"id":"123"}]}, {"cards":[{"viewed":True}]}, {"active_page":1}, {"count":4}):
            data=make()
            data["pages"][1].update(change)
            self.assertRaises(q.ProtocolError,daily.feed_counts,data,"premium")
        data=make()
        del data["end_evidence"]
        self.assertRaises(q.ProtocolError,daily.feed_counts,data,"premium")

    def test_unrelated_occupations_and_engineering_guard(self):
        for title,wanted in [("Car Detailer - Part Time",False),("Personal Banker",False),
                  ("Retail Sales Floor Support",False),("Software Developer, Retail Sales",True),
                  ("Personal Banker Platform Engineer",True),("Truck Driver Software Engineer",True)]:
            self.assertEqual(prefilter.evaluate_candidate(dict(title=title),employer_patterns=[],title_patterns=[])[0],wanted,title)

    def test_reversible_holds_in_inventory(self):
        with tempfile.TemporaryDirectory() as t:
            cfg={"instance_root":t,"_profile":{"role_policy":{"excluded_levels":[]}}}
            roles=[dict(title="Engineer",url=str(i)) for i in range(5)]
            q.atomic(Path(t)/"state/freshness.json",{str(i):{"status":state} for i,state in enumerate(("mismatch","review","closed","unknown","live"))})
            self.assertEqual(list(report_helpers.current_inventory(cfg,roles)),roles[3:])

    def test_distinct_simplify_links_and_import_accounting(self):
        self.assertNotEqual(*[seen_cache.normalize_url("https://simplify.jobs/matches?viewMatch="+k) for k in ("one","two")])
        with tempfile.TemporaryDirectory() as t:
            r=seen_cache.update_seen(Path(t),[dict(job_key="x",decision="company_cooloff"),dict(job_key="y",decision="excluded")])
            self.assertEqual((r["input_count"],r["updated"],r["skipped_cooloff"]),(2,1,1))

    def test_morning_and_correction_are_separate_and_retry_is_not_double_counted(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            runs = []
            for rid, keys, wb in (("first", "ab", "w"), ("later", "c", "w"),
                                  ("repeat", "ab", "w"), ("other", "d", "z")):
                runs.append(dict(run_id=rid, started=str(len(runs)), source="coordinator", slot="2026-12-11-0600"))
                q.atomic(root / "evidence/runs" / rid / "coordinator/local-sync-receipt.json",
                         dict(workbook_id=wb, verified_at="2026-12-11T11:00:00Z", status="saved", receipt_id=rid,
                              new_jobs=[dict(job_key=k, source="email") for k in keys]))
            writes = list(daily.saved_runs(root, "w", "2026-12-11", runs[::-1]))
            self.assertEqual([(w["run_id"], w["saved"]) for w in writes], [("first", 2), ("later", 1)])
