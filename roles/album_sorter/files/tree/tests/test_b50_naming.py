"""B50: Stage 1a naming-only - deterministic month qualification
(plan §3.1), manifest-derived registry (plan §1.3), gate-payload
evidence (plan §3.2: recurring visible-text tokens + occasion
verification). All $0, no new API calls beyond the gate's own
(and occasion verification's one call per occasion claim)."""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from album_sorter.config import Config
from album_sorter.gates import (apply_gate, manifest_registry,
                                recurring_text_tokens, regate_episode,
                                VERIFY_SYSTEM)
from album_sorter.gemini_client import StubClient
from album_sorter.manifest import Manifest
from album_sorter.naming import (is_ambiguous_name, is_month_qualified,
                                 month_qualifier, occasion_words_in,
                                 qualify_name, strip_month_token)


def test_month_qualifier_single_month():
    assert month_qualifier([("2026-06-18T23:47:02", "medium")]) == "June"


def test_month_qualifier_range():
    assert month_qualifier([("2026-10-30T08:23:10", "medium"),
                            ("2026-11-03T13:22:56", "high")]) == "October-November"


def test_month_qualifier_ignores_low_times():
    # Home Photoshoot: 93 filename/medium + 8 mtime/low - the
    # month comes from the reliable times only
    assert month_qualifier([("2026-05-08T02:55:22", "medium"),
                            ("2026-05-12T06:17:35", "low")]) == "May"


def test_month_qualifier_low_only_is_none():
    # Park Outing: all 23 items mtime/low - no reliable month
    assert month_qualifier([("2026-04-05T20:16:42", "low"),
                            ("2026-04-05T22:18:58", "low")]) is None
    assert month_qualifier([]) is None
    assert month_qualifier([("2026-04-05T20:16:42", None)]) == "April"


def test_qualify_name_inserts_after_year():
    assert qualify_name("2026 School Milestone", "June") == "2026 June School Milestone"
    assert qualify_name("2026 Costume Celebration", "October-November") == "2026 October-November Costume Celebration"


def test_qualify_name_refuses_specific_names():
    # B55 ambiguity gate: a specific name is returned
    # unchanged, however good the month
    assert qualify_name("2026 Las Vegas", "July") == "2026 Las Vegas"
    assert qualify_name("2026 First Day of Preschool", "September") == \
        "2026 First Day of Preschool"
    assert qualify_name("2026 Henry's Birthday", "June") == "2026 Henry's Birthday"
    assert qualify_name("2026 Los Cabos", "July") == "2026 Los Cabos"
    assert qualify_name("2026 Stepping Stones Graduation", "September") == \
        "2026 Stepping Stones Graduation"


def test_is_ambiguous_name_ambiguous_stems():
    # the 13 ambiguous stems from the live corpus - every
    # one is also covered by the word rule, but the explicit
    # list pins the decided cases in code
    for stem in ("School Event", "School Milestone", "Park Outing",
                 "Park Picnic", "Sushi Dinner", "Costume Celebration",
                 "Home Photoshoot", "Kids Race", "Trike Parade",
                 "Obstacle Race", "Shooting Range",
                 "Preschool Orientation", "Botanical Garden"):
        assert is_ambiguous_name(f"2026 {stem}"), stem
    # word rule, unseen stems: every content word generic
    assert is_ambiguous_name("2026 Beach Days")
    assert is_ambiguous_name("2026 Lake Outing")
    assert is_ambiguous_name("2026 Museum")
    assert is_ambiguous_name("2026 Gathering")
    # already-qualified names are judged on the stem
    assert is_ambiguous_name("2026 June School Milestone")
    assert is_ambiguous_name("2026 October-November Costume Celebration")


def test_is_ambiguous_name_specific_names():
    # place anchors
    for stem in ("Las Vegas", "Los Cabos", "Ballard Locks",
                 "Mount Rainier", "Space Needle", "Lake Keechelus",
                 "Novelty Hill Farm", "Japan Trip", "Rattlesnake Lake",
                 "Cherry Blossoms"):
        assert not is_ambiguous_name(f"2026 {stem}"), stem
    # distinctive occasions (the year already disambiguates
    # a once-a-year occasion)
    for stem in ("First Day of Preschool", "Stepping Stones Graduation",
                 "IVE World Tour", "Meta Office Visit", "Pumpkin Patch",
                 "Last Day of School", "Graduation Celebration"):
        assert not is_ambiguous_name(f"2026 {stem}"), stem
    # person anchor
    assert not is_ambiguous_name("2026 Henry's Birthday")
    # already-qualified specific names stay specific
    assert not is_ambiguous_name("2026 July Las Vegas")
    assert not is_ambiguous_name("2026 September First Day of Preschool")


def test_qualify_name_idempotent():
    assert qualify_name("2026 June School Milestone", "June") == "2026 June School Milestone"
    assert qualify_name("2026 October-November Costume Celebration", "June") == "2026 October-November Costume Celebration"
    assert qualify_name("2026 School Milestone", None) == "2026 School Milestone"


def test_strip_month_token():
    assert strip_month_token("2026 June School Event") == "2026 School Event"
    assert strip_month_token("2026 October-November Costume Celebration") == "2026 Costume Celebration"
    assert strip_month_token("2026 School Event") == "2026 School Event"
    assert strip_month_token("2026 April") == "2026 April"


def test_is_month_qualified():
    assert is_month_qualified("2026 June School Milestone",
                              "2026-06-18T23:47:02", "2026-06-18T23:47:39")
    assert is_month_qualified("2026 October-November Costume Celebration",
                              "2026-10-30T08:23:10", "2026-11-03T13:22:56")
    assert not is_month_qualified("2026 June School Milestone",
                                  "2026-05-17T23:12:09", "2026-05-17T23:12:21")
    assert not is_month_qualified("2026 School Milestone",
                                  "2026-06-18T23:47:02", "2026-06-18T23:47:39")


def test_occasion_words_in():
    assert occasion_words_in("Stepping Stones Graduation") == ["graduation"]
    assert occasion_words_in("First Day of Preschool") == ["first day"]
    assert occasion_words_in("Halloween Costume Celebration") == ["halloween"]
    # birthday is deliberately excluded: requiring visible
    # text for it would regress correct names like
    # "Henry's Birthday" to a generic fallback
    assert occasion_words_in("Henry's Birthday") == []
    assert occasion_words_in("Lake Keechelus") == []


def _setup(tmp: Path):
    cfg = Config(done_dir=tmp / "done", sorted_dir=tmp / "sorted",
                 work_dir=tmp / "work")
    cfg.sorted_dir.mkdir(parents=True)
    cfg.done_dir.mkdir(parents=True)
    return cfg, Manifest(cfg.manifest_path)


def _placed(cfg, man, folder, name, ct, episode_id=None):
    p = cfg.sorted_dir / folder / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(name.encode())
    man.upsert_item(md5=name, done_name=name, status="placed",
                    final_path=str(p), category="PHOTO", capture_time=ct,
                    episode_id=episode_id, time_confidence="medium")
    return p


def test_manifest_registry_dedupes_by_name_and_uses_folder_span():
    with tempfile.TemporaryDirectory() as td:
        cfg, man = _setup(Path(td))
        # two episode rows share one folder name; the folder
        # also holds episode-less items (the 639 fused Family
        # Vacation items) - the entry must use the FOLDER span
        # and count, not the episode rows' sums
        e1 = man.create_episode("cabo leg 1", [])
        e2 = man.create_episode("cabo leg 2", [])
        for eid in (e1, e2):
            man.update_episode(eid, album_name="2026 Los Cabos",
                               outcome="album_new")
        _placed(cfg, man, "2026 Los Cabos", "a.jpg", "2026-07-19T08:43:29", e1)
        _placed(cfg, man, "2026 Los Cabos", "b.jpg", "2026-07-26T15:02:45", e2)
        _placed(cfg, man, "2026 Los Cabos", "c.jpg", "2026-07-17T22:31:57", None)
        reg = manifest_registry(cfg, man, {2026})
        assert reg == [{"name": "2026 Los Cabos",
                        "span_start": "2026-07-17T22:31:57",
                        "span_end": "2026-07-26T15:02:45", "items": 3}], reg


def test_manifest_registry_excludes_buckets_pending_and_other_years():
    with tempfile.TemporaryDirectory() as td:
        cfg, man = _setup(Path(td))
        e1 = man.create_episode("bucket", [])
        man.update_episode(e1, album_name="2026 July", outcome="month_bucket")
        _placed(cfg, man, "2026 July", "a.jpg", "2026-07-05T10:00:00", e1)
        e2 = man.create_episode("pending", [])
        man.update_episode(e2, album_name="2026 Mystery", outcome="pending")
        _placed(cfg, man, "2026 Mystery", "b.jpg", "2026-07-05T10:00:00", e2)
        e3 = man.create_episode("last year", [])
        man.update_episode(e3, album_name="2025 Monster Jam", outcome="album_new")
        _placed(cfg, man, "2025 Monster Jam", "c.jpg", "2025-01-18T10:00:00", e3)
        assert manifest_registry(cfg, man, {2026}) == []


def test_recurring_text_tokens_count_based():
    items = [{"analysis_json": '{"visible_text": "Stepping Stones"}'},
             {"analysis_json": '{"visible_text": "Stepping Stones"}'},
             {"analysis_json": '{"visible_text": "Stepping Stones"}'},
             {"analysis_json": '{"visible_text": "Welcome"}'},
             {"analysis_json": None}]
    assert recurring_text_tokens(items) == [
        {"text": "Stepping Stones", "members": 3}]
    # below the >=3 threshold: nothing fires
    assert recurring_text_tokens(items[:2]) == []


def _gate_setup(tmp: Path, ep_start: str, ep_end: str):
    cfg, man = _setup(tmp)
    eid = man.create_episode("school event", [])
    for i in range(6):
        ct = ep_start if i < 5 else ep_end
        man.upsert_item(md5=f"n{i}", done_name=f"n{i}.jpg", status="grouped",
                        category="PHOTO", capture_time=ct, episode_id=eid)
    man.recompute_episode_span(eid)
    return cfg, man, eid


def _verdict(proposed="School Event", basis="generic", notable="notable",
             nconf=0.9, match=None, mconf=0.0, generic="School Event"):
    return {"registry_match": match, "match_confidence": mconf,
            "notability": notable, "notability_confidence": nconf,
            "notability_reason": "a school event",
            "proposed_name": proposed, "name_basis": basis,
            "generic_name": generic}


def test_gate_month_qualifies_proposed_name():
    with tempfile.TemporaryDirectory() as td:
        cfg, man, eid = _gate_setup(Path(td), "2026-05-17T23:12:09",
                                    "2026-05-17T23:12:21")
        client = StubClient(lambda m, s, p: _verdict())
        assert apply_gate(man, cfg, client, [], eid) == "album_new"
        ep = man.get_episode(eid)
        assert ep["album_name"] == "2026 May School Event", ep["album_name"]


def test_gate_near_dup_strips_month_token():
    # the CSV holds the unqualified name; the month-qualified
    # proposal must still bridge to it (the anchor bridge)
    with tempfile.TemporaryDirectory() as td:
        cfg, man, eid = _gate_setup(Path(td), "2026-05-17T23:12:09",
                                    "2026-05-17T23:12:21")
        registry = [{"name": "2026 School Event", "items": 5}]
        client = StubClient(lambda m, s, p: _verdict())
        assert apply_gate(man, cfg, client, registry, eid) == "album_registry"
        ep = man.get_episode(eid)
        assert ep["album_name"] == "2026 School Event", ep["album_name"]


def test_gate_derived_registry_match_accepted():
    with tempfile.TemporaryDirectory() as td:
        cfg, man = _setup(Path(td))
        e0 = man.create_episode("picnic", [])
        man.update_episode(e0, album_name="2026 Park Picnic",
                           outcome="album_new")
        _placed(cfg, man, "2026 Park Picnic", "a.jpg", "2026-07-05T04:33:30", e0)
        eid = man.create_episode("another picnic", [])
        for i in range(6):
            man.upsert_item(md5=f"q{i}", done_name=f"q{i}.jpg",
                            status="grouped", category="PHOTO",
                            capture_time="2026-07-05T10:00:00",
                            episode_id=eid)
        man.recompute_episode_span(eid)
        client = StubClient(lambda m, s, p: _verdict(
            proposed="Park Picnic", match="2026 Park Picnic", mconf=0.9))
        assert apply_gate(man, cfg, client, [], eid) == "album_registry"
        assert man.get_episode(eid)["album_name"] == "2026 Park Picnic"


def test_gate_occasion_verification_verified_keeps_name():
    with tempfile.TemporaryDirectory() as td:
        cfg, man, eid = _gate_setup(Path(td), "2026-09-25T10:37:53",
                                    "2026-09-25T18:30:53")

        def handler(model, system, parts):
            if system == VERIFY_SYSTEM:
                return {"evidenced": True, "confidence": 0.9,
                        "evidence": "certificate reads Stepping Stones"}
            return _verdict(proposed="Stepping Stones Graduation",
                            basis="generic",
                            generic="Graduation Celebration")
        client = StubClient(handler)
        assert apply_gate(man, cfg, client, [], eid) == "album_new"
        ep = man.get_episode(eid)
        # B55: "Stepping Stones Graduation" is a distinctive
        # occasion, so the gate no longer month-qualifies it
        assert ep["album_name"] == "2026 Stepping Stones Graduation", ep["album_name"]


def test_gate_occasion_verification_unverified_falls_to_generic():
    with tempfile.TemporaryDirectory() as td:
        cfg, man, eid = _gate_setup(Path(td), "2026-09-25T10:37:53",
                                    "2026-09-25T18:30:53")

        def handler(model, system, parts):
            if system == VERIFY_SYSTEM:
                return {"evidenced": False, "confidence": 0.2,
                        "evidence": ""}
            return _verdict(proposed="Stepping Stones Graduation",
                            basis="generic",
                            generic="Graduation Celebration")
        client = StubClient(handler)
        assert apply_gate(man, cfg, client, [], eid) == "album_new"
        ep = man.get_episode(eid)
        # B55: the generic fallback "Graduation Celebration"
        # is a distinctive occasion, so it is not qualified
        assert ep["album_name"] == "2026 Graduation Celebration", ep["album_name"]


def test_gate_specific_occasion_name_not_qualified():
    # B55, pilot consequence: the B53 re-gate of School
    # Milestone proposed the verified specific name "Last
    # Day of School" - a distinctive once-a-year occasion,
    # exactly like "First Day of Preschool", so the gate
    # keeps it unqualified. The specific name survives; only
    # the June qualifier drops.
    with tempfile.TemporaryDirectory() as td:
        cfg, man, eid = _gate_setup(Path(td), "2026-06-18T23:47:02",
                                    "2026-06-18T23:47:39")
        client = StubClient(lambda m, s, p: _verdict(
            proposed="Last Day of School", basis="generic",
            generic="Last Day of School"))
        assert apply_gate(man, cfg, client, [], eid) == "album_new"
        ep = man.get_episode(eid)
        assert ep["album_name"] == "2026 Last Day of School", ep["album_name"]


def test_regate_episode_and_placed_guard():
    with tempfile.TemporaryDirectory() as td:
        cfg, man = _setup(Path(td))
        eid = man.create_episode("school milestone", [])
        man.update_episode(eid, album_name="2026 School Milestone",
                           outcome="album_new", span_start="2026-06-18T23:47:02",
                           span_end="2026-06-18T23:47:39", item_count=5)
        for i in range(5):
            _placed(cfg, man, "2026 School Milestone", f"p{i}.jpg",
                    "2026-06-18T23:47:02", eid)
        # re-gate: pending, name kept
        out = regate_episode(man, eid)
        assert out == {"regated": True, "episode_id": eid,
                       "album_name": "2026 School Milestone"}, out
        assert man.get_episode(eid)["outcome"] == "pending"
        assert man.get_episode(eid)["album_name"] == "2026 School Milestone"
        # already pending: no-op
        assert regate_episode(man, eid)["regated"] is False
        # a routine verdict must NOT demote the placed album
        # to a month bucket
        client = StubClient(lambda m, s, p: _verdict(
            proposed="School Milestone", notable="routine", nconf=0.95))
        assert apply_gate(man, cfg, client, [], eid) == "album_new"
        ep = man.get_episode(eid)
        assert ep["album_name"] == "2026 June School Milestone", ep["album_name"]
        assert "cannot demote a placed album" in (ep["notability_reason"] or "")


def test_regate_refuses_non_gated():
    with tempfile.TemporaryDirectory() as td:
        cfg, man = _setup(Path(td))
        eid = man.create_episode("bucket", [])
        man.update_episode(eid, outcome="month_bucket")
        assert regate_episode(man, eid)["regated"] is False
        try:
            regate_episode(man, 99999)
        except ValueError:
            pass
        else:
            raise AssertionError("missing episode must raise")
