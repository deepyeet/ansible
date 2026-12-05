"""Phase 2 step 4 - gates, registry match, naming (spec Section 12).

One text call per episode proposes a registry match / character /
name; CODE applies the outcome rules in order. Registry data:
album-registry-photos.csv harvested from the Pixel 1 Photos DB.
"""
from __future__ import annotations

import csv
import json
import re
from difflib import SequenceMatcher

from .config import Config
from .exemplars import GATE_ANALYSIS_CAP, exemplar_analyses, verify_exemplars
from .gemini_client import BudgetExceeded, EmptyResponse, GeminiClient, UnparseableOutput, with_retries
from .manifest import Manifest
from .naming import (BUCKET_NAME, is_ambiguous_name, is_bucket_name,
                     month_qualifier_for_items, name_stem,
                     normalize_signage_fragment, occasion_words_in,
                     qualify_name, strip_month_token, swap_name_stem)
from .sync import album_inventory

YEAR_PREFIX = re.compile(r"^\d{4}\s+")
# BUCKET_NAME / is_bucket_name live in naming.py (name policy)
# and are re-exported here: sync.py needs the same
# classification for the on-disk album inventory, and gates
# imports that inventory from sync.


def load_registry(cfg: Config) -> list[dict]:
    """The harvested registry is pipe-delimited, no header:
    album name | item count (from the Photos DB harvest)."""
    if not cfg.registry_csv.exists():
        return []
    out = []
    for line in cfg.registry_csv.read_text().splitlines():
        if "|" not in line:
            continue
        name, _, count = line.rpartition("|")
        out.append({"name": name.strip(),
                    "items": int(count) if count.strip().isdigit() else 0})
    return out


def registry_names_for_years(registry: list[dict], years: set[int]) -> list[str]:
    return [r["name"] for r in registry
            if not is_bucket_name(r["name"])
            and any(r["name"].startswith(str(y)) for y in years)]


def similar(a: str, b: str) -> float:
    return SequenceMatcher(None, a.lower(), b.lower()).ratio()


GATE_SYSTEM = """You judge one photo episode for a family's album library. Two jobs:

1. REGISTRY MATCH: does this episode belong to an existing album
   in the registry list provided? A match means this episode is
   the SAME SPECIFIC event or series as that album - not merely
   the same KIND of event. A birthday gathering is not a match
   for a named person's birthday album unless the description
   or exemplars identify THAT person; likewise a beach day is
   not a match for a named beach-trip album. When the episode
   could belong to several albums of the same type, it matches
   none of them. The same recurring place/event in a DIFFERENT
   year is NOT a match.

2. NOTABILITY: if there were no registry, would this family make
   this episode its own album? Judge the OCCASION, never the
   photo count - the item count is context, not a criterion.
   Notable: a trip or a stop on one, a destination outing, a
   celebration, a performance, a milestone - what albums in this
   library are made of ("Japan Trip"). Not notable: ordinary
   home routines, meals, practice sessions, errands, everyday
   kid moments, however many photos they produced ("kids ate
   dinner"). A tiny fragment of a bigger occasion is not itself
   notable.

Return JSON only:
{"registry_match": "<exact registry album name>" | null,
 "match_confidence": 0.0-1.0,
 "notability": "notable" | "routine",
 "notability_confidence": 0.0-1.0,
 "notability_reason": "<= 20 words",
 "proposed_name": "<album name WITHOUT the year prefix>",
 "name_basis": "signage" | "famous_landmark" | "generic",
 "generic_name": "<the same album named with NO specific place or occasion claims - generic activity words only; the fallback if the specific name cannot be evidenced>"}
proposed_name follows the family's style: short, plain
("Cherry Blossoms", "Monster Jam"), no filler words. A specific
place or occasion name is a factual claim: include one ONLY
when the photos themselves evidence it - readable signage
naming the place (basis "signage") or an unmistakable famous
landmark (basis "famous_landmark"). A generic lake, beach,
trail, or office scene does NOT identify a specific place or
occasion; for those use generic words (basis "generic").
Never coin insider terms or infer celebrations (a family
visiting an office is a visit, not an anniversary)."""


VERIFY_SYSTEM = """You verify one factual claim: that a photo
episode deserves the specific album name provided. Answer
evidenced=true ONLY if (a) readable text or signage IN the
images states the name (quote it in 'evidence'), or (b) the
images show the unmistakable famous landmark or venue itself
in frame. People at a generic lake, beach, office, or street
that could be anywhere do NOT evidence a specific name. An
inferred occasion (an anniversary, a celebration type) is
evidenced only by visible text stating it.
Return JSON only:
{"evidenced": true|false, "confidence": 0.0-1.0,
 "evidence": "<= 15 words, quoting the signage when relied on"}"""


# B46: the B44 S5a verify-selection policy lives in
# exemplars.py now (verify_exemplars), the one home for
# exemplar selection; this alias keeps the historical
# import path working.
_verify_exemplars = verify_exemplars


# ---- M2 (B46): gate-time episode brief aggregates --------
# The gate question used to carry only the write-once
# grouping brief (episode description + a few exemplar
# analyses). This block adds CODE-computed aggregates over
# the episode's CURRENT member labels at gate time: counts
# and spans no model wrote and nothing can hallucinate.
# Only fields actually present in the labels are aggregated
# - a mixed v1/v2 episode contributes per-field what exists
# and omits the rest (v1 prose is never coerced into v2
# fields). Deterministic: ranked lists sort by count desc,
# then value asc; the block is size-capped (see
# _AGGREGATE_BUDGET_CHARS) by shedding ranked tail entries.
# The block is payload material, so it re-keys gate
# questions prospectively; name-evidence rules and every
# outcome threshold are untouched.
_AGGREGATE_BUDGET_CHARS = 600
_AGG_TEXT_SAMPLES = 3
_AGG_TEXT_LEN = 60
_AGG_OBJECT_CAP = 5
_AGG_SCENE_CAP = 4


def _member_label(item) -> dict | None:
    raw = item["analysis_json"]
    if not raw:
        return None
    try:
        a = json.loads(raw)
    except ValueError:
        return None
    return a if isinstance(a, dict) else None


def _ranked(counts: dict, cap: int) -> list:
    return [[v, n] for v, n in sorted(
        counts.items(), key=lambda kv: (-kv[1], kv[0]))[:cap]]


def episode_aggregates(items: list) -> dict:
    """Aggregates over the member rows apply_gate already
    fetched (canonical order). See the M2 block comment."""
    agg: dict = {"member_count": len(items)}
    times = [i["capture_time"] for i in items if i["capture_time"]]
    if times:
        agg["span"] = [min(times), max(times)]
    texts: dict = {}
    objects: dict = {}
    scenes: dict = {}
    people: list = []
    for i in items:
        a = _member_label(i)
        if a is None:
            continue
        vt = a.get("visible_text")
        if isinstance(vt, str) and vt.strip():
            texts[vt.strip()] = texts.get(vt.strip(), 0) + 1
        objs = a.get("objects")
        if isinstance(objs, list):
            for o in objs:
                if isinstance(o, str) and o.strip():
                    objects[o.strip()] = objects.get(o.strip(), 0) + 1
        scene = a.get("scene")
        if isinstance(scene, dict):
            setting = scene.get("setting")
            if isinstance(setting, str) and setting.strip():
                scenes[setting.strip()] = scenes.get(setting.strip(), 0) + 1
        ppl = a.get("people")
        if isinstance(ppl, dict):
            c = ppl.get("count")
            if isinstance(c, bool):
                pass
            elif isinstance(c, int):
                people.append(c)
            elif isinstance(c, float) and c.is_integer():
                people.append(int(c))
    if texts:
        agg["visible_text_samples"] = [
            v[:_AGG_TEXT_LEN] for v, _n in _ranked(texts, _AGG_TEXT_SAMPLES)]
    if objects:
        agg["top_objects"] = _ranked(objects, _AGG_OBJECT_CAP)
    if scenes:
        agg["scene_settings"] = _ranked(scenes, _AGG_SCENE_CAP)
    if people:
        agg["people_count_range"] = [min(people), max(people)]
    # size discipline: shed ranked tail entries (objects,
    # then scenes, then text samples) until the block fits;
    # member_count / span / people range are never shed.
    while len(json.dumps(agg)) > _AGGREGATE_BUDGET_CHARS:
        if len(agg.get("top_objects", [])) > 1:
            agg["top_objects"].pop()
        elif len(agg.get("scene_settings", [])) > 1:
            agg["scene_settings"].pop()
        elif len(agg.get("visible_text_samples", [])) > 1:
            agg["visible_text_samples"].pop()
        else:
            # single entries still too long: hard-truncate
            # the sample strings rather than emit an
            # over-budget block
            agg["visible_text_samples"] = [
                s[:32] for s in agg.get("visible_text_samples", [])]
            agg["top_objects"] = [[v[:32], n]
                                  for v, n in agg.get("top_objects", [])]
            agg["scene_settings"] = [[v[:32], n] for v, n in
                                     agg.get("scene_settings", [])]
            break
    return agg


def manifest_registry(cfg: Config, man: Manifest,
                      years: set[int]) -> list[dict]:
    """Derived registry (B50 / plan §1.3): one entry per
    event-album name with a gated (album_new / album_registry)
    episode, year-scoped to the episode's years. Spans and
    counts come from the FOLDER inventory (album_inventory),
    not the episode rows: episode rows undercount when items
    are episode-less - the 639 fused Family Vacation items
    in '2026 Los Cabos' / '2026 Las Vegas' have episode_id
    NULL, so the episode rows sum to 485/297 while the folders
    hold 936/485 - and the folder is the truth. Deduplicated
    by name: the 15 '2026 Los Cabos' episode rows collapse to
    one entry. Buckets excluded. Entries are prompt-visible
    ONLY (reviewer correction): they never feed the code-side
    near-dup override, which bypasses model judgment and
    would auto-merge distinct same-year generic events.
    Order note: the registry is derived at gate time, so an
    episode gated earlier in the same run joins the registry
    for later episodes in that run - gate outcomes are
    order-dependent within a run (all_episodes() span order).
    That is inherent to a live registry, and correct: a later
    episode should see the album the run just created."""
    gated = {r["album_name"] for r in man.query(
        "SELECT DISTINCT album_name FROM episodes "
        "WHERE outcome IN ('album_new', 'album_registry') "
        "AND album_name IS NOT NULL")}
    out = []
    for name, inv in sorted(album_inventory(cfg, man).items()):
        if name not in gated or is_bucket_name(name):
            continue
        span_years = set()
        for s in (inv["span_start"], inv["span_end"]):
            if s:
                try:
                    span_years.add(int(str(s)[:4]))
                except ValueError:
                    pass
        if name[:4].isdigit():
            span_years.add(int(name[:4]))
        if not (span_years & years):
            continue
        out.append({"name": name, "span_start": inv["span_start"],
                    "span_end": inv["span_end"],
                    "items": inv["item_count"]})
    return out


def recurring_text_tokens(items: list, min_members: int = 3,
                          cap: int = 5) -> list[dict]:
    """Deterministic name-evidence tokens (B50 / plan §3.2.1,
    reviewer rework): visible_text strings appearing in at
    least `min_members` members' raw labels, ranked by count
    desc then value asc. Count-based, not the ≥50% agreement
    the planner first proposed - that contradicts the plan's
    own example ('Stepping Stones' certificate text in ≥3 of
    32 members, ~9%) and field coverage makes ≥50% nearly
    unreachable. Computed over raw labels, not the capped
    aggregate block (which sheds tail entries under its
    600-char budget). The gate payload already carries ranked
    visible_text_samples, so this fires only where the
    aggregate block shed the token - measure it on the pilot
    batch; drop it if it adds nothing there."""
    counts: dict = {}
    for i in items:
        a = _member_label(i)
        if a is None:
            continue
        vt = a.get("visible_text")
        if isinstance(vt, str) and vt.strip():
            counts[vt.strip()] = counts.get(vt.strip(), 0) + 1
    ranked = sorted(((v, n) for v, n in counts.items() if n >= min_members),
                    key=lambda kv: (-kv[1], kv[0]))[:cap]
    return [{"text": v, "members": n} for v, n in ranked]


def signage_name_candidates(items: list, min_members: int = 3,
                            cap: int = 3) -> list[dict]:
    """Fragment-level recurring signage tokens (B58): the
    exact-string counts in recurring_text_tokens miss the
    common case - the phase-1 label stores visible text as
    a comma-separated list, so "SPARTAN KIDS" appears as
    "SPARTAN KIDS" (5 members of ep 129) and inside
    "SPARTAN KIDS, START LINE, FINISH LINE" (2 more).
    Split each member's visible_text on commas, normalize
    each fragment, count MEMBERS per fragment (a member
    counts once even when the fragment appears in a
    multi-fragment string). Each candidate also carries its
    EXACT count - members whose whole visible text IS the
    fragment - and ranking is exact-first, then fragment
    count, then value: sponsor logos ("Athletic Brewing
    Co", "Protein Puck") recur as fragments inside long
    sponsor-board strings on many photos but are never a
    photo's whole visible text, while the event name is.
    Fragment-only ranking put "Spartan" (19) ahead of
    "Spartan Kids" (11) and capped the event name out -
    exact-first puts it first (5 exact vs 3). Only
    fragments in at least `min_members` members are
    candidates - event furniture ("START LINE",
    "FINISH LINE") sits on few photos; the verify call is
    the semantic backstop for anything that still slips
    through."""
    counts: dict = {}
    exact: dict = {}
    for i in items:
        a = _member_label(i)
        if a is None:
            continue
        vt = a.get("visible_text")
        if not isinstance(vt, str) or not vt.strip():
            continue
        whole = normalize_signage_fragment(vt.strip())
        seen = set()
        for frag in vt.split(","):
            norm = normalize_signage_fragment(frag)
            if norm:
                seen.add(norm)
        if whole and whole in seen:
            exact[whole] = exact.get(whole, 0) + 1
        for norm in seen:
            counts[norm] = counts.get(norm, 0) + 1
    ranked = sorted(
        ((v, n) for v, n in counts.items() if n >= min_members),
        key=lambda kv: (-exact.get(kv[0], 0), -kv[1], kv[0]))[:cap]
    return [{"text": v, "members": n, "exact_members": exact.get(v, 0)}
            for v, n in ranked]


def rederive_registry_name(cfg: Config, man: Manifest, client: GeminiClient,
                           ep, items: list, match: str,
                           proposed_full: str | None = None,
                           verify_record: dict | None = None):
    """Re-derive a registry-matched album's name from current
    signage evidence (B58). The bug: grouping named ep 98
    "Obstacle Race" once from a few exemplars; the SPARTAN
    KIDS banner evidence only surfaced later in re-analysis
    labels; the re-gate then asked only "does ep 129 match
    an existing album?", correctly said yes, and the
    registry path reused the folder name - it never re-asked
    what the event is called. Two paths, in order:

    1. VERDICT path (primary, zero extra calls): the gate
       verdict itself already proposed a specific name for
       this episode, and the proposed-name verification
       (B27, run before the outcome rules) confirmed it
       against the exemplar images. Use its stem in the
       matched name's year+month format. This is what
       fires for ep 129: the verdict proposed "Spartan
       Kids", verified, so the re-derived name is "2026 May
       Spartan Kids".
    2. FRAGMENT path (fallback): when the verdict proposes
       generic, the top recurring signage fragments are
       tried in rank order as candidate specific names,
       each verified with the B27 verify call. The first
       verified candidate wins; an INCONCLUSIVE verify
       (exception, not a judged negative) STOPS the loop
       and returns nothing - unknown is not disproof, and
       falling through to a weaker candidate on an unknown
       would spend the evidence on the wrong name. The next
       re-gate re-asks (failed verifies are not journaled).

    The matched name's year+month format is preserved
    (swap_name_stem) - the month is the existing name's
    format, not a qualifier, so a specific stem keeps it
    ("2026 May Spartan Kids"). Returns
    (rederived_full_name_or_None, verify_record). The match
    itself still holds (same event); only the name is
    re-derived. Nothing verifies -> (None, None) and the
    caller reuses the matched name as today. The verify
    calls are journaled, so a replayed gate verdict re-runs
    this at zero cost."""
    matched_stem = name_stem(match)
    if (proposed_full and verify_record
            and verify_record.get("evidenced")):
        vstem = name_stem(proposed_full)
        if vstem and vstem.lower() != matched_stem.lower():
            full = swap_name_stem(match, vstem)
            if full is not None:
                return full, {
                    "claimed_name": full, "evidenced": True,
                    "evidence": verify_record.get("evidence", ""),
                    "source": "verdict_proposed_name",
                    "verdict_claimed_name": proposed_full}
    for cand in signage_name_candidates(items):
        stem = cand["text"]
        # a generic stem cannot be a specific name by
        # definition - "Kids" alone is not an event name
        if is_ambiguous_name(f"2000 {stem}"):
            continue
        # the matched name's own stem: nothing to re-derive
        if stem.lower() == matched_stem.lower():
            continue
        full = swap_name_stem(match, stem)
        if full is None:
            continue
        ok, evidence, inconclusive = verify_specific_name(
            cfg, man, client, ep, items, full)
        record = {"claimed_name": full, "evidenced": ok,
                  "evidence": evidence,
                  "signage_token": cand["text"],
                  "signage_members": cand["members"]}
        if inconclusive:
            record["inconclusive"] = True
        if ok:
            return full, record
        if inconclusive:
            # unknown, not disproof: stop here, keep the
            # matched name; the next re-gate re-asks
            return None, None
    return None, None


def regate_episode(man: Manifest, episode_id: int) -> dict:
    """Re-gate chain, step 1 (B52 / plan §3.3): return a gated
    (album_new / album_registry) episode to 'pending' so the
    gate re-judges it against current evidence (new labels
    from re-analysis, the derived registry, the month
    qualifier). The episode's album_name is KEPT - it records
    the current folder name, and the gate overwrites it with
    the re-judged name. Old gate/name_verify decisions are
    NOT purged: the journal re-asks changed questions
    naturally (a new payload key means a fresh call) and
    replays unchanged ones, which is correct. Only gated
    episodes can be re-gated; a pending episode is already
    there, and month_bucket/merged episodes have no album to
    re-judge."""
    ep = man.get_episode(episode_id)
    if ep is None:
        raise ValueError(f"no episode {episode_id}")
    if ep["outcome"] == "pending":
        return {"regated": False, "episode_id": episode_id,
                "reason": "already pending"}
    if ep["outcome"] not in ("album_new", "album_registry"):
        return {"regated": False, "episode_id": episode_id,
                "reason": f"outcome {ep['outcome']} cannot be re-gated"}
    run_id = man.start_run("regate", {"episode_id": episode_id,
                                      "album_name": ep["album_name"]})
    man.update_episode(episode_id, outcome="pending")
    man.finish_run(run_id, f"re-gated {ep['album_name'] or episode_id}")
    return {"regated": True, "episode_id": episode_id,
            "album_name": ep["album_name"]}


def find_overlap(ep, proposed_name: str | None,
                 inventory: dict) -> dict | None:
    """Span-containment check against the on-disk album inventory
    (B49): does this episode's span sit entirely inside an
    existing event album's span? A contained span means the new
    album would run parallel to an older album covering the same
    days - the Jul 2026 split, where '2026 Los Cabos' /
    '2026 Las Vegas' were minted next to the existing '2026
    Family Vacation'. This is a review flag only, never an
    auto-merge: granularity is the user's call, and same-day
    containment can be coincidence (two events, one day). The
    episode's own name is excluded: a proposed name equal to an
    existing album is a registry match, handled upstream.
    inventory is album_inventory() output merged with the
    external inventory (B51); pure function, no manifest
    access, so it is unit-testable without a run. The
    returned dict carries the containing album's "source"
    ("4_Sorted" or "external") so the caller can mark
    external flags distinctly."""
    s, e = ep["span_start"], ep["span_end"]
    if not s or not e:
        return None
    for album, inv in inventory.items():
        if album == proposed_name:
            continue
        # B51: buckets are dumping grounds, not albums - a
        # span inside '2026 Snaps' (Jan-May) or a month
        # bucket says nothing about a parallel event album.
        # The 4_Sorted side already excludes them
        # (album_inventory is event-folders only); the
        # external side carries every Tier 1 folder, so the
        # skip has to live here. Pilot evidence: Park Outing
        # flagged against external '2026 Snaps' only because
        # April sits inside its four-month span.
        if is_bucket_name(album):
            continue
        if (inv["span_start"] and inv["span_end"]
                and inv["span_start"] <= s and e <= inv["span_end"]):
            return {"album": album, "span_start": inv["span_start"],
                    "span_end": inv["span_end"],
                    "source": inv.get("source", "4_Sorted")}
    return None


def verify_specific_name(cfg: Config, man: Manifest, client: GeminiClient,
                         ep, items: list, name: str) -> tuple[bool, str]:
    """Image-evidence check for a specific album name (B27).
    Any failure - API, parse, low confidence - returns NOT
    evidenced: a naming check must never kill a gate run,
    and unverified is always the safe answer."""
    from .gemini_client import coerce_float
    from .journal import call_extra, decision_key, image_extra, prompt_hash
    chosen = verify_exemplars(items)
    text = json.dumps({"claimed_name": name,
                       "episode_description": ep["description"]})
    # B32: a completed verification is journaled like every
    # other paid verdict; a FAILED one (API, parse) is not -
    # failure is not disproof, and journaling it as such
    # would make a transient outage a permanent verdict.
    # The failed call still resolves this gate safely to
    # "not evidenced", exactly as before.
    key = decision_key("name_verify", cfg.phase1_model_flash, VERIFY_SYSTEM,
                       {"text": text, "images": [i["md5"] for i in chosen]},
                       extra={**image_extra(cfg),
                              **call_extra(cfg, "judgment")})
    row = man.get_decision(key)
    if row is not None:
        data = json.loads(row["result_json"])
        ok = bool(data.get("evidenced")) and \
            coerce_float(data.get("confidence"), 0.0) >= 0.7
        return ok, str(data.get("evidence") or ""), False
    parts = [{"text": text}]
    for i in chosen:
        d = {"image_md5": i["md5"]}
        if cfg.media_res_exemplar:
            d["media_resolution"] = cfg.media_res_exemplar
        parts.append(d)
    from .usage import usage_context
    try:
        with usage_context(stage="name_verify",
                           subject=f"episode {ep['episode_id']}: {name}",
                           decision_key=key):
            res = with_retries(lambda: client.generate_json(
                cfg.phase1_model_flash, VERIFY_SYSTEM, parts,
                thinking_level=cfg.thinking_judgment,
                service_tier=cfg.service_tier))
    except (UnparseableOutput, EmptyResponse):
        # a semantic failure of THIS question: inconclusive,
        # resolved safely to "not evidenced" as designed -
        # but the caller records it as inconclusive, never
        # as a judged negative (B35 sweep, F-9 provenance)
        return False, "", True
    except Exception as e:
        # Two classes PROPAGATE instead of degrading the
        # name (B35 sweep): our own BudgetExceeded (the
        # spend cap is a control signal, not an API
        # failure), and fail-fast API errors - an integer
        # 4xx code other than 429, the codebase's duck-typed
        # convention (a 402's account is dead; converting
        # it into a permanently degraded album name would
        # commit an outage as if it were a judgment).
        # Everything else - exhausted transport retries,
        # arbitrary client errors - keeps the pinned
        # behavior: a failed verify is safe, not fatal, and
        # lands as inconclusive.
        code = getattr(e, "code", None)
        if isinstance(e, BudgetExceeded) or (
                isinstance(code, int) and 400 <= code < 500
                and code != 429):
            raise
        return False, "", True
    man.record_decision(key, "name_verify",
                        f"episode {ep['episode_id']}: {name}", res.data,
                        model=cfg.phase1_model_flash,
                        prompt_hash=prompt_hash(VERIFY_SYSTEM),
                        tokens_in=res.tokens_in, tokens_out=res.tokens_out,
                        tokens_thoughts=res.thoughts)
    ok = bool(res.data.get("evidenced")) and \
        coerce_float(res.data.get("confidence"), 0.0) >= 0.7
    return ok, str(res.data.get("evidence") or ""), False


def apply_gate(man: Manifest, cfg: Config, client: GeminiClient,
               registry: list[dict], episode_id: int) -> str:
    ep = man.get_episode(episode_id)
    # canonical order (B32): the gate payload is journal key
    # material; an unordered item slice would hash the same
    # question differently run to run
    items = man.query("SELECT * FROM items WHERE episode_id = ? "
                      "ORDER BY capture_time, md5", (episode_id,))
    if not items:
        return "empty"
    years = {int(i["capture_time"][:4]) for i in items if i["capture_time"]}
    names = registry_names_for_years(registry, years)
    # B50 manifest-derived registry (plan §1.3): the CSV is a
    # stale harvest - it lacks the 4_Sorted-only school albums
    # - so the manifest's own gated albums join the names the
    # model sees, with spans attached. Prompt-visible ONLY:
    # derived entries never feed the code-side near-dup
    # override below (reviewer correction).
    derived = manifest_registry(cfg, man, years)
    derived_names = [d["name"] for d in derived]
    # B50 registry provenance (plan §1.3): record the harvest
    # so a stale registry is visible in the report instead of
    # silent. The CSV carries no harvest date; its mtime is
    # the best provenance available.
    import os as _os
    _csv_mtime = None
    if cfg.registry_csv.exists():
        _csv_mtime = _os.path.getmtime(cfg.registry_csv)
    _prov = json.dumps({"csv_rows": len(registry),
                        "csv_mtime": _csv_mtime,
                        "derived_count": len(derived)})
    if man.get_meta("registry_provenance") != _prov:
        man.set_meta("registry_provenance", _prov)
    # B46: exemplar selection lives in exemplars.py - the
    # episode's CURRENT first-5 members with a non-empty
    # analysis (the historical truthiness filter and cap,
    # sourced from membership at call time).
    exemplar_text = exemplar_analyses(man, episode_id,
                                      GATE_ANALYSIS_CAP, nonempty=True)
    # B50 recurring visible-text tokens (plan §3.2.1): the
    # count-based rework over raw labels. Only in the payload
    # when non-empty.
    recurring = recurring_text_tokens(items)
    payload = {
        "episode_description": ep["description"],
        "span": [ep["span_start"], ep["span_end"]],
        "item_count": len(items),
        # M2 (B46): code-computed aggregates over the current
        # member labels - additional context only; no outcome
        # rule reads it. Re-keys gate questions prospectively.
        "episode_aggregates": episode_aggregates(items),
        "exemplar_analyses": exemplar_text,
        "registry_names_for_year": sorted(set(names) | set(derived_names)),
        "existing_albums": derived}
    if recurring:
        payload["recurring_visible_text"] = recurring
    parts = [{"text": json.dumps(payload)}]
    from .journal import call_extra, decision_key, prompt_hash
    # The key covers the payload - which already contains
    # registry_names_for_year, the exact name list the model
    # sees. An earlier form also hashed the whole registry
    # FILE: bytes the model never sees (per-album counts,
    # other years' albums), so any registry re-harvest
    # re-keyed and re-bought every gate on a byte-identical
    # question. Measured bank exposure when removed: zero
    # gate rows in either manifest (production gates predate
    # the journal), so nothing banked was orphaned.
    gate_key = decision_key("gate", cfg.phase1_model_flash, GATE_SYSTEM,
                            payload, extra=call_extra(cfg, "judgment"))
    # B35: the journal is consulted FIRST, like every other
    # stage. Until now apply_gate always bought a fresh
    # verdict and recorded it only in the final transaction
    # (replace=True) - a crash between the paid call and the
    # commit lost the verdict and the next run bought it
    # again. Now a stored verdict replays through the same
    # deterministic outcome rules at zero cost.
    fresh = None
    row = man.get_decision(gate_key)
    if row is not None:
        stored = json.loads(row["result_json"])
        g = stored.get("verdict", stored)
    else:
        from .usage import usage_context
        with usage_context(stage="gate", subject=f"episode {episode_id}",
                           decision_key=gate_key):
            fresh = with_retries(lambda: client.generate_json(
                cfg.phase1_model_flash, GATE_SYSTEM, parts,
                thinking_level=cfg.thinking_judgment,
                service_tier=cfg.service_tier))
        g = fresh.data
        # recorded the moment it is bought, in its own
        # commit - outcome application below cannot lose it
        man.record_decision(
            gate_key, "gate", f"episode {episode_id}", {"verdict": g},
            model=cfg.phase1_model_flash,
            prompt_hash=prompt_hash(GATE_SYSTEM),
            tokens_in=fresh.tokens_in, tokens_out=fresh.tokens_out,
            tokens_thoughts=fresh.thoughts)

    from .gemini_client import coerce_float
    match = g.get("registry_match")
    conf = coerce_float(g.get("match_confidence"), 0.0)
    if match and is_bucket_name(match):
        match, conf = None, 0.0     # buckets are never matches, whatever the model says
    # B50: the model's registry match may name a DERIVED
    # album (manifest, not CSV) - accept it. The code-side
    # near-dup override below stays CSV-only (reviewer
    # correction): derived entries never bypass model
    # judgment.
    all_names = ({r["name"] for r in registry
                  if not is_bucket_name(r["name"])}
                 | set(derived_names))
    # code-side name safety: exact registry hit the call missed,
    # or a near-dup of a registry name, resolves to the registry
    # name. SCOPED TO THE EPISODE'S OWN YEARS (F1): the year is
    # ~1 char in 20, so an unscoped near-dup check scores a
    # PRIOR year's same-name album at 0.91-0.95 - above the
    # override threshold - and files a recurring event (Cherry
    # Blossoms, Easter, Monster Jam) into last year's album.
    year_names = [n for n in names]
    # B50 month qualifier (plan §3.1, user decision: format
    # '2026 June X'); B55 ambiguity gate: the qualifier
    # applies ONLY to ambiguous names (qualify_name checks
    # is_ambiguous_name) - a specific name is returned
    # unchanged, however good the month. The month comes
    # from the members' reliable (filename/EXIF) times only -
    # mtime/low times are excluded by month_qualifier.
    month = month_qualifier_for_items(items)

    def full_name(raw: str) -> str | None:
        """Sanitize a model-proposed name into 'YYYY <name>' form
        (F2 path safety, year-prefix handling, sentence-length
        rejection - a 'name' over 70 chars is a description the
        model returned instead of a name, seen live 2026-10-15).
        B50: the month qualifier is inserted after the year
        prefix - but the qualifier must never push a name over
        the 70-char cap into a bucket, so a qualified name
        over the cap falls back to the unqualified name."""
        raw = (raw or "").strip()
        if not raw or "/" in raw or "\\" in raw or raw in (".", ".."):
            return None
        if not years:
            return None
        y = min(years)
        if raw.startswith(f"{y} "):
            raw = raw[len(str(y)) + 1:]
        full = f"{y} {raw}"
        if len(full) > 70:
            return None
        qualified = qualify_name(full, month)
        return qualified if len(qualified) <= 70 else full

    proposed_full = full_name(g.get("proposed_name") or "")
    if proposed_full:
        # B50: strip the month token before near-dup
        # comparison - month-qualifying drops similarity to
        # an unqualified stored name to ~0.87-0.89, just under
        # the 0.9 threshold, silently weakening the anchor
        # bridge. CSV names only (derived entries never feed
        # the override).
        stripped = strip_month_token(proposed_full)
        for rn in year_names:
            if rn.lower() == stripped.lower():
                match, conf = rn, max(conf, 0.95)
            elif similar(rn, stripped) > 0.9:
                match, conf = rn, max(conf, 0.9)


    # Outcome rules (code, in order). There is NO item-count
    # criterion: notability is the model's judgment of the
    # occasion (Decision 5, superseded 2026-10-15 - "2026 kids
    # ate dinner" is not an album at any count; "2026 Japan
    # Trip" is one at 40 photos).
    notability = g.get("notability")
    nconf = coerce_float(g.get("notability_confidence"), 0.0)
    reason = g.get("notability_reason") or ""

    # B27 naming evidence policy: a specific name is a
    # factual claim about THIS episode. With a declared basis
    # (signage / famous landmark) it must VERIFY against the
    # exemplar images before it may be used; unverified, the
    # episode keeps its album under the generic fallback
    # name. (A name denylist was tried and rejected by the
    # user the same day: places are not wrong in themselves
    # and a blacklist does not scale - evidence is the fix.)
    from .naming import coerce_basis
    basis = coerce_basis(g.get("name_basis"))
    verify_record = None
    # B50 occasion verification (plan §3.2.2): the verify call
    # already covered occasions in its prompt ("an inferred
    # occasion is evidenced only by visible text stating
    # it"), but it only RAN when basis != generic. A name
    # carrying an occasion word is an occasion claim whatever
    # the basis, so the call runs for those too - same call
    # shape, same journaling, same 0.7 threshold, same
    # fail-to-generic rule.
    needs_verify = (basis != "generic"
                    or bool(occasion_words_in(proposed_full or "")))
    if proposed_full and needs_verify:
        ok, _evidence, _inconclusive = verify_specific_name(
            cfg, man, client, ep, items, proposed_full)
        verify_record = {"claimed_name": proposed_full, "evidenced": ok,
                         "evidence": _evidence}
        if _inconclusive:
            verify_record["inconclusive"] = True
        if not ok:
            generic_full = full_name(g.get("generic_name") or "")
            reason = (f"{reason} [specific name '{proposed_full}' not "
                      f"evidenced in photos; "
                      f"{'generic name used' if generic_full else 'no generic fallback'}]").strip()
            proposed_full = generic_full
            basis = "generic"
    registry_verify_record = None
    if match and match in all_names and conf >= cfg.gate_registry_floor:
        outcome = "album_registry"
        # B58: re-derive the name from current signage
        # evidence before reusing the matched folder's name -
        # the match says same event, it does not say the old
        # name is the best name for it.
        rederived, registry_verify_record = rederive_registry_name(
            cfg, man, client, ep, items, match,
            proposed_full=proposed_full, verify_record=verify_record)
        album_name = rederived or match
        fields = dict(outcome="album_registry", album_name=album_name,
                      gate_character="registry", notability_reason=reason,
                      name_basis="signage" if rederived else basis)
        if rederived:
            if registry_verify_record.get("source") == \
                    "verdict_proposed_name":
                how = "the verdict's verified specific name"
            else:
                how = ("signage "
                       f"'{registry_verify_record['signage_token']}'")
            fields["notability_reason"] = (
                f"{reason} [registry name re-derived from {how}: "
                f"'{match}' -> '{rederived}']").strip()
    elif (notability == "notable" and nconf >= cfg.gate_notability_floor
            and len(items) >= cfg.gate_fragment_max_items
            and proposed_full):
        outcome = "album_new"
        fields = dict(outcome="album_new", album_name=proposed_full,
                      gate_character="notable", notability_reason=reason,
                      name_basis=basis)
    elif notability == "notable" and (nconf >= cfg.gate_borderline_floor
                                      or not proposed_full):
        # gray zone: month bucket, but flagged in the report as a
        # possible album for human promotion
        outcome = "month_bucket"
        fields = dict(outcome="month_bucket", gate_character="borderline",
                      notability_reason=reason, name_basis=basis)
    else:
        outcome = "month_bucket"
        fields = dict(outcome="month_bucket", gate_character="routine",
                      notability_reason=reason, name_basis=basis)
    # B52 placed-album guard (re-gate chain): a re-gated
    # episode's items are already placed in an event folder,
    # so a month_bucket outcome would orphan them - the album
    # exists on disk and the gate cannot demote it to a
    # bucket. Keep the album under the proposed name, or the
    # episode's current name when there is no proposal. Fresh
    # pending episodes have no placed items, so this only
    # fires on re-gates.
    if outcome == "month_bucket" and any(
            i["status"] == "placed" for i in items):
        keep = proposed_full or ep["album_name"]
        if keep:
            outcome = "album_new"
            fields = dict(
                outcome="album_new", album_name=keep,
                gate_character="notable",
                notability_reason=(
                    f"{reason} [placed album kept: re-gate cannot "
                    f"demote a placed album to a bucket]").strip(),
                name_basis=basis)
    if outcome == "album_new":
        # B49 overlap backstop: a new album whose span is fully
        # contained in an existing album's span runs parallel to
        # it. Do NOT auto-merge - granularity is the user's call -
        # but flag it in the reason so the report surfaces it for
        # human review. The check is deterministic code over the
        # current inventory, so a journaled verdict replayed on a
        # later run re-checks against the inventory as it stands.
        # B51: the inventory is the 4_Sorted inventory merged
        # with the external (/mnt/photos) inventory - an
        # external hit is flagged the same way, marked
        # 'external album', and never a registry match.
        from .external import external_inventory
        from .sync import top_folder
        from pathlib import Path as _Path
        merged = {**external_inventory(man), **album_inventory(cfg, man)}
        # B52: the episode's own folder is in the inventory
        # with the episode's own span - a re-gate would
        # otherwise flag overlap with itself. The exact-name
        # exclusion in find_overlap cannot catch it: the
        # carried name is month-qualified ('2026 May School
        # Event' vs folder '2026 School Event') or renamed
        # ('2026 June Last Day of School' vs '2026 School
        # Milestone'). Exclude by identity, not name: the
        # folders the episode's placed items actually live
        # in (covers the second re-gate too, where the
        # episode row already carries the new name but the
        # folder rename has not run yet), plus the claimed
        # album name for the not-yet-placed case. A fresh
        # pending episode has neither, so this is a no-op
        # there.
        for _f in {top_folder(cfg, _Path(i["final_path"]))
                   for i in items
                   if i["status"] == "placed" and i["final_path"]}:
            if _f:
                merged.pop(_f, None)
        merged.pop(ep["album_name"], None)
        # the name the episode will carry - proposed_full on
        # the normal path, the kept current name on the
        # placed-guard path (proposed_full may be None there)
        overlap = find_overlap(ep, fields.get("album_name"), merged)
        if overlap is not None:
            where = ("external album" if overlap.get("source") == "external"
                     else "album")
            flag = (f"[possible overlap with {where} '{overlap['album']}' "
                    f"{overlap['span_start']} .. {overlap['span_end']}]")
            fields["notability_reason"] = (
                f"{fields.get('notability_reason') or ''} {flag}").strip()
    # The outcome lands on the episode (the persisted skip
    # mechanism, as before); a fresh verdict's journal row
    # is then enriched in the same transaction with the
    # outcome and name-verification provenance (B35 - the
    # row was already written when the verdict was bought,
    # so this fold-in is bookkeeping, never a second call).
    with man.transaction():
        man.update_episode(episode_id, **fields)
        if fresh is not None:
            enrichment = {"verdict": g, "outcome": outcome,
                          "name_verification": verify_record}
            if registry_verify_record is not None:
                enrichment["registry_name_verification"] = \
                    registry_verify_record
            man.update_decision_result(gate_key, enrichment)
    return outcome
