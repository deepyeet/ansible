"""B52: backfill path - month-qualification renames for
existing albums (via backfill_month_names.py, rename-only
mechanics like rename_album.py) and the re-gate/rename
chain (regate -> gate -> rename). The live backfill needs
the user's go-ahead; these tests prove the mechanics on a
synthetic tree."""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backfill_month_names import apply_renames, plan_renames
from album_sorter.config import Config
from album_sorter.gates import apply_gate, regate_episode
from album_sorter.gemini_client import StubClient
from album_sorter.manifest import Manifest


def _setup(tmp: Path):
    cfg = Config(done_dir=tmp / "done", sorted_dir=tmp / "sorted",
                 work_dir=tmp / "work")
    cfg.sorted_dir.mkdir(parents=True)
    cfg.done_dir.mkdir(parents=True)
    return cfg, Manifest(cfg.manifest_path)


def _placed(cfg, man, folder, name, ct, conf="medium", episode_id=None):
    p = cfg.sorted_dir / folder / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(name.encode())
    man.upsert_item(md5=name, done_name=name, status="placed",
                    final_path=str(p), category="PHOTO", capture_time=ct,
                    time_confidence=conf, episode_id=episode_id)
    return p


def _tree(cfg, man):
    # May album, two episode rows sharing the name (the Los
    # Cabos shape), plus an episode-less item in the folder
    e1 = man.create_episode("leg 1", [])
    e2 = man.create_episode("leg 2", [])
    for eid in (e1, e2):
        man.update_episode(eid, album_name="2026 School Event",
                           outcome="album_new")
    _placed(cfg, man, "2026 School Event", "a.jpg", "2026-05-17T23:12:09",
            episode_id=e1)
    _placed(cfg, man, "2026 School Event", "b.jpg", "2026-05-17T23:12:21",
            episode_id=e2)
    _placed(cfg, man, "2026 School Event", "c.jpg", "2026-05-17T23:12:30")
    # cross-month album -> range qualifier
    e3 = man.create_episode("costumes", [])
    man.update_episode(e3, album_name="2026 Costume Celebration",
                       outcome="album_new")
    _placed(cfg, man, "2026 Costume Celebration", "d.jpg",
            "2026-10-30T08:23:10", episode_id=e3)
    _placed(cfg, man, "2026 Costume Celebration", "e.jpg",
            "2026-11-03T13:22:56", episode_id=e3)
    # all-low times -> no reliable month, skip
    e4 = man.create_episode("outing", [])
    man.update_episode(e4, album_name="2026 Park Outing",
                       outcome="album_new")
    _placed(cfg, man, "2026 Park Outing", "f.jpg", "2026-04-05T20:16:42",
            conf="low", episode_id=e4)
    # bucket -> skip
    _placed(cfg, man, "2026 July", "g.jpg", "2026-07-05T10:00:00")
    # specific name -> skip, no qualifier (B55): Las Vegas
    # needs no July, the year already disambiguates it
    e5 = man.create_episode("vegas", [])
    man.update_episode(e5, album_name="2026 Las Vegas",
                       outcome="album_new")
    _placed(cfg, man, "2026 Las Vegas", "h.jpg", "2026-07-27T00:25:16",
            episode_id=e5)
    return e1, e2, e3, e4, e5


def test_plan_renames():
    with tempfile.TemporaryDirectory() as td:
        cfg, man = _setup(Path(td))
        _tree(cfg, man)
        plan = {e["folder"]: e for e in plan_renames(cfg, man)}
        assert plan["2026 School Event"]["action"] == "rename"
        assert plan["2026 School Event"]["new_name"] == "2026 May School Event"
        assert plan["2026 School Event"]["episode_ids"] and len(
            plan["2026 School Event"]["episode_ids"]) == 2
        assert plan["2026 Costume Celebration"]["new_name"] == \
            "2026 October-November Costume Celebration"
        assert plan["2026 Park Outing"]["action"] == "skip"
        assert "no reliable month" in plan["2026 Park Outing"]["reason"]
        assert plan["2026 July"]["action"] == "skip"
        # B55: specific names are skipped, not qualified
        assert plan["2026 Las Vegas"]["action"] == "skip"
        assert "specific name" in plan["2026 Las Vegas"]["reason"]
        assert plan["2026 Las Vegas"]["month"] == "July"


def test_plan_skips_collision_and_already_qualified():
    with tempfile.TemporaryDirectory() as td:
        cfg, man = _setup(Path(td))
        _tree(cfg, man)
        # a folder already carrying the target name: collision
        (cfg.sorted_dir / "2026 May School Event").mkdir()
        # an already-qualified folder: idempotent skip
        _placed(cfg, man, "2026 June Sushi Dinner", "h.jpg",
                "2026-06-23T04:00:04")
        e = man.create_episode("sushi", [])
        man.update_episode(e, album_name="2026 June Sushi Dinner",
                           outcome="album_new")
        plan = {e["folder"]: e for e in plan_renames(cfg, man)}
        assert plan["2026 School Event"]["action"] == "skip"
        assert "already exists" in plan["2026 School Event"]["reason"]
        assert plan["2026 June Sushi Dinner"]["action"] == "skip"
        assert "already month-qualified" in \
            plan["2026 June Sushi Dinner"]["reason"]


def test_plan_skips_already_qualified_specific_name():
    # B55: an already-qualified SPECIFIC name is skipped
    # as specific, not as already-qualified - the driver
    # never removes a qualifier, it just does not add one
    with tempfile.TemporaryDirectory() as td:
        cfg, man = _setup(Path(td))
        _placed(cfg, man, "2026 July Las Vegas", "h.jpg",
                "2026-07-27T00:25:16")
        e = man.create_episode("vegas", [])
        man.update_episode(e, album_name="2026 July Las Vegas",
                           outcome="album_new")
        plan = {e["folder"]: e for e in plan_renames(cfg, man)}
        assert plan["2026 July Las Vegas"]["action"] == "skip"
        assert "specific name" in plan["2026 July Las Vegas"]["reason"]


def test_apply_renames_moves_folder_items_and_episodes():
    with tempfile.TemporaryDirectory() as td:
        cfg, man = _setup(Path(td))
        e1, e2, e3, e4, e5 = _tree(cfg, man)
        plan = plan_renames(cfg, man)
        before = sum(1 for _ in cfg.sorted_dir.rglob("*") if _.is_file())
        stats = apply_renames(cfg, man, plan)
        assert stats["renamed"] == 2, stats  # School Event + Costume
        assert stats["items_moved"] == 5, stats  # 3 + 2
        assert stats["episodes_updated"] == 3, stats  # 2 + 1
        assert (cfg.sorted_dir / "2026 May School Event").is_dir()
        assert not (cfg.sorted_dir / "2026 School Event").exists()
        assert (cfg.sorted_dir / "2026 October-November Costume Celebration").is_dir()
        # every placed item under the old folder moved, including
        # the episode-less one
        for name in ("a.jpg", "b.jpg", "c.jpg"):
            row = man.get_by_done_name(name)
            assert "2026 May School Event" in row["final_path"], row["final_path"]
            assert Path(row["final_path"]).exists()
        # both episode rows sharing the name followed
        assert man.get_episode(e1)["album_name"] == "2026 May School Event"
        assert man.get_episode(e2)["album_name"] == "2026 May School Event"
        assert man.get_episode(e3)["album_name"] == \
            "2026 October-November Costume Celebration"
        # the skipped albums are untouched
        assert (cfg.sorted_dir / "2026 Park Outing").is_dir()
        assert man.get_episode(e4)["album_name"] == "2026 Park Outing"
        # the specific album is untouched too (B55)
        assert (cfg.sorted_dir / "2026 Las Vegas").is_dir()
        assert man.get_episode(e5)["album_name"] == "2026 Las Vegas"
        # file conservation
        assert sum(1 for _ in cfg.sorted_dir.rglob("*") if _.is_file()) == before
        # idempotent: a second plan has nothing to rename
        plan2 = plan_renames(cfg, man)
        assert [e for e in plan2 if e["action"] == "rename"] == [], plan2


def test_regate_chain_proposes_new_name_for_rename():
    # regate -> gate -> the rename plan: the chain the
    # reviewer flagged as missing, end to end on scratch
    with tempfile.TemporaryDirectory() as td:
        cfg, man = _setup(Path(td))
        eid = man.create_episode("school milestone", [])
        man.update_episode(eid, album_name="2026 School Milestone",
                           outcome="album_new",
                           span_start="2026-06-18T23:47:02",
                           span_end="2026-06-18T23:47:39", item_count=5)
        for i in range(5):
            _placed(cfg, man, "2026 School Milestone", f"p{i}.jpg",
                    "2026-06-18T23:47:02", episode_id=eid)
        assert regate_episode(man, eid)["regated"] is True
        verdict = {"registry_match": None, "match_confidence": 0.0,
                   "notability": "notable", "notability_confidence": 0.9,
                   "notability_reason": "a school milestone",
                   "proposed_name": "School Milestone",
                   "name_basis": "generic",
                   "generic_name": "School Milestone"}
        client = StubClient(lambda m, s, p: verdict)
        assert apply_gate(man, cfg, client, [], eid) == "album_new"
        assert man.get_episode(eid)["album_name"] == \
            "2026 June School Milestone"
        # the rename step sees the new name as the target
        plan = {e["folder"]: e for e in plan_renames(cfg, man)}
        assert plan["2026 School Milestone"]["action"] == "rename"
        assert plan["2026 School Milestone"]["new_name"] == \
            "2026 June School Milestone"


def test_regate_chain_does_not_self_flag_overlap():
    # pilot defect: a re-gated episode flagged overlap with
    # its OWN folder - the carried name is month-qualified
    # ('2026 May School Event' vs folder '2026 School
    # Event'), so the exact-name exclusion in find_overlap
    # missed it; and the external '2026 Snaps' bucket
    # flagged too, its four-month span swallowing April
    with tempfile.TemporaryDirectory() as td:
        cfg, man = _setup(Path(td))
        eid = man.create_episode("school event", [])
        man.update_episode(eid, album_name="2026 School Event",
                           outcome="album_new",
                           span_start="2026-05-17T23:12:09",
                           span_end="2026-05-17T23:12:21", item_count=5)
        for i in range(5):
            _placed(cfg, man, "2026 School Event", f"p{i}.jpg",
                    "2026-05-17T23:12:09", episode_id=eid)
        man.execute(
            "INSERT INTO external_albums "
            "(source_root, album_name, file_count, span_start, span_end) "
            "VALUES (?, ?, ?, ?, ?)",
            ("/mnt/photos", "2026 Snaps", 834,
             "2026-01-05T19:04:03", "2026-05-16T03:58:35"))
        assert regate_episode(man, eid)["regated"] is True
        verdict = {"registry_match": None, "match_confidence": 0.0,
                   "notability": "notable", "notability_confidence": 0.9,
                   "notability_reason": "a school event",
                   "proposed_name": "School Event",
                   "name_basis": "generic",
                   "generic_name": "School Event"}
        client = StubClient(lambda m, s, p: verdict)
        assert apply_gate(man, cfg, client, [], eid) == "album_new"
        ep = man.get_episode(eid)
        assert ep["album_name"] == "2026 May School Event"
        assert "possible overlap" not in ep["notability_reason"]
        # second re-gate: the episode row now carries the new
        # name but the folder rename has not run yet, so the
        # folder ('2026 School Event') and the claimed name
        # ('2026 May School Event') have diverged - the
        # self-flag must stay suppressed via the placed-items
        # folder, not the (now stale) name
        assert regate_episode(man, eid)["regated"] is True
        assert apply_gate(man, cfg, client, [], eid) == "album_new"
        ep = man.get_episode(eid)
        assert ep["album_name"] == "2026 May School Event"
        assert "possible overlap" not in ep["notability_reason"]
