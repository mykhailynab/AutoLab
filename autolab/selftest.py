"""Try everything in a temporary copy of the lab: ``lab.py selftest``. Takes about a minute and changes nothing in this folder.

The copy gets two servers: ``here`` (type local, runner started by the test) and ``far`` (type ssh, but its ``ssh`` is a stand-in that runs the
command on this computer). So the queue, the code transfer and the results are real; only the network and the login are not tested.
``--keep`` leaves the copy for a look.
"""

import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

from . import store

SSH = '#!/bin/bash\nwhile [ "$1" != "--" ]; do shift; done\nshift 2\ncd "$FAKE_HOME" && HOME="$FAKE_HOME" exec bash -c "$*"\n'
TRAIN = '''"""Pretend training: writes samples.csv and results.json."""
import csv, json, os, random, sys
gain, seed = float(sys.argv[1]), int(sys.argv[2])
random.seed(seed)
out, n = os.environ["OUT"], 20 if os.environ.get("SMOKE") else 400
with open(f"{out}/samples.csv", "w", newline="") as f:
    w = csv.writer(f)
    w.writerow(["unit", "ok"])
    w.writerows([u, int(random.random() < 0.5 + gain)] for u in range(n))
json.dump({"gain": gain, "commit": os.path.basename(os.environ["CODE"])}, open(f"{out}/results.json", "w"))
open(f"{out}/model.pt", "w").write("weights")
print("trained", os.environ["NAME"], os.environ.get("MARK"), os.environ.get("CUDA_VISIBLE_DEVICES"))
'''
FIGURE = 'import os, sys\nopen(f"{sys.argv[1]}/fig.svg", "w").write("<svg xmlns=\\"http://www.w3.org/2000/svg\\" width=\\"9\\" height=\\"9\\"/>")\n'


def main(argv=()):
    if "--inside" in argv:
        return inside()
    tmp = tempfile.mkdtemp(prefix="lab_selftest_")
    lab = f"{tmp}/project/lab"
    skip = lambda d, names: {n for n in names if n in (".git", ".ssh", "__pycache__", "state", "runs", "proposals", "queue", "servers.json", "lab.json") and os.path.samefile(d, store.ROOT)
                             or n == "__pycache__" or os.path.basename(d) == "repos" and n != "README.md"}
    shutil.copytree(store.ROOT, lab, ignore=skip)
    os.makedirs(f"{tmp}/bin")
    os.makedirs(f"{tmp}/home")
    with open(f"{tmp}/bin/ssh", "w") as f:
        f.write(SSH)
    os.chmod(f"{tmp}/bin/ssh", 0o755)
    env = {**os.environ, "PATH": f"{tmp}/bin:{os.environ['PATH']}", "FAKE_HOME": f"{tmp}/home", "PYTHONDONTWRITEBYTECODE": "1", "LAB_KILL_GRACE_S": "3"}
    env.pop("LAB_AGENT", None)
    try:
        rc = subprocess.run([sys.executable, f"{lab}/lab.py", "selftest", "--inside"], env=env, cwd=tmp).returncode
    finally:
        for d in (f"{lab}/state/servers/here", f"{tmp}/home/lab"):   # end the two runners, and any job still there
            stop(d)
        if "--keep" in argv:
            print(f"Left for you: {tmp}")
        else:
            shutil.rmtree(tmp, ignore_errors=True)
    sys.exit(rc)


def stop(d):
    try:
        jobs = store.load(f"{d}/queue/queue.json", {"jobs": {}})["jobs"].values()
        pids = [store.load(f"{d}/queue/heartbeat.json", {}).get("pid")] + [a["pid"] for j in jobs for a in j["attempts"] if a.get("pid")]
    except (OSError, ValueError):
        return
    for p in filter(None, pids):
        try:
            os.killpg(p, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass


def inside():
    from . import api, labq, ops, remote
    bad, t0 = [], time.time()

    def check(what, ok, more=""):
        print(f"{'ok  ' if ok else 'FAIL'} {what}" + (f"   {more}" if not ok else ""), flush=True)
        if not ok:
            bad.append(what)

    def do(name, who="human", /, **a):
        if who != "human" and name != "add_task":   # an agent reads what humans changed before it writes; that it has to is tested with add_task
            for x in ["queue", *(store.load(f"{d}/proposal.json")["id"] for d in store.proposal_dirs())]:
                api.do("read_scope", who, {"scope": x})
        r = api.do(name, who, a, background=False)
        if isinstance(r, ops.Op):
            if r.state != "done":
                raise RuntimeError(f"{name}: {r.state} {r.error}")
            return r.message
        return r

    def refused(name, who="human", /, **a):
        try:
            do(name, who, **a)
        except (store.Refused, RuntimeError) as e:
            return str(e)
        return ""

    def wait(names, states=("done", "failed", "cancelled"), limit=60):
        end = time.time() + limit
        while time.time() < end:
            for s in ("here", "far"):
                remote.call(ops.Op("server", "x"), store.find_server(s), {"op": "state"})
            v = {i["name"]: i for i in api.item_views()}
            if all(v[n]["state"] in states for n in names):
                return v
            time.sleep(0.5)
        raise RuntimeError(f"still {[(n, v[n]['label'], v[n]['blocked']) for n in names if v[n]['state'] not in states]} after {limit} s")

    cli = lambda *a: subprocess.run([sys.executable, f"{store.ROOT}/lab.py", *a], capture_output=True, text=True, timeout=60)
    store.write(f"{store.COMMON}/methods/train.py", TRAIN)
    store.write(f"{store.COMMON}/analysis/fig.py", FIGURE)

    # ---- servers
    check("an agent cannot add a server", "human" in refused("set_server", "agent", name="x", values={"type": "local"}, new=True))
    do("set_server", name="here", new=True, values={"type": "local", "slots": 3, "setup": "export MARK=mark_here"})
    do("set_server", name="far", new=True, values={"type": "ssh", "host": "me@nowhere", "dir": "~/lab", "gpus": "1", "slots": 2, "setup": "# comment\nexport MARK=mark_far"})
    check("queueing without git is refused with the remedy", "lab.py init" in refused("sync_code", name="far"))
    out = cli("init")
    check("lab.py init", out.returncode == 0 and store.has_git(), out.stderr)
    check("no contact yet: the message says what to do", "start-runner" in refused("refresh_server", name="far"))
    check("connection test", "Python" in do("test_server", name="far"))
    do("start_runner", name="far")
    do("start_runner", name="here", here=True)
    check("two runners", {s["name"]: s["heartbeat_age"] is not None for s in api.state()["servers"]} == {"here": True, "far": True})
    check("the lab's repository uses SHA-256, as AutoLab's does", store.git("rev-parse", "--show-object-format") == "sha256")
    check("servers.json stays out of git", "servers.json" not in store.git("ls-files"))

    # ---- a study, written by an agent
    os.makedirs(f"{store.COMMON}/repos/tool")
    store.write(f"{store.COMMON}/repos/tool/v.txt", "one")
    store.git("init", "-q", cwd=f"{store.COMMON}/repos/tool")
    store.write(f"{store.COMMON}/methods/data.bin", "x" * 6_000_000)
    p = do("add_proposal", title="Does gain help?", type="design")["id"]
    check("an agent must read a human's change first", "not read" in refused("add_task", "agent", proposal=p, title="First"))
    do("read_scope", "agent", scope=p)
    t = do("add_task", "agent", proposal=p, title="First", objective="Find out")["id"]
    check("an item without documentation is refused", "Document" in refused("add_item", "agent", name="a_s1", command="true"))
    item = lambda name, command, **k: do("add_item", "agent", name=name, command=command, doc="What it does.", **{"task": t, "est_min": 1, **k})["id"]
    for arm, gain in (("a", 0), ("b", 0.3)):
        for s in (1, 2):
            item(f"{arm}_s{s}", f"python3 methods/train.py {gain} {s}", server="far" if s == 2 else "")
    do("add_smoke", "agent", id="b_s1", command="python3 methods/train.py 0.3 1")
    item("boom", "echo Traceback; cat /proc/self/oom_score_adj; exit 3", task=None)
    item("proof", "echo 1 > $OUT/end.json; exit 5", task=None, expects="end.json")
    item("noproof", "true", task=None, expects="end.json", server="far")
    item("slow", "sleep 60", task=None, timeout_s=2, server="far")
    item("after", "cat $RUNS/a_s1/results.json; cat $CODE/common/repos/tool/v.txt", needs=["a_s1"], task=None)
    item("child", "trap '' TERM; echo ready; sleep 60 & sleep 60; sleep 60", task=None)
    item("killed", "kill -9 $$", task=None)
    cli("watch", "--once")   # from here on it reports what finishes
    do("set_autostart", on=True, server="here")
    do("set_autostart", on=True, server="far")
    do("enqueue", "agent", items=["smoke_b_s1", "a_s1", "a_s2", "b_s1", "b_s2", "after", "boom", "proof", "killed"])
    check("code reached both servers, each large file is left out",
          all(os.path.isdir(f"{d}/code/current/common/methods") and not os.path.exists(f"{d}/code/current/common/methods/data.bin") for d in (f"{store.STATE}/servers/here", f"{os.environ['FAKE_HOME']}/lab")))
    v = wait(["smoke_b_s1", "a_s1", "a_s2", "b_s1", "b_s2", "after", "boom", "proof", "killed"])
    check("runs finish on both servers", all(v[n]["state"] == "done" for n in ("a_s1", "a_s2", "b_s1", "b_s2", "smoke_b_s1", "after")), {n: x["label"] for n, x in v.items()})
    check("a crash is told from a success that ends with an error code", (v["boom"]["label"], v["proof"]["state"]) == ("FAILED: CRASHED", "done"))
    check("a killed run says so, and names memory only if the kernel reports it", v["killed"]["label"].startswith("FAILED: KILLED")
          and [labq.why_failed("137", *x) for x in ((1, 2), (2, 2), (None, None))] == ["KILLED, OUT OF MEMORY", "KILLED", "KILLED"], v["killed"]["label"])
    out = cli("watch")
    check("lab.py watch reports finished items, with their tasks, and once", out.returncode == 0 and f"a_s1 on here {t}" in out.stdout and "a_s1" in store.read(f"{store.STATE}/watch_seen.json"), out.stdout[-300:] + out.stderr[-300:])
    ram = remote.cached("here")["state"]["stats"]["ram_gb"]
    check("memory: not more than the machine has", 0 < ram[0] <= ram[1] <= max(x[1] for x in labq.memory()) and ram[1] == min(x[1] for x in labq.memory()), ram)
    log = lambda n: api.log_of(v[n]["id"])["text"]
    mine = store.read("/proc/self/oom_score_adj").strip()
    check("jobs are the first to be ended when memory runs out, the lab is not", not mine or str(labq.OOM_ADJ) in log("boom").split() and int(mine) < labq.OOM_ADJ, log("boom"))
    check("setup commands and GPUs of the server", "mark_far 1" in log("a_s2") and "mark_here" in log("a_s1"), log("a_s2"))
    check("an item reads results of another and the synced repository", "gain" in log("after") and "one" in log("after"), log("after"))
    check("the smoke test ran before its item", v["smoke_b_s1"]["attempts"][0]["end"] <= v["b_s1"]["attempts"][0]["start"])

    # ---- results, tests, figures
    do("add_hypothesis", "agent", task=t, text="Gain helps")
    do("set_test", "agent", task=t, id="gain", command='python3 tests/compare.py "helps | B beats A | a_s1,a_s2 | b_s1,b_s2 | > 0 | metric=ok | unit=pp | scale=100"', hypothesis="H1", results=["helps"], doc="Reads both.")
    do("set_artifact", "agent", task=t, title="Figure", file="fig.svg", command="python3 analysis/fig.py $TASK", doc="Shows nothing.")
    do("pull_results", "agent", task=t)
    d = store.find_task(t)
    r = store.load(f"{d}/test_results.json")["gain"]["results"][0]
    check("the test passes, after a pull, with all data", r["verdict"] == "pass" and r["finished"] and 20 < r["value"] < 40, r)
    check("checkpoints stay on the server", os.path.exists(f"{store.RUNS}/a_s2/results.json") and not os.path.exists(f"{store.RUNS}/a_s2/model.pt"))
    do("update_figures", "agent", task=t)
    check("figures are drawn", os.path.exists(f"{d}/fig.svg"))
    made = do("create_script", "agent", kind="test", name="mine")
    check("script from the template", os.path.exists(f"{store.COMMON}/tests/mine.py") and "tests/mine.py" in made["command"])
    n = do("add_task", "agent", proposal=p, title="Second")["id"]
    do("set_test", "agent", task=n, id="mine", command=made["command"], doc="x")
    check("an unfinished script gives no result, and says why", "mine" in refused("run_tests", task=n) and "still the template" in store.load(f"{store.find_task(n)}/test_results.json")["mine"]["error"])

    # ---- between servers, and what goes wrong
    item("far_after", "cat $RUNS/a_s1/model.pt", needs=["a_s1"], server="far", task=None)
    check("results on another server: refused, with the remedy", "copy-results" in refused("enqueue", "agent", items=["far_after"]))
    do("copy_results", "agent", id="a_s1", server="far")
    do("enqueue", "agent", items=["far_after", "noproof", "slow", "child"])
    v = wait(["far_after", "child"], ("done", "running", "failed"))
    v = wait(["child"], ("running",))
    pid = v["child"]["attempts"][-1]["pid"]
    do("stop_item", "agent", id="child")
    check("stop", api.view_of("child")["state"] == "stopped")
    do("resume_item", "agent", id="child")
    check("an item that runs cannot move", "runs" in refused("move_items", "agent", items=["child"], server="far"))
    do("cancel_item", "agent", id="child")
    v = wait(["far_after", "noproof", "slow", "child"])
    check("copied results can be used there", v["far_after"]["state"] == "done", v["far_after"]["label"])
    check("NO RESULT, TIMEOUT, CANCELLED", [v[n]["label"] for n in ("noproof", "slow", "child")] == ["FAILED: NO RESULT", "FAILED: TIMEOUT", "CANCELLED"], [v[n]["label"] for n in ("noproof", "slow", "child")])
    check("a cancelled run leaves no process, even one that ignores the request to end", labq.mark(pid) is None and not subprocess.run(["pgrep", "-g", str(pid)], capture_output=True).stdout)
    item("hog", "sleep 60", task=None, ram_gb=100000)
    item("modest", "true", task=None, ram_gb=0.001)
    item("last", "true", task=None)
    do("enqueue", "agent", items=["hog", "modest", "last"])
    v = wait(["hog"], ("running",))
    time.sleep(3 * labq.TICK_S)
    v = wait(["hog"], ("running",))
    check("an item waits while its expected memory is not free, and nothing overtakes it", "memory" in (v["modest"]["held"] or "") and v["last"]["state"] == "queued", v["modest"])
    do("cancel_item", id="hog")
    v = wait(["hog", "modest", "last"])
    check("and starts by itself once it is", v["modest"]["state"] == v["last"]["state"] == "done")
    do("set_autostart", on=False, server="far")
    do("set_autostart", on=False, server="here")
    store.write(f"{store.COMMON}/repos/tool/v.txt", "two")
    do("sync_code", "agent", name="far")
    check("a change in a copied repository gives a new snapshot", store.read(f"{os.environ['FAKE_HOME']}/lab/code/current/common/repos/tool/v.txt") == "two")
    do("enqueue", "agent", items=["a_s1", "a_s2"])
    do("move_items", "agent", items=["a_s1"], server="far")
    x = api.view_of("a_s1")
    check("a waiting item moves", x["on"] == "far" and x["state"] == "queued" and "a_s1" not in remote.cached("here")["state"]["order"])
    do("set_default_server", name="here", move_all=True)
    check("run everything here", all(api.view_of(n)["on"] == "here" for n in ("a_s1", "a_s2")) and api.view_of("slow")["server"] == "" and not remote.cached("far")["state"]["order"])
    do("run_now", "agent", id="a_s2")
    v = wait(["a_s2"])
    check("a repeated run gets its own folder, across servers", [(a["k"], a["server"]) for a in v["a_s2"]["attempts"]] == [(1, "far"), (2, "here")], v["a_s2"]["attempts"])
    check("order: an item cannot come before what it needs", "later" in (do("enqueue", "agent", items=["after"]) and "") + refused("commit_queue", "agent", order=["after", "a_s1"], rev=remote.cached("here")["state"]["rev"], server="here"))
    do("cancel_item", id="a_s1")
    do("backlog_item", id="after")
    do("enqueue", "agent", items=["a_s1", "boom", "proof"])
    remote.by_mail(ops.Op("server", "x"), store.find_server("here"), {"op": "run", "name": "boom"})   # the queue moves on, and the lab has not heard of it
    out = cli("first", "proof")
    check("lab.py first, when the queue changed meanwhile", out.returncode == 0 and remote.cached("here")["state"]["order"] == ["proof", "a_s1"], out.stderr[-300:])
    check("lab.py first refuses an item that does not wait", "Not waiting" in cli("first", "slow").stderr or "not on this server" in cli("first", "slow").stderr)
    for n in ("a_s1", "proof"):
        do("backlog_item", id=n)
    wait(["boom"])
    check("an unknown hypothesis is named", "no hypothesis H9" in refused("set_test", "agent", task=t, id="gain", command="true", hypothesis="H9"))
    nested = f"{store.RUNS}/a_s1/nested.json"
    store.write(nested, json.dumps({"m": {"within_0.1_pct": 0.9, "l": [{"x": 3}]}, "m.l": {"y": 1}}))
    env = {**os.environ, "RUNS": store.RUNS}
    out = subprocess.run([sys.executable, f"{store.COMMON}/tests/value_check.py", *(f"{k} | t | a_s1 | {k} | = {x} | file=nested.json" for k, x in (("m.within_0.1_pct", 0.9), ("m.l.0.x", 3), ("m.l.y", 1))),
                          "none | t | a_s1 | m.l.7.x | = 3 | file=nested.json"], capture_output=True, text=True, env=env).stdout
    check("value_check: names with dots, lists, and a missing number", out.count("PASS") == 3 and "has no number m.l.7.x" in out, out)
    os.remove(nested)

    # ---- humans and agents
    do("set_edit_mode", scope=p, on=True)
    check("a human keeps agents out", "keeps agents out" in refused("set_task", "agent", id=t, field="title", value="x"))
    do("set_edit_mode", scope=p, on=False)
    tj = f"{d}/task.json"
    with open(tj, "a") as f:
        f.write(" ")
    check("a file changed by hand is noticed", any(x["path"].endswith("task.json") for x in store.tampered()) and "without the API" in refused("set_task", "agent", id=t, field="title", value="x"))
    do("resolve_tampered", path=os.path.relpath(tj, store.ROOT), accept=False)
    check("and can be reverted", not store.tampered())
    for a in (["list"], ["show", "queue"], ["servers"], ["actions"], ["show", t], ["watch", "--once"], ["log", "a_s1"], ["instructions", t]):
        r = cli(*a)
        check("lab.py " + " ".join(a), r.returncode == 0 and r.stdout.strip(), r.stderr[-300:])

    # ---- notes for agents: "Send now" and "Wait 3 min longer" concern one note
    one, two = f"{t}/agents", "P1/agents"
    write = lambda x, text: store.record("human", p, x[:-len("/agents")].replace("/", " ") + " notes for agents", "", text)
    due = lambda x: store.notify()["due"].get(x)
    write(one, "first")
    write(two, "second")
    do("delay_notes", note=two)
    later = due(two)
    do("send_notes", note=one)
    check("Send now sends one note, the others keep their time", (due(one), due(two)) == (0, later) and later > time.time() + 300, store.notify()["due"])
    write(one, "changed")
    check("a note changed after Send now waits again", due(one) > time.time() + 100)
    store.dump(f"{store.STATE}/notify.json", {"send": 10 ** 6})
    check("a mark of an older version does not send every note", due(one) > 0 and due(two) > 0)

    # ---- website
    site = subprocess.Popen([sys.executable, f"{store.ROOT}/lab.py", "serve", "--port", "18765"], stdout=subprocess.PIPE, text=True)
    try:
        url = site.stdout.readline().split()[0]

        def get(path, data=None, **h):
            try:
                with urllib.request.urlopen(urllib.request.Request(url + path, data, {k.replace("_", "-"): x for k, x in h.items()}), timeout=20) as r:
                    return r.status, r.read()
            except urllib.error.HTTPError as e:
                return e.code, e.read()
        check("website: page and state", get("/")[0] == 200 and len(json.loads(get("/api/state")[1])["servers"]) == 2)
        body = json.dumps({"action": "refresh_files", "args": {}}).encode()
        check("website: other sites and hosts are refused", get("/api/do", body)[0] == 403 and get("/", Host="evil.example")[0] == 403 and get("/api/do", body, X_Lab="1")[0] == 200)
        check("website: files of the lab only", get(f"/file?p={store.COMMON}/tests/compare.py")[0] == 200 and get("/file?p=/etc/passwd")[0] == 404 and get(f"/file?p={store.ROOT}/.git/config")[0] == 404)
    finally:
        site.terminate()
        site.wait()
    print(f"\n{f'{len(bad)} FAILED: ' + '; '.join(bad) if bad else 'Everything works.'}  ({time.time() - t0:.0f} s)", flush=True)
    os._exit(1 if bad else 0)
