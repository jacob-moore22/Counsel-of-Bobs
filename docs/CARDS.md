# Cards

A card is one agent on the board: a name, what it runs on, and its roles. Add one with **a** on the board or `agents add`. Each is a small file in `cards/`.

## What a card sees

### When answering in a chat
A card sees the recent messages of that chat, and then the message it should answer. In its own chat it also gets recent messages from the Everyone chat as background, so you can refer to what was said there. That goes for the lead too, but not for the Remote card.

### When doing a job step
A card sees:
- The step's task and the pack's instructions
- Reports from earlier steps it depends on
- The project's NOTES.md (if any)
- Files in the work folder
- Recent messages from the Everyone chat as background, and where the whole chat is, to read but not change. This doesn't depend on whether the pack is private. The Remote card gets neither

### How much of the Everyone chat
At most the last 20 messages and 2,000 characters, oldest first, each with its time and sender. A message that doesn't fit is cut short, and a line at the top says when older ones were left out.

## Roles

| Role | What it does |
|---|---|
| lead | answers you, plans jobs, hands out steps. One card has it, and it can be any card |
| worker | steps with clear instructions |
| researcher | open-ended steps |
| reviewer | checks work that another card did |
| notes | tidies the team's lessons; without one they're added as written |

A card can have several. If no card has a role a step asks for, a worker or the lead takes it.

A lead has to understand your request and write a plan as JSON. A small local model can do that for simple jobs; for bigger ones, use the strongest card you have.

## Settings

Change them with `agents set <card> key=value`, for example `agents set bob priority=20 roles=worker,reviewer`.

| Setting | Meaning |
|---|---|
| roles | see above |
| priority | among cards with the same role, the lowest number goes first. Local 10, paid 50 is a good start, and it's also how you make a backup |
| enabled | `false` takes it off the board without deleting it |
| about | a sentence the lead should know, such as `"good at spreadsheets, weak at images"` |
| parallel | how many steps it may do at once: a whole number, 1 if you don't set it |
| model, effort, program | for command-line agents: another model, reasoning effort, or path to the program |
| settings | for Claude Code: a settings file to start it with, such as `~/.claude/qwen.json` for a local model |
| url, model, context, vision | for model servers. `context` must match what the server loaded |
| max_tokens, temperature, timeout | for model servers: the longest answer, and so on |
| extra | for model servers: added to every request, as JSON |

`agents test bob` checks that a card answers.

**Ollama:** it loads models with a short context unless you set `OLLAMA_CONTEXT_LENGTH` for its service. Use 16384 or more.

## Adding a new harness

**The quick way:** choose "another command-line agent" and give the command, such as `myagent run --file {prompt_file}`. What it prints is the answer. `{prompt}`, `{folder}` and `{model}` work too.

**A proper connector** is one file in `harness/`. The name of the file is the name of the harness. It needs:

```python
LABEL = "My agent (what it is)"      # shown when adding a card
SHORT = "myagent"                    # shown on the card
KIND = "cli"
PROCESSES = ("myagent",)             # program names, for the CPU and RAM line

def found():                         # "" if it's installed, otherwise how to get it
def check(card):                     # (True or False, what to tell the owner)
def ask(card, system, prompt, timeout=300):   # a quick answer with no tools, as text
def work(card, step):                # do one step, return a Result
```

`step` gives you `step.system` and `step.task` (the prompt), `step.work` (the folder to work in), `step.folder` (for your own notes), `step.frozen` (True for a review: look, don't change), `step.seconds_left()`, and `step.note("...")` for the board. `core/cli.py` has the parts every command-line agent needs: finding the program, running it so it can be stopped, and spotting "out of usage" or "not signed in". `harness/codex.py` is a short one to copy.

The same card can be answering in two chats at once, so don't give a file for a chat a fixed name; `cli.own_file(step, name)` makes one. When a program ends, the step ends with it: anything it left running in the background is stopped if it still holds the output open.

Restart isn't needed; the watcher picks the file up when it's idle.
