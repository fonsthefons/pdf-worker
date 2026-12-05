import json
import re
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from pdf_worker import books_page, inbox
from pdf_worker.errors import PdfWorkerError


class FakeChild:
    def __init__(self, args, url=""):
        self.args, self.url, self.lines = args, url, ["working"]
        self.ready, self.release, self.stopped = threading.Event(), threading.Event(), False
        self.ready.set()

    def wait(self):
        self.release.wait(5)
        return 0

    def stop(self):
        self.stopped = True
        self.release.set()


@pytest.fixture
def folder(tmp_path):
    (tmp_path / inbox.INBOX).mkdir()
    for name in ("a.pdf", "b.pdf", "d.pdf"):
        (tmp_path / inbox.INBOX / name).write_bytes(b"%PDF")
    (tmp_path / inbox.WORK / "d.pdf").mkdir(parents=True)
    (tmp_path / inbox.WORK / "d.pdf" / inbox.DRAFT_MARK).touch()
    (tmp_path / inbox.WORK / inbox.CONVERTED).mkdir()
    (tmp_path / inbox.WORK / inbox.CONVERTED / "c.pdf").write_bytes(b"%PDF")
    return tmp_path


@pytest.fixture
def books(folder):
    started = []

    def start(args):
        child = FakeChild(args, "http://127.0.0.1:9999/" if args[0] in books_page.SIDE else "")
        started.append(child)
        return child

    books = books_page.Books(folder, start)
    books.started = started
    yield books
    books.close()


def until(condition):
    deadline = time.time() + 5
    while not condition():
        assert time.time() < deadline, "timed out"
        time.sleep(0.01)


def test_jobs_run_in_order_one_at_a_time(books, folder):
    books.act("prepare", {"names": ["b.pdf", "a.pdf"], "formats": ["epub"], "ai": False})
    books.act("finish", {"name": "d.pdf"})
    until(lambda: len(books.started) == 1)
    time.sleep(0.05)
    assert len(books.started) == 1  # the next waits for the first to end
    first = books.started[0]
    assert first.args == [
        "process", str(folder.resolve() / inbox.INBOX / "b.pdf"), "--to", "epub",
        "--no-sentence-check",
    ]  # fmt: skip
    assert [j["name"] for j in books.jobs_json()["queue"]] == ["b.pdf", "a.pdf", "d.pdf"]
    for count in (2, 3):
        books.started[-1].release.set()
        until(lambda count=count: len(books.started) == count)
    assert books.started[1].args[1].endswith("a.pdf")
    assert books.started[2].args[2:] == ["--finish"]
    books.started[-1].release.set()
    until(lambda: books.jobs_json()["ended"] == 3)
    assert books.jobs_json()["states"]["a.pdf"]["state"] == "done"


def test_bad_names_and_requests_are_refused(books):
    for action, data in [
        ("prepare", {"names": ["../../etc/passwd"], "formats": ["epub"]}),
        ("prepare", {"names": ["d.pdf"], "formats": ["epub"]}),  # a draft, not new
        ("prepare", {"names": ["a.pdf"], "formats": ["exe"]}),
        ("finish", {"name": "a.pdf"}),  # not a draft
        ("kindle", {"name": "/etc/hosts"}),
        ("reveal", {"path": "/etc/hosts"}),
        ("rm", {"name": "a.pdf"}),
    ]:
        with pytest.raises(PdfWorkerError):
            books.act(action, data)
    books.act("settle", {"name": "d.pdf"})
    with pytest.raises(PdfWorkerError, match="already queued"):
        books.act("finish", {"name": "d.pdf"})
    assert len(books.jobs) == 1


def test_reopen_moves_the_book_back(books, folder):
    books.act("reopen", {"name": "c.pdf"})
    assert (folder / inbox.INBOX / "c.pdf").exists()
    assert not (folder / inbox.WORK / inbox.CONVERTED / "c.pdf").exists()
    assert "c.pdf" in [b["name"] for b in books.books()["new"]]


def test_one_side_page_at_a_time_and_finish_stops_it(books):
    assert books.act("review", {"name": "d.pdf"}) == {"url": "http://127.0.0.1:9999/"}
    review = books.started[0]
    assert review.args[0] == "review" and review.args[2:] == ["--port", "0", "--no-browser"]
    books.act("mark", {"name": "d.pdf"})
    assert review.stopped and not books.started[1].stopped
    books.act("finish", {"name": "d.pdf"})
    assert books.started[1].stopped and books.jobs_json()["side"] is None


def test_side_pages_and_reopen_wait_for_the_books_jobs(books, folder):
    books.act("review", {"name": "d.pdf"})
    books.act("settle", {"name": "d.pdf"})  # stops the open page: its decisions would be lost
    assert books.started[0].stopped and books.jobs_json()["side"] is None
    for action in ("review", "mark"):
        with pytest.raises(PdfWorkerError, match="queued or running"):
            books.act(action, {"name": "d.pdf"})
    books.act("kindle", {"name": "c.pdf"})
    with pytest.raises(PdfWorkerError, match="queued or running"):
        books.act("reopen", {"name": "c.pdf"})
    assert (folder / inbox.WORK / inbox.CONVERTED / "c.pdf").exists()


def test_kindle_never_reads_the_original(books, folder, monkeypatch):
    shown = []
    monkeypatch.setattr(books_page.subprocess, "run", lambda args, **kw: shown.append(args))
    books.act("kindle", {"name": "c.pdf"})
    root = folder.resolve()
    assert books.jobs[0]["args"] == [
        "kindle", str(root / inbox.WORK / "c.pdf" / "c.pdf"),
        "-o", str(root / inbox.OUTBOX / "c" / "c.kindle.epub"),
    ]  # fmt: skip
    books.jobs[0]["state"] = "done"
    (root / inbox.OUTBOX / "c").mkdir(parents=True)
    ready = root / inbox.OUTBOX / "c" / "c.epub"
    ready.touch()
    assert books.act("kindle", {"name": "c.pdf"}) == {"shown": str(ready)}
    assert shown == [["open", "-R", str(ready)]] and len(books.jobs) == 1


def test_posts_from_other_origins_and_bad_formats_are_refused(books):
    server = books_page.serve(books, 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]
    try:

        def post(body, **headers):
            request = urllib.request.Request(
                f"http://127.0.0.1:{port}/prepare", data=body, headers=headers
            )
            with pytest.raises(urllib.error.HTTPError) as refused:
                urllib.request.urlopen(request)
            return refused.value.code

        ok = b'{"names": ["a.pdf"], "formats": [%s]}'
        assert post(ok % b'"epub"', Origin="http://evil.example") == 403
        assert post(ok % b'"epub"', Host="evil.example") == 403
        assert post(ok % b'["epub"]', Origin=f"http://127.0.0.1:{port}") == 400
        assert post(ok % b"{}", Origin=f"http://127.0.0.1:{port}") == 400
        assert not books.jobs
    finally:
        server.shutdown()
        server.server_close()


def test_server_serves_the_page_and_the_lists(books):
    server = books_page.serve(books, 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        with urllib.request.urlopen(base + "/") as response:
            assert b"Prepare selected" in response.read()
        with urllib.request.urlopen(base + "/books.json") as response:
            listed = json.load(response)
        assert [b["name"] for b in listed["new"]] == ["a.pdf", "b.pdf"]
        assert [b["name"] for b in listed["drafts"]] == ["d.pdf"]
        assert [b["name"] for b in listed["done"]] == ["c.pdf"]
        post = urllib.request.Request(
            base + "/finish", data=b'{"name": "x.pdf"}', headers={"Origin": base}
        )
        with pytest.raises(urllib.error.HTTPError) as refused:
            urllib.request.urlopen(post)
        assert refused.value.code == 400
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node to parse the script")
def test_page_script_parses(tmp_path):
    """One stray bracket stops the whole script and leaves the page blank."""
    html = (Path(books_page.__file__).parent / "books.html").read_text()
    script = tmp_path / "page.js"
    script.write_text("\n".join(re.findall(r"<script>(.*?)</script>", html, re.S)))
    checked = subprocess.run(["node", "--check", str(script)], capture_output=True, text=True)
    assert checked.returncode == 0, checked.stderr


def test_a_finished_books_open_words_can_be_checked_and_rebuilt(books, folder, monkeypatch):
    shown = []
    monkeypatch.setattr(books_page.subprocess, "run", lambda args, **kw: shown.append(args))
    root = folder.resolve()
    work = root / inbox.WORK / "c.pdf"
    work.mkdir()
    (work / "c.pdf").write_bytes(b"%PDF")
    (work / "report.md").write_text("**Grade B** (final). Open review rows: 1")
    with pytest.raises(PdfWorkerError, match="no draft or finished book"):
        books.act("settle", {"name": "x.pdf"})

    [done] = books.books()["done"]
    assert (done["grade"], done["review_pdf"]) == ("B", str(work / "c.pdf"))
    books.act("settle", {"name": "c.pdf"})
    assert books.jobs[-1]["args"] == ["settle", str(work / "c.pdf")]
    books.jobs[-1]["state"] = "done"
    assert books.act("review", {"name": "c.pdf"})["url"].startswith("http://127.0.0.1")
    assert books.act("reveal", {"path": done["report"]}) == {"shown": done["report"]}
    assert shown == [["open", done["report"]]]

    books.act("rebuild", {"name": "c.pdf"})  # back in the inbox, built as final
    assert (root / inbox.INBOX / "c.pdf").exists()
    assert books.jobs[-1]["args"] == ["process", str(root / inbox.INBOX / "c.pdf"), "--finish"]
    assert books.side is None  # its review page is closed first


def test_done_lists_its_folder_and_opens_it(books, folder, monkeypatch):
    shown = []
    monkeypatch.setattr(books_page.subprocess, "run", lambda args, **kw: shown.append(args))
    mine, other = folder / inbox.OUTBOX / "c", folder / inbox.OUTBOX / "cc"
    mine.mkdir(parents=True)
    other.mkdir()
    for path in (mine / "c.summary-1.md", mine / f"c.summary-1{inbox.BLOCKS}", other / "cc.md"):
        path.touch()
    [done] = books.books()["done"]
    assert done["outputs"] == [str(mine.resolve() / "c.summary-1.md")]
    assert done["folder"] == str(mine.resolve())
    assert books.act("reveal", {"path": done["folder"]}) == {"shown": done["folder"]}
    assert shown == [["open", done["folder"]]]
    with pytest.raises(PdfWorkerError):
        books.act("reveal", {"path": str(other)})  # no book's folder


def test_add_books(books, folder, tmp_path, monkeypatch):
    src = tmp_path / "src"
    src.mkdir()
    for name, data in [("new.pdf", b"n"), ("a.pdf", b"%PDF"), ("c.pdf", b"x"), ("b.pdf", b"other")]:
        (src / name).write_bytes(data)
    picked = [src / n for n in ("new.pdf", "a.pdf", "c.pdf", "b.pdf")]
    monkeypatch.setattr(books_page, "choose", lambda *a, **k: picked)
    reply = books.act("add", {})
    assert reply["added"] == ["new.pdf"]  # a.pdf: same bytes, skipped
    assert len(reply["refused"]) == 2
    assert "already a book named c.pdf: Reopen" in reply["refused"][0]
    assert (folder / inbox.INBOX / "new.pdf").read_bytes() == b"n"
    assert not (folder / inbox.INBOX / "c.pdf").exists()
    monkeypatch.setattr(books_page, "choose", lambda *a, **k: [])
    assert books.act("add", {}) == {"cancelled": True}
