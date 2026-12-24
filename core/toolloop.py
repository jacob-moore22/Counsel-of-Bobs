"""The shared runner for models that are just an API: the model asks for a command, it runs here in the sandbox, the
output goes back, until the model sends its report.

The conversation is saved in the step's folder after every move. That's what lets a job survive a restart, or carry
on with another card or another machine from exactly where it was. The one exception: a conversation one of your own cards
had a part in never goes to a friend's machine, because it can hold chat messages and files. There the step starts over.
"""
import base64
import io
import json
import os
import subprocess

from . import settings as S
from .errors import Busy, ModelOff, Quota, Result, Stopped
from .sandbox import last_failure

SEEN = "[an image you looked at earlier; call view_image again if you need it]"
CUT = "[older output removed to save room; run the command again if you need it]"
NUDGE = ("(That reads like a plan, not a finished report. Do it now with tool calls. If the step really is finished, "
         "send the report again.)")
SHELL = {"type": "function", "function": {
    "name": "run_shell", "description": "Run a bash command in the work folder and get its output.",
    "parameters": {"type": "object", "properties": {"command": {"type": "string"}}, "required": ["command"]}}}
VIEW = {"type": "function", "function": {
    "name": "view_image", "description": "Look at an image file (PNG or JPG). Path relative to the work folder, or absolute.",
    "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}}}
HOW = ("Each command must finish within {limit} seconds. Write scripts to files and reuse them. Keep printed output short, "
       "because all of it stays in your context. {view}If a website blocks you or fails twice, stop using it. "
       "Plan the step, then do all of it without stopping to ask. Check your own work before you finish. "
       "When everything is done, reply WITHOUT a tool call, once, with your report. "
       "If you truly can't go on without an answer or a missing file, reply without a tool call, starting with BLOCKED: and say exactly what you need.")


def size(messages):
    """A rough token count, on the high side."""
    n = 0
    for m in messages:
        c = m.get("content")
        if isinstance(c, list):
            n += sum(1500 if p.get("type") == "image_url" else len(p.get("text", "")) // 3 for p in c)
        else:
            n += len(c or "") // 3
        n += len(json.dumps(m.get("tool_calls") or "")) // 3 + 8
    return n


def _shrink(messages, room):
    """Drop the oldest command outputs until the conversation fits."""
    for m in messages[2:-6]:
        if size(messages) <= room:
            return
        if m["role"] == "tool" and len(m.get("content") or "") > 300:
            m["content"] = CUT


def load_image(path):
    with open(path, "rb") as f:
        raw = f.read(40 * 2**20)
    kind = "jpeg" if raw[:3] == b"\xff\xd8\xff" else "png" if raw[:8] == b"\x89PNG\r\n\x1a\n" else ""
    if not kind:
        raise ValueError("only PNG and JPG images work")
    if len(raw) > 2_000_000:
        try:
            from PIL import Image
        except ImportError:
            raise ValueError("the image is over 2 MB; make a smaller copy first")
        im = Image.open(io.BytesIO(raw)).convert("RGB")
        im.thumbnail((1536, 1536))
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=85)
        raw, kind = buf.getvalue(), "jpeg"
    return f"data:image/{kind};base64," + base64.b64encode(raw).decode()


def ended(text):
    """The Result for an answer without a tool call."""
    text = text.split("</think>")[-1].strip()
    return Result("BLOCKED" if text.upper().lstrip("*# ").startswith("BLOCKED") else "DONE", text)


def run(card, step, call, context=32768, vision=False, limit=120):
    """Work on a step until it ends. call(messages, tools, timeout) gives one answer. Returns a Result.
    context is a number, or a function when it can change on the way (a step that moves to another machine)."""
    room = context if callable(context) else lambda: context
    bad = last_failure() or step.box.check()
    if bad:
        return Result("ERROR", bad)
    tools = [SHELL] + ([VIEW] if vision else [])
    view = "Look at maps, images and renders yourself with view_image. " if vision else ""
    system = {"role": "system", "content": step.system + "\n\n" + step.box.note() + HOW.format(limit=limit, view=view)}
    path = os.path.join(step.folder, "history.json")
    old = S.read_json(path)
    hist, was_remote = (old.get("messages"), old.get("remote") is True) if isinstance(old, dict) else (old, False)
    answered = old.get("answer", 0) if isinstance(old, dict) else 0  # the number of the last answer that's already in there
    save = lambda: S.write_json(path, {"remote": step.remote, "answer": step.answer_no, "messages": hist})
    if step.remote and hist and not was_remote:
        step.log("\n[starting over: the saved conversation has things that stay on this computer]")
        hist, answered = None, 0
    if not isinstance(hist, list) or len(hist) < 2:
        hist = [system, {"role": "user", "content": step.task}]
    else:  # carrying on: this card's own instructions replace whatever the last one had
        hist[0] = system
        if was_remote and not step.remote:  # back home: this prompt has what the friend's machine wasn't sent
            hist[1] = {"role": "user", "content": step.task}
        while len(hist) > 2 and hist[-1]["role"] == "assistant" and not hist[-1].get("tool_calls"):
            if (hist[-1].get("content") or "").strip():
                break
            hist.pop()
        done = {m.get("tool_call_id") for m in hist if m["role"] == "tool"}
        for m in list(hist[-1:]):  # a command that was asked for but never ran
            for tc in m.get("tool_calls") or []:
                if tc["id"] not in done:
                    hist.append({"role": "tool", "tool_call_id": tc["id"], "content": "[interrupted before it ran; run it again if it's still needed]"})
    for i, m in enumerate(hist):
        if isinstance(m.get("content"), list):
            hist[i] = {"role": "user", "content": SEEN}
        if m["role"] == "assistant":
            m.pop("reasoning_details", None)  # belongs to the model that wrote it, which may not be this one
    if size(hist) > room() * 0.85:
        _shrink(hist, room() * 0.6)
        if size(hist) > room() * 0.85:
            return Result("ERROR", f"this step needs about {size(hist):,} tokens of context and the model has {room():,}")
    if step.answer and step.answer_no != answered:
        hist.append({"role": "user", "content": step.answer})
    elif hist[-1]["role"] == "assistant" and not hist[-1].get("tool_calls"):
        return ended(hist[-1]["content"])
    save()
    seen_images, repeats, empties, cuts, moves = [], {}, 0, 0, 0
    while True:
        step.check_stop()
        for text in step.inbox():
            hist.append({"role": "user", "content": f"Message from {S.owner()} while you work (it may change the step):\n{text}"})
            step.log(f"\n**{S.owner()}:** {text}\n")
            save()  # it's out of the inbox now, so a restart would lose it
        left = step.seconds_left()
        if left < 30:
            save()
            return Result("ERROR", "stopped at the time limit for one step (max_step_minutes in config.json)")
        if moves > int(card.get("max_moves") or 250):
            return Result("ERROR", f"still not finished after {moves} moves")
        if size(hist) > room() * 0.75:  # shrink well below the line, so this happens rarely
            _shrink(hist, room() * 0.55)
        step.note(f"thinking (move {moves + 1})")
        try:
            r = call(hist, tools, min(left, 1800))
        except (ModelOff, Busy, Quota, Stopped):
            save()
            raise
        msg = r["message"]
        new = {"role": "assistant", "content": msg.get("content") or ""}
        for k in ("tool_calls", "reasoning_details"):
            if msg.get(k):
                new[k] = msg[k]
        for i in seen_images:
            hist[i] = {"role": "user", "content": SEEN}
        seen_images = []
        hist.append(new)
        step.count(r["usage"])
        text = new["content"].strip()
        if "</think>" in text:
            text = text.split("</think>")[-1].strip()
        if text:
            step.log(f"\n**{card['name'].capitalize()}:** {text}\n")
        moves += 1
        calls = new.get("tool_calls") or []
        if not calls and text and r.get("cut"):
            cuts += 1
            if cuts > 6:
                return Result("ERROR", "the model's answers keep hitting the length limit (max_tokens on the card)")
            hist.append({"role": "user", "content": "(Your answer was cut off at the length limit. Carry on in smaller pieces, and write long text to files.)"})
            save()
            continue
        if not calls:
            if not text:
                hist.pop()
                empties += 1
                if empties > 4:
                    save()
                    return Result("ERROR", "the model keeps sending empty answers")
                hist.append({"role": "user", "content": "(Your last reply was empty. Carry on with the step: start with a tool call.)"})
                save()
                continue
            save()
            if ended(text).state == "BLOCKED":
                return ended(text)
            nudged = hist[-2]["role"] == "user" and hist[-2]["content"] == NUDGE
            if not nudged and (len(text) < 200 and moves == 1 or text.endswith(":")):
                hist.append({"role": "user", "content": NUDGE})
                save()
                continue
            return Result("DONE", text)
        empties, images = 0, []
        for i, tc in enumerate(calls):
            tc.setdefault("id", f"call_{moves}_{i}")
            tc.setdefault("type", "function")
            fn = tc.get("function") or {}
            try:
                args = json.loads(fn.get("arguments") or "{}")
                assert isinstance(args, dict)
            except (ValueError, AssertionError):
                args = {}
            image = None
            if fn.get("name") == "view_image" and vision:
                name = str(args.get("path", ""))
                step.note(f"looking at {os.path.basename(name)}")
                step.log(f"\n[view_image {name}]")
                try:
                    image = load_image(step.box.real_path(name))
                    out = "[the image follows]"
                except Exception as e:
                    out = f"[couldn't open it: {e}]"
            elif fn.get("name") == "run_shell" and str(args.get("command", "")).strip():
                cmd = str(args["command"])
                step.note("running: " + cmd.split("\n")[0][:90])
                step.log(f"\n```bash\n{cmd}\n```")
                repeats[cmd] = repeats.get(cmd, 0) + 1
                try:
                    p = step.box.run(cmd, max(10, min(limit, step.seconds_left())), check=step.check_stop)
                    out = (p.stdout + p.stderr).strip() or f"(no output, exit code {p.returncode})"
                except subprocess.TimeoutExpired:
                    out = "[stopped: it took too long. Split it into smaller steps or make it faster]"
                if len(out) > 5000:
                    out = out[:2500] + "\n...[cut: print less]...\n" + out[-2500:]
                if repeats[cmd] >= 4:
                    out += f"\n[You've run this same command {repeats[cmd]} times. Try something different, or finish with what you have.]"
                step.log(f"```\n{out[:1500]}\n```")
            else:
                out = "[no such tool, or its arguments weren't valid JSON" + (" because your answer was cut off: send shorter commands]" if r.get("cut") else "]")
            hist.append({"role": "tool", "tool_call_id": tc["id"], "content": out})
            if image:
                images.append(image)
        for image in images:  # after all the outputs, because servers want those right behind the calls
            hist.append({"role": "user", "content": [{"type": "text", "text": "The image you asked for:"},
                                                     {"type": "image_url", "image_url": {"url": image}}]})
            seen_images.append(len(hist) - 1)
        save()
