# New reading path (2026-12-28 onwards)

Goal: any PDF of the user's two folders (digital, scan, photo, spread) -> a clean `.typ`
(contents, footnotes at the page foot, margin references and glosses, right words, no
broken or joined words or paragraphs). EPUB from the same `toolbox.blocks`.

## Design
- Base text: the PDF's own text layer when sound, else local OCR (PaddleOCR-VL; another
  local engine for pages it loops or drops lines on). No LLM transcribes pages.
- LLM (local or free OpenRouter only) for corrections of suspect words, never rewriting.
- Spreads are cut first (`spreads.py`). Marks used when a book has them, never required.

## Pass bar (set before building; every stage)
Scored with `tools/book_score.py`'s `score` against a reference of the same pages.
| Measure | Bar |
|---|---|
| Word errors (missing + extra, per 1,000 reference words) | scans <= 10, born-digital <= 3 |
| Footnotes present as notes and on the right anchor | >= 95% |
| Note or running-head text left in the body | 0 |
| Headings found, at the right relative level | 100% found, <= 1 false per 10 pages |
| Paragraph breaks | >= 95% precision and recall |
| Margin references and glosses kept | >= 90% |
| Output | `.typ` compiles; rendered pages looked at |

Stage-1 reference: Claude's reading of the page images (development only); differences
are checked on the image before being counted against either side.

## Baseline, stage 1 (2026-12-28; `run_baseline.py`, `score.py`, `debug_score.py NAME`)
| Path | Word errors/1000 | Refs anchored | Breaks found / real |
|---|---|---|---|
| Text layer as it is | 206 | 15/25 | 58/61, 58/93 |
| Tesseract redo (today's scan default) | 166 | 15/29 | 69/72, 69/102 |
| PaddleOCR-VL redo | 79 | 26/29 | 71/71, 71/78 |

Born-digital: the text-layer path is nearly exact (a few paragraphs split mid-sentence),
so it stays. Scans: PaddleOCR-VL (~30 s a page on this M1) plus repairs in `auto.py`
(`--ocr auto`): spread cut, whole-page "table" re-read by columns (the Latin reader's first
page was silently dropped), running heads dropped, word vote with Tesseract + Apple Vision,
broken paragraphs joined.

## Stages
1. Ten two-page excerpts (`scratch/newpath/`: `make_set.py`, `set/`, `ref/`).
2. One chapter. 3. One whole book. 4. Several books. Then `convert` and the Books page.
