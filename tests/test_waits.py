"""The real waiting times, on a clock the test moves itself. The other tests run a watcher with shorter ones (fast_watch.py)."""
import unittest
from unittest import mock

from helpers import Inside


class Clock:
    def __init__(self):
        self.now, self.naps = 1_800_000_000.0, []

    def time(self):
        return self.now

    def sleep(self, seconds):
        self.naps.append(seconds)
        self.now += seconds


class Waits(Inside):
    def remote(self, chat):
        """One answer for a step on a friend's machine that isn't there, or is after a while. Returns (result, clock, answers)."""
        self.p.write_card("remote", harness="remote", roles=["worker"], nodes=[{"name": "ben", "url": "http://127.0.0.1:9"}])
        self.settings.save({"packs": {"general": {"private": False}}})
        jid = self.job()
        mod, clock, got = self.cards.connector("remote"), Clock(), []
        self.nodes._note("ben", state="free", context=99999, at=self.nodes.time.time())
        run = self.engine.StepRun(self.engine.get(jid), self.engine.get(jid)["steps"][0], self.cards.get("remote"))
        run.note = lambda text: None
        with mock.patch.object(mod, "time", clock), mock.patch.object(self.nodes, "probe", lambda n: None), \
                mock.patch.object(self.nodes, "chat", lambda *a, **k: chat(clock)), \
                mock.patch.object(self.toolloop, "run", lambda card, step, call, **k: got.append(call([], [], 10)) or self.errors.Result("DONE", "x")):
            start = clock.now
            r = mod.work(self.cards.get("remote"), run)
        self.assertEqual(self.nodes.held(), 0)
        clock.took = clock.now - start
        return r, clock, got

    def test_a_step_waits_three_minutes_for_its_machine(self):
        def gone(clock):
            raise self.errors.ModelOff("gone")
        r, clock, got = self.remote(gone)
        self.assertEqual((r.state, r.text, got), ("LATER", "ben: gone", []))
        self.assertEqual(set(clock.naps), {6})
        self.assertTrue(180 < clock.took <= 186, clock.took)

    def test_a_machine_that_comes_back_in_time_keeps_its_step(self):
        begin = Clock().now

        def back(clock):
            if clock.now < begin + 175:
                raise self.errors.Busy("the owner is using it")
            return "answer"
        r, clock, got = self.remote(back)
        self.assertEqual((r.state, got), ("DONE", ["answer"]))
        self.assertLess(clock.took, 181)

    def test_friends_wait_25_seconds_after_your_last_request(self):
        m = self.model()
        self.p.card("bob", m)
        self.door.share("bob")
        door, card, real = self.door.Door(1), self.cards.get("bob"), self.turns.time.time
        self.assertEqual(door.state(card), "free")
        with self.turns.Holding():
            self.assertEqual(door.state(card), "owner")
        for later, state in ((23, "owner"), (27, "free")):
            with mock.patch.object(self.turns, "time", mock.Mock(time=lambda: real() + later)):
                self.assertEqual(door.state(card), state)
        n = len(m.requests)
        body = {"messages": [{"role": "user", "content": "hi"}]}
        with self.assertRaises(self.errors.Busy):
            door.answer("ben", body)
        self.assertEqual(len(m.requests), n)
        with mock.patch.object(self.turns, "time", mock.Mock(time=lambda: real() + 27)):
            self.assertIn("choices", door.answer("ben", body))
        self.assertEqual(len(m.requests), n + 1)

    def test_a_step_ends_at_its_time_limit(self):
        self.p.card("bob", self.model(), ["worker"])
        self.settings.save({"max_step_minutes": 10})
        jid = self.job()
        run = self.engine.StepRun(self.engine.get(jid), self.engine.get(jid)["steps"][0], self.cards.get("bob"))
        self.assertTrue(599 < run.seconds_left() <= 600)
        asked = []

        def call(messages, tools, timeout):
            asked.append(timeout)
            run.end -= 575  # that answer took this long
            return {"message": {"content": "", "tool_calls": [{"id": "1", "function": {"name": "run_shell", "arguments": '{"command": "true"}'}}]}, "usage": {}}
        r = self.toolloop.run(self.cards.get("bob"), run, call)
        self.assertEqual((r.state, len(asked)), ("ERROR", 1))
        self.assertIn("time limit", r.text)
        self.assertLessEqual(asked[0], 600)

    def test_the_waits_between_tries(self):
        self.forget()
        import importlib
        engine, watch, turns = (importlib.import_module("core." + n) for n in ("engine", "watch", "turns"))
        self.assertEqual((engine.RETRY_SEC, engine.REST_SEC, watch.POLL_SEC, watch.NODES_SEC, turns.HOLD_SEC, turns.KEEP_SEC), (5, 120, 2, 12, 25, 8))


if __name__ == "__main__":
    unittest.main()
