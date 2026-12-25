"""What happened without the reader: finished queue items, new test results, new figures, and every edit or addition by an agent.

One update stands for one thing (a task, a hypothesis, a test, a figure, a document, a queue item), however often it changed; it
disappears when a human dismisses it and returns when the same thing changes again. Messages of agents are counted on their own.
``state/updates.json``: {since: nothing older is shown, by: {thing: dismissed up to this time}}. ``state/files_seen.json`` remembers the content of
documents and figures, so that a file written again with the same content is no update.
"""

import hashlib

import re
import time

from . import store

SEEN, FILES = f"{store.STATE}/updates.json", f"{store.STATE}/files_seen.json"
SKIP = ("message on ", "marked as analysed")
CLIP = 400


def dismissed():
    d = store.load(SEEN, None)
    if d is None:
        d = {"since": time.time(), "by": {}}
        store.dump(SEEN, d)
    return d


def clip(v):
    v = " ".join(str(v).split())
    return v if len(v) <= CLIP else v[:CLIP].rsplit(" ", 1)[0] + " …"


def changed_files(files):
    """{path: when its content last changed} for [(path, mtime)]. A file is read again only when its time of change moved."""
    known, out, new = store.load(FILES, {}), {}, False
    for path, mtime in files:
        k = known.get(path)
        if not k or k["mtime"] != mtime:
            try:
                with open(path, "rb") as f:
                    h = hashlib.md5(f.read()).hexdigest()
            except OSError:
                continue
            known[path], new = {"mtime": mtime, "hash": h, "changed": k["changed"] if k and k["hash"] == h else mtime}, True
        out[path] = known[path]["changed"]
    if new:
        store.dump(FILES, known)
    return out


def place(e, tasks, items):
    """What an event is about: (key, place). ``place`` tells the page where to go: {proposal, task, item, at}."""
    what = e["what"]
    if e["scope"] == "queue":
        names = [w for w in re.findall(r"[\w.-]+", what) if w in items]
        return (f"item:{names[0]}", {"item": names[0]}) if len(set(names)) == 1 else ("queue", {})
    pid = e["scope"]
    m = re.match(r"(?:added task )?(P\d+\.T\d+)\b ?(.*)", what, re.S)
    if not m or m[1] not in tasks:
        return pid, {"proposal": pid}
    t, rest = tasks[m[1]], m[2]
    at = ""
    if h := re.match(r"(?:added )?(H\d+)\b", rest):
        at = f"H:{h[1]}" if any(x["id"] == h[1] for x in t["hypotheses"]) else ""
    elif x := re.match(r"(?:documentation of )?test (\S+)$", rest):
        at = f"test:{x[1]}" if any(c["id"] == x[1] for c in t["tests"]) else ""
    elif x := re.match(r"(?:documentation of )?artifact “?(.+?)”?$", rest):
        at = f"art:{x[1]}" if any(a["title"] == x[1] for a in t["artifacts"]) else ""
    return " ".join(filter(None, (t["id"], at))), {"proposal": pid, "task": t["id"], "at": at}


FIELD = {"status": "Verdict", "reason": "Reason", "text": "Text", "tests": "Tests that count for it", "readme": "Write-up file", "spec ref": "Part of the spec it addresses",
         "est_min": "Expected minutes"}


def describe(events, key):
    """The changes to one thing, as short lines: the first old and the last new value of each field."""
    first, lines, counts, listed = {}, {}, {}, {}
    for e in events:
        w = e["what"]
        for name in key.replace("item:", "").split(" ")[:2]:   # the thing itself is named in the title
            w = re.sub(rf"^{re.escape(name.replace('H:', ''))}\b:? ?", "", w)
        if m := re.match(r"(added queue items|removed queue items|queued|backlog) (.+)", w):
            listed.setdefault(m[1], []).extend(m[2].split(", "))
            continue
        w = re.sub(r"^documentation of (item|test|artifact) .*", "documentation", w, flags=re.S)
        w = re.sub(r"^(test|artifact) .*", "definition", w, flags=re.S) if "test:" in key or "art:" in key else w
        first.setdefault(w, e["old"])
        lines[w], counts[w] = e, counts.get(w, 0) + 1
    out = []
    for w, e in lines.items():
        old, new, name = first[w], e["new"], FIELD.get(w, w[:1].upper() + w[1:])
        if w in ("documentation", "definition"):
            out.append(f"{name} {'changed' if old else 'written'}")
        elif new is None or w == "reordered the queue":
            out.append(name + (f" ({counts[w]} times)" if counts[w] > 1 else ""))
        elif old == new:
            continue
        elif isinstance(new, bool):
            out.append(f"{name}: {'yes' if new else 'no'}")
        elif w == "status":
            out.append(f"{name}: {new}" + (f" (was {old})" if old != "open" else ""))
        elif isinstance(new, (list, dict)):
            out.append(f"{name}: {', '.join(map(str, new)) or 'none'}" if isinstance(new, list) else f"{name} changed")
        elif not str(new).strip():
            out.append(f"{name}: removed")
        else:
            out.append(f"{name}: {clip(new)}")
    for verb, names in listed.items():
        names = list(dict.fromkeys(names))
        out.append(f"{verb[:1].upper() + verb[1:]} ({len(names)}): {', '.join(names[:6])}{' …' if len(names) > 6 else ''}")
    return out


def result_line(r):
    word = {"pass": "PASS", "fail": "FAIL"}.get(r.get("verdict"), "INCONCLUSIVE")
    num = lambda v: f"{v:.0f}" if abs(v) >= 100 else f"{v:.1f}" if abs(v) >= 1 else f"{v:.2g}" if abs(v) > 1e-9 else "0"
    ci = f" ({num(r['ci'][0])} to {num(r['ci'][1])})" if r.get("ci") else ""
    return f"{word}: {r.get('description') or r['id']}, {num(r['value'])} {r.get('unit') or ''}{ci}".replace(" ,", ",").rstrip()


def view(props, its, docs, events):
    """Every update that is not dismissed, newest first: [{key, covers, kind, t, title, sub, lines, tone, place}]."""
    d = dismissed()
    fresh = lambda key, t: t > max(d["since"], d["by"].get(key, 0))
    tasks, items = {t["id"]: t for p in props for t in p["tasks"]}, {i["name"]: i for i in its}
    out = []

    def add(kind, key, t, title, lines, where, sub="", tone="", covers=()):
        out.append({"key": key, "covers": list(covers) or [key], "kind": kind, "t": t, "title": title, "sub": sub, "lines": lines, "tone": tone, "place": where})

    # finished queue items
    for i in its:
        ended = [a for a in i["attempts"] if a.get("end") and a.get("state") in ("done", "failed")]
        if ended and fresh(f"run:{i['name']}", ended[-1]["end"]):
            a = ended[-1]
            took = f"{max((a.get('used_s') or 0) / 60, 1):.0f} min"
            add("run", f"run:{i['name']}", a["end"], i["name"], [f"Finished after {took}." if a["state"] == "done" else f"Failed after {took}: {a.get('reason') or 'unknown reason'}."],
                {"item": i["name"]}, " · ".join(filter(None, ["smoke test" if i["kind"] == "smoke" else "", ", ".join(i["tasks"])])), "" if a["state"] == "done" else "bad")

    # tests with a new outcome (not those that still wait for data), and figures and documents whose content changed
    files = changed_files([(f["path"], f["mtime"]) for t in tasks.values() for a in t["artifacts"] for f in a["files"]]
                          + [(x["path"], x["mtime"]) for p in props for x in p["docs"]] + [(x["path"], x["mtime"]) for x in docs]
                          + [(t["readme_path"], t["readme_mtime"]) for t in tasks.values() if t["readme_path"]])
    for t in tasks.values():
        for c in t["tests"]:
            key = f"test:{t['id']} {c['id']}"
            rs = [r for r in t["results"].values() if r["command"] == c["id"] and (r.get("error") or isinstance(r.get("value"), (int, float))) and fresh(key, r.get("changed_at") or r["ran_at"])]
            if rs:
                lines = [f"NO RESULT: {clip(r['error'])}" if r.get("error") else result_line(r) for r in rs]
                add("test", key, max(r.get("changed_at") or r["ran_at"] for r in rs), f"Test {c['id']}", lines, {"proposal": t["id"].split(".")[0], "task": t["id"], "at": f"test:{c['id']}"},
                    f"{t['id']} · {t['title']}", "bad" if any(r.get("error") for r in rs) else "")
        for a in t["artifacts"]:
            key = f"plot:{t['id']} {a['title']}"
            new = [f for f in a["files"] if fresh(key, files.get(f["path"], 0))]
            if new:
                add("plot", key, max(files[f["path"]] for f in new), a["title"], [f"{len(new)} files changed" if len(new) > 1 else new[0]["name"]],
                    {"proposal": t["id"].split(".")[0], "task": t["id"], "at": f"art:{a['title']}"}, f"{t['id']} · {t['title']}")
        if t["readme_path"] and fresh(f"doc:{t['id']}", files.get(t["readme_path"], 0)):
            add("doc", f"doc:{t['id']}", files[t["readme_path"]], "Write-up", [], {"proposal": t["id"].split(".")[0], "task": t["id"], "at": "readme"}, f"{t['id']} · {t['title']}")
    for p in props:
        for x in p["docs"]:
            if fresh(f"doc:{p['id']}/{x['name']}", files.get(x["path"], 0)):
                add("doc", f"doc:{p['id']}/{x['name']}", files[x["path"]], x["name"][:-3].capitalize(), [], {"proposal": p["id"], "at": f"doc:{x['name']}"})
    for x in docs:
        if fresh(f"doc:{x['name']}", files.get(x["path"], 0)):
            add("doc", f"doc:{x['name']}", files[x["path"]], x["name"], [], {"at": f"global:{x['name']}"})

    # edits and additions by agents. What was added together with a new task, or a queue item added for a task, is part of that task's update
    mine, about = {}, {}
    for e in events:
        if e["who"] == "human" or e["t"] <= d["since"] or e["what"].startswith(SKIP) or re.search(r" (marked as analysed|auto pull|auto tests|auto figures|pull every min)$", e["what"]):
            continue
        key, where = place(e, tasks, items)
        if fresh(f"edit:{key}", e["t"]):
            mine.setdefault(key, []).append(e)
            about[key] = where
    new_tasks = {k for k, es in mine.items() if k in tasks and any(e["what"].startswith("added task ") for e in es)}
    home = {}
    for key, es in mine.items():
        where = about[key]
        if key != where.get("task") and where.get("task") in new_tasks:
            home[key] = where["task"]
        elif where.get("item") and any(e["what"].startswith("added item ") for e in es):
            home[key] = next((t for t in items[where["item"]]["tasks"] if t in mine), key)
    for key, es in mine.items():
        if home.get(key, key) != key:
            continue
        inside = [k for k, h in home.items() if h == key and k != key]
        where, t = about[key], tasks.get(about[key].get("task"))
        lines = describe(es, key)
        count = {many: sum(f" {w}:" in k for k in inside) for w, many in (("H", "hypotheses"), ("test", "tests"), ("art", "figures"))}
        if any(count.values()):
            lines.append("With " + ", ".join(f"{n} {'hypothesis' if n == 1 and many == 'hypotheses' else many[:-1] if n == 1 else many}" for many, n in count.items() if n))
        if not lines:
            continue
        at, name = where.get("at", ""), key.split(":", 1)[-1]
        hyp = next((x for x in t["hypotheses"] if at == f"H:{x['id']}"), None) if t else None
        title = (f"{hyp['id']}: {clip(hyp['text'])}" if hyp else f"Test {name}" if at.startswith("test:") else f"Figure: {name}" if at.startswith("art:") else t["title"] if t
                 else name if "item" in where else "Queue" if key == "queue" else "Proposal")
        sub = f"{t['id']} · {t['title']}" if t and at else t["id"] if t else ", ".join(items[where["item"]]["tasks"]) if "item" in where else ""
        add("new" if key in new_tasks else "edit", f"edit:{key}", max(e["t"] for k in [key, *inside] for e in mine[k]), title, lines, where, sub, covers=[f"edit:{k}" for k in [key, *inside]])
    for u in out:   # an item belongs to the proposal of its first task
        if "item" in u["place"] and items[u["place"]["item"]]["tasks"]:
            u["place"]["proposal"] = items[u["place"]["item"]]["tasks"][0].split(".")[0]
    return sorted(out, key=lambda u: -u["t"])


def dismiss(seen):
    """``seen``: {thing: time of its newest change that the reader saw}. A later change shows it again."""
    d = dismissed()
    for k, t in seen.items():
        d["by"][str(k)] = max(d["by"].get(str(k), 0), float(t))
    store.dump(SEEN, d)
