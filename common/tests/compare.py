"""Auto-test: is B better than A? The difference of two arms, with its interval, against a limit.

    python3 tests/compare.py "ID | what it says | A_s1,A_s2 | B_s1,B_s2 | > 0 | metric=accuracy" ["..."]

Each arm is a list of queue items, one per seed; the k-th of A belongs with the k-th of B (same seed, same test cases).

What is compared
    metric=NAME      the column of ``samples.csv`` in each run's folder: one row per test case, with a column ``unit`` that names the case
                     (robot, image, patient, question). file=NAME reads another CSV. If a run has no such file, NAME is a key of its ``results.json``.
    unit=pp scale=100    how to show the number
What the interval covers
    over=cases       (default with samples.csv) which test cases were drawn. Cases are paired between A and B; a case that occurs in several seeds counts as one
                     cluster. It does NOT cover how much two trainings of the same setup differ.
    over=runs        (default with results.json) how much runs differ: a t interval over the differences per seed. It needs two seeds, better five.
Limits
    > x    the 95 % interval of B - A lies above x          < x    ... below x          > -x   B is at most x worse (non-inferior)
    = x    A and B are equal within ± x: the 90 % interval lies between -x and x (two one-sided tests at 5 %)

The intervals use the t distribution. With few cases (< 30) or shares close to 0 or 1 they are too narrow: say so, or collect more.
Only the standard library is used.
"""

import csv
import json
import math
import os
import re
import sys

from labtest import RUNS, Report, dig, finished


def t_cdf(t, df):
    """P(T <= t), by Simpson's rule on the density after x = sqrt(df) tan(u), which makes it smooth and the range finite."""
    c = math.exp(math.lgamma((df + 1) / 2) - math.lgamma(df / 2)) / math.sqrt(math.pi)
    b, n = math.atan(abs(t) / math.sqrt(df)), 2000
    f = lambda u: math.cos(u) ** (df - 1)
    s = f(0) + f(b) + sum((4 if i % 2 else 2) * f(b * i / n) for i in range(1, n))
    return 0.5 + math.copysign(min(c * s * b / n / 3, 0.5), t)


def t_quantile(p, df):
    lo, hi = 0.0, 1e4
    for _ in range(60):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if t_cdf(mid, df) < p else (lo, mid)
    return hi


def samples(run, file, metric):
    """{unit: value} of one run, or None without the file. Several rows of one unit are averaged."""
    path = f"{RUNS}/{run}/{file}"
    if not os.path.exists(path):
        return None
    got = {}
    with open(path, newline="") as f:
        rows = csv.DictReader(f)
        missing = {"unit", metric} - set(rows.fieldnames or [])
        if missing:
            sys.exit(f"{run}/{file} has no column {', '.join(sorted(missing))}; it has {', '.join(rows.fieldnames or [])}.")
        for r in rows:
            v = {"true": 1.0, "false": 0.0}.get(r[metric].strip().lower())
            got.setdefault(r["unit"], []).append(float(r[metric]) if v is None else v)
    return {u: sum(v) / len(v) for u, v in got.items()}


def scalar(run, metric):
    path = f"{RUNS}/{run}/results.json"
    if not os.path.exists(path):
        return None
    with open(path) as f:
        v = json.load(f)
    try:
        return float(dig(v, metric))
    except (KeyError, TypeError, ValueError):
        sys.exit(f"{run}/results.json has no number {metric}.")


def over_cases(pairs):
    """Mean difference, its standard error and degrees of freedom; each case is one cluster over the seeds."""
    by, n = {}, 0
    for a, b in pairs:
        if a.keys() != b.keys():
            sys.exit(f"A and B were tested on different cases ({len(a.keys() - b.keys())} only in A, {len(b.keys() - a.keys())} only in B): they cannot be compared in pairs.")
        n += len(a)
        for u in a:
            s = by.setdefault(u, [0.0, 0])
            s[0] += b[u] - a[u]
            s[1] += 1
    m, g = sum(s for s, _ in by.values()) / n, len(by)
    if g < 2:
        return m, None, 0
    return m, math.sqrt(g / (g - 1) * sum((s - m * k) ** 2 for s, k in by.values())) / n, g - 1


def over_runs(d):
    m, n = sum(d) / len(d), len(d)
    return m, math.sqrt(sum((x - m) ** 2 for x in d) / (n - 1) / n) if n > 1 else None, n - 1


def compare(spec, rep):
    parts = [x.strip() for x in spec.split("|")]
    if len(parts) < 5 or not (m := re.fullmatch(r"(>|<|=)\s*(-?[\d.]+)", parts[4])):
        sys.exit(f"Not understood: {spec!r}. Expected: \"ID | text | A_s1,A_s2 | B_s1,B_s2 | > 0 | metric=NAME\"")
    id, text, op, limit = parts[0], parts[1], m[1], float(m[2])
    A, B = ([x.strip() for x in p.split(",") if x.strip()] for p in parts[2:4])
    opt = dict(x.split("=", 1) for x in parts[5:])
    if set(opt) - {"metric", "file", "unit", "scale", "over"} or "metric" not in opt:
        sys.exit("Options are metric=NAME (needed), file=, unit=, scale= and over=cases or over=runs.")
    if len(A) != len(B):
        sys.exit("A and B need the same number of runs: the k-th of each are compared with each other.")
    metric, k = opt["metric"], float(opt.get("scale", 1))
    pairs, how, missing = [], set(), []
    for a, b in zip(A, B):
        x = [samples(r, opt.get("file", "samples.csv"), metric) for r in (a, b)]
        kind = "cases"
        if None in x:
            x, kind = [scalar(r, metric) for r in (a, b)], "runs"
        if None in x:
            missing += [r for r, v in zip((a, b), x) if v is None]
            continue
        pairs.append(x)
        how.add(kind)
    if len(how) > 1:
        sys.exit("Some runs have samples.csv and others only results.json.")
    over = opt.get("over") or (how.pop() if how else "cases")
    m_ = se = None
    if pairs:
        if over == "cases":
            if not isinstance(pairs[0][0], dict):
                sys.exit("over=cases needs a samples.csv in every run.")
            m_, se, df = over_cases(pairs)
        else:
            mean = lambda v: sum(v.values()) / len(v) if isinstance(v, dict) else v
            m_, se, df = over_runs([mean(b) - mean(a) for a, b in pairs])
    level = 90 if op == "=" else 95
    word = {"=": f"the 90 % interval lies between {-limit:g} and {limit:g}", ">": f"the 95 % interval of B − A lies above {limit:g}", "<": f"the 95 % interval of B − A lies below {limit:g}"}[op]
    ci = p = None
    verdict, note = "inconclusive", f"no results yet from {', '.join(missing)}" if missing else ""
    if m_ is not None:
        m_ *= k
        if se is None:
            note = "; ".join(x for x in (note, "an interval needs at least two " + over) if x)
        else:
            se *= k
            w = t_quantile(0.5 + level / 200, df) * se
            ci = (m_ - w, m_ + w)
            tail = lambda x: 1 - t_cdf(x / se, df) if se else float(x <= 0)     # one-sided p that the true value is not above
            if op == "=":
                p = max(tail(m_ + limit), tail(limit - m_))
                verdict = "pass" if -limit < ci[0] and ci[1] < limit else "fail" if ci[0] > limit or ci[1] < -limit else "inconclusive"
            else:
                p = min(1.0, 2 * min(tail(m_ - limit), tail(limit - m_)))
                verdict = "inconclusive" if ci[0] <= limit <= ci[1] else "pass" if (m_ > limit) == (op == ">") else "fail"
            n = df + 1
            note = "; ".join(x for x in (note, f"{n} {over}, {len(pairs)} seed(s)" + (", variation between trainings not covered" if over == "cases" else "")) if x)
    rep.add(id, text, m_, opt.get("unit", ""), word, verdict, ci=ci, p=p, type="equivalence" if op == "=" else "difference", ci_level=level,
            finished=not missing and finished(*A, *B), note=note)
    return A + B


if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] in ("-h", "--help"):
        sys.exit(__doc__)
    report = Report()
    report.save(inputs=[r for s in sys.argv[1:] for r in compare(s, report)])
