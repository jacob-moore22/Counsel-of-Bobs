"""Your own work goes first on the model you share.

Every request from your cards touches a small file. While it's fresh, friends' requests are told "the owner is using
it", so their jobs pause after the answer they're on and carry on later or on another machine.
"""
import os
import threading
import time

from . import settings as S

HOLD_SEC = 25  # how long after your last request friends wait, so they don't slip in between two steps of your job
KEEP_SEC = 8   # how often that's renewed during one long answer
_FILE = os.path.join(S.RUN, "owner_busy")


def owner_uses_it():
    os.makedirs(S.RUN, exist_ok=True)
    with open(_FILE, "w") as f:
        f.write(str(time.time()))


class Holding:
    """Keep the model yours for as long as something of yours is using it, even through one long answer."""

    def __init__(self, on=True):
        self.on, self.done = on, threading.Event()

    def __enter__(self):
        if self.on:
            owner_uses_it()
            threading.Thread(target=self._keep, daemon=True).start()

    def _keep(self):
        while not self.done.wait(KEEP_SEC):
            owner_uses_it()

    def __exit__(self, *a):
        self.done.set()
        if self.on:
            owner_uses_it()


def owner_busy():
    try:
        return time.time() - os.path.getmtime(_FILE) < HOLD_SEC
    except OSError:
        return False
