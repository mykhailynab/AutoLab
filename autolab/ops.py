"""Long operations (server calls, pulls, tests, figures): each reports its state and can be cancelled.

Two lanes. ``local`` runs one operation at a time, in order, because this machine is small; ``net`` runs them side by
side. The website starts operations in the background; the command line runs the same functions in the foreground.
"""

import atexit
import itertools
import os
import signal
import subprocess
import sys
import threading
import time

from . import store

OPS: dict = {}
KEEP = 60
_ids = itertools.count(1)
_slots = {"local": threading.Semaphore(1), "net": threading.Semaphore(6)}
_reg = threading.Lock()


class Cancelled(Exception):
    pass


class Op:
    def __init__(self, kind, label, lane="net", subject=None, command=None, echo=False):
        self.id, self.kind, self.label, self.lane = f"op{next(_ids)}", kind, label, lane
        self.subject, self.command, self.echo = subject, command, echo
        self.state, self.error, self.message = "queued", None, None
        self.created, self.started, self.ended = time.time(), None, None
        self.out, self.proc, self.cancelled = "", None, False

    def view(self):
        return {k: getattr(self, k) for k in ("id", "kind", "label", "lane", "subject", "command", "state", "error",
                                              "message", "created", "started", "ended")} | {"out": self.out[-4000:]}

    def say(self, text):
        self.out += text if text.endswith("\n") else text + "\n"
        self.out = self.out[-40000:]
        if self.echo:
            print(text.rstrip("\n"), flush=True)

    def cancel(self):
        self.cancelled = True
        if self.proc and self.proc.poll() is None:
            try:
                os.killpg(self.proc.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass

    def check(self):
        if self.cancelled:
            raise Cancelled()

    def run(self, cmd, cwd=None, env=None, stdin=None, stdout=None, timeout=None, quiet=False):
        """Run a subprocess that ``cancel`` can end. ``stdin``: text or an open file. Returns its stdout (or None when ``stdout`` is a file)."""
        self.check()
        source = subprocess.DEVNULL if stdin is None else subprocess.PIPE if isinstance(stdin, (str, bytes)) else stdin
        self.proc = subprocess.Popen(cmd, cwd=cwd, env=env, stdin=source,
                                     stdout=stdout or subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
        try:
            out, err = self.proc.communicate(stdin.encode() if isinstance(stdin, str) else stdin if isinstance(stdin, bytes) else None, timeout=timeout)
        except subprocess.TimeoutExpired:
            os.killpg(self.proc.pid, signal.SIGKILL)
            self.proc.communicate()
            raise RuntimeError(f"no answer within {timeout:.0f} s")
        rc = self.proc.returncode
        text = (out or b"").decode(errors="replace") if stdout is None else None
        errt = err.decode(errors="replace")
        if not quiet and (text or errt):
            self.say((text or "") + errt)
        self.check()
        if rc:
            raise RuntimeError((errt.strip() or (text or "").strip())[-1500:] or f"exit code {rc}")
        return text


def execute(op, fn):
    with _slots[op.lane]:
        try:
            op.check()
            op.state, op.started = "running", time.time()
            op.message = fn(op)
            op.state = "done"
        except Cancelled:
            op.state = "cancelled"
        except store.Refused as e:
            op.state, op.error = "refused", str(e)
        except Exception as e:
            op.state, op.error = "failed", str(e) if isinstance(e, RuntimeError) else f"{type(e).__name__}: {e}"
        op.ended = time.time()
    return op


@atexit.register
def finish():
    """A script that ends must not cut off what it started, such as an edit on its way to the server."""
    for o in list(OPS.values()):
        if getattr(o, "thread", None):
            o.thread.join(timeout=300)
            if o.state != "done":
                print(f"{o.label}: {o.state} {o.error or ''}", file=sys.stderr)


def submit(op, fn, background=True):
    """Start ``fn(op)``; an identical operation already waiting or running is returned instead of doubled."""
    with _reg:
        for o in OPS.values():
            if o.state in ("queued", "running") and (o.kind, o.label, o.subject, o.command) == (op.kind, op.label, op.subject, op.command):
                return o
        OPS[op.id] = op
        done = [k for k, o in OPS.items() if o.ended]
        for k in done[:-KEEP]:
            del OPS[k]
    if background:
        op.thread = threading.Thread(target=execute, args=(op, fn), daemon=True)
        op.thread.start()
    else:
        execute(op, fn)
    return op
