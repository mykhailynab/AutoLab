# How the lab is built

For whoever changes `autolab/`. After a change: `lab.py selftest`, look at the page in light and dark, and add it to [CHANGELOG.md](../CHANGELOG.md).

## Principles
1. **Humans decide, agents work, both see the same.** One API (`api.py`) serves the website and the command line. The rules live there, not in the page.
2. **Never lose a human's work.** An open editor locks its field; the page never redraws over a draft, a selection or a scroll position; agents read human changes before they write.
3. **Never lose a result.** Every attempt has a folder of its own. Nothing is deleted on a server or in `runs/`; deleted tasks go to `state/trash`.
4. **Honest states.** A failure has a reason. Preliminary, outdated and biased results are marked. A lost connection shows the age of what is shown.
5. **Plain files.** JSON and Markdown, readable and in git. No database, no packages, no build step.
6. **A run is defined by a commit.** Code reaches a server only as a commit, and a run keeps its version.
7. **One attempt, then say so.** No silent retry loops; polling is once a minute.

## Parts
| file | what |
|---|---|
| `store.py` | files, locks, the change log, connections, git, notes for agents |
| `api.py` | every action (`@action`), the rules, the state that the page shows |
| `remote.py` | talking to servers: requests, code, results |
| `labq.py` | the queue runner. One file, standard library, Python 3.8, Linux and macOS. It must not import anything of the lab |
| `ops.py` | long operations, which can be cancelled |
| `server.py` | the website's server, polling, automatic pulls |
| `cli.py`, `watch.py` | the command line; what wakes an agent |
| `updates.py` | "updates" at the top of the page |
| `app.js`, `md.js`, `style.css` | the page, without a framework |
| `media.py`, `tunnel.py` | video helpers; reaching a container's website from its host |
| `selftest.py` | everything in a temporary copy, with a local server and a pretended SSH one |

## Queue and servers
- A server's queue lives on that server (`queue/queue.json`), so it goes on without a connection. The lab keeps the definitions (`queue/items.json`) and the last known state (`state/cache/`).
- Requests are small JSON objects to `labq.handle`. Over SSH: `labq.py ctl DIR` reads one from its input. Local: a file in `inbox/`, answered in `outbox/`. A request nobody takes within 20 s is withdrawn, so it cannot act later.
- Paths in the queue are relative to `runs/`, because a folder may have other names inside and outside a container.
- `flock` does not reach from a container to its host. Where it matters (`state/lock.owner`, the runner's heartbeat) a file that only one machine can create, or watch, does the job.
- The runner watches its own file and restarts itself when a new version is synced; jobs have their own session and survive.
- Attempt numbers are unique across servers: the lab sends the smallest free one with each item.
- An item belongs to the server where it is queued or runs; changing the default moves nothing that waits, unless asked.

## Agents and humans
- Whoever calls is `human` (the website) or an agent's name (the command line). Human-only: specs, notes, connections, edit mode, accepting files that were changed outside.
- Scopes are a proposal (`P2`) or `queue`. A lock holds a scope or one field (`P2.T3/H1/text`); locks expire after 30 idle minutes.
- `state/hashes.json` knows each managed file. One changed by hand is reported, and blocks agents in its scope until a human accepts or reverts it.
- This is a guard against accidents, not against malice: an agent with a shell can write any file.

## The page
- State comes as one object from `/api/state`; `render()` draws cards and replaces only those whose input changed. Times that tick are written in place (`LIVE`).
- Buttons say what they do in words, show that they are busy, and end with a message. Whatever cannot be undone asks first.
- Edit buttons stand next to what they edit, and the text turns into a text box of the same size.
- Long lists scroll inside their card. No horizontal scrolling at 1000 px. Light and dark, keyboard and screen reader labels.
- Every number has a unit; every abbreviation in a button has a title that explains it.
- A new field of an action also belongs in `write_targets` (`api.py`) and `targetOf` (`app.js`), so that open editors protect it.
