"""A pretend command-line agent for the tests:  fake_agent.py <claude|codex|agy|cmd> <log file> <the arguments it was given>
It notes everything it was sent (arguments, standard input and the files those name), then answers the way the real one does."""
import json
import re
import sys

kind, log, args = sys.argv[1], sys.argv[2], sys.argv[3:]
after = lambda flag: args[args.index(flag) + 1]
read = lambda path: open(path, encoding="utf-8").read()
SAY = "VERDICT: PASS\n" + "Everything the step asked for is there, and I opened it to check. " * 4

sent = [sys.stdin.read()] + args
work = re.search(r"Read (.+)/task\.md, then (.+?), and carry on", " ".join(args), re.S) if kind == "agy" else None
if kind == "claude":
    sent.append(read(after("--append-system-prompt-file")))
elif kind == "cmd":
    sent = [read(args[0])]
elif work:
    sent.append(read(work[1] + "/task.md"))
with open(log, "a", encoding="utf-8") as f:
    f.write(json.dumps("\n".join(sent)) + "\n")

if kind == "claude":
    print(json.dumps({"result": SAY}))
elif kind == "codex":
    with open(after("-o"), "w") as f:
        f.write(SAY)
elif work:
    with open(work[2], "a") as f:
        f.write(SAY + "\nDONE\n")
elif kind == "agy":
    print(json.dumps({"response": SAY}))
else:
    print(SAY)
