# Cards

> For the Python version. The Rust version's cards and roles are in [its own guide](../rust/docs/USING.md#cards).

A card is one agent on the board: a name, what it runs on, and its roles. Add one with **a** on the board or `agents add`. Each is a small file in `cards/`.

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
| parallel | how many steps it may do at once (1) |
| model, effort, program | for command-line agents: another model, reasoning effort, or path to the program |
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

Restart isn't needed; the watcher picks the file up when it's idle.
