from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
import sys
import tempfile
import unicodedata
from collections.abc import Sequence
from importlib import import_module
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any, Protocol, cast

VOWELS = frozenset("аеёиоуыэюя")
WORD_PATTERN = re.compile(r"[^\W_+]+(?:[-][^\W_+]+)*", re.UNICODE)
ACCENTED_WORD_PATTERN = re.compile(r"[^\W_+]+(?:[-+][^\W_+]+)*", re.UNICODE)
ACUTE = "\u0301"
ANALYSIS_VERSION = "1.1.0"
DEFAULT_RUACCENT_VERSION = "1.6.0"
DEFAULT_RUACCENT_MODEL = "turbo3.1"
RUACCENT_MODEL_REPOSITORY = "ruaccent/accentuator"
RUACCENT_MODEL_REVISION = "b78ae5ea1e62beaf138bed1865cd8c3b0b5ca855"

METER_FEET: dict[str, str] = {
    "ямб": "01",
    "хорей": "10",
    "дактиль": "100",
    "амфибрахий": "010",
    "анапест": "001",
}

# Only monosyllabic function words are assumed unstressed. Unknown polysyllabic
# words remain unknown unless RUAccent actually marks a primary stress.
UNSTRESSED_MONOSYLLABLES = frozenset(
    """
    а без бы в во да до для же за из и к ко ли на над не ни но о об от перед по под при про
    с со у через чтоб чтобы
    """.split()
)

CONSONANTS: dict[str, str] = {
    "б": "b", "п": "p", "в": "v", "ф": "f", "г": "g", "к": "k",
    "д": "d", "т": "t", "з": "z", "с": "s", "ж": "zh", "ш": "sh",
    "щ": "shch", "ц": "ts", "ч": "ch", "х": "kh", "м": "m", "н": "n",
    "л": "l", "р": "r", "й": "j",
}
VOICELESS_FINAL = {
    "b": "p", "v": "f", "g": "k", "d": "t", "z": "s", "zh": "sh"
}
FRONT_VOWELS = frozenset("еёиьюя")
HARD_CONSONANTS = frozenset("жшц")
INHERENTLY_SOFT = frozenset("йчщ")

CSV_COLUMNS = (
    "id",
    "text",
    "text_path",
    "provenance_status",
    "content_kind",
    "form",
    "form_analysis_status",
    "line_count",
    "word_count",
    "syllable_count_by_line",
    "line_end_words",
    "meter",
    "meter_analysis_status",
    "meter_candidate",
    "meter_candidate_score",
    "meter_candidates",
    "meter_candidate_status",
    "stress_marked_text",
    "stress_pattern_by_line",
    "rhyme_scheme",
    "rhyme_type",
    "rhyme_analysis_status",
    "rhyme_scheme_candidate",
    "rhyme_type_candidate",
    "rhyme_candidate_status",
    "rhyme_key_by_line",
    "rhyme_cadence_by_line",
    "rhyme_known_endings",
    "rhyme_candidate_pairs",
    "analysis_engine",
    "analysis_version",
    "analysis_timestamp",
    "analysis_warnings",
    "source_ids",
    "source_urls",
    "source_records",
    "source_page",
    "source_block",
    "rights_status",
    "rights_evidence",
    "eligible_for_training",
    "literary_annotation_note",
    "notes",
)

VALID_PROVENANCE = {
    "confirmed",
    "partial_match",
    "candidate",
    "publisher_attributed",
}
TRAINING_RIGHTS = {"public_domain", "licensed", "permission_granted"}


class Accentizer(Protocol):
    def process_all(self, text: str) -> str: ...


def nonempty_lines(text: str) -> list[str]:
    return [
        line.strip()
        for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        if line.strip()
    ]


def inspect_text(text: str) -> dict[str, Any]:
    """Return structural facts; vowel counts are not a metrical analysis."""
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


def parse_stressed_word(token: str) -> tuple[str, int | None, int]:
    """Return (plain word, stressed syllable index, syllable count).

    RUAccent writes a plus sign immediately before the stressed vowel. A single
    ё is accepted as deterministic Russian orthographic stress evidence. A
    monosyllabic word is treated as stressed unless it is in the clitic list.
    No default stress is invented for unmarked polysyllabic words.
    """
    raw = unicodedata.normalize("NFC", token.casefold())
    plain_chars: list[str] = []
    stress_positions: list[int] = []
    syllable_count = 0
    for index, char in enumerate(raw):
        if char == "+" or char == ACUTE:
            if index + 1 < len(raw) and raw[index + 1] in VOWELS:
                stress_positions.append(syllable_count)
            continue
        if char in VOWELS:
            syllable_count += 1
        plain_chars.append(char)

    plain = "".join(plain_chars).strip("-")
    if len(stress_positions) == 1:
        return plain, stress_positions[0], syllable_count
    if len(stress_positions) > 1:
        return plain, None, syllable_count

    ё_positions = [
        sum(char in VOWELS for char in plain[:index])
        for index, char in enumerate(plain)
        if char == "ё"
    ]
    if len(ё_positions) == 1:
        return plain, ё_positions[0], syllable_count

    if syllable_count == 1:
        if plain in UNSTRESSED_MONOSYLLABLES:
            return plain, None, syllable_count
        return plain, 0, syllable_count

    return plain, None, syllable_count


def line_stress_pattern(accented_line: str) -> tuple[str, int, int]:
    """Build a syllable-level stress pattern; '?' means the stress is unknown."""
    tokens = ACCENTED_WORD_PATTERN.findall(accented_line)
    pattern: list[str] = []
    known = 0
    total = 0
    for token in tokens:
        plain, stressed_syllable, syllable_count = parse_stressed_word(token)
        del plain
        if syllable_count == 0:
            continue
        total += syllable_count
        if stressed_syllable is None:
            pattern.extend("?" for _ in range(syllable_count))
            continue
        known += syllable_count
        pattern.extend(
            "1" if index == stressed_syllable else "0"
            for index in range(syllable_count)
        )
    return "".join(pattern), known, total


def score_line_against_foot(pattern: str, foot: str) -> tuple[float, int, int]:
    """Score one line against a repeated foot, allowing up to two pickup syllables."""
    best_score = 0.0
    best_known = 0
    best_feet = 0
    # Do not shift the foot phase automatically: an arbitrary one-syllable
    # pickup makes iamb and trochee indistinguishable. Initial anacrusis is left
    # for manual review rather than silently changing the metre candidate.
    for pickup in (0,):
        positions = [
            (index, char)
            for index, char in enumerate(pattern[pickup:], start=pickup)
            if char in "01"
        ]
        feet = (len(pattern) - pickup) // len(foot)
        if len(positions) < 5 or feet < 2:
            continue
        matches = sum(
            char == foot[(index - pickup) % len(foot)]
            for index, char in positions
        )
        score = matches / len(positions)
        if score > best_score:
            best_score = score
            best_known = len(positions)
            best_feet = feet
    return best_score, best_known, best_feet


def infer_meter(patterns: Sequence[str]) -> dict[str, Any]:
    """Infer a conservative machine candidate, never a human-confirmed metre."""
    usable = [
        pattern
        for pattern in patterns
        if sum(char in "01" for char in pattern) >= 5
        and len(pattern) >= 6
        and sum(char in "01" for char in pattern) / len(pattern) >= 0.60
    ]
    if len(usable) < 3:
        return {
            "meter_candidate": None,
            "meter_candidate_score": None,
            "meter_candidates": [],
            "meter_candidate_status": "insufficient_stress_data",
        }

    candidates: list[dict[str, Any]] = []
    for name, foot in METER_FEET.items():
        weighted_matches = 0.0
        total_known = 0
        total_feet = 0
        line_scores: list[float] = []
        for pattern in usable:
            score, known, feet = score_line_against_foot(pattern, foot)
            if known:
                weighted_matches += score * known
                total_known += known
                total_feet += feet
                line_scores.append(score)
        if total_known == 0:
            continue
        mean_score = weighted_matches / total_known
        consistency = sum(line_scores) / len(line_scores) if line_scores else 0.0
        candidates.append(
            {
                "meter": name,
                "score": round(mean_score, 4),
                "line_consistency": round(consistency, 4),
                "known_syllables": total_known,
                "estimated_feet": total_feet,
                "analysed_lines": len(line_scores),
            }
        )

    candidates.sort(key=lambda item: item["score"], reverse=True)
    top = candidates[0] if candidates else None
    second_score = candidates[1]["score"] if len(candidates) > 1 else 0.0
    if top is None:
        status = "insufficient_stress_data"
        selected = None
        fit_score = None
    else:
        margin = top["score"] - second_score
        if top["score"] >= 0.74 and margin >= 0.07 and top["analysed_lines"] >= 3:
            status = "machine_candidate"
            selected = top["meter"]
            fit_score = round(top["score"] * top["line_consistency"], 4)
        else:
            status = "ambiguous"
            selected = None
            fit_score = None
    return {
        "meter_candidate": selected,
        "meter_candidate_score": fit_score,
        "meter_candidates": candidates,
        "meter_candidate_status": status,
    }


def _vowel_phoneme(char: str, stressed: bool) -> str:
    if stressed:
        return {
            "а": "a", "о": "o", "у": "u", "ы": "y", "э": "e",
            "и": "i", "е": "e", "ё": "o", "ю": "u", "я": "a",
        }[char]
    # Conservative broad reduction: unstressed а/о merge; е/я are represented
    # as a high front vowel. This is a rhyme-comparison approximation, not IPA.
    return {
        "а": "a", "о": "a", "у": "u", "ы": "y", "э": "e",
        "и": "i", "е": "i", "ё": "a", "ю": "u", "я": "i",
    }[char]


def _phonetic_tail(word: str, stress_syllable: int) -> str | None:
    if not word:
        return None
    phonemes: list[str] = []
    current_syllable = 0
    stress_phoneme_index: int | None = None
    special_ogo = word.endswith(("ого", "его"))

    for index, char in enumerate(word):
        if char in VOWELS:
            if current_syllable == stress_syllable:
                stress_phoneme_index = len(phonemes)
            stressed = current_syllable == stress_syllable
            phonemes.append(_vowel_phoneme(char, stressed))
            current_syllable += 1
            continue

        if char in {"ь", "ъ"}:
            continue
        if char not in CONSONANTS:
            continue

        consonant = CONSONANTS[char]
        if special_ogo and char == "г" and index == len(word) - 2:
            consonant = "v"

        next_char = word[index + 1] if index + 1 < len(word) else ""
        soft = (
            char in INHERENTLY_SOFT
            or (next_char in FRONT_VOWELS and char not in HARD_CONSONANTS)
            or next_char == "ь"
        )
        if soft and consonant not in {"ch", "shch", "j"}:
            consonant = f"{consonant}ʲ"
        phonemes.append(consonant)

    if stress_phoneme_index is None:
        return None

    # Final devoicing is a high-value, well-established Russian phonological
    # process. Assimilation inside complex clusters is intentionally not guessed.
    final_index = len(phonemes) - 1
    final_phoneme = phonemes[final_index]
    soft_suffix = "ʲ" if final_phoneme.endswith("ʲ") else ""
    final_base = final_phoneme[:-1] if soft_suffix else final_phoneme
    if final_base in VOICELESS_FINAL:
        phonemes[final_index] = f"{VOICELESS_FINAL[final_base]}{soft_suffix}"

    tail = phonemes[stress_phoneme_index:]
    return ".".join(tail) if tail else None


def rhyme_key_from_token(token: str) -> tuple[str | None, str | None, int | None]:
    plain, stressed_syllable, syllables = parse_stressed_word(token)
    if stressed_syllable is None:
        return None, None, None
    key = _phonetic_tail(plain, stressed_syllable)
    if key is None:
        return None, None, None
    after = syllables - stressed_syllable - 1
    cadence = (
        "masculine" if after == 0 else
        "feminine" if after == 1 else
        "dactylic" if after == 2 else
        "hyperdactylic"
    )
    return key, cadence, syllables


def rhyme_analysis(accented_lines: Sequence[str]) -> dict[str, Any]:
    keys: list[str | None] = []
    cadences: list[str | None] = []
    for line in accented_lines:
        tokens = ACCENTED_WORD_PATTERN.findall(line)
        if not tokens:
            keys.append(None)
            cadences.append(None)
            continue
        key, cadence, _ = rhyme_key_from_token(tokens[-1])
        keys.append(key)
        cadences.append(cadence)

    groups: dict[str, str] = {}
    pattern: list[str] = []
    next_label = 0
    for key in keys:
        if key is None:
            pattern.append("?")
            continue
        if key not in groups:
            if next_label >= 26:
                pattern.append("?")
                continue
            groups[key] = chr(ord("A") + next_label)
            next_label += 1
        pattern.append(groups[key])

    repeated = {
        key: label
        for key, label in groups.items()
        if sum(candidate == key for candidate in keys) >= 2
    }
    known_endings = sum(key is not None for key in keys)
    if len(repeated) == 0:
        scheme = None
        rhyme_type = None
        status = (
            "insufficient_stress_data"
            if known_endings < 2
            else "no_exact_phonetic_pairs"
        )
    else:
        scheme = "".join(pattern)
        rhyme_type = "identical_rule_based_key"
        status = "machine_candidate"
    return {
        "rhyme_key_by_line": keys,
        "rhyme_cadence_by_line": cadences,
        "rhyme_scheme_candidate": scheme,
        "rhyme_type_candidate": rhyme_type,
        "rhyme_candidate_status": status,
        "rhyme_known_endings": known_endings,
        "rhyme_candidate_pairs": len(repeated),
    }


def analyse_record(
    record: dict[str, Any],
    accentizer: Accentizer,
    engine: dict[str, str],
) -> dict[str, Any]:
    """Add inspectable machine candidates without overwriting manual fields."""
    annotated = dict(record)
    text = record.get("text")
    if not isinstance(text, str) or not text.strip():
        annotated["analysis_warnings"] = ["No full text available; literary analysis skipped."]
        annotated["analysis_engine"] = engine
        annotated["meter_candidate_status"] = "no_full_text"
        annotated["rhyme_candidate_status"] = "no_full_text"
        return annotated

    accented_text = accentizer.process_all(text)
    original_lines = nonempty_lines(text)
    accented_lines = nonempty_lines(accented_text)
    warnings: list[str] = []
    if len(original_lines) != len(accented_lines):
        warnings.append(
            "RUAccent changed the non-empty line count; line-aligned features were not trusted."
        )
        accented_lines = []

    patterns = [line_stress_pattern(line)[0] for line in accented_lines]
    meter = infer_meter(patterns)
    rhyme = rhyme_analysis(accented_lines)

    annotated["stress_marked_text"] = accented_text
    annotated["stress_pattern_by_line"] = patterns
    annotated["syllable_stress_by_line"] = patterns
    annotated.update(meter)
    annotated.update(rhyme)
    annotated["analysis_engine"] = engine
    annotated["analysis_version"] = ANALYSIS_VERSION
    annotated["analysis_warnings"] = warnings
    annotated["analysis_timestamp"] = None
    existing_notes = str(record.get("literary_annotation_note") or "").strip()
    candidate_note = (
        "Machine-generated stress, metre and rhyme candidates. "
        "RUAccent does not expose a calibrated per-word confidence score. "
        "meter_candidate_score is a pattern-fit score, not a probability. "
        "The in-project G2P is a conservative rhyme heuristic and can miss "
        "assimilation, reductions, lexical exceptions and alternative readings."
    )
    annotated["literary_annotation_note"] = (
        f"{existing_notes} {candidate_note}".strip()
    )
    return annotated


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


def validate_rows(
    rows: Sequence[dict[str, Any]],
    root: Path | None = None,
) -> list[str]:
    errors: list[str] = []
    identifiers: set[str] = set()
    content_hashes: dict[str, str] = {}
    repository_root = (root or Path.cwd()).resolve()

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
                        f"{record_id}: {key} mismatch "
                        f"(stored={row.get(key)!r}, actual={actual!r})"
                    )
            digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
            previous = content_hashes.get(digest)
            if previous is not None:
                errors.append(f"{record_id}: duplicate text content with {previous}")
            else:
                content_hashes[digest] = str(record_id)

            text_path = row.get("text_path")
            if not isinstance(text_path, str) or not text_path:
                errors.append(f"{record_id}: full-text record has no text_path")
            else:
                resolved_path = (repository_root / text_path).resolve()
                try:
                    resolved_path.relative_to(repository_root)
                except ValueError:
                    errors.append(f"{record_id}: text_path escapes the repository: {text_path}")
                else:
                    if not resolved_path.is_file():
                        errors.append(f"{record_id}: text file does not exist: {text_path}")
                    else:
                        try:
                            stored_text = resolved_path.read_text(encoding="utf-8")
                        except (OSError, UnicodeError) as exc:
                            errors.append(f"{record_id}: cannot read {text_path}: {exc}")
                        else:
                            if stored_text != text:
                                errors.append(
                                    f"{record_id}: embedded text differs from {text_path}"
                                )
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
        if row.get("meter_candidate") is not None:
            if row.get("meter_candidate_score") is None:
                errors.append(f"{record_id}: meter candidate needs a fit score")
            if row.get("meter_candidate_status") != "machine_candidate":
                errors.append(f"{record_id}: machine meter candidate status is inconsistent")
        if row.get("rhyme_scheme_candidate") is not None:
            if row.get("rhyme_candidate_status") != "machine_candidate":
                errors.append(f"{record_id}: machine rhyme candidate status is inconsistent")
    return errors


def csv_record_value(row: dict[str, Any], key: str) -> str:
    if key == "source_page":
        value = row.get("source_page")
        if value is None:
            value = (row.get("source_archive") or {}).get("printed_page")
        return csv_value(value)
    if key == "source_block":
        value = row.get("source_block")
        if value is None:
            value = (row.get("source_archive") or {}).get("block")
        return csv_value(value)
    return csv_value(row.get(key))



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
            writer.writerow(
                {key: csv_record_value(row, key) for key in CSV_COLUMNS}
            )


def validate_csv(rows: Sequence[dict[str, Any]], csv_path: Path) -> list[str]:
    errors: list[str] = []
    if not csv_path.is_file():
        return [f"CSV file not found: {csv_path}"]
    with csv_path.open(encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        if reader.fieldnames != list(CSV_COLUMNS):
            return ["CSV header does not match the canonical export columns"]
        csv_rows = list(reader)
    if len(csv_rows) != len(rows):
        errors.append(
            f"CSV record count differs from JSONL (csv={len(csv_rows)}, jsonl={len(rows)})"
        )
    for index, (csv_row, json_row) in enumerate(zip(csv_rows, rows), 1):
        for key in CSV_COLUMNS:
            if csv_row.get(key, "") != csv_record_value(json_row, key):
                errors.append(f"CSV row {index}: field {key!r} differs from JSONL")
                break
    return errors


def write_jsonl(rows: Sequence[dict[str, Any]], output: Path) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=output.parent, delete=False
    ) as handle:
        temporary = Path(handle.name)
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    temporary.replace(output)


def create_accentizer(model_name: str, model_cache: Path) -> tuple[Accentizer, dict[str, str]]:
    try:
        ruaccent_module = import_module("ruaccent")
        hub_module = import_module("huggingface_hub")
        accentizer_type = cast(Any, getattr(ruaccent_module, "RUAccent"))
        snapshot_download = cast(Any, getattr(hub_module, "snapshot_download"))
    except (ImportError, AttributeError) as exc:
        raise RuntimeError(
            "RUAccent and huggingface_hub are required. Install the pinned literary extra: "
            "python -m pip install -e '.[literary]'"
        ) from exc
    try:
        engine_version = version("ruaccent")
    except PackageNotFoundError:
        engine_version = "unknown"
    if engine_version != DEFAULT_RUACCENT_VERSION:
        raise RuntimeError(
            f"Expected ruaccent=={DEFAULT_RUACCENT_VERSION}, found {engine_version}"
        )

    model_cache.mkdir(parents=True, exist_ok=True)
    required_files = [
        "dictionary/omographs.json.gz",
        "dictionary/yo_words.json.gz",
        "dictionary/yo_homographs.json.gz",
        "dictionary/accents.json.gz",
    ]
    model_directories = [
        "nn/nn_accent",
        "nn/nn_yo_homograph_resolver",
        f"nn/nn_omograph/{model_name}",
        "nn/nn_stress_usage_predictor",
    ]
    snapshot_download(
        repo_id=RUACCENT_MODEL_REPOSITORY,
        revision=RUACCENT_MODEL_REVISION,
        local_dir=str(model_cache),
        allow_patterns=required_files + [f"{directory}/*" for directory in model_directories],
        ignore_patterns=["nn/nn_accent/big.onnx"],
    )

    accentizer = accentizer_type()
    accentizer.load(
        omograph_model_size=model_name,
        use_dictionary=True,
        device="CPU",
        repo=RUACCENT_MODEL_REPOSITORY,
        workdir=str(model_cache),
        tiny_mode=False,
    )
    smoke_text = "на двери висит замок"
    smoke_output = accentizer.process_all(smoke_text)
    if "+" not in smoke_output:
        raise RuntimeError(
            "RUAccent loaded but did not return any primary-stress marks "
            "for the smoke-test sentence."
        )
    return cast(Accentizer, accentizer), {
        "name": "RUAccent",
        "version": engine_version,
        "model": model_name,
        "model_repository": RUACCENT_MODEL_REPOSITORY,
        "model_revision": RUACCENT_MODEL_REVISION,
        "device": "CPU",
        "analysis_version": ANALYSIS_VERSION,
        "meter_engine": "metrical-foot-template-fit",
        "rhyme_engine": "project-russian-g2p-v1",
        "smoke_test_text": smoke_text,
        "smoke_test_output": smoke_output,
        "smoke_test_primary_stress_mark_seen": "true",
    }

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


def command_analyze(args: argparse.Namespace) -> int:
    rows = load_jsonl(args.dataset)
    accentizer, engine = create_accentizer(args.model, args.model_cache)
    analysed = [
        analyse_record(row, accentizer, engine)
        for row in rows
    ]
    errors = validate_rows(analysed)
    if errors:
        for error in errors:
            print(f"ERROR: {error}", file=sys.stderr)
        return 1
    write_jsonl(analysed, args.output)
    if args.csv:
        export_csv(analysed, args.csv)
    meter_counts: dict[str, int] = {}
    rhyme_counts: dict[str, int] = {}
    for row in analysed:
        meter_status = str(row.get("meter_candidate_status", "not_run"))
        rhyme_status = str(row.get("rhyme_candidate_status", "not_run"))
        meter_counts[meter_status] = meter_counts.get(meter_status, 0) + 1
        rhyme_counts[rhyme_status] = rhyme_counts.get(rhyme_status, 0) + 1
    print(f"Analysed records: {len(analysed)}")
    print(f"RUAccent: {engine['version']} ({engine['model']})")
    print(f"Meter statuses: {json.dumps(meter_counts, ensure_ascii=False, sort_keys=True)}")
    print(f"Rhyme statuses: {json.dumps(rhyme_counts, ensure_ascii=False, sort_keys=True)}")
    print(f"JSONL: {args.output}")
    if args.csv:
        print(f"CSV: {args.csv}")
    return 0


def make_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Inspect, annotate, export and validate the Autopoet literary dataset."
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

    analyze = subparsers.add_parser(
        "analyze", help="run the pinned RUAccent stress model and derive literary candidates"
    )
    analyze.add_argument("dataset", type=Path)
    analyze.add_argument("output", type=Path)
    analyze.add_argument("--csv", type=Path)
    analyze.add_argument("--model", default=DEFAULT_RUACCENT_MODEL)
    analyze.add_argument(
        "--model-cache",
        type=Path,
        default=Path.home() / ".cache" / "huggingface" / "hub" / "autopoet-ruaccent",
    )
    analyze.set_defaults(func=command_analyze)
    return parser


def main() -> int:
    args = make_parser().parse_args()
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
