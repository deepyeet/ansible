"""Manifest<->disk sync stage (B48).

The pipeline never reads its own output: every stage is a
function of manifest state, and only the final audit walks
4_Sorted - reporting violations to nowhere. When a run's
manifest rows are lost (the Oct 23 recat batch placed 1,657
files without writing any rows, and the Nov 29 reconcile
restored the ITEM rows but no EPISODE rows), later runs are
blind to the albums already on disk: grouping's ledger is
built from the episodes table, merge only pairs episodes in
the table, and the gates registry is a harvested CSV. The
Nov 29 run therefore created parallel '2026 Los Cabos' /
'2026 Las Vegas' albums next to the existing '2026 Family
Vacation' album for the same Jul 2026 trip - same days,
different photos, no duplicates.

Sync runs FIRST in run_pipeline (before ingest) and repairs
the manifest to match disk. It never moves or deletes files:
  (a) insert a minimal row for each on-disk file with no
      manifest row (md5, done_name, final_path, file_size,
      mtime, category from folder name, status placed) - the
      Nov 29 reconcile logic, now a stage;
  (b) backfill NULL capture_time from the PXL filename, else
      EXIF DateTimeOriginal (images) / video creation_time,
      else mtime;
  (c) reconstruct a missing episode row for each on-disk
      album folder with no episode carrying that album_name,
      and link its episode-less items to it.
It also recounts episode item_count/span where the stored
values drift from actual membership, so the audit stops
flagging it.

With the episode restored, grouping's "prefer extending a
ledger episode" rule extends the existing album instead of
silently creating a parallel one: ledger_slice takes every
episode with a span, whatever its outcome, so a restored
album_new episode is visible to grouping exactly like a
grouping-created one.

Idempotent: a second run finds nothing to repair and takes
no backup. The expensive path (content hashing) only runs
for files no manifest row claims by final_path - on a
healthy manifest that is ~0 files, so the stage is a
directory walk plus a few queries. A manifest row whose
file is MISSING from disk is left alone (nothing can
restore it; the audit reports it) - sync never deletes
manifest history.
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from .config import Config
from .ingest import md5_of, split_suffix
from .manifest import Manifest
from .metadata import (IMAGE_EXTS, VIDEO_EXTS, extract_image_meta,
                       extract_video_meta, filename_time, resolve_time)
from .naming import is_bucket_name

SKIP_FILENAMES = {"Thumbs.db"}
REPORT_PREFIX = "_report"


def category_for_folder(folder: str) -> str:
    """Folder -> category, mirroring the Nov 29 reconcile's
    verified mapping (Medical -> MEDICAL, __Misc -> MISC,
    every other folder -> PHOTO)."""
    if folder == "Medical":
        return "MEDICAL"
    if folder == "__Misc":
        return "MISC"
    return "PHOTO"


def is_event_album_folder(folder: str) -> bool:
    """True for a folder that is an event album, not a bucket:
    month folders and the yearly Snaps line are buckets, and
    Medical / __Misc are category buckets, not albums."""
    return folder not in ("Medical", "__Misc") and not is_bucket_name(folder)


def top_folder(cfg: Config, path: Path) -> str | None:
    """The top-level folder of a path under the sorted root, or
    None for a file sitting at the root (unclassifiable) or
    outside the root."""
    try:
        rel = path.relative_to(cfg.sorted_dir)
    except ValueError:
        return None
    if len(rel.parts) < 2:
        return None
    return rel.parts[0]


def album_inventory(cfg: Config, man: Manifest) -> dict:
    """On-disk album inventory, derived from manifest placed
    rows (the derivation sync repairs to): {folder: {"span_start",
    "span_end", "item_count"}} for event-album folders only.
    Manifest-derived, not a disk walk: sync runs first and makes
    manifest == disk, so at gate time this IS the disk inventory,
    and a walk per gate call would be prohibitively slow. A
    folder whose items all lack capture_time has a None span
    and can never contain another span."""
    inv: dict[str, dict] = {}
    for row in man.query(
            "SELECT final_path, capture_time FROM items "
            "WHERE status = 'placed' AND final_path IS NOT NULL"):
        folder = top_folder(cfg, Path(row["final_path"]))
        if folder is None or not is_event_album_folder(folder):
            continue
        slot = inv.setdefault(folder, {"span_start": None, "span_end": None,
                                       "item_count": 0, "source": "4_Sorted"})
        slot["item_count"] += 1
        ct = row["capture_time"]
        if ct:
            if slot["span_start"] is None or ct < slot["span_start"]:
                slot["span_start"] = ct
            if slot["span_end"] is None or ct > slot["span_end"]:
                slot["span_end"] = ct
    return inv


def resolve_capture_time(path: Path) -> tuple[str, str, str]:
    """(capture_time iso, time_source, time_confidence) for a
    file, filename first (the reconcile rows' reliable clock),
    then the embedded stamp (EXIF DateTimeOriginal for images,
    container creation_time for videos - metadata.resolve_time's
    order once the filename branch is exhausted), then mtime.
    Never raises: unreadable metadata degrades to mtime."""
    ft = filename_time(path.name)
    if ft is not None:
        return ft.isoformat(), "filename", "medium"
    try:
        if path.suffix.lower() in VIDEO_EXTS:
            meta = extract_video_meta(path)
        elif path.suffix.lower() in IMAGE_EXTS:
            meta = extract_image_meta(path)
        else:
            meta = None
    except Exception:
        meta = None
    if meta is not None:
        rt = resolve_time(path, meta)
        if rt.raw is not None:
            return rt.raw.isoformat(), rt.source, rt.confidence
    mtime = datetime.fromtimestamp(path.stat().st_mtime,
                                   tz=timezone.utc).replace(tzinfo=None)
    return mtime.isoformat(), "mtime", "low"


def _walk_sorted(cfg: Config) -> list[tuple[Path, str]]:
    """(path, folder) for every classifiable file under the
    sorted root, skipping Synology/Windows/report junk."""
    out = []
    for p in sorted(cfg.sorted_dir.rglob("*")):
        if p.is_dir():
            continue
        if "@eaDir" in p.parts:
            continue
        if p.name in SKIP_FILENAMES or p.name.startswith(REPORT_PREFIX):
            continue
        folder = top_folder(cfg, p)
        if folder is None:
            continue
        out.append((p, folder))
    return out


def _plan(cfg: Config, man: Manifest) -> dict:
    """Read-only repair plan: what sync would change, without
    changing anything. Hashing runs only for files no manifest
    row claims by final_path."""
    claimed = {r["final_path"] for r in man.query(
        "SELECT final_path FROM items WHERE final_path IS NOT NULL")}
    known_md5s = {r["md5"] for r in man.query("SELECT md5 FROM items")}
    plan: dict = {"inserts": [], "dupes_skipped": 0, "backfills": [],
                  "episodes": [], "recounts": []}
    for path, folder in _walk_sorted(cfg):
        if str(path) in claimed:
            continue
        digest = md5_of(path)
        if digest in known_md5s:
            # same content already placed under another path: a
            # genuine duplicate, not a second photo - no row can
            # be created (md5 is the primary key), so the audit
            # keeps flagging it for the human to delete
            plan["dupes_skipped"] += 1
            continue
        st = path.stat()
        stem, suffix = split_suffix(path.name)
        verified = suffix is not None and digest[:8] == suffix
        plan["inserts"].append({
            "md5": digest, "done_name": path.name,
            "clean_name": (stem + path.suffix.lower()) if verified else path.name,
            "suffix_verified": int(verified),
            "file_size": st.st_size, "file_mtime": st.st_mtime,
            "category": category_for_folder(folder),
            "final_path": str(path), "status": "placed"})
        known_md5s.add(digest)
        # (b) covers the inserted rows too: they go in without a
        # capture time (minimal row, per spec), and the backfill
        # resolves it now, at plan time, so the episode spans
        # in (c) - computed from the same plan - see the same
        # time the backfill will write. Resolve here, not at
        # apply time: the plan must be complete before the
        # backup decision.
        iso, source, conf = resolve_capture_time(path)
        plan["backfills"].append(
            {"md5": digest, "capture_time": iso,
             "time_source": source, "time_confidence": conf})
    for row in man.query(
            "SELECT * FROM items WHERE status = 'placed' "
            "AND capture_time IS NULL"):
        fp = row["final_path"]
        if not fp or not Path(fp).exists():
            continue
        iso, source, conf = resolve_capture_time(Path(fp))
        plan["backfills"].append(
            {"md5": row["md5"], "capture_time": iso,
             "time_source": source, "time_confidence": conf})
    # episode reconstruction reads the post-backfill state:
    # backfilled times count for spans, so build the view here
    placed = man.query(
        "SELECT * FROM items WHERE status = 'placed' "
        "AND final_path IS NOT NULL")
    by_time = {b["md5"]: b["capture_time"] for b in plan["backfills"]}
    by_folder: dict[str, list] = {}
    for row in placed:
        folder = top_folder(cfg, Path(row["final_path"]))
        if folder is None:
            continue
        by_folder.setdefault(folder, []).append(row)
    # planned inserts are not in the manifest yet: include them
    # as pseudo-rows (episode-less, time from the backfill plan)
    # so (c) sees the same population the apply will create
    for ins in plan["inserts"]:
        folder = top_folder(cfg, Path(ins["final_path"]))
        if folder is None:
            continue
        by_folder.setdefault(folder, []).append(
            {"md5": ins["md5"], "capture_time": None, "episode_id": None,
             "final_path": ins["final_path"]})
    claimed_names = {r["album_name"] for r in man.query(
        "SELECT album_name FROM episodes WHERE album_name IS NOT NULL")}
    for folder in sorted(by_folder):
        if not is_event_album_folder(folder) or folder in claimed_names:
            continue
        rows = by_folder[folder]
        times = sorted((by_time.get(r["md5"]) or r["capture_time"])
                       for r in rows)
        times = [t for t in times if t]
        span = (times[0], times[-1]) if times else (None, None)
        unlinked = [r for r in rows if r["episode_id"] is None]
        plan["episodes"].append({
            "folder": folder, "span_start": span[0], "span_end": span[1],
            "item_count": len(rows),
            "exemplars": [r["md5"] for r in sorted(
                rows, key=lambda r: (by_time.get(r["md5"]) or r["capture_time"] or "", r["md5"]))[:3]],
            "link_md5s": [r["md5"] for r in unlinked]})
    for ep in man.all_episodes():
        actual = man.query_one(
            "SELECT COUNT(*) AS n, MIN(capture_time) AS s, "
            "MAX(capture_time) AS e FROM items WHERE episode_id = ?",
            (ep["episode_id"],))
        if (actual["n"] != (ep["item_count"] or 0)
                or actual["s"] != ep["span_start"]
                or actual["e"] != ep["span_end"]):
            plan["recounts"].append(ep["episode_id"])
    return plan


def run_sync(cfg: Config, man: Manifest) -> dict:
    """Repair the manifest to match disk (see module docstring).
    Returns stats. Takes a pre-sync manifest backup only when
    the plan is non-empty; applies the whole plan in one
    transaction."""
    run_id = man.start_run("sync", {"sorted_dir": str(cfg.sorted_dir)})
    plan = _plan(cfg, man)
    stats = {"inserted": len(plan["inserts"]),
             "dupes_skipped": plan["dupes_skipped"],
             "backfilled": len(plan["backfills"]),
             "episodes_restored": len(plan["episodes"]),
             "items_linked": sum(len(e["link_md5s"]) for e in plan["episodes"]),
             "episodes_recounted": len(plan["recounts"])}
    if not any((plan["inserts"], plan["backfills"], plan["episodes"],
                plan["recounts"])):
        man.finish_run(run_id, str(stats))
        return stats
    man.backup("pre-sync", cfg.backup_dir)
    with man.transaction():
        for ins in plan["inserts"]:
            man.execute(
                "INSERT INTO items (md5, done_name, clean_name, "
                "suffix_verified, file_size, file_mtime, category, "
                "final_path, status) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (ins["md5"], ins["done_name"], ins["clean_name"],
                 ins["suffix_verified"], ins["file_size"], ins["file_mtime"],
                 ins["category"], ins["final_path"], ins["status"]))
        for b in plan["backfills"]:
            man.update_item(b["md5"], capture_time=b["capture_time"],
                            time_source=b["time_source"],
                            time_confidence=b["time_confidence"])
        for ep in plan["episodes"]:
            span = (f"{ep['span_start']} .. {ep['span_end']}"
                    if ep["span_start"] else "span unknown")
            eid = man.create_episode(
                f"Restored album {ep['folder']} (reconstructed from disk; "
                f"{ep['item_count']} items, {span})", ep["exemplars"])
            man.update_episode(eid, album_name=ep["folder"],
                               span_start=ep["span_start"],
                               span_end=ep["span_end"],
                               item_count=ep["item_count"],
                               outcome="album_new")
            for md5 in ep["link_md5s"]:
                man.update_item(md5, episode_id=eid)
        for eid in plan["recounts"]:
            man.recompute_episode_span(eid)
    man.finish_run(run_id, str(stats))
    return stats
