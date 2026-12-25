"""Template for an auto-test. Fill in the two marked places and delete the line that stops it.

    python3 tests/my_test.py RUN [RUN ...]        # one run per seed
"""

import json
import os
import statistics
import sys

from labtest import RUNS, Report, finished

raise SystemExit("This script is still the template: fill in the marked places, then delete this line.")

values, used = [], sys.argv[1:]
for name in used:
    path = f"{RUNS}/{name}/results.json"
    if os.path.exists(path):   # a partial result: use what is there
        with open(path) as f:
            values.append(json.load(f)["loss"])  # (1) your measurement: one number per run

rep = Report()
if len(values) < 2:
    rep.add("my_test", "The loss is below 0.1", None, "", "the 95 % interval lies below 0.1", "inconclusive", finished=False, note="needs two runs")
else:
    m, se = statistics.mean(values), statistics.stdev(values) / len(values) ** 0.5
    t = {2: 12.7, 3: 4.30, 4: 3.18, 5: 2.78, 6: 2.57, 7: 2.45, 8: 2.36, 9: 2.31, 10: 2.26}.get(len(values), 2.23)   # t distribution, 95 %
    lo, hi = m - t * se, m + t * se
    rep.add("my_test", "The loss is below 0.1", m, "", "the 95 % interval lies below 0.1",  # (2) your criterion, written before the results are in
            "pass" if hi < 0.1 else "fail" if lo > 0.1 else "inconclusive", ci=(lo, hi), finished=finished(*used))
rep.save(inputs=used)
