"""Terminal tools — let the model open a real shell on the Ubuntu host.

Two ways in:

  * run_command      one-shot. Run a line, wait for it, get the output back.
  * terminal_*       a persistent bash session, which keeps its working
                     directory, its environment and whatever program is still
                     running in it between calls. terminal_run opens it on
                     first use; terminal_read and terminal_send_keys follow
                     and answer what runs in it. With tmux installed each
                     session is a tmux session (tmux.py): it outlives the
                     server and the user can attach to watch it. The same two
                     tools also read and type into the user's own tmux
                     sessions (a Claude Code session they started), though
                     terminal_run never runs commands in those. Without tmux
                     a session is a bash on a pty owned by this process.

Every command taken by either route goes through check_command() first, and
what that lets through is set by the ACCESS_LEVEL constant below.

What the levels are and are not. They are pattern checks on a command line,
meant to stop the model doing something careless — deleting a system directory
because it misread a path, rebooting the box to "fix" a service. Pattern checks
on a shell command can always be worked around by anything actively trying to:
a variable, base64, a script file, an interpreter. So this is a guard rail, not
a sandbox, and not a security boundary. The boundary has to come from the OS:
run the agent as an unprivileged user with no sudo rights, ideally in a
container, with nothing mounted that it has no business reaching. ACCESS_LEVEL
is the seatbelt, not the roll cage.
"""

import atexit
import enum
import functools
import os
import re
import shlex
import shutil
import signal
import subprocess
import threading
import time
import uuid
from pathlib import Path

from .. import approvals
from . import tmux
from .workspace_tool import PROJECT_ROOT, WORKSPACE_ROOT


class AccessLevel(enum.IntEnum):
    """How much of the host the model is allowed to touch.

    RESTRICTED    An allowlist of read-only commands, run without a shell, with
                  the working directory confined to the workspace. No pipes, no
                  redirection, no chaining — look, don't touch.
    MEDIUM        A full shell and the run of the filesystem, minus anything
                  that administers the box: no sudo, no package installs, no
                  service/user/firewall/mount changes, no writing into system
                  directories, no containers, no `curl | sh`.
    UNRESTRICTED  Everything except the handful of commands in _CRITICAL_RULES,
                  which are refused at every level because there is no coming
                  back from them (wiping /, formatting a disk, powering off).
    """

    RESTRICTED = 0
    MEDIUM = 1
    UNRESTRICTED = 2


# ---------------------------------------------------------------------------
# The dial. Change this line to change what the agent may run.
# AMADEUS_TERMINAL_ACCESS in .env ("restricted", "medium", "unrestricted")
# overrides it at deploy time, so the container can be handed a wider level
# than a laptop checkout without editing the source.
# ---------------------------------------------------------------------------
ACCESS_LEVEL = AccessLevel.UNRESTRICTED

_OVERRIDE = (os.getenv("AMADEUS_TERMINAL_ACCESS") or "").strip().upper()
if _OVERRIDE in AccessLevel.__members__:
    ACCESS_LEVEL = AccessLevel[_OVERRIDE]


# How long a command may run before it is killed, and how long it may run if
# the model asks for longer. Work that needs more than this belongs in a
# session, where a slow command keeps running after terminal_run() returns.
DEFAULT_TIMEOUT = 30
MAX_TIMEOUT = {
    AccessLevel.RESTRICTED: 60,
    AccessLevel.MEDIUM: 300,
    AccessLevel.UNRESTRICTED: 900,
}

# Output goes straight back into the context window, so a command that prints a
# megabyte gets its middle cut out rather than the conversation.
MAX_OUTPUT_CHARS = 20_000

# Sessions are cheap but they are real processes; this stops a confused model
# from opening one per turn forever.
MAX_SESSIONS = 4

_POSIX = os.name == "posix"
SHELL = "/bin/bash" if _POSIX else (shutil.which("bash") or "")

try:  # pty/termios are POSIX-only — the module still has to import on Windows.
    import fcntl
    import pty
    import termios

    _PTY_AVAILABLE = True
except ImportError:  # pragma: no cover - Windows dev checkouts
    _PTY_AVAILABLE = False


# ---------------------------------------------------------------------------
# Policy
# ---------------------------------------------------------------------------

# Commands RESTRICTED may run. Every one of them reads something and writes
# nothing. Deliberately absent: sed, awk, perl, python and the other
# interpreters, because each is a way to write files and spawn processes while
# looking like a text filter.
RESTRICTED_COMMANDS = frozenset(
    {
        # files and directories
        "ls", "cat", "head", "tail", "wc", "stat", "file", "find", "tree",
        "basename", "dirname", "readlink", "realpath", "diff", "cmp",
        "md5sum", "sha256sum", "du", "df", "pwd",
        # text
        "grep", "egrep", "fgrep", "rg", "sort", "uniq", "cut", "tr", "echo",
        "printf",
        # host and processes
        "uname", "hostname", "whoami", "id", "groups", "date", "uptime",
        "free", "nproc", "lscpu", "lsblk", "vmstat", "iostat", "who", "w",
        "ps", "pgrep", "env", "printenv", "which", "type", "sensors",
        "nvidia-smi",
        # network, read-only
        "ss", "netstat", "ping", "dig", "host", "nslookup",
        # tooling, read-only subcommands only (see RESTRICTED_SUBCOMMANDS)
        "git", "systemctl", "journalctl",
    }
)

# For commands whose safety depends on the verb that follows them.
RESTRICTED_SUBCOMMANDS = {
    "git": frozenset(
        {"status", "log", "diff", "show", "branch", "remote", "describe",
         "blame", "ls-files", "rev-parse", "shortlog", "tag"}
    ),
    "systemctl": frozenset(
        {"status", "list-units", "list-unit-files", "list-timers", "is-active",
         "is-enabled", "is-failed", "show", "cat"}
    ),
}

# The tokens shlex hands back for shell syntax. Harmless when the command is
# exec'd as an argv — which is what RESTRICTED does — but a command containing
# them would quietly not mean what the model thought, so they are refused.
_SHELL_OPERATORS = frozenset({"|", "||", "&&", ";", "&", ">", ">>", "<", "<<"})
_SUBSTITUTION = re.compile(r"\$\(|`|<\(|\$\{")

# The path prefixes that make up the operating system itself.
_SYSTEM_DIRS = r"(?:etc|boot|usr|bin|sbin|lib|lib64|var/lib|var/log)"

# Paths that nothing should ever be recursively deleted from.
# A trailing slash or a quote around it changes nothing about what is deleted
# ("rm -rf /usr/" used to get through where "rm -rf /usr" was refused).
_ROOTISH = (
    r"""["']?(?:/|/\*|/(?:etc|bin|sbin|usr|lib|lib64|boot|dev|proc|sys|var|home|root"""
    r"""|srv|opt)/?(?:\*)?)["']?"""
)
# The home directory however it is written: ~, $HOME, ${HOME}, /home/<user>.
_HOMEISH = (
    r"""["']?(?:~|\$HOME|\$\{HOME\}|/home/[^/\s"';|&]+)/?(?:\*)?["']?"""
)
# The rest of an rm's arguments, up to the end of that command.
_RM_ARGS = r"[^;|&\n]*"
# Where one argument ends.
_ARG_END = r"(?=\s|$|[;|&)])"

# Where a command name can start: the beginning of the line, or after something
# that ends the previous one. Without this, every rule below matches its own
# name inside an argument too — `grep -r 'mount' notes` is not a mount, and
# `echo "rm -rf /"` does not delete anything. It errs the other way instead: a
# `;` or `|` inside a quoted string reads as a command boundary, so a command
# with one of these words quoted after it can still be refused. Wrong-but-safe,
# and rare enough to be worth the trade.
_CMD_START = (
    r"(?:^|[;|&(`{]\s*|\bsudo\s+|\bxargs\s+(?:-\S+\s+)*|\btime\s+"
    # A command handed to a shell as a string: bash -c 'rm -rf ~'.
    r"""|\b(?:ba|z|da|k)?sh\s+(?:-\S+\s+)*-c\s+["']\s*)"""
)


def _rule(pattern: str, reason: str) -> tuple[re.Pattern, str]:
    return re.compile(pattern), reason


# Refused at every level, UNRESTRICTED included. The common thread is that
# there is no undo and nobody to ask afterwards.
_CRITICAL_RULES = [
    # Recursive (-r, -R, -fr, --recursive) with a system directory among
    # its arguments, wherever it sits: "rm -rf ./build /usr/" too.
    _rule(
        rf"{_CMD_START}rm\b(?={_RM_ARGS}\s(?:-[a-zA-Z]*[rR]|--recursive\b)){_RM_ARGS}\s{_ROOTISH}{_ARG_END}",
        "recursively deletes a system directory",
    ),
    _rule(
        rf"{_CMD_START}rm\b{_RM_ARGS}\s{_HOMEISH}{_ARG_END}",
        "deletes the home directory",
    ),
    _rule(
        rf"{_CMD_START}rm\b[^\n]*{re.escape(str(PROJECT_ROOT))}",
        "deletes Amadeus's own installation",
    ),
    _rule(r":\s*\(\s*\)\s*\{[^}]*\|[^}]*&[^}]*\}\s*;?\s*:", "is a fork bomb"),
    _rule(rf"{_CMD_START}mkfs(?:\.\w+)?\b", "formats a filesystem"),
    _rule(
        rf"{_CMD_START}(?:wipefs|shred)\b[^\n]*\s/dev/", "destroys a block device"
    ),
    _rule(
        rf"{_CMD_START}dd\b[^\n]*\bof=\s*/dev/(?:sd|nvme|vd|hd|mmcblk|disk)",
        "writes straight to a disk device",
    ),
    _rule(r">\s*/dev/(?:sd|nvme|vd|hd|mmcblk)", "writes straight to a disk device"),
    _rule(rf"{_CMD_START}(?:fdisk|sfdisk|sgdisk|parted)\b", "repartitions a disk"),
    _rule(
        rf"{_CMD_START}(?:shutdown|reboot|poweroff|halt)\b",
        "powers off or reboots the host",
    ),
    _rule(
        rf"{_CMD_START}systemctl\s+(?:--?\S+\s+)*"
        r"(?:poweroff|reboot|halt|suspend|hibernate|kexec)\b",
        "powers off or reboots the host",
    ),
    _rule(rf"{_CMD_START}init\s+[06]\b", "changes the runlevel (halt or reboot)"),
    _rule(
        rf"{_CMD_START}ch(?:mod|own)\b(?:\s+-\S+)*\s+-\S*R\S*[^\n]*\s{_ROOTISH}(?:\s|$)",
        "recursively rewrites ownership or permissions of a system directory",
    ),
    _rule(
        rf"{_CMD_START}kill(?:all)?\s+(?:-\S+\s+)*(?:-1\s|1\s|1$)", "kills PID 1"
    ),
]

# Refused at MEDIUM, and so also at RESTRICTED. The common thread is
# administering the machine rather than working on it.
_MEDIUM_RULES = [
    _rule(
        r"(?:^|[;|&(`{]\s*)(?:sudo|doas|pkexec)\b",
        "escalates privileges (sudo/doas/pkexec)",
    ),
    _rule(r"(?:^|[;|&(`{]\s*)su(?:\s|$)", "switches user"),
    _rule(
        rf"{_CMD_START}(?:apt|apt-get|aptitude|dpkg|snap|yum|dnf|pacman|zypper)\s+"
        r"(?:-\S+\s+)*(?:install|remove|purge|upgrade|dist-upgrade|autoremove)",
        "installs or removes system packages",
    ),
    _rule(
        rf"{_CMD_START}systemctl\s+(?:--?\S+\s+)*"
        r"(?:start|stop|restart|reload|enable|disable|mask|unmask|edit|set-property)\b",
        "changes system services",
    ),
    _rule(
        rf"{_CMD_START}service\s+\S+\s+(?:start|stop|restart|reload)\b",
        "changes system services",
    ),
    _rule(
        rf"{_CMD_START}(?:useradd|userdel|usermod|groupadd|groupdel|gpasswd|passwd"
        r"|chpasswd|visudo|adduser|deluser)\b",
        "manages user accounts",
    ),
    _rule(
        rf"{_CMD_START}(?:iptables|ip6tables|nft|ufw|firewall-cmd)\b",
        "changes the firewall",
    ),
    _rule(
        rf"{_CMD_START}(?:mount|umount|swapon|swapoff)\b",
        "mounts or unmounts filesystems",
    ),
    _rule(
        rf"{_CMD_START}(?:docker|podman|kubectl|lxc)\b",
        "controls containers, which on this host is equivalent to root",
    ),
    _rule(
        rf"{_CMD_START}(?:curl|wget)\b[^\n|]*\|\s*(?:sudo\s+)?(?:ba|z|k|da|fi)?sh\b",
        "pipes a download straight into a shell",
    ),
    _rule(r"/dev/tcp/", "opens a raw socket from the shell (a reverse shell)"),
    _rule(
        rf"{_CMD_START}(?:nc|ncat|netcat)\b[^\n]*\s-\S*[ec]\b",
        "opens a reverse shell",
    ),
    _rule(
        rf"(?:{_CMD_START}tee\b[^\n]*|>>?)\s*/{_SYSTEM_DIRS}/",
        "writes into a system directory",
    ),
    _rule(
        rf"{_CMD_START}(?:rm|mv|cp|truncate|install|ln)\b[^\n]*\s/{_SYSTEM_DIRS}/",
        "modifies a system directory",
    ),
    _rule(rf"{_CMD_START}crontab\s+-r\b", "wipes the crontab"),
]

# Allowed at MEDIUM and UNRESTRICTED, but only once the user has approved the
# exact command (approvals.py). Often the right thing to run, always costly
# when wrong. At UNRESTRICTED the MEDIUM rules above land here too, instead of
# going through unasked. AMADEUS_CONFIRM_RISKY=0 turns the whole band off.
CONFIRM_RISKY = (os.getenv("AMADEUS_CONFIRM_RISKY") or "1").strip().lower() not in ("0", "false", "no", "off")
# Any options and arguments before the one a rule looks for.
_OPT_ARGS = r"(?:[^\n;|&]*\s)?"
_CONFIRM_RULES = [
    _rule(rf"{_CMD_START}rm\s+{_OPT_ARGS}(?:-[a-zA-Z]*[rR][a-zA-Z]*|--recursive)\b", "deletes files recursively"),
    _rule(rf"{_CMD_START}git\s+push\s+{_OPT_ARGS}(?:-f\b|--force)", "force-pushes, rewriting the remote's history"),
    _rule(rf"{_CMD_START}git\s+reset\s+{_OPT_ARGS}--hard\b", "throws away uncommitted work (git reset --hard)"),
    _rule(rf"{_CMD_START}git\s+clean\s+{_OPT_ARGS}-[a-zA-Z]*f", "deletes untracked files (git clean)"),
    _rule(rf"{_CMD_START}git\s+branch\s+{_OPT_ARGS}-D\b", "force-deletes a git branch"),
    _rule(rf"{_CMD_START}git\s+checkout\s+{_OPT_ARGS}(?:--\s+\.|\.)(?:\s|$)", "discards uncommitted changes"),
    _rule(rf"{_CMD_START}(?:pkill|killall)\b", "kills processes by name"),
    _rule(rf"{_CMD_START}kill\s+(?:-\S+\s+)*-(?:9|KILL|SIGKILL)\b", "force-kills a process"),
    _rule(rf"{_CMD_START}find\b[^\n;|&]*\s-delete\b", "deletes every file a search matches"),
    _rule(rf"{_CMD_START}find\b[^\n;|&]*-exec\s+rm\b", "deletes every file a search matches"),
    _rule(rf"{_CMD_START}ch(?:mod|own)\s+{_OPT_ARGS}-[a-zA-Z]*R", "recursively changes ownership or permissions"),
    _rule(rf"{_CMD_START}dd\b", "writes raw data with dd"),
    _rule(rf"{_CMD_START}truncate\b", "truncates a file"),
]


class TerminalError(Exception):
    """A command the policy refused, or a session that is not there. Reported to
    the model as an ordinary "Error: ..." string, like every other refusal."""


def _tool(fn):
    """Same contract as workspace_tool._tool: the model always gets a string
    back, and an unexpected failure is reported rather than unwinding into the
    tool-call loop."""

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except (TerminalError, tmux.TmuxError) as e:
            return f"Error: {e}"
        except OSError as e:
            return f"Error: {fn.__name__} failed: {e}"

    return wrapper


def _deny(command: str, rules) -> str | None:
    for pattern, reason in rules:
        if pattern.search(command):
            return reason
    return None


# The refusal text agent.py looks for to show the user an Approve / Deny card.
APPROVAL_MARK = "NEEDS_APPROVAL"


def risky_reason(command: str, level: AccessLevel | None = None) -> str | None:
    """Why `command` needs the user's OK at `level`, or None if it doesn't."""
    level = ACCESS_LEVEL if level is None else level
    if not CONFIRM_RISKY or level is AccessLevel.RESTRICTED:
        return None
    reason = _deny(command, _CONFIRM_RULES)
    if reason is None and level is AccessLevel.UNRESTRICTED:
        reason = _deny(command, _MEDIUM_RULES)
    return reason


def _require_approval_if_risky(command: str, level: AccessLevel | None = None) -> None:
    reason = risky_reason(command, level)
    # The user has said not to ask (auto mode, or "Approve all" on a card).
    if reason is None or approvals.waived() or approvals.consume(command):
        return
    if approvals.interactive.get():
        request_id = approvals.request(command, reason)
        raise TerminalError(
            f"{APPROVAL_MARK} [{request_id}]: this command {reason}, so it needs the "
            "user's OK first. They've been shown Approve / Deny buttons. Stop here "
            "and tell them in a line what it does and why. If they approve you'll "
            "be told, and the exact same command will then run."
        )
    raise TerminalError(
        f"this command {reason}, so it needs the user's approval, which can only "
        "be given while they're chatting with you. Leave it until then (mention it "
        "with send_message if it matters)."
    )


def check_command(command: str, level: AccessLevel | None = None) -> None:
    """Raise TerminalError if `command` is not allowed at `level`.

    Kept apart from the tools that call it so the policy can be tested on its
    own, and so every entry point — one-shot, session, sent keystrokes — goes
    through exactly the same check.
    """
    level = ACCESS_LEVEL if level is None else level
    command = command.strip()

    if not command:
        raise TerminalError("the command is empty.")
    if "\x00" in command:
        raise TerminalError("the command contains a null byte.")

    reason = _deny(command, _CRITICAL_RULES)
    if reason is not None:
        raise TerminalError(
            f"refused at every access level: this command {reason}. There is no "
            f"way to undo it, so it is not available to you."
        )

    if level <= AccessLevel.MEDIUM:
        reason = _deny(command, _MEDIUM_RULES)
        if reason is not None:
            raise TerminalError(
                f"refused at {level.name} access: this command {reason}. Ask "
                f"the user to run it, or to raise ACCESS_LEVEL."
            )

    if level is not AccessLevel.RESTRICTED:
        _require_approval_if_risky(command, level)
        return

    # RESTRICTED: no shell syntax, and an allowlist of read-only commands.
    try:
        tokens = shlex.split(command)
    except ValueError as e:
        raise TerminalError(f"the command could not be parsed ({e}).") from e
    if not tokens:
        raise TerminalError("the command is empty.")
    if _SHELL_OPERATORS.intersection(tokens) or _SUBSTITUTION.search(command):
        raise TerminalError(
            "RESTRICTED access runs one plain command at a time, with no pipes, "
            "redirection, chaining or command substitution. Split it up, or read "
            "the file and do the filtering yourself."
        )

    name = os.path.basename(tokens[0])
    if name not in RESTRICTED_COMMANDS:
        raise TerminalError(
            f"'{name}' is not allowed at RESTRICTED access, which permits only "
            f"read-only inspection commands: "
            f"{', '.join(sorted(RESTRICTED_COMMANDS))}."
        )

    allowed_subs = RESTRICTED_SUBCOMMANDS.get(name)
    if allowed_subs is not None:
        sub = next((t for t in tokens[1:] if not t.startswith("-")), None)
        if sub not in allowed_subs:
            raise TerminalError(
                f"at RESTRICTED access '{name}' is limited to its read-only "
                f"subcommands: {', '.join(sorted(allowed_subs))}."
            )


def describe_access() -> str:
    """One paragraph naming the current level and what it means — for the system
    prompt, so the model knows the rules before it runs into them."""
    blurbs = {
        AccessLevel.RESTRICTED: (
            "read-only inspection only: one plain command at a time, from a fixed "
            "allowlist, no shell syntax, and only inside the workspace"
        ),
        AccessLevel.MEDIUM: (
            "a full shell anywhere on the filesystem, but nothing that administers "
            "the host — no sudo, package installs, service, user, firewall or "
            "mount changes, and no writing into system directories"
        ),
        AccessLevel.UNRESTRICTED: (
            "a full shell with no restrictions beyond a short list of irreversible "
            "commands (wiping /, formatting a disk, powering off) that are refused "
            "at every level"
        ),
    }
    return (
        f"Terminal access is set to {ACCESS_LEVEL.name}: {blurbs[ACCESS_LEVEL]}. "
        f"Commands run on the Ubuntu host as the user Amadeus runs as, starting in "
        f"{WORKSPACE_ROOT}."
    )


# ---------------------------------------------------------------------------
# Running things
# ---------------------------------------------------------------------------

# Escape sequences and carriage returns a pty leaves in the stream, stripped so
# the model reads output rather than cursor movements.
_ANSI = re.compile(
    r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-Z\\-_]|\r"
)


# The end marker terminal_run appends to every command. A command that outruns
# its timeout keeps going, so its marker turns up later, in the middle of
# somebody else's terminal_read — every reader rewrites it into something the
# model can act on rather than leaving a raw uuid in the output.
_MARKER = re.compile(r"\n?__AMTH_[0-9a-f]{32}__(\d+)\n?")


def _clean(text: str) -> str:
    return _ANSI.sub("", text)


def _mark_finished(text: str) -> str:
    return _MARKER.sub(lambda m: f"\n[the command finished, exit {m.group(1)}]", text)


def _truncate(text: str) -> str:
    """Keep the head and the tail — the start says what happened, the end says
    how it ended, and the middle of a long dump is rarely the interesting part."""
    if len(text) <= MAX_OUTPUT_CHARS:
        return text
    half = MAX_OUTPUT_CHARS // 2
    cut = len(text) - MAX_OUTPUT_CHARS
    return (
        f"{text[:half]}\n\n... [{cut} characters cut from the middle] ...\n\n"
        f"{text[-half:]}"
    )


def _child_env() -> dict:
    """The environment commands run in.

    TERM=dumb and the pager settings matter more than they look: a command that
    opens a pager (git log, systemctl status, man) would otherwise sit waiting
    for a keypress that is never coming, and burn the whole timeout.
    """
    env = os.environ.copy()
    env.update(
        {
            "TERM": "dumb",
            "PAGER": "cat",
            "GIT_PAGER": "cat",
            "SYSTEMD_PAGER": "cat",
            "DEBIAN_FRONTEND": "noninteractive",
            "PYTHONUNBUFFERED": "1",
        }
    )
    return env


def _resolve_cwd(cwd: str | None) -> Path:
    """Relative paths hang off the workspace root, the same way the file tools
    treat them. RESTRICTED cannot leave it at all."""
    if not cwd:
        return WORKSPACE_ROOT
    path = Path(cwd)
    if not path.is_absolute():
        path = WORKSPACE_ROOT / path
    path = path.resolve()

    if ACCESS_LEVEL is AccessLevel.RESTRICTED and not path.is_relative_to(
        WORKSPACE_ROOT
    ):
        raise TerminalError(
            f"at RESTRICTED access commands run inside the workspace "
            f"({WORKSPACE_ROOT}); '{cwd}' is outside it."
        )
    if not path.is_dir():
        raise TerminalError(f"'{cwd}' is not a directory.")
    return path


def _clamp_timeout(timeout: int | None) -> int:
    ceiling = MAX_TIMEOUT[ACCESS_LEVEL]
    if timeout is None:
        return min(DEFAULT_TIMEOUT, ceiling)
    return max(1, min(int(timeout), ceiling))


def _require_shell() -> None:
    if not SHELL:
        raise TerminalError(
            "bash was not found on this host — these tools need a POSIX shell."
        )


def _kill_tree(proc: subprocess.Popen) -> None:
    """Kill the command and anything it started. Killing only the direct child
    leaves the other half of a pipeline running and still holding the pipe."""
    if proc.poll() is not None:
        return
    try:
        if _POSIX:
            group = os.getpgid(proc.pid)
            os.killpg(group, signal.SIGTERM)
            try:
                proc.wait(timeout=3)
                return
            except subprocess.TimeoutExpired:
                os.killpg(group, signal.SIGKILL)
        else:
            proc.kill()
    except (ProcessLookupError, PermissionError, OSError):
        pass


@_tool
def run_command(command: str, cwd: str = None, timeout: int = None) -> str:
    """Run one command, wait for it to finish, and return its output."""
    print(f"[terminal] run_command: {command!r} (cwd={cwd or '.'})")
    _require_shell()
    check_command(command)
    directory = _resolve_cwd(cwd)
    limit = _clamp_timeout(timeout)

    # RESTRICTED is allowlistable precisely because it never reaches a shell:
    # the argv is exec'd as it stands, so there is no quoting, globbing or
    # expansion to get wrong. Every other level wants a real shell.
    if ACCESS_LEVEL is AccessLevel.RESTRICTED:
        argv = shlex.split(command)
    else:
        argv = [SHELL, "-c", command]

    options = {
        "cwd": str(directory),
        "env": _child_env(),
        "stdin": subprocess.DEVNULL,  # a prompt should fail, not hang
        "stdout": subprocess.PIPE,
        "stderr": subprocess.STDOUT,  # interleaved, the way a terminal shows it
        "text": True,
        "errors": "replace",
    }
    if _POSIX:
        options["start_new_session"] = True  # gives _kill_tree a process group

    started = time.monotonic()
    try:
        proc = subprocess.Popen(argv, **options)
    except FileNotFoundError:
        return f"Error: '{argv[0]}' was not found on this host."

    timed_out = False
    try:
        output = proc.communicate(timeout=limit)[0]
    except subprocess.TimeoutExpired:
        timed_out = True
        _kill_tree(proc)
        output = proc.communicate()[0] or ""
    elapsed = time.monotonic() - started

    output = _truncate(_clean(output).strip())
    header = f"$ {command}\n[{directory}]"
    if timed_out:
        return (
            f"{header}\nKilled after {limit}s — it had not finished. Output so "
            f"far:\n{output or '(none)'}\n\nIf it needs longer, start a session "
            f"with terminal_run and a session name, where it keeps going between "
            f"calls."
        )
    return (
        f"{header}\nexit {proc.returncode} in {elapsed:.1f}s\n"
        f"{output or '(no output)'}"
    )


# ---------------------------------------------------------------------------
# Persistent sessions
# ---------------------------------------------------------------------------


class _Session:
    """A bash process on a pty, plus a thread draining it into a buffer.

    The thread is the point: with nothing reading the master end continuously, a
    command that prints more than the pty buffer holds blocks forever, and the
    session is dead with no way to tell why.
    """

    def __init__(self, name: str, cwd: Path):
        self.name = name
        self.cwd = cwd
        self.lock = threading.Lock()
        self.buffer = bytearray()

        master, slave = pty.openpty()
        # A wide, tall window (50 rows x 200 cols): bash wraps its output to the
        # terminal size, and output hard-wrapped at column 80 is miserable to
        # read back.
        try:
            fcntl.ioctl(
                slave, termios.TIOCSWINSZ, b"\x00\x32\x00\xc8\x00\x00\x00\x00"
            )
        except OSError:
            pass

        self.proc = subprocess.Popen(
            [SHELL, "-i"],
            stdin=slave,
            stdout=slave,
            stderr=slave,
            cwd=str(cwd),
            env=_child_env(),
            start_new_session=True,
            close_fds=True,
        )
        os.close(slave)
        self.master = master
        self.closed = False

        self.thread = threading.Thread(target=self._drain, daemon=True)
        self.thread.start()

    def _drain(self) -> None:
        while True:
            try:
                data = os.read(self.master, 4096)
            except OSError:  # the pty closed under us — the shell exited
                break
            if not data:
                break
            with self.lock:
                self.buffer.extend(data)

    def write(self, text: str) -> None:
        if self.closed or self.proc.poll() is not None:
            raise TerminalError(
                f"session '{self.name}' has exited. terminal_run opens a new "
                f"one."
            )
        os.write(self.master, text.encode())

    def peek(self) -> str:
        with self.lock:
            return bytes(self.buffer).decode("utf-8", errors="replace")

    def take(self) -> str:
        """Read and clear everything received so far."""
        with self.lock:
            data = bytes(self.buffer)
            self.buffer.clear()
        return data.decode("utf-8", errors="replace")

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        try:
            if self.proc.poll() is None:
                os.killpg(os.getpgid(self.proc.pid), signal.SIGKILL)
        except (ProcessLookupError, PermissionError, OSError):
            pass
        try:
            os.close(self.master)
        except OSError:
            pass


_sessions: dict[str, _Session] = {}
_sessions_lock = threading.Lock()


@atexit.register
def _close_all_sessions() -> None:
    """Don't leave shells running on the host after the agent goes away."""
    for session in list(_sessions.values()):
        session.close()
    _sessions.clear()


def _require_pty() -> None:
    _require_shell()
    if not _PTY_AVAILABLE:
        raise TerminalError(
            "terminal sessions need a POSIX pty, which this host does not have. "
            "Use run_command instead."
        )


def _get(name: str) -> _Session:
    session = _sessions.get(name)
    if session is None:
        known = ", ".join(sorted(_sessions)) or "none"
        raise TerminalError(f"there is no session named '{name}'. Open: {known}.")
    if session.proc.poll() is not None:
        raise TerminalError(
            f"session '{name}' has exited (status {session.proc.returncode}). "
            f"terminal_run 'exit' clears it, then the next terminal_run opens a new one."
        )
    return session


def _open(name: str, cwd: str | None) -> str:
    """Start a persistent bash session and leave it running."""
    print(f"[terminal] opening session '{name}' (cwd={cwd or '.'})")
    if tmux.AVAILABLE:
        return _tmux_open(name, cwd)
    _require_pty()
    if len(_sessions) >= MAX_SESSIONS:
        raise TerminalError(
            f"there are already {MAX_SESSIONS} sessions open "
            f"({', '.join(sorted(_sessions))}). terminal_run 'exit' in one first."
        )

    directory = _resolve_cwd(cwd)
    with _sessions_lock:
        dead = _sessions.pop(name, None)
        if dead is not None:
            dead.close()
        session = _Session(name, directory)
        _sessions[name] = session

    # Quiet the shell down before anything else runs in it: echo off, so the
    # command is not read back as part of its own output; no prompt string, so
    # there is nothing to parse around; no history, so a long session does not
    # rewrite .bash_history.
    session.write(
        "stty -echo 2>/dev/null; export PS1='' PS2='' PROMPT_COMMAND=''; "
        "unset HISTFILE; set +o history\n"
    )
    time.sleep(0.4)
    session.take()  # discard the login banner and the setup echo
    return f"Opened session '{name}' in {directory}."


def _close(name: str) -> str:
    print(f"[terminal] closing session '{name}'")
    if tmux.AVAILABLE:
        tmux.close_session(name)
    else:
        with _sessions_lock:
            session = _sessions.pop(name, None)
        if session is not None:
            session.close()
    return f"Closed session '{name}'."


def _is_open(name: str) -> bool:
    if tmux.AVAILABLE:
        return tmux.exists(name)
    session = _sessions.get(name)
    return session is not None and session.proc.poll() is None


def _is_users(name: str) -> bool:
    """One of the user's own tmux sessions (and not one of Amadeus's)."""
    return tmux.AVAILABLE and not tmux.exists(name) and name in tmux.user_sessions()


def _unknown(name: str) -> TerminalError:
    return TerminalError(f"there is no session named '{name}'.\n{terminal_sessions()}")


def terminal_sessions() -> str:
    """Amadeus's sessions and the user's own tmux sessions, as the model reads them."""
    if tmux.AVAILABLE:
        mine = _tmux_list()
        users = tmux.user_sessions()
        theirs = (
            "The user's own tmux sessions (terminal_read and terminal_send_keys "
            "work on them): " + ", ".join(users)
        ) if users else "The user has no tmux sessions of their own open."
        return f"Your sessions:\n{mine}\n{theirs}"
    if not _sessions:
        return "No terminal sessions are open."
    return "\n".join(
        f"{name}: {'running' if s.proc.poll() is None else 'exited'}, started in {s.cwd}"
        for name, s in sorted(_sessions.items())
    )


@_tool
def terminal_run(command: str, name: str = "main", cwd: str = None, timeout: int = None) -> str:
    """Run a command in a session, opening it first if need be, and wait for it to finish."""
    print(f"[terminal] terminal_run: {command!r} in session '{name}'")
    if command.strip() == "exit":
        if not _is_open(name):
            raise _unknown(name)
        return _close(name)
    check_command(command)
    if "\n" in command.strip():
        raise TerminalError(
            "a session takes one line at a time. Join the steps with '&&', or "
            "write a script into the workspace and run that."
        )
    opened = ""
    if not _is_open(name):
        if _is_users(name):
            raise TerminalError(
                f"'{name}' is one of the user's own tmux sessions; commands don't "
                "run there. Read it with terminal_read and type into it with "
                "terminal_send_keys, or use another name for a session of your own."
            )
        opened = _open(name, cwd) + "\n"
    if tmux.AVAILABLE:
        return opened + _tmux_run(command, name, timeout)
    _require_pty()
    session = _get(name)
    limit = _clamp_timeout(timeout)

    # A shell on a pty gives no reliable sign that a command has finished, so
    # the command prints its own end marker and exit status. The marker is a
    # fresh uuid every time, so output that happens to contain the word is never
    # mistaken for the real one.
    marker = f"__AMTH_{uuid.uuid4().hex}__"
    session.take()  # whatever is left from before is not this command's output
    session.write(f"{command}; printf '\\n{marker}%s\\n' \"$?\"\n")

    pattern = re.compile(re.escape(marker) + r"(\d+)")
    deadline = time.monotonic() + limit
    while time.monotonic() < deadline:
        pending = _clean(session.peek())
        match = pattern.search(pending)
        if match:
            session.take()
            output = _truncate(_mark_finished(pending[: match.start()]).strip())
            return f"{opened}$ {command}\nexit {match.group(1)}\n{output or '(no output)'}"
        time.sleep(0.05)

    # Still running. Unlike run_command this is not a failure — the command
    # carries on in the session, and the model can watch it or stop it.
    partial = _truncate(_mark_finished(_clean(session.peek())).strip())
    return (
        f"{opened}$ {command}\nStill running after {limit}s. Output so far:\n"
        f"{partial or '(none)'}\n\nIt is still going in session '{name}' — call "
        f"terminal_read to see more, or terminal_send_keys with key 'C-c' to stop it."
    )


def _screen(name: str, wait: float, users: bool, lines: int = 120) -> str:
    """A session's screen once it settles (up to `wait` s), as the model reads it."""
    text, settled = tmux.settled_screen(name, wait, user=users, lines=lines)
    if not users:
        tmux.skip(name)  # the output log of a redrawing program is noise; the screen is the record
    text = _truncate(text) or f"Session '{name}' shows nothing."
    if not settled and wait >= tmux.SETTLE_SECONDS:
        text += f"\n[the screen was still changing after {wait:.0f}s; if it's working, read again with a longer wait]"
    return text


@_tool
def terminal_read(name: str = "main", wait: int = 2, screen: bool = False) -> str:
    """Read what a session has printed since it was last read, or its screen:
    on request, for a full-screen program (Claude Code), and always for the
    user's own sessions."""
    print(f"[terminal] terminal_read: session '{name}' (wait={wait}s, screen={screen})")
    wait = max(0, min(int(wait or 0), MAX_READ_WAIT))
    if tmux.AVAILABLE:
        users = _is_users(name)
        if not users and not tmux.exists(name):
            raise _unknown(name)
        if screen or users or tmux.is_tui(name):
            return _screen(name, wait, users)
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline and not tmux.peek(name):
            time.sleep(0.05)
        output = _tmux_text(tmux.take(name))
        return output or f"Session '{name}' has printed nothing new."
    _require_pty()
    if name not in _sessions:
        raise _unknown(name)
    session = _get(name)
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline and not session.peek():
        time.sleep(0.05)
    output = _truncate(_mark_finished(_clean(session.take())).strip())
    return output or f"Session '{name}' has printed nothing new."


# How long terminal_read may wait: long enough for Claude Code to finish a turn.
MAX_READ_WAIT = 300

# Named keys terminal_send_keys may press. Without tmux only these few map
# onto bytes a pty understands.
KEY = re.compile(r"[A-Za-z0-9-]{1,12}")
MAX_KEYS = 8
_PTY_KEYS = {"C-c": "\x03", "C-d": "\x04", "Escape": "\x1b", "Enter": "\n", "Tab": "\t"}


@_tool
def terminal_send_keys(text: str = "", name: str = "main", enter: bool = True, key: str = "") -> str:
    """Type into a session without waiting for a command to finish — for
    answering a program sitting at a prompt, or talking to one (Claude Code)."""
    print(f"[terminal] terminal_send_keys: {text!r} key={key!r} to session '{name}' (enter={enter})")
    if not tmux.AVAILABLE:
        _require_pty()
    if ACCESS_LEVEL is AccessLevel.RESTRICTED:
        raise TerminalError(
            "sending keystrokes is not available at RESTRICTED access, which runs "
            "one complete read-only command at a time."
        )
    if not text and not key:
        raise TerminalError("give text to type or a key to press.")
    keys = key.split()
    if len(keys) > MAX_KEYS or not all(KEY.fullmatch(k) for k in keys):
        raise TerminalError(f"'{key}' is not a key name (or a few, space-separated) like C-c, Escape, Up or Tab.")
    users = False
    if tmux.AVAILABLE:
        users = _is_users(name)
        if not users and not tmux.exists(name):
            raise _unknown(name)
    else:
        if name not in _sessions:
            raise _unknown(name)
        session = _get(name)
        if any(k not in _PTY_KEYS for k in keys):
            raise TerminalError(f"without tmux only these keys work: {', '.join(_PTY_KEYS)}.")

    # The denylists still apply: if nothing is waiting for input, whatever is
    # typed here lands on the shell's command line like any other command. The
    # RESTRICTED allowlist deliberately does not, since a bare "y" answering a
    # prompt is not a command and would never pass it.
    if text:
        reason = _deny(text, _CRITICAL_RULES) or (
            _deny(text, _MEDIUM_RULES) if ACCESS_LEVEL <= AccessLevel.MEDIUM else None
        )
        if reason is not None:
            raise TerminalError(f"refused: this input {reason}.")
        _require_approval_if_risky(text)

    if tmux.AVAILABLE:
        if keys:
            tmux.send_key(name, *keys, user=users)
        if text:
            tmux.send(name, text, enter, user=users)
        if users or tmux.is_tui(name, users):
            # A full-screen program redraws rather than prints: show its screen.
            time.sleep(0.5)
            output = _screen(name, 3, users, lines=40)
        else:
            time.sleep(0.5)
            output = _tmux_text(tmux.take(name))
    else:
        session.write("".join(_PTY_KEYS[k] for k in keys) + text + ("\n" if enter and text else ""))
        time.sleep(0.5)
        output = _truncate(_mark_finished(_clean(session.take())).strip())
    return output or f"Sent to '{name}'. Nothing printed back yet."


# ---------------------------------------------------------------------------
# tmux sessions (tools/tmux.py drives tmux; the policy stays here)
# ---------------------------------------------------------------------------


def _tmux_text(raw: str) -> str:
    """A session's raw output as the model reads it: end-of-command markers
    spelled out, escapes and carriage returns gone, the middle of a long
    dump cut."""
    raw = tmux.MARK.sub(lambda m: f"\n[the command finished, exit {m.group(1)}]\n", raw)
    return _truncate(_clean(raw).strip())


def _drop_echo(text: str) -> str:
    """A tmux session echoes what was typed, as a terminal does for a person
    watching; the command's own output starts on the line after."""
    return text.split("\n", 1)[1] if "\n" in text else ""


def _tmux_open(name: str, cwd: str | None) -> str:
    tmux.check_name(name)
    watch = f"The user can watch or take over with: {tmux.attach_hint(name)}"
    if tmux.exists(name):
        return f"Session '{name}' is already open. {watch}"
    open_now = tmux.sessions()
    if len(open_now) >= MAX_SESSIONS:
        raise TerminalError(
            f"there are already {MAX_SESSIONS} sessions open "
            f"({', '.join(s['name'] for s in open_now)}). terminal_run 'exit' in one first."
        )
    directory = _resolve_cwd(cwd)
    tmux.open_session(name, directory)
    return (
        f"Opened tmux session '{name}' in {directory}. It keeps its working "
        f"directory, environment and running programs between calls, and keeps "
        f"running if the server restarts. {watch}"
    )


def _tmux_run(command: str, name: str, timeout: int | None) -> str:
    tmux.require(name)
    running = tmux.foreground(name)
    if running:
        raise TerminalError(
            f"'{running}' is still running in session '{name}', so a new command "
            f"would be typed into it. Follow it with terminal_read, answer it with "
            f"terminal_send_keys (key 'C-c' stops it), or use another session name."
        )
    limit = _clamp_timeout(timeout)
    tmux.skip(name)  # whatever is left from before is not this command's output
    tmux.send(name, command)
    program = _starts_tui(command)
    if program:
        # It never returns to the prompt: show it once it has drawn itself.
        time.sleep(1)
        return (
            f"$ {command}\nStarted {program}, running full-screen in session "
            f"'{name}'. Talk to it with terminal_send_keys; read it with "
            f"terminal_read. Its screen now:\n{_screen(name, 10, False)}"
        )
    raw, status = tmux.wait_for_mark(name, limit)
    output = _truncate(_clean(_drop_echo(raw)).strip())
    if status is not None:
        return f"$ {command}\nexit {status}\n{output or '(no output)'}"
    # Still running, and left unread so terminal_read picks up from here.
    return (
        f"$ {command}\nStill running after {limit}s. Output so far:\n"
        f"{output or '(none)'}\n\nIt is still going in session '{name}' — call "
        f"terminal_read to see more, or terminal_send_keys with key 'C-c' to stop it."
    )


def _starts_tui(command: str) -> str | None:
    """The full-screen program a command line starts (`claude`, `cd app &&
    claude --resume`), or None."""
    last = re.split(r"&&|;|\|\|", command)[-1].split()
    program = os.path.basename(last[0]) if last else ""
    return program if program in tmux.TUIS else None


def _tmux_list() -> str:
    rows = []
    for s in tmux.sessions():
        state = f"running {s['running']}" if s["running"] else "at its prompt"
        watched = ", the user is attached" if s["attached"] else ""
        rows.append(f"{s['name']}: {state} in {s['path']}{watched} ({s['attach']})")
    return "\n".join(rows) or "No terminal sessions are open."


def list_sessions() -> list[dict]:
    """The open sessions, for the dashboard."""
    if tmux.AVAILABLE:
        return tmux.sessions()
    return [
        {"name": name, "running": None, "path": str(s.cwd),
         "attached": False, "created": None, "attach": None}
        for name, s in sorted(_sessions.items()) if s.proc.poll() is None
    ]


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------

# The level is fixed at import time, so the descriptions say what is actually
# allowed rather than describing the widest case and letting the model find out
# by being refused.
_LEVEL_NOTE = {
    AccessLevel.RESTRICTED: (
        "Access is RESTRICTED: one plain read-only command at a time, no pipes, "
        "redirection or chaining, and only inside the workspace. Allowed "
        "commands: " + ", ".join(sorted(RESTRICTED_COMMANDS)) + "."
    ),
    AccessLevel.MEDIUM: (
        "Access is MEDIUM: a full shell, pipes and redirection included, anywhere "
        "on the filesystem. Refused: sudo, package installs, service, user, "
        "firewall and mount changes, containers, and writes into system "
        "directories."
    ),
    AccessLevel.UNRESTRICTED: (
        "Access is UNRESTRICTED: a full shell with no restrictions beyond a short "
        "list of irreversible commands (wiping /, formatting a disk, powering off "
        "the host), which are always refused."
    ),
}[ACCESS_LEVEL]

_SESSION_ARG = {
    "type": "string",
    "description": "Name of the session. Defaults to 'main'.",
}

# What a session is depends on whether tmux is installed (see tmux.py).
_SESSION_NOTE = (
    "Sessions are tmux sessions: they keep running after a server restart, so "
    "a long job (a dev server, a build, a download) can be left going in its "
    "own named session and checked on later with terminal_read, from a later "
    "chat or heartbeat. The user can attach to watch or take over. Close a "
    "session when its work is done; at most "
    f"{MAX_SESSIONS} can be open."
    if tmux.AVAILABLE else
    "Sessions end if the server restarts. At most "
    f"{MAX_SESSIONS} can be open."
)

SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "run_command",
            "description": (
                "Runs a single shell command on the Ubuntu host, waits for it to "
                "finish, and returns its output and exit status. Use this for "
                "one-off commands; use terminal_run instead "
                "when a command needs the working directory or environment left "
                "behind by an earlier one, or when it will take a while. "
                + _LEVEL_NOTE
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {
                        "type": "string",
                        "description": "The command line to run.",
                    },
                    "cwd": {
                        "type": "string",
                        "description": (
                            "Directory to run in. Relative paths resolve from the "
                            "workspace root. Omit for the workspace root."
                        ),
                    },
                    "timeout": {
                        "type": "integer",
                        "description": (
                            f"Seconds to allow before the command is killed. "
                            f"Defaults to {DEFAULT_TIMEOUT}, capped at "
                            f"{MAX_TIMEOUT[ACCESS_LEVEL]}."
                        ),
                    },
                },
                "required": ["command"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "terminal_run",
            "description": (
                "Runs one command in a named terminal session, opening the "
                "session first if it isn't open, and returns its output and exit "
                "status. The session keeps its working directory, environment "
                "and running programs between calls, so 'cd' and exports stick. "
                "If the command has not finished when the timeout is up it keeps "
                "running rather than being killed: follow it with terminal_read. "
                "The command 'exit' closes the session. " + _SESSION_NOTE + " "
                + _LEVEL_NOTE
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {
                        "type": "string",
                        "description": (
                            "The command line to run. One line — join steps with "
                            "'&&' rather than newlines."
                        ),
                    },
                    "name": _SESSION_ARG,
                    "cwd": {
                        "type": "string",
                        "description": (
                            "Where a new session starts. Relative paths resolve "
                            "from the workspace root. Ignored if it is already open."
                        ),
                    },
                    "timeout": {
                        "type": "integer",
                        "description": (
                            f"Seconds to wait for it to finish before returning "
                            f"and leaving it running. Defaults to "
                            f"{DEFAULT_TIMEOUT}, capped at "
                            f"{MAX_TIMEOUT[ACCESS_LEVEL]}."
                        ),
                    },
                },
                "required": ["command"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "terminal_read",
            "description": (
                "Reads a session: what it has printed since the last read (to "
                "follow a running command), or its screen. Full-screen programs "
                "(Claude Code, editors) and the user's own tmux sessions are "
                "always read as a screen, once it stops changing: pass a long "
                "wait (e.g. 120) to let Claude Code finish its turn. An unknown "
                "name lists every session, yours and the user's."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "name": _SESSION_ARG,
                    "wait": {
                        "type": "integer",
                        "description": (
                            f"Seconds to wait for output, or for a screen to stop "
                            f"changing. Defaults to 2, at most {MAX_READ_WAIT}."
                        ),
                    },
                    "screen": {
                        "type": "boolean",
                        "description": "Read the visible screen and recent scrollback instead of new output.",
                    },
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "terminal_send_keys",
            "description": (
                "Types into a session without waiting for a command to finish: "
                "answering a prompt, or talking to a program such as Claude Code "
                "(type the message, several lines are fine, Enter submits it; "
                "read skills/claude-code/SKILL.md before driving it). key presses "
                "named keys before the text: C-c stops a shell command, "
                "Escape, Up, Down, Tab, Enter. "
                "Works on the user's own tmux sessions too, and returns what the "
                "session shows afterwards. For ordinary commands use terminal_run."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "text": {"type": "string", "description": "The text to type."},
                    "name": _SESSION_ARG,
                    "enter": {
                        "type": "boolean",
                        "description": "Whether to press Enter after the text. Defaults to true.",
                    },
                    "key": {
                        "type": "string",
                        "description": (
                            "Named keys to press before the text, space-separated and sent "
                            "together: C-c, C-u, Escape, Up, Down, Tab, BTab (shift-tab), Enter. "
                            "'Escape Escape' clears Claude Code's input box."
                        ),
                    },
                },
                "required": [],
            },
        },
    },
]


FUNCTIONS = {
    "run_command": run_command,
    "terminal_run": terminal_run,
    "terminal_read": terminal_read,
    "terminal_send_keys": terminal_send_keys,
}
