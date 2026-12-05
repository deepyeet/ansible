"""B49: gates overlap backstop - a pending episode whose span is
fully contained in an existing event album's span gets flagged
in notability_reason (and surfaced in the report) instead of
silently minting a parallel album. Never an auto-merge:
granularity stays the user's call."""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from album_sorter.config import Config
from album_sorter.gates import apply_gate, find_overlap
from album_sorter.gemini_client import StubClient
from album_sorter.manifest import Manifest
from album_sorter.report import write_report


def _inv(span):
    return {"2026 Los Cabos": {"span_start": span[0], "span_end": span[1],
                               "item_count": 100}}


def _ep(span):
    return {"span_start": span[0], "span_end": span[1]}


def test_find_overlap_skips_bucket_albums():
    # a bucket's span swallows whole months - containment
    # against '2026 Snaps' or a month folder says nothing
    # about a parallel event album (pilot: Park Outing
    # flagged against external '2026 Snaps' only because
    # April sits inside its four-month span)
    ep = _ep(("2026-04-05T12:00:00", "2026-04-05T13:00:00"))
    inv = {"2026 Snaps": {"span_start": "2026-01-05T19:04:03",
                          "span_end": "2026-05-16T03:58:35",
                          "item_count": 834, "source": "external"},
           "2026 April": {"span_start": "2026-04-01T00:00:00",
                          "span_end": "2026-04-30T23:59:59",
                          "item_count": 93, "source": "4_Sorted"}}
    assert find_overlap(ep, "2026 Park Outing", inv) is None
    # ...and a real event album still flags when it contains
    inv["2026 Los Cabos"] = {"span_start": "2026-04-01T00:00:00",
                             "span_end": "2026-04-30T23:59:59",
                             "item_count": 10, "source": "4_Sorted"}
    out = find_overlap(ep, "2026 Park Outing", inv)
    assert out and out["album"] == "2026 Los Cabos"


def test_find_overlap_contained_fires():
    out = find_overlap(_ep(("2026-07-19T10:00:00", "2026-07-26T10:00:00")),
                       "2026 Beach Days",
                       _inv(("2026-07-17T22:31:32", "2026-07-29T23:31:33")))
    assert out == {"album": "2026 Los Cabos",
                   "span_start": "2026-07-17T22:31:32",
                   "span_end": "2026-07-29T23:31:33",
                   "source": "4_Sorted"}


def test_find_overlap_disjoint_misses():
    assert find_overlap(_ep(("2026-08-01T10:00:00", "2026-08-02T10:00:00")),
                        "2026 Beach Days",
                        _inv(("2026-07-17T22:31:32", "2026-07-29T23:31:33"))) is None


def test_find_overlap_same_day_noncontained_misses():
    # a different event the same evening: outside the album's
    # span, so containment does not fire - only full containment
    # flags, never mere overlap
    assert find_overlap(_ep(("2026-07-25T19:00:00", "2026-07-25T20:00:00")),
                        "2026 Evening Walk",
                        _inv(("2026-07-25T09:00:00", "2026-07-25T18:00:00"))) is None


def test_find_overlap_own_name_excluded():
    # proposed name equal to the existing album is a registry
    # match, handled upstream - never an overlap flag
    assert find_overlap(_ep(("2026-07-19T10:00:00", "2026-07-26T10:00:00")),
                        "2026 Los Cabos",
                        _inv(("2026-07-17T22:31:32", "2026-07-29T23:31:33"))) is None


def test_find_overlap_no_span_misses():
    assert find_overlap({"span_start": None, "span_end": None},
                        "2026 Beach Days",
                        _inv(("2026-07-17T22:31:32", "2026-07-29T23:31:33"))) is None


def _gate_setup(tmp: Path, ep_start: str, ep_end: str):
    cfg = Config(done_dir=tmp / "done", sorted_dir=tmp / "sorted",
                 work_dir=tmp / "work")
    cfg.sorted_dir.mkdir(parents=True)
    man = Manifest(cfg.manifest_path)
    # the existing album, on disk in the manifest's eyes: placed
    # rows spanning Jul 17-26 (the fused Los Cabos album)
    for name, ct in (("PXL_20260717_223157081.jpg", "2026-07-17T22:31:57"),
                     ("PXL_20260726_233745351.jpg", "2026-07-26T23:37:45")):
        p = cfg.sorted_dir / "2026 Los Cabos" / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"x")
        man.upsert_item(md5=name, done_name=name, status="placed",
                        final_path=str(p), category="PHOTO",
                        capture_time=ct)
    eid = man.create_episode("beach days", [])
    # >= gate_fragment_max_items (5) members, or the notable
    # verdict degrades to a borderline month bucket
    for i in range(6):
        ct = ep_start if i < 5 else ep_end
        man.upsert_item(md5=f"n{i}", done_name=f"n{i}.jpg", status="grouped",
                        category="PHOTO", capture_time=ct, episode_id=eid)
    man.recompute_episode_span(eid)
    return cfg, man, eid


def _gate_json():
    return {"registry_match": None, "match_confidence": 0.0,
            "notability": "notable", "notability_confidence": 0.9,
            "notability_reason": "a beach trip",
            "proposed_name": "Beach Days"}


def test_gate_flags_contained_new_album_and_report_surfaces_it():
    with tempfile.TemporaryDirectory() as td:
        cfg, man, eid = _gate_setup(
            Path(td), "2026-07-19T10:00:00", "2026-07-21T10:00:00")
        client = StubClient(lambda model, system, parts: _gate_json())
        outcome = apply_gate(man, cfg, client, [], eid)
        ep = man.get_episode(eid)
        assert outcome == "album_new", ep["notability_reason"]
        # B50: the proposed name is month-qualified (July span)
        assert ep["album_name"] == "2026 July Beach Days"
        assert "possible overlap with album '2026 Los Cabos'" in ep["notability_reason"]
        assert "2026-07-17T22:31:57 .. 2026-07-26T23:37:45" in ep["notability_reason"]
        text = (write_report(cfg, man, Path(td) / "r.md")).read_text()
        assert "## Possible overlaps with existing albums" in text
        assert "2026 July Beach Days" in text


def test_gate_no_flag_for_disjoint_album():
    with tempfile.TemporaryDirectory() as td:
        cfg, man, eid = _gate_setup(
            Path(td), "2026-08-01T10:00:00", "2026-08-02T10:00:00")
        client = StubClient(lambda model, system, parts: _gate_json())
        outcome = apply_gate(man, cfg, client, [], eid)
        ep = man.get_episode(eid)
        assert outcome == "album_new"
        assert "possible overlap" not in (ep["notability_reason"] or "")
        text = (write_report(cfg, man, Path(td) / "r.md")).read_text()
        assert "Possible overlaps" not in text


def test_gate_no_flag_for_month_bucket_outcome():
    # the flag rides only on album_new: a routine episode that
    # lands in a month bucket carries no overlap note
    with tempfile.TemporaryDirectory() as td:
        cfg, man, eid = _gate_setup(
            Path(td), "2026-07-19T10:00:00", "2026-07-21T10:00:00")
        verdict = _gate_json()
        verdict["notability"] = "routine"
        verdict["notability_confidence"] = 0.95
        client = StubClient(lambda model, system, parts: verdict)
        outcome = apply_gate(man, cfg, client, [], eid)
        ep = man.get_episode(eid)
        assert outcome == "month_bucket"
        assert "possible overlap" not in (ep["notability_reason"] or "")
