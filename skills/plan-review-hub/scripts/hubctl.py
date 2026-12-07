#!/usr/bin/env python3
"""hubctl: run a plan review hub that outlives the agent session. Stdlib only.

  hubctl.py start   [--plans plans] [--state .planning-hub] [--port 8770]
                    [--host H] [--title T] [--no-token] [--persist] [--force]
  hubctl.py status | url | restart     [--state DIR]
  hubctl.py logs    [--state DIR] [-n 40] [-f]
  hubctl.py stop    [--state DIR] [--persist]

Without --host or --port, start reads PLAN_HUB_HOST and PLAN_HUB_PORT, then the
skill's plan-review-hub.config.json, as serve.py does.
The hub runs until stopped, logout or reboot; --persist also starts it again
after a reboot. The token lives in <state>/token and never appears in argv; in a
git work tree, start refuses to keep it where git would track it.
"""
from __future__ import annotations

import argparse
import collections
import datetime
import hashlib
import http.client
import json
import os
import plistlib
import re
import secrets
import socket
import subprocess
import sys
import time
import urllib.parse

from prh import VERSION, cookie_value

HUBCTL = os.path.abspath(__file__)
SERVE = os.path.join(os.path.dirname(HUBCTL), "serve.py")
LOOPBACK = ("127.0.0.1", "localhost")


class HubError(Exception):
    pass


def run_command(cmd, log=None):
    """Run cmd and capture its output. With log, start it detached in a new
    session, writing to log, and return its pid as the output."""
    try:
        if log:
            with open(log, "ab") as out:
                proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=out,
                                        stderr=out, start_new_session=True)
            return subprocess.CompletedProcess(cmd, 0, str(proc.pid))
        return subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              universal_newlines=True)
    except OSError as exc:
        return subprocess.CompletedProcess(cmd, 127, str(exc))


class Host:
    """The machine hubctl acts on; tests inject a fake runner and home."""

    def __init__(self, run=run_command, platform=sys.platform, home=None, timeout=10.0,
                 proc="/proc"):
        self.run = run
        self.proc = proc
        self.platform = platform
        config = None if home else os.environ.get("XDG_CONFIG_HOME")
        self.home = home or os.path.expanduser("~")
        self.config_home = config or os.path.join(self.home, ".config")
        self.uid = os.getuid() if hasattr(os, "getuid") else None  # Windows has none
        self.timeout = timeout

    def checked(self, cmd, log=None):
        result = self.run(cmd, log=log)
        if result.returncode != 0:
            raise HubError("%s failed (%s): %s" % (
                " ".join(cmd[:3]), result.returncode, (result.stdout or "").strip()))
        return (result.stdout or "").strip()


def wait_for(predicate, timeout):
    end = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() >= end:
            return False
        time.sleep(0.2)
    return True


def state_file(state, name):
    return os.path.join(state, name)


def remove_file(path):
    try:
        os.remove(path)
    except FileNotFoundError:
        pass


def load_info(state, ignore_foreign=False):
    """server.json, only if it was written for this state directory. A copied or
    moved one names another hub's job, so it is never acted on."""
    path = state_file(state, "server.json")
    try:
        with open(path, encoding="utf-8") as f:
            info = json.load(f)
    except FileNotFoundError:
        return None
    except ValueError as exc:
        raise HubError("%s is not valid JSON (%s); delete it and start again" % (path, exc))
    recorded, label = info["args"]["state"], info["label"]
    if (os.path.realpath(recorded) == os.path.realpath(state)
            and label == label_for(os.path.realpath(state), info["supervisor"])):
        return info
    problem = ("%s belongs to another hub (state directory %r, job %r), probably because "
               "it was copied or moved" % (path, recorded, label))
    if ignore_foreign:
        print("warning: ignoring a stale file: %s" % problem)
        return None
    raise HubError("refusing to act: %s. Use that state directory, or delete the file." % problem)


def save_info(state, info):
    path = state_file(state, "server.json")
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(info, f, indent=2)
        f.write("\n")
    os.replace(path + ".tmp", path)


def read_token(state):
    try:
        with open(state_file(state, "token"), encoding="utf-8") as f:
            return f.read().strip()
    except FileNotFoundError:
        return ""


def token_from_file(path):
    """The token in path. Fails closed, so a missing token never yields an open hub."""
    try:
        with open(path, encoding="utf-8") as f:
            token = f.read().strip()
    except (OSError, ValueError) as exc:
        raise HubError("cannot read the token file (%s)" % exc)
    if not token:
        raise HubError("token file %s is empty" % path)
    return token


def made_for(state, name):
    """The state directory <state>/<name> was made for, as <name>.for records it
    (a canonical path), or None when there is no record. A copied state directory
    keeps the original's record, so its files show up as another directory's."""
    try:
        # newline="": a path can hold a CR, or end in a space; only the newline
        # mark_made_for wrote is removed (an older record may have none)
        with open(state_file(state, name + ".for"), encoding="utf-8", newline="") as f:
            return f.read().removesuffix("\n")
    except FileNotFoundError:
        return None


def mark_made_for(state, name):
    """Record that <state>/<name> belongs to this state directory (see made_for)."""
    with open(state_file(state, name + ".for"), "w", encoding="utf-8", newline="") as f:
        f.write(os.path.realpath(state) + "\n")


# What git clears when it enters a submodule (`git rev-parse --local-env-vars`), as the
# union over git 2.39 to 2.56. Set, as in a hook, they would point the check at another
# repository, work tree or index.
GIT_LOCAL_ENV = ("GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_CONFIG", "GIT_CONFIG_PARAMETERS",
                 "GIT_CONFIG_COUNT", "GIT_OBJECT_DIRECTORY", "GIT_DIR", "GIT_WORK_TREE",
                 "GIT_IMPLICIT_WORK_TREE", "GIT_GRAFT_FILE", "GIT_INDEX_FILE",
                 "GIT_NO_REPLACE_OBJECTS", "GIT_REPLACE_REF_BASE", "GIT_PREFIX",
                 "GIT_INTERNAL_SUPER_PREFIX", "GIT_SHALLOW_FILE", "GIT_COMMON_DIR")


def git(folder, *args):
    """git run in folder, about the repository around it, its messages in English; None
    when git is not installed. The user's global and system config still apply, but no
    variable may hide the repository (none of GIT_LOCAL_ENV, no discovery ceiling, and
    discovery crosses file systems) or change how a path is read."""
    env = {k: v for k, v in os.environ.items() if k not in GIT_LOCAL_ENV and k not in (
        "GIT_CEILING_DIRECTORIES", "GIT_LITERAL_PATHSPECS", "GIT_GLOB_PATHSPECS",
        "GIT_NOGLOB_PATHSPECS", "GIT_ICASE_PATHSPECS")}
    env.update(LC_ALL="C", GIT_DISCOVERY_ACROSS_FILESYSTEM="1")
    try:
        return subprocess.run(["git", "-C", folder] + list(args), stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              universal_newlines=True, errors="replace", timeout=10, env=env)
    except FileNotFoundError:
        return None
    except (OSError, subprocess.SubprocessError) as exc:
        return subprocess.CompletedProcess(args, 128, "", str(exc))


def refuse_tracked_token(state):
    """Raise HubError unless git says it would leave <state>/token alone. git itself
    answers, so .gitignore files, info/exclude, core.excludesFile, negations, nested
    repositories, submodules and worktrees all count as git counts them. With no git
    (or, on macOS, the stub without the developer tools), or outside any repository,
    there is nothing to check. Any other failure is refused: the token might be committed."""
    path = state_file(state, "token")
    folder = os.path.realpath(state)
    while True:
        result = git(folder, "rev-parse", "--is-inside-work-tree", "--absolute-git-dir")
        first = result and (result.stderr.splitlines() or [""])[0]
        if result is None or re.match(r"fatal: not a git repository \(or any (of the parent "
                                      r"directories|parent up to mount point)", first) \
                or sys.platform == "darwin" and re.match(r"xcrun: error|xcode-select: ", first):
            return
        lines = result.stdout.splitlines()
        if result.returncode != 0 or lines[:1] != ["false"]:
            break
        # a bare repository, a .git folder or a submodule's gitdir has no work tree:
        # the repository around that folder, if any, decides
        parent = os.path.dirname(os.path.realpath(lines[1]))
        if not (folder + os.sep).startswith(parent.rstrip(os.sep) + os.sep) or parent == folder:
            break
        folder = parent
    if result.returncode == 0 and lines[:1] == ["true"]:
        rel = os.path.relpath(os.path.realpath(path), folder).replace(os.sep, "/")
        if rel.split("/")[0] == ".git":
            return  # git refuses to add any path inside a .git folder
        # in the index, even if the file is gone: its next version would be committed
        result = git(folder, "ls-files", "--error-unmatch", "--", ":(literal)" + rel)
        if result.returncode == 0:
            raise HubError("%s is tracked by git, so the token is in its history and must "
                           "be rotated: run `git rm --cached` on it, delete the file, add "
                           "the state folder to .gitignore, then start again" % path)
        if result.returncode == 1:  # not tracked; --no-index: the ignore rules alone
            result = git(folder, "check-ignore", "-q", "--no-index", "--", rel)
            if result.returncode == 0:
                return
            if result.returncode == 1:
                where = git(folder, "rev-parse", "--show-prefix", "--git-path", "info/exclude")
                prefix, exclude = (where.stdout.splitlines() + ["", ""])[:2]
                # from the top of the work tree, anchored with "/": only these are special
                entry = "/" + re.sub(r"([*?[\\])", r"\\\1",
                                     (prefix + rel)[:-len("token")] or "token")
                raise HubError(
                    "refusing to keep the token in %s: git would track it. Add the line "
                    "`/token` to %s, which wins over every other ignore file; or, unless a "
                    "nearer rule re-includes it, add `%s` to the repository's .gitignore or to "
                    "%s. Then retry" % (path, os.path.join(state, ".gitignore"), entry,
                                        os.path.normpath(os.path.join(
                                            folder, exclude or ".git/info/exclude"))))
    raise HubError("refusing to keep the token in %s: git failed, so hubctl cannot tell "
                   "whether git would track it. Fix what git reports, then retry:\n%s"
                   % (path, result.stderr.strip() or "exit %d" % result.returncode))


def ensure_token(state, fresh=False):
    """Create <state>/token (0600) if missing. A token copied from another state
    directory would also open that hub, so it is replaced: when fresh (a foreign
    server.json was found) or when <state>/token.for names another directory.
    Refuses when git would track the token (see refuse_tracked_token).
    Returns True if an existing token was replaced."""
    path = state_file(state, "token")
    refuse_tracked_token(state)
    # a token from before token.for existed has no record: adopt it
    fresh = fresh or made_for(state, "token") not in (None, os.path.realpath(state))
    replaced = fresh and os.path.exists(path)
    if replaced:
        os.remove(path)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        os.chmod(path, 0o600)
        if not read_token(state).strip():
            raise HubError("%s is empty; delete it and start again" % path)
    else:
        with os.fdopen(fd, "w") as f:
            f.write(secrets.token_urlsafe(18) + "\n")
        os.chmod(path, 0o600)
    mark_made_for(state, "token")
    return replaced


def exec_with_token(token_path, command):
    """Internal launcher: read the token into the environment, then become
    serve.py."""
    try:
        os.environ["PLAN_HUB_TOKEN"] = token_from_file(token_path)
    except HubError as exc:
        raise HubError("%s; run `hubctl restart` (delete an empty file first)" % exc)
    os.execv(sys.executable, [sys.executable, "-u"] + command)


def detect_supervisor(host):
    if host.platform == "darwin":
        return "launchd"
    if host.platform.startswith("linux"):
        probe = ["systemd-run", "--user", "--quiet", "--wait", "true"]
        if host.run(probe).returncode == 0:
            return "systemd"
    return "pidfile"


def label_for(state, supervisor):
    digest = hashlib.sha256(state.encode("utf-8")).hexdigest()[:10]
    return ("prh." if supervisor == "launchd" else "prh-") + digest


def unit_path(host, info):
    """Where --persist installs the service definition, if the supervisor has one."""
    if info["supervisor"] == "launchd":
        return os.path.join(host.home, "Library", "LaunchAgents", info["label"] + ".plist")
    if info["supervisor"] == "systemd":
        return os.path.join(host.config_home, "systemd", "user", info["label"] + ".service")
    return None


def serve_command(opts):
    flags = ["--plans=" + opts["plans"], "--state=" + opts["state"],
             "--port=%d" % opts["port"], "--host=" + opts["host"]]
    if opts.get("title"):
        flags.append("--title=" + opts["title"])
    if opts["token"]:
        token_path = state_file(opts["state"], "token")
        return [sys.executable, "-u", HUBCTL, "_exec", token_path, SERVE] + flags
    # An explicit empty token overrides any PLAN_HUB_TOKEN the hub would inherit.
    return [sys.executable, "-u", SERVE] + flags + ["--token="]


def systemd_quote(value):
    for old, new in (("\\", "\\\\"), ('"', '\\"'), ("%", "%%"), ("$", "$$")):
        value = value.replace(old, new)
    return '"%s"' % value


def launch(host, info):
    opts, label = info["args"], info["label"]
    argv = serve_command(opts)
    log = state_file(opts["state"], "server.log")
    unit = unit_path(host, info)
    if opts["persist"]:
        os.makedirs(os.path.dirname(unit), exist_ok=True)
    if info["supervisor"] == "launchd":
        if not opts["persist"]:
            host.checked(["launchctl", "submit", "-l", label, "-o", log, "-e", log, "--"] + argv)
            return
        with open(unit, "wb") as f:
            plistlib.dump({"Label": label, "ProgramArguments": argv, "RunAtLoad": True,
                           "KeepAlive": True, "StandardOutPath": log,
                           "StandardErrorPath": log}, f)
        host.checked(["launchctl", "bootstrap", "gui/%d" % host.uid, unit])
    elif info["supervisor"] == "systemd":
        if not opts["persist"]:
            host.checked(["systemd-run", "--user", "--unit", label,
                          "-p", "Restart=on-failure",
                          "-p", "StandardOutput=append:" + log,
                          "-p", "StandardError=append:" + log,
                          "--"] + [a.replace("$", "$$") for a in argv])
            return
        output = "append:" + log.replace("%", "%%")
        with open(unit, "w", encoding="utf-8") as f:
            f.write("[Unit]\nDescription=Plan review hub\n\n[Service]\n"
                    "ExecStart=%s\nRestart=on-failure\nStandardOutput=%s\nStandardError=%s\n\n"
                    "[Install]\nWantedBy=default.target\n"
                    % (" ".join(systemd_quote(a) for a in argv), output, output))
        host.checked(["systemctl", "--user", "daemon-reload"])
        host.checked(["systemctl", "--user", "enable", "--now", label + ".service"])
    else:
        pid = host.checked(["nohup"] + argv, log=log)
        with open(state_file(opts["state"], "hubctl.pid"), "w") as f:
            f.write(pid + "\n")
        info.update(pid=int(pid), pid_started=start_time(host, int(pid)))


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def start_time(host, pid):
    """When pid started, as an opaque string, or None if it cannot be read."""
    if host.platform.startswith("linux"):
        try:
            with open(os.path.join(host.proc, str(pid), "stat"), "rb") as f:
                # Field 22; the name in field 2 may itself contain spaces or ")".
                return f.read().rsplit(b")", 1)[1].split()[19].decode("ascii")
        except (OSError, IndexError):
            return None
    # lstart is printed in the caller's locale and time zone, so pin both.
    result = host.run(["env", "LC_ALL=C", "TZ=UTC0", "ps", "-o", "lstart=", "-p", str(pid)])
    return (result.stdout or "").strip() or None if result.returncode == 0 else None


def current_pid(host, info):
    """The pid the supervisor reports now (it changes when a hub is restarted)."""
    state, label = info["args"]["state"], info["label"]
    if info["supervisor"] == "launchd":
        result = host.run(["launchctl", "list", label])
        match = re.search(r'"PID" = (\d+);', result.stdout or "")
        return int(match.group(1)) if result.returncode == 0 and match else None
    if info["supervisor"] == "systemd":
        result = host.run(["systemctl", "--user", "show", "--property=MainPID", "--value",
                           label + ".service"])
        out = (result.stdout or "").strip()
        return int(out) or None if result.returncode == 0 and out.isdigit() else None
    try:
        with open(state_file(state, "hubctl.pid")) as f:
            pid = int(f.read())
    except (FileNotFoundError, ValueError):
        return None
    # Pids get reused: only claim (and later kill) a process that is this hub.
    result = host.run(["ps", "-ww", "-o", "args=", "-p", str(pid)])
    ours = SERVE in (result.stdout or "") and "--state=%s --port=" % state in result.stdout
    # Another start of the same command line can get this pid; its start time differs.
    # The recorded pid must match, and so must the start time whenever one was
    # recorded: an unreadable one now (e.g. the process just exited) is a mismatch.
    recorded = info.get("pid_started")
    ours = (ours and info.get("pid") == pid
            and (start_time(host, pid) == recorded if recorded else True))
    return pid if ours else None


def teardown(host, info, remove_unit):
    """Stop the supervised hub, if any; with remove_unit, uninstall --persist."""
    label, unit = info["label"], unit_path(host, info)
    persisted = bool(unit) and os.path.exists(unit)
    if info["supervisor"] == "launchd":
        if persisted:
            result = host.run(["launchctl", "bootout", "gui/%d/%s" % (host.uid, label)])
        else:
            result = host.run(["launchctl", "remove", label])
        if not wait_for(lambda: host.run(["launchctl", "list", label]).returncode != 0,
                        host.timeout):
            raise HubError("launchd job %s is still loaded: %s" % (label, result.stdout))
    elif info["supervisor"] == "systemd":
        name = label + ".service"
        result = host.run(["systemctl", "--user", "stop", name])
        if result.returncode not in (0, 5):  # 5: no such unit
            raise HubError("systemctl stop %s failed: %s" % (name, result.stdout))
        if persisted and remove_unit:
            host.checked(["systemctl", "--user", "disable", name])
        host.run(["systemctl", "--user", "reset-failed", name])
    else:
        pid = current_pid(host, info)
        if pid:
            host.run(["kill", "-TERM", str(pid)])
            if not wait_for(lambda: current_pid(host, info) is None, host.timeout):
                host.checked(["kill", "-KILL", str(pid)])
        remove_file(state_file(info["args"]["state"], "hubctl.pid"))
    if persisted and remove_unit:
        os.remove(unit)
        if info["supervisor"] == "systemd":
            host.checked(["systemctl", "--user", "daemon-reload"])


def probe_host(bind):
    return "127.0.0.1" if bind in ("0.0.0.0", "", "localhost") else bind


def healthz(address, port, token):
    """(problem, body) from GET /healthz. problem is None when it answers status
    ok and, given a token, with the details only that token unlocks."""
    conn = http.client.HTTPConnection(address, port, timeout=3)
    try:
        conn.request("GET", "/healthz",
                     headers={"Cookie": "prh_token=" + cookie_value(token)} if token else {})
        response = conn.getresponse()
        body = response.read(4096)
    except (OSError, ValueError, http.client.HTTPException) as exc:
        return "healthz unreachable: %s" % exc, {}
    finally:
        conn.close()
    if response.status != 200:
        return "healthz returned HTTP %d" % response.status, {}
    try:
        data = json.loads(body.decode("utf-8"))
        ok = data["status"] == "ok"
    except (ValueError, KeyError, TypeError):
        ok = False
    if not ok:
        return "healthz did not report status ok", {}
    if token and "version" not in data:
        return ("healthz gave no details: the hub did not accept the token, or is an "
                "older version; run `restart`"), {}
    return None, data


def health(host, info):
    """(pid, problem, details). A listening port alone never counts as healthy."""
    opts = info["args"]
    pid = current_pid(host, info)
    if not pid or not alive(pid):
        return pid, "process is not running", {}
    token = read_token(opts["state"]) if opts["token"] else ""
    if opts["token"] and not token:  # an unauthenticated probe would get the public "ok"
        return pid, "token file is missing or empty; run `hubctl restart` (delete an empty file first)", {}
    return (pid,) + healthz(probe_host(opts["host"]), opts["port"], token)


def port_problem(bind, port):
    try:
        # SO_REUSEADDR lets a wildcard bind succeed beside a loopback listener.
        socket.create_connection((probe_host(bind), port), timeout=1).close()
        return "port %d is already in use" % port
    except OSError:
        pass
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((bind, port))
        except OSError as exc:
            return "cannot bind %s:%d: %s" % (bind, port, exc)
    return None


def require_free_port(opts, timeout=0.0):
    if not wait_for(lambda: port_problem(opts["host"], opts["port"]) is None, timeout):
        raise HubError("%s; choose another with --port" % port_problem(opts["host"], opts["port"]))


def lan_ip():
    """First non-loopback IPv4. A UDP connect picks a route without sending."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("192.0.2.1", 9))
            address = sock.getsockname()[0]
    except OSError:
        return None
    return None if address.startswith(("127.", "0.")) else address


def redact(text):
    return re.sub(r"(token=)[^&\s\"']+", r"\1REDACTED", text)


def tail(f, lines):
    return redact("".join(collections.deque(f, lines)))


def start(host, opts, force=False):
    state = opts["state"]
    # A line break would add directives to a systemd unit; serve_command holds
    # every path and string that goes into a unit or plist.
    for value in serve_command(opts):
        if "\n" in value or "\r" in value:
            raise HubError("line breaks are not allowed in paths, --title or --host: %r" % value)
    if not os.path.isdir(opts["plans"]):
        raise HubError("plans directory not found: %s" % opts["plans"])
    os.makedirs(state, exist_ok=True)
    previous = load_info(state, ignore_foreign=True)
    copied = previous is None and os.path.exists(state_file(state, "server.json"))
    if previous and not force:
        pid, problem, _ = health(host, previous)
        if problem is None:
            raise HubError("a healthy hub already runs on this state directory: %s (pid %d). "
                           "Use `url` or `restart`, or pass --force." % (previous["url"], pid))
        if pid and alive(pid):
            raise HubError("a hub is still running on this state directory but is unhealthy: "
                           "%s (pid %d, %s). Use `restart`, or pass --force."
                           % (previous["url"], pid, problem))
    supervisor = detect_supervisor(host)
    if opts["persist"] and supervisor == "pidfile":
        raise HubError("--persist needs launchd or a working `systemd-run --user`")
    info = {"supervisor": supervisor, "label": label_for(state, supervisor), "args": opts}
    old = previous or info
    # Check a new port before stopping anything; the old hub's own port after.
    if not previous or previous["port"] != opts["port"]:
        require_free_port(opts)
    # After the checks, before anything is stopped: refuses when git would track the token.
    if opts["token"]:
        if ensure_token(state, fresh=copied):
            print("note: new token for this copied state directory (the old one opens the original hub)")
    teardown(host, old, remove_unit=True)
    require_free_port(opts, host.timeout / 2)
    log = state_file(state, "server.log")
    os.close(os.open(log, os.O_WRONLY | os.O_CREAT, 0o600))
    os.chmod(log, 0o600)  # logs written by an older serve.py can hold ?token= links
    try:
        launch(host, info)
        if not wait_for(lambda: health(host, info)[1] is None, host.timeout):
            raise HubError("hub did not become healthy: %s" % health(host, info)[1])
    except (HubError, OSError) as exc:
        teardown(host, info, remove_unit=True)
        with open(log, encoding="utf-8", errors="replace") as f:
            raise HubError("%s\n--- %s ---\n%s" % (exc, log, tail(f, 15)))
    info.update(
        pid=health(host, info)[0], port=opts["port"], host=opts["host"],
        url="http://%s:%d/" % (probe_host(opts["host"]), opts["port"]),
        started_at=datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
        python=sys.executable, version=VERSION)
    save_info(state, info)
    status(host, state)
    print("links for the reviewer: %s %s url --state %s" % (sys.executable, HUBCTL, state))
    if not opts["token"] and opts["host"] not in LOOPBACK:
        print("warning: no token, so anyone who can reach this address can use the hub")
    if supervisor == "systemd":
        print("note: run `loginctl enable-linger` to keep the hub running after logout")
    elif supervisor == "pidfile":
        print("note: no supervisor here; the hub is not restarted if it exits")


def status(host, state):
    info = load_info(state)
    if not info:
        print("not running: no server.json in %s" % state)
        return 1
    pid, problem, details = health(host, info)
    unit = unit_path(host, info)
    print("pid:        %s" % (pid or "-"))
    print("supervisor: %s (%s)%s" % (info["supervisor"], info["label"],
                                     ", persisted" if unit and os.path.exists(unit) else ""))
    print("url:        %s" % info["url"])
    print("health:     %s" % ("ok" if problem is None else "FAILED, " + problem))
    for key, unit_name in (("version", ""), ("uptime", "s"), ("plans", "")):
        if key in details:
            print("%-11s %s%s" % (key + ":", details[key], unit_name))
    return 0 if problem is None else 1


def urls(state):
    info = load_info(state)
    if not info:
        raise HubError("not running: no server.json in %s" % state)
    opts, suffix = info["args"], ""
    if opts["token"]:
        token = read_token(state)
        if not token:
            raise HubError("token file is missing; run `restart` to create a new token")
        suffix = "?token=" + urllib.parse.quote(token, safe="")
    bind, port = opts["host"], opts["port"]
    found = []
    if bind in LOOPBACK + ("0.0.0.0", ""):
        found.append(("local", "127.0.0.1"))
    if bind not in LOOPBACK:
        address = lan_ip() if bind in ("0.0.0.0", "") else bind
        if address:
            found.append(("lan", address))
    for name, address in found:
        print("%-6s http://%s:%d/%s" % (name + ":", address, port, suffix))


def stop(host, state, persist):
    info = load_info(state)
    running = info is not None
    if not info:
        supervisor = detect_supervisor(host)
        info = {"supervisor": supervisor, "label": label_for(state, supervisor),
                "args": {"state": state}}
    unit = unit_path(host, info)
    installed = bool(unit) and os.path.exists(unit)
    running = running or current_pid(host, info) is not None
    teardown(host, info, remove_unit=persist)
    if unit and os.path.exists(unit):
        # Keep server.json: the hub returns at next login and must stay findable.
        print("stopped; still installed at %s and starts again at next login "
              "(`stop --persist` removes it)" % unit)
        return
    remove_file(state_file(state, "server.json"))
    print("stopped" if running or installed else "not running: no server.json in %s" % state)


def restart(host, state):
    info = load_info(state)
    if not info:
        raise HubError("nothing to restart: no server.json in %s" % state)
    start(host, info["args"], force=True)


def logs(state, lines, follow):
    path = state_file(state, "server.log")
    if not os.path.isfile(path):
        raise HubError("no log yet: %s" % path)
    with open(path, encoding="utf-8", errors="replace") as f:
        sys.stdout.write(tail(f, lines))
        while follow:
            line = f.readline()
            if line:
                sys.stdout.write(redact(line))
                sys.stdout.flush()
            else:
                time.sleep(0.5)


def listen_on(host, port, token):
    """(host, port) in serve.py's order: a flag, then PLAN_HUB_HOST and PLAN_HUB_PORT,
    then the skill's config file, then 0.0.0.0 with a token (127.0.0.1 without) and 8770."""
    try:
        from prh.config import load_config  # reads the environment and the config file
        config = load_config()
    except ValueError as exc:
        raise HubError("PLAN_HUB_PORT is not a whole number (%s)" % exc)
    host = host if host is not None else config["host"]
    port = port if port is not None else config["port"]
    if port is None:
        port = 8770
    if not isinstance(host, (str, type(None))):
        raise HubError("the config file's host must be a string or null, not %r" % (host,))
    if isinstance(port, bool) or not isinstance(port, int) or not 0 < port < 65536:
        raise HubError("the port must be a whole number from 1 to 65535, not %r "
                       "(set by --port, PLAN_HUB_PORT or the config file)" % (port,))
    return host or ("0.0.0.0" if token else "127.0.0.1"), port


def parse_args(argv):
    parser = argparse.ArgumentParser(prog="hubctl.py", description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("start", "stop", "restart", "status", "logs", "url"):
        sub = commands.add_parser(name)
        sub.add_argument("--state", default=".planning-hub")
        if name == "start":
            sub.add_argument("--plans", default="plans")
            sub.add_argument("--port", type=int, help="default 8770")
            sub.add_argument("--host", help="default 0.0.0.0, or 127.0.0.1 with --no-token")
            sub.add_argument("--title")
            sub.add_argument("--no-token", action="store_true")
            sub.add_argument("--persist", action="store_true", help="survive reboots")
            sub.add_argument("--force", action="store_true", help="replace a healthy hub")
        elif name == "stop":
            sub.add_argument("--persist", action="store_true", help="also uninstall")
        elif name == "logs":
            sub.add_argument("-n", "--lines", type=int, default=40)
            sub.add_argument("-f", "--follow", action="store_true")
    return parser.parse_args(argv)


def main(argv=None, host=None):
    argv = sys.argv[1:] if argv is None else argv
    try:
        if argv[:1] == ["_exec"]:
            return exec_with_token(argv[1], argv[2:])  # execv does not return
        args = parse_args(argv)
        host = host or Host()
        if host.platform == "win32":
            raise HubError("hubctl runs on macOS and Linux. On Windows, run the server itself, "
                           "with absolute paths: python serve.py --plans <plans> --state <state>")
        # serve.py resolves relative paths against the skill folder, so make them absolute.
        state = os.path.realpath(args.state)
        if args.command == "start":
            token = not args.no_token
            bind, port = listen_on(args.host, args.port, token)
            start(host, {"plans": os.path.abspath(args.plans), "state": state,
                         "port": port, "title": args.title, "token": token,
                         "host": bind, "persist": args.persist}, force=args.force)
        elif args.command == "status":
            return status(host, state)
        elif args.command == "url":
            urls(state)
        elif args.command == "stop":
            stop(host, state, args.persist)
        elif args.command == "restart":
            restart(host, state)
        else:
            logs(state, args.lines, args.follow)
    except (HubError, OSError) as exc:
        print("hubctl: %s" % exc, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
