"""B48: sync stage repairs the manifest to match disk - unknown
on-disk files get minimal placed rows, NULL capture_time is
backfilled (filename first), and album folders with no episode
get a reconstructed episode row their items link to. Idempotent:
a second run repairs nothing and takes no backup."""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from album_sorter.config import Config
from album_sorter.manifest import Manifest
from album_sorter.sync import (album_inventory, category_for_folder,
                               is_event_album_folder, resolve_capture_time,
                               run_sync)


def _setup(tmp: Path):
    cfg = Config(done_dir=tmp / "done", sorted_dir=tmp / "sorted",
                 work_dir=tmp / "work")
    cfg.sorted_dir.mkdir(parents=True)
    cfg.done_dir.mkdir(parents=True)
    return cfg, Manifest(cfg.manifest_path)


def _file(cfg, folder, name, content=None):
    p = cfg.sorted_dir / folder / name
    p.parent.mkdir(parents=True, exist_ok=True)
    # distinct bytes per file: identical content is a real
    # duplicate (same md5) and sync rightly skips it
    p.write_bytes(content if content is not None else name.encode())
    return p


def _tree(cfg):
    # the Jul 2026 split, shrunk: a Family Vacation folder with
    # no manifest rows at all, a month bucket, and a Los Cabos
    # folder whose file already has a row + a claiming episode
    _file(cfg, "2026 Family Vacation", "PXL_20260719_120000000.jpg")
    _file(cfg, "2026 Family Vacation", "PXL_20260721_120000000.jpg")
    _file(cfg, "2026 Family Vacation", "PXL_20260726_120000000.jpg")
    _file(cfg, "2026 July", "PXL_20260705_120000000.jpg")
    cabo = _file(cfg, "2026 Los Cabos", "PXL_20260720_120000000.jpg")
    _file(cfg, "2026 Family Vacation", "Thumbs.db")
    (cfg.sorted_dir / "_report-1.md").write_text("report")
    (cfg.sorted_dir / "2026 Family Vacation" / "@eaDir").mkdir(exist_ok=True)
    (cfg.sorted_dir / "2026 Family Vacation" / "@eaDir" / "thumb.jpg").write_bytes(b"x")
    (cfg.sorted_dir / "orphan.jpg").write_bytes(b"x")  # root-level: unclassifiable
    return cabo


def test_sync_inserts_unknown_and_restores_episode():
    with tempfile.TemporaryDirectory() as td:
        cfg, man = _setup(Path(td))
        cabo = _tree(cfg)
        man.upsert_item(md5="c" * 32, done_name=cabo.name, status="placed",
                        final_path=str(cabo), category="PHOTO",
                        capture_time="2026-07-20T12:00:00")
        eid = man.create_episode("Viceroy Los Cabos", ["c" * 32])
        man.update_episode(eid, album_name="2026 Los Cabos",
                           span_start="2026-07-20T12:00:00",
                           span_end="2026-07-20T12:00:00",
                           item_count=1, outcome="album_new")
        man.update_item("c" * 32, episode_id=eid)
        out = run_sync(cfg, man)
        assert out == {"inserted": 4, "dupes_skipped": 0, "backfilled": 4,
                       "episodes_restored": 1, "items_linked": 3,
                       "episodes_recounted": 0}, out
        # rows: placed, folder category, filename capture time
        for name, ct in (("PXL_20260719_120000000.jpg", "2026-07-19T12:00:00"),
                         ("PXL_20260721_120000000.jpg", "2026-07-21T12:00:00"),
                         ("PXL_20260726_120000000.jpg", "2026-07-26T12:00:00"),
                         ("PXL_20260705_120000000.jpg", "2026-07-05T12:00:00")):
            row = man.get_by_done_name(name)
            assert row is not None, name
            assert row["status"] == "placed" and row["category"] == "PHOTO"
            assert row["capture_time"] == ct, (name, row["capture_time"])
            assert row["time_source"] == "filename"
        # junk never inserted
        assert man.get_by_done_name("Thumbs.db") is None
        assert man.get_by_done_name("_report-1.md") is None
        assert man.get_by_done_name("orphan.jpg") is None
        assert man.get_by_done_name("thumb.jpg") is None
        # one reconstructed episode, for the album folder only
        eps = [e for e in man.all_episodes()
               if e["album_name"] == "2026 Family Vacation"]
        assert len(eps) == 1
        ep = eps[0]
        assert ep["outcome"] == "album_new"
        assert ep["span_start"] == "2026-07-19T12:00:00"
        assert ep["span_end"] == "2026-07-26T12:00:00"
        assert ep["item_count"] == 3
        assert ep["description"].startswith(
            "Restored album 2026 Family Vacation (reconstructed from disk; 3 items, ")
        assert [e["album_name"] for e in man.all_episodes()
                if e["album_name"] == "2026 July"] == []
        for name in ("PXL_20260719_120000000.jpg",
                     "PXL_20260721_120000000.jpg",
                     "PXL_20260726_120000000.jpg"):
            assert man.get_by_done_name(name)["episode_id"] == ep["episode_id"]
        assert man.get_by_done_name("PXL_20260705_120000000.jpg")["episode_id"] is None
        # idempotent: a second run repairs nothing, takes no backup
        n_bak = len(list(cfg.work_dir.glob("*.bak-*")))
        out2 = run_sync(cfg, man)
        assert out2 == {"inserted": 0, "dupes_skipped": 0, "backfilled": 0,
                        "episodes_restored": 0, "items_linked": 0,
                        "episodes_recounted": 0}, out2
        assert len(list(cfg.work_dir.glob("*.bak-*"))) == n_bak


def test_sync_skips_content_duplicate():
    import hashlib
    with tempfile.TemporaryDirectory() as td:
        cfg, man = _setup(Path(td))
        digest = hashlib.md5(b"same-photo").hexdigest()
        _file(cfg, "2026 Los Cabos", "PXL_20260720_120000000.jpg",
              content=b"same-photo")
        man.upsert_item(md5=digest, done_name="PXL_20260720_120000000.jpg",
                        status="placed",
                        final_path=str(cfg.sorted_dir / "2026 Los Cabos"
                                       / "PXL_20260720_120000000.jpg"),
                        category="PHOTO", capture_time="2026-07-20T12:00:00")
        # same bytes, different name/folder: a duplicate, not a
        # second photo - no row can be created (md5 is the key)
        _file(cfg, "2026 Family Vacation", "PXL_20260720_120000001.jpg",
              content=b"same-photo")
        out = run_sync(cfg, man)
        assert out["dupes_skipped"] == 1, out
        assert out["inserted"] == 0, out
        assert len(man.query("SELECT * FROM items")) == 1


def test_sync_backfills_existing_null_capture_time():
    with tempfile.TemporaryDirectory() as td:
        cfg, man = _setup(Path(td))
        p = _file(cfg, "2026 July", "PXL_20260705_120000000.jpg")
        man.upsert_item(md5="e" * 32, done_name=p.name, status="placed",
                        final_path=str(p), category="PHOTO")
        out = run_sync(cfg, man)
        assert out["backfilled"] == 1, out
        row = man.get_by_done_name(p.name)
        assert row["capture_time"] == "2026-07-05T12:00:00"
        assert row["time_source"] == "filename"
        assert row["time_confidence"] == "medium"


def test_resolve_capture_time_exif_then_mtime():
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        from PIL import Image
        # non-PXL name, real EXIF DateTimeOriginal -> exif_dto.
        # The tag lives in the EXIF IFD (0x8769), not IFD0, and
        # the value is colon-dated "YYYY:MM:DD HH:MM:SS".
        # Pillow 10.2 quirk: get_ifd() returns a detached dict,
        # so assign the IFD mapping directly (ex[0x8769] = {...}).
        p = tmp / "photo.jpg"
        ex = Image.Exif()
        ex[0x8769] = {36867: "2026:03:04 05:06:07"}
        Image.new("RGB", (8, 8)).save(p, exif=ex)
        iso, source, conf = resolve_capture_time(p)
        assert (iso, source) == ("2026-03-04T05:06:07", "exif_dto"), (iso, source)
        # PXL name beats EXIF: filename first by design
        p2 = tmp / "PXL_20260719_120000000.jpg"
        ex2 = Image.Exif()
        ex2[0x8769] = {36867: "2026:03:04 05:06:07"}
        Image.new("RGB", (8, 8)).save(p2, exif=ex2)
        iso, source, _ = resolve_capture_time(p2)
        assert (iso, source) == ("2026-07-19T12:00:00", "filename")
        # unreadable image, no usable stamp -> mtime, never raises
        p3 = tmp / "broken.jpg"
        p3.write_bytes(b"not a jpeg at all")
        iso, source, conf = resolve_capture_time(p3)
        assert source == "mtime" and conf == "low"


def test_sync_recounts_drifted_episode():
    with tempfile.TemporaryDirectory() as td:
        cfg, man = _setup(Path(td))
        ep = man.create_episode("drifty", [])
        man.update_episode(ep, outcome="month_bucket", item_count=5)
        ep2 = man.create_episode("steady", [])
        man.update_episode(ep2, outcome="month_bucket", item_count=0)
        out = run_sync(cfg, man)
        assert out["episodes_recounted"] == 1, out
        assert man.get_episode(ep)["item_count"] == 0


def test_folder_classification():
    assert category_for_folder("Medical") == "MEDICAL"
    assert category_for_folder("__Misc") == "MISC"
    assert category_for_folder("2026 July") == "PHOTO"
    assert category_for_folder("2026 Family Vacation") == "PHOTO"
    assert is_event_album_folder("2026 Family Vacation")
    assert is_event_album_folder("2026 Los Cabos")
    assert not is_event_album_folder("2026 July")
    assert not is_event_album_folder("2026 Snaps")
    assert not is_event_album_folder("Medical")
    assert not is_event_album_folder("__Misc")


def test_album_inventory_event_folders_only():
    with tempfile.TemporaryDirectory() as td:
        cfg, man = _setup(Path(td))
        for folder, name, ct in (
                ("2026 Los Cabos", "a.jpg", "2026-07-19T10:00:00"),
                ("2026 Los Cabos", "b.jpg", "2026-07-26T10:00:00"),
                ("2026 July", "c.jpg", "2026-07-05T10:00:00")):
            p = _file(cfg, folder, name)
            man.upsert_item(md5=name[0] * 32, done_name=name, status="placed",
                            final_path=str(p), category="PHOTO",
                            capture_time=ct)
        inv = album_inventory(cfg, man)
        assert set(inv) == {"2026 Los Cabos"}, inv
        assert inv["2026 Los Cabos"] == {
            "span_start": "2026-07-19T10:00:00",
            "span_end": "2026-07-26T10:00:00", "item_count": 2,
            "source": "4_Sorted"}
