"""B58: registry-match name re-derivation - the gates'
registry path reuses the matched folder's name without
ever re-asking what the event is called (grouping named
ep 98 "Obstacle Race" once; the SPARTAN KIDS banner
evidence only surfaced later in re-analysis labels; the
re-gate matched ep 129 to that folder and kept the name).
On a registry match the top recurring signage fragments
are now tried as candidate specific names, each verified
with the B27 verify call; the first verified one wins and
the matched name's year+month format is preserved."""
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from album_sorter.config import Config
from album_sorter.gates import (apply_gate, rederive_registry_name,
                                signage_name_candidates, VERIFY_SYSTEM)
from album_sorter.gemini_client import StubClient
from album_sorter.manifest import Manifest
from album_sorter.naming import (name_stem, normalize_signage_fragment,
                                 swap_name_stem)


def test_normalize_signage_fragment():
    assert normalize_signage_fragment("SPARTAN KIDS") == "Spartan Kids"
    # bib numbers / years / ordinals carry no name meaning
    assert normalize_signage_fragment("SPARTAN KIDS 14065") == "Spartan Kids"
    assert normalize_signage_fragment("1ST SPARTAN") == "Spartan"
    assert normalize_signage_fragment("SPARTAN KIDS, KIDS FINISHER, 2026") == \
        "Spartan Kids Kids Finisher"  # the caller splits on commas
    # first; a whole multi-fragment string is never one
    # fragment in practice - this just pins the behaviour
    assert normalize_signage_fragment("2026") is None
    assert normalize_signage_fragment("") is None
    assert normalize_signage_fragment("   ") is None
    # over 4 words is a sentence, not a name
    assert normalize_signage_fragment("ONE TWO THREE FOUR FIVE") is None
    assert normalize_signage_fragment("FINISH LINE") == "Finish Line"


def test_name_stem_and_swap():
    assert name_stem("2026 May Obstacle Race") == "Obstacle Race"
    assert name_stem("2026 Las Vegas") == "Las Vegas"
    assert name_stem("2026") == ""
    assert swap_name_stem("2026 May Obstacle Race", "Spartan Kids") == \
        "2026 May Spartan Kids"
    # no month token on the matched name: none is invented
    assert swap_name_stem("2026 Las Vegas", "Spartan Kids") == \
        "2026 Spartan Kids"
    # month range preserved
    assert swap_name_stem("2026 October-November Costume Celebration",
                          "Halloween Party") == \
        "2026 October-November Halloween Party"
    assert swap_name_stem("No Year Here", "Spartan Kids") is None
    assert swap_name_stem("2026 May Obstacle Race", "") is None
    assert swap_name_stem("2026 May Obstacle Race", "A/B") is None
    assert swap_name_stem("2026 May Obstacle Race", "x" * 62) is None  # 71 chars


def _items(texts):
    return [{"analysis_json": json.dumps({"visible_text": t})} for t in texts]


def test_signage_name_candidates_fragment_level():
    # the ep-129 shape: exact strings undercount - "SPARTAN
    # KIDS" also hides inside comma-joined strings
    items = _items(["SPARTAN KIDS"] * 5
                   + ["SPARTAN KIDS, START LINE, FINISH LINE"] * 2
                   + ["SPARTAN"] * 3
                   + ["VOLUNTEER, SPARTAN KIDS 14065"]
                   + ["KIDS"] * 2)
    assert signage_name_candidates(items) == [
        {"text": "Spartan Kids", "members": 8, "exact_members": 5},
        {"text": "Spartan", "members": 3, "exact_members": 3}]
    # furniture text under the >=3 threshold never fires
    assert all(c["text"] != "Start Line"
               for c in signage_name_candidates(items))
    assert all(c["text"] != "Finish Line"
               for c in signage_name_candidates(items))
    # a member counts once per fragment even when the
    # fragment appears in a multi-fragment string
    assert signage_name_candidates(_items(["SPARTAN KIDS"] * 2)) == []
    # malformed / missing labels are skipped, not fatal
    assert signage_name_candidates([{"analysis_json": None},
                                    {"analysis_json": "not json"},
                                    {"analysis_json": "{}"}]) == []


def test_signage_name_candidates_exact_first_beats_sponsors():
    # sponsor logos recur as fragments inside long sponsor-board
    # strings on many photos ("SPARTAN, ATHLETIC BREWING CO"
    # x8) but are never a photo's whole visible text; the event
    # name is. Exact-first ranking puts the event name first
    # even though its fragment count is lower.
    items = _items(["SPARTAN KIDS"] * 3
                   + ["SPARTAN, ATHLETIC BREWING CO"] * 8)
    ranked = signage_name_candidates(items)
    assert ranked[0] == {"text": "Spartan Kids", "members": 3,
                         "exact_members": 3}, ranked
    assert ranked[1]["text"] == "Athletic Brewing Co"
    assert ranked[1]["exact_members"] == 0


def _setup(tmp: Path):
    cfg = Config(done_dir=tmp / "done", sorted_dir=tmp / "sorted",
                 work_dir=tmp / "work")
    cfg.sorted_dir.mkdir(parents=True)
    cfg.done_dir.mkdir(parents=True)
    return cfg, Manifest(cfg.manifest_path)


def _placed(cfg, man, folder, name, episode_id, ct, vt=None):
    p = cfg.sorted_dir / folder / name
    p.parent.mkdir(parents=True, exist_ok=True)
    from PIL import Image
    Image.new("RGB", (8, 8)).save(p)
    label = json.dumps({"visible_text": vt}) if vt else None
    man.upsert_item(md5=name, done_name=name, status="placed",
                    final_path=str(p), category="PHOTO",
                    capture_time=ct, analysis_json=label,
                    episode_id=episode_id)
    return p


def _ep_with_labels(man, eid, texts, ct="2026-05-03T17:05:00"):
    for i, vt in enumerate(texts):
        man.upsert_item(md5=f"m{i}", done_name=f"m{i}.jpg",
                        status="grouped", category="PHOTO",
                        capture_time=ct, episode_id=eid,
                        analysis_json=json.dumps({"visible_text": vt}))
    man.recompute_episode_span(eid)


def _rederive_setup(tmp: Path, texts):
    cfg, man = _setup(tmp)
    eid = man.create_episode("kids race", [])
    _ep_with_labels(man, eid, texts)
    return cfg, man, eid


def test_rederive_verified_returns_specific_name():
    with tempfile.TemporaryDirectory() as td:
        cfg, man, eid = _rederive_setup(
            Path(td), ["SPARTAN KIDS"] * 5
            + ["SPARTAN KIDS, START LINE, FINISH LINE"] * 2
            + ["SPARTAN"] * 3)
        ep = man.get_episode(eid)
        items = man.query("SELECT * FROM items WHERE episode_id = ? "
                          "ORDER BY capture_time, md5", (eid,))
        calls = []

        def handler(model, system, parts):
            calls.append(json.loads(parts[0]["text"])["claimed_name"])
            return {"evidenced": True, "confidence": 0.9,
                    "evidence": "banner reads SPARTAN KIDS"}
        name, record = rederive_registry_name(
            cfg, man, StubClient(handler), ep, items,
            "2026 May Obstacle Race")
        assert name == "2026 May Spartan Kids", name
        assert record["signage_token"] == "Spartan Kids"
        assert record["signage_members"] == 7
        # the top fragment verifies first: exactly one call
        assert calls == ["2026 May Spartan Kids"], calls


def test_rederive_no_tokens_calls_nothing():
    with tempfile.TemporaryDirectory() as td:
        cfg, man, eid = _rederive_setup(Path(td), ["VOLUNTEER"] * 2)
        ep = man.get_episode(eid)
        items = man.query("SELECT * FROM items WHERE episode_id = ? "
                          "ORDER BY capture_time, md5", (eid,))
        calls = []
        name, record = rederive_registry_name(
            cfg, man, StubClient(lambda m, s, p: calls.append(1)), ep,
            items, "2026 May Obstacle Race")
        assert (name, record) == (None, None)
        assert calls == []


def test_rederive_generic_stem_skipped_no_call():
    # "KIDS" alone is a generic stem: it cannot be a
    # specific name, so it never reaches the verify call
    with tempfile.TemporaryDirectory() as td:
        cfg, man, eid = _rederive_setup(Path(td), ["KIDS"] * 5)
        ep = man.get_episode(eid)
        items = man.query("SELECT * FROM items WHERE episode_id = ? "
                          "ORDER BY capture_time, md5", (eid,))
        calls = []
        name, record = rederive_registry_name(
            cfg, man, StubClient(lambda m, s, p: calls.append(1)), ep,
            items, "2026 May Obstacle Race")
        assert (name, record) == (None, None)
        assert calls == []


def test_rederive_unverified_falls_back():
    with tempfile.TemporaryDirectory() as td:
        cfg, man, eid = _rederive_setup(
            Path(td), ["SPARTAN KIDS"] * 5 + ["SPARTAN"] * 3)
        ep = man.get_episode(eid)
        items = man.query("SELECT * FROM items WHERE episode_id = ? "
                          "ORDER BY capture_time, md5", (eid,))
        # first candidate unverified, second ("Spartan")
        # verified: the fallback is the verified one, not
        # the matched name
        seen = []

        def handler(model, system, parts):
            claimed = json.loads(parts[0]["text"])["claimed_name"]
            seen.append(claimed)
            if "Spartan Kids" in claimed:
                return {"evidenced": False, "confidence": 0.2,
                        "evidence": ""}
            return {"evidenced": True, "confidence": 0.9,
                    "evidence": "banner reads SPARTAN"}
        name, record = rederive_registry_name(
            cfg, man, StubClient(handler), ep, items,
            "2026 May Obstacle Race")
        assert name == "2026 May Spartan", name
        assert seen == ["2026 May Spartan Kids", "2026 May Spartan"], seen


def _verdict(match=None, mconf=0.0, proposed="Kids Race",
             basis="generic", notable="notable", nconf=0.9):
    return {"registry_match": match, "match_confidence": mconf,
            "notability": notable, "notability_confidence": nconf,
            "notability_reason": "a kids race",
            "proposed_name": proposed, "name_basis": basis,
            "generic_name": "Kids Race"}


def _registry_case(tmp: Path, texts):
    cfg, man = _setup(tmp)
    e0 = man.create_episode("obstacle race", [])
    man.update_episode(e0, album_name="2026 May Obstacle Race",
                       outcome="album_new")
    _placed(cfg, man, "2026 May Obstacle Race", "a.jpg", e0,
            "2026-05-03T17:55:19", "SPARTAN KIDS")
    eid = man.create_episode("kids race", [])
    _ep_with_labels(man, eid, texts)
    return cfg, man, eid


def test_apply_gate_registry_match_rederives_name():
    with tempfile.TemporaryDirectory() as td:
        cfg, man, eid = _registry_case(
            Path(td), ["SPARTAN KIDS"] * 5
            + ["SPARTAN KIDS, START LINE, FINISH LINE"] * 2)
        calls = []

        def handler(model, system, parts):
            if system == VERIFY_SYSTEM:
                claimed = json.loads(parts[0]["text"])["claimed_name"]
                calls.append(claimed)
                if "Spartan Kids" in claimed:
                    return {"evidenced": True, "confidence": 0.9,
                            "evidence": "banner reads SPARTAN KIDS"}
                return {"evidenced": False, "confidence": 0.2,
                        "evidence": ""}
            return _verdict(match="2026 May Obstacle Race", mconf=0.9)
        client = StubClient(handler)
        assert apply_gate(man, cfg, client, [], eid) == "album_registry"
        ep = man.get_episode(eid)
        assert ep["album_name"] == "2026 May Spartan Kids", ep["album_name"]
        assert ep["name_basis"] == "signage", ep["name_basis"]
        assert "re-derived from signage" in (ep["notability_reason"] or "")
        assert calls == ["2026 May Spartan Kids"], calls


def test_apply_gate_registry_match_verdict_path_no_extra_call():
    # the verdict itself already proposed the verified specific
    # name ("Spartan Kids", basis signage, verified against the
    # exemplars by the proposed-name check) - the registry
    # branch reuses that stem at zero extra cost instead of
    # re-deriving it from fragments.
    with tempfile.TemporaryDirectory() as td:
        cfg, man, eid = _registry_case(
            Path(td), ["SPARTAN KIDS"] * 5
            + ["SPARTAN KIDS, START LINE, FINISH LINE"] * 2)
        calls = []

        def handler(model, system, parts):
            if system == VERIFY_SYSTEM:
                claimed = json.loads(parts[0]["text"])["claimed_name"]
                calls.append(claimed)
                return {"evidenced": True, "confidence": 0.9,
                        "evidence": "banner reads SPARTAN KIDS"}
            return _verdict(match="2026 May Obstacle Race", mconf=0.9,
                            proposed="Spartan Kids", basis="signage")
        client = StubClient(handler)
        assert apply_gate(man, cfg, client, [], eid) == "album_registry"
        ep = man.get_episode(eid)
        assert ep["album_name"] == "2026 May Spartan Kids", ep["album_name"]
        assert ep["name_basis"] == "signage", ep["name_basis"]
        assert "re-derived from the verdict's verified specific name" in (
            ep["notability_reason"] or "")
        # only the proposed-name verification ran; no fragment
        # verify was bought
        assert calls == ["2026 Spartan Kids"], calls


def test_rederive_inconclusive_stops_no_fallthrough():
    # a transient verify failure on the top candidate is
    # "unknown", not "this token is wrong": falling through
    # to a weaker candidate would spend the evidence on the
    # wrong name. The loop stops and the matched name stands;
    # the next re-gate re-asks (failed verifies are not
    # journaled).
    from album_sorter.gemini_client import UnparseableOutput
    with tempfile.TemporaryDirectory() as td:
        cfg, man, eid = _rederive_setup(
            Path(td), ["SPARTAN KIDS"] * 5 + ["SPARTAN"] * 3)
        ep = man.get_episode(eid)
        items = man.query("SELECT * FROM items WHERE episode_id = ? "
                          "ORDER BY capture_time, md5", (eid,))
        calls = []

        def handler(model, system, parts):
            claimed = json.loads(parts[0]["text"])["claimed_name"]
            calls.append(claimed)
            if "Spartan Kids" in claimed:
                raise UnparseableOutput("model returned no JSON")
            return {"evidenced": True, "confidence": 0.9,
                    "evidence": "banner reads SPARTAN"}
        client = StubClient(handler)
        name, record = rederive_registry_name(
            cfg, man, client, ep, items, "2026 May Obstacle Race")
        assert (name, record) == (None, None)
        # exactly one verify call: the top candidate's. The
        # "Spartan" fallback was never tried.
        assert calls == ["2026 May Spartan Kids"], calls


def test_apply_gate_registry_match_no_token_reuses_name():
    with tempfile.TemporaryDirectory() as td:
        cfg, man, eid = _registry_case(Path(td), ["VOLUNTEER"] * 2)
        client = StubClient(lambda m, s, p: _verdict(
            match="2026 May Obstacle Race", mconf=0.9))
        assert apply_gate(man, cfg, client, [], eid) == "album_registry"
        ep = man.get_episode(eid)
        assert ep["album_name"] == "2026 May Obstacle Race", ep["album_name"]
        assert ep["name_basis"] == "generic", ep["name_basis"]
