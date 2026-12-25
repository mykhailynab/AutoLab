"""Auto-test: a number in a JSON file against a limit.

    python3 tests/value_check.py "ID | what it says | RUN | KEY | > 0.9" ["..."]

RUN is a queue item; its ``results.json`` is read (add ``| file=other.json`` for another file in its folder). KEY is a key of that file; dots go
deeper (``test.accuracy``, ``layers.0.size``), and names may contain dots themselves. The limit is ``> x``, ``>= x``, ``< x``, ``<= x`` or ``= x`` (add ``| tol=0.01`` to allow a distance).
``| unit=ms`` is shown behind the number. The number has no uncertainty here: for a comparison between runs use ``tests/compare.py``.
"""

import json
import operator
import os
import re
import sys

from labtest import RUNS, Report, dig, finished

OPS = {">": operator.gt, ">=": operator.ge, "<": operator.lt, "<=": operator.le}
rep, used = Report(), []
if len(sys.argv) < 2 or sys.argv[1] in ("-h", "--help"):
    sys.exit(__doc__)
for spec in sys.argv[1:]:
    parts = [x.strip() for x in spec.split("|")]
    if len(parts) < 5 or not (m := re.fullmatch(r"(>=|<=|>|<|=)\s*(\S+)", parts[4])):
        sys.exit(f"Not understood: {spec!r}. Expected: \"ID | text | RUN | KEY | > 0.9\"")
    id, text, run, key = parts[:4]
    opt = dict(x.split("=", 1) for x in parts[5:])
    limit, tol = float(m[2]), float(opt.get("tol", 0))
    used.append(run)
    path, note, v = f"{RUNS}/{run}/{opt.get('file', 'results.json')}", "", None
    if os.path.exists(path):
        with open(path) as f:
            v = json.load(f)
        try:
            v = float(dig(v, key))
        except (KeyError, TypeError, ValueError):
            v, note = None, f"{os.path.basename(path)} of {run} has no number {key}"
    else:
        note = f"{run} has no {os.path.basename(path)} yet"
    ok = None if v is None else abs(v - limit) <= tol if m[1] == "=" else OPS[m[1]](v, limit)
    rep.add(id, text, v, opt.get("unit", ""), f"the value is {parts[4]}" + (f" ± {tol:g}" if tol else ""),
            "inconclusive" if ok is None else "pass" if ok else "fail", finished=finished(run) and v is not None, note=note)
rep.save(inputs=used)
