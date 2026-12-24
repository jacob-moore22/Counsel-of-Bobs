"""A pretend model server for the tests. It speaks the OpenAI chat API and does what the prompt tells it to:

  PLAN {...}     the lead answers with this JSON
  DO <command>   a step runs these commands, one per answer, then reports
  SAY <text>     goes into the report
"""
import json
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class FakeModel:
    def __init__(self, port, model="fake-7b", delay=0.0, context=32768, verdict="PASS"):
        self.port, self.model, self.delay, self.context, self.verdict = port, model, delay, context, verdict
        self.requests = []  # every body it got
        self.server = None
        self.start()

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
                else:
                    self.reply(404, {"error": "no"})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                me.requests.append(body)
                time.sleep(me.delay)
                try:
                    self.reply(200, me.answer(body))
                except OSError:
                    pass

        ThreadingHTTPServer.allow_reuse_address = True
        self.server = ThreadingHTTPServer(("127.0.0.1", self.port), H)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def stop(self):
        self.server.shutdown()
        self.server.server_close()

    def answer(self, body):
        ms = body["messages"]
        system = ms[0]["content"] if ms[0]["role"] == "system" else ""
        first = next((m["content"] for m in ms if m["role"] == "user" and isinstance(m["content"], str)), "")
        done = sum(m["role"] == "tool" for m in ms)
        text, call = "", None
        if "the lead of" in system:
            asked = first.split("The message to answer:")[-1]
            m = re.search(r"PLAN (\{.*\})", asked, re.S)
            text = m[1] if m else "All steps are finished." if "is finished." in first else "PASS" if "PASS" in first and "?" not in asked else "Hello from the lead."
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
                v = self.verdict if "fix1" not in first and "Fix what the review found" not in first else "PASS"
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
