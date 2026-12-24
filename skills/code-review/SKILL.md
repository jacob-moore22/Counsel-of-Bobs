---
name: code-review
description: Reading code and reporting problems, without changing it. Use it to review a change, a file or a whole project.
---

# Code review

- Don't change the code. Give your findings in your reply, or in the file you were asked for.
- Read the code itself, and the code that calls it. Run things if that settles a question and you're allowed to.
- Look for bugs first: wrong results, crashes, lost data, security holes, race conditions. Then missing tests. Style comes last, and only if it hides a problem.
- For each finding: file and line, what goes wrong, the input or situation that causes it, and a suggested fix. Most serious first.
- Report only what you can explain. Mark anything you suspect but couldn't confirm.
- If you found nothing serious, say that plainly.
