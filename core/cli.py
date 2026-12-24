"""Helpers for harnesses that are command-line agents: find the program, run it, stop it, spot "out of usage"."""
import json
import os
import re
import shutil
import signal
import subprocess
import time

from .errors import CardError, Quota, Result, Stopped

OUT_OF_USAGE = re.compile(r"usage limit|hit your limit|limit reached|rate.?limit|quota (?:exceeded|exhausted|reached)|resource.?exhausted|"
                          r"out of (?:credits|usage)|insufficient (?:credits|quota)|too many requests|\b429\b", re.I)
NOT_SIGNED_IN = re.compile(r"not logged in|(?:not|isn.t) signed in|authentication error|please (?:run )?/?login|sign in first|401 unauthorized|authentication (?:failed|required)", re.I)
END = ("\n\nWhen you're finished, make your last message the report. If you truly can't go on without an answer or a missing file, "
       "start your last message with BLOCKED: and say exactly what you need.")
AGAIN = ("(This step was started before and cut off. Look at what's already in the folder first, then finish the rest.)\n\n")


def program(name, card=None):
    """Full path of a program, or ''. The card can name another one with "program"."""
    want = os.path.expanduser((card or {}).get("program") or name)
    return shutil.which(want) or next((p for p in (os.path.expanduser(f"~/.local/bin/{want}"),) if os.access(p, os.X_OK)), "")


def run(cmd, cwd, stdin="", timeout=300, step=None, env=None):
    """Run a program to the end. Returns (exit code, output, errors); -1 means it hit the time limit.
    With a step, the board stays fresh and the owner can stop it."""
    try:
        p = subprocess.Popen(cmd, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                             errors="replace", start_new_session=True, env={**os.environ, **(env or {})})
    except OSError as e:
        raise CardError(f"couldn't start {os.path.basename(cmd[0])}: {e}")

    def kill():
        for sig, wait in ((signal.SIGTERM, 8), (signal.SIGKILL, 5)):
            try:
                os.killpg(p.pid, sig)
                return p.communicate(timeout=wait)
            except subprocess.TimeoutExpired:
                continue
            except ProcessLookupError:
                break
        return p.communicate()

    end, first = time.time() + timeout, True
    while True:
        try:
            out, err = p.communicate(input=stdin if first else None, timeout=min(3, max(.1, end - time.time())))
            return p.returncode, out, err
        except subprocess.TimeoutExpired:
            first = False
        if step:
            try:
                step.check_stop()
            except Stopped:
                kill()
                raise
            step.beat()
        if time.time() >= end:
            out, err = kill()
            return -1, out, err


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
