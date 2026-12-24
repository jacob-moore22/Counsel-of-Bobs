# Using bobs

[Installing and a first run](../README.md) come first.

## Projects

A project is a folder that agents work in. `bobs` shows the list; `bobs` inside a project's folder opens that project.

| Key | What it does |
|---|---|
| Up/Down, 1-9 | select |
| Enter | open |
| a | open an existing folder |
| n | make a new folder and start a project in it. Type a full path or one from `~`; anything else is made in the folder you started `bobs` in |
| r | take a project off the list. Its folder and history stay |
| q | quit |

In the folder browser, Enter goes into a folder, Left goes up, a letter jumps to a name and `/` lets you type or paste a path. **Use this folder** at the top makes it the project.

Your whole home folder can't be a project, nor can a folder that overlaps with another project or with bobs' own files.

## The board

| Key | What it does |
|---|---|
| Up/Down, 1-9, click | select a card |
| Enter | write to it |
| PgUp/PgDn, Home/End, wheel | scroll the chat. End follows the newest again |
| p | show or hide the activity window |
| x | stop the selected card. On Everyone: all that work for that chat |
| c | clear the chat. The agent forgets it; a copy stays in the history file |
| a | add cards, or switch them on and off for this project |
| e | roles and priority |
| l | make this card the lead |
| o | switch the card on or off in this project |
| r | remove the card from all projects |
| v | chat or cards, in a window under 100 columns |
| Esc | back to the projects |
| q | close the board. The work goes on |

**Paste** with Ctrl+V, Ctrl+Shift+V, a right click (what you copied) or a middle click (what you last selected). Ctrl+V and the mouse need `wl-clipboard` or `xclip`. **To copy** from the board, hold Shift while you select.

## Cards

Cards are shared by all projects. A new one is switched on everywhere until you switch it off.

When you start a project or press `a`, bobs looks for `claude`, `codex`, and model servers on ports 8001, 8000, 8002, 1234, 11434, 8080, 8081, 4000, 5000 and 30000 of this computer. It never searches other computers; for one of those, type its address. `127.0.0.1:8001` is enough, it fills in the rest.

If a server doesn't say how much context its model has, you're asked for it. Use the number of tokens the server loaded the model with.

From the command line there are a few more settings:

```sh
bobs card add http://127.0.0.1:1234/v1 gemma --model gemma-4 --context 32768 --vision
bobs card add claude opus --model opus
bobs card add codex --program ~/tools/codex
```

`--vision` lets a model look at images in the project. `--max-tokens` is the longest single answer.

## Roles and priority

Press `e` on a card. Space ticks a role, Left/Right or digits set the priority, Enter saves. Roles belong to the project, so a card can lead in one and review in another.

| Role | What it does | Handed-out work can change files |
|---|---|---|
| lead | does what you ask in Everyone, or hands it out. Only one card can have it | |
| worker | does clear pieces of work | yes, one worker at a time |
| researcher | finds things out | no |
| reviewer | checks work | no |

Priority is 1 to 99, and **the lowest number goes first**. Your own models start at 10, Claude Code and Codex at 50.

If you take the lead role off a card without giving it to another, nobody does the work you ask for in Everyone until you choose a new lead (`l`).

### How the lead hands out work

1. The lead ends an answer with lines such as `HAND worker: ...`. You can see them in the chat.
2. The free card with that role and the lowest priority number gets the work. If all are busy, it waits. If the card fails, the next one gets it.
3. Researchers and reviewers work at the same time; workers go one after another.
4. The reports go back to the lead, and show in the chat. It goes on from there, up to 10 times in one request.

A reviewer is never the one who did the work, if there's another. The lead can also name a card instead of a role.

The lead decides when to do this. To be sure, ask for it: "have a worker do this and a reviewer check it". It only works when the lead has other cards in the project.

Helpers do the work in their own chats, so they remember what you discussed there. If you write to the lead meanwhile, it reads your message once they're done. Stopping the lead stops its helpers.

## Chats

- **A card's own chat:** it does what you ask, whatever its role.
- **Everyone:** all cards answer at once. Those that aren't the lead can only look, and stay quiet if they have nothing to add. Cards also get what was said there as background the next time you write to them.
- **While a card works,** you can write to it. Your own models read it at their next step, Claude Code and Codex when they finish what they're doing.
- **If another agent is working in the project,** the card can only look, and the chat says so.
- **[NEEDS YOU]** means a card can't go on without an answer. Write it in that chat.

## Commands

`bobs help` lists them. Without `--project`, they use the project whose folder you're in.

```sh
bobs send qwen "Fix the failing test"         # watch it work; Ctrl-C only stops watching
bobs send everyone --detach "Review the API"  # don't watch
bobs send claude --fresh "New subject"        # forget the chat first
bobs watch --all                              # everything in the project, from the start
bobs roles                                    # who does what here
bobs role qwen worker,reviewer --priority 5
bobs status
bobs stop qwen
bobs doctor
bobs shutdown
```

## Limits

A run of one agent ends after 2 hours. For your own models, one command can take up to 10 minutes and a run up to 250 steps.

## Where things are

| | |
|---|---|
| `~/.config/bobs/` | cards and projects |
| `~/.local/share/bobs/projects/NAME/events.jsonl` | everything that happened in a project |
| `~/.local/share/bobs/daemon.log` | what the background program had to say |

Nothing is stored in your projects or in this repo. `BOBS_HOME=/some/folder` puts settings and data in one folder, for trying things out apart from your real setup.

## If something's wrong

| | |
|---|---|
| `bobs: command not found` | use `./target/release/bobs` in the `rust` folder, or make the link from the [install steps](../README.md#install) |
| A model server isn't found | is it running, on one of the ports above, over `http://` and without a key? Otherwise type its address |
| "claude isn't installed", but it is | add it with `--program` and the full path |
| Claude Code or Codex fails | run `claude` or `codex` by itself once and sign in |
| "The sandbox can't start" | `bobs doctor` says why. On Ubuntu, see the [install steps](../README.md#install) |
| An older version is still working | wait until it's done, or `bobs shutdown` |
