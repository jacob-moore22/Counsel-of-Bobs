"""Any server that speaks the OpenAI chat API: LM Studio, Ollama, llama.cpp and vLLM on your own hardware, or a paid
service such as OpenRouter. This one connector covers them all; the card says which server and model.

Card settings: url (ending in /v1), model, context, vision, key_name (paid services), extra (added to every request),
effort (reasoning effort, if the server supports it), max_tokens, timeout (seconds for one answer).
"""
import re
import time
import urllib.parse

from core import cards, settings as S, toolloop, turns, web
from core.errors import Busy, CardError, ModelOff

LABEL = "A model server (LM Studio, Ollama, llama.cpp, vLLM) or an API like OpenRouter"
SHORT = "API"
KIND = "api"
PROCESSES = ("llama-server", "lm-studio", "lms", ".lmstudio", "ollama", "vllm")
SERVERS = [  # shown when you add a card
    ("LM Studio", "http://127.0.0.1:1234/v1"),
    ("Ollama", "http://127.0.0.1:11434/v1"),
    ("llama.cpp's llama-server", "http://127.0.0.1:8080/v1"),
    ("OpenRouter (paid, needs a key)", "https://openrouter.ai/api/v1"),
    ("Another address", ""),
]


def found():
    return ""  # nothing to install here


def models(url, key="", timeout=5):
    d = web.call(url.rstrip("/") + "/models", key=key, timeout=timeout)
    return [m["id"] for m in d.get("data", []) if isinstance(m, dict) and "embed" not in m.get("id", "embed").lower()]


def details(url, model, timeout=5):
    """What the server says about a model: {"context", "vision"}. Each server tells it its own way; {} if it doesn't."""
    root = re.sub(r"/v1/?$", "", url)
    out = {}
    try:  # LM Studio
        for m in web.call(root + "/api/v0/models", timeout=timeout).get("data", []):
            if m.get("id") == model:
                ctx = m.get("loaded_context_length")
                return {**({"context": int(ctx)} if ctx else {}), "vision": m.get("type") == "vlm"}
    except (CardError, ValueError, TypeError, AttributeError):
        pass
    try:  # llama.cpp
        d = web.call(root + "/props", timeout=timeout)
        out["context"] = int(d["default_generation_settings"]["n_ctx"])
        out["vision"] = bool((d.get("modalities") or {}).get("vision"))
        return out
    except (CardError, KeyError, ValueError, TypeError, AttributeError):
        pass
    try:  # Ollama
        for m in web.call(root + "/api/ps", timeout=timeout).get("models", []):
            if m.get("name") == model or m.get("model") == model:
                out["context"] = int(m.get("context_length") or 0) or None
        d = web.call(root + "/api/show", {"model": model}, timeout=timeout)
        out["vision"] = "vision" in (d.get("capabilities") or [])
    except (CardError, ValueError, TypeError, AttributeError):
        pass
    return {k: v for k, v in out.items() if v is not None}


def is_local(card):
    return not cards.why_not_shareable(card)


def chat(card, messages, tools=None, max_tokens=None, timeout=None, effort=None):
    """One answer. Returns {"message", "usage", "seconds", "cut"} (cut = it hit the length limit)."""
    body = {"model": card["model"], "messages": messages, "max_tokens": int(max_tokens or card.get("max_tokens") or 6000)}
    if card.get("temperature") is not None:
        body["temperature"] = card["temperature"]
    if tools:
        body["tools"] = tools
    if effort or card.get("effort"):
        body["reasoning_effort"] = effort or card["effort"]
    body.update(card.get("extra") or {})
    key = S.get_key(card.get("key_name"))
    if card.get("key_name") and not key:
        raise CardError(f"no key saved for {card['key_name']}. Run: agents key {card['key_name']}")
    t = time.time()
    with turns.Holding(is_local(card)):
        for attempt in range(3):
            try:
                d = web.call(card["url"].rstrip("/") + "/chat/completions", body, key=key, timeout=timeout or card.get("timeout") or 900)
                break
            except Busy:
                if attempt == 2:
                    raise
                time.sleep(4)
    try:
        msg = d["choices"][0]["message"]
    except (KeyError, IndexError, TypeError):
        raise CardError("the server's answer had no message in it: " + str(d)[:200])
    return {"message": msg, "usage": d.get("usage") or {}, "seconds": time.time() - t, "cut": d["choices"][0].get("finish_reason") == "length"}


def text_of(message):
    return re.sub(r"<think>.*?</think>", "", message.get("content") or "", flags=re.S).strip()


def check(card):
    """(works, what to tell the owner)"""
    try:
        have = models(card["url"], S.get_key(card.get("key_name")))
    except ModelOff as e:
        return False, f"{e}. Is the server running?"
    except CardError as e:
        return False, str(e)
    if card["model"] not in have:
        return False, f"the server doesn't list {card['model']}. It has: {', '.join(have[:8]) or 'no models'}"
    try:
        r = chat(card, [{"role": "user", "content": "Reply with just: ok"}], max_tokens=2000, timeout=300)
    except CardError as e:
        return False, str(e)
    n = r["usage"].get("completion_tokens")
    return True, f"answered in {r['seconds']:.0f}s" + (f" ({n / max(r['seconds'], .1):.0f} tokens a second)" if n and n > 20 else "")


def ask(card, system, prompt, timeout=300):
    r = chat(card, [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
             max_tokens=max(4000, int(card.get("max_tokens") or 0)), timeout=timeout, effort=card.get("chat_effort"))
    return text_of(r["message"])


def work(card, step):
    with turns.Holding(is_local(card)):  # for the whole step, so friends don't slip in while a command runs
        return toolloop.run(card, step, lambda messages, tools, timeout: chat(card, messages, tools, timeout=timeout),
                            context=int(card.get("context") or 32768), vision=bool(card.get("vision")))


def server_name(card):
    return urllib.parse.urlparse(card.get("url", "")).netloc


# ---- OpenRouter's balance, for the dashboard ----

def is_openrouter(card):
    return card.get("harness") == "openai_api" and server_name(card) == "openrouter.ai"


def balance(card):
    """Dollars left to spend: the account's balance or the key's monthly budget, whichever is smaller. None if unknown."""
    key = S.get_key(card.get("key_name"))
    c = web.call("https://openrouter.ai/api/v1/credits", key=key, timeout=10).get("data", {})
    k = web.call("https://openrouter.ai/api/v1/key", key=key, timeout=10).get("data", {})
    left = [v for v in ((c["total_credits"] - c["total_usage"]) if c.get("total_credits") is not None and c.get("total_usage") is not None else None,
                        k.get("limit_remaining")) if v is not None]
    return min(left) if left else None
