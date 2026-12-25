"""Everything that talks to a server. One attempt per call; no retry loops.

A server (``servers.json``) is one queue with a folder of its own, and is of one of two types:

* ``ssh``: any machine that ``ssh`` reaches without a password. Requests go to ``labq.py ctl`` there; code and results travel as tar streams.
* ``local``: the computer that holds this folder. Requests go through files (``state/servers/<name>/inbox``) to a runner that a human starts
  with ``lab.py runner <name>``. The lab may be in a container and the runner on its host, since both see this folder. Results are written
  straight into ``runs/``.
"""

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid

from . import labq, store
from .store import COMMON, ROOT, RUNS, STATE, Refused

OPTIONS = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "-o", "ServerAliveInterval=10"]
LABQ = os.path.abspath(labq.__file__)
KEYS = f"{ROOT}/.ssh"      # optional: keys that belong to the lab, never in git
MAIL_S = 20                # a runner on this computer answers within this time, or it is not there
NOT_SET_UP = "nothing is set up there yet: press “Set up and start the runner” (lab.py start-runner)"


# ------------------------------------------------------------------------------------------------- last known state

def cache_file(name):
    return f"{STATE}/cache/{name}.json"


def cached(name):
    return store.load(cache_file(name), {"state": None, "ok_at": None, "tried_at": None, "error": None})


def jobs_on(name):
    return (cached(name)["state"] or {}).get("jobs", {})


def _note(name, state=None, error=None):
    with store.locked():
        c = cached(name)
        c["tried_at"], c["error"] = time.time(), error
        if state is not None:
            c["state"], c["ok_at"] = state, c["tried_at"]
        store.write(cache_file(name), json.dumps(c))


# ------------------------------------------------------------------------------------------------------ connection

def local_dir(srv):
    return f"{STATE}/servers/{srv['name']}"


def ssh_command(srv):
    c = ["ssh", *OPTIONS]
    if srv["port"]:
        c += ["-p", str(srv["port"])]
    if srv["identity"]:
        key = os.path.join(ROOT, os.path.expanduser(srv["identity"]))
        c += ["-i", key, "-o", "IdentitiesOnly=yes"]
    if os.path.exists(f"{KEYS}/known_hosts"):
        c += ["-o", f'UserKnownHostsFile="{KEYS}/known_hosts" ~/.ssh/known_hosts']
    return c + ["--", srv["host"]]


def shell(op, srv, script, stdin=None, timeout=60, **kw):
    """Run a script on the server, with $LAB_DIR and $RUNS set. For type ``local`` it runs where the lab is: good for files, not for jobs."""
    if srv["type"] == "local":
        head = f"export LAB_DIR={shlex.quote(local_dir(srv))} RUNS={shlex.quote(RUNS)}"
        return op.run(["bash", "-c", f"{head}; {script}"], stdin=stdin, timeout=timeout, quiet=True, **kw)
    d = srv["dir"]
    head = f'export LAB_DIR={"$HOME" + shlex.quote(d[1:]) if d.startswith("~") else shlex.quote(d)}; export RUNS="$LAB_DIR/runs"'
    return op.run(ssh_command(srv) + [f"exec bash -c {shlex.quote(head + '; ' + script)}"], stdin=stdin, timeout=timeout, quiet=True, **kw)


def settings(srv):
    return {k: srv[k] for k in ("setup", "gpus", "slots", "disk_limit_gb")}


def call(op, srv, req):
    """One request to the server's queue; the reply always carries the full queue state."""
    req = {**req, "settings": settings(srv)}
    try:
        reply = by_mail(op, srv, req) if srv["type"] == "local" else by_ssh(op, srv, req)
        if reply.get("error"):
            raise RuntimeError(reply["error"])
    except (RuntimeError, ValueError) as e:
        why = str(e).strip()[-300:]
        _note(srv["name"], error=why)
        raise RuntimeError(f"{srv['name']} not reached: {why}")
    _note(srv["name"], reply["state"])
    if reply["refused"]:
        raise Refused(f"{srv['name']}: {reply['refused']}")
    return reply["state"]


def by_ssh(op, srv, req):
    out = shell(op, srv, '[ -e "$LAB_DIR/labq.py" ] || { echo NOT_SET_UP; exit 0; }; python3 "$LAB_DIR/labq.py" ctl "$LAB_DIR"', stdin=json.dumps(req), timeout=60)
    if "{" not in out:
        raise RuntimeError(NOT_SET_UP if "NOT_SET_UP" in out else f"unexpected answer: {out[-200:]}")
    return json.loads(out[out.index('{"refused"'):])


def by_mail(op, srv, req):
    """Put the request into the runner's inbox and wait for the reply. One that nobody takes is withdrawn, so that it is not carried out later by surprise."""
    d, name = local_dir(srv), f"{time.time():.3f}-{uuid.uuid4().hex[:8]}.json"
    os.makedirs(f"{d}/inbox", exist_ok=True)
    out, end, taken = f"{d}/outbox/{name}", time.monotonic() + MAIL_S, False
    store.write(f"{d}/inbox/{name}", json.dumps(req))
    try:
        while not os.path.exists(out):
            op.check()
            if time.monotonic() > end:
                if taken:
                    raise RuntimeError("the runner took the request but did not answer")
                try:
                    os.remove(f"{d}/inbox/{name}")
                    raise RuntimeError("its runner is not running")
                except FileNotFoundError:   # taken just now
                    taken, end = True, time.monotonic() + 60
            time.sleep(0.05)
    except BaseException:
        if os.path.exists(f"{d}/inbox/{name}"):
            os.remove(f"{d}/inbox/{name}")
        raise
    reply = json.loads(store.read(out))
    os.remove(out)
    return reply


# --------------------------------------------------------------------------------------------------------- runner

def in_container():
    return os.path.exists("/.dockerenv") or os.path.exists("/run/.containerenv") or bool(os.environ.get("container") or os.environ.get("KUBERNETES_SERVICE_HOST"))


def runner_command(srv):
    """What a human types to start the runner of this computer, from the project's folder."""
    return f"python3 {os.path.relpath(ROOT, store.project())}/lab.py runner {srv['name']}"


def runner_argv(srv):
    return [LABQ, "daemon", local_dir(srv), "--runs", RUNS, "--mailbox"]


def start_runner(op, srv, here=False):
    if srv["type"] == "local":
        if in_container() and not here:
            raise Refused(f"The lab runs in a container and cannot start programs outside of it. Open a terminal on the host, go to the project's folder and run:\n{runner_command(srv)}")
        os.makedirs(local_dir(srv), exist_ok=True)
        out = f"{local_dir(srv)}/daemon.out"
        with open(out, "w") as f:
            p = subprocess.Popen([sys.executable, *runner_argv(srv)], stdin=subprocess.DEVNULL, stdout=f, stderr=f, start_new_session=True)
        time.sleep(1)
        if p.poll() is not None and "already running" not in store.read(out):
            raise RuntimeError(store.read(out).strip()[-600:])
        call(op, srv, {"op": "state"})
        return f"The runner of {srv['name']} is up."
    install(op, srv)
    begin = '(setsid nohup python3 "$LAB_DIR/labq.py" daemon "$LAB_DIR" > "$LAB_DIR/queue/daemon.out" 2>&1 < /dev/null &); sleep 3'
    shell(op, srv, f'mkdir -p "$LAB_DIR/queue" "$RUNS"; {begin}')
    for wait in (0, 7):    # the second try: a runner that first waits whether another machine's is still alive
        time.sleep(wait)
        s = call(op, srv, {"op": "state"})
        if s["heartbeat_age"] is not None and s["heartbeat_age"] < 6:
            return f"The runner of {srv['name']} is up."
    raise RuntimeError(f"The runner did not start: {shell(op, srv, 'tail -n 5 $LAB_DIR/queue/daemon.out')}")


def install(op, srv):
    """Copy labq.py to an ssh server. A running daemon notices the new file and restarts itself."""
    with open(LABQ, "rb") as f:
        shell(op, srv, 'set -e; mkdir -p "$LAB_DIR"; cat > "$LAB_DIR/labq.py.new"; if cmp -s "$LAB_DIR/labq.py.new" "$LAB_DIR/labq.py"; then rm "$LAB_DIR/labq.py.new"; else mv "$LAB_DIR/labq.py.new" "$LAB_DIR/labq.py"; fi', stdin=f)


def check(op, srv):
    """Whether a server has what the lab needs, as text for a human."""
    if srv["type"] == "local":
        s = call(op, srv, {"op": "state"})
        return f"The runner answers. Jobs of {srv['name']} run on {s['host']}."
    script = r'''echo "Connected as $(id -un) on $(hostname)."
mkdir -p "$LAB_DIR" 2>/dev/null && [ -w "$LAB_DIR" ] && echo "Folder: $LAB_DIR, $(df -hP "$LAB_DIR" | awk 'NR==2 {print $4}') free." || echo "PROBLEM: cannot write to $LAB_DIR."
python3 -c 'import sys; v = sys.version.split()[0]; print(("Python " if sys.version_info >= (3, 8) else "PROBLEM: needs Python 3.8 or later, has ") + v + ".")' || echo "PROBLEM: python3 was not found."
command -v tar >/dev/null || echo "PROBLEM: tar was not found."
command -v nvidia-smi >/dev/null && nvidia-smi --query-gpu=index,name,memory.total --format=csv,noheader | sed 's/^/GPU /' || echo "No NVIDIA GPU was found."'''
    try:
        out = shell(op, srv, script).strip()
    except RuntimeError as e:
        _note(srv["name"], error=str(e).strip()[-300:])
        hint = ""
        if "Host key verification failed" in str(e):
            hint = "\nThe computer is not known yet. Connect once in a terminal, compare its fingerprint and accept it."
        elif "Permission denied" in str(e):
            hint = "\nIt has to work without a password: install your public key there (ssh-copy-id)."
        raise RuntimeError(f"{str(e).strip()[-600:]}{hint}\nThe same in a terminal: {shlex.join(['ssh', *ssh_command(srv)[3:]])}")
    if "PROBLEM" in out:
        raise RuntimeError(out)
    return out


# ---------------------------------------------------------------------------------------------------- code snapshots

_sync = threading.Lock()


def repos():
    """The repositories in common/repos/: {name: folder}."""
    d = f"{COMMON}/repos"
    return {n: f"{d}/{n}" for n in sorted(os.listdir(d)) if store.has_git(f"{d}/{n}")} if os.path.isdir(d) else {}


def snapshot(op):
    """Commit the lab and the repositories in common/repos/. Returns (name of the snapshot, {folder below code/: (repository, commit)}, {repo: folder})."""
    c = store.commit("sync code")
    if not c:
        raise Refused("The lab has no git repository yet, and the code of a run is taken from one. Run `python3 lab.py init` once.")
    heads = {n: store.commit("sync code", d) for n, d in repos().items()}
    big = [p for d in (ROOT, *repos().values()) for p in store.too_big(d)]
    if big:
        op.say(f"Not sent, larger than {store.MAX_COMMIT_MB} MB: {', '.join(big[:10])}{' …' if len(big) > 10 else ''}")
    name = c + ("-" + labq.hashlib.md5(json.dumps(heads).encode()).hexdigest()[:6] if heads else "")
    return name, {name: (ROOT, c), **{f"repos/{n}-{h}": (repos()[n], h) for n, h in heads.items()}}, {n: f"{n}-{h}" for n, h in heads.items()}


def sync(op, srv):
    """Commit here, unpack the commit into a folder of its own on the server, switch the ``current`` link to it. Jobs that run keep their folder."""
    with _sync:
        name, parts, links = snapshot(op)
    op.say(f"code {name}")
    have = shell(op, srv, 'mkdir -p "$LAB_DIR/code/repos" "$RUNS"; cd "$LAB_DIR/code"; ls -d * repos/* 2>/dev/null || true').split("\n")
    for folder, (repo, c) in parts.items():
        if folder in have:
            continue
        with tempfile.TemporaryFile() as f:
            op.run(["git", "-c", "safe.directory=*", "archive", "--format=tar.gz", c], cwd=repo, stdout=f, quiet=True)
            f.seek(0)
            tmp, dst = shlex.quote(folder + ".tmp"), shlex.quote(folder)
            made = "".join(f" && ln -sfn {shlex.quote(f'../../../repos/{t}')} {tmp}/common/repos/{shlex.quote(n)}" for n, t in links.items()) if folder == name else ""
            versions = f" && echo {shlex.quote(' '.join(links.values()))} > {tmp}/common/repos/VERSIONS" if made else ""
            mk = f" && mkdir -p {tmp}/common/repos" if folder == name else ""
            shell(op, srv, f'cd "$LAB_DIR/code" && rm -rf {tmp} && mkdir -p {tmp} && tar -xzf - -C {tmp}{mk}{made}{versions} && mv {tmp} {dst}', stdin=f, timeout=1800)
    shell(op, srv, f'ln -sfn {shlex.quote(name)} "$LAB_DIR/code/current"')
    if srv["type"] == "ssh":
        install(op, srv)
    try:
        call(op, srv, {"op": "state"})
    except RuntimeError:
        pass
    return f"{srv['name']} now has code {name}."


# --------------------------------------------------------------------------------------------------------- results

LOG_BYTES = 4_000_000        # at most this much of a log in one reply


def tail(op, srv, d, lines=300):
    """The end of an attempt's stdout: {"text", "lines": lines in the text, "total": lines in the file}. ``lines`` = 0: all of it."""
    n = int(lines)
    out = shell(op, srv, f'f="$RUNS"/{shlex.quote(d)}/stdout.log; [ -e "$f" ] || exit 3; wc -l < "$f"; {f"tail -n {n}" if n else "cat"} "$f" | tail -c {LOG_BYTES}')
    total, text = out.split("\n", 1)
    text = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", text)
    text = "\n".join(x.rstrip("\r").rsplit("\r", 1)[-1] for x in text.split("\n"))   # a progress bar: only its last state
    return {"text": text, "lines": min(int(total), len(text.splitlines())), "total": int(total)}


def pull(op, srv, names, again=False, extra=()):
    """Fetch new results of these items into runs/ (partial ones too), without what ``pull_exclude`` names. ``extra``: more paths under the
    server's runs/, taken whole. Returns the names whose results are new. On this computer the results are here already; they are only noted as seen."""
    state = call(op, srv, {"op": "state"})
    pulled = {} if again else store.load(f"{STATE}/pulled.json", {})
    todo = []
    for n in names:
        for a in (state["jobs"].get(n) or {}).get("attempts", []):
            final = a.get("state") not in labq.ACTIVE
            if not a.get("copied_from") and not (final and pulled.get(n, {}).get(str(a["k"]))):
                todo.append((n, a["k"], a["dir"], final))
    if srv["type"] == "ssh":
        if todo:
            fetch(op, srv, [d for _, _, d, _ in todo], store.config()["pull_exclude"])
            for n in {n for n, *_ in todo}:
                done = [a["k"] for a in state["jobs"][n]["attempts"] if a.get("state") == "done" and os.path.isdir(f"{RUNS}/.attempts/{n}/a{a['k']}")]
                here = [k for m, k, d, _ in todo if m == n and os.path.isdir(f"{RUNS}/{d}")]
                if done or here:
                    choose(n, max(done or here))
        if extra:
            fetch(op, srv, list(extra), [])
    with store.locked():
        pulled = store.load(f"{STATE}/pulled.json", {})
        for n, k, _, final in todo:
            if final:
                pulled.setdefault(n, {})[str(k)] = time.time()
        store.dump(f"{STATE}/pulled.json", pulled)
    return sorted({n for n, *_ in todo})


def fetch(op, srv, paths, exclude):
    """Copy paths under the server's runs/ to the same place here."""
    inc = f"{RUNS}/.incoming/{op.id}-{store.ME}"
    os.makedirs(inc, exist_ok=True)
    ex = " ".join(f"--exclude {shlex.quote(e)}" for e in exclude)
    try:
        with open(f"{inc}.tgz", "wb") as f:   # exit code 1: a file changed while it was read (the run goes on)
            shell(op, srv, f'cd "$RUNS" && set -f && tar czhf - --ignore-failed-read --warning=no-file-changed {ex} -- {" ".join(map(shlex.quote, paths))} || [ $? = 1 ]', stdout=f, timeout=3600)
        op.run(["tar", "-xzf", f"{inc}.tgz", "-C", inc, "--no-same-owner"], quiet=True)
        for p in paths:
            if os.path.exists(f"{inc}/{p}"):
                merge(f"{inc}/{p}", f"{RUNS}/{p}")
    finally:
        shutil.rmtree(inc, ignore_errors=True)
        if os.path.exists(f"{inc}.tgz"):
            os.remove(f"{inc}.tgz")


def merge(src, dst):
    if os.path.isdir(src) and os.path.isdir(dst):
        for f in os.listdir(src):
            merge(f"{src}/{f}", f"{dst}/{f}")
        return
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    if os.path.isdir(dst) and not os.path.islink(dst):
        shutil.rmtree(dst)
    shutil.move(src, dst) if os.path.isdir(src) else os.replace(src, dst)


def choose(name, k):
    """Let runs/NAME point at one attempt: the one that tests and figures read."""
    plain, target = f"{RUNS}/{name}", f".attempts/{name}/a{k}"
    if not os.path.isdir(f"{RUNS}/{target}"):
        raise Refused(f"Attempt {k} of {name} has not been pulled.")
    if os.path.islink(plain):
        os.unlink(plain)
    if not os.path.exists(plain):
        os.symlink(target, plain)


def copy(op, src, dst, name, attempt):
    """Copy everything of one finished attempt, large files too, from one server to another, so that items there can build on it."""
    d = attempt["dir"]
    with tempfile.TemporaryFile(dir=STATE) as f:
        shell(op, src, f'cd "$RUNS" && tar -czf - -- {shlex.quote(d)}', stdout=f, timeout=6 * 3600)
        f.seek(0)
        shell(op, dst, 'mkdir -p "$RUNS" && tar -xzf - -C "$RUNS"', stdin=f, timeout=6 * 3600)
    call(op, dst, {"op": "import", "name": name, "attempt": {**attempt, "copied_from": src["name"]}})
    return f"The results of {name} (attempt {attempt['k']}) are now on {dst['name']} too."
