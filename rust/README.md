# bobs: the Rust version

Being built next to the Python board, which keeps working until this one replaces it.

- `./check.sh` runs everything CI runs: formatting, lints and tests. It works offline, because outside libraries are in `vendor/`.
- Each crate in `crates/` has one job. What it may depend on is listed in `crates/bobs/tests/architecture.rs`, and a test enforces it.
- Outside libraries are `serde`, `serde_json`, `libc`, `ed25519-dalek` and `sha2`, plus what those need. Adding another is a decision for the owner.

## Try it

You need Linux, Rust and bubblewrap. For Claude Code or Codex, install them and sign in first.

```sh
cargo build --release --offline        # makes target/release/bobs
bobs                                   # opens the board
```

In the list of projects, choose "Open an existing folder" (or press `a`) to find a folder you have, or type or paste its path after `/`. `n` makes a new one. A new project then shows what this computer can offer: Claude Code and Codex if they're installed, and the models of any server running on a usual port (vLLM, LM Studio, Ollama, llama.cpp). Enter adds one. For another server, choose the last row and type or paste its address. `a` on the board opens that list again.

Paste with Ctrl+V, Ctrl+Shift+V, or a right or middle click. To copy text out of the board, hold Shift while you select it. The bottom line lists the other keys. `p` shows what every agent is doing, live.

- **A card's own chat** gives that agent something to do.
- **Everyone** asks all cards at once, and they answer at the same time. The lead does the work you ask for or hands it out; the others only look.
- **Roles** say what a card does in a project. `e` changes them. There's one lead; the others can be worker, researcher and reviewer in any mix. When the lead hands out work for a role, the free card with the lowest priority number gets it, and the next one takes over if it fails. Only workers may change files, and nobody reviews their own work if someone else can.
- **One agent changes a project at a time.** Another one you write to meanwhile can look and answer, and says so.
- Closing the board stops nothing. `x` stops the selected card.

Everything works from the command line too, such as `bobs send qwen "Fix the failing test"`. `bobs help` lists it all, and `bobs doctor` checks your setup.

## How it works

- A background program, the daemon, owns all state. It starts by itself, and the board talks to it over a Unix socket only you can open. After you build a new version, it's replaced as soon as it's idle.
- Everything an agent does is an event. Events are stored in `~/.local/share/bobs/projects/NAME/events.jsonl` and sent to whoever is watching.
- Settings are in `~/.config/bobs/`. `BOBS_HOME` moves settings and data into one folder, which is how the tests stay apart from the real thing.

What each kind of agent can reach:

| Agent | Can change | Can read |
|---|---|---|
| A model server | its project | its project (`.env` files too) and installed programs, not the rest of your home folder. It has internet |
| Codex | its project, in Codex's own sandbox | what Codex allows |
| Claude Code | whatever you can: it isn't in a sandbox | whatever you can |

Git hooks and settings are protected from model servers in repos that exist when a run starts. You get a note if a run makes a new repo.

## Not there yet

Plans with several steps, reviews, project memory, importing from the Python version, and sharing models with other people.
