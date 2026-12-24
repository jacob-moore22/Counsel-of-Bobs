# Working on it

1. Get a copy, and make a branch:
   ```sh
   git clone https://github.com/jacob-moore22/Counsel-of-Bobs.git
   cd Counsel-of-Bobs
   git switch -c what-you-are-changing
   ```
2. Try your change apart from your real setup, in the `rust` folder: `BOBS_HOME=/tmp/bobs-try cargo run --release`
3. Run `rust/check.sh`: formatting, lints and all tests. It works offline, with pretend models, and never touches your own setup.
4. Commit, `git push -u origin what-you-are-changing`, and open a pull request. GitHub runs the same checks.

[Which part of the code does what](rust/README.md#working-on-it) is in the Rust README.

## Rules

- **No new outside libraries** without the owner's OK. A test fails if one appears.
- **No names of cards, people or kinds of work in the code.** Cards are settings, and kinds of work are [skills](rust/docs/USING.md#skills).
- **If you change the sandbox,** add a test that shows what must not get through.
- **Never commit anything personal.** Skills in `skills/` are public once they're pushed.
