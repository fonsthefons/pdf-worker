"""Last touches to a book's text, the same for every format.

* A space OCR put before punctuation goes: "sí , como" -> "sí, como".
* Typewriter quotes become typographic ones: d'Holbach -> d’Holbach, "la canalla" ->
  “la canalla”.
* A paragraph cut mid-sentence is joined again (``join_broken``).
* Headings that aren't: a copyright line ("© 1960: Frederick Copleston", "Impreso en
  España") becomes small print, and a whole sentence (eight words or more ending in a
  full stop) a paragraph. OCR labels both as titles.
* Subheadings: a short heading ("Textos", "Estudios") after a numbered one ("1. BAYLE")
  of the same level goes one level down. Headings lose italic and bold.

Runs after the review file is applied (``pdf_worker.fixes``), whose finds are the
OCR's text with its straight quotes.
"""

import re
from collections.abc import Iterable, Iterator
from dataclasses import replace

from toolbox.blocks.inline import (
    CELL,
    END_BOLD,
    END_ITALIC,
    ITEM_RE,
    MARGIN_REF_RE,
    PAGE_MARK_RE,
    STYLE_RE,
    is_contents_entry,
    plain,
)
from toolbox.blocks.types import REF_RE, Block, Gloss, Heading, Image, ListItem, Note, Paragraph

# What may stand before a sentence's first letter.
_OPENING = " \t«“‘\"'(¿¡[—–-"
_LEADING_MARKS_RE = re.compile(f"(?:{PAGE_MARK_RE.pattern}|{MARGIN_REF_RE.pattern})*")
_APOSTROPHE_RE = re.compile(r"(?<=\w)'(?=\w)")
# A quote opens at the start or after a space, an opening bracket, a dash or a marker
# (``toolbox.blocks.inline``: private-use characters).
_OPENS = "(?:^|(?<=[\\s(\\[{—–«¿¡-]))"
_OPENS += f"(?<![{END_ITALIC}{END_BOLD}])"  # not after the end of an italic word
_OPEN_DOUBLE_RE = re.compile(_OPENS + '"')
_OPEN_SINGLE_RE = re.compile(_OPENS + "'")
_NUMBERED_RE = re.compile(r"\d+\.\s")  # "1. BAYLE", "13. D'Holbach"
_SUBHEADING_WORDS = 2  # "Textos", "Estudios", "Obras generales"
_COPYRIGHT_RE = re.compile(
    r"©|\bisbn\b|\bimpreso en\b|\bprinted in\b|dep[óo]sito legal|derechos reservados"
    r"|all rights reserved",
    re.I,
)
_SENTENCE_WORDS = 8
# OCR reads a wide gap before punctuation as a space ("Claro que sí , como"); a spaced
# ellipsis (". . .") keeps its spaces. French spaces before ; : ? ! (``_FRENCH_SPACE_RE``).
_SPACE_BEFORE_RE = re.compile(r"(?<=[^\s.]) +(?=[,;:)?!]|\.(?! \.))")
_FRENCH_SPACE_RE = re.compile(r"(?<=[^\s.]) +(?=[,)]|\.(?! \.))")


def curl_quotes(text: str) -> str:
    # shortcut: a quote inside a link's web address is curled too; none seen in books.
    text = _APOSTROPHE_RE.sub("’", text)
    text = _OPEN_DOUBLE_RE.sub("“", text).replace('"', "”")
    return _OPEN_SINGLE_RE.sub("‘", text).replace("'", "’")


def join_broken(blocks: Iterable[Block]) -> Iterator[Block]:
    """Paragraphs cut mid-sentence (by a page, a column or the reader) made one: the first
    ends in a lowercase letter, a comma or a broken word, the next starts in lowercase.
    Notes, glosses and pictures between them go after the joined paragraph."""
    held, between = None, []
    for block in blocks:
        if held is not None:
            if isinstance(block, Note | Gloss | Image):
                between.append(block)
                continue
            if joined := _joined(held, block):
                held = joined
                continue
            yield held
            yield from between
            held, between = None, []
        if isinstance(block, Paragraph) and not block.small:
            held = block
        else:
            yield block
    if held is not None:
        yield held
        yield from between


def _joined(first: Paragraph, then: Block) -> Paragraph | None:
    """``first`` going on with ``then``, or None when ``then`` starts something else."""
    if not isinstance(then, Paragraph) or then.small:
        return None
    if any(CELL in b.text or is_contents_entry(b.text) for b in (first, then)):
        return None
    end = plain(REF_RE.sub("", first.text)).rstrip()
    start = plain(REF_RE.sub("", then.text)).lstrip(_OPENING)
    broken = end.endswith("-") and end[-2:-1].isalpha()
    goes_on = broken or end.endswith(",") or end[-1:].islower()
    if not (goes_on and start[:1].islower()) or ITEM_RE.match(start):
        return None
    text = first.text.rstrip()
    if broken and text.endswith("-"):
        # A page mark or margin reference goes before the whole word ("some-" + "tieron").
        lead = _LEADING_MARKS_RE.match(then.text).group()
        cut = text.rfind(" ") + 1
        return replace(first, text=text[:cut] + lead + text[cut:-1] + then.text[len(lead) :])
    return replace(first, text=f"{text} {then.text}")


def tidy(blocks: Iterable[Block], language: str = "") -> Iterator[Block]:
    space_re = _FRENCH_SPACE_RE if language == "fr" else _SPACE_BEFORE_RE

    def touch(text: str) -> str:
        return curl_quotes(space_re.sub("", text))

    numbered = None  # the level of the last numbered heading, while its subheadings go on
    for block in blocks:
        if isinstance(block, Heading):
            # A heading's type is its look: italic or bold in it is no emphasis.
            block = replace(block, text=STYLE_RE.sub("", block.text))
            text = plain(block.text).strip()
            words = text.rstrip(".").split()
            if _COPYRIGHT_RE.search(text):
                block = Paragraph(block.text, small=True, page=block.page, top=block.top)
            elif text.endswith(".") and len(text.split()) >= _SENTENCE_WORDS:
                block = Paragraph(block.text, page=block.page, top=block.top)
            elif _NUMBERED_RE.match(text):
                numbered = block.level
            elif (
                block.level == numbered
                and len(words) <= _SUBHEADING_WORDS
                and text[:1].isupper()  # "cristiana": the heading's wrapped line
                and not any(c.isdigit() for c in text)
                and not text.isupper()
            ):
                # "Textos", "Estudios" under "1. BAYLE": OCR gives them its level.
                block = replace(block, level=block.level + 1)
            else:
                numbered = None
        if isinstance(block, Heading | Paragraph | ListItem | Note):
            block = replace(block, text=touch(block.text))
        elif isinstance(block, Gloss):
            block = replace(block, lines=tuple(touch(line) for line in block.lines))
        yield block
