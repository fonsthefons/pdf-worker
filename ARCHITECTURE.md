# pdf-worker architecture
## Codemap
Entry: `src/pdf_worker/cli.py` (each feature registers a subcommand). Pipeline: PDF → OCR → layout → structure blocks → writers.
- OCR: `ocr.py` (pipeline around toolbox.ocr: Tesseract path/languages/cache, OCRmyPDF), `ocr_check.py` (needs OCR?), `paddle_ocr.py`/`paddle_worker.py`/`paddle_book.py` (PaddleOCR-VL), `consensus.py` (multi-engine vote; Apple Vision via toolbox.ocr), plugins `ocr_latin_plugin.py`, `ocr_underline_plugin.py`
- Scan cleanup: `underlines.py` (find/erase hand-drawn underlines), `spreads.py` (split 2-page spreads), `margins.py`, `letter_spacing.py`, `macrons.py`, `mixed_script.py`
- Layout & structure: `layout.py` (page lines: toolbox.pdf.reader characters + OCR fixes), `structure.py` (headings/paragraphs/notes), `heading_levels.py`, `outline.py`, `font_sizes.py`, `pdf_tags.py`, `styles.py`, `inline.py`, `blocks_file.py` (blocks as JSONL)
- Notes & refs: `footnotes.py`, `endnotes.py`, `note_numbers.py`, `glued_refs.py`, `missing_refs.py`, `margin_refs.py`, `margin_estimates.py`, `index_links.py`, `drop_notes.py`
- Writers: `epub.py`, `markdown_export.py`, `html_export.py`, `docx_export.py`, `text_export.py`, `typst_export.py`, `ebook_to_pdf.py`, `tidy.py`, `cover.py`, `images.py` (scan edge/ink helpers from `../toolbox/toolbox/image/scan.py`), `epub_mimetype.py`, `epub_reader.py`
- Books flow: `books_page.py` (server: toolbox.panel.http; job queue and run state stay there) + `books.html` (Inbox→Drafts→Done), `inbox.py` (process), `copies.py` (best of several PDFs), `convert.py`, `kindle.py`, `book_metadata.py`, `book_report.py` (grade)
- Review & marks: `fixes.py` (review TSV), `review.py` (server: toolbox.panel.http) + `review_page.html`, `marking.py` (server: toolbox.panel.http, threaded under a lock) + `marking.html`, `marks.py`, `style_sheet.py`, `follow_marks.py`
- Other: `summarize.py` (book summaries via ai-client), `groq.py`, `bilingual.py`, `highlights.py` + `kindle_positions.py` (Kindle highlights on a PDF), `find_book.py` (legal online libraries), `virus-check` subcommand (cli.py; the check itself is `toolbox.security.virus_check`)
- Dev tools `tools/`: `check.py` (quick sample check), `regression.py`, `quality.py`, `book_score.py` (word alignment: `../toolbox/toolbox/text/align.py`), `epub_score.py`, `greek_score.py`, `headings_test.py`, `parts_report.py`, `marks_report.py`, `page_lines.py`, `page_parts.py`, `find_text.py`, `blocks_diff.py`, `run_plan.py`
- Plans/results: `docs/*-plan.md`, `docs/results.md`, `docs/research/`, `docs/experiments/{drop-in,summarize-prompt}/`
