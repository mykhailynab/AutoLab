"""The website: serves the page and files, answers ``/api/*``, and polls every server once a minute.

Only for this machine. It can start commands, so it binds to 127.0.0.1, refuses requests addressed to another host name,
and accepts changes only with a header that other websites cannot send.
"""

import argparse
import errno
import json
import os
import re
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from . import api, ops, remote, store

HERE = os.path.dirname(os.path.abspath(__file__))
PAGES = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"), "/md.js": ("md.js", "text/javascript"), "/style.css": ("style.css", "text/css")}
TEXT = "md json jsonl txt log csv tsv py sh toml yaml yml ini cfg r jl c h cc cpp hpp rs go java js ts m sql tex".split()
TYPES = {**dict.fromkeys(TEXT, "text/plain"), "mp4": "video/mp4", "png": "image/png", "jpg": "image/jpeg", "pdf": "application/pdf", "svg": "image/svg+xml"}
POLL_S = 60
_dirty = threading.Event()


def servable(path):
    """The real path of a file that the page may show, else None: those of the lab, and of the project's folders that lab.json names."""
    p = os.path.realpath(path)
    for r in [store.ROOT] + [os.path.join(store.project(), x) for x in store.config()["serve"]]:
        r = os.path.realpath(r)
        if p.startswith(r + "/") and not any(x.startswith(".") and x != ".attempts" for x in p[len(r):].split("/")) and not p.startswith(os.path.realpath(store.STATE) + "/"):
            return p
    return None


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def reply(self, code, body=b"", ctype="text/plain", **headers):
        body = body.encode() if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", f"{ctype}; charset=utf-8" if ctype.startswith("text") or "json" in ctype else ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in headers.items():
            self.send_header(k.replace("_", "-"), v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def json(self, obj, code=200):
        self.reply(code, json.dumps(obj, ensure_ascii=False), "application/json")

    def local(self):
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0]
        if host in ("127.0.0.1", "localhost", "[::1]"):
            return True
        self.reply(403, "This site answers only on localhost.")
        return False

    do_HEAD = lambda self: self.do_GET()

    def do_GET(self):
        if not self.local():
            return
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        try:
            if u.path in PAGES:
                f, t = PAGES[u.path]
                return self.reply(200, store.read(f"{HERE}/{f}"), t)
            if u.path == "/api/state":
                s = {**api.state(), "page": int(max(os.path.getmtime(f"{HERE}/{f}") for f, _ in PAGES.values()))}
                tag = f"{hash(json.dumps(s, sort_keys=True)) & (1 << 60) - 1:x}"
                return self.json({"same": tag} if q.get("tag") == tag else {"tag": tag, "now": time.time(), **s})
            if u.path == "/api/log":
                try:
                    return self.json(api.log_of(q["id"], max(0, int(q.get("lines", 300)))))
                except (RuntimeError, ValueError, store.Refused) as e:
                    return self.json({"error": "There is no log yet." if str(e) == "exit code 3" else str(e)})
            if u.path == "/file":
                p = servable(q.get("p", ""))
                return self.file(p) if p and os.path.isfile(p) else self.reply(404, "This file does not exist (any more), or is outside the served folders.")
            self.reply(404, "Not found.")
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:
            traceback.print_exc()
            self.json({"error": f"{type(e).__name__}: {e}"}, 500)

    def do_POST(self):
        if not self.local():
            return
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n)
        if self.headers.get("X-Lab") != "1":
            return self.reply(403, "Missing X-Lab header.")
        try:
            req = json.loads(body)
            if self.path == "/api/cancel":
                o = ops.OPS.get(req["op"])
                if o:
                    o.cancel()
                return self.json({"ok": True})
            r = api.do(req["action"], "human", req.get("args", {}))
            _dirty.set()
            self.json({"ok": True, "op": r.id} if isinstance(r, ops.Op) else {"ok": True, **(r or {})})
        except store.Refused as e:
            self.json({"refused": str(e)}, 409)
        except Exception as e:
            traceback.print_exc()
            self.json({"error": f"{type(e).__name__}: {e}"}, 500)

    def file(self, p):
        """One file, with byte ranges so that videos can seek."""
        size, ctype = os.path.getsize(p), TYPES.get(p.rsplit(".", 1)[-1].lower(), "application/octet-stream")
        m = re.match(r"bytes=(\d*)-(\d*)$", self.headers.get("Range") or "")
        a, b, code = 0, size - 1, 200
        if m and (m.group(1) or m.group(2)):
            a, b = (int(m.group(1)), min(int(m.group(2) or size - 1), size - 1)) if m.group(1) else (max(size - int(m.group(2)), 0), size - 1)
            code = 206
            if a > b:
                return self.reply(416, "", Content_Range=f"bytes */{size}")
        self.send_response(code)
        self.send_header("Content-Type", f"{ctype}; charset=utf-8" if ctype == "text/plain" else ctype)
        self.send_header("Content-Length", str(max(b - a + 1, 0)))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Content-Type-Options", "nosniff")
        if ctype == "image/svg+xml":  # an svg opened on its own could run scripts
            self.send_header("Content-Security-Policy", "sandbox")
        if code == 206:
            self.send_header("Content-Range", f"bytes {a}-{b}/{size}")
        self.end_headers()
        if self.command == "HEAD":
            return
        with open(p, "rb") as f:
            f.seek(a)
            left = b - a + 1
            while left > 0 and (chunk := f.read(min(1 << 20, left))):
                self.wfile.write(chunk)
                left -= len(chunk)


class Turn:
    """Of all open sites (one per machine, say), one does the automatic pulls: the one named in ``state/auto_site.json``. Another takes
    over when that entry has not changed for 3 minutes (own clock; the machines' may differ)."""
    path = f"{store.STATE}/auto_site.json"

    def __init__(self):
        self.seen, self.since = None, 0.0

    def mine(self):
        with store.locked():
            now = store.load(self.path, None)
            if now != self.seen:
                self.seen, self.since = now, time.monotonic()
            if now and now["site"] != store.ME and time.monotonic() - self.since < 3 * POLL_S:
                return False
            self.seen, self.since = {"site": store.ME, "beat": (now or {}).get("beat", 0) + 1}, time.monotonic()
            store.dump(self.path, self.seen)
            return True


def poll(srv):
    """Ask one server for its state once a minute, in a thread of its own, so that one that does not answer does not hold up the others."""
    while True:
        try:
            srv = store.find_server(srv["name"])
        except store.Refused:   # removed
            return POLLED.discard(srv["name"])
        if not srv["paused"] and time.time() - (remote.cached(srv["name"])["tried_at"] or 0) > POLL_S - 5:
            ops.execute(ops.Op("server", "poll"), lambda op: remote.call(op, srv, {"op": "state"}) and None)
        time.sleep(POLL_S if not srv["paused"] else 5)


POLLED = set()


def background():
    """Keep one polling thread per server; start automatic pulls that are due; commit edits when they pause."""
    last_pull, last_look, turn = {}, 0.0, Turn()
    ctx = api.Ctx("human", True)
    while True:
        time.sleep(3)
        try:
            if _dirty.is_set():
                _dirty.clear()
                store.commit("edits on the website")
            for x in store.servers():
                if x["name"] not in POLLED:
                    POLLED.add(x["name"])
                    threading.Thread(target=poll, args=(x,), daemon=True).start()
            if time.time() - last_look < 15:
                continue
            last_look = time.time()
            if not turn.mine():
                continue
            views, up = {i["id"]: i for i in api.item_views()}, {x["name"] for x in store.servers() if not x["paused"] and not remote.cached(x["name"])["error"]}
            for d in store.proposal_dirs():
                for td in store.task_dirs(d):
                    t = store.load(f"{td}/task.json")
                    its = [views[i] for i in t["items"] if i in views and views[i]["on"] in up]
                    due = time.time() - last_pull.get(t["id"], 0) > 60 * t["pull_every_min"]
                    new = any(i["untested"] for i in its)   # of this computer: here already, only the tests have to follow
                    if t.get("auto_pull"):
                        new = new or any(i["unpulled"] for i in its) or (due and any(i["state"] in ("running", "stopped") for i in its))
                    if new and time.time() - last_pull.get(t["id"], 0) > POLL_S:
                        last_pull[t["id"]] = time.time()
                        api.pull_results(ctx, task=t["id"])
        except Exception:
            traceback.print_exc()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--port", type=int, default=store.config()["port"])
    a = ap.parse_args(argv)
    store.config()   # says what is wrong in lab.json before anything starts
    for port in range(a.port, a.port + 20):
        try:
            srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
            break
        except OSError as e:
            if e.errno != errno.EADDRINUSE:
                raise
    srv.daemon_threads = True
    threading.Thread(target=background, daemon=True).start()
    print(f"http://localhost:{port}   (Ctrl+C ends it; jobs keep running)", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
