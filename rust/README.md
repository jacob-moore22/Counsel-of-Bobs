# bobs: the Rust version

Being built next to the Python board, which keeps working until this one replaces it.

- `./check.sh` runs everything CI runs: formatting, lints and tests. It works offline, because outside libraries are in `vendor/`.
- Each crate in `crates/` has one job. What it may depend on is listed in `crates/bobs/tests/architecture.rs`, and a test enforces it.
- Outside libraries are `serde`, `serde_json`, `libc`, `ed25519-dalek` and `sha2`, plus what those need. Adding another is a decision for the owner.

## Try it

It works from the command line with models on your own hardware (LM Studio, Ollama, llama.cpp or vLLM). The board comes next. You need Linux, Rust and bubblewrap.

```sh
cargo build --release --offline        # makes target/release/bobs
bobs card add qwen --url http://127.0.0.1:8001/v1
bobs project add ~/code/my-app
bobs doctor
cd ~/code/my-app
bobs send qwen "Fix the failing test"  # shows what it does as it does it
```

`bobs help` lists the rest. Ctrl-C only stops watching; `bobs stop` stops the work.

## How it works

- A background program, the daemon, owns all state. It starts by itself, and commands talk to it over a Unix socket only you can open.
- Everything an agent does is an event. Events are stored in `~/.local/share/bobs/projects/NAME/events.jsonl` and sent to whoever is watching.
- Settings are in `~/.config/bobs/`. `BOBS_HOME` moves settings and data into one folder, which is how the tests stay apart from the real thing.
- An agent's commands and file changes go through the sandbox (`crates/bobs-sandbox`). It can change its project and nothing else of yours. Two limits to know:
  - it can read everything in the project, `.env` files too, and it has internet
  - git hooks and settings are protected in repos that exist when a run starts; you get a note if a run makes a new one
