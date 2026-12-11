"""Read-only daily inventory. Reading a collector receipt never claims or consumes it."""
import datetime as dt
import hashlib
import re
from pathlib import Path

from . import queue as q, report_helpers, setup


def verified(path, ref):
    path = path.resolve()
    if (path != Path(ref["path"]).resolve() or not path.is_file()
            or hashlib.sha256(path.read_bytes()).hexdigest() != ref["sha256"]):
        raise q.ProtocolError("Artifact path or digest mismatch")
    return q.read(path)


def feed_counts(data, name):
    """Require page and ID evidence. A Viewed badge cannot identify a posting."""
    if data["feed"] != name:
        raise q.ProtocolError("Wrong feed")
    pages = data["pages"]
    if not 1 <= len(pages) <= 10 or (len(pages) < 10 and not data.get("end_evidence")):
        raise q.ProtocolError("Missing pages or end evidence")
    seen, fingerprints, total = set(), set(), 0
    for n, page in enumerate(pages, 1):
        if page["page"] != n or page.get("active_page", n) != n:
            raise q.ProtocolError("Unexpected page number")
        cards = page["cards"]
        ids = [str(card.get("source_job_id") or card.get("id") or "") for card in cards]
        if (not all(re.fullmatch(r"[0-9]+", key) for key in ids)
                or len(ids) != page.get("count", len(ids))
                or (not ids and not (n == len(pages) and data.get("end_evidence")))):
            raise q.ProtocolError(f"Missing posting IDs on page {n}")
        key = tuple(sorted(ids))
        if key in fingerprints:
            raise q.ProtocolError(f"Repeated job page {n}")
        fingerprints.add(key)
        total += len(ids)
        seen.update(ids)
    if total != data.get("total_card_sightings", data.get("total_cards")):
        raise q.ProtocolError("Unaccounted job cards")
    return total, seen


def slot_input(root, workbook_id, source, slot, consumed, superseded=()):
    scope = root / "staging" / source
    marker = q.read(scope / "slots" / (slot + ".json"))
    rid = marker["run_id"]
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,159}", rid) or marker.get("terminal") is not True:
        raise q.ProtocolError("Collector still running or unidentified")
    run = scope / "runs" / rid
    path = run / "source-packet.json"
    if not run.resolve().is_relative_to(root) or any(x.is_symlink() for x in (run, path, run / "ready.json")):
        raise q.ProtocolError("Unexpected collector path")
    ready = verified(run / "ready.json", dict(path=marker["manifest_path"], sha256=marker["manifest_sha256"]))
    for entry in (marker, ready):
        if (entry["slot_key"], entry["run_id"], entry["source"]) != (slot, rid, source):
            raise q.ProtocolError("Wrong collector slot")
    evidence = ready.get("applied_check_evidence")
    if ready.get("research_only") is not False or ready.get("writer_policy_status") != "active":
        raise q.ProtocolError("Collector requires active writer policy and research_only=false")
    if not isinstance(evidence, (str, list, dict)) or not evidence or (isinstance(evidence, str) and not evidence.strip()):
        raise q.ProtocolError("Missing applied check evidence")
    packet = verified(path, dict(path=ready["packet_path"], sha256=ready["packet_sha256"]))
    if (packet["source"] != source or packet["workbook_id"] != workbook_id
            or ready["workbook_id"] != workbook_id or packet["policy"]["version"] != ready["policy_version"]):
        raise q.ProtocolError("Collector binding changed")
    for excluded in (superseded, marker.get("superseded_run_ids", []), ready.get("superseded_run_ids", []),
                     packet.get("superseded_run_ids", [])):
        if not isinstance(excluded, (tuple, list)) or not all(isinstance(i, str) for i in excluded):
            raise q.ProtocolError("Invalid superseded run list")
        if any(i in excluded for i in (rid, packet.get("packet_id"), packet.get("run_id"), packet.get("source_run_id"))):
            raise q.ProtocolError("Superseded collector packet")
    report_helpers.packet_precheck(root, path)
    info = {"slot": slot, "source": source, "run_id": rid, "status": ready["status"],
            "packet": str(path), "sha256": ready["packet_sha256"], "consumed": rid in consumed,
            "staged": len(packet["jobs"])}
    unique = set()
    if source == "linkedin":
        info["sightings"] = 0
        for feed in ("regular", "premium"):
            feed_path = root / "evidence" / "runs" / rid / "linkedin" / (feed + ".json")
            if not feed_path.resolve().is_relative_to(root):
                raise q.ProtocolError("Unexpected feed path")
            data = verified(feed_path, ready["feed_evidence"][feed])
            count, ids = feed_counts(data, feed)
            info["sightings"] += count
            unique.update(ids)
        if (len(unique) != ready["unique_cards_observed"]
                or any(str(j["source_job_id"]) not in unique for j in packet["jobs"])):
            raise q.ProtocolError("Posting identity mismatch")
        info["unique"] = len(unique)
        if ready.get("unresolved_cursors") or ready.get("detail_gap_count"):
            info["status"] = "partial"
    return info, unique


def inputs(config, day):
    root = Path(config["instance_root"]).resolve()
    date = dt.date.fromisoformat(day)
    slots = (("linkedin", f"{date - dt.timedelta(days=1)}-1700"),
             ("careers_dataset", f"{date}-0400"), ("linkedin", f"{date}-0500"))
    wb = setup.runtime_profile(config)["trackers"]["jobs"]["workbook_id"]
    checkpoint = root / "checkpoints" / "discovery.json"
    sources = q.read(checkpoint).get("sources", {}) if checkpoint.exists() else {}
    results, unique = [], set()
    for source, slot in slots:
        try:
            history = sources.get(source, {})
            info, ids = slot_input(root, wb, source, slot, history.get("consumed_run_ids", []),
                                   history.get("superseded_run_ids", []))
            unique.update(ids)
        except (KeyError, OSError, TypeError, ValueError, AttributeError) as error:
            info = {"source": source, "slot": slot, "status": "unverified",
                    "reason": str(error) if isinstance(error, q.ProtocolError) else type(error).__name__}
        results.append(info)
    linked = [x for x in results if x["source"] == "linkedin"]
    return {"schema_version": 1, "day": day, "collector_slots": results,
            "coverage": "complete" if all(x["status"] == "complete" for x in results) else "partial",
            "linkedin_unique_verified": len(unique) if all("unique" in x for x in linked) else None,
            "staged_verified": sum(x["staged"] for x in results if "staged" in x),
            "unconsumed_verified": sum(x["staged"] for x in results if x.get("consumed") is False)}


def saved_runs(root, workbook_id, day, runs):
    """Keep the morning baseline and each subsequent write distinct, even after a retry."""
    from collections import Counter
    seen = set()
    for run in sorted(runs, key=lambda r: r["started"]):
        if run["source"] != "coordinator" or run["slot"] != day + "-0600":
            continue
        rid = run.get("run_id", "")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,159}", rid):
            continue
        folder = root / "evidence" / "runs" / rid / "coordinator"
        path = folder / "local-sync-receipt.json"
        if not path.is_file() or not path.resolve().is_relative_to(root.resolve()):
            continue
        try:
            receipt = q.read(path)
            if (receipt["workbook_id"] != workbook_id or receipt["status"] != "saved"
                    or not receipt["verified_at"] or not receipt["receipt_id"]):
                continue
            jobs = receipt["new_jobs"]
            keys = {j["job_key"] for j in jobs}
            if len(keys) != len(jobs) or keys & seen:
                continue
            counts = Counter(j["source"] for j in jobs)
            if not all(isinstance(key, str) for key in counts):
                continue
        except (KeyError, OSError, TypeError, ValueError):
            continue
        seen.update(keys)
        yield {"run_id": rid, "saved": len(keys), "sources": dict(counts)}
