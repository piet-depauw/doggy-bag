"""Local web interface: `doggy-bag gui`.

A tiny HTTP server on 127.0.0.1 that serves one page, lets that page browse
folders on this computer, and runs Doggy Bag commands as child processes
while reporting their progress.

Security: it only listens on the loopback interface, every API call needs a
random token that is only printed in the terminal (so other web sites open in
the same browser cannot drive it), and the Host header is checked against
DNS-rebinding.  Only Doggy Bag's own commands can be started.
"""
from __future__ import annotations

import json
import os
import secrets
import string
import subprocess
import sys
import threading
import time
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Optional

from . import __version__
from .common import PROGRESS_ENV, PROGRESS_PREFIX, is_media
from .takeout import ARCHIVE_SUFFIXES

ALLOWED_COMMANDS = {"extract", "exif", "sort", "adopt", "dedupe", "detrash",
                    "reorg", "merge", "report"}
MAX_LINES = 20000
HISTORY = 20
WEB_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")


# --------------------------------------------------------------------------- #
# jobs
# --------------------------------------------------------------------------- #
class Job:
    def __init__(self, jid: int, args: list[str]) -> None:
        self.id = jid
        self.args = args
        self.lines: list[str] = []
        self.dropped = 0                 # lines discarded from the front
        self.state = "running"
        self.rc: Optional[int] = None
        self.progress: Optional[dict] = None
        self.started = time.time()
        self.ended: Optional[float] = None
        self.cancelled = False
        self.lock = threading.Lock()
        env = os.environ.copy()
        env[PROGRESS_ENV] = "1"
        env["PYTHONUNBUFFERED"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        pkg_parent = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        env["PYTHONPATH"] = pkg_parent + os.pathsep + env.get("PYTHONPATH", "")
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "doggy_bag", *args],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
            env=env, text=True, encoding="utf-8", errors="replace", bufsize=1)
        threading.Thread(target=self._pump, daemon=True).start()

    def _pump(self) -> None:
        assert self.proc.stdout is not None
        for raw in self.proc.stdout:
            line = raw.rstrip("\r\n")
            with self.lock:
                if line.startswith(PROGRESS_PREFIX):
                    parts = line[len(PROGRESS_PREFIX):].split(" ", 2)
                    if len(parts) == 3:
                        done, total, label = parts
                        self.progress = {
                            "done": int(done) if done.isdigit() else 0,
                            "total": int(total) if total.isdigit() else None,
                            "label": label,
                        }
                    continue
                self.lines.append(line)
                if len(self.lines) > MAX_LINES:
                    cut = len(self.lines) - MAX_LINES
                    del self.lines[:cut]
                    self.dropped += cut
        rc = self.proc.wait()
        with self.lock:
            self.rc = rc
            self.ended = time.time()
            self.state = ("cancelled" if self.cancelled
                          else "done" if rc == 0 else "failed")

    def cancel(self) -> None:
        with self.lock:
            if self.state != "running":
                return
            self.cancelled = True
        try:
            self.proc.terminate()
        except OSError:
            return

        def _kill_later():
            try:
                self.proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        threading.Thread(target=_kill_later, daemon=True).start()

    def summary(self) -> dict:
        return {"id": self.id, "args": self.args, "state": self.state, "rc": self.rc,
                "started": self.started, "ended": self.ended}

    def snapshot(self, since: int) -> dict:
        with self.lock:
            start = max(since - self.dropped, 0)
            return {**self.summary(), "progress": self.progress,
                    "lines": self.lines[start:], "next": self.dropped + len(self.lines),
                    "now": time.time()}


class JobManager:
    def __init__(self) -> None:
        self.jobs: list[Job] = []
        self.lock = threading.Lock()

    @property
    def current(self) -> Optional[Job]:
        return self.jobs[-1] if self.jobs else None

    def start(self, args: list[str]) -> Job:
        with self.lock:
            cur = self.current
            if cur and cur.state == "running":
                raise RuntimeError("another task is still running")
            job = Job(len(self.jobs) + 1, args)
            self.jobs.append(job)
            del self.jobs[:-HISTORY]
            return job

    def get(self, jid: Optional[int]) -> Optional[Job]:
        if jid is None:
            return self.current
        for j in self.jobs:
            if j.id == jid:
                return j
        return None


# --------------------------------------------------------------------------- #
# folders
# --------------------------------------------------------------------------- #
def places() -> list[dict]:
    out = []
    home = os.path.expanduser("~")

    def add(name, path):
        if os.path.isdir(path) and all(p["path"] != path for p in out):
            out.append({"name": name, "path": path})

    add("Home", home)
    for sub in ("Downloads", "Pictures", "Desktop", "Documents"):
        add(sub, os.path.join(home, sub))
    if os.name == "nt":
        for letter in string.ascii_uppercase:
            add(f"{letter}:", f"{letter}:\\")
    else:
        user = os.path.basename(home)
        for base in (f"/media/{user}", "/media", "/mnt", "/Volumes", f"/run/media/{user}"):
            if os.path.isdir(base):
                try:
                    for d in sorted(os.listdir(base)):
                        p = os.path.join(base, d)
                        if os.path.isdir(p) and not d.startswith(".") and d != user:
                            add(d, p)
                except OSError:
                    pass
        add("Computer", "/")
    return out


def list_dir(path: str) -> dict:
    path = os.path.abspath(os.path.expanduser(path or "~"))
    if not os.path.isdir(path):
        raise FileNotFoundError(f"not a folder: {path}")
    dirs, archives, media, other = [], 0, 0, 0
    with os.scandir(path) as it:
        for e in it:
            if e.name.startswith("."):
                continue
            try:
                if e.is_dir():
                    dirs.append(e.name)
                elif e.is_file():
                    low = e.name.lower()
                    if low.endswith(ARCHIVE_SUFFIXES):
                        archives += 1
                    elif is_media(e.name):
                        media += 1
                    else:
                        other += 1
            except OSError:
                continue
    dirs.sort(key=str.casefold)
    parent = os.path.dirname(path)
    return {"path": path, "parent": parent if parent != path else None, "sep": os.sep,
            "dirs": dirs, "archives": archives, "media": media, "other": other,
            "writable": os.access(path, os.W_OK)}


# --------------------------------------------------------------------------- #
# HTTP
# --------------------------------------------------------------------------- #
class Handler(BaseHTTPRequestHandler):
    server_version = "doggy-bag"
    token = ""
    port = 0
    jobs: JobManager

    def log_message(self, *_a):                 # keep the terminal quiet
        pass

    # -- helpers ---------------------------------------------------------- #
    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; script-src 'self' 'unsafe-inline'; "
                         "style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
                         "connect-src 'self'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, obj) -> None:
        self._send(code, json.dumps(obj).encode(), "application/json; charset=utf-8")

    def _host_ok(self) -> bool:
        host = (self.headers.get("Host") or "").lower()
        return host in (f"127.0.0.1:{self.port}", f"localhost:{self.port}")

    def _token_ok(self) -> bool:
        return secrets.compare_digest(self.headers.get("X-Token", ""), self.token)

    def _body(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        if n > 1 << 20:
            raise ValueError("request too large")
        data = json.loads(self.rfile.read(n) or b"{}")
        if not isinstance(data, dict):
            raise ValueError("expected a JSON object")
        return data

    # -- routes ----------------------------------------------------------- #
    def do_GET(self) -> None:
        if not self._host_ok():
            return self._send(403, b"forbidden", "text/plain")
        url = urllib.parse.urlsplit(self.path)
        q = urllib.parse.parse_qs(url.query)
        if url.path in ("/", "/index.html"):
            if not secrets.compare_digest((q.get("t") or [""])[0], self.token):
                return self._send(403, b"Open the address printed in the terminal "
                                       b"(it contains a one-time key).", "text/plain")
            with open(os.path.join(WEB_DIR, "index.html"), encoding="utf-8") as fh:
                page = fh.read().replace("__TOKEN__", self.token)
            return self._send(200, page.encode(), "text/html; charset=utf-8")
        if not url.path.startswith("/api/"):
            return self._send(404, b"not found", "text/plain")
        if not self._token_ok():
            return self._json(403, {"error": "bad token"})
        try:
            if url.path == "/api/info":
                import shutil
                return self._json(200, {
                    "version": __version__, "home": os.path.expanduser("~"),
                    "sep": os.sep, "places": places(),
                    "exiftool": bool(shutil.which("exiftool")),
                    "python": sys.version.split()[0]})
            if url.path == "/api/ls":
                return self._json(200, list_dir((q.get("path") or ["~"])[0]))
            if url.path == "/api/job":
                jid = (q.get("id") or [None])[0]
                job = self.jobs.get(int(jid) if jid else None)
                since = int((q.get("since") or ["0"])[0])
                return self._json(200, {
                    "job": job.snapshot(since) if job else None,
                    "history": [j.summary() for j in reversed(self.jobs.jobs)]})
        except (OSError, ValueError) as e:
            return self._json(400, {"error": str(e)})
        return self._json(404, {"error": "unknown endpoint"})

    def do_POST(self) -> None:
        if not self._host_ok() or not self._token_ok():
            return self._json(403, {"error": "forbidden"})
        try:
            body = self._body()
            if self.path == "/api/run":
                args = body.get("args")
                if (not isinstance(args, list) or not args
                        or not all(isinstance(a, str) for a in args)
                        or args[0] not in ALLOWED_COMMANDS):
                    return self._json(400, {"error": "invalid command"})
                try:
                    job = self.jobs.start(args)
                except RuntimeError as e:
                    return self._json(409, {"error": str(e)})
                return self._json(200, {"id": job.id})
            if self.path == "/api/cancel":
                job = self.jobs.current
                if job:
                    job.cancel()
                return self._json(200, {"ok": True})
            if self.path == "/api/mkdir":
                path = os.path.abspath(os.path.expanduser(str(body.get("path") or "")))
                os.makedirs(path, exist_ok=True)
                return self._json(200, {"path": path})
        except (OSError, ValueError) as e:
            return self._json(400, {"error": str(e)})
        return self._json(404, {"error": "unknown endpoint"})


def make_server(port: int = 0) -> tuple[ThreadingHTTPServer, str]:
    token = secrets.token_urlsafe(24)
    jobs = JobManager()
    handler = type("BoundHandler", (Handler,), {"token": token, "jobs": jobs})
    httpd = ThreadingHTTPServer(("127.0.0.1", port), handler)
    httpd.daemon_threads = True
    handler.port = httpd.server_address[1]
    return httpd, f"http://127.0.0.1:{handler.port}/?t={token}"


def serve(port: int = 0, open_browser: bool = True) -> int:
    httpd, url = make_server(port)
    print(f"Doggy Bag {__version__} - web interface")
    print(f"  open: {url}")
    print("  keep this window open; press Ctrl+C to stop", flush=True)
    if open_browser:
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        job = httpd.RequestHandlerClass.jobs.current
        if job and job.state == "running":
            print("stopping the running task ...")
            job.cancel()
            try:
                job.proc.wait(timeout=20)
            except subprocess.TimeoutExpired:
                job.proc.kill()
        httpd.server_close()
    return 0
