"""Tests for the whole thing, with pretend models. No accounts, no graphics card and no Tailscale needed.

  python3 -m unittest discover tests          (about two minutes)

Every test works in its own temporary folder, so your cards, chats and jobs aren't touched.
"""
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request

CODE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(CODE, "tests"))
from fake_model import FakeModel  # noqa: E402


def port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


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

    def card(self, name, model, roles=("lead", "worker"), **more):
        os.makedirs(os.path.join(self.dir, "cards"), exist_ok=True)
        with open(os.path.join(self.dir, "cards", name + ".json"), "w") as f:
            json.dump({"name": name, "harness": "openai_api", "url": f"http://127.0.0.1:{model.port}/v1", "model": model.model, "roles": list(roles),
                       "priority": 10, "context": model.context, **more}, f)

    def start(self):
        self.log = open(os.path.join(self.dir, "watcher.log"), "a")
        self.watcher = subprocess.Popen([sys.executable, os.path.join(CODE, "agents.py"), "watch"], env=self.env, stdout=self.log, stderr=self.log)
        self.wait(lambda: os.path.exists(os.path.join(self.dir, "data/run/door.json")), 40, "the watcher to start")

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
        return out

    def wait(self, test, seconds=60, what="it"):
        end = time.time() + seconds
        while time.time() < end:
            v = test()
            if v:
                return v
            time.sleep(0.3)
        raise AssertionError(f"waited {seconds}s for {what}\nchat: {self.chat()[-1500:]}\njobs: {json.dumps(self.jobs(), indent=1)[-2500:]}\nlog: {self.read('watcher.log')[-1500:]}")

    def ask(self, plan, to="everyone"):
        self.cli("send", to, "please do this PLAN " + json.dumps(plan))

    def job_done(self, n=1, seconds=90):
        self.wait(lambda: len([j for j in self.jobs() if j["state"] == "DONE" and j.get("told")]) >= n, seconds, f"{n} finished job(s)")
        return [j for j in self.jobs() if j["state"] == "DONE"][-1]


def step(sid, task, needs=(), role="worker"):
    return {"id": sid, "title": f"step {sid}", "role": role, "task": task, "needs": list(needs)}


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


class OnePerson(Base):
    def test_starts_empty(self):
        p = self.person("ann")
        self.assertIn("No cards yet", p.cli("cards"))
        self.assertIn("No cards yet", p.cli("--once"))
        p.start()
        self.assertIsNone(p.watcher.poll())

    def test_job_with_review_files_and_lessons(self):
        p, m, r = self.person("ann"), self.model(), self.model(model="fake-review")
        p.card("bob", m)
        p.card("rev", r, roles=["reviewer"], priority=30)
        with open(os.path.join(p.home, "Downloads", "in.txt"), "w") as f:
            f.write("hello input")
        p.start()
        p.ask({"say": "On it.", "job": {"title": "Copy it", "pack": "general", "files": ["~/Downloads/in.txt"],
                                       "steps": [step("a", "DO cat in.txt > out.txt\nDO cat out.txt"), step("b", "DO wc -c out.txt > size.txt", ["a"])]}})
        j = p.job_done()
        self.assertEqual([s["card"] for s in j["steps"]], ["bob", "bob", "rev"])
        self.assertEqual(p.read(f"data/jobs/{j['id']}/work/out.txt"), "hello input")
        self.assertIn("Rev checked it: PASS", p.chat())
        self.assertIn("hello input", json.dumps(m.requests))
        self.assertIn("Copy it", p.read(f"data/jobs/{j['id']}/steps/a/sent.md"))
        self.assertIn("always check the totals", p.read("data/lessons/inbox.md") + p.read("data/lessons/LESSONS.md"))
        sent_to_b = p.read(f"data/jobs/{j['id']}/steps/b/sent.md")
        self.assertIn("Finished all of it, 2 commands", sent_to_b)  # the report of the step it needs

    def test_one_card_does_it_all_and_says_nobody_checked(self):
        p, m = self.person("ann"), self.model()
        p.card("solo", m, roles=["lead"])
        p.start()
        p.ask({"job": {"title": "Alone", "steps": [step("a", "DO echo hi > a.txt")]}}, to="solo")
        p.job_done()
        self.assertIn("Nobody else checked this work", p.chat("solo"))

    def test_review_sends_it_back_once(self):
        p, m, r = self.person("ann"), self.model(), self.model(verdict="FIX")
        p.card("bob", m)
        p.card("rev", r, roles=["reviewer"])
        p.start()
        p.ask({"job": {"title": "Fixable", "steps": [step("a", "DO echo hi > a.txt")]}})
        j = p.job_done()
        self.assertEqual([s["id"] for s in j["steps"]], ["a", "review1", "fix1", "review2"])
        self.assertIn("after one round of fixes", p.chat())

    def test_stuck_step_carries_on_with_the_answer(self):
        p, m, w = self.person("ann"), self.model(), self.model(model="w")
        p.card("lead", m, roles=["lead"])
        p.card("bob", w, roles=["worker"])
        p.start()
        p.ask({"job": {"title": "Ask", "steps": [step("a", "ASKFIRST")]}})
        p.wait(lambda: "which color?" in p.chat(), what="the question")
        p.cli("send", "bob", "the answer is blue")
        p.job_done()
        self.assertIn("carrying on", p.chat("bob"))

    def test_restart_in_the_middle(self):
        p, m = self.person("ann"), self.model(delay=1.0)
        p.card("bob", m)
        p.start()
        p.ask({"job": {"title": "Long", "steps": [step("a", "\n".join(f"DO echo {i} >> n.txt" for i in range(6)))]}})
        p.wait(lambda: any(j["steps"][0]["state"] == "RUNNING" for j in p.jobs()) and "3" in p.read(f"data/jobs/{p.jobs()[0]['id']}/work/n.txt"), what="the step to get going")
        p.stop()
        p.start()
        j = p.job_done()
        self.assertEqual(p.read(f"data/jobs/{j['id']}/work/n.txt").split(), [str(i) for i in range(6)])  # nothing lost, nothing twice

    def test_backup_takes_over_when_a_server_is_off(self):
        p, m, off, back = self.person("ann"), self.model(), self.model(model="first"), self.model(model="second")
        p.card("lead", m, roles=["lead"])
        p.card("cheap", off, roles=["worker"], priority=10)
        p.card("backup", back, roles=["worker"], priority=50)
        off.stop()
        self.open.remove(off)
        p.start()
        p.ask({"job": {"title": "Move on", "steps": [step("a", "DO echo hi > a.txt")]}})
        self.assertEqual(p.job_done()["steps"][0]["card"], "backup")

    def test_stop_a_job(self):
        p, m = self.person("ann"), self.model(delay=0.5)
        p.card("bob", m)
        p.start()
        p.ask({"job": {"title": "Endless", "steps": [step("a", "\n".join(f"DO echo {i} >> n.txt" for i in range(200)))]}})
        p.wait(lambda: any(j["steps"][0]["state"] == "RUNNING" for j in p.jobs()), what="the step to start")
        p.cli("send", "everyone", "/stop")
        p.wait(lambda: p.jobs()[0]["state"] == "STOPPED" and p.jobs()[0]["steps"][0]["state"] == "STOPPED", what="the job to stop")

    def test_project_keeps_its_folder_and_jobs_wait_their_turn(self):
        p, m = self.person("ann"), self.model()
        p.card("bob", m)
        repo = os.path.join(p.home, "code", "app")
        os.makedirs(repo)
        p.cli("project", "add", "app", repo, "my app")
        p.start()
        for i in (1, 2):
            p.ask({"job": {"title": f"Change {i}", "pack": "coding", "project": "app", "steps": [step("a", f"DO echo {i} >> log.txt\nDO test ! -e {p.dir}/config.json")]}})
            p.wait(lambda: len(p.jobs()) == i, what=f"job {i} to start")
        p.job_done(2)
        with open(os.path.join(repo, "log.txt")) as f:
            self.assertEqual(f.read().split(), ["1", "2"])
        self.assertIn("own folder", p.cli("project", "add", "bad", p.home, ok=False))


class TwoPeople(Base):
    def pair(self, **k):
        """Ann and Ben, each with a model and a watcher, sharing with each other."""
        out = []
        for name, other in (("ann", "ben"), ("ben", "ann")):
            p, m = self.person(name), self.model(model=f"{name}-model", **k)
            p.card("bob", m, roles=["lead", "worker"])
            p.model, p.port = m, port()
            p.cli("share", "on", "bob")
            f = os.path.join(p.dir, "data/share.json")
            with open(f) as h:
                d = json.load(h)
            with open(f, "w") as h:
                json.dump({**d, "port": p.port}, h)
            p.invite = next(l for l in p.cli("invite", other, "--address", "127.0.0.1").splitlines() if l.startswith("agents1."))
            out.append(p)
        for p in out:
            p.start()
        out[0].wait(lambda: all('"open": true' in p.read("data/run/door.json") for p in out), what="both doors")
        out[0].cli("remote", "add", out[1].invite, "--name", "ben")
        out[1].cli("remote", "add", out[0].invite, "--name", "ann")
        for p in out:
            p.wait(lambda: '"state": "free"' in p.read("data/run/nodes.json"), 40, "the friend's machine to show up")
        return out

    def test_both_ways_at_once(self):
        ann, ben = self.pair()
        for p in (ann, ben):
            self.assertIn("free", p.cli("remote"))
            p.cli("pack", "share", "general")
            p.cli("set", "bob", "roles=lead", "priority=90")  # so the work goes to Remote
        for p in (ann, ben):
            p.ask({"job": {"title": "Shared", "steps": [step("a", f"DO echo made-by-{p.name} > a.txt")]}})
        for p, friend in ((ann, ben), (ben, ann)):
            j = p.job_done(seconds=150)
            self.assertEqual((j["steps"][0]["card"], j["steps"][0]["node"]), ("remote", friend.name))
            self.assertEqual(p.read(f"data/jobs/{j['id']}/work/a.txt").strip(), f"made-by-{p.name}")  # the file is made at home
            self.assertFalse([1 for x in friend.jobs() if "Shared" in x["title"] and x["asked"].count(p.name + " ")])
            self.assertIn(f"made-by-{p.name}", json.dumps(friend.model.requests))
            self.assertIn(p.name, friend.read("data/share_log.csv"))
            self.assertNotIn("made-by", friend.read("data/share_log.csv"))  # prompts are never written down

    def test_private_pack_never_leaves(self):
        ann, ben = self.pair()
        ann.cli("set", "bob", "priority=90")
        seen = len(ben.model.requests)
        ann.ask({"job": {"title": "Secret", "steps": [step("a", "DO echo topsecret > a.txt")]}})
        self.assertEqual(ann.job_done()["steps"][0]["card"], "bob")
        self.assertEqual(len(ben.model.requests), seen)
        ann.cli("pack", "share", "coding")
        repo = os.path.join(ann.home, "repo")
        os.makedirs(repo)
        ann.cli("project", "add", "app", repo)  # projects start private too, even in a shared pack
        ann.ask({"job": {"title": "Secret two", "pack": "coding", "project": "app", "steps": [step("a", "DO echo topsecret > a.txt")]}})
        ann.job_done(2)
        self.assertNotIn("topsecret", json.dumps(ben.model.requests))

    def test_parts_run_on_both_machines(self):
        ann, ben = self.pair(delay=0.6)
        ann.cli("pack", "share", "book")
        parts = [step(f"c{i}", f"DO echo chapter {i} > c{i}.md\nDO sleep 1") for i in range(4)]
        ann.ask({"job": {"title": "Book", "pack": "book", "steps": parts + [step("all", "DO cat c0.md c1.md c2.md c3.md > book.md", [x["id"] for x in parts])]}})
        j = ann.job_done(seconds=150)
        self.assertEqual({s["card"] for s in j["steps"] if s["id"].startswith("c")}, {"bob", "remote"})
        self.assertEqual(len(ann.read(f"data/jobs/{j['id']}/work/book.md").splitlines()), 4)

    def test_machine_drops_out_and_the_step_comes_home(self):
        ann, ben = self.pair(delay=0.7)
        ann.cli("pack", "share", "general")
        ann.cli("set", "bob", "priority=90", "roles=lead,worker")
        ann.ask({"job": {"title": "Drop", "steps": [step("a", "\n".join(f"DO echo {i} >> n.txt" for i in range(8)))]}})
        ann.wait(lambda: ann.jobs() and "2" in ann.read(f"data/jobs/{ann.jobs()[0]['id']}/work/n.txt"), 60, "the remote step to get going")
        self.assertEqual(ann.jobs()[0]["steps"][0]["card"], "remote")
        ben.stop()
        j = ann.job_done(seconds=280)
        self.assertEqual(j["steps"][0]["card"], "bob")
        self.assertEqual(ann.read(f"data/jobs/{j['id']}/work/n.txt").split(), [str(i) for i in range(8)])

    def test_owner_goes_first(self):
        ann, ben = self.pair(delay=0.5)
        ann.cli("pack", "share", "general")
        ann.cli("set", "bob", "priority=90", "roles=lead")
        ben.ask({"job": {"title": "Bens own", "steps": [step("a", "\n".join(f"DO echo {i} >> n.txt" for i in range(24)))]}})
        ben.wait(lambda: any(j["steps"][0]["state"] == "RUNNING" for j in ben.jobs()), what="Ben's own job")
        ann.wait(lambda: '"state": "owner"' in ann.read("data/run/nodes.json"), 40, "Ann to see that Ben is using it")
        ann.ask({"job": {"title": "Anns", "steps": [step("a", "DO echo hi > a.txt")]}})
        ben.job_done()
        mine = [i for i, r in enumerate(ben.model.requests) if r.get("tools") and "Bens own" in json.dumps(r)]
        hers = [i for i, r in enumerate(ben.model.requests) if r.get("tools") and "Anns" in json.dumps(r)]
        self.assertTrue(all(h > mine[-1] for h in hers))


class TheDoor(Base):
    def setUp(self):
        super().setUp()
        self.p, self.m = self.person("ann"), self.model()
        self.p.card("bob", self.m)
        self.p.cli("share", "on", "bob")
        f = os.path.join(self.p.dir, "data/share.json")
        self.port = port()
        with open(f) as h:
            d = json.load(h)
        with open(f, "w") as h:
            json.dump({**d, "port": self.port}, h)
        code = next(l for l in self.p.cli("invite", "ben", "--address", "127.0.0.1").splitlines() if l.startswith("agents1."))
        import base64
        self.key = json.loads(base64.urlsafe_b64decode(code[8:] + "==="))["k"]
        self.p.start()
        self.p.wait(lambda: '"open": true' in self.p.read("data/run/door.json"), what="the door")

    def call(self, path, body=None, key=None):
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", json.dumps(body).encode() if body is not None else None,
                                     {"Authorization": "Bearer " + (self.key if key is None else key)})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    def test_what_gets_through(self):
        hi = {"messages": [{"role": "user", "content": "hi"}]}
        self.assertEqual(self.call("/v1/node")[0], 200)
        self.assertEqual(self.call("/v1/chat/completions", hi)[0], 200)
        self.assertEqual(self.call("/v1/node", key="wrong")[0], 401)
        self.assertEqual(self.call("/v1/chat/completions", hi, key="")[0], 401)
        for path in ("/", "/v1/models", "/../config.json", "/data/chat/bob.md", "/api/v0/models"):
            self.assertEqual(self.call(path)[0], 404, path)
        self.assertEqual(self.call("/v1/completions", hi)[0], 404)
        self.call("/v1/chat/completions", {**hi, "model": "some-other-model", "stream": True, "plugins": ["x"], "max_tokens": 10 ** 9})
        got = self.m.requests[-1]
        self.assertEqual((got["model"], got["stream"], "plugins" in got, got["max_tokens"]), ("fake-7b", False, False, 16000))
        for bad in ({}, {"messages": []}, {"messages": [{"role": "root", "content": "x"}]}, {"messages": ["x"]},
                    {"messages": [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": "http://192.168.1.1/admin"}}]}]},
                    {"messages": [{"role": "user", "content": [{"type": "file", "path": "/etc/passwd"}]}]}):
            n = len(self.m.requests)
            self.assertEqual(self.call("/v1/chat/completions", bad)[0], 400, bad)
            self.assertEqual(len(self.m.requests), n)

    def test_turning_it_off(self):
        self.p.cli("uninvite", "ben")
        self.assertEqual(self.call("/v1/node")[0], 401)
        self.p.cli("share", "off")
        self.p.wait(lambda: '"open": false' in self.p.read("data/run/door.json"), what="the door to close")
        with self.assertRaises(OSError):
            urllib.request.urlopen(f"http://127.0.0.1:{self.port}/v1/node", timeout=5)

    def test_only_your_own_model_can_be_shared(self):
        os.environ["AGENTS_HOME"] = self.p.dir
        sys.path.insert(0, CODE)
        from core import cards
        base = {"harness": "openai_api", "url": "http://127.0.0.1:1234/v1", "model": "m"}
        self.assertEqual(cards.why_not_shareable(base), "")
        self.assertEqual(cards.why_not_shareable({**base, "url": "http://192.168.1.50:1234/v1"}), "")
        for bad in ({"harness": "claude_code"}, {"harness": "codex"}, {"harness": "antigravity"}, {"harness": "command", "work_cmd": "x"}, {"harness": "remote"},
                    {"key_name": "OPENROUTER_API_KEY"}, {"url": "https://openrouter.ai/api/v1"}, {"url": "http://8.8.8.8/v1"}, {"url": "http://100.101.1.2:8790/v1"},
                    {"url": "http://user:pw@127.0.0.1/v1"}, {"model": "gpt-oss:120b-cloud"}, {"url": "http://friend.tail1234.ts.net:8790/v1"}):
            self.assertNotEqual(cards.why_not_shareable({**base, **bad}), "", bad)
        # editing the shared card into something paid closes the door by itself
        self.p.cli("set", "bob", "url=https://openrouter.ai/api/v1", "key_name=OPENROUTER_API_KEY")
        self.p.wait(lambda: '"open": false' in self.p.read("data/run/door.json"), what="the door to close")


class Parts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp(prefix="agents_parts_")
        os.environ["AGENTS_HOME"], os.environ["AGENTS_KEYS"] = cls.dir, os.path.join(cls.dir, "keys.env")
        sys.path.insert(0, CODE)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.dir, ignore_errors=True)

    def test_lead_answers(self):
        from core import lead
        plan = '{"say": "Using general.", "job": {"title": "x", "steps": [{"task": "do\nit"}]}}'
        for text in (plan, f"Sure!\n```json\n{plan}\n```", f"Here it is: {plan}"):
            say, d = lead.parse(text)
            self.assertEqual((say, d["job"]["title"]), ("Using general.", "x"))
        self.assertEqual(lead.parse("just talking {like this}"), ("just talking {like this}", None))
        self.assertTrue(lead.looks_like_plan('{"job": {"steps": [}'))

    def test_bad_plans(self):
        from core import engine
        ok = lambda **k: {"steps": [step("a", "x"), step("b", "y", ["a"])], **k}
        self.assertEqual(engine.plan_problems(ok()), "")
        self.assertIn("circle", engine.plan_problems({"steps": [step("a", "x", ["b"]), step("b", "y", ["a"])]}))
        self.assertIn("no pack", engine.plan_problems(ok(pack="nope")))
        self.assertIn("no project", engine.plan_problems(ok(project="nope")))
        for f in ("/etc/passwd", "~/.ssh/id_rsa", "~/Downloads/../.bashrc", "~/Downloads/.hidden/x"):
            self.assertIn("jobs can take files from", engine.plan_problems(ok(files=[f])), f)

    def test_sandbox(self):
        from core import sandbox
        self.assertEqual(sandbox.selftest()["failed"], [])

    def test_no_personal_files_are_tracked(self):
        with open(os.path.join(CODE, ".gitignore")) as f:
            ignored = f.read().split()
        for x in ("config.json", "cards/*.json", "my-packs/", "my-rules.md", "data/"):
            self.assertIn(x, ignored)


if __name__ == "__main__":
    unittest.main()
