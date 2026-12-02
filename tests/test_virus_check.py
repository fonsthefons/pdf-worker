from toolbox.security.virus_check import virus_check

from pdf_worker.cli import main


def test_cli_exit_code_flags_malware(monkeypatch, tmp_path, capsys):
    path = tmp_path / "book.pdf"
    path.write_bytes(b"y")
    monkeypatch.setenv(virus_check.KEY_VARIABLE, "key")
    answer = {"data": {"attributes": {"last_analysis_stats": {"malicious": 2}}}}
    monkeypatch.setattr(virus_check, "_request", lambda *a, **k: answer)

    assert main(["virus-check", str(path)]) == 2
    assert "MALICIOUS" in capsys.readouterr().out
