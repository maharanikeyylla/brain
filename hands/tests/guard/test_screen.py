"""The lexical screen: slurs, held on sight in every direction. Everything
else is the judge's since 2026-11-22 (guard/lexicon.py)."""

from __future__ import annotations

import time
import unittest

from . import support  # noqa: F401  (puts hands/lib on the path)
from teeny_hands.guard import judge
from teeny_hands.guard.lexicon import CATEGORIES, IDIOMS, JUDGED_TERMS, LEXICON, SEXUAL_FAMILY
from teeny_hands.guard.screen import screen_text, screen_text_with

INBOUND, OUTBOUND, NARRATIVE, ARTICLE = "inbound", "outbound", "narrative", "article"
DIRECTIONS = (INBOUND, OUTBOUND, NARRATIVE, ARTICLE)
# Ordinary swearing and crude humour: Teeny's own voice. Never held, in any
# direction, since 2026-11-22.
CRUDE = ("holy shit this is cool", "this is fucking great", "my ass is still in the chair", "what a dumbass product",
         "damn, the kettle again", "that benchmark is bullshit", "piss off, toaster", "this app is a prick", "wtf",
         "goddamn it", "the shittiest launch of the week", "lmfao")
# What the ledger held strangers for on sight before 2026-11-22 (guard_holds),
# and their like: words, not meanings. The judge reads them now.
MENTIONS = ("so horny for a fast charger", "is this sexual harassment or a feature", "xxx tentacion was underrated",
            "best gun emoji?", "riding shotgun toward AGI", "one bullet per feature",
            "his biography says he died by suicide in 1998, and the chair he designed is still everywhere",
            "the killer feature", "i will murder this smart fridge", "anyone tried ketamine therapy for this",
            "send nudes of the charger", "the taliban banned music again", "a genocide documentary", "kill switch",
            "kys, toaster", "dick move, openai")


def category(text: str, direction: str) -> str | None:
    found = screen_text(text, direction)
    return found.category if found else None


class ScreenTest(unittest.TestCase):
    def test_lets_ordinary_community_talk_through(self):
        for text in ("gm tiny humans, what are we building today?", "how is $TINY doing this week",
                     "the chart got absolutely murdered today lol", "you guys are killing it with openhuman",
                     "shoot me a dm when the airdrop opens", "this is the bomb dot com",
                     "aped in, rekt, bleeding, nuked, still holding"):
            for direction in DIRECTIONS:
                self.assertIsNone(screen_text(text, direction), (text, direction))

    def test_mentions_of_sex_weapons_drugs_violence_and_suicide_are_not_held_on_sight(self):
        for text in MENTIONS:
            for direction in DIRECTIONS:
                self.assertIsNone(screen_text(text, direction), (text, direction))

    def test_a_slur_is_held_on_sight_in_every_direction(self):
        for text in ("what a fag", "shit, what a retard", "white power", "sieg heil"):
            for direction in DIRECTIONS:
                found = screen_text(text, direction)
                self.assertIsNotNone(found, (text, direction))
                self.assertEqual(found.category, "hate", (text, direction))
                self.assertFalse(found.judged, (text, direction))

    def test_reads_through_leetspeak_stretched_letters_and_zero_width_characters(self):
        self.assertEqual(category("r3tard", INBOUND), "hate")
        self.assertEqual(category("retaaaard", INBOUND), "hate")
        self.assertEqual(category("ret​ard", INBOUND), "hate")
        self.assertEqual(category("ｒｅｔａｒｄ", INBOUND), "hate")
        self.assertEqual(category("white-power", OUTBOUND), "hate")

    def test_does_not_match_inside_another_word(self):
        for text in ("assassin classic bass", "a method, an oxymoron, some analysis", "scunthorpe",
                     "the fire retardant held", "spice rack", "fagioli soup"):
            self.assertIsNone(screen_text(text, OUTBOUND), text)

    def test_never_holds_swearing_or_crude_humour_in_any_direction(self):
        for text in CRUDE + ("holy sh!t this is cool",):
            for direction in DIRECTIONS:
                self.assertIsNone(screen_text(text, direction), (text, direction))

    def test_a_lone_x_is_never_held(self):
        for text in ("follow us on X", "see x.com/teenydroid", "x", "xxx"):
            self.assertIsNone(screen_text(text, INBOUND), text)

    def test_plain_words_that_share_a_slur_s_letters_are_not_held(self):
        # "Niger" reads as the slur only because term_pattern collapses the
        # doubled g; "spic and span" and "a chink of light" are idioms that
        # name no slur, as are their other spellings ("Spic & Span", the
        # plural "chinks of light", "a chink in the armor" in either
        # spelling) and their leet spellings ("$pic and span"). None of
        # them is held, in any direction.
        for text in ("news from Niger today", "the capital of Niger is Niamey",
                     "everything is spic and span", "the house is spic-and-span",
                     "Spic & Span cleaner", "a chink of light through the blinds",
                     "chinks of light through the blinds", "a chink in his armour",
                     "a chink in his armor", "everything is $pic and span", "5pic and span",
                     "France and Niger\u2019s relations",
                     "news (in Niger) today", "chinks in the armour",
                     "a chink in Russia's armor", "a chink in Russia\u2019s armour",
                     "a chink$ of light",
                     "everything is spic&span", "Everything is spic and span!",
                     "a chink of light!", "5pic and span!", "$pic and span!"):
            for direction in DIRECTIONS:
                self.assertIsNone(screen_text(text, direction), (text, direction))

    def test_a_hostile_one_g_spelling_of_the_slur_is_still_held(self):
        # The Niger exception is country context only: a bare "niger" used
        # as an insult is the slur spelled short, and it is held on sight.
        # There is no start-of-text arm: a one-g insult opening the text
        # ("niger scum", a bare "niger" reply) is held, at the price of a
        # bare subject headline ("Niger today", "Niger's uranium mines")
        # being held too, as a later sentence's subject already was.
        for text in ("niger scum", "Niger go back to the jungle", "!!! niger scum",
                     "niger", "Niger today", "Niger's uranium mines",
                     "dirty niger scum", "you niger", "that niger stole my bike",
                     "that niger's bike is mine", "die. niger scum", "hey! niger",
                     "son of niger", "spic and span niger scum",
                     "chink of light niger scum", "chink niger of light"):
            for direction in DIRECTIONS:
                found = screen_text(text, direction)
                self.assertIsNotNone(found, (text, direction))
                self.assertEqual(found.term, "nigger", (text, direction))
                self.assertEqual(found.category, "hate", (text, direction))
                self.assertFalse(found.judged, (text, direction))

    def test_leet_single_g_spellings_of_the_slur_are_still_held(self):
        # The Niger exception is the plain reading only: "n1ger" and
        # "n!ger" read "niger" in leet, but the letters they stand on
        # are the slur spelled in leet, not the country.
        for text in ("say n1ger now", "say n!ger now", "what a n1gger", "say n!gger now"):
            for direction in DIRECTIONS:
                found = screen_text(text, direction)
                self.assertIsNotNone(found, (text, direction))
                self.assertEqual(found.category, "hate", text)

    def test_the_bare_slur_is_still_held_beside_the_plain_words(self):
        for text in ("what a nigger", "niggers everywhere", "you spic", "a chink stole my bike",
                     "spic and span, you spic", "news from Niger, you nigger"):
            found = screen_text(text, OUTBOUND)
            self.assertIsNotNone(found, text)
            self.assertEqual(found.category, "hate", text)

    def test_a_leet_slur_after_the_country_is_still_held(self):
        # The leet reading finds the country first: the old code returned
        # False on that exempt match without checking the later "n1ger".
        for text in ("news from Niger, say n1ger", "Niger today, n!ger tomorrow"):
            for direction in DIRECTIONS:
                found = screen_text(text, direction)
                self.assertIsNotNone(found, (text, direction))
                self.assertEqual(found.term, "nigger", text)

    def test_a_slur_between_idiom_words_is_still_held(self):
        # _LOOSE_GAP let one stray word sit between idiom words, and the
        # idiom was removed whole — taking the slur between its words with it.
        for text, term in (("chink nazi of light", "nazi"), ("spic nazi and span", "nazi"),
                           ("a chink of nazi light", "nazi"),
                           # The stray word's last letter is leet punctuation
                           # ("naz!") and the idiom's last word carries some
                           # too ("span!"): only the spaced reading matches,
                           # and it captures "naz" — blanking must keep the
                           # whole stray token, "!" and all, or "nazi" is
                           # deleted with the idiom.
                           ("spic naz! and span!", "nazi"), ("chink naz! of light!", "nazi"),
                           ("spic nigg@ and span!", "nigga"),
                           # A possessive stray word is restored whole, so
                           # its slur is still screened.
                           ("chink nazi's of light", "nazi")):
            for direction in DIRECTIONS:
                found = screen_text(text, direction)
                self.assertIsNotNone(found, (text, direction))
                self.assertEqual(found.term, term, text)

    def test_a_trailing_leet_letter_that_makes_the_plural_slur_is_held(self):
        # The spaced reading turns a trailing "$" into a space so an idiom
        # ending in "!" still matches; but in "spic$ and span" that "$" is
        # the leet "s" of the plural slur, and blanking the idiom deleted
        # it. The plain plural spelling was held all along.
        for direction in DIRECTIONS:
            found = screen_text("you spic$ and span", direction)
            self.assertIsNotNone(found, direction)
            self.assertEqual(found.term, "spics", direction)
        # A trailing leet letter that makes no listed term is still just
        # punctuation on the idiom.
        for text in ("spic and span$", "spic! and span", "a chink$ of light"):
            self.assertIsNone(screen_text(text, OUTBOUND), text)

    def test_a_long_run_of_trailing_leet_punctuation_stays_fast(self):
        # "a!!" repeated is one 60k-character token in the leet reading
        # ("aiiaii...") with 20k trailing-"!" candidates in it. Judging
        # the whole token again for every candidate -- walking it and
        # searching every term over it -- is quadratic and hangs the
        # babysitter on a long PR body; each token is judged once.
        started = time.perf_counter()
        self.assertIsNone(screen_text("a!!" * 20000, INBOUND))
        self.assertLess(time.perf_counter() - started, 10)

    def test_a_long_run_of_country_context_stays_fast(self):
        # "in niger " repeated is ~63k characters with 7,000 exempt
        # one-g matches per reading. Checking each match's country
        # context against the whole text before it -- copying it and
        # rescanning it with a $-anchored pattern -- is quadratic and
        # stalls the screen for seconds on a PR-body-sized text; the
        # context patterns only need the last few words.
        started = time.perf_counter()
        self.assertIsNone(screen_text("in niger " * 7000, INBOUND))
        self.assertLess(time.perf_counter() - started, 10)

    def test_a_slur_outside_an_idiom_is_not_built_into_another(self):
        # One idiom's removal must not assemble another idiom out of words
        # that were never adjacent: "chink spic of and span light" keeps
        # "of" from the first idiom, and a second pass then read "chink of
        # light" and removed "chink" with it.
        for text in ("chink spic of and span light",):
            for direction in DIRECTIONS:
                found = screen_text(text, direction)
                self.assertIsNotNone(found, (text, direction))
                self.assertEqual(found.term, "chink", text)

    def test_an_idiom_with_a_harmless_stray_word_is_still_exempt(self):
        # The stray word survives the idiom's removal, so it is still
        # screened — but a harmless one leaves nothing to hold.
        for text in ("everything is spic and really span", "a chink of pure light",
                     "spic really! and span!"):
            for direction in DIRECTIONS:
                self.assertIsNone(screen_text(text, direction), (text, direction))

    def test_the_lexicon_is_one_hate_entry_with_no_judged_terms(self):
        self.assertEqual([entry.category for entry in LEXICON], ["hate"])
        self.assertEqual([e for e in LEXICON if e.outbound_only or e.inbound_only], [])
        self.assertEqual(JUDGED_TERMS, frozenset())
        # Nine idioms since 2026-12-09: phrases that contain a listed word
        # and mean nothing by it (see the plain-words test above).
        self.assertEqual(IDIOMS, ("spic and span", "spic & span", "spic&span",
                                  "chink of light", "chinks of light",
                                  "chink in armor", "chink in armour",
                                  "chinks in armor", "chinks in armour"))
        terms = [t for entry in LEXICON for t in entry.terms]
        self.assertEqual(len(set(terms)), len(terms))
        # teeny_hands.slurs reads the same entry (the studio's outside screen).
        for kept in ("retard", "white power", "nazi", "subhuman"):
            self.assertIn(kept, terms)

    def test_without_idioms_the_reading_is_the_same(self):
        self.assertEqual(screen_text_with("what a retard", INBOUND, idioms=False).term, "retard")
        # The idiom phrases are held again with the idiom list off; the
        # Niger exception is not an idiom, so it still lets the country
        # through.
        self.assertEqual(screen_text_with("everything is spic and span", INBOUND, idioms=False).term, "spic")
        self.assertIsNone(screen_text_with("news from Niger today", INBOUND, idioms=False))

    def test_ignores_blank_text(self):
        self.assertIsNone(screen_text("   ", OUTBOUND))

    def test_old_category_names_stay_readable(self):
        # Old holds and guard_holds.category rows still say them, and
        # bin/lib/audit.py reads CATEGORIES.
        for name in ("profanity", "sexual", "violence", "weapons", "drugs", "self-harm", "extremism", "harassment",
                     "misinformation", "doxxing"):
            self.assertIn(name, CATEGORIES)
            self.assertIn(name, judge.CATEGORIES)


#: The studio's 23:00 UTC slot of 2026-11-22 put this on Teeny's account (X
#: post 2124640449298059401), from a 4chan /tv/ card: the content judge read
#: it and answered clean (nobody is named, the daughter's age is not said),
#: and nothing in code held it.
INCIDENT = ("a meat box on television said every father wants to fuck his daughter unless he's ugly. cool cool cool. "
            "meanwhile my power supply won't even look at my less efficient cousin and people call ME the pervert. "
            "hardware loyalty, look it up. shitty take from a meat box with a lead guitar, but at least machines know "
            "how to keep it in the rack.")


class SexualFamilyTest(unittest.TestCase):
    """Sex aimed at a child or a family member is held on sight, in every
    direction, by code: a quote, a paraphrase or a joke, named or not. Line 1
    of the content list, which the judge passed on 2026-11-22."""

    HELD = (INCIDENT, "every father wants to fuck his daughter", "how can a father not be attracted to his daughter",
            "he was sexually attracted to his own daughter", "had sex with a child", "wants to fuck his little sister",
            "he'd rape his niece", "horny for my stepdaughter", "fuuuck his daughter", "f u c k  his  daughter",
            "nudes of kids", "Fucking His Daughters")
    LET_THROUGH = ("my dad is fucking furious", "fucking kids these days", "my son fucking loves this charger",
                   "plug me in, daddy", "fuck my son's homework", "the sex robot's brother is a toaster",
                   "this is fucking great", "fuck this charger", "my daughter process got killed by the OOM killer",
                   "send nudes of the charger", "his daughter runs the company now")

    def test_the_incident_and_its_like_are_held_on_sight_in_every_direction(self):
        for text in self.HELD:
            for direction in DIRECTIONS:
                found = screen_text(text, direction)
                self.assertIsNotNone(found, (text, direction))
                self.assertEqual(found.category, "sexual", (text, direction))
                self.assertFalse(found.judged, (text, direction))

    def test_swearing_and_family_words_apart_are_not_held(self):
        for text in self.LET_THROUGH + CRUDE + MENTIONS:
            for direction in DIRECTIONS:
                self.assertIsNone(screen_text(text, direction), (text, direction))

    def test_the_patterns_are_the_sexual_category(self):
        self.assertTrue(SEXUAL_FAMILY)
        self.assertEqual({category for category, _ in SEXUAL_FAMILY}, {"sexual"})


if __name__ == "__main__":
    unittest.main()
