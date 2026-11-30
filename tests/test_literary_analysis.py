import unittest

from tools.literary_analysis import (
    infer_meter,
    inspect_text,
    line_stress_pattern,
    parse_stressed_word,
    rhyme_key_from_token,
)


class LiteraryAnalysisTests(unittest.TestCase):
    def test_syllable_count_is_vowel_count(self) -> None:
        self.assertEqual(
            inspect_text("Ма-ма\nлес"),
            {
                "line_count": 2,
                "word_count": 2,
                "syllable_count_by_line": [2, 1],
                "line_end_words": ["ма-ма", "лес"],
            },
        )

    def test_line_end_word_ignores_punctuation(self) -> None:
        self.assertEqual(
            inspect_text("Солнце вышло!\nНебо ясно.")["line_end_words"],
            ["вышло", "ясно"],
        )

    def test_ruaccent_marker_becomes_syllable_index(self) -> None:
        self.assertEqual(parse_stressed_word("двер+и"), ("двери", 1, 2))
        self.assertEqual(parse_stressed_word("берёза"), ("берёза", 1, 3))

    def test_function_word_is_unstressed_only_for_monosyllables(self) -> None:
        self.assertEqual(parse_stressed_word("на"), ("на", None, 1))
        self.assertEqual(parse_stressed_word("дом"), ("дом", 0, 1))
        self.assertEqual(parse_stressed_word("молоко"), ("молоко", None, 3))

    def test_line_pattern_keeps_function_word_and_marks_content_stress(self) -> None:
        pattern, known, total = line_stress_pattern(
            "на двер+и вис+ит зам+ок"
        )
        self.assertEqual(pattern, "0010101")
        self.assertEqual(known, 7)
        self.assertEqual(total, 7)

    def test_iamb_candidate_is_detected_from_repeated_lines(self) -> None:
        result = infer_meter(["0101010101"] * 4)
        self.assertEqual(result["meter_candidate"], "ямб")
        self.assertEqual(result["meter_analysis_status"], "machine_candidate")
        self.assertGreaterEqual(result["meter_candidate_confidence"], 0.74)

    def test_trochee_candidate_is_detected_from_repeated_lines(self) -> None:
        result = infer_meter(["1010101010"] * 4)
        self.assertEqual(result["meter_candidate"], "хорей")

    def test_ambiguous_stress_does_not_force_a_meter(self) -> None:
        result = infer_meter(["01??????01", "01??????01", "01??????01"])
        self.assertIsNone(result["meter_candidate"])
        self.assertEqual(result["meter_analysis_status"], "insufficient_stress_data")

    def test_rhyme_key_handles_final_devoicing_and_stressed_tail(self) -> None:
        rad, _, _ = rhyme_key_from_token("р+ад")
        brat, _, _ = rhyme_key_from_token("бр+ат")
        self.assertEqual(rad, "a.t")
        self.assertEqual(rad, brat)

    def test_rhyme_key_distinguishes_vowel_quality(self) -> None:
        dom, _, _ = rhyme_key_from_token("д+ом")
        sam, _, _ = rhyme_key_from_token("с+ам")
        self.assertEqual(dom, "o.m")
        self.assertEqual(sam, "a.m")
        self.assertNotEqual(dom, sam)

    def test_rhyme_key_preserves_identical_soft_consonant_endings(self) -> None:
        doch, _, _ = rhyme_key_from_token("д+очь")
        noch, _, _ = rhyme_key_from_token("н+очь")
        self.assertEqual(doch, "o.ch")
        self.assertEqual(doch, noch)


if __name__ == "__main__":
    unittest.main()
