"""Template for a figure (needs matplotlib). Change what is drawn (1) and delete the line that stops it.

    python3 analysis/my_figure.py --out DIR RUN [RUN ...]
"""

import argparse
import csv
import os

raise SystemExit("This script is still the template: fill in the marked places, then delete this line.")

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

ap = argparse.ArgumentParser()
ap.add_argument("--out", required=True)
ap.add_argument("runs", nargs="+")
a = ap.parse_args()
RUNS = os.environ.get("RUNS", "../runs")

fig, ax = plt.subplots(figsize=(7, 4.2), layout="constrained")
for name in a.runs:
    path = f"{RUNS}/{name}/samples.csv"
    if not os.path.exists(path):  # a partial figure: draw what is there
        continue
    with open(path, newline="") as f:
        rows = list(csv.DictReader(f))
    # (1) your drawing: here, a histogram of one column
    ax.hist([float(r["error"]) for r in rows], bins=40, histtype="step", label=name)
ax.set(xlabel="Error (unit)", ylabel="Test cases", title="Say the takeaway here, in one sentence")
if ax.has_data():
    ax.legend(frameon=False)
os.makedirs(a.out, exist_ok=True)
fig.savefig(f"{a.out}/my_figure.png", dpi=170)
