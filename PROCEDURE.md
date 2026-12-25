# Procedure

For everyone who works here, humans and agents. Measuring rules: [MEASURING.md](MEASURING.md). Adding tests, figures and runs: [docs/HOWTO.md](docs/HOWTO.md).
Folders: [README.md](README.md). `lab.py` is short for `python3 <the lab's folder>/lab.py`.

## 0. This project
*Fill this in; agents read it first.*
- **Question of the project:** …
- **Original code, never edited by agents:** …
- **Limits of this computer:** for example, no GPU; nothing above 4 threads or longer than a minute.
- **Limits of each server:** in the field *Rules and remarks* of its connection (`lab.py servers` shows them).

## 1. Hard rules
1. **Stay in your place on a server.** Use only the GPUs, the folder and the size that its connection names. Touch nothing else there, and never restart the machine or its container: that ends the queue.
2. **Never edit the project's original code.** Change behaviour with code in `common/methods/`, or in the copies in `common/repos/`. Only successful ideas move to the originals, and a human moves them.
3. **Agents change tasks, hypotheses, tests, figures and the queue only through the API** (`lab.py`), never by editing `*.json`. Each parallel agent has its own name: `LAB_AGENT=<name>`.
4. **Human fields are off limits for agents:** `SPEC.md`, `NOTES.md`, `TASK_NOTES.md`, notes on hypotheses, connections to servers. *Notes* are what humans write for themselves: do not act on them
   or answer them. *Notes for agents* (`NOTES_FOR_AGENTS.md`, the sections of that name in `TASK_NOTES.md`, and `agent_notes` in `queue/notes.json`) are written for you.
5. **Jobs run through the queue**, also on this computer. Then they are recorded, can be repeated, and never surprise anyone.
6. Nothing is deleted without looking at it, and without asking when somebody else made it. Keys, passwords and `servers.json` are never copied, printed or committed.

## 2. Words
- **Design proposal:** starts from a design and asks whether it is good. **Discovery proposal:** starts from a problem and looks for causes.
- **Task:** one question or one building step, with hypotheses. `P2.T3`.
- **Queue item:** one run, with one command, one server and one results folder. `Q12`. It can serve several tasks. Each time it runs is an **attempt**; all attempts are kept.
- **Hypothesis:** a statement that a result can contradict. Its **tests** say pass, fail or inconclusive; a person or an agent sets the **verdict** and gives the reason.
- **Server:** a place where items run, with a queue of its own. This computer can be one.

Task states: NOT IMPLEMENTED → BACKLOG or IN QUEUE → IN PROGRESS → DONE, NOT ANALYSED → DONE. Problems read `FAILED: <reason>`:

| reason | meaning |
|---|---|
| CRASHED | the command ended with an error. Read the log |
| NO RESULT | it ended without an error, but without the file that proves success |
| KILLED, OUT OF MEMORY | the kernel ended it for lack of memory. Raise its *Expected RAM*, or run fewer items side by side |
| KILLED | something ended it at once (SIGKILL), and the kernel reports no lack of memory |
| TIMEOUT | it ran longer than its timeout |
| LOST | it vanished without an exit code: the machine restarted, or something killed it |

## 3. The life of a task
1. **Read** the proposal's spec, PROGRESS and GAPS. `lab.py read P2` shows what others changed; the API refuses your writes until you have.
   *Notes for agents* are often concerns: fix what they are about, and answer each one under the note with `lab.py message P2.T10 "..."`: one short message per concern, the answer first.
   Use it for a short status too, only when it matters. Remove your message once it no longer holds (`dismiss_message`).
2. **Write the hypotheses and their tests before the results exist.** State the criterion, seeds and baseline in the test.
3. **Implement** in `common/methods/` or in the repository copies. Check locally what can be checked cheaply.
4. **Sync** (`lab.py sync`). It commits and sends that commit; every run records the code it used.
5. **Smoke test** each new kind of run (`lab.py add-smoke Q12`): a tiny version, a few minutes at most. Check that the change has its intended effect, not only that nothing crashes.
6. **Document** every queue item, test and figure when you add it (`doc=@text.md`; sections in [docs/HOWTO.md](docs/HOWTO.md)): what it takes, does and writes, and how to read it.
   When you change its command, update the text.
7. **Queue** the runs with honest estimates of minutes and memory. Prefer many short runs to one long one. Screen with one seed; confirm what you want to claim with more.
8. **Pull**. Tests follow by themselves, figures if you set them to. Look at every figure before you link it.
9. **Decide the verdicts** with a reason. A test and a verdict may differ; the reason then says why.
10. **Write up** (section 5), then `lab.py set-task P2.T3 analysed true`.

A run whose code turned out to be wrong is marked *needs rerun* (`lab.py mark-rerun Q12 true`); its earlier results stay.

## 4. Measuring success
Everything that is compared is measured in the same way, described once in [MEASURING.md](MEASURING.md). In short: one main metric fixed beforehand, held-out test cases, every case counted once,
paired comparisons with an interval, and more than one training seed for a claim about a method.

## 5. Writing
| file | holds |
|---|---|
| task `README.md` | question, setup, results, why to trust them, what is not tested |
| task `ABSTRACT.md` | the answer in 2 to 4 sentences |
| `PROGRESS.md` | findings per task and what comes next |
| `GAPS.md` | what could still overturn a conclusion, most important first, and what would settle it |
| `ABSTRACT.md` | the whole proposal in at most 250 words, with its main figures |
| `IMPLEMENTATION.md` | how to move the successful parts into the original code |
| `LOG.md` | what was done when, mistakes included |

- **Plain language.** One idea per sentence, short words, units on every number, terms explained once.
- **Critical.** Give the effect with its uncertainty, the number of seeds, and what was not tested. A failed idea is a result: write it up as carefully as a success.
- **Current state only.** History goes to `LOG.md`. When a result changes, rewrite every sentence that depended on it, then search for words like "queued" and "running" that are no longer true.
- **Figures** state their message in the title and name axes and units. One arm has the same colour in every figure.
- **Commands** live in the queue items, tests and figures, not in the text.

## 6. Servers and the queue
- `lab.py servers` shows the connections, their rules, load and disk; `lab.py status` asks them now. An item runs on the default server unless it names one (`server=NAME`).
- **Agents use connections but never make them.** If you need one, say what for. If one is down, try once and tell the user.
- **Queue order:** as much information as possible, as early as possible. Short, decisive runs come first and very long ones near the end, because early results may make them unnecessary.
  Before a long run starts, check whether it is still needed. `lab.py first Q14 Q12` moves items to the front.
- **Comparisons stay on one kind of machine** when speed or numerics matter. Runs that measure time run alone.
- An item can only need results that are on its own server. `lab.py copy-results Q12 SERVER` brings them there, checkpoints included.
- Auto-start starts the next items by itself. An item whose *Expected RAM* does not fit next to the running ones waits, and those behind it too; without an estimate nothing is checked. GPU memory is never checked. Stopping an item keeps its memory; cancelling ends it. Both keep results.
- When a Linux machine runs out of memory, runs are the first programs it ends, before the website or somebody's session.
- When a server's folder nears its size limit, tell the user early what could go. Do not delete by yourself.

## 7. Watching
While anything runs or waits, an agent keeps `lab.py watch` running in the background (in Claude Code: a background Bash command). It ends, and so wakes the agent, when
- items have finished (short ones are collected, a failure is reported at once),
- a run looks wrong: silent for 20 minutes, errors in its log, a number that is no longer finite,
- a server is lost or its folder nearly full, or
- a human wrote a note for agents or changed something.

**Start it again first, then analyse.** Otherwise nobody listens while you think. For something that takes a few minutes, wait for it directly instead.
