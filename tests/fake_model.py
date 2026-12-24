"""A pretend model server for the tests. It speaks the OpenAI chat API and does what the prompt tells it to:

  PLAN {...}     the lead answers with this JSON
  DO <command>   a step runs these commands, one per answer, then reports
  SAY <text>     goes into the report

pause() holds a request until the test lets it go, so a test can act at an exact moment instead of guessing with sleeps.
It can also stand in for a friend's machine: it answers /v1/node like the door does.
"""
import json
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def text_of(body):
    """Everything in a request as one text: the messages and the commands in them."""
    return "\n".join(str(m.get("content") or "") + "".join(c["function"]["arguments"] for c in m.get("tool_calls") or []) for m in body["messages"])


class Pause:
    def __init__(self, when):
        self.when, self.reached, self.go = when, threading.Event(), threading.Event()

    def wait(self, seconds=30):
        if not self.reached.wait(seconds):
            raise AssertionError(f"waited {seconds}s for the model to get that request")


class FakeModel:
    """verdict: what it says as a reviewer. FIX is said once, then PASS; ALWAYS-FIX never passes."""

    def __init__(self, port, model="fake-7b", delay=0.0, context=32768, verdict="PASS"):
        self.port, self.model, self.delay, self.context, self.verdict = port, model, delay, context, verdict
        self.requests = []  # every body it got
        self.pauses = []
        self.off = None     # off(body) -> True answers 502, like a server that's gone
        self.server = None
        self.start()

    def pause(self, when=None, after=""):
        """Hold the first request for which when(its text) is true, or the one that brings back the output of a command.
        .wait() until it's here, .go.set() to answer it."""
        p = Pause((lambda body: when(text_of(body))) if when else (lambda body: any(
            json.loads(c["function"]["arguments"])["command"] == after for m in body["messages"] for c in m.get("tool_calls") or [])))
        self.pauses.append(p)
        return p

    def texts(self):
        return [text_of(b) for b in list(self.requests)]

    def start(self):
        me = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def reply(self, code, d):
                b = json.dumps(d).encode()
                self.send_response(code)
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

            def do_GET(self):
                if self.path == "/v1/models":
                    self.reply(200, {"data": [{"id": me.model}, {"id": "text-embed"}]})
                elif self.path == "/api/v0/models":
                    self.reply(200, {"data": [{"id": me.model, "type": "llm", "state": "loaded", "loaded_context_length": me.context}]})
                elif self.path == "/v1/node":
                    self.reply(200, {"state": "free", "model": me.model, "context": me.context})
                else:
                    self.reply(404, {"error": "no"})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                me.requests.append(body)
                time.sleep(me.delay)
                p = next((p for p in me.pauses if not p.reached.is_set() and p.when(body)), None)
                if p:
                    p.reached.set()
                    p.go.wait(60)
                try:
                    if me.off and me.off(body):
                        self.reply(502, {"error": "gone"})
                    else:
                        self.reply(200, me.answer(body))
                except OSError:
                    pass

        ThreadingHTTPServer.allow_reuse_address = True
        self.server = ThreadingHTTPServer(("127.0.0.1", self.port), H)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, args=(0.02,), daemon=True).start()

    def stop(self):
        for p in self.pauses:
            p.go.set()
        self.server.shutdown()
        self.server.server_close()

    def answer(self, body):
        ms = body["messages"]
        system = ms[0]["content"] if ms[0]["role"] == "system" else ""
        first = next((m["content"] for m in ms if m["role"] == "user" and isinstance(m["content"], str)), "")
        done = sum(m["role"] == "tool" for m in ms)
        text, call = "", None
        if "the lead of" in system:
            _, chat, asked = first.rpartition("The message to answer:")
            plan = asked.partition("PLAN ")[2] if chat else ""
            if plan:  # only the first one: what comes after it isn't part of the message
                text = plan[:json.JSONDecoder().raw_decode(plan)[1]]
            else:
                text = "All steps are finished." if not chat else "PASS" if "PASS" in first and "?" not in asked else "Hello from the lead."
        elif "team's shared chat" in system:
            text = "PASS"
        elif "messaging you on the team's board" in system:
            text = "Hello from a card."
        elif body.get("tools"):
            first = first.split("## The whole job, in")[0]  # do this step, not everything that was asked for
            todo = ["ls"] if "You're the reviewer" in first else re.findall(r"(?m)^DO (.+)$", first)
            if done < len(todo):
                call = todo[done]
            elif "ASKFIRST" in first and "You're the reviewer" not in first and not any("the answer is" in str(m["content"]) for m in ms if m["role"] == "user"):
                text = "BLOCKED: which color?"
            elif "You're the reviewer" in first:
                v = "FIX" if self.verdict == "ALWAYS-FIX" else self.verdict if "Fix what the review found" not in first else "PASS"
                text = f"VERDICT: {v}\nLooked at everything.\nLESSON(bob): always check the totals"
            else:
                said = " ".join(re.findall(r"(?m)^SAY (.+)$", first))
                text = f"Finished all of it, {done} commands. {said}\n" + "Everything the step asked for is in the folder and I opened it to check. " * 3
        else:
            text = "ok"
        msg = {"role": "assistant", "content": text}
        if call:
            msg["tool_calls"] = [{"id": f"c{done}", "type": "function", "function": {"name": "run_shell", "arguments": json.dumps({"command": call})}}]
        return {"model": self.model, "choices": [{"message": msg, "finish_reason": "tool_calls" if call else "stop"}],
                "usage": {"prompt_tokens": len(json.dumps(ms)) // 4, "completion_tokens": 50}}


if __name__ == "__main__":
    import sys
    FakeModel(int(sys.argv[1]), *(sys.argv[2:3]))
    time.sleep(10 ** 6)
