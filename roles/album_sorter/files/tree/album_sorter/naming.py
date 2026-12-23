"""Album-name evidence policy (B27, redesigned 2026-10-16).

The failure: model narration asserted specific names -
'Rattlesnake Lake' (never been there), 'Metaversary' (an
office visit, not an anniversary) - and they became folder
names unchecked.

A denylist of disputed names was built first and REJECTED
by the user the same day, correctly: a place name is not
wrong in itself (they may visit Rattlesnake Lake for real
next year), a blacklist does not scale, and it confuses
'wrong for that episode' with 'forbidden forever'.

The scalable principle: a specific name is a factual
claim about THIS episode, and claims need evidence from
the photos themselves. So the gate proposes two names -
a specific one (only with a declared basis: signage read
in the photos, or an unmistakable famous landmark) and a
generic fallback - and code VERIFIES the specific one
against the episode's exemplar images with a dedicated
call before it may be used. Unverified specifics fall
back to the generic name; the episode still gets its
album, just under a name that makes no false claim. The
basis is stored on the episode and specific names are
listed in the report for one-glance human review.
"""
from __future__ import annotations

import re

BASES = ("signage", "famous_landmark", "generic")


def coerce_basis(value) -> str:
    b = str(value or "generic").strip().lower()
    return b if b in BASES else "generic"


MONTHS = ("January", "February", "March", "April", "May", "June", "July",
          "August", "September", "October", "November", "December")
_MONTH_NUM = {name: i + 1 for i, name in enumerate(MONTHS)}
_MONTH_AFTER_YEAR = re.compile(
    r"^(\d{4}) (" + "|".join(MONTHS) + r")"
    r"(-(" + "|".join(MONTHS) + r"))? (.*)$")


def month_qualifier(times) -> str | None:
    """Month (or month range) for an episode, from its members'
    (capture_time ISO, time_confidence) pairs. B50 / plan §3.1:
    the month comes from filename/EXIF-sourced times ONLY -
    'low' (mtime) times are excluded, because a month taken
    from a low-confidence span can be wrong at a month
    boundary (backfilled times show UTC/local ambiguity, e.g.
    Sushi Dinner 04:00-06:04). Returns 'June', 'June-July',
    or None when no member has a reliable time (e.g. Park
    Outing, all 23 items mtime/low) or no times at all."""
    months = set()
    for iso, conf in times:
        if not iso or conf == "low":
            continue
        try:
            months.add(int(str(iso)[5:7]))
        except (ValueError, IndexError):
            continue
    if not months:
        return None
    if len(months) == 1:
        return MONTHS[next(iter(months)) - 1]
    lo, hi = min(months), max(months)
    return f"{MONTHS[lo - 1]}-{MONTHS[hi - 1]}"


def month_qualifier_for_items(items) -> str | None:
    """month_qualifier over manifest item rows (capture_time /
    time_confidence columns)."""
    return month_qualifier([(i["capture_time"], i["time_confidence"])
                            for i in items])


def qualify_name(full_name: str, month: str | None) -> str:
    """Insert a month qualifier after the year prefix:
    '2026 School Milestone' + 'June' -> '2026 June School
    Milestone'. Idempotent: a name that already carries a
    month (or range) right after the year is returned
    unchanged. B55: the qualifier applies ONLY to ambiguous
    names (is_ambiguous_name) - a specific name ('2026 Las
    Vegas', '2026 First Day of Preschool', "2026 Henry's
    Birthday") is returned unchanged, however good the
    month: the year already disambiguates a once-a-year
    named place or occasion, and qualifying it is noise.
    Pure string work; the 70-char cap is the caller's job
    (gates.full_name falls back to the unqualified name;
    the backfill driver skips)."""
    if not month:
        return full_name
    m = _MONTH_AFTER_YEAR.match(full_name)
    if m:
        return full_name
    if not is_ambiguous_name(full_name):
        return full_name
    head, _, rest = full_name.partition(" ")
    if not head.isdigit() or len(head) != 4 or not rest:
        return full_name
    return f"{head} {month} {rest}"


# Ambiguity gate for month qualification (B55, user
# correction 2026-12-04: "we're over-qualifying").
# The qualifier applies ONLY to ambiguous album names.
# The user's examples: "school milestone" and "park trips"
# are ambiguous; "Vegas" is not - "2026 July Las Vegas"
# is noise, the year already disambiguates a once-a-year
# named place. A name is ambiguous when it is a generic
# event phrase with no specific place, person, or
# distinctive occasion anchor.
#
# The rule is three layers, checked in order - all
# deterministic, all unit-tested:
#   1. AMBIGUOUS_STEMS - explicit stems decided ambiguous,
#      including the borderline cases the user asked to be
#      decided explicitly (Costume Celebration, Sushi
#      Dinner, Home Photoshoot, Kids Race, Trike Parade,
#      Obstacle Race, Shooting Range, Preschool
#      Orientation, Botanical Garden). An explicit list
#      pins the decided cases in code so a later
#      vocabulary edit cannot silently flip one.
#   2. DISTINCTIVE_OCCASION_PHRASES - phrases whose words
#      are all generic but whose combination names a
#      specific once-a-year occasion. "First Day" and
#      "Last Day" are the load-bearing ones: "first", "day",
#      "last", "school" are all generic words, so without
#      this layer "First Day of Preschool" would wrongly
#      qualify. The rest are explicit documentation of
#      distinctive occasions (also specific via the word
#      rule today - e.g. "pumpkin" and "world" are not
#      generic words - but the phrase pins the intent).
#   3. Word rule - every content word in the stem is in
#      GENERIC_WORDS (generic activity/event/place-type
#      words). Any word outside that closed vocabulary is
#      an anchor: a place name, a person, an institution.
#      Unknown words default to ANCHOR (specific, no
#      qualifier) - the conservative direction, per the
#      user's correction: failing to qualify is just the
#      old behaviour, qualifying a specific name is the
#      complaint. A stem with no content words at all has
#      no anchor and is ambiguous.
AMBIGUOUS_STEMS = frozenset({
    "school event", "school milestone", "park outing", "park picnic",
    "sushi dinner", "costume celebration", "home photoshoot",
    "kids race", "trike parade", "obstacle race", "shooting range",
    "preschool orientation", "botanical garden",
})

DISTINCTIVE_OCCASION_PHRASES = (
    "first day", "last day", "graduation", "birthday",
    "halloween", "christmas", "easter", "wedding", "anniversary",
    "pumpkin patch", "world tour")

GENERIC_WORDS = frozenset({
    # generic activities / events
    "school", "event", "milestone", "outing", "picnic", "dinner",
    "celebration", "costume", "photoshoot", "photo", "shoot",
    "kids", "kid", "race", "trike", "parade", "obstacle",
    "shooting", "range", "preschool", "orientation", "gathering",
    "party", "lunch", "brunch", "breakfast", "supper", "coffee",
    "hike", "walk", "beach", "day", "days", "trip", "visit",
    "museum", "tour", "show", "night", "morning", "afternoon",
    "evening", "weekend", "vacation", "holiday", "fair", "market",
    "festival", "concert", "game", "practice", "lesson", "class",
    "meeting", "camp", "trail", "playdate", "play",
    # generic place-types (a kind of place, not a named one)
    "park", "garden", "botanical", "lake", "river", "farm",
    "home", "office",
    # generic food words (a cuisine is not an anchor)
    "sushi", "pizza", "bbq", "barbecue", "taco", "ramen",
    "pasta", "burger",
})

_STOPWORDS = frozenset({"of", "the", "a", "an", "and", "at", "in",
                        "for", "to", "on", "with"})


def _stem_words(full_name: str) -> tuple[str, list[str]]:
    """Stem of a 'YYYY <name>' name (year prefix and any
    month token stripped) and its content words: lowercase
    letter runs, single letters (possessive fragments like
    the 's' in "Henry's") and stopwords dropped."""
    stem = strip_month_token(full_name or "")
    head, _, rest = stem.partition(" ")
    if head.isdigit() and len(head) == 4:
        stem = rest
    words = [w for w in re.findall(r"[a-z]+", stem.lower())
             if len(w) > 1 and w not in _STOPWORDS]
    return stem.strip(), words


def is_ambiguous_name(full_name: str) -> bool:
    """True when a name is a generic event phrase with no
    specific place, person, or distinctive occasion anchor
    - the only names the month qualifier may be added to
    (B55). '2026 School Milestone' -> True; '2026 Las
    Vegas', '2026 First Day of Preschool', "2026 Henry's
    Birthday" -> False. An already-qualified name is
    judged on its stem ('2026 June School Milestone' is
    ambiguous, '2026 July Las Vegas' is not)."""
    stem, words = _stem_words(full_name)
    if not stem:
        return False
    lowered = stem.lower()
    if lowered in AMBIGUOUS_STEMS:
        return True
    if any(p in lowered for p in DISTINCTIVE_OCCASION_PHRASES):
        return False
    if not words:
        return True  # no content words at all: no anchor
    return all(w in GENERIC_WORDS for w in words)


def strip_month_token(name: str) -> str:
    """Remove a month (or month-range) token immediately after
    the year prefix: '2026 June School Event' -> '2026 School
    Event'. Comparison normalisation only (plan §3.1): month-
    qualifying a proposed name drops its similarity to an
    unqualified stored name to ~0.87-0.89, just under the 0.9
    near-dup threshold, silently weakening the anchor bridge
    - so near-dup comparison strips the token first. A name
    with no month token is unchanged."""
    m = _MONTH_AFTER_YEAR.match(name)
    if not m:
        return name
    return f"{m.group(1)} {m.group(5)}"


def name_stem(full_name: str) -> str:
    """Stem of a 'YYYY [Month] <stem>' name (year prefix and
    any month token stripped): '2026 May Obstacle Race' ->
    'Obstacle Race'. Empty when there is no stem."""
    stem, _words = _stem_words(full_name or "")
    return stem


_ORDINAL_TOKEN = re.compile(r"^\d+(ST|ND|RD|TH)$")


def normalize_signage_fragment(fragment: str) -> str | None:
    """One visible-text fragment -> a candidate name stem, or
    None when it cannot be one (B58). Phase-1 stores visible
    text as a comma-separated list, so the caller splits on
    commas first and normalizes each fragment: leading /
    trailing tokens that carry no name meaning are dropped
    (bib numbers, years, ordinals - "SPARTAN KIDS 14065" ->
    "Spartan Kids", "1ST SPARTAN" -> "Spartan"), the rest is
    title-cased, and a fragment over 4 words is not a name.
    Purely numeric fragments ("2026") and empty ones return
    None. Mechanical only - whether the stem is a plausible
    specific name is the caller's (ambiguity filter) and the
    verify call's job."""
    words = (fragment or "").replace(",", " ").split()
    def _junk(w: str) -> bool:
        u = w.upper()
        return u.isdigit() or bool(_ORDINAL_TOKEN.match(u))
    while words and _junk(words[0]):
        words.pop(0)
    while words and _junk(words[-1]):
        words.pop()
    words = [w for w in words if len(w) > 1]
    if not words or len(words) > 4:
        return None
    return " ".join(w[:1].upper() + w[1:].lower() for w in words)


def swap_name_stem(full_name: str, new_stem: str) -> str | None:
    """Replace the stem of a 'YYYY [Month] <stem>' name,
    preserving the year and any month token (B58): the
    registry-match re-derivation keeps the matched folder's
    year+month format and swaps only the stem - '2026 May
    Obstacle Race' + 'Spartan Kids' -> '2026 May Spartan
    Kids'. The month here is the existing name's format,
    not a qualifier: qualify_name would drop it for a
    specific stem, which is why this is a separate helper.
    Returns None when the name has no YYYY prefix, the stem
    is empty or path-unsafe, or the result would exceed the
    70-char cap."""
    stem = (new_stem or "").strip()
    if not stem or "/" in stem or "\\" in stem:
        return None
    m = _MONTH_AFTER_YEAR.match(full_name or "")
    if m:
        month = m.group(2) + ("-" + m.group(4) if m.group(4) else "")
        out = f"{m.group(1)} {month} {stem}"
    else:
        head, _, _rest = (full_name or "").partition(" ")
        if not head.isdigit() or len(head) != 4:
            return None
        out = f"{head} {stem}"
    return out if len(out) <= 70 else None


def is_month_qualified(name: str, span_start, span_end) -> bool:
    """True when the name carries a month token after the year
    AND that month is inside the episode's span (report
    detection for the month-qualified-names section - no
    schema change, no stored flag)."""
    m = _MONTH_AFTER_YEAR.match(name)
    if not m or not span_start or not span_end:
        return False
    try:
        span_months = {int(str(span_start)[5:7]), int(str(span_end)[5:7])}
    except (ValueError, IndexError):
        return False
    qualified = { _MONTH_NUM[m.group(2)] }
    if m.group(4):
        qualified.add(_MONTH_NUM[m.group(4)])
    return qualified <= span_months


# Occasion words in a proposed album name (plan §3.2.2).
# A name carrying one is an occasion claim, and like a
# place claim it must VERIFY against visible text in the
# episode before it may be used - the gate verifies it
# even when the model declared basis 'generic'. Deliberately
# NOT included: 'birthday' - the family's most common
# celebration, where the name usually comes from the
# occasion judgment itself and requiring visible text
# ('Happy Birthday' on a banner) would regress correct
# names like "Henry's Birthday" to a generic fallback.
OCCASION_WORDS = ("graduation", "first day", "halloween", "wedding",
                  "anniversary", "christmas", "easter")


def occasion_words_in(name: str) -> list[str]:
    """Occasion words present in a proposed name (case-
    insensitive substring match). Empty means the name makes
    no occasion claim."""
    lowered = (name or "").lower()
    return [w for w in OCCASION_WORDS if w in lowered]


# Dumping-ground albums are buckets, not event albums: the yearly
# Snaps line (incl. "Smith Snaps" / "No EXIF ..." variants) and the
# new monthly buckets must never be registry MATCHES - routine
# episodes belong in month buckets by rule, not by a model match.
# (Found live in the 2026-10-15 smoke run: the gate matched three
# routine episodes to "2026 Snaps" at >= 0.7 confidence.)
# Lives here (name policy), not in gates.py: sync.py needs the
# same classification for the on-disk album inventory, and gates
# imports that inventory from sync - the regex cannot live in
# gates without a circular import. gates.py re-exports both names.
BUCKET_NAME = re.compile(
    r"^\d{4} .*Snaps$"
    r"|^\d{4} (January|February|March|April|May|June|July|August|"
    r"September|October|November|December)$")


def is_bucket_name(name: str) -> bool:
    return bool(BUCKET_NAME.match(name))
