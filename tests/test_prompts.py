"""What each card is really sent. Every check reads what arrived at the other end: the request a model server got, or the
input, arguments and files a command-line agent was given."""
import json
import os
import re
import sys
import unittest
from unittest import mock

from helpers import TESTS, Inside, step

KINDS = ("api", "claude", "codex", "agy", "cmd")
HARNESS = {"claude": "claude_code", "codex": "codex", "agy": "antigravity"}


class Prompts(Inside):
    def setUp(self):
        super().setUp()
        self.models = {}
        self.settings.save({"packs": {"general": {"private": False}}})  # coding stays private

    def add(self, name, kind, *roles):
        """A card of any kind that records what it's sent. Its name is made of its kind unless it's given."""
        if kind == "remote":
            m = self.models[name] = self.model(model="friend")
            self.p.write_card("remote", harness="remote", roles=list(roles), priority=90, nodes=[{"name": "ben", "url": f"http://127.0.0.1:{m.port}"}])
            self.nodes.refresh()
        elif kind == "api":
            m = self.models[name] = self.model(model=name)
            self.p.card(name, m, roles)
        else:
            exe = os.path.join(self.p.home, name)
            with open(exe, "w") as f:
                f.write(f'#!/bin/sh\nexec "{sys.executable}" "{TESTS}/fake_agent.py" {kind} "{exe}.log" "$@"\n')
            os.chmod(exe, 0o755)
            self.p.write_card(name, roles=list(roles), priority=10, **({"harness": HARNESS[kind], "program": exe} if kind != "cmd" else
                                                                      {"harness": "command", "work_cmd": exe + " {prompt_file}"}))
        return name

    def sent(self, name):
        """Everything a card was sent so far, one text per request."""
        if name in self.models:
            return self.models[name].texts()
        try:
            with open(os.path.join(self.p.home, name + ".log")) as f:
                return [json.loads(line) for line in f]
        except OSError:
            return []

    def say(self, *texts):
        for t in texts:
            self.board.say("everyone", "You", t)

    def ask(self, chat, text):
        self.board.send(chat, text)
        msgs = self.board.take(chat)
        self.watch.answer_everyone(msgs) if chat == "everyone" else self.watch.answer_card(chat, msgs)

    def once(self, text, *marks):
        self.assertEqual({m: text.count(m) for m in marks}, {m: 1 for m in marks})

    # ---- chats ----

    def test_own_chat_gets_everyone_once(self):
        """Every local kind of card, as a plain card and as the lead: each Everyone message once, then the question, last."""
        self.say("EV-OLD", "EV-NEW")
        for kind in KINDS:
            for role in ("worker", "lead"):
                with self.subTest(kind=kind, role=role):
                    self.add(kind, kind, role)
                    n = len(self.sent(kind))
                    self.board.say(kind, "You", "DM-OLD")
                    self.ask(kind, "QUESTION?")
                    got, = self.sent(kind)[n:]
                    self.once(got, "EV-OLD", "EV-NEW", "DM-OLD", "QUESTION?", "The message to answer:")
                    self.assertRegex(got, r"(?s)EV-OLD.*EV-NEW.*DM-OLD.*The message to answer:\nQUESTION\?")
                    self.board.clear(kind)
                    self.cards.remove(kind)

    def test_remote_chat_gets_only_its_own_chat(self):
        self.add("remote", "remote", "worker")
        self.say("EV-SECRET")
        self.board.say("remote", "You", "DM-OLD")
        self.ask("remote", "QUESTION?")
        got, = self.sent("remote")
        self.once(got, "DM-OLD", "QUESTION?")
        self.assertNotIn("EV-SECRET", got)
        self.assertNotIn("Everyone chat", got)

    def test_shared_chat_gets_each_message_once(self):
        """The lead and the others get the history and the question once each. Friends' machines aren't asked at all."""
        for lead in KINDS:
            with self.subTest(lead=lead):
                for kind in KINDS:
                    self.add(kind, kind, "lead" if kind == lead else "worker")
                self.add("remote", "remote", "worker")
                before = {k: len(self.sent(k)) for k in KINDS}
                self.say("EV-OLD", "EV-NEW")
                self.ask("everyone", "QUESTION?")
                for kind in KINDS:
                    got, = self.sent(kind)[before[kind]:]
                    self.once(got, "EV-OLD", "EV-NEW", "QUESTION?")
                    self.assertRegex(got, r"(?s)EV-OLD.*EV-NEW.*QUESTION\?")
                    if kind == lead:  # it also gets what the others just said, once
                        self.once(got, *(f"\n{k.capitalize()}: " for k in KINDS if k not in (lead, "api")))
                self.assertEqual(self.sent("remote"), [])
                self.board.clear("everyone")

    def test_request_is_the_last_thing_the_lead_reads(self):
        """Jobs once stopped starting because older messages came after the request and were read as part of it."""
        self.add("api", "api", "lead")
        plan = lambda title: "please do this PLAN " + json.dumps({"say": "On it.", "job": {"title": title, "steps": [step("a", "DO true")]}})
        for chat in ("everyone", "api"):
            with self.subTest(chat=chat):
                self.say(plan("Old one"), "EV-LATER {not json}")
                self.ask(chat, plan("New " + chat))
                self.assertEqual(self.sent("api")[-1].rpartition("The message to answer:\n")[2], plan("New " + chat))
                self.assertEqual([j["title"] for j in self.engine.all_jobs()][-1:], ["New " + chat])
        self.assertEqual(len(self.engine.all_jobs()), 2)
        self.assertEqual(len(self.sent("api")), 2)  # no second try was needed

    def test_refused_plan_is_sent_back_once_with_the_reason(self):
        self.add("api", "api", "lead")
        self.say("EV-OLD")
        self.ask("everyone", 'PLAN {"job": {"title": "x", "pack": "nope", "steps": [{"task": "t"}]}}')
        first, second = self.sent("api")
        self.assertIn("there's no pack called nope", second)
        self.once(second, "EV-OLD", "Your last answer was:")
        self.assertIn("I couldn't turn that into a job", self.p.chat())
        self.assertEqual(self.engine.all_jobs(), [])

    # ---- jobs ----

    def test_steps_and_reviews_get_everyone_once(self):
        """Every local kind of card, for work and for a review, on a shareable and on a private pack."""
        self.say("EV-OLD", "EV-NEW")
        for kind in KINDS:
            other = "api2" if kind == "api" else "api"
            self.add(kind, kind, "worker", "reviewer")
            self.add(other, "api", "worker", "reviewer")
            for pack in ("general", "coding"):
                with self.subTest(kind=kind, pack=pack):
                    n = len(self.sent(kind))
                    jid = self.job("DO echo hi > a.txt", pack=pack)
                    self.assertEqual(self.run_step(jid, "a", kind)["state"], "DONE")
                    self.assertEqual(self.run_step(jid, "review1", other)["state"], "DONE")
                    jid = self.job("DO echo hi > a.txt", pack=pack)
                    self.run_step(jid, "a", other)
                    self.assertEqual(self.run_step(jid, "review1", kind)["state"], "DONE")
                    got = self.sent(kind)[n:]
                    self.assertEqual({"You're the reviewer" in g for g in got}, {True, False})  # both kinds of step arrived
                    for g in got:
                        self.once(g, "EV-OLD", "EV-NEW", "data/chat/everyone.md (read-only)")
            self.cards.remove(kind)
            self.cards.remove(other)
            self.board.clear("everyone")
            self.say("EV-OLD", "EV-NEW")

    def test_remote_steps_and_reviews_get_nothing_from_everyone(self):
        self.add("remote", "remote", "worker", "reviewer")
        self.add("api", "api", "worker", "reviewer")
        self.say("EV-SECRET")
        look = f"DO echo LOOKED; cat {self.settings.CHAT}/everyone.md"  # the friend's model asks for the file itself
        jid = self.job(look)
        self.assertEqual(self.run_step(jid, "a", "remote")["state"], "DONE")
        self.run_step(jid, "review1", "api")
        jid = self.job("DO echo hi > a.txt")
        self.run_step(jid, "a", "api")
        self.assertEqual(self.run_step(jid, "review1", "remote")["state"], "DONE")
        got = self.sent("remote")
        self.assertTrue(any("\nLOOKED\ncat: " in g for g in got), got)
        self.assertTrue(any("You check work another card did" in g for g in got))
        for g in got:
            self.assertNotIn("EV-SECRET", g)
            self.assertNotIn("Everyone chat", g)
        self.assertIn("EV-SECRET", self.sent("api")[-1])  # the chat did have it

    def test_private_job_never_reaches_remote(self):
        self.add("remote", "remote", "worker")
        step_ = self.run_step(self.job(pack="coding"), "a", "remote")
        self.assertNotEqual(step_["state"], "DONE")
        self.assertEqual(self.sent("remote"), [])

    def test_request_made_in_everyone_is_in_the_step_once(self):
        self.add("api", "api", "worker")
        self.say("EV-OLD")
        self.board.send("everyone", "MAKE-IT now")
        jid = self.engine.create({"title": "J", "steps": [step("a", "Do it.")]}, "MAKE-IT now", "everyone")["id"]
        self.run_step(jid, "a", "api")
        self.once(self.sent("api")[0], "MAKE-IT", "EV-OLD")

    # ---- a step that's tried again from its saved conversation ----

    def interrupted(self, name, jid, after):
        """Run step a until the model has seen the given text, then have its server disappear."""
        self.models[name].off = lambda body: after in json.dumps(body["messages"][2:])
        with mock.patch.object(sys.modules.get("harness.remote") or self.cards.connector("remote"), "PATIENCE_SEC", -1):
            self.assertEqual(self.run_step(jid, "a", name)["state"], "TODO")
        self.models[name].off = None
        self.nodes.refresh()

    def test_retry_from_a_local_card_never_leaks_to_remote(self):
        self.add("api", "api", "worker")
        self.add("remote", "remote", "worker")
        self.say("EV-SECRET")
        self.board.send("api", "DM-SECRET")
        jid = self.job("DO echo LOCAL-$((1+1)) | tee -a n.txt\nDO echo more")
        self.interrupted("api", jid, "LOCAL-2")
        self.assertTrue(all(m in self.sent("api")[-1] for m in ("EV-SECRET", "DM-SECRET", "LOCAL-2")))  # it's all in the saved conversation
        self.assertEqual(self.run_step(jid, "a", "remote")["state"], "DONE")
        got = self.sent("remote")
        for g in got:
            self.assertNotIn("SECRET", g)
        self.assertNotIn("LOCAL-2", got[0])  # started over
        self.assertEqual(len(got), 3)
        self.assertIn("n.txt", got[0])       # with the files made so far

    def test_retry_from_remote_carries_on(self):
        """Remote to Remote keeps the conversation and stays clean. Back home it carries on and gets Everyone, once."""
        self.add("api", "api", "worker")
        self.add("remote", "remote", "worker")
        self.say("EV-SECRET")
        jid = self.job("DO echo FIRST-$((1+1))\nDO echo SECOND-$((1+1))\nDO echo THIRD-$((1+1))")
        self.interrupted("remote", jid, "FIRST-2")
        n = len(self.sent("remote"))
        self.interrupted("remote", jid, "SECOND-2")
        self.assertIn("FIRST-2", self.sent("remote")[n])
        self.assertNotIn("SECRET", "".join(self.sent("remote")))
        self.assertEqual(self.run_step(jid, "a", "api")["state"], "DONE")
        for g in self.sent("api"):
            self.once(g, "EV-SECRET", "FIRST-2", "SECOND-2")
        # and once it has been home, it never goes out again
        self.engine._set(jid, "a", state="TODO")
        self.engine._edit(jid, lambda j: j.update(state="RUNNING"))
        n = len(self.sent("remote"))
        self.run_step(jid, "a", "remote")
        self.assertNotIn("SECRET", "".join(self.sent("remote")))
        self.assertNotIn("FIRST-2", self.sent("remote")[n])

    def test_conversation_from_an_older_version_never_reaches_remote(self):
        self.add("remote", "remote", "worker")
        jid = self.job()
        self.settings.write_json(os.path.join(self.engine.folder(jid), "steps", "a", "history.json"),
                                 [{"role": "system", "content": "s"}, {"role": "user", "content": "OLD-FORMAT EV-SECRET"}])
        self.assertEqual(self.run_step(jid, "a", "remote")["state"], "DONE")
        self.assertNotIn("OLD-FORMAT", "".join(self.sent("remote")))

    def test_answer_in_a_local_chat_stays_home(self):
        self.add("api", "api", "worker")
        self.add("remote", "remote", "worker")
        jid = self.job()
        for asked_by, may in (("api", ["api"]), ("remote", ["api", "remote"])):
            self.engine._set(jid, "a", state="BLOCKED", card=asked_by)
            self.engine.resume(jid, "the answer is blue")
            job = self.engine.get(jid)
            self.assertEqual([c["name"] for c in self.engine.candidates(job, job["steps"][0])], may)


class History(Inside):
    """How much of the Everyone chat goes into a prompt."""

    def chat(self, *messages):
        self.board.clear("everyone")
        with mock.patch.object(self.settings, "now_iso", lambda *a: "2026-01-02T03:04:05Z"):
            for who, text in messages:
                self.board.say("everyone", who, text)

    T = "2026-01-02T03:04:05Z "
    OLDER = "(older messages omitted)"

    def test_everything_that_fits_in_order(self):
        self.chat(("You", "one"), ("Bob", "two\nsecond line"), ("You", "three"))
        full = f"{self.T}You: one\n{self.T}Bob: two\nsecond line\n{self.T}You: three"
        self.assertEqual(self.board.everyone_recent(), full)
        self.assertEqual(self.board.everyone_recent(max_chars=len(full)), full)
        self.assertEqual(self.board.everyone_recent(max_chars=len(full) - 1), f"{self.OLDER}\n{self.T}Bob: two\nsecond line\n{self.T}You: three")

    def test_never_over_the_limit(self):
        self.chat(*((f"Sam{i}", f"m{i} " + "z" * (i * 7 % 90)) for i in range(60)))
        for size in (100, 137, 500, 2000):
            got = self.board.everyone_recent(max_chars=size).splitlines()
            self.assertLessEqual(len("\n".join(got)), size)
            self.assertEqual(got[0], self.OLDER)
            self.assertTrue(got[-1].startswith(f"{self.T}Sam59: m59 "), got[-1])
            self.assertEqual([re.search(r" (Sam\d+): (m\d+)", l).groups() for l in got[1:]], [(f"Sam{i}", f"m{i}") for i in range(61 - len(got), 60)])

    def test_at_most_twenty_messages(self):
        self.chat(*(("Sam", f"n{i}.") for i in range(20)))
        self.assertNotIn(self.OLDER, self.board.everyone_recent())
        self.board.say("everyone", "Sam", "n20.")
        got = self.board.everyone_recent()
        self.assertTrue(got.startswith(self.OLDER))
        self.assertEqual(re.findall(r"n\d+\.", got), [f"n{i}." for i in range(1, 21)])

    def test_one_long_message_is_cut_and_keeps_its_sender(self):
        self.chat(("You", "old"), ("Sam", "y" * 5000))
        got = self.board.everyone_recent()
        self.assertEqual(len(got), 2000)
        self.assertTrue(got.startswith(f"{self.OLDER}\n{self.T}Sam: yyy") and got.endswith("y [...cut]"))

    def test_empty_and_missing_chat(self):
        self.p.card("bob", self.model(), ["worker"])
        bob = self.cards.get("bob")
        self.assertFalse(os.path.exists(os.path.join(self.settings.CHAT, "everyone.md")))
        self.assertEqual((self.board.everyone_recent(), self.packet.everyone(bob)), ("", ""))
        self.chat(("You", "x"))
        self.assertIn("You: x", self.packet.everyone(bob))
        self.board.clear("everyone")
        self.assertEqual((self.board.everyone_recent(), self.packet.everyone(bob)), ("", ""))


if __name__ == "__main__":
    unittest.main()
