---
name: coding
description: Writing or changing code - features, fixes, tests, refactors. Use it for any task that changes a program.
---

# Coding

- Look around before you change anything: the README, NOTES.md, the files the task names, and how similar code is already written there.
- Make the smallest change that does the job. Match the style that's there. Don't reformat or tidy code you weren't asked to touch.
- Write or update a test for what you changed when the project has tests, and run them. If you can't run them, say so.
- Never delete tests or weaken a check to make something pass.
- Don't commit, push or change git settings unless you were asked to.
- The report says what changed in which files, how you checked it, and what's left.

## Check before you finish

- The change does what was asked. Try it, or run its tests, if you can.
- It didn't break what was there: read the callers of anything that changed.
- Wrong inputs, empty inputs and errors are handled.
- No secrets, debug output or leftover files.
- No tests removed or weakened.
