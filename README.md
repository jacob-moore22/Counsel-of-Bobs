# Counsel of Bobs

> **This branch has two versions.** The new one is written in Rust and lives in [`rust/`](rust/): projects with their own memory, planned and reviewed jobs, shared skills and live activity, for your own models, Claude Code and Codex. **[Install and run it](rust/README.md#install)** · [How to use it](rust/docs/USING.md) · [Move over from Python](rust/docs/USING.md#coming-from-the-python-version)
>
> The rest of this page, and everything in [`docs/`](docs/), is about the Python version. Only that one can lend models to friends, use Antigravity, APIs that need a key and other command-line agents, and has job packs (the Rust version has skills instead). The two keep their settings apart and can both stay installed. Don't let both work in the same folder.

A board in your terminal for a team of AI agents, on your own computer. You add the agents you want as **cards**: a local model, Claude Code, Codex, Antigravity, an API, or any other command-line agent. One card leads: you tell it what you want, and it plans the job, hands out the steps and has the result checked.

Friends who run their own copy can lend each other their local models over Tailscale. Those machines show up as one **Remote** card. Subscriptions and accounts are never shared.

It starts with no cards and knows nothing about your work. What it knows about a kind of job comes from **job packs**, and you can write your own.

```
 AI AGENTS  ·  my-pc                                                    ● watcher on   9:41 PM
 JOBS      Lighthouse draft RUNNING  2/5 steps  6m in
 SYSTEM    CPU 12%  ·  RAM 9.1/32G  ·  GPU 97%  ·  Bob's model up  ·  sharing: on, nobody using it
 NEEDS YOU ✓ nothing
 ┌─ 1 EVERYONE ──────────────────┐ ┌─ CHAT // EVERYONE ─────────────────────────────────────┐
 │ Bob leads: ask here           │ │ 9:35 PM  You: write chapters 3 to 5 from the outline   │
 └───────────────────────────────┘ │ 9:35 PM  Bob: I'll use the book pack and write them at │
 ┌─ 2 BOB [RUNNING] 2/5 ─────────┐ │   the same time. Started 1223-chapters-3-to-5: 4 steps │
 │ Chapter 3 · running: wc -w .. │ │                                                        │
 └───────────────────────────────┘ │                                                        │
 ┌─ 3 REMOTE [RUNNING] 3/5 ──────┐ │                                                        │
 │ ● sam  busy  qwen-35b  41 t/s │ │                                                        │
 └───────────────────────────────┘ └────────────────────────────────────────────────────────┘
```

**Where it stands (December 2026):** new. The tests cover whole jobs, two people lending each other models, and a machine dropping out mid-job, all with pretend models. A small real model has planned and finished a job. Signed-in Claude Code, Codex and Antigravity cards, and two real computers over Tailscale, still need a first real run, so expect some rough edges there.

## Set it up

You need Linux with systemd, Python 3.10 or newer, and bubblewrap (the sandbox). Nothing else has to be installed for the board itself.

```
git clone https://github.com/wortheydaniel/Counsel-of-Bobs.git
cd Counsel-of-Bobs
bash install.sh
agents
```

Then press **a** to add your first card. It asks what the card runs on, tests it and puts it on the board.

`agents doctor` checks the whole setup and says how to fix what's missing. If you already have a command called `agents`, the installer stops and changes nothing; use `bash install.sh --name board` to run this copy next to it.

What each kind of card needs:

| Card runs on | Needs |
|---|---|
| A local model | LM Studio, Ollama, llama.cpp or vLLM running, with a model that can call tools, loaded with 16K context or more |
| Claude Code | `claude` installed and signed in |
| Codex | `codex` installed and signed in |
| Antigravity | `agy` installed and signed in |
| An API such as OpenRouter | a key (it's asked for, and kept outside this folder) |
| Another command-line agent | the command that runs it |

## Use it

Pick a card with the arrow keys and press Enter to write to it.

- **To the lead, or to everyone:** ask for work or ask a question. The lead answers, or starts a job and tells you which pack it chose.
- **To another card:** it answers you itself. If it's stuck on a step, your message is the answer it was waiting for.
- `/jobs` lists the jobs and `/stop <job>` stops one.

| Key | What it does |
|---|---|
| Up/Down, 1-9 | pick a card |
| Enter | write a message |
| a | add a card |
| PgUp/PgDn, Home/End, wheel | scroll the chat |
| c | clear the chat (it's archived first) |
| v | full-screen chat in a narrow window |
| q | quit; the team keeps working |

Everything also works from the shell. `agents help` lists the commands.

## How a job runs

1. The lead turns your message into steps, each for a **role**: worker, researcher or lead.
2. Each step goes to a free card with that role. The lowest priority number goes first, so cheap local models get the work before paid ones, and a card that runs out of usage is replaced by the next.
3. Steps that don't depend on each other run at the same time, on your cards and on friends' machines.
4. A **reviewer** card that didn't do the work checks it, with one round of fixes. If no other card can check it, the result says so.
5. The files are in `data/jobs/<job>/work`, or in the project's folder.

Every prompt is saved as `sent.md` in the job's folder, with the model and settings next to it, so you can see exactly what was sent and run it again. The same prompt won't give the same words twice.

**Projects** are folders that outlive one job, such as a codebase or a book: `agents project add myapp ~/code/myapp "what it is"`.

## Read this before you run it

- **Claude Code cards and "another command" cards run with your own permissions.** On a job they can run commands and change files without asking. Codex and Antigravity use their own sandboxes. API and local-model cards run in this one: they can only change the job's folder, and can't see the rest of your home folder.
- **Cloud cards send your prompts to that company.** Local cards don't.
- **Friends' machines see everything in the prompts they work on.** So every pack and project starts as "my machines only". [docs/REMOTE.md](docs/REMOTE.md) has the details.

## More

| | |
|---|---|
| [docs/CARDS.md](docs/CARDS.md) | card settings, roles, adding a new harness |
| [docs/PACKS.md](docs/PACKS.md) | writing your own job packs, rules and projects |
| [docs/REMOTE.md](docs/REMOTE.md) | lending models to friends and using theirs |
| [docs/LATER.md](docs/LATER.md) | decisions and what might change |
| [CONTRIBUTING.md](CONTRIBUTING.md) | working on it: where things are, tests, pull requests |

## What goes to GitHub and what doesn't

`.gitignore` keeps out everything that's yours: `config.json`, `cards/`, `my-packs/`, `my-rules.md` and `data/` (chats, jobs, lessons). Keys are in `~/.config/agents/`, outside this folder. Use `git`, not GitHub's drag-and-drop upload, which ignores `.gitignore`.

To update: `git pull`. The watcher restarts itself into the new version once it's idle.

## Tests

`python3 -m unittest discover tests` runs the whole thing with pretend models, including two people sharing with each other. It takes about six minutes and needs no accounts, graphics card or Tailscale.
