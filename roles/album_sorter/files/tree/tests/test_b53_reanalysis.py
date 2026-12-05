"""B53: re-analysis of placed items (plan §3.3) - the
restored-album evidence hole. rebuild_placed_assets sources
from final_path (placed originals are gone from 3_Done);
run_reanalysis writes analysis_json + tokens and never
changes status or category. Pilot scope only: placed items
with NULL analysis in the given episodes."""
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from album_sorter.config import Config
from album_sorter.gemini_client import StubClient
from album_sorter.ingest import rebuild_placed_assets
from album_sorter.manifest import Manifest
from album_sorter.phase1 import run_reanalysis


def _setup(tmp: Path):
    cfg = Config(done_dir=tmp / "done", sorted_dir=tmp / "sorted",
                 work_dir=tmp / "work")
    cfg.sorted_dir.mkdir(parents=True)
    cfg.done_dir.mkdir(parents=True)
    return cfg, Manifest(cfg.manifest_path)


def _jpeg(path: Path):
    from PIL import Image
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (8, 8)).save(path)


def _placed(cfg, man, folder, name, episode_id, analysis=None):
    p = cfg.sorted_dir / folder / name
    _jpeg(p)
    man.upsert_item(md5=name, done_name=name, status="placed",
                    final_path=str(p), category="PHOTO",
                    capture_time="2026-06-18T23:47:02",
                    analysis_json=analysis, episode_id=episode_id)
    return p


def _photo_verdict(label=None):
    return {"category": "PHOTO", "confidence": 0.95,
            "label": label or {
                "description": "children at a school event",
                "objects": ["stage", "chairs"],
                "people": {"count": 1,
                           "description": "one young child in a blue shirt"},
                "place_description": "a school hall",
                "place_name_guess": None,
                "wider_location_guess": None,
                "event_description": "school milestone",
                "visible_text": "Stepping Stones",
                "scene": {"setting": "indoor", "environment": "",
                          "lighting": "bright"},
                "distinctive_features": ["paper crown"]}}


def test_rebuild_placed_assets_from_final_path():
    with tempfile.TemporaryDirectory() as td:
        cfg, man = _setup(Path(td))
        eid = man.create_episode("milestone", [])
        p = _placed(cfg, man, "2026 School Milestone", "a.jpg", eid)
        stats = rebuild_placed_assets(cfg, man, ["a.jpg"])
        assert stats == {"checked": 1, "rebuilt": 1, "no_source": 0}, stats
        # the analysis copy + thumb exist under the assets dir
        # (the md5 here is the literal filename 'a.jpg', so the
        # shard name is synthetic - assert by suffix, not path)
        assert any(cfg.assets_dir.rglob("*_a.jpg"))
        assert any(cfg.assets_dir.rglob("*_t.jpg"))
        # second run: assets exist, nothing rebuilt
        assert rebuild_placed_assets(cfg, man, ["a.jpg"])["rebuilt"] == 0
        # missing source: counted, not fatal
        assert rebuild_placed_assets(cfg, man, ["nope.jpg"]) == \
            {"checked": 0, "rebuilt": 0, "no_source": 1}


def test_run_reanalysis_writes_label_keeps_status():
    with tempfile.TemporaryDirectory() as td:
        cfg, man = _setup(Path(td))
        eid = man.create_episode("milestone", [])
        man.update_episode(eid, album_name="2026 School Milestone",
                           outcome="album_new")
        _placed(cfg, man, "2026 School Milestone", "a.jpg", eid)
        _placed(cfg, man, "2026 School Milestone", "b.jpg", eid,
                analysis='{"v": 2, "description": "already labelled"}')
        other = man.create_episode("other", [])
        _placed(cfg, man, "2026 Park Outing", "c.jpg", other)
        client = StubClient(lambda m, s, p: _photo_verdict())
        stats = run_reanalysis(cfg, man, client, [eid])
        assert stats["processed"] == 1, stats
        assert stats["photo"] == 1
        row = man.get_by_md5("a.jpg")
        assert row["status"] == "placed", row["status"]
        assert row["category"] == "PHOTO"
        label = json.loads(row["analysis_json"])
        assert label["visible_text"] == "Stepping Stones"
        assert label["v"] == 2
        # already-labelled item untouched; other episode untouched
        assert man.get_by_md5("b.jpg")["analysis_json"] == \
            '{"v": 2, "description": "already labelled"}'
        assert man.get_by_md5("c.jpg")["analysis_json"] is None


def test_run_reanalysis_non_photo_writes_marker():
    with tempfile.TemporaryDirectory() as td:
        cfg, man = _setup(Path(td))
        eid = man.create_episode("milestone", [])
        _placed(cfg, man, "2026 School Milestone", "a.jpg", eid)
        client = StubClient(lambda m, s, p: {"category": "MISC",
                                             "confidence": 0.9,
                                             "label": None})
        stats = run_reanalysis(cfg, man, client, [eid])
        assert stats["processed"] == 1 and stats["photo"] == 0
        row = man.get_by_md5("a.jpg")
        assert row["status"] == "placed"
        # marker, not a label - the item is not re-selected
        assert json.loads(row["analysis_json"]) == {"v": 2, "category": "MISC"}
        assert run_reanalysis(cfg, man, client, [eid])["processed"] == 0


def test_run_reanalysis_failed_call_defers():
    with tempfile.TemporaryDirectory() as td:
        cfg, man = _setup(Path(td))
        eid = man.create_episode("milestone", [])
        _placed(cfg, man, "2026 School Milestone", "a.jpg", eid)

        def boom(model, system, parts):
            raise RuntimeError("transport down")
        client = StubClient(boom)
        # all items failed on first attempt: the systemic
        # guard aborts loudly (same as run_phase1) - but the
        # deferral itself persisted first
        try:
            run_reanalysis(cfg, man, client, [eid])
        except RuntimeError as e:
            assert "systemic API failure" in str(e)
        else:
            raise AssertionError("expected the systemic-failure abort")
        row = man.get_by_md5("a.jpg")
        assert row["analysis_json"] is None
        assert row["status"] == "placed"
        assert "transport down" in (row["error"] or "")
