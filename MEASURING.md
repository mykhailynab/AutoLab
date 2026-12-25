# How results are measured

One standard for the whole project, so that numbers can be compared. The first part holds everywhere. The second is yours to fill in, before the first real comparison.

## Principles
1. **One main metric, chosen before the results.** Others may explain it; they do not replace it afterwards.
2. **Held-out test cases.** What is tested on was never trained on, nor used to choose settings. If you picked the best of several arms on the test cases, confirm it on new ones.
3. **The unit is the test case, and each counts once.** Measure the share of cases, not of events: a rate per step or per attempt mixes success with speed, and gives easy cases more weight.
4. **Every case has an outcome.** Crashes, timeouts and missing outputs count as failures. Do not drop them.
5. **Compare in pairs.** Both arms see the same cases with the same seeds. Report the difference with its 95 % interval, not two separate intervals (`tests/compare.py`).
6. **Know what an interval covers.** Many test cases say how sure you are about *these two trained models*. A claim about a *method* needs several training seeds, and an interval over them (`over=runs`).
7. **"No difference" needs a test too.** A large p value is not equality. Name the largest difference that would not matter, and test that the interval lies within it (`= x` in `tests/compare.py`).
8. **Write the criterion down first**, in the test: the limit, the seeds, the baseline. Later changes are explained in the log.
9. **Many comparisons find something by chance.** Say how many you made. Confirm surprising ones with new seeds.
10. **A baseline deserves the same care**: same budget, same tuning, same code version.
11. **Say when a number is biased or incomplete.** Tests have the flags `biased` and `finished` for that.

## How many cases and seeds?
The 95 % interval of a share measured on n cases is about ± 1/√n at worst: ± 10 points for 100 cases, ± 3 for 1000. A paired difference is usually narrower.
With 2 seeds a t interval over seeds is very wide (factor 12.7); with 3 it is 4.3, with 5 it is 2.8. Two seeds can expose an unstable method. They rarely prove a small effect.

## The standard evaluation of this project
*Fill in, and keep it current.*

| | |
|---|---|
| Main metric | … (exact definition, unit, which direction is better) |
| A case is | … (an image, a robot, a patient, a question) |
| Test cases | … (how many, where they come from, why training never saw them) |
| What counts as failure | … |
| Evaluation seeds | … |
| Training seeds for a claim | … |
| Smallest difference that matters | … |
| Command | `python3 methods/…` |
| Files it writes | `results.json`, `samples.csv` with the columns `unit`, … |

**Known limits:** …

**Older results that must not be compared with this standard:** …
