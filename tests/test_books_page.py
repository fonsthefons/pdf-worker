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
from test_summarize import example_tree

from pdf_worker import books_page, inbox
from pdf_worker import summarize as summ
from pdf_worker.blocks_file import write_blocks
from pdf_worker.errors import PdfWorkerError
from pdf_worker.output import Metadata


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


# Summarise: d.pdf's work folder holds example_tree's blocks, numbered
# 1 "1 Uno" > 2-4; 5 "2 Dos" > 6 "2.1 D" > 7, 8.
@pytest.fixture
def drafted(folder):
    blocks = folder / inbox.WORK / "d.pdf" / f"d{inbox.BLOCKS}"
    write_blocks(example_tree(), Metadata("El libro", language="es"), blocks)
    return folder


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


def test_old_books_without_blocks_say_how_to_summarise(books):
    with pytest.raises(PdfWorkerError, match="press Rebuild first"):
        books.outline("c.pdf")  # finished, no work folder blocks


class EstimateChat:
    left = 100

    def __init__(self, model=None):
        pass

    def context_words(self):
        return summ.CEILING_WORDS

    def limits(self):
        return [{"provider": "openrouter", "model": "m:free", "context": None, "price": (0, 0)}]

    def requests_left(self):
        return self.left


def test_outline_json_lists_the_parts(books, drafted):
    server = books_page.serve(books, 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        with urllib.request.urlopen(base + "/outline.json?name=d.pdf") as response:
            outline = json.load(response)
        with pytest.raises(urllib.error.HTTPError) as refused:
            urllib.request.urlopen(base + "/outline.json?name=a.pdf")  # not prepared
        assert refused.value.code == 400
    finally:
        server.shutdown()
        server.server_close()
    assert outline["nodes"][:2] == [
        {"number": 1, "title": "1 Uno", "depth": 1, "words": 300, "bold": 0},
        {"number": 2, "title": "1.1 A", "depth": 2, "words": 100, "bold": 0},
    ]
    assert [n["depth"] for n in outline["nodes"]] == [1, 2, 2, 2, 1, 2, 3, 3]
    assert outline["prompt"] == summ.SYSTEM and "brief" in outline["details"]


def test_estimate_for_a_selection(books, drafted, monkeypatch):
    monkeypatch.setattr(summ, "ModelChat", EstimateChat)
    got = books.act("estimate", {"name": "d.pdf", "sections": [6], "level": 1})
    assert got["levels"] == {"0": 2, "1": 2, "2": 2, "3": 4, "all": 4}  # with retries
    assert got["requests"] == 1 and got["cost"] == 0 and got["blocked"] == ""
    assert got["prompt_tokens"] > 0
    monkeypatch.setattr(EstimateChat, "left", 0)
    assert "left today" in books.act("estimate", {"name": "d.pdf"})["blocked"]


def test_summarise_queues_argv_from_the_ticked_parts(books, drafted):
    books.act(
        "summarise",
        {"name": "d.pdf", "sections": [7, 2, 1, 5, 6], "level": "all", "detail": "brief",
         "keep_bold": True, "prompt": "Short; $(rm -rf ~)", "formats": ["md"]},
    )  # fmt: skip
    until(lambda: books.started)
    assert books.started[0].args == [
        "summarize", str(drafted.resolve() / inbox.WORK / "d.pdf"),
        "--section", "1", "--section", "5", "--level", "all", "--detail", "brief",
        "--keep-bold", "--prompt", "Short; $(rm -rf ~)", "--to", "md",
    ]  # fmt: skip


def test_summarise_argv_gives_what_the_cli_typed_by_hand_gives(books, drafted, monkeypatch):
    from types import SimpleNamespace

    from test_summarize import FakeChat

    from pdf_worker.cli import main

    class Chat(FakeChat, EstimateChat):
        client, notes, answered = SimpleNamespace(key="k"), [], {}

        def __init__(self, model=None):
            FakeChat.__init__(self)

    monkeypatch.setattr(summ, "ModelChat", Chat)
    # Part 2 is under part 1: the page sends only 1.
    books.act("summarise", {"name": "d.pdf", "sections": [1, 2], "formats": ["md"]})
    until(lambda: books.started)
    assert main(books.started[0].args) == 0
    page = {p.name: p.read_text() for p in (drafted / inbox.OUTBOX / "d").glob("*.md")}

    work, by_hand = str(drafted / inbox.WORK / "d.pdf"), drafted / "by-hand"
    args = ["summarize", work, "--section", "1", "--section", "2", "--to", "md", "--fresh"]
    assert main([*args, "--out-dir", str(by_hand)]) == 0
    assert page and page == {p.name: p.read_text() for p in by_hand.glob("*.md")}


def test_summarise_refuses_bad_choices(books, drafted):
    good = {"name": "d.pdf", "formats": ["md"]}
    for bad in [
        {"sections": [0]}, {"sections": [9]}, {"sections": ["1"]}, {"sections": [True]},
        {"level": 4}, {"level": "2"}, {"detail": "huge"}, {"ai": "nobody"},
        {"formats": ["exe"]}, {"name": "a.pdf"},
    ]:  # fmt: skip
        with pytest.raises(PdfWorkerError):
            books.act("summarise", good | bad)
    assert not books.jobs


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
