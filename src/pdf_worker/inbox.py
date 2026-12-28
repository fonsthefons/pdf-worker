"""Turn every book in ``file_inbox`` into a clean EPUB and PDF in ``file_outbox``.

Each book gets a folder ``file_work/<file name>/`` for what is made on the way: the PDF
the book is built from (``<stem>.pdf``: a copy, an OCR'd copy, or an ebook laid out as a
PDF), its review file and review crops. So ``pdf-worker review file_work/<name>/<stem>.pdf``
works with no options.

Each book's outputs go in a folder of their own, ``file_outbox/<stem>/`` (``book_folder``).
A book whose review file has rows to decide gets drafts in ``file_outbox/<stem>/drafts`` and
waits. Once ``review`` has saved decisions, the next run rebuilds it into its folder,
deletes the drafts and moves the original to ``file_work/converted``. A book with nothing
to review (an EPUB, most born-digital PDFs) is finished in one run. A born-digital book
is held only by margin-reference rows; its other open rows stay in the review file and
``report.md`` as an optional review. A scan is held by every open row.

An EPUB is rebuilt the same way as a converted PDF (``pdf_worker.epub_reader``): notes
as pop-ups, no front matter, a text cover. One it can't read is published as it is.

Every build of a PDF or ebook writes ``report.md`` in its work folder: errors found,
possible errors, what was fixed automatically and a grade (``pdf_worker.book_report``).

A book's settings (the formats to make, title, author...) are kept in its work folder's
``settings.json``, so the rebuild after the review makes the same files.

A folder in the inbox holds several PDFs of one book: the best for the build is used
(``pdf_worker.copies``), the outputs are named after the folder, and the result line and
report say which copy was used and why. The choice is kept (``copy.json``).
"""

import contextlib
import json
import os
import re
import shutil
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from toolbox.ocr.tesseract import OcrError

from pdf_worker import (
    book_report,
    convert,
    copies,
    ebook_to_pdf,
    epub_mimetype,
    epub_reader,
    kindle,
    marking,
    review,
    spreads,
)
from pdf_worker.document import open_pdf
from pdf_worker.errors import PdfWorkerError
from pdf_worker.fixes import default_fixes_path, read_fixes
from pdf_worker.marks import default_marks_path, prev_path
from pdf_worker.ocr import OcrEngineMissingError
from pdf_worker.ocr_check import assess_text_layer

INBOX, WORK, OUTBOX = "file_inbox", "file_work", "file_outbox"
DRAFTS, CONVERTED = "drafts", "converted"
EBOOKS = {".fb2", ".mobi", ".txt"}  # laid out as a PDF, then built like a PDF
PADDLE_MARK = "paddle"  # in a work folder: build from PaddleOCR-VL's blocks
AUTO_ROWS = "auto-rows.json"  # in a work folder: those blocks as ``auto`` repaired them
DRAFT_MARK = "draft"  # in a work folder: drafts are out, waiting for the review
PREPARED = "prepared.json"  # in a work folder: how the text was obtained
LAYOUT = "layout.json"  # in a work folder: {"doubtful_pages": n} after a draft build
SETTINGS = "settings.json"  # in a work folder: the book's formats and convert options
CHOSEN = "copy.json"  # in a folder book's work folder: the copy used, and why
MARGIN_KINDS = ("margin-est", "margin-missing")  # the rows that hold a born-digital book
BLOCKS = ".blocks.jsonl"  # <stem>.blocks.jsonl in a work folder: the book's structure
SPREADS = ".spreads.pdf"  # <stem>.spreads.pdf in a work folder: the book's spreads cut
# What a book can be made into; "searchable" is the PDF the book was built from (OCR'd).
FORMATS = (*convert.FORMATS, "searchable")
DEFAULT_FORMATS = ("epub", "pdf", "typ")
BOOK_OPTIONS = ("title", "author", "language", "notes_at", "margin_refs")  # convert_pdf's
_LAYOUT_SAID: set[str] = set()  # why the layout model is missing, once said


@dataclass
class BookResult:
    name: str
    state: str  # finished, draft, waiting, mark, skipped, failed
    detail: str = ""
    review_pdf: Path | None = None  # draft/waiting: the PDF to give `pdf-worker review`
    mark_pdf: Path | None = None  # mark: the PDF to give `pdf-worker mark`


def process(
    root: str | Path,
    engine: str = "auto",
    say: Callable[[str], None] = lambda message: None,
    on_step: Callable[[str, str], Callable[[int, int], None]] | None = None,
    book: str | Path | None = None,
    settings: dict | None = None,
    finish: bool = False,
) -> list[BookResult]:
    """Process every file in ``root/file_inbox``; a failing book doesn't stop the rest.
    ``book``: only this file, copied into the inbox first if it isn't there. ``settings``
    (``formats``, ``BOOK_OPTIONS``) are saved for each book processed and used by its
    later runs too. ``finish``: the book is built as final even with words left to review
    (a draft without waiting for review decisions; a finished book rebuilt)."""
    root = Path(root)
    for folder in (root / INBOX, root / WORK / CONVERTED, root / OUTBOX):
        folder.mkdir(parents=True, exist_ok=True)
    if book and Path(book).resolve().parent != (root / INBOX).resolve():
        shutil.copy2(book, root / INBOX / Path(book).name)
    tidy_outbox(root)
    results = []
    for path in sorted((root / INBOX).iterdir()):
        if path.name.startswith(".") or _is_marks(path):
            continue  # a book's marks file goes with its book (``_process_book``)
        if book and path.name != Path(book).name:
            continue
        say(f"{path.name}:")
        try:
            results.append(_process_book(root, path, engine, say, on_step, settings or {}, finish))
        except (PdfWorkerError, OcrError) as exc:
            results.append(BookResult(path.name, "failed", str(exc)))
    return results


def cleanable(root: str | Path) -> list[Path]:
    """What belongs to no book left in the inbox: work folders, the finished books'
    originals (``file_work/converted``) and drafts. The outbox's finished files stay."""
    root = Path(root)
    pending = [p for p in _listed(root / INBOX) if not p.name.startswith(".")]
    stems = {_stem(p) for p in pending}
    pending = [p.name for p in pending]
    out = []
    for path in _listed(root / WORK):
        if path.name == CONVERTED:
            out += _listed(path)
        elif path.name not in pending:
            out.append(path)
    out += [
        p / DRAFTS for p in _listed(root / OUTBOX) if p.name not in stems and (p / DRAFTS).is_dir()
    ]
    return out


def clean(paths: list[Path]) -> None:
    """Delete what ``cleanable`` listed."""
    for path in paths:
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
        else:
            path.unlink(missing_ok=True)


def books(root: str | Path) -> dict:
    """The books by stage: ``new`` (in the inbox, no draft yet), ``drafts`` (waiting for
    the review) and ``done`` (originals in ``file_work/converted``, with the outputs that
    exist in the outbox). Each has name, kind (scan/text/ebook/unknown before prepare) and
    formats; paths are strings."""
    root = Path(root)
    found = {"new": [], "drafts": [], "done": []}

    def item(path: Path) -> dict:
        work = root / WORK / path.name
        info = json.loads((work / PREPARED).read_text()) if (work / PREPARED).exists() else {}
        kind = "ebook" if path.suffix.lower() == ".epub" else "unknown"  # an EPUB: no prepare
        if info:
            kind = "ebook" if info.get("how", "").startswith("ebook") else "text"
            kind = "scan" if info.get("ocr") else kind
        formats = _settings(work, {}).get("formats", DEFAULT_FORMATS)
        return {"name": path.name, "kind": kind, "formats": list(formats)}

    for path in _listed(root / INBOX):
        if path.name.startswith(".") or _is_marks(path):
            continue
        entry, work = item(path), root / WORK / path.name
        if (work / DRAFT_MARK).exists():
            pdf = work / f"{_stem(path)}.pdf"
            holding, optional = _holding(read_fixes(default_fixes_path(pdf)), work)
            found["drafts"].append(
                entry
                | {
                    "folder": str(book_folder(root, _stem(path)) / DRAFTS),
                    "grade": _grade(work / "report.md"),
                    "words": len(holding),
                    "optional": optional,
                    "report": str(work / "report.md"),
                    "review_pdf": str(pdf),
                    "layout": _read_json(work / LAYOUT),
                }
            )
        else:
            found["new"].append(entry)
    for path in _listed(root / WORK / CONVERTED):
        if path.name.startswith(".") or _is_marks(path):
            continue
        folder = book_folder(root, _stem(path))
        # Everything made from it: formats, Kindle copy, summaries (not their blocks files).
        outputs = [
            o
            for o in _listed(folder)
            if o.is_file() and not o.name.startswith(".") and not o.name.endswith(BLOCKS)
        ]
        work = root / WORK / path.name
        pdf, report = work / f"{_stem(path)}.pdf", work / "report.md"
        fixes = default_fixes_path(pdf)
        # report.md is written last in a build, after the review file.
        built = report.stat().st_mtime if report.exists() else 0
        found["done"].append(
            item(path)
            | {
                "folder": str(folder),
                "outputs": [str(o) for o in outputs],
                "original": str(path),
                # Rows still open: a born-digital book is finished with them (optional).
                "words": len(review.open_rows(read_fixes(fixes))) if pdf.exists() else 0,
                "review_pdf": str(pdf) if pdf.exists() else None,
                "report": str(report) if report.exists() else None,
                "grade": _grade(report),
                # Decisions saved (or AI fixes made) since the outputs were built.
                "changed": fixes.exists() and fixes.stat().st_mtime > built,
            }
        )
    return found


def _grade(report: Path) -> str | None:
    found = re.search(r"\*\*Grade (\w)\*\*", report.read_text()) if report.exists() else None
    return found[1] if found else None


def reopen(root: str | Path, name: str) -> None:
    """Move a finished book's original (and its marks files) from ``file_work/converted``
    back into the inbox, so the next run rebuilds it. Never overwrites: refused if the
    inbox already holds something of that name. The outbox files stay until the rebuild
    replaces them."""
    root = Path(root)
    filed = root / WORK / CONVERTED / name
    if not filed.exists():
        raise PdfWorkerError(f"no finished book named '{name}'")
    moves = [(filed, root / INBOX / name)]
    if filed.is_file():
        for given in (default_marks_path(filed), prev_path(default_marks_path(filed))):
            if given.exists():
                moves.append((given, root / INBOX / given.name))
    if taken := [t.name for _, t in moves if t.exists()]:
        raise PdfWorkerError(f"the inbox already has {', '.join(taken)}")
    for source, target in moves:
        os.replace(source, target)


def _listed(folder: Path) -> list[Path]:
    return sorted(folder.iterdir()) if folder.is_dir() else []


def _is_marks(path: Path) -> bool:
    return path.name.endswith((".marks.json", ".marks.prev.json"))


def _stem(entry: Path) -> str:
    """The name of a book's outputs: a file's stem, or a folder's whole name."""
    return entry.name if entry.is_dir() else entry.stem


def _own_stem(name: str) -> str:
    """The book an output's name says: without ``_images``, ``.blocks.jsonl``, its suffix,
    and a ``.summary-…``, ``.kindle`` or ``.searchable`` part."""
    if name.endswith("_images"):
        return name.removesuffix("_images")
    stem = Path(name.removesuffix(BLOCKS)).stem
    return re.sub(r"\.(summary-[^.]*|kindle|searchable)$", "", stem)


def book_folder(root: str | Path, stem: str) -> Path:
    """``file_outbox/<stem>``: everything made from one book (its drafts in ``drafts/``)."""
    return Path(root) / OUTBOX / stem


def tidy_outbox(root: str | Path) -> None:
    """Move the loose files earlier runs left in ``file_outbox`` (and ``file_outbox/drafts``)
    into their book's folder: a book's in the inbox or ``converted`` by its name, any other
    by the file's own name (``x.summary-0.md``, ``x.kindle.epub``: ``x``)."""
    root = Path(root)
    entries = _listed(root / INBOX) + _listed(root / WORK / CONVERTED)
    stems = sorted({_stem(p) for p in entries if not _is_marks(p)}, key=len, reverse=True)
    for loose, drafts in ((root / OUTBOX, ""), (root / OUTBOX / DRAFTS, DRAFTS)):
        for path in _listed(loose):
            if path.name.startswith(".") or (path.is_dir() and not path.name.endswith("_images")):
                continue  # a book's folder already (or the old drafts folder)
            # The longest stem first: "Book 2.epub" is Book 2's, not Book's.
            stem = next(
                (s for s in stems if path.name.startswith((s + ".", s + "_images"))),
                _own_stem(path.name),
            )
            folder = book_folder(root, stem) / drafts
            folder.mkdir(parents=True, exist_ok=True)
            if not (folder / path.name).exists():
                os.replace(path, folder / path.name)
    with contextlib.suppress(OSError):
        (root / OUTBOX / DRAFTS).rmdir()  # only when emptied


def _process_book(root, entry, engine, say, on_step, given, finish=False) -> BookResult:
    """``entry``: a book's file, or a folder of copies of it (the best one is used)."""
    name, stem = entry.name, _stem(entry)
    outbox, work = book_folder(root, stem), root / WORK / entry.name
    original, chosen = entry, ""
    if entry.is_dir():
        original, chosen = _chosen_copy(entry, work, say)
        if original is None:
            return BookResult(name, "skipped", "no PDF in the folder")
    suffix = original.suffix.lower()
    if suffix == ".epub":
        outbox.mkdir(exist_ok=True)
        detail = _rebuild_epub(original, outbox / f"{stem}.epub", outbox / f"{stem}.pdf", say)
        # shortcut: EPUB inputs always give EPUB + PDF; convert reads PDFs only.
        other = [f for f in given.get("formats", ()) if f not in DEFAULT_FORMATS]
        skipped = f"; not made from an EPUB: {', '.join(other)}" if other else ""
        return _finish(root, entry, f"{detail}{skipped}")
    if suffix != ".pdf" and suffix not in EBOOKS:
        return BookResult(name, "skipped", "not a PDF or an ebook")

    work.mkdir(exist_ok=True)
    settings = _settings(work, given)
    formats = settings.get("formats", DEFAULT_FORMATS)
    pdf = work / f"{stem}.pdf"
    fixes = default_fixes_path(pdf)
    draft_mark = work / DRAFT_MARK
    reviewed = draft_mark.exists()
    chosen = f"{chosen}; " if chosen else ""
    # The marks are made on the PDF the book is built from (OCR'd for a scan), so they
    # live beside it; marks given beside the original (a text PDF's) are copied there.
    marked, given_marks = default_marks_path(pdf), default_marks_path(original)
    if given_marks.exists() and (
        not marked.exists() or given_marks.stat().st_mtime > marked.stat().st_mtime
    ):
        shutil.copy2(given_marks, marked)
    if (
        reviewed
        and not finish
        and not any(
            f.exists() and f.stat().st_mtime > draft_mark.stat().st_mtime for f in (fixes, marked)
        )
    ):
        return BookResult(name, "waiting", f"{chosen}to review", pdf)
    if not pdf.exists():
        _prepare(original, pdf, engine, say)
    if settings.get("mark") and not marked.exists():
        return BookResult(name, "mark", f"{chosen}to mark", mark_pdf=pdf)
    target = outbox if reviewed else outbox / DRAFTS
    target.mkdir(parents=True, exist_ok=True)
    say(f"  building: {', '.join(formats)}")
    conversion = _build(original, stem, pdf, target, say, on_step, settings)
    note = ""
    if "searchable" in formats and (work / PADDLE_MARK).exists():
        note = "; no searchable PDF (PaddleOCR-VL adds no text layer)"
    elif "searchable" in formats:
        _copy(pdf, _outputs(target, stem, ["searchable"])[0])
    rows = read_fixes(fixes)
    holding, optional = _holding(rows, work)
    left = len(holding)
    final = reviewed or finish or not left
    state = "final" if final else "draft"
    graded = chosen + _write_report(name, pdf, conversion, rows, state, chosen) + note
    if final:
        if target != outbox:
            for out in _outputs(target, stem, formats):
                if out.exists():
                    os.replace(out, outbox / out.name)
            # The .typ's pictures (its cover) go with it; ``_finish`` drops the drafts' copy.
            images = target / f"{stem}_images"
            if images.is_dir():
                shutil.rmtree(outbox / images.name, ignore_errors=True)
                os.replace(images, outbox / images.name)
        undecided = f"; {left} row(s) to review left undecided" if left else ""
        if optional and not left:
            undecided = f"; {optional} row(s) left for an optional review"
        return _finish(root, entry, graded + undecided)
    _count_doubtful(pdf, marked, work / LAYOUT)
    draft_mark.touch()
    return BookResult(name, "draft", f"{graded}; {left} row(s) to review", pdf)


def _read_json(path: Path):
    return json.loads(path.read_text()) if path.exists() else None


def _count_doubtful(pdf: Path, marks_path: Path, out: Path) -> None:
    """Save how many pages the style sheet finds doubtful (about 6 s per 300 pages)."""
    try:
        with open_pdf(pdf) as doc:
            classified = marking.Book(doc, pdf, marks_path).classified()
    except Exception:  # only an extra for the Books page: never fail the draft over it
        return
    count, page = 0, 0
    while (page := classified.next_doubtful(page)) is not None:
        count += 1
    _write_text(out, json.dumps({"doubtful_pages": count}))


def _holding(rows, work: Path) -> tuple[list, int]:
    """The open rows that keep a book a draft, and how many others are left optional.
    A scan: every open row holds. A born-digital book: only margin references do."""
    open_rows = review.open_rows(rows)
    if _is_scan(work):
        return open_rows, 0
    margin = [f for f in rows if f.kind in MARGIN_KINDS and not f.action and f.status != "stale"]
    return margin, len(open_rows)


def _is_scan(work: Path) -> bool:
    """The book in this work folder was read by OCR."""
    info = json.loads((work / PREPARED).read_text()) if (work / PREPARED).exists() else {}
    return info.get("ocr", False) or (work / PADDLE_MARK).exists()


def _chosen_copy(folder: Path, work: Path, say) -> tuple[Path | None, str]:
    """The folder's best PDF (``pdf_worker.copies``) and why; chosen once, so the runs
    after the review build the same copy."""
    work.mkdir(parents=True, exist_ok=True)
    saved = work / CHOSEN
    if saved.exists():
        choice = json.loads(saved.read_text())
        if (folder / choice["copy"]).exists():
            return folder / choice["copy"], choice["why"]
    pdfs = [p for p in _listed(folder) if p.suffix.lower() == ".pdf" and p.name[0] != "."]
    if not pdfs:
        return None, ""
    say(f"  comparing {len(pdfs)} copies")
    ranked = copies.rank_copies(pdfs)
    for check in ranked:
        say(f"    {check.path.name}: {check.summary()}")
    why = f"copy used: {ranked[0].path.name} ({ranked[0].summary()})"
    if ranked[1:]:
        why += "; not used: " + "; ".join(f"{c.path.name} ({c.summary()})" for c in ranked[1:])
    _write_text(saved, json.dumps({"copy": ranked[0].path.name, "why": why}))
    return ranked[0].path, why


def _settings(work: Path, given: dict) -> dict:
    """The book's saved settings, updated with (and saved with) the ones ``given`` now."""
    path = work / SETTINGS
    saved = json.loads(path.read_text()) if path.exists() else {}
    if given:
        saved |= given
        _write_text(path, json.dumps(saved))
    return saved


def _write_report(name, pdf, conversion, rows, state, chosen="") -> str:
    """Write ``report.md`` in the book's work folder; return a one-line summary."""
    work = pdf.parent
    info = json.loads((work / PREPARED).read_text()) if (work / PREPARED).exists() else {}
    report = book_report.BookReport(
        name,
        how=info.get("how", "not recorded (prepared before reports existed)"),
        ocr=info.get("ocr", False),
        language=conversion.metadata.language,
        notes=info.get("notes", []) + ([chosen.removesuffix("; ")] if chosen else []),
        corrected=info.get("corrected", {}),
    )
    report.corrected["lost note references found again"] = len(conversion.restored_refs)
    report.corrected["garbled words read again (Greek or the book's language)"] = (
        conversion.reread_words
    )
    report.left_out["facing pages of a bilingual edition's original"] = conversion.facing_pages
    book_report.count_rows(report, rows)
    paddle = (work / PADDLE_MARK).exists()  # built from Paddle's blocks, not the layer
    book_report.count_words(report, pdf, conversion.output_path, compare=not paddle)
    path = work / "report.md"
    _write_text(path, book_report.markdown(report, state))
    return f"grade {report.grade}, {report.open_rows} open row(s); report: '{path}'"


def _write_text(path: Path, text: str) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _rebuild_epub(epub: Path, output: Path, pdf: Path, say) -> str:
    """Rebuild the EPUB and lay out its PDF like a converted PDF's
    (``pdf_worker.epub_reader``); one it can't read is published as it is, its PDF
    laid out from it."""
    say("  rebuilding the EPUB and laying out the PDF")
    try:
        report = epub_reader.rebuild_epub(epub, output, pdf_path=pdf)
    except Exception as exc:  # an unreadable EPUB must not stop the other books
        _publish_epub(epub, output)
        ebook_to_pdf.ebook_to_pdf(output, pdf)
        return f"EPUB kept as it is ({exc or type(exc).__name__}), PDF laid out"
    notes, dropped = report.stats.notes, len(report.dropped)
    return f"EPUB rebuilt ({notes} note(s), {dropped} page(s) left out), PDF laid out"


def _publish_epub(epub: Path, output: Path) -> None:
    """Copy the EPUB to ``output``, its mimetype entry repaired if needed."""
    fd, tmp = tempfile.mkstemp(dir=output.parent, suffix=".epub.tmp")
    os.close(fd)
    try:
        shutil.copyfile(epub, tmp)
        if epub_mimetype.problem(tmp):
            epub_mimetype.fix(tmp)
        os.replace(tmp, output)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _prepare(original: Path, pdf: Path, engine: str, say) -> None:
    """Write ``pdf``, the PDF the book is built from, and ``prepared.json``: how its
    text was obtained, for the report."""
    if original.suffix.lower() in EBOOKS:
        say("  laying out the ebook as a PDF")
        ebook_to_pdf.ebook_to_pdf(original, pdf)
        _write_text(pdf.parent / PREPARED, json.dumps({"how": "ebook laid out as a PDF"}))
        return
    if engine == "auto":
        if not default_marks_path(original).exists():
            try:
                return _prepare_auto(original, pdf, say)
            except OcrEngineMissingError as exc:
                say(f"  {exc}; reading with Tesseract")
        engine = "tesseract"  # also a marked book: the marks way, on its own pages
    with open_pdf(original) as doc:
        sheets = spreads.judge_book(doc)
    cut = sum(s.cut for s in sheets)
    spread_note = [f"{cut} spread sheets cut in two"] if cut else []
    if cut and default_marks_path(original).exists():  # made on the sheets: kept so
        spread_note = [f"{cut} spread sheets not cut: the marks given are for the sheets"]
        cut = 0
    if cut:  # both engines read the cut PDF: one printed page per page
        say(f"  cutting {cut} spread sheet(s) in two")
        cut_pdf = pdf.with_name(pdf.stem + SPREADS)  # never the book's own name
        spreads.split(original, cut_pdf, sheets)
        original = cut_pdf
    with open_pdf(original) as doc:
        assessment = assess_text_layer(doc)
    say(f"  text layer: {assessment.reason}")
    info = {
        "ocr": bool(assessment.mode) or assessment.scanned_pages >= 0.5,
        "notes": [
            f"Text-layer check (sampled pages): {assessment.text_pages:.0%} with text, "
            f"{assessment.scanned_pages:.0%} scanned, {assessment.suspect_words:.1%} words "
            f"look misread, {assessment.jittery_lines:.0%} jittery lines"
        ]
        + spread_note,
    }
    if engine == "paddle" and assessment.mode:
        # Built from Paddle's blocks of the original; the review finds its crops by content.
        (pdf.parent / PADDLE_MARK).touch()
        _copy(original, pdf)
        info["how"] = f"PaddleOCR-VL ({assessment.reason})"
        _write_text(pdf.parent / PREPARED, json.dumps(info))
        return
    if assessment.mode:
        say(f"  OCR ({assessment.mode}, {engine})")
    with kindle.ocr_and_vote(original, pdf.parent, assessment, engine=engine) as (
        source,
        ocr_report,
        vote_report,
    ):
        _copy(source, pdf)
    if ocr_report:
        guessed = " (guessed)" if ocr_report.languages_guessed else ""
        info["how"] = (
            f"Tesseract OCR, mode {ocr_report.mode}, language "
            f"{'+'.join(ocr_report.languages)}{guessed} ({assessment.reason})"
        )
    else:
        info["how"] = f"the PDF's own text layer ({assessment.reason})"
    if vote_report and vote_report.skipped:
        info["notes"].append(f"Second readings skipped: {vote_report.skipped}")
    elif vote_report:
        info["corrected"] = {
            "words changed by second readings (Tesseract + Apple Vision)": vote_report.fixes
        }
    _write_text(pdf.parent / PREPARED, json.dumps(info))


def _prepare_auto(original: Path, pdf: Path, say) -> None:
    """``_prepare`` with the ``auto`` engine (``pdf_worker.auto``)."""
    from pdf_worker import auto

    say("  reading the pages")
    with auto.prepare(original, pdf.parent) as book:
        _copy(book.pdf, pdf)
        if book.spreads:  # kept under its own name, as the other engines do
            _copy(book.pdf, pdf.with_name(pdf.stem + SPREADS))
    scan = book.rows is not None
    how = "PaddleOCR-VL with repairs" if scan else "the PDF's own text layer"
    say(f"  read with {how}")
    notes = [f"{book.spreads} spread sheets cut in two"] if book.spreads else []
    if scan:
        (pdf.parent / PADDLE_MARK).touch()
        _write_text(pdf.parent / AUTO_ROWS, json.dumps(book.rows))
    info = {"how": how, "ocr": scan, "notes": notes}
    changed = {
        "Greek words read again by Tesseract": book.greek,
        "words changed by second readings": book.words,
        "handwritten pages (check them)": book.handwritten,
    }
    if any(changed.values()):
        info["corrected"] = {name: n for name, n in changed.items() if n}
    _write_text(pdf.parent / PREPARED, json.dumps(info))


def _copy(source: Path, target: Path) -> None:
    fd, tmp = tempfile.mkstemp(dir=target.parent, suffix=".pdf.tmp")
    os.close(fd)
    try:
        shutil.copyfile(source, tmp)
        os.replace(tmp, target)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def layout_rows(pdf: Path, say, on_step) -> dict[int, dict] | None:
    """The layout model's boxes for every page (``paddle_ocr.layout_pages``), for a book
    built from its text layer (``build_book``).
    Without them (no Paddle environment, or the model failed) the book is built by the
    rules alone; that is said once a run."""
    from pdf_worker.ocr import OcrError
    from pdf_worker.paddle_ocr import layout_pages

    say("  looking at the pages")
    try:
        return layout_pages(pdf, on_step and on_step("Looking at the pages", "pages"))
    except OcrError as exc:
        if str(exc) not in _LAYOUT_SAID:
            _LAYOUT_SAID.add(str(exc))
            say(f"  no layout model, going on without it: {exc}")
        return None


def _scanned_pdf(pdf: str | Path) -> bool:
    from pdf_worker import auto

    with open_pdf(pdf) as doc:
        return auto.is_scan(doc)


def build_book(
    pdf: str | Path,
    output: str | Path,
    fmt: str = "epub",
    *,
    source_pdf: str | Path | None = None,
    scan: bool = False,
    paddle_rows: list[dict] | None = None,
    layout: bool = True,
    sentence_check: bool = True,
    say: Callable[[str], None] = lambda message: None,
    on_step: Callable[[str, str], Callable[[int, int], None]] | None = None,
    **options,
) -> convert.ConvertReport:
    """The one build of a book from its text, for ``process``, ``convert``, ``kindle`` and
    the tools that build books, so a PDF gives the same book whichever way it is built.

    ``pdf`` is read as it is: the OCR stays with each caller (``process`` and ``kindle``
    judge the text layer and OCR when needed, ``convert`` only with ``--ocr``), which
    says what it chose: ``scan`` (the text came from OCR) or ``paddle_rows``
    (PaddleOCR-VL's blocks: built from them). Otherwise a scan gets the layout model's
    boxes (``layout``; ``layout_rows``); a born-digital PDF does not (10 times slower
    and, on the measured book, more false headings). The sentence check runs on scans only. The
    review file is ``<stem>.fixes.tsv`` beside ``source_pdf`` (the original, whose
    metadata and file name are used; default ``pdf``) unless ``fixes_path`` is given.
    Marks and tags are ``convert_pdf``'s (``marks``, ``tags``: on unless turned off).
    ``options`` go to ``convert.convert_pdf``."""
    source_pdf = Path(source_pdf or pdf)
    boxes = None
    if layout and not paddle_rows and (scan or _scanned_pdf(pdf)):
        boxes = layout_rows(Path(pdf), say, on_step)
    options["fixes_path"] = options.get("fixes_path") or default_fixes_path(source_pdf)
    return convert.convert_pdf(
        pdf,
        output,
        fmt,
        paddle_rows=paddle_rows,
        on_step=None if paddle_rows else on_step,
        source_pdf=source_pdf,
        layout_rows=boxes,
        sentence_check=sentence_check and scan,
        **options,
    )


def _build(original: Path, stem: str, pdf: Path, folder: Path, say, on_step, settings):
    """Write the book's formats into ``folder``; return the EPUB's report. The EPUB is
    always made (the report counts its words): in the work folder when not asked for.
    The book is built once; its structure is kept as ``<stem>.blocks.jsonl`` in the work
    folder (``toolbox.blocks.file``)."""
    rows = None
    if (pdf.parent / AUTO_ROWS).exists():
        rows = json.loads((pdf.parent / AUTO_ROWS).read_text(encoding="utf-8"))
    elif (pdf.parent / PADDLE_MARK).exists():
        from pdf_worker.paddle_ocr import paddle_pages

        with open_pdf(pdf) as doc:
            rows = paddle_pages(pdf, list(range(doc.page_count)))
    formats = settings.get("formats", DEFAULT_FORMATS)
    also = {f: _outputs(folder, stem, [f])[0] for f in formats if f not in ("epub", "searchable")}
    return build_book(
        pdf,
        _outputs(folder if "epub" in formats else pdf.parent, stem, ["epub"])[0],
        "epub",
        # The original's PDF metadata and file name, not the copy's.
        source_pdf=original if original.suffix.lower() == ".pdf" else pdf,
        scan=_is_scan(pdf.parent),
        paddle_rows=rows,
        sentence_check=bool(settings.get("sentence_check", True)),
        say=say,
        on_step=on_step,
        fixes_path=default_fixes_path(pdf),  # the work folder's, beside the PDF built from
        also=also,
        **{"notes_at": "page"} | {k: settings[k] for k in BOOK_OPTIONS if k in settings},
        blocks_path=pdf.parent / f"{stem}{BLOCKS}",
    )


def _outputs(folder: Path, stem: str, formats=FORMATS) -> list[Path]:
    # shortcut: book.pdf and book.epub in one inbox write the same outputs; the later
    # one wins. Name them by file name if both forms of a book ever arrive together.
    return [
        folder / f"{stem}{'.searchable.pdf' if f == 'searchable' else convert.FORMATS[f]}"
        for f in formats
    ]


def _finish(root: Path, entry: Path, detail: str) -> BookResult:
    """The book is in the outbox: drop its drafts and file its file (or folder) away."""
    shutil.rmtree(book_folder(root, _stem(entry)) / DRAFTS, ignore_errors=True)
    (root / WORK / entry.name / DRAFT_MARK).unlink(missing_ok=True)
    filed = root / WORK / CONVERTED / entry.name
    if filed.is_dir():  # an earlier run's folder of copies
        shutil.rmtree(filed)
    if entry.is_file():  # its marks, given beside it, go with it
        for given in (default_marks_path(entry), prev_path(default_marks_path(entry))):
            if given.exists():
                os.replace(given, filed.parent / given.name)
    os.replace(entry, filed)
    return BookResult(entry.name, "finished", detail)
