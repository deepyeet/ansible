"""B51: external (/mnt/photos) inventory - flag-only, 2026
first, container-only. Tiered build (Tier 1 folder walk $0,
Tier 2 per-file rows for in-scope folders only, Tier 3 md5 on
demand), fingerprint-gated refresh in a staging table, rows
never deleted, and a run never blocks when the root is gone.
find_overlap consults it and marks external hits distinctly."""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from album_sorter.config import Config
from album_sorter.external import (external_inventory, in_scope_folder,
                                   refresh_inventory, sample_album_md5s)
from album_sorter.gates import find_overlap
from album_sorter.manifest import Manifest


def _setup(tmp: Path, external: Path | None = None):
    cfg = Config(done_dir=tmp / "done", sorted_dir=tmp / "sorted",
                 work_dir=tmp / "work")
    cfg.sorted_dir.mkdir(parents=True)
    cfg.done_dir.mkdir(parents=True)
    if external is not None:
        cfg.external_root = external
    return cfg, Manifest(cfg.manifest_path)


def _photo(root: Path, folder: str, name: str):
    p = root / folder / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(name.encode())
    return p


def _exif_photo(path: Path, dto: str):
    from PIL import Image
    ex = Image.Exif()
    ex[0x8769] = {36867: dto}
    Image.new("RGB", (8, 8)).save(path, exif=ex)


def _tree(root: Path):
    # 2026 Cha Birthday: PXL names -> filename span
    _photo(root, "2026 Cha Birthday", "PXL_20260120_100000000.jpg")
    _photo(root, "2026 Cha Birthday", "PXL_20260125_180000000.jpg")
    _photo(root, "2026 Cha Birthday", "Thumbs.db")
    (root / "2026 Cha Birthday" / "@eaDir").mkdir(exist_ok=True)
    (root / "2026 Cha Birthday" / "@eaDir" / "x.jpg").write_bytes(b"x")
    # 2026 Snaps: a bucket - inventoried, never a match source
    _photo(root, "2026 Snaps", "PXL_20260105_120000000.jpg")
    # 2019 Old Trip: out of scope (pre-2026), DSCF names, no
    # filename times -> span unknown, no Tier 2 rows
    _photo(root, "2019 Old Trip", "DSCF8102.jpg")
    _photo(root, "2019 Old Trip", "DSCF8126.jpg")


def test_in_scope_folder():
    assert in_scope_folder("2026 Cha Birthday")
    assert in_scope_folder("2026 Snaps")  # scope is about Tier 2
    # rows, not matchability - Snaps is still a bucket, excluded
    # at the gates layer by is_bucket_name
    assert not in_scope_folder("2019 Old Trip")
    assert not in_scope_folder("Cha Birthday")


def test_refresh_builds_tier1_and_tier2_2026_only():
    with tempfile.TemporaryDirectory() as td:
        ext = Path(td) / "photos"
        _tree(ext)
        cfg, man = _setup(Path(td), ext)
        stats = refresh_inventory(cfg, man)
        assert stats["status"] == "ok", stats
        assert stats["walked"] == 3, stats
        assert stats["in_scope"] == 2, stats
        assert stats["inserted"] == 3, stats
        albums = {r["album_name"]: r for r in man.query(
            "SELECT * FROM external_albums")}
        assert albums["2026 Cha Birthday"]["span_start"] == "2026-01-20T10:00:00"
        assert albums["2026 Cha Birthday"]["span_end"] == "2026-01-25T18:00:00"
        assert albums["2026 Cha Birthday"]["file_count"] == 2
        assert albums["2026 Cha Birthday"]["status"] == "present"
        # DSCF-only folder: span unknown
        assert albums["2019 Old Trip"]["span_start"] is None
        assert albums["2019 Old Trip"]["file_count"] == 2
        # Tier 2 rows only for in-scope folders
        files = man.query("SELECT album_name, COUNT(*) n FROM external_files GROUP BY 1")
        assert {r["album_name"]: r["n"] for r in files} == {
            "2026 Cha Birthday": 2, "2026 Snaps": 1}, files
        # sample_md5s is Tier 3 data: NULL until Tier 3 runs
        assert albums["2026 Cha Birthday"]["sample_md5s"] is None


def test_refresh_idempotent_no_backup_when_unchanged():
    with tempfile.TemporaryDirectory() as td:
        ext = Path(td) / "photos"
        _tree(ext)
        cfg, man = _setup(Path(td), ext)
        first = refresh_inventory(cfg, man)
        assert first["inserted"] == 3
        # backups land next to the manifest (work dir) when no
        # mirror dir is configured - exactly one, from run 1
        # (the .json sidecar rides alongside it, not counted)
        def _baks():
            return [p for p in cfg.work_dir.glob("*.bak-*")
                    if not p.name.endswith(".json")]
        assert len(_baks()) == 1, _baks()
        second = refresh_inventory(cfg, man)
        assert second["inserted"] == 0 and second["updated"] == 0
        assert second["gone"] == 0, second
        assert len(_baks()) == 1


def test_refresh_marks_gone_and_keeps_rows():
    with tempfile.TemporaryDirectory() as td:
        ext = Path(td) / "photos"
        _tree(ext)
        cfg, man = _setup(Path(td), ext)
        refresh_inventory(cfg, man)
        import shutil
        shutil.rmtree(ext / "2019 Old Trip")
        stats = refresh_inventory(cfg, man)
        assert stats["gone"] == 1, stats
        row = man.query_one("SELECT * FROM external_albums WHERE album_name = '2019 Old Trip'")
        assert row["status"] == "gone"
        assert row["span_start"] is None  # last-known span kept (here: none)
        # the row is still there - never deleted
        assert man.query_one("SELECT COUNT(*) n FROM external_albums")["n"] == 3


def test_refresh_fingerprint_gates_tier2():
    with tempfile.TemporaryDirectory() as td:
        ext = Path(td) / "photos"
        _tree(ext)
        cfg, man = _setup(Path(td), ext)
        refresh_inventory(cfg, man)
        # add a file to Cha Birthday: fingerprint changes,
        # Tier 2 refreshes for that folder only
        _photo(ext, "2026 Cha Birthday", "PXL_20260126_090000000.jpg")
        stats = refresh_inventory(cfg, man)
        assert stats["updated"] == 1, stats
        assert stats["tier2_refreshed"] == 1, stats
        row = man.query_one("SELECT * FROM external_albums WHERE album_name = '2026 Cha Birthday'")
        assert row["file_count"] == 3
        assert row["span_end"] == "2026-01-26T09:00:00"


def test_exif_sampling_for_no_filename_times():
    with tempfile.TemporaryDirectory() as td:
        ext = Path(td) / "photos"
        p = _photo(ext, "2026 No PXL", "IMG_0001.jpg")
        _exif_photo(p, "2026:02:14 10:00:00")
        cfg, man = _setup(Path(td), ext)
        refresh_inventory(cfg, man)
        row = man.query_one("SELECT * FROM external_albums WHERE album_name = '2026 No PXL'")
        assert row["span_start"] == "2026-02-14T10:00:00", dict(row)
        assert row["time_source"] == "exif_sample"


def test_external_inventory_consults_gone_and_excludes_unknown():
    with tempfile.TemporaryDirectory() as td:
        ext = Path(td) / "photos"
        _tree(ext)
        cfg, man = _setup(Path(td), ext)
        refresh_inventory(cfg, man)
        import shutil
        shutil.rmtree(ext / "2026 Cha Birthday")
        refresh_inventory(cfg, man)
        inv = external_inventory(man)
        # gone album keeps its last-known span: still matchable
        assert inv["2026 Cha Birthday"]["source"] == "external"
        assert inv["2026 Cha Birthday"]["span_start"] == "2026-01-20T10:00:00"
        # span-unknown folder can never contain a span
        assert "2019 Old Trip" not in inv


def test_find_overlap_external_flag():
    inv = {"2026 Cha Birthday": {"span_start": "2026-01-20T10:00:00",
                                 "span_end": "2026-01-25T18:00:00",
                                 "item_count": 416, "source": "external"}}
    out = find_overlap({"span_start": "2026-01-21T10:00:00",
                        "span_end": "2026-01-22T10:00:00"},
                       "2026 Party", inv)
    assert out == {"album": "2026 Cha Birthday",
                   "span_start": "2026-01-20T10:00:00",
                   "span_end": "2026-01-25T18:00:00",
                   "source": "external"}, out


def test_refresh_skipped_when_root_missing():
    with tempfile.TemporaryDirectory() as td:
        cfg, man = _setup(Path(td), Path(td) / "no-such-photos")
        stats = refresh_inventory(cfg, man)
        assert stats["status"] == "skipped", stats
        assert man.query_one("SELECT COUNT(*) n FROM external_albums")["n"] == 0
        cfg2, man2 = _setup(Path(td) / "x", None)
        assert refresh_inventory(cfg2, man2)["status"] == "skipped"


def test_sample_album_md5s_on_demand():
    with tempfile.TemporaryDirectory() as td:
        ext = Path(td) / "photos"
        _tree(ext)
        cfg, man = _setup(Path(td), ext)
        refresh_inventory(cfg, man)
        md5s = sample_album_md5s(cfg, man, "2026 Cha Birthday")
        assert len(md5s) == 2, md5s
        row = man.query_one("SELECT * FROM external_albums WHERE album_name = '2026 Cha Birthday'")
        import json
        assert json.loads(row["sample_md5s"]) == md5s
        # a refresh preserves stored sample md5s (Tier 3 data
        # is never clobbered by a Tier 1 refresh)
        refresh_inventory(cfg, man)
        row2 = man.query_one("SELECT * FROM external_albums WHERE album_name = '2026 Cha Birthday'")
        assert json.loads(row2["sample_md5s"]) == md5s
