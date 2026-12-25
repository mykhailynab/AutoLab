"""Wait until something needs an agent's attention, print it and exit: ``lab.py watch``. Run it as a background task; its end wakes the agent.

It exits when

* queue items have finished. Short ones are collected for 15 minutes, or until a long one (> 30 min) runs or nothing runs any more; a failed or cancelled one is reported at once;
* a running item looks wrong: silent for 20 minutes, errors in its log, a value in its ``progress.jsonl`` that is not finite, or whatever ``common/health.py`` finds
  (optional: ``check(name, health) -> [(short id, text)]``, see docs/HOWTO.md). Looked at every 10 minutes, each worry is reported once per run;
* a server's folder nears its size limit, or a server cannot be reached for 20 minutes;
* a human wrote a note for agents, edited something or changed the queue: 3 minutes after the last change, or when "Send now" is pressed.

What was reported is kept in ``state/watch_seen.json``: a restart misses nothing. ``--once`` prints the state and ends. What it saw goes to ``state/watch_log.txt``.
"""

import importlib.util
import math
import os
import time

from . import api, ops, remote, store

SEEN, LOG, WATCHER = f"{store.STATE}/watch_seen.json", f"{store.STATE}/watch_log.txt", f"{store.STATE}/watcher.json"
END = ("done", "failed", "cancelled")
LOOK_S, QUIET_S, LOST_S, COLLECT_S = 600, 1200, 1200, 900
DISK_ALERTS = (90, 95, 98)   # % of the limit


def note(text):
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(f"{time.strftime('%F %H:%M')}  {text}\n")


def refresh():
    """Ask the servers whose state is older than a minute; an open website does it already."""
    for x in store.servers():
        if not x["paused"] and time.time() - (remote.cached(x["name"])["tried_at"] or 0) > 75:
            ops.execute(ops.Op("server", "poll"), lambda op: remote.call(op, x, {"op": "state"}) and None)


def own_check():
    path = f"{store.COMMON}/health.py"
    if not os.path.exists(path):
        return lambda name, health: []
    spec = importlib.util.spec_from_file_location("health", path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m.check


def worries(name, h):
    """[(short id, text)] about one running item."""
    out = [("error", "its log has: " + h["errors"][-1])] if h.get("errors") else []
    if (h.get("quiet_s") or 0) > QUIET_S:
        out.append(("silent", f"nothing written for {h['quiet_s'] / 60:.0f} min"))
    rows = h.get("progress") or []
    bad = sorted(k for k, v in (rows[-1] if rows and isinstance(rows[-1], dict) else {}).items() if isinstance(v, float) and not math.isfinite(v))
    if bad:
        out.append(("nan", f"not finite: {', '.join(bad)}"))
    try:
        out += own_check()(name, h)
    except Exception as e:
        out.append(("health.py", f"common/health.py failed: {type(e).__name__}: {e}"))
    return out


def human():
    """What humans changed and is due (``store.notify``). Notes still being written wait."""
    n = store.notify()
    return [e for e in n["pending"] if (due := n["due"][store.thread(e)]) is not None and time.time() >= due]


def main(argv=()):
    once = "--once" in argv
    ends = lambda its: {f"{i['name']}#{len(i['attempts'])}": i for i in its if i["state"] in END and i["attempts"]}
    if not os.path.exists(SEEN):
        store.dump(SEEN, sorted(ends(api.item_views())))
    if not os.path.exists(WATCHER):
        store.dump(WATCHER, {"reported": max([e["n"] for e in store.events()], default=0)})
    seen, looked, started, said_error = set(store.load(SEEN)), 0.0, time.time(), None
    while True:
        why, said = [], human()
        if not once:
            store.dump(WATCHER, {**store.load(WATCHER, {}), "alive": time.time()})
        its, new = [], {}
        try:
            refresh()
            its = api.item_views()
            said_error = None
        except Exception as e:   # a file that is being written, say; reported if it lasts
            said_error = said_error or (time.time(), f"{type(e).__name__}: {e}")
            if time.time() - said_error[0] > 60:
                why.append(f"the watcher cannot read the lab: {said_error[1]}")
        new = {k: i for k, i in ends(its).items() if k not in seen}
        run, queued = [i for i in its if i["state"] in api.ACTIVE], [i for i in its if i["state"] == "queued"]
        for x in store.servers():
            if x["paused"]:
                continue
            c, key = remote.cached(x["name"]), f"!{x['name']}:lost"
            beat = ((c["state"] or {}).get("heartbeat_age") or 0) > 300 and not c["error"]
            if time.time() - max(c["ok_at"] or 0, started if not c["ok_at"] else 0) > LOST_S or beat:
                if key not in seen and any(i["on"] == x["name"] for i in run + queued):
                    why.append(f"{x['name']}: " + ("its queue runner has stopped" if beat else f"not reached for 20 min: {c['error']}"))
                    seen.add(key)
            elif not c["error"]:
                seen.discard(key)
        if time.time() - looked > LOOK_S:
            looked = time.time()
            for i in run:
                h = (remote.jobs_on(i["on"]).get(i["name"]) or {}).get("health")
                bad = worries(i["name"], h) if h and i["state"] == "running" else []
                note(f"{i['name']}: {i['label']}" + (f", silent for {h['quiet_s']:.0f} s" if h and h.get("quiet_s") is not None else "") + (f", {h['progress'][-1]}" if h and h.get("progress") else "")
                     + ("  WORRY: " + "; ".join(t for _, t in bad) if bad else ""))
                run_id = f"{i['name']}#{len(i['attempts'])}"
                why += [f"{i['name']} on {i['on']}: {t}" for k, t in bad if f"!{run_id}:{k}" not in seen]
                seen |= {f"!{run_id}:{k}" for k, _ in bad}
            for i in queued:
                if i["stale"] and f"!{i['name']}:stale" not in seen:
                    why.append(f"{i['name']}: {i['on']} has another version of this waiting item than the lab")
                    seen.add(f"!{i['name']}:stale")
            for x in store.servers():
                used, limit = ((remote.cached(x["name"])["state"] or {}).get("stats") or {}).get("disk_gb") or [None, None]
                over = [p for p in DISK_ALERTS if used and limit and 100 * used > p * limit]
                if any(f"!{x['name']}:disk{p}" not in seen for p in over):
                    why.append(f"{x['name']}: the lab's folder holds {used:.1f} of {limit:g} GB. Tell the user; delete nothing without asking")
                seen = {k for k in seen if not k.startswith(f"!{x['name']}:disk")} | {f"!{x['name']}:disk{p}" for p in over}
        waited = max([time.time() - (i["attempts"][-1].get("end") or time.time()) for i in new.values()], default=0)
        if any(i["state"] != "done" for i in new.values()):
            why.append("an item failed or was cancelled")
        elif new and (not (queued or run) or waited > COLLECT_S or any((i["est_min"] or 0) > 30 for i in run)):
            why.append("items finished")
        if said:
            why.append("a human changed something (all changes: lab.py read SCOPE)\n" + "\n".join(
                f"{e['scope']} | {e['what']}" + ("" if e["new"] is None else f"\n    before: {e['old']}\n    now: {e['new']}") for e in said))
        if once:
            return print("\n".join(why + [f"Running: {', '.join(i['name'] for i in run) or 'nothing'}. Waiting: {len(queued)}."]))
        if why:
            print("\n".join(why))
            for i in new.values():
                print(i["label"], i["name"], "on", i["on"], ",".join(i["tasks"]))
            store.dump(SEEN, sorted(seen | set(new)))
            store.dump(WATCHER, {**store.load(WATCHER, {}), "alive": 0, **(store.told(said) if said else {})})
            return
        for _ in range(30):   # a pressed "Send now" is noticed within 2 seconds
            time.sleep(2)
            if human():
                break
