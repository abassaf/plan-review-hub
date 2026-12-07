#!/usr/bin/env python3
"""Unit tests for hubctl. A fake supervisor records every command, so no real
service is ever launched; a tiny in-process http.server stands in for the hub."""
from __future__ import annotations

import contextlib
import errno
import http.server
import io
import itertools
import json
import os
import http.client
import urllib.parse
import plistlib
import re
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

# Before anything reads them (prh.config does, on import): no PLAN_HUB_* setting from
# this machine reaches the tests or the processes they start.
for _name in [n for n in os.environ if n.startswith("PLAN_HUB_")]:
    del os.environ[_name]
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hubctl  # noqa: E402
import prh.config  # noqa: E402
from prh import tokens  # noqa: E402
from prh.handler import HubServer  # noqa: E402  (binds without a name lookup)

DEAD_PID = 999999999


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def git(repo, *args):
    """git for a test (product code never runs it), with none of this machine's settings."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
               GIT_CEILING_DIRECTORIES=os.path.dirname(repo))
    return subprocess.run(["git", "-c", "maintenance.auto=false"] + list(args), cwd=repo, env=env,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          universal_newlines=True, check=True).stdout


def offered_to_git(repo):
    """The paths `git status` lists in repo, checked against what `git add -A` would add."""
    status = {line[3:] for line in git(repo, "status", "--porcelain", "-uall").splitlines()}
    added = {line[5:-1] for line in git(repo, "add", "-A", "--dry-run").splitlines()}  # add '...'
    assert status == added, (status, added)
    return status


def git_trap(case):
    """A PATH whose git fails and leaves a mark, and that mark's path: product code that
    runs git shows up. Kept outside any repository a test makes."""
    folder = tempfile.mkdtemp(prefix="prh-no-git-")
    case.addCleanup(shutil.rmtree, folder, True)
    mark = os.path.join(folder, "git-ran")
    script = os.path.join(folder, "git")
    with open(script, "w", encoding="utf-8") as f:
        f.write("#!/bin/sh\necho \"$@\" >> '%s'\nexit 1\n" % mark)
    os.chmod(script, 0o755)
    return folder + os.pathsep + os.environ["PATH"], mark


class Healthz:
    """Answers /healthz like serve.py: with a token, only the matching cookie
    gets the details."""

    DETAILS = b'{"status":"ok","version":"1.0.0","uptime":5,"plans":2}'

    def __init__(self, port=0, token=None, status=200, body=DETAILS):
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                allowed = not token or self.headers.get("Cookie") == "prh_token=" + token
                self.send_response(status)
                self.end_headers()
                self.wfile.write(body if allowed else b'{"status":"ok"}')

            def log_message(self, *args):
                pass

        self.server = HubServer(("127.0.0.1", port), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, args=(0.05,), daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class FakeSupervisor:
    """Stands in for launchctl, systemctl, systemd-run, nohup, ps and kill."""

    def __init__(self, systemd=False, serves=True):
        self.systemd, self.serves = systemd, serves
        self.commands = []
        self.argv = None  # what the "running" hub was launched with
        self.lstart = "Sun Dec  6 01:00:00 2026"  # "" means ps cannot read it
        self.server = None
        self.pid = os.getpid()  # any live pid; kill only ever reaches this fake

    def __call__(self, cmd, log=None):
        self.commands.append(list(cmd))
        code, out = 0, ""
        if cmd[:3] == ["systemd-run", "--user", "--quiet"]:
            code = 0 if self.systemd else 1
        elif log:
            self._launch(cmd)
            out = str(self.pid)
        elif cmd[0] == "systemd-run" or cmd[:2] == ["launchctl", "submit"]:
            self._launch(cmd[cmd.index("--") + 1:])
        elif cmd[:2] == ["launchctl", "bootstrap"]:
            with open(cmd[-1], "rb") as f:
                self._launch(plistlib.load(f)["ProgramArguments"])
        elif cmd[:3] == ["systemctl", "--user", "enable"]:
            unit = os.path.join(self.unit_dir, cmd[-1])
            with open(unit, encoding="utf-8") as f:
                line = re.search(r"^ExecStart=(.*)$", f.read(), re.M).group(1)
            self._launch(re.findall(r'"((?:[^"\\]|\\.)*)"', line))
        elif cmd[:2] in (["launchctl", "remove"], ["launchctl", "bootout"]) \
                or cmd[:3] == ["systemctl", "--user", "stop"] or cmd[0] == "kill":
            self.close()
        elif cmd[:2] == ["launchctl", "list"]:
            code, out = (0, '{\n\t"PID" = %d;\n};' % self.pid) if self.argv else (113, "")
        elif cmd[:3] == ["systemctl", "--user", "show"]:
            out = str(self.pid if self.argv else 0)
        elif "lstart=" in cmd:
            code, out = (0, self.lstart + "\n") if self.lstart else (1, "")
        elif cmd[0] == "ps":
            out = " ".join(self.argv or ["/usr/bin/unrelated"])
        return subprocess.CompletedProcess(cmd, code, out)

    def _launch(self, argv):
        self.argv = list(argv)
        if not self.serves:
            return
        flags = dict(a[2:].split("=", 1) for a in argv if a.startswith("--") and "=" in a)
        token = hubctl.read_token(flags["state"]) if "_exec" in argv else None
        self.server = Healthz(int(flags["port"]), token)

    def close(self):
        if self.server:
            self.server.close()
        self.server = self.argv = None


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = os.path.realpath(tmp.name)
        self.home = os.path.join(self.root, "home")
        self.plans = os.path.join(self.root, "plans")
        self.state = os.path.join(self.root, "state")
        os.makedirs(self.plans)
        self.port = free_port()
        # No setting from this machine reaches a test: not its PLAN_HUB_* variables
        # (cleared above) or the skill's config file.
        config = mock.patch.object(prh.config, "REPO", self.root)
        config.start()
        self.addCleanup(config.stop)

    def host(self, platform="darwin", timeout=2.0, **fake):
        runner = FakeSupervisor(**fake)
        runner.unit_dir = os.path.join(self.home, ".config", "systemd", "user")
        self.addCleanup(runner.close)
        return hubctl.Host(run=runner, platform=platform, home=self.home, timeout=timeout), runner

    def cli(self, host, command, *extra):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = hubctl.main([command, "--state", self.state] + list(extra), host=host)
        return code, out.getvalue(), err.getvalue()

    def start(self, host, *extra):
        return self.cli(host, "start", "--plans", self.plans, "--port", str(self.port),
                        "--host", "127.0.0.1", *extra)

    def info(self):
        with open(os.path.join(self.state, "server.json"), encoding="utf-8") as f:
            return json.load(f)

    def token(self):
        return hubctl.read_token(self.state)

    def only(self, runner, *prefix):
        found = [c for c in runner.commands if c[:len(prefix)] == list(prefix)]
        self.assertEqual(len(found), 1, runner.commands)
        return found[0]


class CommandTests(Case):
    def hub_argv(self, tail):
        self.assertEqual(tail[:6], [sys.executable, "-u", hubctl.HUBCTL, "_exec",
                                    os.path.join(self.state, "token"), hubctl.SERVE])
        self.assertEqual(tail[6:], ["--plans=" + self.plans, "--state=" + self.state,
                                    "--port=%d" % self.port, "--host=127.0.0.1"])

    def test_launchd_submit(self):
        host, runner = self.host()
        self.assertEqual(self.start(host)[0], 0)
        cmd = self.only(runner, "launchctl", "submit")
        log = os.path.join(self.state, "server.log")
        label = hubctl.label_for(self.state, "launchd")
        self.assertRegex(label, r"^prh\.[0-9a-f]{10}$")
        self.assertEqual(cmd[2:9], ["-l", label, "-o", log, "-e", log, "--"])
        self.hub_argv(cmd[9:])
        self.assertFalse(os.path.exists(os.path.join(self.home, "Library")))

    def test_launchd_persist(self):
        host, runner = self.host()
        self.assertEqual(self.start(host, "--persist")[0], 0)
        label = self.info()["label"]
        plist = os.path.join(self.home, "Library", "LaunchAgents", label + ".plist")
        self.assertEqual(self.only(runner, "launchctl", "bootstrap"),
                         ["launchctl", "bootstrap", "gui/%d" % os.getuid(), plist])
        with open(plist, "rb") as f:
            data = plistlib.load(f)
        self.assertTrue(data["RunAtLoad"] and data["KeepAlive"])
        self.hub_argv(data["ProgramArguments"])

    def test_systemd_run(self):
        host, runner = self.host("linux", systemd=True)
        code, out, _ = self.start(host, "--title", "Cost $5")
        self.assertEqual(code, 0)
        self.assertIn("enable-linger", out)
        label = hubctl.label_for(self.state, "systemd")
        runs = [c for c in runner.commands if c[:3] == ["systemd-run", "--user", "--unit"]]
        self.assertEqual(len(runs), 1)
        self.assertEqual(runs[0][3:6], [label, "-p", "Restart=on-failure"])
        # systemd expands $ in arguments, so it has to be doubled.
        self.assertEqual(runs[0][-1], "--title=Cost $$5")

    def test_systemd_persist(self):
        host, runner = self.host("linux", systemd=True)
        self.assertEqual(self.start(host, "--persist", "--title", 'A "b" 50% $x')[0], 0)
        name = self.info()["label"] + ".service"
        self.assertEqual(self.only(runner, "systemctl", "--user", "enable"),
                         ["systemctl", "--user", "enable", "--now", name])
        with open(os.path.join(runner.unit_dir, name), encoding="utf-8") as f:
            unit = f.read()
        self.assertIn("WantedBy=default.target", unit)
        self.assertIn("Restart=on-failure", unit)
        self.assertIn(r'"--title=A \"b\" 50%% $$x"', unit)

    def test_pidfile_fallback(self):
        host, runner = self.host("linux", systemd=False)
        self.assertEqual(self.start(host)[0], 0)
        cmd = self.only(runner, "nohup")
        self.hub_argv(cmd[1:])
        self.assertEqual(self.info()["supervisor"], "pidfile")
        with open(os.path.join(self.state, "hubctl.pid")) as f:
            self.assertEqual(int(f.read()), runner.pid)
        self.assertEqual(self.cli(host, "stop")[0], 0)
        self.assertIn(["kill", "-TERM", str(runner.pid)], runner.commands)
        self.assertFalse(os.path.exists(os.path.join(self.state, "hubctl.pid")))

    def test_pidfile_never_kills_a_reused_pid(self):
        host, runner = self.host("freebsd")
        os.makedirs(self.state)
        with open(os.path.join(self.state, "hubctl.pid"), "w") as f:
            f.write(str(os.getpid()))
        self.assertEqual(self.cli(host, "stop")[0], 0)
        self.assertFalse([c for c in runner.commands if c[0] == "kill"])

    def test_pidfile_checks_the_start_time_before_signalling(self):
        # "" = the start time can no longer be read (the process may have exited and
        # its pid been reused): never signal. None = unchanged: signal.
        for later, killed in (("Sun Dec  6 02:00:00 2026", False), ("", False), (None, True)):
            with self.subTest(later=later):
                host, runner = self.host("freebsd")
                self.assertEqual(self.start(host)[0], 0)
                self.assertEqual(self.info()["pid_started"], runner.lstart)
                if later is not None:
                    runner.lstart = later  # same pid and command line
                self.assertEqual(self.cli(host, "stop")[0], 0)
                self.assertEqual(["kill", "-TERM", str(runner.pid)] in runner.commands, killed)
                runner.close()

    def test_linux_start_time_is_stat_field_22(self):
        host = hubctl.Host(platform="linux", home=self.home, proc=self.root)
        os.makedirs(os.path.join(self.root, "42"))
        with open(os.path.join(self.root, "42", "stat"), "w") as f:
            f.write("42 (a) b) %s 7777 0\n" % " ".join(["S"] + ["0"] * 18))
        self.assertEqual(hubctl.start_time(host, 42), "7777")
        self.assertIsNone(hubctl.start_time(host, 43))

    def test_line_breaks_are_refused_before_anything_is_written(self):
        host, runner = self.host("linux", systemd=True)
        clean = self.state
        for extra, state in ((("--persist",), clean + "\nStandardError=file:evil"),
                             (("--persist",), clean + "\rx"),
                             (("--title", "a\nb"), clean),
                             (("--plans", self.plans + "\nx"), clean)):
            with self.subTest(extra=extra, state=state):
                self.state = state
                code, _, err = self.start(host, *extra)
                self.assertEqual(code, 1)
                self.assertIn("line breaks are not allowed", err)
                self.assertEqual(runner.commands, [])
                self.assertFalse(os.path.exists(state))
                self.assertFalse(os.path.exists(self.home))

    def test_persist_refused_without_a_supervisor(self):
        host, runner = self.host("freebsd")
        code, _, err = self.start(host, "--persist")
        self.assertEqual(code, 1)
        self.assertIn("--persist needs", err)
        self.assertFalse([c for c in runner.commands if c[0] == "nohup"])


class TokenTests(Case):
    def test_token_never_in_any_argv_or_unit_file(self):
        for platform, systemd in (("darwin", False), ("linux", True), ("linux", False)):
            for persist in ((), ("--persist",)):
                if persist and platform == "linux" and not systemd:
                    continue
                with self.subTest(platform=platform, systemd=systemd, persist=bool(persist)):
                    host, runner = self.host(platform, systemd=systemd)
                    code, out, err = self.start(host, *persist)
                    self.assertEqual(code, 0, err)
                    token = self.token()
                    launched = " ".join(runner.argv)
                    code, status_out, _ = self.cli(host, "status")
                    self.assertEqual(code, 0)
                    written = "".join(map(" ".join, runner.commands)) + launched
                    for folder, _, names in os.walk(self.home):
                        for name in names:
                            with open(os.path.join(folder, name), "rb") as f:
                                written += f.read().decode("utf-8", "replace")
                    for text in (written, out, status_out, json.dumps(self.info())):
                        self.assertNotIn(token, text)
                    self.assertEqual(self.cli(host, "stop", "--persist")[0], 0)

    def test_token_file_created_0600_and_reused(self):
        os.makedirs(self.state)
        old = os.umask(0)
        try:
            hubctl.ensure_token(self.state)
        finally:
            os.umask(old)
        path = os.path.join(self.state, "token")
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        token = self.token()
        self.assertEqual(len(token), 24)
        os.chmod(path, 0o644)
        hubctl.ensure_token(self.state)
        self.assertEqual(self.token(), token)
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)

    def test_an_interrupted_write_never_leaves_an_empty_token(self):
        os.makedirs(self.state)
        path = os.path.join(self.state, "token")
        for where in ("token_urlsafe", "fsync", "link"):  # while writing, flushing, linking
            target = tokens.secrets if where == "token_urlsafe" else os
            with self.subTest(where), self.assertRaises(KeyboardInterrupt), \
                    mock.patch.object(target, where, side_effect=KeyboardInterrupt):
                hubctl.ensure_token(self.state)
            self.assertFalse(os.path.lexists(path))
            self.assertEqual([n for n in os.listdir(self.state) if n.startswith("token")], [])
        # a start killed outright leaves its temporary file, private and ignored. No
        # start removes a file it did not make: a leftover, another writer's live file,
        # a file of the user's that matches the name, or a link
        theirs = {"token.tmp-0123456789abcdef": "half", "token.tmp-notes": "mine\n"}
        for name, text in theirs.items():
            with open(os.path.join(self.state, name), "w", encoding="utf-8") as f:
                f.write(text)
        os.symlink(os.path.join(self.root, "elsewhere"), os.path.join(self.state, "token.tmp-link"))
        hubctl.ensure_token(self.state)
        self.assertEqual(len(self.token()), 24)
        self.assertEqual(sorted(os.listdir(self.state)), sorted(
            [".gitignore", "token", "token.for", "token.tmp-link"] + list(theirs)))
        for name, text in theirs.items():
            with open(os.path.join(self.state, name), encoding="utf-8") as f:
                self.assertEqual(f.read(), text)

    def test_a_filesystem_without_hard_links_still_gets_a_token(self):
        os.makedirs(self.state)
        path = os.path.join(self.state, "token")
        # where os.link can't make a hard link: EINVAL is Windows FAT's
        for code in (errno.EPERM, errno.ENOTSUP, errno.EOPNOTSUPP, errno.EXDEV, errno.EINVAL):
            with self.subTest(errno.errorcode[code]):
                for name in ("token", "token.for"):
                    with contextlib.suppress(FileNotFoundError):
                        os.remove(os.path.join(self.state, name))
                with mock.patch.object(os, "link", side_effect=OSError(code, os.strerror(code))), \
                        contextlib.redirect_stderr(io.StringIO()) as err:
                    hubctl.ensure_token(self.state)
                self.assertIn("could not be linked into place (%s)" % os.strerror(code),
                              err.getvalue())
                self.assertIn("not atomically", err.getvalue())
                self.assertEqual(len(self.token()), 24)
                self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
                self.assertEqual(sorted(os.listdir(self.state)), [".gitignore", "token", "token.for"])
        # any other error fails the start, as before, leaving no token and no temporary file
        for code in (errno.EIO, errno.EACCES):
            with self.subTest(errno.errorcode[code]):
                with contextlib.suppress(FileNotFoundError):
                    os.remove(path)
                failure = OSError(code, os.strerror(code))
                with mock.patch.object(os, "link", side_effect=failure), \
                        self.assertRaises(OSError) as raised:
                    hubctl.ensure_token(self.state)
                self.assertIs(raised.exception, failure)
                self.assertEqual(sorted(os.listdir(self.state)), [".gitignore", "token.for"])
        # the note only follows a write that happened: here another start got there first
        with contextlib.suppress(FileNotFoundError):
            os.remove(path)

        def another_start_first(*args):
            with open(path, "w", encoding="utf-8") as f:
                f.write("another-start\n")
            raise OSError(errno.EPERM, "Operation not permitted")

        with mock.patch.object(os, "link", side_effect=another_start_first), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            hubctl.ensure_token(self.state)
        self.assertEqual(err.getvalue(), "")
        self.assertEqual(self.token(), "another-start")
        # "already exists" from the link keeps the token that is there, with no fallback
        os.remove(path)

        def theirs_in_place(*args):
            with open(path, "w", encoding="utf-8") as f:
                f.write("theirs\n")
            raise FileExistsError(errno.EEXIST, "File exists")

        made = []
        real_write_private = tokens._write_private
        with mock.patch.object(os, "link", side_effect=theirs_in_place), \
                mock.patch.object(tokens, "_write_private",
                                  lambda p, d: (made.append(p), real_write_private(p, d))), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            hubctl.ensure_token(self.state)
        self.assertNotIn(path, made)  # no fallback write
        self.assertEqual(err.getvalue(), "")
        self.assertEqual(self.token(), "theirs")

    def test_without_hard_links_a_killed_start_can_leave_an_empty_token(self):
        # Pins an accepted limit (#34): the fallback is main's own write, so a start
        # killed while it writes can leave an empty token, which the next start refuses.
        os.makedirs(self.state)
        child = subprocess.run([sys.executable, "-c", """
import errno, os, sys
sys.path.insert(0, sys.argv[1])
import hubctl
real_write, linked = os.write, []

def no_links(*args):
    linked.append(None)
    raise OSError(errno.ENOTSUP, "no links")

def killed_in_the_fallback(fd, data):
    if linked:  # the fallback's write, after the link failed
        os._exit(9)
    return real_write(fd, data)

os.link, os.write = no_links, killed_in_the_fallback
hubctl.ensure_token(sys.argv[2])
""", os.path.dirname(os.path.abspath(hubctl.__file__)), self.state], timeout=15)
        self.assertEqual(child.returncode, 9)
        self.assertEqual(os.path.getsize(os.path.join(self.state, "token")), 0)
        with self.assertRaisesRegex(hubctl.HubError, "is empty; delete it and start again"):
            hubctl.ensure_token(self.state)

    def test_without_hard_links_a_failed_write_leaves_the_token_as_main_does(self):
        # Pins an accepted limit (#34): a fallback write that fails or is interrupted
        # leaves token, possibly empty, as main does: another start may have replaced it
        # meanwhile, so it isn't this start's to remove. The next start refuses it.
        os.makedirs(self.state)
        path, real_write = os.path.join(self.state, "token"), os.write
        for failure in (OSError(errno.EIO, "injected"), KeyboardInterrupt()):
            with self.subTest(type(failure).__name__):
                with contextlib.suppress(FileNotFoundError):
                    os.remove(path)
                linked = []

                def no_links(*args):
                    linked.append(None)
                    raise OSError(errno.ENOTSUP, "no links")

                def failing_in_the_fallback(fd, data):
                    if linked:  # the fallback's write, after the link failed
                        raise failure
                    return real_write(fd, data)

                with mock.patch.object(os, "link", no_links), \
                        mock.patch.object(os, "write", failing_in_the_fallback), \
                        self.assertRaises(type(failure)):
                    hubctl.ensure_token(self.state)
                self.assertEqual(os.path.getsize(path), 0)
                self.assertEqual([n for n in os.listdir(self.state) if ".tmp-" in n], [])
                with self.assertRaisesRegex(hubctl.HubError, "is empty; delete it and start again"):
                    hubctl.ensure_token(self.state)

    def test_a_failed_write_to_a_temporary_file_removes_it(self):
        # a temporary name is this start's alone (O_EXCL), so it is removed on failure
        os.makedirs(self.state)
        hubctl.ensure_token(self.state)  # the .gitignore, so the writes below are the token's
        for name, write in (("token", lambda: hubctl.ensure_token(self.state, fresh=True)),
                            ("hub-id", lambda: tokens.mark_made_for(self.state, "hub-id"))):
            with self.subTest(name), \
                    mock.patch.object(os, "write", side_effect=OSError(errno.EIO, "injected")), \
                    self.assertRaises(OSError):
                write()
            self.assertEqual([n for n in os.listdir(self.state) if ".tmp-" in n], [])
        self.assertFalse(os.path.exists(os.path.join(self.state, "token")))
        self.assertFalse(os.path.exists(os.path.join(self.state, "hub-id.for")))

    def test_without_hard_links_a_start_at_the_same_moment_can_read_part_of_the_token(self):
        # Pins an accepted limit (#34): in the fallback, as on main, another start can
        # read the token while it is written in place.
        os.makedirs(self.state)
        real_write, linked, seen = os.write, [], []

        def no_links(*args):
            linked.append(None)
            raise OSError(errno.ENOTSUP, "no links")

        def short_write_then_another_start_reads(fd, data):
            if linked and not seen:  # the fallback's first write
                written = real_write(fd, data[:5])
                seen.append(tokens.read_token(self.state))
                return written
            return real_write(fd, data)

        with mock.patch.object(os, "link", no_links), \
                mock.patch.object(os, "write", short_write_then_another_start_reads), \
                contextlib.redirect_stderr(io.StringIO()):
            hubctl.ensure_token(self.state)
        self.assertEqual(len(seen[0]), 5)
        self.assertEqual(len(self.token()), 24)
        self.assertTrue(self.token().startswith(seen[0]))

    def test_two_first_starts_at_once_keep_one_token(self):
        # the other start runs whole while this one writes, or puts its token in place
        # just before this one does
        for other, patched, name in (
                (hubctl.ensure_token, tokens.secrets, "token_urlsafe"),
                (lambda state: tokens._put_new_token(os.path.join(state, "token")), os, "fsync")):
            real = getattr(patched, name)
            with self.subTest(name):
                shutil.rmtree(self.state, ignore_errors=True)
                os.makedirs(self.state)
                theirs = []

                def other_start_first(*args):
                    if not theirs:
                        theirs.append(None)
                        other(self.state)
                        theirs[0] = self.token()
                    return real(*args)

                with mock.patch.object(patched, name, side_effect=other_start_first):
                    hubctl.ensure_token(self.state)
                self.assertTrue(theirs[0])
                self.assertEqual(self.token(), theirs[0])
                self.assertEqual(sorted(os.listdir(self.state)), [".gitignore", "token", "token.for"])

    def test_a_start_never_reads_the_record_half_written(self):
        # A start pauses while it makes token.for: when its file is made but empty, and
        # when it is written whole but not yet in place. Another start meanwhile still
        # reads the old record, whole, so it never takes the state for a copy and
        # replaces the token the first one serves.
        os.makedirs(self.state)
        hubctl.ensure_token(self.state)
        token = self.token()
        for where in ("write", "replace"):
            with self.subTest(pause_before=where):
                paused = os.path.join(self.root, "paused-" + where)
                go = os.path.join(self.root, "go-" + where)
                child = subprocess.Popen([sys.executable, "-c", """
import os, sys, time
sys.path.insert(0, sys.argv[1])
import hubctl
state, where, paused, go = sys.argv[2:]
real = getattr(os, where)

def pause_in_mark_made_for(*args):
    frame = sys._getframe(1)
    while frame and frame.f_code.co_name != "mark_made_for":
        frame = frame.f_back
    if frame and not os.path.exists(paused):
        open(paused, "w").close()
        deadline = time.time() + 10
        while not os.path.exists(go) and time.time() < deadline:
            time.sleep(0.01)
    return real(*args)

setattr(os, where, pause_in_mark_made_for)
hubctl.ensure_token(state)
""", os.path.dirname(os.path.abspath(hubctl.__file__)), self.state, where, paused, go])
                self.addCleanup(child.wait, 15)
                try:
                    for _ in range(1000):
                        if os.path.exists(paused) or child.poll() is not None:
                            break
                        threading.Event().wait(0.01)
                    self.assertTrue(os.path.exists(paused), "the first start never paused")
                    self.assertEqual(tokens.made_for(self.state, "token"), self.state)
                    with contextlib.redirect_stdout(io.StringIO()):
                        self.assertFalse(hubctl.ensure_token(self.state))
                finally:
                    open(go, "w").close()
                self.assertEqual(child.wait(15), 0)
                self.assertEqual(self.token(), token)
                self.assertEqual(tokens.made_for(self.state, "token"), self.state)

    def test_a_record_writer_never_touches_a_file_it_did_not_make(self):
        os.makedirs(self.state)
        for name in ("token", "hub-id"):
            with self.subTest(name):
                theirs = os.path.join(self.state, name + ".tmp-0123456789abcdef")
                with open(theirs, "wb") as f:
                    f.write(b"not the hub's\n")
                with mock.patch.object(tokens.secrets, "token_hex", return_value="0123456789abcdef"), \
                        self.assertRaises(FileExistsError):
                    tokens.mark_made_for(self.state, name)
                with open(theirs, "rb") as f:
                    self.assertEqual(f.read(), b"not the hub's\n")
                self.assertFalse(os.path.exists(os.path.join(self.state, name + ".for")))

    def test_records_are_0600_whatever_the_umask_or_an_older_mode(self):
        os.makedirs(self.state)
        old = os.umask(0o022)
        try:
            for name in ("token", "hub-id"):
                with self.subTest(name):
                    record = os.path.join(self.state, name + ".for")
                    for before in (None, 0o644):  # new, then an older 0644 record
                        if before:
                            os.chmod(record, before)
                        tokens.mark_made_for(self.state, name)
                        self.assertEqual(stat.S_IMODE(os.stat(record).st_mode), 0o600)
                        self.assertEqual(tokens.made_for(self.state, name), self.state)
        finally:
            os.umask(old)

    def test_two_starts_under_umask_0400_both_succeed(self):
        # a umask without the owner's read bit once left a replaced record write-only,
        # so the next start failed to read it. Here: existing 0600 records, then a new
        # token, under that umask
        os.makedirs(self.state)
        hubctl.ensure_token(self.state)
        tokens.mark_made_for(self.state, "hub-id")
        old = os.umask(0o400)
        try:
            for fresh in (False, False, True):  # two starts, then a copy's new token
                hubctl.ensure_token(self.state, fresh=fresh)
                tokens.mark_made_for(self.state, "hub-id")
                for name in ("token", "hub-id"):
                    record = os.path.join(self.state, name + ".for")
                    self.assertEqual(stat.S_IMODE(os.stat(record).st_mode), 0o600)
                    self.assertEqual(tokens.made_for(self.state, name), self.state)
                path = os.path.join(self.state, "token")
                self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
                self.assertEqual(len(self.token()), 24)
        finally:
            os.umask(old)

    def test_no_descriptor_stays_open_on_any_failure(self):
        # each failure between making a private file and putting it in place: the
        # error is the one raised, every descriptor opened is closed once, and no
        # temporary file is left
        os.makedirs(self.state)
        writers = (("token", hubctl.ensure_token),
                   ("hub-id", lambda state: tokens.mark_made_for(state, "hub-id")))
        for (name, write), call in itertools.product(writers, ("fchmod", "write", "fsync",
                                                               "link", "replace")):
            if not hasattr(os, call):
                continue
            with self.subTest(name, fails=call):
                for leftover in ("token", "token.for"):
                    with contextlib.suppress(FileNotFoundError):
                        os.remove(os.path.join(self.state, leftover))
                before, opened, closed = os.listdir("/dev/fd"), [], []
                real_open, real_close = os.open, os.close

                def opening(name, flags, *args, **kwargs):
                    fd = real_open(name, flags, *args, **kwargs)
                    if flags & os.O_CREAT:  # what this writes; a read closes its own
                        opened.append(fd)
                    return fd

                def closing(fd):
                    closed.append(fd)
                    return real_close(fd)

                injected = OSError(errno.EIO, "injected")
                failing = {"link": OSError(errno.EIO, "no link")}.get(call, injected)
                with mock.patch.object(os, call, side_effect=failing), \
                        mock.patch.object(os, "open", opening), \
                        mock.patch.object(os, "close", closing), \
                        contextlib.redirect_stderr(io.StringIO()):
                    try:
                        write(self.state)
                    except OSError as exc:
                        self.assertIs(exc, failing)
                self.assertEqual(os.listdir("/dev/fd"), before)
                self.assertEqual(sorted(closed), sorted(opened))
                self.assertEqual([n for n in os.listdir(self.state) if ".tmp-" in n], [])

    def test_no_fchmod_on_windows(self):
        # Windows' os.fchmod (3.13+) needs a handle that can read attributes, which a
        # write-only one can't; its modes can't say 0600 anyway
        os.makedirs(self.state)
        called = []
        with mock.patch.object(os, "name", "nt"), \
                mock.patch.object(os, "fchmod", lambda *args: called.append(args), create=True):
            hubctl.ensure_token(self.state, fresh=True)
            tokens.mark_made_for(self.state, "hub-id")
        self.assertEqual(called, [])
        self.assertEqual(len(self.token()), 24)

    def test_empty_token_file_refused(self):
        os.makedirs(self.state)
        open(os.path.join(self.state, "token"), "w").close()
        host, runner = self.host()
        code, _, err = self.start(host)
        self.assertEqual(code, 1)
        self.assertIn("is empty", err)
        self.assertIsNone(runner.argv)

    def test_launcher_passes_token_by_environment_only(self):
        os.makedirs(self.state)
        hubctl.ensure_token(self.state)
        path = os.path.join(self.state, "token")
        with mock.patch.dict(os.environ), mock.patch.object(os, "execv") as execv:
            hubctl.main(["_exec", path, hubctl.SERVE, "--port=1"])
            self.assertEqual(os.environ["PLAN_HUB_TOKEN"], self.token())
        execv.assert_called_once_with(
            sys.executable, [sys.executable, "-u", hubctl.SERVE, "--port=1"])

    def test_launcher_fails_closed_without_a_token(self):
        empty = os.path.join(self.root, "empty")
        open(empty, "w").close()
        for path in (os.path.join(self.root, "missing"), empty):
            with mock.patch.object(os, "execv") as execv, \
                    contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(hubctl.main(["_exec", path, hubctl.SERVE]), 1)
            execv.assert_not_called()

    def test_no_token_binds_loopback_and_overrides_inherited_token(self):
        host, runner = self.host()
        code, _, err = self.cli(host, "start", "--plans", self.plans,
                                "--port", str(self.port), "--no-token")
        self.assertEqual(code, 0, err)
        self.assertIn("--host=127.0.0.1", runner.argv)
        self.assertIn("--token=", runner.argv)
        self.assertNotIn("_exec", runner.argv)
        self.assertFalse(os.path.exists(os.path.join(self.state, "token")))

    def test_default_host_with_token_is_all_interfaces(self):
        host, runner = self.host()
        code, _, err = self.cli(host, "start", "--plans", self.plans, "--port", str(self.port))
        self.assertEqual(code, 0, err)
        self.assertIn("--host=0.0.0.0", runner.argv)


BLOCK = (b"# written by plan-review-hub: keep the hub's token out of git\n"
         b"/token\n/token.for\n/token.tmp-*\n")


@unittest.skipUnless(shutil.which("git"), "needs git")
class GitIgnoreTests(Case):
    """The hub creates <state>/.gitignore for its token files when there is none, and
    only ever reads one that is already there (#34). No product code runs git."""

    def start_untouched_by_git(self, host):
        path, mark = git_trap(self)
        with mock.patch.dict(os.environ, PATH=path):
            code, out, err = self.start(host)
        self.assertEqual(code, 0, err)
        self.assertFalse(os.path.exists(mark), "product code ran git")
        return out, err

    def warned(self, path):
        """Whether a start warned about path, naming the lines to add; it starts anyway."""
        with contextlib.redirect_stderr(io.StringIO()) as err:
            hubctl.ensure_token(self.state)
        self.assertTrue(self.token())
        warned = "warning: %s:" % path in err.getvalue()
        if warned:
            self.assertIn(":\n" + BLOCK.decode(), err.getvalue())
        return warned

    def read(self, path):
        with open(path, "rb") as f:
            return f.read()

    def write(self, path, data):
        with open(path, "wb") as f:
            f.write(data)

    def test_start_offers_git_no_token_file(self):
        git(self.root, "init", "-q")
        self.start_untouched_by_git(self.host()[0])
        offered = offered_to_git(self.root)
        # the state folder is in the repository, and only its token files are hidden
        for name in ("server.json", "server.log", ".gitignore"):
            self.assertIn("state/" + name, offered)
        for name in ("token", "token.for"):
            self.assertTrue(os.path.isfile(os.path.join(self.state, name)))
        self.assertEqual([p for p in offered if os.path.basename(p).startswith("token")], [])
        self.assertEqual(self.read(os.path.join(self.state, ".gitignore")), BLOCK)

    def test_the_hubs_gitignore_is_readable_by_git_whatever_the_umask(self):
        # Under umask 0400 a new .gitignore was 0244: git could not read it and offered
        # the token files. The hub adds only the owner's read and write bits.
        git(self.root, "init", "-q")
        os.makedirs(self.state)  # made first, so git can list it under any umask
        path = os.path.join(self.state, ".gitignore")
        for umask, mode in ((0o400, 0o644), (0o077, 0o600)):
            with self.subTest(umask=oct(umask)):
                for name in os.listdir(self.state):
                    os.remove(os.path.join(self.state, name))
                self.port = free_port()
                host = self.host()[0]
                old = os.umask(umask)
                try:
                    if umask == 0o077:
                        self.start_untouched_by_git(host)
                    else:  # a whole start fails on server.json under 0400 (not the token's)
                        hubctl.ensure_token(self.state)  # what start runs
                finally:
                    os.umask(old)
                self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), mode)
                offered = offered_to_git(self.root)  # git exits 0
                self.assertIn("state/.gitignore", offered)
                self.assertEqual([p for p in offered if os.path.basename(p).startswith("token")], [])

    def test_a_state_folder_at_the_project_root_hides_only_the_token_files(self):
        git(self.root, "init", "-q")
        self.state = self.root
        others = ("plans/a.md", "notes.txt", "token.txt", "tokens/x", "sub/token",
                  "sub/token.for", "token.form")
        for name in others:
            os.makedirs(os.path.dirname(os.path.join(self.root, name)), exist_ok=True)
            self.write(os.path.join(self.root, name), b"x\n")
        self.start_untouched_by_git(self.host()[0])
        offered = offered_to_git(self.root)
        for name in others + ("server.json", "server.log", ".gitignore"):
            self.assertIn(name, offered)
        ignored = {line[3:] for line in git(self.root, "status", "--porcelain", "--ignored",
                                            "-uall").splitlines() if line.startswith("!! ")}
        self.assertEqual(ignored, {"token", "token.for"})

    def test_a_project_root_gitignore_is_never_changed_and_gets_a_warning(self):
        # --state at the project root, which has its own .gitignore
        git(self.root, "init", "-q")
        self.state = self.root
        path = os.path.join(self.root, ".gitignore")
        self.write(path, b"*.log\n")
        for name in ("notes.txt", "plans/a.md"):
            self.write(os.path.join(self.root, name), b"x\n")
        host = self.host()[0]
        _, err = self.start_untouched_by_git(host)
        self.assertEqual(self.read(path), b"*.log\n")
        self.assertIn("warning: %s:" % path, err)
        self.assertIn(":\n" + BLOCK.decode(), err)
        offered = offered_to_git(self.root)
        for name in ("plans/a.md", "notes.txt", "server.json", ".gitignore", "token", "token.for"):
            self.assertIn(name, offered)
        # once the user ends it with the lines, the warning stops and git hides the token
        self.write(path, b"*.log\n" + BLOCK)
        self.assertEqual(self.cli(host, "stop")[0], 0)
        _, err = self.start_untouched_by_git(host)
        self.assertNotIn("warning", err)
        self.assertEqual(self.read(path), b"*.log\n" + BLOCK)
        offered = offered_to_git(self.root)
        self.assertNotIn("token", offered)
        self.assertNotIn("token.for", offered)
        self.assertIn("notes.txt", offered)

    def test_an_existing_token_is_kept_where_it_is_and_hidden(self):
        # as a hub before this change left it: a token, its record, no .gitignore
        os.makedirs(self.state)
        self.write(os.path.join(self.state, "token"), b"kept-from-an-older-hub\n")
        tokens.mark_made_for(self.state, "token")
        git(self.root, "init", "-q")
        self.assertIn("state/token", offered_to_git(self.root))
        _, err = self.start_untouched_by_git(self.host()[0])
        self.assertEqual(self.token(), "kept-from-an-older-hub")
        self.assertNotIn("new token", err)
        self.assertEqual(sorted(n for n in os.listdir(self.state) if n.startswith("token")),
                         ["token", "token.for"])
        self.assertNotIn("state/token", offered_to_git(self.root))

    def test_an_existing_gitignore_is_only_read(self):
        os.makedirs(self.state)
        path = os.path.join(self.state, ".gitignore")
        for before, warns in (
                (b"node_modules/\n", True),
                (b"/token\n", True),  # a rule the user has, but not the hub's lines
                (b"*.log\r\n/token\r\n/token.for\r\n/token.tmp-*\r\n", True),
                (BLOCK + b"!/token\n", True),  # a negation after the lines wins in git
                (BLOCK.replace(b"/token\n", b"/token\r\r\n", 1), True),  # git keeps one CR
                (BLOCK[:40], True),  # what a start interrupted while writing it leaves
                (b"", True),
                # the lines end it: a BOM, CRLF, no final newline, trailing blank lines
                (b"\xef\xbb\xbf" + BLOCK.replace(b"\n", b"\r\n").rstrip(b"\r\n"), False),
                (b"x\n" + BLOCK + b"\n\r\n\n", False)):
            with self.subTest(before=before):
                self.write(path, before)
                for _ in range(2):  # on every start
                    self.assertEqual(self.warned(path), warns)
                    self.assertEqual(self.read(path), before)

    def test_a_gitignore_over_1_mib_gets_a_warning_unread(self):
        # git skips a .gitignore over 100 MiB, so the hub never trusts a large one
        os.makedirs(self.state)
        path = os.path.join(self.state, ".gitignore")
        for size, warns in ((1 << 20, False), ((1 << 20) - 1, False), ((1 << 20) + 1, True)):
            with self.subTest(size=size):
                with open(path, "wb") as f:  # sparse: NULs, then the lines at the very end
                    f.truncate(size - len(BLOCK) - 1)
                    f.seek(0, os.SEEK_END)
                    f.write(b"\n" + BLOCK)
                self.assertEqual(os.path.getsize(path), size)
                with open(path, "rb") as f:
                    before = f.read()
                self.assertEqual(self.warned(path), warns)
                with open(path, "rb") as f:
                    self.assertEqual(f.read(), before)

    def test_a_gitignore_that_is_not_a_plain_file_is_never_followed_or_written(self):
        os.makedirs(self.state)
        path, outside = os.path.join(self.state, ".gitignore"), os.path.join(self.root, "outside")
        cases = [("link", lambda: os.symlink(outside, path)),
                 ("dangling link", lambda: os.symlink(outside + ".missing", path)),
                 ("folder", lambda: os.mkdir(path)),
                 ("fifo", lambda: os.mkfifo(path))]
        if os.geteuid() != 0:  # root reads whatever the mode
            cases.append(("unreadable", lambda: (self.write(path, BLOCK), os.chmod(path, 0))))
        for nofollow in (os.O_NOFOLLOW, 0):  # 0: as on Windows, which has no O_NOFOLLOW
            for kind, make in cases:
                with self.subTest(kind, O_NOFOLLOW=nofollow):
                    self.write(outside, BLOCK)  # even the right lines, through a link
                    make()
                    with mock.patch.object(os, "O_NOFOLLOW", nofollow):
                        self.assertTrue(self.warned(path))
                    self.assertEqual(self.read(outside), BLOCK)
                    self.assertFalse(os.path.lexists(outside + ".missing"))
                    if kind == "folder":
                        self.assertEqual(os.listdir(path), [])
                        os.rmdir(path)
                    else:
                        if kind == "unreadable":
                            os.chmod(path, 0o644)
                            self.assertEqual(self.read(path), BLOCK)
                        os.remove(path)

    def test_a_link_swapped_in_is_only_ever_read(self):
        # Another program replaces the path with a link to a file outside, after the
        # hub's create found a file there, or after its lstat saw a plain file. Even
        # without O_NOFOLLOW the hub at most reads through it, and never writes.
        os.makedirs(self.state)
        path, outside = os.path.join(self.state, ".gitignore"), os.path.join(self.root, "outside")
        real_open, real_lstat = os.open, os.lstat
        for nofollow in (os.O_NOFOLLOW, 0):
            for moment in ("open", "lstat"):
                with self.subTest(moment, O_NOFOLLOW=nofollow):
                    for name in (path, outside):
                        with contextlib.suppress(FileNotFoundError):
                            os.remove(name)
                    self.write(outside, b"theirs\n")
                    swapped = []

                    def swap():
                        if not swapped:
                            swapped.append(None)
                            with contextlib.suppress(FileNotFoundError):
                                os.remove(path)
                            os.symlink(outside, path)

                    def opening(name, flags, *args, **kwargs):
                        if name == path and moment == "open":
                            swap()  # just before the hub's create
                        return real_open(name, flags, *args, **kwargs)

                    def lstat(name, *args, **kwargs):
                        st = real_lstat(name, *args, **kwargs)
                        if name == path and moment == "lstat":
                            swap()  # just after the hub saw a plain file
                        return st

                    if moment == "lstat":
                        self.write(path, b"theirs\n")
                    with mock.patch.object(os, "O_NOFOLLOW", nofollow), \
                            mock.patch.object(os, "open", opening), \
                            mock.patch.object(os, "lstat", lstat):
                        self.assertTrue(self.warned(path))
                    self.assertTrue(swapped)
                    self.assertTrue(os.path.islink(path))
                    self.assertEqual(self.read(outside), b"theirs\n")

    def test_a_fifo_put_in_place_after_the_lstat_never_blocks_a_start(self):
        os.makedirs(self.state)
        path = os.path.join(self.state, ".gitignore")
        os.mkfifo(path)
        real_lstat = os.lstat
        plain = real_lstat(self.root)
        plain = os.stat_result((stat.S_IFREG | 0o644,) + tuple(plain)[1:])

        def a_plain_file_when_checked(name, *args, **kwargs):
            return plain if name == path else real_lstat(name, *args, **kwargs)

        start = threading.Thread(target=hubctl.ensure_token, args=(self.state,), daemon=True)
        with mock.patch.object(os, "lstat", a_plain_file_when_checked), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            start.start()
            start.join(5)
        blocked = start.is_alive()
        if blocked:  # let it go: a writer that closes at once gives the reader its end
            os.close(os.open(path, os.O_WRONLY | os.O_NONBLOCK))
            start.join(5)
        self.assertFalse(blocked, "the start blocked on a FIFO")
        self.assertIn("it is not a plain file", err.getvalue())

    def test_a_gitignore_replaced_while_the_hub_reads_it_is_left_alone(self):
        # an editor renames the file to a backup and saves a new one, just before the
        # hub opens it or after: the hub reads one of them and writes to neither
        os.makedirs(self.state)
        path = os.path.join(self.state, ".gitignore")
        for hook in ("open", "fstat"):
            with self.subTest(hook):
                for name in (path, path + "~"):
                    with contextlib.suppress(FileNotFoundError):
                        os.remove(name)
                self.write(path, b"old\n/token\n")
                real, saved = getattr(os, hook), []

                def save_from_an_editor(*args, **kwargs):
                    if not saved and (hook == "fstat" or args[0] == path):
                        saved.append(None)
                        os.rename(path, path + "~")
                        self.write(path, b"new\n/token\n")
                    return real(*args, **kwargs)

                with mock.patch.object(os, hook, save_from_an_editor):
                    self.assertTrue(self.warned(path))
                self.assertTrue(saved)
                self.assertEqual(self.read(path + "~"), b"old\n/token\n")
                self.assertEqual(self.read(path), b"new\n/token\n")

    def test_a_new_gitignore_is_written_whole_or_warned_about(self):
        os.makedirs(self.state)
        path = os.path.join(self.state, ".gitignore")
        real_write, real_open, real_close, made = os.write, os.open, os.close, []

        def disk_full(fd, data):
            raise OSError(errno.ENOSPC, "No space left on device")

        def opening(name, *args, **kwargs):
            fd = real_open(name, *args, **kwargs)
            if name == path:
                made.append(fd)
            return fd

        def closing(fd):
            if fd in made:  # its number can be reused for the token's files
                made.remove(fd)
            return real_close(fd)

        for kind, write, after in (("one byte at a time", lambda fd, data: real_write(fd, data[:1]),
                                    BLOCK),
                                   ("nothing written", lambda fd, data: 0, b""),
                                   ("disk full", disk_full, b"")):
            with self.subTest(kind):
                with contextlib.suppress(FileNotFoundError):
                    os.remove(path)
                made.clear()  # only the .gitignore's writes: the token's are not this test's
                only_its = lambda fd, data, w=write: (w if fd in made else real_write)(fd, data)  # noqa: E731
                with mock.patch.object(os, "open", opening), mock.patch.object(os, "close", closing), \
                        mock.patch.object(os, "write", only_its):
                    self.assertEqual(self.warned(path), after != BLOCK)
                self.assertEqual(self.read(path), after)
                # the next start never finishes a file it did not just make: it warns
                self.assertEqual(self.warned(path), after != BLOCK)
                self.assertEqual(self.read(path), after)

    def test_no_token_writes_no_gitignore(self):
        code, _, err = self.start(self.host()[0], "--no-token")
        self.assertEqual(code, 0, err)
        self.assertFalse(os.path.exists(os.path.join(self.state, ".gitignore")))


class IsolationTests(Case):
    def test_the_suite_ignores_this_machines_settings(self):
        """prh.config reads PLAN_HUB_* settings: this machine's may not reach the
        tests."""
        env = dict(os.environ, PLAN_HUB_PORT="not-a-port", PLAN_HUB_HOST="192.0.2.1")
        result = subprocess.run(
            [sys.executable, "-m", "unittest", "test_hubctl.ListenTests.test_defaults"],
            cwd=os.path.dirname(os.path.abspath(__file__)), env=env, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, universal_newlines=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stdout)


class ListenTests(Case):
    """hubctl start reads host and port in serve.py's order: flag, environment,
    config file, then its own defaults."""

    def config(self, **values):
        with open(os.path.join(self.root, "plan-review-hub.config.json"), "w") as f:
            json.dump(values, f)

    def test_defaults(self):
        self.assertEqual(hubctl.listen_on(None, None, True), ("0.0.0.0", 8770))
        self.assertEqual(hubctl.listen_on(None, None, False), ("127.0.0.1", 8770))
        self.config(host=None, port=None)
        self.assertEqual(hubctl.listen_on(None, None, True), ("0.0.0.0", 8770))

    def test_flag_then_environment_then_config(self):
        self.config(host="10.0.0.3", port=18803)
        self.assertEqual(hubctl.listen_on(None, None, True), ("10.0.0.3", 18803))
        self.assertEqual(hubctl.listen_on(None, None, False), ("10.0.0.3", 18803))
        with mock.patch.dict(os.environ, {"PLAN_HUB_HOST": "10.0.0.2", "PLAN_HUB_PORT": "18802"}):
            self.assertEqual(hubctl.listen_on(None, None, True), ("10.0.0.2", 18802))
            self.assertEqual(hubctl.listen_on("10.0.0.1", 18801, True), ("10.0.0.1", 18801))
            self.assertEqual(hubctl.listen_on("10.0.0.1", None, True), ("10.0.0.1", 18802))

    def test_bad_values_are_refused(self):
        for env, config, expected in (({"PLAN_HUB_PORT": "http"}, {}, "PLAN_HUB_PORT"),
                                      ({"PLAN_HUB_PORT": "0"}, {}, "from 1 to 65535"),
                                      ({}, {"port": "8770"}, "from 1 to 65535"),
                                      ({}, {"port": True}, "from 1 to 65535"),
                                      ({}, {"port": 70000}, "from 1 to 65535"),
                                      ({}, {"host": 5}, "must be a string")):
            with self.subTest(env=env, config=config), mock.patch.dict(os.environ, env):
                self.config(**config)
                with self.assertRaises(hubctl.HubError) as caught:
                    hubctl.listen_on(None, None, True)
                self.assertIn(expected, str(caught.exception))

    def test_only_the_winning_port_is_parsed(self):
        self.config(port="not-a-port")
        with mock.patch.dict(os.environ, {"PLAN_HUB_PORT": "18802"}):
            self.assertEqual(hubctl.listen_on(None, None, True)[1], 18802)
        with mock.patch.dict(os.environ, {"PLAN_HUB_PORT": "http"}):
            self.assertEqual(hubctl.listen_on(None, 18801, True)[1], 18801)
            host, runner = self.host()
            code, _, err = self.start(host)  # passes --port
            self.assertEqual(code, 0, err)
            self.assertIn("--port=%d" % self.port, runner.argv)

    def test_start_launches_with_the_configured_address(self):
        self.config(host="127.0.0.1", port=1)
        host, runner = self.host()
        with mock.patch.dict(os.environ, {"PLAN_HUB_PORT": str(self.port)}):
            code, _, err = self.cli(host, "start", "--plans", self.plans)
        self.assertEqual(code, 0, err)
        self.assertIn("--host=127.0.0.1", runner.argv)
        self.assertIn("--port=%d" % self.port, runner.argv)
        self.assertEqual((self.info()["host"], self.info()["port"]), ("127.0.0.1", self.port))
        code, _, err = self.cli(host, "start", "--plans", self.plans, "--port", "0")
        self.assertEqual(code, 1)
        self.assertIn("from 1 to 65535", err)


class LifecycleTests(Case):
    def test_server_json_round_trip(self):
        host, runner = self.host()
        previous = os.getcwd()
        os.chdir(self.root)
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                code = hubctl.main(["start", "--plans", "plans", "--state", "state",
                                    "--port", str(self.port), "--title", "T"], host=host)
        finally:
            os.chdir(previous)
        self.assertEqual(code, 0)
        info = hubctl.load_info(self.state)
        self.assertEqual(info, self.info())
        self.assertEqual(
            (info["pid"], info["port"], info["host"], info["url"], info["supervisor"],
             info["python"], info["version"]),
            (runner.pid, self.port, "0.0.0.0", "http://127.0.0.1:%d/" % self.port,
             "launchd", sys.executable, hubctl.VERSION))
        self.assertTrue(info["label"] and info["started_at"])
        self.assertEqual((info["args"]["plans"], info["args"]["state"]),
                         (self.plans, self.state))

    def test_status_ok_then_unhealthy_when_pid_is_dead(self):
        host, runner = self.host()
        self.start(host)
        code, out, _ = self.cli(host, "status")
        self.assertEqual(code, 0)
        self.assertIn("health:     ok\nversion:    1.0.0\nuptime:     5s\nplans:      2\n", out)
        runner.pid = DEAD_PID  # healthz still answers: a listening port is not enough
        code, out, _ = self.cli(host, "status")
        self.assertEqual(code, 1)
        self.assertIn("process is not running", out)

    def test_status_unhealthy_when_healthz_fails(self):
        host, runner = self.host()
        self.start(host)
        for fake, expected in (({"status": 503}, "HTTP 503"),
                               ({"body": b'{"status":"no"}'}, "did not report"),
                               ({"body": b"<html>"}, "did not report"),
                               ({"token": "someone-else"}, "did not accept the token"),
                               (None, "unreachable")):
            runner.server.close() if runner.server else None
            runner.server = Healthz(self.port, **fake) if fake is not None else None
            code, out, _ = self.cli(host, "status")
            self.assertEqual(code, 1)
            self.assertIn(expected, out)

    def test_status_fails_when_the_token_file_is_missing_or_blank(self):
        host, runner = self.host()
        self.start(host)
        path = os.path.join(self.state, "token")
        for blank in (True, False):
            with self.subTest(blank=blank):
                if blank:
                    with open(path, "w") as f:
                        f.write("\n")
                else:
                    os.remove(path)
                code, out, _ = self.cli(host, "status")
                self.assertEqual(code, 1)
                self.assertIn("health:     FAILED, token file is missing", out)
                self.assertIn("hubctl restart", out)

    def test_healthz_cookie_is_encoded_like_the_browsers(self):
        server = Healthz(token="a%20b%3Bc%22%E2%82%AC%0Ad")
        self.addCleanup(server.close)
        self.assertIsNone(hubctl.healthz("127.0.0.1", server.port, 'a b;c"\u20ac\nd')[0])

    def test_status_without_server_json(self):
        code, out, _ = self.cli(self.host()[0], "status")
        self.assertEqual(code, 1)
        self.assertIn("not running", out)

    def test_windows_is_refused_with_the_server_command(self):
        # Windows has no os.getuid; a4f3562's quickstart ran serve.py, which still works there
        saved = os.getuid
        del os.getuid
        try:
            host = hubctl.Host(platform="win32", home=self.home)
        finally:
            os.getuid = saved
        for command in ("start", "status", "url", "stop"):
            with self.subTest(command=command):
                code, _, err = self.cli(host, command)
                self.assertEqual(code, 1)
                self.assertIn("serve.py --plans", err)
        self.assertFalse(os.path.exists(self.state))

    def test_refuses_when_a_healthy_hub_is_running(self):
        host, runner = self.host()
        self.start(host)
        before = len(runner.commands)
        code, _, err = self.start(host)
        self.assertEqual(code, 1)
        self.assertIn("healthy hub already runs", err)
        self.assertIn("http://127.0.0.1:%d/" % self.port, err)
        self.assertEqual([c[:2] for c in runner.commands[before:]], [["launchctl", "list"]])
        code, _, err = self.start(host, "--force")
        self.assertEqual(code, 0, err)

    def test_plain_start_keeps_a_running_but_unhealthy_hub(self):
        host, runner = self.host()
        self.start(host)
        runner.server.close()
        runner.server = Healthz(self.port, status=503)
        before = len(runner.commands)
        code, _, err = self.start(host)
        self.assertEqual(code, 1)
        self.assertIn("unhealthy", err)
        self.assertIn("HTTP 503", err)
        self.assertEqual([c[:2] for c in runner.commands[before:]], [["launchctl", "list"]])
        code, _, err = self.start(host, "--force")
        self.assertEqual(code, 0, err)
        runner.close()  # no process left: a plain start may replace it
        code, _, err = self.start(host)
        self.assertEqual(code, 0, err)

    def test_a_copied_state_dir_cannot_control_the_original_hub(self):
        host, runner = self.host()
        self.start(host)
        original, label = self.state, self.info()["label"]
        self.state = os.path.join(self.root, "copy")
        shutil.copytree(original, self.state)
        before = len(runner.commands)
        for command in ("stop", "restart", "status", "url"):
            with self.subTest(command):
                code, out, err = self.cli(host, command)
                self.assertEqual((code, out), (1, ""))
                self.assertIn("refusing to act", err)
                self.assertIn(original, err)
        self.assertEqual(runner.commands[before:], [])
        other, second = self.host()
        self.port = free_port()
        code, out, err = self.start(other)
        self.assertEqual(code, 0, err)
        self.assertIn("ignoring a stale file", out)
        self.assertNotIn(label, " ".join(map(" ".join, second.commands)))
        self.assertEqual(self.info()["label"], hubctl.label_for(self.state, "launchd"))
        self.assertIsNotNone(runner.argv)
        # the copy's token would also open the original hub, so it is replaced
        self.assertIn("new token for this copied state directory", out)
        with open(os.path.join(original, "token"), encoding="utf-8") as f:
            self.assertNotEqual(self.token(), f.read().strip())

    def test_a_stopped_state_dir_copied_elsewhere_gets_its_own_token(self):
        host, runner = self.host()
        self.start(host)
        self.cli(host, "stop")  # removes server.json; the token stays
        original = self.state
        self.state = os.path.join(self.root, "copy")
        shutil.copytree(original, self.state)
        self.port = free_port()
        code, out, err = self.start(host)
        self.assertEqual(code, 0, err)
        self.assertIn("new token for this copied state directory", out)
        with open(os.path.join(original, "token"), encoding="utf-8") as f:
            self.assertNotEqual(self.token(), f.read().strip())
        # restarting the original keeps its token (and the reviewer's cookie)
        before = self.token()
        self.state = original
        token = self.token()
        self.cli(host, "start", "--plans", self.plans, "--port", str(free_port()))
        self.assertEqual(self.token(), token)
        self.assertNotEqual(before, token)

    def test_a_state_dir_ending_in_a_space_keeps_its_token(self):
        self.state = os.path.join(self.root, "state ")
        host, runner = self.host()
        self.assertEqual(self.start(host)[0], 0)
        token = self.token()
        self.cli(host, "stop")
        code, out, err = self.start(host)
        self.assertEqual(code, 0, err)
        self.assertNotIn("new token", out)
        self.assertEqual(self.token(), token)

    def test_a_made_for_record_round_trips_any_path(self):
        for name in ("state\r", "state\r\n", "state ", "st\rate"):
            with self.subTest(name=name):
                state = os.path.join(self.root, name)
                os.makedirs(state)
                tokens.mark_made_for(state, "token")
                self.assertEqual(tokens.made_for(state, "token"), state)
        # records written before: with or without the newline
        for text in (self.state + "\n", self.state):
            with self.subTest(text=text):
                os.makedirs(self.state, exist_ok=True)
                with open(os.path.join(self.state, "token.for"), "w", encoding="utf-8") as f:
                    f.write(text)
                self.assertEqual(tokens.made_for(self.state, "token"), self.state)

    def test_a_foreign_label_is_refused(self):
        host, runner = self.host()
        self.start(host)
        info = self.info()
        info["label"] = "com.example.other"
        hubctl.save_info(self.state, info)
        before = len(runner.commands)
        code, _, err = self.cli(host, "stop")
        self.assertEqual(code, 1)
        self.assertIn("refusing to act", err)
        self.assertEqual(runner.commands[before:], [])

    def test_refuses_a_taken_port(self):
        other = Healthz()  # even one that answers healthz
        self.addCleanup(other.close)
        self.port = other.port
        host, runner = self.host()
        code, _, err = self.start(host)
        self.assertEqual(code, 1)
        self.assertIn("already in use", err)
        self.assertEqual(runner.commands, [])
        self.assertFalse(os.path.exists(os.path.join(self.state, "server.json")))

    def test_failed_start_leaves_nothing_behind(self):
        host, runner = self.host(timeout=0.3, serves=False)
        code, _, err = self.start(host, "--persist")
        self.assertEqual(code, 1)
        self.assertIn("did not become healthy", err)
        self.assertIsNone(runner.argv)
        self.assertEqual(os.listdir(os.path.join(self.home, "Library", "LaunchAgents")), [])
        self.assertFalse(os.path.exists(os.path.join(self.state, "server.json")))

    def test_stop_removes_server_json(self):
        host, runner = self.host()
        self.start(host)
        label = self.info()["label"]
        code, out, _ = self.cli(host, "stop")
        self.assertEqual((code, out), (0, "stopped\n"))
        self.assertIn(["launchctl", "remove", label], runner.commands)
        self.assertFalse(os.path.exists(os.path.join(self.state, "server.json")))
        self.assertIn("not running", self.cli(host, "stop")[1])

    def test_stop_keeps_persisted_unit_until_asked(self):
        for platform in ("darwin", "linux"):
            with self.subTest(platform):
                host, runner = self.host(platform, systemd=True)
                self.assertEqual(self.start(host, "--persist")[0], 0)
                unit = hubctl.unit_path(host, self.info())
                self.assertIn("starts again at next login", self.cli(host, "stop")[1])
                self.assertTrue(os.path.exists(unit))
                self.assertIn("persisted", self.cli(host, "status")[1])
                self.assertEqual(self.cli(host, "stop", "--persist")[1], "stopped\n")
                self.assertFalse(os.path.exists(unit))
                self.assertFalse(os.path.exists(os.path.join(self.state, "server.json")))

    def test_restart_reuses_saved_arguments(self):
        host, runner = self.host()
        self.start(host, "--title", "Mine")
        first, token = list(runner.argv), self.token()
        os.remove(os.path.join(self.state, "token"))  # token rotation
        code, _, err = self.cli(host, "restart")
        self.assertEqual(code, 0, err)
        self.assertEqual(runner.argv, first)
        self.assertNotEqual(self.token(), token)
        self.cli(host, "stop")
        self.assertIn("nothing to restart", self.cli(host, "restart")[2])


class ServeLogTests(Case):
    def test_serve_never_logs_a_query_string(self):
        log = os.path.join(self.root, "server.log")
        with open(log, "wb") as out:
            proc = subprocess.Popen(
                [sys.executable, "-u", hubctl.SERVE, "--plans=" + self.plans,
                 "--state=" + self.state, "--port=%d" % self.port, "--host=127.0.0.1",
                 "--token=x"], stdout=out, stderr=out)
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)
        self.assertTrue(hubctl.wait_for(
            lambda: hubctl.healthz("127.0.0.1", self.port, "x")[0] is None, 10))
        # A served link, a refused one, and a malformed line (logged as an error).
        for line, status in (("GET /?token=x HTTP/1.1", b" 302 "),
                             ("GET /?token=wrong HTTP/1.1", b" 401 "),
                             ("GET /?token=x y HTTP/1.1", b"400")):
            with socket.create_connection(("127.0.0.1", self.port), timeout=5) as sock:
                sock.sendall((line + "\r\nConnection: close\r\n\r\n").encode("ascii"))
                self.assertIn(status, b"".join(iter(lambda: sock.recv(65536), b"")))
        # A reviewer pastes a review link into notes: the submitted text is never logged.
        pasted = "see http://hub/?token=x"
        for path, form in (("/anno-feedback-add", {"page": "p", "comment": pasted}),
                           ("/anno-removed-add", {"page": "p", "id": "r_1", "text": pasted,
                                                  "reason": pasted}),
                           ("/anno-removed-edit", {"page": "p", "id": "r_1", "reason": pasted})):
            body = urllib.parse.urlencode(form).encode("utf-8")
            conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
            conn.request("POST", path, body, {"Cookie": "prh_token=x",
                                              "Content-Type": "application/x-www-form-urlencoded"})
            self.assertEqual(conn.getresponse().status, 200, path)
            conn.close()
        proc.kill()
        proc.wait()
        with open(log, encoding="utf-8") as f:
            text = f.read()
        self.assertIn("[annotation] ", text)
        self.assertNotIn("r_1", text)  # caller-supplied ids stay out of the log
        self.assertIn('"GET / HTTP/1.1" 302', text)
        self.assertIn("code 400", text)
        self.assertNotIn("token=", text)


class RealHubTests(Case):
    def test_exec_launch_and_status_against_the_real_server(self):
        os.makedirs(self.state)
        hubctl.ensure_token(self.state)
        token = self.token()
        with open(os.path.join(self.root, "server.log"), "wb") as out:
            proc = subprocess.Popen(
                hubctl.serve_command({"plans": self.plans, "state": self.state, "port": self.port,
                                      "host": "127.0.0.1", "token": True}),
                stdout=out, stderr=out)
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)
        self.assertTrue(hubctl.wait_for(
            lambda: hubctl.healthz("127.0.0.1", self.port, token)[0] is None, 10))
        args = subprocess.run(["ps", "-ww", "-o", "args=", "-p", str(proc.pid)],
                              capture_output=True, text=True, check=True).stdout
        self.assertIn("--state=" + self.state, args)
        self.assertNotIn(token, args)
        details = hubctl.healthz("127.0.0.1", self.port, token)[1]
        self.assertEqual((details["version"], details["plans"]), (hubctl.VERSION, 0))
        # a public healthz must not make a hub with another token look healthy
        self.assertIn("did not accept the token",
                      hubctl.healthz("127.0.0.1", self.port, "stale")[0])


class OutputTests(Case):
    def test_url_and_lan(self):
        host, _ = self.host()
        with mock.patch.object(hubctl, "lan_ip", return_value="192.0.2.7"):
            self.start(host)
            out = self.cli(host, "url")[1]
            self.assertEqual(out, "local: http://127.0.0.1:%d/?token=%s\n"
                             % (self.port, self.token()))
            self.cli(host, "stop")
            self.cli(host, "start", "--plans", self.plans, "--port", str(self.port))
            out = self.cli(host, "url")[1]
            self.assertIn("lan:   http://192.0.2.7:%d/?token=%s" % (self.port, self.token()), out)

    def test_logs_show_the_tail_with_tokens_redacted(self):
        os.makedirs(self.state)
        with open(os.path.join(self.state, "server.log"), "w") as f:
            f.write('old\n"GET /?token=s3cret&x=1 HTTP/1.1" 200\nlast\n')
        code, out, _ = self.cli(self.host()[0], "logs", "-n", "2")
        self.assertEqual(code, 0)
        self.assertEqual(out, '"GET /?token=REDACTED&x=1 HTTP/1.1" 200\nlast\n')


if __name__ == "__main__":
    unittest.main()
