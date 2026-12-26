# Adding things by hand

You can do everything here without an agent. Every field, verdict, test, figure and waiting queue item on the website has its own *Edit* button. New things are
added at the end of an open task, under *Add to this task*. The terminal offers the same. `lab.py` is short for `python3 <the lab's folder>/lab.py`.

## Open the website
```bash
python3 lab/lab.py serve        # then open http://localhost:8765
```
It works without a connection too, and then shows the last known queue with its age. Closing it does not touch running jobs.
Several copies may be open at once, also one on a host and one in its container: they share the same files, writes wait for each other, and only one copy pulls
results automatically. If the website runs in a container whose port is not published, run on the host
`python3 lab/autolab/tunnel.py CONTAINER` (`--engine docker` for Docker), then open http://localhost:8765.

## A new task
Website: *New task* at the end of a proposal. It starts as NOT IMPLEMENTED. Fill in the objective, the part of the spec, and the hypotheses. Then either
- press *Copy instructions for the agent* and paste the text into your coding agent, or
- add the queue items yourself and set *implemented*.

## A queue item (a run)
To find one, use the search field above the queue's tabs. It looks through all items on every server, whatever their state, by name, number, task, server and note; several words must all match. Empty it or click a tab to leave.

| field | meaning |
|---|---|
| name | also the folder of its results, `runs/<name>/` |
| command | any shell command. It starts in `common/` of the synced code |
| runs on | a server; empty means the default one, whichever that is when it is queued |
| needs | other items that must finish first |
| minutes, GB | your estimate; the queue uses the minutes for the start times |
| timeout | running time after which it is ended |
| file that proves success | optional. A file in `$OUT` that the program writes last. If given, it decides; otherwise exit code 0 does |

The command can use:

| variable | meaning |
|---|---|
| `$OUT` | the folder for the results of this attempt. **Write everything there** |
| `$RUNS` | results of all items on that server: `$RUNS/base_s1/model.pt` |
| `$CODE` | the synced code; `$CODE/common/repos/NAME` is a copied repository |
| `$NAME`, `$LAB_DIR` | the item's name; the lab's folder on that server |
| `$SMOKE` | `1` in a smoke test |
| `$CUDA_VISIBLE_DEVICES` | set if the connection names GPUs |

A first item that works on any computer:
```bash
lab.py add-item hello 'echo "{\"answer\": 42}" > $OUT/results.json' est_min=1 doc="Writes one number."
lab.py enqueue hello
```

**Smoke tests.** Add one to every new kind of run: *Smoke tests → Add*, or `lab.py add-smoke NAME command="short version"`. Queue it together with the item (*Queue* at the task does).
The item waits for it, and does not start if it failed, until you override that. If `smoke_rules` in `lab.json` can shorten your commands, the short version writes itself.

**Files the lab knows** (all optional, in `$OUT`):

| file | use |
|---|---|
| `results.json` | numbers; read by `tests/value_check.py` and `tests/compare.py` |
| `samples.csv` | one row per test case, with a column `unit`; read by `tests/compare.py` |
| `progress.jsonl` | one line of JSON per step; `lab.py watch` warns when a number in it is no longer finite |

The lab writes `cmd.sh`, `stdout.log`, `STARTED`, `exit_code` and `DONE` there. *Copy for a terminal* gives a command to run by hand; it writes to `runs/.by_hand/`, so it cannot spoil recorded results.

## An auto-test
A test is any command that prints for humans and writes one JSON file to `$LAB_RESULT`. It may report several results at once.

1. In the task: *Add to this task → Add an auto-test*. Give an id and choose the hypothesis it belongs to.
2. Write its command. If you have no script yet, use *Create a new script from the template* above the fields: it copies `common/templates/my_test.py` to `common/tests/` and fills in the fields.
3. Open that script in your editor, fill in the two marked places and delete the line that stops it. Until then the test shows NO RESULT.
4. Press *Run* under *Auto-tests and their commands*.

Tests and figures run on the computer of the website, in `common/`. They can use `$RUNS` (pulled results), `$TASK` (the task's folder) and `$PROJECT` (your project's folder).
They use the `python3` that started the website: if they need NumPy, start `lab.py serve` from an environment that has it.

**These exist already**, and need no packages:
```bash
# B minus A, paired by test case, with an interval; the k-th run of each belongs together (same seed)
python3 tests/compare.py "my_id | B is more accurate | A_s1,A_s2 | B_s1,B_s2 | > 0 | metric=correct | unit=pp | scale=100"
# equal within 2 points; not worse than 1 point:  "= 2"   "> -1"        about the method, not two models: add "| over=runs"
# a number in a JSON file against a limit
python3 tests/value_check.py "fast | One step takes less than 20 ms | bench_s1 | step_ms | < 20 | unit=ms"
```
`--help` explains the options. Your own script reports with `Report` from `tests/labtest.py`. Each result has:

| key | meaning |
|---|---|
| `verdict` | `pass`, `fail` or `inconclusive`, against the `criterion` that you state in words |
| `value`, `unit`, `ci`, `p` | the number and its uncertainty |
| `finished` | `false` while more data is expected: shown as preliminary |
| `biased` | `true` when the number should not be trusted yet: say why in `note` |
| `type` | `value`, `difference`, `equivalence` or `binary` |

A test never sets the verdict of the hypothesis. You decide, and write the reason next to it.

## A figure, table or video
- **You already have the file:** *Add a figure, table or video*, give its path (`*` works). Paths start in the task's folder; `$PROJECT/…` and `$RUNS/…` work. Folders of
  the project have to be listed under `serve` in `lab.json`.
- **A script makes it:** give its command as well, or use *Create a new script from the template*, which copies `common/templates/my_figure.py` to `common/analysis/` and fills in the fields.
  *Update* runs it. With *Redraw figures after a pull* it follows new results by itself.
- **The server makes it:** give the path under the server's `runs/` as *pull*, and it is only copied.

## Documentation of items, tests and figures
Every queue item, test, figure, table and video has a *Documentation* button. A dashed *Write documentation* button means that nobody has described the thing yet.

| for | sections |
|---|---|
| queue item | *What it takes* (inputs, sizes, seed), *What it does*, *What it writes*, *How to read it* |
| test | *What it reads* (which files of which queue items), *What it does*, *What it writes*, *How to read it* |
| figure, table, video | *What it shows* (panel by panel), *Where the data comes from*, *How to read it* |

Say what PASS, FAIL and a surprising number would mean, and what the thing cannot tell. Give no results: they belong in the README.
You can write it when you add something or later. Agents must write it when they add something. Terminal:
```bash
lab.py set-doc item base_s1 @text.md
lab.py set-doc test exact @text.md task=P2.T10
lab.py do set_doc kind=artifact id="Title of the figure" task=P2.T7 text=@text.md
```
Every figure, table and video shows the queue items it uses. Those named in its command or paths are found by themselves; list others under *Queue items it uses*
(`items="base_s* big_s1"` with `set-artifact`). The texts are plain files: `queue/docs/<item>.md`, and `docs/tests/` and `docs/artifacts/` in the task's folder.

## Text
`.md` files are edited in your editor. The page re-reads them every minute, or at once with *Re-read files*. Another write-up for a task: set its *Write-up file* field.
`SPEC.md`, `NOTES.md` (your thoughts on the proposal), `NOTES_FOR_AGENTS.md`, `TASK_NOTES.md` and everything marked *human only* belongs to you; agents cannot change it.

## Notes and agent messages
*Notes* are for yourself: agents are not told about them and do not answer them. (They are not secret: the files are in this folder.)

*Notes for agents* are a concern, question or wish. They reach the agent 3 minutes after your last change of that note, if it runs `lab.py watch`; the remaining time stands under the note, with *Send now*
(this note only) and *Wait 3 min longer*. *Remove* deletes the note at once (*Undo* stands at the message for 15 seconds). Agents answer under it, in *Agent messages*, or tell you a short status there.
*Dismiss* removes a message. The number at the top of the page counts all of them; press it to see where each one is.

## Editing while agents work
While one of your editors is open, agents cannot change that field; they can go on with everything else. An open editor of a queue item's command also
keeps agents from starting that item. After you save, agents must read your change before they can write in that proposal (or the queue) again.
*Keep agents out* stops all their changes in the whole proposal or queue, for example while you reorder the queue.

Do not edit `proposal.json`, `task.json`, `items.json` or `servers.json` directly. The page would mark them as changed behind the API's back, and ask you to accept or revert.

## Your own check of running jobs
`lab.py watch` looks at running items every 10 minutes. To add what matters in your project, write `common/health.py`:
```python
def check(name, health):
    """health: {"quiet_s": seconds since it last wrote, "errors": lines of the log, "progress": last rows of progress.jsonl}"""
    rows = health["progress"]
    if rows and rows[-1].get("loss", 0) > 100:
        return [("loss", f"the loss is {rows[-1]['loss']:.0f}")]   # a short id, reported once per run, and the text
    return []
```
