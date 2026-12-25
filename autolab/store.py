"""Files behind the experiment site, and the rules for changing them.

Layout (the folder that holds ``lab.py``): ``proposals/<slug>/`` holds ``proposal.json``, ``SPEC.md``, ``NOTES.md`` (what humans write for themselves), ``NOTES_FOR_AGENTS.md`` and the study documents;
``proposals/<slug>/tasks/<T..>/`` holds ``task.json``, ``TASK_NOTES.md`` (human notes on the task and its hypotheses), ``ABSTRACT.md``,
``README.md`` and the figures; ``queue/items.json`` defines every queue item once; ``servers.json`` (not in git) the connections to servers. ``lab.json`` holds
the project's settings, edited by hand. ``state/`` (not in git) holds locks, the change log, each agent's reading position and the last fetched state of each server.

Rules, applied to every write through :mod:`api`:

* an agent's write is refused while a human edits that field, or keeps agents out of the whole scope (a proposal id, or ``queue``);
* an agent's write is refused until it has read every change others made in that scope since it last read it;
* human-only fields refuse agents;
* a managed file changed without the API is reported (``tampered``) until a human accepts or reverts it.
"""

import contextlib
import fcntl
import hashlib
import json
import os
import re
import socket
import subprocess
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # the folder that holds lab.py
PROPOSALS, RUNS, STATE = f"{ROOT}/proposals", f"{ROOT}/runs", f"{ROOT}/state"
COMMON, ITEMS, SERVERS = f"{ROOT}/common", f"{ROOT}/queue/items.json", f"{ROOT}/servers.json"
ITEM_NOTES = f"{ROOT}/queue/notes.json"  # item name -> {"notes": str, "agent_notes": str}, written by humans
LOCK_IDLE_S = 30 * 60
MAX_COMMIT_MB = 5        # larger files are data, not text or code; they stay out of git
ME = f"{socket.gethostname().split('.')[0]}-{os.getpid()}"  # this program, among those of every machine that has this folder open
DOCS = ("PROGRESS.md", "GAPS.md", "ABSTRACT.md", "IMPLEMENTATION.md", "LOG.md")
STATUSES = ("DRAFT", "ACTIVE", "PAUSED", "CONCLUDED")
VERDICTS = ("open", "confirmed", "inconclusive", "refuted")


class Refused(Exception):
    """The request was understood and turned down; the message is shown to whoever made it."""


# ------------------------------------------------------------------------------------------------------ files

def read(path, default=""):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except FileNotFoundError:
        return default


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.tmp{ME}"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


def load(path, default=None):
    s = read(path, None)
    return default if s is None else json.loads(s)


def dump(path, obj):
    write(path, json.dumps(obj, indent=1, ensure_ascii=False) + "\n")


CONFIG = {
    "title": "Experiments",          # heading of the page
    "project": "..",                 # the project's folder, from the lab's folder: $PROJECT in tests and figures
    "port": 8765,                    # of the website
    "serve": [],                     # folders of the project whose files the page may show, from the project's folder, e.g. ["plots", "docs"]
    "smoke_rules": [],               # [pattern, replacement] pairs that make a command short, e.g. ["--steps \\d+", "--steps 2"]
    "pull_exclude": ["*.pt", "*.pth", "*.ckpt", "*.safetensors", "checkpoints", "*.log", "videos", "__pycache__"],   # stays on the server
}


def config():
    """Settings of this project: ``lab.json`` over the defaults."""
    mine = load(f"{ROOT}/lab.json", {})
    unknown = set(mine) - set(CONFIG)
    if unknown:
        raise Refused(f"lab.json has unknown settings: {', '.join(sorted(unknown))}. Known: {', '.join(CONFIG)}.")
    return {**CONFIG, **mine}


def project():
    return os.path.normpath(os.path.join(ROOT, config()["project"]))


_held = {"n": 0, "fd": None}


OWNER, OWNER_LOST_S = f"{STATE}/lock.owner", 90


def _own():
    """Create the owner file, waiting for another machine's. One left behind by a program that died is removed: at once if it was
    of this machine (whose ``flock`` we hold), else after ``OWNER_LOST_S`` without a change (own clock; the machines' may differ)."""
    seen, since = None, 0.0
    while True:
        try:
            fd = os.open(OWNER, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, ME.encode())
            os.close(fd)
            return
        except FileExistsError:
            who = read(OWNER)
        if who != seen:
            seen, since = who, time.monotonic()
        if (who and who.rsplit("-", 1)[0] == ME.rsplit("-", 1)[0]) or time.monotonic() - since > OWNER_LOST_S:
            with contextlib.suppress(FileNotFoundError):
                os.remove(OWNER)
            seen = None
            continue
        time.sleep(0.02)


@contextlib.contextmanager
def locked():
    """Exclusive across processes (website and command line); re-entrant within one thread of one process.

    ``flock`` orders the programs of one machine. It does not reach from a container to its host, which share this folder, so the
    holder also creates ``state/lock.owner``, which only one machine can do."""
    with _thread_lock:
        if _held["n"] == 0:
            os.makedirs(STATE, exist_ok=True)
            _held["fd"] = open(f"{STATE}/lock", "w")
            fcntl.flock(_held["fd"], fcntl.LOCK_EX)
            try:
                _own()
            except BaseException:
                _held["fd"].close()
                raise
        _held["n"] += 1
        try:
            yield
        finally:
            _held["n"] -= 1
            if _held["n"] == 0:
                with contextlib.suppress(FileNotFoundError):
                    if read(OWNER) == ME:
                        os.remove(OWNER)
                _held["fd"].close()


import threading  # noqa: E402

_thread_lock = threading.RLock()


# --------------------------------------------------------------------------------- managed files and tampering

def digest(path):
    return hashlib.sha256(read(path).encode()).hexdigest()[:16]


def managed_files():
    out = [ITEMS, ITEM_NOTES, SERVERS]
    for d in proposal_dirs():
        out += [f"{d}/proposal.json", f"{d}/SPEC.md", f"{d}/NOTES.md", f"{d}/NOTES_FOR_AGENTS.md"]
        for t in task_dirs(d):
            out += [f"{t}/task.json", f"{t}/TASK_NOTES.md"]
    return [p for p in out if os.path.exists(p)]


def save_managed(path, text):
    """Write a file the API owns: remember its hash and a copy to revert to."""
    write(path, text)
    seal(path)


def seal(path):
    rel = os.path.relpath(path, ROOT)
    h = load(f"{STATE}/hashes.json", {})
    h[rel] = digest(path)
    dump(f"{STATE}/hashes.json", h)
    write(f"{STATE}/backup/{rel}", read(path))


def unseal(path):
    h = load(f"{STATE}/hashes.json", {})
    h.pop(os.path.relpath(path, ROOT), None)
    dump(f"{STATE}/hashes.json", h)


def tampered():
    """Managed files whose content is not what the API last wrote: [{path, kind}]."""
    h = load(f"{STATE}/hashes.json", {})
    out = []
    for p in managed_files():
        rel = os.path.relpath(p, ROOT)
        if rel not in h:
            out.append({"path": rel, "kind": "new file"})
        elif h[rel] != digest(p):
            out.append({"path": rel, "kind": "changed"})
    out += [{"path": r, "kind": "missing"} for r in h if not os.path.exists(f"{ROOT}/{r}")]
    return out


def first_start():
    """A lab that has never run here (a fresh copy or clone, without ``state/``): what is there counts as accepted."""
    if not os.path.exists(f"{STATE}/hashes.json"):
        with locked():
            dump(f"{STATE}/hashes.json", {})
            for p in managed_files():
                seal(p)


def scope_of(rel):
    """Scope a managed file belongs to: a proposal id or ``queue``."""
    m = re.match(r"proposals/([^/]+)/", rel)
    if not m:
        return "queue"
    try:
        return (load(f"{PROPOSALS}/{m.group(1)}/proposal.json") or {}).get("id", m.group(1))
    except ValueError:
        return m.group(1)


# -------------------------------------------------------------------------------------- proposals, tasks, items

def proposal_dirs():
    if not os.path.isdir(PROPOSALS):
        return []
    return sorted(f"{PROPOSALS}/{d}" for d in os.listdir(PROPOSALS) if os.path.exists(f"{PROPOSALS}/{d}/proposal.json"))


def task_dirs(pdir):
    t = f"{pdir}/tasks"
    return sorted(f"{t}/{d}" for d in os.listdir(t) if os.path.exists(f"{t}/{d}/task.json")) if os.path.isdir(t) else []


def find_proposal(pid):
    for d in proposal_dirs():
        if load(f"{d}/proposal.json")["id"] == pid:
            return d
    raise Refused(f"There is no proposal {pid}.")


def find_task(tid):
    """``P2.T3`` -> its folder."""
    pid = tid.split(".")[0]
    for t in task_dirs(find_proposal(pid)):
        if load(f"{t}/task.json")["id"] == tid:
            return t
    raise Refused(f"There is no task {tid}.")


def doc_path(kind, id, tdir=None):
    """The Markdown file that documents a queue item, a test command or a figure, table or video (``kind``: item, test, artifact)."""
    if kind == "item":
        return f"{ROOT}/queue/docs/{id}.md"
    name = id if kind == "test" else re.sub(r"[^a-z0-9]+", "_", id.lower()).strip("_")[:80] or "untitled"
    return f"{tdir}/docs/{kind}s/{name}.md"


def human(tdir):
    """TASK_NOTES.md -> {"abstract": str, "notes": {"H1": str}, "agents": {"": str, "H1": str}}. ``agents``: notes for agents, "" is the task's."""
    out = {"abstract": "", "notes": {}, "agents": {}}
    for m in re.finditer(r"^## (Notes?)( for agents)?(?: (H\d+))?[ \t]*\n(.*?)(?=^## Notes?(?: for agents)?(?: H\d+)?[ \t]*$|\Z)", read(f"{tdir}/TASK_NOTES.md"), re.M | re.S):
        if m.group(2):
            out["agents"][m.group(3) or ""] = m.group(4).strip()
        elif m.group(3):
            out["notes"][m.group(3)] = m.group(4).strip()
        else:
            out["abstract"] = m.group(4).strip()
    return out


def human_text(h):
    s = "<!-- Written by humans only, on the site or here. Agents must not edit this file. -->\n## Notes\n" + h["abstract"].strip() + "\n"
    for k, v in sorted(h["notes"].items()):
        if v.strip():
            s += f"\n## Note {k}\n{v.strip()}\n"
    for k, v in sorted(h.get("agents", {}).items()):
        if v.strip():
            s += f"\n## {'Note for agents ' + k if k else 'Notes for agents'}\n{v.strip()}\n"
    return s


def items():
    return load(ITEMS, {"items": []})["items"]


def save_items(its):
    """One item per line, so a git diff shows exactly the items that changed."""
    save_managed(ITEMS, '{"items": [\n' + ",\n".join(json.dumps(i, ensure_ascii=False) for i in its) + "\n]}\n")


def find_item(its, ref):
    for i in its:
        if ref in (i["id"], i["name"]):
            return i
    raise Refused(f"There is no queue item {ref}.")


# ------------------------------------------------------------------------------------------------------ servers

NEW_SERVER = {"name": "", "type": "ssh", "host": "", "port": None, "identity": "", "dir": "", "setup": "", "gpus": "", "slots": 1,
              "disk_limit_gb": None, "auto_sync": False, "paused": False, "note": ""}


def servers(removed=False):
    """The connections, in the order they were added. A removed one is kept, marked, so that its results keep their history."""
    return [{**NEW_SERVER, **s} for s in load(SERVERS, {}).get("servers", []) if removed or not s.get("removed")]


def find_server(name):
    for s in servers():
        if s["name"] == name:
            return s
    raise Refused(f"There is no server {name}." if name else "No server has been set up yet. A human adds one on the website: Servers, at the top right.")


def default_server():
    """Where items run that name no server."""
    names = [s["name"] for s in servers()]
    d = load(SERVERS, {}).get("default")
    return d if d in names else names[0] if names else ""


def server_of(item):
    return item.get("server") or default_server()


# ---------------------------------------------------------------------------------- edit mode and unread changes

def locks():
    """What humans hold: scopes (``P2``, ``queue``; the "Keep agents out" button) and single fields (``P2.T10/H2/text``; an open editor)."""
    d = load(f"{STATE}/locks.json", {})
    live = {k: v for k, v in d.items() if time.time() - v["active"] < LOCK_IDLE_S}
    return live


def set_lock(scope, on):
    d = locks()
    if on:
        d[scope] = {"since": d.get(scope, {}).get("since", time.time()), "active": time.time()}
    else:
        d.pop(scope, None)
    dump(f"{STATE}/locks.json", d)


def events(scope=None, after=0):
    out = []
    for line in read(f"{STATE}/events.jsonl").splitlines():
        e = json.loads(line)
        if e["n"] > after and (scope is None or e["scope"] == scope):
            out.append(e)
    return out


def record(who, scope, what, old=None, new=None, private=False):
    """Note a change. ``private``: a human's own notes; agents are neither shown the text nor asked to read it."""
    if private:
        old = new = None
    n = load(f"{STATE}/counter.json", 0) + 1
    dump(f"{STATE}/counter.json", n)
    clip = lambda v: v if v is None or len(str(v)) < 1500 else str(v)[:1500] + " …"
    with open(f"{STATE}/events.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps({"n": n, "t": time.time(), "who": who, "scope": scope, "what": what, "old": clip(old),
                            "new": clip(new), **({"private": True} if private else {})}, ensure_ascii=False) + "\n")


def unread(who, scope):
    seen = load(f"{STATE}/cursors.json", {}).get(who, {}).get(scope, 0)
    return [e for e in events(scope, seen) if e["who"] != who and not e.get("private")]


def mark_read(who, scope):
    c = load(f"{STATE}/cursors.json", {})
    c.setdefault(who, {})[scope] = load(f"{STATE}/counter.json", 0)
    dump(f"{STATE}/cursors.json", c)


# ------------------------------------------------------------------------- telling the agent what a human changed
# ``lab.py watch`` wakes the agent. It writes state/watcher.json: {alive, reported, more, sent}: every event up to ``reported`` and those in ``more``
# have been told; ``sent``: note -> when it was told last. The page writes state/notify.json: {send: {thread: its changes up to this event at once}, until: {thread: not before}}.

NOTIFY_S = 180           # quiet time after the last change of the same note


def thread(e):
    """Changes that wait together: those of one note or one other field, or all of the queue. Each thread has its own countdown."""
    return note_target(e) or ("queue" if e["scope"] == "queue" else e["what"])


def notify():
    """The changes by humans that the agent has not been told, and when it will be: {pending: [events], due: {thread: time}, sent: {note: time}, ...}.
    A time is None while a human keeps agents out of a whole scope."""
    w, n = load(f"{STATE}/watcher.json", {}), load(f"{STATE}/notify.json", {})
    new = [e for e in events(None, w.get("reported", 0)) if e["who"] == "human" and not e.get("private") and (e["new"] is not None or e["scope"] == "queue")]
    last = {thread(e): e for e in new}
    gone = {t for t, e in last.items() if (note_target(e) and not str(e["new"]).strip()) or e["what"].endswith(" title")}   # a removed note or a new title needs no answer: it wakes nobody (``lab.py read`` shows it)
    pending = [e for e in new if thread(e) not in gone and e["n"] not in w.get("more", [])]
    until, send, kept, due = *(n[k] if isinstance(n.get(k), dict) else {} for k in ("until", "send")), any("/" not in k for k in locks()), {}
    for e in pending:
        t = thread(e)
        due[t] = 0 if last[t]["n"] <= send.get(t, 0) else None if kept else max(last[t]["t"] + NOTIFY_S, until.get(t, 0))
    return {"pending": pending, "due": due, "sent": {t: at for t, at in w.get("sent", {}).items() if t not in gone}, "listening": time.time() - w.get("alive", 0) < 90}


def told(said):
    """Note that the agent has been told these events; returns what to keep in watcher.json."""
    w, now_ = load(f"{STATE}/watcher.json", {}), time.time()
    done = set(w.get("more", [])) | {e["n"] for e in said}
    left = [e["n"] for e in notify()["pending"] if e["n"] not in done]
    upto = max(min(left) - 1 if left else max(done, default=0), w.get("reported", 0))
    sent = {t: at for t, at in w.get("sent", {}).items() if now_ - at < 3600}
    return {"reported": upto, "more": sorted(n for n in done if n > upto), "sent": {**sent, **{t: now_ for t in map(note_target, said) if t}}}


def note_target(e):
    """The note for agents that an event is about, named as in ``api.write_targets``; None for any other change."""
    m = re.fullmatch(r"(.+) notes? for agents", e["what"])
    return m and ("queue/" if e["scope"] == "queue" else "") + m.group(1).replace(" ", "/") + "/agents"


def guard(who, scope, human_only=False):
    """Raise ``Refused`` unless ``who`` (``human`` or an agent's name) may write in ``scope`` now."""
    if who == "human":
        if scope in locks():
            set_lock(scope, True)  # activity keeps edit mode alive
        return
    if human_only:
        raise Refused("Only a human may change this field.")
    if scope in locks():
        raise Refused(f"A human keeps agents out of {scope}. Wait until they let agents back in, then read {scope} again.")
    bad = [t["path"] for t in tampered() if scope_of(t["path"]) == scope]
    if bad:
        raise Refused(f"Files in {scope} were changed without the API: {', '.join(bad)}. A human has to accept or revert that first.")
    new = unread(who, scope)
    if new:
        lines = [f"  - {e['who']}: {e['what']}" for e in new[-20:]]
        raise Refused(f"{len(new)} change(s) in {scope} you have not read:\n" + "\n".join(lines) + f"\nRun `lab.py read {scope}` first.")


# --------------------------------------------------------------------------------------------------------- git

def has_git(d=ROOT):
    """Whether ``d`` is a repository of its own. Inside another one (your project's), git would otherwise write to that."""
    return os.path.exists(f"{d}/.git")


def git(*args, cwd=ROOT, check=True):
    # safe.directory: in a container the folder often belongs to another user number
    r = subprocess.run(["git", "-c", "user.name=lab", "-c", "user.email=lab@localhost", "-c", "safe.directory=*", *args], cwd=cwd, capture_output=True, text=True)
    if check and r.returncode:
        raise RuntimeError(f"git {' '.join(args)[:200]}: {r.stderr.strip() or r.stdout.strip()}")
    return r.stdout.strip()


def too_big(cwd=ROOT):
    """New or changed files that .gitignore lets through but that are too large for git."""
    r = subprocess.run(["git", "-c", "safe.directory=*", "status", "--porcelain", "-z", "-uall", "--no-renames"], cwd=cwd, capture_output=True, text=True)
    paths = [x[3:] for x in r.stdout.split("\0") if len(x) > 3]
    return [p for p in paths if os.path.isfile(f"{cwd}/{p}") and os.path.getsize(f"{cwd}/{p}") > MAX_COMMIT_MB * 1e6]


def commit(message, cwd=ROOT):
    """Commit everything that .gitignore lets through and that is not too large; returns the current commit id, or None without a repository."""
    if not has_git(cwd):
        return None
    with locked():
        git("add", "-A", "--", ".", *[f":(exclude,literal){p}" for p in too_big(cwd)], cwd=cwd)
        if git("diff", "--cached", "--name-only", cwd=cwd):
            git("commit", "-qm", message, cwd=cwd)
        return git("rev-parse", "--short=12", "HEAD", cwd=cwd)
