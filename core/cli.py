"""Helpers for harnesses that are command-line agents: find the program, run it, stop it, spot "out of usage"."""
import atexit
import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import time

from . import settings as S
from .errors import CardError, Quota, Result, Stopped

OUT_OF_USAGE = re.compile(r"usage limit|hit your limit|limit reached|rate.?limit|quota (?:exceeded|exhausted|reached)|resource.?exhausted|"
                          r"out of (?:credits|usage)|insufficient (?:credits|quota)|too many requests|\b429\b", re.I)
NOT_SIGNED_IN = re.compile(r"not logged in|(?:not|isn.t) signed in|authentication error|please (?:run )?/?login|sign in first|401 unauthorized|authentication (?:failed|required)", re.I)
END = ("\n\nWhen you're finished, make your last message the report. If you truly can't go on without an answer or a missing file, "
       "start your last message with BLOCKED: and say exactly what you need.")
AGAIN = ("(This step was started before and cut off. Look at what's already in the folder first, then finish the rest.)\n\n")
_running = set()  # programs that are running now


@atexit.register
def _stop_all():
    """Programs run in a session of their own, so Ctrl-C on `agents watch` doesn't reach them."""
    for p in list(_running):
        _signal(p, signal.SIGTERM)


def _signal(p, sig):
    try:
        os.killpg(p.pid, sig)
        return True
    except ProcessLookupError:
        return False


def program(name, card=None):
    """Full path of a program, or ''. The card can name another one with "program"."""
    want = os.path.expanduser((card or {}).get("program") or name)
    return shutil.which(want) or next((p for p in (os.path.expanduser(f"~/.local/bin/{want}"),) if os.access(p, os.X_OK)), "")


def own_file(step, name):
    """A file for one run of a program: in the step's folder, or for a chat a new one, because one card can be answering
    in two chats at the same time. Remove it afterwards if there's no step."""
    if step:
        return os.path.join(step.folder, name)
    os.makedirs(S.RUN, exist_ok=True)
    fd, path = tempfile.mkstemp(prefix="chat_", suffix="_" + name, dir=S.RUN)
    os.close(fd)
    return path


def run(cmd, cwd, stdin="", timeout=300, step=None, env=None):
    """Run a program to the end. Returns (exit code, output, errors); -1 means it hit the time limit.
    With a step, the board stays fresh and the owner can stop it. A program that ends but leaves something running
    that still holds its output open counts as finished, and what it left is stopped."""
    try:
        p = subprocess.Popen(cmd, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                             errors="replace", start_new_session=True, env={**os.environ, **(env or {})})
    except OSError as e:
        raise CardError(f"couldn't start {os.path.basename(cmd[0])}: {e}")

    def kill():
        for sig, wait in ((signal.SIGTERM, 8), (signal.SIGKILL, 5)):
            there = _signal(p, sig)
            try:
                return p.communicate(timeout=wait if there else 1)
            except subprocess.TimeoutExpired as e:  # after the second one, something outside the group holds the output open
                got = [(x or b"").decode("utf-8", "replace") for x in (e.output, e.stderr)]
        return got

    end, first, over = time.time() + timeout, True, False
    _running.add(p)
    try:
        while True:
            try:
                out, err = p.communicate(input=stdin if first else None, timeout=min(3, max(.1, end - time.time())))
                return p.returncode, out, err
            except subprocess.TimeoutExpired:
                first = False
            if over:
                return (p.returncode, *kill())
            over = p.poll() is not None  # one more round, for what it wrote last
            if step:
                try:
                    step.check_stop()
                except Stopped:
                    kill()
                    raise
                step.beat()
            if time.time() >= end:
                return (p.returncode if over else -1, *kill())
    finally:
        _running.discard(p)


def last_json(text):
    """The JSON object a program printed, even with other lines around it."""
    text = (text or "").strip()
    for chunk in [text] + list(reversed(text.splitlines())):
        try:
            d = json.loads(chunk)
            if isinstance(d, dict):
                return d
        except ValueError:
            pass
    return None


def problem(code, text, what):
    """Raise the right error for a program that failed."""
    text = " ".join((text or "").split())
    if OUT_OF_USAGE.search(text):
        raise Quota(f"{what} is out of usage: {OUT_OF_USAGE.search(text)[0]}")
    if NOT_SIGNED_IN.search(text):
        raise CardError(f"{what} isn't signed in. Start it once in a terminal and sign in")
    raise CardError(f"{what} " + ("hit the time limit" if code == -1 else f"stopped with exit code {code}") + (f": {text[-240:]}" if text else ""))


def result(text):
    return Result("BLOCKED" if text.lstrip("*# \n").upper().startswith("BLOCKED") else "DONE", text)


def full_task(step):
    """The whole prompt for one step, for a program that takes it in one piece."""
    return (AGAIN if step.again else "") + step.task + (f"\n\nAnswer to your question:\n{step.answer}" if step.answer else "") + END
