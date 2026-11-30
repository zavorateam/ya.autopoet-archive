from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import unicodedata
from collections.abc import Sequence
from pathlib import Path
from typing import Any

VOWELS = frozenset("аеёиоуыэюя")
WORD_PATTERN = re.compile(r"[^\W_]+(?:-[^\W_]+)*", re.UNICODE)
ACUTE = "\u0301"
CSV_COLUMNS = (
    "id", "text", "text_path", "provenance_status", "content_kind", "form",
    "form_analysis_status", "line_count", "word_count", "syllable_count_by_line",
    "line_end_words", "meter", "meter_analysis_status", "rhyme_scheme", "rhyme_type",
    "rhyme_analysis_status", "source_ids", "source_records", "source_page",
    "source_block", "transcription_status", "uniqueness_status", "rights_status",
    "eligible_for_training", "literary_annotation_note", "notes",
)
VALID_PROVENANCE = {"confirmed", "partial_match", "candidate", "publisher_attributed"}
TRAINING_RIGHTS = {"public_domain", "licensed", "permission_granted"}


def nonempty_lines(text: str) -> list[str]:
    return [line.strip() for line in text.replace("\r\n", "\n").split("\n") if line.strip()]


def inspect_text(text: str) -> dict[str, Any]:
    """Return structural facts only; do not infer metre or rhyme from vowel counts."""
    lines = nonempty_lines(text)
    endings: list[str | None] = []
    syllables: list[int] = []
    total_words = 0
    for line in lines:
        words = WORD_PATTERN.findall(line)
        total_words += len(words)
        endings.append(words[-1].casefold() if words else None)
        syllables.append(sum(char.casefold() in VOWELS for char in line))
    return {
        "line_count": len(lines),
        "word_count": total_words,
        "syllable_count_by_line": syllables,
        "line_end_words": endings,
    }


def stress_rhyme_signature(word: str) -> str | None:
    """Get the phonetic tail from an explicitly marked stressed vowel.

    A single-syllable word is treated as stressed. In multisyllabic words,
    only ё or an acute accent (U+0301) is accepted as stress evidence.
    """
    normalized = unicodedata.normalize("NFC", word.casefold()).strip(".,!?;:()«»\"'—–-")
    positions: list[int] = []
    syllables = sum(char in VOWELS for char in normalized)
    for index, char in enumerate(normalized):
        if char == "ё" or (
            char in VOWELS and index + 1 < len(normalized) and normalized[index + 1] == ACUTE
        ):
            positions.append(index)
    if len(positions) == 1:
        start = positions[0]
    elif not positions and syllables == 1:
        start = next((i for i, char in enumerate(normalized) if char in VOWELS), -1)
    else:
        return None
    if start < 0:
        return None
    tail = normalized[start:].replace(ACUTE, "")
    return tail or None


def infer_rhyme_scheme_from_marked_endings(endings: Sequence[str]) -> str | None:
    """Infer a rhyme pattern only when every line ending has stress evidence."""
    labels: dict[str, str] = {}
    pattern: list[str] = []
    next_label = 0
    for ending in endings:
        signature = stress_rhyme_signature(ending)
        if signature is None:
            return None
        if signature not in labels:
            if next_label >= 26:
                return None
            labels[signature] = chr(ord("A") + next_label)
            next_label += 1
        pattern.append(labels[signature])
    return "".join(pattern) if pattern else None


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    with path.open(encoding="utf-8") as handle:
        for line_number, line in enumerate(handle, 1):
            if not line.strip():
                continue
            try:
                value = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"{path}:{line_number}: invalid JSON: {exc}") from exc
            if not isinstance(value, dict):
                raise TypeError(f"{path}:{line_number}: JSONL item must be an object")
            rows.append(value)
    return rows


def validate_rows(rows: Sequence[dict[str, Any]]) -> list[str]:
    errors: list[str] = []
    identifiers: set[str] = set()
    content_hashes: dict[str, str] = {}
    for index, row in enumerate(rows, 1):
        record_id = row.get("id")
        if not isinstance(record_id, str) or not record_id:
            errors.append(f"row {index}: missing id")
        elif record_id in identifiers:
            errors.append(f"{record_id}: duplicate id")
        else:
            identifiers.add(record_id)

        status = row.get("provenance_status")
        if status not in VALID_PROVENANCE:
            errors.append(f"{record_id}: invalid provenance_status {status!r}")

        text = row.get("text")
        if text is None:
            if not row.get("transcription_status"):
                errors.append(f"{record_id}: metadata-only record needs transcription_status")
            if row.get("eligible_for_training") is True:
                errors.append(f"{record_id}: metadata-only record cannot be training-eligible")
        elif isinstance(text, str) and text.strip():
            metrics = inspect_text(text)
            for key, actual in metrics.items():
                if row.get(key) != actual:
                    errors.append(
                        f"{record_id}: {key} mismatch (stored={row.get(key)!r}, actual={actual!r})"
                    )
            digest = __import__("hashlib").sha256(text.encode("utf-8")).hexdigest()
            previous = content_hashes.get(digest)
            if previous is not None:
                errors.append(f"{record_id}: duplicate text content with {previous}")
            else:
                content_hashes[digest] = str(record_id)
        else:
            errors.append(f"{record_id}: text must be a non-empty string or null")

        if row.get("eligible_for_training") is True:
            if status != "confirmed":
                errors.append(f"{record_id}: training requires confirmed provenance")
            if row.get("rights_status") not in TRAINING_RIGHTS:
                errors.append(f"{record_id}: training requires cleared rights")
            if row.get("text") is None:
                errors.append(f"{record_id}: training requires a full text")

        if row.get("meter") is not None and row.get("meter_analysis_status") not in {
            "manual_annotation", "verified_annotation", "source_described"
        }:
            errors.append(f"{record_id}: metre value lacks an explicit annotation status")
        if row.get("rhyme_scheme") is not None and row.get("rhyme_analysis_status") not in {
            "manual_annotation", "verified_annotation", "source_described"
        }:
            errors.append(f"{record_id}: rhyme value lacks an explicit annotation status")
    return errors


def csv_value(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def export_csv(rows: Sequence[dict[str, Any]], output: Path) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=CSV_COLUMNS, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({key: csv_value(row.get(key)) for key in CSV_COLUMNS})


def validate_csv(rows: Sequence[dict[str, Any]], csv_path: Path) -> list[str]:
    errors: list[str] = []
    if not csv_path.is_file():
        return [f"CSV file not found: {csv_path}"]
    with csv_path.open(encoding="utf-8", newline="") as handle:
        csv_rows = list(csv.DictReader(handle))
    ids = [row.get("id", "") for row in csv_rows]
    expected = [str(row.get("id", "")) for row in rows]
    if ids != expected:
        errors.append("CSV row IDs/order do not match JSONL")
    return errors


def command_validate(args: argparse.Namespace) -> int:
    rows = load_jsonl(args.dataset)
    errors = validate_rows(rows)
    if args.csv:
        errors.extend(validate_csv(rows, args.csv))
    full_text = sum(isinstance(row.get("text"), str) for row in rows)
    metadata_only = len(rows) - full_text
    print(f"Records: {len(rows)}")
    print(f"Full-text records: {full_text}")
    print(f"Metadata-only records: {metadata_only}")
    counts: dict[str, int] = {}
    for row in rows:
        key = str(row.get("provenance_status"))
        counts[key] = counts.get(key, 0) + 1
    for key, count in sorted(counts.items()):
        print(f"  {key}: {count}")
    for error in errors:
        print(f"ERROR: {error}", file=sys.stderr)
    print("Validation: " + ("PASS" if not errors else "FAIL"))
    return 1 if errors else 0


def command_export(args: argparse.Namespace) -> int:
    rows = load_jsonl(args.dataset)
    errors = validate_rows(rows)
    if errors:
        for error in errors:
            print(f"ERROR: {error}", file=sys.stderr)
        return 1
    export_csv(rows, args.output)
    print(f"Exported {len(rows)} records to {args.output}")
    return 0


def make_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Inspect, export and validate the Autopoet literary dataset."
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    validate = subparsers.add_parser("validate", help="validate JSONL and optional CSV")
    validate.add_argument("dataset", type=Path)
    validate.add_argument("--csv", type=Path)
    validate.set_defaults(func=command_validate)
    export = subparsers.add_parser("export-csv", help="rebuild CSV from JSONL")
    export.add_argument("dataset", type=Path)
    export.add_argument("output", type=Path)
    export.set_defaults(func=command_export)
    return parser


def main() -> int:
    args = make_parser().parse_args()
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
