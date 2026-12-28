import os

import pytest
from toolbox.text import check

from pdf_worker import convert as conversion
from pdf_worker.cli import main
from pdf_worker.fixes import Fix, read_fixes, write_fixes


def test_extract_text_writes_next_to_input_by_default(make_pdf, capsys):
    pdf = make_pdf(["hello world"], name="doc.pdf")

    exit_code = main(["extract-text", str(pdf)])

    assert exit_code == 0
    assert "hello world" in pdf.with_suffix(".txt").read_text(encoding="utf-8")
    assert "1 pages" in capsys.readouterr().out


def test_extract_text_honours_output_and_escaped_separator(make_pdf, tmp_path):
    pdf = make_pdf(["a", "b"])
    out = tmp_path / "custom.txt"

    main(["extract-text", str(pdf), "-o", str(out), "--page-separator", r"\n==\n"])

    assert "\n==\n" in out.read_text(encoding="utf-8")


def test_extract_text_warns_about_empty_pages(make_pdf, capsys):
    pdf = make_pdf(["text", ""])

    main(["extract-text", str(pdf)])

    assert "no text layer" in capsys.readouterr().err


def test_help_lists_every_command(capsys):
    assert main(["help"]) == 0

    out = capsys.readouterr().out
    for command in (
        "kindle",
        "convert",
        "extract-text",
        "ocr",
        "find-book",
        "ebook-to-pdf",
        "help",
    ):
        assert f"pdf-worker {command}" in out
    assert "Output goes next to the PDF" in out


def test_convert_uses_the_layout_model_on_scans_only(make_pdf, tmp_path, monkeypatch):
    # convert and the Books page's Prepare share the rule (inbox.build_book).
    from pdf_worker import inbox, paddle_ocr

    rows = {0: {"page": 0, "width": 100, "height": 100, "blocks": []}}
    monkeypatch.setattr(paddle_ocr, "layout_pages", lambda pdf, on_page=None: rows)
    given = []
    real = conversion.convert_pdf
    monkeypatch.setattr(
        conversion, "convert_pdf", lambda *a, **k: given.append(k["layout_rows"]) or real(*a, **k)
    )
    pdf = make_pdf(["Chapter One\n\nIt was a quiet morning in the village."])
    out = str(tmp_path / "book.md")

    assert main(["convert", str(pdf), "-o", out]) == 0  # born-digital
    monkeypatch.setattr(inbox, "_scanned_pdf", lambda pdf: True)
    assert main(["convert", str(pdf), "-o", out]) == 0
    assert main(["convert", str(pdf), "-o", out, "--no-layout"]) == 0
    assert given[0] is None and given[1] is rows and given[2] is None


def _epub_entries(path):
    import re
    import zipfile

    with zipfile.ZipFile(path) as z:  # content.opf's modified time aside
        return {n: re.sub(rb"dcterms:modified\">[^<]*", b"", z.read(n)) for n in z.namelist()}


def test_process_and_convert_build_the_same_epub(tmp_path):
    # The Books page's Prepare runs `process`; both go through inbox.build_book.
    import shutil

    from test_pdf_tags import PAGE, _tagged_pdf

    from pdf_worker import inbox

    pdf = _tagged_pdf(tmp_path / "book.pdf", [PAGE, PAGE])
    root = tmp_path / "root"
    (root / inbox.INBOX).mkdir(parents=True)
    shutil.copy2(pdf, root / inbox.INBOX / "book.pdf")

    assert main(["process", str(root / inbox.INBOX / "book.pdf"), "--to", "epub"]) == 0
    assert main(["convert", str(pdf), "-o", str(tmp_path / "cli.epub")]) == 0

    built = _epub_entries(root / inbox.OUTBOX / "book" / "book.epub")
    assert built == _epub_entries(tmp_path / "cli.epub")


def test_process_reopen_finish_is_the_books_pages_rebuild(make_pdf, tmp_path):
    from pdf_worker import inbox

    root = tmp_path / "root"
    (root / inbox.INBOX).mkdir(parents=True)
    os.replace(make_pdf(["Chapter One\n\nIt was a quiet morning."]), root / inbox.INBOX / "a.pdf")
    book = str(root / inbox.INBOX / "a.pdf")
    assert main(["process", book]) == 0
    assert (root / inbox.WORK / inbox.CONVERTED / "a.pdf").exists()

    assert main(["process", book, "--reopen", "--finish"]) == 0
    assert (root / inbox.WORK / inbox.CONVERTED / "a.pdf").exists()  # rebuilt and filed again
    assert (root / inbox.OUTBOX / "a" / "a.epub").exists()
    assert main(["process", book, "--reopen", "--finish"]) == 0  # again: the name is right
    assert main(["process", str(root), "--reopen"]) == 1  # a folder: no single book


def test_no_command_shows_help(capsys):
    assert main([]) == 0

    assert "pdf-worker kindle book.pdf" in capsys.readouterr().out


def test_progress_in_a_log_writes_every_five_percent(capsys):
    from pdf_worker.cli import _progress

    on_page = _progress("OCR")
    for done in range(0, 101):
        on_page(done, 100)

    lines = capsys.readouterr().err.splitlines()
    assert len(lines) == 21
    assert lines[0] == "OCR: 0% (0/100 pages)"
    assert lines[10] == "OCR: 50% (50/100 pages), under a minute left"
    assert lines[-1] == "OCR: 100% (100/100 pages)"


def test_extract_text_reports_errors_without_traceback(tmp_path, capsys):
    exit_code = main(["extract-text", str(tmp_path / "missing.pdf")])

    assert exit_code == 1
    assert capsys.readouterr().err.startswith("Error:")


def _fake_inbox(monkeypatch, tmp_path, states):
    """``inbox.process`` returns one book per call, in the given states."""
    from pdf_worker import inbox

    pdf = tmp_path / "work" / "book.pdf"
    calls = iter(states)
    monkeypatch.setattr(
        inbox,
        "process",
        lambda *a, **k: [
            inbox.BookResult("book.pdf", state, "", pdf if state != "finished" else None)
            for state in [next(calls)]
        ],
    )
    return pdf


def test_process_prints_next_steps_without_a_terminal(monkeypatch, tmp_path, capsys):
    pdf = _fake_inbox(monkeypatch, tmp_path, ["draft"])

    main(["process", str(tmp_path)])

    out = capsys.readouterr().out
    assert "To review and finish later, run (every book in turn, or just one):" in out
    assert f"  pdf-worker process {tmp_path}\n" in out
    assert f"  pdf-worker process {tmp_path / 'file_inbox' / 'book.pdf'}\n" in out
    assert str(pdf) not in out


def test_process_reviews_and_rebuilds_when_asked(monkeypatch, tmp_path, capsys):
    from pdf_worker import cli

    pdf = _fake_inbox(monkeypatch, tmp_path, ["draft", "finished"])
    reviewed = []
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(cli, "_ask_yes", lambda prompt: True)
    monkeypatch.setattr(cli, "_run_review", lambda args: reviewed.append(args.pdf))

    main(["process", str(tmp_path)])

    out = capsys.readouterr().out
    assert reviewed == [pdf]
    assert "finished  book.pdf" in out
    assert "To finish later" not in out


def test_process_review_now_but_rebuild_later(monkeypatch, tmp_path, capsys):
    from pdf_worker import cli

    _fake_inbox(monkeypatch, tmp_path, ["draft"])
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(cli, "_ask_yes", lambda prompt: prompt.startswith("Review"))
    monkeypatch.setattr(cli, "_run_review", lambda args: None)

    main(["process", str(tmp_path)])

    out = capsys.readouterr().out
    assert f"  pdf-worker process {tmp_path / 'file_inbox' / 'book.pdf'}\n" in out


def test_process_one_file_with_its_options(monkeypatch, tmp_path, capsys):
    from pdf_worker import inbox

    calls = []
    monkeypatch.setattr(inbox, "process", lambda *a, **k: calls.append((a, k)) or [])
    book = tmp_path / "file_inbox" / "book.pdf"
    book.parent.mkdir()
    book.write_bytes(b"%PDF")

    main(["process", str(book), "--to", "epub,md", "--title", "T", "--no-margin-refs"])

    (root, _), options = calls[0]
    assert root == tmp_path
    assert options["book"] == book
    assert options["settings"] == {"title": "T", "margin_refs": False, "formats": ["epub", "md"]}


def test_process_sentence_check_is_kept_as_a_setting(monkeypatch, tmp_path):
    from pdf_worker import inbox

    calls = []
    monkeypatch.setattr(inbox, "process", lambda *a, **k: calls.append(k) or [])

    main(["process", str(tmp_path), "--sentence-check"])
    main(["process", str(tmp_path)])
    main(["process", str(tmp_path), "--no-sentence-check"])

    assert calls[0]["settings"] == {"sentence_check": True}
    assert calls[1]["settings"] == {}
    assert calls[2]["settings"] == {"sentence_check": False}  # saved over the kept one


def test_process_clean_deletes_what_no_inbox_book_needs(tmp_path, capsys):
    old = tmp_path / "file_work" / "old.pdf"
    old.mkdir(parents=True)
    (old / "old.pdf").write_text("x")

    assert main(["process", str(tmp_path), "--clean"]) == 0  # no terminal: no question

    assert not old.exists()
    assert "Deleted 1 item(s)" in capsys.readouterr().out
    assert main(["process", str(tmp_path), "--clean"]) == 0
    assert "Nothing to clean" in capsys.readouterr().out


def test_process_book_options_need_a_file(tmp_path, capsys):
    assert main(["process", str(tmp_path), "--title", "T"]) == 1
    assert main(["process", str(tmp_path), "--to", "epub,mobi"]) == 1
    err = capsys.readouterr().err
    assert "need a single FILE" in err
    assert "unknown format(s) for --to: mobi" in err


def _settle_book(tmp_path):
    (tmp_path / "settings.json").write_text('{"language": "es"}')
    pdf = tmp_path / "book.pdf"
    fixes = tmp_path / "book.fixes.tsv"
    write_fixes(
        fixes,
        [
            Fix("1", "3", "spelling", "cassa", "×2 la cassa blanca", type="near"),
            Fix("2", "4", "spelling", "Xyz", "ve a Xyz hoy"),
            Fix("3", "5", "spelling", "foo", "un foo raro"),
            Fix("4", "6", "spelling", "bar", "ya decidido", action="ignore"),
        ],
    )
    return pdf, fixes


def test_settle_writes_verdicts_into_open_rows(monkeypatch, tmp_path, capsys):
    pdf, fixes = _settle_book(tmp_path)
    seen = {}

    def fake(text, flags, language):
        seen["language"], seen["text"] = language, text
        assert all(text[f.start : f.end] == f.find for f in flags)
        verdicts = {"cassa": ("change", "casa"), "Xyz": ("keep", ""), "foo": ("open", "")}
        return [(f, *verdicts[f.find]) for f in flags]

    monkeypatch.setattr(check, "settle", fake)
    assert main(["settle", str(pdf)]) == 0

    assert seen["language"] == "es"
    assert "×2" not in seen["text"]
    rows = {r.id: r for r in read_fixes(fixes)}
    first = rows["1"]
    assert (first.action, first.value, first.type) == ("replace", "casa", "auto: sentence")
    assert (rows["2"].action, rows["2"].value) == ("ignore", "")
    assert rows["3"].action == "" and rows["4"].action == "ignore"
    assert "settled 2 of 3; 1 left" in capsys.readouterr().out
    assert list((tmp_path / "book.review").glob("book.fixes.*.tsv"))  # a backup


def test_settle_touches_the_draft_mark_unless_a_review_is_waiting(monkeypatch, tmp_path):
    pdf, fixes = _settle_book(tmp_path)
    mark = tmp_path / "draft"
    mark.touch()
    monkeypatch.setattr(check, "settle", lambda t, flags, lang: [(f, "keep", "") for f in flags])
    for fixes_age, touched in ((-100, True), (+100, False)):  # fixes older / newer than the mark
        os.utime(mark, (1000, 1000))
        os.utime(fixes, (1000 + fixes_age, 1000 + fixes_age))
        write_fixes(fixes, [Fix("1", "3", "spelling", "Xyz", "ve a Xyz hoy")])
        os.utime(fixes, (1000 + fixes_age, 1000 + fixes_age))
        assert main(["settle", str(pdf)]) == 0
        assert (mark.stat().st_mtime > 1000) is touched
    mark.unlink()
    write_fixes(fixes, [Fix("1", "3", "spelling", "Xyz", "ve a Xyz hoy")])
    assert main(["settle", str(pdf)]) == 0
    assert not mark.exists()  # never created


def test_settle_asks_only_about_whole_words(monkeypatch, tmp_path):
    pdf, fixes = _settle_book(tmp_path)
    write_fixes(fixes, [Fix("1", "3", "spelling", "cas", "la casa y la cas rota")])
    asked = []
    monkeypatch.setattr(
        check,
        "settle",
        lambda t, flags, lang: asked.append((t, flags)) or [(f, "keep", "") for f in flags],
    )
    assert main(["settle", str(pdf)]) == 0
    text, flags = asked[0]
    assert flags[0].start == text.index("cas rota")  # not the "cas" inside "casa"
    write_fixes(fixes, [Fix("1", "3", "spelling", "cas", "solo casa aqui")])
    asked.clear()
    assert main(["settle", str(pdf)]) == 0
    assert not asked and read_fixes(fixes)[0].action == ""  # only inside "casa": left open


def test_settle_with_nothing_settled_changes_nothing(monkeypatch, tmp_path, capsys):
    pdf, fixes = _settle_book(tmp_path)
    before = fixes.read_bytes()
    monkeypatch.setattr(check, "settle", lambda text, flags, lang: [(f, "open", "") for f in flags])
    assert main(["settle", str(pdf)]) == 0
    assert fixes.read_bytes() == before
    assert not (tmp_path / "book.review").exists()
    out = capsys.readouterr().out
    assert "settled 0 of 3; 3 left" in out and "Nothing settled" in out


def test_settle_guesses_the_language_when_none_is_recorded(monkeypatch, make_pdf, tmp_path, capsys):
    pdf, fixes = _settle_book(tmp_path)
    (tmp_path / "settings.json").unlink()
    make_pdf(["la casa es blanca"], "book.pdf")
    guesses = []
    monkeypatch.setattr(conversion, "guess_language", lambda text: guesses.append(text) or "es")
    languages = []

    def fake(text, flags, lang):
        languages.append(lang)
        return [(f, "open", "") for f in flags]

    monkeypatch.setattr(check, "settle", fake)
    assert main(["settle", str(pdf)]) == 0
    assert "casa" in guesses[0] and languages == ["es"]
    assert "guessed 'es'" in capsys.readouterr().out


def test_settle_with_nothing_to_do_or_unknown_language_does_not_ask(monkeypatch, tmp_path, capsys):
    pdf, fixes = _settle_book(tmp_path)
    monkeypatch.setattr(check, "settle", lambda *a: pytest.fail("asked"))
    (tmp_path / "settings.json").write_text('{"language": "xx"}')
    assert main(["settle", str(pdf)]) == 0
    assert "No sentence check" in capsys.readouterr().out
    (tmp_path / "settings.json").write_text('{"language": "es"}')
    write_fixes(fixes, [Fix("1", "3", "spelling", "x", "x", action="ignore")])
    assert main(["settle", str(pdf)]) == 0
    assert "settled 0 of 0; 0 left" in capsys.readouterr().out
