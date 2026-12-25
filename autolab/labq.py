"""The job queue of one server. Standard library only (Python 3.8 or later, Linux or macOS), one file, so that it can be copied to any machine.

    python3 labq.py daemon DIR [--runs RUNS] [--mailbox] [--take-over]     # one instance per DIR; starts the jobs
    python3 labq.py ctl DIR < request                                      # {"op": "...", ...} -> the full queue state as JSON

``DIR`` is the lab's folder on that server (``$LAB_DIR``). All state is ``DIR/queue/queue.json``, guarded by a file lock, so the
daemon and ``ctl`` calls never interleave. Jobs run in their own session and record their exit code in their output folder,
so they survive a restart of the daemon.

Mailbox. On the computer that shares the project folder with the lab, the daemon also answers requests that the lab puts into ``DIR/inbox`` as files
(replies: ``DIR/outbox``). The lab may then run in a container and its jobs outside of it, without any network connection.

Folders. Attempt k of job NAME writes to ``RUNS/.attempts/NAME/a<k>`` (``$OUT`` in its command); ``RUNS/NAME`` is a link to the
latest completed attempt (or the latest one while none has completed). Paths in the state are relative to RUNS, because the same folder may have
different names inside and outside a container.

Timers. A job's timeout counts the seconds it was running, divided by the number of jobs running at that moment; it
does not count while the job is stopped.
"""

import fcntl
import hashlib
import json
import os
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import time

HOST = socket.gethostname().split(".")[0]
TICK_S = 2.0
KILL_GRACE_S = float(os.environ.get("LAB_KILL_GRACE_S", 15))   # between the request to end and SIGKILL
DISK_EVERY_S = 300
OOM_ADJ = 800   # of 1000. When memory runs out, Linux ends the program with the highest score: a job, not the website or somebody's session
ACTIVE = ("running", "stopped", "cancelling")
FIELDS = ("command", "needs", "timeout_s", "expects", "kind", "smoke", "smoke_override", "est_min", "gpu_gb", "ram_gb", "min_k")
ERRORS = re.compile(r"Traceback \(most recent|out of memory|OutOfMemory|Segmentation fault|^\w*Error\b|^\w+(\.\w+)*Error:", re.M)
GB = 2**30


class Refused(Exception):
    pass


def set_paths(d, runs=None):
    global DIR, RUNS, QDIR, QFILE, LOCK, BEAT, LOG, CURRENT, INBOX, OUTBOX
    DIR = os.path.abspath(os.path.expanduser(d))
    RUNS, QDIR = os.path.abspath(runs) if runs else f"{DIR}/runs", f"{DIR}/queue"
    QFILE, LOCK, BEAT, LOG = f"{QDIR}/queue.json", f"{QDIR}/lock", f"{QDIR}/heartbeat.json", f"{QDIR}/daemon.log"
    CURRENT = f"{DIR}/code/current"  # link to the code snapshot that new jobs use
    INBOX, OUTBOX = f"{DIR}/inbox", f"{DIR}/outbox"


def read_text(path, default=""):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return default


def write_text(path, text):
    tmp = f"{path}.tmp{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


class Queue:
    """``with Queue() as q``: locked read-modify-write of queue.json."""

    def __enter__(self):
        os.makedirs(QDIR, exist_ok=True)
        self.fd = open(LOCK, "w")
        fcntl.flock(self.fd, fcntl.LOCK_EX)
        self.d = json.loads(read_text(QFILE) or '{"rev": 0, "autostart": false, "order": [], "jobs": {}}')
        self.d.setdefault("settings", {})
        self.before = json.dumps(self.d)
        return self

    def __exit__(self, et, ev, tb):
        if et is None and json.dumps(self.d) != self.before:
            write_text(QFILE, json.dumps(self.d, indent=1))
        self.fd.close()


# ----------------------------------------------------------------------------------------------------- processes

def mark(pid):
    """A text that identifies the process behind ``pid`` (its start time), or None if it has ended. A number that another program got since gives another text."""
    try:
        with open(f"/proc/{pid}/stat") as f:
            x = f.read().rsplit(")", 1)[1].split()
        return None if x[0] == "Z" else x[19]
    except (OSError, IndexError):
        if os.path.isdir("/proc/self"):
            return None
    r = subprocess.run(["ps", "-o", "stat=,lstart=", "-p", str(pid)], capture_output=True, text=True, env={**os.environ, "LC_ALL": "C"})
    x = r.stdout.split(None, 1)
    return None if len(x) < 2 or x[0].startswith("Z") else x[1].strip()


def alive(a):
    return a.get("mark") is not None and mark(a["pid"]) == a["mark"]


def group_signal(pid, sig):
    """``pid`` leads its own group (``start_new_session``), which outlives it while a child still runs. Returns whether the group exists."""
    try:
        os.killpg(pid, sig)
        return True
    except (ProcessLookupError, PermissionError):
        return False


def attempt(job):
    return job["attempts"][-1] if job["attempts"] else None


def link(name, d):
    p = f"{RUNS}/{name}"
    if os.path.islink(p):
        os.unlink(p)
    if not os.path.exists(p):
        os.symlink(d, p)


def log(msg):
    with open(LOG, "a") as f:
        f.write(time.strftime("%F %T ") + msg + "\n")


def blocked(q, job):
    """Why this queued job cannot start now, or None."""
    for n in job.get("needs") or []:
        dep = q.d["jobs"].get(n)
        if dep is None:
            return f"needs {n}, which was never queued on this server"
        if dep["state"] != "done":
            return f"needs {n} ({dep['state']}{': ' + dep['reason'] if dep.get('reason') else ''})"
    s = q.d["jobs"].get(job.get("smoke") or "")
    if s and not job.get("smoke_override"):
        if s["state"] == "failed":
            return f"smoke test {job['smoke']} failed"
        if s["state"] in ACTIVE + ("queued",):
            return f"waits for its smoke test {job['smoke']}"
    return None


def expected_gb(job):
    x = job.get("ram_gb")
    return x if isinstance(x, (int, float)) else 0


def held(q, job):
    """Why Auto-start does not start this item although it is its turn and a slot is free, or None. Its expected memory has to fit into what is free after the
    running items have taken the rest of what they expect. Without an estimate, or with nothing else running, it always starts."""
    active = [j for j in q.d["jobs"].values() if j["state"] in ACTIVE]
    rooms = memory() if expected_gb(job) and active else []
    if not rooms:
        return None
    now, free = group_ram(), min(total - used for used, total in rooms)
    for j in active:
        if j["state"] != "cancelling":
            free -= max(0, expected_gb(j) - now.get(attempt(j)["pid"], 0))
    return None if expected_gb(job) <= free else f"the {expected_gb(job):g} GB of memory it expects are not free next to the running items"


def script_of(q, name, job, out, code):
    """The shell script of one attempt: variables, the server's setup commands, then the command, in the ``common`` folder of the synced code."""
    s = q.d["settings"]
    var = {"LAB_DIR": DIR, "RUNS": RUNS, "OUT": out, "NAME": name, "PYTHONUNBUFFERED": "1", **({"CODE": code} if code else {}),
           **({"CUDA_VISIBLE_DEVICES": s["gpus"]} if s.get("gpus") else {}), **({"SMOKE": "1"} if job.get("kind") == "smoke" else {})}
    lines = [f"export {k}={shlex.quote(str(v))}" for k, v in var.items()]
    lines.append(f"cd {shlex.quote(code + '/common' if code else out)} || exit 97")
    if (s.get("setup") or "").strip():
        lines += ["{", s["setup"].strip(), "} || { echo \"The server's setup commands failed.\" >&2; exit 97; }"]
    return "\n".join(lines + [job["command"]]) + "\n"


def start(q, name):
    job = q.d["jobs"][name]
    k = max([job.get("min_k") or 1] + [a["k"] + 1 for a in job["attempts"]])
    while os.path.exists(f"{RUNS}/.attempts/{name}/a{k}"):
        k += 1
    d = f".attempts/{name}/a{k}"
    out = f"{RUNS}/{d}"
    os.makedirs(out)
    if not any(a.get("state") == "done" for a in job["attempts"]):
        link(name, d)
    code = os.path.realpath(CURRENT) if os.path.exists(CURRENT) else None
    write_text(f"{out}/cmd.sh", script_of(q, name, job, out, code))
    write_text(f"{out}/STARTED", f"{int(time.time())}\n")
    o = shlex.quote(out)
    first = f"{{ echo {OOM_ADJ} > /proc/self/oom_score_adj; }} 2> /dev/null"   # for the job, not for the shell that records its exit code; macOS has no such file
    p = subprocess.Popen(["bash", "-c", f"({first}; exec bash {o}/cmd.sh) > {o}/stdout.log 2>&1; echo $? > {o}/exit_code"],
                         start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    others = [n for n, j in q.d["jobs"].items() if j["state"] in ("running", "cancelling")]
    for n in others:
        a = attempt(q.d["jobs"][n])
        a["alongside"] = list(dict.fromkeys(a.get("alongside", []) + [name]))
    job["attempts"].append({"k": k, "dir": d, "pid": p.pid, "mark": mark(p.pid), "host": HOST, "start": time.time(), "used_s": 0.0, "state": "running", "oom": oom_kills(),
                            "commit": os.path.basename(code) if code else None, "alongside": others})
    job["state"], job["reason"] = "running", None
    q.d["order"] = [n for n in q.d["order"] if n != name]
    q.d["rev"] += 1
    log(f"start {name} a{k} pid {p.pid} code {code}")


def finish(q, name, state, reason=None):
    job = q.d["jobs"][name]
    a = attempt(job)
    a.update(state=state, reason=reason, end=time.time())
    for x in ("pid", "mark", "kill_at", "oom"):
        a.pop(x, None)
    if state == "done":
        write_text(f"{RUNS}/{a['dir']}/DONE", f"{int(time.time())}\n")
        link(name, a["dir"])
    job["state"], job["reason"] = state, reason
    q.d["rev"] += 1
    log(f"end {name}: {state} {reason or ''}")


def oom_kills():
    """How many programs the kernel has ended for lack of memory so far, in this container or else on this machine. None if it does not say."""
    m = re.search(r"^oom_kill (\d+)", read_text("/sys/fs/cgroup/memory.events") or read_text("/proc/vmstat"), re.M)
    return int(m[1]) if m else None


def why_failed(rc, oom_before, oom_now):
    if rc is None:
        return "LOST"
    if rc == "137":   # 128 + SIGKILL
        return "KILLED, OUT OF MEMORY" if None not in (oom_before, oom_now) and oom_now > oom_before else "KILLED"
    return "NO RESULT" if rc == "0" else "CRASHED"


def reap(q, dt):
    active = [n for n, j in q.d["jobs"].items() if j["state"] in ACTIVE]
    n_run = max(1, sum(q.d["jobs"][n]["state"] == "running" for n in active))
    for name in active:
        job = q.d["jobs"][name]
        a = attempt(job)
        if job["state"] == "cancelling" and not alive(a) and time.time() < a["kill_at"] + KILL_GRACE_S and group_signal(a["pid"], 0):
            if time.time() > a["kill_at"]:   # the program ignored SIGTERM: its wrapper is gone, but it still holds its GPU
                group_signal(a["pid"], signal.SIGKILL)
        elif not alive(a):
            out = f"{RUNS}/{a['dir']}"
            rc = read_text(f"{out}/exit_code").strip() or None
            ok = os.path.exists(f"{out}/{job['expects']}") if job.get("expects") else rc == "0"
            if job["state"] == "cancelling":
                finish(q, name, *(("failed", "TIMEOUT") if a.get("timed_out") else ("cancelled", None)))
            elif ok:
                finish(q, name, "done")
            else:
                finish(q, name, "failed", why_failed(rc, a.get("oom"), oom_kills()))
        elif job["state"] == "running":
            a["used_s"] = a.get("used_s", 0.0) + dt / n_run
            if job.get("timeout_s") and a["used_s"] > job["timeout_s"]:
                a["timed_out"] = True
                kill(job)
        elif job["state"] == "cancelling" and time.time() > a["kill_at"]:
            group_signal(a["pid"], signal.SIGKILL)


def kill(job):
    a = attempt(job)
    if alive(a):
        group_signal(a["pid"], signal.SIGTERM)
        group_signal(a["pid"], signal.SIGCONT)
    a["kill_at"] = time.time() + KILL_GRACE_S
    job["state"] = "cancelling"


# -------------------------------------------------------------------------------------------------------- daemon

def beat():
    try:
        return json.loads(read_text(BEAT) or "null")
    except ValueError:
        return None


def claim(mailbox, take_over):
    """Be the only daemon of this folder. ``flock`` does not reach from a container to its host, so the heartbeat of another machine is watched too."""
    single = open(f"{QDIR}/daemon.lock", "w")
    try:
        fcntl.flock(single, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        sys.exit("The runner is already running.")
    was = beat()
    if was and was.get("host") != HOST:
        time.sleep(3 * TICK_S)
        if beat() != was:
            sys.exit(f"The runner is already running, on {was['host']}. End it there first.")
        with Queue() as q:
            theirs = [n for n, j in q.d["jobs"].items() if j["state"] in ACTIVE and attempt(j).get("host") != HOST and not alive(attempt(j))]   # alive: only this computer's name changed
        if theirs and mailbox and not take_over:
            sys.exit(f"{', '.join(theirs)} was started on {was['host']}, not on this computer ({HOST}), and may still be running there. "
                     f"Start the runner there; or, if that computer or container is gone, add --take-over: these items then count as LOST.")
        for n in theirs:   # their process numbers mean nothing here
            with Queue() as q:
                finish(q, n, "failed", "LOST")
    return single


def daemon(mailbox=False, take_over=False):
    for d in (QDIR, RUNS) + ((INBOX, OUTBOX) if mailbox else ()):
        os.makedirs(d, exist_ok=True)
    single = claim(mailbox, take_over)
    if mailbox:   # requests from before this start: whoever sent them has given up
        for d in (INBOX, OUTBOX):
            for f in os.listdir(d):
                os.remove(f"{d}/{f}")
    me = os.path.abspath(__file__)
    mtime, n, last = os.path.getmtime(me), 0, time.time()
    log(f"daemon up on {HOST}")
    print(f"The queue runner is up on {HOST}. Ctrl+C ends it; jobs that run go on.", flush=True)
    due = 0.0
    while True:
        if mailbox:
            answer_mail()
        if time.time() < due:
            time.sleep(0.2)
            continue
        due = time.time() + TICK_S
        while True:  # collect finished children
            try:
                if os.waitpid(-1, os.WNOHANG)[0] == 0:
                    break
            except ChildProcessError:
                break
        now = time.time()
        try:
            with Queue() as q:
                reap(q, min(now - last, 10 * TICK_S))
                wait = None
                if q.d["autostart"]:
                    free = max(1, int(q.d["settings"].get("slots") or 1)) - sum(j["state"] in ACTIVE for j in q.d["jobs"].values())
                    for name in list(q.d["order"]):
                        if free <= 0:
                            break
                        if blocked(q, q.d["jobs"][name]):
                            continue
                        why = held(q, q.d["jobs"][name])
                        if why:   # nothing overtakes it: smaller items could keep it waiting for ever
                            wait = [name, why]
                            break
                        start(q, name)
                        free -= 1
                if q.d.get("held") != wait:
                    q.d["held"] = wait
        except Exception as e:  # keep serving; the error is visible in the log
            log(f"error {type(e).__name__}: {e}")
        last, n = now, n + 1
        write_text(BEAT, json.dumps({"n": n, "t": now, "host": HOST, "pid": os.getpid()}))
        if os.path.getmtime(me) != mtime:
            mtime = os.path.getmtime(me)
            try:
                compile(read_text(me), me, "exec")
            except (SyntaxError, ValueError) as e:
                log(f"the new labq.py is broken, the old one goes on: {e}")
                continue
            log("new labq.py: restarting")
            single.close()
            os.execv(sys.executable, [sys.executable, me] + sys.argv[1:])


def answer_mail():
    for f in sorted(x for x in os.listdir(INBOX) if x.endswith(".json")):
        try:
            os.replace(f"{INBOX}/{f}", f"{INBOX}/{f}.taken")   # from here on the sender cannot take it back
        except FileNotFoundError:
            continue
        try:
            reply = answer(json.loads(read_text(f"{INBOX}/{f}.taken")))
        except Exception as e:
            reply = {"error": f"{type(e).__name__}: {e}"}
            log(f"request {f}: {reply['error']}")
        write_text(f"{OUTBOX}/{f}", json.dumps(reply))
        os.remove(f"{INBOX}/{f}.taken")
    for f in os.listdir(OUTBOX):   # nobody came for it
        try:
            if time.time() - os.path.getmtime(f"{OUTBOX}/{f}") > 600:
                os.remove(f"{OUTBOX}/{f}")
        except OSError:
            pass


# ---------------------------------------------------------------------------------------------------- requests

def check_order(q, order):
    """A job may not come before a queued job it needs."""
    pos = {n: i for i, n in enumerate(order)}
    for n in order:
        for d in q.d["jobs"][n].get("needs") or []:
            if d in pos and pos[d] > pos[n]:
                raise Refused(f"{n} needs {d}, which comes later in the queue")


def handle(req):
    op, name = req["op"], req.get("name")
    with Queue() as q:
        if req.get("settings") is not None:
            q.d["settings"] = req["settings"]
        jobs = q.d["jobs"]
        job = jobs.get(name) if name else None
        if name and job is None and op != "import":
            raise Refused(f"{name} is not on this server")
        if op == "state":
            return
        if op == "enqueue":
            for it in req["items"]:
                j = jobs.setdefault(it["name"], {"state": "backlog", "reason": None, "attempts": []})
                if j["state"] in ACTIVE:
                    raise Refused(f"{it['name']} is {j['state']}")
                j.update({k: it.get(k) for k in FIELDS})
                j["state"], j["reason"] = "queued", None
                if it["name"] not in q.d["order"]:
                    q.d["order"].append(it["name"])
            check_order(q, q.d["order"])
        elif op == "update":  # changed definition of a job that is not running
            if job["state"] in ACTIVE:
                raise Refused(f"{name} is {job['state']}")
            job.update({k: req["item"].get(k) for k in FIELDS if k != "min_k"})
            check_order(q, q.d["order"])
        elif op == "reorder":
            if req["rev"] != q.d["rev"]:
                raise Refused("The queue changed since you loaded it. It has been reloaded; please redo the change.")
            if sorted(req["order"]) != sorted(q.d["order"]):
                raise Refused("The new order does not hold the same jobs as the queue.")
            check_order(q, req["order"])
            q.d["order"] = req["order"]
        elif op == "first":
            names = list(dict.fromkeys(req["names"]))
            wrong = [n for n in names if n not in q.d["order"]]
            if wrong:
                raise Refused(f"Not waiting in this queue: {', '.join(wrong)}")
            order = names + [n for n in q.d["order"] if n not in names]
            check_order(q, order)
            q.d["order"] = order
        elif op == "run":
            if job["state"] in ACTIVE:
                raise Refused(f"{name} is already {job['state']}")
            why = blocked(q, job)
            if why:
                raise Refused(f"{name} cannot start: {why}")
            start(q, name)
        elif op == "cancel":
            if job["state"] in ("running", "stopped"):
                kill(job)
            elif job["state"] == "queued":
                job["state"] = "cancelled"
                q.d["order"].remove(name)
            else:
                raise Refused(f"{name} is {job['state']}")
        elif op == "stop":
            if job["state"] != "running" or not alive(attempt(job)):
                raise Refused(f"{name} is not running")
            group_signal(attempt(job)["pid"], signal.SIGSTOP)
            job["state"] = "stopped"
        elif op == "resume":
            if job["state"] != "stopped":
                raise Refused(f"{name} is {job['state']}, not stopped")
            if alive(attempt(job)):
                group_signal(attempt(job)["pid"], signal.SIGCONT)
            job["state"] = "running"
        elif op == "backlog":
            if job["state"] in ACTIVE:
                raise Refused(f"{name} is {job['state']}; cancel it first")
            job["was_cancelled"] = job["state"] == "cancelled"
            job["state"] = "backlog"
            q.d["order"] = [n for n in q.d["order"] if n != name]
        elif op == "autostart":
            q.d["autostart"] = bool(req["on"])
        elif op == "import":  # results that were copied here from another server
            j = jobs.setdefault(name, {"state": "backlog", "reason": None, "attempts": []})
            if j["state"] in ACTIVE + ("queued",):
                raise Refused(f"{name} is {j['state']} on this server")
            a = req["attempt"]
            j["attempts"] = sorted([x for x in j["attempts"] if x["k"] != a["k"]] + [a], key=lambda x: x["k"])
            j["state"], j["reason"] = "done", None
            link(name, a["dir"])
        else:
            raise Refused(f"unknown request {op}")
        q.d["rev"] += 1


# ----------------------------------------------------------------------------------------------- what is going on

def run_out(*cmd, timeout=10):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def cores():
    return len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else os.cpu_count() or 1


def memory():
    """[[used GB, total GB]] of the container, if this is one with a memory limit, and of the machine. The limit can be larger than what the machine has."""
    out, g = [], "/sys/fs/cgroup"
    limit = read_text(f"{g}/memory.max").strip()
    if limit.isdigit():
        cache = re.search(r"^inactive_file (\d+)", read_text(f"{g}/memory.stat"), re.M)
        out.append([(int(read_text(f"{g}/memory.current")) - (int(cache[1]) if cache else 0)) / GB, int(limit) / GB])
    if os.path.exists("/proc/meminfo"):
        m = {k: int(v) / 2**20 for k, v in re.findall(r"^(\w+): +(\d+) kB", read_text("/proc/meminfo"), re.M)}
        out.append([m["MemTotal"] - m["MemAvailable"], m["MemTotal"]])
    else:   # macOS
        total, v = int(run_out("sysctl", "-n", "hw.memsize") or 0), run_out("vm_stat")
        page = int((re.search(r"page size of (\d+)", v) or [0, 4096])[1])
        free = sum(int(x) for x in re.findall(r"Pages (?:free|inactive|speculative|purgeable): +(\d+)", v)) * page
        if total:
            out.append([(total - free) / GB, total / GB])
    return out


def cpu_and_ram(out):
    """CPU use of the container, if this is one with a memory limit, else of the machine; memory of whichever of the two has less."""
    rooms, g = memory(), "/sys/fs/cgroup"
    if rooms:
        out["ram_gb"] = min(rooms, key=lambda x: x[1])
    if read_text(f"{g}/memory.max").strip().isdigit():
        used = lambda: int(re.search(r"usage_usec (\d+)", read_text(f"{g}/cpu.stat"))[1]) / 1e6
        a, t = used(), time.time()
        time.sleep(0.3)
        out["cpu_pct"] = 100 * (used() - a) / (time.time() - t) / cores()
    elif os.path.exists("/proc/meminfo"):
        ticks = lambda: [int(x) for x in read_text("/proc/stat").splitlines()[0].split()[1:9]]
        a = ticks()
        time.sleep(0.3)
        d = [y - x for x, y in zip(a, ticks())]
        out["cpu_pct"] = 100 * (1 - (d[3] + d[4]) / max(sum(d), 1))
    else:   # macOS
        out["cpu_pct"] = min(100.0, 100 * os.getloadavg()[0] / cores())


def gpus(chosen):
    """[[index, used GB, total GB, busy %]] of the GPUs that jobs may use."""
    want, rows = [x.strip() for x in str(chosen or "").split(",") if x.strip()], []
    if shutil.which("nvidia-smi"):
        for line in run_out("nvidia-smi", "--query-gpu=index,uuid,memory.used,memory.total,utilization.gpu", "--format=csv,noheader,nounits").splitlines():
            i, uuid, *x = [y.strip() for y in line.split(",")]
            if not want or i in want or any(uuid.startswith(w) for w in want):
                x = [float(y) if re.match(r"[\d.]+$", y) else 0.0 for y in x]
                rows.append([int(i), x[0] / 1024, x[1] / 1024, x[2]])
    return rows


def disk_used_gb():
    """Size of the lab's folder; measured every few minutes, because it can take long."""
    f = f"{QDIR}/disk.json"
    d = json.loads(read_text(f) or "{}")
    if time.time() - d.get("t", 0) > DISK_EVERY_S:
        sizes = run_out("du", "-sk", DIR, *([] if RUNS.startswith(DIR + "/") else [RUNS]), timeout=20).splitlines()
        d = {"t": time.time(), "gb": sum(int(x.split()[0]) for x in sizes) / 2**20 if sizes else d.get("gb")}
        write_text(f, json.dumps(d))
    return d["gb"]


def stats(settings):
    out = {}
    for part in (cpu_and_ram, lambda o: o.update(gpus=gpus(settings.get("gpus"))),
                 lambda o: o.update(disk_gb=[disk_used_gb(), settings.get("disk_limit_gb")], disk_free_gb=shutil.disk_usage(DIR).free / GB)):
        try:
            part(out)
        except Exception as e:
            out["error"] = f"{type(e).__name__}: {e}"
    return out


def group_ram():
    """{process group: its resident memory in GB}. A job is one group, named by its pid."""
    out = {}
    for x in run_out("ps", "-axo", "pgid=,rss=").splitlines():
        g, rss = x.split()
        out[int(g)] = out.get(int(g), 0) + int(rss) / 2**20
    return out


def health(a):
    """How long a run has been silent, errors in the end of its log, and the last rows of its ``progress.jsonl``, if it writes one."""
    out = f"{RUNS}/{a['dir']}"
    seen = [os.path.getmtime(f"{out}/{f}") for f in os.listdir(out)] if os.path.isdir(out) else []

    def tail(name, n):
        try:
            with open(f"{out}/{name}", "rb") as f:
                f.seek(max(0, os.fstat(f.fileno()).st_size - n))
                return f.read().decode(errors="replace")
        except OSError:
            return ""
    text, rows = tail("stdout.log", 60000), []
    for x in tail("progress.jsonl", 20000).splitlines()[-50:]:
        try:
            rows.append(json.loads(x))
        except ValueError:
            pass
    return {"quiet_s": max(0, time.time() - max(seen)) if seen else None, "errors": [x.strip()[:200] for x in text.splitlines() if ERRORS.search(x)][-3:], "progress": rows}


def digest(job):
    """Short mark of a job's definition: the site compares it with its own copy."""
    return hashlib.md5(json.dumps([job.get("command"), job.get("needs") or [], job.get("timeout_s"), job.get("expects") or ""]).encode()).hexdigest()[:10]


def version():
    return hashlib.md5(read_text(os.path.abspath(__file__)).encode()).hexdigest()[:10]


def report():
    with Queue() as q:
        d = json.loads(json.dumps(q.d))
        for n, j in d["jobs"].items():
            if j["state"] == "queued":
                j["blocked"] = blocked(q, j)
        wait = d.pop("held", None)
        if wait and d["autostart"] and d["jobs"].get(wait[0], {}).get("state") == "queued":
            d["jobs"][wait[0]]["held"] = wait[1]
    ram = group_ram()
    for j in d["jobs"].values():
        if j["state"] in ACTIVE:
            j["ram_gb_now"], j["health"] = ram.get(attempt(j)["pid"]) or None, health(attempt(j))
        j["digest"] = digest(j)
        for k in FIELDS:  # the definitions are the lab's; keep the reply small
            if k != "timeout_s":
                j.pop(k, None)
    b = beat()
    d["heartbeat_age"] = time.time() - b["t"] if b else None
    d["code"] = os.path.basename(os.path.realpath(CURRENT)) if os.path.exists(CURRENT) else None
    d["stats"], d["time"], d["host"], d["version"] = stats(d.pop("settings")), time.time(), HOST, version()
    return d


def answer(req):
    err = None
    try:
        handle(req)
    except Refused as e:
        err = str(e)
    return {"refused": err, "state": report()}


def main(argv):
    if len(argv) < 2 or argv[0] not in ("daemon", "ctl"):
        sys.exit(__doc__)
    set_paths(argv[1], argv[argv.index("--runs") + 1] if "--runs" in argv else None)
    if argv[0] == "ctl":
        return print(json.dumps(answer(json.load(sys.stdin))))
    try:
        daemon("--mailbox" in argv, "--take-over" in argv)
    except KeyboardInterrupt:
        print("\nThe runner has ended.")


if __name__ == "__main__":
    main(sys.argv[1:])
