"""Runs a card's shell commands inside bubblewrap (bwrap), so a job can only touch its own work.

  can change    the job's work folder (or the project's folder) and a private home of its own
  can read      installed programs, the job pack's files, the Everyone chat (never on a friend's step), and Downloads if config.json allows it
  can't see     anything else in your home folder: keys, passwords, browser data, other jobs, the rest of the board
  git           a project's git hooks and settings can't be changed
  internet      works, except on steps where a friend's machine runs the model

When a friend's machine runs the model, its answers decide which commands run here. So those steps also get no
internet, no home network, no Downloads, and files that usually hold secrets (.env, *.key, *.pem) look empty.

If the sandbox can't start, the step stops. Commands never fall back to running without it.
"""
import fnmatch
import os
import shutil
import site
import subprocess
import tempfile
import time

from . import settings as S

HOME = os.path.expanduser("~")
SECRETS = (".env", ".env.*", "*.pem", "*.key", "*.p12", "*.kdbx", "id_rsa*", "id_ed25519*", "id_ecdsa*", ".netrc", ".npmrc", ".pypirc")


class Box:
    """One step's sandbox."""

    def __init__(self, card, work, tmp, read=(), write=(), remote=False, network=True, frozen=False):
        self.card, self.work, self.tmp = card, os.path.realpath(work), os.path.realpath(tmp)
        self.read = [os.path.realpath(p) for p in read if p and os.path.exists(p)]
        self.write = [os.path.realpath(p) for p in write if p]
        self.remote, self.network, self.frozen = remote, network and not remote, frozen
        self.home = os.path.join(S.HOMES, card)
        dl = os.path.realpath(os.path.join(HOME, "Downloads"))
        self.downloads = dl if not remote and S.load()["downloads"] == "read" and os.path.isdir(dl) else ""
        for p in [self.work, self.tmp, self.home] + self.write:
            os.makedirs(p, exist_ok=True)
        self.gits = [] if frozen else self._gits()

    def _gits(self):
        """Every .git in the work folder, because a project can hold more than one repo."""
        out = []
        for top, dirs, files in os.walk(self.work):
            out += [os.path.join(top, ".git")] if ".git" in dirs + files else []
            dirs[:] = [d for d in dirs if d not in (".git", "node_modules", ".venv", "__pycache__")]
        return out

    def note(self):
        """What the model needs to know about where it is."""
        out = (f"Your commands run in a sandbox. Your folder is {self.work}"
               + (" (read-only)" if self.frozen else "") + ". "
               + ("".join(f"You can also write in {p}. " for p in self.write)) + "/tmp is private to this job. ")
        if self.downloads:
            out += f"{HOME}/Downloads can be read but not changed. "
        for p in self.read:
            out += f"You can read {p}. "
        return out + ("The internet works. " if self.network else "There is no internet here. ")

    def _hide(self):
        """Files in the work folder that usually hold secrets, for steps a friend's machine is thinking for."""
        out, seen = [], 0
        for top, dirs, files in os.walk(self.work):
            dirs[:] = [d for d in dirs if d not in ("node_modules", ".venv", "__pycache__")]
            for f in files:
                seen += 1
                git = f == "config" and ".git" in os.path.relpath(top, self.work).split("/")  # can hold a token in a remote's address
                if git or any(fnmatch.fnmatch(f.lower(), pat) for pat in SECRETS):
                    out.append(os.path.join(top, f))
            if seen > 50000:
                raise RuntimeError("the project has too many files to check for secrets, so it can't run on a friend's machine")
        return out

    def argv(self, cwd):
        a = ["bwrap", "--unshare-all", "--die-with-parent", "--new-session", "--proc", "/proc", "--dev", "/dev",
             "--ro-bind", "/usr", "/usr", "--ro-bind", "/etc", "/etc", "--ro-bind-try", "/opt", "/opt",
             "--ro-bind-try", "/var/cache/fontconfig", "/var/cache/fontconfig"]
        if self.network:
            a.append("--share-net")
            dns = os.path.dirname(os.path.realpath("/etc/resolv.conf"))
            if dns.startswith("/run/"):
                a += ["--ro-bind-try", dns, dns]
        for p in ("/bin", "/sbin", "/lib", "/lib64"):
            if os.path.islink(p):
                a += ["--symlink", os.readlink(p), p]
            elif os.path.isdir(p):
                a += ["--ro-bind", p, p]
        a += ["--bind", self.tmp, "/tmp", "--bind", self.home, HOME]
        for p in (".local/lib", ".local/share/fonts", ".fonts", ".cache/ms-playwright"):  # Python packages, fonts, a browser for renders
            p = os.path.join(HOME, p)
            a += ["--ro-bind-try", p, p]
        if self.downloads:
            a += ["--ro-bind", self.downloads, self.downloads]
        for p in self.read:
            a += ["--ro-bind", p, p]
        a += ["--ro-bind" if self.frozen else "--bind", self.work, self.work]
        for p in self.write:
            a += ["--bind", p, p]
        for git in self.gits:  # a changed hook would run outside the sandbox the next time you use git here
            for p in [git] if self.remote else [os.path.join(git, "hooks"), os.path.join(git, "config")]:
                if os.path.exists(p):
                    a += ["--ro-bind", p, p]
        if self.remote:
            for p in self._hide():
                a += ["--ro-bind", "/dev/null", p]
        return a + ["--chdir", os.path.realpath(cwd)]

    @staticmethod
    def env():
        return {"HOME": HOME, "USER": os.environ.get("USER", "user"), "LANG": os.environ.get("LANG", "C.UTF-8"), "TERM": "dumb",
                "PATH": f"{HOME}/pyuser/bin:/usr/local/bin:/usr/bin:/bin", "PYTHONPATH": site.getusersitepackages(),
                "PYTHONUSERBASE": f"{HOME}/pyuser", "PIP_BREAK_SYSTEM_PACKAGES": "1"}  # pip install --user stays in the private home

    def run(self, cmd, timeout, cwd=None, check=None):
        """Run one bash command. Raises subprocess.TimeoutExpired. check is called every second and ends the command if it raises."""
        argv, end = self.argv(cwd or self.work) + ["bash", "-c", cmd], time.monotonic() + timeout
        with subprocess.Popen(argv, env=self.env(), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, errors="replace") as p:
            try:
                while True:
                    try:
                        out, err = p.communicate(timeout=max(.05, min(1, end - time.monotonic())))
                        return subprocess.CompletedProcess(argv, p.returncode, out, err)
                    except subprocess.TimeoutExpired:
                        if time.monotonic() >= end:
                            raise
                    if check:
                        check()
            except BaseException:
                p.kill()  # everything in the sandbox goes with it
                raise

    def check(self):
        """'' if commands can run, otherwise what's wrong."""
        if not shutil.which("bwrap"):
            return "the sandbox program bwrap isn't installed (the package is called bubblewrap)"
        try:
            p = self.run("echo sandbox-ok", 20)
        except Exception as e:
            return f"the sandbox didn't start: {e}"
        return "" if p.stdout.strip() == "sandbox-ok" else "the sandbox didn't start: " + (p.stderr.strip() or f"exit {p.returncode}")[:200]

    def real_path(self, path):
        """Where a path the model names really is, for files the runner opens itself (images).
        Links are followed first, so a link in the work folder can't point at your other files."""
        p = HOME + path[1:] if path == "~" or path.startswith("~/") else path
        p = os.path.normpath(os.path.join(self.work, p))
        if p == "/tmp" or p.startswith("/tmp/"):
            p = self.tmp + p[4:]
        p = os.path.realpath(p)
        ok = [self.work, self.tmp] + self.read + self.write + ([self.downloads] if self.downloads else [])
        if not any(p == f or p.startswith(f.rstrip("/") + "/") for f in ok):
            raise PermissionError("that path is outside the sandbox")
        if self.remote and (p in self._hide()):
            raise PermissionError("that file is hidden on this step")
        return p


def last_failure():
    """What the watcher's or doctor's last test found wrong, or ''. API cards don't work until it's fixed."""
    d = S.read_json(os.path.join(S.RUN, "sandbox_check.json"))
    return "the sandbox test failed: " + "; ".join(d.get("failed") or ["unknown"]) if isinstance(d, dict) and not d.get("ok") else ""


def selftest():
    """Try what must work and what must not. Returns {"ok", "failed": [...], "missing": [tools]}."""
    failed, missing = [], []
    os.makedirs(S.RUN, exist_ok=True)
    top = tempfile.mkdtemp(prefix="sandbox_", dir=S.RUN)
    work, tmp, extra = (os.path.join(top, n) for n in ("work", "tmp", "extra"))
    for p in (work, tmp, extra):
        os.makedirs(p)
    S.write(os.path.join(extra, "note.txt"), "hello\n")
    S.write(os.path.join(work, ".env"), "SECRET=1\n")
    S.write(os.path.join(work, ".git", "config"), "token=1\n")
    os.makedirs(os.path.join(work, ".git", "hooks"))
    q = lambda p: "'" + p.replace("'", "'\\''") + "'"
    try:
        box = Box("selftest", work, tmp, read=[extra])
        far = Box("selftest", work, tmp, remote=True)
        bad = box.check()
        if bad:
            return {"ok": False, "failed": [bad], "missing": []}
        for b, what, cmd, want in [
                (box, "write in the work folder", "echo x > a.txt && rm a.txt", True),
                (box, "keep /tmp between commands", "echo x > /tmp/keep", True),
                (box, "find /tmp again", "test -e /tmp/keep", True),
                (box, "read the pack's files", f"grep -q hello {q(extra)}/note.txt", True),
                (box, "change the pack's files", f"echo x >> {q(extra)}/note.txt", False),
                (box, "see the board", f"test -e {q(S.INBOX)} || test -e {q(S.CARDS)}", False),
                (box, "see keys in the home folder", f"test -e ~/.ssh || test -e ~/.claude || test -e ~/.codex || test -e {q(S.KEYS_FILE)}", False),
                (box, "change a git hook", "echo x > .git/hooks/pre-commit", False),
                (box, "change the git settings", "echo x >> .git/config", False),
                (box, "use the rest of .git", "echo x > .git/index && rm .git/index", True),
                (far, "read git settings on a friend's step", "grep -q token .git/config", False),
                (far, "change .git on a friend's step", "echo x > .git/index", False),
                (box, "reach the desktop session", "test -e /run/user", False),
                (far, "work when a friend's machine is thinking", "echo x > b.txt && rm b.txt", True),
                (far, "read .env on a friend's step", "grep -q SECRET .env", False),
                (far, "see Downloads on a friend's step", "ls -A ~/Downloads 2>/dev/null | grep -q .", False),
                (far, "use the network on a friend's step", "exec 3<>/dev/tcp/1.1.1.1/53", False)]:
            if (b.run(cmd, 60).returncode == 0) != want:
                failed.append(("can't " if want else "CAN ") + what)
        for name, cmd in (("python3", "command -v python3"), ("git", "command -v git")):
            if box.run(cmd, 60).returncode:
                missing.append(name)
    except Exception as e:
        failed.append(f"{e.__class__.__name__}: {e}")
    finally:
        shutil.rmtree(top, ignore_errors=True)
    return {"ok": not failed, "failed": failed, "missing": missing}
