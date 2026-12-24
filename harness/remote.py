"""The Remote card: friends' machines as one card. Only prompts and answers travel; files and commands stay here.

A step whose machine drops out, or whose owner needs it back, moves to another free machine and carries on. If there is
none it goes back in the queue, where one of your own cards with the same role can pick it up from the same place.
"""
import time

from core import cards, nodes, toolloop
from core.errors import Busy, CardError, ModelOff, Quota, Result, Stopped

LABEL = "Friends' machines (added with: agents remote add <invite>)"
SHORT = "remote"
KIND = "remote"
PROCESSES = ()
PATIENCE_SEC = 180  # how long a step waits for its machine before it goes back in the queue
AGAIN_SEC = 6       # how often it asks meanwhile


def found():
    return ""


def check(card):
    nodes.refresh()
    s = nodes.seen()
    lines = [f"{n['name']}: {s.get(n['name'], {}).get('state', '?')}" + (f" ({s[n['name']]['why']})" if s.get(n["name"], {}).get("why") else "") for n in card.get("nodes", [])]
    return any(s.get(n["name"], {}).get("state") in ("free", "busy", "owner") for n in card.get("nodes", [])), "; ".join(lines) or "no machines yet"


def ask(card, system, prompt, timeout=300):
    node = nodes.claim("chat")
    if not node:
        raise Busy("none of the machines is free right now")
    try:
        r = nodes.chat(node, [{"role": "system", "content": system}, {"role": "user", "content": prompt}], max_tokens=3000, timeout=timeout)
        return f"[{node['name']}] " + cards.connector("openai_api").text_of(r["message"])
    finally:
        nodes.release(node["name"])


def work(card, step):
    need = step.need
    node = nodes.claim(step.id, need, prefer=step.node)
    if not node:
        known = [n for n in nodes.seen().values() if n.get("context")]
        if known and not any(nodes.fits(n, need) for n in known):
            return Result("ERROR", f"no friend's machine has room for this step (it needs {need['context']:,} tokens of context{' and image input' if need['vision'] else ''})")
        return Result("LATER", "no friend's machine is free")
    held = [node]
    step.on_node(node["name"])

    def call(messages, tools, timeout):
        start, failed = time.time(), ()
        while True:
            cur = held[0]
            try:
                return nodes.chat(cur, messages, tools, max_tokens=int(card.get("max_tokens") or 6000), timeout=timeout)
            except (ModelOff, Busy, Quota) as e:
                why = f"{cur['name']}: {e}"
                failed = (cur["name"],)
            step.check_stop()
            other = nodes.claim(step.id, {**need, "context": max(need.get("context", 0), int(toolloop.size(messages) * 1.2))}, skip=failed)
            if other:
                nodes.release(held[0]["name"])
                held[0] = other
                step.on_node(other["name"])
                step.log(f"\n[moved to {other['name']}: {why}]")
                continue
            if time.time() - start > PATIENCE_SEC:
                raise ModelOff(why)
            step.note(f"waiting ({why})")
            time.sleep(AGAIN_SEC)
            nodes.probe(held[0])

    try:
        return toolloop.run(card, step, call, vision=bool(need.get("vision")),
                            context=lambda: int(nodes.seen().get(held[0]["name"], {}).get("context") or 16384))
    except (ModelOff, Busy, Quota) as e:
        return Result("LATER", str(e))
    except Stopped:  # a CardError too, but nothing went wrong
        raise
    except CardError as e:
        return Result("ERROR", f"{held[0]['name']}: {e}")
    finally:
        nodes.release(held[0]["name"])
