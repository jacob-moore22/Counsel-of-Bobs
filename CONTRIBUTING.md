# Working on it

> This page is about the Python version. For the Rust version, see [Working on it](rust/README.md#working-on-it) in its README.

1. Accept the invite, then get your copy:
   ```
   git clone https://github.com/wortheydaniel/Counsel-of-Bobs.git
   cd Counsel-of-Bobs
   ```
2. Make a branch: `git switch -c what-you-are-changing`
3. Try your change. `bash install.sh --name board` sets this copy up next to one you already use, and the watcher picks up code changes when it's idle.
4. Run the tests: `python3 -m unittest discover tests`. They take about six minutes and never touch your own cards or jobs.
5. Commit, `git push -u origin what-you-are-changing`, and open a pull request on GitHub.

## Where things are

| | |
|---|---|
| `agents.py` | the command: every `agents ...` you can type |
| `core/dashboard.py` | the board on the screen |
| `core/watch.py` | the background part: answers messages, starts jobs |
| `core/lead.py` | how the lead answers and plans |
| `core/engine.py` | jobs: who gets which step, review, finishing |
| `core/toolloop.py` | runs a model that's only an API: commands, images, saved history |
| `core/packet.py` | the exact prompt a step gets |
| `core/sandbox.py` | what a card's commands can and can't touch |
| `core/nodes.py`, `core/door.py` | friends' machines: using theirs, lending yours |
| `harness/` | one connector per kind of agent |
| `packs/` | the job packs that come with it |

## Two rules

- **Only the standard library** in `core/` and `harness/`, so a fresh install needs nothing extra.
- **No names of cards, people or kinds of work in the code.** Cards are files in `cards/`, and kinds of work are packs.

If you change the sandbox, the door or what a friend's machine is sent, add a test that shows what must not get through.
