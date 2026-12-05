"""Backfill month qualification onto existing albums (B52).

For each distinct event-album folder in 4_Sorted, compute the
month qualifier from its placed items' reliable (filename /
EXIF) times and rename the folder (and the manifest) to the
month-qualified name, e.g. '2026 School Milestone' ->
'2026 June School Milestone'. B55 ambiguity gate (user
correction 2026-12-04: "we're over-qualifying"): the
qualifier applies ONLY to ambiguous names - a specific
name ('2026 Las Vegas', '2026 First Day of Preschool',
"2026 Henry's Birthday") is skipped with reason
"specific name, no month qualifier needed".

Rename-only mechanics, same as rename_album.py: the folder
is renamed (never copied), every placed item's final_path
under the folder is prefix-swapped, and every episode row
carrying that album_name follows (the 15 '2026 Los Cabos'
rows rename together; the 639 episode-less fused items in
Los Cabos / Las Vegas move by final_path prefix, since
they belong to no episode). One manifest backup for the
whole batch, lock-held. Idempotent: an already-qualified
folder is skipped.

Skips, with reasons recorded: buckets (month folders,
Snaps, Medical, __Misc), folders with no reliable month
(Park Outing - all 23 items mtime/low), a qualified name
over the 70-char cap (the qualifier must not demote an
album), and target collisions (a folder already carrying
the target name refuses the rename - that is a fuse
candidate, not a rename).

Dry-run by default (prints the plan as JSON, writes
nothing); --yes applies. The live backfill needs the
user's go-ahead after the scratch verification.

Usage (container):
  ALBUM_PROD_ROOT=/mnt/pixel python3 backfill_month_names.py [--yes]
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from album_sorter.audit import audit_manifest
from album_sorter.config import Config
from album_sorter import locking
from album_sorter.manifest import Manifest
from album_sorter.naming import (is_ambiguous_name,
                                 month_qualifier_for_items, qualify_name)
from album_sorter.sync import is_event_album_folder

CAP = 70


def plan_renames(cfg: Config, man: Manifest) -> list[dict]:
    """The rename plan, read-only: one entry per event-album
    folder on disk, with the month-qualified target name or
    the skip reason."""
    plan = []
    placed = man.query(
        "SELECT * FROM items WHERE status = 'placed' "
        "AND final_path IS NOT NULL")
    by_folder: dict[str, list] = {}
    for row in placed:
        try:
            rel = Path(row["final_path"]).relative_to(cfg.sorted_dir)
        except ValueError:
            continue
        if len(rel.parts) < 2:
            continue
        by_folder.setdefault(rel.parts[0], []).append(row)
    for folder in sorted(by_folder):
        entry: dict = {"folder": folder,
                       "items": len(by_folder[folder]),
                       "episode_ids": [r["episode_id"] for r in man.query(
                           "SELECT episode_id FROM episodes "
                           "WHERE album_name = ?", (folder,))]}
        if not is_event_album_folder(folder):
            entry.update(action="skip", reason="bucket, not an event album")
            plan.append(entry)
            continue
        month = month_qualifier_for_items(by_folder[folder])
        if month is None:
            entry.update(action="skip",
                         reason="no reliable month (all member times "
                                "mtime/low or missing)")
            plan.append(entry)
            continue
        new_name = qualify_name(folder, month)
        if new_name == folder:
            # B55: distinguish "already qualified" (ambiguous
            # stem carrying a month token) from "specific" (the
            # ambiguity gate refused the qualifier) - the
            # driver never removes a qualifier, it just skips
            if not is_ambiguous_name(folder):
                entry.update(action="skip",
                             reason="specific name, no month qualifier "
                                    "needed",
                             month=month)
            else:
                entry.update(action="skip",
                             reason="already month-qualified",
                             month=month)
            plan.append(entry)
            continue
        if len(new_name) > CAP:
            entry.update(action="skip",
                         reason=f"qualified name {len(new_name)} chars "
                                f"over the {CAP}-char cap",
                         month=month, new_name=new_name)
            plan.append(entry)
            continue
        if (cfg.sorted_dir / new_name).exists():
            entry.update(action="skip",
                         reason="target folder already exists (fuse "
                                "candidate, not a rename)",
                         month=month, new_name=new_name)
            plan.append(entry)
            continue
        entry.update(action="rename", month=month, new_name=new_name)
        plan.append(entry)
    return plan


def apply_renames(cfg: Config, man: Manifest, plan: list[dict]) -> dict:
    """Apply the rename entries (action == 'rename'). One
    backup for the batch, lock-held by the caller. Returns
    stats + per-rename verification."""
    renames = [e for e in plan if e["action"] == "rename"]
    stats = {"renamed": 0, "items_moved": 0, "episodes_updated": 0,
             "details": []}
    if not renames:
        return stats
    man.backup("pre-backfill-month-names", cfg.backup_dir)
    for entry in renames:
        old_dir = cfg.sorted_dir / entry["folder"]
        new_dir = cfg.sorted_dir / entry["new_name"]
        if not old_dir.is_dir():
            stats["details"].append({**entry, "applied": False,
                                     "reason": "source folder missing"})
            continue
        if new_dir.exists():
            stats["details"].append({**entry, "applied": False,
                                     "reason": "target appeared mid-batch"})
            continue
        old_dir.rename(new_dir)
        moved = 0
        for row in man.query(
                "SELECT * FROM items WHERE status = 'placed' "
                "AND final_path IS NOT NULL"):
            fp = Path(row["final_path"])
            try:
                rel = fp.relative_to(old_dir)
            except ValueError:
                continue
            man.update_item(row["md5"], final_path=str(new_dir / rel))
            moved += 1
        eps = man.query("SELECT episode_id FROM episodes "
                        "WHERE album_name = ?", (entry["folder"],))
        for ep in eps:
            man.update_episode(ep["episode_id"],
                               album_name=entry["new_name"])
        stats["renamed"] += 1
        stats["items_moved"] += moved
        stats["episodes_updated"] += len(eps)
        stats["details"].append({**entry, "applied": True,
                                 "items_moved": moved,
                                 "episodes_updated": len(eps)})
    return stats


def main() -> int:
    yes = "--yes" in sys.argv
    root = Path(os.environ.get("ALBUM_PROD_ROOT", "/mnt/pixel"))
    cfg = Config(done_dir=root / "3_Done", sorted_dir=root / "4_Sorted",
                 work_dir=root / ".sorter-work")
    if os.environ.get("ALBUM_BACKUP_DIR"):
        cfg.backup_dir = Path(os.environ["ALBUM_BACKUP_DIR"])
    man = Manifest(cfg.manifest_path)
    plan = plan_renames(cfg, man)
    if not yes:
        print(json.dumps(plan, indent=2))
        return 0
    before = audit_manifest(cfg, man)
    before_files = sum(1 for _ in cfg.sorted_dir.rglob("*")
                       if _.is_file())
    with locking.run_lock(cfg.work_dir):
        stats = apply_renames(cfg, man, plan)
    after = audit_manifest(cfg, man)
    after_files = sum(1 for _ in cfg.sorted_dir.rglob("*")
                      if _.is_file())
    non_thumbs = [v for v in after["violations"]
                  if "Thumbs.db" not in v]
    print(json.dumps({
        "stats": stats,
        "file_conservation": {"before": before_files, "after": after_files},
        "audit_violations_before": len(before["violations"]),
        "audit_violations_after": len(after["violations"]),
        "non_thumbs_violations_after": non_thumbs}, indent=2))
    return 1 if (before_files != after_files or non_thumbs) else 0


if __name__ == "__main__":
    sys.exit(main())
