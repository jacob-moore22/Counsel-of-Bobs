"""What the tests share: a person with their own copy, and running the code inside the test itself."""
import importlib
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

CODE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TESTS = os.path.join(CODE, "tests")
sys.path[:0] = [p for p in (TESTS, CODE) if p not in sys.path]
from fake_model import FakeModel  # noqa: E402


def port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def step(sid, task, needs=(), role="worker"):
    return {"id": sid, "title": f"step {sid}", "role": role, "task": task, "needs": list(needs)}


def until(test, seconds=10, what="it"):
    end = time.monotonic() + seconds
    while not test():
        if time.monotonic() > end:
            raise AssertionError(f"waited {seconds}s for {what}")
        time.sleep(0.02)


def running(pid_file):
    """Is the program whose number is in this file still there? One that ended but wasn't cleaned up yet doesn't count."""
    try:
        with open(pid_file) as f, open(f"/proc/{f.read().strip()}/stat") as s:
            return s.read().rpartition(")")[2].split()[0] != "Z"
    except OSError:
        return False


class Person:
    """One person's copy: their own folder, keys, cards and watcher."""

    def __init__(self, name):
        self.name = name
        self.dir = tempfile.mkdtemp(prefix=f"agents_{name}_")
        self.home = tempfile.mkdtemp(prefix=f"home_{name}_")
        os.makedirs(os.path.join(self.home, "Downloads"))
        self.env = {**os.environ, "AGENTS_HOME": self.dir, "AGENTS_KEYS": os.path.join(self.home, ".config/agents/keys.env"), "HOME": self.home}
        self.watcher = None
        with open(os.path.join(self.dir, "config.json"), "w") as f:
            json.dump({"owner": name.capitalize(), "host": f"{name}-pc"}, f)

    def cli(self, *args, ok=True):
        p = subprocess.run([sys.executable, os.path.join(CODE, "agents.py"), *args], env=self.env, capture_output=True, text=True, timeout=120)
        if ok and p.returncode:
            raise AssertionError(f"agents {' '.join(args)} failed:\n{p.stdout}\n{p.stderr}")
        return p.stdout + p.stderr

    def write_card(self, name, **card):
        os.makedirs(os.path.join(self.dir, "cards"), exist_ok=True)
        with open(os.path.join(self.dir, "cards", name + ".json"), "w") as f:
            json.dump({"name": name, **card}, f)

    def card(self, name, model, roles=("lead", "worker"), **more):
        self.write_card(name, **{"harness": "openai_api", "url": f"http://127.0.0.1:{model.port}/v1", "model": model.model, "roles": list(roles),
                                 "priority": 10, "context": model.context, **more})

    def start(self, *command):
        """Start the watcher: the one with short waits, or the command given."""
        ready = os.path.join(self.dir, "data/run/door.json")
        if os.path.exists(ready):
            os.remove(ready)
        self.log = open(os.path.join(self.dir, "watcher.log"), "a")
        self.watcher = subprocess.Popen([sys.executable, *(command or [os.path.join(TESTS, "fast_watch.py")])], env=self.env, stdout=self.log, stderr=self.log)
        self.wait(lambda: os.path.exists(ready), 40, "the watcher to start")
        bad = json.loads(self.read("data/run/sandbox_check.json"))
        if not bad["ok"]:  # no job can run, so say so now
            raise AssertionError(f"the sandbox doesn't work here: {bad['failed']}")

    def stop(self):
        if self.watcher:
            self.watcher.kill()
            self.watcher.wait()
            self.log.close()
            self.watcher = None

    def close(self):
        self.stop()
        shutil.rmtree(self.dir, ignore_errors=True)
        shutil.rmtree(self.home, ignore_errors=True)

    def read(self, path):
        try:
            with open(os.path.join(self.dir, path)) as f:
                return f.read()
        except OSError:
            return ""

    def chat(self, name="everyone"):
        return self.read(f"data/chat/{name}.md")

    def jobs(self):
        out = []
        top = os.path.join(self.dir, "data/jobs")
        for j in sorted(os.listdir(top)) if os.path.isdir(top) else []:
            t = self.read(f"data/jobs/{j}/job.json")
            if t:
                out.append(json.loads(t))
        return sorted(out, key=lambda j: j["at"])

    def work(self, name, job=0):
        return self.read(f"data/jobs/{self.jobs()[job]['id']}/work/{name}")

    def wait(self, test, seconds=60, what="it", fail=lambda: ""):
        """Wait until test() is true. Stops at once when it can't come true any more: fail() says why."""
        end = time.monotonic() + seconds
        while True:
            v = test()
            if v:
                return v
            why = fail()
            if self.watcher and self.watcher.poll() is not None:
                why = "the watcher stopped"
            for chat in ("everyone", "solo"):
                if "I couldn't turn that into a job" in self.chat(chat):
                    why = "the lead's plan was refused"
            if why or time.monotonic() > end:
                raise AssertionError(f"{why or f'waited {seconds}s'}, waiting for {what}\nchat: {self.chat()[-1500:]}\njobs: {json.dumps(self.jobs(), indent=1)[-2500:]}\nlog: {self.read('watcher.log')[-1500:]}")
            time.sleep(0.05)

    def ask(self, plan, to="everyone"):
        self.cli("send", to, "please do this PLAN " + json.dumps(plan))

    def job_done(self, n=1, seconds=60):
        """Wait until n jobs are finished and announced. Returns the newest of them."""
        done = lambda: [j for j in self.jobs() if j["state"] == "DONE" and j.get("told")]
        self.wait(lambda: len(done()) >= n, seconds, f"{n} finished job(s)", lambda: next(("a job got stuck: " + j["note"] for j in self.jobs() if j["state"] == "BLOCKED"), ""))
        return done()[-1]


class Base(unittest.TestCase):
    def setUp(self):
        self.open = []

    def tearDown(self):
        for x in reversed(self.open):
            (x.close if isinstance(x, Person) else x.stop)()

    def person(self, name):
        p = Person(name)
        self.open.append(p)
        return p

    def model(self, **k):
        m = FakeModel(port(), **k)
        self.open.append(m)
        return m


class Inside(Base):
    """Runs the code in this process, on a fresh copy of the modules, because those fix their folders when they're loaded."""

    def setUp(self):
        super().setUp()
        self.p = self.person("ann")
        env = mock.patch.dict(os.environ, self.p.env)
        env.start()
        self.addCleanup(env.stop)
        self.forget()
        self.addCleanup(self.forget)
        for name in ("board", "cards", "cli", "door", "engine", "lead", "lessons", "nodes", "packet", "packs", "projects", "sandbox", "settings", "toolloop", "turns", "watch", "errors"):
            setattr(self, name, importlib.import_module("core." + name))
        self.engine.RETRY_SEC = self.engine.REST_SEC = 0

    @staticmethod
    def forget():
        for name in [n for n in sys.modules if n.split(".")[0] in ("core", "harness")]:
            del sys.modules[name]

    def job(self, task="Do it.", sid="a", **plan):
        return self.engine.create({"title": "J", "steps": [{"id": sid, "title": sid, "task": task}], **plan}, "what was asked", "boss")["id"]

    def run_step(self, jid, sid, card):
        """One step on one card, the way the watcher's thread does it. Returns the step afterwards."""
        self.engine._set(jid, sid, state="RUNNING", card=card)
        self.engine._run(jid, sid, self.cards.get(card))
        job = self.engine.get(jid)
        if job["state"] == "DONE":
            until(lambda: self.engine.get(jid).get("told"), what="the job to be announced")
        return self.engine.step_of(self.engine.get(jid), sid)
