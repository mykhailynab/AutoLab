# Changelog

Changes of the lab's software, newest first. *To do* says what a lab in use needs besides the new files: restart the website and `lab.py watch`, always.

## 25 Dec 2026

### Fixed
- **`lab.py init` made a repository that could not be connected to AutoLab's.** It now uses SHA-256 commit ids, as AutoLab's repository does; git 2.29 or newer is needed. *To do:* a copied lab whose repository is SHA-1 has to be
  converted before it is connected, see [Updating](README.md#updating).
- **Send now sent every waiting note.** It now sends only the note it stands under. Other notes keep their own countdown, also one put off with *Wait 3 min longer*, and a note edited after *Send now* waits again.
  (`send_notes` in `autolab/api.py`, `notify` in `autolab/store.py`, `fillSend` in `autolab/app.js`.) *To do:* a note sent in the moment of the update waits for its countdown once more.
- **`lab.py watch` crashed once a run had finished.**
- **Server settings showed the old values after Save.** Forms you have not typed in now also follow changes made elsewhere.
- **`value_check.py` and `compare.py` could not read result names that contain a dot.**
- **Total memory was wrong** where a container's limit exceeds the machine's memory.
- **A killed run was reported as CRASHED.** It is now `KILLED`, or `KILLED, OUT OF MEMORY` if the kernel reports that.
- **`lab.py first` failed if the queue had moved** in the meantime.
- `set_test` with an unknown hypothesis is refused with a message.

### Added
- **A search field for all queue items**, above the queue's tabs: running, waiting, backlog and finished ones on every server, by name, number, task, server or note. Before, only *Finished* had one.
- **Auto-start respects *Expected RAM*.** An item waits until its estimate fits next to the running ones, and everything behind it waits too. *Run* starts it anyway. *To do:* check for estimates that are far too high.
- **Runs are the first to be killed when memory runs out** (Linux), before the website, the queue runner or your session.
- **Labs are cloned and updated with git**, see [Updating](README.md#updating). *To do:* connect a copied lab once, as described there.

*To do for the changes to the queue:* `lab.py sync` for each SSH server.

## 24 Dec 2026
- First version: proposals, tasks, hypotheses, auto-tests and figures; a queue per server, over SSH or on this computer; website and command line; `lab.py selftest`.
