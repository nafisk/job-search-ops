"""Offline board checkpoint, concurrency, evidence and rate-limit regression tests."""
from concurrent.futures import ThreadPoolExecutor
import tempfile
import threading
from pathlib import Path
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from job_search_ops import ats_fetcher as ats, queue as q


class Boards(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cfg = {"instance_root": str(self.root)}
        self.src = self.root / "boards.json"
        self.fast = dict(company="Fast", provider="greenhouse", api_url="https://example.org/jobs")
        self.other = dict(company="Other", provider="greenhouse", api_url="https://example.org/other")
        self.paced = dict(company="Paced", provider="workday",
                          api_url="https://test.wd1.myworkdayjobs.com/wday/cxs/test/site/jobs")
        self.payload = {"jobs": [{"id": 7, "title": "Engineer", "absolute_url": "https://example.org/job/7"}]}
        self.wd = {"jobPostings": [{"externalPath": "/job/7", "title": "Engineer"}]}
        q.atomic(self.src, [self.fast, self.paced])
        self.folder = self.root / "staging/board-progress/run-1/fast"
        self.snapshot = self.root / "state" / ats.SNAPSHOT_FILE

    def collect(self, lane="fast", run_id="run-1", **kwargs):
        return ats.run_ats_diff(self.cfg, self.src, run_id=run_id, lane=lane, run_prefilter=False, **kwargs)

    def test_ashby_explicit_hybrid_wins_and_location_tail_is_retained(self):
        card = dict(id="a", jobUrl="https://example.org/job/a", title="Engineer",
                    isRemote=True, workplaceType="Hybrid", location="Mountain View",
                    secondaryLocations=[{"location": "San Francisco"}],
                    descriptionPlain="x" * 4042 + "Workplace & Location: San Francisco or Mountain View")
        parsed = ats._parse_ashby(dict(company="Test", company_key="test"), dict(jobs=[card]))[0]
        self.assertEqual(parsed["location"], "Mountain View; San Francisco (Hybrid)")
        self.assertTrue(parsed["location_conflict"] and parsed["needs_detail"])
        self.assertIn("Workplace & Location", parsed["description"])
        self.assertEqual(ats._workplace("Boston", "Hybrid / Remote")["workplace_type"], "Hybrid / Remote")
        self.assertNotIn("(Remote)", ats._workplace("Boston", "Not remote")["location"])
        self.assertEqual(ats._workplace("US", "Remote")["location"], "US (Remote)")
        for value, status in [("", "missing"), ("x" * 25000, "truncated")]:
            text = ats._posting_text(value)
            self.assertTrue(text["needs_detail"])
            self.assertEqual(text["description_status"], status)
        self.assertTrue(ats._posting_text("short", summary=True)["needs_detail"])

    def test_mid_lane_index_and_restart_before_commit(self):
        q.atomic(self.src, [self.fast, self.other])
        published = threading.Event()
        save = ats._Progress.save

        def publish(progress, result, prior):
            save(progress, result, prior)
            published.set()

        def fake(url, **kwargs):
            if url == self.fast["api_url"]:
                return self.payload
            self.assertTrue(published.wait(5))
            index = q.read(self.folder / "progress.json")
            self.assertEqual((index["status"], index["routes_completed"], index["routes_total"]), ("running", 1, 2))
            entry = index["routes"]["fast"]
            record = q.read(self.folder / entry["file"])
            self.assertEqual(q.digest(record), entry["digest"])
            self.assertEqual(record["result"]["new_jobs"][0]["source_job_id"], "7")
            self.assertFalse(self.snapshot.exists())
            raise RuntimeError("simulate interrupted lane")

        with patch.object(ats._Progress, "save", publish), patch.object(ats, "_http_json", side_effect=fake):
            self.assertRaisesRegex(RuntimeError, "interrupted lane", self.collect)
        with patch.object(ats, "_http_json", return_value=self.payload) as fetch:
            run = self.collect()
            self.assertEqual((run["routes_recovered"], run["new_jobs_detected"]), (1, 2))
            self.assertEqual(fetch.call_count, 1)
            self.assertEqual(fetch.call_args.args[0], self.other["api_url"])
            recovered = self.collect()
            self.assertEqual(recovered["routes_recovered"], 2)
            self.assertEqual(run["candidates_for_llm"], recovered["candidates_for_llm"])
            self.assertEqual(fetch.call_count, 1)
            self.assertEqual(self.collect(run_id="run-2")["new_jobs_detected"], 0)
            self.assertRaises(q.ProtocolError, self.collect)

    def test_paced_and_fast_commit_disjoint_changes_and_resume_separately(self):
        barrier = threading.Barrier(2)

        def fetch(url, **kwargs):
            barrier.wait(timeout=5)
            return self.payload if url == self.fast["api_url"] else self.wd

        with patch.object(ats, "_http_json", side_effect=fetch) as http, ThreadPoolExecutor(2) as pool:
            self.assertEqual([r["new_jobs_detected"] for r in pool.map(self.collect, ("fast", "paced"))], [1, 1])
            self.assertEqual(set(q.read(self.snapshot)["boards"]), {"fast", "paced"})
            for lane in ("fast", "paced"):
                replay = self.collect(lane)
                self.assertEqual((replay["routes_recovered"], replay["details_required_count"]), (1, 1))
            self.assertEqual(http.call_count, 2)

    def test_429_survives_restart_without_retry_or_snapshot_poisoning(self):
        error = HTTPError(self.paced["api_url"], 429, "Too Many Requests", {"Retry-After": "180"}, None)
        with patch.dict(ats._SHARD_LAST, {}, clear=True), patch.dict(ats._SHARD_COOLDOWN_UNTIL, {}, clear=True), \
                patch.object(ats.urllib.request, "urlopen", side_effect=error) as request:
            failed = self.collect("paced")
            self.assertEqual(failed["routes_failed"], 1)
            when = q.timestamp(failed["retry_routes"][0]["retry_at"]).timestamp()
            self.assertGreater(when, ats.time.time() + 170)
            ats._SHARD_COOLDOWN_UNTIL.clear()
            retry = self.collect("paced")
            self.assertEqual(request.call_count, 1)
            self.assertTrue(retry["retry_routes"][0]["deferred"])
            self.assertEqual(retry["retry_routes"][0]["consecutive_failures"], 1)
            self.assertEqual(q.read(self.snapshot)["boards"], {})
            self.assertEqual(q.read(self.folder.parent / "paced/progress.json")["status"], "partial")
            with patch.object(ats.time, "time", return_value=when + 1), patch.object(ats, "_http_json", return_value=self.wd):
                self.assertEqual(self.collect("paced")["new_jobs_detected"], 1)

    def test_unsafe_or_incompatible_progress_cannot_be_imported(self):
        self.assertRaises(q.ProtocolError, self.collect, "fast", "../bad")
        with patch.object(ats, "_http_json", return_value=self.payload) as fetch:
            self.collect()
            self.assertRaises(q.ProtocolError, self.collect, max_pages=5)
            path = self.folder / q.read(self.folder / "progress.json")["routes"]["fast"]["file"]
            data = q.read(path)
            data["result"]["new_jobs"][0]["title"] = "tampered"
            q.atomic(path, data)
            self.assertRaises(q.ProtocolError, self.collect)
            self.assertEqual(fetch.call_count, 1)

    def test_no_rollback_when_same_board_has_a_newer_writer(self):
        newer = {"boards": {"fast": {"job_ids": ["newer"]}}}

        def fake(url, **kwargs):
            q.atomic(self.snapshot, newer)
            return self.payload

        with patch.object(ats, "_http_json", side_effect=fake):
            self.assertRaises(q.ProtocolError, self.collect)
        self.assertEqual(q.read(self.snapshot), newer)

    def test_empty_parse_cannot_wipe_a_small_board_or_poison_recovery(self):
        with patch.object(ats, "_http_json", side_effect=[self.payload, {"jobs": []}, self.payload]) as fetch:
            self.collect()
            before = q.read(self.snapshot)["boards"]
            incomplete = self.collect(run_id="run-empty")
            self.assertEqual(incomplete["suspect_empty_routes_count"], 1)
            self.assertEqual(q.read(self.snapshot)["boards"], before)
            self.assertEqual(self.collect(run_id="run-empty")["new_jobs_detected"], 0)
            self.assertEqual(fetch.call_count, 3)

    def test_precommit_screen_failure_reuses_raw_jobs(self):
        with patch.object(ats, "_http_json", return_value=self.payload) as fetch, \
                patch.object(ats, "prefilter_candidates", side_effect=ValueError("bad policy")):
            with self.assertRaisesRegex(ValueError, "bad policy"):
                ats.run_ats_diff(self.cfg, self.src, lane="fast", run_id="run-1")
            self.assertFalse(self.snapshot.exists())
            self.assertEqual(self.collect()["routes_recovered"], 1)
            self.assertEqual(fetch.call_count, 1)

    def test_cached_payload_digest_rejects_corrupt_or_old_jobs(self):
        with patch.object(ats, "_http_json", return_value=self.payload) as fetch:
            self.collect(cache_minutes=30)
            path = next((self.root / "staging/board-cache").glob("*.json.gz"))
            with ats.gzip.open(path, "rt") as stream:
                data = ats.json.load(stream)
            data["jobs"][0]["source_job_id"] = "bogus"
            with ats.gzip.open(path, "wt") as stream:
                ats.json.dump(data, stream)
            self.assertEqual(self.collect(run_id="run-2", cache_minutes=30)["new_jobs_detected"], 0)
            self.assertEqual(fetch.call_count, 2)
