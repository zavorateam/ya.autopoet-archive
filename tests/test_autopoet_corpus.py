import unittest

from tools.autopoet_corpus import (
    SourceTextParser,
    _check_url,
    line_match,
    normalize_line,
)


class CorpusComparisonTests(unittest.TestCase):
    def test_normalization_is_comparison_only(self) -> None:
        self.assertEqual(normalize_line("Ёж, идёт!"), normalize_line("еж идет"))

    def test_html_parser_keeps_block_boundaries(self) -> None:
        parser = SourceTextParser()
        parser.feed(
            "<article><p>Первая строка</p><p>Вторая<br>третья</p></article>"
        )
        self.assertEqual(parser.result(), ["Первая строка", "Вторая", "третья"])

    def test_exact_ordered_match(self) -> None:
        result = line_match(
            ["строка один", "строка два", "строка три"],
            ["заголовок", "строка один", "строка два", "строка три", "подвал"],
        )
        self.assertEqual(result["matched_line_count"], 3)
        self.assertEqual(result["candidate_coverage"], 1.0)
        self.assertEqual(result["max_contiguous_match"], 3)

    def test_partial_match_reports_coverage(self) -> None:
        result = line_match(
            ["лишняя", "строка один", "строка два", "строка три"],
            ["страница", "строка один", "строка два", "строка три"],
        )
        self.assertEqual(result["matched_line_count"], 3)
        self.assertEqual(result["candidate_coverage"], 0.75)

    def test_reordered_lines_are_not_full_match(self) -> None:
        result = line_match(
            ["строка один", "строка два", "строка три"],
            ["строка три", "строка два", "строка один"],
        )
        self.assertLess(result["matched_line_count"], 3)

    def test_allowlisted_https_url_is_accepted(self) -> None:
        parsed = _check_url("https://daily.afisha.ru/archive/example")
        self.assertEqual(parsed.hostname, "daily.afisha.ru")

    def test_plain_http_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            _check_url("http://daily.afisha.ru/archive/example")

    def test_unknown_host_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            _check_url("https://attacker.example/payload")


if __name__ == "__main__":
    unittest.main()
