import unittest

import hinglish
import app


class HinglishTranscriptionNormalizationTests(unittest.TestCase):
    def test_whisper_prompt_covers_sung_hinglish_lyrics_without_guessing(self):
        prompt = app.HINGLISH_WHISPER_PROMPT
        self.assertIn("गाने के lyrics", prompt)
        self.assertIn("दोहराए गए मुखड़े", prompt)
        self.assertIn("अनुमान से न भरें", prompt)

    def test_corrects_observed_proper_noun_and_romanized_errors(self):
        self.assertEqual(hinglish.standardize_spelling("ashtavakr"), "Ashtavakra")
        self.assertEqual(hinglish.standardize_spelling("aashchary"), "aashcharya")
        self.assertEqual(hinglish.standardize_spelling("najron"), "nazron")
        self.assertEqual(hinglish.standardize_spelling("ijjat"), "izzat")

    def test_devanagari_transliteration_preserves_common_hindi_names(self):
        self.assertEqual(
            hinglish.devanagari_to_hinglish("अष्टावक्र, आश्चर्य, इज्जत"),
            "Ashtavakra, aashcharya, izzat",
        )

    def test_spelling_correction_preserves_punctuation_and_case(self):
        self.assertEqual(hinglish.standardize_spelling("Ashtavakr,"), "Ashtavakra,")
        self.assertEqual(hinglish.standardize_spelling("NAJRON!"), "NAZRON!")
        self.assertEqual(hinglish.standardize_spelling("unknown?"), "unknown?")


if __name__ == "__main__":
    unittest.main()
