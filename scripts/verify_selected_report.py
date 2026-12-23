"""Cross-check report references against the local PDFs before publication."""

import argparse
from datetime import date
import hashlib
import json
import os
import re
import sys
import unicodedata
from pathlib import Path

from pypdf import PdfReader

if __package__:
    from .report_scope import manual_identity, weekly_broker
else:
    from report_scope import manual_identity, weekly_broker

ROOT = Path(__file__).resolve().parents[1]
TENORS = {"1-3Y", "5-7Y", "10Y", "30Y", "curve"}


def normalized(text):
    # Keep punctuation and numbers, normalizing full-width forms and PDF line wraps.
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text)).replace("\u00ad", "")


def citation_spans(path):
    """Index exact, contiguous source phrases with their physical page numbers."""
    spans = {}
    for page, sheet in enumerate(PdfReader(path).pages, start=1):
        text = re.sub(r"\s+", " ", sheet.extract_text()).strip()
        index = 0
        for sentence in re.findall(r"[^。！？；]+[。！？；]?", text):
            phrases = [sentence]
            if len(normalized(sentence)) > 100:
                phrases = re.findall(r"[^，、]+[，、]?", sentence)
            for phrase in phrases:
                for start in range(0, len(phrase), 100):
                    quote = phrase[start:start + 100].strip()
                    if len(normalized(quote)) >= 6:
                        index += 1
                        spans[f"P{page}S{index}"] = (page, quote)
    return spans


def report_identity(rows, *, require_quote=False):
    if len(rows) != len(TENORS) or {row["tenor"] for row in rows} != TENORS:
        raise ValueError("Report needs a complete set of tenor views")
    names = {row["source_file"] for row in rows}
    digests = {row["report_id"] for row in rows}
    if len(names) != 1 or len(digests) != 1:
        raise ValueError("Views disagree on their source document")
    name = names.pop()
    digest = digests.pop()
    if not isinstance(name, str) or "/" in name or chr(92) in name or not name.endswith(".pdf"):
        raise ValueError("Unexpected source filename")
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("Unexpected report SHA-256")
    match = weekly_broker(name)
    manual = manual_identity(name) if not match else None
    broker = match[0] if match else (manual or {}).get("broker")
    if not broker or any(row["broker"] != broker for row in rows):
        raise ValueError("Views disagree with the covered broker")
    if len({(row["date"], row["report_title"]) for row in rows}) != 1:
        raise ValueError("Views disagree on the reporting date or title")
    quotes = []
    for row in rows:
        if row["stance"] == "unstated":
            if row["evidence_quote"] or row["evidence_page"] is not None:
                raise ValueError("An unstated view cannot include a quotation")
        else:
            quotes.append(row)
    if require_quote and not quotes:
        raise ValueError("Selected report contains no stated China Treasury view")
    return name, digest, quotes


def verify_pdf(path, digest, quotes):
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
            raise ValueError("PDF hash does not match dashboard data")
    reader = PdfReader(path)
    page_text = {}
    for row in quotes:
        page, quote = row["evidence_page"], normalized(row["evidence_quote"])
        if not isinstance(page, int) or not 1 <= page <= len(reader.pages) or not 1 <= len(quote) <= 100:
            raise ValueError(f"Invalid evidence for {row['tenor']}")
        if page not in page_text:
            sheet = reader.pages[page - 1]
            page_text[page] = [normalized(sheet.extract_text()), normalized(sheet.extract_text(extraction_mode="layout"))]
        if not any(quote in variant for variant in page_text[page]):
            raise ValueError(f"Quote mismatch for {row['tenor']} on PDF page {page}")
        print(f"PDF evidence verified: {row['tenor']} page {page}")
    print(f"PDF verified: {len(reader.pages)} pages, {len(quotes)} quoted views")


def _index_anchored_pdf(raw):
    anchored_dir = str(ROOT / "pilot" / "anchored")
    if anchored_dir not in sys.path:
        sys.path.insert(0, anchored_dir)
    from source import index_pdf

    return index_pdf(raw)


def verify_anchored_pdf(report, path):
    """Cross-check an anchored_reports.json entry against its local PDF (SHA-256, pages, pids, quotes)."""
    name = report.get("source_file")
    digest = report.get("report_id")
    if not isinstance(name, str) or "/" in name or chr(92) in name or not name.endswith(".pdf"):
        raise ValueError(f"Unexpected anchored source filename: {name!r}")
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError(f"Unexpected anchored report SHA-256 for {name}")
    date.fromisoformat(str(report.get("report_date") or ""))
    if not path.is_file():
        raise ValueError(f"Missing local PDF for anchored report: {name}")
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError(f"PDF hash does not match anchored report: {name}")

    reader = PdfReader(path)
    num_pages = len(reader.pages)
    if num_pages < 1:
        raise ValueError(f"PDF has no readable pages: {name}")

    pages_hint = report.get("listing_pages") or num_pages
    match = weekly_broker(name, pages=pages_hint)
    manual = manual_identity(name, pdf_bytes=raw) if not match else None
    broker = match[0] if match else (manual or {}).get("broker")
    if not broker or report.get("broker") != broker:
        raise ValueError(f"Anchored broker mismatch for {name}: {report.get('broker')!r} vs {broker!r}")

    indexed = _index_anchored_pdf(raw)
    if indexed["report_id"] != digest:
        raise ValueError(f"Indexed PDF digest mismatch for {name}")
    by_pid = {p["pid"]: p for p in indexed["paragraphs"]}

    cards = report.get("cards")
    if not isinstance(cards, list):
        raise ValueError(f"Invalid cards list for {name}")

    page_text = {}
    evidence_count = 0
    for card in cards:
        bucket = card.get("bucket", "unknown")
        evidences = card.get("evidence")
        if not isinstance(evidences, list) or not evidences:
            raise ValueError(f"Missing evidence for {name} / {bucket}")
        for ev in evidences:
            page = ev.get("page")
            pid = ev.get("pid")
            text = ev.get("text")
            if type(page) is not int or not 1 <= page <= num_pages:
                raise ValueError(f"Out-of-range page {page!r} for {name} / {bucket} ({pid})")
            if not isinstance(pid, str) or pid not in by_pid:
                raise ValueError(f"Unknown paragraph pid {pid!r} for {name} / {bucket}")
            original = by_pid[pid]
            if original["page"] != page:
                raise ValueError(f"Page mismatch for {name} / {bucket} ({pid}): {page} != {original['page']}")
            expected_text = original["text"][:180]
            expected_excerpt = len(original["text"]) > 180
            if text != expected_text or bool(ev.get("excerpt")) != expected_excerpt:
                raise ValueError(f"Evidence text/excerpt mismatch for {name} / {bucket} ({pid})")
            quote_norm = normalized(text)
            if not quote_norm:
                raise ValueError(f"Empty evidence text for {name} / {bucket} ({pid})")
            if page not in page_text:
                sheet = reader.pages[page - 1]
                page_text[page] = [
                    normalized(sheet.extract_text() or ""),
                    normalized(sheet.extract_text(extraction_mode="layout") or ""),
                ]
            if not any(quote_norm in variant for variant in page_text[page]):
                raise ValueError(f"Direct PDF page text mismatch for {name} / {bucket} ({pid}) on page {page}")
            evidence_count += 1

    print(f"Anchored PDF verified: {name} ({num_pages} pages, {len(cards)} cards, {evidence_count} evidence items)")
    return {"source_file": name, "pages": num_pages, "cards": len(cards), "evidence": evidence_count}


def verify_new_anchored_reports(before, after, inbox):
    if not isinstance(before, list) or not isinstance(after, list):
        raise ValueError("Anchored report archives must be JSON lists")
    old_ids = {r["report_id"] for r in before}
    after_ids = [r["report_id"] for r in after]
    if len(after_ids) != len(set(after_ids)):
        raise ValueError("Anchored report refresh introduced duplicate report_ids")
    if not old_ids <= set(after_ids):
        raise ValueError("Anchored report refresh removed previously published reports")
    new_reports = [r for r in after if r["report_id"] not in old_ids]
    results = []
    for report in new_reports:
        results.append(verify_anchored_pdf(report, inbox / report["source_file"]))
    print(f"Pre-publication anchored PDF verification passed for {len(results)} new reports.")
    return results


def verify(target, inbox, data):
    if not re.fullmatch(r"[0-9]{1,12}", target):
        raise ValueError("Invalid selected report ID")
    if data["demo_mode"]:
        raise ValueError("No live dataset produced for the selected report")
    rows = [
        row for row in data["records"]
        if not row["is_demo"] and row["source_file"].startswith(target + "-")
    ]
    name, digest, quotes = report_identity(rows, require_quote=True)
    files = [path for path in inbox.glob("*.pdf") if path.is_file()]
    if not files:
        print("Selected report already present in the dashboard")
        return
    if len(files) != 1 or files[0].name != name:
        raise ValueError("Inbox contains a PDF outside the manual selection")
    verify_pdf(files[0], digest, quotes)


def verify_new_reports(before, after, inbox):
    old_ids = {row["report_id"] for row in before["records"] if not row["is_demo"]}
    published = [row for row in after["records"] if not row["is_demo"]]
    if not old_ids <= {row["report_id"] for row in published}:
        raise ValueError("A report refresh removed previously published records")
    for key in ("benchmark_yields", "benchmark_as_of", "benchmark_note", "benchmark_source_url"):
        if key in before and before[key] != after.get(key):
            raise ValueError("A report refresh changed benchmark data")
    new = {}
    for row in published:
        if row["report_id"] not in old_ids:
            new.setdefault(row["report_id"], []).append(row)
    for rows in new.values():
        name, digest, quotes = report_identity(rows)
        verify_pdf(inbox / name, digest, quotes)
    print(f"Pre-publication PDF verification passed for {len(new)} new reports.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--previous", type=Path, help="Verify every new report against the previous dashboard_data.json")
    parser.add_argument("--anchored-previous", type=Path, help="Verify every new report against the previous anchored_reports.json")
    parser.add_argument("--anchored", type=Path, default=ROOT / "anchored_reports.json", help="Path to current anchored_reports.json")
    parser.add_argument("--inbox", type=Path, default=ROOT / "reports_inbox", help="Directory containing downloaded local PDFs")
    args = parser.parse_args()
    if args.anchored_previous:
        with args.anchored_previous.open(encoding="utf-8-sig") as prev_stream:
            before_anchored = json.load(prev_stream)
        with args.anchored.open(encoding="utf-8-sig") as cur_stream:
            after_anchored = json.load(cur_stream)
        verify_new_anchored_reports(before_anchored, after_anchored, args.inbox)
    elif args.previous:
        with (ROOT / "dashboard_data.json").open(encoding="utf-8-sig") as stream:
            data = json.load(stream)
        with args.previous.open(encoding="utf-8-sig") as stream:
            verify_new_reports(json.load(stream), data, args.inbox)
    else:
        with (ROOT / "dashboard_data.json").open(encoding="utf-8-sig") as stream:
            data = json.load(stream)
        verify(os.environ["NXNY_REPORT_ID"], args.inbox, data)
