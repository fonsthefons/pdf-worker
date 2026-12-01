"""The Books page (``pdf-worker books``): a folder's books by stage (new, drafts, done) on
a local page. Prepare, Finish, AI fix words and Send to Kindle are queued and run one at a
time as ``pdf-worker`` children; Check words / Teach layout start a draft's review / mark
page as a side child (one at a time). Requests name books, never paths: every name is
looked up in ``inbox.books``."""

import contextlib
import json
import os
import re
import signal
import subprocess
import sys
import threading
from collections import deque
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs

import ai_client

from pdf_worker import convert, inbox
from pdf_worker import summarize as summ
from pdf_worker.errors import PdfWorkerError

PAGE = Path(__file__).with_name("books.html")
TAIL = 40  # output lines kept per child
KINDLE = ".kindle.epub"  # Send to Kindle's output in the book's file_outbox folder
_URL_RE = re.compile(r"http://127\.0\.0\.1:\d+/")
SIDE = ("review", "mark")  # Check words / Teach layout: a page of their own, not queued


class Child:
    """``pdf-worker ARGS`` in its own process group with stdin closed: the last lines of
    its output and the first local URL it prints (``ready`` is set then, or when it ends)."""

    def __init__(self, args: list[str]):
        self.lines: deque[str] = deque(maxlen=TAIL)
        self.url = ""
        self.ready = threading.Event()
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "pdf_worker", *args],
            start_new_session=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
            env={**os.environ, "PYTHONUNBUFFERED": "1"},
        )
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        for line in self.proc.stdout:  # universal newlines: a \r progress update is a line
            self.lines.append(line.rstrip())
            if not self.url and (found := _URL_RE.search(line)):
                self.url = found[0]
                self.ready.set()
        self.proc.wait()
        self.ready.set()

    def wait(self) -> int:
        return self.proc.wait()

    def stop(self):
        if self.proc.poll() is None:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(self.proc.pid, signal.SIGTERM)


class Books:
    """The books of ``root`` and the jobs run on them. ``start(args)`` starts a child
    (``Child``; tests pass a fake)."""

    def __init__(self, root: str | Path, start: Callable[[list[str]], Child] = Child):
        self.root, self.start = Path(root).resolve(), start
        inbox.tidy_outbox(self.root)  # earlier runs' loose files into their book's folder
        self.jobs: list[dict] = []  # this session's jobs: action, name, args, state, child
        self.side: dict | None = None  # the open review/mark page: action, name, child
        self.ended = 0  # jobs ended; the page reloads the lists when it changes
        self.changed = threading.Condition()
        threading.Thread(target=self._work, daemon=True).start()

    def books(self) -> dict:
        found = inbox.books(self.root)  # a done book's outputs: all its folder holds
        return found | {
            "folder": str(self.root),
            "formats": list(inbox.FORMATS),
            "default_formats": list(inbox.DEFAULT_FORMATS),
        }

    def jobs_json(self) -> dict:
        with self.changed:
            started = [j for j in self.jobs if j["child"]]
            last = started[-1] if started else None
            side = self.side
            return {
                "queue": [_public(j) for j in self.jobs if j["state"] in ("queued", "running")],
                "output": last and _public(last) | {"lines": list(last["child"].lines)},
                "states": {j["name"]: _public(j) for j in self.jobs},  # the latest per book
                "ended": self.ended,
                "side": side
                and {"action": side["action"], "name": side["name"], "url": side["child"].url},
            }

    def outline(self, name) -> dict:
        """A drafted or finished book's outline and the Summarise view's choices; asks no
        model."""
        outline = self._outline(name)[1]
        return {
            "nodes": [
                {
                    "number": n.number,
                    "title": n.title,
                    "depth": n.depth,
                    "words": n.words,
                    "bold": len(n.bold),
                }
                for n in outline.nodes()
            ],
            "details": list(summ.DETAIL),
            "ais": ai_client.choices(),
            "formats": list(convert.FORMATS),
            "default_formats": ["pdf", "md"],
            "prompt": summ.SYSTEM,
        }

    def estimate(self, data: dict) -> dict:
        """What ``summarize --check`` would say of the chosen summary: requests per level,
        then requests, tokens, cost and why it can't be sent ("" if it can)."""
        blocks, outline, nodes, level, opts, ai, prompt = self._summary(data)
        cache = _cache(blocks)
        nodes = nodes or summ.select(outline, [])
        depth = max((n.depth for n in outline.nodes()), default=0)
        reply = {
            "levels": {
                str(k): summ.estimate(outline, nodes, k, cache, **opts)
                for k in [*range(depth + 1), "all"]
            }
        }
        try:
            chat = summ.RouteChat(ai) if ai else summ.ModelChat()
            found = summ.check(
                outline, nodes, level, chat, cache,
                prompt=None if prompt == summ.SYSTEM else prompt, **opts,
            )  # fmt: skip
            limits, left = chat.limits(), chat.requests_left()
        except (PdfWorkerError, ai_client.AIClientError) as exc:  # no key, no model up
            return reply | {"blocked": str(exc)}
        return reply | {
            "requests": found.requests,
            "prompt_tokens": found.prompt_tokens,
            "answer_tokens": found.answer_tokens,
            "biggest": found.biggest,
            "cost": found.cost(limits),
            "blocked": found.blocked(limits, left),
        }

    def act(self, action: str, data: dict) -> dict:
        """Do a POSTed action; PdfWorkerError for a bad request."""
        if action == "estimate":
            return self.estimate(data)
        if action == "summarise":
            blocks, outline, nodes, level, opts, ai, prompt = self._summary(data)
            formats = _formats(data.get("formats"), convert.FORMATS)
            args = ["summarize", str(self.root / inbox.WORK / data["name"])]
            for node in nodes:
                args += ["--section", str(node.number)]
            args += ["--level", str(level), "--detail", opts["detail"]]
            if ai:
                args += ["--ai", ai]
            if opts["keep_bold"]:
                args.append("--keep-bold")
            if prompt != summ.SYSTEM:
                args += ["--prompt", prompt]  # one argv item: never through a shell
            return self._queue([(action, data["name"], [*args, "--to", ",".join(formats)])])
        listed = inbox.books(self.root)

        def book(stage: str, name) -> dict:
            for item in listed[stage]:
                if item["name"] == name:
                    return item
            raise PdfWorkerError(f"no book named {name!r} in {stage}")

        def reviewable(name) -> str:
            """A draft's, or a finished book's with its work folder kept, PDF to review."""
            found = [i for i in listed["drafts"] + listed["done"] if i["name"] == name]
            if not found or not found[0].get("review_pdf"):
                raise PdfWorkerError(f"no draft or finished book named {name!r} to review")
            return found[0]["review_pdf"]

        if action == "prepare":
            names = data.get("names") or []
            if not isinstance(names, list) or not names:
                raise PdfWorkerError("no books chosen")
            formats = _formats(data.get("formats"), inbox.FORMATS)
            check = "--sentence-check" if data.get("ai", True) else "--no-sentence-check"
            for name in names:
                book("new", name)
            return self._queue(
                [
                    (action, n, ["process", self._inbox(n), "--to", ",".join(formats), check])
                    for n in names
                ]
            )
        name = data.get("name")
        if action == "finish":
            book("drafts", name)
            self._stop_side(name)
            return self._queue([(action, name, ["process", self._inbox(name), "--finish"])])
        if action == "settle":
            pdf = reviewable(name)
            self._stop_side(name)  # its decisions would be lost under the AI's edits
            return self._queue([(action, name, ["settle", pdf])])
        if action == "rebuild":  # a finished book, again with its decisions
            book("done", name)
            with self.changed:
                if self._busy(name):
                    raise PdfWorkerError(f"{name} has a job queued or running")
                self._stop_side(name)
                inbox.reopen(self.root, name)
            return self._queue([(action, name, ["process", self._inbox(name), "--finish"])])
        if action == "kindle":
            done = book("done", name)
            stem, folder = inbox._stem(Path(done["original"])), Path(done["folder"])
            ready = folder / f"{stem}.epub"
            if ready.exists():  # already Kindle-ready: nothing to convert
                subprocess.run(["open", "-R", str(ready)], check=False)
                return {"shown": str(ready)}
            pdf = self.root / inbox.WORK / name / f"{stem}.pdf"  # never the raw original
            output = folder / (stem + KINDLE)
            return self._queue([(action, name, ["kindle", str(pdf), "-o", str(output)])])
        if action == "reopen":
            book("done", name)
            with self.changed:
                if self._busy(name):
                    raise PdfWorkerError(f"{name} has a job queued or running")
                inbox.reopen(self.root, name)
            return {"reopened": name}
        if action in SIDE:
            return {"url": self._open_side(action, name, reviewable(name))}
        if action == "reveal":
            path, found = data.get("path"), self.books()
            books = found["done"] + found["drafts"]
            folders = {item["folder"] for item in books}
            if path and path in folders | {item.get("report") for item in books}:
                if path in folders:  # a draft's folder may not exist yet
                    Path(path).mkdir(parents=True, exist_ok=True)
                subprocess.run(["open", path], check=False)
                return {"shown": path}
            if path not in {o for item in found["done"] for o in item["outputs"]}:
                raise PdfWorkerError("not an output of a finished book")
            subprocess.run(["open", "-R", path], check=False)
            return {"shown": path}
        raise PdfWorkerError(f"unknown action {action!r}")

    def close(self):
        """Stop the running job and the side page; drop the queue."""
        with self.changed:
            for job in self.jobs:
                if job["state"] == "queued":
                    job["state"] = "dropped"
                elif job["state"] == "running":
                    job["child"].stop()
            if self.side:
                self.side["child"].stop()
                self.side = None

    def _inbox(self, name: str) -> str:
        return str(self.root / inbox.INBOX / name)

    def _outline(self, name) -> tuple[Path, summ.Outline]:
        listed = inbox.books(self.root)
        if name not in [b["name"] for b in listed["drafts"] + listed["done"]]:
            raise PdfWorkerError(f"no draft or finished book named {name!r}")
        folder = self.root / inbox.WORK / name
        if not list(folder.glob(f"*{inbox.BLOCKS}")):  # books made before 2026-11-23 kept none
            raise PdfWorkerError(
                f"{name} was made before summaries were possible: press Rebuild first "
                "(your word decisions are kept)."
            )
        blocks = summ.find_blocks(folder)
        return blocks, summ.load_outline(blocks)

    def _summary(self, data: dict) -> tuple:
        """The Summarise view's choices, checked against the book's outline: (blocks file,
        outline, chosen parts without those under another chosen one, level, options, AI,
        prompt)."""
        blocks, outline = self._outline(data.get("name"))
        nodes = outline.nodes()
        sections = data.get("sections") or []
        if not isinstance(sections, list) or not all(
            type(s) is int and 1 <= s <= len(nodes) for s in sections
        ):
            raise PdfWorkerError(f"sections must be part numbers from 1 to {len(nodes)}")
        depth = max((n.depth for n in nodes), default=0)
        level = data.get("level", 0)
        if level != "all" and not (type(level) is int and 0 <= level <= depth):
            raise PdfWorkerError(f"level must be 0 to {depth} or 'all'")
        detail = data.get("detail", "normal")
        if detail not in summ.DETAIL:
            raise PdfWorkerError(f"length must be one of {', '.join(summ.DETAIL)}")
        ai = data.get("ai") or None
        if ai is not None and ai not in ai_client.choices():
            raise PdfWorkerError(f"unknown AI {ai!r}")
        prompt = data.get("prompt") or summ.SYSTEM
        if not isinstance(prompt, str):
            raise PdfWorkerError("the instructions must be text")
        ticked = set(sections)
        chosen = [nodes[s - 1] for s in sorted(ticked)]
        chosen = [n for n in chosen if not _ancestors(n) & ticked]
        opts = {"lang": None, "detail": detail, "keep_bold": data.get("keep_bold") is True}
        return blocks, outline, chosen, level, opts, ai, prompt

    def _queue(self, jobs: list[tuple[str, str, list[str]]]) -> dict:
        with self.changed:
            busy = {j["name"] for j in self.jobs if j["state"] in ("queued", "running")}
            if taken := sorted(busy & {name for _, name, _ in jobs}):
                raise PdfWorkerError(f"already queued: {', '.join(taken)}")
            for action, name, args in jobs:
                self.jobs.append(
                    {"action": action, "name": name, "args": args, "state": "queued", "child": None}
                )
            self.changed.notify_all()
        return {"queued": [name for _, name, _ in jobs]}

    def _work(self):
        while True:
            with self.changed:
                while not (waiting := [j for j in self.jobs if j["state"] == "queued"]):
                    self.changed.wait()
                job = waiting[0]
                try:
                    job["child"] = self.start(job["args"])
                    job["state"] = "running"
                except OSError:
                    job["state"] = "failed"
                    self.ended += 1
                    continue
            code = job["child"].wait()
            with self.changed:
                job["state"] = "done" if code == 0 else "failed"
                self.ended += 1

    def _busy(self, name: str) -> bool:
        with self.changed:
            return any(j["name"] == name and j["state"] in ("queued", "running") for j in self.jobs)

    def _stop_side(self, name: str):
        with self.changed:
            if self.side and self.side["name"] == name:
                self.side["child"].stop()
                self.side = None

    def _open_side(self, action: str, name: str, pdf: str) -> str:
        with self.changed:
            if self._busy(name):  # a job is changing the files the page would decide on
                raise PdfWorkerError(f"{name} has a job queued or running")
            if self.side:
                self.side["child"].stop()
            child = self.start([action, pdf, "--port", "0", "--no-browser"])
            self.side = {"action": action, "name": name, "child": child}
        child.ready.wait()
        if not child.url:
            lines = list(child.lines)
            raise PdfWorkerError(lines[-1] if lines else f"{action} stopped without a page")
        return child.url


def _formats(formats, allowed) -> list[str]:
    if not (
        isinstance(formats, list)
        and formats
        and all(isinstance(f, str) and f in allowed for f in formats)
    ):
        raise PdfWorkerError(f"formats must be some of {', '.join(allowed)}")
    return formats


def _ancestors(node: summ.Node) -> set[int]:
    numbers = set()
    while node.parent is not None:
        node = node.parent
        numbers.add(node.number)
    return numbers


def _cache(blocks: Path) -> Path:
    """The summaries cache ``summarize`` keeps beside the blocks file."""
    return blocks.with_name(blocks.name[: -len(inbox.BLOCKS)] + ".summaries.json")


def _public(job: dict) -> dict:
    return {"action": job["action"], "name": job["name"], "state": job["state"]}


def serve(books: Books, port: int = 0) -> ThreadingHTTPServer:
    """A server on 127.0.0.1 (``port`` 0: a free one) for the Books page. Call
    ``serve_forever()`` on it."""
    page = PAGE.read_bytes()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            path, _, query = self.path.partition("?")
            if path in ("/", "/index.html"):
                self._reply(page, "text/html; charset=utf-8")
            elif path == "/books.json":
                self._json(books.books())
            elif path == "/jobs.json":
                self._json(books.jobs_json())
            elif path == "/outline.json":
                try:
                    self._json(books.outline(parse_qs(query).get("name", [""])[0]))
                except PdfWorkerError as exc:
                    self._json({"error": str(exc)}, 400)
            else:
                self.send_error(404)

        def do_POST(self):
            # A web page in another tab could POST here: only our own page may.
            hosts = {
                f"127.0.0.1:{self.server.server_address[1]}",
                f"localhost:{self.server.server_address[1]}",
            }
            origin = self.headers.get("Origin")
            if self.headers.get("Host") not in hosts or (
                origin is not None and origin not in {f"http://{h}" for h in hosts}
            ):
                self.send_error(403)
                return
            size = int(self.headers.get("Content-Length") or 0)
            if not 0 < size < 1_000_000:
                self.send_error(400)
                return
            try:
                data = json.loads(self.rfile.read(size).decode("utf-8"))
                if not isinstance(data, dict):
                    raise ValueError("not a JSON object")
                self._json(books.act(self.path.strip("/"), data))
            except (ValueError, PdfWorkerError) as exc:  # JSONDecodeError is a ValueError
                self._json({"error": str(exc)}, 400)
            except OSError as exc:
                self._json({"error": str(exc)}, 500)

        def _json(self, data, status: int = 200):
            body = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self._reply(body, "application/json", status)

        def _reply(self, body: bytes, kind: str, status: int = 200):
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)
