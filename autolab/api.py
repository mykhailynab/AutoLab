"""The one API behind the website and the command line: what can be read, and every change that can be made.

``ACTIONS[name](ctx, **args)`` makes a change. ``ctx.who`` is ``human`` or an agent's name; the rules are in
:mod:`store`. Quick changes return at once. Long ones return an operation (:mod:`ops`) that can be watched and cancelled.
"""

import glob
import json
import os
import re
import time

from .labq import digest
from . import media, ops, remote, store, updates
from .store import COMMON, PROPOSALS, ROOT, RUNS, STATE, Refused, dump, guard, load, project, read, record, save_managed

ACTIONS: dict = {}
ACTIVE = ("running", "stopped", "cancelling")
TASK_ORDER = ("failed", "running", "cancelling", "stopped", "queued", "backlog", "cancelled")
LABEL = {"failed": "FAILED", "running": "IN PROGRESS", "cancelling": "CANCELLING", "stopped": "STOPPED", "queued": "IN QUEUE",
         "backlog": "BACKLOG", "cancelled": "CANCELLED", "done": "DONE"}


class Ctx:
    def __init__(self, who, background):
        self.who, self.background, self.pending = who, background, []

    def op(self, kind, label, fn, lane="net", subject=None, command=None):
        o = ops.Op(kind, label, lane, subject, command, echo=not self.background)
        if self.background:
            return ops.submit(o, fn)
        if self.pending is None:  # already past the locked part: run it now
            return ops.submit(o, fn, background=False)
        self.pending.append((o, fn))
        return o

    def run_pending(self):
        """Foreground only: long operations start after the store lock is released."""
        todo, self.pending = self.pending, None
        for o, fn in todo:
            ops.submit(o, fn, background=False)


def action(fn):
    ACTIONS[fn.__name__] = fn
    return fn


def slug(s):
    return re.sub(r"[^a-z0-9]+", "_", s.lower()).strip("_")[:40] or "untitled"


# ======================================================================================================= reading

def doc_view(kind, id, tdir=None):
    p = store.doc_path(kind, id, tdir)
    return {"path": p, "mtime": os.path.getmtime(p)} if os.path.exists(p) else None


def records():
    """Item name -> {server: that server's record of it}, for every server that ever had it."""
    out = {}
    for srv in store.servers(removed=True):
        for n, j in remote.jobs_on(srv["name"]).items():
            out.setdefault(n, {})[srv["name"]] = j
    return out


def current(recs):
    """(server, record) that tells the state of an item: where it runs or waits now, else where it ran last. ('', {}) if no server knows it."""
    last = lambda j: max([a.get("end") or a.get("start") or 0 for a in j.get("attempts", []) if not a.get("copied_from")], default=0)
    rank = lambda j: (j["state"] in ACTIVE, j["state"] == "queued", last(j))
    return max(recs.items(), key=lambda x: rank(x[1]), default=("", {}))


def attempts_of(recs):
    """Every attempt on any server, the oldest first, each with its server. A copy on another server is not listed again while the original is known."""
    out = {}
    for name, j in recs.items():
        for a in j.get("attempts", []):
            if a["k"] not in out or out[a["k"]].get("copied_from"):
                out[a["k"]] = {**a, "server": a.get("copied_from") or name}
    return [out[k] for k in sorted(out)]


def item_view(it, recs, pulled, types):
    """An item with its live state. ``server``: as set ("" = the default one); ``on``: where it runs, waits or ran last, else where it would run."""
    on, j = current(recs)
    a = attempts_of(recs)
    last = a[-1] if a else {}
    st = j.get("state") or "backlog"
    label = "RUNNING" if st == "running" else "QUEUED" if st == "queued" else LABEL.get(st, st.upper())
    stale = st == "queued" and j.get("digest") not in (None, digest(it))
    if stale:
        label = "QUEUED, SERVER HAS AN OLD VERSION"
    if st == "failed":
        label = f"FAILED: {j.get('reason') or 'UNKNOWN'}"
    if st == "backlog" and j.get("was_cancelled"):
        label = "CANCELLED, backlogged"
    plain = f"{RUNS}/{it['name']}"
    chosen = os.path.basename(os.readlink(plain))[1:] if os.path.islink(plain) else None
    fresh = [x for x in a if x.get("end") and str(x["k"]) not in pulled.get(it["name"], {})]
    there = lambda x: types.get(x["server"]) == "ssh"
    return {**it, "server": it.get("server") or "", "on": on or store.server_of(it), "doc": doc_view("item", it["name"]), "state": st, "label": label, "stale": stale,
            "blocked": j.get("blocked"), "held": j.get("held"), "attempts": a, "used_s": last.get("used_s"), "ram_gb_now": j.get("ram_gb_now"), "chosen": chosen, "here": os.path.isdir(plain),
            "unpulled": [x["k"] for x in fresh if there(x)], "untested": [x["k"] for x in fresh if not there(x)]}   # untested: of this computer, not seen by the tests yet


def item_views():
    """Every item with its live state, the tasks that use it, and its notes and messages."""
    recs, pulled, types = records(), load(f"{STATE}/pulled.json", {}), {x["name"]: x["type"] for x in store.servers(removed=True)}
    said, notes = load(messages_file(f"{ROOT}/queue"), []), load(store.ITEM_NOTES, {})
    used = {}
    for t in sorted((load(f"{x}/task.json") for d in store.proposal_dirs() for x in store.task_dirs(d)), key=lambda t: [int(n) for n in re.findall(r"\d+", t["id"])]):
        for i in t["items"]:
            used.setdefault(i, []).append(t["id"])
    return [{**item_view(i, recs.get(i["name"], {}), pulled, types), "tasks": used.get(i["id"], []), "notes": "", "agent_notes": "", **notes.get(i["name"], {}),
             "messages": [m for m in said if m["about"] == i["name"]]} for i in store.items() if not i.get("deleted")]


def view_of(ref):
    """One item with its live state."""
    v = next((i for i in item_views() if ref in (i["id"], i["name"])), None)
    if not v:
        raise Refused(f"There is no queue item {ref}.")
    return v


def task_state(t, by_id):
    """(state, label). The most urgent state among the items; DONE needs every item done and the results analysed."""
    if not t.get("implemented", True):
        return "not_implemented", "NOT IMPLEMENTED"
    its = [by_id[i] for i in t["items"] if i in by_id and by_id[i]["kind"] != "smoke"]
    states = [i["state"] for i in its]
    for s in TASK_ORDER:
        if s in states:
            if s == "failed":
                return s, next(i["label"] for i in its if i["state"] == s)
            if s in ("queued", "backlog") and t.get("backlogged"):
                return "backlog", "BACKLOG"
            if s == "backlog" and any(i["label"].startswith("CANCELLED") for i in its if i["state"] == s):
                return s, "CANCELLED, backlogged"
            return s, LABEL[s]
    if not its and t.get("backlogged"):
        return "backlog", "BACKLOG"
    ended = max([a.get("end") or 0 for i in its for a in i["attempts"]], default=0)
    if (t.get("analysed_at") or 0) < ended or t.get("analysed_at") is None:
        return "not_analysed", "DONE, NOT ANALYSED"
    return "done", "DONE"


def files_of(tdir, pattern):
    base = tdir if not pattern.startswith("/") else ""
    return sorted(glob.glob(os.path.join(base, os.path.expandvars(pattern.replace("$RUNS", RUNS).replace("$PROJECT", project())))))


def task_view(tdir, by_id, said=()):
    t = load(f"{tdir}/task.json")
    h, res = store.human(tdir), load(f"{tdir}/test_results.json", {})
    state, label = task_state(t, by_id)
    rerun = {i["name"] for i in by_id.values() if i.get("needs_rerun")}
    results = {}
    for cmd in t["tests"]:
        r = res.get(cmd["id"])
        if not r:
            continue
        stale = sorted(rerun & set(r.get("inputs", [])))
        ends = {i["name"]: max([a.get("end") or 0 for a in i["attempts"]], default=0) for i in by_id.values()}
        newer = [n for n in r.get("inputs", []) if ends.get(n, 0) > r["ran_at"]]
        why = ("the command was changed after this run" if r.get("ran", cmd["command"]) != cmd["command"] else
               f"{', '.join(stale)} needs a rerun" if stale else f"new results of {', '.join(newer)}" if newer else None)
        for x in r.get("results", []):
            results[x["id"]] = {**x, "command": cmd["id"], "ran_at": r["ran_at"], "changed_at": r.get("changed", {}).get(x["id"]), "outdated": why}
        if r.get("error"):
            results.setdefault("!" + cmd["id"], {"id": "!" + cmd["id"], "command": cmd["id"], "error": r["error"], "ran_at": r["ran_at"], "changed_at": r.get("changed", {}).get("!error")})
    arts = []
    for a in t["artifacts"]:
        fs = files_of(tdir, a["file"])
        arts.append({**a, "doc": doc_view("artifact", a["title"], tdir), "files": [{"path": os.path.realpath(f), "name": os.path.basename(f), "mtime": os.path.getmtime(f),
                                     "size": os.path.getsize(f), "dims": media.size(f, os.path.getmtime(f))} for f in fs]})
    readme = os.path.join(tdir, t.get("readme") or "README.md")
    return {**t, "dir": os.path.relpath(tdir, ROOT), "state": state, "label": label, "human_abstract": h["abstract"],
            "messages": [m for m in said if m["about"].split()[0] == t["id"]],
            "abstract": read(f"{tdir}/ABSTRACT.md"), "notes": h["notes"], "agent_notes": h["agents"], "results": results, "artifacts": arts,
            "tests": [{**c, "doc": doc_view("test", c["id"], tdir)} for c in t["tests"]],
            "readme_path": os.path.realpath(readme) if os.path.exists(readme) else None,
            "readme_missing": bool(t.get("readme")) and not os.path.exists(readme),
            "readme_mtime": os.path.getmtime(readme) if os.path.exists(readme) else None}


def schedule(its, srv):
    """Approximate start and end time of what runs and waits on one server, assuming that its queue runs in order."""
    s = remote.cached(srv["name"])["state"]
    if not s:
        return {}
    by, now, out, ends = {i["name"]: i for i in its}, time.time(), {}, []
    for i in its:
        if i["on"] == srv["name"] and i["state"] == "running":
            ends.append(now + max((i.get("est_min") or 15) * 60 - (i["used_s"] or 0), 60))
            out[i["id"]] = [i["attempts"][-1].get("start"), ends[-1]]
    if s["autostart"]:
        slots = max(1, int(srv["slots"] or 1))
        for n in s["order"]:
            if n in by:
                ends.sort()
                t = ends.pop(0) if len(ends) >= slots else now
                ends.append(t + (by[n].get("est_min") or 15) * 60)
                out[by[n]["id"]] = [t, ends[-1]]
    return out


def server_views():
    """Every connection with its settings and the last known state of its queue."""
    out, default = [], store.default_server()
    for x in store.servers():
        c = remote.cached(x["name"])
        s = c["state"] or {}
        out.append({**x, "default": x["name"] == default, **{k: c[k] for k in ("ok_at", "tried_at", "error")},
                    **{k: s.get(k) for k in ("rev", "autostart", "stats", "heartbeat_age", "code", "time")}, "order": s.get("order") or [], "runs_on": s.get("host"),
                    "folder": x["dir"] if x["type"] == "ssh" else os.path.relpath(remote.local_dir(x), project()), "runner": remote.runner_command(x) if x["type"] == "local" else None})
    return out


def last_edits():
    """Proposal, task or ``queue`` -> time of its last change through the API."""
    out = {}
    for e in store.events():
        task = re.match(r"P\d+\.T\d+\b", e["what"])
        for k in [e["scope"]] + ([task.group()] if task else []):
            out[k] = max(out.get(k, 0), e["t"])
    return out


def notify_view():
    n = store.notify()
    return {"count": len(n["pending"]), "due": n["due"], "listening": n["listening"], "sent": n["sent"]}


def state():
    """Everything the page shows, except the text of the documents."""
    its = item_views()
    by_id = {i["id"]: i for i in its}
    props, edits = [], last_edits()
    for d in store.proposal_dirs():
        p = load(f"{d}/proposal.json")
        said = load(messages_file(d), [])
        tasks = [task_view(t, by_id, said) for t in store.task_dirs(d)]
        tasks.sort(key=lambda t: int(re.sub(r"\D", "", t["id"].split(".")[1]) or 0))
        for t in tasks:
            ran = [a.get("end") or a.get("start") or 0 for i in t["items"] if i in by_id for a in by_id[i]["attempts"]]
            t["edited"] = max([edits.get(t["id"], 0), t["readme_mtime"] or 0] + ran)
        docs = [{"name": n, "path": f"{d}/{n}", "mtime": os.path.getmtime(f"{d}/{n}")} for n in store.DOCS if os.path.exists(f"{d}/{n}")]
        props.append({**p, "dir": os.path.relpath(d, ROOT), "spec": read(f"{d}/SPEC.md"), "notes": read(f"{d}/NOTES.md"), "agent_notes": read(f"{d}/NOTES_FOR_AGENTS.md"), "docs": docs, "tasks": tasks,
                      "messages": [m for m in said if m["about"] == p["id"]],
                      "edited": max([edits.get(p["id"], 0)] + [x["mtime"] for x in docs] + [t["readme_mtime"] or 0 for t in tasks])})
    sched = {k: v for x in store.servers() for k, v in schedule(its, x).items()}
    for i in its:
        i["when"] = sched.get(i["id"])
    glob_docs = [{"name": n, "path": p, "mtime": os.path.getmtime(p)} for n, p in
                 (("Procedure", f"{ROOT}/PROCEDURE.md"), ("How results are measured", f"{ROOT}/MEASURING.md"), ("How to add things by hand", f"{ROOT}/docs/HOWTO.md"),
                  ("Servers", f"{ROOT}/docs/SERVERS.md")) if os.path.exists(p)]
    props.sort(key=lambda p: int(p["id"][1:]))
    return {"proposals": props, "items": its, "updates": updates.view(props, its, glob_docs, store.events()), "docs": glob_docs, "locks": store.locks(),
            "tampered": [{**t, "scope": store.scope_of(t["path"])} for t in store.tampered()],
            "ops": [o.view() for o in ops.OPS.values()],
            "servers": server_views(), "in_container": remote.in_container(), "git": store.has_git(), "title": store.config()["title"],
            "project_root": project(), "root": ROOT, "notify": notify_view()}


# ====================================================================================== proposals and their text

@action
def add_proposal(ctx, title, type):
    if type not in ("design", "discovery"):
        raise Refused("The type is design or discovery.")
    if not title.strip():
        raise Refused("Give the proposal a title.")
    ids = [int(load(f"{d}/proposal.json")["id"][1:]) for d in store.proposal_dirs()]
    pid, d = f"P{max(ids, default=0) + 1}", f"{PROPOSALS}/{slug(title)}"
    if os.path.exists(d):
        raise Refused(f"{d} already exists.")
    save_managed(f"{d}/proposal.json", json.dumps({"id": pid, "type": type, "title": title.strip(), "status": "DRAFT",
                 "conclusion": "", "success_criteria": ""}, indent=1, ensure_ascii=False) + "\n")
    save_managed(f"{d}/SPEC.md", "")
    for n in store.DOCS:
        store.write(f"{d}/{n}", f"# {title.strip()}: {n[:-3].lower()}\n")
    record(ctx.who, pid, f"added proposal “{title}”")
    if ctx.who != "human":
        store.mark_read(ctx.who, pid)
    return {"id": pid}


@action
def set_proposal(ctx, id, field, value):
    d = store.find_proposal(id)
    if field in ("spec", "notes", "agent_notes"):
        guard(ctx.who, id, human_only=True)
        path = f"{d}/{dict(spec='SPEC', notes='NOTES', agent_notes='NOTES_FOR_AGENTS')[field]}.md"
        old = read(path)
        save_managed(path, value.rstrip() + "\n")
    elif field in ("title", "status", "conclusion", "success_criteria", "type"):
        guard(ctx.who, id)
        if field == "status" and value not in store.STATUSES:
            raise Refused(f"Status is one of {', '.join(store.STATUSES)}.")
        if field == "type" and value not in ("design", "discovery"):
            raise Refused("The type is design or discovery.")
        p = load(f"{d}/proposal.json")
        old, p[field] = p[field], value
        save_managed(f"{d}/proposal.json", json.dumps(p, indent=1, ensure_ascii=False) + "\n")
    else:
        raise Refused(f"A proposal has no field {field}.")
    if old != value:
        record(ctx.who, id, f"{id} {field.replace('agent_notes', 'notes for agents')}", old, value, private=field == "notes")
    return {}


# ------------------------------------------------------------------------------ messages of agents, shown under the notes

MESSAGE_MAX = 500


def messages_file(pdir):
    return f"{pdir}/messages.json"


@action
def add_message(ctx, about, text):
    """A short message to the human, shown under a note field until it is dismissed. ``about``: P2, P2.T10, "P2.T10 H2" or a queue item."""
    if ctx.who == "human":
        raise Refused("Messages are written by agents; use the notes.")
    text, (where, *hyp) = text.strip(), about.split() or [""]
    if not text or len(text) > MESSAGE_MAX:
        raise Refused(f"A message has 1 to {MESSAGE_MAX} characters; this one has {len(text)}. Put details in the README.")
    if not re.match(r"P\d+(\.|$)", where):
        where, pid, d = store.find_item(store.items(), where)["name"], "queue", f"{ROOT}/queue"
    else:
        pid = where.split(".")[0]
        d = store.find_proposal(pid)
    if pid == "queue":
        hyp = []
    elif "." in where:
        ids = [x["id"] for x in load(f"{store.find_task(where)}/task.json")["hypotheses"]]
        if len(hyp) > 1 or hyp and hyp[0] not in ids:
            raise Refused(f"{where} has no hypothesis {' '.join(hyp)}.")
    elif hyp:
        raise Refused('Name a proposal (P2), a task (P2.T10) or a hypothesis ("P2.T10 H2").')
    ms = load(messages_file(d), [])
    n = max([m["id"] for m in ms] + [load(f"{STATE}/last_message.json", 0)]) + 1
    dump(f"{STATE}/last_message.json", n)
    dump(messages_file(d), ms + [{"id": n, "t": time.time(), "who": ctx.who, "about": " ".join([where, *hyp]), "text": text}])
    record(ctx.who, pid, f"message on {about}", None, text)
    return {"id": n}


@action
def dismiss_message(ctx, proposal, id):
    """Remove a message; ``proposal``: P2, or queue for a message on an item. Agents remove only their own, once they no longer hold."""
    p, id = messages_file(f"{ROOT}/queue" if proposal == "queue" else store.find_proposal(proposal)), int(id)
    ms = load(p, [])
    if ctx.who != "human" and any(m["id"] == id and m["who"] != ctx.who for m in ms):
        raise Refused("This message is from another agent.")
    dump(p, [m for m in ms if m["id"] != id])
    return {}


@action
def dismiss_updates(ctx, seen):
    """Remove updates from the list at the top of the page. ``seen``: {key: time}, as in ``state()["updates"]``."""
    if ctx.who != "human":
        raise Refused("Only a human dismisses updates.")
    updates.dismiss(seen)
    return {}


# ======================================================================================================== tasks

TASK_FIELDS = {"title": str, "objective": str, "spec_ref": str, "readme": str, "instructions": str, "implemented": bool,
               "backlogged": bool, "auto_tests": bool, "auto_figures": bool, "auto_pull": bool, "pull_every_min": (int, float)}
NEW_TASK = {"title": "", "objective": "", "spec_ref": "", "implemented": False, "backlogged": False, "analysed_at": None,
            "readme": "README.md", "instructions": "", "items": [], "hypotheses": [], "tests": [], "artifacts": [],
            "auto_tests": True, "auto_figures": False, "auto_pull": False, "pull_every_min": 30}


def edit_task(ctx, id, what, fn, human_only=False):
    """Load a task, let ``fn(task)`` change it, save it, note the change. ``fn`` returns ``(old, new)`` or None."""
    scope = id.split(".")[0]
    guard(ctx.who, scope, human_only)
    d = store.find_task(id)
    t = load(f"{d}/task.json")
    old, new = fn(t) or (None, None)
    save_managed(f"{d}/task.json", json.dumps(t, indent=1, ensure_ascii=False) + "\n")
    if old is None or old != new:
        record(ctx.who, scope, f"{id} {what}", old, new)
    return t


@action
def add_task(ctx, proposal, title, objective="", spec_ref="", implemented=False, instructions=""):
    d = store.find_proposal(proposal)
    guard(ctx.who, proposal)
    if not title.strip():
        raise Refused("Give the task a title.")
    n = 1 + max([int(load(f"{t}/task.json")["id"].split(".T")[1]) for t in store.task_dirs(d)], default=0)
    tid, td = f"{proposal}.T{n}", f"{d}/tasks/T{n:02d}_{slug(title)}"
    save_managed(f"{td}/task.json", json.dumps({"id": tid, **NEW_TASK, "title": title.strip(), "objective": objective,
                 "spec_ref": spec_ref, "implemented": bool(implemented), "instructions": instructions}, indent=1, ensure_ascii=False) + "\n")
    save_managed(f"{td}/TASK_NOTES.md", store.human_text({"abstract": "", "notes": {}}))
    store.write(f"{td}/ABSTRACT.md", "")
    record(ctx.who, proposal, f"added task {tid} “{title}”")
    return {"id": tid}


@action
def set_task(ctx, id, field, value):
    if field in ("human_abstract", "agent_notes", "abstract"):
        guard(ctx.who, id.split(".")[0], human_only=field != "abstract")
        d = store.find_task(id)
        if field == "abstract":
            old = read(f"{d}/ABSTRACT.md")
            store.write(f"{d}/ABSTRACT.md", value.rstrip() + "\n")
        else:
            h = store.human(d)
            if field == "human_abstract":
                old, h["abstract"] = h["abstract"], value
            else:
                old, h["agents"][""] = h["agents"].get("", ""), value
            save_managed(f"{d}/TASK_NOTES.md", store.human_text(h))
        if old.strip() != value.strip():
            record(ctx.who, id.split(".")[0], f"{id} {dict(human_abstract='notes', agent_notes='notes for agents', abstract='abstract')[field]}", old, value, private=field == "human_abstract")
        return {}
    if field == "analysed":
        def fn(t):
            t["analysed_at"] = time.time() if value else None
        edit_task(ctx, id, "marked as analysed" if value else "marked as not analysed", fn)
        return {}
    if field not in TASK_FIELDS:
        raise Refused(f"A task has no field {field}.")
    if not isinstance(value, TASK_FIELDS[field]):
        raise Refused(f"{field} has the wrong type of value.")

    def fn(t):
        old, t[field] = t.get(field), value
        return old, value
    edit_task(ctx, id, field.replace("_", " "), fn)
    return {}


@action
def delete_task(ctx, id):
    """To ``state/trash``; server runs and shared queue items stay."""
    guard(ctx.who, id.split(".")[0], human_only=True)
    d = store.find_task(id)
    dst = f"{STATE}/trash/{int(time.time())}_{os.path.basename(d)}"
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    os.rename(d, dst)
    for f in ("task.json", "TASK_NOTES.md"):
        store.unseal(f"{d}/{f}")
    record(ctx.who, id.split(".")[0], f"deleted {id} (kept in {os.path.relpath(dst, ROOT)})")
    return {"message": f"Moved to {os.path.relpath(dst, ROOT)}."}


@action
def add_hypothesis(ctx, task, text, tests=()):
    if not text.strip():
        raise Refused("Write the hypothesis first.")
    new = {}

    def fn(t):
        n = 1 + max([int(h["id"][1:]) for h in t["hypotheses"]], default=0)
        new.update(id=f"H{n}", text=text.strip(), status="open", reason="", tests=list(tests))
        t["hypotheses"].append(new)
    edit_task(ctx, task, f"added H{1 + max([int(h['id'][1:]) for h in load(f'{store.find_task(task)}/task.json')['hypotheses']], default=0)}", fn)
    return {"id": new["id"]}


@action
def set_hypothesis(ctx, task, id, field, value):
    if field in ("note", "agent_note"):
        guard(ctx.who, task.split(".")[0], human_only=True)
        d = store.find_task(task)
        h = store.human(d)
        mine = h["notes" if field == "note" else "agents"]
        old, mine[id] = mine.get(id, ""), value
        save_managed(f"{d}/TASK_NOTES.md", store.human_text(h))
        if old.strip() != value.strip():
            record(ctx.who, task.split(".")[0], f"{task} {id} {'note' if field == 'note' else 'note for agents'}", old, value, private=field == "note")
        return {}

    def fn(t):
        h = next((h for h in t["hypotheses"] if h["id"] == id), None)
        if h is None:
            raise Refused(f"{task} has no hypothesis {id}.")
        if field == "status" and value not in store.VERDICTS:
            raise Refused(f"A verdict is one of {', '.join(store.VERDICTS)}.")
        if field not in ("text", "status", "reason", "tests"):
            raise Refused(f"A hypothesis has no field {field}.")
        old, h[field] = h[field], value
        return old, value
    edit_task(ctx, task, f"{id} {field}", fn)
    return {}


@action
def remove_hypothesis(ctx, task, id):
    def fn(t):
        t["hypotheses"] = [h for h in t["hypotheses"] if h["id"] != id]
    edit_task(ctx, task, f"removed {id}", fn)
    return {}


@action
def set_test(ctx, task, id, command, needs_full=False, hypothesis=None, results=(), doc=""):
    """Add or change a test command. ``results``: ids it reports, to show their names before the first run. ``doc``: its documentation."""
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", id or "") or not command.strip():
        raise Refused("A test needs an id (letters, digits, _ . -) and a command.")

    def fn(t):
        new = {"id": id, "command": command.strip(), "needs_full": bool(needs_full), "results": list(results)}
        old = next((x for x in t["tests"] if x["id"] == id), None)
        if not old:
            need_doc(ctx, doc)
        t["tests"] = [new if x["id"] == id else x for x in t["tests"]] + ([] if old else [new])
        if hypothesis:
            h = next((h for h in t["hypotheses"] if h["id"] == hypothesis), None)
            if not h:
                raise Refused(f"{task} has no hypothesis {hypothesis}. Give one id, for example H1.")
            h["tests"] = list(dict.fromkeys(h["tests"] + (list(results) or [id])))
        return old, new
    edit_task(ctx, task, f"test {id}", fn)
    if doc.strip():
        set_doc(ctx, "test", id, doc, task)
    return {}


@action
def remove_test(ctx, task, id):
    def fn(t):
        t["tests"] = [x for x in t["tests"] if x["id"] != id]
    edit_task(ctx, task, f"removed test {id}", fn)
    drop_doc("test", id, task)
    return {}


@action
def set_artifact(ctx, task, title, file, command="", kind="figure", needs_full=False, pull="", was=None, doc="", items=None):
    """Add or change (same title, or the one whose title ``was`` this) a figure, table or video. ``pull``: its path under the server's
    runs/, if made there. ``items``: the queue items (or registry runs) it uses, as a list or text; ``*`` matches several. Only those that the
    command and the paths do not name are needed. None keeps what is there."""
    if not title.strip() or not file.strip():
        raise Refused("An artifact needs a title and a file.")

    def fn(t):
        new = {"title": title.strip(), "file": file.strip(), "command": command.strip(), "kind": kind,
               "needs_full": bool(needs_full), "pull": pull.strip()}
        old = next((x for x in t["artifacts"] if x["title"] == (was or new["title"])), None)
        given = (old or {}).get("items", []) if items is None else re.split(r"[\s,]+", items.strip()) if isinstance(items, str) else list(items)
        if any(given):
            new["items"] = [x for x in given if x]
        if not old and not was:
            need_doc(ctx, doc)
        if was and not old:
            raise Refused(f"There is no figure, table or video called “{was}” any more.")
        if was and new["title"] != was and any(x["title"] == new["title"] for x in t["artifacts"]):
            raise Refused(f"“{new['title']}” exists already.")
        t["artifacts"] = [new if x is old else x for x in t["artifacts"]] + ([] if old else [new])
        return old, new
    edit_task(ctx, task, f"artifact “{title}”", fn)
    if was and was != title.strip():  # its documentation follows the new title
        a, b = (store.doc_path("artifact", x, store.find_task(task)) for x in (was, title.strip()))
        if a != b and os.path.exists(a):
            os.replace(a, b)
    if doc.strip():
        set_doc(ctx, "artifact", title.strip(), doc, task)
    return {}


@action
def remove_artifact(ctx, task, title):
    def fn(t):
        t["artifacts"] = [x for x in t["artifacts"] if x["title"] != title]
    edit_task(ctx, task, f"removed artifact “{title}” (the file stays)", fn)
    drop_doc("artifact", title, task)
    return {}


# ================================================================================================== documentation

DOC_FOR = {"item": "What it takes, what it does with it, what it writes, and how to read the result",
           "test": "What it reads (which files of which queue items), what it computes, what it writes, and how to read the verdict",
           "artifact": "What is drawn (axes, colours, one point or bar = what), from which data, and how to read it"}
SMOKE_DOC = """## What it does
The smoke test of `{name}`: a short version of the same command. It only checks that the code starts, runs and writes its files.

## How to read it
DONE means that `{name}` may start. FAILED means that something in the command or the code is broken: read the log. `{name}` then waits until this
passes, or until you override it. The numbers that it writes come from far too little data to mean anything.
"""


def need_doc(ctx, doc):
    """New things that agents add must be documented; a human can write the documentation later."""
    if ctx.who != "human" and not doc.strip():
        raise Refused("Document it: doc=@file.md or doc='text'. For a queue item: what it takes, does and writes, and how to read it. "
                      "For a test: also which queue items it reads and how it decides. For a figure: what is drawn and how to read it. See docs/HOWTO.md.")


def drop_doc(kind, id, task):
    p = store.doc_path(kind, id, store.find_task(task))
    if os.path.exists(p):
        os.remove(p)


@action
def set_doc(ctx, kind, id, text, task=None, base=None):
    """Write the documentation of a queue item (``id``: name or Q-number), or of a test (its id) or artifact (its title) of ``task``.
    Also possible while the item runs. ``base``: the text you started from; refused if someone changed it meanwhile."""
    if kind not in DOC_FOR:
        raise Refused("kind is item, test or artifact.")
    if kind == "item":
        id = store.find_item(store.items(), id)["name"]
        scope, tdir = "queue", None
    else:
        tdir, scope = store.find_task(task or ""), task.split(".")[0]
        if not any(x["id" if kind == "test" else "title"] == id for x in load(f"{tdir}/task.json")[kind + "s"]):
            raise Refused(f"{task} has no {kind} called {id}.")
    guard(ctx.who, scope)
    p = store.doc_path(kind, id, tdir)
    old = read(p)
    if base is not None and base.strip() != old.strip():
        raise Refused("Someone changed this documentation while you were editing. Copy your text, close the window and open it again.")
    if text.strip():
        store.write(p, text.strip() + "\n")
    elif os.path.exists(p):
        os.remove(p)
    record(ctx.who, scope, f"{task + ' ' if tdir else ''}documentation of {kind} {id}", old, text)
    return {}


# ================================================================================================== queue items

ITEM_FIELDS = {"command": str, "kind": str, "server": str, "note": str, "expects": str, "needs": list, "est_min": (int, float), "timeout_s": (int, float),
               "gpu_gb": (int, float, type(None)), "ram_gb": (int, float, type(None)), "smoke": str, "smoke_override": bool}
KINDS = ("task", "smoke", "analysis")


def edit_items(ctx, what, fn):
    guard(ctx.who, "queue")
    its = store.items()
    r = fn(its)
    store.save_items(its)
    record(ctx.who, "queue", what)
    return r


@action
def add_item(ctx, name, command, task=None, kind="task", server="", needs=(), timeout_s=2700, est_min=15, gpu_gb=None, ram_gb=None, expects="", note="", doc=""):
    """Define a run. ``server``: where it runs; empty = the default server. ``expects``: a file in $OUT that exists only if the run succeeded."""
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", name or ""):
        raise Refused("The name becomes a folder: use letters, digits, _ . - only, and start with a letter, a digit or _.")
    if kind not in KINDS:
        raise Refused(f"kind is one of {', '.join(KINDS)}.")
    if server:
        store.find_server(server)
    if not command.strip():
        raise Refused("Give the item a command.")
    need_doc(ctx, doc)

    def fn(its):
        if any(i["name"] == name for i in its):
            raise Refused(f"There is already an item called {name}.")
        for n in needs:
            store.find_item(its, n)
        n = 1 + max([int(i["id"][1:]) for i in its], default=0)
        its.append({"id": f"Q{n}", "name": name, "kind": kind, "server": server, "command": command.strip(), "needs": [store.find_item(its, x)["name"] for x in needs],
                    "timeout_s": timeout_s, "est_min": est_min, "gpu_gb": gpu_gb, "ram_gb": ram_gb, "expects": expects.strip(), "note": note})
        return f"Q{n}"
    if task:
        guard(ctx.who, task.split(".")[0])
        store.find_task(task)
    qid = edit_items(ctx, f"added item {name}", fn)
    if doc.strip():
        set_doc(ctx, "item", name, doc)
    if task:
        link_items(ctx, task, [qid])
    return {"id": qid}


@action
def link_items(ctx, task, items, remove=False):
    its = store.items()
    ids = [store.find_item(its, i)["id"] for i in items]

    def fn(t):
        t["items"] = [i for i in t["items"] if i not in ids] if remove else list(dict.fromkeys(t["items"] + ids))
    edit_task(ctx, task, f"{'removed' if remove else 'added'} queue items {', '.join(ids)}", fn)
    return {}


@action
def set_item(ctx, id, field, value):
    if field in ("notes", "agent_notes"):   # by humans; also while it runs
        guard(ctx.who, "queue", human_only=True)
        name, all_ = store.find_item(store.items(), id)["name"], load(store.ITEM_NOTES, {})
        old = all_.get(name, {}).get(field, "")
        all_[name] = {**all_.get(name, {}), field: value.strip()}
        save_managed(store.ITEM_NOTES, json.dumps({k: v for k, v in all_.items() if any(v.values())}, indent=1, ensure_ascii=False) + "\n")
        if old != value.strip():
            record(ctx.who, "queue", f"{name} {'notes' if field == 'notes' else 'notes for agents'}", old, value.strip(), private=field == "notes")
        return {}
    return edit_item(ctx, id, {field: value})


@action
def edit_item(ctx, id, values):
    """Change several fields of a queue item at once: ``values`` maps field names to new values. Applies from its next start."""
    for k, x in values.items():
        if k not in ITEM_FIELDS:
            raise Refused(f"{k} of a queue item cannot be changed.")
        if not isinstance(x, ITEM_FIELDS[k]) or (isinstance(x, (int, float)) and not isinstance(x, bool) and not x > 0):
            raise Refused(f"{k} has no valid value.")
    if not values.get("command", "x").strip():
        raise Refused("Give the item a command.")
    if values.get("kind", "task") not in KINDS:
        raise Refused(f"kind is one of {', '.join(KINDS)}.")
    v = view_of(id)
    if v["state"] in ACTIVE:
        raise Refused(f"{v['name']} is {v['state']}; change it once it has ended.")
    its = store.items()
    it = store.find_item(its, v["id"])
    new = {k: x.strip() if isinstance(x, str) else x for k, x in values.items()}
    if new.get("server"):
        store.find_server(new["server"])
    if "needs" in new:
        new["needs"] = [store.find_item(its, n)["name"] for n in new["needs"]]
        seen, todo = set(), list(new["needs"])
        while todo:
            n = todo.pop()
            if n == it["name"]:
                raise Refused(f"{it['name']} would wait for itself.")
            if n not in seen:
                seen.add(n)
                todo += [store.find_item(its, m)["name"] for m in store.find_item(its, n)["needs"]]
    guard(ctx.who, "queue")
    after, was = {**it, **new}, v["on"]
    target = store.server_of(after) if "server" in new else was

    def apply():
        edit_items(ctx, f"{v['name']}: changed {', '.join(new)}", lambda x: store.find_item(x, v["id"]).update(new))
    if v["state"] != "queued":   # its server gets the new definition when it is queued again
        apply()
        return {}
    if target != was:
        need_ready([after], target)

    def go(op):  # the server first: if it refuses, nothing has changed here either
        if target != was:
            relocate(op, [after], target, {it["name"]: it})
        else:
            remote.call(op, store.find_server(was), {"op": "update", "name": it["name"], "item": after})
        with store.locked():
            apply()
        return f"{v['name']} now waits on {target}." if target != was else f"{v['name']} changed."
    return ctx.op("server", f"change {it['name']}", go)


def order_of(names, server):
    """Names sorted as they wait in the server's queue."""
    order = (remote.cached(server)["state"] or {}).get("order", [])
    return sorted(names, key=lambda n: order.index(n) if n in order else len(order))


def need_ready(sel, target):
    """Refuse to queue items on ``target`` whose requirements will never be there."""
    its, batch, there, views = store.items(), {i["name"] for i in sel}, remote.jobs_on(target), {i["name"]: i for i in item_views()}
    for it in sel:
        for n in it["needs"]:
            n = store.find_item(its, n)["name"]
            if n in batch or n in there and there[n]["state"] in ("done", "queued", *ACTIVE):
                continue
            v = views.get(n)
            if v and v["state"] == "done":
                raise Refused(f"{it['name']} needs the results of {n}, which are on {v['on']}, not on {target}. Copy them first: “Copy results to {target}” at {n}, or `lab.py copy-results {n} {target}`.")
            if v and v["state"] in ("queued", *ACTIVE):
                raise Refused(f"{it['name']} needs {n}, which is {v['state']} on {v['on']}. Put both on one server, or queue {it['name']} on {target} once {n} is done and copied there.")


def for_server(it, recs):
    """An item as a server gets it. ``min_k``: attempts are numbered across servers, so that the results of two never get the same folder."""
    return {**it, "min_k": 1 + max([a["k"] for a in attempts_of(recs.get(it["name"], {}))], default=0)}


def relocate(op, sel, target, before):
    """Move waiting items (already changed ones; ``before``: as they were) from the queues they are in to the end of the target's queue."""
    views, recs, srv = {i["name"]: i for i in item_views()}, records(), store.find_server(target)
    remote.call(op, srv, {"op": "state"})   # nothing is taken out of a queue while the new server does not answer
    taken = {}
    for it in sel:
        v = views[it["name"]]
        if v["state"] == "queued" and v["on"] != target:
            remote.call(op, store.find_server(v["on"]), {"op": "backlog", "name": it["name"]})
            taken.setdefault(v["on"], []).append(before[it["name"]])
    try:
        ensure_code(op, srv)
        remote.call(op, srv, {"op": "enqueue", "items": [for_server(i, recs) for i in sel]})
    except Exception:
        for name, old in taken.items():
            remote.call(op, store.find_server(name), {"op": "enqueue", "items": [for_server(i, recs) for i in old]})
        raise


@action
def move_items(ctx, items, server):
    """Let items run on another server from now on. Those that wait go to the end of its queue; results they have stay where they are."""
    guard(ctx.who, "queue")
    store.find_server(server)
    its = store.items()
    sel = [store.find_item(its, i) for i in items]
    return move(ctx, sel, server, server)


def move(ctx, sel, field, target):
    """``field``: what the items' ``server`` becomes ("" = follow the default); ``target``: the server that this means."""
    views = {i["name"]: i for i in item_views()}
    for it in sel:
        if views[it["name"]]["state"] in ACTIVE:
            raise Refused(f"{it['name']} is {views[it['name']]['state']}; it cannot move while it runs.")
    by_place = sorted({views[i["name"]]["on"] for i in sel})
    waiting = [i for p in by_place for n in order_of([i["name"] for i in sel if views[i["name"]]["state"] == "queued" and views[i["name"]]["on"] == p], p) for i in sel if i["name"] == n]
    waiting = [i for i in waiting if views[i["name"]]["on"] != target]
    names = [i["name"] for i in sel]
    need_ready(waiting, target)

    def apply():
        def fn(x):
            for n in names:
                store.find_item(x, n)["server"] = field
        edit_items(ctx, f"moved to {target}: {', '.join(names)}", fn)
    if not waiting:
        if names:
            apply()
        return {}

    def go(op):
        relocate(op, [{**i, "server": field} for i in waiting], target, {i["name"]: i for i in waiting})
        with store.locked():
            apply()
        return f"{len(names)} item{'s' if len(names) > 1 else ''} moved to {target}."
    return ctx.op("server", f"move {', '.join(names)} to {target}", go)


@action
def copy_results(ctx, id, server):
    """Copy the results of a finished item, checkpoints included, to another server, so that items there can need it."""
    guard(ctx.who, "queue")
    dst, v = store.find_server(server), view_of(id)
    done = [a for a in v["attempts"] if a.get("state") == "done"]
    if not done:
        raise Refused(f"{v['name']} has no finished results yet.")
    if remote.jobs_on(server).get(v["name"], {}).get("state") == "done":
        raise Refused(f"{server} has results of {v['name']} already.")
    a = done[-1]
    src = store.find_server(a["server"])
    record(ctx.who, "queue", f"copy the results of {v['name']} from {src['name']} to {server}")
    return ctx.op("server", f"copy {v['name']} to {server}", lambda op: remote.copy(op, src, dst, v["name"], {k: x for k, x in a.items() if k not in ("server", "alongside")}), subject=v["id"])


@action
def create_script(ctx, kind, name, runs=()):
    """Copy the template of a test or a figure to ``common/tests/`` or ``common/analysis/`` and return the command that runs it."""
    if kind not in ("test", "figure"):
        raise Refused("kind is test or figure.")
    name = re.sub(r"\.py$", "", name.strip())
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", name):
        raise Refused("A script's name starts with a letter and has letters, digits and _ only.")
    path = f"{'tests' if kind == 'test' else 'analysis'}/{name}.py"
    if os.path.exists(f"{COMMON}/{path}"):
        return {"command": f"python3 {path}", "message": f"common/{path} exists already and was left as it is. Its command is filled in; add the arguments it needs."}
    store.write(f"{COMMON}/{path}", read(f"{COMMON}/templates/my_{kind}.py").replace(f"my_{kind}", name))
    args = " ".join(runs) or "RUN1 RUN2"
    return {"command": f"python3 {path} {'--out $TASK ' if kind == 'figure' else ''}{args}", "file": f"{name}.png",
            "message": f"Created common/{path} from the template. Open it in your editor, fill in the marked places and delete the line that stops it. Until then it reports no result."}


@action
def mark_rerun(ctx, id, on=True):
    def fn(its):
        store.find_item(its, id)["needs_rerun"] = bool(on)
    edit_items(ctx, f"{id} {'marked as needing a rerun' if on else 'no longer needs a rerun'}", fn)
    return {}


@action
def delete_item(ctx, id):
    """Hide an item that no task uses and that is not queued or running. Its record and its runs stay on disk."""
    v = view_of(id)
    users = [t["id"] for t in (load(f"{d}/task.json") for p in store.proposal_dirs() for d in store.task_dirs(p)) if v["id"] in t["items"]]
    if users:
        raise Refused(f"{v['name']} belongs to {', '.join(users)}; remove it there first.")
    if v["state"] in ACTIVE or v["state"] == "queued":
        raise Refused(f"{v['name']} is {v['state']}.")
    needed = [i["name"] for i in item_views() if v["name"] in [store.find_item(store.items(), n)["name"] for n in i["needs"]] or i.get("smoke") == v["name"]]
    if needed:
        raise Refused(f"{', '.join(needed)} depends on {v['name']}.")

    def fn(its):
        store.find_item(its, v["id"])["deleted"] = True
    edit_items(ctx, f"deleted item {v['name']} (record kept in queue/items.json)", fn)
    return {}


@action
def add_smoke(ctx, id, command=""):
    """Add a short run that has to pass before the item starts. ``command``: the short version; empty = the item's with the ``smoke_rules`` of lab.json applied."""
    its = store.items()
    it = store.find_item(its, id)
    c = command.strip() or it["command"]
    if not command.strip():
        for pattern, new in store.config()["smoke_rules"]:
            c = re.sub(pattern, new, c)
        if c == it["command"]:
            raise Refused(f"No rule in lab.json (smoke_rules) makes this command shorter. Give the short version yourself: `lab.py add-smoke {it['name']} command=\"...\"`.")
    tasks = [t["id"] for d in store.proposal_dirs() for t in map(lambda x: load(f"{x}/task.json"), store.task_dirs(d)) if it["id"] in t["items"]]
    r = add_item(ctx, f"smoke_{it['name']}", c, tasks[0] if tasks else None, "smoke", it.get("server", ""), it["needs"], 1200, 5, it.get("gpu_gb"), it.get("ram_gb"), it.get("expects", ""),
                 f"Short version of {it['name']}", SMOKE_DOC.format(name=it["name"]))
    edit_item(ctx, it["id"], {"smoke": f"smoke_{it['name']}"})
    return r


def ensure_code(op, srv):
    """Jobs run synced code. Send it when the server has none yet, or when the server is set to follow every change."""
    if srv["auto_sync"] or not (remote.cached(srv["name"])["state"] or {}).get("code"):
        op.say(remote.sync(op, srv))


@action
def enqueue(ctx, items):
    """Put items at the end of their server's queue (again, if they ran before: earlier results are kept)."""
    guard(ctx.who, "queue")
    its, views = store.items(), {i["name"]: i for i in item_views()}
    sel = [store.find_item(its, i) for i in items]
    for it in sel:
        if views[it["name"]]["state"] in ACTIVE + ("queued",):
            raise Refused(f"{it['name']} is already {views[it['name']]['state']}.")
    names = [i["name"] for i in sel]
    if not names:
        raise Refused("Nothing to queue.")
    groups = {}
    for it in sel:
        groups.setdefault(store.find_server(store.server_of(it))["name"], []).append(it)
    for name, group in groups.items():
        need_ready(group, name)
    record(ctx.who, "queue", f"queued {', '.join(names)}")

    def go(op):
        recs = records()
        for name, group in groups.items():
            srv = store.find_server(name)
            ensure_code(op, srv)
            remote.call(op, srv, {"op": "enqueue", "items": [for_server(i, recs) for i in group]})
            if any(i.get("needs_rerun") for i in group):
                with store.locked():
                    now = store.items()
                    for i in group:
                        store.find_item(now, i["id"]).pop("needs_rerun", None)
                    store.save_items(now)
        return f"Queued on {', '.join(groups)}."
    return ctx.op("server", f"queue {', '.join(names)}", go)


def _server_op(name, doc, verb):
    def fn(ctx, id):
        guard(ctx.who, "queue")
        it, v = store.find_item(store.items(), id), view_of(id)
        target = v["on"] if verb != "run" or v["state"] == "queued" else store.server_of(it)
        srv = store.find_server(target)
        if verb != "run" and it["name"] not in remote.jobs_on(target):
            raise Refused(f"{it['name']} is not on a server; there is nothing to {verb}.")
        if verb == "run" and v["state"] in ACTIVE:
            raise Refused(f"{it['name']} is already {v['state']}.")
        if verb == "run":
            need_ready([it], target)
        record(ctx.who, "queue", f"{verb} {it['name']}")

        def go(op):
            if verb == "run" and v["state"] != "queued":
                ensure_code(op, srv)
                remote.call(op, srv, {"op": "enqueue", "items": [for_server(it, records())]})
            remote.call(op, srv, {"op": verb, "name": it["name"]})
        return ctx.op("server", f"{verb} {it['name']}", go, subject=it["id"])
    fn.__name__, fn.__doc__ = name, doc
    ACTIONS[name] = fn


_server_op("run_now", "Start now, next to whatever is running.", "run")
_server_op("cancel_item", "End it completely; partial results stay.", "cancel")
_server_op("stop_item", "Pause it; it keeps its memory, its timeout pauses too.", "stop")
_server_op("resume_item", "Continue a stopped item.", "resume")
_server_op("backlog_item", "Take a queued or cancelled item out of the queue.", "backlog")


@action
def commit_queue(ctx, order, rev, server=""):
    """Send a new order (item ids or names) of one server's queue. Refused when the queue changed since ``rev`` was read."""
    guard(ctx.who, "queue")
    srv = store.find_server(server or store.default_server())
    its = store.items()
    order = [store.find_item(its, n)["name"] for n in order]
    record(ctx.who, "queue", f"reordered the queue of {srv['name']}", None, " ".join(order))
    return ctx.op("server", "commit queue", lambda op: remote.call(op, srv, {"op": "reorder", "order": order, "rev": rev}) and "Queue committed.", subject=srv["name"])


@action
def first_items(ctx, items):
    """Move waiting items to the front of their server's queue, in this order."""
    guard(ctx.who, "queue")
    top = [view_of(i) for i in items]
    on = sorted({i["on"] for i in top})
    if len(on) != 1:
        raise Refused(f"These are on different servers: {', '.join(on)}. Do one server at a time." if on else "Name the items that go first.")
    names, srv = [i["name"] for i in top], store.find_server(on[0])
    record(ctx.who, "queue", f"moved to the front on {srv['name']}: {', '.join(names)}")
    return ctx.op("server", f"move {', '.join(names)} to the front", lambda op: remote.call(op, srv, {"op": "first", "names": names}) and "Moved to the front.", subject=srv["name"])


@action
def set_autostart(ctx, on, server=""):
    """Let a server (default: the default one) start its waiting items by itself, or not."""
    guard(ctx.who, "queue")
    srv = store.find_server(server or store.default_server())
    record(ctx.who, "queue", f"auto-start on {srv['name']} {'on' if on else 'off'}")
    return ctx.op("server", f"auto-start on {srv['name']}: {'on' if on else 'off'}", lambda op: remote.call(op, srv, {"op": "autostart", "on": bool(on)}) and None)


@action
def choose_attempt(ctx, id, k):
    guard(ctx.who, "queue")
    it = store.find_item(store.items(), id)
    remote.choose(it["name"], int(k))
    record(ctx.who, "queue", f"{it['name']}: results now read from attempt {k}")
    return {}


def task_items(task, by=None):
    t = load(f"{store.find_task(task)}/task.json")
    by = by or {i["id"]: i for i in item_views()}
    return [by[i] for i in t["items"] if i in by]


@action
def queue_task(ctx, task):
    """Queue every item of the task that has not completed."""
    todo = [i["id"] for i in task_items(task) if i["state"] in ("backlog", "cancelled", "failed")]
    if not todo:
        raise Refused("Every item of this task is done or already queued.")
    r = enqueue(ctx, todo)
    edit_task(ctx, task, "out of the backlog", lambda t: t.update(backlogged=False))
    return r


@action
def backlog_task(ctx, task):
    """Take the task's waiting items out of the queue, except those another active task needs."""
    pid = task.split(".")[0]
    guard(ctx.who, pid)
    guard(ctx.who, "queue")
    shared = set()
    for d in store.proposal_dirs():
        for td in store.task_dirs(d):
            o = load(f"{td}/task.json")
            if o["id"] != task and not o.get("backlogged"):
                shared |= set(o["items"])
    mine = task_items(task)
    if any(i["state"] in ACTIVE for i in mine if i["id"] not in shared):
        raise Refused("An item of this task is running or stopped. Cancel it first.")
    out = [i for i in mine if i["state"] in ("queued", "cancelled") and i["id"] not in shared]
    names = [i["name"] for i in out]
    edit_task(ctx, task, "moved to the backlog", lambda t: t.update(backlogged=True))
    if names:
        record(ctx.who, "queue", f"backlog {', '.join(names)}")
        return ctx.op("server", f"backlog {task}", lambda op: [remote.call(op, store.find_server(i["on"]), {"op": "backlog", "name": i["name"]}) for i in out] and None)
    return {}


# ============================================================================================================ servers

def check_server(x):
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,30}", x["name"]):
        raise Refused("A server's name has letters, digits, _ . - only (at most 31).")
    if x["type"] not in ("ssh", "local"):
        raise Refused("The type is ssh or local.")
    if x["type"] == "ssh":
        if not re.fullmatch(r"([\w.-]+@)?[A-Za-z0-9_\[][\w.:\[\]-]*", x["host"]):
            raise Refused("The address is a host name, user@host, or a name from ~/.ssh/config.")
        if not re.fullmatch(r"(/|~/)[\w./+@-]*\w/?", x["dir"]):
            raise Refused("The folder on the server is an absolute path or starts with ~/, without spaces, for example ~/autolab.")
        if x["port"] and not 0 < x["port"] < 65536:
            raise Refused("This is no port number.")
    if not re.fullmatch(r"[\w, -]*", x["gpus"]):
        raise Refused("GPUs are numbers or GPU ids, separated by commas; empty means all.")
    if not isinstance(x["slots"], int) or x["slots"] < 1:
        raise Refused("At least one item runs at a time.")


def save_servers(ctx, d, what):
    save_managed(store.SERVERS, json.dumps(d, indent=1, ensure_ascii=False) + "\n")
    record(ctx.who, "queue", what)


@action
def set_server(ctx, name, values, new=False):
    """Add a connection (``new``) or change its settings; humans only. See docs/SERVERS.md for the fields."""
    if ctx.who != "human":
        raise Refused("Only a human sets up connections: it lets agents run commands there. Say what you need, or prepare the values for the form (Servers, at the top of the website).")
    d = {"default": "", "servers": [], **load(store.SERVERS, {})}
    old = next((x for x in d["servers"] if x["name"] == name), None)
    if new and old and not old.get("removed"):
        raise Refused(f"There is already a server {name}.")
    if not new and (not old or old.get("removed")):
        raise Refused(f"There is no server {name}.")
    unknown = set(values) - set(store.NEW_SERVER)
    if unknown:
        raise Refused(f"A server has no field {', '.join(unknown)}.")
    clean = {k: v.strip() if isinstance(v, str) else v for k, v in values.items()}
    for k in ("port", "slots"):
        if k in clean:
            clean[k] = int(clean[k]) if clean[k] else 1 if k == "slots" else None
    if "disk_limit_gb" in clean:
        clean["disk_limit_gb"] = clean["disk_limit_gb"] or None
    x = {**store.NEW_SERVER, **({} if new else old), **clean, "name": name}
    if old and x["type"] != old.get("type"):
        raise Refused("The type of a connection does not change. Give the new one another name.")
    if x["type"] == "ssh" and x["dir"]:
        x["dir"] = x["dir"].rstrip("/")
    check_server(x)
    for o in store.servers():
        if o["name"] != name and x["type"] == "ssh" and (o["host"], o["port"], o["dir"]) == (x["host"], x["port"], x["dir"]):
            raise Refused(f"{o['name']} uses this folder already. Two connections to one computer need two folders: each has its own queue.")
    d["servers"] = [x if o is old else o for o in d["servers"]] + ([] if old else [x])
    d["default"] = d["default"] if d["default"] in [o["name"] for o in d["servers"] if not o.get("removed")] else name
    save_servers(ctx, d, f"{'added' if new else 'changed'} server {name}")
    return ctx.op("server", f"contact {name}", lambda op: contact(op, x), subject=name) if new and ctx.background and not x["paused"] else {}


def contact(op, srv):
    """First contact after a connection was added: check it, and start its runner if that can be done from here."""
    if srv["type"] == "local":
        if remote.in_container():
            return f"{srv['name']} is added. Now start its runner on the host: open a terminal there, go to the project's folder and run:\n{remote.runner_command(srv)}"
        return remote.start_runner(op, srv)
    said = remote.check(op, srv)
    return f"{said}\n{remote.start_runner(op, srv)}"


@action
def test_server(ctx, name):
    """Try the connection and say what is there."""
    srv = store.find_server(name)
    return ctx.op("server", f"test the connection to {name}", lambda op: remote.check(op, srv), subject=name)


@action
def remove_server(ctx, name):
    """Forget a connection. Nothing is deleted on the server; the history of its runs stays visible."""
    if ctx.who != "human":
        raise Refused("Only a human removes a connection.")
    store.find_server(name)
    live = [i["name"] for i in item_views() if i["on"] == name and i["state"] in ACTIVE + ("queued",)]
    if live:
        raise Refused(f"{', '.join(live[:10])} run or wait there. Cancel or move them first.")
    left = [i["name"] for i in store.items() if i.get("server") == name and not i.get("deleted")]
    if left:
        edit_items(ctx, f"{len(left)} items of {name} now follow the default server", lambda its: [i.update(server="") for i in its if i.get("server") == name] and None)
    d = load(store.SERVERS)
    next(x for x in d["servers"] if x["name"] == name)["removed"] = True
    names = [x["name"] for x in d["servers"] if not x.get("removed")]
    d["default"] = d["default"] if d["default"] in names else names[0] if names else ""
    save_servers(ctx, d, f"removed server {name}")
    return {}


@action
def set_default_server(ctx, name, move_all=False):
    """Where items run that name no server. ``move_all``: everything that has not run yet goes there too, whatever server it names."""
    if ctx.who != "human":
        raise Refused("Only a human chooses the default server. An item can name its own server.")
    store.find_server(name)
    d = load(store.SERVERS)
    if d["default"] != name:
        # items that wait elsewhere because of the old default stay in that queue unless they are moved
        d["default"] = name
        save_servers(ctx, d, f"default server is now {name}")
    if not move_all:
        return {}
    todo = {i["name"] for i in item_views() if i["state"] in ("queued", "backlog", "cancelled", "failed") and (i["server"] or i["on"] != name)}
    return move(ctx, [i for i in store.items() if i["name"] in todo], "", name)


@action
def refresh_server(ctx, name=""):
    """Ask one server, or all that are not paused, for their state."""
    todo = [store.find_server(name)] if name else [x for x in store.servers() if not x["paused"]]
    if not todo:
        raise Refused("No server has been set up yet." if not store.servers() else "Every server is paused.")

    return ctx.op("server", f"status of {', '.join(x['name'] for x in todo)}", lambda op: on_each(todo, lambda x: remote.call(op, x, {"op": "state"}) and None))


def on_each(todo, fn):
    """Do something with several servers; one that fails does not keep the others from their turn."""
    said, bad = [], []
    for x in todo:
        try:
            said.append(fn(x))
        except (RuntimeError, Refused) as e:
            bad.append(str(e))
    if bad:
        raise RuntimeError("\n".join(bad + [x for x in said if x]))
    return "\n".join(x for x in said if x) or None


@action
def start_runner(ctx, name="", here=False):
    """Set up a server if needed and start its queue runner. ``here``: for type local, inside the container that the lab runs in."""
    srv = store.find_server(name or store.default_server())
    return ctx.op("server", f"start the runner of {srv['name']}", lambda op: remote.start_runner(op, srv, here), subject=srv["name"])


@action
def sync_code(ctx, name=""):
    """Commit, then send that commit to one server, or to all that are not paused; jobs that start later use it."""
    todo = [store.find_server(name)] if name else [x for x in store.servers() if not x["paused"]]
    if not todo:
        raise Refused("There is no server to send the code to.")
    return ctx.op("sync", f"sync code with {', '.join(x['name'] for x in todo)}", lambda op: on_each(todo, lambda x: remote.sync(op, x)))


# ================================================================================================= results, tests

@action
def show_log(ctx, id, lines=300):
    v = view_of(id)
    return ctx.op("log", f"log of {v['name']}", lambda op: log_of(v["id"], lines, op)["text"], subject=v["id"])


def log_of(id, lines=300, op=None):
    """The end of an item's log for the page, without an operation: its text would otherwise be part of every state."""
    v = view_of(id)
    if not v["attempts"]:
        raise Refused(f"{v['name']} has not run yet.")
    a = v["attempts"][-1]
    srv = next(x for x in store.servers(removed=True) if x["name"] == a["server"])
    return remote.tail(op or ops.Op("log", f"log of {v['name']}"), srv, a["dir"], lines)


def tasks_using(names):
    by = {i["id"]: i["name"] for i in store.items()}
    out = []
    for d in store.proposal_dirs():
        for td in store.task_dirs(d):
            t = load(f"{td}/task.json")
            if any(by.get(i) in names for i in t["items"]):
                out.append(t)
    return out


@action
def pull_results(ctx, task=None, items=None, again=False, extra=()):
    """Fetch new (also partial) results, then run the tests and figures that are set to follow automatically."""
    its = store.items()
    names = [i["name"] for i in task_items(task)] if task else []
    names = list(dict.fromkeys(names + [store.find_item(its, i)["name"] for i in items or []]))

    def go(op):
        fresh, bad = pull_from_all(op, names, again, extra)
        for t in tasks_using(fresh):
            if t["auto_tests"] and t["tests"]:
                run_tests(ctx, t["id"])
            if t["auto_figures"] and any(a.get("command") for a in t["artifacts"]):
                update_figures(ctx, t["id"])
        if bad:
            raise RuntimeError("\n".join(bad))
        return f"New results of {', '.join(fresh)}." if fresh else "Files copied." if extra else "Nothing new to pull."
    return ctx.op("pull", f"pull results of {task or ', '.join(names) or 'files'}", go, subject=task)


def pull_from_all(op, names, again=False, extra=()):
    """(names with new results, problems), over every server that has attempts of these items. ``extra``: paths under runs/, which start with an item's name."""
    recs, by, more, fresh, bad = records(), {}, {}, [], []
    alive = {x["name"]: x for x in store.servers()}
    for n in names:
        for s in recs.get(n, {}):
            if s in alive:
                by.setdefault(s, []).append(n)
    for p in extra:
        s = current(recs.get(p.split("/")[0], {}))[0]
        if s not in alive:
            bad.append(f"No server has {p}.")
        else:
            more.setdefault(s, []).append(p)
    for s in {**by, **more}:
        try:
            fresh += remote.pull(op, alive[s], by.get(s, []), again, more.get(s, ()))
        except (RuntimeError, Refused) as e:
            bad.append(str(e))
    return sorted(set(fresh)), bad


def env_for(tdir):
    return {**os.environ, "TASK": tdir or "", "RUNS": RUNS, "PROJECT": project(), "LC_ALL": "C.UTF-8", "OMP_NUM_THREADS": "2", "OPENBLAS_NUM_THREADS": "2",
            "PYTHONPATH": f"{COMMON}/analysis:{COMMON}/tests"}


def when_changed(old, new):
    """Result id (``!error`` for a failed run) -> since when it reads as it does now. Running a test again without a new outcome is no update."""
    was = {x["id"]: x for x in (old or {}).get("results", [])} | ({"!error": old["error"]} if old and old.get("error") else {})
    now = {x["id"]: x for x in new["results"]} | ({"!error": new["error"]} if new["error"] else {})
    return {k: old.get("changed", {}).get(k, old["ran_at"]) if k in was and json.dumps(was[k], sort_keys=True) == json.dumps(v, sort_keys=True) else new["ran_at"] for k, v in now.items()}


@action
def run_tests(ctx, task, only=None):
    """Run each test command once; it writes its results to the JSON file named by $LAB_RESULT."""
    d = store.find_task(task)
    t = load(f"{d}/task.json")
    cmds = [c for c in t["tests"] if only in (None, c["id"])]
    if not cmds:
        raise Refused("This task has no such test.")
    full = all(i["state"] == "done" for i in task_items(task) if i["kind"] != "smoke")

    def go(op):
        bad = []
        for c in cmds:
            if c.get("needs_full") and not full:
                op.say(f"{c['id']}: waits until every item is done")
                continue
            tmp = f"{STATE}/result_{store.ME}_{op.id}.json"
            op.say(f"$ {c['command']}")
            err, r = None, {}
            try:
                op.run(["bash", "-c", c["command"]], cwd=COMMON, env={**env_for(d), "LAB_RESULT": tmp}, timeout=1800)
                r = load(tmp, None)
                if r is None or not isinstance(r.get("results"), list):
                    raise RuntimeError("The test wrote no results to $LAB_RESULT.")
            except (RuntimeError, ValueError) as e:
                err, r = str(e)[-600:], {}
                bad.append(c["id"])
            finally:
                if os.path.exists(tmp):
                    os.remove(tmp)
            with store.locked():
                res = load(f"{d}/test_results.json", {})
                new = {"ran_at": time.time(), "ran": c["command"], "error": err, "inputs": r.get("inputs", []), "results": r.get("results", [])}
                res[c["id"]] = {**new, "changed": when_changed(res.get(c["id"]), new)}
                dump(f"{d}/test_results.json", {k: v for k, v in res.items() if k in {x["id"] for x in t["tests"]}})
        if bad:
            raise RuntimeError(f"No result from: {', '.join(bad)} (reason shown at the test).")
        return "Tests updated."
    return ctx.op("test", f"tests of {task}", go, lane="local", subject=task)


@action
def update_figures(ctx, task, title=None):
    d = store.find_task(task)
    t = load(f"{d}/task.json")
    arts = [a for a in t["artifacts"] if title in (None, a["title"]) and (a.get("command") or a.get("pull"))]
    if not arts:
        raise Refused("Nothing here can be regenerated: no artifact has a command.")
    full = all(i["state"] == "done" for i in task_items(task) if i["kind"] != "smoke")

    def go(op):
        extra = [a["pull"] for a in arts if a.get("pull")]
        if extra:
            _, bad = pull_from_all(op, [], extra=extra)
            op.say("; ".join(bad) or "Files copied.")
        else:
            bad = []
        for c in dict.fromkeys(a["command"] for a in arts if a.get("command") and (full or not a.get("needs_full"))):
            op.say(f"$ {c}")
            try:
                op.run(["bash", "-c", c], cwd=COMMON, env=env_for(d), timeout=3600)
            except RuntimeError as e:
                op.say(str(e))
                bad.append(str(e).strip().splitlines()[-1])
        if bad:
            raise RuntimeError("; ".join(bad))
        return "Figures updated."
    return ctx.op("figures", f"figures of {task}" + (f": {title}" if title else ""), go, lane="local", subject=task)


# ========================================================================================= edit mode, files, reading

@action
def set_edit_mode(ctx, scope, on):
    if ctx.who != "human":
        raise Refused("Edit mode is for humans.")
    store.set_lock(scope, bool(on))
    return {}


@action
def send_notes(ctx, note):
    """Tell the agent about one note (``P2.T10/H2/agents``) now, instead of 3 minutes after its last change. Other notes keep their own time."""
    if ctx.who != "human":
        raise Refused("Only a human sends notes to the agent.")
    now_, n = store.notify(), load(f"{STATE}/notify.json", {})
    if note in now_["due"]:
        send = {t: at for t, at in (n["send"] if isinstance(n.get("send"), dict) else {}).items() if t in now_["due"]}
        dump(f"{STATE}/notify.json", {**n, "send": {**send, note: max(e["n"] for e in now_["pending"] if store.thread(e) == note)}})
    return {}


@action
def delay_notes(ctx, note):
    """Tell the agent about one note (``P2.T10/H2/agents``) 3 minutes later than planned."""
    if ctx.who != "human":
        raise Refused("Only a human delays notes to the agent.")
    due, n = store.notify()["due"], load(f"{STATE}/notify.json", {})
    if due.get(note):
        until = {t: at for t, at in (n["until"] if isinstance(n.get("until"), dict) else {}).items() if t in due}
        dump(f"{STATE}/notify.json", {**n, "until": {**until, note: max(due[note], time.time()) + store.NOTIFY_S}})
    return {}


@action
def resolve_tampered(ctx, path, accept):
    if ctx.who != "human":
        raise Refused("Only a human can accept or revert a file changed without the API.")
    p = os.path.normpath(f"{ROOT}/{path}")
    if not any(t["path"] == path for t in store.tampered()):
        raise Refused("That file is not flagged any more.")
    if accept:
        store.seal(p) if os.path.exists(p) else store.unseal(p)
    elif os.path.exists(f"{STATE}/backup/{path}"):
        save_managed(p, read(f"{STATE}/backup/{path}"))
    else:
        raise Refused("There is no earlier version to go back to.")
    record(ctx.who, store.scope_of(path), f"{'accepted' if accept else 'reverted'} outside change to {path}")
    return {}


@action
def refresh_files(ctx):
    """Documents are read from disk on every request; this only confirms that."""
    return {"message": "Files re-read."}


@action
def read_scope(ctx, scope):
    """What others changed in a proposal (or ``queue``) since this agent last read it; marks it as read."""
    new = store.unread(ctx.who, scope)
    store.mark_read(ctx.who, scope)
    return {"changes": new}


@action
def instructions(ctx, task):
    """The text to paste into a coding agent to have a task implemented."""
    d = store.find_task(task)
    p, t = load(f"{store.find_proposal(task.split('.')[0])}/proposal.json"), load(f"{d}/task.json")
    h, rel, lab = store.human(d), os.path.relpath(d, project()), os.path.relpath(ROOT, project())
    pdir = os.path.relpath(store.find_proposal(p["id"]), project())
    notes = f" {pdir}/NOTES_FOR_AGENTS.md holds the human's notes for you; the spec decides." if read(f"{store.find_proposal(p['id'])}/NOTES_FOR_AGENTS.md").strip() else ""
    L = [f"Implement task {t['id']} “{t['title']}” of the {p['type']} proposal {p['id']} “{p['title']}”.", "",
         f"Read first: {lab}/PROCEDURE.md, {lab}/MEASURING.md, {pdir}/SPEC.md, {pdir}/PROGRESS.md and {rel}/.{notes}",
         f"Make every change to tasks and the queue with the API: python3 {lab}/lab.py (see `lab.py --help`).", "",
         "## Objective", t["objective"] or "(not written yet: ask)", "", "## Part of the spec it addresses", t["spec_ref"] or "(not written yet)"]
    if t["instructions"]:
        L += ["", "## Implementation notes", t["instructions"]]
    L += ["", "## Hypotheses to test"] + ([f"- {x['id']}: {x['text']}" + (f"\n  Human note: {h['agents'][x['id']]}" if h["agents"].get(x["id"]) else "")
                                            + (f"\n  Tests named so far: {', '.join(x['tests'])}" if x["tests"] else "") for x in t["hypotheses"]]
                                          or ["(none yet: propose some)"])
    if p["success_criteria"]:
        L += ["", "## Success criteria of the proposal", p["success_criteria"]]
    L += ["", "## What to deliver",
          "1. The code, under common/ (methods/, tests/, analysis/) or in the copies of the project's repositories under common/repos/. Never edit the originals.",
          "2. Queue items for every run (`lab.py add-item`), each new kind of run with a smoke test (`lab.py add-smoke`); sync the code first (`lab.py sync`).",
          "3. One auto-test per hypothesis (contract: docs/HOWTO.md), written before the results are in.",
          "   Every queue item, test and figure needs documentation (doc=@file.md): what it takes, does and writes, and how to read it. docs/HOWTO.md shows how.",
          "4. The figures as artifacts, with the commands that make them.",
          f"5. When the runs are queued: `lab.py set-task {t['id']} implemented true`. When they are done: README.md and ABSTRACT.md of the task, "
          f"then `lab.py set-task {t['id']} analysed true` and the proposal's PROGRESS, GAPS and LOG."]
    return {"text": "\n".join(L)}


PROPOSAL_EDITOR = {"title": "head", "status": "head", "type": "head", "success_criteria": "success"}


def write_targets(name, a):
    """The fields an action writes, named as the website names the one an open editor holds (``targetOf`` in app.js). A target covers
    everything below it: ``P2.T10/test:exact`` is the test with its definition (``/def``) and documentation (``/doc``)."""
    item = lambda ref: "queue/" + store.find_item(store.items(), ref)["name"]
    task, id = a.get("task"), a.get("id")
    if name == "set_proposal":
        return [f"{id}/{PROPOSAL_EDITOR.get(a['field'], a['field'])}"]
    if name == "set_task":
        return [f"{id}/{'spec' if a['field'] == 'spec_ref' else a['field']}"]
    if name == "set_hypothesis":
        return [f"{task}/{id}/{'verdict' if a['field'] in ('status', 'reason') else a['field']}"]
    if name == "remove_hypothesis":
        return [f"{task}/{id}"]
    if name == "set_test":
        return ([f"{task}/test:{id}/def"] + ([f"{task}/test:{id}/doc"] if a.get("doc") else [])
                + ([f"{task}/{a['hypothesis']}/tests"] if a.get("hypothesis") else []))
    if name == "remove_test":
        return [f"{task}/test:{id}"]
    if name == "set_artifact":
        was = a.get("was") or a["title"]
        if was != a["title"]:   # a new title moves the documentation too
            return [f"{task}/artifact:{was}", f"{task}/artifact:{a['title']}"]
        return [f"{task}/artifact:{was}/def"] + ([f"{task}/artifact:{was}/doc"] if a.get("doc") else [])
    if name == "remove_artifact":
        return [f"{task}/artifact:{a['title']}"]
    if name == "set_doc":
        return [(item(id) if a["kind"] == "item" else f"{task}/{a['kind']}:{id}") + "/doc"]
    if name in ("set_item", "edit_item", "run_now", "add_smoke"):   # an item whose command is being edited must not start either
        return [item(id) + "/def"]
    if name in ("enqueue", "move_items"):
        return [item(i) + "/def" for i in ([a["items"]] if isinstance(a["items"], str) else a["items"])]
    if name == "queue_task":
        return [item(i["id"]) + "/def" for i in task_items(task) if i["state"] in ("backlog", "cancelled", "failed")]
    if name == "delete_item":
        return [item(id)]
    return []


def guard_fields(name, args):
    """Refuse an agent's write to a field that a human has open in an editor. The rest of the proposal or queue stays writable."""
    held = [k for k in store.locks() if "/" in k]
    if not held:
        return
    try:
        targets = write_targets(name, args)
    except KeyError:   # an argument is missing; the action itself says which
        return
    for t in targets:
        for k in held:
            if (k + "/").startswith(t + "/") or (t + "/").startswith(k + "/"):
                raise Refused(f"A human is editing {k}. Everything else can be changed; try this again once the editor is closed.")


@action
def init_repo(ctx):
    """Give the lab a git repository of its own, with a first commit. Needed for a history of changes and to send code to servers."""
    if store.has_git():
        return {"message": "The lab has a git repository already."}
    store.git("init", "-q", "--object-format=sha256")   # as AutoLab's own repository: git cannot merge between SHA-1 and SHA-256
    return {"message": f"Created {ROOT}/.git, first commit {store.commit('start of the lab')}."}


def do(name, who, args, background=True):
    """Entry point of both front ends. Returns a dict, or an ``ops.Op`` for a long operation (finished, if in the foreground)."""
    if name not in ACTIONS:
        raise Refused(f"Unknown action {name}.")
    ctx = Ctx(who, background)
    try:
        with store.locked():
            if who != "human":
                guard_fields(name, args)
            r = ACTIONS[name](ctx, **args)
    except TypeError as e:
        if "argument" in str(e):
            raise Refused(f"{name}: {str(e).split('() ')[-1]}")
        raise
    ctx.run_pending()
    return r
