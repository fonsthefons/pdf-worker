#!/usr/bin/env bash
# Print how to run this repo's main features.
cat <<'X'
pdf-worker: convert, OCR and clean up PDFs and ebooks (EPUB, Markdown, Kindle).

  ./ui.sh
      The same commands in a browser page (big task cards and a Run button)

  .venv/bin/pdf-worker books
      The Books page: add books (Add books…) or use file_inbox, prepare them, check only what's flagged,
      finish, then send to Kindle (Inbox → Drafts → Done)

  .venv/bin/pdf-worker convert book.pdf
      Convert a PDF to book.epub (add --to md|html|txt|docx|pdf|typ for other formats)

  .venv/bin/pdf-worker convert book.pdf -o book.typ --ocr auto
      Any PDF (digital, scan, photo, two-page spread) to a clean .typ; scans take
      about a minute a page (process does the same by default, --engine auto)

  .venv/bin/pdf-worker process
      Turn every book in file_inbox into a clean EPUB and PDF, each book in its own
      folder: file_outbox/<book>/ (drafts in file_outbox/<book>/drafts/)

  .venv/bin/pdf-worker process book.pdf --to epub,pdf
      Process just one book, choosing the output formats

  .venv/bin/pdf-worker process book.pdf --no-sentence-check
      Scans: by default a free model settles suspect words from their sentence; this turns it off

  .venv/bin/pdf-worker settle file_work/<book>/<book>.pdf
      A draft: let the AI settle its still-open words (no rebuild)

  .venv/bin/pdf-worker process book.pdf --finish
      Build a draft as final even with words left open

  .venv/bin/pdf-worker find-book --title "Confesiones" --author Agustín
      Find a free copy online, download the best one and check its quality

  Fix a book's OCR words (scans, --engine paddle):
    .venv/bin/pdf-worker convert book.pdf --engine paddle
        Also writes book.fixes.tsv: suspicious words still to decide on
    .venv/bin/pdf-worker review book.pdf
        Decide on them in the browser, then 'Save decisions'
    .venv/bin/pdf-worker convert book.pdf --engine paddle
        Convert again: the saved decisions are applied

  Teach it a book's layout (headings, footnotes, running heads...):
    .venv/bin/pdf-worker mark book.pdf
        Mark examples in the browser; saved at once to book.marks.json
        (v: review view, d: next doubtful page)
    .venv/bin/python tools/marks_report.py book.pdf
        Optional: check what the marks say (conflicts, doubtful pages)
    .venv/bin/pdf-worker convert book.pdf
        Convert follows the marks (--no-marks ignores them)

  .venv/bin/pdf-worker kindle book.pdf
      One step from a PDF to a Kindle-ready EPUB (OCRs scans when needed)

  .venv/bin/pdf-worker extract-text book.pdf
      Write the PDF's text layer to book.txt

  .venv/bin/pdf-worker ocr scan.pdf --lang eng
      Add a searchable text layer to a scanned PDF (scan.ocr.pdf)

  .venv/bin/pdf-worker highlights book.epub --kindle-db ksdk_annotation_v1.db --azw3 book.azw3
      Write book.highlighted.pdf with the highlights made on the Kindle

  .venv/bin/pdf-worker process --clean
      Delete work folders and originals of finished books (asks first; the books' files in file_outbox stay)

  .venv/bin/pdf-worker help
      List every command with examples

Setup and checks
  ./install.sh                  (add --paddle for the PaddleOCR-VL engine)
      First install or repair: .venv, ai-client, Tesseract, Pandoc; safe to re-run

  ../ai-client/.venv/bin/python -m ai_client
      Check the AI side (Groq key, word lists) used by the word check and review

  .venv/bin/pytest -m "not integration" -q
      Fast tests (~8 min); plain .venv/bin/pytest also runs the real-PDF tests in test_pdfs/

More: README.md (how it works), to_check_in_case_of_failure.md (what to do when it breaks).
X
