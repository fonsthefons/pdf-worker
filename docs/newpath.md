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

## Stage 1 with `--ocr auto` (PR #163, #164)
Raw words (lost/extra per 1,000): PaddleOCR-VL 200 dpi 28/53, 300 dpi 31/36, Tesseract 66/95,
Apple Vision 115/125; so scans are read at 300 dpi. Tesseract reads polytonic Greek better.

Ten excerpts: 26 word errors/1000, anchored 28/29, headings 5/5 (1 false), breaks 85/89 found,
85/85 real. Born-digital passes. Scans pass only for descartes (7.2) and epvern (1.3); gaps:
manual 15, antro 15, metaf 12, timeo 39 (mostly Greek), epgen 48 (italic Latin), Latin
reader with margins 243 (macrons; Paddle and Tesseract both misread them).

## Chapters and whole books (`scratch/newpath/stage2.py NAME`, `marked.py NAME [--no-marks]`)
| Book | Word errors/1000 | Breaks found / real | Notes |
|---|---|---|---|
| Ratzinger, digital, whole | 0.3 (22+1 of 91,628) | 476/485, 476/476 | none in body |
| Ratzinger with marks | 0.2 (15+1) | 487/488, 487/500 | marks help |
| Philosophy, scan, 30 pages | ~12.6 (112+73 of 14,693; ~10.6 real) | 76/78, 76/76 | none in body |
| Plato, scan, 30 pages | body ~40; most "missing" notes are other pages' | 430/431, 430/431 | margin marks garble some speaker lines |
| Copleston, digital, whole (before the Greek repair) | ~15 (broken Greek layer) | 1317/1372, 1317/1378 | 5 note words in body |

Scans are over the bar of 10. Born-digital passes, except books with a broken text layer.

## Other document kinds (PR #166-#170)
Slides, course guide, exam, BibleWorks Greek notes, Gredos digital: compiled and looked at.
EPUB from the same build: note links resolve. Books page flow from an empty folder: works.
Handwritten scans: the page model loses or invents words; a page is taken from Apple Vision
when that has clearly fewer unknown words or the model lost it. Handwriting stays well
below the bar: treat it as a searchable draft, not clean text.

## Stages
1. Ten two-page excerpts (`scratch/newpath/`: `make_set.py`, `set/`, `ref/`).
2. One chapter. 3. One whole book. 4. Several books. Then `convert` and the Books page.
