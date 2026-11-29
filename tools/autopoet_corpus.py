#!/usr/bin/env python3
"""Research, compare and validate the Yandex Autopoet corpus.

The project archives historical outputs. It does not reimplement or emulate
Yandex's proprietary poem-generation system. Similarity is evidence for review,
never automatic proof of authorship.
"""
from __future__ import annotations

import argparse
import difflib
import hashlib
import html.parser
import json
import re
import sys
import tempfile
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "corpus" / "dataset.jsonl"
REGISTRY = ROOT / "sources" / "registry.json"
SNAPSHOTS = ROOT / "sources" / "snapshots"
ALLOWED_HOSTS = frozenset({
    "daily.afisha.ru", "kanadakaknado.com", "www.kanadakaknado.com",
    "pcnews.ru", "www.interfax.ru", "interfax.ru", "newsru.com",
    "www.newsru.com", "txt.newsru.com", "classic.newsru.com",
    "artabr.ru", "www.artabr.ru", "moyby.com", "www.moyby.com",
    "4pda.to", "www.4pda.to", "nplus1.ru", "www.nplus1.ru",
    "meduza.io", "www.meduza.io",
})
BLOCK_TAGS = frozenset({
    "address", "article", "blockquote", "br", "dd", "div", "dl", "dt",
    "h1", "h2", "h3", "h4", "h5", "h6", "hr", "li", "main", "ol",
    "p", "pre", "section", "table", "td", "th", "tr", "ul",
})
SKIP_TAGS = frozenset({"script", "style", "noscript", "svg", "nav", "footer", "header"})
VALID_STATUSES = frozenset({
    "confirmed_external", "partial_match", "contextual_corroboration",
    "candidate", "excluded", "untrusted_sample",
})
VALID_RIGHTS = frozenset({"public_domain", "licensed", "permission_granted"})


class SourceTextParser(html.parser.HTMLParser):
    """Extract visible page text while retaining block and line boundaries."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.lines: list[str] = []
        self.buffer: list[str] = []
        self.skip_stack: list[str] = []

    def _flush(self) -> None:
        value = "".join(self.buffer).strip()
        self.buffer.clear()
        if value:
            self.lines.extend(part.strip() for part in value.splitlines() if part.strip())

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in SKIP_TAGS:
            self.skip_stack.append(tag)
        if not self.skip_stack and tag in BLOCK_TAGS:
            self._flush()

    def handle_endtag(self, tag: str) -> None:
        if self.skip_stack:
            if tag in self.skip_stack:
                self.skip_stack.remove(tag)
            return
        if tag in BLOCK_TAGS:
            self._flush()

    def handle_data(self, data: str) -> None:
        if self.skip_stack:
            return
        parts = data.splitlines()
        for index, part in enumerate(parts):
            if part:
                self.buffer.append(part)
            if index < len(parts) - 1:
                self._flush()

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in BLOCK_TAGS:
            self._flush()

    def result(self) -> list[str]:
        self._flush()
        return self.lines


def normalize_line(value: str) -> str:
    """Normalize typography for comparison; preserve originals on disk."""
    value = unicodedata.normalize("NFKC", value).casefold().replace("ё", "е")
    value = value.replace("—", " ").replace("–", " ").replace("-", " ")
    value = re.sub(r"[^\w\s]", " ", value, flags=re.UNICODE)
    return " ".join(value.split())


def line_match(candidate: list[str], source: list[str]) -> dict[str, Any]:
    """Return ordered normalized line matches and contiguous match blocks."""
    left = [normalize_line(line) for line in candidate if normalize_line(line)]
    right = [normalize_line(line) for line in source if normalize_line(line)]
    matcher = difflib.SequenceMatcher(a=left, b=right, autojunk=False)
    blocks = [
        {
            "candidate_start": block.a + 1,
            "source_start": block.b + 1,
            "line_count": block.size,
        }
        for block in matcher.get_matching_blocks()
        if block.size
    ]
    matched = sum(block["line_count"] for block in blocks)
    return {
        "candidate_line_count": len(left),
        "source_line_count": len(right),
        "matched_line_count": matched,
        "candidate_coverage": round(matched / len(left), 4) if left else 0.0,
        "max_contiguous_match": max((b["line_count"] for b in blocks), default=0),
        "blocks": blocks,
    }


def read_text_lines(path: Path) -> list[str]:
    text = path.read_text(encoding="utf-8-sig")
    return [line.rstrip("\r") for line in text.splitlines() if line.strip()]


def read_source_lines(path: Path) -> list[str]:
    if path.suffix.casefold() in {".html", ".htm"}:
        parser = SourceTextParser()
        parser.feed(path.read_text(encoding="utf-8", errors="replace"))
        return parser.result()
    return read_text_lines(path)


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for line_no, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not raw.strip():
            continue
        try:
            row = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{path}:{line_no}: invalid JSON: {exc}") from exc
        if not isinstance(row, dict):
            raise ValueError(f"{path}:{line_no}: JSONL item must be an object")
        rows.append(row)
    return rows


def read_registry() -> list[dict[str, Any]]:
    if not REGISTRY.is_file():
        return []
    payload = json.loads(REGISTRY.read_text(encoding="utf-8"))
    sources = payload.get("sources")
    if not isinstance(sources, list):
        raise ValueError("sources/registry.json: sources must be an array")
    return sources


def check_url(url: str) -> urllib.parse.ParseResult:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https" or parsed.hostname not in ALLOWED_HOSTS:
        raise ValueError(f"URL is not HTTPS or host is not allowlisted: {url}")
    return parsed


class SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Disallow redirects outside the explicitly allowlisted HTTPS hosts."""

    def redirect_request(
        self, req: Any, fp: Any, code: int, msg: str,
        headers: Any, newurl: str,
    ) -> Any:
        check_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch_source(
    source: dict[str, Any], timeout: int = 20, max_bytes: int = 3_000_000
) -> Path:
    source_id = source.get("id")
    url = source.get("url")
    if not isinstance(source_id, str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{1,63}", source_id):
        raise ValueError("source id must use lowercase ASCII letters, numbers, '_' or '-'")
    if not isinstance(url, str):
        raise ValueError(f"{source_id}: missing URL")
    check_url(url)
    opener = urllib.request.build_opener(SafeRedirectHandler())
    request = urllib.request.Request(
        url, headers={"User-Agent": "ya-autopoet-archive-research/1.0"}
    )
    with opener.open(request, timeout=timeout) as response:
        check_url(response.geturl())
        data = response.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise ValueError(f"{source_id}: response exceeds {max_bytes} bytes")
    SNAPSHOTS.mkdir(parents=True, exist_ok=True)
    target = SNAPSHOTS / f"{source_id}.html"
    target.write_bytes(data)
    return target


def command_fetch(args: argparse.Namespace) -> int:
    sources = read_registry()
    matching = [s for s in sources if not args.source or s.get("id") in args.source]
    selected = [s for s in matching if s.get("fetchable", True) is not False]
    skipped = [s for s in matching if s.get("fetchable", True) is False]
    for source in skipped:
        print(f"SKIPPED_MANUAL_CAPTURE {source.get('id', '?')}: source format is not supported by HTML fetch")
    if not matching:
        print("No matching source IDs in sources/registry.json", file=sys.stderr)
        return 2
    if not selected:
        print(f"fetch summary: 0 fetched, 0 failed, {len(skipped)} manual-only sources skipped")
        return 0
    failures = 0
    for source in selected:
        try:
            target = fetch_source(source, timeout=args.timeout)
            print(f"FETCHED {source['id']} -> {target.relative_to(ROOT)}")
        except (OSError, ValueError, urllib.error.URLError) as exc:
            failures += 1
            print(f"INFRA_FAILURE {source.get('id', '?')}: {exc}", file=sys.stderr)
    print(f"fetch summary: {len(selected) - failures} fetched, {failures} failed")
    return 1 if failures else 0


def command_compare(args: argparse.Namespace) -> int:
    corpus_dir = (ROOT / args.corpus).resolve()
    sources_dir = (ROOT / args.sources).resolve()
    if ROOT not in corpus_dir.parents or ROOT not in sources_dir.parents:
        print("Corpus and source paths must stay inside the repository", file=sys.stderr)
        return 2
    if not corpus_dir.is_dir() or not sources_dir.is_dir():
        print("Corpus/source directory not found", file=sys.stderr)
        return 2
    source_files = sorted(
        path for path in sources_dir.iterdir()
        if path.suffix.casefold() in {".html", ".htm", ".txt"}
    )
    if not source_files:
        print("No cached snapshots; run the explicit fetch command first", file=sys.stderr)
        return 2
    registry = {s["id"]: s for s in read_registry() if isinstance(s.get("id"), str)}
    poem_files = sorted(corpus_dir.rglob("*.txt"))
    report: list[dict[str, Any]] = []
    for poem_path in poem_files:
        for source_path in source_files:
            match = line_match(read_text_lines(poem_path), read_source_lines(source_path))
            if match["matched_line_count"] < args.min_lines:
                continue
            source_id = source_path.stem
            source_meta = registry.get(source_id, {})
            report.append({
                "candidate": poem_path.relative_to(ROOT).as_posix(),
                "source_id": source_id,
                "source_url": source_meta.get("url"),
                "attribution_level": source_meta.get("attribution_level", "unknown"),
                "manual_review_required": True,
                **match,
            })
    report.sort(
        key=lambda item: (item["candidate_coverage"], item["matched_line_count"]),
        reverse=True,
    )
    output = (ROOT / args.output).resolve()
    if ROOT not in output.parents:
        print("Report output must stay inside the repository", file=sys.stderr)
        return 2
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps({
        "method": "NFKC/casefold/punctuation normalization + ordered SequenceMatcher",
        "similarity_is_authorship_proof": False,
        "min_matched_lines": args.min_lines,
        "candidate_count": len(poem_files),
        "source_snapshot_count": len(source_files),
        "matches": report,
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Compared {len(poem_files)} candidates with {len(source_files)} snapshots")
    print(f"Possible matches: {len(report)} -> {output.relative_to(ROOT)}")
    print("Every match remains pending manual attribution review")
    return 0


def command_build(args: argparse.Namespace) -> int:
    rows = read_jsonl(MANIFEST)
    if args.training_only:
        rows = [row for row in rows if row.get("eligible_for_training") is True]
    output = (ROOT / args.output).resolve()
    if ROOT not in output.parents:
        print("Output must stay inside the repository", file=sys.stderr)
        return 2
    output.parent.mkdir(parents=True, exist_ok=True)
    encoded: list[str] = []
    failures = 0
    for row in rows:
        rel = row.get("text_path")
        if not isinstance(rel, str):
            failures += 1
            print(f"INVALID {row.get('id')}: no text_path", file=sys.stderr)
            continue
        path = (ROOT / rel).resolve()
        if ROOT not in path.parents or not path.is_file():
            failures += 1
            print(f"MISSING/UNSAFE {row.get('id')}: {rel}", file=sys.stderr)
            continue
        text = path.read_text(encoding="utf-8")
        item = dict(row)
        item["text"] = text
        item["sha256"] = hashlib.sha256(text.encode("utf-8")).hexdigest()
        item["line_count"] = sum(bool(line.strip()) for line in text.splitlines())
        encoded.append(json.dumps(item, ensure_ascii=False))
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=output.parent, delete=False
    ) as handle:
        temporary = Path(handle.name)
        handle.write("\n".join(encoded) + ("\n" if encoded else ""))
    temporary.replace(output)
    print(f"Built {len(encoded)} self-contained JSONL records")
    print(f"Missing/invalid records: {failures}")
    return 1 if failures else 0


def command_validate(args: argparse.Namespace) -> int:
    rows = read_jsonl(MANIFEST)
    errors: list[str] = []
    seen_ids: set[str] = set()
    seen_content: dict[str, str] = {}
    counts: dict[str, int] = {}
    confirmed_unique = 0
    for row in rows:
        record_id = row.get("id")
        status = row.get("verification_status")
        counts[str(status)] = counts.get(str(status), 0) + 1
        if not isinstance(record_id, str) or not record_id:
            errors.append("record with missing id")
        elif record_id in seen_ids:
            errors.append(f"duplicate record id: {record_id}")
        else:
            seen_ids.add(record_id)
        if status not in VALID_STATUSES:
            errors.append(f"{record_id}: invalid verification_status {status!r}")
        rel = row.get("text_path")
        if not isinstance(rel, str):
            errors.append(f"{record_id}: missing text_path")
            continue
        path = (ROOT / rel).resolve()
        if ROOT not in path.parents or not path.is_file():
            errors.append(f"{record_id}: missing or unsafe text file {rel}")
            continue
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        if row.get("sha256") and row["sha256"] != digest:
            errors.append(f"{record_id}: text SHA-256 mismatch")
        previous = seen_content.get(digest)
        duplicate_of = row.get("duplicate_of")
        if previous and duplicate_of != previous:
            errors.append(f"{record_id}: duplicate content must reference {previous}")
        if duplicate_of and not previous:
            errors.append(f"{record_id}: duplicate_of is set but no earlier duplicate exists")
        if duplicate_of and row.get("eligible_for_training") is True:
            errors.append(f"{record_id}: duplicate cannot be training-eligible")
        if status != "confirmed_external" and row.get("eligible_for_training") is True:
            errors.append(f"{record_id}: unconfirmed record marked training-eligible")
        if row.get("eligible_for_training") is True and row.get("rights_status") not in VALID_RIGHTS:
            errors.append(f"{record_id}: training eligibility requires cleared rights")
        if status == "confirmed_external" and not duplicate_of:
            confirmed_unique += 1
        if not previous:
            seen_content[digest] = str(record_id)
    if confirmed_unique < args.require_confirmed:
        errors.append(
            f"confirmed unique record count {confirmed_unique} is below required {args.require_confirmed}"
        )
    print(f"Records: {len(rows)}")
    print(f"Unique confirmed external matches: {confirmed_unique}")
    for key, value in sorted(counts.items()):
        print(f"  {key}: {value}")
    for error in errors:
        print(f"ERROR: {error}", file=sys.stderr)
    print("Validation: " + ("PASS" if not errors else "FAIL"))
    return 1 if errors else 0


def make_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Research, compare, build and validate the Yandex Autopoet corpus."
    )
    commands = parser.add_subparsers(dest="command", required=True)

    fetch = commands.add_parser("fetch", help="fetch allowlisted source pages")
    fetch.add_argument("--source", action="append", help="source id; repeatable")
    fetch.add_argument("--timeout", type=int, default=20)
    fetch.set_defaults(func=command_fetch)

    compare = commands.add_parser("compare", help="compare candidates with cached source pages")
    compare.add_argument("--corpus", default="corpus/legacy_candidates")
    compare.add_argument("--sources", default="sources/snapshots")
    compare.add_argument("--output", default="reports/line_matches.json")
    compare.add_argument("--min-lines", type=int, default=3)
    compare.set_defaults(func=command_compare)

    build = commands.add_parser("build", help="expand the manifest into a self-contained JSONL")
    build.add_argument("--output", default="dataset/autopoet.full.jsonl")
    build.add_argument("--training-only", action="store_true")
    build.set_defaults(func=command_build)

    validate = commands.add_parser("validate", help="validate paths, IDs and attribution gates")
    validate.add_argument("--require-confirmed", type=int, default=0)
    validate.set_defaults(func=command_validate)
    return parser


def main() -> int:
    args = make_parser().parse_args()
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
