"""External album inventory (/mnt/photos) - B51, plan §2.

A read-only inventory of the main family library, stored in
the manifest (external_albums / external_files). Flag-only:
gates consult it to PREVENT a parallel album (via an
extended find_overlap), never to match into it - an
album_registry outcome would place items into a same-named
folder under 4_Sorted, minting the exact parallel album
B48/B49 were built to prevent, and the sorter cannot write
to /mnt/photos anyway. There is no placement disposition
for external matches yet (plan §6, gap 1); until one
exists the inventory is a warning system, and this module
presents it as one.

Container-only: /mnt/photos is reachable ONLY from the
ds223j-muse container. The VM cannot see it at all, so no
VM-side code path may depend on it: dev tests run with an
empty inventory, and a run must never block when the root
is missing - refresh_inventory returns a 'skipped' result
and gates fall back to the CSV + manifest registry.

Identity is (album_name, capture_span, content fingerprint);
the path is a last-seen location reference only, so a move
is detectable and harmless. Rows are NEVER deleted - a
folder that disappears from the walk is marked 'gone' with
its last_seen kept (Google Photos constraint: the manifest
is the record of what was sorted/moved; deleting the row
would lose the album's metadata the moment the user moves
it).

Tiering (cost control - never hash 159,734 files):
- Tier 1, folder level: os.walk listing filenames + sizes +
  mtimes only. No file reads, no hashing. Filename times
  give spans for the PXL majority; DSCF/MEITU-heavy folders
  get span 'unknown' at this tier.
- Tier 2, per-file, scoped: filename + size + mtime rows
  only for in-scope folders (2026 first - pre-2026 spans
  are mostly unknowable, so most of the 400 folders would
  inventory as span 'unknown').
- Tier 3, content, on demand only: md5 a file only when it
  is a match candidate. sample_md5s is Tier 3 data in a
  Tier 1 row (plan §6, gap 3): the initial build leaves it
  NULL, and nothing matches on content until Tier 3 runs
  (sample_album_md5s, via `cli inventory --sample`).

Refresh: fingerprint-gated ((file_count, max mtime, total
size) per folder); only changed folders get a Tier 2
refresh. The refresh builds the new state in memory, takes
a manifest backup only when something changed, and applies
in one transaction via a staging table - a half-finished
walk (container killed mid-walk) never commits a partial
inventory, because the walk happens before any write.
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path

from .config import Config
from .manifest import Manifest
from .metadata import IMAGE_EXTS, extract_image_meta, filename_time

# Scope (plan §2.1, reviewer-adopted): 2026 folders first.
# The inventory's only matching signal is the filename-
# derived span, and DSCF/IMG-heavy folders (the bulk of the
# pre-2026 corpus) have no usable filename time.
DEFAULT_SCOPE_YEARS = frozenset({2026})

EXIF_SAMPLE_COUNT = 3
SAMPLE_MD5_COUNT = 5

ALBUM_COLUMNS = (
    "source_root", "album_name", "file_count", "span_start", "span_end",
    "time_source", "time_confidence", "sample_md5s", "first_seen",
    "last_seen", "status", "fingerprint")


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(tzinfo=None).isoformat()


def in_scope_folder(name: str, scope_years=DEFAULT_SCOPE_YEARS) -> bool:
    """In-scope for Tier 2 rows and EXIF sampling: the folder
    name starts with an in-scope year ('2026 ...')."""
    return (len(name) >= 5 and name[:4].isdigit()
            and int(name[:4]) in scope_years and name[4] == " ")


def _folder_span(filename_times, exif_times):
    """(span_start, span_end, time_source, time_confidence)
    from filename-derived times first, EXIF samples second.
    mtime is NEVER a span source (plan §0.2: mtime spans are
    misleading and must never be used as album spans)."""
    times = sorted(t for t in filename_times if t is not None)
    if times:
        return (times[0].isoformat(), times[-1].isoformat(),
                "filename", "medium")
    times = sorted(t for t in exif_times if t is not None)
    if times:
        return (times[0].isoformat(), times[-1].isoformat(),
                "exif_sample", "medium")
    return (None, None, None, None)


def _walk(root: Path, scope_years=DEFAULT_SCOPE_YEARS) -> dict:
    """Tier 1 walk (read-only): per top-level folder,
    {file_count, total_size, max_mtime, filename_times,
    exif_times, files}. `files` (name, size, mtime,
    filename_time) is retained only for in-scope folders
    (Tier 2 rows); out-of-scope folders keep counts only.
    EXIF sampling runs only for in-scope folders with no
    usable filename times, up to EXIF_SAMPLE_COUNT files
    (first/median/last by filename). Unreadable directories
    are skipped, never fatal - a permission error on one
    folder must not lose the other 399."""
    out: dict[str, dict] = {}
    try:
        top = [e for e in os.scandir(root) if e.is_dir(follow_symlinks=False)]
    except OSError:
        return out
    for entry in sorted(top, key=lambda e: e.name):
        folder = entry.name
        if folder == "@eaDir":
            continue
        slot: dict = {"file_count": 0, "total_size": 0, "max_mtime": 0.0,
                      "filename_times": [], "exif_times": [], "files": []}
        paths: list[Path] = []
        for dirpath, dirnames, filenames in os.walk(entry.path):
            dirnames[:] = [d for d in dirnames if d != "@eaDir"]
            for fn in sorted(filenames):
                if fn == "Thumbs.db":
                    continue
                p = Path(dirpath) / fn
                try:
                    st = p.stat()
                except OSError:
                    continue
                slot["file_count"] += 1
                slot["total_size"] += st.st_size
                slot["max_mtime"] = max(slot["max_mtime"], st.st_mtime)
                ft = filename_time(fn)
                if ft is not None:
                    slot["filename_times"].append(ft)
                if in_scope_folder(folder, scope_years):
                    # file_name is the path RELATIVE to the
                    # album folder (albums may nest files in
                    # subfolders); sample_album_md5s rebuilds
                    # the full path from it
                    slot["files"].append(
                        {"file_name": str(p.relative_to(entry.path)),
                         "file_size": st.st_size,
                         "file_mtime": st.st_mtime,
                         "filename_time": ft.isoformat() if ft else None})
                    if p.suffix.lower() in IMAGE_EXTS:
                        paths.append(p)
        # EXIF sampling: only in-scope, only when filename
        # times gave nothing - tens of files per folder at
        # most, never a full extraction.
        if (in_scope_folder(folder, scope_years)
                and not slot["filename_times"] and paths):
            paths.sort(key=lambda p: p.name)
            picks = [paths[0]]
            if len(paths) > 2:
                picks.append(paths[len(paths) // 2])
            if len(paths) > 1:
                picks.append(paths[-1])
            for p in picks[:EXIF_SAMPLE_COUNT]:
                try:
                    meta = extract_image_meta(p)
                except Exception:
                    continue
                if meta is not None and meta.dt_original is not None:
                    slot["exif_times"].append(meta.dt_original)
        slot["span_start"], slot["span_end"], slot["time_source"], \
            slot["time_confidence"] = _folder_span(
                slot["filename_times"], slot["exif_times"])
        slot["fingerprint"] = json.dumps(
            {"file_count": slot["file_count"],
             "max_mtime": slot["max_mtime"],
             "total_size": slot["total_size"]})
        out[folder] = slot
    return out


def _row_from_slot(source_root: str, folder: str, slot: dict,
                   now: str) -> dict:
    return {"source_root": source_root, "album_name": folder,
            "file_count": slot["file_count"],
            "span_start": slot["span_start"], "span_end": slot["span_end"],
            "time_source": slot["time_source"],
            "time_confidence": slot["time_confidence"],
            "sample_md5s": None, "first_seen": now, "last_seen": now,
            "status": "present", "fingerprint": slot["fingerprint"]}


def refresh_inventory(cfg: Config, man: Manifest,
                      scope_years=DEFAULT_SCOPE_YEARS) -> dict:
    """Build/refresh the external inventory. Returns stats.
    Never raises for a missing root - the run must never
    block on the inventory (gates fall back to the CSV +
    manifest registry). Backup only when something changed;
    the whole apply is one transaction via the staging
    table."""
    root = cfg.external_root
    if root is None:
        return {"status": "skipped",
                "reason": "no external root configured (ALBUM_EXTERNAL_ROOT)"}
    if not root.is_dir():
        return {"status": "skipped",
                "reason": f"external root not readable: {root}"}
    run_id = man.start_run("inventory", {"root": str(root)})
    t0 = datetime.now(timezone.utc)
    walked = _walk(root, scope_years)
    seconds = (datetime.now(timezone.utc) - t0).total_seconds()
    now = _now_iso()
    source_root = str(root)
    stored = {(r["source_root"], r["album_name"]): r for r in man.query(
        "SELECT * FROM external_albums WHERE source_root = ?",
        (source_root,))}
    stats = {"status": "ok", "walked": len(walked),
             "in_scope": sum(1 for f in walked
                             if in_scope_folder(f, scope_years)),
             "inserted": 0, "updated": 0, "gone": 0,
             "tier2_refreshed": 0, "walk_seconds": round(seconds, 1)}
    changed = False
    staged: list[dict] = []
    tier2: dict[str, list[dict]] = {}
    for folder, slot in walked.items():
        row = _row_from_slot(source_root, folder, slot, now)
        staged.append(row)
        old = stored.get((source_root, folder))
        if old is None:
            stats["inserted"] += 1
            changed = True
        elif (old["fingerprint"] != row["fingerprint"]
                or old["status"] == "gone"):
            stats["updated"] += 1
            changed = True
        if (in_scope_folder(folder, scope_years)
                and (old is None
                     or old["fingerprint"] != row["fingerprint"])):
            tier2[folder] = slot["files"]
            stats["tier2_refreshed"] += 1
    for key, old in stored.items():
        if old["status"] != "gone" and key[1] not in walked:
            stats["gone"] += 1
            changed = True
    if not changed:
        # still refresh last_seen on present rows (cheap,
        # one statement) so staleness is honest
        with man.transaction():
            man.execute(
                "UPDATE external_albums SET last_seen = ? "
                "WHERE source_root = ? AND status = 'present'",
                (now, source_root))
        man.finish_run(run_id, str(stats))
        return stats
    man.backup("pre-inventory", cfg.backup_dir)
    with man.transaction():
        man.execute("DELETE FROM external_albums_staging")
        for row in staged:
            man.execute(
                f"INSERT INTO external_albums_staging "
                f"({', '.join(ALBUM_COLUMNS)}) "
                f"VALUES ({', '.join('?' for _ in ALBUM_COLUMNS)})",
                tuple(row[c] for c in ALBUM_COLUMNS))
        for row in staged:
            old = stored.get((row["source_root"], row["album_name"]))
            if old is None:
                man.execute(
                    f"INSERT INTO external_albums "
                    f"({', '.join(ALBUM_COLUMNS)}) "
                    f"VALUES ({', '.join('?' for _ in ALBUM_COLUMNS)})",
                    tuple(row[c] for c in ALBUM_COLUMNS))
            elif (old["fingerprint"] != row["fingerprint"]
                    or old["status"] == "gone"):
                # sample_md5s is Tier 3 data: the staging row
                # carries NULL for it, so it is never part of
                # this UPDATE - a stored fingerprint survives
                # every refresh until Tier 3 re-runs.
                man.execute(
                    "UPDATE external_albums SET file_count = ?, "
                    "span_start = ?, span_end = ?, time_source = ?, "
                    "time_confidence = ?, last_seen = ?, status = ?, "
                    "fingerprint = ? WHERE source_root = ? "
                    "AND album_name = ?",
                    (row["file_count"], row["span_start"], row["span_end"],
                     row["time_source"], row["time_confidence"], now,
                     "present", row["fingerprint"], row["source_root"],
                     row["album_name"]))
            else:
                man.execute(
                    "UPDATE external_albums SET last_seen = ? "
                    "WHERE source_root = ? AND album_name = ?",
                    (now, row["source_root"], row["album_name"]))
        for key, old in stored.items():
            if old["status"] != "gone" and key[1] not in walked:
                man.execute(
                    "UPDATE external_albums SET status = 'gone' "
                    "WHERE source_root = ? AND album_name = ?",
                    (key[0], key[1]))
        for folder, files in tier2.items():
            man.execute(
                "DELETE FROM external_files "
                "WHERE source_root = ? AND album_name = ?",
                (source_root, folder))
            for f in files:
                man.execute(
                    "INSERT INTO external_files (source_root, album_name, "
                    "file_name, file_size, file_mtime, filename_time) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (source_root, folder, f["file_name"], f["file_size"],
                     f["file_mtime"], f["filename_time"]))
    man.finish_run(run_id, str(stats))
    return stats


def external_inventory(man: Manifest,
                       source_root: str | None = None) -> dict:
    """{album_name: {span_start, span_end, item_count, source}}
    for external albums with a known span. All statuses are
    consulted - a 'gone' album keeps its last-known span, and
    a moved album is still a matchable album (identity is
    name + span + sample md5s, not path). Span-less rows
    ('unknown') can never contain a span, so they are left
    out. Present rows win a name collision, then the most
    recently seen."""
    rows = man.query(
        "SELECT * FROM external_albums "
        "WHERE span_start IS NOT NULL AND span_end IS NOT NULL "
        + ("AND source_root = ? " if source_root else "")
        + "ORDER BY CASE status WHEN 'present' THEN 0 WHEN 'stale' THEN 1 "
        "ELSE 2 END, last_seen DESC",
        (source_root,) if source_root else ())
    out: dict[str, dict] = {}
    for r in rows:
        if r["album_name"] in out:
            continue
        out[r["album_name"]] = {
            "span_start": r["span_start"], "span_end": r["span_end"],
            "item_count": r["file_count"], "source": "external"}
    return out


def sample_album_md5s(cfg: Config, man: Manifest, album_name: str,
                      n: int = SAMPLE_MD5_COUNT,
                      source_root: str | None = None) -> list[str]:
    """Tier 3, on demand only: md5 up to n files from the
    album, spread across its span (filename_time order, even
    spacing; falls back to any files when no filename times
    exist). Hashing is the expensive step (full reads); it
    must never run as a blind sweep. Returns the md5s and
    stores them on the album row (sample_md5s) - the content
    fingerprint used to recognise the same album after a
    move."""
    from .ingest import md5_of
    root = cfg.external_root
    if root is None:
        raise ValueError("no external root configured")
    rows = man.query(
        "SELECT * FROM external_files WHERE album_name = ? "
        + ("AND source_root = ? " if source_root else "")
        + "ORDER BY filename_time, file_name",
        (album_name,) + ((source_root,) if source_root else ()))
    if not rows:
        return []
    picks = rows if len(rows) <= n else [
        rows[int(i * (len(rows) - 1) / (n - 1))] for i in range(n)]
    md5s = []
    for r in picks:
        p = root / r["album_name"] / r["file_name"]
        if not p.exists():
            continue
        md5s.append(md5_of(p))
    if md5s:
        man.execute(
            "UPDATE external_albums SET sample_md5s = ? "
            "WHERE album_name = ? "
            + ("AND source_root = ?" if source_root else ""),
            (json.dumps(md5s), album_name)
            + ((source_root,) if source_root else ()))
    return md5s
