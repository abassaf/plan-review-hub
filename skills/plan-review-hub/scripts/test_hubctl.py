#!/usr/bin/env python3
"""Unit tests for hubctl. A fake supervisor records every command, so no real
service is ever launched; a tiny in-process http.server stands in for the hub."""
from __future__ import annotations

import contextlib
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

# Before anything reads them (prh.config does, on import): no PLAN_HUB_* setting and no
# repository-selecting git variable from this machine reaches the tests, their git
# fixtures or the processes they start.
for _name in [n for n in os.environ if n.startswith("PLAN_HUB_")]:
    del os.environ[_name]
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hubctl  # noqa: E402
for _name in hubctl.GIT_LOCAL_ENV:
    os.environ.pop(_name, None)
import prh.config  # noqa: E402

DEAD_PID = 999999999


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

        self.server = http.server.HTTPServer(("127.0.0.1", port), Handler)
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
        # No setting from this machine reaches a test: not its PLAN_HUB_* variables,
        # the skill's config file, its git config, or a repository above the temp folder.
        env = mock.patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": os.devnull,
                                           "GIT_CONFIG_NOSYSTEM": "1",
                                           "GIT_CEILING_DIRECTORIES": os.path.dirname(self.root)})
        env.start()
        self.addCleanup(env.stop)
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


class GitTokenTests(Case):
    """Real temporary repositories: git decides whether it would track the token."""

    def git(self, cwd, *args):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                        "-c", "init.defaultBranch=main", "-c", "protocol.file.allow=always"]
                       + list(args), cwd=cwd, check=True, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL)

    def repo(self, name, gitignore=None):
        path = os.path.join(self.root, name)
        os.makedirs(path, exist_ok=True)
        self.git(path, "init", "-q")
        if gitignore is not None:
            self.write(os.path.join(path, ".gitignore"), gitignore)
        return path

    def write(self, path, text, mode="w"):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, mode, encoding="utf-8") as f:
            f.write(text)

    def ensure(self, state):
        """(error or None, output) from ensure_token on state."""
        os.makedirs(state, exist_ok=True)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            try:
                hubctl.ensure_token(state)
            except hubctl.HubError as exc:
                return str(exc), out.getvalue()
        return None, out.getvalue()

    def assert_kept(self, state):
        error, out = self.ensure(state)
        self.assertEqual((error, out), (None, ""))
        self.assertEqual(len(hubctl.read_token(state)), 24)

    def assert_refused(self, state, *expected):
        error, _ = self.ensure(state)
        self.assertIsNotNone(error, "the token was kept where git would track it")
        for text in expected:
            self.assertIn(text, error)
        self.assertEqual(os.listdir(state), [])  # nothing written: no token, no token.for
        return error

    def test_a_token_git_would_track_is_refused(self):
        repo = self.repo("proj")
        error = self.assert_refused(os.path.join(repo, ".planning-hub"), "git would track it",
                                    "`/.planning-hub/`", os.path.join(repo, ".git", "info", "exclude"))
        # a state folder deeper in the repository is named by its own path
        self.assertIn("`/a b/.planning-hub/`",
                      self.assert_refused(os.path.join(repo, "a b", ".planning-hub")))
        self.assertEqual(sorted(os.listdir(repo)), [".git", ".planning-hub", "a b"])  # no .gitignore written
        self.assertIn("Then retry", error)

    def test_each_way_git_ignores_it_is_honoured(self):
        excludes = os.path.join(self.root, "excludes")
        self.write(excludes, ".planning-hub/\n")
        for name, setup in (
                (".gitignore", lambda r: self.write(os.path.join(r, ".gitignore"), ".planning-hub/\n")),
                ("its own .gitignore", lambda r: self.write(
                    os.path.join(r, ".planning-hub", ".gitignore"), "*\n")),
                ("info/exclude", lambda r: self.write(
                    os.path.join(r, ".git", "info", "exclude"), ".planning-hub\n", "a")),
                ("core.excludesFile", lambda r: self.git(r, "config", "core.excludesFile", excludes)),
                ("a pattern for the file", lambda r: self.write(os.path.join(r, ".gitignore"), "token\n"))):
            with self.subTest(name):
                repo = self.repo(name)
                setup(repo)
                self.assert_kept(os.path.join(repo, ".planning-hub"))
        # git cannot re-include a file inside an excluded folder
        repo = self.repo("negated folder", ".planning-hub/\n!.planning-hub/token\n")
        self.assert_kept(os.path.join(repo, ".planning-hub"))
        repo = self.repo("negated file", ".planning-hub/*\n!.planning-hub/token\n")
        self.assert_refused(os.path.join(repo, ".planning-hub"), "git would track it")

    def test_a_state_folder_outside_any_work_tree_is_left_alone(self):
        repo = self.repo("proj")
        self.assert_kept(os.path.join(self.root, "elsewhere", ".planning-hub"))
        self.assert_kept(os.path.join(repo, ".git", "planning-hub"))  # git never tracks .git

    def test_the_innermost_repository_decides(self):
        outer = self.repo("outer", "inner/.planning-hub/\n")
        inner = self.repo(os.path.join("outer", "inner"))
        self.assert_refused(os.path.join(inner, ".planning-hub"), "git would track it")
        outer = self.repo("outer2")
        inner = self.repo(os.path.join("outer2", "inner"), ".planning-hub/\n")
        self.assert_kept(os.path.join(inner, ".planning-hub"))

    def test_a_submodule_uses_its_own_ignore_rules(self):
        source = self.repo("source", "")
        self.git(source, "add", ".gitignore")
        self.git(source, "commit", "-qm", "init")
        outer = self.repo("outer", ".planning-hub/\nsub/.planning-hub/\n")
        self.git(outer, "submodule", "add", "-q", source, "sub")
        state = os.path.join(outer, "sub", ".planning-hub")
        exclude = os.path.join(outer, ".git", "modules", "sub", "info", "exclude")
        self.assert_refused(state, "`/.planning-hub/`", exclude)
        self.write(exclude, "/.planning-hub/\n", "a")
        self.assert_kept(state)

    def test_a_worktree_shares_the_main_info_exclude(self):
        main = self.repo("main", "")
        self.git(main, "add", ".gitignore")
        self.git(main, "commit", "-qm", "init")
        worktree = os.path.join(self.root, "wt")
        self.git(main, "worktree", "add", "-q", worktree)
        exclude = os.path.join(main, ".git", "info", "exclude")
        state = os.path.join(worktree, ".planning-hub")
        self.assert_refused(state, exclude)
        self.write(exclude, ".planning-hub/\n", "a")
        self.assert_kept(state)

    def test_a_tracked_token_must_be_rotated(self):
        for commit in (True, False):  # committed, or only staged
            with self.subTest(commit=commit):
                repo = self.repo("commit" if commit else "staged", ".planning-hub/\n")
                state = os.path.join(repo, ".planning-hub")
                self.write(os.path.join(state, "token"), "leaked-token-value\n")
                self.git(repo, "add", "-f", os.path.join(".planning-hub", "token"))
                if commit:
                    self.git(repo, "commit", "-qm", "oops")
                error, _ = self.ensure(state)
                self.assertIn("in its history and must be rotated", error)
                self.assertEqual(os.listdir(state), ["token"])
                self.assertEqual(hubctl.read_token(state), "leaked-token-value")

    def test_without_git_it_carries_on(self):
        repo = self.repo("proj")
        empty = os.path.join(self.root, "no-git")
        os.makedirs(empty)
        with mock.patch.dict(os.environ, {"PATH": empty}):
            self.assert_kept(os.path.join(repo, ".planning-hub"))

    def test_the_macos_git_stub_without_developer_tools_is_like_no_git(self):
        bin_dir = os.path.join(self.root, "bin")
        self.write(os.path.join(bin_dir, "git"), "#!/bin/sh\necho 'xcrun: error: invalid active "
                   "developer path (/Library/Developer/CommandLineTools), missing xcrun' >&2\nexit 1\n")
        os.chmod(os.path.join(bin_dir, "git"), 0o755)
        repo = self.repo("proj")
        for platform in ("darwin", "linux"):  # the stub is macOS's: elsewhere it is a failure
            with self.subTest(platform), mock.patch.dict(os.environ, {"PATH": bin_dir}), \
                    mock.patch.object(hubctl.sys, "platform", platform):
                state = os.path.join(repo, platform)
                if platform == "darwin":
                    self.assert_kept(state)
                else:
                    self.assert_refused(state, "git failed", "xcrun: error")

    def test_only_the_first_line_of_a_git_error_can_mean_no_repository(self):
        """A file name in git's message can hold a line break and any text after it."""
        for tail in ("xcrun: error: x", "xcode-select: note: x",
                     "fatal: not a git repository (or any of the parent directories): .git"):
            with self.subTest(tail), mock.patch.object(hubctl.sys, "platform", "darwin"):
                repo = self.repo("repo %d" % len(os.listdir(self.root)), ".planning-hub/\n")
                bad = os.path.join(self.root, "bad %d\n%s" % (len(os.listdir(self.root)), tail))
                self.write(bad, "[[[\n")  # a malformed config file, included by name
                self.git(repo, "config", "include.path", bad)
                self.assert_refused(os.path.join(repo, ".planning-hub"), "git failed", "bad config")

    def test_a_discovery_ceiling_does_not_hide_the_repository(self):
        repo = self.repo("proj")
        with mock.patch.dict(os.environ, {"GIT_CEILING_DIRECTORIES": repo}):
            self.assert_refused(os.path.join(repo, ".planning-hub"), "git would track it")
        # a state folder on another file system inside a work tree is still found
        calls = []
        real = subprocess.run
        with mock.patch.object(hubctl.subprocess, "run",
                               side_effect=lambda *a, **k: calls.append(k["env"]) or real(*a, **k)):
            self.ensure(os.path.join(self.root, "outside"))
        self.assertTrue(calls)
        for env in calls:
            self.assertEqual(env.get("GIT_DISCOVERY_ACROSS_FILESYSTEM"), "1")
            self.assertNotIn("GIT_CEILING_DIRECTORIES", env)

    def test_a_repository_folder_hands_the_question_to_the_work_tree_around_it(self):
        """A bare repository, a .git folder or a submodule's gitdir has no work tree of its
        own: the work tree around it decides, exactly as `git add` would."""
        def staged(outer, state):
            if not os.path.exists(os.path.join(state, "token")):
                self.write(os.path.join(state, "token"), "probe\n")
            out = subprocess.run(["git", "-C", outer, "add", "-A", "--dry-run"], check=True,
                                 stdout=subprocess.PIPE, universal_newlines=True).stdout
            return os.path.relpath(os.path.join(state, "token"), outer) in out

        source = self.repo("source", "")
        self.git(source, "add", ".gitignore")
        self.git(source, "commit", "-qm", "init")
        cases = []
        outer = self.repo("bare inside")
        self.git(outer, "init", "-q", "--bare", "nested")
        cases.append((outer, os.path.join(outer, "nested", "state"), True))
        outer = self.repo("bare inside, ignored", "nested/\n")
        self.git(outer, "init", "-q", "--bare", "nested")
        cases.append((outer, os.path.join(outer, "nested", "state"), False))
        outer = self.repo("inside .git")
        cases.append((outer, os.path.join(outer, ".git", "hub"), False))
        outer = self.repo("submodule gitdir")
        self.git(outer, "submodule", "add", "-q", source, "sub")
        cases.append((outer, os.path.join(outer, ".git", "modules", "sub", "hub"), False))
        for outer, state, refused in cases:
            with self.subTest(os.path.relpath(state, self.root)):
                error, _ = self.ensure(state)
                self.assertEqual(error is not None, refused, error)
                self.assertEqual(staged(outer, state), refused)  # git agrees

    def test_any_other_git_failure_is_refused(self):
        broken = os.path.join(self.root, "broken")
        self.write(os.path.join(broken, ".git"), "gitdir: %s\n" % os.path.join(self.root, "gone"))
        self.assert_refused(os.path.join(broken, ".planning-hub"), "git failed")  # wording varies by version
        repo = self.repo("dubious", ".planning-hub/\n")
        with mock.patch.dict(os.environ, {"GIT_TEST_ASSUME_DIFFERENT_OWNER": "1"}):
            self.assert_refused(os.path.join(repo, ".planning-hub"), "dubious ownership",
                                "git config --global --add safe.directory")
        # git confirms the work tree, then cannot read its index
        for token in (False, True):
            with self.subTest(token=token):
                repo = self.repo("index%d" % token, ".planning-hub/\n")
                self.write(os.path.join(repo, ".git", "index"), "garbage")
                state = os.path.join(repo, ".planning-hub")
                if token:
                    self.write(os.path.join(state, "token"), "kept-token-value\n")
                error, _ = self.ensure(state)
                self.assertIn("git failed", error or "")
                self.assertIn("index", error)
                self.assertEqual(os.listdir(state), ["token"] if token else [])

    def test_a_hook_environment_does_not_steer_the_check(self):
        """A hook runs with GIT_DIR, GIT_WORK_TREE or GIT_INDEX_FILE set; the check
        asks about the state folder's own repository all the same."""
        repo = self.repo("proj")
        state = os.path.join(repo, ".planning-hub")
        elsewhere = os.path.join(self.root, "elsewhere")
        os.makedirs(elsewhere)
        previous = os.getcwd()
        os.chdir(repo)  # a relative GIT_DIR, as in a hook
        self.addCleanup(os.chdir, previous)
        for env in ({"GIT_DIR": ".git"}, {"GIT_WORK_TREE": elsewhere},
                    {"GIT_DIR": os.path.join(repo, ".git"), "GIT_WORK_TREE": elsewhere}):
            with self.subTest(env=env), mock.patch.dict(os.environ, env):
                self.assert_refused(state, "git would track it")
        # another index would hide a token that is tracked, and also ignored
        tracked = self.repo("tracked", ".planning-hub/\n")
        self.write(os.path.join(tracked, ".planning-hub", "token"), "leaked-token-value\n")
        self.git(tracked, "add", "-f", os.path.join(".planning-hub", "token"))
        with mock.patch.dict(os.environ, {"GIT_INDEX_FILE": os.path.join(self.root, "other-index")}):
            error, _ = self.ensure(os.path.join(tracked, ".planning-hub"))
        self.assertIn("must be rotated", error or "")

    def test_a_tracked_token_deleted_from_disk_must_be_rotated_too(self):
        repo = self.repo("proj", ".planning-hub/\n")
        state = os.path.join(repo, ".planning-hub")
        self.write(os.path.join(state, "token"), "leaked-token-value\n")
        self.git(repo, "add", "-f", os.path.join(".planning-hub", "token"))
        self.git(repo, "commit", "-qm", "oops")
        os.remove(os.path.join(state, "token"))  # a new token here would be committed again
        error, _ = self.ensure(state)
        self.assertIn("must be rotated", error or "")
        self.assertEqual(os.listdir(state), [])

    def test_git_reads_the_token_path_literally(self):
        """Above a bare repository the token's path has several parts, and git would read
        `b[x]` as a pattern matching another tracked file, `bx/state/token`."""
        outer = self.repo("outer", "state/\n")
        self.write(os.path.join(outer, "bx", "state", "token"), "other\n")
        self.git(outer, "add", "-f", os.path.join("bx", "state", "token"))
        self.git(outer, "init", "-q", "--bare", "b[x]")
        state = os.path.join(outer, "b[x]", "state")
        self.write(os.path.join(state, "token"), "kept-token-value\n")
        for env in ({}, {"GIT_GLOB_PATHSPECS": "1"}, {"GIT_ICASE_PATHSPECS": "1"}):
            with self.subTest(env=env), mock.patch.dict(os.environ, env):
                self.assertEqual(self.ensure(state), (None, ""))

    def test_the_cleared_variables_are_the_ones_git_lists(self):
        listed = subprocess.run(["git", "rev-parse", "--local-env-vars"], stdout=subprocess.PIPE,
                                universal_newlines=True, check=True).stdout.split()
        self.assertEqual(set(listed) - set(hubctl.GIT_LOCAL_ENV), set())
        self.assertIn("GIT_INTERNAL_SUPER_PREFIX", hubctl.GIT_LOCAL_ENV)  # git 2.39 lists it

    def test_the_fix_in_the_message_works(self):
        """Following either fix in the message, as written, makes the next start succeed:
        the state folder's own .gitignore always, and the repository-wide entry (escaped
        for git's patterns, in the repository's own exclude file) unless a nearer rule
        re-includes the folder."""
        hint = re.compile(r"Add the line `/token` to (.+), which wins over every other ignore "
                          r"file; or, unless a nearer rule re-includes it, add `(.+)` to the "
                          r"repository's \.gitignore or to (.+)\. Then retry")
        for folder in (".planning-hub", "literal[xy]", "a*b?c\\d", "via link", "negated/state"):
            for way in ("state folder", "repository"):
                if folder == "negated/state" and way == "repository":
                    continue  # the nearer `!/state/` wins over it, as the message warns
                with self.subTest(folder=folder, way=way):
                    repo = self.repo("repo %d" % len(os.listdir(self.root)))
                    state = os.path.join(repo, folder)
                    if folder == "via link":  # a state path through a symlink from outside
                        os.makedirs(state)
                        state = os.path.join(self.root, "link %d" % len(os.listdir(self.root)))
                        os.symlink(os.path.join(repo, folder), state)
                    if folder == "negated/state":  # a nearer rule re-includes the folder
                        self.write(os.path.join(repo, ".gitignore"), "state/\n")
                        self.write(os.path.join(repo, "negated", ".gitignore"), "!/state/\n")
                    error = self.assert_refused(state, "git would track it")
                    local, entry, exclude = hint.search(error).groups()
                    self.assertEqual(local, os.path.join(state, ".gitignore"))
                    self.assertEqual(exclude, os.path.join(repo, ".git", "info", "exclude"))
                    if way == "state folder":
                        self.write(local, "/token\n")
                    else:
                        self.write(exclude, entry + "\n", "a")
                    self.assert_kept(state)

    def test_start_refuses_before_stopping_anything(self):
        repo = self.repo("proj", ".planning-hub/\n")
        self.state = os.path.join(repo, ".planning-hub")
        host, runner = self.host()
        self.assertEqual(self.start(host)[0], 0)
        token, before = self.token(), len(runner.commands)
        self.write(os.path.join(repo, ".gitignore"), "")
        code, _, err = self.cli(host, "restart")
        self.assertEqual(code, 1)
        self.assertIn("git would track it", err)
        self.assertEqual(runner.commands[before:], [])  # the running hub was not touched
        self.assertIsNotNone(runner.argv)
        self.assertEqual(self.token(), token)
        # a first start writes no token either
        self.state, self.port = os.path.join(repo, "other"), free_port()
        code, _, err = self.start(self.host()[0])
        self.assertEqual(code, 1)
        self.assertIn("git would track it", err)
        self.assertEqual(os.listdir(self.state), [])

    def test_a_failed_preflight_writes_no_token(self):
        busy = Healthz()
        self.addCleanup(busy.close)
        for platform, extra, port, expected in (("darwin", (), busy.port, "already in use"),
                                                ("freebsd", ("--persist",), self.port, "--persist needs")):
            with self.subTest(expected):
                self.port = port
                code, _, err = self.start(self.host(platform)[0], *extra)
                self.assertEqual(code, 1)
                self.assertIn(expected, err)
                self.assertEqual(os.listdir(self.state), [])

    def test_serve_token_auto_refuses_too(self):
        repo = self.repo("proj")
        state = os.path.join(repo, ".planning-hub")
        result = subprocess.run(
            [sys.executable, hubctl.SERVE, "--plans=" + self.plans, "--state=" + state,
             "--port=0", "--host=127.0.0.1", "--token=auto"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=30)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("git would track it", result.stderr)
        self.assertFalse(os.path.exists(os.path.join(state, "token")))


class IsolationTests(Case):
    def test_the_suite_ignores_this_machines_settings(self):
        """PLAN_HUB_PORT is read when prh.config is imported, and git fixtures would
        follow GIT_DIR and friends: neither may reach the tests."""
        env = dict(os.environ, PLAN_HUB_PORT="not-a-port", PLAN_HUB_HOST="192.0.2.1",
                   GIT_DIR=os.path.join(self.root, "nowhere"), GIT_WORK_TREE=self.root,
                   GIT_INDEX_FILE=os.path.join(self.root, "index"))
        result = subprocess.run(
            [sys.executable, "-m", "unittest", "test_hubctl.ListenTests.test_defaults",
             "test_hubctl.GitTokenTests.test_a_token_git_would_track_is_refused"],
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
                hubctl.mark_made_for(state, "token")
                self.assertEqual(hubctl.made_for(state, "token"), state)
        # records written before: with or without the newline
        for text in (self.state + "\n", self.state):
            with self.subTest(text=text):
                os.makedirs(self.state, exist_ok=True)
                with open(os.path.join(self.state, "token.for"), "w", encoding="utf-8") as f:
                    f.write(text)
                self.assertEqual(hubctl.made_for(self.state, "token"), self.state)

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
