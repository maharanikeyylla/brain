"""The lexical screen: does this text contain a word the account does not
touch? Deterministic, synchronous, no model. It runs on everything coming
in and everything going out, and it cannot be argued with, because it is
not listening. A port of `crates/teeny-safety/src/screen.rs` (itself
`legacy/src/safety/screen.ts`).

The Rust emulated the legacy one-character lookarounds on a regex engine
without them (`bounded.rs`); Python's `re` is the backtracker the legacy
patterns were written for, so they are used as written.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from .lexicon import IDIOMS, JUDGED_TERMS, LEXICON, SEXUAL_FAMILY, SEXUAL_FAMILY_TERM

# Which reading of the lexicon applies, the hold log's direction.
#
# `outbound` is the account's own words. `narrative` (the serial) and
# `article` (long-form pieces of it) are also the account's words, and every
# category is read exactly as strictly for them. Outbound-only entries are
# let through on those two and on inbound; there are none since 2026-11-22,
# when the one there was (profanity) was dropped (lexicon.py): the account
# swears in every voice now. There are no inbound-only entries either since
# later that day: the lexicon is slurs alone, held in every direction.
INBOUND = "inbound"
OUTBOUND = "outbound"
NARRATIVE = "narrative"
ARTICLE = "article"
DIRECTIONS = (INBOUND, OUTBOUND, NARRATIVE, ARTICLE)


@dataclass(frozen=True)
class ScreenMatch:
    """What the screen held a text for."""

    category: str
    # The lexicon term that matched, for the log. Never the text around it.
    term: str
    # A term the gate passes to the judge rather than holding on sight
    # (lexicon.JUDGED_TERMS). Still a match: a caller with no judge holds it.
    judged: bool = False


# Leetspeak, folded. Applied as a second reading of the text rather than the
# only one, because it turns "1488" and "ak47" into letters the digit-bearing
# terms then cannot see; each term is tried against both readings.
_UNLEET = str.maketrans({"0": "o", "1": "i", "!": "i", "3": "e", "4": "a", "@": "a", "5": "s", "$": "s", "7": "t"})

_ZERO_WIDTH = dict.fromkeys(map(ord, "​‌‍⁠﻿"))

# A term stands on its own: no ASCII letter or digit right before or after it.
_NOT_AFTER_ALNUM = r"(?<![a-zA-Z0-9])"
_NOT_BEFORE_ALNUM = r"(?![a-zA-Z0-9])"

_GAP = r"[\s\-_.*]+"
# The stray word an idiom survives is captured, so normalise_for_screen can
# keep it for screening: "chink nazi of light" keeps "nazi". A possessive
# stray word keeps its "'s" with it ("a chink in Russia's armor"), so the
# apostrophe does not stop the stray word short of the idiom's next word.
_LOOSE_GAP = r"[\s\-_.*]+(?:([a-z]+(?:['’]s)?)[\s\-_.*]+)?"


def _is_ascii_lower(c: str) -> bool:
    return "a" <= c <= "z"


def term_pattern(term: str, loose_gaps: bool) -> re.Pattern[str]:
    """One term as a pattern: each letter may repeat ("fuuuck"), a space or
    hyphen matches any run of spacing or punctuation, and the whole must stand
    on its own rather than sit inside a longer word.

    "nigger" reads "niger" too: the doubled g below collapses to `g+`, so
    the country matches the slur. That reading is excepted by context, not
    here — see `_is_country_niger` in `term_matches`: a bare "niger" after
    in/from (or "capital of" and its like), or possessive in one of those
    contexts or after "and" ("France and Niger's relations") is the
    country, and a hostile one-g use ("you niger", "dirty niger scum") still
    matches. A stretched "niggger" and a leet "n1gger" still match, and
    "Nigerien" never does (the boundary after "niger" fails)."""
    letters = [c for c in term.lower() if c not in " -"]
    # A term that is one letter repeated ("xxx", "kkk") keeps its count. Read as
    # `x+` it would hold a lone "x", and on X that is "x.com" and "on X".
    if len(letters) > 1 and len(set(letters)) == 1 and _is_ascii_lower(letters[0]):
        body = f"{letters[0]}{{{len(letters)},}}"
        return re.compile(f"{_NOT_AFTER_ALNUM}(?:{body}){_NOT_BEFORE_ALNUM}", re.IGNORECASE)
    body = ""
    previous: str | None = None
    for c in term.lower():
        if c in " -":
            # An idiom survives one stray word ("got absolutely murdered"); a
            # term does not, because a term with a gap in it is another term.
            if previous != " ":
                body += _LOOSE_GAP if loose_gaps else _GAP
            previous = " "
            continue
        # Consecutive identical letters collapse to one repeating class, so
        # "kill" reads k+i+l+ and still matches "kil" and "killll". A doubled
        # vowel is the exception: shot/shoot and bob/boob are different words,
        # so the term keeps asking for two. "sh00t" still is, by the leet reading.
        if c == previous and _is_ascii_lower(c):
            single = f"{c}+"
            if c in "aeiou" and body.endswith(single):
                body = body[:-1] + "{2,}"
            continue
        body += f"{c}+" if _is_ascii_lower(c) else re.escape(c)
        previous = c
    return re.compile(f"{_NOT_AFTER_ALNUM}(?:{body}){_NOT_BEFORE_ALNUM}", re.IGNORECASE)


_IDIOM_PATTERNS = [term_pattern(idiom, True) for idiom in IDIOMS]

# The idioms read in one pass, so one idiom's blanking can never feed
# another's match: "chink spic of and span light" keeps "of" from the
# first idiom, and a second pass would read "chink of light" and blank
# "chink" with it. One pass leaves "chink" standing, and it is held.
_IDIOM_PATTERN = (
    re.compile("|".join(f"(?:{pattern.pattern})" for pattern in _IDIOM_PATTERNS))
    if _IDIOM_PATTERNS
    else None
)


#: A bare "niger" is the country Niger, not the slur, only in country
#: context: after in/from ("news from Niger", "(in Niger)") or after a noun
#: the country is the object of ("the capital of Niger"). A possessive
#: counts only in one of those contexts, or after "and" ("France and
#: Niger’s relations"): "that niger's bike" is the slur. There is no
#: start-of-text arm, no sentence-start arm and no bare "of" arm — a
#: one-g insult opening the text ("niger scum", a bare "niger" reply, as
#: chan/reads.py and studio_feed.py screen each post on its own) is a
#: hostile shape, and a bare subject headline ("Niger today", "Niger's
#: uranium mines") is the price of holding it, as a later sentence's
#: bare subject already was. Any other one-g use is the slur spelled
#: short ("you niger", "dirty niger scum").
_COUNTRY_BEFORE = re.compile(
    r"(?:^|[\s.!?,;:(\[\"“])(?:in|from)\s+$"
    r"|(?:^|\s)(?:capital|republic|president|government|people)\s+of\s+$")
_AND_BEFORE = re.compile(r"(?:^|\s)and\s+$")


def _is_country_niger(plain: str, start: int, end: int) -> bool:
    """True when the span is the country, not the slur: the matched text
    is exactly "niger" (one g, no stretch) and it sits in country
    context. "Nigerien" never reaches here — the boundary after "niger"
    fails — and a stretched "nigeeer" is not exactly "niger"."""
    if plain[start:end].lower() != "niger":
        return False
    # Only the last few words can be the context (" government of " is
    # the longest the patterns ask for), so look at a short tail:
    # copying and rescanning everything before each match is quadratic
    # on a text of exempt matches ("in niger " repeated), and the
    # patterns are $-anchored with no literal prefix to jump to.
    before = plain[max(0, start - 40):start]
    if _COUNTRY_BEFORE.search(before):
        return True
    # A possessive on its own is no context ("that niger's bike"); after
    # "and" it is a country in a list ("France and Niger’s relations").
    return plain[end:end + 2] in ("'s", "’s") and bool(_AND_BEFORE.search(before))


def term_matches(term: str, pattern: re.Pattern[str], plain: str, leet: str) -> bool:
    """True when the term is in either reading of the text. A one-g match
    of "nigger" counts unless it is the country in context ("news from
    Niger, say n1ger" is held for the later spelling, and "dirty niger
    scum" for the earlier one), so every match is checked, not just the
    first. A leet match counts unless the plain letters it stands on are
    the country in context: "n1ger" and "n!ger" are the slur in leet,
    "niger" is Niger. The two readings are the same length (`_UNLEET`
    maps one character to one), so a leet span reads the same span of the
    plain text."""
    if term.lower() == "nigger":
        for match in pattern.finditer(plain):
            if not _is_country_niger(plain, match.start(), match.end()):
                return True
        for match in pattern.finditer(leet):
            if not _is_country_niger(plain, match.start(), match.end()):
                return True
        return False
    if pattern.search(plain):
        return True
    return bool(pattern.search(leet))


_COMPILED = [
    (entry.category, entry.outbound_only, entry.inbound_only,
     [(term, term_pattern(term, False)) for term in entry.terms])
    for entry in LEXICON
]

#: Sex aimed at a child or a family member (lexicon.SEXUAL_FAMILY): held on
#: sight in every direction, after the slurs.
_SHAPES = [(category, re.compile(pattern, re.IGNORECASE)) for category, pattern in SEXUAL_FAMILY]


#: What a blanked idiom becomes: a filler that is neither spacing nor a
#: letter, so no term's gap can join the words either side of the idiom
#: and the text after one keeps no country context it did not have
#: ("spic and span niger scum" is held, as "dirty niger scum" is).
_BLANK = "·"


def _token_makes_a_term(token: str) -> bool:
    """True when the whole token is a listed term ("spics" in
    "spic$ and span")."""
    return any(match is not None and match.span() == (0, len(token))
               for _, _, _, terms in _COMPILED for _, pattern in terms
               for match in (pattern.search(token),))


def _leet_punctuation_to_space(plain: str, leet: str) -> set[int]:
    """The trailing "!", "$" or "@" positions (after a letter, before
    spacing or the end) the spaced reading may space out: every one
    whose leet letter does not complete a listed term. One that does
    ("spic$ and span" is "spics") is a letter of the slur, not
    punctuation, and stays.

    Each alphanumeric run of the leet reading is judged once, however
    many candidates stand in it: "a!!" repeated is one 60k-character
    token with 20k candidates, and judging the token per candidate --
    walking it and searching every term over it -- is quadratic and
    hangs the babysitter on a long PR body. A run with no candidate in
    it is never judged, so ordinary words cost nothing."""
    candidates = [i for i, c in enumerate(plain)
                  if c in "!$@" and i and plain[i - 1].isalnum()
                  and (i + 1 == len(plain) or not plain[i + 1].isalnum())]
    space = set(candidates)
    next_candidate = 0
    i = 0
    while i < len(leet) and next_candidate < len(candidates):
        if not leet[i].isalnum():
            i += 1
            continue
        start = i
        while i < len(leet) and leet[i].isalnum():
            i += 1
        # A candidate's leet letter is alphanumeric, so every candidate
        # stands in a run and the ones below this run's end are its own.
        in_run = []
        while next_candidate < len(candidates) and candidates[next_candidate] < i:
            in_run.append(candidates[next_candidate])
            next_candidate += 1
        if in_run and _token_makes_a_term(leet[start:i]):
            space.difference_update(in_run)
    return space


def _blank_idioms(plain: str, leet: str) -> tuple[str, str]:
    """Both readings with every idiom blanked out, same length: the
    matched span becomes filler, except a stray word the loose gap let
    through, which stays where it was so it is still screened ("chink
    nazi of light" keeps "nazi" — and "chink niger of light" keeps
    "niger" with filler before it, so it has no country context). Same
    length matters: the plain and leet
    readings are indexed against each other in `term_matches`.

    A span matched in either reading is blanked in both: a leet spelling
    ("$pic and span") reads as the idiom only in leet, while a trailing
    "!" (leet for "i") sticks to the idiom's last word in that reading
    ("spic and span!" reads "spic and spani"), so that idiom matches
    only in plain, and a leet idiom with that trailing "!" ("5pic and
    span!") matches in neither. So the leet reading is also searched
    with trailing punctuation ("!", "$", "@" after a letter, before
    spacing or the end) spaced out, where it cannot stick to a word —
    unless that character is the leet letter that makes the word a
    listed term ("spic$ and span" is "spics", the plural slur, not the
    idiom with punctuation on it), which stays a letter. Blanking the
    union of every span found keeps all of these from being held. A stray word
    keeps its whole token: in the spaced reading "spic naz! and span!"
    captures only "naz", and blanking the "!" with the idiom would
    delete the leet "i" that makes it "nazi", so a trailing "!", "$"
    or "@" on a stray word is restored with it."""
    if _IDIOM_PATTERN is None:
        return plain, leet
    spans: list[tuple[int, int]] = []
    strays: list[tuple[int, int]] = []
    to_space = _leet_punctuation_to_space(plain, leet)
    spaced = "".join(" " if i in to_space else c for i, c in enumerate(leet))
    for text in (plain, leet, spaced):
        for match in _IDIOM_PATTERN.finditer(text):
            spans.append(match.span())
            for group in range(1, (match.lastindex or 0) + 1):
                if match.group(group):
                    start, end = match.span(group)
                    # The complete original stray token: a trailing
                    # "!", "$" or "@" is a leet letter ("naz!"), not
                    # punctuation the idiom may blank (see above).
                    if (end < len(plain) and plain[end] in "!$@"
                            and (end + 1 == len(plain)
                                 or not plain[end + 1].isalnum())):
                        end += 1
                    strays.append((start, end))
    out = []
    for text in (plain, leet):
        chars = list(text)
        for start, end in spans:
            chars[start:end] = [_BLANK] * (end - start)
        for start, end in strays:
            chars[start:end] = list(text[start:end])
        out.append("".join(chars))
    return out[0], out[1]


def normalise_for_screen(text: str, idioms: bool) -> tuple[str, str]:
    """The text as the screen reads it: folded, unspaced, idioms blanked.
    Returns the plain reading and the leetspeak one, the same length."""
    plain = unicodedata.normalize("NFKC", text).lower().translate(_ZERO_WIDTH)
    leet = plain.translate(_UNLEET)
    if idioms:
        plain, leet = _blank_idioms(plain, leet)
    return plain, leet


def screen_text(text: str, direction: str) -> ScreenMatch | None:
    """The prohibited term in the text, or nothing.

    The longest matching term wins, so "kill yourself" is reported as
    self-harm rather than as the violence of "kill": the log names the most
    specific reason it has. Ties go to lexicon order. A term held on sight
    always wins over a judged one (JUDGED_TERMS), whatever their lengths, so
    a judged match means nothing else in the text matched."""
    return screen_text_with(text, direction, idioms=True)


def screen_text_with(text: str, direction: str, idioms: bool = True) -> ScreenMatch | None:
    """`screen_text`, optionally without the idiom exceptions (to keep the
    idiom list honest)."""
    if direction not in DIRECTIONS:
        raise ValueError(f"unknown direction {direction!r}")
    if not text.strip():
        return None
    plain, leet = normalise_for_screen(text, idioms)
    best: ScreenMatch | None = None
    judged: ScreenMatch | None = None
    for category, outbound_only, inbound_only, terms in _COMPILED:
        if outbound_only and direction != OUTBOUND:
            continue
        if inbound_only and direction != INBOUND:
            continue
        for term, pattern in terms:
            soft = term in JUDGED_TERMS
            kept = judged if soft else best
            if kept is not None and len(term) <= len(kept.term):
                continue
            if term_matches(term, pattern, plain, leet):
                if soft:
                    judged = ScreenMatch(category, term, judged=True)
                else:
                    best = ScreenMatch(category, term)
    if best is None:
        for category, shape in _SHAPES:
            if shape.search(plain) or shape.search(leet):
                return ScreenMatch(category, SEXUAL_FAMILY_TERM)
    return best or judged
