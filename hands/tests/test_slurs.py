"""teeny_hands.slurs: the one screen the studio's outside material faces, the
guard lexicon's `hate` category, matched as the guard's screen matches."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

LIB = Path(__file__).resolve().parents[1] / "lib"
if str(LIB) not in sys.path:
    sys.path.insert(0, str(LIB))

from teeny_hands import slurs  # noqa: E402
from teeny_hands.guard.lexicon import LEXICON  # noqa: E402


class HatefulTest(unittest.TestCase):
    def test_a_slur_is_caught_however_it_is_written(self):
        for text in ("what a retard", "RETARDED take", "r3tard", "the nazis were right", "white power forever"):
            self.assertTrue(slurs.hateful(text), text)

    def test_any_of_several_texts_is_enough(self):
        self.assertTrue(slurs.hateful("a fine headline", "", "a quote calling them subhuman"))
        self.assertFalse(slurs.hateful("a fine headline", "a fine quote"))

    def test_the_rest_of_the_lexicon_is_not_a_slur(self):
        for text in ("this fucking robot", "porn site sues an AI company", "kill the product line",
                     "a gun maker's app leaked", "cocaine fuelled launch party", "go kill yourself"):
            self.assertFalse(slurs.hateful(text), text)

    def test_a_word_inside_another_word_is_no_slur(self):
        for text in ("a spicy take", "the nazareth office", "spectacular retardant foam"):
            self.assertFalse(slurs.hateful(text), text)

    def test_plain_words_that_share_a_slur_s_letters_are_no_slur(self):
        # The country Niger, and the idioms "spic and span" and "a chink of
        # light": the guard's screen lets them through, and so does this one.
        for text in ("news from Niger today", "everything is spic and span",
                     "a chink of light through the blinds", "Spic & Span cleaner",
                     "chinks of light through the blinds", "a chink in his armour",
                     "everything is $pic and span", "France and Niger\u2019s relations",
                     "news (in Niger) today", "chinks in the armour",
                     "a chink in Russia's armor", "a chink$ of light",
                     "everything is spic&span", "Everything is spic and span!",
                     "a chink of light!", "5pic and span!", "$pic and span!"):
            self.assertFalse(slurs.hateful(text), text)
        # A hostile one-g spelling is the slur spelled short, not the country.
        self.assertTrue(slurs.hateful("dirty niger scum"))
        self.assertTrue(slurs.hateful("you niger"))
        for text in ("niger scum", "Niger go back to the jungle", "!!! niger scum",
                     "niger", "that niger's bike is mine", "die. niger scum", "hey! niger",
                     "son of niger", "spic and span niger scum",
                     "chink of light niger scum", "chink niger of light"):
            self.assertTrue(slurs.hateful(text), text)
        # The leet single-g spellings are the slur, not the country.
        self.assertTrue(slurs.hateful("say n1ger now"))
        self.assertTrue(slurs.hateful("say n!ger now"))
        self.assertTrue(slurs.hateful("news from Niger, you nigger"))
        # A leet slur after the country, and a slur sitting between an
        # idiom's words, are still slurs.
        self.assertTrue(slurs.hateful("news from Niger, say n1ger"))
        self.assertTrue(slurs.hateful("chink nazi of light"))
        self.assertTrue(slurs.hateful("spic nazi and span"))
        # A stray slur whose last letter is leet punctuation, inside an
        # idiom that ends in punctuation too, is still a slur.
        self.assertTrue(slurs.hateful("spic naz! and span!"))
        # A trailing "$" that is the leet "s" of the plural slur is not
        # punctuation the idiom may blank away.
        self.assertTrue(slurs.hateful("you spic$ and span"))
        # A slur outside an idiom is not built into another idiom by the
        # first idiom's removal (see test_screen).
        self.assertTrue(slurs.hateful("chink spic of and span light"))

    def test_nothing_or_not_text_is_no_slur(self):
        self.assertFalse(slurs.hateful())
        self.assertFalse(slurs.hateful("", "   ", None))  # type: ignore[arg-type]

    def test_it_reads_the_guards_own_hate_terms(self):
        hate = {t for e in LEXICON if e.category == "hate" for t in e.terms}
        self.assertIn("subhuman", hate)
        self.assertTrue(all(slurs.hateful(f"they said {t} on air") for t in sorted(hate)))


if __name__ == "__main__":
    unittest.main()
