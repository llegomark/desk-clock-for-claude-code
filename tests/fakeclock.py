"""A fake GeekMagic SmallTV-Ultra (firmware Ultra-V9.0.54) for the tests: the HTTP endpoints the clock client uses.

It listens on 127.0.0.1 only, keeps its pictures in memory, logs every request, can inject faults, and records a
violation whenever a client does something the real clock must never see from us: ``/set?clear=image``, deleting or
overwriting a file that isn't ours (``dc-…``), deleting or overwriting the picture being played, or showing a
picture that isn't there.
"""

from __future__ import annotations

import json
import re
import sys
import threading
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlsplit

MODEL = {"m": "SmallTV-Ultra", "v": "Ultra-V9.0.54"}
IMAGE_DIR = "/image/"
OURS = re.compile(r"dc-[0-9a-f]{12}\.gif")  # the only names deskclock may write or delete
REDIRECT_TARGET = "/redirected"


def kb(size: int) -> int:
    """Size in KB as the clock's file list shows it: rounded."""
    return (size + 512) // 1024


class FakeClock:
    def __init__(
        self,
        *,
        total: int = 3_121_152,
        free: int = 1_146_380,
        files: dict[str, bytes] | None = None,
        theme: int | None = 1,
        autoplay: int = 1,
        i_i: int = 5,
        img: str | None = None,
        kb_of: Callable[[int], int] = kb,
    ) -> None:
        self.files: dict[str, bytes] = dict(files or {})
        self.total = total
        # Space taken by the firmware and anything outside /image/: what makes `free` come out as given.
        self._system = total - free - sum(len(d) for d in self.files.values())
        self.theme = theme  # None: /app.json answers 404, as on a brand-new clock
        self.autoplay = autoplay
        self.i_i = i_i
        self.img = img  # path of the picture being played, e.g. "/image/dc-….gif"
        self.kb_of = kb_of  # how the file list turns bytes into KB
        self.log: list[str] = []
        self.violations: list[str] = []
        self.delay = 0.0
        self._lock = threading.Lock()
        self._stopping = threading.Event()
        self._fail = 0
        self._fail_matching = ""
        self._truncate: int | None = None
        self._upload_answer: bytes | None = None  # None: answer an upload with the file list, as the real clock does
        self._redirect = False
        self._garble = False
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.url = ""

    # Fault injection -------------------------------------------------------------------------------------------

    def fail_next(self, count: int = 1, matching: str = "") -> None:
        """The next `count` requests (only those whose log line starts with `matching`) get a 500 and change
        nothing."""
        with self._lock:
            self._fail, self._fail_matching = count, matching

    def answer_uploads_with(self, answer: bytes) -> None:
        """Answer uploads with `answer` instead of the file list."""
        with self._lock:
            self._upload_answer = answer

    def truncate_next_upload(self, keep: int) -> None:
        """The next upload stores only its first `keep` bytes (a short copy) but answers as if all went well."""
        with self._lock:
            self._truncate = keep

    def redirect_next(self) -> None:
        """The next request is carried out as usual, but answered with a 302 to REDIRECT_TARGET."""
        with self._lock:
            self._redirect = True

    def garble_next(self) -> None:
        """The next request is answered 200 with a body that is neither JSON nor the file list."""
        with self._lock:
            self._garble = True

    # Inspection ------------------------------------------------------------------------------------------------

    @property
    def free(self) -> int:
        return self.total - self._system - sum(len(d) for d in self.files.values())

    def count(self, prefix: str) -> int:
        """How many logged requests start with `prefix`, e.g. "GET /filelist"."""
        return sum(1 for line in self.log if line.startswith(prefix))

    def filelist_html(self) -> str:
        rows = "".join(
            f"<tr><td>{i}</td><td><a href='/image/{name}'>{name}</a></td><td>{self.kb_of(len(data))}</td>"
            f"<td><input type='button' class='btndel' onclick=\"deletef('/image/{name}')\" value='Delete'></td>"
            f"<td><input type='button' class='btndel' onclick=\"setgif('/image/{name}')\" value='Set'></td></tr>"
            for i, (name, data) in enumerate(self.files.items(), 1)
        )
        return (
            "<html><head><title>Files</title></head><body><table>"
            "<tr><th>No.</th><th>Name</th><th>Size(KB)</th><th></th><th></th></tr>"
            f"{rows}</table></body></html>"
        )

    # Life cycle ------------------------------------------------------------------------------------------------

    def start(self) -> FakeClock:
        server = _Server(("127.0.0.1", 0), _Handler)
        server.fake = self
        self._server = server
        self.url = f"http://127.0.0.1:{server.server_address[1]}"
        self._thread = threading.Thread(target=server.serve_forever, args=(0.05,), name="fakeclock", daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stopping.set()
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
        if self._thread is not None:
            self._thread.join(timeout=5)

    def __enter__(self) -> FakeClock:
        return self.start()

    def __exit__(self, *exc: object) -> None:
        self.stop()

    # Request handling ------------------------------------------------------------------------------------------

    def handle(self, request: _Handler, method: str) -> None:
        length = int(request.headers.get("Content-Length") or 0)
        body = request.rfile.read(length) if length else b""
        with self._lock:
            line = f"{method} {request.path}"
            self.log.append(line)
            fail = self._fail > 0 and line.startswith(self._fail_matching)
            self._fail -= fail
            redirect, self._redirect = self._redirect, False
            garble, self._garble = self._garble, False
            delay = self.delay
        if delay:
            self._stopping.wait(delay)
        if fail:
            self._answer(request, 500, b"internal error")
            return
        with self._lock:
            status, ctype, payload = self._route(method, request.path, request.headers.get("Content-Type", ""), body)
        if garble:
            status, ctype, payload = 200, "text/html", b"<html>oops"
        if redirect:
            self._answer(request, 302, b"", headers={"Location": REDIRECT_TARGET})
            return
        self._answer(request, status, payload, ctype)

    @staticmethod
    def _answer(
        request: _Handler, status: int, payload: bytes, ctype: str = "text/plain", headers: dict[str, str] | None = None
    ) -> None:
        request.send_response(status)
        request.send_header("Content-Type", ctype)
        request.send_header("Content-Length", str(len(payload)))
        for key, value in (headers or {}).items():
            request.send_header(key, value)
        request.end_headers()
        request.wfile.write(payload)

    def _route(self, method: str, raw_path: str, ctype: str, body: bytes) -> tuple[int, str, bytes]:
        parts = urlsplit(raw_path)
        query = {k: v[0] for k, v in parse_qs(parts.query, keep_blank_values=True).items()}
        path = parts.path
        if method == "POST":
            if path == "/doUpload" and query.get("dir") == IMAGE_DIR:
                return self._upload(ctype, body)
            return 404, "text/plain", b"not found"
        if path == "/v.json":
            return _json(MODEL)
        if path == "/space.json":
            return _json({"total": self.total, "free": self.free})
        if path == "/app.json":
            if self.theme is None:
                return 404, "text/plain", b"not found"
            return _json({"theme": self.theme})
        if path == "/album.json":
            return _json({"autoplay": self.autoplay, "i_i": self.i_i})
        if path == "/filelist" and query.get("dir") == IMAGE_DIR:
            return 200, "text/html", self.filelist_html().encode()
        if path == "/set":
            return self._set(query)
        if path == "/delete":
            return self._delete(query.get("file", ""))
        if path.startswith(IMAGE_DIR) and path[len(IMAGE_DIR) :] in self.files:
            return 200, "image/gif", self.files[path[len(IMAGE_DIR) :]]
        return 404, "text/plain", b"not found"

    def _set(self, query: dict[str, str]) -> tuple[int, str, bytes]:
        if "clear" in query:
            self.violations.append(f"/set?clear={query['clear']}")
            if query["clear"] == "image":
                self.files.clear()  # what the real clock does: the whole album, the owner's photos included
        if "img" in query:
            img = query["img"]
            if not img.startswith(IMAGE_DIR) or img[len(IMAGE_DIR) :] not in self.files:
                self.violations.append(f"showed a missing picture: {img}")
            self.img = img
        for key in ("theme", "i_i", "autoplay"):
            if key in query:
                if not re.fullmatch(r"\d+", query[key]):
                    return 400, "text/plain", b"bad value"
                setattr(self, key, int(query[key]))
        return 200, "text/plain", b"OK"

    def _delete(self, path: str) -> tuple[int, str, bytes]:
        if not path.startswith(IMAGE_DIR):
            return 400, "text/plain", b"bad path"
        name = path[len(IMAGE_DIR) :]
        if not OURS.fullmatch(name):
            self.violations.append(f"deleted a file that isn't ours: {name}")
        if path == self.img:
            self.violations.append(f"deleted the playing picture: {name}")
        if name not in self.files:
            return 404, "text/plain", b"not found"
        del self.files[name]
        return 200, "text/plain", b"OK"

    def _upload(self, ctype: str, body: bytes) -> tuple[int, str, bytes]:
        part = _one_multipart_part(ctype, body)
        if part is None:
            return 400, "text/plain", b"bad upload"
        name, data = part
        if not OURS.fullmatch(name):
            self.violations.append(f"wrote a file that isn't ours: {name}")
        if self.img == IMAGE_DIR + name:
            self.violations.append(f"wrote over the playing picture: {name}")
        self.files.pop(name, None)
        if self._truncate is not None:
            data, self._truncate = data[: self._truncate], None
        data = data[: max(0, self.free)]  # a full flash keeps a short copy
        self.files[name] = data
        if self._upload_answer is not None:
            return 200, "text/plain", self._upload_answer
        return 200, "text/html", self.filelist_html().encode()  # the real clock answers with its file list


def _json(value: dict[str, Any]) -> tuple[int, str, bytes]:
    return 200, "application/json", json.dumps(value, separators=(",", ":")).encode()


def _one_multipart_part(ctype: str, body: bytes) -> tuple[str, bytes] | None:
    """The filename and bytes of the single part named "file" (Content-Type image/gif), or None if the request is
    anything else. Parsed by hand so the bytes come out exactly as sent."""
    match = re.fullmatch(r'multipart/form-data;\s*boundary="?([^";]+)"?', ctype.strip())
    if not match:
        return None
    delim = b"--" + match.group(1).encode()
    end = b"\r\n" + delim + b"--\r\n"
    if not body.startswith(delim + b"\r\n") or not body.endswith(end):
        return None
    inner = body[len(delim) + 2 : -len(end)]
    if b"\r\n" + delim in inner:
        return None  # more than one part
    head, sep, data = inner.partition(b"\r\n\r\n")
    if not sep:
        return None
    headers = {}
    for line in head.decode("utf-8").split("\r\n"):
        key, _, value = line.partition(":")
        headers[key.strip().lower()] = value.strip()
    disposition = re.fullmatch(
        r'form-data;\s*name="file";\s*filename="([^"/]+)"', headers.get("content-disposition", "")
    )
    if not disposition or headers.get("content-type") != "image/gif":
        return None
    return disposition.group(1), data


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    fake: FakeClock

    def handle_error(self, request: Any, client_address: Any) -> None:
        if isinstance(sys.exc_info()[1], ConnectionError):
            return  # a client that timed out and hung up is expected in the tests
        super().handle_error(request, client_address)


class _Handler(BaseHTTPRequestHandler):
    server: _Server

    def do_GET(self) -> None:
        self.server.fake.handle(self, "GET")

    def do_POST(self) -> None:
        self.server.fake.handle(self, "POST")

    def log_message(self, format: str, *args: Any) -> None:
        pass
