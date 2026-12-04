from toolbox.blocks.file import write_blocks
from toolbox.blocks.types import Heading, Metadata, Paragraph

from pdf_worker.cli import main


def _blocks(tmp_path):
    path = tmp_path / "book.blocks.jsonl"
    write_blocks(
        [Heading("Uno", 1), Paragraph("Hola mundo.")], Metadata("El libro", language="es"), path
    )
    return path


def test_render_writes_each_format_beside_the_file(tmp_path):
    path = _blocks(tmp_path)
    assert main(["render", str(path), "--to", "md,epub"]) == 0
    assert "Hola mundo." in (tmp_path / "book.md").read_text(encoding="utf-8")
    assert (tmp_path / "book.epub").stat().st_size > 0
    assert not list(tmp_path.glob(".*tmp*"))


def test_render_out_dir(tmp_path):
    path = _blocks(tmp_path)
    main(["render", str(path), "--to", "md", "--out-dir", str(tmp_path / "out")])
    assert (tmp_path / "out" / "book.md").exists()


def test_render_unknown_format_is_an_error(tmp_path, capsys):
    assert main(["render", str(_blocks(tmp_path)), "--to", "md,exe"]) == 1
    assert "exe" in capsys.readouterr().err
    assert not (tmp_path / "book.md").exists()  # checked before writing anything
