# Job packs, rules and projects

## Packs

A pack is a folder that holds everything the team should know about one kind of work. These come with it: general, coding, code-review, book, research.

Start your own with `agents pack new <name> "what this kind of job is"`. It goes in `my-packs/`, which never goes to GitHub:

| File | What it's for |
|---|---|
| pack.json | title, a one-sentence description (the lead picks packs by it), and the settings below |
| instructions.md | how this kind of job is done |
| rules.md | what must always or never happen. Rules win over the instructions and any example |
| checklist.md | what the reviewer checks |
| files/ | templates and examples the cards can read |

A pack of yours with the same name as a built-in one replaces it.

| Setting | Meaning |
|---|---|
| private | `true`: jobs only run on your own machines. Every pack starts that way |
| review | `false`: no review, for work that is itself a report |
| network | `false`: no internet for the sandboxed cards |
| context | the least context a friend's machine needs, in tokens |
| vision | `true`: the job needs a model that can look at images |

Keep instructions short. All of it goes into every prompt of that kind of job, and small models follow ten clear lines better than a hundred.

## Rules for every job

Put them in `my-rules.md`, next to the README. They go into every prompt, also the ones friends' machines work on, so keep private details out.

## Projects

A normal job gets a new folder. A project is a folder that many jobs work in:

```
agents project new mybook "a mystery novel set in a lighthouse"
agents project add myapp ~/code/myapp "the web shop"
```

`NOTES.md` in the folder is what one job leaves for the next. Jobs in the same project run one after another. Projects start as "my machines only", like packs.

In a project under git, sandboxed cards can't change the git hooks or settings. That goes for every repo in the folder that was there when the step started.

A project can't be a folder of the board itself: not its code, cards, packs or data, because a job there could change its own rules.

## Lessons

When a card hits a snag worth remembering, it ends its report with `LESSON: ...`. Those are collected, kept short, and given to that card on the next job of the same kind. `agents lessons` shows them, and `agents lesson fix L4 "how"` retires one that's solved.
