from collections import Counter

import numpy as np
import pymupdf
from toolbox.blocks.inline import margin_ref, page_mark
from toolbox.blocks.types import Gloss, Heading, ListItem, Note, Paragraph

from pdf_worker import auto, spreads
from pdf_worker.margin_refs import apply_inline_numbers, bracketed, mark_inline_numbers
from pdf_worker.tidy import join_broken


def _block(label, bbox, text=""):
    return {"label": label, "bbox": bbox, "text": text}


def _table(cells):
    html = "".join(f"<tr><td>{c}</td></tr>" for c in cells)
    return _block("table", [50, 100, 950, 1300], f"<table>{html}</table>")


def test_only_a_page_of_prose_is_a_margin_column_table():
    prose = _table(["gloss word", "palabra " * 80])
    row = {"width": 1000, "height": 1400, "blocks": [prose]}
    assert auto.prose_table(row) is prose
    data = _table(["1789", "Francia", "Revolución"] * 30)
    assert auto.prose_table({**row, "blocks": [data]}) is None


def test_column_boundary_is_the_rule_else_the_gutter():
    page = np.full((100, 200), 255, np.uint8)
    page[::2, 10:50] = 0  # glosses
    page[::2, 70:190] = 0  # the text
    assert 50 <= auto.column_boundary(page) <= 70
    page[:, 62] = 160  # a coloured rule
    assert abs(auto.column_boundary(page) - 62) <= 2
    one_column = np.full((100, 200), 255, np.uint8)
    one_column[::2] = 0
    assert auto.column_boundary(one_column) is None


def test_merged_columns_drop_counters_and_mark_glosses():
    table = _block("table", [0, 0, 1000, 1000], "<td>uno dos tres nix</td>")
    narrow = [_block("text", [0, 300, 200, 340], "nix"), _block("number", [0, 500, 40, 540], "70")]
    main = [_block("text", [300, 290, 900, 600], "uno dos 70\ntres")]
    merged = auto.merge_columns(table, narrow, main)
    assert [(b["label"], b["text"]) for b in merged] == [
        ("text", "uno dos\ntres"),
        ("aside_text", "nix"),
    ]
    assert auto.merge_columns(table, [], [_block("text", [0, 0, 1, 1], "otra cosa")]) is None


def test_counter_pages_turn_side_text_into_glosses():
    row = {
        "width": 1000,
        "blocks": [
            _block("aside_text", [50, 100, 90, 120], "100"),
            _block("aside_text", [50, 300, 90, 320], "105"),
            _block("text", [100, 100, 700, 400], "atque horae sunt\n115 vere"),
            _block("text", [750, 100, 950, 130], "lacus -us m"),
        ],
    }
    blocks = auto.margin_column(row)["blocks"]
    assert [(b["label"], b["text"]) for b in blocks] == [
        ("text", "atque horae sunt\nvere"),
        ("aside_text", "lacus -us m"),
    ]
    one = {"width": 1000, "blocks": row["blocks"][1:]}
    assert auto.margin_column(one) == one


def test_running_heads_and_feet_go():
    row = {
        "page": 0,
        "height": 1000,
        "blocks": [
            _block("header", [0, 20, 100, 50], "EL HOMBRE"),
            _block("header", [0, 500, 100, 530], "SÓCRATES, PROTARCO"),
            _block("footer", [0, 960, 100, 990], "Ediciones X"),
            _block("footer", [0, 960, 100, 990], "11D Cf. Leyes"),
            _block("number", [0, 20, 100, 50], "73"),
        ],
    }
    kept = [b["text"] for b in auto.drop_running_heads([row])[0]["blocks"]]
    assert kept == ["SÓCRATES, PROTARCO", "11D Cf. Leyes", "73"]


def test_notes_read_as_text_at_the_foot_become_footnotes():
    row = {
        "height": 1000,
        "blocks": [
            _block("text", [0, 100, 900, 300], "1. una lista 2. de la página"),
            _block("text", [0, 600, 900, 690], "6. otra lista"),
            _block("text", [0, 700, 900, 790], "7. En la filosofía"),
            _block("text", [0, 800, 900, 890], "8 Algunos autores"),
            _block("footnote", [0, 900, 900, 930], "9. Tomás"),
        ],
    }

    def labels(row):
        return [b["label"] for b in auto.relabel_notes(row)["blocks"]]

    # 6 follows 7 too: the run goes up while the numbers do.
    assert labels(row) == ["text", "footnote", "footnote", "footnote", "footnote"]
    row["blocks"][1] = _block("text", [0, 600, 900, 690], "3. otra lista")
    assert labels(row) == ["text", "text", "footnote", "footnote", "footnote"]
    lone = [
        _block("text", [0, 100, 900, 300], "dice $ ^{4} $."),
        _block("text", [0, 700, 900, 790], "4. Ibid."),
    ]
    assert labels({"height": 1000, "blocks": lone}) == ["text", "footnote"]
    listed = [_block("text", [0, 700, 900, 790], "4. Cuarto punto")]
    assert labels({"height": 1000, "blocks": listed}) == ["text"]
    # A list numbered up to the note below it: "4)" never, "4." not under "3.".
    for third, fourth in (("3) Tercero", "4) Cuarto"), ("3. Tercero", "4. Cuarto")):
        listed = [
            _block("text", [0, 100, 900, 300], third),
            _block("text", [0, 700, 900, 790], fourth),
            _block("footnote", [0, 900, 900, 930], "5. Nota"),
        ]
        assert labels({"height": 1000, "blocks": listed}) == ["text", "text", "footnote"]


def test_greek_words_take_tesseracts_spelling():
    texts, changed = auto.greek_words(
        ["El άπομημονευόμενα, τὸ δε fin.", "λόγος"],
        ["ἀπομνημονευόμενα", "τὸ", "δὲ", "λόγος"],
    )
    assert texts == ["El ἀπομνημονευόμενα, τὸ δὲ fin.", "λόγος"]
    assert changed == 2
    assert auto.greek_words(["ψυχή"], ["καὶ"]) == (["ψυχή"], 0)


def test_respell_greek_splits_glued_words_and_keeps_punctuation():
    theirs = ["ψυχή", "ἐστιν", "ἐντελέχεια", "ἡ"]
    assert auto.respell_greek("φυχήἐστινἐντελέχεια,", theirs) == "ψυχή ἐστιν ἐντελέχεια,"
    assert auto.respell_greek("λόγος", theirs) is None
    assert auto.respell_greek("ψυχήes", theirs) == "ψυχή es"
    # A broken font's false "ῦ" gives way to another vowel, never to a consonant.
    assert auto.respell_greek("περῦ", ["περὶ"]) == "περὶ"
    assert auto.respell_greek("περῦ", ["περν"]) is None


def test_vote_replaces_only_non_words_both_engines_read_alike():
    known = {"la", "parte", "cosa", "nubibus", "perma", "necer"}.__contains__
    text = "la parce $ \\text{cosa} $ cosa nübibus perma- necer Alvira¹ 11b"
    reading = ["la", "parte", "cosa", "cosa", "nubibus", "perna", "necer", "Alvira"]
    counts = Counter(w.lower() for w in text.split())
    out, changed = auto.vote_words([text], [reading, reading], known, counts)
    assert out == [text.replace("parce", "parte")] and changed == 1
    words = {"naturaleza", "natura", "bien", "estar", "bienestar"}
    text = "La natura-leza del bien-estar"
    assert auto.join_hyphens(text, words.__contains__) == "La naturaleza del bien-estar"
    glued = auto.vote_words(["La cosaparte"], [["la", "cosa", "parte"]], known, counts)
    assert glued == (["La cosa parte"], 1)
    other = ["la", "cosa"]  # two different real words offered: left alone
    assert auto.vote_words(["la parce"], [["la", "parte"], other], known, counts)[1] == 0


def test_broken_paragraphs_are_joined():
    note, gloss = Note("1", "nota"), Gloss(("g",))
    blocks = [
        Paragraph("se hace afín[^1]"),
        note,
        gloss,
        Paragraph("«a lo divino. La trans-"),
        Paragraph(page_mark(1, "2") + "mundaneidad, de"),
        Heading("título", 2),
        Paragraph("acaba así:"),
        Paragraph("y sigue sin punto"),
        ListItem("otro", "-", 0),
        Paragraph("antes de una lista,"),
        Paragraph("a) primero."),
        Paragraph("fin."),
        Paragraph("minúscula"),
    ]
    out = list(join_broken(blocks))
    assert out[:3] == [
        Paragraph(f"se hace afín[^1] «a lo divino. La {page_mark(1, '2')}transmundaneidad, de"),
        note,
        gloss,
    ]
    assert out[3:] == blocks[5:]


def _chars(text):
    return [{"c": c, "bbox": (i * 5, 0, i * 5 + 5, 10)} for i, c in enumerate(text)]


def _applied(text, number):
    chars = _chars(text)
    at = text.index(number)
    apply_inline_numbers(chars, [[at * 5, 0, (at + len(number)) * 5, 10]])
    return bracketed("".join(c["c"] for c in chars))


def test_inline_numbers_become_margin_references():
    assert _applied("es 10 causa", "10") == f"es {margin_ref('10')}causa"
    assert _applied("y opi-30 nan que", "30") == f"y {margin_ref('30')}opinan que"
    assert _applied("20 es el alma", "20") == f"{margin_ref('20')}es el alma"
    assert _applied("padece 35", "35") == f"padece {margin_ref('35')}"


def test_only_a_consistent_style_of_numbers_is_marked():
    def book(numbers, size):
        doc = pymupdf.open()
        for number in numbers:
            page = doc.new_page()
            line = "una linea de texto corriente "
            x = 50 + pymupdf.get_text_length(line, fontsize=14)
            page.insert_text((50, 100), line, fontsize=14)
            page.insert_text((x, 100), number, fontsize=size, color=(1, 0, 0))
            x += pymupdf.get_text_length(number + " ", fontsize=size)
            page.insert_text((x, 100), "y sigue la misma linea", fontsize=14)
        return doc

    fives = [str(5 * n) for n in range(1, 11)]
    with book(fives, 10) as doc:
        assert mark_inline_numbers(doc) == 10
    with book([str(n) for n in range(1, 11)], 10) as doc:  # note numbers
        assert mark_inline_numbers(doc) == 0
    with book(fives[:3], 10) as doc:  # too few to tell
        assert mark_inline_numbers(doc) == 0


def test_spreads_are_cut_to_the_same_bytes_each_time(tmp_path):
    source = tmp_path / "spread.pdf"
    with pymupdf.open() as doc:
        page = doc.new_page(width=800, height=500)
        for y in range(60, 400, 20):
            page.insert_text((40, y), "texto de la izquierda")
            page.insert_text((440, y + 7), "texto de la derecha")
        doc.save(source)
    with pymupdf.open(source) as doc:
        sheets = spreads.judge_book(doc)
    for name in ("a.pdf", "b.pdf"):
        spreads.split(source, tmp_path / name, sheets)
    assert (tmp_path / "a.pdf").read_bytes() == (tmp_path / "b.pdf").read_bytes()
    with auto.prepare(source, tmp_path / "out") as book:
        assert (book.spreads, book.rows) == (1, None)
        with pymupdf.open(book.pdf) as doc:
            assert doc.page_count == 2
    assert not book.pdf.exists()


def test_born_digital_needs_no_ocr(tmp_path, make_pdf):
    path = make_pdf(["Una página nacida digital con su texto."] * 2)
    with auto.prepare(path, tmp_path / "out") as book:
        assert (book.pdf, book.rows, book.spreads) == (path, None, 0)
    assert not list((tmp_path / "out").iterdir())


def test_bibleworks_greek_font_reads_as_unicode():
    assert auto.from_bibleworks("qeo,pneustoj grafh. a`gi,ou dikaiosu,nh|(") == (
        "θεόπνευστος γραφὴ ἁγίου δικαιοσύνῃ,"
    )


def test_vote_leaves_a_word_another_engine_reads_the_same():
    known = {"dice", "levitas"}.__contains__
    counts = Counter(["dice", "levinas"])
    readings = [["dice", "levinas"], ["dice", "levitas"]]
    assert auto.vote_words(["dice Levinas"], readings, known, counts) == (["dice Levinas"], 0)


def test_vote_restores_a_long_words_dropped_last_letter():
    known = {"cualquier", "cualquiera", "de"}.__contains__
    text = "cualquier de " * 4
    counts = Counter(text.split())
    longer = ["cualquiera", "de"] * 4
    out, changed = auto.vote_words([text], [longer, longer], known, counts)
    assert out == ["cualquiera de " * 4] and changed == 4
    one = auto.vote_words([text], [longer, text.split()], known, counts)
    assert one == ([text], 0)


def test_vietnamese_accents_are_plain_acutes():
    rows = [{"blocks": [{"text": "Sốc. — SốC"}, {"label": "image"}]}]
    auto.fix_stacked_accents(rows, "vi")
    assert rows[0]["blocks"][0]["text"] == "Sốc. — SốC"
    auto.fix_stacked_accents(rows, "es")
    assert rows[0]["blocks"][0]["text"] == "Sóc. — SóC"


def test_half_a_greek_word_does_not_replace_it():
    word = "ἀπομνημονευόμενα"
    assert auto.greek_words([word], ["ἀπομνημονευ", "όμενα"]) == ([word], 0)


def test_numbers_of_the_text_are_no_line_counters():
    assert auto._without_counters("Mt 5\n105 texto", [100, 110]) == "Mt 5\ntexto"


def test_vision_lines_become_paragraphs():
    lines = [
        ("Cambios del impero persa y sus muchas deporta-", 1, (0.1, 0.8, 0.8, 0.03)),
        ("ciones comunes.", 1, (0.1, 0.76, 0.2, 0.03)),
        ("En Persia no.", 1, (0.1, 0.72, 0.2, 0.03)),
        ("- Ageo: anima", 1, (0.1, 0.68, 0.3, 0.03)),
        ("CS CamScanner", 1, (0.7, 0.01, 0.2, 0.03)),
    ]
    assert [b["text"] for b in auto.line_blocks(lines, 1000, 1000)] == [
        "Cambios del impero persa y sus muchas deportaciones comunes.",
        "En Persia no.",
        "- Ageo: anima",
    ]
