from dataclasses import replace

from toolbox.blocks.inline import margin_ref, page_mark, plain, styled
from toolbox.blocks.types import Heading, Note, Paragraph

from pdf_worker.fixes import Fix, Review, default_fixes_path, read_fixes, write_fixes
from pdf_worker.review import open_rows


def _book():
    return [
        Heading("Timeo", 1),
        Paragraph(
            page_mark(26, "27") + "Dijo ipodrias Herder y Būtzow. " + margin_ref("21a") + "Sí."
        ),
        Paragraph(margin_ref("~21b") + "Sócrates habló pero calló[^c9-2] luego."),
        Paragraph(page_mark(27, "28") + "Otra " + margin_ref("21e") + "Būtzow vez."),
        Note("c3-6", "Una nota."),
    ]


def _run(fixes, blocks=None, language="es"):
    review = Review(fixes, language)
    out = list(review.apply(blocks or _book()))
    return out, review.finish(), review


def test_a_reference_with_a_stand_in_note_is_one_with_no_note():
    blocks = [
        Paragraph(page_mark(0, "1") + "Una frase[^o1-3] sin su nota."),
        Note("o1-3", "no footnote content found"),
        Note("o1-1", "no footnote content found"),  # its reference went with a page number
    ]
    _, _, review = _run([], blocks)
    rows = {(f.kind, f.find) for f in review.fixes}
    assert ("ref-no-note", "o1-3") in rows
    assert not {f.find for f in review.fixes if f.kind == "note-no-ref"}


def test_flags_suspicious_items():
    _, added, review = _run([])
    rows = {(f.kind, f.find, f.page) for f in review.fixes}
    assert ("spelling", "ipodrias", "27") in rows
    assert ("chars", "Būtzow", "27") in rows
    assert ("note-no-ref", "c3-6", "28") in rows
    assert ("ref-no-note", "c9-2", "27") in rows
    assert ("margin-est", "~21b", "27") in rows
    assert ("margin-missing", "21c..21d", "27") in rows
    assert added["chars"] == 1  # Būtzow twice: one row
    assert next(f for f in review.fixes if f.find == "Būtzow").context.startswith("×2 ")


def test_transliterated_greeks_long_e_and_o_are_no_odd_letters():
    _, _, review = _run([], [Paragraph(page_mark(0, "1") + "Su daímōn, diakosmḗseōs y Būtzow.")])
    assert {f.find for f in review.fixes if f.kind == "chars"} == {"Būtzow"}


def test_applies_actions():
    fixes = [
        Fix("1", "27", "spelling", "ipodrias", action="replace", value="¿podrías"),
        Fix("2", "*", "chars", "Būtzow", action="replace", value="Bützow"),
        Fix("3", "28", "note-no-ref", "c3-6", action="attach", value="Otra"),
        Fix("4", "27", "ref-no-note", "c9-2", action="drop"),
        Fix("5", "27", "margin-est", "~21b", action="move", value="pero"),
        Fix("6", "27", "margin-missing", "21c..21d", action="add", value='"21c before luego"'),
        Fix("7", "27", "spelling", "Sócrates", action="ignore"),
    ]
    out, added, review = _run(fixes)
    text = " ".join(plain(b.text) for b in out)
    assert "¿podrías" in text and "Būtzow" not in text and text.count("Bützow") == 2
    assert "Otra[^c3-6]" in out[3].text
    assert "[^c9-2]" not in out[2].text
    assert out[2].text.startswith("Sócrates habló " + margin_ref("21b") + "pero")
    assert margin_ref("21c") + "luego" in out[2].text
    assert [f.status for f in review.fixes[:7]] == ["applied"] * 7
    new = {(f.kind, f.find) for f in review.fixes[7:]}
    assert {("spelling", "ipodrias"), ("spelling", "Sócrates"), ("chars", "Būtzow")}.isdisjoint(new)
    assert {"note-no-ref", "ref-no-note", "margin-est"}.isdisjoint(added)
    assert ("margin-missing", "21d") in new


def test_replace_spans_a_split_word():
    blocks = [Paragraph(page_mark(0, "1") + "Más que def niciones de diccionario.")]
    fix = Fix("1", "1", "spelling", "def niciones", action="replace", value="definiciones")
    out, _, review = _run([fix], blocks)
    assert "Más que definiciones de diccionario." in plain(out[0].text)
    assert review.fixes[0].status == "applied"
    # A margin reference or note mark between the halves stays, before the word.
    text = "Más que def " + margin_ref("21a") + "niciones[^3] de nada."
    out, _, review = _run([fix], [Paragraph(page_mark(0, "1") + text)])
    assert (
        out[0].text
        == page_mark(0, "1") + "Más que " + margin_ref("21a") + "definiciones[^3] de nada."
    )
    assert review.fixes[0].status == "applied"
    # Split by a page break: the row is on the page before (or after) the break.
    text = page_mark(0, "1") + "Más que def " + page_mark(1, "2") + "niciones de nada."
    out, _, review = _run([fix], [Paragraph(text)])
    assert (
        out[0].text == page_mark(0, "1") + "Más que " + page_mark(1, "2") + "definiciones de nada."
    )
    assert review.fixes[0].status == "applied"


def test_replace_in_italics():
    text = (
        page_mark(0, "1")
        + "la "
        + styled("Enciclopedt·a", italic=True)
        + " de "
        + styled("Pu", italic=True)
        + " sible."
    )
    fixes = [
        Fix("1", "1", "spelling", "Enciclopedt·a", action="replace", value="Enciclopedia"),
        Fix("2", "1", "spelling", "Pu sible", action="replace", value="Posible"),
    ]
    out, _, review = _run(fixes, [Paragraph(text)])
    assert styled("Enciclopedia", italic=True) in out[0].text
    assert plain(out[0].text) == "la Enciclopedia de Posible."
    assert [f.status for f in review.fixes[:2]] == ["applied", "applied"]


def test_rebuild_keeps_user_rows_and_marks_stale(tmp_path):
    path = default_fixes_path(tmp_path / "book.ocr.pdf")
    assert path.name == "book.fixes.tsv"
    _, _, review = _run([])
    typo = next(f for f in review.fixes if f.find == "ipodrias")
    typo.action, typo.value = "replace", "podrías"
    review.fixes.append(Fix("99", "27", "spelling", "gone", action="replace", value="x"))
    write_fixes(path, review.fixes)
    before = read_fixes(path)

    out, added, review = _run(read_fixes(path))
    write_fixes(path, review.fixes)

    assert "podrías" in out[1].text
    assert [(f.id, f.action) for f in read_fixes(path)] == [(f.id, f.action) for f in before]
    by_find = {f.find: f for f in review.fixes}
    assert by_find["ipodrias"].status == "applied"
    assert by_find["gone"].status == "stale"
    assert by_find["Būtzow"].status == ""  # still flagged, waiting for an action
    assert added == {}


def test_ambiguous_find_changes_only_the_first():
    blocks = [Paragraph(page_mark(0, "1") + "teh cat and teh dog")]
    out, _, review = _run([Fix("1", "1", "spelling", "teh", action="replace", value="the")], blocks)
    assert plain(out[0].text) == "the cat and teh dog"
    assert review.fixes[0].status == "ambiguous"


def test_a_decided_row_for_several_occurrences_covers_them_all():
    """Ratzinger: a "×2" word kept (by settle's model) on p. 39 came back open on p. 40."""
    blocks = [
        Paragraph(page_mark(0, "39") + "Las raíces preisraelitas y el ipodrias del nombre."),
        Paragraph(page_mark(1, "40") + "Contactos preisraelitas y otro ipodrias aquí."),
    ]
    _, _, first = _run([], blocks)
    rows = {f.find: f for f in first.fixes if f.kind == "spelling"}
    assert rows["preisraelitas"].context.startswith("×2 ")  # one row for both pages
    kept = replace(rows["preisraelitas"], action="ignore", type="auto: sentence")
    fixed = replace(rows["ipodrias"], action="replace", value="¿podrías")

    out, added, second = _run([kept, fixed], blocks)

    assert "spelling" not in added  # neither word comes back, on any page
    assert plain(out[1].text) == "Contactos preisraelitas y otro ¿podrías aquí."
    assert [f.status for f in second.fixes] == ["applied", "applied"]  # not "ambiguous"


def test_spelling_knows_inflections_and_long_foreign_words():
    text = (
        "Si pudiésemos explicaras diciéndoselo: no ban sido, he abandoned becho. "
        "Basarlo, evitarle, basándoselo; averiguemos. Weltanschauung, pensiero, veritas, "
        "connaissance. Rehúye la inherencia, correctísima y riquísimos; considerémoslo."
    )
    _, _, review = _run([], [Paragraph(page_mark(0, "1") + text)])
    assert {f.find for f in review.fixes if f.kind == "spelling"} == {"ban", "becho", "averiguemos"}


def test_joins_words_split_at_line_breaks():
    text = (
        "la inmor-talidad y place-res e invo- "
        + margin_ref("108d")
        + "car por ciones al "
        + page_mark(1, "2")
        + "gún; cosa-en-sí, físico-químico, sino que, Jean-Jacques, acallar á Don, confies en."
    )
    out, _, _ = _run([], [Paragraph(page_mark(0, "1") + text)])
    # "place-res": two words, so maybe the author's hyphen (lines are joined before this).
    assert out[0].text == page_mark(0, "1") + (
        "la inmortalidad y place-res e "
        + margin_ref("108d")
        + "invocar porciones "
        + page_mark(1, "2")
        + "algún; cosa-en-sí, físico-químico, sino que, Jean-Jacques, acallar á Don, confies en."
    )
    # A fragment before a longer part, both words joined known.
    out, _, _ = _run([], [Paragraph(page_mark(0, "1") + "lo deter minado y su conoci miento")])
    assert plain(out[0].text) == "lo determinado y su conocimiento"


def test_spelling_rows_say_the_likely_error_reliable_first():
    text = "Zqxwrt dijo Eutifrón: si pudieramos, Pusible, Bcrvir. Una nota[^c1-1] en Būtzow."
    _, _, review = _run([], [Paragraph(page_mark(0, "1") + text)])
    rows = [(f.kind, f.type, f.find, f.value) for f in review.fixes]
    assert rows[:2] == [("chars", "", "Būtzow", ""), ("ref-no-note", "", "c1-1", "")]
    # Eutifrón isn't flagged: Wikipedia knows it.
    assert rows[2:] == [
        ("spelling", "accent", "pudieramos", "pudiéramos"),
        ("spelling", "swap", "Bcrvir", "Hervir"),
        ("spelling", "name", "Zqxwrt", ""),
        ("spelling", "name: Posible?", "Pusible", ""),
    ]
    assert not any(f.action for f in review.fixes)


def test_no_rows_for_all_caps_or_names_the_book_repeats():
    text = (
        "Según MEZCLADO y SCHŌNEBAUM, Zqxwrt y Zqxwrt; Bohatec, Bohatec, Bohatec y Bohatcc. "
        "Pudieramos. Pudieramos."
    )
    _, _, review = _run([], [Paragraph(page_mark(0, "1") + text)])
    rows = {(f.kind, f.find): f.type for f in review.fixes}
    assert rows == {("spelling", "Bohatcc"): "name: Bohatec?", ("spelling", "Pudieramos"): "accent"}


def test_no_rows_for_words_in_italics_unless_scanned():
    # Born-digital italics set apart foreign words and titles; in a scan they are misread
    # like the rest, so their words keep their rows.
    text = f"Según {styled('Zqxwrt philosophie', italic=True)} y Pudieramos."
    blocks = [Paragraph(page_mark(0, "1") + text)]
    for scanned, rows in ((False, ["Pudieramos"]), (True, ["Pudieramos", "Zqxwrt"])):
        review = Review([], "es", italics=scanned)
        list(review.apply(blocks))
        review.finish()
        assert sorted(f.find for f in review.fixes) == rows


def test_a_transliteration_after_its_greek_word_is_no_spelling_row():
    text = "Del griego σῶμα, sôma, y ἀλήθεια (alétheia, zqxwrt) y Pudieramos."
    _, _, review = _run([], [Paragraph(page_mark(0, "1") + text)])
    assert sorted(f.find for f in review.fixes) == ["Pudieramos", "zqxwrt"]  # one word only
    # Only spelling flags: a name after the comma keeps its row, a split word is joined.
    text = "Su λόγος, Pudieramos, y ἀθανασία (inmor-talidad)."
    blocks, _, review = _run([], [Paragraph(page_mark(0, "1") + text)])
    assert [f.find for f in review.fixes] == ["Pudieramos", "inmor-talidad"]
    assert "ἀθανασία (inmortalidad)" in blocks[0].text
    _, _, review = _run([], [Paragraph(page_mark(0, "1") + "Dijo sôma y zqxwrt.")])
    assert sorted(f.find for f in review.fixes) == ["sôma", "zqxwrt"]


def test_unsure_greek_gets_a_row_with_the_other_reading():
    review = Review([], "es", spelling=False)
    review.flag("greek-unsure", "12", "καλός", "kalos")
    review.finish()
    (row,) = review.fixes
    assert (row.page, row.kind, row.find, row.value, row.action) == (
        "12",
        "greek-unsure",
        "καλός",
        "kalos",
        "",
    )


def test_split_and_learned_words_are_fixed_without_review(tmp_path):
    from toolbox.text import check

    check.record(check.Flag("spelling", 0, 8, "albedrio", "albedrío", "", ""), True, "book", "es")
    text = "la inmor-talidad del libre albedrio."
    review = Review([], "es", source="book")
    out = list(review.apply([Paragraph(page_mark(0, "1") + text)]))
    added = review.finish()
    assert plain(out[0].text) == "la inmortalidad del libre albedrío."
    rows = [(f.type, f.find, f.action, f.value, f.status) for f in review.fixes]
    assert rows == [
        ("auto: split", "inmor-talidad", "replace", "inmortalidad", "applied"),
        ("auto: learned", "albedrio", "replace", "albedrío", "applied"),
    ]
    assert added == {"auto: split": 1, "auto: learned": 1}
    # Rebuilt, the check makes the same fixes first: the rows stay applied, not stale.
    review = Review(review.fixes, "es", source="book")
    list(review.apply([Paragraph(page_mark(0, "1") + text)]))
    review.finish()
    assert [f.status for f in review.fixes] == ["applied", "applied"]
    # Set to ignore, an automatic fix is undone and never comes back.
    for fix in review.fixes:
        fix.action = "ignore"
    review = Review(review.fixes, "es", source="book")
    out = list(review.apply([Paragraph(page_mark(0, "1") + text)]))
    review.finish()
    assert plain(out[0].text) == text


def test_sentence_check_settles_spelling_flags(monkeypatch):
    from toolbox.text import check

    calls = []

    def fake_settle(text, flags, language):
        calls.append([f.find for f in flags])
        verdicts = {"pudieramos": ("change", "pudiéramos"), "Zqxwrt": ("keep", "")}
        return [(f, *verdicts.get(f.find, ("open", ""))) for f in flags]

    monkeypatch.setattr(check, "settle", fake_settle)
    text = "Zqxwrt dijo: si pudieramos, Pusible."
    blocks = [Paragraph(page_mark(0, "1") + text)]

    review = Review([], "es", sentence_check=True)
    out = list(review.apply(blocks))
    review.finish()

    assert plain(out[0].text) == "Zqxwrt dijo: si pudiéramos, Pusible."
    assert len(calls) == 1
    rows = {f.find: (f.type, f.action, f.value, f.status) for f in review.fixes}
    assert rows == {
        "pudieramos": ("auto: sentence", "replace", "pudiéramos", "applied"),
        "Zqxwrt": ("auto: sentence", "ignore", "", "applied"),
        "Pusible": ("name: Posible?", "", "", ""),
    }
    assert [f.find for f in open_rows(review.fixes)] == ["Pusible"]


def _fake_settle(monkeypatch, calls):
    """A word after "bien" is kept, after "mal" corrected to "pudiéramos", else open."""
    from toolbox.text import check

    def settle(text, flags, language):
        calls.append([f.find for f in flags])
        assert all(text[f.start : f.end] == f.find for f in flags)
        out = []
        for f in flags:
            before = text[max(0, f.start - 6) : f.start]
            verdict = ("keep", "") if "bien" in before else ("open", "")
            out.append((f, *(("change", "pudiéramos") if "mal" in before else verdict)))
        return out

    monkeypatch.setattr(check, "settle", settle)


def test_sentence_check_asks_once_per_build_and_reuses_its_rows(monkeypatch):
    calls = []
    _fake_settle(monkeypatch, calls)
    blocks = [
        Paragraph(page_mark(0, "1") + "Dijo mal pudieramos."),
        Paragraph("Dijo bien Zqxwrt."),
        Paragraph(page_mark(1, "2") + "Dijo Zqxwrt otra vez."),
    ]
    review = Review([], "es", sentence_check=True)
    out = [plain(b.text) for b in review.apply(blocks)]
    review.finish()
    assert len(calls) == 1  # one request for the three blocks
    assert out[0] == "Dijo mal pudiéramos."
    rows = {(f.find, f.page): (f.type, f.action) for f in review.fixes}
    assert rows[("pudieramos", "1")] == ("auto: sentence", "replace")
    assert rows[("Zqxwrt", "1")] == ("auto: sentence", "ignore")
    assert rows[("Zqxwrt", "2")][1] == ""  # open: the keep on page 1 is its own

    # The next build (another format): the rows say what was settled; only the open
    # word is asked again, and it still holds.
    calls.clear()
    again = Review(review.fixes, "es", sentence_check=True)
    assert [plain(b.text) for b in again.apply(blocks)] == out
    again.finish()
    assert calls == [["Zqxwrt"]]
    assert [(f.find, f.page) for f in open_rows(again.fixes)] == [("Zqxwrt", "2")]
    statuses = {(f.find, f.page): f.status for f in again.fixes}
    assert statuses == {
        ("pudieramos", "1"): "applied",
        ("Zqxwrt", "1"): "applied",
        ("Zqxwrt", "2"): "",
    }


def test_sentence_check_leaves_decided_rows_alone(monkeypatch):
    calls = []
    _fake_settle(monkeypatch, calls)
    blocks = [Paragraph(page_mark(0, "1") + "Dijo mal pudieramos y mal Zqxwrt.")]
    fixes = [
        Fix("1", "1", "spelling", "pudieramos", action="replace", value="pudiésemos"),
        Fix("2", "1", "spelling", "Zqxwrt", action="replace", value="Zar", type="auto: sentence"),
    ]
    review = Review(fixes, "es", sentence_check=True)
    out = list(review.apply(blocks))
    review.finish()
    assert calls == []  # the user's row and the edited model row win
    assert plain(out[0].text) == "Dijo mal pudiésemos y mal Zar."
    assert [f.status for f in review.fixes] == ["applied", "applied"]


def test_sentence_check_occurrences_that_disagree_stay_open(monkeypatch):
    calls = []
    _fake_settle(monkeypatch, calls)
    text = "Dijo mal pudieramos, y bien pudieramos."
    review = Review([], "es", sentence_check=True)
    out = list(review.apply([Paragraph(page_mark(0, "1") + text)]))
    review.finish()
    assert plain(out[0].text) == text
    assert [(f.find, f.action) for f in review.fixes] == [("pudieramos", "")]


def test_no_sentence_check_unless_asked(monkeypatch):
    from toolbox.text import check

    def settle(*args, **kwargs):
        raise AssertionError("no model call without the flag")

    monkeypatch.setattr(check, "settle", settle)
    _, _, review = _run([], [Paragraph(page_mark(0, "1") + "Dijo pudieramos, Pusible.")])
    assert not any(f.type.startswith("auto") for f in review.fixes)


def test_decided_word_rows_are_recorded_once():
    from toolbox.text import check

    fixes = [
        Fix("1", "1", "spelling", "becho", "×2 un becho", "replace", "hecho"),
        Fix("2", "1", "spelling", "Zqxwrt", action="ignore"),
        Fix("3", "1", "note-no-ref", "4", action="drop"),  # not a word
        Fix(
            "4",
            "1",
            "spelling",
            "fil ósofos",
            action="replace",
            value="filósofos",
            type="auto: split",
        ),
    ]
    for _ in range(2):  # a second build records nothing new
        review = Review(fixes, "es", source="book")
        list(review.apply([Paragraph(page_mark(0, "1") + "un becho y Zqxwrt")]))
        review.finish()
    decisions = check.Decisions("es")
    assert dict(decisions.history) == {
        "becho": {("book", "hecho"): 1},
        "Zqxwrt": {("book", "Zqxwrt"): 1},
    }
    assert "Zqxwrt" in decisions.kept


def test_spelling_only_in_the_body():
    blocks = [
        Heading("Capítulo", 1),
        Paragraph(page_mark(0, "1") + "Texto becho."),
        Note("1", "Nota cfecto, ВоHATEC."),
        Paragraph("Letra pequeña dcdicaban.", small=True),
        Heading("Bibliografía", 1),
        Heading("Ediciones", 2),
        Paragraph("Philologie Būtzow."),
        Heading("Diálogo", 1),
        Paragraph("Otra vez mendaba."),
        Paragraph("MAIGRON, L., Le roman historique, París, 1898, $ Būtzow."),
        Paragraph("Gesammelte kleinere Schriften, 6 vols., Halle, 1775."),
        # Works by author under a title that is only a paragraph ("BIBLIOGRAFÍA Cap 2").
        Paragraph("E.  GILSON: L'esprit de la philosophie; J. MARITAIN: Los dcdicaban."),
        Paragraph("ARISTÓTELES : Met., VI, 1; SANTO TOMÁS: Sum. dcdicaban."),
    ]
    _, _, review = _run([], blocks)
    assert {f.find for f in review.fixes if f.kind == "spelling"} == {"becho", "mendaba"}
    # Odd letters are flagged in notes, not in bibliographies or entry-like paragraphs.
    assert {f.find for f in review.fixes if f.kind == "chars"} == {"ВоHATEC"}


def test_bibliography_subheadings_of_the_same_level_stay_in_it():
    blocks = [
        Heading("BREVE BIBLIOGRAFIA", 2),
        Heading("Obras generales", 2),
        Paragraph(page_mark(0, "1") + "BECKER, C. L., The Heavenly City mendaba, 1932."),
        Heading("Capítulos I-II: La Ilustración", 2),
        Paragraph("1. BAYLE"),
        Heading("Estudios", 2),
        Paragraph("Dictionnaire dcdicaban, 2 vols., Rotterdam, 1695-7; 4 vols., 1730."),
        Heading("Capítulo IX", 2),
        Paragraph("Texto becho."),
    ]
    _, _, review = _run([], blocks)
    assert {f.find for f in review.fixes if f.kind == "spelling"} == {"becho"}


def test_bibliography_with_entries_straight_under_it_ends_at_its_level():
    # Diálogos: "BIBLIOGRAFÍA" then the next dialogue, both level 2.
    blocks = [
        Heading("BIBLIOGRAFÍA", 2),
        Paragraph(page_mark(0, "1") + "Philologie mendaba."),
        Heading("TIMEO", 2),
        Paragraph("Texto becho."),
    ]
    _, _, review = _run([], blocks)
    assert {f.find for f in review.fixes if f.kind == "spelling"} == {"becho"}


def test_a_year_and_commas_alone_is_not_an_entry():
    blocks = [
        Paragraph(page_mark(0, "1") + "Kant, que escribió en 1770, becho, dijo, al fin."),
    ]
    _, _, review = _run([], blocks)
    assert {f.find for f in review.fixes if f.kind == "spelling"} == {"becho"}


def test_no_spelling_check_when_turned_off():
    review = Review([], "es", spelling=False)
    list(review.apply(_book()))
    added = review.finish()
    assert "spelling" not in added and added["chars"]


def test_convert_checks_spelling_in_born_digital_text_too(make_pdf, tmp_path):
    from pdf_worker import convert

    pdf = make_pdf(["Un hombre becho de piedra, dijo el pastor del pueblo."])
    convert.convert_pdf(pdf, tmp_path / "out.txt", "txt", language="es")
    rows = read_fixes(default_fixes_path(pdf))
    assert [(f.find, f.type, f.value) for f in rows if f.kind == "spelling"] == [
        ("becho", "swap", "hecho")
    ]


def test_no_spelling_check_for_other_languages():
    _, added, _ = _run([], language="la")
    assert "spelling" not in added and "chars" not in added  # macrons are Latin
