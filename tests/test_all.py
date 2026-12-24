"""Tests for the whole thing, with pretend models. No accounts, no graphics card and no Tailscale needed.

  python3 -m unittest discover tests          (under a minute)

Every test works in its own temporary folder, so your cards, chats and jobs aren't touched. This file runs whole jobs
through the watcher. test_prompts.py checks what each card is sent, test_bugs.py keeps fixed bugs fixed, and
test_waits.py checks the real waiting times.
"""
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from unittest import mock

from fake_model import text_of
from helpers import CODE, Base, Inside, port, step


def count(n, name="n.txt"):
    """A task that writes 0 to n-1, one command each."""
    return "\n".join(f"DO echo {i} >> {name}" for i in range(n))


class OnePerson(Base):
    def test_starts_empty(self):
        p = self.person("ann")
        self.assertIn("No cards yet", p.cli("cards"))
        self.assertIn("No cards yet", p.cli("--once"))
        p.start(os.path.join(CODE, "agents.py"), "watch")  # the real command, with the real waits
        first = p.read("data/run/watcher_alive")
        p.wait(lambda: p.read("data/run/watcher_alive") > first, 10, "the watcher to come round again")
        self.assertIn("watcher on", p.cli("--once"))

    def test_job_with_review_files_and_lessons(self):
        p, m, r = self.person("ann"), self.model(), self.model(model="fake-review")
        p.card("bob", m)
        p.card("rev", r, roles=["reviewer"], priority=30)
        with open(os.path.join(p.home, "Downloads", "in.txt"), "w") as f:
            f.write("hello input")
        p.start()
        p.ask({"say": "On it.", "job": {"title": "Copy it", "pack": "general", "files": ["~/Downloads/in.txt"],
                                       "steps": [step("a", "DO cat in.txt > out.txt\nDO cat out.txt"), step("b", "DO wc -c < out.txt > size.txt", ["a"])]}})
        j = p.job_done()
        self.assertEqual([(s["card"], s["state"]) for s in j["steps"]], [("bob", "DONE"), ("bob", "DONE"), ("rev", "DONE")])
        self.assertEqual((p.work("in.txt"), p.work("out.txt"), p.work("size.txt").strip()), ("hello input", "hello input", "11"))
        self.assertIn("Rev checked it: PASS", p.chat())
        self.assertIn("Bob: Copy it: done.\nAll steps are finished.", p.chat())  # with more than one step the lead sums it up
        self.assertTrue(any("\nhello input\n" in t + "\n" for t in m.texts()))  # what a command prints goes back to the model
        self.assertIn("Copy it", p.read(f"data/jobs/{j['id']}/steps/a/sent.md"))
        self.assertIn("always check the totals", p.read("data/lessons/inbox.md") + p.read("data/lessons/LESSONS.md"))
        report = "Finished all of it, 2 commands"  # what step a said
        self.assertNotIn(report, p.read(f"data/jobs/{j['id']}/steps/a/sent.md"))
        self.assertIn(report, p.read(f"data/jobs/{j['id']}/steps/b/sent.md"))  # the step that needs it gets it
        for want in (report, "Finished all of it, 1 commands", "in.txt", "size.txt"):  # and the reviewer gets everything
            self.assertIn(want, r.texts()[-1])

    def test_one_card_does_it_all_and_says_nobody_checked(self):
        p, m = self.person("ann"), self.model()
        p.card("solo", m, roles=["lead"])
        p.start()
        p.ask({"job": {"title": "Alone", "steps": [step("a", "DO echo hi > a.txt")]}}, to="solo")
        j = p.job_done()
        self.assertEqual(([s["id"] for s in j["steps"]], p.work("a.txt")), (["a"], "hi\n"))
        self.assertIn("Nobody else checked this work", p.chat("solo"))
        self.assertNotIn("checked it", p.chat("solo"))

    def test_review_sends_it_back_once(self):
        """One round of fixes, whether the second review passes or still finds something."""
        for verdict, says, not_ in (("FIX", "Rev checked it: PASS after one round of fixes", "still has open points"),
                                    ("ALWAYS-FIX", "Rev checked it and still has open points", "PASS")):
            with self.subTest(verdict=verdict):
                p, m, r = self.person("ann"), self.model(), self.model(verdict=verdict)
                p.card("bob", m)
                p.card("rev", r, roles=["reviewer"])
                p.start()
                p.ask({"job": {"title": "Fixable", "steps": [step("a", "DO echo hi > a.txt")]}})
                j = p.job_done()
                self.assertEqual([(s["id"], s["card"]) for s in j["steps"]], [("a", "bob"), ("review1", "rev"), ("fix1", "bob"), ("review2", "rev")])
                self.assertIn("VERDICT: FIX\nLooked at everything.", p.read(f"data/jobs/{j['id']}/steps/fix1/sent.md"))  # it's told what to fix
                self.assertIn("### Fix what the review found (by bob)", p.read(f"data/jobs/{j['id']}/steps/review2/sent.md"))
                self.assertIn(says, p.chat())
                self.assertNotIn(not_, p.chat())

    def test_stuck_step_carries_on_with_the_answer(self):
        p, m, w = self.person("ann"), self.model(), self.model(model="w")
        p.card("lead", m, roles=["lead"])
        p.card("bob", w, roles=["worker"])
        p.start()
        p.ask({"job": {"title": "Ask", "steps": [step("a", "DO echo one >> a.txt\nASKFIRST")]}})
        p.wait(lambda: "which color?" in p.chat(), what="the question")
        self.assertEqual(p.jobs()[0]["state"], "BLOCKED")
        n = len(w.requests)
        p.cli("send", "bob", "the answer is blue")
        p.wait(lambda: "carrying on" in p.chat("bob"), what="the card to take the answer")
        p.job_done()
        got = w.requests[n]["messages"]  # the same conversation, with the answer behind the question
        self.assertEqual([(m["role"], m["content"]) for m in got[-2:]], [("assistant", "BLOCKED: which color?"), ("user", "the answer is blue")])
        self.assertEqual(p.work("a.txt"), "one\n")

    def test_restart_in_the_middle(self):
        p, m = self.person("ann"), self.model()
        p.card("bob", m)
        p.start()
        middle = m.pause(after="echo 3 >> n.txt")  # it has run 0 to 3
        p.ask({"job": {"title": "Long", "steps": [step("a", count(6))]}})
        middle.wait()
        self.assertEqual(p.work("n.txt").split(), ["0", "1", "2", "3"])
        p.stop()
        middle.go.set()
        self.assertEqual(p.jobs()[0]["steps"][0]["state"], "RUNNING")
        p.start()
        p.job_done()
        self.assertEqual(p.work("n.txt").split(), [str(i) for i in range(6)])  # nothing lost, nothing twice

    def test_backup_takes_over_when_a_server_is_off(self):
        p, m, first, back = self.person("ann"), self.model(), self.model(model="first"), self.model(model="second")
        p.card("lead", m, roles=["lead"])
        p.card("cheap", first, roles=["worker"], priority=10)
        p.card("backup", back, roles=["worker"], priority=50)
        p.start()
        p.ask({"job": {"title": "First", "steps": [step("a", "DO echo hi > a.txt")]}})
        self.assertEqual(p.job_done()["steps"][0]["card"], "cheap")  # while it's there, it goes first
        first.stop()
        self.open.remove(first)
        p.ask({"job": {"title": "Move on", "steps": [step("a", "DO echo hi > a.txt")]}})
        s = p.job_done(2)["steps"][0]
        self.assertEqual((s["card"], list(s["resting"])), ("backup", ["cheap"]))  # it was tried first
        self.assertEqual(p.work("a.txt", 1), "hi\n")

    def test_stop_a_job(self):
        p, m = self.person("ann"), self.model()
        p.card("bob", m)
        p.start()
        middle = m.pause(after="echo 2 >> n.txt")
        p.ask({"job": {"title": "Endless", "steps": [step("a", count(50)), step("b", "DO echo no > b.txt", ["a"])]}})
        middle.wait()
        p.cli("send", "everyone", "/stop")
        p.wait(lambda: p.jobs()[0]["state"] == "STOPPED", what="the job to stop")
        n = len(m.requests)
        middle.go.set()  # the model answers with one more command
        p.wait(lambda: p.jobs()[0]["steps"][0]["state"] == "STOPPED", what="the step to stop")
        time.sleep(0.5)  # ten rounds of the watcher
        self.assertLessEqual(len(p.work("n.txt").split()), 4)
        self.assertEqual((len(m.requests), p.jobs()[0]["steps"][1]["state"], p.work("b.txt")), (n, "TODO", ""))
        self.assertIn(f"Stopped {p.jobs()[0]['id']}.", p.chat())

    def test_stop_from_the_shell_stops_the_running_step(self):
        """`agents stop` is a program of its own. It ends the command that's running too."""
        p, m = self.person("ann"), self.model()
        p.card("bob", m)
        p.start()
        p.ask({"job": {"title": "Endless", "steps": [step("a", "DO echo x > started; sleep 4; echo x > late\nDO echo x > next")]}})
        p.wait(lambda: p.jobs() and p.work("started"), what="the command to run")
        begun, n = time.monotonic(), len(m.requests)
        p.cli("stop", p.jobs()[0]["id"])
        p.wait(lambda: p.jobs()[0]["steps"][0]["state"] == "STOPPED", 3, "the step to stop")
        self.assertEqual(p.jobs()[0]["state"], "STOPPED")
        time.sleep(max(0, begun + 4.3 - time.monotonic()))
        self.assertEqual((p.work("late"), p.work("next"), len(m.requests)), ("", "", n))

    def test_command_line_agents_get_their_settings(self):
        p = self.person("ann")
        fake, seen, conf = (os.path.join(p.home, n) for n in ("fake", "seen", "local.json"))
        with open(fake, "w") as f:  # stands in for claude and codex: notes its arguments and answers the way each one does
            f.write(f'#!/bin/sh\nprintf "%s\\n" "$@" > {seen}\nwhile [ $# -gt 0 ]; do [ "$1" = -o ] && echo ok > "$2"; shift; done\necho \'{{"result": "ok"}}\'\n')
        os.chmod(fake, 0o755)
        p.write_card("cx", harness="codex", effort="low", program=fake, roles=["worker"])
        p.write_card("cc", harness="claude_code", settings=conf, program=fake, roles=["worker"])
        self.assertIn("works", p.cli("test", "cx"))
        self.assertIn('-c\nmodel_reasoning_effort="low"\n', p.read(seen))
        os.remove(seen)
        self.assertIn("isn't there", p.cli("test", "cc"))
        self.assertEqual(p.read(seen), "")  # it never ran, so it can't have used the normal plan
        with open(conf, "w") as f:
            f.write("{}")
        self.assertIn("works", p.cli("test", "cc"))
        self.assertIn(f"--settings\n{conf}\n", p.read(seen))

    def test_project_keeps_its_folder_and_jobs_wait_their_turn(self):
        p, m = self.person("ann"), self.model()
        p.card("bob", m, parallel=2)
        p.card("sue", m, roles=["worker"])  # there's room for both jobs, so only the project makes one wait
        repo = os.path.join(p.home, "code", "app")
        os.makedirs(repo)
        p.cli("project", "add", "app", repo, "my app")
        p.start()
        middle = m.pause(after="echo 1 >> log.txt")
        for i in (1, 2):
            p.ask({"job": {"title": f"Change {i}", "pack": "coding", "project": "app",
                           "steps": [step("a", f"DO echo {i} >> log.txt\nDO cat {p.dir}/config.json > seen.txt; echo {i} >> log.txt")]}})
            p.wait(lambda: len(p.jobs()) == i, what=f"job {i} to start")
        middle.wait()
        p.wait(lambda: "waiting for the job before it in this project" in p.jobs()[1]["note"], what="the second job to wait")
        self.assertEqual(p.jobs()[1]["steps"][0]["state"], "TODO")
        middle.go.set()
        p.job_done(2)
        with open(os.path.join(repo, "log.txt")) as f:
            self.assertEqual(f.read().split(), ["1", "1", "2", "2"])
        self.assertEqual(p.read(os.path.join(repo, "seen.txt")), "")  # the board itself can't be read from there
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
        held = [friend.model.pause(lambda t, p=p: f"DO echo made-by-{p.name}" in t and "You are Remote" in t) for p, friend in ((ann, ben), (ben, ann))]
        for p in (ann, ben):
            p.ask({"job": {"title": "Shared", "steps": [step("a", f"DO echo made-by-{p.name} > a.txt")]}})
        for h in held:
            h.wait()  # both machines are on the other one's step at the same time
        for h in held:
            h.go.set()
        for p, friend in ((ann, ben), (ben, ann)):
            j = p.job_done()
            self.assertEqual((j["steps"][0]["card"], j["steps"][0]["node"]), ("remote", friend.name))
            self.assertEqual(p.work("a.txt"), f"made-by-{p.name}\n")  # the file is made at home
            self.assertEqual(len(friend.jobs()), 1)  # its own one: the step isn't a job over there
            self.assertRegex(friend.read("data/share_log.csv"), rf"(?m)^[^,]+,{p.name},\d+,[1-9]\d*,50$")
            self.assertNotIn("made-by", friend.read("data/share_log.csv"))  # prompts are never written down

    def test_private_pack_never_leaves(self):
        ann, ben = self.pair()
        ann.cli("set", "bob", "priority=90")  # so whatever may go to Ben does
        repo = os.path.join(ann.home, "repo")
        os.makedirs(repo)
        ann.cli("project", "add", "app", repo)
        ask = lambda n, **k: ann.ask({"job": {"title": f"Job {n}", **k, "steps": [step("a", f"DO echo secret-{n} > a.txt")]}})
        card = lambda n: (ann.job_done(n)["steps"][0]["card"], f"secret-{n}" in "".join(ben.model.texts()))
        ask(1)
        self.assertEqual(card(1), ("bob", False))  # packs start private
        self.assertEqual(ben.model.requests, [])
        ann.cli("pack", "share", "coding")
        ask(2, pack="coding", project="app")
        self.assertEqual(card(2), ("bob", False))  # projects start private too, even in a shared pack
        ann.cli("project", "share", "app")
        ann.wait(lambda: '"state": "free"' in ann.read("data/run/nodes.json"), what="Ben's machine")
        ask(3, pack="coding", project="app")
        self.assertEqual(card(3), ("remote", True))  # so it would have gone there

    def test_parts_run_on_both_machines(self):
        ann, ben = self.pair()
        ann.cli("pack", "share", "book")
        held = [p.model.pause(lambda t: "DO echo chapter" in t and "PLAN" not in t.split("## The whole job")[0]) for p in (ann, ben)]
        parts = [step(f"c{i}", f"DO echo chapter {i} > c{i}.md") for i in range(4)]
        ann.ask({"job": {"title": "Book", "pack": "book", "steps": parts + [step("all", "DO cat c0.md c1.md c2.md c3.md > book.md", [x["id"] for x in parts])]}})
        for h in held:
            h.wait()  # a chapter on each machine, at the same time
        states = {s["id"]: s["state"] for s in ann.jobs()[0]["steps"]}
        self.assertEqual((sum(s == "RUNNING" for s in states.values()), states["all"]), (2, "TODO"))
        for h in held:
            h.go.set()
        j = ann.job_done()
        self.assertEqual({s["card"] for s in j["steps"] if s["id"].startswith("c")}, {"bob", "remote"})
        self.assertEqual(ann.work("book.md").splitlines(), [f"chapter {i}" for i in range(4)])

    def test_machine_drops_out_and_the_step_comes_home(self):
        ann, ben = self.pair()
        ann.cli("pack", "share", "general")
        ann.cli("set", "bob", "priority=90", "roles=lead,worker")
        middle = ben.model.pause(after="echo 2 >> n.txt")
        ann.ask({"job": {"title": "Drop", "steps": [step("a", count(8))]}})
        middle.wait()
        self.assertEqual(ann.jobs()[0]["steps"][0]["card"], "remote")
        self.assertEqual(ann.work("n.txt").split(), ["0", "1", "2"])
        ben.stop()
        j = ann.job_done()
        self.assertEqual(j["steps"][0]["card"], "bob")
        self.assertEqual(ann.work("n.txt").split(), [str(i) for i in range(8)])  # it carried on where the other one was
        self.assertIn("isn't answering", ann.read(f"data/jobs/{j['id']}/steps/a/log.md"))

    def test_owner_goes_first(self):
        ann, ben = self.pair()
        ann.cli("pack", "share", "general")
        ann.cli("set", "bob", "priority=90", "roles=lead")
        middle = ben.model.pause(after="echo 1 >> n.txt")
        ben.ask({"job": {"title": "Bens own", "steps": [step("a", count(6))]}})
        middle.wait()
        ann.wait(lambda: '"state": "owner"' in ann.read("data/run/nodes.json"), 40, "Ann to see that Ben is using it")
        ann.ask({"job": {"title": "Anns", "steps": [step("a", "DO echo hi > a.txt")]}})
        ann.wait(lambda: ann.jobs() and "waiting for a free card" in ann.jobs()[0]["note"], what="Ann's step to wait")
        middle.go.set()
        ben.job_done()
        self.assertEqual(ann.job_done()["steps"][0]["node"], "ben")
        whose = ["ben" if "Bens own" in text_of(r) else "ann" for r in ben.model.requests if r.get("tools")]
        self.assertEqual(whose, ["ben"] * 7 + ["ann"] * 2)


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
            with e:
                return e.code, json.loads(e.read() or b"{}")

    def test_what_gets_through(self):
        hi = {"messages": [{"role": "user", "content": "hi"}]}
        self.assertEqual(self.call("/v1/node")[0], 200)
        self.assertEqual(self.call("/v1/chat/completions", hi)[0], 200)
        n = len(self.m.requests)
        begun = time.monotonic()
        self.assertEqual(self.call("/v1/node", key="wrong")[0], 401)
        self.assertGreater(time.monotonic() - begun, 0.9)  # guessing keys is slow
        self.assertEqual(self.call("/v1/chat/completions", hi, key="")[0], 401)
        for path in ("/", "/v1/models", "/../config.json", "/data/chat/bob.md", "/api/v0/models"):
            self.assertEqual(self.call(path)[0], 404, path)
        self.assertEqual(self.call("/v1/completions", hi)[0], 404)
        self.assertEqual(len(self.m.requests), n)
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
        self.assertEqual(self.call("/v1/node")[0], 200)
        self.p.cli("uninvite", "ben")
        self.assertEqual(self.call("/v1/node")[0], 401)
        self.p.cli("share", "off")
        self.p.wait(lambda: '"open": false' in self.p.read("data/run/door.json"), what="the door to close")
        with self.assertRaises(urllib.error.URLError) as e:
            self.call("/v1/node")
        self.assertIsInstance(e.exception.reason, ConnectionRefusedError)  # nobody's listening, which isn't the same as being turned away

    def test_sharing_stops_when_the_card_becomes_a_paid_one(self):
        self.p.cli("set", "bob", "url=https://openrouter.ai/api/v1", "key_name=OPENROUTER_API_KEY")
        self.p.wait(lambda: '"open": false' in self.p.read("data/run/door.json"), what="the door to close")
        with self.assertRaises(urllib.error.URLError) as e:
            self.call("/v1/node")
        self.assertIsInstance(e.exception.reason, ConnectionRefusedError)


class Parts(Inside):
    def test_only_your_own_model_can_be_shared(self):
        why = self.cards.why_not_shareable
        base = {"harness": "openai_api", "url": "http://127.0.0.1:1234/v1", "model": "m"}
        self.assertEqual(why(base), "")
        self.assertEqual(why({**base, "url": "http://192.168.1.50:1234/v1"}), "")
        for bad in ({"harness": "claude_code"}, {"harness": "codex"}, {"harness": "antigravity"}, {"harness": "command", "work_cmd": "x"}, {"harness": "remote"},
                    {"key_name": "OPENROUTER_API_KEY"}, {"url": "https://openrouter.ai/api/v1"}, {"url": "http://8.8.8.8/v1"}, {"url": "http://100.101.1.2:8790/v1"},
                    {"url": "http://user:pw@127.0.0.1/v1"}, {"model": "gpt-oss:120b-cloud"}, {"url": "http://friend.tail1234.ts.net:8790/v1"}):
            self.assertNotEqual(why({**base, **bad}), "", bad)

    def test_lead_answers(self):
        plan = '{"say": "Using general.", "job": {"title": "x", "steps": [{"task": "do\nit", "needs": ["b"]}]}}'
        for text in (plan, f"Sure!\n```json\n{plan}\n```", f"Here it is: {plan}"):
            self.assertEqual(self.lead.parse(text), ("Using general.", {"say": "Using general.", "job": {"title": "x", "steps": [{"task": "do\nit", "needs": ["b"]}]}}))
        self.assertEqual(self.lead.parse("just talking {like this}"), ("just talking {like this}", None))
        self.assertTrue(self.lead.looks_like_plan('{"job": {"steps": [}'))
        self.assertFalse(self.lead.looks_like_plan("the job has steps"))

    def test_bad_plans(self):
        bad = self.engine.plan_problems
        ok = lambda **k: {"steps": [step("a", "x"), step("b", "y", ["a"])], **k}
        self.assertEqual(bad(ok()), "")
        rough = {"steps": [{"task": "first\nthing"}, {"id": "Step Two", "task": "y", "role": "boss", "needs": "s1"}]}
        self.assertEqual(bad(rough), "")  # small gaps are filled in
        self.assertEqual(rough["steps"], [{"task": "first\nthing", "id": "s1", "title": "first thing", "role": "worker", "needs": []},
                                          {"task": "y", "id": "step-two", "title": "y", "role": "worker", "needs": ["s1"]}])
        for plan, why in (({"steps": [step("a", "x", ["b"]), step("b", "y", ["a"])]}, "circle"), (ok(pack="nope"), "no pack"), (ok(project="nope"), "no project"),
                          ({}, "list of steps"), ({"steps": []}, "list of steps"), ({"steps": [{"id": "a"}]}, "has no task"),
                          ({"steps": [step("a", "x"), step("a", "y")]}, "two steps are called a"), ({"steps": [step("a", "x", ["z"])]}, "isn't in the plan"),
                          ({"steps": [step("a", "x", ["a"])]}, "isn't in the plan"), ({"steps": [step(f"s{i}", "x") for i in range(25)]}, "at most 24")):
            self.assertIn(why, bad(plan))
        for f in ("/etc/passwd", "~/.ssh/id_rsa", "~/Downloads/../.bashrc", "~/Downloads/.hidden/x"):
            self.assertIn("jobs can take files from", bad(ok(files=[f])), f)
        self.assertEqual(bad(ok(files=["~/Downloads/fine.txt"])), "")

    def test_sandbox(self):
        """What a command can and can't get at, with something real behind every door that must stay shut."""
        S = self.settings
        put = {n: os.path.join(self.p.home, n) for n in (".ssh/id", ".claude/login", "other.txt", "Downloads/dl.txt", ".config/agents/keys.env")}
        put.update({n: os.path.join(self.p.dir, n) for n in ("data/inbox/bob.txt", "data/chat/bob.md", "cards/bob.json", "data/jobs/else/work/x")})
        work = os.path.join(self.p.dir, "data/jobs/this/work")
        put.update(work=os.path.join(work, "mine.txt"), env=os.path.join(work, "sub/.env"), key=os.path.join(work, "my.key"))
        for path in put.values():
            S.write(path, "CANARY\n")
        self.assertEqual(self.sandbox.selftest()["failed"], [])
        listener = self.model()
        for remote, may in ((False, {"work", "env", "key", "Downloads/dl.txt"}), (True, {"work"})):
            box = self.sandbox.Box("bob", work, os.path.join(self.p.dir, "data/jobs/this/tmp"), remote=remote)
            got = {n for n, path in put.items() if box.run(f"cat '{path}'", 20).stdout == "CANARY\n"}
            self.assertEqual(got, may)
            for n, path in put.items():
                box.run(f"echo changed > '{path}'", 20)
            self.assertEqual({n for n, path in put.items() if S.read(path) != "CANARY\n"}, may - {"Downloads/dl.txt"})
            for n in may - {"Downloads/dl.txt"}:
                S.write(put[n], "CANARY\n")
            connects = box.run(f"exec 3<>/dev/tcp/127.0.0.1/{listener.port} && echo connected", 20).stdout
            self.assertEqual(connects, "" if remote else "connected\n")

    def test_sandbox_selftest_notices_a_hole(self):
        """The check that guards every job must fail when the sandbox lets something through, or doesn't start."""
        S, real = self.settings, self.sandbox.Box.argv
        os.makedirs(S.INBOX)
        hole = lambda box, cwd: (lambda a: a[:-2] + ["--ro-bind", S.BASE, S.BASE] + a[-2:])(real(box, cwd))
        with mock.patch.object(self.sandbox.Box, "argv", hole):
            t = self.sandbox.selftest()
        self.assertFalse(t["ok"])
        self.assertIn("CAN see the board", t["failed"])
        with mock.patch.object(self.sandbox.Box, "argv", lambda box, cwd: ["false"]):
            self.assertIn("didn't start", self.sandbox.selftest()["failed"][0])
        S.write_json(os.path.join(S.RUN, "sandbox_check.json"), t)
        m = self.model()
        self.p.card("bob", m)
        jid = self.job()
        self.assertNotEqual(self.run_step(jid, "a", "bob")["state"], "DONE")
        self.assertEqual(m.requests, [])  # and then no step runs

    def test_no_personal_files_are_tracked(self):
        """Asks git itself, so a rule that undoes another one is noticed too."""
        top = tempfile.mkdtemp(prefix="ignore_")
        self.addCleanup(shutil.rmtree, top)
        shutil.copy(os.path.join(CODE, ".gitignore"), top)
        git = lambda where, *a: subprocess.run(["git", "-C", where, *a], capture_output=True, text=True)
        git(top, "init", "-q")
        personal = ["config.json", "cards/bob.json", "cards/removed/bob-1.json", "my-packs/x/pack.json", "my-rules.md", "data/chat/bob.md", "data/share.json", "keys.env", ".env"]
        public = ["README.md", "core/cards.py", "packs/book/pack.json", "tests/test_all.py"]
        self.assertEqual(git(top, "check-ignore", "--no-index", *personal, *public).stdout.split(), personal)
        if os.path.exists(os.path.join(CODE, ".git")):
            self.assertEqual(git(CODE, "ls-files", "-ci", "--exclude-standard").stdout, "")


if __name__ == "__main__":
    unittest.main()
