# Servers

A *server* is a place where queue items run. Each has its own queue, code and results. Open *Servers* at the top right of the website. Only humans add, change and remove connections; agents use them.

| type | what it is | how the lab reaches it |
|---|---|---|
| **ssh** | any Linux machine: workstation, cloud machine, container with sshd | `ssh`, without a password |
| **local** | the computer that holds this folder, also when the lab itself runs in a container | through files in this folder; a small *runner* does the work |

You can have any number of them. The first becomes the **default**, where items run that name no server. To run everything on one machine, press *Run everything here* at it:
it becomes the default, and all that waits, failed or is in the backlog moves there. Finished results stay where they are.

## A server over SSH
1. Make sure this works in a terminal without asking anything: `ssh me@host true`. If not: `ssh-keygen -t ed25519`, then `ssh-copy-id me@host`, then connect once and accept the host's fingerprint after comparing it.
2. *Servers → Add a server (ssh)*. Give a short name, the address and a folder there. Press *Add and connect*: the lab checks the machine, copies one Python file (`labq.py`) and starts the queue runner.
3. Turn on *Auto-start* in its queue.

The server needs Python 3.8, `bash` and GNU `tar`; no root rights, no git, no open port. Everything stays in the one folder:
```
~/autolab/  labq.py     the queue runner
            queue/      its state and log
            code/       one folder per synced version, `current` is the newest
            runs/       results; .attempts/NAME/a1, a2, … and NAME, a link to the newest complete one
```

| field | meaning |
|---|---|
| Address | `me@host`, or a name from `~/.ssh/config`. Put jump hosts, proxies and unusual options there |
| Port, Key file | optional. A relative path starts in the lab's folder, for example `.ssh/id_ed25519` |
| Setup commands | shell lines before every item: `source ~/venv/bin/activate`, `module load cuda`, `export DATA=/data`. If the last one fails, the item fails |
| GPUs | `0` or `0,1`: sets `CUDA_VISIBLE_DEVICES`. The status shows only these |
| Items at the same time | how many Auto-start runs side by side. All of them see all GPUs named above. Fewer run if their *Expected RAM* does not fit |
| Size limit | of the lab's folder. Only a warning, at 90 % |
| Send the newest code … | off: you decide with *Sync code* which version new runs get. On: every queueing syncs first |
| Rules and remarks | read by agents: "shared machine, no runs over 12 hours" |

**One run per GPU on a machine with several:** add one connection per GPU, each with its own folder (`~/autolab_gpu0`, `~/autolab_gpu1`) and its GPU number. Each is a queue of its own.

**The lab in a container, keys outside.** The container needs a key and `known_hosts`. Put them into `.ssh/` in the lab's folder and give the key's path in *Key file*;
`.ssh/known_hosts` is used if it is there. Better make a new key for this purpose than copy your own. `.ssh/` is not in git and the website does not show it, but agents in the container can read it.

**After a restart of the server** press *Set up and start the runner*. Runs that were going count as LOST. On machines that end your programs at logout, run once `loginctl enable-linger $USER`.

**Clusters with a scheduler (Slurm and others)** are not supported: the runner starts jobs itself. Use it only on a machine you may use directly.

## This computer
*Servers → Run experiments on this computer*. If the lab runs directly on the computer, the runner starts by itself, and *Start the runner* brings it back after a restart.
Results go straight to `runs/`; nothing has to be pulled.

**If the lab runs in a container**, it cannot start programs on its host, and that is good. You start the runner yourself. On the host, in the project's folder:
```bash
python3 lab/lab.py runner local
```
Leave it open; Ctrl+C ends it, and jobs that run go on. The page shows the same command and whether the runner answers. The container and the host must see the same folder (a mounted volume); names and paths may differ.

> **What this means for safety.** The runner carries out what stands in this folder. While it runs, everyone who can write here, agents in the container included, can run any command on the host, as you.
> The container no longer protects the host. Start the runner only if you accept that, end it when you do not need it, or let it run under a separate user account with few rights.
> The alternative is *Start it inside this container instead*: jobs then stay in the container, with its programs and limits.

Do not start two runners for one folder; the second refuses. If a container or computer is gone for good while its jobs were running, start the new runner with `--take-over`: those jobs then count as LOST.

The runner works on Linux and macOS. On Windows use WSL.

## Moving work
- **An item:** *Move to NAME* in its details, `lab.py move NAME Q12 Q13`, or the field *Runs on*. A running item has to be cancelled first.
- **Results that other items need** (a checkpoint, say): *Copy results to NAME*, or `lab.py copy-results Q12 NAME`. They pass through this computer. Large files are included.
- **Repeats** on another server become further attempts of the same item. Attempt numbers are unique across servers. Tests read the newest complete one that is here; *Use for tests* chooses another.

## Which code a run uses
*Sync code* commits the lab and each repository in `common/repos/`, and sends exactly those commits. A run keeps the folder it started with, whatever is synced later. Its attempt shows the version.
Not sent: files that `.gitignore` names and files above 5 MB (the sync lists those). Put data on the server by hand and name its place in the setup commands.
Every version is a small folder; delete old ones in `code/` when nothing runs that uses them.

## What the lab may do on a server
Every action goes through your account there. An agent that may queue items can run any command as you on that server. Use an account, container or machine in which that is acceptable; the field *GPUs* and
the folder are conventions, not walls. To take the ability away: *Remove* the connection, or withdraw the key on the server.

The website itself listens only on this computer (127.0.0.1) and refuses requests from other sites.

## When something does not work
| message | what to do |
|---|---|
| Permission denied | the server does not know your key: `ssh-copy-id` |
| Host key verification failed | connect once in a terminal, compare the fingerprint, accept it |
| nothing is set up there yet | *Set up and start the runner* |
| its runner is not running | start it, see *This computer* |
| not reached | *Test* shows the full message, and the command to try in a terminal |
| FAILED: CRASHED at once, "setup commands failed" in the log | try the setup commands in a terminal on the server |
| an item waits and nothing runs | is *Auto-start* on? The item says what it waits for |

The runner's own log is `queue/daemon.log` in the lab's folder on the server, or `state/servers/NAME/queue/daemon.log` for this computer.
