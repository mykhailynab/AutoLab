"""Helper for auto-tests: collects results and writes them where the lab expects them ($LAB_RESULT).

    from labtest import RUNS, Report, dig, finished
    r = Report()
    r.add("b_gt_a", "B is more accurate than A on held-out data", 2.4, "pp", "the 95 % interval lies above 0",
          "pass", ci=(1.1, 3.7), p=2e-4, type="difference", finished=finished("a_s1", "b_s1"))
    r.save(inputs=["a_s1", "b_s1"])

``verdict``: pass, fail or inconclusive. ``type``: value, difference, equivalence or binary. ``biased``: the number should not be trusted (say why in ``note``).
``finished``: False while more data for this very result is still expected; the site then calls it preliminary.
``dig(data, "test.accuracy")`` reads a value from nested JSON data; names may contain dots themselves.
``inputs``: names of the queue items the test read; the site flags the test as outdated when one of them is rerun.
"""

import json
import os

RUNS = os.environ.get("RUNS") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "runs")


def finished(*names):
    """Whether all of these queue items have completed."""
    return all(os.path.exists(f"{RUNS}/{n}/DONE") for n in names)


def dig(data, path):
    """The value at a dotted path (``test.accuracy``, ``layers.0.size``). A name may contain dots: ``errors.within_0.1_pct``. KeyError if there is none."""
    if isinstance(data, list):
        i, _, rest = path.partition(".")
        if not i.isdigit() or int(i) >= len(data):
            raise KeyError(path)
        return dig(data[int(i)], rest) if rest else data[int(i)]
    if isinstance(data, dict):
        if path in data:
            return data[path]
        for k in sorted(data, key=len, reverse=True):
            if path.startswith(k + "."):
                try:
                    return dig(data[k], path[len(k) + 1:])
                except KeyError:
                    pass
    raise KeyError(path)


class Report:
    def __init__(self):
        self.results = []

    def add(self, id, description, value, unit, criterion, verdict, ci=None, p=None, type="value", biased=False,
            finished=True, note="", ci_level=95):
        assert verdict in ("pass", "fail", "inconclusive"), verdict
        num = lambda x: None if x is None or x != x or abs(x) == float("inf") else float(x)
        self.results.append(dict(id=id, description=description, type=type, value=num(value), unit=unit, criterion=criterion, verdict=verdict,
                                 ci=None if ci is None else [num(c) for c in ci], ci_level=ci_level, p=num(p), biased=bool(biased),
                                 finished=bool(finished), note=note))
        v = "no data" if value is None else f"{value:.3g} {unit}" + (f" [{ci[0]:.3g}, {ci[1]:.3g}]" if ci else "")
        print(f"{verdict.upper():<13} {id}: {v}   (passes if {criterion})" + (f"   {note}" if note else ""))

    def save(self, inputs=()):
        path = os.environ.get("LAB_RESULT")
        if path:
            with open(path, "w") as f:
                json.dump({"results": self.results, "inputs": sorted(set(inputs))}, f, indent=1)
