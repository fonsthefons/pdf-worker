"""``convert --ocr auto``: any PDF made ready for the one build (docs/newpath.md).

Two-page spreads are cut first. A born-digital book keeps its text layer; a scan is read
by PaddleOCR-VL, and what that model gets wrong is repaired on its rows before the book
is built from them (``paddle_book``): a margin-column page read as one table, running
heads, Greek, and words that are no word at all.
"""

import difflib
import json
import re
import tempfile
import unicodedata
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from itertools import groupby
from pathlib import Path

import pymupdf
from toolbox.ocr.tesseract import run as run_tesseract
from toolbox.text import config
from toolbox.text._vendor.spylls.hunspell import Dictionary

from pdf_worker import consensus, marks, spreads
from pdf_worker.bilingual import OWN_WORDS_KEY
from pdf_worker.document import open_pdf
from pdf_worker.fixes import SPELL_LANGUAGES, _words
from pdf_worker.note_numbers import SUPERSCRIPT_RE, from_sup
from pdf_worker.ocr import (
    TESSERACT_CODES,
    OcrEngineMissingError,
    available_languages,
    tesseract_path,
)
from pdf_worker.ocr_check import assess_text_layer
from pdf_worker.paddle_ocr import clean_text, paddle_pages, relabel, text_settings

# A table this large (share of the page) whose words are mostly in cells this long is
# running prose beside a margin column, not data.
_TABLE_AREA, _PROSE_CELL, _PROSE_SHARE = 0.4, 30, 0.5
_CELL_RE = re.compile(r"<td[^>]*>(.*?)</td>", re.DOTALL)
_INK = 200  # grey levels below this are ink (a coloured rule is light)
_RULE, _EMPTY, _GUTTER = 0.7, 0.005, 0.015  # shares of the height, the height, the width
_KEPT = 0.6  # of a table's distinct words the two crops must still have
_EDGE = 0.12  # of the page height: where running heads and feet are
_HEAD_WORDS = 10
_HEADING_WORDS = 10
_COUNTER_REACH = 25  # lines: counters the reader missed
_SHORT_RUN = 8  # pages: too few for running heads to repeat
_NOTE_LIKE_RE = re.compile(r"\s*(?:[*†]|(?:Ibid|Cf)\b|\d{1,3}[.)]\s)")
_UNREADABLE = 0.12  # share of unknown words that calls for a second reading
_LITTLE_TEXT = 200  # characters: the model may have lost the page
_LOST_UNKNOWN = 0.45  # a lost page's second reading must be words, not specks
_ITEM_RE = re.compile(r"\s*(?:[-–•◦·*→]|\(?\d{1,3}[.)]\s|[a-z]\)\s)")
_INVENTED = 6  # letters of a word worth overruling
_PADDLE_DPI = 300  # fewer invented and misread words than the worker's 200
_RULE_DPI = 150
_PICTURES = {"image", "figure", "chart"}
_WIDE = 0.4  # of the page width: a block of the main column
# Greek letters; not the spacing marks and punctuation of the Greek blocks.
_GREEK_RE = re.compile("[\u0370-\u037d\u0386\u0388-\u03ff\u1f00-\u1fbc\u1fc2-\u1ffc]+")
# A Greek word with its elision mark, as Tesseract writes it.
_GREEK_WORD_RE = re.compile(f"(?:{_GREEK_RE.pattern})[’᾽']?")
_GREEK_DPI, _GREEK_ALIKE = 200, 0.6
# A broken Greek layer: this many words of over this many letters (words glued together).
_GLUED_GREEK, _GLUED_WORDS, _GREEK_WHOLE = 17, 3, 15
# Markup in Paddle's text that is never a word: LaTeX, HTML tags, commands, references.
_MARKUP_RE = re.compile(r"\$[^$\n]*\$|<[^>]*>|\\[A-Za-z]+|\[\^[^\]]*\]")
_WORD_RE = re.compile(r"[^\W\d_¹²³⁰⁴-⁹]+")
_MIN_LETTERS, _RARE = 3, 2  # a word this short, or seen more often, is left alone
_NOTE_OPEN_RE = re.compile(r"(\d{1,3})(?:\.\s*|\s+)(?=\D)")  # "4)" is a list's


@dataclass
class Prepared:
    pdf: Path  # the PDF to build from
    rows: list[dict] | None = None  # Paddle's blocks; None: the text layer is good
    spreads: int = 0  # sheets cut in two
    columns: int = 0  # margin-column pages read again
    greek: int = 0  # Greek words taken from Tesseract
    words: int = 0  # misread words replaced
    handwritten: int = 0  # pages taken from Apple Vision


def is_scan(doc: pymupdf.Document) -> bool:
    """Page images, or no text to speak of: an old OCR layer on them is not trusted."""
    report = assess_text_layer(doc)
    return report.scanned_pages >= 0.5 or report.text_pages < 0.5


@contextmanager
def prepare(
    pdf_path: str | Path,
    work_dir: str | Path,
    language: str | None = None,
    progress: bool = False,
    on_page: Callable[[int, int], None] | None = None,
) -> Iterator[Prepared]:
    """What to build the book from. Temporary files live in ``work_dir`` while open."""
    pdf_path, work_dir = Path(pdf_path), Path(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=work_dir, prefix=".auto.") as tmp:
        book = Prepared(pdf_path)
        with open_pdf(pdf_path) as doc:
            sheets = spreads.judge_book(doc)
        if any(sheet.cut for sheet in sheets):
            book.pdf = Path(tmp) / pdf_path.name
            spreads.split(pdf_path, book.pdf, sheets)
            book.spreads = sum(sheet.cut for sheet in sheets)
        with open_pdf(book.pdf) as doc:
            if is_scan(doc):
                pages = list(range(doc.page_count))
                rows = paddle_pages(book.pdf, pages, progress, on_page, dpi=_PADDLE_DPI)
                rows, book.columns = _read_columns(doc, rows, Path(tmp), progress)
                rows = [relabel_headings(relabel_notes(row)) for row in drop_running_heads(rows)]
                rows = [{**row, "no_styles": True} for row in rows]  # the old layer's
                language = language or text_settings(rows)[0]
                fix_stacked_accents(rows, language)
                rows, book.handwritten = _read_handwritten(doc, rows, language)
                book.greek = _read_greek(doc, rows, language)
                book.words = _vote_words(doc, rows, language)
                book.rows = rows
            elif greek := _fix_font_greek(doc) or _fix_greek_layer(doc):
                book.greek = greek
                book.pdf = Path(tmp) / f"greek-{pdf_path.name}"
                doc.save(book.pdf, garbage=1, deflate=True, no_new_id=True)
                if not book.spreads:  # marks are looked for beside the PDF built from
                    _take_marks(pdf_path, book.pdf)
        yield book


def _take_marks(original: Path, copy: Path) -> None:
    """The original's marks beside its repaired ``copy`` (same pages and lines), in the
    temporary folder."""
    given = marks.default_marks_path(original)
    if given.exists():
        loaded = marks.load(given, original)
        loaded.pdf = marks.pdf_info(copy)
        marks.save(marks.default_marks_path(copy), loaded)


# The model writes an acute as Vietnamese's circumflex and acute ("Sốc" for "SÓC").
_STACKED = str.maketrans("ấếốẤẾỐ", "áéóÁÉÓ")


def fix_stacked_accents(rows: list[dict], language: str) -> None:
    """``rows``' Vietnamese stacked accents as plain acutes, in a book not in Vietnamese."""
    if language == "vi":
        return
    for row in rows:
        for block in row["blocks"]:
            if "text" in block:
                block["text"] = unicodedata.normalize("NFC", block["text"]).translate(_STACKED)


# -- pages the model cannot read --------------------------------------------------------------


def unknown_share(text: str, known: Callable[[str], bool]) -> float:
    words = [w for w in _WORD_RE.findall(_MARKUP_RE.sub(" ", text)) if len(w) > 2]
    return sum(not known(w) for w in words) / len(words) if words else 0.0


def line_blocks(lines: list[tuple], width: float, height: float) -> list[dict]:
    """Apple Vision's lines (text, confidence, relative box from the bottom) as paragraph
    blocks: a new one at a list mark, after a gap, or after a sentence's short last line."""
    boxes = [
        (t, x * width, (1 - y - h) * height, (x + w) * width, (1 - y) * height)
        for t, _, (x, y, w, h) in lines
        if "camscanner" not in t.lower().replace(" ", "")
    ]
    boxes.sort(key=lambda b: (round((b[2] + b[4]) / 2 / height, 2), b[1]))
    right = max((b[3] for b in boxes), default=0)
    blocks: list[dict] = []
    for line, x0, y0, x1, y1 in boxes:
        last = blocks[-1] if blocks else None
        if last is not None:
            _, top, end, bottom = last["bbox"]
            ended = last["text"].endswith((".", ":", "?", "!")) and last["end"] < 0.85 * right
            if not (_ITEM_RE.match(line) or y0 - bottom > y1 - y0 or ended):
                joined = last["text"]
                broken = joined.endswith("-") and line[:1].islower()
                last["text"] = joined[:-1] + line if broken else f"{joined} {line}"
                last["bbox"] = [min(x0, last["bbox"][0]), top, max(x1, end), y1]
                last["end"] = x1
                continue
        blocks.append({"label": "text", "bbox": [x0, y0, x1, y1], "text": line, "end": x1})
    return [{k: v for k, v in b.items() if k != "end"} for b in blocks]


def _read_handwritten(
    doc: pymupdf.Document, rows: list[dict], language: str
) -> tuple[list[dict], int]:
    """A page full of non-words that Apple Vision reads far better (handwriting) is taken
    from Vision. The page model invents words there; Vision does not."""
    code = TESSERACT_CODES.get(language)
    if not consensus.vision_available() or language not in SPELL_LANGUAGES or not code:
        return rows, 0
    known = _checker(language)
    out, pages = [], 0
    for row in rows:
        read = " ".join(b.get("text", "") for b in row["blocks"])
        share = unknown_share(read, known)
        if share > _UNREADABLE or len(read) < _LITTLE_TEXT:
            lines = consensus.vision_lines(consensus.page_image(doc.load_page(row["page"])), [code])
            theirs = " ".join(line[0] for line in lines)
            found = unknown_share(theirs, known)
            better = share > _UNREADABLE and found < 0.75 * share and len(theirs) > 0.7 * len(read)
            lost = len(theirs) > max(_LITTLE_TEXT, 3 * len(read)) and found < _LOST_UNKNOWN
            if better or lost:
                blocks = line_blocks(lines, row["width"], row["height"])
                blocks += [b for b in row["blocks"] if b.get("label") in _PICTURES]
                row, pages = {**row, "blocks": blocks}, pages + 1
        out.append(row)
    return out, pages


# -- margin-column pages read as one table ------------------------------------------------


def prose_table(row: dict) -> dict | None:
    """The block of ``row`` that is a page of running prose read as one table, if any."""
    page_area = (row.get("width") or 0) * (row.get("height") or 0)
    for block in row["blocks"]:
        if block.get("label") != "table" or len(block.get("bbox", [])) != 4:
            continue
        x0, y0, x1, y1 = block["bbox"]
        cells = [len(clean_text(c).split()) for c in _CELL_RE.findall(block.get("text", ""))]
        long = sum(n for n in cells if n >= _PROSE_CELL)
        if (x1 - x0) * (y1 - y0) > page_area * _TABLE_AREA and long > sum(cells) * _PROSE_SHARE:
            return block
    return None


def column_boundary(gray) -> int | None:
    """Where the two columns of a page image (a grey array) part, 10-90% across: the
    vertical rule, else the widest gutter without ink."""
    ink = gray < _INK
    width = ink.shape[1]
    lo, hi = width // 10, width * 9 // 10
    # A few pixels each side: a scanned rule is seldom quite upright.
    ruled = [ink[:, x - 2 : x + 3].any(axis=1).mean() for x in range(lo, hi)]
    if ruled and max(ruled) >= _RULE:
        inked = [ink[:, x].mean() for x in range(lo, hi)]
        best = max(range(len(ruled)), key=lambda k: (ruled[k] >= _RULE, inked[k]))
        return lo + best
    run, at, start = 0, 0, None
    for x in range(lo, hi + 1):
        if x < hi and ink[:, x].mean() <= _EMPTY:
            start = x if start is None else start
        elif start is not None:
            run, at = max((run, at), (x - start, start))
            start = None
    return at + run // 2 if run >= width * _GUTTER else None


def _read_columns(
    doc: pymupdf.Document, rows: list[dict], work: Path, progress: bool
) -> tuple[list[dict], int]:
    """``rows`` with each margin-column table replaced by the reading of its two columns;
    line counters and margin glosses sorted out on every page that has them."""
    import numpy as np

    found = []  # (row index, table, boundary, clips in row pixels)
    crops = pymupdf.open()
    for k, row in enumerate(rows):
        table = prose_table(row)
        if table is None:
            continue
        page = doc.load_page(row["page"])
        zoom = row["width"] / page.rect.width
        x0, y0, x1, y1 = table["bbox"]
        # The rule finder's tolerances are in pixels: always look at the same resolution.
        look = pymupdf.Rect(x0, y0, x1, y1) / zoom
        pix = page.get_pixmap(dpi=_RULE_DPI, clip=look, colorspace=pymupdf.csGRAY)
        gray = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.stride)
        boundary = column_boundary(gray[:, : pix.width])
        if boundary is None:
            continue
        boundary = x0 + boundary * (x1 - x0) / pix.width
        top, bottom = max(y0 - 8, 0), min(y1 + 8, row["height"])
        clips = [(0, top, boundary - 4, bottom), (boundary + 4, top, row["width"], bottom)]
        for clip in clips:
            # The column alone on a page of the full size: cropped to its own box the
            # layout model reads it as one block and the paragraphs are lost.
            rect = pymupdf.Rect(*(v / zoom for v in clip))
            crop = crops.new_page(width=page.rect.width, height=page.rect.height)
            crop.insert_image(rect, pixmap=page.get_pixmap(dpi=_PADDLE_DPI, clip=rect))
        found.append((k, table, boundary, clips))
    rows = list(rows)
    rebuilt = set()
    if found:
        path = work / "columns.pdf"
        # The same bytes each run: Paddle's readings are cached by the file's hash.
        crops.save(path, garbage=3, deflate=True, no_new_id=True)
        indexes = list(range(crops.page_count))
        read = {r["page"]: r for r in paddle_pages(path, indexes, progress, dpi=_PADDLE_DPI)}
        for n, (k, table, boundary, _) in enumerate(found):
            whole = (0, 0, rows[k]["width"], rows[k]["height"])
            columns = [_placed(read.get(2 * n + side), whole) for side in (0, 1)]
            x0, _, x1, _ = table["bbox"]
            narrow = int(boundary - x0 > x1 - boundary)
            merged = merge_columns(table, columns[narrow], columns[1 - narrow])
            if merged is not None:
                blocks = rows[k]["blocks"]
                at = blocks.index(table)
                rows[k] = {**rows[k], "blocks": blocks[:at] + merged + blocks[at + 1 :]}
                rebuilt.add(k)
    crops.close()
    return [margin_column(row, k in rebuilt) for k, row in enumerate(rows)], len(rebuilt)


def _placed(row: dict | None, clip: tuple) -> list[dict]:
    """A crop's blocks in the page's pixels."""
    if not row:
        return []
    x0, y0, x1, y1 = clip
    sx, sy = (x1 - x0) / row["width"], (y1 - y0) / row["height"]
    return [
        {**b, "bbox": [x0 + a * sx, y0 + c * sy, x0 + d * sx, y0 + e * sy]}
        for b in row["blocks"]
        if len(b.get("bbox", [])) == 4
        for a, c, d, e in [b["bbox"]]
    ]


def _is_counter(text: str) -> bool:
    """A line counter: "5", "10", "115"."""
    text = text.strip()
    return text.isdigit() and len(text) <= 3 and int(text) % 5 == 0


def merge_columns(table: dict, narrow: list[dict], main: list[dict]) -> list[dict] | None:
    """The blocks that stand for ``table``: the main column's, and the narrow column's as
    margin glosses, in reading order. None when the two readings lost the table's words."""
    narrow = [
        b if b.get("label") in _PICTURES else {**b, "label": "aside_text"}
        for b in narrow
        if not _is_counter(clean_text(b.get("text", "")))
    ]
    main = [b for b in main if not _is_counter(clean_text(b.get("text", "")))]
    main = [{**b, "text": _without_counters(b.get("text", ""))} for b in main]

    def words(text: str) -> set[str]:
        return {w.lower() for w in _WORD_RE.findall(clean_text(text))}

    old = words(table.get("text", ""))
    new = words(" ".join(b.get("text", "") for b in narrow + main))
    if len(old & new) < len(old) * _KEPT:
        return None

    return sorted(narrow + main, key=_reading_order)


def _reading_order(block: dict) -> float:
    """Down the page, both columns together: glosses come beside their paragraph."""
    _, y0, _, y1 = block.get("bbox") or (0, 0, 0, 0)
    # A gloss level with a paragraph's first line comes after that paragraph starts.
    return (y0 + y1) / 2 if block.get("label") == "aside_text" else y0


def _without_counters(text: str, numbers: list[int] = []) -> str:  # noqa: B006
    """Line counters read into the text: at a line's start or end. ``numbers``: the page's
    counters beside the text; a number far from them is the text's own ("Mt 5")."""

    def counter(word: str) -> bool:
        return _is_counter(word) and (
            not numbers
            or min(numbers) - _COUNTER_REACH <= int(word) <= max(numbers) + _COUNTER_REACH
        )

    lines = []
    for line in text.split("\n"):
        words = line.split(" ")
        if len(words) > 1 and counter(words[-1]):
            words = words[:-1]
        if len(words) > 1 and counter(words[0]):
            words = words[1:]
        lines.append(" ".join(words))
    return "\n".join(lines)


def margin_column(row: dict, rebuilt: bool = False) -> dict:
    """On a page with line counters in the margin (two or more, or a ``rebuilt`` page):
    counters go, and text blocks wholly beside the main column are margin glosses."""
    blocks = [b for b in row["blocks"] if len(b.get("bbox", [])) == 4]
    counters = [
        b for b in blocks if b.get("label") == "aside_text" and _is_counter(b.get("text", ""))
    ]
    if len(counters) < 2 and not rebuilt:
        return row
    numbers = [int(b["text"].strip()) for b in counters]
    wide = [b for b in blocks if b["bbox"][2] - b["bbox"][0] > row["width"] * _WIDE]
    left = min((b["bbox"][0] for b in wide), default=0)
    right = max((b["bbox"][2] for b in wide), default=row["width"])
    out = []
    for block in row["blocks"]:
        if block in counters:
            continue
        if block.get("label") == "text" and len(block.get("bbox", [])) == 4:
            if block["bbox"][0] >= right or block["bbox"][2] <= left:
                block = {**block, "label": "aside_text"}
            else:
                block = {**block, "text": _without_counters(block.get("text", ""), numbers)}
        out.append(block)
    return {**row, "blocks": sorted(out, key=_reading_order)}


# -- running heads --------------------------------------------------------------------------


def drop_running_heads(rows: list[dict]) -> list[dict]:
    """Without the short "header" and "footer" blocks at the top and foot of a page: the
    repetition rule (``paddle_book.furniture``) misses them in a short run of pages. In a
    longer one only a text repeated on two pages goes (a cast line under a title stays)."""

    def key(block: dict) -> str:
        return re.sub(r"[\W\d_]+", "", clean_text(block.get("text", ""))).lower()

    pages = Counter(k for row in rows for k in {key(b) for b in row["blocks"]})

    def running(block: dict, height: float) -> bool:
        text = clean_text(block.get("text", "")).strip()
        if len(block.get("bbox", [])) != 4 or len(text.split()) > _HEAD_WORDS:
            return False
        if len(rows) >= _SHORT_RUN and pages[key(block)] < 2:
            return False
        if block.get("label") == "header":
            return block["bbox"][3] <= height * _EDGE
        return (
            block.get("label") == "footer"
            and block["bbox"][1] >= height * (1 - _EDGE)
            and relabel(block, text) != "footnote"
            and not _NOTE_LIKE_RE.match(text)
        )

    return [
        {**row, "blocks": [b for b in row["blocks"] if not running(b, row.get("height") or 0)]}
        for row in rows
    ]


# -- subheadings read as text ------------------------------------------------------------------


def relabel_headings(row: dict) -> dict:
    """``row`` with the subheadings Paddle labelled "text" made titles: one short line with
    no closing punctuation, set off from the text above and narrower than it."""
    blocks = [b for b in row["blocks"] if b.get("label") == "text" and len(b.get("bbox", [])) == 4]
    if len(blocks) < 3:
        return row
    heights = sorted(
        (b["bbox"][3] - b["bbox"][1]) / max(clean_text(b.get("text", "")).count("\n") + 1, 1)
        for b in blocks
        if len(clean_text(b.get("text", "")).split()) <= _HEADING_WORDS
    )
    if not heights:
        return row
    line = heights[0]  # the shortest short block: one line of type
    column = max(b["bbox"][2] - b["bbox"][0] for b in blocks)
    ordered = sorted(row["blocks"], key=lambda b: (b.get("bbox") or [0, 0])[1])
    titles = set()
    for above, block, below in zip(ordered, ordered[1:], ordered[2:], strict=False):
        text = clean_text(block.get("text", "")).strip()
        if (
            block not in blocks
            or below.get("label") != "text"
            or "\n" in text
            or not 2 <= len(text.split()) <= _HEADING_WORDS
            or not (text[0].isupper() or text[0].isdigit())
            or not text[-1].isalpha()
        ):
            continue
        x0, y0, x1, y1 = block["bbox"]
        if y1 - y0 < line * 1.5 and x1 - x0 < column * 0.75 and y0 - above["bbox"][3] > line * 0.8:
            titles.add(id(block))
    return {
        **row,
        "blocks": [
            {**b, "label": "paragraph_title"} if id(b) in titles else b for b in row["blocks"]
        ],
    }


# -- notes read as text ----------------------------------------------------------------------


def _note_number(text: str) -> int | None:
    """The number a block at the foot opens with: "7. En la", "8 Algunos", "⁹ Tomás"."""
    if found := SUPERSCRIPT_RE.match(text):
        return from_sup(found.group())
    found = _NOTE_OPEN_RE.match(text)
    return int(found.group(1)) if found else None


def relabel_notes(row: dict) -> dict:
    """``row`` with the notes Paddle labelled "text" made footnotes: going up from the
    foot of the page, a block in its lower half that opens with the number before the
    note below it, or, with no note below, with a number the body refers to."""
    blocks = [b for b in row["blocks"] if len(b.get("bbox", [])) == 4]
    texts = {id(b): clean_text(b.get("text", "")).strip() for b in blocks}
    refs = {
        from_sup(ref)
        for b in blocks
        if b.get("label") != "footnote"
        for ref in SUPERSCRIPT_RE.findall(texts[id(b)])
    }
    notes, below = set(), None
    for block in sorted(blocks, key=lambda b: b["bbox"][1], reverse=True):
        number = _note_number(texts[id(block)])
        if block.get("label") == "footnote":
            below = number or below
        elif block.get("label") == "text":
            expected = number == below - 1 if below else number in refs
            if block["bbox"][1] < (row.get("height") or 0) / 2 or not (number and expected):
                break
            notes.add(id(block))
            below = number
    # "6. ..." higher up, under "7." taken for a note: a numbered list, not notes.
    if notes and any(
        _note_number(texts[id(b)]) == below - 1
        for b in blocks
        if b.get("label") == "text" and id(b) not in notes
    ):
        notes = set()
    return {
        **row,
        "blocks": [{**b, "label": "footnote"} if id(b) in notes else b for b in row["blocks"]],
    }


# -- Greek ---------------------------------------------------------------------------------


def greek_words(texts: list[str], theirs: list[str]) -> tuple[list[str], int]:
    """``texts`` with each Greek word spelled as Tesseract's (``theirs``, in reading
    order) where the two readings align and are alike; and how many changed."""
    texts = [unicodedata.normalize("NFC", t) for t in texts]
    theirs = [unicodedata.normalize("NFC", w) for w in theirs]
    ours = [(b, m) for b, text in enumerate(texts) for m in _GREEK_RE.finditer(text)]
    a = [consensus.strip_accents(m.group().lower()) for _, m in ours]
    b = [consensus.strip_accents(w.lower()) for w in theirs]
    taken = {}
    matcher = difflib.SequenceMatcher(None, a, b, autojunk=False)
    for op, i1, i2, j1, j2 in matcher.get_opcodes():
        if op not in ("equal", "replace"):
            continue
        j = j1
        for i in range(i1, i2):
            alike = [
                (difflib.SequenceMatcher(None, a[i], b[k]).ratio(), -k)
                for k in range(j, j2)
                if len(b[k]) >= 0.8 * len(a[i])
            ]
            ratio, k = max(alike, default=(0, 0))
            if ratio >= _GREEK_ALIKE:
                taken[i] = theirs[-k]
                j = -k + 1
    changed = 0
    for i in sorted(taken, reverse=True):
        block, match = ours[i]
        if match.group() != taken[i]:
            texts[block] = texts[block][: match.start()] + taken[i] + texts[block][match.end() :]
            changed += 1
    return texts, changed


def _read_greek(doc: pymupdf.Document, rows: list[dict], language: str) -> int:
    """Tesseract's Greek model reads polytonic Greek far better than Paddle."""
    try:
        tesseract = tesseract_path()
    except OcrEngineMissingError:
        return 0
    if "grc" not in available_languages():
        return 0
    code = TESSERACT_CODES.get(language)
    codes = f"grc+{code}" if code else "grc"
    changed = 0
    for row in rows:
        blocks = [b for b in row["blocks"] if _GREEK_RE.search(b.get("text", ""))]
        if not blocks:
            continue
        pix = doc.load_page(row["page"]).get_pixmap(dpi=_GREEK_DPI, colorspace=pymupdf.csGRAY)
        out = run_tesseract(
            tesseract,
            ["stdin", "stdout", "-l", codes, "--dpi", str(_GREEK_DPI)],
            pix.tobytes("png"),
        )
        theirs = _GREEK_RE.findall(
            unicodedata.normalize("NFC", out.decode("utf-8", errors="replace"))
        )
        texts, n = greek_words([b["text"] for b in blocks], theirs)
        for block, text in zip(blocks, texts, strict=True):
            block["text"] = text
        changed += n
    return changed


# -- a text layer's broken Greek ---------------------------------------------------------------


def respell_greek(token: str, theirs: list[str]) -> str | None:
    """``token`` with its stretch of Greek spelled as the run of Tesseract's words
    (``theirs``) that is it: the stretch may be several words glued, or wrongly accented.
    What is around it (punctuation, note numbers, glued Latin words) stays. None when no
    run is alike enough."""

    def base(word: str) -> str:
        return "".join(_GREEK_RE.findall(consensus.strip_accents(word.lower())))

    token = unicodedata.normalize("NFC", token)
    found = list(_GREEK_RE.finditer(token))
    if not found:
        return None
    first, last = found[0].start(), found[-1].end()
    # Punctuation or a note number inside would be lost: leave such a token.
    if any(c.isdigit() or c in ",;:.!?()[]" for c in token[first:last]):
        return None
    ours, best = base(token), (_GREEK_ALIKE, None)
    for i in range(len(theirs)):
        joined = ""
        for j in range(i, len(theirs)):
            joined += base(theirs[j])
            if len(joined) > len(ours) * 1.3:
                break
            ratio = difflib.SequenceMatcher(None, ours, joined, autojunk=False).ratio()
            if ratio > best[0]:
                best = (ratio, theirs[i : j + 1])
    parts = best[1]
    if parts is None:
        return None
    # Every Greek word longer than an article carries an accent: "συμβε βηκός" is no split.
    if len(parts) > 1 and any(
        len(p) > 3 and p.lower() == consensus.strip_accents(p.lower()) for p in parts
    ):
        return None
    # A short word's letters are believed over Tesseract's, unless it carries the broken
    # fonts' false "ῖ".
    got = base("".join(parts))
    if len(got) < 0.9 * len(ours):
        return None
    if len(ours) <= _GREEK_WHOLE and got != ours:
        # The false "ῦ" stands for another vowel ("περῦ": περὶ), never for a consonant.
        upsilon = "ῦ" in token and all(
            a == "υ" and b in "αεηιοω" for a, b in zip(ours, got, strict=False) if a != b
        )
        if len(got) != len(ours) or not ("ῖ" in token or upsilon):
            return None
    new = " ".join(parts)
    before, after = token[:first], token[last:]
    if before[-1:].isalpha():
        new = " " + new
    if after[:1].isalpha():
        new += " "
    return before + new + after


# BibleWorks' Greek font: its letters and marks sit on Latin keys, a mark after its letter.
_BW_FONT = "Bwgrk"
_BW_LETTERS = str.maketrans(
    "abgdezhqiklmnxoprsjtufcywABGDEZHQIKLMNXOPRSTUFCYW",
    "αβγδεζηθικλμνξοπρσςτυφχψωΑΒΓΔΕΖΗΘΙΚΛΜΝΞΟΠΡΣΤΥΦΧΨΩ",
)
_BW_MARKS = {
    "v": "\u0313",  # smooth breathing
    "`": "\u0314",  # rough breathing
    ",": "\u0301",  # acute
    ".": "\u0300",  # grave
    "/": "\u0342",  # circumflex
    ";": "\u0313\u0301",  # smooth and acute
    "|": "\u0345",  # iota subscript
    "(": ",",
    "\u00c5": ".",
}


def from_bibleworks(text: str) -> str:
    """Text typed in BibleWorks' Greek font as Unicode Greek ("qeo,j" -> "θεός")."""
    out = "".join(_BW_MARKS.get(c) or c.translate(_BW_LETTERS) for c in text)
    return unicodedata.normalize("NFC", out)


def _fix_font_greek(doc: pymupdf.Document) -> int:
    """Store the Unicode spelling of words set in a legacy Greek font on their page
    (``bilingual.apply_words`` puts them in). Returns the words changed."""
    changed = 0
    for page in doc:
        if not any(_BW_FONT in font[3] for font in page.get_fonts()):
            continue
        greek = []  # the boxes of the characters in the Greek font
        for block in page.get_text("rawdict")["blocks"]:
            for line in block.get("lines", []):
                for span in line["spans"]:
                    if _BW_FONT in span["font"]:
                        greek += [pymupdf.Rect(c["bbox"]) for c in span["chars"]]
        inside = {(round(box.x0, 1), round(box.y0, 1)) for box in greek}
        found = []
        for block in page.get_text("rawdict")["blocks"]:
            for line in block.get("lines", []):
                chars = [c for span in line["spans"] for c in span["chars"]]
                for word in _words_of(chars):
                    old = "".join(c["c"] for c in word)
                    # Each run of the Greek font converted whole: a mark follows its letter.
                    new = "".join(
                        from_bibleworks(run) if is_greek else run
                        for is_greek, run in _runs(word, inside)
                    )
                    if new != old:
                        box = pymupdf.Rect(word[0]["bbox"])
                        for c in word[1:]:
                            box |= pymupdf.Rect(c["bbox"])
                        found.append([*box, old, new])
        if found:
            doc.xref_set_key(page.xref, OWN_WORDS_KEY, pymupdf.get_pdf_str(json.dumps(found)))
            changed += len(found)
    return changed


def _words_of(chars: list[dict]) -> Iterator[list[dict]]:
    for space, group in groupby(chars, key=lambda c: c["c"].isspace()):
        if not space:
            yield list(group)


def _runs(word: list[dict], greek: set) -> Iterator[tuple[bool, str]]:
    def in_greek(c: dict) -> bool:
        return (round(c["bbox"][0], 1), round(c["bbox"][1], 1)) in greek

    for flag, group in groupby(word, key=in_greek):
        yield flag, "".join(c["c"] for c in group)


def _fix_greek_layer(doc: pymupdf.Document) -> int:
    """When the layer's Greek is broken (words glued together by a font without real
    spaces), read each line with Greek again with Tesseract and store its words on the
    page (``bilingual.apply_words`` puts them in). Returns the words changed."""
    pages = {}
    for page in doc:
        words = [w for w in page.get_text("words") if _GREEK_RE.search(w[4])]
        if words:
            pages[page.number] = words
    glued = sum(
        len("".join(_GREEK_RE.findall(w[4]))) > _GLUED_GREEK
        for words in pages.values()
        for w in words
    )
    if glued < _GLUED_WORDS:
        return 0
    try:
        tesseract = tesseract_path()
    except OcrEngineMissingError:
        return 0
    if "grc" not in available_languages():
        return 0

    changed = 0
    for number, words in pages.items():
        page = doc.load_page(number)
        lines: dict[tuple, list] = {}
        for w in words:
            lines.setdefault((w[5], w[6]), []).append(w)
        found = []
        for line in lines.values():
            box = pymupdf.Rect(line[0][:4])
            for w in line[1:]:
                box |= pymupdf.Rect(w[:4])
            pix = page.get_pixmap(dpi=_GREEK_DPI, clip=box + (-2, -2, 2, 2), colorspace="gray")
            out = run_tesseract(
                tesseract,
                ["stdin", "stdout", "-l", "grc", "--psm", "7", "--dpi", str(_GREEK_DPI)],
                pix.tobytes("png"),
            )
            theirs = unicodedata.normalize("NFC", out.decode("utf-8", errors="replace"))
            theirs = _GREEK_WORD_RE.findall(theirs)
            for w in line:
                new = respell_greek(w[4], theirs)
                if new and new != unicodedata.normalize("NFC", w[4]):
                    found.append([*w[:4], w[4], new])
        if found:
            doc.xref_set_key(page.xref, OWN_WORDS_KEY, pymupdf.get_pdf_str(json.dumps(found)))
            changed += len(found)
    return changed


# -- words that are no word -----------------------------------------------------------------


def _distance(a: str, b: str) -> int:
    """Levenshtein's edit distance."""
    previous = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        current = [i]
        for j, y in enumerate(b, 1):
            current.append(min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (x != y)))
        previous = current
    return previous[-1]


_BROKEN_RE = re.compile(r"(?<![\w-])([^\W\d_]{2,})-\s?([^\W\d_]{2,})(?![\w-])")


def join_hyphens(
    text: str, known: Callable[[str], bool], whole: Callable[[str], bool] | None = None
) -> str:
    """``text`` with line-break hyphens the reader kept ("natura-leza") taken out: the
    joined form is a word and the two halves are not both words (``whole``: a stricter
    check for them, as frequency lists count fragments like "leza")."""
    whole = whole or known

    def join(m: re.Match) -> str:
        a, b = m.groups()
        broken = b.islower() and known(a + b) and not (whole(a) and whole(b))
        return a + b if broken else m.group()

    return _BROKEN_RE.sub(join, text)


def vote_words(
    texts: list[str],
    readings: list[list[str]],
    known: Callable[[str], bool],
    counts: Counter,
    whole: Callable[[str], bool] | None = None,
) -> tuple[list[str], int]:
    """A page's block ``texts`` with each rare non-word replaced by the only ``known``
    word the other readings have at its place, when it is a letter or two away; and how
    many changed. Known words, numbers, Greek and markup stay; broken words are joined."""
    texts = [join_hyphens(text, known, whole) for text in texts]
    ours = []  # (block, match)
    for b, text in enumerate(texts):
        masked = _MARKUP_RE.sub(lambda m: " " * len(m.group()), text)
        ours += [(b, m) for m in _WORD_RE.finditer(masked)]
    words = [m.group().lower() for _, m in ours]
    votes: list[list[str]] = [[] for _ in ours]
    spaced: dict[int, str] = {}  # a glued non-word -> the two words another reading sees
    agreed: set[int] = set()  # words an engine reads just the same
    for reading in readings:
        lowered = [w.lower() for w in reading]
        matcher = difflib.SequenceMatcher(None, words, lowered, autojunk=False)
        for op, i1, i2, j1, j2 in matcher.get_opcodes():
            if op == "equal":
                agreed.update(range(i1, i2))
            if op == "replace" and i2 - i1 == 1 and j2 - j1 == 2:
                pair = lowered[j1:j2]
                if "".join(pair) == words[i1] and not known(words[i1]) and all(map(known, pair)):
                    spaced[i1] = (
                        f"{ours[i1][1].group()[: len(pair[0])]} "
                        + (ours[i1][1].group()[len(pair[0]) :])
                    )
            if op == "replace" and i2 - i1 == j2 - j1:
                for k in range(i2 - i1):
                    votes[i1 + k].append(lowered[j1 + k])
    out, changed = list(texts), 0
    for k, ((b, m), theirs) in reversed(list(enumerate(zip(ours, votes, strict=True)))):
        old = m.group()
        if k in spaced:
            out[b] = out[b][: m.start()] + spaced[k] + out[b][m.end() :]
            changed += 1
            continue
        if k in agreed:
            continue
        real = {word for word in theirs if known(word)}
        if len(real) != 1:
            continue
        new = real.pop()
        # The model drops a long word's last letter ("cualquier" for "cualquiera").
        cut = (
            len(theirs) == len(readings) >= 2
            and len(old) >= _INVENTED
            and len(new) == len(old) + 1
            and new.startswith(old.lower())
        )
        # The model invents plausible words ("compliance", "inecuidad"): when both other
        # engines read the same dictionary word there, however far, that one is printed.
        invented = (
            whole is not None
            and len(theirs) == len(readings) >= 2
            and len(set(theirs)) == 1
            and counts[old.lower()] == 1
            and len(old) >= _INVENTED
            and old.islower()
            and not whole(old)
            and whole(new)
        )
        if (
            not (invented or cut)
            and known(old)
            and not (
                # A real word can still be a misreading ("inventatur"): both other engines
                # say another, which the book uses elsewhere, and it uses this one only here.
                len(theirs) == len(readings) >= 2
                and len(set(theirs)) == 1
                and counts[old.lower()] == 1
                and counts[new] >= _RARE
            )
        ):
            continue
        before, after = texts[b][: m.start()], texts[b][m.end() :]
        if (
            len(old) < _MIN_LETTERS
            or not old.isalpha()
            or _GREEK_RE.search(old)
            or before[-1:].isdigit()
            or after[:1].isdigit()
            or re.match(r"-\s", after)  # a word broken at a line's end: two halves
            or re.search(r"\w-\s+$", before)
            or (counts[old.lower()] > _RARE and not cut)
            or not invented
            and _distance(old.lower(), new) > (1 if len(old) <= 4 else 2)
            or (  # engines drop accents and macrons together: never take one away
                consensus.strip_accents(new) == consensus.strip_accents(old.lower())
                and len(unicodedata.normalize("NFD", new))
                < len(unicodedata.normalize("NFD", old.lower()))
            )
        ):
            continue
        out[b] = out[b][: m.start()] + consensus.same_case(new, old) + out[b][m.end() :]
        changed += 1
    return out, changed


def _checker(language: str) -> Callable[[str], bool]:
    """Is it a word of the book's language or of Latin (macrons aside)?"""
    words = _words(language) if language in SPELL_LANGUAGES else None
    dictionaries = [
        Dictionary.from_files(str(config.DICTIONARIES / code))
        for code in dict.fromkeys((language, "la"))
        if (config.DICTIONARIES / f"{code}.dic").exists()
    ]

    def known(word: str) -> bool:
        if words and (words.known(word) or words.foreign(word)):
            return True
        forms = (word, word.lower(), consensus.strip_accents(word.lower()))
        return any(d.lookup(form) for d in dictionaries for form in forms)

    return known


def _strict(language: str, known: Callable[[str], bool]) -> Callable[[str], bool]:
    """``known`` without the frequency lists: the language's dictionary alone."""
    if language not in SPELL_LANGUAGES:
        return known
    words = _words(language)
    return lambda word: words.in_dictionary(word) or words.in_dictionary(word.lower())


def _vote_words(doc: pymupdf.Document, rows: list[dict], language: str) -> int:
    """``vote_words`` over the rows, with Tesseract's and Apple Vision's readings."""
    try:
        tesseract = tesseract_path()
    except OcrEngineMissingError:
        return 0
    code = TESSERACT_CODES.get(language)
    if not code or code not in available_languages():
        return 0
    known = _checker(language)
    whole = _strict(language, known)
    counts = Counter(
        w.lower()
        for row in rows
        for b in row["blocks"]
        for w in _WORD_RE.findall(b.get("text", ""))
    )
    changed = 0
    for row in rows:
        blocks = [b for b in row["blocks"] if b.get("text") and b.get("label") not in _PICTURES]
        if not blocks:
            continue
        gray = consensus.page_image(doc.load_page(row["page"]))
        # With Latin beside the book's language: scholarly books quote it in italics.
        codes = f"{code}+lat" if code != "lat" and "lat" in available_languages() else code
        readings = [consensus.tesseract_words(gray, tesseract, codes)]
        if consensus.vision_available():
            readings.append(consensus.vision_words(gray, [code]))
        texts, n = vote_words([b["text"] for b in blocks], readings, known, counts, whole)
        for block, text in zip(blocks, texts, strict=True):
            block["text"] = text
        changed += n
    return changed
