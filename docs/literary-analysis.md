# Literary feature extraction

## Purpose

This tool extracts reproducible structural facts and conservative prosodic candidates. It does not emulate Yandex's generator and does not infer a metre or rhyme merely because line lengths or final letters look similar.

## Structural features

For every full text it computes:

- non-empty line count and word count;
- stanza sizes as line counts per stanza;
- vowel count per line (a practical syllable-count approximation);
- minimum, maximum, mean, median and isosyllabicity of those counts;
- repeated line count and last word of each line.

Vowel counting is an approximation, not a Russian phonological syllabifier. It can be affected by abbreviations, foreign words, punctuation-bound tokens and unusual spelling.

## Stress evidence and metre

Polysyllabic words are considered stressed only if the input supplies evidence: ё, a combining acute accent immediately after a vowel, or RUAccent's + marker immediately before a stressed vowel. A monosyllabic lexical word is treated as stressed; common function words are treated as unstressed. If a separate accented_text is supplied, its non-empty line count and token count must align with the source text.

The classifier compares known stress positions to idealized iambic, trochaic, dactylic, amphibrachic and anapestic templates. Coverage must be at least 85%, and at least three lines must have 80% known syllables. A result is only automated_candidate; substitutions, pyrrhics, anacruses, catalexis, dolnik, accentual verse and mixed metres are not fully modelled. Ambiguous cases remain unassigned.

## Rhyme

For each line, the tool uses the final word and its stressed-vowel tail. The rhyme scheme is emitted only if every line ending has usable stress evidence and at least one group repeats. exact_orthographic means the tails match in written form; it is not a full phonetic-rhyme judgment. The tool does not normalize phoneme alternations, pronunciation variants, homophones or regional pronunciation.

## Reproducibility

Runtime dependencies: Python standard library only. CI runs on Python 3.11 and emits JSONL/CSV exports as a GitHub Actions artifact. There is no model download or unpinned remote dependency in CI. An externally accented transcription can be stored in accented_text; it should be independently checked before committing.

The extractor has unit tests for syllable structure, stanza segmentation, explicit stress handling, iamb/trochee candidate detection, rhyme signatures, function-word exclusion and preservation of manual annotations. CI recomputes the feature export and validates it against the same source records.
