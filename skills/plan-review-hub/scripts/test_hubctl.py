#!/usr/bin/env python3
"""Unit tests for hubctl. A fake supervisor records every command, so no real
service is ever launched; a tiny in-process http.server stands in for the hub."""
from __future__ import annotations

import atexit
import contextlib
import errno
import http.server
import io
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
# The per-user token folder (prh/tokens.py) is a temporary one for this file and every
# process it starts; each test also gets its own (Case.setUp). This user's is never used.
_USER = tempfile.mkdtemp(prefix="prh-test-user-")
atexit.register(shutil.rmtree, _USER, True)
os.environ.update(XDG_STATE_HOME=os.path.join(_USER, "state"), HOME=os.path.join(_USER, "home"),
                  LOCALAPPDATA=os.path.join(_USER, "local"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hubctl  # noqa: E402
import prh.config  # noqa: E402
from prh import tokens  # noqa: E402
from prh.handler import HubServer  # noqa: E402  (binds without a name lookup)

DEAD_PID = 999999999


def git(cwd, *args):
    """git as an observer only (no code under test runs it), with none of this
    machine's settings."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(HOME=cwd, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    return subprocess.run(["git", "-c", "maintenance.auto=false"] + list(args), cwd=cwd, env=env,
                          check=True, stdout=subprocess.PIPE, universal_newlines=True).stdout


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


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
        # this user's folders, outside the project (self.root holds the state folder)
        user = tempfile.TemporaryDirectory(prefix="prh-test-user-")
        self.addCleanup(user.cleanup)
        self.user = os.path.realpath(user.name)
        self.xdg = os.path.join(self.user, "state")
        env = mock.patch.dict(os.environ, XDG_STATE_HOME=self.xdg, HOME=os.path.join(self.user, "home"),
                              LOCALAPPDATA=os.path.join(self.user, "local"))
        env.start()
        self.addCleanup(env.stop)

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

    def token_path(self, state=None):
        """Where the token for state (self.state by default) is kept."""
        with open(os.path.join(state or self.state, "hub-id"), encoding="utf-8") as f:
            return os.path.join(self.xdg, "plan-review-hub", f.read().strip(), "token")

    def only(self, runner, *prefix):
        found = [c for c in runner.commands if c[:len(prefix)] == list(prefix)]
        self.assertEqual(len(found), 1, runner.commands)
        return found[0]


class CommandTests(Case):
    def hub_argv(self, tail):
        self.assertEqual(tail[:6], [sys.executable, "-u", hubctl.HUBCTL, "_exec",
                                    self.token_path(), hubctl.SERVE])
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
            self.assertEqual(hubctl.ensure_token(self.state), self.token_path())
        finally:
            os.umask(old)
        path = self.token_path()
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        for folder in (os.path.dirname(path), os.path.dirname(os.path.dirname(path))):
            self.assertEqual(stat.S_IMODE(os.stat(folder).st_mode), 0o700)
        token = self.token()
        self.assertEqual(len(token), 24)
        os.chmod(path, 0o644)
        os.chmod(os.path.dirname(path), 0o755)
        hubctl.ensure_token(self.state)
        self.assertEqual(self.token(), token)
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.dirname(path)).st_mode), 0o700)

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
        path = hubctl.ensure_token(self.state)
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


class ProjectCase(Case):
    def project(self):
        """A git repository holding the plans and the state folder."""
        if not shutil.which("git"):
            self.skipTest("git is not installed")
        project = os.path.join(self.root, "project")
        self.plans = os.path.join(project, "plans")
        self.state = os.path.join(project, ".planning-hub")
        os.makedirs(self.plans)
        git(project, "init", "-q")
        return project

    def assert_no_token_in(self, project, token):
        listed = git(project, "status", "--porcelain", "--ignored", "--untracked-files=all")
        self.assertIn(".planning-hub/hub-id", listed)  # git does see the state folder
        names = [os.path.basename(line[3:]) for line in listed.splitlines() if line[:2] != " D"]
        self.assertFalse({"token", "token.for"} & set(names), listed)
        for folder, dirs, files in os.walk(project):
            dirs[:] = [d for d in dirs if d != ".git"]
            for name in files:
                with open(os.path.join(folder, name), "rb") as f:
                    self.assertNotIn(token.encode("ascii"), f.read(), name)

    def two_first_starts(self, legacy):
        """A real second process chooses the hub id while this one waits to; both must
        end with the same id, folder and token."""
        os.makedirs(self.state)
        if legacy:
            with open(os.path.join(self.state, "token"), "w", encoding="utf-8") as f:
                f.write("an-old-token-0123456789\n")
        paused, go = os.path.join(self.root, "paused"), os.path.join(self.root, "go")
        child = subprocess.Popen(
            [sys.executable, "-c", """if 1:
                import os, sys, time
                sys.path.insert(0, sys.argv[1])
                from prh import tokens
                real = tokens._write
                def write(path, *args, **kw):
                    if os.path.basename(path) == "hub-id":  # about to publish its id
                        open(sys.argv[3], "w").close()
                        end = time.monotonic() + 30
                        while not os.path.exists(sys.argv[4]) and time.monotonic() < end:
                            time.sleep(0.01)
                    return real(path, *args, **kw)
                tokens._write = write
                print(tokens.ensure_token(sys.argv[2], say=lambda line: None))
                """, os.path.dirname(os.path.abspath(__file__)), self.state, paused, go],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True)
        self.addCleanup(child.wait)
        self.addCleanup(child.kill)
        self.assertTrue(hubctl.wait_for(lambda: os.path.exists(paused), 30))
        mine = []
        here = threading.Thread(target=lambda: mine.append(tokens.ensure_token(self.state, say=lambda line: None)))
        here.start()
        here.join(0.5)  # this start now waits (or, unguarded, publishes its own id)
        open(go, "w").close()
        out = child.communicate(timeout=30)[0]
        here.join(30)
        self.assertEqual(child.returncode, 0, out)
        self.assertEqual(mine, [out.splitlines()[-1]])  # one id, one folder
        self.assertEqual(mine[0], self.token_path())
        self.assertEqual(len(self.token()), 23 if legacy else 24)
        if legacy:
            self.assertEqual(self.token(), "an-old-token-0123456789")


class OutsideTests(ProjectCase):
    """The token is kept in a folder of this user's outside every project (#34)."""

    def test_start_in_a_git_project_leaves_no_token_there(self):
        project = self.project()
        host, runner = self.host()
        code, out, err = self.start(host)
        self.assertEqual(code, 0, err)
        token = self.token()
        self.assertTrue(token)
        self.assert_no_token_in(project, token)
        self.assertEqual(self.info()["token_file"], self.token_path())
        self.assertIn("token file: %s\n" % self.token_path(), self.cli(host, "status")[1])
        self.assertEqual(self.cli(host, "url")[1],
                         "local: http://127.0.0.1:%d/?token=%s\n" % (self.port, token))

    def test_the_folder_is_XDG_STATE_HOME_then_the_home_folder(self):
        home = os.environ["HOME"]  # a temporary one (setUp)
        default = os.path.join(home, ".local", "state", "plan-review-hub")
        for value in (self.xdg, None, "", "relative/state", "~/state"):
            with self.subTest(XDG_STATE_HOME=value):
                os.environ.pop("XDG_STATE_HOME", None)
                if value is not None:
                    os.environ["XDG_STATE_HOME"] = value
                self.assertEqual(tokens.user_folder(), os.path.join(self.xdg, "plan-review-hub")
                                 if value == self.xdg else default)
        del os.environ["XDG_STATE_HOME"]
        os.makedirs(self.state)
        self.assertEqual(tokens.ensure_token(self.state),
                         os.path.join(default, tokens.hub_id(self.state), "token"))
        # no home folder: never a relative path, which would be inside the project
        with mock.patch.object(os.path, "expanduser", return_value="~"):
            with self.assertRaisesRegex(hubctl.HubError, "set XDG_STATE_HOME or HOME"):
                tokens.user_folder()
        self.assertFalse(os.path.exists(self.xdg))

    def test_windows_needs_a_full_LOCALAPPDATA(self):
        with mock.patch.object(sys, "platform", "win32"):
            for value in ("C:\\Users\\me\\AppData\\Local", "\\\\server\\share\\me", "\\\\server\\share"):
                with self.subTest(LOCALAPPDATA=value), mock.patch.dict(os.environ, LOCALAPPDATA=value):
                    self.assertEqual(tokens.user_folder(), value + "\\plan-review-hub")
            # Python 3.9 calls a \rooted path absolute, but it has no drive
            # a share needs both its parts; the check is the same on every Python version
            for value in ("\\rooted\\folder", "relative\\folder", "/posix/folder", "\\\\server",
                          "\\\\server\\", "//server/", "\\\\\\share"):
                with self.subTest(LOCALAPPDATA=value), mock.patch.dict(os.environ, LOCALAPPDATA=value):
                    with self.assertRaisesRegex(hubctl.HubError, "LOCALAPPDATA to a full path with a drive"):
                        tokens.user_folder()
            del os.environ["LOCALAPPDATA"]
            with mock.patch.object(os.path, "expanduser", return_value="C:\\Users\\me"):
                self.assertEqual(tokens.user_folder(), "C:\\Users\\me\\AppData\\Local\\plan-review-hub")
            with self.assertRaisesRegex(hubctl.HubError, "LOCALAPPDATA"):  # HOME here is a POSIX path
                tokens.user_folder()

    def test_a_state_folder_without_a_hub_id_gets_one(self):
        os.makedirs(self.state)
        path = tokens.ensure_token(self.state)
        with open(os.path.join(self.state, "hub-id"), encoding="utf-8") as f:
            self.assertRegex(f.read(), r"\A[0-9a-f]{16}\Z")
        self.assertEqual(tokens.made_for(self.state, "hub-id"), self.state)
        self.assertEqual(path, self.token_path())
        self.assertEqual(tokens.made_for(os.path.dirname(path), "token"), self.state)

    def test_a_hub_id_that_is_not_a_plain_name_is_refused(self):
        os.makedirs(self.state)
        path = os.path.join(self.state, "hub-id")
        for bad in ("../../escape", "a/b", "", ".", "..", "0123456789ABCDEF", "0123456789abcde/",
                    " 0123456789abcdef", "0123456789abcdef ", "0123456789abcdef\n\n",
                    "0123456789abcdef\r\n", "\n0123456789abcdef"):
            for bound in (True, False):  # without a record it is refused too, not replaced
                with self.subTest(hub_id=bad, bound=bound):
                    with open(path, "w", encoding="utf-8", newline="") as f:
                        f.write(bad)
                    if bound:
                        tokens.mark_made_for(self.state, "hub-id")
                    else:
                        os.remove(path + ".for")
                    host, runner = self.host()
                    code, _, err = self.start(host)
                    self.assertEqual(code, 1)
                    self.assertIn("not a hub id; delete it and start again", err)
                    self.assertIsNone(runner.argv)
                    self.assertFalse(os.path.exists(self.xdg))
                    with open(path, encoding="utf-8", newline="") as f:
                        self.assertEqual(f.read(), bad)
        with open(path, "w", encoding="utf-8") as f:
            f.write("0123456789abcdef\n")  # one newline, as an editor leaves it
        tokens.mark_made_for(self.state, "hub-id")
        self.assertEqual(tokens.ensure_token(self.state),
                         os.path.join(self.xdg, "plan-review-hub", "0123456789abcdef", "token"))

    def test_two_state_folders_never_share_a_token(self):
        host, runner = self.host()
        self.assertEqual(self.start(host)[0], 0)
        first, first_token, first_path = self.state, self.token(), self.token_path()
        # a second state folder that claims the same hub id as its own
        self.state = os.path.join(self.root, "other")
        os.makedirs(self.state)
        shutil.copy(os.path.join(first, "hub-id"), self.state)
        tokens.mark_made_for(self.state, "hub-id")
        self.port = free_port()
        code, out, err = self.start(self.host()[0])
        self.assertEqual(code, 0, err)
        self.assertIn(tokens.COPIED, out)
        self.assertNotEqual(self.token_path(), first_path)
        self.assertNotEqual(self.token(), first_token)
        self.assertEqual(tokens.read_token(first), first_token)
        self.assertEqual(tokens.made_for(os.path.dirname(first_path), "token"), first)
        self.assertEqual(tokens.made_for(os.path.dirname(self.token_path()), "token"), self.state)

    def test_an_old_token_that_is_a_link_or_a_folder_is_not_followed(self):
        outside = os.path.join(self.root, "outside")
        with open(outside, "w", encoding="utf-8") as f:
            f.write("outside-the-project\n")
        old = os.path.join(self.state, "token")
        for make in (lambda: os.symlink(outside, old), lambda: os.mkdir(old)):
            with self.subTest(make=make):
                os.makedirs(self.state, exist_ok=True)
                make()
                host, runner = self.host()
                code, _, err = self.start(host)
                self.assertEqual(code, 1)
                self.assertIn("is a link or not a file; it is not followed", err)
                self.assertIsNone(runner.argv)
                self.assertTrue(os.path.islink(old) or os.path.isdir(old))
                with open(outside, encoding="utf-8") as f:
                    self.assertEqual(f.read(), "outside-the-project\n")
                self.assertFalse(os.path.exists(self.xdg))
                os.remove(old) if os.path.islink(old) else os.rmdir(old)

    def test_no_code_path_runs_git(self):
        project = self.project()
        ran = []
        real = subprocess.Popen.__init__

        def record(popen, args, *rest, **kw):
            ran.append(args)
            return real(popen, args, *rest, **kw)
        host, runner = self.host()
        with mock.patch.object(subprocess.Popen, "__init__", record):
            for command in ("start", "status", "url", "restart", "stop"):
                code, _, err = (self.start(host) if command == "start" else self.cli(host, command))
                self.assertEqual(code, 0, err)
        self.assertFalse([a for a in ran if "git" in os.path.basename(str(a[0] if isinstance(a, list) else a))], ran)
        self.assertTrue(os.path.isdir(os.path.join(project, ".git")))

    def test_a_token_folder_inside_the_project_is_refused(self):
        project = self.project()
        inside = os.path.join(project, "inside")
        os.makedirs(inside)
        os.symlink(inside, os.path.join(self.user, "link"))  # outside, but resolves inside
        outside_plans = os.path.join(self.root, "plans-elsewhere")
        os.makedirs(outside_plans)
        cases = {"in the project": (inside, self.plans),
                 "through a link": (os.path.join(self.user, "link"), self.plans),
                 "in the plans folder": (os.path.join(outside_plans, "state"), outside_plans)}
        if os.path.exists(project.upper()):  # a case-insensitive volume
            cases["spelt in other case"] = (os.path.join(project.upper(), "INSIDE"), self.plans)
        for label, (xdg, plans) in cases.items():
            with self.subTest(label), mock.patch.dict(os.environ, XDG_STATE_HOME=xdg):
                self.plans = plans
                host, runner = self.host()
                code, _, err = self.start(host)
                self.assertEqual(code, 1)
                self.assertIn("where it could be committed; set XDG_STATE_HOME to a folder "
                              "outside the project", err)
                self.assertIsNone(runner.argv)
                self.assertFalse(os.path.exists(os.path.join(inside, "plan-review-hub")))
                self.assertFalse(os.path.exists(os.path.join(outside_plans, "state")))

    def test_a_home_folder_that_is_a_git_checkout_is_refused(self):
        # the known exception: a project without .git of its own inside it is that checkout
        home = os.environ["HOME"]
        os.makedirs(os.path.join(home, ".git"))
        del os.environ["XDG_STATE_HOME"]
        self.plans = os.path.join(home, "project", "plans")
        self.state = os.path.join(home, "project", ".planning-hub")
        os.makedirs(self.plans)
        code, _, err = self.start(self.host()[0])
        self.assertEqual(code, 1)
        self.assertIn("is inside %s, where it could be committed; set XDG_STATE_HOME" % home, err)
        self.assertFalse(os.path.exists(os.path.join(home, ".local")))

    def test_a_restart_keeps_the_folder_it_was_started_with(self):
        host, runner = self.host()
        self.assertEqual(self.start(host)[0], 0)
        token, path = self.token(), self.token_path()
        os.environ["XDG_STATE_HOME"] = os.path.join(self.user, "another")  # this shell's differs
        code, _, err = self.cli(host, "restart")
        self.assertEqual(code, 0, err)
        self.assertEqual((self.info()["token_file"], hubctl.read_token(self.state, path)), (path, token))
        self.assertIn("?token=%s\n" % token, self.cli(host, "url")[1])
        os.remove(path)  # rotation: a new token at the same place
        code, _, err = self.cli(host, "restart")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.info()["token_file"], path)
        self.assertNotEqual(hubctl.read_token(self.state, path), token)
        self.assertFalse(os.path.exists(os.path.join(self.user, "another")))

    def test_a_new_token_is_never_half_written(self):
        os.makedirs(self.state)
        with mock.patch.object(os, "link", side_effect=Crash("stopped here")):
            with self.assertRaises(Crash):
                tokens.ensure_token(self.state)
        self.assertEqual(os.listdir(os.path.dirname(self.token_path())), ["token.for"])
        self.assertEqual(len(self.token()), 0)
        self.assertEqual(len(hubctl.read_token(self.state, tokens.ensure_token(self.state))), 24)

    def test_two_new_tokens_at_once_keep_the_first(self):
        os.makedirs(self.state)
        real_link = os.link

        def other_start_first(src, dst):
            with open(dst, "w", encoding="utf-8") as f:
                f.write("the-first-start-0123456789\n")
            return real_link(src, dst)
        with mock.patch.object(os, "link", other_start_first):
            path = tokens.ensure_token(self.state)
        self.assertEqual(self.token(), "the-first-start-0123456789")
        self.assertEqual(sorted(os.listdir(os.path.dirname(path))), ["token", "token.for"])

    def test_a_plans_or_project_folder_that_does_not_exist_yet_is_still_guarded(self):
        os.makedirs(self.state)
        missing_plans = os.path.join(self.user, "plans-to-come")  # outside the project
        cases = {"in the plans folder": (os.path.join(missing_plans, "deeper", "state"), missing_plans),
                 "in the project, not made yet": (os.path.join(self.root, "later", "state"), None)}
        if os.path.exists(self.user.upper()):  # a case-insensitive volume
            cases["in the plans folder, other case"] = (
                os.path.join(self.user, "PLANS-TO-COME", "state"), missing_plans)
        for label, (xdg, plans) in cases.items():
            with self.subTest(label), mock.patch.dict(os.environ, XDG_STATE_HOME=xdg):
                with self.assertRaisesRegex(hubctl.HubError, "where it could be committed"):
                    tokens.ensure_token(self.state, plans=plans)
                self.assertFalse(os.path.exists(missing_plans) or os.path.exists(os.path.join(self.root, "later")))

    def test_a_folder_that_cannot_be_checked_refuses_the_start(self):
        os.makedirs(self.state)
        afile = os.path.join(self.root, "a-file")
        open(afile, "w").close()
        with self.assertRaisesRegex(hubctl.HubError, "cannot check where"):
            tokens.ensure_token(self.state, plans=os.path.join(afile, "plans"))  # not a folder
        if os.geteuid() != 0:  # root ignores the folder's mode
            locked = os.path.join(self.user, "locked")
            os.makedirs(os.path.join(locked, "inner"))
            os.chmod(locked, 0)
            self.addCleanup(os.chmod, locked, 0o755)
            with self.assertRaisesRegex(hubctl.HubError, "cannot check where"):
                tokens.ensure_token(self.state, plans=os.path.join(locked, "inner", "plans"))
        self.assertFalse(os.path.exists(self.xdg))

    def test_a_restart_refuses_a_token_file_that_is_not_this_hubs(self):
        host, runner = self.host()
        self.assertEqual(self.start(host)[0], 0)
        good, token = self.token_path(), self.token()
        hid = os.path.basename(os.path.dirname(good))
        elsewhere = os.path.join(self.user, "elsewhere")
        os.makedirs(os.path.join(elsewhere, "plan-review-hub", hid))
        os.chmod(elsewhere, 0o755)
        other_state = os.path.join(self.root, "other-state")
        os.makedirs(os.path.join(self.user, "x", "plan-review-hub", hid))
        with open(os.path.join(self.user, "x", "plan-review-hub", hid, "token.for"), "w") as f:
            f.write(other_state + "\n")  # the right shape, made for another state folder
        for bad in (os.path.join(elsewhere, "token"),  # wrong shape
                    os.path.join(elsewhere, "plan-review-hub", hid, "token"),  # no record
                    os.path.join(self.user, "x", "plan-review-hub", hid, "token"),
                    os.path.join(self.xdg, "plan-review-hub", "0123456789abcdef", "token"),
                    os.path.join(self.xdg, "plan-review-hub", hid, "..", hid, "token"),
                    "relative/plan-review-hub/%s/token" % hid):
            with self.subTest(token_file=bad):
                info = self.info()
                info["token_file"] = bad
                hubctl.save_info(self.state, info)
                before = len(runner.commands)
                for command in ("restart", "url"):
                    code, out, err = self.cli(host, command)
                    self.assertEqual(code, 1)
                    self.assertIn("which is not one this hub made; run `hubctl stop`, then "
                                  "`hubctl start`", err)
                self.assertIn("health:     FAILED, server.json names", self.cli(host, "status")[1])
                # it only looked: nothing stopped, removed or launched
                self.assertEqual([c for c in runner.commands[before:]
                                  if c[:2] != ["launchctl", "list"] and c[0] != "ps"], [])
                self.assertEqual(stat.S_IMODE(os.stat(elsewhere).st_mode), 0o755)
                self.assertEqual(os.listdir(os.path.join(elsewhere, "plan-review-hub", hid)), [])
        info = self.info()
        info["token_file"] = good
        hubctl.save_info(self.state, info)
        self.assertEqual(self.cli(host, "restart")[0], 0)
        self.assertEqual(self.token(), token)

    def test_two_first_starts_settle_on_one_hub_id(self):
        self.two_first_starts(legacy=False)

    def test_a_record_with_no_hub_id_does_not_stop_finding_an_old_token(self):
        os.makedirs(self.state)
        old = os.path.join(self.state, "token")
        with open(old, "w", encoding="utf-8") as f:
            f.write("an-old-token-0123456789\n")
        tokens.mark_made_for(self.state, "hub-id")  # hub-id.for, but no hub-id
        self.assertEqual(tokens.find_token(self.state), old)
        self.assertEqual(self.token(), "an-old-token-0123456789")

    def test_a_folder_without_hard_links_says_so_and_leaves_no_record(self):
        os.makedirs(self.state)
        with mock.patch.object(os, "link", side_effect=OSError(errno.EPERM, "Operation not permitted")):
            with self.assertRaisesRegex(hubctl.HubError, "must be on a file system with hard links; "
                                        "set XDG_STATE_HOME"):
                tokens.ensure_token(self.state)
        self.assertEqual(os.listdir(os.path.dirname(self.token_path())), [])
        self.assertEqual(len(hubctl.read_token(self.state, tokens.ensure_token(self.state))), 24)


class Crash(BaseException):
    """A start that stops dead at one step (power cut, kill -9)."""


class MigrationTests(ProjectCase):
    """A token an older version kept in <state>/token moves to the new folder when one
    rename can do it, and otherwise stays where it is, with a warning."""

    OLD = "an-old-token-0123456789"

    def make_old(self, record=True):
        os.makedirs(self.state, exist_ok=True)
        old = os.path.join(self.state, "token")
        with open(old, "w", encoding="utf-8") as f:
            f.write(self.OLD + "\n")
        os.chmod(old, 0o600)
        if record:
            tokens.mark_made_for(self.state, "token")
        return old

    def assert_moved(self, old, path):
        self.assertFalse(os.path.lexists(old))
        self.assertFalse(os.path.lexists(old + ".for"))
        with open(path, encoding="utf-8") as f:
            self.assertEqual(f.read().strip(), self.OLD)
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        self.assertEqual(sorted(os.listdir(os.path.dirname(path))), ["token", "token.for"])

    def assert_stayed(self, old):
        with open(old, encoding="utf-8") as f:
            self.assertEqual(f.read().strip(), self.OLD)
        self.assertEqual(os.listdir(os.path.dirname(self.token_path())), ["token.for"])

    def note(self, old, path):
        return ("note: moved the hub token from %s to %s, outside the project. If it was ever "
                "committed, rotate it: delete %s and start the hub again.\n" % (old, path, path))

    def ensure(self):
        """ensure_token, and the lines it said."""
        said = []
        return tokens.ensure_token(self.state, say=said.append), said

    def test_the_next_start_moves_it_and_keeps_it(self):
        for record in (True, False):  # a token from before token.for has no record
            with self.subTest(record=record):
                self.state = os.path.join(self.root, "state-%s" % record)
                old = self.make_old(record)
                inode = os.stat(old).st_ino
                host, runner = self.host()
                code, out, err = self.start(host)
                self.assertEqual(code, 0, err)
                path = self.token_path()
                self.assertEqual(out.count("note: moved"), 1)
                self.assertIn(self.note(old, path), out)
                self.assert_moved(old, path)
                self.assertEqual(os.stat(path).st_ino, inode)  # moved, never copied
                self.assertEqual(self.token(), self.OLD)
                # a restart keeps it, so existing links and cookies keep working
                code, out, err = self.cli(host, "restart")
                self.assertEqual(code, 0, err)
                self.assertNotIn("note:", out)
                self.assertEqual(self.token(), self.OLD)
                self.assertIn("?token=%s\n" % self.OLD, self.cli(host, "url")[1])
                self.assertEqual(self.cli(host, "stop")[0], 0)

    def test_a_tracked_old_token_shows_as_a_deletion(self):
        project = self.project()
        old = self.make_old()
        git(project, "add", "-f", ".planning-hub/token", ".planning-hub/token.for")
        git(project, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "oops")
        code, out, err = self.start(self.host()[0])
        self.assertEqual(code, 0, err)
        self.assertIn(self.note(old, self.token_path()), out)
        self.assertIn("rotate it", out)
        listed = git(project, "status", "--porcelain")
        self.assertIn(" D .planning-hub/token\n", listed)
        self.assertIn(" D .planning-hub/token.for\n", listed)
        self.assertEqual(self.token(), self.OLD)
        self.assert_no_token_in(project, self.OLD)

    def test_a_token_copied_from_another_state_folder_is_deleted_not_moved(self):
        old = self.make_old()
        with open(old + ".for", "w", encoding="utf-8") as f:
            f.write(os.path.join(self.root, "original") + "\n")
        path, said = self.ensure()
        self.assertEqual(said, [tokens.COPIED])
        self.assertFalse(os.path.lexists(old) or os.path.lexists(old + ".for"))
        self.assertNotEqual(self.token(), self.OLD)

    def test_the_launcher_of_an_older_unit_finds_the_moved_token(self):
        old = self.make_old()
        self.ensure()
        with mock.patch.dict(os.environ), mock.patch.object(os, "execv") as execv:
            hubctl.main(["_exec", old, hubctl.SERVE, "--port=1"])
            self.assertEqual(os.environ["PLAN_HUB_TOKEN"], self.OLD)
        execv.assert_called_once()

    def test_across_file_systems_it_stays_where_it_is_with_a_warning(self):
        old = self.make_old()
        real_replace = os.replace

        def cross_device(src, dst):
            if src == old:
                raise OSError(errno.EXDEV, "Invalid cross-device link")
            return real_replace(src, dst)
        with mock.patch.object(os, "replace", cross_device):
            path, said = self.ensure()
            self.assertEqual(path, old)
            self.assertEqual(said, [
                "warning: the hub token is still in %s, inside the project: %s is on another file "
                "system, so it was not moved. Move it there yourself, or rotate it: delete %s and "
                "start the hub again." % (old, self.token_path(), old)])
            self.assert_stayed(old)
            self.assertTrue(os.path.exists(old + ".for"))
            code, out, err = self.start(self.host()[0])
        self.assertEqual(code, 0, err)
        self.assertIn("warning: the hub token is still in", out)
        self.assertEqual((self.info()["token_file"], self.token()), (old, self.OLD))
        self.assert_stayed(old)

    def test_a_hard_linked_old_token_stays_where_it_is_with_a_warning(self):
        old = self.make_old()
        other = os.path.join(self.root, "another-name")
        os.link(old, other)
        code, out, err = self.start(self.host()[0])
        self.assertEqual(code, 0, err)
        self.assertIn("warning: the hub token in %s has other names (hard links), so it stays "
                      "there, inside the project. Remove the other names, then rotate it: delete "
                      "%s and start the hub again.\n" % (old, old), out)
        self.assertEqual((self.info()["token_file"], self.token()), (old, self.OLD))
        self.assert_stayed(old)
        self.assertTrue(os.path.samefile(old, other))
        os.remove(other)  # once it has one name, the next start moves it
        path, said = self.ensure()
        self.assert_moved(old, path)

    def test_two_starts_at_once_move_it_once(self):
        old = self.make_old()
        real_replace = os.replace
        other = []

        def another_start_moves_it_first(src, dst):
            if src == old and not other:
                other.append(subprocess.run(
                    [sys.executable, "-c", "import sys; sys.path.insert(0, sys.argv[1]); "
                     "from prh import tokens; print(tokens.ensure_token(sys.argv[2]))",
                     os.path.dirname(os.path.abspath(__file__)), self.state],
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True,
                    timeout=60))
            return real_replace(src, dst)
        with mock.patch.object(os, "replace", another_start_moves_it_first):
            path, said = self.ensure()
        self.assertEqual(other[0].returncode, 0, other[0].stdout)
        self.assertIn("note: moved", other[0].stdout)  # the other start said so
        self.assertEqual(other[0].stdout.splitlines()[-1], path)
        self.assertEqual(said, [])
        self.assert_moved(old, path)

    def test_the_notice_comes_before_anything_else_can_fail(self):
        old = self.make_old()
        real_chmod = os.chmod
        said = []

        def refused(path, mode):
            if path == self.token_path():
                raise PermissionError(errno.EPERM, "not permitted")
            return real_chmod(path, mode)
        with mock.patch.object(os, "chmod", refused):
            with self.assertRaises(PermissionError):
                tokens.ensure_token(self.state, say=said.append)
        self.assertEqual(said, [self.note(old, self.token_path()).rstrip("\n")])
        self.assertTrue(os.path.exists(old + ".for"))  # a leftover record, with no token
        path, said = self.ensure()  # removed quietly
        self.assertEqual(said, [])
        self.assert_moved(old, path)

    def test_a_start_stopped_at_any_step_loses_nothing(self):
        steps = {
            "making the folder": (tokens, "_private_folder", lambda *a: True, Crash),
            "writing the record": (tokens, "_write", lambda path, *a: path.endswith("token.for"), Crash),
            "the rename is refused": (os, "replace", lambda src, dst: src.endswith(os.sep + "token"),
                                      PermissionError),
            "after the rename": (os, "chmod", lambda path, mode: path.endswith(os.sep + "token")
                                 and not path.startswith(self.root), Crash),
            "removing the old record": (os, "remove", lambda path: path.endswith("token.for"), Crash),
        }
        for label, (target, name, when, error) in steps.items():
            with self.subTest(step=label):
                self.state = os.path.join(self.root, label.replace(" ", "-"))
                old = self.make_old()
                real = getattr(target, name)

                def step(*args, **kw):
                    if when(*args):
                        raise error("stopped here")
                    return real(*args, **kw)
                with mock.patch.object(target, name, step):
                    with self.assertRaises((Crash, hubctl.HubError)):
                        self.ensure()
                live = [p for p in (old, self.token_path()) if os.path.exists(p)]
                self.assertEqual(len(live), 1, live)  # never lost, never two
                self.assertEqual(self.token(), self.OLD)
                path, said = self.ensure()  # the next start carries on
                self.assert_moved(old, path)
                self.assertEqual(self.token(), self.OLD)

    def test_an_old_token_that_cannot_be_moved_is_left_alone(self):
        if os.geteuid() == 0:
            self.skipTest("root ignores the folder's mode")
        old = self.make_old()
        tokens.hub_id(self.state)  # as a hub that served a page has
        os.chmod(self.state, 0o555)
        try:
            code, out, err = self.start(self.host()[0])
        finally:
            os.chmod(self.state, 0o755)
        self.assertEqual(code, 1)
        self.assertIn("it was left where it was", err)
        self.assert_stayed(old)

    def test_two_first_starts_with_an_old_token_move_it_once(self):
        self.two_first_starts(legacy=True)

    def test_an_old_token_that_stays_is_made_private(self):
        real_replace, real_chmod = os.replace, os.chmod

        def cross_device(src, dst):
            if src.endswith(os.sep + "token") and src.startswith(self.root):
                raise OSError(errno.EXDEV, "Invalid cross-device link")
            return real_replace(src, dst)
        for label in ("on another file system", "hard linked"):
            with self.subTest(label):
                self.state = os.path.join(self.root, label.replace(" ", "-"))
                old = self.make_old()
                os.chmod(old, 0o644)  # as an older version may have left it
                with contextlib.ExitStack() as stack:
                    if label == "hard linked":
                        os.link(old, old + "-other-name")
                    else:
                        stack.enter_context(mock.patch.object(os, "replace", cross_device))
                    self.assertEqual(self.ensure()[0], old)
                self.assertEqual(stat.S_IMODE(os.stat(old).st_mode), 0o600)
                self.assert_stayed(old)

                def refused(path, mode):
                    if path == old:
                        raise PermissionError(errno.EPERM, "Operation not permitted")
                    return real_chmod(path, mode)
                with mock.patch.object(os, "chmod", refused), \
                        mock.patch.object(os, "replace", cross_device):
                    with self.assertRaisesRegex(hubctl.HubError, "cannot make %s private" % re.escape(old)):
                        self.ensure()
                self.assert_stayed(old)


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

    def test_the_runner_guards_this_users_token_folder(self):
        import run_tests
        with mock.patch.dict(os.environ, HOME=self.home):
            del os.environ["XDG_STATE_HOME"]
            self.assertIn(os.path.join(self.home, ".local", "state", "plan-review-hub"),
                          run_tests.user_folders())
        self.assertIn(os.path.join(self.xdg, "plan-review-hub"), run_tests.user_folders())
        folder = os.path.join(self.root, "watched")
        self.assertIsNone(run_tests.snapshot(folder))
        os.makedirs(os.path.join(folder, "0123456789abcdef"))
        before = run_tests.snapshot(folder)
        self.assertEqual(run_tests.snapshot(folder), before)
        with open(os.path.join(folder, "0123456789abcdef", "token"), "w") as f:
            f.write("x")
        self.assertNotEqual(run_tests.snapshot(folder), before)

    def test_every_test_process_gets_temporary_user_folders(self):
        import pwd
        import run_tests
        real = pwd.getpwuid(os.getuid()).pw_dir
        env = run_tests.isolated(self.user)
        self.assertEqual(sorted(env), ["HOME", "LOCALAPPDATA", "XDG_STATE_HOME"])
        for value in env.values():
            self.assertTrue(value.startswith(self.user + os.sep), value)
        self.assertTrue(os.environ["HOME"].startswith(self.user + os.sep))  # setUp's
        self.assertNotEqual(os.path.realpath(os.environ["HOME"]), os.path.realpath(real))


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
        path = self.token_path()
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
        self.assertNotEqual(self.token(), tokens.read_token(original))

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
        self.assertNotEqual(self.token(), tokens.read_token(original))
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
        os.remove(self.token_path())  # token rotation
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
        path = hubctl.ensure_token(self.state)
        token = self.token()
        with open(os.path.join(self.root, "server.log"), "wb") as out:
            proc = subprocess.Popen(
                hubctl.serve_command({"plans": self.plans, "state": self.state, "port": self.port,
                                      "host": "127.0.0.1", "token": True}, path),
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
