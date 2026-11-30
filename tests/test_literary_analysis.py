import unittest

from tools.literary_analysis import (
    infer_rhyme_scheme_from_marked_endings,
    inspect_text,
    stress_rhyme_signature,
)


class LiteraryAnalysisTests(unittest.TestCase):
    def test_syllable_count_is_vowel_count(self) -> None:
        self.assertEqual(inspect_text("Ма-ма\nлес"), {
            "line_count": 2,
            "word_count": 2,
            "syllable_count_by_line": [2, 1],
            "line_end_words": ["ма-ма", "лес"],
        })

    def test_line_end_word_ignores_punctuation(self) -> None:
        self.assertEqual(inspect_text("Солнце вышло!\nНебо ясно.")["line_end_words"], [
            "вышло", "ясно"
        ])

    def test_stress_tail_requires_evidence(self) -> None:
        self.assertEqual(stress_rhyme_signature("молоко"), None)
        self.assertEqual(stress_rhyme_signature("берёза"), "ёза")
        self.assertEqual(stress_rhyme_signature("вам"), "ам")

    def test_scheme_uses_only_marked_stress(self) -> None:
        self.assertEqual(
            infer_rhyme_scheme_from_marked_endings(["вам", "отда\u0301м", "нам"]),
            "AAA",
        )
        self.assertIsNone(
            infer_rhyme_scheme_from_marked_endings(["молоко", "берёза"])
        )


if __name__ == "__main__":
    unittest.main()
