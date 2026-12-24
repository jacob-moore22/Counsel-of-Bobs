"""The board in your terminal: an info header, a card per agent on the left, the selected card's chat on the right.

Reads the plain files in data/ and cards/. The network bits (weather if you turn it on, whether your model servers are up,
an OpenRouter balance if a card uses it) run in background threads.
"""
import curses
import glob
import os
import re
import shutil
import subprocess
import sys
import textwrap
import threading
import time
import unicodedata
import urllib.parse
from collections import deque
from datetime import datetime, timezone

from . import board, cards, engine, lessons, nodes, settings as S, web
from .sandbox import last_failure

EVERYONE = board.EVERYONE
STALE_MIN = {"cli": 15, "api": 6, "remote": 6}  # RUNNING with no update this long shows as STALE
STALE_DEFAULT = 15
MAX_LOG_LINES = 8
CHAT_MESSAGES = 4                                     # used by --once
TAIL_BYTES = 200 * 1024                               # read only the tail of very long logs
CHAT_TAIL_BYTES = 64 * 1024
DATA_INTERVAL = 1.0
FLASH_SEC = 8.0
NARROW_COLS = 120
MIN_LEFT_COLS = 60

CLEAR_BTN = None  # (row, first col, last col) of the clickable [ clear chat ] in the chat pane
ALIVE_FILE = os.path.join(S.RUN, "watcher_alive")  # touched by the watcher every few seconds
CARDS = {}  # name -> card, refreshed with the rest of the data
LOW_BALANCE = 2.0  # dollars left on a paid API before the header flags it


def when_read(name):
    """What happens to a message, shown after sending one."""
    if not watcher_on():
        return "The watcher is off, so nobody answers until it's back on."
    c = CARDS.get(name)
    if name == EVERYONE:
        return "The others speak up if they have something; the lead answers."
    if not c:
        return "It isn't a card, so nobody may be reading this."
    d = board.status(name)
    if d.get("state") == "BLOCKED":
        return f"{name.capitalize()} takes it as the answer and carries on."
    if d.get("state") == "RUNNING" and "lead" not in c["roles"] and name != cards.REMOTE:
        return "It's in the middle of a step and reads this " + ("at its next move." if cards.connector(c["harness"]).KIND == "api" else "when the step is done.")
    return "Friends' machines see this chat when they answer." if name == cards.REMOTE else "It answers here in a moment."


LABEL = {
    "RUNNING": "RUNNING",
    "WAITING": "WAITING - between chunks",
    "BLOCKED": "BLOCKED - needs input",
    "ERROR": "ERROR",
    "STALE": "STALE? - no update lately",
    "DONE": "DONE",
    "IDLE": "IDLE",
    "GROUP": "everyone",
}
SHORT_BADGE = {
    "RUNNING": "RUNNING",
    "WAITING": "WAITING",
    "BLOCKED": "BLOCKED",
    "ERROR": "ERROR",
    "STALE": "STALE",
    "DONE": "DONE",
    "IDLE": "IDLE",
    "GROUP": "BROADCAST",
}
ISO = re.compile(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ) ")
CHAT_WHO = re.compile(r"^([A-Za-z0-9_.\- ]{1,24}):\s*(.*)$")
_last_good = {}

# Color pair IDs
P_BG = 1
P_RAIN_HEAD = 2
P_RAIN_1 = 3
P_RAIN_2 = 4
P_RAIN_3 = 5
P_RAIN_4 = 6
P_RAIN_5 = 7
P_TITLE = 8
P_TITLE_ACC = 9
P_BORDER_DIM = 10
P_BORDER_SEL = 11
P_TEXT = 12
P_TEXT_BRIGHT = 13
P_TEXT_WHITE = 14
P_TEXT_DIM = 15
P_WATCH_ON = 16
P_WATCH_OFF = 17
P_WHO_YOU = 18
P_WHO_AGENT = 19
P_UNREAD = 20
P_ST_RUNNING = 21
P_ST_WAITING = 22
P_ST_BLOCKED = 23
P_ST_ERROR = 24
P_ST_DONE = 25
P_ST_IDLE = 26
P_ST_GROUP = 27
P_PROMPT = 28
P_CURSOR = 29
P_FLASH = 30
P_SCROLL = 31
P_HELP = 32
P_HELP_KEY = 33
P_BIG = 34
P_HEADING = 35
P_DIVIDER = 36

STATE_PAIR = {
    "RUNNING": P_ST_RUNNING,
    "WAITING": P_ST_WAITING,
    "BLOCKED": P_ST_BLOCKED,
    "ERROR": P_ST_ERROR,
    "STALE": P_ST_ERROR,
    "DONE": P_ST_DONE,
    "IDLE": P_ST_IDLE,
    "GROUP": P_ST_GROUP,
}


# ---------------------------------------------------------------------------
# Data & formatting helpers (preserved from input/agents.py)
# ---------------------------------------------------------------------------

def parse_status(path):
    d = {}
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            k, sep, v = line.rstrip("\n").partition("=")
            if sep:
                d[k.strip()] = v
    return d


def load_agents():
    """Every card (idle ones too), plus anything else that reports to the board. The shared chat comes first, once there
    are two cards to share it."""
    team = cards.load_all()
    CARDS.clear()
    CARDS.update({c["name"]: c for c in team})
    out = []
    for c in team:
        d = parse(c["name"]) or {"state": "IDLE", "updated": S.now_iso(), "note": "ready"}
        out.append((c["name"], d))
    for path in sorted(glob.glob(os.path.join(S.STATUS, "*.txt"))):
        name = os.path.basename(path)[:-4]
        if name not in CARDS and not cards.get(name):
            d = parse(name)
            if d:
                out.append((name, d))
    if sum(n != cards.REMOTE for n in CARDS) >= 2:
        out.insert(0, everyone_entry())
    return out


def parse(name):
    try:
        d = parse_status(os.path.join(S.STATUS, name + ".txt"))
    except OSError:
        return _last_good.get(name)
    if "state" in d and "updated" in d:
        _last_good[name] = d
    return _last_good.get(name)


def everyone_entry():
    """The shared chat's box."""
    path = os.path.join(S.CHAT, EVERYONE + ".md")
    try:
        ts = os.path.getmtime(path)
    except OSError:
        ts = time.time()
    first = next((n for n, c in CARDS.items() if "lead" in c["roles"]), None)
    return (EVERYONE, {"state": "GROUP", "updated": S.now_iso(ts), "log": path,
                       "note": "Every card sees it. " + (f"{first.capitalize()} leads: ask here and it plans the job." if first else "No card has the lead role yet, so jobs can't be started.")})


def is_chat(path):
    try:
        return os.path.dirname(os.path.realpath(path)) == os.path.realpath(S.CHAT)
    except OSError:
        return False


def utc_ts(s):
    try:
        return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()
    except (TypeError, ValueError):
        return None


def ago(sec):
    sec = max(0, int(sec))
    if sec < 60:
        return f"{sec}s ago"
    if sec < 3600:
        return f"{sec // 60}m ago"
    if sec < 86400:
        return f"{sec // 3600}h {sec % 3600 // 60}m ago"
    return f"{sec // 86400}d ago"


def clock(ts):
    return datetime.fromtimestamp(ts).strftime("%-I:%M %p")


def clock_full(ts):
    return datetime.fromtimestamp(ts).strftime("%b %-d, %-I:%M %p")


def watcher_age():
    try:
        return max(0.0, time.time() - os.path.getmtime(ALIVE_FILE))
    except OSError:
        return None


def watcher_on():
    age = watcher_age()
    return age is not None and age < 30


def effective_state(name, d, now):
    state = d.get("state", "?").upper()
    ts = utc_ts(d.get("updated")) or d.get("_mtime", now)
    c = CARDS.get(name)
    limit = STALE_MIN.get(cards.connector(c["harness"]).KIND, STALE_DEFAULT) if c else STALE_DEFAULT
    if state == "RUNNING" and now - ts > limit * 60 and not (c and cards.connector(c["harness"]).KIND == "api" and now - ts < 1800):
        state = "STALE"
    return state, ts


def log_path(name, d):
    """The agent's own log file, or its history file if it has none."""
    path = d.get("log", "")
    if path and not os.path.isabs(path):
        path = os.path.join(S.BASE, path)
    if not path or not os.path.exists(path):
        path = os.path.join(S.STATUS, name + ".log")
    return path


def clean_text(s):
    """Keep text strictly 1-cell-wide monospace safe (no control/zero-width/PUA/emoji)."""
    if not s:
        return ""
    s = s.replace("\t", "  ").replace("\xa0", " ").replace("\r", "")
    out = []
    for ch in s:
        o = ord(ch)
        if o < 32 or (0x7F <= o <= 0x9F):
            continue
        if o < 127:
            out.append(ch)
            continue
        cat = unicodedata.category(ch)
        if cat in ("Cf", "Cc", "Co", "Cn", "Cs"):
            continue
        eaw = unicodedata.east_asian_width(ch)
        if eaw in ("W", "F"):
            # Skip wide/emoji glyphs in grid cells to keep borders exact
            out.append("?")
            continue
        out.append(ch)
    return "".join(out)


def clip(s, width):
    """Clip text cleanly to width cells, appending … when truncated."""
    if width <= 0:
        return ""
    if len(s) <= width:
        return s
    if width == 1:
        return "…"
    return s[: width - 1] + "…"


def fmt_bytes(n):
    if n < 1024:
        return f"{n} B"
    if n < 1024 * 1024:
        return f"{n / 1024:.0f} KB"
    return f"{n / (1024 * 1024):.1f} MB"


# ---------------------------------------------------------------------------
# Plain-text --once snapshot (preserved from input/agents.py)
# ---------------------------------------------------------------------------

def log_tail(name, d, n):
    """Last n non-empty lines of the agent's log (UTC timestamps shown as local time)."""
    if n <= 0:
        return []
    path = log_path(name, d)
    start = 0
    try:
        with open(path, "rb") as f:
            size = f.seek(0, 2)
            start = max(0, size - 16384)
            f.seek(start)
            text = f.read().decode("utf-8", "replace")
    except OSError:
        return []
    lines = text.splitlines()
    if start > 0:
        lines = lines[1:]
    lines = [l.rstrip().replace("\t", "  ") for l in lines if l.strip() and not l.strip().startswith("```")]
    if is_chat(path):
        msgs = []
        for l in lines:
            m = ISO.match(l)
            if m:
                msgs.append(clock(utc_ts(m.group(1))) + "  " + l[m.end():])
            elif msgs:
                msgs[-1] += " " + l.strip()
        return msgs[-min(n, CHAT_MESSAGES):]
    lines = [clock(utc_ts(m.group(1))) + "  " + l[m.end():] if (m := ISO.match(l)) else l for l in lines]
    return lines[-n:]


def print_once():
    width = shutil.get_terminal_size((100, 24)).columns
    agents = load_agents()
    now = time.time()
    print(f"AI agents   {datetime.now().strftime('%-I:%M:%S %p')}   {'watcher on' if watcher_on() else 'watcher off'}")
    print()
    if not agents:
        print("No cards yet. Add one with: agents add")
        return
    for i, (name, d) in enumerate(agents, 1):
        state, ts = effective_state(name, d, now)
        info = []
        if d.get("job"):
            info.append("job: " + d["job"])
        if d.get("chunk"):
            info.append("chunk " + d["chunk"])
        info.append(f"updated {ago(now - ts)} ({clock(ts)})")
        head = f"{i} {name.upper():<7} {LABEL.get(state, state)}   " + "   ".join(info)
        print(head[:width])
        print(("  " + (d.get("note") or "-"))[:width])
        if name in CARDS:
            print(f"  runs on: {cards.label(CARDS[name])}   roles: {', '.join(CARDS[name]['roles'])}"[:width])
        for row in machine_rows() if name == cards.REMOTE else []:
            print("  " + "".join(t for t, _ in row)[:width])
        if name in CARDS and board.waiting(name):
            print(f"  {len(board.waiting(name))} message(s) waiting to be read")
        for line in log_tail(name, d, MAX_LOG_LINES):
            print(("    " + line)[:width])
        print("-" * min(width, 72))
    for j in engine.all_jobs(active=True):
        print(f"job {j['id']}: {j['state']}, {sum(x['state'] == 'DONE' for x in j['steps'])}/{len(j['steps'])} steps" + (f". {j['note']}" if j["note"] else ""))


# ---------------------------------------------------------------------------
# Resource use per agent (informational; read from /proc and /sys, no network)
# ---------------------------------------------------------------------------

def gb(n):
    return f"{n / 2**30:.1f}G" if n >= 2**30 else f"{n / 2**20:.0f}M"


class Resources:
    """CPU and RAM of each card's programs on this computer, plus the GPU for cards whose model runs here.
    CPU is % of one core, like top. Sampled at most every RES_INTERVAL seconds."""
    RES_INTERVAL = 2.0

    def __init__(self):
        self.tick = os.sysconf("SC_CLK_TCK")
        self.page = os.sysconf("SC_PAGE_SIZE")
        self.prev = {}       # pid -> cpu ticks
        self.prev_t = None
        self.last = 0.0
        self.data = {}       # agent -> {"procs", "cpu", "rss"}
        self.gpu = None      # (busy %, vram used, vram total) or None
        self.mem = None      # (used, total) system RAM
        self.nvidia = shutil.which("nvidia-smi") or ""

    @staticmethod
    def owner(argv, wanted):
        exe = os.path.basename(argv[0]) if argv else ""
        script = os.path.basename(argv[1]) if len(argv) > 1 else ""
        return next((h for h, words in wanted.items() if any(w in (exe, script) or (w[0] in "./" and w in argv[0]) for w in words)), None)

    def sample(self):
        now = time.monotonic()
        if now - self.last < self.RES_INTERVAL:
            return
        self.last = now
        cur, data = {}, {}
        wanted = {c["harness"]: cards.connector(c["harness"]).PROCESSES for c in list(CARDS.values())}
        for pid in os.listdir("/proc"):
            if not pid.isdigit():
                continue
            try:
                with open(f"/proc/{pid}/cmdline", "rb") as f:
                    argv = f.read().split(b"\0")
                argv = [a.decode("utf-8", "replace") for a in argv if a]
                who = self.owner(argv, wanted) if argv else None
                if not who:
                    continue
                with open(f"/proc/{pid}/stat") as f:
                    st = f.read().rsplit(")", 1)[1].split()
                ticks = int(st[11]) + int(st[12])
                rss = int(st[21]) * self.page
            except (OSError, ValueError, IndexError):
                continue
            cur[pid] = ticks
            a = data.setdefault(who, {"procs": 0, "cpu": 0.0, "rss": 0})
            a["procs"] += 1
            a["rss"] += rss
            if self.prev_t is not None and pid in self.prev:
                a["cpu"] += (ticks - self.prev[pid]) / self.tick / max(0.1, now - self.prev_t) * 100
        self.prev, self.prev_t, self.data = cur, now, data
        self.gpu = self._gpu()
        self.mem = self._mem()

    def _gpu(self):
        """(busy %, memory used, memory total) of the biggest graphics card. AMD tells it in /sys, Nvidia through nvidia-smi."""
        best = None
        for dev in glob.glob("/sys/class/drm/card*/device"):
            try:
                total = int(S.read(dev + "/mem_info_vram_total"))
                got = (int(S.read(dev + "/gpu_busy_percent")), int(S.read(dev + "/mem_info_vram_used")), total)
            except ValueError:
                continue
            if not best or total > best[2]:
                best = got
        if best is None and self.nvidia:
            try:
                out = subprocess.run([self.nvidia, "--query-gpu=utilization.gpu,memory.used,memory.total", "--format=csv,noheader,nounits"],
                                     capture_output=True, text=True, timeout=3).stdout
                rows = [[int(x) for x in l.split(",")] for l in out.strip().splitlines()]
                busy, used, total = max(rows, key=lambda r: r[2])
                best = (busy, used * 2**20, total * 2**20)
            except (OSError, ValueError, subprocess.SubprocessError):
                self.nvidia = ""  # don't keep trying
        return best

    @staticmethod
    def _mem():
        try:
            info = {}
            with open("/proc/meminfo") as f:
                for line in f:
                    k, v = line.split(":", 1)
                    info[k] = int(v.split()[0]) * 1024
            return info["MemTotal"] - info["MemAvailable"], info["MemTotal"]
        except (OSError, KeyError, ValueError):
            return None

    def spans(self, name):
        """One summary line for an agent's card, as (text, kind) spans."""
        c = CARDS.get(name)
        if not c or name == cards.REMOTE:
            return []
        here = c["harness"] != "openai_api" or not cards.why_not_shareable(c)
        if not here:
            return []  # the model runs on someone else's servers
        a = self.data.get(c["harness"])
        if not a:
            out = [("RES   ", "dim"), ("no processes running here", "dim")]
        else:
            out = [("RES   ", "dim"), (f"CPU {a['cpu']:.0f}%", "text"), (" · ", "dim"),
                   (f"RAM {gb(a['rss'])}", "text")]
        if c["harness"] == "openai_api" and self.gpu:
            busy, used, total = self.gpu
            out += [(" · ", "dim"), (f"GPU {busy}%", "text"), (" · ", "dim"),
                    (f"VRAM {used / 2**30:.1f}/{total / 2**30:.0f}G", "text")]
        return out


RES = Resources()


# ---------------------------------------------------------------------------
# Cached chat & log loaders (tail up to 200 KB)
# ---------------------------------------------------------------------------

class DataCache:
    """Caches file reads by (path, mtime, size) and wrapped logs by width."""

    def __init__(self):
        self._chat_cache = {}   # name -> (sig, list[(ts_str, who, text)])
        self._act_cache = {}    # path -> (sig, list[str])
        self._log_cache = {}    # path -> (sig, truncated_info, list[raw_entry])
        self._wrap_cache = {}   # (path, sig, width) -> list[list[(text, kind)]]

    def _file_sig(self, path):
        try:
            st = os.stat(path)
            return (st.st_mtime_ns, st.st_size)
        except OSError:
            return None

    def get_chat(self, name):
        """Return list of (local_time_str, who, text) from data/chat/<name>.md."""
        path = os.path.join(S.CHAT, name + ".md")
        sig = self._file_sig(path)
        if sig is None:
            return []
        cached = self._chat_cache.get(name)
        if cached and cached[0] == sig:
            return cached[1]
        try:
            with open(path, "rb") as f:
                size = f.seek(0, 2)
                start = max(0, size - CHAT_TAIL_BYTES)
                f.seek(start)
                raw = f.read().decode("utf-8", "replace")
        except OSError:
            return []
        lines = raw.splitlines()
        if start > 0 and lines:
            lines = lines[1:]
        msgs = []
        for l in lines:
            s = l.strip()
            if not s or s.startswith("```"):
                continue
            m = ISO.match(l)
            if m:
                t = utc_ts(m.group(1))
                tstr = clock(t) if t is not None else m.group(1)
                rest = clean_text(l[m.end():].strip())
                wm = CHAT_WHO.match(rest)
                if wm:
                    msgs.append([tstr, wm.group(1).strip(), wm.group(2).strip()])
                else:
                    msgs.append([tstr, "", rest])
            elif msgs:
                extra = clean_text(s)
                if extra:
                    msgs[-1][2] = (msgs[-1][2] + " " + extra).strip()
        result = [(t, w, txt) for t, w, txt in msgs]
        self._chat_cache[name] = (sig, result)
        return result

    def get_activity(self, name, d, max_lines=24):
        """Return recent non-chat log lines for card spare rows (cached)."""
        if name == EVERYONE:
            return []
        path = log_path(name, d)
        if is_chat(path):
            alt = os.path.join(S.STATUS, name + ".log")
            if not os.path.exists(alt):
                return []
            path = alt
        sig = self._file_sig(path)
        if sig is None:
            return []
        cached = self._act_cache.get(path)
        if cached and cached[0] == sig:
            return cached[1][-max_lines:]
        start = 0
        try:
            with open(path, "rb") as f:
                size = f.seek(0, 2)
                start = max(0, size - 16384)
                f.seek(start)
                raw = f.read().decode("utf-8", "replace")
        except OSError:
            return []
        lines = raw.splitlines()
        if start > 0 and lines:
            lines = lines[1:]
        cleaned = []
        for l in lines:
            st = l.strip()
            if not st or st.startswith("```"):
                continue
            m = ISO.match(l)
            if m:
                t = utc_ts(m.group(1))
                tstr = clock(t) if t is not None else m.group(1)
                cleaned.append(clean_text(tstr + "  " + l[m.end():].strip()))
            else:
                cleaned.append(clean_text(l.rstrip()))
        result = cleaned[-40:]
        self._act_cache[path] = (sig, result)
        return result[-max_lines:]

    def _load_log_entries(self, path, sig):
        cached = self._log_cache.get(path)
        if cached and cached[0] == sig:
            return cached[1], cached[2]
        trunc_note = ""
        try:
            with open(path, "rb") as f:
                size = f.seek(0, 2)
                start = max(0, size - TAIL_BYTES)
                f.seek(start)
                raw = f.read().decode("utf-8", "replace")
                if start > 0:
                    trunc_note = f"... showing last {fmt_bytes(TAIL_BYTES)} of {fmt_bytes(size)} ..."
        except OSError:
            return "", []
        raw_lines = raw.splitlines()
        if start > 0 and raw_lines:
            raw_lines = raw_lines[1:]
        entries = []
        if trunc_note:
            entries.append(("trunc", "", "", trunc_note))
        chat_file = is_chat(path)
        last_blank = True
        for l in raw_lines:
            st = l.strip()
            if st.startswith("```"):
                continue
            if not st:
                if not last_blank and entries:
                    entries.append(("blank", "", "", ""))
                    last_blank = True
                continue
            m = ISO.match(l)
            if m:
                if entries and not last_blank:
                    entries.append(("blank", "", "", ""))
                t = utc_ts(m.group(1))
                ts_label = clock_full(t) if t is not None else m.group(1)
                rest = clean_text(l[m.end():].rstrip())
                if chat_file:
                    wm = CHAT_WHO.match(rest)
                    if wm:
                        entries.append(("chat", ts_label, wm.group(1).strip(), wm.group(2).strip()))
                    else:
                        entries.append(("iso", ts_label, "", rest))
                else:
                    entries.append(("iso", ts_label, "", rest))
                last_blank = False
            else:
                txt = clean_text(l.rstrip())
                if st.startswith("#"):
                    entries.append(("heading", "", "", txt))
                elif st.startswith(("- ", "* ")) or (len(st) > 2 and st[0].isdigit() and st[1:3] in (". ", ") ")):
                    entries.append(("bullet", "", "", txt))
                else:
                    entries.append(("text", "", "", txt))
                last_blank = False
        while entries and entries[-1][0] == "blank":
            entries.pop()
        self._log_cache[path] = (sig, trunc_note, entries)
        return trunc_note, entries

    def get_wrapped_log(self, name, d, width, path=None):
        """Return list of visual rows, each a list of (text, pair_key). path overrides the agent's log."""
        width = max(12, width)
        path = path or log_path(name, d)
        sig = self._file_sig(path)
        if sig is None:
            return [[("(no messages yet. Press Enter to write one.)", "dim")]]
        key = (path, sig, width)
        cached = self._wrap_cache.get(key)
        if cached is not None:
            return cached
        # Keep wrap cache bounded
        if len(self._wrap_cache) > 40:
            self._wrap_cache.clear()
        _, entries = self._load_log_entries(path, sig)
        if not entries:
            out = [[("(empty log)", "dim")]]
            self._wrap_cache[key] = out
            return out
        out = []
        for kind, ts_label, who, txt in entries:
            if kind == "blank":
                out.append([("", "text")])
                continue
            if kind == "trunc":
                out.append([(clip(txt, width), "dim")])
                continue
            if kind == "chat":
                who_kind = "who_you" if who.lower() in ("you", S.owner().lower()) else "who_agent"
                prefix = f"{ts_label}  {who}: "
                if len(prefix) < width - 10:
                    first_room = width - len(prefix)
                    wrapped = textwrap.wrap(txt, width=first_room, break_long_words=True,
                                            break_on_hyphens=False) or [""]
                    out.append([(ts_label + "  ", "dim"), (who + ": ", who_kind), (wrapped[0], "text_bright" if who_kind == "who_you" else "text")])
                    if len(wrapped) > 1:
                        rest_text = " ".join(wrapped[1:])
                        cont_indent = "  "
                        cont_w = max(8, width - len(cont_indent))
                        for wline in textwrap.wrap(rest_text, width=cont_w, break_long_words=True, break_on_hyphens=False):
                            out.append([(cont_indent + wline, "text_bright" if who_kind == "who_you" else "text")])
                else:
                    out.append([(ts_label + "  ", "dim"), (clip(who + ":", max(1, width - len(ts_label) - 2)), who_kind)])
                    for wline in textwrap.wrap(txt, width=max(8, width - 2), break_long_words=True, break_on_hyphens=False) or [""]:
                        out.append([("  " + wline, "text")])
                continue
            if kind == "iso":
                prefix = f"{ts_label}  "
                first_w = max(8, width - len(prefix))
                # Highlight leading state keyword if present
                state_tok = None
                body = txt
                parts = txt.split(None, 1)
                if parts and parts[0].rstrip(":") in STATE_PAIR:
                    state_tok = parts[0]
                    body = (" " + parts[1]) if len(parts) > 1 else ""
                if len(prefix) < width - 10:
                    first_lead = (state_tok + body) if state_tok else txt
                    wrapped = textwrap.wrap(first_lead, width=first_w, break_long_words=True,
                                            break_on_hyphens=False) or [""]
                    row = [(prefix, "dim")]
                    if state_tok and wrapped[0].startswith(state_tok):
                        row.append((state_tok, "state:" + state_tok.rstrip(":")))
                        rem = wrapped[0][len(state_tok):]
                        if rem:
                            row.append((rem, "text"))
                    else:
                        row.append((wrapped[0], "text"))
                    out.append(row)
                    if len(wrapped) > 1:
                        rest_text = " ".join(wrapped[1:])
                        for wline in textwrap.wrap(rest_text, width=max(8, width - 2), break_long_words=True, break_on_hyphens=False):
                            out.append([("  " + wline, "text")])
                else:
                    out.append([(clip(prefix, width), "dim")])
                    for wline in textwrap.wrap(txt, width=max(8, width - 2), break_long_words=True, break_on_hyphens=False) or [""]:
                        out.append([("  " + wline, "text")])
                continue
            if kind == "heading":
                for wline in textwrap.wrap(txt, width=width, break_long_words=True, break_on_hyphens=False) or [""]:
                    out.append([(wline, "heading")])
                continue
            if kind == "bullet":
                lead_len = len(txt) - len(txt.lstrip(" "))
                lead = txt[:lead_len]
                sub = " " * (lead_len + 2)
                for j, wline in enumerate(textwrap.wrap(txt.lstrip(" "), width=max(8, width - lead_len),
                                                        break_long_words=True, break_on_hyphens=False) or [""]):
                    if j == 0:
                        marker_end = wline.find(" ")
                        if marker_end > 0 and marker_end <= 3:
                            out.append([(lead, "text"), (wline[:marker_end], "bright_accent"), (wline[marker_end:], "text")])
                        else:
                            out.append([(lead + wline, "text")])
                    else:
                        out.append([(clip(sub, max(0, width - 8)) + wline, "text")])
                continue
            # Regular text line: preserve modest leading indent
            lead_len = min(len(txt) - len(txt.lstrip(" ")), max(0, width // 4))
            lead = " " * lead_len
            inner_w = max(8, width - lead_len)
            for wline in textwrap.wrap(txt.lstrip(" "), width=inner_w, break_long_words=True, break_on_hyphens=False) or [""]:
                out.append([(lead + wline, "text")])
        self._wrap_cache[key] = out
        return out


# ---------------------------------------------------------------------------
# Color setup (256-color Matrix palette + 8-color fallback)
# ---------------------------------------------------------------------------

def init_colors():
    """Initialize all color pairs on a pure black background."""
    curses.start_color()
    has256 = curses.COLORS >= 256
    bg = curses.COLOR_BLACK

    if has256:
        palette = {
            P_BG: (34, bg),
            P_RAIN_HEAD: (194, bg),
            P_RAIN_1: (46, bg),
            P_RAIN_2: (40, bg),
            P_RAIN_3: (34, bg),
            P_RAIN_4: (28, bg),
            P_RAIN_5: (22, bg),
            P_TITLE: (194, bg),
            P_TITLE_ACC: (46, bg),
            P_BORDER_DIM: (28, bg),
            P_BORDER_SEL: (46, bg),
            P_TEXT: (40, bg),
            P_TEXT_BRIGHT: (157, bg),
            P_TEXT_WHITE: (194, bg),
            P_TEXT_DIM: (28, bg),
            P_WATCH_ON: (46, bg),
            P_WATCH_OFF: (196, bg),
            P_WHO_YOU: (157, bg),
            P_WHO_AGENT: (49, bg),
            P_UNREAD: (214, bg),
            P_ST_RUNNING: (46, bg),
            P_ST_WAITING: (214, bg),
            P_ST_BLOCKED: (201, bg),
            P_ST_ERROR: (196, bg),
            P_ST_DONE: (51, bg),
            P_ST_IDLE: (28, bg),
            P_ST_GROUP: (49, bg),
            P_PROMPT: (46, bg),
            P_CURSOR: (0, 46),
            P_FLASH: (194, 22),
            P_SCROLL: (157, 22),
            P_HELP: (34, bg),
            P_HELP_KEY: (157, bg),
            P_BIG: (46, bg),
            P_HEADING: (157, bg),
            P_DIVIDER: (34, bg),
        }
    else:
        g, r, y, c, m, w = (
            curses.COLOR_GREEN, curses.COLOR_RED, curses.COLOR_YELLOW,
            curses.COLOR_CYAN, curses.COLOR_MAGENTA, curses.COLOR_WHITE,
        )
        palette = {
            P_BG: (g, bg),
            P_RAIN_HEAD: (w, bg),
            P_RAIN_1: (g, bg),
            P_RAIN_2: (g, bg),
            P_RAIN_3: (g, bg),
            P_RAIN_4: (g, bg),
            P_RAIN_5: (g, bg),
            P_TITLE: (w, bg),
            P_TITLE_ACC: (g, bg),
            P_BORDER_DIM: (g, bg),
            P_BORDER_SEL: (g, bg),
            P_TEXT: (g, bg),
            P_TEXT_BRIGHT: (w, bg),
            P_TEXT_WHITE: (w, bg),
            P_TEXT_DIM: (g, bg),
            P_WATCH_ON: (g, bg),
            P_WATCH_OFF: (r, bg),
            P_WHO_YOU: (w, bg),
            P_WHO_AGENT: (c, bg),
            P_UNREAD: (y, bg),
            P_ST_RUNNING: (g, bg),
            P_ST_WAITING: (y, bg),
            P_ST_BLOCKED: (m, bg),
            P_ST_ERROR: (r, bg),
            P_ST_DONE: (c, bg),
            P_ST_IDLE: (g, bg),
            P_ST_GROUP: (c, bg),
            P_PROMPT: (g, bg),
            P_CURSOR: (bg, g),
            P_FLASH: (w, g),
            P_SCROLL: (w, g),
            P_HELP: (g, bg),
            P_HELP_KEY: (w, bg),
            P_BIG: (g, bg),
            P_HEADING: (w, bg),
            P_DIVIDER: (g, bg),
        }
    for pid, (fg, pbg) in palette.items():
        try:
            curses.init_pair(pid, fg, pbg)
        except curses.error:
            pass
    return has256


def build_attrs(has256):
    dim_flag = 0 if has256 else curses.A_DIM
    return {
        "bg": curses.color_pair(P_BG),
        "rain_head": curses.color_pair(P_RAIN_HEAD) | curses.A_BOLD,
        "rain_1": curses.color_pair(P_RAIN_1) | curses.A_BOLD,
        "rain_2": curses.color_pair(P_RAIN_2),
        "rain_3": curses.color_pair(P_RAIN_3),
        "rain_4": curses.color_pair(P_RAIN_4) | dim_flag,
        "rain_5": curses.color_pair(P_RAIN_5) | dim_flag,
        "title": curses.color_pair(P_TITLE) | curses.A_BOLD,
        "title_acc": curses.color_pair(P_TITLE_ACC) | curses.A_BOLD,
        "border_dim": curses.color_pair(P_BORDER_DIM) | dim_flag,
        "border_sel": curses.color_pair(P_BORDER_SEL) | curses.A_BOLD,
        "text": curses.color_pair(P_TEXT),
        "text_bright": curses.color_pair(P_TEXT_BRIGHT) | curses.A_BOLD,
        "text_white": curses.color_pair(P_TEXT_WHITE) | curses.A_BOLD,
        "bright_accent": curses.color_pair(P_BORDER_SEL) | curses.A_BOLD,
        "dim": curses.color_pair(P_TEXT_DIM) | dim_flag,
        "watch_on": curses.color_pair(P_WATCH_ON) | curses.A_BOLD,
        "watch_off": curses.color_pair(P_WATCH_OFF) | curses.A_BOLD,
        "who_you": curses.color_pair(P_WHO_YOU) | curses.A_BOLD,
        "who_agent": curses.color_pair(P_WHO_AGENT) | curses.A_BOLD,
        "unread": curses.color_pair(P_UNREAD) | curses.A_BOLD,
        "prompt": curses.color_pair(P_PROMPT) | curses.A_BOLD,
        "cursor": curses.color_pair(P_CURSOR),
        "flash": curses.color_pair(P_FLASH) | curses.A_BOLD,
        "scroll": curses.color_pair(P_SCROLL) | curses.A_BOLD,
        "help": curses.color_pair(P_HELP),
        "help_key": curses.color_pair(P_HELP_KEY) | curses.A_BOLD,
        "big": curses.color_pair(P_BIG) | curses.A_BOLD,
        "heading": curses.color_pair(P_HEADING) | curses.A_BOLD,
        "divider": curses.color_pair(P_DIVIDER),
        "state:RUNNING": curses.color_pair(P_ST_RUNNING) | curses.A_BOLD,
        "state:WAITING": curses.color_pair(P_ST_WAITING) | curses.A_BOLD,
        "state:BLOCKED": curses.color_pair(P_ST_BLOCKED) | curses.A_BOLD,
        "state:ERROR": curses.color_pair(P_ST_ERROR) | curses.A_BOLD,
        "state:STALE": curses.color_pair(P_ST_ERROR) | curses.A_BOLD,
        "state:DONE": curses.color_pair(P_ST_DONE) | curses.A_BOLD,
        "state:IDLE": curses.color_pair(P_ST_IDLE) | dim_flag,
        "state:GROUP": curses.color_pair(P_ST_GROUP) | curses.A_BOLD,
    }


# ---------------------------------------------------------------------------
# Safe drawing helpers
# ---------------------------------------------------------------------------

def safe_put(scr, y, x, text, attr, max_x=None):
    """Write text safely without raising curses.error at boundaries."""
    if not text or y < 0 or x < 0:
        return
    h, w = scr.getmaxyx()
    if y >= h:
        return
    limit_x = w if max_x is None else min(w, max_x)
    if y == h - 1:
        limit_x = min(limit_x, w - 1)  # avoid scrolling on bottom-right cell
    avail = limit_x - x
    if avail <= 0:
        return
    try:
        scr.addnstr(y, x, text, avail, attr)
    except curses.error:
        pass


def draw_spans(scr, y, x, spans, attrs, max_x):
    cx = x
    for text, kind in spans:
        if cx >= max_x:
            break
        if not text:
            continue
        safe_put(scr, y, cx, text, attrs.get(kind, attrs["text"]), max_x)
        cx += len(text)
    return cx


def fill_row(scr, y, x, width, ch, attr):
    if width <= 0:
        return
    safe_put(scr, y, x, ch * width, attr, x + width)


# ---------------------------------------------------------------------------
# Info header (replaces the Matrix rain): clock, weather, jobs with time left,
# system load, and what needs you. Network bits run in background threads.
# ---------------------------------------------------------------------------

WEATHER_EVERY = 20 * 60      # seconds between weather fetches
WEATHER_FILE = os.path.join(S.RUN, "weather.json")


def _bg_loop(fn, every, first_wait=0):
    def loop():
        time.sleep(first_wait)
        while True:
            try:
                fn()
            except Exception:
                pass
            time.sleep(every)
    threading.Thread(target=loop, daemon=True).start()


class InfoHeader:
    def __init__(self):
        self.place = S.load()["weather"]  # "" = off
        self.rows = 5 if self.place else 4
        self.weather = S.read_json(WEATHER_FILE) if self.place else None
        self.weather_err = ""
        self.servers = {}        # card name -> True (its model server answers) or False
        self.money = {}          # card name -> dollars left, or None if it can't be read
        self.jobs = []
        self.cpu_prev = None
        self.cpu_pct = None
        if self.place:
            wait = max(0, WEATHER_EVERY - (time.time() - self.weather.get("_at", 0))) if self.weather else 0
            _bg_loop(self._fetch_weather, WEATHER_EVERY, first_wait=wait)
        _bg_loop(self._check_servers, 30, first_wait=1)
        _bg_loop(self._check_money, 300, first_wait=1)

    # -- background checks --
    def _fetch_weather(self):
        try:
            d = web.call("https://wttr.in/" + ("" if self.place == "auto" else urllib.parse.quote(self.place)) + "?format=j1", timeout=15, headers={"User-Agent": "curl/8"})
            c, today = d["current_condition"][0], d["weather"][0]
            f = d["nearest_area"][0]["country"][0]["value"] == "United States of America"
            u = "F" if f else "C"
            self.weather = {"_at": time.time(), "unit": u, "place": d["nearest_area"][0]["areaName"][0]["value"],
                            "temp": c["temp_" + u], "feels": c["FeelsLike" + u], "desc": c["weatherDesc"][0]["value"].strip(),
                            "wind": c["windspeedMiles"] + " mph" if f else c["windspeedKmph"] + " km/h", "lo": today["mintemp" + u], "hi": today["maxtemp" + u],
                            "rain": max(int(h.get("chanceofrain", 0)) for h in today["hourly"])}
            self.weather_err = ""
            S.write_json(WEATHER_FILE, self.weather)
        except Exception as e:
            self.weather_err = e.__class__.__name__

    def _check_servers(self):
        out = {}
        api = cards.connector("openai_api")
        for n, c in list(CARDS.items()):
            if c["harness"] == "openai_api" and not cards.why_not_shareable(c):
                try:
                    api.models(c["url"], timeout=4)
                    out[n] = True
                except Exception:
                    out[n] = False
        self.servers = out

    def _check_money(self):
        out = {}
        api = cards.connector("openai_api")
        for n, c in list(CARDS.items()):
            if api.is_openrouter(c):
                try:
                    out[n] = api.balance(c)
                except Exception:
                    out[n] = None
        self.money = out

    def _cpu(self):
        try:
            with open("/proc/stat") as f:
                v = [int(x) for x in f.readline().split()[1:]]
        except (OSError, ValueError):
            return self.cpu_pct
        idle, total = v[3] + v[4], sum(v)
        if self.cpu_prev and total > self.cpu_prev[1]:
            self.cpu_pct = 100 * (1 - (idle - self.cpu_prev[0]) / (total - self.cpu_prev[1]))
        self.cpu_prev = (idle, total)
        return self.cpu_pct

    # -- rows --
    def job_rows(self, agents, now):
        rows = []
        for j in self.jobs:
            done, total = sum(x["state"] == "DONE" for x in j["steps"]), len(j["steps"])
            state = j["state"] if j["state"] == "BLOCKED" or any(x["state"] == "RUNNING" for x in j["steps"]) else "WAITING"
            rows.append([(clip(clean_text(j["title"]), 34), "text_bright"), (" ", "bg"), (SHORT_BADGE.get(state, state), "state:" + state),
                         (f"  {done}/{total} steps", "text"), (f"  {dur(now - (utc_ts(j['created']) or now))} in", "dim")])
        for name, d in agents:  # something else that reports a job of its own
            if name in CARDS or name == EVERYONE or not d.get("job"):
                continue
            state, _ = effective_state(name, d, now)
            if state not in ("RUNNING", "WAITING", "BLOCKED", "STALE"):
                continue
            started, eta = utc_ts(d.get("started")), utc_ts(d.get("eta"))
            row = [(name.capitalize() + " ", "text_bright"), (clean_text(d["job"]), "text"), (" ", "bg"), (SHORT_BADGE.get(state, state), "state:" + state)]
            if started:
                row.append((f"  {dur(now - started)} in", "dim"))
            if eta:
                row.append(("  ~" + dur(eta - now) + " left" if eta > now else "  overdue", "bright_accent"))
            rows.append(row)
        return rows

    def draw(self, scr, attrs, w, agents, unread_map, w_on, now):
        sep = ("   │   ", "border_dim")
        for r in range(self.rows):
            fill_row(scr, r, 0, w, " ", attrs["bg"])
        # title, clock, watcher
        dt = datetime.now()
        left = [(" AI AGENTS", "text_white"), ("  ·  " + S.host(), "dim")]
        right = [(("● watcher on" if w_on else "● watcher OFF"), "watch_on" if w_on else "watch_off"), ("   ", "bg"),
                 (dt.strftime("%a %b %-d"), "text"), ("  ", "bg"), (dt.strftime("%-I:%M:%S %p") + " ", "text_white")]
        draw_spans(scr, 0, 0, left, attrs, w)
        rx = w - sum(len(t) for t, _ in right) - 1
        if rx > sum(len(t) for t, _ in left) + 2:
            draw_spans(scr, 0, rx, right, attrs, w)
        y = 1
        # weather, if it's turned on
        if self.place:
            wx = self.weather
            if wx:
                row = [(" WEATHER   ", "dim"), (f"{wx['temp']}°{wx.get('unit', '')} {wx['desc']}", "text_bright"),
                       (f"  feels {wx['feels']}°", "text"), (f"  ·  today {wx['lo']}–{wx['hi']}°", "text"),
                       (f"  ·  rain {wx['rain']}%", "text"), (f"  ·  wind {wx['wind']}", "text"), (f"  ·  {wx['place']}", "dim")]
                age = time.time() - wx.get("_at", 0)
                if age > 2 * WEATHER_EVERY:
                    row.append((f" (as of {dur(age)} ago)", "dim"))
            else:
                row = [(" WEATHER   ", "dim"), ("loading…" if not self.weather_err else f"unavailable ({self.weather_err})", "dim")]
            draw_spans(scr, y, 0, row, attrs, w - 1)
            y += 1
        # jobs
        jobs = self.job_rows(agents, now)
        row = [(" JOBS      ", "dim")] + ([] if jobs else [("nothing running", "text")])
        for i, j in enumerate(jobs):
            row += ([sep] if i else []) + j
        draw_spans(scr, y, 0, row, attrs, w - 1)
        # system
        cpu = self._cpu()
        row = [(" SYSTEM    ", "dim")]
        if cpu is not None:
            row.append((f"CPU {cpu:.0f}%", "text"))
        if RES.mem:
            row += [("  ·  ", "dim"), (f"RAM {RES.mem[0] / 2**30:.1f}/{RES.mem[1] / 2**30:.0f}G", "text")]
        if RES.gpu:
            row += [("  ·  ", "dim"), (f"GPU {RES.gpu[0]}%", "text"),
                    ("  ·  ", "dim"), (f"VRAM {RES.gpu[1] / 2**30:.1f}/{RES.gpu[2] / 2**30:.0f}G", "text")]
        try:
            st = os.statvfs(S.BASE)
            row += [("  ·  ", "dim"), (f"disk {gb(st.f_bavail * st.f_frsize)} free", "text")]
        except OSError:
            pass
        for n, up in sorted(self.servers.items()):
            row += [("  ·  ", "dim"), (f"{n.capitalize()}'s model ", "text"), ("up", "watch_on") if up else ("OFF", "watch_off")]
        for n, left_ in sorted(self.money.items()):
            row += [("  ·  ", "dim"), (f"{n.capitalize()} ", "text"), ("balance unknown", "dim") if left_ is None else (f"${left_:.2f} left", "watch_off" if left_ < LOW_BALANCE else "watch_on")]
        act, new = lessons.status()
        if act or new:
            row += [("  ·  ", "dim"), (f"{act} lessons" + (f", {new} new" if new else ""), "text")]
        lent = S.read_json(os.path.join(S.RUN, "door.json"), {}) or {}
        if lent.get("open"):
            row += [("  ·  ", "dim"), ("sharing: ", "text"), (", ".join(lent.get("using") or []) + " using it" if lent.get("using") else "on, nobody using it", "watch_on")]
        draw_spans(scr, y + 1, 0, row, attrs, w - 1)
        # what needs you
        needs = []
        for name, d in agents:
            state, _ = effective_state(name, d, now)
            if state in ("BLOCKED", "ERROR", "STALE"):
                needs.append([(f"{name.capitalize()} {state}", "state:" + state), (": " + clip(clean_text(d.get("note") or ""), 60), "text")])
        for j in self.jobs:
            for x in j["steps"]:
                if x.get("wait") and x["state"] == "TODO" and "free card" not in x["wait"]:
                    needs.append([(clip(clean_text(x["title"]), 30), "text_bright"), (": " + clip(clean_text(x["wait"]), 80), "watch_off")])
                    break
        if not w_on:
            needs.append([(f"the watcher is off, so nobody answers (systemctl --user restart {S.load()['service']})", "watch_off")])
        for n, up in sorted(self.servers.items()):
            if not up:
                needs.append([(f"{n.capitalize()}'s model server isn't answering", "watch_off")])
        for n, left_ in sorted(self.money.items()):
            if left_ is not None and left_ < LOW_BALANCE:
                needs.append([(f"{n.capitalize()} has ${left_:.2f} left to spend", "watch_off")])
        if lent.get("error"):
            needs.append([("sharing isn't working: " + clip(clean_text(lent["error"]), 60), "watch_off")])
        bad = sandbox_problem()
        if bad:
            needs.append([(clip(clean_text(bad), 110), "watch_off")])
        row = [(" NEEDS YOU ", "dim")] + ([] if needs else [("✓ nothing", "watch_on")])
        for i, n in enumerate(needs):
            row += ([sep] if i else []) + n
        draw_spans(scr, y + 2, 0, row, attrs, w - 1)
        return self.rows


def sandbox_problem():
    """What the watcher's last sandbox test found wrong, or ''."""
    bad = last_failure()
    return f"API cards can't work, {bad}" if bad else ""


def machine_rows():
    """The friends' machines, one line each, for the Remote card."""
    seen, out = nodes.seen(), []
    kind = {"free": "watch_on", "busy": "state:WAITING", "owner": "state:WAITING"}
    word = {"owner": "in use by its owner", "off": "off"}
    for n in nodes.all_nodes():
        i = seen.get(n["name"], {})
        st = i.get("state", "?")
        out.append([("● " if st in kind else "○ ", kind.get(st, "watch_off")), (f"{n['name']}  ", "text_bright"), (word.get(st, st), kind.get(st, "watch_off")),
                    (f"  {clean_text(i.get('model', ''))}", "text"), (f"  {i['context'] // 1000}K" if i.get("context") else "", "dim"),
                    (f"  {i['speed']:.0f} tok/s" if i.get("speed") else "", "dim")])
    return out


def dur(sec):
    sec = int(sec)
    if sec < 60:
        return f"{sec}s"
    if sec < 3600:
        return f"{sec // 60}m"
    return f"{sec // 3600}h {sec % 3600 // 60:02d}m"


# ---------------------------------------------------------------------------
# Card layout & drawing
# ---------------------------------------------------------------------------

def card_body_spans(name, d, chat_msgs, activity_lines, inner_w, body_h):
    """Left-pane card body: a status summary (what it's doing, resource use, recent activity). The chat is on the right."""
    if body_h <= 0:
        return []
    lines = []
    note = clean_text(d.get("note") or "-")
    for wline in (textwrap.wrap(note, width=max(8, inner_w), break_long_words=True, break_on_hyphens=False) or ["-"])[:3]:
        lines.append([(wline, "text_bright")])
    c = CARDS.get(name)
    if c and name != cards.REMOTE and len(lines) < body_h:
        lines.append([("MODEL ", "dim"), (clip(cards.label(c), max(4, inner_w - 6)), "text")])
    if c and len(lines) < body_h:
        lines.append([("ROLE  ", "dim"), (clip(", ".join(c["roles"]), max(4, inner_w - 6)), "text")])
    if name == cards.REMOTE:
        lines += machine_rows()
    res = RES.spans(name)
    if res and len(lines) < body_h:
        lines.append(res)
    if name == EVERYONE and chat_msgs and len(lines) < body_h:
        t, who, _ = chat_msgs[-1]
        lines.append([(clip(f"{len(chat_msgs)} messages · last from {who or '?'} at {t}", inner_w), "dim")])
    spare = body_h - len(lines)
    if name != EVERYONE and activity_lines and spare >= 2:
        lines.append([(clip("·· recent activity ··", inner_w), "dim")])
        for act in activity_lines[-(spare - 1):]:
            lines.append([(clip(act, inner_w), "dim")])
    return lines[:body_h]


def allocate_cards(n, avail_h, sel_idx, desired_body, show_telemetry):
    """Return (visible_indices, heights_list, telemetry_h)."""
    if n == 0 or avail_h <= 0:
        return [], [], 0
    # Reserve space for a sleek telemetry box at the bottom of the left pane if lots of spare space
    telemetry_h = 0
    card_avail = avail_h
    if show_telemetry and avail_h >= n * 8 + 7:
        telemetry_h = 5
        card_avail = avail_h - telemetry_h - 1  # 1-row gap above telemetry? actually flush looks crisp
        card_avail = avail_h - telemetry_h
    # If not enough space for all cards at min 3 rows each, window around selection
    if n * 3 > card_avail:
        max_vis = max(1, card_avail // 3)
        start = max(0, min(sel_idx - max_vis // 2, n - max_vis))
        vis = list(range(start, min(n, start + max_vis)))
    else:
        vis = list(range(n))

    m = len(vis)
    heights = [3] * m
    rem = card_avail - sum(heights)

    # First bring non-selected cards up to 4 rows (border + 2 lines + border) if space allows
    for j in range(m):
        if rem <= 0:
            break
        if vis[j] != sel_idx:
            heights[j] += 1
            rem -= 1
    # Give selected card extra rows first up to desired + 2 (at least 6 if possible)
    if sel_idx in vis:
        sj = vis.index(sel_idx)
        sel_target = max(6, min(16, 2 + max(3, desired_body[sel_idx])))
        add = min(rem, max(0, sel_target - heights[sj]))
        heights[sj] += add
        rem -= add
    # Grow unselected cards gently up to their content (cap 14)
    for j in range(m):
        if rem <= 0:
            break
        idx = vis[j]
        if idx == sel_idx:
            continue
        tgt = min(14, max(5, 2 + desired_body[idx]))
        add = min(rem, max(0, tgt - heights[j]))
        heights[j] += add
        rem -= add
    # Second pass: if still plenty of room, expand cards toward their desired content first, then gently
    if rem > 0:
        cap = 20 if sel_idx in vis else 16
        while rem > 0:
            progressed = False
            for j in range(m):
                if rem <= 0:
                    break
                idx = vis[j]
                limit = cap if idx == sel_idx else 14
                want = min(limit, max(heights[j] + 1, 2 + desired_body[idx]))
                if heights[j] < want:
                    heights[j] += 1
                    rem -= 1
                    progressed = True
            if not progressed:
                break
        # If still spare rows, distribute gently up to cap
        while rem > 0:
            progressed = False
            for j in range(m):
                if rem <= 0:
                    break
                idx = vis[j]
                limit = 22 if idx == sel_idx else 14
                if heights[j] < limit:
                    heights[j] += 1
                    rem -= 1
                    progressed = True
            if not progressed:
                break
    # If telemetry wasn't added earlier and we have spare rows left, attach it!
    if show_telemetry and telemetry_h == 0 and rem >= 5:
        telemetry_h = min(6, rem)
    return vis, heights, telemetry_h


def draw_card(scr, y, x, width, height, idx, name, d, state, ts, unread, chat_msgs, activity_lines, selected, pulse_on, now, attrs):
    """Draw one bordered agent/group card."""
    if height < 3 or width < 20:
        return
    inner_w = width - 2
    if selected:
        tl, tr, bl, br, hz, vt = "╔", "╗", "╚", "╝", "═", "║"
        b_attr = attrs["border_sel"]
        name_kind = "text_white"
    else:
        tl, tr, bl, br, hz, vt = "┌", "┐", "└", "┘", "─", "│"
        b_attr = attrs["border_dim"]
        name_kind = "text_bright"

    # Build top border pieces
    age_s = ago(now - ts)
    right_full = f" updated {age_s} "
    right_short = f" {age_s} "

    pulse = ("● " if pulse_on else "○ ") if state == "RUNNING" else ""
    badge = f"[{pulse}{SHORT_BADGE.get(state, state)}]"
    left_spans = []
    if selected:
        left_spans.append(("▶ ", "bright_accent"))
    left_spans.append((f"{idx} ", "dim"))
    left_spans.append((name.upper(), name_kind))
    left_spans.append((" ", "bg"))
    left_spans.append((badge, "state:" + state))

    meta_spans = []
    job = clean_text(d.get("job", ""))
    chunk = clean_text(str(d.get("chunk", "")))
    if unread > 0:
        unread_span = (f"  ✉ {unread}", "unread")
    else:
        unread_span = None

    # Choose right-side updated text based on available width
    fixed_left_len = sum(len(t) for t, _ in left_spans)
    unread_len = len(unread_span[0]) if unread_span else 0
    chunk_str = (f" {chunk}/{d['chunks']}" if d.get("chunks") else f" part {chunk}") if chunk else ""
    if inner_w - 2 - fixed_left_len - unread_len - len(right_full) >= 8:
        right_str = right_full
    else:
        right_str = right_short
    # Fill job/chunk into remaining title space without colliding
    avail_mid = inner_w - 2 - fixed_left_len - unread_len - len(right_str)
    if job and avail_mid >= 5:
        if len(job) + 1 + len(chunk_str) <= avail_mid:
            meta_spans.append((" " + job, "text"))
            if chunk_str:
                meta_spans.append((chunk_str, "dim"))
        else:
            room_j = avail_mid - 1 - (len(chunk_str) if avail_mid - 1 - len(chunk_str) >= 5 else 0)
            if room_j >= 3:
                meta_spans.append((" " + clip(job, room_j), "text"))
                if room_j != avail_mid - 1 and chunk_str:
                    meta_spans.append((chunk_str, "dim"))
    elif chunk_str and avail_mid >= len(chunk_str):
        meta_spans.append((chunk_str, "dim"))
    if unread_span and inner_w - 2 - fixed_left_len - sum(len(t) for t, _ in meta_spans) - len(right_str) >= unread_len:
        meta_spans.append(unread_span)

    # Paint full top border line first, then overlay spans
    safe_put(scr, y, x, tl + hz * inner_w + tr, b_attr, x + width)
    cx = x + 2
    if cx < x + width - 1:
        safe_put(scr, y, cx, " ", attrs["bg"], x + width - 1)
        cx += 1
        cx = draw_spans(scr, y, cx, left_spans + meta_spans, attrs, x + width - 1)
        safe_put(scr, y, cx, " ", attrs["bg"], x + width - 1)
    rx = x + width - 2 - len(right_str)
    if rx > cx + 1:
        safe_put(scr, y, rx, right_str, attrs["dim"] if not selected else attrs["text"], x + width - 1)

    # Body lines
    body_h = height - 2
    content_w = max(4, inner_w - 2)
    shown = card_body_spans(name, d, chat_msgs, activity_lines, content_w, body_h)
    for r in range(body_h):
        ry = y + 1 + r
        safe_put(scr, ry, x, vt, b_attr, x + width)
        fill_row(scr, ry, x + 1, inner_w, " ", attrs["bg"])
        if r < len(shown):
            draw_spans(scr, ry, x + 2, shown[r], attrs, x + width - 2)
        safe_put(scr, ry, x + width - 1, vt, b_attr, x + width)

    # Bottom border (optional subtle note if there are hidden earlier chat messages)
    by = y + height - 1
    safe_put(scr, by, x, bl + hz * inner_w + br, b_attr, x + width)
    if unread > 0:
        tag = f" {unread} waiting in inbox "
        if len(tag) < inner_w - 4:
            safe_put(scr, by, x + 3, tag, attrs["unread"], x + width - 1)


def draw_telemetry_box(scr, y, x, width, height, agents, unread_map, w_on, w_age, now, attrs):
    """Compact Matrix telemetry box pinned to bottom of left pane when space allows."""
    if height < 4 or width < 24:
        return
    inner_w = width - 2
    b_attr = attrs["border_dim"]
    safe_put(scr, y, x, "┌" + "─" * inner_w + "┐", b_attr, x + width)
    safe_put(scr, y, x + 2, " SYS // TELEMETRY ", attrs["text_bright"], x + width - 1)

    counts = {}
    total_unread = 0
    for name, d in agents:
        st, _ = effective_state(name, d, now)
        counts[st] = counts.get(st, 0) + 1
        total_unread += unread_map.get(name, 0)

    state_spans = []
    for st in ("RUNNING", "WAITING", "BLOCKED", "ERROR", "STALE", "DONE", "IDLE"):
        c = counts.get(st, 0)
        if c:
            if state_spans:
                state_spans.append(("  ·  ", "dim"))
            state_spans.append((f"{c} {st}", "state:" + st))

    hb_str = f"{int(w_age)}s ago" if w_age is not None else "no heartbeat"
    rows = [
        [("STATES   ", "dim")] + (state_spans or [("none", "dim")]),
        [("WATCHER  ", "dim"), ("heartbeat " + hb_str, "watch_on" if w_on else "watch_off")],
        [("HOST     ", "dim"), (S.host(), "text_bright")]
        + ([("    RAM  ", "dim"), (f"{RES.mem[0] / 2**30:.1f}/{RES.mem[1] / 2**30:.0f}G", "text")] if RES.mem else [])
        + ([("    GPU  ", "dim"), (f"{RES.gpu[0]}%", "text"), ("    VRAM  ", "dim"),
            (f"{RES.gpu[1] / 2**30:.1f}/{RES.gpu[2] / 2**30:.0f}G", "text")] if RES.gpu else []),
    ]
    body_h = height - 2
    for r in range(body_h):
        ry = y + 1 + r
        safe_put(scr, ry, x, "│", b_attr, x + width)
        fill_row(scr, ry, x + 1, inner_w, " ", attrs["bg"])
        if r < len(rows):
            draw_spans(scr, ry, x + 2, rows[r], attrs, x + width - 2)
        safe_put(scr, ry, x + width - 1, "│", b_attr, x + width)
    safe_put(scr, y + height - 1, x, "└" + "─" * inner_w + "┘", b_attr, x + width)


# ---------------------------------------------------------------------------
# Right pane (or full-screen narrow readout)
# ---------------------------------------------------------------------------

def draw_readout_pane(scr, y, x, width, height, name, d, state, ts, unread, cache, scroll_state, pulse_on, now, attrs):
    """Draw the readout pane for the selected entry. Returns page_h for scrolling."""
    if height < 5 or width < 24:
        return 1
    inner_w = width - 2
    pad_w = max(8, inner_w - 2)
    b_attr = attrs["border_dim"]

    # Top border
    safe_put(scr, y, x, "┌" + "─" * inner_w + "┐", b_attr, x + width)
    title = f" CHAT // {name.upper()} "
    safe_put(scr, y, x + 2, clip(title, max(4, inner_w - 4)), attrs["text_white"], x + width - 1)
    pulse = ("● " if pulse_on else "○ ") if state == "RUNNING" else ""
    top_badge = f" [{pulse}{SHORT_BADGE.get(state, state)}] "
    bx = x + width - 2 - len(top_badge)
    if bx > x + 4 + len(title):
        safe_put(scr, y, bx, top_badge, attrs.get("state:" + state, attrs["text"]), x + width - 1)

    # Header: one line. Status lives in the left cards; this pane is the chat.
    who = "everyone" if name == EVERYONE else name.capitalize()
    header_rows = [[("You and " + who, "text_white"),
                    ("   Enter writes a message   c clears the chat (it's archived first)", "dim")]]
    global CLEAR_BTN
    CLEAR_BTN = None

    # Draw header rows
    hy = y + 1
    for r in header_rows:
        safe_put(scr, hy, x, "│", b_attr, x + width)
        fill_row(scr, hy, x + 1, inner_w, " ", attrs["bg"])
        draw_spans(scr, hy, x + 2, r, attrs, x + width - 2)
        btn = "[ clear chat ]"
        bx = x + width - 3 - len(btn)
        if hy == y + 1 and bx > x + 60:  # clickable; the c key does the same
            safe_put(scr, hy, bx, btn, attrs["help_key"], x + width - 1)
            CLEAR_BTN = (hy, bx, bx + len(btn) - 1)
        safe_put(scr, hy, x + width - 1, "│", b_attr, x + width)
        hy += 1

    # Load & wrap log for exact log inner width
    log_inner_w = max(12, pad_w)
    wrapped_log = cache.get_wrapped_log(name, d, log_inner_w, path=os.path.join(S.CHAT, name + ".md"))
    div_y = hy
    log_y0 = div_y + 1
    page_h = max(1, (y + height - 1) - log_y0)

    # Update scroll clamping
    total = len(wrapped_log)
    max_top = max(0, total - page_h)
    st = scroll_state.setdefault(name, {"follow": True, "top": max_top})
    if st["follow"] or st["top"] >= max_top:
        st["top"] = max_top
        st["follow"] = True
    st["top"] = max(0, min(st["top"], max_top))
    st["page_h"] = page_h
    st["max_top"] = max_top
    top = st["top"]

    # Divider line between header and log with scroll indicator
    safe_put(scr, div_y, x, "├" + "─" * inner_w + "┤", b_attr, x + width)
    safe_put(scr, div_y, x + 2, " MESSAGES ", attrs["text_bright"], x + width - 1)
    if max_top > 0 and not st["follow"]:
        pct = int(round((top / max_top) * 100)) if max_top > 0 else 100
        pct = max(0, min(99, pct))
        ind = f"[▲ {pct}% ▼]"
        ix = x + width - 2 - len(ind)
        if ix > x + 16:
            safe_put(scr, div_y, ix, ind, attrs["scroll"], x + width - 1)
    elif max_top > 0:
        ind = " ▼ LIVE "
        ix = x + width - 2 - len(ind)
        if ix > x + 16:
            safe_put(scr, div_y, ix, ind, attrs["watch_on"], x + width - 1)
    else:
        ind = ""
        ix = x + width - 2 - len(ind)
        if ix > x + 16:
            safe_put(scr, div_y, ix, ind, attrs["dim"], x + width - 1)

    # Draw visible log lines
    visible = wrapped_log[top: top + page_h]
    for r in range(page_h):
        ly = log_y0 + r
        safe_put(scr, ly, x, "│", b_attr, x + width)
        fill_row(scr, ly, x + 1, inner_w, " ", attrs["bg"])
        if r < len(visible):
            draw_spans(scr, ly, x + 2, visible[r], attrs, x + width - 2)
        safe_put(scr, ly, x + width - 1, "│", b_attr, x + width)

    # Bottom border (subtle scroll bar position tick on bottom if scrolled)
    by = y + height - 1
    safe_put(scr, by, x, "└" + "─" * inner_w + "┘", b_attr, x + width)
    if max_top > 0 and not st["follow"]:
        hint = " End to follow live "
        if len(hint) < inner_w - 4:
            safe_put(scr, by, x + 3, hint, attrs["dim"], x + width - 1)
    return page_h


# ---------------------------------------------------------------------------
# Bottom bar (help, flash, or typing prompt)
# ---------------------------------------------------------------------------

def draw_help_bar(scr, h, w, narrow, view_mode, flash, flash_until, now, attrs):
    y = h - 1
    fill_row(scr, y, 0, w - 1, " ", attrs["bg"])
    if now < flash_until and flash:
        safe_put(scr, y, 0, " " + clip(flash, max(1, w - 3)) + " ", attrs["flash"], w - 1)
        return
    if view_mode:
        items = [("↑↓/PgUp/PgDn", "scroll"), ("Home/End", "jump"), ("q/Esc", "back")]
    elif narrow:
        items = [("↑↓", "select"), ("⏎", "message"), ("v", "view"), ("a", "add a card"), ("c", "clear chat"), ("q", "quit")]
    else:
        items = [("↑↓", "select"), ("⏎", "message"), ("PgUp/PgDn", "scroll"), ("Home/End", "jump"), ("1-9", "jump"),
                 ("a", "add a card"), ("c", "clear chat"), ("q", "quit")]
    spans = [(" ", "bg")]
    for i, (k, desc) in enumerate(items):
        if i > 0:
            spans.append(("   ", "bg"))
        spans.append((k, "help_key"))
        spans.append((" " + desc, "help"))
    draw_spans(scr, y, 0, spans, attrs, w - 1)


def draw_prompt_bar(scr, h, w, agent, buf, attrs):
    y = h - 1
    fill_row(scr, y, 0, w - 1, " ", attrs["bg"])
    prefix = f"{S.owner().lower()}@{S.host()} ▸ {agent.lower()} ❯ "
    if len(prefix) > w // 2:
        prefix = f"▸ {agent.lower()} ❯ "
    safe_put(scr, y, 0, prefix, attrs["prompt"], w - 1)
    room = max(1, w - 2 - len(prefix))  # leave 1 cell for block cursor
    text = "".join(buf).replace("\n", " ⏎ ")
    shown = text[-room:] if len(text) > room else text
    safe_put(scr, y, len(prefix), shown, attrs["text_white"], w - 1)
    cx = len(prefix) + len(shown)
    if cx < w - 1:
        safe_put(scr, y, cx, " ", attrs["cursor"], w - 1)


# ---------------------------------------------------------------------------
# Main event loop
# ---------------------------------------------------------------------------

def scroll_agent(scroll_state, name, delta=None, to_top=False, to_bottom=False):
    st = scroll_state.setdefault(name, {"follow": True, "top": 0, "max_top": 0, "page_h": 20})
    max_top = st.get("max_top", 0)
    if to_top:
        st["top"] = 0
        st["follow"] = False
    elif to_bottom:
        st["top"] = max_top
        st["follow"] = True
    elif delta is not None:
        new_top = max(0, min(max_top, st.get("top", max_top) + delta))
        st["top"] = new_top
        st["follow"] = (new_top >= max_top)


PASTE_START, PASTE_END = "[200~", "\x1b[201~"


class Keys:
    """Reads keys, and hands a paste over in one piece so its line breaks and letters never act as keys.
    main() turns on the terminal's "bracketed paste", which marks where a paste starts and ends."""

    def __init__(self, scr):
        self.scr = scr
        self.waiting = deque()

    def _next(self, wait_ms):
        if self.waiting:
            return self.waiting.popleft()
        self.scr.timeout(wait_ms)
        return self.scr.get_wch()

    def get(self, wait_ms):
        """(key, None) or (None, pasted text). Raises curses.error when nothing was pressed."""
        key = self._next(wait_ms)
        if key != "\x1b":
            return key, None
        seen = []
        for want in PASTE_START:
            try:
                k = self._next(40)
            except curses.error:
                break
            seen.append(k)
            if k != want:
                break
        if "".join(k for k in seen if isinstance(k, str)) != PASTE_START:
            self.waiting.extend(seen)
            return key, None  # a plain Esc
        out = ""
        while not out.endswith(PASTE_END):
            try:
                k = self._next(1000)
            except curses.error:  # the end mark never came: use what there is
                return None, out
            if isinstance(k, str):
                out += k
        return None, out[:-len(PASTE_END)]


def paste_text(text):
    """A paste as message text: line breaks kept, other control characters dropped."""
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\t", " ")
    return "".join(c for c in text if c == "\n" or c.isprintable()).strip("\n")


def run(scr, info, first=None):
    """Show the board until the owner quits (returns None) or wants to add a card (returns "add")."""
    curses.curs_set(0)
    scr.keypad(True)
    scr.scrollok(False)
    scr.idlok(False)
    scr.idcok(False)
    has256 = init_colors()
    attrs = build_attrs(has256)
    try:
        scr.bkgd(" ", attrs["bg"])
    except curses.error:
        pass
    # Enable mouse wheel events if available
    btn4 = getattr(curses, "BUTTON4_PRESSED", 0)
    btn5 = getattr(curses, "BUTTON5_PRESSED", 0)
    try:
        if btn4 or btn5:
            curses.mousemask(btn4 | btn5 | curses.BUTTON1_CLICKED)
    except curses.error:
        pass

    keys = Keys(scr)
    cache = DataCache()
    me = run.current = object()  # an older run's reader thread stops when it's no longer the current one

    selected = first
    flash = ""
    flash_until = 0.0
    scroll_state = {}   # agent_name -> {"follow": bool, "top": int, "max_top": int, "page_h": int}
    view_mode = False   # full-screen readout when narrow (< 120 cols)
    prompt_mode = False
    prompt_buf = []
    confirm_clear = None  # name of the chat waiting for y/n

    agents = []
    chat_map = {}
    activity_map = {}
    unread_map = {}
    w_on = False
    w_age = None

    next_rain = 0.0
    next_data = 0.0
    next_full = 0.0
    last_size = (0, 0)

    snap, snap_lock = {}, threading.Lock()

    def collect():
        """File reads and the process scan happen here, off the screen/keyboard thread."""
        a = load_agents()
        data = {"agents": a,
                "chat_map": {n: cache.get_chat(n) for n, _ in a},
                "activity_map": {n: cache.get_activity(n, d) for n, d in a},
                "jobs": engine.all_jobs(active=True),
                "w_age": watcher_age()}
        RES.sample()
        with snap_lock:
            snap.update(data)

    def collect_loop():
        while run.current is me:
            time.sleep(DATA_INTERVAL)
            try:
                collect()
            except Exception:
                pass

    collect()  # first snapshot before the first frame
    threading.Thread(target=collect_loop, daemon=True).start()

    def refresh_data():
        nonlocal agents, chat_map, activity_map, unread_map, w_on, w_age, selected
        with snap_lock:
            agents, chat_map, activity_map, w_age = snap["agents"], snap["chat_map"], snap["activity_map"], snap["w_age"]
            info.jobs = snap["jobs"]
        names = [n for n, _ in agents]
        if selected not in names:
            selected = names[0] if names else None
        unread_map = {}  # messages show in the chat as soon as they're sent; no unread counters
        w_on = w_age is not None and w_age < 30

    def draw_header(now):
        h, w = scr.getmaxyx()
        return info.draw(scr, attrs, w, agents, unread_map, w_on, now)

    def draw_all(now):
        h, w = scr.getmaxyx()
        narrow = w < NARROW_COLS
        if not narrow:
            nonlocal view_mode
            view_mode = False
        pulse_on = (int(now) % 2) == 0

        scr.erase()
        rain_h = draw_header(now)

        # Full-width divider under header rain
        div_y = rain_h
        fill_row(scr, div_y, 0, w, "═", attrs["border_sel"] if not narrow else attrs["divider"])

        content_y = div_y + 1
        avail_h = max(0, (h - 1) - content_y)

        if not agents:
            for i, (t, kind) in enumerate([("No cards yet.", "text_white"), ("", "bg"),
                                           ("A card is one agent: a local model, Claude Code, Codex, or any other you want on the team.", "text"),
                                           ("Press  a  to add your first one. It becomes the lead: the one that answers you and plans jobs.", "text_bright"),
                                           ("", "bg"), ("Press  q  to quit. The guide is README.md.", "dim")]):
                safe_put(scr, content_y + 2 + i, 4, t, attrs[kind], w - 1)
        elif view_mode and narrow:
            sel_idx = [n for n, _ in agents].index(selected)
            name, d = agents[sel_idx]
            state, ts = effective_state(name, d, now)
            draw_readout_pane(
                scr, content_y, 0, w, avail_h, name, d, state, ts,
                unread_map.get(name, 0), cache, scroll_state, pulse_on, now, attrs,
            )
        elif narrow:
            # Single-column stacked cards
            names = [n for n, _ in agents]
            sel_idx = names.index(selected)
            desired_body = [
                min(3, len(textwrap.wrap(clean_text(d.get("note") or "-"), max(12, w - 4))) or 1) + 1 + (2 if n in CARDS else 0) + (len(nodes.all_nodes()) if n == cards.REMOTE else 0) + min(4, len(activity_map.get(n, [])) + 1)
                for n, d in agents
            ]
            vis, heights, tel_h = allocate_cards(len(agents), avail_h, sel_idx, desired_body, show_telemetry=False)
            cy = content_y
            for j, idx in enumerate(vis):
                name, d = agents[idx]
                state, ts = effective_state(name, d, now)
                draw_card(
                    scr, cy, 0, w, heights[j], idx + 1, name, d, state, ts,
                    unread_map.get(name, 0), chat_map.get(name, []),
                    activity_map.get(name, []),
                    idx == sel_idx, pulse_on, now, attrs,
                )
                cy += heights[j]
        else:
            # Two-pane layout: left ~37% (>= 60 cols), right = rest
            left_w = max(MIN_LEFT_COLS, min(int(w * 0.37), w - 50))
            right_x = left_w + 1
            right_w = max(24, w - right_x)

            names = [n for n, _ in agents]
            sel_idx = names.index(selected)
            desired_body = [
                min(3, len(textwrap.wrap(clean_text(d.get("note") or "-"), max(12, left_w - 4))) or 1) + 1 + (2 if n in CARDS else 0) + (len(nodes.all_nodes()) if n == cards.REMOTE else 0) + min(4, len(activity_map.get(n, [])) + 1)
                for n, d in agents
            ]
            vis, heights, tel_h = allocate_cards(len(agents), avail_h, sel_idx, desired_body, show_telemetry=True)
            cy = content_y
            for j, idx in enumerate(vis):
                name, d = agents[idx]
                state, ts = effective_state(name, d, now)
                draw_card(
                    scr, cy, 0, left_w, heights[j], idx + 1, name, d, state, ts,
                    unread_map.get(name, 0), chat_map.get(name, []),
                    activity_map.get(name, []),
                    idx == sel_idx, pulse_on, now, attrs,
                )
                cy += heights[j]
            if tel_h >= 4:
                tel_y = content_y + avail_h - tel_h
                draw_telemetry_box(scr, tel_y, 0, left_w, tel_h, agents, unread_map, w_on, w_age, now, attrs)

            # Right pane readout
            name, d = agents[sel_idx]
            state, ts = effective_state(name, d, now)
            draw_readout_pane(
                scr, content_y, right_x, right_w, avail_h, name, d, state, ts,
                unread_map.get(name, 0), cache, scroll_state, pulse_on, now, attrs,
            )

        if prompt_mode and selected:
            draw_prompt_bar(scr, h, w, selected, prompt_buf, attrs)
        else:
            draw_help_bar(scr, h, w, narrow, view_mode, flash, flash_until, now, attrs)

    while True:
        now = time.monotonic()
        wall = time.time()
        h, w = scr.getmaxyx()
        size_changed = (h, w) != last_size
        if size_changed:
            last_size = (h, w)
            next_full = 0.0

        need_update = False
        if now >= next_data:
            refresh_data()
            next_data = now + DATA_INTERVAL
            next_full = 0.0

        if now >= next_full or size_changed:
            next_rain = now + 1.0
            draw_all(wall)
            if size_changed:  # a full repaint only when the window size changes; otherwise curses sends just what changed
                scr.redrawwin()
            next_full = now + 1.0
            need_update = True
        elif now >= next_rain:
            draw_header(wall)  # once a second, for the clock
            next_rain = now + 1.0
            need_update = True

        if need_update:
            scr.noutrefresh()
            curses.doupdate()

        # Non-blocking wait tuned to next rain frame
        wait_ms = max(10, min(100, int((next_rain - time.monotonic()) * 1000)))
        try:
            key, pasted = keys.get(wait_ms)
        except curses.error:
            continue

        if pasted is not None:  # goes into the message line (opening it if needed); Enter still sends it
            text = paste_text(pasted)
            if text and selected and not confirm_clear:
                if not prompt_mode:
                    prompt_mode, prompt_buf = True, []
                    flash_until = 0.0
                prompt_buf.extend(text)
            next_full = 0.0
            continue

        if key == curses.KEY_RESIZE:
            try:
                curses.update_lines_cols()
            except (AttributeError, curses.error):
                pass
            next_full = 0.0
            continue

        # Handle typing prompt mode first
        if prompt_mode:
            if key in ("\n", "\r") or key == curses.KEY_ENTER:
                text = "".join(prompt_buf).strip()
                prompt_mode = False
                prompt_buf = []
                if text and selected:
                    board.send(selected, text)
                    flash = f"Sent to {selected.upper()}. " + when_read(selected)
                else:
                    flash = "Message cancelled."
                flash_until = time.time() + FLASH_SEC
                next_data = 0.0
                next_full = 0.0
            elif key == "\x1b":
                prompt_mode = False
                prompt_buf = []
                flash = "Message cancelled."
                flash_until = time.time() + FLASH_SEC
                next_full = 0.0
            elif key in ("\x7f", "\b") or key == curses.KEY_BACKSPACE:
                if prompt_buf:
                    prompt_buf.pop()
                next_full = 0.0
            elif key == "\x15":  # Ctrl+U clears line
                prompt_buf = []
                next_full = 0.0
            elif isinstance(key, str) and key.isprintable():
                prompt_buf.append(key)
                next_full = 0.0
            continue

        # Clearing a chat waits for y/n
        if confirm_clear and key in (curses.KEY_MOUSE, curses.KEY_RESIZE):
            if key == curses.KEY_MOUSE:
                try:
                    curses.getmouse()  # a mouse event (like the rest of the click) doesn't answer the question
                except curses.error:
                    pass
            next_full = 0.0
            continue
        if confirm_clear:
            name, confirm_clear = confirm_clear, None
            if key in ("y", "Y"):
                path = board.clear(name)
                scroll_state.pop(name, None)
                flash = (f"Cleared the {name.upper()} chat. The old messages are in "
                         f"data/chat/archive/{os.path.basename(path)}. The card no longer sees them.")
            else:
                flash = "Not cleared."
            flash_until = time.time() + FLASH_SEC
            next_full = 0.0
            continue

        # Mouse: wheel scrolls the chat; clicking [ clear chat ] asks to clear it
        if key == curses.KEY_MOUSE:
            try:
                _, mx, my, _, bstate = curses.getmouse()
            except curses.error:
                continue
            if selected and CLEAR_BTN and my == CLEAR_BTN[0] and CLEAR_BTN[1] <= mx <= CLEAR_BTN[2] \
                    and bstate & curses.BUTTON1_CLICKED:
                key = "c"  # same as pressing c
            elif selected:
                if btn4 and (bstate & btn4):
                    scroll_agent(scroll_state, selected, delta=-3)
                    next_full = 0.0
                elif btn5 and (bstate & btn5):
                    scroll_agent(scroll_state, selected, delta=3)
                    next_full = 0.0
            if key != "c":
                continue

        # Normal mode keys
        if key in ("c", "C") and selected and not view_mode:
            confirm_clear = selected
            who = "everyone" if selected == EVERYONE else selected.upper()
            flash = f"Clear the chat with {who}? It's saved to the archive first. Press y to clear, any other key to keep it."
            flash_until = time.time() + 60
            next_full = 0.0
            continue
        if key in ("a", "A") and not view_mode:
            return "add"
        if key in ("q", "Q"):
            if view_mode:
                view_mode = False
                next_full = 0.0
                continue
            return
        if key == "\x1b" and view_mode:
            view_mode = False
            next_full = 0.0
            continue

        if not agents:
            continue
        names = [n for n, _ in agents]
        i = names.index(selected)

        # Scroll keys (always work for right pane or narrow full-screen view)
        if key == curses.KEY_PPAGE:
            pg = max(1, scroll_state.get(selected, {}).get("page_h", 20) - 2)
            scroll_agent(scroll_state, selected, delta=-pg)
            next_full = 0.0
            continue
        if key == curses.KEY_NPAGE:
            pg = max(1, scroll_state.get(selected, {}).get("page_h", 20) - 2)
            scroll_agent(scroll_state, selected, delta=pg)
            next_full = 0.0
            continue
        if key == curses.KEY_HOME:
            scroll_agent(scroll_state, selected, to_top=True)
            next_full = 0.0
            continue
        if key == curses.KEY_END:
            scroll_agent(scroll_state, selected, to_bottom=True)
            next_full = 0.0
            continue

        if view_mode:
            if key in (curses.KEY_UP, "k"):
                scroll_agent(scroll_state, selected, delta=-1)
                next_full = 0.0
            elif key in (curses.KEY_DOWN, "j"):
                scroll_agent(scroll_state, selected, delta=1)
                next_full = 0.0
            continue

        # Agent selection
        if key in (curses.KEY_DOWN, "\t", "j"):
            selected = names[(i + 1) % len(names)]
            next_full = 0.0
        elif key in (curses.KEY_UP, curses.KEY_BTAB, "k"):
            selected = names[(i - 1) % len(names)]
            next_full = 0.0
        elif isinstance(key, str) and "1" <= key <= "9" and (ord(key) - ord("1")) < len(names):
            selected = names[ord(key) - ord("1")]
            next_full = 0.0
        elif key in ("\n", "\r", "m", "M") or key == curses.KEY_ENTER:
            prompt_mode = True
            prompt_buf = []
            flash_until = 0.0
            next_full = 0.0
        elif key in ("v", "V"):
            if w < NARROW_COLS:
                view_mode = True
                next_full = 0.0


def main():
    os.environ.setdefault("ESCDELAY", "25")
    first, info = None, InfoHeader()
    while True:
        try:
            sys.stdout.write("\x1b[?2004h")  # bracketed paste on (see Keys)
            sys.stdout.flush()
            todo = curses.wrapper(run, info, first)
        except KeyboardInterrupt:
            return
        finally:
            sys.stdout.write("\x1b[?2004l")
            sys.stdout.flush()
        if todo != "add":
            return
        from . import add_card
        first = add_card.main() or None
        try:
            input("\nPress Enter to go back to the board. ")
        except (EOFError, KeyboardInterrupt):
            pass
