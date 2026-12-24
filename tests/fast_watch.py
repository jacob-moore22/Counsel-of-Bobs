"""The real watcher with short waits, for the tests. Only the numbers differ from `agents watch`.
test_waits.py checks the real numbers, and test_starts_empty runs the watcher the normal way."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from core import engine, turns, watch  # noqa: E402
from harness import remote  # noqa: E402

watch.POLL_SEC, watch.NODES_SEC = 0.05, 0.25
engine.RETRY_SEC, engine.REST_SEC = 0.2, 3
turns.HOLD_SEC, turns.KEEP_SEC = 2, 0.5
remote.PATIENCE_SEC, remote.AGAIN_SEC = 3, 0.25

if __name__ == "__main__":
    watch.main()
