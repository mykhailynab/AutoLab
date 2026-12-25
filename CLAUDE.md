# For agents

This folder is a lab: humans and agents share its proposals, hypotheses, tests, figures and queue. `lab.py` is short for `python3 <this folder>/lab.py`.

1. Read [PROCEDURE.md](PROCEDURE.md) and [MEASURING.md](MEASURING.md) in full, then the proposal you work on: `SPEC.md`, `NOTES_FOR_AGENTS.md`, `PROGRESS.md`, `GAPS.md`.
2. Look around: `lab.py list`, `lab.py show P1.T1`, `lab.py show queue`, `lab.py servers` (its remarks are rules), `lab.py --help`, `lab.py actions`.
3. Change tasks, hypotheses, tests, figures and the queue **only** with `lab.py`. Never edit `*.json` in `proposals/`, `queue/` or `servers.json`, nor a file that only humans write.
4. While anything runs or waits, keep `lab.py watch` going as a background task. It ends when something needs you. Start it again **first**, then deal with what it said.
5. Parallel agents each set their own name: `LAB_AGENT=<name>`.

If a write is refused, the message says why and what to do. Do not work around it.
To change the lab's own software (`autolab/`), read [docs/DESIGN.md](docs/DESIGN.md) and run `lab.py selftest` afterwards.
