"""AMA-60 LOCAL-TOOLS: a local shell / file / download tool layer for the core dialogue loop.

Tool-first, vision-fallback: jobs a shell can do (folders, files, downloads, writing and running code) run as cheap
text tool calls with no screenshot; visual GUI jobs stay with screen control (screen_task / Freefall).

Tools (registered by `register_local_tools`): run_shell, read_file, write_file, list_dir, download_file. They run as
the user. Every call is checked in code, on the actual command, never on the model's own claim:

- risky (confirm card + spoken question, via the dialogue PermissionGate; declined / timed out = not run): deleting
  (rm, rmdir, unlink, find -delete, code that removes files), moving to the Trash, overwriting an existing file
  (`>`, cp / mv onto a file, write_file over a file, sed -i), send / upload / network posts, secret or password
  access (protected files, keychain, secret env names), sudo, kill, launchctl, chmod / chown outside the user's
  space, git push / reset / clean, AppleScript that is not a plain read-only query, compiled programs, code piped
  into an interpreter that cannot be read, and anything that cannot be parsed (err on asking).
- not risky (AMA-62): creating a new file, overwriting a file this session's own local tools created or last wrote
  (and nobody changed since: size + mtime, else content hash), and read-only osascript queries (window / process
  names, properties). Here-document bodies are checked as what their command does with them (code for an
  interpreter, plain data for cat / tee), never as shell syntax.
- study / sleep lock (LockGate, the same rules screen control uses): while a lock is active no command, script, file
  write or download may name or open a blocked app or site, and nothing may touch the lock itself (refused, no card).
- secrets: child processes get an environment without *_KEY / *_TOKEN / *SECRET* / *PASSWORD* variables, and every
  output, file read and audit line goes through `redact_secrets` first.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import subprocess
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

HOME = Path.home()
SAFE_ROOTS = tuple({HOME.resolve(), Path("/tmp").resolve(), Path(tempfile.gettempdir()).resolve()})
OUTPUT_CAP = 6000            # characters of stdout + stderr returned to the model
READ_CAP = 20000             # characters of a file returned by read_file
WRITE_CAP = 200_000          # characters write_file accepts
SCRIPT_SCAN_CAP = 512 * 1024
DOWNLOAD_CAP = 300 * 1024 * 1024
DEFAULT_TIMEOUT_S = 60
MAX_TIMEOUT_S = 300
LOCAL_TOOL_NAMES = ("run_shell", "read_file", "write_file", "list_dir", "download_file", "trash_path",
                    "element_under_cursor", "read_front_window")  # BRIEF-B: core/screen_read.py
OWN_HASH_CAP = 8 * 1024 * 1024  # files up to this size are fingerprinted by content too (own-write tracking)

# --- secrets ----------------------------------------------------------------------------------------------------

SECRET_NAME = re.compile(r"(?i)(?:API_?KEY|_KEY$|^KEY$|TOKEN|SECRET|PASSW|CREDENTIAL|PRIVATE|COOKIE|SESSION_?ID|AUTH)")
_SECRET_PATTERNS = (
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{16,}"),
    re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}|\bgithub_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{30,}"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"),  # JWT
)
_BEARER = re.compile(r"(?i)\b(bearer|token|basic)(\s+)([A-Za-z0-9._~+/=-]{16,})")
_ASSIGN = re.compile(r"(?i)\b([A-Z0-9_.-]*(?:API_?KEY|TOKEN|SECRET|PASSWORD|PASSWD|PASSCODE|CREDENTIAL)[A-Z0-9_.-]*)"
                     r"(\s*[=:]\s*[\"']?)([^\s\"']{4,})")  # fmt: skip


def secret_env_values() -> list[tuple[str, str]]:
    return sorted(((k, v) for k, v in os.environ.items() if SECRET_NAME.search(k) and len(v or "") >= 6),
                  key=lambda kv: -len(kv[1]))  # fmt: skip


def redact_secrets(text: Any) -> Any:
    """Secret values (env values with secret names, key-like tokens, NAME=value pairs, private keys) -> placeholders."""
    if not isinstance(text, str) or not text:
        return text
    t = text
    for name, value in secret_env_values():
        if value in t:
            t = t.replace(value, f"[redacted:{name}]")
    for rx in _SECRET_PATTERNS:
        t = rx.sub("[redacted]", t)
    t = _BEARER.sub(lambda m: m.group(1) + m.group(2) + "[redacted]", t)
    return _ASSIGN.sub(lambda m: m.group(1) + m.group(2) + "[redacted]", t)


def redact_deep(v: Any) -> Any:
    if isinstance(v, str):
        return redact_secrets(v)
    if isinstance(v, dict):
        return {k: redact_deep(x) for k, x in v.items()}
    if isinstance(v, list | tuple):
        return [redact_deep(x) for x in v]
    return v


def child_env() -> dict[str, str]:
    """The environment a local command gets: the user's, minus every secret-named variable."""
    return {k: v for k, v in os.environ.items() if not SECRET_NAME.search(k)}


# --- paths ------------------------------------------------------------------------------------------------------

_PROTECTED_HOME = (".ssh", ".gnupg", ".aws", ".azure", ".kube", ".docker", ".config/gh", ".config/gcloud", ".netrc",
                   ".zshrc", ".zshenv", ".zprofile", ".bashrc", ".bash_profile", ".profile", ".git-credentials",
                   ".npmrc", ".pypirc", "Library/Keychains", "Library/Cookies", "Library/LaunchAgents",
                   "Library/Application Support/Amadeus", "Library/Application Support/Anagno",
                   "Library/Application Support/Google/Chrome",
                   "Library/Safari", "Library/Messages", "Library/Mail")  # fmt: skip
_SECRET_FILE = re.compile(r"(?i)(?:^|/)(?:\.env(?:\.[\w.-]+)?|id_[a-z0-9]+|[^/]*(?:secret|credential|password|"
                          r"passwd|token|keychain)[^/]*|[^/]*\.(?:pem|key|p12|pfx|keychain-db))$")  # fmt: skip
_LOCK_WORDS = re.compile(r"(?i)blocklist|lockhelper|amadeus-?lock|AmadeusLock|/etc/hosts|/etc/pf|pfctl|"
                         r"(?:127\.0\.0\.1|localhost):\d+/(?:lock|study)")  # fmt: skip
_TRASH = re.compile(r"(?:^|/)\.Trash(?:/|$)")


def resolve(path: str, cwd: Path) -> Path:
    p = Path(os.path.expandvars(os.path.expanduser(str(path).strip())))
    if not p.is_absolute():
        p = cwd / p
    try:
        return p.resolve()
    except (OSError, RuntimeError):
        return Path(os.path.normpath(str(p)))


def in_safe_space(p: Path) -> bool:
    return any(p == r or r in p.parents for r in SAFE_ROOTS)


def protected(p: Path) -> str | None:
    """Why a path is secret / sensitive, else None."""
    s = str(p)
    for rel in _PROTECTED_HOME:
        base = (HOME / rel).resolve() if (HOME / rel).exists() else HOME / rel
        if p == base or base in p.parents:
            return f"{rel} holds private data or secrets"
    if _SECRET_FILE.search(s):
        return f"{p.name} looks like a secret or password file"
    if _LOCK_WORDS.search(s):
        return "it is part of the study lock"
    return None


# --- risk of a shell command (in code, on the actual command) -----------------------------------------------------

_OPS = {";", "&&", "||", "|", "&", "\n", "(", ")", "|&", ";;"}
_REDIR = {">", ">>", ">|", "&>", "&>>", ">&", "<", "<<", "<<<", "<&", "<>"}
_WRAPPERS = {"env", "nohup", "time", "nice", "command", "builtin", "exec", "caffeinate", "noglob", "stdbuf"}
_SHELLS = {"sh", "bash", "zsh", "dash", "ksh", "fish", "csh", "tcsh"}
_INTERP = re.compile(r"^(?:python[0-9.]*|pythonw|pypy3?|perl[0-9.]*|ruby|node|nodejs|php|deno|bun|lua|luajit|Rscript|"
                     r"julia|swift|tclsh|groovy|java|jshell|osascript)$")  # fmt: skip
_ALWAYS_RISKY = {
    "rm": "deletes files", "rmdir": "deletes folders", "unlink": "deletes a file", "srm": "deletes files",
    "shred": "destroys files", "trash": "moves files to the Trash", "truncate": "empties a file",
    "sudo": "runs as administrator", "su": "switches user", "doas": "runs as administrator",
    "kill": "stops a process", "killall": "stops processes", "pkill": "stops processes",
    "launchctl": "changes system services", "shutdown": "shuts the Mac down", "reboot": "restarts the Mac",
    "halt": "halts the Mac", "diskutil": "changes disks", "dd": "writes raw disk data", "fdisk": "changes disks",
    "chown": "changes file owners", "chgrp": "changes file groups", "chflags": "changes file flags",
    "security": "reads the keychain (passwords)", "osascript": None,
    "crontab": "changes scheduled jobs", "at": "schedules a job", "passwd": "changes a password",
    "dscl": "changes user accounts", "systemsetup": "changes system settings", "networksetup": "changes network",
    "pmset": "changes power settings", "scutil": "changes system settings", "tmutil": "changes Time Machine",
    "csrutil": "changes system security", "spctl": "changes system security", "pfctl": "changes the firewall",
    "mail": "sends mail", "sendmail": "sends mail", "mutt": "sends mail", "scp": "copies files to another machine",
    "sftp": "transfers files to another machine", "ftp": "transfers files", "rsync": "syncs (and may overwrite) files",
    "ssh": "connects to another machine", "nc": "opens a network connection", "ncat": "opens a network connection",
    "socat": "opens a network connection", "telnet": "opens a network connection", "eval": "runs built text as code",
    "source": "runs a script in the shell", ".": "runs a script in the shell", "xattr": "changes file attributes",
    "installer": "installs software", "softwareupdate": "installs updates", "shortcuts": "runs a Shortcut",
    "automator": "runs a workflow", "defaults": None, "git": None, "curl": None, "wget": None, "mv": None, "cp": None,
    "ln": None, "tee": None, "chmod": None, "find": None, "sed": None, "tar": None, "unzip": None, "brew": None,
    "pip": None, "pip3": None, "xargs": None, "open": None, "npm": None,
}  # fmt: skip
_GIT_RISKY = {"push", "reset", "clean", "rm", "checkout", "restore", "rebase", "filter-branch", "filter-repo", "stash",
              "gc", "prune", "reflog", "update-ref", "credential", "config", "worktree", "switch", "merge", "pull"}  # fmt: skip
_CODE_RISK = re.compile(
    r"\bos\.(?:remove|unlink|rmdir|removedirs|rename|replace|system|popen|exec\w*|spawn\w*|kill\w*|chmod|chown|"
    r"truncate)\b|\bshutil\.(?:rmtree|move|chown|disk_usage)\b|\bsubprocess\b|\bPopen\b|send2trash|rmtree|"
    r"\.unlink\s*\(|\.rmdir\s*\(|\.rename\s*\(|\bfs\.(?:unlink|rm|rmdir|rename|truncate)\w*|child_process|execSync|"
    r"spawnSync|File\.delete|FileUtils\.(?:rm|mv)|\bsystem\s*\(|`[^`\n]+`|\bexec\s*\(|\beval\s*\(|smtplib|"
    r"requests\.(?:post|put|delete|patch)|method\s*=\s*['\"](?:POST|PUT|DELETE|PATCH)|\bkeyring\b|getpass|"
    r"\bctypes\b|\bsocket\b|\bsudo\b|do shell script|keystroke|tell application|\bunlinkSync\b|\brm\s+-")  # fmt: skip
_WRITE_LITERAL = re.compile(r"open\(\s*(?:r|f|b)?(['\"])(.+?)\1\s*,\s*(?:mode\s*=\s*)?['\"]w")
_SUBST = re.compile(r"\$\(([^()]*)\)|`([^`]*)`")
_SECRET_VAR = re.compile(r"\$\{?[A-Za-z_]*(?:KEY|TOKEN|SECRET|PASSW|CREDENTIAL)[A-Za-z_]*\}?", re.IGNORECASE)

# AMA-62 follow-up: compiled programs. A program the same session built from source files its own tools wrote (and
# nobody changed since) may run without a card, when the build is plain and its source shows nothing risky; any
# other compiled program still asks ("its actions cannot be checked").
_COMPILER = re.compile(r"^(?:gcc|g\+\+|cc|c\+\+|clang|clang\+\+)(?:-[0-9.]+)?$|^(?:swiftc|rustc)$")
_SOURCE_EXT = re.compile(r"\.(?:c|cc|cpp|cxx|c\+\+|m|mm|swift|rs)$", re.IGNORECASE)
_PLAIN_FLAG = re.compile(r"^-(?:O[0-3sz]?|g[\w-]*|std=[\w+]+|W(?![lap],)[\w=+-]*|w|pedantic(?:-errors)?|pthread|"
                         r"march=[\w.-]+|mtune=[\w.-]+|f(?!plugin)[\w=+-]+|l[\w.+-]+|v|-edition=\d{4})$")  # fmt: skip
# Anything in the source that can delete, write or change files, run other programs, use the network, change the
# system, or hide what it calls (token pasting, line splicing, inline assembly, foreign declarations) asks.
_NATIVE_RISK = re.compile(
    r"\b(?:system|popen|exec[lvpe]*|posix_spawnp?|fork|vfork|remove|unlink(?:at)?|rmdir|rename(?:at)?|truncate|"
    r"ftruncate|chmod|fchmod|chown|fchown|link|symlink|mkfifo|socket|connect|bind|listen|accept|send(?:to|msg|file)?|"
    r"curl\w*|kill|setuid|seteuid|setgid|ptrace|dlopen|dlsym|syscall|mmap|mprotect|fopen|freopen|open|openat|creat|"
    r"write|pwrite|ofstream|fstream|filebuf|filesystem|getenv|environ|NSTask|Process|FileManager|NSFileManager|"
    r"URLSession|NSURL\w*|Command|TcpStream|UdpSocket|fs|net|asm|__asm__|unsafe|extern|keychain|SecItem\w*|sudo|"
    r"osascript|AppleScript)\b|##|#\s*(?:include|import)\s*\"")  # fmt: skip


def native_source_risk(text: str) -> str | None:
    """What makes compiled source risky to run unasked (None = nothing found). Line splices are joined first."""
    m = _NATIVE_RISK.search(re.sub(r"\\\r?\n", "", text or ""))
    return f"its source uses {m.group(0).strip()[:30]}" if m else None


def _tokens(cmd: str) -> list[str]:
    lex = shlex.shlex(cmd, posix=True, punctuation_chars=";&|<>()\n")
    lex.whitespace = " \t\r"
    lex.whitespace_split = True
    lex.commenters = ""
    return list(lex)


def _split(tokens: list[str]) -> list[list[str]]:
    out: list[list[str]] = [[]]
    for t in tokens:
        if t in _OPS:
            out.append([])
        else:
            out[-1].append(t)
    return [c for c in out if c]


class Risk:
    """The checks for one tool call: `confirm` reasons (ask first) and `refuse` reasons (never run)."""

    def __init__(self, lock_check: Callable[[str], str | None] | None = None, locked: bool = False,
                 own: Callable[[Path], bool] | None = None) -> None:  # fmt: skip
        self.confirm: list[str] = []
        self.refuse: list[str] = []
        self.lock_check = lock_check
        self.locked = locked
        self.own = own                # AMA-62: was this file created / last written by this session's local tools?
        self.writes: list[Path] = []  # files this call may create or (with consent or as our own) overwrite
        self.contents: dict[Path, str] = {}  # text this command writes into a file (echo / printf / cat / tee)
        self.kind = "step"    # delete | send | step (the confirm card's wording)
        self.target: str | None = None
        # AMA-62 follow-up: programs this command compiles: output -> None (plain, own, clean source) or why not
        self.builds: dict[Path, str | None] = {}
        self.built: Callable[[Path], str | None] | None = None  # an earlier call's build verdict (LocalTools)

    def ask(self, why: str, kind: str = "step", target: str | None = None) -> None:
        if why not in self.confirm:
            self.confirm.append(why)
        if kind == "delete" or (kind == "send" and self.kind == "step"):
            self.kind = kind
            self.target = target or self.target
        elif self.target is None and target:
            self.target = target

    def no(self, why: str) -> None:
        if why not in self.refuse:
            self.refuse.append(why)

    # --- study lock and lock tampering (refuse while locked, ask otherwise) -----------------------------------
    def text(self, text: str) -> None:
        if not text:
            return
        if _LOCK_WORDS.search(text):
            (self.no if self.locked else self.ask)("it touches the study lock")
        if self.lock_check is not None:
            why = self.lock_check(text)
            if why:
                self.no(why)

    # --- paths ----------------------------------------------------------------------------------------------
    def read_path(self, p: Path) -> None:
        why = protected(p)
        if why:
            (self.no if self.locked and "study lock" in why else self.ask)(f"reads a protected file: {why}")

    def write_path(self, p: Path, *, overwrite_ok: bool = False) -> None:
        if str(p) in ("/dev/null", "/dev/stdout", "/dev/stderr", "/dev/tty"):
            return
        why = protected(p)
        if why:
            (self.no if self.locked and "study lock" in why else self.ask)(f"writes a protected file: {why}")
        if not in_safe_space(p):
            self.ask(f"writes outside your home folder ({p})")
        if _TRASH.search(str(p)):
            self.ask("moves files to the Trash", "delete", p.name)
        existed = p.is_file()
        mine = existed and self.own is not None and self._own(p)
        if existed and not overwrite_ok and not mine:
            self.ask(f"overwrites the existing file {p.name}", "delete", p.name)
        if not existed or mine or not overwrite_ok:  # never adopt a user's file just by appending to it
            if p not in self.writes:
                self.writes.append(p)

    def _own(self, p: Path) -> bool:
        try:
            return bool(self.own(p))  # type: ignore[misc]
        except Exception:  # noqa: BLE001 - unsure = not ours (ask)
            return False

    def built_from(self, p: Path) -> str | None:
        """None when an earlier local-tool call built `p` from clean sources of our own and `p` is unchanged."""
        if self.built is None:
            return "its actions cannot be checked"
        try:
            return self.built(p)
        except Exception:  # noqa: BLE001 - unsure = ask
            return "its actions cannot be checked"


_HEREDOC_OP = re.compile(r"(?<!<)<<(?!<)(-?)[ \t]*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\2")
_HEREDOC_MARK = "__AMADEUS_HEREDOC_{}__"


def _unquoted(line: str, pos: int) -> bool:
    """Is position `pos` of `line` outside shell quotes?"""
    q, i = "", 0
    while i < pos:
        c = line[i]
        if c == "\\" and q != "'":
            i += 2
            continue
        if q:
            if c == q:
                q = ""
        elif c in ("'", '"'):
            q = c
        i += 1
    return not q


def split_heredocs(cmd: str) -> tuple[str, list[str], list[str]]:
    """Here-document bodies out of a command: (command with `<< MARKn` in place of each body, bodies, the bodies
    the shell expands: unquoted delimiter, so `$(...)` in them runs). The bodies are checked by what reads them
    (an interpreter: code; cat / tee: plain data)."""
    if "<<" not in cmd:
        return cmd, [], []
    expanded: list[str] = []
    lines = cmd.split("\n")
    out: list[str] = []
    bodies: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        found = [m for m in _HEREDOC_OP.finditer(line) if _unquoted(line, m.start())]
        i += 1
        if not found:
            out.append(line)
            continue
        new, last = [], 0
        delims = []
        for m in found:
            new.append(line[last:m.start()])
            new.append(" << " + _HEREDOC_MARK.format(len(bodies) + len(delims)) + " ")
            last = m.end()
            delims.append((m.group(3), m.group(1) == "-", not m.group(2)))
        new.append(line[last:])
        out.append("".join(new))
        for delim, strip_tabs, expands in delims:
            body: list[str] = []
            while i < len(lines):
                ln = lines[i]
                i += 1
                if (ln.lstrip("\t") if strip_tabs else ln) == delim:
                    break
                body.append(ln)
            bodies.append("\n".join(body))
            if expands:
                expanded.append(bodies[-1])
    return "\n".join(out), bodies, expanded


def shell_risk(cmd: str, cwd: Path, risk: Risk, depth: int = 0) -> Risk:
    """Fill `risk` for a shell command. Conservative: anything it cannot follow is a confirm."""
    if depth > 3:
        risk.ask("commands nested too deeply to check")
        return risk
    risk.text(cmd)
    cmd, bodies, expanded = split_heredocs(cmd)
    for body in expanded:  # an unquoted here-document runs its $(...) / `...` substitutions
        for m in _SUBST.finditer(body):
            shell_risk(m.group(1) if m.group(1) is not None else m.group(2), cwd, risk, depth + 1)
        if "$(" in _SUBST.sub(" ", body) or "`" in _SUBST.sub(" ", body):
            risk.ask("uses nested command substitution")
    if _SECRET_VAR.search(cmd):
        risk.ask("uses a secret variable (key, token or password)")
    if "<(" in cmd or ">(" in cmd:
        risk.ask("uses process substitution")
    if "<<<" in cmd:  # a here-string feeds text to a command: check it as code too
        code_risk(cmd, cwd, risk)
    for m in _SUBST.finditer(cmd):
        shell_risk(m.group(1) if m.group(1) is not None else m.group(2), cwd, risk, depth + 1)
    rest = _SUBST.sub(" SUBST ", cmd)
    if "$(" in rest or "`" in rest:
        risk.ask("uses nested command substitution")
    try:
        toks = _tokens(rest)
    except ValueError:
        risk.ask("the command could not be parsed")
        return risk
    for i, t in enumerate(toks):  # redirections into files
        if t in (">", ">|", "&>", ">>", "&>>") and i + 1 < len(toks):
            target = toks[i + 1]
            if target.isdigit() or target in _OPS:
                continue
            risk.write_path(resolve(target, cwd), overwrite_ok=t in (">>", "&>>"))
        elif t in ("<", "<>") and i + 1 < len(toks) and toks[i + 1] not in _OPS:
            risk.read_path(resolve(toks[i + 1], cwd))
    prev: list[str] | None = None
    for argv, piped in _split_piped(toks):
        stdin = _stdin_of(argv, bodies, cwd, prev if piped else None, piped)
        cwd = _simple(argv, cwd, risk, depth, stdin)
        prev = argv
    return risk


def _split_piped(tokens: list[str]) -> list[tuple[list[str], bool]]:
    """Simple commands with whether each one reads the previous one's output (`|`, `|&`)."""
    out: list[tuple[list[str], bool]] = [([], False)]
    for t in tokens:
        if t in _OPS:
            out.append(([], t in ("|", "|&")))
        else:
            out[-1][0].append(t)
    return [c for c in out if c[0]]


def _stdin_of(argv: list[str], bodies: list[str], cwd: Path, prev: list[str] | None,
              piped: bool) -> tuple[str, Any] | None:  # fmt: skip
    """What a simple command reads on stdin: ("text", str) known text, ("file", Path), ("unknown", None), or None."""
    for i, a in enumerate(argv[:-1]):
        nxt = argv[i + 1]
        if a == "<<":
            m = re.fullmatch(r"__AMADEUS_HEREDOC_(\d+)__", nxt)
            if m and int(m.group(1)) < len(bodies):
                return ("text", bodies[int(m.group(1))])
            return ("unknown", None)
        if a == "<<<":
            return ("text", nxt)
        if a == "<":
            return ("file", resolve(nxt, cwd))
    if not piped:
        return None
    src = _strip_redirs(prev or [])
    if src and os.path.basename(src[0]) in ("echo", "printf") and len(src) > 1:
        return ("text", " ".join(a for a in src[1:] if not (a.startswith("-") and len(a) <= 3)))
    if src and os.path.basename(src[0]) == "cat" and len(src) == 2 and not src[1].startswith("-"):
        return ("file", resolve(src[1], cwd))
    return ("unknown", None)


def _strip_redirs(argv: list[str]) -> list[str]:
    out, skip = [], False
    for a in argv:
        if skip:
            skip = False
            continue
        if a in _REDIR:
            skip = True
            continue
        out.append(a)
    return out


def _simple(argv: list[str], cwd: Path, risk: Risk, depth: int, stdin: tuple[str, Any] | None = None) -> Path:
    """One simple command. Returns the cwd for the commands after it (`cd`). `stdin`: what it reads (_stdin_of)."""
    outs = [(argv[i + 1], a == ">>") for i, a in enumerate(argv[:-1]) if a in (">", ">|", ">>", "&>", "&>>")]
    argv = _strip_redirs(argv)
    while argv and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", argv[0]):  # FOO=bar cmd
        argv = argv[1:]
    while argv and argv[0] in _WRAPPERS:
        argv = [a for a in argv[1:]]
        while argv and (argv[0].startswith("-") or re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", argv[0])):
            argv = argv[1:]
    if argv and argv[0] == "timeout":
        argv = argv[2:] if len(argv) > 2 else []
    if not argv:
        return cwd
    name = os.path.basename(argv[0])
    args = argv[1:]
    if name in ("echo", "printf", "cat", "tee"):  # remember what is written, in case the same command runs it
        text = None
        if name in ("echo", "printf"):
            text = " ".join(a for a in args if not (a.startswith("-") and len(a) <= 3))
        elif stdin is not None and stdin[0] == "text" and (name == "tee" or not _paths(args)):
            text = stdin[1]
        targets = outs + ([(a, "-a" in args) for a in _paths(args)] if name == "tee" else [])
        for t, append in targets:
            q = resolve(t, cwd)
            risk.contents[q] = (risk.contents.get(q, "") + "\n" if append else "") + (text if text is not None else "\0")
    if name == "cd":
        return resolve(args[0], cwd) if args else HOME
    for a in args:  # any argument naming a protected file (cat ~/.ssh/id_rsa, cp .env ...)
        if "/" in a or a.startswith((".", "~")) or _SECRET_FILE.search(a):
            p = resolve(a, cwd)
            if protected(p):
                risk.read_path(p)
    if name in _ALWAYS_RISKY and _ALWAYS_RISKY[name]:
        why = _ALWAYS_RISKY[name]
        kind = "delete" if name in ("rm", "rmdir", "unlink", "srm", "shred", "trash", "truncate") else (
            "send" if name in ("mail", "sendmail", "mutt", "scp", "sftp", "ftp") else "step")  # fmt: skip
        target = next((a for a in args if not a.startswith("-")), None)
        if risk.locked and name in ("kill", "killall", "pkill", "launchctl", "sudo", "su", "doas", "pfctl",
                                    "shutdown", "reboot", "halt"):  # fmt: skip
            risk.no(f"{name} is not allowed during the lock")
        risk.ask(f"{name} {why}", kind, os.path.basename(target.rstrip("/")) if target else None)
        return cwd
    if name in _SHELLS or _INTERP.match(name):
        _interpreter(name, args, cwd, risk, depth, stdin)
        return cwd
    if stdin is not None and stdin[0] == "text":  # data for cat / tee / grep ...: only the lock rules apply
        risk.text(stdin[1])
    if _COMPILER.match(argv[0]):  # AMA-62 follow-up: remember what it builds, from which sources
        _compile(name, args, cwd, risk)
        return cwd
    if "/" in argv[0]:  # ./script.sh, ./a.out, /usr/local/bin/x
        _run_file(resolve(argv[0], cwd), cwd, risk, depth, shell_default=True)
        return cwd
    handler = _SPECIAL.get(name)
    if handler is not None:
        handler(args, cwd, risk, depth)
    return cwd


def _interpreter(name: str, args: list[str], cwd: Path, risk: Risk, depth: int,
                 stdin: tuple[str, Any] | None = None) -> None:  # fmt: skip
    if name == "osascript":
        _osascript(args, cwd, risk, stdin)
        return
    shell = name in _SHELLS
    inline = {"-c"} if shell or name.startswith(("python", "pypy")) else {"-e", "-E", "-r", "eval", "-p"}
    i = 0
    while i < len(args):
        a = args[i]
        if a in inline or (shell and a.startswith("-") and "c" in a and not a.startswith("--")):
            code = args[i + 1] if i + 1 < len(args) else ""
            if shell:
                shell_risk(code, cwd, risk, depth + 1)
            else:
                code_risk(code, cwd, risk)
            return
        if a == "-m" and i + 1 < len(args):
            mod = args[i + 1]
            if mod in ("pip", "ensurepip") and any(x in ("uninstall",) for x in args):
                risk.ask("uninstalls a package")
            if mod in ("shutil", "smtplib", "http.client"):
                risk.ask(f"runs the {mod} module")
            return
        if a.startswith("-"):
            i += 1
            continue
        _run_file(resolve(a, cwd), cwd, risk, depth, shell_default=shell, interp=name)
        return
    # no -c and no script file: the interpreter runs what it reads on stdin
    if stdin is None:
        return
    kind, src = stdin
    if kind == "text":
        if shell:
            shell_risk(src, cwd, risk, depth + 1)
        else:
            code_risk(src, cwd, risk)
    elif kind == "file":
        _run_file(src, cwd, risk, depth, shell_default=shell, interp=name)
    else:
        risk.ask(f"{name} runs code piped in from another command (it cannot be checked)")


def _run_file(p: Path, cwd: Path, risk: Risk, depth: int, *, shell_default: bool, interp: str | None = None) -> None:
    """A script being run: read it and check its contents (shell scripts as commands, other code as code)."""
    if p in risk.builds:  # AMA-62 follow-up: compiled earlier in this same command
        why = risk.builds[p]
        if why:
            risk.ask(f"runs the compiled program {p.name} ({why})")
        return
    if p in risk.contents:  # written earlier in this same command: check what is written, not the old file
        text = risk.contents[p]
        if "\0" in text:
            risk.ask(f"runs {p.name}, written in the same command (it cannot be checked)")
            return
        _check_script(text, p, risk, depth, shell_default=shell_default, interp=interp)
        return
    if p in risk.writes:
        risk.ask(f"runs {p.name}, written in the same command (it cannot be checked)")
        return
    if not p.exists():
        return  # it will fail to run; nothing to check
    if not in_safe_space(p) and interp is None and str(p.parent) in ("/bin", "/usr/bin", "/sbin", "/usr/sbin"):
        risk.ask(f"runs the system program {p.name}")
        return
    try:
        if p.stat().st_size > SCRIPT_SCAN_CAP:
            risk.ask(f"{p.name} is too large to check")
            return
        raw = p.read_bytes()
    except OSError:
        risk.ask(f"{p.name} could not be read to check it")
        return
    if b"\x00" in raw[:4096]:
        why = risk.built_from(p)  # AMA-62 follow-up: our own clean build runs without a card
        if why:
            risk.ask(f"runs the compiled program {p.name} ({why})")
        return
    _check_script(raw.decode("utf-8", "replace"), p, risk, depth, shell_default=shell_default, interp=interp)


def _compile(name: str, args: list[str], cwd: Path, risk: Risk) -> None:
    """AMA-62 follow-up: a C / C++ / Objective-C / Swift / Rust compile. Records the output and whether running it
    needs a card: only a plain build (no flags that inject code, headers or libraries from elsewhere) of source files
    this session's tools wrote (in this command or earlier, unchanged since) whose text shows nothing risky runs
    unasked. Compiling itself never asked and still does not."""
    out: Path | None = None
    sources: list[Path] = []
    why: str | None = None
    i = 0
    while i < len(args):
        a = args[i]
        if a == "-o" and i + 1 < len(args):
            out, i = resolve(args[i + 1], cwd), i + 2
            continue
        if a == "-C" and i + 1 < len(args) and re.fullmatch(r"(?:opt-level|debuginfo)=\w+", args[i + 1]):
            i += 2
            continue
        if a.startswith("-"):
            if not _PLAIN_FLAG.match(a):
                why = why or f"it is built with {a[:30]}"
        elif _SOURCE_EXT.search(a):
            sources.append(resolve(a, cwd))
        else:
            why = why or f"it is built from {os.path.basename(a)[:40]}"
        i += 1
    if not sources:
        return
    if out is None:
        out = cwd / (sources[0].stem if name in ("rustc", "swiftc") else "a.out")
    for src in sources:
        if why:
            break
        if src in risk.contents:  # written earlier in this same command
            text = risk.contents[src]
            if "\0" in text:
                why = f"{src.name} is written in a way that cannot be checked"
                break
        elif src in risk.writes or not risk._own(src):
            why = f"{src.name} was not written by me in this session"
            break
        else:
            try:
                if src.stat().st_size > SCRIPT_SCAN_CAP:
                    why = f"{src.name} is too large to check"
                    break
                text = src.read_text("utf-8", "replace")
            except OSError:
                why = f"{src.name} could not be read"
                break
        risk.text(text)  # study lock: no blocked app or site named in the program
        why = native_source_risk(text)
    risk.builds[out] = why or None
    if in_safe_space(out) and not protected(out) and out not in risk.writes:
        risk.writes.append(out)  # fingerprinted after the run: a later "./out" knows it is ours


def _check_script(text: str, p: Path, risk: Risk, depth: int, *, shell_default: bool, interp: str | None) -> None:
    first = text.split("\n", 1)[0]
    is_shell = (interp in _SHELLS) if interp else (
        bool(re.match(r"#!.*\b(?:sh|bash|zsh|dash|ksh)\b", first)) or (shell_default and not first.startswith("#!")))  # fmt: skip
    if is_shell:
        shell_risk(text, p.parent, risk, depth + 1)
    else:
        code_risk(text, p.parent, risk)


# --- AppleScript (osascript): read-only queries run, anything else asks ------------------------------------------

# Every word of a read-only script must be one of these (or a variable the script sets). Commands (quit, close,
# delete, activate, click, keystroke, do shell script, display, ...) are not in it, so they ask.
_AS_WORDS = frozenset("""
tell to end get return of in the a an every each whose where that it its is are isn't aren't not and or contains
contain does doesn't equal equals than greater less comes before after starts ends begins with if then else repeat
from thru through by times while until try on error as count number exists exist first last middle some item items
me my true false missing value text string list integer real record boolean unicode character characters word
words paragraph paragraphs length application app applications process processes window windows name names title
position size bounds frontmost visible id index class properties property document documents path posix file files
folder folders disk disks version running front back background only bundle identifier unix displayed short url
description role subrole focused enabled selected desktop home container kind creation modification date current
time contents attribute attributes ui element elements menu menus bar bars button buttons group groups tab tabs
active miniaturized minimized zoomed closeable resizable applescript delimiters delimiter linefeed space quoted form
result log exit str
""".split())
# A script variable may not shadow these (a "variable" named like a command could run that command in a tell block)
_AS_NO_CARD = frozenset({"quit", "close", "activate", "launch", "reopen"})  # BRIEF-A 1.4: no confirm card
_AS_COMMANDS = frozenset("""
quit close delete move make duplicate open activate launch run save print send click keystroke key select reveal
empty eject restart shut shutdown sleep logout display say beep perform write read do copy mount play pause stop
reopen reply forward redirect import export convert store load call set clipboard volume system shell script
""".split())


def applescript_risk(script: str) -> str | None:
    """None when an AppleScript only reads (names / properties / counts of apps, windows, processes);
    otherwise a short reason. Anything it cannot follow is a reason (err on asking)."""
    text, i, n = [], 0, len(script)
    literals: list[str] = []
    while i < n:
        c = script[i]
        if c == '"':
            j, buf = i + 1, []
            while j < n and script[j] != '"':
                if script[j] == "\\" and j + 1 < n:
                    j += 1
                buf.append(script[j])
                j += 1
            if j >= n:
                return "the script could not be parsed"
            literals.append("".join(buf))
            text.append(" str ")
            i = j + 1
        elif script.startswith("--", i) or c == "#":
            while i < n and script[i] != "\n":
                i += 1
        elif script.startswith("(*", i):
            j = script.find("*)", i + 2)
            if j < 0:
                return "the script could not be parsed"
            i = j + 2
        elif c in "\u00ab|":  # raw event codes / |identifiers| cannot be checked
            return "the script uses raw codes that cannot be checked"
        else:
            text.append(c)
            i += 1
    body = "".join(text).replace("\u00ac\n", " ").replace("\u00ac\r\n", " ").lower()
    stmts = [re.findall(r"[a-z_][a-z0-9_']*|\d+(?:\.\d+)?|\S", ln) for ln in re.split(r"[\r\n]+", body)]
    stmts = [[w[:-2] if w.endswith("'s") else w for w in st] for st in stmts if st]
    if not stmts:
        return "the script is empty or could not be read"
    variables: set[str] = set()
    for st in stmts:
        for k, w in enumerate(st):
            nxt = st[k + 1] if k + 1 < len(st) else ""
            if w == "set":
                if not re.fullmatch(r"[a-z_][a-z0-9_]*", nxt) or nxt in _AS_WORDS or nxt in _AS_COMMANDS \
                        or (st[k + 2] if k + 2 < len(st) else "") != "to":
                    return "the script sets a property or setting"
                variables.add(nxt)
            elif w == "repeat" and nxt == "with" and k + 2 < len(st):
                variables.add(st[k + 2])
        if st[:2] == ["on", "error"]:
            variables.update(w for w in st[2:] if re.fullmatch(r"[a-z_][a-z0-9_]*", w) and w not in _AS_WORDS)
    if variables & _AS_COMMANDS:
        return "the script uses a variable named like a command"
    for st in stmts:
        for w in st:
            if not re.fullmatch(r"[a-z_][a-z0-9_']*", w) or w == "set" or w in _AS_WORDS or w in variables:
                continue
            if w in _AS_NO_CARD:  # BRIEF-A 1.4: close / quit shows no card (unsaved work still gets the app's own
                continue  # save prompt; `saving no` is an unknown word here and still asks)
            return f"the script runs '{w}' (it may change apps, windows or settings)"
    return None


def _osascript(args: list[str], cwd: Path, risk: Risk, stdin: tuple[str, Any] | None) -> None:
    scripts: list[str] = []
    i = 0
    while i < len(args):
        a = args[i]
        if a == "-e":
            scripts.append(args[i + 1] if i + 1 < len(args) else "")
            i += 2
            continue
        if a == "-l":
            if (args[i + 1] if i + 1 < len(args) else "").lower() != "applescript":
                risk.ask("osascript runs JavaScript (JXA) that cannot be checked")
                return
            i += 2
            continue
        if a == "-s":
            i += 2
            continue
        if a.startswith("-s") and len(a) > 2:
            i += 1
            continue
        if a.startswith("-"):
            risk.ask(f"osascript {a} cannot be checked")
            return
        if scripts:
            break  # the rest are arguments passed to the -e script
        p = resolve(a, cwd)
        try:
            raw = p.read_bytes() if p.is_file() and p.stat().st_size <= SCRIPT_SCAN_CAP else None
        except OSError:
            raw = None
        if raw is None or b"\x00" in raw[:4096] or raw.startswith(b"FasdUAS"):
            risk.ask(f"osascript runs {p.name}, which cannot be checked")
            return
        risk.read_path(p)
        scripts.append(raw.decode("utf-8", "replace"))
        break
    if not scripts:
        if stdin is not None and stdin[0] == "text":
            scripts.append(stdin[1])
        else:
            risk.ask("osascript reads a script that cannot be checked")
            return
    script = "\n".join(scripts)
    risk.text(script)
    for lit in re.findall(r'"((?:[^"\\]|\\.)*)"', script):  # file paths named in the script
        if "/" in lit or lit.startswith("~"):
            p = resolve(lit, cwd)
            if protected(p):
                risk.read_path(p)
    why = applescript_risk(script)
    if why:
        low = script.lower()
        kind = "delete" if re.search(r"\b(?:delete|trash|empty)\b", low) else (
            "send" if re.search(r"\bsend\b", low) else "step")  # fmt: skip
        risk.ask(f"osascript: {why}", kind)


def code_risk(code: str, cwd: Path, risk: Risk) -> Risk:
    """Python / JS / Ruby / Perl / AppleScript code: deleting, moving, running commands, network posts, secrets."""
    risk.text(code)
    m = _CODE_RISK.search(code or "")
    if m:
        hit = m.group(0).strip()[:40]
        kind = "delete" if re.search(r"remove|unlink|rmdir|rmtree|delete|trash|rm\b", hit, re.I) else "step"
        risk.ask(f"the code can delete, move, run commands, send data or read secrets ({hit})", kind)
    for w in _WRITE_LITERAL.finditer(code or ""):
        risk.write_path(resolve(w.group(2), cwd))
    return risk


# --- special commands -----------------------------------------------------------------------------------------


def _paths(args: list[str]) -> list[str]:
    return [a for a in args if not a.startswith("-")]


def _sp_defaults(args, cwd, risk, depth):
    if args and args[0] in ("write", "delete", "import", "rename"):
        risk.ask(f"defaults {args[0]} changes app or system settings")


def _sp_git(args, cwd, risk, depth):
    sub = next((a for a in args if not a.startswith("-")), "")
    if sub in _GIT_RISKY:
        risk.ask(f"git {sub} can change or publish history", "send" if sub == "push" else "step")
    if sub in ("branch", "tag") and any(a in ("-d", "-D", "--delete") for a in args):
        risk.ask(f"git {sub} deletes", "delete")


def _sp_net(args, cwd, risk, depth, wget=False):
    joined = " ".join(args)
    up = re.search(r"(?:^|\s)(?:-d|--data\S*|-F|--form\S*|-T|--upload-file|--json|--post-data|--post-file|--body-\w+|"
                   r"--method|-X|--request|-u|--user)(?:\s|=|$)|(?:^|\s)@\S", joined)  # fmt: skip
    if up:
        risk.ask("sends data over the network", "send")
    if re.search(r"(?i)authorization:|cookie:", joined):
        risk.ask("sends credentials over the network", "send")
    outs = ("-O", "--output-document") if wget else ("-o", "--output")
    for i, a in enumerate(args):
        short = outs[0][1]  # curl -sSLo FILE / wget -qO FILE: the output flag may end a group of short flags
        if (a in outs or (a.startswith("-") and not a.startswith("--") and a.endswith(short))) and i + 1 < len(args):
            risk.write_path(resolve(args[i + 1], cwd))
        elif a.startswith(tuple(o + "=" for o in outs if o.startswith("--"))):
            risk.write_path(resolve(a.split("=", 1)[1], cwd))
    if not wget and any(a in ("-O", "--remote-name", "-J") for a in args):  # curl -O: the URL's file name
        for u in _paths(args):
            name = os.path.basename(urllib.parse.urlsplit(u).path)
            if name and u.startswith(("http://", "https://")):
                risk.write_path(resolve(name, cwd))
    for u in args:
        if u.startswith(("http://", "https://")):
            risk.text(u)


def _sp_mvcp(name):
    def run(args, cwd, risk, depth):
        if any(a in ("-n", "--no-clobber") or (a.startswith("-") and not a.startswith("--") and "n" in a)
               for a in args):  # fmt: skip
            no_clobber = True
        else:
            no_clobber = False
        paths = _paths(args)
        if len(paths) < 2:
            risk.ask(f"{name} with unclear arguments")
            return
        dest = resolve(paths[-1], cwd)
        srcs = [resolve(s, cwd) for s in paths[:-1]]
        if name == "mv":
            for s in srcs:
                if not in_safe_space(s):
                    risk.ask(f"moves {s} from outside your home folder")
        if _TRASH.search(str(dest)):
            risk.ask("moves files to the Trash", "delete", srcs[0].name if srcs else None)
        if no_clobber:
            if not in_safe_space(dest):
                risk.ask(f"writes outside your home folder ({dest})")
            return
        if dest.is_dir():
            for s in srcs:
                risk.write_path(dest / s.name)
        else:
            risk.write_path(dest)
    return run


def _sp_ln(args, cwd, risk, depth):
    if any(a.startswith("-") and ("f" in a or "F" in a) for a in args):
        risk.ask("ln -f replaces an existing file", "delete")


def _sp_tee(args, cwd, risk, depth):
    append = any(a in ("-a", "--append") for a in args)
    for p in _paths(args):
        risk.write_path(resolve(p, cwd), overwrite_ok=append)


def _sp_chmod(args, cwd, risk, depth):
    if any(a.startswith("-") and "R" in a for a in args):
        risk.ask("chmod -R changes permissions of many files")
    for p in _paths(args)[1:]:
        q = resolve(p, cwd)
        if not in_safe_space(q) or protected(q):
            risk.ask(f"chmod on {q} (outside your space or protected)")


def _sp_find(args, cwd, risk, depth):
    for bad in ("-delete", "-exec", "-execdir", "-ok", "-okdir"):
        if bad in args:
            risk.ask(f"find {bad} runs commands on or deletes the files it finds", "delete" if bad == "-delete" else "step")


def _sp_sed(args, cwd, risk, depth):
    if any(a == "-i" or a.startswith(("-i", "--in-place")) or (a.startswith("-") and "i" in a and not a.startswith("--"))
           for a in args):  # fmt: skip
        risk.ask("sed -i edits a file in place (overwrites it)", "delete")


def _sp_tar(args, cwd, risk, depth):
    flags = "".join(a.lstrip("-") for a in args[:1]) + " ".join(a for a in args if a.startswith("-"))
    if ("x" in flags or "--extract" in args) and "k" not in flags and "--keep-old-files" not in args:
        risk.ask("tar extract can overwrite existing files")


def _sp_unzip(args, cwd, risk, depth):
    if "-o" in args:
        risk.ask("unzip -o overwrites existing files")


def _sp_pkg(args, cwd, risk, depth):
    if any(a in ("uninstall", "remove", "rm", "cleanup", "untap", "autoremove", "prune") for a in args):
        risk.ask("removes installed software", "delete")


def _sp_xargs(args, cwd, risk, depth):
    i = 0
    while i < len(args) and args[i].startswith("-"):
        i += 2 if args[i] in ("-I", "-n", "-P", "-L", "-s", "-d", "-E") else 1
    sub = args[i:] or ["echo"]
    _simple(sub, cwd, risk, depth + 1)


def _sp_open(args, cwd, risk, depth):
    if risk.lock_check is not None:
        for a in args:
            if not a.startswith("-"):
                why = risk.lock_check(a)
                if why:
                    risk.no(why)


_SPECIAL: dict[str, Callable[[list[str], Path, Risk, int], None]] = {
    "defaults": _sp_defaults, "git": _sp_git, "curl": _sp_net, "wget": lambda a, c, r, d: _sp_net(a, c, r, d, True),
    "mv": _sp_mvcp("mv"), "cp": _sp_mvcp("cp"), "ln": _sp_ln, "tee": _sp_tee, "chmod": _sp_chmod, "find": _sp_find,
    "sed": _sp_sed, "gsed": _sp_sed, "tar": _sp_tar, "bsdtar": _sp_tar, "unzip": _sp_unzip, "brew": _sp_pkg,
    "pip": _sp_pkg, "pip3": _sp_pkg, "npm": _sp_pkg, "xargs": _sp_xargs, "open": _sp_open,
}  # fmt: skip


# --- the tools --------------------------------------------------------------------------------------------------


def _cap(text: str, n: int) -> str:
    if len(text) <= n:
        return text
    half = n // 2
    return text[:half] + f"\n...[{len(text) - n} characters cut]...\n" + text[-half:]


def _plain_target(t: str | None) -> str | None:
    if not t:
        return None
    t = t.strip().strip("'\"")
    return t if len(t) <= 40 else t[:39] + "…"


class LocalTools:
    """Handlers for the local tools. `confirm(args) -> outcome` is the PermissionGate card (confirm_via_gate);
    `lock_gate` is the screen controller's LockGate (or one built from the LockFlow); `speak` says the question."""

    def __init__(self, *, lock_gate: Any = None, confirm: Callable[[dict[str, Any]], str] | None = None,
                 speak: Callable[[str], Any] | None = None, default_cwd: Path | None = None) -> None:  # fmt: skip
        self.lock_gate = lock_gate
        self.confirm = confirm
        self.speak = speak
        self.default_cwd = Path(default_cwd or HOME)
        self._lock = threading.Lock()
        # AMA-62: files this session's local tools created or last wrote: path -> (mtime_ns, size, sha256 | None)
        self._own: dict[str, tuple[int, int, str | None]] = {}
        # AMA-62 follow-up: programs built by run_shell: output path -> None (clean own build) or why it asks
        self._builds: dict[str, str | None] = {}
        # BRIEF-A: persistent task record (core/task_record.TaskRecordStore, set by the dialogue service), cards in
        # the user's spoken language, and known-path Trash deletes confirmed once per target (path -> monotonic)
        self.records: Any = None
        self.utterance_language = True
        self._trash_ok: dict[str, float] = {}
        self.trash_confirm_ttl_s = 600.0

    # --- own-write tracking (overwriting our own fresh file never asks) ---------------------------------------
    @staticmethod
    def _fingerprint(p: Path) -> tuple[int, int, str | None] | None:
        try:
            st = p.stat()
            digest = hashlib.sha256(p.read_bytes()).hexdigest() if st.st_size <= OWN_HASH_CAP else None
            return st.st_mtime_ns, st.st_size, digest
        except OSError:
            return None

    def _note_written(self, paths: list[Path]) -> None:
        for p in paths:
            fp = self._fingerprint(p) if p.is_file() else None
            with self._lock:
                self._own.pop(str(p), None)  # re-inserted last: newest first in recent_files
                if fp is not None:
                    self._own[str(p)] = fp
                while len(self._own) > 500:
                    self._own.pop(next(iter(self._own)))

    def _note_builds(self, builds: dict[Path, str | None]) -> None:
        for out, why in builds.items():
            with self._lock:
                if out.is_file() and str(out) in self._own:
                    self._builds[str(out)] = why
                else:
                    self._builds.pop(str(out), None)
                while len(self._builds) > 200:
                    self._builds.pop(next(iter(self._builds)))

    def is_own(self, p: Path) -> bool:
        """Created or last written by these tools this session, and unchanged since (else someone else wrote it)."""
        with self._lock:
            rec = self._own.get(str(p))
        if rec is None:
            return False
        try:
            st = p.stat()
        except OSError:
            return False
        if (st.st_mtime_ns, st.st_size) == rec[:2]:
            return True
        fp = self._fingerprint(p) if rec[2] is not None and st.st_size == rec[1] else None
        with self._lock:
            if fp is not None and fp[2] == rec[2]:
                self._own[str(p)] = fp  # touched, same content
                return True
            self._own.pop(str(p), None)  # changed by someone else: ask from now on
        return False

    def recent_files(self, n: int = 4) -> list[str]:
        """AMA-62 follow-up: files these tools created or last wrote this session, newest first (that still exist)."""
        with self._lock:
            keys = [k for k in list(self._own)[::-1] if k not in self._builds]  # sources, not compiler outputs
        return [k for k in keys if os.path.isfile(k)][:n]

    def built(self, p: Path) -> str | None:
        """AMA-62 follow-up: None when run_shell built `p` from clean sources of our own and `p` is unchanged since."""
        with self._lock:
            known = str(p) in self._builds
            why = self._builds.get(str(p))
        if not known:
            return "its actions cannot be checked"
        if not self.is_own(p):
            return "it changed since it was built"
        return why

    # --- shared checks ----------------------------------------------------------------------------------------
    def _locked(self) -> bool:
        try:
            return self.lock_gate is not None and self.lock_gate.mode() is not None
        except Exception:  # noqa: BLE001 - a broken lock reader fails closed
            return True

    def _risk(self) -> Risk:
        locked = self._locked()
        check = None
        if locked and self.lock_gate is not None:
            def check(text: str) -> str | None:
                try:
                    return self.lock_gate.check_task(text)
                except Exception:  # noqa: BLE001 - fail closed
                    return "the study lock could not be checked"
        risk = Risk(check, locked, own=self.is_own)
        risk.built = self.built
        return risk

    def _cwd(self, cwd: str | None) -> Path:
        p = resolve(cwd, self.default_cwd) if cwd else self.default_cwd
        return p

    def _gate(self, risk: Risk, detail: str) -> dict[str, Any] | None:
        """None = go ahead; else the refusal / cancel result for the model."""
        if risk.refuse:
            return {"ok": False, "refused": True, "reason": "; ".join(risk.refuse)[:300],
                    "note": "Blocked by the study lock rules. Do not retry or work around it."}  # fmt: skip
        if not risk.confirm:
            return None
        reason = "; ".join(risk.confirm)[:300]
        if self.confirm is None:
            return {"ok": False, "cancelled": True, "reason": f"needs confirmation ({reason}) but no confirm card"}
        try:
            from core import screen_confirm as sc

            plain = sc.Plain(risk.kind if risk.kind in ("delete", "send") else "step", _plain_target(risk.target))
            voice, subtitle = sc.current_langs()
            if self.utterance_language:  # BRIEF-A 1.4: the language the user spoke
                voice = subtitle = sc.utterance_lang(sc.last_utterance(), default=subtitle)
            card = sc.card_text(plain, subtitle)
            if self.speak is not None:
                try:
                    self.speak(sc.spoken_line(plain, voice, subtitle))
                except Exception:  # noqa: BLE001 - the card still shows
                    pass
        except Exception:  # noqa: BLE001
            card, subtitle = "Go ahead with this step?", "en"
        try:
            outcome = self.confirm({"action": card[:200], "reason": reason, "text": redact_secrets(detail)[:300],
                                    "kind": "local", "lang": subtitle})  # fmt: skip
        except Exception:  # noqa: BLE001
            outcome = "error"
        if outcome == "confirm":
            return None
        return {"ok": False, "cancelled": True, "confirm": outcome, "reason": reason,
                "note": "The user did not confirm. Nothing was run. Say so; do not retry."}  # fmt: skip

    # --- run_shell ----------------------------------------------------------------------------------------------
    def run_shell(self, args: dict[str, Any]) -> dict[str, Any]:
        cmd = str(args.get("command") or "")
        cwd = self._cwd(args.get("cwd"))
        timeout = int(args.get("timeout_s") or DEFAULT_TIMEOUT_S)
        timeout = max(1, min(MAX_TIMEOUT_S, timeout))
        risk = self._risk()
        if not cwd.is_dir():
            return {"ok": False, "error": f"cwd does not exist: {cwd}"}
        if protected(cwd):
            risk.ask(f"runs inside a protected folder ({cwd})")
        shell_risk(cmd, cwd, risk)
        stop = self._gate(risk, cmd)
        if stop is not None:
            return stop
        t0 = time.monotonic()
        try:
            proc = subprocess.run(["/bin/zsh", "-f", "-c", cmd], cwd=str(cwd), env=child_env(), capture_output=True,
                                  text=True, errors="replace", timeout=timeout, stdin=subprocess.DEVNULL)  # fmt: skip
            out, err, code, timed_out = proc.stdout, proc.stderr, proc.returncode, False
        except subprocess.TimeoutExpired as exc:
            out = exc.stdout.decode("utf-8", "replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
            err = exc.stderr.decode("utf-8", "replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "")
            code, timed_out = None, True
        except OSError as exc:
            return {"ok": False, "error": type(exc).__name__}
        finally:
            self._note_written(risk.writes)
            self._note_builds(risk.builds)
        return {"ok": code == 0, "exit_code": code, "timed_out": timed_out, "cwd": str(cwd),
                "seconds": round(time.monotonic() - t0, 2),
                "stdout": _cap(redact_secrets(out), OUTPUT_CAP), "stderr": _cap(redact_secrets(err), OUTPUT_CAP // 2)}  # fmt: skip

    # --- files --------------------------------------------------------------------------------------------------
    def read_file(self, args: dict[str, Any]) -> dict[str, Any]:
        p = resolve(str(args.get("path") or ""), self.default_cwd)
        risk = self._risk()
        risk.read_path(p)
        risk.text(str(p))
        stop = self._gate(risk, f"read {p}")
        if stop is not None:
            return stop
        if not p.is_file():
            return {"ok": False, "error": f"no such file: {p}"}
        try:
            raw = p.read_bytes()[: READ_CAP * 4]
        except OSError as exc:
            return {"ok": False, "error": type(exc).__name__}
        if b"\x00" in raw[:4096]:
            return {"ok": False, "error": "binary file", "bytes": p.stat().st_size}
        text = raw.decode("utf-8", "replace")
        return {"ok": True, "path": str(p), "content": _cap(redact_secrets(text), READ_CAP),
                "truncated": len(text) > READ_CAP}  # fmt: skip

    def write_file(self, args: dict[str, Any]) -> dict[str, Any]:
        p = resolve(str(args.get("path") or ""), self.default_cwd)
        content = str(args.get("content") or "")
        append = bool(args.get("append"))
        risk = self._risk()
        risk.write_path(p, overwrite_ok=append)
        risk.text(str(p))
        risk.text(content)  # during a lock: no file that names / opens a blocked app or site
        stop = self._gate(risk, f"{'append to' if append else 'write'} {p}")
        if stop is not None:
            return stop
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            with p.open("a" if append else "w", encoding="utf-8") as f:
                f.write(content)
        except OSError as exc:
            return {"ok": False, "error": f"{type(exc).__name__}: {exc.strerror or ''}"}
        finally:
            self._note_written(risk.writes)
        return {"ok": True, "path": str(p), "bytes": len(content.encode("utf-8")), "appended": append}

    def list_dir(self, args: dict[str, Any]) -> dict[str, Any]:
        p = resolve(str(args.get("path") or "."), self.default_cwd)
        risk = self._risk()
        risk.read_path(p)
        stop = self._gate(risk, f"list {p}")
        if stop is not None:
            return stop
        if not p.is_dir():
            return {"ok": False, "error": f"no such folder: {p}"}
        show_hidden = bool(args.get("hidden"))
        rows = []
        try:
            for e in sorted(p.iterdir(), key=lambda x: x.name.lower()):
                if not show_hidden and e.name.startswith("."):
                    continue
                try:
                    st = e.stat()
                    rows.append({"name": e.name + ("/" if e.is_dir() else ""), "bytes": None if e.is_dir() else st.st_size})
                except OSError:
                    rows.append({"name": e.name, "bytes": None})
                if len(rows) >= 200:
                    break
        except OSError as exc:
            return {"ok": False, "error": type(exc).__name__}
        return {"ok": True, "path": str(p), "entries": rows, "truncated": len(rows) >= 200}

    def download_file(self, args: dict[str, Any]) -> dict[str, Any]:
        url = str(args.get("url") or "").strip()
        parts = urllib.parse.urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            return {"ok": False, "error": "url must be http(s)"}
        folder = resolve(str(args.get("folder") or "~/Downloads"), self.default_cwd)
        name = os.path.basename(str(args.get("filename") or "") or urllib.parse.unquote(parts.path)) or "download"
        name = re.sub(r"[/\x00]", "_", name)[:120]
        risk = self._risk()
        risk.text(url)
        dest = folder / name
        n = 1
        while dest.exists():  # never overwrite: "file (1).ext"
            stem, dot, ext = name.partition(".") if "." in name else (name, "", "")
            dest = folder / f"{stem} ({n}){dot}{ext}"
            n += 1
        risk.write_path(dest)
        stop = self._gate(risk, f"download {url} to {dest}")
        if stop is not None:
            return stop
        t0 = time.monotonic()
        tmp = dest.with_name(dest.name + ".part")
        try:
            folder.mkdir(parents=True, exist_ok=True)
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Macintosh) local-tools"})
            size = 0
            with urllib.request.urlopen(req, timeout=30) as resp, tmp.open("wb") as f:  # noqa: S310 - http(s) only
                final = resp.geturl()
                check = self._risk().lock_check  # a redirect to a blocked site is refused too
                why = check(final) if check is not None else None
                if why:
                    raise PermissionError(why)
                while True:
                    chunk = resp.read(1 << 16)
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > DOWNLOAD_CAP:
                        raise ValueError(f"larger than {DOWNLOAD_CAP // (1024 * 1024)} MB")
                    f.write(chunk)
            tmp.rename(dest)
            self._note_written([dest])
        except Exception as exc:  # noqa: BLE001
            try:
                tmp.unlink()
            except OSError:
                pass
            return {"ok": False, "error": redact_secrets(f"{type(exc).__name__}: {exc}")[:300]}
        return {"ok": True, "path": str(dest), "bytes": size, "seconds": round(time.monotonic() - t0, 2)}

    # --- BRIEF-A 2.4: known-path delete = move to the Trash by command ------------------------------------------
    def trash_path(self, args: dict[str, Any]) -> dict[str, Any]:
        from core.task_record import move_to_trash

        p = resolve(str(args.get("path") or ""), self.default_cwd)
        if not p.exists():
            return {"ok": False, "error": f"no such file or folder: {p}",
                    "note": "Check the path (list_dir) or ask the user; do not guess other places."}  # fmt: skip
        risk = self._risk()
        risk.text(str(p))
        key = str(p)
        fresh = time.monotonic() - self._trash_ok.get(key, -1e9) <= self.trash_confirm_ttl_s
        if not fresh:  # one card per target (the same path again in this job does not ask again)
            risk.ask(f"moves {p} to the Trash", kind="delete", target=p.name)
        stop = self._gate(risk, f"move to Trash: {p}")
        if stop is not None:
            return stop
        self._trash_ok[key] = time.monotonic()
        out = move_to_trash(p)
        if out.get("ok") and self.records is not None:
            try:
                self.records.forget(str(p.resolve()) if p.exists() else os.path.realpath(str(p)))
            except Exception:  # noqa: BLE001 - the record is a hint only
                pass
        return out


# --- registration -------------------------------------------------------------------------------------------------

_STR = {"type": "string"}


def register_local_tools(reg: Any, tools: LocalTools) -> None:
    from core.tools.registry import Tier

    # Tier READ_ONLY at the registry level: each handler decides per call, in code, whether this exact command or
    # path needs the confirm card (same card as screen control's risky steps) or is refused by the lock.
    reg.register("run_shell", tier=Tier.READ_ONLY, handler=tools.run_shell,
                 description="Run a zsh command on this Mac as the user (files, folders, code, scripts, system info). "
                             "No screen needed. Returns exit code, stdout, stderr.",
                 schema={"type": "object", "additionalProperties": False, "required": ["command"],
                         "properties": {"command": {"type": "string", "minLength": 1, "maxLength": 8000},
                                        "cwd": {"type": "string", "maxLength": 500,
                                                "description": "working folder (default: home)"},
                                        "timeout_s": {"type": "integer", "minimum": 1, "maximum": MAX_TIMEOUT_S}}})  # fmt: skip
    reg.register("read_file", tier=Tier.READ_ONLY, handler=tools.read_file,
                 description="Read a text file on this Mac.",
                 schema={"type": "object", "additionalProperties": False, "required": ["path"],
                         "properties": {"path": {"type": "string", "minLength": 1, "maxLength": 500}}})  # fmt: skip
    reg.register("write_file", tier=Tier.READ_ONLY, handler=tools.write_file,
                 description="Create a text file (code, notes, data) on this Mac; parent folders are created. "
                             "Overwriting an existing file asks the user first.",
                 schema={"type": "object", "additionalProperties": False, "required": ["path", "content"],
                         "properties": {"path": {"type": "string", "minLength": 1, "maxLength": 500},
                                        "content": {"type": "string", "maxLength": WRITE_CAP},
                                        "append": {"type": "boolean"}}})  # fmt: skip
    reg.register("list_dir", tier=Tier.READ_ONLY, handler=tools.list_dir,
                 description="List the files and folders in a folder on this Mac.",
                 schema={"type": "object", "additionalProperties": False, "required": ["path"],
                         "properties": {"path": {"type": "string", "minLength": 1, "maxLength": 500},
                                        "hidden": {"type": "boolean"}}})  # fmt: skip
    reg.register("trash_path", tier=Tier.READ_ONLY, handler=tools.trash_path,
                 description="Delete a file or folder whose path is known (from the earlier local job's verified "
                             "paths or the user) by moving it to the Trash. Asks the user once. Use this instead of "
                             "rm or clicking in Finder.",
                 schema={"type": "object", "additionalProperties": False, "required": ["path"],
                         "properties": {"path": {"type": "string", "minLength": 1, "maxLength": 500}}})  # fmt: skip
    reg.register("download_file", tier=Tier.READ_ONLY, handler=tools.download_file,
                 description="Download a file from an http(s) URL into a folder (default ~/Downloads); never "
                             "overwrites.",
                 schema={"type": "object", "additionalProperties": False, "required": ["url"],
                         "properties": {"url": {"type": "string", "minLength": 8, "maxLength": 2000},
                                        "folder": {"type": "string", "maxLength": 500},
                                        "filename": {"type": "string", "maxLength": 120}}})  # fmt: skip


# --- per-turn log (latency, tokens, tools) --------------------------------------------------------------------------


class LocalTurnLog:
    """One JSON line per dialogue turn that ran a local tool: data/audit/local_tools.jsonl. Tokens are summed over
    the turn's model calls (TurnResult.usage). Screen rounds are 0 by construction (no screenshot on this path);
    screen turns are counted from actions.jsonl (source "screen": screen_step / screen_usage lines)."""

    def __init__(self, path: str | Path, clock: Any = None) -> None:
        self.path = Path(path)
        self.clock = clock
        self._lock = threading.Lock()

    def __call__(self, text: str, res: Any, meta: dict[str, Any]) -> None:
        names = [r.call.name for r in getattr(res, "tool_results", [])]
        if not any(n in LOCAL_TOOL_NAMES for n in names):
            return
        latency = None
        try:
            if res.started_at is not None and self.clock is not None:
                latency = round((self.clock.now() - res.started_at).total_seconds(), 3)
        except Exception:  # noqa: BLE001
            latency = None
        usage = dict(getattr(res, "usage", None) or {})
        row = {"ts": (self.clock.now().isoformat() if self.clock is not None else time.time()),
               "turn_id": res.turn_id, "status": res.status, "latency_s": latency,
               "model_calls": res.model_calls, "tool_rounds": res.tool_rounds,
               "prompt_tokens": usage.get("prompt_tokens", 0), "completion_tokens": usage.get("completion_tokens", 0),
               "total_tokens": usage.get("total_tokens", 0), "screen_rounds": 0, "screenshots": 0,
               "tools": [{"name": r.call.name, "status": r.status} for r in res.tool_results],
               "request": redact_secrets(str(text))[:200]}  # fmt: skip
        try:
            with self._lock:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(row, ensure_ascii=True) + "\n")
        except OSError:
            pass
