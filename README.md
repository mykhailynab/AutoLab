# AutoLab

A small lab for research with experiments: a website and a command line, in which people and coding agents work on the same proposals, hypotheses,
runs, tests and figures. Experiments run on this computer, on any number of servers over SSH, or on both.

- **Proposals** hold a spec that only humans write. **Tasks** hold hypotheses, auto-tests, figures and the runs behind them.
- **A queue per server** starts runs one after another, survives disconnects, keeps every attempt, and records the exact code of each run.
- **Agents play by rules** that the software enforces: they cannot overwrite what a human is editing, must read human changes before they write, must document what
  they add, and cannot add servers.
- No installation and no dependencies: Python 3.9 and git here, Python 3.8 and `tar` on a server.

## Start
Clone it into your project under any name (here `lab`). In the project's folder:
```bash
git clone -o upstream git@github.com:mykhailynab/AutoLab.git lab
git -C lab remote set-url --push upstream no_push   # so that your experiments are never pushed to AutoLab
echo "lab/" >> .gitignore                           # if your project is a git repository
python3 lab/lab.py selftest                         # optional, a minute: tries everything in a temporary copy
python3 lab/lab.py serve                            # website: http://localhost:8765
```
Without a clone, copy the folder (without `.git`) and run `python3 lab/lab.py init`, which gives the lab a repository of its own. Updates are then more work, see [Updating](#updating).

On the page:
1. **Set up a server.** Choose *Add a server (ssh)*, or *Run experiments on this computer*. You can have both, and several servers. See [docs/SERVERS.md](docs/SERVERS.md).
2. **New proposal.** *Design*: is this design good? *Discovery*: what causes this problem? Write its spec.
3. **New task**, by hand or by an agent. *Copy instructions for the agent* gives a text to paste into Claude Code or another coding agent.
4. Turn on **Auto-start** in the queue.

Tell your agent about the lab: add this line to the `CLAUDE.md` (or `AGENTS.md`) of your project.
```
Experiments live in lab/. Before working there, read lab/CLAUDE.md.
```
Then fill in what only you know: the standard evaluation in [MEASURING.md](MEASURING.md), and the section "This project" in [PROCEDURE.md](PROCEDURE.md).

## Read next
| file | for |
|---|---|
| [PROCEDURE.md](PROCEDURE.md) | everyone: rules, the life of a task, writing, the queue |
| [MEASURING.md](MEASURING.md) | everyone: how results are measured |
| [docs/HOWTO.md](docs/HOWTO.md) | adding tasks, runs, tests and figures by hand |
| [docs/SERVERS.md](docs/SERVERS.md) | connections, the host of a container, GPUs, safety |
| [docs/DESIGN.md](docs/DESIGN.md) | whoever changes the lab itself |
| [CLAUDE.md](CLAUDE.md) | agents: where to begin |
| [CHANGELOG.md](CHANGELOG.md) | whoever updates a lab: what changed, and what to do |

## Folders
```
lab.py                      website and command line (lab.py --help)
lab.json                    settings of this project (optional, see below)
servers.json                your connections (made by the website, not in git)
proposals/<name>/           SPEC.md  NOTES.md  ABSTRACT.md  PROGRESS.md  GAPS.md  IMPLEMENTATION.md  LOG.md  proposal.json
    tasks/T01_<name>/       README.md  ABSTRACT.md  TASK_NOTES.md  task.json  test_results.json  figures and tables
queue/items.json            every run, defined once
runs/<item>/                results (not in git)
common/  methods/           the code that runs execute
         tests/  analysis/  auto-tests; scripts that draw figures
         templates/         starting points for both
         repos/             copies of your project's repositories that agents may change
autolab/                    the software of the lab
state/                      locks, history of changes, cache, the local queue (not in git)
```

## Settings
`lab.json`, written by hand; every key is optional.
```json
{
  "title": "Optimiser study",
  "project": "..",
  "port": 8765,
  "serve": ["plots", "docs"],
  "smoke_rules": [["--steps \\d+", "--steps 2"], ["--envs \\d+", "--envs 64"]],
  "pull_exclude": ["*.pt", "checkpoints", "*.log"]
}
```
| key | meaning |
|---|---|
| `title` | heading of the page |
| `project` | the project's folder, seen from the lab's folder; `$PROJECT` in tests and figures |
| `port` | of the website |
| `serve` | folders of the project whose files the page may show, from the project's folder |
| `smoke_rules` | replacements (regular expressions) that turn a command into its short smoke test |
| `pull_exclude` | files that stay on the server when results are pulled. Your list replaces the default: checkpoints, logs, videos |

## Git
The lab has a repository of its own, inside your project's or next to it. The website and `lab.py` commit to it by themselves, and every run gets its code from it. They never push.
`.gitignore` here leaves out results, media, checkpoints, keys and connections.

- `upstream` is AutoLab itself: you only fetch from it. Pushing there is switched off, because it would publish your experiments.
- To back up a lab or share it, give it a private repository of its own: `git remote add origin <url of that repository>`, then `git push -u origin main`. Create it empty and with SHA-256, as the lab's own.
- Do not use the folder in which you develop AutoLab as a lab: your experiments would get into its history. `lab.py selftest` is safe there.

## Updating
In the lab's folder, best when nothing is running:
```bash
git status                    # commit what is open
git fetch upstream
git merge upstream/main       # keeps your own text; a conflict is likely only where both changed the same lines
python3 lab.py selftest
```
Then restart the website and `lab.py watch`, and follow the *To do* notes in [CHANGELOG.md](CHANGELOG.md).

**A lab that was copied, not cloned**, is connected once. AutoLab's repository uses SHA-256 commit ids, and git cannot merge between SHA-1 and SHA-256. If `git rev-parse --show-object-format` prints `sha1` in the lab
(repositories made by `lab.py init` up to 25 Dec 2026, or by a plain `git init`), convert the lab's repository first, with `git fast-export` into a new one made by `git init --object-format=sha256`.

Then copy the new `lab.py`, `CHANGELOG.md`, `autolab/`, `docs/` and `common/tests/{labtest,compare,value_check}.py` into it and commit. If you changed any of these
files, merge your changes by hand. The last command only joins the histories and leaves your files as they are, so whatever you did not copy will not come with later updates either.
```bash
git remote add upstream git@github.com:mykhailynab/AutoLab.git
git remote set-url --push upstream no_push
git fetch upstream
git merge -s ours --allow-unrelated-histories upstream/main
```

## Several projects
Each project gets its own clone. Several labs can use one server: give each connection its own folder there, and mind that their queues do not know about each other.
To start a new lab from a used one instead, copy it and leave out `.git`, `.ssh`, `servers.json`, `lab.json`, `proposals`, `queue`, `runs`, `state` and what you added in `common/`.
