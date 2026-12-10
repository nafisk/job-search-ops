"""Data-directory scaffolding and portable root rebinding for job-search-ops.

Supports three storage layouts cleanly:
  1. New standalone private data Git repository (--dest ~/Developer/agent-data/job-search-data --git-init)
  2. Subdirectory inside an existing private data Git repository (--dest <existing-repo>/job-search-data)
  3. Local gitignored folder inside job-search-ops (--dest <job-search-ops>/private/job-search-data)

`rebind_root` updates all installation config/profile/binding paths and recomputes
installation.json SHA-256 digests so a private data repo can be moved or cloned onto
another machine cleanly in one command.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess

from . import queue as q
from .config import ConfigError, REPO_ROOT, load_config, public_settings


GITIGNORE_LINES = [
    ".DS_Store",
    "*.lock",
    "*.tmp",
    "*.backup.xlsx",
    "*.candidate.xlsx",
    "*.tracking.xlsx",
    "*.initial.xlsx",
    "*.inspect.ndjson",
    "~$*.xlsx",
    ".~lock.*",
    "**/staging/",
    "**/evidence/runs/",
    "**/state/writer/journals/",
]


def _ensure_gitignore(repo_root: Path, extra_ignores=()):
    gi = repo_root / ".gitignore"
    existing = gi.read_text(encoding="utf-8").splitlines() if gi.exists() else []
    seen = set(existing)
    added = []
    for line in (*GITIGNORE_LINES, *extra_ignores):
        if line and line not in seen:
            existing.append(line)
            seen.add(line)
            added.append(line)
    if added or not gi.exists():
        gi.write_text("\n".join(existing).rstrip() + "\n", encoding="utf-8")
    return added


def init_data_dir(dest, *, git_init=False, git_root=None, extra_ignores=()):
    """Scaffold inputs/, tracker/ (0700), instance/ (0700), applications/, outreach/."""
    dest_path = Path(dest).expanduser().resolve()
    dest_path.mkdir(parents=True, exist_ok=True)

    subdirs = {
        "inputs": 0o755,
        "tracker": 0o700,
        "instance": 0o700,
        "applications": 0o755,
        "outreach": 0o755,
    }
    created = {}
    for name, mode in subdirs.items():
        sub = dest_path / name
        sub.mkdir(parents=True, exist_ok=True)
        os.chmod(sub, mode)
        created[name] = str(sub)

    in_engine_repo = dest_path == REPO_ROOT or REPO_ROOT in dest_path.parents
    mode_label = "local_in_engine_repo" if in_engine_repo else "external_private_data"
    git_dir_root = None
    git_initialized = False
    gitignore_added = []

    if not in_engine_repo:
        target_git = Path(git_root).expanduser().resolve() if git_root else dest_path
        # Detect existing enclosing git repo if git_init not explicitly requested at a new root
        cur = target_git
        while cur != cur.parent:
            if (cur / ".git").exists():
                git_dir_root = cur
                break
            cur = cur.parent
        if git_init and git_dir_root is None:
            target_git.mkdir(parents=True, exist_ok=True)
            subprocess.run(["git", "init", str(target_git)], check=True, capture_output=True, text=True)
            git_dir_root = target_git
            git_initialized = True
        if git_dir_root is not None:
            mode_label = "private_git_repo"
            gitignore_added = _ensure_gitignore(git_dir_root, extra_ignores=extra_ignores)

    return {
        "schema_version": 1,
        "mode": mode_label,
        "data_root": str(dest_path),
        "git_root": str(git_dir_root) if git_dir_root else None,
        "git_initialized": git_initialized,
        "gitignore_added": gitignore_added,
        "directories": created,
    }


def _replace_in_obj(obj, replacements):
    if isinstance(obj, str):
        out = obj
        for old, new in replacements:
            if old and old in out:
                out = out.replace(old, new)
        return out
    if isinstance(obj, list):
        return [_replace_in_obj(v, replacements) for v in obj]
    if isinstance(obj, dict):
        return {k: _replace_in_obj(v, replacements) for k, v in obj.items()}
    return obj


def rebind_root(instance_dir, path_map):
    """Rewrite configured paths across an installation and recompute integrity digests.

    `path_map` is a sequence of `(old_prefix, new_prefix)` pairs applied longest-first.
    """
    inst = Path(instance_dir).expanduser().resolve()
    if not inst.is_dir():
        raise q.ProtocolError(f"Instance directory does not exist: {inst}")
    os.chmod(inst, 0o700)

    # Safety check: refuse to rebind while any workbook write is pending
    for folder in ("state/writer/journals", "state/writer/local-tracking"):
        d = inst / folder
        if d.is_dir():
            for jf in d.glob("*.json"):
                if q.read(jf).get("status") == "write_pending":
                    raise q.ProtocolError(f"Cannot rebind while write_pending journal exists: {jf}")

    # Longest-first so more specific prefixes win over parent prefixes
    replacements = sorted(
        [(str(o), str(n)) for o, n in path_map if o and n and str(o) != str(n)],
        key=lambda pair: -len(pair[0]),
    )
    if not replacements:
        raise q.ProtocolError("At least one distinct old->new path mapping is required")

    json_targets = [
        inst / "config.json",
        inst / "profile.json",
        inst / "runtime-profile.json",
        inst / "draft-config.json",
        inst / "draft-profile.json",
        inst / "execution-plan.json",
        inst / "installation.json",
        inst / "tracker-init-receipt.json",
        inst / "state/approved-policies.json",
        inst / "checkpoints/discovery.json",
        inst / "evidence/local-tracker.json",
    ]
    updated_files = []
    for path in json_targets:
        if not path.is_file():
            continue
        before = q.read(path)
        after = _replace_in_obj(before, replacements)
        if after != before:
            q.atomic(path, after)
            updated_files.append(str(path))

    # Update markdown runbooks / notes at the top level of instance_dir
    for md in sorted(inst.glob("*.md")):
        raw = md.read_text(encoding="utf-8")
        new_raw = raw
        for old, new in replacements:
            new_raw = new_raw.replace(old, new)
        if new_raw != raw:
            md.write_text(new_raw, encoding="utf-8")
            os.chmod(md, 0o600)
            updated_files.append(str(md))

    # Recompute authoritative config_digest, profile_digest, and tracker request_digest
    cfg_path = inst / "config.json"
    config = load_config(cfg_path)
    manifest_path = inst / "installation.json"
    manifest = q.read(manifest_path)
    manifest["config_digest"] = q.digest(public_settings(config))
    manifest["profile_digest"] = q.digest(config["_profile"])
    tracker_res = manifest.get("resources", {}).get("tracker:tracker")
    if isinstance(tracker_res, dict) and config.get("tracker", {}).get("provider") == "local_xlsx":
        req = {"provider": "local_xlsx", "path": config["tracker"]["path"]}
        tracker_res["request"] = req
        tracker_res["path"] = config["tracker"]["path"]
        tracker_res["request_digest"] = q.digest(req)
        # Keep local-tracker.json aligned with request_digest & current workbook hash
        lt_path = inst / "evidence/local-tracker.json"
        if lt_path.is_file():
            from . import local_excel
            lt = q.read(lt_path)
            lt["path"] = config["tracker"]["path"]
            lt["request_digest"] = tracker_res["request_digest"]
            if Path(config["tracker"]["path"]).is_file():
                sha = local_excel.file_hash(config["tracker"]["path"])
                lt["file_sha256"] = sha
                tracker_res["file_sha256"] = sha
            q.atomic(lt_path, lt)
            if str(lt_path) not in updated_files:
                updated_files.append(str(lt_path))
    q.atomic(manifest_path, manifest)
    if str(manifest_path) not in updated_files:
        updated_files.append(str(manifest_path))

    # Also update tracker.path inside preferences-update.json if present so history stays consistent
    pu_path = inst / "state/preferences-update.json"
    if pu_path.is_file():
        before_pu = q.read(pu_path)
        after_pu = _replace_in_obj(before_pu, replacements)
        if after_pu != before_pu:
            q.atomic(pu_path, after_pu)
            updated_files.append(str(pu_path))

    return {
        "schema_version": 1,
        "instance_root": str(inst),
        "tracker_path": config.get("tracker", {}).get("path"),
        "config_digest": manifest["config_digest"],
        "profile_digest": manifest["profile_digest"],
        "updated_files_count": len(updated_files),
        "updated_files": updated_files,
    }
