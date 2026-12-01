import unittest

from tools.literary_analysis import (
    analyze_meter,
    analyze_rhyme,
    extract_feature_record,
    inspect_text,
    split_stanzas,
    stress_rhyme_signature,
    stressed_syllable_index,
    validate_feature_rows,
)


class LiteraryAnalysisTests(unittest.TestCase):
    def test_syllable_count_is_vowel_count_and_stanzas_are_preserved(self) -> None:
        text = "Ма-ма\nлес\n\nтишина"
        self.assertEqual(inspect_text(text), {
            "line_count": 3,
            "word_count": 3,
            "syllable_count_by_line": [2, 1, 3],
            "line_end_words": ["ма-ма", "лес", "тишина"],
            "stanza_line_counts": [2, 1],
        })
        self.assertEqual(split_stanzas(text), [["Ма-ма", "лес"], ["тишина"]])

    def test_line_end_word_ignores_punctuation(self) -> None:
        self.assertEqual(inspect_text("Солнце вышло!\nНебо ясно.")["line_end_words"], ["вышло", "ясно"])

    def test_multisyllabic_stress_requires_explicit_evidence(self) -> None:
        self.assertIsNone(stressed_syllable_index("молоко"))
        self.assertEqual(stressed_syllable_index("берёза"), 1)
        self.assertEqual(stressed_syllable_index("отда\u0301м"), 1)
        self.assertEqual(stressed_syllable_index("отд+ам"), 1)
        self.assertEqual(stressed_syllable_index("вам"), 0)

    def test_rhyme_tail_uses_stressed_vowel_not_last_letters(self) -> None:
        self.assertEqual(stress_rhyme_signature("вам"), "ам")
        self.assertEqual(stress_rhyme_signature("отда\u0301м"), "ам")
        self.assertEqual(stress_rhyme_signature("берёза"), "ёза")
        self.assertIsNone(stress_rhyme_signature("молоко"))

    def test_meter_is_not_guessed_without_stress_evidence(self) -> None:
        result = analyze_meter("мама мама мама\nмама мама мама\nмама мама мама")
        self.assertIsNone(result["value"])
        self.assertEqual(result["status"], "insufficient_stress_evidence")

    def test_meter_detects_iamb_from_explicit_stresses(self) -> None:
        source = "мама мама мама\nмама мама мама\nмама мама мама"
        accented = "мама\u0301 мама\u0301 мама\u0301\nмама\u0301 мама\u0301 мама\u0301\nмама\u0301 мама\u0301 мама\u0301"
        result = analyze_meter(source, accented)
        self.assertEqual(result["value"], "iamb")
        self.assertEqual(result["status"], "automated_candidate")
        self.assertEqual(result["confidence"], 1.0)

    def test_meter_detects_trochee_from_explicit_stresses(self) -> None:
        source = "мама мама мама\nмама мама мама\nмама мама мама"
        accented = "ма\u0301ма ма\u0301ма ма\u0301ма\nма\u0301ма ма\u0301ма ма\u0301ма\nма\u0301ма ма\u0301ма ма\u0301ма"
        result = analyze_meter(source, accented)
        self.assertEqual(result["value"], "trochee")
        self.assertEqual(result["status"], "automated_candidate")

    def test_rhyme_scheme_uses_stressed_tail(self) -> None:
        result = analyze_rhyme("вам\nотдам\nнам\nдождь", "вам\nотда\u0301м\nнам\nдождь")
        self.assertEqual(result["scheme"], "AAAB")
        self.assertEqual(result["type"], "exact_orthographic")
        self.assertEqual(result["status"], "automated_candidate")

    def test_rhyme_is_not_guessed_when_end_word_stress_is_unknown(self) -> None:
        result = analyze_rhyme("дорога\nмолоко\nберёза")
        self.assertIsNone(result["scheme"])
        self.assertEqual(result["status"], "insufficient_stress_evidence")

    def test_function_word_does_not_create_false_rhyme(self) -> None:
        self.assertIsNone(stress_rhyme_signature("на"))

    def test_feature_record_preserves_manual_rhyme_annotation(self) -> None:
        row = {"id": "limerick", "text": "вам\nотдам\nшафран\nереван\nвыпускникам",
               "rhyme_scheme": "AABBA", "rhyme_type": None,
               "rhyme_analysis_status": "manual_annotation"}
        result = extract_feature_record(row)
        self.assertEqual(result["rhyme"]["scheme"], "AABBA")
        self.assertEqual(result["rhyme"]["status"], "manual_annotation")

    def test_feature_validator_detects_stale_annotation(self) -> None:
        dataset = [{"id": "x", "text": "мама\nпапа"}]
        expected = [extract_feature_record(dataset[0])]
        self.assertEqual(validate_feature_rows(dataset, expected), [])
        changed = [dict(expected[0], word_count=100)]
        self.assertTrue(validate_feature_rows(dataset, changed))

    def test_en_dash_separates_words_like_legacy_dataset(self) -> None:
        result = inspect_text("она по–русски плохо знала" + chr(10) + "ситилинк интернет–магазин")
        self.assertEqual(result["word_count"], 8)
        self.assertEqual(result["line_end_words"], ["знала", "магазин"])


if __name__ == "__main__":
    unittest.main()
