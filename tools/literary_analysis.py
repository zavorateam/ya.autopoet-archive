from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
import statistics
import sys
import unicodedata
from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from typing import Any

ANALYSIS_VERSION = "0.3.0"
VOWELS = frozenset("аеёиоуыэюя")
ACCENT = "\u0301"
WORD_RE = re.compile(r"[^\W_]+(?:-[^\W_]+)*", re.UNICODE)
FUNCTION_WORDS = frozenset([
    "а", "без", "бы", "в", "во", "до", "для", "за", "и", "из", "изо",
    "к", "ко", "ли", "ль", "на", "над", "не", "ни", "о", "об", "обо",
    "от", "по", "под", "при", "про", "с", "со", "у", "через", "же", "то",
])
METRES: dict[str, tuple[int, int]] = {
    "trochee": (2, 0), "iamb": (2, 1), "dactyl": (3, 0),
    "amphibrach": (3, 1), "anapest": (3, 2),
}
VALID_PROVENANCE = {"confirmed", "partial_match", "candidate", "publisher_attributed"}
TRAINING_RIGHTS = {"public_domain", "licensed", "permission_granted"}
CSV_COLUMNS = (
    "schema_version", "id", "text", "text_path", "source_archive", "source_ids", "source_urls",
    "line_evidence", "provenance_status", "content_kind", "form", "form_analysis_status",
    "line_count", "word_count", "syllable_count_by_line", "line_end_words", "meter",
    "meter_analysis_status", "rhyme_scheme", "rhyme_type", "rhyme_analysis_status",
    "source_records", "source_page", "source_page_end", "source_block", "transcription_status",
    "uniqueness_status", "rights_status", "rights_scope", "eligible_for_training",
    "literary_annotation_note", "notes",
)


def clean_lines(text: str) -> list[str]:
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    return [line.strip() for line in normalized.split("\n") if line.strip()]


def split_stanzas(text: str) -> list[list[str]]:
    result: list[list[str]] = []
    current: list[str] = []
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    for raw in normalized.split("\n"):
        line = raw.strip()
        if line:
            current.append(line)
        elif current:
            result.append(current)
            current = []
    if current:
        result.append(current)
    return result


def words(text: str) -> list[str]:
    return WORD_RE.findall(text)


def inspect_text(text: str) -> dict[str, Any]:
    stanzas = split_stanzas(text)
    lines = [line for stanza in stanzas for line in stanza]
    endings: list[str | None] = []
    syllables: list[int] = []
    word_count = 0
    for line in lines:
        tokens = words(line)
        word_count += len(tokens)
        endings.append(tokens[-1].casefold() if tokens else None)
        syllables.append(sum(char.casefold() in VOWELS for char in line))
    return {
        "line_count": len(lines), "word_count": word_count,
        "syllable_count_by_line": syllables, "line_end_words": endings,
        "stanza_line_counts": [len(stanza) for stanza in stanzas],
    }


def _strip_word(word: str) -> str:
    value = unicodedata.normalize("NFC", word.casefold())
    return value.strip(".,!?;:()[]{}«»\"'“”‘’—–- ")


def stressed_syllable_index(word: str) -> int | None:
    """Use explicit +/acute/ё stress markers; accept an unambiguous monosyllable."""
    value = _strip_word(word)
    index = 0
    marked: set[int] = set()
    plus_pending = False
    for position, char in enumerate(value):
        if char == "+":
            plus_pending = True
            continue
        if char in VOWELS:
            if plus_pending or char == "ё":
                marked.add(index)
            if position + 1 < len(value) and value[position + 1] == ACCENT:
                marked.add(index)
            index += 1
            plus_pending = False
        elif char == ACCENT:
            continue
        elif not char.isalpha() and char not in "-–—":
            plus_pending = False
    if len(marked) == 1:
        return next(iter(marked))
    if not marked and index == 1:
        return 0
    return None


def _marked_words(line: str) -> list[str]:
    output: list[str] = []
    current: list[str] = []
    for char in line:
        if (
            char.isalpha()
            or unicodedata.category(char).startswith("M")
            or (char == "+" and current)
            or (char == "-" and current)
        ):
            current.append(char)
        else:
            if current:
                output.append("".join(current).strip("-"))
                current = []
    if current:
        output.append("".join(current).strip("-"))
    return [token for token in output if token]


def stress_pattern_for_line(
    source: str, marked: str | None = None
) -> tuple[list[bool | None], int, int]:
    source_words = words(source)
    marked_words = _marked_words(marked if marked is not None else source)
    total = sum(sum(char.casefold() in VOWELS for char in word) for word in source_words)
    if len(source_words) != len(marked_words):
        return [], 0, total
    pattern: list[bool | None] = []
    known = 0
    for source_word, marked_word in zip(source_words, marked_words, strict=True):
        count = sum(char.casefold() in VOWELS for char in source_word)
        if count == 0:
            continue
        stress = stressed_syllable_index(marked_word)
        if count == 1:
            pattern.append(_strip_word(source_word) not in FUNCTION_WORDS)
            known += 1
        elif stress is not None and 0 <= stress < count:
            pattern.extend(i == stress for i in range(count))
            known += count
        else:
            pattern.extend([None] * count)
    return pattern, known, total


def _meter_score(patterns: Sequence[Sequence[bool | None]], foot: int, phase: int) -> float:
    true_positive = false_positive = false_negative = 0
    for pattern in patterns:
        for index, observed in enumerate(pattern):
            if observed is None:
                continue
            expected = index % foot == phase
            if observed and expected:
                true_positive += 1
            elif observed:
                false_positive += 1
            elif expected:
                false_negative += 1
    denominator = 2 * true_positive + false_positive + false_negative
    return (2 * true_positive / denominator) if denominator else 0.0


def analyze_meter(text: str, accented_text: str | None = None) -> dict[str, Any]:
    lines = clean_lines(text)
    marked_lines = clean_lines(accented_text) if accented_text is not None else lines
    if len(lines) != len(marked_lines):
        return {"value": None, "status": "invalid_accented_text_line_count", "confidence": None,
                "candidates": [], "known_syllables": 0, "total_syllables": 0}
    patterns: list[list[bool | None]] = []
    known_total = total = 0
    for source, marked in zip(lines, marked_lines, strict=True):
        pattern, known, count = stress_pattern_for_line(source, marked)
        patterns.append(pattern)
        known_total += known
        total += count
    coverage = known_total / total if total else 0.0
    usable = sum(
        bool(pattern) and sum(value is not None for value in pattern) / len(pattern) >= 0.8
        for pattern in patterns
    )
    if coverage < 0.85 or usable < 3:
        return {"value": None, "status": "insufficient_stress_evidence", "confidence": round(coverage, 3),
                "candidates": [], "known_syllables": known_total, "total_syllables": total}
    candidates: list[dict[str, str | float]] = [
        {"meter": name, "score": round(_meter_score(patterns, foot, phase), 3)}
        for name, (foot, phase) in METRES.items()
    ]
    candidates.sort(key=lambda item: (-float(item["score"]), str(item["meter"])))
    confidence = float(candidates[0]["score"])
    margin = confidence - float(candidates[1]["score"])
    value = str(candidates[0]["meter"]) if confidence >= 0.72 and margin >= 0.08 else None
    return {"value": value, "status": "automated_candidate" if value else "ambiguous",
            "confidence": round(confidence, 3), "margin": round(margin, 3),
            "candidates": candidates, "known_syllables": known_total, "total_syllables": total}


def stress_rhyme_signature(word: str) -> str | None:
    value = unicodedata.normalize("NFC", _strip_word(word))
    if value in FUNCTION_WORDS:
        return None
    stress = stressed_syllable_index(value)
    if stress is None:
        return None
    syllable = 0
    start: int | None = None
    for position, char in enumerate(value):
        if char in VOWELS:
            if syllable == stress:
                start = position
                break
            syllable += 1
    if start is None:
        return None
    return value[start:].replace("+", "").replace(ACCENT, "")


def _rhyme_gender(word: str) -> str | None:
    value = _strip_word(word)
    stress = stressed_syllable_index(value)
    syllables = sum(char in VOWELS for char in value)
    if stress is None:
        return None
    trailing = syllables - stress - 1
    return {0: "masculine", 1: "feminine", 2: "dactylic"}.get(trailing, "hyperdactylic")


def analyze_rhyme(text: str, accented_text: str | None = None) -> dict[str, Any]:
    lines = clean_lines(text)
    marked_lines = clean_lines(accented_text) if accented_text is not None else lines
    if len(lines) != len(marked_lines):
        return {"scheme": None, "type": None, "status": "invalid_accented_text_line_count", "endings": [], "groups": []}
    endings: list[dict[str, Any]] = []
    signatures: list[str] = []
    for source, marked in zip(lines, marked_lines, strict=True):
        source_words = words(source)
        marked_words = _marked_words(marked)
        if not source_words or len(source_words) != len(marked_words):
            endings.append({"word": None, "signature": None, "gender": None})
            signatures.append("")
            continue
        ending = source_words[-1]
        marked_ending = marked_words[-1]
        signature = stress_rhyme_signature(marked_ending)
        endings.append({"word": ending, "signature": signature, "gender": _rhyme_gender(marked_ending)})
        signatures.append(signature or "")
    if not signatures or any(not item for item in signatures):
        return {"scheme": None, "type": None, "status": "insufficient_stress_evidence", "endings": endings, "groups": []}
    labels: dict[str, str] = {}
    pattern: list[str] = []
    for signature in signatures:
        if signature not in labels:
            if len(labels) >= 26:
                return {"scheme": None, "type": None, "status": "too_many_distinct_endings", "endings": endings, "groups": []}
            labels[signature] = chr(ord("A") + len(labels))
        pattern.append(labels[signature])
    groups = [
        {"label": label, "line_numbers": [i + 1 for i, value in enumerate(pattern) if value == label]}
        for label in sorted(set(pattern))
    ]
    if not any(len(group["line_numbers"]) >= 2 for group in groups):
        return {"scheme": None, "type": None, "status": "no_exact_orthographic_rhyme_detected", "endings": endings, "groups": groups}
    return {"scheme": "".join(pattern), "type": "exact_orthographic", "status": "automated_candidate",
            "endings": endings, "groups": groups}


def _preserve_manual(row: dict[str, Any], kind: str, computed: dict[str, Any]) -> dict[str, Any]:
    key = "meter" if kind == "meter" else "rhyme_scheme"
    status_key = "meter_analysis_status" if kind == "meter" else "rhyme_analysis_status"
    status = row.get(status_key)
    value = row.get(key)
    if value is not None and status in {"manual_annotation", "verified_annotation", "source_described"}:
        result = dict(computed)
        if kind == "meter":
            result["value"] = value
        else:
            result["scheme"] = value
            result["type"] = row.get("rhyme_type")
        result["status"] = status
        return result
    return computed


def extract_feature_record(row: dict[str, Any]) -> dict[str, Any]:
    record_id = str(row.get("id", ""))
    text = row.get("text")
    if not isinstance(text, str) or not text.strip():
        return {"id": record_id, "text_status": "metadata_only", "analysis_version": ANALYSIS_VERSION,
                "line_count": None, "word_count": None, "stanza_line_counts": [], "syllable_count_by_line": [],
                "syllable_min": None, "syllable_max": None, "syllable_mean": None, "syllable_median": None,
                "syllable_isosyllabic": None, "repeated_line_count": None, "line_end_words": [],
                "meter": {"value": None, "status": "text_unavailable", "confidence": None, "candidates": []},
                "rhyme": {"scheme": None, "type": None, "status": "text_unavailable", "endings": [], "groups": []}}
    structure = inspect_text(text)
    counts = structure["syllable_count_by_line"]
    lines = clean_lines(text)
    repeated = sum(count - 1 for count in Counter(line.casefold() for line in lines).values() if count > 1)
    accented_text = row.get("accented_text")
    if not isinstance(accented_text, str):
        accented_text = None
    meter = _preserve_manual(row, "meter", analyze_meter(text, accented_text))
    rhyme = _preserve_manual(row, "rhyme", analyze_rhyme(text, accented_text))
    return {"id": record_id, "text_status": "full_text", "analysis_version": ANALYSIS_VERSION,
            "line_count": structure["line_count"], "word_count": structure["word_count"],
            "stanza_line_counts": structure["stanza_line_counts"], "syllable_count_by_line": counts,
            "syllable_min": min(counts) if counts else None, "syllable_max": max(counts) if counts else None,
            "syllable_mean": round(statistics.fmean(counts), 2) if counts else None,
            "syllable_median": statistics.median(counts) if counts else None,
            "syllable_isosyllabic": len(set(counts)) <= 1 if counts else None,
            "repeated_line_count": repeated, "line_end_words": structure["line_end_words"],
            "meter": meter, "rhyme": rhyme}


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    with path.open(encoding="utf-8") as handle:
        for number, line in enumerate(handle, 1):
            if not line.strip():
                continue
            value = json.loads(line)
            if not isinstance(value, dict):
                raise TypeError(f"{path}:{number}: each JSONL item must be an object")
            rows.append(value)
    return rows


def write_jsonl(rows: Sequence[dict[str, Any]], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n")


def _csv_value(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def export_dataset_csv(rows: Sequence[dict[str, Any]], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=CSV_COLUMNS, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({key: _csv_value(row.get(key)) for key in CSV_COLUMNS})


def export_features_csv(rows: Sequence[dict[str, Any]], path: Path) -> None:
    columns = ("id", "text_status", "line_count", "word_count", "stanza_line_counts", "syllable_count_by_line",
               "syllable_min", "syllable_max", "syllable_mean", "syllable_median", "syllable_isosyllabic",
               "meter_value", "meter_status", "meter_confidence", "rhyme_scheme", "rhyme_type", "rhyme_status")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns)
        writer.writeheader()
        for row in rows:
            meter = row["meter"]
            rhyme = row["rhyme"]
            writer.writerow({"id": row["id"], "text_status": row["text_status"], "line_count": row["line_count"],
                             "word_count": row["word_count"], "stanza_line_counts": _csv_value(row["stanza_line_counts"]),
                             "syllable_count_by_line": _csv_value(row["syllable_count_by_line"]),
                             "syllable_min": row["syllable_min"], "syllable_max": row["syllable_max"],
                             "syllable_mean": row["syllable_mean"], "syllable_median": row["syllable_median"],
                             "syllable_isosyllabic": row["syllable_isosyllabic"], "meter_value": meter.get("value"),
                             "meter_status": meter.get("status"), "meter_confidence": meter.get("confidence"),
                             "rhyme_scheme": rhyme.get("scheme"), "rhyme_type": rhyme.get("type"),
                             "rhyme_status": rhyme.get("status")})


def validate_dataset(rows: Sequence[dict[str, Any]]) -> list[str]:
    errors: list[str] = []
    ids: set[str] = set()
    hashes: dict[str, str] = {}
    for number, row in enumerate(rows, 1):
        record_id = row.get("id")
        if not isinstance(record_id, str) or not record_id:
            errors.append(f"row {number}: missing id")
        elif record_id in ids:
            errors.append(f"{record_id}: duplicate id")
        else:
            ids.add(record_id)
        if row.get("provenance_status") not in VALID_PROVENANCE:
            errors.append(f"{record_id}: invalid provenance_status")
        text = row.get("text")
        if isinstance(text, str) and text.strip():
            actual = inspect_text(text)
            for field in ("line_count", "word_count", "syllable_count_by_line", "line_end_words"):
                if row.get(field) != actual[field]:
                    errors.append(f"{record_id}: {field} does not match the text")
            if row.get("text_path") is None:
                errors.append(f"{record_id}: full-text record has no text_path")
            normalized = "\n".join(clean_lines(text)).casefold()
            digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()
            if digest in hashes:
                errors.append(f"{record_id}: duplicate normalized text with {hashes[digest]}")
            else:
                hashes[digest] = str(record_id)
        elif text is None:
            if not row.get("transcription_status"):
                errors.append(f"{record_id}: metadata-only record has no transcription_status")
            if row.get("eligible_for_training") is True:
                errors.append(f"{record_id}: metadata-only record cannot be training-eligible")
        else:
            errors.append(f"{record_id}: text must be non-empty string or null")
        if row.get("eligible_for_training") is True:
            if row.get("provenance_status") != "confirmed":
                errors.append(f"{record_id}: training requires confirmed provenance")
            if row.get("rights_status") not in TRAINING_RIGHTS:
                errors.append(f"{record_id}: training requires separately cleared rights")
            if not isinstance(text, str) or not text.strip():
                errors.append(f"{record_id}: training requires full text")
        if row.get("meter") is not None and row.get("meter_analysis_status") not in {
            "manual_annotation", "verified_annotation", "source_described", "automated_candidate"
        }:
            errors.append(f"{record_id}: meter value lacks annotation status")
        if row.get("rhyme_scheme") is not None and row.get("rhyme_analysis_status") not in {
            "manual_annotation", "verified_annotation", "source_described", "automated_candidate"
        }:
            errors.append(f"{record_id}: rhyme value lacks annotation status")
    return errors


def validate_dataset_csv(rows: Sequence[dict[str, Any]], path: Path) -> list[str]:
    if not path.is_file():
        return [f"CSV not found: {path}"]
    errors: list[str] = []
    with path.open(encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        header = reader.fieldnames or []
        stored = list(reader)
    missing = [column for column in CSV_COLUMNS if column not in header]
    if missing:
        errors.append("CSV missing columns: " + ", ".join(missing))
    if len(stored) != len(rows):
        errors.append(f"CSV row count mismatch: {len(stored)} != {len(rows)}")
        return errors
    critical_columns = (
        "id", "text", "provenance_status", "form", "rights_status",
        "rights_scope", "eligible_for_training",
    )
    for index, (csv_row, source_row) in enumerate(zip(stored, rows, strict=True), 1):
        for column in critical_columns:
            if column not in header:
                continue
            if csv_row.get(column, "") != _csv_value(source_row.get(column)):
                errors.append(f"CSV row {index} ({source_row.get('id')}): {column} mismatch")
    return errors

def validate_feature_rows(dataset: Sequence[dict[str, Any]], stored: Sequence[dict[str, Any]]) -> list[str]:
    expected = [extract_feature_record(row) for row in dataset]
    errors: list[str] = []
    if len(stored) != len(expected):
        errors.append(f"feature row count mismatch: {len(stored)} != {len(expected)}")
    for index, (actual, computed) in enumerate(zip(stored, expected), 1):
        if actual != computed:
            errors.append(f"feature row {index} ({computed['id']}): stale or modified extraction")
    return errors


def command_extract(args: argparse.Namespace) -> int:
    rows = load_jsonl(args.dataset)
    errors = validate_dataset(rows)
    if errors:
        for error in errors:
            print(f"ERROR: {error}", file=sys.stderr)
        return 1
    features = [extract_feature_record(row) for row in rows]
    write_jsonl(features, args.output)
    if args.csv:
        export_features_csv(features, args.csv)
    full = sum(row["text_status"] == "full_text" for row in features)
    meter = sum(row["meter"]["value"] is not None for row in features)
    rhyme = sum(row["rhyme"]["scheme"] is not None for row in features)
    print(f"Extracted {len(features)} records: {full} full-text; {len(features) - full} metadata-only")
    print(f"Meter annotations: {meter}; rhyme schemes: {rhyme}")
    return 0


def command_validate(args: argparse.Namespace) -> int:
    rows = load_jsonl(args.dataset)
    errors = validate_dataset(rows)
    if args.csv:
        errors.extend(validate_dataset_csv(rows, args.csv))
    if args.features:
        errors.extend(validate_feature_rows(rows, load_jsonl(args.features)))
    full = sum(isinstance(row.get("text"), str) for row in rows)
    print(f"Records: {len(rows)}; full-text: {full}; metadata-only: {len(rows) - full}")
    for error in errors:
        print(f"ERROR: {error}", file=sys.stderr)
    print("Validation: " + ("PASS" if not errors else "FAIL"))
    return 1 if errors else 0


def command_export_csv(args: argparse.Namespace) -> int:
    rows = load_jsonl(args.dataset)
    errors = validate_dataset(rows)
    if errors:
        for error in errors:
            print(f"ERROR: {error}", file=sys.stderr)
        return 1
    export_dataset_csv(rows, args.output)
    return 0


def make_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Extract and validate literary features for Yandex Autopoet texts.")
    commands = parser.add_subparsers(dest="command", required=True)
    extract = commands.add_parser("extract")
    extract.add_argument("dataset", type=Path)
    extract.add_argument("--output", type=Path, required=True)
    extract.add_argument("--csv", type=Path)
    extract.set_defaults(func=command_extract)
    validate = commands.add_parser("validate")
    validate.add_argument("dataset", type=Path)
    validate.add_argument("--csv", type=Path)
    validate.add_argument("--features", type=Path)
    validate.set_defaults(func=command_validate)
    export = commands.add_parser("export-csv")
    export.add_argument("dataset", type=Path)
    export.add_argument("output", type=Path)
    export.set_defaults(func=command_export_csv)
    return parser


def main() -> int:
    args = make_parser().parse_args()
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
