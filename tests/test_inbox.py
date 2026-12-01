import os
import shutil
import zipfile

import pymupdf
import pytest

from pdf_worker import convert, epub_mimetype, inbox, paddle_ocr
from pdf_worker.convert import convert_pdf
from pdf_worker.fixes import Fix

TEXT = ["Chapter One\n\nIt was a quiet morning in the village.", "The end of the story."]


@pytest.fixture(autouse=True)
def _no_layout_model(tmp_path, monkeypatch):
    # The layout model is slow and not used yet: these tests run without it.
    monkeypatch.setenv("PDF_WORKER_PADDLE_PYTHON", str(tmp_path / "no-paddle" / "python"))
    monkeypatch.setattr(inbox, "_LAYOUT_SAID", set())


def test_without_the_layout_model_books_are_built_and_it_is_said_once(make_pdf, tmp_path):
    root = tmp_path / "root"
    (root / inbox.INBOX).mkdir(parents=True)
    os.replace(make_pdf(TEXT), root / inbox.INBOX / "a.pdf")
    os.replace(make_pdf(TEXT), root / inbox.INBOX / "b.pdf")
    said = []

    results = inbox.process(root, say=said.append)

    assert [r.state for r in results] == ["finished", "finished"]
    assert len([s for s in said if "layout model" in s]) == 1


def test_the_layout_rows_reach_the_conversion(make_pdf, tmp_path, monkeypatch):
    rows = {0: {"page": 0, "width": 100, "height": 100, "blocks": []}}
    monkeypatch.setattr(paddle_ocr, "layout_pages", lambda pdf, on_page=None: rows)
    given = []
    real = convert.convert_pdf
    monkeypatch.setattr(
        convert, "convert_pdf", lambda *a, **k: given.append(k["layout_rows"]) or real(*a, **k)
    )
    root = tmp_path / "root"
    (root / inbox.INBOX).mkdir(parents=True)
    os.replace(make_pdf(TEXT), root / inbox.INBOX / "a.pdf")

    inbox.process(root)

    assert given and all(g is rows for g in given)


def test_the_sentence_check_reaches_the_build_of_scans_only(make_pdf, tmp_path, monkeypatch):
    given = []
    real = convert.convert_pdf
    monkeypatch.setattr(
        convert,
        "convert_pdf",
        lambda *a, **k: given.append(k["sentence_check"]) or real(*a, **k),
    )
    root = tmp_path / "root"
    (root / inbox.INBOX).mkdir(parents=True)
    os.replace(make_pdf(TEXT), root / inbox.INBOX / "a.pdf")
    inbox.process(root, settings={"sentence_check": True})
    assert given and not any(given)  # born-digital: never

    given.clear()
    scan = tmp_path / "root2"
    (scan / inbox.INBOX).mkdir(parents=True)
    os.replace(make_pdf(TEXT), scan / inbox.INBOX / "b.pdf")
    work = scan / inbox.WORK / "b.pdf"
    work.mkdir(parents=True)
    shutil.copy(scan / inbox.INBOX / "b.pdf", work / "b.pdf")
    (work / inbox.PREPARED).write_text('{"ocr": true}')
    inbox.process(scan, settings={"sentence_check": True})
    assert given == [True]  # one build for every format


def test_born_digital_pdf_and_epub_are_finished_in_one_run(make_pdf, tmp_path):
    root = tmp_path / "root"
    (root / inbox.INBOX).mkdir(parents=True)
    pdf = make_pdf(TEXT)
    epub = tmp_path / "book.epub"
    convert_pdf(pdf, epub, "epub", title="Book", author="A. Writer", language="en")
    _mimetype_last(epub, root / inbox.INBOX / "book.epub")
    os.replace(pdf, root / inbox.INBOX / "sample.pdf")
    (root / inbox.INBOX / "notes.docx").write_text("not a book")

    results = {r.name: r.state for r in inbox.process(root)}

    assert results == {"book.epub": "finished", "notes.docx": "skipped", "sample.pdf": "finished"}
    out = root / inbox.OUTBOX
    # One folder per book, nothing loose; a skipped file gets none.
    assert sorted(str(p.relative_to(out)) for p in out.rglob("*")) == [
        "book",
        "book/book.epub",
        "book/book.pdf",
        "sample",
        "sample/sample.epub",
        "sample/sample.pdf",
        "sample/sample.typ",  # an EPUB input gives EPUB + PDF only; its cover is text
    ]
    assert epub_mimetype.problem(out / "book" / "book.epub") is None
    assert epub_mimetype.problem(out / "sample" / "sample.epub") is None
    # Every EPUB has its contents as a page; an EPUB input's PDF is laid out like a
    # converted PDF's: with an outline.
    for stem in ("book", "sample"):
        with zipfile.ZipFile(out / stem / f"{stem}.epub") as z:
            assert '<itemref idref="nav"/>' in z.read("OEBPS/content.opf").decode()
    with pymupdf.open(out / "book" / "book.pdf") as pdf:
        assert pdf.get_toc()
    assert sorted(p.name for p in (root / inbox.WORK / inbox.CONVERTED).iterdir()) == [
        "book.epub",
        "sample.pdf",
    ]
    assert [p.name for p in (root / inbox.INBOX).iterdir()] == ["notes.docx"]


SPELLING, NOTE = Fix("1", "1", "spelling", "teh"), Fix("2", "1", "chars", "3")
MARGIN = Fix("3", "1", "margin-est", "A 12")


def _run_with_rows(make_pdf, tmp_path, monkeypatch, rows, ocr=False, finish=False):
    monkeypatch.setattr(inbox, "read_fixes", lambda path: rows)
    root = tmp_path / "root"
    (root / inbox.INBOX).mkdir(parents=True)
    os.replace(make_pdf(TEXT), root / inbox.INBOX / "sample.pdf")
    if ocr:  # a scan: its OCR'd PDF is already in the work folder
        work = root / inbox.WORK / "sample.pdf"
        work.mkdir(parents=True)
        shutil.copy2(root / inbox.INBOX / "sample.pdf", work / "sample.pdf")
        (work / inbox.PREPARED).write_text('{"how": "OCR", "ocr": true}')
    [result] = inbox.process(root, finish=finish)
    return result


def test_born_digital_book_is_held_only_by_margin_rows(make_pdf, tmp_path, monkeypatch):
    done = _run_with_rows(make_pdf, tmp_path / "a", monkeypatch, [SPELLING, NOTE])
    assert done.state == "finished"
    assert "2 row(s) left for an optional review" in done.detail
    held = _run_with_rows(make_pdf, tmp_path / "b", monkeypatch, [SPELLING, NOTE, MARGIN])
    assert held.state == "draft"
    assert "1 row(s) to review" in held.detail


def test_a_scan_is_held_by_a_spelling_row(make_pdf, tmp_path, monkeypatch):
    scan = _run_with_rows(make_pdf, tmp_path / "a", monkeypatch, [SPELLING], ocr=True)
    assert scan.state == "draft"
    # --finish (the Books page's Rebuild of a finished scan): final, rows left open
    rebuilt = _run_with_rows(make_pdf, tmp_path / "b", monkeypatch, [SPELLING], True, True)
    assert rebuilt.state == "finished"


def test_doubtful_pages_are_counted_into_layout_json(make_pdf, tmp_path, monkeypatch):
    class Found:
        def next_doubtful(self, after):
            return {0: 2, 2: 5}.get(after)

    class FakeBook:
        def __init__(self, doc, pdf, marks_path):
            pass

        def classified(self):
            return Found()

    monkeypatch.setattr(inbox.marking, "Book", FakeBook)
    pdf = make_pdf(TEXT)
    inbox._count_doubtful(pdf, tmp_path / "x.marks.json", tmp_path / inbox.LAYOUT)
    assert inbox._read_json(tmp_path / inbox.LAYOUT) == {"doubtful_pages": 2}


def test_book_to_review_waits_in_drafts_until_reviewed(make_pdf, tmp_path, monkeypatch):
    monkeypatch.setattr(inbox, "read_fixes", lambda path: [MARGIN])
    root = tmp_path / "root"
    (root / inbox.INBOX).mkdir(parents=True)
    os.replace(make_pdf(TEXT), root / inbox.INBOX / "sample.pdf")
    out = root / inbox.OUTBOX / "sample"
    drafts, work = out / inbox.DRAFTS, root / inbox.WORK / "sample.pdf"

    [first] = inbox.process(root)
    assert first.state == "draft"
    assert {"sample.epub", "sample.pdf", "sample.typ"} <= {p.name for p in drafts.iterdir()}
    assert (root / inbox.INBOX / "sample.pdf").exists()

    [draft] = inbox.books(root)["drafts"]
    assert draft["layout"] == {"doubtful_pages": 0}
    assert draft["folder"] == str(drafts)

    [second] = inbox.process(root)  # no decisions saved since the draft
    assert second.state == "waiting"

    fixes = work / "sample.fixes.tsv"  # what `review` does when it saves decisions
    fixes.write_text("id\n")
    later = (work / inbox.DRAFT_MARK).stat().st_mtime + 10
    os.utime(fixes, (later, later))
    [third] = inbox.process(root)

    assert third.state == "finished"
    assert "1 row(s) to review left undecided" in third.detail
    assert "grade " in third.detail
    assert "**Grade" in (work / "report.md").read_text()
    assert "Text: the PDF's own text layer" in (work / "report.md").read_text()
    assert not drafts.exists()
    assert (out / "sample.epub").exists()
    assert (out / "sample.typ").exists()
    assert (root / inbox.WORK / inbox.CONVERTED / "sample.pdf").exists()
    assert not (work / inbox.DRAFT_MARK).exists()
    assert (work / f"sample{inbox.BLOCKS}").exists()


def test_a_book_to_mark_waits_for_its_marks_beside_the_pdf_it_is_built_from(
    make_pdf, tmp_path, monkeypatch
):
    from pdf_worker import follow_marks

    looked = []
    monkeypatch.setattr(follow_marks, "load", lambda pdf: looked.append(pdf))
    root = tmp_path / "root"
    (root / inbox.INBOX).mkdir(parents=True)
    os.replace(make_pdf(TEXT), root / inbox.INBOX / "sample.pdf")
    work = root / inbox.WORK / "sample.pdf"

    [first] = inbox.process(root, settings={"mark": True})
    assert (first.state, first.mark_pdf) == ("mark", work / "sample.pdf")
    assert first.mark_pdf.exists() and not looked  # prepared, not built

    (work / "sample.marks.json").write_text("{}")  # what `pdf-worker mark` saves
    [second] = inbox.process(root)  # "mark" is kept with the book

    assert second.state == "finished"
    assert looked and all(p == work / "sample.pdf" for p in looked)


def test_marks_given_beside_a_book_in_the_inbox_go_with_it(make_pdf, tmp_path):
    root = tmp_path / "root"
    (root / inbox.INBOX).mkdir(parents=True)
    os.replace(make_pdf(TEXT), root / inbox.INBOX / "sample.pdf")
    (root / inbox.INBOX / "sample.marks.json").write_text("{}")

    results = inbox.process(root)

    # Copied beside the PDF it is built from (an empty file: the marks can't be read).
    assert [r.name for r in results] == ["sample.pdf"]
    assert (root / inbox.WORK / "sample.pdf" / "sample.marks.json").exists()


def test_one_book_with_its_formats_kept_for_the_rebuild(make_pdf, tmp_path, monkeypatch):
    monkeypatch.setattr(inbox, "read_fixes", lambda path: [MARGIN])
    root = tmp_path / "root"
    (root / inbox.INBOX).mkdir(parents=True)
    os.replace(make_pdf(TEXT), root / inbox.INBOX / "other.pdf")
    book = make_pdf(TEXT, name="sample.pdf")

    settings = {"formats": ["md", "searchable"], "title": "My Title"}
    [first] = inbox.process(root, book=book, settings=settings)

    assert first.state == "draft"
    assert book.exists()  # copied, not moved
    drafts = root / inbox.OUTBOX / "sample" / inbox.DRAFTS
    assert sorted(p.name for p in drafts.iterdir()) == ["sample.md", "sample.searchable.pdf"]
    assert "My Title" in (drafts / "sample.md").read_text()
    work = root / inbox.WORK / "sample.pdf"
    fixes = work / "sample.fixes.tsv"
    fixes.write_text("id\n")
    later = (work / inbox.DRAFT_MARK).stat().st_mtime + 10
    os.utime(fixes, (later, later))

    [second] = inbox.process(root, book=root / inbox.INBOX / "sample.pdf")  # no settings now

    assert second.state == "finished"
    out = root / inbox.OUTBOX
    assert sorted(p.name for p in out.iterdir()) == ["sample"]
    made = sorted(p.name for p in (out / "sample").iterdir())
    assert made == ["sample.md", "sample.searchable.pdf"]
    assert (root / inbox.INBOX / "other.pdf").exists()  # not processed


def test_a_folder_of_copies_is_built_from_the_best_one(make_pdf, tmp_path):
    root = tmp_path / "root"
    folder = root / inbox.INBOX / "My Book"
    folder.mkdir(parents=True)
    os.replace(make_pdf(TEXT, name="good.pdf"), folder / "good.pdf")
    os.replace(make_pdf(["", ""], name="empty.pdf"), folder / "empty.pdf")

    assert inbox.cleanable(root) == []  # a folder in the inbox is a book still to do
    [result] = inbox.process(root, book=folder)

    assert (result.name, result.state) == ("My Book", "finished")
    assert result.detail.startswith("copy used: good.pdf (2 pages, OCR: none")
    assert "not used: empty.pdf" in result.detail
    out = root / inbox.OUTBOX / "My Book"
    assert sorted(p.name for p in out.iterdir()) == ["My Book.epub", "My Book.pdf", "My Book.typ"]
    work = root / inbox.WORK
    assert "copy used: good.pdf" in (work / "My Book" / "report.md").read_text()
    assert sorted(p.name for p in (work / inbox.CONVERTED / "My Book").iterdir()) == [
        "empty.pdf",
        "good.pdf",
    ]


def _spread_book(root, stem, marks=False):
    (root / inbox.INBOX).mkdir(parents=True)
    doc = pymupdf.open()
    page = doc.new_page(width=800, height=560)
    for x in (60, 460):
        for k in range(12):
            page.insert_text((x, 80 + 14 * k), f"line {k} of the page at {x}", fontsize=9)
    doc.save(root / inbox.INBOX / f"{stem}.pdf")
    if marks:
        (root / inbox.INBOX / f"{stem}.marks.json").write_text("{}")
    inbox.process(root)
    return root / inbox.WORK / f"{stem}.pdf"


@pytest.mark.parametrize("stem", ["book", "spreads"])  # "spreads": its cut PDF's name too once
def test_a_book_of_spreads_is_built_from_its_cut_pdf(tmp_path, stem):
    work = _spread_book(tmp_path / "root", stem)

    assert (work / f"{stem}{inbox.SPREADS}").exists()
    with pymupdf.open(work / f"{stem}.pdf") as pdf:
        assert pdf.page_count == 2
    prepared = (work / inbox.PREPARED).read_text()
    assert "1 spread sheets cut in two" in prepared


def test_a_book_of_spreads_with_marks_given_is_not_cut(tmp_path):
    work = _spread_book(tmp_path / "root", "book", marks=True)  # the marks: on the sheets

    assert not (work / f"book{inbox.SPREADS}").exists()
    with pymupdf.open(work / "book.pdf") as pdf:
        assert pdf.page_count == 1
    assert "not cut: the marks given" in (work / inbox.PREPARED).read_text()


def test_clean_keeps_the_inbox_books_and_the_finished_files(tmp_path):
    root = tmp_path / "root"
    work, outbox = root / inbox.WORK, root / inbox.OUTBOX
    for folder in (root / inbox.INBOX, work / "waiting.pdf", work / "done.pdf",
                   work / inbox.CONVERTED, outbox / "waiting" / inbox.DRAFTS,
                   outbox / "gone" / inbox.DRAFTS, outbox / "done"):  # fmt: skip
        folder.mkdir(parents=True)
    for path in (root / inbox.INBOX / "waiting.pdf", work / "waiting.pdf" / "waiting.pdf",
                 work / "done.pdf" / "done.pdf", work / inbox.CONVERTED / "done.pdf",
                 outbox / "waiting" / inbox.DRAFTS / "waiting.epub",
                 outbox / "gone" / inbox.DRAFTS / "gone.epub",
                 outbox / "done" / "done.epub"):  # fmt: skip
        path.write_text("x")

    found = inbox.cleanable(root)
    inbox.clean(found)

    assert found == [
        work / "converted" / "done.pdf",
        work / "done.pdf",
        outbox / "gone" / inbox.DRAFTS,
    ]
    left = sorted(str(p.relative_to(root)) for p in root.rglob("*") if p.is_file())
    assert left == [
        "file_inbox/waiting.pdf",
        "file_outbox/done/done.epub",
        "file_outbox/waiting/drafts/waiting.epub",
        "file_work/waiting.pdf/waiting.pdf",
    ]


def test_tidy_moves_loose_outputs_into_their_books_folders(tmp_path):
    root = tmp_path / "root"
    outbox = root / inbox.OUTBOX
    for folder in (root / inbox.INBOX, root / inbox.WORK / inbox.CONVERTED,
                   outbox / inbox.DRAFTS / "Book 2_images"):  # fmt: skip
        folder.mkdir(parents=True)
    (root / inbox.INBOX / "Book 2.pdf").write_text("x")
    (root / inbox.WORK / inbox.CONVERTED / "Book.epub").write_text("x")
    for name in ("Book.epub", "Book.pdf", "Book.summary-0.md", "Book.kindle.epub",
                 "Book 2.searchable.pdf", "drafts/Book 2.typ",
                 "pasted-1.summary-0.md", f"pasted-1.summary-0{inbox.BLOCKS}",
                 "Gone.kindle.epub", "drafts/Gone.pdf"):  # fmt: skip
        (outbox / name).write_text("x")

    inbox.tidy_outbox(root)

    left = sorted(str(p.relative_to(outbox)) for p in outbox.rglob("*") if p.is_file())
    assert left == [
        "Book 2/Book 2.searchable.pdf",
        "Book 2/drafts/Book 2.typ",
        "Book/Book.epub",
        "Book/Book.kindle.epub",
        "Book/Book.pdf",
        "Book/Book.summary-0.md",
        # No book claims these: a folder by their own name.
        "Gone/Gone.kindle.epub",
        "Gone/drafts/Gone.pdf",
        f"pasted-1/pasted-1.summary-0{inbox.BLOCKS}",
        "pasted-1/pasted-1.summary-0.md",
    ]
    assert (outbox / "Book 2" / inbox.DRAFTS / "Book 2_images").is_dir()
    assert not (outbox / inbox.DRAFTS).exists()


def test_the_sentence_check_is_on_for_scans_unless_turned_off(make_pdf, tmp_path, monkeypatch):
    given = []
    real = convert.convert_pdf
    monkeypatch.setattr(
        convert, "convert_pdf", lambda *a, **k: given.append(k["sentence_check"]) or real(*a, **k)
    )
    for name, settings in (("on", {}), ("off", {"sentence_check": False})):
        root = tmp_path / name
        (root / inbox.INBOX).mkdir(parents=True)
        os.replace(make_pdf(TEXT), root / inbox.INBOX / "b.pdf")
        work = root / inbox.WORK / "b.pdf"
        work.mkdir(parents=True)
        shutil.copy(root / inbox.INBOX / "b.pdf", work / "b.pdf")
        (work / inbox.PREPARED).write_text('{"ocr": true}')
        inbox.process(root, settings=settings)
    assert given == [True, False]


def test_books_finish_and_reopen(make_pdf, tmp_path, monkeypatch):
    monkeypatch.setattr(
        inbox, "read_fixes", lambda path: [MARGIN] if "held.pdf" in str(path) else []
    )
    root = tmp_path / "root"
    (root / inbox.INBOX).mkdir(parents=True)
    for name in ("held.pdf", "ok.pdf"):
        os.replace(make_pdf(TEXT), root / inbox.INBOX / name)
    inbox.process(root)
    os.replace(make_pdf(TEXT), root / inbox.INBOX / "new.pdf")

    listed = inbox.books(root)

    [new] = listed["new"]
    assert (new["name"], new["kind"], new["formats"]) == (
        "new.pdf",
        "unknown",
        ["epub", "pdf", "typ"],
    )
    [held] = listed["drafts"]
    work = root / inbox.WORK / "held.pdf"
    assert (held["name"], held["kind"], held["words"], held["optional"]) == (
        "held.pdf",
        "text",
        1,
        0,
    )
    assert held["report"] == str(work / "report.md")
    assert held["review_pdf"] == str(work / "held.pdf")
    [ok] = listed["done"]
    out = root / inbox.OUTBOX / "ok"
    assert ok["name"] == "ok.pdf"
    assert ok["folder"] == str(out)
    assert ok["outputs"] == [str(out / f"ok.{e}") for e in ("epub", "pdf", "typ")]
    assert ok["original"] == str(root / inbox.WORK / inbox.CONVERTED / "ok.pdf")
    assert (ok["words"], ok["grade"], ok["changed"]) == (0, "A", False)
    ok_fixes = root / inbox.WORK / "ok.pdf" / "ok.fixes.tsv"  # decisions saved after the build
    ok_fixes.write_text("id\n")
    later = (root / inbox.WORK / "ok.pdf" / "report.md").stat().st_mtime + 10
    os.utime(ok_fixes, (later, later))
    assert inbox.books(root)["done"][0]["changed"]

    # finish: waits without it, builds the final with it
    assert [r.state for r in inbox.process(root, book=root / inbox.INBOX / "held.pdf")] == [
        "waiting"
    ]
    [done] = inbox.process(root, book=root / inbox.INBOX / "held.pdf", finish=True)
    assert done.state == "finished"
    assert (root / inbox.OUTBOX / "held" / "held.epub").exists()
    # finish without a draft is a normal run
    [fresh] = inbox.process(root, book=root / inbox.INBOX / "new.pdf", finish=True)
    assert fresh.state == "finished"

    # reopen: the original and its marks come back; the outputs stay
    converted = root / inbox.WORK / inbox.CONVERTED
    (converted / "ok.marks.json").write_text("{}")
    inbox.reopen(root, "ok.pdf")
    assert (root / inbox.INBOX / "ok.pdf").exists() and (
        root / inbox.INBOX / "ok.marks.json"
    ).exists()
    assert not (converted / "ok.pdf").exists() and (out / "ok.epub").exists()
    with pytest.raises(inbox.PdfWorkerError, match="no finished book"):
        inbox.reopen(root, "ok.pdf")
    # refused, not overwritten, when the inbox has that name
    shutil.copy2(root / inbox.INBOX / "ok.pdf", converted / "ok.pdf")
    with pytest.raises(inbox.PdfWorkerError, match="already has ok.pdf"):
        inbox.reopen(root, "ok.pdf")
    assert (converted / "ok.pdf").exists()


def _mimetype_last(epub, out):
    """A copy of ``epub`` with its mimetype entry moved to the end, as some tools write it."""
    with zipfile.ZipFile(epub) as z, zipfile.ZipFile(out, "w") as o:
        infos = sorted(z.infolist(), key=lambda i: i.filename == "mimetype")
        for info in infos:
            o.writestr(info, z.read(info))
    assert epub_mimetype.problem(out)
