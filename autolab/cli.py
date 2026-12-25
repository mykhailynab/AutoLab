"""Command line of the experiment site: the same API, for agents and humans, with or without the website running.

    lab.py serve [--port 8765]                     open the website
    lab.py list [P2]                               proposals and tasks with their state
    lab.py show P2.T3 | P2 | Q12 | queue           one thing in full
    lab.py read P2 | queue                         what others changed since you last read it (needed before you write)
    lab.py do ACTION key=value ...                 any action of the API; `lab.py actions` lists them. Values are JSON or text
                                                   (@file reads the value from a file)
Shortcuts for the common actions:
    lab.py add-task P2 "Title" objective=... spec_ref=...      lab.py set-task P2.T3 abstract @text.md
    lab.py add-hypothesis P2.T3 "Text" tests='["id"]'          lab.py set-hypothesis P2.T3 H1 status confirmed
    lab.py set-test P2.T3 sr "python3 tests/compare.py ..." results='["b_gt_a"]' hypothesis=H1
    lab.py set-artifact P2.T3 "Title" fig.png command="python3 ... --out $TASK"
    lab.py set-doc item NAME @text.md              lab.py set-doc test sr @text.md task=P2.T3     (or artifact "Title"): its documentation.
                                                   New items, tests and artifacts need it at once: add doc=@text.md
    lab.py message P2.T10 "Short answer or status"  shown under the notes until dismissed; also P2, "P2.T10 H2" or an item (at most 500 characters)
    lab.py add-item NAME "command" doc=@text.md task=P2.T3 needs='["base_s1"]' est_min=12
                                                   (kind=task|smoke|analysis, server=NAME; `lab.py actions` lists every field)
    lab.py add-smoke Q12 command="short version"   a short run that has to pass before Q12 starts
    lab.py enqueue Q12 Q13    run|cancel|stop|resume|backlog Q12    queue-task P2.T3    autostart on|off [server=NAME]
    lab.py first Q14 Q12                           move waiting items to the front of their queue, in this order
    lab.py pull P2.T3    tests P2.T3    figures P2.T3    log Q12    instructions P2.T7
Servers (a human adds them on the website, see docs/SERVERS.md):
    lab.py servers                                 the connections, their limits and their state
    lab.py status    sync [NAME]    start-runner [NAME]    test-server NAME
    lab.py move SERVER Q12 Q13                     run items on another server     copy-results Q12 SERVER   for items there that need them
    lab.py runner [NAME]                           on the computer that shall run the jobs of a server of type local: run them, until Ctrl+C
Setting up and watching:
    lab.py init                                    create the lab's own git repository     lab.py selftest   try everything in a temporary copy
    lab.py watch [--once]                          wait until something needs an agent's attention, print it and exit

You act as agent "agent" unless --as NAME (or $LAB_AGENT) says otherwise. Use a different name per parallel agent.
"""

import json
import os
import sys
import time

from . import api, ops, remote, store

SHORT = {  # shortcut -> (action, positional argument names; a final "*x" takes the rest)
    "add-task": ("add_task", ["proposal", "title"]), "set-task": ("set_task", ["id", "field", "value"]),
    "add-proposal": ("add_proposal", ["title", "type"]), "set-proposal": ("set_proposal", ["id", "field", "value"]),
    "add-hypothesis": ("add_hypothesis", ["task", "text"]), "set-hypothesis": ("set_hypothesis", ["task", "id", "field", "value"]),
    "set-test": ("set_test", ["task", "id", "command"]), "set-artifact": ("set_artifact", ["task", "title", "file"]),
    "add-item": ("add_item", ["name", "command"]), "set-item": ("set_item", ["id", "field", "value"]),
    "add-smoke": ("add_smoke", ["id"]), "enqueue": ("enqueue", ["*items"]), "queue-task": ("queue_task", ["task"]),
    "backlog-task": ("backlog_task", ["task"]), "run": ("run_now", ["id"]), "cancel": ("cancel_item", ["id"]),
    "stop": ("stop_item", ["id"]), "resume": ("resume_item", ["id"]), "backlog": ("backlog_item", ["id"]),
    "first": ("first_items", ["*items"]), "autostart": ("set_autostart", ["on"]), "pull": ("pull_results", ["task"]), "tests": ("run_tests", ["task", "only"]),
    "figures": ("update_figures", ["task", "title"]), "log": ("show_log", ["id"]), "sync": ("sync_code", ["name"]),
    "status": ("refresh_server", ["name"]), "start-runner": ("start_runner", ["name"]), "test-server": ("test_server", ["name"]), "init": ("init_repo", []),
    "move": ("move_items", ["server", "*items"]), "copy-results": ("copy_results", ["id", "server"]), "instructions": ("instructions", ["task"]), "mark-rerun": ("mark_rerun", ["id", "on"]),
    "set-doc": ("set_doc", ["kind", "id", "text"]), "message": ("add_message", ["about", "text"]), "link-items": ("link_items", ["task", "*items"]),
}
TEXT = {"title", "text", "objective", "spec_ref", "command", "name", "note", "reason", "instructions", "id", "task", "doc", "about", "server", "expects"}


def value(key, s):
    if s.startswith("@"):
        return open(s[1:], encoding="utf-8").read()
    if s in ("on", "off"):
        return s == "on"
    if key in TEXT:
        return s
    try:
        return json.loads(s)
    except ValueError:
        return s


def parse(names, words):
    args, pos = {}, list(names)
    for w in words:
        k, eq, v = w.partition("=")
        if eq and k.isidentifier() and not (pos and pos[0] in ("command", "text", "title", "value")):
            args[k] = value(k, v)
        elif pos and pos[0].startswith("*"):
            args.setdefault(pos[0][1:], []).append(w)
        elif pos:
            k = pos.pop(0)
            args[k] = value(k, w)
        else:
            raise store.Refused(f"Unexpected argument {w!r}.")
    return args


def ago(t):
    if not t:
        return "never"
    s = time.time() - t
    return f"{s:.0f} s ago" if s < 90 else f"{s / 60:.0f} min ago" if s < 5400 else f"{s / 3600:.1f} h ago"


def show_list(st, only=None):
    for p in st["proposals"]:
        if only in (None, p["id"]):
            print(f"{p['id']}  {p['title']}  [{p['type']}, {p['status']}]")
            for t in p["tasks"]:
                print(f"  {t['id']:<7} {t['label']:<20} {t['title']}")


def show_queue(st):
    by = {i["name"]: i for i in st["items"]}
    if not st["servers"]:
        print("No server has been set up yet. A human adds one on the website (lab.py serve).")
    for s in st["servers"]:
        print(f"{s['name']}{' (default)' if s['default'] else ''}: " + ("paused" if s["paused"] else f"rev {s['rev']}, auto-start {'on' if s['autostart'] else 'off'}, code {s['code']}, last contact {ago(s['ok_at'])}")
              + (f", ERROR {s['error']}" if s["error"] else ""))
        for i in [i for i in st["items"] if i["state"] in api.ACTIVE and i["on"] == s["name"]] + [by[n] for n in s["order"] if n in by]:
            when = " -> ".join(time.strftime("%a %H:%M", time.localtime(x)) for x in i["when"]) if i["when"] and all(i["when"]) else ""
            print(f"  {i['id']:<5} {i['name']:<24} {i['label']:<12} {when}  {', '.join(i['tasks'])}  {i['blocked'] or i['held'] or ''}")


def show_servers(st):
    if not st["servers"]:
        return show_queue(st)
    for s in st["servers"]:
        x, gb = s["stats"] or {}, lambda v: "?" if not v or v[0] is None else f"{v[0]:.0f} of {v[1]:.0f} GB" if v[1] else f"{v[0]:.1f} GB"
        print(f"{s['name']}{' (default)' if s['default'] else ''}: {s['type']}{' ' + s['host'] if s['host'] else ''}, folder {s['folder']}, {s['slots']} at a time"
              + (", paused" if s["paused"] else "") + (f"\n  ERROR {s['error']}" + (f". To start it, on the host: {s['runner']}" if s["runner"] else "") if s["error"] else ""))
        if x:
            print(f"  runs on {s['runs_on']}: CPU {x.get('cpu_pct', 0):.0f} %, RAM {gb(x.get('ram_gb'))}, disk {gb(x.get('disk_gb'))}, "
                  + (", ".join(f"GPU {g[0]} {g[3]:.0f} % {g[1]:.0f} of {g[2]:.0f} GB" for g in x.get("gpus") or []) or "no GPU") + f"  ({ago(s['ok_at'])})")
        if s["note"]:
            print("  " + s["note"].replace("\n", "\n  "))


def show(st, ref):
    if ref == "queue":
        return show_queue(st)
    for p in st["proposals"]:
        if p["id"] == ref:
            print(json.dumps({k: v for k, v in p.items() if k != "tasks"}, indent=1, ensure_ascii=False))
            return show_list(st, ref)
        for t in p["tasks"]:
            if t["id"] == ref:
                return print(json.dumps(t, indent=1, ensure_ascii=False))
    for i in st["items"]:
        if ref in (i["id"], i["name"]):
            return print(json.dumps(i, indent=1, ensure_ascii=False))
    raise store.Refused(f"Nothing is called {ref}.")


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    who = os.environ.get("LAB_AGENT", "agent")
    if "--as" in argv:
        i = argv.index("--as")
        who = argv[i + 1]
        del argv[i:i + 2]
    if who == "human":
        sys.exit("On the command line you are an agent. Humans use the website, or edit the .md files.")
    if not argv or argv[0] in ("-h", "--help", "help"):
        return print(__doc__)
    cmd, rest = argv[0], argv[1:]
    if cmd == "selftest":
        from . import selftest
        return selftest.main(rest)
    try:
        store.first_start()
        if cmd == "runner":
            srv = store.find_server(next((x for x in rest if not x.startswith("-")), None) or next((x["name"] for x in store.servers() if x["type"] == "local"), ""))
            if srv["type"] != "local":
                raise store.Refused(f"{srv['name']} is an ssh server; its runner starts there: lab.py start-runner {srv['name']}")
            return os.execv(sys.executable, [sys.executable, *remote.runner_argv(srv), *(["--take-over"] if "--take-over" in rest else [])])
        if cmd == "watch":
            from . import watch
            return watch.main(rest)
        if cmd == "servers":
            return show_servers(api.state())
        if cmd == "serve":
            from . import server
            return server.main(rest)
        if cmd == "list":
            return show_list(api.state(), *rest[:1])
        if cmd == "show":
            return show(api.state(), rest[0])
        if cmd == "actions":
            for n, f in sorted(api.ACTIONS.items()):
                a = f.__code__.co_varnames[1:f.__code__.co_argcount]
                print(f"{n}({', '.join(a)})\n    {(f.__doc__ or '').strip().splitlines()[0] if f.__doc__ else ''}")
            return
        if cmd == "read":
            r = api.do("read_scope", who, {"scope": rest[0]})
            for e in r["changes"]:
                print(f"[{time.strftime('%F %H:%M', time.localtime(e['t']))}] {e['who']}: {e['what']}")
                if e["old"] is not None or e["new"] is not None:
                    print(f"    was: {e['old']}\n    now: {e['new']}")
            return print("Nothing new." if not r["changes"] else f"{len(r['changes'])} change(s) read.")
        name, pos = (rest[0], []) if cmd == "do" else SHORT.get(cmd, (None, None))
        if name is None:
            raise store.Refused(f"Unknown command {cmd}. See lab.py --help.")
        r = api.do(name, who, parse(pos, rest[1:] if cmd == "do" else rest), background=False)
        store.commit(f"{who}: {name} {' '.join(w for w in rest if len(w) < 40)[:80]}")
    except store.Refused as e:
        sys.exit(f"Refused: {e}")
    if isinstance(r, ops.Op):
        if r.state != "done":
            sys.exit(f"{r.state}: {r.error or r.label}")
        print(r.message or "ok")
        if name in ("refresh_server", "enqueue", "commit_queue", "first_items", "run_now", "cancel_item", "stop_item", "resume_item", "set_autostart", "queue_task", "move_items"):
            show_queue(api.state())
    elif r:
        print(r.get("text") or r.get("message") or json.dumps(r, ensure_ascii=False))
    else:
        print("ok")
