"""One test for each bug that was found by reading the code, so it stays fixed."""
import json
import os
import signal
import subprocess
import sys
import threading
import time
import unittest
from unittest import mock

from helpers import CODE, Inside, running, step, until


def python(text, *args):
    return subprocess.Popen([sys.executable, "-c", f"import sys\nsys.path.insert(0, {CODE!r})\n{text}", *args])


class Bugs(Inside):
    def setUp(self):
        super().setUp()
        self.bob = self.model()
        self.p.card("bob", self.bob, ["worker"])

    def program(self, name, text):
        path = os.path.join(self.p.home, name)
        with open(path, "w") as f:
            f.write("#!/bin/sh\n" + text)
        os.chmod(path, 0o755)
        return path

    def work(self, jid, name):
        return os.path.join(self.engine.folder(jid), "work", name)

    # ---- several things at once ----

    def test_counting_a_cards_steps_while_steps_start(self):
        lanes = self.engine._lanes

        class Lane:
            card = "bob"

            def is_alive(self):
                lanes[f"new{len(lanes)}"] = self  # another step starts right now
                return True
        lanes.update(a=Lane(), b=Lane())
        self.assertEqual(self.engine._busy("bob"), 2)

    def test_two_programs_change_one_job(self):
        """`agents stop` is a program of its own. What it writes mustn't get lost under what the watcher writes."""
        jid = self.job()
        ps = [python("from core import engine\nfor i in range(150): engine._edit(sys.argv[1], lambda j: j.update(n=j.get('n', 0) + 1))", jid) for _ in range(2)]
        self.assertEqual([p.wait() for p in ps], [0, 0])
        self.assertEqual(self.engine.get(jid)["n"], 300)

    def test_clearing_a_chat_loses_nothing(self):
        p = python("from core import board\nfor i in range(600): board.say('bob', 'You', f'm{i}.')")
        while p.poll() is None:
            self.board.clear("bob")
        self.board.clear("bob")
        kept = self.p.read("data/chat/archive/bob.md")
        self.assertEqual([i for i in range(600) if f"You: m{i}.\n" not in kept], [])

    def test_one_card_answers_in_two_chats_at_once(self):
        """Each answer must belong to its own question, whichever finishes first."""
        find = 'm=$(cat $1 | grep -o "WHO-[a-z]*" | head -1); '
        late = '[ "$m" = WHO-one ] && sleep .3; '
        cards = {"codex": {"program": self.program("codex", 'while [ $# -gt 0 ]; do [ "$1" = -o ] && o="$2"; shift; done; ' + find + 'echo $m > "$o"; sleep .3')},
                 "command": {"work_cmd": self.program("cmd", "sleep .2; " + find + late + "echo $m") + " {prompt_file}"},
                 "claude_code": {"program": self.program("claude", 'while [ $# -gt 0 ]; do [ "$1" = --append-system-prompt-file ] && f="$2"; shift; done; set -- "$f"; sleep .2; '
                                                         + find + late + 'echo "{\\"result\\": \\"$m\\"}"')}}
        for harness, card in cards.items():
            with self.subTest(harness=harness):
                got = {}
                ask = lambda who: got.update({who: self.cards.connector(harness).ask({"name": "x", **card}, f"WHO-{who}", "hi")})
                ts = [threading.Thread(target=ask, args=(who,)) for who in ("one", "two")]
                for t in ts:
                    t.start()
                    time.sleep(0.05)
                for t in ts:
                    t.join()
                self.assertEqual(got, {"one": "WHO-one", "two": "WHO-two"})
        self.assertEqual([f for f in os.listdir(self.settings.RUN) if f.startswith("chat_")], [])  # and nothing stays behind

    def test_jobs_made_in_the_same_second_keep_their_order(self):
        folder = os.path.join(self.p.home, "app")
        os.makedirs(folder)
        self.projects.add("app", folder)
        with mock.patch.object(self.settings, "now_iso", lambda *a: "2026-01-02T03:04:05Z"):
            ids = [self.job(project="app", title=t) for t in ("Zed", "Abe", "Moe")]
        ls = os.listdir
        for order in (ids, ids[::-1], sorted(ids)):  # a folder lists its files in any order
            with mock.patch("os.listdir", lambda p, o=order: o if p == self.settings.JOBS else ls(p)):
                self.assertEqual([j["id"] for j in self.engine.all_jobs()], ids)

    # ---- jobs ----

    def test_lead_may_call_its_steps_review1_and_fix1(self):
        self.p.card("rev", self.model(verdict="FIX"), ["reviewer"])
        jid = self.engine.create({"title": "J", "steps": [step("review1", "DO echo hi > a.txt"), step("fix1", "DO true", ["review1"])]}, "asked", "boss")["id"]
        for sid, card in (("review1", "bob"), ("fix1", "bob"), ("review1-b", "rev"), ("fix1-b", "bob"), ("review2", "rev")):
            self.assertEqual(self.run_step(jid, sid, card)["state"], "DONE")
        job = self.engine.get(jid)
        self.assertEqual((job["state"], [s["id"] for s in job["steps"]]), ("DONE", ["review1", "fix1", "review1-b", "fix1-b", "review2"]))

    def test_answer_is_added_once_however_often_the_step_is_tried(self):
        jid = self.job("ASKFIRST")
        self.assertEqual(self.run_step(jid, "a", "bob")["state"], "BLOCKED")
        self.engine.resume(jid, "the answer is blue")
        self.bob.off = lambda body: True
        for _ in range(3):
            self.assertEqual(self.run_step(jid, "a", "bob")["state"], "TODO")
        self.bob.off = None
        self.assertEqual(self.run_step(jid, "a", "bob")["state"], "DONE")
        self.assertEqual({t.count("the answer is blue") for t in self.bob.texts()[1:]}, {1})

    def test_same_answer_to_a_second_question_counts_again(self):
        jid = self.job()
        r = lambda: self.engine.StepRun(self.engine.get(jid), self.engine.get(jid)["steps"][0], self.cards.get("bob"))
        seen = []

        def call(messages, tools, timeout):
            seen.append([m["content"] for m in messages])
            return {"message": {"content": "BLOCKED: which one?"}, "usage": {}}
        for n in range(3):
            self.assertEqual(self.toolloop.run(self.cards.get("bob"), r(), call).state, "BLOCKED")
            self.assertEqual(seen[-1].count("yes"), n)
            self.engine._set(jid, "a", state="BLOCKED", answer="")
            self.engine.resume(jid, "yes")

    def test_finished_answer_is_read_the_same_after_a_restart(self):
        jid = self.job()
        folder = os.path.join(self.engine.folder(jid), "steps", "a")
        for last, want in (("<think>BLOCKED? no</think>All done.", ("DONE", "All done.")), ("<think>hm</think>**BLOCKED:** which?", ("BLOCKED", "**BLOCKED:** which?"))):
            self.settings.write_json(os.path.join(folder, "history.json"), {"remote": False, "messages": [
                {"role": "system", "content": "s"}, {"role": "user", "content": "t"}, {"role": "assistant", "content": last}]})
            r = self.toolloop.run(self.cards.get("bob"), self.engine.StepRun(self.engine.get(jid), self.engine.get(jid)["steps"][0], self.cards.get("bob")), None)
            self.assertEqual((r.state, r.text), want)

    def test_message_to_a_working_card_is_saved_before_the_model_thinks(self):
        jid, on_disk = self.job(), []
        self.board.send("bob", "MIDWAY")
        self.bob.off = lambda body: on_disk.append(self.p.read(f"data/jobs/{jid}/steps/a/history.json").count("MIDWAY")) or True
        self.run_step(jid, "a", "bob")
        self.assertEqual(on_disk, [1])

    def test_waiting_step_keeps_the_reason(self):
        """While its only card's server is off, the job says that, not that no card can do it."""
        self.engine.REST_SEC = 60
        jid = self.job()
        self.bob.off = lambda body: True
        self.run_step(jid, "a", "bob")
        self.engine.tick()
        self.assertIn("no answer behind", self.engine.get(jid)["note"])
        self.engine._set(jid, "a", resting={"bob": time.time() - 1}, avoid=["bob"])  # nothing to wait for: then it does say so
        self.engine.tick()
        self.assertIn("no card can take it", self.engine.get(jid)["note"])

    # ---- stopping ----

    def test_stop_ends_the_command_that_is_running(self):
        jid = self.job("DO echo x > started; sleep 4; echo x > late")
        t = threading.Thread(target=self.run_step, args=(jid, "a", "bob"))
        t.start()
        until(lambda: os.path.exists(self.work(jid, "started")), what="the command")
        begun = time.monotonic()
        self.engine.stop(jid)
        t.join(20)
        self.assertLess(time.monotonic() - begun, 3)
        self.assertEqual(self.engine.get(jid)["steps"][0]["state"], "STOPPED")
        time.sleep(max(0, begun + 4.3 - time.monotonic()))
        self.assertFalse(os.path.exists(self.work(jid, "late")))

    def test_stopped_job_stays_stopped(self):
        """Stopped just while the step was reporting that it's stuck."""
        for result in ("BLOCKED", "ERROR"):
            with self.subTest(result=result):
                jid, real = self.job(), self.engine._set
                real(jid, "a", card="bob", tries=5)

                def set_(*a, **k):
                    real(*a, **k)
                    self.engine.stop(jid)
                with mock.patch.object(self.engine, "_set", set_):
                    self.engine._ended(jid, "a", self.cards.get("bob"), self.errors.Result(result, "why"), None)
                self.assertEqual(self.engine.get(jid)["state"], "STOPPED")

    def test_stopped_job_doesnt_start_another_step(self):
        ran = os.path.join(self.p.home, "ran")
        self.p.write_card("cmd", harness="command", work_cmd=self.program("agent", f"echo x > {ran}; echo ok"), roles=["worker"])
        for state in ("STOPPED", "RUNNING"):
            jid = self.job()
            self.engine._edit(jid, lambda j: j.update(state=state))  # by another program, right after the watcher looked
            self.assertEqual(self.run_step(jid, "a", "cmd")["state"], "STOPPED" if state == "STOPPED" else "DONE")
            self.assertEqual(os.path.exists(ran), state == "RUNNING")

    def test_stopping_a_friends_step_isnt_an_error(self):
        friend = self.model()
        self.p.write_card("remote", harness="remote", roles=["worker"], nodes=[{"name": "ben", "url": f"http://127.0.0.1:{friend.port}"}])
        self.settings.save({"packs": {"general": {"private": False}}})
        self.nodes.refresh()
        jid = self.job()
        friend.off = lambda body: self.engine.stop(jid)
        self.assertEqual(self.run_step(jid, "a", "remote")["state"], "STOPPED")
        self.assertEqual(len(friend.requests), 1)
        self.assertEqual(self.board.status("remote")["state"], "IDLE")

    # ---- command-line agents ----

    def test_program_that_leaves_something_running(self):
        """It's finished when it ends, even if something it started keeps its output open."""
        for how, stays in (("sleep 6 &", False), ("setsid sleep 6 &", True)):  # the second one can't be reached, only left
            with self.subTest(how=how):
                begun = time.monotonic()
                code, out, _ = self.cli.run([self.program("daemon", f"echo RESULT\n{how}\necho $! > pid\n")], self.p.home, "", 1)
                self.assertEqual((code, out), (0, "RESULT\n"))
                self.assertLess(time.monotonic() - begun, 5)
                if not stays:
                    until(lambda: not running(os.path.join(self.p.home, "pid")), 2, "what it left to end")

    def test_program_over_its_time_is_ended(self):
        code, out, _ = self.cli.run([self.program("slow", "echo $$ > pid; echo PART; exec sleep 30")], self.p.home, "", 0.5)
        self.assertEqual((code, out), (-1, "PART\n"))
        until(lambda: not running(os.path.join(self.p.home, "pid")), 2, "the program to end")

    def test_ctrl_c_on_the_watcher_ends_its_programs(self):
        exe, pid = self.program("agent", "echo $$ > pid.tmp; mv pid.tmp pid; exec sleep 30"), os.path.join(self.p.home, "pid")
        p = python("import threading, time\nfrom core import cli\nthreading.Thread(target=cli.run, args=(sys.argv[1:2], sys.argv[2]), daemon=True).start()\n"
                   "try:\n    time.sleep(20)\nexcept KeyboardInterrupt:\n    pass", exe, self.p.home)
        until(lambda: running(pid), what="the program")
        p.send_signal(signal.SIGINT)
        p.wait(10)
        until(lambda: not running(pid), 3, "the program to end")

    # ---- names, settings and folders ----

    def test_lessons_reach_cards_and_packs_with_an_underscore(self):
        self.lessons.harvest("my_card", "Done.\nLESSON: check the totals\nLESSON(other_one): open the file", "my_pack", "job")
        self.lessons.tidy()
        self.assertEqual(self.lessons.for_card("my_card", "my_pack"), "- check the totals")
        self.assertEqual(self.lessons.for_card("other_one", "my_pack"), "- open the file")
        self.assertEqual(self.lessons.for_card("my_card", "general"), "")
        self.lessons.add("", "for all of them")
        self.lessons.tidy(lambda prompt: '{"add": [{"for": ["my_card"], "pack": "my_pack", "text": "sorted by a model"}, {"for": "all", "text": "for all of them"}]}')
        self.assertIn("- sorted by a model", self.lessons.for_card("my_card", "my_pack"))
        self.assertEqual(self.lessons.for_card("anyone", "general"), "- for all of them")

    def test_parallel_must_be_a_number(self):
        for bad in ("abc", "0", "-1", "1.5", "true"):
            self.assertIn("parallel must be", self.p.cli("set", "bob", "parallel=" + bad, ok=False), bad)
        self.assertNotIn("parallel", self.cards.get("bob"))
        self.p.cli("set", "bob", "parallel=2")
        self.assertEqual(self.engine._room(self.cards.get("bob"), {}), 2)

    def test_project_cant_be_inside_the_board_or_its_code(self):
        inside = [os.path.join(self.p.dir, n) for n in ("cards", "my-packs", "data/jobs")] + [os.path.join(CODE, n) for n in ("core", "harness", "packs")]
        for folder in inside + [self.p.dir, CODE, os.path.dirname(CODE)]:
            os.makedirs(folder, exist_ok=True)
            with self.assertRaises(ValueError, msg=folder):
                self.projects.add("bad", folder)
        self.assertEqual(self.projects.names(), [])
        for name, folder in (("own", ""), ("app", os.path.join(self.p.home, "app"))):
            os.makedirs(folder or self.p.dir, exist_ok=True)
            self.assertEqual(self.projects.add(name, folder)["name"], name)

    def test_every_repo_in_a_project_is_protected(self):
        top = os.path.join(self.p.home, "code")
        gits = [os.path.join(top, d, ".git") for d in ("", "one", "deep/two")]
        for g in gits:
            os.makedirs(os.path.join(g, "hooks"))
            with open(os.path.join(g, "config"), "w") as f:
                f.write("CONFIG-TOKEN\n")
        rel = [os.path.relpath(g, top) for g in gits]
        for remote in (False, True):
            box = self.sandbox.Box("bob", top, os.path.join(self.p.home, "tmp"), remote=remote)
            for g in rel:
                with self.subTest(remote=remote, repo=g):
                    box.run(f"echo x > {g}/hooks/pre-commit; echo x >> {g}/config; echo x > {g}/index", 20)
                    self.assertEqual(os.listdir(os.path.join(top, g, "hooks")), [])
                    with open(os.path.join(top, g, "config")) as f:
                        self.assertEqual(f.read(), "CONFIG-TOKEN\n")
                    self.assertEqual(os.path.exists(os.path.join(top, g, "index")), not remote)  # git itself still works for your own cards
                    self.assertEqual("CONFIG-TOKEN" in box.run(f"cat {g}/config", 20).stdout, not remote)
            self.assertEqual(box.run("echo x > file && cat file", 20).stdout, "x\n")
            for g in gits:
                if os.path.exists(os.path.join(g, "index")):
                    os.remove(os.path.join(g, "index"))


if __name__ == "__main__":
    unittest.main()
